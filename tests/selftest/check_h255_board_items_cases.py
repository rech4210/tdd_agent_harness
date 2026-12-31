"""WO-H255: 현황판이 일감마다 상태를 따로 계산하고, 묻고 있는 질문을 놓치지 않는다."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "board", ROOT / "harness", ROOT / "tests" / "selftest"):
    sys.path.insert(0, str(_p))

import board  # noqa: E402
import board_items  # noqa: E402
import check_h251_live_board_cases as h251  # noqa: E402

start, end, NOW, ts = h251.start, h251.end, h251.NOW, h251.ts
SID = "c13c565b-483a-4da4-ac87-117b3cd47688"


def state(runs: list, events: list | None = None, up: tuple = (), **kw: object) -> dict:
    return board.build_state(runs, events or [], NOW, alive=lambda pid, _s: pid in up, **kw)  # type: ignore[arg-type]


def item(got: dict, wo: str) -> dict:
    return next(i for i in got["items"] if i["wo"] == wo)


def review(run: str, ago: int, wo: str, scope: str | None, note: str, streak: int = 0, **kw: object) -> list:
    return [start(run, ago, role="reviewer", agent="codex", wo=wo, scope=scope),
            end(run, ago - 5, "ok" if note == "PASS" else "fail", note=note, streak=streak, **kw)]


class Items(unittest.TestCase):
    def test_four_works_at_once_each_tell_their_own_story(self) -> None:
        got = state([
            *review("a1", 900, "WO-1", "tests", "PASS"), start("a2", 800, wo="WO-1", pid=7),
            *review("b1", 700, "WO-2", "tests", "REVISE", 1), *review("b2", 600, "WO-2", "tests", "REVISE", 2, reason="쓴 글이 사라진다."),
            *review("c1", 500, "WO-3", "tests", "PASS"),
            start("d1", 400, wo="WO-4"), end("d1", 390, tokens={"total": 50}), *review("d2", 300, "WO-4", "impl", "PASS", tokens={"total": 7}),
        ], up=(7,), titles={"WO-2": "흐름 화면"})
        seen = {i["wo"]: (i["stage"], i["state"], i["next"]) for i in got["items"]}
        self.assertEqual(seen, {"WO-1": ("build", "running", None), "WO-2": ("test", "returned", None),
                                "WO-3": ("test", "idle", "build"), "WO-4": ("review", "idle", "merge")})
        two = item(got, "WO-2")
        self.assertEqual((two["title"], two["streak"], two["returned"]["reason"], got["items"][0]["wo"]), ("흐름 화면", 2, "쓴 글이 사라진다.", "WO-2"))
        self.assertIsNone(item(got, "WO-1")["title"])
        self.assertEqual((got["sums"]["active"]["tokens"], item(got, "WO-4")["tokens"]), (57, 57))

    def test_a_return_is_forgotten_once_it_passes(self) -> None:
        runs = review("r1", 300, "WO-1", "tests", "REVISE", 1)
        self.assertEqual(item(state(runs), "WO-1")["returned"]["stage"], "test")
        self.assertIsNone(item(state(runs + review("r2", 100, "WO-1", "tests", "PASS")), "WO-1")["returned"])

    def test_while_fixing_the_last_reason_stays(self) -> None:
        runs = [start("i1", 400), end("i1", 390), *review("r1", 300, "WO-1", "impl", "REVISE", 1, reason="저장이 안 된다."), start("i2", 100, pid=7)]
        one = item(state(runs, up=(7,)), "WO-1")
        self.assertEqual((one["state"], one["stage"], one["returned"]["reason"]), ("running", "build", "저장이 안 된다."))

    def test_reviews_without_scope(self) -> None:
        before = review("r1", 300, "WO-1", None, "PASS")
        self.assertEqual(item(state(before), "WO-1")["stage"], "test")
        self.assertEqual(item(state([start("i", 400), end("i", 390), *before]), "WO-1")["stage"], "review")

    def test_checks_before_building_are_part_of_the_tests(self) -> None:
        runs = [start("g", 300, role="gate", agent=None), end("g", 299, "fail", note="FAIL", failed=[{"id": "GT", "name": "추적"}])]
        one = item(state(runs), "WO-1")
        self.assertEqual((one["stage"], one["state"], one["returned"]["failed"][0]["id"]), ("test", "returned", "GT"))

    def test_broken_tool_is_not_a_return(self) -> None:
        self.assertIsNone(item(state(review("r", 300, "WO-1", "tests", "검토 도구 실패 (종료 1)")), "WO-1")["returned"])

    def test_a_run_that_broke_is_not_shown_as_finished(self) -> None:
        for role, scope, note in (("reviewer", "impl", "검토 도구 실패 (종료 1)"), ("implementer", None, "작업자가 막혔다고 보고함")):
            runs = [start("i", 400), end("i", 390), start("r", 300, role=role, scope=scope), end("r", 290, "fail", note=note)]
            one = item(state(runs), "WO-1")
            self.assertEqual((one["state"], one["trouble"], one["next"]), ("stuck", note, None))

    def test_times_in_a_row_belong_to_who_returned_it(self) -> None:
        def gate(run: str, ago: int, note: str) -> list:
            return [start(run, ago, role="gate", agent=None), end(run, ago - 5, "ok" if note.endswith("PASS") else "fail", note=note)]
        runs = [start("i", 900), end("i", 890), *review("r1", 800, "WO-1", "impl", "REVISE", 1), *review("r2", 700, "WO-1", "impl", "REVISE", 2)]
        self.assertEqual(item(state(runs), "WO-1")["returned"]["times"], 2)
        more = [*runs, *gate("g0", 600, "FEEDBACK PASS"), *(x for k in range(4) for x in gate(f"g{k + 1}", 500 - k * 10, "FEEDBACK FAIL"))]
        self.assertEqual(item(state(more), "WO-1")["returned"]["times"], 4)

    def test_a_new_kind_of_review_starts_counting_again(self) -> None:
        for told in (True, False):  # 도구가 횟수를 남겼거나, 옛 기록이라 남기지 않았거나
            runs = [*review("t1", 900, "WO-1", "tests", "REVISE", 1), *review("t2", 800, "WO-1", "tests", "REVISE", 2),
                    start("i", 700), end("i", 690), *review("m1", 600, "WO-1", "impl", "REVISE", 1)]
            if not told:
                runs = [{**x, "streak": None} for x in runs]
            self.assertEqual(item(state(runs), "WO-1")["returned"]["times"], 1, told)

    def test_log_keeps_finished_work_too(self) -> None:
        day = 86400
        runs = [*review("old", 3 * day, "WO-9", "impl", "REVISE", 1), start("n", 60), end("n", 50), start("z", 40, wo=None), end("z", 30)]
        got = state(runs, log=True)
        self.assertEqual({r["run"] for r in got["log"]}, {"old", "n", "z"})
        self.assertNotIn("old", {r["run"] for r in got["runs"]})
        self.assertNotIn("log", state(runs))
        many = [x for k in range(30) for x in (start(f"u{k}", 900 - k * 10, wo=None, role="gate"), end(f"u{k}", 895 - k * 10, "fail" if k == 0 else "ok"))]
        self.assertIn("u0", {r["run"] for r in state(many, log=True)["log"]})

    def test_log_summary_counts_the_whole_item_and_only_real_returns(self) -> None:
        rows = [start("worker", 360, wo="A"), start("nested", 355, parent="worker", wo=None, role="gate"),
                end("nested", 354, "fail", note="FEEDBACK FAIL"), end("worker", 340, "fail"),
                *review("r", 330, "A", "impl", "REVISE"), *review("err", 320, "A", "impl", "tool error"),
                start("pre", 300, wo="A", role="gate"), end("pre", 299, "fail", note="FAIL", prelim=True),
                start("late", 280, wo="A", role="gate"), end("late", 275, "timeout", note="FAIL"),
                start("child", 270, wo="B", role="gate"), start("other", 265, parent="child", wo="C"),
                end("child", 260, "fail", note="FAIL"), start("loose", 250, wo=None, role="reviewer"),
                end("loose", 248, "fail", note="BLOCK")]
        for k in range(360):
            rows.extend([start(f"g{k}", 230, wo="B", role="gate"), end(f"g{k}", 229, note="PARTIAL PASS")])
        self.assertNotIn("log_counts", state(rows))
        self.assertNotIn("log_counts", state(rows, chart="map"))
        got = state(rows, log=True, up=(11,))
        self.assertLess(len(got["log"]), 369)
        self.assertEqual(got["log_counts"], {
            "A": {"runs": 6, "returns": 2}, "B": {"runs": 361, "returns": 1},
            "C": {"runs": 1, "returns": 0}, "": {"runs": 1, "returns": 1},
        })
        self.assertEqual(state([], log=True)["log_counts"], {})

    def test_log_summary_does_not_forget_returns_after_merge_or_pass(self) -> None:
        rows = [*review("r", 90, "one", "impl", "REVISE"), *review("ok", 70, "one", "impl", "PASS"),
                start("old", 3*86400, wo="two"), end("old", 3*86400-5)]
        got = state(rows, log=True, closed={"one": NOW})
        self.assertFalse(any(i["active"] for i in got["items"]))
        self.assertEqual(got["log_counts"]["one"], {"runs": 2, "returns": 1})
        self.assertEqual(got["log_counts"]["two"], {"runs": 1, "returns": 0})

    def test_worker_failing_after_its_check_passed(self) -> None:
        runs = [start("w", 400), start("g", 300, "w", role="gate", agent=None), end("g", 290, note="SLICE PASS"), end("w", 200, "fail", note="작업자가 막혔다고 보고함")]
        one = item(state(runs), "WO-1")
        self.assertEqual((one["state"], one["stage"], one["next"]), ("stuck", "build", None))

    def test_early_failures_are_never_dropped(self) -> None:
        many = [x for k in range(301) for x in (start(f"g{k}", 9000 - k * 10, role="gate", agent=None),
                                                end(f"g{k}", 8995 - k * 10, "fail" if k == 0 else "ok", note="FAIL" if k == 0 else "PARTIAL PASS"))]
        got = state(many)
        self.assertIn("g0", {r["run"] for r in got["runs"]})
        self.assertEqual(item(got, "WO-1")["runs"], 301)

    def test_asking_the_person_survives_other_work(self) -> None:
        runs = [*review("r", 300, "WO-1", "impl", "REVISE", 5, advice="ask_user"), start("b", 100, wo="WO-2", pid=7)]
        self.assertEqual(state(runs, up=(7,))["streak"], {"wo": "WO-1", "count": 5, "advice": "ask_user"})
        more = [*runs, *review("c", 50, "WO-2", "impl", "REVISE", 7, advice="redesign")]
        self.assertEqual(state(more, up=(7,))["streak"]["wo"], "WO-1")
        self.assertIsNone(state(runs, up=(7,), closed={"WO-1": None})["streak"])

    def test_busy_neighbour_does_not_hide_other_work(self) -> None:
        many = [x for k in range(400) for x in (start(f"b{k}", 9000 - k * 10, wo="WO-2"), end(f"b{k}", 8995 - k * 10))]
        got = state([start("a", 9500), end("a", 9400), *many])
        self.assertIn("a", {r["run"] for r in got["runs"]})
        self.assertIn("b399", {r["run"] for r in got["runs"]})

    def test_finished_by_tag_and_started_again(self) -> None:
        runs = [start("i", 600), end("i", 590)]
        for tag, want in ((NOW - timedelta(seconds=100), "done"), (None, "done"), (NOW - timedelta(seconds=900), "idle")):
            self.assertEqual(item(state(runs, closed={"WO-1": tag}), "WO-1")["state"], want)
        self.assertEqual(item(state([*runs, start("j", 50, pid=7)], up=(7,), closed={"WO-1": None}), "WO-1")["state"], "running")

    def test_waiting_for_a_person_comes_first(self) -> None:
        ask = {"kind": "human_wait_start", "wo": "WO-1", "stage": "H3", "ts": ts(50)}
        got = state([*review("r", 300, "WO-2", "tests", "REVISE", 1), start("i", 200), end("i", 190)], [ask])
        self.assertEqual([(i["wo"], i["state"], i["stage"]) for i in got["items"]], [("WO-1", "waiting", "test"), ("WO-2", "returned", "test")])

    def test_old_work_steps_aside(self) -> None:
        day = 86400
        got = state([start("o", 3 * day, wo="WO-9"), end("o", 3 * day - 5, tokens={"total": 9}), start("n", 60), end("n", 50, tokens={"total": 4})])
        self.assertEqual([(i["wo"], i["active"]) for i in got["items"]], [("WO-1", True), ("WO-9", False)])
        self.assertEqual((got["sums"]["active"]["tokens"], got["sums"]["project"]["tokens"]), (4, 13))

    def test_lost_run_counts_only_while_it_is_the_latest(self) -> None:
        lost = start("x", 300)
        self.assertEqual(item(state([lost]), "WO-1")["unknown"], 1)
        self.assertEqual(item(state([lost, start("y", 100), end("y", 90)]), "WO-1")["unknown"], 0)

    def test_records_from_before_have_no_new_columns(self) -> None:
        self.assertEqual(item(state([start("i", 100), end("i", 90)]), "WO-1")["state"], "idle")


class Files(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.top = Path(self._tmp.name)

    def test_names_and_tags_from_a_real_repository(self) -> None:
        root = self.top / "repo"
        h251.git_repo(root)
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        (root / "config").mkdir()
        (root / "config/slices.toml").write_text('[slice.WO-1]\ntitle = "주 폴더 이름"\n', encoding="utf-8")
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "x"], check=True)
        subprocess.run([*git, "worktree", "add", "-q", str(self.top / "other"), "-b", "b"], check=True)
        (self.top / "other/config/slices.toml").write_text('[slice.WO-1]\ntitle = "다른 이름"\n[slice.WO-2]\ntitle = "새 일감"\n[slice.WO-3]\ntitle = 3\n',
                                                           encoding="utf-8")
        self.assertEqual(board_items.read_titles([root, *board_items.worktrees(root)]), {"WO-1": "주 폴더 이름", "WO-2": "새 일감"})
        subprocess.run([*git, "tag", "wo1-closed"], check=True)
        self.assertIsNotNone(board_items.read_closed(root, {"WO-1", "WO-2"})["WO-1"])
        subprocess.run([*git, "pack-refs", "--all"], check=True)
        self.assertEqual(board_items.read_closed(root, {"WO-1", "WO-2"}), {"WO-1": None})

    def test_missing_or_broken_files(self) -> None:
        (self.top / "config").mkdir()
        (self.top / "config/slices.toml").write_text("[slice", encoding="utf-8")
        self.assertEqual((board_items.read_titles([self.top]), board_items.worktrees(self.top), board_items.read_closed(self.top, {"WO-1"})), ({}, [], {}))

    def test_title_tiers_slices_work_orders_run_task_and_fallback(self) -> None:
        root = self.top / "repo_tiers"
        h251.git_repo(root)
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        (root / "config").mkdir()
        (root / "config" / "slices.toml").write_text('[slice.WO-S0]\ntitle = "슬라이스 우선 제목"\n', encoding="utf-8")
        (root / "work_orders").mkdir()
        (root / "work_orders" / "WO-S0.md").write_text("# WO-S0: 작업지시서 제목\n", encoding="utf-8")
        (root / "work_orders" / "WO-S1.md").write_bytes("\ufeff\n# wo-s1 — 작업지시서 제목 (상세)\n".encode("utf-8"))
        (root / "work_orders" / "WO-S2.md").write_text("# WO-S2 주 폴더 지시서 제목\n", encoding="utf-8")
        (root / "work_orders" / "WO-S5.md").write_text("# WO-S5\n\n## 본문\n", encoding="utf-8")
        (root / "work_orders" / "WO-BIG.md").write_text("# WO-BIG: " + "가" * 70000 + "\n", encoding="utf-8")
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "init"], check=True)
        other = self.top / "repo_tiers_wt"
        subprocess.run([*git, "worktree", "add", "-q", str(other), "-b", "wt-branch"], check=True)
        (other / "work_orders" / "WO-S2.md").write_text("# WO-S2 - 보조 폴더 제목\n", encoding="utf-8")
        (other / "work_orders" / "WO-S3.md").write_text("# WO-S3 - 연결 워크트리 지시서 제목\n", encoding="utf-8")
        (other / "work_orders" / "WO-LNK.md").write_text("# WO-LNK: 링크 차단\n", encoding="utf-8")

        roots = [root, *board_items.worktrees(root)]
        real_lstat = Path.lstat
        link_stat = os.stat_result((stat.S_IFLNK | 0o777, 0, 0, 1, 0, 0, 0, 0, 0, 0))

        def fake_lstat(p: Path) -> os.stat_result:
            return link_stat if p.name == "WO-LNK.md" else real_lstat(p)

        with mock.patch.object(Path, "lstat", fake_lstat):
            wo_titles = board_items.read_work_order_titles(roots)
            merged_titles = board_items.read_titles(roots)
        self.assertEqual(wo_titles, {
            "WO-S0": "작업지시서 제목",
            "WO-S1": "작업지시서 제목 (상세)",
            "WO-S2": "주 폴더 지시서 제목",
            "WO-S3": "연결 워크트리 지시서 제목",
        })
        self.assertEqual(merged_titles, {
            "WO-S0": "슬라이스 우선 제목",
            "WO-S1": "작업지시서 제목 (상세)",
            "WO-S2": "주 폴더 지시서 제목",
            "WO-S3": "연결 워크트리 지시서 제목",
        })
        slices, ok = board_items.read_slices(roots)
        self.assertTrue(ok)
        self.assertEqual(list(slices), ["WO-S0"])

        sample_runs = [
            start("r1", 90, tool="lane_worker", wo="WO-S4", task="이전 작업 이름"),
            end("r1", 85, "ok"),
            start("r2", 80, tool="lane_worker", wo="WO-S4", task="최신 워커 작업 제목"),
            end("r2", 75, "ok"),
            start("r3", 70, tool="lane_worker", wo="WO-S4", task="게이트 판정 · WO-S4"),
            end("r3", 65, "ok"),
            start("r4", 60, tool="lane_worker", wo="WO-S4", task="검토 (WO-S4-r1.md)"),
            end("r4", 55, "ok"),
            start("r5", 50, tool="lane_worker", wo="WO-S5", task="피드백 검사 · WO-S5"),
            end("r5", 45, "ok"),
            start("r6", 40, tool="lane_worker", wo="WO-S5", task="문서 감사 (guide.md)"),
            end("r6", 35, "ok"),
        ]
        self.assertEqual(board_items.fallback_run_title(sample_runs, "WO-S4"), "최신 워커 작업 제목")
        self.assertIsNone(board_items.fallback_run_title(sample_runs, "WO-S5"))

        board_runs = [
            start("s0", 120, tool="lane_worker", wo="WO-S0", task="워커 임시 이름"),
            end("s0", 115, "ok"),
            start("s1", 110, tool="lane_worker", wo="WO-S1", task="워커 임시 이름"),
            end("s1", 105, "ok"),
            start("s3", 100, tool="lane_worker", wo="WO-S3", task="워커 임시 이름"),
            end("s3", 95, "ok"),
            *sample_runs,
            start("s6", 20, tool="lane_worker", wo="WO-S6", task=None),
            end("s6", 15, "ok"),
        ]
        with (
            mock.patch.object(board, "_records", return_value=(board_runs, [], 0)),
            mock.patch.object(board, "_known_projects", return_value={}),
            mock.patch.object(Path, "lstat", fake_lstat),
        ):
            got = board.read_state(root, NOW)
        by_wo = {i["wo"]: i["title"] for i in got["items"]}
        self.assertEqual(by_wo, {
            "WO-S0": "슬라이스 우선 제목",
            "WO-S1": "작업지시서 제목 (상세)",
            "WO-S3": "연결 워크트리 지시서 제목",
            "WO-S4": "최신 워커 작업 제목",
            "WO-S5": None,
            "WO-S6": None,
        })

    def test_display_name_needs_exact_project_work_and_original_title(self) -> None:
        root = self.top / "project"
        (root / "config").mkdir(parents=True)
        config = root / "config/slices.toml"
        config.write_text('[slice.WO-1]\ntitle="보는 화면"\n', encoding="utf-8")
        pid = board.live_runs.live_runs_path(root).parent.name
        path = self.top / "names.toml"
        path.write_text(f'["not-{pid}"]\nWO-1=["보는 화면","PRIVATE"]\n'
                        f'["{pid}"]\nWO-1=["보는 화면","원고 <미리보기>"]\n'
                        'WO-2=["","숨긴 번호"]\nWO-3=["임의","존재하지 않는 일"]\n', encoding="utf-8")
        runs = [start("a", 25, wo="WO-1"), end("a", 20, "ok"), start("b", 15, wo="WO-2"), end("b", 10, "ok")]
        with mock.patch.object(board, "_records", return_value=(runs, [], 0)), mock.patch.object(board, "_known_projects", return_value={}), mock.patch.dict(os.environ, {"HARNESS_BOARD_NAMES": str(path)}):
            got = board.read_state(root, NOW, chart="map", log=True)
            self.assertEqual({i["wo"]: i["title"] for i in got["items"]}, {"WO-1": "원고 <미리보기>", "WO-2": None})
            self.assertNotIn("PRIVATE", str(got))
            self.assertEqual(board_items.read_titles([root]), {"WO-1": "보는 화면"})
            config.write_text('[slice.WO-1]\ntitle="원제 변경"\n', encoding="utf-8")
            self.assertEqual(item(board.read_state(root, NOW), "WO-1")["title"], "원제 변경")
            for text in ("[broken", f'["{pid}"]\nWO-1=["원제 변경","  "]', f'["{pid}"]\nWO-1=42'):
                path.write_text(text, encoding="utf-8")
                self.assertEqual(item(board.read_state(root, NOW), "WO-1")["title"], "원제 변경")
            os.environ["HARNESS_BOARD_NAMES"] = str(self.top / "missing")
            self.assertEqual(item(board.read_state(root, NOW), "WO-1")["title"], "원제 변경")

    def test_shared_closure_tag_handles_group_restart_live_wait_rewind_and_plan(self) -> None:
        root = self.top / "repo_shared"
        tags = root / ".git" / "refs" / "tags"
        tags.mkdir(parents=True)
        (root / "config").mkdir(parents=True)
        (root / "config" / "slices.toml").write_text(
            '[slice.WO-1]\ntitle = "일감 1"\n'
            '[slice.WO-2]\ntitle = "일감 2"\n'
            '[slice.WO-3]\ntitle = "일감 3"\n'
            '[slice.WO-4]\ntitle = "일감 4"\ndepends = ["WO-1", "WO-3", "WO-5"]\n'
            '[slice.WO-5]\ntitle = "일감 5"\n'
            '[slice.WO-6]\ntitle = "일감 6"\n',
            encoding="utf-8",
        )
        oid_a, oid_old, oid_b = "a" * 40, "1" * 40, "b" * 64
        t_early = int((NOW - timedelta(seconds=500)).timestamp())
        t_close = int((NOW - timedelta(seconds=200)).timestamp())
        t_fix = int((NOW - timedelta(seconds=100)).timestamp())
        iso_close = datetime.fromtimestamp(t_close, timezone.utc).isoformat().replace("+00:00", "Z")
        iso_fix = datetime.fromtimestamp(t_fix, timezone.utc).isoformat().replace("+00:00", "Z")
        (tags / "wo3-closed-2").write_text(f"{oid_a}\n", encoding="utf-8")
        (tags / "wo6-closed").write_text(f"{oid_old}\n", encoding="utf-8")
        os.utime(tags / "wo6-closed", (t_early, t_early))
        (tags / "wo6-closed-2").write_text(f"{oid_b}\n", encoding="utf-8")

        pid = board.live_runs.live_runs_path(root).parent.name
        closures = self.top / "closures.toml"
        closures.write_bytes(
            (
                f'["other-{pid}"]\nWO-5 = ["wo3-closed-2", "{oid_a}", {t_close}]\n'
                f'["{pid}"]\n'
                f'WO-1 = ["wo3-closed-2", "{oid_a}", {t_close}]\n'
                f'WO-2 = ["wo3-closed-2", "{oid_a}", {t_close}]\n'
                f'WO-3 = ["wo3-closed-2", "{oid_a}", {t_close}]\n'
                f'WO-6 = ["wo6-closed-2", "{oid_b}", {t_fix}]\n'
                f'WO-99 = ["wo3-closed-2", "{oid_a}", {t_close}]\n'
            ).encode("utf-8-sig")
        )
        base_runs = [
            *review("r1", 400, "WO-1", "impl", "REVISE", 1),
            start("r2", 380, wo="WO-2"), end("r2", 370, "ok"),
            *review("r6", 300, "WO-6", "impl", "REVISE", 1),
        ]

        with mock.patch.object(board, "_known_projects", return_value={}), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HARNESS_BOARD_CLOSURES", None)
            with mock.patch.object(board, "_records", return_value=(base_runs, [], 0)):
                plain = board.read_state(root, NOW)
            self.assertEqual((item(plain, "WO-1")["state"], item(plain, "WO-2")["state"], item(plain, "WO-6")["state"]),
                             ("returned", "idle", "returned"))
            self.assertIn("WO-3", {r["wo"] for r in plain["plan"]["rows"]})
            plan_w4 = next(r for r in plain["plan"]["rows"] if r["wo"] == "WO-4")
            self.assertEqual(plan_w4["after"], ["일감 1", "일감 3", "일감 5"])

            os.environ["HARNESS_BOARD_CLOSURES"] = str(closures)
            with mock.patch.object(board, "_records", return_value=(base_runs, [], 0)):
                got = board.read_state(root, NOW, chart="flow")
            self.assertEqual((item(got, "WO-1")["state"], item(got, "WO-1")["done_at"], item(got, "WO-1")["returned"]),
                             ("done", iso_close, None))
            self.assertEqual((item(got, "WO-2")["state"], item(got, "WO-2")["done_at"]), ("done", iso_close))
            self.assertEqual((item(got, "WO-6")["state"], item(got, "WO-6")["done_at"]), ("done", iso_fix))
            self.assertNotIn("WO-3", {r["wo"] for r in got["plan"]["rows"]})
            self.assertEqual(next(r for r in got["plan"]["rows"] if r["wo"] == "WO-4")["after"], ["일감 5"])
            dumped = json.dumps(got, ensure_ascii=False)
            for secret in ("wo3-closed-2", "wo6-closed-2", oid_a, oid_b, closures.name, str(closures), f"other-{pid}", "WO-99"):
                self.assertNotIn(secret, dumped)
            self.assertEqual(board_items.read_closed(root, {"WO-1", "WO-2", "WO-3"}), {})

            # 과거 시점 되감기: 종료 전에는 진행 중으로 보이고, 종료 후에는 완료 필터를 따른다
            with (
                mock.patch.object(board, "_records", return_value=(base_runs, [], 0)),
                mock.patch.object(board.board_chart, "chart", wraps=board.board_chart.chart) as chart_fn,
            ):
                before = board.read_state(root, NOW, chart="flow", at=ts(350))
                before_sel = {i["wo"]: i["state"] for i in chart_fn.call_args[0][0]}
                board.read_state(root, NOW, chart="flow", at=ts(150), show_done=False)
                after_hide_sel = {i["wo"]: i["state"] for i in chart_fn.call_args[0][0]}
                board.read_state(root, NOW, chart="flow", at=ts(150), show_done=True)
                after_show_sel = {i["wo"]: i["state"] for i in chart_fn.call_args[0][0]}
            self.assertIn(iso_close, before["chart"]["times"])
            self.assertEqual(before_sel, {"WO-1": "returned", "WO-2": "idle"})
            self.assertEqual(after_hide_sel, {"WO-6": "returned"})
            self.assertEqual(after_show_sel, {"WO-1": "done", "WO-2": "done", "WO-6": "returned"})

            # 태그 이후 재시작: 다시 진행 상태가 되고 선행 의존에도 돌아온다
            restarted = [*base_runs, start("r1b", 50, wo="WO-1"), end("r1b", 40, "ok")]
            with mock.patch.object(board, "_records", return_value=(restarted, [], 0)):
                got_re = board.read_state(root, NOW)
            self.assertEqual((item(got_re, "WO-1")["state"], item(got_re, "WO-1")["done_at"]), ("idle", None))
            self.assertEqual(next(r for r in got_re["plan"]["rows"] if r["wo"] == "WO-4")["after"], ["일감 1", "일감 5"])

            # 실제 실행 중과 열린 사람 질문은 종료 태그보다 우선한다
            live_runs = [*base_runs, start("r1_live", 250, wo="WO-1", pid=7)]
            ask_event = [{"kind": "human_wait_start", "wo": "WO-2", "stage": "H3", "ts": ts(250)}]
            with mock.patch.object(board, "_records", return_value=(live_runs, ask_event, 0)):
                got_live = board.read_state(root, NOW, alive=lambda pid_val, _s: pid_val == 7)
            self.assertEqual((item(got_live, "WO-1")["state"], item(got_live, "WO-2")["state"]), ("running", "waiting"))

            # 환경변수 해제 시 캐시 오염 없이 원래 상태로 돌아간다
            os.environ.pop("HARNESS_BOARD_CLOSURES", None)
            with mock.patch.object(board, "_records", return_value=(base_runs, [], 0)):
                restored = board.read_state(root, NOW)
            self.assertEqual((item(restored, "WO-1")["state"], item(restored, "WO-2")["state"]), ("returned", "idle"))

    def test_verified_closure_overrides_newer_loose_default_mtime(self) -> None:
        """예전 기본 태그 파일 수정 시각(02:59:40)이 실제 정정 태그(02:50)와 재시작(02:55)보다 나중이어도 설정 시각을 쓴다."""
        root = self.top / "repo_migrated"
        tags = root / ".git" / "refs" / "tags"
        tags.mkdir(parents=True)
        oid_old, oid_fix = "1" * 40, "2" * 40
        # 지금 03:00(NOW), 파일 시각 02:59:40(-20s), 재시작 02:55(-300s), 실제 종료 02:50(-600s), 초기 실행 02:45(-900s)
        t_close = int((NOW - timedelta(seconds=600)).timestamp())
        t_mtime = int((NOW - timedelta(seconds=20)).timestamp())
        iso_close = datetime.fromtimestamp(t_close, timezone.utc).isoformat().replace("+00:00", "Z")
        (tags / "wo1-closed").write_text(f"{oid_old}\n", encoding="utf-8")
        os.utime(tags / "wo1-closed", (t_mtime, t_mtime))
        (tags / "wo1-closed-2").write_text(f"{oid_fix}\n", encoding="utf-8")

        pid = board.live_runs.live_runs_path(root).parent.name
        closures = self.top / "migrated_closures.toml"
        closures.write_text(f'["{pid}"]\nWO-1 = ["wo1-closed-2", "{oid_fix}", {t_close}]\n', encoding="utf-8")
        restarted_runs = [
            start("r0", 900, wo="WO-1"), end("r0", 890, "ok"),
            start("r1", 300, wo="WO-1"), end("r1", 290, "ok"),
        ]
        before_restart_runs = [start("r0", 900, wo="WO-1"), end("r0", 890, "ok")]

        with mock.patch.object(board, "_known_projects", return_value={}), mock.patch.dict(os.environ, {"HARNESS_BOARD_CLOSURES": str(closures)}):
            with mock.patch.object(board, "_records", return_value=(restarted_runs, [], 0)):
                got = board.read_state(root, NOW)
            self.assertEqual((item(got, "WO-1")["state"], item(got, "WO-1")["active"], item(got, "WO-1")["done_at"]),
                             ("idle", True, None))
            with mock.patch.object(board, "_records", return_value=(before_restart_runs, [], 0)):
                closed_got = board.read_state(root, NOW)
            self.assertEqual((item(closed_got, "WO-1")["state"], item(closed_got, "WO-1")["done_at"]), ("done", iso_close))

    def test_closure_loose_precedence_and_packed_refs(self) -> None:
        root = self.top / "repo_packed"
        tags = root / ".git" / "refs" / "tags"
        tags.mkdir(parents=True)
        oid_new, oid_old, oid_ok, oid_bad = "1" * 40, "2" * 40, "3" * 40, "4" * 40
        oid_p5, oid_peel, oid_p8, oid_p9 = "5" * 40, "6" * 40, "7" * 40, "8" * 40
        t_close = int((NOW - timedelta(seconds=200)).timestamp())
        iso_close = datetime.fromtimestamp(t_close, timezone.utc).isoformat().replace("+00:00", "Z")

        (tags / "grp1-closed").write_text(f"{oid_new}\n", encoding="utf-8")
        (tags / "grp2-closed").write_text(f"{oid_bad}\n", encoding="utf-8")
        (tags / "grp3-closed").write_text("ref: refs/tags/grp1-closed\n", encoding="utf-8")
        (tags / "grp4-closed").mkdir()
        (root / ".git" / "packed-refs").write_bytes(
            (
                "# pack-refs with: peeled fully-peeled sorted\n"
                f"{oid_old} refs/tags/grp1-closed\n"
                f"{oid_ok} refs/tags/grp2-closed\n"
                f"{oid_ok} refs/tags/grp3-closed\n"
                f"{oid_ok} refs/tags/grp4-closed\n"
                f"{oid_p5} refs/tags/grp5-closed\n"
                f"^{oid_peel}\n"
                f"{oid_p8} refs/tags/grp8-closed\n"
                f"{oid_p8} refs/tags/grp8-closed\n"
                f"{oid_old} refs/tags/wo9-closed\n"
                f"{oid_p9} refs/tags/wo9-closed-2\n"
            ).encode("utf-8-sig")
        )
        pid = board.live_runs.live_runs_path(root).parent.name
        closures = self.top / "packed_closures.toml"
        closures.write_text(
            f'["{pid}"]\n'
            f'WO-1 = ["grp1-closed", "{oid_new}", {t_close}]\n'
            f'WO-1B = ["grp1-closed", "{oid_old}", {t_close}]\n'
            f'WO-2 = ["grp2-closed", "{oid_ok}", {t_close}]\n'
            f'WO-3 = ["grp3-closed", "{oid_ok}", {t_close}]\n'
            f'WO-4 = ["grp4-closed", "{oid_ok}", {t_close}]\n'
            f'WO-5 = ["grp5-closed", "{oid_p5}", {t_close}]\n'
            f'WO-6 = ["grp5-closed", "{oid_p5}", {t_close}]\n'
            f'WO-7 = ["grp5-closed", "{oid_peel}", {t_close}]\n'
            f'WO-8 = ["grp8-closed", "{oid_p8}", {t_close}]\n'
            f'WO-9 = ["wo9-closed-2", "{oid_p9}", {t_close}]\n',
            encoding="utf-8",
        )
        runs = [
            start("r1", 400, wo="WO-1"), end("r1", 390, "ok"),
            start("r1b", 400, wo="WO-1B"), end("r1b", 390, "ok"),
            start("r2", 400, wo="WO-2"), end("r2", 390, "ok"),
            start("r3", 400, wo="WO-3"), end("r3", 390, "ok"),
            start("r4", 400, wo="WO-4"), end("r4", 390, "ok"),
            start("r5", 400, wo="WO-5"), end("r5", 390, "ok"),
            start("r6", 400, wo="WO-6"), end("r6", 390, "ok"),
            start("r7", 400, wo="WO-7"), end("r7", 390, "ok"),
            start("r8", 400, wo="WO-8"), end("r8", 390, "ok"),
            start("r9", 100, wo="WO-9"), end("r9", 90, "ok"),
        ]

        with (
            mock.patch.object(board, "_records", return_value=(runs, [], 0)),
            mock.patch.object(board, "_known_projects", return_value={}),
            mock.patch.dict(os.environ, {"HARNESS_BOARD_CLOSURES": str(closures)}),
            mock.patch.object(board_items, "_read_packed_tag_oids", wraps=board_items._read_packed_tag_oids) as read_packed,
        ):
            got = board.read_state(root, NOW)
        self.assertEqual(read_packed.call_count, 1)
        self.assertEqual((item(got, "WO-1")["state"], item(got, "WO-1")["done_at"]), ("done", iso_close))
        self.assertEqual(item(got, "WO-1B")["state"], "idle")
        # 잘못된 loose 가 있으면 packed 로 우회하지 않는다
        for wo in ("WO-2", "WO-3", "WO-4", "WO-7", "WO-8"):
            self.assertEqual(item(got, wo)["state"], "idle", wo)
        # packed-refs 로 함께 닫힌 둘은 모두 done
        for wo in ("WO-5", "WO-6"):
            self.assertEqual((item(got, wo)["state"], item(got, wo)["done_at"]), ("done", iso_close), wo)
        # 기본 packed 태그(None)보다 구체적인 정정 태그 시각이 적용되어 후속 재시작이 유지된다
        self.assertEqual((item(got, "WO-9")["state"], item(got, "WO-9")["done_at"]), ("idle", None))

    def test_closure_rejects_bad_inputs_paths_other_projects_and_symlinks(self) -> None:
        root = self.top / "repo_bad"
        tags = root / ".git" / "refs" / "tags"
        tags.mkdir(parents=True)
        oid_a, oid_b = "a" * 40, "b" * 40
        t_ok = int((NOW - timedelta(seconds=200)).timestamp())
        t_future = int(NOW.timestamp()) + 10
        (tags / "wo1-closed").write_text(f"{oid_a}\n", encoding="utf-8")
        os.utime(tags / "wo1-closed", (t_ok - 400, t_ok - 400))
        (root / ".git" / "packed-refs").write_text(f"{oid_b} refs/tags/wo9-closed\n", encoding="utf-8")

        pid = board.live_runs.live_runs_path(root).parent.name
        runs = [start("r1", 400, wo="WO-1"), end("r1", 390, "ok"), start("r2", 400, wo="WO-2"), end("r2", 390, "ok")]
        closures = self.top / "bad_closures.toml"

        bad_docs = [
            "[broken",
            f'"{pid}" = 123\n',
            f'["other-{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = "wo1-closed"\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}"]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", {t_ok}, 1]\n',
            f'["{pid}"]\nWO-1 = ["wo1", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["wo1-open", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed-x", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["-closed", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["../wo1-closed", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["sub/wo1-closed", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["sub\\\\wo1-closed", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["wo1:closed", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed\\n", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["WO1-closed", "{oid_a}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{"A" * 40}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{"a" * 39}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{"g" * 40}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_b}", {t_ok}]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", true]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", false]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", 0]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", -5]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", 12.5]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", "{t_ok}"]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", {t_future}]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", {2 ** 50}]\n',
            f'["{pid}"]\nWO-1 = ["wo1-closed", "{oid_a}", {t_ok}]\n' + ("# " + "x" * 100 + "\n") * 700,
        ]
        with mock.patch.object(board, "_records", return_value=(runs, [], 0)), mock.patch.object(board, "_known_projects", return_value={}):
            for doc in bad_docs:
                closures.write_text(doc, encoding="utf-8")
                with mock.patch.dict(os.environ, {"HARNESS_BOARD_CLOSURES": str(closures)}):
                    self.assertEqual(item(board.read_state(root, NOW), "WO-1")["state"], "idle", doc[:80])

            # 상대 경로 · 미존재 · 디렉터리 경로 거부
            closures.write_text(f'["{pid}"]\nWO-2 = ["wo9-closed", "{oid_b}", {t_ok}]\n', encoding="utf-8")
            with mock.patch.dict(os.environ, {"HARNESS_BOARD_CLOSURES": str(closures)}):
                self.assertEqual(item(board.read_state(root, NOW), "WO-2")["state"], "done")
            for bad_env in ("bad_closures.toml", str(self.top / "missing.toml"), str(self.top)):
                with mock.patch.dict(os.environ, {"HARNESS_BOARD_CLOSURES": bad_env}):
                    self.assertEqual(item(board.read_state(root, NOW), "WO-2")["state"], "idle", bad_env)

            # 심볼릭 링크 · Windows junction 거부 (loose 심볼릭 링크 시 packed 우회 금지 포함)
            real_lstat = Path.lstat
            link_stat = os.stat_result((stat.S_IFLNK | 0o777, 0, 0, 1, 0, 0, 0, 0, 0, 0))
            junction_stat = types.SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755,
                st_size=0,
                st_reparse_tag=getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
            )
            for link_name in ("wo9-closed", "packed-refs", "tags"):
                def fake_lstat(p: Path, target: str = link_name) -> os.stat_result:
                    return link_stat if p.name == target else real_lstat(p)

                with mock.patch.object(Path, "lstat", fake_lstat), mock.patch.dict(os.environ, {"HARNESS_BOARD_CLOSURES": str(closures)}):
                    self.assertEqual(item(board.read_state(root, NOW), "WO-2")["state"], "idle", link_name)

            for dir_name in (".git", "refs", "tags"):
                def fake_junction_lstat(p: Path, target: str = dir_name) -> object:
                    return junction_stat if p.name == target else real_lstat(p)

                with mock.patch.object(Path, "lstat", fake_junction_lstat), mock.patch.dict(os.environ, {"HARNESS_BOARD_CLOSURES": str(closures)}):
                    self.assertEqual(board_items._dir_status(tags if dir_name == "tags" else (root / ".git" / "refs" if dir_name == "refs" else root / ".git")), "bad", dir_name)
                    self.assertEqual(item(board.read_state(root, NOW), "WO-2")["state"], "idle", dir_name)

            if hasattr(Path, "is_junction"):
                real_is_junction = Path.is_junction
                with mock.patch.object(Path, "is_junction", lambda p: p.name == "tags" or real_is_junction(p)), mock.patch.dict(os.environ, {"HARNESS_BOARD_CLOSURES": str(closures)}):
                    self.assertEqual(board_items._dir_status(tags), "bad")
                    self.assertEqual(item(board.read_state(root, NOW), "WO-2")["state"], "idle")

            # OS 가 허용하면 실제 심볼릭 링크도 검증
            link_path = tags / "wo9-closed"
            outside = self.top / "outside_ref"
            outside.write_text(f"{oid_b}\n", encoding="utf-8")
            try:
                os.symlink(outside, link_path)
            except OSError:
                pass
            else:
                with mock.patch.dict(os.environ, {"HARNESS_BOARD_CLOSURES": str(closures)}):
                    self.assertEqual(item(board.read_state(root, NOW), "WO-2")["state"], "idle")

    def test_tier2_reflog_merge_closes_wo_with_exact_utc_timestamp(self) -> None:
        root = self.top / "repo_tier2_reflog"
        log_path = root / ".git" / "logs" / "refs" / "heads" / "main"
        log_path.parent.mkdir(parents=True)
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        o1, o2, o3, o4 = "1" * 40, "2" * 40, "3" * 40, "4" * 40
        t1, t2, t3, t4 = 1798390000, 1798391000, 1798392000, 1798395000
        log_path.write_text(
            f"{o1} {o2} KMS <t@example.com> {t1} +0900\tmerge wo/h285: Merge made by the 'ort' strategy.\n"
            f"{o2} {o3} KMS <t@example.com> {t2} +0900\tmerge wo/woh286: Merge made by the 'ort' strategy.\n"
            f"{o3} {o4} KMS <t@example.com> {t3} +0900\tcommit (merge): merge: accept WO-H287 doc check\n"
            f"{o4} {o1} KMS <t@example.com> {t4} +0900\tcommit (merge): Merge branch 'wo/h285' into main\n",
            encoding="utf-8",
        )
        got = board_items.read_closed(root, {"WO-H285", "WO-H286", "WO-H287", "WO-H2850", "WO-H28"})
        self.assertEqual(
            got,
            {
                "WO-H285": datetime.fromtimestamp(t4, timezone.utc),
                "WO-H286": datetime.fromtimestamp(t2, timezone.utc),
                "WO-H287": datetime.fromtimestamp(t3, timezone.utc),
            },
        )

    def test_tier2_decisions_md_closes_wo_and_respects_reflog_precedence(self) -> None:
        root = self.top / "repo_tier2_decisions"
        (root / "dev").mkdir(parents=True)
        (root / "dev" / "DECISIONS.md").write_text(
            "# 결정 기록\n\n"
            "## HD-198 단건 병합 (2026-12-28, WO-H285)\n\n"
            "| 항목 | 내용 |\n"
            "| 검토 | PASS, 로컬 main에 합쳤다(`15a670c`) |\n\n"
            "## HD-199 묶음 병합 (2026-12-27, 사용자 확인 · WO-H251 · H252)\n\n"
            "| 항목 | 내용 |\n"
            "| 검토 | main 에 합침(`abc1234`) |\n",
            encoding="utf-8",
        )
        got = board_items.read_closed(root, {"WO-H285", "WO-H251", "WO-H252", "WO-H253"})
        self.assertEqual(
            got,
            {
                "WO-H285": datetime(2026, 12, 28, tzinfo=timezone.utc),
                "WO-H251": datetime(2026, 12, 27, tzinfo=timezone.utc),
                "WO-H252": datetime(2026, 12, 27, tzinfo=timezone.utc),
            },
        )
        # reflog 이 먼저 있으면(더 이른 시각이어도) DECISIONS.md 날짜가 덮어쓰지 않는다
        log_path = root / ".git" / "logs" / "refs" / "heads" / "main"
        log_path.parent.mkdir(parents=True)
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        t_reflog = 1798300000
        log_path.write_text(
            f"{'a' * 40} {'b' * 40} KMS <t@example.com> {t_reflog} +0900\tmerge wo/h285: Merge made by the 'ort' strategy.\n",
            encoding="utf-8",
        )
        got_both = board_items.read_closed(root, {"WO-H285", "WO-H251"})
        self.assertEqual(
            got_both,
            {
                "WO-H285": datetime.fromtimestamp(t_reflog, timezone.utc),
                "WO-H251": datetime(2026, 12, 27, tzinfo=timezone.utc),
            },
        )

    def test_tier2_non_merge_revert_and_refusal_entries_stay_open(self) -> None:
        root = self.top / "repo_tier2_open"
        log_path = root / ".git" / "logs" / "refs" / "heads" / "main"
        log_path.parent.mkdir(parents=True)
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        o1, o2 = "1" * 40, "2" * 40
        t = 1798390000
        log_path.write_text(
            f"{o1} {o2} KMS <t@example.com> {t} +0900\tcommit: feat(WO-H301): regular commit\n"
            f"{o1} {o2} KMS <t@example.com> {t} +0900\tmerge wo/h302: Fast-forward\n"
            f"{o1} {o2} KMS <t@example.com> {t} +0900\tmerge wo/h303: Merge made by the 'ort' strategy. revert\n"
            f"{o1} {o2} KMS <t@example.com> {t} +0900\tcommit (merge): Revert \"WO-H304\"\n"
            f"{o1} {o2} KMS <t@example.com> {t} +0900\tcommit (merge): WO-H305 미병합\n"
            f"{o1} {o2} KMS <t@example.com> {t} +0900\tcommit (merge): WO-H306 합치지 않음\n",
            encoding="utf-8",
        )
        (root / "dev").mkdir(parents=True)
        (root / "dev" / "DECISIONS.md").write_text(
            "## HD-201 제안만 (2026-12-28, WO-H311)\n\n"
            "| 검토 | 사용자 결정 대기 |\n\n"
            "## HD-202 거부 (2026-12-28, WO-H312)\n\n"
            "| 결정 | 합치지 않음 (로컬 main에 합쳤다 아님) |\n\n"
            "## HD-203 미병합 (2026-12-28, WO-H313)\n\n"
            "| 검토 | main에 합침 대상이나 미병합 유지 |\n\n"
            "## HD-204 병합안함 (2026-12-28, WO-H314)\n\n"
            "| 결정 | 병합하지 않음 (합쳤다 취소) |\n",
            encoding="utf-8",
        )
        wos = {f"WO-H30{i}" for i in range(1, 7)} | {f"WO-H31{i}" for i in range(1, 5)}
        self.assertEqual(board_items.read_closed(root, wos), {})

        # 안전하지 않은 HEAD ref 경로는 무시한다
        (root / ".git" / "HEAD").write_text("ref: refs/heads/../../escape\n", encoding="utf-8")
        self.assertEqual(board_items.read_closed(root, {"WO-H301"}), {})

    def test_tier1_tag_wins_over_tier2_timestamp(self) -> None:
        root = self.top / "repo_tier1_wins"
        tags = root / ".git" / "refs" / "tags"
        tags.mkdir(parents=True)
        t_tag = 1798380000
        t_reflog = 1798395000
        tag_file = tags / "woh401-closed"
        tag_file.write_text("a" * 40 + "\n", encoding="utf-8")
        os.utime(tag_file, (t_tag, t_tag))
        (root / ".git" / "packed-refs").write_text(f"{'b' * 40} refs/tags/woh402-closed\n", encoding="utf-8")
        log_path = root / ".git" / "logs" / "refs" / "heads" / "main"
        log_path.parent.mkdir(parents=True)
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        log_path.write_text(
            f"{'1' * 40} {'2' * 40} KMS <t@example.com> {t_reflog} +0900\tmerge wo/h401: Merge made by the 'ort' strategy.\n"
            f"{'2' * 40} {'3' * 40} KMS <t@example.com> {t_reflog} +0900\tmerge wo/h402: Merge made by the 'ort' strategy.\n",
            encoding="utf-8",
        )
        (root / "dev").mkdir(parents=True)
        (root / "dev" / "DECISIONS.md").write_text(
            "## HD-210 완료 (2026-12-28, WO-H401 · H402)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`deadbee`) |\n",
            encoding="utf-8",
        )
        got = board_items.read_closed(root, {"WO-H401", "WO-H402"})
        self.assertEqual(
            got,
            {
                "WO-H401": datetime.fromtimestamp(t_tag, timezone.utc),
                "WO-H402": None,
            },
        )

    def test_tier2_reflog_revert_and_remerge_chronology(self) -> None:
        root = self.top / "repo_tier2_revert_chrono"
        log_path = root / ".git" / "logs" / "refs" / "heads" / "main"
        log_path.parent.mkdir(parents=True)
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        o1, o2, o3, o4 = "1" * 40, "2" * 40, "3" * 40, "4" * 40
        t1, t2, t3, t4 = 1798390000, 1798391000, 1798392000, 1798393000
        log_path.write_text(
            # merge -> revert (no re-merge): stays open
            f"{o1} {o2} KMS <t@example.com> {t1} +0900\tmerge wo/h510: Merge made by the 'ort' strategy.\n"
            f"{o2} {o3} KMS <t@example.com> {t2} +0900\tcommit: Revert \"Merge branch 'wo/h510' into main\"\n"
            # merge -> commit (merge): Revert (no re-merge): stays open
            f"{o3} {o4} KMS <t@example.com> {t1} +0900\tmerge wo/h511: Merge made by the 'ort' strategy.\n"
            f"{o4} {o1} KMS <t@example.com> {t2} +0900\tcommit (merge): Revert \"WO-H511\"\n"
            # merge -> revert -> re-merge: closed at t3
            f"{o1} {o2} KMS <t@example.com> {t1} +0900\tmerge wo/h512: Merge made by the 'ort' strategy.\n"
            f"{o2} {o3} KMS <t@example.com> {t2} +0900\trevert: WO-H512\n"
            f"{o3} {o4} KMS <t@example.com> {t3} +0900\tmerge wo/h512: Merge made by the 'ort' strategy.\n"
            # benign REVERT_HEAD / reverted identifier does NOT suppress a valid merge
            f"{o4} {o1} KMS <t@example.com> {t4} +0900\tmerge wo/h513: Merge made by the 'ort' strategy. (REVERT_HEAD check)\n",
            encoding="utf-8",
        )
        got = board_items.read_closed(root, {"WO-H510", "WO-H511", "WO-H512", "WO-H513"})
        self.assertEqual(
            got,
            {
                "WO-H512": datetime.fromtimestamp(t3, timezone.utc),
                "WO-H513": datetime.fromtimestamp(t4, timezone.utc),
            },
        )
        # Same-day DECISIONS.md merge entry does NOT revive a WO reverted in reflog
        (root / "dev").mkdir(parents=True)
        rev_day = datetime.fromtimestamp(t2, timezone.utc).strftime("%Y-%m-%d")
        (root / "dev" / "DECISIONS.md").write_text(
            f"## HD-240 구기록 ({rev_day}, WO-H510)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`deadbee`) |\n",
            encoding="utf-8",
        )
        self.assertNotIn("WO-H510", board_items.read_closed(root, {"WO-H510"}))

    def test_tier2_reflog_branch_and_xref_scoping(self) -> None:
        root = self.top / "repo_tier2_scoping"
        log_path = root / ".git" / "logs" / "refs" / "heads" / "main"
        log_path.parent.mkdir(parents=True)
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        o1, o2, o3, o4 = "1" * 40, "2" * 40, "3" * 40, "4" * 40
        t1, t2, t3 = 1798390000, 1798391000, 1798392000
        log_path.write_text(
            f"{o1} {o2} KMS <t@example.com> {t1} +0900\tmerge wo/h310: Merge made by the 'ort' strategy. (후속 WO-H311)\n"
            f"{o2} {o3} KMS <t@example.com> {t2} +0900\tcommit (merge): Merge branch 'wo/h312' into main (ref WO-H313)\n"
            f"{o3} {o4} KMS <t@example.com> {t3} +0900\tcommit (merge): accept WO-H314 (참고: WO-H315) (선행 WO-H316) (see WO-H317)\n",
            encoding="utf-8",
        )
        got = board_items.read_closed(
            root,
            {f"WO-H31{i}" for i in range(0, 8)},
        )
        self.assertEqual(
            got,
            {
                "WO-H310": datetime.fromtimestamp(t1, timezone.utc),
                "WO-H312": datetime.fromtimestamp(t2, timezone.utc),
                "WO-H314": datetime.fromtimestamp(t3, timezone.utc),
            },
        )

    def test_tier2_decisions_prose_vs_refusal_and_per_wo_exclusion(self) -> None:
        root = self.top / "repo_tier2_dec_ctx"
        (root / "dev").mkdir(parents=True)
        (root / "dev" / "DECISIONS.md").write_text(
            "## HD-241 본문 문맥 정상 병합 (2026-12-29, WO-H500)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`abc1234`), 미병합 실험 5곳 유지 · REVERT_HEAD 언급 |\n\n"
            "## HD-242 부분 보류 (2026-12-29, WO-H501 · H502)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`def5678`). WO-H502 보류 |\n\n"
            "## HD-243 부분 합치지 않음 (2026-12-29, WO-H503 · H504)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`1112223`). WO-H504 합치지 않음 |\n\n"
            "## HD-244 부분 미병합 (2026-12-29, WO-H505 · H506)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`4445556`). WO-H506 미병합 |\n\n"
            "## HD-245 부분 제외 (2026-12-29, WO-H507 · H508)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`7778889`). WO-H508 제외 |\n\n"
            "## HD-246 병합 취소 (2026-12-29, WO-H509)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`9990001`) 이후 병합 취소 |\n\n"
            "## HD-247 미병합 상태 (2026-12-29, WO-H510)\n\n"
            "| 검토 | 로컬 main에 합쳤다 대상이나 미병합 상태 |\n",
            encoding="utf-8",
        )
        wos = {f"WO-H5{i:02d}" for i in range(0, 11)}
        got = board_items.read_closed(root, wos)
        expected_dt = datetime(2026, 12, 29, tzinfo=timezone.utc)
        self.assertEqual(
            got,
            {
                "WO-H500": expected_dt,
                "WO-H501": expected_dt,
                "WO-H503": expected_dt,
                "WO-H505": expected_dt,
                "WO-H507": expected_dt,
            },
        )

    def test_tier1_tag_wins_over_reverted_tier2(self) -> None:
        root = self.top / "repo_tier1_over_rev"
        tags = root / ".git" / "refs" / "tags"
        tags.mkdir(parents=True)
        t_tag = 1798380000
        t_merge = 1798390000
        t_revert = 1798395000
        tag_file = tags / "woh520-closed"
        tag_file.write_text("a" * 40 + "\n", encoding="utf-8")
        os.utime(tag_file, (t_tag, t_tag))
        log_path = root / ".git" / "logs" / "refs" / "heads" / "main"
        log_path.parent.mkdir(parents=True)
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        log_path.write_text(
            f"{'1' * 40} {'2' * 40} KMS <t@example.com> {t_merge} +0900\tmerge wo/h520: Merge made by the 'ort' strategy.\n"
            f"{'2' * 40} {'3' * 40} KMS <t@example.com> {t_revert} +0900\tcommit: Revert \"Merge branch 'wo/h520' into main\"\n",
            encoding="utf-8",
        )
        got = board_items.read_closed(root, {"WO-H520"})
        self.assertEqual(got, {"WO-H520": datetime.fromtimestamp(t_tag, timezone.utc)})

    def test_r1_f1_to_f4_regressions(self) -> None:
        root = self.top / "repo_r1_fixes"
        log_path = root / ".git" / "logs" / "refs" / "heads" / "main"
        log_path.parent.mkdir(parents=True)
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        # F2: 2026-12-29 02:30:00+0900 (2026-12-28 17:30:00Z) revert vs DECISIONS.md (2026-12-29)
        t_merge_f2 = int(datetime(2026, 12, 29, 1, 0, tzinfo=timezone(timedelta(hours=9))).timestamp())
        t_rev_f2 = int(datetime(2026, 12, 29, 2, 30, tzinfo=timezone(timedelta(hours=9))).timestamp())
        # F3: parenthetical xref notes containing 미병합 / revert must not cancel valid merge of target branch
        t_f3 = int(datetime(2026, 12, 29, 10, 0, tzinfo=timezone(timedelta(hours=9))).timestamp())
        log_path.write_text(
            f"{'1' * 40} {'2' * 40} KMS <t@example.com> {t_merge_f2} +0900\tmerge wo/h602: Merge made by the 'ort' strategy.\n"
            f"{'2' * 40} {'3' * 40} KMS <t@example.com> {t_rev_f2} +0900\tcommit: Revert \"Merge branch 'wo/h602' into main\"\n"
            f"{'3' * 40} {'4' * 40} KMS <t@example.com> {t_f3} +0900\tcommit (merge): Merge branch 'wo/h603' into main (참고: WO-H604 미병합)\n"
            f"{'4' * 40} {'5' * 40} KMS <t@example.com> {t_f3} +0900\tcommit (merge): WO-H605 (후속: revert WO-H606)\n",
            encoding="utf-8",
        )
        (root / "dev").mkdir(parents=True)
        (root / "dev" / "DECISIONS.md").write_text(
            # F1: shorthand H601 excluded right in heading paren
            "## HD-250 축약 보류 (2026-12-29, WO-H600 · H601 보류)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`abc0001`) |\n\n"
            # F2: same KST calendar date as revert must stay open
            "## HD-251 한국시간 되돌림 (2026-12-29, WO-H602)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`abc0002`) |\n\n"
            # F4: per-WO benign worktree prose must NOT exclude H607
            "## HD-252 실험 정리 문맥 (2026-12-29, WO-H607)\n\n"
            "| 검토 | 로컬 main에 합쳤다(`abc0003`). WO-H607 미병합 실험 5곳 유지 |\n",
            encoding="utf-8",
        )
        wos = {f"WO-H60{i}" for i in range(0, 8)}
        got = board_items.read_closed(root, wos)
        self.assertEqual(
            got,
            {
                "WO-H600": datetime(2026, 12, 29, tzinfo=timezone.utc),
                "WO-H603": datetime.fromtimestamp(t_f3, timezone.utc),
                "WO-H605": datetime.fromtimestamp(t_f3, timezone.utc),
                "WO-H607": datetime(2026, 12, 29, tzinfo=timezone.utc),
            },
        )

    def test_r2_f6_f7_xref_boundaries_and_order(self) -> None:
        root = self.top / "repo_r2_fixes"
        log_path = root / ".git" / "logs" / "refs" / "heads" / "main"
        log_path.parent.mkdir(parents=True)
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        o = [f"{i % 10}" * 40 for i in range(1, 12)]
        t_base = int(datetime(2026, 12, 29, 12, 0, tzinfo=timezone(timedelta(hours=9))).timestamp())
        t_rev = t_base + 60
        log_path.write_text(
            # F6: Merge branch inside xref must NOT override real target WO
            f"{o[0]} {o[1]} KMS <t@example.com> {t_base} +0900\tcommit (merge): WO-H605 (참고: Merge branch 'wo/h606' into main)\n"
            f"{o[1]} {o[2]} KMS <t@example.com> {t_base} +0900\tcommit (merge): (참고: Merge branch 'wo/h608' into main) Merge branch 'wo/h607' into main\n"
            # F7: nested parens inside xref
            f"{o[2]} {o[3]} KMS <t@example.com> {t_base} +0900\tcommit (merge): WO-H609 (참고: WO-H610 (보류), WO-H611)\n"
            # F7: unclosed paren fails closed through end of line
            f"{o[3]} {o[4]} KMS <t@example.com> {t_base} +0900\tcommit (merge): WO-H612 (참고: WO-H613\n"
            f"{o[4]} {o[5]} KMS <t@example.com> {t_base} +0900\tcommit (merge): WO-H614 (참고: WO-H615 (보류), WO-H616\n"
            # F7 guard: skip keyword outside parens still skips entry
            f"{o[5]} {o[6]} KMS <t@example.com> {t_base} +0900\tcommit (merge): WO-H617 (참고: WO-H618) 미병합\n"
            # F7 guard: revert referencing Merge branch in xref reverts only the real target
            f"{o[6]} {o[7]} KMS <t@example.com> {t_base} +0900\tmerge wo/h619: Merge made by the 'ort' strategy.\n"
            f"{o[7]} {o[8]} KMS <t@example.com> {t_base} +0900\tmerge wo/h620: Merge made by the 'ort' strategy.\n"
            f"{o[8]} {o[9]} KMS <t@example.com> {t_rev} +0900\tcommit: Revert \"WO-H619\" (참고: Merge branch 'wo/h620' into main)\n",
            encoding="utf-8",
        )
        wos = {f"WO-H{n}" for n in range(605, 621)}
        got = board_items.read_closed(root, wos)
        dt_base = datetime.fromtimestamp(t_base, timezone.utc)
        self.assertEqual(
            got,
            {
                "WO-H605": dt_base,
                "WO-H607": dt_base,
                "WO-H609": dt_base,
                "WO-H612": dt_base,
                "WO-H614": dt_base,
                "WO-H620": dt_base,
            },
        )


class Asks(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        home = Path(self._tmp.name)
        env = mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)})
        env.start()
        self.addCleanup(env.stop)
        self.file = home / ".claude/projects/p" / f"{SID}.jsonl"
        self.file.parent.mkdir(parents=True)
        self.file.write_text('{"type":"user","message":{"content":"안녕"}}\n', encoding="utf-8")

    def say(self, *parts: dict, **kw: object) -> str:
        return json.dumps({"timestamp": ts(60), "message": {"content": list(parts)}, **kw}, ensure_ascii=False) + "\n"

    def add(self, text: str) -> None:
        with self.file.open("a", encoding="utf-8") as fh:
            fh.write(text)

    def ask(self, uid: str, *questions: str, **kw: object) -> str:
        return self.say({"type": "tool_use", "name": "AskUserQuestion", "id": uid, "input": {"questions": [{"question": q} for q in questions]}}, **kw)

    def reply(self, uid: str, **kw: object) -> str:
        return self.say({"type": "tool_result", "tool_use_id": uid, "content": "비밀 답", **kw})

    def test_question_shows_until_answered(self) -> None:
        self.add(self.ask("q1", "합쳐도\n될까요?", "둘째?"))
        got = board_items.read_asks(SID)
        assert got is not None
        self.assertEqual((got["open"], got["first"], got["answers"]), (2, "합쳐도 될까요?", 0))
        self.add(self.reply("q1") + self.reply("q1"))  # 같은 답이 두 번 적히기도 한다
        got = board_items.read_asks(SID)
        assert got is not None
        self.assertEqual((got["open"], got["first"], got["answers"], got["decisions"]), (0, None, 1, 2))
        self.assertNotIn("비밀", json.dumps(got, ensure_ascii=False))

    def test_half_written_line_is_read_later(self) -> None:
        line = self.ask("q1", "될까요?")
        self.add(line[:40])
        self.assertEqual((board_items.read_asks(SID) or {})["open"], 0)
        self.add(line[40:])
        self.assertEqual((board_items.read_asks(SID) or {})["open"], 1)

    def test_trouble_while_reading_never_counts_twice(self) -> None:
        self.add(self.ask("q1", "될까요?") + self.reply("q1") + "x" * 300 + "\n")
        real = board_items._Asks.take
        seen: list[bytes] = []

        def once(me: board_items._Asks, line: bytes) -> None:
            if line.startswith(b"x") and not seen:
                seen.append(line)
                raise OSError("읽다가 끊김")
            real(me, line)

        with mock.patch.object(board_items, "_CHUNK", 120), mock.patch.object(board_items._Asks, "take", once):
            self.assertIsNone(board_items.read_asks(SID))
            self.assertEqual((board_items.read_asks(SID) or {})["answers"], 1)

    def test_a_record_we_cannot_read_is_unknown_not_zero(self) -> None:
        self.file.write_text('{"kind":"다른 모양"}\n' * 3, encoding="utf-8")
        self.assertIsNone(board_items.read_asks(SID))

    def test_cancelled_helper_and_strange_lines(self) -> None:
        self.add(self.ask("s", "작업자의 질문?", isSidechain=True) + '{"AskUserQuestion" 깨진 줄\n' + '["AskUserQuestion"]\n' + '{"message":{"content":["AskUserQuestion"]}}\n'
                 + self.ask("q1", "될까요?") + self.reply("q1", is_error=True))
        got = board_items.read_asks(SID)
        assert got is not None
        self.assertEqual((got["open"], got["answers"]), (0, 0))

    def test_partly_read_sessions_do_not_give_a_total(self) -> None:
        self.add(self.ask("q1", "될까요?"))
        other = "0" * 8 + SID[8:]
        runs = [{"run": k, "ts": ts(50)} for k in ("a", "b")]
        mine = {"a": {"tool": "claude", "id": SID}, "b": {"tool": "claude", "id": other}}
        got = board._asks("", {SID, other}, runs, mine, NOW)
        assert got is not None
        self.assertEqual((got["open"], got["answers"]), (1, None))
        got = board._asks(SID, {SID}, runs, mine, NOW)
        assert got is not None
        self.assertEqual(got["answers"], 0)

    def test_unknown_session(self) -> None:
        self.assertIsNone(board_items.read_asks("없는-세션"))

    def test_board_state_domain_layer_is_env_free(self) -> None:
        import ast

        src = (ROOT / "board" / "board_state.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        forbidden = {"os", "http", "sqlite3", "subprocess", "tempfile", "live_runs", "board_agy", "board_ports", "board_quota"}
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top in forbidden:
                        found.add(top)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                if top in forbidden:
                    found.add(top)
        self.assertEqual(found, set(), f"board_state.py imported env/IO modules: {sorted(found)}")

    def test_historical_closed_todo_only_wo_resolves_to_done(self) -> None:
        wait_before = [{"kind": "human_wait_start", "wo": "WO-13", "stage": "H3", "ts": ts(300)}]
        closed_after = {"WO-13": NOW - timedelta(seconds=100)}
        got = state([], events=wait_before, closed=closed_after)
        it = item(got, "WO-13")
        self.assertEqual((it["state"], it["active"]), ("done", False))
        self.assertIsNotNone(it["done_at"])
        self.assertEqual(got["todo"], [])
        self.assertEqual(got["human"]["wo"], "")

        # A wait opened AFTER the verified close timestamp must stay waiting
        wait_after = [{"kind": "human_wait_start", "wo": "WO-13", "stage": "H3", "ts": ts(50)}]
        got_open = state([], events=wait_after, closed=closed_after)
        self.assertEqual((item(got_open, "WO-13")["state"], item(got_open, "WO-13")["active"]), ("waiting", True))
        self.assertEqual(len(got_open["todo"]), 1)

        # Unverified closure timestamp (None) must stay waiting
        got_none = state([], events=wait_before, closed={"WO-13": None})
        self.assertEqual((item(got_none, "WO-13")["state"], item(got_none, "WO-13")["active"]), ("waiting", True))
        self.assertEqual(len(got_none["todo"]), 1)

        # Unreadable runs.jsonl must NOT treat missing runs as zero-run historical WO
        got_unread = board.build_state([], wait_before, NOW, alive=lambda *_: False, closed=closed_after, runs_readable=False)
        self.assertEqual((item(got_unread, "WO-13")["state"], item(got_unread, "WO-13")["active"]), ("waiting", True))
        self.assertEqual(len(got_unread["todo"]), 1)

        # Missing or corrupt wait timestamp must stay waiting (not _MIN <= tag)
        for bad_ts in ("", "not-a-date", None):
            ev = [{"kind": "human_wait_start", "wo": "WO-13", "stage": "H3", "ts": bad_ts}]
            got_bad = state([], events=ev, closed=closed_after)
            self.assertEqual((item(got_bad, "WO-13")["state"], item(got_bad, "WO-13")["active"]), ("waiting", True))
            self.assertEqual(len(got_bad["todo"]), 1)

        # Old wait (9 days ago) opened AFTER an older closure tag (10 days ago) must stay in todo and NOT close
        old_wait_after = [{"kind": "human_wait_start", "wo": "WO-13", "stage": "H3", "ts": (NOW - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%SZ")}]
        got_old = state([], events=old_wait_after, closed={"WO-13": NOW - timedelta(days=10)})
        self.assertNotEqual(item(got_old, "WO-13")["state"], "done")
        self.assertEqual(len(got_old["todo"]), 1)
        got_old_none = state([], events=old_wait_after, closed={"WO-13": None})
        self.assertNotEqual(item(got_old_none, "WO-13")["state"], "done")
        self.assertEqual(len(got_old_none["todo"]), 1)

    def test_read_state_survives_adapter_failures(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "resilient_proj"
            root.mkdir(parents=True, exist_ok=True)
            with (
                mock.patch.object(board.board_agy, "augment_project", side_effect=RuntimeError("db locked")),
                mock.patch.object(board.board_items, "worktrees", side_effect=OSError("gone")),
            ):
                got = board.read_state(root, NOW)
        self.assertEqual(got["schema"], 1)
        self.assertIn("items", got)

    def test_read_state_project_summary_matches_filtered_todo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj_hist"
            (root / "reports").mkdir(parents=True)
            wait_ts = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            (root / "reports" / "events.jsonl").write_text(
                json.dumps({"kind": "human_wait_start", "wo": "WO-13", "stage": "H3", "ts": wait_ts}) + "\n",
                encoding="utf-8",
            )
            fake_runs = root / "runs.jsonl"
            fake_runs.write_text("", encoding="utf-8")
            close_dt = NOW - timedelta(hours=12)
            with (
                mock.patch.object(board.live_runs, "live_runs_path", return_value=fake_runs),
                mock.patch.object(board, "_known_projects", return_value={fake_runs.parent.name: (NOW.timestamp(), root)}),
                mock.patch.object(board.board_items, "read_closed", return_value={"WO-13": close_dt}),
                mock.patch.object(board.board_agy, "augment_project", return_value=([], {}, {}, {})),
            ):
                got = board.read_state(root, NOW)
            self.assertEqual(got["todo"], [])
            me = next(p for p in got["projects"] if p["name"] == "proj_hist")
            self.assertEqual(me["todo"], 0)

    def test_skipped_lines_disables_unrun_wait_closure(self) -> None:
        wait_before = [{"kind": "human_wait_start", "wo": "WO-13", "stage": "H3", "ts": ts(300)}]
        closed_after = {"WO-13": NOW - timedelta(seconds=100)}
        got = board.build_state([], wait_before, NOW, alive=lambda *_: False, skipped_lines=1, closed=closed_after)
        self.assertEqual((item(got, "WO-13")["state"], item(got, "WO-13")["active"]), ("waiting", True))
        self.assertEqual(len(got["todo"]), 1)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj_corrupt"
            (root / "reports").mkdir(parents=True)
            wait_ts = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            (root / "reports" / "events.jsonl").write_text(
                json.dumps({"kind": "human_wait_start", "wo": "WO-13", "stage": "H3", "ts": wait_ts}) + "\n",
                encoding="utf-8",
            )
            fake_runs = root / "runs.jsonl"
            fake_runs.write_text("not-json\n", encoding="utf-8")
            with (
                mock.patch.object(board.live_runs, "live_runs_path", return_value=fake_runs),
                mock.patch.object(board, "_known_projects", return_value={fake_runs.parent.name: (NOW.timestamp(), root)}),
                mock.patch.object(board.board_items, "read_closed", return_value={"WO-13": NOW - timedelta(hours=12)}),
                mock.patch.object(board.board_agy, "augment_project", side_effect=lambda _b, r, _n: (r, {}, {}, {})),
            ):
                got_r = board.read_state(root, NOW)
            self.assertEqual(got_r["skipped_lines"], 1)
            self.assertEqual(item(got_r, "WO-13")["state"], "waiting")
            self.assertEqual(len(got_r["todo"]), 1)
            me = next(p for p in got_r["projects"] if p["name"] == "proj_corrupt")
            self.assertEqual(me["todo"], 1)

        # Corrupted run key ("rum"), invalid UTF-8 byte in "wo", renamed "wo" key ("wp"), invalid UTF-8 byte in "wo" key, or orphan "end" without matching "start"
        wait_ts = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        run_ts = (NOW - timedelta(hours=18)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertTrue(board.board_state.is_runs_complete([{"ev": "start", "run": "r1", "wo": None}, {"ev": "end", "run": "r1"}]))
        self.assertFalse(board.board_state.is_runs_complete([{"ev": "end", "run": "r_orphan"}]))
        bad_payloads = [
            json.dumps({"v": 1, "ev": "start", "rum": "r1", "wo": "WO-13", "ts": run_ts}).encode("utf-8") + b"\n",
            b'{"v":1,"ev":"start","run":"r1","wo":"WO-13\xff","ts":"' + run_ts.encode("ascii") + b'"}\n',
            json.dumps({"v": 1, "ev": "start", "run": "r1", "wp": "WO-13", "ts": run_ts}).encode("utf-8") + b"\n",
            b'{"v":1,"ev":"start","run":"r1","wo\xff":"WO-13","ts":"' + run_ts.encode("ascii") + b'"}\n',
            json.dumps({"v": 1, "ev": "end", "run": "r_orphan", "ts": run_ts, "status": "ok"}).encode("utf-8") + b"\n",
        ]
        for idx, raw_runs in enumerate(bad_payloads):
            with self.subTest(bad_run=idx), tempfile.TemporaryDirectory() as td:
                root = Path(td) / "proj_bad_rec"
                (root / "reports").mkdir(parents=True)
                (root / "reports" / "events.jsonl").write_text(
                    json.dumps({"kind": "human_wait_start", "wo": "WO-13", "stage": "H3", "ts": wait_ts}) + "\n",
                    encoding="utf-8",
                )
                fake_runs = root / "runs.jsonl"
                fake_runs.write_bytes(raw_runs)
                with (
                    mock.patch.object(board.live_runs, "live_runs_path", return_value=fake_runs),
                    mock.patch.object(board, "_known_projects", return_value={fake_runs.parent.name: (NOW.timestamp(), root)}),
                    mock.patch.object(board.board_items, "read_closed", return_value={"WO-13": NOW - timedelta(hours=12)}),
                    mock.patch.object(board.board_agy, "augment_project", side_effect=lambda _b, r, _n: (r, {}, {}, {})),
                ):
                    got_b = board.read_state(root, NOW)
                self.assertEqual(item(got_b, "WO-13")["state"], "waiting")
                self.assertEqual(len(got_b["todo"]), 1)
                me = next(p for p in got_b["projects"] if p["name"] == "proj_bad_rec")
                self.assertEqual(me["todo"], 1)

    def test_project_summary_todo_is_invariant_under_session_filter(self) -> None:
        sid_a = "11111111-1111-4111-8111-111111111111"
        sid_b = "22222222-2222-4222-8222-222222222222"
        wait_ts = (NOW - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        runs = [
            {**start("ra", 60, wo="WO-A"), "lead": {"tool": "claude", "id": sid_a}},
            end("ra", 50, "ok"),
            {**start("rb", 40, wo="WO-B"), "lead": {"tool": "claude", "id": sid_b}},
            end("rb", 30, "ok"),
        ]
        events = [{"kind": "human_wait_start", "wo": "WO-B", "stage": "H3", "ts": wait_ts}]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj_sess"
            (root / "reports").mkdir(parents=True)
            (root / "reports" / "events.jsonl").write_text(json.dumps(events[0]) + "\n", encoding="utf-8")
            fake_runs = root / "runs.jsonl"
            fake_runs.write_text("\n".join(json.dumps(r) for r in runs) + "\n", encoding="utf-8")
            with (
                mock.patch.object(board.live_runs, "live_runs_path", return_value=fake_runs),
                mock.patch.object(board, "_known_projects", return_value={fake_runs.parent.name: (NOW.timestamp(), root)}),
                mock.patch.object(board.board_items, "read_closed", return_value={}),
                mock.patch.object(board.board_agy, "augment_project", side_effect=lambda _b, r, _n: (r, {}, {}, {})),
            ):
                got = board.read_state(root, NOW, session=sid_a)
            self.assertEqual(got["todo"], [])
            me = next(p for p in got["projects"] if p["name"] == "proj_sess")
            self.assertEqual(me["todo"], 1)
            self.assertEqual(me["todo_last"], wait_ts)


if __name__ == "__main__":
    unittest.main(verbosity=1)
