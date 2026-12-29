"""WO-H214 묶음 A (변이 · 입장) Red 사례 — 저장소 종단 및 A6 단위.

공유 상수 · 도우미는 _h214_mutation_helpers.py 로 분리되었으며,
A5/R5 · R6/R7 · HW-40 · HW-47 · HW-42/G0 사례는 check_h214_cache_a5_r5_cases.py · check_h214_cache_r6_r7_cases.py ·
check_h214_hw40_cases.py · check_h214_hw47_cases.py · check_h214_hw42_g0_cases.py 에서 병렬 실행한다.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from _h214_mutation_helpers import (  # noqa: E402
    GATES_TOML,
    IS_WINDOWS,
    MK,
    T,
    T1,
    T2,
    _pt_spec,
    build_base,
    commit_all,
    common_dir,
    git,
    last_events,
    make_mutants_dir,
    make_stream_runner,
    read_log,
    run_gates,
    run_suite,
    tracked_clean,
    variant,
    worktree_leftovers,
)


def _run_all(base_dir: Path, case, guarded) -> None:
    if IS_WINDOWS:
        for nm in (
            "A01 슬라이스 주입 G6 통과", "A05 슬라이스 B 같은 커밋 통과", "A11 입장 범위", "A16 입장 기준 경고",
        ):
            case(f"{nm} (SKIP: Windows 는 변이 도구가 WSL 로 감 — 리눅스에서 실행)", True, "SKIP")
    else:
        run_repo_cases(base_dir, case, guarded)
    run_unit_cases(base_dir, case, guarded)


def main() -> int:
    return run_suite(_run_all)


# ───────────────────────── 저장소 사례 (A1 · A2 · A3 · A4 · A5 · A6 종단) ─────────────────────────


def run_repo_cases(base_dir: Path, case, guarded) -> None:
    clean_base, pre_c, tests_c = build_base(base_dir, "base_clean", noisy=False)
    noisy_base, pre_n, tests_n = build_base(base_dir, "base_noisy", noisy=True)

    # ── A1 · A2: 전역 pyproject 에서 슬라이스 A · B 가 같은 커밋으로 각각 통과 ──
    def a1_a2() -> None:
        repo, head = variant(clean_base, base_dir / "g_global", "global")
        pyproj_before = (repo / "pyproject.toml").read_bytes()
        mut_log = base_dir / "g_global_mut.log"
        pt_log = base_dir / "g_global_pt.log"
        env = {"FAKE_MUT_LOG": str(mut_log), "FAKE_PT_LOG": str(pt_log)}

        ra, ga = run_gates(repo, tests_c, "A", env=env)
        log_a = read_log(mut_log)
        seen_a = log_a[-1] if log_a else {}
        case(
            "A01 --slice A: pyproject 가 전역 값이어도 G6 통과 (슬라이스 설정 주입, 불일치로 실패하지 않음)",
            ra.returncode == 0 and ga.get("passed") is True,
            f"rc={ra.returncode} detail={ga.get('detail', '')[:400]} err={ra.stderr[-200:]}",
        )
        case(
            "A02 G6 상세에 `변이 설정: 슬라이스 주입` 한 줄",
            "변이 설정: 슬라이스 주입" in ga.get("detail", ""),
            ga.get("detail", "")[:300],
        )
        cfg_a = seen_a.get("cfg", {})
        case(
            "A03 변이 도구가 본 설정 = 슬라이스 값(source_paths · 테스트 선택) + pyproject 의 슬라이스 밖 키(debug=true)",
            cfg_a.get("source_paths") == ["src/demo/a.py"]
            and cfg_a.get("pytest_add_cli_args_test_selection") == ["tests/unit/test_a.py"]
            and cfg_a.get("debug") is True,
            f"seen={seen_a}",
        )
        case(
            "A04 (A2) 주입된 실행은 슬라이스 테스트 선택 밖 모듈(test_c.py → 아직 없는 demo.c)을 수집하지 않는다",
            bool(log_a) and seen_a.get("errors") == [],
            f"seen={seen_a}",
        )

        rb, gb = run_gates(repo, tests_c, "B", env=env)
        log_b = read_log(mut_log)
        seen_b = log_b[-1].get("cfg", {}) if log_b else {}
        case(
            "A05 같은 커밋에서 pyproject 를 바꾸지 않고 --slice B 도 통과하며 B 의 설정이 주입된다 (A2)",
            rb.returncode == 0
            and gb.get("passed") is True
            and seen_b.get("source_paths") == ["src/demo/b.py"]
            and seen_b.get("pytest_add_cli_args_test_selection") == ["tests/unit/test_b.py"]
            and len(log_b) == len(log_a) + 1,
            f"rc={rb.returncode} seen={seen_b} detail={gb.get('detail', '')[:300]}",
        )
        case(
            "A06 저장소 pyproject.toml 은 실행 전후 바이트 불변이고 추적 파일도 깨끗하다 (덮어쓰고 되돌리기 금지)",
            (repo / "pyproject.toml").read_bytes() == pyproj_before
            and tracked_clean(repo)
            and git(repo, "rev-parse", "HEAD") == head,
            f"same={(repo / 'pyproject.toml').read_bytes() == pyproj_before} clean={tracked_clean(repo)}",
        )

        # 명시 mutation_config 도 주입 (슬라이스 값이 pyproject 값을 이긴다)
        rf, gf = run_gates(repo, tests_c, "F", env=env)
        log_f = read_log(mut_log)
        seen_f = log_f[-1].get("cfg", {}) if log_f else {}
        case(
            "A07 명시 mutation_config(debug=false 포함)도 주입 — 변이 도구가 debug=false 를 본다 · 불일치 실패 없음",
            rf.returncode == 0 and gf.get("passed") is True and seen_f.get("debug") is False
            and seen_f.get("source_paths") == ["src/demo/a.py"],
            f"rc={rf.returncode} seen={seen_f} detail={gf.get('detail', '')[:300]}",
        )
        case(
            "A08 A1 실행 뒤에도 저장소 pyproject.toml 불변 (명시 mutation_config 실행 포함)",
            (repo / "pyproject.toml").read_bytes() == pyproj_before and tracked_clean(repo),
            "",
        )
        left = worktree_leftovers(repo)
        case(
            "A40 (R2-2) 슬라이스 G6 뒤 작업 트리 안에 격리 실행 폴더 · 재사용 저장소가 없고, git 공용 폴더 harness-cache/mutation/ 에 있다",
            left == [] and (common_dir(repo) / "harness-cache" / "mutation").is_dir(),
            f"leftovers={left[:5]} mutation_dir={(common_dir(repo) / 'harness-cache' / 'mutation').is_dir()}",
        )

        # R2-1: 예비 기간(결함 0 검토 → 잠금 없음)의 --only 실행은 purpose speculative, 검토 PASS 뒤 잠금이 오면 self_check
        r_s, _g = run_gates(repo, tests_c, "A", "--wo", "WO-R21", env=env)
        ev_s = [e for e in last_events(repo) if e.get("wo") == "WO-R21"]
        case(
            "A41 (R2-1) 검토 기록 없는 WO 의 --only 실행 → gate_run purpose = speculative",
            bool(ev_s) and ev_s[-1].get("purpose") == "speculative",
            f"rc={r_s.returncode} purpose={ev_s[-1].get('purpose') if ev_s else None}",
        )
        ledger = repo / "reports" / "events.jsonl"
        with ledger.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"ts": "2099-01-01T00:00:00Z", "kind": "review_run", "wo": "WO-R21", "reviewer": "x",
                                 "round": 1, "contract_defects": 0, "head": head}) + "\n")
            fh.write(json.dumps({"ts": "2099-01-01T00:00:01Z", "kind": "test_lock", "wo": "WO-R21"}) + "\n")
        r_v, _g = run_gates(repo, tests_c, "A", "--wo", "WO-R21", env=env)
        ev_v = [e for e in last_events(repo) if e.get("wo") == "WO-R21"]
        case(
            "A42 (R2-1) 결함 0 검토 → 잠금 뒤의 --only 실행 → purpose = self_check (예비 아님)",
            len(ev_v) >= 2 and ev_v[-1].get("purpose") == "self_check",
            f"rc={r_v.returncode} purpose={ev_v[-1].get('purpose') if ev_v else None}",
        )

    guarded("A01~A08", a1_a2)

    # ── 전체 실행(--slice 없음)은 pyproject 그대로: 가드 ──
    def full_run_guard() -> None:
        repo, head = variant(clean_base, base_dir / "g_full", "global")
        mut_log = base_dir / "g_full_mut.log"
        env = {"FAKE_MUT_LOG": str(mut_log)}
        r, g = run_gates(repo, tests_c, None, env=env)
        seen = (read_log(mut_log) or [{}])[-1]
        cfg = seen.get("cfg", {})
        case(
            "A09 [가드] --slice 없는 전체 실행은 주입하지 않고 pyproject 그대로 쓴다 (전역 값 · 테스트 선택 없음 · test_c 수집 오류로 G6 실패)",
            bool(seen)
            and cfg.get("source_paths") == ["src/demo/stale.py"]
            and "pytest_add_cli_args_test_selection" not in cfg
            and seen.get("errors") and r.returncode == 1,
            f"rc={r.returncode} seen={seen}",
        )
        # H199 불일치 경로: 게이트 자체 expected_tool_config 가 pyproject 와 다르면 전체 실행에서 실패
        gates_path = repo / "config" / "gates.toml"
        gates_path.write_text(
            GATES_TOML + 'expected_tool_config = { source_paths = ["src/demo/a.py"] }\n', encoding="utf-8", newline="\n"
        )
        mut_log.unlink(missing_ok=True)
        r2, g2 = run_gates(repo, tests_c, None, env=env)
        case(
            "A10 [가드] 전체 실행의 H199 설정 대조(게이트 expected_tool_config)는 그대로 — 불일치 실패 · 변이 도구 미실행",
            r2.returncode == 1 and "pyproject" in g2.get("detail", "") and "source_paths" in g2.get("detail", "")
            and read_log(mut_log) == [],
            f"rc={r2.returncode} detail={g2.get('detail', '')[:300]}",
        )

    guarded("A09~A10", full_run_guard)

    # ── A3: 입장 범위 (슬라이스 밖 새 테스트는 세지도 검사하지도 않음) ──
    def a3() -> None:
        repo, head = variant(noisy_base, base_dir / "n_A", "A")
        ra, ga = run_gates(repo, tests_n, "A")
        det = ga.get("detail", "")
        evs = [e for e in last_events(repo) if e.get("slice") == "A"]
        case(
            "A11 --slice A: 슬라이스 밖 새 테스트(ID · 근거 없음: test_c1 · test_o1 · test_top · test_e1)가 있어도 입장 통과, 새 테스트 2개만 센다",
            ra.returncode == 0 and ga.get("passed") is True and "새 테스트 2개" in det,
            f"rc={ra.returncode} detail={det[-500:]}",
        )
        case(
            "A12 gate_run 의 g6_new_tests 도 범위 안 개수(2)",
            bool(evs) and evs[-1].get("g6_new_tests") == 2,
            f"events={[e.get('g6_new_tests') for e in evs]}",
        )

        repo_d, _ = variant(noisy_base, base_dir / "n_D", "D")
        rd, gd = run_gates(repo_d, tests_n, "D")
        det_d = gd.get("detail", "")
        case(
            "A13 nodeid 범위(`파일::TestK`): 그 클래스 아래 새 테스트 2개만 대상 — TestOther · 최상위 test_top 은 세지 않고 통과",
            rd.returncode == 0 and gd.get("passed") is True and "새 테스트 2개" in det_d,
            f"rc={rd.returncode} detail={det_d[-500:]}",
        )

        repo_e, _ = variant(noisy_base, base_dir / "n_E", "E")
        re_, ge = run_gates(repo_e, tests_n, "E")
        det_e = ge.get("detail", "")
        case(
            "A14 [가드] 범위 안 새 테스트에 ID · 근거가 없으면 G6 입장 실패 — test_e1 이 위반으로 나온다",
            re_.returncode == 1 and ge.get("passed") is False and "test_e1" in det_e,
            f"rc={re_.returncode} detail={det_e[-400:]}",
        )
        case(
            "A15 슬라이스 E 의 위반 목록에 다른 슬라이스 테스트(test_c1 · test_o1 · test_top)는 나오지 않는다",
            "test_e1" in det_e and not any(x in det_e for x in ("test_c1", "test_o1", "test_top")),
            f"detail={det_e[-500:]}",
        )

    guarded("A11~A15", a3)

    # ── A3: GT 도 같은 범위 (추적성 게이트를 가진 저장소) ──
    def a3_gt() -> None:
        repo, head = variant(noisy_base, base_dir / "n_GT", "A")
        gp = repo / "config" / "gates.toml"
        gp.write_text(
            GATES_TOML + '\n[[gate]]\nid = "GT"\nname = "추적성"\nkind = "traceability"\n', encoding="utf-8", newline="\n"
        )
        commit_all(repo, "gt")
        r, g = run_gates(repo, tests_n, "A", "--admission-base", pre_n, only="GT")
        evs = [e for e in last_events(repo) if e.get("slice") == "A"]
        det = g.get("detail", "")
        case(
            "A16 GT(--slice A): 새 테스트 입장도 슬라이스 범위 안만 — 슬라이스 밖 test_c1 · test_o1 등은 세지 않고, gt_new_tests=2",
            bool(evs) and evs[-1].get("gt_new_tests") == 2 and not any(x in det for x in ("test_c1", "test_o1", "test_e1")),
            f"rc={r.returncode} gt_new_tests={[e.get('gt_new_tests') for e in evs]} detail={det[-900:]}",
        )

    guarded("A16", a3_gt)

    # ── A4: 입장 기준 경고 ──
    def a4() -> None:
        repo, cfg_sha = variant(clean_base, base_dir / "c_A4", "A")
        # 테스트가 이미 기준에 들어 있는 명시 기준 (테스트 커밋 자체)
        r1, g1 = run_gates(repo, cfg_sha, "A", "--admission-base", tests_c)
        det1 = g1.get("detail", "")
        case(
            "A17 명시 입장 기준이 테스트 커밋 뒤(새 테스트 0개 · 파일은 기준에 이미 있음) → G6 실패, `입장 기준` · 기준 앞 10자 · 확인 명령",
            r1.returncode == 1 and g1.get("passed") is False
            and "입장 기준" in det1 and tests_c[:10] in det1
            and "git merge-base --is-ancestor" in det1,
            f"rc={r1.returncode} detail={det1[-500:]}",
        )
        # 선행 태그 · lock_parent 같은 명시 아님: 통과 + 경고 줄
        r2, g2 = run_gates(repo, cfg_sha, "A")  # --base = 설정 커밋 → 잠금 부모 = 테스트 커밋
        det2 = g2.get("detail", "")
        case(
            "A18 명시가 아닌 기준(lock_parent)에서 같은 상황이면 통과를 바꾸지 않고 G6 상세에 `경고: 입장 기준` 줄",
            r2.returncode == 0 and g2.get("passed") is True and "경고: 입장 기준" in det2,
            f"rc={r2.returncode} detail={det2[-500:]}",
        )
        r3, g3 = run_gates(repo, tests_c, "A")  # 진짜 새 테스트: 잠금 부모 = 테스트 이전 커밋
        det3 = g3.get("detail", "")
        case(
            "A19 [가드] 새 테스트가 실제로 있으면(기준 = 테스트 이전 커밋) 통과하고 입장 기준 경고도 실패도 없다",
            r3.returncode == 0 and g3.get("passed") is True and "경고: 입장 기준" not in det3 and "이미" not in det3,
            f"rc={r3.returncode} detail={det3[-400:]}",
        )
        r4, g4 = run_gates(repo, cfg_sha, "A", "--admission-base", pre_c)
        case(
            "A20 [가드] 명시 기준이 테스트 이전 커밋이면 통과",
            r4.returncode == 0 and g4.get("passed") is True,
            f"rc={r4.returncode} detail={g4.get('detail', '')[-300:]}",
        )
        # slices.toml admission_base 명시도 같은 취급
        sl_path = repo / "config" / "slices.toml"
        sl_path.write_text(
            sl_path.read_text(encoding="utf-8").replace(
                'tests = ["tests/unit/test_a.py"]\n\n[slice.B]', f'tests = ["tests/unit/test_a.py"]\nadmission_base = "{tests_c}"\n\n[slice.B]', 1
            ),
            encoding="utf-8",
            newline="\n",
        )
        r5, g5 = run_gates(repo, cfg_sha, "A")
        det5 = g5.get("detail", "")
        case(
            "A21 slices.toml admission_base 명시도 명시 기준 — 이미 테스트가 들어 있으면 G6 실패(`입장 기준`)",
            "admission_base" in sl_path.read_text(encoding="utf-8") and r5.returncode == 1 and "입장 기준" in det5,
            f"rc={r5.returncode} detail={det5[-400:]}",
        )

    guarded("A17~A21", a4)

    # ── A6 종단: 수집 오류 변이는 G6 에 경고 줄을 남기고 어느 테스트의 입장 근거도 되지 않는다 ──
    def a6_e2e() -> None:
        repo, cfg_sha = variant(clean_base, base_dir / "c_A6", "A")
        spec = _pt_spec(noisy=False)
        t_a1 = f"{T}/test_a.py::test_a1"
        spec["tests"][t_a1]["detected"] = []
        spec["mutants"]["m_0"] = {"status": "detected", "killed_by": [], "collection_error": [t_a1]}
        spec_path = base_dir / "a6_spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        r, g = run_gates(repo, tests_c, "A", env={"FAKE_PT_SPEC": str(spec_path)})
        det = g.get("detail", "")
        case(
            "A30 collection_error 변이: G6 상세에 `경고: 테스트 모듈이 불러오는 시점에 구현을 부름 — <테스트 파일> (변이 <id>)`",
            "경고: 테스트 모듈이 불러오는 시점에 구현을 부름" in det and "tests/unit/test_a.py" in det and "m_0" in det,
            f"rc={r.returncode} detail={det[-500:]}",
        )
        case(
            "A31 [가드] collection_error 로 잡힌 변이는 어느 테스트의 입장 근거도 되지 않는다 — test_a1 은 근거 없음으로 G6 실패",
            r.returncode == 1 and g.get("passed") is False and "test_a1" in det,
            f"rc={r.returncode} detail={det[-400:]}",
        )

    guarded("A30~A31", a6_e2e)


# ───────────────────────── A6 단위 (per_test_mutmut) ─────────────────────────


def run_unit_cases(base_dir: Path, case, guarded) -> None:
    try:
        from adapters.python import per_test_mutmut as ptm
    except Exception as exc:  # noqa: BLE001
        for cid in ("A32", "A33", "A34", "A35", "A36", "A37", "A38", "A39"):
            case(f"{cid} per_test_mutmut 불러오기", False, f"{type(exc).__name__}: {exc}")
        return

    def collect(name: str, runner=None, **kw):
        mdir = make_mutants_dir(base_dir, name)
        return ptm.collect_per_test_from_mutants_dir(mdir, pair_runner=runner, **kw)

    def a6_pair_collection_error() -> None:
        err = ""
        res: dict = {}
        try:
            res = collect("u32", lambda sn, ck, t: (35, 0.01) if t == T1 else (0, 0.02))
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        m = res.get("mutants", {}).get(MK, {})
        case(
            "A32 개별 실행에서 한 테스트가 suspicious(35): RuntimeError 없이 status=detected · killed_by=[] · collection_error=[그 테스트]",
            not err and m.get("status") == "detected" and m.get("killed_by") == [] and m.get("collection_error") == [T1],
            f"err={err} mutant={m}",
        )
        t1 = res.get("tests", {}).get(T1, {})
        t2 = res.get("tests", {}).get(T2, {})
        case(
            "A33 collection_error 테스트는 그 변이의 검출로 세지 않는다 (tests[T1].detected 에 없음, 다른 테스트에도 귀속 안 함)",
            bool(res) and MK not in t1.get("detected", [MK]) and MK not in t2.get("detected", [MK]),
            f"t1={t1} t2={t2}",
        )

    guarded("A32~A33", a6_pair_collection_error)

    def a6_other_test_kills() -> None:
        err = ""
        res: dict = {}
        try:
            res = collect("u34", lambda sn, ck, t: (35, 0.01) if t == T1 else (1, 0.02))
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        m = res.get("mutants", {}).get(MK, {})
        case(
            "A34 같은 변이를 다른 테스트가 실제로 잡으면 그 검출은 그대로 — killed_by=[T2], T1 은 귀속 안 됨",
            not err and m.get("killed_by") == [T2] and MK in res.get("tests", {}).get(T2, {}).get("detected", [])
            and MK not in res.get("tests", {}).get(T1, {}).get("detected", [MK]),
            f"err={err} mutant={m}",
        )

    guarded("A34", a6_other_test_kills)

    def a6_guards() -> None:
        interrupted = False
        try:
            collect("u35", lambda sn, ck, t: (2, 0.01))
        except RuntimeError:
            interrupted = True
        case("A35 [가드] interrupted(2) 는 지금처럼 RuntimeError 로 실패", interrupted, "")
        no_repro = False
        msg = ""
        try:
            collect("u36", lambda sn, ck, t: (0, 0.01))
        except RuntimeError as exc:
            no_repro = True
            msg = str(exc)
        case(
            "A36 [가드] collection_error 도 없이 개별 재현이 0건이면 `재현되지 않았습니다` RuntimeError 그대로",
            no_repro and "재현되지 않았습니다" in msg,
            msg,
        )

    guarded("A35~A36", a6_guards)

    def a6_focus() -> None:
        err = ""
        res: dict = {}
        try:
            # 입장 단축 모드: T1 이 새 테스트, T2 는 기존. 기존(T2)은 못 잡고(0) 새 테스트(T1)는 수집 오류(35)
            res = collect(
                "u37", lambda sn, ck, t: (35, 0.01) if t == T1 else (0, 0.02), focus_new_tests=[T1]
            )
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        m = res.get("mutants", {}).get(MK, {})
        case(
            "A37 입장 단축 모드(새 테스트가 수집 오류): RuntimeError 없이 collection_error=[새 테스트] · killed_by=[]",
            not err and m.get("killed_by") == [] and m.get("collection_error") == [T1],
            f"err={err} mutant={m}",
        )

    guarded("A37", a6_focus)

    def a6_stream() -> None:
        err = ""
        res: dict = {}
        try:
            mdir = make_mutants_dir(base_dir, "u38")
            res = ptm.collect_per_test_from_mutants_dir(
                mdir,
                _runner_factory=lambda _w: (make_stream_runner(lambda sn, tl: 35 if tl == [T1] else 1), 1.0, 1.0),
            )
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        m = res.get("mutants", {}).get(MK, {})
        case(
            "A38 스트리밍 러너 경로도 같다: T1 이 35 면 collection_error=[T1], T2 의 검출은 killed_by=[T2] 로 남는다",
            not err and m.get("collection_error") == [T1] and m.get("killed_by") == [T2],
            f"err={err} mutant={m}",
        )
        interrupted = False
        try:
            mdir = make_mutants_dir(base_dir, "u38b")
            ptm.collect_per_test_from_mutants_dir(
                mdir, _runner_factory=lambda _w: (make_stream_runner(lambda sn, tl: 2), 1.0, 1.0)
            )
        except RuntimeError:
            interrupted = True
        case("A39 [가드] 스트리밍 경로에서도 interrupted(2) 는 RuntimeError", interrupted, "")

    guarded("A38~A39", a6_stream)


if __name__ == "__main__":
    sys.exit(main())
