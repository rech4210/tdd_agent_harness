"""역할 문서 템플릿만 바뀐 경우의 승인 없는 갱신 (HD-124).

- 템플릿(templates/roles/<프리셋>/*.md)만 바뀜 → 관리 구간만 다시 쓰고 대응표 · 바뀐 줄을 출력 · 기록.
- roles · agents · preset.toml 이 바뀜 → 갱신 거부, 무엇이 바뀌었는지 밝히고 승인 절차 안내.
- 관리 구간 밖 내용은 바뀌지 않음. 진행 중 실행이 있거나 관리 마커가 없으면 거부.
합성 Git 복제본에서만 돈다. 승인 fixture 는 합성 증거이며 실제 사용자 승인이 아니다.
사용: python harness/selftest/check_role_refresh_cases.py
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from check_execution_contract_cases import PY, command, fixture, git, snap

TEMPLATE = "templates/roles/codex-lead/AGENTS.md"


class RoleRefreshCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hd124-refresh-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "origin"
        self.root.mkdir()
        fixture(self.root)
        ref = git(self.root, "rev-parse", "HEAD") + ":reports/role-approvals.json#A1"
        p = command(self.root, PY, "-B", "harness/roles.py", "--preset", "codex-lead", "--activate", "--approval-ref", ref)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        # 관리 구간 밖에 사용자 내용을 덧붙여 둔다 (갱신 뒤에도 그대로여야 함)
        agents = self.root / "AGENTS.md"
        agents.write_bytes(agents.read_bytes() + b"\nUser tail after section\n")
        self.commit()

    def commit(self):
        git(self.root, "add", ".")
        git(self.root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")

    def refresh(self, *extra):
        return command(self.root, PY, "-B", "harness/roles.py", "--refresh-docs", *extra)

    def check(self):
        return command(self.root, PY, "-B", "harness/roles.py", "--check")

    def edit_template(self):
        t = self.root / TEMPLATE
        t.write_bytes(t.read_bytes().rstrip() + b"\n- refreshed guidance line\n")

    def test_r01_template_only_refreshes_managed_section(self):
        self.edit_template()
        self.assertNotEqual(self.check().returncode, 0, "template change must be detected before refresh")
        before = (self.root / "AGENTS.md").read_bytes()
        claude_before = (self.root / "CLAUDE.md").read_bytes()
        p = self.refresh()
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, 0, out)
        self.assertIn(f"{TEMPLATE} -> AGENTS.md", out)
        self.assertIn("+- refreshed guidance line", out)
        after = (self.root / "AGENTS.md").read_bytes()
        self.assertIn(b"- refreshed guidance line", after)
        # 관리 구간 앞 · 뒤 전체 바이트는 그대로, 템플릿이 안 바뀐 CLAUDE.md 는 전혀 안 바뀜
        b_i, a_i = before.index(b"<!-- harness:roles:begin -->"), after.index(b"<!-- harness:roles:begin -->")
        self.assertEqual(after[:a_i], before[:b_i])
        end = b"<!-- harness:roles:end -->"
        self.assertEqual(after[after.index(end):], before[before.index(end):])
        self.assertEqual((self.root / "CLAUDE.md").read_bytes(), claude_before)
        c = self.check()
        self.assertEqual(c.returncode, 0, c.stdout + c.stderr)
        rec = (self.root / "reports/role-refresh.jsonl").read_text(encoding="utf-8").strip().splitlines()
        entry = json.loads(rec[-1])
        self.assertEqual(entry["preset"], "codex-lead")
        self.assertEqual(sorted(entry["files"]), ["AGENTS.md"])
        self.assertEqual(entry["files"]["AGENTS.md"]["before"], hashlib.sha256(before).hexdigest())
        self.assertEqual(entry["files"]["AGENTS.md"]["after"], hashlib.sha256(after).hexdigest())

    def test_r18_hash_only_change_prints_no_byte_change_line(self):
        # 템플릿 바깥 공백만 바뀌어 관리 구간 바이트는 같고 템플릿 해시만 다르다 (WO-H193)
        t = self.root / TEMPLATE
        t.write_bytes(t.read_bytes().rstrip() + b"\n\n\n")
        before = (self.root / "AGENTS.md").read_bytes()
        p = self.refresh()
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("문서 바이트 변화 없음 (템플릿 해시만 갱신)", out)
        self.assertNotIn("템플릿 -> 파일 · 구간 대응", out)
        self.assertNotIn("역할 문서 갱신 완료", out)
        self.assertEqual(len([ln for ln in out.splitlines() if ln.strip()]), 1, out)
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), before)
        c = self.check()
        self.assertEqual(c.returncode, 0, c.stdout + c.stderr)

    def test_r10_template_set_change_refused(self):
        (self.root / "templates/roles/codex-lead/EXTRA.md").write_text("new doc\n", encoding="utf-8")
        before = snap(self.root)
        p = self.refresh()
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(snap(self.root), before)

    def test_r11_leftover_journal_refused(self):
        self.edit_template()
        lock_dir = Path(git(self.root, "rev-parse", "--absolute-git-dir"))
        journals = list(lock_dir.rglob("role-state.lock"))
        self.assertTrue(journals, "lock dir not found")
        journal = journals[0].parent / "role-transition-journal.json"
        journal.write_text("{}", encoding="utf-8")
        before = snap(self.root)
        p = self.refresh()
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("journal", p.stderr)
        self.assertEqual(snap(self.root), before)

    def test_r12_diff_keeps_dash_lines(self):
        t = self.root / TEMPLATE
        t.write_bytes(t.read_bytes().rstrip() + b"\n-- double dash line\n")
        p = self.refresh()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("+-- double dash line", p.stdout)

    def test_r13_project_edited_section_is_preserved(self):
        self.edit_template()
        claude = self.root / "CLAUDE.md"
        cb = claude.read_bytes()
        claude.write_bytes(cb.replace(b"<!-- harness:roles:end -->", b"local project rule\n<!-- harness:roles:end -->"))
        before = snap(self.root)
        p = self.refresh()
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("CLAUDE.md", p.stderr)
        self.assertEqual(snap(self.root), before)

    def test_r15_upgrade_legacy_path_leaves_role_docs_to_refresh(self):
        # 역할 상태가 있으면 upgrade 레거시 구간 갱신은 루트 문서를 건드리지 않는다 (승인 검사 전 쓰기 방지, WO-H191)
        self.edit_template()
        self.commit()
        target = git(self.root, "rev-parse", "HEAD")
        code = ("import sys; sys.path.insert(0, 'harness'); import upgrade; "
                f"r = upgrade.check_docs_and_roles('{target}'); "
                "print('UPDATE', r[3] + r[4]); print('SKIP', r[5])")
        p = command(self.root, PY, "-B", "-c", code)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("UPDATE []", p.stdout)
        self.assertIn("역할 상태", p.stdout)

    def test_r16_documents_hash_is_line_ending_normalized(self):
        t = self.root / TEMPLATE
        t.write_bytes(t.read_bytes().replace(b"\r\n", b"\n").rstrip().replace(b"\n", b"\r\n") + b"\r\n- crlf line\r\n")
        p = self.refresh()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        state = json.loads((self.root / "config/role-state.json").read_text(encoding="utf-8"))
        lf = t.read_bytes().replace(b"\r\n", b"\n").strip()
        self.assertEqual(state["documents"]["AGENTS.md"], hashlib.sha256(lf).hexdigest())
        # 다음 갱신(LF 본문 변경)도 프로젝트 수정으로 오판하지 않는다
        t.write_bytes(lf + b"\n- next lf line\n")
        p2 = self.refresh()
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)

    def test_r17_harness_records_are_lf(self):
        self.edit_template()
        p = self.refresh()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for rel in ("config/role-state.json", "reports/role-refresh.jsonl"):
            self.assertNotIn(b"\r", (self.root / rel).read_bytes(), rel)

    def test_r14_dry_run_reports_refusal(self):
        self.edit_template()
        run = self.root / "reports/executions/RUN1"
        run.mkdir(parents=True)
        (run / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
        p = self.refresh("--dry-run")
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("진행 중", p.stderr)

    def test_r02_preset_change_requires_approval_and_names_it(self):
        self.edit_template()
        preset = self.root / "templates/roles/codex-lead/preset.toml"
        preset.write_bytes(preset.read_bytes() + b"\n# changed\n")
        before = snap(self.root)
        p = self.refresh()
        out = p.stdout + p.stderr
        self.assertNotEqual(p.returncode, 0, out)
        self.assertIn("승인 필요한 변경: preset", out)
        self.assertIn("--approval-ref", out)
        self.assertEqual(snap(self.root), before)

    def test_r03_roles_change_requires_approval_and_names_it(self):
        roles = self.root / "config/roles.toml"
        roles.write_bytes(roles.read_bytes() + b"\n# changed\n")
        before = snap(self.root)
        p = self.refresh()
        out = p.stdout + p.stderr
        self.assertNotEqual(p.returncode, 0, out)
        self.assertIn("승인 필요한 변경: roles", out)
        self.assertEqual(snap(self.root), before)

    def test_r04_nothing_changed_is_noop(self):
        before = snap(self.root)
        p = self.refresh()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(snap(self.root), before)

    def test_r05_missing_markers_refused(self):
        self.edit_template()
        agents = self.root / "AGENTS.md"
        agents.write_bytes(b"Project prefix only\n")
        before = snap(self.root)
        p = self.refresh()
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("갱신 거부", p.stderr)
        self.assertEqual(snap(self.root), before)

    def test_r06_active_execution_refused(self):
        self.edit_template()
        run = self.root / "reports/executions/RUN1"
        run.mkdir(parents=True)
        (run / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
        before = snap(self.root)
        p = self.refresh()
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("진행 중", p.stderr)
        self.assertEqual(snap(self.root), before)

    def test_r07_dry_run_writes_nothing(self):
        self.edit_template()
        before = snap(self.root)
        p = self.refresh("--dry-run")
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, 0, out)
        self.assertIn(f"{TEMPLATE} -> AGENTS.md", out)
        self.assertEqual(snap(self.root), before)

    def test_r08_upgrade_notice_refreshes_template_only(self):
        self.edit_template()
        code = ("import sys; from pathlib import Path; sys.path.insert(0, 'harness'); import upgrade; "
                "upgrade.check_role_state_discrepancy(Path('.').resolve())")
        p = command(self.root, PY, "-B", "-c", code)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("-> AGENTS.md", p.stdout)
        c = self.check()
        self.assertEqual(c.returncode, 0, c.stdout + c.stderr)

    def test_r09_upgrade_notice_names_non_template_change(self):
        roles = self.root / "config/roles.toml"
        roles.write_bytes(roles.read_bytes() + b"\n# changed\n")
        code = ("import sys; from pathlib import Path; sys.path.insert(0, 'harness'); import upgrade; "
                "upgrade.check_role_state_discrepancy(Path('.').resolve())")
        p = command(self.root, PY, "-B", "-c", code)
        self.assertIn("승인 필요한 변경: roles", p.stdout)
        self.assertIn("--approval-ref", p.stdout)
        self.assertNotEqual(self.check().returncode, 0)


if __name__ == "__main__":
    unittest.main()
