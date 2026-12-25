"""WO-H99: real configured GT before registered implementer launch.

Only isolated synthetic Git repositories; no model/Orca launch or consumer config.
Synthetic approvals below exercise the parser and are not user approvals.
H190 경량화: 정상 1 · 미결정 거부(자동 · 수동) · 범위 보존(06) · 잘못된 GT 설정 거부(11) · 이전 기록과 무관한 재판정(13) · 워커의 원본 대체 거부 · GT 명령 오류 거부만 남김(외부 검토 r1 반영).
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
sys.path.insert(0, str(ROOT / "harness"))

BASE_GATES = '''[harness]
adapter="python"
locked=["tests/**", "specs/**"]
[[gate]]
id="GA"
name="assignment fixture"
cmd=["python", "-B", "harness/check_assignments.py"]
'''
GT = '''[[gate]]
id="GT"
name="real traceability fixture"
kind="traceability"
requirements=["specs/*/spec.md"]
decisions=["reports/decisions.md"]
modules=["tests/test_*.py"]
checks=["header","id_format","forward","backward","assumptions","needs_clarification"]
'''
SLICES = '''[slice.IMPL]
wo="WO-99"
title="GT start fixture"
files=["src/result.txt"]
[slice.DOC]
wo="WO-99"
title="research fixture"
files=["reports/result.md"]
'''
SPEC = '# Fixture\n- **FR-001**: retain the input\n\n## Assumptions\n- Input is local → D-01\n'
TEST = '"""Fixture.\nguards: FR-001, D-01\ntechnique: equivalence\nchecklist: B-1\n"""\ndef test_one():\n    assert True\n'


def cmd(root, *args):
    p = subprocess.run(list(args), cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode:
        raise RuntimeError(p.stdout + p.stderr)
    return p.stdout.strip()


def commit(root):
    cmd(root, "git", "add", ".")
    cmd(root, "git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")


def state(root):
    files = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in root.rglob("*") if p.is_file() and ".git" not in p.relative_to(root).parts}
    dirs = sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_dir() and '.git' not in p.relative_to(root).parts)
    return (cmd(root, "git", "rev-parse", "HEAD"), cmd(root, "git", "ls-files", "-s"), cmd(root, "git", "status", "--porcelain"), files, dirs)


class Runner:
    id = "fixture"
    launched = False

    def __init__(self, workspace, role):
        self.workspace, self.role = workspace, role

    def launch(self, contract):
        self.launched = True
        agent, family = ("agy", "google") if self.role == "implementer" else ("codex", "openai")
        return {"workspace": str(self.workspace), "session_id": "synthetic", "agent": agent,
                "model": "fixture-" + agent, "family": family, "permission": {"sandbox": "workspace-write", "approval": "never"},
                "status": "running", "source": "synthetic fixture, not live runtime"}

    def stop(self, contract):
        pass


class StartGtCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="h99-gt-")
        cls.base = Path(cls.tmp.name).resolve()
        cls.seed = cls.base / "seed"
        cls.seed.mkdir()
        for name in ("harness", "adapters", "templates"):
            shutil.copytree(ROOT / name, cls.seed / name, ignore=shutil.ignore_patterns("__pycache__", "selftest", "UPSTREAM"))
        shutil.copytree(ROOT / "templates/config", cls.seed / "config")
        r = cls.seed
        for name in ("docs", "reports", "src", "tests", "specs/001-fixture"):
            (r / name).mkdir(parents=True, exist_ok=True)
        (r / "docs/HANDOFF.md").write_text('# Synthetic\n\n상태: fixture\n', encoding="utf-8")
        (r / "src/result.txt").write_text('original\n', encoding="utf-8")
        (r / "tests/test_one.py").write_text(TEST, encoding="utf-8")
        (r / "specs/001-fixture/spec.md").write_text(SPEC, encoding="utf-8")
        (r / "reports/decisions.md").write_text('# Decisions\n## D-01 local input\n', encoding="utf-8")
        (r / "config/agents.toml").write_text('[agents.codex]\nfamily="openai"\n[agents.agy]\nfamily="google"\n[agents.claude]\nfamily="anthropic"\n', encoding="utf-8")
        (r / "config/assignments.toml").write_text('[slice.IMPL]\nstatus="open"\nspec_author="codex"\ntest_author="codex"\nimplementer="agy"\nadversary="claude"\nmutation_auditor="claude"\n[slice.DOC]\nstatus="open"\ndoc_editor="codex"\ndoc_auditor="agy"\n', encoding="utf-8")
        (r / "config/slices.toml").write_text(SLICES, encoding="utf-8")
        (r / "config/gates.toml").write_text(BASE_GATES + GT, encoding="utf-8")
        models = {a: {"model": "fixture-" + a, "family": f, "effort": "medium"} for a, f in (("codex", "openai"), ("agy", "google"), ("claude", "anthropic"))}
        approvals = {"A1": {"by": "user", "kind": "role-transition", "presets": ["codex-lead"], "handoff": "docs/HANDOFF.md", "models": models}}
        for key, runner, role, sl, agent, family, paths in (("E1", "fixture", "implementer", "IMPL", "agy", "google", ["src/result.txt"]), ("M1", "manual", "implementer", "IMPL", "agy", "google", ["src/result.txt"]), ("D1", "fixture", "doc_editor", "DOC", "codex", "openai", ["reports/result.md"])):
            approvals[key] = {"by": "user", "kind": "execution", "wo": "WO-99", "slice": sl, "role": role, "agent": agent, "model": "fixture-" + agent, "family": family, "runner": runner, "paths": paths}
        (r / "reports/approvals.json").write_text(json.dumps({"schema": 1, "approvals": approvals}), encoding="utf-8")
        evs = [{"kind": "wo_class", "tier": "T1", "risk": "medium", "basis": "prospective", "confirmed_by": "synthetic-user"}, {"kind": "review_run", "contract_defects": 0}, {"kind": "human_wait_end", "stage": "H3"}]
        (r / "reports/events.jsonl").write_text(''.join(json.dumps({"wo": "WO-99", "ts": "2026-10-31T00:00:00Z", **e}) + '\n' for e in evs), encoding="utf-8")
        cmd(r, "git", "init", "-q", "-b", "main")
        cmd(r, "git", "config", "core.autocrlf", "false")
        cmd(r, PY, "-B", "harness/check_protected_paths.py", "--write-lock")
        commit(r)
        cmd(r, "git", "tag", "wo99-base")
        sha = cmd(r, "git", "rev-parse", "HEAD")
        cmd(r, PY, "-B", "harness/roles.py", "--preset", "codex-lead", "--activate", "--approval-ref", sha + ':reports/approvals.json#A1')
        commit(r)
        spec = importlib.util.spec_from_file_location("h99_execution", ROOT / "harness/execution.py")
        cls.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.api)

    @classmethod
    def tearDownClass(cls):
        assert Path(cls.tmp.name).resolve() == cls.base
        cls.tmp.cleanup()

    def setUp(self):
        self.case = tempfile.TemporaryDirectory(prefix="case-", dir=self.base)
        self.addCleanup(self.case.cleanup)
        self.root = Path(self.case.name) / 'origin'
        cmd(self.base, 'git', '-c', 'core.autocrlf=false', 'clone', '--quiet', '--no-hardlinks', str(self.seed), str(self.root))
        cmd(self.root, 'git', 'config', 'core.autocrlf', 'false')
        self.starts = 0

    def prepare(self, spec=SPEC, gates=BASE_GATES + GT, override=''):
        (self.root / 'specs/001-fixture/spec.md').write_text(spec, encoding='utf-8')
        (self.root / 'config/gates.toml').write_text(gates, encoding='utf-8')
        (self.root / 'config/slices.toml').write_text(SLICES + override, encoding='utf-8')
        if cmd(self.root, 'git', 'status', '--porcelain'):
            cmd(self.root, PY, '-B', 'harness/check_protected_paths.py', '--write-lock')
            commit(self.root)

    def start(self, manual=False, role='implementer', shadow=False):
        sha = cmd(self.root, 'git', 'rev-parse', 'HEAD')
        self.starts += 1
        worker = Path(self.case.name) / ('worker' + str(self.starts))
        cmd(self.root, 'git', '-c', 'core.autocrlf=false', 'clone', '--quiet', '--no-hardlinks', str(self.root), str(worker))
        if shadow:
            (worker / 'specs/001-fixture/spec.md').write_text(SPEC, encoding='utf-8')
            (worker / 'config/gates.toml').write_text(BASE_GATES, encoding='utf-8')
            commit(worker)
        runner = Runner(worker, role)
        task = {"wo": "WO-99", "slice": 'IMPL' if role == 'implementer' else 'DOC', "role": role, "base": sha,
                "approval_ref": sha + ':reports/approvals.json#' + ('M1' if manual else 'E1' if role == 'implementer' else 'D1')}
        before = state(self.root)
        try:
            result = self.api.start_manual(self.root, task, worker, 'synthetic lead verification') if manual else self.api.start(self.root, task, runner)
        except ValueError as error:
            self.assertEqual(state(self.root), before, 'rejection mutated origin')
            self.assertFalse(runner.launched, 'GT rejected after worker launch')
            raise error
        after = state(self.root)
        self.assertEqual(after[:2], before[:2], 'success changed HEAD/index')
        self.assertEqual({p:h for p,h in after[3].items() if not p.startswith('reports/executions/')}, {p:h for p,h in before[3].items() if not p.startswith('reports/executions/')}, 'success wrote outside registration')
        self.assertEqual([p for p in after[4] if p != 'reports/executions' and not p.startswith('reports/executions/')], [p for p in before[4] if p != 'reports/executions' and not p.startswith('reports/executions/')], 'success left cache directories')
        return result

    def reject_gt(self, detail, **options):
        with self.assertRaises(ValueError) as caught:
            self.start(**options)
        self.assertIn('GT', str(caught.exception))
        self.assertIn(detail, str(caught.exception))

    def test_01_auto_pass(self):
        self.prepare()
        self.assertTrue(self.start())

    def test_03_auto_undecided_reject(self):
        self.prepare(SPEC.replace('retain the input', 'retain the input [NEEDS CLARIFICATION]'))
        self.reject_gt('명확화')

    def test_04_manual_undecided_reject(self):
        self.prepare(SPEC.replace('local → D-01', 'local → [결정 대기]'))
        self.reject_gt('가정', manual=True)

    def test_09_worker_cannot_replace_origin(self):
        self.prepare(SPEC.replace('local → D-01', 'local → [결정 대기]'))
        self.reject_gt('가정', shadow=True)

    def test_10_gt_command_error_reject(self):
        self.prepare(gates=BASE_GATES + '[[gate]]\nid="GT"\nname="error fixture"\ncmd=' + json.dumps(["python", "-c", 'import sys; print("GT sentinel"); sys.exit(3)']) + '\n')
        self.reject_gt('GT sentinel')

    def test_06_scope_preserved(self):
        scoped = SPEC + '\n## Requirements\n- **FR-002**: [NEEDS CLARIFICATION] later scope\n'
        self.prepare(scoped)
        self.reject_gt('GT')
        self.prepare(scoped, override='\n[slice.IMPL.override.GT]\nin_scope=["FR-002"]\n')
        self.reject_gt('GT')
        self.prepare(scoped, override='\n[slice.IMPL.override.GT]\nin_scope=["FR-001"]\n')
        self.assertTrue(self.start())

    def test_11_malformed_gt_reject(self):
        self.prepare(gates=(BASE_GATES + GT).replace('checks=["header","id_format","forward","backward","assumptions","needs_clarification"]', 'checks=7'))
        self.reject_gt('checks')

    def test_13_fresh_sha_and_prior_record_preserved(self):
        self.prepare(SPEC.replace('local → D-01', 'local → [결정 대기]'))
        old = self.root/'reports/executions/old'
        old.mkdir(parents=True)
        (old/'contract.json').write_text('{"status":"completed","accepted":true}',encoding='utf-8')
        commit(self.root)
        self.reject_gt('가정')
        self.prepare()
        self.assertTrue(self.start())
        self.prepare(SPEC.replace('local → D-01', 'local → [결정 대기]'))
        self.reject_gt('가정')


if __name__ == '__main__':
    unittest.main(verbosity=2)
