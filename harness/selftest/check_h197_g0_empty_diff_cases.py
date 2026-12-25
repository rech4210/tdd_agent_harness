"""하네스 자기 검사: WO-H197 — G0 가 빈 diff 를 '검사한 PASS' 로 보이지 않게 (인계 C3).

근거: 최소 개입 측정 A(2026-12-11 23:56Z) 전체 게이트에서 기준 = HEAD 라 바뀐 파일 0 개 → G0 가 권한 · 우회
검사를 한 줄도 하지 않고 PASS 로 표시됐다. 잠금 검사(검사 3)는 diff 와 무관하게 여전히 돈다.

기대 계약
E01  빈 diff: g0_report.json 에 empty_diff=true · changed_count=0 · base_commit=기준 전체 해시, 종료 0(잠금 일치)
E02  빈 diff: stderr 에 "빈 diff" 안내와 기준 태그 확인 안내(`git tag -l`) — 권한 · 우회 검사를 하지 않았다는 사실
E03  변경 있음: empty_diff=false · changed_count=파일 수 · base_commit 기록
E04  빈 diff 라도 잠금 불일치는 여전히 [잠금] 위반 → 종료 1 (검사 3 은 N/A 가 아니다)
E05  run_gates: 빈 diff 면 G0 게이트 줄이 "G0 PASS" 로 시작하되 "N/A" · "빈 diff" 를 함께 쓰고,
     마지막 판정 줄에 "G0" · "빈 diff" 표시, 보고서 evidence.g0_empty_diff = true
E06  run_gates: 변경 있음이면 G0 줄에 기준 짧은 해시 · 파일 수, 판정 줄에 빈 diff 표시 없음, evidence.g0_empty_diff = false
E07  run_gates: 빈 diff 라도 종료 코드 · passed 는 그대로(0 · true) — 판정 의미는 바꾸지 않고 표시만 바꾼다
E08 ~ E11 (AGY 적대 검토 r1 F04 · F06 · F07 · M5): 피드백 모드의 지난 보고서, 옵션 모양 기준, 잠금 면제 역할 표시

사용: python harness/selftest/check_h197_g0_empty_diff_cases.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from check_g0_paths_cases import git, make_repo, reset, write  # noqa: E402

G0_ONLY_GATES = (
    '[harness]\nadapter = "python"\nlocked = ["tests/**"]\n\n'
    '[[gate]]\nid = "G0"\nname = "보호 경로"\n'
    'cmd = ["python", "harness/check_protected_paths.py", "--base", "{base}", "--role", "{role}"]\n'
)


def g0_raw(repo: Path, base: str = "base") -> tuple[int, dict, str]:
    p = subprocess.run([sys.executable, "harness/check_protected_paths.py", "--base", base, "--role", "implementer"],
                       cwd=repo, capture_output=True, text=True, encoding="utf-8")
    rp = repo / "reports" / "g0_report.json"
    data = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else {}
    rp.unlink(missing_ok=True)
    return p.returncode, data, p.stderr


def g0_raw_role(repo: Path, role: str) -> tuple[int, dict, str]:
    p = subprocess.run([sys.executable, "harness/check_protected_paths.py", "--base", "base", "--role", role],
                       cwd=repo, capture_output=True, text=True, encoding="utf-8")
    rp = repo / "reports" / "g0_report.json"
    data = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else {}
    rp.unlink(missing_ok=True)
    return p.returncode, data, p.stderr


def gates_run(repo: Path, base: str = "base") -> tuple[int, str, dict]:
    p = subprocess.run([sys.executable, "harness/run_gates.py", "--role", "implementer", "--base", base],
                       cwd=repo, capture_output=True, text=True, encoding="utf-8")
    rp = repo / "reports" / "gate_report.json"
    data = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else {}
    return p.returncode, p.stdout + p.stderr, data


def g0_line(text: str) -> str:
    return next((ln for ln in text.splitlines() if ln.startswith("G0 ")), "")


def verdict_line(text: str) -> str:
    return next((ln for ln in text.splitlines() if ln.startswith("보고서:")), "")


def main() -> int:
    rows: list[tuple[str, bool, str]] = []
    repo = make_repo()
    try:
        base_sha = git(repo, "rev-parse", "base^{commit}").strip()

        # E01 · E02 — 빈 diff
        reset(repo)
        rc, d, err = g0_raw(repo)
        rows.append(("E01 빈 diff → empty_diff=true · changed_count=0 · base_commit=전체 해시, 종료 0",
                     rc == 0 and d.get("empty_diff") is True and d.get("changed_count") == 0
                     and d.get("base_commit") == base_sha and d.get("passed") is True,
                     f"rc={rc} keys={ {k: d.get(k) for k in ('empty_diff', 'changed_count', 'base_commit')} }"))
        rows.append(("E02 빈 diff → stderr 에 '빈 diff' 와 기준 태그 확인 안내(git tag -l)",
                     "빈 diff" in err and "git tag -l" in err, err.strip()[:120]))

        # E03 — 변경 있음
        reset(repo)
        write(repo, "src/demo/core.py", "X = 1\n")
        write(repo, "reports/n.md", "x\n")
        rc, d, err = g0_raw(repo)
        rows.append(("E03 변경 2개 → empty_diff=false · changed_count=2 · base_commit 기록, stderr 에 빈 diff 없음",
                     rc == 0 and d.get("empty_diff") is False and d.get("changed_count") == 2
                     and d.get("base_commit") == base_sha and "빈 diff" not in err,
                     f"rc={rc} {d.get('empty_diff')} {d.get('changed_count')} {str(d.get('base_commit'))[:8]}"))

        # E04 — 빈 diff + 잠금 불일치: 테스트를 바꾼 커밋을 기준으로 삼는다(잠금 파일은 그대로)
        reset(repo)
        write(repo, "tests/unit/test_x.py", "def test_x() -> None:\n    assert 1\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "test changed without relock")
        git(repo, "tag", "-f", "drift")
        rc, d, err = g0_raw(repo, base="drift")
        rows.append(("E04 빈 diff 라도 잠금 불일치 → [잠금] 위반 · 종료 1 (empty_diff=true 는 그대로 기록)",
                     rc == 1 and d.get("empty_diff") is True
                     and any(v.startswith("[잠금]") for v in d.get("violations", [])),
                     f"rc={rc} v={d.get('violations', [])[:1]}"))

        # E05 ~ E07 — run_gates 표시 (G0 만 있는 gates.toml)
        reset(repo)
        write(repo, "config/gates.toml", G0_ONLY_GATES)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "g0 only gates")
        subprocess.run([sys.executable, "harness/check_protected_paths.py", "--write-lock"], cwd=repo,
                       capture_output=True, text=True, check=True)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "relock", "--allow-empty")
        git(repo, "tag", "-f", "gbase")
        rc, text, rep = gates_run(repo, base="gbase")
        line, verdict = g0_line(text), verdict_line(text)
        ev = rep.get("evidence", {})
        rows.append(("E05 run_gates 빈 diff → G0 줄 'G0 PASS'+N/A+빈 diff, 판정 줄에 G0·빈 diff, evidence.g0_empty_diff=true",
                     line.startswith("G0 PASS") and "N/A" in line and "빈 diff" in line
                     and "잠금만 검사" in line and "역할 면제" not in line  # r3 M12
                     and "G0" in verdict and "빈 diff" in verdict and ev.get("g0_empty_diff") is True,
                     f"line={line!r} verdict={verdict!r} ev={ev.get('g0_empty_diff')}"))
        rows.append(("E07 run_gates 빈 diff → 종료 0 · passed=true 유지 (표시만 바뀜)",
                     rc == 0 and rep.get("passed") is True, f"rc={rc} passed={rep.get('passed')}"))

        # 앞 실행이 남긴 보고서 · 기록(추적 안 됨)을 지워야 바뀐 파일이 이 한 개만 된다
        git(repo, "clean", "-qfdx", "-e", "harness", "-e", "adapters")
        git(repo, "checkout", "-q", "--", ".")  # 잠금 기록이 커밋한 reports/events.jsonl 에 앞 실행이 덧붙였다
        write(repo, "src/demo/core.py", "X = 1\n")
        rc, text, rep = gates_run(repo, base="gbase")
        line, verdict = g0_line(text), verdict_line(text)
        short = git(repo, "rev-parse", "gbase^{commit}").strip()[:7]
        ev = rep.get("evidence", {})
        rows.append(("E06 run_gates 변경 1개 → G0 줄에 기준 짧은 해시 · '파일 1', 판정 줄에 빈 diff 없음, g0_empty_diff=false",
                     rc == 0 and line.startswith("G0 PASS") and short in line and "파일 1" in line
                     and "빈 diff" not in line and "빈 diff" not in verdict and ev.get("g0_empty_diff") is False,
                     f"rc={rc} line={line!r} verdict={verdict!r} ev={ev.get('g0_empty_diff')}"
                     f" files={git(repo, 'status', '--porcelain', '-uall').split()}"))

        # E08 (AGY r1 F04 · M5): 피드백 모드에서 G0 가 돌지 못하면 지난 빈 diff 보고서로 N/A 를 표시하지 않는다
        git(repo, "clean", "-qfdx", "-e", "harness", "-e", "adapters")
        git(repo, "checkout", "-q", "--", ".")
        rc, text, rep = gates_run(repo, base="gbase")  # 빈 diff 보고서를 남긴다
        stale_ok = (repo / "reports" / "g0_report.json").exists()
        write(repo, "config/gates.toml", G0_ONLY_GATES.replace(
            'locked = ["tests/**"]\n', 'locked = ["tests/**"]\nfeedback_gates = ["G0"]\n').replace(
            'name = "보호 경로"\n', 'name = "보호 경로"\nneeds_env = ["H197_NO_SUCH_ENV"]\n'))
        p = subprocess.run([sys.executable, "harness/run_gates.py", "--feedback", "--role", "implementer", "--base", "gbase"],
                           cwd=repo, capture_output=True, text=True, encoding="utf-8")
        line = g0_line(p.stdout + p.stderr)
        rows.append(("E08 피드백 모드 · G0 미실행(환경 없음) → 지난 빈 diff 보고서로 N/A 표시 안 함",
                     stale_ok and line.startswith("G0 FAIL") and "빈 diff" not in line and "기준" not in line,
                     f"stale={stale_ok} line={line!r}"))
        git(repo, "checkout", "-q", "--", ".")

        # E09 (AGY r1 F06): 옵션 모양 기준(--base=--cached)이 금지 경로 수정을 빈 diff 통과로 숨기지 않는다
        reset(repo)
        write(repo, "config/policy.toml", "limit = 999\n")
        p = subprocess.run([sys.executable, "harness/check_protected_paths.py", "--base=--cached", "--role", "implementer"],
                           cwd=repo, capture_output=True, text=True, encoding="utf-8")
        rp = repo / "reports" / "g0_report.json"
        leaked = json.loads(rp.read_text(encoding="utf-8")).get("passed") if rp.exists() else None
        rp.unlink(missing_ok=True)
        rows.append(("E09 --base=--cached + 금지 경로 수정 → 종료 2 '기준 커밋을 찾을 수 없다', 통과 보고서 없음",
                     p.returncode == 2 and "기준 커밋" in p.stderr and leaked is not True,
                     f"rc={p.returncode} passed={leaked} {p.stderr.strip()[:60]}"))

        # E10 (AGY r1 F07): 잠금 면제 역할(test_author)의 빈 diff 는 '잠금만 검사' 라고 쓰지 않는다
        reset(repo)
        rc, d, err = g0_raw_role(repo, "test_author")
        rows.append(("E10 test_author 빈 diff → lock_checked=false, '잠금 검사만 했다' 문구 없음",
                     rc == 0 and d.get("empty_diff") is True and d.get("lock_checked") is False
                     and "잠금 검사만 했다" not in err and "빈 diff" in err,
                     f"rc={rc} lock_checked={d.get('lock_checked')} {err.strip()[:70]}"))
        rc, d, err = g0_raw(repo)
        rows.append(("E11 implementer 빈 diff → lock_checked=true", d.get("lock_checked") is True, f"{d.get('lock_checked')}"))

        # E12 (r2 M7): 없는 기준 이름도 종료 2 (옵션 모양만이 아니다)
        p = subprocess.run([sys.executable, "harness/check_protected_paths.py", "--base", "no-such-ref-h197", "--role",
                            "implementer"], cwd=repo, capture_output=True, text=True, encoding="utf-8")
        rows.append(("E12 없는 기준 이름 → 종료 2 '기준 커밋을 찾을 수 없다'",
                     p.returncode == 2 and "기준 커밋" in p.stderr, f"rc={p.returncode} {p.stderr.strip()[:60]}"))

        # E13 (r2 M6): run_gates 에서도 잠금 면제 역할의 빈 diff 는 '잠금만 검사' 가 아니라 '역할 면제'
        git(repo, "checkout", "-q", "gbase", "--", "config/gates.toml")
        git(repo, "clean", "-qfdx", "-e", "harness", "-e", "adapters")
        git(repo, "reset", "-q", "--hard", "gbase")
        p = subprocess.run([sys.executable, "harness/run_gates.py", "--role", "test_author", "--base", "gbase"],
                           cwd=repo, capture_output=True, text=True, encoding="utf-8")
        line = g0_line(p.stdout + p.stderr)
        rows.append(("E13 run_gates test_author 빈 diff → G0 줄에 '역할 면제', '잠금만 검사' 없음",
                     "빈 diff" in line and "역할 면제" in line and "잠금만 검사" not in line, f"line={line!r}"))
    finally:
        shutil.rmtree(repo, ignore_errors=True)

    all_good = True
    for name, good, detail in rows:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}{('  — ' + detail) if detail else ''}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
