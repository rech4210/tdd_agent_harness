"""하네스 자기 검사: 검토 결과 증거 대조 pre-push 관문 (WO-H167 GW1, HD-105).

계약 (scripts/review_gate.py, 비공개 도구 — 공개본에는 없으므로 SKIP). 정본: dev/SPEC-h167-gw1-review-gate.md §2 · §3.
  main 으로의 push 에서 바뀐 dev/review/REVIEW-WO-H*.md (추가 · 수정)를 check_delegation.py --kind review 로 대조,
  하나라도 실패면 push 거부. 증거 줄 없던 옛 파일 수정은 건너뜀(나쁜 선례 목록 면제는 WO-H190 에서 제거). main 아닌 브랜치는 통과.
  HEAD 가 아닌 커밋 push(대상 있음)는 거부. --install-hook 은 남의 pre-push 를 덮지 않는다.
사용: python harness/selftest/check_review_gate_cases.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
TOOL = ROOT / "scripts" / "review_gate.py"
COPY = ["scripts/review_reader.py", "scripts/review_gate.py", "scripts/check_delegation.py"]

REVIEW = """# 적대 검토 보고서 · {wo} (r1)

- 역할: 독립 적대 검토자 (`impl_auditor`)
- 검토자 모델: Codex `gpt-6.1-sol` · effort high · 종류 impl
- 대상: {wo}
- 판정 결과: **PASS** (차단 0 · 수정 0 · 기록 1)

## 1. 지적표

| ID | 제안 등급 | 계약 줄 또는 범위 | 재현 | 주장 ↔ 증거 | 범위 안/밖 |
|:---|:---|:---|:---|:---|:---|
| X-R1-01 | 기록 | 명세 §1 | 확인만 | `a.py:1` | 범위 안 |

## 2. 종합 의견

지적 없음.
"""


def sh(cwd: Path, *args: str, stdin: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          input=stdin, env=env)


def main() -> int:
    if not TOOL.exists():
        print("SKIP scripts/review_gate.py 없음(하네스 개발 저장소 전용)")
        return 0
    results: list[tuple[str, bool, str]] = []

    def case(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail[-600:]))

    base = Path(tempfile.mkdtemp(prefix="rgate-"))
    try:
        codex_home = base / "codex-home"
        env = dict(os.environ, CODEX_HOME=str(codex_home), GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        env.pop("HARNESS_AGY_BRAIN", None)
        env.pop("HARNESS_CLAUDE_PROJECTS", None)
        origin = base / "origin.git"
        sh(base, "git", "init", "-q", "--bare", "-b", "main", str(origin), env=env)
        repo = base / "work"
        repo.mkdir()

        def git(*a: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
            return sh(repo, "git", *a, stdin=stdin, env=env)

        git("init", "-q", "-b", "main")
        git("config", "core.autocrlf", "false")
        for rel in COPY:
            dst = repo / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, dst)
        (repo / "dev" / "review").mkdir(parents=True)
        (repo / "dev" / "review" / "REVIEW-WO-H4-impl-r1.md").write_text(REVIEW.format(wo="WO-H4"), encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "init")
        git("remote", "add", "origin", str(origin))
        git("push", "-q", "origin", "main")
        inst = sh(repo, PY, "scripts/review_gate.py", "--install-hook", env=env)
        hook = Path(git("rev-parse", "--git-common-dir").stdout.strip())
        hook = (hook if hook.is_absolute() else repo / hook) / "hooks" / "pre-push"

        n = [0]

        def session(final: str, cwd: Path | None = None) -> str:
            n[0] += 1
            u = f"00000000-0000-4000-8000-{n[0]:012d}"
            name = f"rollout-2026-01-01T00-00-00-{u}.jsonl"
            recs = [
                {"timestamp": "2025-12-31T23:50:00.000Z", "type": "session_meta",
                 "payload": {"id": u, "cwd": str(cwd or repo), "originator": "codex_exec"}},
                {"timestamp": "2025-12-31T23:50:01.000Z", "type": "turn_context",
                 "payload": {"model": "gpt-6.1-sol", "cwd": str(cwd or repo)}},
                {"timestamp": "2025-12-31T23:59:00.000Z", "type": "event_msg",
                 "payload": {"type": "task_complete", "last_agent_message": final, "completed_at": 1767225540}},
            ]
            p = codex_home / "sessions" / "2026" / "01" / "01" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
            return name

        def with_ev(text: str, cwd: Path | None = None) -> str:
            first, _, rest = text.partition("\n")
            return f"{first}\n- 실행 증거: codex {session(text, cwd)}\n{rest}"

        def commit_file(rel: str, text: str, msg: str) -> None:
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", msg)

        def remote_main() -> str:
            return sh(base, "git", "--git-dir", str(origin), "rev-parse", "main", env=env).stdout.strip()

        def push(ref: str = "HEAD:main") -> subprocess.CompletedProcess[str]:
            return git("push", "origin", ref)

        def out(p: subprocess.CompletedProcess[str]) -> str:
            return f"rc={p.returncode} {(p.stdout + p.stderr).strip()}"

        case("G00 훅 설치 종료 0 · pre-push 생성", inst.returncode == 0 and hook.is_file(), out(inst))

        before = remote_main()
        commit_file("dev/review/REVIEW-WO-H1-impl-r1.md", REVIEW.format(wo="WO-H1"), "no evidence")
        p = push()
        case("G01 증거 없는 새 결과 파일 main push → 거부, 원격 그대로",
             p.returncode != 0 and remote_main() == before and "FAIL review" in p.stderr + p.stdout, out(p))
        git("reset", "-q", "--hard", "HEAD~1")

        commit_file("dev/review/REVIEW-WO-H2-impl-r1.md", with_ev(REVIEW.format(wo="WO-H2")), "with evidence")
        p = push()
        case("G02 정상 증거 새 결과 파일 → 통과", p.returncode == 0 and remote_main() == git("rev-parse", "HEAD").stdout.strip(), out(p))

        commit_file("dev/review/REVIEW-WO-H4-impl-r1.md", REVIEW.format(wo="WO-H4") + "\n추가 줄.\n", "legacy edit")
        p = push()
        case("G04 증거 줄 없던 옛 결과 파일 수정 → 건너뜀, 통과", p.returncode == 0, out(p))

        before = remote_main()
        t = (repo / "dev/review/REVIEW-WO-H2-impl-r1.md").read_text(encoding="utf-8")
        commit_file("dev/review/REVIEW-WO-H2-impl-r1.md",
                    "\n".join(l for l in t.split("\n") if not l.startswith("- 실행 증거:")), "drop evidence")
        p = push()
        case("G05 증거 줄 있던 파일에서 증거 제거 → 거부", p.returncode != 0 and remote_main() == before, out(p))
        git("reset", "-q", "--hard", "HEAD~1")

        commit_file("dev/review/REVIEW-WO-H5-impl-r1.md", REVIEW.format(wo="WO-H5"), "side branch bad")
        p = push("HEAD:refs/heads/lane-x")
        case("G06 main 아닌 브랜치 push → 통과", p.returncode == 0, out(p))

        before = remote_main()
        bad_sha = git("rev-parse", "HEAD").stdout.strip()
        commit_file("notes.md", "x\n", "on top")
        p = push(f"{bad_sha}:refs/heads/main")
        case("G07 HEAD 아닌 커밋 main push(대상 있음) → 거부, FAIL head",
             p.returncode != 0 and remote_main() == before and "FAIL head" in p.stderr + p.stdout, out(p))
        git("reset", "-q", "--hard", "HEAD~2")

        commit_file("dev/review/JUDGE-wo-h9.md", "# 판정\n", "judge only")
        p = push()
        case("G09 판정서만 바뀐 push → 통과", p.returncode == 0, out(p))

        # ── 적대 검토 r1 지적 (GW1-R1-01 ~ 07 · 09 ~ 11) ──
        before = remote_main()
        commit_file("dev/review/REVIEW-WO-H10-impl-r1.md", REVIEW.format(wo="WO-H10"), "no evidence committed")
        (repo / "dev/review/REVIEW-WO-H10-impl-r1.md").write_text(with_ev(REVIEW.format(wo="WO-H10")), encoding="utf-8")
        p = push()
        case("G10 커밋은 증거 없음 · 작업 사본만 정상 → 거부, FAIL dirty (R1-01)",
             p.returncode != 0 and remote_main() == before and "FAIL dirty" in p.stderr, out(p))
        git("checkout", "--", ".")
        git("reset", "-q", "--hard", "HEAD~1")

        commit_file("dev/review/REVIEW-WO-H12-검토-r1.md", REVIEW.format(wo="WO-H12"), "hangul name")
        p = push()
        case("G12 한글 이름 결과 파일(증거 없음) → 거부 (R1-03)", p.returncode != 0 and remote_main() == before, out(p))
        git("reset", "-q", "--hard", "HEAD~1")

        commit_file("dev/review/review-wo-h13-impl-r1.md", REVIEW.format(wo="WO-H13"), "lowercase name")
        p = push()
        case("G13 소문자 이름 결과 파일(증거 없음) → 거부 (R1-04)", p.returncode != 0 and remote_main() == before, out(p))
        git("reset", "-q", "--hard", "HEAD~1")

        commit_file("dev/review/REVIEW-WO-H17-impl-r1.md",
                    "\n".join([REVIEW.format(wo="WO-H17").split("\n", 1)[0],
                               "- 실행 증거: codex rollout-2026-01-01T00-00-00-00000000-0000-4000-8000-999999999999.jsonl",
                               REVIEW.format(wo="WO-H17").split("\n", 1)[1]]), "missing session")
        p = push()
        case("G17 증거 줄은 있으나 세션 없음 → 거부, 대조 실패 (R1-09)",
             p.returncode != 0 and remote_main() == before and "FAIL review" in p.stderr, out(p))
        git("reset", "-q", "--hard", "HEAD~1")

        legacy = REVIEW.format(wo="WO-H16") + "\n```\n- 실행 증거: 예제\n```\n"
        commit_file("dev/review/REVIEW-WO-H16-impl-r1.md", legacy, "legacy with body example")
        git("push", "-q", "--no-verify", "origin", "HEAD:main")
        commit_file("dev/review/REVIEW-WO-H16-impl-r1.md", legacy + "\n오탈자.\n", "legacy typo")
        p = push()
        case("G16 본문 울타리에만 예시 증거 줄 있는 옛 파일 수정 → 건너뜀, 통과 (R1-07)", p.returncode == 0, out(p))

        origin2 = base / "origin2.git"
        sh(base, "git", "init", "-q", "--bare", "-b", "main", str(origin2), env=env)
        p = git("push", str(origin2), "HEAD:refs/heads/main")
        case("G14 원격 main 새로 만들기 → 거부, FAIL base (R1-05)",
             p.returncode != 0 and "FAIL base" in p.stderr, out(p))

        # ── 적대 검토 r2 지적 (GW1-R2-01 · 02 · 03 · 07) ──
        before = remote_main()
        commit_file("dev/review/REVIEW-WO-H20-impl-r1.md", REVIEW.format(wo="WO-H20"), "assume-unchanged")
        git("update-index", "--assume-unchanged", "dev/review/REVIEW-WO-H20-impl-r1.md")
        (repo / "dev/review/REVIEW-WO-H20-impl-r1.md").write_text(with_ev(REVIEW.format(wo="WO-H20")), encoding="utf-8")
        p = push()
        case("G20 assume-unchanged 로 작업 사본만 정상 → 거부, FAIL dirty (R2-01)",
             p.returncode != 0 and remote_main() == before and "FAIL dirty" in p.stderr, out(p))
        git("update-index", "--no-assume-unchanged", "dev/review/REVIEW-WO-H20-impl-r1.md")
        git("checkout", "--", ".")
        git("reset", "-q", "--hard", "HEAD~1")

        bom_ok = "\ufeff" + with_ev(REVIEW.format(wo="WO-H21"))
        commit_file("dev/review/REVIEW-WO-H21-impl-r1.md", bom_ok, "bom seed")
        p0 = push()
        before = remote_main()
        commit_file("dev/review/REVIEW-WO-H21-impl-r1.md",
                    "\n".join(l for l in bom_ok.split("\n") if "실행 증거" not in l), "bom drop evidence")
        p = push()
        case("G21 BOM 파일에서 증거 제거 → 거부 (R2-02)",
             p0.returncode == 0 and p.returncode != 0 and remote_main() == before, out(p0) + " | " + out(p))
        git("reset", "-q", "--hard", "HEAD~1")

        commit_file("dev/review/REVIEW-WO-H22-impl-r1.md", REVIEW.format(wo="WO-H22"), "replace trick")
        tree = git("rev-parse", "HEAD^{tree}").stdout.strip()
        fake = git("commit-tree", tree, "-m", "fake base").stdout.strip()
        git("replace", before, fake)
        p = push()
        git("replace", "-d", before)
        case("G22 git replace 로 원격 기준 바꿔치기 → 거부 (R2-03)", p.returncode != 0 and remote_main() == before, out(p))
        git("reset", "-q", "--hard", "HEAD~1")

        mismatch = with_ev(REVIEW.format(wo="WO-H23"))
        commit_file("dev/review/REVIEW-WO-H23-impl-r1.md",
                    mismatch.replace("판정 결과: **PASS**", "판정 결과: **REVISE**"), "verdict mismatch")
        p = push()
        case("G23 세션 판정 PASS · 파일 판정 REVISE → 거부, 대조 실패 (R2-07)",
             p.returncode != 0 and remote_main() == before and "FAIL review" in p.stderr, out(p))
        git("reset", "-q", "--hard", "HEAD~1")

        p = sh(repo, PY, "scripts/review_gate.py", "check", "--base", "does-not-exist", "--head", "HEAD", env=env)
        case("G18 check 기준 커밋 해석 실패 → 종료 1 (R1-10)", p.returncode == 1 and "FAIL base" in p.stdout, out(p))

        # G26: 실제 lane 형태 — 연결 worktree 에서 정상 증거 결과를 main 에 push (훅 안 GIT_DIR, 병합 push 자기 검사에서 발견)
        wt = base / "work-lane"
        git("worktree", "add", "-q", "-b", "lane-y", str(wt), "HEAD")
        (wt / "dev/review").mkdir(parents=True, exist_ok=True)
        (wt / "dev/review/REVIEW-WO-H26-impl-r1.md").write_text(with_ev(REVIEW.format(wo="WO-H26"), wt), encoding="utf-8")
        sh(wt, "git", "add", "-A", env=env)
        sh(wt, "git", "commit", "-q", "-m", "lane review", env=env)
        p = sh(wt, "git", "push", "origin", "HEAD:main", env=env)
        case("G26 연결 worktree 에서 정상 증거 결과 main push → 통과", p.returncode == 0, out(p))
        (wt / "dev/review/REVIEW-WO-H27-impl-r1.md").write_text(REVIEW.format(wo="WO-H27"), encoding="utf-8")
        sh(wt, "git", "add", "-A", env=env)
        sh(wt, "git", "commit", "-q", "-m", "lane bad", env=env)
        before = remote_main()
        p = sh(wt, "git", "push", "origin", "HEAD:main", env=env)
        case("G27 연결 worktree 에서 증거 없는 결과 → 거부", p.returncode != 0 and remote_main() == before, out(p))
        git("fetch", "-q", "origin")
        git("reset", "-q", "--hard", "origin/main")

        # --- GW2 (WO-H170): main 루트에서 lane 의 진짜 결과 · 이동 · 이름 변경 ---
        commit_file("dev/review/REVIEW-WO-H28-impl-r1.md", with_ev(REVIEW.format(wo="WO-H28"), wt), "lane review from main")
        p = push()
        case("G28 main 작업 사본에서 push · 세션 작업 폴더 = 등록된 lane worktree → 통과 (GW2)",
             p.returncode == 0 and remote_main() == git("rev-parse", "HEAD").stdout.strip(), out(p))
        git("reset", "-q", "--hard", "origin/main")  # G28 이 실패해도 G29 가 독립적으로 판정되게
        git("mv", "dev/review/REVIEW-WO-H4-impl-r1.md", "dev/review/REVIEW-WO-H4-impl-r9.md")
        git("commit", "-q", "-m", "rename legacy")
        p = push()
        case("G29 대상 경로끼리 바이트 그대로 이름 변경(증거 없는 옛 파일) → 건너뜀, 통과 (GW2)",
             p.returncode == 0 and "건너뜀 1" in p.stdout + p.stderr, out(p))
        before = remote_main()
        git("mv", "dev/review/REVIEW-WO-H4-impl-r9.md", "dev/review/REVIEW-WO-H4-impl-r8.md")
        r8 = repo / "dev/review/REVIEW-WO-H4-impl-r8.md"
        r8.write_text(r8.read_text(encoding="utf-8") + "x", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "rename with one byte")
        p = push()
        case("G30 이름 변경 + 한 바이트 변경 → 새 파일로 대조, 거부 (GW2)",
             p.returncode != 0 and remote_main() == before and "FAIL review" in p.stdout + p.stderr, out(p))
        git("reset", "-q", "--hard", "origin/main")
        commit_file("dev/notes/draft.md", REVIEW.format(wo="WO-H31"), "non-target draft")
        p0 = push()
        before = remote_main()
        git("mv", "dev/notes/draft.md", "dev/review/REVIEW-WO-H31-impl-r1.md")
        git("commit", "-q", "-m", "move draft into review")
        p = push()
        case("G31 대상 밖 경로 → 대상 경로로 바이트 그대로 이동 → 대조, 거부 (GW2)",
             p0.returncode == 0 and p.returncode != 0 and remote_main() == before, out(p0) + " // " + out(p))
        git("reset", "-q", "--hard", "origin/main")

        hook.write_text("#!/bin/sh\necho other\n", encoding="utf-8")
        p1 = sh(repo, PY, "scripts/review_gate.py", "--install-hook", env=env)
        kept = hook.read_text(encoding="utf-8") == "#!/bin/sh\necho other\n"
        hook.unlink()
        sh(repo, PY, "scripts/review_gate.py", "--install-hook", env=env)
        p2 = sh(repo, PY, "scripts/review_gate.py", "--install-hook", env=env)
        case("G08 남의 pre-push 덮지 않음(종료 1) · 자기 훅 재설치 종료 0",
             p1.returncode == 1 and kept and p2.returncode == 0, out(p1) + " | " + out(p2))

        custom = repo / "custom-hooks"
        custom.mkdir()
        git("config", "core.hooksPath", custom.as_posix())
        pi =sh(repo, PY, "scripts/review_gate.py", "--install-hook", env=env)
        before = remote_main()
        commit_file("dev/review/REVIEW-WO-H15-impl-r1.md", REVIEW.format(wo="WO-H15"), "hookspath bad")
        p = push()
        case("G15 core.hooksPath 설정 시 그 폴더에 설치 · 증거 없는 push 거부 (R1-06)",
             pi.returncode == 0 and (custom / "pre-push").is_file() and p.returncode != 0 and remote_main() == before,
             out(pi) + " | " + out(p))
        git("config", "--unset", "core.hooksPath")

        git("config", "core.hooksPath", "custom-hooks")
        pr = sh(repo, PY, "scripts/review_gate.py", "--install-hook", env=env)
        git("config", "--unset", "core.hooksPath")
        case("G24 상대 core.hooksPath 설치 거부 → 종료 1 (R2-04)", pr.returncode == 1 and "상대 경로" in pr.stderr, out(pr))

        hook_default = Path(git("rev-parse", "--git-path", "hooks").stdout.strip())
        hook_default = (hook_default if hook_default.is_absolute() else repo / hook_default) / "pre-push"
        foreign = "#!/bin/sh\n# wrapper notes: # review_gate (WO-H167)\necho other\n"
        hook_default.write_text(foreign, encoding="utf-8")
        pf = sh(repo, PY, "scripts/review_gate.py", "--install-hook", env=env)
        case("G25 표지 문자열만 든 남의 훅 덮지 않음 → 종료 1 (R2-06)",
             pf.returncode == 1 and hook_default.read_text(encoding="utf-8") == foreign, out(pf))

        outside = base / "not-a-repo"
        outside.mkdir()
        po = sh(outside, PY, str(repo / "scripts" / "review_gate.py"), "--install-hook", env=env)
        case("G19 저장소 밖 설치 → 종료 1, 파일 안 씀 (R1-11)",
             po.returncode == 1 and not (outside / "hooks").exists(), out(po))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    for name, ok, detail in results:
        print(f"{'OK ' if ok else 'BAD'} {name}" + (f"  — {detail}" if detail and not ok else ""))
    print(f"\n{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
