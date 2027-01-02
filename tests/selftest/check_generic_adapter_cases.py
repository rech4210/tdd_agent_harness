"""generic 어댑터 경량화 PoC 시험.

남겨 둔 핵심 4가지(명령 실행, 시험 파일 구분, 약해진 시험 알림, 환경 점검)와
참고용(best-effort) LCOV 읽기 및 G1 미지원(fail-closed)을 검증한다.
사용: python tests/selftest/check_generic_adapter_cases.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "harness") not in sys.path:
    sys.path.insert(0, str(ROOT / "harness"))

from adapters.generic import adapter as gen  # noqa: E402
from adapters.tools import delegate_feedback  # noqa: E402


NODE_SAFE_RUNNER = r"""
import fs from "node:fs";
import path from "node:path";
import { PassThrough } from "node:stream";
import { run } from "node:test";
import { junit, lcov } from "node:test/reporters";

const args = process.argv.slice(2);
let junitOut = "";
let lcovOut = "";
const files = [];
for (let i = 0; i < args.length; i++) {
  if (args[i] === "--junit") { junitOut = args[++i]; }
  else if (args[i] === "--lcov") { lcovOut = args[++i]; }
  else { files.push(path.resolve(args[i])); }
}
const stream = run({ files, coverage: Boolean(lcovOut) });
let leafTests = 0;
let failed = 0;
stream.on("test:pass", (ev) => {
  if (ev.details && ev.details.type === "suite") return;
  const base = path.resolve(ev.file || "");
  if (ev.nesting === 0 && (path.resolve(ev.name || "") === base || ev.name === base)) return;
  leafTests++;
});
stream.on("test:fail", () => { failed++; });
const jIn = new PassThrough({ objectMode: true });
let jBuf = "";
const jDone = (async () => { for await (const chunk of junit(jIn)) jBuf += chunk; })();
let lIn = null;
let lBuf = "";
let lDone = Promise.resolve();
if (lcovOut) {
  lIn = new PassThrough({ objectMode: true });
  lDone = new Promise((resolve, reject) => {
    lcov.on("data", (c) => { lBuf += c; });
    lcov.on("end", resolve);
    lcov.on("error", reject);
  });
  lIn.pipe(lcov);
}
stream.on("data", (ev) => { jIn.write(ev); if (lIn) lIn.write(ev); });
stream.on("end", () => { jIn.end(); if (lIn) lIn.end(); });
await Promise.all([jDone, lDone]);
if (junitOut) { fs.mkdirSync(path.dirname(junitOut), { recursive: true }); fs.writeFileSync(junitOut, jBuf, "utf8"); }
if (lcovOut) { fs.mkdirSync(path.dirname(lcovOut), { recursive: true }); fs.writeFileSync(lcovOut, lBuf, "utf8"); }
if (failed > 0 || leafTests === 0) process.exit(1);
""".lstrip()


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "PoC Tester"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "poc@example.invalid"], cwd=repo, check=True, capture_output=True)


def _git_commit_all(repo: Path, msg: str) -> str:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def _copy_harness_into(dst: Path) -> None:
    for rel in ("harness", "adapters", "templates", "config", "docs"):
        src = ROOT / rel
        if src.is_dir():
            shutil.copytree(src, dst / rel, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


class GenericAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gen-poc-")
        self.top = Path(self._tmp.name)
        self.live = self.top / "live"
        self.live.mkdir()
        self.env = {
            **os.environ,
            "HARNESS_LIVE_DIR": str(self.live),
            "HARNESS_LIVE_DISABLE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(cmd, cwd=cwd, env=self.env, capture_output=True, text=True, encoding="utf-8", errors="replace")

    def _make_generic_repo(self, name: str, gates_toml: str) -> Path:
        repo = self.top / name
        repo.mkdir()
        _copy_harness_into(repo)
        (repo / "reports").mkdir(exist_ok=True)
        (repo / "config" / "gates.toml").write_text(gates_toml, encoding="utf-8", newline="\n")
        _init_git_repo(repo)
        return repo

    def test_01_resolve_command_and_is_test_path(self) -> None:
        self.assertEqual(
            gen.resolve_command(["__nonexistent_harness_cmd__", "test"]),
            ["__nonexistent_harness_cmd__", "test"],
        )
        expected_npm = shutil.which("npm") if os.name == "nt" else None
        self.assertEqual(gen.resolve_command(["npm", "test"]), [expected_npm or "npm", "test"])
        for rel in ("tests/a.js", "test/a.js", "src/__tests__/b.ts", "pkg/foo_test.go", "src/math.test.mjs", "src/ui.spec.tsx", "src/CalcTest.java"):
            self.assertTrue(gen.is_test_path(rel), rel)
        for rel in ("src/app.js", "src/testing.ts", "cmd/server/main.go"):
            self.assertFalse(gen.is_test_path(rel), rel)

    def test_02_weakening_detection_and_small_change_guard(self) -> None:
        pat = re.compile(gen.TEST_NAME_PATTERN)
        for sample in (
            "test('adds numbers', () => {})",
            'it("renders", () => {})',
            "func TestParse(t *testing.T) {",
            "fn test_sum() {",
            "def test_add():",
        ):
            m = pat.search(sample)
            self.assertIsNotNone(m, sample)
            self.assertTrue(any(g for g in m.groups()), sample)

        repo = self._make_generic_repo(
            "weak",
            '[harness]\nflow = "build_first"\nadapter = "generic"\n\n[[gate]]\nid = "G2"\nname = "stub"\ncmd = ["echo", "ok"]\n',
        )
        (repo / "config" / "slices.toml").write_text('[slice.S1]\ntitle = "S1"\nrisk = "low"\n', encoding="utf-8")
        (repo / "src").mkdir()
        (repo / "src" / "app.js").write_text("export const a = 1;\n", encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "app.test.js").write_text(
            "test('case one', () => { expect(1).toBe(1); });\n"
            "test('case two', () => { expect(2).toBe(2); });\n",
            encoding="utf-8",
        )
        base = _git_commit_all(repo, "base")
        (repo / "src" / "app.js").write_text("export const a = 2;\n", encoding="utf-8")
        (repo / "tests" / "app.test.js").write_text(
            "test.skip('case one', () => { expect(1).toBe(1); });\n",
            encoding="utf-8",
        )
        head = _git_commit_all(repo, "weaken")
        p = self._run(
            [
                sys.executable, "-B", "-c",
                "import sys, json; sys.path.insert(0, 'harness'); import flow; "
                f"print(json.dumps({{'weak': flow.weakened({base!r}, {head!r}), 'why': flow.why_not_small('S1', {base!r}, {head!r})}}, ensure_ascii=False))",
            ],
            repo,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertTrue(data["weak"])
        self.assertEqual(data["why"], "시험이 약해졌다")

    def test_03_tolerant_advisory_lcov_never_false_fails(self) -> None:
        lcov_path = self.top / "relaxed.info"
        # Intentionally has LF mismatch and missing BRDA/BRF on one file (common in JS/Go tools)
        lcov_path.write_text(
            "\n".join([
                "TN:",
                "SF:src/a.js",
                "DA:1,2",
                "DA:2,0",
                "LF:99",
                "BRDA:1,0,0,-",
                "BRDA:1,0,1,3",
                "end_of_record",
                "SF:./src/a.js",
                "DA:2,1",
                "BRDA:1,0,0,1",
                "end_of_record",
                "SF:src/lines_only.js",
                "DA:1,5",
                "end_of_record",
            ]) + "\n",
            encoding="utf-8",
        )
        got = gen.read_coverage(lcov_path, root=self.top)
        self.assertEqual(got["src/a.js"], {"lines_total": 2, "lines_covered": 2, "branches_total": 2, "branches_covered": 2})
        self.assertEqual(got["src/lines_only.js"], {"lines_total": 1, "lines_covered": 1, "branches_total": 0, "branches_covered": 0})

    def test_04_node_flow_verify_g2_blocks_g3_advisory(self) -> None:
        if shutil.which("node") is None:
            self.skipTest("node CLI not available")
        repo = self._make_generic_repo(
            "node_flow",
            """
[harness]
flow = "build_first"
adapter = "generic"

[[gate]]
id = "G2"
name = "Node 단위 시험"
cmd = ["node", "scripts/run_tests.mjs", "--junit", "reports/junit.xml", "--lcov", "reports/lcov.info", "tests/math.test.mjs"]
test_report = "reports/junit.xml"

[[gate]]
id = "G3"
name = "LCOV 분기 커버리지"
kind = "coverage"
report = "reports/lcov.info"
[gate.min_branch_percent]
"src" = 100
""".lstrip(),
        )
        (repo / "config" / "slices.toml").write_text('[slice.S1]\ntitle = "S1"\nrisk = "low"\n', encoding="utf-8")
        (repo / "scripts").mkdir()
        (repo / "scripts" / "run_tests.mjs").write_text(NODE_SAFE_RUNNER, encoding="utf-8")
        (repo / "src").mkdir()
        (repo / "src" / "math.mjs").write_text("export function sign(x) { return x >= 0 ? 1 : -1; }\n", encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "math.test.mjs").write_text(
            "import test from 'node:test';\n"
            "import assert from 'node:assert/strict';\n"
            "import { sign } from '../src/math.mjs';\n"
            "test('positive only', () => { assert.equal(sign(1), 1); });\n",
            encoding="utf-8",
        )
        _git_commit_all(repo, "init node_flow")
        p_start = self._run([sys.executable, "-B", "harness/flow.py", "start", "--slice", "S1"], repo)
        self.assertEqual(p_start.returncode, 0, p_start.stdout + p_start.stderr)
        p_ver = self._run([sys.executable, "-B", "harness/flow.py", "verify", "--slice", "S1"], repo)
        self.assertEqual(p_ver.returncode, 0, p_ver.stdout + p_ver.stderr)
        self.assertIn("G3", p_ver.stdout)

    def test_05_junit_failures_blocked(self) -> None:
        cases = [
            ("fail", '<testsuites><testcase name="a"><failure>boom</failure></testcase></testsuites>'),
            ("skip", '<testsuites><testcase name="a"><skipped/></testcase></testsuites>'),
            ("zero", "<testsuites></testsuites>"),
            ("corrupt", "<testsuites><testcase"),
            ("missing", None),
        ]
        for label, body in cases:
            with self.subTest(case=label):
                writer = (
                    "import pathlib; pathlib.Path('reports/junit.xml').write_text(" + repr(body) + ", encoding='utf-8')"
                    if body is not None else "pass"
                )
                repo = self._make_generic_repo(
                    f"junit_{label}",
                    f'[harness]\nflow = "build_first"\nadapter = "generic"\n\n[[gate]]\nid = "G2"\nname = "JUnit"\ncmd = ["{sys.executable.replace(chr(92), "/")}", "-c", "{writer.replace(chr(34), chr(92)+chr(34))}"]\ntest_report = "reports/junit.xml"\n',
                )
                _git_commit_all(repo, f"init {label}")
                p = self._run([sys.executable, "-B", "harness/run_gates.py", "--role", "implementer", "--base", "HEAD"], repo)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)

    def test_06_g1_unsupported_and_doctor(self) -> None:
        self.assertFalse(gen.SUPPORTS_IMPORT_GRAPH)
        with self.assertRaises(NotImplementedError):
            gen.import_graph(ROOT)
        self.assertNotIn("lcov.info", delegate_feedback.OPTIONAL_REPORT_CLEANUP_FILES)
        repo = self._make_generic_repo(
            "doctor_g1",
            """
[harness]
flow = "build_first"
adapter = "generic"

[[gate]]
id = "G1"
name = "아키텍처 적합성"
kind = "architecture"
src = "src"

[[gate]]
id = "G3"
name = "JSON 커버리지"
kind = "coverage"
report = "reports/coverage.json"
[gate.min_branch_percent]
"src" = 100
""".lstrip(),
        )
        (repo / "config" / "architecture.toml").unlink(missing_ok=True)
        _git_commit_all(repo, "init doctor")
        p = self._run([sys.executable, "-B", "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G1"], repo)
        self.assertEqual(p.returncode, 1)
        doc = self._run([sys.executable, "-B", "harness/doctor.py"], repo)
        self.assertEqual(doc.returncode, 1)
        self.assertIn("kind='architecture'", doc.stdout)
        self.assertIn(".json 미지원", doc.stdout)

    def test_07_new_slice_works_without_mutation_draft(self) -> None:
        repo = self._make_generic_repo("ns", '[harness]\nflow = "build_first"\nadapter = "generic"\n')
        p = self._run(
            [
                sys.executable, "-B", "-c",
                "import sys; sys.path.insert(0, 'harness'); import new_slice; "
                "txt = new_slice.format_slices_section('WO-1', 't', ['src/a.js'], ['tests/a.test.js'], 'low', []); "
                "assert '[slice.WO-1]' in txt and 'mutation_config' not in txt",
            ],
            repo,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_08_windows_cmd_resolution_and_singular_test_dir(self) -> None:
        with mock.patch.object(gen.os, "name", "nt"), mock.patch.object(gen.shutil, "which", return_value=r"C:\tools\npm.cmd") as m_which:
            self.assertEqual(gen.resolve_command(["npm", "test"]), [r"C:\tools\npm.cmd", "test"])
            m_which.assert_called_once_with("npm")
            # Already has suffix -> do not re-resolve
            m_which.reset_mock()
            self.assertEqual(gen.resolve_command(["npm.cmd", "test"]), ["npm.cmd", "test"])
            m_which.assert_not_called()
        with mock.patch.object(gen.os, "name", "posix"), mock.patch.object(gen.shutil, "which", return_value="/usr/bin/npm") as m_which:
            self.assertEqual(gen.resolve_command(["npm", "test"]), ["npm", "test"])
            m_which.assert_not_called()
        if os.name == "nt" and shutil.which("npm.cmd"):
            cmd = gen.resolve_command(["npm", "--version"])
            self.assertEqual(Path(cmd[0]).suffix.lower(), ".cmd")
            p = subprocess.run(cmd, capture_output=True, text=True, shell=False)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for rel in ("test/mocha.js", "packages/core/test/math.mjs", "test"):
            self.assertTrue(gen.is_test_path(rel), rel)
        for rel in ("src/testing.ts", "src/attest.js", "src/contest/a.js"):
            self.assertFalse(gen.is_test_path(rel), rel)

    def test_09_node_option_skip_and_only_weakening(self) -> None:
        repo = self._make_generic_repo(
            "weak_node",
            '[harness]\nflow = "build_first"\nadapter = "generic"\n\n[[gate]]\nid = "G2"\nname = "stub"\ncmd = ["echo", "ok"]\n',
        )
        (repo / "config" / "slices.toml").write_text('[slice.S1]\ntitle = "S1"\nrisk = "low"\n', encoding="utf-8")
        (repo / "src").mkdir()
        (repo / "src" / "app.js").write_text("export const a = 1;\n", encoding="utf-8")
        (repo / "test").mkdir()
        (repo / "test" / "app.test.js").write_text(
            "test('case one', () => { expect(1).toBe(1); });\n"
            "test('case two', () => { expect(2).toBe(2); });\n"
            "test('case three', { skip: false }, () => { expect(3).toBe(3); });\n",
            encoding="utf-8",
        )
        base = _git_commit_all(repo, "base")
        (repo / "src" / "app.js").write_text("export const a = 2;\n", encoding="utf-8")
        (repo / "test" / "app.test.js").write_text(
            "test('case one', { skip: true }, () => { expect(1).toBe(1); });\n"
            "test.only('case two', () => { expect(2).toBe(2); });\n"
            "test('case three', { skip: false }, () => { expect(3).toBe(3); });\n",
            encoding="utf-8",
        )
        head = _git_commit_all(repo, "weaken")
        p = self._run(
            [
                sys.executable, "-B", "-c",
                "import sys, json; sys.path.insert(0, 'harness'); import flow; "
                f"print(json.dumps(flow.weakened({base!r}, {head!r}), ensure_ascii=False))",
            ],
            repo,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        found = json.loads(p.stdout)
        joined = "\n".join(found)
        self.assertIn("테스트 건너뛰기 1곳", joined)
        self.assertIn("일부 테스트만 실행 (.only) 1곳", joined)

        # Also verify skip: 1 and skip: 'reason' match while skip: false does not
        skip_pat = re.compile(gen.GAMING_PATTERNS[1][0])
        self.assertIsNotNone(skip_pat.search("it('a', { skip: 1 }, () => {})"))
        self.assertIsNotNone(skip_pat.search("describe('a', { skip: 'wip' }, () => {})"))
        self.assertIsNone(skip_pat.search("test('a', { skip: false }, () => {})"))

    def test_10_java_test_name_pattern(self) -> None:
        pat = re.compile(gen.TEST_NAME_PATTERN)
        for sample, expected in (
            ("    public void testSum() {", "testSum"),
            ("void testEdgeCase() {", "testEdgeCase"),
        ):
            m = pat.search(sample)
            self.assertIsNotNone(m, sample)
            got = next(g for g in m.groups() if g)
            self.assertEqual(got, expected)

    def test_11_doctor_rejects_gate_dict_typo_and_non_dict_item(self) -> None:
        repo_dict = self._make_generic_repo(
            "doc_typo",
            '[harness]\nflow = "build_first"\nadapter = "generic"\n\n[gate]\nid = "G2"\nname = "bad"\ncmd = ["echo", "ok"]\n',
        )
        res_dict = gen.doctor(repo_dict)
        self.assertTrue(any(name == "gates.toml 형식" and not ok and "[[gate]]" in detail for name, ok, detail in res_dict), res_dict)
        doc_p = self._run([sys.executable, "-B", "harness/doctor.py"], repo_dict)
        self.assertEqual(doc_p.returncode, 1, doc_p.stdout + doc_p.stderr)
        self.assertIn("[[gate]]", doc_p.stdout)

        repo_elem = self._make_generic_repo(
            "doc_elem",
            'gate = ["not-a-dict"]\n\n[harness]\nflow = "build_first"\nadapter = "generic"\n',
        )
        res_elem = gen.doctor(repo_elem)
        self.assertTrue(any("gates.toml 형식" in name and not ok for name, ok, _ in res_elem), res_elem)

    def test_12_external_lcov_parent_path_isolated(self) -> None:
        lcov_path = self.top / "ext.info"
        lcov_path.write_text(
            "\n".join([
                "SF:src/lib.js",
                "DA:1,1",
                "DA:2,0",
                "end_of_record",
                "SF:../src/lib.js",
                "DA:2,5",
                "end_of_record",
                "SF:./src/lib.js",
                "DA:3,1",
                "end_of_record",
                "SF:..",
                "DA:1,1",
                "end_of_record",
                "SF:src/../../other/lib.js",
                "DA:1,1",
                "end_of_record",
            ]) + "\n",
            encoding="utf-8",
        )
        repo_root = self.top / "repo"
        repo_root.mkdir()
        got = gen.read_coverage(lcov_path, root=repo_root)
        # Internal src/lib.js and ./src/lib.js merge (lines 1,2,3 -> 2 covered, line 2 still 0!)
        self.assertEqual(got["src/lib.js"], {"lines_total": 3, "lines_covered": 2, "branches_total": 0, "branches_covered": 0})
        # External paths are isolated under <external>: prefix
        self.assertEqual(got["<external>:../src/lib.js"], {"lines_total": 1, "lines_covered": 1, "branches_total": 0, "branches_covered": 0})
        self.assertEqual(got["<external>:.."], {"lines_total": 1, "lines_covered": 1, "branches_total": 0, "branches_covered": 0})
        self.assertEqual(got["<external>:../other/lib.js"], {"lines_total": 1, "lines_covered": 1, "branches_total": 0, "branches_covered": 0})
        # Windows drive path outside base_root and leading dotfile preservation
        self.assertEqual(gen._best_effort_rel("D:/other/src/lib.js", Path("C:/repo")), "<external>:D:/other/src/lib.js")
        self.assertEqual(gen._best_effort_rel("C:/repo/../other/lib.js", Path("C:/repo")), "<external>:../other/lib.js")
        self.assertEqual(gen._best_effort_rel("./.env.js", repo_root), ".env.js")


if __name__ == "__main__":
    unittest.main()
