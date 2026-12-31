"""하네스 테스트 범위 정의 및 자동 선택 엔진 (WO-H116, F3).

- 안 A 확정: 러너(tests/selftest_runner.py) 0줄 변경 불변성 보존.
- 항상 포함 5개(공개 내보내기 4개 + 문서 점검 1개), C3 계약 지도 기반 소스->사례 매핑(이름 검색 + 특수 결합),
  미매핑/전체 트리거 fallback, WO 머리말 테스트 범위 검증, 병합 직전 전체 selftest 증거 검증.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import selftest_telemetry

ALWAYS = (
    "check_docs_fresh_cases",
    "check_export_cases",
    "check_export_refs_cases",
    "check_h96_export_runner_cases",
)

FULL_TRIGGERS = (
    "tests/selftest_runner.py",
    "tests/selftest/harness_fixture.py",
)

SPECIAL = {
    "tests/test_scope.py": ("check_test_scope_cases",),
    "scripts/selftest_scope.py": ("check_test_scope_cases",),
}

UNOBSERVED_PREFIXES = ("dev/", "reports/", "scratch/")
UNOBSERVED_SUFFIXES = (".md", ".txt")


@dataclass(frozen=True)
class Classification:
    kind: str  # 'full', 'self', 'self_missing', 'special', 'name', 'unobserved', 'unmapped'
    stems: tuple[str, ...]
    reasons: tuple[str, ...]
    warning: str | None = None
    unmapped_path: str | None = None
    unobserved_path: str | None = None


@dataclass(frozen=True)
class Selection:
    stems: tuple[str, ...]
    full: bool
    always: tuple[str, ...]
    reasons: dict[str, tuple[str, ...]]
    unmapped: tuple[str, ...]
    unobserved: tuple[str, ...]
    warnings: tuple[str, ...]


def normalize_path(path: str | Path) -> str:
    s = str(path).replace("\\", "/")
    if s.startswith("./"):
        s = s[2:]
    return s


def all_stems(root: Path) -> tuple[str, ...]:
    st_dir = root / "tests" / "selftest"
    if not st_dir.exists():
        return ()
    return tuple(sorted(p.stem for p in st_dir.glob("check_*.py")))


def classify(path: str | Path, root: Path, test_texts: dict[str, str] | None = None) -> Classification:
    np = normalize_path(path)
    existing_stems = set(all_stems(root))

    # Path traversal / absolute path check
    if np.startswith("/") or (len(np) > 1 and np[1] == ":") or np.startswith("../") or "/../" in np:
        return Classification(kind="unmapped", stems=(), reasons=(), unmapped_path=np)

    # Rule 1: FULL_TRIGGERS
    if np in FULL_TRIGGERS:
        return Classification(kind="full", stems=(), reasons=())

    # Rule 2: Case itself
    if np.startswith("tests/selftest/check_") and np.endswith(".py"):
        stem = Path(np).stem
        if stem in existing_stems:
            return Classification(kind="self", stems=(stem,), reasons=("self",))
        else:
            return Classification(kind="self_missing", stems=(), reasons=(), warning=f"WARN SELF_MISSING: {np}")

    if test_texts is None:
        st_dir = root / "tests" / "selftest"
        test_texts = {}
        if st_dir.exists():
            for p in st_dir.glob("check_*.py"):
                try:
                    test_texts[p.stem] = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    test_texts[p.stem] = ""

    # Rule 3: Special binding
    if np in SPECIAL:
        stems_list: list[str] = []
        reasons_list: list[str] = []
        for s in SPECIAL[np]:
            if s in existing_stems:
                stems_list.append(s)
                reasons_list.append(f"special:{np}")
        if (np.startswith("harness/") or np.startswith("scripts/") or np.startswith("tests/") or np.startswith("board/")) and np.endswith(".py") and np.count("/") == 1:
            mod = Path(np).stem
            pat = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(mod) + r"(\.py)?(?![A-Za-z0-9_])")
            for s, txt in test_texts.items():
                if pat.search(txt) and s not in stems_list:
                    stems_list.append(s)
                    reasons_list.append(f"name:{np}")
        return Classification(kind="special", stems=tuple(sorted(stems_list)), reasons=tuple(reasons_list))

    # Rule 4: Name search for top-level harness/*.py, scripts/*.py, tests/*.py, or board/*.py
    if (np.startswith("harness/") or np.startswith("scripts/") or np.startswith("tests/") or np.startswith("board/")) and np.endswith(".py") and np.count("/") == 1:
        mod = Path(np).stem
        pat = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(mod) + r"(\.py)?(?![A-Za-z0-9_])")
        matched: list[str] = []
        for s, txt in test_texts.items():
            if pat.search(txt):
                matched.append(s)
        if matched:
            stems_sorted = tuple(sorted(matched))
            reasons_tuple = tuple(f"name:{np}" for _ in stems_sorted)
            return Classification(kind="name", stems=stems_sorted, reasons=reasons_tuple)
        else:
            return Classification(kind="unmapped", stems=(), reasons=(), unmapped_path=np)

    # Rule 5: Unobserved prefixes or suffixes
    if any(np.startswith(p) for p in UNOBSERVED_PREFIXES) or any(np.endswith(sfx) for sfx in UNOBSERVED_SUFFIXES):
        return Classification(kind="unobserved", stems=(), reasons=(), unobserved_path=np)

    # Rule 6: Unmapped
    return Classification(kind="unmapped", stems=(), reasons=(), unmapped_path=np)


def select(root: Path, changed: Iterable[str | Path]) -> Selection:
    existing_stems = set(all_stems(root))
    always_stems: list[str] = []
    warnings: list[str] = []

    for a in ALWAYS:
        if a in existing_stems:
            always_stems.append(a)
        else:
            warnings.append(f"WARN ALWAYS_MISSING: {a}")
    always_tuple = tuple(sorted(always_stems))

    # Read all test files for name search caching
    st_dir = root / "tests" / "selftest"
    test_texts: dict[str, str] = {}
    if st_dir.exists():
        for p in st_dir.glob("check_*.py"):
            try:
                test_texts[p.stem] = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                test_texts[p.stem] = ""

    selected_stems: set[str] = set()
    reasons_map: dict[str, set[str]] = {}
    for a in always_tuple:
        reasons_map.setdefault(a, set()).add("always")

    full = False
    unmapped: list[str] = []
    unobserved: list[str] = []

    # Deduplicate normalized paths while preserving order
    seen_paths: set[str] = set()
    normalized_changed: list[str] = []
    for raw in changed:
        norm = normalize_path(raw)
        if norm not in seen_paths:
            seen_paths.add(norm)
            normalized_changed.append(norm)

    for np in normalized_changed:
        cl = classify(np, root, test_texts=test_texts)
        if cl.warning:
            warnings.append(cl.warning)
        if cl.kind == "full":
            full = True
        elif cl.kind in ("self", "special", "name"):
            for s, r in zip(cl.stems, cl.reasons):
                selected_stems.add(s)
                reasons_map.setdefault(s, set()).add(r)
        elif cl.kind == "unobserved":
            if cl.unobserved_path and cl.unobserved_path not in unobserved:
                unobserved.append(cl.unobserved_path)
        elif cl.kind == "unmapped":
            full = True
            if cl.unmapped_path and cl.unmapped_path not in unmapped:
                unmapped.append(cl.unmapped_path)

    if full:
        final_stems = all_stems(root)
    else:
        final_stems = tuple(sorted(set(always_tuple) | selected_stems))

    final_reasons = {k: tuple(sorted(v)) for k, v in sorted(reasons_map.items())}

    return Selection(
        stems=final_stems,
        full=full,
        always=always_tuple,
        reasons=final_reasons,
        unmapped=tuple(sorted(unmapped)),
        unobserved=tuple(sorted(unobserved)),
        warnings=tuple(warnings),
    )


def render(selection: Selection, fmt: str) -> str:
    if fmt == "names":
        return " ".join(selection.stems)
    elif fmt == "lines":
        return "\n".join(selection.stems)
    elif fmt == "flags":
        if selection.full:
            return ""
        return f"--only {' '.join(selection.stems)}" if selection.stems else ""
    elif fmt == "json":
        doc = {
            "stems": list(selection.stems),
            "full": selection.full,
            "always": list(selection.always),
            "reasons": {k: list(v) for k, v in selection.reasons.items()},
            "unmapped": list(selection.unmapped),
            "unobserved": list(selection.unobserved),
            "warnings": list(selection.warnings),
        }
        return json.dumps(doc, ensure_ascii=False, indent=2)
    else:
        raise ValueError(f"알 수 없는 형식: {fmt}")


def changed_files(root: Path, base: str = "origin/main") -> list[str]:
    # 1. git diff --name-only -z --no-renames <base>...HEAD
    p1 = subprocess.run(
        ["git", "-c", "core.quotepath=false", "diff", "--name-only", "-z", "--no-renames", f"{base}...HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if p1.returncode != 0:
        raise ValueError(f"git diff {base}...HEAD 실패: {p1.stderr.strip()}")

    # 2. git diff --name-only -z --no-renames HEAD
    p2 = subprocess.run(
        ["git", "-c", "core.quotepath=false", "diff", "--name-only", "-z", "--no-renames", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if p2.returncode != 0:
        raise RuntimeError(f"git diff HEAD 실패: {p2.stderr.strip()}")

    # 3. git ls-files -z --others --exclude-standard
    p3 = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-files", "-z", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if p3.returncode != 0:
        raise RuntimeError(f"git ls-files 실패: {p3.stderr.strip()}")

    entries = p1.stdout.split("\0") + p2.stdout.split("\0") + p3.stdout.split("\0")
    seen: set[str] = set()
    result: list[str] = []
    for raw in entries:
        s = raw.replace("\\", "/")
        if s and s not in seen:
            seen.add(s)
            result.append(s)
    return result


SCOPE_LINE_RE = re.compile(r"^(\s*)-\s*(?:\*\*)?테스트 범위(?:\*\*)?\s*:\s*(.*)$")
CHECK_TOKEN_RE = re.compile(r"\b(check_[a-z0-9_]+)(?:\.py)?\b")


def parse_scope(text: str) -> tuple[str, ...] | None:
    # 1. 머리말은 첫 '## ' 앞까지
    header_lines: list[str] = []
    for line in text.splitlines():
        if line.startswith("## "):
            break
        header_lines.append(line)

    # 2. 범위 칸 찾기
    scope_idx = -1
    scope_indent = 0
    scope_inline_val = ""
    for idx, line in enumerate(header_lines):
        m = SCOPE_LINE_RE.match(line)
        if m:
            scope_idx = idx
            scope_indent = len(m.group(1))
            scope_inline_val = m.group(2).strip()
            break

    if scope_idx == -1:
        return None

    # 3. 값 모으기 (인라인 값 + 하위 중첩 줄)
    raw_lines: list[str] = []
    if scope_inline_val:
        raw_lines.append(scope_inline_val)

    for line in header_lines[scope_idx + 1 :]:
        if not line.strip():
            continue
        line_indent = len(line) - len(line.lstrip())
        if line_indent <= scope_indent:
            break
        raw_lines.append(line.strip())

    combined_text = "\n".join(raw_lines).strip()
    if not combined_text:
        return ()

    # 5. 전체 표기 검사: 백틱과 공백을 걷어낸 결과가 정확히 '전체'
    for rl in raw_lines:
        clean = rl.strip().strip("`").strip("-").strip("*").strip()
        if clean == "전체":
            return ("전체",)

    # 4. 토큰 추출 (자리표시자 <...> 제외)
    # Filter out placeholder expressions like <...>
    sanitized = re.sub(r"<[^>]*>", "", combined_text)
    tokens: set[str] = set()
    for m in CHECK_TOKEN_RE.finditer(sanitized):
        tokens.add(m.group(1))

    return tuple(sorted(tokens))


def check_wo(root: Path, text: str, changed: Iterable[str | Path], wo_name: str | None = None) -> tuple[bool, list[str], list[str]]:
    parsed = parse_scope(text)
    codes: list[str] = []
    lines: list[str] = []

    if parsed is None:
        return False, ["SCOPE_MISSING"], ["머리말에 '테스트 범위' 칸이 없음"]
    if parsed == ():
        return False, ["SCOPE_EMPTY"], ["'테스트 범위' 칸이 비어 있거나 유효한 사례 stem이 없음"]

    sel = select(root, changed)
    existing = set(all_stems(root))

    if parsed != ("전체",):
        unknown = [s for s in parsed if s not in existing]
        if unknown:
            codes.append("SCOPE_UNKNOWN_STEM")
            lines.extend([f"존재하지 않는 stem: {s}" for s in unknown])

        if sel.full:
            codes.append("SCOPE_NEEDS_FULL")
            lines.append(f"전체 실행 필요 (미매핑 또는 full 트리거: {sel.unmapped})")
        else:
            missing = set(sel.stems) - set(parsed)
            if missing:
                codes.append("SCOPE_INSUFFICIENT")
                lines.extend([f"누락된 필수 stem: {s}" for s in sorted(missing)])

    ok = len(codes) == 0
    if ok:
        target = f" {wo_name}" if wo_name else ""
        lines.append(f"PASS check-wo{target} stems={len(parsed)}")
    return ok, codes, lines


def check_merge(root: Path, wo_id: str) -> tuple[bool, list[str], list[str], list[str]]:
    if not selftest_telemetry.WO_PATTERN.fullmatch(wo_id):
        raise ValueError(f"유효하지 않은 WO_ID: {wo_id}")

    p_head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if p_head.returncode != 0:
        raise RuntimeError(f"HEAD 확인 실패: {p_head.stderr.strip()}")
    current_head = p_head.stdout.strip()

    events_path = root / "reports" / "events.jsonl"
    if not events_path.exists():
        return False, ["NO_RUN"], ["events.jsonl 파일 없음"], []

    valid_events: list[dict] = []
    warnings: list[str] = []

    try:
        with open(events_path, "r", encoding="utf-8", errors="replace") as fp:
            for line_no, line in enumerate(fp, start=1):
                raw = line.strip()
                if not raw:
                    continue
                try:
                    doc = json.loads(raw)
                except Exception:
                    warnings.append(f"WARN BAD_LINE: {line_no}")
                    continue

                if not isinstance(doc, dict):
                    warnings.append(f"WARN BAD_LINE: {line_no}")
                    continue

                if doc.get("kind") == "selftest_run" and doc.get("wo") == wo_id:
                    try:
                        selftest_telemetry.validate_event(doc)
                        valid_events.append(doc)
                    except Exception as ex:
                        warnings.append(f"WARN BAD_EVENT: {line_no} {ex}")
    except OSError as e:
        return False, ["NO_RUN"], [f"events.jsonl 읽기 실패: {e}"], warnings

    if not valid_events:
        return False, ["NO_RUN"], [f"{wo_id} 실행 이벤트 없음"], warnings

    # 유효 이벤트 중 head == 현재 HEAD 인 마지막 이벤트
    matching_head_events = [ev for ev in valid_events if ev.get("head") == current_head]
    if not matching_head_events:
        last_ev = valid_events[-1]
        last_sha = str(last_ev.get("head", ""))[:12]
        return False, ["HEAD_MISMATCH"], [f"HEAD 불일치 (현재 HEAD={current_head[:12]}, 마지막 실행={last_sha})"], warnings

    target_ev = matching_head_events[-1]

    codes: list[str] = []
    lines: list[str] = []

    st_dir = root / "tests" / "selftest"
    total = len(list(st_dir.glob("check_*.py"))) if st_dir.exists() else 0
    existing_stems = set(all_stems(root))

    planned = target_ev.get("planned", 0)
    executed = target_ev.get("executed", 0)
    if not (planned == executed == total):
        codes.append("PARTIAL_RUN")
        lines.append(f"부분 실행 (planned={planned}, executed={executed}, total={total})")

    files_list = target_ev.get("files", [])
    ev_names = {f.get("name") for f in files_list if isinstance(f, dict)}
    if ev_names != existing_stems:
        codes.append("FILESET_MISMATCH")
        lines.append("실행된 파일 집합이 현재 존재하는 전체 stem 집합과 불일치")

    if any(f.get("status") != "OK" for f in files_list if isinstance(f, dict)):
        codes.append("NONZERO_EXIT")
        lines.append("개별 검사 중 실패/타임아웃 존재")

    if target_ev.get("completed") is not True:
        codes.append("NOT_COMPLETED")
        lines.append("러너 미완료 (completed != True)")

    if target_ev.get("stopped") is not False:
        codes.append("STOPPED")
        lines.append("러너 강제 중단 (stopped != False)")

    if target_ev.get("exit_code") != 0:
        if "NONZERO_EXIT" not in codes:
            codes.append("NONZERO_EXIT")
        lines.append(f"러너 종료 코드 비정상: {target_ev.get('exit_code')}")

    ok = len(codes) == 0
    if ok:
        run_id = target_ev.get("run_id", "")
        lines.append(f"PASS check-merge {wo_id} head={current_head[:12]} run={run_id} files={total}")

    return ok, codes, lines, warnings
