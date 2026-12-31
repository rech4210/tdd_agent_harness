"""WO-H254: 실행 기록에 검사의 일감 번호, 검토의 이유와 대상."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "board", ROOT / "harness", ROOT / "adapters" / "tools", ROOT / "tests" / "selftest"):
    sys.path.insert(0, str(_p))

import board  # noqa: E402
import check_h251_live_board_cases as h251  # noqa: E402
import live_runs  # noqa: E402
import review_run  # noqa: E402

setUpModule = h251.setUpModule
tearDownModule = h251.tearDownModule


class Reason(unittest.TestCase):
    def test_plain_line_wins(self) -> None:
        text = "# 검토\n\n핵심 시험이 빠져 있어 반려한다.\n\n**이유:** 저장 중에 끄면 쓴 글이 사라진다.\n\n판정: REVISE\n"
        self.assertEqual(review_run.revise_reason(text), "저장 중에 끄면 쓴 글이 사라진다.")

    def test_first_real_sentence_when_no_line(self) -> None:
        text = ("> [하네스 경고] 검토가 2번 연속 되돌아왔다.\n\n## 지적\n| ID | 등급 |\n|:--|:--|\n| T01 | 수정 |\n\n```text\n이유: 코드 안의 글\n```\n"
                "거부입니다.\n- `store.py` 의 **저장**이 실패해도 성공으로 알린다. 다음 문장.\n\n판정: REVISE\n")
        self.assertEqual(review_run.revise_reason(text), "store.py 의 저장이 실패해도 성공으로 알린다.")

    def test_quoted_old_reason_is_not_ours(self) -> None:
        self.assertEqual(review_run.revise_reason("> 이유: 예전 검토의 까닭이다.\n이유: 새로 저장한 파일이 사라진다.\n판정: REVISE\n"), "새로 저장한 파일이 사라진다.")

    def test_dressed_up_lines(self) -> None:
        want = "저장 버튼을 눌러도 save_file 이 실패해 파일이 사라진다."
        for text in ("## 이유: 시험 누락\n이유: [저장 버튼](./src/save.py#L23)을 눌러도 `save_file` 이 실패해 **파일**이 사라진다.\n",
                     "| 이유: 표 안 |\n- **이유:** 저장 버튼을 눌러도 save_file 이 _실패해_ 파일이 사라진다.\n",
                     "**이유**: 저장 버튼을 눌러도 save_file 이 실패해 파일이 사라진다.\n",
                     "1. __이유__ : 저장 버튼을 눌러도 save_file 이 실패해 파일이 사라진다.\n",
                     "# 결과\n[저장 버튼](a.md)을 눌러도 save_file 이 실패해 파일이 사라진다.\n"):
            self.assertEqual(review_run.revise_reason(text + "\n**판정: REVISE**\n"), want, text)

    def test_very_long_lines_do_not_hang(self) -> None:
        begin = time.monotonic()
        for piece in ("[", "[a](", "*", "_", "이유 ", "가. ", "![x"):
            review_run.revise_reason(piece * 200_000 + "\n판정: REVISE\n")
        self.assertLess(time.monotonic() - begin, 20)

    def test_short_refusal_before_the_real_sentence(self) -> None:
        self.assertEqual(review_run.revise_reason("거부합니다. 새로 저장한 파일이 사라진다.\n판정: REVISE\n"), "새로 저장한 파일이 사라진다.")

    def test_unknown_stays_unknown(self) -> None:
        for text in ("", "판정: REVISE\n", "| a | b |\n|:--|:--|\n판정: REVISE\n", "거부.\n판정: REVISE\n", "이유:\n판정: REVISE\n"):
            self.assertIsNone(review_run.revise_reason(text), text)

    def test_long_reason_is_cut(self) -> None:
        got = review_run.revise_reason("이유: " + "가" * 500)
        self.assertTrue(got is not None and len(got) <= 160 and got.endswith("…"))


class Scope(unittest.TestCase):
    def test_from_argument_or_agreed_name(self) -> None:
        for given, name, want in (("impl", "WO-1-tests-r1.md", "impl"), ("", "WO-1-tests-r2b.md", "tests"), ("", "REVIEW-WO-1-impl-R1.md", "impl"),
                                  ("", "WO-1-tests-add-r1.md", "tests"), ("", "WO-1-r1.md", None), ("", "latests-r1.md", None)):
            self.assertEqual(review_run._review_scope(given, Path(name)), want, name)


class Fallback(unittest.TestCase):
    def test_the_next_model_reviews_the_same_thing(self) -> None:
        for given, name, want in (("tests", "WO-7-r1.md", "tests"), ("", "WO-7-impl-r1.md", "impl"), ("", "WO-7-r1.md", None)):
            with tempfile.TemporaryDirectory() as d:
                args = argparse.Namespace(agent="codex", model="a", out=str(Path(d) / name), cwd=d, cap_seconds=5, bin="", doc_audit=[], prompt_file="p",
                                          gate_report="", diff_base="", archive_prompt="", prev_status="", agents_config="", deny_read=[],
                                          fallback_ok=True, fallback_depth=0, scope=given)
                hm = mock.Mock(**{"fallback_chain.return_value": [("agy", "b", "")], "quota_notice.return_value": ""})
                with mock.patch.object(review_run.subprocess, "run", return_value=mock.Mock(returncode=0)) as ran, mock.patch("sys.stderr"):
                    review_run._quota_fallback({"hm": hm, "args": args, "cfg": {}, "config_agent": "codex"}, 1)
                cmd = ran.call_args.args[0]
                self.assertEqual(cmd[cmd.index("--scope") + 1] if "--scope" in cmd else None, want)


class Recorded(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.top = Path(self._tmp.name)
        live_env = mock.patch.dict(os.environ, {"HARNESS_LIVE_DIR": str(self.top / "live")}, clear=False)
        live_env.start()
        self.addCleanup(live_env.stop)
        for key in ("HARNESS_LIVE_DISABLE", "HARNESS_PARENT_RUN", "HARNESS_LIVE_ROOT", "HARNESS_LIVE_SCOPE"):
            os.environ.pop(key, None)
        self.ws = self.top / "ws"
        h251.copy_harness_tree(self.ws)

    def rows(self) -> list[dict]:
        path = live_runs.live_runs_path(self.ws)
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def review(self, said: str, rc: int = 0) -> list[dict]:
        fake = self.top / "fake.py"
        fake.write_text("import os,sys\nopen(sys.argv[sys.argv.index('-o')+1],'w',encoding='utf-8').write(os.environ['SAID'])\nsys.exit(int(os.environ['RC']))\n",
                        encoding="utf-8")
        (self.top / "p.md").write_text("검토", encoding="utf-8")
        cwd = self.top / "bundle"
        cwd.mkdir(exist_ok=True)
        subprocess.run([sys.executable, str(self.ws / "adapters/tools/review_run.py"), "--agent", "codex", "--prompt-file", str(self.top / "p.md"),
                        "--out", str(self.top / "WO-7-tests-r1.md"), "--cwd", str(cwd), "--bin", str(fake)],
                       cwd=self.ws, env={**os.environ, "SAID": said, "RC": str(rc)}, capture_output=True, timeout=60)
        return self.rows()

    def test_returned_review_says_what_and_why(self) -> None:
        start, end = self.review("이유: 저장한 글이 사라진다.\n판정: REVISE\n")
        self.assertEqual((start["scope"], end["note"], end["reason"]), ("tests", "REVISE", "저장한 글이 사라진다."))

    def test_pass_and_tool_failure_have_no_reason(self) -> None:
        self.assertIsNone(self.review("이유: 문제 없음을 확인했다.\n판정: PASS\n")[-1]["reason"])

    def test_words_of_a_broken_tool_are_not_kept(self) -> None:
        rows = self.review("이유: sk-ant-secret-value 가 틀렸다.\n판정: REVISE\n", 3)
        self.assertEqual(rows[-1]["status"], "fail")
        self.assertNotIn("secret", json.dumps(rows))

    def test_only_returned_reviews_have_a_reason(self) -> None:
        self.assertIsNone(self.review("이유: 새로 저장한 파일이 사라진다.\n판정: FAIL\n")[-1]["reason"])

    def test_trouble_finding_the_reason_never_hurts_the_review(self) -> None:
        tool = self.ws / "adapters/tools/review_run.py"
        text = tool.read_text(encoding="utf-8")
        head = "def revise_reason(text: str) -> str | None:\n"
        self.assertEqual(text.count(head), 1)
        tool.write_text(text.replace(head, head + "    raise RuntimeError('x')\n"), encoding="utf-8")
        for said, rc in (("좋다.\n판정: PASS\n", 0), ("이유: 새로 저장한 파일이 사라진다.\n판정: REVISE\n", 0)):
            for old in self.top.glob("WO-7-tests-r1.md*"):
                old.unlink()
            rows = self.review(said, rc)
            status = json.loads((self.top / "WO-7-tests-r1.md.status.json").read_text(encoding="utf-8"))
            self.assertTrue(status["valid"], said)
            self.assertEqual((rows[-1]["ev"], rows[-1]["note"], rows[-1]["reason"]), ("end", status["verdict"], None))

    def test_gate_run_belongs_to_its_slice(self) -> None:
        with (self.ws / "config/slices.toml").open("a", encoding="utf-8") as fh:
            fh.write('\n[slice.WO-7]\ntitle = "하나"\nfiles = ["src/one.py"]\ntests = ["tests/test_one.py"]\nrisk = "low"\n')
        h251.git_repo(self.ws)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x"], cwd=self.ws, check=True)
        (self.ws / "config/gates.toml").write_text(
            '[harness]\nadapter = "python"\n\n[[gate]]\nid = "G2"\nname = "단위 시험"\n'
            'cmd = ["python", "-c", "raise SystemExit(0)"]\n',
            encoding="utf-8",
        )
        subprocess.run([sys.executable, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G2", "--slice", "WO-7"],
                       cwd=self.ws, capture_output=True, timeout=60)
        self.assertEqual([r["wo"] for r in self.rows() if r["ev"] == "start"], ["WO-7"])


def _extract_log_js(page: str) -> str:
    script_start = page.index("<script>") + len("<script>")
    script_end = page.index("</script>", script_start)
    script = page[script_start:script_end]

    e_start = script.index("const E=")
    dot_start = script.index("const dotClass=", e_start)
    dot_end = script.index("\n", dot_start) + 1
    helpers = script[e_start:dot_end]

    pt_start = script.index("const plainTask=")
    pt_end = script.index("\n", pt_start) + 1
    plain_task = script[pt_start:pt_end]

    log_start = script.index("const LOG_SAY=")
    log_end = script.index("function renderLog(S){", log_start)
    log_funcs = script[log_start:log_end]

    return helpers + "\n" + plain_task + "\n" + log_funcs


def _s5_to_s9_rows(impl2_round: object = None) -> list[dict]:
    return [
        h251.start("t1", 100, role="test_author", wo="WO-1", round=1, task="테스트 작성 1"),
        h251.end("t1", 95, "ok"),
        h251.start("tr1", 90, role="reviewer", scope="tests", wo="WO-1", round=1, task="테스트 검토 1"),
        h251.end("tr1", 85, "fail", note="REVISE", reason="경계값 누락"),
        h251.start("t2", 80, role="test_author", wo="WO-1", round=2, task="테스트 보완"),
        h251.end("t2", 75, "ok"),
        h251.start("tr2", 70, role="reviewer", scope="tests", wo="WO-1", round=2, task="테스트 검토 2"),
        h251.end("tr2", 65, "ok", note="PASS"),
        h251.start("i1", 60, role="implementer", wo="WO-1", round=1, task="1차 구현"),
        h251.end("i1", 55, "ok"),
        h251.start("g1", 50, role="gate", agent=None, model=None, wo="WO-1", round=None, task="게이트 검사"),
        h251.end("g1", 45, "ok", note="SLICE PASS"),
        h251.start("ir1", 40, role="reviewer", scope="impl", wo="WO-1", round=1, task="구현 검토 1"),
        h251.end("ir1", 35, "fail", note="REVISE", reason="예외 처리 누락"),
        h251.start("i2", 20, role="implementer", wo="WO-1", round=impl2_round, task="2차 구현 진행 중"),
    ]


class RunLogView(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.page = (ROOT / "board" / "board.html").read_text(encoding="utf-8")
        cls.node = shutil.which("node")
        cls._js_tmp = tempfile.TemporaryDirectory()
        cls.driver_path = Path(cls._js_tmp.name) / "log_driver.js"
        cls.driver_path.write_text(
            _extract_log_js(cls.page)
            + "\n"
            + "let __raw='';\n"
            + "process.stdin.setEncoding('utf8');\n"
            + "process.stdin.on('data',c=>{__raw+=c});\n"
            + "process.stdin.on('end',()=>{\n"
            + "  const __in=JSON.parse(__raw);\n"
            + "  const __out={};\n"
            + "  if(__in.call==='status'){\n"
            + "    __out.result=logGroupStatus(__in.it,__in.runs);\n"
            + "  }else if(__in.call==='round_key'){\n"
            + "    const __m=logRoundKey(__in.runs);\n"
            + "    __out.result=__m?Object.fromEntries(__m.entries()):null;\n"
            + "  }else if(__in.call==='group_rows'){\n"
            + "    const __m=logRoundKey(__in.runs);\n"
            + "    __out.roundMap=__m?Object.fromEntries(__m.entries()):null;\n"
            + "    __out.html=logGroupRows(__in.runs,__in.cut||0);\n"
            + "  }\n"
            + "  process.stdout.write(JSON.stringify(__out));\n"
            + "});\n",
            encoding="utf-8",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._js_tmp.cleanup()

    def call_js(self, payload: dict) -> dict:
        if not self.node:
            self.skipTest("node is not installed")
        proc = subprocess.run(
            [self.node, str(self.driver_path)],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_s5_to_s9_groups_by_lap_not_review_round(self) -> None:
        for impl2_round in (None, 1):
            with self.subTest(impl2_round=impl2_round):
                st = board.build_state(_s5_to_s9_rows(impl2_round), [], h251.NOW, alive=lambda *_: True, log=True)
                log_runs = [r for r in st["log"] if r["wo"] == "WO-1"]
                out = self.call_js({"call": "group_rows", "runs": log_runs, "cut": 0})
                self.assertEqual(
                    out["roundMap"],
                    {"t1": 1, "tr1": 1, "t2": 1, "tr2": 1, "i1": 1, "g1": 1, "ir1": 1, "i2": 2},
                )
                sections = out["html"].split('<div class="lg-round')[1:]
                self.assertEqual(len(sections), 2)
                latest, older = sections
                self.assertIn(' is-latest"><span>2바퀴</span><small>최신 · 실행 1번</small></div>', latest)
                self.assertIn("2차 구현 진행 중", latest)
                self.assertNotIn("검토 2회차", latest)
                self.assertNotIn("테스트 보완", latest)
                self.assertIn('"><span>1바퀴</span><small>실행 7번 · 되돌아옴 2</small></div>', older)
                self.assertIn("검토 2회차", older)
                self.assertIn("경계값 누락", older)
                self.assertIn("예외 처리 누락", older)
                self.assertNotIn("2차 구현 진행 중", older)
                self.assertNotIn("is-latest", older)

    def test_single_lap_with_review_round2_and_missing_lap_fallback(self) -> None:
        st = board.build_state(_s5_to_s9_rows()[:12], [], h251.NOW, alive=lambda *_: True, log=True)
        log_runs = [r for r in st["log"] if r["wo"] == "WO-1"]
        out = self.call_js({"call": "group_rows", "runs": log_runs, "cut": 0})
        self.assertIsNone(out["roundMap"])
        self.assertNotIn("2바퀴", out["html"])
        self.assertIn("검토 2회차", out["html"])

        mixed = [
            {"run": "a", "role": "test_author", "state": "ok", "round": 3},
            {"run": "b", "role": "reviewer", "state": "ok", "lap": "bad", "round": 2},
            {"run": "c", "role": "implementer", "state": "running", "lap": 1, "round": 1},
        ]
        rk = self.call_js({"call": "round_key", "runs": mixed})
        self.assertEqual(rk["result"], {"a": 1, "b": 1, "c": 2})

    def test_group_status_done_only_when_item_done_never_on_gate_or_review_pass(self) -> None:
        slice_rows = _s5_to_s9_rows()[:12]
        for label, now_dt in (("active", h251.NOW), ("inactive", h251.NOW + timedelta(hours=30))):
            with self.subTest(case="slice_pass_" + label):
                st = board.build_state(slice_rows, [], now_dt, alive=lambda *_: True, log=True)
                it = st["items"][0]
                self.assertEqual(it["state"], "idle")
                got = self.call_js({"call": "status", "it": it, "runs": st["log"]})["result"]
                self.assertNotEqual(got["label"], "끝남")
                self.assertEqual(got, {"kind": "warn", "cls": "is-warn", "label": "대기"})

        all_pass_rows = slice_rows[:-1] + [h251.end("g1", 45, "ok", note="ALL PASS")]
        st_all = board.build_state(all_pass_rows, [], h251.NOW + timedelta(hours=30), alive=lambda *_: True, log=True)
        self.assertEqual(st_all["items"][0]["state"], "idle")
        got_all = self.call_js({"call": "status", "it": st_all["items"][0], "runs": st_all["log"]})["result"]
        self.assertNotEqual(got_all["label"], "끝남")
        self.assertEqual(got_all, {"kind": "warn", "cls": "is-warn", "label": "대기"})

        review_pass_rows = slice_rows + [
            h251.start("ir_ok", 40, role="reviewer", scope="impl", wo="WO-1", round=1),
            h251.end("ir_ok", 35, "ok", note="PASS"),
        ]
        st_rev = board.build_state(review_pass_rows, [], h251.NOW, alive=lambda *_: True, log=True)
        self.assertEqual(st_rev["items"][0]["state"], "idle")
        got_rev = self.call_js({"call": "status", "it": st_rev["items"][0], "runs": st_rev["log"]})["result"]
        self.assertNotEqual(got_rev["label"], "끝남")
        self.assertEqual(got_rev, {"kind": "warn", "cls": "is-warn", "label": "대기"})

        merge_ev = [{"kind": "human_wait_end", "delegated": True, "wo": "WO-1", "stage": "MERGE", "ts": h251.ts(10)}]
        st_done = board.build_state(review_pass_rows, merge_ev, h251.NOW, alive=lambda *_: True, log=True)
        self.assertEqual(st_done["items"][0]["state"], "done")
        got_done = self.call_js({"call": "status", "it": st_done["items"][0], "runs": st_done["log"]})["result"]
        self.assertEqual(got_done, {"kind": "done", "cls": "is-done", "label": "끝남"})

        got_idle_with_merge_run = self.call_js(
            {"call": "status", "it": {"wo": "WO-1", "state": "idle", "active": False},
             "runs": [{"run": "m1", "role": "merge", "state": "ok"}]}
        )["result"]
        self.assertEqual(got_idle_with_merge_run, {"kind": "warn", "cls": "is-warn", "label": "대기"})

        for runs, want_label in (
            ([{"run": "g1", "role": "gate", "state": "ok", "note": "SLICE PASS"}], "대기"),
            ([{"run": "g1", "role": "gate", "state": "ok", "note": "ALL PASS"}], "대기"),
            ([{"run": "r1", "role": "reviewer", "state": "ok", "note": "PASS"}], "대기"),
            ([{"run": "i1", "role": "implementer", "state": "ok"}, {"run": "m1", "role": "merge", "state": "ok"}], "끝남"),
            ([{"run": "i1", "role": "implementer", "state": "ok"}, {"run": "c1", "role": "close", "state": "ok"}], "끝남"),
            ([{"run": "m1", "role": "merge", "state": "ok"}, {"run": "i2", "role": "implementer", "state": "ok"}], "대기"),
        ):
            with self.subTest(fallback_runs=runs):
                got_fb = self.call_js({"call": "status", "it": None, "runs": runs})["result"]
                self.assertEqual(got_fb["label"], want_label)

    def test_group_status_distinguishes_waiting_idle_stuck_returned_running(self) -> None:
        wait_ev = [{"kind": "human_wait_start", "stage": "H3", "wo": "WO-1", "ts": h251.ts(10)}]
        st_wait = board.build_state([h251.start("t1", 30, role="test_author"), h251.end("t1", 20, "ok")],
                                    wait_ev, h251.NOW, alive=lambda *_: True, log=True)
        self.assertEqual(st_wait["items"][0]["state"], "waiting")
        self.assertEqual(
            self.call_js({"call": "status", "it": st_wait["items"][0], "runs": st_wait["log"]})["result"],
            {"kind": "warn", "cls": "is-warn", "label": "답 기다림"},
        )

        st_unk = board.build_state([h251.start("i1", 30)], [], h251.NOW, alive=lambda *_: False, log=True)
        self.assertEqual((st_unk["items"][0]["state"], st_unk["items"][0]["unknown"]), ("idle", 1))
        self.assertEqual(
            self.call_js({"call": "status", "it": st_unk["items"][0], "runs": st_unk["log"]})["result"],
            {"kind": "warn", "cls": "is-warn", "label": "대기"},
        )

        st_stuck = board.build_state([h251.start("i1", 30), h251.end("i1", 20, "fail", note="exit 3")],
                                     [], h251.NOW, alive=lambda *_: True, log=True)
        self.assertEqual(st_stuck["items"][0]["state"], "stuck")
        got_stuck = self.call_js({"call": "status", "it": st_stuck["items"][0], "runs": st_stuck["log"]})["result"]
        self.assertNotEqual(got_stuck["label"], "되돌아옴")
        self.assertEqual(got_stuck, {"kind": "warn", "cls": "is-warn", "label": "멈춤"})

        st_ret = board.build_state(
            [h251.start("r1", 30, role="reviewer", scope="impl"), h251.end("r1", 20, "fail", note="REVISE")],
            [], h251.NOW, alive=lambda *_: True, log=True,
        )
        self.assertEqual(st_ret["items"][0]["state"], "returned")
        self.assertEqual(
            self.call_js({"call": "status", "it": st_ret["items"][0], "runs": st_ret["log"]})["result"],
            {"kind": "bad", "cls": "is-bad", "label": "되돌아옴"},
        )

        st_run = board.build_state([h251.start("i1", 30)], [], h251.NOW, alive=lambda *_: True, log=True)
        self.assertEqual(st_run["items"][0]["state"], "running")
        self.assertEqual(
            self.call_js({"call": "status", "it": st_run["items"][0], "runs": st_run["log"]})["result"],
            {"kind": "run", "cls": "is-active", "label": "진행 중"},
        )

    def test_tree_connector_css_and_existing_contracts_preserved(self) -> None:
        page = self.page
        for token in (
            ".lg-st{",
            ".lg-st.run{",
            ".lg-st.bad{",
            ".lg-st.warn{",
            ".lg-st.done{",
            ".lg.is-done .gh{",
            ".lg.is-active .gh .gn{",
            ".lg.is-bad .gh .gn{",
            ".lg-round{",
            ".lg-flow-list{",
            ".lg-flow-list::before{",
            ".gb .r.has-tree[data-dp]::before{",
            ".gb .r.has-tree[data-dp].tree-last::before{",
            ".gb .r.has-tree[data-dp]::after{",
            '.gb .r[data-dp="0"].has-kids::before{',
            "btn.append(gn,stEl,gm);",
            "btn.querySelector('.lg-st')",
            "sec.className!==secCls",
            "stEl.className!==stCls",
            "rCls.push('has-tree')",
            "rCls.push('tree-last')",
            'data-dp="${d}"',
            'style="--dp:${d}"',
            "btn.className='gh'",
            "gn.className='gn'",
            "gm.className='gm'",
            "실행 ${totalRuns}번 · 되돌아옴 ${totalReturns}",
            "'관리 번호 '+w",
            "btn.getAttribute('aria-expanded')",
            "btn.getAttribute('aria-controls')",
            "검사 ${E(n-k)}번 통과",
            "앞선 실행 ${E(cut)}번은 줄였어요",
            "@media(max-width:720px){",
            "--tree-step:12px",
        ):
            self.assertIn(token, page)
        self.assertRegex(page, r"\.lg\.is-done\s+\.gh\{[^}]*opacity:")

    def test_tab_payload_preserves_log_counts_and_visibility_guards(self) -> None:
        if not self.node:
            self.skipTest("node is not installed")
        page = self.page
        for token in (
            "function tabCacheKey(",
            "let activeIdentity=''",
            "if(!playing||document.hidden)return;",
            "if(document.hidden)return;",
            "if(playing){stopReplay();",
        ):
            self.assertIn(token, page)
        start_idx = page.index("function tabPayload(data,t){")
        end_idx = page.index("\n}\n", start_idx) + 2
        fn_src = page[start_idx:end_idx]

        rows = []
        for i in range(13):
            rid = f"no-wo-{i:02d}"
            rows.append(h251.start(rid, 200 - i * 2, role="gate", wo=None, task=f"작업 {i}"))
            rows.append(h251.end(rid, 199 - i * 2, "ok", note="PASS"))
        log_state = board.build_state(rows, [], h251.NOW, alive=lambda *_: False, log=True)
        base_state = board.build_state(rows, [], h251.NOW, alive=lambda *_: False, log=False)
        self.assertEqual(len(log_state["log"]), 12)
        self.assertEqual(log_state["log_counts"][""]["runs"], 13)
        self.assertNotIn("log", base_state)
        self.assertNotIn("log_counts", base_state)

        script = (
            fn_src
            + "\nconst input=JSON.parse(require('fs').readFileSync(0,'utf8'));"
            + "\nconst out={"
            + "t0:tabPayload(input.logState,0),"
            + "t1Ok:tabPayload({chart:{mode:'flow',groups:[]}},1),"
            + "t1Bad:tabPayload({chart:{mode:'map',groups:[]}},1),"
            + "t2Ok:tabPayload({chart:{mode:'map',groups:[]}},2),"
            + "t2Bad:tabPayload({chart:{mode:'flow',groups:[]}},2),"
            + "t3:tabPayload(input.logState,3)"
            + "};"
            + "out.merged={...input.baseState,...out.t3};"
            + "process.stdout.write(JSON.stringify(out));"
        )
        proc = subprocess.run(
            [self.node, "-e", script],
            input=json.dumps({"logState": log_state, "baseState": base_state}, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertIsNone(res["t0"])
        self.assertEqual(res["t1Ok"], {"chart": {"mode": "flow", "groups": []}})
        self.assertIsNone(res["t1Bad"])
        self.assertEqual(res["t2Ok"], {"chart": {"mode": "map", "groups": []}})
        self.assertIsNone(res["t2Bad"])
        self.assertEqual(len(res["merged"]["log"]), 12)
        self.assertEqual(res["merged"]["log_counts"][""]["runs"], 13)


if __name__ == "__main__":
    unittest.main(verbosity=1)
