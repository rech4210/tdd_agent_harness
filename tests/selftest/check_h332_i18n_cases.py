"""WO-H332: Korean-first English UX (i18n) across core CLI, live board, and skills."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "harness"))
import i18n  # noqa: E402


class _HeaderParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_header = False
        self.header_ids: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "header":
            self.in_header = True
            return
        if self.in_header:
            for k, v in attrs:
                if k == "id" and v:
                    self.header_ids.append(v)

    def handle_endtag(self, tag: str) -> None:
        if tag == "header":
            self.in_header = False


class TestI18nHelper(unittest.TestCase):
    def tearDown(self) -> None:
        i18n.set_lang(None)

    def test_precedence_and_normalization(self) -> None:
        orig = os.environ.get("HARNESS_LANG")
        try:
            os.environ.pop("HARNESS_LANG", None)
            i18n.set_lang(None)
            self.assertEqual(i18n.get_lang(), "ko")
            self.assertEqual(i18n.t("안녕", "Hello"), "안녕")

            os.environ["HARNESS_LANG"] = "en-US"
            self.assertEqual(i18n.get_lang(), "en")
            self.assertEqual(i18n.t("안녕", "Hello"), "Hello")

            i18n.set_lang("ko_KR")
            self.assertEqual(i18n.get_lang(), "ko")
            self.assertEqual(i18n.get_lang("en"), "en")

            os.environ["HARNESS_LANG"] = "fr"
            i18n.set_lang(None)
            self.assertEqual(i18n.get_lang(), "ko")
        finally:
            if orig is None:
                os.environ.pop("HARNESS_LANG", None)
            else:
                os.environ["HARNESS_LANG"] = orig
            i18n.set_lang(None)


class TestCoreCliI18n(unittest.TestCase):
    def _env(self, lang: str | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        if lang is None:
            env.pop("HARNESS_LANG", None)
        else:
            env["HARNESS_LANG"] = lang
        return env

    def _init_mini_repo(self, root: Path, *, flow_mode: bool = True) -> None:
        (root / "config").mkdir(parents=True, exist_ok=True)
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "reports").mkdir(parents=True, exist_ok=True)
        (root / "harness").mkdir(parents=True, exist_ok=True)
        for fn in ("i18n.py", "textio.py", "events.py", "explain.py", "paths.py",
                   "adapter_loader.py", "card.py", "flow.py", "step.py", "resume.py", "doctor.py"):
            shutil.copy2(ROOT / "harness" / fn, root / "harness" / fn)
        shutil.copy2(ROOT / "harness" / "__init__.py", root / "harness" / "__init__.py") if (ROOT / "harness" / "__init__.py").is_file() else None
        flow_line = 'flow = "build_first"\n' if flow_mode else ""
        (root / "config" / "gates.toml").write_text(f'[harness]\nadapter = "python"\n{flow_line}', encoding="utf-8", newline="\n")
        (root / "config" / "slices.toml").write_text('[slice.WO-01]\nwo = "WO-01"\ntitle = "Demo"\nrisk = "low"\n', encoding="utf-8", newline="\n")
        (root / "config" / "roles.toml").write_text("", encoding="utf-8", newline="\n")
        (root / "config" / "assignments.toml").write_text("", encoding="utf-8", newline="\n")
        (root / "docs" / "PRODUCT.md").write_text("# Demo\n\n상태: 초안\n", encoding="utf-8", newline="\n")
        for cmd in (
            ["git", "init", "-b", "main"],
            ["git", "config", "user.name", "Tester"],
            ["git", "config", "user.email", "tester@example.invalid"],
            ["git", "add", "."],
            ["git", "commit", "-m", "init"],
        ):
            subprocess.run(cmd, cwd=root, check=True, capture_output=True)

    def test_step_and_flow_ko_en_and_json_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_mini_repo(repo)
            live = Path(tmp) / "_live"
            live.mkdir()
            env_ko = {**self._env(None), "HARNESS_LIVE_DIR": str(live)}
            env_en = {**self._env("en"), "HARNESS_LIVE_DIR": str(live)}

            p_ko = subprocess.run([sys.executable, "-B", "harness/step.py", "--slice", "WO-01"], cwd=repo, env=env_ko, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(p_ko.returncode, 0, p_ko.stderr)
            self.assertIn("단계: new", p_ko.stdout)
            self.assertIn("다음:", p_ko.stdout)

            p_en = subprocess.run([sys.executable, "-B", "harness/step.py", "--slice", "WO-01", "--lang", "en"], cwd=repo, env=env_ko, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(p_en.returncode, 0, p_en.stderr)
            self.assertIn("Stage: new", p_en.stdout)
            self.assertIn("Next:", p_en.stdout)

            p_json = subprocess.run([sys.executable, "-B", "harness/step.py", "--slice", "WO-01", "--json"], cwd=repo, env=env_en, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(p_json.returncode, 0, p_json.stderr)
            data = json.loads(p_json.stdout)
            self.assertEqual(set(data.keys()), {"slice", "stage", "next", "commands", "stage_tools", "blockers", "evidence"})
            self.assertEqual(data["stage"], "new")

            # flow.py --lang works both before and after subcommand
            f_pre = subprocess.run([sys.executable, "-B", "harness/flow.py", "--lang", "en", "start", "--slice", "MISSING"], cwd=repo, env=env_ko, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(f_pre.returncode, 2)
            self.assertIn("Stopped:", f_pre.stderr)
            self.assertIn("missing in config/slices.toml", f_pre.stderr)

            f_post = subprocess.run([sys.executable, "-B", "harness/flow.py", "later", "add", "--lang", "en"], cwd=repo, env=env_ko, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(f_post.returncode, 2)
            self.assertIn("Stopped:", f_post.stderr)

            # R1-04 & R2-02: ALL CLIs --lang en --help contain zero Hangul
            all_helps = (
                ["harness/doctor.py", "--lang", "en", "--help"],
                ["harness/step.py", "--lang", "en", "--help"],
                ["harness/resume.py", "--lang", "en", "--help"],
                ["harness/flow.py", "--lang", "en", "--help"],
                ["harness/flow.py", "start", "--lang", "en", "--help"],
                ["harness/flow.py", "review", "--lang", "en", "--help"],
                ["harness/flow.py", "verify", "--lang", "en", "--help"],
                ["harness/flow.py", "close", "--lang", "en", "--help"],
                ["harness/flow.py", "later", "--lang", "en", "--help"],
            )
            for help_args in all_helps:
                hp = subprocess.run([sys.executable, "-B", *help_args], cwd=repo, env=env_ko, capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(hp.returncode, 0, hp.stderr)
                self.assertNotRegex(hp.stdout, r"[\uac00-\ud7a3]", f"Hangul left in {help_args}: {hp.stdout}")
                self.assertIn("Output language", hp.stdout, f"missing English --lang help in {help_args}")
            hp_later = subprocess.run([sys.executable, "-B", "harness/flow.py", "later", "--lang", "en", "--help"], cwd=repo, env=env_ko, capture_output=True, text=True, encoding="utf-8")
            self.assertIn("Reproduction steps", hp_later.stdout)
            self.assertIn("Evidence/reason for closing", hp_later.stdout)
            hp_rev = subprocess.run([sys.executable, "-B", "harness/flow.py", "review", "--lang", "en", "--help"], cwd=repo, env=env_ko, capture_output=True, text=True, encoding="utf-8")
            self.assertIn("reviewer context", hp_rev.stdout)
            self.assertIn("another review round", hp_rev.stdout)

    def test_resume_and_doctor_ko_en(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_mini_repo(repo)
            live = Path(tmp) / "_live"
            live.mkdir()
            env_ko = {**self._env(None), "HARNESS_LIVE_DIR": str(live)}
            env_en = {**self._env("en"), "HARNESS_LIVE_DIR": str(live)}

            r_ko = subprocess.run([sys.executable, "-B", "harness/resume.py"], cwd=repo, env=env_ko, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r_ko.returncode, 0, r_ko.stderr)
            self.assertIn("판정: resume (start)", r_ko.stdout)

            r_en = subprocess.run([sys.executable, "-B", "harness/resume.py"], cwd=repo, env=env_en, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r_en.returncode, 0, r_en.stderr)
            self.assertIn("Decision: resume (start)", r_en.stdout)
            self.assertIn("Reason:", r_en.stdout)
            self.assertIn("ready to start", r_en.stdout)

            r_json = subprocess.run([sys.executable, "-B", "harness/resume.py", "--json", "--lang", "en"], cwd=repo, env=env_ko, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r_json.returncode, 0, r_json.stderr)
            d = json.loads(r_json.stdout)
            self.assertEqual((d["decision"], d["kind"], d["target"]), ("resume", "start", "WO-01"))

            d_en = subprocess.run([sys.executable, "-B", "harness/doctor.py", "--lang", "en"], cwd=repo, env=env_ko, capture_output=True, text=True, encoding="utf-8")
            self.assertIn("Python version", d_en.stdout)
            self.assertIn("git repository", d_en.stdout)
            self.assertNotIn("Python 모듈", d_en.stdout)
            self.assertNotIn("도구 ", d_en.stdout)

            # M-2: flow.py weakened() emits English when i18n is en
            import flow  # noqa: E402
            i18n.set_lang("en")
            try:
                old_diff = ""
                with tempfile.TemporaryDirectory() as td2:
                    r2 = Path(td2)
                    subprocess.run(["git", "init", "-b", "main"], cwd=r2, check=True, capture_output=True)
                    subprocess.run(["git", "config", "user.name", "T"], cwd=r2, check=True, capture_output=True)
                    subprocess.run(["git", "config", "user.email", "t@e"], cwd=r2, check=True, capture_output=True)
                    (r2 / "tests").mkdir()
                    (r2 / "tests" / "test_x.py").write_text("def test_a():\n    assert 1 == 1\n", encoding="utf-8")
                    subprocess.run(["git", "add", "."], cwd=r2, check=True, capture_output=True)
                    subprocess.run(["git", "commit", "-m", "base"], cwd=r2, check=True, capture_output=True)
                    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=r2, text=True).strip()
                    (r2 / "tests" / "test_x.py").write_text("import pytest\n" + "@" + "pytest.mark.skip\ndef test_a():\n    pass\n", encoding="utf-8")
                    subprocess.run(["git", "commit", "-am", "skip"], cwd=r2, check=True, capture_output=True)
                    head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=r2, text=True).strip()
                    orig_root = flow.ROOT
                    flow.ROOT = r2
                    try:
                        wk = flow.weakened(base_sha, head_sha)
                    finally:
                        flow.ROOT = orig_root
                    self.assertTrue(wk, "expected weakened findings")
                    for line in wk:
                        self.assertNotRegex(line, r"[\uac00-\ud7a3]", f"Hangul left in weakened(): {line}")
            finally:
                i18n.set_lang(None)


class TestBoardI18n(unittest.TestCase):
    def test_board_html_structure_and_anchors(self) -> None:
        html = (ROOT / "board" / "board.html").read_text(encoding="utf-8")
        hp = _HeaderParser()
        hp.feed(html)
        self.assertEqual([x for x in hp.header_ids if x in ("pj-s", "quota-bar", "clk")], ["pj-s", "quota-bar", "clk"])
        self.assertIn("lang-btn", hp.header_ids)
        self.assertGreater(hp.header_ids.index("lang-btn"), hp.header_ids.index("ports-slot"))
        for token in (
            "window.__BOARD_I18N__",
            "function applyStaticLang()",
            "board-lang-change",
            "noRun?'확인 못함'",
            "noEv?'확인 못함'",
            "const chartNameOf=",
            "groups.map(g=>[chartNameOf(S,g.wo),g])",
            "LANG+'|1|'",
            "LANG+'|2|'",
            "LANG+'|3'",
            "el.firstElementChild.textContent!==tipText",
        ):
            self.assertIn(token, html, f"missing {token}")
        # R1-03: no hardcoded Korean replay reset in JS handlers
        self.assertNotIn("$('play').textContent='▶ 다시 보기'", html)
        self.assertGreaterEqual(html.count("$('play').textContent=T('▶ 다시 보기','▶ Replay')"), 3)
        # R1-01: board_quota.js translates server note strings through trNote
        qjs = (ROOT / "board" / "board_quota.js").read_text(encoding="utf-8")
        self.assertIn("trNote(p.note)", qjs)
        # R3-01: logFlowRows routes synthetic AGY/system strings through trSysText
        self.assertIn("trSysText(r.note)", html)
        self.assertIn("trSysText(plainTask(r.task))", html)

    def test_board_js_syntax_and_i18n_runtime(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        html = (ROOT / "board" / "board.html").read_text(encoding="utf-8")
        m = re.search(r"<script>(.*?)</script>", html, re.S)
        self.assertIsNotNone(m)
        with tempfile.TemporaryDirectory() as tmp:
            js = Path(tmp) / "board_inline.js"
            js.write_text(m.group(1), encoding="utf-8")
            r = subprocess.run([node, "--check", str(js)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            for name in ("board_quota.js", "board_ports.js"):
                r2 = subprocess.run([node, "--check", str(ROOT / "board" / name)], capture_output=True, text=True)
                self.assertEqual(r2.returncode, 0, f"{name}: {r2.stderr}")

        # Smoke-test the extracted i18n runtime in ko (default) and en (?lang=en)
        script = m.group(1)
        start = script.index("const E=")
        end = script.index("const dotClass=", start)
        snippet = script[start:end]
        for query, want_lang, want_stage, want_tok in (
            ("", "ko", "검토", "2.5만"),
            ("?lang=en", "en", "Review", "25k"),
        ):
            code = f"""
const location = {{ search: {json.dumps(query)} }};
const localStorage = {{ getItem: () => null }};
const window = {{}};
{snippet}
console.log(JSON.stringify({{
  lang: window.__BOARD_I18N__.lang(),
  stage: stageLabel('review'),
  tok: fmtTok(25000),
  port: trPortRole('하네스 현황판'),
  win: trQuotaWin('주간'),
  notes: [
    trQuotaNote('실시간 조회 꺼짐 (--live-quota 또는 HARNESS_BOARD_QUOTA_LIVE=1)'),
    trQuotaNote('이전 값 · 토큰 만료 · 로컬 기록'),
    trQuotaNote('주간 이전 값 유지 · 토큰 만료 · Claude Code 실행 시 갱신'),
    trQuotaNote('로컬 실행 기록 없음'),
  ]
}}));
"""
            proc = subprocess.run([node, "-e", code], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["lang"], want_lang)
            self.assertEqual(out["stage"], want_stage)
            self.assertEqual(out["tok"], want_tok)
            if want_lang == "en":
                self.assertEqual(out["port"], "Harness Board")
                self.assertEqual(out["win"], "Weekly")
                for note_txt in out["notes"]:
                    self.assertNotRegex(note_txt, r"[\uac00-\ud7a3]", f"Hangul left in quota note: {note_txt}")
                self.assertEqual(out["notes"][0], "Live lookup off (use --live-quota or HARNESS_BOARD_QUOTA_LIVE=1)")
                self.assertEqual(out["notes"][1], "Cached value · Token expired · Local logs")
            else:
                self.assertEqual(out["notes"][0], "실시간 조회 꺼짐 (--live-quota 또는 HARNESS_BOARD_QUOTA_LIVE=1)")
                self.assertEqual(out["notes"][1], "이전 값 · 토큰 만료 · 로컬 기록")

        # Exhaustive sweep: every note literal in board_quota.py & infer_role() string in board_ports.py
        hangul_re = re.compile(r"[\uac00-\ud7a3]")
        q_notes: set[str] = set()
        q_src = (ROOT / "board" / "board_quota.py").read_text(encoding="utf-8")
        q_tree = ast.parse(q_src)
        def _collect_strs(expr: ast.AST) -> None:
            for sub in ast.walk(expr):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and hangul_re.search(sub.value):
                    q_notes.add(sub.value)
        for ast_node in ast.walk(q_tree):
            if isinstance(ast_node, ast.keyword) and ast_node.arg == "note":
                _collect_strs(ast_node.value)
            elif isinstance(ast_node, ast.Assign):
                for tgt in ast_node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id in ("note", "base_note"):
                        _collect_strs(ast_node.value)
                    elif isinstance(tgt, ast.Subscript) and isinstance(tgt.slice, ast.Constant) and tgt.slice.value == "note":
                        _collect_strs(ast_node.value)
        expanded_notes = sorted(q_notes) + [f"이전 값 · {x}" for x in sorted(q_notes)] + [f"주간 이전 값 유지 · {x}" for x in sorted(q_notes)]

        port_roles: set[str] = set()
        p_src = (ROOT / "board" / "board_ports.py").read_text(encoding="utf-8")
        p_tree = ast.parse(p_src)
        for ast_node in ast.walk(p_tree):
            if isinstance(ast_node, ast.FunctionDef) and ast_node.name == "infer_role":
                for sub in ast.walk(ast_node):
                    if isinstance(sub, ast.Return) and isinstance(sub.value, ast.Tuple) and sub.value.elts:
                        for snode in ast.walk(sub.value.elts[0]):
                            if isinstance(snode, ast.Constant) and isinstance(snode.value, str) and hangul_re.search(snode.value):
                                port_roles.add(snode.value)

        self.assertGreaterEqual(len(q_notes), 10)
        self.assertGreaterEqual(len(port_roles), 10)

        # R2-01: extract LOG_SAY / LOG_SAY_EN / logSay & runReason from board.html
        ls_start = script.index("const LOG_SAY=")
        ls_end = script.index("const LOG_REVIEW_ROLES=", ls_start)
        rr_start = script.index("function runReason(r){")
        rr_end = script.index("function spark(S,r,", rr_start)
        sweep_code = f"""
const location = {{ search: '?lang=en' }};
const localStorage = {{ getItem: () => null }};
const window = {{}};
const BARE_NOTES = new Set(['ok','done']);
{snippet}
{script[ls_start:ls_end]}
{script[rr_start:rr_end]}
const qNotes = {json.dumps(expanded_notes, ensure_ascii=False)};
const pRoles = {json.dumps(sorted(port_roles), ensure_ascii=False)};
console.log(JSON.stringify({{
  badNotes: qNotes.map(n => [n, trQuotaNote(n)]).filter(([,v]) => /[\\uac00-\\ud7a3]/.test(v)),
  badRoles: pRoles.map(r => [r, trPortRole(r)]).filter(([,v]) => /[\\uac00-\\ud7a3]/.test(v)),
  badLogSay: Object.keys(LOG_SAY).map(k => [k, logSay(k)]).filter(([,v]) => /[\\uac00-\\ud7a3]/.test(v)),
  rrSlice: runReason({{state:'ok', role:'gate', note:'SLICE PASS'}}),
  rrAll: runReason({{state:'ok', role:'gate', note:'ALL PASS'}}),
  rrUnfin: runReason({{state:'fail', role:'gate', failed:[{{id:'G2', cases:1}}], note:'검사를 끝내지 못함'}}),
  rrMerge: runReason({{state:'ok', role:'merge', note:'병합 완료'}}),
  rrEnded: runReason({{state:'ended_unknown', role:'worker', note:'끝남(결과 모름)'}}),
  sysTexts: [
    '딸린 작업 1개 (실행 중 1개)',
    '딸린 작업 2개',
    '딸린 작업 3개 · Demo Root',
    '끝남(결과 모름)',
    '병합 완료',
    '이름 없는 일감 (WO-99)',
    '확인해 주세요',
    '게이트 판정 · WO-01 · G1,G7',
    '피드백 검사 · WO-02 · G2',
    '게이트 판정',
    '피드백 검사',
    '검토 (WO-03)',
    '문서 감사 (WO-04)',
    '검토',
    '문서 감사',
  ].map(s => trSysText(s)),
}}));
"""
        proc2 = subprocess.run([node, "-e", sweep_code], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        sw = json.loads(proc2.stdout)
        self.assertEqual(sw["badNotes"], [], f"untranslated quota notes: {sw['badNotes']}")
        self.assertEqual(sw["badRoles"], [], f"untranslated port roles: {sw['badRoles']}")
        self.assertEqual(sw["badLogSay"], [], f"untranslated LOG_SAY keys: {sw['badLogSay']}")
        self.assertEqual(sw["rrSlice"], "All slice gates passed")
        self.assertEqual(sw["rrAll"], "All gates passed")
        self.assertIn("Gates did not finish", sw["rrUnfin"])
        self.assertNotRegex(sw["rrUnfin"], r"[\uac00-\ud7a3]")
        self.assertEqual(sw["rrMerge"], "Merged")
        self.assertEqual(sw["rrEnded"], "Ended (unknown)")
        self.assertEqual(
            sw["sysTexts"],
            [
                "1 subtask(s) (1 running)",
                "2 subtask(s)",
                "3 subtask(s) · Demo Root",
                "Ended (unknown)",
                "Merged",
                "Untitled item (WO-99)",
                "Action needed",
                "Gate check · WO-01 · G1,G7",
                "Feedback check · WO-02 · G2",
                "Gate check",
                "Feedback check",
                "Review (WO-03)",
                "Doc audit (WO-04)",
                "Review",
                "Doc audit",
            ],
        )
        for stxt in sw["sysTexts"]:
            self.assertNotRegex(stxt, r"[\uac00-\ud7a3]", f"Hangul left in system text: {stxt}")


class TestSkillsAndAgentsI18n(unittest.TestCase):
    def test_agents_and_skills_have_english_ux(self) -> None:
        agents = (ROOT / "templates/roles/common/AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Reply in English", agents)
        claude = (ROOT / "templates/roles/common/CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("AGENTS.md", claude)
        self.assertIn("Shared workflow guide", claude)

        skill_paths = [
            ROOT / "templates/skills/handoff/SKILL.md",
            ROOT / "templates/skills/harness-info/SKILL.md",
            ROOT / "templates/skills/harness-models/SKILL.md",
            ROOT / "templates/skills/harness-refactor/SKILL.md",
            ROOT / "skills/global/harness-install/SKILL.md",
            ROOT / "skills/global/harness-new-repo/SKILL.md",
        ]
        for sp in skill_paths:
            if not sp.is_file():
                continue
            txt = sp.read_text(encoding="utf-8")
            self.assertIn("Reply in English", txt, str(sp))
            fm = txt.split("---", 2)[1] if txt.startswith("---") else ""
            self.assertRegex(fm, r"[a-z]{4,}\s+[a-z]{4,}", f"missing English trigger in {sp}")

        ref_txt = (ROOT / "templates/skills/harness-refactor/SKILL.md").read_text(encoding="utf-8")
        ref_fm = ref_txt.split("---", 2)[1] if ref_txt.startswith("---") else ""
        self.assertIn("explicit-only", ref_fm)
        self.assertIn("자동 실행하지 않는다", ref_fm)

        global_dir = Path.home() / ".agents" / "skills"
        if (ROOT / "skills/global").is_dir() and global_dir.is_dir():
            for name in ("harness-install", "harness-new-repo"):
                src = ROOT / "skills/global" / name / "SKILL.md"
                dst = global_dir / name / "SKILL.md"
                if src.is_file() and dst.is_file():
                    self.assertEqual(src.read_bytes(), dst.read_bytes(), f"out of sync: {name}")

    def test_board_nav_days_and_past_fold_i18n(self) -> None:
        html = (ROOT / "board/board.html").read_text(encoding="utf-8")
        self.assertIn('id="nav-days"', html)
        self.assertIn("data-past-p=", html)
        self.assertIn("Retention window", html)
        self.assertIn("표시 기간", html)
        self.assertIn("Hide past/external sessions", html)
        self.assertIn("과거·외부 세션 접기", html)


if __name__ == "__main__":
    unittest.main()
