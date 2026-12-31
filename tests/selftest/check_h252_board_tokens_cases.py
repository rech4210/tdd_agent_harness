"""WO-H252: 현황판의 토큰 · 실패 이유 · 노력 강도."""

from __future__ import annotations

import json
import os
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
for _p in (ROOT / "board", ROOT / "harness", ROOT / "adapters" / "tools", ROOT / "tests" / "selftest"):
    sys.path.insert(0, str(_p))

import board  # noqa: E402
import check_h251_live_board_cases as h251  # noqa: E402
import live_runs  # noqa: E402
import run_tokens  # noqa: E402

setUpModule = h251.setUpModule
tearDownModule = h251.tearDownModule
start, end, state = h251.start, h251.end, h251.state

T0 = datetime(2026, 12, 26, 7, 0, 0, tzinfo=timezone.utc)
SID = "01a2b155-464c-7003-8e30-3188ba0c87fd"
OTHER = "39b4a158-745b-4c24-963b-724e6b1be1ca"


def at(sec: float) -> str:
    return (T0 + timedelta(seconds=sec)).isoformat().replace("+00:00", "Z")


def write(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def count(sec: float, inp: int, cached: int, out: int) -> dict:
    return {"timestamp": at(sec), "type": "event_msg", "payload": {"type": "token_count", "info": {
        "total_token_usage": {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out}}}}


class Tokens(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CODEX_HOME", None)

    def codex(self, rows: list, sid: str = SID) -> None:
        write(self.home / ".codex/sessions/2026/12/26" / f"rollout-2026-12-26T16-00-00-{sid}.jsonl", rows)

    def agy(self, conv: str, said: str, rows: list, sec: float = 1) -> None:
        write(self.home / ".gemini/antigravity-cli/brain" / conv / ".system_generated/logs/transcript.jsonl",
              [{"type": "USER_INPUT", "created_at": at(sec), "content": f"<USER_REQUEST>\n{said}\n</USER_REQUEST>"}, *rows])

    def measure(self, agent: str, **kw: object) -> dict | None:
        return run_tokens.measure(agent, started=T0, home=self.home, **kw)  # type: ignore[arg-type]

    def test_codex_counts_only_new_tokens(self) -> None:
        self.codex([{"type": "session_meta"}, count(5, 100, 0, 5), {"type": "event_msg", "payload": {"type": "token_count", "info": None}},
                    count(9, 975149, 912350, 3736)])
        got = self.measure("codex", stderr=f"OpenAI Codex\n--------\nsession id: {SID}\n--------\n")
        self.assertEqual(got, {"input": 62799, "output": 3736, "cache_read": 912350, "total": 66535})

    def test_resumed_codex_session_counts_this_run_only(self) -> None:
        self.codex([count(-50, 1000, 400, 50), count(5, 3000, 1400, 90)])
        got = self.measure("codex", resumed=SID)
        self.assertEqual((got or {}).get("total"), (3000 - 1400 + 90) - (1000 - 400 + 50))

    def log(self, text: str) -> Path:
        path = self.home / "run.log"
        path.write_text(text, encoding="utf-8")
        return path

    def test_agy_is_found_only_by_the_number_the_tool_gave(self) -> None:
        self.agy(SID, "해라", [{"created_at": at(3), "input_tokens": 20, "output_tokens": 3, "cache_read_tokens": 900}, {"created_at": at(4), "content": "x"},
                              {"created_at": at(5), "input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 100}])
        want = {"input": 30, "output": 5, "cache_read": 1000, "total": 35}
        self.assertEqual(self.measure("agy", log=self.log(f"I1226 server.go:1563] Created conversation {SID} (backend=X)")), want)
        self.assertEqual(self.measure("agy", stdout=json.dumps({"conversation_id": SID, "status": "SUCCESS"}) + "\n"), want)
        # 번호 없이 시간 초과한 실행은 같은 지시로 함께 돈 다른 실행의 것을 가져오지 않는다
        self.assertIsNone(self.measure("agy", log=self.log("I1226 starting")))
        self.assertIsNone(self.measure("agy", stdout=f'답에 적힌 글 "conversation_id": "{SID}"'))

    def test_resumed_agy_counts_after_its_own_order_only(self) -> None:
        old = [{"created_at": at(0), "input_tokens": 100, "output_tokens": 1}]  # 앞 실행이 이번 실행과 같은 초에 끝났다
        self.agy(SID, "앞 지시", old, sec=0)
        start = T0 + timedelta(seconds=0.8)
        get = lambda: run_tokens.measure("agy", started=start, home=self.home, resumed=SID)  # noqa: E731
        self.assertIsNone(get())
        self.agy(SID, "앞 지시", [*old, {"type": "USER_INPUT", "created_at": at(3)}, {"created_at": at(4), "input_tokens": 9, "output_tokens": 1}], sec=0)
        self.assertEqual((get() or {}).get("total"), 10)

    def test_previous_run_right_before_is_not_counted(self) -> None:
        self.codex([count(-0.4, 101, 0, 0)])
        self.assertIsNone(self.measure("codex", resumed=SID))  # 이번에 쓴 기록 없음
        self.codex([count(-0.4, 101, 0, 0), count(2, 108, 0, 3)])
        self.assertEqual((self.measure("codex", resumed=SID) or {}).get("total"), 10)

    def test_slow_reading_gives_up(self) -> None:
        self.codex([count(5, 100, 0, 5)])
        gate = threading.Event()
        self.addCleanup(gate.set)
        with mock.patch.object(run_tokens, "MAX_SECONDS", 0.2), mock.patch.object(Path, "rglob", lambda *a: iter(() if gate.wait(20) else ())):
            t = time.monotonic()
            self.assertIsNone(self.measure("codex", resumed=SID))
            self.assertLess(time.monotonic() - t, 5)

    def test_claude_adds_what_it_wrote_to_the_cache(self) -> None:
        out = json.dumps({"type": "result", "usage": {"input_tokens": 5, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 7}})
        self.assertEqual(self.measure("claude", stdout='{"type":"system"}\n' + out), {"input": 105, "output": 7, "cache_read": 900, "total": 112})

    def test_unknown_is_never_a_guess_or_an_error(self) -> None:
        self.codex([{"type": "session_meta"}])
        for kw in ({}, {"resumed": SID}, {"resumed": OTHER}, {"resumed": "../../x*"}, {"log": self.home / "none"}, {"stdout": "[1]"}):
            for agent in ("codex", "agy", "claude", "my-own-tool", ""):
                self.assertIsNone(self.measure(agent, **kw), (agent, kw))
        self.codex([], sid=OTHER)
        next(self.home.rglob(f"*{OTHER}.jsonl")).write_bytes(b"\xff\xfe token_count {\n")
        self.assertIsNone(self.measure("codex", resumed=OTHER))

    def test_model_and_effort_are_read_only_from_tools_we_know(self) -> None:
        f = run_tokens.model_effort
        self.assertEqual(f(["C:\\bin\\codex.CMD", "exec", "-m", "gpt-6.3-astra", "-c", "model_reasoning_effort=medium", "-"]), ("gpt-6.3-astra", "medium"))
        self.assertEqual(f(["/opt/agy", "--model=gemini-helium", "--effort=high", "-p", "x"]), ("gemini-helium", "high"))
        self.assertEqual(f(["codex", "exec", "-c", 'model_reasoning_effort="low"', "지시: --effort max 는 쓰지 마라"]), ("", "low"))
        self.assertEqual(f(["agy", "-p", "--effort"]), ("", ""))
        self.assertEqual((f(["python", "w.py", "-m", "지시문 전체"]), f([])), (("", ""), ("", "")))


class Board(unittest.TestCase):
    def test_gates_do_not_make_the_token_sum_incomplete(self) -> None:
        runs = [start("i", 60), end("i", 50, tokens={"total": 7}), start("g", 40, role="gate"), end("g", 30)]
        self.assertEqual((state(runs)["totals"]["tokens"], state(runs)["totals"]["tokens_incomplete"]), (7, False))
        self.assertTrue(state([*runs, start("r", 20, role="reviewer"), end("r", 10)])["totals"]["tokens_incomplete"])

    def test_failed_gate_and_effort_reach_the_page(self) -> None:
        failed = [{"id": "G2", "name": "단위", "cases": 3, "env": False}]
        runs = [start("g", 40, role="gate", effort=None), end("g", 30, "fail", note="FAIL", failed=failed), start("i", 20, effort="high")]
        got = {r["run"]: r for r in state(runs)["runs"]}
        self.assertEqual((got["g"]["failed"], got["i"]["effort"], got["i"]["failed"]), (failed, "high", []))
        bad = [start("g", 40, role="gate"), end("g", 30, "fail", failed="x"), start("h", 20, role="gate"), end("h", 10, "fail", failed=[1, {"id": 5}, {"id": "G1"}])]
        got = {r["run"]: r["failed"] for r in state(bad)["runs"]}
        self.assertEqual(got, {"g": [], "h": [{"id": "G1", "name": None, "cases": None, "env": False}]})

    def test_last_return_is_the_one_that_ended_last(self) -> None:
        f = lambda g: [{"id": g, "name": g}]  # noqa: E731
        runs = [start("g2", 90, role="gate"), start("g3", 80, role="gate"), end("g3", 70, "fail", note="FAIL", failed=f("G3")),
                end("g2", 60, "fail", note="FAIL", failed=f("G2"))]
        self.assertEqual(state(runs[:3])["stage"]["last_return"]["failed"][0]["id"], "G3")
        self.assertEqual(state(runs)["stage"]["last_return"]["failed"][0]["id"], "G2")

    def test_run_started_after_its_caller_ended_is_not_its_child(self) -> None:
        runs = [start("a", 90, wo="WO-1"), start("in", 80, parent="a", wo=None), end("a", 70), start("late", 60, parent="a", wo=None)]
        got = {r["run"]: (r["parent"], r["wo"]) for r in state(runs)["runs"]}
        self.assertEqual((got["in"], got["late"]), (("a", "WO-1"), (None, None)))


class Hooks(unittest.TestCase):
    def setUp(self) -> None:
        self._live_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._live_tmp.cleanup)
        live_env = mock.patch.dict(os.environ, {"HARNESS_LIVE_DIR": str(Path(self._live_tmp.name) / "live")}, clear=False)
        live_env.start()
        self.addCleanup(live_env.stop)
        for key in ("HARNESS_LIVE_DISABLE", "HARNESS_PARENT_RUN", "HARNESS_LIVE_ROOT", "HARNESS_LIVE_SCOPE"):
            os.environ.pop(key, None)

    def rows(self, ws: Path) -> list[dict]:
        return [json.loads(x) for x in live_runs.live_runs_path(ws).read_text(encoding="utf-8").splitlines()]

    def worker_repo(self, top: Path) -> Path:
        ws = top / "ws"
        h251.copy_harness_tree(ws)
        (ws / "work_orders").mkdir(exist_ok=True)
        (ws / "work_orders/WO-7.md").write_text("# WO-7\n\n## 2. 읽기 허용\n\n- `src/a.py`\n\n## 3. 쓰기 허용\n\n- `src/a.py`\n", encoding="utf-8")
        (ws / "src").mkdir(exist_ok=True)
        (ws / "src/a.py").write_text("A = 1\n", encoding="utf-8")
        h251.git_repo(ws)
        for cmd in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
            subprocess.run(["git", *cmd], cwd=ws, check=True, capture_output=True)
        return ws

    def test_failed_gate_says_which_check_and_nothing_from_the_output(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d) / "ws"
            h251.copy_harness_tree(ws)
            (ws / "config/gates.toml").write_text(
                '[harness]\nadapter = "python"\n\n[[gate]]\nid = "G2"\nname = "단위 시험"\n'
                'cmd = ["python", "-c", "print(\'zz_secret_name\'); raise SystemExit(1)"]\n',
                encoding="utf-8",
            )
            h251.git_repo(ws)
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], cwd=ws, check=True)
            p = subprocess.run([sys.executable, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G2"],
                               cwd=ws, capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            last = self.rows(ws)[-1]
            self.assertEqual([(f["id"], f["cases"]) for f in last["failed"]], [("G2", None)])
            self.assertNotIn("zz_secret_name", json.dumps(last))

    def test_agy_worker_and_reviewer_report_their_own_conversation(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            top = Path(d)
            fake = (
                "import json, sys, pathlib, datetime\n"
                "log = pathlib.Path(sys.argv[sys.argv.index('--log-file') + 1])\n"
                f"log.write_text('Created conversation {SID} (x)')\n"
                f"f = pathlib.Path.home() / '.gemini/antigravity-cli/brain/{SID}/.system_generated/logs/transcript.jsonl'\n"
                "f.parent.mkdir(parents=True, exist_ok=True)\n"
                "now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')\n"
                "f.write_text(json.dumps({'created_at': now, 'input_tokens': 20, 'output_tokens': 3}) + '\\n')\n"
                "sys.stdout.buffer.write('BLOCKED: x\\n판정: PASS\\n'.encode())\n"
            )
            (top / "fake.py").write_text(fake, encoding="utf-8")
            ws = self.worker_repo(top)
            cwd = top / "cwd"
            cwd.mkdir()
            h251.git_repo(cwd)
            (top / "p.md").write_text("살펴봐라", encoding="utf-8")
            p = subprocess.run([sys.executable, "adapters/tools/review_run.py", "--agent", "agy", "--bin", str(top / "fake.py"), "--model", "m",
                                "--prompt-file", str(top / "p.md"), "--out", str(top / "WO-7-r1.md"), "--cwd", str(cwd)],
                               cwd=ws, capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(self.rows(ws)[-1]["tokens"]["total"], 23)
            # agy 가 없는 컴퓨터에서도 돌게, agy 를 띄우는 순간만 가짜로 바꾼다
            code = ("import subprocess, sys, runpy, pathlib\nreal = subprocess.Popen\n"
                    f"fake = [sys.executable, {str(top / 'fake.py')!r}]\n"
                    "is_agy = lambda a: isinstance(a, list) and pathlib.Path(a[0]).name.lower() in ('agy', 'agy.exe')\n"
                    "class P(real):\n    def __init__(self, a, *r, **k):\n        super().__init__([*fake, *a[1:]] if is_agy(a) else a, *r, **k)\n"
                    "subprocess.Popen = P\nsys.argv = sys.argv[1:]\nsys.path.insert(0, 'adapters/tools')\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
            tmp = top / "tmp"
            tmp.mkdir()
            p = subprocess.run([sys.executable, "-c", code, "adapters/tools/delegate_feedback.py", "--wo", "WO-7", "--base", "HEAD", "--round", "r1", "--max-iters", "1",
                                "--skip-preflight", "--worker-cmd", "agy -p {prompt}", "--work-dir", str(top / "iso")],
                               cwd=ws, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env={**os.environ, **dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(tmp))})
            rows = self.rows(ws)
            self.assertEqual((rows[-1]["note"], (rows[-1]["tokens"] or {}).get("total")), ("작업자가 막혔다고 보고함", 23), p.stdout + p.stderr)
            wrapped = f'"{Path(sys.executable).as_posix()}" "{(top / "w.py").as_posix()}" -p {{prompt}}'
            (top / "w.py").write_text("import sys\nprint('done' if '--log-file' in sys.argv else 'BLOCKED: x')\n", encoding="utf-8")
            p = subprocess.run([sys.executable, "adapters/tools/delegate_feedback.py", "--wo", "WO-7", "--base", "HEAD", "--round", "r2", "--max-iters", "1",
                                "--session-backend", "agy", "--skip-preflight", "--worker-cmd", wrapped, "--work-dir", str(top / "iso2")],
                               cwd=ws, capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual((self.rows(ws)[-1]["note"], self.rows(ws)[-1]["tokens"]), ("작업자가 막혔다고 보고함", None), p.stdout + p.stderr)
            self.assertEqual(list(tmp.glob("delegate-prompt-*")), [])

    def test_worker_run_has_tokens_model_and_effort(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            top = Path(d)
            ws = self.worker_repo(top)
            (top / "w.py").write_text(
                "import json, os, pathlib, sys, datetime\n"
                f"sid = {SID!r}\n"
                "f = pathlib.Path(os.environ['CODEX_HOME']) / 'sessions/2026/12/26' / f'rollout-x-{sid}.jsonl'\n"
                "f.parent.mkdir(parents=True, exist_ok=True)\n"
                "now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00', 'Z')\n"
                "u = {'input_tokens': 100, 'cached_input_tokens': 60, 'output_tokens': 2}\n"
                "f.write_text(json.dumps({'timestamp': now, 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {'total_token_usage': u}}}) + '\\n')\n"
                "print(f'session id: {sid}', file=sys.stderr)\n"
                "pathlib.Path(sys.argv[-1]).with_suffix('.log').write_text('작업자의 것', encoding='utf-8')\n"
                "print('BLOCKED: x')\n", encoding="utf-8")
            worker = f'"{Path(sys.executable).as_posix()}" "{(top / "w.py").as_posix()}" -m {{prompt}} --use {{model}} --log {{prompt_file}}'
            p = subprocess.run([sys.executable, "adapters/tools/delegate_feedback.py", "--wo", "WO-7", "--base", "HEAD", "--round", "r1", "--max-iters", "1",
                                "--agent", "codex", "--model", "gpt-x", "--effort", "low", "--skip-preflight", "--worker-cmd", worker, "--work-dir", str(top / "iso")],
                               cwd=ws, capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, "CODEX_HOME": str(top / "cx"), **dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(top))})
            self.assertEqual([x.read_text(encoding="utf-8") for x in top.glob("delegate-prompt-*.log")], ["작업자의 것"], p.stdout + p.stderr)
            rows = self.rows(ws)
            # 강도는 명령에 자리가 없어 작업자에게 가지 않았다 → 적지 않는다. 지시문은 -m 뒤에 있어도 적지 않는다
            self.assertEqual((rows[0]["model"], rows[0]["effort"]), ("gpt-x", None), p.stdout + p.stderr)
            self.assertEqual(next(r for r in rows if r["ev"] == "end" and r["run"] == rows[0]["run"])["tokens"]["total"], 42)


if __name__ == "__main__":
    unittest.main()
