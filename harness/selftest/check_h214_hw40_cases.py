"""WO-H214/HW-40: G6 증분 캐시 단위 · 통합 사례 (H224-40-01~14)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from _h214_mutation_helpers import (  # noqa: E402
    _make_inc_repo,
    _seed_mutants,
    commit_all,
    put,
    run_suite,
)


def run_hw40_cases(base_dir: Path, case, guarded) -> None:
    from adapters.python import adapter as py_ad
    import run_gates as rg

    def hw40_suite() -> None:
        rp = _make_inc_repo(base_dir, "hw40_repo")
        wr = base_dir / "hw40_work"
        wr.mkdir(parents=True, exist_ok=True)
        for rel in ("pyproject.toml", "src/demo/__init__.py", "src/demo/a.py", "tests/test_a.py"):
            put(wr, rel, (rp / rel).read_text(encoding="utf-8"))
        _seed_mutants(wr, {"demo.a.x_fa__mutmut_1": 1, "demo.a.x_fb__mutmut_1": 1})
        fk_init = {
            "demo.a.x_fa__mutmut_1": {"mutant": "demo.a.x_fa__mutmut_1", "nodeid": "tests/test_a.py::test_a", "base_nodeid": "tests/test_a.py::test_a", "is_new": False, "when": "call"},
            "demo.a.x_fb__mutmut_1": {"mutant": "demo.a.x_fb__mutmut_1", "nodeid": "tests/test_a.py::test_b", "base_nodeid": "tests/test_a.py::test_b", "is_new": True, "when": "call"},
        }
        gate = {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "mutants/mutmut-cicd-stats.json"}
        with patch.object(py_ad, "ROOT", rp):
            e1 = py_ad._check_clean_git_for_inc(rp)
            h1 = py_ad._compute_test_file_ast_hashes(wr, e1)
            k1 = py_ad._compute_inc_src_cfg_key(e1, gate, {})
            py_ad._save_incremental_cache(wr, k1, h1, fk_init)

            # 1) Assertion added to test_b -> selective reset (fa reused, fb reset)
            new_src_add = (
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n\n"
                "def test_b():\n    assert fb(2) == 4\n    assert fb(3) == 6\n"
            )
            put(rp, "tests/test_a.py", new_src_add)
            put(wr, "tests/test_a.py", new_src_add)
            commit_all(rp, "add assertion to test_b")
            e2 = py_ad._check_clean_git_for_inc(rp)
            h2 = py_ad._compute_test_file_ast_hashes(wr, e2)
            k2 = py_ad._compute_inc_src_cfg_key(e2, gate, {})
            ok2, r2, rr2, kept2 = py_ad._restore_incremental_cache(wr, k2, h2)
            meta2 = json.loads((wr / "mutants" / "src" / "demo" / "a.py.meta").read_text(encoding="utf-8"))
            st2 = json.loads((wr / "mutants" / "mutmut-stats.json").read_text(encoding="utf-8"))
            case(
                "H224-40-01 HW-40 assertion 추가 → 선택 초기화 (fa 재사용=1 · fb 재실행=1 · stats 제거 · test_file_hashes 초기화)",
                k1 == k2 and ok2 and r2 == 1 and rr2 == 1
                and meta2["exit_code_by_key"] == {"demo.a.x_fa__mutmut_1": 1, "demo.a.x_fb__mutmut_1": None}
                and "tests/test_a.py::test_b" not in st2["duration_by_test"]
                and "tests/test_a.py::test_a" in st2["duration_by_test"]
                and st2["test_file_hashes"] == {},
                f"k_eq={k1 == k2} ok={ok2} r={r2} rr={rr2} meta={meta2} st={st2}",
            )

            # 2) Assertion removed from test_b -> reset & run_mutation re-runs fb to survivor(0)
            weak_src = (
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n\n"
                "def test_b():\n    fb(2)\n"
            )
            put(rp, "tests/test_a.py", weak_src)
            put(wr, "tests/test_a.py", weak_src)
            commit_all(rp, "remove assertion from test_b")
            e3 = py_ad._check_clean_git_for_inc(rp)
            h3 = py_ad._compute_test_file_ast_hashes(wr, e3)
            k3 = py_ad._compute_inc_src_cfg_key(e3, gate, {})
            ok3, r3, rr3, _ = py_ad._restore_incremental_cache(wr, k3, h3)
            meta3 = json.loads((wr / "mutants" / "src" / "demo" / "a.py.meta").read_text(encoding="utf-8"))
            # Simulate mutmut re-running None entry (fb) as survived (0)
            if meta3["exit_code_by_key"]["demo.a.x_fb__mutmut_1"] is None:
                meta3["exit_code_by_key"]["demo.a.x_fb__mutmut_1"] = 0
            case(
                "H224-40-02 HW-40 assertion 삭제 → fb 초기화 후 재실행 시 survivor(0)",
                ok3 and r3 == 1 and rr3 == 1 and meta3["exit_code_by_key"]["demo.a.x_fb__mutmut_1"] == 0,
                f"ok={ok3} r={r3} rr={rr3} meta={meta3}",
            )

            # 3) Module helper in test_a.py changed -> module_skeleton_hash changes -> ALL tests invalidated
            helper_src = (
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v + 0\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n\n"
                "def test_b():\n    assert fb(2) == 4\n"
            )
            put(rp, "tests/test_a.py", helper_src)
            put(wr, "tests/test_a.py", helper_src)
            commit_all(rp, "change helper in test_a.py")
            e4 = py_ad._check_clean_git_for_inc(rp)
            h4 = py_ad._compute_test_file_ast_hashes(wr, e4)
            k4 = py_ad._compute_inc_src_cfg_key(e4, gate, {})
            ok4, r4, rr4, _ = py_ad._restore_incremental_cache(wr, k4, h4)
            case(
                "H224-40-03 HW-40 테스트 파일 내 helper 변경 → module_skeleton_hash 변경 → 전체 재실행(fail-closed · 재사용 0)",
                (not ok4) and r4 == 0,
                f"ok={ok4} r={r4} rr={rr4}",
            )

            # 4) conftest.py added -> src_cfg_key changes -> cache miss (full rerun)
            put(rp, "tests/conftest.py", "X = 1\n")
            commit_all(rp, "add conftest")
            e5 = py_ad._check_clean_git_for_inc(rp)
            k5 = py_ad._compute_inc_src_cfg_key(e5, gate, {})
            case(
                "H224-40-04 HW-40 conftest.py 변경 → src_cfg_key 변경 → 전체 재실행(캐시 미스)",
                k5 != k1 and not py_ad._restore_incremental_cache(wr, k5, h4)[0],
                f"k1={k1[:12]} k5={k5[:12]}",
            )

            # 5) --no-g6-cache skips restore & save in run_mutation
            mg = {
                "id": "G6",
                "name": "mutation",
                "kind": "mutation",
                "run": ["mutmut", "run"],
                "stats": ["mutmut", "export-cicd-stats"],
                "stats_file": "mutants/stats.json",
                "min_score": 0.8,
                "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
                "per_test_slice": "HW40-NC",
                "_no_g6_cache": True,
            }
            def _fake_run(_cmd, cwd=None):
                target_d = (cwd or py_ad._ACTIVE_MUTATION_WORKDIR or rp) / "mutants"
                target_d.mkdir(parents=True, exist_ok=True)
                (target_d / "stats.json").write_text(
                    json.dumps({"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0}),
                    encoding="utf-8",
                )
                return 0, ""

            with patch.object(rg, "ROOT", rp), patch.object(rg, "ADAPTER", py_ad), patch.object(rg, "run", side_effect=_fake_run), \
                    patch.object(py_ad, "_restore_incremental_cache", side_effect=AssertionError("must skip restore")), \
                    patch.object(py_ad, "_save_incremental_cache", side_effect=AssertionError("must skip save")):
                ok_nc, det_nc = rg.mutation_gate(mg)
            case(
                "H224-40-05 HW-40 --no-g6-cache → 증분 복원·저장 생략 (전체 재실행)",
                ok_nc
                and rg.LAST_G6_INCREMENTAL is None
                and "증분 재사용 안 함: --no-g6-cache 옵션" in det_nc,
                f"ok={ok_nc} inc={rg.LAST_G6_INCREMENTAL} det={det_nc}",
            )

            # 6) G6 summary shows incremental reused/rerun and keeps 6-field LAST_MUTATION
            mg_rep = dict(mg)
            mg_rep.pop("_no_g6_cache", None)
            with patch.object(rg, "ROOT", rp), patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "run_mutation", return_value={
                        "counts": {"total": 5, "killed": 5, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 0},
                        "incremental": {"reused": 3, "rerun": 2},
                    }):
                ok_rp, det_rp = rg.mutation_gate(mg_rep)
                lm_rp = dict(rg.LAST_MUTATION or {})
                gr_rp = rg.gate_result(mg_rep, ok_rp, 0.1, det_rp)
            case(
                "H224-40-06 HW-40 보고서에 `증분 재사용 3개 · 재실행 2개` 표시 + LAST_MUTATION 6필드 유지",
                ok_rp
                and "증분 재사용 3개 · 재실행 2개" in det_rp
                and set(lm_rp.keys()) == {"total", "killed", "survived", "timeout", "no_tests", "excluded"}
                and gr_rp.get("incremental") == {"reused": 3, "rerun": 2},
                f"ok={ok_rp} lm={lm_rp} gr_inc={gr_rp.get('incremental')} det={det_rp}",
            )

            # 7) B1 regression: focus_new_tests, admission_base, order_enabled change src_cfg_key
            k_f1 = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "aaa"}, {}, focus_new_tests=["tests/test_a.py::test_a"], order_enabled=True, runtime_identity="rt1")
            k_f2 = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "aaa"}, {}, focus_new_tests=["tests/test_a.py::test_b"], order_enabled=True, runtime_identity="rt1")
            k_b2 = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "bbb"}, {}, focus_new_tests=["tests/test_a.py::test_a"], order_enabled=True, runtime_identity="rt1")
            k_o2 = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "aaa"}, {}, focus_new_tests=["tests/test_a.py::test_a"], order_enabled=False, runtime_identity="rt1")
            k_pp = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "aaa"}, {"PYTHONPATH": "/custom"}, focus_new_tests=["tests/test_a.py::test_a"], order_enabled=True, runtime_identity="rt1")
            k_rt = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "aaa"}, {}, focus_new_tests=["tests/test_a.py::test_a"], order_enabled=True, runtime_identity="rt2")
            case(
                "H224-40-07 [r1 B1·S3] focus/admission_base/order_enabled/PYTHONPATH/runtime 변경 시 src_cfg_key 변경",
                len({k_f1, k_f2, k_b2, k_o2, k_pp, k_rt}) == 6,
                f"uniq={len({k_f1, k_f2, k_b2, k_o2, k_pp, k_rt})}",
            )

            # 8) B2 regression: @pytest.fixture def test_input() body kept in module_skeleton_hash
            rp_fix = _make_inc_repo(base_dir, "hw40_fixture_repo")
            fx1 = (
                "import pytest\nfrom demo.a import fa\n\n"
                "@pytest.fixture\ndef test_input():\n    return 1\n\n"
                "def test_kill(test_input):\n    assert fa(test_input) == 2\n"
            )
            fx2 = fx1.replace("return 1", "return 2")
            put(rp_fix, "tests/test_a.py", fx1)
            commit_all(rp_fix, "fx1")
            with patch.object(py_ad, "ROOT", rp_fix):
                ef1 = py_ad._check_clean_git_for_inc(rp_fix)
                hf1 = py_ad._compute_test_file_ast_hashes(rp_fix, ef1)
                put(rp_fix, "tests/test_a.py", fx2)
                commit_all(rp_fix, "fx2")
                ef2 = py_ad._check_clean_git_for_inc(rp_fix)
                hf2 = py_ad._compute_test_file_ast_hashes(rp_fix, ef2)
                chg_fx = py_ad._compute_changed_or_deleted_tests(hf1, hf2)
            case(
                "H224-40-08 [r1 B2] @pytest.fixture def test_input() 본문 변경 → test_kill 까지 파일 전체 무효화",
                "tests/test_a.py::test_kill" in chg_fx,
                f"changed={chg_fx}",
            )

            # 9) B3 · R6 regression: run exits 0, stats exits 2 (stale stats untouched); also exit 0 without creating stats fails
            mg_b3 = {
                "id": "G6",
                "name": "mutation",
                "kind": "mutation",
                "run": ["mutmut", "run"],
                "stats": ["mutmut", "export-cicd-stats"],
                "stats_file": "mutants/mutmut-cicd-stats.json",
                "min_score": 0.8,
                "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
                "per_test_slice": "HW40-B3",
                "_no_g6_cache": True,
            }
            stats_calls_b3 = 0
            def _fail_stats_run(cmd, cwd=None):
                nonlocal stats_calls_b3
                target_d = (cwd or py_ad._ACTIVE_MUTATION_WORKDIR or rp) / "mutants"
                target_d.mkdir(parents=True, exist_ok=True)
                if "export-cicd-stats" in " ".join(str(x) for x in cmd):
                    stats_calls_b3 += 1
                    return 2, "stats boom"
                (target_d / "mutmut-cicd-stats.json").write_text(
                    json.dumps({"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0}),
                    encoding="utf-8",
                )
                return 0, ""

            with patch.object(py_ad, "ROOT", rp):
                b3_res = py_ad.run_mutation(mg_b3, _fail_stats_run, {})
                b3_nofile_res = py_ad.run_mutation(mg_b3, lambda _c, cwd=None: (0, ""), {})
            b3_err = str(b3_res.get("error") or "")
            b3_nofile_err = str(b3_nofile_res.get("error") or "")
            # Also confirm atomic current.json pointer exists and mutmut-cicd-stats.json is excluded from snapshot
            snap_ptr = py_ad._cache_root(rp) / "g6_inc" / k1 / "current.json"
            snap_dir = py_ad._resolve_active_inc_snapshot(py_ad._cache_root(rp) / "g6_inc" / k1)
            no_cached_stats = snap_dir is not None and not (snap_dir / "mutants" / "mutmut-cicd-stats.json").exists()
            case(
                "H224-40-09 [r1 B3·원자·r3 R6] run=0·stats=2 실패 차단 + stats=0 미생성 실패 + current.json 스냅샷 포인터",
                stats_calls_b3 == 1
                and "변이 통계 명령 실패 (exit 2)" in b3_err
                and "돌연변이 통계 파일 없음" in b3_nofile_err
                and snap_ptr.is_file()
                and no_cached_stats,
                f"calls={stats_calls_b3} res={b3_res} nofile={b3_nofile_res} ptr={snap_ptr.exists()} no_cached_stats={no_cached_stats}",
            )

            # 10) S3 regression: ignored data file (.json, .bin, ext-less) outside cache dirs disables incremental cache
            rp_data = _make_inc_repo(base_dir, "hw40_ign_data")
            put(rp_data, ".gitignore", (rp_data / ".gitignore").read_text(encoding="utf-8") + "tests/fixture_local.json\ntests/raw_blob\ntests/sample.bin\n")
            commit_all(rp_data, "ignore data")
            put(rp_data, "tests/fixture_local.json", '{"v": 1}\n')
            ign_json = py_ad._check_clean_git_for_inc(rp_data)
            (rp_data / "tests/fixture_local.json").unlink()
            put(rp_data, "tests/sample.bin", "bin\n")
            ign_bin = py_ad._check_clean_git_for_inc(rp_data)
            (rp_data / "tests/sample.bin").unlink()
            put(rp_data, "tests/raw_blob", "noext\n")
            ign_noext = py_ad._check_clean_git_for_inc(rp_data)
            case(
                "H224-40-10 [r2 S3] git 무시 데이터(.json/.bin/무확장자) 존재 시 증분 캐시 fail-closed(None)",
                ign_json is None and ign_bin is None and ign_noext is None,
                f"json={ign_json} bin={ign_bin} noext={ign_noext}",
            )

            # 11) B1 r2 regression: editing an old test resets prior is_new=True mutants (keeps is_new=False)
            rp_b1 = _make_inc_repo(base_dir, "hw40_b1_r2")
            wr_b1 = base_dir / "hw40_b1_r2_work"
            wr_b1.mkdir(parents=True, exist_ok=True)
            for rel in ("pyproject.toml", "src/demo/__init__.py", "src/demo/a.py", "tests/test_a.py"):
                put(wr_b1, rel, (rp_b1 / rel).read_text(encoding="utf-8"))
            _seed_mutants(wr_b1, {"demo.a.x_fa__mutmut_1": 1, "demo.a.x_fb__mutmut_1": 1})
            with patch.object(py_ad, "ROOT", rp_b1):
                eb1 = py_ad._check_clean_git_for_inc(rp_b1)
                hb1 = py_ad._compute_test_file_ast_hashes(wr_b1, eb1)
                kb1 = py_ad._compute_inc_src_cfg_key(eb1, gate, {}, focus_new_tests=["tests/test_a.py::test_b"], order_enabled=True, runtime_identity="rt")
                py_ad._save_incremental_cache(wr_b1, kb1, hb1, fk_init)
                old_edit = (
                    "from demo.a import fa, fb\n\n"
                    "def _helper(v):\n    return v\n\n"
                    "def test_a():\n    assert fa(1) == _helper(2)\n    assert fb(2) == 4\n\n"
                    "def test_b():\n    assert fb(2) == 4\n"
                )
                put(rp_b1, "tests/test_a.py", old_edit)
                put(wr_b1, "tests/test_a.py", old_edit)
                commit_all(rp_b1, "old test_a also kills fb")
                eb1_2 = py_ad._check_clean_git_for_inc(rp_b1)
                hb1_2 = py_ad._compute_test_file_ast_hashes(wr_b1, eb1_2)
                ok_b1, r_b1, rr_b1, kept_b1 = py_ad._restore_incremental_cache(
                    wr_b1, kb1, hb1_2, focus_canon={"tests/test_a.py::test_b"}
                )
            case(
                "H224-40-11 [r2 B1] 기존 테스트(test_a) 변경 시 이전 is_new=True(fb) 변이도 재실행으로 초기화",
                ok_b1 and r_b1 == 0 and rr_b1 == 2 and "demo.a.x_fb__mutmut_1" not in kept_b1,
                f"ok={ok_b1} r={r_b1} rr={rr_b1} kept={list(kept_b1.keys())}",
            )

            # 12) B2 r2 regression: fixture alias (@fx, @fx(), @getattr(pytest, 'fixture')) & nested test_* invalidate file
            b2_results = {}
            for tag, hdr, dec in (
                ("alias", "from pytest import fixture as fx\n", "@fx\n"),
                ("alias_call", "from pytest import fixture as fx\n", "@fx()\n"),
                ("getattr", "import pytest\n", "@getattr(pytest, 'fixture')\n"),
            ):
                rp_fx = _make_inc_repo(base_dir, f"hw40_b2_{tag}")
                src1 = f"{hdr}from demo.a import fa\n\n{dec}def test_input():\n    return 1\n\ndef test_kill(test_input):\n    assert fa(test_input) == 2\n"
                src2 = src1.replace("return 1", "return 2")
                put(rp_fx, "tests/test_a.py", src1)
                commit_all(rp_fx, "s1")
                with patch.object(py_ad, "ROOT", rp_fx):
                    ea = py_ad._check_clean_git_for_inc(rp_fx)
                    ha = py_ad._compute_test_file_ast_hashes(rp_fx, ea)
                    put(rp_fx, "tests/test_a.py", src2)
                    commit_all(rp_fx, "s2")
                    eb = py_ad._check_clean_git_for_inc(rp_fx)
                    hb = py_ad._compute_test_file_ast_hashes(rp_fx, eb)
                    b2_results[tag] = "tests/test_a.py::test_kill" in py_ad._compute_changed_or_deleted_tests(ha, hb)
            case(
                "H224-40-12 [r2 B2] 별칭/동적 fixture(@fx, @fx(), @getattr) 본문 변경 → test_kill 무효화",
                all(b2_results.values()),
                f"results={b2_results}",
            )

            # 13) R4 & R5 & B3 non-isolated & _cached_raw_matches_run(raw, None)
            bad_ptr_dir = py_ad._cache_root(rp) / "g6_inc" / "bad_r4"
            bad_ptr_dir.mkdir(parents=True, exist_ok=True)
            (bad_ptr_dir / "current.json").write_text(json.dumps({"snap": "."}), encoding="utf-8")
            r4_bad = py_ad._resolve_active_inc_snapshot(bad_ptr_dir)
            _r5_p, r5_err = py_ad._resolve_stats_path_in_workroot(rp, "../escape.json")
            # B3 non-isolated stale stats blocked when run=0, stats=2 (and stats=0 without recreating file)
            rp_ni = _make_inc_repo(base_dir, "hw40_b3_ni")
            (rp_ni / "mutants").mkdir(parents=True, exist_ok=True)
            (rp_ni / "mutants" / "stats.json").write_text(json.dumps({"total": 1, "killed": 1}), encoding="utf-8")
            mg_ni = {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "mutants/stats.json"}
            ni_stats_calls = 0
            def _ni_fail_stats(cmd):
                nonlocal ni_stats_calls
                if "export-cicd-stats" in " ".join(str(x) for x in cmd):
                    ni_stats_calls += 1
                    return 2, "ni stats err"
                return 0, ""
            with patch.object(py_ad, "ROOT", rp_ni):
                ni_res = py_ad.run_mutation(mg_ni, _ni_fail_stats, {})
                ni_nofile_res = py_ad.run_mutation(mg_ni, lambda _c: (0, ""), {})
            raw_match_none = rg._cached_raw_matches_run({"tests": {"t": {}}, "mutants": {"m": {}}}, None)
            case(
                "H224-40-13 [r2 B3·S3·R4·R5·r4 R6] snap='.' 거부 · ../escape 거부 · 비격리 run=0/stats=2·미생성 차단 · run_summary=None 불일치",
                r4_bad is None
                and r5_err is not None
                and ni_stats_calls == 1
                and "변이 통계 명령 실패 (exit 2)" in str(ni_res.get("error") or "")
                and "돌연변이 통계 파일 없음" in str(ni_nofile_res.get("error") or "")
                and raw_match_none is False,
                f"r4={r4_bad} r5_err={r5_err} calls={ni_stats_calls} ni={ni_res} nofile={ni_nofile_res} raw_none={raw_match_none}",
            )

            # 14) r3 B2-1/B2-2, N1 (symlink stats_file), S3-1 (shared ignored check), S3-2 (non-python shebang)
            r3_b2 = {}
            for tag, s1, s2 in (
                ("if_block", "from demo.a import fa\n\nif True:\n    def test_a():\n        assert fa(1) == 2\n",
                 "from demo.a import fa\n\nif True:\n    def test_a():\n        assert fa(1) == 99\n"),
                ("ref_helper", "from demo.a import fa\n\ndef test_input():\n    return 1\ntest_input.__test__ = False\n\ndef test_kill():\n    assert fa(test_input()) == 2\n",
                 "from demo.a import fa\n\ndef test_input():\n    return 2\ntest_input.__test__ = False\n\ndef test_kill():\n    assert fa(test_input()) == 2\n"),
                ("nested_cls", "from demo.a import fa\n\nclass TestA:\n    class TestB:\n        def test_input(self):\n            return 1\n    def test_kill(self):\n        assert fa(self.TestB().test_input()) == 2\n",
                 "from demo.a import fa\n\nclass TestA:\n    class TestB:\n        def test_input(self):\n            return 2\n    def test_kill(self):\n        assert fa(self.TestB().test_input()) == 2\n"),
                ("rebind_pytest", "\n".join([
                    "import pytest as _p",
                    "class _NS:",
                    "    def __init__(self, **kw):",
                    "        self.__dict__.update(kw)",
                    "pytest = _NS(mark=_NS(fx=_p.fixture))",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx",
                    "def test_input():",
                    "    return 1",
                    "",
                    "def test_kill(test_input):",
                    "    assert fa(test_input) == 2",
                    "",
                ]),
                 "\n".join([
                    "import pytest as _p",
                    "class _NS:",
                    "    def __init__(self, **kw):",
                    "        self.__dict__.update(kw)",
                    "pytest = _NS(mark=_NS(fx=_p.fixture))",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx",
                    "def test_input():",
                    "    return 2",
                    "",
                    "def test_kill(test_input):",
                    "    assert fa(test_input) == 2",
                    "",
                ])),
                ("for_pytest", "\n".join([
                    "import pytest as _p",
                    "class _NS:",
                    "    def __init__(self, **kw):",
                    "        self.__dict__.update(kw)",
                    "for pytest in [_NS(mark=_NS(fx=_p.fixture))]:",
                    "    pass",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx(name=\"data\")",
                    "def test_input():",
                    "    return 1",
                    "",
                    "def test_kill(data):",
                    "    assert fa(data) == 2",
                    "",
                ]),
                 "\n".join([
                    "import pytest as _p",
                    "class _NS:",
                    "    def __init__(self, **kw):",
                    "        self.__dict__.update(kw)",
                    "for pytest in [_NS(mark=_NS(fx=_p.fixture))]:",
                    "    pass",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx(name=\"data\")",
                    "def test_input():",
                    "    return 2",
                    "",
                    "def test_kill(data):",
                    "    assert fa(data) == 2",
                    "",
                ])),
                ("attr_assign_pytest", "\n".join([
                    "import pytest",
                    "pytest.mark.fx = pytest.fixture",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx(name=\"data\")",
                    "def test_input():",
                    "    return 1",
                    "",
                    "def test_kill(data):",
                    "    assert fa(data) == 2",
                    "",
                ]),
                 "\n".join([
                    "import pytest",
                    "pytest.mark.fx = pytest.fixture",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx(name=\"data\")",
                    "def test_input():",
                    "    return 2",
                    "",
                    "def test_kill(data):",
                    "    assert fa(data) == 2",
                    "",
                ])),
            ):
                rp_r3 = _make_inc_repo(base_dir, f"hw40_r3_{tag}")
                put(rp_r3, "tests/test_a.py", s1)
                commit_all(rp_r3, "s1")
                with patch.object(py_ad, "ROOT", rp_r3):
                    e_a = py_ad._check_clean_git_for_inc(rp_r3)
                    h_a = py_ad._compute_test_file_ast_hashes(rp_r3, e_a)
                    put(rp_r3, "tests/test_a.py", s2)
                    commit_all(rp_r3, "s2")
                    e_b = py_ad._check_clean_git_for_inc(rp_r3)
                    h_b = py_ad._compute_test_file_ast_hashes(rp_r3, e_b)
                    # For if_block, skeleton hash must differ AND _restore_incremental_cache must fail closed (reused=0).
                    if tag == "if_block":
                        wr_if = base_dir / "hw40_r4_if_work"
                        wr_if.mkdir(parents=True, exist_ok=True)
                        _seed_mutants(wr_if, {"demo.a.x_fa__mutmut_1": 1})
                        k_if = py_ad._compute_inc_src_cfg_key(e_a, gate, {}, runtime_identity="rt")
                        py_ad._save_incremental_cache(wr_if, k_if, h_a, {"demo.a.x_fa__mutmut_1": {"mutant": "demo.a.x_fa__mutmut_1", "nodeid": "tests/test_a.py::test_a", "base_nodeid": "tests/test_a.py::test_a", "is_new": True, "when": "call"}})
                        ok_if, r_if, _rr_if, _k_if = py_ad._restore_incremental_cache(wr_if, k_if, h_b)
                        # r5 B2-1: mixed file (def test_other + if True: def test_kill) with is_new=False must also fail closed
                        rp_mix = _make_inc_repo(base_dir, "hw40_r5_mixed")
                        s_mix1 = "from demo.a import fa\n\ndef test_other():\n    pass\n\nif True:\n    def test_kill():\n        assert fa(1) == 2\n"
                        s_mix2 = s_mix1.replace("fa(1) == 2", "fa(2) == 2")
                        put(rp_mix, "tests/test_a.py", s_mix1)
                        commit_all(rp_mix, "mix1")
                        em1 = py_ad._check_clean_git_for_inc(rp_mix)
                        hm1 = py_ad._compute_test_file_ast_hashes(rp_mix, em1)
                        put(rp_mix, "tests/test_a.py", s_mix2)
                        commit_all(rp_mix, "mix2")
                        em2 = py_ad._check_clean_git_for_inc(rp_mix)
                        hm2 = py_ad._compute_test_file_ast_hashes(rp_mix, em2)
                        wr_mix = base_dir / "hw40_r5_mixed_work"
                        wr_mix.mkdir(parents=True, exist_ok=True)
                        _seed_mutants(wr_mix, {"demo.a.x_fa__mutmut_1": 1})
                        k_mix = py_ad._compute_inc_src_cfg_key(em1, gate, {}, runtime_identity="rt")
                        py_ad._save_incremental_cache(wr_mix, k_mix, hm1, {"demo.a.x_fa__mutmut_1": {"mutant": "demo.a.x_fa__mutmut_1", "nodeid": "tests/test_a.py::test_kill", "base_nodeid": "tests/test_a.py::test_kill", "is_new": False, "when": "call"}})
                        ok_mix, r_mix, _rr_mix, _k_mix = py_ad._restore_incremental_cache(wr_mix, k_mix, hm2)
                        r3_b2[tag] = (
                            h_a["tests/test_a.py"]["module_skeleton_hash"] != h_b["tests/test_a.py"]["module_skeleton_hash"]
                            and (not ok_if)
                            and r_if == 0
                            and (not ok_mix)
                            and r_mix == 0
                        )
                    elif tag == "nested_cls":
                        r3_b2[tag] = "tests/test_a.py::TestA::test_kill" in py_ad._compute_changed_or_deleted_tests(h_a, h_b)
                    else:
                        r3_b2[tag] = "tests/test_a.py::test_kill" in py_ad._compute_changed_or_deleted_tests(h_a, h_b)

            # N1: symlink stats_file must be rejected without deleting target
            rp_n1 = _make_inc_repo(base_dir, "hw40_n1_sym")
            real_cfg = rp_n1 / "src" / "config.json"
            real_cfg.write_text('{"keep": true}', encoding="utf-8")
            sym_stats = rp_n1 / "stats.json"
            n1_ok = True
            try:
                os.symlink(real_cfg, sym_stats)
                with patch.object(py_ad, "ROOT", rp_n1):
                    n1_res = py_ad.run_mutation({"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"}, lambda _c: (0, ""), {})
                n1_ok = "error" in n1_res and real_cfg.is_file() and real_cfg.read_text(encoding="utf-8") == '{"keep": true}'
            except OSError:
                # Windows without symlink privilege: mock is_symlink()
                with patch.object(py_ad, "ROOT", rp_n1), patch.object(Path, "is_symlink", return_value=True):
                    n1_res = py_ad.run_mutation({"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"}, lambda _c: (0, ""), {})
                n1_ok = "error" in n1_res and real_cfg.is_file()

            # S3-1: shared ignored check catches .bin, nested tests/.jobs/data.py, node_modules/data.py, tests/.coverage.data, tests/data.PYC, top-level input.pyc & input.pyc/data.py
            rp_s31 = _make_inc_repo(base_dir, "hw40_s31_bin")
            put(rp_s31, ".gitignore", (rp_s31 / ".gitignore").read_text(encoding="utf-8") + "tests/data.bin\ntests/.jobs/\nnode_modules/\ntests/.coverage.data\ntests/data.PYC\ninput.pyc\ninput.pyc/\n")
            commit_all(rp_s31, "ign bin")
            s31_cases = {}
            for s31_tag, s31_rel in (
                ("bin", "tests/data.bin"),
                ("nested_jobs", "tests/.jobs/data.py"),
                ("node_modules", "node_modules/data.py"),
                ("cov_data", "tests/.coverage.data"),
                ("upper_pyc", "tests/data.PYC"),
                ("top_pyc_file", "input.pyc"),
                ("top_pyc_dir", "input.pyc/data.py"),
            ):
                p_s31 = rp_s31 / s31_rel
                p_s31.parent.mkdir(parents=True, exist_ok=True)
                p_s31.write_text("X = 1\n", encoding="utf-8")
                with patch.object(rg, "ROOT", rp_s31), patch.object(py_ad, "ROOT", rp_s31), patch.object(rg, "ADAPTER", py_ad):
                    gk_s31, _ = rg._compute_g6_cache_key({"_g6_admission_enabled": True})
                    inc_s31 = py_ad.has_unexpected_ignored_files(rp_s31)
                s31_cases[s31_tag] = (gk_s31 is None and inc_s31 is True)
                p_s31.unlink()
                cur_par = p_s31.parent
                while cur_par != rp_s31:
                    try:
                        cur_par.rmdir()
                    except OSError:
                        break
                    cur_par = cur_par.parent

            # S3-2: non-python shebang returns None
            sh_script = base_dir / "fake_sh_mutmut"
            sh_script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            s32_shebang = py_ad._posix_shebang_python(str(sh_script))

            case(
                "H224-40-14 [r3·r4·r5·r6 B2-1·B2-2·N1·S3-1·S3-2·R7] 혼합 if/참조/중첩클래스/pytest재바인딩(for·attr)/심볼릭링크/무시7종/비-python shebang",
                all(r3_b2.values()) and n1_ok and all(s31_cases.values()) and s32_shebang is None,
                f"b2={r3_b2} n1={n1_ok} s31={s31_cases} s32={s32_shebang}",
            )

    guarded("H224-40-01~06", hw40_suite)


def main() -> int:
    return run_suite(run_hw40_cases)


if __name__ == "__main__":
    sys.exit(main())
