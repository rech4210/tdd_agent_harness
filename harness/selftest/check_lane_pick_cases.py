"""하네스 자기 검사: lane.py pick · 작업 큐 파서 (WO-H145 L9).

계약: scripts/lane.py pick, scripts/lane_queue.py (비공개 도구 — 공개본에는 없으므로 SKIP).
정본: dev/SPEC-h145-l9-lane-pick.md §9 (v1.3).
사례: P01 ~ P24
고정값: 임시 디렉터리에 bare 원격 + 시드 저장소 + 공유 clone(agent-harness) 과 그 worktree(agent-harness-lane-<id>).
        lane.py · lane_queue.py 는 원본 경로로 실행. 원격 훅은 실행 권한 + 호출 횟수 기록.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
TOOL = ROOT / "scripts" / "lane.py"
QUEUE_MOD = ROOT / "scripts" / "lane_queue.py"

QUEUE_HEAD = "| ID | 상태 | 의존 | 쓰는 파일 | 적합 계열 | 명세 앵커 |\n|:---|:---|:---|:---|:---|:---|\n"
CLAIMS_TOP = (
    "# lane 일감 선점 기록\n\nHD-85 · HD-88.\n\n"
    "| 일감 | lane · 리드 | WO | 브랜치 | 집은 시각 | 상태 | 사용 턴 |\n"
    "|:---|:---|:---|:---|:---|:---|:---|\n"
)
BASE_ROW = "| Z9 옛 일감 | agy3 · AGY | WO-H140 | lane-agy3/h140-z9 | 2026-11-07 10:00 | 병합 abc1234 | 리드 agy/gemini-3.8-flash-high 1* · 생략: fixture |\n"
PRESET = '[assign]\nimplementer = "agy"\nadversary = "{adv}"\n'

UNSET = "env -u GIT_DIR -u GIT_QUARANTINE_PATH -u GIT_OBJECT_DIRECTORY -u GIT_ALTERNATE_OBJECT_DIRECTORIES"
# 첫 호출: main 을 refs/heads/compete 로 옮기고 거절. 이후: 수락. 호출마다 calls 에 한 줄.
RACE_ONCE_HOOK = """#!/bin/sh
cat >/dev/null
d="$(pwd)"
echo call >> "$d/calls"
if [ ! -f "$d/raced" ]; then
  touch "$d/raced"
  {unset} git update-ref refs/heads/main refs/heads/compete
  echo "simulated race" >&2
  exit 1
fi
exit 0
"""
ALWAYS_REJECT_HOOK = """#!/bin/sh
cat >/dev/null
echo call >> "$(pwd)/calls"
echo rejected >&2
exit 1
"""
# 호출 때 lane worktree 의 HEAD · status 를 기록하고 수락 (P17)
OBSERVE_HOOK = """#!/bin/sh
cat >/dev/null
d="$(pwd)"
echo call >> "$d/calls"
{unset} git -C "{lane}" rev-parse HEAD > "$d/obs_head"
{unset} git -C "{lane}" status --porcelain > "$d/obs_status"
exit 0
"""


def sh(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return sh(cwd, "git", *args)


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def queue(*rows: str) -> str:
    return "# PLAN test\n\n## 8. 할 일\n\n" + QUEUE_HEAD + "".join(r + "\n" for r in rows) + "\n## 9. 끝\n"


def claim_row(item: str, lane: str, leader: str, wo: int, state: str) -> str:
    # 종료 행도 공식 원장 계약에 맞는 입력으로 만든다. 실제 사용량이 아닌 합성 fixture다.
    turns = "리드 agy/gemini-3.8-flash-high 1* · 생략: fixture" if state.startswith("병합") or state == "반납" else ""
    return f"| {item} | {lane} · {leader} | WO-H{wo} | lane-{lane}/h{wo}-x | 2026-11-07 11:00 | {state} | {turns} |\n"


def set_user(r: Path) -> None:
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@example.invalid")


def load(path: Path, name: str):
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    if not spec or not spec.loader:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclass 가 모듈을 찾을 수 있게
    spec.loader.exec_module(mod)
    return mod


class Env:
    def __init__(self, base: Path, name: str, plan: str, claims_extra: str = "", claims_base: str = BASE_ROW,
                 extra: dict[str, str] | None = None, lanes: tuple[str, ...] = ("claude9",),
                 presets: bool = True) -> None:
        self.dir = base / name
        self.dir.mkdir(parents=True)
        self.bare = self.dir / "origin.git"
        git(self.dir, "init", "-q", "--bare", "-b", "main", str(self.bare))
        self.seed = self.dir / "seed"
        self.seed.mkdir()
        git(self.seed, "init", "-q", "-b", "main")
        set_user(self.seed)
        s = self.seed
        write(s, "README.md", "fixture\n")
        for rel in ("dev/RULES.md", "dev/START-HERE.md", "dev/DECISIONS.md"):
            write(s, rel, f"# {rel}\n")
        write(s, "dev/LANE-CLAIMS.md", CLAIMS_TOP + claims_base + claims_extra)
        write(s, "dev/PLAN-test-20261107.md", plan)
        write(s, "dev/PLAN-old-done.md", "# 완료 보관\n")
        if presets:
            write(s, "templates/roles/claude-lead/preset.toml", PRESET.format(adv="codex"))
            write(s, "templates/roles/codex-lead/preset.toml", PRESET.format(adv="claude"))
            write(s, "templates/roles/agy-lead/preset.toml", PRESET.format(adv="codex"))
        for rel, text in (extra or {}).items():
            write(s, rel, text)
        git(s, "add", "-A")
        git(s, "commit", "-qm", "init")
        git(s, "remote", "add", "origin", str(self.bare))
        git(s, "push", "-q", "origin", "main")
        self.shared = self.dir / "agent-harness"
        git(self.dir, "clone", "-q", str(self.bare), str(self.shared))
        set_user(self.shared)
        self.lanes: dict[str, Path] = {}
        for lane in lanes:
            self.add_lane(lane)

    def add_lane(self, lane: str) -> Path:
        p = self.dir / f"agent-harness-lane-{lane}"
        git(self.shared, "worktree", "add", "-q", str(p), "-b", f"lane-{lane}/h100-init", "origin/main")
        self.lanes[lane] = p
        return p

    def seed_commit(self, files: dict[str, str], msg: str = "seed change") -> None:
        git(self.seed, "pull", "-q", "--rebase", "origin", "main")
        for rel, text in files.items():
            write(self.seed, rel, text)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-qm", msg)
        git(self.seed, "push", "-q", "origin", "main")

    def hook(self, text: str) -> None:
        h = self.bare / "hooks" / "pre-receive"
        write(self.bare, "hooks/pre-receive", text)
        h.chmod(h.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def calls(self) -> int:
        c = self.bare / "calls"
        return len(c.read_text().splitlines()) if c.is_file() else 0

    def origin_head(self) -> str:
        return git(self.bare, "rev-parse", "main").stdout.strip()

    def origin_claims(self) -> str:
        return git(self.bare, "show", "main:dev/LANE-CLAIMS.md").stdout

    def last_claim(self) -> list[str]:
        """원격 main 마지막 커밋이 LANE-CLAIMS 에 더한 줄들."""
        d = git(self.bare, "show", "--format=", "-U0", "main", "--", "dev/LANE-CLAIMS.md").stdout
        return [l[1:] for l in d.splitlines() if l.startswith("+") and not l.startswith("+++")]

    def pick(self, lane: str, *extra: str, cwd_lane: str | None = None) -> subprocess.CompletedProcess[str]:
        cwd = self.lanes[cwd_lane or lane]
        return sh(cwd, PY, str(TOOL), "--root", str(cwd), "pick", lane, *extra)


def snapshot(lane: Path) -> tuple:
    return (
        git(lane, "rev-parse", "HEAD").stdout.strip(),
        git(lane, "branch", "--show-current").stdout.strip(),
        git(lane, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads").stdout,
        git(lane, "status", "--porcelain").stdout,
    )


def branch(r: Path) -> str:
    return git(r, "branch", "--show-current").stdout.strip()


def claim_id(rows: list[str]) -> str | None:
    if len(rows) != 1:
        return None
    cells = [c.strip() for c in rows[0].strip().strip("|").split("|")]
    return cells[0] if cells else None


def main() -> int:
    if not TOOL.is_file():
        print("SKIP scripts/lane.py 없음(하네스 개발 저장소 전용)")
        return 0

    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, bool(good), detail.replace("\n", " | ")[:500]))

    def out(p: subprocess.CompletedProcess[str]) -> str:
        return f"rc={p.returncode} stdout={p.stdout.strip()} stderr={p.stderr.strip()}"

    A1 = "| A1 | pickable | — | `scripts/a.py` | | spec-A1 |"
    B1 = "| B1 | pickable | — | `scripts/b.py` | | spec-B1 |"

    base = Path(tempfile.mkdtemp(prefix="lane-pick-"))
    try:
        # P01 정상 선택 · 선점 push · 전환
        e = Env(base, "p01", queue(A1, B1))
        lane = e.lanes["claude9"]
        p = e.pick("claude9")
        show = git(e.bare, "show", "--numstat", "--format=%B", "main").stdout
        added = e.last_claim()
        row_re = re.compile(r"^\| A1 \| claude9 · Claude \| WO-H141 \| lane-claude9/h141-a1 \| \d{4}-\d\d-\d\d \d\d:\d\d \| 진행 \| \|$")
        heads = all(k in p.stdout for k in ("선택 일감: A1", "WO: WO-H141", "선점 push 완료:", "명세 앵커: spec-A1",
                                            "독립 품질 검토자 계열: codex", "읽을 파일 목록:"))
        ok = (p.returncode == 0 and heads
              and len(added) == 1 and bool(row_re.match(added[0]))
              and "1\t0\tdev/LANE-CLAIMS.md" in show and show.count("\t") == 2
              and "WO: WO-H141" in show and "Agent: claude9" in show
              and branch(lane) == "lane-claude9/h141-a1"
              and git(lane, "rev-parse", "HEAD").stdout.strip() == e.origin_head()
              and git(lane, "status", "--porcelain").stdout.strip() == "")
        case("P01 정상: 첫 pickable · 7칸 선점 줄 하나 push · 전환 · 출력 머리 낱말", ok,
             out(p) + f" added={added}")

        # P02 WO 번호 오라클
        variants = [
            ("a", {"dev/WO-H170.md": "# WO-H170\n"}, BASE_ROW, "WO-H171"),
            ("b", {"dev/WO-H150.md": "# x\n"}, BASE_ROW + claim_row("Y1", "agy4", "AGY", 172, "병합 def5678"), "WO-H173"),
            ("c", {"dev/WO-H150.md": "# x\n", "dev/ARCHIVE-INDEX.md": "# 보관\n- WO-H180 보관됨\n"}, BASE_ROW, "WO-H181"),
            ("lower", {"dev/wo-h190.md": "# 소문자\n"}, BASE_ROW, "WO-H191"),
            ("empty", {}, "", "WO-H1"),
        ]
        sub = []
        for tag, extra, cbase, want in variants:
            e = Env(base, f"p02{tag}", queue(A1), claims_base=cbase, extra=extra)
            lane = e.lanes["claude9"]
            if tag == "a":
                git(lane, "switch", "-q", "-c", "junk")
                write(lane, "dev/WO-H999.md", "# 로컬만\n")
                git(lane, "add", "-A")
                git(lane, "commit", "-qm", "local only")
                git(lane, "switch", "-q", "lane-claude9/h100-init")
            p = e.pick("claude9")
            good = p.returncode == 0 and f"WO: {want}\n" in p.stdout + "\n" and f"| {want} |" in e.origin_claims()
            sub.append(f"{tag}:{'ok' if good else out(p)}")
        case("P02 WO 번호: 파일 · 선점 · 보관 · 소문자 파일 각 최대, 모두 빔 → 1, 로컬 H999 무시",
             all(s.endswith(":ok") for s in sub), str(sub))

        # P03 의존
        e = Env(base, "p03", queue(
            "| A1 | pickable | B0 | `scripts/a.py` | | spec-A1 |",
            "| B0 | blocked | — | `scripts/b0.py` | | spec-B0 |",
            "| Z0 | done | — | `scripts/z.py` | | spec-Z0 |",
            "| C1 | pickable | Z0 | `scripts/c.py` | | spec-C1 |",
        ))
        p = e.pick("claude9")
        case("P03 의존: 미해결 의존 A1 건너뜀, done 의존 C1 선점",
             p.returncode == 0 and "선택 일감: C1" in p.stdout and claim_id(e.last_claim()) == "C1", out(p))

        # P04 계열
        e = Env(base, "p04", queue("| A1 | pickable | — | `scripts/a.py` | codex | spec-A1 |", B1),
                lanes=("claude9", "codex9"))
        p1 = e.pick("claude9")
        c1 = claim_id(e.last_claim())
        p2 = e.pick("codex9")
        c2 = claim_id(e.last_claim())
        case("P04 계열: claude9 는 codex 전용 A1 건너뛰고 B1, codex9 는 A1",
             p1.returncode == 0 and c1 == "B1" and p2.returncode == 0 and c2 == "A1", out(p1) + " // " + out(p2))

        # P05 겹침 (glob · 디렉터리, 손으로 쓴 일감 칸)
        e = Env(base, "p05", queue(
            "| X1 | pickable | — | `dev/review/REVIEW-WO-H140-spec-r1.md`, `harness/selftest/x.py` | | spec-X1 |",
            "| A1 | pickable | — | `dev/review/REVIEW-*.md` | | spec-A1 |",
            "| C1 | pickable | — | `harness/` | | spec-C1 |",
            B1,
        ), claims_extra=claim_row("X1 손 작업", "agy3", "AGY", 140, "진행"))
        p = e.pick("claude9")
        case("P05 겹침: 진행 X1 과 glob(A1) · 디렉터리(C1) 겹침 건너뛰고 B1 선점",
             p.returncode == 0 and claim_id(e.last_claim()) == "B1", out(p))

        # P06 선점됨 (대기)
        e = Env(base, "p06", queue(A1, B1), claims_extra=claim_row("A1", "agy3", "AGY", 140, "대기"))
        p = e.pick("claude9")
        case("P06 선점됨: 대기 선점된 A1 건너뛰고 B1 선점",
             p.returncode == 0 and claim_id(e.last_claim()) == "B1", out(p))

        # P07 고를 것 없음 · 무변경
        e = Env(base, "p07", queue(
            "| A1 | blocked | — | `scripts/a.py` | | spec-A1 |",
            "| B1 | pickable | C1 | `scripts/b.py` | | spec-B1 |",
            "| D1 | pickable | — | `scripts/d.py` | agy | spec-D1 |",
            "| E1 | pickable | — | `scripts/e.py` | | spec-E1 |",
            "| F1 | pickable | — | `scripts/*.py` | | spec-F1 |",
        ), claims_extra=claim_row("E1", "agy3", "AGY", 140, "진행"))
        lane = e.lanes["claude9"]
        before, ob = snapshot(lane), e.origin_head()
        p = e.pick("claude9")
        lines = {l.split(":", 1)[0].strip("- ").strip(): l for l in p.stdout.splitlines() if l.startswith("- ")}
        ok = (p.returncode == 0 and "고를 일감 없음" in p.stdout
              and "상태" in lines.get("A1", "") and "의존" in lines.get("B1", "") and "C1" in lines.get("B1", "")
              and "계열" in lines.get("D1", "") and "선점됨" in lines.get("E1", "")
              and "겹침" in lines.get("F1", "") and "E1" in lines.get("F1", "")
              and snapshot(lane) == before and e.origin_head() == ob)
        case("P07 고를 것 없음: 종료 0 · 후보별 이유 · HEAD/브랜치/refs/status · 원격 무변경", ok, out(p))

        # P08 --item · --keyword
        e = Env(base, "p08", queue(A1, B1, "| C1 | pickable | — | `scripts/b.py` | | spec-C1 |"),
                lanes=("claude9", "claude8"))
        p1 = e.pick("claude9", "--item", "B1", "--keyword", "custom-kw")
        c1 = claim_id(e.last_claim())
        l8 = e.lanes["claude8"]
        before, ob = snapshot(l8), e.origin_head()
        p2 = e.pick("claude8", "--item", "C1")
        mid = snapshot(l8)
        p3 = e.pick("claude8", "--item", "ZZ")
        ok = (p1.returncode == 0 and c1 == "B1" and branch(e.lanes["claude9"]) == "lane-claude9/h141-custom-kw"
              and p2.returncode == 0 and "고를 일감 없음" in p2.stdout and "겹침" in p2.stdout
              and mid == before and e.origin_head() == ob
              and p3.returncode == 1 and "큐에 없는 일감" in p3.stderr and snapshot(l8) == before)
        case("P08 --item: 지정 B1 · --keyword 반영 / 겹치는 C1 고르지 않음 · 무변경 / 큐에 없는 ID 종료 1",
             ok, out(p1) + " // " + out(p2) + " // " + out(p3))

        def make_compete(env: Env, row: str) -> str:
            git(env.seed, "pull", "-q", "--rebase", "origin", "main")
            write(env.seed, "dev/LANE-CLAIMS.md", CLAIMS_TOP + BASE_ROW + row)
            git(env.seed, "commit", "-qam", "compete claim")
            git(env.seed, "push", "-q", "origin", "HEAD:refs/heads/compete")
            sha = git(env.seed, "rev-parse", "HEAD").stdout.strip()
            git(env.seed, "reset", "-q", "--hard", "HEAD~1")
            return sha

        # P09 push 경쟁: 같은 ID · 같은 번호 경쟁 → 재시도 B1 · H142, 훅 2회
        e = Env(base, "p09", queue(A1, B1))
        compete = make_compete(e, claim_row("A1", "agy7", "AGY", 141, "진행"))
        e.hook(RACE_ONCE_HOOK.replace("{unset}", UNSET))
        p = e.pick("claude9")
        parent = git(e.bare, "rev-parse", "main~1").stdout.strip()
        claims = e.origin_claims()
        ok = (p.returncode == 0 and "선택 일감: B1" in p.stdout and "WO: WO-H142" in p.stdout
              and e.calls() == 2 and parent == compete
              and "| A1 | agy7 · AGY | WO-H141 |" in claims and "| B1 | claude9 · Claude | WO-H142 |" in claims
              and claims.count("| A1 |") == 1
              and branch(e.lanes["claude9"]) == "lane-claude9/h142-b1")
        case("P09 push 경쟁: 거절 뒤 재선택 B1 · 다음 번호 H142 · 훅 정확히 2회 · 부모 = 경쟁 커밋",
             ok, out(p) + f" calls={e.calls()}")

        # P10 늘 거절
        e = Env(base, "p10", queue(A1, B1))
        e.hook(ALWAYS_REJECT_HOOK)
        lane = e.lanes["claude9"]
        before, ob = snapshot(lane), e.origin_head()
        p = e.pick("claude9")
        case("P10 push 두 번 거절: 종료 1 · '선점 push 거절' · 훅 정확히 2회 · 무변경",
             p.returncode == 1 and "선점 push 거절" in p.stderr and e.calls() == 2
             and snapshot(lane) == before and e.origin_head() == ob, out(p) + f" calls={e.calls()}")

        # P11 사전 검사 거부
        sub = []

        def expect_reject(tag: str, env: Env, word: str, *args: str, cwd_lane: str | None = None, lane_id: str = "claude9") -> None:
            ob = env.origin_head()
            p = env.pick(lane_id, *args, cwd_lane=cwd_lane)
            good = p.returncode == 1 and word in p.stderr and env.origin_head() == ob
            sub.append(tag if good else f"{tag}:{out(p)}")

        e = Env(base, "p11a", queue(A1), claims_extra=claim_row("Q1", "claude9", "Claude", 140, "진행"))
        expect_reject("own", e, "진행 중인 일감이 있음")
        e = Env(base, "p11b", queue(A1))
        write(e.lanes["claude9"], "dirty.txt", "x\n")
        expect_reject("dirty", e, "미커밋 변경이 존재함")
        expect_reject("name", e, "worktree 디렉터리가 아님", cwd_lane="claude9", lane_id="claude8")
        e = Env(base, "p11c", "# PLAN test\n\n표 없음\n")
        expect_reject("noq", e, "작업 큐 표 없음")
        e = Env(base, "p11d", queue(A1))
        git(e.lanes["claude9"], "remote", "remove", "origin")
        p = e.pick("claude9")
        sub.append("noorigin" if p.returncode == 1 and "원격 origin 없음" in p.stderr else "noorigin:" + out(p))
        e = Env(base, "p11e", queue(A1))
        git(e.lanes["claude9"], "remote", "set-url", "origin", str(e.dir / "nope.git"))
        p = e.pick("claude9")
        sub.append("fetch" if p.returncode == 1 and "fetch 실패" in p.stderr else "fetch:" + out(p))
        e = Env(base, "p11f", queue(A1))
        e.seed_commit({"dev/PLAN-test-20261107.md": "> **종료 · 대체됨 (2026-11-07).**\n" + queue(A1)})
        expect_reject("plan0", e, "현행 계획")
        e = Env(base, "p11g", queue(A1), extra={"dev/PLAN-other-20261107.md": queue(B1)})
        expect_reject("plan2", e, "현행 계획")
        e = Env(base, "p11h", queue(A1))
        expect_reject("badkw", e, "키워드 형식 오류", "--keyword", "Bad_KW")
        e2 = sh(e.lanes["claude9"], PY, str(TOOL), "--root", str(e.lanes["claude9"]), "pick", "claude0")
        sub.append("badid" if e2.returncode == 1 and "lane-id 형식 오류" in e2.stderr else "badid:" + out(e2))
        case("P11 사전 검사 거부 10종: 자기 선점 · 미커밋 · 이름 · 큐 없음 · origin 없음 · fetch · 계획 0/2 · keyword · lane-id",
             sub == ["own", "dirty", "name", "noq", "noorigin", "fetch", "plan0", "plan2", "badkw", "badid"], str(sub))

        # P19 필수 조회 실패: 원격 main 에 LANE-CLAIMS 없음
        e = Env(base, "p19", queue(A1))
        git(e.seed, "pull", "-q", "--rebase", "origin", "main")
        git(e.seed, "rm", "-q", "dev/LANE-CLAIMS.md")
        git(e.seed, "commit", "-qm", "drop claims")
        git(e.seed, "push", "-q", "origin", "main")
        lane = e.lanes["claude9"]
        before, ob = snapshot(lane), e.origin_head()
        p = e.pick("claude9")
        case("P19 필수 조회 실패: 원격 main 에 LANE-CLAIMS 없음 → 종료 1 '조회 실패' · 원격 · 무변경",
             p.returncode == 1 and "조회 실패" in p.stderr and e.origin_head() == ob and snapshot(lane) == before, out(p))

        # P21 브랜치 존재: push 전 / push 중
        sub = []
        e = Env(base, "p21a", queue(A1))
        git(e.seed, "push", "-q", "origin", "main:refs/heads/lane-claude9/h141-a1")
        lane = e.lanes["claude9"]
        before, ob = snapshot(lane), e.origin_head()
        p = e.pick("claude9")
        sub.append("pre" if p.returncode == 1 and "브랜치가 이미 존재함" in p.stderr and "부분 완료" not in p.stderr
                   and e.origin_head() == ob and snapshot(lane) == before else "pre:" + out(p))
        e = Env(base, "p21b", queue(A1))
        e.hook("#!/bin/sh\ncat >/dev/null\necho call >> \"$(pwd)/calls\"\n"
               f"{UNSET} git update-ref refs/heads/lane-claude9/h141-a1 refs/heads/main\nexit 0\n")
        p = e.pick("claude9")
        sub.append("post" if p.returncode == 1 and "부분 완료" in p.stderr and "선점 커밋:" in p.stderr
                   and claim_id(e.last_claim()) == "A1" else "post:" + out(p))
        case("P21 브랜치 존재: 원격에 미리 있으면 push 전 종료 1 · 무변경 / push 중 생기면 '부분 완료' 종료 1",
             sub == ["pre", "post"], str(sub))

        # P24 병합 선점 건너뛰기 (PK1, H158 재현)
        S2_row = "| S2 | pickable | — | `scripts/s2.py` | | spec-S2 |"
        S3_row = "| S3 | pickable | — | `scripts/s3.py` | | spec-S3 |"
        R1_row = "| R1 | pickable | — | `scripts/r1.py` | | spec-R1 |"
        # 1) S2가 병합된 상태에서 S2 건너뛰고 S3 선택
        e = Env(base, "p24_merge", queue(S2_row, S3_row),
                claims_extra=claim_row("S2", "agy5", "AGY", 155, "병합 9f795d9"))
        p = e.pick("claude9")
        p24_pick_ok = (p.returncode == 0 and claim_id(e.last_claim()) == "S3"
                       and "선택 일감: S3" in p.stdout)

        # 2) --item S2 명시 시 "고를 일감 없음" 및 "- S2: 병합됨" 출력 (새 env 로 분리하여 자기 선점 방지)
        e_item = Env(base, "p24_item", queue(S2_row, S3_row),
                     claims_extra=claim_row("S2", "agy5", "AGY", 155, "병합 9f795d9"))
        p_item = e_item.pick("claude9", "--item", "S2")
        p24_item_ok = (p_item.returncode == 0 and "고를 일감 없음" in p_item.stdout
                       and "- S2: 병합됨" in p_item.stdout)

        # 3) 반납 상태 행은 병합이 아니므로 정상 선택 가능
        e_ret = Env(base, "p24_ret", queue(R1_row),
                    claims_extra=claim_row("R1", "agy4", "AGY", 150, "반납"))
        p_ret = e_ret.pick("claude9")
        p24_ret_ok = (p_ret.returncode == 0 and claim_id(e_ret.last_claim()) == "R1"
                      and "선택 일감: R1" in p_ret.stdout)

        # 4) lane_queue.merged_ids 파서 단위
        p24_parser_ok = False
        mod = load(QUEUE_MOD, "lane_queue_under_test")
        if mod is not None and hasattr(mod, "merged_ids"):
            claims_sample = (
                CLAIMS_TOP
                + claim_row("M1", "agy1", "AGY", 101, "병합 1234567")
                + claim_row("M2", "agy2", "AGY", 102, "병합 abcdef1")
                + claim_row("M3", "agy3", "AGY", 103, "반납")
                + claim_row("M4", "agy4", "AGY", 104, "진행")
                + claim_row("M5", "agy5", "AGY", 105, "대기")
                + claim_row("M6", "agy6", "AGY", 106, "병합")  # 해시 없는 병합은 공식 계약상 거부
            )
            m_set = mod.merged_ids(claims_sample)
            p24_parser_ok = (m_set == {"M1", "M2"})

        case("P24 병합 선점 건너뛰기: 병합 행 일감 S2 건너뛰고 S3 선택 · --item S2 '병합됨' · 반납 행 R1 선점 · merged_ids 단위",
             p24_pick_ok and p24_item_ok and p24_ret_ok and p24_parser_ok,
             f"pick={p24_pick_ok} item={p24_item_ok} ret={p24_ret_ok} parser={p24_parser_ok} | out={out(p)} | item_out={out(p_item)}")

    finally:
        shutil.rmtree(base, ignore_errors=True)

    failed = [name for name, good, _ in results if not good]
    for name, good, detail in results:
        print(f"[{'OK' if good else 'FAIL'}] {name}")
        if not good and detail:
            print(f"       {detail}")
    print(f"\n결과: {len(results) - len(failed)}/{len(results)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
