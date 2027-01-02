"""모델 · 세션 설정 도구 (WO-H242, `/harness-models` 스킬이 저장을 맡기는 단일 명령).

config/agents.toml 의 에이전트마다 둘 수 있는 운용 값:
  [agents.<이름>]
  family   = "..."               # 계열. 사람만 고친다(H10). 이 도구는 바꾸지 않는다
  model    = ""                  # 비우면: Claude 작업자는 지금 세션 모델, 그 밖의 도구는 도구 기본값
  effort   = ""                  # 비우면 도구 기본값
  fallback = ["<에이전트>:<모델>"]  # 한도(quota · limit)에 걸렸을 때 차례로 쓸 대체. 비우면 자동으로 낮추지 않는다
  [sessions]
  implementer = "auto"           # auto | continue | new
  reviewer    = "auto"           # auto | continue | new — 최종 PASS 검토는 설정과 상관없이 늘 새 세션

model · effort · fallback · [sessions] 는 승인 대상이 아니다(역할 상태 재승인 불필요). 사용자가 이 도구나
`/harness-models` 로 바꾸는 것이 H10 의 명시적 예외다. family 와 에이전트 추가 · 삭제는 그대로 승인 절차를 탄다.

사용:
  python adapters/tools/harness_models.py show                       # 지금 설정 · 검사 결과 · 한도에 걸리면 어떻게 되는지
  python adapters/tools/harness_models.py check                      # 형식 검사만 (문제 있으면 종료 1, 막는 게이트 아님)
  python adapters/tools/harness_models.py models --agent codex [--probe <모델>]  # 쓸 수 있는 모델 (도구 목록 · 없으면 한 번 호출로 확인)
  python adapters/tools/harness_models.py set --agent codex --model <모델> [--effort high] [--fallback claude:<모델> ...]
        [--clear-fallback] [--session-implementer auto|continue|new] [--session-reviewer auto|continue|new] [--apply]
  python adapters/tools/harness_models.py slots [--apply]            # 빠진 설정 자리(model · effort · fallback · [sessions]) 추가
--apply(--yes) 가 없으면 바뀔 내용(diff)만 보여 주고 저장하지 않는다. 저장은 바이트 단위로 해당 줄만 고친다.
종료 코드: 0 정상 · 1 검사 실패 · 거부 · 2 사용법 · 입력 오류.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "config" / "agents.toml"

AGENT_OPTION_KEYS = ("model", "effort", "fallback")
SESSION_ROLES = ("implementer", "reviewer")
SESSION_MODES = ("auto", "continue", "new")
COMMON_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
CODEX_AUDIT_UNSUPPORTED_EFFORTS = ("none", "minimal", "max")
SAFE_VALUE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
HUMAN_FAMILY = "human"

# 한도 · 사용량 초과 (도구 공통 오류 문구). 오류 맥락이 있는 문구만 본다 — 맨 '429' · '한도' · 'quota' 는 줄 번호 · 도메인 문장에도 나오므로 아니다
QUOTA_RE = re.compile(
    r"(?i)(?:quota\s+(?:exceeded|exhausted|reached)|exceeded\s+(?:your|the)\s+(?:current\s+)?quota|insufficient[_ ]quota|"
    r"rate[_ ]limit(?:ed\b|_error|_exceeded|\s+(?:reached|exceeded|hit))|"
    r"usage[_ ]limit(?:_reached|_exceeded|\s+(?:reached|exceeded|hit))|"
    r"hit\s+your\s+(?:(?:\d+[- ]hour|session|weekly|daily|monthly|usage|rate|spending)\s+)?limit\b|"
    r"\b(?:\d+[- ]hour|session|weekly|daily|monthly|spending)\s+limit\s+(?:reached|exceeded|hit)\b|"
    r"too\s+many\s+requests|(?:http|status|error|code)[\s:=]*429\b|\(429\)|\b429\s+too\s+many|"
    r"resource[_ ]exhausted|credit\s+balance\s+is\s+too\s+low|"
    r"한도(?:에\s*걸|를?\s*초과|\s*소진|\s*도달)|사용량\s*초과)"
)
MODEL_MISSING_RE = re.compile(
    r"(?i)(?:model[_ ]not[_ ]found|unknown model|invalid model|model .{0,80}?(?:does not exist|not found|is not available|"
    r"not supported|unsupported)|no such model|모델을 찾을 수 없)"
)


# ── 읽기 · 해석 ─────────────────────────────────────────────────────────────


def load_config(path: Path | None = None) -> dict:
    """agents.toml 을 읽어 정리된 설정을 돌려준다. 파일이 없거나 깨졌으면 빈 설정 + errors."""
    p = Path(path) if path is not None else DEFAULT_CONFIG
    cfg: dict = {"path": str(p), "exists": p.is_file(), "agents": {}, "sessions": {}, "errors": [], "raw": {}}
    if not p.is_file():
        return cfg
    try:
        doc = tomllib.loads(p.read_bytes().replace(b"\r\n", b"\n").decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        cfg["errors"].append(f"agents.toml 을 읽을 수 없다: {e.__class__.__name__}: {e}")
        return cfg
    cfg["raw"] = doc
    agents = doc.get("agents", {})
    if isinstance(agents, dict):
        for name, info in agents.items():
            if not isinstance(info, dict):
                continue
            fb = info.get("fallback", [])
            cfg["agents"][name] = {
                "family": info.get("family"),
                "model": info.get("model", "") if isinstance(info.get("model", ""), str) else "",
                "effort": info.get("effort", "") if isinstance(info.get("effort", ""), str) else "",
                "fallback": [x for x in fb if isinstance(x, str)] if isinstance(fb, list) else [],
                "has": {k: k in info for k in AGENT_OPTION_KEYS},
            }
    sessions = doc.get("sessions", {})
    if isinstance(sessions, dict):
        cfg["sessions"] = {k: v for k, v in sessions.items() if isinstance(v, str)}
    return cfg


def agent_defaults(cfg: dict, agent: str) -> tuple[str, str]:
    """(model, effort) — 설정이 없으면 빈 문자열(도구 기본값 · Claude 는 지금 세션 모델)."""
    info = cfg.get("agents", {}).get(agent) or {}
    model = info.get("model", "") or ""
    effort = info.get("effort", "") or ""
    return model.strip(), effort.strip()


def parse_fallback(entry: str) -> tuple[str, str] | None:
    if not isinstance(entry, str) or entry.count(":") != 1:
        return None
    agent, model = (s.strip() for s in entry.split(":", 1))
    if not agent or not model or not BARE_KEY_RE.fullmatch(agent) or not SAFE_VALUE_RE.fullmatch(model):
        return None
    return agent, model


def fallback_chain(cfg: dict, agent: str) -> list[tuple[str, str, str]]:
    """설정 순서대로 (에이전트, 모델, effort). effort 는 대체 에이전트의 설정 effort 를 쓴다."""
    info = cfg.get("agents", {}).get(agent) or {}
    out: list[tuple[str, str, str]] = []
    for entry in info.get("fallback", []):
        parsed = parse_fallback(entry)
        if parsed is None:
            continue
        fa, fm = parsed
        _, f_eff = agent_defaults(cfg, fa)
        out.append((fa, fm, f_eff))
    return out


def session_mode(cfg: dict, role: str) -> str | None:
    """[sessions] 의 역할 값. 없거나 잘못된 값이면 None (도구의 예전 기본 동작)."""
    v = (cfg.get("sessions") or {}).get(role)
    return v if v in SESSION_MODES else None


def is_quota_failure(text: str) -> bool:
    return bool(text) and bool(QUOTA_RE.search(text))


def is_model_missing(text: str) -> bool:
    return bool(text) and bool(MODEL_MISSING_RE.search(text))


_PROVIDER_PREFIX_RE = re.compile(r"^[A-Za-z0-9_.-]+/")
_DATE_SUFFIX_RE = re.compile(r"[-@]\d{8}(?:v\d+)?$")
_CODEX_MODEL_LINE_RE = re.compile(r"^model\s*:\s*([A-Za-z0-9][A-Za-z0-9._/@-]*)\s*$", re.MULTILINE)
_MODEL_TOKEN_RE = r"[A-Za-z0-9](?:[A-Za-z0-9._/@-]*[A-Za-z0-9])?"
_MODEL_TOKEN_END = r"(?=$|[\s,;)}\]]|\.(?:$|\s))"
_AGY_MODEL_KEYS = (
    r"actual_model|actualmodel|resolved_model|resolvedmodel|"
    r"selected_model|selectedmodel|model_id|modelid|model_name|modelname|model"
)
_AGY_NON_MODEL_WORDS = frozenset({
    "none", "null", "nil", "true", "false", "unknown", "undefined",
    "error", "failed", "missing", "invalid", "not", "no", "empty",
    "unset", "unspecified", "n/a",
    "is", "are", "was", "were", "be", "been", "to", "from", "for", "of",
    "in", "on", "at", "by", "as", "with", "into", "that", "this", "the",
    "a", "an", "or", "and",
    "config", "name", "id", "selection", "override", "setting", "settings",
    "list", "info", "status", "type", "value", "field", "option", "arg", "flag",
})
_AGY_MODEL_RES = (
    # JSON / 따옴표 키: "model": "...", "model_id": "...", "modelName": "..."
    re.compile(
        rf"""(?i)(?<![A-Za-z0-9_.-])(?:"(?:{_AGY_MODEL_KEYS})"|'(?:{_AGY_MODEL_KEYS})')\s*:\s*(?:"({_MODEL_TOKEN_RE})"|'({_MODEL_TOKEN_RE})')"""
    ),
    # 키=값 · 키: 값: model=..., model="...", model: ..., model_id=...
    re.compile(
        rf"""(?i)(?<![A-Za-z0-9_.-])(?:{_AGY_MODEL_KEYS})\s*[:=]\s*(?:"({_MODEL_TOKEN_RE})"|'({_MODEL_TOKEN_RE})'|({_MODEL_TOKEN_RE}){_MODEL_TOKEN_END})"""
    ),
    # 문장형: Using model ..., Selected model "...", Resolved model ...
    re.compile(
        rf"""(?i)\b(?:using|selected|resolved|active|with)\s+model\s+(?:"({_MODEL_TOKEN_RE})"|'({_MODEL_TOKEN_RE})'|({_MODEL_TOKEN_RE}){_MODEL_TOKEN_END})"""
    ),
)


def _extract_agy_model(text: str) -> str | None:
    """AGY 로그/stderr 앞부분에서 실제로 사용한 모델 ID 를 추출한다 (HW-55). 모르면 None."""
    if not text:
        return None
    for line in text[:65536].splitlines():
        if "model" not in line.lower():
            continue
        for rx in _AGY_MODEL_RES:
            for m in rx.finditer(line):
                cand = next((g for g in m.groups() if g), "")
                if not cand:
                    continue
                if cand.lower() in _AGY_NON_MODEL_WORDS:
                    continue
                if not any(ch.isalpha() for ch in cand):
                    continue
                return cand
    return None


def normalize_model_id(name: str) -> str:
    """비교용 모델 이름: 소문자, 제공자 접두(`x/`) · 날짜 꼬리(`-20250101`) 제거."""
    n = (name or "").strip().lower()
    n = _PROVIDER_PREFIX_RE.sub("", n)
    return _DATE_SUFFIX_RE.sub("", n)


def model_mismatch(requested: str, actual: str | None) -> bool:
    """요청 모델과 도구가 밝힌 모델이 다른가. 부분 일치(예: 이름 뒤에 등급이 붙음)는 다른 것으로 본다.
    예외: 영문자만으로 된 짧은 별칭(예: 도구가 받는 계열 별칭)은 실제 이름의 '-' 조각 중 하나와 같으면 같은 것으로 본다."""
    if not requested or not actual:
        return False
    r, a = normalize_model_id(requested), normalize_model_id(actual)
    if r == a:
        return False
    if re.fullmatch(r"[a-z]+", r) and r in a.split("-"):
        return False
    return True


def reported_model(agent: str, stderr_text: str, stdout_text: str = "", log_text: str = "") -> str | None:
    """도구가 실제로 쓴다고 밝힌 모델 (codex 머리줄 `model: ...` · claude stream-json system 사건 · agy 로그). 모르면 None."""
    if agent == "codex":
        m = _CODEX_MODEL_LINE_RE.search((stderr_text or "")[:20000])
        return m.group(1) if m else None
    if agent == "claude":
        for line in (stdout_text or "").splitlines()[:50]:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "system" and isinstance(ev.get("model"), str):
                return ev["model"]
    if agent == "agy":
        src = log_text if (log_text and log_text.strip()) else stderr_text
        return _extract_agy_model(src or "")
    return None


_RISK_DECL_RE = re.compile(r"(?i)(?:\brisk|위험도)\s*[:：=]?\s*[`\"'*]*\s*(?:high|높음)(?![A-Za-z])")


def text_declares_high_risk(text: str, max_lines: int = 400) -> bool:
    """지시서 · 검토 지시에 '위험도 높음' · 'risk: high' 같은 고위험 표시가 있는가 (한도 초과 대체 전 확인용)."""
    return any(_RISK_DECL_RE.search(ln) for ln in (text or "").splitlines()[:max_lines])


def quota_notice(agent: str, model: str, nxt: tuple[str, str, str] | None, index: int, total: int) -> str:
    cur = f"{agent}:{model or '도구 기본'}"
    if nxt is None:
        return (f"한도 초과: {cur} — fallback 이 비어 있어 자동으로 낮추지 않는다 "
                f"(설정: python adapters/tools/harness_models.py set --agent {agent} --fallback <에이전트:모델> --apply)")
    return (f"한도 초과: {cur} → 설정 대체 {nxt[0]}:{nxt[1]} 로 다시 실행 ({index}/{total}, 다음 실행은 다시 주 모델부터)")


def approval_view(doc: dict) -> dict:
    """승인 대상만 남긴 agents.toml 내용 (model · effort · fallback · [sessions] 제외). role_state 와 같은 규칙."""
    reduced = {k: v for k, v in doc.items() if k != "sessions"}
    agents = reduced.get("agents")
    if isinstance(agents, dict):
        reduced["agents"] = {
            n: ({k: v for k, v in info.items() if k not in AGENT_OPTION_KEYS} if isinstance(info, dict) else info)
            for n, info in agents.items()
        }
    return reduced


# ── 검사 ────────────────────────────────────────────────────────────────────


def validate(cfg: dict) -> tuple[list[str], list[str]]:
    """(오류, 경고). 오류는 도구가 설정 값을 쓸 수 없는 것, 경고는 알려 주기만 하는 것."""
    errors = list(cfg.get("errors", []))
    warnings: list[str] = []
    raw = cfg.get("raw") or {}
    agents_raw = raw.get("agents", {})
    if raw and not isinstance(agents_raw, dict):
        errors.append("[agents] 가 표가 아니다")
        agents_raw = {}
    for name, info in (agents_raw or {}).items():
        if not isinstance(info, dict):
            errors.append(f"[agents.{name}] 가 표가 아니다")
            continue
        if not isinstance(info.get("family"), str) or not info.get("family", "").strip():
            warnings.append(f"[agents.{name}] family 가 없다 (분리 판단 · 승인에 필요)")
        for key in ("model", "effort"):
            if key in info:
                val = info[key]
                if not isinstance(val, str):
                    errors.append(f"[agents.{name}].{key} 는 문자열이어야 한다")
                elif val and not SAFE_VALUE_RE.fullmatch(val):
                    errors.append(f"[agents.{name}].{key} 는 영문 · 숫자 · . _ - 만: {val!r}")
        eff = info.get("effort")
        if isinstance(eff, str) and eff and eff not in COMMON_EFFORTS:
            warnings.append(f"[agents.{name}].effort '{eff}' 는 흔한 값({', '.join(COMMON_EFFORTS)})이 아니다 — 도구가 거부할 수 있다")
        elif name == "codex" and isinstance(eff, str) and eff in CODEX_AUDIT_UNSUPPORTED_EFFORTS:
            warnings.append(f"[agents.{name}].effort '{eff}' 는 codex_audit 에서 지원되지 않아 medium 으로 대체된다")
        if "fallback" in info:
            fb = info["fallback"]
            if not isinstance(fb, list):
                errors.append(f"[agents.{name}].fallback 은 목록이어야 한다")
            else:
                for entry in fb:
                    parsed = parse_fallback(entry)
                    if parsed is None:
                        errors.append(f"[agents.{name}].fallback 항목은 '에이전트:모델' 형식: {entry!r}")
                    elif parsed[0] not in agents_raw:
                        errors.append(f"[agents.{name}].fallback 의 에이전트 '{parsed[0]}' 가 [agents] 에 없다")
                    elif parsed == (name, info.get("model")):
                        warnings.append(f"[agents.{name}].fallback 에 주 모델 자신이 있다: {entry}")
        if name == "claude" and isinstance(info.get("model"), str) and CLAUDE_ALIAS_RE.fullmatch(info["model"]):
            warnings.append(f"[agents.{name}].model '{info['model']}' 은 짧은 별칭이라 최신이 아닌 판으로 풀릴 수 있다 — 전체 이름을 쓴다")
        if info.get("family") == HUMAN_FAMILY and any(info.get(k) for k in AGENT_OPTION_KEYS):
            warnings.append(f"[agents.{name}] 사람(human) 에이전트에는 model · effort · fallback 이 쓰이지 않는다")
        extra = sorted(set(info) - {"family", *AGENT_OPTION_KEYS})
        if extra:
            warnings.append(f"[agents.{name}] 모르는 키(승인 대상으로 취급): {', '.join(extra)}")
    sessions_raw = raw.get("sessions")
    if sessions_raw is not None:
        if not isinstance(sessions_raw, dict):
            errors.append("[sessions] 가 표가 아니다")
        else:
            for role, val in sessions_raw.items():
                if role not in SESSION_ROLES:
                    warnings.append(f"[sessions] 모르는 역할 '{role}' (implementer · reviewer 만 쓰인다)")
                elif val not in SESSION_MODES:
                    errors.append(f"[sessions].{role} 는 {' | '.join(SESSION_MODES)} 중 하나: {val!r}")
    return errors, warnings


def missing_slots(cfg: dict) -> list[str]:
    """하네스가 만드는 빈 자리 중 소비 설정에 없는 것 (값은 사용자가 채운다)."""
    out: list[str] = []
    for name, info in (cfg.get("agents") or {}).items():
        if info.get("family") == HUMAN_FAMILY:
            continue
        for key in AGENT_OPTION_KEYS:
            if not info["has"].get(key):
                out.append(f"agents.{name}.{key}")
    raw_sessions = (cfg.get("raw") or {}).get("sessions")
    if not isinstance(raw_sessions, dict):
        out.append("sessions")
    else:
        for role in SESSION_ROLES:
            if role not in raw_sessions:
                out.append(f"sessions.{role}")
    return out


# ── 쓰기 (해당 줄만 고침) ────────────────────────────────────────────────────


def toml_value(v: object) -> str:
    if isinstance(v, list):
        return "[" + ", ".join(json.dumps(x, ensure_ascii=False) for x in v) + "]"
    return json.dumps(v, ensure_ascii=False)


def _scan(code: str, depth: int) -> tuple[str, int]:
    """줄에서 따옴표 밖의 '#' 앞까지(코드 부분)와, 따옴표 밖 대괄호로 바뀐 깊이를 돌려준다."""
    out: list[str] = []
    quote = ""
    i = 0
    while i < len(code):
        ch = code[i]
        if quote:
            out.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < len(code):
                out.append(code[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in ('"', "'"):
            quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
            out.append(ch)
        i += 1
    return "".join(out), depth


def _split_key_path(path: str) -> list[str] | None:
    """`agents."my-agent"` 같은 점 경로를 따옴표를 풀어 나눈다. 형식이 틀리면 None."""
    parts: list[str] = []
    i, n = 0, len(path)
    while i < n:
        while i < n and path[i] in " \t":
            i += 1
        if i >= n:
            return None
        if path[i] in ('"', "'"):
            q = path[i]
            j = path.find(q, i + 1)
            if j < 0:
                return None
            parts.append(path[i + 1:j])
            i = j + 1
        else:
            j = i
            while j < n and (path[j].isalnum() or path[j] in "_-"):
                j += 1
            if j == i:
                return None
            parts.append(path[i:j])
            i = j
        while i < n and path[i] in " \t":
            i += 1
        if i < n:
            if path[i] != ".":
                return None
            i += 1
    return parts or None


_HEADER_LINE_RE = re.compile(r"^\s*\[(?!\[)(.*)\]\s*$")


def _header_path(line: str) -> list[str] | None:
    code, _ = _scan(line, 0)
    m = _HEADER_LINE_RE.match(code)
    return _split_key_path(m.group(1)) if m else None


def _line_kinds(lines: list[str]) -> list[str]:
    """줄마다 'header' · 'key' · 'cont'(여러 줄 배열의 이어진 줄) · 'other'."""
    kinds: list[str] = []
    depth = 0
    for ln in lines:
        if depth > 0:
            _, depth = _scan(ln, depth)
            kinds.append("cont")
            continue
        if _header_path(ln) is not None:
            kinds.append("header")
            continue
        code, _ = _scan(ln, 0)
        if "=" in code and code.strip() and not code.lstrip().startswith("#"):
            _, depth = _scan(code.split("=", 1)[1], 0)
            depth = max(depth, 0)
            kinds.append("key")
        else:
            kinds.append("other")
    return kinds


def _find_table(lines: list[str], header: str) -> tuple[int, int] | None:
    want = header.split(".")
    kinds = _line_kinds(lines)
    start = next((i for i, ln in enumerate(lines) if kinds[i] == "header" and _header_path(ln) == want), None)
    if start is None:
        return None
    end = next((j for j in range(start + 1, len(lines)) if kinds[j] == "header"), len(lines))
    return start, end


def _key_span(lines: list[str], start: int, end: int, key: str) -> tuple[int, int] | None:
    kinds = _line_kinds(lines)
    for i in range(start + 1, end):
        if kinds[i] != "key":
            continue
        code, _ = _scan(lines[i], 0)
        if _split_key_path(code.split("=", 1)[0].strip()) != [key]:
            continue
        j = i
        while j + 1 < end and kinds[j + 1] == "cont":
            j += 1
        return i, j
    return None


def set_table_keys(text: str, header: str, updates: dict[str, object | None]) -> str:
    """header 표의 키 줄만 고친다. 값이 None 이면 그 키 줄을 지운다. 표가 없으면 끝에 만든다.
    고치지 않는 줄은 줄 끝까지 바이트 그대로 둔다. 새 줄의 줄바꿈은 파일 전체가 CRLF 일 때만 CRLF, 그 밖은 LF."""
    raw_lines = text.splitlines(keepends=True)
    bodies = [ln.rstrip("\r\n") for ln in raw_lines]
    ends = [ln[len(b):] for ln, b in zip(raw_lines, bodies)]
    all_crlf = bool(raw_lines) and all(e == "\r\n" for e in ends if e) and any(ends)
    eol = "\r\n" if all_crlf else "\n"
    if raw_lines and not ends[-1]:
        ends[-1] = eol  # 마지막 줄에 줄바꿈이 없으면 붙인다
    span = _find_table(bodies, header)
    if span is None:
        new_keys = [f"{k} = {toml_value(v)}" for k, v in updates.items() if v is not None]
        if not new_keys:
            return text
        while bodies and not bodies[-1].strip():
            bodies.pop()
            ends.pop()
        add = ([""] if bodies else []) + [f"[{header}]", *new_keys]
        bodies += add
        ends += [eol] * len(add)
    else:
        for key, val in updates.items():
            start, end = _find_table(bodies, header) or span
            ks = _key_span(bodies, start, end, key)
            if ks is not None:
                i, j = ks
                indent = re.match(r"^\s*", bodies[i]).group(0)
                line_end = ends[j]
                if val is None:
                    del bodies[i:j + 1]
                    del ends[i:j + 1]
                else:
                    bodies[i:j + 1] = [f"{indent}{key} = {toml_value(val)}"]
                    ends[i:j + 1] = [line_end or eol]
            elif val is not None:
                kinds = _line_kinds(bodies)
                insert_at = start + 1
                for k in range(start + 1, end):
                    if kinds[k] in ("key", "cont"):
                        insert_at = k + 1
                bodies.insert(insert_at, f"{key} = {toml_value(val)}")
                ends.insert(insert_at, eol)
    return "".join(b + e for b, e in zip(bodies, ends))


def apply_updates(text: str, agent_updates: dict[str, dict[str, object | None]],
                  session_updates: dict[str, object | None]) -> str:
    out = text
    for name, upd in agent_updates.items():
        if upd:
            out = set_table_keys(out, f"agents.{name}", upd)
    if session_updates:
        out = set_table_keys(out, "sessions", session_updates)
    return out


def slot_updates(cfg: dict) -> tuple[dict[str, dict[str, object]], dict[str, object]]:
    agent_upd: dict[str, dict[str, object]] = {}
    sess_upd: dict[str, object] = {}
    defaults = {"model": "", "effort": "", "fallback": []}
    for slot in missing_slots(cfg):
        parts = slot.split(".")
        if parts[0] == "agents":
            agent_upd.setdefault(parts[1], {})[parts[2]] = defaults[parts[2]]
        elif slot == "sessions":
            sess_upd.update({r: "auto" for r in SESSION_ROLES})
        else:
            sess_upd[parts[1]] = "auto"
    return agent_upd, sess_upd


def _operational_view(doc: dict) -> dict:
    agents = doc.get("agents") if isinstance(doc.get("agents"), dict) else {}
    view = {"agents": {n: {k: info[k] for k in AGENT_OPTION_KEYS if k in info}
                       for n, info in agents.items() if isinstance(info, dict)}}
    if "sessions" in doc:
        view["sessions"] = doc["sessions"]
    return view


def verify_rewrite(before: str, after: str, agent_updates: dict | None = None,
                   session_updates: dict | None = None) -> str | None:
    """새 내용이 TOML 로 읽히고, 승인 대상(family 등)이 그대로이며, 운용 값은 요청한 것만 바뀌었는지. 문제면 이유."""
    try:
        doc_b = tomllib.loads(before.replace("\r\n", "\n")) if before.strip() else {}
        doc_a = tomllib.loads(after.replace("\r\n", "\n"))
    except tomllib.TOMLDecodeError as e:
        return f"고친 내용이 TOML 로 읽히지 않는다: {e}"
    if approval_view(doc_b) != approval_view(doc_a):
        return "승인 대상(family · 에이전트 목록 등)이 바뀌게 된다 — 이 도구는 그 값을 바꾸지 않는다"
    if agent_updates is not None or session_updates is not None:
        want = json.loads(json.dumps(_operational_view(doc_b), default=str))
        for name, upd in (agent_updates or {}).items():
            slot = want["agents"].setdefault(name, {})
            for k, v in upd.items():
                if v is None:
                    slot.pop(k, None)
                else:
                    slot[k] = v
        if session_updates:
            sess = want.setdefault("sessions", {})
            if not isinstance(sess, dict):
                return "[sessions] 가 표가 아니다"
            for k, v in session_updates.items():
                if v is None:
                    sess.pop(k, None)
                else:
                    sess[k] = v
        got = json.loads(json.dumps(_operational_view(doc_a), default=str))
        if got != want:
            return "요청하지 않은 운용 값(model · effort · fallback · [sessions])까지 바뀌게 된다 — 저장하지 않는다"
    return None


def unified_diff(before: str, after: str, path: str) -> str:
    return "".join(difflib.unified_diff(before.replace("\r\n", "\n").splitlines(keepends=True),
                                        after.replace("\r\n", "\n").splitlines(keepends=True),
                                        fromfile=f"a/{path}", tofile=f"b/{path}"))


def write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".agents-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ── 모델 목록 · 확인 ─────────────────────────────────────────────────────────


def _load_find_cli():
    """공통 실행 파일 탐색 모듈 (WO-H246, 같은 폴더 find_cli.py)."""
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import find_cli  # type: ignore

    return find_cli


def default_bin(agent: str) -> str:
    return _load_find_cli().find_cli(agent).path or agent


def _exe(bin_path: str) -> list[str]:
    return [sys.executable, bin_path] if bin_path.endswith(".py") else [bin_path]


CLAUDE_LOG_FILES = 200
CLAUDE_LOG_TAIL = 256 * 1024
CLAUDE_ALIAS_RE = re.compile(r"[A-Za-z]+")


def claude_log_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


def _answered_model(raw: bytes) -> str | None:
    """기록 한 줄에서 실제로 답한 모델 이름만 꺼낸다. 답이 아니거나 깨진 줄은 None."""
    if b'"assistant"' not in raw or b'"model"' not in raw:
        return None
    try:
        ev = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    msg = ev.get("message") if isinstance(ev, dict) and ev.get("type") == "assistant" else None
    name = msg.get("model") if isinstance(msg, dict) else None
    return name if isinstance(name, str) and SAFE_VALUE_RE.fullmatch(name) else None


def _file_models(p: Path) -> list[str]:
    """한 기록 파일의 모델 이름(최근 순). 끝부분만 보고, 거기 답이 없으면(큰 첨부 · 긴 줄) 처음부터 줄 단위로 읽는다."""
    with open(p, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        fh.seek(max(0, size - CLAUDE_LOG_TAIL))
        found = [n for n in map(_answered_model, fh.read().splitlines()) if n]
        if not found and size > CLAUDE_LOG_TAIL:
            fh.seek(0)
            found = [n for n in map(_answered_model, fh) if n]
    return list(dict.fromkeys(reversed(found)))


def recent_claude_models(root: Path | None = None) -> list[str]:
    """이 PC 의 Claude Code 기록에서 실제로 답한 모델 이름만 최근 순으로 모은다 (WO-H247).

    Claude Code 는 목록 명령이 없고 짧은 별칭은 최신이 아닌 판으로 풀릴 수 있다. 대화 내용은 쓰지 않고 답한 모델 이름만 읽는다.
    """
    base = root if root is not None else claude_log_dir()
    files: list[tuple[float, Path]] = []
    try:
        for dirpath, _dirs, names in os.walk(base):
            for n in names:
                if n.endswith(".jsonl"):
                    p = Path(dirpath) / n
                    try:
                        files.append((p.stat().st_mtime, p))
                    except OSError:
                        continue
    except OSError:
        return []
    files.sort(key=lambda x: x[0], reverse=True)
    out: list[str] = []
    for _mt, p in files[:CLAUDE_LOG_FILES]:
        try:
            names_in_file = _file_models(p)
        except OSError:
            continue
        out += [n for n in names_in_file if n not in out]
    return out


def list_models(agent: str, bin_path: str, timeout: int = 60, cli_result=None) -> tuple[list[str] | None, str]:
    """도구가 목록 명령을 주면 (모델들, 출처). 목록 명령이 없거나 실패하면 (None, 이유)."""
    if agent in ("codex", "agy") and cli_result is not None and cli_result.path is None:
        return None, _load_find_cli().format_not_found(agent, cli_result, option_hint="--bin <실행 파일 경로>")
    if agent == "codex":
        argv = [*_exe(bin_path), "debug", "models"]
    elif agent == "agy":
        argv = [*_exe(bin_path), "models"]
    elif agent == "claude":
        found = recent_claude_models()
        if found:
            return found, "이 PC 에서 최근 실제로 답한 모델"
        return None, "claude 는 목록 명령이 없고 이 PC 의 사용 기록도 없다 — --probe <전체 이름> 으로 한 번 호출해 확인한다"
    else:
        return None, f"{agent} 는 목록 명령이 없다 — --probe <모델> 로 한 번 호출해 확인한다"
    try:
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"목록 명령 실패: {e.__class__.__name__}: {e}"
    if p.returncode != 0:
        return None, f"목록 명령 실패 (종료 {p.returncode}): {(p.stderr or '').strip()[-200:]}"
    if agent == "codex":
        try:
            doc = json.loads(p.stdout)
        except json.JSONDecodeError:
            return None, "목록 출력이 JSON 이 아니다"
        items = doc.get("models", []) if isinstance(doc, dict) else []
        names = [m.get("slug") for m in items if isinstance(m, dict) and isinstance(m.get("slug"), str)
                 and m.get("visibility", "list") != "hide"]
        return names, " ".join(argv[-2:])
    names = []
    for line in p.stdout.splitlines():
        first = line.strip().split("\t", 1)[0].split()[0] if line.strip() else ""
        if first and SAFE_VALUE_RE.fullmatch(first) and not first.lower().startswith("fetching"):
            names.append(first)
    return names, "models"


def probe_model(agent: str, model: str, bin_path: str, timeout: int = 180, cli_result=None) -> tuple[bool, str]:
    """한 번의 짧은 호출로 모델을 쓸 수 있는지 본다 (목록 명령이 없을 때만 사용자 요청으로)."""
    if cli_result is not None and cli_result.path is None:
        return False, _load_find_cli().format_not_found(agent, cli_result, option_hint="--bin <실행 파일 경로>")
    prompt = "Reply with exactly: OK"
    with tempfile.TemporaryDirectory(prefix="models-probe-") as tmp:
        if agent == "codex":
            argv = [*_exe(bin_path), "exec", "-s", "read-only", "-m", model, "--skip-git-repo-check", "-C", tmp, "-"]
            stdin_text = prompt
        elif agent == "claude":
            argv = [*_exe(bin_path), "-p", "--model", model, "--no-session-persistence", "--tools", "Read",
                    "--permission-mode", "dontAsk"]
            stdin_text = prompt
        elif agent == "agy":
            argv = [*_exe(bin_path), "-p", prompt, "--model", model, "--print-timeout", f"{max(10, timeout - 10)}s"]
            stdin_text = ""
        else:
            return False, f"확인 방법을 모르는 에이전트: {agent}"
        try:
            p = subprocess.run(argv, cwd=tmp, input=stdin_text, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, f"호출 실패: {e.__class__.__name__}: {e}"
    text = (p.stdout or "") + (p.stderr or "")
    if p.returncode == 0:
        return True, "응답 받음"
    if is_model_missing(text):
        return False, "도구가 모델을 찾지 못함"
    if is_quota_failure(text):
        return False, "한도에 걸려 확인 못 함 (모델 유무는 모름)"
    return False, f"종료 {p.returncode}: {text.strip()[-200:]}"


# ── 설명 ────────────────────────────────────────────────────────────────────


def describe_session(cfg: dict) -> list[str]:
    impl = session_mode(cfg, "implementer")
    rev = session_mode(cfg, "reviewer")
    impl_txt = {
        None: "설정 없음 → 예전처럼 매 회차 새 세션",
        "auto": "auto → 이어 쓸 수 있는 도구면 이어서, 같은 원인으로 두 번 연속 거부 · 모델이 바뀌면 새 세션",
        "continue": "continue → 이어서 (같은 원인 두 번 연속 거부 · 모델이 바뀌면 새 세션)",
        "new": "new → 매 회차 새 세션",
    }[impl]
    rev_txt = {
        None: "설정 없음 → 새 세션",
        "auto": "auto → 새 세션",
        "continue": "continue → 감싸개(review_run)는 새 세션으로만 실행한다",
        "new": "new → 새 세션",
    }[rev]
    return [f"  구현자: {impl_txt}", f"  검토자: {rev_txt}", "  최종 PASS 검토는 설정과 상관없이 늘 새 세션이다"]


def describe_limits(cfg: dict) -> list[str]:
    lines = ["한도에 걸리면 이렇게 됩니다:"]
    shown = False
    for name, info in (cfg.get("agents") or {}).items():
        if info.get("family") == HUMAN_FAMILY:
            continue
        shown = True
        model = info.get("model") or ("지금 세션 모델" if name == "claude" else "도구 기본 모델")
        chain = fallback_chain(cfg, name)
        if chain:
            steps = " → ".join(f"{a}:{m}" for a, m, _ in chain)
            lines.append(f"  {name} ({model}): 한 줄 알림 뒤 {steps} 순서로 다시 실행. 고위험 변경이면 바꾸기 전에 묻는다. "
                         "다음 실행은 다시 주 모델부터")
        else:
            lines.append(f"  {name} ({model}): 멈추고 알린다 — 자동으로 낮추지 않는다")
    if not shown:
        lines.append("  (모델을 쓰는 에이전트가 등록되어 있지 않다)")
    lines.append("  모델이 바뀌었거나 사라졌으면 한 번 알리기만 하고 자동으로 올리거나 바꾸지 않는다")
    return lines


def render_show(cfg: dict) -> str:
    out = [f"설정 파일: {cfg['path']}" + ("" if cfg["exists"] else " (없음)")]
    for name, info in (cfg.get("agents") or {}).items():
        fb = ", ".join(info.get("fallback") or []) or "-"
        out.append(f"  [{name}] family={info.get('family') or '-'} model={info.get('model') or '(빈 값)'} "
                   f"effort={info.get('effort') or '(빈 값)'} fallback={fb}")
    out.append("세션:")
    out += describe_session(cfg)
    errors, warnings = validate(cfg)
    for e in errors:
        out.append(f"오류: {e}")
    for w in warnings:
        out.append(f"경고: {w}")
    slots = missing_slots(cfg)
    if slots:
        out.append(f"빠진 설정 자리: {', '.join(slots)} (추가: slots --apply, 값은 사용자가 채운다)")
    out += describe_limits(cfg)
    return "\n".join(out)


# ── CLI ─────────────────────────────────────────────────────────────────────


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        print(f"인자 오류: {message}", file=sys.stderr)
        sys.exit(2)


def _save(path: Path, before: str, after: str, apply: bool, agent_updates: dict | None = None,
          session_updates: dict | None = None) -> int:
    if after == before:
        print("바뀔 것 없음")
        return 0
    reason = verify_rewrite(before, after, agent_updates or {}, session_updates or {})
    if reason:
        print(f"거부: {reason}", file=sys.stderr)
        return 1
    rel = "config/agents.toml"
    print(unified_diff(before, after, rel), end="")
    new_cfg = _cfg_from_text(after, path)
    errors, warnings = validate(new_cfg)
    for w in warnings:
        print(f"경고: {w}")
    if errors:
        for e in errors:
            print(f"오류: {e}", file=sys.stderr)
        print("저장하지 않음: 고친 뒤 내용에 오류가 있다", file=sys.stderr)
        return 1
    print("\n".join(describe_limits(new_cfg)))
    if not apply:
        print("저장하지 않음 (미리보기). 저장하려면 같은 명령에 --apply 를 붙인다")
        return 0
    write_bytes_atomic(path, after.encode("utf-8"))
    print(f"저장함: {path} — family 는 그대로라 역할 승인은 다시 받지 않아도 된다. 확인 후 커밋한다")
    return 0


def _cfg_from_text(text: str, path: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="agents-view-") as tmp:
        p = Path(tmp) / "agents.toml"
        p.write_bytes(text.encode("utf-8"))
        cfg = load_config(p)
    cfg["path"] = str(path)
    cfg["exists"] = True
    return cfg


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
    ap = _Parser(description="모델 · 세션 설정 (config/agents.toml)")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG), help="agents.toml 경로 (기본: 이 저장소 config/agents.toml)")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("show")
    sub.add_parser("check")
    pm = sub.add_parser("models")
    pm.add_argument("--agent", required=True)
    pm.add_argument("--bin", default="")
    pm.add_argument("--probe", action="append", default=[], help="목록 명령이 없을 때 한 번 호출해 볼 모델")
    ps = sub.add_parser("set")
    ps.add_argument("--agent", default="")
    ps.add_argument("--model", default=None)
    ps.add_argument("--effort", default=None)
    ps.add_argument("--fallback", action="append", default=None, help="'에이전트:모델' (여러 번, 순서대로)")
    ps.add_argument("--clear-fallback", action="store_true")
    ps.add_argument("--session-implementer", choices=SESSION_MODES, default=None)
    ps.add_argument("--session-reviewer", choices=SESSION_MODES, default=None)
    ps.add_argument("--apply", "--yes", dest="apply", action="store_true", help="실제로 저장 (없으면 미리보기)")
    pl = sub.add_parser("slots")
    pl.add_argument("--apply", "--yes", dest="apply", action="store_true")
    pl.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    path = Path(args.config)
    cfg = load_config(path)
    cmd = args.cmd or "show"

    if cmd == "show":
        print(render_show(cfg))
        return 0
    if cmd == "check":
        errors, warnings = validate(cfg)
        for w in warnings:
            print(f"경고: {w}")
        for e in errors:
            print(f"오류: {e}")
        print("검사 통과" if not errors else f"검사 실패 {len(errors)}건")
        return 0 if not errors else 1
    if cmd == "models":
        fc = _load_find_cli()
        cli_res = fc.find_cli(args.agent, explicit=args.bin)
        bin_path = cli_res.path or args.bin or args.agent
        configured = [m for m in [agent_defaults(cfg, args.agent)[0]] if m]
        configured += [m for a, m, _ in fallback_chain(cfg, args.agent) if a == args.agent]
        names, src = list_models(args.agent, bin_path, cli_result=cli_res)
        if names is not None:
            print(f"{args.agent} 에서 쓸 수 있는 모델 ({src}, {len(names)}개):")
            for n in names:
                print(f"  {n}")
            if args.agent == "claude":
                print("참고: 써 본 적 없는 모델은 여기 없다 — 새 모델은 --probe <전체 이름> 으로 확인한다. "
                      "짧은 별칭은 최신이 아닌 판으로 풀릴 수 있으니 전체 이름을 쓴다")
            for m in configured:
                if m not in names:
                    print(f"알림: 설정 모델 '{m}' 이 목록에 없다 — 자동으로 바꾸지 않는다 (사라졌거나 이름이 바뀌었을 수 있다)")
        else:
            print(f"목록 없음: {src}")
        for m in args.probe:
            if not SAFE_VALUE_RE.fullmatch(m):
                print(f"인자 오류: 모델 이름은 영문 · 숫자 · . _ - 만: {m}", file=sys.stderr)
                return 2
            ok, why = probe_model(args.agent, m, bin_path, cli_result=cli_res)
            print(f"확인 {args.agent}:{m}: {'쓸 수 있음' if ok else '쓸 수 없음'} ({why})")
        return 0
    if not cfg["exists"]:
        print(f"오류: 설정 파일이 없다: {path}", file=sys.stderr)
        return 2
    if cfg["errors"]:
        for e in cfg["errors"]:
            print(f"오류: {e}", file=sys.stderr)
        return 2
    before = path.read_bytes().decode("utf-8")
    if cmd == "slots":
        agent_upd, sess_upd = slot_updates(cfg)
        if args.json:
            print(json.dumps({"missing": missing_slots(cfg)}, ensure_ascii=False))
            if not args.apply:
                return 0
        after = apply_updates(before, agent_upd, sess_upd)
        return _save(path, before, after, args.apply, agent_upd, sess_upd)
    # set
    agent_upd: dict[str, dict[str, object | None]] = {}
    if args.model is not None or args.effort is not None or args.fallback is not None or args.clear_fallback:
        if not args.agent:
            print("인자 오류: --model · --effort · --fallback 에는 --agent 가 필요하다", file=sys.stderr)
            return 2
        if args.agent not in cfg["agents"]:
            print(f"거부: 에이전트 '{args.agent}' 가 등록되어 있지 않다 — config/agents.toml 에 직접 등록한다 (옛 roles.py 는 제거됨)",
                  file=sys.stderr)
            return 1
        upd: dict[str, object | None] = {}
        for key, val in (("model", args.model), ("effort", args.effort)):
            if val is not None:
                if val and not SAFE_VALUE_RE.fullmatch(val):
                    print(f"인자 오류: --{key} 는 영문 · 숫자 · . _ - 만: {val}", file=sys.stderr)
                    return 2
                upd[key] = val
        if args.clear_fallback and args.fallback:
            print("인자 오류: --fallback 과 --clear-fallback 은 함께 쓸 수 없다", file=sys.stderr)
            return 2
        if args.clear_fallback:
            upd["fallback"] = []
        elif args.fallback is not None:
            for entry in args.fallback:
                if parse_fallback(entry) is None:
                    print(f"인자 오류: --fallback 은 '에이전트:모델' 형식: {entry}", file=sys.stderr)
                    return 2
            upd["fallback"] = list(args.fallback)
        agent_upd[args.agent] = upd
    sess_upd: dict[str, object | None] = {}
    if args.session_implementer:
        sess_upd["implementer"] = args.session_implementer
    if args.session_reviewer:
        sess_upd["reviewer"] = args.session_reviewer
    if not agent_upd and not sess_upd:
        print("인자 오류: 바꿀 값이 없다 (--model · --effort · --fallback · --session-*)", file=sys.stderr)
        return 2
    after = apply_updates(before, agent_upd, sess_upd)
    return _save(path, before, after, args.apply, agent_upd, sess_upd)


if __name__ == "__main__":
    sys.exit(main())
