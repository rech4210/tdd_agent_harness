"""언어 무관(generic) 어댑터 — 표준 포맷(JUnit XML · 참고용 LCOV)으로 비-Python 저장소를 지원한다.

남겨 둔 4가지 핵심 역할:
1. resolve_command(cmd) -> 명령 그대로 실행
2. is_test_path(rel) · TEST_NAME_PATTERN -> 언어 공용 시험 파일/이름 구분
3. ASSERT_PATTERN · GAMING_PATTERNS · QUIET_IN_TESTS -> 약해진 시험·건너뛰기 알림
4. doctor(root) -> 설정 호환성·실행 도구 점검 (G1 정적 import 그래프 미지원 명시)

커버리지(G3)는 참고용이므로 LCOV 엄격 무결성 검증 대신 최선 노력(best-effort)으로 읽는다.
"""

from __future__ import annotations

import os
import posixpath
import re
import shutil
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):(/.*)?$")
_TEST_FILE_RE = re.compile(r"(?:\.(?:test|spec)|_test|Test)\.[^./]+$")

# flow.py 가 next(g for g in m.groups() if g) 로 이름을 꺼내므로 모든 분기에 비어 있지 않은 캡처 그룹을 둔다.
TEST_NAME_PATTERN = (
    r"""^\s*(?:"""
    r"""(?:test|it)\(\s*['"`](.+?)['"`]\s*,"""
    r"""|func\s+(Test\w+)\s*\("""
    r"""|(?:async\s+)?fn\s+(test_\w+)\s*\("""
    r"""|(?:async\s+)?def\s+(test(?:_\w*|[A-Z]\w*))\s*\("""
    r"""|(?:public\s+)?void\s+(test\w+)\s*\("""
    r""")"""
)

ASSERT_PATTERN = (
    r"^(?!\s*(?://|#))"
    r"(?:.*(?:\bassert\b|\bawait\s+expect\(|\bexpect\(|\bassert\.\w+\("
    r"|\bassert_eq!\(|\bassert_ne!\(|\bassert!\(|\bt\.(?:Error|Fatal)\w*\(|\bAssert\.\w+\())"
)

GAMING_PATTERNS: list[tuple[str, str] | tuple[str, str, str]] = [
    (r"\b(?:test|it|describe)\.skip\s*\(", "테스트 건너뛰기"),
    (r"\b(?:test|it|describe)\s*\([^,\n]+,\s*\{[^}\n]*\bskip\s*:\s*(?:true|1|['\"])", "테스트 건너뛰기"),
    (r"\b(?:test|it|describe)\.only\s*\(", "일부 테스트만 실행 (.only)"),
    (r"\b(?:xtest|xit|xdescribe)\s*\(", "테스트 건너뛰기"),
    (r"#\[\s*ignore\b", "테스트 건너뛰기"),
    (r"\bt\.Skip(?:f|Now)?\s*\(", "테스트 건너뛰기"),
    (r"@ts-ignore\b|@ts-nocheck\b", "타입 검사 무시"),
    (r"\beslint-disable\b", "린트 무시"),
]

QUIET_IN_TESTS = ("타입 검사 무시", "린트 무시")
SUPPORTS_IMPORT_GRAPH = False


def resolve_command(cmd: list[str]) -> list[str]:
    """Windows 에서는 확장자 없는 명령(npm 등)을 shutil.which 로 해석해 shell=False 로 실행 가능하게 한다."""
    out = list(cmd)
    if os.name == "nt" and out and isinstance(out[0], str) and out[0] and not Path(out[0]).suffix:
        found = shutil.which(out[0])
        if found:
            out[0] = found
    return out


def import_graph(src_root: Path) -> list[dict]:
    """정적 import 그래프(G1 아키텍처 검사)는 generic 어댑터에서 지원하지 않는다."""
    del src_root
    raise NotImplementedError("generic 어댑터는 정적 import 그래프(G1 아키텍처 검사)를 지원하지 않습니다")


def is_test_path(rel: str) -> bool:
    """보수적인 언어 공용 테스트 경로 판별."""
    if not isinstance(rel, str) or not rel:
        return False
    norm = posixpath.normpath(rel.replace("\\", "/"))
    if norm.startswith("./"):
        norm = norm[2:]
    parts = norm.split("/")
    if any(p in ("test", "tests", "__tests__") for p in parts[:-1]) or norm in ("test", "tests", "__tests__"):
        return True
    return bool(_TEST_FILE_RE.search(parts[-1]))


def _best_effort_rel(raw_sf: str, base_root: Path) -> str:
    """LCOV SF 경로를 저장소 기준 상대 POSIX 경로로 최대한 단순화한다."""
    text = raw_sf.strip().replace("\\", "/")
    if text.startswith("//?/"):
        text = text[4:]
    base_posix = str(base_root).replace("\\", "/").rstrip("/")
    if base_posix.startswith("//?/"):
        base_posix = base_posix[4:]
    if _WIN_DRIVE_RE.match(text) and _WIN_DRIVE_RE.match(base_posix):
        if text.lower().startswith(base_posix.lower() + "/"):
            rel = posixpath.normpath(text[len(base_posix) + 1:])
            if rel == ".." or rel.startswith("../"):
                return f"<external>:{rel}"
            return rel
        return f"<external>:{posixpath.normpath(text)}"
    try:
        cand = Path(text)
        resolved = cand.resolve() if cand.is_absolute() else (base_root.resolve() / cand).resolve()
        return resolved.relative_to(base_root.resolve()).as_posix()
    except (OSError, ValueError):
        norm = posixpath.normpath(text)
        while norm.startswith("./"):
            norm = norm[2:]
        if norm == ".." or norm.startswith("../") or norm.startswith("/") or _WIN_DRIVE_RE.match(norm):
            return f"<external>:{norm}"
        return norm


def _safe_int(raw: str, default: int = 0) -> int:
    text = raw.strip()
    return int(text) if (text.isascii() and text.isdigit()) else default


def read_coverage(path: Path, *, root: Path | None = None) -> dict[str, dict[str, int]]:
    """참고용 LCOV 보고서를 최선 노력(best-effort)으로 읽는다.

    엄격한 LF/LH/BRF/BRH/FN 교차 검증을 하지 않으므로, 도구마다 조금씩 다른 LCOV 도
    오탐 없이 참고 수치로 읽는다.
    """
    base_root = root if root is not None else ROOT
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    merged: dict[str, dict[str, dict]] = {}
    key_by_canon: dict[str, str] = {}
    cur_key: str | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line == "end_of_record":
            cur_key = None
            continue
        if ":" not in line:
            continue
        tag, value = line.split(":", 1)
        if tag == "SF":
            rel = _best_effort_rel(value, base_root)
            canon = rel.lower() if os.name == "nt" else rel
            cur_key = key_by_canon.setdefault(canon, rel)
            merged.setdefault(cur_key, {"da": {}, "brda": {}})
        elif cur_key is None:
            continue
        elif tag == "DA":
            parts = value.split(",")
            if len(parts) >= 2:
                ln = _safe_int(parts[0])
                if ln >= 1:
                    da = merged[cur_key]["da"]
                    da[ln] = da.get(ln, 0) + _safe_int(parts[1])
        elif tag == "BRDA":
            parts = value.split(",")
            if len(parts) == 4:
                ln = _safe_int(parts[0])
                if ln >= 1:
                    taken = 0 if parts[3].strip() == "-" else _safe_int(parts[3])
                    bkey = (ln, parts[1].strip(), parts[2].strip())
                    brda = merged[cur_key]["brda"]
                    brda[bkey] = brda.get(bkey, 0) + taken

    return {
        k: {
            "lines_total": len(v["da"]),
            "lines_covered": sum(1 for h in v["da"].values() if h > 0),
            "branches_total": len(v["brda"]),
            "branches_covered": sum(1 for t in v["brda"].values() if t > 0),
        }
        for k, v in merged.items()
    }


def doctor(root: Path | None = None) -> list[tuple[str, bool, str]]:
    """config/gates.toml 과 generic 어댑터 호환성 및 실행 바이너리 존재 여부를 점검한다."""
    base = root if root is not None else ROOT
    gates_path = base / "config" / "gates.toml"
    checks: list[tuple[str, bool, str]] = []
    try:
        cfg = tomllib.loads(gates_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [("generic 설정", False, f"config/gates.toml 읽기 실패: {e}")]

    gates_cfg = cfg.get("gate", [])
    if "gate" in cfg and not isinstance(gates_cfg, list):
        return [("gates.toml 형식", False, "[[gate]] 배열 테이블이어야 합니다 ([gate] 단일 테이블 오타 확인)")]

    seen_bins: set[str] = set()
    for idx, gate in enumerate(gates_cfg):
        if not isinstance(gate, dict):
            checks.append((
                f"gates.toml 형식 (항목 {idx + 1})",
                False,
                "[[gate]] 항목은 테이블(dict)이어야 합니다",
            ))
            continue
        gid = str(gate.get("id", "?"))
        kind = str(gate.get("kind", ""))
        if kind in ("traceability", "mutation"):
            continue
        if kind == "architecture":
            checks.append((
                f"게이트 호환성 ({gid})",
                False,
                "generic 어댑터는 kind='architecture' 를 지원하지 않습니다 — config/gates.toml 을 확인하세요 (H10)",
            ))
            continue
        if kind == "coverage":
            report = str(gate.get("report", ""))
            if report.lower().endswith(".json"):
                checks.append((
                    f"커버리지 형식 ({gid})",
                    False,
                    f"{report}: generic 어댑터는 LCOV 보고서를 기대합니다 (.json 미지원)",
                ))
            continue
        cmds = gate.get("cmds") or ([gate["cmd"]] if gate.get("cmd") else [])
        for cmd in cmds:
            if not isinstance(cmd, list) or not cmd or not isinstance(cmd[0], str):
                continue
            if len(cmd) > 1 and cmd[0] == "python" and str(cmd[1]).replace("\\", "/").startswith("harness/"):
                continue
            bin_name = cmd[0]
            if bin_name in seen_bins:
                continue
            seen_bins.add(bin_name)
            found = shutil.which(bin_name)
            if not found and (base / bin_name).is_file():
                found = str((base / bin_name).resolve())
            checks.append((f"도구 {bin_name}", bool(found), found or "PATH 에서 찾을 수 없음"))

    if not checks:
        checks.append(("generic 호환성", True, "config/gates.toml 의 활성 게이트와 충돌 없음"))
    return checks
