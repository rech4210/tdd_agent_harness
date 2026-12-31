"""현황판: 일감마다 지금 어디에 있고 왜 멈췄나, 그리고 사람을 기다리는 질문 (WO-H255).

`build_items` 는 파일 · 시계 · 프로세스를 보지 않는 순수 함수다. "지금 일감은 하나"라고 보지 않는다.
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
import tomllib
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

STAGES = ("test", "build", "check", "review", "merge")
ACTIVE_HOURS = 24
_BUILD_ROLES = frozenset({"implementer", "build", "builder", "worker", "fixer"})
_TEST_ROLES = frozenset({"test_author", "test", "spec", "spec_author"})
_REVIEW_ROLES = frozenset({"reviewer", "review", "adversary"})
_MIN = datetime.min.replace(tzinfo=timezone.utc)


def _when(raw: object) -> datetime:
    try:
        got = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return got if got.tzinfo else got.replace(tzinfo=timezone.utc)
    except ValueError:
        return _MIN


_CLEARED = frozenset({"PASS", "FEEDBACK PASS", "SLICE PASS", "ALL PASS"})  # 고른 검사만 본 PARTIAL PASS 는 아니다


def _judged(run: dict[str, Any]) -> bool:
    """판정이 난 검사나 검토인가. 도구가 고장 난 것은 판정이 아니다."""
    word = str(run["note"] or "").split(" ")[-1]
    if run["prelim"] or (run["role"] != "gate" and run["role"] not in _REVIEW_ROLES):
        return False
    return word in ("PASS", "FAIL", "REVISE", "BLOCK")


_PARTIAL_TASK_RE = re.compile(r"(?:^| · )G[A-Z0-9]+(?:,G[A-Z0-9]+)*$")


def is_info_only_gate_fail(run: dict[str, Any], *, build_first: bool = False) -> bool:
    """build_first 흐름에서 표시 전용 커버리지(G3)만 실패한 검사인가."""
    if not build_first or run.get("role") != "gate" or run.get("state") != "fail":
        return False
    failed = run.get("failed") or []
    return bool(failed) and all(isinstance(f, dict) and f.get("id") == "G3" for f in failed)


def is_post_close_partial(run: dict[str, Any], *, build_first: bool = False) -> bool:
    """종료된 build_first 일감을 다시 열지 않는 통과 부분 검사인가."""
    if not build_first or run.get("role") != "gate" or run.get("state") != "ok":
        return False
    note = run.get("note")
    if note == "PARTIAL PASS":
        return True
    return note is None and not run.get("failed") and bool(_PARTIAL_TASK_RE.search(str(run.get("task") or "")))


def found_problem(run: dict[str, Any], *, build_first: bool = False) -> bool:
    """판정으로 돌려보낸 검사·검토만 센다. 도구 실패와 예비 검사는 제외한다.

    build_first 흐름에서는 커버리지(G3)를 표시 전용으로 다루므로 G3 단독 실패는 반려로 세지 않는다.
    """
    if run["state"] != "fail" or not _judged(run) or str(run["note"]).split(" ")[-1] == "PASS":
        return False
    if is_info_only_gate_fail(run, build_first=build_first):
        return False
    return True


def _is_build_first_wo(wo: str, flow_wos: set[str] | frozenset[str]) -> bool:
    return bool(wo) and (wo in flow_wos or wo.startswith(("exp/", "agy/")))


def _stages(runs: list[dict[str, Any]], *, build_first: bool = False) -> list[str]:
    """실행마다 어느 단계인가. 옛 절차에서 만들기 전의 검사와 대상을 모르는 검토는 테스트 단계로 본다."""
    out: list[str] = []
    built = False
    for r in runs:
        role = r["role"]
        if role in _BUILD_ROLES:
            built = True
            out.append("build")
        elif role in _TEST_ROLES:
            out.append("test")
        elif role == "gate":
            out.append("check" if (built or build_first) else "test")
        elif role in _REVIEW_ROLES:
            out.append({"tests": "test", "impl": "review"}.get(str(r["scope"]), "review" if (built or build_first) else "test"))
        else:
            out.append(out[-1] if out else "build")
    return out


def _next(stage: str, run: dict[str, Any]) -> str | None:
    """막힘없이 끝났을 때 이어질 단계. 고른 검사만 통과했거나 판정이 없으면 모른다."""
    if run["role"] in _BUILD_ROLES:
        return "check"
    if not _judged(run):
        return None
    if run["role"] == "gate":
        return "review" if stage == "check" and str(run["note"]) in ("SLICE PASS", "ALL PASS") else None
    return {"test": "build", "review": "merge"}.get(stage)


def mark_stages(
    timeline: list[tuple[datetime, int, bool, dict[str, Any]]],
    *,
    flow_wos: set[str] | frozenset[str] = frozenset(),
) -> dict[str, str]:
    """시작할 때 단계를 정하고 끝날 때 판정을 반영한다. 새 바퀴의 첫 실행 → 돌려보낸 실행."""
    groups: dict[str, list[tuple[bool, dict[str, Any]]]] = {}
    for _, _, starting, run in timeline:
        groups.setdefault(str(run["wo"] or ""), []).append((starting, run))
    sources = {}
    for wo, group in groups.items():
        bf = _is_build_first_wo(wo, flow_wos)
        stages = iter(_stages([run for starting, run in group if starting], build_first=bf))
        lap = 0
        begun: dict[str, int] = {}
        pending: dict[int, tuple[int, str]] = {}  # 단계별로 마지막 거부가 끝난 순서와 실행 번호
        for order, (starting, run) in enumerate(group):
            key = run["run"]
            if starting:
                begun[key] = order
                stage = next(stages)
                # 검사와 검토가 함께 돌려보내도 한 번만 돌아간다. 선은 마지막 거부에서 잇는다.
                crossed = [s for s in pending if s > STAGES.index(stage)]
                if crossed:
                    sources[key] = max(pending.pop(s) for s in crossed)[1]
                    lap += 1
                run.update(stage=stage, lap=lap)
                continue
            if key not in begun or not _judged(run):
                continue
            index = STAGES.index(run["stage"])
            if found_problem(run, build_first=bf):
                pending[index] = (order, key)
            elif (index in pending and begun[key] > pending[index][0]
                  and run["state"] == "ok" and run["note"] in _CLEARED):
                # 거부 뒤 새로 시작한 같은 단계의 통과만 유효하다. 병행한 통과는 재검사가 아니다.
                del pending[index]
    return sources


def build_items(
    runs: list[dict[str, Any]],
    waits: list[dict[str, Any]],
    merged: dict[str, datetime],
    end_order: dict[str, int],
    now: datetime,
    titles: dict[str, str],
    closed: dict[str, datetime | None],
    total: Callable[[object], int | None],
    *,
    flow_wos: set[str] | frozenset[str] = frozenset(),
    workers: dict[str, int] | None = None,
    runs_readable: bool = True,
) -> list[dict[str, Any]]:
    """일감마다 한 줄. 사람을 기다리는 것 → 막히거나 되돌아온 것 → 일하는 것 → 나머지 → 끝난 것 순서다."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        if r["wo"]:
            groups.setdefault(str(r["wo"]), []).append(r)
    for w in waits:
        if w["wo"]:
            groups.setdefault(str(w["wo"]), [])
    out = []
    for wo, mine in groups.items():
        bf = _is_build_first_wo(wo, flow_wos)
        stages = [r["stage"] for r in mine]
        all_waits = [w for w in waits if w["wo"] == wo]
        asks = [w for w in all_waits if not w["old"]]
        live = [r for r in mine if r["state"] == "running"]
        judged = [r for r in mine if _judged(r) and r["run"] in end_order]
        verdict = max(judged, key=lambda r: end_order[r["run"]]) if judged else None
        returned = verdict if verdict is not None and found_problem(verdict, build_first=bf) else None
        reviews = [r for r in judged if r["role"] in _REVIEW_ROLES]
        last_review = max(reviews, key=lambda r: end_order[r["run"]]) if reviews else None
        streak = (last_review["streak"] if last_review and found_problem(last_review, build_first=bf)
                  and isinstance(last_review["streak"], int) else 0)
        times = 0
        if returned is not None and returned["role"] != "gate" and isinstance(returned["streak"], int):
            times = returned["streak"]  # 검토 도구가 남긴 횟수가 정본이다. 다른 셈과 섞지 않는다
        elif returned is not None:
            kind = (returned["role"] == "gate", stages[mine.index(returned)])
            same = sorted((r for r in judged if (r["role"] == "gate", stages[mine.index(r)]) == kind), key=lambda r: end_order[r["run"]])
            while times < len(same) and found_problem(same[-1 - times], build_first=bf):
                times += 1
        # 마지막으로 끝난 실행이 지금 자리다. 안에서 부른 검사가 먼저 끝나고 부른 쪽이 나중에 실패할 수 있다
        ended = [r for r in mine if r["run"] in end_order]
        newest = mine[-1] if mine else None
        last = newest if newest is None or newest["state"] == "unknown" or not ended else max(ended, key=lambda r: end_order[r["run"]])
        at = stages[mine.index(last)] if last is not None else "test"
        stage = stages[mine.index(live[-1])] if live else at
        if any(w["stage"] == "H3" for w in asks):
            stage = "test"
        if any(w["stage"] == "MERGE" for w in asks):
            stage = "merge"
        moved = max([_when(r["started"]) + timedelta(seconds=r["seconds"] or 0) for r in mine if r["state"] != "unknown"]
                    + [_when(r["started"]) for r in mine] + [_when(w["since"]) for w in asks], default=_MIN)
        close_candidates = [r for r in mine if not is_post_close_partial(r, build_first=bf)]
        begun = _when(close_candidates[-1]["started"]) if close_candidates else _MIN
        done = wo in merged and merged[wo] >= begun
        done_at = merged[wo] if done else None
        def _wait_before_close(w: dict[str, Any], close_dt: datetime) -> bool:
            raw = w.get("since")
            if not raw:
                return False
            dt = _when(raw)
            return dt != _MIN and dt <= close_dt

        if wo in closed and not live and not asks:  # 종료 태그. 태그 뒤에 다시 시작했으면 끝난 것이 아니다
            tag = closed[wo]
            if not mine:
                if (
                    not done
                    and runs_readable
                    and tag is not None
                    and all(_wait_before_close(w, tag) for w in all_waits)
                ):
                    done, done_at = True, tag
            elif not done and (tag is None or tag >= begun):
                done, done_at = True, tag
        elif not done and not mine and not live and wo in closed and runs_readable:
            # live_runs 이전 이력 일감: 실행 기록을 정상으로 읽었고 실행이 없으며,
            # 모든 열린 대기 시각이 확인 가능하고 종료 시각 이전이면 종료된 것이다
            tag = closed[wo]
            if tag is not None and all_waits and all(_wait_before_close(w, tag) for w in all_waits):
                done, done_at = True, tag
        if done:
            stage, state = "merge", "done"
        elif asks:
            state = "waiting"
        elif live:
            state = "running"
        elif (
            last is not None
            and last["state"] in ("fail", "timeout")
            and not found_problem(last, build_first=bf)
            and not is_info_only_gate_fail(last, build_first=bf)
            and not last["prelim"]
        ):
            state = "stuck"  # 도구가 고장 났거나 작업자가 막혔다. 끝낸 것이 아니다
        elif returned is not None and last is not None and at != "build":
            state = "returned"
        elif last is not None and last["state"] == "ended_unknown":
            state = "ended_unknown"
        else:
            state = "idle"
        counts = [t for r in mine if (t := total(r["tokens"])) is not None]
        rounds = [r["round"] for r in (live or mine) if r["round"] is not None]
        lost = [r for k, r in enumerate(mine) if r["state"] == "unknown" and k == len(mine) - 1]
        out.append({
            "wo": wo,
            "title": titles.get(wo),
            "stage": stage,
            "state": state,
            "done_at": done_at.isoformat().replace("+00:00", "Z") if done_at and done_at != _MIN else None,
            "round": rounds[-1] if rounds else None,
            "returned": None if done or returned is None else {
                "stage": stages[mine.index(returned)], "note": returned["note"], "reason": returned["reason"], "failed": returned["failed"],
                "times": times},
            "streak": 0 if done else streak,
            "advice": last_review["advice"] if last_review and streak > 1 and not done else None,
            "trouble": last["note"] if state == "stuck" and last is not None else None,
            "next": _next(at, last) if state == "idle" and last is not None and last["state"] == "ok" else None,
            "running": len(live),
            "runs": len(mine),
            "workers": int((workers or {}).get(wo, 0)),
            "unknown": len(lost),
            "tokens": sum(counts) if counts else None,
            "last": moved.strftime("%Y-%m-%dT%H:%M:%SZ") if moved != _MIN else None,
            "active": not done and (bool(live or asks) or moved >= now - timedelta(hours=ACTIVE_HOURS)),
        })
    rank = {"waiting": 0, "stuck": 1, "returned": 1, "running": 2, "idle": 3, "ended_unknown": 4, "done": 5}
    out.sort(key=lambda i: str(i["last"] or ""), reverse=True)
    out.sort(key=lambda i: (not i["active"], rank[i["state"]]))
    return out


PLAN_LIMIT = 12
_TITLES: dict[Path, tuple[tuple[int, int], dict[str, tuple[str, tuple[str, ...] | None]]]] = {}


def _parse_depends(value: dict[str, Any]) -> tuple[str, ...] | None:
    if "depends" not in value:
        return ()
    raw = value["depends"]
    if not isinstance(raw, list):
        return None
    seen: dict[str, None] = {}
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            return None
        seen.setdefault(item.strip(), None)
    return tuple(seen)


def read_slices(roots: list[Path]) -> tuple[dict[str, tuple[str, tuple[str, ...] | None]], bool]:
    """일감 이름과 선행 일감. 앞에 준 폴더가 먼저다. (목록, 정상 읽기 여부)."""
    out: dict[str, tuple[str, tuple[str, ...] | None]] = {}
    ok = True
    for root in roots:
        path = root / "config" / "slices.toml"
        try:
            st = path.stat()
        except FileNotFoundError:
            _TITLES.pop(path, None)
            continue
        except OSError:
            _TITLES.pop(path, None)
            ok = False
            continue
        sig = (st.st_mtime_ns, st.st_size)
        cached = _TITLES.get(path)
        if cached is None or cached[0] != sig:
            try:
                doc = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                _TITLES.pop(path, None)
                ok = False
                continue
            if "slice" in doc and not isinstance(doc["slice"], dict):
                _TITLES.pop(path, None)
                ok = False
                continue
            table = doc.get("slice")
            rows = table.items() if isinstance(table, dict) else ()
            parsed: dict[str, tuple[str, tuple[str, ...] | None]] = {}
            for k, v in rows:
                if not isinstance(k, str) or not k.strip() or not isinstance(v, dict):
                    continue
                raw_title = v.get("title")
                if not isinstance(raw_title, str) or not raw_title.strip():
                    continue
                parsed[k] = (raw_title.strip(), _parse_depends(v))
            cached = (sig, parsed)
            _TITLES[path] = cached
        for k, entry in cached[1].items():
            out.setdefault(k, entry)
    return out, ok


_WORK_ORDER_LIMIT = 65536
_FALLBACK_TITLE_LIMIT = 120
_MACHINE_TASK_PREFIXES = ("게이트 판정 ·", "피드백 검사 ·", "검토 (", "문서 감사 (")


def read_work_order_titles(roots: list[Path]) -> dict[str, str]:
    """work_orders/<ID>.md 의 첫 '# ' 제목을 안전하게 읽는다. 앞에 준 폴더가 먼저다."""
    out: dict[str, str] = {}
    for root in roots:
        wo_dir = root / "work_orders"
        if _dir_status(wo_dir) != "dir":
            continue
        try:
            wo_dir_resolved = wo_dir.resolve()
            entries = sorted(wo_dir.iterdir(), key=lambda p: p.name)
        except (OSError, ValueError, RuntimeError):
            continue
        for entry in entries:
            if entry.suffix.lower() != ".md":
                continue
            wo = entry.stem.strip()
            if not wo or wo in out:
                continue
            body = _read_regular_file(entry, wo_dir_resolved, entry.name, _WORK_ORDER_LIMIT)
            if body is None:
                continue
            try:
                text = body.decode("utf-8-sig")
            except ValueError:
                continue
            heading = ""
            for raw_line in text.splitlines():
                stripped = raw_line.lstrip("\ufeff").strip()
                if not stripped:
                    continue
                if stripped.startswith("# "):
                    heading = stripped[2:].strip()
                    break
            if not heading or heading.casefold() == wo.casefold():
                continue
            prefix_re = re.compile(rf"^{re.escape(wo)}(?:\s*[:—–·]\s*|\s+-\s*|\s+)", re.IGNORECASE)
            cleaned = " ".join(prefix_re.sub("", heading, count=1).split())
            if not cleaned:
                continue
            out[wo] = cleaned if len(cleaned) <= _FALLBACK_TITLE_LIMIT else cleaned[: _FALLBACK_TITLE_LIMIT - 1] + "…"
    return out


def fallback_run_title(runs: list[dict[str, Any]], wo: str) -> str | None:
    """등록 원제와 작업지시서 제목이 없을 때 해당 일감의 최신 비기계적 실행 task 를 돌려준다."""
    if not isinstance(wo, str) or not wo.strip():
        return None
    for rec in reversed(runs):
        if not isinstance(rec, dict):
            continue
        if "ev" in rec and rec.get("ev") != "start":
            continue
        if rec.get("wo") != wo:
            continue
        task = rec.get("task")
        if not isinstance(task, str):
            continue
        clean = " ".join(task.split())
        if not clean or clean.startswith(_MACHINE_TASK_PREFIXES):
            continue
        return clean if len(clean) <= _FALLBACK_TITLE_LIMIT else clean[: _FALLBACK_TITLE_LIMIT - 1] + "…"
    return None


def read_titles(roots: list[Path]) -> dict[str, str]:
    """일감 이름. slices.toml 이 먼저고 없으면 work_orders/<ID>.md 첫 제목을 쓴다. 앞에 준 폴더가 먼저다."""
    out = {k: title for k, (title, _) in read_slices(roots)[0].items()}
    for k, title in read_work_order_titles(roots).items():
        out.setdefault(k, title)
    return out


def build_plan(
    slices: dict[str, tuple[str, tuple[str, ...] | None]],
    items: list[dict[str, Any]],
    closed: dict[str, datetime | None],
    merged: dict[str, datetime],
    recorded: set[str] | frozenset[str] = frozenset(),
    limit: int = PLAN_LIMIT,
) -> dict[str, Any]:
    """등록됐지만 실행·원장 기록·종료 태그·합친 기록이 없는 일감 후보."""
    item_by_wo = {str(i["wo"]): i for i in items if i.get("wo")}
    titles = {wo: title for wo, (title, _) in slices.items()}

    def is_done(dep: str) -> bool:
        item = item_by_wo.get(dep)
        if item is not None:
            return item.get("state") == "done"
        return dep in closed or dep in merged

    rows: list[dict[str, Any]] = []
    total = 0
    for wo, (title, deps) in slices.items():
        if deps is None or wo in item_by_wo or wo in closed or wo in merged or wo in recorded:
            continue
        total += 1
        if len(rows) < limit:
            rows.append({
                "wo": wo,
                "title": title,
                "after": [titles.get(dep) or f"이름 없는 일감 ({dep})" for dep in deps if not is_done(dep)],
            })
    return {"rows": rows, "more": max(0, total - len(rows))}


def worktrees(root: Path) -> list[Path]:
    """이 저장소의 다른 작업 폴더. git 을 부르지 않고 .git 안의 기록만 읽는다."""
    out = []
    try:
        notes = sorted((root / ".git" / "worktrees").glob("*/gitdir"))
    except OSError:
        return out
    for note in notes:
        try:
            raw = note.read_text(encoding="utf-8").strip()
            if raw:
                p = Path(raw)
                out.append((p if p.is_absolute() else (note.parent / p).resolve()).parent)
        except (OSError, ValueError, RuntimeError):
            continue
    return out


_HEAD_REF_LIMIT = 1024
_REFLOG_LIMIT = 4 * 1024 * 1024
_DECISIONS_LIMIT = 2 * 1024 * 1024
_REFLOG_TZ_RE = re.compile(r"^[+-]\d{4}$")
_REFLOG_REVERT_ENTRY_RE = re.compile(
    r"^(?:commit(?:\s*\([^)]*\))?:\s*revert\b|revert:)",
    re.IGNORECASE,
)
_REFLOG_REVERT_WORD_RE = re.compile(r"\brevert\b", re.IGNORECASE)
_REFLOG_SKIP_PHRASES = ("미병합", "합치지 않")
_REFLOG_MERGE_PREFIX_RE = re.compile(r"^merge\s+([^\s:]+):\s*.*Merge made by", re.IGNORECASE)
_REFLOG_MERGE_BRANCH_RE = re.compile(r"\bMerge branch\s+'([^']+)'", re.IGNORECASE)
_XREF_START_RE = re.compile(
    r"\(\s*(?:참고|후속|선행|ref|see)(?:\s*[:：]|\s+)",
    re.IGNORECASE,
)
_HD_HEADING_RE = re.compile(r"^## HD-\d+\b.*$")
_HD_DATE_PAREN_RE = re.compile(r"\((\d{4})-(\d{2})-(\d{2})(?:\s*[,·]([^)]*))?\)")
_HD_WO_RE = re.compile(r"(?<![A-Za-z0-9_-])(WO-[A-Za-z0-9_-]+)(?![A-Za-z0-9_-])", re.IGNORECASE)
_WO_PREFIX_RE = re.compile(r"^WO-([A-Za-z]+)\d+[A-Za-z0-9_-]*$", re.IGNORECASE)
_DECISIONS_MERGE_PHRASES = (
    "로컬 main에 합쳤다",
    "main에 합침",
    "main 에 합침",
    "main 에 합쳤다",
    "합쳤다(",
    "합침(",
)
_DECISIONS_REFUSAL_PHRASES = (
    "합치지 않",
    "병합하지 않",
    "미병합 유지",
    "미병합 상태",
    "병합 취소",
)
_PER_WO_EXCLUDE_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(WO-[A-Za-z0-9_-]+)(?![A-Za-z0-9_-])`?"
    r"(?:은|는|만|도|이|가)?(?:\s*[:：—–·\-]?\s*|\s*\(\s*)"
    r"(?:보류|미병합(?!\s*(?:실험|작업\s*폴더|워크트리|가지|브랜치))|병합\s*제외|병합\s*보류|제외|합치지\s*않|병합하지\s*않)",
    re.IGNORECASE,
)
_PER_SHORT_EXCLUDE_RE = re.compile(
    r"(?<![A-Za-z0-9_-])([A-Za-z]+\d+[A-Za-z0-9_-]*)(?![A-Za-z0-9_-])`?"
    r"(?:은|는|만|도|이|가)?(?:\s*[:：—–·\-]?\s*|\s*\(\s*)"
    r"(?:보류|미병합(?!\s*(?:실험|작업\s*폴더|워크트리|가지|브랜치))|병합\s*제외|병합\s*보류|제외|합치지\s*않|병합하지\s*않)",
    re.IGNORECASE,
)
_REFLOG_CACHE: dict[Path, tuple[tuple[int, int], tuple[tuple[int, str, str, str], ...]]] = {}
_DECISIONS_CACHE: dict[Path, tuple[tuple[int, int], dict[str, datetime]]] = {}


def _parse_tz_offset(tz_raw: str) -> timezone:
    sign = 1 if tz_raw[0] == "+" else -1
    hours = int(tz_raw[1:3])
    minutes = int(tz_raw[3:5])
    return timezone(timedelta(minutes=sign * (hours * 60 + minutes)))


def _strip_xref_notes(msg: str) -> str:
    """괄호 안 참고·후속·선행·ref·see 구간을 중첩 괄호까지 포함해 제거한다.

    닫는 괄호가 부족해 경계가 불확실하면 그 여는 괄호부터 끝까지 fail-closed 로 잘라낸다.
    """
    out: list[str] = []
    pos = 0
    n = len(msg)
    while pos < n:
        m = _XREF_START_RE.search(msg, pos)
        if m is None:
            out.append(msg[pos:])
            break
        out.append(msg[pos : m.start()])
        depth = 0
        i = m.start()
        while i < n:
            ch = msg[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
        if depth > 0:
            break
        pos = i
    return "".join(out)


def _reflog_target_text(cleaned_msg: str) -> str:
    prefix_match = _REFLOG_MERGE_PREFIX_RE.match(cleaned_msg)
    if prefix_match is not None:
        return prefix_match.group(1)
    branch_match = _REFLOG_MERGE_BRANCH_RE.search(cleaned_msg)
    if branch_match is not None:
        return branch_match.group(1)
    return cleaned_msg


def _parse_reflog_merges(text: str) -> tuple[tuple[int, str, str, str], ...]:
    entries: list[tuple[int, str, str, str]] = []
    for raw_line in text.splitlines():
        header, sep, msg = raw_line.partition("\t")
        if not sep or not msg:
            continue
        cleaned = _strip_xref_notes(msg)
        is_revert = _REFLOG_REVERT_ENTRY_RE.match(cleaned) is not None
        is_merge = (cleaned.startswith("merge ") and "Merge made by" in cleaned) or cleaned.startswith("commit (merge):")
        if not is_revert and not is_merge:
            continue
        if not is_revert and (
            _REFLOG_REVERT_WORD_RE.search(cleaned) is not None
            or any(skip in cleaned for skip in _REFLOG_SKIP_PHRASES)
        ):
            continue
        parts = header.rsplit(" ", 2)
        if len(parts) != 3:
            continue
        prefix, ts_raw, tz_raw = parts
        if not (ts_raw.isascii() and ts_raw.isdigit() and _REFLOG_TZ_RE.fullmatch(tz_raw)):
            continue
        oids = prefix.split(" ", 2)
        if len(oids) < 2 or not (is_valid_oid(oids[0]) and is_valid_oid(oids[1])):
            continue
        unix_ts = int(ts_raw)
        if unix_ts <= 0:
            continue
        kind = "revert" if is_revert else "merge"
        entries.append((unix_ts, tz_raw, kind, _reflog_target_text(cleaned)))
    return tuple(entries)


def _wo_reflog_pattern(wo: str) -> re.Pattern[str]:
    low = wo.lower()
    compact = low.replace("-", "")
    wo_branches: list[str] = [f"wo/{compact}"]
    if low.startswith("wo-"):
        short = low[3:]
        if short:
            wo_branches.append(f"wo/{short}")
            short_compact = short.replace("-", "")
            if short_compact and short_compact != short:
                wo_branches.append(f"wo/{short_compact}")
    branch_alt = "|".join(re.escape(tok) for tok in dict.fromkeys(wo_branches))
    return re.compile(
        rf"(?<![A-Za-z0-9_-])(?:(?:{branch_alt})(?![A-Za-z0-9_/-])|{re.escape(low)}(?![A-Za-z0-9_-]))",
        re.IGNORECASE,
    )


def _read_reflog_state(root: Path, wos: set[str]) -> tuple[dict[str, datetime], dict[str, datetime]]:
    """주 브랜치 reflog 의 병합·되돌리기 기록에서 (닫힌 시각, 되돌린 시각)을 시간순으로 읽는다."""
    git_dir = root / ".git"
    if _dir_status(git_dir) != "dir":
        return {}, {}
    try:
        git_dir_resolved = git_dir.resolve()
    except (OSError, ValueError, RuntimeError):
        return {}, {}
    head_body = _read_regular_file(git_dir / "HEAD", git_dir_resolved, "HEAD", _HEAD_REF_LIMIT)
    if head_body is None:
        return {}, {}
    try:
        head_text = head_body.decode("utf-8").strip()
    except ValueError:
        return {}, {}
    if not head_text.startswith("ref: refs/heads/"):
        return {}, {}
    branch = head_text[len("ref: refs/heads/"):].strip()
    if (not branch or "\x00" in branch or "\\" in branch or ":" in branch
            or branch.startswith("/") or branch.endswith("/")
            or Path(branch).is_absolute() or Path(branch).drive):
        return {}, {}
    branch_parts = branch.split("/")
    if any(part in ("", ".", "..") for part in branch_parts):
        return {}, {}
    cur = git_dir
    for part in ("logs", "refs", "heads", *branch_parts[:-1]):
        cur = cur / part
        if _dir_status(cur) != "dir":
            return {}, {}
    try:
        parent_resolved = cur.resolve()
    except (OSError, ValueError, RuntimeError):
        return {}, {}
    if not parent_resolved.is_relative_to(git_dir_resolved):
        return {}, {}
    log_name = branch_parts[-1]
    log_path = cur / log_name
    try:
        st = log_path.lstat()
    except OSError:
        return {}, {}
    if _is_link_or_junction(log_path, st) or not stat.S_ISREG(st.st_mode) or st.st_size > _REFLOG_LIMIT:
        return {}, {}
    try:
        resolved = log_path.resolve()
    except (OSError, ValueError, RuntimeError):
        return {}, {}
    if resolved.parent != parent_resolved or resolved.name != log_name:
        return {}, {}
    sig = (st.st_mtime_ns, st.st_size)
    cached = _REFLOG_CACHE.get(resolved)
    if cached is None or cached[0] != sig:
        body = _read_regular_file(log_path, parent_resolved, log_name, _REFLOG_LIMIT)
        if body is None:
            _REFLOG_CACHE.pop(resolved, None)
            return {}, {}
        entries = _parse_reflog_merges(body.decode("utf-8", errors="replace"))
        _REFLOG_CACHE[resolved] = (sig, entries)
    else:
        entries = cached[1]
    if not entries:
        return {}, {}
    patterns = {wo: _wo_reflog_pattern(wo) for wo in wos}
    latest: dict[str, tuple[int, int, str, str]] = {}
    for idx, (unix_ts, tz_raw, kind, target) in enumerate(entries):
        for wo, pat in patterns.items():
            if pat.search(target):
                prev = latest.get(wo)
                if prev is None or (unix_ts, idx) >= (prev[0], prev[1]):
                    latest[wo] = (unix_ts, idx, tz_raw, kind)
    closed: dict[str, datetime] = {}
    reverted: dict[str, datetime] = {}
    for wo, (unix_ts, _idx, tz_raw, kind) in latest.items():
        try:
            if kind == "merge":
                closed[wo] = datetime.fromtimestamp(unix_ts, timezone.utc)
            else:
                # Preserve reflog timezone so local-dated DECISIONS.md entries compare on the same calendar date (F2).
                reverted[wo] = datetime.fromtimestamp(unix_ts, _parse_tz_offset(tz_raw))
        except (OSError, OverflowError, ValueError):
            continue
    return closed, reverted


def _read_reflog_closed(root: Path, wos: set[str]) -> dict[str, datetime]:
    """주 브랜치 reflog 의 병합 기록에서 닫힌 일감의 최신 UTC 시각을 읽는다."""
    return _read_reflog_state(root, wos)[0]


def _extract_heading_wos(text: str) -> set[str]:
    found: set[str] = set()
    for wm in _HD_WO_RE.finditer(text):
        wo_id = wm.group(1)
        found.add(wo_id.casefold())
        pm = _WO_PREFIX_RE.fullmatch(wo_id)
        if pm:
            prefix = pm.group(1)
            short_re = re.compile(
                rf"\s*[·,]\s*(?:WO-)?({re.escape(prefix)}\d+[A-Za-z0-9_-]*)(?![A-Za-z0-9_-])",
                re.IGNORECASE,
            )
            pos = wm.end()
            while True:
                sm = short_re.match(text, pos)
                if not sm:
                    break
                found.add(f"wo-{sm.group(1)}".casefold())
                pos = sm.end()
    return found


def _extract_excluded_wos(text: str, heading_wos: set[str]) -> tuple[set[str], str]:
    excluded: set[str] = set()
    for m in _PER_WO_EXCLUDE_RE.finditer(text):
        excluded.add(m.group(1).casefold())
    residual = _PER_WO_EXCLUDE_RE.sub("", text)
    if heading_wos:
        for m in _PER_SHORT_EXCLUDE_RE.finditer(residual):
            cand = f"wo-{m.group(1)}".casefold()
            if cand in heading_wos:
                excluded.add(cand)
        residual = _PER_SHORT_EXCLUDE_RE.sub(
            lambda m: "" if f"wo-{m.group(1)}".casefold() in heading_wos else m.group(0),
            residual,
        )
    return excluded, residual


def _parse_decisions_merged(text: str) -> dict[str, datetime]:
    out: dict[str, datetime] = {}
    heading: str | None = None
    body_lines: list[str] = []

    def finish() -> None:
        if heading is None:
            return
        dm = _HD_DATE_PAREN_RE.search(heading)
        if dm is None:
            return
        try:
            closed_dt = datetime(int(dm.group(1)), int(dm.group(2)), int(dm.group(3)), tzinfo=timezone.utc)
        except ValueError:
            return
        paren_rest = dm.group(4) or ""
        wos_found = _extract_heading_wos(paren_rest) or _extract_heading_wos(heading)
        if not wos_found:
            return
        body = "\n".join(body_lines)
        if not any(phrase in body for phrase in _DECISIONS_MERGE_PHRASES):
            return
        excluded_h, _ = _extract_excluded_wos(heading, wos_found)
        excluded_b, residual_body = _extract_excluded_wos(body, wos_found)
        excluded = excluded_h | excluded_b
        if any(phrase in residual_body for phrase in _DECISIONS_REFUSAL_PHRASES):
            return
        for key in wos_found - excluded:
            prev = out.get(key)
            if prev is None or closed_dt > prev:
                out[key] = closed_dt

    for line in text.splitlines():
        if line.startswith("## "):
            finish()
            if _HD_HEADING_RE.match(line):
                heading = line
                body_lines = []
            else:
                heading = None
                body_lines = []
        elif heading is not None:
            body_lines.append(line)
    finish()
    return out


def _read_decisions_closed(root: Path, wos: set[str]) -> dict[str, datetime]:
    """dev/DECISIONS.md 의 병합 확정 HD 항목에서 닫힌 일감의 UTC 날짜를 읽는다."""
    dev_dir = root / "dev"
    if _dir_status(dev_dir) != "dir":
        return {}
    try:
        dev_dir_resolved = dev_dir.resolve()
    except (OSError, ValueError, RuntimeError):
        return {}
    path = dev_dir / "DECISIONS.md"
    try:
        st = path.lstat()
    except OSError:
        return {}
    if _is_link_or_junction(path, st) or not stat.S_ISREG(st.st_mode) or st.st_size > _DECISIONS_LIMIT:
        return {}
    try:
        resolved = path.resolve()
    except (OSError, ValueError, RuntimeError):
        return {}
    if resolved.parent != dev_dir_resolved or resolved.name != "DECISIONS.md":
        return {}
    sig = (st.st_mtime_ns, st.st_size)
    cached = _DECISIONS_CACHE.get(resolved)
    if cached is None or cached[0] != sig:
        body = _read_regular_file(path, dev_dir_resolved, "DECISIONS.md", _DECISIONS_LIMIT)
        if body is None:
            _DECISIONS_CACHE.pop(resolved, None)
            return {}
        try:
            text = body.decode("utf-8-sig")
        except ValueError:
            _DECISIONS_CACHE.pop(resolved, None)
            return {}
        parsed = _parse_decisions_merged(text)
        _DECISIONS_CACHE[resolved] = (sig, parsed)
    else:
        parsed = cached[1]
    if not parsed:
        return {}
    return {wo: dt for wo in wos if (dt := parsed.get(wo.casefold())) is not None}


def read_closed(root: Path, wos: set[str]) -> dict[str, datetime | None]:
    """종료 태그(1차)와 주 브랜치 reflog · 결정 기록(2차)으로 닫힌 일감을 찾는다. git 을 부르지 않는다."""
    if not wos:
        return {}
    pattern = "{compact}-closed"
    try:
        given = tomllib.loads((root / "config" / "gates.toml").read_text(encoding="utf-8")).get("harness", {}).get("closed_tag")
        pattern = given if isinstance(given, str) and given else pattern
    except (OSError, ValueError, AttributeError):
        pass
    out: dict[str, datetime | None] = {}
    try:
        packed = {x.split(" ", 1)[1].strip() for x in (root / ".git" / "packed-refs").read_text(encoding="utf-8").splitlines() if " refs/tags/" in x}
    except (OSError, ValueError):
        packed = set()
    try:
        tags_dir = (root / ".git" / "refs" / "tags").resolve()
    except (OSError, ValueError, RuntimeError):
        tags_dir = None
    if tags_dir is not None:
        for wo in wos:
            try:
                tag = pattern.format(compact=wo.lower().replace("-", ""), wo=wo)
                if (not tag or "\x00" in tag or "\\" in tag or ":" in tag or tag.startswith("/")
                        or Path(tag).is_absolute() or Path(tag).drive
                        or any(part in ("", ".", "..") for part in tag.split("/"))):
                    continue
                loose = root / ".git" / "refs" / "tags" / tag
                resolved = loose.resolve()
                if resolved == tags_dir or not resolved.is_relative_to(tags_dir):
                    continue
                name = "refs/tags/" + tag
                if loose.is_file():
                    out[wo] = datetime.fromtimestamp(loose.stat().st_mtime, timezone.utc)
                elif name in packed:
                    out[wo] = None
            except (OSError, ValueError, KeyError, IndexError, RuntimeError):
                continue
    remaining = {wo for wo in wos if isinstance(wo, str) and wo.strip() and wo not in out}
    reverted_reflog: dict[str, datetime] = {}
    if remaining:
        reflog_closed, reverted_reflog = _read_reflog_state(root, remaining)
        for wo, closed_at in reflog_closed.items():
            out[wo] = closed_at
        remaining = {wo for wo in remaining if wo not in out}
    if remaining:
        for wo, closed_at in _read_decisions_closed(root, remaining).items():
            rev_dt = reverted_reflog.get(wo)
            if rev_dt is not None and closed_at.date() <= rev_dt.date():
                continue
            out[wo] = closed_at
    return out


_CLOSED_TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*-closed(?:-[0-9]+)?")
_OID_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_CLOSED_TAG_MAX_LEN = 128
_LOOSE_REF_LIMIT = 256
_PACKED_REFS_LIMIT = 4 * 1024 * 1024


def is_valid_closed_tag(tag: object) -> bool:
    """허용하는 종료 태그 이름(-closed 또는 -closed-숫자 단일 파일명)인가."""
    return isinstance(tag, str) and len(tag) <= _CLOSED_TAG_MAX_LEN and _CLOSED_TAG_RE.fullmatch(tag) is not None


def is_valid_oid(oid: object) -> bool:
    """소문자 40자리(SHA-1) 또는 64자리(SHA-256) 전체 git 객체 ID 인가."""
    return isinstance(oid, str) and _OID_RE.fullmatch(oid) is not None


_LINK_REPARSE_TAGS = frozenset({
    getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
    getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
})


def _is_link_or_junction(path: Path, st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in _LINK_REPARSE_TAGS:
        return True
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction()) if callable(is_junction) else False
    except OSError:
        return True


def _dir_status(path: Path) -> str:
    """'dir' | 'missing' | 'bad' (심볼릭 링크·junction·비디렉터리·오류)."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "bad"
    if _is_link_or_junction(path, st):
        return "bad"
    return "dir" if stat.S_ISDIR(st.st_mode) else "bad"


def _read_regular_file(path: Path, parent_resolved: Path, expected_name: str, limit: int) -> bytes | None:
    """심볼릭 링크·경로 이탈·크기 초과 없이 일반 파일만 읽는다."""
    try:
        st = path.lstat()
        if _is_link_or_junction(path, st) or not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        resolved = path.resolve()
        if resolved.parent != parent_resolved or resolved.name != expected_name:
            return None
        with path.open("rb") as fh:
            body = fh.read(limit + 1)
    except (OSError, ValueError, RuntimeError):
        return None
    return body if len(body) <= limit else None


def _read_packed_tag_oids(git_dir: Path, git_dir_resolved: Path, wanted_tags: set[str]) -> dict[str, str]:
    """packed-refs 에서 원하는 refs/tags/<tag> 의 OID 만 한 번에 읽는다. 중복·오류는 제외한다."""
    if not wanted_tags:
        return {}
    body = _read_regular_file(git_dir / "packed-refs", git_dir_resolved, "packed-refs", _PACKED_REFS_LIMIT)
    if body is None:
        return {}
    try:
        text = body.decode("utf-8-sig")
    except ValueError:
        return {}
    wanted = {f"refs/tags/{tag}" for tag in wanted_tags}
    found: dict[str, str] = {}
    for line in text.splitlines():
        if not line or line.startswith(("#", "^")):
            continue
        parts = line.split(" ")
        if len(parts) != 2:
            continue
        ref_oid, ref_name = parts
        if ref_name not in wanted:
            continue
        if ref_name in found or not is_valid_oid(ref_oid):
            found[ref_name] = ""
        else:
            found[ref_name] = ref_oid
    return found


def verify_closed_tags(root: Path, specs: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """로컬 .git 의 loose ref(우선) 또는 packed-refs 에서 (태그명, OID)가 정확히 일치하는 항목만 돌려준다."""
    valid = {(tag, oid) for tag, oid in specs if is_valid_closed_tag(tag) and is_valid_oid(oid)}
    if not valid:
        return set()
    git_dir = root / ".git"
    if _dir_status(git_dir) != "dir":
        return set()
    try:
        git_dir_resolved = git_dir.resolve()
    except (OSError, ValueError, RuntimeError):
        return set()
    refs_dir = git_dir / "refs"
    refs_state = _dir_status(refs_dir)
    if refs_state == "bad":
        return set()
    tags_dir = refs_dir / "tags"
    tags_state = _dir_status(tags_dir) if refs_state == "dir" else "missing"
    if tags_state == "bad":
        return set()
    tags_dir_resolved: Path | None = None
    if refs_state == "dir":
        try:
            refs_dir_resolved = refs_dir.resolve()
        except (OSError, ValueError, RuntimeError):
            return set()
        if refs_dir_resolved.parent != git_dir_resolved or refs_dir_resolved.name != "refs":
            return set()
        if tags_state == "dir":
            try:
                tags_dir_resolved = tags_dir.resolve()
            except (OSError, ValueError, RuntimeError):
                return set()
            if tags_dir_resolved.parent != refs_dir_resolved or tags_dir_resolved.name != "tags":
                return set()

    matched: set[tuple[str, str]] = set()
    need_packed: list[tuple[str, str]] = []
    loose_state: dict[str, str | None] = {}
    for tag, oid in valid:
        if tag not in loose_state:
            if tags_dir_resolved is None:
                loose_state[tag] = None
            else:
                loose = tags_dir / tag
                try:
                    loose.lstat()
                except FileNotFoundError:
                    loose_state[tag] = None
                except OSError:
                    loose_state[tag] = ""
                else:
                    body = _read_regular_file(loose, tags_dir_resolved, tag, _LOOSE_REF_LIMIT)
                    if body is None:
                        loose_state[tag] = ""
                    else:
                        try:
                            raw = body.decode("utf-8")
                        except ValueError:
                            loose_state[tag] = ""
                        else:
                            if raw.endswith("\r\n"):
                                raw = raw[:-2]
                            elif raw.endswith("\n"):
                                raw = raw[:-1]
                            loose_state[tag] = raw if is_valid_oid(raw) else ""
        got = loose_state[tag]
        if got is None:
            need_packed.append((tag, oid))
        elif got == oid:
            matched.add((tag, oid))

    if need_packed:
        packed = _read_packed_tag_oids(git_dir, git_dir_resolved, {tag for tag, _ in need_packed})
        for tag, oid in need_packed:
            if packed.get(f"refs/tags/{tag}") == oid:
                matched.add((tag, oid))
    return matched


MAX_QUESTION = 160
_CHUNK = 4_000_000


class _Asks:
    """세션 기록 하나에서 물은 것과 답한 것. 늘어난 부분만 이어 읽는다."""

    def __init__(self) -> None:
        self.at = 0
        self.head = b""
        self.open: dict[str, tuple[str | None, list[str]]] = {}
        self.answers = 0
        self.decisions = 0
        self.known = False  # 우리가 아는 꼴의 대화 기록인가

    def take(self, line: bytes) -> None:
        if not self.known and b'"message"' in line:
            try:
                row = json.loads(line)
                self.known = row.get("type") in ("user", "assistant") and isinstance(row.get("message"), dict)
            except (ValueError, AttributeError):
                pass
        if b'"AskUserQuestion"' not in line and not (self.open and b'"tool_result"' in line):
            return
        try:
            row = json.loads(line)
        except ValueError:
            return
        body = row.get("message") if isinstance(row, dict) else None
        content = body.get("content") if isinstance(body, dict) else None
        if not isinstance(content, list) or row.get("isSidechain"):
            return
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_use" and part.get("name") == "AskUserQuestion" and isinstance(part.get("id"), str):
                given = part["input"].get("questions") if isinstance(part.get("input"), dict) else None
                asked = [q["question"] for q in given if isinstance(q, dict) and isinstance(q.get("question"), str)] if isinstance(given, list) else []
                self.open[part["id"]] = (row.get("timestamp") if isinstance(row.get("timestamp"), str) else None, asked)
            elif part.get("type") == "tool_result" and part.get("tool_use_id") in self.open:
                _, asked = self.open.pop(part["tool_use_id"])
                if not part.get("is_error"):
                    self.answers += 1
                    self.decisions += len(asked)

    def read(self, path: Path) -> None:
        size = path.stat().st_size
        with path.open("rb") as fh:
            head = fh.read(200)
            if size < self.at or not head.startswith(self.head[: len(head)]):
                self.__init__()  # type: ignore[misc]  # 다른 파일로 바뀌었으면 처음부터
            self.head = self.head or head
            fh.seek(self.at)
            rest = b""
            while chunk := fh.read(_CHUNK):
                lines = (rest + chunk).split(b"\n")
                rest = lines.pop()  # 아직 덜 쓰인 줄은 다음에
                for line in lines:
                    self.take(line)
                    self.at += len(line) + 1  # 한 줄마다 옮겨야 중간에 끊겨도 같은 줄을 두 번 세지 않는다


_SEEN: dict[Path, _Asks] = {}
_READING = threading.Lock()  # 화면 여러 개가 함께 물어도 같은 줄을 두 번 세지 않는다


def read_asks(sid: str) -> dict[str, Any] | None:
    """Claude 세션이 지금 묻는 것과 지금까지 답한 수. 기록이 없거나 못 읽으면 None. 질문 말고 다른 대화는 돌려주지 않는다."""
    try:
        path = next((Path.home() / ".claude" / "projects").glob(f"*/{sid}.jsonl"))
        with _READING:
            seen = _SEEN.setdefault(path, _Asks())
            seen.read(path)
            waiting = list(seen.open.values())
            answers, decisions = seen.answers, seen.decisions
            if not seen.known:
                return None
    except (OSError, StopIteration, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None
    first = next((q for _, asked in waiting for q in asked), None)
    text = re.sub(r"\s+", " ", first).strip() if first else None
    return {
        "open": sum(max(1, len(asked)) for _, asked in waiting),
        "first": (text if len(text) <= MAX_QUESTION else text[: MAX_QUESTION - 1] + "…") if text else None,
        "since": waiting[0][0] if waiting else None,
        "answers": answers,
        "decisions": decisions,
    }
