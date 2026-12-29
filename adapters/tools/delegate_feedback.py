"""격리 위임 피드백 루프 도구 (HW-21).

표준 라이브러리 전용, Windows · Linux 공통 CLI.
깨끗한 주 작업 트리의 HEAD 에서 격리 저장소를 만들고, 최대 N회까지
  작업자 실행 → 허용 쓰기 경로만 주 트리에 복사 → run_gates.py --feedback 실행 →
  try/finally 원복 → 실패 요약(G3 · cover · % 제외) 전달
루프를 돌린 뒤, 허용 쓰기 패치와 job record JSON 을 기록한다.

모델 · 세션 (WO-H242): --model · --effort 를 생략하면 config/agents.toml 의 [agents.<--agent>] model · effort 를
worker-cmd 의 {model} · {effort} 자리에 넣는다(비면 자리와 바로 앞 옵션을 빼 작업자 기본값). --session-mode 를 생략하면
[sessions].implementer: continue → 이어서, new → 새 세션, auto → 이어 쓸 수 있는 작업자면 이어서, 설정 없음 → 새 세션.
작업자가 한도(quota · limit)로 실패하면 같은 에이전트의 fallback 모델로 한 줄 알림 뒤 같은 회차를 다시 돌린다(회차를 쓰지 않음,
이어 쓰던 세션은 새로). fallback 이 비면 멈춘다. 지시서 머리말(risk · 위험도) 또는 slices.toml risk 가 높음이면 멈추고
묻는다(--fallback-ok 로 동의). 다음 실행은 늘 주 모델부터.

종료 코드: 0 PASS, 1 FAIL, 2 입력 · 환경 오류
"""

from __future__ import annotations

import contextlib
import argparse
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

FAILURE_MARKERS = (
    "error",
    "fail",
    "assert",
    "traceback",
    "exception",
    "violation",
    "오류",
    "실패",
    "위반",
    "expected",
    "got",
)

OPTIONAL_REPORT_CLEANUP_FILES = ("coverage.json", "junit.xml")
MAX_LINES_PER_GATE = 40
KEEP_BRANCHES_NOTE = "명세가 요구하는 분기는 지우지 말고 보고"
SESSION_CONTINUE_NOTE = "기억이 아니라 지금 파일을 다시 읽어라."

_COV_MISSING_COL = r"(?:->|exit|[\d,\-\s])+"
_COV_TABLE_HEADER_RE = re.compile(
    r"^\s*(?:-{3,}\s*coverage\b.*-{3,}|Name\s+Stmts\s+Miss\b.*\bCover\b)\s*$",
    re.IGNORECASE,
)
_COV_TABLE_EXIT_RE = re.compile(
    r"^\s*(?:={3,}|FAILED\s+|ERROR\s+(?!:\s*Coverage\b)|E\s{2,}|AssertionError\b|Traceback\b)",
)
_COV_SUMMARY_LINE_RE = re.compile(
    r"(?:"
    r"^\s*-{3,}\s*coverage\b"
    r"|^\s*Name\s+Stmts\s+Miss\b"
    r"|^\s*coverage\s*[:=].*\d+(?:\.\d+)?%"
    r"|(?:^|[:\s])(?:total|branch|line|statement|function)\s+coverage\b.*\d+(?:\.\d+)?%"
    r"|^\s*(?:(?:FAIL|ERROR)\s*:?\s+)?Required\s+test\s+coverage\b"
    r"|^\s*(?:(?:FAIL|ERROR)\s*:?\s+)?Coverage\s+failure\s*:.*fail[-_]under"
    r"|^\s*TOTAL\s+\d+\s+\d+.*\d+(?:\.\d+)?%"
    rf"|^\s*\S+\s+\d+\s+\d+(?:\s+\d+){{0,2}}\s+\d+(?:\.\d+)?%(?:\s+{_COV_MISSING_COL})?$"
    r"|^\s*Coverage\s+(?:XML|HTML|JSON)\s+written\b"
    r"|^\s*\d+\s+files?\s+skipped\b"
    r"|^\s*(?:fail_under|min_branch_percent|min_function_percent|cov-fail-under)\b"
    r"|^\s*(?:커버리지|분기\s*커버리지|함수\s*커버리지)\s*[:=\s]?\s*\d"
    r")",
    re.IGNORECASE,
)
_COV_TABLE_SEP_RE = re.compile(r"^\s*-{3,}\s*$")
_COV_TABLE_ROW_RE = re.compile(
    rf"^\s*\S+\s+\d+\s+\d+.*\d+(?:\.\d+)?%\s*(?:{_COV_MISSING_COL})?$",
    re.IGNORECASE,
)


def _strip_coverage_lines(raw_text: str) -> list[str]:
    """커버리지 요약 표 · 커버리지 수치 줄만 제거하고 실패 이름 · 기대값 · 실제값은 보존한다 (HD-24)."""
    out: list[str] = []
    in_cov_table = False
    for ln in raw_text.splitlines():
        if not ln.strip():
            continue
        if _COV_TABLE_HEADER_RE.match(ln):
            in_cov_table = True
            continue
        if in_cov_table:
            if _COV_TABLE_EXIT_RE.match(ln):
                in_cov_table = False
            elif (
                _COV_TABLE_SEP_RE.match(ln)
                or _COV_SUMMARY_LINE_RE.search(ln)
                or _COV_TABLE_ROW_RE.match(ln)
            ):
                continue
            else:
                in_cov_table = False
        if _COV_SUMMARY_LINE_RE.search(ln):
            continue
        out.append(ln)
    return out


def _is_coverage_gate(gate: dict[str, Any]) -> bool:
    return str(gate.get("id", "")) == "G3" or gate.get("kind") == "coverage"


def summarize_feedback(report_doc: dict[str, Any]) -> str:
    """피드백 보고서를 작업자 전달용으로 요약한다. G3 · 커버리지 표/수치 줄만 제외 (HD-24)."""
    if report_doc.get("passed"):
        return "PASS"
    sections: list[str] = []
    gates = report_doc.get("gates", [])
    if not isinstance(gates, list):
        gates = []
    for g in gates:
        if not isinstance(g, dict):
            continue
        if g.get("passed"):
            continue
        if _is_coverage_gate(g):
            continue
        gid = str(g.get("id", ""))
        raw = g.get("detail")
        if raw is None:
            raw_text = ""
        elif isinstance(raw, list):
            raw_text = "\n".join(str(x) for x in raw)
        else:
            raw_text = str(raw)
        non_empty = _strip_coverage_lines(raw_text)
        matched = [
            ln for ln in non_empty if any(m in ln.lower() for m in FAILURE_MARKERS)
        ]
        chosen = (matched if matched else non_empty)[:MAX_LINES_PER_GATE]
        if chosen:
            sections.append(f"[{gid}] " + "\n".join(chosen))
        else:
            sections.append(f"[{gid}] 실패")
    return "\n\n".join(sections) if sections else "FAIL"


def _format_raw_findings(report_doc: dict[str, Any]) -> str:
    """커버리지(G3 · 커버리지 표/수치)만 제거한 원문 지적 텍스트를 반환한다."""
    if report_doc.get("passed"):
        return "PASS"
    sections: list[str] = []
    gates = report_doc.get("gates", [])
    if not isinstance(gates, list):
        gates = []
    for g in gates:
        if not isinstance(g, dict) or g.get("passed") or _is_coverage_gate(g):
            continue
        gid = str(g.get("id", ""))
        raw = g.get("detail")
        if raw is None:
            raw_text = ""
        elif isinstance(raw, list):
            raw_text = "\n".join(str(x) for x in raw)
        else:
            raw_text = str(raw)
        lines = _strip_coverage_lines(raw_text)
        if lines:
            sections.append(f"[{gid}]\n" + "\n".join(lines))
        else:
            sections.append(f"[{gid}] 실패")
    return "\n\n".join(sections) if sections else "FAIL"


def _failure_cause_signature(report_doc: dict[str, Any], summary: str) -> str:
    """같은 원인 2회 연속 거부 판정을 위한 정규화 서명을 만든다."""
    gates = report_doc.get("gates", [])
    gate_ids: list[str] = []
    if isinstance(gates, list):
        for g in gates:
            if isinstance(g, dict) and not g.get("passed") and not _is_coverage_gate(g):
                gate_ids.append(str(g.get("id", "")))
    norm_lines = sorted({re.sub(r"\s+", " ", ln.strip()) for ln in summary.splitlines() if ln.strip()})
    if not gate_ids and not norm_lines:
        return "FAIL"
    return hashlib.sha256(
        json.dumps({"gates": sorted(set(gate_ids)), "lines": norm_lines}, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _norm_rel(raw: str) -> str:
    s = raw.strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.rstrip("/")


def _is_safe_rel(rel: str) -> bool:
    if not rel:
        return False
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        return False
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    if parts[0] == ".git":
        return False
    return True


def _is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _has_symlink_parent(base: Path, rel: str) -> bool:
    cur = base
    for part in Path(rel).parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def _has_symlink_in_path(base: Path, rel: str) -> bool:
    cur = base
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def _hash_lf(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _flatten(groups: list[list[str]]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for grp in groups:
        for item in grp:
            rel = _norm_rel(item)
            if rel and rel not in seen:
                seen.add(rel)
                out.append(rel)
    return out


_SLICE_HEADER_RE = re.compile(r"""^\s*slice\s*:\s*([A-Za-z0-9_.\-`"' ]+?)\s*$""")
_RISK_HEADER_RE = re.compile(r"""(?:\brisk|위험도)\s*[:：=]?\s*[`"'*]*\s*(?:high|높음)(?![A-Za-z])""", re.IGNORECASE)
_SAFE_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _load_models_lib():
    """모델 · 세션 설정 읽기 (WO-H242, 같은 폴더 harness_models.py). 없으면 None — 설정 없이 예전처럼 돈다."""
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    try:
        import harness_models  # type: ignore
    except Exception:
        return None
    return harness_models


def _load_find_cli():
    """공통 실행 파일 탐색 모듈 (WO-H246, 같은 폴더 find_cli.py)."""
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import find_cli  # type: ignore

    return find_cli


def _load_proc_tree():
    """공통 프로세스 트리 종료 모듈 (WO-H250, 같은 폴더 proc_tree.py)."""
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import proc_tree  # type: ignore

    return proc_tree


def _load_run_tokens():
    """실행이 쓴 토큰을 읽는 모듈 (WO-H252, 이 폴더의 run_tokens.py). 없으면 None."""
    if str(Path(__file__).resolve().parent) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import run_tokens  # type: ignore
    except Exception:
        return None
    return run_tokens


def _load_live_runs():
    """작업 현황판 실행 기록 모듈 (WO-H251, harness/live_runs.py). 없으면 None."""
    harness_dir = str(Path(__file__).resolve().parents[2] / "harness")
    if harness_dir not in sys.path:
        sys.path.insert(0, harness_dir)
    try:
        import live_runs  # type: ignore
    except Exception:
        return None
    return live_runs


def _parse_round_int(raw: str) -> int | None:
    m = re.match(r"^r?(\d+)$", (raw or "").strip(), re.IGNORECASE)
    return int(m.group(1)) if m else None


def resolve_worker_bin(exe: str) -> str:
    return _load_find_cli().find_cli(exe).path or exe


def _wo_high_risk(text: str) -> bool:
    """지시서 머리말(첫 '## ' 앞)에 risk · 위험도 가 high | 높음 이라고 적혔는가 (한도 초과 대체 전 사용자 확인용)."""
    for line in text.splitlines():
        if line.startswith("## "):
            break
        if _RISK_HEADER_RE.search(line):
            return True
    return False


def _slice_high_risk(root: Path, slice_id: str) -> bool:
    """config/slices.toml 의 [slice.<id>].risk 가 high | 높음 인가 (new_slice.py --risk 가 남기는 값)."""
    if not slice_id:
        return False
    try:
        doc = tomllib.loads((root / "config" / "slices.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False
    entry = (doc.get("slice") or {}).get(slice_id)
    return isinstance(entry, dict) and str(entry.get("risk", "")).strip().lower() in ("high", "높음")


def _extract_brief_slice(text: str) -> str:
    """지시서 첫 '## ' 제목 앞 머리말에서 slice: 값을 추출한다 (HW-28)."""
    for line in text.splitlines():
        if line.startswith("## "):
            break
        candidate = line.split("#", 1)[0] if "#" in line else line
        m = _SLICE_HEADER_RE.match(candidate)
        if not m:
            continue
        val = m.group(1).strip().strip("`\"'").strip()
        if not val or val.startswith("-"):
            return ""
        return val
    return ""


_WRITE_SUBHEADING_RE = re.compile(
    r"(쓸\s*수\s*있는\s*파일|쓰기\s*허용|수정\s*가능|허용\s*쓰기|만들\s*파일|쓰기)",
)
_NON_WRITE_SUBHEADING_RE = re.compile(
    r"(읽|API|검증|계산\s*규칙|규칙|예외|완료|금지|하지\s*않는)",
    re.IGNORECASE,
)
_NON_PATH_CHARS_RE = re.compile(r"[()<>=\s,;:{}]")
_PATH_FENCE_LANGS = frozenset({"", "text", "plaintext", "txt"})
_KNOWN_BARE_FILENAMES = frozenset({
    "makefile", "dockerfile", "license", "readme", "justfile",
    "procfile", "rakefile", "gemfile", "pipfile", "vagrantfile",
})
_KNOWN_FILE_EXTS = frozenset({
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".json", ".toml", ".yaml", ".yml", ".md", ".txt", ".ini", ".cfg",
    ".conf", ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd", ".css",
    ".scss", ".html", ".htm", ".svg", ".xml", ".sql", ".go", ".rs",
    ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php",
    ".swift", ".lock", ".csv", ".tsv", ".env", ".gitignore",
})
_LIST_MARKER_RE = re.compile(r"^(?:[-*•]|\d+[.)])\s+")


def _is_file_like_no_slash(rel: str) -> bool:
    low = rel.lower()
    if low in _KNOWN_BARE_FILENAMES:
        return True
    if rel.startswith(".") and re.fullmatch(r"\.[a-z0-9._-]+", low):
        return True
    if "." not in rel:
        return False
    ext = "." + low.rsplit(".", 1)[1]
    return ext in _KNOWN_FILE_EXTS


def _is_candidate_path(rel: str, *, allow_bare: bool) -> bool:
    if not _is_safe_rel(rel):
        return False
    if _NON_PATH_CHARS_RE.search(rel):
        return False
    if rel.startswith("@"):
        return False
    if not allow_bare and "/" not in rel and not _is_file_like_no_slash(rel):
        return False
    return True


def _extract_section_paths(text: str, section_num: int) -> list[str]:
    start_re = re.compile(rf"^##\s+{section_num}\.", re.MULTILINE)
    next_re = re.compile(rf"^##\s+{section_num + 1}\.", re.MULTILINE)
    m_start = start_re.search(text)
    if not m_start:
        return []
    rest = text[m_start.end() :]
    m_next = next_re.search(rest)
    if m_next:
        body = rest[: m_next.start()]
    else:
        m_any = re.search(r"^##\s+", rest, re.MULTILINE)
        body = rest[: m_any.start()] if m_any else rest

    in_write_subsection = False
    if section_num == 3:
        sub_matches = list(re.finditer(r"^###\s+([^\r\n]+)", body, re.MULTILINE))
        if sub_matches:
            selected_body = ""
            for idx, m in enumerate(sub_matches):
                heading_core = re.sub(r"\([^)]*\)", "", m.group(1)).strip()
                if _WRITE_SUBHEADING_RE.search(heading_core) and not _NON_WRITE_SUBHEADING_RE.search(heading_core):
                    seg_start = m.end()
                    seg_end = sub_matches[idx + 1].start() if idx + 1 < len(sub_matches) else len(body)
                    selected_body += "\n" + body[seg_start:seg_end]
                    in_write_subsection = True
            if in_write_subsection:
                body = selected_body
            else:
                preamble = body[: sub_matches[0].start()]
                if preamble.strip():
                    body = preamble
                else:
                    return []

    found: list[str] = []
    seen: set[str] = set()
    in_fence = False
    fence_marker = ""
    fence_is_path_block = False
    prose_lines: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if not in_fence:
            m_open = re.match(r"^(`{3,}|~{3,})([^\r\n]*)$", stripped)
            if m_open:
                in_fence = True
                fence_marker = m_open.group(1)[0] * len(m_open.group(1))
                lang = m_open.group(2).strip().split()[0].lower() if m_open.group(2).strip() else ""
                fence_is_path_block = lang in _PATH_FENCE_LANGS
                continue
            prose_lines.append(line)
        else:
            if re.match(rf"^{re.escape(fence_marker)}+\s*$", stripped):
                in_fence = False
                fence_marker = ""
                fence_is_path_block = False
                continue
            if not fence_is_path_block or not stripped or stripped.startswith("#"):
                continue
            item = _LIST_MARKER_RE.sub("", stripped)
            if not item:
                continue
            token = re.split(r"\s+|\(", item, maxsplit=1)[0].strip("`")
            rel = _norm_rel(token)
            if _is_candidate_path(rel, allow_bare=(in_write_subsection or section_num != 3)) and rel not in seen:
                seen.add(rel)
                found.append(rel)

    for raw in re.findall(r"`([^`\r\n]+)`", "\n".join(prose_lines)):
        rel = _norm_rel(raw)
        if not _is_candidate_path(rel, allow_bare=(section_num != 3)) or rel in seen:
            continue
        seen.add(rel)
        found.append(rel)
    return found


def _is_case_insensitive_root(root: Path) -> bool:
    harness_dir = str(Path(__file__).resolve().parents[2] / "harness")
    if harness_dir not in sys.path:
        sys.path.insert(0, harness_dir)
    try:
        import paths as harness_paths  # type: ignore

        return bool(harness_paths.is_case_insensitive_fs(root))
    except Exception:
        return os.name == "nt"


def _find_locked_write(root: Path, writes: list[str]) -> tuple[str, str] | None:
    ci = _is_case_insensitive_root(root)

    def _key(p: str) -> str:
        return p.lower() if ci else p

    lock_rel = "config/test_lock.json"
    locked_keys: set[str] = set()
    lock_file = root / lock_rel
    if lock_file.is_file():
        try:
            lock_doc = json.loads(lock_file.read_text(encoding="utf-8"))
        except Exception as err:
            return lock_rel, f"config/test_lock.json 파싱 실패: {err}"
        if isinstance(lock_doc, dict):
            nested_locked = lock_doc.get("locked")
            if isinstance(nested_locked, dict):
                for k in nested_locked:
                    locked_keys.add(_key(_norm_rel(str(k))))
            for k, v in lock_doc.items():
                if k == "locked" and isinstance(v, dict):
                    continue
                locked_keys.add(_key(_norm_rel(str(k))))

    locked_globs: list[str] = []
    gates_file = root / "config/gates.toml"
    if gates_file.is_file():
        try:
            gates_doc = tomllib.loads(gates_file.read_text(encoding="utf-8"))
            harness_cfg = gates_doc.get("harness")
            raw_globs = harness_cfg.get("locked", ["tests/**"]) if isinstance(harness_cfg, dict) else ["tests/**"]
            if isinstance(raw_globs, list):
                locked_globs = [str(g) for g in raw_globs if isinstance(g, str)]
        except Exception:
            locked_globs = ["tests/**"]

    for rel in writes:
        norm = _norm_rel(rel)
        key = _key(norm)
        if key == _key(lock_rel):
            return norm, "잠금 파일(config/test_lock.json)은 허용 쓰기 경로에 포함할 수 없습니다."
        if key in locked_keys:
            return norm, "잠긴 테스트 파일은 허용 쓰기 경로에 포함할 수 없습니다."
        if any(fnmatch.fnmatchcase(key, _key(_norm_rel(g))) for g in locked_globs):
            return norm, "잠금 glob 대상 경로는 허용 쓰기 경로에 포함할 수 없습니다."
    return None


def _match_glob(rel: str, pattern: str, *, case_insensitive: bool | None = None) -> bool:
    path = _norm_rel(rel)
    pat = _norm_rel(pattern)
    ci = (os.name == "nt") if case_insensitive is None else case_insensitive
    if ci:
        path = path.lower()
        pat = pat.lower()
    p_parts = PurePosixPath(path).parts if path else ()
    g_parts = PurePosixPath(pat).parts if pat else ()
    memo: dict[tuple[int, int], bool] = {}

    def _rec(pi: int, gi: int) -> bool:
        key = (pi, gi)
        cached = memo.get(key)
        if cached is not None:
            return cached
        if gi == len(g_parts):
            res = pi == len(p_parts)
        else:
            seg = g_parts[gi]
            if seg == "**":
                if gi == len(g_parts) - 1:
                    res = pi < len(p_parts)
                else:
                    res = _rec(pi, gi + 1) or (pi < len(p_parts) and _rec(pi + 1, gi))
            elif pi == len(p_parts):
                res = False
            else:
                res = fnmatch.fnmatchcase(p_parts[pi], seg) and _rec(pi + 1, gi + 1)
        memo[key] = res
        return res

    return _rec(0, 0)


def _find_role_disallowed_write(root: Path, writes: list[str]) -> str | None:
    roles_file = root / "config" / "roles.toml"
    if not roles_file.is_file():
        return None
    try:
        roles_doc = tomllib.loads(roles_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        raise ValueError(f"config/roles.toml 파싱 실패: {err}") from err
    roles_tbl = roles_doc.get("roles")
    if not isinstance(roles_tbl, dict):
        return None
    impl_cfg = roles_tbl.get("implementer")
    if not isinstance(impl_cfg, dict):
        return None
    raw_allow = impl_cfg.get("allow")
    raw_deny = impl_cfg.get("deny")
    allow = [g for g in raw_allow if isinstance(g, str)] if isinstance(raw_allow, list) else []
    deny = [g for g in raw_deny if isinstance(g, str)] if isinstance(raw_deny, list) else []
    ci = _is_case_insensitive_root(root)
    for rel in writes:
        norm = _norm_rel(rel)
        if any(_match_glob(norm, g, case_insensitive=ci) for g in deny):
            return norm
        if allow and not any(_match_glob(norm, g, case_insensitive=ci) for g in allow):
            return norm
    return None


def _run_git(cwd: Path, *args: str, text: bool = True) -> subprocess.CompletedProcess[Any]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=text,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
    )


def _run_iso_git(
    git_dir: Path,
    work_dir: Path,
    *args: str,
    text: bool = True,
) -> subprocess.CompletedProcess[Any]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.fsmonitor=false",
            "-c",
            f"core.hooksPath={os.devnull}",
            f"--git-dir={git_dir}",
            f"--work-tree={work_dir}",
            *args,
        ],
        cwd=str(work_dir),
        capture_output=True,
        text=text,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
    )


def _staged_symlink_paths(git_dir: Path, work_dir: Path, paths: list[str]) -> set[str]:
    if not paths:
        return set()
    p = _run_iso_git(git_dir, work_dir, "ls-files", "-s", "-z", "--", *paths, text=False)
    if p.returncode != 0:
        return set()
    symlinks: set[str] = set()
    for entry in p.stdout.split(b"\0"):
        if not entry:
            continue
        meta, sep, raw_path = entry.partition(b"\t")
        if not sep:
            continue
        mode = meta.split(b" ", 1)[0]
        if mode == b"120000":
            symlinks.add(_norm_rel(raw_path.decode("utf-8", errors="surrogateescape")))
    return symlinks


def _split_worker_cmd(worker_cmd: str) -> list[str]:
    tokens = shlex.split(worker_cmd, posix=(os.name != "nt"))
    if os.name == "nt":
        unquoted: list[str] = []
        for tok in tokens:
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
                tok = tok[1:-1]
            unquoted.append(tok)
        tokens = unquoted
    if not tokens:
        raise ValueError("--worker-cmd 가 비어 있습니다.")
    return tokens


_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SIDE_SESSION_RE = re.compile(r"^session\s+id\s*:\s*([A-Za-z0-9][A-Za-z0-9._-]{0,127})\s*$", re.IGNORECASE | re.MULTILINE)
_CODEX_EXEC_VALUE_OPTS = frozenset({
    "-c", "--config", "-i", "--image", "-m", "--model", "-p", "--profile",
    "-s", "--sandbox", "-C", "--cd", "--add-dir", "--color",
    "--output-schema", "-o", "--output-last-message", "--enable", "--disable",
    "--env", "--remote", "--remote-auth-token-env", "--local-provider",
    "--thread-source", "--cyber-access-program",
})


def _validate_session_id(val: object) -> str:
    if not isinstance(val, str):
        return ""
    s = val.strip()
    return s if _SAFE_SESSION_ID_RE.fullmatch(s) else ""


def _parse_structured_json(text: str) -> list[dict[str, Any]] | None:
    """전체 stdout 이 JSON 객체이거나 모든 비어있지 않은 줄이 JSON 객체일 때만 파싱한다."""
    stripped = text.strip()
    if not stripped:
        return None
    if stripped.startswith("{"):
        try:
            doc = json.loads(stripped)
            if isinstance(doc, dict):
                return [doc]
        except Exception:
            pass
    objs: list[dict[str, Any]] = []
    for ln in stripped.splitlines():
        s = ln.strip()
        if not s:
            continue
        if not s.startswith("{"):
            return None
        try:
            doc = json.loads(s)
        except Exception:
            return None
        if not isinstance(doc, dict):
            return None
        objs.append(doc)
    return objs if objs else None


def _extract_text_from_json_obj(obj: dict[str, Any]) -> str:
    item = obj.get("item")
    if isinstance(item, dict) and item.get("type") in ("agent_message", "message"):
        txt = item.get("text")
        if isinstance(txt, str) and txt.strip():
            return txt.strip()
        content = item.get("content")
        if isinstance(content, list):
            parts = [
                str(b.get("text", "")).strip()
                for b in content
                if isinstance(b, dict) and b.get("type") in ("text", "output_text") and isinstance(b.get("text"), str)
            ]
            joined = "\n".join(p for p in parts if p)
            if joined:
                return joined
    for key in ("response", "final_message", "result", "message", "text", "content"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, list):
            parts = [
                str(b.get("text", "")).strip()
                for b in val
                if isinstance(b, dict) and b.get("type") in ("text", "output_text") and isinstance(b.get("text"), str)
            ]
            joined = "\n".join(p for p in parts if p)
            if joined:
                return joined
    return ""


def _extract_worker_response(stdout: str, stderr: str) -> str:
    """작업자 표준출력(JSON/JSONL 래퍼 포함)에서 사람이 읽을 실제 응답 텍스트를 추출한다."""
    objs = _parse_structured_json(stdout)
    if objs is not None:
        for obj in reversed(objs):
            extracted = _extract_text_from_json_obj(obj)
            if extracted:
                return extracted
    if stdout.strip():
        return stdout.strip()
    if stderr.strip():
        return stderr.strip()
    return ""


def _extract_session_id(stdout: str, stderr: str) -> str:
    """작업자 출력에서 안전한 세션/대화 ID 를 추출한다 (플래그 주입 방지)."""
    objs = _parse_structured_json(stdout)
    if objs is not None:
        for obj in objs:
            if obj.get("type") == "thread.started":
                sid = _validate_session_id(obj.get("thread_id"))
                if sid:
                    return sid
        for obj in reversed(objs):
            for key in ("conversation_id", "session_id", "thread_id"):
                sid = _validate_session_id(obj.get(key))
                if sid:
                    return sid
    combined = f"{stdout}\n{stderr}"
    m_side = _SIDE_SESSION_RE.search(combined)
    if m_side:
        sid = _validate_session_id(m_side.group(1))
        if sid:
            return sid
    for ln in combined.splitlines():
        if re.search(r"\b(?:WARN|subagent)\b", ln, re.IGNORECASE):
            continue
        m = re.search(
            r"\b(?:conversation_id|session_id|thread_id)\s*[:=]\s*['\"]?([^\s'\"]+)['\"]?",
            ln,
        )
        if m:
            sid = _validate_session_id(m.group(1))
            if sid:
                return sid
    return ""


_TOP_STATUS_LINE_RE = re.compile(
    r"^(?:[-*]\s+)?(?:\*\*|`)?status(?:\*\*|`)?\s*:\s*[`'\"]?([A-Za-z_]+)[`'\"]?\s*(?:#.*)?$",
    re.IGNORECASE,
)
_BLOCKED_HEADER_RE = re.compile(r"^BLOCKED\s*:", re.IGNORECASE | re.MULTILINE)
_DISPUTE_HEADER_RE = re.compile(
    r"^(?:dispute|finding_dispute|review_dispute)\s*:",
    re.IGNORECASE | re.MULTILINE,
)
_DISPUTE_PATTERNS = (
    re.compile(
        r"(?:지적|검토\s*지적|게이트\s*지적|리뷰\s*지적|finding)"
        r"\s*(?:(?:사항|내용)?\s*(?:이|은|는|가)|is|was|are|were)?\s*"
        r"(?:사실과\s*다[르름]|사실이\s*아[니님]|틀렸|틀리다|오탐|잘못됐|잘못됨|factually\s+(?:wrong|incorrect))",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bdispute(?:s|d)?\s+(?:this|the)\s+(?:review\s+|gate\s+)?finding\b",
        re.IGNORECASE,
    ),
)


def _parse_top_level_status(response_text: str, raw_stdout: str = "") -> str | None:
    for ln in response_text.splitlines():
        if not ln or ln[0] in (" ", "\t"):
            continue
        m = _TOP_STATUS_LINE_RE.match(ln)
        if m:
            return m.group(1).lower()
    if raw_stdout:
        objs = _parse_structured_json(raw_stdout)
        if objs is not None:
            for obj in reversed(objs):
                ev_type = str(obj.get("type", "")).strip().lower()
                if ev_type.startswith(("turn.", "thread.", "item.")):
                    continue
                raw_st = obj.get("status")
                if isinstance(raw_st, str):
                    st = raw_st.strip().lower()
                    if st in ("blocked", "disputed", "done"):
                        return st
    return None


def _detect_worker_stop_signal(response_text: str, raw_stdout: str = "") -> tuple[str | None, str]:
    """작업자 응답에서 blocked 보고 또는 지적 사실 오류 이의 제기를 탐지한다."""
    if not response_text.strip():
        return None, ""
    top_status = _parse_top_level_status(response_text, raw_stdout=raw_stdout)
    if top_status == "blocked" or _BLOCKED_HEADER_RE.search(response_text):
        return "blocked", "구현자가 blocked 를 보고했습니다."
    if top_status == "disputed" or _DISPUTE_HEADER_RE.search(response_text):
        return "dispute", "구현자가 지적의 사실 오류를 제기했습니다."
    if top_status == "done":
        return None, ""
    for pat in _DISPUTE_PATTERNS:
        m = pat.search(response_text)
        if m:
            return "dispute", f"구현자가 지적의 사실 오류를 제기했습니다: {m.group(0).strip()}"
    return None, ""


def _resolve_session_backend(explicit_backend: str, template_argv: list[str]) -> str:
    if explicit_backend in ("agy", "codex"):
        return explicit_backend
    if template_argv:
        exe = Path(template_argv[0]).name.lower()
        for ext in (".exe", ".cmd", ".bat"):
            if exe.endswith(ext):
                exe = exe[: -len(ext)]
        if exe == "agy":
            return "agy"
        if exe == "codex":
            return "codex"
    return "none"


def _build_session_args(backend: str, resume_session_id: str) -> list[str]:
    sid = _validate_session_id(resume_session_id)
    if not sid:
        return []
    if backend == "agy":
        return ["--conversation", sid]
    if backend == "codex":
        return ["resume", sid]
    return []


def _find_codex_resume_insert_idx(worker_argv: list[str], exec_idx: int) -> int | None:
    """codex exec 뒤 옵션 인자를 건너뛰어 [PROMPT] 앞에 'resume <sid>' 삽입 위치를 찾는다."""
    i = exec_idx + 1
    while i < len(worker_argv):
        tok = worker_argv[i]
        if tok == "resume":
            return None
        if tok == "--":
            return i
        if tok in _CODEX_EXEC_VALUE_OPTS:
            i += 2
            continue
        if any(tok.startswith(f"{opt}=") for opt in _CODEX_EXEC_VALUE_OPTS if opt.startswith("--")):
            i += 1
            continue
        if tok.startswith("-") and tok != "-":
            i += 1
            continue
        return i
    return len(worker_argv)


def _apply_session_args(
    worker_argv: list[str],
    *,
    backend: str,
    resume_session_id: str,
    has_session_placeholder: bool,
) -> list[str]:
    sid = _validate_session_id(resume_session_id)
    if not sid or has_session_placeholder or not worker_argv:
        return worker_argv
    if backend == "agy":
        if any(tok in ("-r", "--resume", "--conversation") or tok.startswith("--conversation=") for tok in worker_argv):
            return worker_argv
        if "--" in worker_argv[1:]:
            dash_idx = worker_argv.index("--", 1)
            return [*worker_argv[:dash_idx], "--conversation", sid, *worker_argv[dash_idx:]]
        return [*worker_argv, "--conversation", sid]
    if backend == "codex":
        if "exec" in worker_argv[1:]:
            exec_idx = worker_argv.index("exec", 1)
            ins_idx = _find_codex_resume_insert_idx(worker_argv, exec_idx)
            if ins_idx is None:
                return worker_argv
            return [*worker_argv[:ins_idx], "resume", sid, *worker_argv[ins_idx:]]
        return [*worker_argv, "exec", "resume", sid]
    return worker_argv


def _load_roles_separation(root: Path, harness_events: Any) -> tuple[list[tuple[str, str]] | None, bool]:
    roles_path = root / "config" / "roles.toml"
    if not roles_path.is_file():
        roles_path = root / "harness" / "roles.toml"
    if not roles_path.is_file():
        return None, False
    try:
        doc = tomllib.loads(roles_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None, False
    sep = doc.get("separation")
    if not isinstance(sep, dict):
        return None, False
    ft_advisory, _ = harness_events.resolve_fasttrack_advisory(sep.get("fasttrack_advisory"), root)
    if "session_pairs" not in sep:
        return None, ft_advisory
    raw = sep.get("session_pairs")
    if not isinstance(raw, list):
        return None, ft_advisory
    pairs: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, list) and len(item) == 2 and all(isinstance(x, str) and x.strip() for x in item):
            pairs.append((item[0].strip(), item[1].strip()))
    return pairs, ft_advisory


def _find_reviewer_session_conflict(
    root: Path,
    wo: str,
    impl_session: str,
    extra_reviewer_sessions: list[str] | None = None,
) -> str | None:
    """같은 WO 의 구현자 세션이 검토자 세션(또는 조상)과 겹치면 차단 사유를 반환한다."""
    if not impl_session.strip():
        return None
    harness_dir = Path(__file__).resolve().parents[2] / "harness"
    if str(harness_dir) not in sys.path:
        sys.path.insert(0, str(harness_dir))
    import events as harness_events  # type: ignore  # noqa: E402

    evs = harness_events.read_events_at(root, skip_corrupt=True)
    session_pairs, ft_advisory = _load_roles_separation(root, harness_events)
    parent_map = harness_events.build_parent_map(evs)
    by_role = harness_events.sessions_by_wo(evs).get(wo, {})

    if session_pairs is not None:
        counterparts: list[str] = []
        for a, b in session_pairs:
            if a == "implementer" and b != "implementer" and b not in counterparts:
                counterparts.append(b)
            elif b == "implementer" and a != "implementer" and a not in counterparts:
                counterparts.append(a)
    else:
        counterparts = sorted(r for r in by_role if r != "implementer")

    for role in counterparts:
        for rs in sorted(by_role.get(role, set())):
            if harness_events.shares_context(impl_session, rs, parent_map):
                if harness_events.is_fasttrack_exempt("implementer", role, wo, evs, ft_advisory):
                    continue
                return (
                    f"세션 공유 차단: 같은 WO({wo})의 구현자 세션('{impl_session}')과 "
                    f"{role} 세션('{rs}')이 같은 맥락을 공유할 수 없습니다."
                )

    extra_sessions: list[str] = []
    for e in evs:
        if e.get("kind") == "review_run" and str(e.get("wo", "")) == wo:
            rs = e.get("reviewer_session")
            if isinstance(rs, str) and rs.strip():
                extra_sessions.append(rs.strip())
    if extra_reviewer_sessions:
        extra_sessions.extend(s.strip() for s in extra_reviewer_sessions if s and s.strip())

    for rs in extra_sessions:
        if harness_events.shares_context(impl_session, rs, parent_map):
            return (
                f"세션 공유 차단: 같은 WO({wo})의 구현자 세션('{impl_session}')과 "
                f"검토자 세션('{rs}')이 같은 맥락을 공유할 수 없습니다."
            )
    return None


def _literal_worker_model(template_argv: list[str]) -> str:
    """worker-cmd 에 직접 적은 모델 이름(`--model X` · `-m X` · `--model=X`). 없으면 빈 문자열."""
    for i, tok in enumerate(template_argv):
        val = ""
        if tok == "-m":  # `python -u -m 모듈` 의 -m 은 모델이 아니다. 스크립트나 모듈 뒤의 -m 은 작업자의 옵션이다
            k = i - 1
            while k >= 0 and template_argv[k].startswith("-") and template_argv[k] != "-m":
                k -= 1
            if k >= 0 and re.fullmatch(r"py(thon[\d.]*w?)?(\.exe)?", re.split(r"[\\/]", template_argv[k])[-1], re.IGNORECASE):
                continue
        if tok in ("--model", "-m") and i + 1 < len(template_argv):
            val = template_argv[i + 1]
        elif tok.startswith("--model="):
            val = tok.split("=", 1)[1]
        if val and _SAFE_MODEL_RE.fullmatch(val):
            return val
    return ""


def _substitute_worker_argv(
    template_argv: list[str],
    *,
    prompt_file: str,
    prompt_text: str,
    work_dir: str,
    wo_file: str,
    writes: list[str],
    iteration: int,
    session_id: str = "",
    session_args: list[str] | None = None,
    model: str = "",
    effort: str = "",
) -> list[str]:
    s_args = session_args or []
    values = {
        "prompt_file": prompt_file,
        "prompt": prompt_text,
        "workdir": work_dir,
        "wo_file": wo_file,
        "writes": " ".join(writes),
        "iter": iteration,
        "session_id": session_id,
        "session_args": " ".join(s_args),
        "model": model,
        "effort": effort,
    }
    argv: list[str] = []
    for i, tok in enumerate(template_argv):
        if tok == "{writes}":
            argv.extend(writes)
        elif tok == "{session_args}":
            argv.extend(s_args)
        elif tok == "{session_id}" and not session_id:
            continue
        elif ("{model}" in tok and not model) or ("{effort}" in tok and not effort):
            # 빈 모델 · effort: 자리를 뺀다 → 작업자 도구의 기본값 (WO-H242). 자리가 옵션 값이면(`-m {model}` ·
            # `-c model_reasoning_effort={effort}`) 바로 앞 옵션도 함께 뺀다. `--effort={effort}` 처럼 옵션과 붙은 자리는 그것만
            if not tok.startswith("-") and i > 0 and template_argv[i - 1].startswith("-") \
                    and "{" not in template_argv[i - 1] and argv and argv[-1] == template_argv[i - 1]:
                argv.pop()
            continue
        else:
            argv.append(tok.format(**values))
    return argv


def _head_file_set(root: Path) -> set[str]:
    p = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", "-z", "HEAD"],
        cwd=str(root),
        capture_output=True,
    )
    if p.returncode != 0:
        return set()
    return {
        _norm_rel(item.decode("utf-8", errors="surrogateescape"))
        for item in p.stdout.split(b"\0")
        if item
    }


def _read_head_blob(root: Path, rel: str) -> bytes | None:
    p = subprocess.run(
        ["git", "show", f"HEAD:{rel}"],
        cwd=str(root),
        capture_output=True,
    )
    if p.returncode != 0:
        return None
    return p.stdout


def _expand_with_inits(paths: list[str], head_files: set[str]) -> list[str]:
    result: set[str] = set()
    for rel in paths:
        if rel in head_files:
            result.add(rel)
        cur = Path(rel).parent
        while str(cur) not in ("", "."):
            init_rel = (cur / "__init__.py").as_posix()
            if init_rel in head_files:
                result.add(init_rel)
            cur = cur.parent
    return sorted(result)


def _build_prompt(
    *,
    wo: str,
    wo_rel: str,
    writes: list[str],
    iteration: int,
    max_iters: int,
    feedback_summary: str | None,
    fails_text: str,
    continuing_session: bool = False,
    raw_findings: str | None = None,
    prior_failures: list[tuple[int, str]] | None = None,
    session_reset_note: str = "",
) -> str:
    writes_block = "\n".join(f"- `{p}`" for p in writes)
    lines = [
        f"# 작업 지시서 {wo} (회차 {iteration}/{max_iters})",
        "",
        "## 규칙",
        "- 편집 전용: 명령을 실행하지 말고 파일만 편집한다.",
        "- 아래 허용 쓰기 경로 밖의 파일은 생성 · 수정 · 삭제하지 않는다.",
        f"- {KEEP_BRANCHES_NOTE}.",
        "",
        "## 허용 쓰기 경로",
        writes_block,
        "",
    ]
    if wo_rel:
        lines.extend([f"지시서 파일: `{wo_rel}`", ""])
    if continuing_session:
        lines.extend(["## 세션 이어서 작업", f"- {SESSION_CONTINUE_NOTE}", ""])
        if raw_findings:
            lines.extend(["## 원문 지적 사항 (커버리지 표 제외)", "```text", raw_findings.strip(), "```", ""])
        elif feedback_summary is not None:
            lines.extend(["## 이전 회차 피드백 요약", "```text", feedback_summary.strip(), "```", ""])
        elif fails_text:
            lines.extend(["## 원문 지적 사항 (커버리지 표 제외)", "```text", fails_text.strip(), "```", ""])
    else:
        if session_reset_note:
            lines.extend(["## 세션 전환 안내", f"- {session_reset_note}", ""])
        if fails_text:
            lines.extend(["## 참고 실패 정보", "```text", fails_text.strip(), "```", ""])
        if iteration >= 2 and prior_failures:
            lines.extend(["## 이전 회차 실패 기록", ""])
            for prev_it, prev_txt in prior_failures:
                lines.extend([f"### 회차 {prev_it}", "```text", prev_txt.strip(), "```", ""])
        if feedback_summary is not None and (
            not prior_failures or prior_failures[-1][1].strip() != feedback_summary.strip()
        ):
            lines.extend(["## 이전 회차 피드백 요약", "```text", feedback_summary.strip(), "```", ""])
    return "\n".join(lines).rstrip() + "\n"


def _write_temp_prompt(prompt_text: str, root: Path, work_dir: Path) -> Path:
    base_tmp = Path(tempfile.gettempdir())
    if _is_inside(base_tmp, root) or _is_inside(base_tmp, work_dir):
        candidate_dir = root.parent if not _is_inside(root.parent, work_dir) else None
    else:
        candidate_dir = None
    fd, path_str = tempfile.mkstemp(
        prefix="delegate-prompt-", suffix=".md", dir=str(candidate_dir) if candidate_dir else None
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(prompt_text)
    except Exception:
        Path(path_str).unlink(missing_ok=True)
        raise
    return Path(path_str)


def _create_isolated_repo(
    root: Path,
    work_dir: Path,
    git_dir: Path,
    copy_paths: list[str],
    wo: str,
    round_name: str,
) -> None:
    if work_dir.exists():
        if not work_dir.is_dir():
            raise ValueError(f"--work-dir 가 디렉터리가 아닙니다: {work_dir}")
        if any(work_dir.iterdir()):
            raise ValueError(f"--work-dir 가 비어 있지 않습니다: {work_dir}")
    else:
        work_dir.mkdir(parents=True, exist_ok=True)

    for rel in copy_paths:
        data = _read_head_blob(root, rel)
        if data is None:
            continue
        dst = work_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)

    for cmd in (
        ("init", "-q"),
        ("config", "core.bare", "false"),
        ("config", "core.symlinks", "false"),
        ("config", "core.autocrlf", "false"),
        ("config", "core.fsmonitor", "false"),
        ("config", "core.hooksPath", os.devnull),
        ("config", "commit.gpgsign", "false"),
        ("config", "tag.gpgsign", "false"),
        ("config", "user.name", "delegate-feedback"),
        ("config", "user.email", "delegate@local"),
        ("add", "-A"),
    ):
        p = _run_iso_git(git_dir, work_dir, *cmd)
        if p.returncode != 0:
            raise RuntimeError(f"격리 저장소 git {' '.join(cmd)} 실패: {p.stderr.strip()}")

    has_staged = _run_iso_git(git_dir, work_dir, "diff", "--cached", "--quiet").returncode != 0
    commit_args = ["commit", "--no-gpg-sign", "-qm", f"base: {wo} {round_name}"]
    if not has_staged:
        commit_args.insert(1, "--allow-empty")
    p_commit = _run_iso_git(git_dir, work_dir, *commit_args)
    if p_commit.returncode != 0:
        raise RuntimeError(f"격리 저장소 첫 커밋 실패: {p_commit.stderr.strip()}")


def _slice_declared_in_config(root: Path, slice_id: str) -> bool:
    slices_file = root / "config" / "slices.toml"
    if not slices_file.is_file():
        return False
    try:
        doc = tomllib.loads(slices_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False
    slices_tbl = doc.get("slice") if isinstance(doc, dict) else None
    return isinstance(slices_tbl, dict) and slice_id in slices_tbl


def _copy_writes_and_run_feedback(
    *,
    root: Path,
    work_dir: Path,
    writes: list[str],
    base: str,
    wo: str,
    slice_id: str = "",
    explicit_slice: bool = False,
) -> tuple[int, dict[str, Any]]:
    snapshot: dict[str, tuple[str, bytes | str | None]] = {}
    created_dirs: list[Path] = []
    reports_dir = root / "reports"
    existed_reports = {
        name: (reports_dir / name).is_file() or (reports_dir / name).is_symlink()
        for name in OPTIONAL_REPORT_CLEANUP_FILES
    }
    try:
        for rel in writes:
            dst = root / rel
            if not _is_inside(dst, root) or _has_symlink_parent(root, rel):
                continue
            if dst.is_symlink():
                snapshot[rel] = ("symlink", os.readlink(dst))
            elif dst.is_file():
                snapshot[rel] = ("file", dst.read_bytes())
            elif not dst.exists():
                snapshot[rel] = ("missing", None)

        for rel in writes:
            if rel not in snapshot:
                continue
            if snapshot[rel][0] == "symlink":
                continue
            src = work_dir / rel
            dst = root / rel
            if not _is_inside(src, work_dir) or _has_symlink_in_path(work_dir, rel):
                continue
            if src.is_file():
                if not dst.exists():
                    cur = dst.parent
                    while cur != root and not cur.exists():
                        created_dirs.append(cur)
                        cur = cur.parent
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            elif not src.exists() and dst.is_file():
                dst.unlink()

        cmd = [
            sys.executable,
            "harness/run_gates.py",
            "--feedback",
            "--role",
            "implementer",
            "--base",
            base,
            "--wo",
            wo,
        ]
        if slice_id and (explicit_slice or _slice_declared_in_config(root, slice_id)):
            cmd.extend(["--slice", slice_id])
        p = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        fb_path = reports_dir / "feedback_report.json"
        if fb_path.is_file():
            try:
                fb_doc = json.loads(fb_path.read_text(encoding="utf-8"))
                if not isinstance(fb_doc, dict):
                    raise ValueError("feedback_report.json 최상위가 객체가 아닙니다")
            except Exception as err:
                fb_doc = {
                    "passed": False,
                    "gates": [{"id": "feedback", "passed": False, "detail": f"보고서 파싱 실패: {err}"}],
                }
        else:
            combined = "\n".join(x for x in (p.stdout, p.stderr) if x)
            fb_doc = {
                "passed": False,
                "gates": [{"id": "feedback", "passed": False, "detail": combined or f"exit {p.returncode}"}],
            }
        return p.returncode, fb_doc
    finally:
        for rel, (kind, payload) in snapshot.items():
            dst = root / rel
            if kind == "symlink":
                continue
            if kind == "file" and isinstance(payload, bytes):
                if dst.is_symlink():
                    dst.unlink(missing_ok=True)
                if not dst.is_file() or dst.read_bytes() != payload:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(payload)
            elif kind == "missing":
                if dst.is_file() or dst.is_symlink():
                    dst.unlink(missing_ok=True)
        for d in sorted(set(created_dirs), key=lambda x: len(x.parts), reverse=True):
            try:
                d.rmdir()
            except OSError:
                pass
        (reports_dir / "feedback_report.json").unlink(missing_ok=True)
        for name, existed in existed_reports.items():
            if not existed:
                (reports_dir / name).unlink(missing_ok=True)


_MISSING_TOOL_LINE_RE = re.compile(r"^\$ .+  → exit 127\s*$")
_ALLOWED_EVENTS_XY = frozenset({"??", " M", "M ", "MM", "A ", "AM"})


def _is_allowed_events_status(ln: str) -> bool:
    if len(ln) <= 3:
        return False
    xy = ln[:2]
    if xy not in _ALLOWED_EVENTS_XY:
        return False
    if " -> " in ln[3:]:
        return False
    rel = ln[3:].strip().strip('"').replace("\\", "/")
    return rel == "reports/events.jsonl"


def _writes_state(work_dir: Path, writes: list[str]) -> dict[str, tuple[str, str]]:
    state: dict[str, tuple[str, str]] = {}
    for rel in writes:
        p = work_dir / rel
        if p.is_symlink():
            state[rel] = ("symlink", os.readlink(p))
        elif p.is_file():
            state[rel] = ("file", hashlib.sha256(p.read_bytes()).hexdigest())
        else:
            state[rel] = ("missing", "")
    return state


def _load_gate_cmds_map(root: Path | None) -> dict[str, list[list[str]]] | None:
    if root is None:
        return None
    gates_file = root / "config" / "gates.toml"
    if not gates_file.is_file():
        return None
    try:
        doc = tomllib.loads(gates_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    raw_gates = doc.get("gate")
    if not isinstance(raw_gates, list):
        return None
    out: dict[str, list[list[str]]] = {}
    for item in raw_gates:
        if not isinstance(item, dict):
            continue
        gid = str(item.get("id", ""))
        if not gid:
            continue
        cmds_val = item.get("cmds")
        cmd_val = item.get("cmd")
        parsed: list[list[str]] = []
        if isinstance(cmds_val, list) and cmds_val:
            for c in cmds_val:
                if isinstance(c, list) and c:
                    parsed.append([str(x) for x in c])
        elif isinstance(cmd_val, list) and cmd_val:
            parsed.append([str(x) for x in cmd_val])
        if parsed:
            out[gid] = parsed
    return out


def _has_missing_tool_gate(fb_doc: dict[str, Any], root: Path | None = None) -> bool:
    gates = fb_doc.get("gates", [])
    if not isinstance(gates, list):
        return False
    cmds_map = _load_gate_cmds_map(root)
    for g in gates:
        if not isinstance(g, dict) or g.get("passed"):
            continue
        raw = g.get("detail")
        if raw is None:
            detail_text = ""
        elif isinstance(raw, list):
            detail_text = "\n".join(str(x) for x in raw)
        else:
            detail_text = str(raw)
        lines = detail_text.splitlines()
        if not lines:
            continue
        if _MISSING_TOOL_LINE_RE.fullmatch(lines[0]):
            return True
        gid = str(g.get("id", ""))
        configured_cmds = cmds_map.get(gid) if cmds_map is not None else None
        if configured_cmds is not None and len(configured_cmds) <= 1:
            continue
        extra_heads: list[str] | None = None
        if configured_cmds is not None:
            extra_heads = [c[0] for c in configured_cmds[1:] if c and c[0]]
        for i in range(1, len(lines)):
            if not _MISSING_TOOL_LINE_RE.fullmatch(lines[i]):
                continue
            if i + 1 >= len(lines) or not lines[i + 1].startswith(("도구 없음:", "실행 불가:")):
                continue
            if extra_heads is not None and not any(
                lines[i].startswith(f"$ {head} ") for head in extra_heads
            ):
                continue
            return True
    return False


def _run_preflight() -> int:
    tool = Path(__file__).resolve().parent / "preflight_agents.py"
    if not tool.is_file():
        return 0
    p = subprocess.run(
        [sys.executable, str(tool)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if p.stdout:
        print(p.stdout, end="", file=sys.stderr)
    if p.stderr:
        print(p.stderr, end="", file=sys.stderr)
    return p.returncode


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="격리 위임 피드백 루프")
    ap.add_argument("--wo", required=True, help="작업 지시서 ID (예: WO-21)")
    ap.add_argument("--base", required=True, help="기준 리비전 (커밋 해시 · 태그)")
    ap.add_argument("--round", required=True, help="위임 회차 (예: r1)")
    ap.add_argument("--slice", dest="slice_id", default="", help="슬라이스 ID (미지정 시 지시서 머리말 slice: 자동 사용)")
    ap.add_argument("--worker-cmd", required=True, help="작업자 명령 템플릿")
    ap.add_argument("--worker-timeout", type=int, default=3600, help="작업자 1회 실행 시간 상한(초, 기본 3600)")
    ap.add_argument("--max-iters", type=int, default=3, help="최대 피드백 반복 횟수 (기본 3)")
    ap.add_argument("--work-dir", type=Path, default=None, help="격리 저장소 경로 (주 트리 밖)")
    ap.add_argument("--patch-out", type=Path, default=None, help="허용 쓰기 패치 출력 경로")
    ap.add_argument("--job-record", type=Path, default=None, help="작업 기록 JSON 출력 경로")
    ap.add_argument("--agent", default="", help="작업자 에이전트 이름")
    ap.add_argument("--family", default="", help="작업자 모델 계열")
    ap.add_argument("--read", dest="reads", action="append", nargs="+", default=[], help="추가 읽기 허용 경로")
    ap.add_argument("--write", dest="writes", action="append", nargs="+", default=[], help="쓰기 허용 경로")
    ap.add_argument("--extra-copy", dest="extra_copy", action="append", nargs="+", default=[], help="격리 사본 추가 복사 경로")
    ap.add_argument("--fails-file", type=Path, default=None, help="초기 실패 정보 파일")
    ap.add_argument(
        "--session-mode",
        choices=("fresh", "continue"),
        default=None,
        help="구현자 세션 운용 방식 (생략 시 config/agents.toml [sessions].implementer, 없으면 fresh)",
    )
    ap.add_argument("--model", default=None, help="작업자 모델 — worker-cmd 의 {model} 자리 (생략 시 agents.toml [agents.<agent>].model)")
    ap.add_argument("--effort", default=None, help="작업자 effort — worker-cmd 의 {effort} 자리 (생략 시 agents.toml effort)")
    ap.add_argument("--fallback-ok", action="store_true", help="고위험 일감에서도 한도 초과 시 설정 fallback 으로 바꾸는 데 사용자가 동의함")
    ap.add_argument(
        "--session-backend",
        choices=("none", "agy", "codex"),
        default="none",
        help="세션 재개 CLI 인자 형식 (agy: --conversation, codex: exec resume)",
    )
    ap.add_argument("--session-id", default="", help="구현자 세션/대화 ID (재개 및 검토자 공유 차단 검사)")
    ap.add_argument("--reviewer-session", default="", help="검토자 세션 ID (같은 WO 공유 차단 검사 보조)")
    ap.add_argument("--skip-preflight", action="store_true", help="preflight_agents.py 실행 생략")
    ap.add_argument("--root", type=Path, default=None, help="주 저장소 루트 (기본: 현재 작업 디렉터리)")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    args = _parse_args(argv)

    if args.max_iters < 1:
        print("오류: --max-iters 는 1 이상이어야 합니다.", file=sys.stderr)
        return 2
    if args.worker_timeout < 1:
        print("오류: --worker-timeout 은 1 이상이어야 합니다.", file=sys.stderr)
        return 2

    root = (args.root if args.root is not None else Path.cwd()).resolve()
    if not root.is_dir():
        print(f"오류: --root 디렉터리가 없습니다: {root}", file=sys.stderr)
        return 2

    cli_reads = _flatten(args.reads)
    cli_writes = _flatten(args.writes)
    cli_extra = _flatten(args.extra_copy)

    wo_rel = f"work_orders/{args.wo}.md"
    wo_file = root / wo_rel
    if not wo_file.is_file() and not cli_writes:
        print(f"오류: 지시서 파일이 없고 --write 도 지정되지 않았습니다: {wo_file}", file=sys.stderr)
        return 2

    p_status = _run_git(root, "status", "--porcelain", "-uall")
    if p_status.returncode != 0:
        print(f"오류: git 저장소 상태를 확인할 수 없습니다: {p_status.stderr.strip()}", file=sys.stderr)
        return 2
    dirty_lines = [
        ln
        for ln in p_status.stdout.splitlines()
        if ln.strip() and not _is_allowed_events_status(ln)
    ]
    if dirty_lines:
        print("오류: 주 작업 트리가 깨끗하지 않습니다. 변경을 정리한 뒤 다시 실행하세요.", file=sys.stderr)
        return 2

    p_base = _run_git(root, "rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}")
    if args.base.startswith("-") or p_base.returncode != 0 or not p_base.stdout.strip():
        print(f"오류: 기준 리비전을 찾을 수 없습니다: {args.base}", file=sys.stderr)
        return 2
    base_sha = p_base.stdout.strip()

    parsed_reads: list[str] = []
    parsed_writes: list[str] = []
    wo_hash = ""
    wo_text = ""
    if wo_file.is_file():
        wo_bytes = wo_file.read_bytes()
        wo_hash = _hash_lf(wo_bytes)
        wo_text = wo_bytes.decode("utf-8", errors="replace")
        parsed_reads = _extract_section_paths(wo_text, 2)
        parsed_writes = _extract_section_paths(wo_text, 3)

    explicit_slice = args.slice_id.strip()
    if explicit_slice.startswith("-"):
        print(f"오류: 허용되지 않는 --slice 값입니다: {explicit_slice}", file=sys.stderr)
        return 2
    eff_slice = explicit_slice or (_extract_brief_slice(wo_text) if wo_file.is_file() else "")
    if eff_slice.startswith("-"):
        eff_slice = ""

    reads = list(dict.fromkeys(parsed_reads + cli_reads))
    writes = cli_writes if cli_writes else parsed_writes
    if not writes:
        print("오류: 허용 쓰기 경로가 비어 있습니다. 지시서 §3 또는 --write 를 확인하세요.", file=sys.stderr)
        return 2

    for rel in reads + writes + cli_extra:
        if not _is_safe_rel(rel):
            print(f"오류: 허용되지 않는 경로 형식입니다: {rel}", file=sys.stderr)
            return 2

    locked_hit = _find_locked_write(root, writes)
    if locked_hit is not None:
        bad_rel, reason = locked_hit
        print(f"오류: {reason} ({bad_rel})", file=sys.stderr)
        return 2

    try:
        role_bad = _find_role_disallowed_write(root, writes)
    except ValueError as err:
        print(f"오류: {err}", file=sys.stderr)
        return 2
    if role_bad is not None:
        print(
            f"오류: config/roles.toml [roles.implementer] 권한 밖의 쓰기 경로입니다: {role_bad}",
            file=sys.stderr,
        )
        return 2

    if args.work_dir is not None:
        work_dir = args.work_dir.resolve()
        if work_dir == root or _is_inside(work_dir, root):
            print(f"오류: --work-dir 는 주 저장소 밖에 있어야 합니다: {work_dir}", file=sys.stderr)
            return 2
    else:
        work_dir = None

    if not args.skip_preflight:
        pf_rc = _run_preflight()
        if pf_rc != 0:
            print("오류: preflight_agents.py 판정이 실패했습니다. 설정을 확인하세요.", file=sys.stderr)
            patch_path_str = ""
            if args.patch_out is not None:
                patch_out = args.patch_out.resolve()
                patch_out.parent.mkdir(parents=True, exist_ok=True)
                patch_out.write_bytes(b"")
                patch_path_str = str(patch_out)
            if args.job_record is not None:
                job_rec: dict[str, Any] = {
                    "wo": args.wo,
                    "round": args.round,
                    "agent": args.agent,
                    "family": args.family,
                    "base": args.base,
                    "base_sha": base_sha,
                    "wo_hash": wo_hash,
                    "feedback_rounds": 0,
                    "max_iters": args.max_iters,
                    "result": "ENV",
                    "outside_writes": [],
                    "patch": patch_path_str,
                    "iterations": [],
                }
                if eff_slice:
                    job_rec["slice"] = eff_slice
                job_path = args.job_record.resolve()
                job_path.parent.mkdir(parents=True, exist_ok=True)
                job_path.write_text(json.dumps(job_rec, indent=2, ensure_ascii=False), encoding="utf-8", newline="\n")
            print("FEEDBACK_ITERATIONS=0 RESULT=ENV")
            return 2

    fails_text = ""
    if args.fails_file is not None:
        if not args.fails_file.is_file():
            print(f"오류: --fails-file 을 찾을 수 없습니다: {args.fails_file}", file=sys.stderr)
            return 2
        fails_text = args.fails_file.read_text(encoding="utf-8", errors="replace")

    try:
        worker_template_argv = _split_worker_cmd(args.worker_cmd)
    except ValueError as err:
        print(f"오류: --worker-cmd 파싱 실패: {err}", file=sys.stderr)
        return 2

    raw_reviewer_session = args.reviewer_session.strip()
    if raw_reviewer_session and not _validate_session_id(raw_reviewer_session):
        print(f"오류: 허용되지 않는 --reviewer-session 형식입니다: {raw_reviewer_session}", file=sys.stderr)
        return 2
    extra_reviewer_sessions = [raw_reviewer_session] if raw_reviewer_session else []

    raw_initial_sid = args.session_id.strip()
    if raw_initial_sid and not _validate_session_id(raw_initial_sid):
        print(f"오류: 허용되지 않는 --session-id 형식입니다: {raw_initial_sid}", file=sys.stderr)
        return 2
    initial_session_id = raw_initial_sid
    if initial_session_id:
        conflict = _find_reviewer_session_conflict(root, args.wo, initial_session_id, extra_reviewer_sessions)
        if conflict is not None:
            print(f"오류: {conflict}", file=sys.stderr)
            if args.job_record is not None:
                job_rec_sc: dict[str, Any] = {
                    "wo": args.wo,
                    "round": args.round,
                    "agent": args.agent,
                    "family": args.family,
                    "base": args.base,
                    "base_sha": base_sha,
                    "wo_hash": wo_hash,
                    "feedback_rounds": 0,
                    "max_iters": args.max_iters,
                    "result": "ENV",
                    "stop_reason": conflict,
                    "outside_writes": [],
                    "patch": "",
                    "iterations": [],
                }
                if eff_slice:
                    job_rec_sc["slice"] = eff_slice
                job_path = args.job_record.resolve()
                job_path.parent.mkdir(parents=True, exist_ok=True)
                job_path.write_text(json.dumps(job_rec_sc, indent=2, ensure_ascii=False), encoding="utf-8", newline="\n")
            print("FEEDBACK_ITERATIONS=0 RESULT=ENV")
            return 2

    session_backend = _resolve_session_backend(args.session_backend, worker_template_argv)
    has_session_placeholder = any(
        ("{session_id}" in tok or "{session_args}" in tok) for tok in worker_template_argv
    )

    # 모델 · effort · 세션 기본값 (WO-H242): 인자 > config/agents.toml > 작업자 도구 기본
    hm = _load_models_lib()
    models_cfg = hm.load_config(root / "config" / "agents.toml") if hm is not None else {"agents": {}, "sessions": {}}
    cfg_agent = args.agent.strip()
    cfg_model, cfg_effort = hm.agent_defaults(models_cfg, cfg_agent) if hm is not None and cfg_agent else ("", "")
    active_model = args.model.strip() if args.model is not None else cfg_model
    active_effort = args.effort.strip() if args.effort is not None else cfg_effort
    for opt, val in (("--model", active_model), ("--effort", active_effort)):
        if val and not _SAFE_MODEL_RE.fullmatch(val):
            print(f"오류: 허용되지 않는 {opt} 값입니다 (영문 · 숫자 · . _ - 만): {val}", file=sys.stderr)
            return 2
    has_model_slot = any("{model}" in tok for tok in worker_template_argv)
    if not has_model_slot:
        # 명령에 직접 적은 모델이 실제로 도는 모델이다 — 설정 값을 기록에 남기지 않는다 (WO-H247)
        literal_model = _literal_worker_model(worker_template_argv)
        if active_model and active_model != literal_model:
            used = f"명령에 적힌 '{literal_model}'" if literal_model else "작업자 기본 모델"
            print(f"알림: worker-cmd 에 {{model}} 자리가 없어 모델 '{active_model}' 을 넘기지 못한다 ({used} 사용)", file=sys.stderr)
        active_model = literal_model
    session_mode_source = "arg"
    if args.session_mode is None:
        configured = hm.session_mode(models_cfg, "implementer") if hm is not None else None
        resumable = session_backend != "none" or has_session_placeholder
        if configured == "continue" or (configured == "auto" and resumable):
            args.session_mode = "continue"
        else:
            args.session_mode = "fresh"
        session_mode_source = f"config:{configured}" if configured else "default"
    fallback_chain = hm.fallback_chain(models_cfg, cfg_agent) if hm is not None and cfg_agent else []
    fallback_index = 0
    wo_high_risk = _wo_high_risk(wo_text) or _slice_high_risk(root, eff_slice)

    head_files = _head_file_set(root)
    seed_paths = list(dict.fromkeys(reads + writes + cli_extra + ([wo_rel] if wo_file.is_file() else [])))
    copy_paths = _expand_with_inits(seed_paths, head_files)

    temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    git_temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if work_dir is None:
            temp_ctx = tempfile.TemporaryDirectory(prefix=f"delegate-{args.wo}-")
            work_dir = Path(temp_ctx.name).resolve()

        base_tmp = Path(tempfile.gettempdir())
        git_tmp_parent: str | None = None
        if _is_inside(base_tmp, root) or _is_inside(base_tmp, work_dir):
            if not _is_inside(root.parent, root) and not _is_inside(root.parent, work_dir):
                git_tmp_parent = str(root.parent)
        git_temp_ctx = tempfile.TemporaryDirectory(prefix=f"delegate-git-{args.wo}-", dir=git_tmp_parent)
        git_dir = Path(git_temp_ctx.name).resolve()

        try:
            _create_isolated_repo(root, work_dir, git_dir, copy_paths, args.wo, args.round)
        except (ValueError, RuntimeError) as err:
            print(f"오류: {err}", file=sys.stderr)
            return 2

        feedback_summary: str | None = None
        raw_findings: str | None = None
        prior_failures: list[tuple[int, str]] = []
        active_session_id = initial_session_id
        last_cause_sig = ""
        consecutive_same_cause = 0
        pending_reset_note = ""
        passed = False
        env_abort = False
        stop_kind: str | None = None
        stop_reason = ""
        last_worker_response = ""
        consecutive_noop_errors = 0
        iters_done = 0
        iterations: list[dict[str, Any]] = []

        last_run_model = active_model
        quota_notified_missing = False
        it = 0
        while it < args.max_iters:  # 한도 초과 대체 재시도는 회차를 쓰지 않는다 (WO-H242 r1 F2)
            it += 1
            iters_done = it
            continuing_session = args.session_mode == "continue" and bool(active_session_id) and not pending_reset_note
            resume_sid = active_session_id if continuing_session else ""
            session_reset_note = pending_reset_note
            pending_reset_note = ""

            before_state = _writes_state(work_dir, writes)
            prompt_text = _build_prompt(
                wo=args.wo,
                wo_rel=wo_rel if wo_file.is_file() else "",
                writes=writes,
                iteration=it,
                max_iters=args.max_iters,
                feedback_summary=feedback_summary,
                fails_text=fails_text,
                continuing_session=continuing_session,
                raw_findings=raw_findings,
                prior_failures=prior_failures,
                session_reset_note=session_reset_note,
            )
            prompt_file = _write_temp_prompt(prompt_text, root, work_dir)
            agy_log: Path | None = None
            try:
                try:
                    s_args = _build_session_args(session_backend, resume_sid)
                    worker_argv = _substitute_worker_argv(
                        worker_template_argv,
                        prompt_file=str(prompt_file),
                        prompt_text=prompt_text,
                        work_dir=str(work_dir),
                        wo_file=wo_rel if wo_file.is_file() else "",
                        writes=writes,
                        iteration=it,
                        session_id=resume_sid,
                        session_args=s_args,
                        model=active_model,
                        effort=active_effort,
                    )
                    worker_argv = _apply_session_args(
                        worker_argv,
                        backend=session_backend,
                        resume_session_id=resume_sid,
                        has_session_placeholder=has_session_placeholder,
                    )
                except (KeyError, ValueError) as err:
                    print(f"오류: --worker-cmd 템플릿 포맷 실패: {err}", file=sys.stderr)
                    return 2
                fc = None
                cli_res = None
                if worker_argv:
                    fc = _load_find_cli()
                    cli_res = fc.find_cli(worker_argv[0])
                    if cli_res.path:
                        worker_argv = [cli_res.path, *worker_argv[1:]]
                    if os.name == "nt" and worker_argv[0].lower().endswith((".cmd", ".bat")):
                        bad_arg = next(
                            (a for a in worker_argv[1:] if re.search(r'[&|^<>%!"()\r\n]', a)),
                            None,
                        )
                        bad_exe = re.search(r'[&|^<>%!\r\n]', worker_argv[0]) is not None
                        if bad_exe or bad_arg is not None:
                            msg = (
                                f"보안 차단: Windows 배치 파일({worker_argv[0]})은 셸 메타문자가 포함된 인자를 안전하게 전달할 수 없습니다. "
                                "실행 파일 본체(예: node <스크립트>, python <스크립트>)를 직접 지정하거나 인자에서 특수문자를 제거하세요."
                            )
                            iterations.append(
                                {
                                    "iter": it,
                                    "worker_rc": 127,
                                    "feedback_rc": None,
                                    "passed": False,
                                    "summary": msg,
                                    "session_mode": "continue" if continuing_session else "fresh",
                                    "session_id": resume_sid,
                                }
                            )
                            print(f"오류: {msg}", file=sys.stderr)
                            env_abort = True
                            break
                last_run_model = active_model
                worker_timed_out = False
                worker_stdout = ""
                worker_stderr = ""
                worker_rc = 0
                pt = _load_proc_tree()
                lr = _load_live_runs()
                live_run_id = ""
                live_status = "fail"
                live_note: str | None = None
                rt = _load_run_tokens()
                if rt is not None and Path(worker_argv[0]).name.lower() in ("agy", "agy.exe") and not any(
                    a.split("=")[0] in ("--log-file", "-log-file") for a in worker_argv
                ):
                    # 이 실행의 대화 번호를 확실히 알기 위한 실행 전용 로그 (WO-H252). 감싼 스크립트에는 붙이지 않는다
                    agy_log = prompt_file.with_suffix(".log")
                    worker_argv = [worker_argv[0], "--log-file", str(agy_log), *worker_argv[1:]]
                live_started = datetime.now(timezone.utc)
                worker_env: dict[str, str] | None = None
                if lr is not None:
                    try:
                        cmd_model, cmd_effort = rt.model_effort(worker_argv) if rt is not None else ("", "")
                        live_run_id = lr.start_run(
                            root,
                            tool="delegate_feedback",
                            role="implementer",
                            agent=args.agent.strip() or None,
                            model=cmd_model or active_model or None,
                            effort=cmd_effort or (active_effort if any("{effort}" in t for t in worker_template_argv) else "")
                            or ("default" if rt is not None and rt.known_tool(worker_argv) else None),
                            wo=args.wo or None,
                            round_=_parse_round_int(args.round) or it,
                            task=f"{args.wo} 구현 ({it}/{args.max_iters})",
                            workdir=work_dir,
                        )
                        worker_env = lr.child_env(live_run_id, root=root, scope=work_dir)
                    except Exception:
                        live_run_id = ""
                        worker_env = None
                try:
                    try:
                        # 파이프 대신 임시 파일로 받아 손자 프로세스가 출력 핸들을 물고 있어도 대기가 풀리게 한다.
                        with tempfile.TemporaryFile() as out_fh, tempfile.TemporaryFile() as err_fh:
                            proc = subprocess.Popen(
                                worker_argv,
                                shell=False,
                                cwd=str(work_dir),
                                stdin=subprocess.DEVNULL,
                                stdout=out_fh,
                                stderr=err_fh,
                                env=worker_env,
                                **pt.popen_group_kwargs(),
                            )
                            try:
                                proc.wait(timeout=args.worker_timeout)
                            except subprocess.TimeoutExpired:
                                worker_timed_out = True
                                pt.kill_tree(proc)
                            out_fh.seek(0)
                            err_fh.seek(0)
                            worker_stdout = out_fh.read().decode("utf-8", errors="replace").replace("\r\n", "\n")
                            worker_stderr = err_fh.read().decode("utf-8", errors="replace").replace("\r\n", "\n")
                            worker_rc = proc.returncode if proc.returncode is not None else -1
                            if worker_timed_out:
                                live_status = "timeout"
                                live_note = f"시간 상한 초과 ({args.worker_timeout}초)"
                            elif worker_rc == 0:
                                told = _detect_worker_stop_signal(
                                    _extract_worker_response(worker_stdout, worker_stderr), raw_stdout=worker_stdout
                                )[0]
                                live_status = "fail" if told else "ok"
                                live_note = {None: None, "dispute": "작업자가 이의를 제기함"}.get(told, "작업자가 막혔다고 보고함")
                            else:
                                live_status = "fail"
                                live_note = f"exit {worker_rc}"
                    except OSError as err:
                        live_status = "fail"
                        live_note = type(err).__name__
                        exe_name = worker_argv[0] if worker_argv else ""
                        if fc is not None and cli_res is not None and cli_res.path is None:
                            option_hint = '--worker-cmd "<실행 파일 경로> ..."'
                            msg = (
                                f"작업자 실행 파일 없음/실행 불가: {exe_name} ({err}) — "
                                f"{fc.format_not_found(exe_name, cli_res, option_hint=option_hint)}"
                            )
                        else:
                            msg = f"작업자 실행 파일 없음/실행 불가: {exe_name} ({err}) — PATH 설치 여부나 실행 파일 경로를 확인하세요"
                        iterations.append(
                            {
                                "iter": it,
                                "worker_rc": 127,
                                "feedback_rc": None,
                                "passed": False,
                                "summary": msg,
                                "session_mode": "continue" if continuing_session else "fresh",
                                "session_id": resume_sid,
                            }
                        )
                        print(f"오류: {msg}", file=sys.stderr)
                        env_abort = True
                        break
                    except Exception as err:
                        live_status = "fail"
                        live_note = type(err).__name__
                        raise
                finally:
                    if lr is not None and live_run_id:
                        try:
                            live_tokens = rt.measure(
                                session_backend if session_backend != "none" else args.agent.strip().lower(),
                                started=live_started,
                                stdout=worker_stdout,
                                stderr=worker_stderr,
                                log=agy_log,
                                resumed=resume_sid,
                            ) if rt is not None else None
                            lr.end_run(live_run_id, status=live_status, tokens=live_tokens, note=live_note)
                        except Exception:
                            pass
            finally:
                prompt_file.unlink(missing_ok=True)
                if agy_log is not None:  # 우리가 만든 로그만 지운다
                    with contextlib.suppress(OSError):
                        agy_log.unlink(missing_ok=True)

            worker_response = _extract_worker_response(worker_stdout, worker_stderr)
            last_worker_response = worker_response
            discovered_sid = _extract_session_id(worker_stdout, worker_stderr)
            iter_session_id = discovered_sid or resume_sid or active_session_id

            if worker_timed_out:
                timeout_msg = f"작업자 시간 상한 초과 ({args.worker_timeout}초) — 프로세스 트리를 종료했습니다."
                iter_rec_to: dict[str, Any] = {
                    "iter": it,
                    "worker_rc": worker_rc,
                    "feedback_rc": None,
                    "passed": False,
                    "timed_out": True,
                    "summary": timeout_msg,
                    "worker_response": worker_response,
                    "session_mode": "continue" if continuing_session else "fresh",
                    "session_id": iter_session_id,
                }
                if worker_stderr.strip() and worker_stderr.strip() != worker_response:
                    iter_rec_to["worker_stderr"] = worker_stderr.strip()
                iterations.append(iter_rec_to)
                print(f"오류: {timeout_msg}", file=sys.stderr)
                stop_reason = timeout_msg
                env_abort = True
                break

            if discovered_sid:
                conflict = _find_reviewer_session_conflict(root, args.wo, discovered_sid, extra_reviewer_sessions)
                if conflict is not None:
                    iterations.append(
                        {
                            "iter": it,
                            "worker_rc": worker_rc,
                            "feedback_rc": None,
                            "passed": False,
                            "summary": conflict,
                            "worker_response": worker_response,
                            "session_mode": "continue" if continuing_session else "fresh",
                            "session_id": discovered_sid,
                        }
                    )
                    print(f"오류: {conflict}", file=sys.stderr)
                    stop_reason = conflict
                    env_abort = True
                    break
                active_session_id = discovered_sid

            detected_stop, detected_reason = _detect_worker_stop_signal(worker_response, raw_stdout=worker_stdout)
            if detected_stop is not None:
                stop_kind = detected_stop
                stop_reason = detected_reason
                iter_rec_stop: dict[str, Any] = {
                    "iter": it,
                    "worker_rc": worker_rc,
                    "feedback_rc": None,
                    "passed": False,
                    "summary": detected_reason,
                    "worker_response": worker_response,
                    "stop_kind": detected_stop,
                    "session_mode": "continue" if continuing_session else "fresh",
                    "session_id": iter_session_id,
                }
                if worker_stderr.strip() and worker_stderr.strip() != worker_response:
                    iter_rec_stop["worker_stderr"] = worker_stderr.strip()
                iterations.append(iter_rec_stop)
                break

            after_state = _writes_state(work_dir, writes)
            changed_writes = any(after_state[r] != before_state[r] for r in writes)
            quota_text = worker_stderr[-4000:] + "\n" + worker_stdout[-2000:]
            if worker_rc != 0 and not changed_writes and hm is not None and hm.is_quota_failure(quota_text):
                # 한도 초과 (WO-H242): 설정 fallback 순서대로 한 줄 알림 뒤 다음 회차를 대체 모델로. 비면 멈춤
                nxt: tuple[str, str, str] | None = None
                while fallback_index < len(fallback_chain):
                    cand = fallback_chain[fallback_index]
                    fallback_index += 1
                    if cand[0] != cfg_agent:
                        print(f"알림: 대체 {cand[0]}:{cand[1]} 는 다른 에이전트라 이 작업자 명령으로 부를 수 없어 건너뛴다",
                              file=sys.stderr)
                        continue
                    if cand[1] == active_model:
                        continue
                    nxt = cand
                    break
                q_rec: dict[str, Any] = {
                    "iter": it,
                    "worker_rc": worker_rc,
                    "feedback_rc": None,
                    "passed": False,
                    "summary": "한도 초과",
                    "worker_response": worker_response,
                    "session_mode": "continue" if continuing_session else "fresh",
                    "session_id": iter_session_id,
                    "quota": True,
                    "model": active_model,
                }
                if worker_stderr.strip() and worker_stderr.strip() != worker_response:
                    q_rec["worker_stderr"] = worker_stderr.strip()
                q_msg = ""
                if not fallback_chain:
                    q_msg = hm.quota_notice(cfg_agent or "worker", active_model, None, 0, 0)
                elif nxt is None:
                    q_msg = (f"한도 초과: {cfg_agent}:{active_model or '도구 기본'} — 이 작업자로 쓸 수 있는 대체가 남지 않았다. "
                             "멈춘다 (자동으로 더 낮추지 않음)")
                elif not has_model_slot:
                    q_msg = (f"한도 초과: worker-cmd 에 {{model}} 자리가 없어 대체 {nxt[0]}:{nxt[1]} 로 바꿀 수 없다 — 멈춘다")
                elif wo_high_risk and not args.fallback_ok:
                    q_msg = (f"한도 초과 · 고위험 일감(위험도 높음): 대체 {nxt[0]}:{nxt[1]} 로 자동 전환하지 않는다 — "
                             "사용자에게 묻고, 동의하면 같은 명령에 --fallback-ok 를 붙여 다시 실행한다")
                if q_msg:
                    q_rec["summary"] = q_msg
                    iterations.append(q_rec)
                    print(q_msg, file=sys.stderr)
                    stop_reason = q_msg
                    env_abort = True
                    break
                assert nxt is not None
                print(hm.quota_notice(cfg_agent, active_model, nxt, fallback_index, len(fallback_chain)), file=sys.stderr)
                q_rec["fallback_to"] = f"{nxt[0]}:{nxt[1]}"
                iterations.append(q_rec)
                active_model = nxt[1]
                active_effort = nxt[2] or active_effort
                if args.session_mode == "continue":
                    pending_reset_note = "모델이 바뀌어 새 세션으로 전환합니다."
                    active_session_id = ""
                it -= 1  # 같은 회차를 대체 모델로 다시 (대체 수만큼만 — fallback_index 가 늘어 끝이 있다)
                continue
            if (worker_rc != 0 and not changed_writes and hm is not None and active_model
                    and not quota_notified_missing and hm.is_model_missing(quota_text)):
                quota_notified_missing = True
                print(f"알림: 작업자 도구가 모델 '{active_model}' 을 찾지 못했다 — 자동으로 다른 모델로 바꾸지 않는다. "
                      f"확인: python adapters/tools/harness_models.py models --agent {cfg_agent or '<에이전트>'}", file=sys.stderr)
            if worker_rc != 0 and not changed_writes:
                msg = f"작업자 오류 종료(exit {worker_rc}) · 허용 쓰기 변경 0개"
                iter_rec_noop: dict[str, Any] = {
                    "iter": it,
                    "worker_rc": worker_rc,
                    "feedback_rc": None,
                    "passed": False,
                    "summary": msg,
                    "worker_response": worker_response,
                    "session_mode": "continue" if continuing_session else "fresh",
                    "session_id": iter_session_id,
                }
                if worker_stderr.strip() and worker_stderr.strip() != worker_response:
                    iter_rec_noop["worker_stderr"] = worker_stderr.strip()
                iterations.append(iter_rec_noop)
                prior_failures.append((it, msg))
                consecutive_noop_errors += 1
                if consecutive_noop_errors >= 2:
                    env_abort = True
                    break
                feedback_summary = msg
                raw_findings = msg
                continue
            consecutive_noop_errors = 0

            fb_rc, fb_doc = _copy_writes_and_run_feedback(
                root=root,
                work_dir=work_dir,
                writes=writes,
                base=args.base,
                wo=args.wo,
                slice_id=eff_slice,
                explicit_slice=bool(explicit_slice),
            )
            iter_passed = bool(fb_doc.get("passed")) and fb_rc == 0
            summ = summarize_feedback(fb_doc)
            raw_fb = _format_raw_findings(fb_doc)
            iter_rec: dict[str, Any] = {
                "iter": it,
                "worker_rc": worker_rc,
                "feedback_rc": fb_rc,
                "passed": iter_passed,
                "summary": summ,
                "worker_response": worker_response,
                "session_mode": "continue" if continuing_session else "fresh",
                "session_id": iter_session_id,
            }
            if worker_stderr.strip() and worker_stderr.strip() != worker_response:
                iter_rec["worker_stderr"] = worker_stderr.strip()
            if session_reset_note:
                iter_rec["session_reset_reason"] = session_reset_note
            iterations.append(iter_rec)
            if iter_passed:
                passed = True
                break
            if fb_rc == 2 or _has_missing_tool_gate(fb_doc, root=root):
                env_abort = True
                break
            prior_failures.append((it, summ))
            feedback_summary = summ
            raw_findings = raw_fb
            if args.session_mode == "continue":
                cause_sig = _failure_cause_signature(fb_doc, summ)
                if cause_sig == last_cause_sig:
                    consecutive_same_cause += 1
                else:
                    last_cause_sig = cause_sig
                    consecutive_same_cause = 1
                if consecutive_same_cause >= 2:
                    pending_reset_note = "같은 원인으로 2회 연속 거부되어 새 세션으로 전환합니다."
                    iter_rec["next_session_reset"] = pending_reset_note
                    active_session_id = ""
                    consecutive_same_cause = 0
                    last_cause_sig = ""

        dot_git = work_dir / ".git"
        dot_git_tampered = dot_git.exists() or dot_git.is_symlink()

        p_add = _run_iso_git(git_dir, work_dir, "add", "-A")
        if p_add.returncode != 0:
            print(f"오류: 격리 저장소 git add 실패: {p_add.stderr.strip()}", file=sys.stderr)
            return 2

        p_changed = _run_iso_git(
            git_dir,
            work_dir,
            "-c",
            "core.quotepath=false",
            "diff",
            "--cached",
            "--name-only",
            "-z",
            "--no-renames",
            "HEAD",
            text=False,
        )
        changed_paths = [
            _norm_rel(item.decode("utf-8", errors="surrogateescape"))
            for item in p_changed.stdout.split(b"\0")
            if item
        ]
        writes_set = set(writes)
        outside_set = {p for p in changed_paths if p not in writes_set}
        if dot_git_tampered:
            outside_set.add(".git")
        outside_writes = sorted(outside_set)

        patch_path_str = ""
        if args.patch_out is not None:
            patch_out = args.patch_out.resolve()
            patch_out.parent.mkdir(parents=True, exist_ok=True)
            symlink_staged = _staged_symlink_paths(git_dir, work_dir, writes)
            patch_writes = [
                rel
                for rel in writes
                if rel not in symlink_staged and not _has_symlink_in_path(work_dir, rel)
            ]
            if patch_writes:
                p_diff = _run_iso_git(
                    git_dir,
                    work_dir,
                    "diff",
                    "--cached",
                    "HEAD",
                    "--",
                    *patch_writes,
                    text=False,
                )
                patch_out.write_bytes(p_diff.stdout)
            else:
                patch_out.write_bytes(b"")
            patch_path_str = str(patch_out)

        if env_abort:
            result_str = "ENV"
        elif stop_kind == "blocked":
            result_str = "BLOCKED"
        elif stop_kind == "dispute":
            result_str = "DISPUTED"
        else:
            result_str = "PASS" if passed else "FAIL"

        if args.job_record is not None:
            job_rec = {
                "wo": args.wo,
                "round": args.round,
                "agent": args.agent,
                "family": args.family,
                "base": args.base,
                "base_sha": base_sha,
                "wo_hash": wo_hash,
                "feedback_rounds": iters_done,
                "max_iters": args.max_iters,
                "result": result_str,
                "outside_writes": outside_writes,
                "patch": patch_path_str,
                "worker_response": last_worker_response,
                "iterations": iterations,
                "model": last_run_model,
                "session_mode": args.session_mode,
                "session_mode_source": session_mode_source,
            }
            if stop_reason:
                job_rec["stop_reason"] = stop_reason
            if eff_slice:
                job_rec["slice"] = eff_slice
            job_path = args.job_record.resolve()
            job_path.parent.mkdir(parents=True, exist_ok=True)
            job_path.write_text(json.dumps(job_rec, indent=2, ensure_ascii=False), encoding="utf-8", newline="\n")

        if stop_kind is not None:
            print(f"=== WORKER REPORT ({result_str}) ===")
            print(last_worker_response)
            print("=== END WORKER REPORT ===")
        print(f"FEEDBACK_ITERATIONS={iters_done} RESULT={result_str}")
        return 2 if env_abort else (0 if passed else 1)
    finally:
        if git_temp_ctx is not None:
            git_temp_ctx.cleanup()
        if temp_ctx is not None:
            temp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
