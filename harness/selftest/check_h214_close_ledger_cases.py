"""WO-H214 묶음 B 종료 · 원장 Red 사례 (HW-16 · 13 · 3 · 14 · 4 · 6 · 10, dev/WO-H214.md B1 ~ B10).

B1 C9 생존 변이 H9  — gate_run `mutation_survived`(옛 기록은 run_file 의 G6 mutation), 판정 뒤 H9 wait_end 가 없으면 막음
B2 합성 판정        — 같은 target_sha 의 `--only` 통과 실행들이 gates.toml 의 게이트 전체를 덮으면 최종 판정
B3 C6 범위          — 다른 슬라이스 · 사람 소유 경로는 막지 않고 evidence.c6_ignored 에 남김
B5 review --head    — 검토 대상 커밋을 전체 sha 로 기록, 못 풀면 종료 2
B6 공용 원장        — 연결된 작업 트리는 주 작업 트리의 reports/events.jsonl 을 읽고 쓴다 (HARNESS_LOCAL_LEDGER=1 이면 자기 것)
B7 기준 태그 재발급 — mark.py base-tag, step 의 현재 기준 태그, 옮김 감지(D6 · C1)
B8 사용량 정정      — mark.py amend-usage (원본 유지 + correction 이 붙은 새 기록)
B9 예비 구현        — step --check delegate --speculative, model_usage.speculative, purpose speculative
B4 · B10 문서       — 문서에 용어가 있는지 (존재만)
B20 C6 소유 시점    — (R5-3) 소유 판단은 target_sha 시점 slices.toml, 이 슬라이스 범위는 두 시점의 합집합
B21 검토 범위       — (R5-4) review --scope tests|impl, 판정 실행의 purpose 는 마지막 tests 검토 + 그 뒤 잠금으로만 정함
B22 잠금의 일감     — (R5-5) check_protected_paths --write-lock --wo, 공용 원장에서 wo 없는 잠금은 옛 원장에서만 셈
B30 C6 새 슬라이스  — (R6-1) 판정 뒤 새로 선언된 슬라이스의 새 파일만 통과, target_sha 의 slices.toml 이 없거나 깨지면 막는 쪽
B31 scope 추론      — (R6-2) 구현자 판정 실행만 impl 추론에 셈, step 안내 명령에 --scope
B32 D5 · C7 scope   — (R6-3) D5 는 tests 검토만, C7 은 판정 뒤 impl 검토만
B33 잠금 --wo 필수  — (R6-4) 작업 트리 2 개 이상 · wo 있는 잠금이 이미 있으면 --wo 없는 --write-lock 은 종료 2
B40 C6 자기 판정    — (R8-1) 새 슬라이스의 새 파일은 그 슬라이스 자신의 통과 판정이 같은 내용으로 포함할 때만 통과
B41 작업 트리 수    — (R7-3) prunable 작업 트리는 세지 않음, 막힘 메시지에 git worktree prune

원칙: 구현 방식을 가정하지 않는다. CLI · 원장 · 종료 코드 · 출력 문구만 본다. 사례마다 예외를 잡아 없는 기능은
사례 실패로 남긴다. 새 동작이 없어서 우연히 통과하는 부정 사례(막힘 · 종료 2)는 '새 동작이 먼저 되는가' 를
함께 요구해 의미 없는 통과를 막는다.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_kpi_cases import PY, events as ledger, make_project, write_events  # noqa: E402
from check_step_cases import (  # noqa: E402
    H3, LOCK, T1, T2, T3, T4, T5, cls, codes, commit, git, put, step, verdict,
)
from check_h200_close_evidence_cases import msg, rev, usage  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
ENV = {k: v for k, v in os.environ.items() if k != "HARNESS_LOCAL_LEDGER"}

GATES_TOML = '[harness]\nadapter = "python"\n\n' + "".join(
    f'[[gate]]\nid = "{g}"\nname = "{g}"\ncmd = ["true"]\n\n' for g in ("G1", "G2", "G6"))
SLICES2 = (
    '[slice.WO-51]\ntitle = "t"\nfiles = ["src/a.py"]\ntests = ["tests/test_a.py"]\n\n'
    '[slice.WO-52]\ntitle = "o"\nfiles = ["src/b.py"]\ntests = ["tests/test_b.py"]\n'
)
LOCKJSON = '{"tests/locked_x.py": "abc"}\n'
PRE = [cls(), rev(T1, "x"), H3, LOCK]
H9S = {"ts": T3, "kind": "human_wait_start", "wo": "WO-51", "stage": "H9"}
H9E = {"ts": T5, "kind": "human_wait_end", "wo": "WO-51", "stage": "H9", "decisions": 1}


def TS(m: int) -> str:
    return f"2026-10-19T04:{m:02d}:00Z"


def fresh(base: Path, name: str) -> tuple[Path, str, str]:
    """사례 저장소: 설정 · 슬라이스 2 개 · 시험 · 잠금 파일이 커밋된 상태. (경로, impl sha, 잠금 앞 커밋 sha)"""
    p = make_project(base, name)
    commit(p, ".gitignore", "reports/runs/\nreports/events.jsonl\n__pycache__/\n", "ignore")
    commit(p, "config/gates.toml", GATES_TOML, "gates")
    nolock = commit(p, "config/slices.toml", SLICES2, "slices")
    for rel, text in (("tests/test_a.py", "def test_a(): pass\n"), ("tests/test_b.py", "def test_b(): pass\n"),
                      ("tests/locked_x.py", "def test_l(): pass\n"), ("src/b.py", "y = 1\n"),
                      ("config/test_lock.json", LOCKJSON)):
        f = p / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8", newline="\n")
    git(p, "add", "-A")
    git(p, "commit", "-qm", "lock")
    impl = commit(p, "src/a.py", "x = 1\n", "impl")
    return p, impl, nolock


def run(p: Path, script: str, *args: str, env: dict | None = None) -> tuple[int, str, str]:
    r = subprocess.run([PY, script, *args], cwd=p, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env if env is not None else ENV)
    return r.returncode, r.stdout, r.stderr


def mk(p: Path, *args: str, env: dict | None = None) -> tuple[int, str, str]:
    return run(p, "harness/mark.py", *args, env=env)


def stepx(p: Path, *a: str, as_json: bool = True, env: dict | None = None) -> tuple[int, dict, str]:
    cmd = ["harness/step.py", "--slice", "WO-51"] + (["--json"] if as_json else []) + list(a)
    rc, out, err = run(p, cmd[0], *cmd[1:], env=env)
    try:
        doc = json.loads(out) if as_json else {}
    except Exception:
        doc = {}
    return rc, doc, (out + err)


def patch_run(p: Path, rel: str, fn) -> None:
    f = p / rel
    doc = json.loads(f.read_text(encoding="utf-8"))
    fn(doc)
    f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8", newline="\n")


def n_events(p: Path, kind: str) -> int:
    return sum(1 for e in ledger(p) if e.get("kind") == kind)


def lv(d: dict) -> dict:
    return (d.get("evidence") or {}).get("last_verdict") or {}


# --------------------------------------------------------------------------- B1
def g_b1(case, base: Path) -> None:
    p, impl, _ = fresh(base, "b1")
    shutil.copytree(REPO / "templates", p / "templates", ignore=shutil.ignore_patterns("__pycache__")) \
        if not (p / "templates").exists() else None

    def close(evs_: list[dict]) -> tuple[int, dict, str]:
        put(p, evs_)
        return step(p, "--check", "close")

    def V(**o: object) -> dict:
        return verdict(T4, impl, **o)

    good = [cls(risk="high"), rev(T1, "x"), H3, LOCK, rev(T3, impl, 0, 2), usage(1)]
    rc, d, out = close(good + [V(mutation_survived=0)])
    case("B01-00 (guard) 생존 0 → 종료 0, C9 없음", rc == 0 and "C9" not in codes(d), out)
    rc, d, out = close(good + [V(mutation_survived=3)])
    m = msg(d, "C9")
    c9_works = rc == 1 and "C9" in codes(d)
    case("B01-01 생존 3 · H9 없음(high) → C9, 메시지에 H9 · 생존 수 3 · 위임 한 줄 / 직접 wait-start·wait-end 명령",
         c9_works and "H9" in m and re.search(r"(?<!\d)3(?!\d)", m) is not None
         and "wait-end H9 --wo WO-51 --decisions 1 --delegated" in m
         and "wait-start H9" in m and "wait-end H9" in m, m or out)
    rc, d, out = close(good + [V(mutation_survived=1), H9S, H9E])
    case("B01-02 H9 wait_end 가 판정 뒤 → C9 없음 · 종료 0 (C9 가 먼저 동작해야 의미 있음)",
         c9_works and rc == 0 and "C9" not in codes(d), out)
    rc, d, out = close(good + [H9S, H9E, V(mutation_survived=1)])
    case("B01-03 H9 기록이 판정 앞 → 여전히 C9", rc == 1 and "C9" in codes(d), out)
    rc, d, out = close(good + [V(mutation_survived=1), {**H9E, "wo": "WO-OTHER"}])
    case("B01-04 다른 WO 의 H9 → 여전히 C9", rc == 1 and "C9" in codes(d), out)
    rc, d, out = close(good + [V(mutation_survived=1), {**H9E, "stage": "H3"}])
    case("B01-05 판정 뒤 H3 wait_end(단계 다름) → 여전히 C9", rc == 1 and "C9" in codes(d), out)
    rc, d, out = close(good + [V(mutation_survived=1), H9S, H9E, verdict(T5, impl, run_file="reports/runs/rerun.json",
                                                                         mutation_survived=1)])
    case("B01-06 H9 뒤 판정 재실행(생존 1) → 그 판정 기록 뒤 H9 없음 → C9", rc == 1 and "C9" in codes(d), out)
    rc, d, out = close(good + [V()])
    case("B01-07 (guard) 칸도 run_file mutation 도 없는 옛 기록 → 막지 않음 (G6 미실행)", rc == 0 and "C9" not in codes(d), out)

    # 옛 기록: 칸 없음 + run_file 의 G6 mutation
    ev = V()
    close(good + [ev])  # put 이 산출물을 만든다

    def g6(surv: int, exc: int) -> None:
        patch_run(p, ev["run_file"], lambda doc: doc.update(gates=[
            {"id": "G6", "name": "변이", "passed": True, "seconds": 1.0, "detail": "x",
             "mutation": {"survived": surv, "excluded": exc, "killed": 9, "no_tests": 0}}]))
    g6(1, 0)
    rc, d, out = step(p, "--check", "close")
    case("B01-08 옛 기록(칸 없음) · run_file G6 mutation survived 1 excluded 0 → C9", rc == 1 and "C9" in codes(d), out)
    g6(1, 1)
    rc, d, out = step(p, "--check", "close")
    case("B01-09 run_file survived 1 excluded 1 (등가 제외) → C9 없음 (C9 동작 전제)",
         c9_works and rc == 0 and "C9" not in codes(d), out)
    g6(3, 1)
    rc, d, out = step(p, "--check", "close")
    case("B01-10 run_file survived 3 excluded 1 → 남은 생존 2 로 C9", rc == 1 and "C9" in codes(d), out)
    # 칸 mutation_survived 는 이미 (survived - excluded) 값 — 0 이면 run_file 이 survived 1 이어도 칸이 우선
    ev0 = V(mutation_survived=0)
    close(good + [ev0])
    patch_run(p, ev0["run_file"], lambda doc: doc.update(gates=[{"id": "G6", "passed": True, "mutation": {"survived": 5, "excluded": 0}}]))
    rc, d, out = step(p, "--check", "close")
    case("B01-11 칸 mutation_survived 0 이 있으면 run_file 의 survived 5 보다 칸 우선 (칸 = survived - excluded)",
         c9_works and rc == 0 and "C9" not in codes(d), out)

    # --closure-draft 의 H9 줄
    def draft(evs_: list[dict]) -> str:
        put(p, evs_)
        r = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--closure-draft"], cwd=p, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=ENV)
        line = next((ln for ln in r.stdout.splitlines() if ln.startswith("| 생존 변이 판정 (H9) |")), "")
        return line
    line = draft(good + [V(mutation_survived=0)])
    case("B01-12 초안 H9 줄: 생존 0 → `없음`", "없음" in line and "미확인" not in line, line)
    line = draft(good + [V(mutation_survived=2)])
    case("B01-13 초안 H9 줄: 생존 2 → `대상 2 (사람 판정 필요)`", "대상 2" in line and "사람 판정 필요" in line, line)
    line = draft(good + [V(mutation_survived=2), H9S, H9E])
    case("B01-14 초안 H9 줄: 생존 2 · H9 기록 있음 → `대상 2 · 판정 기록`", "대상 2" in line and "판정 기록" in line, line)


# --------------------------------------------------------------------------- B2
def g_b2(case, base: Path) -> None:
    p, impl, _ = fresh(base, "b2")
    G6, REST = ["G6"], ["G1", "G2"]

    def comp(t: str, sha: str, only: list[str], passed: bool = True, **over: object) -> dict:
        e = verdict(t, sha, passed=passed, only=list(only), purpose="self_check",
                    gates={g: passed for g in only},
                    run_file=f"reports/runs/{t.replace(':', '')}-{'_'.join(only)}.json")
        e.update(over)
        return e

    def close(evs_: list[dict]) -> tuple[int, dict, str]:
        put(p, evs_)
        return step(p, "--check", "close")

    pre = PRE + [usage(1)]
    a, b = comp(TS(1), impl, G6), comp(TS(2), impl, REST)
    rc, d, out = close(pre + [a, b])
    ok = rc == 0 and "C1" not in codes(d)
    case("B02-01 같은 sha · --only G6 + --only G1,G2 (gates.toml 전체) 통과 → C1 없음 · 종료 0", ok, msg(d, "C1") or out)
    comp_list = lv(d).get("composite")
    case("B02-02 증거 evidence.last_verdict.composite = 두 run_file",
         isinstance(comp_list, list) and set(comp_list) == {a["run_file"], b["run_file"]}, str(lv(d)))

    def blocked(evs_: list[dict], code: str = "C1") -> bool:
        rc_, d_, _ = close(evs_)
        return rc_ == 1 and code in codes(d_)

    rc, d, out = close(pre + [b, a])
    case("B02-03 구성 실행 순서가 반대(나머지 → G6)여도 합성 통과", rc == 0 and "C1" not in codes(d), out)
    rc, d, out = close(pre + [comp(TS(1), impl, ["G1"]), comp(TS(2), impl, ["G2"]), a])
    case("B02-04 게이트별 3 실행(G1 · G2 · G6) 의 합도 합성 → composite 3 개",
         rc == 0 and len(lv(d).get("composite") or []) == 3, str(lv(d)) or out)
    case("B02-05 합이 게이트 하나 모자람(G6 + G1) → C1", ok and blocked(pre + [a, comp(TS(2), impl, ["G1"])]))
    case("B02-06 구성 실행 하나가 실패(나머지 passed=False) → C1", ok and blocked(pre + [a, comp(TS(2), impl, REST, passed=False)]))
    case("B02-07 G6 구성 실행이 실패 → C1", ok and blocked(pre + [comp(TS(1), impl, G6, passed=False), b]))
    case("B02-08 구성 실행에 candidate_digest(커밋 전 작업 트리) → 그 실행 제외 → C1",
         ok and blocked(pre + [comp(TS(1), impl, G6, candidate_digest="sha256:dirty", execution_id="e1"), b]))
    case("B02-09 구성 실행이 마지막 test_lock 앞 → 제외 → C1",
         ok and blocked(pre + [a, {**LOCK, "ts": T5}, b]))
    case("B02-10 구성 실행 purpose speculative → 제외 → C1",
         ok and blocked(pre + [comp(TS(1), impl, G6, purpose="speculative"), b]))
    case("B02-11 구성 실행 role test_author → 제외 → C1", ok and blocked(pre + [comp(TS(1), impl, G6, role="test_author"), b]))
    case("B02-12 구성 실행의 slice 가 다른 슬라이스 → 제외 → C1", ok and blocked(pre + [comp(TS(1), impl, G6, slice="WO-52"), b]))
    case("B02-13 구성 실행의 wo 가 다른 WO → 제외 → C1", ok and blocked(pre + [comp(TS(1), impl, G6, wo="WO-OTHER"), b]))
    case("B02-14 구성 실행 하나의 산출물(run_file) 없음 → C1 (산출물 검사는 구성 실행 모두)", ok and _artifact_gone(p, pre + [a, b], a))
    rc, d, out = close(pre + [a, b])
    patch_run(p, b["run_file"], lambda doc: doc["evidence"].update(target_sha="0" * 40))
    rc, d, out = step(p, "--check", "close")
    case("B02-15 구성 실행 산출물의 target_sha 가 이벤트와 다름 → C1", ok and rc == 1 and "C1" in codes(d), out)
    rc, d, out = close(pre + [a, comp(TS(2), impl, REST, failed_cases=2)])
    case("B02-16 구성 실행 중 failed_cases 2 → C2 (합)", ok and rc == 1 and "C2" in codes(d), out)
    rc, d, out = close(pre + [comp(TS(1), impl, G6, g0_violations=1), b])
    case("B02-17 구성 실행 중 g0_violations 1 → C3", ok and rc == 1 and "C3" in codes(d), out)
    rc, d, out = close(pre + [a, comp(TS(2), impl, REST, review_required=["src/a.py"])])
    case("B02-18 구성 실행 중 review_required 남음 → C3", ok and rc == 1 and "C3" in codes(d), out)
    pre_high = [cls(risk="high"), rev(T1, "x"), H3, LOCK, rev(T3, impl, 0, 2), usage(1)]
    rc, d, out = close(pre_high + [comp(TS(1), impl, G6, mutation_survived=2), b])
    case("B02-19 합성의 G6 구성 실행에 생존 2 · H9 없음(high) → C9 (B1 이 합성 판정에도 적용)", ok and rc == 1 and "C9" in codes(d), out)
    rc, d, out = close(pre_high + [comp(TS(1), impl, G6, mutation_survived=2), b, H9S, H9E])
    case("B02-20 같은 합성 · 판정 뒤 H9 → 종료 0", ok and rc == 0, out)
    # 전체 실행과의 관계: 둘 중 원장에서 더 뒤에 완성된 것
    rc, d, out = close(pre + [verdict(T3, impl, passed=False), a, b])
    case("B02-21 앞 전체 실행 실패 · 뒤에 합성 완성 → 마지막 판정 = 합성 → 종료 0", rc == 0 and "C1" not in codes(d), out)
    rc, d, out = close(pre + [a, b, verdict(T5, impl, passed=False)])
    case("B02-22 (guard) 합성 완성 뒤 전체 실행 실패 → 마지막 판정 = 실패한 전체 실행 → C1", rc == 1 and "C1" in codes(d), out)
    rc, d, out = close(pre + [a, b, verdict(T5, impl)])
    case("B02-23 (guard) 합성 뒤 전체 실행 통과 → 종료 0, 마지막 판정은 전체 실행(composite 없음)",
         rc == 0 and not lv(d).get("composite"), str(lv(d)) or out)
    rc, d, out = close(pre + [verdict(T4, impl)])
    case("B02-24 (guard) 전체 실행만 통과 → 종료 0, composite 없음", rc == 0 and not lv(d).get("composite"), out)
    # 같은 게이트를 나중에 다시 돌려 실패 → 그 게이트의 묶음 안 마지막 결과가 실패
    rc, d, out = close(pre + [a, b, comp(TS(3), impl, G6, passed=False)])
    case("B02-25 (모호 가능) 합성 완성 뒤 같은 sha 의 G6 재실행 실패 → 묶음 안 G6 마지막 결과가 실패 → C1",
         ok and rc == 1 and "C1" in codes(d), out)
    rc, d, out = close(pre + [comp(TS(1), impl, REST, passed=False), a, comp(TS(2), impl, REST)])
    case("B02-26 나머지가 한 번 실패한 뒤 재실행 통과 · G6 통과 → 합성 통과", rc == 0 and "C1" not in codes(d), out)
    # 다른 target_sha
    rep = commit(p, "reports/n.md", "n\n", "records")
    a2, b2 = comp(TS(11), rep, G6), comp(TS(12), rep, REST)
    rc, d, out = close(pre + [a, b2])
    case("B02-27 G6 는 impl · 나머지는 rep(다른 target_sha) → 한 묶음이 아님 → C1", ok and rc == 1 and "C1" in codes(d), out)
    rc, d, out = close(pre + [a2, b])
    case("B02-28 G6 는 rep · 나머지는 impl → C1", ok and rc == 1 and "C1" in codes(d), out)
    rc, d, out = close(pre + [a, b2, a2])
    case("B02-29 [G6@impl, 나머지@rep, G6@rep] → rep 묶음(둘)만 합성 · G6@impl 은 빠짐",
         ok and rc == 0 and set(lv(d).get("composite") or []) == {a2["run_file"], b2["run_file"]}, str(lv(d)) or out)


def _artifact_gone(p: Path, evs_: list[dict], victim: dict) -> bool:
    put(p, evs_)
    (p / victim["run_file"]).unlink()
    rc, d, _ = step(p, "--check", "close")
    return rc == 1 and "C1" in codes(d)


# --------------------------------------------------------------------------- B3
def g_b3(case, base: Path) -> None:
    p, impl, _ = fresh(base, "b3")
    evs_ = PRE + [usage(1), verdict(T4, impl)]

    def c6(changes: dict[str, str], tag: bool = False) -> tuple[int, dict, str]:
        git(p, "reset", "-q", "--hard", impl)
        subprocess.run(["git", "tag", "-d", "wo51-closed"], cwd=p, capture_output=True)
        for rel, text in changes.items():
            f = p / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8", newline="\n")
        git(p, "add", "-A")
        git(p, "commit", "-qm", "after verdict")
        if tag:
            git(p, "tag", "wo51-closed")
        put(p, evs_)
        return step(p, "--check", "close")

    ignored = {
        "src/b.py": "y = 2\n",              # 다른 슬라이스(WO-52)의 files
        "tests/test_b.py": "def test_b(): assert 1\n",   # 다른 슬라이스의 테스트 범위
        "pyproject.toml": "[project]\nname = 'x'\n",      # 사람 소유
        "scripts/x.sh": "echo hi\n",
        "config/other.toml": "a = 1\n",     # config 의 다른 파일
        "docs/guide.md": "g\n",
        "NOTES2.md": "z\n",               # 최상위 *.md (R2-5 lead · 사람 소유). lib/util.py 같은 주인 없는 코드는 R2-5 로 C6 (B03-40 ~ 43)
    }
    works = False
    for rel, text in ignored.items():
        rc, d, out = c6({rel: text})
        lst = [str(x) for x in ((d.get("evidence") or {}).get("c6_ignored") or [])]
        good = rc == 0 and "C6" not in codes(d) and any(rel in x for x in lst)
        works = works or good
        case(f"B03-{list(ignored).index(rel) + 1:02d} 판정 뒤 {rel} 커밋 → C6 없음 · evidence.c6_ignored 에 남김", good, f"{codes(d)} {lst}")
    blocked = {
        "src/a.py": "x = 99\n",                         # 이 슬라이스 files
        "tests/test_a.py": "def test_a(): assert 1\n",  # 이 슬라이스 테스트 범위
        "config/test_lock.json": '{"tests/locked_x.py": "def"}\n',   # 잠금 파일 자체
        "tests/locked_x.py": "def test_l(): assert 1\n",              # 잠금 대상
        "config/gates.toml": GATES_TOML + "# edited\n",
        "src/orphan.py": "o = 1\n",                      # 어느 슬라이스에도 없는 src/
        "tests/test_orphan.py": "def test_o(): pass\n",  # 어느 슬라이스에도 없는 tests/
    }
    for i, (rel, text) in enumerate(blocked.items(), 1):
        rc, d, out = c6({rel: text})
        m = msg(d, "C6")
        # 막는 쪽(guard)은 지금도 막힌다. 막은 경로를 메시지에 보여 주는 것만 새 요구
        case(f"B03-{20 + i} 판정 뒤 {rel} 커밋 → C6, 메시지에 그 경로", rc == 1 and "C6" in codes(d) and rel in m, m or out)
    rc, d, out = c6({"src/b.py": "y = 3\n", "src/a.py": "x = 5\n"})
    ig = [str(x) for x in ((d.get("evidence") or {}).get("c6_ignored") or [])]
    case("B03-30 다른 슬라이스 파일 + 이 슬라이스 파일 → C6 (메시지에 src/a.py), c6_ignored 에 src/b.py",
         rc == 1 and "src/a.py" in msg(d, "C6") and any("src/b.py" in x for x in ig), f"{msg(d, 'C6')} {ig}")
    rc, d, out = c6({"scripts/y.sh": "1\n", "docs/z.md": "z\n"})
    case("B03-31 사람 소유 경로만 여러 개 → 종료 0", works and rc == 0, out)
    rc, d, out = c6({f"docs/n{i}.md": f"{i}\n" for i in range(25)})
    ig = (d.get("evidence") or {}).get("c6_ignored") or []
    case("B03-32 무시 경로 25 개 → c6_ignored 최대 20 개 · C6 없음", rc == 0 and 1 <= len(ig) <= 20, f"{len(ig)}")
    # R2-5: 주인 없는 경로는 lead · 사람 소유 목록(reports · docs · scripts · config(게이트 · 잠금 제외) · pyproject.toml · .gitignore · 최상위 *.md)만 통과
    for i, rel in enumerate(["conftest.py", "tools/x.py", "setup.py", "pkg_extra/mod.py"]):
        rc, d, out = c6({rel: "x = 9\n"})
        case(f"B03-{40 + i} (R2-5) 판정 뒤 주인 없는 실행 코드 {rel} → C6", rc == 1 and "C6" in codes(d) and rel in msg(d, "C6"), msg(d, "C6") or out)
    for i, rel in enumerate(["pyproject.toml", "docs/guide.md", "NOTES.md", "config/architecture.toml"]):
        rc, d, out = c6({rel: "# lead\n"})
        case(f"B03-{50 + i} (R2-5) 판정 뒤 lead · 사람 소유 {rel} → C6 없음", works and rc == 0, msg(d, "C6") or out)
    rc, d, out = c6({"reports/note.md": "n\n", "docs/HANDOFF.md": "h\n"})
    case("B03-33 (guard) reports/** · docs/HANDOFF.md 만 → 종료 0, c6_ignored 비어 있음",
         rc == 0 and not (d.get("evidence") or {}).get("c6_ignored"), out)
    rc, d, out = c6({"reports/note.md": "n2\n"}, tag=True)
    case("B03-34 (guard) 종료 태그가 이미 있으면 reports 만 바뀌어도 C6", rc == 1 and "C6" in codes(d), out)
    rc, d, out = c6({"scripts/x.sh": "echo 2\n"})
    case("B03-35 사람 소유 경로(scripts/x.sh)만 판정 뒤 변경 → 종료 0", works and rc == 0, out)


# --------------------------------------------------------------------------- B5
def g_b5(case, base: Path) -> None:
    p, impl, nolock = fresh(base, "b5")
    medium = [cls(risk="medium"), rev(T1, "x"), H3, LOCK, usage(1)]
    git(p, "branch", "side", nolock)

    def review(*extra: str, branch: str | None = None) -> tuple[int, str, dict | None]:
        put(p, medium)
        if branch:
            git(p, "checkout", "-q", branch)
        try:
            rc, out, err = mk(p, "review", "codex", "--round", "2", "--defects", "0", "--wo", "WO-51", *extra)
        finally:
            if branch:
                git(p, "checkout", "-q", "main")
        revs = [e for e in ledger(p) if e.get("kind") == "review_run"]
        return rc, out + err, (revs[-1] if len(revs) > 1 else None)

    rc, out, e = review("--head", impl[:10])
    full_ok = rc == 0 and e is not None and e.get("head") == impl
    case("B05-01 --head <짧은 sha> → 전체 sha 로 head 기록", full_ok, f"{rc} {out[-200:]} {e and e.get('head')}")
    side_tip = git(p, "rev-parse", "side")
    rc, out, e = review("--head", "side")
    case("B05-02 --head <브랜치 이름> → 그 브랜치 끝 커밋의 전체 sha", rc == 0 and e is not None and e.get("head") == side_tip,
         f"{rc} {e and e.get('head')}")
    before = n_events(p, "review_run")
    put(p, medium)
    before = n_events(p, "review_run")
    rc, out, err = mk(p, "review", "codex", "--round", "2", "--defects", "0", "--wo", "WO-51", "--head", "no-such-commit-zz")
    case("B05-03 --head 가 커밋으로 안 풀림 → 종료 2 · 기록 없음 (--head 가 먼저 동작해야 의미 있음)",
         full_ok and rc == 2 and n_events(p, "review_run") == before, f"{rc} {err[-200:]}")
    put(p, medium)
    before = n_events(p, "review_run")
    rc, out, err = mk(p, "review", "codex", "--round", "2", "--defects", "0", "--wo", "WO-51", "--head", "")
    case("B05-04 --head 빈 값 → 종료 2 · 기록 없음", full_ok and rc == 2 and n_events(p, "review_run") == before, f"{rc}")
    rc, out, e = review()
    short = git(p, "rev-parse", "--short", "HEAD")
    case("B05-05 (guard) --head 없으면 지금처럼 실행 위치 HEAD(짧은 sha)", rc == 0 and e is not None and
         impl.startswith(str(e.get("head"))) and e.get("head") == short, f"{e and e.get('head')} vs {short}")
    # C7 연결: 다른 가지에서 검토를 기록하되 --head 로 판정 대상 커밋을 지정
    rc, out, e = review("--head", impl, branch="side")
    evs_ = ledger(p) + [verdict(T4, impl)]
    put(p, evs_)
    rc2, d, out2 = step(p, "--check", "close")
    c7r = (d.get("evidence") or {}).get("c7_review") or {}
    case("B05-06 다른 가지(HEAD = side)에서 --head <impl> 로 기록한 검토 → 판정 대상 impl 에서 C7 없음 · 원검토 참조",
         full_ok and rc2 == 0 and "C7" not in codes(d) and c7r.get("head") == impl, f"{c7r} {out2}")
    rc, out, e = review(branch="side")  # --head 없음: head = side 쪽 HEAD
    evs_ = ledger(p) + [verdict(T4, impl)]
    put(p, evs_)
    rc2, d, out2 = step(p, "--check", "close")
    case("B05-07 (guard) --head 없이 다른 가지에서 기록한 검토 → head 가 side 쪽 → C7 (코드가 다름)",
         rc2 == 1 and "C7" in codes(d), out2)


# --------------------------------------------------------------------------- B6
def g_b6(case, base: Path) -> None:
    p, impl, _ = fresh(base, "b6")
    wt = base / "wt6"
    git(p, "worktree", "add", "-q", str(wt), "-b", "wtb", "HEAD")
    put(p, PRE + [usage(1)])
    rc, out, err = mk(wt, "note", "hello-wt", "--wo", "WO-51")
    main_notes = [e for e in ledger(p) if e.get("kind") == "human_note" and e.get("note") == "hello-wt"]
    case("B06-01 연결된 작업 트리에서 mark note → 주 작업 트리의 reports/events.jsonl 에 기록",
         rc == 0 and len(main_notes) == 1, f"{rc} {out} {err[-200:]}")
    case("B06-02 연결된 작업 트리 자신의 reports/events.jsonl 은 만들어지지 않음",
         len(main_notes) == 1 and not (wt / "reports" / "events.jsonl").exists(), "")
    case("B06-03 첫 쓰기 때 stderr 에 `원장: <경로> (주 작업 트리)` 한 줄", len(main_notes) == 1
         and err.count("원장:") == 1 and "주 작업 트리" in err, err[-200:])
    lenv = dict(ENV, HARNESS_LOCAL_LEDGER="1")
    rc, out, err = mk(wt, "note", "hello-local", "--wo", "WO-51", env=lenv)
    wt_notes = ([e for e in ledger(wt) if e.get("note") == "hello-local"] if (wt / "reports" / "events.jsonl").exists() else [])
    main_local = [e for e in ledger(p) if e.get("note") == "hello-local"]
    case("B06-04 HARNESS_LOCAL_LEDGER=1 → 작업 트리 자신의 원장에 기록 (주 원장에는 없음)",
         len(main_notes) == 1 and rc == 0 and len(wt_notes) == 1 and not main_local, f"{rc} {err[-200:]}")
    rc, out, err = mk(p, "note", "hello-main", "--wo", "WO-51")
    case("B06-05 (guard) 주 작업 트리에서 쓰면 자기 원장 · stderr 에 `원장:` 안내 없음",
         rc == 0 and any(e.get("note") == "hello-main" for e in ledger(p)) and "원장:" not in err, err[-200:])
    # step 은 주 원장을 읽는다
    put(p, PRE + [usage(1), verdict(T4, impl)])
    rc, d, out = stepx(wt, "--check", "close")[0:3]
    case("B06-06 연결된 작업 트리의 step --check close 가 주 작업 트리의 원장 · 산출물(reports/runs)을 읽음 → 종료 0",
         rc == 0 and not d.get("blockers"), out)
    rc, d, out = stepx(wt, "--check", "close", env=lenv)[0:3]
    case("B06-07 (guard) HARNESS_LOCAL_LEDGER=1 이면 step 도 자신의 원장(비어 있음)을 봄 → 막힘",
         rc == 1, out)
    rc, d, out = stepx(p, "--check", "close")
    case("B06-08 (guard) 주 작업 트리 step 은 불변 → 종료 0", rc == 0, out)
    # WO-H234 A: resolve_ledger_root 단일 git 호출 · 성공 캐시 · 실패 미캐시 · 환경변수 우선 · 다중 root 격리
    import importlib.util
    from unittest.mock import patch as _patch
    _ev_path = p / "harness" / "events.py"

    def _load_events_mod(tag: str):
        _spec = importlib.util.spec_from_file_location(f"_h234_events_{tag}", _ev_path)
        assert _spec and _spec.loader
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        return _mod

    _ev1 = _load_events_mod("cache")
    _git_calls1: list[list[str]] = []
    _orig_run1 = _ev1.subprocess.run

    def _wrap_run1(cmd, *a, **kw):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "git":
            _git_calls1.append(list(cmd))
        return _orig_run1(cmd, *a, **kw)

    with _patch.dict(os.environ, {}, clear=False), _patch.object(_ev1.subprocess, "run", side_effect=_wrap_run1):
        os.environ.pop("HARNESS_LOCAL_LEDGER", None)
        _r1 = _ev1.resolve_ledger_root(wt)
        _r2 = _ev1.resolve_ledger_root(wt)
        _r3 = _ev1.resolve_ledger_root(wt)
        case(
            "H234-A01 같은 root 로 resolve_ledger_root 3회 호출 시 git 실행 1회 · 동일 결과",
            _r1 == (p.resolve(), True) and _r2 == _r1 and _r3 == _r1 and len(_git_calls1) == 1,
            f"calls={len(_git_calls1)} r1={_r1} r2={_r2} r3={_r3}",
        )
        with _patch.dict(os.environ, {"HARNESS_LOCAL_LEDGER": "1"}):
            _r_loc = _ev1.resolve_ledger_root(wt)
        case(
            "H234-A03 조회 캐시 뒤 HARNESS_LOCAL_LEDGER=1 전환 시 자기 원장 반환",
            _r_loc == (wt, False),
            f"r_loc={_r_loc}",
        )
        _rm1 = _ev1.resolve_ledger_root(p)
        _rw1 = _ev1.resolve_ledger_root(wt)
        _rm2 = _ev1.resolve_ledger_root(p)
        _rw2 = _ev1.resolve_ledger_root(wt)
        case(
            "H234-A04 주 작업 트리와 연결 작업 트리를 번갈아 조회해도 서로 섞이지 않음",
            _rm1 == (p, False) and _rm2 == (p, False) and _rw1 == (p.resolve(), True) and _rw2 == (p.resolve(), True),
            f"m1={_rm1} w1={_rw1} m2={_rm2} w2={_rw2}",
        )
        _saved_cwd = Path.cwd()
        try:
            os.chdir(wt)
            _rel_wt = _ev1.resolve_ledger_root(Path("."))
            os.chdir(p)
            _rel_main = _ev1.resolve_ledger_root(Path("."))
        finally:
            os.chdir(_saved_cwd)
        case(
            "H234-A05 상대 경로 Path('.') 를 다른 저장소(wt → main)에서 조회해도 캐시 혼동 없음(r1 F01)",
            _rel_wt == (p.resolve(), True) and _rel_main == (Path("."), False),
            f"rel_wt={_rel_wt} rel_main={_rel_main}",
        )

    _ev2 = _load_events_mod("fail")
    _orig_run2 = _ev2.subprocess.run
    _fail_calls = {"n": 0, "ok_calls": 0}

    def _wrap_run2(cmd, *a, **kw):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "git":
            _fail_calls["n"] += 1
            if _fail_calls["n"] == 1:
                return subprocess.CompletedProcess(cmd, 1, "", "fatal: simulated")
            _fail_calls["ok_calls"] += 1
        return _orig_run2(cmd, *a, **kw)

    with _patch.dict(os.environ, {}, clear=False), _patch.object(_ev2.subprocess, "run", side_effect=_wrap_run2):
        os.environ.pop("HARNESS_LOCAL_LEDGER", None)
        _rf1 = _ev2.resolve_ledger_root(wt)
        _rf2 = _ev2.resolve_ledger_root(wt)
        _rf3 = _ev2.resolve_ledger_root(wt)
        case(
            "H234-A02 첫 조회 실패는 캐시하지 않고 다음 성공 조회는 1회 git 호출 후 캐시",
            _rf1 == (wt, False) and _rf2 == (p.resolve(), True) and _rf3 == (p.resolve(), True)
            and _fail_calls["ok_calls"] == 1,
            f"rf1={_rf1} rf2={_rf2} rf3={_rf3} ok_calls={_fail_calls['ok_calls']}",
        )

    # WO-H234 C-2: 연결 작업 트리에서 run_gates.py 실행 기록이 주 작업 트리 reports/runs 에 남음
    _main_runs_dir = p / "reports" / "runs"
    _wt_runs_dir = wt / "reports" / "runs"
    _main_before = set(_main_runs_dir.glob("*.json")) if _main_runs_dir.is_dir() else set()
    _wt_before = set(_wt_runs_dir.glob("*.json")) if _wt_runs_dir.is_dir() else set()
    run(wt, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G1", "--wo", "WO-51")
    _main_after = set(_main_runs_dir.glob("*.json")) if _main_runs_dir.is_dir() else set()
    _wt_after = set(_wt_runs_dir.glob("*.json")) if _wt_runs_dir.is_dir() else set()
    case(
        "H234-C02 연결 작업 트리 run_gates 실행 기록이 주 작업 트리 reports/runs 에 저장(종료 검사 누락 방지)",
        len(_main_after - _main_before) == 1 and len(_wt_after - _wt_before) == 0,
        f"main_new={len(_main_after - _main_before)} wt_new={len(_wt_after - _wt_before)}",
    )


# --------------------------------------------------------------------------- B7
def g_b7(case, base: Path) -> None:
    p, impl, nolock = fresh(base, "b7")
    pre = PRE + [usage(1)]

    def base_tags() -> list[dict]:
        return [e for e in ledger(p) if e.get("kind") == "base_tag"]

    git(p, "tag", "-a", "wo51-base-2", "-m", "re", impl)
    put(p, pre)
    rc, out, err = mk(p, "base-tag", "--wo", "WO-51", "--tag", "wo51-base-2")
    rec = base_tags()
    ok = rc == 0 and len(rec) == 1
    case("B07-01 mark.py base-tag --tag wo51-base-2 (잠금 파일 있음) → base_tag 기록 {wo, tag, sha}",
         ok and rec[0].get("wo") == "WO-51" and rec[0].get("tag") == "wo51-base-2" and rec[0].get("sha") == impl,
         f"{rc} {out} {err[-200:]} {rec}")
    # 이름 · 태그 검증 (종료 2 · 기록 없음). base-tag 가 먼저 동작해야 의미 있다(ok)
    git(p, "tag", "-a", "foo-base-2", "-m", "x", impl)
    git(p, "tag", "-a", "wo51-base-1", "-m", "x", impl)
    git(p, "tag", "-a", "wo51-base-x", "-m", "x", impl)
    git(p, "tag", "-a", "wo51-basement", "-m", "x", impl)
    git(p, "tag", "-a", "wo51-base-4", "-m", "x", nolock)   # 잠금 파일이 없는 커밋
    n0 = len(base_tags())
    for i, (nm, why) in enumerate([("foo-base-2", "이름이 패턴이 아님"), ("wo51-base-1", "N < 2"), ("wo51-base-x", "N 이 숫자 아님"),
                                    ("wo51-basement", "접미사가 -N 아님"), ("wo51-base-4", "그 커밋에 test_lock.json 없음"),
                                    ("wo51-base-9", "태그 없음(풀리지 않음)")], 2):
        rc, out, err = mk(p, "base-tag", "--wo", "WO-51", "--tag", nm)
        case(f"B07-{i:02d} base-tag --tag {nm} ({why}) → 종료 2 · 기록 없음", ok and rc == 2 and len(base_tags()) == n0,
             f"{rc} {err[-120:]}")
    # 패턴 그 자체
    git(p, "tag", "-a", "wo51-base", "-m", "x", impl)
    rc, out, err = mk(p, "base-tag", "--wo", "WO-51", "--tag", "wo51-base")
    case("B07-08 이름이 패턴 그 자체(wo51-base)여도 기록", ok and rc == 0 and len(base_tags()) == n0 + 1, f"{rc} {err[-120:]}")
    git(p, "tag", "-d", "wo51-base")

    # step: 기록된 태그를 D6 · 명령에 쓴다 ('wo51-base' 태그는 없음)
    put(p, pre)
    rc, out, err = mk(p, "base-tag", "--wo", "WO-51", "--tag", "wo51-base-2")
    rc, d, out = step(p, "--check", "delegate")
    case("B07-09 기록된 base_tag 가 있으면 wo51-base 태그가 없어도 D6 없음 (위임 검사 종료 0)",
         ok and rc == 0 and "D6" not in codes(d), out)
    d0 = step(p)[1]
    case("B07-10 step 안내의 기준 태그 · 명령이 기록된 태그를 씀",
         (d0.get("evidence") or {}).get("base_tag") == "wo51-base-2"
         and any("wo51-base-2" in str(c) for c in d0.get("commands", [])), str(d0.get("commands")))
    put(p, pre + [{"ts": T1, "kind": "base_tag", "wo": "WO-OTHER", "tag": "wo51-base-2", "sha": impl}])
    d1 = step(p)[1]
    case("B07-11 다른 WO 의 base_tag 기록은 무시 → 기준 태그는 패턴(wo51-base)",
         (d1.get("evidence") or {}).get("base_tag") == "wo51-base", str((d1.get("evidence") or {}).get("base_tag")))
    # 마지막 기록이 이김
    put(p, pre)
    mk(p, "base-tag", "--wo", "WO-51", "--tag", "wo51-base-2")
    c3 = commit(p, "reports/n3.md", "3\n", "rec3")
    git(p, "tag", "-a", "wo51-base-3", "-m", "x", c3)
    rc, out, err = mk(p, "base-tag", "--wo", "WO-51", "--tag", "wo51-base-3")
    d2 = step(p)[1]
    case("B07-12 base_tag 를 두 번 기록(-2 → -3) → 마지막 기록(wo51-base-3)이 현재 기준 태그",
         ok and rc == 0 and (d2.get("evidence") or {}).get("base_tag") == "wo51-base-3", f"{rc} {err[-100:]}")

    # 옮김 감지 (-2 를 다른 커밋으로)
    put(p, pre + [usage(2), verdict(T4, impl)])
    mk(p, "base-tag", "--wo", "WO-51", "--tag", "wo51-base-2")
    rc, d, out = step(p, "--check", "close")
    before_ok = rc == 0 and "C1" not in codes(d)
    case("B07-13 (guard) 기록 뒤 태그가 그대로 → 종료 검사 통과", before_ok, out)
    moved = commit(p, "reports/n4.md", "4\n", "moved target")
    subprocess.run(["git", "tag", "-f", "-a", "-m", "moved", "wo51-base-2", moved], cwd=p, capture_output=True)
    put(p, pre + [{"ts": T2, "kind": "base_tag", "wo": "WO-51", "tag": "wo51-base-2", "sha": impl}])
    rc, d, out = step(p, "--check", "delegate")
    m6 = msg(d, "D6")
    case("B07-14 기록된 태그가 옮겨짐 → D6 (위임) · 새 이름 wo51-base-3 안내",
         rc == 1 and "D6" in codes(d) and "wo51-base-3" in m6, m6 or out)
    put(p, pre + [usage(2), verdict(T4, impl), {"ts": T5, "kind": "base_tag", "wo": "WO-51", "tag": "wo51-base-2", "sha": impl}])
    rc, d, out = step(p, "--check", "close")
    c1 = msg(d, "C1")
    case("B07-15 기록된 태그가 옮겨짐 → C1 (종료)", rc == 1 and "C1" in codes(d), c1 or out)

    # D6 명령 안내: mark.py base-tag
    q, _, nolock_q = fresh(base, "b7b")
    git(q, "tag", "-a", "wo51-base", "-m", "no lock", nolock_q)
    put(q, PRE)
    rc, d, out = step(q, "--check", "delegate")
    m6 = msg(d, "D6")
    case("B07-16 기준 태그 커밋에 잠금 파일 없음 → D6 가 mark.py base-tag 명령을 안내",
         rc == 1 and "D6" in codes(d) and "base-tag" in m6, m6)


# --------------------------------------------------------------------------- B8
def g_b8(case, base: Path) -> None:
    p, impl, _ = fresh(base, "b8")
    pre = PRE + [usage(1), usage(3)]
    close_evs = pre + [verdict(T4, impl)]

    def close(evs_: list[dict]) -> tuple[int, dict, str]:
        put(p, evs_)
        return step(p, "--check", "close")

    rc, d, out = close(close_evs)
    b08_notes = " ".join(str(n) for n in (d.get("notes") or []))
    case("B08-00 (guard) 1 · 3 회차만 기록 → 차단 아님(종료 0) · notes 경고에 빠진 회차 2",
         rc == 0 and "C5" not in codes(d) and "C5" in b08_notes and "2" in b08_notes, b08_notes or out)
    rc, out, err = mk(p, "amend-usage", "--wo", "WO-51", "--run-id", "r3", "--round", "2", "--reason", "typo fix")
    uses = [e for e in ledger(p) if e.get("kind") == "model_usage" and e.get("run_id") == "r3"]
    works = rc == 0 and len(uses) == 2
    case("B08-01 amend-usage → 원본 유지 + 새 model_usage 한 건 (같은 run_id)", works, f"{rc} {out} {err[-200:]}")
    new = uses[-1] if len(uses) == 2 else {}
    orig = uses[0] if uses else {}
    corr = new.get("correction") or {}
    case("B08-02 원본 기록은 round 3 그대로", orig.get("round") == 3 and orig.get("ts") == T3 and "correction" not in orig, str(orig))
    case("B08-03 새 기록: round 2 · 원본 칸 복사(agent · role · wo)",
         new.get("round") == 2 and new.get("agent") == "agy" and new.get("role") == "implementer" and new.get("wo") == "WO-51",
         str(new))
    case("B08-04 correction {of_ts 원본 ts, field round, from 3, to 2, by lead, reason}",
         corr.get("of_ts") == T3 and corr.get("field") == "round" and corr.get("from") == 3 and corr.get("to") == 2
         and corr.get("by") == "lead" and corr.get("reason") == "typo fix", str(corr))
    put(p, ledger(p) + [verdict(T4, impl)])
    rc, d, out = step(p, "--check", "close")
    b08_notes_after = " ".join(str(n) for n in (d.get("notes") or []))
    case("B08-05 정정 뒤 C5 경고도 해소 (회차 1 · 2)",
         works and "C5" not in codes(d) and "사용량 기록이 불완전" not in b08_notes_after, b08_notes_after or out)
    # 부정: 종료 2 · 기록 없음 (amend-usage 가 먼저 동작해야 의미 있음)
    n0 = len(ledger(p))
    for i, (args, why) in enumerate([
        (("--run-id", "r99", "--round", "2"), "없는 run_id"),
        (("--run-id", "r1", "--round", "0"), "round 0"),
        (("--run-id", "r1", "--round", "x"), "round 문자열"),
        (("--run-id", "r1", "--round", "-1"), "round 음수"),
        (("--run-id", "r1", "--round", "1.5"), "round 소수"),
    ], 6):
        rc, out, err = mk(p, "amend-usage", "--wo", "WO-51", *args, "--reason", "r")
        case(f"B08-{i:02d} amend-usage {why} → 종료 2 · 기록 없음", works and rc == 2 and len(ledger(p)) == n0, f"{rc} {err[-100:]}")
    put(p, ledger(p) + [{**usage(1), "wo": "WO-OTHER", "run_id": "ro1"}])
    n0 = len(ledger(p))
    rc, out, err = mk(p, "amend-usage", "--wo", "WO-51", "--run-id", "ro1", "--round", "2", "--reason", "r")
    case("B08-11 다른 WO 의 run_id → 종료 2 · 기록 없음", works and rc == 2 and len(ledger(p)) == n0, f"{rc}")
    rc, out, err = mk(p, "amend-usage", "--wo", "WO-51", "--run-id", "r1", "--round", "2")
    case("B08-12 --reason 없음 → 종료 2", works and rc == 2, f"{rc}")
    # kpi: 같은 run_id 는 마지막 것
    k = make_project(base, "b8k")
    toks = lambda n: {"input": n, "output": 10, "cache_read": 0, "cache_in_input": False}  # noqa: E731
    first = {"ts": T3, "kind": "model_usage", "wo": "WO-51", "role": "implementer", "agent": "agy", "run_id": "rk",
             "round": 3, "tokens": toks(100), "model_calls": 4}
    second = {**first, "ts": T5, "round": 2, "tokens": toks(999),
              "correction": {"of_ts": T3, "field": "round", "from": 3, "to": 2, "by": "lead", "reason": "r"}}
    write_events(k, [cls(), first, second])
    r = subprocess.run([PY, "harness/kpi.py"], cwd=k, capture_output=True, text=True, env=ENV)
    text = (k / "reports" / "kpi.md").read_text(encoding="utf-8") if (k / "reports" / "kpi.md").exists() else ""
    sec = text.split("## 사용량 (역할 × 에이전트)", 1)[1].split("\n## ", 1)[0] if "## 사용량 (역할 × 에이전트)" in text else ""
    rows = [ln for ln in sec.splitlines() if ln.startswith("|")]
    head = [c.strip() for c in rows[0].strip("|").split("|")] if rows else []
    row = next((dict(zip(head, [c.strip() for c in ln.strip("|").split("|")])) for ln in rows[2:] if "implementer" in ln), {})
    case("B08-13 (guard) kpi: 정정 기록이 있어도 같은 run_id 는 한 건(위임 요청 수 1)", r.returncode == 0 and row.get("위임 요청 수") == "1",
         f"{r.returncode} {r.stderr[-150:]} {row}")
    case("B08-14 kpi: 같은 run_id 는 마지막 기록(정정본)을 씀 → 입력 999", row.get("입력") == "999", str(row))
    # 중복 거부 불변 (usage.record)
    job = p / ".jobs" / "j1"
    job.mkdir(parents=True, exist_ok=True)
    (job / "result.json").write_text(json.dumps({"agent": "agy", "conversation_id": "dup1", "usage": {"input_tokens": 5}}),
                                     encoding="utf-8")
    (job / "meta.json").write_text(json.dumps({"model": "m"}), encoding="utf-8")
    for _ in range(2):
        run(p, "adapters/tools/collect_usage.py", "--wo", "WO-51", "--role", "implementer", "--delegation-job", ".jobs/j1", "--round", "4")
    n_dup = sum(1 for e in ledger(p) if e.get("kind") == "model_usage" and e.get("run_id") == "dup1")
    case("B08-15 (guard) 일반 collect_usage 의 같은 (agent, run_id) 중복 거부는 그대로 → 1 건", n_dup == 1, str(n_dup))
    # WO-H234 C-3: amend-usage --round 1 정상 허용 (1회차 정정 오거부 방지)
    _n_r3_before = sum(1 for e in ledger(p) if e.get("kind") == "model_usage" and e.get("run_id") == "r3")
    rc_r1, out_r1, err_r1 = mk(p, "amend-usage", "--wo", "WO-51", "--run-id", "r3", "--round", "1", "--reason", "round 1 ok")
    _r3_after = [e for e in ledger(p) if e.get("kind") == "model_usage" and e.get("run_id") == "r3"]
    case(
        "H234-C03 amend-usage --round 1 정상 허용 · 정정 기록 저장(정상 사용량 정정 오거부 방지)",
        rc_r1 == 0 and len(_r3_after) == _n_r3_before + 1
        and _r3_after[-1].get("round") == 1
        and (_r3_after[-1].get("correction") or {}).get("to") == 1,
        f"rc={rc_r1} len={len(_r3_after)}/{_n_r3_before} err={err_r1[-150:]}",
    )


# --------------------------------------------------------------------------- B9
def g_b9(case, base: Path) -> None:
    p, impl, _ = fresh(base, "b9")

    def deleg(evs_: list[dict], *flags: str, as_json: bool = True) -> tuple[int, dict, str]:
        put(p, evs_)
        return stepx(p, "--check", "delegate", *flags, as_json=as_json)

    # 기준 태그 없음 → D6 는 예비에서도 유지 (태그는 아래에서 만든다)
    rc, d, out = deleg([cls(), H3, LOCK], "--speculative")
    case("B09-01 --speculative 에서도 기준 태그 없음 → D6 (종료 1)", rc == 1 and "D6" in codes(d), out)
    git(p, "tag", "-a", "wo51-base", "-m", "b", impl)
    lock_no_rev = [cls(), H3, LOCK]
    rc, d, out = deleg(lock_no_rev)
    case("B09-02 (guard) 검토 없음 · 일반 위임 검사 → 종료 1, D3 · D5", rc == 1 and {"D3", "D5"} <= codes(d), f"{codes(d)}")
    rc, d, out = deleg(lock_no_rev, "--speculative")
    case("B09-03 --speculative · 검토 없음 → D3 · D5 건너뜀 → 종료 0, 막힘 없음", rc == 0 and not d.get("blockers"), out)
    rc2, out_, err_ = run(p, "harness/step.py", "--slice", "WO-51", "--check", "delegate", "--speculative")
    rc3, jout, jerr = run(p, "harness/step.py", "--slice", "WO-51", "--json", "--check", "delegate", "--speculative")
    case("B09-04 --speculative 통과 출력에 `예비 구현` (사람용 출력 · 종료 0)", rc2 == 0 and "예비 구현" in (out_ + err_), (out_ + err_)[-300:])
    case("B09-05 --speculative --json 도 종료 0 이고 출력 어딘가에 `예비 구현` (JSON 안 위치는 구현 자유)",
         rc3 == 0 and "예비 구현" in (jout + jerr), (jout + jerr)[-300:])
    rc, d, out = deleg([H3, LOCK], "--speculative")
    case("B09-06 --speculative · 작업 전 분류 없음 → D2 유지", rc == 1 and "D2" in codes(d), out)
    rc, d, out = deleg([cls(), LOCK], "--speculative")
    case("B09-07 --speculative · H3 없음 → D4 유지", rc == 1 and "D4" in codes(d), out)
    rc, d, out = deleg([cls(), H3], "--speculative")
    case("B09-08 --speculative · 잠금 이벤트 없음(D5 는 건너뜀) → 막힘 없음 · 종료 0 (D5 가 예비 규칙에서 빠짐)",
         rc == 0 and not d.get("blockers"), out)
    # C5: 예비 사용량은 회차 검사에서 뺀다
    pre = PRE + [usage(1)]
    rc, d, out = (lambda: (put(p, pre + [{**usage(3), "speculative": True}, verdict(T4, impl)]), step(p, "--check", "close"))[1])()
    case("B09-09 구현 사용량 1 회차 + 예비(speculative true) 3 회차 → 예비를 빼고 세므로 C5 없음", rc == 0 and "C5" not in codes(d),
         msg(d, "C5") or out)
    rc, d, out = (lambda: (put(p, pre + [{**usage(3), "speculative": False}, verdict(T4, impl)]), step(p, "--check", "close"))[1])()
    n10 = " ".join(str(n) for n in (d.get("notes") or []))
    case("B09-10 (guard) speculative false 는 일반 기록 → 3 회차만 있으면 차단 아님 · notes 경고(빠진 회차 2)",
         rc == 0 and "C5" not in codes(d) and "C5" in n10 and "2" in n10, n10 or out)
    rc, d, out = (lambda: (put(p, pre + [usage(3), verdict(T4, impl)]), step(p, "--check", "close"))[1])()
    n11 = " ".join(str(n) for n in (d.get("notes") or []))
    case("B09-11 (guard) speculative 칸 없는 3 회차 → 차단 아님 · notes 경고(빠진 회차 2)",
         rc == 0 and "C5" not in codes(d) and "C5" in n11 and "2" in n11, n11 or out)
    # 예비 판정 실행은 판정이 아니다
    rc, d, out = (lambda: (put(p, pre + [verdict(T4, impl, purpose="speculative")]), step(p, "--check", "close"))[1])()
    case("B09-12 (guard) purpose speculative 의 gate_run 만 있으면 판정 없음 → C1", rc == 1 and "C1" in codes(d), out)
    rc, d, out = (lambda: (put(p, pre + [verdict(T3, impl), verdict(T5, impl, passed=False, purpose="speculative",
                                                                   run_file="reports/runs/spec.json")]), step(p, "--check", "close"))[1])()
    case("B09-13 (guard) 통과한 판정 뒤의 예비 실행(실패)은 마지막 판정이 아님 → 종료 0", rc == 0, out)
    # collect_usage --speculative
    r = subprocess.run([PY, "adapters/tools/collect_usage.py", "--help"], cwd=p, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=ENV)
    case("B09-14 collect_usage.py 가 --speculative 옵션을 가짐 (--help)", "--speculative" in r.stdout, r.stdout[-200:])
    for jn, cid in (("jspec", "sp1"), ("jnorm", "nm1")):
        jd = p / ".jobs" / jn
        jd.mkdir(parents=True, exist_ok=True)
        (jd / "result.json").write_text(json.dumps({"agent": "agy", "conversation_id": cid, "usage": {"input_tokens": 5}}),
                                        encoding="utf-8")
        (jd / "meta.json").write_text(json.dumps({"model": "m"}), encoding="utf-8")
    base_args = ["adapters/tools/collect_usage.py", "--wo", "WO-51", "--role", "implementer", "--round", "2"]
    rcs, _, es = run(p, *base_args, "--delegation-job", ".jobs/jspec", "--speculative")
    rcn, _, en = run(p, *base_args, "--delegation-job", ".jobs/jnorm")
    sp = next((e for e in ledger(p) if e.get("run_id") == "sp1"), {})
    nm = next((e for e in ledger(p) if e.get("run_id") == "nm1"), {})
    case("B09-15 collect_usage --speculative → model_usage.speculative true", rcs == 0 and sp.get("speculative") is True, f"{rcs} {es[-150:]} {sp}")
    case("B09-16 (guard) 옵션 없이 기록한 사용량은 speculative true 가 아님", rcn == 0 and nm.get("speculative") is not True, f"{rcn} {en[-150:]}")
    # kpi: 구현 회차 표에 예비
    k = make_project(base, "b9k")
    write_events(k, [cls(), usage(1), {**usage(2), "speculative": True},
                     verdict(T4, impl), verdict(T5, impl, passed=False, purpose="speculative", run_file="reports/runs/s.json")])
    r = subprocess.run([PY, "harness/kpi.py"], cwd=k, capture_output=True, text=True, env=ENV)
    text = (k / "reports" / "kpi.md").read_text(encoding="utf-8") if (k / "reports" / "kpi.md").exists() else ""
    case("B09-17 kpi: 예비 사용량이 있으면 kpi.md 에 `예비` 열 또는 행", r.returncode == 0 and "예비" in text, f"{r.returncode} {r.stderr[-200:]}")


# --------------------------------------------------------------------------- B20 · R5-3 (F2) C6 소유 시점
def g_b20(case, base: Path) -> None:
    p, impl, _ = fresh(base, "b20")
    evs_ = PRE + [usage(1), verdict(T4, impl)]

    def c6(changes: dict[str, str]) -> tuple[int, dict, str]:
        git(p, "reset", "-q", "--hard", impl)
        for rel, text in changes.items():
            f = p / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8", newline="\n")
        git(p, "add", "-A")
        git(p, "commit", "-qm", "after verdict")
        put(p, evs_)
        return step(p, "--check", "close")

    def ign(d: dict) -> list[str]:
        return [str(x) for x in ((d.get("evidence") or {}).get("c6_ignored") or [])]

    moved = ('[slice.WO-51]\ntitle = "t"\nfiles = ["src/c.py"]\ntests = ["tests/test_a.py"]\n\n'
             '[slice.WO-52]\ntitle = "o"\nfiles = ["src/b.py", "src/a.py"]\ntests = ["tests/test_b.py"]\n')
    rc, d, out = c6({"config/slices.toml": moved, "src/a.py": "x = 99\n"})
    case("B20-01 (R5-3 a) 판정 뒤 한 커밋에서 src/a.py 소유를 WO-52 로 옮기고 src/a.py 수정 → C6, 메시지에 src/a.py · c6_ignored 에 없음",
         rc == 1 and "C6" in codes(d) and "src/a.py" in msg(d, "C6") and not any("src/a.py" in x for x in ign(d)),
         f"{msg(d, 'C6')} {ign(d)} {out[-150:]}")
    wide = SLICES2.replace('tests = ["tests/test_b.py"]', 'tests = ["tests/test_b.py", "tests/conftest.py"]')
    rc, d, out = c6({"config/slices.toml": wide, "tests/conftest.py": "import os\n"})
    case("B20-02 (R5-3 b) 다른 슬라이스(WO-52) tests 에 tests/conftest.py 를 넓히고 그 파일 수정 → C6, 메시지에 tests/conftest.py",
         rc == 1 and "C6" in codes(d) and "tests/conftest.py" in msg(d, "C6") and not any("tests/conftest.py" in x for x in ign(d)),
         f"{msg(d, 'C6')} {ign(d)} {out[-150:]}")
    same = SLICES2.replace('title = "o"', 'title = "o2"')
    rc, d, out = c6({"src/b.py": "y = 7\n", "tests/test_b.py": "def test_b(): assert 1\n", "config/slices.toml": same})
    ig = ign(d)
    case("B20-03 (guard, R5-3 c) target_sha 시점에도 WO-52 소유인 파일만 바꿈(slices.toml 은 소유 불변) → 종료 0 · c6_ignored 에 남김",
         rc == 0 and "C6" not in codes(d) and any("src/b.py" in x for x in ig) and any("tests/test_b.py" in x for x in ig), f"{codes(d)} {ig}")
    gain = ('[slice.WO-51]\ntitle = "t"\nfiles = ["src/a.py", "src/b.py"]\ntests = ["tests/test_a.py"]\n\n'
            '[slice.WO-52]\ntitle = "o"\nfiles = ["src/zz.py"]\ntests = ["tests/test_b.py"]\n')
    rc, d, out = c6({"config/slices.toml": gain, "src/b.py": "y = 8\n"})
    case("B20-04 (guard, R5-3 d 합집합) 이 슬라이스가 HEAD 에서 새로 얻은 src/b.py(판정 시점엔 WO-52 소유) 수정 → C6, 메시지에 src/b.py",
         rc == 1 and "C6" in codes(d) and "src/b.py" in msg(d, "C6"), f"{msg(d, 'C6')} {ign(d)} {out[-150:]}")
    rc, d, out = c6({"config/slices.toml": moved})
    case("B20-05 소유 이동만(slices.toml 만 변경, 파일 수정 없음) → 종료 0 · c6_ignored 에 config/slices.toml (옮긴 파일을 건드리지 않았으므로 막지 않음)",
         rc == 0 and "C6" not in codes(d) and any("config/slices.toml" in x for x in ign(d)), f"{codes(d)} {ign(d)} {out[-150:]}")


# --------------------------------------------------------------------------- B21 · R5-4 (F3) 검토 범위 · 예비 판정
GATES_RG = ('[harness]\nadapter = "python"\n'
            '[[gate]]\nid = "G1"\nname = "one"\ncmd = ["python", "-c", "pass"]\n'
            '[[gate]]\nid = "G2"\nname = "two"\ncmd = ["python", "-c", "pass"]\n')


def rg_project(base: Path, name: str) -> tuple[Path, str]:
    p = make_project(base, name)
    (p / "config" / "gates.toml").write_text(GATES_RG, encoding="utf-8", newline="\n")
    git(p, "add", "-A")
    git(p, "commit", "-qm", "gates")
    (p / "reports" / "runs").mkdir(parents=True, exist_ok=True)
    return p, git(p, "rev-parse", "HEAD")


def g_b21(case, base: Path) -> None:
    p, head = rg_project(base, "b21")

    def rev0(m: int, n: int = 0, **o: object) -> dict:
        return {"ts": TS(m), "kind": "review_run", "wo": "WO-51", "reviewer": "x", "round": 1, "contract_defects": n,
                "head": head, **o}

    def lock(m: int, **o: object) -> dict:
        return {"ts": TS(m), "kind": "test_lock", "wo": "WO-51", **o}

    def vrun(m: int) -> dict:
        return {"ts": TS(m), "kind": "gate_run", "wo": "WO-51", "slice": "WO-51", "role": "implementer", "only": [],
                "purpose": "verdict", "passed": True, "target_sha": head, "run_file": f"reports/runs/old{m}.json"}

    def purpose(evs_: list[dict], *extra: str) -> tuple[int, str | None, str]:
        write_events(p, evs_)
        # run_gates 가 쓰는 이벤트 ts 는 실제 시각(2099 이전)이라 앞에서 ts 기준으로 거르지 않고 마지막 gate_run 을 읽는다
        n0 = len([e for e in ledger(p) if e.get("kind") == "gate_run"])
        rc, out, err = run(p, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--wo", "WO-51", *extra)
        runs = [e for e in ledger(p) if e.get("kind") == "gate_run"]
        return rc, (runs[-1].get("purpose") if len(runs) > n0 else None), (out + err)[-200:]

    # 기본 틀: 시험 검토 0 → 잠금 → 판정 실행 없이 바로 재실행이면 verdict (guard)
    rc, pu, out = purpose([cls(), rev0(1), lock(2)])
    case("B21-00 (guard) 시험 검토(결함 0) → 잠금 → 첫 구현자 전체 실행 → purpose verdict", rc == 0 and pu == "verdict", f"{rc} {pu} {out}")
    rc, pu, out = purpose([cls(), rev0(1), lock(2), rev0(3, 3)])
    case("B21-01 (R5-4 a) 검토 0(scope 없음) → 잠금 → 시험 재검토(결함 3 · 판정 실행 전) → 전체 실행 → purpose speculative",
         rc == 0 and pu == "speculative", f"{rc} {pu} {out}")
    rc, pu, out = purpose([cls(), rev0(1, scope="tests"), lock(2), rev0(3, 3, scope="tests")])
    case("B21-02 (R5-4 a') 같은 순서에 scope=tests 를 명시 → 전체 실행 → speculative", rc == 0 and pu == "speculative", f"{rc} {pu} {out}")
    rc, pu, out = purpose([cls(), rev0(1), lock(2), vrun(3), rev0(4, 0)])
    case("B21-03 (R5-4 b) 검토 0 → 잠금 → 판정 실행 → 구현 검토(scope 없음, 추론 impl, 결함 0) → 재실행 → purpose verdict",
         rc == 0 and pu == "verdict", f"{rc} {pu} {out}")
    rc, pu, out = purpose([cls(), rev0(1), lock(2), vrun(3), rev0(4, 2)])
    case("B21-04 (guard, R5-4 c) 같은 순서 · 구현 검토 결함 2 → 재실행 → purpose verdict",
         rc == 0 and pu == "verdict", f"{rc} {pu} {out}")
    rc, pu, out = purpose([cls(), rev0(1), lock(2), vrun(3), rev0(4, 0, scope="impl"), rev0(5, 2, scope="impl")])
    case("B21-05 구현 검토를 scope=impl 로 명시한 PASS · FAIL 뒤 재실행 → verdict (impl 검토는 판단에 안 씀)",
         rc == 0 and pu == "verdict", f"{rc} {pu} {out}")
    rc, pu, out = purpose([cls(), rev0(1), lock(2), vrun(3), rev0(4, 3, scope="tests")])
    case("B21-06 판정 실행 뒤여도 scope=tests 로 명시한 재검토(결함 3) 가 마지막 시험 검토 → 재실행 → speculative",
         rc == 0 and pu == "speculative", f"{rc} {pu} {out}")
    rc, pu, out = purpose([cls(), rev0(1), lock(2), rev0(3, 3)], "--only", "G2")
    case("B21-07 (R5-4 a, --only) 같은 순서의 --only 실행 → speculative (self_check 아님)", rc == 0 and pu == "speculative", f"{rc} {pu} {out}")

    # mark.py review --scope
    def mrev(*a: str) -> tuple[int, str, str]:
        return mk(p, "review", "codex", "--round", "2", "--wo", "WO-51", *a)

    def reviews() -> list[dict]:
        return [e for e in ledger(p) if e.get("kind") == "review_run"]

    write_events(p, [cls(), rev0(1), lock(2)])
    rc, out, err = mrev("--defects", "3", "--scope", "impl")
    rs = reviews()
    rec_ok = rc == 0 and len(rs) == 2 and rs[-1].get("scope") == "impl"
    case("B21-08 (R5-4 d) mark.py review --scope impl --defects 3 → 종료 0 · review_run.scope == impl",
         rec_ok, f"{rc} {out[-100:]}{err[-150:]} {rs[-1:]}")
    rc, out, err = run(p, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--wo", "WO-51")
    gr = [e for e in ledger(p) if e.get("kind") == "gate_run"]
    case("B21-09 (R5-4 d) 그 뒤(판정 실행 전) 전체 실행 → purpose verdict (명시한 impl 검토 FAIL 은 판단에 안 씀)",
         rec_ok and rc == 0 and bool(gr) and gr[-1].get("purpose") == "verdict", f"{rc} {gr[-1:] and gr[-1].get('purpose')}")
    write_events(p, [cls(), rev0(1), lock(2)])
    rc, out, err = mrev("--defects", "0", "--scope", "tests")
    rs = reviews()
    ok_t = rc == 0 and len(rs) == 2 and rs[-1].get("scope") == "tests"
    case("B21-10 (R5-4 f) mark.py review --scope tests → review_run.scope == tests", ok_t, f"{rc} {out[-100:]}{err[-150:]} {rs[-1:]}")
    n0 = len(reviews())
    rc, out, err = mrev("--defects", "0", "--scope", "bogus")
    case("B21-11 (R5-4 e) --scope bogus → 종료 2 · 기록 없음 (--scope tests 가 먼저 동작해야 의미 있음)",
         ok_t and rc == 2 and len(reviews()) == n0, f"{rc} {err[-150:]}")
    write_events(p, [cls(), rev0(1), lock(2)])
    rc, out, err = mrev("--defects", "0")
    rs = reviews()
    case("B21-12 (guard) --scope 없이 기록한 검토는 종료 0 (scope 칸은 있어도 없어도 됨)",
         rc == 0 and len(rs) == 2 and rs[-1].get("scope") in (None, "tests", "impl"), f"{rc} {rs[-1:]}")


# --------------------------------------------------------------------------- B22 · R5-5 (F4) 잠금의 일감
def g_b22(case, base: Path) -> None:
    # (a) --wo 가 test_lock.wo 로 기록
    p, impl, _ = fresh(base, "b22a")
    rc, out, err = run(p, "harness/check_protected_paths.py", "--write-lock", "--wo", "WO-51")
    locks = [e for e in ledger(p) if e.get("kind") == "test_lock"]
    wo_ok = rc == 0 and len(locks) == 1 and locks[0].get("wo") == "WO-51"
    case("B22-01 (R5-5 a) check_protected_paths.py --write-lock --wo WO-51 → 종료 0 · test_lock.wo == WO-51",
         wo_ok, f"{rc} {err[-150:]} {locks}")
    p2, _, _ = fresh(base, "b22a2")
    rc, out, err = run(p2, "harness/check_protected_paths.py", "--write-lock")
    case("B22-02 (R5-5) 주 작업 트리에서 --wo 없이 --write-lock → 종료 0 · stderr 경고(--wo 언급)",
         rc == 0 and "--wo" in err, f"{rc} {err[-150:]}")

    # (b) 연결된 작업 트리에서 --wo 없이 → 종료 2
    q, _, _ = fresh(base, "b22b")
    wt = base / "wt22"
    git(q, "worktree", "add", "-q", str(wt), "-b", "wtb22", "HEAD")
    lock_before = (wt / "config" / "test_lock.json").read_bytes()
    rc, out, err = run(wt, "harness/check_protected_paths.py", "--write-lock")
    main_locks = [e for e in ledger(q) if e.get("kind") == "test_lock"]
    wt_ledger = ledger(wt) if (wt / "reports" / "events.jsonl").exists() else []
    case("B22-03 (R5-5 b) 연결된 작업 트리에서 --wo 없이 --write-lock → 종료 2 · 잠금 파일 불변 · test_lock 기록 없음(주 원장 · 자기 원장)",
         rc == 2 and (wt / "config" / "test_lock.json").read_bytes() == lock_before and not main_locks
         and not [e for e in wt_ledger if e.get("kind") == "test_lock"], f"{rc} {err[-150:]} {main_locks}")
    rc, out, err = run(wt, "harness/check_protected_paths.py", "--write-lock", "--wo", "WO-51")
    main_locks = [e for e in ledger(q) if e.get("kind") == "test_lock"]
    case("B22-04 (R5-5 b') 연결된 작업 트리에서 --wo WO-51 → 종료 0 · 주 작업 트리 원장에 test_lock.wo == WO-51",
         rc == 0 and len(main_locks) == 1 and main_locks[0].get("wo") == "WO-51", f"{rc} {err[-150:]} {main_locks}")

    # (c)(d)(e) 읽는 쪽
    r, head = rg_project(base, "b22r")

    def rev0(m: int) -> dict:
        return {"ts": TS(m), "kind": "review_run", "wo": "WO-51", "reviewer": "x", "round": 1, "contract_defects": 0, "head": head}

    def purpose(evs_: list[dict]) -> tuple[int, str | None, str]:
        write_events(r, evs_)
        n0 = len([e for e in ledger(r) if e.get("kind") == "gate_run"])
        rc_, out_, err_ = run(r, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--wo", "WO-51")
        runs = [e for e in ledger(r) if e.get("kind") == "gate_run"]
        return rc_, (runs[-1].get("purpose") if len(runs) > n0 else None), (out_ + err_)[-200:]

    L52 = {"ts": TS(2), "kind": "test_lock", "wo": "WO-52"}
    LNO = {"ts": TS(3), "kind": "test_lock", "files": 3}
    rc, pu, out = purpose([cls(), rev0(1), L52])
    case("B22-05 (R5-5 c) WO-52 의 wo 있는 잠금만 있음(WO-51 검토 0 뒤) → WO-51 실행 purpose speculative",
         rc == 0 and pu == "speculative", f"{rc} {pu} {out}")
    rc, pu, out = purpose([cls(), rev0(1), LNO])
    case("B22-06 (guard, R5-5 d) 옛 원장: wo 없는 잠금만 → 모든 WO 의 것으로 셈 → purpose verdict", rc == 0 and pu == "verdict", f"{rc} {pu} {out}")
    rc, pu, out = purpose([cls(), rev0(1), L52, LNO])
    case("B22-07 (R5-5 e) wo 있는 잠금(다른 WO)이 하나라도 있으면 wo 없는 잠금은 무시 → speculative",
         rc == 0 and pu == "speculative", f"{rc} {pu} {out}")
    rc, pu, out = purpose([cls(), rev0(1), {"ts": TS(2), "kind": "test_lock", "wo": "WO-51"}, LNO])
    case("B22-08 (guard) 자기 WO 의 wo 있는 잠금이 검토 뒤에 있음 → verdict", rc == 0 and pu == "verdict", f"{rc} {pu} {out}")

    # D5 (step --check delegate): 같은 규칙
    s, simpl, _ = fresh(base, "b22s")
    git(s, "tag", "-a", "wo51-base", "-m", "b", simpl)
    rv = {"ts": TS(1), "kind": "review_run", "wo": "WO-51", "reviewer": "x", "round": 1, "contract_defects": 0}

    def d5(evs_: list[dict]) -> tuple[int, dict, str]:
        put(s, evs_)
        return stepx(s, "--check", "delegate")

    rc, d, out = d5([cls(), H3, rv, L52, LNO])
    case("B22-09 (R5-5 e) D5: 다른 WO 의 wo 있는 잠금 + wo 없는 잠금만 → wo 없는 것 무시 → D5", "D5" in codes(d), f"{codes(d)} {out[-150:]}")
    rc, d, out = d5([cls(), H3, rv, L52])
    case("B22-10 (guard, R5-5 c) D5: 다른 WO 의 잠금만 → D5", "D5" in codes(d), f"{codes(d)} {out[-150:]}")
    rc, d, out = d5([cls(), H3, rv, LNO])
    case("B22-11 (guard, R5-5 d) D5: 옛 원장(wo 없는 잠금만) → D5 없음", rc == 0 and "D5" not in codes(d), f"{codes(d)} {out[-150:]}")
    rc, d, out = d5([cls(), H3, rv, {"ts": TS(2), "kind": "test_lock", "wo": "WO-51"}, LNO])
    case("B22-12 (guard) D5: 자기 WO 의 wo 있는 잠금 → D5 없음", rc == 0 and "D5" not in codes(d), f"{codes(d)} {out[-150:]}")


# --------------------------------------------------------------------------- B30 · R6-1 (N1) C6 새 슬라이스
def sc(e: dict, scope: str) -> dict:
    return {**e, "scope": scope}


def c6_at(p: Path, sha: str, changes: dict[str, str], remove: tuple[str, ...] = ()) -> tuple[int, dict, str]:
    """sha 에서 판정(verdict)이 났고 그 뒤 changes 를 커밋한 상태로 close 검사."""
    git(p, "reset", "-q", "--hard", sha)
    for rel in remove:
        (p / rel).unlink()
    for rel, text in changes.items():
        f = p / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8", newline="\n")
    git(p, "add", "-A")
    git(p, "commit", "-qm", "after verdict")
    put(p, PRE + [usage(1), verdict(T4, sha)])
    return step(p, "--check", "close")


def c6_ign(d: dict) -> list[str]:
    return [str(x) for x in ((d.get("evidence") or {}).get("c6_ignored") or [])]


def g_b30(case, base: Path) -> None:
    p, impl, _ = fresh(base, "b30")
    n60 = '\n[slice.WO-60]\ntitle = "n"\nfiles = ["src/n.py"]\ntests = ["tests/test_n.py"]\n'
    rc, d, out = c6_ns(p, impl, {"config/slices.toml": SLICES2 + n60, "src/n.py": "n = 1\n", "tests/test_n.py": "def test_n(): pass\n"},
                       lambda h: [v60(h)])
    ig = c6_ign(d)
    case("B30-01 (R6-1 a · R8-1) 판정 뒤 새 슬라이스 WO-60 선언 + 그 슬라이스의 새 파일 src/n.py · tests/test_n.py 커밋 + WO-60 자기 판정 → 종료 0 · 둘 다 c6_ignored",
         rc == 0 and "C6" not in codes(d) and any("src/n.py" in x for x in ig) and any("tests/test_n.py" in x for x in ig),
         f"{rc} {msg(d, 'C6')} {ig}")
    claim_a = SLICES2 + '\n[slice.WO-60]\ntitle = "n"\nfiles = ["src/a.py"]\ntests = []\n'
    rc, d, out = c6_at(p, impl, {"config/slices.toml": claim_a, "src/a.py": "x = 99\n"})
    case("B30-02 (guard, R6-1 b) 새 슬라이스가 기존 파일 src/a.py(이 슬라이스 소유)를 가져가고 수정 → C6, 메시지에 src/a.py",
         rc == 1 and "C6" in codes(d) and "src/a.py" in msg(d, "C6"), f"{rc} {msg(d, 'C6')} {c6_ign(d)}")
    conf = commit(p, "tests/conftest.py", "import os\n", "conftest")
    claim_c = SLICES2 + '\n[slice.WO-60]\ntitle = "n"\nfiles = []\ntests = ["tests/conftest.py"]\n'
    rc, d, out = c6_at(p, conf, {"config/slices.toml": claim_c, "tests/conftest.py": "import sys\n"})
    case("B30-03 (guard, R6-1 c) 판정 시점에 있던 주인 없는 tests/conftest.py 를 새 슬라이스가 가져가고 수정 → C6, 메시지에 tests/conftest.py",
         rc == 1 and "C6" in codes(d) and "tests/conftest.py" in msg(d, "C6") and not any("tests/conftest.py" in x for x in c6_ign(d)),
         f"{rc} {msg(d, 'C6')} {c6_ign(d)}")
    ext = SLICES2.replace('files = ["src/b.py"]', 'files = ["src/b.py", "src/m.py"]')
    rc, d, out = c6_at(p, impl, {"config/slices.toml": ext, "src/m.py": "m = 1\n"})
    case("B30-04 (guard, R6-1 d) 기존 슬라이스 WO-52 를 새 파일 src/m.py 로 넓히고 그 파일 커밋 → C6 (새 슬라이스 ID 만 허용), 메시지에 src/m.py",
         rc == 1 and "C6" in codes(d) and "src/m.py" in msg(d, "C6"), f"{rc} {msg(d, 'C6')} {c6_ign(d)}")
    moved = ('[slice.WO-51]\ntitle = "t"\nfiles = ["src/c.py"]\ntests = ["tests/test_a.py"]\n\n'
             '[slice.WO-52]\ntitle = "o"\nfiles = ["src/b.py", "src/a.py"]\ntests = ["tests/test_b.py"]\n')
    # (e1) 판정 시점에 config/slices.toml 이 없음
    p1, impl1, _ = fresh(base, "b30e1")
    nos = git(p1, "rev-parse", "HEAD")
    git(p1, "rm", "-q", "config/slices.toml")
    git(p1, "commit", "-qm", "drop slices")
    x1 = git(p1, "rev-parse", "HEAD")
    rc, d, out = c6_at(p1, x1, {"config/slices.toml": moved, "src/a.py": "x = 99\n"})
    case("B30-05 (R6-1 e) 판정 시점에 slices.toml 없음 · 이후 slices.toml 이 src/a.py 를 WO-52 로 옮기고 src/a.py 수정 → C6 (HEAD 로 대체하지 않음)",
         rc == 1 and "C6" in codes(d) and "src/a.py" in msg(d, "C6") and not any("src/a.py" in x for x in c6_ign(d)),
         f"{rc} {msg(d, 'C6')} {c6_ign(d)} {nos[:7]}")
    # (e2) 판정 시점의 slices.toml 이 깨짐
    p2, impl2, _ = fresh(base, "b30e2")
    commit(p2, "config/slices.toml", "[slice.WO-51\nfiles = \n", "broken slices")
    x2 = git(p2, "rev-parse", "HEAD")
    rc, d, out = c6_at(p2, x2, {"config/slices.toml": moved, "src/a.py": "x = 99\n"})
    case("B30-06 (R6-1 e') 판정 시점 slices.toml 이 TOML 오류 → 같은 변경이 C6",
         rc == 1 and "C6" in codes(d) and "src/a.py" in msg(d, "C6") and not any("src/a.py" in x for x in c6_ign(d)),
         f"{rc} {msg(d, 'C6')} {c6_ign(d)}")
    rc, d, out = c6_ns(p, impl, {"config/slices.toml": SLICES2 + n60, "src/n.py": "n = 1\n", "src/z.py": "z = 1\n"},
                       lambda h: [v60(h)])
    case("B30-07 (R6-1 · R8-1) 새 슬라이스의 새 파일(자기 판정 있음)과 함께 어느 슬라이스에도 없는 새 파일 src/z.py 를 커밋 → C6, 메시지에 src/z.py · src/n.py 는 없음",
         rc == 1 and "C6" in codes(d) and "src/z.py" in msg(d, "C6") and "src/n.py" not in msg(d, "C6"), f"{rc} {msg(d, 'C6')} {c6_ign(d)}")


# --------------------------------------------------------------------------- B31 · R6-2 (N2) scope 없는 검토 추론 · 단계 안내
def g_b31(case, base: Path) -> None:
    p, head = rg_project(base, "b31")

    def rev0(m: int, n: int = 0, **o: object) -> dict:
        return {"ts": TS(m), "kind": "review_run", "wo": "WO-51", "reviewer": "x", "round": 1, "contract_defects": n,
                "head": head, **o}

    lock = {"ts": TS(2), "kind": "test_lock", "wo": "WO-51"}

    def gr(m: int, role: str) -> dict:
        return {"ts": TS(m), "kind": "gate_run", "wo": "WO-51", "slice": "WO-51", "role": role, "only": [],
                "purpose": "verdict", "passed": True, "target_sha": head, "run_file": f"reports/runs/old{m}.json"}

    def flow(evs_: list[dict], defects: int) -> tuple[int, str | None, str]:
        write_events(p, evs_)
        rc0, o0, e0 = mk(p, "review", "codex", "--round", "2", "--wo", "WO-51", "--defects", str(defects))
        n0 = len([e for e in ledger(p) if e.get("kind") == "gate_run"])
        rc, out, err = run(p, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--wo", "WO-51")
        runs = [e for e in ledger(p) if e.get("kind") == "gate_run"]
        return rc0 + rc, (runs[-1].get("purpose") if len(runs) > n0 else None), (o0 + e0 + out + err)[-200:]

    rc, pu, out = flow([cls(), rev0(1), lock, gr(3, "test_author")], 3)
    case("B31-01 (R6-2 a) 잠금 → test_author 전체 실행 → mark.py review --defects 3 (scope 없음) → 구현자 전체 실행 → purpose speculative (구현자 아닌 실행은 판정으로 안 셈)",
         rc == 0 and pu == "speculative", f"{rc} {pu} {out}")
    rc, pu, out = flow([cls(), rev0(1), lock, gr(3, "implementer")], 2)
    case("B31-02 (guard, R6-2 b) 잠금 → 구현자 판정 실행 → 검토 defects 2 (scope 없음) → 재실행 → purpose verdict",
         rc == 0 and pu == "verdict", f"{rc} {pu} {out}")

    s, simpl, _ = fresh(base, "b31s")
    git(s, "tag", "-a", "wo51-base", "-m", "b", simpl)
    s0, _, _ = fresh(base, "b31t")  # 기준 태그 없음 → S1-S5
    put(s0, [cls()])
    rc, d, out = stepx(s0)
    rcmds = [str(c) for c in (d.get("commands") or []) if "mark.py review" in str(c)]
    case("B31-03 (R6-2 c) step 단계 안내(S1-S5)의 검토 기록 명령에 --scope tests", bool(rcmds) and all("--scope tests" in c for c in rcmds), f"{rcmds} {out[-150:]}")
    put(s, [cls(), H3])
    rc, d, out = stepx(s, "--check", "delegate")
    case("B31-04 (R6-2 c) D3 막힘 메시지의 검토 기록 명령에 --scope tests", "D3" in codes(d) and "--scope tests" in msg(d, "D3"), f"{msg(d, 'D3')} {out[-150:]}")
    put(s, [cls(), H3, LOCK, usage(1), verdict(T4, simpl)])
    rc, d, out = stepx(s, "--check", "close")
    case("B31-05 (R6-2 c) C5 의 검토 기록 누락 메시지(판정 뒤)에 --scope impl", "C5" in codes(d) and "--scope impl" in msg(d, "C5"), f"{msg(d, 'C5')} {out[-150:]}")


# --------------------------------------------------------------------------- B32 · R6-3 D5 · C7 의 scope
def g_b32(case, base: Path) -> None:
    s, simpl, _ = fresh(base, "b32")
    git(s, "tag", "-a", "wo51-base", "-m", "b", simpl)
    t_rev = sc(rev(T1, "x"), "tests")
    base_evs = [cls(), H3, t_rev, LOCK, verdict(T4, simpl)]

    def d5(evs_: list[dict]) -> tuple[int, dict, str]:
        put(s, evs_)
        return stepx(s, "--check", "delegate")

    rc, d, out = d5(base_evs + [sc(rev(T5, simpl, 2, 2), "impl")])
    case("B32-01 (R6-3 a) D5: 시험 검토 0 → 잠금 → 판정 → 구현 검토(scope impl) 결함 2 → 재위임 점검에 D5 없음", "D5" not in codes(d), f"{codes(d)} {out[-150:]}")
    rc, d, out = d5(base_evs + [sc(rev(T5, simpl, 3, 2), "tests")])
    case("B32-02 (guard, R6-3) D5: 같은 순서에서 잠금 뒤 시험 검토(scope tests) 결함 3 → D5", "D5" in codes(d), f"{codes(d)} {out[-150:]}")

    p, impl, _ = fresh(base, "b32c")
    med = [cls(risk="medium"), sc(rev(T1, "x"), "tests"), H3, LOCK, usage(1), verdict(T4, impl)]

    def close(evs_: list[dict]) -> tuple[int, dict, str]:
        put(p, evs_)
        return step(p, "--check", "close")

    rc, d, out = close(med + [sc(rev(T5, impl, 2, 2), "impl"), sc(rev(T5, impl, 0, 3), "tests")])
    case("B32-03 (R6-3 b) C7: 판정 → 구현 검토 결함 2 → 시험 검토(scope tests) 결함 0 → 종료 점검에 C7 (tests 검토로 풀리지 않음)",
         rc == 1 and "C7" in codes(d), f"{rc} {codes(d)} {out[-150:]}")
    rc, d, out = close(med + [sc(rev(T5, impl, 0, 2), "impl")])
    case("B32-04 (guard, R6-3) C7: 판정 → 구현 검토 결함 0 → C7 없음", "C7" not in codes(d), f"{codes(d)} {out[-150:]}")


# --------------------------------------------------------------------------- B33 · R6-4 잠금 --wo 필수 범위
def g_b33(case, base: Path) -> None:
    def locks(p: Path) -> list[dict]:
        return [e for e in ledger(p) if e.get("kind") == "test_lock"] if (p / "reports" / "events.jsonl").exists() else []

    q, _, _ = fresh(base, "b33a")
    git(q, "worktree", "add", "-q", str(base / "wt33"), "-b", "wtb33", "HEAD")
    before = (q / "config" / "test_lock.json").read_bytes()
    rc, out, err = run(q, "harness/check_protected_paths.py", "--write-lock")
    case("B33-01 (R6-4 a) 연결된 작업 트리가 하나 더 있는 주 작업 트리에서 --wo 없이 --write-lock → 종료 2 · 잠금 파일 불변 · test_lock 기록 없음",
         rc == 2 and (q / "config" / "test_lock.json").read_bytes() == before and not locks(q), f"{rc} {err[-150:]} {locks(q)}")
    rc, out, err = run(q, "harness/check_protected_paths.py", "--write-lock", "--wo", "WO-51")
    case("B33-02 (guard) 같은 곳에서 --wo WO-51 → 종료 0 · test_lock.wo == WO-51",
         rc == 0 and bool(locks(q)) and locks(q)[-1].get("wo") == "WO-51", f"{rc} {err[-150:]} {locks(q)}")

    r, _, _ = fresh(base, "b33b")
    write_events(r, [{"ts": TS(1), "kind": "test_lock", "wo": "WO-52", "files": 3}])
    before = (r / "config" / "test_lock.json").read_bytes()
    rc, out, err = run(r, "harness/check_protected_paths.py", "--write-lock")
    case("B33-03 (R6-4 b) 단일 작업 트리 · 원장에 wo 있는 test_lock 이 이미 있음 → --wo 없이 --write-lock → 종료 2 · 잠금 파일 불변 · 기록 추가 없음",
         rc == 2 and (r / "config" / "test_lock.json").read_bytes() == before and len(locks(r)) == 1, f"{rc} {err[-150:]} {locks(r)}")

    t, _, _ = fresh(base, "b33c")
    write_events(t, [{"ts": TS(1), "kind": "test_lock", "files": 3}])
    rc, out, err = run(t, "harness/check_protected_paths.py", "--write-lock")
    case("B33-04 (guard, R6-4 c) 단일 작업 트리 · 옛 원장(wo 없는 잠금만) → --wo 없이 → 종료 0 · 경고(--wo 언급) · 기록 추가",
         rc == 0 and "--wo" in err and len(locks(t)) == 2, f"{rc} {err[-150:]} {locks(t)}")


# --------------------------------------------------------------------------- B40 · R8-1 새 슬라이스 면제 = 자기 판정 기록
NEWV = "[slice.WO-60]"


def news(files: list[str], tests: list[str] | None = None) -> str:
    return SLICES2 + ('\n[slice.WO-60]\ntitle = "n"\nfiles = ' + json.dumps(files)
                      + "\ntests = " + json.dumps(tests or []) + "\n")


def v60(sha: str, passed: bool = True, **over: object) -> dict:
    """새 슬라이스 WO-60 자신의 판정 실행 (target_sha = sha)."""
    return verdict(T5, sha, passed, **{"wo": "WO-60", "slice": "WO-60", "run_file": "reports/runs/v60.json", **over})


def c6_ns(p: Path, sha: str, changes: dict[str, str], extra=None, after: dict[str, str] | None = None) -> tuple[int, dict, str]:
    """sha 에서 WO-51 판정 → changes 커밋(= H) → (after 가 있으면 그 커밋을 하나 더) → 원장에 extra(H) 를 더해 close 검사."""
    git(p, "reset", "-q", "--hard", sha)
    for rel, text in changes.items():
        fp = p / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(text, encoding="utf-8", newline="\n")
    git(p, "add", "-A")
    git(p, "add", "-f", *changes.keys())  # 무시 규칙에 걸리는 파일(__pycache__ pyc)도 강제로 커밋
    git(p, "commit", "-qm", "after verdict")
    h = git(p, "rev-parse", "HEAD")
    if after:
        for rel, text in after.items():
            fp = p / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(text, encoding="utf-8", newline="\n")
        git(p, "add", "-A")
        git(p, "commit", "-qm", "after ns verdict")
    put(p, PRE + [usage(1), verdict(T4, sha)] + (list(extra(h)) if extra else []))
    return step(p, "--check", "close")


def g_b40(case, base: Path) -> None:
    p, impl, _ = fresh(base, "b40")

    def blocked(rc: int, d: dict, path: str, reason: str | None = "자기 판정 기록 없음") -> bool:
        m = msg(d, "C6")
        return (rc == 1 and "C6" in codes(d) and path in m and not any(path in x for x in c6_ign(d))
                and (reason is None or reason in m))

    def passed_ign(rc: int, d: dict, *paths: str) -> bool:
        ig = c6_ign(d)
        return rc == 0 and "C6" not in codes(d) and all(any(w in x for x in ig) for w in paths)

    def show(rc: int, d: dict) -> str:
        return f"{rc} {msg(d, 'C6')[-260:]} ign={c6_ign(d)}"

    ok_v = lambda h: [v60(h)]  # noqa: E731

    # ── 판정 기록 없음 → 어떤 새 파일이든 막힘 (r3 N3 · r4 M1 경로 포함)
    for cid, files, rel, body in (
        ("B40-01", ["src/a"], "src/a/__init__.py", "X = 99\n"),
        ("B40-02", ["a.py"], "a.py", "X = 99\n"),
        ("B40-03", ["src/__pycache__"], "src/__pycache__/a.cpython-313.pyc", "pyc\n"),
        ("B40-04", ["conftest.py"], "conftest.py", "import os\n"),
        ("B40-05", ["src/n.py"], "src/n.py", "n = 1\n"),
    ):
        rc, d, _ = c6_ns(p, impl, {"config/slices.toml": news(files), rel: body})
        case(f"{cid} (R8-1) 새 슬라이스 WO-60 의 새 {rel} · WO-60 판정 기록 없음 → C6 · 사유 `자기 판정 기록 없음`",
             blocked(rc, d, rel), show(rc, d))

    # ── 자기 판정 기록이 같은 내용을 포함 → 통과
    ch = {"config/slices.toml": news(["src/n.py"], ["tests/test_n.py"]), "src/n.py": "n = 1\n", "tests/test_n.py": "def test_n(): pass\n"}
    rc, d, _ = c6_ns(p, impl, ch, ok_v)
    case("B40-06 [가드] (R8-1) WO-60 의 통과 판정(target_sha = 그 파일을 넣은 커밋) → 종료 0 · src/n.py · tests/test_n.py 가 c6_ignored",
         passed_ign(rc, d, "src/n.py", "tests/test_n.py"), show(rc, d))
    rc, d, _ = c6_ns(p, impl, {"config/slices.toml": news(["web"]), "web/index.css": "a{}\n"}, ok_v)
    case("B40-07 [가드] (R8-1, r4 권고 1) 언어와 무관한 새 파일 web/index.css + WO-60 판정 → 통과",
         passed_ign(rc, d, "web/index.css"), show(rc, d))
    rc, d, _ = c6_ns(p, impl, {"config/slices.toml": news(["src/newpkg"]), "src/newpkg/__init__.py": "\n"}, ok_v)
    case("B40-08 [가드] (R8-1) 공유 파일 이름이어도(src/newpkg/__init__.py) WO-60 판정이 포함하면 통과 — 이름 목록 없음",
         passed_ign(rc, d, "src/newpkg/__init__.py"), show(rc, d))

    # ── 판정 기록이 있어도 조건을 어기면 막힘
    rc, d, _ = c6_ns(p, impl, ch, ok_v, after={"src/n.py": "n = 99\n"})
    case("B40-09 (R8-1 3) WO-60 판정 뒤 src/n.py 를 바꿔 커밋(판정 내용 ≠ HEAD) → C6 · src/n.py",
         blocked(rc, d, "src/n.py", None), show(rc, d))
    rc, d, _ = c6_ns(p, impl, ch, lambda h: [v60(h, passed=False)])
    case("B40-10 (R8-1) WO-60 판정이 실패(passed false) → C6",
         blocked(rc, d, "src/n.py", None), show(rc, d))
    rc, d, _ = c6_ns(p, impl, ch, lambda h: [v60(h, wo="WO-61", slice="WO-61")])
    case("B40-11 (R8-1) 다른 슬라이스 WO-61 의 판정 기록만 있음 → C6",
         blocked(rc, d, "src/n.py"), show(rc, d))
    rc, d, _ = c6_ns(p, impl, ch, lambda h: [v60(h, purpose="speculative")])
    case("B40-12 (R8-1) WO-60 의 예비 실행(purpose speculative)만 있음 → C6",
         blocked(rc, d, "src/n.py"), show(rc, d))
    # 판정 커밋의 slices.toml 에 WO-60 이 없음: 파일만 먼저 커밋해 판정 → 그 뒤 선언
    rc, d, _ = c6_ns(p, impl, {"src/n.py": "n = 1\n"}, lambda h: [v60(h)], after={"config/slices.toml": news(["src/n.py"])})
    case("B40-13 (R8-1 2) WO-60 판정 커밋의 slices.toml 에 WO-60 선언이 없음(판정 뒤 선언) → C6 · src/n.py",
         blocked(rc, d, "src/n.py", None), show(rc, d))
    rc, d, _ = c6_ns(p, impl, ch, lambda h: [v60("0" * 40)])
    case("B40-14 (R8-1 1) WO-60 판정의 target_sha 가 저장소에 없는 커밋 → C6",
         blocked(rc, d, "src/n.py", None), show(rc, d))

    p1, _, _ = fresh(base, "b40m")
    git(p1, "rm", "-q", "config/slices.toml")
    git(p1, "commit", "-qm", "drop slices")
    x1 = git(p1, "rev-parse", "HEAD")
    rc, d, _ = c6_at(p1, x1, {"config/slices.toml": SLICES2, "src/b.py": "y = 9\n"})
    case("B40-15 (R7-1 다 유지) 판정 시점 slices.toml 없음 → C6 · 경로 slices.toml 포함",
         rc == 1 and "C6" in codes(d) and "slices.toml" in msg(d, "C6"), show(rc, d))


# --------------------------------------------------------------------------- B41 · R7-3 작업 트리 수 · 안내
def g_b41(case, base: Path) -> None:
    def locks(p: Path) -> list[dict]:
        return [e for e in ledger(p) if e.get("kind") == "test_lock"] if (p / "reports" / "events.jsonl").exists() else []

    q, _, _ = fresh(base, "b41a")
    wt = base / "wt41"
    git(q, "worktree", "add", "-q", str(wt), "-b", "wtb41", "HEAD")
    shutil.rmtree(wt)
    pl = git(q, "worktree", "list", "--porcelain")
    rc, out, err = run(q, "harness/check_protected_paths.py", "--write-lock")
    case("B41-01 (R7-3) 연결된 작업 트리 폴더를 지워 prunable 만 남음 · 원장 비어 있음 → --wo 없이 --write-lock → 종료 0 · 경고 · 기록 추가",
         "prunable" in pl and rc == 0 and "--wo" in err and len(locks(q)) == 1, f"{rc} {err[-200:]} {locks(q)} prunable={'prunable' in pl}")
    case("B41-02 (R7-3) prunable 제외 경고에 --wo 안내 포함",
         rc == 0 and "--wo" in err, err[-200:])
    r, _, _ = fresh(base, "b41b")
    git(r, "worktree", "add", "-q", str(base / "wt41b"), "-b", "wtb41b", "HEAD")
    rc, out, err = run(r, "harness/check_protected_paths.py", "--write-lock")
    case("B41-03 (R7-3) 살아 있는 작업 트리가 2개 → 종료 2 · 메시지에 `git worktree prune`",
         rc == 2 and "git worktree prune" in (out + err), f"{rc} {(out + err)[-200:]}")


GROUPS = [("B1", g_b1), ("B2", g_b2), ("B3", g_b3), ("B5", g_b5), ("B6", g_b6), ("B7", g_b7), ("B8", g_b8), ("B9", g_b9),
          ("B20", g_b20), ("B21", g_b21), ("B22", g_b22),
          ("B30", g_b30), ("B31", g_b31), ("B32", g_b32), ("B33", g_b33),
          ("B40", g_b40), ("B41", g_b41)]


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: object, detail: str = "") -> None:
        results.append((name, bool(good), str(detail)[:300]))

    base = Path(tempfile.mkdtemp(prefix="h214b-"))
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
