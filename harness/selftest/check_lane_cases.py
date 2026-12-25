"""하네스 자기 검사: lane 관리 스크립트 동작 스모크 (WO-H119 K4 · WO-H190 축소).

계약: scripts/lane.py (비공개 도구 — 공개본에는 없으므로 SKIP). 정본: dev/SPEC-h119-k4-lane-helper.md.
사례: start 정상 · 거부, list 읽기 전용, check-name, next 정상 · 거부. 규칙 ack 는 HD-120 으로 폐지.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
TOOL = ROOT / "scripts" / "lane.py"
CLAIMS = "dev/LANE-CLAIMS.md"

CLAIMS_HEAD = """# lane 일감 선점 기록

HD-85 · HD-88.

| 일감 | lane · 리드 | WO | 브랜치 | 집은 시각 | 상태 |
|:---|:---|:---|:---|:---|:---|
| F3 | A · AGY | WO-H116 | lane-a/h116-f3 | 2026-11-06 | 진행 |
| K5 | agy2 · AGY | WO-H117 | lane-agy2/h117-k5 | 2026-11-06 | 병합 ef7e42d |
"""


def sh(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return sh(cwd, "git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args)


def tool(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return sh(cwd, PY, str(TOOL), "--root", str(cwd), *args)


def hash_dir(dir_path: Path) -> dict[str, str]:
    table: dict[str, str] = {}
    for root, dirs, files in os.walk(dir_path):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            p = Path(root) / f
            rel = p.relative_to(dir_path).as_posix()
            try:
                table[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
            except Exception:
                pass
    return table


def make_repo(base: Path, name: str) -> Path:
    r = base / name
    r.mkdir(parents=True, exist_ok=True)
    git(r, "init", "-q", "-b", "main")
    (r / "README.md").write_text("test repo\n", encoding="utf-8")
    dev_dir = r / "dev"
    dev_dir.mkdir(parents=True, exist_ok=True)
    for n in ("RULES.md", "START-HERE.md", "DECISIONS.md"):
        (dev_dir / n).write_text("# x\n", encoding="utf-8")
    (r / CLAIMS).write_text(CLAIMS_HEAD, encoding="utf-8", newline="\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "init")
    return r


def main() -> int:
    if not TOOL.is_file():
        print("SKIP scripts/lane.py 없음(하네스 개발 저장소 전용)")
        return 0

    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, bool(good), detail.replace("\n", " | ")[:300]))

    def out(p: subprocess.CompletedProcess[str]) -> str:
        return f"rc={p.returncode} stdout={p.stdout.strip()} stderr={p.stderr.strip()}"

    base = Path(tempfile.mkdtemp(prefix="lane-test-"))
    try:
        r = make_repo(base, "r_main")
        wt = r.parent / "agent-harness-lane-agy9"

        # L01: start 정상 — worktree · 브랜치 · 초안 행 · 읽을 목록 (ack 파일은 만들지 않는다)
        p = tool(r, "start", "agy9", "WO-H200", "test-k4")
        branch = git(wt, "branch", "--show-current").stdout.strip()
        case("L01 start 정상: worktree · 브랜치 · 초안 행 · 읽을 목록",
             p.returncode == 0 and wt.is_dir() and branch == "lane-agy9/h200-test-k4"
             and "| test-k4 | agy9 · AGY | WO-H200 | lane-agy9/h200-test-k4 |" in p.stdout
             and "dev/RULES.md" in p.stdout, out(p))

        # L02: start 형식 · 중복 거부 (lane-id · WO · worktree · 브랜치 · 원장 브랜치)
        (r.parent / "agent-harness-lane-codex3").mkdir(exist_ok=True)
        git(r, "branch", "lane-claude2/h203-dup-branch")
        bad = [
            tool(r, "start", "agy0", "WO-H201", "bad-id"),
            tool(r, "start", "codex2", "H201", "bad-wo"),
            tool(r, "start", "codex3", "WO-H202", "dup-wt"),
            tool(r, "start", "claude2", "WO-H203", "dup-branch"),
            tool(r, "start", "agy2", "WO-H117", "k5"),
        ]
        case("L02 start 형식 오류 · worktree/브랜치/원장 중복 거부", all(x.returncode != 0 for x in bad), " // ".join(out(x) for x in bad))

        # L03: list 읽기 전용 + 앞/뒤 · 병합 · 원장 상태 + 작업 큐 요약 자리
        git(wt, "commit", "--allow-empty", "-m", "unmerged work")
        before = hash_dir(r)
        pl = tool(r, "list")
        case("L03 list 읽기 전용, 앞/뒤 · 병합 표기, 작업 큐 요약",
             pl.returncode == 0 and before == hash_dir(r) and "+1/-0 | 미병합" in pl.stdout
             and "+0/-0 | 병합" in pl.stdout and "## 작업 큐 요약" in pl.stdout, out(pl))

        # L04: check-name 통과 · 거부 · 중복
        ok = [tool(r, "check-name", n) for n in ("lane-agy1/h117-k5", "agent-harness-lane-agy1", "agy1")]
        no = [tool(r, "check-name", n) for n in ("lane-a/h117-k5", "invalid_name!!", "lane-claude2/h203-dup-branch")]
        case("L04 check-name 규격 통과 · 잘못된 이름과 기존 브랜치 거부",
             all(x.returncode == 0 for x in ok) and all(x.returncode != 0 for x in no), " // ".join(out(x) for x in ok + no))

        # L05: next — 인자 오류 · lane 불일치 · dirty · 진행 선점 잔존 거부, 정상 전환
        r2 = make_repo(base, "repo_next")
        tool(r2, "start", "agy1", "WO-H101", "init-task")
        wt2 = base / "agent-harness-lane-agy1"
        def nx(lane: str, wo: str, kw: str) -> subprocess.CompletedProcess[str]:
            return sh(wt2, PY, str(TOOL), "next", lane, wo, kw)
        rej = [nx("bad_lane", "WO-H102", "t"), nx("agy1", "H102", "t"), nx("agy1", "WO-H102", "BAD_KW"), nx("agy2", "WO-H102", "t")]
        (wt2 / "dirty.txt").write_text("x\n", encoding="utf-8")
        rej.append(nx("agy1", "WO-H102", "t"))
        (wt2 / "dirty.txt").unlink()
        claims2 = r2 / CLAIMS
        orig = claims2.read_text(encoding="utf-8")
        claims2.write_text(orig + "| t | agy1 · AGY | WO-H101 | lane-agy1/h101-init-task | 2026-11-07 | 진행 |\n", encoding="utf-8")
        git(r2, "add", "-A"); git(r2, "commit", "-qm", "active claim")
        rej.append(nx("agy1", "WO-H102", "t"))
        claims2.write_text(orig + "| t | agy1 · AGY | WO-H101 | lane-agy1/h101-init-task | 2026-11-07 | 병합 1234567 |\n", encoding="utf-8")
        git(r2, "add", "-A"); git(r2, "commit", "-qm", "closed claim")
        pn = nx("agy1", "WO-H102", "next-task")
        cur = git(wt2, "branch", "--show-current").stdout.strip()
        case("L05 next 거부(인자 · lane 불일치 · dirty · 진행 선점) 후 정상 전환",
             all(x.returncode != 0 for x in rej) and pn.returncode == 0 and cur == "lane-agy1/h102-next-task"
             and "선점 초안 행" in pn.stdout, " // ".join(out(x) for x in rej) + out(pn))

        # L06: list 작업 큐 요약 — 표와 진행 선점 일치
        (r2 / "dev" / "PLAN-harness-reinforcement-20261105.md").write_text(
            "# Current Plan\n\n## 8. 작업 큐\n\n"
            "| ID | 상태 | 의존 | 쓰는 파일 | 적합 계열 | 명세 앵커 |\n"
            "|:---|:---|:---|:---|:---|:---|\n"
            "| Q1 | pickable | — | `scripts/a.py` | codex, agy | 앵커 Q1 |\n"
            "| Q2 | blocked | Q1 | `scripts/b.py` | claude | 앵커 Q2 |\n", encoding="utf-8")
        claims2.write_text(orig + "| Q1 | agy1 · AGY | WO-H106 | lane-agy1/h106-q1 | 2026-11-11 | 진행 |\n", encoding="utf-8")
        pq = tool(r2, "list")
        case("L06 list 작업 큐 요약(상태 집계 · pickable · 진행 선점)",
             pq.returncode == 0 and "pickable 1 · blocked 1" in pq.stdout and "Q1 (codex, agy)" in pq.stdout
             and "Q1 (agy1 · AGY)" in pq.stdout, out(pq))

    finally:
        shutil.rmtree(base, ignore_errors=True)

    failed = [name for name, good, detail in results if not good]
    for name, good, detail in results:
        status = "OK" if good else "FAIL"
        print(f"[{status}] {name}")
        if not good and detail:
            print(f"       {detail}")

    total = len(results)
    pass_cnt = total - len(failed)
    print(f"\n결과: {pass_cnt}/{total} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
