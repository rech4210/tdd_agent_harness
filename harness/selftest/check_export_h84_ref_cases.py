"""하네스 자기 검사: export 의 소비자 안전 검사(H84)는 --ref 커밋을 검사한다 (A4, 2026-12-12).

X01 작업 트리의 H84 가 실패하도록 바뀌어 있어도 --ref 의 H84 가 통과면 통과 (지금 체크아웃이 아니라 ref)
X02 --ref 의 H84 가 실패면 실패 (작업 트리가 깨끗해도)
X03 검사 뒤 임시 worktree 가 남지 않는다
X04 · X05 ref 가 HEAD 가 아닐 때 그 ref 의 H84 를 돈다 (HEAD 를 돌리는 구현은 실패)
X06 없는 ref → 실패, 임시 worktree 남지 않음

사용: python harness/selftest/check_export_h84_ref_cases.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "scripts" / "export_public.py"

H84 = "scripts/selftest/check_h84_consumer_safe_cases.py"
OK = "import sys\nsys.exit(0)\n"
BAD = "import sys\nsys.exit(1)\n"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def repo(td: Path, committed: str, working: str) -> tuple[Path, str]:
    r = td / "repo"
    (r / "scripts" / "selftest").mkdir(parents=True)
    (r / H84).write_text(committed, encoding="utf-8")
    git(r, "init", "-q")
    git(r, "add", "-A")
    git(r, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "c")
    sha = git(r, "rev-parse", "HEAD")
    (r / H84).write_text(working, encoding="utf-8")
    return r, sha


def worktrees(r: Path) -> int:
    return git(r, "worktree", "list").count("\n") + 1


def main() -> int:
    if not TOOL.exists():
        print("SKIP  하네스 저장소 전용: scripts/export_public.py 가 없다 (공개본 · 소비 프로젝트)")
        return 0
    sys.path.insert(0, str(TOOL.parent))
    import export_public

    rows: list[tuple[str, bool, str]] = []
    for name, committed, working, want in (
        ("X01 작업 트리 H84 실패 · ref H84 통과 → 통과(ref 를 검사)", OK, BAD, 0),
        ("X02 ref H84 실패 · 작업 트리 통과 → 실패", BAD, OK, 1),
    ):
        td = Path(tempfile.mkdtemp(prefix="h84ref-"))
        try:
            r, sha = repo(td, committed, working)
            try:
                rc = export_public.run_consumer_safe(r, sha)
            except TypeError as e:  # Red: ref 를 받지 않는 옛 시그니처
                rc = f"TypeError {e}"
            rows.append((name, rc == want, f"rc={rc}"))
            if name.startswith("X01"):
                rows.append(("X03 검사 뒤 임시 worktree 없음", worktrees(r) == 1, git(r, "worktree", "list")[:90]))
        finally:
            shutil.rmtree(td, ignore_errors=True)

    # ref != HEAD: A(통과 H84) → B(실패 H84, HEAD), 작업 트리는 통과 H84
    td = Path(tempfile.mkdtemp(prefix="h84ref-"))
    try:
        r, sha_a = repo(td, OK, OK)
        (r / H84).write_text(BAD, encoding="utf-8")
        git(r, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "b")
        sha_b = git(r, "rev-parse", "HEAD")
        (r / H84).write_text(OK, encoding="utf-8")
        rc = export_public.run_consumer_safe(r, sha_a)
        rows.append(("X04 ref=A(통과) · HEAD=B(실패) → 통과", rc == 0, f"rc={rc}"))
        rc = export_public.run_consumer_safe(r, sha_b)
        rows.append(("X05 ref=B(실패) · 작업 트리 통과 → 실패 · 임시 worktree 없음", rc == 1 and worktrees(r) == 1,
                     f"rc={rc} {git(r, 'worktree', 'list')[:80]}"))
        rc = export_public.run_consumer_safe(r, "h84-no-such-ref")
        rows.append(("X06 없는 ref → 실패 · 임시 worktree 없음", rc == 1 and worktrees(r) == 1,
                     f"rc={rc} {git(r, 'worktree', 'list')[:80]}"))
    finally:
        shutil.rmtree(td, ignore_errors=True)

    for name, ok, info in rows:
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {info}")
    failed = [x for x in rows if not x[1]]
    print(f"\n{len(rows) - len(failed)}/{len(rows)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
