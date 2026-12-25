"""하네스 자기 검사: 마지막 lane 전체 selftest · 잠금 · green 기록 (VF2, HD-103).

계약: scripts/lane_green.py 머리말 (비공개 도구 — 공개본에는 없으므로 SKIP).
사례: G01 ~ G12. 실제 러너 대신 임시 저장소에 커밋한 가짜 `harness/selftest_runner.py` 를 돌린다.
"""

from __future__ import annotations

import time
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MOD = ROOT / "scripts" / "lane_green.py"
HEAD = ("# 원장\n\n| 일감 | lane · 리드 | WO | 브랜치 | 집은 시각 | 상태 | 사용 턴 |\n"
        "|:---|:---|:---|:---|:---|:---|:---|\n")
GREEN_RUNNER = "import sys\nprint('[1/1] check_a ... OK (0.1s)')\nprint('DONE 1/1 (FAIL 0, TIMEOUT 0, ENV 0) 0.1s')\n"
RED_RUNNER = ("import sys\nprint('[1/2] check_a ... OK (0.1s)')\nprint('[2/2] check_x ... FAIL(1) (0.2s)')\n"
              "print('DONE 1/2 (FAIL 1, TIMEOUT 0, ENV 0) 0.3s')\nsys.exit(1)\n")


def row(job, lane, wo, state):
    turns = "" if state in ("진행", "대기") else "리드 agy/m 3"
    return f"| {job} | {lane} · AGY | WO-H{wo} | lane-{lane}/h{wo}-x | 2026-11-11 10:00 | {state} | {turns} |\n"


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def commit(r: Path, files: dict[str, str], msg: str) -> str:
    for rel, text in files.items():
        p = r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", msg)
    git(r, "push", "-q", "origin", "main")
    git(r, "fetch", "-q", "origin")
    return git(r, "rev-parse", "HEAD").stdout.strip()


def env(base: Path, name: str, claims: str, runner: str | None) -> Path:
    d = base / name
    d.mkdir()
    git(d, "init", "-q", "--bare", "-b", "main", str(d / "origin.git"))
    r = d / "agent-harness"
    git(d, "clone", "-q", str(d / "origin.git"), str(r))
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@example.invalid")
    git(r, "checkout", "-q", "-b", "main")
    files = {"dev/LANE-CLAIMS.md": claims}
    if runner is not None:
        files["harness/selftest_runner.py"] = runner
    commit(r, files, "seed\n\nWO: WO-H1")
    return r


def lock_free(m, cdir) -> bool:
    lk, _ = m.acquire_lock(cdir, "probe")
    if lk is None:
        return False
    lk.release()
    return True


def quiet(fn, *a):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(*a)
    return rc, out.getvalue() + err.getvalue()


def main() -> int:
    if not MOD.is_file():
        print("SKIP: lane_green.py 없음 (공개본)")
        return 0
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("lane_green_t", MOD)
    m = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(m)  # type: ignore[union-attr]
    passed = total = 0

    def case(name, cond, detail=""):
        nonlocal passed, total
        total += 1
        passed += bool(cond)
        print(f"[{'OK' if cond else 'FAIL'}] {name}" + ("" if cond else f"\n    {str(detail)[-700:]}"))

    text = HEAD + row("A", "agy1", 1, "병합 abc1234") + row("B", "agy2", 2, "진행") + row("C", "agy1", 3, "진행")
    case("G01 다른 lane 의 진행 선점만 셈(자기 · 병합 제외)", m.other_open_claims(text, "agy1") == ["agy2 WO-H2"],
         m.other_open_claims(text, "agy1"))

    base = Path(tempfile.mkdtemp(prefix="lane_green_"))
    try:
        closed = HEAD + row("A", "agy1", 1, "병합 abc1234")
        r = env(base, "g", closed, GREEN_RUNNER)
        cdir = m.common_dir(r)
        head = git(r, "rev-parse", "origin/main").stdout.strip()
        rc, out = quiet(m.full_check, r, "agy1")
        recs = m.read_records(cdir)
        case("G02 마지막 lane · 러너 green → green 기록(head) 1줄, 잠금 해제, 임시 worktree 정리",
             rc == 0 and len(recs) == 1 and recs[0]["result"] == "green" and recs[0]["head"] == head
             and lock_free(m, cdir) and git(r, "worktree", "list").stdout.count("\n") == 1, out + str(recs))

        rc, out = quiet(m.full_check, r, "agy2")
        case("G03 같은 head 이미 green → 건너뜀(새 기록 없음)", rc == 0 and "이미 green" in out
             and len(m.read_records(cdir)) == 1, out)

        commit(r, {"x.txt": "1\n"}, "next\n\nWO: WO-H8")
        held = base / "held.flag"
        holder = subprocess.Popen([sys.executable, "-c", (
            "import sys, time; from pathlib import Path; sys.path.insert(0, sys.argv[1]);"
            "import lane_green as g; lk, _ = g.acquire_lock(Path(sys.argv[2]), 'agy9');"
            "Path(sys.argv[3]).write_text('ok' if lk else 'no'); time.sleep(120)"),
            str(ROOT / "scripts"), str(cdir), str(held)])
        for _ in range(100):
            if held.exists():
                break
            time.sleep(0.1)
        rc, out = quiet(m.full_check, r, "agy1")
        case("G04 다른 프로세스가 OS 잠금을 쥠 → 건너뜀(기록 그대로)",
             held.read_text() == "ok" and rc == 0 and "다른 전체 실행 중" in out and len(m.read_records(cdir)) == 1, out)

        holder.kill()
        holder.wait()
        rc, out = quiet(m.full_check, r, "agy1")
        case("G05 잠금 쥔 프로세스가 죽으면 OS 가 해제 → 다음 실행이 잡고 green 기록(오래된 잠금 탈취 없음)",
             rc == 0 and len(m.read_records(cdir)) == 2 and "green" in out, out)

        green_head = git(r, "rev-parse", "origin/main").stdout.strip()
        commit(r, {"harness/selftest_runner.py": RED_RUNNER}, "break\n\nAgent: agy3\nWO: WO-H9")
        rc, out = quiet(m.full_check, r, "agy1")
        last = m.read_records(cdir)[-1]
        case("G06 red → 기록에 실패 사례 · 마지막 green 이후 병합 WO, 종료 1, 마지막 green 보존",
             rc == 1 and last["result"] == "red" and last["failed"] == ["check_x"]
             and last["merged_since_green"] == ["WO-H9"]
             and m.last_green(m.read_records(cdir))["head"] == green_head, out + str(last))

        r2 = env(base, "g7", HEAD + row("A", "agy1", 1, "병합 abc1234") + row("B", "agy2", 2, "진행"), GREEN_RUNNER)
        rc, out = quiet(m.after_finish, r2, "agy1")
        case("G07 finish 뒤: 다른 진행 선점 있음 → 실행 안 함(기록 없음)",
             "다른 진행 선점 있음" in out and not m.read_records(m.common_dir(r2)), out)

        r3 = env(base, "g8", closed, None)
        rc, out = quiet(m.after_finish, r3, "agy1")
        case("G08 러너 없음 → 경고 · 기록 없음 · 잠금 해제 (finish 는 성공)",
             "러너 없음" in out and not m.read_records(m.common_dir(r3))
             and lock_free(m, m.common_dir(r3)), out)
        # G09 손상 기록: null 줄 · 개행 없이 끊긴 꼬리 → 무시하고 새 기록은 독립 줄로 읽힘
        rec_f = cdir / m.RECORD_NAME
        with rec_f.open("a", encoding="utf-8", newline="\n") as h:
            h.write("null\n[1]\n{\"head\":")
        n_before = len(m.read_records(cdir))
        m.append_record(cdir, {"time": "t", "head": "f" * 40, "result": "green", "owner": "x", "summary": "s"})
        recs9 = m.read_records(cdir)
        case("G09 손상 줄(null · 배열 · 끊긴 꼬리) 제외, 끊긴 꼬리 뒤 새 기록도 읽힘",
             len(recs9) == n_before + 1 and recs9[-1]["head"] == "f" * 40, str(recs9[-2:]))

        # G10 원장 읽기 실패 → 실행 안 함
        r4 = env(base, "g10", closed, GREEN_RUNNER)
        git(r4, "rm", "-q", "dev/LANE-CLAIMS.md")
        git(r4, "commit", "-q", "-m", "drop claims")
        git(r4, "push", "-q", "origin", "main")
        rc, out = quiet(m.after_finish, r4, "agy1")
        case("G10 origin/main 원장을 못 읽음 → '다른 진행 없음' 으로 보지 않고 생략",
             "원장을 읽지 못해" in out and not m.read_records(m.common_dir(r4)), out)

        # G12 러너가 자기 worktree 를 잠가도(locked) 등록까지 제거 (r2 R2-01)
        r5 = env(base, "g12", closed, "import subprocess\nsubprocess.run(['git','worktree','lock','--reason','t','.'])\n"
                 "print('DONE 1/1 (FAIL 0, TIMEOUT 0, ENV 0) 0.1s')\n")
        rc, out = quiet(m.full_check, r5, "agy1")
        wl = git(r5, "worktree", "list", "--porcelain").stdout
        case("G12 잠긴 임시 worktree 도 등록까지 제거(남으면 경고)", rc == 0 and wl.count("worktree ") == 1
             and "locked" not in wl, out + wl)

        # G13 ENV 상세 줄이 출력과 green 기록 모두에 전달된다 (WO-H238 R2)
        env_runner = (
            "print('[1/1] check_flaky ... ENV (0.2s, 최초 FAIL(2))')\n"
            "print('DONE 1/1 (FAIL 0, TIMEOUT 0, ENV 1) 0.2s')\n"
            "print('ENV  check_flaky: 최초 FAIL(2) — FIRST-FAIL-OUTPUT')\n"
        )
        r6 = env(base, "g13", closed, env_runner)
        rc13, out13 = quiet(m.full_check, r6, "agy1")
        recs13 = m.read_records(m.common_dir(r6))
        last13 = recs13[-1] if recs13 else {}
        case("G13 ENV 상세 줄(파일 이름 · 최초 실패 요약)이 출력과 green 기록 모두에 남음",
             rc13 == 0 and last13.get("result") == "green"
             and "check_flaky" in out13 and "FIRST-FAIL-OUTPUT" in out13
             and "check_flaky" in last13.get("summary", "") and "FIRST-FAIL-OUTPUT" in last13.get("summary", ""),
             out13 + str(last13))

        # G11 --skip-full 공백 → finish 가 닫기 전에 거부
        p = subprocess.run([sys.executable, str(ROOT / "scripts" / "lane.py"), "--root", str(r4), "finish", "agy1",
                            "--skip-full", "   ", "--turns", "리드 agy/m 1"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        case("G11 --skip-full 이유 공백 → 거부", p.returncode != 0 and "이유가 필요" in p.stderr, p.stdout + p.stderr)
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print(f"\n결과: {passed}/{total} 통과")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
