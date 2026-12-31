"""작업 현황판의 실행 기록 (WO-H251). 표준 라이브러리 전용.

저장소 밖 `~/.agent-harness/live/<저장소 지문>/runs.jsonl` 에만 덧붙인다. 저장소 안에 두면 권한 검사와
검토의 변경 감시에 걸리고, 그 예외가 다시 구멍이 된다. 공식 원장은 건드리지 않고 판정은 이 기록을 쓰지 않는다.
기록에 실패해도 예외를 내지 않는다.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
import sys
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path

_HARNESS_DIR = str(Path(__file__).resolve().parent)
if _HARNESS_DIR not in sys.path:
    sys.path.insert(0, _HARNESS_DIR)

from events import now_utc, resolve_ledger_root  # noqa: E402

PARENT_ENV = "HARNESS_PARENT_RUN"
ROOT_ENV = "HARNESS_LIVE_ROOT"  # 처음 부른 저장소
SCOPE_ENV = "HARNESS_LIVE_SCOPE"  # 그 작업자가 일하는 폴더. 이 밖의 저장소는 자기 기록에 적는다
DISABLE_ENV = "HARNESS_LIVE_DISABLE"
DIR_ENV = "HARNESS_LIVE_DIR"
MAX_TEXT_LEN = 120
MAX_REASON_LEN = 160
LOCK_WAIT_SECONDS = 2.0
VALID_STATUSES = frozenset({"ok", "fail", "timeout"})
_RUN_ID_RE = re.compile(r"[0-9a-f]{16}")
SESSION_RE = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_WS_RE = re.compile(r"\s+")
_WRITE_LOCK = threading.Lock()
_PATHS: dict[str, Path] = {}


def resolve_live_root(root: Path | str) -> Path:
    """연결된 git 작업 트리면 주 작업 트리를, 아니면 그 폴더를 돌려준다."""
    base = Path(root).resolve()
    try:
        return resolve_ledger_root(base)[0].resolve()
    except Exception:
        return base


def _disabled(env: Mapping[str, str] | None = None) -> bool:
    """환경 변수로 실행 기록이 꺼져 있는가."""
    used = os.environ if env is None else env
    return str(used.get(DISABLE_ENV, "")).strip().lower() in ("1", "true", "yes")


def live_runs_path(root: Path | str, env: Mapping[str, str] | None = None) -> Path:
    """root 저장소의 기록 파일 경로."""
    used = os.environ if env is None else env
    override = str(used.get(DIR_ENV, "")).strip()
    base_dir = Path(override) if override else (Path.home() / ".agent-harness" / "live")
    key = os.path.normcase(str(resolve_live_root(root)))
    return base_dir / hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:16] / "runs.jsonl"


def register(root: Path | str, env: Mapping[str, str] | None = None) -> Path:
    """기록 폴더에 어느 프로젝트인지 적어 두고(처음 한 번) 그 폴더를 돌려준다. 현황판 하나가 모든 프로젝트를 찾는 단서다."""
    folder = live_runs_path(root, env=env).parent
    if _disabled(env):
        return folder
    note = folder / "project.json"
    if not note.exists():
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f"project.{uuid.uuid4().hex[:8]}.tmp"
        tmp.write_text(json.dumps({"root": str(resolve_live_root(root))}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, note)
    return folder


def _lead(env: Mapping[str, str]) -> dict[str, str] | None:
    """일을 맡긴 채팅 세션. 도구가 알려 준 번호만 쓴다. 오케스트레이터 루트 대화를 서브에이전트 ID 보다 먼저 본다."""
    for tool, key in (
        ("codex", "CODEX_THREAD_ID"),
        ("claude", "CLAUDE_CODE_SESSION_ID"),
        ("agy", "AGY_CONVERSATION_ID"),
        ("agy", "ANTIGRAVITY_ROOT_CONVERSATION_ID"),
        ("agy", "ANTIGRAVITY_CONVERSATION_ID"),
        ("agy", "AGY_SESSION_ID"),
    ):
        if SESSION_RE.fullmatch(env.get(key) or ""):
            return {"tool": tool, "id": env[key].lower()}
    return None


def _place(root: Path | str, env: Mapping[str, str]) -> tuple[str | None, Path]:
    """(부모 번호, 적을 파일). 부른 쪽이 정해 준 폴더 안에서 도는 실행만 부른 쪽 기록에 잇는다."""
    parent, origin, scope = (env.get(k) or "" for k in (PARENT_ENV, ROOT_ENV, SCOPE_ENV))
    own = live_runs_path(root, env=env)
    if not (_RUN_ID_RE.fullmatch(parent) and origin and scope):
        return None, own
    origin_path = live_runs_path(origin, env=env)
    if origin_path != own and not Path(root).resolve().is_relative_to(Path(scope).resolve()):
        return None, own
    return parent, origin_path


def process_started(pid: int) -> str | None:
    """지금 도는 프로세스의 시작 때를 나타내는 값. 끝났거나 알 수 없으면 None (번호 재사용도 가려낸다)."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            raw = k32.OpenProcess(0x1000, False, pid)
            if not raw:
                return None
            handle = wintypes.HANDLE(raw)
            try:
                t = [wintypes.FILETIME() for _ in range(4)]
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
                    return None
                if not k32.GetProcessTimes(handle, *(ctypes.byref(x) for x in t)):
                    return None
                return str((t[0].dwHighDateTime << 32) + t[0].dwLowDateTime)
            finally:
                k32.CloseHandle(handle)
        proc = Path(f"/proc/{pid}/stat")
        if not proc.exists():
            if Path("/proc/self").exists():
                return None
            os.kill(pid, 0)  # /proc 이 없는 곳(macOS): 도는지만 안다
            return "alive"
        fields = proc.read_text(encoding="ascii", errors="replace").rsplit(")", 1)[1].split()
        return None if fields[0] in ("Z", "X") else fields[19]
    except Exception:
        return None


@contextlib.contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """여러 프로세스가 한 줄씩 적게 한다. 2초 안에 못 얻으면 OSError 로 그 줄만 버린다."""
    with open(path, "a+b") as fh:
        limit = time.monotonic() + LOCK_WAIT_SECONDS
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > limit:
                    raise
                time.sleep(0.005)
        try:
            yield
        finally:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _append(path: Path, record: dict[str, object]) -> None:
    payload = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8", "replace")
    path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_LOCK, _file_lock(path.with_name("runs.lock")), open(path, "a+b") as fh:
        here, opened = os.lstat(path), os.fstat(fh.fileno())
        if not stat.S_ISREG(here.st_mode) or opened.st_nlink != 1 or here.st_ino != opened.st_ino:
            raise OSError("기록 파일이 다른 파일로 이어져 있다")  # 링크로 바꿔치기해 공식 원장에 쓰게 하는 길을 막는다
        if fh.seek(0, os.SEEK_END):
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) != b"\n":
                payload = b"\n" + payload  # 앞 기록이 쓰다 끊겼어도 이번 줄은 살린다
        fh.write(payload)


def _clean_text(value: object, limit: int = MAX_TEXT_LEN) -> str | None:
    text = _WS_RE.sub(" ", str(value)).strip() if value is not None else ""
    return (text if len(text) <= limit else text[: limit - 1] + "…") or None


def child_env(run: str, env: Mapping[str, str] | None = None, *, root: Path | str, scope: Path | str) -> dict[str, str]:
    """scope 폴더에서 일할 자식에게 줄 환경 변수 사본. 원본은 바꾸지 않는다."""
    base = dict(os.environ if env is None else env)
    with contextlib.suppress(Exception):
        if run in _PATHS:
            linked = _PATHS[run] != live_runs_path(root, env=base)  # 이미 부른 쪽 기록에 잇는 중이면 손자도 그곳에
            origin = base[ROOT_ENV] if linked else str(resolve_live_root(root))
            base.update({PARENT_ENV: run, ROOT_ENV: origin, SCOPE_ENV: str(Path(scope).resolve())})
    return base


def start_run(
    root: Path | str,
    *,
    tool: str,
    role: str,
    agent: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    wo: str | None = None,
    round_: int | None = None,
    task: str | None = None,
    scope: str | None = None,
    workdir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """시작 한 줄을 덧붙이고 새 실행 번호를 돌려준다."""
    run = uuid.uuid4().hex[:16]
    with contextlib.suppress(Exception):
        used = os.environ if env is None else env
        if _disabled(used):
            return run
        parent, path = _place(root, used)
        _PATHS[run] = path
        if parent is None:
            with contextlib.suppress(OSError):
                register(root, env=used)
        workdir_str = str(Path(workdir).resolve()) if workdir is not None and str(workdir).strip() else None
        rec: dict[str, object] = {
            "v": 1, "ev": "start", "run": run, "parent": parent, "ts": now_utc(), "tool": tool, "role": role,
            "agent": agent or None, "model": model or None, "effort": effort or None, "wo": wo or None, "round": round_, "task": _clean_text(task), "scope": scope or None,
            "workdir": workdir_str,
            "lead": _lead(used),
            "pid": os.getpid(), "pid_started": process_started(os.getpid()),
        }
        root_conv = (used.get("ANTIGRAVITY_ROOT_CONVERSATION_ID") or "").strip().lower()
        sub_conv = (used.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip().lower()
        if SESSION_RE.fullmatch(root_conv) and SESSION_RE.fullmatch(sub_conv) and root_conv != sub_conv:
            rec["sub_session"] = sub_conv
        _append(path, rec)
    return run


def end_run(
    run: str,
    *,
    status: str,
    tokens: Mapping[str, object] | None = None,
    note: str | None = None,
    prelim: bool = False,
    failed: list[dict[str, object]] | None = None,
    streak: int | None = None,
    advice: str | None = None,
    reason: str | None = None,
    skipped: list[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    """start_run 이 적은 바로 그 파일에 끝 한 줄을 덧붙인다. 오류 원문은 note 에 넣지 않는다."""
    with contextlib.suppress(Exception):
        path = _PATHS.pop(run, None)
        if _disabled(env):
            return
        if path is not None:
            rec: dict[str, object] = {
                "v": 1, "ev": "end", "run": run, "ts": now_utc(), "status": status if status in VALID_STATUSES else "fail",
                "tokens": dict(tokens) if isinstance(tokens, Mapping) else None, "note": _clean_text(note), "prelim": bool(prelim),
                "failed": failed or [], "streak": streak, "advice": advice, "reason": _clean_text(reason, MAX_REASON_LEN),
            }
            clean_skipped = [str(g).strip() for g in (skipped or []) if isinstance(g, str) and g.strip()]
            if clean_skipped:
                rec["skipped"] = clean_skipped
            _append(path, rec)
