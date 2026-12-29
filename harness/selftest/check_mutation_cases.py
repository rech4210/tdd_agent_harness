"""H-03: 최소 mutmut 통계 자료를 실제 어댑터와 G6에 통과시킨다."""
import ast
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "harness"), str(ROOT)]
import run_gates
from adapters.python import adapter


def _mock_run(stats_path: Path, counts: dict):
    def _fn(cmd):
        if "export-cicd-stats" in " ".join(str(x) for x in cmd):
            stats_path.parent.mkdir(parents=True, exist_ok=True)
            stats_path.write_text(json.dumps(counts), encoding="utf-8")
        return 0, ""
    return _fn


def main():
    rows = []
    with tempfile.TemporaryDirectory(prefix="mutation-case-") as tmp:
        root = Path(tmp)
        gate = {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json", "min_score": 1.0}
        for cid, counts, expected in [
            ("H03-01", {"total": 3, "killed": 0, "survived": 0, "timeout": 0, "no_tests": 0}, "baseline"),
            ("H03-R01", {"total": 0, "killed": 0, "survived": 0, "timeout": 0, "no_tests": 0}, "zero"),
            ("H03-R02", {"total": 3, "killed": 3, "survived": 0, "timeout": 0, "no_tests": 0}, "normal"),
        ]:
            # 외부 변이 도구 실행만 대체; 파싱과 G6 판정은 실제 코드.
            with patch.object(adapter, "ROOT", root), patch.object(run_gates, "ADAPTER", adapter), patch.object(run_gates, "run", side_effect=_mock_run(root / "stats.json", counts)):
                ok, detail = run_gates.mutation_gate(gate)
            good = (not ok and "변이 전 테스트가 실패" in detail and "G2" in detail and "대상 경로" not in detail) if expected == "baseline" else (not ok and detail.splitlines()[0] == "변이가 0개다. 대상 경로 설정을 확인할 것" and "증분 재사용 안 함:" in detail) if expected == "zero" else ok
            rows.append((cid, good, detail))
    # G6 보고서의 변이 집계 복사 · 어댑터 오류 시 이전 집계 초기화 (WO-H80 R 사례를 WO-H190 에서 합침)
    mgate = dict(gate, id="G6", name="mutation", kind="mutation", min_score=0.5)
    with tempfile.TemporaryDirectory(prefix="mutation-copy-") as tmp:
        root = Path(tmp)
        with patch.object(adapter, "ROOT", root), patch.object(run_gates, "ADAPTER", adapter), patch.object(run_gates, "run", side_effect=_mock_run(root / "stats.json", {"total": 4, "killed": 3, "survived": 1, "timeout": 0, "no_tests": 0})):
            run_gates.mutation_gate(mgate)
        want = {"total": 4, "killed": 3, "survived": 1, "timeout": 0, "no_tests": 0, "excluded": 0}
        entry = run_gates.gate_result(mgate, True, 1.0, "d")
        run_gates.LAST_MUTATION["killed"] = 99
        good = (
            run_gates.LAST_MUTATION["killed"] == 99
            and entry.get("mutation") == want
            and all(type(v) is int for v in entry["mutation"].values())
            and entry.get("staging") in ("ext4", "mnt_c", "native")
            and "mutation" not in run_gates.gate_result({"id": "G2", "name": "tests"}, True, 0.0, "x")
        )
        rows.append(("H190-R01 변이 게이트 항목에 집계 사본(여섯 필드, 뒤 변경 영향 없음), 다른 게이트는 키 없음", good, str(entry)))
    with patch.object(run_gates, "ADAPTER") as fake:
        fake.mutation_config_mismatch.return_value = None
        fake.run_mutation.return_value = {"error": "tool missing"}
        run_gates.LAST_MUTATION = {"stale": 1}
        run_gates.mutation_gate(mgate)
        rows.append(("H190-R02 어댑터 오류면 이전 집계를 비운다", run_gates.LAST_MUTATION is None, repr(run_gates.LAST_MUTATION)))
    with tempfile.TemporaryDirectory(prefix="mutation-copy2-") as tmp:
        root = Path(tmp)
        g2 = dict(mgate, equivalent_rules=["raise-message"])
        with patch.object(adapter, "ROOT", root), patch.object(run_gates, "ADAPTER", adapter), patch.object(run_gates, "run", side_effect=_mock_run(root / "stats.json", {"total": 9, "killed": 5, "survived": 3, "timeout": 1, "no_tests": 0})), \
                patch.object(run_gates, "equivalent_survivors", return_value=[("m1", "raise-message")]):
            run_gates.mutation_gate(g2)
        ex = run_gates.LAST_MUTATION
        bad = {}
        for label, counts in (("float", {"total": 10, "killed": 8.9, "survived": 1.1, "timeout": 0, "no_tests": 0}),
                              ("bool", {"total": 10, "killed": True, "survived": 1, "timeout": 0, "no_tests": 0})):
            with patch.object(adapter, "ROOT", root), patch.object(run_gates, "ADAPTER", adapter), patch.object(run_gates, "run", side_effect=_mock_run(root / "stats.json", counts)):
                run_gates.mutation_gate(mgate)
            bad[label] = run_gates.LAST_MUTATION
        want_ex = {"total": 9, "killed": 5, "survived": 3, "timeout": 1, "no_tests": 0, "excluded": 1}
        rows.append((
            "H190-R03 등가 제외 수 반영(excluded=1)",
            ex == want_ex and all(type(v) is int for v in ex.values()),
            repr(ex),
        ))
        rows.append(("H190-R04 정수 아닌 집계(실수 · bool)는 저장하지 않음(None)", all(v is None for v in bad.values()), repr(bad)))
    with patch.object(run_gates, "ADAPTER") as fake:
        fake.mutation_config_mismatch.return_value = "설정 불일치"
        run_gates.LAST_MUTATION = {"stale": 1}
        run_gates.mutation_gate(dict(mgate, expected_tool_config={"x": 1}))
        rows.append(("H190-R05 설정 불일치 조기 반환에서도 이전 집계를 비운다", run_gates.LAST_MUTATION is None, repr(run_gates.LAST_MUTATION)))
        run_gates.LAST_MUTATION = None
        cnt = {"total": 7, "killed": 4, "survived": 2, "timeout": 0, "no_tests": 0, "excluded": 1}
        run_gates.LAST_MUTATION = dict(cnt)
        failed = run_gates.gate_result(mgate, False, 1.0, "d")
        rows.append(("H190-R07 실패한 G6 항목: id=G6 · passed=False · excluded>0 집계 복사",
                     failed.get("id") == "G6" and failed.get("passed") is False and failed.get("mutation") == cnt, repr(failed)))
        run_gates.LAST_MUTATION = None
        rows.append(("H190-R06 집계가 없으면 게이트 항목에 mutation 키 없음", "mutation" not in run_gates.gate_result(mgate, True, 0.0, "y"), ""))
    # H190-R08: 실제 run_gates.main() 게이트 루프가 reports/gate_report.json 의 G6 항목에 mutation 집계를 남기는지 검증
    with tempfile.TemporaryDirectory(prefix="mutation-loop-") as ltmp:
        lroot = Path(ltmp)
        for gcmd in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                     ["config", "user.name", "t"]):
            subprocess.run(["git", *gcmd], cwd=lroot, check=True, capture_output=True)
        (lroot / "config").mkdir(parents=True, exist_ok=True)
        (lroot / "reports").mkdir(parents=True, exist_ok=True)
        (lroot / "config" / "gates.toml").write_text(
            '[harness]\nadapter = "python"\n\n'
            '[[gate]]\nid = "G6"\nname = "mutation"\nkind = "mutation"\n'
            'run = ["mutmut", "run"]\n'
            'stats = ["mutmut", "export-cicd-stats"]\n'
            'stats_file = "stats.json"\nmin_score = 0.5\n',
            encoding="utf-8",
            newline="\n",
        )
        subprocess.run(["git", "add", "-A"], cwd=lroot, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=lroot, check=True, capture_output=True)
        loop_cnt = {"total": 4, "killed": 3, "survived": 1, "timeout": 0, "no_tests": 0}
        saved_rg = (run_gates.ROOT, run_gates.GATES, run_gates.SLICES, run_gates.REPORT,
                    run_gates.RUNS, run_gates.ADAPTER, run_gates.LAST_MUTATION, adapter.ROOT, sys.argv[:])
        try:
            run_gates.ROOT = lroot
            run_gates.GATES = lroot / "config" / "gates.toml"
            run_gates.SLICES = lroot / "config" / "slices.toml"
            run_gates.REPORT = lroot / "reports" / "gate_report.json"
            run_gates.RUNS = lroot / "reports" / "runs"
            run_gates.ADAPTER = adapter
            adapter.ROOT = lroot
            sys.argv = ["run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G6"]
            with patch.object(adapter, "run_mutation", return_value={"counts": dict(loop_cnt), "excluded": []}), \
                    patch("events.ROOT", lroot), \
                    patch("events.EVENTS", lroot / "reports" / "events.jsonl"):
                loop_rc = run_gates.main()
        finally:
            (run_gates.ROOT, run_gates.GATES, run_gates.SLICES, run_gates.REPORT,
             run_gates.RUNS, run_gates.ADAPTER, run_gates.LAST_MUTATION, adapter.ROOT, sys.argv) = saved_rg
        rep_path = lroot / "reports" / "gate_report.json"
        rep_doc = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
        g6_entry = next((g for g in rep_doc.get("gates", []) if g.get("id") == "G6"), {})
        want_loop = {**loop_cnt, "excluded": 0}
        rows.append(("H190-R08 run_gates.main() G6 루프가 gate_report.json 항목에 mutation 집계를 기록한다",
                     loop_rc == 0 and g6_entry.get("passed") is True and g6_entry.get("mutation") == want_loop,
                     f"rc={loop_rc} g6={g6_entry}"))
    # H238-D: G6 시간 초과 표시 · 경계 통과 시 단독 재확인 · 어댑터 --max-children 1 재확인
    d_gate = dict(gate, id="G6", name="mutation", kind="mutation", min_score=0.8)
    with patch.object(run_gates, "ADAPTER") as fake:
        fake.mutation_config_mismatch.return_value = None
        fake.run_mutation.return_value = {"counts": {"total": 10, "killed": 8, "timeout": 1, "survived": 1, "no_tests": 0}}
        fake.recheck_timeout_mutants.return_value = None
        ok_no_rc, det_no_rc = run_gates.mutation_gate(d_gate)
        rows.append((
            "H238-D01 시간 초과 없이도 기준 충족(8/10>=0.8) → 재확인 미호출 · 요약에 시간 초과 수 항상 표시",
            ok_no_rc and "시간 초과 1" in det_no_rc and fake.recheck_timeout_mutants.call_count == 0,
            f"ok={ok_no_rc} calls={fake.recheck_timeout_mutants.call_count} det={det_no_rc}",
        ))
    with patch.object(run_gates, "ADAPTER") as fake:
        fake.mutation_config_mismatch.return_value = None
        fake.run_mutation.return_value = {"counts": {"total": 10, "killed": 7, "timeout": 2, "survived": 1, "no_tests": 0}}
        fake.recheck_timeout_mutants.return_value = {
            "counts": {"total": 10, "killed": 7, "timeout": 0, "survived": 3, "no_tests": 0},
            "rechecked": 2, "still_timeout": 0, "became_survived": 2, "became_killed": 0,
        }
        ok_flip, det_flip = run_gates.mutation_gate(d_gate)
        lm_flip = dict(run_gates.LAST_MUTATION or {})
        want_flip = {"total": 10, "killed": 7, "survived": 3, "timeout": 0, "no_tests": 0, "excluded": 0}
        rows.append((
            "H238-D02 시간 초과로 겨우 통과(9/10) → 재확인에서 살아남음 전환 → G6 실패(7/10) 및 집계 갱신",
            (not ok_flip) and fake.recheck_timeout_mutants.call_count == 1
            and "시간 초과 0" in det_flip and "살아남음 전환 2" in det_flip
            and lm_flip == want_flip
            and all(type(v) is int for v in lm_flip.values())
            and run_gates.LAST_G6_TIMEOUT_RECHECK == {"rechecked": 2, "still_timeout": 0, "became_survived": 2, "became_killed": 0},
            f"ok={ok_flip} lm={lm_flip} rc={run_gates.LAST_G6_TIMEOUT_RECHECK} det={det_flip}",
        ))
    with patch.object(run_gates, "ADAPTER") as fake:
        fake.mutation_config_mismatch.return_value = None
        fake.run_mutation.return_value = {"counts": {"total": 10, "killed": 7, "timeout": 2, "survived": 1, "no_tests": 0}}
        fake.recheck_timeout_mutants.return_value = {
            "counts": {"total": 10, "killed": 7, "timeout": 2, "survived": 1, "no_tests": 0},
            "rechecked": 2, "still_timeout": 2, "became_survived": 0, "became_killed": 0,
        }
        ok_keep, det_keep = run_gates.mutation_gate(d_gate)
        rows.append((
            "H238-D03 진짜 무한 반복(재확인에서도 시간 초과 유지) → 그대로 잡아냄 · G6 통과(9/10)",
            ok_keep and fake.recheck_timeout_mutants.call_count == 1
            and "잡힘 9" in det_keep and "시간 초과 2" in det_keep and "유지 2" in det_keep,
            f"ok={ok_keep} det={det_keep}",
        ))
    with tempfile.TemporaryDirectory(prefix="recheck-to-") as rtmp:
        rroot = Path(rtmp)
        mdir = rroot / "mutants" / "src" / "pkg"
        mdir.mkdir(parents=True, exist_ok=True)
        meta_path = mdir / "mod.py.meta"
        meta_path.write_text(json.dumps({
            "exit_code_by_key": {
                "pkg.mod.x_a__mutmut_1": 36,
                "pkg.mod.x_b__mutmut_2": -24,
                "pkg.mod.x_c__mutmut_3": 1,
            }
        }), encoding="utf-8", newline="\n")
        # 비격리 실행에 남은 삭제된 과거 파일의 .meta (현재 mutmut results 대상이 아님 → 재확인 제외되어야 함)
        stale_meta = mdir / "old_deleted.py.meta"
        stale_meta.write_text(json.dumps({
            "exit_code_by_key": {"pkg.old_deleted.x_z__mutmut_9": 36}
        }), encoding="utf-8", newline="\n")
        seen_cmds: list[str] = []

        def _fake_recheck_run(cmd):
            s_cmd = " ".join(str(x) for x in cmd) if isinstance(cmd, list) else str(cmd)
            seen_cmds.append(s_cmd)
            if "results" in s_cmd:
                return 0, (
                    "    pkg.mod.x_a__mutmut_1: timeout\n"
                    "    pkg.mod.x_b__mutmut_2: timeout\n"
                )
            if "export-cicd-stats" in s_cmd:
                (rroot / "stats.json").write_text(json.dumps({
                    "total": 3, "killed": 1, "timeout": 1, "survived": 1, "no_tests": 0,
                }), encoding="utf-8", newline="\n")
                return 0, ""
            cur = json.loads(meta_path.read_text(encoding="utf-8"))
            if "pkg.mod.x_a__mutmut_1" in s_cmd:
                cur["exit_code_by_key"]["pkg.mod.x_a__mutmut_1"] = 0
            elif "pkg.mod.x_b__mutmut_2" in s_cmd:
                cur["exit_code_by_key"]["pkg.mod.x_b__mutmut_2"] = 36
            meta_path.write_text(json.dumps(cur), encoding="utf-8", newline="\n")
            return 0, ""

        rg_ad = {
            "run": ["mutmut", "run", "--max-children", "4"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "stats.json",
            "min_score": 0.8,
        }
        with patch.object(adapter, "ROOT", rroot), patch.object(adapter, "_ACTIVE_MUTATION_WORKDIR", rroot):
            rc_res = adapter.recheck_timeout_mutants(rg_ad, _fake_recheck_run, {})
        mut_cmds = [c for c in seen_cmds if "export-cicd-stats" not in c and "results" not in c]
        rows.append((
            "H238-D04 어댑터 recheck_timeout_mutants: 현재 대상(results)만 --max-children 1 단독 재확인(과거 .meta 제외)",
            isinstance(rc_res, dict)
            and len(mut_cmds) == 2
            and not any("old_deleted" in c for c in mut_cmds)
            and all(("--max-children 1" in c or "'--max-children' '1'" in c) for c in mut_cmds)
            and rc_res.get("rechecked") == 2
            and rc_res.get("became_survived") == 1
            and rc_res.get("still_timeout") == 1
            and rc_res.get("counts", {}).get("timeout") == 1
            and rc_res.get("counts", {}).get("survived") == 1,
            f"res={rc_res} cmds={seen_cmds}",
        ))
    # H238-D05 (r2 R3): 실제 mutation_gate -> run_capture_full -> recheck_timeout_mutants 경로에서
    # mutmut results 가 30줄을 넘는(앞 1줄 timeout + 뒤 35줄 survived) 출력을 내도 누락 없이 재확인하고 FAIL 로 전환해야 한다.
    with tempfile.TemporaryDirectory(prefix="recheck-full-") as ftmp:
        froot = Path(ftmp)
        fmdir = froot / "mutants" / "src" / "pkg"
        fmdir.mkdir(parents=True, exist_ok=True)
        fmeta = fmdir / "mod.py.meta"
        fmeta.write_text(json.dumps({"exit_code_by_key": {"pkg.mod.x_t__mutmut_1": 36}}), encoding="utf-8", newline="\n")
        fstate = froot / "state.json"
        fstate.write_text(json.dumps({"rechecked": False}), encoding="utf-8", newline="\n")
        fscript = froot / "fake_mutmut.py"
        fscript.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "root = Path(__file__).resolve().parent\n"
            "sub = sys.argv[1] if len(sys.argv) > 1 else ''\n"
            "state_p = root / 'state.json'\n"
            "meta_p = root / 'mutants' / 'src' / 'pkg' / 'mod.py.meta'\n"
            "stats_p = root / 'stats.json'\n"
            "if sub == 'results':\n"
            "    print('    pkg.mod.x_t__mutmut_1: timeout')\n"
            "    for i in range(35):\n"
            "        print(f'    pkg.mod.x_s{i}__mutmut_1: survived')\n"
            "elif sub == 'export-cicd-stats':\n"
            "    st = json.loads(state_p.read_text(encoding='utf-8'))\n"
            "    if st['rechecked']:\n"
            "        data = {'total': 150, 'killed': 119, 'timeout': 0, 'survived': 31, 'no_tests': 0}\n"
            "    else:\n"
            "        data = {'total': 150, 'killed': 119, 'timeout': 1, 'survived': 30, 'no_tests': 0}\n"
            "    stats_p.write_text(json.dumps(data), encoding='utf-8')\n"
            "elif sub == 'run' and '--max-children' in sys.argv and '1' in sys.argv and 'pkg.mod.x_t__mutmut_1' in sys.argv:\n"
            "    m = json.loads(meta_p.read_text(encoding='utf-8'))\n"
            "    m['exit_code_by_key']['pkg.mod.x_t__mutmut_1'] = 0\n"
            "    meta_p.write_text(json.dumps(m), encoding='utf-8')\n"
            "    state_p.write_text(json.dumps({'rechecked': True}), encoding='utf-8')\n"
            "elif sub == 'run':\n"
            "    pass\n"
            "else:\n"
            "    sys.exit(2)\n",
            encoding="utf-8",
            newline="\n",
        )
        fgate = {
            "id": "G6", "name": "mutation", "kind": "mutation",
            "run": ["mutmut", "run", "--max-children", "4"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "stats.json", "min_score": 0.8,
        }
        with patch.object(adapter, "ROOT", froot), \
             patch.object(adapter, "_ACTIVE_MUTATION_WORKDIR", froot), \
             patch.object(adapter, "_wrap_mutation_cmd", side_effect=lambda cmd, env, wr: [sys.executable, str(fscript), *cmd[1:]]), \
             patch.object(run_gates, "ROOT", froot), \
             patch.object(run_gates, "ADAPTER", adapter), \
             patch.object(run_gates, "resolve", side_effect=lambda cmd: cmd):
            ok_full, det_full = run_gates.mutation_gate(fgate)
            lm_full = dict(run_gates.LAST_MUTATION or {})
        want_full = {"total": 150, "killed": 119, "survived": 31, "timeout": 0, "no_tests": 0, "excluded": 0}
        rc_full = run_gates.LAST_G6_TIMEOUT_RECHECK if isinstance(run_gates.LAST_G6_TIMEOUT_RECHECK, dict) else {}
        rc_full_items = rc_full.get("items") if isinstance(rc_full.get("items"), list) else []
        rows.append((
            "H238-D05 (R3) mutmut results >30줄 출력(앞 timeout 1 + 뒤 survived 35) → run_capture_full 로 누락 없이 재확인·G6 실패(119/150)",
            (not ok_full)
            and lm_full == want_full
            and all(type(v) is int for v in lm_full.values())
            and run_gates.LAST_G6_TIMEOUT_MUTANTS == ["pkg.mod.x_t__mutmut_1"]
            and run_gates.LAST_G6_TIMEOUT_MUTANTS_TOTAL == 1
            and len(rc_full_items) == 1
            and rc_full_items[0].get("id") == "pkg.mod.x_t__mutmut_1"
            and rc_full_items[0].get("outcome") == "became_survived"
            and isinstance(rc_full_items[0].get("seconds"), float)
            and "살아남음 전환 1" in det_full
            and "0.793" in det_full,
            f"ok={ok_full} lm={lm_full} tm={run_gates.LAST_G6_TIMEOUT_MUTANTS} rc={rc_full} det={det_full}",
        ))
    # H238-D06 (R3): timeout > 0 인데 results 에서 : timeout 줄이 0건이면 조용히 통과시키지 않고 fail-closed 오류 반환
    with tempfile.TemporaryDirectory(prefix="recheck-empty-") as etmp:
        eroot = Path(etmp)
        (eroot / "mutants").mkdir(parents=True, exist_ok=True)
        egate = {
            "run": ["mutmut", "run", "--max-children", "4"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "stats.json", "min_score": 0.8,
        }
        with patch.object(adapter, "ROOT", eroot), patch.object(adapter, "_ACTIVE_MUTATION_WORKDIR", eroot):
            empty_res = adapter.recheck_timeout_mutants(egate, lambda _cmd: (0, "    pkg.mod.x_s__mutmut_1: survived\n"), {})
        rows.append((
            "H238-D06 (R3) mutmut results 에 : timeout 줄이 0건이면 None 이 아닌 오류(fail-closed) 반환",
            isinstance(empty_res, dict) and "error" in empty_res and "찾지 못함" in empty_res["error"],
            f"res={empty_res}",
        ))
    # H244-A: WSL ext4 스테이징 · venv 지문 · 네임스페이스 · 오류/타임아웃 정리 · /mnt/c 폴백
    with tempfile.TemporaryDirectory(prefix="h244a-fp-") as htmp:
        hroot = Path(htmp)
        (hroot / ".venv-wsl" / "bin").mkdir(parents=True, exist_ok=True)
        (hroot / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8", newline="\n")
        probe_state = {"python_version": "3.12.3", "packages": ["mutmut==3.10.0", "pytest==9.2.0"], "pyvenv_cfg": "abc", "py_stat": "1:2"}

        def _fake_probe_wsl(script, *, env=None, timeout=300, stdin_text=None):
            return 0, json.dumps(probe_state)

        with patch.object(adapter, "_wsl_run_bash", side_effect=_fake_probe_wsl):
            h_base, _, e_base = adapter._compute_wsl_venv_fingerprint(hroot, hroot / ".venv-wsl")
            h_same, _, e_same = adapter._compute_wsl_venv_fingerprint(hroot, hroot / ".venv-wsl")
            probe_state["python_version"] = "3.13.1"
            h_py, _, e_py = adapter._compute_wsl_venv_fingerprint(hroot, hroot / ".venv-wsl")
            probe_state["python_version"] = "3.12.3"
            probe_state["packages"] = ["mutmut==3.10.1", "pytest==9.2.0"]
            h_pkg, _, e_pkg = adapter._compute_wsl_venv_fingerprint(hroot, hroot / ".venv-wsl")
            probe_state["packages"] = ["mutmut==3.10.0", "pytest==9.2.0"]
            probe_state["editable_meta"] = {"lib/python3.12/site-packages/demo.pth": "deadbeef"}
            h_ed, _, e_ed = adapter._compute_wsl_venv_fingerprint(hroot, hroot / ".venv-wsl")
            probe_state.pop("editable_meta", None)
            (hroot / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1.0"\n', encoding="utf-8", newline="\n")
            h_pyp, _, e_pyp = adapter._compute_wsl_venv_fingerprint(hroot, hroot / ".venv-wsl")
            (hroot / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8", newline="\n")
            (hroot / "uv.lock").write_text("lock-v1\n", encoding="utf-8", newline="\n")
            h_lock, _, e_lock = adapter._compute_wsl_venv_fingerprint(hroot, hroot / ".venv-wsl")
        rows.append((
            "H244A-01 venv 지문: 동일 입력 불변 · Python/패키지/editable/pyproject/lockfile 변경 시 해시 변경(자동 재빌드)",
            all(x is None for x in (e_base, e_same, e_py, e_pkg, e_ed, e_pyp, e_lock))
            and h_base == h_same
            and len({h_base, h_py, h_pkg, h_ed, h_pyp, h_lock}) == 6,
            f"base={h_base} same={h_same} py={h_py} pkg={h_pkg} ed={h_ed} pyp={h_pyp} lock={h_lock}",
        ))
    # H244A-02: repo+slice 네임스페이스 분리 & 고유 run_id
    with tempfile.TemporaryDirectory(prefix="h244a-ns-a-") as na, tempfile.TemporaryDirectory(prefix="h244a-ns-b-") as nb:
        rh_a = adapter._wsl_repo_hash(Path(na))
        rh_b = adapter._wsl_repo_hash(Path(nb))
        sl_full = adapter._wsl_slice_label({})
        sl_one = adapter._wsl_slice_label({"per_test_slice": "WO-01/part a"})
        staged_scripts: list[str] = []

        def _fake_stage_bash(script, *, env=None, timeout=300, stdin_text=None):
            staged_scripts.append(script)
            return 0, ""

        with patch.object(adapter, "_wsl_run_bash", side_effect=_fake_stage_bash):
            st1, err1 = adapter._stage_workdir_to_wsl_ext4(Path(na), rh_a, sl_one)
            st2, err2 = adapter._stage_workdir_to_wsl_ext4(Path(na), rh_a, sl_one)
        rows.append((
            "H244A-02 저장소·슬라이스·실행별 ext4 디렉터리 네임스페이스 분리(충돌 방지)",
            rh_a != rh_b
            and sl_full == "full"
            and sl_one == "WO-01_part_a"
            and err1 is None and err2 is None
            and isinstance(st1, dict) and isinstance(st2, dict)
            and st1["run_root"] != st2["run_root"]
            and st1["ext4_workdir"].startswith(f"/tmp/agent-harness-mutmut/{rh_a}/WO-01_part_a-")
            and st2["ext4_workdir"].startswith(f"/tmp/agent-harness-mutmut/{rh_a}/WO-01_part_a-")
            and "--exclude='./mutants'" in staged_scripts[0],
            f"rh={rh_a}/{rh_b} st1={st1} st2={st2}",
        ))
    # H244A-03: ext4 명령 래핑 · 산출물 회수 파라미터 · 오류/타임아웃 시 정리 보장
    with tempfile.TemporaryDirectory(prefix="h244a-run-") as rtmp:
        rroot = Path(rtmp)
        fake_st = {
            "run_root": "/tmp/agent-harness-mutmut/aaa111bbb222/full-1-deadbeef",
            "ext4_workdir": "/tmp/agent-harness-mutmut/aaa111bbb222/full-1-deadbeef/work",
            "ext4_plugin_dir": "/tmp/agent-harness-mutmut/aaa111bbb222/full-1-deadbeef/plugin",
            "ext4_venv": "/tmp/agent-harness-venv/envhash1234",
            "work_root": str(rroot),
        }
        seen_wrap: list[str] = []
        cleaned: list[str] = []

        def _fake_run_ok(cmd):
            cmd_s = " ".join(str(x) for x in cmd)
            seen_wrap.append(cmd_s)
            if "export-cicd-stats" in cmd_s:
                sp = rroot / "mutants" / "mutmut-cicd-stats.json"
                sp.parent.mkdir(parents=True, exist_ok=True)
                sp.write_text(json.dumps({"total": 5, "killed": 5, "timeout": 0, "survived": 0, "no_tests": 0}), encoding="utf-8")
            return 0, ""

        def _fake_clean(st):
            cleaned.append(st["run_root"])

        hgate = {
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "mutants/mutmut-cicd-stats.json",
            "min_score": 0.85,
        }
        # Keep real os.name untouched so pathlib.Path stays valid on POSIX/WSL.
        fake_nt_os = type(
            "_FakeNtOs",
            (),
            {"name": "nt", "environ": dict(os.environ), "__getattr__": lambda _self, attr: getattr(os, attr)},
        )()
        with patch.object(adapter, "ROOT", rroot), \
             patch.object(adapter, "os", fake_nt_os), \
             patch.object(adapter, "_should_use_wsl_ext4_staging", return_value=True), \
             patch.object(adapter, "_ensure_wsl_ext4_venv", return_value=(fake_st["ext4_venv"], "envhash1234", None)), \
             patch.object(adapter, "_stage_workdir_to_wsl_ext4", return_value=(dict(fake_st), None)), \
             patch.object(adapter, "_retrieve_wsl_ext4_artifacts", return_value=(True, None)), \
             patch.object(adapter, "_cleanup_wsl_ext4_staging", side_effect=_fake_clean), \
             patch.object(adapter, "_wsl_run_bash", return_value=(0, "")):
            res_ok = adapter.run_mutation(hgate, _fake_run_ok, {})
        ext4_cmd_ok = (
            len(seen_wrap) == 2
            and fake_st["ext4_workdir"] in seen_wrap[0]
            and f"{fake_st['ext4_venv']}/bin/python" in seen_wrap[0]
            and "'-m' 'mutmut' 'run'" in seen_wrap[0]
            and f"HARNESS_FK_OUT='{fake_st['ext4_workdir']}/mutants/first_killer_raw.jsonl'" in seen_wrap[0]
            and f"PYTHONPATH='{fake_st['ext4_plugin_dir']}'" in seen_wrap[0]
            and "fallback_reason" not in res_ok
            and res_ok.get("counts", {}).get("killed") == 5
            and cleaned == [fake_st["run_root"]]
        )
        cleaned.clear()
        raised = False
        try:
            with patch.object(adapter, "ROOT", rroot), \
                 patch.object(adapter, "os", fake_nt_os), \
                 patch.object(adapter, "_should_use_wsl_ext4_staging", return_value=True), \
                 patch.object(adapter, "_ensure_wsl_ext4_venv", return_value=(fake_st["ext4_venv"], "envhash1234", None)), \
                 patch.object(adapter, "_stage_workdir_to_wsl_ext4", return_value=(dict(fake_st), None)), \
                 patch.object(adapter, "_cleanup_wsl_ext4_staging", side_effect=_fake_clean):
                adapter.run_mutation(hgate, lambda _c: (_ for _ in ()).throw(subprocess.TimeoutExpired("wsl", 1)), {})
        except subprocess.TimeoutExpired:
            raised = True
        rows.append((
            "H244A-03 ext4 작업본+ext4 venv 실행 · 플러그인 ext4 경로 · 단독 실행 완료/타임아웃 시 항상 정리",
            ext4_cmd_ok and raised and cleaned == [fake_st["run_root"]],
            f"res={res_ok} seen={seen_wrap} raised={raised} cleaned={cleaned}",
        ))
    # H244A-04: mutation_gate 는 오류 발생 시에도 cleanup_mutation_staging 을 finally 에서 호출
    with patch.object(run_gates, "ADAPTER") as fake_ad:
        fake_ad.mutation_config_mismatch.return_value = None
        fake_ad.run_mutation.return_value = {"error": "boom", "fallback_reason": "WSL ext4 스테이징 실패로 /mnt/c 폴백: disk full"}
        ok_fb_err, det_fb_err = run_gates.mutation_gate(dict(gate, id="G6", name="mutation", kind="mutation", min_score=0.85))
    with patch.object(run_gates, "ADAPTER") as fake_ad2:
        fake_ad2.mutation_config_mismatch.return_value = None
        fake_ad2.run_mutation.return_value = {
            "counts": {"total": 10, "killed": 9, "timeout": 0, "survived": 1, "no_tests": 0},
            "fallback_reason": "WSL ext4 스테이징 실패로 /mnt/c 폴백: venv 복사 실패",
        }
        ok_fb_pass, det_fb_pass = run_gates.mutation_gate(dict(gate, id="G6", name="mutation", kind="mutation", min_score=0.85))
    rows.append((
        "H244A-04 /mnt/c 폴백 사유가 게이트 상세에 명시되고 오류 시에도 staging 정리가 호출됨",
        (not ok_fb_err)
        and "disk full" in det_fb_err
        and fake_ad.cleanup_mutation_staging.call_count == 1
        and ok_fb_pass
        and "venv 복사 실패" in det_fb_pass
        and fake_ad2.cleanup_mutation_staging.call_count == 1,
        f"err={det_fb_err!r} pass={det_fb_pass!r}",
    ))
    # H244A-05: 실제 WSL ext4 회수·정리 통합 스모크(Windows + WSL 가용 시) — .meta/stats 만 회수하고 .py 는 회수하지 않음
    if os.name == "nt":
        rc_probe, _ = adapter._wsl_run_bash("true", timeout=15)
        if rc_probe == 0:
            tag = uuid.uuid4().hex[:10]
            rr = f"{adapter._WSL_MUTMUT_STAGE_BASE}/selftest-{tag}/run-{tag}"
            ew = f"{rr}/work"
            st_real = {"run_root": rr, "ext4_workdir": ew, "ext4_venv": ""}
            with tempfile.TemporaryDirectory(prefix="h244a-ret-") as ret_tmp:
                ret_root = Path(ret_tmp)
                stale_meta = ret_root / "mutants" / "src" / "old.py.meta"
                stale_meta.parent.mkdir(parents=True, exist_ok=True)
                stale_meta.write_text("{}", encoding="utf-8")
                try:
                    setup_sh = (
                        f"set -euo pipefail; mkdir -p '{ew}/mutants/src'; "
                        f"printf '{{}}' > '{ew}/mutants/mutmut-stats.json'; "
                        f"printf '{{\"total\":1,\"killed\":1}}' > '{ew}/mutants/mutmut-cicd-stats.json'; "
                        f"printf '{{\"mutant\":\"m1\"}}\\n' > '{ew}/mutants/first_killer_raw.jsonl'; "
                        f"printf '{{\"exit_code_by_key\":{{\"m1\":1}}}}' > '{ew}/mutants/src/mod.py.meta'; "
                        f"printf 'def f(): return 1\\n' > '{ew}/mutants/src/mod.py'"
                    )
                    rc_s, out_s = adapter._wsl_run_bash(setup_sh, timeout=30)
                    ok_ret, err_ret = adapter._retrieve_wsl_ext4_artifacts(
                        st_real, ret_root, stats_file_rel="mutants/mutmut-cicd-stats.json", replace_meta=True
                    )
                finally:
                    adapter._cleanup_wsl_ext4_staging(st_real)
                    adapter._wsl_run_bash(f"rm -rf '{adapter._WSL_MUTMUT_STAGE_BASE}/selftest-{tag}'", timeout=15)
                rc_gone, _ = adapter._wsl_run_bash(f"test ! -e '{rr}'", timeout=15)
                rows.append((
                    "H244A-05 WSL ext4 산출물 선택 회수(.meta/stats/fk 만, .py 미회수, 오래된 .meta 교체) 및 정리",
                    rc_s == 0
                    and ok_ret and err_ret is None
                    and (ret_root / "mutants" / "mutmut-stats.json").is_file()
                    and (ret_root / "mutants" / "mutmut-cicd-stats.json").is_file()
                    and (ret_root / "mutants" / "first_killer_raw.jsonl").is_file()
                    and (ret_root / "mutants" / "src" / "mod.py.meta").is_file()
                    and not (ret_root / "mutants" / "src" / "old.py.meta").exists()
                    and not (ret_root / "mutants" / "src" / "mod.py").exists()
                    and rc_gone == 0,
                    f"rc_s={rc_s} ok_ret={ok_ret} err_ret={err_ret} rc_gone={rc_gone} out_s={out_s}",
                ))
    # H244A-06: run_mutation 에서 venv/스테이징 실패 시 /mnt/c 경로로 안전 폴백 및 사유 반환
    with tempfile.TemporaryDirectory(prefix="h244a-fb-") as fbtmp:
        fbroot = Path(fbtmp)
        fb_cmds: list[str] = []

        def _fake_fb_run(cmd):
            cs = " ".join(str(x) for x in cmd)
            fb_cmds.append(cs)
            if "export-cicd-stats" in cs:
                (fbroot / "stats.json").write_text(json.dumps({"total": 3, "killed": 3, "timeout": 0, "survived": 0, "no_tests": 0}), encoding="utf-8")
            return 0, ""

        with patch.object(adapter, "ROOT", fbroot), \
             patch.object(adapter, "_should_use_wsl_ext4_staging", return_value=True), \
             patch.object(adapter, "_ensure_wsl_ext4_venv", return_value=(None, None, "venv copy boom")):
            fb_res = adapter.run_mutation(gate, _fake_fb_run, {})
        rows.append((
            "H244A-06 run_mutation: venv 스테이징 실패 시 /mnt/c 폴백 실행 성공 및 fallback_reason 반환",
            "error" not in fb_res
            and fb_res.get("counts", {}).get("killed") == 3
            and "venv copy boom" in str(fb_res.get("fallback_reason") or "")
            and len(fb_cmds) == 2
            and "/tmp/agent-harness-mutmut" not in fb_cmds[0],
            f"res={fb_res} cmds={fb_cmds}",
        ))
    # H244A-07 (#171 F1): PEP 660 finder / non-__editable__ .pth / moved-venv shebang rewrite + warm bash -c exit 0
    if os.name == "nt":
        rc_probe, _ = adapter._wsl_run_bash("exit 0", timeout=15)
        if rc_probe == 0:
            tag = uuid.uuid4().hex[:10]
            base_v = f"/tmp/agent-harness-venv/selftest-rw-{tag}"
            fake_dest = f"{base_v}/dest"
            try:
                fake_proj = "flatpkg"
                fake_repo = "/mnt/c/work/Test/FlatPkg"
                setup_rw = (
                    f"set -euo pipefail; mkdir -p '{fake_dest}/bin' '{fake_dest}/lib/python3.12/site-packages'; "
                    f"printf '#!/mnt/C/OLD/COPY/.venv-wsl/bin/python3.12\\nprint(1)\\n' > '{fake_dest}/bin/toolx'; "
                    f"chmod +x '{fake_dest}/bin/toolx'; "
                    f"printf '/mnt/c/work/test/flatpkg/src\\n/tmp/keep\\n' > '{fake_dest}/lib/python3.12/site-packages/flatpkg.pth'; "
                    f"printf '/mnt/c/work/test/flatpkg_common/src\\n' > '{fake_dest}/lib/python3.12/site-packages/flatpkg_common.pth'; "
                    f"printf '/mnt/c/work/test/shared_lib/src\\n' > '{fake_dest}/lib/python3.12/site-packages/__editable__.shared_lib-0.1.0.pth'; "
                    f"printf 'import __editable___flatpkg_0_1_0_finder\\n__editable___flatpkg_0_1_0_finder.install()\\n' > '{fake_dest}/lib/python3.12/site-packages/__editable__.flatpkg-0.1.0.pth'; "
                    f"printf \"MAPPING = {{'flatpkg': '/mnt/c/work/Test/FlatPkg/flatpkg'}}\\n\" > '{fake_dest}/lib/python3.12/site-packages/__editable___flatpkg_0_1_0_finder.py'; "
                    f"printf \"MAPPING = {{'flatpkg_common': '/mnt/c/work/Test/flatpkg_common'}}\\n\" > '{fake_dest}/lib/python3.12/site-packages/__editable___flatpkg_common_0_1_0_finder.py'"
                )
                rc_rw0, out_rw0 = adapter._wsl_run_bash(setup_rw, timeout=30)
                # Extract actual rewrite_py from _ensure_wsl_ext4_venv by running a mock copy into base_v
                captured_scripts: list[str] = []
                real_wsl = adapter._wsl_run_bash

                def _cap_wsl(script, *, env=None, timeout=300, stdin_text=None):
                    captured_scripts.append(script)
                    if "MISSING_VENV_PYTHON" in script:
                        return 0, json.dumps({"python_version": "3.12.3", "packages": [], "pyvenv_cfg": "", "py_stat": "1:1", "editable_meta": {}})
                    return 0, ""

                with tempfile.TemporaryDirectory(prefix="h244a-rw-") as rwtmp:
                    rwr = Path(rwtmp)
                    (rwr / ".venv-wsl").mkdir(parents=True, exist_ok=True)
                    (rwr / "pyproject.toml").write_text('[project]\nname = "flatpkg"\n', encoding="utf-8", newline="\n")
                    with patch.object(adapter, "_wsl_run_bash", side_effect=_cap_wsl):
                        adapter._ensure_wsl_ext4_venv(rwr)
                rw_script = captured_scripts[1] if len(captured_scripts) > 1 else ""
                # Run the exact python -c rewrite block embedded in rw_script against fake_dest
                import re as _re
                m_rw = _re.search(r'"\$TMP/bin/python" -c (\'(?:[^\']|\'"\'"\')*\')', rw_script)
                rw_ok = False
                rw_detail = ""
                if rc_rw0 == 0 and m_rw:
                    rc_rw1, out_rw1 = real_wsl(
                        f"set -euo pipefail; python3 -c {m_rw.group(1)} '{fake_dest}' '/mnt/c/work/Test/FlatPkg/.venv-wsl' '{fake_repo}' '{fake_proj}'",
                        timeout=30,
                    )
                    rc_chk, out_chk = real_wsl(
                        f"head -n 1 '{fake_dest}/bin/toolx'; echo '---'; cat '{fake_dest}/lib/python3.12/site-packages/flatpkg.pth'; echo '---'; "
                        f"cat '{fake_dest}/lib/python3.12/site-packages/__editable__.flatpkg-0.1.0.pth'; echo '---'; "
                        f"cat '{fake_dest}/lib/python3.12/site-packages/flatpkg_common.pth'; echo '---'; "
                        f"cat '{fake_dest}/lib/python3.12/site-packages/__editable__.shared_lib-0.1.0.pth'; echo '---'; "
                        f"test ! -e '{fake_dest}/lib/python3.12/site-packages/__editable___flatpkg_0_1_0_finder.py' && echo 'FINDER_REMOVED'; "
                        f"test -f '{fake_dest}/lib/python3.12/site-packages/__editable___flatpkg_common_0_1_0_finder.py' && echo 'SIBLING_FINDER_KEPT'",
                        timeout=30,
                    )
                    rw_ok = (
                        rc_rw1 == 0
                        and rc_chk == 0
                        and f"#!{fake_dest}/bin/python" in out_chk
                        and "/mnt/c/work/test/flatpkg/src" not in out_chk.lower()
                        and "/tmp/keep" in out_chk
                        and "__editable___flatpkg" not in out_chk
                        and "FINDER_REMOVED" in out_chk
                        and "/mnt/c/work/test/flatpkg_common/src" in out_chk.lower()
                        and "/mnt/c/work/test/shared_lib/src" in out_chk.lower()
                        and "SIBLING_FINDER_KEPT" in out_chk
                    )
                    rw_detail = f"rc1={rc_rw1} out1={out_rw1!r} chk={out_chk!r}"
                else:
                    rw_detail = f"rc0={rc_rw0} out0={out_rw0!r} matched={bool(m_rw)}"
            finally:
                adapter._wsl_run_bash(f"rm -rf '{base_v}'", timeout=30)
            rows.append((
                "H244A-07 (#171 F1 + warm bash -c) non-__editable__ .pth · PEP 660 finder · moved-venv shebang 제거 및 exit 0 정상",
                rw_ok,
                rw_detail,
            ))
    # H244A-08 (#171 F2 & F3 & F5): symlink 차단 · dot-prefix stats_file 보존 · include_fk_raw=False
    if os.name == "nt":
        rc_probe, _ = adapter._wsl_run_bash("true", timeout=15)
        if rc_probe == 0:
            tag = uuid.uuid4().hex[:10]
            rr = f"{adapter._WSL_MUTMUT_STAGE_BASE}/selftest-sec-{tag}/run-{tag}"
            ew = f"{rr}/work"
            st_sec = {"run_root": rr, "ext4_workdir": ew, "ext4_venv": ""}
            with tempfile.TemporaryDirectory(prefix="h244a-sec-") as sec_tmp:
                sec_root = Path(sec_tmp)
                try:
                    adapter._wsl_run_bash(
                        f"set -euo pipefail; mkdir -p '{ew}/mutants'; "
                        f"printf '{{\"total\":2,\"killed\":2}}' > '{ew}/.stats.json'; "
                        f"printf '{{\"mutant\":\"m1\"}}\\n' > '{ew}/mutants/first_killer_raw.jsonl'; "
                        f"ln -s /etc/hosts '{ew}/mutants/evil.meta'",
                        timeout=30,
                    )
                    ok_sym, err_sym = adapter._retrieve_wsl_ext4_artifacts(
                        st_sec, sec_root, stats_file_rel=".stats.json", include_fk_raw=False, replace_meta=True
                    )
                    # Remove symlink and verify dot-prefixed .stats.json retrieved & first_killer_raw NOT resurrected
                    adapter._wsl_run_bash(f"rm -f '{ew}/mutants/evil.meta'", timeout=15)
                    ok_dot, err_dot = adapter._retrieve_wsl_ext4_artifacts(
                        st_sec, sec_root, stats_file_rel=".stats.json", include_fk_raw=False, replace_meta=True
                    )
                finally:
                    adapter._cleanup_wsl_ext4_staging(st_sec)
                    adapter._wsl_run_bash(f"rm -rf '{adapter._WSL_MUTMUT_STAGE_BASE}/selftest-sec-{tag}'", timeout=15)
                rows.append((
                    "H244A-08 (#171 F2/F3/F5) 심볼릭 링크 회수 거부 · .stats.json 경로 보존 · include_fk_raw=False 미복원",
                    (not ok_sym)
                    and "symlink" in str(err_sym or "")
                    and ok_dot and err_dot is None
                    and (sec_root / ".stats.json").is_file()
                    and not (sec_root / "mutants" / "first_killer_raw.jsonl").exists(),
                    f"sym=({ok_sym},{err_sym}) dot=({ok_dot},{err_dot})",
                ))
    # H244A-09 (#171 F4 & F5): _survivor_diffs_wsl uses stdin (no Win32 cmdline overflow) & _format_wsl_ext4_cmd handles python3.12 / path prefix
    seen_stdin: dict = {}

    def _fake_sd_bash(script, *, env=None, timeout=300, stdin_text=None):
        seen_stdin["script"] = script
        seen_stdin["stdin"] = stdin_text
        return 0, json.dumps({})

    big_mids = [f"pkg.mod.x_fn_{i}__mutmut_{i}" for i in range(600)]
    with patch.object(adapter, "_wsl_run_bash", side_effect=_fake_sd_bash):
        adapter._survivor_diffs_wsl({"ext4_workdir": "/tmp/agent-harness-mutmut/a/b/work", "ext4_venv": "/tmp/agent-harness-venv/e"}, big_mids)
    fmt_py312 = " ".join(adapter._format_wsl_ext4_cmd(["python3.12", "-m", "pytest"], {}, {"ext4_workdir": "/tmp/agent-harness-mutmut/a/b/work", "ext4_venv": "/tmp/agent-harness-venv/e"}))
    fmt_tool = " ".join(adapter._format_wsl_ext4_cmd([".venv-wsl/bin/xenon", "src"], {}, {"ext4_workdir": "/tmp/agent-harness-mutmut/a/b/work", "ext4_venv": "/tmp/agent-harness-venv/e"}))
    rows.append((
        "H244A-09 (#171 F4/F5) _survivor_diffs_wsl stdin 전달(32K 초과 방지) · python3.12/경로 접두 명령 정규화",
        "pkg.mod.x_fn_599" not in str(seen_stdin.get("script") or "")
        and len(json.loads(seen_stdin.get("stdin") or "[]")) == 600
        and "/tmp/agent-harness-venv/e/bin/python" in fmt_py312
        and "/tmp/agent-harness-venv/e/bin/xenon" in fmt_tool
        and ".venv-wsl/bin/xenon" not in fmt_tool
        and " -lc " not in fmt_py312,
        f"len_script={len(seen_stdin.get('script') or '')} py312={fmt_py312!r} tool={fmt_tool!r}",
    ))
    # H244A-10 (#171 F5): downstream recheck/per_test error preserves fallback_line
    with patch.object(run_gates, "ADAPTER") as fake_ad3:
        fake_ad3.mutation_config_mismatch.return_value = None
        fake_ad3.run_mutation.return_value = {
            "counts": {"total": 10, "killed": 7, "timeout": 2, "survived": 1, "no_tests": 0},
            "fallback_reason": "WSL ext4 스테이징 실패로 /mnt/c 폴백: disk full",
        }
        fake_ad3.recheck_timeout_mutants.return_value = {"error": "recheck failed"}
        ok_rc_fb, det_rc_fb = run_gates.mutation_gate(dict(gate, id="G6", name="mutation", kind="mutation", min_score=0.85))
    with patch.object(run_gates, "ADAPTER") as fake_ad4:
        fake_ad4.mutation_config_mismatch.return_value = None
        fake_ad4.run_mutation.return_value = {
            "counts": {"total": 10, "killed": 10, "timeout": 0, "survived": 0, "no_tests": 0},
            "fallback_reason": "WSL ext4 스테이징 실패로 /mnt/c 폴백: disk full",
        }
        fake_ad4.run_per_test_mutation.return_value = {"error": "per-test failed"}
        ok_pt_fb, det_pt_fb = run_gates.mutation_gate(dict(gate, id="G6", name="mutation", kind="mutation", min_score=0.85, per_test_enabled=True))
    rows.append((
        "H244A-10 (#171 F5) recheck·per_test 오류에서도 fallback_reason 문구가 유지됨",
        (not ok_rc_fb) and "recheck failed" in det_rc_fb and "disk full" in det_rc_fb
        and (not ok_pt_fb) and "per-test failed" in det_pt_fb and "disk full" in det_pt_fb,
        f"rc={det_rc_fb!r} pt={det_pt_fb!r}",
    ))
    # WO-H284: 실행 위치(staging) 3모드 관측성 · 시간 초과 변이 개별 ID 및 재확인 items 기록
    with tempfile.TemporaryDirectory(prefix="h284-staging-") as s1tmp:
        s1root = Path(s1tmp)
        s1_gate = {
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "stats.json",
            "min_score": 0.8,
        }
        fake_nt_env = dict(os.environ)
        fake_nt_env.pop("HARNESS_DISABLE_WSL_EXT4", None)
        fake_nt_os = type(
            "_FakeNtOs284",
            (),
            {"name": "nt", "environ": fake_nt_env, "__getattr__": lambda _self, attr: getattr(os, attr)},
        )()
        fake_nt_disabled_os = type(
            "_FakeNtDisabledOs284",
            (),
            {"name": "nt", "environ": {**fake_nt_env, "HARNESS_DISABLE_WSL_EXT4": "1"}, "__getattr__": lambda _self, attr: getattr(os, attr)},
        )()
        fake_posix_os = type(
            "_FakePosixOs284",
            (),
            {"name": "posix", "environ": dict(os.environ), "__getattr__": lambda _self, attr: getattr(os, attr)},
        )()
        fake_st_284 = {
            "run_root": "/tmp/agent-harness-mutmut/aaa284/full-1-deadbeef",
            "ext4_workdir": "/tmp/agent-harness-mutmut/aaa284/full-1-deadbeef/work",
            "ext4_plugin_dir": "/tmp/agent-harness-mutmut/aaa284/full-1-deadbeef/plugin",
            "ext4_venv": "/tmp/agent-harness-venv/env284",
            "work_root": str(s1root),
        }
        s1_counts = {"total": 4, "killed": 4, "timeout": 0, "survived": 0, "no_tests": 0}
        with patch.object(adapter, "ROOT", s1root), \
             patch.object(adapter, "os", fake_nt_os), \
             patch.object(adapter, "_should_use_wsl_ext4_staging", return_value=True), \
             patch.object(adapter, "_ensure_wsl_ext4_venv", return_value=(fake_st_284["ext4_venv"], "env284", None)), \
             patch.object(adapter, "_stage_workdir_to_wsl_ext4", return_value=(dict(fake_st_284), None)), \
             patch.object(adapter, "_retrieve_wsl_ext4_artifacts", return_value=(True, None)), \
             patch.object(adapter, "_cleanup_wsl_ext4_staging", return_value=None), \
             patch.object(adapter, "_wsl_run_bash", return_value=(0, "")):
            res_ext4 = adapter.run_mutation(s1_gate, _mock_run(s1root / "stats.json", s1_counts), {})
        with patch.object(adapter, "ROOT", s1root), \
             patch.object(adapter, "os", fake_nt_os), \
             patch.object(adapter, "_should_use_wsl_ext4_staging", return_value=True), \
             patch.object(adapter, "_ensure_wsl_ext4_venv", return_value=(None, None, "venv copy failed")):
            res_fb_mnt = adapter.run_mutation(s1_gate, _mock_run(s1root / "stats.json", s1_counts), {})
        with patch.object(adapter, "ROOT", s1root), \
             patch.object(adapter, "os", fake_nt_disabled_os):
            res_direct_mnt = adapter.run_mutation(s1_gate, _mock_run(s1root / "stats.json", s1_counts), {})
        with patch.object(adapter, "ROOT", s1root), \
             patch.object(adapter, "os", fake_posix_os):
            res_native = adapter.run_mutation(s1_gate, _mock_run(s1root / "stats.json", s1_counts), {})
        rows.append((
            "H284-01 run_mutation: staging 3모드(ext4 성공 · ext4 실패→mnt_c 폴백 · 직접 mnt_c · native) 및 fallback_reason 유지",
            res_ext4.get("staging") == "ext4" and "fallback_reason" not in res_ext4
            and res_fb_mnt.get("staging") == "mnt_c" and "venv copy failed" in str(res_fb_mnt.get("fallback_reason") or "")
            and res_direct_mnt.get("staging") == "mnt_c" and "fallback_reason" not in res_direct_mnt
            and res_native.get("staging") == "native" and "fallback_reason" not in res_native,
            f"ext4={res_ext4} fb={res_fb_mnt} direct={res_direct_mnt} native={res_native}",
        ))
    # H284-02: run_gates.main() 보고서(gate_report.json · reports/runs/*.json)와 콘솔/상세 요약 줄에 실행=<staging> 보존
    with tempfile.TemporaryDirectory(prefix="h284-rg-staging-") as s2tmp:
        s2root = Path(s2tmp)
        for gcmd in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                     ["config", "user.name", "t"]):
            subprocess.run(["git", *gcmd], cwd=s2root, check=True, capture_output=True)
        (s2root / "config").mkdir(parents=True, exist_ok=True)
        (s2root / "reports").mkdir(parents=True, exist_ok=True)
        (s2root / "config" / "gates.toml").write_text(
            '[harness]\nadapter = "python"\n\n'
            '[[gate]]\nid = "G6"\nname = "mutation"\nkind = "mutation"\n'
            'run = ["mutmut", "run"]\n'
            'stats = ["mutmut", "export-cicd-stats"]\n'
            'stats_file = "stats.json"\nmin_score = 0.5\n',
            encoding="utf-8",
            newline="\n",
        )
        subprocess.run(["git", "add", "-A"], cwd=s2root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=s2root, check=True, capture_output=True)
        mode_checks: dict[str, bool] = {}
        mode_details: dict[str, str] = {}
        saved_rg2 = (
            run_gates.ROOT, run_gates.GATES, run_gates.SLICES, run_gates.REPORT,
            run_gates.RUNS, run_gates.ADAPTER, run_gates.LAST_MUTATION,
            run_gates.LAST_MUTATION_STAGING, run_gates.LAST_G6_TIMEOUT_MUTANTS,
            run_gates.LAST_G6_TIMEOUT_MUTANTS_TOTAL, run_gates.LAST_G6_TIMEOUT_RECHECK,
            adapter.ROOT, sys.argv[:],
        )
        try:
            run_gates.ROOT = s2root
            run_gates.GATES = s2root / "config" / "gates.toml"
            run_gates.SLICES = s2root / "config" / "slices.toml"
            run_gates.REPORT = s2root / "reports" / "gate_report.json"
            run_gates.RUNS = s2root / "reports" / "runs"
            run_gates.ADAPTER = adapter
            adapter.ROOT = s2root
            for mode in ("ext4", "mnt_c", "native"):
                ret_payload: dict = {
                    "counts": {"total": 4, "killed": 4, "survived": 0, "timeout": 0, "no_tests": 0},
                    "staging": mode,
                }
                if mode == "mnt_c":
                    ret_payload["fallback_reason"] = "WSL ext4 스테이징 실패로 /mnt/c 폴백: test fallback"
                buf = io.StringIO()
                sys.argv = ["run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G6"]
                with patch.object(adapter, "run_mutation", return_value=ret_payload), \
                     patch.object(run_gates, "live_runs", None), \
                     patch.dict(os.environ, {"HARNESS_G6_LOCK_FILE": str(s2root / "g6.lock")}), \
                     patch("events.ROOT", s2root), \
                     patch("events.EVENTS", s2root / "reports" / "events.jsonl"), \
                     contextlib.redirect_stdout(buf):
                    rc_m = run_gates.main()
                out_m = buf.getvalue()
                rep_m = json.loads((s2root / "reports" / "gate_report.json").read_text(encoding="utf-8"))
                g6_rep = next((g for g in rep_m.get("gates", []) if g.get("id") == "G6"), {})
                run_files = sorted((s2root / "reports" / "runs").glob("*.json"), key=run_gates._run_file_sort_key)
                run_doc = json.loads(run_files[-1].read_text(encoding="utf-8")) if run_files else {}
                g6_run = next((g for g in run_doc.get("gates", []) if g.get("id") == "G6"), {})
                g6_console_line = next((ln for ln in out_m.splitlines() if ln.startswith("G6 ")), "")
                g6_detail_first = (g6_rep.get("detail") or "").splitlines()[0] if g6_rep.get("detail") else ""
                g6_rep_mut = g6_rep.get("mutation") if isinstance(g6_rep.get("mutation"), dict) else {}
                mode_checks[mode] = (
                    rc_m == 0
                    and g6_rep.get("staging") == mode
                    and g6_run.get("staging") == mode
                    and set(g6_rep_mut.keys()) == {"total", "killed", "survived", "timeout", "no_tests", "excluded"}
                    and all(type(v) is int for v in g6_rep_mut.values())
                    and g6_run.get("mutation") == g6_rep_mut
                    and f"실행={mode}" in g6_console_line
                    and f"실행={mode}" in g6_detail_first
                )
                mode_details[mode] = (
                    f"rc={rc_m} console={g6_console_line!r} rep_staging={g6_rep.get('staging')!r} "
                    f"run_staging={g6_run.get('staging')!r} rep_mut={g6_rep_mut}"
                )
        finally:
            (
                run_gates.ROOT, run_gates.GATES, run_gates.SLICES, run_gates.REPORT,
                run_gates.RUNS, run_gates.ADAPTER, run_gates.LAST_MUTATION,
                run_gates.LAST_MUTATION_STAGING, run_gates.LAST_G6_TIMEOUT_MUTANTS,
                run_gates.LAST_G6_TIMEOUT_MUTANTS_TOTAL, run_gates.LAST_G6_TIMEOUT_RECHECK,
                adapter.ROOT, sys.argv,
            ) = saved_rg2
        rows.append((
            "H284-02 run_gates.main(): staging 3모드(ext4·mnt_c·native)가 gate_report/runs 항목(staging) 및 G6 콘솔·상세 요약에 기록되고 mutation 은 정수 6필드 유지",
            all(mode_checks.values()) and len(mode_checks) == 3,
            str(mode_details),
        ))
    # H284-03: timeout > 0 재확인 미발동 경로 (a) — stdout 우선 재사용 + 50개 상한 + mutmut results 조회 + mutation 보존
    with tempfile.TemporaryDirectory(prefix="h284-to-norecheck-") as t1tmp:
        t1root = Path(t1tmp)
        t1_gate = {
            "id": "G6", "name": "mutation", "kind": "mutation",
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "stats.json",
            "min_score": 0.8,
        }
        # (a-1) stdout 에 55개 : timeout 줄이 이미 있으면 results 추가 호출 없이 정렬·50개 상한·total=55 기록
        all_55 = [f"pkg.mod.x_t{i:02d}__mutmut_1" for i in range(55)]
        stdout_55 = "\n".join(f"    {mid}: timeout" for mid in reversed(all_55)) + "\n"
        seen_55: list[str] = []

        def _fake_run_55(cmd):
            cs = " ".join(str(x) for x in cmd)
            seen_55.append(cs)
            if "export-cicd-stats" in cs:
                (t1root / "stats.json").write_text(
                    json.dumps({"total": 100, "killed": 40, "timeout": 55, "survived": 5, "no_tests": 0}),
                    encoding="utf-8",
                )
                return 0, ""
            return 0, stdout_55

        with patch.object(adapter, "ROOT", t1root), \
             patch.object(adapter, "_should_use_wsl_ext4_staging", return_value=False):
            res_55 = adapter.run_mutation(t1_gate, _fake_run_55, {})

        # (a-2) killed/denom >= min_score (재확인 미발동) + mutmut results 조회 → mutation 에 timeout_mutants 보존
        def _fake_run_nr(cmd):
            cs = " ".join(str(x) for x in cmd)
            if "export-cicd-stats" in cs:
                (t1root / "stats.json").write_text(
                    json.dumps({"total": 10, "killed": 8, "timeout": 2, "survived": 0, "no_tests": 0}),
                    encoding="utf-8",
                )
                return 0, ""
            if "results" in cs:
                return 0, "    pkg.mod.x_z__mutmut_2: timeout\n    pkg.mod.x_a__mutmut_1: timeout\n"
            return 0, ""

        with patch.object(adapter, "ROOT", t1root), \
             patch.object(adapter, "_should_use_wsl_ext4_staging", return_value=False), \
             patch.object(adapter, "recheck_timeout_mutants", wraps=adapter.recheck_timeout_mutants) as spy_rc, \
             patch.object(run_gates, "ROOT", t1root), \
             patch.object(run_gates, "ADAPTER", adapter), \
             patch.object(run_gates, "run", side_effect=_fake_run_nr):
            ok_nr, det_nr = run_gates.mutation_gate(t1_gate)
            entry_nr = run_gates.gate_result(t1_gate, ok_nr, 1.0, det_nr)
            rc_calls_nr = spy_rc.call_count
        mut_nr = entry_nr.get("mutation") if isinstance(entry_nr.get("mutation"), dict) else {}
        rows.append((
            "H284-03 timeout>0 재확인 미발동 경로: stdout 우선 재사용(50개 상한·total=55) 및 results 수집 ID 가 게이트 항목에 보존됨",
            res_55.get("timeout_mutants") == all_55[:50]
            and res_55.get("timeout_mutants_total") == 55
            and not any("results" in c for c in seen_55)
            and ok_nr
            and rc_calls_nr == 0
            and set(mut_nr.keys()) == {"total", "killed", "survived", "timeout", "no_tests", "excluded"}
            and all(type(v) is int for v in mut_nr.values())
            and entry_nr.get("timeout_mutants") == ["pkg.mod.x_a__mutmut_1", "pkg.mod.x_z__mutmut_2"]
            and entry_nr.get("timeout_mutants_total") == 2
            and "timeout_recheck" not in entry_nr
            and entry_nr.get("staging") in ("ext4", "mnt_c", "native")
            and run_gates.LAST_G6_TIMEOUT_MUTANTS == ["pkg.mod.x_a__mutmut_1", "pkg.mod.x_z__mutmut_2"]
            and run_gates.LAST_G6_TIMEOUT_MUTANTS_TOTAL == 2
            and run_gates.LAST_G6_TIMEOUT_RECHECK is None,
            f"res55=({len(res_55.get('timeout_mutants', []))},{res_55.get('timeout_mutants_total')}) entry={entry_nr} calls={rc_calls_nr}",
        ))
    # H284-04: timeout > 0 재확인 발동 경로 (b) — 3가지 outcome · seconds · 50개 상한 · gate_report/runs 보존
    with tempfile.TemporaryDirectory(prefix="h284-to-recheck-") as t2tmp:
        t2root = Path(t2tmp)
        for gcmd in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                     ["config", "user.name", "t"]):
            subprocess.run(["git", *gcmd], cwd=t2root, check=True, capture_output=True)
        (t2root / "config").mkdir(parents=True, exist_ok=True)
        (t2root / "reports").mkdir(parents=True, exist_ok=True)
        (t2root / "config" / "gates.toml").write_text(
            '[harness]\nadapter = "python"\n\n'
            '[[gate]]\nid = "G6"\nname = "mutation"\nkind = "mutation"\n'
            'run = ["mutmut", "run", "--max-children", "4"]\n'
            'stats = ["mutmut", "export-cicd-stats"]\n'
            'stats_file = "stats.json"\nmin_score = 0.8\n',
            encoding="utf-8",
            newline="\n",
        )
        t2script = t2root / "fake_mutmut_284.py"
        t2script.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "root = Path(__file__).resolve().parent\n"
            "sub = sys.argv[1] if len(sys.argv) > 1 else ''\n"
            "meta_p = root / 'mutants' / 'src' / 'pkg' / 'mod.py.meta'\n"
            "stats_p = root / 'stats.json'\n"
            "if sub == 'run' and '--max-children' in sys.argv and '1' in sys.argv:\n"
            "    m = json.loads(meta_p.read_text(encoding='utf-8'))\n"
            "    if 'pkg.mod.x_a__mutmut_1' in sys.argv:\n"
            "        m['exit_code_by_key']['pkg.mod.x_a__mutmut_1'] = 0\n"
            "    elif 'pkg.mod.x_b__mutmut_2' in sys.argv:\n"
            "        m['exit_code_by_key']['pkg.mod.x_b__mutmut_2'] = 1\n"
            "    elif 'pkg.mod.x_c__mutmut_3' in sys.argv:\n"
            "        m['exit_code_by_key']['pkg.mod.x_c__mutmut_3'] = 36\n"
            "    meta_p.write_text(json.dumps(m), encoding='utf-8')\n"
            "elif sub == 'run':\n"
            "    meta_p.parent.mkdir(parents=True, exist_ok=True)\n"
            "    meta_p.write_text(json.dumps({'exit_code_by_key': {\n"
            "        'pkg.mod.x_a__mutmut_1': 36,\n"
            "        'pkg.mod.x_b__mutmut_2': -24,\n"
            "        'pkg.mod.x_c__mutmut_3': 36,\n"
            "    }}), encoding='utf-8')\n"
            "elif sub == 'results':\n"
            "    m = json.loads(meta_p.read_text(encoding='utf-8'))\n"
            "    for k, v in sorted(m['exit_code_by_key'].items()):\n"
            "        if v in (36, -24):\n"
            "            print(f'    {k}: timeout')\n"
            "elif sub == 'export-cicd-stats':\n"
            "    m = json.loads(meta_p.read_text(encoding='utf-8'))['exit_code_by_key']\n"
            "    to_cnt = sum(1 for v in m.values() if v in (36, -24))\n"
            "    surv_cnt = sum(1 for v in m.values() if v == 0)\n"
            "    extra_kill = sum(1 for v in m.values() if v == 1)\n"
            "    stats_p.write_text(json.dumps({\n"
            "        'total': 10, 'killed': 7 + extra_kill, 'timeout': to_cnt, 'survived': surv_cnt, 'no_tests': 0,\n"
            "    }), encoding='utf-8')\n"
            "else:\n"
            "    sys.exit(2)\n",
            encoding="utf-8",
            newline="\n",
        )
        subprocess.run(["git", "add", "-A"], cwd=t2root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=t2root, check=True, capture_output=True)
        saved_rg3 = (
            run_gates.ROOT, run_gates.GATES, run_gates.SLICES, run_gates.REPORT,
            run_gates.RUNS, run_gates.ADAPTER, run_gates.LAST_MUTATION,
            run_gates.LAST_MUTATION_STAGING, run_gates.LAST_G6_TIMEOUT_MUTANTS,
            run_gates.LAST_G6_TIMEOUT_MUTANTS_TOTAL, run_gates.LAST_G6_TIMEOUT_RECHECK,
            adapter.ROOT, sys.argv[:],
        )
        try:
            run_gates.ROOT = t2root
            run_gates.GATES = t2root / "config" / "gates.toml"
            run_gates.SLICES = t2root / "config" / "slices.toml"
            run_gates.REPORT = t2root / "reports" / "gate_report.json"
            run_gates.RUNS = t2root / "reports" / "runs"
            run_gates.ADAPTER = adapter
            adapter.ROOT = t2root
            sys.argv = ["run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G6"]
            with patch.object(adapter, "_should_use_wsl_ext4_staging", return_value=False), \
                 patch.object(adapter, "_wrap_mutation_cmd", side_effect=lambda cmd, env, wr: [sys.executable, str(t2script), *cmd[1:]]), \
                 patch.object(run_gates, "resolve", side_effect=lambda cmd: cmd), \
                 patch.object(run_gates, "live_runs", None), \
                 patch.dict(os.environ, {"HARNESS_G6_LOCK_FILE": str(t2root / "g6.lock")}), \
                 patch("events.ROOT", t2root), \
                 patch("events.EVENTS", t2root / "reports" / "events.jsonl"), \
                 contextlib.redirect_stdout(io.StringIO()):
                rc_t2 = run_gates.main()
        finally:
            (
                run_gates.ROOT, run_gates.GATES, run_gates.SLICES, run_gates.REPORT,
                run_gates.RUNS, run_gates.ADAPTER, run_gates.LAST_MUTATION,
                run_gates.LAST_MUTATION_STAGING, run_gates.LAST_G6_TIMEOUT_MUTANTS,
                run_gates.LAST_G6_TIMEOUT_MUTANTS_TOTAL, run_gates.LAST_G6_TIMEOUT_RECHECK,
                adapter.ROOT, sys.argv,
            ) = saved_rg3
        rep_t2 = json.loads((t2root / "reports" / "gate_report.json").read_text(encoding="utf-8"))
        g6_t2 = next((g for g in rep_t2.get("gates", []) if g.get("id") == "G6"), {})
        run_files_t2 = sorted((t2root / "reports" / "runs").glob("*.json"), key=run_gates._run_file_sort_key)
        run_t2 = json.loads(run_files_t2[-1].read_text(encoding="utf-8")) if run_files_t2 else {}
        g6_run_t2 = next((g for g in run_t2.get("gates", []) if g.get("id") == "G6"), {})
        mut_t2 = g6_t2.get("mutation") if isinstance(g6_t2.get("mutation"), dict) else {}
        tr_t2 = g6_t2.get("timeout_recheck") if isinstance(g6_t2.get("timeout_recheck"), dict) else {}
        items_t2 = tr_t2.get("items") if isinstance(tr_t2.get("items"), list) else []
        want_outcomes = [
            ("pkg.mod.x_a__mutmut_1", "became_survived"),
            ("pkg.mod.x_b__mutmut_2", "became_killed"),
            ("pkg.mod.x_c__mutmut_3", "still_timeout"),
        ]
        # 55건 재확인 시 items 최대 50개 상한 검증
        cap_root = t2root / "cap55"
        cap_meta = cap_root / "mutants" / "src" / "pkg" / "mod.py.meta"
        cap_meta.parent.mkdir(parents=True, exist_ok=True)
        cap_ids = [f"pkg.mod.x_c{i:02d}__mutmut_1" for i in range(55)]
        cap_meta.write_text(json.dumps({"exit_code_by_key": {mid: 36 for mid in cap_ids}}), encoding="utf-8")

        def _fake_cap_run(cmd):
            cs = " ".join(str(x) for x in cmd)
            if "results" in cs:
                return 0, "\n".join(f"    {mid}: timeout" for mid in cap_ids) + "\n"
            if "export-cicd-stats" in cs:
                (cap_root / "stats.json").write_text(
                    json.dumps({"total": 55, "killed": 0, "timeout": 55, "survived": 0, "no_tests": 0}),
                    encoding="utf-8",
                )
                return 0, ""
            return 0, ""

        cap_gate = {
            "run": ["mutmut", "run", "--max-children", "4"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "stats.json",
            "min_score": 0.8,
        }
        with patch.object(adapter, "ROOT", cap_root), patch.object(adapter, "_ACTIVE_MUTATION_WORKDIR", cap_root):
            cap_res = adapter.recheck_timeout_mutants(cap_gate, _fake_cap_run, {})
        rows.append((
            "H284-04 timeout>0 재확인 발동 경로: timeout_mutants · timeout_recheck[items](3상태·seconds·50상한) gate_report/runs 보존",
            rc_t2 == 0
            and mut_t2 == g6_run_t2.get("mutation")
            and set(mut_t2.keys()) == {"total", "killed", "survived", "timeout", "no_tests", "excluded"}
            and all(type(v) is int for v in mut_t2.values())
            and g6_t2.get("staging") in ("ext4", "mnt_c", "native")
            and g6_run_t2.get("staging") == g6_t2.get("staging")
            and g6_t2.get("timeout_mutants") == [x[0] for x in want_outcomes]
            and g6_run_t2.get("timeout_mutants") == g6_t2.get("timeout_mutants")
            and g6_t2.get("timeout_mutants_total") == 3
            and g6_run_t2.get("timeout_mutants_total") == 3
            and g6_run_t2.get("timeout_recheck") == tr_t2
            and tr_t2.get("rechecked") == 3
            and tr_t2.get("still_timeout") == 1
            and tr_t2.get("became_survived") == 1
            and tr_t2.get("became_killed") == 1
            and [(it.get("id"), it.get("outcome")) for it in items_t2] == want_outcomes
            and all(isinstance(it.get("seconds"), float) and it["seconds"] >= 0.0 for it in items_t2)
            and isinstance(cap_res, dict)
            and cap_res.get("rechecked") == 55
            and len(cap_res.get("items", [])) == 50,
            f"rc={rc_t2} g6={g6_t2} cap_len={len(cap_res.get('items', [])) if isinstance(cap_res, dict) else cap_res}",
        ))
    # Windows에서 WSL로 복사하는 두 도구는 단독으로도 동작해야 한다.
    from adapters.python import mutmut_first_killer_plugin, per_test_mutmut

    modules = (adapter, per_test_mutmut, mutmut_first_killer_plugin)
    bodies = {}
    for module in modules:
        src = Path(module.__file__)
        tree = ast.parse(src.read_text(encoding="utf-8"), filename=str(src))
        funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_canon_base_nodeid"]
        if len(funcs) == 1:
            fn = funcs[0]
            if ast.get_docstring(fn) is not None:
                fn.body.pop(0)
            bodies[src.name] = ast.dump(fn)
    same = len(bodies) == 3 and len(set(bodies.values())) == 1
    canon_cases = (
        ("", ""),
        ("   \t\n  ", ""),
        ("tests/unit/test_a.py::test_ok", "tests/unit/test_a.py::test_ok"),
        ("  .\\tests\\unit\\test_a.py::TestCls::test_ok[param-1/2]  ", "tests/unit/test_a.py::TestCls::test_ok"),
        ("tests/sub/../unit/./test_a.py::test_p[a::b[0]]", "tests/unit/test_a.py::test_p"),
        ("::test_only[x]", "::test_only"),
        ("./tests\\unit\\test_mod.py", "tests/unit/test_mod.py"),
        ("tests/unit/test_mod.py[extra]", "tests/unit/test_mod.py"),
        ("[only_bracket]", ""),
    )
    mismatches = []
    for module in modules:
        for raw, want in canon_cases:
            got = module._canon_base_nodeid(raw)
            if got != want:
                mismatches.append((module.__name__, raw, want, got))
    rows.append(("H306-01 _canon_base_nodeid 세 사본의 본문과 대표 입력 결과가 같다",
                 same and not mismatches, f"same={same} files={list(bodies)} errors={mismatches}"))
    # H313-01: exit code 분류(34/37/2/None/bool) · 비정상 경과시간 · __init__ 정규화 · mutmut-stats 기준선 · LAST_MUTATION 계약 보존
    with tempfile.TemporaryDirectory(prefix="h313-01-") as h1tmp:
        h1root = Path(h1tmp)
        h1wd = h1root / "work"
        h1_meta = h1wd / "mutants" / "src" / "pkg" / "mod.py.meta"
        h1_meta.parent.mkdir(parents=True, exist_ok=True)
        h1_meta.write_text(json.dumps({
            "exit_code_by_key": {
                "pkg.__init__.fn__mutmut_1": 0,       # survived, dur 1.5
                "pkg.__init__.fn__mutmut_2": 1,       # killed, dur 2.0
                "pkg.fn__mutmut_3": 5,                # no_tests, dur 0.25
                "pkg.fn__mutmut_4": 34,               # other.skipped, dur 0.1
                "pkg.fn__mutmut_5": 37,               # other.type_check, dur 0.2
                "pkg.fn__mutmut_6": 2,                # other.interrupted, dur 0.3
                "pkg.fn__mutmut_7": 36,               # timeout, dur 3.0
                "pkg.fn__mutmut_8": 99,               # suspicious, dur 0.4
                "pkg.fn__mutmut_9": None,             # other.not_checked, dur 99.0 MUST be ignored!
                "pkg.fn__mutmut_10": True,            # corrupt exit (bool), dur 88.0 MUST be ignored!
                "pkg.fn__mutmut_11": 1,               # killed, invalid bool dur
                "pkg.fn__mutmut_12": 1,               # killed, invalid NaN dur
                "pkg.fn__mutmut_13": 1,               # killed, invalid negative dur
            },
            "durations_by_key": {
                "pkg.__init__.fn__mutmut_1": 1.5,
                "pkg.__init__.fn__mutmut_2": 2.0,
                "pkg.fn__mutmut_3": 0.25,
                "pkg.fn__mutmut_4": 0.1,
                "pkg.fn__mutmut_5": 0.2,
                "pkg.fn__mutmut_6": 0.3,
                "pkg.fn__mutmut_7": 3.0,
                "pkg.fn__mutmut_8": 0.4,
                "pkg.fn__mutmut_9": 99.0,
                "pkg.fn__mutmut_10": 88.0,
                "pkg.fn__mutmut_11": True,
                "pkg.fn__mutmut_12": float("nan"),
                "pkg.fn__mutmut_13": -1.5,
            },
        }, allow_nan=True), encoding="utf-8")
        (h1wd / "mutants" / "mutmut-stats.json").write_text(json.dumps({
            "duration_by_test": {
                "tests/test_a.py::test_slow": 4.2,
                "tests/test_a.py::test_fast": 0.5,
                "tests/test_a.py::test_bad_bool": True,
                "tests/test_a.py::test_bad_nan": float("nan"),
                "tests/test_a.py::test_bad_neg": -0.3,
            },
            "tests_by_mangled_function_name": {
                "pkg.fn": ["tests/test_a.py::test_slow", "tests/test_a.py::test_slow"],
                "pkg.__init__.fn": ["tests/test_a.py::test_slow", "tests/test_a.py::test_fast"],
            },
        }, allow_nan=True), encoding="utf-8")
        h1_gate = {
            "id": "G6",
            "name": "mutation",
            "kind": "mutation",
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "stats.json",
            "min_score": 0.5,
            "_mutation_workdir": str(h1wd),
        }
        h1_counts = {"total": 9, "killed": 4, "survived": 1, "timeout": 1, "no_tests": 1, "suspicious": 1}

        class _H1Adapter:
            def mutation_config_mismatch(self, _e):
                return ""

            def run_mutation(self, g, _r, _env):
                g["_mutation_workdir"] = str(h1wd)
                return {"counts": dict(h1_counts), "staging": "native", "focus_active": False}

            def collect_mutation_cost_diagnostics(self, g, **kw):
                return adapter.collect_mutation_cost_diagnostics(g, **kw)

        with patch.object(adapter, "ROOT", h1root), patch.object(run_gates, "ADAPTER", _H1Adapter()):
            h1_ok, h1_detail = run_gates.mutation_gate(dict(h1_gate))
        h1_diag = run_gates.LAST_G6_COST_DIAGNOSTICS
        h1_lm = run_gates.LAST_MUTATION
        h1_out = h1_diag.get("outcomes", {}) if isinstance(h1_diag, dict) else {}
        h1_other = h1_out.get("other", {}) if isinstance(h1_out, dict) else {}
        h1_json_ok = False
        try:
            json.dumps(h1_diag, ensure_ascii=False, allow_nan=False)
            h1_json_ok = True
        except Exception:
            h1_json_ok = False
        h1_first = h1_detail.splitlines()[0] if h1_detail else ""
        h1_tf = h1_diag.get("top_functions", []) if isinstance(h1_diag, dict) else []
        h1_tb = h1_diag.get("top_tests_by_baseline", []) if isinstance(h1_diag, dict) else []
        h1_good = (
            not h1_ok
            and h1_json_ok
            and isinstance(h1_lm, dict)
            and set(h1_lm.keys()) == {"total", "killed", "survived", "timeout", "no_tests", "excluded", "suspicious"}
            and h1_lm["suspicious"] == 1
            and "실행=native" in h1_first
            and not any(ln.strip().startswith("경고:") for ln in h1_detail.splitlines())
            and not run_gates._extract_warning_lines(h1_detail)
            and h1_diag.get("status") == "partial"
            and h1_diag.get("isolated") is True
            and h1_diag.get("corrupt_exit_count") == 1
            and h1_diag.get("missing_duration_count") == 3
            and h1_diag.get("worker_elapsed_total_s") == 7.75
            and h1_out.get("survived") == 1
            and h1_out.get("killed_unknown") == 4
            and h1_out.get("killed_old") == 0
            and h1_out.get("killed_new") == 0
            and h1_out.get("no_tests") == 1
            and h1_out.get("timeout") == 1
            and h1_out.get("suspicious") == 1
            and h1_other == {"not_checked": 1, "skipped": 1, "type_check": 1, "interrupted": 1}
            and len(h1_tf) == 1
            and h1_tf[0]["function"] == "pkg.fn"
            and h1_tf[0]["worker_elapsed_s"] == 7.75
            and len(h1_tb) == 2
            and h1_tb[0] == {"test": "tests/test_a.py::test_slow", "baseline_s": 4.2, "associated_mutants": 13}
            and h1_tb[1] == {"test": "tests/test_a.py::test_fast", "baseline_s": 0.5, "associated_mutants": 13}
        )
        rows.append((
            "H313-01 exit code(34/37/2/None/bool)·비정상 duration·__init__ 정규화·stats 기준선·LAST_MUTATION 보존",
            h1_good,
            f"diag={h1_diag} lm={h1_lm} first={h1_first!r}",
        ))
    # H313-02: focus_active=True(new-only 슬라이스 포함, order_enabled=False) vs False vs file-level collect FK -> killed_unknown
    with tempfile.TemporaryDirectory(prefix="h313-02-") as h2tmp:
        h2root = Path(h2tmp)
        h2wd = h2root / "work"
        h2_meta = h2wd / "mutants" / "src" / "pkg" / "m.py.meta"
        h2_meta.parent.mkdir(parents=True, exist_ok=True)
        h2_meta.write_text(json.dumps({
            "exit_code_by_key": {
                "pkg.m.f__mutmut_1": 1,   # old
                "pkg.m.f__mutmut_2": 1,   # new
                "pkg.m.f__mutmut_3": 3,   # collect file-level ambiguous -> killed_unknown
                "pkg.m.f__mutmut_4": -11, # missing FK -> killed_unknown
                "pkg.m.f__mutmut_5": -9,  # non-bool is_new -> killed_unknown
            },
            "durations_by_key": {f"pkg.m.f__mutmut_{i}": 0.1 for i in range(1, 6)},
        }), encoding="utf-8")
        (h2wd / "mutants" / "mutmut-stats.json").write_text(
            json.dumps({"duration_by_test": {}, "tests_by_mangled_function_name": {}}),
            encoding="utf-8",
        )
        (h2wd / "mutants" / "first_killer.jsonl").write_text("\n".join([
            json.dumps({"mutant": "pkg.m.f__mutmut_1", "nodeid": "tests/t.py::test_old", "is_new": False, "when": "call"}),
            json.dumps({"mutant": "pkg.m.f__mutmut_2", "nodeid": "tests/t.py::test_new", "is_new": True, "when": "call"}),
            json.dumps({"mutant": "pkg.m.f__mutmut_3", "nodeid": "tests/t.py", "is_new": False, "when": "collect"}),
            json.dumps({"mutant": "pkg.m.f__mutmut_5", "nodeid": "tests/t.py::test_x", "is_new": 1, "when": "call"}),
        ]) + "\n", encoding="utf-8")
        # Also verify run_mutation sets focus_active=True on new-only slice (where order_enabled=False)
        h2_new_root = h2root / "newonly"
        (h2_new_root / "tests").mkdir(parents=True, exist_ok=True)
        (h2_new_root / "tests" / "test_new_only.py").write_text("def test_n(): assert True\n", encoding="utf-8")
        h2_rm_gate = {
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "stats.json",
            "per_test_focus_new_tests": ["tests/test_new_only.py::test_n"],
        }
        with patch.object(adapter, "ROOT", h2_new_root), patch.object(adapter, "_ACTIVE_MUTATION_WORKDIR", None):
            h2_rm_res = adapter.run_mutation(
                dict(h2_rm_gate),
                _mock_run(h2_new_root / "stats.json", {"total": 1, "killed": 1, "survived": 0, "timeout": 0, "no_tests": 0}),
                {},
            )
        h2_d_on = adapter.collect_mutation_cost_diagnostics(
            {"_mutation_workdir": str(h2wd)},
            focus_active=True,
        )
        h2_d_off = adapter.collect_mutation_cost_diagnostics(
            {"_mutation_workdir": str(h2wd)},
            focus_active=False,
        )
        ho_on = h2_d_on.get("outcomes", {})
        ho_off = h2_d_off.get("outcomes", {})
        h2_good = (
            h2_rm_res.get("focus_active") is True
            and h2_d_on.get("status") == "ok"
            and ho_on.get("focus_active") is True
            and ho_on.get("killed_old") == 1
            and ho_on.get("killed_new") == 1
            and ho_on.get("killed_unknown") == 3
            and ho_off.get("focus_active") is False
            and ho_off.get("killed_old") == 0
            and ho_off.get("killed_new") == 0
            and ho_off.get("killed_unknown") == 5
        )
        rows.append((
            "H313-02 focus_active(신규 전용 포함)·비활성·collect 파일 수준 FK → killed_unknown",
            h2_good,
            f"rm_fa={h2_rm_res.get('focus_active')} on={ho_on} off={ho_off}",
        ))
    # H313-03: 오류 격리(손상 stats · .meta 없음 · 훅 예외 · NaN 반환) — 판정/LAST_MUTATION 보존
    with tempfile.TemporaryDirectory(prefix="h313-03-") as h3tmp:
        h3root = Path(h3tmp)
        h3_cs = h3root / "corrupt_stats"
        (h3_cs / "mutants").mkdir(parents=True, exist_ok=True)
        (h3_cs / "mutants" / "a.py.meta").write_text(
            json.dumps({"exit_code_by_key": {"a.f__mutmut_1": 1}, "durations_by_key": {"a.f__mutmut_1": 0.5}}),
            encoding="utf-8",
        )
        (h3_cs / "mutants" / "mutmut-stats.json").write_text("{corrupt", encoding="utf-8")
        h3_d_cs = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h3_cs)})

        h3_nometa = h3root / "nometa"
        (h3_nometa / "mutants").mkdir(parents=True, exist_ok=True)
        h3_d_nm = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h3_nometa)})

        h3_gate = {"id": "G6", "name": "mutation", "kind": "mutation", "min_score": 0.5}

        class _H3BoomAdapter:
            def mutation_config_mismatch(self, _e):
                return ""

            def run_mutation(self, _g, _r, _env):
                return {"counts": {"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0}}

            def collect_mutation_cost_diagnostics(self, _g, **_kw):
                raise RuntimeError("diag boom")

        class _H3NanAdapter(_H3BoomAdapter):
            def collect_mutation_cost_diagnostics(self, _g, **_kw):
                return {"schema": 1, "status": "ok", "bad": float("nan"), "summary_line": "비용 진단(bad): x"}

        with patch.object(run_gates, "ADAPTER", _H3BoomAdapter()):
            h3_ok_boom, h3_det_boom = run_gates.mutation_gate(dict(h3_gate))
            h3_diag_boom = run_gates.LAST_G6_COST_DIAGNOSTICS
            h3_lm_boom = run_gates.LAST_MUTATION
        with patch.object(run_gates, "ADAPTER", _H3NanAdapter()):
            h3_ok_nan, _h3_det_nan = run_gates.mutation_gate(dict(h3_gate))
            h3_diag_nan = run_gates.LAST_G6_COST_DIAGNOSTICS
            h3_lm_nan = run_gates.LAST_MUTATION
        h3_json_ok = True
        for obj in (h3_d_cs, h3_d_nm, h3_diag_boom, h3_diag_nan):
            try:
                json.dumps(obj, ensure_ascii=False, allow_nan=False)
            except Exception:
                h3_json_ok = False
        h3_good = (
            h3_json_ok
            and h3_d_cs.get("status") == "partial"
            and h3_d_cs.get("stats_status") == "unmeasured"
            and h3_d_cs.get("top_tests_by_baseline") == []
            and h3_d_nm.get("status") == "unmeasured"
            and str(h3_d_nm.get("summary_line", "")).startswith("비용 진단:")
            and h3_ok_boom is True
            and h3_lm_boom == {"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0, "excluded": 0}
            and h3_diag_boom.get("status") == "unmeasured"
            and "비용 진단: 미측정" in h3_det_boom
            and h3_ok_nan is True
            and h3_lm_nan == {"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0, "excluded": 0}
            and h3_diag_nan.get("status") == "unmeasured"
        )
        rows.append((
            "H313-03 오류 격리(손상 stats·.meta 없음·훅 예외·NaN 반환) 시 판정/집계 보존 및 JSON 안전성",
            h3_good,
            f"cs={h3_d_cs.get('status')}/{h3_d_cs.get('stats_status')} nm={h3_d_nm.get('status')} boom={h3_diag_boom} nan={h3_diag_nan}",
        ))
    # H313-04: reused>0 캐시 기준 표기 · timeout_before/after_recheck · items.seconds 미합산
    with tempfile.TemporaryDirectory(prefix="h313-04-") as h4tmp:
        h4root = Path(h4tmp)
        h4wd = h4root / "work"
        (h4wd / "mutants").mkdir(parents=True, exist_ok=True)
        (h4wd / "mutants" / "m.py.meta").write_text(json.dumps({
            "exit_code_by_key": {"m.f__mutmut_1": 36, "m.f__mutmut_2": 1, "m.f__mutmut_3": 0, "m.f__mutmut_4": 1},
            "durations_by_key": {"m.f__mutmut_1": 1.0, "m.f__mutmut_2": 0.5, "m.f__mutmut_3": 0.2, "m.f__mutmut_4": 0.3},
        }), encoding="utf-8")
        (h4wd / "mutants" / "mutmut-stats.json").write_text(
            json.dumps({"duration_by_test": {}, "tests_by_mangled_function_name": {}}),
            encoding="utf-8",
        )

        class _H4Adapter:
            def mutation_config_mismatch(self, _e):
                return ""

            def run_mutation(self, g, _r, _env):
                g["_mutation_workdir"] = str(h4wd)
                return {
                    "counts": {"total": 4, "killed": 1, "timeout": 3, "survived": 0, "no_tests": 0},
                    "timeout_mutants": ["m.f__mutmut_1"],
                    "timeout_mutants_total": 1,  # intentionally differs from counts["timeout"] == 3
                    "incremental": {"reused": 2, "rerun": 2},
                }

            def recheck_timeout_mutants(self, _g, _r, _env):
                return {
                    "counts": {"total": 4, "killed": 2, "timeout": 1, "survived": 1, "no_tests": 0},
                    "rechecked": 3,
                    "still_timeout": 1,
                    "became_survived": 1,
                    "became_killed": 1,
                    "items": [{"id": "m.f__mutmut_1", "outcome": "still_timeout", "seconds": 12.5}],
                }

            def collect_mutation_cost_diagnostics(self, g, **kw):
                return adapter.collect_mutation_cost_diagnostics(g, **kw)

        h4_gate = {"id": "G6", "name": "mutation", "kind": "mutation", "min_score": 0.7}
        with patch.object(run_gates, "ADAPTER", _H4Adapter()):
            h4_ok, _h4_det = run_gates.mutation_gate(dict(h4_gate))
            h4_diag = run_gates.LAST_G6_COST_DIAGNOSTICS
        h4_good = (
            h4_ok is True
            and h4_diag.get("reused_mutants") == 2
            and h4_diag.get("includes_reused_cache") is True
            and h4_diag.get("time_basis") == "final_meta_worker_elapsed_seconds_including_cache"
            and "캐시 포함" in str(h4_diag.get("summary_line", ""))
            and h4_diag.get("recheck_applied") is True
            and h4_diag.get("timeout_before_recheck") == 3
            and h4_diag.get("timeout_after_recheck") == 1
            and h4_diag.get("worker_elapsed_total_s") == 2.0
            and "incremental" not in h4_diag
            and "timeout_recheck" not in h4_diag
        )
        rows.append((
            "H313-04 reused>0 캐시 포함 표기·재확인 전후 timeout_v 기준·items.seconds 미합산",
            h4_good,
            f"ok={h4_ok} diag={h4_diag}",
        ))
    # H313-05: gate_report.json 형제 키 · 비변이 게이트 미부착/초기화 · 콘솔 출력(F05) · 입장 실패 시 기록(F06) · 비격리 partial(F02)
    with tempfile.TemporaryDirectory(prefix="h313-05-") as h5tmp:
        h5root = Path(h5tmp)
        for gcmd in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
            subprocess.run(["git", *gcmd], cwd=h5root, check=True, capture_output=True)
        (h5root / "config").mkdir(parents=True, exist_ok=True)
        (h5root / "reports").mkdir(parents=True, exist_ok=True)
        (h5root / "tests").mkdir(parents=True, exist_ok=True)
        (h5root / "tests" / "test_sample.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
        (h5root / "mutants").mkdir(parents=True, exist_ok=True)
        (h5root / "mutants" / "s.py.meta").write_text(json.dumps({
            "exit_code_by_key": {"s.f__mutmut_1": 1},
            "durations_by_key": {"s.f__mutmut_1": 0.4},
        }), encoding="utf-8")
        (h5root / "mutants" / "mutmut-stats.json").write_text(json.dumps({
            "duration_by_test": {"tests/test_sample.py::test_ok": 0.1},
            "tests_by_mangled_function_name": {"s.f": ["tests/test_sample.py::test_ok"]},
        }), encoding="utf-8")
        (h5root / "config" / "gates.toml").write_text(
            '[harness]\nadapter = "python"\n\n'
            '[[gate]]\nid = "G6"\nname = "mutation"\nkind = "mutation"\n'
            'run = ["mutmut", "run"]\nstats = ["mutmut", "export-cicd-stats"]\n'
            'stats_file = "stats.json"\nmin_score = 0.5\n\n'
            '[[gate]]\nid = "G9"\nname = "post"\ncmd = ["python", "-c", "print(1)"]\n',
            encoding="utf-8",
            newline="\n",
        )
        subprocess.run(["git", "add", "-A"], cwd=h5root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=h5root, check=True, capture_output=True)
        h5_saved = (
            run_gates.ROOT, run_gates.GATES, run_gates.SLICES, run_gates.REPORT,
            run_gates.RUNS, run_gates.ADAPTER, run_gates.LAST_MUTATION,
            run_gates.LAST_G6_COST_DIAGNOSTICS, adapter.ROOT, sys.argv[:],
        )
        def _h5_write_artifacts():
            (h5root / "mutants").mkdir(parents=True, exist_ok=True)
            (h5root / "mutants" / "s.py.meta").write_text(json.dumps({
                "exit_code_by_key": {"s.f__mutmut_1": 1},
                "durations_by_key": {"s.f__mutmut_1": 0.4},
            }), encoding="utf-8")
            (h5root / "mutants" / "mutmut-stats.json").write_text(json.dumps({
                "duration_by_test": {"tests/test_sample.py::test_ok": 0.1},
                "tests_by_mangled_function_name": {"s.f": ["tests/test_sample.py::test_ok"]},
            }), encoding="utf-8")

        def _h5_mock_run(cmd):
            if "export-cicd-stats" in " ".join(str(x) for x in cmd):
                (h5root / "stats.json").write_text(
                    json.dumps({"total": 1, "killed": 1, "survived": 0, "timeout": 0, "no_tests": 0}),
                    encoding="utf-8",
                )
            else:
                _h5_write_artifacts()
            return 0, ""

        h5_buf = io.StringIO()
        try:
            run_gates.ROOT = h5root
            run_gates.GATES = h5root / "config" / "gates.toml"
            run_gates.SLICES = h5root / "config" / "slices.toml"
            run_gates.REPORT = h5root / "reports" / "gate_report.json"
            run_gates.RUNS = h5root / "reports" / "runs"
            run_gates.ADAPTER = adapter
            adapter.ROOT = h5root
            sys.argv = ["run_gates.py", "--base", "HEAD", "--role", "implementer"]
            with patch.object(run_gates, "run", side_effect=_h5_mock_run), \
                    patch.object(adapter, "_ACTIVE_MUTATION_WORKDIR", None), \
                    contextlib.redirect_stdout(h5_buf):
                h5_rc = run_gates.main()
            h5_rep = json.loads(run_gates.REPORT.read_text(encoding="utf-8"))
        finally:
            (
                run_gates.ROOT, run_gates.GATES, run_gates.SLICES, run_gates.REPORT,
                run_gates.RUNS, run_gates.ADAPTER, run_gates.LAST_MUTATION,
                run_gates.LAST_G6_COST_DIAGNOSTICS, adapter.ROOT, sys.argv[:],
            ) = h5_saved
        h5_stdout = h5_buf.getvalue()
        h5_g6 = next((g for g in h5_rep.get("gates", []) if g.get("id") == "G6"), {})
        h5_g9 = next((g for g in h5_rep.get("gates", []) if g.get("id") == "G9"), {})
        h5_cd = h5_g6.get("cost_diagnostics")
        # F06: zero_pair_missing early admission fail still records cost_diagnostics
        _h5_write_artifacts()
        h5_adm_gate = {
            "id": "G6",
            "name": "mutation",
            "kind": "mutation",
            "min_score": 0.5,
            "per_test_enabled": True,
            "per_test_explicit": False,
            "_g6_admission_enabled": True,
            "_g6_admission_base": "HEAD",
            "_g6_admission_source": "explicit:HEAD",
            "_mutation_workdir": str(h5root),
        }

        class _H5AdmAdapter:
            def mutation_config_mismatch(self, _e):
                return ""

            def run_mutation(self, g, _r, _env):
                g["_mutation_workdir"] = str(h5root)
                return {"counts": {"total": 1, "killed": 1, "survived": 0, "timeout": 0, "no_tests": 0}}

            def run_per_test_mutation(self, _g, _r, _env):
                raise AssertionError("should fail before per_test")

            def associated_tests_for_mutation(self, _g):
                return set()

            def collect_mutation_cost_diagnostics(self, g, **kw):
                return adapter.collect_mutation_cost_diagnostics(g, **kw)

        with patch.object(run_gates, "ADAPTER", _H5AdmAdapter()), \
                patch.object(run_gates, "check_admission", return_value=(0, {"new_tests": [{"test": "tests/t.py::test_new", "basis": None}]}, "")):
            h5_adm_ok, h5_adm_det = run_gates._mutation_gate_body(
                dict(h5_adm_gate),
                lambda m: m,
                "",
                _H5AdmAdapter().run_per_test_mutation,
                {"new_tests": [{"test": "tests/t.py::test_new", "basis": None}]},
                [{"test": "tests/t.py::test_new", "basis": None}],
                [],
                None,
            )
            h5_adm_diag = run_gates.LAST_G6_COST_DIAGNOSTICS
        h5_good = (
            h5_rc == 0
            and isinstance(h5_cd, dict)
            and h5_cd.get("isolated") is False
            and h5_cd.get("status") == "partial"
            and "cost_diagnostics" not in h5_g9
            and "  비용 진단(" in h5_stdout
            and "경고:" not in h5_stdout
            and h5_adm_ok is False
            and isinstance(h5_adm_diag, dict)
            and h5_adm_diag.get("status") == "ok"
            and "비용 진단(" in h5_adm_det
        )
        rows.append((
            "H313-05 gate_report 형제 키·비변이 미부착·콘솔 출력(F05)·입장 실패 기록(F06)·비격리 partial(F02)",
            h5_good,
            f"rc={h5_rc} cd={h5_cd} g9_keys={list(h5_g9)} stdout={h5_stdout!r} adm_ok={h5_adm_ok} adm_diag={h5_adm_diag}",
        ))
    # H313-06: r1 F01-F03 regressions (lone surrogate UTF-8 safety, strict .meta exit_code_by_key/durations_by_key, partial mutmut-stats.json)
    with tempfile.TemporaryDirectory(prefix="h313-06-") as h6tmp:
        h6root = Path(h6tmp)
        h6mut = h6root / "mutants"
        h6mut.mkdir(parents=True)
        # F01: lone surrogate in mutmut-stats.json test ID -> unmeasured, UTF-8 safe report
        (h6mut / "a.meta").write_text(
            json.dumps({"exit_code_by_key": {"a.f__mutmut_1": 1}, "durations_by_key": {"a.f__mutmut_1": 0.5}}),
            encoding="utf-8",
        )
        (h6mut / "mutmut-stats.json").write_text(
            '{"duration_by_test": {"t.py::bad_\\ud800": 0.2}, "tests_by_mangled_function_name": {"a.f": ["t.py::bad_\\ud800"]}}',
            encoding="utf-8",
        )
        f01_direct = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6root)})
        f01_direct_bytes = json.dumps(f01_direct, ensure_ascii=False, allow_nan=False).encode("utf-8")

        class _F01CoreAdapter:
            def mutation_config_mismatch(self, _e):
                return ""

            def run_mutation(self, g, _r, _env):
                g["_mutation_workdir"] = str(h6root)
                return {"counts": {"total": 1, "killed": 1, "survived": 0, "timeout": 0, "no_tests": 0}}

            def collect_mutation_cost_diagnostics(self, _g, **_kw):
                return {"schema": 1, "status": "ok", "summary_line": "x\ud800"}

        h6_gate = {"id": "G6", "name": "mutation", "kind": "mutation", "min_score": 0.5}
        with patch.object(run_gates, "ADAPTER", _F01CoreAdapter()):
            f01_ok, f01_det = run_gates.mutation_gate(dict(h6_gate))
            f01_entry = run_gates.gate_result(dict(h6_gate), f01_ok, 0.1, f01_det)
            f01_entry_bytes = json.dumps(f01_entry, ensure_ascii=False, allow_nan=False).encode("utf-8")
            f01_lm = dict(run_gates.LAST_MUTATION or {})

        # F02: missing/null exit_code_by_key rejected as corrupt; non-dict durations_by_key -> partial
        h6_miss = h6root / "miss"
        (h6_miss / "mutants").mkdir(parents=True)
        (h6_miss / "mutants" / "m.meta").write_text(json.dumps({"durations_by_key": {}}), encoding="utf-8")
        f02_miss = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6_miss)})

        h6_null = h6root / "null_exit"
        (h6_null / "mutants").mkdir(parents=True)
        (h6_null / "mutants" / "m.meta").write_text(json.dumps({"exit_code_by_key": None}), encoding="utf-8")
        f02_null = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6_null)})

        h6_mix = h6root / "mix"
        (h6_mix / "mutants").mkdir(parents=True)
        (h6_mix / "mutants" / "ok.meta").write_text(
            json.dumps({"exit_code_by_key": {"m.f__mutmut_1": 1}, "durations_by_key": {"m.f__mutmut_1": 1.0}}),
            encoding="utf-8",
        )
        (h6_mix / "mutants" / "bad.meta").write_text(json.dumps({"exit_code_by_key": None}), encoding="utf-8")
        (h6_mix / "mutants" / "mutmut-stats.json").write_text(
            json.dumps({"duration_by_test": {"t.py::t1": 0.1}, "tests_by_mangled_function_name": {"m.f": ["t.py::t1"]}}),
            encoding="utf-8",
        )
        f02_mix = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6_mix)})

        h6_baddur = h6root / "baddur"
        (h6_baddur / "mutants").mkdir(parents=True)
        (h6_baddur / "mutants" / "ok.meta").write_text(
            json.dumps({"exit_code_by_key": {"m.f__mutmut_1": 1}, "durations_by_key": []}),
            encoding="utf-8",
        )
        (h6_baddur / "mutants" / "mutmut-stats.json").write_text(
            json.dumps({"duration_by_test": {"t.py::t1": 0.1}, "tests_by_mangled_function_name": {"m.f": ["t.py::t1"]}}),
            encoding="utf-8",
        )
        f02_baddur = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6_baddur)})

        # F03: partial mutmut-stats.json (only duration_by_test OR only tests_by_mangled_function_name)
        h6_donly = h6root / "donly"
        (h6_donly / "mutants").mkdir(parents=True)
        (h6_donly / "mutants" / "ok.meta").write_text(
            json.dumps({"exit_code_by_key": {"m.f__mutmut_1": 1}, "durations_by_key": {"m.f__mutmut_1": 1.0}}),
            encoding="utf-8",
        )
        (h6_donly / "mutants" / "mutmut-stats.json").write_text(
            json.dumps({"duration_by_test": {"t.py::t1": 0.25}}),
            encoding="utf-8",
        )
        f03_donly = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6_donly)})

        h6_aonly = h6root / "aonly"
        (h6_aonly / "mutants").mkdir(parents=True)
        (h6_aonly / "mutants" / "ok.meta").write_text(
            json.dumps({"exit_code_by_key": {"m.f__mutmut_1": 1}, "durations_by_key": {"m.f__mutmut_1": 1.0}}),
            encoding="utf-8",
        )
        (h6_aonly / "mutants" / "mutmut-stats.json").write_text(
            json.dumps({"tests_by_mangled_function_name": {"m.f": ["t.py::t1"]}}),
            encoding="utf-8",
        )
        f03_aonly = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6_aonly)})

        # r2 F02 root-cause regressions: explicit null vs absent keys + missing_duration_count -> partial
        h6_dnull = h6root / "dnull"
        (h6_dnull / "mutants").mkdir(parents=True)
        (h6_dnull / "mutants" / "ok.meta").write_text(
            json.dumps({"exit_code_by_key": {"m.f__mutmut_1": 1}, "durations_by_key": None}),
            encoding="utf-8",
        )
        (h6_dnull / "mutants" / "mutmut-stats.json").write_text(
            json.dumps({"duration_by_test": {"t.py::t1": 0.1}, "tests_by_mangled_function_name": {"m.f": ["t.py::t1"]}}),
            encoding="utf-8",
        )
        f02_dnull = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6_dnull)})

        h6_domit = h6root / "domit"
        (h6_domit / "mutants").mkdir(parents=True)
        (h6_domit / "mutants" / "ok.meta").write_text(
            json.dumps({"exit_code_by_key": {"m.f__mutmut_1": 1}}),
            encoding="utf-8",
        )
        (h6_domit / "mutants" / "mutmut-stats.json").write_text(
            json.dumps({"duration_by_test": {"t.py::t1": 0.1}, "tests_by_mangled_function_name": {"m.f": ["t.py::t1"]}}),
            encoding="utf-8",
        )
        f02_domit = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6_domit)})

        h6_sdnull = h6root / "sdnull"
        (h6_sdnull / "mutants").mkdir(parents=True)
        (h6_sdnull / "mutants" / "ok.meta").write_text(
            json.dumps({"exit_code_by_key": {"m.f__mutmut_1": 1}, "durations_by_key": {"m.f__mutmut_1": 1.0}}),
            encoding="utf-8",
        )
        (h6_sdnull / "mutants" / "mutmut-stats.json").write_text(
            json.dumps({"duration_by_test": None, "tests_by_mangled_function_name": {"m.f": ["t.py::t1"]}}),
            encoding="utf-8",
        )
        f03_sdnull = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6_sdnull)})

        h6_sanull = h6root / "sanull"
        (h6_sanull / "mutants").mkdir(parents=True)
        (h6_sanull / "mutants" / "ok.meta").write_text(
            json.dumps({"exit_code_by_key": {"m.f__mutmut_1": 1}, "durations_by_key": {"m.f__mutmut_1": 1.0}}),
            encoding="utf-8",
        )
        (h6_sanull / "mutants" / "mutmut-stats.json").write_text(
            json.dumps({"duration_by_test": {"t.py::t1": 0.2}, "tests_by_mangled_function_name": None}),
            encoding="utf-8",
        )
        f03_sanull = adapter.collect_mutation_cost_diagnostics({"_mutation_workdir": str(h6_sanull)})

        h6_good = (
            f01_direct.get("status") == "unmeasured"
            and bool(f01_direct_bytes)
            and f01_ok is True
            and f01_lm.get("killed") == 1
            and f01_entry.get("cost_diagnostics", {}).get("status") == "unmeasured"
            and bool(f01_entry_bytes)
            and f02_miss.get("status") == "unmeasured"
            and f02_null.get("status") == "unmeasured"
            and f02_mix.get("status") == "partial"
            and f02_mix.get("meta_files") == 1
            and f02_baddur.get("status") == "partial"
            and f02_dnull.get("status") == "partial"
            and "부분" in str(f02_dnull.get("summary_line", ""))
            and f02_domit.get("missing_duration_count") == 1
            and f02_domit.get("status") == "partial"
            and f03_donly.get("stats_status") == "partial"
            and f03_donly.get("status") == "partial"
            and f03_donly.get("top_tests_by_baseline") == [{"test": "t.py::t1", "baseline_s": 0.25, "associated_mutants": None}]
            and f03_donly.get("top_tests_by_assoc") == []
            and f03_aonly.get("stats_status") == "partial"
            and f03_aonly.get("status") == "partial"
            and f03_aonly.get("top_tests_by_baseline") == []
            and f03_aonly.get("top_tests_by_assoc") == [{"test": "t.py::t1", "baseline_s": None, "associated_mutants": 1}]
            and f03_sdnull.get("stats_status") == "unmeasured"
            and f03_sdnull.get("status") == "partial"
            and f03_sanull.get("stats_status") == "unmeasured"
            and f03_sanull.get("status") == "partial"
        )
        rows.append((
            "H313-06 r1/r2 F01-F03 UTF-8 서로게이트 안전성·엄격 .meta/stats null vs 누락 구분·missing_duration partial",
            h6_good,
            f"f01={f01_direct.get('status')}/{f01_entry.get('cost_diagnostics', {}).get('status')} "
            f"f02={f02_miss.get('status')}/{f02_null.get('status')}/{f02_mix.get('status')}:{f02_mix.get('meta_files')}/{f02_baddur.get('status')}/dnull={f02_dnull.get('status')}/domit={f02_domit.get('status')}:{f02_domit.get('missing_duration_count')} "
            f"f03d={f03_donly.get('stats_status')}/{f03_donly.get('top_tests_by_baseline')}/{f03_donly.get('top_tests_by_assoc')} "
            f"f03a={f03_aonly.get('stats_status')}/{f03_aonly.get('top_tests_by_baseline')}/{f03_aonly.get('top_tests_by_assoc')} "
            f"sdnull={f03_sdnull.get('stats_status')}/{f03_sdnull.get('status')} sanull={f03_sanull.get('stats_status')}/{f03_sanull.get('status')}",
        ))
    # H314-01: mutmut_first_killer_plugin 수집당 fk_focus 1회 로드 · 단일 stat 캐시 · 수집 간 갱신 · collect 의미 유지
    from adapters.python import mutmut_first_killer_plugin as fk_plug
    with tempfile.TemporaryDirectory(prefix="h314-fk-") as fktmp:
        fk_dir = Path(fktmp)
        fk_out = fk_dir / "fk.jsonl"
        fk_focus = fk_dir / "focus.json"
        new_names = [f"tests/test_a.py::test_new_{i}" for i in range(25)]
        old_names = [f"tests/test_a.py::test_old_{i}" for i in range(25)]
        fk_focus.write_text(
            json.dumps({
                "new_tests": new_names,
                "old_test_files": ["tests/test_old_mix.py"],
                "new_only_files": ["tests/test_new_only.py"],
            }),
            encoding="utf-8",
            newline="\n",
        )

        class _FkItem:
            def __init__(self, nid: str):
                self.nodeid = nid

        def _make_items() -> list[_FkItem]:
            out: list[_FkItem] = []
            for i in range(25):
                n_nid = f"tests/test_a.py::test_new_{i}[p1]" if i == 0 else new_names[i]
                out.append(_FkItem(n_nid))
                out.append(_FkItem(old_names[i]))
            return out

        env_keys = ("HARNESS_FK_OUT", "HARNESS_FK_FOCUS", "MUTANT_UNDER_TEST", "HARNESS_FK_ORDER")
        old_env = {k: os.environ.get(k) for k in env_keys}
        fk_plug._reset_state()
        try:
            os.environ["HARNESS_FK_OUT"] = str(fk_out)
            os.environ["HARNESS_FK_FOCUS"] = str(fk_focus)
            os.environ["MUTANT_UNDER_TEST"] = "pkg.m__mutmut_1"
            os.environ["HARNESS_FK_ORDER"] = "1"

            real_load = fk_plug._load_focus
            real_stat = Path.stat
            load_calls = 0
            stat_calls = 0

            def _counting_load():
                nonlocal load_calls
                load_calls += 1
                return real_load()

            def _counting_stat(self, *args, **kwargs):
                nonlocal stat_calls
                if self == fk_focus:
                    stat_calls += 1
                return real_stat(self, *args, **kwargs)

            items1 = _make_items()
            with patch.object(fk_plug, "_load_focus", side_effect=_counting_load), \
                 patch.object(Path, "stat", _counting_stat):
                fk_plug.pytest_collection_modifyitems(items1)
            got1 = [x.nodeid for x in items1]
            want1 = old_names + ["tests/test_a.py::test_new_0[p1]"] + new_names[1:]
            load1, stat1 = load_calls, stat_calls

            # Empty items -> 0 _load_focus calls
            load_calls = 0
            with patch.object(fk_plug, "_load_focus", side_effect=_counting_load):
                fk_plug.pytest_collection_modifyitems([])
            load_empty = load_calls

            # HARNESS_FK_ORDER=0 -> 0 _load_focus calls & order unchanged
            os.environ["HARNESS_FK_ORDER"] = "0"
            items_off = _make_items()
            orig_off = [x.nodeid for x in items_off]
            load_calls = 0
            with patch.object(fk_plug, "_load_focus", side_effect=_counting_load):
                fk_plug.pytest_collection_modifyitems(items_off)
            load_off = load_calls
            got_off = [x.nodeid for x in items_off]
            os.environ["HARNESS_FK_ORDER"] = "1"

            # Reload across collections when focus file changes (mtime bumped +2s)
            old_st = fk_focus.stat()
            fk_focus.write_text(
                json.dumps({
                    "new_tests": ["tests/test_a.py::test_old_0"],
                    "old_test_files": ["tests/test_old_mix.py"],
                    "new_only_files": ["tests/test_new_only.py"],
                }),
                encoding="utf-8",
                newline="\n",
            )
            os.utime(fk_focus, ns=(old_st.st_atime_ns, old_st.st_mtime_ns + 2_000_000_000))
            items2 = _make_items()
            load_calls = 0
            stat_calls = 0
            with patch.object(fk_plug, "_load_focus", side_effect=_counting_load), \
                 patch.object(Path, "stat", _counting_stat):
                fk_plug.pytest_collection_modifyitems(items2)
            got2 = [x.nodeid for x in items2]
            load2, stat2 = load_calls, stat_calls
            reloaded_ok = (
                got2[-1] == "tests/test_a.py::test_old_0"
                and got2[0] == "tests/test_a.py::test_new_0[p1]"
                and len(got2) == 50
            )

            # Empty new_tests list -> 1 _load_focus call, order untouched
            old_st2 = fk_focus.stat()
            fk_focus.write_text(json.dumps({"new_tests": []}), encoding="utf-8", newline="\n")
            os.utime(fk_focus, ns=(old_st2.st_atime_ns, old_st2.st_mtime_ns + 2_000_000_000))
            items_e = _make_items()
            orig_e = [x.nodeid for x in items_e]
            load_calls = 0
            with patch.object(fk_plug, "_load_focus", side_effect=_counting_load):
                fk_plug.pytest_collection_modifyitems(items_e)
            load_enew = load_calls
            got_enew = [x.nodeid for x in items_e]

            # collect semantics with old_test_files / new_only_files still honored
            old_st3 = fk_focus.stat()
            fk_focus.write_text(
                json.dumps({
                    "new_tests": new_names,
                    "old_test_files": ["tests/test_old_mix.py"],
                    "new_only_files": ["tests/test_new_only.py"],
                }),
                encoding="utf-8",
                newline="\n",
            )
            os.utime(fk_focus, ns=(old_st3.st_atime_ns, old_st3.st_mtime_ns + 2_000_000_000))
            coll_old = fk_plug._is_new_nodeid("tests/test_old_mix.py", when="collect")
            coll_new = fk_plug._is_new_nodeid("tests/test_new_only.py", when="collect")
            coll_unk = fk_plug._is_new_nodeid("tests/test_unknown.py", when="collect")
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            fk_plug._reset_state()
        h314_01_ok = (
            load1 == 1
            and stat1 == 1
            and got1 == want1
            and load_empty == 0
            and load_off == 0
            and got_off == orig_off
            and load2 == 1
            and stat2 == 1
            and reloaded_ok
            and load_enew == 1
            and got_enew == orig_e
            and coll_old is False
            and coll_new is True
            and coll_unk is False
        )
        rows.append((
            "H314-01 mutmut_first_killer_plugin 수집당 fk_focus 1회 로드·단일 stat·수집 간 갱신·collect 판정 유지",
            h314_01_ok,
            f"load1={load1} stat1={stat1} empty={load_empty} off={load_off} load2={load2} stat2={stat2} reload={reloaded_ok} enew={load_enew} coll=({coll_old},{coll_new},{coll_unk})",
        ))
    # H314-02: run_per_test_mutation 중복 .meta/stats 회수 생략 · recheck_timeout_mutants 전체 회수 유지 · retrieve_py 방어 · WSL 스모크
    import shlex
    with tempfile.TemporaryDirectory(prefix="h314-ret-") as rtmp:
        rr = Path(rtmp)
        fake_st_14 = {
            "run_root": f"{adapter._WSL_MUTMUT_STAGE_BASE}/h314/run1",
            "ext4_workdir": f"{adapter._WSL_MUTMUT_STAGE_BASE}/h314/run1/work",
            "ext4_plugin_dir": f"{adapter._WSL_MUTMUT_STAGE_BASE}/h314/run1/plugin",
            "ext4_venv": f"{adapter._WSL_MUTMUT_STAGE_BASE}/h314/venv",
            "work_root": str(rr),
        }
        # (a) run_per_test_mutation caller contract
        pt_calls: list[dict] = []
        wr_pt = rr / "pt_work"
        (wr_pt / "mutants").mkdir(parents=True, exist_ok=True)

        def _fake_ret_pt(staging, work_root, **kwargs):
            pt_calls.append(dict(kwargs))
            (Path(work_root) / "mutants" / "per_test_raw.json").write_text(
                json.dumps({"tests": {}, "mutants": {}}), encoding="utf-8", newline="\n"
            )
            return True, None

        with patch.object(adapter, "_active_staging_for", return_value=dict(fake_st_14, work_root=str(wr_pt))), \
             patch.object(adapter, "_wsl_run_bash", return_value=(0, "")), \
             patch.object(adapter, "_retrieve_wsl_ext4_artifacts", side_effect=_fake_ret_pt):
            pt_res = adapter.run_per_test_mutation(
                {"_mutation_workdir": str(wr_pt)},
                lambda _c: (0, ""),
                {},
            )
        ok_a = (
            "error" not in pt_res
            and len(pt_calls) == 1
            and pt_calls[0].get("include_per_test_raw") is True
            and pt_calls[0].get("include_fk_raw") is False
            and pt_calls[0].get("replace_meta") is False
            and pt_calls[0].get("include_meta") is False
            and pt_calls[0].get("include_stats") is False
        )

        # (b) recheck_timeout_mutants caller contract (must keep full meta/stats retrieval)
        rc_calls: list[dict] = []
        wr_rc = rr / "rc_work"
        (wr_rc / "mutants").mkdir(parents=True, exist_ok=True)
        (wr_rc / "mutants" / "pkg.py.meta").write_text(
            json.dumps({"exit_code_by_key": {"pkg.f__mutmut_1": 33}, "durations_by_key": {}}),
            encoding="utf-8",
            newline="\n",
        )

        def _fake_ret_rc(staging, work_root, **kwargs):
            rc_calls.append(dict(kwargs))
            sf = Path(work_root) / "mutants" / "stats.json"
            sf.parent.mkdir(parents=True, exist_ok=True)
            sf.write_text(json.dumps({"total": 1, "killed": 0, "survived": 0, "timeout": 1, "no_tests": 0}), encoding="utf-8", newline="\n")
            return True, None

        def _fake_run_rc(cmd):
            cs = " ".join(str(x) for x in cmd)
            if "results" in cs:
                return 0, "    pkg.f__mutmut_1: timeout\n"
            return 0, ""

        with patch.object(adapter, "_active_staging_for", return_value=dict(fake_st_14, work_root=str(wr_rc))), \
             patch.object(adapter, "_wsl_run_bash", return_value=(0, "")), \
             patch.object(adapter, "_retrieve_wsl_ext4_artifacts", side_effect=_fake_ret_rc):
            rc_res = adapter.recheck_timeout_mutants(
                {
                    "_mutation_workdir": str(wr_rc),
                    "run": ["mutmut", "run"],
                    "stats": ["mutmut", "export-cicd-stats"],
                    "stats_file": "mutants/stats.json",
                },
                _fake_run_rc,
                {},
            )
        ok_b = (
            isinstance(rc_res, dict)
            and "error" not in rc_res
            and len(rc_calls) == 1
            and rc_calls[0].get("replace_meta") is True
            and rc_calls[0].get("include_fk_raw") is False
            and rc_calls[0].get("include_meta", True) is True
            and rc_calls[0].get("include_stats", True) is True
        )

        # (c) Embedded retrieve_py execution (defensive replace_meta=True + include_meta=False + include_stats=False + symlink)
        captured_sh: list[str] = []
        wr_c = rr / "c_dst"
        wr_c.mkdir(parents=True, exist_ok=True)
        with patch.object(adapter, "_wsl_run_bash", side_effect=lambda sh, **_kw: (captured_sh.append(sh) or (0, ""))):
            ok_cap, err_cap = adapter._retrieve_wsl_ext4_artifacts(
                fake_st_14,
                wr_c,
                include_per_test_raw=True,
                include_fk_raw=False,
                replace_meta=True,
                include_meta=False,
                include_stats=False,
            )
        ok_c = False
        c_detail = ""
        if ok_cap and err_cap is None and captured_sh:
            # Strip leading "set -euo pipefail; " and parse command tokens
            cmd_part = captured_sh[0].split("set -euo pipefail; ", 1)[1]
            toks = shlex.split(cmd_part)
            py_src = toks[2]
            replace_meta_s, include_meta_s, extras_json = toks[5], toks[6], toks[7]
            extras_list = json.loads(extras_json)
            src_c = rr / "c_src"
            dst_c = rr / "c_dst_run"
            (src_c / "mutants" / "src").mkdir(parents=True, exist_ok=True)
            (dst_c / "mutants" / "src").mkdir(parents=True, exist_ok=True)
            (src_c / "mutants" / "per_test_raw.json").write_text('{"tests":{"t":1},"mutants":{}}\n', encoding="utf-8", newline="\n")
            (src_c / "mutants" / "mutmut-stats.json").write_text('{"src":true}\n', encoding="utf-8", newline="\n")
            (src_c / "mutants" / "mutmut-cicd-stats.json").write_text('{"src":true}\n', encoding="utf-8", newline="\n")
            (src_c / "mutants" / "first_killer_raw.jsonl").write_text('{"m":1}\n', encoding="utf-8", newline="\n")
            (src_c / "mutants" / "src" / "new.py.meta").write_text('{"new":1}\n', encoding="utf-8", newline="\n")
            (dst_c / "mutants" / "mutmut-stats.json").write_text('{"dst":"keep"}\n', encoding="utf-8", newline="\n")
            (dst_c / "mutants" / "src" / "keep.py.meta").write_text('{"keep":1}\n', encoding="utf-8", newline="\n")
            pr_ok = subprocess.run(
                [sys.executable, "-c", py_src, str(src_c), str(dst_c), replace_meta_s, include_meta_s, extras_json],
                capture_output=True, text=True, check=False,
            )
            outside = rr / "outside.json"
            outside.write_text('{"evil":true}\n', encoding="utf-8", newline="\n")
            sym_checked = False
            sym_ok = True
            sym_msg = "skipped"
            pt_src_file = src_c / "mutants" / "per_test_raw.json"
            pt_src_file.unlink()
            try:
                os.symlink(str(outside), str(pt_src_file))
                sym_checked = True
            except OSError:
                if os.name != "nt":
                    sym_ok = False
                    sym_msg = "symlink_failed_on_posix"
            if sym_checked:
                pr_sym = subprocess.run(
                    [sys.executable, "-c", py_src, str(src_c), str(dst_c), replace_meta_s, include_meta_s, extras_json],
                    capture_output=True, text=True, check=False,
                )
                sym_out = (pr_sym.stdout or "") + (pr_sym.stderr or "")
                sym_ok = pr_sym.returncode != 0 and "symlink" in sym_out
                sym_msg = f"rc={pr_sym.returncode}"
            ok_c = (
                replace_meta_s == "0"
                and include_meta_s == "0"
                and extras_list == ["mutants/per_test_raw.json"]
                and pr_ok.returncode == 0
                and (dst_c / "mutants" / "per_test_raw.json").read_text(encoding="utf-8") == '{"tests":{"t":1},"mutants":{}}\n'
                and (dst_c / "mutants" / "src" / "keep.py.meta").read_text(encoding="utf-8") == '{"keep":1}\n'
                and (dst_c / "mutants" / "mutmut-stats.json").read_text(encoding="utf-8") == '{"dst":"keep"}\n'
                and not (dst_c / "mutants" / "src" / "new.py.meta").exists()
                and not (dst_c / "mutants" / "mutmut-cicd-stats.json").exists()
                and not (dst_c / "mutants" / "first_killer_raw.jsonl").exists()
                and sym_ok
            )
            c_detail = f"flags=({replace_meta_s},{include_meta_s}) extras={extras_list} rc={pr_ok.returncode} sym={sym_msg}"
        else:
            c_detail = f"cap=({ok_cap},{err_cap}) n={len(captured_sh)}"

        # (d) Real WSL ext4 smoke when Windows + WSL available
        ok_d = True
        d_detail = "posix_skip"
        if os.name == "nt":
            rc_probe, _ = adapter._wsl_run_bash("true", timeout=15)
            if rc_probe == 0:
                tag = uuid.uuid4().hex[:10]
                rr_w = f"{adapter._WSL_MUTMUT_STAGE_BASE}/selftest-h314-{tag}/run-{tag}"
                ew_w = f"{rr_w}/work"
                st_w = {"run_root": rr_w, "ext4_workdir": ew_w, "ext4_venv": ""}
                dst_w = rr / "w_dst"
                (dst_w / "mutants" / "src").mkdir(parents=True, exist_ok=True)
                (dst_w / "mutants" / "mutmut-stats.json").write_text('{"dst":"keep"}\n', encoding="utf-8", newline="\n")
                (dst_w / "mutants" / "src" / "keep.py.meta").write_text('{"keep":1}\n', encoding="utf-8", newline="\n")
                try:
                    setup_w = (
                        f"set -euo pipefail; mkdir -p '{ew_w}/mutants/src'; "
                        f"printf '{{\"tests\":{{\"w\":1}},\"mutants\":{{}}}}\\n' > '{ew_w}/mutants/per_test_raw.json'; "
                        f"printf '{{\"src\":true}}\\n' > '{ew_w}/mutants/mutmut-stats.json'; "
                        f"printf '{{\"src\":true}}\\n' > '{ew_w}/mutants/mutmut-cicd-stats.json'; "
                        f"printf '{{\"m\":1}}\\n' > '{ew_w}/mutants/first_killer_raw.jsonl'; "
                        f"printf '{{\"new\":1}}\\n' > '{ew_w}/mutants/src/new.py.meta'"
                    )
                    rc_ws, out_ws = adapter._wsl_run_bash(setup_w, timeout=30)
                    ok_wr, err_wr = adapter._retrieve_wsl_ext4_artifacts(
                        st_w,
                        dst_w,
                        include_per_test_raw=True,
                        include_fk_raw=False,
                        replace_meta=False,
                        include_meta=False,
                        include_stats=False,
                    )
                finally:
                    adapter._cleanup_wsl_ext4_staging(st_w)
                    adapter._wsl_run_bash(f"rm -rf '{adapter._WSL_MUTMUT_STAGE_BASE}/selftest-h314-{tag}'", timeout=15)
                ok_d = (
                    rc_ws == 0
                    and ok_wr
                    and err_wr is None
                    and (dst_w / "mutants" / "per_test_raw.json").is_file()
                    and (dst_w / "mutants" / "src" / "keep.py.meta").read_text(encoding="utf-8") == '{"keep":1}\n'
                    and (dst_w / "mutants" / "mutmut-stats.json").read_text(encoding="utf-8") == '{"dst":"keep"}\n'
                    and not (dst_w / "mutants" / "src" / "new.py.meta").exists()
                    and not (dst_w / "mutants" / "mutmut-cicd-stats.json").exists()
                    and not (dst_w / "mutants" / "first_killer_raw.jsonl").exists()
                )
                d_detail = f"rc_ws={rc_ws} ok_wr={ok_wr} err_wr={err_wr} out={out_ws!r}"
            else:
                d_detail = "wsl_unavailable"

        rows.append((
            "H314-02 per_test 회수 .meta/stats 생략·recheck 전체 회수 유지·retrieve_py 방어·심볼릭 링크 차단",
            ok_a and ok_b and ok_c and ok_d,
            f"a={ok_a} b={ok_b} c={ok_c}({c_detail}) d={ok_d}({d_detail})",
        ))
    for cid, good, detail in rows:
        print(f"{'OK ' if good else 'BAD'} {cid} — {detail}")
    good = all(x[1] for x in rows)
    print("결과: 모든 사례가 기대와 일치" if good else "결과: 기대와 다른 사례가 있다")
    return 0 if good else 1

if __name__ == "__main__":
    sys.exit(main())
