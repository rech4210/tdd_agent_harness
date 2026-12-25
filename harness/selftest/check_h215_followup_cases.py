"""WO-H215 Red 사례 — C6 새 슬라이스 면제의 판정 검사 · 일감 ID 시점 · 원인별 사유 · 성능, 문서 (dev/WO-H215.md).

E1 (R1) 새 슬라이스 S 의 판정에도 이 슬라이스 종료와 같은 C1 산출물 · C2 · C3 검사
E2 (R2) S 의 일감 ID 는 판정 시점 slices.toml 과 HEAD 가 같아야 함
E3 (R3) 면제 못 받은 이유를 원인별 문구로
E4 (R4) 새 파일 20 개 vs 2000 개 · S 판정 있음 → git 호출 수 동일 (시간 단언 없음)
E5 (R5 · R6) docs/harness-sync.md 신뢰 경계(`가려도`) · 업그레이드 뒤 판정 비교(G0 제외 `--only`)

원칙: CLI · 원장 · 종료 코드 · 출력 문구만 본다. 막힘 사례는 같은 상황의 통과 가드와 짝을 둔다.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_kpi_cases import PY  # noqa: E402
from check_step_cases import T4, codes, git, put, step, verdict  # noqa: E402
from check_h200_close_evidence_cases import msg, usage  # noqa: E402
from check_h214_close_ledger_cases import PRE, SLICES2, TS, c6_ign, fresh, news, patch_run, v60  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
NONE = "자기 판정 기록 없음"


def slices_wo(files: list[str], wo: str | None = None, tests: list[str] | None = None) -> str:
    import json
    return SLICES2 + ('\n[slice.WO-60]\ntitle = "n"\n' + (f'wo = "{wo}"\n' if wo else "")
                      + "files = " + json.dumps(files) + "\ntests = " + json.dumps(tests or []) + "\n")


def c6x(p: Path, sha: str, changes: dict[str, str], extra=None, after: dict[str, str] | None = None,
        pre_step=None, pre: list[dict] | None = None) -> tuple[int, dict, str, float]:
    """sha 에서 WO-51 판정 → changes 커밋(= T_S 후보 h) → after 커밋 → 원장(extra(h)) → pre_step(p) → close 검사 (걸린 초 포함)."""
    git(p, "reset", "-q", "--hard", sha)
    for rel, text in changes.items():
        fp = p / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(text, encoding="utf-8", newline="\n")
    git(p, "add", "-A")
    git(p, "commit", "-qm", "after verdict")
    h = git(p, "rev-parse", "HEAD")
    if after:
        for rel, text in after.items():
            fp = p / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(text, encoding="utf-8", newline="\n")
        git(p, "add", "-A")
        git(p, "commit", "-qm", "after ns verdict")
    put(p, (PRE if pre is None else pre) + [usage(1), verdict(T4, sha)] + (list(extra(h)) if extra else []))
    if pre_step:
        pre_step(p)
    t0 = time.monotonic()
    rc, d, out = step(p, "--check", "close")
    return rc, d, out, time.monotonic() - t0


def lock60(wo: str = "WO-60") -> dict:
    return {"ts": TS(40), "kind": "test_lock", "wo": wo}


def part60(h: str, only: list[str], m: int, passed: bool = True, wo: str = "WO-60", **over: object) -> dict:
    """S(WO-60) 의 --only 부분 실행 (합성 판정 구성)."""
    e = verdict(TS(m), h, passed=passed, wo=wo, slice="WO-60", only=list(only), purpose="self_check",
                gates={g: passed for g in only}, run_file=f"reports/runs/p60-{m}-{'_'.join(only)}.json")
    e.update(over)
    return e


def blocked(rc: int, d: dict, path: str, reason: str | None) -> bool:
    m = msg(d, "C6")
    return (rc == 1 and "C6" in codes(d) and path in m and not any(path in x for x in c6_ign(d))
            and (reason is None or reason in m))


def passed_ign(rc: int, d: dict, *paths: str) -> bool:
    ig = c6_ign(d)
    return rc == 0 and "C6" not in codes(d) and all(any(w in x for x in ig) for w in paths)


def show(rc: int, d: dict) -> str:
    return f"{rc} {msg(d, 'C6')[-300:]} ign={c6_ign(d)[:4]}"


CH = {"config/slices.toml": news(["src/n.py"], ["tests/test_n.py"]), "src/n.py": "n = 1\n",
      "tests/test_n.py": "def test_n(): pass\n"}


# --------------------------------------------------------------------------- E1 · R1 판정 검사
def g_e1(case, base: Path) -> None:
    p, impl, _ = fresh(base, "e1")
    rc, d, _, _ = c6x(p, impl, CH, lambda h: [v60(h)])
    ok = passed_ign(rc, d, "src/n.py")
    case("E1-00 [가드] WO-60 단일 판정(산출물 · 사례 실패 0 · G0 0) → 통과", ok, show(rc, d))

    def gone(q: Path) -> None:
        (q / "reports" / "runs" / "v60.json").unlink()

    rc, d, _, _ = c6x(p, impl, CH, lambda h: [v60(h)], pre_step=gone)
    case("E1-01 (R1 C1) WO-60 판정의 산출물(reports/runs/v60.json) 없음 → C6 · `판정 검사 실패`",
         ok and blocked(rc, d, "src/n.py", "판정 검사 실패"), show(rc, d))

    def tamper(q: Path) -> None:
        patch_run(q, "reports/runs/v60.json", lambda doc: doc["evidence"].update({"exit_code": 1}))

    rc, d, _, _ = c6x(p, impl, CH, lambda h: [v60(h)], pre_step=tamper)
    case("E1-02 (R1 C1) WO-60 판정 산출물의 exit_code ≠ 0 → C6 · `판정 검사 실패`",
         ok and blocked(rc, d, "src/n.py", "판정 검사 실패"), show(rc, d))
    for cid, over, what in (("E1-03", {"failed_cases": 1}, "failed_cases 1 (C2)"),
                            ("E1-04", {"g0_violations": 2}, "g0_violations 2 (C3)"),
                            ("E1-05", {"review_required": ["src/n.py"]}, "review_required 남음 (C3)")):
        rc, d, _, _ = c6x(p, impl, CH, lambda h, o=over: [v60(h, **o)])
        case(f"{cid} (R1) WO-60 판정에 {what} → C6 · `판정 검사 실패`",
             ok and blocked(rc, d, "src/n.py", "판정 검사 실패"), show(rc, d))

    comp_ok = lambda h: [lock60(), part60(h, ["G6"], 41), part60(h, ["G1", "G2"], 42)]  # noqa: E731
    rc, d, _, _ = c6x(p, impl, CH, comp_ok)
    cok = passed_ign(rc, d, "src/n.py")
    case("E1-06 [가드] (R1) WO-60 합성 판정(잠금 + --only G6 · --only G1,G2 통과) → 통과", cok, show(rc, d))
    rc, d, _, _ = c6x(p, impl, CH, lambda h: [lock60(), part60(h, ["G6"], 41, failed_cases=1),
                                              part60(h, ["G1", "G2"], 42)])
    case("E1-07 (R1 C2 합) WO-60 합성 판정 구성 실행 하나에 failed_cases 1 → C6 · `판정 검사 실패`",
         cok and blocked(rc, d, "src/n.py", "판정 검사 실패"), show(rc, d))

    def gone_part(q: Path) -> None:
        (q / "reports" / "runs" / "p60-41-G6.json").unlink()

    rc, d, _, _ = c6x(p, impl, CH, comp_ok, pre_step=gone_part)
    case("E1-08 (R1 C1 합성) WO-60 합성 구성 실행 하나의 산출물 없음 → C6 · `판정 검사 실패`",
         cok and blocked(rc, d, "src/n.py", "판정 검사 실패"), show(rc, d))


# --------------------------------------------------------------------------- E2 · R2 일감 ID 시점
def g_e2(case, base: Path) -> None:
    p, impl, _ = fresh(base, "e2")
    body = {"src/n.py": "n = 1\n"}
    rc, d, _, _ = c6x(p, impl, {"config/slices.toml": slices_wo(["src/n.py"], "WO-70"), **body},
                      lambda h: [v60(h, wo="WO-70")])
    ok = passed_ign(rc, d, "src/n.py")
    case("E2-01 [가드] (R2) 판정 시점 · HEAD 모두 WO-60 wo = WO-70, 판정 실행 wo WO-70 → 통과", ok, show(rc, d))
    rc, d, _, _ = c6x(p, impl, {"config/slices.toml": slices_wo(["src/n.py"]), **body},
                      lambda h: [v60(h, wo="WO-70")],
                      after={"config/slices.toml": slices_wo(["src/n.py"], "WO-70")})
    case("E2-02 (R2) 판정 시점 WO-60 에 wo 없음(= WO-60) · HEAD 에서 wo = WO-70 으로 바꾸고 WO-70 판정 → C6 · `판정 시점 일감 ID 다름`",
         ok and blocked(rc, d, "src/n.py", "판정 시점 일감 ID 다름"), show(rc, d))
    rc, d, _, _ = c6x(p, impl, {"config/slices.toml": slices_wo(["src/n.py"], "WO-71"), **body},
                      lambda h: [v60(h, wo="WO-70")],
                      after={"config/slices.toml": slices_wo(["src/n.py"], "WO-70")})
    case("E2-03 (R2) 판정 시점 wo WO-71 · HEAD wo WO-70 → C6 · `판정 시점 일감 ID 다름`",
         ok and blocked(rc, d, "src/n.py", "판정 시점 일감 ID 다름"), show(rc, d))


# --------------------------------------------------------------------------- E3 · R3 원인별 사유
def g_e3(case, base: Path) -> None:
    p, impl, _ = fresh(base, "e3")

    def only(rc: int, d: dict, path: str, reason: str) -> bool:
        m = msg(d, "C6")
        return blocked(rc, d, path, reason) and (reason == NONE or NONE not in m) and "새 슬라이스 WO-60: " in m

    rc, d, _, _ = c6x(p, impl, CH)
    case("E3-01 (R3 ①) WO-60 판정 · 부분 실행 모두 없음 → `자기 판정 기록 없음`", only(rc, d, "src/n.py", NONE), show(rc, d))
    # 원장의 잠금은 모두 WO-51 것(wo 있음) — wo 없는 옛 잠금이 있으면 모든 일감의 잠금으로 세므로 PRE 의 LOCK 을 바꾼다
    pre51 = [PRE[0], PRE[1], PRE[2], {**PRE[3], "wo": "WO-51"}]
    rc, d, _, _ = c6x(p, impl, CH, lambda h: [part60(h, ["G6"], 41), part60(h, ["G1", "G2"], 42)], pre=pre51)
    case("E3-02 (R3 ②) WO-60 부분 실행은 게이트 전체를 덮지만 WO-60 잠금 기록 없음(잠금은 WO-51 것뿐) → `잠금(test_lock) 기록 없음`",
         only(rc, d, "src/n.py", "잠금(test_lock) 기록 없음"), show(rc, d))
    rc, d, _, _ = c6x(p, impl, CH, lambda h: [lock60(), part60(h, ["G6"], 41)])
    case("E3-03 (R3 ③) WO-60 잠금 + --only G6 만 → `필수 게이트를 다 덮지 못함`",
         only(rc, d, "src/n.py", "필수 게이트를 다 덮지 못함"), show(rc, d))
    rc, d, _, _ = c6x(p, impl, CH, lambda h: [v60(h, passed=False)])
    case("E3-04 (R3 ④) WO-60 마지막 판정 실패 → `마지막 판정이 통과 아님`",
         only(rc, d, "src/n.py", "마지막 판정이 통과 아님"), show(rc, d))
    rc, d, _, _ = c6x(p, impl, CH, lambda h: [v60("0" * 40)])
    case("E3-05 (R3 ⑥) WO-60 판정 target_sha 가 저장소에 없음 → `판정 커밋 없음`",
         only(rc, d, "src/n.py", "판정 커밋 없음"), show(rc, d))
    rc, d, _, _ = c6x(p, impl, {"src/n.py": "n = 1\n"}, lambda h: [v60(h)],
                      after={"config/slices.toml": news(["src/n.py"])})
    case("E3-06 (R3 ⑦) WO-60 판정 커밋의 slices.toml 에 WO-60 없음 → `선언 없음`",
         only(rc, d, "src/n.py", "선언 없음"), show(rc, d))
    rc, d, _, _ = c6x(p, impl, {"config/slices.toml": news(["src/n.py"]), "src/n.py": "n = 1\n", "src/q.py": "q = 1\n"},
                      lambda h: [v60(h)], after={"config/slices.toml": news(["src/n.py", "src/q.py"])})
    case("E3-07 (R3 ⑨) src/q.py 가 판정 시점 WO-60 범위 밖(HEAD 에서 범위에 넣음) → src/q.py 만 `범위 밖` · src/n.py 는 통과 목록",
         only(rc, d, "src/q.py", "범위 밖") and any("src/n.py" in x for x in c6_ign(d)), show(rc, d))
    rc, d, _, _ = c6x(p, impl, CH, lambda h: [v60(h)], after={"src/n.py": "n = 99\n"})
    case("E3-08 (R3 ⑩) WO-60 판정 뒤 src/n.py 내용 바뀜 → `판정 뒤 내용 바뀜`",
         only(rc, d, "src/n.py", "판정 뒤 내용 바뀜"), show(rc, d))


def c6x_git_count(p: Path, sha: str, changes: dict[str, str], extra=None,
                  after: dict[str, str] | None = None, pre_step=None,
                  pre: list[dict] | None = None) -> tuple[int, dict, str, float, int]:
    """c6x 와 동일하되 `step.py --check close` 실행 동안의 실제 git 프로세스 호출 수를 GIT_TRACE2_EVENT 로 센다."""
    import json
    git(p, "reset", "-q", "--hard", sha)
    for rel, text in changes.items():
        fp = p / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(text, encoding="utf-8", newline="\n")
    git(p, "add", "-A")
    git(p, "commit", "-qm", "after verdict")
    h = git(p, "rev-parse", "HEAD")
    if after:
        for rel, text in after.items():
            fp = p / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(text, encoding="utf-8", newline="\n")
        git(p, "add", "-A")
        git(p, "commit", "-qm", "after ns verdict")
    put(p, (PRE if pre is None else pre) + [usage(1), verdict(T4, sha)] + (list(extra(h)) if extra else []))
    if pre_step:
        pre_step(p)
    trace_dir = Path(tempfile.mkdtemp(prefix="h215-git-trace-"))
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_TRACE2")}
    env["GIT_TRACE2_EVENT"] = str(trace_dir)
    try:
        t0 = time.monotonic()
        r = subprocess.run(
            [PY, "harness/step.py", "--slice", "WO-51", "--json", "--check", "close"],
            cwd=p,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        dt = time.monotonic() - t0
        git_calls = sum(1 for x in trace_dir.iterdir() if x.is_file())
    finally:
        shutil.rmtree(trace_dir, ignore_errors=True)
    try:
        doc = json.loads(r.stdout)
    except Exception:  # noqa: BLE001
        doc = {}
    return r.returncode, doc, (r.stdout + r.stderr)[-300:], dt, git_calls


# --------------------------------------------------------------------------- E4 · R4 성능(호출 수)
def g_e4(case, base: Path) -> None:
    p, impl, _ = fresh(base, "e4")

    def gen(n: int) -> dict[str, str]:
        c = {"config/slices.toml": news(["src/gen"])}
        c.update({f"src/gen/f{i:04d}.py": f"v = {i}\n" for i in range(n)})
        return c

    rc0, d0, _, small, g0 = c6x_git_count(p, impl, gen(20), lambda h: [v60(h)])
    ch = gen(2000)
    rc, d, out, secs, g2000 = c6x_git_count(p, impl, ch, lambda h: [v60(h)])
    # 파일마다 git 을 부르면 2000 개에서 호출 수가 파일 수에 비례해 늘어난다. 트리 한 번 비교면 20 개와 2000 개가 같다.
    case("E4-01 (R4) 새 파일 20 개 vs 2000 개 · WO-60 판정 있음 → 통과 · git 호출 수 동일 (시간은 참고만)",
         rc0 == 0 and rc == 0 and "C6" not in codes(d) and g0 > 0 and g2000 == g0,
         f"{rc0}/{rc} git={g0} vs {g2000} (20개 {small:.1f}s · 2000개 {secs:.1f}s) {msg(d, 'C6')[-120:]}")
    rc, d, out, secs, g_chg = c6x_git_count(p, impl, ch, lambda h: [v60(h)], after={"src/gen/f1999.py": "v = -1\n"})
    case("E4-02 (R4) 같은 상황에서 판정 뒤 파일 하나(f1999) 바뀜 → 그 파일만 C6 (`판정 뒤 내용 바뀜`) · git 호출 수 동일",
         blocked(rc, d, "src/gen/f1999.py", "판정 뒤 내용 바뀜") and "f1998" not in msg(d, "C6")
         and g_chg > 0 and g_chg == g0,
         f"{rc} git={g_chg} (기준 {g0}) {secs:.1f}s {msg(d, 'C6')[-160:]}")


# --------------------------------------------------------------------------- E5 · R5 · R6 문서
def g_e5(case, base: Path) -> None:
    f = REPO / "docs" / "harness-sync.md"
    text = f.read_text(encoding="utf-8") if f.is_file() else ""
    m = re.search(r"^## 2\..*?(?=^## 3\.)", text, re.S | re.M)
    sec2 = m.group(0) if m else ""
    rg = [ln for ln in sec2.splitlines() if ln.strip().startswith("python") and "run_gates.py" in ln]
    case("E5-02 (R6) 2절 받기 명령의 run_gates.py 줄은 모두 `--only`(G0 제외)",
         bool(rg) and all("--only" in ln for ln in rg) and not any(re.search(r"--only\s+\S*\bG0\b", ln) for ln in rg), str(rg))


GROUPS = [("E1", g_e1), ("E2", g_e2), ("E3", g_e3), ("E4", g_e4), ("E5", g_e5)]


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: object, detail: str = "") -> None:
        results.append((name, bool(good), str(detail)[:300]))

    base = Path(tempfile.mkdtemp(prefix="h215-"))
    try:
        for gname, fn in GROUPS:
            try:
                fn(case, base)
            except Exception:  # noqa: BLE001
                case(f"{gname}-CRASH 그룹이 예외로 중단됨", False, traceback.format_exc()[-300:])
    finally:
        shutil.rmtree(base, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    for name, good, detail in results:
        print(("PASS " if good else "FAIL ") + name + ("" if good else f"  :: {detail}"))
    print(f"{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
