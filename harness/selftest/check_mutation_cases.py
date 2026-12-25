"""H-03: 최소 mutmut 통계 자료를 실제 어댑터와 G6에 통과시킨다."""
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
        good = run_gates.LAST_MUTATION != want and entry.get("mutation") == want \
            and all(type(v) is int for v in entry["mutation"].values()) and "mutation" not in run_gates.gate_result({"id": "G2", "name": "tests"}, True, 0.0, "x")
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
        rows.append(("H190-R03 등가 제외 수 반영(excluded=1)", ex == {"total": 9, "killed": 5, "survived": 3, "timeout": 1, "no_tests": 0, "excluded": 1}, repr(ex)))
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
        rows.append((
            "H238-D02 시간 초과로 겨우 통과(9/10) → 재확인에서 살아남음 전환 → G6 실패(7/10) 및 집계 갱신",
            (not ok_flip) and fake.recheck_timeout_mutants.call_count == 1
            and "시간 초과 0" in det_flip and "살아남음 전환 2" in det_flip
            and lm_flip == {"total": 10, "killed": 7, "survived": 3, "timeout": 0, "no_tests": 0, "excluded": 0},
            f"ok={ok_flip} lm={lm_flip} det={det_flip}",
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
        rows.append((
            "H238-D05 (R3) mutmut results >30줄 출력(앞 timeout 1 + 뒤 survived 35) → run_capture_full 로 누락 없이 재확인·G6 실패(119/150)",
            (not ok_full)
            and lm_full == {"total": 150, "killed": 119, "survived": 31, "timeout": 0, "no_tests": 0, "excluded": 0}
            and "살아남음 전환 1" in det_full
            and "0.793" in det_full,
            f"ok={ok_full} lm={lm_full} det={det_full}",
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
    for cid, good, detail in rows:
        print(f"{'OK ' if good else 'BAD'} {cid} — {detail}")
    good = all(x[1] for x in rows)
    print("결과: 모든 사례가 기대와 일치" if good else "결과: 기대와 다른 사례가 있다")
    return 0 if good else 1

if __name__ == "__main__":
    sys.exit(main())
