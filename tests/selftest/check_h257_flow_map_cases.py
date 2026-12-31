"""별길과 구역 지도. 같은 시각에는 해당 시각의 종료까지 포함한다."""
import math
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "harness"))
sys.path.insert(0, str(ROOT / "board"))
import board
import board_chart
from check_h251_live_board_cases import NOW, end, start, ts


def state(rows, **options):
    return board.build_state(rows, options.pop("events", []), NOW, alive=lambda *_: True, **options)


def return_edges(rows, stages):
    """한 일감의 대조용. 각 거부 뒤의 원본 기록을 따로 열어, 다시 통과하기 전의 첫 복귀를 찾는다."""
    tests = {"gate", "reviewer", "review", "adversary"}
    negative = {"FAIL", "REVISE", "BLOCK", "FEEDBACK FAIL", "PARTIAL FAIL", "SLICE FAIL", "ALL FAIL"}
    positive = {"PASS", "FEEDBACK PASS", "SLICE PASS", "ALL PASS"}
    starts = {r["run"]: i for i, r in enumerate(rows) if r["ev"] == "start"}
    sources = {}
    for i, failure in enumerate(rows):
        key = failure["run"]
        if (failure["ev"] != "end" or failure["status"] != "fail" or failure.get("prelim")
                or failure.get("note") not in negative or rows[starts[key]]["role"] not in tests):
            continue
        for later in rows[i+1:]:
            other = later["run"]
            if later["ev"] == "start":
                if stages[other] < stages[key]:
                    sources[other] = key
                    break
            elif (starts[other] > i and stages[other] == stages[key] and rows[starts[other]]["role"] in tests
                  and later["status"] == "ok" and later.get("note") in positive and not later.get("prelim")):
                break
    return sources


def _map_edges(group):
    """지도에서 실제로 그리는 선(연속 실행 또는 되돌아온 실행)의 양 끝 좌표 목록."""
    by_run = {}
    prev = None
    edges = []
    for r in group["runs"]:
        pt = (r["x"], r["y"])
        src = by_run.get(r.get("return_from")) if r.get("new_lap") else prev
        if src is not None:
            edges.append((src, pt))
        by_run[r["run"]] = pt
        prev = pt
    return edges


def _seg_origin_dist(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    denom = dx * dx + dy * dy
    t = 0.0 if denom == 0 else max(0.0, min(1.0, -(a[0] * dx + a[1] * dy) / denom))
    return math.hypot(a[0] + t * dx, a[1] + t * dy)


def _segments_cross(a, b, c, d):
    def ccw(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return ccw(a, b, c) * ccw(a, b, d) < 0 and ccw(c, d, a) * ccw(c, d, b) < 0


def _edge_crossings(edges):
    count = 0
    for i, (a, b) in enumerate(edges):
        for c, d in edges[i + 1 :]:
            if a in (c, d) or b in (c, d):
                continue
            if _segments_cross(a, b, c, d):
                count += 1
    return count


def _quadrant(pt):
    return (pt[0] < 0, pt[1] < 0)


def _lap_history(wo, lap_counts, start_ago=2000):
    """한 일감에 대해 지정한 바퀴별 실행 수를 갖는 실제 기록을 만든다."""
    rows = []
    ago = start_ago
    seq = 0
    for lap_idx, count in enumerate(lap_counts):
        for j in range(count):
            key = f"{wo}-r{seq}"
            seq += 1
            is_return = j == count - 1 and lap_idx < len(lap_counts) - 1
            role = "reviewer" if is_return else "implementer"
            rows.append(start(key, ago, role=role, wo=wo))
            ago -= 2
            if is_return:
                rows.append(end(key, ago, "fail", note="REVISE"))
            else:
                rows.append(end(key, ago, "ok"))
            ago -= 2
    return rows


class Charts(unittest.TestCase):
    def test_stages_before_filtering_and_per_item(self):
        rows = [start("a", 60, role="gate"), end("a", 59, note="PARTIAL PASS"),
                start("b", 50), start("c", 40, role="gate"), end("c", 39, note="ALL PASS"),
                start("d", 30, role="reviewer", scope="tests"),
                start("e", 20, role="gate", wo="B"), start("f", 10, role="reviewer")]
        base = state(rows)
        self.assertNotIn("chart", base)
        self.assertEqual([(r["stage"], r["lap"]) for r in base["runs"]],
                         [("test", 0), ("build", 0), ("check", 0), ("test", 0), ("test", 0), ("review", 0)])
        groups = state(rows, chart="flow")["chart"]["groups"]
        self.assertEqual({r["run"] for g in groups for r in g["runs"]}, set("bcdef"))

    def test_only_a_return_followed_by_an_earlier_stage_starts_a_lap(self):
        for status, note, prelim, laps in [
            ("ok", "FEEDBACK PASS", False, 1), ("ok", "PARTIAL PASS", False, 1),
            ("fail", "도구 고장", False, 1), ("timeout", "FAIL", False, 1),
            ("fail", "FAIL", True, 1), ("fail", "FEEDBACK FAIL", False, 2),
        ]:
            with self.subTest(note=note, status=status):
                rows = [start("a", 80), end("a", 75), start("g", 70, role="gate"),
                        end("g", 65, status, note=note, prelim=prelim), start("b", 60), end("b", 55),
                        start("h", 50, role="gate"), end("h", 45, note="SLICE PASS")]
                self.assertEqual([r["lap"] for r in state(rows)["runs"]], [0, 0, laps-1, laps-1])
                for mode in ("flow", "map"):
                    g = state(rows, chart=mode)["chart"]["groups"][0]
                    self.assertEqual(g["laps"], laps)
                    self.assertEqual([r["run"] for r in g["runs"] if r.get("new_lap")], ["b"] if laps == 2 else [])

    def test_a_return_waits_through_what_happens_in_between(self):
        for role, status, note, laps in [
            ("gate", "ok", "PARTIAL PASS", 2), ("reviewer", "fail", "검토 도구 실패 (종료 1)", 2), ("gate", "ok", "FEEDBACK PASS", 1),
        ]:
            with self.subTest(note=note):
                rows = [start("a", 90), end("a", 85), start("g", 80, role="gate"), end("g", 75, "fail", note="FEEDBACK FAIL"),
                        start("m", 70, role=role, scope="impl"), end("m", 65, status, note=note), start("b", 60), end("b", 55)]
                for mode in ("flow", "map"):
                    group = state(rows, chart=mode)["chart"]["groups"][0]
                    self.assertEqual(group["laps"], laps)
                    self.assertEqual([r["run"] for r in group["runs"] if r.get("new_lap")], ["b"] if laps == 2 else [])

    def test_only_later_starts_can_act_on_a_verdict(self):
        gate = start("g", 80, role="gate")
        review = start("r", 70, role="reviewer")
        for title, middle, source in [
            ("gate ends last", [gate, review, end("r", 60, note="PASS"), end("g", 50, "fail", note="FAIL")], "g"),
            ("review ends last", [start("r", 90, role="reviewer"), gate, end("g", 60, note="SLICE PASS"),
                                  end("r", 50, "fail", note="REVISE")], "r"),
            ("parallel pass", [start("r1", 85, role="reviewer"), review, end("r1", 60, "fail", note="BLOCK"),
                               end("r", 50, note="PASS")], "r1"),
            ("later stage", [gate, end("g", 75, "fail", note="FAIL"), review, end("r", 50, note="PASS")], "g"),
            ("preliminary", [gate, end("g", 75, "fail", note="FAIL"), start("p", 70, role="gate"),
                             end("p", 60, note="SLICE PASS", prelim=True)], "g"),
            ("partial", [gate, end("g", 75, "fail", note="FAIL"), start("p", 70, role="gate"),
                         end("p", 60, note="PARTIAL PASS")], "g"),
            ("two failures", [gate, review, end("r", 60, "fail", note="REVISE"), end("g", 50, "fail", note="FAIL")], "g"),
        ]:
            with self.subTest(title=title):
                rows = [start("a", 100), end("a", 95), *middle, start("b", 40), start("c", 30)]
                stages = {"a": 1, "g": 2, "r": 3, "r1": 3, "p": 2, "b": 1, "c": 1}
                self.assertEqual(return_edges(rows, stages), {"b": source})
                self.assertNotIn("to", state(rows[:-2])["stage"]["last_return"])
                for mode in ("flow", "map"):
                    result = state(rows, chart=mode)
                    group = result["chart"]["groups"][0]
                    self.assertEqual(group["laps"], 2)
                    self.assertEqual([(s["run"], s.get("return_from")) for s in group["runs"] if s["new_lap"]],
                                     [("b", source)])
                    self.assertEqual(result["stage"]["last_return"].get("to"), "build")

    def test_one_second_ties_use_record_order_and_replay_cannot_rewrite_a_start(self):
        before = [start("a", 90), end("a", 80), start("r", 70, role="reviewer")]
        verdict = end("r", 50, "fail", note="REVISE")
        for middle, target in [([start("b", 50), verdict], "c"), ([verdict, start("b", 50)], "b")]:
            rows = [*before, *middle, start("c", 40)]
            for t in (50, 40):
                g = state(rows, chart="flow", at=ts(t))["chart"]["groups"][0]
                self.assertEqual([r["run"] for r in g["runs"] if r["new_lap"]],
                                 [] if t == 50 and target == "c" else [target])

    def test_pass_must_finish_before_the_return_and_clear_only_its_stage(self):
        rows = [start("a", 90), end("a", 85), start("g", 80, role="gate"), end("g", 75, "fail", note="FAIL"),
                start("r", 70, role="reviewer"), end("r", 65, "fail", note="REVISE"),
                start("again", 60, role="reviewer"), end("again", 55, note="PASS"),
                start("p", 50, role="gate")]
        for middle, targets in [
            ([end("p", 45, note="SLICE PASS"), start("b", 40)], []),
            ([start("b", 45), end("p", 40, note="SLICE PASS")], [("b", "g")]),
        ]:
            result = state([*rows, *middle, start("c", 30)], chart="flow")
            self.assertEqual([(s["run"], s.get("return_from")) for s in result["chart"]["groups"][0]["runs"]
                              if s["new_lap"]], targets)
            self.assertNotIn("to", result["stage"]["last_return"])

    def test_a_new_lap_that_starts_with_a_hidden_check_is_still_drawn(self):
        rows = [start("a", 90), end("a", 85), start("r", 80, role="reviewer"), end("r", 75, "fail", note="REVISE"),
                start("g", 70, role="gate"), end("g", 65, note="PARTIAL PASS"), start("b", 60), end("b", 55)]
        for mode in ("flow", "map"):
            group = state(rows, chart=mode)["chart"]["groups"][0]
            self.assertEqual((group["laps"], sum(bool(r.get("new_lap")) for r in group["runs"])), (2, 1))
            self.assertEqual([r.get("return_from") for r in group["runs"] if r["new_lap"]], ["r"])

    def test_two_returns_remain_when_a_whole_lap_is_an_intermediate_check(self):
        rows = [start("a", 100), end("a", 96), start("r1", 90, role="reviewer"),
                start("r2", 85, role="reviewer"), end("r1", 80, "fail", note="REVISE"),
                start("g", 75, role="gate"), end("g", 70, note="PARTIAL PASS"),
                end("r2", 65, "fail", note="BLOCK"), start("b", 60), end("b", 55)]
        flow = state(rows, chart="flow")["chart"]["groups"][0]
        full = state(rows, chart="map")["chart"]["groups"][0]
        self.assertEqual((flow["laps"], full["laps"]), (3, 3))
        self.assertEqual([r["run"] for r in flow["runs"]], ["a", "r1", "r2", "b"])
        self.assertEqual([r["return_from"] for r in full["runs"] if r["new_lap"]], ["r1", "r2"])
        self.assertEqual(flow["runs"][-1]["return_from"], "r2")
        self.assertEqual(flow["runs"][-1].get("also_from"), ["r1"])
        for r in full["runs"] + flow["runs"][:-1]:
            self.assertNotIn("also_from", r)
        before = state(rows, chart="flow", at=ts(66))["chart"]["groups"][0]
        self.assertFalse(any("also_from" in r for r in before["runs"]))

    def test_repeated_review_does_not_carry_a_return_past_a_pass(self):
        rows = [start("a", 90), end("a", 89)]
        for k, note in enumerate(("REVISE", "REVISE", "PASS")):
            rows.extend([start(str(k), 80-10*k, role="reviewer"),
                         end(str(k), 79-10*k, "ok" if note == "PASS" else "fail", note=note)])
        rows.extend([start("b", 50), end("b", 45), start("r", 40, role="reviewer"),
                     end("r", 39, "fail", note="BLOCK"), start("c", 30), start("d", 20)])
        self.assertEqual(return_edges(rows, {"a": 1, "0": 3, "1": 3, "2": 3, "b": 1, "r": 3, "c": 1, "d": 1}),
                         {"c": "r"})
        for mode in ("flow", "map"):
            g = state(rows, chart=mode)["chart"]["groups"][0]
            self.assertEqual([r["lap"] for r in g["runs"]], [0, 0, 0, 0, 0, 0, 1, 1])
            self.assertEqual(g["laps"], 2)

    def test_finished_item_is_present_in_its_own_past(self):
        rows = [start("a", 90), end("a", 80)]
        kw = dict(chart="flow", closed={"WO-1": NOW-timedelta(seconds=60)})
        self.assertIn(ts(90), state(rows, **kw)["chart"]["times"])
        self.assertEqual(state(rows, at=ts(85), **kw)["chart"]["groups"][0]["state"], "running")
        self.assertFalse(state(rows, at=ts(55), **kw)["chart"]["groups"])

    def test_return_label_and_path_are_different_facts(self):
        rows = [start("a", 90), end("a", 85), start("r", 80, role="reviewer"),
                end("r", 75, "fail", note="REVISE")]
        self.assertIsNone(state(rows)["stage"]["last_return"].get("to"))
        same = rows + [start("next", 70, role="reviewer")]
        self.assertIsNone(state(same)["stage"]["last_return"].get("to"))
        earlier = rows + [start("next", 70, role="reviewer", scope="tests")]
        self.assertEqual(state(earlier)["stage"]["last_return"]["to"], "test")

    def test_unchanged_geometry_reuses_positions_even_after_verdict(self):
        rows = [start("a", 90), end("a", 85), start("r", 80, role="reviewer")]
        board_chart._positions.cache_clear()
        before = state(rows, chart="map")["chart"]["groups"][0]
        after = state(rows+[end("r", 75, "fail", note="REVISE")], chart="map")["chart"]["groups"][0]
        self.assertEqual(board_chart._positions.cache_info().hits, 1)
        self.assertFalse(before["runs"][-1]["back"])
        self.assertTrue(after["runs"][-1]["back"])

    def test_no_fake_return_for_failure_without_negative_verdict(self):
        rows = [start("a", 90, role="reviewer"), end("a", 85, "fail", note="PASS", streak=3)]
        got = state(rows)
        self.assertIsNone(got["items"][0]["returned"])
        self.assertIsNone(got["streak"])
        self.assertEqual(got["stage"]["returns"], 0)

    def test_closing_an_item_does_not_rotate_the_map(self):
        rows = []
        for k, wo in enumerate(("Z", "A", "B")):
            rows.extend([start(wo, 90-k*10, wo=wo), end(wo, 89-k*10)])
        def layout_of(records, **kw):
            data = state(records, chart="map", **kw)["chart"]
            return data["radius"], {r["run"]: (r["x"], r["y"]) for g in data["groups"] for r in g["runs"]}
        before = layout_of(rows)
        self.assertEqual(before, layout_of(rows, closed={"A": NOW}))
        self.assertLess(max(math.hypot(*p) for p in before[1].values()), .6*before[0])
        rows.extend([start("r", 60, role="reviewer", wo="Z"), end("r", 55, "fail", note="REVISE")])
        radius, old = layout_of(rows)
        new_radius, new = layout_of(rows+[start("again", 50, wo="Z")])
        self.assertEqual(radius, new_radius)
        self.assertLess(max(math.dist(old[k], new[k]) for k in old), 15)

    def test_flow_omits_unused_metadata(self):
        g = state([start("a", 90, task="x"*10000)], chart="flow")["chart"]["groups"][0]
        self.assertTrue({"task", "parent", "parent_missing", "scope", "round", "streak", "advice"}.isdisjoint(g["runs"][0]))

    def test_fold_boundary_and_exceptions(self):
        rows = []
        for k in range(9):
            rows.append(start(str(k), 60-k*2, role="reviewer"))
            if k:
                rows.append(end(str(k), 59-k*2, "fail" if k in (1, 3) else "ok",
                                note="REVISE" if k in (1, 3) else "PASS"))
        def folded(n):
            return state(rows[:2*n-1], chart="flow")["chart"]["groups"][0]["folded"]
        self.assertEqual(folded(6), {})
        self.assertEqual(folded(7)["test"], {"ids": ["1", "2"], "returns": 1})
        self.assertEqual(folded(9)["test"], {"ids": ["1", "2", "4"], "returns": 1})

    def test_end_time_and_reopen(self):
        rows = [start("a", 50), end("a", 45)]
        merge = dict(kind="human_wait_end", delegated=True, wo="WO-1", stage="MERGE", ts=ts(30))
        self.assertEqual(state(rows, events=[merge])["items"][0]["done_at"], ts(30))
        for seconds in (20, None):
            closed = {"WO-1": NOW-timedelta(seconds=seconds) if seconds else None}
            self.assertEqual(state(rows, closed=closed)["items"][0]["done_at"], ts(seconds) if seconds else None)
        self.assertIsNone(state(rows+[start("b", 10)], events=[merge])["items"][0]["done_at"])

    def test_concurrent_replay(self):
        rows = [start("a", 60), start("b", 55, role="gate"), end("b", 52, note="SLICE PASS"),
                end("a", 20, "fail", reason="later", tokens={"total": 42}), start("c", 5)]
        def at(n):
            return state(rows, chart="flow", at=ts(n))["chart"]["groups"][0]["runs"]
        a, b = at(40)
        self.assertEqual((a["state"], a["seconds"], a["reason"], a["tokens"], b["state"]),
                         ("running", 20, None, None, "ok"))
        self.assertEqual(at(20)[0]["state"], "fail")

    def test_done_marker_only_after_merge_and_when_requested(self):
        rows = [start("a", 60), end("a", 50)]
        events = [dict(kind="human_wait_end", delegated=True, wo="WO-1", stage="MERGE", ts=ts(30))]
        def flow(**options):
            return state(rows, events=events, chart="flow", **options)["chart"]
        self.assertFalse(flow()["groups"])
        self.assertEqual(flow(show_done=True)["times"], [ts(60), ts(50), ts(30)])
        self.assertIsNone(flow(show_done=True, at=ts(40))["groups"][0]["done_at"])
        self.assertEqual(flow(show_done=True, at=ts(30))["groups"][0]["state"], "done")

    def test_gate_disappears_only_after_intermediate_pass(self):
        rows = [start("a", 60, role="gate"), end("a", 50, note="FEEDBACK PASS"),
                start("b", 40, role="gate"), end("b", 30, "fail", note="FAIL", prelim=True),
                start("c", 20, role="gate"), end("c", 10, note="SLICE PASS")]
        def stars(at):
            return state(rows, chart="flow", at=at)["chart"]["groups"][0]["runs"]
        self.assertEqual(stars(ts(55))[0]["state"], "running")
        self.assertEqual([(r["run"], r["back"]) for r in stars(ts(5))], [("b", False), ("c", False)])

    def test_chart_uses_full_history_without_enlarging_default_view(self):
        rows = []
        for k in range(320):
            rows.extend([start(str(k), 900-2*k), end(str(k), 899-2*k)])
        got = state(rows, chart="flow")
        self.assertEqual(len(got["runs"]), board.MAX_VIEW)
        self.assertEqual(len(got["chart"]["groups"][0]["runs"]), 320)
        self.assertNotIn("log", got)

    def test_multiple_sectors_stay_in_order_and_apart(self):
        rows = [start(str(k), 500-k, wo=str(k%4)) for k in range(32)]
        def coords(records):
            groups = state(records, chart="map")["chart"]["groups"]
            return {r["run"]: (r["x"], r["y"]) for g in groups for r in g["runs"]}
        before = coords(rows)
        after = coords(rows+[start("later", 2, wo="0")])
        for key, p in before.items():
            self.assertLess(math.dist(p, after[key]), 12)
            for other, q in after.items():
                if key != other:
                    self.assertGreaterEqual(math.dist(after[key], q), 16)

    def test_map_stable_and_separated(self):
        rows = [start(str(k), 500-k) for k in range(100)]
        def points(records):
            group = state(records, chart="map")["chart"]["groups"][0]
            return [(r["x"], r["y"]) for r in group["runs"]]
        self.assertEqual(points(rows[:40]), points(rows)[:40])
        points_now = points(rows)
        for i, p in enumerate(points_now):
            for q in points_now[:i]:
                self.assertGreaterEqual(math.dist(p, q), 16)

    def test_map_limit(self):
        chart = state([start(str(k), 100-k, wo=str(k)) for k in range(15)], chart="map")["chart"]
        self.assertEqual((len(chart["groups"]), chart["more"]), (12, 3))

    def test_map_pages_fold_inactive_and_keep_every_sector_reachable(self):
        rows = [r for k in range(27) for r in (start(str(k), 100-k, wo=str(k)), end(str(k), 80-k))]
        closed = {str(k): NOW for k in range(10)}
        def draw(page, active=False):
            return state(rows, chart="map", closed=closed, map_page=page, map_active=active)["chart"]
        for active, count in ((False, 27), (True, 17)):
            displayed = []
            for page in range((count+11)//12):
                data = draw(page, active)
                self.assertEqual((data["page"], data["total"]), (page, count))
                self.assertEqual(len(data["groups"]), min(12, count-12*page))
                for g in data["groups"]:
                    self.assertEqual(g["ordinal"], int(g["wo"]))
                    self.assertEqual([r["run"] for r in g["runs"]], [g["wo"]])
                    displayed.append(g["wo"])
            expected = [i["wo"] for i in state(rows, closed=closed)["items"] if not active or i["active"]]
            self.assertEqual(displayed, expected)
        self.assertEqual(draw(-1), draw(0))
        self.assertEqual(draw(999), draw(2))
        self.assertEqual(draw(2, True), draw(1, True))
        self.assertEqual(draw(0), state(rows, chart="map", closed=closed)["chart"])
        blank = state([], chart="map", map_page=100, map_active=True)["chart"]
        self.assertEqual((blank["page"], blank["total"], blank["groups"]), (0, 0, []))

    def test_map_options_leave_other_tabs_alone(self):
        rows = [start("s", 30, wo="A"), end("s", 25)]
        for mode in ("", "flow"):
            self.assertEqual(state(rows, chart=mode), state(rows, chart=mode, map_page=4, map_active=True))

    def test_a_replacement_uses_the_vacated_sector_in_a_full_map(self):
        rows = [r for k in range(16) for r in (start(str(k), 100-k, wo=str(k)), end(str(k), 80-k))]

        def positions(closed):
            chart = state(rows, chart="map", closed=closed)["chart"]
            self.assertEqual(chart["more"], 4)
            return {g["wo"]: (g["angle"], g["width"]) for g in chart["groups"]}

        before = positions({})
        for wo in before:
            after = positions({wo: NOW})
            self.assertNotIn(wo, after)
            self.assertEqual(after["3"], before[wo])
            for key in before.keys() & after.keys():
                self.assertEqual(before[key], after[key])

    def test_color_order_includes_items_hidden_in_either_tab(self):
        rows = [r for k in range(16) for r in (start(str(k), 100-k, wo=str(k)), end(str(k), 80-k))]
        for mode in ("map", "flow"):
            for closed in ({}, {"7": NOW, "13": NOW}):
                chart = state(rows, chart=mode, closed=closed)["chart"]
                for group in chart["groups"]:
                    self.assertEqual(group["ordinal"], int(group["wo"]))

    def test_wait_only_items_keep_same_color_order_across_views_and_past(self):
        events = [
            dict(kind="human_wait_start", wo="A", stage="H3", ts=ts(86400 * 8)),
            dict(kind="human_wait_start", wo="B", stage="H3", ts=ts(25)),
        ]
        all_map = {g["wo"]: g["ordinal"] for g in state([], events=events, chart="map")["chart"]["groups"]}
        active_map = {g["wo"]: g["ordinal"] for g in state([], events=events, chart="map", map_active=True)["chart"]["groups"]}
        flow = {g["wo"]: g["ordinal"] for g in state([], events=events, chart="flow")["chart"]["groups"]}
        self.assertEqual(all_map, {"A": 0, "B": 1})
        self.assertEqual(active_map, {"B": 1})
        self.assertEqual(flow, {"B": 1})

        mixed_runs = [start("r0", 100, wo="Z"), end("r0", 90)]
        for closed in ({}, {"Z": NOW}):
            for kw in (dict(chart="map"), dict(chart="map", map_active=True), dict(chart="flow")):
                got = {g["wo"]: g["ordinal"] for g in state(mixed_runs, events=events, closed=closed, **kw)["chart"]["groups"]}
                self.assertEqual(got["B"], 2)
                if "Z" in got:
                    self.assertEqual(got["Z"], 0)

        past_events = [
            dict(kind="human_wait_start", wo="B", stage="H3", ts=ts(86400 * 8 + 60)),
            dict(kind="human_wait_start", wo="C", stage="H3", ts=ts(60)),
            dict(kind="human_wait_start", wo="A", stage="H3", ts=ts(20)),
        ]
        past_flow = {g["wo"]: g["ordinal"] for g in state([], events=past_events, chart="flow", at=ts(40))["chart"]["groups"]}
        now_flow = {g["wo"]: g["ordinal"] for g in state([], events=past_events, chart="flow")["chart"]["groups"]}
        self.assertEqual(past_flow, {"C": 1})
        self.assertEqual(now_flow, {"A": 0, "C": 2})

    def test_single_item_five_laps_spirals_evenly_without_center_or_self_crossings(self):
        counts = (14, 3, 2, 4, 4)
        rows = _lap_history("WO-1", counts)
        board_chart._positions.cache_clear()
        data = state(rows, chart="map")["chart"]
        group = data["groups"][0]
        runs = group["runs"]
        self.assertEqual([sum(1 for r in runs if r["lap"] == lap) for lap in range(5)], list(counts))
        self.assertEqual(data["radius"], 280)

        pts = [(r["x"], r["y"]) for r in runs]
        edges = _map_edges(group)
        self.assertEqual(len(edges), len(runs) - 1)
        self.assertEqual(_edge_crossings(edges), 0)
        for a, b in edges:
            self.assertGreaterEqual(_seg_origin_dist(a, b), 60)
        for i, p in enumerate(pts):
            for q in pts[:i]:
                self.assertGreaterEqual(math.dist(p, q), 16)

        # 바퀴가 늘수록 중심에서 멀어지고 바퀴 사이에 충분한 여백이 있다.
        by_lap = [[math.hypot(r["x"], r["y"]) for r in runs if r["lap"] == lap] for lap in range(5)]
        for lap in range(4):
            self.assertGreaterEqual(min(by_lap[lap + 1]) - max(by_lap[lap]), 18)
        # 첫 바퀴가 똑같은 원에 찍히지 않고 나선으로 넓어진다.
        self.assertGreaterEqual(max(by_lap[0]) - min(by_lap[0]), 15)

        # 실행 순서와 바퀴 전환 모두 시계 방향으로 부드럽게 이어진다.
        angles = [math.atan2(y, x) for x, y in pts]
        for a, b in zip(angles, angles[1:]):
            step = (b - a) % math.tau
            self.assertGreater(step, 0.15)
            self.assertLess(step, 1.0)

        # 전체, 첫 바퀴(14개), 바깥 바퀴(13개) 모두 네 사분면에 고르게 분포한다.
        for subset, minimum in ((pts, 4), (pts[:14], 2), (pts[14:], 1)):
            quads = {_quadrant(p) for p in subset}
            self.assertEqual(len(quads), 4)
            for q in quads:
                self.assertGreaterEqual(sum(1 for p in subset if _quadrant(p) == q), minimum)
        cx = sum(x for x, _ in pts) / len(pts)
        cy = sum(y for _, y in pts) / len(pts)
        self.assertLess(math.hypot(cx, cy), 0.25 * data["radius"])

        # 새 별이 붙어도 기존 27개 별의 좌표는 그대로이고, 캐시 초기화 뒤에도 재현된다.
        extended = state(rows + [start("WO-1-extra", 20, wo="WO-1")], chart="map")["chart"]["groups"][0]
        self.assertEqual([(r["x"], r["y"]) for r in extended["runs"][: len(pts)]], pts)
        board_chart._positions.cache_clear()
        again = state(rows, chart="map")["chart"]["groups"][0]
        self.assertEqual([(r["x"], r["y"]) for r in again["runs"]], pts)

    def test_multi_sector_constellations_stay_balanced_separated_and_crossing_free(self):
        scenarios = [
            ("three_9_9_1", [("A", (9,)), ("B", (9,)), ("C", (1,))], "A"),
            ("three_9_9_1_multi_lap", [("A", (5, 4)), ("B", (4, 3, 2)), ("C", (1,))], "A"),
            ("five_items", [("W0", (4, 3)), ("W1", (3, 2)), ("W2", (4,)), ("W3", (3,)), ("W4", (2,))], "W0"),
            (
                "twelve_sectors",
                [(f"S{k}", (n,)) for k, n in enumerate((6, 4, 3, 2, 1, 5, 3, 2, 4, 1, 3, 2))],
                "S0",
            ),
        ]
        for name, spec, grow_wo in scenarios:
            with self.subTest(case=name):
                rows = []
                ago = 4000
                for wo, lap_counts in spec:
                    rows.extend(_lap_history(wo, lap_counts, start_ago=ago))
                    ago -= 200
                data = state(rows, chart="map")["chart"]
                groups = data["groups"]
                self.assertEqual(len(groups), len(spec))

                all_pts = []
                for g in groups:
                    edges = _map_edges(g)
                    self.assertEqual(_edge_crossings(edges), 0)
                    for a, b in edges:
                        self.assertGreaterEqual(_seg_origin_dist(a, b), 60)
                    offsets = []
                    by_lap = {}
                    for r in g["runs"]:
                        pt = (r["x"], r["y"])
                        all_pts.append((r["run"], pt))
                        rad = math.hypot(*pt)
                        offset = (math.atan2(pt[1], pt[0]) - g["angle"]) % math.tau
                        self.assertGreater(offset, 0)
                        self.assertLess(offset, g["width"])
                        self.assertGreaterEqual(min(offset, g["width"] - offset) * rad, 9.5)
                        offsets.append(offset)
                        by_lap.setdefault(r["lap"], []).append(rad)
                    laps = sorted(by_lap)
                    for prev_lap, next_lap in zip(laps, laps[1:]):
                        self.assertGreaterEqual(min(by_lap[next_lap]) - max(by_lap[prev_lap]), 18)
                    if name == "three_9_9_1":
                        if len(g["runs"]) == 1:
                            frac = offsets[0] / g["width"]
                            self.assertGreaterEqual(frac, 0.2)
                            self.assertLessEqual(frac, 0.8)
                        else:
                            self.assertGreaterEqual(max(offsets) - min(offsets), 0.5 * g["width"])

                for i, (_, p) in enumerate(all_pts):
                    for _, q in all_pts[:i]:
                        self.assertGreaterEqual(math.dist(p, q), 16)

                before = dict(all_pts)
                grown = state(rows + [start(f"{grow_wo}-grow", 5, wo=grow_wo)], chart="map")["chart"]
                after = {r["run"]: (r["x"], r["y"]) for g in grown["groups"] for r in g["runs"]}
                for key, p in before.items():
                    self.assertLess(math.dist(p, after[key]), 12)

    def test_single_lap_hundred_stars_has_no_crossings_and_clears_center(self):
        rows = [start(str(k), 500 - k) for k in range(100)]
        board_chart._positions.cache_clear()
        data = state(rows, chart="map")["chart"]
        group = data["groups"][0]
        pts = [(r["x"], r["y"]) for r in group["runs"]]
        edges = _map_edges(group)
        self.assertEqual(_edge_crossings(edges), 0)
        for a, b in edges:
            self.assertGreaterEqual(_seg_origin_dist(a, b), 60)
        for q in ((False, False), (False, True), (True, False), (True, True)):
            self.assertGreaterEqual(sum(1 for p in pts if _quadrant(p) == q), 20)
        part70 = state(rows[:70], chart="map")["chart"]["groups"][0]
        self.assertEqual([(r["x"], r["y"]) for r in part70["runs"]], pts[:70])
        board_chart._positions.cache_clear()
        again = state(rows, chart="map")["chart"]["groups"][0]
        self.assertEqual([(r["x"], r["y"]) for r in again["runs"]], pts)

    def test_empty_and_wait_only_items_keep_valid_map_geometry(self):
        waits = [
            dict(kind="human_wait_start", wo="A", stage="H3", ts=ts(60)),
            dict(kind="human_wait_start", wo="B", stage="H3", ts=ts(30)),
        ]
        only_waits = state([], events=waits, chart="map")["chart"]
        self.assertEqual(only_waits["radius"], 280)
        self.assertEqual(len(only_waits["groups"]), 2)
        self.assertAlmostEqual(sum(g["width"] for g in only_waits["groups"]), math.tau, places=6)
        self.assertTrue(all(g["runs"] == [] for g in only_waits["groups"]))

        rows = _lap_history("A", (3, 2), start_ago=300)
        mixed_events = [dict(kind="human_wait_start", wo="B", stage="H3", ts=ts(20))]
        board_chart._positions.cache_clear()
        mixed = state(rows, events=mixed_events, chart="map")["chart"]
        self.assertEqual(len(mixed["groups"]), 2)
        by_wo = {g["wo"]: g for g in mixed["groups"]}
        self.assertEqual(by_wo["B"]["runs"], [])
        self.assertGreaterEqual(by_wo["B"]["width"], 0.32)
        group_a = by_wo["A"]
        by_lap = {}
        for r in group_a["runs"]:
            rad = math.hypot(r["x"], r["y"])
            offset = (math.atan2(r["y"], r["x"]) - group_a["angle"]) % math.tau
            self.assertGreater(offset, 0)
            self.assertLess(offset, group_a["width"])
            self.assertGreaterEqual(min(offset, group_a["width"] - offset) * rad, 9.5)
            self.assertGreater(r["scale"], 0)
            self.assertGreater(r["space"], 0)
            self.assertLessEqual(r["space"], 32)
            by_lap.setdefault(r["lap"], []).append(rad)
        self.assertGreaterEqual(min(by_lap[1]) - max(by_lap[0]), 18)
        state(rows, events=mixed_events, chart="map")
        self.assertEqual(board_chart._positions.cache_info().hits, 1)

    def test_map_groups_include_active_flag(self):
        rows = [
            *([start("old_w", 90000, wo="WO-OLD"), end("old_w", 89990, "ok"),
               start("old_r", 89980, wo="WO-OLD", role="reviewer"), end("old_r", 89970, "fail", note="REVISE")]),
            start("new_w", 10, wo="WO-NEW"), end("new_w", 5, "ok"),
        ]
        got = state(rows, chart="map")
        by_wo = {g["wo"]: g for g in got["chart"]["groups"]}
        self.assertEqual(by_wo["WO-OLD"]["state"], "returned")
        self.assertIs(by_wo["WO-OLD"]["active"], False)
        self.assertIs(by_wo["WO-NEW"]["active"], True)

    def test_map_leader_line_geometry_and_markup(self):
        import shutil
        import subprocess

        html = (ROOT / "board" / "board.html").read_text(encoding="utf-8")
        for token in (
            "function segOrient(",
            "function segCrosses(",
            "function segHitsRect(",
            "function showMapLabel(",
            "function mapLabelPenalty(",
            'id="map-lbl-all"',
            'id="map-lbl-active"',
            'id="map-lbl-off"',
            "fallbackDeg",
            "mapLabelMode",
            "placedSegments",
            'class="${cls}" data-wo="${E(g.wo)}"',
            'stroke-linecap="round"',
            "stroke-opacity:.34",
            ".map-link.lit",
        ):
            self.assertIn(token, html)

        start_idx = html.index("function segOrient(")
        end_idx = html.index("function placeNames(")
        self.assertGreater(end_idx, start_idx)
        helpers_js = html[start_idx:end_idx]

        node = shutil.which("node")
        if node:
            script = helpers_js + "\n" + """
const assert = require('assert');
assert.ok(segOrient(0, 0, 10, 0, 5, 5) > 0);
assert.ok(segOrient(0, 0, 10, 0, 5, -5) < 0);
assert.strictEqual(segOrient(0, 0, 10, 0, 5, 0), 0);
assert.strictEqual(segCrosses({x:0,y:0}, {x:10,y:10}, {x:0,y:10}, {x:10,y:0}), true);
assert.strictEqual(segCrosses({x:0,y:0}, {x:10,y:0}, {x:0,y:5}, {x:10,y:5}), false);
assert.strictEqual(segCrosses({x:0,y:0}, {x:10,y:10}, {x:0,y:0}, {x:10,y:-10}), false);
assert.strictEqual(segCrosses({x:0,y:0}, {x:10,y:10}, {x:0.2,y:0.2}, {x:10,y:-10}), false);
assert.strictEqual(segCrosses({x:0,y:0}, {x:10,y:0}, {x:5,y:0}, {x:5,y:10}), true);
assert.strictEqual(segCrosses({x:0,y:0}, {x:10,y:0}, {x:5,y:0}, {x:15,y:0}), true);
assert.strictEqual(segCrosses({x:0,y:0}, {x:10,y:0}, {x:12,y:0}, {x:20,y:0}), false);
assert.strictEqual(segHitsRect(0, 50, 100, 50, {x:51,y:0,w:2,h:100}), true);
assert.strictEqual(segHitsRect(15, 15, 20, 20, {x:10,y:10,w:20,h:20}), true);
assert.strictEqual(segHitsRect(5, 15, 15, 5, {x:10,y:10,w:20,h:20}), true);
assert.strictEqual(segHitsRect(4, 15, 15, 4, {x:10,y:10,w:20,h:20}), false);
assert.strictEqual(segHitsRect(0, 0, 5, 5, {x:10,y:10,w:20,h:20}), false);
assert.ok(Math.abs(segPointDist(5, 3, 0, 0, 10, 0) - 3) < 1e-6);
assert.ok(Math.abs(segPointDist(-4, 3, 0, 0, 10, 0) - 5) < 1e-6);

// showMapLabel modes: all / active (mix + active flag + all-done fallback) / off (lit exception)
assert.strictEqual(showMapLabel({wo:'A',state:'running',active:true}, true, 'all', null), true);
assert.strictEqual(showMapLabel({wo:'D',state:'done',active:false}, true, 'all', null), true);
assert.strictEqual(showMapLabel({wo:'A',state:'running',active:true}, true, 'active', null), true);
assert.strictEqual(showMapLabel({wo:'R',state:'returned',active:true}, true, 'active', null), true);
assert.strictEqual(showMapLabel({wo:'OLD',state:'returned',active:false}, true, 'active', null), false);
assert.strictEqual(showMapLabel({wo:'OLD',state:'returned',active:false}, true, 'active', 'OLD'), true);
assert.strictEqual(showMapLabel({wo:'OLD',state:'returned',active:false}, false, 'active', null), true);
assert.strictEqual(showMapLabel({wo:'D',state:'done',active:false}, true, 'active', null), false);
assert.strictEqual(showMapLabel({wo:'D',state:'done',active:false}, true, 'active', 'D'), true);
assert.strictEqual(showMapLabel({wo:'D',state:'done',active:false}, false, 'active', null), true);
assert.strictEqual(showMapLabel({wo:'A',state:'running',active:true}, true, 'off', null), false);
assert.strictEqual(showMapLabel({wo:'D',state:'done',active:false}, false, 'off', null), false);
assert.strictEqual(showMapLabel({wo:'D',state:'done',active:false}, false, 'off', 'D'), true);

// mapLabelPenalty: sun-crossing diagonal from 7 o'clock to 1 o'clock must lose to same-quadrant 7 o'clock
const cx = 400, cy = 400, ax = 340, ay = 480;
const sectorAngle = Math.atan2(ay - cy, ax - cx);
const diag = mapLabelPenalty(cx, cy, ax, ay, 460, 276, 460, 240, 140, 36, sectorAngle, 0, 0, 0, 0);
assert.strictEqual(diag.hitsSun, 1);
assert.ok(diag.overDrift > 0);
assert.ok(diag.conflicts >= 1);
const nearClear = mapLabelPenalty(cx, cy, ax, ay, 320, 500, 180, 500, 140, 36, sectorAngle, 0, 0, 0, 0);
assert.strictEqual(nearClear.hitsSun, 0);
assert.strictEqual(nearClear.overDrift, 0);
assert.ok(nearClear.cost < diag.cost);
const nearCross = mapLabelPenalty(cx, cy, ax, ay, 320, 500, 180, 500, 140, 36, sectorAngle, 0, 0, 1, 1);
assert.ok(nearCross.cost < diag.cost);
"""
            proc = subprocess.run([node, "-e", script], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_left_slot_and_card_flow_links_logic(self):
        import shutil
        import subprocess

        html = (ROOT / "board" / "board.html").read_text(encoding="utf-8")
        for token in (
            'id="left-detail"',
            "cardTarget",
            "function runConnections(",
            "function stepBtnsHtml(",
            "function jumpToRun(",
            "ArrowLeft",
            "ArrowRight",
            "sc-links",
            "sc-step",
            "min(476px,calc(58vh - 26px))",
            "e.target.closest('#star-card,#left-detail')",
            ".star-card .sc-body{flex:none;overflow:visible",
            "focusSelectorIn(",
        ):
            self.assertIn(token, html, f"missing {token} in board.html")

        start_idx = html.index("function runConnections(")
        end_idx = html.index("function renderLinkBtns(")
        self.assertGreater(end_idx, start_idx)
        fn_js = html[start_idx:end_idx]

        node = shutil.which("node")
        if node:
            script = """
const assert = require('assert');
let tab = 1;
const expanded = new Set();
const openStages = new Set();
const stageOpen = (w, s) => openStages.has(w + ':' + s);
""" + fn_js + """
const runs = [
  { run: 'r1', wo: 'W1', stage: 'test', new_lap: false },
  { run: 'r2', wo: 'W1', stage: 'build', new_lap: false },
  { run: 'r3', wo: 'W1', stage: 'check', new_lap: false },
  { run: 'r4', wo: 'W1', stage: 'build', new_lap: true, return_from: 'r2' },
  { run: 'r5', wo: 'W1', stage: 'test', new_lap: true, also_from: ['r2'], return_from: 'r3' },
];
const S = { chart: { groups: [{ wo: 'W1', runs, folded: { check: { ids: ['r3'] } } }] } };

// 1) Outgoing 2-way branch + folded flag on r3
const c2 = runConnections(S, runs[1]);
assert.strictEqual(c2.prev.length, 1);
assert.strictEqual(c2.prev[0].run.run, 'r1');
assert.strictEqual(c2.prev[0].back, false);
assert.strictEqual(c2.next.length, 3);
assert.deepStrictEqual(c2.next.map(x => [x.run.run, x.back, x.folded]), [
  ['r3', false, true],
  ['r4', true, false],
  ['r5', true, false],
]);

// 2) Unfolding stage clears folded flag
openStages.add('W1:check');
const c2Open = runConnections(S, runs[1]);
assert.strictEqual(c2Open.next[0].folded, false);

// 3) Incoming multi-merge on r5 (primary return_from precedes also_from)
const c5 = runConnections(S, runs[4]);
assert.strictEqual(c5.prev.length, 2);
assert.deepStrictEqual(c5.prev.map(x => [x.run.run, x.back]), [
  ['r3', true],
  ['r2', true],
]);
assert.strictEqual(c5.next.length, 0);
"""
            proc = subprocess.run([node, "-e", script], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main()
