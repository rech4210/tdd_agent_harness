"""WO-H214 묶음 A (R6 재사용 검증 · 깨끗함 판정 · R7 종료 코드) Red 사례.

check_h214_mutation_admission_cases.py 에서 병렬 실행을 위해 분리된 모듈 (WO-H315).
Windows 에서는 변이 도구가 WSL 로 가므로 건너뛴다(통과 · SKIP 표기).
"""
from __future__ import annotations

import json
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
    count_lines,
    git,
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
        case("A22 재사용 (SKIP: Windows 는 변이 도구가 WSL 로 감 — 리눅스에서 실행)", True, "SKIP")
        return
    run_r6_r7_cases(base_dir, case, guarded)


def main() -> int:
    return run_suite(_run_all)


def run_r6_r7_cases(base_dir: Path, case, guarded) -> None:
    clean_base, _pre_c, tests_c = build_base(base_dir, "base_clean", noisy=False)

    # ── R6-6: 재사용 검증 (WO-H214 r6 추가 계약) ──
    def r6_reuse() -> None:
        def tamper(repo: Path, fn) -> None:
            for f in cache_files(repo):
                doc = json.loads(f.read_text(encoding="utf-8"))
                fn(doc["raw"])
                f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

        def mismatch_ok(res) -> bool:
            r1, g1, files1, r2, g2, calls, evs = res
            det = g2.get("detail", "")
            return (
                no_reuse_ok(res) and "테스트별 변이 재사용 안 함" in det and "변이 결과 불일치" in det
            )

        def tampered(tag: str, fn):
            rp_, _ = variant(clean_base, base_dir / f"c_R6_{tag}", "A")
            return two_cache_runs(base_dir, tests_c, rp_, f"r6{tag}", "A", lambda r: tamper(r, fn))

        # (a) 저장된 원자료가 본 변이 실행 결과와 다르면 재사용하지 않는다
        def drop_mutant(raw: dict) -> None:
            raw["mutants"].pop("m_0", None)

        res = tampered("drop", drop_mutant)
        case(
            "A70 (R6-6a) 저장된 원자료에서 변이 ID 하나(m_0)가 빠지면 재사용하지 않고 테스트별 실행을 다시 한다(호출 2회) · `테스트별 변이 재사용 안 함` · `변이 결과 불일치`",
            mismatch_ok(res), show_cache_run(*res),
        )

        def flip_survived(raw: dict) -> None:
            # 본 실행은 m_1 을 잡았다(detected)고 하는데 저장 원자료는 아무 테스트도 못 잡은 것으로 적혀 있다
            raw["mutants"]["m_1"] = {"status": "survived", "killed_by": []}
            for tinfo in raw["tests"].values():
                tinfo["detected"] = [m for m in tinfo.get("detected", []) if m != "m_1"]

        res = tampered("flip", flip_survived)
        case(
            "A71 (R6-6a) 저장된 원자료에서 본 실행이 잡은 변이(m_1)가 안 잡힌 것으로 바뀌면(어느 테스트에도 안 잡힘) 재사용하지 않는다 · `변이 결과 불일치`",
            mismatch_ok(res), show_cache_run(*res),
        )

        res = tampered("empty", lambda raw: (raw.__setitem__("tests", {}), raw.__setitem__("mutants", {})))
        case(
            "A72 (R6-6a) 저장된 원자료가 비어 있으면(tests · mutants 모두 빈 객체) 재사용하지 않는다 · `변이 결과 불일치`",
            mismatch_ok(res), show_cache_run(*res),
        )

        # 본 변이 실행 결과가 같은 트리에서 달라지면(가짜 mutmut 이 m_0 을 살아남은 것으로 씀) 저장 원자료와 어긋난다
        rs_, _ = variant(clean_base, base_dir / "c_R6_survive", "A")
        lgs = base_dir / "r6_survive.log"
        lgs.unlink(missing_ok=True)
        s1, gs1 = run_gates(rs_, tests_c, "A", env={"FAKE_PT_LOG": str(lgs)})
        fs1 = cache_files(rs_)
        s2, gs2 = run_gates(rs_, tests_c, "A", env={"FAKE_PT_LOG": str(lgs), "FAKE_MUT_SURVIVE": "m_0"})
        ds2 = gs2.get("detail", "")
        case(
            "A73 (R6-6a) 같은 트리 · 같은 키인데 본 변이 실행이 m_0 을 살아남은 것으로 보고하면 재사용하지 않는다(호출 2회) · `변이 결과 불일치`",
            s1.returncode == 0 and len(fs1) == 1 and s2.returncode == 0 and count_lines(lgs) == 2
            and "테스트별 변이 재사용:" not in ds2 and "테스트별 변이 재사용 안 함" in ds2 and "변이 결과 불일치" in ds2,
            f"rc1={s1.returncode} rc2={s2.returncode} calls={count_lines(lgs)} detail={ds2[-300:]}",
        )

        rg_, _ = variant(clean_base, base_dir / "c_R6_guard", "A")
        res = two_cache_runs(base_dir, tests_c, rg_, "r6guard", "A", lambda r: None)
        r1, g1, files1, r2, g2, calls, evs = res
        case(
            "A74 [가드] (R6-6a) 원자료 조작 · 본 실행 변화가 없으면 재사용한다(호출 1회 · `테스트별 변이 재사용:` · 불일치 문구 없음)",
            r1.returncode == 0 and len(files1) == 1 and r2.returncode == 0 and calls == 1 and reuse_in(g2)
            and "변이 결과 불일치" not in g2.get("detail", ""),
            show_cache_run(*res),
        )

        # (b) 깨끗함 판정: 보이지 않는 입력이 있으면 저장 · 재사용 없음
        def refused_ok(repo: Path, res) -> bool:
            r1, g1, files1, r2, g2, calls, evs = res
            return (
                r1.returncode == 0 and r2.returncode == 0 and calls == 2 and files1 == [] and cache_files(repo) == []
                and not reuse_in(g2) and not (evs and evs[-1].get("g6_reuse"))
            )

        # (1) git 무시된 소스 확장자 파일 (src/ 아래, 어댑터 캐시 폴더 · reports/ 밖)
        ri, _ = variant(clean_base, base_dir / "c_R6_ignored", "A")
        put(ri, ".gitignore", (ri / ".gitignore").read_text(encoding="utf-8") + "src/demo/_gen.py\n")
        commit_all(ri, "ignore gen")
        put(ri, "src/demo/_gen.py", "GEN = 1\n")
        res = two_cache_runs(base_dir, tests_c, ri, "r6ign", "A", lambda r: None)
        st = git(ri, "status", "--porcelain", "--ignored")
        case(
            "A75 (R6-6b) git 이 무시하는 소스 파일(src/demo/_gen.py)이 있으면 저장도 재사용도 없다 — 두 번 모두 실행(호출 2회) · 캐시 파일 0개",
            refused_ok(ri, res), show_cache_run(*res) + f" status={st[-120:]}",
        )

        # (2) assume-unchanged 로 가린 추적 파일 변경
        # (3) skip-worktree 로 가린 추적 파일 변경
        for cid, label, flag in (
            ("A76", "assume-unchanged", "--assume-unchanged"),
            ("A77", "skip-worktree", "--skip-worktree"),
        ):
            rh, _ = variant(clean_base, base_dir / f"c_R6_{label}", "A")
            put(rh, "src/demo/a.py", (rh / "src/demo/a.py").read_text(encoding="utf-8") + "# 숨긴 변경\n")
            git(rh, "update-index", flag, "src/demo/a.py")
            visible = git(rh, "status", "--porcelain", "--untracked-files=no")
            res = two_cache_runs(base_dir, tests_c, rh, f"r6{label[:3]}", "A", lambda r: None)
            case(
                f"{cid} (R6-6b) `git update-index {flag}` 로 가린 추적 파일(src/demo/a.py) 변경이 있으면 저장도 재사용도 없다 — 두 번 모두 실행(호출 2회) · 캐시 파일 0개",
                visible == "" and refused_ok(rh, res), show_cache_run(*res) + f" visible_status={visible!r}",
            )

        # (4) [가드] 어댑터 캐시 폴더 · reports/ 안의 무시된 파일은 깨끗함을 깨지 않는다
        rk, _ = variant(clean_base, base_dir / "c_R6_cachedirs", "A")
        put(rk, ".pytest_cache/x.py", "X = 1\n")
        put(rk, "src/demo/__pycache__/x.py", "X = 1\n")
        put(rk, "reports/x.py", "X = 1\n")
        res = two_cache_runs(base_dir, tests_c, rk, "r6dirs", "A", lambda r: None)
        r1, g1, files1, r2, g2, calls, evs = res
        case(
            "A78 [가드] (R6-6b) 무시된 .pytest_cache/ · __pycache__/ · reports/ 아래의 .py 파일은 깨끗함을 깨지 않는다 — 재사용(호출 1회 · 캐시 1개)",
            r1.returncode == 0 and len(files1) == 1 and r2.returncode == 0 and calls == 1 and reuse_in(g2),
            show_cache_run(*res),
        )

        # 계약 모호: mutants/ 는 cache_ignore_names 에 없지만 실제 변이 도구가 전체 실행 때 저장소 루트에 만든다
        rm_, _ = variant(clean_base, base_dir / "c_R6_mutants", "A")
        put(rm_, "mutants/x.py", "X = 1\n")
        res = two_cache_runs(base_dir, tests_c, rm_, "r6mut", "A", lambda r: None)
        r1, g1, files1, r2, g2, calls, evs = res
        case(
            "A79 [가드·계약 모호] (R6-6b) 무시된 mutants/ 아래의 .py 파일(변이 도구 산출물)도 깨끗함을 깨지 않는다 — 재사용(호출 1회)",
            r1.returncode == 0 and len(files1) == 1 and r2.returncode == 0 and calls == 1 and reuse_in(g2),
            show_cache_run(*res),
        )

    guarded("A70~A79", r6_reuse)

    # ── R7-2: 재사용 대조의 "잡힘" = classify_exit_code == detected (WO-H214 r7) ──
    def r7_codes() -> None:
        def flip_m1(repo: Path) -> None:
            for f in cache_files(repo):
                doc = json.loads(f.read_text(encoding="utf-8"))
                raw = doc["raw"]
                raw["mutants"]["m_1"] = {"status": "survived", "killed_by": []}
                for tinfo in raw["tests"].values():
                    tinfo["detected"] = [m for m in tinfo.get("detected", []) if m != "m_1"]
                f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

        def coded(tag: str, code: int):
            rp_, _ = variant(clean_base, base_dir / f"c_R7_{tag}", "A")
            lg = base_dir / f"r7_{tag}.log"
            lg.unlink(missing_ok=True)
            c1, g1 = run_gates(rp_, tests_c, "A", env={"FAKE_PT_LOG": str(lg)})
            f1 = cache_files(rp_)
            flip_m1(rp_)
            c2, g2 = run_gates(rp_, tests_c, "A", env={"FAKE_PT_LOG": str(lg), "FAKE_MUT_CODE": f"m_1={code}"})
            return c1, f1, c2, g2, count_lines(lg)

        for cid, tag, code, want_reuse, label in (
            ("A80", "c35", 35, True, "35(suspicious)"),
            ("A81", "c77", 77, True, "모르는 코드 77"),
            ("A82", "c3", 3, False, "3(잡힘)"),
        ):
            c1, f1, c2, g2, calls = coded(tag, code)
            det = g2.get("detail", "")
            if want_reuse:
                # 조작으로 m_1 을 못 잡게 했으니 입장은 실패할 수 있다 — 재사용 여부만 본다
                good = (c1.returncode == 0 and len(f1) == 1 and calls == 1
                        and "테스트별 변이 재사용:" in det and "변이 결과 불일치" not in det)
                name = (f"{cid} (R7-2) 본 실행이 m_1 을 {label} 로 보고하고 저장 원자료도 m_1 을 못 잡은 것으로 적혀 있으면 "
                        "일치 → 재사용(호출 1회 · 불일치 문구 없음, 입장 결과는 보지 않음)")
            else:
                good = (c1.returncode == 0 and len(f1) == 1 and c2.returncode == 0 and calls == 2
                        and "변이 결과 불일치" in det)
                name = (f"{cid} [가드] (R7-2) 본 실행이 m_1 을 {label} 로 보고하는데 저장 원자료는 못 잡은 것 → "
                        "불일치 → 다시 실행(호출 2회)")
            case(name, good, f"rc1={c1.returncode} rc2={c2.returncode} calls={calls} detail={det[-250:]}")

    guarded("A80~A82", r7_codes)


if __name__ == "__main__":
    sys.exit(main())
