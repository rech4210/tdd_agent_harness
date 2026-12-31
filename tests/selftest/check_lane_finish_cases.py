"""하네스 자기 검사: lane.py finish — 병합된 일감의 선점 닫기 (HD-111).

계약: scripts/lane_finish.py 머리말 (비공개 도구 — 공개본에는 없으므로 SKIP).
사례: F01 ~ F09
고정값: 임시 디렉터리에 bare 원격 + 공유 clone(agent-harness) 과 lane worktree(agent-harness-lane-agy9).
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
TOOL = ROOT / "scripts" / "lane.py"
MOD = ROOT / "scripts" / "lane_finish.py"

CLAIMS = (
    "# lane 일감 선점 기록\n\n"
    "| 일감 | lane · 리드 | WO | 브랜치 | 집은 시각 | 상태 | 사용 턴 |\n"
    "|:---|:---|:---|:---|:---|:---|:---|\n"
    "| Z9 옛 일감 | agy3 · AGY | WO-H140 | lane-agy3/h140-z9 | 2026-11-07 10:00 | 병합 abc1234 | |\n"
    "| F1 시험 | agy9 · AGY | WO-H201 | lane-agy9/h201-x | 2026-11-11 09:00 | 진행 | |\n"
)
TURNS = "리드 agy/gemini-test 12"


def sh(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return sh(cwd, "git", *args)


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def user(r: Path) -> None:
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@example.invalid")


def env(base: Path, name: str) -> tuple[Path, Path, Path]:
    """(origin, main clone, lane worktree). lane 브랜치에 커밋 1개, 아직 병합 전."""
    d = base / name
    d.mkdir()
    origin = d / "origin.git"
    git(d, "init", "--bare", "-b", "main", str(origin))
    main = d / "agent-harness"
    git(d, "clone", str(origin), str(main))
    user(main)
    git(main, "checkout", "-b", "main")
    write(main, "dev/LANE-CLAIMS.md", CLAIMS)
    write(main, "dev/WO-H201.md", "# WO-H201 — 시험\n\n- lane: agy9\n")
    git(main, "add", "-A")
    git(main, "commit", "-m", "seed")
    git(main, "push", "origin", "main")
    lane = d / "agent-harness-lane-agy9"
    git(main, "worktree", "add", "-b", "lane-agy9/h201-x", str(lane), "main")
    write(lane, "work.txt", "done\n")
    git(lane, "add", "-A")
    git(lane, "commit", "-m", "work")
    git(lane, "push", "origin", "lane-agy9/h201-x")
    return origin, main, lane


def merge(main: Path, ff: bool = False) -> str:
    git(main, "fetch", "origin")
    git(main, "merge", "--ff-only" if ff else "--no-ff", "-m", "merge lane", "origin/lane-agy9/h201-x")
    git(main, "push", "origin", "main")
    return git(main, "rev-parse", "HEAD").stdout.strip()


def finish(lane: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return sh(lane, PY, str(TOOL), "--root", str(lane), "finish", "agy9", *extra)


def origin_file(origin: Path, rel: str) -> str:
    return git(origin, "show", f"main:{rel}").stdout


def main() -> int:
    if not TOOL.is_file() or not MOD.is_file():
        print("SKIP: lane.py / lane_finish.py 없음 (공개본)")
        return 0
    passed = total = 0

    def case(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed, total
        total += 1
        passed += bool(cond)
        print(f"[{'OK' if cond else 'FAIL'}] {name}" + ("" if cond else f"\n    {detail[-600:]}"))

    base = Path(tempfile.mkdtemp(prefix="lane_finish_"))
    try:
        # F02 병합 전 → 거부
        origin, main_r, lane = env(base, "f02")
        p = finish(lane, "--turns", TURNS)
        case("F02 병합 전 브랜치 → 거부", p.returncode != 0, p.stdout + p.stderr)

        # F01 dry-run: 계산만, origin 불변
        m = merge(main_r)
        before = git(origin, "rev-parse", "main").stdout.strip()
        p = finish(lane, "--turns", TURNS, "--dry-run")
        after = git(origin, "rev-parse", "main").stdout.strip()
        case("F01 dry-run → 병합 해시 · 소요 출력, origin 불변",
             p.returncode == 0 and m[:7] in p.stdout and "소요:" in p.stdout and before == after,
             p.stdout + p.stderr)

        # F05 잘못된 --turns → 거부
        p = finish(lane, "--turns", " 앞공백")
        case("F05 사용 턴 형식 오류 → 거부", p.returncode != 0 and "형식 오류" in p.stderr, p.stdout + p.stderr)

        # F09 --turns 없고 원장도 없음 → 거부(넘기라는 안내)
        p = finish(lane)
        case("F09 사용 턴 계산 불가 → --turns 안내와 함께 거부",
             p.returncode != 0 and "--turns" in p.stderr, p.stdout + p.stderr)

        # F03 정상 닫기 (no-ff 병합): 원장 · WO 자동 기록 · 작업 트리 불변
        write(lane, "reports/events.jsonl",
              json.dumps({"kind": "human_wait_start", "wo": "WO-H201"}) + "\n"
              + json.dumps({"kind": "human_wait_start", "wo": "WO-H999"}) + "\n")
        lane_head = git(lane, "rev-parse", "HEAD").stdout.strip()
        p = finish(lane, "--turns", TURNS)
        claims = origin_file(origin, "dev/LANE-CLAIMS.md")
        wo = origin_file(origin, "dev/WO-H201.md")
        row_ok = f"| F1 시험 | agy9 · AGY | WO-H201 | lane-agy9/h201-x | 2026-11-11 09:00 | 병합 {m[:7]} | {TURNS} |" in claims
        other_ok = "| 병합 abc1234 | |" in claims
        wo_ok = ("## 자동 기록 (lane.py finish)" in wo and "사람 대기: 1회" in wo and f"병합: {m[:7]}" in wo)
        msg = git(origin, "log", "-1", "--format=%B", "main").stdout
        tree_ok = git(lane, "rev-parse", "HEAD").stdout.strip() == lane_head
        case("F03 정상 닫기 → 원장 행 병합 · 턴, 다른 행 불변, WO 자동 기록(대기 1회), 트레일러, lane 작업 트리 불변",
             p.returncode == 0 and row_ok and other_ok and wo_ok and "WO: WO-H201" in msg
             and "Agent: agy9" in msg and tree_ok,
             f"{p.stdout}{p.stderr}\n{claims}\n{wo}\n{msg}")

        # F04 다시 실행 → 진행 행 없음
        p = finish(lane, "--turns", TURNS)
        case("F04 이미 닫힌 일감 다시 실행 → 거부", p.returncode != 0 and "진행" in p.stderr, p.stdout + p.stderr)

        # F06 fast-forward 병합 → 병합 해시 = 브랜치 끝
        origin, main_r, lane = env(base, "f06")
        tip = git(lane, "rev-parse", "HEAD").stdout.strip()
        merge(main_r, ff=True)
        p = finish(lane, "--turns", TURNS, "--dry-run")
        case("F06 fast-forward 병합 → 병합 해시 = 브랜치 끝", p.returncode == 0 and f"병합: {tip[:7]}" in p.stdout,
             p.stdout + p.stderr)

        # F07 다른 lane 의 worktree 에서 실행 → 거부
        p = sh(lane, PY, str(TOOL), "--root", str(lane), "finish", "agy8", "--turns", TURNS)
        case("F07 lane-id 와 worktree 불일치 → 거부", p.returncode != 0 and "worktree" in p.stderr, p.stdout + p.stderr)

        # F08 자동 기록 절 교체 — 두 번 붙여도 하나, 뒤 절 보존
        spec = importlib.util.spec_from_file_location("lane_finish_t", MOD)
        mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        once = mod.with_auto_block("# WO\n\n## 결과\n\n본문\n", mod.auto_block([("소요", "1분")]))
        twice = mod.with_auto_block(once + "\n## 뒤 절\n\n유지\n", mod.auto_block([("소요", "2분")]))
        case("F08 자동 기록 절 재실행 → 한 개로 교체 · 다른 절 보존",
             twice.count("## 자동 기록") == 1 and "2분" in twice and "1분" not in twice
             and "## 결과" in twice and "## 뒤 절" in twice, twice)
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print(f"\n결과: {passed}/{total} 통과")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
