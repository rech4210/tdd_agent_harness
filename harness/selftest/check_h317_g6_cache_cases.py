"""WO-H317: G6 캐시 비실행 운영 문서 통일 제외 및 최상위 dist/build/*.log 무시 산출물 허용 검증."""
from __future__ import annotations

import os
import shutil
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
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


def _unlink_and_prune(fp: Path, stop_root: Path) -> None:
    fp.unlink(missing_ok=True)
    cur = fp.parent
    while cur != stop_root:
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def run_h317_cases(base_dir: Path, case, guarded) -> None:
    from adapters.python import adapter as py_ad
    from harness import paths as h_paths
    import paths as hp
    import run_gates as rg

    def h317_suite() -> None:
        # 1) Shared helper wiring & path normalization edge cases
        shared_ok = (
            rg.is_cache_excluded_doc is hp.is_cache_excluded_doc
            and py_ad._is_cache_excluded_doc is h_paths.is_cache_excluded_doc
            and Path(py_ad._is_cache_excluded_doc.__code__.co_filename).resolve()
            == Path(rg.is_cache_excluded_doc.__code__.co_filename).resolve()
            and py_ad._INC_NON_TEST_EXCLUDED_PATHS == hp.CACHE_EXCLUDED_DOC_PATHS
            and py_ad._INC_NON_EXEC_DOC_PREFIXES == hp.CACHE_EXCLUDED_DOC_PREFIXES
            and hp.is_cache_excluded_doc("docs/DECISIONS.md") is True
            and hp.is_cache_excluded_doc("./docs/DECISIONS.md") is True
            and hp.is_cache_excluded_doc("docs/HANDOFF.md") is True
            and hp.is_cache_excluded_doc("config/test_lock.json") is True
            and hp.is_cache_excluded_doc("work_orders/WO-1.md") is True
            and hp.is_cache_excluded_doc("work_orders/sub/WO-2.md") is True
            and hp.is_cache_excluded_doc("specs/001/spec.md") is True
            and hp.is_cache_excluded_doc("docs/guide.md") is False
            and hp.is_cache_excluded_doc("docs/decisions.md") is False
            and hp.is_cache_excluded_doc("tests/browser/note.md") is False
            and hp.is_cache_excluded_doc("work_orders/helper.py") is False
            and hp.is_cache_excluded_doc("work_orders/data.json") is False
            and hp.is_cache_excluded_doc("work_orders/../src/a.py") is False
            and hp.is_cache_excluded_doc("specs/a.md.py") is False
        )
        case(
            "H317-01 공용 is_cache_excluded_doc 단일 출처 · 경로 정규화 · 경계 조건",
            shared_ok,
            f"rg_same={rg.is_cache_excluded_doc is hp.is_cache_excluded_doc} "
            f"ad_same={py_ad._is_cache_excluded_doc is h_paths.is_cache_excluded_doc} "
            f"file_same={Path(py_ad._is_cache_excluded_doc.__code__.co_filename).resolve() == Path(rg.is_cache_excluded_doc.__code__.co_filename).resolve()}",
        )

        # 2) Operational doc edits preserve BOTH incremental cache key & pt_raw cache key;
        #    guide.md / tests/browser/note.md / .js / .json / .toml invalidate BOTH.
        rp_doc = _make_inc_repo(base_dir, "h317_docs")
        put(rp_doc, "config/test_lock.json", '{"v": 1}\n')
        put(rp_doc, "docs/HANDOFF.md", "handoff v1\n")
        put(rp_doc, "docs/DECISIONS.md", "decisions v1\n")
        put(rp_doc, "work_orders/WO-01.md", "# wo v1\n")
        put(rp_doc, "specs/001/spec.md", "# spec v1\n")
        put(rp_doc, "docs/guide.md", "# guide v1\n")
        put(rp_doc, "tests/browser/note.md", "# browser v1\n")
        commit_all(rp_doc, "seed docs")

        wr_doc = base_dir / "h317_docs_work"
        wr_doc.mkdir(parents=True, exist_ok=True)
        for rel in ("pyproject.toml", "src/demo/__init__.py", "src/demo/a.py", "tests/test_a.py"):
            put(wr_doc, rel, (rp_doc / rel).read_text(encoding="utf-8"))
        _seed_mutants(wr_doc, {"demo.a.x_fa__mutmut_1": 1, "demo.a.x_fb__mutmut_1": 1})
        fk_seed = {
            "demo.a.x_fa__mutmut_1": {
                "mutant": "demo.a.x_fa__mutmut_1",
                "nodeid": "tests/test_a.py::test_a",
                "base_nodeid": "tests/test_a.py::test_a",
                "is_new": False,
                "when": "call",
            },
            "demo.a.x_fb__mutmut_1": {
                "mutant": "demo.a.x_fb__mutmut_1",
                "nodeid": "tests/test_a.py::test_b",
                "base_nodeid": "tests/test_a.py::test_b",
                "is_new": False,
                "when": "call",
            },
        }
        gate_iso = {
            "id": "G6",
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "mutants/mutmut-cicd-stats.json",
            "_g6_admission_enabled": True,
            "inject_tool_config": {"source_paths": ["src/demo"]},
        }
        gate_non_iso = {
            "id": "G6",
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "mutants/mutmut-cicd-stats.json",
            "_g6_admission_enabled": True,
        }
        gate = gate_iso

        def _keys() -> tuple[str, str | None]:
            e = py_ad._check_clean_git_for_inc(rp_doc)
            assert e is not None
            k_inc = py_ad._compute_inc_src_cfg_key(e, gate, {}, runtime_identity="rt-h317")
            k_pt, pt_err = rg._compute_g6_cache_key(gate)
            assert pt_err is None, f"unexpected pt_err={pt_err!r}"
            return k_inc, k_pt

        with patch.object(rg, "ROOT", rp_doc), patch.object(py_ad, "ROOT", rp_doc), \
                patch.object(rg, "ADAPTER", py_ad), \
                patch.object(py_ad, "runtime_cache_identity", return_value="rt-h317"):
            e0 = py_ad._check_clean_git_for_inc(rp_doc)
            h0 = py_ad._compute_test_file_ast_hashes(wr_doc, e0)
            k_inc0, k_pt0 = _keys()
            py_ad._save_incremental_cache(wr_doc, k_inc0, h0, fk_seed)

            excl_results: dict[str, bool] = {}
            for rel, content in (
                ("docs/DECISIONS.md", "decisions v2\n"),
                ("docs/HANDOFF.md", "handoff v2\n"),
                ("config/test_lock.json", '{"v": 2}\n'),
                ("work_orders/WO-01.md", "# wo v2\n"),
                ("work_orders/nested/WO-02.md", "# wo nested\n"),
                ("specs/001/spec.md", "# spec v2\n"),
            ):
                put(rp_doc, rel, content)
                commit_all(rp_doc, f"edit {rel}")
                ki, kp = _keys()
                excl_results[rel] = (ki == k_inc0 and kp == k_pt0 and kp is not None)

            # Confirm actual incremental cache restore still reuses all mutants
            ok_inc_doc, reused_doc, rerun_doc, _ = py_ad._restore_incremental_cache(wr_doc, k_inc0, h0)

            incl_results: dict[str, bool] = {}
            prev_inc, prev_pt = k_inc0, k_pt0
            for rel, content in (
                ("docs/guide.md", "# guide v2\n"),
                ("tests/browser/note.md", "# browser v2\n"),
                ("src/demo/app.js", "export const v = 1;\n"),
                ("docs/meta.json", '{"x": 1}\n'),
                ("pyproject.toml", (rp_doc / "pyproject.toml").read_text(encoding="utf-8") + "\n# bump\n"),
            ):
                put(rp_doc, rel, content)
                commit_all(rp_doc, f"edit {rel}")
                ki, kp = _keys()
                incl_results[rel] = (ki != prev_inc and kp is not None and kp != prev_pt)
                prev_inc, prev_pt = ki, kp

        case(
            "H317-02 비실행 운영 문서 5종 편집 시 증분·pt_raw 캐시 키 유지 및 재사용, guide/browser.md/js/json/toml 은 양쪽 무효화",
            all(excl_results.values())
            and ok_inc_doc
            and reused_doc == 2
            and rerun_doc == 0
            and all(incl_results.values()),
            f"excl={excl_results} reuse=({ok_inc_doc},{reused_doc},{rerun_doc}) incl={incl_results}",
        )

        # 3) Ignored top-level dist/, build/, *.log files skipped cleanly (S3-1) + cache reuse
        rp_ign = _make_inc_repo(base_dir, "h317_ign")
        put(
            rp_ign,
            ".gitignore",
            (rp_ign / ".gitignore").read_text(encoding="utf-8")
            + "dist/\nbuild/\n*.log\n"
            + "dist\nbuild\n"
            + "src/dist/\ntests/build/\ntests/*.log\nserver.err.log/\n"
            + "src/demo/_gen.py\nextra.json\nextra.bin\nnoext_artifact\n",
        )
        commit_all(rp_ign, "ignore build/log/guard artifacts")

        wr_seed = base_dir / "h317_ign_seed"
        wr_seed.mkdir(parents=True, exist_ok=True)
        for rel in ("pyproject.toml", "src/demo/__init__.py", "src/demo/a.py", "tests/test_a.py"):
            put(wr_seed, rel, (rp_ign / rel).read_text(encoding="utf-8"))
        _seed_mutants(wr_seed, {"demo.a.x_fa__mutmut_1": 1, "demo.a.x_fb__mutmut_1": 1})

        with patch.object(rg, "ROOT", rp_ign), patch.object(py_ad, "ROOT", rp_ign), \
                patch.object(rg, "ADAPTER", py_ad), \
                patch.object(py_ad, "runtime_cache_identity", return_value="rt-h317"):
            e_clean = py_ad._check_clean_git_for_inc(rp_ign)
            h_clean = py_ad._compute_test_file_ast_hashes(wr_seed, e_clean)
            k_inc_clean = py_ad._compute_inc_src_cfg_key(e_clean, gate, {}, runtime_identity="rt-h317")
            k_pt_clean, _ = rg._compute_g6_cache_key(gate)
            py_ad._save_incremental_cache(wr_seed, k_inc_clean, h_clean, fk_seed)

        allowed_rels = ("dist/pkg.zip", "build/lib/a.py", "server.err.log")
        allowed_map: dict[str, bool] = {}
        for tag, rel in (
            ("top_dist_dir", "dist/pkg.zip"),
            ("top_build_dir", "build/lib/a.py"),
            ("top_log_file", "server.err.log"),
        ):
            fp = rp_ign / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text("artifact-bytes\n", encoding="utf-8")
            with patch.object(rg, "ROOT", rp_ign), patch.object(py_ad, "ROOT", rp_ign), \
                    patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "runtime_cache_identity", return_value="rt-h317"):
                wr_ok = py_ad._prepare_injected_workdir({
                    "per_test_slice": f"h317_{tag}",
                    "inject_tool_config": {"source_paths": ["src/demo"]},
                })
                not_copied = not (wr_ok / rel).exists()
                found = py_ad.find_unexpected_ignored_file(rp_ign, isolated=True)
                has_bad = py_ad.has_unexpected_ignored_files(rp_ign, isolated=True)
                e_cur, e_reason = py_ad._check_clean_git_for_inc_with_reason(rp_ign, isolated=True)
                k_pt_cur, pt_err_cur = rg._compute_g6_cache_key(gate_iso)
                ok_re, r_re, rr_re = False, 0, 0
                if e_cur is not None:
                    h_cur = py_ad._compute_test_file_ast_hashes(wr_ok, e_cur)
                    k_inc_cur = py_ad._compute_inc_src_cfg_key(e_cur, gate_iso, {}, runtime_identity="rt-h317")
                    ok_re, r_re, rr_re, _ = py_ad._restore_incremental_cache(wr_ok, k_inc_cur, h_cur)
                else:
                    k_inc_cur = ""
            allowed_map[tag] = (
                not_copied
                and found == ""
                and has_bad is False
                and e_reason is None
                and k_inc_cur == k_inc_clean
                and ok_re
                and r_re == 2
                and rr_re == 0
                and pt_err_cur is None
                and k_pt_cur == k_pt_clean
            )
            _unlink_and_prune(fp, rp_ign)
            shutil.rmtree(wr_ok, ignore_errors=True)

        # Also verify all three present simultaneously
        for rel in allowed_rels:
            fp = rp_ign / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text("combo\n", encoding="utf-8")
        with patch.object(rg, "ROOT", rp_ign), patch.object(py_ad, "ROOT", rp_ign), \
                patch.object(rg, "ADAPTER", py_ad), \
                patch.object(py_ad, "runtime_cache_identity", return_value="rt-h317"):
            wr_combo = py_ad._prepare_injected_workdir({
                "per_test_slice": "h317_combo",
                "inject_tool_config": {"source_paths": ["src/demo"]},
            })
            combo_ok = (
                all(not (wr_combo / rel).exists() for rel in allowed_rels)
                and py_ad.find_unexpected_ignored_file(rp_ign, isolated=True) == ""
                and rg._compute_g6_cache_key(gate_iso)[0] == k_pt_clean
            )
        for rel in allowed_rels:
            _unlink_and_prune(rp_ign / rel, rp_ign)
        shutil.rmtree(wr_combo, ignore_errors=True)

        case(
            "H317-03 무시된 최상위 dist/ · build/ · *.log 파일 미복사 및 증분·pt_raw 캐시 재사용",
            all(allowed_map.values()) and combo_ok,
            f"allowed={allowed_map} combo={combo_ok}",
        )

        # 4) Fail-closed guards for nested/wrong-type/code/json/bin artifacts
        guard_map: dict[str, bool] = {}
        for tag, rel in (
            ("nested_log", "tests/server.err.log"),
            ("nested_src_dist", "src/dist/x.py"),
            ("nested_tests_build", "tests/build/x.py"),
            ("top_dist_file", "dist"),
            ("top_build_file", "build"),
            ("top_log_dir", "server.err.log/x.py"),
            ("a75_gen_py", "src/demo/_gen.py"),
            ("ign_json", "extra.json"),
            ("ign_bin", "extra.bin"),
            ("ign_noext", "noext_artifact"),
        ):
            fp = rp_ign / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text("guard\n", encoding="utf-8")
            with patch.object(rg, "ROOT", rp_ign), patch.object(py_ad, "ROOT", rp_ign), \
                    patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "runtime_cache_identity", return_value="rt-h317"):
                wr_bad = py_ad._prepare_injected_workdir({
                    "per_test_slice": f"h317_bad_{tag}",
                    "inject_tool_config": {"source_paths": ["src/demo"]},
                })
                copied = (wr_bad / rel).exists()
                found_bad = py_ad.find_unexpected_ignored_file(rp_ign, isolated=True)
                has_bad = py_ad.has_unexpected_ignored_files(rp_ign, isolated=True)
                e_bad, reason_bad = py_ad._check_clean_git_for_inc_with_reason(rp_ign, isolated=True)
                k_pt_bad, _ = rg._compute_g6_cache_key(gate_iso)
            guard_map[tag] = (
                copied
                and isinstance(found_bad, str)
                and bool(found_bad)
                and has_bad is True
                and e_bad is None
                and bool(reason_bad)
                and k_pt_bad is None
            )
            _unlink_and_prune(fp, rp_ign)
            shutil.rmtree(wr_bad, ignore_errors=True)

        case(
            "H317-04 [가드] 중첩 log/dist/build · 동명 파일/디렉터리 · _gen.py · .json · .bin · 무확장자 무시 산출물 fail-closed",
            all(guard_map.values()),
            f"guards={guard_map}",
        )

        # 5) Non-isolated runs (no inject_tool_config, e.g. --admission-base without --slice) MUST fail-closed
        non_iso_map: dict[str, bool] = {}
        for tag, rel in (
            ("non_iso_build_json", "build/data.json"),
            ("non_iso_dist_zip", "dist/pkg.zip"),
            ("non_iso_log_file", "server.err.log"),
        ):
            fp = rp_ign / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text('{"k": 1}\n', encoding="utf-8")
            with patch.object(rg, "ROOT", rp_ign), patch.object(py_ad, "ROOT", rp_ign), \
                    patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "runtime_cache_identity", return_value="rt-h317"):
                found_ni = py_ad.find_unexpected_ignored_file(rp_ign)
                has_ni = py_ad.has_unexpected_ignored_files(rp_ign)
                e_ni, r_ni = py_ad._check_clean_git_for_inc_with_reason(rp_ign)
                k_pt_ni, pt_r_ni = rg._compute_g6_cache_key(gate_non_iso)
            non_iso_map[tag] = (
                isinstance(found_ni, str)
                and bool(found_ni)
                and has_ni is True
                and e_ni is None
                and bool(r_ni)
                and k_pt_ni is None
                and bool(pt_r_ni)
            )
            _unlink_and_prune(fp, rp_ign)

        # Backward compat: legacy adapter accepting only (root) still works in run_gates._compute_g6_cache_key
        legacy_ad = SimpleNamespace(
            has_unexpected_ignored_files=lambda root: False,
            find_unexpected_ignored_file=lambda root: "",
            cache_identity=lambda: "legacy",
            runtime_cache_identity=lambda root, env, g: "rt-legacy",
        )
        with patch.object(rg, "ROOT", rp_ign), patch.object(rg, "ADAPTER", legacy_ad):
            k_legacy, err_legacy = rg._compute_g6_cache_key(gate_iso)

        case(
            "H317-05 [가드] 비격리 실행(inject_tool_config 없음) 시 dist/build/*.log fail-closed · 레거시 어댑터 시그니처 호환",
            all(non_iso_map.values()) and k_legacy is not None and err_legacy is None,
            f"non_iso={non_iso_map} legacy=({k_legacy is not None},{err_legacy})",
        )

        # 6) Symlinked top-level server.err.log / dist / build MUST NOT be skipped (even when isolated=True)
        sym_unit_ok = (
            py_ad._is_workdir_skip_top("server.err.log", is_dir=False, is_symlink=True, include_build_logs=True) is False
            and py_ad._is_workdir_skip_top("dist", is_dir=True, is_symlink=True, include_build_logs=True) is False
            and py_ad._is_workdir_skip_top("build", is_dir=True, is_symlink=True, include_build_logs=True) is False
            and py_ad._is_workdir_skip_top("top.egg-info", is_dir=True, is_symlink=True, include_build_logs=True) is False
            and py_ad._is_workdir_skip_top("server.err.log", is_dir=False, is_symlink=False, include_build_logs=True) is True
            and py_ad._is_workdir_skip_top("dist", is_dir=True, is_symlink=False, include_build_logs=True) is True
            and py_ad._is_workdir_skip_top("build", is_dir=True, is_symlink=False, include_build_logs=True) is True
        )
        orig_lstat = os.lstat
        orig_is_symlink = Path.is_symlink
        sym_map: dict[str, bool] = {}
        for tag, rel, top_name in (
            ("sym_log", "server.err.log", "server.err.log"),
            ("sym_dist", "dist/pkg.zip", "dist"),
            ("sym_build", "build/lib/a.py", "build"),
        ):
            fp = rp_ign / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text("sym-target\n", encoding="utf-8")
            target_top = (rp_ign / top_name).resolve()

            target_top_raw = os.path.normpath(os.path.abspath(os.fspath(rp_ign / top_name)))
            target_top_res = os.path.normpath(os.path.abspath(os.fspath(target_top)))

            def _is_tgt(p_obj, *, _raw=target_top_raw, _res=target_top_res) -> bool:
                cand = os.path.normpath(os.path.abspath(os.fspath(p_obj)))
                return cand == _raw or cand == _res

            def _fake_lstat(path, *, _match=_is_tgt):
                if _match(path):
                    return SimpleNamespace(st_mode=stat.S_IFLNK | 0o777)
                return orig_lstat(path)

            def _fake_is_symlink(self, *, _match=_is_tgt):
                if _match(self):
                    return True
                return orig_is_symlink(self)

            with patch.object(rg, "ROOT", rp_ign), patch.object(py_ad, "ROOT", rp_ign), \
                    patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "runtime_cache_identity", return_value="rt-h317"), \
                    patch.object(py_ad.os, "lstat", side_effect=_fake_lstat), \
                    patch.object(Path, "is_symlink", _fake_is_symlink):
                wr_sym = py_ad._prepare_injected_workdir({
                    "per_test_slice": f"h317_{tag}",
                    "inject_tool_config": {"source_paths": ["src/demo"]},
                })
                kept_in_work = (wr_sym / top_name).exists() or (wr_sym / top_name).is_symlink()
                found_sym = py_ad.find_unexpected_ignored_file(rp_ign, isolated=True)
                k_pt_sym, _ = rg._compute_g6_cache_key(gate_iso)
            sym_map[tag] = kept_in_work and isinstance(found_sym, str) and bool(found_sym) and k_pt_sym is None
            _unlink_and_prune(fp, rp_ign)
            shutil.rmtree(wr_sym, ignore_errors=True)

        # Fail-closed when os.lstat raises OSError on top-level artifact
        fp_err = rp_ign / "server.err.log"
        fp_err.write_text("err\n", encoding="utf-8")
        target_err_raw = os.path.normpath(os.path.abspath(os.fspath(fp_err)))
        target_err_res = os.path.normpath(os.path.abspath(os.fspath(fp_err.resolve())))

        def _fail_lstat(path, *, _raw=target_err_raw, _res=target_err_res):
            cand = os.path.normpath(os.path.abspath(os.fspath(path)))
            if cand == _raw or cand == _res:
                raise OSError("lstat failed")
            return orig_lstat(path)

        with patch.object(py_ad, "ROOT", rp_ign), patch.object(py_ad.os, "lstat", side_effect=_fail_lstat):
            found_lstat_err = py_ad.find_unexpected_ignored_file(rp_ign, isolated=True)
        fp_err.unlink(missing_ok=True)

        # Also test a real filesystem symlink if OS allows creating one
        real_sym_ok = True
        real_dir = base_dir / "h317_real_sym_target"
        real_dir.mkdir(parents=True, exist_ok=True)
        (real_dir / "secret.py").write_text("X = 1\n", encoding="utf-8")
        real_link = rp_ign / "server.err.log"
        try:
            os.symlink(real_dir, real_link, target_is_directory=True)
            with patch.object(rg, "ROOT", rp_ign), patch.object(py_ad, "ROOT", rp_ign), \
                    patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "runtime_cache_identity", return_value="rt-h317"):
                found_rs = py_ad.find_unexpected_ignored_file(rp_ign, isolated=True)
                k_rs, _ = rg._compute_g6_cache_key(gate_iso)
            real_sym_ok = isinstance(found_rs, str) and bool(found_rs) and k_rs is None
        except OSError:
            real_sym_ok = True
        finally:
            if real_link.is_symlink() or real_link.exists():
                try:
                    real_link.unlink()
                except OSError:
                    pass

        case(
            "H317-06 [가드] 최상위 심볼릭 링크(server.err.log/dist/build/egg-info) 및 lstat 실패 시 fail-closed",
            sym_unit_ok and all(sym_map.values()) and bool(found_lstat_err) and real_sym_ok,
            f"unit={sym_unit_ok} sym={sym_map} lstat_err={found_lstat_err!r} real_sym={real_sym_ok}",
        )

    guarded("H317-01~06", h317_suite)


def main() -> int:
    return run_suite(run_h317_cases)


if __name__ == "__main__":
    sys.exit(main())
