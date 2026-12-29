"""WO-H214/HW-47: G6 증분 캐시 진단 · 키 변경 원인 · 환경 오류 사례 (H226/H228/H229/H232)."""
from __future__ import annotations

import json
import os
import shutil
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


def run_hw47_cases(base_dir: Path, case, guarded) -> None:
    from adapters.python import adapter as py_ad
    import run_gates as rg

    def hw47_suite() -> None:
        # H226-47-01: top-level .coverage / .coverage.* files skipped vs dirs & nested flagged
        rp_cov = _make_inc_repo(base_dir, "hw47_cov")
        put(
            rp_cov,
            ".gitignore",
            (rp_cov / ".gitignore").read_text(encoding="utf-8")
            + ".coverage\n.coverage.*\ntests/.coverage.data\n",
        )
        commit_all(rp_cov, "ignore coverage")
        cov_ok_map = {}
        for tag, rel in (("dot_cov", ".coverage"), ("cov_host", ".coverage.host.1234")):
            fp = rp_cov / rel
            fp.write_text("cov-bytes", encoding="utf-8")
            with patch.object(rg, "ROOT", rp_cov), patch.object(py_ad, "ROOT", rp_cov), \
                    patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "runtime_cache_identity", return_value="rt-hw47"):
                wr_cov = py_ad._prepare_injected_workdir({"per_test_slice": f"cov_{tag}", "inject_tool_config": {"source_paths": ["src/demo"]}})
                skipped = not (wr_cov / rel).exists()
                has_unexp = py_ad.has_unexpected_ignored_files(rp_cov)
                found_unexp = py_ad.find_unexpected_ignored_file(rp_cov)
                gk, _ = rg._compute_g6_cache_key({"_g6_admission_enabled": True})
            cov_ok_map[tag] = skipped and has_unexp is False and found_unexp == "" and gk is not None
            fp.unlink()
            shutil.rmtree(wr_cov, ignore_errors=True)

        cov_bad_map = {}
        for tag, rel, top_entry in (
            ("cov_dir", ".coverage/pkg.py", ".coverage"),
            ("cov_dotdir", ".coverage.dir/pkg.py", ".coverage.dir"),
            ("nested_cov", "tests/.coverage.data", "tests/.coverage.data"),
        ):
            fp = rp_cov / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text("X = 1\n", encoding="utf-8")
            with patch.object(rg, "ROOT", rp_cov), patch.object(py_ad, "ROOT", rp_cov), \
                    patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "runtime_cache_identity", return_value="rt-hw47"):
                wr_cov = py_ad._prepare_injected_workdir({"per_test_slice": f"cov_{tag}", "inject_tool_config": {"source_paths": ["src/demo"]}})
                copied = (wr_cov / rel).exists()
                has_unexp = py_ad.has_unexpected_ignored_files(rp_cov)
                found_unexp = py_ad.find_unexpected_ignored_file(rp_cov)
                gk, _ = rg._compute_g6_cache_key({"_g6_admission_enabled": True})
            cov_bad_map[tag] = copied and has_unexp is True and bool(found_unexp) and gk is None
            fp.unlink()
            cur_par = fp.parent
            while cur_par != rp_cov:
                try:
                    cur_par.rmdir()
                except OSError:
                    break
                cur_par = cur_par.parent
            shutil.rmtree(wr_cov, ignore_errors=True)

        case(
            "H226-47-01 WO-H226 최상위 .coverage/.coverage.* 파일 제외(캐시 키 생성) · 동명 디렉터리 및 중첩 파일 탐지",
            all(cov_ok_map.values()) and all(cov_bad_map.values()),
            f"ok={cov_ok_map} bad={cov_bad_map}",
        )

        # H226-47-02: config/test_lock.json & docs/HANDOFF.md excluded; docs/guide.md included
        rp_ex = _make_inc_repo(base_dir, "hw47_excl")
        put(rp_ex, "config/test_lock.json", '{"v": 1}\n')
        put(rp_ex, "docs/HANDOFF.md", "handoff v1\n")
        put(rp_ex, "docs/guide.md", "guide v1\n")
        commit_all(rp_ex, "add meta files")
        wr_ex = base_dir / "hw47_excl_work"
        wr_ex.mkdir(parents=True, exist_ok=True)
        for rel in ("pyproject.toml", "src/demo/__init__.py", "src/demo/a.py", "tests/test_a.py"):
            put(wr_ex, rel, (rp_ex / rel).read_text(encoding="utf-8"))
        _seed_mutants(wr_ex, {"demo.a.x_fa__mutmut_1": 1, "demo.a.x_fb__mutmut_1": 1})
        fk_ex = {
            "demo.a.x_fa__mutmut_1": {"mutant": "demo.a.x_fa__mutmut_1", "nodeid": "tests/test_a.py::test_a", "base_nodeid": "tests/test_a.py::test_a", "is_new": False, "when": "call"},
            "demo.a.x_fb__mutmut_1": {"mutant": "demo.a.x_fb__mutmut_1", "nodeid": "tests/test_a.py::test_b", "base_nodeid": "tests/test_a.py::test_b", "is_new": False, "when": "call"},
        }
        gate_ex = {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "mutants/mutmut-cicd-stats.json"}
        with patch.object(py_ad, "ROOT", rp_ex):
            ex_e1 = py_ad._check_clean_git_for_inc(rp_ex)
            ex_h1 = py_ad._compute_test_file_ast_hashes(wr_ex, ex_e1)
            ex_k1 = py_ad._compute_inc_src_cfg_key(ex_e1, gate_ex, {}, runtime_identity="rt")
            py_ad._save_incremental_cache(wr_ex, ex_k1, ex_h1, fk_ex)

            new_test_body = (
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n\n"
                "def test_b():\n    assert fb(2) == 4\n    assert fb(3) == 6\n"
            )
            put(rp_ex, "tests/test_a.py", new_test_body)
            put(wr_ex, "tests/test_a.py", new_test_body)
            put(rp_ex, "config/test_lock.json", '{"v": 2}\n')
            put(rp_ex, "docs/HANDOFF.md", "handoff v2\n")
            commit_all(rp_ex, "edit test body and excluded files")
            ex_e2 = py_ad._check_clean_git_for_inc(rp_ex)
            ex_h2 = py_ad._compute_test_file_ast_hashes(wr_ex, ex_e2)
            ex_k2 = py_ad._compute_inc_src_cfg_key(ex_e2, gate_ex, {}, runtime_identity="rt")
            ex_ok2, ex_r2, ex_rr2, _ = py_ad._restore_incremental_cache(wr_ex, ex_k2, ex_h2)

            put(rp_ex, "docs/guide.md", "guide v2\n")
            commit_all(rp_ex, "edit docs/guide.md")
            ex_e3 = py_ad._check_clean_git_for_inc(rp_ex)
            ex_k3 = py_ad._compute_inc_src_cfg_key(ex_e3, gate_ex, {}, runtime_identity="rt")

        case(
            "H226-47-02 WO-H226 테스트 본문+test_lock.json+HANDOFF.md 변경 시 키 유지·재사용, docs/guide.md 변경 시 키 변경",
            ex_k1 == ex_k2 and ex_ok2 and ex_r2 > 0 and ex_rr2 == 1 and ex_k3 != ex_k1,
            f"k12={ex_k1 == ex_k2} ok={ex_ok2} r={ex_r2} rr={ex_rr2} k13_diff={ex_k3 != ex_k1}",
        )

        # H226-47-03: run_mutation exact incremental_skip_reason across all skip paths
        rp_sr = _make_inc_repo(base_dir, "hw47_skip_reason")
        put(rp_sr, ".gitignore", (rp_sr / ".gitignore").read_text(encoding="utf-8") + "extra.bin\n")
        commit_all(rp_sr, "ignore extra.bin")

        def _fake_mutmut_run(gate_obj: dict):
            def _runner(cmd, cwd=None):
                cmd_s = " ".join(str(x) for x in cmd)
                if "export-cicd-stats" in cmd_s:
                    wr_p = Path(gate_obj["_mutation_workdir"]) if gate_obj.get("_mutation_workdir") else rp_sr
                    sp = wr_p / gate_obj["stats_file"]
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    sp.write_text(json.dumps({"total": 1, "killed": 1, "timeout": 0, "survived": 0, "no_tests": 0, "suspicious": 0}), encoding="utf-8")
                    # Ensure mutants/ exists for save
                    if not (wr_p / "mutants" / "mutmut-stats.json").is_file():
                        _seed_mutants(wr_p, {"demo.a.x_fa__mutmut_1": 1})
                return 0, ""
            return _runner

        base_mg = {
            "id": "G6",
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "mutants/stats.json",
            "per_test_slice": "hw47_sr",
            "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
        }
        sr = {}
        with patch.object(py_ad, "ROOT", rp_sr), \
                patch.object(py_ad, "_wrap_mutation_cmd", side_effect=lambda c, e, w: list(c)), \
                patch.object(py_ad, "_runtime_cache_identity", return_value="rt-hw47"):
            # 1) --no-g6-cache
            g_nc = {**base_mg, "_no_g6_cache": True}
            sr["no_cache"] = py_ad.run_mutation(g_nc, _fake_mutmut_run(g_nc), {}).get("incremental_skip_reason")

            # 2) non-isolated (work_root == ROOT)
            g_ni = {"id": "G6", "run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "mutants/stats.json"}
            sr["non_iso"] = py_ad.run_mutation(g_ni, _fake_mutmut_run(g_ni), {}).get("incremental_skip_reason")

            # 3) uncommitted file
            (rp_sr / "dirty.txt").write_text("dirty\n", encoding="utf-8")
            g_dirty = dict(base_mg)
            sr["dirty"] = py_ad.run_mutation(g_dirty, _fake_mutmut_run(g_dirty), {}).get("incremental_skip_reason")
            (rp_sr / "dirty.txt").unlink()

            # 4) unexpected ignored file (extra.bin)
            (rp_sr / "extra.bin").write_text("x\n", encoding="utf-8")
            g_ign = dict(base_mg)
            sr["ignored"] = py_ad.run_mutation(g_ign, _fake_mutmut_run(g_ign), {}).get("incremental_skip_reason")
            (rp_sr / "extra.bin").unlink()

            # 5) no prior cache (also saves snapshot for steps 6 and 7)
            g_first = dict(base_mg)
            sr["first"] = py_ad.run_mutation(g_first, _fake_mutmut_run(g_first), {}).get("incremental_skip_reason")

            # 6) test file added
            put(rp_sr, "tests/test_extra.py", "def test_extra():\n    assert True\n")
            commit_all(rp_sr, "add test_extra")
            g_add = dict(base_mg)
            sr["test_add"] = py_ad.run_mutation(g_add, _fake_mutmut_run(g_add), {}).get("incremental_skip_reason")

            # 7) test file deleted
            (rp_sr / "tests" / "test_extra.py").unlink()
            commit_all(rp_sr, "del test_extra")
            g_del = dict(base_mg)
            sr["test_del"] = py_ad.run_mutation(g_del, _fake_mutmut_run(g_del), {}).get("incremental_skip_reason")

            # 8) module skeleton change
            skel_src = (
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v + 0\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n\n"
                "def test_b():\n    assert fb(2) == 4\n"
            )
            put(rp_sr, "tests/test_a.py", skel_src)
            commit_all(rp_sr, "change helper skeleton")
            g_skel = dict(base_mg)
            sr["skeleton"] = py_ad.run_mutation(g_skel, _fake_mutmut_run(g_skel), {}).get("incremental_skip_reason")

        expected_sr = {
            "no_cache": "--no-g6-cache 옵션",
            "non_iso": "비격리 실행(슬라이스 변이 설정 주입 없음)",
            "dirty": "미커밋 변경: dirty.txt",
            "ignored": "예상 밖의 무시 파일: extra.bin",
            "first": "이전 캐시 없음(소스·설정 기준 첫 실행)",
            "test_add": "테스트 파일 추가·삭제: tests/test_extra.py",
            "test_del": "테스트 파일 추가·삭제: tests/test_extra.py",
            "skeleton": "테스트 모듈 골격 변경: tests/test_a.py",
        }
        case(
            "H226-47-03 WO-H226 run_mutation 증분 캐시 미적용 사유(incremental_skip_reason) 8종 정확 일치",
            sr == expected_sr,
            f"got={sr} expected={expected_sr}",
        )

        # H226-47-03b (r1 REVISE): inc_used=True with reused=0 must still emit specific incremental_skip_reason
        rp_z = _make_inc_repo(base_dir, "hw47_zero_reused")
        g_z = {
            "id": "G6",
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "mutants/stats.json",
            "per_test_slice": "hw47_z",
            "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
        }
        with patch.object(py_ad, "ROOT", rp_z), \
                patch.object(py_ad, "_wrap_mutation_cmd", side_effect=lambda c, e, w: list(c)), \
                patch.object(py_ad, "_runtime_cache_identity", return_value="rt-hw47"):
            # Seed cache where test_a is the sole killer of all cached killed mutants
            g_z1 = dict(g_z)

            def _seed_z_run(cmd, cwd=None):
                cmd_s = " ".join(str(x) for x in cmd)
                wr_p = Path(g_z1["_mutation_workdir"])
                if "export-cicd-stats" in cmd_s:
                    sp = wr_p / g_z1["stats_file"]
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    sp.write_text(json.dumps({"total": 1, "killed": 1, "timeout": 0, "survived": 0, "no_tests": 0, "suspicious": 0}), encoding="utf-8")
                    _seed_mutants(wr_p, {"demo.a.x_fa__mutmut_1": 1})
                    (wr_p / "mutants" / "first_killer_raw.jsonl").write_text(
                        json.dumps({"mutant": "demo.a.x_fa__mutmut_1", "nodeid": "tests/test_a.py::test_a", "base_nodeid": "tests/test_a.py::test_a", "is_new": False, "when": "call"}) + "\n",
                        encoding="utf-8",
                    )
                return 0, ""

            py_ad.run_mutation(g_z1, _seed_z_run, {})
            # Modify sole killer test_a body (same skeleton)
            put(
                rp_z,
                "tests/test_a.py",
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n    assert fa(2) == _helper(3)\n\n"
                "def test_b():\n    assert fb(2) == 4\n",
            )
            commit_all(rp_z, "edit sole killer test_a")
            g_z2 = dict(g_z)

            def _stats_only_run(cmd, cwd=None):
                cmd_s = " ".join(str(x) for x in cmd)
                if "export-cicd-stats" in cmd_s:
                    wr_p = Path(g_z2["_mutation_workdir"])
                    sp = wr_p / g_z2["stats_file"]
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    sp.write_text(json.dumps({"total": 1, "killed": 1, "timeout": 0, "survived": 0, "no_tests": 0, "suspicious": 0}), encoding="utf-8")
                return 0, ""

            res_z2 = py_ad.run_mutation(g_z2, _stats_only_run, {})

            # Also check old_test_changed invalidating sole is_new=True killer
            e_z2 = py_ad._check_clean_git_for_inc(rp_z)
            wr_zn = base_dir / "hw47_zn_work"
            wr_zn.mkdir(parents=True, exist_ok=True)
            for rel in ("pyproject.toml", "src/demo/__init__.py", "src/demo/a.py", "tests/test_a.py"):
                put(wr_zn, rel, (rp_z / rel).read_text(encoding="utf-8"))
            h_zn1 = py_ad._compute_test_file_ast_hashes(wr_zn, e_z2)
            k_zn1 = py_ad._compute_inc_src_cfg_key(e_z2, g_z, {}, runtime_identity="rt-hw47")
            _seed_mutants(wr_zn, {"demo.a.x_fb__mutmut_1": 1})
            py_ad._save_incremental_cache(
                wr_zn,
                k_zn1,
                h_zn1,
                {"demo.a.x_fb__mutmut_1": {"mutant": "demo.a.x_fb__mutmut_1", "nodeid": "tests/test_a.py::test_b", "base_nodeid": "tests/test_a.py::test_b", "is_new": True, "when": "call"}},
            )
            put(
                rp_z,
                "tests/test_a.py",
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n    assert fa(3) == _helper(4)\n\n"
                "def test_b():\n    assert fb(2) == 4\n",
            )
            put(wr_zn, "tests/test_a.py", (rp_z / "tests" / "test_a.py").read_text(encoding="utf-8"))
            commit_all(rp_z, "edit old test_a with new killer test_b")
            e_zn2 = py_ad._check_clean_git_for_inc(rp_z)
            h_zn2 = py_ad._compute_test_file_ast_hashes(wr_zn, e_zn2)
            k_zn2 = py_ad._compute_inc_src_cfg_key(e_zn2, g_z, {}, runtime_identity="rt-hw47")
            r_zn: list[str] = []
            ok_zn, reused_zn, rerun_zn, _ = py_ad._restore_incremental_cache(
                wr_zn, k_zn2, h_zn2, focus_canon={"tests/test_a.py::test_b"}, reason_out=r_zn,
            )

        case(
            "H226-47-03b WO-H226 복원 성공(reused=0) 시 미적용 사유 기록(유일 검출자 변경 · 기존 변경으로 신규 무효화)",
            res_z2.get("incremental") == {"reused": 0, "rerun": 1}
            and res_z2.get("incremental_skip_reason") == "변경된 테스트가 검출한 변이뿐이라 재사용 가능 변이 없음"
            and ok_zn and reused_zn == 0 and rerun_zn == 1
            and r_zn == ["기존 테스트 변경으로 신규 검출 변이 무효화(재사용 가능 변이 없음)"],
            f"res_z2={res_z2} ok_zn={ok_zn} reused_zn={reused_zn} rerun_zn={rerun_zn} r_zn={r_zn}",
        )

        # WO-H228: HW-47 키 변경 원인 1줄 진단 (H228-47-01..05)
        rp_km = _make_inc_repo(base_dir, "hw47_key_miss")
        base_km = {
            "id": "G6",
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "mutants/stats.json",
            "per_test_slice": "hw47_km",
            "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
        }
        secret_val = "SECRET_TOKEN_XYZ"
        with patch.object(py_ad, "ROOT", rp_km), \
                patch.object(py_ad, "_wrap_mutation_cmd", side_effect=lambda c, e, w: list(c)), \
                patch.object(py_ad, "_runtime_cache_identity", return_value="rt-hw47-km"):
            def _run_km(env_map: dict[str, str]):
                g_cur = dict(base_km)
                return py_ad.run_mutation(g_cur, _fake_mutmut_run(g_cur), env_map)

            # Initial run (first cache miss -> saves last_key_meta)
            r_km0 = _run_km({})

            # 1) 1 non-test file change
            put(rp_km, "web/player.js", "export const v = 1;\n")
            commit_all(rp_km, "add player.js")
            r_km1 = _run_km({})

            # 2) 2 non-test file changes
            put(rp_km, "web/media.js", "export const m = 1;\n")
            put(rp_km, "web/player.js", "export const v = 2;\n")
            commit_all(rp_km, "change media.js and player.js")
            r_km2 = _run_km({})

            # 3) 6 non-test file changes (truncated to first 5 sorted + ' 외 1건')
            for idx in range(6):
                put(rp_km, f"web/f{idx}.js", f"export const f{idx} = {idx};\n")
            commit_all(rp_km, "add 6 js files")
            r_km3 = _run_km({})

            # 4) gate_env change with secret (must not leak secret into meta JSON or skip reason)
            r_km4 = _run_km({"API_TOKEN": secret_val})
            meta_file_km = py_ad._cache_root(rp_km) / "g6_inc" / "last_key_meta" / f"{py_ad._safe_inc_slice_name(base_km)}.json"
            meta_raw_km = meta_file_km.read_text(encoding="utf-8") if meta_file_km.is_file() else ""

            # 5) Combined non-test file + meta change
            put(rp_km, "web/player.js", "export const v = 3;\n")
            commit_all(rp_km, "bump player.js again")
            r_km5 = _run_km({"API_TOKEN": "OTHER"})

            # 6) Corrupted last_key_meta JSON -> fallback to default first-run message
            meta_file_km.write_text("{broken-json", encoding="utf-8")
            put(rp_km, "web/player.js", "export const v = 4;\n")
            commit_all(rp_km, "corrupt meta fallback")
            r_km6 = _run_km({"API_TOKEN": "OTHER"})

            # 7) Deleted snapshot with same src_cfg_key -> fallback to default first-run message
            km_slice_key = py_ad._safe_inc_slice_name(base_km)
            shutil.rmtree(py_ad._cache_root(rp_km) / "g6_inc", ignore_errors=True)
            same_trees, _ = py_ad._check_clean_git_for_inc_with_reason(rp_km)
            same_k, same_meta = py_ad._compute_inc_src_cfg_key_and_meta(
                same_trees, base_km, {"API_TOKEN": "OTHER"}, runtime_identity="rt-hw47-km",
            )
            py_ad._save_last_inc_key_meta(km_slice_key, same_meta)
            r_km7 = _run_km({"API_TOKEN": "OTHER"})

            # 8) r1/r2 findings: partial meta_hashes missing gate_env, extra key, non-str, empty string,
            #    bad hex, invalid src_cfg_key, or invalid non_test_files value -> fallback
            partial_meta = {
                **same_meta,
                "src_cfg_key": "a" * 64,
                "meta_hashes": {k: v for k, v in same_meta["meta_hashes"].items() if k != "gate_env"},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, partial_meta)
            put(rp_km, "web/player.js", "export const v = 5;\n")
            commit_all(rp_km, "partial meta missing gate_env")
            r_km8 = _run_km({"API_TOKEN": "OTHER"})

            extra_meta = {
                **same_meta,
                "src_cfg_key": "b" * 64,
                "meta_hashes": {**same_meta["meta_hashes"], "unknown_key": "0" * 16},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, extra_meta)
            put(rp_km, "web/player.js", "export const v = 6;\n")
            commit_all(rp_km, "extra meta key")
            r_km9 = _run_km({"API_TOKEN": "OTHER"})

            nonstr_meta = {
                **same_meta,
                "src_cfg_key": "c" * 64,
                "meta_hashes": {**same_meta["meta_hashes"], "gate_env": 123},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, nonstr_meta)
            put(rp_km, "web/player.js", "export const v = 7;\n")
            commit_all(rp_km, "non-str meta value")
            r_km10 = _run_km({"API_TOKEN": "OTHER"})

            empty_env_meta = {
                **same_meta,
                "src_cfg_key": "d" * 64,
                "meta_hashes": {**same_meta["meta_hashes"], "gate_env": ""},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, empty_env_meta)
            put(rp_km, "web/player.js", "export const v = 8;\n")
            commit_all(rp_km, "empty meta gate_env")
            r_km11 = _run_km({"API_TOKEN": "OTHER"})

            bad_hex_meta = {
                **same_meta,
                "src_cfg_key": "e" * 64,
                "meta_hashes": {**same_meta["meta_hashes"], "gate_env": "zzzz"},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, bad_hex_meta)
            put(rp_km, "web/player.js", "export const v = 9;\n")
            commit_all(rp_km, "bad hex meta gate_env")
            r_km12 = _run_km({"API_TOKEN": "OTHER"})

            bad_key_meta = {
                **same_meta,
                "src_cfg_key": "",
            }
            py_ad._save_last_inc_key_meta(km_slice_key, bad_key_meta)
            put(rp_km, "web/player.js", "export const v = 10;\n")
            commit_all(rp_km, "empty src_cfg_key")
            r_km13 = _run_km({"API_TOKEN": "OTHER"})

            bad_key_short_meta = {
                **same_meta,
                "src_cfg_key": "deadbeef",
            }
            py_ad._save_last_inc_key_meta(km_slice_key, bad_key_short_meta)
            put(rp_km, "web/player.js", "export const v = 11;\n")
            commit_all(rp_km, "short src_cfg_key")
            r_km14 = _run_km({"API_TOKEN": "OTHER"})

            bad_file_val_meta = {
                **same_meta,
                "src_cfg_key": "f" * 64,
                "non_test_files": {"web/player.js": ""},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, bad_file_val_meta)
            put(rp_km, "web/player.js", "export const v = 12;\n")
            commit_all(rp_km, "empty non_test_files value")
            r_km15 = _run_km({"API_TOKEN": "OTHER"})

            # 9) r1/r2 findings: low slices without per_test_slice do not collide via _g6_slice_id/source;
            #    sanitized-name lookalikes (WO-1/a vs WO-1_a) do not collide;
            #    and adding a file to the same slice keeps the meta key and reports 설정·환경: cfg.
            low_a = {
                "id": "G6",
                "run": ["mutmut", "run"],
                "stats": ["mutmut", "export-cicd-stats"],
                "stats_file": "mutants/stats.json",
                "_g6_slice_id": "WO-LOW-A",
                "_slice_files": ["src/demo/a.py"],
                "inject_tool_config_source": "config/slices.toml [slice.WO-LOW-A] (자동 도출)",
                "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
            }
            low_b = {
                "id": "G6",
                "run": ["mutmut", "run"],
                "stats": ["mutmut", "export-cicd-stats"],
                "stats_file": "mutants/stats.json",
                "_g6_slice_id": "WO-LOW-B",
                "_slice_files": ["src/demo/b.py"],
                "inject_tool_config_source": "config/slices.toml [slice.WO-LOW-B] (자동 도출)",
                "inject_tool_config": {"source_paths": ["src/demo/b"], "pytest_add_cli_args_test_selection": ["tests/test_b.py"]},
            }
            low_a_expanded = {
                **low_a,
                "_slice_files": ["src/demo/a.py", "src/demo/b.py"],
                "inject_tool_config": {
                    "source_paths": ["src/demo", "src/demo/b.py"],
                    "pytest_add_cli_args_test_selection": ["tests/test_a.py"],
                },
            }
            g_la = dict(low_a)
            r_la = py_ad.run_mutation(g_la, _fake_mutmut_run(g_la), {})
            g_lb = dict(low_b)
            r_lb = py_ad.run_mutation(g_lb, _fake_mutmut_run(g_lb), {})
            g_la2 = dict(low_a_expanded)
            r_la2 = py_ad.run_mutation(g_la2, _fake_mutmut_run(g_la2), {})
            k_la = py_ad._safe_inc_slice_name(low_a)
            k_la2 = py_ad._safe_inc_slice_name(low_a_expanded)
            k_lb = py_ad._safe_inc_slice_name(low_b)
            k_slash = py_ad._safe_inc_slice_name({"per_test_slice": "WO-1/a"})
            k_under = py_ad._safe_inc_slice_name({"per_test_slice": "WO-1_a"})

        case(
            "H228-47-01 WO-H228 비테스트 파일 1~2건 변경 시 키 변경 원인 표시",
            r_km0.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)"
            and r_km1.get("incremental_skip_reason") == "키 변경(파일 1건: web/player.js)"
            and r_km2.get("incremental_skip_reason") == "키 변경(파일 2건: web/media.js, web/player.js)",
            f"r0={r_km0.get('incremental_skip_reason')!r} r1={r_km1.get('incremental_skip_reason')!r} r2={r_km2.get('incremental_skip_reason')!r}",
        )
        case(
            "H228-47-02 WO-H228 비테스트 파일 6건 변경 시 정렬 상위 5건 + 외 1건 축약",
            r_km3.get("incremental_skip_reason")
            == "키 변경(파일 6건: web/f0.js, web/f1.js, web/f2.js, web/f3.js, web/f4.js 외 1건)",
            f"r3={r_km3.get('incremental_skip_reason')!r}",
        )
        case(
            "H228-47-03 WO-H228 gate_env 변경 시 설정·환경 표시 및 비밀 값 비저장·비노출",
            r_km4.get("incremental_skip_reason") == "키 변경(설정·환경: gate_env)"
            and secret_val not in meta_raw_km
            and secret_val not in str(r_km4.get("incremental_skip_reason") or ""),
            f"r4={r_km4.get('incremental_skip_reason')!r} leaked={secret_val in meta_raw_km}",
        )
        case(
            "H228-47-04 WO-H228 파일 + 설정·환경 동시 변경 시 함께 표시",
            r_km5.get("incremental_skip_reason") == "키 변경(파일 1건: web/player.js; 설정·환경: gate_env)",
            f"r5={r_km5.get('incremental_skip_reason')!r}",
        )
        case(
            "H228-47-05 WO-H228 last_key_meta 손상 · 동일 키 스냅샷 부재 시 기본 첫 실행 문구 폴백",
            r_km6.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)"
            and r_km7.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)",
            f"r6={r_km6.get('incremental_skip_reason')!r} r7={r_km7.get('incremental_skip_reason')!r}",
        )
        case(
            "H228-47-06 [r1·r2 F1] meta_hashes 키 누락·잉여·비문자열·빈 문자열·비hex·잘못된 key/file 값 손상 시 기본 첫 실행 문구 폴백",
            all(
                r.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)"
                for r in (r_km8, r_km9, r_km10, r_km11, r_km12, r_km13, r_km14, r_km15)
            ),
            f"reasons={[r.get('incremental_skip_reason') for r in (r_km8, r_km9, r_km10, r_km11, r_km12, r_km13, r_km14, r_km15)]}",
        )
        case(
            "H228-47-07 [r1·r2 F2] low 슬라이스 교차 격리 · WO-1/a·WO-1_a 분리 · 동일 슬라이스 files 추가 시 cfg 변경 유지",
            k_la != k_lb
            and k_la == k_la2
            and k_slash != k_under
            and r_la.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)"
            and r_lb.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)"
            and r_la2.get("incremental_skip_reason") == "키 변경(설정·환경: cfg)",
            f"k_la={k_la} k_la2={k_la2} k_lb={k_lb} r_la2={r_la2.get('incremental_skip_reason')!r}",
        )

        # WO-H229: DEP-E07 (*.egg-info), DEP-E05 (WinError 1920), DEP-E09 (per_test script_arg no double-quote)
        rp_e7 = _make_inc_repo(base_dir, "hw229_egg_info")
        put(rp_e7, ".gitignore", (rp_e7 / ".gitignore").read_text(encoding="utf-8") + "*.egg-info/\n")
        commit_all(rp_e7, "ignore egg-info")
        put(rp_e7, "src/demo.egg-info/PKG-INFO", "Name: demo\n")
        put(rp_e7, "top.egg-info/PKG-INFO", "Name: top\n")
        bad_egg = py_ad.find_unexpected_ignored_file(rp_e7)
        case(
            "H229-E07 WO-H229 src/*.egg-info · 최상위 *.egg-info 무시 산출물 허용",
            bad_egg == "" and py_ad._is_workdir_skip_top("top.egg-info", is_dir=True) is True,
            f"bad_egg={bad_egg!r}",
        )

        # DEP-E05: missing .venv-wsl returns None without probing WSL; OSError(WinError 1920) falls back to WSL probe
        from types import SimpleNamespace
        fake_nt_os = SimpleNamespace(name="nt", sep=os.sep, environ=os.environ)
        rp_no_wsl = base_dir / "hw229_no_wsl"
        rp_no_wsl.mkdir(exist_ok=True)
        with patch.object(py_ad, "os", fake_nt_os), \
                patch.object(py_ad, "_probe_python_runtime_id", return_value="wsl-rt") as mock_probe:
            id_missing = py_ad._runtime_cache_identity(rp_no_wsl, {}, None)
            called_when_missing = mock_probe.called
        rp_sym = base_dir / "hw229_sym_wsl"
        (rp_sym / ".venv-wsl" / "bin").mkdir(parents=True, exist_ok=True)
        with patch.object(py_ad, "os", fake_nt_os), \
                patch.object(Path, "is_file", side_effect=OSError(1920, "WinError 1920")), \
                patch.object(py_ad, "_probe_python_runtime_id", return_value="wsl-rt-fallback") as mock_probe2:
            id_sym = py_ad._runtime_cache_identity(rp_sym, {}, None)
            called_when_sym = mock_probe2.called
        case(
            "H229-E05 WO-H229 .venv-wsl 부재 시 WSL 미호출(None) · 심볼릭 링크 WinError 1920 시 WSL 프로브 폴백",
            id_missing is None and not called_when_missing and id_sym == "wsl-rt-fallback" and called_when_sym,
            f"missing={id_missing!r}/{called_when_missing} sym={id_sym!r}/{called_when_sym}",
        )

        # DEP-E09: run_per_test_mutation fallback script_arg on Windows must NOT pre-quote /mnt/... before wrap_mutation
        rp_pt = base_dir / "hw229_pt_quote"
        rp_pt.mkdir(exist_ok=True)
        seen_pt_cmds: list[list[str]] = []

        def _fake_pt_runner(cmd, cwd=None):
            seen_pt_cmds.append(list(cmd))
            raw_p = rp_pt / "mutants" / "per_test_raw.json"
            raw_p.parent.mkdir(parents=True, exist_ok=True)
            raw_p.write_text(json.dumps({"tests": {}, "mutants": {}}), encoding="utf-8")
            return 0, ""

        with patch.object(py_ad, "os", fake_nt_os), \
                patch.object(py_ad, "ROOT", rp_pt), \
                patch.object(py_ad, "_wrap_mutation_cmd", side_effect=lambda c, e, w: list(c)):
            res_pt = py_ad.run_per_test_mutation({"id": "G6", "_mutation_workdir": str(rp_pt)}, _fake_pt_runner, {})
        script_arg_got = seen_pt_cmds[0][1] if seen_pt_cmds and len(seen_pt_cmds[0]) > 1 else ""
        case(
            "H229-E09 WO-H229 run_per_test_mutation Windows 폴백 인자 중복 작은따옴표 제거",
            "error" not in res_pt and (script_arg_got.startswith("/mnt/") or os.name != "nt") and not script_arg_got.startswith("'"),
            f"script_arg={script_arg_got!r} res={res_pt}",
        )

        # H232-B01: 비실행 프로세스 문서(work_orders/specs/*.md) 는 증분 키에서 제외, tests/browser/*.md · docs/guide.md · 정적 자산 · json 은 유지 (F01)
        rp_doc = _make_inc_repo(base_dir, "h232_b01_docs")
        e_doc0 = py_ad._check_clean_git_for_inc(rp_doc)
        k_doc0 = py_ad._compute_inc_src_cfg_key(e_doc0, {"id": "G6"}, {}, runtime_identity="rt-b01")
        for md_rel in ("work_orders/WO-01.md", "specs/001/spec.md"):
            put(rp_doc, md_rel, "# doc update\n")
        commit_all(rp_doc, "non-exec docs")
        e_doc1 = py_ad._check_clean_git_for_inc(rp_doc)
        k_doc1 = py_ad._compute_inc_src_cfg_key(e_doc1, {"id": "G6"}, {}, runtime_identity="rt-b01")
        put(rp_doc, "tests/browser/cases.md", "# browser input fixture\n")
        commit_all(rp_doc, "browser fixture md")
        e_tb = py_ad._check_clean_git_for_inc(rp_doc)
        k_tb = py_ad._compute_inc_src_cfg_key(e_tb, {"id": "G6"}, {}, runtime_identity="rt-b01")
        put(rp_doc, "docs/guide.md", "# guide update\n")
        commit_all(rp_doc, "guide md")
        e_guide = py_ad._check_clean_git_for_inc(rp_doc)
        k_guide = py_ad._compute_inc_src_cfg_key(e_guide, {"id": "G6"}, {}, runtime_identity="rt-b01")
        put(rp_doc, "src/demo/app.js", "export const x = 1;\n")
        commit_all(rp_doc, "static js")
        e_js = py_ad._check_clean_git_for_inc(rp_doc)
        k_js = py_ad._compute_inc_src_cfg_key(e_js, {"id": "G6"}, {}, runtime_identity="rt-b01")
        put(rp_doc, "docs/data.json", '{"a": 1}\n')
        commit_all(rp_doc, "docs json")
        e_json = py_ad._check_clean_git_for_inc(rp_doc)
        k_json = py_ad._compute_inc_src_cfg_key(e_json, {"id": "G6"}, {}, runtime_identity="rt-b01")
        case(
            "H232-B01 G6 증분 캐시: work_orders/specs .md 제외, tests/browser/*.md · docs/guide.md · .js · .json 변경 시 키 변경",
            k_doc1 == k_doc0 and k_tb != k_doc0 and k_guide != k_tb and k_js != k_guide and k_json != k_js,
            f"same_md={k_doc1 == k_doc0} tb_diff={k_tb != k_doc0} guide_diff={k_guide != k_tb} js_diff={k_js != k_guide} json_diff={k_json != k_js}",
        )

        # H232-C01: UTF-16LE 디코딩 + VM 기동 실패 env_error=True(exit 1 일반 Assertion 오분류 방지) + run_gates cause=harness 자동 분류 + --execution --cause 전달
        vm_err_text = "Wsl/Service/" + "CreateInstance/" + "CreateVm/" + "HCS/" + "ERROR_NO_SYSTEM_RESOURCES"
        decoded_u16 = rg._decode_proc_bytes(vm_err_text.encode("utf-16-le"))
        with patch.object(py_ad, "ROOT", rp_pt):
            vm_res = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (4294967295, vm_err_text),
                {},
            )
            vm_res_assert = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (1, "E   AssertionError: expected ERROR_NO_SYSTEM_RESOURCES"),
                {},
            )
            vm_res_ok_code = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (1, "normal test failure"),
                {},
            )
            vm_res_exit3_assert = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (3, "INTERNALERROR> AssertionError: expected ERROR_NO_SYSTEM_RESOURCES"),
                {},
            )
            vm_res_exit127_path = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (127, "/tmp/HCS/missing: not found"),
                {},
            )
            vm_res_exit1_wsl_line = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (1, vm_err_text),
                {},
            )
        rp_env = _make_inc_repo(base_dir, "h232_c01_cause")
        put(
            rp_env,
            "config/gates.toml",
            '[[gate]]\nid = "G6"\nname = "G6"\nkind = "mutation"\nmin_score = 0.8\nrun = ["mutmut", "run"]\nstats = ["mutmut", "export-cicd-stats"]\nstats_file = "stats.json"\n',
        )
        commit_all(rp_env, "env gates")
        captured_causes: list[str] = []
        exec_extra_seen: list[list[str]] = []

        def _fake_log_event(kind: str, **kw):
            if kind == "gate_run":
                captured_causes.append(str(kw.get("cause")))

        with patch.object(rg, "ROOT", rp_env), \
                patch.object(rg, "GATES", rp_env / "config" / "gates.toml"), \
                patch.object(rg, "SLICES", rp_env / "config" / "slices.toml"), \
                patch.object(rg, "REPORT", rp_env / "reports" / "gate_report.json"), \
                patch.object(rg, "RUNS", rp_env / "reports" / "runs"), \
                patch.object(rg, "ADAPTER", py_ad), \
                patch.object(rg, "log_event", side_effect=_fake_log_event), \
                patch.object(py_ad, "run_mutation", return_value={"error": "환경 오류", "env_error": True}):
            with patch.object(sys, "argv", ["run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G6"]):
                rc_auto = rg.main()
            with patch.object(sys, "argv", ["run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G6", "--cause", "implementer"]):
                rc_expl = rg.main()

        # F03: --execution 경로에서도 명시 --cause 가 하위 실행 extra_args 에 전달되는지 검증
        exec_dir = rp_env / "reports" / "executions" / "EX-1"
        exec_ws = base_dir / "h232_c01_ws"
        exec_ws.mkdir(parents=True, exist_ok=True)
        exec_dir.mkdir(parents=True, exist_ok=True)
        (exec_dir / "contract.json").write_text(
            json.dumps({
                "role": "implementer",
                "base": "HEAD",
                "wo": "WO-1",
                "slice": "S1",
                "workspace": str(exec_ws),
                "worker_start_snapshot": {},
            }),
            encoding="utf-8",
        )
        import execution as _exec_mod
        with patch.object(rg, "ROOT", rp_env), \
                patch.object(_exec_mod, "_validate_origin_drift_with_handover"), \
                patch.object(_exec_mod, "_snapshot_directory", return_value={}), \
                patch.object(_exec_mod, "_diff_snapshots", return_value=[]), \
                patch.object(_exec_mod, "_run_trusted_gates", side_effect=lambda *a, **kw: (exec_extra_seen.append(list(kw.get("extra_args") or [])) or {"returncode": 0})), \
                patch.object(sys, "argv", ["run_gates.py", "--execution", "EX-1", "--cause", "implementer"]):
            rc_exec = rg.main()
        case(
            "H232-C01 UTF-16LE 디코딩 · VM 오류 env_error=True(exit 1 Assertion 오분류 방지) · cause 자동/명시 보존 · --execution 전달",
            decoded_u16 == vm_err_text
            and vm_res.get("env_error") is True
            and vm_res_assert.get("env_error") is not True
            and vm_res_ok_code.get("env_error") is not True
            and vm_res_exit3_assert.get("env_error") is not True
            and vm_res_exit127_path.get("env_error") is not True
            and vm_res_exit1_wsl_line.get("env_error") is True
            and rc_auto == 1 and rc_expl == 1
            and captured_causes == ["harness", "implementer"]
            and rc_exec == 0 and exec_extra_seen == [["--cause", "implementer"]],
            f"dec={decoded_u16!r} vm={vm_res!r} assert={vm_res_assert!r} ex3={vm_res_exit3_assert!r} ex127={vm_res_exit127_path!r} ex1={vm_res_exit1_wsl_line!r} causes={captured_causes!r} exec={exec_extra_seen!r}",
        )

    guarded("H226-47-01~03", hw47_suite)


def main() -> int:
    return run_suite(run_hw47_cases)


if __name__ == "__main__":
    sys.exit(main())
