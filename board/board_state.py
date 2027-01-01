"""작업 현황판의 순수 도메인 상태 계산 계층 (파일 · 네트워크 · 시계 · 프로세스 비의존).

표준 라이브러리와 순수 형제 도메인 모듈(`board_chart`, `board_items`)만 사용한다.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import board_chart
import board_items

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
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 90
MAX_VIEW = 300
RECENT = 12
_VALID_END_STATUSES = frozenset({"ok", "fail", "timeout", "ended_unknown"})
_ROUND_STR_RE = re.compile(r"^r?(\d+)$", re.IGNORECASE)
_UTC_MAX = datetime.max.replace(tzinfo=timezone.utc)
_UTC_MIN = datetime.min.replace(tzinfo=timezone.utc)

_found_problem = board_items.found_problem


def _never_alive(_pid: Any, _started: Any) -> bool:
    return False


def _run_is_alive(tool: object, pid: object, born: object, alive: Callable[[Any, Any], bool]) -> bool:
    """실행 기록이 살아 있는지 판정한다. AGY 합성 표식(agy_running)도 살아 있는 것으로 본다."""
    if tool == "agy_swarm" and born == "agy_running":
        return True
    try:
        return bool(alive(pid, born))
    except Exception:
        return False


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


def _skipped_gates(end_rec: dict[str, Any] | None) -> list[str]:
    raw = (end_rec or {}).get("skipped")
    if not isinstance(raw, list):
        return []
    return [g.strip() for g in raw if isinstance(g, str) and g.strip()]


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


def _flow_info(events: list[dict[str, Any]]) -> tuple[set[str], dict[str, datetime]]:
    """events.jsonl 의 flow 기록에서 (build_first 일감 집합, 종료 시각)을 모은다."""
    flow_wos: set[str] = set()
    flow_closed: dict[str, datetime] = {}
    for ev in events:
        if not isinstance(ev, dict) or ev.get("kind") != "flow":
            continue
        wo = str(ev.get("wo") or "").strip()
        if not wo:
            continue
        flow_wos.add(wo)
        step = str(ev.get("step") or "")
        if step == "start":
            flow_closed.pop(wo, None)
        elif step == "close":
            ts = _parse_ts(ev.get("ts"))
            if ts is not None:
                flow_closed[wo] = ts
    return flow_wos, flow_closed


def _log_counts(runs: list[dict[str, Any]], *, flow_wos: set[str] | frozenset[str] = frozenset()) -> dict[str, dict[str, int]]:
    """아직 줄이지 않은 전체 실행에서 일감별 실행 수와 되돌아온 수를 센다."""
    counts: dict[str, dict[str, int]] = {}
    for r in runs:
        wo = str(r["wo"] or "")
        bucket = counts.setdefault(wo, {"runs": 0, "returns": 0})
        bucket["runs"] += 1
        if _found_problem(r, build_first=board_items._is_build_first_wo(wo, flow_wos)):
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


def is_runs_complete(
    runs: list[dict[str, Any]],
    *,
    runs_readable: bool = True,
    skipped_lines: int = 0,
) -> bool:
    """실행 기록이 누락·손상 없이 완전한지 판정한다 (fail closed)."""
    if not runs_readable or skipped_lines > 0:
        return False
    started_runs: set[str] = set()
    ended_runs: set[str] = set()
    for rec in runs:
        if not isinstance(rec, dict):
            return False
        if any(not isinstance(k, str) or "\ufffd" in k for k in rec):
            return False
        ev = rec.get("ev")
        if ev not in ("start", "end"):
            return False
        run_id = rec.get("run")
        if not isinstance(run_id, str) or not run_id or "\ufffd" in run_id:
            return False
        if ev == "start":
            if "wo" not in rec:
                return False
            started_runs.add(run_id)
        else:
            ended_runs.add(run_id)
        wo = rec.get("wo")
        if wo is not None and (not isinstance(wo, str) or not wo.strip() or "\ufffd" in wo):
            return False
    return ended_runs <= started_runs


def closed_unrun_wait_wos(
    runs: list[dict[str, Any]],
    waits: list[dict[str, Any]],
    closed: dict[str, datetime | None],
    *,
    runs_complete: bool = True,
) -> set[str]:
    """실행 기록이 완전하고 실행이 없는 과거 일감 중, 모든 열린 대기 시각이 확인된 종료 시각 이전인 WO 집합."""
    if not runs_complete:
        return set()
    run_wos = {str(r.get("wo")) for r in runs if isinstance(r, dict) and r.get("wo")}
    waits_by_wo: dict[str, list[dict[str, Any]]] = {}
    for w in waits:
        wo = str(w.get("wo") or "")
        if wo and "\ufffd" not in wo:
            waits_by_wo.setdefault(wo, []).append(w)
    out: set[str] = set()
    for wo, bucket in waits_by_wo.items():
        if wo in run_wos or not bucket:
            continue
        tag = closed.get(wo)
        if tag is None:
            continue
        if all((dt := _parse_ts(w.get("since"))) is not None and dt <= tag for w in bucket):
            out.add(wo)
    return out


def build_state(
    runs: list[dict[str, Any]],
    events: list[dict[str, Any]],
    now: datetime,
    alive: Callable[[Any, Any], bool] = _never_alive,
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
    """실행 기록과 공식 원장 이벤트를 화면용 상태 dict 로 계산하는 순수 함수."""
    now_dt = _ensure_utc(now)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    waits, human, merged = _build_todo(events)
    flow_wos, flow_closed = _flow_info(events)
    effective_closed: dict[str, datetime | None] = dict(closed or {})
    for fwo, fdt in flow_closed.items():
        prev = effective_closed.get(fwo)
        if fwo not in effective_closed or (prev is not None and fdt > prev):
            effective_closed[fwo] = fdt
    eff_days = max(MIN_RETENTION_DAYS, min(MAX_RETENTION_DAYS, int(wait_days)))
    limit = now_dt - timedelta(days=eff_days)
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
            is_up = _run_is_alive(s.get("tool"), s.get("pid"), s.get("pid_started"), alive)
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
            "skipped": _skipped_gates(end_rec),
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
        if board_items.is_info_only_gate_fail(
            entry,
            build_first=board_items._is_build_first_wo(str(entry["wo"] or ""), flow_wos),
        ):
            entry["info_only"] = True
        by_id[run_id] = entry
        out_runs.append(entry)
        timeline.append((start_dt or _UTC_MIN, idx, True, entry))
        if end_dt is not None and start_dt is not None:
            timeline.append((end_dt, end_order[run_id], False, entry))

    # 기록은 초 단위다. 같은 초에 시작과 종료가 섞이면 기록한 줄 순서로 본다.
    timeline.sort(key=lambda e: (e[0], e[1]))
    ordered = [r for _, _, starting, r in timeline if starting]
    sources = board_items.mark_stages(timeline, flow_wos=flow_wos)
    # 가장 최근에 시작한 WO 기준 stage 계산
    with_wo = [r for r in ordered if isinstance(r["wo"], str) and r["wo"]]
    stage: dict[str, Any] | None = None
    if with_wo:
        active_wo = with_wo[-1]["wo"]
        wo_runs = [r for r in with_wo if r["wo"] == active_wo]
        active_bf = board_items._is_build_first_wo(str(active_wo), flow_wos)

        current = "build"
        for entry in reversed(wo_runs):
            role = entry.get("role")
            if isinstance(role, str) and role in _ROLE_TO_STAGE:
                current = _ROLE_TO_STAGE[role]
                break
        if any(t["wo"] == active_wo and t["stage"] == "H3" for t in todo):
            current = "test"
        last_run = wo_runs[-1]
        close_candidates = [r for r in wo_runs if not board_items.is_post_close_partial(r, build_first=active_bf)]
        started_last = (_parse_ts(close_candidates[-1].get("started")) or _UTC_MIN) if close_candidates else _UTC_MIN
        open_active_waits = any(t["wo"] == active_wo and not t["old"] for t in todo)
        has_live_run = any(r["state"] == "running" for r in wo_runs)
        done = (merged.get(active_wo, _UTC_MIN) >= started_last and active_wo in merged) or (
            active_wo in effective_closed
            and not open_active_waits
            and not has_live_run
            and (effective_closed[active_wo] is None or effective_closed[active_wo] >= started_last)
        )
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
            if _found_problem(entry, build_first=active_bf)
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

    effective_runs_complete = is_runs_complete(runs, runs_readable=runs_readable, skipped_lines=skipped_lines)
    item_titles = _fallback_titles(titles, ordered, starts)
    items = board_items.build_items(
        ordered, todo, merged, end_order, now_dt, item_titles, effective_closed, _token_total,
        flow_wos=flow_wos, workers=workers, runs_readable=effective_runs_complete,
    )
    closed_wait_wos = closed_unrun_wait_wos(ordered, todo, effective_closed, runs_complete=effective_runs_complete)
    if closed_wait_wos:
        todo = [t for t in todo if t["wo"] not in closed_wait_wos]
    if _snapshot:
        return {"items": items, "runs": ordered, "sources": sources}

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
        if _found_problem(r, build_first=board_items._is_build_first_wo(str(r["wo"] or ""), flow_wos))
    )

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
            dates.extend(e.get("ts") for e in events if isinstance(e, dict) and e.get("kind") in ("human_wait_start", "human_wait_end", "flow") and e.get("wo"))
            times = {d for raw in dates if (d := _parse_ts(raw)) is not None}
        if instant is not None:
            # 현재 PID나 나중에 기록된 판정으로 과거의 결과를 추측하지 않는다.
            def until(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
                return [r for r in records if isinstance(r, dict) and (d := _parse_ts(r.get("ts"))) and d <= instant]

            past = build_state(until(runs), until(events), instant, alive=lambda *_: True, titles=titles,
                               closed={k: v for k, v in effective_closed.items() if v and v <= instant},
                               workers=workers, skipped_lines=skipped_lines,
                               runs_readable=effective_runs_complete, _snapshot=True)
            ordered = past["runs"]
            candidates = past["items"]
            sources = past["sources"]
        selected = [i for i in candidates if (chart == "map" and not map_active) or i["active"] or (chart == "flow" and show_done and i["state"] == "done")]
        data = board_chart.chart(selected, ordered, chart, sources, page=map_page if chart == "map" else 0, all_items=candidates, flow_wos=flow_wos)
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
                "log_counts": _log_counts(out_runs, flow_wos=flow_wos),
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
