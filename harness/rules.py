"""분리 규칙 버전 관리 · 동기화 · 상태 조회 도구."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

sys.dont_write_bytecode = True

HARNESS_DIR = Path(__file__).resolve().parent
ROOT = HARNESS_DIR.parent

try:
    from harness import events, textio
except ImportError:
    if str(HARNESS_DIR) not in sys.path:
        sys.path.insert(0, str(HARNESS_DIR))
    import events  # type: ignore[no-redef]
    import textio  # type: ignore[no-redef]

RULES_REL_DIR = Path("templates/config/rules")
ROLES_REL_PATH = Path("config/roles.toml")
BEGIN_PREFIX = "# harness:rules:begin"
END_MARKER = "# harness:rules:end"
OWNED_COMMENT = "# 하네스 소유 구간 — 손으로 고치지 않는다 (python harness/rules.py sync)"

_RULE_FILE_RE = re.compile(r"^v([1-9]\d*)\.toml$")
_BEGIN_PREFIX_B = BEGIN_PREFIX.encode("utf-8")
_END_MARKER_B = END_MARKER.encode("utf-8")
_BEGIN_RE = re.compile(rb"^# harness:rules:begin[ \t]+v([1-9]\d*)[ \t]*(?=\r?$)")
_END_RE = re.compile(rb"^# harness:rules:end[ \t]*(?=\r?$)")
_SEP_HEADER_RE = re.compile(r"^[ \t]*\[separation\][ \t]*(?:#[^\r\n]*)?$")
_TABLE_HEADER_RE = re.compile(r"^[ \t]*\[(?:\[[^\]\r\n]+\]|[^\]\r\n]+)\][ \t]*(?:#[^\r\n]*)?$")
_LINE_RE = re.compile(rb"[^\n]*\n|[^\n]+")


def _update_toml_scan_state(
    line: str,
    bracket_depth: int,
    multiline_quote: str | None,
) -> tuple[int, str | None]:
    """줄 단위 TOML 다중 줄 문자열 · 대괄호 깊이를 갱신한다."""
    i = 0
    n = len(line)
    in_quote: str | None = None
    while i < n:
        ch = line[i]
        if multiline_quote is not None:
            if multiline_quote == '"""' and ch == "\\":
                i += 2
                continue
            if line.startswith(multiline_quote, i):
                multiline_quote = None
                i += 3
                continue
            i += 1
            continue
        if in_quote is not None:
            if in_quote == '"' and ch == "\\":
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch == "#":
            break
        if line.startswith('"""', i):
            multiline_quote = '"""'
            i += 3
            continue
        if line.startswith("'''", i):
            multiline_quote = "'''"
            i += 3
            continue
        if ch in ('"', "'"):
            in_quote = ch
            i += 1
            continue
        if ch == "[":
            bracket_depth += 1
        elif ch == "]":
            bracket_depth = max(0, bracket_depth - 1)
        i += 1
    return bracket_depth, multiline_quote


def _extract_separation_text(text: str, path: Path) -> str:
    """규칙 파일 텍스트에서 [separation] 구간을 LF 로 정규화해 추출한다."""
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = norm.split("\n")
    start_idx: int | None = None
    end_idx = len(lines)
    bracket_depth = 0
    multiline_quote: str | None = None
    for idx, line in enumerate(lines):
        if bracket_depth == 0 and multiline_quote is None:
            if start_idx is None:
                if _SEP_HEADER_RE.match(line):
                    start_idx = idx
            elif _TABLE_HEADER_RE.match(line):
                end_idx = idx
                break
        bracket_depth, multiline_quote = _update_toml_scan_state(line, bracket_depth, multiline_quote)
    if start_idx is None:
        raise ValueError(f"{path}: [separation] 표가 없습니다.")
    section_lines = lines[start_idx:end_idx]
    while section_lines and not section_lines[-1].strip():
        section_lines.pop()
    return "\n".join(section_lines) + "\n"


def list_rule_versions(root: Path) -> dict[int, Path]:
    """templates/config/rules/v<N>.toml 정본 파일을 버전 오름차순으로 반환한다."""
    rules_dir = root / RULES_REL_DIR
    if not rules_dir.is_dir():
        return {}
    found: dict[int, Path] = {}
    for p in rules_dir.iterdir():
        if not p.is_file():
            continue
        m = _RULE_FILE_RE.match(p.name)
        if not m:
            continue
        ver = int(m.group(1))
        if ver >= 1 and f"v{ver}" == p.stem:
            found[ver] = p
    return dict(sorted(found.items()))


def load_rule_file(path: Path) -> dict:
    """규칙 TOML 파일을 읽어 메타·분리 표·구간 텍스트를 반환한다."""
    text = path.read_text(encoding="utf-8")
    doc = tomllib.loads(text)
    raw_meta = doc.get("meta")
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    raw_sep = doc.get("separation")
    sep = raw_sep if isinstance(raw_sep, dict) else {}
    sep_text = _extract_separation_text(text, path)
    return {
        "version": meta.get("version"),
        "meta": meta,
        "separation": sep,
        "separation_text": sep_text,
        "path": path,
    }


def parse_managed_region(raw_bytes: bytes) -> dict:
    """바이트 열에서 관리 구간 마커 위치와 버전을 검사한다."""
    empty: dict = {
        "status": "none",
        "error": None,
        "version": None,
        "start": None,
        "end": None,
        "inner_start": None,
        "inner_end": None,
        "inner_bytes": None,
    }
    begins: list[tuple[int, int, bytes]] = []
    ends: list[tuple[int, int, bytes]] = []
    for m in _LINE_RE.finditer(raw_bytes):
        offset = m.start()
        line = m.group(0)
        no_lf = line[:-1] if line.endswith(b"\n") else line
        no_eol = no_lf[:-1] if no_lf.endswith(b"\r") else no_lf
        if no_eol.startswith(_BEGIN_PREFIX_B):
            begins.append((offset, offset + len(line), no_lf))
        if no_eol.startswith(_END_MARKER_B):
            ends.append((offset, offset + len(no_eol), no_lf))

    if not begins and not ends:
        return empty

    def _malformed(msg: str) -> dict:
        out = dict(empty)
        out["status"] = "malformed"
        out["error"] = msg
        return out

    if len(begins) != 1 or len(ends) != 1:
        return _malformed(f"관리 구간 마커 개수 이상 (begin={len(begins)}, end={len(ends)})")

    b_start, b_after_eol, b_no_lf = begins[0]
    e_start, e_end, e_no_lf = ends[0]

    if e_start < b_start:
        return _malformed("관리 구간 끝 마커가 시작 마커보다 앞에 있습니다.")

    bm = _BEGIN_RE.match(b_no_lf)
    if not bm:
        return _malformed("관리 구간 시작 마커 형식이 잘못되었습니다.")

    if not _END_RE.match(e_no_lf):
        return _malformed("관리 구간 끝 마커 형식이 잘못되었습니다.")

    version = int(bm.group(1))
    return {
        "status": "ok",
        "error": None,
        "version": version,
        "start": b_start,
        "end": e_end,
        "inner_start": b_after_eol,
        "inner_end": e_start,
        "inner_bytes": raw_bytes[b_after_eol:e_start],
    }


def strip_managed_region(raw_bytes: bytes) -> bytes:
    """정상 관리 구간만 제거한 바이트를 반환한다."""
    info = parse_managed_region(raw_bytes)
    if info["status"] != "ok":
        return raw_bytes
    return raw_bytes[: info["start"]] + raw_bytes[info["end"] :]


def render_managed_region(version: int, separation_text: str) -> str:
    """관리 구간 블록 문자열(끝 개행 제외)을 생성한다."""
    body = separation_text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    return f"{BEGIN_PREFIX} v{version}\n{OWNED_COMMENT}\n{body}\n{END_MARKER}"


def find_separation_span(raw_bytes: bytes) -> tuple[int, int] | None:
    """기존 파일에서 [separation] 구간의 바이트 범위(끝 줄 개행 제외)를 찾는다."""
    sep_start: int | None = None
    last_nonempty_end: int | None = None
    bracket_depth = 0
    multiline_quote: str | None = None

    offset = 0
    for line_b in raw_bytes.splitlines(keepends=True):
        no_lf = line_b[:-1] if line_b.endswith(b"\n") else line_b
        no_eol = no_lf[:-1] if no_lf.endswith(b"\r") else no_lf
        line_str = no_eol.decode("utf-8", errors="replace")

        if bracket_depth == 0 and multiline_quote is None:
            if sep_start is None:
                if _SEP_HEADER_RE.match(line_str):
                    sep_start = offset
                    last_nonempty_end = offset + len(no_eol)
            elif _TABLE_HEADER_RE.match(line_str):
                break
            elif no_eol.strip():
                last_nonempty_end = offset + len(no_eol)
        elif sep_start is not None and no_eol.strip():
            last_nonempty_end = offset + len(no_eol)

        bracket_depth, multiline_quote = _update_toml_scan_state(line_str, bracket_depth, multiline_quote)
        offset += len(line_b)

    if sep_start is None or last_nonempty_end is None:
        return None
    return (sep_start, last_nonempty_end)


def _read_last_applied(root: Path) -> tuple[dict | None, int | None]:
    """원장의 마지막 rules_applied 이벤트와 마지막 유효 적용 버전을 반환한다."""
    last_ev: dict | None = None
    last_ver: int | None = None
    try:
        for ev in events.read_events_at(root, skip_corrupt=True):
            if isinstance(ev, dict) and ev.get("kind") == "rules_applied":
                last_ev = ev
                ver = ev.get("version")
                if isinstance(ver, int) and not isinstance(ver, bool) and ver >= 1:
                    last_ver = ver
    except Exception:
        return (None, None)
    return (last_ev, last_ver)


def last_applied_version(root: Path) -> int | None:
    """원장의 마지막 유효 rules_applied 버전을 반환한다."""
    return _read_last_applied(root)[1]


def load_rules_state(root: Path, roles_path: Path | None = None) -> dict:
    """역할 설정과 규칙 파일, 원장을 종합해 현재 규칙 상태를 반환한다."""
    roles_file = roles_path if roles_path is not None else (root / ROLES_REL_PATH)
    versions = list_rule_versions(root)
    avail = sorted(versions)
    latest = avail[-1] if avail else None
    roles_exists = roles_file.is_file()

    region_status = "none"
    region_error: str | None = None
    region_version: int | None = None
    region_separation: dict | None = None
    region_extra_keys: list[str] = []
    region_toml_error: str | None = None
    outside_doc: dict = {}
    outside_has_separation = False

    if roles_exists:
        raw_bytes = roles_file.read_bytes()
        info = parse_managed_region(raw_bytes)
        region_status = info["status"]
        region_error = info["error"]
        region_version = info["version"]

        if region_status == "ok":
            inner = info["inner_bytes"] if info["inner_bytes"] is not None else b""
            try:
                region_doc = tomllib.loads(inner.decode("utf-8"))
                raw_sep = region_doc.get("separation")
                region_separation = raw_sep if isinstance(raw_sep, dict) else None
                region_extra_keys = [k for k in region_doc if k != "separation"]
            except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
                region_toml_error = str(exc)

            try:
                outside_doc = tomllib.loads(strip_managed_region(raw_bytes).decode("utf-8"))
                outside_has_separation = "separation" in outside_doc
            except (UnicodeDecodeError, tomllib.TOMLDecodeError):
                outside_doc = {}
                outside_has_separation = False
        else:
            try:
                outside_doc = tomllib.loads(raw_bytes.decode("utf-8"))
                outside_has_separation = "separation" in outside_doc
            except (UnicodeDecodeError, tomllib.TOMLDecodeError):
                outside_doc = {}
                outside_has_separation = False

    pin: int | None = None
    pin_raw: object = None
    pin_error: str | None = None
    if "rules" in outside_doc:
        rules_sec = outside_doc["rules"]
        if not isinstance(rules_sec, dict):
            pin_raw = rules_sec
            pin_error = "[rules] 는 표(table)여야 합니다."
        elif "pin" in rules_sec:
            pin_raw = rules_sec["pin"]
            if isinstance(pin_raw, int) and not isinstance(pin_raw, bool) and pin_raw >= 1:
                pin = pin_raw
            else:
                pin_error = f"[rules] pin 은 1 이상의 정수여야 합니다: {pin_raw!r}"

    target_version = pin if (pin is not None and pin_error is None) else latest

    last_applied, last_applied_ver = _read_last_applied(root)

    return {
        "roles_path": roles_file,
        "roles_exists": roles_exists,
        "available_versions": avail,
        "latest_version": latest,
        "region_status": region_status,
        "region_error": region_error,
        "region_version": region_version,
        "region_separation": region_separation,
        "region_extra_keys": region_extra_keys,
        "region_toml_error": region_toml_error,
        "outside_has_separation": outside_has_separation,
        "pin": pin,
        "pin_raw": pin_raw,
        "pin_error": pin_error,
        "target_version": target_version,
        "last_applied": last_applied,
        "last_applied_version": last_applied_ver,
    }


def latest_version_at_ref(root: Path, ref: str) -> int | None:
    """지정 git 커밋의 templates/config/rules/v<N>.toml 최대 버전을 반환한다."""
    if not isinstance(ref, str) or not ref.strip() or ref.startswith("-"):
        raise ValueError(f"유효하지 않은 git ref 입니다: {ref!r}")
    verify = subprocess.run(
        ["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if verify.returncode != 0:
        raise ValueError(f"커밋을 찾을 수 없습니다: {ref}")
    ls = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", ref, "--", "templates/config/rules"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if ls.returncode != 0:
        raise ValueError(f"규칙 목록 조회 실패 ({ref}): {ls.stderr.strip()}")
    versions: list[int] = []
    for line in ls.stdout.splitlines():
        rel = line.strip()
        if not rel:
            continue
        p = Path(rel)
        if p.parent.as_posix() != "templates/config/rules":
            continue
        m = _RULE_FILE_RE.match(p.name)
        if not m:
            continue
        ver = int(m.group(1))
        if ver >= 1 and f"v{ver}" == p.stem:
            versions.append(ver)
    return max(versions) if versions else None


def _print_rule_meta(header: str, meta: dict, *, invert: bool = False) -> None:
    summary = meta.get("summary")
    if isinstance(summary, str) and summary.strip():
        print(f"{header}: {summary.strip()}")
    else:
        print(header)
    tightened = meta.get("tightened")
    loosened = meta.get("loosened")
    if invert:
        # 되돌림 시 강화/느슨해짐 방향을 뒤집어 출력한다.
        if isinstance(loosened, list):
            for item in loosened:
                print(f"  강화됨: {item}")
        if isinstance(tightened, list):
            for item in tightened:
                print(f"  느슨해짐: {item}")
    else:
        if isinstance(tightened, list):
            for item in tightened:
                print(f"  강화됨: {item}")
        if isinstance(loosened, list):
            for item in loosened:
                print(f"  느슨해짐: {item}")


def _append_managed_region(raw_bytes: bytes, region_bytes: bytes) -> bytes:
    """[separation] 표가 없는 기존 파일 끝에 빈 줄을 두고 관리 구간을 붙인다."""
    if not raw_bytes:
        return region_bytes + b"\n"
    if raw_bytes.endswith(b"\n\n") or raw_bytes.endswith(b"\r\n\r\n"):
        return raw_bytes + region_bytes + b"\n"
    if raw_bytes.endswith(b"\n") or raw_bytes.endswith(b"\r\n"):
        return raw_bytes + b"\n" + region_bytes + b"\n"
    return raw_bytes + b"\n\n" + region_bytes + b"\n"


def _cmd_sync(args: argparse.Namespace) -> int:
    wo = (args.wo or "").strip()
    if not wo:
        print("[오류] --wo 값이 비어 있습니다.", file=sys.stderr)
        return 2

    state = load_rules_state(ROOT)
    versions = list_rule_versions(ROOT)
    if not versions:
        print("[오류] 규칙 파일(templates/config/rules/v<N>.toml)이 없습니다.", file=sys.stderr)
        return 1
    if not state["roles_exists"]:
        print(f"[오류] 역할 설정 파일이 없습니다: {state['roles_path']}", file=sys.stderr)
        return 1
    if state["region_status"] == "malformed":
        print(f"[오류] 관리 구간 손상: {state['region_error']}", file=sys.stderr)
        return 1
    if state["pin_error"] is not None:
        print(f"[오류] {state['pin_error']}", file=sys.stderr)
        return 1

    target_version = state["target_version"]
    if target_version is None or target_version not in versions:
        print(f"[오류] 목표 규칙 버전(v{target_version}) 파일이 없습니다.", file=sys.stderr)
        return 1

    wo_events = events.read_events_at(ROOT, skip_corrupt=True)
    for ev in wo_events:
        if (
            isinstance(ev, dict)
            and ev.get("wo") == wo
            and ev.get("kind") in ("role_session", "review_run")
        ):
            print(
                f"[오류] {wo} 일감에서 이미 세션/검토가 시작되어 규칙을 바꿀 수 없습니다.",
                file=sys.stderr,
            )
            return 1

    from_version: int | None = state["region_version"]
    try:
        target_rule = load_rule_file(versions[target_version])
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError) as exc:
        print(f"[오류] 목표 규칙 파일 읽기 실패: {exc}", file=sys.stderr)
        return 1

    roles_path: Path = state["roles_path"]
    raw_bytes = roles_path.read_bytes()
    region_bytes = render_managed_region(target_version, target_rule["separation_text"]).encode("utf-8")

    if state["region_status"] == "ok":
        info = parse_managed_region(raw_bytes)
        new_bytes = raw_bytes[: info["start"]] + region_bytes + raw_bytes[info["end"] :]
    else:
        span = find_separation_span(raw_bytes)
        if span is not None:
            sep_start, sep_end = span
            new_bytes = raw_bytes[:sep_start] + region_bytes + raw_bytes[sep_end:]
        else:
            new_bytes = _append_managed_region(raw_bytes, region_bytes)

    try:
        tomllib.loads(new_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        print(f"[오류] 치환 결과 TOML 검증 실패: {exc}", file=sys.stderr)
        return 1

    if from_version == target_version and new_bytes == raw_bytes:
        print(f"변경 없음: v{target_version} (이미 반영됨)")
        return 0

    if from_version is not None and target_version > from_version:
        for v in sorted(k for k in versions if from_version < k <= target_version):
            try:
                rule = target_rule if v == target_version else load_rule_file(versions[v])
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError) as exc:
                print(f"[오류] v{v} 규칙 파일 읽기 실패: {exc}", file=sys.stderr)
                return 1
            _print_rule_meta(f"v{v}", rule["meta"])
    elif from_version is None:
        _print_rule_meta(f"이관 → v{target_version}", target_rule["meta"])
    elif target_version < from_version:
        rollback_vers = sorted((k for k in versions if target_version < k <= from_version), reverse=True)
        rollback_rules: list[tuple[int, dict]] = []
        for v in rollback_vers:
            try:
                rule = load_rule_file(versions[v])
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError) as exc:
                print(f"[오류] v{v} 규칙 파일 읽기 실패: {exc}", file=sys.stderr)
                return 1
            rollback_rules.append((v, rule))
        print(f"되돌림 v{from_version} → v{target_version}")
        for v, rule in rollback_rules:
            _print_rule_meta(f"되돌림 v{v}", rule["meta"], invert=True)
    else:
        _print_rule_meta(f"재동기화 v{target_version}", target_rule["meta"])

    if args.dry_run:
        print(f"[dry-run] {ROLES_REL_PATH.as_posix()} → v{target_version} (파일·원장 불변)")
        return 0

    roles_path.write_bytes(new_bytes)
    events.log_event_at(
        ROOT,
        "rules_applied",
        wo=wo,
        version=target_version,
        **{"from": from_version},
    )
    print(f"적용 완료: {ROLES_REL_PATH.as_posix()} → v{target_version} (wo={wo})")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    state = load_rules_state(ROOT)
    reg_status = state["region_status"]
    reg_ver = state["region_version"]
    if reg_status == "ok" and reg_ver is not None:
        reg_text = f"v{reg_ver}"
    elif reg_status == "malformed":
        reg_text = f"손상 ({state['region_error']})"
    else:
        reg_text = "없음 (이관 전)"

    latest = state["latest_version"]
    latest_text = f"v{latest}" if latest is not None else "없음"

    pin = state["pin"]
    if state["pin_error"] is not None:
        pin_text = f"오류 ({state['pin_error']})"
    elif pin is not None:
        pin_text = f"v{pin}"
    else:
        pin_text = "없음"

    last = state["last_applied"]
    if isinstance(last, dict):
        last_text = f"v{last.get('version')} ({last.get('wo', '-')}, {last.get('ts', '-')})"
    else:
        last_text = "없음"

    print(f"구간 버전: {reg_text}")
    print(f"하네스 최신: {latest_text}")
    print(f"고정: {pin_text}")
    print(f"마지막 적용: {last_text}")

    if args.ref is not None:
        try:
            up_ver = latest_version_at_ref(ROOT, args.ref)
        except ValueError as exc:
            print(f"[오류] {exc}", file=sys.stderr)
            return 1
        up_text = f"v{up_ver}" if up_ver is not None else "없음"
        print(f"상류 최신({args.ref}): {up_text}")
    return 0


def main(argv: list[str] | None = None) -> int:
    textio.configure_stdio()
    parser = argparse.ArgumentParser(description="분리 규칙 버전 관리 · 동기화 · 상태 조회")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sync = sub.add_parser("sync", help="규칙 관리 구간을 목표 버전으로 동기화한다")
    p_sync.add_argument("--wo", required=True, help="동기화를 수행하는 일감 ID")
    p_sync.add_argument("--dry-run", action="store_true", help="파일과 원장을 바꾸지 않고 미리 본다")
    p_sync.set_defaults(func=_cmd_sync)

    p_status = sub.add_parser("status", help="현재 규칙 구간·최신·고정·마지막 적용 상태를 출력한다")
    p_status.add_argument("--ref", default=None, help="상류 최신 버전을 조회할 git 커밋 ref")
    p_status.set_defaults(func=_cmd_status)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
