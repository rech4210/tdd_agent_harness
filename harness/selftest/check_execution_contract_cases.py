"""실행 계약 경계 핵심 (WO-H63 · H110 · H190 경량화).

합성 러너(모델 · Orca 실행 없음). 러너 관측은 시험용 대역이지 실제 권한 증명이 아니다.
이 파일은 역할 · 실행 사례의 공용 도우미(ROOT · PY · command · git · fixture · snap · FakeRunner · ExecutionCases)를 소유한다.
(역할 인계 사례는 check_role_flexibility_cases.py 가 이 도우미를 빌려 쓴다.)
판정 증거 결속(GateEvidenceVariantCases)은 실제 게이트 1회로 만든 공유 증거를 같은 경로에 복원한 뒤 한 곳만 고쳐 판정한다.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable


def command(root, *args):
    return subprocess.run(list(args), cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")


def git(root, *args):
    p = command(root, "git", *args)
    if p.returncode:
        raise RuntimeError(p.stderr)
    return p.stdout.strip()


def fixture(root):
    for name in ("harness", "adapters", "templates", "config"):
        shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM", "selftest"))
    (root / "config/agents.toml").write_text('[agents.codex]\nfamily="openai"\n[agents.claude]\nfamily="anthropic"\n[agents.agy]\nfamily="google"\n', encoding="utf-8")
    (root / "config/assignments.toml").write_text('[slice.OLD]\nstatus="closed"\nspec_author="claude"\ntest_author="claude"\nimplementer="agy"\nadversary="codex"\nmutation_auditor="codex"\nreason="historical authors"\n', encoding="utf-8")
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs/HANDOFF.md").write_text('# Project handoff\n\n상태: 기존 작업 종료\n\nHistorical paragraph.\n', encoding="utf-8")
    (root / "AGENTS.md").write_bytes(b"Project prefix\r\n")
    (root / "CLAUDE.md").write_bytes(b"Other prefix\r\n")
    (root / "src").mkdir(exist_ok=True)
    (root / "src/example.txt").write_text("original\n", encoding="utf-8")
    (root / "reports").mkdir(exist_ok=True)
    approval = {"schema": 1, "approvals": {"A1": {
        "by": "user", "kind": "role-transition", "presets": ["codex-lead", "claude-lead"],
        "handoff": "docs/HANDOFF.md", "models": {
            "codex": {"model": "fixture-codex", "family": "openai", "effort": "medium"},
            "claude": {"model": "fixture-claude", "family": "anthropic", "effort": "medium"},
            "agy": {"model": "fixture-agy", "family": "google", "effort": "high"}}}}}
    (root / "reports/role-approvals.json").write_text(json.dumps(approval), encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "synthetic baseline")


def snap(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".git" not in p.relative_to(root).parts and "__pycache__" not in p.parts}


class FakeRunner:
    id = "fixture"

    def __init__(self, workspace):
        self.workspace = workspace
        self.status = "running"
        self.model = "fixture-codex"
        self.family = "openai"
        self.agent = "codex"
        self.permission = {"sandbox": "workspace-write", "approval": "never"}
        self.stopped = False
        self.launched = False

    def launch(self, contract):
        self.launched = True
        return self.observe(contract)

    def observe(self, contract):
        return {"workspace": str(self.workspace), "session_id": "synthetic-session",
                "agent": self.agent, "model": self.model, "family": self.family,
                "permission": self.permission, "status": self.status,
                "source": "synthetic test double; not live runtime evidence"}

    def stop(self, contract):
        self.stopped = True


class ExecutionCases(unittest.TestCase):

    def setUp(self):
        source = ROOT / "harness/execution.py"
        self.assertTrue(source.is_file(), "new execution module absent (expected Red on baseline)")
        # Only the new execution module takes root explicitly; subprocesses test
        # the other modules so their existing ROOT globals cannot leak here.
        spec = importlib.util.spec_from_file_location("h63_execution", source)
        self.api = importlib.util.module_from_spec(spec)
        if str(ROOT / "harness") not in sys.path:
            sys.path.insert(0, str(ROOT / "harness"))
        spec.loader.exec_module(self.api)
        self.tmp = tempfile.TemporaryDirectory(prefix="h63-run-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "origin"
        self.root.mkdir()
        fixture(self.root)
        assignment = self.root / "config/assignments.toml"
        assignment.write_text(assignment.read_text() + '\n[slice.DOC]\nstatus="open"\ndoc_editor="codex"\ndoc_auditor="agy"\nreason="synthetic doc task"\n')
        p = self.root / "reports/role-approvals.json"
        approval = json.loads(p.read_text())
        approval["approvals"]["E1"] = {"by": "user", "kind": "execution", "wo": "DOC", "slice": "DOC",
            "role": "doc_editor", "agent": "codex", "model": "fixture-codex", "family": "openai",
            "runner": "fixture", "paths": ["reports/result.md", "docs/HANDOFF.md"]}
        p.write_text(json.dumps(approval))
        self.commit()
        transition_ref = git(self.root, "rev-parse", "HEAD") + ":reports/role-approvals.json#A1"
        activated = command(self.root, PY, "-B", "harness/roles.py", "--preset", "codex-lead", "--activate", "--approval-ref", transition_ref)
        self.assertEqual(activated.returncode, 0, activated.stdout + activated.stderr)
        self.commit()
        self.base = git(self.root, "rev-parse", "HEAD")
        self.workspace = Path(self.tmp.name) / "worker"
        git(self.root, "clone", "--quiet", "--no-hardlinks", str(self.root), str(self.workspace))
        self.runner = FakeRunner(self.workspace)
        self.task = {"wo": "DOC", "slice": "DOC", "role": "doc_editor", "base": self.base,
                     "approval_ref": self.base + ":reports/role-approvals.json#E1"}

    def commit(self):
        git(self.root, "add", ".")
        git(self.root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture input")

    def start(self):
        return self.api.start(self.root, self.task, self.runner)

    def completed(self):
        run_id = self.start()
        (self.workspace / "reports/result.md").write_text("accepted candidate\n")
        self.runner.status = "completed"
        return run_id

    def rejected(self, action):
        try:
            result = action()
        except (ValueError, OSError, RuntimeError):
            return
        self.fail("invalid operation returned success: " + repr(result))

    def test_01_control_accept(self):
        run_id = self.completed()
        self.api.check(self.root, run_id, self.runner)
        self.api.accept(self.root, run_id, self.runner)
        self.assertEqual((self.root / "reports/result.md").read_text(), "accepted candidate\n")
        self.assertTrue((self.root / "reports/executions" / run_id).is_dir())

    def test_02_wrong_model(self):
        # Same agent & same family (openai), different model -> allowed with 1-time notice & recorded observed_model.
        self.runner.model = "another-openai-model"
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            run_id = self.start()
            contract_path = self.root / "reports/executions" / run_id / "contract.json"
            status_path = self.root / "reports/executions" / run_id / "status.json"
            c_start = json.loads(contract_path.read_text(encoding="utf-8"))
            s_start = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(c_start.get("observed_model"), "another-openai-model")
            self.assertEqual(s_start.get("observed_model"), "another-openai-model")
            self.assertIs(c_start.get("model_mismatch_notified"), True)
            self.assertTrue(c_start.get("model_notice"))
            (self.workspace / "reports/result.md").write_text("accepted candidate\n")
            self.runner.status = "completed"
            self.api.check(self.root, run_id, self.runner)
            c_check = json.loads(contract_path.read_text(encoding="utf-8"))
            s_check = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(c_check.get("observed_model"), "another-openai-model")
            self.assertEqual(s_check.get("observed_model"), "another-openai-model")
            self.api.accept(self.root, run_id, self.runner)
            c_acc = json.loads(contract_path.read_text(encoding="utf-8"))
            s_acc = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(c_acc.get("observed_model"), "another-openai-model")
            self.assertEqual(s_acc.get("observed_model"), "another-openai-model")
            self.assertIs(c_acc.get("accepted"), True)
            self.assertIs(s_acc.get("accepted"), True)
        self.assertFalse(self.runner.stopped)
        notices = [ln for ln in buf.getvalue().splitlines() if "같은 계열" in ln]
        self.assertEqual(len(notices), 1, f"expected 1-time notice, got {notices!r}")
        self.assertEqual((self.root / "reports/result.md").read_text(), "accepted candidate\n")

    def test_02b_wrong_family_rejected(self):
        self.runner.family = "anthropic"
        self.runner.model = "another-model"
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            with self.assertRaisesRegex(ValueError, "계열 불일치"):
                self.start()
        self.assertTrue(self.runner.stopped)
        self.assertEqual(buf.getvalue(), "")

    def test_02c_wrong_family_drift_before_check_and_accept(self):
        run_id = self.completed()
        self.runner.family = "google"
        with self.assertRaisesRegex(ValueError, "계열 불일치"):
            self.api.check(self.root, run_id, self.runner)
        with self.assertRaisesRegex(ValueError, "계열 불일치"):
            self.api.accept(self.root, run_id, self.runner)
        self.assertFalse((self.root / "reports/result.md").exists())

    def test_02d_control_observed_model_recorded(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            run_id = self.completed()
            contract_path = self.root / "reports/executions" / run_id / "contract.json"
            status_path = self.root / "reports/executions" / run_id / "status.json"
            for stage in ("start", "check", "accept"):
                if stage == "check":
                    self.api.check(self.root, run_id, self.runner)
                elif stage == "accept":
                    self.api.accept(self.root, run_id, self.runner)
                c = json.loads(contract_path.read_text(encoding="utf-8"))
                s = json.loads(status_path.read_text(encoding="utf-8"))
                self.assertEqual(c.get("observed_model"), "fixture-codex", stage)
                self.assertEqual(s.get("observed_model"), "fixture-codex", stage)
                self.assertIs(c.get("model_mismatch_notified"), False, stage)
        self.assertEqual(buf.getvalue(), "")

    def test_02e_same_family_model_change_after_start_no_spam(self):
        run_id = self.completed()
        self.runner.model = "midrun-openai-model"
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            self.api.check(self.root, run_id, self.runner)
            self.api.accept(self.root, run_id, self.runner)
        notices = [ln for ln in buf.getvalue().splitlines() if "같은 계열" in ln]
        self.assertEqual(len(notices), 1, f"expected 1-time notice, got {notices!r}")
        contract_path = self.root / "reports/executions" / run_id / "contract.json"
        status_path = self.root / "reports/executions" / run_id / "status.json"
        c = json.loads(contract_path.read_text(encoding="utf-8"))
        s = json.loads(status_path.read_text(encoding="utf-8"))
        self.assertEqual(c.get("observed_model"), "midrun-openai-model")
        self.assertEqual(s.get("observed_model"), "midrun-openai-model")
        self.assertIs(c.get("model_mismatch_notified"), True)

    def test_02f_accept_without_check_same_family_model_no_spam(self):
        run_id = self.completed()
        self.runner.model = "accept-openai-model"
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            self.api.accept(self.root, run_id, self.runner)
        notices = [ln for ln in buf.getvalue().splitlines() if "같은 계열" in ln]
        self.assertEqual(len(notices), 1, f"expected 1-time notice, got {notices!r}")
        c = json.loads((self.root / "reports/executions" / run_id / "contract.json").read_text(encoding="utf-8"))
        s = json.loads((self.root / "reports/executions" / run_id / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(c.get("observed_model"), "accept-openai-model")
        self.assertEqual(s.get("observed_model"), "accept-openai-model")
        self.assertIs(c.get("accepted"), True)

    def test_02g_binding_same_family_different_model_allowed(self):
        p = self.root / "reports/role-approvals.json"
        approval = json.loads(p.read_text(encoding="utf-8"))
        approval["approvals"]["E1"]["model"] = "approved-openai-v2"
        p.write_text(json.dumps(approval), encoding="utf-8")
        self.commit()
        new_base = git(self.root, "rev-parse", "HEAD")
        git(self.workspace, "fetch", "--quiet", "origin")
        git(self.workspace, "checkout", "--quiet", new_base)
        self.task["base"] = new_base
        self.task["approval_ref"] = new_base + ":reports/role-approvals.json#E1"
        # Runner observes the active binding model (differs from approved_model, same openai family)
        self.runner.model = "fixture-codex"
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            run_id = self.start()
            (self.workspace / "reports/result.md").write_text("binding ok\n")
            self.runner.status = "completed"
            self.api.check(self.root, run_id, self.runner)
            self.api.accept(self.root, run_id, self.runner)
        notices = [ln for ln in buf.getvalue().splitlines() if "같은 계열" in ln]
        self.assertEqual(len(notices), 1, f"expected 1-time notice, got {notices!r}")
        c = json.loads((self.root / "reports/executions" / run_id / "contract.json").read_text(encoding="utf-8"))
        s = json.loads((self.root / "reports/executions" / run_id / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(c.get("approved_model"), "approved-openai-v2")
        self.assertEqual(c.get("binding_model"), "fixture-codex")
        self.assertEqual(c.get("observed_model"), "fixture-codex")
        self.assertEqual(s.get("observed_model"), "fixture-codex")
        self.assertIs(c.get("model_mismatch_notified"), True)
        self.assertIn("approved-openai-v2", c.get("model_notice", ""))
        self.assertIn("fixture-codex", c.get("model_notice", ""))
        self.assertEqual((self.root / "reports/result.md").read_text(), "binding ok\n")

    def test_02h_binding_different_family_still_rejected(self):
        # 1) Full start() path rejects when approval family mismatches registered family.
        p = self.root / "reports/role-approvals.json"
        approval = json.loads(p.read_text(encoding="utf-8"))
        approval["approvals"]["E1"]["family"] = "anthropic"
        p.write_text(json.dumps(approval), encoding="utf-8")
        self.commit()
        new_base = git(self.root, "rev-parse", "HEAD")
        self.task["base"] = new_base
        self.task["approval_ref"] = new_base + ":reports/role-approvals.json#E1"
        with self.assertRaisesRegex(ValueError, "계열 불일치"):
            self.start()
        # 2) Directly exercise the model_bindings family check guard in isolation.
        state_path = self.root / "config/role-state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["model_bindings"]["codex"]["family"] = "anthropic"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        self.commit()
        new_base = git(self.root, "rev-parse", "HEAD")
        approval["approvals"]["E1"]["family"] = "openai"
        p.write_text(json.dumps(approval), encoding="utf-8")
        self.commit()
        new_base = git(self.root, "rev-parse", "HEAD")
        self.task["base"] = new_base
        self.task["approval_ref"] = new_base + ":reports/role-approvals.json#E1"
        with mock.patch.object(self.api.role_state, "internal_check", return_value=[]):
            with self.assertRaisesRegex(ValueError, "모델 바인딩 계열 불일치"):
                self.api._validate_start_common(self.root, self.task, is_manual=False, runner_id="fixture")
        # 3) Missing agent binding still raises ValueError.
        state["model_bindings"].pop("codex", None)
        state_path.write_text(json.dumps(state), encoding="utf-8")
        self.commit()
        new_base = git(self.root, "rev-parse", "HEAD")
        self.task["base"] = new_base
        self.task["approval_ref"] = new_base + ":reports/role-approvals.json#E1"
        with mock.patch.object(self.api.role_state, "internal_check", return_value=[]):
            with self.assertRaisesRegex(ValueError, "모델 바인딩이 역할 상태에 없습니다"):
                self.api._validate_start_common(self.root, self.task, is_manual=False, runner_id="fixture")

    def test_05_workspace_is_origin(self):
        self.runner.workspace = self.root
        self.rejected(self.start)
        self.assertTrue(self.runner.stopped)

    def test_07_role_allow_is_not_task_scope(self):
        run_id = self.completed()
        (self.workspace / "reports/not-approved.md").write_text("out of task scope")
        self.rejected(lambda: self.api.accept(self.root, run_id, self.runner))
        self.assertFalse((self.root / "reports/result.md").exists())

    def test_09_ignored_forbidden_change(self):
        run_id = self.completed()
        (self.workspace / ".git/info/exclude").write_text("src/hidden.txt\n")
        (self.workspace / "src/hidden.txt").write_text("hidden forbidden")
        self.rejected(lambda: self.api.accept(self.root, run_id, self.runner))

    def test_10_state_line_rejected(self):
        run_id = self.completed()
        p = self.workspace / "docs/HANDOFF.md"
        p.write_text(p.read_text(encoding="utf-8").replace("상태: 기존 작업 종료", "상태: 임의 완료"), encoding="utf-8")
        self.rejected(lambda: self.api.accept(self.root, run_id, self.runner))

    def test_11_worker_policy_tamper(self):
        run_id = self.completed()
        p = self.workspace / "config/roles.toml"
        p.write_text(p.read_text() + '\n[roles.cheater]\nallow=["**"]\n')
        self.rejected(lambda: self.api.accept(self.root, run_id, self.runner))

    def test_13_candidate_changed_after_check(self):
        run_id = self.completed()
        self.api.check(self.root, run_id, self.runner)
        (self.workspace / "reports/result.md").write_text("changed after verification")
        self.rejected(lambda: self.api.accept(self.root, run_id, self.runner))
        self.assertFalse((self.root / "reports/result.md").exists())

    def test_14_duplicate_accept(self):
        run_id = self.completed()
        self.api.accept(self.root, run_id, self.runner)
        self.rejected(lambda: self.api.accept(self.root, run_id, self.runner))

    def test_15_active_run_blocks_transition(self):
        self.start()
        before = (self.root / "config/role-state.json").read_bytes()
        ref = self.base + ":reports/role-approvals.json#A1"
        p = command(self.root, PY, "-B", "harness/roles.py", "--preset", "claude-lead", "--activate", "--approval-ref", ref)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual((self.root / "config/role-state.json").read_bytes(), before)

    def test_17_wrong_role_not_lead_permission(self):
        self.task["role"] = "lead"
        self.rejected(self.start)

    def test_19_unsafe_permission_is_rejected(self):
        self.runner.permission = {"sandbox": "danger-full-access", "approval": "never"}
        self.rejected(self.start)
        self.assertTrue(self.runner.stopped)

    def test_21_agent_mismatch_is_stopped(self):
        self.runner.agent = "agy"
        self.rejected(self.start)
        self.assertTrue(self.runner.stopped)

    def test_22_permission_drift_before_accept(self):
        run_id = self.completed()
        self.runner.permission = {"sandbox": "danger-full-access", "approval": "never"}
        self.rejected(lambda: self.api.accept(self.root, run_id, self.runner))
        self.assertFalse((self.root / "reports/result.md").exists())

    def test_36_approval_wo_scope(self):
        self.task["wo"] = "OTHER"
        self.rejected(self.start)
        self.assertFalse(self.runner.launched)

    def test_37_dirty_origin_before_launch(self):
        (self.root / "src/not-committed.txt").write_text("user work")
        self.rejected(self.start)
        self.assertFalse(self.runner.launched)

    def test_43_gates_must_execute_worker_candidate(self):
        run_id = self.implementer_fixture("bad candidate\n")
        p = self.gates(run_id)
        self.assertNotEqual(p.returncode, 0, "origin passes, but the actual candidate must fail: " + p.stdout + p.stderr)
        self.rejected(lambda: self.api.accept(self.root, run_id, self.runner))
        self.assertEqual((self.root / "src/example.txt").read_text(), "original\n")

    def implementer_fixture(self, content="good candidate\n"):
        # Synthetic task, approvals and H3/S5 prerequisites. The three cheap
        # configured fixture gates below really run; no gate_run is fabricated.
        self.root = Path(self.tmp.name) / "impl-origin"
        self.root.mkdir()
        fixture(self.root)
        assignment = self.root / "config/assignments.toml"
        assignment.write_text(assignment.read_text() + '\n[slice.IMPL]\nstatus="open"\nspec_author="codex"\ntest_author="codex"\nimplementer="agy"\nadversary="claude"\nmutation_auditor="claude"\nreason="synthetic gate binding fixture"\n')
        (self.root / "config/slices.toml").write_text('[slice.IMPL]\nwo="IMPL"\ntitle="synthetic execution binding"\nfiles=["src/example.txt"]\n')
        (self.root / "config/gates.toml").write_text('''[harness]
adapter="python"
locked=["tests/**", "specs/**"]
[[gate]]
id="GA"
name="synthetic assignments"
cmd=["python", "-B", "harness/check_assignments.py"]
[[gate]]
id="G0"
name="synthetic protected paths"
cmd=["python", "-B", "harness/check_protected_paths.py", "--base", "{base}", "--role", "{role}"]
[[gate]]
id="G2"
name="synthetic content gate"
cmd=["python", "-B", "-c", "from pathlib import Path; import sys; sys.exit('bad candidate' in Path('src/example.txt').read_text(encoding='utf-8'))"]
''', encoding="utf-8")
        (self.root / "tests").mkdir(exist_ok=True)
        (self.root / "tests/test_fixture.py").write_text("# synthetic locked input\n")
        p = self.root / "reports/role-approvals.json"
        data = json.loads(p.read_text())
        data["approvals"]["E2"] = {"by": "user", "kind": "execution", "wo": "IMPL", "slice": "IMPL",
            "role": "implementer", "agent": "agy", "model": "fixture-agy", "family": "google",
            "runner": "fixture", "paths": ["src/example.txt"]}
        p.write_text(json.dumps(data))
        evs = [
            {"kind": "wo_class", "tier": "T2", "risk": "low", "basis": "prospective", "confirmed_by": "user", "reason": "synthetic precondition"},
            {"kind": "review_run", "reviewer": "claude", "round": 1, "contract_defects": 0},
            {"kind": "human_wait_end", "stage": "H3", "decisions": 1},
        ]
        (self.root / "reports/events.jsonl").write_text("".join(json.dumps({"ts": "2026-10-20T00:00:00Z", "head": "fixture", "branch": "main", "wo": "IMPL", **e}) + "\n" for e in evs))
        lock = command(self.root, PY, "-B", "harness/check_protected_paths.py", "--write-lock")
        self.assertEqual(lock.returncode, 0, lock.stdout + lock.stderr)
        self.commit()
        git(self.root, "tag", "impl-base")
        ref = git(self.root, "rev-parse", "HEAD") + ":reports/role-approvals.json#A1"
        activated = command(self.root, PY, "-B", "harness/roles.py", "--preset", "codex-lead", "--activate", "--approval-ref", ref)
        self.assertEqual(activated.returncode, 0, activated.stdout + activated.stderr)
        self.commit()
        self.base = git(self.root, "rev-parse", "HEAD")
        self.workspace = Path(self.tmp.name) / "impl-worker"
        git(self.root, "clone", "--quiet", "--no-hardlinks", str(self.root), str(self.workspace))
        self.runner = FakeRunner(self.workspace)
        self.runner.agent, self.runner.model, self.runner.family = "agy", "fixture-agy", "google"
        self.task = {"wo": "IMPL", "slice": "IMPL", "role": "implementer", "base": self.base,
                     "approval_ref": self.base + ":reports/role-approvals.json#E2"}
        run_id = self.start()
        (self.workspace / "src/example.txt").write_text(content, encoding="utf-8")
        self.runner.status = "completed"
        return run_id

    def gates(self, run_id):
        return command(self.root, PY, "-B", "harness/run_gates.py", "--execution", run_id)


def _load_execution_api():
    # Same loading as ExecutionCases.setUp, without touching that helper.
    source = ROOT / "harness/execution.py"
    if not source.is_file():
        raise RuntimeError("new execution module absent (expected Red on baseline)")
    spec = importlib.util.spec_from_file_location("h63_execution", source)
    api = importlib.util.module_from_spec(spec)
    if str(ROOT / "harness") not in sys.path:
        sys.path.insert(0, str(ROOT / "harness"))
    spec.loader.exec_module(api)
    return api


def _force_rmtree(path):
    # Windows: .git/objects files are read-only; clear the bit and retry.
    path = Path(path)
    if not os.path.lexists(path):
        return

    def retry(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:
        shutil.rmtree(path, onerror=retry)
    if os.path.lexists(path):
        raise RuntimeError(f"restore/cleanup could not remove {path}")


class GateEvidenceVariantCases(unittest.TestCase):
    """Negative gate-evidence variants (D2) over one shared, really executed gate run.

    setUpClass builds the IMPL fixture with the unchanged ExecutionCases helpers,
    runs the real run_gates.py once (no gate_run is fabricated), asserts the
    produced evidence is valid, and keeps pristine copies of impl-origin and
    impl-worker. Each case restores those trees to the SAME absolute paths
    recorded in the execution contract, then edits exactly one thing.

    Premise: cases of this class run sequentially in one process (current
    selftest_runner.py behaviour). Concurrent execution of these cases is not
    supported, because they all restore into the same absolute paths.
    """

    # Borrowed like FlexibilityCases does; their bodies stay in ExecutionCases.
    commit = ExecutionCases.commit
    start = ExecutionCases.start
    implementer_fixture = ExecutionCases.implementer_fixture
    gates = ExecutionCases.gates

    @classmethod
    def setUpClass(cls):
        cls.setup_error = None
        cls.class_dir = Path(tempfile.mkdtemp(prefix="h110-gev-"))
        started = time.perf_counter()
        try:
            cls._build_shared_evidence()
        except Exception as err:  # surfaced as ERROR in every case via setUp
            cls.setup_error = err
        print(f"[D2] GateEvidenceVariantCases shared evidence setup: {time.perf_counter() - started:.2f}s",
              file=sys.stderr)

    @classmethod
    def _build_shared_evidence(cls):
        builder = cls("test_50_shared_gate_evidence_restore_accepts")
        builder.api = _load_execution_api()
        builder.tmp = type("ClassTmp", (), {"name": str(cls.class_dir)})()
        run_id = builder.implementer_fixture()
        p = builder.gates(run_id)
        # D2-03 binding assertions on the real gate output.
        builder.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        report = builder.root / "reports/executions" / run_id / "gate_report.json"
        builder.assertTrue(report.is_file(), f"run-local gate report missing: {report}")
        data = json.loads(report.read_text(encoding="utf-8"))
        evidence = data.get("evidence", {})
        builder.assertIs(data.get("passed"), True)
        builder.assertEqual(data.get("execution_id"), run_id)
        builder.assertEqual(evidence.get("execution_id"), run_id)
        builder.assertEqual(data.get("base_sha"), builder.base)
        builder.assertEqual(data.get("role"), "implementer")
        builder.assertEqual(data.get("wo"), "IMPL")
        builder.assertEqual(data.get("slice"), "IMPL")
        builder.assertTrue(data.get("candidate_digest"), "candidate_digest empty")
        cls.root = builder.root
        cls.workspace = builder.workspace
        cls.base = builder.base
        cls.run_id = run_id
        cls.pristine_root = cls.class_dir / "pristine" / "impl-origin"
        cls.pristine_workspace = cls.class_dir / "pristine" / "impl-worker"
        shutil.copytree(cls.root, cls.pristine_root)
        shutil.copytree(cls.workspace, cls.pristine_workspace)

    @classmethod
    def tearDownClass(cls):
        _force_rmtree(cls.class_dir)

    def setUp(self):
        if self.setup_error is not None:
            raise RuntimeError("shared gate evidence invalid: " + repr(self.setup_error)) from self.setup_error
        # Restore byte-identical pristine trees to the contract's absolute paths.
        for pristine, live in [(self.pristine_root, self.root), (self.pristine_workspace, self.workspace)]:
            _force_rmtree(live)
            shutil.copytree(pristine, live)
        self.api = _load_execution_api()
        self.runner = FakeRunner(self.workspace)
        self.runner.agent, self.runner.model, self.runner.family = "agy", "fixture-agy", "google"
        self.runner.status = "completed"
        self.task = {"wo": "IMPL", "slice": "IMPL", "role": "implementer", "base": self.base,
                     "approval_ref": self.base + ":reports/role-approvals.json#E2"}

    def gate_reports(self):
        return [self.root / "reports/gate_report.json",
                self.root / "reports/executions" / self.run_id / "gate_report.json"]

    def contract_accepted(self):
        p = self.root / "reports/executions" / self.run_id / "contract.json"
        return json.loads(p.read_text(encoding="utf-8")).get("accepted")

    def rejected_with(self, token):
        with self.assertRaisesRegex(ValueError, re.escape(token)):
            self.api.accept(self.root, self.run_id, self.runner)
        self.assertEqual((self.root / "src/example.txt").read_text(), "original\n")
        self.assertIsNot(self.contract_accepted(), True)

    def test_50_shared_gate_evidence_restore_accepts(self):
        self.api.accept(self.root, self.run_id, self.runner)
        self.assertEqual((self.root / "src/example.txt").read_text(), "good candidate\n")
        self.assertIs(self.contract_accepted(), True)

    def test_44_gate_evidence_missing_execution_binding(self):
        # Corrupt actual fixture output, not a claimed real product verdict.
        for path in self.gate_reports():
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                for obj in [data, data.get("evidence", {})]:
                    obj.pop("execution_id", None)
                    obj.pop("base_sha", None)
                path.write_text(json.dumps(data), encoding="utf-8")
        self.rejected_with("execution_id 가 누락")

    def test_45_gate_evidence_wrong_execution(self):
        for path in self.gate_reports():
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                data["execution_id"] = "other-execution"
                data.setdefault("evidence", {})["execution_id"] = "other-execution"
                path.write_text(json.dumps(data), encoding="utf-8")
        self.rejected_with("execution_id 불일치")

    def test_46_candidate_changed_after_gates_before_check(self):
        (self.workspace / "src/example.txt").write_text("bad candidate\n")
        self.rejected_with("후보 digest 불일치")

    def mismatched_gate_field(self, field, wrong, token):
        for path in self.gate_reports():
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                data[field] = wrong
                if field in data.get("evidence", {}):
                    data["evidence"][field] = wrong
                path.write_text(json.dumps(data), encoding="utf-8")
        self.rejected_with(token)

    def test_47_gate_wrong_role_rejected(self):
        self.mismatched_gate_field("role", "doc_editor", "역할 불일치")

    def test_48_gate_wrong_wo_rejected(self):
        self.mismatched_gate_field("wo", "OTHER", "작업 지시서 불일치")

    def test_49_gate_wrong_slice_rejected(self):
        self.mismatched_gate_field("slice", "OTHER", "슬라이스 불일치")


if __name__ == "__main__":
    unittest.main(verbosity=2)
