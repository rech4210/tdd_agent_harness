"""역할 인계 · 수동 검증 핵심 (WO-H63 · H64 · H83 · H190 경량화).

정상 인계 · 거부 · 복구 · CRLF 무시만 남긴 한 파일. 합성 Git 복제본에서만 돈다(ROOT 를 바꾸지 않는다).
승인 fixture 는 합성 유지자 증거이며 실제 사용자 승인이 아니다.
공용 fixture: 다른 사례 파일(check_finish_work)이
FlexibilityCases 의 사례 이름 · 도우미와 이 모듈의 execution_cases · ROOT · PY · command · fixture · git · snap 을 가져다 쓴다 — 이름 · 시그니처 유지.
사용: python harness/selftest/check_role_flexibility_cases.py
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

import check_execution_contract_cases as execution_cases
from check_execution_contract_cases import ROOT, PY, command, fixture, git, snap  # noqa: F401  (다른 사례 파일이 재사용)

class FlexibilityCases(unittest.TestCase):
    setUp = execution_cases.ExecutionCases.setUp

    commit = execution_cases.ExecutionCases.commit

    rejected = execution_cases.ExecutionCases.rejected

    def prepare_manual(self):
        p = self.root / 'reports/role-approvals.json'
        data = json.loads(p.read_text())
        data['approvals']['M1'] = dict(data['approvals']['E1'], runner='manual')
        p.write_text(json.dumps(data), encoding='utf-8')
        self.commit()
        self.base = git(self.root, 'rev-parse', 'HEAD')
        self.task.update(base=self.base, approval_ref=self.base + ':reports/role-approvals.json#M1')
        self.workspace = Path(self.tmp.name) / 'manual-worker'
        git(self.root, 'clone', '--quiet', '--no-hardlinks', str(self.root), str(self.workspace))

    def manual_start(self, note='Lead checked declared assignment and approved scope; live Orca unavailable'):
        return self.api.start_manual(self.root, self.task, self.workspace, note)

    def manual_ready(self):
        self.prepare_manual()
        run = self.manual_start()
        (self.workspace / 'reports/result.md').write_text('manual candidate\n', encoding='utf-8')
        return run

    def manual_check(self, run):
        return self.api.check_manual(self.root, run, 'Lead reviewed work completion and candidate files')

    def manual_accept(self, run):
        return self.api.accept_manual(self.root, run, 'Lead reviewed diff, static checks and unverified runtime limitation')

    def contract(self, run):
        return json.loads((self.root / 'reports/executions' / run / 'contract.json').read_text(encoding='utf-8'))

    def handover(self, preset='claude-lead'):
        return command(self.root, PY, '-B', 'harness/roles.py', '--activate', '--handover', '--preset', preset,
                       '--approval-ref', self.base + ':reports/role-approvals.json#A1')

    def require_handover(self, preset='claude-lead'):
        p = self.handover(preset)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        check = command(self.root, PY, '-B', 'harness/roles.py', '--check')
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_01_manual_control_and_honest_evidence(self):
        run = self.manual_ready()
        c = self.contract(run)
        self.assertEqual(c['mode'], 'manual')
        self.assertEqual(c['runtime_verification'], 'unverified')
        self.assertIsNone(c.get('observed_model'))
        self.assertIsNone(c.get('permission'))
        checked = self.manual_check(run)
        self.assertEqual(checked['static_validation'], 'passed')
        self.assertEqual(checked['runtime_verification'], 'unverified')
        accepted = self.manual_accept(run)
        self.assertEqual(accepted['runtime_verification'], 'unverified')
        self.assertEqual((self.root / 'reports/result.md').read_text(), 'manual candidate\n')

    def test_02_manual_start_requires_note(self):
        self.prepare_manual()
        self.rejected(lambda: self.manual_start('  '))
        self.assertFalse((self.root / 'reports/result.md').exists())

    def test_08_forbidden_change_stays_blocked(self):
        run = self.manual_ready()
        (self.workspace / 'src/example.txt').write_text('forbidden')
        self.rejected(lambda: self.manual_check(run))
        self.rejected(lambda: self.manual_accept(run))
        self.assertEqual((self.root / 'src/example.txt').read_text(), 'original\n')

    def test_05_manual_requires_manual_approval(self):
        self.rejected(lambda: self.manual_start())

    def test_10_manual_cannot_be_promoted_to_strict(self):
        run = self.manual_ready()
        self.manual_check(run)
        fake = execution_cases.FakeRunner(self.workspace)
        fake.id = 'manual'
        fake.status = 'completed'
        self.rejected(lambda: self.api.check(self.root, run, fake))
        self.rejected(lambda: self.api.accept(self.root, run, fake))

    def test_11_strict_cannot_be_accepted_as_manual(self):
        run = self.api.start(self.root, self.task, self.runner)
        (self.workspace / 'reports/result.md').write_text('strict candidate')
        self.rejected(lambda: self.manual_check(run))
        self.rejected(lambda: self.manual_accept(run))

    def test_22_new_slice_uses_new_preset(self):
        self.manual_ready()
        self.require_handover()
        p = command(self.root, PY, '-B', 'harness/new_slice.py', '--slice', 'WO-64', '--title', 'new defaults', '--files', 'src/example.txt', '--tests', 'tests/unit/test_x.py', '--risk', 'low')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('test_author = "claude"', p.stdout)

    def test_12_manual_handover_preserves_and_accepts_old_task(self):
        run = self.manual_ready()
        old = self.contract(run)
        assignments = (self.root / 'config/assignments.toml').read_bytes()
        self.require_handover()
        self.assertEqual((self.root / 'config/assignments.toml').read_bytes(), assignments)
        for key in ('role', 'agent', 'model', 'family', 'base', 'approval_ref', 'task_paths'):
            self.assertEqual(self.contract(run)[key], old[key])
        self.manual_check(run)
        self.manual_accept(run)
        self.assertEqual((self.root / 'reports/result.md').read_text(), 'manual candidate\n')

    def test_16_unrelated_head_advance_blocked(self):
        run = self.manual_ready()
        self.require_handover()
        (self.root / 'src/example.txt').write_text('unrelated product change')
        git(self.root, 'add', 'AGENTS.md', 'CLAUDE.md', 'docs/HANDOFF.md', 'config/role-state.json', 'src/example.txt')
        git(self.root, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'mixed handover and product change')
        self.rejected(lambda: self.manual_check(run))

    def test_19_handover_does_not_allow_worker_reassignment(self):
        run = self.manual_ready()
        self.require_handover()
        p = self.root / 'config/assignments.toml'
        p.write_text(p.read_text().replace('doc_editor="codex"', 'doc_editor="claude"'))
        self.rejected(lambda: self.manual_check(run))

    def test_29_manual_implementer_requires_bound_gates(self):
        run = self.manual_impl()
        self.manual_check(run)
        self.rejected(lambda: self.manual_accept(run))
        self.assertEqual((self.root / 'src/example.txt').read_text(), 'original\n')

    def manual_impl(self, content='good candidate\n'):
        def start_manual_impl():
            p = self.root / 'reports/role-approvals.json'
            data = json.loads(p.read_text())
            data['approvals']['E2']['runner'] = 'manual'
            p.write_text(json.dumps(data), encoding='utf-8')
            self.commit()
            self.base = git(self.root, 'rev-parse', 'HEAD')
            self.task.update(base=self.base, approval_ref=self.base + ':reports/role-approvals.json#E2')
            self.workspace = Path(self.tmp.name) / 'manual-impl-worker'
            git(self.root, 'clone', '--quiet', '--no-hardlinks', str(self.root), str(self.workspace))
            return self.manual_start()
        self.start = start_manual_impl
        return execution_cases.ExecutionCases.implementer_fixture(self, content)

    def test_21_old_worker_cannot_overwrite_new_role_guide(self):
        run = self.manual_ready()
        self.require_handover()
        current = (self.root / 'docs/HANDOFF.md').read_bytes()
        p = self.workspace / 'docs/HANDOFF.md'
        p.write_text(p.read_text(encoding='utf-8') + '\nworker edited old handoff\n', encoding='utf-8')
        self.rejected(lambda: self.manual_check(run))
        self.assertEqual((self.root / 'docs/HANDOFF.md').read_bytes(), current)


class TransitionCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="h63-state-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        fixture(self.root)
        self.ref = git(self.root, "rev-parse", "HEAD") + ":reports/role-approvals.json#A1"

    def roles(self, *args):
        return command(self.root, PY, "-B", "harness/roles.py", *args)

    def activate(self, preset="codex-lead", *extra):
        return self.roles("--preset", preset, "--activate", "--approval-ref", self.ref, *extra)

    def require_active(self):
        p = self.activate()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads((self.root / "config/role-state.json").read_text(encoding="utf-8"))

    def commit(self):
        git(self.root, "add", ".")
        git(self.root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture transition")

    def test_01_activation_control(self):
        before = (self.root / "config/assignments.toml").read_bytes()
        state = self.require_active()
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(state["preset"], "codex-lead")
        self.assertEqual(state["lead"], "codex")
        self.assertEqual(state["default_assignments"]["test_author"], "codex")
        self.assertTrue(state["config_version"])
        self.assertEqual((self.root / "config/assignments.toml").read_bytes(), before)
        self.assertEqual(self.roles("--check").returncode, 0)

    def test_05_two_way_switch_preserves_old_assignments(self):
        before = (self.root / "config/assignments.toml").read_bytes()
        first = self.require_active()
        self.commit()
        p = self.activate("claude-lead")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        state = json.loads((self.root / "config/role-state.json").read_text())
        self.assertEqual(state["lead"], "claude")
        self.assertGreater(state["generation"], first["generation"])
        self.assertEqual((self.root / "config/assignments.toml").read_bytes(), before)

    def test_06_missing_approval(self):
        before = snap(self.root)
        p = self.roles("--preset", "codex-lead", "--activate")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(snap(self.root), before)

    def test_07_uncommitted_approval_not_accepted(self):
        before = snap(self.root)
        p = self.roles("--preset", "codex-lead", "--activate", "--approval-ref", "reports/role-approvals.json#A1")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(snap(self.root), before)

    def test_11_generated_document_drift(self):
        self.require_active()
        p = self.root / "CLAUDE.md"
        p.write_bytes(p.read_bytes().replace(b"<!-- harness:roles:begin -->", b"<!-- harness:roles:begin -->\nInjected instruction"))
        self.assertNotEqual(self.roles("--check").returncode, 0)

    def test_21_policy_family_conflict_rejected_before_write(self):
        p = self.root / "templates/roles/codex-lead/preset.toml"
        # 막는 쌍 test_author(codex) ↔ mutation_auditor (WO-H212: implementer↔adversary 는 권장 쌍)
        p.write_text(p.read_text(encoding="utf-8").replace('mutation_auditor = "claude"', 'mutation_auditor = "codex"'), encoding="utf-8")
        from harness_fixture import block_family_pairs  # WO-H213: 기본값은 계열 쌍을 막지 않는다 — 막는 쌍을 켠 프로젝트
        block_family_pairs(self.root / "config", [("test_author", "mutation_auditor")])
        self.commit()
        before = snap(self.root)
        self.assertNotEqual(self.activate().returncode, 0)
        self.assertEqual(snap(self.root), before)

    def test_22_state_claim_does_not_override_preset(self):
        self.require_active()
        p = self.root / "config/role-state.json"
        state = json.loads(p.read_text())
        state["lead"] = "claude"
        state["default_assignments"]["test_author"] = "claude"
        p.write_text(json.dumps(state))
        self.assertNotEqual(self.roles("--check").returncode, 0)

    def test_15_legacy_bypass_is_blocked_with_state(self):
        self.require_active()
        before = snap(self.root)
        p = self.roles("--preset", "claude-lead")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(snap(self.root), before)

    def test_20_new_slice_uses_active_not_historical_author(self):
        self.require_active()
        p = command(self.root, PY, "-B", "harness/new_slice.py", "--slice", "WO-64", "--title", "Synthetic", "--files", "src/example.txt", "--tests", "tests/unit/test_x.py", "--risk", "low")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('test_author = "codex"', p.stdout)
        self.assertNotIn('test_author = "claude"', p.stdout)

    def interrupted_transition(self, failed=False, all_documents=False):
        self.require_active()
        self.commit()
        before = snap(self.root)
        # Use the real journal writer. Crash after pending + AGENTS, before
        # CLAUDE. Exception gives failed state; SystemExit simulates a crash.
        script = '''import os, pathlib, sys, json
sys.path.insert(0, "harness")
real = os.replace
fired = [False]
failed = sys.argv[2] == "failed"
all_documents = sys.argv[3] == "all"
def interrupt(src, dst):
    if all_documents:
        trigger = pathlib.Path(dst).name == "role-state.json" and json.loads(pathlib.Path(src).read_text(encoding="utf-8")).get("phase") == "ready"
    else:
        trigger = pathlib.Path(dst).name == "CLAUDE.md"
    if trigger and not fired[0]:
        fired[0] = True
        if failed:
            raise OSError("synthetic transition failure")
        raise SystemExit(77)
    return real(src, dst)
os.replace = interrupt
import roles
ref = sys.argv[1]
sys.argv = ["roles.py", "--preset", "claude-lead", "--activate", "--approval-ref", ref]
raise SystemExit(roles.main())
'''
        p = command(self.root, PY, "-B", "-c", script, self.ref, "failed" if failed else "pending", "all" if all_documents else "partial")
        self.assertNotEqual(p.returncode, 0)
        state = json.loads((self.root / "config/role-state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["phase"], "failed" if failed else "pending")
        self.assertNotEqual(self.roles("--check").returncode, 0)
        return before

    def test_24_owned_pending_recovery_control(self):
        before = self.interrupted_transition()
        p = self.activate("codex-lead", "--recover")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(snap(self.root), before)
        self.assertEqual(self.roles("--check").returncode, 0)

    def edited_state_recovery_rejected(self, failed=False):
        self.interrupted_transition(failed)
        p = self.root / "config/role-state.json"
        state = json.loads(p.read_text(encoding="utf-8"))
        state["user_concurrent_edit"] = "must preserve"
        p.write_text(json.dumps(state), encoding="utf-8")
        before = snap(self.root)
        result = self.activate("codex-lead", "--recover")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(snap(self.root), before)

    def test_25_edited_pending_recovery_preserves(self):
        self.edited_state_recovery_rejected()


BEGIN_GUIDE = b"<!-- harness:role-guide:begin -->"


def to_crlf(b: bytes) -> bytes:
    return b.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


class CrlfDriftCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="h83-crlf-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        fixture(self.root)
        self.ref = git(self.root, "rev-parse", "HEAD") + ":reports/role-approvals.json#A1"
        p = command(self.root, PY, "-B", "harness/roles.py", "--preset", "codex-lead",
                    "--activate", "--approval-ref", self.ref)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.check().returncode, 0, "precondition: clean check after activation")

    def check(self):
        return command(self.root, PY, "-B", "harness/roles.py", "--check")

    def rewrite(self, rel, fn):
        p = self.root / rel
        p.write_bytes(fn(p.read_bytes()))

    def assert_clean(self):
        before = snap(self.root)
        p = self.check()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(snap(self.root), before, "--check must not write")

    def assert_drift(self, expect=None):
        before = snap(self.root)
        p = self.check()
        out = p.stdout + p.stderr
        self.assertNotEqual(p.returncode, 0, out)
        self.assertEqual(snap(self.root), before, "--check must not write on rejection")
        if expect:
            self.assertIn(expect, out)
        return out

    def test_c04_all_managed_docs_crlf(self):
        for rel in ("docs/HANDOFF.md", "AGENTS.md", "CLAUDE.md"):
            self.rewrite(rel, to_crlf)
        self.assert_clean()

    def test_g01_crlf_plus_content_change_handoff(self):
        self.rewrite("docs/HANDOFF.md", lambda b: to_crlf(b.replace(BEGIN_GUIDE, BEGIN_GUIDE + b"\nInjected line")))
        self.assert_drift("HANDOFF")


if __name__ == "__main__":
    unittest.main(verbosity=2)
