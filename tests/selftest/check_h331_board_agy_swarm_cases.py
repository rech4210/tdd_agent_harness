"""하네스 자기 검사: AGY 오케스트레이션 세션 접기 · 확정 소속 집계 · 미소속 묶음 · build_first 현황판 (WO-H331)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "harness"))
sys.path.insert(0, str(ROOT / "board"))
sys.dont_write_bytecode = True

import board  # noqa: E402
import board_agy  # noqa: E402
import board_items  # noqa: E402
import live_runs  # noqa: E402

NOW = datetime(2026, 12, 30, 16, 20, 0, tzinfo=timezone.utc)


def _make_app_db(db_path: Path, rows: list[tuple]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                step_count INTEGER NOT NULL DEFAULT 0,
                last_modified_time TEXT NOT NULL,
                workspace_uris TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT '',
                agent_name TEXT NOT NULL DEFAULT '',
                parent_conversation_id TEXT NOT NULL DEFAULT '',
                nesting_depth INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            "CREATE TABLE conversation_parents (conversation_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL)"
        )
        for row in rows:
            conn.execute(
                "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
                row,
            )
            if row[7]:
                conn.execute("INSERT INTO conversation_parents VALUES (?,?)", (row[0], row[7]))
        conn.commit()
    finally:
        conn.close()


class BoardAgySwarmTests(unittest.TestCase):
    def test_lead_prefers_root_over_subagent_id(self) -> None:
        root_id = "11111111-1111-4111-8111-111111111111"
        sub_id = "22222222-2222-4222-8222-222222222222"
        agy_id = "33333333-3333-4333-8333-333333333333"
        self.assertEqual(
            live_runs._lead({
                "ANTIGRAVITY_ROOT_CONVERSATION_ID": root_id,
                "ANTIGRAVITY_CONVERSATION_ID": sub_id,
            }),
            {"tool": "agy", "id": root_id},
        )
        # Explicit AGY_CONVERSATION_ID still beats ANTIGRAVITY_ROOT_CONVERSATION_ID
        self.assertEqual(
            live_runs._lead({
                "AGY_CONVERSATION_ID": agy_id,
                "ANTIGRAVITY_ROOT_CONVERSATION_ID": root_id,
            }),
            {"tool": "agy", "id": agy_id},
        )
        # start_run records sub_session when root != sub
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            repo.mkdir()
            env = {
                "HARNESS_LIVE_DIR": str(Path(td) / "live"),
                "ANTIGRAVITY_ROOT_CONVERSATION_ID": root_id,
                "ANTIGRAVITY_CONVERSATION_ID": sub_id,
            }
            rid = live_runs.start_run(repo, tool="run_gates", role="gate", env=env)
            live_runs.end_run(rid, status="ok", env=env)
            lines = live_runs.live_runs_path(repo, env=env).read_text(encoding="utf-8").splitlines()
            start = json.loads(lines[0])
            self.assertEqual(start["lead"], {"tool": "agy", "id": root_id})
            self.assertEqual(start["sub_session"], sub_id)

    def test_deterministic_ownership_no_guessing_and_grouped_unowned(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            repo = top / "sample_app"
            repo.mkdir()
            (repo / ".git" / "logs" / "refs" / "heads").mkdir(parents=True)
            merge_ts = int((NOW - timedelta(minutes=30)).timestamp())
            unmatched_ts = int((NOW - timedelta(minutes=20)).timestamp())
            (repo / ".git" / "logs" / "refs" / "heads" / "main").write_text(
                f"{'0'*40} {'a'*40} Dev <d@example.invalid> {merge_ts} +0000\t"
                f"merge exp/smart-search: Merge made by the 'ort' strategy.\n"
                f"{'a'*40} {'b'*40} Dev <d@example.invalid> {unmatched_ts} +0000\t"
                f"commit (merge): Merge branch 'exp/solo-card': 빠른 카드 추가\n",
                encoding="utf-8",
                newline="\n",
            )
            root_id = "aaaaaaaa-1111-4111-8111-111111111111"
            child_owned = "11111111-2222-4111-8111-111111111111"
            child_sub = "22222222-2222-4111-8111-111111111111"
            child_exp_lookalike = "bbbbbbbb-1111-4111-8111-111111111111"
            child_wo_lookalike = "cccccccc-1111-4111-8111-111111111111"
            child_mon = "eeeeeeee-1111-4111-8111-111111111111"
            ws_uri = repo.resolve().as_uri()
            db_path = top / "agy" / "conversation_summaries.db"
            _make_app_db(db_path, [
                (root_id, "샘플앱", 500, "2026-12-30 16:10:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                (child_owned, "", 60, "2026-12-30 15:50:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "persist-r1", root_id, 1),
                (child_sub, "", 55, "2026-12-30 15:52:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "domain-r2", root_id, 1),
                (child_exp_lookalike, "", 80, "2026-12-30 15:40:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "smart-search", root_id, 1),
                (child_wo_lookalike, "", 40, "2026-12-30 15:20:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "wo42-fixer", root_id, 1),
                (child_mon, "", 99, "2026-12-30 16:18:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "monitor", root_id, 1),
            ])
            live_dir = top / "live"
            with mock.patch.dict(os.environ, {"HARNESS_AGY_DB": str(db_path), "HARNESS_LIVE_DIR": str(live_dir)}):
                board_agy._APP_CACHE.clear()
                board_agy._CREATED_CACHE.clear()
                self.assertEqual(board_agy.resolve_root(child_owned), root_id)
                self.assertEqual(board_agy.find_title(child_owned), "샘플앱")

                # Unrelated repo preserves exact raw_runs object identity
                unrelated = top / "other_app"
                unrelated.mkdir()
                plain_raw = [
                    {"v": 1, "ev": "start", "run": "p1", "parent": None,
                     "ts": "2026-12-30T15:00:00Z", "tool": "run_gates", "role": "gate",
                     "wo": "WO-1", "lead": {"tool": "claude", "id": "c-1"}, "pid": 1, "pid_started": "1"},
                ]
                same_out, t0, c0, w0 = board_agy.augment_project(unrelated, plain_raw, NOW)
                self.assertIs(same_out, plain_raw)
                self.assertEqual((t0, c0, w0), ({}, {}, {}))

                raw = [
                    # Deterministic ownership via lead.id == child_owned
                    {"v": 1, "ev": "start", "run": "r100000000000001", "parent": None,
                     "ts": "2026-12-30T15:49:00Z", "tool": "run_gates", "role": "gate",
                     "wo": "WO-R1", "lead": {"tool": "agy", "id": child_owned}, "pid": 1, "pid_started": "1"},
                    {"v": 1, "ev": "end", "run": "r100000000000001", "ts": "2026-12-30T15:49:10Z",
                     "status": "ok", "tokens": None, "note": "PARTIAL PASS", "prelim": False, "failed": []},
                    # Deterministic ownership via sub_session == child_sub
                    {"v": 1, "ev": "start", "run": "r100000000000002", "parent": None,
                     "ts": "2026-12-30T15:51:00Z", "tool": "run_gates", "role": "gate",
                     "wo": "WO-R2", "lead": {"tool": "agy", "id": root_id}, "sub_session": child_sub,
                     "pid": 1, "pid_started": "1"},
                    {"v": 1, "ev": "end", "run": "r100000000000002", "ts": "2026-12-30T15:51:10Z",
                     "status": "ok", "tokens": None, "note": "PARTIAL PASS", "prelim": False, "failed": []},
                    # Real run already tagged with exp/smart-search must not get a duplicate synthetic run
                    {"v": 1, "ev": "start", "run": "r100000000000003", "parent": None,
                     "ts": "2026-12-30T15:39:00Z", "tool": "run_gates", "role": "gate",
                     "wo": "exp/smart-search", "lead": {"tool": "agy", "id": root_id}, "pid": 1, "pid_started": "1"},
                    {"v": 1, "ev": "end", "run": "r100000000000003", "ts": "2026-12-30T15:39:10Z",
                     "status": "ok", "tokens": None, "note": "SLICE PASS", "prelim": False, "failed": []},
                ]
                aug, titles, closed, workers = board_agy.augment_project(repo, raw, NOW)
                # Original raw dicts were not mutated
                self.assertEqual(raw[0]["lead"]["id"], child_owned)
                self.assertEqual(raw[0]["wo"], "WO-R1")

                starts = [r for r in aug if r.get("ev") == "start"]
                # Unowned exp/* merge has lead=None (Finding #5); all others collapse to root_id
                exp_solo_start = next(r for r in starts if r["wo"] == "exp/solo-card")
                self.assertIsNone(exp_solo_start["lead"])
                non_solo_leads = {r["lead"]["id"] for r in starts if r["wo"] != "exp/solo-card"}
                self.assertEqual(non_solo_leads, {root_id})
                by_wo: dict[str, list[dict]] = {}
                for r in starts:
                    by_wo.setdefault(r["wo"], []).append(r)

                group_wo = f"agy/{root_id[:8]}"
                # No standalone swarm/* rows, no guessed WO-42 row
                self.assertFalse(any(str(k).startswith("swarm/") for k in by_wo))
                self.assertNotIn("WO-42", by_wo)
                # Owned workers counted only, no synthetic ok runs added to WO-R1/WO-R2
                self.assertEqual(len(by_wo["WO-R1"]), 1)
                self.assertEqual(len(by_wo["WO-R2"]), 1)
                self.assertEqual(workers["WO-R1"], 1)
                self.assertEqual(workers["WO-R2"], 1)
                # Existing exp/smart-search did not get a duplicate synthetic run
                self.assertEqual(len(by_wo["exp/smart-search"]), 1)
                self.assertEqual(len(by_wo["exp/solo-card"]), 1)
                # Unowned workers (smart-search lookalike + wo42-fixer lookalike; monitor skipped) grouped into 1 row
                self.assertEqual(len(by_wo[group_wo]), 1)
                self.assertEqual(workers[group_wo], 2)
                self.assertEqual(titles[group_wo], "딸린 작업 2개 · 샘플앱")
                self.assertEqual(titles["exp/solo-card"], "빠른 카드 추가")
                self.assertIn("exp/smart-search", closed)

                st = board.build_state(aug, [], NOW, alive=lambda *_: False, titles=titles, closed=closed, workers=workers)
                items = {i["wo"]: i for i in st["items"]}
                self.assertEqual(items["exp/smart-search"]["state"], "done")
                self.assertEqual(items["exp/solo-card"]["state"], "done")
                self.assertEqual(items["WO-R1"]["workers"], 1)
                self.assertEqual(items["WO-R2"]["workers"], 1)
                self.assertEqual(items[group_wo]["state"], "ended_unknown")
                self.assertEqual(items[group_wo]["workers"], 2)
                group_run = next(r for r in st["runs"] if r["wo"] == group_wo)
                self.assertEqual(group_run["state"], "ended_unknown")
                self.assertEqual(group_run["note"], "끝남(결과 모름)")

    def test_stale_running_and_limit_days_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            ws_uri = top.resolve().as_uri()
            db_path = top / "agy" / "conversation_summaries.db"
            r_2959 = "11111111-0000-4000-8000-000000000001"
            r_3000 = "22222222-0000-4000-8000-000000000002"
            r_3001 = "33333333-0000-4000-8000-000000000003"
            r_fut = "44444444-0000-4000-8000-000000000004"
            r_empty_recent = "55555555-0000-4000-8000-000000000005"
            r_empty_old = "66666666-0000-4000-8000-000000000006"
            r_7d = "77777777-0000-4000-8000-000000000007"
            r_7d1 = "88888888-0000-4000-8000-000000000008"
            # NOW = 2026-12-30 16:20:00Z
            _make_app_db(db_path, [
                (r_2959, "직전", 10, "2026-12-30 15:50:01+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                ("bbbbbbbb-0000-4000-8000-000000000001", "", 5, "2026-12-30 15:50:01+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_RUNNING", "w-2959", r_2959, 1),
                (r_3000, "정각", 10, "2026-12-30 15:50:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                ("bbbbbbbb-0000-4000-8000-000000000002", "", 5, "2026-12-30 15:50:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_RUNNING", "w-3000", r_3000, 1),
                (r_3001, "초과", 10, "2026-12-30 15:49:59+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                ("bbbbbbbb-0000-4000-8000-000000000003", "", 5, "2026-12-30 15:49:59+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_RUNNING", "w-3001", r_3001, 1),
                (r_fut, "미래", 10, "2026-12-30 17:20:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                ("bbbbbbbb-0000-4000-8000-000000000004", "", 5, "2026-12-30 17:20:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_RUNNING", "w-fut", r_fut, 1),
                (r_empty_recent, "빈시각최근", 10, "2026-12-30 16:10:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                ("bbbbbbbb-0000-4000-8000-000000000005", "", 5, "", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_RUNNING", "w-empty-ok", r_empty_recent, 1),
                (r_empty_old, "빈시각오래됨", 10, "2026-12-20 16:15:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                ("bbbbbbbb-0000-4000-8000-000000000006", "", 5, "", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_RUNNING", "w-empty-old", r_empty_old, 1),
                (r_7d, "7일정각", 10, "2026-12-23 16:20:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                ("bbbbbbbb-0000-4000-8000-000000000007", "", 5, "2026-12-23 16:20:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_RUNNING", "w-7d", r_7d, 1),
                (r_7d1, "7일초과", 10, "2026-12-23 16:19:59+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                ("bbbbbbbb-0000-4000-8000-000000000008", "", 5, "2026-12-23 16:19:59+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_RUNNING", "w-7d1", r_7d1, 1),
            ])
            with mock.patch.dict(os.environ, {"HARNESS_AGY_DB": str(db_path)}):
                board_agy._APP_CACHE.clear()
                board_agy._CREATED_CACHE.clear()
                aug, titles, closed, workers = board_agy.augment_project(top, [], NOW, limit_days=7)
                st = board.build_state(aug, [], NOW, alive=lambda *_: False, titles=titles, closed=closed, workers=workers)
                items = {i["wo"]: i for i in st["items"]}
                self.assertEqual(items[f"agy/{r_2959[:8]}"]["state"], "running")
                self.assertEqual(items[f"agy/{r_3000[:8]}"]["state"], "ended_unknown")
                self.assertEqual(items[f"agy/{r_3001[:8]}"]["state"], "ended_unknown")
                self.assertEqual(items[f"agy/{r_fut[:8]}"]["state"], "ended_unknown")
                self.assertEqual(items[f"agy/{r_empty_recent[:8]}"]["state"], "ended_unknown")
                self.assertNotIn(f"agy/{r_empty_old[:8]}", items)
                self.assertEqual(items[f"agy/{r_7d[:8]}"]["state"], "ended_unknown")
                self.assertNotIn(f"agy/{r_7d1[:8]}", items)

    def test_build_first_g3_not_return_and_flow_close_persists(self) -> None:
        # Both structured note and legacy note=None cases (Findings #1 & #2)
        for g3_note, partial_note in (("SLICE FAIL", "PARTIAL PASS"), (None, None)):
            runs = [
                {"v": 1, "ev": "start", "run": "f1", "parent": None, "ts": "2026-12-30T13:00:00Z",
                 "tool": "run_gates", "role": "gate", "wo": "WO-53", "task": "게이트 판정 · G1,G2,G3", "pid": 1, "pid_started": "1"},
                {"v": 1, "ev": "end", "run": "f1", "ts": "2026-12-30T13:00:30Z", "status": "fail",
                 "note": g3_note, "failed": [{"id": "G3", "name": "cov", "cases": None, "env": False}]},
                {"v": 1, "ev": "start", "run": "f2", "parent": None, "ts": "2026-12-30T13:10:00Z",
                 "tool": "run_gates", "role": "gate", "wo": "WO-53", "task": "게이트 판정 · G1", "pid": 1, "pid_started": "1"},
                {"v": 1, "ev": "end", "run": "f2", "ts": "2026-12-30T13:10:01Z", "status": "ok",
                 "note": partial_note, "failed": []},
            ]
            events = [
                {"ts": "2026-12-30T12:55:00Z", "kind": "flow", "step": "start", "wo": "WO-53"},
                {"ts": "2026-12-30T13:05:00Z", "kind": "flow", "step": "close", "wo": "WO-53"},
            ]
            st = board.build_state(runs, events, NOW, alive=lambda *_: False, chart="flow", show_done=True)
            it = st["items"][0]
            self.assertEqual(it["state"], "done")
            self.assertEqual(st["stage"]["done"], True)
            self.assertEqual(st["stage"]["returns"], 0)
            self.assertEqual(st["totals"]["caught"], 0)
            self.assertEqual(st["runs"][0]["stage"], "check")
            self.assertTrue(st["runs"][0].get("info_only"))
            # Open G3-only fail must not become stuck/returned or chart back=True
            st_open = board.build_state(runs[:2], events[:1], NOW, alive=lambda *_: False, chart="flow")
            self.assertNotIn(st_open["items"][0]["state"], ("stuck", "returned"))
            self.assertEqual(st_open["stage"]["returns"], 0)
            f1_star = next(r for g in st_open["chart"]["groups"] for r in g["runs"] if r["run"] == "f1")
            self.assertFalse(f1_star["back"])
            # Post-close partial gate with NO pre-close runs still stays done
            st_only_post = board.build_state(runs[2:], events, NOW, alive=lambda *_: False)
            self.assertEqual(st_only_post["items"][0]["state"], "done")
            self.assertTrue(st_only_post["stage"]["done"])

    def test_sidebar_running_exp_unowned_wal_ro_reflog_corrupt_and_prefix_collision(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            repo = top / "app_repo"
            repo.mkdir()
            (repo / ".git" / "logs" / "refs" / "heads").mkdir(parents=True)
            good_ts = int((NOW - timedelta(minutes=20)).timestamp())
            (repo / ".git" / "logs" / "refs" / "heads" / "main").write_text(
                f"{'0'*40} {'a'*40} Dev <d@example.invalid> 1715555555555 +0000\t"
                f"merge exp/bad-ts: Fast-forward\n"
                f"{'a'*40} {'b'*40} Dev <d@example.invalid> {good_ts} +0000\t"
                f"merge exp/good-ts: Fast-forward\n",
                encoding="utf-8",
                newline="\n",
            )
            ws_uri = repo.resolve().as_uri()
            db_dir = top / "agy"
            db_path = db_dir / "conversation_summaries.db"
            db_dir.mkdir(parents=True, exist_ok=True)
            # Create WAL-mode DB and close cleanly (no -wal/-shm left behind) — Finding #6
            r1 = "00000007-0000-4000-8000-000000000001"
            r2 = "00000007-0000-4000-8000-000000000002"
            c1 = "cccccccc-0000-4000-8000-000000000001"
            c2 = "cccccccc-0000-4000-8000-000000000002"
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.close()
            _make_app_db(db_path, [
                (r1, "루트1", 10, "2026-12-30 16:10:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                (r2, "루트2", 10, "2026-12-30 16:18:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                (c1, "", 5, "2026-12-30 16:18:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_RUNNING", "w1", r1, 1),
                (c2, "", 5, "2026-12-30 16:00:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "w2", r2, 1),
            ])
            # Ensure clean WAL checkpoint (no sidecar files before reading)
            for side in ("conversation_summaries.db-wal", "conversation_summaries.db-shm"):
                (db_dir / side).unlink(missing_ok=True)
            live_dir = top / "live"
            with mock.patch.dict(os.environ, {"HARNESS_AGY_DB": str(db_path), "HARNESS_LIVE_DIR": str(live_dir)}):
                board_agy._APP_CACHE.clear()
                board_agy._CREATED_CACHE.clear()
                board_agy._REFLOG_EXP_CACHE.clear()
                board._DIGESTS.clear()
                st = board.read_state(repo, now=NOW, alive=lambda *_: False)
                # Finding #6: zero WAL/SHM sidecar files created
                self.assertEqual(sorted(p.name for p in db_dir.iterdir()), ["conversation_summaries.db"])
                # Finding #7: corrupt ms timestamp skipped, valid exp/* still loaded
                items = {i["wo"]: i for i in st["items"]}
                self.assertNotIn("exp/bad-ts", items)
                self.assertEqual(items["exp/good-ts"]["state"], "done")
                # Finding #8: colliding 8-char prefixes stay two distinct rows
                agy_items = [i for wo, i in items.items() if wo.startswith("agy/00000007-")]
                self.assertEqual(len(agy_items), 2)
                self.assertEqual(sorted(i["workers"] for i in agy_items), [1, 1])
                self.assertEqual(sorted(i["runs"] for i in agy_items), [1, 1])
                # Finding #4: sidebar project & session running counts see agy_running
                self.assertEqual(st["projects"][0]["running"], 1)
                sess_map = {s["id"]: s for s in st["projects"][0]["sessions"]}
                self.assertEqual(sess_map[r1]["running"], 1)
                self.assertEqual(sess_map[r2]["running"], 0)
                # Finding #5: unowned exp/good-ts does not leak into either session view
                for sid in (r1, r2):
                    st_s = board.read_state(repo, now=NOW, alive=lambda *_: False, session=sid)
                    self.assertNotIn("exp/good-ts", {i["wo"] for i in st_s["items"]})

    def test_wal_concurrent_writer_close_creates_no_sidecars(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            app_dir = top / "app"
            cli_dir = top / "cli"
            app_dir.mkdir()
            cli_dir.mkdir()
            app_db = app_dir / "conversation_summaries.db"
            cli_db = cli_dir / "conversation_summaries.db"
            rid = "99999999-0000-4000-8000-000000000001"
            cli_sid = "99999999-0000-4000-8000-000000000002"
            ws_uri = top.resolve().as_uri()

            # 1) App DB: active WAL with uncheckpointed row; close writer right before SQL query
            w_app = sqlite3.connect(app_db)
            w_app.execute("PRAGMA journal_mode=WAL")
            w_app.execute("PRAGMA wal_autocheckpoint=0")
            w_app.execute(
                """
                CREATE TABLE conversation_summaries (
                    conversation_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    step_count INTEGER NOT NULL DEFAULT 0,
                    last_modified_time TEXT NOT NULL,
                    workspace_uris TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT '',
                    agent_name TEXT NOT NULL DEFAULT '',
                    parent_conversation_id TEXT NOT NULL DEFAULT '',
                    nesting_depth INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            w_app.execute(
                "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
                (rid, "초기", 1, "2026-12-30 16:10:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
            )
            w_app.commit()
            w_app.execute(
                "UPDATE conversation_summaries SET title='월미반영' WHERE conversation_id=?",
                (rid,),
            )
            w_app.commit()
            self.assertGreater((app_dir / "conversation_summaries.db-wal").stat().st_size, 0)

            real_cm = board_agy._sqlite_ro_connection

            import contextlib

            @contextlib.contextmanager
            def close_writer_before_query(db_path: Path):
                with real_cm(db_path) as (conn, snap_key):
                    w_app.close()
                    yield conn, snap_key

            with mock.patch.dict(os.environ, {"HARNESS_AGY_DB": str(app_db)}):
                board_agy._APP_CACHE.clear()
                with mock.patch.object(board_agy, "_sqlite_ro_connection", side_effect=close_writer_before_query):
                    rows, _ = board_agy._load_app_index()
            self.assertEqual(rows[rid]["title"], "월미반영")
            self.assertEqual(sorted(p.name for p in app_dir.iterdir()), ["conversation_summaries.db"])

            # 2) CLI DB: same concurrent writer close race during find_title()
            w_cli = sqlite3.connect(cli_db)
            w_cli.execute("PRAGMA journal_mode=WAL")
            w_cli.execute("PRAGMA wal_autocheckpoint=0")
            w_cli.execute(
                "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '')"
            )
            w_cli.execute("INSERT INTO conversation_summaries VALUES (?,?)", (cli_sid, "초기제목"))
            w_cli.commit()
            w_cli.execute("UPDATE conversation_summaries SET title='최신제목' WHERE conversation_id=?", (cli_sid,))
            w_cli.commit()
            self.assertGreater((cli_dir / "conversation_summaries.db-wal").stat().st_size, 0)

            @contextlib.contextmanager
            def close_cli_writer_before_query(db_path: Path):
                with real_cm(db_path) as (conn, snap_key):
                    w_cli.close()
                    yield conn, snap_key

            with mock.patch.object(board_agy, "cli_db_path", return_value=cli_db):
                board_agy._CLI_TITLE_CACHE.clear()
                with mock.patch.object(board_agy, "_sqlite_ro_connection", side_effect=close_cli_writer_before_query):
                    got = board_agy.find_title(cli_sid)
            self.assertEqual(got, "최신제목")
            self.assertEqual(sorted(p.name for p in cli_dir.iterdir()), ["conversation_summaries.db"])

    def test_wal_checkpoint_and_reuse_during_copy_retries_cleanly(self) -> None:
        import shutil as _shutil

        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            repo = top / "repo"
            repo.mkdir()
            app_dir = top / "app"
            cli_dir = top / "cli"
            app_dir.mkdir()
            cli_dir.mkdir()
            app_db = app_dir / "conversation_summaries.db"
            cli_db = cli_dir / "conversation_summaries.db"
            rid = "77777777-0000-4000-8000-000000000001"
            cid = "77777777-0000-4000-8000-000000000002"
            cli_sid = "77777777-0000-4000-8000-000000000003"
            ws_uri = repo.resolve().as_uri()

            # 1) App DB: checkpoint + WAL reuse injected right after first main DB copy
            w_app = sqlite3.connect(app_db)
            w_app.execute("PRAGMA journal_mode=WAL")
            w_app.execute("PRAGMA wal_autocheckpoint=0")
            w_app.execute(
                """
                CREATE TABLE conversation_summaries (
                    conversation_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    step_count INTEGER NOT NULL DEFAULT 0,
                    last_modified_time TEXT NOT NULL,
                    workspace_uris TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT '',
                    agent_name TEXT NOT NULL DEFAULT '',
                    parent_conversation_id TEXT NOT NULL DEFAULT '',
                    nesting_depth INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            w_app.execute(
                "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
                (rid, "old", 1, "2026-12-30 16:10:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
            )
            w_app.commit()
            w_app.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            w_app.execute("UPDATE conversation_summaries SET title='latest' WHERE conversation_id=?", (rid,))
            w_app.execute(
                "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
                (cid, "", 5, "2026-12-30 16:12:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "child-a", rid, 1),
            )
            w_app.commit()
            self.assertGreater((app_dir / "conversation_summaries.db-wal").stat().st_size, 0)

            real_copyfile = _shutil.copyfile
            fired = {"app": False, "cli": False}

            def copy_with_app_race(src, dst, *args, **kwargs):
                res = real_copyfile(src, dst, *args, **kwargs)
                if not fired["app"] and Path(src) == app_db:
                    fired["app"] = True
                    w_app.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    w_app.execute("CREATE TABLE IF NOT EXISTS scratch (x TEXT)")
                    w_app.execute("INSERT INTO scratch VALUES ('reuse')")
                    w_app.commit()
                return res

            with mock.patch.dict(os.environ, {"HARNESS_AGY_DB": str(app_db)}):
                board_agy._APP_CACHE.clear()
                board_agy._CREATED_CACHE.clear()
                with mock.patch.object(board_agy.shutil, "copyfile", side_effect=copy_with_app_race):
                    _, titles, _, workers = board_agy.augment_project(repo, [], NOW)
            w_app.close()
            self.assertTrue(fired["app"])
            self.assertEqual(titles[f"agy/{rid[:8]}"], "딸린 작업 1개 · latest")
            self.assertEqual(workers[f"agy/{rid[:8]}"], 1)
            self.assertEqual(sorted(p.name for p in app_dir.iterdir()), ["conversation_summaries.db"])

            # 2) CLI DB: same checkpoint + WAL reuse race during find_title()
            w_cli = sqlite3.connect(cli_db)
            w_cli.execute("PRAGMA journal_mode=WAL")
            w_cli.execute("PRAGMA wal_autocheckpoint=0")
            w_cli.execute(
                "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '')"
            )
            w_cli.execute("INSERT INTO conversation_summaries VALUES (?,?)", (cli_sid, "old"))
            w_cli.commit()
            w_cli.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            w_cli.execute("UPDATE conversation_summaries SET title='latest' WHERE conversation_id=?", (cli_sid,))
            w_cli.commit()
            self.assertGreater((cli_dir / "conversation_summaries.db-wal").stat().st_size, 0)

            def copy_with_cli_race(src, dst, *args, **kwargs):
                res = real_copyfile(src, dst, *args, **kwargs)
                if not fired["cli"] and Path(src) == cli_db:
                    fired["cli"] = True
                    w_cli.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    w_cli.execute("CREATE TABLE IF NOT EXISTS scratch (x TEXT)")
                    w_cli.execute("INSERT INTO scratch VALUES ('reuse')")
                    w_cli.commit()
                return res

            with mock.patch.object(board_agy, "cli_db_path", return_value=cli_db):
                board_agy._CLI_TITLE_CACHE.clear()
                with mock.patch.object(board_agy.shutil, "copyfile", side_effect=copy_with_cli_race):
                    got = board_agy.find_title(cli_sid)
            w_cli.close()
            self.assertTrue(fired["cli"])
            self.assertEqual(got, "latest")
            self.assertEqual(sorted(p.name for p in cli_dir.iterdir()), ["conversation_summaries.db"])

    def test_commit_after_snapshot_verification_does_not_poison_cache(self) -> None:
        import contextlib

        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            repo = top / "repo"
            repo.mkdir()
            app_dir = top / "app"
            cli_dir = top / "cli"
            app_dir.mkdir()
            cli_dir.mkdir()
            app_db = app_dir / "conversation_summaries.db"
            cli_db = cli_dir / "conversation_summaries.db"
            rid = "66666666-0000-4000-8000-000000000001"
            c1 = "66666666-0000-4000-8000-000000000002"
            c2 = "66666666-0000-4000-8000-000000000003"
            cli_sid = "66666666-0000-4000-8000-000000000004"
            ws_uri = repo.resolve().as_uri()
            real_cm = board_agy._sqlite_ro_connection

            # 1) App DB: commit arrives right after snapshot verification yields (before SQL query)
            w_app = sqlite3.connect(app_db)
            w_app.execute("PRAGMA journal_mode=WAL")
            w_app.execute("PRAGMA wal_autocheckpoint=0")
            w_app.execute(
                """
                CREATE TABLE conversation_summaries (
                    conversation_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    step_count INTEGER NOT NULL DEFAULT 0,
                    last_modified_time TEXT NOT NULL,
                    workspace_uris TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT '',
                    agent_name TEXT NOT NULL DEFAULT '',
                    parent_conversation_id TEXT NOT NULL DEFAULT '',
                    nesting_depth INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            w_app.execute(
                "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
                (rid, "before", 1, "2026-12-30 16:10:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
            )
            w_app.execute(
                "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
                (c1, "", 5, "2026-12-30 16:11:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "child-1", rid, 1),
            )
            w_app.commit()

            fired = {"app": False, "cli": False}

            @contextlib.contextmanager
            def commit_after_app_verify(db_path: Path):
                with real_cm(db_path) as (conn, snap_key):
                    if not fired["app"]:
                        fired["app"] = True
                        w_app.execute("UPDATE conversation_summaries SET title='latest' WHERE conversation_id=?", (rid,))
                        w_app.execute(
                            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
                            (c2, "", 6, "2026-12-30 16:12:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "child-2", rid, 1),
                        )
                        w_app.commit()
                    yield conn, snap_key

            with mock.patch.dict(os.environ, {"HARNESS_AGY_DB": str(app_db)}):
                board_agy._APP_CACHE.clear()
                board_agy._CREATED_CACHE.clear()
                with mock.patch.object(board_agy, "_sqlite_ro_connection", side_effect=commit_after_app_verify):
                    _, t1, _, w1 = board_agy.augment_project(repo, [], NOW)
                    # Second call WITHOUT clearing cache MUST refresh to newer commit
                    _, t2, _, w2 = board_agy.augment_project(repo, [], NOW)
            w_app.close()
            self.assertEqual(t1[f"agy/{rid[:8]}"], "딸린 작업 1개 · before")
            self.assertEqual(w1[f"agy/{rid[:8]}"], 1)
            self.assertEqual(t2[f"agy/{rid[:8]}"], "딸린 작업 2개 · latest")
            self.assertEqual(w2[f"agy/{rid[:8]}"], 2)

            # 2) CLI DB: same sequence during find_title()
            w_cli = sqlite3.connect(cli_db)
            w_cli.execute("PRAGMA journal_mode=WAL")
            w_cli.execute("PRAGMA wal_autocheckpoint=0")
            w_cli.execute(
                "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '')"
            )
            w_cli.execute("INSERT INTO conversation_summaries VALUES (?,?)", (cli_sid, "before"))
            w_cli.commit()

            @contextlib.contextmanager
            def commit_after_cli_verify(db_path: Path):
                with real_cm(db_path) as (conn, snap_key):
                    if not fired["cli"]:
                        fired["cli"] = True
                        w_cli.execute("UPDATE conversation_summaries SET title='latest' WHERE conversation_id=?", (cli_sid,))
                        w_cli.commit()
                    yield conn, snap_key

            with mock.patch.object(board_agy, "cli_db_path", return_value=cli_db):
                board_agy._CLI_TITLE_CACHE.clear()
                with mock.patch.object(board_agy, "_sqlite_ro_connection", side_effect=commit_after_cli_verify):
                    first = board_agy.find_title(cli_sid)
                    second = board_agy.find_title(cli_sid)
            w_cli.close()
            self.assertEqual(first, "before")
            self.assertEqual(second, "latest")

    def test_run_gates_infers_exp_branch_for_live_wo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "rg"
            repo.mkdir()
            for cmd in (
                ["git", "init", "-q", "-b", "main"],
                ["git", "config", "user.email", "t@example.invalid"],
                ["git", "config", "user.name", "t"],
                ["git", "commit", "-q", "--allow-empty", "-m", "init"],
                ["git", "checkout", "-q", "-b", "exp/demo-feature"],
            ):
                subprocess.run(cmd, cwd=repo, check=True)
            sys.path.insert(0, str(ROOT / "harness"))
            import run_gates  # noqa: E402
            with mock.patch.object(run_gates, "ROOT", repo):
                self.assertEqual(run_gates._infer_branch_wo(), "exp/demo-feature")
            subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True)
            with mock.patch.object(run_gates, "ROOT", repo):
                self.assertEqual(run_gates._infer_branch_wo(), "")

    def test_augment_and_collapse_load_app_index_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            repo = top / "perf_app"
            repo.mkdir()
            ws_uri = repo.resolve().as_uri()
            db_path = top / "agy" / "conversation_summaries.db"
            root_id = "aaaaaaaa-0000-4000-8000-000000000001"
            child_ids = [f"bbbbbbbb-0000-4000-8000-{i:012d}" for i in range(1, 26)]
            rows = [
                (root_id, "성능앱", 100, "2026-12-30 16:15:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                *[
                    (cid, "", 10, "2026-12-30 16:10:00+00:00", json.dumps([ws_uri]), "CASCADE_RUN_STATUS_IDLE", f"w-{i}", root_id, 1)
                    for i, cid in enumerate(child_ids, 1)
                ],
            ]
            _make_app_db(db_path, rows)
            raw_runs = [
                {
                    "v": 1, "ev": "start", "run": f"r{i:015d}", "parent": None,
                    "ts": "2026-12-30T16:05:00Z", "tool": "run_gates", "role": "gate",
                    "wo": "WO-1", "lead": {"tool": "agy", "id": cid},
                    "sub_session": cid, "pid": 1, "pid_started": "1",
                }
                for i, cid in enumerate(child_ids[:5], 1)
            ]
            with mock.patch.dict(os.environ, {"HARNESS_AGY_DB": str(db_path)}):
                board_agy._APP_CACHE.clear()
                board_agy._CREATED_CACHE.clear()
                with mock.patch.object(board_agy, "_load_app_index", wraps=board_agy._load_app_index) as loader:
                    aug, _, _, workers = board_agy.augment_project(repo, raw_runs, NOW)
                    self.assertEqual(loader.call_count, 1)
                    self.assertEqual(workers["WO-1"], 5)
                    self.assertIn(f"agy/{root_id[:8]}", workers)
                    self.assertEqual(workers[f"agy/{root_id[:8]}"], 20)
                    loader.reset_mock()
                    collapsed = board_agy.collapse_leads(raw_runs)
                    self.assertEqual(loader.call_count, 1)
                    self.assertEqual({r["lead"]["id"] for r in collapsed}, {root_id})
                    self.assertTrue(any(r.get("wo") == f"agy/{root_id[:8]}" for r in aug))

    def test_is_foreign_session_and_summary_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            repo = top / "proj-a"
            other = top / "proj-b"
            repo.mkdir()
            other.mkdir()
            db_path = top / "agy" / "conversation_summaries.db"
            same_id = "11111111-2222-4333-8444-555555555551"
            foreign_id = "11111111-2222-4333-8444-555555555552"
            empty_id = "11111111-2222-4333-8444-555555555553"
            missing_id = "11111111-2222-4333-8444-555555555554"
            _make_app_db(
                db_path,
                [
                    (same_id, "로컬대화", 5, "2026-12-30 16:10:00+00:00", json.dumps([repo.resolve().as_uri()]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                    (foreign_id, "외부대화", 5, "2026-12-30 16:10:00+00:00", json.dumps([other.resolve().as_uri()]), "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                    (empty_id, "미상대화", 5, "2026-12-30 16:10:00+00:00", "[]", "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                ],
            )
            with mock.patch.dict(os.environ, {"HARNESS_AGY_DB": str(db_path)}):
                board_agy._APP_CACHE.clear()
                self.assertFalse(board_agy.is_foreign_session(repo, same_id))
                self.assertTrue(board_agy.is_foreign_session(repo, foreign_id))
                self.assertFalse(board_agy.is_foreign_session(repo, empty_id))
                self.assertFalse(board_agy.is_foreign_session(repo, missing_id))

                runs = [
                    {"ev": "start", "run": "a000000000000001", "ts": "2026-12-30T16:00:00Z", "tool": "run_gates", "role": "gate", "wo": "WO-1", "lead": {"tool": "agy", "id": same_id}},
                    {"ev": "end", "run": "a000000000000001", "ts": "2026-12-30T16:01:00Z", "status": "ok"},
                    {"ev": "start", "run": "a000000000000002", "ts": "2026-12-30T16:00:00Z", "tool": "run_gates", "role": "gate", "wo": "WO-2", "lead": {"tool": "agy", "id": foreign_id}},
                    {"ev": "end", "run": "a000000000000002", "ts": "2026-12-30T16:01:00Z", "status": "ok"},
                ]
                summ = board._summary("p", runs, [], NOW, lambda *_: False, project_root=repo)
                by_id = {s["id"]: s for s in summ["sessions"]}
                self.assertFalse(by_id[same_id]["foreign"])
                self.assertTrue(by_id[foreign_id]["foreign"])

                # Running foreign session is not flagged for folding
                runs_live = [
                    {"ev": "start", "run": "a000000000000003", "ts": "2026-12-30T16:00:00Z", "tool": "run_gates", "role": "gate", "wo": "WO-2", "lead": {"tool": "agy", "id": foreign_id}, "pid": 42, "pid_started": "x"},
                ]
                summ_live = board._summary("p2", runs_live, [], NOW, lambda *_: True, project_root=repo)
                self.assertFalse(summ_live["sessions"][0]["foreign"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
