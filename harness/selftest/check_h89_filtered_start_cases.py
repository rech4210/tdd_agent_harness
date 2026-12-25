"""하네스 자기 검사: 걸러낸 첫 커밋 작업 공간으로 수동 실행 계약 시작 (WO-H89, ENV-01/02).

계약은 dev/WO-H89.md. 격리 위임(docs/isolated-delegation.md §2.1)은 계획 파일만 raw blob 으로 꺼내
새 저장소 첫 커밋을 만든다 — 그 HEAD 는 원본 base 와 같을 수 없어 manual-start 가 거부했다(ENV-01).
작업 명세 `workspace_profile` 이 있으면 원본 base 에서 계획을 다시 만들고, 워커 저장소가 그 계획과
정확히 같은 단일 독립 커밋일 때만 시작한다. 없으면 기존(HEAD == base) 그대로.
거부 사례는 계약의 거부 원인 표지(`[격리:…]`)까지 단언한다 — 다른 검사로 헛통과 방지.
H190 경량화: 정상 1(F01) · 전체 복제 거부(R02) · alternates 거부(R12) · 워커 설정이 계획을 못 바꿈(R21) · 계획 밖 파일 거부(R17) · 숨은 객체 거부(R23) · 미제공 원본 덮어쓰기 거부(C01)만 남김(외부 검토 r1 반영). 나머지 변형은 정책 · 외부 검토로.
사용: python harness/selftest/check_h89_filtered_start_cases.py
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import unittest

import check_execution_contract_cases as execution_cases
from check_execution_contract_cases import git

PROFILE = (
    'schema=1\n\n[profiles.W1]\n'
    'include=["AGENTS.md","reports/role-approvals.json","src/**"]\n'
    'exclude=["src/secret.txt"]\n'
    'required=["AGENTS.md"]\n\n'
    '[profiles.W2]\n'
    'include=["AGENTS.md","config/workspace.toml","src/example.txt"]\n'
    'exclude=[]\n'
    'required=["AGENTS.md"]\n'
)
PLAN_PATHS = ["AGENTS.md", "reports/role-approvals.json", "src/example.txt", "src/run.sh"]
W2_PATHS = ["AGENTS.md", "config/workspace.toml", "src/example.txt"]
T_ALT = "[격리:alternates]"
T_TREE = "[격리:tree]"
T_OBJ = "[격리:objects]"
T_UNPROVIDED = "[미제공 덮어쓰기]"


def git_bytes(root, *args, stdin: bytes | None = None) -> bytes:
    p = subprocess.run(["git", *args], cwd=root, capture_output=True, input=stdin)
    if p.returncode:
        raise RuntimeError(p.stderr.decode("utf-8", "replace"))
    return p.stdout


def commit_in(ws, msg="base: filtered"):
    git(ws, "-c", "user.name=Lead", "-c", "user.email=lead@example.invalid", "commit", "-qm", msg)


class FilteredStartCases(unittest.TestCase):
    setUp = execution_cases.ExecutionCases.setUp
    commit = execution_cases.ExecutionCases.commit

    def prepare(self, profile_text=PROFILE, config="config/workspace.toml", profile="W1"):
        p = self.root / "reports/role-approvals.json"
        data = json.loads(p.read_text())
        data["approvals"]["M1"] = dict(data["approvals"]["E1"], runner="manual")
        data["approvals"]["M1"]["paths"] = list(data["approvals"]["M1"]["paths"]) + ["reports/notes.md", "reports/NOTES.md"]
        p.write_text(json.dumps(data), encoding="utf-8")
        (self.root / "src/secret.txt").write_text("hidden from worker\n", encoding="utf-8")
        (self.root / "src/run.sh").write_text("#!/bin/sh\necho run\n", encoding="utf-8")
        (self.root / "reports/notes.md").write_text("origin notes\n", encoding="utf-8")
        if profile_text is not None:
            cfg = self.root / config
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(profile_text, encoding="utf-8")
        # 디스크 권한도 같이 준다 — core.fileMode=true(Linux)면 commit() 의 add 가 디스크 권한으로 인덱스를 덮는다 (WS1)
        (self.root / "src/run.sh").chmod(0o755)
        git(self.root, "add", ".")
        git(self.root, "update-index", "--chmod=+x", "src/run.sh")
        self.commit()
        self.base = git(self.root, "rev-parse", "HEAD")
        self.assertIn("100755 blob", git(self.root, "ls-tree", self.base, "src/run.sh"))
        self.task.update(base=self.base, approval_ref=self.base + ":reports/role-approvals.json#M1",
                         workspace_profile=profile)
        if config != "config/workspace.toml":
            self.task["workspace_config"] = config
        self.workspace = Path(self.tmp.name) / "filtered-worker"

    def base_mode(self, rel):
        return git(self.root, "ls-tree", self.base, "--", rel).split()[0]

    def build(self, paths=PLAN_PATHS, *, alter=None, extra=None, modes=None, init=True):
        """원본 base 의 blob 으로 독립 첫 커밋을 만든다(격리 위임 §2.1 과 같은 방식). 모드도 원본 그대로."""
        ws = self.workspace
        if init:
            ws.mkdir(parents=True)
            git(ws, "init", "-q")
            git(ws, "config", "core.autocrlf", "false")  # 연결된 작업 트리(R11)에서는 원본 설정을 건드리지 않게 init 때만
        for rel in paths:
            data = git_bytes(self.root, "cat-file", "blob", f"{self.base}:{rel}")
            if alter and rel in alter:
                data = alter[rel]
            target = ws / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for rel, data in (extra or {}).items():
            target = ws / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        git(ws, "-c", "core.autocrlf=false", "add", "-A")
        wanted = {rel: self.base_mode(rel) for rel in paths}
        wanted.update(modes or {})
        for rel, mode in wanted.items():
            (ws / rel).chmod(0o755 if mode == "100755" else 0o644)  # 디스크도 맞춰 Linux 에서 작업 트리가 더럽지 않게 (WS1)
            git(ws, "update-index", "--chmod=+x" if mode == "100755" else "--chmod=-x", rel)
        commit_in(ws)
        return ws

    def start(self, note="Lead built filtered first commit from plan; live Orca unavailable"):
        return self.api.start_manual(self.root, self.task, self.workspace, note)

    def runs(self):
        d = self.root / "reports/executions"
        return sorted(p.name for p in d.iterdir()) if d.is_dir() else []

    def contract(self, run):
        return json.loads((self.root / "reports/executions" / run / "contract.json").read_text(encoding="utf-8"))

    def rejected_with(self, token, action):
        try:
            result = action()
        except (ValueError, OSError, RuntimeError) as e:
            self.assertIn(token, str(e), f"거부 원인이 다름: {e}")
            return
        self.fail("invalid operation returned success: " + repr(result))

    def rejected_start(self, token):
        before = self.runs()
        self.rejected_with(token, self.start)
        self.assertEqual(self.runs(), before, "거부된 시작이 실행 기록을 남김")

    def check(self, run):
        return self.api.check_manual(self.root, run, "Lead reviewed filtered worker result")

    def test_F01_filtered_start_check_accept(self):
        """ENV-01/02: 걸러낸 첫 커밋으로 시작 · 점검 · 채택까지, 결과가 원본에 반영."""
        self.prepare()
        self.build()
        run = self.start()
        (self.workspace / "reports/result.md").write_text("filtered candidate\n", encoding="utf-8")
        self.assertEqual(self.check(run)["static_validation"], "passed")
        self.api.accept_manual(self.root, run, "Lead reviewed diff and unverified runtime limitation")
        self.assertEqual((self.root / "reports/result.md").read_text(), "filtered candidate\n")

    def test_R02_full_clone_with_profile_rejected(self):
        """원본 이력 · 숨긴 파일을 가진 복제본은 프로필로 시작할 수 없다(여러 조건 동시 위반 — 통합 사례)."""
        self.prepare()
        git(self.root, "clone", "--quiet", "--no-hardlinks", str(self.root), str(self.workspace))
        self.rejected_start("[격리:")

    def test_R17_excluded_file_rejected(self):
        """exclude 가 적용된다: 계획에서 뺀 src/secret.txt 를 넣은 트리는 거부."""
        self.prepare()
        self.build(paths=PLAN_PATHS + ["src/secret.txt"])
        self.rejected_start(T_TREE)

    def test_R23_hidden_loose_object_rejected(self):
        """HEAD 트리는 계획과 같아도 저장소에 숨긴 blob(끊긴 객체)이 있으면 거부."""
        self.prepare()
        ws = self.build()
        hidden = Path(self.tmp.name) / "hidden.bin"
        hidden.write_bytes(git_bytes(self.root, "cat-file", "blob", f"{self.base}:docs/HANDOFF.md"))
        git(ws, "hash-object", "-w", str(hidden))
        self.rejected_start(T_OBJ)

    def test_C01_overwrite_unprovided_origin_file_rejected(self):
        """워커가 받지 않은 원본 파일(reports/notes.md, 작업 승인 · 역할 범위 안)을 새로 만들면 점검에서 거부."""
        self.prepare()
        self.build()
        run = self.start()
        (self.workspace / "reports/notes.md").write_text("rewritten blind\n", encoding="utf-8")
        self.rejected_with(T_UNPROVIDED, lambda: self.check(run))
        self.assertRaises((ValueError, OSError, RuntimeError),
                          lambda: self.api.accept_manual(self.root, run, "Lead reviewed"))
        self.assertEqual((self.root / "reports/notes.md").read_text(), "origin notes\n")

    def test_R12_alternates_rejected(self):
        """원본 objects 를 빌려 쓰는(alternates) 저장소는 거부."""
        self.prepare()
        ws = self.build()
        alt = ws / ".git/objects/info/alternates"
        alt.parent.mkdir(parents=True, exist_ok=True)
        alt.write_text(str((self.root / ".git/objects").resolve()) + "\n", encoding="utf-8")
        self.rejected_start(T_ALT)

    def test_R21_worker_config_does_not_define_plan(self):
        """계획은 원본 base 설정으로만 — 워커가 바꾼 설정과 그에 맞춘 트리는 거부."""
        self.prepare(profile="W2")
        changed_cfg = PROFILE.replace('"config/workspace.toml","src/example.txt"]',
                                      '"config/workspace.toml","src/example.txt","src/secret.txt"]')
        self.assertNotEqual(changed_cfg, PROFILE)
        self.build(paths=W2_PATHS + ["src/secret.txt"], alter={"config/workspace.toml": changed_cfg.encode("utf-8")})
        self.rejected_start(T_TREE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
