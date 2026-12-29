"""작업 현황판 상태 계산 및 로컬 읽기 전용 웹 서버 (WO-H251).

표준 라이브러리 전용. `build_state` 는 파일 · 시계 · 프로세스를 직접 보지 않는 순수 함수다.
"""

from __future__ import annotations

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

_HARNESS_DIR = str(Path(__file__).resolve().parent)
if _HARNESS_DIR not in sys.path:
    sys.path.insert(0, _HARNESS_DIR)

import board_chart  # noqa: E402
import board_items  # noqa: E402
import board_ports  # noqa: E402
import board_quota  # noqa: E402
import live_runs  # noqa: E402

WAIT_TITLES: dict[str, str] = {
    "H1": "핵심 규칙을 정해 주세요",
    "H2": "경계값과 단위를 정해 주세요",
    "H3": "테스트를 승인해 주세요",
    "H4": "외부 계약을 확인해 주세요",
    "H5": "동시성 보증을 확인해 주세요",
    "H6": "외부 연동을 확인해 주세요",
    "H7": "보안과 개인정보를 확인해 주세요",
    "H8": "데이터 이전을 확인해 주세요",
    "H9": "테스트가 놓친 변화를 봐 주세요",
    "H10": "검사 기준 변경을 승인해 주세요",
    "H11": "운영 이상을 확인해 주세요",
    "P": "제품 명세를 승인해 주세요",
    "DEC": "결정을 확인해 주세요",
    "MERGE": "합칠지 정해 주세요",
    "QA": "품질을 확인해 주세요",
}

_ROLE_TO_STAGE: dict[str, str] = {
    "test_author": "test",
    "test": "test",
    "spec": "test",
    "spec_author": "test",
    "implementer": "build",
    "build": "build",
    "builder": "build",
    "worker": "build",
    "research": "build",
    "fixer": "build",
    "gate": "check",
    "check": "check",
    "checker": "check",
    "reviewer": "review",
    "review": "review",
    "adversary": "review",
    "audit": "review",
    "doc_audit": "review",
    "merge": "merge",
    "merger": "merge",
    "close": "merge",
}

OLD_WAIT_DAYS = 7
MAX_PROJECTS = 20
MAX_SESSIONS = 8
PORTS = tuple(range(4747, 4752))  # 한 PC 에 현황판 하나. 앞 번호를 다른 프로그램이 쓰면 다음 번호
APP = {"app": "agent-harness-board", "schema": 2}
MAX_VIEW = 300
RECENT = 12
_VALID_END_STATUSES = frozenset({"ok", "fail", "timeout"})
_ROUND_STR_RE = re.compile(r"^r?(\d+)$", re.IGNORECASE)
_UTC_MAX = datetime.max.replace(tzinfo=timezone.utc)
_UTC_MIN = datetime.min.replace(tzinfo=timezone.utc)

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


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_ts(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return _ensure_utc(datetime.fromisoformat(text))
    except ValueError:
        return None


def _parse_round(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        m = _ROUND_STR_RE.match(value.strip())
        if m:
            return int(m.group(1))
    return None


def _parse_page(raw: str) -> int:
    return int(raw) if len(raw) <= 9 and raw.isascii() and raw.isdigit() else 0


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _token_total(tok: object) -> int | None:
    if not isinstance(tok, dict):
        return None
    total = tok.get("total")
    if _is_number(total):
        return int(total)  # type: ignore[arg-type]
    inp = tok.get("input")
    out = tok.get("output")
    if _is_number(inp) and _is_number(out):
        return int(inp) + int(out)  # type: ignore[arg-type]
    return None


def _build_todo(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, int]], dict[str, datetime]]:
    """열린 기다림과, 일감별 사람 개입 수. 맡긴 승인은 사람의 기다림을 닫지도, 개입으로 세지도 않는다."""
    open_by_key: dict[tuple[str, str], list[tuple[datetime | None, str, str, str]]] = {}
    human: dict[str, dict[str, int]] = {}
    merged: dict[str, datetime] = {}
    for ev in events:
        if not isinstance(ev, dict) or ev.get("kind") not in ("human_wait_start", "human_wait_end"):
            continue
        wo = str(ev.get("wo") or "")
        stage = str(ev.get("stage") or "")
        ended = ev["kind"] == "human_wait_end"
        if ev.get("delegated"):
            if ended:
                human.setdefault(wo, {"answers": 0, "decisions": 0, "delegated": 0})["delegated"] += 1
                if stage == "MERGE":
                    merged[wo] = _parse_ts(ev.get("ts")) or _UTC_MIN
        elif not ended:
            raw_ts = ev.get("ts") if isinstance(ev.get("ts"), str) else ""
            open_by_key.setdefault((wo, stage), []).append((_parse_ts(raw_ts), raw_ts, stage, wo))
        elif open_by_key.get((wo, stage)):
            open_by_key[(wo, stage)].pop(0)
            count = human.setdefault(wo, {"answers": 0, "decisions": 0, "delegated": 0})
            count["answers"] += 1
            count["decisions"] += _parse_round(ev.get("decisions")) or 0
            if stage == "MERGE":
                merged[wo] = _parse_ts(ev.get("ts")) or _UTC_MIN
    items: list[tuple[datetime | None, str, str, str]] = []
    for bucket in open_by_key.values():
        items.extend(bucket)
    items.sort(key=lambda item: (item[0] if item[0] is not None else _UTC_MAX, item[1]))
    todo = [
        {
            "stage": stage,
            "wo": wo,
            "since": raw_ts or None,
            "title": WAIT_TITLES.get(stage, "확인해 주세요"),
        }
        for _, raw_ts, stage, wo in items
    ]
    return todo, human, merged


def _failed_gates(end_rec: dict[str, Any] | None) -> list[dict[str, Any]]:
    raw = (end_rec or {}).get("failed")
    return [
        {"id": f["id"], "name": f.get("name"), "cases": f.get("cases"), "env": f.get("env") is True}
        for f in (raw if isinstance(raw, list) else [])
        if isinstance(f, dict) and isinstance(f.get("id"), str)
    ]


def _streak(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """진행 중인 일감 가운데 연속으로 되돌아온 것. 사람에게 물을 것이 먼저, 그다음 많이 되돌아온 것. 2번부터 알린다."""
    known = [i for i in items if i["active"] and i["streak"] >= 2]
    if not known:
        return None
    worst = max(known, key=lambda i: (i["advice"] == "ask_user", i["streak"]))
    return {"wo": worst["wo"], "count": worst["streak"], "advice": "ask_user" if worst["advice"] == "ask_user" else "redesign"}


_found_problem = board_items.found_problem


def _log_counts(runs: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """아직 줄이지 않은 전체 실행에서 일감별 실행 수와 되돌아온 수를 센다."""
    counts: dict[str, dict[str, int]] = {}
    for r in runs:
        bucket = counts.setdefault(str(r["wo"] or ""), {"runs": 0, "returns": 0})
        bucket["runs"] += 1
        if _found_problem(r):
            bucket["returns"] += 1
    return counts


def _share(runs: list[dict[str, Any]], wos: set[str], limit: int) -> list[dict[str, Any]]:
    """일감마다 최근 것부터 나눠 담는다. 바쁜 일감이 다른 일감을 밀어내지 않고, 실패는 줄이지 않는다."""
    share = max(20, limit // max(1, len(wos)))
    out: list[dict[str, Any]] = []
    for wo in sorted(wos):
        mine = [y for y in runs if y["wo"] == wo]
        out += [y for y in mine[:-share] if y["state"] in ("fail", "timeout")] + mine[-share:]
    return out


def _view(runs: list[dict[str, Any]], wos: set[str], *, whole: bool = False) -> list[dict[str, Any]]:
    """진행 중인 일감들과 아직 도는 실행, 그 부모와 자식. 없으면 최근 몇 개. 오래된 것부터 줄이고 도는 것은 남긴다."""
    by_id = {r["run"]: r for r in runs}
    loose = [x for x in runs[-MAX_VIEW:] if not x["wo"]][-RECENT:]  # 작업 번호 없이 돈 최근 실행도 결과를 보인다
    keep: set[str] = set()
    if whole:  # 작업 기록: 번호 없는 옛 실행의 실패도 남긴다
        loose = [x for x in runs if not x["wo"] and x["state"] in ("fail", "timeout") and x not in loose] + loose
    each = _share(runs, wos, MAX_VIEW)
    for r in [x for x in runs if x["state"] == "running"] + each + loose:
        cur: dict[str, Any] | None = r
        while cur is not None and cur["run"] not in keep:
            keep.add(cur["run"])
            cur = by_id.get(cur["parent"]) if cur["parent"] else None
    for r in runs:  # 자식은 늘 부모보다 뒤에 기록된다
        if r["parent"] in keep and len(keep) < MAX_VIEW * 2:
            keep.add(r["run"])
    return [r for r in runs if r["run"] in keep] or runs[-RECENT:]


def _fallback_titles(
    titles: dict[str, str] | None,
    ordered: list[dict[str, Any]],
    starts: dict[str, dict[str, Any]],
) -> dict[str, str]:
    """등록된 원제와 작업지시서 제목이 없을 때만 lane_worker 의 최신 비기계적 task 를 보조 이름으로 채운다."""
    out = dict(titles or {})
    registered = {k for k, v in out.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
    worker_runs: list[dict[str, Any]] = []
    candidate_wos: dict[str, None] = {}
    for entry in ordered:
        start_rec = starts.get(entry["run"])
        if not isinstance(start_rec, dict) or start_rec.get("tool") != "lane_worker":
            continue
        wo = start_rec.get("wo")
        if not isinstance(wo, str) or not wo.strip() or wo in registered:
            continue
        worker_runs.append(start_rec)
        candidate_wos.setdefault(wo, None)
    for wo in candidate_wos:
        found = board_items.fallback_run_title(worker_runs, wo)
        if found is not None:
            out[wo] = found
    return out


def build_state(
    runs: list[dict[str, Any]],
    events: list[dict[str, Any]],
    now: datetime,
    alive: Callable[[Any, Any], bool] = is_pid_alive,
    *,
    skipped_lines: int = 0,
    titles: dict[str, str] | None = None,
    closed: dict[str, datetime | None] | None = None,
    log: bool = False,
    chart: str = "",
    at: str = "",
    show_done: bool = False,
    map_active: bool = False,
    map_page: int = 0,
    _snapshot: bool = False,
) -> dict[str, Any]:
    """실행 기록과 공식 원장 이벤트를 화면용 상태 dict 로 계산하는 순수 함수."""
    now_dt = _ensure_utc(now)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    waits, human, merged = _build_todo(events)
    limit = now_dt - timedelta(days=OLD_WAIT_DAYS)
    for t in waits:
        t["old"] = (since := _parse_ts(t["since"])) is not None and since < limit
    todo = sorted(waits, key=lambda t: t["old"])

    starts: dict[str, dict[str, Any]] = {}
    start_order: dict[str, int] = {}
    ends: dict[str, dict[str, Any]] = {}
    late: set[tuple[str, str]] = set()
    end_order: dict[str, int] = {}
    for line, rec in enumerate(runs):
        if not isinstance(rec, dict):
            continue
        run_id = rec.get("run")
        if not isinstance(run_id, str) or not run_id:
            continue
        ev_type = rec.get("ev")
        if ev_type == "start":
            start_order.setdefault(run_id, line)
            starts[run_id] = rec
            if rec.get("parent") in ends:
                late.add((run_id, rec["parent"]))
        elif ev_type == "end":
            ends[run_id] = rec
            end_order[run_id] = line

    out_runs: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    timeline: list[tuple[datetime, int, bool, dict[str, Any]]] = []
    for run_id, idx in start_order.items():
        s = starts[run_id]
        raw_parent = s.get("parent")
        parent_missing = False
        parent: str | None = None
        if isinstance(raw_parent, str) and raw_parent:
            if (run_id, raw_parent) in late:
                pass  # 이미 끝난 실행의 환경을 물려받았을 뿐이다
            elif raw_parent in starts and raw_parent != run_id:
                parent = raw_parent
            else:
                parent_missing = True

        start_ts = s.get("ts") if isinstance(s.get("ts"), str) else None
        start_dt = _parse_ts(start_ts)
        end_rec = ends.get(run_id)
        end_dt = None
        if end_rec is not None:
            raw_status = end_rec.get("status")
            state = raw_status if raw_status in _VALID_END_STATUSES else "fail"
            end_dt = _parse_ts(end_rec.get("ts"))
            if start_dt is not None and end_dt is not None:
                seconds: int | None = max(0, int(round((end_dt - start_dt).total_seconds())))
            else:
                seconds = None
            raw_tok = end_rec.get("tokens")
            tokens = dict(raw_tok) if isinstance(raw_tok, dict) else None
            note = end_rec.get("note")
        else:
            try:
                is_up = bool(alive(s.get("pid"), s.get("pid_started")))
            except Exception:
                is_up = False
            state = "running" if is_up else "unknown"
            if start_dt is not None:
                seconds = max(0, int(round((now_dt - start_dt).total_seconds())))
            else:
                seconds = None
            tokens = None
            note = None

        entry: dict[str, Any] = {
            "run": run_id,
            "parent": parent,
            "parent_missing": parent_missing,
            "role": s.get("role"),
            "agent": s.get("agent"),
            "model": s.get("model"),
            "effort": s.get("effort"),
            "failed": _failed_gates(end_rec),
            "streak": (end_rec or {}).get("streak"),
            "advice": (end_rec or {}).get("advice"),
            "wo": s.get("wo"),
            "scope": s.get("scope"),
            "reason": (end_rec or {}).get("reason"),
            "round": _parse_round(s.get("round")),
            "task": s.get("task"),
            "note": note,
            "state": state,
            "prelim": bool(end_rec and end_rec.get("prelim")),
            "started": start_ts,
            "seconds": seconds,
            "tokens": tokens,
        }
        if not entry["wo"] and parent in by_id:
            entry["wo"] = by_id[parent]["wo"]  # 번호 없이 불린 실행은 부른 쪽의 일감이다
        by_id[run_id] = entry
        out_runs.append(entry)
        timeline.append((start_dt or _UTC_MIN, idx, True, entry))
        if end_dt is not None and start_dt is not None:
            timeline.append((end_dt, end_order[run_id], False, entry))

    # 기록은 초 단위다. 같은 초에 시작과 종료가 섞이면 기록한 줄 순서로 본다.
    timeline.sort(key=lambda e: (e[0], e[1]))
    ordered = [r for _, _, starting, r in timeline if starting]
    sources = board_items.mark_stages(timeline)
    # 가장 최근에 시작한 WO 기준 stage 계산
    with_wo = [r for r in ordered if isinstance(r["wo"], str) and r["wo"]]
    stage: dict[str, Any] | None = None
    if with_wo:
        active_wo = with_wo[-1]["wo"]
        wo_runs = [r for r in with_wo if r["wo"] == active_wo]

        current = "build"
        for entry in reversed(wo_runs):
            role = entry.get("role")
            if isinstance(role, str) and role in _ROLE_TO_STAGE:
                current = _ROLE_TO_STAGE[role]
                break
        if any(t["wo"] == active_wo and t["stage"] == "H3" for t in todo):
            current = "test"
        last_run = wo_runs[-1]
        started_last = _parse_ts(last_run.get("started")) or _UTC_MIN
        done = merged.get(active_wo, _UTC_MIN) >= started_last and active_wo in merged
        if done or any(t["wo"] == active_wo and t["stage"] == "MERGE" for t in todo):
            current = "merge"

        cur_round: int | None = last_run.get("round")
        if cur_round is None:
            for entry in reversed(wo_runs):
                if entry.get("round") is not None:
                    cur_round = entry["round"]
                    break

        failed = [
            entry
            for entry in wo_runs
            if _found_problem(entry)
        ]
        last = max(failed, key=lambda r: end_order[r["run"]]) if failed else None  # 방금 끝난 실패. 시작 순서와 다를 수 있다
        last_return = None
        if last:
            last_return = {"from": last["stage"], "note": last["note"], "failed": last["failed"]}
            target = next((r for r in wo_runs if sources.get(r["run"]) == last["run"]), None)
            if target:
                last_return["to"] = target["stage"]
        stage = {
            "wo": active_wo,
            "current": current,
            "round": cur_round,
            "returns": len(failed),
            "done": done,
            "later_without_wo": bool(out_runs) and not out_runs[-1]["wo"],
            "last_return": last_return,
        }

    active = stage["wo"] if stage else (todo[0]["wo"] if todo else "")
    running_count = sum(1 for r in out_runs if r["state"] == "running")
    unknown_count = sum(1 for r in out_runs if r["state"] == "unknown")
    # 합계는 지금 일감과, 그 일감이 시작된 뒤의 번호 없는 실행만 센다 (모든 이력의 합이 아니다)
    first = next((k for k, r in enumerate(out_runs) if active and r["wo"] == active), 0)
    scope = [r for k, r in enumerate(out_runs) if r["wo"] == active or (k >= first and not r["wo"])] if active else out_runs[-RECENT:]
    known_tokens = [t for r in scope if (t := _token_total(r["tokens"])) is not None]
    total_tokens: int | None = sum(known_tokens) if known_tokens else None
    tokens_incomplete = any(
        r["state"] != "running" and r["role"] != "gate" and _token_total(r["tokens"]) is None for r in scope
    )
    caught = sum(
        1
        for r in scope
        if _found_problem(r)
    )

    item_titles = _fallback_titles(titles, ordered, starts)
    items = board_items.build_items(ordered, todo, merged, end_order, now_dt, item_titles, closed or {}, _token_total)
    if _snapshot:
        return {"items": items, "runs": ordered, "sources": sources}
    extra = {}
    if chart in ("flow", "map"):
        candidates = items
        times = set()
        instant = _parse_ts(at) if chart == "flow" else None
        if chart == "flow":
            # 시점 목록은 현재의 종료/활동 여부에 따라 줄어들지 않는다.
            ids = {r["run"] for r in ordered if r["wo"]}
            dates = [r.get("ts") for r in runs if isinstance(r, dict) and r.get("run") in ids]
            dates.extend(i["done_at"] for i in items)
            dates.extend(e.get("ts") for e in events if isinstance(e, dict) and e.get("kind") in ("human_wait_start", "human_wait_end") and e.get("wo"))
            times = {d for raw in dates if (d := _parse_ts(raw)) is not None}
        if instant is not None:
            # 현재 PID나 나중에 기록된 판정으로 과거의 결과를 추측하지 않는다.
            def until(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
                return [r for r in records if isinstance(r, dict) and (d := _parse_ts(r.get("ts"))) and d <= instant]

            past = build_state(until(runs), until(events), instant, alive=lambda *_: True, titles=titles,
                               closed={k: v for k, v in (closed or {}).items() if v and v <= instant}, _snapshot=True)
            ordered = past["runs"]
            candidates = past["items"]
            sources = past["sources"]
        selected = [i for i in candidates if (chart == "map" and not map_active) or i["active"] or (chart == "flow" and show_done and i["state"] == "done")]
        data = board_chart.chart(selected, ordered, chart, sources, page=map_page if chart == "map" else 0, all_items=candidates)
        if instant is not None:
            data["titles"] = {i["wo"]: i["title"] for i in selected if i.get("wo")}
        data["times"] = [d.isoformat().replace("+00:00", "Z") for d in sorted(times)]
        extra["chart"] = data
    on = {i["wo"] for i in items if i["active"]}
    streak = _streak(items)
    view = _view(out_runs, on | ({stage["wo"]} if stage else set()))

    def add_up(rows: list[dict[str, Any]], wos: list[dict[str, int]]) -> dict[str, Any]:
        known = [t for r in rows if (t := _token_total(r["tokens"])) is not None]
        return {
            "tokens": sum(known) if known else None,
            "tokens_incomplete": any(r["state"] != "running" and r["role"] != "gate" and _token_total(r["tokens"]) is None for r in rows),
            "answers": sum(h["answers"] for h in wos),
            "decisions": sum(h["decisions"] for h in wos),
            "delegated": sum(h["delegated"] for h in wos),
        }

    return {
        "schema": 1,
        "now": now_iso,
        "todo": todo,
        "stage": stage,
        "human": {"wo": active, **human.get(active, {"answers": 0, "decisions": 0, "delegated": 0})},
        "runs": view,
        **extra,
        **(
            {
                "log": _view(out_runs, {str(r["wo"]) for r in out_runs if r["wo"]}, whole=True),
                "log_counts": _log_counts(out_runs),
            }
            if log
            else {}
        ),
        "streak": streak,
        "items": items,
        "sums": {
            "active": add_up([r for r in out_runs if r["wo"] in on], [h for w, h in human.items() if w in on]),
            "project": add_up(out_runs, list(human.values())),
        },
        "totals": {
            "running": running_count,
            "unknown": unknown_count,
            "total_runs": len(out_runs),
            "tokens": total_tokens,
            "tokens_incomplete": tokens_incomplete,
            "caught": caught,
        },
        "skipped_lines": skipped_lines,
    }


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
        db_path = Path.home() / ".gemini" / "antigravity-cli" / "conversation_summaries.db"
        if not db_path.is_file():
            return None
        conn: sqlite3.Connection | None = None
        try:
            uri = f"{db_path.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=0.5)
            row = conn.execute(
                "SELECT title FROM conversation_summaries WHERE conversation_id = ?",
                (sid,),
            ).fetchone()
            if row and isinstance(row[0], str):
                auto = row[0]
        except Exception:
            return None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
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
                still.append((rec.get("pid"), rec.get("pid_started"), lead["id"] if lead else None))
    return {"sessions": sessions, "still": still, "last": last, "waits": [t["since"] for t in _build_todo(events)[0]]}


_DIGESTS: dict[str, tuple[Any, Any, dict[str, Any]]] = {}


def _summary(
    pid: str, runs: list[dict[str, Any]], events: list[dict[str, Any]], now: datetime, alive: Callable[[Any, Any], bool], keep: str = ""
) -> dict[str, Any]:
    """목록에 보일 만큼만: 일하는 수, 할 일, 마지막으로 움직인 때, 세션들."""
    seen = _DIGESTS.get(pid)
    if seen is None or seen[0] is not runs or seen[1] is not events:  # 읽기 캐시는 바뀌지 않은 기록에 같은 목록을 준다
        _DIGESTS[pid] = seen = (runs, events, _digest(runs, events))
    d = seen[2]
    limit = now - timedelta(days=OLD_WAIT_DAYS)
    up = [sid for proc, born, sid in d["still"] if alive(proc, born)]
    waits = [w for w in d["waits"] if (_parse_ts(w) or now) >= limit]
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
            {**{k: s[k] for k in ("id", "tool", "wo", "last")}, "title": _title(s["tool"], s["id"]), "running": up.count(s["id"])}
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


_ROOTS: dict[Path, tuple[int, Path | None]] = {}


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


def _known_projects() -> dict[str, tuple[float, Path]]:
    """번호 → (마지막으로 기록이 바뀐 때, 주 작업 폴더). 폴더가 사라졌거나 임시 폴더 아래이거나 번호와 맞지 않는 것은 뺀다."""
    found: dict[str, tuple[float, Path]] = {}
    try:
        temp_root: Path | None = _norm_path(_temp_root())
    except (OSError, RuntimeError, ValueError, TypeError):
        temp_root = None
    try:
        live_override = os.environ.get(live_runs.DIR_ENV, "").strip()
        live_base = Path(live_override) if live_override else (Path.home() / ".agent-harness" / "live")
        notes = list(live_base.glob("*/project.json"))
    except OSError:
        notes = []
    for note in notes:
        try:
            sig = note.stat().st_mtime_ns
            if note not in _ROOTS or _ROOTS[note][0] != sig:
                raw = json.loads(note.read_text(encoding="utf-8"))["root"]
                if not isinstance(raw, str) or not raw:
                    continue
                where = Path(raw)
                if (temp_root is not None and _in_temp(where, temp_root)) or not where.is_dir():
                    continue  # 나중에 돌아올 수 있으니 기억하지 않는다 (외장 드라이브, 다시 받은 폴더, 임시 폴더)
                _ROOTS[note] = (sig, where if live_runs.live_runs_path(where).parent.name == note.parent.name else None)
            root = _ROOTS[note][1]
            if root is not None and root.is_dir() and (temp_root is None or not _in_temp(root, temp_root)):
                files = (note.with_name("runs.jsonl"), root / "reports" / "events.jsonl")
                found[note.parent.name] = (max((f.stat().st_mtime for f in files if f.exists()), default=0.0), root)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def _asks(session: str, talks: set[str], runs: list[dict[str, Any]], mine: dict[str, dict[str, str]], now: datetime) -> dict[str, Any] | None:
    """보이는 Claude 세션들이 지금 묻는 것과 지금까지 답한 수. 최근 7일에 움직인 세션만 본다. 하나도 못 읽으면 None."""
    last: dict[str, str] = {}
    for rec in runs:
        lead = mine.get(str(rec.get("run")))
        if lead and lead["id"] in talks:
            last[lead["id"]] = max(last.get(lead["id"], ""), str(rec.get("ts") or ""))
    limit = now - timedelta(days=OLD_WAIT_DAYS)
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
) -> dict[str, Any]:
    """고른 프로젝트(없으면 root)의 화면용 상태와, 이 PC 의 프로젝트 · 세션 목록."""
    now = now if now is not None else datetime.now(timezone.utc)
    own = live_runs.resolve_live_root(root)
    known = _known_projects()
    pid = project if project in known else live_runs.live_runs_path(own).parent.name
    base = known[pid][1] if project in known else own
    unread: list[str] = []
    runs, events, skipped = _records(base, unread)
    mine = _leads(runs)
    session = session if any(lead["id"] == session for lead in mine.values()) else ""
    view, seen = runs, events
    if session:
        view = [r for r in runs if (mine.get(str(r.get("run"))) or {}).get("id") == session]
        wos = {r.get("wo") for r in view if r.get("wo")}
        seen = [e for e in events if e.get("wo") in wos]
    roots = [base, *board_items.worktrees(base)]
    slices, slices_ok = board_items.read_slices(roots)
    _apply_display_names(pid, slices)
    titles = {wo: title for wo, (title, _) in slices.items()}
    for wo, title in board_items.read_work_order_titles(roots).items():
        titles.setdefault(wo, title)
    run_wos = {str(r["wo"]) for r in view if r.get("wo")}
    want_plan = not session and not unread and not skipped and slices_ok
    plan_wos = {*slices, *(d for _, deps in slices.values() if deps for d in deps)} if want_plan else set()
    target_wos = run_wos | plan_wos
    closed_all = board_items.read_closed(base, target_wos)
    _apply_board_closures(pid, base, target_wos, closed_all, now)
    state = build_state(view, seen, now, alive=alive, skipped_lines=skipped, log=log, chart=chart, at=at,
                        map_active=map_active, map_page=map_page,
                        show_done=show_done, titles=titles,
                        closed={k: v for k, v in closed_all.items() if k in run_wos})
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
    state["asks"] = _asks(session, talks, runs, mine, now)
    state.update(project=base.name, unread=unread, project_id=pid, session_id=session or None)
    home = live_runs.live_runs_path(own).parent.name
    must = {pid: base, home: own}  # 고른 것과 켠 것은 늘 보인다
    limit = now - timedelta(days=OLD_WAIT_DAYS)
    rest = sorted(((t, k, r) for k, (t, r) in known.items() if k not in must and t >= limit.timestamp()), key=lambda x: x[0], reverse=True)
    projects = []
    for other, where in [*must.items(), *((k, r) for _, k, r in rest)]:
        if len(projects) >= MAX_PROJECTS:
            break
        r, e = (runs, events) if other == pid else _records(where, [])[:2]
        info = _summary(other, r, e, now, alive, session if other == pid else "")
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

    def __init__(self, server_address: tuple[str, int], handler_cls: type[http.server.BaseHTTPRequestHandler], root: Path) -> None:
        self.board_root = root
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
            state = read_state(srv.board_root, project=ask.get("p", [""])[0], session=ask.get("s", [""])[0],
                               log=ask.get("log", [""])[0] == "1", chart=ask.get("chart", [""])[0],
                               at=ask.get("at", [""])[0], show_done=ask.get("done", [""])[0] == "1",
                               map_active=ask.get("active", [""])[0] == "1",
                               map_page=_parse_page(ask.get("page", [""])[0]))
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


def make_server(root: Path | str, host: str = "127.0.0.1", port: int = 0) -> BoardHTTPServer:
    """127.0.0.1 의 빈 포트에서 여러 요청을 동시에 처리하는 읽기 전용 서버를 만든다."""
    return BoardHTTPServer((host, port), BoardHandler, Path(root))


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


def _open_or_join(root: Path | str, ports: Sequence[int]) -> tuple[BoardHTTPServer | None, int]:
    """(새 서버, 포트) 또는 이미 떠 있으면 (None, 그 포트)."""
    port = _find_open(ports)
    if port is not None:
        return None, port
    for port in ports:
        try:
            srv = make_server(root, port=port)
            return srv, srv.server_address[1]
        except OSError:
            if _already_open(port, 4):  # 바로 전에 다른 세션이 켰다. 막 켜지는 중이면 조금 기다린다
                return None, port
    srv = make_server(root)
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
) -> int:
    """이 PC 의 현황판을 연다. 이미 떠 있으면 그 화면을 이 프로젝트로 열고 끝난다."""
    try:
        mine = f"#p={live_runs.register(root).name}"
    except OSError:
        mine = ""
    srv, port = _open_or_join(root, ports)
    if srv is None:
        _show(f"http://127.0.0.1:{port}/{mine}", open_browser)
        print("이미 켜져 있는 현황판을 함께 씁니다.", flush=True)
        if requested_live_quota:
            print(
                "주의: 이미 켜져 있는 현황판에는 --live-quota 가 적용되지 않습니다. "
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
