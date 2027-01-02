"""먼저 만들고 한 번 돌려 보는 흐름 (WO-H327).

  python harness/flow.py start  --slice <ID>                 # 명세가 있으면 바로 시작한다
  python harness/flow.py review --slice <ID> [--agent codex] # 구현을 커밋한 뒤 한 번. 새 세션이 버릴 사본에서 돌려 본다
  python harness/flow.py spot   --range <a>..<b> [--dry-run] # 슬라이스 없이 커밋 범위만 골라 즉석 검토한다
  python harness/flow.py verify --slice <ID>                 # 고친 뒤 전체 시험을 돌린다
  python harness/flow.py later  add|list|done ...            # 이번에 고치지 않는 문제를 남기고, 꺼내고, 닫는다
  python harness/flow.py close  --slice <ID>                 # 끝났는지 보고 종료 태그를 붙인다

되돌릴 수 없는 것은 코드를 쓰는 일이 아니라 합쳐서 실제로 쓰는 일이다. 그래서 구현 전에는 막지 않고 종료에서 막는다.
구현 전 시험 검토 · 승인 · 잠금 · 변이 검사 · 새 시험 서류 검사는 이 흐름에 없다. 커버리지는 숫자만 보여 준다.
기존 절차로 이미 시험을 잠근 일감은 이 도구가 건드리지 않는다.
config/gates.toml [harness] 의 flow = "build_first" 가 있으면 step.py · resume.py 도 새 일감을 이 흐름으로 안내한다.
종료 코드: 0 됨 · 1 아직 안 됨 · 2 사용법이나 실행 실패 · 10 검토에서 고칠 것이 나왔다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parent
ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
import textio  # noqa: E402
import i18n  # noqa: E402
import card  # noqa: E402
from adapter_loader import load_adapter  # noqa: E402
from events import log_event, log_event_at, read_events, read_events_at  # noqa: E402

REQUIRED = ("G1", "G2", "G4", "G5", "G7")  # 가져오기 규칙 · 단위 · 화면(인수) · 통합 시험 · 타입과 정적 검사
MANDATORY = frozenset({"G1", "G2", "G7"})  # 기본 필수 검사: when 조건이나 SKIP(None) 으로 건너뛸 수 없다
QUICK = ("G1", "G7")  # 몇 초면 끝나므로 검토를 부르기 전에 먼저 본다
SHOWN = ("G3",)  # 커버리지: 막지 않고 보여 준다
WHEN = {"merge": "합치기 전", "use": "실제로 쓰기 전", "someday": "여유 있을 때"}
WHEN_EN = {"merge": "before merge", "use": "before use", "someday": "someday"}
_FALSE_POSITIVE_PREFIX = re.compile(r"^\s*(?:틀린\s*지적|오탐|false\s+positive)\s*:\s*(.*)$", re.IGNORECASE | re.DOTALL)
_CHECKED_PREFIX = re.compile(r"^\s*(?:직접\s*확인|checked)\s*:\s*(.*)$", re.IGNORECASE | re.DOTALL)
_NODEID_RE = re.compile(r"([^\s`'\"()]+::[^\s`'\"()]+)")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# 작은 일: 이 안에 들고 아래 말이 바뀐 줄에 없으면 검토 없이 전체 시험만으로 끝낸다.
# 지난 일감 103건에 대 보니 4건이 들었고, 검토 기록이 있는 3건은 모두 지적이 없었다 (WO-H329).
SMALL_FILES, SMALL_LINES = 2, 150
RISKY = re.compile(r"delet|remove|unlink|rmtree|drop |truncate|password|token|secret|auth|permission|payment|https?:|urlopen|requests\.|fetch\("
                   r"|send|upload|migrat|subprocess|replace\(|rename|insert|update|commit\(", re.IGNORECASE)
NOT_PRODUCT = (":(exclude)reports", ":(exclude)docs", ":(exclude)specs", ":(exclude)*.md")
SPOT_EXCLUDED_EXTS = frozenset({
    ".md", ".css", ".png", ".webp", ".svg", ".jpg", ".jpeg", ".gif", ".ico",
    ".woff", ".woff2", ".jsonl", ".lock",
})
SPOT_LARGE_JSON_LINES = 400
SPOT_EXCLUDED_PREFIXES = (
    "reports/", "docs/", "specs/", ".claude/", ".agents/",
    "vendor/", "third_party/", "node_modules/", "dist/", "build/",
)
SPOT_HARNESS_PREFIXES = ("harness/", "adapters/", "templates/", "config/")
SPOT_HARNESS_FILES = frozenset({"AGENTS.md", "CLAUDE.md"})
SPOT_LOCKFILE_NAMES = frozenset({
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock",
    "Cargo.lock", "go.sum", "Pipfile.lock", "composer.lock", "Gemfile.lock",
})
_WB_L = r"(?<![A-Za-z0-9])"
_WB_R = r"(?![A-Za-z0-9])"
SPOT_RISK_PATH_RE = re.compile(
    _WB_L + r"(?:"
    r"auth|login|oauth|token|tokens|session|sessions|perm|perms|permission|permissions|"
    r"role|roles|secret|secrets|upload|uploads|ingest|multipart|"
    r"store|storage|db|sql|sqlite|save|write|persist|"
    r"delete|deleted|deletion|remove|purge|unlink|undo|restore|rollback|revert|"
    r"public|private|visible|visibility|share|export|cors|origin|"
    r"bot|bots|defense|defence|honeypot|trap|secure|security|guard|"
    r"http|https|api|client|fetch|webhook|send|notify|gemini|openai"
    r")" + _WB_R,
    re.IGNORECASE,
)
SPOT_RISK_LINE_RE = re.compile(
    _WB_L + r"(?:"
    r"(?:delete|deleted|remove|unlink|rmtree|drop|truncate|"
    r"password|passwd|token|secret|auth|permission|payment|"
    r"urlopen|send|upload|migrat\w*|subprocess|"
    r"rename|insert|update|"
    r"undo|rollback|revert|restore|visibility|origin|cors|"
    r"honeypot|ban|banned|banlist|blocklist|multipart|sqlite|"
    r"shutil\.move|os\.replace)" + _WB_R + r"|"
    r"https?:\/\/|requests\.|(?:fetch|replace|commit|execute)\s*\(|"
    r"(?:public|private)(?!\s+(?:class|interface|enum|record|struct|static|final|abstract|override|readonly|const|let|var|async|void|int|str|bool|string|number|boolean|def|func|fn)\b)" + _WB_R +
    r")",
    re.IGNORECASE,
)
_FALLBACK_TEST_NAME_RE = re.compile(
    r"^\s*(?:async\s+)?def\s+(test_\w+)\s*\(|^\s*(?:it|test)\s*\(\s*['\"`]([^'\"`]+)['\"`]",
    re.MULTILINE,
)
_FALLBACK_ASSERT_RE = re.compile(
    r"\b(?:assert|expect|should|fail)\b|\bself\.assert\w*\s*\(",
)
_FALLBACK_GAMING_PATTERNS: tuple[tuple[str, str, str], ...] = (
    (r"@(?:[A-Za-z_]\w*\.)?mark\.(?:skip|xfail)\b|@(?:Ignore|Disabled)\b|\b(?:it|test|describe)\.skip\s*\(|\bunittest\.skip\b", "테스트 건너뛰기", "any"),
    (r"pragma:\s*no\s*cover|istanbul\s+ignore|c8\s+ignore", "커버리지 제외", "any"),
    (r"#\s*type:\s*ignore|@ts-ignore|@ts-nocheck|@ts-expect-error", "타입 검사 무시", "any"),
    (r"#\s*noqa|eslint-disable", "린트 무시", "any"),
    (r"except\s*(?:Exception|BaseException)?\s*(?:as\s+\w+)?:\s*(?:pass|\.\.\.)\s*$|catch\s*\([^)]*\)\s*\{\s*\}", "예외 삼키기", "non_test"),
)
DEFAULT_SPOT_CHUNK_LINES = 600
DEFAULT_SPOT_MAX_CHUNKS = 3
SPOT_MAX_COMMIT_LOG = 25
SPOT_MAX_REF_TESTS = 15


class Stop(Exception):
    """사용자에게 그대로 보여 줄 까닭."""


def git_at(root: Path, *args: str, check: bool = True) -> str:
    p = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=root, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        detail = p.stderr.strip()[-200:]
        raise Stop(i18n.t(f"git {args[0]} 실패: {detail}", f"git {args[0]} failed: {detail}"))
    return p.stdout.strip("\n") if p.returncode == 0 else ""  # 앞 빈칸은 status 의 뜻이 있는 글자다


def git(*args: str, check: bool = True) -> str:
    return git_at(ROOT, *args, check=check)


def load_toml(rel: str) -> dict:
    try:
        return tomllib.loads((ROOT / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Stop(i18n.t(f"{rel} 를 읽을 수 없다: {e}", f"Cannot read {rel}: {e}")) from e


def wo_of(slice_id: str) -> str:
    row = load_toml("config/slices.toml").get("slice", {}).get(slice_id)
    if not isinstance(row, dict):
        raise Stop(i18n.t(
            f"config/slices.toml 에 [slice.{slice_id}] 가 없다",
            f"[slice.{slice_id}] is missing in config/slices.toml",
        ))
    return str(row.get("wo") or slice_id)


def tag_name(kind: str, wo: str) -> str:
    pattern = load_toml("config/gates.toml").get("harness", {}).get(f"{kind}_tag") or "{compact}-" + kind
    return pattern.format(compact=wo.lower().replace("-", ""), wo=wo)


def steps(events: list[dict], wo: str) -> dict[str, dict]:
    """이 일감의 단계별 마지막 기록. 시작 기록이 없으면 빈 표."""
    out: dict[str, dict] = {}
    for e in events:
        if isinstance(e, dict) and e.get("kind") == "flow" and e.get("wo") == wo:
            if e.get("step") == "start":
                out = {}
            out[str(e.get("step"))] = e
    return out if "start" in out else {}


def uses_flow(events: list[dict], wo: str) -> bool:
    return bool(steps(events, wo))


def enabled() -> bool:
    try:
        return load_toml("config/gates.toml").get("harness", {}).get("flow") == "build_first"
    except Stop:
        return False


def gated(events: list[dict], wo: str) -> bool:
    """기존 절차로 시험을 잠근 일감."""
    return any(isinstance(e, dict) and e.get("wo") == wo and e.get("kind") == "test_lock" for e in events)


def handles(events: list[dict], wo: str) -> bool:
    """step.py 가 이 일감을 새 흐름으로 안내할까. 기존 절차로 잠갔거나 끝난 일감은 그대로 둔다."""
    return uses_flow(events, wo) or (enabled() and not gated(events, wo) and not git("tag", "--list", tag_name("closed", wo)))


# ── 나중에 고칠 것 ───────────────────────────────────────────────

def open_later(events: list[dict]) -> list[dict]:
    items: dict[str, dict] = {}
    for e in events:
        if not isinstance(e, dict):
            continue
        if e.get("kind") == "later":
            items[str(e.get("id"))] = e
        elif e.get("kind") == "later_done":
            items.pop(str(e.get("id")), None)
    order = list(WHEN)
    return sorted(items.values(), key=lambda e: (order.index(e["when"]) if e.get("when") in order else 0, str(e.get("ts"))))


def add_later(wo: str, text: str, when: str, repro: str = "") -> dict:
    # 번호를 차례로 매기면 두 세션이 같은 번호를 쓰고 하나가 사라진다
    return log_event("later", id="L-" + uuid.uuid4().hex[:5], wo=wo, text=text, when=when, repro=repro or None)


def later_line(e: dict) -> str:
    key = e.get("when")
    lbl = i18n.t(WHEN.get(key, "?"), WHEN_EN.get(key, "?"))
    return f"{e['id']} [{lbl}] {e.get('text')} (`{e.get('wo')}`)"


def closed_later_for_wo(events: list[dict], wo: str) -> list[tuple[dict, dict]]:
    """이 일감에서 닫힌 later 항목과 대응하는 later_done 기록."""
    opened: dict[str, dict] = {}
    closed: dict[str, dict] = {}
    for e in events:
        if not isinstance(e, dict):
            continue
        if e.get("kind") == "later":
            opened[str(e.get("id"))] = e
            closed.pop(str(e.get("id")), None)
        elif e.get("kind") == "later_done":
            closed[str(e.get("id"))] = e
    return [(opened[i], d) for i, d in closed.items() if i in opened and opened[i].get("wo") == wo]


def _norm_posix(p: str) -> str:
    s = p.strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def _parse_false_positive(how: str, flag: bool) -> tuple[bool, str]:
    """(오탐 여부, 빈 까닭이 아닌지 확인한 사유). 오탐이 아니면 (False, 원문)."""
    m = _FALSE_POSITIVE_PREFIX.match(how)
    if m:
        return True, m.group(1).strip()
    if flag:
        return True, how.strip()
    return False, how.strip()


def _parse_checked(how: str, flag_val: str) -> tuple[bool, str]:
    """(직접 확인 여부, 사유/절차). 직접 확인이 아니면 (False, 원문)."""
    m = _CHECKED_PREFIX.match(how)
    if flag_val:
        return True, flag_val.strip()
    if m:
        return True, m.group(1).strip()
    return False, how.strip()


def _test_files() -> list[str]:
    out = []
    for rel in git("ls-files", "--cached", "--others", "--exclude-standard", check=False).splitlines():
        norm = _norm_posix(rel)
        if norm and is_test(norm) and (ROOT / norm).is_file():
            out.append(norm)
    return out


def _test_names_in_text(text: str, raw_pattern: str) -> set[str]:
    pat = re.compile(raw_pattern, re.MULTILINE)
    return {name for m in pat.finditer(text) if (name := next((g for g in m.groups() if g), ""))}


def _repo_test_map(raw_pattern: str) -> dict[str, list[str]]:
    """테스트 이름 -> 발견된 모든 테스트 파일 경로(중복 제거·정렬)."""
    found: dict[str, set[str]] = {}
    for norm in _test_files():
        try:
            text = (ROOT / norm).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name in _test_names_in_text(text, raw_pattern):
            found.setdefault(name, set()).add(norm)
    return {k: sorted(v) for k, v in found.items()}


def _file_has_test(norm: str, base_name: str, raw_pattern: str | None) -> bool:
    try:
        text = (ROOT / norm).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if raw_pattern:
        return base_name in _test_names_in_text(text, raw_pattern)
    def_re = re.compile(rf"\bdef\s+{re.escape(base_name)}\b")
    word_re = re.compile(rf"\b{re.escape(base_name)}\b")
    return bool(def_re.search(text) or word_re.search(text))


def _split_param(raw_name: str) -> tuple[str, str]:
    """'test_x[retry]' -> ('test_x', 'test_x[retry]'). 괄호가 없으면 (raw_name, '')."""
    cleaned = raw_name.strip().strip("'\"`")
    m = re.match(r"^(.+?)\[(.+)\]$", cleaned)
    if m and m.group(1).strip():
        return m.group(1).strip(), cleaned
    return cleaned, ""


def _parse_test_ref(how: str) -> tuple[str, str, str, str]:
    """(file_hint, class_hint, base_name, exact_name) 를 파싱한다.

    지원 형식:
    - <path>::<Class>::<test_name[param]>
    - <path>::<test_name[param]>
    - <path>::<test_name>
    - <test_name[param]> / <test_name> / '<js test name with spaces>'
    """
    s = how.strip()
    unquoted = s.strip("'\"`")
    parts: list[str] | None = None
    if "::" in unquoted:
        first = unquoted.split("::", 1)[0]
        if first and not re.search(r"\s", first):
            parts = unquoted.split("::")
    if parts is None:
        m = _NODEID_RE.search(s)
        if m:
            raw_nid = m.group(1).strip(".,;:!?'\"`()")
            parts = raw_nid.split("::")
    if parts is not None and len(parts) >= 2:
        file_hint = _norm_posix(parts[0].strip("'\"`"))
        class_hint = parts[-2].strip().strip("'\"`") if len(parts) >= 3 else ""
        tail = parts[-1].strip().strip("'\"`")
        base_name, exact_name = _split_param(tail)
        return file_hint, class_hint, base_name, exact_name
    base_cand, exact_cand = _split_param(unquoted)
    if _IDENT_RE.fullmatch(base_cand):
        return "", "", base_cand, exact_cand
    if unquoted and s != unquoted:
        return "", "", base_cand, exact_cand
    return "", "", "", ""


def _disambiguate_error(test_name: str, files: list[str]) -> Stop:
    shown = ", ".join(files[:4])
    more = " ..." if len(files) > 4 else ""
    return Stop(i18n.t(
        f"`{test_name}` 가 여러 테스트 파일에 있다 ({shown}{more}). `<경로>::{test_name}` 형식으로 지정한다",
        f"`{test_name}` matches multiple test files ({shown}{more}). Disambiguate with `<path>::{test_name}`",
    ))


def _resolve_existing_test(how: str) -> tuple[str, str, str, str]:
    """--how 에서 실제 저장소 테스트 파일에 존재하는 시험을 찾아 (base_name, resolved_rel_path, class_hint, exact_name) 를 돌려준다."""
    raw_pat = getattr(load_adapter(), "TEST_NAME_PATTERN", None)
    file_hint, class_hint, base_name, exact_name = _parse_test_ref(how)
    if file_hint:
        fp = PurePosixPath(file_hint)
        target_path = ROOT / file_hint
        if fp.is_absolute() or ".." in fp.parts or not target_path.is_file():
            raise Stop(i18n.t(
                f"지정한 테스트 파일이 없다: {file_hint}",
                f"Specified test file does not exist: {file_hint}",
            ))
        if not base_name or not _file_has_test(file_hint, base_name, raw_pat):
            # 문장 뒤에 설명이 붙은 경우(예: "tests/test_fix.py::test_real 추가하여 검증")만 토큰으로 1회 재시도한다.
            m_tok = _NODEID_RE.search(how)
            if m_tok:
                tok_parts = m_tok.group(1).strip(".,;:!?'\"`()").split("::")
                if len(tok_parts) >= 2:
                    t_file = _norm_posix(tok_parts[0].strip("'\"`"))
                    t_cls = tok_parts[-2].strip().strip("'\"`") if len(tok_parts) >= 3 else ""
                    t_base, t_exact = _split_param(tok_parts[-1].strip().strip("'\"`"))
                    if t_file == file_hint and t_base and _file_has_test(file_hint, t_base, raw_pat):
                        return t_base, file_hint, t_cls, t_exact
            raise Stop(i18n.t(
                f"테스트 파일 `{file_hint}` 에서 `{base_name or how.strip()}` 를 찾지 못했다",
                f"Test `{base_name or how.strip()}` was not found in `{file_hint}`",
            ))
        return base_name, file_hint, class_hint, exact_name

    if raw_pat:
        known = _repo_test_map(raw_pat)
        if base_name:
            files = known.get(base_name)
            if not files:
                return base_name, "", class_hint, exact_name
            if len(files) > 1:
                raise _disambiguate_error(base_name, files)
            return base_name, files[0], class_hint, exact_name
        stripped = how.strip().strip("'\"`")
        if stripped in known:
            files = known[stripped]
            if len(files) > 1:
                raise _disambiguate_error(stripped, files)
            return stripped, files[0], "", ""
        for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", how):
            if tok in known:
                files = known[tok]
                if len(files) > 1:
                    raise _disambiguate_error(tok, files)
                return tok, files[0], "", ""
        return "", "", "", ""

    # 어댑터에 TEST_NAME_PATTERN 이 없을 때만 기본 패턴으로 확인한다
    if not base_name:
        return "", "", "", ""
    matches = [norm for norm in _test_files() if _file_has_test(norm, base_name, None)]
    if len(matches) > 1:
        raise _disambiguate_error(base_name, matches)
    if len(matches) == 1:
        return base_name, matches[0], class_hint, exact_name
    return base_name, "", class_hint, exact_name


def test_report_paths(verify: dict | None = None) -> list[str]:
    try:
        gates = load_toml("config/gates.toml").get("gate", [])
    except Stop:
        return []
    if verify is not None:
        verify_gates = verify.get("gates") if isinstance(verify.get("gates"), dict) else {}
        return [
            str(g["test_report"])
            for g in gates
            if isinstance(g, dict) and g.get("test_report") and verify_gates.get(str(g.get("id") or "")) is True
        ]
    return [str(g["test_report"]) for g in gates if isinstance(g, dict) and g.get("test_report")]


def _matches_test_name(name: str, test_name: str, test_exact: str) -> bool:
    if test_exact:
        return name == test_exact
    return (
        name == test_name
        or name.startswith(f"{test_name}[")
        or name.endswith(f" > {test_name}")
        or name.endswith(f" {test_name}")
    )


def _matches_attribution(tc: ET.Element, test_file: str, test_class: str) -> bool:
    if test_file:
        norm_want = _norm_posix(test_file)
        tc_file = tc.attrib.get("file", "").strip()
        if tc_file:
            norm_tc = _norm_posix(tc_file)
            if norm_tc != norm_want and not norm_tc.endswith("/" + norm_want):
                return False
            if test_class:
                tc_cls = tc.attrib.get("classname", "").strip()
                if tc_cls and not re.search(rf"(?:^|[./\\:]){re.escape(test_class)}(?:$|[./\\:])", tc_cls):
                    return False
            return True
        tc_cls = tc.attrib.get("classname", "").strip()
        if tc_cls and " " not in tc_cls and ">" not in tc_cls:
            stem = PurePosixPath(norm_want).stem
            if not re.search(rf"(?:^|[./\\:]){re.escape(stem)}(?:$|[./\\:])", tc_cls):
                return False
            if test_class and not re.search(rf"(?:^|[./\\:]){re.escape(test_class)}(?:$|[./\\:])", tc_cls):
                return False
    elif test_class:
        tc_cls = tc.attrib.get("classname", "").strip()
        if tc_cls and not re.search(rf"(?:^|[./\\:]){re.escape(test_class)}(?:$|[./\\:])", tc_cls):
            return False
    return True


def _check_test_in_reports(
    test_name: str,
    report_paths: list[str],
    *,
    test_file: str = "",
    test_class: str = "",
    test_exact: str = "",
) -> str:
    """JUnit XML 보고서들에서 test_name 통과 여부를 확인한다. 빈 글이면 통과, 아니면 막는 까닭."""
    label = test_exact or test_name
    if not report_paths:
        return i18n.t(
            f"config/gates.toml 에 통과한 게이트의 test_report 가 없어 `{label}` 실행 여부를 확인할 수 없다",
            f"No passing gate test_report configured in config/gates.toml to verify `{label}`",
        )
    missing: list[str] = []
    unreadable: list[str] = []
    matched = 0
    bad_states: list[str] = []
    for rel in report_paths:
        p = ROOT / rel
        if not p.is_file():
            missing.append(rel)
            continue
        try:
            root = ET.parse(p).getroot()
        except (ET.ParseError, OSError):
            unreadable.append(rel)
            continue
        for tc in root.iter("testcase"):
            name = tc.attrib.get("name", "")
            if _matches_test_name(name, test_name, test_exact) and _matches_attribution(tc, test_file, test_class):
                matched += 1
                for tag in ("failure", "error", "skipped"):
                    if tc.find(tag) is not None:
                        bad_states.append(f"{name}:{tag} ({rel})")
    if bad_states:
        detail = ", ".join(bad_states[:3])
        return i18n.t(
            f"수정 시험 `{label}` 가 통과하지 못했다: {detail}",
            f"Regression test `{label}` did not pass: {detail}",
        )
    if matched == 0:
        if unreadable and not missing and len(unreadable) == len(report_paths):
            u = ", ".join(unreadable)
            return i18n.t(
                f"수정 시험 `{label}` 확인 실패 — 테스트 보고서를 읽을 수 없다: {u}",
                f"Cannot verify regression test `{label}` — unreadable test report: {u}",
            )
        if missing and not unreadable and len(missing) == len(report_paths):
            m = ", ".join(missing)
            return i18n.t(
                f"수정 시험 `{label}` 확인 실패 — 테스트 보고서가 없다: {m}",
                f"Cannot verify regression test `{label}` — missing test report: {m}",
            )
        extra = []
        if missing:
            extra.append(i18n.t(f"없음: {', '.join(missing)}", f"missing: {', '.join(missing)}"))
        if unreadable:
            extra.append(i18n.t(f"읽기 실패: {', '.join(unreadable)}", f"unreadable: {', '.join(unreadable)}"))
        suffix = f" ({'; '.join(extra)})" if extra else ""
        return i18n.t(
            f"수정 시험 `{label}` 가 JUnit XML 보고서에서 실행되지 않았다{suffix}",
            f"Regression test `{label}` was not executed in JUnit XML report{suffix}",
        )
    return ""


def _slice_for_wo(wo: str) -> str:
    try:
        slices = load_toml("config/slices.toml").get("slice", {})
    except Stop:
        return ""
    for sid, row in slices.items():
        if isinstance(row, dict) and str(row.get("wo") or sid) == wo:
            return str(sid)
    return ""


def _later_report_blockers(events: list[dict], wo: str, verify: dict | None) -> list[str]:
    out: list[str] = []
    reports: list[str] | None = None
    for item, done in closed_later_for_wo(events, wo):
        if item.get("when") != "merge" or done.get("invalid") is True or done.get("mode") == "checked":
            continue
        tname = done.get("test")
        if not isinstance(tname, str) or not tname.strip():
            out.append(i18n.t(
                f"{item['id']}: 닫힘 기록(later_done)의 시험 정보가 손상되었거나 비어 있다. `flow.py later done {item['id']}` 로 다시 닫는다",
                f"{item['id']}: corrupted or missing test field in later_done record. Re-close with `flow.py later done {item['id']}`",
            ))
            continue
        if reports is None:
            reports = test_report_paths(verify)
        tfile = done.get("test_file") if isinstance(done.get("test_file"), str) else ""
        tclass = done.get("test_class") if isinstance(done.get("test_class"), str) else ""
        texact = done.get("test_exact") if isinstance(done.get("test_exact"), str) else ""
        err = _check_test_in_reports(tname.strip(), reports, test_file=tfile, test_class=tclass, test_exact=texact)
        if err:
            out.append(f"{item['id']}: {err}")
    return out


def cmd_later(args: argparse.Namespace) -> int:
    events = read_events()
    if args.what == "list":
        for e in open_later(events):
            print("- " + later_line(e))
            if e.get("repro"):
                print(f"  {i18n.t('재현', 'Repro')}: {e['repro']}")
        return 0
    if args.what == "add":
        if not (args.wo and args.text and args.when):
            raise Stop(i18n.t(
                "later add 에는 --wo · --text · --when 이 필요하다",
                "later add requires --wo, --text, and --when",
            ))
        print(f"{i18n.t('남김', 'Added')}: " + later_line(add_later(args.wo, args.text, args.when, args.repro)))
        return 0
    all_later: dict[str, dict] = {}
    for e in events:
        if not isinstance(e, dict):
            continue
        if e.get("kind") == "later":
            all_later[str(e.get("id"))] = e
    if args.id not in all_later:
        raise Stop(i18n.t(f"알 수 없는 항목이다: {args.id}", f"Unknown item: {args.id}"))
    open_items = {e["id"]: e for e in open_later(events)}
    is_amend = args.id not in open_items
    target = all_later[args.id]
    target_wo = str(target.get("wo") or "")
    if is_amend and target_wo and "close" in steps(events, target_wo):
        raise Stop(i18n.t(
            f"이미 종료된 일감({target_wo})의 항목은 닫는 근거를 바꿀 수 없다: {args.id}",
            f"Cannot amend close evidence for already-closed slice ({target_wo}): {args.id}",
        ))
    how_raw = args.how or ""
    checked_raw = getattr(args, "checked", "") or ""
    fp_flag = bool(getattr(args, "false_positive", False))
    is_invalid, reason = _parse_false_positive(how_raw, fp_flag)
    is_checked, checked_desc = _parse_checked(how_raw, checked_raw)
    if is_invalid and is_checked:
        raise Stop(i18n.t(
            "--false-positive 와 --checked(또는 직접 확인:) 는 함께 쓸 수 없다",
            "--false-positive and --checked (or 'checked:') cannot be used together",
        ))
    if not how_raw.strip() and not checked_raw:
        raise Stop(i18n.t(
            "later done 에는 --how(시험 이름·오탐 사유) 또는 --checked(직접 확인 절차·결과) 가 필요하다",
            "later done requires --how (test name / false-positive reason) or --checked (direct check procedure & result)",
        ))
    if is_invalid:
        if not reason or len(re.findall(r"[A-Za-z0-9\uac00-\ud7a3]", reason)) < 2:
            raise Stop(i18n.t(
                "오탐·틀린 지적으로 닫을 때는 의미 있는 까닭(문자/숫자 2자 이상)을 적는다",
                "A meaningful reason (at least 2 letters/digits) is required when closing as false positive / invalid",
            ))
        log_event("later_done", id=args.id, how=how_raw, invalid=True)
        verb = i18n.t("닫는 근거 갱신", "Updated close evidence") if is_amend else i18n.t("닫음 (오탐·틀린 지적)", "Closed (false positive)")
        print(f"{verb}: {args.id}")
        return 0
    if is_checked:
        if len(re.sub(r"\s+", "", checked_desc)) < 5 or len(re.findall(r"[A-Za-z0-9\uac00-\ud7a3]", checked_desc)) < 2:
            raise Stop(i18n.t(
                "직접 확인으로 닫을 때는 절차와 결과를 공백 제외 5자 이상(문자/숫자 포함) 적는다",
                "Direct non-test check description must be at least 5 non-space characters including letters/digits",
            ))
        log_event("later_done", id=args.id, how=checked_desc, mode="checked")
        verb = i18n.t("닫는 근거 갱신", "Updated close evidence") if is_amend else i18n.t("닫음 (직접 확인)", "Closed (direct check)")
        print(f"{verb}: {args.id}")
        return 0
    if target.get("when") == "merge":
        test_name, found_in, class_hint, exact_name = _resolve_existing_test(how_raw)
        if not found_in:
            if test_name:
                raise Stop(i18n.t(
                    f"저장소의 테스트 파일에서 `{test_name}` 를 찾지 못했다. 실제 시험 이름을 적거나 --checked \"<절차·결과>\" 또는 --false-positive / '틀린 지적: <까닭>' 으로 닫는다",
                    f"Test `{test_name}` was not found in repository test files. Provide an existing test name, or close with --checked \"<procedure & result>\" or --false-positive / 'false positive: <reason>'",
                ))
            raise Stop(i18n.t(
                "합치기 전 항목을 닫으려면 --how 에 실제 존재하는 시험 이름을 적거나 --checked \"<절차·결과>\" 또는 --false-positive / '틀린 지적: <까닭>' 을 쓴다",
                "Closing a before-merge item requires an existing test name in --how, --checked \"<procedure & result>\", or --false-positive / 'false positive: <reason>'",
            ))
        log_event(
            "later_done",
            id=args.id,
            how=how_raw,
            test=test_name,
            test_file=found_in,
            test_class=class_hint or None,
            test_exact=exact_name or None,
        )
        label = exact_name or test_name
        verb = i18n.t("닫는 근거 갱신", "Updated close evidence") if is_amend else i18n.t("닫음", "Closed")
        print(f"{verb}: {args.id} ({label})")
        existing_reports = [r for r in test_report_paths() if (ROOT / r).is_file()]
        if existing_reports and _check_test_in_reports(
            test_name,
            existing_reports,
            test_file=found_in,
            test_class=class_hint,
            test_exact=exact_name,
        ):
            sid = _slice_for_wo(target_wo) or "<SLICE>"
            print(i18n.t(
                f"힌트: 기존 테스트 보고서에서 `{label}` 통과가 아직 확인되지 않았다. `python harness/flow.py verify --slice {sid}` 를 돌린다",
                f"Hint: `{label}` has not passed in existing JUnit report(s) yet. Run `python harness/flow.py verify --slice {sid}`",
            ))
        return 0
    log_event("later_done", id=args.id, how=how_raw)
    verb = i18n.t("닫는 근거 갱신", "Updated close evidence") if is_amend else i18n.t("닫음", "Closed")
    print(f"{verb}: {args.id}")
    return 0


# ── 단계 ─────────────────────────────────────────────────────────

def dirty() -> list[str]:
    return [ln[3:] for ln in git("status", "--porcelain").splitlines() if not ln[3:].strip('"').startswith("reports/")]


def require_clean() -> None:
    d = dirty()
    if d:
        joined = ", ".join(d[:5])
        raise Stop(i18n.t(f"커밋하지 않은 변경이 있다: {joined}", f"Uncommitted changes found: {joined}"))


def put_tag(tag: str, text: str) -> str:
    """지금 커밋에 태그를 붙인다. 기록하기 전에 끊겨 태그만 남은 경우 같은 커밋이면 이어 간다."""
    head, there = git("rev-parse", "HEAD"), git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}", check=False)
    if there and there != head:
        raise Stop(i18n.t(
            f"태그 {tag} 가 다른 커밋 {there[:9]} 에 이미 있다. 태그는 옮기지 않는다",
            f"Tag {tag} already points to {there[:9]}. Tags are not moved",
        ))
    if not there:
        git("tag", "-a", tag, "-m", text)
    return head


def contains(sha: str, head: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", sha, head], cwd=ROOT, capture_output=True).returncode == 0


def product_changed(a: str, b: str) -> list[str]:
    return git("diff", "--name-only", a, b, "--", ".", *NOT_PRODUCT).splitlines()


def dirty_at(root: Path) -> list[str]:
    return [ln[3:] for ln in git_at(root, "status", "--porcelain").splitlines() if not ln[3:].strip('"').startswith("reports/")]


def require_clean_at(root: Path) -> None:
    d = dirty_at(root)
    if d:
        joined = ", ".join(d[:5])
        raise Stop(i18n.t(f"커밋하지 않은 변경이 있다: {joined}", f"Uncommitted changes found: {joined}"))


def changed_lines_at(root: Path, a: str, b: str) -> dict[str, tuple[list[str], list[str]]]:
    """파일 → (지운 줄, 더한 줄). 문서 · 기록은 뺀다."""
    out: dict[str, tuple[list[str], list[str]]] = {}
    old = cur = ""
    for ln in git_at(root, "diff", "--no-ext-diff", "--no-color", "--no-renames", "-U0", a, b, "--", ".", *NOT_PRODUCT).splitlines():
        if ln.startswith("diff --git "):
            cur = ""
        elif not cur and ln.startswith("--- "):
            old = ln[6:].rstrip("\t")
        elif not cur and ln.startswith("+++ "):
            cur = old if ln.startswith("+++ /dev/null") else ln[6:].rstrip("\t")
            out[cur] = ([], [])
        elif cur and ln[:1] in "-+":
            out[cur][ln[0] == "+"].append(ln[1:])
    return out


def changed_lines(a: str, b: str) -> dict[str, tuple[list[str], list[str]]]:
    return changed_lines_at(ROOT, a, b)


def is_test(path: str) -> bool:
    fn = getattr(load_adapter(), "is_test_path", None)
    return bool(fn and fn(path)) or bool(re.search(r"\.(test|spec)\.\w+$", path))


def why_not_small(slice_id: str, a: str, b: str) -> str:
    """검토를 건너뛸 수 없는 까닭. 빈 글이면 작은 일이다. 모르겠으면 검토받는다."""
    if load_toml("config/slices.toml").get("slice", {}).get(slice_id, {}).get("risk") == "high":
        return i18n.t("위험도가 high 다", "risk is high")
    files = product_changed(a, b)
    src = [f for f in files if not is_test(f)]
    if not src:
        return i18n.t("바뀐 제품 코드가 없다", "no product source files changed")
    if len(src) == len(files):
        return i18n.t("시험이 함께 바뀌지 않았다", "no tests changed alongside source")
    if len(src) > SMALL_FILES:
        return i18n.t(f"제품 파일이 {len(src)}개 바뀌었다", f"{len(src)} source files changed")
    lines = changed_lines(a, b)
    if any(f not in lines for f in src):
        return i18n.t("읽을 수 없는 파일이 바뀌었다", "unreadable/binary file changed")
    body = [ln for f in src for side in lines[f] for ln in side]
    if len(body) > SMALL_LINES:
        return i18n.t(f"제품 코드가 {len(body)}줄 바뀌었다", f"{len(body)} source lines changed")
    hit = next((m.group(0) for ln in body if (m := RISKY.search(ln))), "")
    if hit:
        tok = hit.strip()
        return i18n.t(
            f"되돌리기 어려운 일일 수 있다 (바뀐 줄에 {tok})",
            f"potentially irreversible change (matched '{tok}')",
        )
    return i18n.t("시험이 약해졌다", "tests appear weakened") if weakened(a, b) else ""


_GAMING_EN = {
    "테스트 건너뛰기": "test skip/xfail marker",
    "커버리지 제외": "coverage exclusion",
    "돌연변이 제외": "mutation exclusion",
    "타입 검사 무시": "type-ignore comment",
    "린트 무시": "lint-ignore (noqa) comment",
    "테스트 실행 중인지 감지 (테스트 때만 다르게 동작)": "test-environment detection",
    "테스트 실행 중인지 감지": "test-environment detection",
    "변이 실행 중인지 감지 (변이 때만 다르게 동작)": "mutation-environment detection",
    "예외 삼키기": "swallowed exception",
    "성질 테스트 예시 수를 한 자리로 축소": "single-digit property-test examples",
}


def _norm_rel_path(path: str) -> str:
    norm = path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _has_harness(root: Path) -> bool:
    return (root / "harness" / "UPSTREAM").is_file() or (root / "harness" / "flow.py").is_file()


def _spot_ledger_paths(target_root: Path, has_harness: bool | None = None) -> tuple[Path, Path]:
    resolved = target_root.resolve()
    hh = _has_harness(resolved) if has_harness is None else has_harness
    if resolved == ROOT.resolve() or hh:
        base = resolved / "reports"
        return base / "events.jsonl", base / "review"
    h8 = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:8]
    ext = Path.home() / ".agent-harness" / "review" / f"{resolved.name}_{h8}"
    return ext / "events.jsonl", ext / "reports"


def _read_spot_events(target_root: Path, has_harness: bool | None = None) -> list[dict]:
    resolved = target_root.resolve()
    hh = _has_harness(resolved) if has_harness is None else has_harness
    if resolved == ROOT.resolve() or hh:
        return read_events_at(resolved)
    events_path, _ = _spot_ledger_paths(resolved, has_harness=False)
    if not events_path.is_file():
        return []
    out: list[dict] = []
    for ln in events_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _append_spot_event(target_root: Path, has_harness: bool, kind: str, **fields: object) -> dict:
    resolved = target_root.resolve()
    if resolved == ROOT.resolve() or has_harness:
        return log_event_at(resolved, kind, **fields)
    from datetime import datetime, timezone
    events_path, _ = _spot_ledger_paths(resolved, has_harness=False)
    event = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kind": kind,
        "head": git_at(resolved, "rev-parse", "--short", "HEAD", check=False),
        "branch": git_at(resolved, "rev-parse", "--abbrev-ref", "HEAD", check=False),
        **fields,
    }
    events_path.parent.mkdir(parents=True, exist_ok=True)
    with events_path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event


def _detect_target_python(target_root: Path) -> str:
    candidates = [target_root.resolve()]
    common_raw = git_at(target_root, "rev-parse", "--git-common-dir", check=False)
    if common_raw:
        p_common = Path(common_raw)
        common_dir = p_common.resolve() if p_common.is_absolute() else (target_root / p_common).resolve()
        if common_dir.parent.is_dir() and common_dir.parent != candidates[0]:
            candidates.append(common_dir.parent)
    for base in candidates:
        try:
            subdirs = sorted(p for p in base.iterdir() if p.is_dir() and p.name != ".git")
        except OSError:
            continue
        for env_dir in subdirs:
            if not (env_dir / "pyvenv.cfg").is_file():
                continue
            for rel in (Path("Scripts/python.exe"), Path("bin/python")):
                cand = env_dir / rel
                if cand.is_file():
                    return str(cand)
    return ""


def weakened_at(root: Path, a: str, b: str) -> list[str]:
    """시험이 사라지거나 느슨해진 자리. 막지 않고 알린다: 까닭이 있는 변경인지는 사용자가 정한다."""
    use_adapter = root.resolve() == ROOT.resolve()
    if use_adapter:
        ad = load_adapter()
        name = re.compile(getattr(ad, "TEST_NAME_PATTERN", None) or r"(?!)")
        claim = re.compile(getattr(ad, "ASSERT_PATTERN", None) or r"(?!)")
        gaming_patterns = getattr(ad, "GAMING_PATTERNS", ())
        quiet_in_tests = getattr(ad, "QUIET_IN_TESTS", ())
        test_fn = is_test
    else:
        name = _FALLBACK_TEST_NAME_RE
        claim = _FALLBACK_ASSERT_RE
        gaming_patterns = _FALLBACK_GAMING_PATTERNS
        quiet_in_tests = ()
        test_fn = lambda p: is_spot_test(p, use_adapter=False)  # noqa: E731
    lines, out = changed_lines_at(root, a, b), []

    def names(side: int, only: str = "") -> set[str]:
        return {next(g for g in m.groups() if g) for f, v in lines.items() if test_fn(f) and only in ("", f) for ln in v[side] if (m := name.search(ln))}

    kept = names(1)
    for f, (minus, plus) in lines.items():
        if test_fn(f):
            gone = sorted(names(0, f) - kept)
            if gone:
                more_ko = " 등" if len(gone) > 4 else ""
                more_en = " etc." if len(gone) > 4 else ""
                joined = ", ".join(gone[:4])
                out.append(i18n.t(
                    f"`{f}` 에서 시험 {len(gone)}개가 사라졌다: {joined}{more_ko}",
                    f"`{f}` removed {len(gone)} test(s): {joined}{more_en}",
                ))
            less = sum(bool(claim.search(ln)) for ln in minus) - sum(bool(claim.search(ln)) for ln in plus)
            if less > 0 and not gone:
                out.append(i18n.t(
                    f"`{f}` 에서 확인하는 줄이 {less}개 줄었다",
                    f"`{f}` has {less} fewer assertion line(s)",
                ))
        for pat, why, *scope in gaming_patterns:
            if test_fn(f) and (scope[:1] == ["non_test"] or why in quiet_in_tests):
                continue
            n = sum(bool(re.search(pat, ln)) for ln in plus) - sum(bool(re.search(pat, ln)) for ln in minus)
            if n > 0:
                why_en = _GAMING_EN.get(why, why)
                out.append(i18n.t(
                    f"`{f}` 에 {why} {n}곳이 늘었다",
                    f"`{f}` added {n} instance(s) of {why_en}",
                ))
    return out


def weakened(a: str, b: str) -> list[str]:
    """시험이 사라지거나 느슨해진 자리. 막지 않고 알린다: 까닭이 있는 변경인지는 사용자가 정한다."""
    return weakened_at(ROOT, a, b)


def show_weakened(a: str, b: str) -> list[str]:
    found = weakened(a, b)
    if found:
        head = i18n.t(
            "시험이나 검사가 약해진 자리다. 까닭과 함께 사용자에게 그대로 알린다:",
            "Tests or checks appear weakened. Report these with reasons to the user:",
        )
        print(head + "\n" + "\n".join("- " + w for w in found))
    return found


def started(args: argparse.Namespace) -> tuple[str, dict[str, dict]]:
    wo = wo_of(args.slice)
    st = steps(read_events(), wo)
    if not st:
        raise Stop(i18n.t(
            f"시작하지 않은 일감이다: python harness/flow.py start --slice {args.slice}",
            f"Slice has not started yet: python harness/flow.py start --slice {args.slice}",
        ))
    return wo, st


def cmd_start(args: argparse.Namespace) -> int:
    wo = wo_of(args.slice)
    events = read_events()
    if uses_flow(events, wo):
        raise Stop(i18n.t(f"{wo} 는 이미 시작했다", f"{wo} has already started"))
    if gated(events, wo):
        raise Stop(i18n.t(
            f"{wo} 는 옛 절차로 시험을 잠근 일감이라 새 흐름으로 시작할 수 없다",
            f"{wo} has locked tests from the legacy flow and cannot start in build_first",
        ))
    require_clean()
    tag = tag_name("base", wo)
    sha = put_tag(tag, f"{wo} 시작")
    log_event("base_tag", wo=wo, tag=tag, sha=sha)
    log_event("flow", step="start", wo=wo, slice=args.slice, sha=sha)
    print(i18n.t(
        f"시작: {wo} ({sha[:9]})\n명세대로 바로 구현하고 핵심 동작과 가장 위험한 실패 경로를 시험으로 쓴다. 커밋한 뒤 다음 할 일: python harness/step.py --slice {args.slice}",
        f"Started: {wo} ({sha[:9]})\nImplement per spec with tests for core behavior and key failure paths. After committing, run: python harness/step.py --slice {args.slice}",
    ))
    left = [e for e in open_later(events) if e.get("when") != "someday"]
    if left:
        print(i18n.t("먼저 볼 만한 남은 문제:", "Open items worth checking first:") + "\n" + "\n".join("- " + later_line(e) for e in left[:5]))
    return 0


def findings_detail(text: str) -> list[tuple[str, str, bool]]:
    """지적 표의 차단 · 수정 · 확인 필요 · 기록 줄 → (언제까지, 내용, 결함 여부).

    기록은 결함 수에 세지 않지만, 검토자가 합치기 전/쓰기 전에 보라고 한 것은 notes 로 함께 올린다.
    """
    out: list[tuple[str, str, bool]] = []
    for ln in text.splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")] if ln.lstrip().startswith("|") else []
        grade = next((i for i, c in enumerate(cells) if re.fullmatch(r"차단|수정|확인 필요|기록", c.strip("*` "))), None)
        if grade is None:
            continue
        when = next((k for k, v in WHEN.items() if v in cells[-1]), None)
        is_defect = "기록" not in cells[grade]
        if not is_defect:
            if when not in ("merge", "use"):
                continue
            when = "use"
        body = " · ".join(c for c in (cells[grade + 1:-1] if when else cells[grade + 1:]) if c)
        out.append((when or ("merge" if "차단" in cells[grade] else "use"), re.sub(r"\s+", " ", body)[:400] or "검토 보고서를 본다", is_defect))
    return out


def findings(text: str) -> list[tuple[str, str]]:
    """지적 표의 차단 · 수정 · 확인 필요 줄 → (언제까지, 내용). 기한이 없거나 못 읽으면 차단은 합치기 전, 나머지는 쓰기 전.

    기록은 막지 않지만, 검토자가 쓰기 전에 고치라고 한 것은 함께 올린다(전부터 있던 데이터 손실 같은 것).
    """
    return [(when, body) for when, body, _ in findings_detail(text)]


def is_spot_excluded(path: str, *, include_harness: bool = False, has_harness: bool = True) -> bool:
    """하네스·문서·스타일·이미지·자료·잠금 파일을 뺀다. 실행 가능한 제품 코드와 시험 파일은 남긴다."""
    norm = _norm_rel_path(path)
    if any(norm.startswith(pref) for pref in SPOT_EXCLUDED_PREFIXES):
        return True
    if has_harness and not include_harness and (
        norm in SPOT_HARNESS_FILES or any(norm.startswith(pref) for pref in SPOT_HARNESS_PREFIXES)
    ):
        return True
    posix = PurePosixPath(norm)
    if posix.name in SPOT_LOCKFILE_NAMES:
        return True
    return posix.suffix.lower() in SPOT_EXCLUDED_EXTS


def is_spot_test(path: str, *, use_adapter: bool = True) -> bool:
    """즉석 검토에서 참고용으로 분리할 시험 파일 여부."""
    norm = _norm_rel_path(path)
    parts = norm.split("/")
    name = parts[-1]
    if use_adapter:
        try:
            if is_test(norm):
                return True
        except Exception:
            pass
    if any(p in ("tests", "__tests__") for p in parts[:-1]):
        return True
    if re.search(r"(?:^test_.*|_test|\.(?:test|spec)|Test)\.[^./]+$", name):
        return True
    return False


def diff_numstat(
    a: str,
    b: str,
    *,
    root: Path | None = None,
    include_harness: bool = False,
    has_harness: bool | None = None,
    deferred_data: list[dict] | None = None,
) -> tuple[list[dict], list[str]]:
    """커밋 범위 a..b 의 실행 대상 파일(경로, added, deleted, binary)과 제외된 파일 목록."""
    r = ROOT if root is None else root
    hh = _has_harness(r) if has_harness is None else has_harness
    p = subprocess.run(
        ["git", "-c", "core.quotepath=false", "diff", "--no-ext-diff", "--no-color", "--no-renames", "--numstat", a, b, "--", "."],
        cwd=r, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if p.returncode != 0:
        detail = p.stderr.strip()[-200:]
        raise Stop(i18n.t(f"git diff 실패: {detail}", f"git diff failed: {detail}"))
    selected: list[dict] = []
    excluded: list[str] = []
    for ln in p.stdout.splitlines():
        parts = ln.split("\t", 2)
        if len(parts) != 3:
            continue
        add_s, del_s, path = parts
        norm_p = _norm_rel_path(path)
        if is_spot_excluded(norm_p, include_harness=include_harness, has_harness=hh):
            excluded.append(norm_p)
            continue
        is_bin = add_s == "-" or del_s == "-"
        added = 0 if is_bin else int(add_s)
        deleted = 0 if is_bin else int(del_s)
        entry = {"path": norm_p, "added": added, "deleted": deleted, "lines": added + deleted, "binary": is_bin}
        if not is_bin and PurePosixPath(norm_p).suffix.lower() == ".json" and entry["lines"] > SPOT_LARGE_JSON_LINES:
            if deferred_data is not None:
                deferred_data.append(entry)
            continue
        selected.append(entry)
    return selected, excluded


def score_spot_risk(entry: dict, lines_by_file: dict[str, tuple[list[str], list[str]]]) -> int:
    """파일 경로와 바뀐 줄에서 7가지 위험 신호 점수를 계산한다."""
    path = entry["path"]
    score = 3 if SPOT_RISK_PATH_RE.search(path) else 0
    minus, plus = lines_by_file.get(path, ([], []))
    hits = sum(1 for ln in (*minus, *plus) if SPOT_RISK_LINE_RE.search(ln))
    return score + min(5, hits)


def prepare_spot_files(
    selected: list[dict],
    *,
    root: Path,
    base: str,
    head: str,
) -> tuple[list[dict], list[str]]:
    """시험 파일은 참고 목록으로 분리하고, 제품 파일은 위험 신호 순으로 점수를 매긴다."""
    use_adapter = root.resolve() == ROOT.resolve()
    product: list[dict] = []
    ref_tests: list[str] = []
    for entry in selected:
        if is_spot_test(entry["path"], use_adapter=use_adapter):
            ref_tests.append(entry["path"])
        else:
            product.append(dict(entry))
    lines_by_file = changed_lines_at(root, base, head) if product else {}
    for entry in product:
        entry["risk"] = score_spot_risk(entry, lines_by_file)
    product.sort(key=lambda x: (-int(x.get("risk", 0)), x["path"]))
    ref_tests.sort()
    return product, ref_tests


def _chunk_tier(files: list[dict], budget: int, start_index: int) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for entry in files:
        parent = PurePosixPath(entry["path"]).parent.as_posix()
        groups.setdefault(parent, []).append(entry)

    # 디렉터리 내 최고 위험 점수 내림차순 → 경로 오름차순으로 우선 묶는다
    ordered_parents = sorted(
        groups,
        key=lambda p: (-max(int(x.get("risk", 0)) for x in groups[p]), p),
    )
    chunks: list[dict] = []
    cur_files: list[dict] = []
    cur_lines = 0

    def flush() -> None:
        nonlocal cur_files, cur_lines
        if not cur_files:
            return
        chunks.append({
            "index": start_index + len(chunks),
            "files": [x["path"] for x in cur_files],
            "added": sum(x["added"] for x in cur_files),
            "deleted": sum(x["deleted"] for x in cur_files),
            "lines": cur_lines,
            "risk": max(int(x.get("risk", 0)) for x in cur_files),
        })
        cur_files = []
        cur_lines = 0

    for parent in ordered_parents:
        grp = sorted(groups[parent], key=lambda x: (-int(x.get("risk", 0)), x["path"]))
        grp_lines = sum(x["lines"] for x in grp)
        if grp_lines <= budget:
            if cur_files and cur_lines + grp_lines > budget:
                flush()
            cur_files.extend(grp)
            cur_lines += grp_lines
            continue
        if cur_files:
            flush()
        for entry in grp:
            el = entry["lines"]
            if cur_files and cur_lines + el > budget:
                flush()
            cur_files.append(entry)
            cur_lines += el
            if cur_lines >= budget:
                flush()
    flush()
    return chunks


def chunk_spot_files(files: list[dict], max_chunk_lines: int = DEFAULT_SPOT_CHUNK_LINES) -> list[dict]:
    """위험 파일 묶음을 먼저 배치하고, 각 계층 안에서 디렉터리 단위로 줄 수 예산에 맞춰 나눈다."""
    budget = max(1, int(max_chunk_lines))
    risk_files = [x for x in files if int(x.get("risk", 0)) > 0]
    other_files = [x for x in files if int(x.get("risk", 0)) <= 0]
    chunks: list[dict] = []
    if risk_files:
        chunks.extend(_chunk_tier(risk_files, budget, 1))
    if other_files:
        chunks.extend(_chunk_tier(other_files, budget, len(chunks) + 1))
    chunks.sort(key=lambda ch: (-int(ch.get("risk", 0)), int(ch["index"])))
    for pos, ch in enumerate(chunks, 1):
        ch["index"] = pos
    return chunks


def _resolve_commit(ref: str, label: str, *, root: Path | None = None) -> str:
    r = ROOT if root is None else root
    sha = git_at(r, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
    if not sha:
        raise Stop(i18n.t(
            f"{label} 커밋을 찾을 수 없다: {ref}",
            f"Cannot resolve {label} commit: {ref}",
        ))
    return sha


def _reject_if_reversed(root: Path, base_sha: str, head_sha: str) -> tuple[str, str]:
    if base_sha != head_sha:
        rev = subprocess.run(
            ["git", "merge-base", "--is-ancestor", head_sha, base_sha],
            cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
        ).returncode == 0
        if rev:
            raise Stop(i18n.t(
                f"커밋 범위가 거꾸로 되어 있다 ({base_sha[:9]}..{head_sha[:9]}). 시작과 끝을 바꿔 지정한다: --range {head_sha[:9]}..{base_sha[:9]}",
                f"Commit range is reversed ({base_sha[:9]}..{head_sha[:9]}). Swap start and end: --range {head_sha[:9]}..{base_sha[:9]}",
            ))
    return base_sha, head_sha


def _parse_spot_range(args: argparse.Namespace, *, root: Path | None = None) -> tuple[str, str]:
    r = ROOT if root is None else root
    given = [bool(args.range), bool(args.since), bool(args.base or args.head)]
    if sum(given) == 0:
        raise Stop(i18n.t(
            "범위가 필요하다: --range <base>..<head>, --since <ref>, 또는 --base <sha> [--head <sha>]",
            "A commit range is required: --range <base>..<head>, --since <ref>, or --base <sha> [--head <sha>]",
        ))
    if sum(given) > 1:
        raise Stop(i18n.t(
            "--range · --since · --base/--head 중 하나만 지정한다",
            "Specify only one of --range, --since, or --base/--head",
        ))
    if args.range:
        raw = args.range.strip()
        if "..." in raw:
            left, right = raw.split("...", 1)
            right = right or "HEAD"
            if not left:
                raise Stop(i18n.t(f"잘못된 범위: {raw}", f"Invalid range: {raw}"))
            l_sha = _resolve_commit(left, "base", root=r)
            r_sha = _resolve_commit(right, "head", root=r)
            mb = git_at(r, "merge-base", l_sha, r_sha, check=False)
            if not mb:
                raise Stop(i18n.t(f"공통 조상을 찾을 수 없다: {raw}", f"No merge-base found for: {raw}"))
            return _reject_if_reversed(r, mb, r_sha)
        if ".." in raw:
            left, right = raw.split("..", 1)
            right = right or "HEAD"
            if not left:
                raise Stop(i18n.t(f"잘못된 범위: {raw}", f"Invalid range: {raw}"))
            return _reject_if_reversed(r, _resolve_commit(left, "base", root=r), _resolve_commit(right, "head", root=r))
        raise Stop(i18n.t(
            f"범위 형식이 올바르지 않다(<base>..<head>): {raw}",
            f"Invalid range format (<base>..<head>): {raw}",
        ))
    if args.since:
        return _reject_if_reversed(r, _resolve_commit(args.since.strip(), "since", root=r), _resolve_commit("HEAD", "head", root=r))
    if not args.base:
        raise Stop(i18n.t("--head 와 함께 --base 가 필요하다", "--base is required when using --head"))
    return _reject_if_reversed(r, _resolve_commit(args.base.strip(), "base", root=r), _resolve_commit((args.head or "HEAD").strip(), "head", root=r))


def _load_head_graph(root: Path) -> tuple[list[str], dict[str, list[str]]]:
    """git rev-list --parents HEAD 1회로 조상 그래프를 만든다."""
    raw = git_at(root, "rev-list", "--parents", "HEAD", check=False)
    order: list[str] = []
    parents: dict[str, list[str]] = {}
    for ln in raw.splitlines():
        toks = ln.strip().split()
        if not toks:
            continue
        sha = toks[0]
        order.append(sha)
        parents[sha] = toks[1:]
    return order, parents


def unreviewed_summary(events: list[dict] | None = None, repo_root: Path | None = None) -> dict:
    """검토한 범위(일감 start..review/close ∪ 온전한 spot base..head) 밖의 미검토 커밋과 제품 파일 수/줄 수."""
    r = ROOT if repo_root is None else repo_root
    hh = _has_harness(r)
    evs = _read_spot_events(r, has_harness=hh) if events is None else events
    has_review = False
    last_sha = ""
    all_anchors: list[str] = []
    slice_ranges: dict[str, dict[str, str]] = {}
    spot_groups: dict[tuple[str, str, object], list[dict]] = {}

    for e in evs:
        if not isinstance(e, dict):
            continue
        kind = e.get("kind")
        if kind == "base_tag" and e.get("sha"):
            all_anchors.append(str(e["sha"]).strip())
        elif kind == "flow":
            wo = str(e.get("wo") or "")
            step = e.get("step")
            sha = str(e.get("sha") or "").strip()
            if step == "start" and wo and sha:
                all_anchors.append(sha)
                slice_ranges[wo] = {"start": sha}
            elif step == "review" and wo and sha:
                has_review = True
                last_sha = sha
                all_anchors.append(sha)
                slice_ranges.setdefault(wo, {})["review"] = sha
            elif step == "close" and wo and sha:
                if e.get("small") is True:
                    continue
                has_review = True
                last_sha = sha
                all_anchors.append(sha)
                slice_ranges.setdefault(wo, {})["close"] = sha
        elif kind == "review_run":
            head = str(e.get("head") or "").strip()
            base = str(e.get("base") or "").strip()
            if head:
                has_review = True
                last_sha = head
                all_anchors.append(head)
            if base:
                all_anchors.append(base)
            if e.get("scope") == "spot" and base and head:
                spot_groups.setdefault((base, head, e.get("round")), []).append(e)

    if not has_review:
        return {"has_baseline": False, "since": None, "commits": 0, "files": 0, "added": 0, "deleted": 0}

    spot_full: list[tuple[str, str]] = []
    spot_partial: list[tuple[str, str, set[str]]] = []
    for (base, head, _rnd), grp in spot_groups.items():
        chunk_counts = {e.get("chunks") for e in grp}
        expected = grp[0].get("chunks") if len(chunk_counts) == 1 else None
        is_valid_count = isinstance(expected, int) and not isinstance(expected, bool) and expected >= 1
        seen_chunks = {e.get("chunk") for e in grp}
        if (
            is_valid_count
            and seen_chunks == set(range(1, expected + 1))
            and not any(e.get("partial") for e in grp)
        ):
            spot_full.append((base, head))
        else:
            reviewed_files = {
                _norm_rel_path(p)
                for e in grp
                for p in (e.get("files") or [])
                if isinstance(p, str)
            }
            spot_partial.append((base, head, reviewed_files))

    # 단 1회의 git rev-list --parents HEAD 로 짧은/전체 해시 해석과 조상·범위 계산을 메모리에서 수행한다.
    graph_order, parents = _load_head_graph(r)
    if not parents:
        return {"has_baseline": False, "since": None, "commits": 0, "files": 0, "added": 0, "deleted": 0}
    resolve_cache: dict[str, str] = {}
    anc_cache: dict[str, set[str]] = {}

    def resolve_in_head(cand: str) -> str:
        c = cand.strip().lower()
        if not c:
            return ""
        if c in resolve_cache:
            return resolve_cache[c]
        found = ""
        if c in parents:
            found = c
        elif len(c) >= 4 and all(ch in "0123456789abcdef" for ch in c):
            matches = [sha for sha in graph_order if sha.startswith(c)]
            if len(matches) == 1:
                found = matches[0]
        resolve_cache[c] = found
        return found

    def ancestors_of(sha: str) -> set[str]:
        if sha in anc_cache:
            return anc_cache[sha]
        visited: set[str] = set()
        stack = [sha]
        while stack:
            cur = stack.pop()
            if cur in visited or cur not in parents:
                continue
            visited.add(cur)
            cached = anc_cache.get(cur)
            if cached is not None:
                visited.update(cached)
                continue
            stack.extend(parents[cur])
        anc_cache[sha] = visited
        return visited

    def non_merge_range(a_sha: str, b_sha: str) -> set[str]:
        if not a_sha or not b_sha:
            return set()
        return {c for c in (ancestors_of(b_sha) - ancestors_of(a_sha)) if len(parents[c]) <= 1}

    last_valid = resolve_in_head(last_sha)
    valid_anchors: list[str] = []
    seen_a: set[str] = set()
    for raw_a in all_anchors:
        va = resolve_in_head(raw_a)
        if va and va not in seen_a:
            seen_a.add(va)
            valid_anchors.append(va)
    if not valid_anchors:
        return {"has_baseline": False, "since": None, "commits": 0, "files": 0, "added": 0, "deleted": 0}

    anchor_ancs = {a: ancestors_of(a) for a in valid_anchors}
    min_anchors = [
        a for a in valid_anchors
        if not any(b != a and b in anchor_ancs[a] for b in valid_anchors)
    ] or valid_anchors
    anchor_args = [f"^{a}" for a in min_anchors]
    log_out = git_at(
        r, "log", "--no-merges", "--no-ext-diff", "--no-color", "--no-renames",
        "--numstat", "--format=COMMIT:%H", "HEAD", *anchor_args, check=False,
    )
    if not log_out:
        return {"has_baseline": True, "since": last_valid or last_sha, "commits": 0, "files": 0, "added": 0, "deleted": 0}

    # 각 커밋별 변경 파일 통계 파싱
    use_adapter = r.resolve() == ROOT.resolve()
    commits_order: list[str] = []
    commit_stats: dict[str, list[tuple[str, int, int]]] = {}
    cur_sha = ""
    for ln in log_out.splitlines():
        if ln.startswith("COMMIT:"):
            cur_sha = ln[7:].strip()
            commits_order.append(cur_sha)
            commit_stats[cur_sha] = []
            continue
        if not cur_sha or "\t" not in ln:
            continue
        parts = ln.split("\t", 2)
        if len(parts) != 3:
            continue
        add_s, del_s, path = parts
        norm_p = _norm_rel_path(path)
        if is_spot_excluded(norm_p, has_harness=hh) or is_spot_test(norm_p, use_adapter=use_adapter):
            continue
        is_bin = add_s == "-" or del_s == "-"
        added = 0 if is_bin else int(add_s)
        deleted = 0 if is_bin else int(del_s)
        if not is_bin and PurePosixPath(norm_p).suffix.lower() == ".json" and (added + deleted) > SPOT_LARGE_JSON_LINES:
            continue
        commit_stats[cur_sha].append((norm_p, added, deleted))

    covered: set[str] = set()
    for sr in slice_ranges.values():
        s_sha = resolve_in_head(sr.get("start", ""))
        e_sha = resolve_in_head(sr.get("review") or sr.get("close") or "")
        covered.update(non_merge_range(s_sha, e_sha))
    for b_raw, h_raw in spot_full:
        covered.update(non_merge_range(resolve_in_head(b_raw), resolve_in_head(h_raw)))

    # 부분 검토된 spot 범위는 이미 본 파일만 차감하고 나머지는 미검토로 남긴다.
    partial_reviewed_by_commit: dict[str, set[str]] = {}
    for b_raw, h_raw, rev_files in spot_partial:
        for csha in non_merge_range(resolve_in_head(b_raw), resolve_in_head(h_raw)):
            partial_reviewed_by_commit.setdefault(csha, set()).update(rev_files)

    uncovered_commits = 0
    file_totals: dict[str, tuple[int, int]] = {}
    for csha in commits_order:
        if csha in covered:
            continue
        reviewed_in_partial = partial_reviewed_by_commit.get(csha, set())
        remaining = [(p, a, d) for p, a, d in commit_stats[csha] if p not in reviewed_in_partial]
        if not remaining:
            continue
        uncovered_commits += 1
        for p, a, d in remaining:
            pa, pd = file_totals.get(p, (0, 0))
            file_totals[p] = (pa + a, pd + d)

    return {
        "has_baseline": True,
        "since": last_valid or last_sha,
        "commits": uncovered_commits,
        "files": len(file_totals),
        "added": sum(a for a, _ in file_totals.values()),
        "deleted": sum(d for _, d in file_totals.values()),
    }


def format_unreviewed_line(info: dict) -> str:
    if not info.get("has_baseline"):
        return i18n.t(
            "참고(미검토): 검토 기록 없음 — 즉석 범위 검토: python harness/flow.py spot --since <ref>",
            "Advisory (unreviewed): no review event recorded — ad-hoc review: python harness/flow.py spot --since <ref>",
        )
    short = str(info["since"])[:9]
    if info["files"] == 0:
        return i18n.t(
            f"참고(미검토): 검토 기록({short} 등) 밖의 실행 코드 변경 없음",
            f"Advisory (unreviewed): no unreviewed executable changes (latest {short})",
        )
    cnum = int(info.get("commits", 0))
    return i18n.t(
        f"참고(미검토): 검토 안 된 변경 커밋 {cnum}개 · 실행 파일 {info['files']}개 (+{info['added']}/-{info['deleted']}줄) [최근 {short}]",
        f"Advisory (unreviewed): {cnum} unreviewed commit(s) · {info['files']} executable file(s) (+{info['added']}/-{info['deleted']} lines) [latest {short}]",
    )


def _format_spot_plan(
    base: str,
    head: str,
    product: list[dict],
    ref_tests: list[str],
    excluded: list[str],
    chunks: list[dict],
    run_chunks: list[dict],
    skipped_chunks: list[dict],
    max_chunk_lines: int,
    deferred_data: list[dict] | None = None,
) -> str:
    tot_add = sum(x["added"] for x in product)
    tot_del = sum(x["deleted"] for x in product)
    tot_lines = tot_add + tot_del
    ddata = deferred_data or []
    data_part_ko = f" · 대용량 JSON 보류 {len(ddata)}개" if ddata else ""
    data_part_en = f" · deferred large JSON: {len(ddata)}" if ddata else ""
    lines = [
        i18n.t(
            f"범위: {base[:9]}..{head[:9]} · 제품 파일 {len(product)}개 (+{tot_add}/-{tot_del}, 총 {tot_lines}줄) · 참고 시험 {len(ref_tests)}개 · 제외 {len(excluded)}개{data_part_ko} · 묶음 예산 {max_chunk_lines}줄",
            f"Range: {base[:9]}..{head[:9]} · product file(s): {len(product)} (+{tot_add}/-{tot_del}, total {tot_lines} lines) · reference tests: {len(ref_tests)} · excluded: {len(excluded)}{data_part_en} · chunk budget: {max_chunk_lines} lines",
        )
    ]
    if product:
        lines.append(i18n.t("선택된 제품 파일 (위험 우선):", "Selected product files (risk-first):"))
        for x in product:
            mark = " (binary)" if x["binary"] else ""
            rscore = int(x.get("risk", 0))
            rtag = f" [risk:{rscore}]" if rscore > 0 else ""
            lines.append(f"  - {x['path']} (+{x['added']}/-{x['deleted']}){mark}{rtag}")
    if ref_tests:
        lines.append(i18n.t("참고용 시험 파일 (묶음 예산 제외):", "Reference test files (not chunked):"))
        for p in ref_tests[:SPOT_MAX_REF_TESTS]:
            lines.append(f"  - {p}")
        if len(ref_tests) > SPOT_MAX_REF_TESTS:
            lines.append(f"  - ... (+{len(ref_tests) - SPOT_MAX_REF_TESTS})")
    if ddata:
        lines.append(i18n.t(
            f"제외된 대용량 데이터 JSON ({SPOT_LARGE_JSON_LINES}줄 초과):",
            f"Deferred large data JSON (>{SPOT_LARGE_JSON_LINES} lines):",
        ))
        for x in ddata[:20]:
            lines.append(f"  - {x['path']} (+{x['added']}/-{x['deleted']})")
        if len(ddata) > 20:
            lines.append(f"  - ... (+{len(ddata) - 20})")
    if excluded:
        lines.append(i18n.t("제외된 하네스·문서·스타일·이미지·자료·잠금:", "Excluded harness, docs, styles, images, data, lockfiles:"))
        for p in excluded[:20]:
            lines.append(f"  - {p}")
        if len(excluded) > 20:
            lines.append(f"  - ... (+{len(excluded) - 20})")
    lines.append(i18n.t(
        f"검토 묶음 계획 (실행 {len(run_chunks)} / 전체 {len(chunks)}):",
        f"Chunk plan (running {len(run_chunks)} / total {len(chunks)}):",
    ))
    for ch in run_chunks:
        flist = ", ".join(ch["files"])
        rtag = f" · risk:{ch['risk']}" if int(ch.get("risk", 0)) > 0 else ""
        lines.append(
            i18n.t(
                f"  - 묶음 {ch['index']}/{len(chunks)}: {ch['lines']}줄 (+{ch['added']}/-{ch['deleted']}){rtag} · {flist}",
                f"  - Chunk {ch['index']}/{len(chunks)}: {ch['lines']} lines (+{ch['added']}/-{ch['deleted']}){rtag} · {flist}",
            )
        )
    if skipped_chunks:
        skip_files = [f for ch in skipped_chunks for f in ch["files"]]
        sk_add = sum(ch["added"] for ch in skipped_chunks)
        sk_del = sum(ch["deleted"] for ch in skipped_chunks)
        lines.append(i18n.t(
            f"아직 안 봄 (한도 초과 {len(skipped_chunks)}묶음 · 파일 {len(skip_files)}개 · +{sk_add}/-{sk_del}줄):",
            f"Not yet reviewed ({len(skipped_chunks)} deferred chunk(s) · {len(skip_files)} file(s) · +{sk_add}/-{sk_del} lines):",
        ))
        for p in skip_files[:20]:
            lines.append(f"  - {p}")
        if len(skip_files) > 20:
            lines.append(f"  - ... (+{len(skip_files) - 20})")
        lines.append(i18n.t(
            f"  나머지도 보려면: --max-chunks {len(chunks)} 또는 --all-chunks",
            f"  To review the rest: --max-chunks {len(chunks)} or --all-chunks",
        ))
    return "\n".join(lines)


def _safe_weakened_at(root: Path, base: str, head: str) -> list[str]:
    try:
        return weakened_at(root, base, head)
    except Exception:
        return []


def _spot_commit_subjects(root: Path, base: str, head: str) -> list[str]:
    out = git_at(root, "log", "--no-merges", f"-n{SPOT_MAX_COMMIT_LOG}", "--format=- %h %s", f"{base}..{head}", check=False)
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


def cmd_spot(args: argparse.Namespace) -> int:
    if args.max_chunk_lines < 1:
        raise Stop(i18n.t("--max-chunk-lines 는 1 이상이어야 한다", "--max-chunk-lines must be >= 1"))
    if args.max_chunks < 1:
        raise Stop(i18n.t("--max-chunks 는 1 이상이어야 한다", "--max-chunks must be >= 1"))
    target_root = Path(args.cwd).resolve() if getattr(args, "cwd", "") else ROOT
    if not target_root.is_dir():
        raise Stop(i18n.t(f"대상 저장소 폴더가 없다: {target_root}", f"Target repository directory not found: {target_root}"))
    has_harness = _has_harness(target_root)
    include_harness = bool(getattr(args, "include_harness", False))
    base, head = _parse_spot_range(args, root=target_root)
    deferred_data: list[dict] = []
    selected, excluded = diff_numstat(
        base, head, root=target_root, include_harness=include_harness,
        has_harness=has_harness, deferred_data=deferred_data,
    )
    product, ref_tests = prepare_spot_files(selected, root=target_root, base=base, head=head)
    weak_notes = _safe_weakened_at(target_root, base, head)
    if not product and weak_notes and ref_tests:
        weak_tests = [t for t in ref_tests if any(f"`{t}`" in w for w in weak_notes)]
        if weak_tests:
            sel_by_path = {_norm_rel_path(x["path"]): x for x in selected}
            lines_by_file = changed_lines_at(target_root, base, head)
            for t in weak_tests:
                entry = dict(sel_by_path[t])
                entry["risk"] = max(1, score_spot_risk(entry, lines_by_file))
                product.append(entry)
            product.sort(key=lambda x: (-int(x.get("risk", 0)), x["path"]))
            weak_set = set(weak_tests)
            ref_tests = [t for t in ref_tests if t not in weak_set]
    chunks = chunk_spot_files(product, args.max_chunk_lines)
    run_chunks = chunks if getattr(args, "all_chunks", False) else chunks[: args.max_chunks]
    skipped_chunks = [] if getattr(args, "all_chunks", False) else chunks[args.max_chunks :]
    plan_txt = _format_spot_plan(
        base, head, product, ref_tests, excluded, chunks, run_chunks, skipped_chunks,
        args.max_chunk_lines, deferred_data=deferred_data,
    )
    if args.dry_run:
        print(plan_txt)
        return 0
    if not product:
        print(i18n.t(
            f"범위 {base[:9]}..{head[:9]} 에 검토할 제품 파일이 없다 (참고 시험 {len(ref_tests)}개 · 제외 {len(excluded)}개)",
            f"No product files to review in {base[:9]}..{head[:9]} (reference tests: {len(ref_tests)}, excluded: {len(excluded)})",
        ))
        return 0
    require_clean_at(target_root)
    cur_head = git_at(target_root, "rev-parse", "HEAD")
    if head != cur_head:
        raise Stop(i18n.t(
            f"--probe 는 현재 작업 커밋({cur_head[:9]})을 복제해 돌린다. --head {head[:9]} 를 먼저 체크아웃하거나 --dry-run 을 쓴다",
            f"--probe clones the current HEAD ({cur_head[:9]}). Check out {head[:9]} first or pass --dry-run",
        ))
    print(plan_txt)
    existing_evs = _read_spot_events(target_root, has_harness=has_harness)
    n = 1 + sum(1 for e in existing_evs if e.get("kind") == "review_run" and e.get("scope") == "spot")
    events_path, report_dir = _spot_ledger_paths(target_root, has_harness=has_harness)
    work = (
        Path.home() / ".agent-harness" / "review" / target_root.name
        if (target_root.resolve() == ROOT.resolve() or has_harness)
        else events_path.parent
    )
    work.mkdir(parents=True, exist_ok=True)
    tmpl = (ROOT / "templates/run-review.md").read_text(encoding="utf-8")
    commit_lines = _spot_commit_subjects(target_root, base, head)
    py_hint = _detect_target_python(target_root)
    any_findings = False
    spot_defects: list[tuple[str, str]] = []
    spot_notes: list[tuple[str, str]] = []
    spot_reports: list[str] = []
    spot_seconds = 0.0
    total = len(chunks)
    is_partial = bool(skipped_chunks)
    deferred_files = [f for ch in skipped_chunks for f in ch["files"]]
    for ch in run_chunks:
        idx = ch["index"]
        suffix = f"-c{idx}of{total}" if total > 1 else ""
        wo_label = f"SPOT-{base[:7]}-{head[:7]}{suffix}"
        uid = uuid.uuid4().hex[:6]
        out = work / f"spot-{head[:9]}-{uid}-r{n}{suffix}-impl.md"
        ask = work / f"{out.stem}.ask.md"
        user_req = args.note or i18n.t("슬라이스 없는 커밋 범위 즉석 검토", "Ad-hoc slice-free commit-range review")
        spec_parts = [f"{i18n.t('사용자 요청/기준', 'User request/focus')}: {user_req}"]
        if commit_lines:
            spec_parts.append(i18n.t("커밋 내역:\n", "Commit messages:\n") + "\n".join(commit_lines))
        notes = [
            user_req,
            i18n.t(
                "즉석 범위 검토(spot)이므로 선행 정적·전체 시험 통과를 가정하지 않는다",
                "Ad-hoc spot review: do not assume prior static checks or full tests passed",
            ),
        ]
        if py_hint:
            notes.append(i18n.t(
                f"대상 저장소 가상환경 Python: `{py_hint}`",
                f"Target repo virtualenv Python: `{py_hint}`",
            ))
        if ref_tests:
            shown_tests = ", ".join(f"`{t}`" for t in ref_tests[:SPOT_MAX_REF_TESTS])
            notes.append(i18n.t(f"참고 시험 파일: {shown_tests}", f"Reference test files: {shown_tests}"))
        if total > 1:
            notes.append(i18n.t(
                f"분할 검토 묶음 {idx}/{total} (이 묶음의 파일만 집중 검토한다)",
                f"Chunk {idx}/{total} (focus on files listed in this chunk)",
            ))
        if is_partial:
            notes.append(i18n.t(
                f"상위 한도({len(run_chunks)}/{total}묶음) 부분 검토 — 미포함 파일 {len(deferred_files)}개",
                f"Partial review ({len(run_chunks)}/{total} chunks) — {len(deferred_files)} deferred file(s)",
            ))
        reason_suffix = i18n.t(" — 까닭이 맞는지 본다", " — verify the reason")
        notes.extend(w + reason_suffix for w in weak_notes)
        ask.write_text(
            tmpl.format(
                wo=wo_label,
                spec="\n".join(spec_parts),
                base=base[:9],
                head=head[:9],
                files="\n".join(f"- `{f}`" for f in ch["files"]),
                extra="\n- ".join(notes),
            ),
            encoding="utf-8",
            newline="\n",
        )
        cmd = [
            sys.executable, "-B", str(ROOT / "adapters/tools/review_run.py"),
            "--agent", args.agent, "--scope", "impl",
            "--prompt-file", str(ask), "--out", str(out),
            "--cwd", str(target_root), "--cap-seconds", str(args.cap_seconds),
        ]
        if args.model:
            cmd += ["--model", args.model]
        cmd.append("--probe")
        rc = subprocess.run(cmd, cwd=ROOT, stdin=subprocess.DEVNULL).returncode
        status_file = Path(str(out) + ".status.json")
        if rc != 0 or not status_file.is_file():
            raise Stop(i18n.t(
                f"즉석 검토를 끝내지 못했다 (묶음 {idx}/{total}, 종료 {rc}). 결과: {out}",
                f"Spot review did not complete (chunk {idx}/{total}, exit {rc}). Output: {out}",
            ))
        status = json.loads(status_file.read_text(encoding="utf-8"))
        if status.get("head_sha") not in (None, head):
            raise Stop(i18n.t(
                f"검토 실행 중 HEAD 커밋이 바뀌었다 ({head[:9]} -> {str(status.get('head_sha'))[:9]}). 결과를 기록하지 않고 멈춘다",
                f"HEAD commit changed during review ({head[:9]} -> {str(status.get('head_sha'))[:9]}). Stopping without recording",
            ))
        if status.get("head_dirty") is True:
            raise Stop(i18n.t(
                "검토 실행 중 작업 트리가 더러워졌다 (head_dirty=true). 결과를 기록하지 않고 멈춘다",
                "Working tree became dirty during review (head_dirty=true). Stopping without recording",
            ))
        text = out.read_text(encoding="utf-8")
        kept = report_dir / f"spot-{head[:9]}-{uid}-r{n}{suffix}.md"
        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(out, kept)
        if status["verdict"] == "PASS":
            todo_detail: list[tuple[str, str, bool]] = []
        else:
            todo_detail = findings_detail(text) or [
                ("merge", i18n.t("검토가 반려했지만 지적 표를 읽지 못했다. 보고서를 본다", "Review rejected without a readable findings table; inspect the report"), True)
            ]
        defects = [item for item in todo_detail if item[2]]
        note_items = [item for item in todo_detail if not item[2]]
        found = len(defects)
        _append_spot_event(
            target_root,
            has_harness,
            "review_run",
            wo=wo_label,
            reviewer=args.agent,
            reviewer_role="adversary",
            scope="spot",
            round=n,
            chunk=idx,
            chunks=total,
            partial=is_partial or None,
            unreviewed_files=deferred_files if is_partial else None,
            base=base,
            head=head,
            verdict=status["verdict"],
            contract_defects=found,
            new_defects=found,
            reviewer_session=status.get("session_id"),
            review_seconds=status.get("seconds"),
            review_finished_at=status.get("finished_at"),
            files=ch["files"],
            tests_run="probe",
        )
        try:
            rel_kept = kept.relative_to(target_root).as_posix()
        except ValueError:
            rel_kept = str(kept)
        sid = status.get("session_id") or "-"
        secs = status.get("seconds")
        try:
            spot_seconds += float(secs or 0.0)
        except (TypeError, ValueError):
            pass
        spot_reports.append(text)
        spot_defects.extend((when, body) for when, body, _ in defects)
        spot_notes.extend((when, body) for when, body, _ in note_items)
        print(i18n.t(
            f"즉석 검토 [{idx}/{len(run_chunks)}] {status['verdict']} · 지적 {found}건 · session={sid} · {secs}s · {rel_kept}",
            f"Spot review [{idx}/{len(run_chunks)}] {status['verdict']} · {found} finding(s) · session={sid} · {secs}s · {rel_kept}",
        ))
        if found:
            any_findings = True
            for when, body, _ in defects:
                lbl = i18n.t(WHEN.get(when, "?"), WHEN_EN.get(when, "?"))
                print(f"  - [{lbl}] {body}")
        for when, body, _ in note_items:
            lbl = i18n.t(WHEN.get(when, "?"), WHEN_EN.get(when, "?"))
            nt = i18n.t("기록", "note")
            print(f"  - [{lbl}] [{nt}] {body}")
    sk_add = sum(ch["added"] for ch in skipped_chunks)
    sk_del = sum(ch["deleted"] for ch in skipped_chunks)
    if skipped_chunks:
        print(i18n.t(
            f"아직 안 봄: {len(skipped_chunks)}묶음 · 파일 {len(deferred_files)}개 (+{sk_add}/-{sk_del}줄) — 더 보려면 --max-chunks {total} 또는 --all-chunks",
            f"Not yet reviewed: {len(skipped_chunks)} chunk(s) · {len(deferred_files)} file(s) (+{sk_add}/-{sk_del} lines) — pass --max-chunks {total} or --all-chunks to continue",
        ))
    spot_card_path = (
        target_root / "reports" / "card.html"
        if (target_root.resolve() == ROOT.resolve() or has_harness)
        else events_path.parent / "card.html"
    )
    spot_card = card.build_spot_card(
        project_name=target_root.name,
        base_short=base[:9],
        head_short=head[:9],
        product_count=len(product),
        excluded_count=len(excluded),
        deferred_json_count=len(deferred_data),
        run_chunks=len(run_chunks),
        total_chunks=total,
        skipped_files=deferred_files,
        skipped_lines=sk_add + sk_del,
        priority_files=[x["path"] for x in product[:3]],
        defects=spot_defects,
        notes=spot_notes,
        total_seconds=spot_seconds,
        report_texts=spot_reports,
    )
    card.write_card_html(spot_card_path, spot_card)
    try:
        card_display = spot_card_path.relative_to(target_root).as_posix()
    except ValueError:
        card_display = str(spot_card_path)
    print(card.render_terminal_card(spot_card, card_display))
    return 10 if any_findings else 0


def cmd_review(args: argparse.Namespace) -> int:
    wo, st = started(args)
    require_clean()
    if "review" in st and not args.again:
        raise Stop(i18n.t(
            "검토는 일감마다 한 번이다. 고친 것은 재현 시험으로 확인하고, 남은 것은 flow.py later 로 남긴다. "
            "사용자가 한 번 더 보자고 했을 때만 --again \"<까닭>\"",
            "Review runs once per slice. Verify fixes with regression tests and track remaining issues with flow.py later. "
            "Use --again \"<reason>\" only when the user asks for another review.",
        ))
    base, head = st["start"]["sha"], git("rev-parse", "HEAD")
    files = product_changed(base, head)
    if not files:
        raise Stop(i18n.t("시작한 뒤 바뀐 제품 코드나 시험이 없다", "No source or test files changed since start"))
    quick_results = run_checks(wo, st, QUICK, args.slice)
    quick = [g for g, ok in quick_results.items() if ok is not True]
    if quick:
        qlist = ", ".join(quick)
        raise Stop(i18n.t(
            f"빠른 검사 {qlist} 를 먼저 고친다 (위 출력과 reports/gate_report.json)",
            f"Fix quick gate(s) first: {qlist} (see output above and reports/gate_report.json)",
        ))
    n = 1 + sum(1 for e in read_events() if e.get("kind") == "review_run" and e.get("wo") == wo and e.get("scope") == "impl")
    work = Path.home() / ".agent-harness" / "review" / ROOT.name
    work.mkdir(parents=True, exist_ok=True)
    out = work / f"{wo}-{uuid.uuid4().hex[:6]}-impl-r{n}.md"  # 실패해 다시 부르거나 두 세션이 함께 불러도 섞이지 않게
    spec = load_toml("config/slices.toml")["slice"][args.slice].get("spec")
    ask = work / f"{out.stem}.ask.md"
    ask.write_text((ROOT / "templates/run-review.md").read_text(encoding="utf-8").format(
        wo=wo, spec=f"`{spec}`" if spec else "`specs/` 에서 이 일감의 명세", base=base[:9], head=head[:9],
        files="\n".join(f"- `{f}`" for f in files),
        extra="\n- ".join([args.note or "없음", *(w + " — 까닭이 맞는지 본다" for w in weakened(base, head))])), encoding="utf-8", newline="\n")
    cmd = [sys.executable, "-B", "adapters/tools/review_run.py", "--agent", args.agent, "--scope", "impl", "--prompt-file", str(ask),
           "--out", str(out), "--cwd", str(ROOT), "--cap-seconds", str(args.cap_seconds)]
    if args.model:
        cmd += ["--model", args.model]
    cmd.append("--probe")
    rc = subprocess.run(cmd, cwd=ROOT, stdin=subprocess.DEVNULL).returncode
    status_file = Path(str(out) + ".status.json")
    if rc != 0 or not status_file.is_file():
        raise Stop(i18n.t(
            f"검토를 끝내지 못했다 (종료 {rc}). 횟수에 세지 않는다. 결과: {out}",
            f"Review did not complete (exit {rc}). Not counted. Output: {out}",
        ))
    status, text = json.loads(status_file.read_text(encoding="utf-8")), out.read_text(encoding="utf-8")
    kept = ROOT / "reports" / "review" / f"{wo}-impl-r{n}.md"
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(out, kept)
    todo = [] if status["verdict"] == "PASS" else findings(text) or [("merge", "검토가 반려했지만 지적 표를 읽지 못했다. 보고서를 본다")]
    found = len(todo)
    log_event("review_run", wo=wo, reviewer=args.agent, reviewer_role="adversary", scope="impl", round=n, contract_defects=found,
              new_defects=found, reviewer_session=status.get("session_id"), review_seconds=status.get("seconds"),
              review_finished_at=status.get("finished_at"), head=head, tests_run="yes")
    log_event("flow", step="review", wo=wo, sha=head, verdict=status["verdict"], findings=found, agent=args.agent, again=args.again or None)
    rel_kept = kept.relative_to(ROOT).as_posix()
    print(i18n.t(
        f"검토 {status['verdict']} · 지적 {found}건 · {rel_kept}",
        f"Review {status['verdict']} · {found} finding(s) · {rel_kept}",
    ))
    if found:
        for when, body in todo:  # 지적마다 목록에 올려 하나도 조용히 사라지지 않게 한다
            print("- " + later_line(add_later(wo, body, when, f"reports/review/{kept.name}")))
        print(i18n.t(
            "지적마다 재현해 보고, 맞으면 고치며 재현 시험을 더한다. 닫는 방법은 세 가지다:\n"
            "  1) 자동 시험: python harness/flow.py later done <번호> --how \"<경로::시험이름>\"\n"
            "  2) 직접 확인(시험 없음): python harness/flow.py later done <번호> --checked \"<확인 절차와 결과>\"\n"
            "  3) 오탐·틀린 지적: python harness/flow.py later done <번호> --false-positive --how \"<까닭>\"\n"
            f"닫지 않은 것은 남은 문제로 이어진다. 그다음: python harness/flow.py verify --slice {args.slice}",
            "Reproduce each finding, fix valid ones with a regression test, and close items using one of 3 modes:\n"
            "  1) Automated test: python harness/flow.py later done <ID> --how \"<path::test_name>\"\n"
            "  2) Direct check (no test): python harness/flow.py later done <ID> --checked \"<procedure & result>\"\n"
            "  3) False positive: python harness/flow.py later done <ID> --false-positive --how \"<reason>\"\n"
            f"Unclosed items remain tracked. Next: python harness/flow.py verify --slice {args.slice}",
        ))
        return 10
    print(f"{i18n.t('다음', 'Next')}: python harness/flow.py verify --slice {args.slice}")
    return 0


def run_checks(wo: str, st: dict[str, dict], wanted: tuple[str, ...], slice_id: str | None = None) -> dict[str, object]:
    """프로젝트에 있는 검사만 골라 지금 커밋에서 돌리고 결과를 돌려준다."""
    ids = {str(g.get("id")) for g in load_toml("config/gates.toml").get("gate", [])}
    chosen = [g for g in wanted if g in ids]
    if not chosen:
        return {}
    head = git("rev-parse", "HEAD")
    before = len(read_events())
    cmd = [sys.executable, "-B", "harness/run_gates.py", "--role", "implementer", "--base", st["start"]["sha"], "--wo", wo,
           "--only", ",".join(chosen), "--keep-going"]
    if slice_id:
        cmd += ["--slice", slice_id]
    rc = subprocess.run(cmd, cwd=ROOT, stdin=subprocess.DEVNULL).returncode
    runs = [e for e in read_events()[before:] if e.get("kind") == "gate_run" and e.get("wo") == wo and head.startswith(str(e.get("head") or "?"))]
    if rc not in (0, 1) or not runs:
        raise Stop(i18n.t(f"검사를 끝내지 못했다 (종료 {rc})", f"Gate checks did not finish (exit {rc})"))
    return runs[-1].get("gates") or {}


def untouched(st: dict[str, dict], gate_ids: list[str], head: str) -> list[str]:
    """이번 변경과 상관없어 돌리지 않을 검사. gates.toml 의 그 검사에 when = [경로 glob] 이 있을 때만 고른다."""
    rows = {str(g.get("id")): g.get("when") for g in load_toml("config/gates.toml").get("gate", [])}
    out = []
    for gid in gate_ids:
        when = rows.get(gid)
        if isinstance(when, list) and when and not git("diff", "--name-only", st["start"]["sha"], head, "--", *(f":(glob){w}" for w in when)):
            out.append(gid)
    return out


def cmd_verify(args: argparse.Namespace) -> int:
    wo, st = started(args)
    require_clean()
    ids = {str(g.get("id")) for g in load_toml("config/gates.toml").get("gate", [])}
    need, show = [g for g in REQUIRED if g in ids], [g for g in SHOWN if g in ids]
    if "G2" not in need:
        raise Stop(i18n.t("config/gates.toml 에 단위 시험(G2)이 없다", "Unit test gate (G2) is missing in config/gates.toml"))
    head = git("rev-parse", "HEAD")
    old = st.get("verify") or {}
    if (
        old.get("passed") is True
        and contains(old["sha"], head)
        and not product_changed(old["sha"], head)
        and not _later_report_blockers(read_events(), wo, old)
    ):
        print(i18n.t(
            f"{old['sha'][:9]} 에서 이미 통과했고 그 뒤 코드와 시험이 그대로다. 다시 돌리지 않는다. 다음: python harness/flow.py close --slice {args.slice}",
            f"Already passed at {old['sha'][:9]} with unchanged code/tests; skipping re-run. Next: python harness/flow.py close --slice {args.slice}",
        ))
        return 0
    skip = untouched(st, [g for g in need if g not in MANDATORY], head)
    if skip:
        slist = ", ".join(skip)
        print(i18n.t(
            f"이번 변경과 상관없어 돌리지 않는다: {slist} (config/gates.toml 의 when)",
            f"Skipping unrelated gate(s): {slist} (per when in config/gates.toml)",
        ))
        need = [g for g in need if g not in skip]
    gates = run_checks(wo, st, (*need, *show), args.slice)
    bad = [
        g for g in need
        if (gates.get(g) is not True if g in MANDATORY else not (g in gates and (gates.get(g) is True or gates.get(g) is None)))
    ]
    skipped_need = [g for g in need if g not in MANDATORY and g in gates and gates.get(g) is None]
    log_event("flow", step="verify", wo=wo, sha=head, passed=not bad, gates=gates, skipped=sorted({*skip, *skipped_need}) or None)
    if skipped_need:
        slist = ", ".join(skipped_need)
        print(i18n.t(
            f"건너뛴 검사(조건 미충족 등): {slist}",
            f"Skipped gate(s) (condition unmet / optional): {slist}",
        ))
    for g in show:
        if g in gates and gates.get(g) is not True and gates.get(g) is not None:
            print(i18n.t(
                f"참고: {g}(커버리지)가 기준에 못 미친다. 막지 않는다",
                f"Advisory: {g} (coverage) is below target; not blocking",
            ))
    soft = show_weakened(st["start"]["sha"], head)
    if soft:
        log_event("weakened", wo=wo, sha=head, items=soft)
    if bad:
        blist = ", ".join(bad)
        print(i18n.t(f"아직: {blist} 가 통과하지 못했다", f"Not yet: {blist} did not pass"))
        return 1
    print(i18n.t(
        f"통과. 다음: python harness/flow.py close --slice {args.slice}",
        f"Passed. Next: python harness/flow.py close --slice {args.slice}",
    ))
    return 0


def blockers(wo: str, st: dict[str, dict], events: list[dict], slice_id: str) -> list[str]:
    out = []
    head = git("rev-parse", "HEAD")
    if dirty():
        out.append(i18n.t("커밋하지 않은 변경이 있다", "Uncommitted changes exist"))
    review, verify = st.get("review"), st.get("verify")
    if review is None:
        big = why_not_small(slice_id, st["start"]["sha"], head)
        if big:
            out.append(i18n.t(
                f"돌려 보는 검토를 아직 받지 않았다 (작은 일로 건너뛸 수 없다: {big})",
                f"Isolated review has not been run yet (cannot skip as small: {big})",
            ))
    elif not contains(review["sha"], head):
        out.append(i18n.t(
            f"검토받은 커밋 {review['sha'][:9]} 이 지금 가지에 없다. 작업 폴더를 확인한다",
            f"Reviewed commit {review['sha'][:9]} is not in the current branch. Check your workspace",
        ))
    if verify is None or verify.get("passed") is not True:
        out.append(i18n.t("전체 시험을 아직 통과하지 않았다", "Full verify has not passed yet"))
    elif not contains(verify["sha"], head):
        out.append(i18n.t(
            f"전체 시험을 통과한 커밋 {verify['sha'][:9]} 이 지금 가지에 없다",
            f"Verified commit {verify['sha'][:9]} is not in the current branch",
        ))
    elif product_changed(verify["sha"], head):
        out.append(i18n.t("전체 시험을 통과한 뒤 코드나 시험이 바뀌었다", "Code or tests changed after full verify passed"))
    out += [
        i18n.t(
            f"합치기 전에 고칠 문제가 남았다: {later_line(e)}",
            f"Open item must be resolved before merge: {later_line(e)}",
        )
        for e in open_later(events) if e.get("wo") == wo and e.get("when") == "merge"
    ]
    out += _later_report_blockers(events, wo, verify)
    return out


def stage(slice_id: str, wo: str, st: dict[str, dict], events: list[dict]) -> tuple[str, str, list[str], list[str]]:
    """(단계, 다음 할 일, 명령, 막는 것)."""
    run = "python harness/flow.py {} --slice " + slice_id
    if not st:
        return "new", i18n.t("명세와 일감 등록을 커밋하고 바로 시작한다", "Commit spec and slice registration, then start"), [run.format("start")], []
    if "close" in st:
        return "closed", i18n.t("끝났다", "Closed"), [], []
    if "review" not in st and why_not_small(slice_id, st["start"]["sha"], git("rev-parse", "HEAD")):
        return "build", i18n.t("구현과 핵심 시험을 커밋하고 검토를 한 번 받는다", "Commit implementation and key tests, then run review once"), [run.format("review")], []
    why = blockers(wo, st, events, slice_id)
    if why:
        msg = (
            i18n.t("검토가 짚은 것을 고치거나 남기고 전체 시험을 돌린다", "Address or track review findings, then run full verify")
            if "review" in st
            else i18n.t("작은 일이라 검토 없이 전체 시험만 돌린다", "Small change: run full verify without review")
        )
        return "fix", msg, [run.format("verify")], why
    return "ready", i18n.t("종료한다", "Ready to close"), [run.format("close")], []


def cmd_close(args: argparse.Namespace) -> int:
    wo, st = started(args)
    if "close" in st:
        raise Stop(i18n.t(f"{wo} 는 이미 끝났다", f"{wo} is already closed"))
    events = read_events()
    why = blockers(wo, st, events, args.slice)
    if why:
        print(i18n.t("아직 끝낼 수 없다:", "Cannot close yet:") + "\n" + "\n".join("- " + w for w in why))
        return 1
    tag = tag_name("closed", wo)
    head = put_tag(tag, f"{wo} 종료")
    log_event("flow", step="close", wo=wo, sha=head, tag=tag, small="review" not in st or None)
    weakened_items = show_weakened(st["start"]["sha"], head)
    print(i18n.t(
        f"종료: {tag} ({head[:9]}). 합치기는 프로젝트의 승인 규칙대로 한다",
        f"Closed: {tag} ({head[:9]}). Merge according to your project approval rules",
    ))
    closed_for_wo = closed_later_for_wo(events, wo)
    invalid_closed = [(e, d) for e, d in closed_for_wo if d.get("invalid") is True]
    if invalid_closed:
        print(i18n.t(
            "오탐·틀린 지적으로 닫은 항목 (합치기 전 사람이 확인한다):",
            "Items closed as false positive / invalid (human review before merge):",
        ) + "\n" + "\n".join(f"- {later_line(e)} — {d.get('how', '')}" for e, d in invalid_closed))
    checked_closed = [(e, d) for e, d in closed_for_wo if d.get("invalid") is not True and d.get("mode") == "checked"]
    if checked_closed:
        print(i18n.t(
            "시험 없이 직접 확인으로 닫은 항목 (합치기 전 사람이 확인한다):",
            "Items closed via direct non-test check (human review before merge):",
        ) + "\n" + "\n".join(f"- {later_line(e)} — {d.get('how', '')}" for e, d in checked_closed))
    left = [e for e in open_later(events) if e.get("wo") == wo]
    if left:
        print(i18n.t("남긴 문제:", "Remaining open items:") + "\n" + "\n".join("- " + later_line(e) for e in left))
    slice_row = load_toml("config/slices.toml").get("slice", {}).get(args.slice) or {}
    slice_title = str(slice_row.get("title") or "") if isinstance(slice_row, dict) else ""
    commit_subj = git("log", "-1", "--format=%s", head, check=False)
    rev_runs = [e for e in events if isinstance(e, dict) and e.get("kind") == "review_run" and e.get("wo") == wo and e.get("scope") == "impl"]
    report_dir = ROOT / "reports" / "review"
    report_texts: list[str] = []
    if report_dir.is_dir():
        for rp in sorted(report_dir.glob(f"{wo}-impl-r*.md")):
            try:
                report_texts.append(rp.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    close_card_path = ROOT / "reports" / "card.html"
    close_card = card.build_close_card(
        project_name=ROOT.name,
        slice_id=args.slice,
        slice_title=slice_title,
        commit_subject=commit_subj,
        small="review" not in st,
        review_event=st.get("review"),
        review_run_event=rev_runs[-1] if rev_runs else None,
        verify_event=st.get("verify"),
        closed_later=closed_for_wo,
        invalid_closed=invalid_closed,
        checked_closed=checked_closed,
        open_later_items=left,
        weakened_items=weakened_items,
        report_texts=report_texts,
    )
    card.write_card_html(close_card_path, close_card)
    print(card.render_terminal_card(close_card, "reports/card.html"))
    return 0


def step_view(slice_id: str, wo: str, events: list[dict], as_json: bool, check: str | None) -> int:
    """step.py 가 이 흐름의 일감을 넘겨주는 자리. /handoff · 현황판이 읽는 모양을 지킨다."""
    st = steps(events, wo)
    name, nxt, cmds, why = stage(slice_id, wo, st, events)
    if as_json:
        print(json.dumps({"slice": slice_id, "stage": name, "next": nxt, "commands": cmds, "stage_tools": [], "blockers": why,
                          "evidence": {"wo": wo, "flow": True, "base_tag": tag_name("base", wo), "closed_tag": tag_name("closed", wo)}},
                         ensure_ascii=False, indent=2))
    else:
        print(f"{i18n.t('단계', 'Stage')}: {name}\n{i18n.t('다음', 'Next')}: {nxt}" + "".join(f"\n  $ {c}" for c in cmds) + "".join(f"\n- {w}" for w in why))
    return 1 if check == "close" and name not in ("ready", "closed") else 0


def main(argv: list[str] | None = None) -> int:
    textio.configure_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    i18n.set_lang(i18n.parse_lang_early(raw_argv))
    ap = argparse.ArgumentParser(description=i18n.t("먼저 만들고 한 번 돌려 보는 흐름", "Build-first workflow"))
    i18n.add_lang_arg(ap)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn, text in (
        ("start", cmd_start, i18n.t("바로 시작한다", "Start a slice")),
        ("review", cmd_review, i18n.t("돌려 보는 검토 1회", "Run an isolated review")),
        ("verify", cmd_verify, i18n.t("전체 시험", "Run full verification")),
        ("close", cmd_close, i18n.t("종료", "Close a slice")),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("--slice", required=True)
        p.add_argument("--lang", choices=["ko", "en"], default=argparse.SUPPRESS, help=i18n.t("출력 언어 (ko|en)", "Output language (ko|en)"))
        p.set_defaults(fn=fn)
        if name == "review":
            p.add_argument("--agent", default="codex", choices=["codex", "claude", "agy"])
            p.add_argument("--model", default="")
            p.add_argument("--note", default="", help=i18n.t("검토자가 알아야 할 것 한두 줄 (시험 실행 파일 경로 등)", "1-2 lines of reviewer context (e.g. test file path)"))
            p.add_argument("--again", default="", help=i18n.t("사용자가 한 번 더 보자고 한 까닭", "Reason for requesting another review round"))
            p.add_argument("--cap-seconds", type=int, default=1200)
    p = sub.add_parser("spot", help=i18n.t("슬라이스 없이 커밋 범위 즉석 검토", "Ad-hoc commit-range review without a slice"))
    p.add_argument("--range", default="", help=i18n.t("커밋 범위 (<base>..<head>)", "Commit range (<base>..<head>)"))
    p.add_argument("--since", default="", help=i18n.t("기준 커밋/참조 (<ref>..HEAD)", "Base ref (<ref>..HEAD)"))
    p.add_argument("--base", default="", help=i18n.t("시작 커밋", "Base commit"))
    p.add_argument("--head", default="", help=i18n.t("끝 커밋 (기본 HEAD)", "Head commit (default HEAD)"))
    p.add_argument("--agent", default="codex", choices=["codex", "claude", "agy"])
    p.add_argument("--model", default="")
    p.add_argument("--note", default="", help=i18n.t("검토자가 알아야 할 것 한두 줄", "1-2 lines of reviewer context"))
    p.add_argument("--cwd", default="", help=i18n.t("대상 저장소 경로 (생략 시 현재 저장소)", "Target repository path (default: current repo)"))
    p.add_argument("--include-harness", action="store_true", help=i18n.t("harness/·adapters/·templates/·config/ 도 검토 대상에 포함", "Include harness/, adapters/, templates/, config/ in review targets"))
    p.add_argument("--max-chunk-lines", type=int, default=DEFAULT_SPOT_CHUNK_LINES, help=i18n.t("묶음당 최대 변경 줄 수", "Maximum changed lines per chunk"))
    p.add_argument("--max-chunks", type=int, default=DEFAULT_SPOT_MAX_CHUNKS, help=i18n.t("한 번에 검토할 최대 묶음 수 (기본 3)", "Maximum chunks to review in one run (default 3)"))
    p.add_argument("--all-chunks", action="store_true", help=i18n.t("묶음 수 한도를 풀고 전체 검토", "Review all chunks without the default chunk cap"))
    p.add_argument("--dry-run", action="store_true", help=i18n.t("외부 CLI 를 부르지 않고 파일 · 묶음 계획만 출력", "Print selected files and chunk plan without invoking CLI"))
    p.add_argument("--cap-seconds", type=int, default=1200)
    p.add_argument("--lang", choices=["ko", "en"], default=argparse.SUPPRESS, help=i18n.t("출력 언어 (ko|en)", "Output language (ko|en)"))
    p.set_defaults(fn=cmd_spot)
    p = sub.add_parser(
        "later",
        help=i18n.t("나중에 고칠 것", "Track deferred issues"),
        description=i18n.t(
            "later done 닫기 방법 3가지: (1) 자동 시험 --how <경로::시험이름>, (2) 직접 확인 --checked <절차·결과> 또는 '직접 확인: ...', (3) 오탐 --false-positive --how <까닭> 또는 '틀린 지적: ...'",
            "3 modes for later done: (1) automated test --how <path::test_name>, (2) direct check --checked <procedure & result> or 'checked: ...', (3) false positive --false-positive --how <reason> or 'false positive: ...'",
        ),
    )
    p.add_argument("what", choices=["add", "list", "done"])
    p.add_argument("id", nargs="?", default="")
    p.add_argument("--wo", default="")
    p.add_argument("--text", default="", help=i18n.t("사용자에게 어떤 일이 생기는지 한 문장", "One-sentence user-facing impact"))
    p.add_argument("--repro", default="", help=i18n.t("재현 순서", "Reproduction steps"))
    p.add_argument("--when", choices=list(WHEN), default=None, help=i18n.t("merge 합치기 전 · use 실제로 쓰기 전 · someday 여유 있을 때", "merge: before merge · use: before real use · someday: later"))
    p.add_argument("--how", default="", help=i18n.t(
        "닫는 근거: 시험 이름(<경로::시험이름>), '직접 확인: <절차·결과>', 또는 '틀린 지적: <까닭>'",
        "Evidence/reason for closing: <path::test_name>, 'checked: <procedure & result>', or 'false positive: <reason>'",
    ))
    p.add_argument("--checked", default="", help=i18n.t(
        "시험 없이 직접 확인한 절차와 결과 (최소 5자). 합치기 전 사람이 다시 본다",
        "Direct non-test check procedure and result (min 5 non-space chars). Reviewed before merge",
    ))
    p.add_argument("--false-positive", action="store_true", help=i18n.t("틀린 지적·오탐으로 닫는다 (사유는 --how)", "Close as false positive / invalid (reason in --how)"))
    p.add_argument("--lang", choices=["ko", "en"], default=argparse.SUPPRESS, help=i18n.t("출력 언어 (ko|en)", "Output language (ko|en)"))
    p.set_defaults(fn=cmd_later)
    args = ap.parse_args(raw_argv)
    i18n.set_lang(getattr(args, "lang", None))
    try:
        return args.fn(args)
    except Stop as e:
        print(f"{i18n.t('멈춤', 'Stopped')}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
