"""하네스 자기 검사: WO-H251 작업 현황판의 기록 · 상태 계산 · 로컬 화면.

사용: python tests/selftest/check_h251_live_board_cases.py
"""

from __future__ import annotations

import http.client
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "harness"))
sys.path.insert(0, str(ROOT / "board"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import board  # noqa: E402
from harness_fixture import copy_harness_tree  # noqa: E402
import live_runs  # noqa: E402

NOW = datetime(2026, 12, 26, 3, 0, 0, tzinfo=timezone.utc)


_HOME = tempfile.TemporaryDirectory()


def setUpModule() -> None:
    for key in ("HARNESS_PARENT_RUN", "HARNESS_LIVE_ROOT", "HARNESS_LIVE_SCOPE", "HARNESS_LIVE_DISABLE", "HARNESS_LIVE_DIR"):
        os.environ.pop(key, None)
    os.environ["HOME"] = os.environ["USERPROFILE"] = _HOME.name  # 진짜 현황판 기록에 섞이지 않게


def tearDownModule() -> None:
    _HOME.cleanup()


def ts(sec_ago: int) -> str:
    return (NOW - timedelta(seconds=sec_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def start(run: str, ago: int, parent: str | None = None, **kw: object) -> dict:
    base = {"v": 1, "ev": "start", "run": run, "parent": parent, "ts": ts(ago), "tool": "t", "role": "implementer",
            "agent": "agy", "model": "gemini-4-neon-high", "wo": "WO-1", "round": 1, "task": "만드는 중", "pid": 11}
    return {**base, **kw}


def end(run: str, ago: int, status: str = "ok", **kw: object) -> dict:
    return {"v": 1, "ev": "end", "run": run, "ts": ts(ago), "status": status, "tokens": None, "note": None, **kw}


def state(runs: list, events: list | None = None, alive: bool = True) -> dict:
    return board.build_state(runs, events or [], NOW, alive=lambda pid, started: alive)


def git_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)


class Record(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        git_repo(self.root)
        self.file = live_runs.live_runs_path(self.root)

    def lines(self) -> list[dict]:
        return [json.loads(x) for x in self.file.read_text(encoding="utf-8").splitlines()]

    def test_nested_calls_keep_who_called_whom(self) -> None:
        a = live_runs.start_run(self.root, tool="d", role="implementer", agent="claude", env={})
        env = live_runs.child_env(a, {"X": "1"}, root=self.root, scope=self.root)
        b = live_runs.start_run(self.root, tool="d", role="research", agent="agy", env=env)
        live_runs.end_run(b, status="ok", tokens={"total": 5})
        got = self.lines()
        self.assertEqual([x["ev"] for x in got], ["start", "start", "end"])
        self.assertIsNone(got[0]["parent"])
        self.assertEqual(got[1]["parent"], a)
        self.assertNotEqual(a, b)

    def test_unknown_parent_value_is_not_written_down(self) -> None:
        live_runs.start_run(self.root, tool="d", role="x", env={"HARNESS_PARENT_RUN": "sk-secret-value"})
        self.assertNotIn("secret", self.file.read_text(encoding="utf-8"))

    def test_isolated_copy_joins_the_caller_but_other_projects_do_not(self) -> None:
        a = live_runs.start_run(self.root, tool="d", role="implementer", env={})
        with tempfile.TemporaryDirectory() as d:
            copy, other = Path(d) / "copy", Path(d) / "test-project"
            for x in (copy, other):
                x.mkdir()
                git_repo(x)
            env = live_runs.child_env(a, {}, root=self.root, scope=copy)
            b = live_runs.start_run(copy, tool="d", role="research", env=env)
            grand = live_runs.child_env(b, env, root=copy, scope=copy)
            live_runs.start_run(copy, tool="d", role="x", env=grand)
            live_runs.end_run(b, status="ok")
            live_runs.start_run(other, tool="d", role="gate", wo="FAKE", env=env)
            self.assertEqual([r["wo"] for r in board.read_state(other)["runs"]], ["FAKE"])
        self.assertEqual([(x["run"], x.get("parent")) for x in self.lines()][:2], [(a, None), (b, a)])
        self.assertEqual(self.lines()[2]["parent"], b)
        self.assertEqual((self.lines()[3]["run"], len(self.lines())), (b, 4))

    def test_record_file_swapped_for_a_link_is_not_written(self) -> None:
        ledger = self.root / "ledger.jsonl"
        for make in (os.link, os.symlink):
            ledger.write_text("{}\n", encoding="utf-8")
            run = live_runs.start_run(self.root, tool="d", role="x", env={})
            self.file.unlink()
            try:
                make(ledger, self.file)
            except OSError:
                continue  # 이 컴퓨터에서 만들 수 없는 링크
            live_runs.end_run(run, status="ok")
            self.assertEqual(ledger.read_text(encoding="utf-8"), "{}\n")
            self.file.unlink()

    def test_half_written_line_does_not_swallow_the_next_one(self) -> None:
        live_runs.start_run(self.root, tool="d", role="x", env={})
        with self.file.open("a", encoding="utf-8") as f:
            f.write('{"v":1,"ev":"st')
        b = live_runs.start_run(self.root, tool="d", role="x", env={})
        self.assertIn(b, [r["run"] for r in board.read_state(self.root)["runs"]])

    def test_child_env_does_not_change_the_original(self) -> None:
        a = live_runs.start_run(self.root, tool="d", role="x", env={})
        env = {"X": "1"}
        self.assertEqual(live_runs.child_env(a, env, root=self.root, scope=self.root)["HARNESS_PARENT_RUN"], a)
        self.assertEqual(env, {"X": "1"})

    def test_official_ledger_is_never_written(self) -> None:
        r = live_runs.start_run(self.root, tool="d", role="gate", env={})
        live_runs.end_run(r, status="fail")
        self.assertFalse((self.root / "reports").exists())
        seen = subprocess.run(["git", "status", "--porcelain", "--ignored"], cwd=self.root, capture_output=True, text=True, check=True).stdout
        self.assertEqual(seen, "")

    def test_unwritable_place_does_not_stop_the_work(self) -> None:
        self.file.parent.parent.mkdir(parents=True, exist_ok=True)
        self.file.parent.write_text("file, not a folder", encoding="utf-8")
        r = live_runs.start_run(self.root, tool="d", role="gate", env={})
        self.assertTrue(r)
        live_runs.end_run(r, status="ok")

    def test_long_multiline_task_is_shortened_to_one_line(self) -> None:
        live_runs.start_run(self.root, tool="d", role="x", task="가\n나 " + "다" * 500, env={})
        task = self.lines()[0]["task"]
        self.assertNotIn("\n", task)
        self.assertLessEqual(len(task), 120)

    def test_parallel_writers_do_not_break_lines(self) -> None:
        def work() -> None:
            for _ in range(20):
                live_runs.end_run(live_runs.start_run(self.root, tool="d", role="x", task="가" * 100, env={}), status="ok")
        ths = [threading.Thread(target=work) for _ in range(6)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertEqual(len(self.lines()), 240)


    def test_parallel_programs_do_not_lose_or_break_lines(self) -> None:
        code = (f"import sys; sys.path.insert(0, {str(ROOT / 'harness')!r}); import live_runs\n"
                f"for i in range(60): live_runs.end_run(live_runs.start_run({str(self.root)!r}, tool='d', role='x', task='가' * 90, env={{}}), status='ok')")
        ps = [subprocess.Popen([sys.executable, "-c", code]) for _ in range(6)]
        self.assertEqual([p.wait(60) for p in ps], [0] * 6)
        self.assertEqual(len(self.lines()), 720)

    def test_a_folder_without_git_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(live_runs.start_run(Path(d), tool="d", role="x", env={}))
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_disable_env_makes_live_runs_a_silent_noop(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            live_dir = Path(d) / "disabled_live"
            for flag in ("1", "true", "YES"):
                env = {"HARNESS_LIVE_DISABLE": flag, "HARNESS_LIVE_DIR": str(live_dir)}
                folder = live_runs.register(self.root, env=env)
                run = live_runs.start_run(self.root, tool="d", role="x", wo="WO-1", env=env)
                live_runs.end_run(run, status="ok", env=env)
                self.assertEqual(len(run), 16)
                self.assertEqual(folder.parent, live_dir)
                self.assertFalse(live_dir.exists())
            with mock.patch.dict(os.environ, {"HARNESS_LIVE_DISABLE": "1", "HARNESS_LIVE_DIR": str(live_dir)}):
                live_runs.register(self.root)
                run = live_runs.start_run(self.root, tool="d", role="x", wo="WO-1")
                live_runs.end_run(run, status="ok")
                self.assertFalse(live_dir.exists())

    def test_live_dir_env_overrides_storage_location(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            custom = Path(d) / "custom_live"
            env = {"HARNESS_LIVE_DIR": str(custom)}
            custom_file = live_runs.live_runs_path(self.root, env=env)
            self.assertEqual(custom_file.parent.parent, custom)
            self.assertNotEqual(custom_file, self.file)
            run = live_runs.start_run(self.root, tool="d", role="x", wo="WO-1", env=env)
            live_runs.end_run(run, status="ok")
            rows = [json.loads(ln) for ln in custom_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["ev"] for r in rows], ["start", "end"])
            self.assertTrue((custom_file.parent / "project.json").is_file())
            self.assertFalse(self.file.exists())
            with mock.patch.dict(os.environ, env):
                self.assertEqual(live_runs.live_runs_path(self.root), custom_file)

    def test_lead_recognizes_agy_session_env_vars(self) -> None:
        sid_codex = "11111111-1111-4111-8111-111111111111"
        sid_claude = "22222222-2222-4222-8222-222222222222"
        sid_agy = "33333333-3333-4333-8333-333333333333"
        sid_anti = "44444444-4444-4444-8444-444444444444"
        sid_sess = "55555555-5555-4555-8555-555555555555"
        self.assertEqual(live_runs._lead({"AGY_CONVERSATION_ID": sid_agy.upper()}), {"tool": "agy", "id": sid_agy})
        self.assertEqual(live_runs._lead({"ANTIGRAVITY_CONVERSATION_ID": sid_anti}), {"tool": "agy", "id": sid_anti})
        self.assertEqual(live_runs._lead({"AGY_SESSION_ID": sid_sess}), {"tool": "agy", "id": sid_sess})
        self.assertEqual(
            live_runs._lead({"CODEX_THREAD_ID": sid_codex, "CLAUDE_CODE_SESSION_ID": sid_claude, "AGY_CONVERSATION_ID": sid_agy}),
            {"tool": "codex", "id": sid_codex},
        )
        self.assertEqual(
            live_runs._lead({"CLAUDE_CODE_SESSION_ID": sid_claude, "AGY_CONVERSATION_ID": sid_agy}),
            {"tool": "claude", "id": sid_claude},
        )
        self.assertEqual(
            live_runs._lead({"AGY_CONVERSATION_ID": "not-a-uuid", "ANTIGRAVITY_CONVERSATION_ID": sid_anti}),
            {"tool": "agy", "id": sid_anti},
        )
        self.assertIsNone(live_runs._lead({"AGY_CONVERSATION_ID": "bad-id", "ANTIGRAVITY_CONVERSATION_ID": "../x"}))


class State(unittest.TestCase):
    def test_running_and_finished_time(self) -> None:
        s = {r["run"]: r for r in state([start("a", 100), start("b", 90, "a"), end("b", 30, tokens={"total": 7})])["runs"]}
        self.assertEqual((s["a"]["state"], s["a"]["seconds"]), ("running", 100))
        self.assertEqual((s["b"]["state"], s["b"]["seconds"], s["b"]["parent"]), ("ok", 60, "a"))

    def test_unknown_tokens_are_not_zero(self) -> None:
        self.assertIsNone(state([start("a", 9), end("a", 1)])["runs"][0]["tokens"])

    def test_dead_process_without_end_is_unknown_not_running(self) -> None:
        self.assertEqual(state([start("a", 9)], alive=False)["runs"][0]["state"], "unknown")

    def test_reused_process_number_is_not_the_same_work(self) -> None:
        me = live_runs.process_started(os.getpid())
        self.assertTrue(board.is_pid_alive(os.getpid(), me))
        if me is not None:
            self.assertFalse(board.is_pid_alive(os.getpid(), "1"))
        self.assertFalse(board.is_pid_alive(None))

    def test_finished_process_is_not_alive_even_before_cleanup(self) -> None:
        p = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
        born = live_runs.process_started(p.pid)
        self.assertTrue(board.is_pid_alive(p.pid, born))
        assert p.stdin is not None
        p.stdin.close()
        for _ in range(100):  # 거두기(wait) 전에도 끝난 것으로 봐야 한다
            if not board.is_pid_alive(p.pid, born):
                break
            time.sleep(0.05)
        self.assertFalse(board.is_pid_alive(p.pid, born))
        p.wait()

    def test_totals_are_for_this_work_and_unnumbered_failures_are_visible(self) -> None:
        runs = [start("old", 900, wo="WO-0", role="gate"), end("old", 890, "fail", tokens={"total": 5}),
                start("r", 60, role="reviewer"), end("r", 50, tokens={"total": 7}),
                start("g", 40, role="gate", wo=None, round=None), end("g", 30, "fail", note="FAIL")]
        s = state(runs)
        self.assertEqual((s["totals"]["caught"], s["totals"]["tokens"]), (1, 7))
        self.assertEqual([r["run"] for r in s["runs"]], ["old", "r", "g"])
        self.assertTrue(s["stage"]["later_without_wo"])
        self.assertEqual(state(runs[4:])["totals"]["caught"], 1)

    def test_unnumbered_child_belongs_to_its_caller(self) -> None:
        runs = [start("w1", 90, wo="WO-1"), start("r2", 60, role="reviewer", wo="WO-2"), end("r2", 50, note="PASS", tokens={"total": 7}),
                start("c1", 40, role="reviewer", wo=None, parent="w1"), end("c1", 30, "fail", note="REVISE", tokens={"total": 500})]
        s = state(runs)
        self.assertEqual({r["run"]: r["wo"] for r in s["runs"]}["c1"], "WO-1")
        self.assertEqual((s["stage"]["wo"], s["totals"]["tokens"], s["totals"]["caught"]), ("WO-1", 500, 1))
        s = state([*runs, start("r3", 20, role="reviewer", wo="WO-2")])
        self.assertEqual((s["stage"]["wo"], s["totals"]["tokens"], s["totals"]["caught"]), ("WO-2", 7, 0))

    def test_broken_tool_is_not_a_found_problem(self) -> None:
        for note, n in (("검토 도구 실패 (종료 1)", 0), (None, 0), ("REVISE", 1), ("FAIL", 1), ("BLOCK", 1)):
            s = state([start("r", 60, role="reviewer"), end("r", 50, "fail", note=note)])
            self.assertEqual((s["totals"]["caught"], s["stage"]["returns"]), (n, n), note)

    def test_answered_merge_stays_at_the_last_station(self) -> None:
        ev = [{"kind": "human_wait_start", "stage": "MERGE", "wo": "WO-1", "ts": ts(20)},
              {"kind": "human_wait_end", "stage": "MERGE", "wo": "WO-1", "ts": ts(10), "decisions": 1}]
        runs = [start("r", 60, role="reviewer"), end("r", 30)]
        self.assertEqual((state(runs, ev)["stage"]["current"], state(runs, ev)["stage"]["done"]), ("merge", True))
        again = state([*runs, start("i", 5)], ev)["stage"]
        self.assertEqual((again["current"], again["done"]), ("build", False))

    def test_unreadable_ledger_is_not_shown_as_nothing_to_do(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            git_repo(Path(d))
            (Path(d) / "reports" / "events.jsonl").mkdir(parents=True)
            self.assertEqual(board.read_state(Path(d))["unread"], ["events"])

    def test_long_history_keeps_running_work_and_counts(self) -> None:
        runs = [start("first", 90000), start("bad", 80000, role="gate"), end("bad", 79999, "fail", note="FAIL")]
        for k in range(25000):
            runs += [start(f"o{k}", 70000, wo="WO-OLD", pid=0), end(f"o{k}", 69999)]
        s = board.build_state([*runs, start("now", 5)], [], NOW, alive=lambda pid, started: pid == 11)
        self.assertEqual({r["run"] for r in s["runs"] if r["state"] == "running"}, {"first", "now"})
        self.assertEqual((s["stage"]["returns"], s["totals"]["total_runs"]), (1, 25003))
        self.assertLess(len(json.dumps(s)), 300_000)

    def test_big_files_do_not_hide_an_open_question_or_running_work(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            git_repo(root)
            now = live_runs.start_run(root, tool="d", role="x", env={})
            f = live_runs.live_runs_path(root)
            pad = "".join(json.dumps(x) + "\n" for k in range(200) for x in (start(f"p{k}", 9, task="x" * 60000), end(f"p{k}", 8)))
            f.write_text(f.read_text(encoding="utf-8") + pad, encoding="utf-8")
            (root / "reports").mkdir()
            wait = json.dumps({"kind": "human_wait_start", "stage": "H3", "wo": "W", "ts": ts(5)}) + "\n"
            (root / "reports/events.jsonl").write_text(wait + (json.dumps({"kind": "gate_run", "x": "y" * 60000}) + "\n") * 200, encoding="utf-8")
            s = board.read_state(root)
        self.assertEqual([t["wo"] for t in s["todo"]], ["W"])
        self.assertIn(now, [r["run"] for r in s["runs"] if r["state"] == "running"])

    def test_page_does_not_call_unreadable_records_zero(self) -> None:
        page = (ROOT / "board" / "board.html").read_text(encoding="utf-8")
        self.assertIn("noRun?'확인 못함'", page)
        self.assertIn("noEv?'확인 못함'", page)

    def test_missing_parent_is_said_out_loud(self) -> None:
        r = state([start("b", 9, "gone")])["runs"][0]
        self.assertIsNone(r["parent"])
        self.assertTrue(r["parent_missing"])

    def test_parent_cycle_does_not_hang(self) -> None:
        self.assertEqual(len(state([start("a", 9, "b"), start("b", 8, "a")])["runs"]), 2)

    def test_todo_shows_only_open_waits_oldest_first(self) -> None:
        ev = [{"kind": "human_wait_start", "stage": "H3", "wo": "WO-1", "ts": ts(50)},
              {"kind": "human_wait_end", "stage": "H3", "wo": "WO-1", "ts": ts(40)},
              {"kind": "human_wait_start", "stage": "H3", "wo": "WO-3", "ts": ts(20)},
              {"kind": "human_wait_start", "stage": "H3", "wo": "WO-2", "ts": ts(30)}]
        todo = state([], ev)["todo"]
        self.assertEqual([t["wo"] for t in todo], ["WO-2", "WO-3"])
        self.assertEqual(todo[0]["title"], "테스트를 승인해 주세요")

    def test_interventions_count_only_what_the_person_did_in_this_work(self) -> None:
        def w(kind: str, ago: int, stage: str = "H3", wo: str = "WO-1", **kw: object) -> dict:
            return {"kind": f"human_wait_{kind}", "stage": stage, "wo": wo, "ts": ts(ago), **kw}
        ev = [w("start", 900, wo="WO-0"), w("end", 890, wo="WO-0", decisions=9),
              w("start", 100), w("end", 90, decisions=3),
              w("end", 80, "H9", decisions=1, delegated=True),
              w("start", 70, "H9"), w("end", 60, "H9", decisions=2, delegated=True)]
        s = state([start("a", 50)], ev)
        self.assertEqual(s["human"], {"wo": "WO-1", "answers": 1, "decisions": 3, "delegated": 2})
        self.assertEqual([t["stage"] for t in s["todo"]], ["H9"])

    def test_expected_failure_before_building_is_not_a_caught_problem(self) -> None:
        s = state([start("g", 50, role="gate", agent=None, model=None), end("g", 45, "fail", prelim=True)],
                  [{"kind": "human_wait_start", "stage": "H3", "wo": "WO-1", "ts": ts(60)}])
        self.assertEqual((s["totals"]["caught"], s["stage"]["returns"], s["stage"]["last_return"]), (0, 0, None))
        self.assertTrue(s["runs"][0]["prelim"])
        self.assertEqual(s["stage"]["current"], "test")

    def test_old_wait_stays_but_after_new_ones(self) -> None:
        s = state([], [{"kind": "human_wait_start", "stage": "MERGE", "wo": "OLD", "ts": ts(60 * 86400)},
                       {"kind": "human_wait_start", "stage": "H3", "wo": "NEW", "ts": ts(2 * 86400)}])
        self.assertEqual([(t["wo"], t["old"]) for t in s["todo"]], [("NEW", False), ("OLD", True)])

    def test_unknown_wait_stage_still_shows(self) -> None:
        self.assertEqual(state([], [{"kind": "human_wait_start", "stage": "H77", "wo": "W", "ts": ts(3)}])["todo"][0]["title"], "확인해 주세요")

    def test_line_position_and_returns(self) -> None:
        runs = [start("t", 90, role="test_author"), end("t", 80), start("i", 70), end("i", 60),
                start("g", 55, role="gate", agent=None, model=None), end("g", 50, "fail", note="FAIL"), start("i2", 40, round=2)]
        st = state(runs)["stage"]
        self.assertEqual((st["wo"], st["current"], st["round"], st["returns"]), ("WO-1", "build", 2, 1))
        self.assertEqual(st["last_return"]["from"], "check")

    def test_empty_records(self) -> None:
        s = state([])
        self.assertEqual((s["schema"], s["todo"], s["runs"], s["stage"]), (1, [], [], None))

    def test_broken_lines_are_counted_not_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            git_repo(root)
            live_runs.start_run(root, tool="d", role="x", env={})
            with live_runs.live_runs_path(root).open("a", encoding="utf-8") as f:
                f.write('{"half\n[]\n')
            s = board.read_state(root, now=NOW)
            self.assertEqual((len(s["runs"]), s["skipped_lines"], s["project"]), (1, 2, root.resolve().name))

    def test_lane_worker_task_is_fallback_title_only_when_explicit_and_unregistered(self) -> None:
        runs = [
            start("a", 60, tool="lane_worker", wo="WO-H279", task="작업 폴더 표시"),
            end("a", 50, status="ok"),
            start("b", 40, tool="lane_worker", wo="WO-H280", task=None),
            end("b", 30, status="ok"),
            start("c", 35, tool="lane_worker", wo="WO-H281", task="   "),
            start("p", 25, tool="delegate_feedback", wo="WO-H282", task="WO-H282 구현 (1/1)"),
            start("sub", 20, parent="p", tool="lane_worker", wo=None, task="하위 작업 설명"),
        ]
        s = board.build_state(runs, [], NOW, alive=lambda *_: True)
        by_wo = {i["wo"]: i for i in s["items"]}
        self.assertEqual(by_wo["WO-H279"]["title"], "작업 폴더 표시")
        self.assertEqual(by_wo["WO-H279"]["state"], "idle")
        self.assertIsNone(by_wo["WO-H280"]["title"])
        self.assertIsNone(by_wo["WO-H281"]["title"])
        self.assertIsNone(by_wo["WO-H282"]["title"])

    def test_registered_title_wins_and_other_tools_are_never_promoted(self) -> None:
        runs = [
            start("a", 60, tool="lane_worker", wo="WO-H279", task="임시 보조 이름"),
            start("b", 50, tool="delegate_feedback", wo="WO-H280", task="WO-H280 구현 (1/3)"),
            start("c", 40, tool="review_run", role="reviewer", wo="WO-H281", task="검토 (WO-H281-r1.md)"),
            start("d", 30, tool="run_gates", role="gate", agent=None, model=None, wo="WO-H282", task="게이트 검사"),
        ]
        given_titles = {"WO-H279": "등록된 원제"}
        s = board.build_state(runs, [], NOW, alive=lambda *_: True, titles=given_titles)
        by_wo = {i["wo"]: i for i in s["items"]}
        self.assertEqual(by_wo["WO-H279"]["title"], "등록된 원제")
        self.assertIsNone(by_wo["WO-H280"]["title"])
        self.assertIsNone(by_wo["WO-H281"]["title"])
        self.assertIsNone(by_wo["WO-H282"]["title"])
        self.assertEqual(given_titles, {"WO-H279": "등록된 원제"})

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            git_repo(root)
            (root / "config").mkdir()
            (root / "config" / "slices.toml").write_text(
                '[slice."WO-H279"]\ntitle = "원제 우선"\n'
                '[slice."WO-H299"]\ntitle = "미시작 일감"\n',
                encoding="utf-8",
            )
            f = live_runs.live_runs_path(root)
            f.parent.mkdir(parents=True, exist_ok=True)
            rows = [
                start("lw1", 30, tool="lane_worker", wo="WO-H279", task="보조 이름"),
                start("lw2", 20, tool="lane_worker", wo="WO-H280", task="미등록 보조 이름"),
            ]
            f.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
            rs = board.read_state(root, now=NOW, alive=lambda *_: True)
            rs_by_wo = {i["wo"]: i for i in rs["items"]}
            self.assertEqual(rs_by_wo["WO-H279"]["title"], "원제 우선")
            self.assertEqual(rs_by_wo["WO-H280"]["title"], "미등록 보조 이름")
            self.assertEqual([r["wo"] for r in rs["plan"]["rows"]], ["WO-H299"])

    def test_lane_worker_fallback_title_respects_session_and_past_filters(self) -> None:
        sid_a = "aaaaaaaa-1111-4222-8333-444444444444"
        sid_b = "bbbbbbbb-1111-4222-8333-444444444444"
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            git_repo(root)
            (root / "config").mkdir()
            (root / "config" / "slices.toml").write_text('[slice."WO-H278"]\ntitle = "등록 원제"\n', encoding="utf-8")
            f = live_runs.live_runs_path(root)
            f.parent.mkdir(parents=True, exist_ok=True)
            rows = [
                start("r0", 60, tool="lane_worker", wo="WO-H278", task="덮이면 안됨", lead=None),
                end("r0", 55, status="ok"),
                start("s1", 60, tool="delegate_feedback", wo="WO-H279", task="구현 1/1",
                      lead={"tool": "claude", "id": sid_b}),
                end("s1", 50, status="ok"),
                start("s2", 30, tool="lane_worker", wo="WO-H279", task="초기 보조 이름",
                      lead={"tool": "codex", "id": sid_a}),
                end("s2", 25, status="ok"),
                start("s3", 10, tool="lane_worker", wo="WO-H279", task="나중 보조 이름",
                      lead={"tool": "codex", "id": sid_a}),
                end("s3", 5, status="ok"),
                start("s4", 15, tool="lane_worker", wo="WO-H280", task="세션 없는 이름", lead=None),
                end("s4", 12, status="ok"),
            ]
            f.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

            sa = board.read_state(root, now=NOW, alive=lambda *_: True, session=sid_a)
            sb = board.read_state(root, now=NOW, alive=lambda *_: True, session=sid_b)
            s_live = board.read_state(root, now=NOW, alive=lambda *_: True, chart="flow")
            s_map = board.read_state(root, now=NOW, alive=lambda *_: True, chart="map", at=ts(40))
            s_t1 = board.read_state(root, now=NOW, alive=lambda *_: True, chart="flow", at=ts(40))
            s_t2 = board.read_state(root, now=NOW, alive=lambda *_: True, chart="flow", at=ts(20))
            s_sb_t2 = board.read_state(root, now=NOW, alive=lambda *_: True, session=sid_b, chart="flow", at=ts(20))

            self.assertEqual({i["wo"]: i["title"] for i in sa["items"]}, {"WO-H279": "나중 보조 이름"})
            self.assertEqual({i["wo"]: i["title"] for i in sb["items"]}, {"WO-H279": None})
            self.assertEqual({i["wo"]: i["title"] for i in s_live["items"]},
                             {"WO-H278": "등록 원제", "WO-H279": "나중 보조 이름", "WO-H280": "세션 없는 이름"})
            self.assertNotIn("titles", s_live["chart"])
            self.assertNotIn("titles", s_map["chart"])
            self.assertEqual(s_t1["chart"]["titles"], {"WO-H278": "등록 원제", "WO-H279": None})
            self.assertEqual(s_t2["chart"]["titles"], {"WO-H278": "등록 원제", "WO-H279": "초기 보조 이름"})
            self.assertEqual(s_sb_t2["chart"]["titles"], {"WO-H279": None})
            self.assertEqual({i["wo"]: i["title"] for i in s_t1["items"]}["WO-H279"], "나중 보조 이름")

        page = (ROOT / "board" / "board.html").read_text(encoding="utf-8")
        self.assertIn("const chartNameOf=", page)
        self.assertIn("groups.map(g=>[chartNameOf(S,g.wo),g])", page)

    def test_lane_worker_failure_is_stuck_not_caught_or_done(self) -> None:
        s = state([
            start("lw", 30, tool="lane_worker", role="implementer", wo="WO-H279", task="작업 이름"),
            end("lw", 10, status="fail", note="exit 3"),
        ])
        self.assertEqual(s["items"][0]["title"], "작업 이름")
        self.assertEqual(s["items"][0]["state"], "stuck")
        self.assertEqual(s["items"][0]["trouble"], "exit 3")
        self.assertEqual((s["totals"]["caught"], s["stage"]["returns"]), (0, 0))

    def test_agy_lead_retained_and_find_title(self) -> None:
        sid_agy = "aaaaaaaa-2222-4333-8444-555555555555"
        sid_agy2 = "bbbbbbbb-2222-4333-8444-555555555555"
        sid_long = "cccccccc-2222-4333-8444-555555555555"
        sid_empty = "dddddddd-2222-4333-8444-555555555555"
        sid_other = "eeeeeeee-2222-4333-8444-555555555555"
        runs = [
            start("a1", 60, wo="WO-1", lead={"tool": "agy", "id": sid_agy}),
            start("a2", 50, parent="a1", wo="WO-1", lead={"tool": "codex", "id": sid_other}),
            end("a1", 40, "ok"),
            start("a3", 30, parent="a1", wo="WO-1", lead={"tool": "agy", "id": sid_agy2}),
            start("bad", 20, wo="WO-1", lead={"tool": "agy", "id": "not-a-uuid"}),
            start("unk", 10, wo="WO-1", lead={"tool": "other", "id": sid_other}),
        ]
        self.assertEqual(
            board._leads(runs),
            {
                "a1": {"tool": "agy", "id": sid_agy},
                "a2": {"tool": "agy", "id": sid_agy},
                "a3": {"tool": "agy", "id": sid_agy2},
            },
        )
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            with mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
                self.assertIsNone(board._find_title("agy", sid_agy))
                db = home / ".gemini" / "antigravity-cli" / "conversation_summaries.db"
                db.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(str(db))
                try:
                    conn.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT)")
                    conn.execute("INSERT INTO conversation_summaries VALUES (?, ?)", (sid_agy, "  AGY\n  세션   제목  "))
                    conn.execute("INSERT INTO conversation_summaries VALUES (?, ?)", (sid_long, "가" * 70))
                    conn.execute("INSERT INTO conversation_summaries VALUES (?, ?)", (sid_empty, "   \n\t "))
                    conn.commit()
                finally:
                    conn.close()
                self.assertEqual(board._find_title("agy", sid_agy), "AGY 세션 제목")
                self.assertEqual(board._find_title("agy", sid_long), "가" * 59 + "…")
                self.assertIsNone(board._find_title("agy", sid_empty))
                self.assertIsNone(board._find_title("agy", sid_other))
                db.write_bytes(b"corrupt-sqlite-bytes")
                self.assertIsNone(board._find_title("agy", sid_agy))


class Server(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        git_repo(self.root)
        self.srv = board.make_server(self.root)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def ask(self, method: str, path: str, host: str | None = None) -> tuple[int, str]:
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, headers={"Host": host or f"127.0.0.1:{self.port}"})
        r = c.getresponse()
        out = (r.status, r.read().decode("utf-8"))
        c.close()
        return out

    def test_only_this_computer_can_open_it(self) -> None:
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")
        self.assertEqual(self.ask("GET", "/state.json", "evil.example")[0], 403)
        self.assertEqual(self.ask("GET", "/state.json", f"localhost:{self.port}")[0], 200)

    def test_it_is_read_only(self) -> None:
        for method in ("POST", "DELETE", "PROPFIND"):
            self.assertEqual(self.ask(method, "/state.json")[0], 405)
        self.assertEqual(self.ask("GET", "/../board/board.py")[0], 404)
        self.assertEqual(self.ask("GET", "/../harness/live_runs.py")[0], 404)

    def test_a_stuck_visitor_does_not_block_others(self) -> None:
        stuck = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        stuck.connect()
        stuck.sock.sendall(b"GET /state.json HTTP/1.1\r\n")
        try:
            self.assertEqual(json.loads(self.ask("GET", "/state.json")[1])["schema"], 1)
        finally:
            stuck.close()

    def test_page_calls_nothing_outside(self) -> None:
        code, page = self.ask("GET", "/")
        self.assertEqual(code, 200)
        self.assertEqual([u for u in re.findall(r"(?:https?:)?//[\w.-]+\.\w+", page) if "www.w3.org" not in u], [])


REVIEWER = """import sys, os, pathlib
a = sys.argv
if "-o" in a:
    pathlib.Path(a[a.index("-o") + 1]).write_text(os.environ["FAKE_TEXT"], encoding="utf-8")
pathlib.Path(os.environ["FAKE_SEEN"]).write_text(os.environ.get("HARNESS_PARENT_RUN", ""), encoding="utf-8")
if os.environ.get("FAKE_EVIL"):
    ledger = pathlib.Path("reports/events.jsonl")
    ledger.write_text(ledger.read_text(encoding="utf-8") + "{}\\n", encoding="utf-8")
sys.exit(int(os.environ["FAKE_RC"]))
"""


class Hooks(unittest.TestCase):
    def review(self, text: str, rc: int, evil: str = "") -> tuple[int, list[dict], str]:
        """하네스 사본 안에서 검토 도구를 진짜로 돌린다. 검토 대상과 기록 저장소가 같은 공식 사용법이다."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = Path(tmp.name)
        ws = top / "ws"
        copy_harness_tree(ws)
        git_repo(ws)
        (ws / "reports").mkdir(exist_ok=True)
        (ws / "reports/events.jsonl").write_text("{}\n", encoding="utf-8")
        (top / "fake.py").write_text(REVIEWER, encoding="utf-8")
        (top / "p.md").write_text("검토해라", encoding="utf-8")
        env = {**os.environ, "FAKE_TEXT": text, "FAKE_RC": str(rc), "FAKE_SEEN": str(top / "seen"), "FAKE_EVIL": evil}
        env.pop("PYTHONDONTWRITEBYTECODE", None)  # 사용자의 기본 환경 그대로
        p = subprocess.run([sys.executable, str(ws / "adapters/tools/review_run.py"), "--agent", "codex", "--prompt-file", str(top / "p.md"),
                            "--out", str(top / "WO-7-r1.md"), "--cwd", str(ws), "--model", "fake-model", "--bin", str(top / "fake.py")],
                           env=env, cwd=ws, capture_output=True, text=True, encoding="utf-8", errors="replace")
        f = live_runs.live_runs_path(ws)
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []
        self.assertEqual((top / "seen").read_text(encoding="utf-8"), rows[0]["run"], p.stderr)
        return p.returncode, rows, p.stderr

    def test_recording_does_not_change_a_passing_review(self) -> None:
        rc, rows, err = self.review("좋다\nVERDICT: PASS\n", 0)
        self.assertEqual(rc, 0, err)
        self.assertEqual([(r["ev"], r.get("status")) for r in rows], [("start", None), ("end", "ok")])

    def test_reviewer_touching_the_ledger_is_still_caught(self) -> None:
        self.assertNotEqual(self.review("좋다\nVERDICT: PASS\n", 0, evil="1")[0], 0)

    def test_failed_review_is_recorded_without_its_words(self) -> None:
        rc, rows, _ = self.review("오류 sk-ant-secret-value", 3)
        self.assertNotEqual(rc, 0)
        self.assertEqual(rows[-1]["status"], "fail")
        self.assertNotIn("secret", json.dumps(rows))

    def test_judgement_is_the_same_with_a_working_broken_or_missing_recorder(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d) / "ws"
            copy_harness_tree(ws)
            (ws / "config/gates.toml").write_text(
                '[harness]\nadapter = "python"\n\n[[gate]]\nid = "G2"\nname = "단위 시험"\n'
                'cmd = ["python", "-c", "raise SystemExit(0)"]\n',
                encoding="utf-8",
            )
            git_repo(ws)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x"], cwd=ws, check=True)
            rec = ws / "harness/live_runs.py"
            good = rec.read_text(encoding="utf-8")
            boom = "def start_run(*a, **k):\n    raise RuntimeError('x')\nend_run = start_run\n"
            seen = []
            for text in (good, boom, "raise RuntimeError('broken')\n"):
                rec.write_text(text, encoding="utf-8")
                p = subprocess.run([sys.executable, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G2"], cwd=ws,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace")
                seen.append((p.returncode, p.stdout, "Traceback" in p.stderr))
            self.assertIn("G2", seen[0][1])
            self.assertFalse(seen[0][2])
            self.assertEqual(seen[1:], [seen[0]] * 2)

    def test_worker_saying_it_is_stuck_is_not_shown_as_done(self) -> None:
        for said, want in (("BLOCKED: missing input", "fail"), ('{"status":"disputed"}', "fail"), ('{"status":"done"}', "ok")):
            with tempfile.TemporaryDirectory() as d:
                ws, top = Path(d) / "ws", Path(d)
                copy_harness_tree(ws)
                (ws / "work_orders").mkdir(exist_ok=True)
                (ws / "work_orders/WO-7.md").write_text("# WO-7\n\n## 2. 읽기 허용\n\n- `src/a.py`\n\n## 3. 쓰기 허용\n\n- `src/a.py`\n", encoding="utf-8")
                (ws / "src").mkdir(exist_ok=True)
                (ws / "src/a.py").write_text("A = 1\n", encoding="utf-8")
                (top / "w.py").write_text(f"print({said!r})\n", encoding="utf-8")
                git_repo(ws)
                for cmd in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
                    subprocess.run(["git", *cmd], cwd=ws, check=True, capture_output=True)
                p = subprocess.run([sys.executable, "adapters/tools/delegate_feedback.py", "--wo", "WO-7", "--base", "HEAD", "--round", "r1", "--max-iters", "1",
                                    "--skip-preflight", "--worker-cmd", f'"{Path(sys.executable).as_posix()}" "{(top / "w.py").as_posix()}"', "--work-dir", str(top / "iso")],
                                   cwd=ws, capture_output=True, text=True, encoding="utf-8", errors="replace")
                rows = [json.loads(x) for x in live_runs.live_runs_path(ws).read_text(encoding="utf-8").splitlines()]
                ends = [r["status"] for r in rows if r["ev"] == "end" and r["run"] == rows[0]["run"]]
                self.assertEqual((rows[0]["role"], ends), ("implementer", [want]), p.stdout + p.stderr)

    def test_review_rounds_stay_in_the_same_work(self) -> None:
        sys.path.insert(0, str(ROOT / "adapters" / "tools"))
        import review_run
        for name in ("WO-H251-r1.md", "REVIEW-WO-H251-impl-R2.md", "WO-H251.md"):
            self.assertEqual(review_run._infer_wo(Path(name)), "WO-H251")
        self.assertEqual(review_run._infer_wo(Path("WO-SA06b-r1.md")), "WO-SA06b")

    def test_run_gates_no_live_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d) / "ws"
            copy_harness_tree(ws)
            (ws / "config/gates.toml").write_text(
                '[harness]\nadapter = "python"\n\n[[gate]]\nid = "G2"\nname = "단위 시험"\n'
                'cmd = ["python", "-c", "raise SystemExit(0)"]\n',
                encoding="utf-8",
            )
            git_repo(ws)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x"], cwd=ws, check=True)
            env = {**os.environ}
            env.pop("HARNESS_LIVE_DISABLE", None)
            p = subprocess.run(
                [sys.executable, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G2", "--no-live"],
                cwd=ws,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertFalse(live_runs.live_runs_path(ws).exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
