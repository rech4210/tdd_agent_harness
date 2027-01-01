"""WO-H253: 한 PC 의 모든 세션을 한 화면에서, 되돌림 경고."""

from __future__ import annotations

import contextlib
import http.client
import http.server
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "board", ROOT / "harness", ROOT / "adapters" / "tools", ROOT / "tests" / "selftest"):
    sys.path.insert(0, str(_p))

import board  # noqa: E402
import check_h251_live_board_cases as h251  # noqa: E402
import delegate_feedback  # noqa: E402
import live_runs  # noqa: E402
import review_run  # noqa: E402
import run_tokens  # noqa: E402

start, end, state = h251.start, h251.end, h251.state
S1, S2 = "1c9db759-67a3-4cf9-84f7-6e984df93674", "01a2b155-464c-7003-8e30-3188ba0c87fd"
CLAUDE, CODEX = {"CLAUDE_CODE_SESSION_ID": S1}, {"CLAUDE_CODE_SESSION_ID": S1, "CODEX_THREAD_ID": S2}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name)
        # 이 시험의 일반 프로젝트도 실제 OS 임시 폴더에 만들어진다. 가상 임시 경계만 따로 둔다.
        self.system_temp = self.top / "Temp"
        self.system_temp.mkdir()
        boundary = mock.patch.object(board, "_temp_root", return_value=self.system_temp, create=True)
        boundary.start()
        self.addCleanup(boundary.stop)
        env = mock.patch.dict(os.environ, {"HOME": str(self.top / "home"), "USERPROFILE": str(self.top / "home")})
        env.start()
        self.addCleanup(env.stop)
        for key in ("HARNESS_PARENT_RUN", "HARNESS_LIVE_ROOT", "HARNESS_LIVE_SCOPE", "HARNESS_LIVE_DIR", "HARNESS_LIVE_DISABLE", "CODEX_HOME", *CODEX):
            os.environ.pop(key, None)
        board._ROOTS.clear()
        board._TITLES.clear()
        board._DIGESTS.clear()

    def project(self, name: str) -> Path:
        root = self.top / name
        root.mkdir()
        h251.git_repo(root)
        return root

    def run_in(self, root: Path, env: dict, wo: str | None = None, done: bool = True, **kw: object) -> str:
        run = live_runs.start_run(root, tool="t", role="implementer", wo=wo, env=env)
        if done:
            live_runs.end_run(run, status="ok", **kw)  # type: ignore[arg-type]
        return run


class Projects(Case):
    def test_plan_separates_new_registrations_from_ongoing_and_closed(self) -> None:
        root = self.project("plan")
        self.run_in(root, CLAUDE, "WO-1")
        (root / "config").mkdir()
        (root / "config/slices.toml").write_text(
            '[slice.WO-1]\ntitle="현재 일"\n[slice.WO-2]\ntitle="닫은 일"\n'
            '[slice.WO-3]\ntitle="다음 <일>"\ndepends=["WO-1","WO-2"]\nspec="PRIVATE"\n'
            '[slice.WO-4]\ntitle="합친 일"\n[slice.WO-5]\ntitle="답을 기다림"\n'
            '[slice.WO-6]\ntitle="별도 작업"\ndepends=["WO-4"]\n'
            '[slice.WO-7]\ntitle="잘못된 선행"\ndepends=4\n', encoding="utf-8")
        tags = root / ".git/refs/tags"
        tags.mkdir(parents=True, exist_ok=True)
        (tags / "wo2-closed").write_text("0" * 40 + "\n", encoding="utf-8")
        (root / "reports").mkdir()
        clock = datetime.now(timezone.utc).isoformat()
        (root / "reports/events.jsonl").write_text(
            json.dumps(dict(kind="human_wait_end", stage="MERGE", wo="WO-4", ts=clock, delegated=True)) + "\n"
            + json.dumps(dict(kind="human_wait_start", stage="H3", wo="WO-5", ts=clock)) + "\n", encoding="utf-8")
        s = board.read_state(root)
        self.assertEqual(s["plan"], {"rows": [
            {"wo": "WO-3", "title": "다음 <일>", "after": ["현재 일"]},
            {"wo": "WO-6", "title": "별도 작업", "after": []}], "more": 0})
        self.assertEqual({i["wo"] for i in s["items"]}, {"WO-1", "WO-5"})
        self.assertNotIn("PRIVATE", json.dumps(s))
        self.assertIsNone(board.read_state(root, session=S1).get("plan"))
        other = self.project("blank")
        self.run_in(other, CODEX, "WO-2")
        self.assertNotIn("다음 <일>", str(board.read_state(root, project=live_runs.live_runs_path(other).parent.name)))
        with (root / "reports/events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write("broken\n")
        self.assertIsNone(board.read_state(root).get("plan"))

    def test_plan_updates_and_limits_large_catalogues(self) -> None:
        root = self.project("many")
        (root / "config").mkdir()
        path = root / "config/slices.toml"
        path.write_text("".join(f'[slice.WO-{n}]\ntitle="새 일 {n}"\n' for n in range(40)), encoding="utf-8")
        first = board.read_state(root)["plan"]
        self.assertGreater(first["more"], 0)
        self.assertEqual(len(first["rows"]) + first["more"], 40)
        path.write_text('[slice.WO-1]\ntitle="이어서 할 일"\n', encoding="utf-8")
        self.assertEqual(board.read_state(root)["plan"]["rows"][0]["title"], "이어서 할 일")
        path.write_text("[broken", encoding="utf-8")
        self.assertFalse((board.read_state(root).get("plan") or {}).get("rows"))

    def test_plan_uses_the_same_display_name_for_dependencies_and_registrations(self) -> None:
        root = self.project("names")
        self.run_in(root, CLAUDE, "WO-1")
        (root / "config").mkdir()
        (root / "config/slices.toml").write_text(
            '[slice.WO-1]\ntitle="지금"\n[slice.WO-2]\ntitle="나중"\ndepends=["WO-1","WO-3"]\n',
            encoding="utf-8")
        pid = live_runs.live_runs_path(root).parent.name
        names = self.top / "display.toml"
        with mock.patch.dict(os.environ, {"HARNESS_BOARD_NAMES": str(names)}):
            for enc in ("utf-8", "utf-8-sig"):
                with self.subTest(enc=enc):
                    names.write_text(f'["{pid}"]\nWO-1=["지금","원고 저장"]\nWO-2=["나중","미리보기"]\n'
                                     'WO-3=["비공개","숨긴 제목"]\n', encoding=enc)
                    s = board.read_state(root)
                    self.assertEqual(s["items"][0]["title"], "원고 저장")
                    self.assertEqual(s["plan"]["rows"], [
                        {"wo": "WO-2", "title": "미리보기", "after": ["원고 저장", "이름 없는 일감 (WO-3)"]}])
                    self.assertNotIn("숨긴 제목", str(s))
                    self.assertIsNone(board.read_state(root, session=S1).get("plan"))
        self.assertEqual(board.read_state(root)["plan"]["rows"][0]["title"], "나중")

    def test_plan_excludes_any_ledger_recorded_wo_without_marking_it_done(self) -> None:
        root = self.project("ledger-only")
        recorded_kinds = (
            ("WO-1", "base_tag", "기준 태그"),
            ("WO-2", "test_lock", "잠금"),
            ("WO-3", "model_usage", "사용량"),
            ("WO-4", "gate_run", "게이트"),
            ("WO-5", "review_run", "검토"),
            ("WO-6", "wo_class", "분류"),
            ("WO-7", "feedback_run", "피드백"),
        )
        (root / "config").mkdir()
        slices_text = "".join(f'[slice.{wo}]\ntitle="{title}"\n' for wo, _, title in recorded_kinds)
        slices_text += '[slice.WO-10]\ntitle="손대지 않은 일"\ndepends=["WO-1","WO-6"]\n'
        slices_text += "".join(f'[slice.WO-{n}]\ntitle="미착수 {n}"\n' for n in range(11, 25))
        (root / "config/slices.toml").write_text(slices_text, encoding="utf-8")
        (root / "reports").mkdir()
        clock = datetime.now(timezone.utc).isoformat()
        ledger_rows = [dict(kind=kind, wo=wo, ts=clock) for wo, kind, _ in recorded_kinds]
        ledger_rows += [dict(kind="gate_run", wo="", ts=clock), dict(kind="gate_run", wo=None, ts=clock)]
        (root / "reports/events.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in ledger_rows), encoding="utf-8")
        self.assertFalse(live_runs.live_runs_path(root).exists())
        s = board.read_state(root)
        self.assertEqual(s["items"], [])
        plan = s["plan"]
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(plan["rows"][0], {"wo": "WO-10", "title": "손대지 않은 일", "after": ["기준 태그", "분류"]})
        self.assertTrue({r["wo"] for r in plan["rows"]}.isdisjoint({wo for wo, _, _ in recorded_kinds}))
        self.assertEqual((len(plan["rows"]), plan["more"], len(plan["rows"]) + plan["more"]), (12, 3, 15))
        with (root / "reports/events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write("broken\n")
        self.assertIsNone(board.read_state(root).get("plan"))

    def test_plan_excludes_gate_run_slice_fallback_without_clearing_dependencies(self) -> None:
        root = self.project("gate-slice")
        (root / "config").mkdir()
        (root / "config/slices.toml").write_text(
            '[slice.WO-1]\ntitle="게이트 슬라이스만"\n'
            '[slice.WO-2]\ntitle="빈 wo 게이트"\n'
            '[slice.WO-3]\ntitle="wo 우선"\n'
            '[slice.WO-4]\ntitle="보조 무시"\n'
            '[slice.WO-5]\ntitle="다른 이벤트"\n'
            '[slice.WO-6]\ntitle="잘못된 입력"\n'
            '[slice.WO-7]\ntitle="선행 확인"\ndepends=["WO-1"]\n',
            encoding="utf-8",
        )
        (root / "reports").mkdir()
        clock = datetime.now(timezone.utc).isoformat()
        ledger_rows = [
            dict(kind="gate_run", wo=None, slice="WO-1", ts=clock),
            dict(kind="gate_run", wo="", slice="WO-2", ts=clock),
            dict(kind="gate_run", wo="WO-3", slice="WO-4", ts=clock),
            dict(kind="review_run", wo=None, slice="WO-5", ts=clock),
            dict(kind="gate_run", wo=123, slice="WO-6", ts=clock),
            dict(kind="gate_run", wo=None, slice={"wo": "WO-6"}, ts=clock),
            dict(kind="gate_run", wo=None, slice=6, ts=clock),
        ]
        (root / "reports/events.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in ledger_rows), encoding="utf-8")
        self.assertFalse(live_runs.live_runs_path(root).exists())
        s = board.read_state(root)
        self.assertEqual(s["items"], [])
        self.assertEqual(s["plan"], {"rows": [
            {"wo": "WO-4", "title": "보조 무시", "after": []},
            {"wo": "WO-5", "title": "다른 이벤트", "after": []},
            {"wo": "WO-6", "title": "잘못된 입력", "after": []},
            {"wo": "WO-7", "title": "선행 확인", "after": ["게이트 슬라이스만"]},
        ], "more": 0})

    def test_one_board_lists_every_project_and_session(self) -> None:
        a, b = self.project("a"), self.project("b")
        self.run_in(a, CLAUDE, "WO-1", done=False)
        self.run_in(b, CLAUDE, "WO-8")
        self.run_in(b, CODEX, "WO-9", done=False)
        s = board.read_state(a)
        got = {p["name"]: p for p in s["projects"]}
        self.assertEqual({n: p["running"] for n, p in got.items()}, {"a": 1, "b": 1})
        self.assertEqual({(x["tool"], x["id"], x["running"], x["wo"]) for x in got["b"]["sessions"]}, {("claude", S1, 0, "WO-8"), ("codex", S2, 1, "WO-9")})
        self.assertEqual((s["project"], s["project_id"]), ("a", got["a"]["id"]))
        other = board.read_state(a, project=got["b"]["id"])
        self.assertEqual((other["project"], {r["wo"] for r in other["runs"]}), ("b", {"WO-8", "WO-9"}))

    def test_session_view_shows_only_its_own_work_and_questions(self) -> None:
        a = self.project("a")
        parent = self.run_in(a, CLAUDE, "WO-1", done=False)
        kid = live_runs.start_run(a, tool="t", role="research", env=live_runs.child_env(parent, dict(CODEX), root=a, scope=a))
        self.run_in(a, CODEX, "WO-2")
        (a / "reports").mkdir()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (a / "reports/events.jsonl").write_text("".join(json.dumps({"kind": "human_wait_start", "stage": "H3", "wo": w, "ts": now}) + "\n" for w in ("WO-1", "WO-2")), encoding="utf-8")
        s = board.read_state(a, session=S1)
        self.assertEqual(({r["run"] for r in s["runs"]}, [t["wo"] for t in s["todo"]], s["session_id"]), ({parent, kid}, ["WO-1"], S1))
        s = board.read_state(a, session="no-such")
        self.assertEqual((len(s["todo"]), s["session_id"], s["projects"][0]["todo"]), (2, None, 2))

    def test_discovery_skips_temp_before_counting_and_reading_records(self) -> None:
        a = self.project("home-project")
        other = self.project("Temp-neighbor")
        tmp = self.project("Temp/scratch")
        for k, root in enumerate((a, other, tmp)):
            self.run_in(root, CLAUDE)
            os.utime(live_runs.live_runs_path(root), (2e9 + k, 2e9 + k))
        note = live_runs.live_runs_path(tmp).with_name("project.json")
        before = note.read_bytes()
        with mock.patch.object(board, "MAX_PROJECTS", 2), mock.patch.object(board, "_records", wraps=board._records) as reads:
            got = board.read_state(a)
        self.assertEqual({p["name"] for p in got["projects"]}, {"home-project", "Temp-neighbor"})
        self.assertNotIn(tmp, [call.args[0] for call in reads.call_args_list])
        self.assertEqual(note.read_bytes(), before)
        self.assertTrue(live_runs.live_runs_path(tmp).exists())

    def test_explicit_home_still_opens_inside_temp_and_real_projects_stay_visible(self) -> None:
        a, b, other = self.project("Temp/a"), self.project("Temp/b"), self.project("regular")
        for root in (a, b, other):
            self.run_in(root, CLAUDE)
        self.assertEqual(board.read_state(a)["project"], "a")
        picked = board.read_state(a, project=live_runs.live_runs_path(other).parent.name)
        self.assertEqual(picked["project"], "regular")
        self.assertNotIn("b", {p["name"] for p in picked["projects"]})

    def test_gone_and_quiet_projects_are_left_out(self) -> None:
        a, b, c = self.project("a"), self.project("b"), self.project("c")
        for root in (a, b, c):
            self.run_in(root, CLAUDE)
        f = live_runs.live_runs_path(b)
        f.write_text(f.read_text(encoding="utf-8").replace(datetime.now(timezone.utc).strftime("%Y-"), "2020-"), encoding="utf-8")
        note = live_runs.live_runs_path(c).with_name("project.json")
        note.write_text(json.dumps({"root": str(self.top / "gone")}), encoding="utf-8")
        (self.top / "home/.agent-harness/live/bad").mkdir()
        (self.top / "home/.agent-harness/live/bad/project.json").write_text("[1", encoding="utf-8")
        self.assertEqual([p["name"] for p in board.read_state(a)["projects"]], ["a"])
        self.assertEqual({p["name"] for p in board.read_state(b)["projects"]}, {"a", "b"})  # 켠 프로젝트는 늘 보인다

    def test_work_after_the_caller_ended_belongs_to_its_own_session(self) -> None:
        a = self.project("a")
        first = live_runs.start_run(a, tool="t", role="implementer", wo="WO-1", env=CLAUDE)
        left = live_runs.child_env(first, dict(CODEX), root=a, scope=a)
        live_runs.end_run(first, status="ok")
        late = live_runs.start_run(a, tool="t", role="implementer", wo="WO-2", env=left)
        self.assertEqual([r["run"] for r in board.read_state(a, session=S1)["runs"]], [first])
        self.assertEqual([r["run"] for r in board.read_state(a, session=S2)["runs"]], [late])

    def test_new_question_in_a_quiet_project_is_listed(self) -> None:
        a, b = self.project("a"), self.project("b")
        self.run_in(b, CLAUDE)
        f = live_runs.live_runs_path(b)
        f.write_text(f.read_text(encoding="utf-8").replace(datetime.now(timezone.utc).strftime("%Y-"), "2020-"), encoding="utf-8")
        self.assertEqual([p["name"] for p in board.read_state(a)["projects"]], ["a"])
        (b / "reports").mkdir()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (b / "reports/events.jsonl").write_text(json.dumps({"kind": "human_wait_start", "stage": "H3", "wo": "W", "ts": now}) + "\n", encoding="utf-8")
        got = {p["name"]: (p["todo"], p["todo_last"]) for p in board.read_state(a)["projects"]}
        self.assertEqual(got, {"a": (0, None), "b": (1, now)})

    def test_project_that_comes_back_is_found_again(self) -> None:
        a, z = self.project("a"), self.project("z")
        self.run_in(z, CLAUDE)
        pid = live_runs.live_runs_path(z).parent.name
        z.rename(self.top / "away")
        self.assertEqual([p["name"] for p in board.read_state(a)["projects"]], ["a"])
        (self.top / "away").rename(z)
        self.assertEqual(board.read_state(a, project=pid)["project"], "z")

    def test_temp_and_invalid_project_notes_are_cached_without_rereading(self) -> None:
        a = self.project("home")
        tmp = self.project("Temp/scratch")
        gone = self.project("gone-temp")
        for root in (a, tmp, gone):
            self.run_in(root, CLAUDE)
        gone.rename(self.top / "gone-away")
        bad_dir = self.top / "home/.agent-harness/live/bad-json"
        bad_dir.mkdir(parents=True)
        bad_note = bad_dir / "project.json"
        bad_note.write_text("{broken", encoding="utf-8")
        tmp_note = live_runs.live_runs_path(tmp).with_name("project.json")
        gone_note = live_runs.live_runs_path(gone).with_name("project.json")

        board._ROOTS.clear()
        self.assertEqual(set(board._known_projects()), {live_runs.live_runs_path(a).parent.name})

        real_read = Path.read_text
        reads: list[Path] = []

        def spy_read(self_path: Path, *args: object, **kwargs: object) -> str:
            reads.append(self_path)
            return real_read(self_path, *args, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(Path, "read_text", spy_read):
            got = board._known_projects()
        self.assertEqual(set(got), {live_runs.live_runs_path(a).parent.name})
        self.assertNotIn(tmp_note, reads)
        self.assertNotIn(bad_note, reads)
        self.assertNotIn(gone_note, reads)

        # Returning non-temp project is rediscovered without re-reading project.json
        (self.top / "gone-away").rename(gone)
        reads.clear()
        with mock.patch.object(Path, "read_text", spy_read):
            got_back = board._known_projects()
        self.assertIn(live_runs.live_runs_path(gone).parent.name, got_back)
        self.assertNotIn(gone_note, reads)

    def test_temp_norm_path_oserror_does_not_poison_project_cache(self) -> None:
        a = self.project("home-safe")
        tmp = self.project("Temp/flaky")
        for root in (a, tmp):
            self.run_in(root, CLAUDE)
        tmp_pid = live_runs.live_runs_path(tmp).parent.name
        tmp_note = live_runs.live_runs_path(tmp).with_name("project.json")
        real_norm = board._norm_path
        failed = {"done": False}

        def flaky_norm(path: Path | str) -> Path:
            if not failed["done"] and Path(path) == tmp:
                failed["done"] = True
                raise OSError("transient resolve error")
            return real_norm(path)

        board._ROOTS.clear()
        with mock.patch.object(board, "_norm_path", side_effect=flaky_norm):
            first = board._known_projects()
        self.assertNotIn(tmp_pid, first)
        self.assertNotIn(tmp_note, board._ROOTS)

        second = board._known_projects()
        self.assertNotIn(tmp_pid, second)
        self.assertIn(tmp_note, board._ROOTS)

        real_read = Path.read_text
        reads: list[Path] = []

        def spy_read(self_path: Path, *args: object, **kwargs: object) -> str:
            reads.append(self_path)
            return real_read(self_path, *args, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(Path, "read_text", spy_read):
            third = board._known_projects()
        self.assertNotIn(tmp_pid, third)
        self.assertNotIn(tmp_note, reads)

    def test_chosen_old_session_stays_in_the_list(self) -> None:
        a = self.project("a")
        self.run_in(a, CLAUDE)
        f = live_runs.live_runs_path(a)
        f.write_text(f.read_text(encoding="utf-8").replace(datetime.now(timezone.utc).strftime("%Y-"), "2020-"), encoding="utf-8")
        self.run_in(a, CODEX)
        ids = lambda **kw: {s["id"] for s in board.read_state(a, **kw)["projects"][0]["sessions"]}  # noqa: E731
        self.assertEqual((ids(), ids(session=S1)), ({S2}, {S1, S2}))

    def test_list_is_capped_but_keeps_the_opened_and_the_chosen(self) -> None:
        roots = [self.project(f"p{k}") for k in range(6)]
        for k, root in enumerate(roots):
            self.run_in(root, CLAUDE)
            os.utime(live_runs.live_runs_path(root), (2e9 + k, 2e9 + k))
        with mock.patch.object(board, "MAX_PROJECTS", 4):
            s = board.read_state(roots[0], project=live_runs.live_runs_path(roots[1]).parent.name)
        self.assertEqual({p["name"] for p in s["projects"]}, {"p0", "p1", "p4", "p5"})

    def test_unchanged_records_are_not_counted_again(self) -> None:
        a = self.project("a")
        run = self.run_in(a, CLAUDE, "WO-1", done=False)
        board.read_state(a)
        with mock.patch.object(board, "_digest", side_effect=AssertionError("다시 셈")):
            self.assertEqual(board.read_state(a)["projects"][0]["running"], 1)
            self.assertEqual(board.read_state(a, alive=lambda *_: False)["projects"][0]["running"], 0)
        live_runs.end_run(run, status="ok")
        self.assertEqual(board.read_state(a)["projects"][0]["running"], 0)

    def test_project_note_pointing_elsewhere_is_ignored(self) -> None:
        a, b, x = self.project("a"), self.project("b"), self.project("x")
        self.run_in(b, CLAUDE)
        live_runs.live_runs_path(b).with_name("project.json").write_text(json.dumps({"root": str(x)}), encoding="utf-8")
        self.assertEqual([p["name"] for p in board.read_state(a)["projects"]], ["a"])

    def test_codex_title_of_another_session_is_not_used(self) -> None:
        index = self.top / "home/.codex/session_index.jsonl"
        index.parent.mkdir(parents=True)
        index.write_text(json.dumps({"id": S2, "thread_name": "맞음"}, ensure_ascii=False) + "\n" + json.dumps({"id": S1, "thread_name": f"{S2} 이야기"}, ensure_ascii=False) + "\n", encoding="utf-8")
        self.assertEqual(board._title("codex", S2), "맞음")

    def test_session_title_only_and_never_the_talk(self) -> None:
        a = self.project("a")
        self.run_in(a, CLAUDE)
        self.run_in(a, CODEX)
        talk = self.top / "home/.claude/projects/x" / f"{S1}.jsonl"
        talk.parent.mkdir(parents=True)
        rows = [{"type": "ai-title", "aiTitle": "자동"}, {"type": "custom-title", "customTitle": "내  이름"}, {"type": "ai-title", "aiTitle": "자동 2"},
                {"type": "user", "message": 'PRIVATE "custom-title"'}]
        talk.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows) + '{"custom-title" 깨진 줄\n', encoding="utf-8")
        s = board.read_state(a)
        self.assertEqual({x["tool"]: x["title"] for x in s["projects"][0]["sessions"]}, {"claude": "내 이름", "codex": None})
        self.assertNotIn("PRIVATE", json.dumps(s, ensure_ascii=False))
        self.assertNotIn("내 이름", live_runs.live_runs_path(a).read_text(encoding="utf-8"))

    def test_odd_session_numbers_are_not_kept(self) -> None:
        a = self.project("a")
        self.run_in(a, {"CLAUDE_CODE_SESSION_ID": "../../secret"})
        self.assertIsNone(json.loads(live_runs.live_runs_path(a).read_text(encoding="utf-8").splitlines()[0])["lead"])


class OneServer(Case):
    def serve(self, root: Path, *ports: int) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out):
            code = board.serve(root, open_browser=False, ports=ports)
        return code, out.getvalue()

    def test_second_board_joins_the_first(self) -> None:
        a, b = self.project("a"), self.project("b")
        srv = board.make_server(a)
        self.addCleanup(srv.server_close)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        code, said = self.serve(b, port)
        pid = live_runs.live_runs_path(b).parent.name
        self.assertEqual(code, 0)
        self.assertIn(f"http://127.0.0.1:{port}/#p={pid}", said)
        self.assertIn("이미 켜져 있는", said)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/state.json?p={pid}&s=x") as res:
            self.assertEqual(json.loads(res.read())["project"], "b")  # 아직 실행이 없는 프로젝트도 열린다

    def test_other_program_on_the_port_is_left_alone_and_still_one_board(self) -> None:
        class Other(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"app": "something else"}')

            def log_message(self, *a: object) -> None:
                return

        a, b = self.project("a"), self.project("b")
        other = http.server.HTTPServer(("127.0.0.1", 0), Other)
        with contextlib.closing(socket.create_server(("127.0.0.1", 0))) as sock:
            free = sock.getsockname()[1]
        ports = (other.server_address[1], free)
        self.addCleanup(other.server_close)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.shutdown)
        srv, port = board._open_or_join(a, ports)
        assert srv is not None
        self.addCleanup(srv.server_close)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.assertEqual(port, free)
        code, said = self.serve(b, *ports)
        self.assertEqual((code, f":{free}/#p=" in said, "이미 켜져 있는" in said), (0, True, True))


class Starting(Case):
    def test_board_that_is_still_starting_or_moved_is_joined(self) -> None:
        a, b = self.project("a"), self.project("b")
        with contextlib.closing(socket.create_server(("127.0.0.1", 0))) as x, contextlib.closing(socket.create_server(("127.0.0.1", 0))) as y:
            first, second = x.getsockname()[1], y.getsockname()[1]
        srv = board.make_server(a, port=second)
        self.addCleanup(srv.server_close)
        later = threading.Timer(1.6, srv.serve_forever)
        later.daemon = True
        later.start()
        self.addCleanup(srv.shutdown)
        self.assertEqual(board._open_or_join(b, (second,)), (None, second))  # 포트만 잡고 아직 답하지 못한다
        self.assertEqual(board._open_or_join(b, (first, second)), (None, second))  # 앞 번호가 비어 있어도 떠 있는 것을 쓴다

    def test_it_answers_before_the_browser_opens(self) -> None:
        a, seen = self.project("a"), []

        def browser(url: str) -> None:
            port = int(url.split(":")[2].split("/")[0])
            seen.append(board._already_open(port))
            raise KeyboardInterrupt

        with redirect_stdout(io.StringIO()), mock.patch.object(board.webbrowser, "open", browser):
            self.assertEqual(board.serve(a, ports=(0,)), 0)
        self.assertEqual(seen, [True])


class Streak(Case):
    def test_streak_is_shown_until_a_review_passes(self) -> None:
        def seen(*ends: tuple) -> dict | None:
            runs: list = []
            for k, (n, advice, status) in enumerate(ends):
                runs += [start(f"r{k}", 90 - k * 10, role="reviewer"), end(f"r{k}", 85 - k * 10, status, note="REVISE", streak=n, advice=advice)]
            return state(runs)["streak"]

        self.assertIsNone(seen((1, None, "fail")))
        self.assertEqual(seen((1, None, "fail"), (2, "redesign", "fail")), {"wo": "WO-1", "count": 2, "advice": "redesign"})
        self.assertEqual((seen((5, "ask_user", "fail")) or {}).get("advice"), "ask_user")
        self.assertIsNone(seen((5, "ask_user", "fail"), (0, None, "ok")))
        self.assertIsNone(state([start("r", 9, role="reviewer"), end("r", 8, "fail", streak="x")])["streak"])

    def test_warning_is_on_top_of_the_review_result(self) -> None:
        ws = self.project("ws")
        fake = self.top / "fake.py"
        fake.write_text("import sys, pathlib\npathlib.Path(sys.argv[sys.argv.index('-o') + 1]).write_text('지적\\nVERDICT: ' + open(sys.argv[0] + '.say').read() + '\\n', encoding='utf-8')\n", encoding="utf-8")
        (self.top / "p.md").write_text("봐라", encoding="utf-8")
        texts = []
        for n, say in enumerate(("REVISE", "REVISE", "PASS"), 1):
            (self.top / "fake.py.say").write_text(say, encoding="utf-8")
            out = self.top / f"WO-7-r{n}.md"
            p = subprocess.run([sys.executable, str(ROOT / "adapters/tools/review_run.py"), "--agent", "codex", "--bin", str(fake), "--model", "m",
                                "--prompt-file", str(self.top / "p.md"), "--out", str(out), "--cwd", str(ws)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            texts.append(out.read_text(encoding="utf-8"))
        self.assertEqual([t.startswith("> [하네스 경고] ") for t in texts], [False, True, False])
        self.assertTrue(texts[1].endswith("지적\nVERDICT: REVISE\n"))
        status = json.loads((self.top / "WO-7-r2.md.status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["out_bytes"], (self.top / "WO-7-r2.md").stat().st_size)
        ends = [r for r in map(json.loads, live_runs.live_runs_path(ROOT).read_text(encoding="utf-8").splitlines()) if r["ev"] == "end"]
        self.assertEqual([(r["streak"], r["advice"]) for r in ends], [(1, None), (2, "redesign"), (0, None)])


class Evidence(Case):
    def test_failed_warning_never_harms_the_review(self) -> None:
        out = self.top / "r.md"
        out.write_bytes("지적\nVERDICT: REVISE\n".encode())
        for name in ("open", "read_bytes"):
            with mock.patch.object(Path, name, side_effect=OSError("disk full")):
                review_run._warn_on_top(out, 3, "redesign")
        with mock.patch.object(os, "replace", side_effect=OSError("busy")):
            review_run._warn_on_top(out, 3, "redesign")
        self.assertEqual(out.read_bytes().decode(), "지적\nVERDICT: REVISE\n")
        self.assertEqual([p.name for p in self.top.glob("r.md*")], ["r.md"])


class Leftovers(unittest.TestCase):
    def test_python_module_is_not_a_model(self) -> None:
        f = delegate_feedback._literal_worker_model
        self.assertEqual([f(["python", "-u", "-m", "worker"]), f(["C:\\py\\python3.12.exe", "-m", "w", "--model", "x"]), f(["codex", "exec", "-m", "gpt"]),
                          f(["python", "-m", "worker", "-m", "gpt"]), f(["py", "w.py", "-m", "gpt"])], ["", "x", "gpt", "gpt", "gpt"])

    def test_delegated_merge_also_reaches_the_last_station(self) -> None:
        ev = [{"kind": "human_wait_end", "stage": "MERGE", "wo": "WO-1", "ts": h251.ts(10), "delegated": True}]
        got = state([start("r", 60, role="reviewer"), end("r", 30)], ev)
        self.assertEqual((got["stage"]["current"], got["human"]["answers"], got["human"]["delegated"]), ("merge", 0, 1))

    def test_known_tools(self) -> None:
        self.assertEqual([run_tokens.known_tool(a) for a in (["claude", "-p"], ["C:\\x\\agy.exe"], ["python", "claude"], [])], [True, True, False, False])


class RetentionDays(Case):
    def test_read_state_and_build_state_respect_days(self) -> None:
        a = self.project("a")
        old_s = "cccccccc-1111-4222-8333-444444444444"
        new_s = "dddddddd-1111-4222-8333-444444444444"
        now = datetime.now(timezone.utc).replace(microsecond=0)
        old_ts = (now - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        new_ts = (now - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        f = live_runs.live_runs_path(a)
        f.parent.mkdir(parents=True, exist_ok=True)
        recs = [
            {"ev": "start", "run": "old1111111111111", "ts": old_ts, "tool": "t", "role": "implementer", "wo": "WO-OLD", "lead": {"tool": "codex", "id": old_s}},
            {"ev": "end", "run": "old1111111111111", "ts": old_ts, "status": "ok"},
            {"ev": "start", "run": "new1111111111111", "ts": new_ts, "tool": "t", "role": "implementer", "wo": "WO-NEW", "lead": {"tool": "codex", "id": new_s}},
            {"ev": "end", "run": "new1111111111111", "ts": new_ts, "status": "ok"},
        ]
        f.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
        (a / "reports").mkdir(exist_ok=True)
        wait_2d = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        (a / "reports/events.jsonl").write_text(json.dumps({"kind": "human_wait_start", "stage": "H3", "wo": "WO-W", "ts": wait_2d}) + "\n", encoding="utf-8")

        s1 = board.read_state(a, now=now, days=1)
        s14 = board.read_state(a, now=now, days=14)
        self.assertEqual(s1["days"], 1)
        self.assertEqual(s14["days"], 14)
        self.assertEqual({x["id"] for x in s1["projects"][0]["sessions"]}, {new_s})
        self.assertEqual({x["id"] for x in s14["projects"][0]["sessions"]}, {new_s, old_s})
        self.assertTrue(s1["todo"][0]["old"])
        self.assertFalse(s14["todo"][0]["old"])

        with mock.patch.dict(os.environ, {"HARNESS_BOARD_DAYS": "30"}):
            s_env = board.read_state(a, now=now)
        self.assertEqual(s_env["days"], 30)

        srv = board.make_server(a, days=14)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            conn.request("GET", "/state.json?days=2")
            res = conn.getresponse()
            body = json.loads(res.read().decode("utf-8"))
            self.assertEqual((res.status, body["days"]), (200, 2))
            self.assertEqual({x["id"] for x in body["projects"][0]["sessions"]}, {new_s})
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cli_days_validation_rejects_out_of_range(self) -> None:
        a = self.project("a")
        for bad in ("0", "999"):
            err = io.StringIO()
            with redirect_stderr(err):
                code = board.main([str(a), "--no-open", "--days", bad])
            self.assertEqual(code, 2, err.getvalue())


if __name__ == "__main__":
    unittest.main()
