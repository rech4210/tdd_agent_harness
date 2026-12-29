"""WO-H214 묶음 A (A5 · R5 캐시 키 · 오류 처리) Red 사례.

check_h214_mutation_admission_cases.py 에서 병렬 실행을 위해 분리된 모듈 (WO-H315).
Windows 에서는 변이 도구가 WSL 로 가므로 건너뛴다(통과 · SKIP 표기).
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from _h214_mutation_helpers import (  # noqa: E402
    IS_WINDOWS,
    build_base,
    cache_files,
    commit_all,
    common_dir,
    count_lines,
    git,
    last_events,
    no_reuse_ok,
    put,
    reuse_in,
    run_gates,
    run_suite,
    show_cache_run,
    two_cache_runs,
    variant,
)


def _run_all(base_dir: Path, case, guarded) -> None:
    if IS_WINDOWS:
        case("A21 재사용 저장 (SKIP: Windows 는 변이 도구가 WSL 로 감 — 리눅스에서 실행)", True, "SKIP")
        return
    run_a5_r5_cases(base_dir, case, guarded)


def main() -> int:
    return run_suite(_run_all)


def run_a5_r5_cases(base_dir: Path, case, guarded) -> None:
    clean_base, pre_c, tests_c = build_base(base_dir, "base_clean", noisy=False)

    # ── A5: 테스트별 변이 보고서 재사용 ──
    def a5() -> None:
        repo, cfg_sha = variant(clean_base, base_dir / "c_A5", "A")
        pt_log = base_dir / "a5_pt.log"
        pt_log.unlink(missing_ok=True)
        env = {"FAKE_PT_LOG": str(pt_log)}
        r1, g1 = run_gates(repo, tests_c, "A", env=env)
        files1 = cache_files(repo)
        case(
            "A22 첫 실행: 테스트별 실행 1회 · <git 공용 폴더>/harness-cache/g6/<키>.json 1개 저장 · 재사용 표시 없음",
            r1.returncode == 0 and count_lines(pt_log) == 1 and len(files1) == 1
            and "테스트별 변이 재사용" not in g1.get("detail", ""),
            f"rc={r1.returncode} calls={count_lines(pt_log)} cache={[f.name for f in files1]} detail={g1.get('detail', '')[-300:]}",
        )
        key = files1[0].stem if files1 else ""
        r2, g2 = run_gates(repo, tests_c, "A", env=env)
        det2 = g2.get("detail", "")
        evs = last_events(repo)
        case(
            "A23 같은 입력 두 번째 실행: 테스트별 실행기를 부르지 않고(호출 1회 그대로) `테스트별 변이 재사용: <키 앞 12자>`",
            r2.returncode == 0 and count_lines(pt_log) == 1 and bool(key)
            and f"테스트별 변이 재사용: {key[:12]}" in det2,
            f"rc={r2.returncode} calls={count_lines(pt_log)} key={key[:12]} detail={det2[-400:]}",
        )
        case(
            "A24 gate_run 의 g6_reuse = 키, 첫 실행 기록에는 재사용 키 없음",
            len(evs) >= 2 and evs[-1].get("g6_reuse") == key and key != "" and not evs[0].get("g6_reuse"),
            f"g6_reuse={[e.get('g6_reuse') for e in evs]} key={key}",
        )
        case(
            "A25 [가드] 재사용해도 입장 판정은 매번 다시 한다 — G6 상세에 `[새 테스트 입장(G6)]` · `통과`",
            "[새 테스트 입장(G6)]" in det2 and "통과" in det2.split("[새 테스트 입장(G6)]", 1)[-1],
            det2[-300:],
        )
        r3, g3 = run_gates(repo, tests_c, "A", "--no-g6-cache", env=env)
        case(
            "A26 `--no-g6-cache`: 재사용하지 않고 테스트별 실행을 다시 한다(호출 2회)",
            r3.returncode == 0 and count_lines(pt_log) == 2 and "테스트별 변이 재사용" not in g3.get("detail", ""),
            f"rc={r3.returncode} calls={count_lines(pt_log)} err={r3.stderr[-200:]} detail={g3.get('detail', '')[-300:]}",
        )

        # 테스트 파일 · 대상 소스 내용이 바뀌면 키가 바뀌어 재사용하지 않는다
        for label, rel, extra_line in (("테스트 파일", "tests/unit/test_a.py", "# 바꿈\n"), ("슬라이스 대상 소스", "src/demo/a.py", "# 바꿈\n")):
            rp, _ = variant(clean_base, base_dir / f"c_A5_{label[:2]}", "A")
            lg = base_dir / f"a5_{label[:2]}.log"
            lg.unlink(missing_ok=True)
            e2 = {"FAKE_PT_LOG": str(lg)}
            run_gates(rp, tests_c, "A", env=e2)
            put(rp, rel, (rp / rel).read_text(encoding="utf-8") + extra_line)
            commit_all(rp, "change")
            rr, gg = run_gates(rp, tests_c, "A", env=e2)
            case(
                f"A27 {label} 내용이 커밋으로 바뀌면 재사용하지 않고 다시 실행(호출 2회) · 저장은 새 키",
                rr.returncode == 0 and count_lines(lg) == 2 and "테스트별 변이 재사용" not in gg.get("detail", "")
                and len(cache_files(rp)) == 2,
                f"rc={rr.returncode} calls={count_lines(lg)} cache={len(cache_files(rp))} detail={gg.get('detail', '')[-200:]}",
            )

        # 키 대상 파일에 커밋 안 된 변경(추적 파일)이 있으면 저장도 재사용도 하지 않는다
        rd, _ = variant(clean_base, base_dir / "c_A5_dirty", "A")
        lgd = base_dir / "a5_dirty.log"
        lgd.unlink(missing_ok=True)
        ed = {"FAKE_PT_LOG": str(lgd)}
        put(rd, "src/demo/a.py", (rd / "src/demo/a.py").read_text(encoding="utf-8") + "# 커밋 안 함\n")
        d1, _ = run_gates(rd, tests_c, "A", env=ed)
        d2, gd2 = run_gates(rd, tests_c, "A", env=ed)
        case(
            "A28 [가드] 키 대상 추적 파일(src/demo/a.py)에 커밋 안 된 변경이 있으면 저장 · 재사용 없음 — 두 번 모두 실행(호출 2회) · 캐시 파일 0개",
            count_lines(lgd) == 2 and cache_files(rd) == [] and "테스트별 변이 재사용" not in gd2.get("detail", ""),
            f"calls={count_lines(lgd)} cache={[f.name for f in cache_files(rd)]} detail={gd2.get('detail', '')[-200:]}",
        )

        # 도구 실행 실패는 저장하지 않는다
        rf, _ = variant(clean_base, base_dir / "c_A5_fail", "A")
        lgf = base_dir / "a5_fail.log"
        lgf.unlink(missing_ok=True)
        f1, gf1 = run_gates(rf, tests_c, "A", env={"FAKE_PT_LOG": str(lgf), "FAKE_PT_FAIL": "1"})
        failed_cache = cache_files(rf)
        f2, gf2 = run_gates(rf, tests_c, "A", env={"FAKE_PT_LOG": str(lgf)})
        case(
            "A29 테스트별 도구 실행 실패(exit 3)는 G6 실패 · 아무것도 저장하지 않고, 다음 정상 실행은 재사용 없이 실제로 실행한다",
            f1.returncode == 1 and failed_cache == [] and f2.returncode == 0 and count_lines(lgf) == 2
            and "테스트별 변이 재사용" not in gf2.get("detail", "") and len(cache_files(rf)) == 1,
            f"fail_rc={f1.returncode} cache_after_fail={[f.name for f in failed_cache]} rc2={f2.returncode} calls={count_lines(lgf)}",
        )

    guarded("A22~A29", a5)

    # ── R5-1 · R5-2: 재사용 키 = 판정 대상 전체 트리 · 캐시 오류는 캐시 끔 (WO-H214 r5 추가 계약) ──
    def r5_cache() -> None:
        # (a) --slice 없이 --admission-base 만: 키에 판정 대상 소스가 들어가야 한다
        def make_noslice(name: str) -> Path:
            rp = base_dir / name
            shutil.copytree(clean_base, rp)
            put(rp, "src/demo/c.py", "def f(x):\n    return x\n")
            sp = '["src/demo/a.py", "src/demo/b.py", "src/demo/c.py", "src/demo/d.py", "src/demo/e.py"]'
            put(rp, "pyproject.toml", f'[project]\nname = "demo"\n\n[tool.mutmut]\nsource_paths = {sp}\ndebug = true\n')
            commit_all(rp, "cfg-noslice")
            return rp

        rp = make_noslice("c_R5_noslice")
        res = two_cache_runs(
            base_dir, tests_c, rp, "a", None,
            lambda r: (put(r, "src/demo/a.py", "def f(x):\n    return x + 0\n"), commit_all(r, "src change")),
            "--admission-base", pre_c,
        )
        case(
            "A50 (R5-1) --slice 없이 --admission-base: 변이 대상 소스를 커밋으로 고치면 재사용하지 않고 다시 실행(호출 2회 · 재사용 표시 · g6_reuse 없음)",
            no_reuse_ok(res), show_cache_run(*res),
        )

        # (b) 슬라이스 파일이 import 하는 슬라이스 밖 모듈
        rb, _ = variant(clean_base, base_dir / "c_R5_dep", "A")
        put(rb, "src/demo/helper.py", "def h(x):\n    return x\n")
        put(rb, "src/demo/a.py", "from demo.helper import h\n\n\ndef f(x):\n    return h(x)\n")
        commit_all(rb, "helper")
        res = two_cache_runs(
            base_dir, tests_c, rb, "b", "A",
            lambda r: (put(r, "src/demo/helper.py", "def h(x):\n    return x + 0\n"), commit_all(r, "helper change")),
        )
        case(
            "A51 (R5-1) 슬라이스 밖 모듈(슬라이스 파일이 import)을 커밋으로 고치면 재사용하지 않는다",
            no_reuse_ok(res), show_cache_run(*res),
        )

        # (c) conftest.py (tests/ 아래 · 저장소 루트)
        for label, rel in (("tests/conftest.py", "tests/conftest.py"), ("루트 conftest.py", "conftest.py")):
            rc_, _ = variant(clean_base, base_dir / f"c_R5_cf_{label[0]}", "A")
            res = two_cache_runs(
                base_dir, tests_c, rc_, f"c{label[0]}", "A",
                lambda r, rel=rel: (put(r, rel, "K = 1\n\n\ndef k():\n    return K\n"), commit_all(r, "conftest")),
            )
            case(f"A52{'a' if rel.startswith('tests') else 'b'} (R5-1) {label} 를 커밋으로 더하면 재사용하지 않는다", no_reuse_ok(res), show_cache_run(*res))

        # (d) [가드] 원장 위치 reports/ 아래 변경은 키에 들어가지 않는다 → 재사용
        rd, _ = variant(clean_base, base_dir / "c_R5_ledger", "A")

        def _ledger(r: Path) -> None:
            put(r, "reports/ledger_note.txt", "원장 기록\n")
            git(r, "add", "-f", "reports/ledger_note.txt")
            git(r, "commit", "-qm", "ledger")

        res = two_cache_runs(base_dir, tests_c, rd, "d", "A", _ledger)
        r1, g1, files1, r2, g2, calls, evs = res
        case(
            "A53 [가드] 커밋된 reports/ 아래 변경만 있으면 키가 같아 재사용한다(호출 1회 · `테스트별 변이 재사용:` · g6_reuse = 키)",
            r1.returncode == 0 and len(files1) == 1 and r2.returncode == 0 and calls == 1 and reuse_in(g2)
            and bool(evs) and evs[-1].get("g6_reuse") == files1[0].stem,
            show_cache_run(*res),
        )

        # (e) [가드] 무시되지 않은 미추적 파일이 있으면 저장도 재사용도 없다
        re_, _ = variant(clean_base, base_dir / "c_R5_untracked", "A")
        lge = base_dir / "r5_e.log"
        lge.unlink(missing_ok=True)
        put(re_, "scratch_notes.txt", "미추적\n")
        ee = {"FAKE_PT_LOG": str(lge)}
        e1, _ = run_gates(re_, tests_c, "A", env=ee)
        e2, ge2 = run_gates(re_, tests_c, "A", env=ee)
        case(
            "A54 [가드] 무시되지 않은 미추적 파일이 있으면 저장 · 재사용 없음 — 두 번 모두 실행(호출 2회) · 캐시 파일 0개",
            count_lines(lge) == 2 and cache_files(re_) == [] and not reuse_in(ge2),
            f"calls={count_lines(lge)} cache={[f.name for f in cache_files(re_)]} detail={ge2.get('detail', '')[-200:]}",
        )

        # R5-2: 저장소 쓰기 불가 (g6 자리에 파일)
        rw, _ = variant(clean_base, base_dir / "c_R5_nowrite", "A")
        hc = common_dir(rw) / "harness-cache"
        hc.mkdir(parents=True, exist_ok=True)
        (hc / "g6").write_text("폴더가 아니라 파일\n", encoding="utf-8")
        lgw = base_dir / "r5_w.log"
        lgw.unlink(missing_ok=True)
        w1, gw1 = run_gates(rw, tests_c, "A", env={"FAKE_PT_LOG": str(lgw)})
        case(
            "A55 (R5-2) 캐시 저장소를 쓸 수 없어도(g6 자리가 파일) G6 는 정상 결과(종료 0 · 트레이스백 없음) · 상세에 `테스트별 변이 재사용 안 함`",
            w1.returncode == 0 and gw1.get("passed") is True and "Traceback" not in w1.stderr
            and "테스트별 변이 재사용 안 함" in gw1.get("detail", ""),
            f"rc={w1.returncode} passed={gw1.get('passed')} err={w1.stderr[-300:]} detail={gw1.get('detail', '')[-250:]}",
        )

        # R5-2: 깨진 JSON
        rj, _ = variant(clean_base, base_dir / "c_R5_corrupt", "A")
        lgj = base_dir / "r5_j.log"
        lgj.unlink(missing_ok=True)
        ej = {"FAKE_PT_LOG": str(lgj)}
        j1, _ = run_gates(rj, tests_c, "A", env=ej)
        fj = cache_files(rj)
        for f in fj:
            f.write_text("{깨진 json", encoding="utf-8")
        j2, gj2 = run_gates(rj, tests_c, "A", env=ej)
        case(
            "A56 (R5-2) 저장된 캐시 JSON 이 깨져 있으면 캐시 끔: G6 정상 결과(종료 0 · 트레이스백 없음) · 다시 실행(호출 2회) · 상세에 `테스트별 변이 재사용 안 함` · 재사용 표시 없음",
            j1.returncode == 0 and len(fj) == 1 and j2.returncode == 0 and "Traceback" not in j2.stderr
            and count_lines(lgj) == 2 and "테스트별 변이 재사용 안 함" in gj2.get("detail", "")
            and "테스트별 변이 재사용:" not in gj2.get("detail", ""),
            f"rc1={j1.returncode} rc2={j2.returncode} calls={count_lines(lgj)} err={j2.stderr[-200:]} detail={gj2.get('detail', '')[-250:]}",
        )

    guarded("A50~A56", r5_cache)


if __name__ == "__main__":
    sys.exit(main())
