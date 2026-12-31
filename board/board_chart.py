"""별길의 접기와 별자리 지도의 구역 배치. 입력은 시간순 화면 기록이다."""
from __future__ import annotations

import math
import random
from collections import defaultdict
from functools import lru_cache
from typing import Any

from board_items import _is_build_first_wo, found_problem

Row = dict[str, Any]
_MAP_LIMIT = 12

_STAR_FIELDS = ("run", "wo", "role", "stage", "lap", "state", "started", "seconds",
                "model", "agent", "effort", "tokens", "note", "reason", "failed")
_GROUP_FIELDS = ("wo", "stage", "state", "active", "round", "returned", "unknown", "trouble", "next", "done_at")


def visible(run: Row) -> bool:
    return (run["role"] != "gate" or run["state"] != "ok"
            or run["note"] in ("SLICE PASS", "ALL PASS"))


def fold(runs: list[Row]) -> dict[str, Row]:
    stages: dict[str, list[Row]] = defaultdict(list)
    for run in runs:
        stages[run["stage"]].append(run)
    folded = {}
    for stage, stars in stages.items():
        if len(stars) < 7:
            continue
        latest = next((r for r in reversed(stars) if r["back"]), None)
        hidden = [r for r in stars[:-4] if r["state"] != "running" and r is not latest]
        if hidden:
            folded[stage] = {"ids": [r["run"] for r in hidden], "returns": sum(r["back"] for r in hidden)}
    return folded


@lru_cache(maxsize=4)
def _positions(shape: tuple[tuple[str, tuple[tuple[str, int], ...]], ...]) -> tuple[float, list[Row]]:
    """좌표에 영향을 주는 키만 캐시한다. 시계·판정·토큰 변경은 재배치하지 않는다."""
    groups: list[Row] = [{"wo": wo, "runs": [{"run": key, "lap": lap} for key, lap in runs]} for wo, runs in shape]
    radius = layout(groups)
    # 화면의 안쪽 띠를 조금 넓힌 뒤, 가까운 별끼리만 크기 상한을 맞춘다.
    cells: dict[tuple[int, int], list[tuple[float, float, Row]]] = defaultdict(list)
    for group in groups:
        for point in group["runs"]:
            d = math.hypot(point["x"], point["y"])
            scale = 485 * (d / radius) ** .79 / d
            point["scale"] = scale
            x, y = point["x"] * scale, point["y"] * scale
            point["space"] = 32
            a, b = math.floor(x / 32), math.floor(y / 32)
            for i in range(a-1, a+2):
                for j in range(b-1, b+2):
                    for u, v, other in cells.get((i, j), ()):
                        distance = math.hypot(u-x, v-y)
                        point["space"] = min(point["space"], distance)
                        other["space"] = min(other["space"], distance)
            cells[a, b].append((x, y, point))
    return radius, groups


def _clear(
    x: float,
    y: float,
    r: float,
    theta: float,
    points: list[tuple[float, float]],
    angle: float | None = None,
    width: float = math.tau,
) -> tuple[float, float, float]:
    """이미 놓인 별과 겹치면 같은 방향에서 바깥으로 조금만 밀어 최소 간격을 지킨다."""
    while any((x - u) ** 2 + (y - v) ** 2 < 17.5 ** 2 for u, v in points):
        r += 2.0
        if angle is not None:
            margin = 10.0 / r
            lo, hi = angle + margin, angle + width - margin
            theta = angle + width * 0.5 if lo >= hi else max(lo, min(hi, theta))
        x, y = r * math.cos(theta), r * math.sin(theta)
    return x, y, r


def _place_spiral(
    runs: list[Row],
    lap: int,
    inner: float,
    prev_theta: float | None,
) -> tuple[float, float | None]:
    """한 일감: 중심 여백 바깥에서 시계 방향으로 부드럽게 돌아 나가는 나선."""
    pitch = 28.0
    r_start = inner + 14.5
    turn = 0.0
    outer = inner + (60.0 if lap == 0 else 33.0)
    points: list[tuple[float, float]] = []
    for k, run in enumerate(runs):
        rng = random.Random(run["run"])
        if prev_theta is None:
            base_theta = -math.pi / 2
        else:
            r_ref = r_start if k == 0 else r_start + pitch * (turn / math.tau)
            step = 0.465 * (95.0 / r_ref) ** 0.10
            base_theta = prev_theta + step
            if k > 0:
                turn += step
        r_nom = r_start + pitch * (turn / math.tau)
        wave = 2.4 * math.sin(1.65 * base_theta + 0.7)
        r = max(inner + 10.0, r_nom + wave + rng.uniform(-1.8, 1.8))
        theta = base_theta + rng.uniform(-0.045, 0.045)
        x, y, r = _clear(r * math.cos(theta), r * math.sin(theta), r, theta, points)
        points.append((x, y))
        prev_theta = base_theta
        outer = max(outer, r + 10.0)
        run.update(x=round(x, 3), y=round(y, 3))
    return outer, prev_theta


def _place_sector(
    group: Row,
    runs: list[Row],
    lap: int,
    inner: float,
    start_u: float | None,
) -> tuple[float, float]:
    """여러 일감: 부채꼴 안에서 얕은 지그재그 호로 흐르고 밀집하면 바깥 띠로 접는다."""
    angle, width = group["angle"], group["width"]
    wo_rng = random.Random(group["wo"])
    u0 = wo_rng.uniform(0.30, 0.46)
    phase = wo_rng.uniform(0.0, math.tau) + lap * 1.1
    u = u0 if start_u is None else start_u
    direction = 1 if lap % 2 == 0 else -1
    row_step = 28.0
    step = min(46.0, 29.0 + 6.5 * width)
    r_row = r_cur = inner + 14.8
    turning = False
    outer = inner + (60.0 if lap == 0 else 33.0)
    points: list[tuple[float, float]] = []
    for k, run in enumerate(runs):
        if k > 0:
            rem = step
            while rem > 1e-9:
                if turning:
                    need = (r_row + row_step) - r_cur
                    if rem < need:
                        r_cur += rem
                        rem = 0.0
                    else:
                        rem -= need
                        r_row += row_step
                        r_cur = r_row
                        direction = -direction
                        turning = False
                else:
                    arc = max(0.0, r_row * width - 20.0)
                    dist_to_edge = ((1.0 - u) if direction > 0 else u) * arc
                    if arc > 1e-9 and rem < dist_to_edge:
                        u += direction * (rem / arc)
                        rem = 0.0
                    else:
                        rem -= dist_to_edge
                        u = 1.0 if direction > 0 else 0.0
                        turning = True
        rng = random.Random(run["run"])
        belly = 4.0 * u * (1.0 - u)
        wave = 2.6 * belly * math.sin(2.55 * k + phase)
        r = max(inner + 10.0, r_cur + wave + rng.uniform(-1.2, 1.2))
        margin = 10.0 / r
        lo, hi = angle + margin, angle + width - margin
        if lo >= hi:
            theta = angle + width * 0.5
        else:
            theta = max(lo, min(hi, lo + u * (hi - lo) + rng.uniform(-1.6, 1.6) / r))
        x, y, r = _clear(r * math.cos(theta), r * math.sin(theta), r, theta, points, angle, width)
        points.append((x, y))
        outer = max(outer, r + 10.0)
        run.update(x=round(x, 3), y=round(y, 3))
    return outer, u


def layout(groups: list[Row]) -> float:
    """구역에 최소 폭을 주고 나머지를 별 수의 제곱근에 비례해 나눈다.

    안쪽부터 한 띠씩 채운다. 한 일감은 중심 여백 바깥에서 시계 방향으로 돌아 나가고,
    여러 일감은 부채꼴 안에서 순서 있는 호로 흐르며 밀집하면 바깥 띠로 접는다.
    양쪽 경계에는 별 반 지름 이상의 여백을 둔다.
    """
    weights = [math.sqrt(len(g["runs"]) + 4) for g in groups]
    total_weight = sum(weights)
    spare = math.tau - 0.32 * len(groups)
    angle = -math.pi / 2
    bands: dict[int, dict[int, list[Row]]] = defaultdict(lambda: defaultdict(list))
    for gi, (group, weight) in enumerate(zip(groups, weights)):
        width = 0.32 + spare * weight / total_weight
        group.update(angle=angle, width=width)
        angle += width
        for run in group["runs"]:
            bands[run["lap"]][gi].append(run)
    inner = 74.0
    prev_theta: float | None = None
    last_u: dict[int, float] = {}
    for lap in sorted(bands):
        outer = inner + (60.0 if lap == 0 else 33.0)
        if len(groups) == 1:
            end_r, prev_theta = _place_spiral(bands[lap][0], lap, inner, prev_theta)
            outer = max(outer, end_r)
        else:
            for gi, runs in bands[lap].items():
                end_r, last_u[gi] = _place_sector(groups[gi], runs, lap, inner, last_u.get(gi))
                outer = max(outer, end_r)
        inner = outer
    # 네 바퀴까지는 같은 축척. 이후 두 띠 단위로 늘리고 밀집된 띠도 수용한다.
    return 280 + 60 * max(0, math.ceil((inner + 10 - 280) / 60))


def _sectors(groups: list[Row]) -> list[Row]:
    """전체 기록에서 처음 등장한 순서로 자리를 잡는다. 같은 자리는 최근 일감 우선, 나머지는 빈 곳에."""
    slots: dict[int, Row] = {}
    overflow = []
    for group in sorted(groups, key=lambda g: g["ordinal"], reverse=True):
        slot = group["ordinal"] % _MAP_LIMIT
        if slot in slots:
            overflow.append(group)
        else:
            slots[slot] = group
    free = [k for k in range(_MAP_LIMIT) if k not in slots]
    slots.update(zip(free, overflow))
    return [slots[k] for k in sorted(slots)]


def chart(
    items: list[Row],
    runs: list[Row],
    mode: str,
    sources: dict[str, str],
    page: int = 0,
    all_items: list[Row] | None = None,
    *,
    flow_wos: set[str] | frozenset[str] = frozenset(),
) -> Row:
    if mode == "map":
        last_page = (len(items) - 1) // _MAP_LIMIT if items else 0
        current = max(0, min(page if isinstance(page, int) and not isinstance(page, bool) else 0, last_page))
        start = current * _MAP_LIMIT
        chosen = items[start : start + _MAP_LIMIT]
    else:
        current = 0
        chosen = items
    wanted = {i["wo"] for i in chosen}
    by_wo: dict[str, list[Row]] = defaultdict(list)
    laps: dict[str, int] = defaultdict(int)
    origins: dict[str, list[str]] = defaultdict(list)
    first: dict[str, int] = {}
    for run in runs:
        wo = run["wo"]
        if wo:
            first.setdefault(wo, len(first))
        if wo not in wanted:
            continue
        laps[wo] = run["lap"] + 1
        if run["run"] in sources:
            src = sources[run["run"]]
            if src in origins[wo]:
                origins[wo].remove(src)
            origins[wo].append(src)
        if mode == "flow" and not visible(run):
            continue
        stars = by_wo[wo]
        star = {k: run[k] for k in _STAR_FIELDS if run[k] is not None or k in ("seconds", "reason", "tokens")}
        star["back"] = found_problem(run, build_first=_is_build_first_wo(str(wo or ""), flow_wos))
        # 새 바퀴가 숨기는 검사로 시작하면 다음에 보이는 별까지 이어 준다.
        pending = origins.pop(wo, None)
        star["new_lap"] = bool(pending)
        if pending:
            star["return_from"] = pending[-1]
            if len(pending) > 1:
                star["also_from"] = pending[:-1]
        stars.append(star)
    # 실행 없이 사람을 기다리기만 하는 일감도 서로 다른 순서를 준다.
    known = {i["wo"] for i in items}
    if all_items is not None:
        known.update(i["wo"] for i in all_items)
    for wo in sorted(known - first.keys()):
        first[wo] = len(first)
    groups = []
    for item in chosen:
        stars = by_wo[item["wo"]]
        group = {k: item[k] for k in _GROUP_FIELDS if item[k] is not None or k == "done_at"}
        group.update(runs=stars, laps=laps[item["wo"]], ordinal=first[item["wo"]])
        if mode == "flow":
            group["folded"] = fold(stars)
        groups.append(group)
    result = {"mode": mode, "groups": groups, "more": len(items) - len(groups)}
    if mode == "map":
        result["page"] = current
        result["total"] = len(items)
        sectors = _sectors(groups)
        shape = tuple((g["wo"], tuple((r["run"], r["lap"]) for r in g["runs"])) for g in sectors)
        result["radius"], positions = _positions(shape)
        for group, sector in zip(sectors, positions):
            group.update(angle=sector["angle"], width=sector["width"])
            for star, point in zip(group["runs"], sector["runs"]):
                star.update(x=point["x"], y=point["y"], scale=point["scale"], space=round(point["space"], 3))
    return result
