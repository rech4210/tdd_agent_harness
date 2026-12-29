"""한 번의 AI 실행이 새로 쓴 토큰을 그 도구가 남긴 기록에서 읽는다 (WO-H252, 현황판 표시용). 표준 라이브러리 전용.

합계(total) = 새로 읽은 입력 + 출력. 다시 읽은 캐시는 cache_read 로만 적는다. 이어서 하는 세션은 이번 실행에서 쓴 만큼만 센다.
도구가 스스로 밝힌 세션 번호로만 찾는다. 번호를 모르면 비슷한 것을 찾지 않고 None 을 준다. 예외를 내지 않는다.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterator, Sequence
from datetime import datetime
from pathlib import Path

_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_CODEX_SID = re.compile(rf"^session id:\s*({_UUID})\s*$", re.MULTILINE)
_AGY_NEW = re.compile(rf"Created conversation ({_UUID})")
_EFFORT_CONFIG = "model_reasoning_effort="
MAX_SECONDS = 5.0  # 이보다 오래 걸리면 모름으로 두고 실행을 붙잡지 않는다


def known_tool(argv: Sequence[str]) -> bool:
    """옵션의 뜻을 아는 도구를 직접 부르는가."""
    return bool(argv) and re.sub(r"\.(exe|cmd|bat)$", "", re.split(r"[\\/]", argv[0])[-1].lower()) in ("codex", "agy", "claude")


def model_effort(argv: Sequence[str]) -> tuple[str, str]:
    """실제로 실행할 명령에서 (모델, 노력 강도). 적혀 있지 않으면 빈 문자열.

    뜻을 아는 도구를 직접 부를 때만 읽는다. 다른 프로그램의 -m 은 지시문일 수도 있다.
    """
    model = effort = ""
    if not known_tool(argv):
        return model, effort
    for i, tok in enumerate(argv):
        nxt = argv[i + 1] if i + 1 < len(argv) else ""
        if tok in ("-m", "--model"):
            model = nxt
        elif tok.startswith("--model="):
            model = tok[8:]
        elif tok == "--effort":
            effort = nxt
        elif tok.startswith("--effort="):
            effort = tok[9:]
        elif tok.startswith(_EFFORT_CONFIG):
            effort = tok[len(_EFFORT_CONFIG):].strip("\"'")
    return model, effort


def _result(new_input: int, output: int, cache_read: int) -> dict[str, int]:
    return {"input": new_input, "output": output, "cache_read": cache_read, "total": new_input + output}


def _json(line: str) -> dict:
    try:
        row = json.loads(line)
    except ValueError:
        return {}
    return row if isinstance(row, dict) else {}


def _rows(path: Path, needle: str) -> Iterator[dict]:
    """needle 이 든 줄만 해석한다 (기록 하나가 수백 MB 일 수 있다)."""
    with path.open(encoding="utf-8", errors="replace") as fh:
        yield from (_json(line) for line in fh if needle in line)


def _when(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _codex(stdout: str, stderr: str, resumed: str, started: datetime, home: Path) -> dict[str, int] | None:
    m = _CODEX_SID.search(stderr[:4000])  # 머리말에만 찍힌다. 뒤쪽은 작업 내용이다
    first = _json(stdout.lstrip().split("\n", 1)[0])  # --json 출력의 첫 줄
    sid = m.group(1) if m else str(first.get("thread_id") or "") if first.get("type") == "thread.started" else resumed
    if not re.fullmatch(_UUID, sid):
        return None
    base = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    path = next((base / "sessions").rglob(f"rollout-*{sid}.jsonl"), None)
    if path is None:
        return None
    before, last = (0, 0, 0), None
    for row in _rows(path, '"token_count"'):
        info = (row.get("payload") or {}).get("info") or {}
        use, when = info.get("total_token_usage"), _when(row.get("timestamp"))
        if not isinstance(use, dict) or when is None:
            continue
        cached = int(use.get("cached_input_tokens") or 0)
        now = (int(use["input_tokens"]) - cached, int(use["output_tokens"]), cached)
        if when < started:
            before = now
        else:
            last = now
    if last is None or any(b > a for a, b in zip(last, before)):
        return None
    return _result(*(a - b for a, b in zip(last, before)))


def _agy(stdout: str, log: str, resumed: str, started: datetime, home: Path) -> dict[str, int] | None:
    m = _AGY_NEW.search(log)
    sid = m.group(1) if m else str(_json(stdout.strip()).get("conversation_id") or resumed)
    if not re.fullmatch(_UUID, sid):
        return None
    started = started.replace(microsecond=0)  # 이 도구는 초 단위로 적는다
    mine, seen, sums = m is not None, False, [0, 0, 0]
    for row in _rows(home / ".gemini/antigravity-cli/brain" / sid / ".system_generated/logs/transcript.jsonl", '"created_at"'):
        if row.get("type") == "USER_INPUT" and not mine:
            # 새로 만든 대화인지 모르면 이번 지시부터 센다. 이어서 하는 대화에서 같은 초의 지시는 앞 실행의 것일 수 있다
            when = _when(row.get("created_at"))
            mine = when is not None and (when > started or (when == started and sid != resumed))
        elif mine and row.get("output_tokens") is not None:
            seen = True
            for k, key in enumerate(("input_tokens", "output_tokens", "cache_read_tokens")):
                sums[k] += int(row.get(key) or 0)
    return _result(*sums) if seen else None


def _claude(stdout: str) -> dict[str, int] | None:
    for line in reversed(stdout.splitlines()):
        row = _json(line) if '"usage"' in line else {}
        use = row.get("usage") if row.get("type") == "result" else None
        if isinstance(use, dict):
            new = int(use["input_tokens"]) + int(use.get("cache_creation_input_tokens") or 0)
            return _result(new, int(use["output_tokens"]), int(use.get("cache_read_input_tokens") or 0))
    return None


def measure(
    agent: str,
    *,
    started: datetime,
    stdout: str = "",
    stderr: str = "",
    log: Path | None = None,
    resumed: str = "",
    home: Path | None = None,
) -> dict[str, int] | None:
    """이 실행이 쓴 토큰. 모르거나 MAX_SECONDS 안에 못 읽으면 None.

    started 는 프로세스를 띄우기 직전의 시각(시간대 포함), resumed 는 이어서 한 세션 번호다.
    """
    out: list[dict[str, int] | None] = [None]

    def read() -> None:
        try:
            base = home or Path.home()
            if agent == "claude":
                out[0] = _claude(stdout)
            elif agent == "codex":
                out[0] = _codex(stdout, stderr, resumed, started, base)
            elif agent == "agy":
                said = log.read_text(encoding="utf-8", errors="replace") if log is not None and log.is_file() else ""
                out[0] = _agy(stdout, said, resumed, started, base)
        except Exception:
            pass

    try:
        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(MAX_SECONDS)
        return None if t.is_alive() else out[0]
    except Exception:
        return None
