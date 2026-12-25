"""Python 어댑터: mutmut 3 산출물에서 테스트별 변이 검출 집합 · 실행 비용을 수집한다 (WO-H206 · WO-H211).

mutmut 3 은 변이마다 첫 실패 테스트에서 멈춘다. 따라서:
1. survived(0) · no_tests(5, 33) · skipped(34) · type_check(37) 변이는 재실행 없이 확정한다.
2. 검출된 변이(killed · timeout · segfault) 중 관련 테스트가 1개뿐인 변이는 재실행 없이 그 테스트로 확정한다.
3. 관련 테스트가 2개 이상인 검출 변이는 단일 MutantRunner 스트리밍 스케줄러(기동 최대 1회,
   동일 submit_name 동시 실행 1건 제한)로 수집한다:
   - 전수 모드(mode="full", focus_new_tests=None): 모든 (변이, 관련 테스트) 쌍을 개별 실행한다.
   - 입장 단축 모드(mode="admission_focus", focus_new_tests 지정):
     ① 관련 테스트에 신규 테스트가 없는 변이는 재실행 없이 건너뛰고(0회),
     ② 기존·신규 테스트가 함께 연관된 변이는 [기존 연관 테스트 묶음]을 1회 배치(pytest -x)로 먼저 실행해
        기존 테스트가 잡으면 신규 테스트 실행을 생략하며,
     ③ 기존 테스트 묶음을 생존한 변이만 신규 테스트별로 개별 실행해 novel_mutants 를 정확히 귀속한다.
4. 원본 *.meta 는 덮어쓰지 않아 export-cicd-stats · results · show 동작이 바뀌지 않는다.
"""
from __future__ import annotations

import argparse
from collections import deque
import contextlib
import json
import math
import os
import posixpath
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterable

DETECTED_CODES = {1, 3, 36, -24, 24, 152, 255, -11, -9}


def classify_exit_code(code: int | None) -> str:
    if code is None:
        return "not_checked"
    if code == 0:
        return "survived"
    if code in DETECTED_CODES:
        return "detected"
    if code in (5, 33):
        return "no_tests"
    if code == 34:
        return "skipped"
    if code == 37:
        return "type_check"
    if code == 2:
        return "interrupted"
    return "suspicious"


def mangled_from_mutant_name(mutant_name: str) -> str:
    return mutant_name.partition("__mutmut_")[0]


def _canon_base_nodeid(nid: str) -> str:
    """매개변수화 접미사([...])와 경로 구분자를 정규화한 기준 테스트 함수 nodeid 를 돌려준다."""
    s = nid.strip().replace("\\", "/")
    if not s:
        return ""
    file_part, sep, rest = s.partition("::")
    if sep:
        if file_part.startswith("./"):
            file_part = file_part[2:]
        norm_file = posixpath.normpath(file_part) if file_part else ""
        base_rest = rest.split("[", 1)[0]
        return f"{norm_file}::{base_rest}"
    base_only = file_part.split("[", 1)[0]
    if base_only.startswith("./"):
        base_only = base_only[2:]
    return posixpath.normpath(base_only) if base_only else ""


def _is_non_windows() -> bool:
    return os.name != "nt"


@contextlib.contextmanager
def _open_stream_runner(
    worker_count: int,
    duration_by_test: dict[str, float],
    runner_factory: Callable[[int], tuple[Any, float, float]] | None,
):
    """단일 MutantRunner 를 최대 1회 기동·종료하며 pytest 설정은 그대로 두고 미설정 Hypothesis 저장소만 임시 경로로 오프로딩한다."""
    if runner_factory is not None:
        runner, timeout_const, timeout_mult = runner_factory(worker_count)
        runner.startup()
        ok = False
        try:
            yield runner, float(timeout_const), float(timeout_mult)
            ok = True
        finally:
            if not ok and hasattr(runner, "stop_all_workers"):
                try:
                    runner.stop_all_workers()
                except Exception:
                    pass
            runner.shutdown()
        return

    from mutmut.configuration import config
    from mutmut.state import state
    from mutmut.workers.isolation import get_mutant_runner

    cfg = config()
    state().duration_by_test.update(duration_by_test)

    tmp_run_dir: str | None = None
    set_hyp_env = False
    if _is_non_windows() and "HYPOTHESIS_STORAGE_DIRECTORY" not in os.environ:
        base_tmp = "/tmp" if Path("/tmp").is_dir() else None
        tmp_run_dir = tempfile.mkdtemp(prefix="mutmut-ptm-", dir=base_tmp)
        os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = str(Path(tmp_run_dir) / "hypothesis")
        set_hyp_env = True

    runner = get_mutant_runner(worker_count)
    ok = False
    try:
        runner.startup()
        try:
            yield runner, float(cfg.timeout_constant), float(cfg.timeout_multiplier)
            ok = True
        finally:
            if not ok and hasattr(runner, "stop_all_workers"):
                try:
                    runner.stop_all_workers()
                except Exception:
                    pass
            runner.shutdown()
    finally:
        if set_hyp_env:
            os.environ.pop("HYPOTHESIS_STORAGE_DIRECTORY", None)
        if tmp_run_dir is not None:
            shutil.rmtree(tmp_run_dir, ignore_errors=True)


def _load_first_killer_file(path_str: str) -> dict[str, dict]:
    p = Path(path_str)
    if not p.is_file():
        return {}
    out: dict[str, dict] = {}
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        m = rec.get("mutant")
        if isinstance(m, str) and m.strip():
            out[m.strip()] = rec
    return out


def _lookup_first_killer(
    fk_map: dict[str, dict] | None,
    canonical_key: str,
    submit_name: str,
) -> dict | None:
    if not fk_map:
        return None
    for cand in (canonical_key, submit_name, canonical_key.replace("__init__.", "")):
        if cand in fk_map and isinstance(fk_map[cand], dict):
            return fk_map[cand]
    norm_target = canonical_key.replace("__init__.", "")
    for k, v in fk_map.items():
        if isinstance(v, dict) and str(k).replace("__init__.", "") == norm_target:
            return v
    return None


def _match_assoc_nodeid(nid: str, base_nid: str, candidates: list[str]) -> str:
    if nid and nid in candidates:
        return nid
    if nid:
        norm_nid = nid.strip().replace("\\", "/")
        if norm_nid.startswith("./"):
            norm_nid = norm_nid[2:]
        for c in candidates:
            cn = c.strip().replace("\\", "/")
            if cn.startswith("./"):
                cn = cn[2:]
            if cn == norm_nid:
                return c
    if base_nid:
        b = _canon_base_nodeid(base_nid)
        for c in candidates:
            if _canon_base_nodeid(c) == b:
                return c
    return nid or base_nid


def collect_per_test_from_mutants_dir(
    mutants_dir: Path,
    pair_runner: Callable[[str, str, str], tuple[int, float]] | None = None,
    max_children: int | None = None,
    *,
    focus_new_tests: Iterable[str] | None = None,
    first_killer_by_mutant: dict[str, dict] | None = None,
    _runner_factory: Callable[[int], tuple[Any, float, float]] | None = None,
) -> dict:
    stats_path = mutants_dir / "mutmut-stats.json"
    if not stats_path.is_file():
        raise FileNotFoundError(f"mutmut 통계 파일이 없습니다: {stats_path}")
    stats_doc = json.loads(stats_path.read_text(encoding="utf-8"))
    raw_assoc = stats_doc.get("tests_by_mangled_function_name")
    raw_dur = stats_doc.get("duration_by_test")
    if not isinstance(raw_assoc, dict) or not isinstance(raw_dur, dict):
        raise ValueError(f"mutmut-stats.json 형식 오류: {stats_path}")

    is_focus = focus_new_tests is not None
    focus_canon: set[str] = (
        {c for c in (_canon_base_nodeid(str(x)) for x in focus_new_tests) if c}
        if focus_new_tests is not None
        else set()
    )

    tests_by_func: dict[str, list[str]] = {
        str(k): sorted({str(t) for t in v}) for k, v in raw_assoc.items() if isinstance(v, list)
    }
    duration_by_test: dict[str, float] = {
        str(k): float(v) for k, v in raw_dur.items() if isinstance(v, (int, float)) and not isinstance(v, bool)
    }

    meta_files = sorted(mutants_dir.rglob("*.meta"))
    if not meta_files:
        raise FileNotFoundError(f"변이 메타 파일(*.meta)이 없습니다: {mutants_dir}")

    all_tests: set[str] = set(duration_by_test.keys())
    for tlist in tests_by_func.values():
        all_tests.update(tlist)

    test_detected: dict[str, set[str]] = {t: set() for t in all_tests}
    test_seconds: dict[str, float] = {t: 0.0 for t in all_tests}
    test_runs: dict[str, int] = {t: 0 for t in all_tests}

    mutants_out: dict[str, dict] = {}
    # (submit_name, canonical_key, assoc_tests)
    multi_queue: list[tuple[str, str, list[str]]] = []
    proven_funcs: set[str] = set()

    def _group_by_func(tests: list[str]) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = {}
        for t in tests:
            fk = _canon_base_nodeid(t)
            groups.setdefault(fk, []).append(t)
        return {fk: sorted(ts) for fk, ts in sorted(groups.items())}

    for mf in meta_files:
        mdoc = json.loads(mf.read_text(encoding="utf-8"))
        exits = mdoc.get("exit_code_by_key", {})
        durs = mdoc.get("durations_by_key", {})
        if not isinstance(exits, dict):
            continue
        for key, code in exits.items():
            canonical_key = str(key)
            submit_name = canonical_key.replace("__init__.", "")
            mangled = mangled_from_mutant_name(submit_name)
            assoc = tests_by_func.get(mangled, [])
            status = classify_exit_code(code if isinstance(code, int) and not isinstance(code, bool) else None)

            if status != "detected":
                mutants_out[canonical_key] = {"status": status, "killed_by": []}
                continue

            if len(assoc) == 0:
                mutants_out[canonical_key] = {"status": "detected", "killed_by": []}
            elif len(assoc) == 1:
                only_t = assoc[0]
                fk_rec_single = _lookup_first_killer(first_killer_by_mutant, canonical_key, submit_name)
                if fk_rec_single is not None:
                    fk_when_s = str(fk_rec_single.get("when") or "call")
                    fk_nid_s = str(fk_rec_single.get("nodeid") or "")
                    fk_is_new_s = fk_rec_single.get("is_new")
                    if fk_when_s == "collect":
                        cerr_s = sorted({fk_nid_s} if fk_nid_s else {only_t})
                        mutants_out[canonical_key] = {
                            "status": "detected",
                            "killed_by": [],
                            "collection_error": cerr_s,
                        }
                        continue
                    if is_focus and fk_is_new_s is False and _canon_base_nodeid(only_t) in focus_canon:
                        mutants_out[canonical_key] = {"status": "detected", "killed_by": []}
                        continue
                test_detected.setdefault(only_t, set()).add(canonical_key)
                if is_focus:
                    canon_only = _canon_base_nodeid(only_t)
                    if canon_only in focus_canon:
                        proven_funcs.add(canon_only)
                raw_d = durs.get(canonical_key, duration_by_test.get(only_t, 0.0))
                dur_val = float(raw_d) if isinstance(raw_d, (int, float)) and not isinstance(raw_d, bool) else 0.0
                test_seconds[only_t] = test_seconds.get(only_t, 0.0) + dur_val
                test_runs[only_t] = test_runs.get(only_t, 0) + 1
                mutants_out[canonical_key] = {"status": "detected", "killed_by": [only_t]}
            else:
                mutants_out[canonical_key] = {"status": "detected", "killed_by": []}
                multi_queue.append((submit_name, canonical_key, assoc))

    if multi_queue:
        if pair_runner is not None:
            # HW-39: admission_focus 에서 first_killer 선처리(순서 독립적으로 proven_funcs 먼저 채움)
            fk_handled: dict[str, dict] = {}
            if is_focus and first_killer_by_mutant:
                for submit_name, canonical_key, assoc in multi_queue:
                    assoc_new = [t for t in assoc if _canon_base_nodeid(t) in focus_canon]
                    if not assoc_new:
                        continue
                    assoc_old = sorted(
                        (t for t in assoc if _canon_base_nodeid(t) not in focus_canon),
                        key=lambda t: (float(duration_by_test.get(t, 0.05)), t),
                    )
                    fk_rec = _lookup_first_killer(first_killer_by_mutant, canonical_key, submit_name)
                    if fk_rec is None:
                        continue
                    fk_when = str(fk_rec.get("when") or "call")
                    fk_nid = str(fk_rec.get("nodeid") or "")
                    fk_base = str(fk_rec.get("base_nodeid") or "")
                    fk_is_new = fk_rec.get("is_new")
                    if fk_when == "collect" and "::" not in fk_nid and assoc_old:
                        fk_is_new = False
                    if fk_is_new is False:
                        fk_handled[canonical_key] = {"kind": "old", "when": fk_when, "nid": fk_nid, "base": fk_base, "assoc_old": assoc_old}
                    elif fk_is_new is True:
                        if fk_when == "collect":
                            fk_handled[canonical_key] = {"kind": "new_collect", "when": fk_when, "nid": fk_nid, "base": fk_base, "assoc_new": assoc_new}
                        else:
                            matched = _match_assoc_nodeid(fk_nid, fk_base, assoc_new)
                            canon_fk = _canon_base_nodeid(matched or fk_base)
                            if canon_fk:
                                proven_funcs.add(canon_fk)
                            fk_handled[canonical_key] = {"kind": "new", "when": fk_when, "matched": matched, "canon_fk": canon_fk}

            for submit_name, canonical_key, assoc in multi_queue:
                collection_errors: set[str] = set()
                if is_focus:
                    assoc_new = [t for t in assoc if _canon_base_nodeid(t) in focus_canon]
                    if not assoc_new:
                        continue
                    if canonical_key in fk_handled:
                        info = fk_handled[canonical_key]
                        if info["kind"] == "old":
                            if info["when"] == "collect":
                                cerr_targets = [info["nid"]] if info["nid"] else list(info["assoc_old"])
                                mutants_out[canonical_key]["killed_by"] = []
                                mutants_out[canonical_key]["collection_error"] = sorted(set(cerr_targets))
                            elif info["nid"]:
                                matched_old = _match_assoc_nodeid(info["nid"], info["base"], info["assoc_old"])
                                test_detected.setdefault(matched_old, set()).add(canonical_key)
                                mutants_out[canonical_key]["killed_by"] = [matched_old]
                            else:
                                mutants_out[canonical_key]["killed_by"] = []
                            continue
                        if info["kind"] == "new_collect":
                            cerr_targets = [info["nid"]] if info["nid"] else list(info["assoc_new"])
                            mutants_out[canonical_key]["killed_by"] = []
                            mutants_out[canonical_key]["collection_error"] = sorted(set(cerr_targets))
                            continue
                        # kind == "new": skip old_batch, record first killer, only run remaining unproven new groups
                        matched_new = info["matched"]
                        killers = []
                        if matched_new:
                            killers.append(matched_new)
                            test_detected.setdefault(matched_new, set()).add(canonical_key)
                        func_groups = _group_by_func(assoc_new)
                        skipped_proven = True
                        for fkey, cases in func_groups.items():
                            if fkey in proven_funcs:
                                continue
                            for t in cases:
                                rc, dur = pair_runner(submit_name, canonical_key, t)
                                st = classify_exit_code(rc)
                                if st == "interrupted":
                                    raise RuntimeError(f"테스트별 변이 실행 오류 ({canonical_key}, {t}): exit {rc} ({st})")
                                test_seconds[t] = test_seconds.get(t, 0.0) + float(dur)
                                test_runs[t] = test_runs.get(t, 0) + 1
                                if st == "suspicious":
                                    collection_errors.add(t)
                                elif st == "detected":
                                    killers.append(t)
                                    test_detected.setdefault(t, set()).add(canonical_key)
                                    proven_funcs.add(fkey)
                                    break
                        mutants_out[canonical_key]["killed_by"] = sorted(set(killers))
                        if collection_errors:
                            mutants_out[canonical_key]["collection_error"] = sorted(collection_errors)
                        continue

                    func_groups = _group_by_func(assoc_new)
                    if all(fk in proven_funcs for fk in func_groups):
                        continue
                    assoc_old = sorted(
                        (t for t in assoc if _canon_base_nodeid(t) not in focus_canon),
                        key=lambda t: (float(duration_by_test.get(t, 0.05)), t),
                    )
                    killed_by_old: list[str] = []
                    old_suspicious = False
                    for t_old in assoc_old:
                        rc, dur = pair_runner(submit_name, canonical_key, t_old)
                        st = classify_exit_code(rc)
                        if st == "interrupted":
                            raise RuntimeError(f"테스트별 변이 실행 오류 ({canonical_key}, {t_old}): exit {rc} ({st})")
                        test_seconds[t_old] = test_seconds.get(t_old, 0.0) + float(dur)
                        test_runs[t_old] = test_runs.get(t_old, 0) + 1
                        if st == "suspicious":
                            collection_errors.add(t_old)
                            old_suspicious = True
                            continue
                        if st == "detected":
                            killed_by_old.append(t_old)
                            test_detected.setdefault(t_old, set()).add(canonical_key)
                            break
                    if killed_by_old or old_suspicious:
                        mutants_out[canonical_key]["killed_by"] = sorted(killed_by_old)
                        if collection_errors:
                            mutants_out[canonical_key]["collection_error"] = sorted(collection_errors)
                        continue
                    killers: list[str] = []
                    skipped_proven = False
                    for fkey, cases in func_groups.items():
                        if fkey in proven_funcs:
                            skipped_proven = True
                            continue
                        for t in cases:
                            rc, dur = pair_runner(submit_name, canonical_key, t)
                            st = classify_exit_code(rc)
                            if st == "interrupted":
                                raise RuntimeError(f"테스트별 변이 실행 오류 ({canonical_key}, {t}): exit {rc} ({st})")
                            test_seconds[t] = test_seconds.get(t, 0.0) + float(dur)
                            test_runs[t] = test_runs.get(t, 0) + 1
                            if st == "suspicious":
                                collection_errors.add(t)
                            elif st == "detected":
                                killers.append(t)
                                test_detected.setdefault(t, set()).add(canonical_key)
                                proven_funcs.add(fkey)
                                break
                    if not killers and not collection_errors and not skipped_proven:
                        raise RuntimeError(
                            f"검출된 변이 '{canonical_key}' 가 개별 테스트 실행에서 재현되지 않았습니다 (테스트 누락 · 실행 오류)"
                        )
                    mutants_out[canonical_key]["killed_by"] = sorted(killers)
                    if collection_errors:
                        mutants_out[canonical_key]["collection_error"] = sorted(collection_errors)
                    continue

                killers = []
                for t in assoc:
                    rc, dur = pair_runner(submit_name, canonical_key, t)
                    st = classify_exit_code(rc)
                    if st == "interrupted":
                        raise RuntimeError(f"테스트별 변이 실행 오류 ({canonical_key}, {t}): exit {rc} ({st})")
                    test_seconds[t] = test_seconds.get(t, 0.0) + float(dur)
                    test_runs[t] = test_runs.get(t, 0) + 1
                    if st == "suspicious":
                        collection_errors.add(t)
                    elif st == "detected":
                        killers.append(t)
                        test_detected.setdefault(t, set()).add(canonical_key)
                if not killers and not collection_errors:
                    raise RuntimeError(
                        f"검출된 변이 '{canonical_key}' 가 개별 테스트 실행에서 재현되지 않았습니다 (테스트 누락 · 실행 오류)"
                    )
                mutants_out[canonical_key]["killed_by"] = sorted(killers)
                if collection_errors:
                    mutants_out[canonical_key]["collection_error"] = sorted(collection_errors)
        else:
            # submit_name 별 작업 큐: (canonical_key, job_kind["single" | "old_batch" | "func_group"], tests_list)
            queues_by_sn: dict[str, deque[tuple[str, str, list[str]]]] = {}
            assoc_new_groups_by_ck: dict[str, dict[str, list[str]]] = {}
            must_reproduce_cks: list[str] = []
            reproduced_by_old: set[str] = set()
            suspicious_old_cks: set[str] = set()
            skipped_proven_cks: set[str] = set()
            killers_map: dict[str, set[str]] = {}
            collection_errors_map: dict[str, set[str]] = {}

            # HW-39: first_killer 선처리(순서 독립적으로 proven_funcs 먼저 확정)
            fk_stream_handled: dict[str, dict] = {}
            if is_focus and first_killer_by_mutant:
                for sn, ck, assoc in multi_queue:
                    assoc_new = [t for t in assoc if _canon_base_nodeid(t) in focus_canon]
                    if not assoc_new:
                        continue
                    assoc_old = sorted(
                        (t for t in assoc if _canon_base_nodeid(t) not in focus_canon),
                        key=lambda t: (float(duration_by_test.get(t, 0.05)), t),
                    )
                    fk_rec = _lookup_first_killer(first_killer_by_mutant, ck, sn)
                    if fk_rec is None:
                        continue
                    fk_when = str(fk_rec.get("when") or "call")
                    fk_nid = str(fk_rec.get("nodeid") or "")
                    fk_base = str(fk_rec.get("base_nodeid") or "")
                    fk_is_new = fk_rec.get("is_new")
                    if fk_when == "collect" and "::" not in fk_nid and assoc_old:
                        fk_is_new = False
                    if fk_is_new is False:
                        fk_stream_handled[ck] = {"kind": "old", "when": fk_when, "nid": fk_nid, "base": fk_base, "assoc_old": assoc_old}
                    elif fk_is_new is True:
                        if fk_when == "collect":
                            fk_stream_handled[ck] = {"kind": "new_collect", "when": fk_when, "nid": fk_nid, "base": fk_base, "assoc_new": assoc_new}
                        else:
                            matched = _match_assoc_nodeid(fk_nid, fk_base, assoc_new)
                            canon_fk = _canon_base_nodeid(matched or fk_base)
                            if canon_fk:
                                proven_funcs.add(canon_fk)
                            fk_stream_handled[ck] = {"kind": "new", "when": fk_when, "matched": matched, "canon_fk": canon_fk}

            for sn, ck, assoc in multi_queue:
                if is_focus:
                    assoc_new = [t for t in assoc if _canon_base_nodeid(t) in focus_canon]
                    if not assoc_new:
                        continue
                    f_groups = _group_by_func(assoc_new)
                    if ck in fk_stream_handled:
                        info = fk_stream_handled[ck]
                        must_reproduce_cks.append(ck)
                        killers_map[ck] = set()
                        if info["kind"] == "old":
                            reproduced_by_old.add(ck)
                            if info["when"] == "collect":
                                suspicious_old_cks.add(ck)
                                cerr_targets = [info["nid"]] if info["nid"] else list(info["assoc_old"])
                                collection_errors_map.setdefault(ck, set()).update(cerr_targets)
                            elif info["nid"]:
                                matched_old = _match_assoc_nodeid(info["nid"], info["base"], info["assoc_old"])
                                killers_map[ck].add(matched_old)
                                test_detected.setdefault(matched_old, set()).add(ck)
                            continue
                        if info["kind"] == "new_collect":
                            suspicious_old_cks.add(ck)
                            cerr_targets = [info["nid"]] if info["nid"] else list(info["assoc_new"])
                            collection_errors_map.setdefault(ck, set()).update(cerr_targets)
                            continue
                        # kind == "new": skip old_batch, record first killer, enqueue remaining unproven new groups
                        matched_new = info["matched"]
                        if matched_new:
                            killers_map[ck].add(matched_new)
                            test_detected.setdefault(matched_new, set()).add(ck)
                        skipped_proven_cks.add(ck)
                        assoc_new_groups_by_ck[ck] = f_groups
                        remaining_groups = [(fk, cases) for fk, cases in f_groups.items() if fk not in proven_funcs]
                        if remaining_groups:
                            q = queues_by_sn.setdefault(sn, deque())
                            for fk, cases in remaining_groups:
                                q.append((ck, "func_group", cases))
                        continue
                    if all(fk in proven_funcs for fk in f_groups):
                        skipped_proven_cks.add(ck)
                        continue
                    assoc_old = sorted(
                        (t for t in assoc if _canon_base_nodeid(t) not in focus_canon),
                        key=lambda t: (float(duration_by_test.get(t, 0.05)), t),
                    )
                    must_reproduce_cks.append(ck)
                    killers_map[ck] = set()
                    q = queues_by_sn.setdefault(sn, deque())
                    assoc_new_groups_by_ck[ck] = f_groups
                    if assoc_old:
                        q.append((ck, "old_batch", assoc_old))
                    else:
                        for fk, cases in f_groups.items():
                            if fk in proven_funcs:
                                skipped_proven_cks.add(ck)
                                continue
                            q.append((ck, "func_group", cases))
                else:
                    must_reproduce_cks.append(ck)
                    killers_map[ck] = set()
                    q = queues_by_sn.setdefault(sn, deque())
                    for t in assoc:
                        q.append((ck, "single", [t]))

            if queues_by_sn:
                workers_cap = max_children if (isinstance(max_children, int) and max_children > 0) else (os.cpu_count() or 4)
                worker_count = min(workers_cap, len(queues_by_sn))
                ready_sns: deque[str] = deque(queues_by_sn.keys())
                deferred_sns: deque[str] = deque()
                inflight_funcs: set[str] = set()
                inflight: dict[str, tuple[str, str, list[str], float]] = {}

                with _open_stream_runner(worker_count, duration_by_test, _runner_factory) as (
                    runner,
                    timeout_const,
                    timeout_mult,
                ):
                    def _enqueue_remaining_groups(sn_key: str, ck_key: str) -> None:
                        q_sn = queues_by_sn[sn_key]
                        for fk, cases in assoc_new_groups_by_ck.get(ck_key, {}).items():
                            if fk in proven_funcs:
                                skipped_proven_cks.add(ck_key)
                                continue
                            q_sn.append((ck_key, "func_group", cases))

                    def submit_next() -> bool:
                        while ready_sns:
                            sn = ready_sns.popleft()
                            q_sn = queues_by_sn[sn]
                            chosen_idx: int | None = None
                            blocked = False
                            i = 0
                            while i < len(q_sn):
                                ck_c, kind_c, tlist_c = q_sn[i]
                                if kind_c == "func_group":
                                    fk_c = _canon_base_nodeid(tlist_c[0])
                                    if fk_c in proven_funcs:
                                        skipped_proven_cks.add(ck_c)
                                        del q_sn[i]
                                        continue
                                    if fk_c in inflight_funcs:
                                        blocked = True
                                        i += 1
                                        continue
                                elif kind_c == "old_batch":
                                    fg_c = assoc_new_groups_by_ck.get(ck_c, {})
                                    if fg_c and all(fk in proven_funcs for fk in fg_c):
                                        skipped_proven_cks.add(ck_c)
                                        del q_sn[i]
                                        continue
                                chosen_idx = i
                                break
                            if chosen_idx is None:
                                if q_sn and blocked:
                                    deferred_sns.append(sn)
                                continue
                            if chosen_idx == 0:
                                ck, kind, tlist = q_sn.popleft()
                            else:
                                ck, kind, tlist = q_sn[chosen_idx]
                                del q_sn[chosen_idx]
                            if kind == "func_group":
                                inflight_funcs.add(_canon_base_nodeid(tlist[0]))
                            est_sec = sum(float(duration_by_test.get(t, 0.05)) for t in tlist)
                            cpu_limit = max(1, math.ceil((est_sec + timeout_const) * timeout_mult * 2))
                            inflight[sn] = (ck, kind, tlist, time.monotonic())
                            runner.submit(sn, tlist, cpu_limit, est_sec)
                            return True
                        return False

                    def drain_one() -> None:
                        res = runner.wait_for_result()
                        sn = str(res.mutant_name)
                        if sn not in inflight:
                            raise RuntimeError(f"테스트별 변이 워커가 요청하지 않은 변이 결과를 반환함: {sn}")
                        ck, kind, tlist, started_at = inflight.pop(sn)
                        if kind == "func_group":
                            inflight_funcs.discard(_canon_base_nodeid(tlist[0]))
                        rc = int(res.exit_code)
                        raw_dur = float(res.duration)
                        eff_dur = raw_dur if raw_dur > 0.0 else max(0.0, time.monotonic() - started_at)
                        st = classify_exit_code(rc)
                        if st == "interrupted":
                            label = tlist[0] if len(tlist) == 1 else f"{kind}({len(tlist)})"
                            raise RuntimeError(f"테스트별 변이 실행 오류 ({ck}, {label}): exit {rc} ({st})")
                        if st == "suspicious":
                            if kind == "old_batch":
                                collection_errors_map.setdefault(ck, set()).update(tlist)
                                if len(tlist) == 1:
                                    only_old = tlist[0]
                                    test_seconds[only_old] = test_seconds.get(only_old, 0.0) + eff_dur
                                    test_runs[only_old] = test_runs.get(only_old, 0) + 1
                                suspicious_old_cks.add(ck)
                            elif kind == "func_group":
                                collection_errors_map.setdefault(ck, set()).update(tlist)
                                rep_t = tlist[0]
                                test_seconds[rep_t] = test_seconds.get(rep_t, 0.0) + eff_dur
                                test_runs[rep_t] = test_runs.get(rep_t, 0) + 1
                            else:
                                t = tlist[0]
                                test_seconds[t] = test_seconds.get(t, 0.0) + eff_dur
                                test_runs[t] = test_runs.get(t, 0) + 1
                                collection_errors_map.setdefault(ck, set()).add(t)
                        elif kind == "old_batch":
                            if len(tlist) == 1:
                                only_old = tlist[0]
                                test_seconds[only_old] = test_seconds.get(only_old, 0.0) + eff_dur
                                test_runs[only_old] = test_runs.get(only_old, 0) + 1
                                if st == "detected":
                                    killers_map[ck].add(only_old)
                                    test_detected.setdefault(only_old, set()).add(ck)
                            if st == "detected":
                                reproduced_by_old.add(ck)
                            else:
                                _enqueue_remaining_groups(sn, ck)
                        elif kind == "func_group":
                            rep_t = tlist[0]
                            test_seconds[rep_t] = test_seconds.get(rep_t, 0.0) + eff_dur
                            test_runs[rep_t] = test_runs.get(rep_t, 0) + 1
                            if st == "detected":
                                killers_map[ck].add(rep_t)
                                test_detected.setdefault(rep_t, set()).add(ck)
                                proven_funcs.add(_canon_base_nodeid(rep_t))
                        else:
                            t = tlist[0]
                            test_seconds[t] = test_seconds.get(t, 0.0) + eff_dur
                            test_runs[t] = test_runs.get(t, 0) + 1
                            if st == "detected":
                                killers_map[ck].add(t)
                                test_detected.setdefault(t, set()).add(ck)
                        if queues_by_sn.get(sn):
                            ready_sns.append(sn)
                        if kind == "func_group" and deferred_sns:
                            ready_sns.extend(deferred_sns)
                            deferred_sns.clear()

                    while ready_sns or inflight:
                        while ready_sns and (runner.has_capacity() or not inflight):
                            if not submit_next():
                                break
                        if inflight:
                            drain_one()
                        elif deferred_sns:
                            ready_sns.extend(deferred_sns)
                            deferred_sns.clear()
                    runner.signal_work_complete()
                    while runner.pending_count() > 0:
                        drain_one()

            for ck in must_reproduce_cks:
                cerr = collection_errors_map.get(ck)
                if (
                    ck not in reproduced_by_old
                    and ck not in suspicious_old_cks
                    and ck not in skipped_proven_cks
                    and not killers_map[ck]
                    and not cerr
                ):
                    raise RuntimeError(
                        f"검출된 변이 '{ck}' 가 개별 테스트 실행에서 재현되지 않았습니다 (테스트 누락 · 실행 오류)"
                    )
                mutants_out[ck]["killed_by"] = sorted(killers_map[ck])
                if cerr:
                    mutants_out[ck]["collection_error"] = sorted(cerr)

    tests_out: dict[str, dict] = {}
    for t in sorted(test_detected.keys()):
        runs = test_runs.get(t, 0)
        secs = test_seconds.get(t, 0.0) if runs > 0 else float(duration_by_test.get(t, 0.0))
        tests_out[t] = {
            "detected": sorted(test_detected[t]),
            "seconds": round(max(0.0, secs), 6),
            "runs": int(runs),
        }

    out_doc: dict[str, Any] = {
        "mode": "admission_focus" if is_focus else "full",
        "tests": tests_out,
        "mutants": {k: mutants_out[k] for k in sorted(mutants_out.keys())},
    }
    if is_focus:
        out_doc["focus_new_tests"] = sorted(focus_canon)
    return out_doc


def _load_focus_new_tests_file(path_str: str) -> list[str]:
    p = Path(path_str)
    if not p.is_file():
        raise FileNotFoundError(f"신규 초점 테스트 파일을 찾을 수 없습니다: {p}")
    doc = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("new_tests"), list) or not all(
        isinstance(x, str) for x in doc["new_tests"]
    ):
        raise ValueError(f"신규 초점 테스트 파일 형식 오류 (new_tests 문자열 배열 필요): {p}")
    return list(doc["new_tests"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="mutmut 3 테스트별 변이 검출 수집기")
    ap.add_argument("--out", required=True, help="출력 JSON 경로")
    ap.add_argument("--mutants-dir", default="mutants", help="mutants 디렉터리 경로")
    ap.add_argument("--max-children", type=int, default=None, help="최대 병렬 워커 수")
    ap.add_argument(
        "--focus-new-tests-file",
        default="",
        help="슬라이스 신규 테스트 단축 측정(admission_focus) 대상 JSON 경로 ({'new_tests': [...]})",
    )
    ap.add_argument(
        "--first-killer-file",
        default="",
        help="mutmut 실행 중 수집된 첫 검출(first_killer) JSONL 경로 (HW-39)",
    )
    args = ap.parse_args(argv)

    try:
        focus_tests = _load_focus_new_tests_file(args.focus_new_tests_file) if args.focus_new_tests_file else None
        fk_map = _load_first_killer_file(args.first_killer_file) if args.first_killer_file else None
        raw = collect_per_test_from_mutants_dir(
            Path(args.mutants_dir),
            max_children=args.max_children,
            focus_new_tests=focus_tests,
            first_killer_by_mutant=fk_map,
        )
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    except Exception as exc:
        print(f"테스트별 변이 수집 실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
