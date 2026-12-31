"""위임 검토 실행 감싸개 — codex · claude · agy 공용 (WO-H198 · WO-H204 · WO-H210).

검토자를 직접 부를 때 쓴다. 막는 실패:
- 표준 입력 정지: 백그라운드 셸의 `codex exec` 가 stdin 을 기다리며 41 분 멈춤(측정 A). → stdin 은 항상 닫힌다
  (codex 는 프롬프트 파일을 stdin 으로 넘기고 `-` 로 읽게 한다 — npm `codex.cmd` 는 인자 속 줄바꿈에서 프롬프트를 자른다)
- 빈 결과를 "검토 끝"으로 읽음: `agy -p` 가 거부된 도구 호출 하나로 종료 0 · 출력 0 바이트(측정 B 4 회). → 결과가 비거나
  판정 줄이 없으면 종료 1, 원인 추적용 stderr 마지막 줄과 로그의 거부 줄을 상태 파일에 남긴다
- 끝없는 실행: 외부 상한(프로세스 트리 종료) + agy 는 도구 자체 상한(--print-timeout)도 건다

AGY 인쇄 모드는 이 PC 에서 명령을 실행할 수 없고 .git 을 읽지 못한다(인계 §4). 그래서 --cwd 는 리드가 만든
정적 근거 묶음 폴더로 주고, 프롬프트 앞에 고정 금지 문구를 붙인다. 제안된 변이 · 재현은 리드가 실행한다.
공통 검토 지시(`templates/quality-review.md` 표식 사이 블록)를 리드 지시 앞에 자동으로 붙이고, 실제로 보낸 전문을 `<결과>.prompt.md` 로 남긴다(WO-H204).

사용:
  python adapters/tools/review_run.py --agent codex|claude|agy --prompt-file <지시> --out <결과.md> --cwd <대상 Git 저장소 또는 근거 묶음 폴더>
      [--model <모델>] [--effort medium] [--cap-seconds 1500] [--bin <실행 파일>] [--prev-status <직전.status.json>] [--print-plan]
      [--agents-config <agents.toml>] [--fallback-ok]
시험 실행 허용(WO-H324 · WO-H327): --probe 를 주면 검토자가 버릴 사본의 `probe/` 브랜치에서 시험을 돌리고 코드를 바꿔 볼 수 있다.
  codex 는 자기 샌드박스에서, claude 는 허용된 실행기 하나로, agy 는 명령을 파일로 적어 돌린다. 셋 다 명령은 `codex sandbox`(모델을 부르지
  않음) 안에서만 돈다. agy 의 명령 금지 설정은 바꾸지 않는다.
  원본은 그대로 읽기 전용이고 네트워크도 막힌다. 사본에서 바꾼 내용은 <결과>.probe.patch 로 남기고 사본은 지운다.
문서 감사(WO-H247): --doc-audit <문서> 를 주면(반복 가능) templates/doc-audit.md 로 그 문서를 감사한다. --prompt-file 은 생략할 수 있다.
모델 설정(WO-H242): --model · --effort 를 생략하면 config/agents.toml 의 [agents.<agent>] model · effort 를 쓴다. model 이 비면
  claude 는 지금 세션 모델, codex · agy 는 도구 기본 모델(모델 인자를 붙이지 않음). 도구가 한도(quota · limit)로 실패하면
  fallback 순서대로 한 줄 알림 뒤 새 결과 이름(`<prefix>-r<N>fba.md` 등)으로 한 번 더 실행한다. fallback 이 비면 멈춘다(자동으로
  낮추지 않음). 고위험 변경(전수 점검 표가 붙는 경우)은 바꾸기 전에 묻는다(--fallback-ok 로 동의). 다음 실행은 늘
  주 모델부터 시작한다. 모델이 사라졌거나 도구가 다른 모델을 밝히면 한 번 알리기만 한다.
종료 코드: 0 결과의 마지막 줄이 판정 줄 · 1 결과 없음 · 판정 줄 없음 · 도구 실패 · 작업 폴더 변경 · 2 사용법 ·
           사전 검사 · 실행 불가 · 3 상한 초과. 상태 <결과>.status.json 은 도구를 띄우기 직전 단계부터 남는다(인자 ·
           경로 사전 검사 실패에는 없음). verdict 는 종료 0 일 때만 채워진다(raw_verdict 는 참고값).
연속 REVISE 경고(비차단, WO-H236): --prev-status 를 지정하면 그 JSON 상태 파일을 읽고(읽기 실패 · 비객체 시 종료 2),
  미지정 시 --out 과 같은 폴더에서 `<prefix>-r<N>[문자].<ext>` 규칙으로 같은 prefix 의 직전 회차(N-1, 예: `wp11-web-r3.md`
  → `wp11-web-r2*.md.status.json`, `r5b` 는 5회차로 취급) 중 최신 상태 파일을 찾는다. 2회차 이상인데 앞선 기록을
  못 찾으면 `prev_status`·`revise_streak` 을 `null` 로 두고 경고한다(0 으로 두지 않음). 상태 파일에 `prev_status`,
  `revise_streak`, `advice`(2~4 `redesign`, 5+ `ask_user`, 그 외 `null`)를 남기며, 판정이 없는 실행은 앞선 값을 이어받는다.
  `--cwd` 와 상위 폴더 어디에도 `.git` 이 없으면 codex 명령에만 `--skip-git-repo-check` 를 붙인다(HW-50).
--out 과 부속 파일(.status.json · .stderr.txt · .agy.log · .prompt.md)은 작업 폴더 밖, 실행마다 새 이름이어야 한다.
"""

from __future__ import annotations

import contextlib
import argparse
import ast
import glob
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import tokenize
import uuid
from datetime import datetime, timezone
from pathlib import Path


class WorkspaceReadError(Exception):
    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


_WSL_REPARSE_TAGS = frozenset({
    0xA000001D,  # IO_REPARSE_TAG_LX_SYMLINK
    0x80000023,  # IO_REPARSE_TAG_AF_UNIX
    0x80000024,  # IO_REPARSE_TAG_LX_FIFO
    0x80000025,  # IO_REPARSE_TAG_LX_CHR
    0x80000026,  # IO_REPARSE_TAG_LX_BLK
})


def snapshot(root: Path) -> dict[str, str]:
    """작업 폴더의 모든 항목(.git 안 · 빈 폴더 · 링크 포함, r1 F09) → 종류와 내용 지문.
    일반 파일은 내용 해시, 폴더는 'dir', 링크는 대상 문자열, WSL/특수 리파스 포인트(H-01)는 메타 지문.
    .git 안 파일은 크기 · 수정 시각만(빠르게)."""
    table: dict[str, str] = {}

    def onerror(err: OSError) -> None:
        raise WorkspaceReadError(str(err.filename or root))

    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror, followlinks=False):
        base = Path(dirpath)
        in_git = ".git" in base.relative_to(root).parts
        for name in [*dirnames, *filenames]:
            p = base / name
            rel = p.relative_to(root).as_posix()
            try:
                st = os.lstat(p)
                reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
                if reparse_tag in _WSL_REPARSE_TAGS:
                    table[rel] = (
                        f"reparse:{reparse_tag:x}:{st.st_size}:"
                        f"{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_ino}"
                    )
                elif stat.S_ISLNK(st.st_mode):
                    table[rel] = "link:" + os.readlink(p)
                elif stat.S_ISDIR(st.st_mode):
                    table[rel] = "dir"
                elif in_git or name == ".git":
                    table[rel] = f"git:{st.st_size}:{st.st_mtime_ns}"
                else:
                    h = hashlib.sha256()
                    with open(p, "rb") as fh:
                        while chunk := fh.read(65536):
                            h.update(chunk)
                    table[rel] = h.hexdigest()
            except OSError:
                raise WorkspaceReadError(rel)
    return table

COMMON_PATH = Path(__file__).resolve().parents[2] / "templates" / "quality-review.md"
DOC_AUDIT_PATH = Path(__file__).resolve().parents[2] / "templates" / "doc-audit.md"
AGENTS_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "agents.toml"
SUPPORTED_AGENTS = ("codex", "claude", "agy")


def build_doc_audit_prompt(cwd: Path, targets: list[str], extra: str = "") -> tuple[str, str | None]:
    """문서 감사 지시(templates/doc-audit.md + 대상 목록 + 추가 지시)를 만든다. (지시, 오류)."""
    rels: list[str] = []
    for t in targets:
        try:
            p = (cwd / t).resolve()
            rel = p.relative_to(cwd).as_posix()
        except (OSError, ValueError):
            return "", f"사전 검사 실패: --doc-audit 문서가 작업 폴더 밖이다: {t}"
        if not p.is_file():
            return "", f"사전 검사 실패: --doc-audit 문서가 없다: {t}"
        if rel not in rels:
            rels.append(rel)
    try:
        guide = DOC_AUDIT_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as e:
        return "", f"사전 검사 실패: 문서 감사 지시를 읽을 수 없다: {DOC_AUDIT_PATH} ({e.__class__.__name__})"
    parts = [guide, "## 감사할 문서\n\n" + "\n".join(f"- `{r}`" for r in rels)]
    if extra.strip():
        parts.append("## 추가 지시\n\n" + extra.strip())
    return "\n\n".join(parts) + "\n", None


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


def _load_run_tokens():
    """실행이 쓴 토큰을 읽는 모듈 (WO-H252, 이 폴더의 run_tokens.py). 없으면 None."""
    try:
        import run_tokens  # type: ignore
    except Exception:
        return None
    return run_tokens


def _infer_wo(out: Path) -> str | None:
    """결과 파일 이름에서 작업 ID 만 뽑는다. `REVIEW-WO-H185-impl-r1.md` → `WO-H185`. 대소문자는 그대로 둔다."""
    m = re.search(r"(?<![A-Za-z0-9])WO-[A-Za-z]*\d+[A-Za-z]?(?![A-Za-z0-9])", out.name)
    return m.group(0) if m else None


def _review_scope(given: str, out: Path) -> str | None:
    """검토 대상: 적어 준 값, 없으면 결과 파일 이름의 `-tests-` · `-impl-` 또는 `-tests.` · `-impl.`. 둘 다 아니면 모름."""
    if given:
        return given
    m = re.search(r"-(tests|impl)(?:-|\.)", out.name, re.IGNORECASE)
    return m.group(1).lower() if m else None


_NOT_PROSE = re.compile(r"[#>|]|[-*_=]{3,}$")
_REASON_LINE = re.compile(r"이유\s*[:：]\s*(.*)")
_LABEL_LINE = re.compile(r"(?:판정|VERDICT|알려진 한계)\s*[:：]", re.IGNORECASE)
_MIN_REASON = 12
_MAX_REASON = 160


def _plain(line: str) -> str:
    """마크다운 꾸밈을 뺀 한 줄: 목록 표시, 링크와 그림 주소, 강조와 코드 표시."""
    line = re.sub(r"^(?:[-*+]|\d{1,3}[.)])\s+", "", line)
    line = re.sub(r"!?\[([^\[\]]{0,300})\]\([^()\s]{0,500}\)", r"\1", line)
    return re.sub(r"[`*]|(?<!\w)_+|_+(?!\w)", "", line).strip()


def revise_reason(text: str) -> str | None:
    """되돌려 보낸 까닭 한 줄: `이유:` 줄, 없으면 첫 본문 문장. 찾지 못하면 None (짐작하지 않는다).

    제목 · 인용 · 표 · 코드 울타리는 먼저 거르고, 꾸밈을 지운 뒤에 찾는다.
    """
    prose: list[str] = []
    fenced = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            fenced = not fenced
        elif line and not fenced and not _NOT_PROSE.match(line):
            line = _plain(line)
            m = _REASON_LINE.match(line)
            if m:
                return _cut(m.group(1)) or None
            if not _LABEL_LINE.match(line):
                prose.append(line)
    for line in prose:
        for sentence in re.split(r"(?<=[.!?。])\s+", line):
            if len(sentence) >= _MIN_REASON:
                return _cut(sentence)
    return None


def _cut(text: str) -> str:
    return text if len(text) <= _MAX_REASON else text[: _MAX_REASON - 1] + "…"


COMMON_START = "<!-- quality-review:common:start -->"
COMMON_END = "<!-- quality-review:common:end -->"

AGY_PREAMBLE = (
    "[고정 조건 — 감싸개가 붙임] 이 실행은 인쇄 모드의 정적 검토다. 셸 명령 실행 금지, .git 읽기 금지, "
    "하위 에이전트(Subagent) 사용 금지 — 하나라도 거부되면 답 전체가 버려진다. 작업 폴더(근거 묶음) 안 파일만 읽는다. "
    "실행으로 확인할 것(변이 · 재현)은 정확한 편집이나 명령으로 제시하면 리드가 실행한다. "
    "답 마지막에 '판정: PASS' 또는 '판정: REVISE' 줄을 쓴다.\n\n"
)
AGY_PROBE_PREAMBLE = (
    "[고정 조건 — 감싸개가 붙임] 셸 명령 도구를 직접 부르지 않는다. .git 읽기와 하위 에이전트(Subagent) 사용 금지 — 하나라도 거부되면 "
    "답 전체가 버려진다. 작업 폴더 안 파일만 읽고 쓴다. 명령은 아래 '시험 실행 허용' 의 방법대로 파일로 적어 돌린다. "
    "답 마지막에 '판정: PASS' 또는 '판정: REVISE' 줄을 쓴다.\n\n"
)
# 판정 줄은 답의 **마지막 비지 않은 줄**이어야 한다(r1 F01: 중간의 '판정 PASS 여부' 같은 줄로 끊긴 답이 통과).
# 강조 기호(** _)만 허용, 콜론 필수, 뒤에 다른 글자 없음
VERDICT_RE = re.compile(r"^[*_\s]*(?:판정|verdict)[*_\s]*[:：][*_\s]*(PASS|REVISE|FAIL|BLOCK)[*_\s.]*$", re.IGNORECASE)
DENIAL_RE = re.compile(r"soft-denying|denied|deny rule|자동 거부", re.IGNORECASE)
BANNED = ("dangerously", "danger-full-access", "workspace-write", "full-auto", "yolo", "bypass")
SAFE_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # --model · --effort (r1 F05: cmd.exe 메타문자 차단)
AGY_PROMPT_MAX = 30000  # Windows 명령 줄 한도(32767) 아래. 넘으면 내용을 근거 묶음 파일로 옮긴다


def final_verdict(text: str) -> str | None:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    m = VERDICT_RE.match(lines[-1]) if lines else None
    return m.group(1).upper() if m else None


def load_common_block(path: Path = COMMON_PATH) -> tuple[str | None, str | None]:
    """공통 검토 지시 정본에서 표식 사이 블록을 읽는다. 실패 시 (None, 오류 메시지)."""
    if not path.is_file():
        return None, f"사전 검사 실패: 공통 검토 지시(templates/quality-review.md) 파일이 없다: {path}"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return None, f"사전 검사 실패: 공통 검토 지시(templates/quality-review.md)를 UTF-8 로 읽을 수 없다: {path} ({e.__class__.__name__})"
    if COMMON_START not in text or COMMON_END not in text:
        return None, f"사전 검사 실패: 공통 검토 지시(templates/quality-review.md)에 표식({COMMON_START} ~ {COMMON_END})이 없다: {path}"
    after_start = text.split(COMMON_START, 1)[1]
    if COMMON_END not in after_start:
        return None, f"사전 검사 실패: 공통 검토 지시(templates/quality-review.md)의 표식 순서가 잘못되었다: {path}"
    inner = after_start.split(COMMON_END, 1)[0]
    if not inner.strip():
        return None, f"사전 검사 실패: 공통 검토 지시(templates/quality-review.md)의 공통 블록이 비었다: {path}"
    return f"{COMMON_START}{inner}{COMMON_END}", None


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # 인자 오류는 종료 2
        print(f"인자 오류: {message}", file=sys.stderr)
        sys.exit(2)


SIDE_SESSION_RE = re.compile(r"^session\s+id\s*:\s*(\S+)", re.IGNORECASE | re.MULTILINE)
AGY_SESSION_RE = re.compile(
    r"\bCreated\s+conversation\s+([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\b"
)
HUNK_RANGE_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
PY_TOP_DEF_RE = re.compile(r"^([ +-])(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
HAS_DIFF_SEC_RE = re.compile(r"^\s*##\s+자동\s+추출\s+변경·(?:심볼|호출부)\s+요약", re.MULTILINE)
HAS_S9_SEC_RE = re.compile(r"^\s*##\s+S9\s+검토\s+필수\s+확인", re.MULTILINE)
HAS_MATRIX_SEC_RE = re.compile(r"^\s*##\s+고위험\s+변경\s+전수\s+점검\s+표", re.MULTILINE)
DIFF_CONTEXT_MAX_CHARS = 20000

_COMMON_BLOCK_RE = re.compile(re.escape(COMMON_START) + r".*?" + re.escape(COMMON_END), re.DOTALL)
_HARNESS_BENIGN_AUTH_RE = re.compile(
    r"(?i)author(?!iz)"
    r"|(?:쓰기|읽기|편집|명령(?:\s*실행)?)\s*권한"
    r"|세션\s*분리"
)
_STORE_FILE_EXT_RE = re.compile(
    r"(?i)\bstore\.(?:py|js|mjs|cjs|ts|tsx|jsx|json|toml|ya?ml|md|txt|sql|db|sqlite|csv|xml|html|css|cfg|ini|lock|log|bak)\b"
)
_HIGH_RISK_BUNDLE_DIFF_MAX_BYTES = 2 * 1024 * 1024

_BUNDLE_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", ".claude", ".jobs"})

_HIGH_RISK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "로그인",
        re.compile(
            r"(?<![A-Za-z0-9])(?:[Ll]ogin|[Ll]ogout|[Ss]ign[_-]?[Ii]n|[Ss]ign[_-]?[Oo]ut|[Rr]e[_-]?[Ll]ogin)(?![a-z])"
            r"|(?<=[a-z0-9_])(?:Login|Logout|Sign[_-]?In|Sign[_-]?Out|Re[_-]?Login)(?![a-z])"
            r"|(?<![A-Za-z])(?:LOGIN|LOGOUT|SIGN[_-]?IN|SIGN[_-]?OUT|RE[_-]?LOGIN)(?![A-Za-z])"
            r"|로그인|로그아웃|재로그인"
        ),
    ),
    (
        "인증/권한",
        re.compile(
            r"(?:(?<![A-Za-z0-9])(?i:auth)|(?<=[a-z0-9_])(?:Auth|AUTH(?![a-z])))"
            r"|(?i:authoriz(?:e|ed|ation|er)|authentic(?:ate|ated|ation)|unauthenticated|reauthenticate|unauthorized|forbidden|oauth|jwt|bearer|csrf|rbac|acl|permission|privilege|isauthloss)"
            r"|(?i:(?:\b(?:http(?:_?status|_?code)?|status(?:_?code)?|err(?:or)?(?:_?code|_?status)?|res(?:p|ponse)?(?:_?status|_?code)?|code|return|returns|throw|reject|rejects)\b[^;\n]{0,20}(?<![0-9A-Za-z_])(?:401|403)(?![0-9A-Za-z_])|(?<![0-9A-Za-z_:\-])(?:401|403)(?![0-9A-Za-z_])(?=\s*(?:/\s*(?:401|403)\b|unauthorized|forbidden|error|optout|auth|role|token|응답|오류|실패|반환|(?:시|로|으로|을|를)(?![가-힣])))))"
            r"|인증|권한|(?:(?<![가-힣])|(?<=[비미재]))인가(?:(?![가-힣])|(?:를|가|는|은|의|에|와|과|도|만|된|되지|받|하|검|처))|세션\s*(?:만료|갱신|초기화|토큰|상실|전환)"
        ),
    ),
    (
        "공유 상태",
        re.compile(
            r"(?i)(?:shared[_ -]?state|global[_ -]?state|\bsingleton\b|\bstore\.[A-Za-z_]|localstorage|sessionstorage|indexeddb|\bmutex\b|\bsemaphore\b|race[_ -]?condition|\btoctou\b|state[_ -]?machine)"
            r"|공유\s*상태|전역\s*상태|경합|상태\s*오염"
        ),
    ),
    (
        "비동기/동시성",
        re.compile(
            r"(?i)(?:\basync\s+def\b|\basync\s+function\b|\bawait\b|promise\.all|promise\.allsettled|promise\.race|\bsettimeout\b|\bsetinterval\b|\babortcontroller\b|\bthreading\b|\basyncio\b|\bconcurrent\b|\bconcurrency\b|\bmultiprocessing\b|\bdeadlock\b|\binterleaving\b)"
            r"|비동기|동시성|끼어들기|병렬\s*요청"
        ),
    ),
)


def _extract_patch_changed_lines(diff_text: str) -> str:
    """unified diff 에서 파일 헤더(---/+++), hunk 헤더(@@), 무변경 문맥을 제외하고 실제 추가/삭제(+/-) 줄만 추출한다."""
    if not diff_text:
        return ""
    changed: list[str] = []
    for ln in diff_text.splitlines():
        if ln.startswith(("+++ ", "--- ", "diff --git ", "index ", "@@ ")):
            continue
        if ln.startswith(("+", "-")):
            changed.append(ln[1:])
    return "\n".join(changed)


def _read_bundle_patch_changed_lines(cwd: Path, deny_read: list[str] | None = None) -> str:
    """--diff-base 가 없는 정적 근거 묶음(.git 없음)에서만 *.diff / *.patch 파일의 변경(+/-) 줄을 읽는다 (--deny-read 준수)."""
    git_marker = cwd / ".git"
    if git_marker.exists() or git_marker.is_symlink():
        return ""
    deny_list = list(deny_read or [])
    parts: list[str] = []
    for dirpath, dirnames, filenames in os.walk(cwd, onerror=lambda _err: None, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _BUNDLE_SKIP_DIRS)
        base = Path(dirpath)
        for fname in sorted(filenames):
            fp = base / fname
            if fp.suffix.lower() not in (".diff", ".patch"):
                continue
            if _path_matches_deny_read(fp, cwd, deny_list):
                continue
            try:
                if not fp.is_file():
                    continue
                with open(fp, "rb") as fh:
                    raw = fh.read(_HIGH_RISK_BUNDLE_DIFF_MAX_BYTES)
                text = raw.decode("utf-8", errors="replace")
            except OSError:
                continue
            extracted = _extract_patch_changed_lines(text)
            if extracted:
                parts.append(extracted)
    return "\n".join(parts)


def detect_high_risk_triggers(*texts: str) -> list[str]:
    """프롬프트·diff 변경 줄이 로그인·인증/권한·공유 상태·비동기/동시성 영역을 건드리는지 판별한다 (WO-H241)."""
    combined = "\n".join(t for t in texts if t)
    if not combined.strip():
        return []
    cleaned = _HARNESS_BENIGN_AUTH_RE.sub(" ", combined)
    cleaned = _STORE_FILE_EXT_RE.sub(" ", cleaned)
    return [label for label, rx in _HIGH_RISK_PATTERNS if rx.search(cleaned)]


def build_exhaustive_matrix_section(
    prompt_text: str,
    patch_changed_text: str = "",
) -> tuple[str, list[str]]:
    """고위험 영역(로그인·인증/권한·공유 상태·비동기/동시성) 변경 시 첫 검토용 전수 점검 표 안내 절을 생성한다."""
    stripped_prompt = _COMMON_BLOCK_RE.sub("", prompt_text)
    matched = detect_high_risk_triggers(stripped_prompt, patch_changed_text)
    if HAS_MATRIX_SEC_RE.search(stripped_prompt):
        return "", matched
    if not matched:
        return "", []
    cats = " · ".join(matched)
    lines = [
        "## 고위험 변경 전수 점검 표 (첫 검토에만 적용)",
        "",
        f"감지된 고위험 영역: **{cats}**",
        "",
        "이 변경은 위 영역을 건드리므로 **지적과 판정을 쓰기 전에** 실제 diff 와 코드에서 행·열을 직접 도출해 전수 점검 표를 작성하라.",
        "1. **행(실제 diff·코드에서 도출)**: 이번 변경이 수정한 모든 동작·핸들러·진입점·상태 변경 연산과, 같은 인증·권한·상태·동시성 경계를 공유하는 인접 동작을 각각 개별 행으로 나열한다.",
        "2. **열(실제 diff·코드에서 도출)**: 이 변경에 실제로 적용되는 끼어들기 사건, 상태 전이, 경합·재진입 조건, 실패·역순 완료·비정상 결과 모드를 열로 정의한다.",
        "3. **교차 점검(지적·판정 전 선행)**: 위 행 × 열의 모든 칸을 채워 각 칸의 보호 여부(`안전` · `결함` · `미확인`)와 근거(`파일:줄`)를 기록한다.",
        "4. **당회 전부 보고**: 보호되지 않은 칸은 다음 회차로 미루지 말고 이번 회차 지적 표에 모두 올리되, 등급은 공통 지시의 `반려 문턱` 으로 정한다(문턱에 못 미치면 `기록`). 확인하지 못한 칸은 `### 미확인 칸` 절에, 이번 변경 범위 밖 문제는 `### 범위 밖 발견` 절에 분리해 적는다.",
        "",
        "| 동작·연산 (실제 diff·코드에서 개별 행으로 도출) \\ 사건·전이·경합·결과 모드 (실제 diff·코드에서 열로 도출) | (도출된 조건 1) | (도출된 조건 2) | (...) |",
        "|:---|:---|:---|:---|",
        "| (변경된 연산 및 동일 경계 인접 연산) | 안전/결함/미확인 + 파일:줄 | 안전/결함/미확인 + 파일:줄 | ... |",
        "",
        "### 미확인 칸",
        "- (없으면 `없음`, 있으면 확인하지 못한 행·열과 이유)",
        "",
        "### 범위 밖 발견",
        "- (없으면 `없음`, 있으면 본 지적과 분리해 한 줄씩 기록)",
    ]
    return "\n".join(lines) + "\n", matched


def default_bin(agent: str) -> str:
    return _load_find_cli().find_cli(agent).path or agent


def print_timeout(cap: int) -> str:
    # 도구가 스스로 먼저 끝나게(외부 상한은 안전망) — 상한보다 짧게
    return f"{max(1, cap - 30 if cap > 60 else cap - 1)}s"


_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_IGNORED_OWNED_DIRS = frozenset({"harness", "adapters", "templates"})


def _norm_hex40(val: object) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip().lower()
    return s if _HEX40_RE.fullmatch(s) else None


def _norm_nodeid_base_simple(nid: str) -> str:
    """매개변수화 접미사([...])와 경로 구분자를 정규화한 기준 테스트 nodeid 를 돌려준다."""
    s = nid.strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    if not s:
        return ""
    file_part, sep, rest = s.partition("::")
    if sep:
        norm_file = posixpath.normpath(file_part)
        return f"{norm_file}::{rest.split('[', 1)[0]}"
    return posixpath.normpath(file_part.split("[", 1)[0])


def _is_ignored_dirty_path(path_str: str) -> bool:
    """harness/evidence.py:_is_ignored 와 동일한 규칙으로 reports/ 및 소유 경로 __pycache__ 를 무시한다."""
    norm = path_str.strip().strip('"').replace("\\", "/")
    if norm == "reports" or norm.startswith("reports/"):
        return True
    parts = [seg for seg in norm.split("/") if seg]
    while parts and parts[0] == ".":
        parts.pop(0)
    if parts and parts[0] == "reports":
        return True
    if parts and parts[0] in _IGNORED_OWNED_DIRS and "__pycache__" in parts:
        return True
    return False


def _git_head_status(cwd: Path) -> tuple[str | None, bool | None]:
    """cwd 가 git 저장소일 때 (HEAD 40자 소문자 SHA | None, dirty 여부 | None) 을 돌려준다."""
    if not _has_git_marker(cwd):
        return None, None
    head_sha: str | None = None
    try:
        r_head = subprocess.run(
            ["git", "--no-optional-locks", "rev-parse", "--verify", "HEAD^{commit}"],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if r_head.returncode == 0:
            head_sha = _norm_hex40(r_head.stdout)
    except (OSError, subprocess.SubprocessError):
        head_sha = None
    try:
        r_st = subprocess.run(
            [
                "git",
                "-c",
                "core.quotepath=false",
                "--no-optional-locks",
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--ignore-submodules=none",
            ],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return head_sha, True
    if r_st.returncode != 0:
        return head_sha, True
    for raw_line in r_st.stdout.splitlines():
        if not raw_line.strip() or len(raw_line) < 4:
            continue
        path_part = raw_line[3:].strip()
        if " -> " in path_part:
            p1, p2 = path_part.split(" -> ", 1)
            if _is_ignored_dirty_path(p1) and _is_ignored_dirty_path(p2):
                continue
            return head_sha, True
        if _is_ignored_dirty_path(path_part):
            continue
        return head_sha, True
    return head_sha, False


def _has_git_marker(cwd: Path) -> bool:
    """cwd 또는 상위 폴더에 .git(디렉터리·파일·링크)이 있는지 확인한다 (HW-50)."""
    cur = cwd.resolve()
    while True:
        marker = cur / ".git"
        if marker.exists() or marker.is_symlink():
            return True
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent


_ROUND_OUT_RE = re.compile(r"^(?P<prefix>.+)-r(?P<round>\d+)(?P<suffix>[A-Za-z]*)(?P<ext>\.[^.]+)$")


def _parse_round_name(filename: str) -> tuple[str, int, str] | None:
    """`<prefix>-r<N>[문자].<ext>` 형식이면 (prefix, N, suffix) 를 반환한다 (WO-H236)."""
    m = _ROUND_OUT_RE.match(filename)
    if not m:
        return None
    round_num = int(m.group("round"))
    if round_num < 1:
        return None
    return m.group("prefix"), round_num, m.group("suffix")


def _find_prev_status(out: Path) -> tuple[Path | None, int | None]:
    """--out 파일명 회차 규칙으로 같은 폴더·같은 prefix 의 직전 회차(N-1) 상태 파일 중 최신을 찾는다.
    반환: (찾은 상태 파일 경로 또는 None, 현재 회차 번호 또는 None)."""
    parsed = _parse_round_name(out.name)
    if parsed is None:
        return None, None
    cur_prefix, cur_round, _ = parsed
    if cur_round < 2 or not out.parent.is_dir():
        return None, cur_round
    target_round = cur_round - 1
    candidates: list[tuple[int, str, Path]] = []
    status_suffix = ".status.json"
    try:
        entries = list(out.parent.iterdir())
    except OSError:
        return None, cur_round
    for entry in entries:
        if not entry.name.endswith(status_suffix) or not entry.is_file():
            continue
        base_name = entry.name[: -len(status_suffix)]
        cand = _parse_round_name(base_name)
        if cand is None:
            continue
        cand_prefix, cand_round, cand_suffix = cand
        if cand_prefix != cur_prefix or cand_round != target_round:
            continue
        try:
            mtime_ns = entry.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        candidates.append((mtime_ns, cand_suffix.lower(), entry))
    if not candidates:
        return None, cur_round
    candidates.sort(key=lambda item: (item[0], item[1], item[2].name))
    return candidates[-1][2], cur_round


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"허용하지 않는 JSON 상수: {token}")


def _read_status_json(path: Path) -> tuple[dict | None, str | None]:
    """상태 JSON 파일을 읽어 dict 를 반환한다. 실패 시 (None, 오류 이유)."""
    try:
        raw = path.read_text(encoding="utf-8")
        doc = json.loads(raw, parse_constant=_reject_json_constant)
    except (OSError, ValueError, RecursionError) as e:
        return None, f"{e.__class__.__name__}: {e}"
    if not isinstance(doc, dict):
        return None, "유효한 JSON 객체가 아니다"
    return doc, None


def _extract_prev_streak(doc: dict) -> int | None:
    """직전 상태 객체에서 연속 REVISE 횟수를 읽는다 (WO-H236)."""
    if "revise_streak" in doc:
        val = doc["revise_streak"]
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            return val
        if val is None:
            return None
    verdict = doc.get("verdict")
    if verdict == "REVISE":
        return 1
    if verdict == "PASS":
        return 0
    return None


def _warn_on_top(out: Path, streak: int | None, advice: str) -> None:
    """연속 되돌림 경고를 결과 맨 위에도 적는다. 출력을 파일로 돌려도 놓치지 않게 (WO-H253).

    새 파일을 다 쓴 뒤 바꿔 끼운다. 중간에 실패하면 검토 결과는 원래대로 남는다.
    """
    tell = "더 진행하기 전에 사용자 확인을 받으라" if advice == "ask_user" else "그 자리만 고치지 말고 공통 원인부터 정리하라"
    tmp = out.with_name(f"{out.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        head = f"> [하네스 경고] {streak}회 연속 REVISE. {tell} (검토자의 말이 아니다)\n\n"
        with tmp.open("xb") as fh:  # 이미 있는 파일이나 링크에는 쓰지 않는다
            fh.write(head.encode("utf-8") + out.read_bytes())
        os.replace(tmp, out)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _streak_advice(streak: int | None) -> str | None:
    if streak is None or streak < 2:
        return None
    if streak >= 5:
        return "ask_user"
    return "redesign"


PROBE_NOTE = """## 시험 실행 허용 (버릴 사본)

이번 검토에서는 지금 작업 폴더에서 명령을 돌리고 파일을 바꿔도 된다. 이 폴더는 검토 대상 커밋 `{sha}` 의 사본이고 브랜치는 `{branch}` 다.
끝나면 지워지며 여기서 바꾼 내용은 제품에 들어가지 않는다. 원본 `{origin}` 은 읽기만 한다. 네트워크는 막혀 있다.

- 추측으로 반려하기 전에 돌려서 확인한다. 특히 "이 시험은 잘못된 구현도 통과시킨다"는 지적은 그 잘못된 구현을 사본에 넣고 시험을 돌린 결과로 정한다.
- 순서: 고치지 않은 상태로 관련 시험을 먼저 돌린다 → 확인할 것만 바꾼다 → 다시 돌린다. 전체 시험이 아니라 관련 시험만 돌린다.
- 구현이 아직 없는 시험 검토라면 시험이 요구하는 동작을 최소한으로 흉내 내어, 맞는 구현이 통과하고 틀린 구현이 떨어지는지 본다.
- 바꿨는데 결과가 그대로면 원본이나 설치된 패키지가 대신 실행된 것이 아닌지 먼저 확인한다.
- 사본에 가상 환경이 없으면 원본의 것을 실행만 한다. 도구나 환경이 없어 못 돌리면 억지로 설치하지 말고 `실행 못 함` 과 이유를 적는다.
{how}- git 이 소유자가 다르다며 거부하면 `git -c safe.directory=* <명령>` 으로 읽는다. 커밋은 하지 않아도 된다(바꾼 내용은 자동으로 남는다).
- 판정은 사본에서 고친 코드가 아니라 원래 커밋에 대해 내린다. 고친 코드를 제출하지 않는다.
- 답에 `실행 확인` 절을 두고 돌린 명령, 바꾼 내용, 결과를 짧게 적는다. 돌리지 않은 것을 돌렸다고 쓰지 않는다.
"""


PROBE_HOW = {
    "codex": "",
    "claude": """- **명령은 `python ../run.py <명령>` 으로만 돌린다.** 예: `python ../run.py python -B -m pytest -q tests/unit/test_a.py`. 환경 변수는 `python ../run.py PYTHONPATH=src python ...` 처럼 앞에 적는다. 다른 셸 명령은 거부된다. 파이프나 `&&` 는 쓰지 않는다. 긴 확인은 스크립트 파일로 만들어 돌린다.
""",
    "agy": """- **명령은 파일로 적어 돌린다.** `.probe-run/1.cmd` 처럼 번호를 하나씩 올려 새 파일을 만들고 한 줄에 명령 하나만 적으면, 밖에서 이 폴더 안에서 돌린 뒤 `.probe-run/1.out` 에 출력과 종료 코드를 써 준다. 예: `python -B -m pytest -q tests/unit/test_a.py`. 경로는 `/` 로 쓰고, 환경 변수는 `PYTHONPATH=src python ...` 처럼 앞에 적는다. 파이프나 `&&` 는 쓰지 않는다. 긴 확인은 스크립트 파일로 만들어 돌린다. `.out` 이 아직 없으면 도는 중이니 다른 것을 보다가 다시 읽는다. 3분이 넘으면 끊긴다. 직접 셸 명령을 부르지 않는다.
""",
}
# 검토자가 부르는 실행기. 사본 밖에 두어 검토자가 고칠 수 없다
_PROBE_RUN = r"""import json, os, re, subprocess, sys
from pathlib import Path

base = Path(__file__).resolve().parent
env, argv = dict(os.environ), sys.argv[1:]
env["PYTHONDONTWRITEBYTECODE"] = "1"
while argv and re.match(r"[A-Za-z_]\w*=", argv[0]):
    key, _, value = argv.pop(0).partition("=")
    env[key] = value
if not argv:
    sys.exit("usage: run.py [KEY=VALUE ...] command ...")
if argv[0] in ("python", "python3"):
    argv[0] = json.loads((base / "run.json").read_text(encoding="utf-8"))["python"]
codex = json.loads((base / "run.json").read_text(encoding="utf-8"))["codex"]
env.update(dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(base / "tmp")))
cmd = [*codex, "sandbox", "-c", "sandbox_mode=workspace-write", "-c", "sandbox_workspace_write.network_access=false",
       "-c", "sandbox_workspace_write.writable_roots=[]", "--", *argv]
limit = int(os.environ.get("PROBE_LIMIT") or 180)
with open(base / "tmp" / f"out-{os.getpid()}.txt", "w+b") as fh:  # 파이프로 받으면 남은 손자 프로세스 때문에 끊어도 끝나지 않는다
    p = subprocess.Popen(cmd, cwd=base / "work", env=env, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT, start_new_session=os.name != "nt")
    try:
        code, note = p.wait(timeout=limit), b""
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], stdin=subprocess.DEVNULL, capture_output=True)
        else:
            os.killpg(p.pid, 9)
        code, note = 124, f"\n[{limit}s timeout]".encode()
    fh.seek(0)
    text = fh.read() + note
sys.stdout.buffer.write(text[-30000:] + f"\n[exit {code}]\n".encode())
sys.exit(code if code < 256 else 1)
"""


def _probe_python(cwd: Path) -> str:
    """검토 대상 저장소의 가상 환경 파이썬. 연결된 작업 폴더면 주 폴더의 것."""
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd, capture_output=True, text=True).stdout.strip()
    for root in (cwd, Path(common).parent if common else cwd):
        for rel in (".venv/Scripts/python.exe", ".venv/bin/python"):
            if (root / rel).is_file():
                return str(root / rel)
    return sys.executable


def _serve_commands(probe: dict, done) -> None:
    """agy 가 `.probe-run/<번호>.cmd` 로 적은 명령을 샌드박스에서 돌리고 `.out` 을 써 준다."""
    import shlex
    from concurrent.futures import ThreadPoolExecutor
    box = probe["work"] / ".probe-run"

    def one(ask: Path) -> None:
        try:
            time.sleep(0.2)  # 쓰는 중인 파일을 읽지 않게
            line = next((ln.strip() for ln in ask.read_text(encoding="utf-8-sig").splitlines() if ln.strip()), "")
            p = subprocess.run([sys.executable, "-B", str(probe["base"] / "run.py"), *shlex.split(line)], cwd=probe["work"],
                               env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
            text = p.stdout
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            text = f"[실행 못 함] {type(e).__name__}: {e}".encode()
        with contextlib.suppress(OSError):  # 검토가 먼저 끝나 사본이 사라졌을 수 있다
            tmp = ask.with_suffix(".tmp")
            tmp.write_bytes(text)
            os.replace(tmp, ask.with_suffix(".out"))

    taken: set[str] = set()
    with ThreadPoolExecutor(3) as pool:  # 하나가 멈춰도 다음 명령은 돈다
        while not done.wait(0.5):
            for ask in sorted(box.glob("*.cmd")):
                if ask.name not in taken:
                    taken.add(ask.name)
                    pool.submit(one, ask)


def _probe_git(cwd: Path, *argv: str, stdin: bytes = b"") -> subprocess.CompletedProcess:
    # 검토자가 만진 저장소에서도 훅 · 감시 명령이 실행되지 않게 한다
    return subprocess.run(["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", *argv],
                          cwd=cwd, input=stdin, capture_output=True)


def make_probe(cwd: Path, sha: str, name: str, codex_bin: str = "") -> tuple[dict | None, str | None]:
    """원본과 객체를 나누지 않는 사본을 임시 폴더에 만들고 probe 브랜치를 연다. (정보, 오류)."""
    import tempfile
    base = Path(tempfile.mkdtemp(prefix="harness-probe-")).resolve()
    work = base / "work"
    (base / "tmp").mkdir()  # 시험 도구의 임시 파일 자리. 공용 임시 폴더를 쓰면 다른 사용자가 만든 폴더에 막히고 쓰기 범위도 넓어진다
    branch = "probe/" + (re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-") or "review")
    for where, argv in ((cwd, ("clone", "-q", "--no-hardlinks", "--no-checkout", str(cwd), str(work))),
                        (work, ("checkout", "-q", "-b", branch, sha)),
                        (work, ("remote", "remove", "origin"))):
        r = _probe_git(where, *argv)
        if r.returncode != 0:
            remove_probe(base)
            return None, f"git {argv[0]}: " + r.stderr.decode("utf-8", errors="replace").strip()[-300:]
    if codex_bin:
        (base / "run.py").write_text(_PROBE_RUN, encoding="utf-8", newline="\n")
        codex = [sys.executable, codex_bin] if codex_bin.endswith(".py") else [codex_bin]
        (base / "run.json").write_text(json.dumps({"codex": codex, "python": _probe_python(cwd)}), encoding="utf-8")
    return {"base": base, "work": work, "branch": branch, "sha": sha,
            "config": (work / ".git" / "config").read_bytes()}, None


_PROBE_OPEN = """import os, sys

for here, dirs, files in os.walk("work"):
    dirs[:] = [d for d in dirs if d != ".git"]
    for name in files:
        path = os.path.join(here, name)
        try:
            with open(path, "rb") as fh:
                data = fh.read()
            with open(path + ".probe-open", "wb") as fh:  # 새로 만든 파일은 폴더의 권한을 물려받는다
                fh.write(data)
            os.replace(path + ".probe-open", path)
        except OSError:
            pass
"""


def _probe_left_out(work: Path) -> tuple[list[str], list[str]]:
    """근거에서 뺄 것(다른 Git 저장소 · 열 수 없는 폴더)과 열 수 없는 파일. 하나만 있어도 git add 가 통째로 실패한다."""
    skip: list[str] = []
    locked: list[str] = []
    walk = os.walk(work, onerror=lambda e: skip.append(Path(e.filename).relative_to(work).as_posix()))
    for dirpath, dirnames, filenames in walk:
        here = Path(dirpath)
        if here == work:
            dirnames[:] = [d for d in dirnames if d != ".git"]
        elif ".git" in dirnames or ".git" in filenames:
            skip.append(here.relative_to(work).as_posix())
            dirnames[:] = []
            continue
        for name in filenames:
            try:
                with open(here / name, "rb"):
                    pass
            except OSError:
                locked.append((here / name).relative_to(work).as_posix())
    return sorted(skip), sorted(locked)


def _as_sandbox_user(base: Path, codex_bin: str, code: str, *argv: str) -> None:
    """Windows 샌드박스가 만든 것은 그 사용자만 만질 수 있을 때가 있다. 같은 사용자로 사본 안에서만 돌린다."""
    if os.name != "nt" or not codex_bin:
        return
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        script = base / "as_sandbox.py"  # codex.cmd 는 인자 속 줄바꿈을 자른다
        script.write_text(code, encoding="utf-8")
        exe = [sys.executable, codex_bin] if codex_bin.endswith(".py") else [codex_bin]
        subprocess.run([*exe, "sandbox", "-c", "sandbox_mode=workspace-write", "--", sys.executable, "-B", script.name, *argv],
                       cwd=base, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)


def save_probe_patch(probe: dict, patch: Path, codex_bin: str = "") -> tuple[list[str] | None, str | None]:
    """사본에서 바꾼 내용을 기준 커밋과 비교해 patch 로 남긴다. (바뀐 파일, 오류)."""
    work, sha = probe["work"], probe["sha"]
    try:
        (work / ".git" / "config").write_bytes(probe["config"])  # 검토 중 바뀐 git 설정(필터 등)이 여기서 실행되지 않게
    except OSError as e:
        return None, f".git/config: {e.__class__.__name__}"
    with contextlib.suppress(OSError):  # 명령과 출력은 결과 옆에 따로 남기고 코드 변경 근거에서는 뺀다
        box = work / ".probe-run"
        if box.is_dir():
            log = "\n\n".join(f"$ {c.read_text(encoding='utf-8-sig', errors='replace').strip()}\n" + (c.with_suffix(".out").read_text(encoding="utf-8", errors="replace")[-4000:] if c.with_suffix(".out").exists() else "[결과 없음]") for c in sorted(box.glob("*.cmd")))
            Path(str(patch)[: -len(".probe.patch")] + ".probe.log").write_text(log, encoding="utf-8", newline="\n")
            shutil.rmtree(box, ignore_errors=True)
    skip, locked = _probe_left_out(work)
    if skip or locked:
        _as_sandbox_user(probe["base"], codex_bin, _PROBE_OPEN)
        skip, locked = _probe_left_out(work)
    left_out = skip + locked
    if left_out:
        ci = _probe_git(work, "check-ignore", "--no-index", "-z", "--stdin", stdin="\0".join(left_out).encode("utf-8"))
        if ci.returncode in (0, 1):
            ignored = {p for p in ci.stdout.decode("utf-8", errors="replace").split("\0") if p}
            left_out = [p for p in left_out if p not in ignored]
    probe["left_out"] = left_out
    # 검토자가 임시 폴더를 많이 남기면 인자로는 명령 길이를 넘는다
    paths = "\0".join([".", *(f":(exclude,literal){d}" for d in probe["left_out"])])
    add = _probe_git(work, "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul", stdin=paths.encode("utf-8"))
    names = _probe_git(work, "-c", "core.quotepath=false", "diff", "--cached", "--name-only", "-z", sha)
    diff = _probe_git(work, "diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", sha)
    for r in (add, names, diff):
        if r.returncode != 0:
            return None, r.stderr.decode("utf-8", errors="replace").strip()[-300:]
    files = [n for n in names.stdout.decode("utf-8", errors="replace").split("\0") if n]
    if files:
        patch.write_bytes(diff.stdout)
    return files, None


_PROBE_CLEAN = """import os, shutil, stat, sys

def retry(fn, path, _exc):  # 읽기 전용 git 객체. 못 지우는 것은 건너뛰고 나머지를 지운다
    try:
        os.chmod(path, stat.S_IWRITE)
        fn(path)
    except OSError:
        pass

for name in sys.argv[1:]:
    shutil.rmtree(name, onerror=retry)
"""


def remove_probe(base: Path, codex_bin: str = "") -> bool:
    """make_probe 가 만든 임시 폴더만 지운다. Windows 샌드박스 사용자만 지울 수 있는 폴더가 남으면 그 사용자로 한 번 더 지운다."""
    clean = [sys.executable, "-B", "-c", _PROBE_CLEAN, str(base)]
    subprocess.run(clean, stdin=subprocess.DEVNULL, capture_output=True)
    if base.exists():
        _as_sandbox_user(base, codex_bin, _PROBE_CLEAN, "tmp", "work")
        subprocess.run(clean, stdin=subprocess.DEVNULL, capture_output=True)
    return not base.exists()


def build_cmd(args: argparse.Namespace, prompt: str, out: Path, log: Path) -> list[str]:
    exe = [sys.executable, args.bin] if args.bin.endswith(".py") else [args.bin]
    if args.agent == "codex":
        probe = getattr(args, "probe", False)
        cmd = [*exe, "exec", "-s", "workspace-write" if probe else "read-only"]
        if probe:  # 사용자 설정이 넓혀 둔 쓰기 폴더 · 네트워크를 이어받지 않는다
            cmd += ["-c", "sandbox_workspace_write.network_access=false", "-c", "sandbox_workspace_write.writable_roots=[]"]
        if args.model:  # 비었으면 도구 기본 모델 (WO-H242)
            cmd += ["-m", args.model]
        cmd += ["-C", str(args.cwd), "-o", str(out)]
        if not _has_git_marker(Path(args.cwd)):
            cmd.append("--skip-git-repo-check")
        codex_effort = args.effort or "medium"
        # 따옴표 없이: codex 는 TOML 로 못 읽으면 문자열로 받는다. .cmd 경유에서 따옴표 이스케이프가 깨지지 않게
        cmd += ["-c", f"model_reasoning_effort={codex_effort}"]
        return cmd + ["-"]  # 프롬프트는 stdin(프롬프트 파일)으로
    if args.agent == "claude":
        probe = getattr(args, "probe", False)
        tools = "Read,Grep,Glob,Edit,Write,Bash" if probe else "Read,Grep,Glob"
        # 고치기는 사본 안에서만, 명령은 사본 밖에 둔 실행기 하나만 (실행기가 샌드박스로 감싼다)
        allowed = "Read,Grep,Glob,Edit(./**),Write(./**),Bash(python ../run.py *)" if probe else "Read,Grep,Glob"
        disallowed = [
            *([] if probe else ["Bash", "Edit", "Write"]),
            "NotebookEdit",
            *(f"Read({p.strip()})" for p in getattr(args, "deny_read", []) if p.strip()),
        ]
        cmd = [
            *exe,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            *(["--model", args.model] if args.model else []),  # 비었으면 지금 세션 모델 (WO-H242)
            "--permission-mode",
            "dontAsk",
            "--tools",
            tools,
            "--allowedTools",
            allowed,
            "--disallowedTools",
            ",".join(disallowed),
            "--no-session-persistence",
        ]
        if args.effort:
            cmd += ["--effort", args.effort]
        return cmd  # 프롬프트는 닫힌 stdin 으로 전달
    probing = getattr(args, "probe", False)
    cmd = [*exe, "-p", (AGY_PROBE_PREAMBLE if probing else AGY_PREAMBLE) + prompt, *(["--mode", "accept-edits"] if probing else []), *(["--model", args.model] if args.model else []),
           "--print-timeout", print_timeout(args.cap_seconds), "--log-file", str(log)]
    if args.effort:
        cmd += ["--effort", args.effort]
    return cmd


_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from proc_tree import kill_tree, popen_group_kwargs  # noqa: E402


def last_line(path: Path, pattern: re.Pattern | None = None) -> str | None:
    if not path.is_file():
        return None
    lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    if pattern is not None:
        lines = [ln for ln in lines if pattern.search(ln)]
    return lines[-1][:300] if lines else None


_S9_HEADING_RE = re.compile(
    r"^\s*#{1,3}\s*[^\n]*(?<![A-Za-z0-9_])S9(?![A-Za-z0-9_])",
    re.IGNORECASE | re.MULTILINE,
)
_NON_S9_HEADING_RE = re.compile(
    r"^\s*#{1,3}\s*[^\n]*(?:(?<![A-Za-z0-9_])S[1-5](?![A-Za-z0-9_])[^\n]*검토|(?:명세|테스트|시험)\s*검토(?:\s*지시)?)",
    re.IGNORECASE | re.MULTILINE,
)


_S9_NO_PASS_RULE = (
    "표에 실린 테스트 중 하나라도 근거를 확인하지 못했거나 인용이 무관하면 "
    "`확인 필요` 또는 `수정` 으로 지적하고 `판정: PASS` 를 내지 마세요(`판정: REVISE`)."
)


def load_s9_exception_section(
    cwd: Path,
    explicit_report: str = "",
    prompt_text: str = "",
    deny_read: list[str] | None = None,
    *,
    scope: str | None = None,
    collect_meta: dict | None = None,
    only_tests: list[str] | None = None,
) -> tuple[str, str | None]:
    """게이트 보고서에 예외 사유(비변이 근거) 입장 테스트가 있으면 S9 검토 입력 절을 생성한다 (WO-H206 2-A 추가 2 · 맹검 r2 R2-03 · WO-H210 r2 R2-F02)."""
    only_keys: list[tuple[str, str]] = []
    if only_tests:
        for raw in only_tests:
            orig = str(raw).strip()
            if not orig:
                return "", f"사전 검사 실패: --s9-only-test 값이 비어 있다: {raw!r}"
            only_keys.append((orig, _norm_nodeid_base_simple(orig)))
    only_norm_set = {k for _, k in only_keys}
    only_missing_prefix = "사전 검사 실패: --s9-only-test 로 지정한 테스트를 게이트 보고서 S9 목록에서 찾을 수 없다: "
    if scope == "tests" or (
        prompt_text
        and not _S9_HEADING_RE.search(prompt_text)
        and _NON_S9_HEADING_RE.search(prompt_text)
    ):
        if only_keys:
            return "", only_missing_prefix + ", ".join(orig for orig, _ in only_keys)
        return "", None
    deny_list = list(deny_read or [])
    candidates: list[Path] = []
    if explicit_report:
        rp = Path(explicit_report)
        if not rp.is_file():
            return "", f"사전 검사 실패: --gate-report 파일을 찾을 수 없다: {rp}"
        if _path_matches_deny_read(rp, cwd, deny_list):
            return "", f"사전 검사 실패: --gate-report 파일이 --deny-read 제외 패턴과 충돌한다: {rp}"
        candidates.append(rp)
    else:
        for rel in ("reports/gate_report.json", "gate_report.json"):
            if _matches_deny_read(rel, deny_list, cwd=cwd):
                continue
            cand = cwd / rel
            if cand.is_file() and not _path_matches_deny_read(cand, cwd, deny_list):
                candidates.append(cand)
                break
    if not candidates:
        if only_keys:
            return "", only_missing_prefix + ", ".join(orig for orig, _ in only_keys)
        return "", None
    target = candidates[0]
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        if explicit_report:
            return "", f"사전 검사 실패: --gate-report JSON 파싱 실패 ({target}): {exc}"
        if only_keys:
            return "", only_missing_prefix + ", ".join(orig for orig, _ in only_keys)
        return "", None
    if not isinstance(doc, dict):
        if only_keys:
            return "", only_missing_prefix + ", ".join(orig for orig, _ in only_keys)
        return "", None
    if not explicit_report and doc.get("role") not in (None, "", "implementer"):
        if only_keys:
            return "", only_missing_prefix + ", ".join(orig for orig, _ in only_keys)
        return "", None
    ev = doc.get("evidence") if isinstance(doc.get("evidence"), dict) else None
    gate_target_sha = _norm_hex40(ev.get("target_sha")) if ev is not None else None
    raw_dirty = ev.get("dirty") if ev is not None else None
    gate_dirty = raw_dirty if isinstance(raw_dirty, bool) else None
    items: list[dict] = []
    s9_top = doc.get("s9_review_input")
    if isinstance(s9_top, dict) and isinstance(s9_top.get("exception_admitted_tests"), list):
        items = [x for x in s9_top["exception_admitted_tests"] if isinstance(x, dict)]
    if not items:
        for g in doc.get("gates", []) if isinstance(doc.get("gates"), list) else []:
            if isinstance(g, dict) and isinstance(g.get("admission"), dict):
                exc = g["admission"].get("exception_admitted")
                if isinstance(exc, list) and exc:
                    items = [x for x in exc if isinstance(x, dict)]
                    break
    if not items:
        gates = doc.get("gates") if isinstance(doc.get("gates"), list) else []
        ran_g6 = any(
            isinstance(g, dict)
            and (g.get("id") == "G6" or isinstance(g.get("mutation"), dict))
            and (not (g.get("passed") is None and g.get("skipped") is True) or isinstance(g.get("admission"), dict))
            for g in gates
        )
        skipped_g6 = any(
            isinstance(g, dict)
            and (g.get("id") == "G6" or isinstance(g.get("mutation"), dict))
            and g.get("passed") is None
            and g.get("skipped") is True
            for g in gates
        )
        pre_items: list[dict] = []
        adm_base = ""
        s9_mode = "g6_skipped" if (not ran_g6 and skipped_g6) else "pre_g6"
        if not ran_g6:
            if isinstance(s9_top, dict) and isinstance(s9_top.get("new_tests"), list) and s9_top["new_tests"]:
                pre_items = [x for x in s9_top["new_tests"] if isinstance(x, dict)]
                adm_base = str(s9_top.get("admission_base") or "")
            if not pre_items:
                for g in gates:
                    if not isinstance(g, dict):
                        continue
                    adm = g.get("admission")
                    if not isinstance(adm, dict):
                        continue
                    if adm.get("stage") == "GT" or g.get("id") == "GT":
                        raw_new = adm.get("new_tests")
                        if isinstance(raw_new, list) and raw_new:
                            pre_items = [x for x in raw_new if isinstance(x, dict)]
                            adm_base = str(adm.get("base_sha") or "")
                            break
        if pre_items:
            if only_keys:
                pre_items = [
                    it for it in pre_items
                    if _norm_nodeid_base_simple(str(it.get("test") or "")) in only_norm_set
                ]
                matched_norms = {_norm_nodeid_base_simple(str(it.get("test") or "")) for it in pre_items}
                missing_only = [orig for orig, norm_k in only_keys if norm_k not in matched_norms]
                if missing_only:
                    return "", f"사전 검사 실패: --s9-only-test 항목을 게이트 보고서 S9 목록에서 찾을 수 없다: {', '.join(missing_only)}"
            if collect_meta is not None:
                collect_meta.update({
                    "mode": s9_mode,
                    "tests": [str(it.get("test") or "").strip() for it in pre_items if str(it.get("test") or "").strip()],
                    "gate_target_sha": gate_target_sha,
                    "gate_dirty": gate_dirty,
                })
            short_base = adm_base.strip()[:10] if adm_base.strip() else ""
            base_note = f" (기준 커밋 `{short_base}`)" if short_base else ""
            if s9_mode == "g6_skipped":
                header = "## S9 검토 필수 확인 — 신규 테스트 · 인용 근거 (G6 변이 검사 안 함)"
                intro = f"변이 검사(G6)를 건너뛴 일감의 구현 검토 입력입니다. 잠금 전 기준{base_note} 대비 새 테스트 전부와 각 테스트가 인용한 근거입니다."
            else:
                header = "## S9 검토 필수 확인 — 앞당긴 검토 신규 테스트 · 인용 근거 (G6 전)"
                intro = f"G6 변이 검사 전 앞당긴 구현 검토 입력입니다. 잠금 전 기준{base_note} 대비 새 테스트 전부와 각 테스트가 인용한 근거입니다."
            lines = [
                header,
                "",
                intro,
                "S9 독립 품질 검토자는 각 테스트의 검증 내용과 인용 근거(`FR-` · `INV-` · `INC-#` · `D-##` · `DEF-##` · `spec.md` 경계 표)의 실질적 관련성을 확인하고, 무관한 ID 차용 우회이면 `수정` 이상으로 지적하세요.",
                _S9_NO_PASS_RULE,
                "",
                "| 테스트 | 추적 ID | 선언 근거 | 실재 확인된 문서 근거 | 작성자 설명 |",
                "|:---|:---|:---|:---|:---|",
            ]
            for it in pre_items:
                tname = str(it.get("test") or "").replace("|", "\\|").replace("\n", " ")
                ids_s = ", ".join(str(x) for x in (it.get("ids") or [])) or "-"
                raw_basis = it.get("basis")
                basis_s = str(raw_basis).strip().replace("|", "\\|").replace("\n", " ") if raw_basis is not None and str(raw_basis).strip() else "-"
                anchors_s = ", ".join(str(x) for x in (it.get("anchors") or [])) or "-"
                anchors_s = anchors_s.replace("|", "\\|").replace("\n", " ")
                detail_s = str(it.get("basis_detail") or "").replace("|", "\\|").replace("\n", " ")
                lines.append(f"| `{tname}` | `{ids_s}` | `{basis_s}` | `{anchors_s}` | {detail_s} |")
            return "\n".join(lines) + "\n", None
        if only_keys:
            return "", only_missing_prefix + ", ".join(orig for orig, _ in only_keys)
        return "", None
    if only_keys:
        items = [
            it for it in items
            if _norm_nodeid_base_simple(str(it.get("test") or "")) in only_norm_set
        ]
        matched_norms = {_norm_nodeid_base_simple(str(it.get("test") or "")) for it in items}
        missing_only = [orig for orig, norm_k in only_keys if norm_k not in matched_norms]
        if missing_only:
            return "", f"사전 검사 실패: --s9-only-test 항목을 게이트 보고서 S9 목록에서 찾을 수 없다: {', '.join(missing_only)}"
    if collect_meta is not None:
        collect_meta.update({
            "mode": "post_g6",
            "tests": [str(it.get("test") or "").strip() for it in items if str(it.get("test") or "").strip()],
            "gate_target_sha": gate_target_sha,
            "gate_dirty": gate_dirty,
        })
    lines = [
        "## S9 검토 필수 확인 — 예외 사유(비변이 근거) 입장 테스트",
        "",
        "아래 신규 테스트는 신규 검출 변이 0개 상태에서 문서 인용 예외 사유(`repro` · `boundary` · `independent`)로 게이트 입장을 통과했습니다.",
        "게이트는 인용된 문서 항목(`INC-#` · `D-##` · `DEF-##` · `spec.md` 경계 표)의 실제 존재 여부만 확인했으므로, S9 독립 품질 검토자는 각 테스트의 검증 내용과 인용 항목의 실질적 관련성(무관한 ID 차용 우회가 아닌지)을 판단하고 무관한 차용이면 `수정` 이상으로 지적하세요.",
        _S9_NO_PASS_RULE,
        "",
        "| 테스트 | 추적 ID | 예외 사유 | 실재 확인된 문서 근거 | 작성자 설명 |",
        "|:---|:---|:---|:---|:---|",
    ]
    for it in items:
        tname = str(it.get("test") or "")
        ids_s = ", ".join(str(x) for x in (it.get("ids") or [])) or "-"
        basis_s = str(it.get("basis") or "")
        anchors_s = ", ".join(str(x) for x in (it.get("anchors") or [])) or "-"
        detail_s = str(it.get("basis_detail") or "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| `{tname}` | `{ids_s}` | `{basis_s}` | `{anchors_s}` | {detail_s} |")
    return "\n".join(lines) + "\n", None


def _glob_to_regex(pat: str, *, ignore_case: bool = False) -> re.Pattern[str]:
    out = ["^"]
    i, n = 0, len(pat)
    while i < n:
        if pat[i : i + 3] == "**/":
            out.append("(?:.+/)?")
            i += 3
        elif pat[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out), re.IGNORECASE if ignore_case else 0)


def _matches_deny_read(rel_path: str, deny_patterns: list[str], cwd: Path | None = None) -> bool:
    if not deny_patterns:
        return False
    ignore_case = os.name == "nt" or sys.platform == "darwin"
    rel = rel_path.strip().replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    rel = rel.lstrip("/")
    rel_cmp = rel.lower() if ignore_case else rel
    base_name = rel.rsplit("/", 1)[-1]
    cand_fp = (cwd / rel) if (cwd is not None and rel) else None
    cand_exists = False
    if cand_fp is not None:
        try:
            cand_exists = cand_fp.exists()
        except OSError:
            cand_exists = False

    for raw_p in deny_patterns:
        pat = raw_p.strip().replace("\\", "/")
        if pat.startswith("Read(") and pat.endswith(")"):
            pat = pat[5:-1].strip()
        while pat.startswith("./"):
            pat = pat[2:]
        pat = pat.lstrip("/")
        if not pat:
            continue
        pat_cmp = pat.lower() if ignore_case else pat
        if pat.endswith("/"):
            prefix = pat_cmp.rstrip("/")
            if rel_cmp == prefix or rel_cmp.startswith(prefix + "/"):
                return True
            continue
        if rel_cmp == pat_cmp or rel_cmp.startswith(pat_cmp + "/"):
            return True
        rx = _glob_to_regex(pat, ignore_case=ignore_case)
        if rx.match(rel) or ("/" not in pat and rx.match(base_name)):
            return True
        if cand_exists and cwd is not None and not any(ch in pat for ch in ("*", "?", "[")):
            pat_fp = cwd / pat
            try:
                if pat_fp.exists() and os.path.samefile(cand_fp, pat_fp):  # type: ignore[arg-type]
                    return True
            except OSError:
                pass
    return False


def _path_matches_deny_read(target: Path, cwd: Path, deny_patterns: list[str]) -> bool:
    if not deny_patterns:
        return False
    try:
        res_t = target.resolve()
        res_c = cwd.resolve()
        if res_t.is_relative_to(res_c):
            rel = res_t.relative_to(res_c).as_posix()
            if _matches_deny_read(rel, deny_patterns, cwd=cwd):
                return True
    except OSError:
        pass
    return _matches_deny_read(target.as_posix(), deny_patterns, cwd=cwd) or _matches_deny_read(target.name, deny_patterns, cwd=cwd)


def _iter_toplevel_defs(tree: ast.Module):
    """모듈 최상위(최상위 if/try 분기 포함)에 정의된 함수·클래스 이름과 (시작 줄, 끝 줄)만 반환한다 (클래스 메서드·중첩 함수 배제, R3-F02)."""
    def _walk_top(stmts: list[ast.stmt]):
        for st_node in stmts:
            if isinstance(st_node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                dec_lines = [d.lineno for d in st_node.decorator_list if getattr(d, "lineno", None)]
                start_ln = min([st_node.lineno, *dec_lines])
                end_ln = getattr(st_node, "end_lineno", None) or st_node.lineno
                yield st_node.name, int(start_ln), int(end_ln)
            elif isinstance(st_node, (ast.If, ast.Try)):
                for attr in ("body", "orelse", "handlers", "finalbody"):
                    sub = getattr(st_node, attr, None)
                    if isinstance(sub, list):
                        for item in sub:
                            if isinstance(item, ast.ExceptHandler):
                                yield from _walk_top(item.body)
                            elif isinstance(item, ast.stmt):
                                yield from _walk_top([item])

    yield from _walk_top(tree.body)


def _scan_py_symbol_lines(src: str, wanted_syms: set[str]) -> dict[str, list[int]]:
    """파이썬 소스에서 주석을 제외하고 wanted_syms 가 식별자 토큰 또는 동일 문자열 리터럴 토큰으로 등장하는 줄 번호를 반환한다 (WO-H210 1-2 단순화)."""
    if not wanted_syms or not any(s in src for s in wanted_syms):
        return {}
    hits: dict[str, set[int]] = {}
    last_ln = 0
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            last_ln = max(last_ln, tok.end[0])
            if tok.type == tokenize.NAME and tok.string in wanted_syms:
                hits.setdefault(tok.string, set()).add(tok.start[0])
            elif tok.type == tokenize.STRING and any(s in tok.string for s in wanted_syms):
                prefix = tok.string.split("'", 1)[0].split('"', 1)[0].lower()
                if "f" in prefix:
                    try:
                        for fv in ast.walk(ast.parse(tok.string, mode="eval")):
                            if not isinstance(fv, ast.FormattedValue):
                                continue
                            for sub in ast.walk(fv):
                                ln_off = max(0, int(getattr(sub, "lineno", 1) or 1) - 1)
                                if isinstance(sub, ast.Name) and sub.id in wanted_syms:
                                    hits.setdefault(sub.id, set()).add(tok.start[0] + ln_off)
                                elif isinstance(sub, ast.Attribute) and sub.attr in wanted_syms:
                                    hits.setdefault(sub.attr, set()).add(tok.start[0] + ln_off)
                                elif isinstance(sub, ast.Constant) and isinstance(sub.value, str) and sub.value in wanted_syms:
                                    hits.setdefault(sub.value, set()).add(tok.start[0] + ln_off)
                    except SyntaxError:
                        pass
                else:
                    try:
                        val = ast.literal_eval(tok.string)
                    except Exception:
                        val = None
                    if isinstance(val, str) and val in wanted_syms:
                        hits.setdefault(val, set()).add(tok.start[0])
    except (tokenize.TokenError, IndentationError, SyntaxError):
        for idx, raw_ln in enumerate(src.splitlines(), 1):
            if idx >= max(1, last_ln):
                code_part = raw_ln.split("#", 1)[0]
                for ident in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", code_part):
                    if ident in wanted_syms:
                        hits.setdefault(ident, set()).add(idx)
    return {k: sorted(v) for k, v in hits.items()}


def _normalize_opened_path(raw_path: str, cwd: Path) -> str:
    p = Path(raw_path)
    target = p if p.is_absolute() else (cwd / p)
    try:
        res = target.resolve()
        cwd_res = cwd.resolve()
        if res.is_relative_to(cwd_res):
            return res.relative_to(cwd_res).as_posix()
    except OSError:
        pass
    return p.as_posix()


def parse_claude_output(raw_text: str, cwd: Path) -> tuple[dict | None, dict | None, bool]:
    """claude 출력을 해석한다. 한 덩어리 JSON(옛 형식)과 stream-json(JSONL)을 모두 지원한다.
    반환: (result_payload, depth_metrics_or_none, parse_error)."""
    stripped = raw_text.strip()
    if not stripped:
        return None, None, False
    try:
        whole = json.loads(stripped)
    except json.JSONDecodeError:
        whole = None
    else:
        if isinstance(whole, dict) and (whole.get("type") == "result" or "result" in whole):
            return whole, None, False
        return None, None, True

    read_calls = 0
    opened_files: list[str] = []
    seen_opened: set[str] = set()
    last_result: dict | None = None
    fallback_sid: str | None = None
    ignore_case = os.name == "nt"

    for line in raw_text.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            ev = json.loads(s)
        except json.JSONDecodeError:
            return None, None, True
        if not isinstance(ev, dict):
            return None, None, True
        sid = ev.get("session_id")
        if isinstance(sid, str) and sid.strip():
            fallback_sid = sid.strip()
        ev_type = ev.get("type")
        if ev_type == "result":
            last_result = ev
        elif ev_type == "assistant":
            msg = ev.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, list):
                for item in content:
                    if not isinstance(item, dict) or item.get("type") != "tool_use":
                        continue
                    tname = item.get("name")
                    if tname in ("Read", "Grep", "Glob"):
                        read_calls += 1
                    if tname == "Read":
                        inp = item.get("input")
                        fp = inp.get("file_path") if isinstance(inp, dict) else None
                        if isinstance(fp, str) and fp.strip():
                            rel = _normalize_opened_path(fp.strip(), cwd)
                            key = rel.lower() if ignore_case else rel
                            if key not in seen_opened:
                                seen_opened.add(key)
                                opened_files.append(rel)

    if last_result is None:
        return ({"session_id": fallback_sid} if fallback_sid else None), None, True
    if not (isinstance(last_result.get("session_id"), str) and last_result["session_id"].strip()) and fallback_sid:
        last_result = {**last_result, "session_id": fallback_sid}
    return last_result, {"read_calls": read_calls, "opened_files": opened_files}, False


def build_diff_context_section(
    cwd: Path,
    diff_base: str,
    deny_read: list[str] | None = None,
    *,
    collect_meta: dict | None = None,
) -> tuple[str, str | None]:
    """--diff-base 지정 시 변경 파일 · 변경 Python 최상위 심볼명 등장 참고 색인 · 크기 상한 diff 를 결정론적으로 추출한다 (WO-H210 1-2)."""
    rev = (diff_base or "").strip()
    if not rev:
        return "", None
    if rev.startswith("-"):
        return "", f"인자 오류: --diff-base 값이 올바르지 않다: {diff_base}"
    deny_list = list(deny_read or [])

    def _git(*gargs: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        io_kw: dict = {"input": stdin_text} if stdin_text is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run(
            ["git", "--no-optional-locks", "--literal-pathspecs", "-c", "core.quotepath=false", *gargs],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            **io_kw,
        )

    r_base = _git("rev-parse", "--verify", f"{rev}^{{commit}}")
    if r_base.returncode != 0 or not r_base.stdout.strip():
        return "", f"사전 검사 실패: --diff-base 기준 커밋을 찾을 수 없다: {rev}"
    base_sha = r_base.stdout.strip()
    r_head = _git("rev-parse", "--verify", "HEAD^{commit}")
    if r_head.returncode != 0 or not r_head.stdout.strip():
        return "", "사전 검사 실패: HEAD 커밋을 찾을 수 없다"
    head_sha = r_head.stdout.strip()

    r_stat_z = _git("diff", "--no-color", "--no-ext-diff", "--name-status", "-M", "-z", f"{base_sha}..{head_sha}")
    if r_stat_z.returncode != 0:
        return "", f"사전 검사 실패: git diff 실행 실패 ({base_sha[:10]}..{head_sha[:10]})"

    toks = r_stat_z.stdout.split("\0")
    stat_lines: list[str] = []
    allowed_units: list[tuple[str, ...]] = []
    seen_allowed: set[str] = set()
    ti = 0
    while ti < len(toks):
        st = toks[ti]
        if not st:
            ti += 1
            continue
        if st.startswith(("R", "C")) and ti + 2 < len(toks):
            old_p, new_p = toks[ti + 1], toks[ti + 2]
            ti += 3
            if _matches_deny_read(old_p, deny_list, cwd=cwd) or _matches_deny_read(new_p, deny_list, cwd=cwd):
                continue
            stat_lines.append(f"{st}\t{old_p}\t{new_p}")
            unit = tuple(p for p in (old_p, new_p) if p and p not in seen_allowed)
            if unit:
                seen_allowed.update(unit)
                allowed_units.append(unit)
        elif ti + 1 < len(toks):
            one_p = toks[ti + 1]
            ti += 2
            if _matches_deny_read(one_p, deny_list, cwd=cwd):
                continue
            stat_lines.append(f"{st}\t{one_p}")
            if one_p and one_p not in seen_allowed:
                seen_allowed.add(one_p)
                allowed_units.append((one_p,))
        else:
            break

    if stat_lines:
        diff_args = [
            "diff",
            "--no-color",
            "--no-ext-diff",
            "-M",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--unified=3",
            f"{base_sha}..{head_sha}",
        ]
        if deny_list:
            # Windows 명령줄 길이 한도(32767자, WinError 206) 아래로 경로 묶음을 분할해 Git 이 직접 허용 경로만 diff 하게 한다 (R2-F05 · R3-F01)
            batches: list[list[str]] = []
            cur_batch: list[str] = []
            cur_chars = 0
            for unit in allowed_units:
                u_chars = sum(len(p) + 3 for p in unit)
                if cur_batch and cur_chars + u_chars > 12000:
                    batches.append(cur_batch)
                    cur_batch = []
                    cur_chars = 0
                cur_batch.extend(unit)
                cur_chars += u_chars
            if cur_batch:
                batches.append(cur_batch)
            diff_parts: list[str] = []
            for b_paths in batches:
                r_diff = _git(*diff_args, "--", *b_paths)
                if r_diff.returncode != 0:
                    return "", f"사전 검사 실패: git diff 실행 실패 ({base_sha[:10]}..{head_sha[:10]})"
                diff_parts.append(r_diff.stdout)
            diff_text = "".join(diff_parts)
        else:
            r_diff = _git(*diff_args)
            if r_diff.returncode != 0:
                return "", f"사전 검사 실패: git diff 실행 실패 ({base_sha[:10]}..{head_sha[:10]})"
            diff_text = r_diff.stdout
    else:
        diff_text = ""

    # diff 의 hunk 줄 번호와 base/HEAD AST 최상위 선언 범위를 대조해 실제로 변경된 모듈 최상위 함수·클래스 심볼만 수집한다
    py_changes: dict[tuple[str, str], tuple[set[int], set[int], list[str]]] = {}
    cur_old_py = ""
    cur_new_py = ""
    cur_pair: tuple[str, str] | None = None
    old_ln = 0
    new_ln = 0
    in_hunk = False
    for ln in diff_text.splitlines():
        if ln.startswith("diff --git "):
            cur_old_py = ""
            cur_new_py = ""
            cur_pair = None
            in_hunk = False
            continue
        if not in_hunk and ln.startswith("--- "):
            raw_old = ln[4:]
            cand_old = raw_old[2:] if raw_old.startswith("a/") else ""
            cur_old_py = cand_old if (cand_old.endswith(".py") and not _matches_deny_read(cand_old, deny_list, cwd=cwd)) else ""
            continue
        if not in_hunk and ln.startswith("+++ "):
            raw_new = ln[4:]
            cand_new = raw_new[2:] if raw_new.startswith("b/") else ""
            cur_new_py = cand_new if (cand_new.endswith(".py") and not _matches_deny_read(cand_new, deny_list, cwd=cwd)) else ""
            cur_pair = (cur_old_py, cur_new_py) if (cur_old_py or cur_new_py) else None
            if cur_pair is not None:
                py_changes.setdefault(cur_pair, (set(), set(), []))
            continue
        if cur_pair is None:
            continue
        mh = HUNK_RANGE_RE.match(ln)
        if mh:
            old_ln = int(mh.group(1))
            new_ln = int(mh.group(3))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        del_set, add_set, raw_ops = py_changes[cur_pair]
        if ln.startswith("-"):
            del_set.add(old_ln)
            raw_ops.append(ln)
            old_ln += 1
        elif ln.startswith("+"):
            add_set.add(new_ln)
            raw_ops.append(ln)
            old_ln += 0
            new_ln += 1
        elif ln.startswith(" "):
            old_ln += 1
            new_ln += 1

    def _load_commit_ast(commit_sha: str, rel_py: str) -> ast.Module | None:
        if not rel_py:
            return None
        r_show = _git("show", f"{commit_sha}:{rel_py}")
        if r_show.returncode != 0:
            return None
        try:
            parsed = ast.parse(r_show.stdout, filename=rel_py)
            return parsed if isinstance(parsed, ast.Module) else None
        except (SyntaxError, ValueError):
            return None

    sym_defs: dict[str, set[str]] = {}

    def _record_sym(sym_name: str, files_for_sym: set[str]) -> None:
        if sym_name.startswith("__") and sym_name.endswith("__"):
            return
        if sym_name not in sym_defs and len(sym_defs) >= 25:
            return
        sym_defs.setdefault(sym_name, set()).update(files_for_sym)

    for (old_py, new_py), (del_lines, add_lines, raw_ops) in py_changes.items():
        def_set = {p for p in (new_py, old_py) if p}
        if not def_set:
            continue
        if old_py and del_lines:
            old_tree = _load_commit_ast(base_sha, old_py)
            if old_tree is not None:
                for s_name, s_start, s_end in _iter_toplevel_defs(old_tree):
                    if any(s_start <= dl <= s_end for dl in del_lines):
                        _record_sym(s_name, def_set)
            else:
                for raw_ln in raw_ops:
                    if raw_ln.startswith("-"):
                        md = PY_TOP_DEF_RE.match(raw_ln)
                        if md:
                            _record_sym(md.group(2), def_set)
        if new_py and add_lines:
            new_tree = _load_commit_ast(head_sha, new_py)
            if new_tree is not None:
                for s_name, s_start, s_end in _iter_toplevel_defs(new_tree):
                    if any(s_start <= al <= s_end for al in add_lines):
                        _record_sym(s_name, def_set)
            else:
                for raw_ln in raw_ops:
                    if raw_ln.startswith("+"):
                        md = PY_TOP_DEF_RE.match(raw_ln)
                        if md:
                            _record_sym(md.group(2), def_set)

    caller_lines: list[str] = []
    index_files: set[str] = set()
    if sym_defs:
        r_ls = _git("ls-files", "-z")
        py_files = sorted(
            f for f in (r_ls.stdout.split("\0") if r_ls.returncode == 0 else [])
            if f.endswith(".py") and not _matches_deny_read(f, deny_list, cwd=cwd)
        )
        wanted_syms = set(sym_defs)
        per_file_hits: dict[str, dict[str, list[int]]] = {}
        for rel_f in py_files:
            fp = cwd / rel_f
            if fp.is_file():
                try:
                    src = fp.read_text(encoding="utf-8-sig", errors="replace")
                except OSError:
                    continue
                scanned = _scan_py_symbol_lines(src, wanted_syms)
                if scanned:
                    per_file_hits[rel_f] = scanned
        for sym, def_files in sym_defs.items():
            ext_refs: list[str] = []
            for rel_f, f_hits in per_file_hits.items():
                if rel_f in def_files:
                    continue
                lns = f_hits.get(sym, ())
                if lns and rel_f not in seen_allowed:
                    index_files.add(rel_f)
                for ln_no in lns:
                    ext_refs.append(f"{rel_f}:{ln_no}")
            defs_s = ", ".join(sorted(def_files))
            if ext_refs:
                shown = ", ".join(f"`{r}`" for r in ext_refs[:8])
                more = f" 외 {len(ext_refs) - 8}곳" if len(ext_refs) > 8 else ""
                caller_lines.append(f"- `{sym}` (정의: `{defs_s}`) → 외부 등장 {len(ext_refs)}곳(동명 포함): {shown}{more}")
            else:
                caller_lines.append(f"- `{sym}` (정의: `{defs_s}`) → 외부 등장 0곳")

    if collect_meta is not None:
        collect_meta["changed_files"] = set(seen_allowed)
        collect_meta["index_files"] = index_files
        collect_meta["raw_diff"] = diff_text

    truncated_note = ""
    diff_body = diff_text
    if len(diff_body) > DIFF_CONTEXT_MAX_CHARS:
        diff_body = diff_body[:DIFF_CONTEXT_MAX_CHARS].rstrip()
        truncated_note = f"\n... (diff 일부 생략: 전체 {len(diff_text)}자 중 앞 {DIFF_CONTEXT_MAX_CHARS}자만 첨부 — 나머지는 필요한 파일만 직접 열람)"

    shown_stats = stat_lines[:80]
    more_stats = [f"... 외 {len(stat_lines) - 80}개 파일 생략"] if len(stat_lines) > 80 else []
    sec = [
        f"## 자동 추출 변경·심볼 요약 (`{base_sha[:10]}..{head_sha[:10]}`)",
        "",
        "아래 변경 파일·심볼명 등장 색인·diff 는 스크립트가 저장소에서 결정적으로 추출한 요약이다. "
        "심볼 색인은 주석을 제외한 동명·문자열 리터럴 참고 위치이므로 실제 호출 여부와 영향 경로는 해당 파일을 직접 열람해 확인하라(전체 셀프테스트 재실행 불필요).",
        "",
        "### 변경 파일",
        *(f"- `{ln}`" for ln in ((shown_stats + more_stats) or ["(변경 파일 없음)"])),
    ]
    if caller_lines:
        sec.extend(["", "### 변경 심볼명 등장 위치 색인 (동명 · 문자열 참조 포함 참고용)", *caller_lines])
    sec.extend(["", "### Unified Diff", "```diff", diff_body.rstrip() + truncated_note, "```", ""])
    return "\n".join(sec) + "\n", None


_FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
_PROMPT_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\-])"
    r"((?:specs|tests|src|work_orders|docs|config|harness|adapters)/"
    r"[^\s`\"'()\[\]{},;:|]+)"
)
_GLOB_CHARS = frozenset("*?[")


def find_missing_prompt_paths(prompt: str, cwd: Path) -> list[str]:
    """사용자 프롬프트(코드 블록 · <placeholder> · reports/review/ 제외)의 저장소 상대 경로 중 없는 것을 찾는다."""
    stripped = _FENCE_RE.sub("", prompt)
    seen: set[str] = set()
    missing: list[str] = []
    for m in _PROMPT_PATH_RE.finditer(stripped):
        raw_cand = m.group(1)
        if raw_cand.endswith("...") or raw_cand.endswith("…"):
            continue
        cand = raw_cand.rstrip(".·…")
        if not cand or cand in seen:
            continue
        if "<" in cand or ">" in cand:
            continue
        if cand.startswith("reports/review/"):
            continue
        seen.add(cand)
        if any(ch in cand for ch in _GLOB_CHARS):
            matches = glob.glob(cand, root_dir=cwd, recursive=True)
            if not matches:
                missing.append(cand)
        else:
            rel_path = cand.rstrip("/")
            if not (cwd / rel_path).exists():
                missing.append(cand)
    return missing


def archive_sent_prompt(archive_dir_str: str, sent_prompt_bytes: bytes, out: Path, cwd: Path) -> dict | None:
    """보낸 지시 전문을 지정 폴더에 보관한다 (WO-H212). 실패해도 경고만 남기고 실행은 계속한다."""
    if not archive_dir_str or not archive_dir_str.strip():
        print("안내: --archive-prompt 를 지정하지 않아 보낸 지시 전문을 별도 폴더에 보관하지 않는다.", file=sys.stderr)
        return None
    raw_dir = Path(archive_dir_str)
    fallback_dest = str(raw_dir / (out.name + ".prompt.md"))
    try:
        arch_dir = raw_dir.resolve()
        dest = arch_dir / (out.name + ".prompt.md")
    except OSError as e:
        err_msg = f"{e.__class__.__name__}: {e}"
        print(f"경고: 보관 폴더 경로를 해석할 수 없다: {archive_dir_str} ({err_msg})", file=sys.stderr)
        return {"path": fallback_dest, "saved": False, "error": err_msg}
    try:
        arch_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        err_msg = f"{e.__class__.__name__}: {e}"
        print(f"경고: 보관 폴더를 만들 수 없다: {arch_dir} ({err_msg})", file=sys.stderr)
        return {"path": str(dest), "saved": False, "error": err_msg}
    if dest.exists() or dest.is_symlink():
        err_msg = f"보관 파일이 이미 있다: {dest}"
        print(f"경고: 보관 파일이 이미 있어 덮지 않는다: {dest}", file=sys.stderr)
        return {"path": str(dest), "saved": False, "error": err_msg}
    try:
        with open(dest, "xb") as fh:
            fh.write(sent_prompt_bytes)
    except FileExistsError:
        err_msg = f"보관 파일이 이미 있다: {dest}"
        print(f"경고: 보관 파일이 이미 있어 덮지 않는다: {dest}", file=sys.stderr)
        return {"path": str(dest), "saved": False, "error": err_msg}
    except OSError as e:
        err_msg = f"{e.__class__.__name__}: {e}"
        print(f"경고: 보관 파일을 저장할 수 없다: {dest} ({err_msg})", file=sys.stderr)
        return {"path": str(dest), "saved": False, "error": err_msg}
    return {"path": str(dest), "saved": True, "error": None}


def main() -> int:
    ctx: dict = {}
    try:
        code = _main(ctx)
    finally:
        probe = ctx.get("probe")
        if probe is not None and not remove_probe(probe["base"], ctx.get("sandbox_bin", "")):
            print(f"알림: 시험용 사본을 다 지우지 못했다: {probe['base']}", file=sys.stderr)
    if code == 0 or not ctx.get("quota"):
        return code
    return _quota_fallback(ctx, code)


def _fallback_out(out: Path, step: int) -> Path:
    """대체 실행의 결과 이름. 회차 규칙(<prefix>-r<N>[문자]) 이면 문자 꼬리만 붙여 같은 회차로 남긴다.
    이미 대체 실행의 이름(fb<문자> · .fallback<N>)이면 그 꼬리를 떼고 다시 붙인다."""
    parsed = _parse_round_name(out.name)
    letter = chr(ord("a") + min(step - 1, 25))
    if parsed is not None:
        prefix, rnd, suffix = parsed
        suffix = re.sub(r"fb[a-z]$", "", suffix)
        return out.with_name(f"{prefix}-r{rnd}{suffix}fb{letter}{out.suffix}")
    stem = re.sub(r"\.fallback\d+$", "", out.stem)
    return out.with_name(f"{stem}.fallback{step}{out.suffix}")


def _write_status_json_atomic(status_path: Path, doc: dict) -> None:
    """상태 JSON 파일을 임시 파일에 쓴 뒤 원자적으로 교체한다 (HW-54)."""
    tmp = status_path.with_name(f"{status_path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        payload = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
        with tmp.open("xb") as fh:
            fh.write(payload)
        os.replace(tmp, status_path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _is_consent_pending_leftovers(
    out: Path,
    status_path: Path,
    leftovers: list[Path],
    all_paths: tuple[Path, ...],
) -> bool:
    """직전 실행이 고위험 --fallback-ok 동의 대기로 정지한 0바이트 잔여 파일 묶음인지 확인한다 (HW-54)."""
    if not leftovers:
        return False
    if any(p.is_symlink() for p in all_paths):
        return False
    if not status_path.is_file():
        return False
    if any(not p.is_file() for p in leftovers):
        return False
    if out.exists():
        try:
            if not out.is_file() or out.stat().st_size != 0:
                return False
        except OSError:
            return False
    doc, err = _read_status_json(status_path)
    if err is not None or not isinstance(doc, dict):
        return False
    return doc.get("fallback_consent_pending") is True and doc.get("valid") is False


def _quota_fallback(ctx: dict, code: int) -> int:
    """한도 초과 뒤 설정 fallback 순서대로 한 번 더 실행한다 (WO-H242). 빈 fallback 은 멈춘다 — 자동으로 낮추지 않는다."""
    hm, args, cfg = ctx["hm"], ctx["args"], ctx["cfg"]
    chain = hm.fallback_chain(cfg, ctx["config_agent"])
    total = len(chain)
    if not chain:
        print(hm.quota_notice(args.agent, args.model, None, 0, 0), file=sys.stderr)
        return code
    idx = args.fallback_depth
    while idx < total:
        fa, fm, _ = chain[idx]
        if (fa, fm) == (args.agent, args.model):
            idx += 1
            continue
        if fa not in SUPPORTED_AGENTS:
            print(f"알림: 대체 {fa}:{fm} 는 이 감싸개가 부를 수 없는 에이전트라 건너뛴다", file=sys.stderr)
            idx += 1
            continue
        if args.deny_read and fa != "claude":
            print(f"알림: 대체 {fa}:{fm} 는 --deny-read(읽기 차단)를 지킬 수 없어 건너뛴다", file=sys.stderr)
            idx += 1
            continue
        break
    if idx >= total:
        print(f"한도 초과: {args.agent}:{args.model or '도구 기본'} — 설정한 대체 {total}개를 모두 썼다. 멈춘다 "
              "(자동으로 더 낮추지 않음)", file=sys.stderr)
        return code
    fa, fm, feff = chain[idx]
    triggers = list(ctx.get("matrix_triggers") or [])
    if ctx.get("declared_high_risk"):
        triggers.append("지시의 위험도 높음")
    status_path = Path(str(Path(args.out).resolve()) + ".status.json")
    if triggers and not args.fallback_ok:
        st_obj = ctx.get("status")
        if isinstance(st_obj, dict):
            st_obj["fallback_consent_pending"] = True
        try:
            doc, err = _read_status_json(status_path)
            if err is None and isinstance(doc, dict):
                doc["fallback_consent_pending"] = True
                _write_status_json_atomic(status_path, doc)
            elif isinstance(st_obj, dict):
                _write_status_json_atomic(status_path, st_obj)
        except OSError:
            pass
        print(f"한도 초과 · 고위험 변경({', '.join(triggers)}): 대체 {fa}:{fm} 로 자동 전환하지 않는다 — "
              "사용자에게 묻고, 동의하면 같은 명령에 --fallback-ok 를 붙여 다시 실행한다", file=sys.stderr)
        return code
    new_out = _fallback_out(Path(args.out), idx + 1)
    print(hm.quota_notice(args.agent, args.model, (fa, fm, feff), idx + 1, total), file=sys.stderr)
    try:
        doc, err = _read_status_json(status_path)
        if err is None and isinstance(doc, dict):
            doc["fallback_next"] = {"agent": fa, "model": fm, "out": str(new_out.resolve())}
            _write_status_json_atomic(status_path, doc)
    except OSError:
        pass
    child = [sys.executable, str(Path(__file__).resolve()), "--agent", fa, "--out", str(new_out), "--cwd", str(args.cwd), "--model", fm, "--cap-seconds", str(args.cap_seconds),
             "--config-agent", ctx["config_agent"], "--fallback-depth", str(idx + 1),
             "--fallback-of", str(status_path)]
    if feff:
        child += ["--effort", feff]
    if fa == args.agent and ctx.get("explicit_bin"):
        child += ["--bin", args.bin]
    for doc in args.doc_audit:
        child += ["--doc-audit", doc]
    for flag, val in (("--prompt-file", args.prompt_file), ("--gate-report", args.gate_report), ("--diff-base", args.diff_base),
                      ("--archive-prompt", args.archive_prompt), ("--prev-status", args.prev_status),
                      ("--agents-config", args.agents_config),
                      ("--scope", ctx.get("review_scope") or _review_scope(args.scope, Path(args.out)))):
        if val:
            child += [flag, val]
    for only_t in getattr(args, "s9_only_test", ()):
        if only_t:
            child += ["--s9-only-test", only_t]
    for pat in args.deny_read:
        child += ["--deny-read", pat]
    if args.fallback_ok:
        child.append("--fallback-ok")
    if getattr(args, "probe", False):
        child += ["--probe", "--sandbox-bin", ctx.get("sandbox_bin") or ""] if ctx.get("sandbox_bin") else ["--probe"]
    if getattr(args, "redesigned", False):
        child.append("--redesigned")
    return subprocess.run(child, stdin=subprocess.DEVNULL).returncode


def _main(ctx: dict) -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
    ap = Parser(description="위임 검토 실행 감싸개 (codex · claude · agy)")
    ap.add_argument("--agent", required=True, choices=["codex", "claude", "agy"])
    ap.add_argument("--prompt-file", default="", help="검토 지시 파일 (--doc-audit 를 쓰면 생략 가능, 주면 추가 지시로 붙임)")
    ap.add_argument("--doc-audit", action="append", default=[], metavar="문서",
                    help="문서 감사: 감사할 문서(작업 폴더 기준 경로, 반복 가능). 지시는 templates/doc-audit.md (WO-H247)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--scope", default="", choices=["", "tests", "impl"],
                    help="검토 대상 (현황판 기록용). 생략하면 결과 파일 이름의 -tests- · -impl- 에서 읽는다")
    ap.add_argument("--cwd", required=True, help="작업 폴더 (agy 는 정적 근거 묶음 폴더)")
    ap.add_argument("--model", default=None, help="모델 (생략 시 config/agents.toml 의 [agents.<agent>].model, 비면 도구 기본 · claude 는 지금 세션 모델)")
    ap.add_argument("--effort", default=None, help="추론 노력 수준 (생략 시 agents.toml effort, 그마저 없으면 codex 는 medium)")
    ap.add_argument("--cap-seconds", type=int, default=1500)
    ap.add_argument("--bin", default="")
    ap.add_argument("--gate-report", default="", help="S9 검토 시 예외 사유 입장 테스트를 읽어 첨부할 gate_report.json 경로")
    ap.add_argument(
        "--s9-only-test",
        action="append",
        default=[],
        metavar="NODEID",
        help="S9 표에 특정 테스트만 추려 첨부(반복 가능; 누락 시험 보충 검토용)",
    )
    ap.add_argument("--diff-base", default="", help="변경 파일·호출부 요약과 diff 를 사전 첨부할 기준 커밋 (WO-H210)")
    ap.add_argument("--deny-read", action="append", default=[], help="claude 전용 추가 읽기 차단 glob 패턴")
    ap.add_argument("--archive-prompt", default="", help="보낸 지시 전문을 보관할 폴더 경로 (선택, WO-H212)")
    ap.add_argument("--probe", action="store_true",
                    help="검토자가 버릴 사본의 probe 브랜치에서 시험을 돌리고 코드를 바꿔 보게 한다 (원본은 읽기 전용, codex CLI 의 샌드박스 필요)")
    ap.add_argument("--sandbox-bin", default="", help=argparse.SUPPRESS)
    ap.add_argument("--redesigned", action="store_true",
                    help="구조를 다시 짠 뒤의 검토: 앞선 판정이 있어도 전수 점검 표를 다시 붙이고 첫 검토로 다룬다 (연속 거부 횟수는 이어진다)")
    ap.add_argument("--prev-status", default=None, help="직전 검토 상태 파일(.status.json) 경로 (미지정 시 파일명 회차 규칙으로 자동 탐색, WO-H236)")
    ap.add_argument("--print-plan", action="store_true")
    ap.add_argument("--agents-config", default="", help="모델 설정 파일 (기본: 이 저장소 config/agents.toml, WO-H242)")
    ap.add_argument("--fallback-ok", action="store_true", help="고위험 변경에서도 한도 초과 시 설정 fallback 으로 바꾸는 데 사용자가 동의함")
    ap.add_argument("--config-agent", default="", help=argparse.SUPPRESS)
    ap.add_argument("--fallback-depth", type=int, default=0, help=argparse.SUPPRESS)
    ap.add_argument("--fallback-of", default="", help=argparse.SUPPRESS)
    args = ap.parse_args()
    fc = _load_find_cli()
    explicit_bin = bool(args.bin)
    cli_res = fc.find_cli(args.agent, explicit=args.bin)
    args.bin = cli_res.path or args.bin or args.agent
    hm = _load_models_lib()
    config_agent = args.config_agent or args.agent
    cfg_path = Path(args.agents_config) if args.agents_config else AGENTS_CONFIG_PATH
    cfg = hm.load_config(cfg_path) if hm is not None else {"agents": {}, "sessions": {}, "errors": []}
    cfg_model, cfg_effort = hm.agent_defaults(cfg, config_agent) if hm is not None and args.fallback_depth == 0 else ("", "")
    explicit_model = args.model is not None
    if explicit_model:
        model_source = "arg"
    else:
        args.model = cfg_model
        model_source = "config" if cfg_model else ("session" if args.agent == "claude" else "tool-default")
    explicit_effort = args.effort is not None
    if args.effort is None:
        args.effort = cfg_effort
    reviewer_mode = (hm.session_mode(cfg, "reviewer") if hm is not None else None) or "auto"
    ctx.update(hm=hm, args=args, cfg=cfg, config_agent=config_agent, explicit_bin=explicit_bin)
    for err in (cfg.get("errors") or []):
        print(f"경고: {err} — 모델 설정 없이 진행", file=sys.stderr)

    for val in (args.model, args.effort, args.bin):
        if any(b in val.lower() for b in BANNED) or val.startswith("-"):
            print(f"인자 오류: 허용하지 않는 값: {val}", file=sys.stderr)
            return 2
    if args.deny_read and args.agent != "claude":
        print("인자 오류: --deny-read 는 --agent claude 전용이다", file=sys.stderr)
        return 2
    if args.probe and args.doc_audit:
        print("인자 오류: --probe 는 코드 · 시험 검토에만 쓴다", file=sys.stderr)
        return 2
    sandbox_bin = args.sandbox_bin or (args.bin if args.agent == "codex" else "")
    if args.probe and not sandbox_bin:
        sandbox_bin = fc.find_cli("codex", explicit="").path or ""
        if not sandbox_bin:
            print("사전 검사 실패: --probe 는 명령을 가둘 codex CLI 가 필요하다 (모델은 부르지 않는다)", file=sys.stderr)
            return 2
    ctx["sandbox_bin"] = sandbox_bin
    for pat in args.deny_read:
        if not pat.strip() or any(ch in pat for ch in (")", "\n", "\r", "\x00")) or pat.strip().startswith("-"):
            print(f"인자 오류: 허용하지 않는 --deny-read 패턴: {pat!r}", file=sys.stderr)
            return 2
    for name, val in (("--model", args.model), ("--effort", args.effort)):
        # 명시한 --model 은 빈 값도 거부한다 (r2 N01). 생략하면 설정 · 도구 기본. --effort 는 비우면 지정 안 함
        if (val or (name == "--model" and explicit_model)) and not SAFE_VALUE.fullmatch(val):
            from_cfg = (name == "--model" and not explicit_model) or (name == "--effort" and not explicit_effort)
            where = f" (config/agents.toml [agents.{config_agent}])" if from_cfg else ""
            print(f"인자 오류: {name} 는 영문 · 숫자 · . _ - 만: {val}{where}", file=sys.stderr)
            return 2
    if args.cap_seconds < 2:
        print("인자 오류: --cap-seconds 는 2 이상", file=sys.stderr)
        return 2
    if not args.prompt_file and not args.doc_audit:
        print("인자 오류: --prompt-file 또는 --doc-audit 가 필요하다", file=sys.stderr)
        return 2
    prompt_path, out, cwd = Path(args.prompt_file), Path(args.out).resolve(), Path(args.cwd).resolve()
    args.cwd = cwd
    try:
        prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.is_file() else ""
    except (OSError, UnicodeDecodeError) as e:
        print(f"사전 검사 실패: 프롬프트 파일을 UTF-8 로 읽을 수 없다: {prompt_path} ({e.__class__.__name__})", file=sys.stderr)
        return 2
    if not prompt.strip() and (args.prompt_file or not args.doc_audit):
        print(f"사전 검사 실패: 프롬프트 파일이 없거나 비었다: {prompt_path}", file=sys.stderr)
        return 2
    if not cwd.is_dir():
        print(f"사전 검사 실패: 작업 폴더가 없다: {cwd}", file=sys.stderr)
        return 2
    if out == cwd or cwd in out.parents:
        # 감싸개가 쓰는 결과 · 부속 파일이 작업 폴더를 바꾸지 않게 (r1 F02)
        print(f"사전 검사 실패: --out 이 작업 폴더 안이다 — 작업 폴더 밖에 둔다: {out}", file=sys.stderr)
        return 2
    if args.doc_audit:
        prompt, doc_err = build_doc_audit_prompt(cwd, args.doc_audit, prompt)
        if doc_err is not None:
            print(doc_err, file=sys.stderr)
            return 2
    prev_status_str: str | None = None
    prev_streak: int | None = 0
    missing_prev_round: int | None = None
    prev_doc_seen: dict | None = None
    if args.prev_status is not None:
        if not args.prev_status.strip():
            print(f"사전 검사 실패: --prev-status 경로가 비어 있다: {args.prev_status!r}", file=sys.stderr)
            return 2
        explicit_prev = Path(args.prev_status)
        prev_doc, prev_err = _read_status_json(explicit_prev)
        if prev_err is not None or prev_doc is None:
            print(f"사전 검사 실패: --prev-status 를 읽을 수 없다: {explicit_prev} ({prev_err})", file=sys.stderr)
            return 2
        prev_status_str = str(explicit_prev)
        prev_streak = _extract_prev_streak(prev_doc)
        prev_doc_seen = prev_doc
    else:
        found_prev, cur_round = _find_prev_status(out)
        if found_prev is not None:
            prev_status_str = str(found_prev)
            prev_doc, prev_err = _read_status_json(found_prev)
            if prev_err is not None or prev_doc is None:
                prev_streak = None
                print(f"경고: 직전 상태 파일을 읽을 수 없다: {found_prev} ({prev_err}) — revise_streak=null 로 둔다", file=sys.stderr)
            else:
                prev_streak = _extract_prev_streak(prev_doc)
                prev_doc_seen = prev_doc
        elif cur_round is not None and cur_round >= 2:
            prev_status_str = None
            prev_streak = None
            missing_prev_round = cur_round
        else:
            prev_status_str = None
            prev_streak = 0
    if COMMON_START in prompt or args.doc_audit:  # 문서 감사는 코드 검토 공통 지시를 붙이지 않는다
        composed_prompt = prompt
    else:
        common_block, common_err = load_common_block()
        if common_err is not None or common_block is None:
            print(common_err, file=sys.stderr)
            return 2
        composed_prompt = f"{common_block}\n\n{prompt}"
    diff_meta: dict = {}
    diff_sec, diff_err = build_diff_context_section(cwd, args.diff_base, args.deny_read, collect_meta=diff_meta)
    if diff_err is not None:
        print(diff_err, file=sys.stderr)
        return 2
    if diff_sec and not HAS_DIFF_SEC_RE.search(prompt):
        composed_prompt = f"{composed_prompt.rstrip()}\n\n{diff_sec}"
    if args.doc_audit and args.s9_only_test:
        print("인자 오류: --s9-only-test 는 --doc-audit 와 함께 쓸 수 없다", file=sys.stderr)
        return 2
    # 문서 감사에는 코드 검토용 자동 절(S9 예외 · 전수 표)을 붙이지 않는다
    review_scope = _review_scope(args.scope, out)
    is_s5_prompt = bool(
        not args.doc_audit
        and prompt
        and not _S9_HEADING_RE.search(prompt)
        and _NON_S9_HEADING_RE.search(prompt)
    )
    if review_scope == "impl" and is_s5_prompt:
        print(
            "사전 검사 실패: 구현 검토 범위(--scope impl 또는 -impl 파일명)에 S5/테스트 검토 지시 파일이 지정되었다 "
            "— 올바른 S9 지시 파일을 쓰거나 --scope tests 와 -tests 파일명을 사용하세요",
            file=sys.stderr,
        )
        return 2
    if review_scope is None and is_s5_prompt:
        review_scope = "tests"
    ctx["review_scope"] = review_scope
    if not args.doc_audit and (review_scope == "impl" or bool(args.s9_only_test)) and not _has_git_marker(cwd):
        print(
            "사전 검사 실패: 정식 S9 구현 검토(--scope impl / -impl 파일명 / --s9-only-test)는 "
            "head_sha · head_dirty 검증을 위해 Git 저장소(또는 별도 워크트리)를 --cwd 로 지정해야 합니다 "
            "(비Git 정적 근거 묶음 폴더는 S5 · 일반 검토 전용)",
            file=sys.stderr,
        )
        return 2
    s9_meta: dict = {}
    s9_sec, s9_err = (None, None) if args.doc_audit else load_s9_exception_section(
        cwd,
        args.gate_report,
        prompt_text=prompt,
        deny_read=args.deny_read,
        scope=review_scope,
        collect_meta=s9_meta,
        only_tests=args.s9_only_test or None,
    )
    if s9_err is not None:
        print(s9_err, file=sys.stderr)
        return 2
    if args.s9_only_test and HAS_S9_SEC_RE.search(prompt):
        print(
            "사전 검사 실패: --s9-only-test 를 사용할 때는 프롬프트에 '## S9 검토 필수 확인' 제목을 직접 적지 마세요",
            file=sys.stderr,
        )
        return 2
    s9_attached = bool(s9_sec and not HAS_S9_SEC_RE.search(prompt))
    if s9_attached:
        composed_prompt = f"{composed_prompt.rstrip()}\n\n{s9_sec}"
    s9_delivered_mode = s9_meta.get("mode") if s9_attached else None
    s9_delivered_tests = list(s9_meta.get("tests") or []) if s9_attached else []
    s9_gate_target_sha = s9_meta.get("gate_target_sha") if s9_attached else None
    s9_gate_dirty = s9_meta.get("gate_dirty") if s9_attached else None
    if args.doc_audit:
        patch_changed_text = ""
    elif args.diff_base.strip():
        patch_changed_text = _extract_patch_changed_lines(str(diff_meta.get("raw_diff") or ""))
    else:
        patch_changed_text = _read_bundle_patch_changed_lines(cwd, args.deny_read)
    matrix_sec, matrix_triggers = ("", []) if args.doc_audit else build_exhaustive_matrix_section(prompt, patch_changed_text)
    if not args.redesigned and (prev_streak or (prev_doc_seen or {}).get("verdict") in ("PASS", "REVISE")):
        matrix_sec = ""  # 앞선 판정이 있으면 전수 점검은 끝난 것이다. 재검토마다 붙이면 새 조합 찾기가 끝나지 않는다
    ctx["matrix_triggers"] = matrix_triggers
    ctx["declared_high_risk"] = bool(hm is not None and hm.text_declares_high_risk(prompt))
    if matrix_sec:
        composed_prompt = f"{composed_prompt.rstrip()}\n\n{matrix_sec}"
    if args.redesigned and not args.doc_audit:
        composed_prompt = (f"{composed_prompt.rstrip()}\n\n## 재설계 뒤의 첫 검토\n\n"
                           "앞 회차 뒤에 구조를 다시 짰다. 파일 이름의 회차와 상관없이 공통 지시의 첫 검토(r1) 규칙으로 전체를 본다.\n")
    full_prompt = AGY_PREAMBLE + composed_prompt if args.agent == "agy" else composed_prompt
    if args.agent == "agy" and len(full_prompt) > AGY_PROMPT_MAX:
        print(f"사전 검사 실패: 프롬프트가 {AGY_PROMPT_MAX} 자를 넘는다 — 내용을 근거 묶음 파일로 옮기고 경로만 적는다",
              file=sys.stderr)
        return 2
    log = Path(str(out) + ".agy.log")
    stderr_path = Path(str(out) + ".stderr.txt")
    status_path = Path(str(out) + ".status.json")
    sent_prompt_path = Path(str(out) + ".prompt.md")
    probe_patch = Path(str(out) + ".probe.patch")
    artifact_paths = (out, log, stderr_path, status_path, sent_prompt_path, probe_patch)
    # 결과와 부속 파일은 실행마다 새 이름: 지난 실행의 로그 · stderr · 보낸 지시가 섞이거나 실패 증거가 덮이지 않게 (r1 F03, WO-H204)
    leftovers = [p for p in artifact_paths if p.exists()]
    if leftovers:
        if args.fallback_ok and _is_consent_pending_leftovers(out, status_path, leftovers, artifact_paths):
            if not args.print_plan:
                cleaned_names: list[str] = []
                for lp in leftovers:
                    try:
                        lp.unlink()
                        cleaned_names.append(lp.name)
                    except OSError as e:
                        print(
                            f"사전 검사 실패: 이전 동의 대기 잔여 파일을 정리할 수 없다: {lp.name} ({e.__class__.__name__}: {e})",
                            file=sys.stderr,
                        )
                        return 2
                print(
                    "알림: 이전 고위험 대체 동의 대기 잔여 파일을 정리하고 다시 실행한다: "
                    + ", ".join(cleaned_names),
                    file=sys.stderr,
                )
        else:
            print("사전 검사 실패: 이전 실행의 파일이 있다(덮어쓰지 않는다) — 다른 --out 을 쓴다: "
                  + ", ".join(p.name for p in leftovers), file=sys.stderr)
            return 2
    run_cwd = cwd
    probe: dict | None = None
    if args.probe:
        probe_sha, probe_dirty = _git_head_status(cwd)
        if probe_sha is None or probe_dirty is not False:
            print("사전 검사 실패: --probe 는 커밋된 깨끗한 Git 저장소가 필요하다 — 시험을 돌린 내용과 검토한 커밋이 같아야 한다",
                  file=sys.stderr)
            return 2
        if not args.print_plan:
            probe, probe_err = make_probe(cwd, probe_sha, out.stem, "" if args.agent == "codex" else sandbox_bin)
            if probe is None:
                print(f"사전 검사 실패: --probe 사본을 만들 수 없다: {probe_err}", file=sys.stderr)
                return 2
            ctx["probe"] = probe
            run_cwd = args.cwd = probe["work"]
            composed_prompt = f"{composed_prompt.rstrip()}\n\n" + PROBE_NOTE.format(
                sha=probe_sha, branch=probe["branch"], origin=cwd, how=PROBE_HOW[args.agent])
            full_prompt = AGY_PROBE_PREAMBLE + composed_prompt if args.agent == "agy" else composed_prompt
            if args.agent == "agy" and len(full_prompt) > AGY_PROMPT_MAX:
                print(f"사전 검사 실패: 프롬프트가 {AGY_PROMPT_MAX} 자를 넘는다 — 요청 글을 줄인다", file=sys.stderr)
                return 2
    cmd = build_cmd(args, composed_prompt, out, log)
    args.cwd = cwd
    fallback_list = [f"{a}:{m}" for a, m, _ in hm.fallback_chain(cfg, config_agent)] if hm is not None else []
    if args.print_plan:
        print(json.dumps({"cmd": cmd, "cwd": str(cwd), "model": args.model, "model_source": model_source,
                          "effort": args.effort, "fallback": fallback_list, "reviewer_session": reviewer_mode},
                         ensure_ascii=False))
        return 0
    if reviewer_mode == "continue":
        print("알림: [sessions] reviewer = continue 이지만 이 감싸개는 늘 새 세션으로 검토한다 (최종 PASS 검토는 새 세션)",
              file=sys.stderr)

    out.parent.mkdir(parents=True, exist_ok=True)
    # 사본을 뜬 커밋을 그대로 적는다. 다시 읽으면 그 사이 원본에 생긴 커밋이 검토한 것으로 남는다
    head_sha, head_dirty = (probe["sha"], False) if probe is not None else _git_head_status(cwd)
    status: dict = {"agent": args.agent, "model": args.model, "cwd": str(cwd), "out": str(out),
                    "model_source": model_source, "effort": args.effort or None,
                    "scope": review_scope, "head_sha": head_sha, "head_dirty": head_dirty,
                    "s9_delivered_mode": s9_delivered_mode, "s9_delivered_tests": s9_delivered_tests,
                    "s9_gate_target_sha": s9_gate_target_sha, "s9_gate_dirty": s9_gate_dirty,
                    "reviewer_session": {"configured": reviewer_mode, "effective": "new"},
                    "fallback_depth": args.fallback_depth, "fallback_of": args.fallback_of or None,
                    "prompt_file": str(sent_prompt_path), "prompt_archive": None,
                    "log_file": str(log) if args.agent == "agy" else None, "stderr_file": str(stderr_path),
                    "cap_seconds": args.cap_seconds, "timed_out": False, "tool_exit": None,
                    "verdict": None, "raw_verdict": None,
                    "fresh_session": True, "matrix_triggers": matrix_triggers, "doc_audit": args.doc_audit or None,
                    "probe": {"branch": probe["branch"], "base": probe["sha"], "changed": None, "patch": None} if probe else None,
                    "prev_status": prev_status_str, "revise_streak": prev_streak, "advice": None}
    ctx["status"] = status
    sent_prompt_bytes = b""

    live_root = Path(__file__).resolve().parents[2]
    live_state: dict = {"lr": None, "id": "", "ended": False, "tokens": None}
    rt = _load_run_tokens()
    live_module = _load_live_runs()  # 불러오며 생기는 캐시가 검토자의 변경으로 보이지 않게 지문보다 먼저

    def _end_live(live_status: str, note: str | None = None) -> None:
        if live_state["ended"] or not live_state["id"] or live_state["lr"] is None:
            return
        live_state["ended"] = True
        reason = None
        if note in ("REVISE", "BLOCK"):  # 결과 글은 판정이 끝난 뒤 여기서만 다시 읽는다. 못 찾아도 끝 기록은 남긴다
            try:
                reason = revise_reason(out.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                pass
        try:
            live_state["lr"].end_run(
                live_state["id"],
                status=live_status,
                tokens=live_state["tokens"],
                note=note,
                reason=reason,
                streak=status.get("revise_streak"),
                advice=_streak_advice(status.get("revise_streak")) if status.get("revise_streak") else None,
            )
        except Exception:
            pass

    def finish(code: int, message: str | None = None) -> int:
        if message:
            print(message, file=sys.stderr)
        tail = last_line(stderr_path)
        denial_line = last_line(log, DENIAL_RE) if args.agent == "agy" else None
        # 한도 · 모델 없음 판단은 도구 자체가 실패한 경우에만 (작업 폴더 변경 · 읽기 실패 · 거부 줄 · 판정 줄 없음은 아님)
        if code != 0 and hm is not None and ctx.get("quota_eligible") and not denial_line \
                and not status.get("timed_out") and not status.get("changed"):
            fail_parts: list[str] = []
            for fp in (stderr_path, log):
                if fp.is_file():
                    fail_parts.append(fp.read_text(encoding="utf-8", errors="replace")[-4000:])
            if status.get("api_error"):
                fail_parts.append(str(status["api_error"]))
            fail_parts.append(ctx.get("error_result", ""))
            fail_text = "\n".join(fail_parts)
            if hm.is_quota_failure(fail_text):
                status["quota_exhausted"] = True
                ctx["quota"] = True
            elif hm.is_model_missing(fail_text) and args.model:
                status["model_missing"] = True
                print(f"알림: 도구가 모델 '{args.model}' 을 찾지 못했다 — 자동으로 다른 모델로 바꾸지 않는다. "
                      f"확인: python adapters/tools/harness_models.py models --agent {args.agent}", file=sys.stderr)
        out_bytes = out.stat().st_size if out.is_file() else 0
        status.update(exit=code, message=message, stderr_tail=tail,
                      denial=denial_line,
                      out_bytes=out_bytes)
        if ctx.get("snapshot_checked"):
            if status.get("quota_exhausted") and out_bytes == 0:
                status["prompt_archive"] = None
            else:
                status["prompt_archive"] = archive_sent_prompt(args.archive_prompt, sent_prompt_bytes, out, cwd)
        if code != 0 and tail:
            print(f"도구 stderr 마지막 줄: {tail}", file=sys.stderr)
        if code != 0 and status.get("denial"):
            print(f"로그의 거부 줄: {status['denial']}", file=sys.stderr)
        # 유효한 판정은 종료 0 일 때만. 실패한 실행의 결과 파일은 증거로 남기되 판정으로 쓰지 않는다 (r1 F08)
        verdict = status["raw_verdict"] if code == 0 else None
        status["verdict"] = verdict
        status["valid"] = code == 0
        if status.get("timed_out"):
            live_end = ("timeout", f"상한 초과 ({args.cap_seconds}초)")
        elif code == 0 and verdict == "PASS":
            live_end = ("ok", verdict)
        else:
            live_end = ("fail", verdict or f"검토 도구 실패 (종료 {code})")
        if verdict == "PASS":
            cur_streak: int | None = 0
            cur_advice: str | None = None
        elif verdict == "REVISE":
            if prev_streak is None:
                cur_streak = None
                cur_advice = None
            else:
                cur_streak = prev_streak + 1
                cur_advice = _streak_advice(cur_streak)
        else:
            # 판정이 없는 실행(도구 실패 · 상한 초과 · 작업 폴더 변경 등): 카운트하지 않고 직전 값 이어받음
            cur_streak = prev_streak
            cur_advice = None
        status["prev_status"] = prev_status_str
        status["revise_streak"] = cur_streak
        status["advice"] = cur_advice
        if cur_advice:
            _warn_on_top(out, cur_streak, cur_advice)
            status["out_bytes"] = out.stat().st_size if out.is_file() else 0
        status_path.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
        _end_live(*live_end)
        if cur_advice == "ask_user":
            print(
                f"경고: {cur_streak}회 연속 REVISE — 더 진행하기 전에 사용자 확인을 받으라 (advice=ask_user, 차단 안 함).",
                file=sys.stderr,
            )
        elif cur_advice == "redesign":
            print(
                f"경고: {cur_streak}회 연속 REVISE — 그 자리만 고치지 말고 공통 원인부터 정리한 뒤 다시 검토받으라 (advice=redesign, 차단 안 함).",
                file=sys.stderr,
            )
        print(f"상태: {status_path}", file=sys.stderr)
        if code == 0:
            if args.fallback_depth == 0 and isinstance(prev_doc_seen, dict) and prev_doc_seen.get("fallback_depth"):
                print("알림: 직전 검토는 대체 모델이었고 이번에는 주 모델로 돌아왔다", file=sys.stderr)
            if args.doc_audit:
                return code
        return code

    try:
        before = snapshot(cwd)
    except WorkspaceReadError as e:
        return finish(2, f"사전 검사 실패: 작업 폴더 파일을 읽을 수 없다: {e.path}")

    # 실제로 보낸 지시 전문을 줄바꿈 변환 없이 저장한다(전달 증거, codex 는 이 파일을 닫힌 stdin 으로 읽는다)
    sent_prompt_bytes = full_prompt.encode("utf-8")
    try:
        sent_prompt_path.write_bytes(sent_prompt_bytes)
    except OSError as e:
        return finish(2, f"사전 검사 실패: 보낸 지시 전문을 저장할 수 없다: {sent_prompt_path} ({e.__class__.__name__})")

    missing_prompt_paths = find_missing_prompt_paths(prompt, cwd)
    status["missing_prompt_paths"] = missing_prompt_paths
    if missing_prompt_paths:
        print(
            f"경고: 프롬프트에 없는 경로 참조 {len(missing_prompt_paths)}건 (차단 안 함): "
            + ", ".join(missing_prompt_paths[:10])
            + (" …" if len(missing_prompt_paths) > 10 else ""),
            file=sys.stderr,
        )

    if missing_prev_round is not None:
        print(
            f"경고: {missing_prev_round}회차이나 앞선 기록({missing_prev_round - 1}회차 상태 파일)을 찾지 못했다 — revise_streak=null 로 둔다.",
            file=sys.stderr,
        )
    elif isinstance(prev_streak, int) and prev_streak >= 5:
        print(
            f"경고: 직전까지 {prev_streak}회 연속 REVISE — 검토를 시작하기 전에 사용자 확인을 받기를 권고한다 (차단 안 함).",
            file=sys.stderr,
        )
    elif isinstance(prev_streak, int) and prev_streak >= 2:
        print(
            f"경고: 직전까지 {prev_streak}회 연속 REVISE — 그 자리만 고치지 말고 공통 원인부터 정리한 뒤 다시 검토받기를 권고한다 (차단 안 함).",
            file=sys.stderr,
        )

    t0 = time.monotonic()
    # 표준 입력은 항상 닫힌 입력이다: codex · claude 는 보낸 지시 전문 파일(EOF 있음), agy 는 빈 입력
    stdin = open(sent_prompt_path, "rb") if args.agent in ("codex", "claude") else subprocess.DEVNULL
    import tempfile
    claude_tmp = tempfile.TemporaryFile() if args.agent == "claude" else None
    raw_claude_stdout = ""
    try:
        with open(stderr_path, "wb") as err_fh:
            stdout_fh = claude_tmp if args.agent == "claude" else (open(out, "wb") if args.agent == "agy" else subprocess.DEVNULL)
            try:
                popen_kw: dict = popen_group_kwargs()
                if cli_res.path is None:
                    return finish(
                        2,
                        f"실행할 수 없음: {args.bin} — {fc.format_not_found(args.agent, cli_res, option_hint='--bin <실행 파일 경로>')}",
                    )
                live_started = datetime.now(timezone.utc)
                lr = live_module
                if lr is not None:
                    try:
                        parsed_round = _parse_round_name(out.name)
                        run_id = lr.start_run(
                            live_root,
                            tool="review_run",
                            role="reviewer",
                            agent=args.agent,
                            model=args.model or None,
                            effort=args.effort or ("medium" if args.agent == "codex" else "default"),  # build_cmd 와 같은 값
                            wo=_infer_wo(out),
                            scope=review_scope,
                            workdir=cwd,
                            round_=parsed_round[1] if parsed_round is not None else None,
                            task="문서 감사" if args.doc_audit else f"검토 ({out.name})",
                        )
                        live_state["lr"] = lr
                        live_state["id"] = run_id
                        popen_kw["env"] = lr.child_env(run_id, root=live_root, scope=cwd)
                    except Exception:
                        live_state["id"] = ""
                try:
                    if probe is not None:
                        probe_tmp = str(probe["base"] / "tmp")
                        popen_kw["env"] = {**(popen_kw.get("env") or os.environ), "TEMP": probe_tmp, "TMP": probe_tmp, "TMPDIR": probe_tmp, "PYTHONDONTWRITEBYTECODE": "1"}
                    proc = subprocess.Popen(cmd, cwd=run_cwd, stdin=stdin, stdout=stdout_fh, stderr=err_fh, **popen_kw)
                except FileNotFoundError as e:
                    return finish(
                        2,
                        f"실행할 수 없음: {args.bin} ({e.__class__.__name__}: {e}) — "
                        f"{fc.format_not_found(args.agent, cli_res, option_hint='--bin <실행 파일 경로>')}",
                    )
                except OSError as e:
                    return finish(2, f"실행할 수 없음: {args.bin} ({e.__class__.__name__}: {e})")
                import threading
                served = threading.Event()
                server = threading.Thread(target=_serve_commands, args=(probe, served), daemon=True) if probe is not None and args.agent == "agy" else None
                if server is not None:
                    server.start()
                try:
                    proc.wait(timeout=args.cap_seconds)
                except subprocess.TimeoutExpired:
                    status["timed_out"] = True
                    kill_tree(proc)
                finally:
                    served.set()
                    if server is not None:
                        server.join(timeout=200)
            finally:
                if args.agent == "agy" and stdout_fh is not subprocess.DEVNULL:
                    stdout_fh.close()
                if claude_tmp is not None:
                    claude_tmp.seek(0)
                    raw_claude_stdout = claude_tmp.read().decode("utf-8", errors="replace")
    except BaseException as e:
        _end_live("timeout" if status.get("timed_out") else "fail", type(e).__name__)
        raise
    finally:
        if claude_tmp is not None:
            claude_tmp.close()
        if stdin is not subprocess.DEVNULL:
            stdin.close()
    try:
        status["seconds"] = round(time.monotonic() - t0, 1)
        status["finished_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        status["tool_exit"] = proc.returncode

        err_txt = ""
        log_txt = ""
        if stderr_path.is_file():
            try:
                err_txt = stderr_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                err_txt = ""
        if args.agent == "codex" and err_txt:
            m_sid = SIDE_SESSION_RE.search(err_txt)
            if m_sid:
                status["session_id"] = m_sid.group(1)
        if args.agent == "agy" and log.is_file():
            try:
                log_txt = log.read_text(encoding="utf-8", errors="replace")
            except OSError:
                log_txt = ""
            m_agy_sid = AGY_SESSION_RE.search(log_txt)
            if m_agy_sid:
                status["session_id"] = m_agy_sid.group(1)
        if rt is not None:
            live_state["tokens"] = rt.measure(
                args.agent,
                started=live_started,
                stdout=raw_claude_stdout,
                stderr=err_txt,
                log=log,
            )
        actual_model = (
            hm.reported_model(
                args.agent,
                err_txt,
                raw_claude_stdout,
                log_text=log_txt,
            )
            if hm is not None
            else None
        )
        if actual_model:
            status["model_actual"] = actual_model
            if hm is not None and hm.model_mismatch(args.model, actual_model):
                print(f"알림: 요청 모델 '{args.model}' 과 도구가 밝힌 모델 '{actual_model}' 이 다르다 — "
                      "자동으로 바꾸지 않는다 (차단 안 함)", file=sys.stderr)

        claude_payload: dict | None = None
        claude_metrics: dict | None = None
        claude_json_err = False
        if args.agent == "claude" and raw_claude_stdout.strip():
            claude_payload, claude_metrics, claude_json_err = parse_claude_output(raw_claude_stdout, cwd)
            if claude_payload is not None:
                sid = claude_payload.get("session_id")
                if isinstance(sid, str) and sid.strip():
                    status["session_id"] = sid.strip()
                if claude_payload.get("api_error"):
                    status["api_error"] = claude_payload.get("api_error")

        if args.agent == "claude" and claude_metrics is not None:
            read_calls = claude_metrics["read_calls"]
            opened_files = claude_metrics["opened_files"]
            if args.diff_base.strip():
                norm = (lambda s: s.lower()) if os.name == "nt" else (lambda s: s)
                changed_cmp = {norm(p) for p in diff_meta.get("changed_files", set())}
                index_set = diff_meta.get("index_files", set())
                index_cmp = {norm(p) for p in index_set}
                outside_files = sum(1 for p in opened_files if norm(p) not in changed_cmp)
                index_used: bool | None = any(norm(p) in index_cmp for p in opened_files) if index_set else None
            else:
                outside_files = None
                index_used = None
            status["depth"] = {
                "read_calls": read_calls,
                "opened_files": opened_files,
                "outside_files": outside_files,
                "index_used": index_used,
                "seconds": status["seconds"],
            }
        else:
            status["depth"] = {
                "read_calls": None,
                "opened_files": None,
                "outside_files": None,
                "index_used": None,
                "seconds": status["seconds"],
            }

        if probe is not None:
            probe_files, probe_err = save_probe_patch(probe, probe_patch, ctx["sandbox_bin"])
            status["probe"].update(changed=probe_files, patch=str(probe_patch) if probe_files else None, error=probe_err,
                                   left_out=(probe.get("left_out") or [])[:50] or None)

        try:
            after = snapshot(cwd)
        except WorkspaceReadError as e:
            return finish(1, f"작업 폴더 변경: 실행 뒤 읽을 수 없다: {e.path}")
        ctx["snapshot_checked"] = True
        changed = sorted(set(before) ^ set(after) | {p for p in before if p in after and before[p] != after[p]})
        if changed:
            status["changed"] = changed[:50]
            return finish(1, f"작업 폴더 변경 ({len(changed)}): {', '.join(changed[:5])} — 검토자는 읽기만 해야 한다")
        if probe is not None and status["probe"]["error"]:
            return finish(1, f"근거 저장 실패: 사본에서 바꾼 내용을 남기지 못했다 — {status['probe']['error']}")
        # 도구 자체가 실패한 경우(종료 코드 ≠ 0 또는 claude is_error)만 한도 초과 대체 후보 (WO-H242 r1 F1)
        ctx["quota_eligible"] = proc.returncode != 0 or bool(
            args.agent == "claude" and isinstance(claude_payload, dict) and claude_payload.get("is_error"))
        if status["timed_out"]:
            return finish(3, f"상한 초과: {args.cap_seconds} 초 — 프로세스 트리를 끝냈다")
        if args.agent == "claude":
            if not raw_claude_stdout.strip():
                out.write_text("", encoding="utf-8")
                if proc.returncode != 0:
                    return finish(1, f"도구 실패 종료 (종료 코드 {proc.returncode})")
                return finish(1, "결과 없음: 도구는 종료 0 이었지만 결과가 비었다 — 검토가 끝난 것이 아니다")
            if claude_json_err or claude_payload is None:
                out.write_text("", encoding="utf-8")
                if proc.returncode != 0:
                    return finish(1, f"도구 실패 종료 (종료 코드 {proc.returncode})")
                return finish(1, "도구 JSON 출력 파싱 실패: claude 응답이 유효한 JSON 객체 또는 stream-json 이 아니다")
            res_md = str(claude_payload.get("result") or "")
            if claude_payload.get("is_error"):
                ctx["error_result"] = res_md[-4000:]
                out.write_text("", encoding="utf-8")
                return finish(1, f"도구 오류 응답 (is_error=true, {claude_payload.get('api_error') or 'error'}): {res_md[:200]}")
            out.write_text(res_md, encoding="utf-8", newline="\n")
            text = res_md
        else:
            text = out.read_text(encoding="utf-8", errors="replace") if out.is_file() else ""
        status["raw_verdict"] = final_verdict(text)
        if proc.returncode != 0:
            return finish(1, f"도구 실패 종료 (종료 코드 {proc.returncode})")
        if not text.strip():
            return finish(1, "결과 없음: 도구는 종료 0 이었지만 결과가 비었다 — 검토가 끝난 것이 아니다"
                             + (" (agy: 로그의 거부 줄 확인)" if args.agent == "agy" else ""))
        if not status["raw_verdict"]:
            return finish(1, "판정 줄 없음: 결과의 마지막 줄이 '판정: PASS|REVISE|FAIL|BLOCK' 이 아니다 — 중간에 끊긴 답일 수 있다")
        return finish(0)
    finally:
        _end_live("timeout" if status.get("timed_out") else "fail", "비정상 종료")


if __name__ == "__main__":
    sys.exit(main())
