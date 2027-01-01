"""작업 현황판 상태 계산 및 로컬 읽기 전용 웹 서버 (WO-H251).

표준 라이브러리 전용. `build_state` 는 파일 · 시계 · 프로세스를 직접 보지 않는 순수 함수다.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import http.client
import http.server
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import tomllib
import urllib.parse
import webbrowser
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_BOARD_DIR = Path(__file__).resolve().parent
_HARNESS_DIR = _BOARD_DIR.parent / "harness"
for _p in (str(_BOARD_DIR), str(_HARNESS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import board_agy  # noqa: E402
import board_chart  # noqa: E402
import board_items  # noqa: E402
import board_ports  # noqa: E402
import board_quota  # noqa: E402
import board_state  # noqa: E402
import live_runs  # noqa: E402

from board_state import (  # noqa: E402, F401
    MAX_RETENTION_DAYS,
    MAX_VIEW,
    MIN_RETENTION_DAYS,
    OLD_WAIT_DAYS,
    RECENT,
    WAIT_TITLES,
    _ROLE_TO_STAGE,
    _ROUND_STR_RE,
    _UTC_MAX,
    _UTC_MIN,
    _VALID_END_STATUSES,
    _build_todo,
    _ensure_utc,
    _failed_gates,
    _fallback_titles,
    _flow_info,
    _found_problem,
    _is_number,
    _log_counts,
    _parse_page,
    _parse_round,
    _parse_ts,
    _run_is_alive,
    _share,
    _skipped_gates,
    _streak,
    _token_total,
    _view,
    closed_unrun_wait_wos,
    is_runs_complete,
)

MAX_PROJECTS = 20
MAX_SESSIONS = 8
DEFAULT_DAYS_ENV = "HARNESS_BOARD_DAYS"
PORTS = tuple(range(4747, 4752))  # 한 PC 에 현황판 하나. 앞 번호를 다른 프로그램이 쓰면 다음 번호
APP = {"app": "agent-harness-board", "schema": 2}


def _parse_days(raw: object, default: int = OLD_WAIT_DAYS) -> int:
    """표시 기간(일) 값을 검증해 [MIN_RETENTION_DAYS, MAX_RETENTION_DAYS] 로 맞춘다."""
    if isinstance(raw, bool):
        return default
    if isinstance(raw, int):
        return max(MIN_RETENTION_DAYS, min(MAX_RETENTION_DAYS, raw))
    if isinstance(raw, str):
        text = raw.strip()
        if text and len(text) <= 4 and text.isascii() and text.isdigit():
            return max(MIN_RETENTION_DAYS, min(MAX_RETENTION_DAYS, int(text)))
    return default


def default_retention_days() -> int:
    """환경 변수 HARNESS_BOARD_DAYS 또는 기본값(OLD_WAIT_DAYS)."""
    return _parse_days(os.environ.get(DEFAULT_DAYS_ENV), OLD_WAIT_DAYS)


def _is_foreign_agy_session(project_root: Path, sid: str) -> bool:
    try:
        return bool(board_agy.is_foreign_session(project_root, sid))
    except Exception:
        return False

_HTML_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self' data:"
)


def is_pid_alive(pid: object, started: object = None) -> bool:
    """기록한 바로 그 프로세스가 아직 도는가. 확인할 수 없으면 거짓(화면은 `끝을 확인하지 못함`)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    current = live_runs.process_started(pid)
    return current is not None and (current == started or not started)


def build_state(
    runs: list[dict[str, Any]],
    events: list[dict[str, Any]],
    now: datetime,
    alive: Callable[[Any, Any], bool] = is_pid_alive,
    *,
    skipped_lines: int = 0,
    titles: dict[str, str] | None = None,
    closed: dict[str, datetime | None] | None = None,
    workers: dict[str, int] | None = None,
    log: bool = False,
    chart: str = "",
    at: str = "",
    show_done: bool = False,
    map_active: bool = False,
    map_page: int = 0,
    wait_days: int = OLD_WAIT_DAYS,
    runs_readable: bool = True,
    _snapshot: bool = False,
) -> dict[str, Any]:
    """순수 도메인 계층(`board_state.build_state`)에 기본 PID 생존 확인기를 연결한다."""
    return board_state.build_state(
        runs,
        events,
        now,
        alive=alive,
        skipped_lines=skipped_lines,
        titles=titles,
        closed=closed,
        workers=workers,
        log=log,
        chart=chart,
        at=at,
        show_done=show_done,
        map_active=map_active,
        map_page=map_page,
        wait_days=wait_days,
        runs_readable=runs_readable,
        _snapshot=_snapshot,
    )


_NOTHING: list[dict[str, Any]] = []  # 없는 파일도 늘 같은 목록이어야 "안 바뀜"을 안다. 고치지 않는다
_CACHE: dict[Path, tuple[tuple[int, int], tuple[list[dict[str, Any]], int]]] = {}


def _read_jsonl_resilient(path: Path) -> tuple[list[dict[str, Any]], int]:
    """(줄들, 건너뛴 수). 바뀐 때만 다시 읽는다. 없는 파일은 빈 기록, 못 읽으면 OSError."""
    if not path.exists():
        return _NOTHING, 0
    st = path.stat()
    sig = (st.st_size, st.st_mtime_ns)
    if path in _CACHE and _CACHE[path][0] == sig:
        return _CACHE[path][1]
    lines = path.read_bytes().split(b"\n")
    items: list[dict[str, Any]] = []
    skipped = 0
    for raw in lines:
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            items.append(obj)
        else:
            skipped += 1
    _CACHE[path] = (sig, (items, skipped))
    return items, skipped


def _tail(path: Path, size: int = 2_000_000) -> list[str]:
    with path.open("rb") as fh:
        fh.seek(max(0, fh.seek(0, os.SEEK_END) - size))
        return fh.read().decode("utf-8", errors="replace").splitlines()


def _find_title(tool: str, sid: str) -> str | None:
    """그 도구가 이 PC 에 남긴 세션 제목. 대화 내용은 돌려주지 않는다."""
    given = auto = None
    if tool == "codex":
        base = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        for line in _tail(base / "session_index.jsonl"):
            try:
                row = json.loads(line) if sid in line else {}
            except ValueError:
                continue
            if isinstance(row, dict) and str(row.get("id")).lower() == sid:
                auto = row.get("thread_name")
    elif tool == "agy":
        return board_agy.find_title(sid)
    else:
        path = next((Path.home() / ".claude" / "projects").glob(f"*/{sid}.jsonl"))
        for line in _tail(path):
            if '"custom-title"' in line or '"ai-title"' in line:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("type") == "custom-title":
                    given = row.get("customTitle")
                elif isinstance(row, dict) and row.get("type") == "ai-title":
                    auto = row.get("aiTitle")
    text = " ".join(str(given or auto or "").split())
    return (text if len(text) <= 60 else text[:59] + "…") or None


_TITLES: dict[str, tuple[float, str | None]] = {}


def _title(tool: str, sid: str) -> str | None:
    """제목은 30초마다만 다시 읽는다. 기록이 크고 계속 늘어나기 때문이다."""
    seen = _TITLES.get(sid)
    if seen is None or time.monotonic() - seen[0] > 30:
        try:
            title = _find_title(tool, sid)
        except Exception:
            title = seen[1] if seen else None
        _TITLES[sid] = seen = (time.monotonic(), title)
    return seen[1]


def _leads(runs: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """실행 번호 → 그 일을 맡긴 채팅 세션. 자식은 부모의 세션을 물려받는다 (부모가 늘 먼저 기록된다).

    이미 끝난 부모의 환경을 물려받았을 뿐인 실행은 자기 세션을 쓴다.
    """
    out: dict[str, dict[str, str]] = {}
    ended: set[str] = set()
    for rec in runs:
        run, lead, parent = rec.get("run"), rec.get("lead"), rec.get("parent")
        if not isinstance(run, str):
            continue
        if rec.get("ev") != "start":
            ended.add(run)
        elif isinstance(parent, str) and parent not in ended and parent in out:
            out[run] = out[parent]
        elif isinstance(parent, str) and parent and parent not in ended:
            continue  # 부모의 세션을 모르면 자식도 모른다. 자식이 아는 번호는 작업자 자신의 것이다
        elif isinstance(lead, dict) and lead.get("tool") in ("claude", "codex", "agy") and live_runs.SESSION_RE.fullmatch(str(lead.get("id"))):
            out[run] = {"tool": lead["tool"], "id": lead["id"]}
    return out


def _digest(runs: list[dict[str, Any]], events: list[dict[str, Any]]) -> dict[str, Any]:
    """기록이 바뀌지 않는 한 다시 셀 필요가 없는 것들."""
    leads = _leads(runs)
    ended = {r.get("run") for r in runs if r.get("ev") == "end"}
    sessions: dict[str, dict[str, Any]] = {}
    still: list[tuple[Any, Any, str | None]] = []
    last = ""
    for rec in runs:
        when = rec["ts"] if isinstance(rec.get("ts"), str) else ""
        last = max(last, when)  # 모두 같은 꼴의 UTC 글자라 글자 비교가 곧 시간 비교다
        lead = leads.get(str(rec.get("run")))
        s = sessions.setdefault(lead["id"], {**lead, "wo": None, "last": when}) if lead else None
        if s is not None:
            s["last"] = max(s["last"], when)
        if rec.get("ev") == "start":
            if s is not None:
                s["wo"] = rec.get("wo") or s["wo"]
            if rec.get("run") not in ended:
                still.append((rec.get("tool"), rec.get("pid"), rec.get("pid_started"), lead["id"] if lead else None))
    return {"sessions": sessions, "still": still, "last": last, "waits": [t["since"] for t in _build_todo(events)[0]], "open_waits": _build_todo(events)[0]}


_DIGESTS: dict[str, tuple[Any, Any, dict[str, Any]]] = {}


def _summary(
    pid: str, runs: list[dict[str, Any]], events: list[dict[str, Any]], now: datetime, alive: Callable[[Any, Any], bool], keep: str = "",
    *, todo_override: list[str | None] | None = None, days: int = OLD_WAIT_DAYS, project_root: Path | None = None,
) -> dict[str, Any]:
    """목록에 보일 만큼만: 일하는 수, 할 일, 마지막으로 움직인 때, 세션들."""
    seen = _DIGESTS.get(pid)
    if seen is None or seen[0] is not runs or seen[1] is not events:  # 읽기 캐시는 바뀌지 않은 기록에 같은 목록을 준다
        _DIGESTS[pid] = seen = (runs, events, _digest(runs, events))
    d = seen[2]
    eff_days = _parse_days(days, OLD_WAIT_DAYS)
    limit = now - timedelta(days=eff_days)
    up = [sid for tool, proc, born, sid in d["still"] if _run_is_alive(tool, proc, born, alive)]
    raw_waits = todo_override if todo_override is not None else d["waits"]
    waits = [w for w in raw_waits if (_parse_ts(w) or now) >= limit]
    last = max(_parse_ts(t) or _UTC_MIN for t in (d["last"], *(w for w in waits if w)))
    recent = sorted(
        (s for s in d["sessions"].values() if s["id"] in up or (_parse_ts(s["last"]) or _UTC_MIN) >= limit),
        key=lambda s: (s["id"] in up, s["last"]),
        reverse=True,
    )[:MAX_SESSIONS]
    if keep in d["sessions"] and d["sessions"][keep] not in recent:
        recent.append(d["sessions"][keep])  # 고른 세션은 오래됐어도 보여야 다른 것으로 바꿀 수 있다
    return {
        "running": len(up),
        "todo": len(waits),
        "todo_last": max((w for w in waits if w), default=None),
        "_at": last,
        "sessions": [
            {
                **{k: s[k] for k in ("id", "tool", "wo", "last")},
                "title": _title(s["tool"], s["id"]),
                "running": up.count(s["id"]),
                "foreign": bool(
                    project_root is not None
                    and s["tool"] == "agy"
                    and s["id"] not in up
                    and _is_foreign_agy_session(project_root, s["id"])
                ),
            }
            for s in recent
        ],
    }


def _iso(when: datetime) -> str | None:
    return None if when == _UTC_MIN else when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _records(root: Path, unread: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    out: list[list[dict[str, Any]]] = []
    skipped = 0
    for name, path in (("runs", live_runs.live_runs_path(root)), ("events", root / "reports" / "events.jsonl")):
        try:
            items, n = _read_jsonl_resilient(path)
            skipped += n
        except OSError:
            items = []
            unread.append(name)
        out.append(items)
    return out[0], out[1], skipped


_ROOTS: dict[Path, tuple[tuple[int, int], Path | None, Path | None, bool | None]] = {}


def _temp_root() -> Path:
    return Path(tempfile.gettempdir())


def _norm_path(path: Path | str) -> Path:
    return Path(os.path.normcase(str(Path(path).resolve())))


def _in_temp(path: Path | str, temp_root: Path | None = None) -> bool:
    try:
        base = temp_root if temp_root is not None else _norm_path(_temp_root())
        return _norm_path(path).is_relative_to(base)
    except (OSError, RuntimeError, ValueError, TypeError):
        return False


def _in_temp_strict(path: Path | str, temp_root: Path) -> bool:
    return _norm_path(path).is_relative_to(temp_root)


def _known_projects() -> dict[str, tuple[float, Path]]:
    """번호 → (마지막으로 기록이 바뀐 때, 주 작업 폴더). 폴더가 사라졌거나 임시 폴더 아래이거나 번호와 맞지 않는 것은 뺀다."""
    found: dict[str, tuple[float, Path]] = {}
    try:
        temp_root: Path | None = _norm_path(_temp_root())
    except (OSError, RuntimeError, ValueError, TypeError):
        temp_root = None
    notes: list[Path] = []
    try:
        live_override = os.environ.get(live_runs.DIR_ENV, "").strip()
        live_base = Path(live_override) if live_override else (Path.home() / ".agent-harness" / "live")
        with os.scandir(live_base) as entries:
            for entry in entries:
                try:
                    if entry.is_dir():
                        note = Path(entry.path) / "project.json"
                        if note.is_file():
                            notes.append(note)
                except OSError:
                    continue
    except OSError:
        notes = []
    for note in notes:
        try:
            st = note.stat()
            sig = (st.st_mtime_ns, st.st_size)
            cached = _ROOTS.get(note)
            if cached is not None and cached[0] == sig and cached[1] == temp_root:
                _, _, parsed, ok = cached
                if parsed is None or ok is False:
                    continue
                if not parsed.is_dir():
                    continue
                if ok is None:
                    if temp_root is not None and _in_temp_strict(parsed, temp_root):
                        _ROOTS[note] = (sig, temp_root, None, False)
                        continue
                    ok = live_runs.live_runs_path(parsed).parent.name == note.parent.name
                    _ROOTS[note] = (sig, temp_root, parsed, ok)
                    if not ok:
                        continue
                elif temp_root is not None and _in_temp_strict(parsed, temp_root):
                    continue
                root = parsed
            else:
                try:
                    text = note.read_text(encoding="utf-8")
                except OSError:
                    continue
                try:
                    raw = json.loads(text)["root"]
                except (ValueError, KeyError, TypeError):
                    _ROOTS[note] = (sig, temp_root, None, False)
                    continue
                if not isinstance(raw, str) or not raw:
                    _ROOTS[note] = (sig, temp_root, None, False)
                    continue
                where = Path(raw)
                if temp_root is not None and _in_temp_strict(where, temp_root):
                    _ROOTS[note] = (sig, temp_root, None, False)
                    continue
                if not where.is_dir():
                    _ROOTS[note] = (sig, temp_root, where, None)
                    continue
                ok = live_runs.live_runs_path(where).parent.name == note.parent.name
                _ROOTS[note] = (sig, temp_root, where, ok)
                if not ok:
                    continue
                root = where
            files = (note.with_name("runs.jsonl"), root / "reports" / "events.jsonl")
            found[note.parent.name] = (max((f.stat().st_mtime for f in files if f.exists()), default=0.0), root)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            continue
    return found


def _asks(
    session: str,
    talks: set[str],
    runs: list[dict[str, Any]],
    mine: dict[str, dict[str, str]],
    now: datetime,
    *,
    days: int = OLD_WAIT_DAYS,
) -> dict[str, Any] | None:
    """보이는 Claude 세션들이 지금 묻는 것과 지금까지 답한 수. 최근 days 일에 움직인 세션만 본다. 하나도 못 읽으면 None."""
    last: dict[str, str] = {}
    for rec in runs:
        lead = mine.get(str(rec.get("run")))
        if lead and lead["id"] in talks:
            last[lead["id"]] = max(last.get(lead["id"], ""), str(rec.get("ts") or ""))
    limit = now - timedelta(days=_parse_days(days, OLD_WAIT_DAYS))
    recent = sorted((s for s, t in last.items() if (_parse_ts(t) or _UTC_MIN) >= limit), key=lambda s: last[s], reverse=True)[:MAX_SESSIONS]
    got = [a for s in recent if (a := board_items.read_asks(s)) is not None]
    whole = len(got) == len({lead["id"] for lead in mine.values() if session in ("", lead["id"])})  # 하나라도 못 읽었으면 전체 수를 말하지 않는다
    if not got:
        return None
    waiting = sorted((a for a in got if a["open"]), key=lambda a: str(a["since"] or ""))
    return {
        "open": sum(a["open"] for a in got),
        "first": waiting[0]["first"] if waiting else None,
        "since": waiting[0]["since"] if waiting else None,
        "answers": sum(a["answers"] for a in got) if whole else None,
        "decisions": sum(a["decisions"] for a in got) if whole else None,
    }


def _project_summary_waits(
    pid: str,
    root: Path,
    runs: list[dict[str, Any]],
    events: list[dict[str, Any]],
    unread: list[str],
    skipped: int,
    now: datetime,
    preloaded_closed: dict[str, datetime | None] | None = None,
) -> list[str | None] | None:
    """프로젝트 전체 실행/대기 기준으로 종료된 과거 미실행 대기만 제외한 since 목록. 불완전하면 None(fail closed)."""
    if not board_state.is_runs_complete(runs, runs_readable=("runs" not in unread), skipped_lines=skipped):
        return None
    o_waits = _build_todo(events)[0]
    if not o_waits:
        return None
    o_run_wos = {str(x.get("wo")) for x in runs if isinstance(x, dict) and x.get("wo")}
    unrun_wos = {str(w["wo"]) for w in o_waits if w.get("wo") and str(w["wo"]) not in o_run_wos}
    if not unrun_wos:
        return None
    if preloaded_closed is not None:
        o_closed = dict(preloaded_closed)
        missing = unrun_wos - set(o_closed.keys())
    else:
        o_closed = {}
        missing = unrun_wos
    if missing:
        try:
            fetched = board_items.read_closed(root, missing)
        except Exception:
            fetched = {}
        o_closed.update(fetched)
        try:
            _apply_board_closures(pid, root, missing, o_closed, now)
        except Exception:
            pass
    o_flow_closed = _flow_info(events)[1]
    for fwo, fdt in o_flow_closed.items():
        if fwo in unrun_wos and (fwo not in o_closed or (o_closed[fwo] is not None and fdt > o_closed[fwo])):
            o_closed[fwo] = fdt
    closed_unrun = board_state.closed_unrun_wait_wos(runs, o_waits, o_closed, runs_complete=True)
    if not closed_unrun:
        return None
    return [w["since"] for w in o_waits if str(w.get("wo") or "") not in closed_unrun]


def read_state(
    root: Path | str,
    now: datetime | None = None,
    alive: Callable[[Any, Any], bool] = is_pid_alive,
    project: str = "",
    session: str = "",
    log: bool = False,
    chart: str = "",
    at: str = "",
    show_done: bool = False,
    map_active: bool = False,
    map_page: int = 0,
    days: int | None = None,
) -> dict[str, Any]:
    """고른 프로젝트(없으면 root)의 화면용 상태와, 이 PC 의 프로젝트 · 세션 목록."""
    now = now if now is not None else datetime.now(timezone.utc)
    eff_days = _parse_days(days, default_retention_days())
    own = live_runs.resolve_live_root(root)
    known = _known_projects()
    pid = project if project in known else live_runs.live_runs_path(own).parent.name
    base = known[pid][1] if project in known else own
    unread: list[str] = []
    runs, events, skipped = _records(base, unread)
    try:
        roots = [base, *board_items.worktrees(base)]
    except Exception:
        roots = [base]
    slices, slices_ok = board_items.read_slices(roots)
    try:
        _apply_display_names(pid, slices)
    except Exception:
        pass
    titles = {wo: title for wo, (title, _) in slices.items()}
    try:
        wo_titles = board_items.read_work_order_titles(roots)
    except Exception:
        wo_titles = {}
    for wo, title in wo_titles.items():
        titles.setdefault(wo, title)
    try:
        runs, agy_titles, agy_closed, agy_workers = board_agy.augment_project(base, runs, now, limit_days=eff_days)
    except Exception:
        try:
            runs = board_agy.collapse_leads(runs)
        except Exception:
            pass
        agy_titles, agy_closed, agy_workers = {}, {}, {}
    for wo, title in agy_titles.items():
        titles.setdefault(wo, title)
    mine = _leads(runs)
    session = session if any(lead["id"] == session for lead in mine.values()) else ""
    view, seen = runs, events
    if session:
        view = [r for r in runs if (mine.get(str(r.get("run"))) or {}).get("id") == session]
        wos = {r.get("wo") for r in view if r.get("wo")}
        seen = [e for e in events if e.get("wo") in wos]
    run_wos = {str(r["wo"]) for r in view if r.get("wo")}
    todo_wos = {str(w["wo"]) for w in _build_todo(seen)[0] if w.get("wo")}
    want_plan = not session and not unread and not skipped and slices_ok
    plan_wos = {*slices, *(d for _, deps in slices.values() if deps for d in deps)} if want_plan else set()
    target_wos = run_wos | todo_wos | plan_wos
    try:
        closed_all = board_items.read_closed(base, target_wos)
    except Exception:
        closed_all = {}
    for wo, dt in agy_closed.items():
        if wo in target_wos and (wo not in closed_all or (closed_all[wo] is not None and dt > closed_all[wo])):
            closed_all[wo] = dt
    try:
        _apply_board_closures(pid, base, target_wos, closed_all, now)
    except Exception:
        pass
    runs_readable = "runs" not in unread and skipped == 0
    state = build_state(view, seen, now, alive=alive, skipped_lines=skipped, log=log, chart=chart, at=at,
                        map_active=map_active, map_page=map_page,
                        show_done=show_done, titles=titles,
                        closed={k: v for k, v in closed_all.items() if k in (run_wos | todo_wos)},
                        workers=agy_workers,
                        wait_days=eff_days,
                        runs_readable=runs_readable)
    if want_plan:
        _, _, merged = _build_todo(events)
        recorded: set[str] = set()
        for ev in events:
            if not isinstance(ev, dict):
                continue
            raw_wo = ev.get("wo")
            if isinstance(raw_wo, str) and (wo := raw_wo.strip()):
                recorded.add(wo)
            elif (raw_wo is None or (isinstance(raw_wo, str) and not raw_wo.strip())) and ev.get("kind") == "gate_run":
                raw_slice = ev.get("slice")
                if isinstance(raw_slice, str) and (sl := raw_slice.strip()):
                    recorded.add(sl)
        state["plan"] = board_items.build_plan(slices, state["items"], closed_all, merged, recorded)
    else:
        state["plan"] = None
    talks = {lead["id"] for lead in mine.values() if lead["tool"] == "claude" and session in ("", lead["id"])}
    try:
        state["asks"] = _asks(session, talks, runs, mine, now, days=eff_days)
    except Exception:
        state["asks"] = {"open": 0, "first": None, "since": None, "answers": None, "decisions": None}
    state.update(project=base.name, unread=unread, project_id=pid, session_id=session or None, days=eff_days)
    home = live_runs.live_runs_path(own).parent.name
    must = {pid: base, home: own}  # 고른 것과 켠 것은 늘 보인다
    limit = now - timedelta(days=eff_days)
    rest = sorted(((t, k, r) for k, (t, r) in known.items() if k not in must and t >= limit.timestamp()), key=lambda x: x[0], reverse=True)
    projects = []
    for other, where in [*must.items(), *((k, r) for _, k, r in rest)]:
        if len(projects) >= MAX_PROJECTS:
            break
        if other == pid:
            r, e = runs, events
            todo_override = _project_summary_waits(
                other, where, r, e, unread, skipped, now,
                preloaded_closed=closed_all if not session else None,
            )
        else:
            other_unread: list[str] = []
            raw_r, raw_e, other_skipped = _records(where, other_unread)
            try:
                r = board_agy.collapse_leads(raw_r)
            except Exception:
                r = raw_r
            e = raw_e
            todo_override = _project_summary_waits(other, where, r, e, other_unread, other_skipped, now)
        info = _summary(other, r, e, now, alive, session if other == pid else "", todo_override=todo_override, days=eff_days, project_root=where)
        at = info.pop("_at")
        if other in must or info["running"] or at >= limit:
            projects.append((at, {"id": other, "name": where.name, "last": _iso(at), **info}))
    state["projects"] = [p for _, p in sorted(projects, key=lambda x: x[0], reverse=True)]
    return state


def _read_board_option_table(env_name: str, pid: str) -> dict[str, Any] | None:
    """신뢰하는 외부 절대 경로 TOML에서 해당 프로젝트 표만 크기 제한·BOM 안전하게 읽는다."""
    raw = os.environ.get(env_name, "").strip()
    if not raw or not pid:
        return None
    path = Path(raw)
    if not path.is_absolute():
        return None
    limit = 64 * 1024
    try:
        if not path.is_file() or path.stat().st_size > limit:
            return None
        with path.open("rb") as fh:
            body = fh.read(limit + 1)
        if len(body) > limit:
            return None
        table = tomllib.loads(body.decode("utf-8-sig")).get(pid)
    except (OSError, ValueError, RecursionError):
        return None
    return table if isinstance(table, dict) else None


def _apply_display_names(pid: str, slices: dict[str, tuple[str, tuple[str, ...] | None]]) -> None:
    """시범 서버 옵션: HARNESS_BOARD_NAMES의 절대 경로 TOML로 보이는 일감 이름만 다듬는다."""
    if not pid or not slices:
        return
    table = _read_board_option_table("HARNESS_BOARD_NAMES", pid)
    if not table:
        return
    for wo, (current, deps) in list(slices.items()):
        if not isinstance(wo, str) or not isinstance(current, str) or not current.strip():
            continue
        pair = table.get(wo)
        if isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str) and isinstance(pair[1], str):
            original, display = pair
            if original == current and (shown := display.strip()):
                slices[wo] = (shown, deps)


def _apply_board_closures(
    pid: str,
    root: Path,
    wos: set[str],
    closed: dict[str, datetime | None],
    now: datetime,
) -> None:
    """시범 서버 옵션: HARNESS_BOARD_CLOSURES의 절대 경로 TOML로 함께 끝낸 일감의 로컬 종료 태그를 반영한다."""
    if not pid or not wos:
        return
    table = _read_board_option_table("HARNESS_BOARD_CLOSURES", pid)
    if not table:
        return
    now_utc = _ensure_utc(now)
    candidates: dict[str, tuple[str, str, datetime]] = {}
    for wo in wos:
        if not isinstance(wo, str) or not wo:
            continue
        entry = table.get(wo)
        if not isinstance(entry, list) or len(entry) != 3:
            continue
        tag, oid, closed_sec = entry
        if (not board_items.is_valid_closed_tag(tag) or not board_items.is_valid_oid(oid)
                or isinstance(closed_sec, bool) or not isinstance(closed_sec, int) or closed_sec <= 0):
            continue
        try:
            closed_at = datetime.fromtimestamp(closed_sec, timezone.utc)
        except (OSError, OverflowError, ValueError):
            continue
        if closed_at > now_utc:
            continue
        candidates[wo] = (tag, oid, closed_at)
    if not candidates:
        return
    verified = board_items.verify_closed_tags(root, {(tag, oid) for tag, oid, _ in candidates.values()})
    for wo, (tag, oid, closed_at) in candidates.items():
        if (tag, oid) in verified:
            closed[wo] = closed_at


class BoardHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # Windows 에서는 켜면 같은 포트에 둘이 뜬다

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[http.server.BaseHTTPRequestHandler],
        root: Path,
        default_days: int | None = None,
    ) -> None:
        self.board_root = root
        self.default_days = _parse_days(default_days, default_retention_days())
        super().__init__(server_address, handler_cls)


class BoardHandler(http.server.BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _check_host(self) -> bool:
        raw_host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if raw_host in allowed:
            return True
        self._send_bytes(403, b"Forbidden", "text/plain; charset=utf-8")
        return False

    def _send_bytes(
        self,
        code: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _reject_method(self) -> None:
        if not self._check_host():
            return
        self._send_bytes(405, b"Method Not Allowed", "text/plain; charset=utf-8", {"Allow": "GET"})

    def do_GET(self) -> None:  # noqa: N802
        if not self._check_host():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path == "/":
            html_path = Path(__file__).resolve().parent / "board.html"
            try:
                body = html_path.read_bytes()
            except OSError:
                self._send_bytes(404, b"Not Found", "text/plain; charset=utf-8")
                return
            self._send_bytes(
                200,
                body,
                "text/html; charset=utf-8",
                {"Content-Security-Policy": _HTML_CSP},
            )
            return
        if path == "/state.json":
            srv = self.server
            assert isinstance(srv, BoardHTTPServer)
            ask = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            raw_days = ask.get("days", [""])[0]
            req_days = _parse_days(raw_days, srv.default_days) if raw_days else srv.default_days
            state = read_state(srv.board_root, project=ask.get("p", [""])[0], session=ask.get("s", [""])[0],
                               log=ask.get("log", [""])[0] == "1", chart=ask.get("chart", [""])[0],
                               at=ask.get("at", [""])[0], show_done=ask.get("done", [""])[0] == "1",
                               map_active=ask.get("active", [""])[0] == "1",
                               map_page=_parse_page(ask.get("page", [""])[0]),
                               days=req_days)
            if "chart" in state and "log" not in state:
                # 별 탭은 chart.groups만 읽는다. 같은 실행의 작업 기록 사본을 또 보내지 않는다.
                state.pop("runs", None)
            payload = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._send_bytes(200, payload, "application/json; charset=utf-8")
            return
        if path in ("/board_ports.js", "/board_quota.js"):
            js_path = Path(__file__).resolve().with_name(path[1:])
            try:
                body = js_path.read_bytes()
            except OSError:
                self._send_bytes(404, b"Not Found", "text/plain; charset=utf-8")
                return
            self._send_bytes(200, body, "application/javascript; charset=utf-8")
            return
        if path == "/ports.json":
            ask = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            include_system = ask.get("system", [""])[0] == "1"
            try:
                ports = board_ports.read_ports(include_system=include_system, self_pid=os.getpid())
            except Exception:
                ports = {
                    "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                    "disabled": False,
                    "ports": [],
                }
            payload = json.dumps(ports, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._send_bytes(200, payload, "application/json; charset=utf-8")
            return
        if path == "/quota.json":
            try:
                quota = board_quota.read_quota()
            except Exception:
                quota = {
                    "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                    "providers": [],
                }
            payload = json.dumps(quota, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._send_bytes(200, payload, "application/json; charset=utf-8")
            return
        if path == "/ping":
            self._send_bytes(200, json.dumps(APP).encode("ascii"), "application/json; charset=utf-8")
            return
        self._send_bytes(404, b"Not Found", "text/plain; charset=utf-8")

    def __getattr__(self, name: str) -> Any:
        if name.startswith("do_"):  # GET 이 아닌 모든 메서드
            return self._reject_method
        raise AttributeError(name)


def make_server(root: Path | str, host: str = "127.0.0.1", port: int = 0, *, days: int | None = None) -> BoardHTTPServer:
    """127.0.0.1 의 빈 포트에서 여러 요청을 동시에 처리하는 읽기 전용 서버를 만든다."""
    return BoardHTTPServer((host, port), BoardHandler, Path(root), default_days=days)


def _already_open(port: int, timeout: float = 1) -> bool:
    """그 포트에 같은 현황판이 떠 있나. 다른 프로그램이거나 답이 없으면 아니다."""
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        link.request("GET", "/ping")
        res = link.getresponse()
        return res.status == 200 and json.loads(res.read(1000)) == APP
    except Exception:
        return False
    finally:
        link.close()


def _find_open(ports: Sequence[int]) -> int | None:
    with concurrent.futures.ThreadPoolExecutor(len(ports)) as pool:
        return next((p for p, up in zip(ports, pool.map(_already_open, ports)) if up), None)


def _open_or_join(
    root: Path | str,
    ports: Sequence[int],
    *,
    allow_fallback: bool = True,
    days: int | None = None,
) -> tuple[BoardHTTPServer | None, int]:
    """(새 서버, 포트) 또는 이미 떠 있으면 (None, 그 포트)."""
    port = _find_open(ports)
    if port is not None:
        return None, port
    for port in ports:
        try:
            srv = make_server(root, port=port, days=days)
            return srv, srv.server_address[1]
        except OSError:
            if _already_open(port, 4):  # 바로 전에 다른 세션이 켰다. 막 켜지는 중이면 조금 기다린다
                return None, port
    if not allow_fallback:
        raise OSError(f"지정한 포트를 사용할 수 없습니다: {', '.join(str(p) for p in ports)}")
    srv = make_server(root, days=days)
    return srv, srv.server_address[1]


def _show(url: str, open_browser: bool) -> None:
    print(f"작업 현황판: {url}", flush=True)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass


def serve(
    root: Path | str,
    *,
    open_browser: bool = True,
    ports: Sequence[int] = PORTS,
    requested_live_quota: bool = False,
    allow_port_fallback: bool = True,
    days: int | None = None,
) -> int:
    """이 PC 의 현황판을 연다. 이미 떠 있으면 그 화면을 이 프로젝트로 열고 끝난다."""
    try:
        mine = f"#p={live_runs.register(root).name}"
    except OSError:
        mine = ""
    try:
        srv, port = _open_or_join(root, ports, allow_fallback=allow_port_fallback, days=days)
    except OSError as exc:
        print(f"오류: {exc}", file=sys.stderr, flush=True)
        return 2
    if srv is None:
        _show(f"http://127.0.0.1:{port}/{mine}", open_browser)
        print("이미 켜져 있는 현황판을 함께 씁니다.", flush=True)
        if requested_live_quota:
            print(
                "주의: 이미 켜져 있는 현황판에는 --live-quota (또는 HARNESS_BOARD_QUOTA_LIVE=1) 가 적용되지 않습니다. "
                "기존 현황판을 끄고 다시 실행하세요.",
                flush=True,
            )
        return 0
    # 브라우저를 여는 동안에도 다른 세션이 이 현황판을 알아볼 수 있게 먼저 답하기 시작한다
    worker = threading.Thread(target=srv.serve_forever, daemon=True)
    worker.start()
    try:
        _show(f"http://127.0.0.1:{port}/{mine}", open_browser)
        print("이 PC 의 모든 프로젝트와 세션이 여기에 보입니다. 끝내려면 Ctrl+C 를 누르세요.", flush=True)
        while worker.is_alive():
            worker.join(0.5)  # 짧게 끊어야 Windows 에서 Ctrl+C 가 듣는다
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        srv.server_close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 진입점: python board/board.py [root] [--live-quota] [--no-open] [--port N] [--days N]."""
    ap = argparse.ArgumentParser(description="하네스 작업 현황판 로컬 서버")
    ap.add_argument("root", nargs="?", default=".", help="등록할 프로젝트 경로 (기본값: 현재 폴더)")
    ap.add_argument("--live-quota", action="store_true", help="Claude/AGY 실시간 한도 조회를 켭니다 (HARNESS_BOARD_QUOTA_LIVE=1)")
    ap.add_argument("--no-open", action="store_true", help="브라우저를 자동으로 열지 않습니다")
    ap.add_argument("--port", type=int, default=0, help=f"사용할 포트 (기본값: {PORTS[0]}~{PORTS[-1]} 자동 탐색)")
    ap.add_argument(
        "--days",
        type=int,
        default=None,
        help=f"표시 기간(일, {MIN_RETENTION_DAYS}~{MAX_RETENTION_DAYS}, 기본값: {OLD_WAIT_DAYS} 또는 {DEFAULT_DAYS_ENV})",
    )
    args = ap.parse_args(list(argv) if argv is not None else None)
    if args.days is not None and not (MIN_RETENTION_DAYS <= args.days <= MAX_RETENTION_DAYS):
        print(
            f"오류: --days 값은 {MIN_RETENTION_DAYS}~{MAX_RETENTION_DAYS} 사이여야 합니다 (입력값: {args.days}).",
            file=sys.stderr,
            flush=True,
        )
        return 2
    if args.live_quota:
        os.environ["HARNESS_BOARD_QUOTA_LIVE"] = "1"
    explicit_port = args.port > 0
    ports: Sequence[int] = (args.port,) if explicit_port else PORTS
    extra_serve_kw: dict[str, Any] = {"days": args.days} if args.days is not None else {}
    return serve(
        args.root,
        open_browser=not args.no_open,
        ports=ports,
        requested_live_quota=args.live_quota,
        allow_port_fallback=not explicit_port,
        **extra_serve_kw,
    )


if __name__ == "__main__":
    raise SystemExit(main())
