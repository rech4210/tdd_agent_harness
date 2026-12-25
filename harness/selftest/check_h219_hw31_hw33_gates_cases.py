"""WO-H219 셀프테스트: HW-31 (위험도별 입장 생략 · 짝 0회 사전 실패 · 함수 묶음 조기 중단) & HW-33 (G6 기계 잠금 · 테스트 검토 경고).

소비 저장소 호환: 임시 폴더와 가짜 어댑터만 사용하며 dev/ · public/ · mutmut 을 요구하지 않는다.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_kpi_cases import PY, make_project  # noqa: E402
from check_step_cases import commit, git  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

FAKE_ADAPTER = textwrap.dedent(
    """\
    from __future__ import annotations
    import ast, json, os, time
    from pathlib import Path

    ROOT = Path(__file__).resolve().parents[2]

    def resolve_command(cmd):
        return cmd

    def stale_artifacts():
        return []

    def derive_slice_test_scope(sl):
        t = sl.get("tests")
        return list(t) if isinstance(t, list) else []

    def derive_slice_mutation_config(sl, gate=None):
        return {}

    def run_mutation(gate, run, env):
        log_p = os.environ.get("FAKE_MUT_LOG", "")
        sleep_s = float(os.environ.get("FAKE_MUT_SLEEP", "0") or "0")
        t0 = time.monotonic()
        if sleep_s > 0:
            time.sleep(sleep_s)
        t1 = time.monotonic()
        if log_p:
            with open(log_p, "a", encoding="utf-8") as f:
                f.write(json.dumps({"start": t0, "end": t1, "pid": os.getpid()}) + "\\n")
        return {"counts": {"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 0}}

    def associated_tests_for_mutation(gate):
        raw = os.environ.get("FAKE_ASSOC_TESTS")
        if raw is None:
            return None
        return set(json.loads(raw))

    def run_per_test_mutation(gate, run, env):
        pt_log = os.environ.get("FAKE_PT_LOG", "")
        if pt_log:
            with open(pt_log, "a", encoding="utf-8") as f:
                f.write("called\\n")
        raw = os.environ.get("FAKE_PT_RESULT")
        if raw:
            return json.loads(raw)
        focus = gate.get("per_test_focus_new_tests") or []
        return {
            "mode": "admission_focus" if focus else "full",
            "focus_new_tests": list(focus),
            "tests": {
                t: {"detected": ["m1"], "seconds": 0.01, "runs": 1}
                for t in focus
            },
            "mutants": {"m1": {"status": "detected", "killed_by": list(focus)}},
        }

    def extract_test_functions(source_text, rel_path):
        try:
            tree = ast.parse(source_text, filename=rel_path)
        except SyntaxError as exc:
            return [], f"syntax error: {exc}"
        lines = source_text.splitlines()
        out = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                end_ln = getattr(node, "end_lineno", node.lineno)
                body_text = "\\n".join(lines[node.lineno - 1 : end_ln])
                out.append({
                    "qualname": node.name,
                    "name": node.name,
                    "nodeid": f"{rel_path}::{node.name}",
                    "lineno": node.lineno,
                    "end_lineno": end_ln,
                    "scope_text": body_text,
                })
        return out, None
    """
)


def _make_gate_repo(base: Path, name: str, *, admission_risk: list[str] | None = None, slice_risk: str = "low") -> tuple[Path, str]:
    p = make_project(base, name)
    commit(p, ".gitignore", "reports/runs/\nreports/events.jsonl\nreports/gate_report.json\nreports/test_mutation.json\n__pycache__/\n", "ignore")
    ad = p / "adapters" / "fake_h219"
    ad.mkdir(parents=True, exist_ok=True)
    (ad / "adapter.py").write_text(FAKE_ADAPTER, encoding="utf-8", newline="\n")
    adm_line = f'admission_risk = {json.dumps(admission_risk)}\n' if admission_risk is not None else ""
    gates_toml = (
        '[harness]\n'
        'adapter = "fake_h219"\n'
        f'{adm_line}'
        'feedback_gates = ["GT"]\n\n'
        '[[gate]]\n'
        'id = "G6"\n'
        'name = "mutation"\n'
        'kind = "mutation"\n'
        'min_score = 0.8\n'
        'run = ["true"]\n'
        'stats = ["true"]\n'
        'stats_file = "mutants/stats.json"\n'
    )
    commit(p, "config/gates.toml", gates_toml, "gates")
    slices_toml = (
        '[slice.WO-31]\n'
        'title = "s31"\n'
        f'risk = "{slice_risk}"\n'
        'files = ["src/a.py"]\n'
        'tests = ["tests/test_a.py"]\n'
    )
    commit(p, "config/slices.toml", slices_toml, "slices")
    commit(p, "specs/001-a/spec.md", "# Spec\n\n- FR-001: sample\n", "spec")
    commit(p, "reports/decisions.md", "# Decisions\n\n## D-01\n\n- 결정\n", "dec")
    pre_sha = commit(p, "src/a.py", "def f(x): return x + 1\n", "pre")
    # Add new tests after pre_sha
    test_src = "\n".join([
        'def test_const():',
        '    """FR-001"""',
        '    assert 1 + 1 == 2',
        '',
        'def test_fn():',
        '    """FR-001"""',
        '    assert 2 + 2 == 4',
        '',
    ])
    commit(p, "tests/test_a.py", test_src, "add tests")
    return p, pre_sha


def _read_events(p: Path) -> list[dict]:
    ep = p / "reports" / "events.jsonl"
    if not ep.is_file():
        return []
    return [json.loads(ln) for ln in ep.read_text(encoding="utf-8").splitlines() if ln.strip()]


def run_cases() -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []

    def case(cid: str, ok: bool, detail: str = "") -> None:
        rows.append((cid, bool(ok), str(detail)[:400]))

    def guarded(cid: str, fn) -> None:
        try:
            fn()
        except Exception as exc:
            case(cid, False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}")

    base_env = {k: v for k, v in os.environ.items() if k not in ("FAKE_MUT_LOG", "FAKE_MUT_SLEEP", "FAKE_ASSOC_TESTS", "FAKE_PT_LOG", "FAKE_PT_RESULT", "HARNESS_G6_LOCK_FILE")}
    base_env["HARNESS_LOCAL_LEDGER"] = "1"

    with tempfile.TemporaryDirectory(prefix="h219-31-33-") as tmp:
        base = Path(tmp)

        # H219-31-01: admission_risk skips low risk
        def t_31_01() -> None:
            p, pre = _make_gate_repo(base, "r31_01", admission_risk=["medium", "high"], slice_risk="low")
            pt_log = p / "pt.log"
            env = {**base_env, "FAKE_PT_LOG": str(pt_log), "HARNESS_G6_LOCK_FILE": str(base / "l1.lock")}
            r = subprocess.run(
                [PY, "harness/run_gates.py", "--role", "implementer", "--base", pre, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"],
                cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            )
            rep = json.loads((p / "reports" / "gate_report.json").read_text(encoding="utf-8")) if (p / "reports" / "gate_report.json").is_file() else {}
            g6 = next((g for g in rep.get("gates", []) if g.get("id") == "G6"), {})
            evs = [e for e in _read_events(p) if e.get("kind") == "gate_run"]
            adm = g6.get("admission") or {}
            ok = (
                r.returncode == 0
                and not pt_log.exists()
                and "생략(위험 low)" in str(g6.get("detail") or "")
                and adm.get("skipped") is True
                and bool(evs) and evs[-1].get("g6_admission_skipped") == "생략(위험 low)"
            )
            case("H219-31-01 HW-31 admission_risk=['medium','high'] + risk=low → 입장 검사 생략 · 보고서/원장 기록", ok,
                 f"rc={r.returncode} pt={pt_log.exists()} adm={adm} detail={str(g6.get('detail'))[:200]}")

        guarded("H219-31-01", t_31_01)

        # H219-31-02: medium risk still runs admission
        def t_31_02() -> None:
            p, pre = _make_gate_repo(base, "r31_02", admission_risk=["medium", "high"], slice_risk="medium")
            pt_log = p / "pt.log"
            env = {**base_env, "FAKE_PT_LOG": str(pt_log), "HARNESS_G6_LOCK_FILE": str(base / "l2.lock")}
            r = subprocess.run(
                [PY, "harness/run_gates.py", "--role", "implementer", "--base", pre, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"],
                cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            )
            case("H219-31-02 HW-31 admission_risk=['medium','high'] + risk=medium → 입장 검사 실행",
                 r.returncode == 0 and pt_log.is_file(), f"rc={r.returncode} pt={pt_log.exists()} err={r.stderr[-200:]}")

        guarded("H219-31-02", t_31_02)

        # H219-31-03: default (no admission_risk) runs on low risk
        def t_31_03() -> None:
            p, pre = _make_gate_repo(base, "r31_03", admission_risk=None, slice_risk="low")
            pt_log = p / "pt.log"
            env = {**base_env, "FAKE_PT_LOG": str(pt_log), "HARNESS_G6_LOCK_FILE": str(base / "l3.lock")}
            r = subprocess.run(
                [PY, "harness/run_gates.py", "--role", "implementer", "--base", pre, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"],
                cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            )
            case("H219-31-03 HW-31 admission_risk 미지정 + risk=low → 기본값(실행 유지)",
                 r.returncode == 0 and pt_log.is_file(), f"rc={r.returncode} pt={pt_log.exists()} err={r.stderr[-200:]}")

        guarded("H219-31-03", t_31_03)

        # H219-31-04: explicit --admission-base overrides admission_risk skip
        def t_31_04() -> None:
            p, pre = _make_gate_repo(base, "r31_04", admission_risk=["medium", "high"], slice_risk="low")
            pt_log = p / "pt.log"
            env = {**base_env, "FAKE_PT_LOG": str(pt_log), "HARNESS_G6_LOCK_FILE": str(base / "l4.lock")}
            r = subprocess.run(
                [PY, "harness/run_gates.py", "--role", "implementer", "--base", pre, "--admission-base", pre, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"],
                cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            )
            case("H219-31-04 HW-31 --admission-base 명시 시 admission_risk 생략 덮어쓰기",
                 r.returncode == 0 and pt_log.is_file(), f"rc={r.returncode} pt={pt_log.exists()} err={r.stderr[-200:]}")

        guarded("H219-31-04", t_31_04)

        # H219-31-05: Zero-pair early-fail before per_test execution
        def t_31_05() -> None:
            p, pre = _make_gate_repo(base, "r31_05", admission_risk=None, slice_risk="medium")
            pt_log = p / "pt.log"
            assoc = json.dumps(["tests/test_a.py::test_fn"])
            env = {**base_env, "FAKE_PT_LOG": str(pt_log), "FAKE_ASSOC_TESTS": assoc, "HARNESS_G6_LOCK_FILE": str(base / "l5.lock")}
            r = subprocess.run(
                [PY, "harness/run_gates.py", "--role", "implementer", "--base", pre, "--admission-base", pre, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"],
                cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            )
            rep = json.loads((p / "reports" / "gate_report.json").read_text(encoding="utf-8")) if (p / "reports" / "gate_report.json").is_file() else {}
            g6 = next((g for g in rep.get("gates", []) if g.get("id") == "G6"), {})
            adm = g6.get("admission") or {}
            detail = str(g6.get("detail") or "")
            ok = (
                r.returncode == 1
                and not pt_log.exists()
                and adm.get("early_fail") is True
                and "test_const" in detail
                and "missing_basis" in detail
            )
            case("H219-31-05 HW-31 짝 0회 + 근거 없음 테스트 → per_test 호출 전 사전 실패(early_fail)", ok,
                 f"rc={r.returncode} pt={pt_log.exists()} adm={adm} detail={detail[:240]}")

        guarded("H219-31-05", t_31_05)

        # H219-31-06: Guard — explicit boundary basis prevents early-fail
        def t_31_06() -> None:
            p, pre = _make_gate_repo(base, "r31_06", admission_risk=None, slice_risk="medium")
            test_src = "\n".join([
                'def test_const():',
                '    """FR-001 | basis: boundary D-01 constant check"""',
                '    assert 1 + 1 == 2',
                '',
                'def test_fn():',
                '    """FR-001"""',
                '    assert 2 + 2 == 4',
                '',
            ])
            commit(p, "tests/test_a.py", test_src, "add basis")
            pt_log = p / "pt.log"
            assoc = json.dumps(["tests/test_a.py::test_fn"])
            env = {**base_env, "FAKE_PT_LOG": str(pt_log), "FAKE_ASSOC_TESTS": assoc, "HARNESS_G6_LOCK_FILE": str(base / "l6.lock")}
            r = subprocess.run(
                [PY, "harness/run_gates.py", "--role", "implementer", "--base", pre, "--admission-base", pre, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"],
                cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            )
            case("H219-31-06 HW-31 [가드] 짝 0회여도 유효한 명시 근거(boundary D-01)가 있으면 사전 실패 없이 per_test 진행",
                 r.returncode == 0 and pt_log.is_file(), f"rc={r.returncode} pt={pt_log.exists()} out={r.stdout[-200:]}")

        guarded("H219-31-06", t_31_06)

        # H219-31-07~09: per_test_mutmut function-level grouping & early-stop
        def t_31_ptm() -> None:
            from adapters.python import per_test_mutmut as ptm

            md = base / "ptm_group"
            (md / "src").mkdir(parents=True, exist_ok=True)
            f_cases = [f"tests/test_a.py::test_f[{i}]" for i in range(5)]
            g_case = "tests/test_a.py::test_g"
            old_case = "tests/test_old.py::test_o"
            stats = {
                "tests_by_mangled_function_name": {
                    "pkg.m1": [old_case, *f_cases, g_case],
                    "pkg.m2": [old_case, *f_cases, g_case],
                    "pkg.m3": [old_case, *f_cases, g_case],
                },
                "duration_by_test": {t: 0.01 for t in [old_case, *f_cases, g_case]},
            }
            (md / "mutmut-stats.json").write_text(json.dumps(stats), encoding="utf-8")
            meta = {
                "exit_code_by_key": {
                    "pkg.m1__mutmut_1": 1,
                    "pkg.m2__mutmut_1": 1,
                    "pkg.m3__mutmut_1": 1,
                },
                "durations_by_key": {},
            }
            (md / "src" / "a.py.meta").write_text(json.dumps(meta), encoding="utf-8")
            focus = {"tests/test_a.py::test_f", g_case}

            # Streaming mode
            submits: list[tuple[str, list[str]]] = []

            class _Res:
                def __init__(self, mn, rc, dur=0.01):
                    self.mutant_name = mn
                    self.exit_code = rc
                    self.duration = dur

            class _Runner:
                def __init__(self):
                    self.active = {}
                    self.done = []
                def startup(self):
                    pass
                def has_capacity(self):
                    return len(self.active) < 4
                def submit(self, mn, tests, cpu_limit, est):
                    self.active[mn] = list(tests)
                    submits.append((mn, list(tests)))
                    if tests == [old_case]:
                        rc = 0
                    elif mn == "pkg.m1__mutmut_1" and any("test_f" in t for t in tests):
                        rc = 1
                    elif tests == [g_case]:
                        rc = 1
                    else:
                        rc = 0
                    self.done.append(_Res(mn, rc))
                def wait_for_result(self):
                    r = self.done.pop(0)
                    self.active.pop(r.mutant_name, None)
                    return r
                def pending_count(self):
                    return len(self.active) + len(self.done)
                def signal_work_complete(self):
                    pass
                def stop_all_workers(self):
                    self.active.clear()
                    self.done.clear()
                def shutdown(self):
                    pass

            res_stream = ptm.collect_per_test_from_mutants_dir(
                md, focus_new_tests=focus, _runner_factory=lambda _w: (_Runner(), 1.0, 1.0)
            )
            f_submits_m1 = [tl for mn, tl in submits if mn == "pkg.m1__mutmut_1" and any("test_f" in t for t in tl)]
            f_submits_m23 = [tl for mn, tl in submits if mn in ("pkg.m2__mutmut_1", "pkg.m3__mutmut_1") and any("test_f" in t for t in tl)]
            ok_stream = (
                res_stream.get("mode") == "admission_focus"
                and len(f_submits_m1) == 1
                and len(f_submits_m1[0]) == 5
                and len(f_submits_m23) == 0
            )
            case("H219-31-07 HW-31 per_test_mutmut 스트리밍: 함수 단위 묶음 submit + 신규 1개 검출 후 조기 중단",
                 ok_stream, f"m1={f_submits_m1} m23={f_submits_m23} all={submits}")

            # pair_runner mode
            pair_calls: list[tuple[str, str]] = []
            def pr(sn, ck, t):
                pair_calls.append((ck, t))
                if t == old_case:
                    return 0, 0.01
                if ck == "pkg.m1__mutmut_1" and t == f_cases[0]:
                    return 1, 0.01
                if t == g_case:
                    return 1, 0.01
                return 0, 0.01

            ptm.collect_per_test_from_mutants_dir(md, pair_runner=pr, focus_new_tests=focus)
            f_m1 = [t for ck, t in pair_calls if ck == "pkg.m1__mutmut_1" and "test_f" in t]
            f_m23 = [t for ck, t in pair_calls if ck in ("pkg.m2__mutmut_1", "pkg.m3__mutmut_1") and "test_f" in t]
            case("H219-31-08 HW-31 per_test_mutmut pair_runner: 첫 검출 사례에서 중단 + 이후 변이 건너뜀",
                 len(f_m1) == 1 and len(f_m23) == 0, f"m1={f_m1} m23={f_m23}")

            # Full mode remains exhaustive
            full_calls: list[tuple[str, str]] = []
            def pr_full(sn, ck, t):
                full_calls.append((ck, t))
                return (1 if t == f_cases[0] else 0), 0.01

            ptm.collect_per_test_from_mutants_dir(md, pair_runner=pr_full, focus_new_tests=None)
            full_f_cnt = sum(1 for _, t in full_calls if "test_f" in t)
            case("H219-31-09 HW-31 [가드] 전수 모드(focus 없음)는 조기 중단 없이 모든 쌍 실행",
                 full_f_cnt == 15, f"full_f_cnt={full_f_cnt}")

        guarded("H219-31-07~09", t_31_ptm)

        # H219-33-01: Concurrent G6 machine-wide lock
        def t_33_01() -> None:
            pa, prea = _make_gate_repo(base, "r33_01a", admission_risk=["medium", "high"], slice_risk="low")
            pb, preb = _make_gate_repo(base, "r33_01b", admission_risk=["medium", "high"], slice_risk="low")
            mut_log1 = base / "mut_c1.jsonl"
            mut_log2 = base / "mut_c2.jsonl"
            lock_f = base / "shared_g6.lock"
            env1 = {**base_env, "FAKE_MUT_LOG": str(mut_log1), "FAKE_MUT_SLEEP": "0.6", "HARNESS_G6_LOCK_FILE": str(lock_f)}
            env2 = {**base_env, "FAKE_MUT_LOG": str(mut_log2), "FAKE_MUT_SLEEP": "0.6", "HARNESS_G6_LOCK_FILE": str(lock_f)}
            cmd1 = [PY, "harness/run_gates.py", "--role", "implementer", "--base", prea, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"]
            cmd2 = [PY, "harness/run_gates.py", "--role", "implementer", "--base", preb, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"]
            p1 = subprocess.Popen(cmd1, cwd=pa, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env1)
            p2 = subprocess.Popen(cmd2, cwd=pb, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env2)
            _o1, e1 = p1.communicate(timeout=30)
            _o2, e2 = p2.communicate(timeout=30)
            entries = []
            for mp in (mut_log1, mut_log2):
                if mp.is_file():
                    entries.extend(json.loads(ln) for ln in mp.read_text(encoding="utf-8").splitlines() if ln.strip())
            entries.sort(key=lambda d: d["start"])
            no_overlap = len(entries) == 2 and entries[1]["start"] >= entries[0]["end"] - 0.05
            waited_msg = ("기다" in e1) or ("기다" in e2)
            case("H219-33-01 HW-33 동시 G6 실행 → 기계 단위 잠금으로 직렬 실행 · 둘 다 종료 0 · 대기 안내",
                 p1.returncode == 0 and p2.returncode == 0 and no_overlap and waited_msg,
                 f"rc=({p1.returncode},{p2.returncode}) entries={entries} e1={e1[-120:]} e2={e2[-120:]}")

        guarded("H219-33-01", t_33_01)

        # H219-33-02~03: Non-blocking tests review defect notice
        def t_33_02() -> None:
            p, pre = _make_gate_repo(base, "r33_02", admission_risk=["medium", "high"], slice_risk="low")
            ep = p / "reports" / "events.jsonl"
            ep.parent.mkdir(parents=True, exist_ok=True)
            ep.write_text(
                json.dumps({"ts": "2026-12-22T00:00:00Z", "kind": "review_run", "wo": "WO-31", "scope": "tests", "contract_defects": 2, "round": 1}) + "\n",
                encoding="utf-8", newline="\n",
            )
            env = {**base_env, "HARNESS_G6_LOCK_FILE": str(base / "l33_2.lock")}
            r = subprocess.run(
                [PY, "harness/run_gates.py", "--role", "implementer", "--base", pre, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"],
                cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            )
            rep = json.loads((p / "reports" / "gate_report.json").read_text(encoding="utf-8")) if (p / "reports" / "gate_report.json").is_file() else {}
            warns = rep.get("warnings") or []
            has_notice = ("테스트 검토" in r.stderr and "2" in r.stderr) and any("테스트 검토" in w for w in warns)
            case("H219-33-02 HW-33 마지막 테스트 검토 결함 2건 → 시작 시 비차단 1줄 알림 · 종료 0",
                 r.returncode == 0 and has_notice, f"rc={r.returncode} err={r.stderr[-200:]} warns={warns}")

            # Guard: defects == 0 → no notice
            ep.write_text(
                json.dumps({"ts": "2026-12-22T00:01:00Z", "kind": "review_run", "wo": "WO-31", "scope": "tests", "contract_defects": 0, "round": 2}) + "\n",
                encoding="utf-8", newline="\n",
            )
            r2 = subprocess.run(
                [PY, "harness/run_gates.py", "--role", "implementer", "--base", pre, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"],
                cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            )
            rep2 = json.loads((p / "reports" / "gate_report.json").read_text(encoding="utf-8")) if (p / "reports" / "gate_report.json").is_file() else {}
            warns2 = rep2.get("warnings") or []
            case("H219-33-03 HW-33 [가드] 테스트 검토 결함 0건 → 알림 없음",
                 r2.returncode == 0 and not any("테스트 검토" in w for w in warns2) and "테스트 검토" not in r2.stderr,
                 f"rc={r2.returncode} err={r2.stderr[-160:]} warns={warns2}")

        guarded("H219-33-02~03", t_33_02)

        # H219-31-10: B3 regression — latest wo_class risk overrides static slices.toml risk
        def t_31_b3() -> None:
            p, pre = _make_gate_repo(base, "r31_b3", admission_risk=["medium", "high"], slice_risk="low")
            ep = p / "reports" / "events.jsonl"
            ep.parent.mkdir(parents=True, exist_ok=True)
            ep.write_text(
                json.dumps({
                    "ts": "2026-12-22T00:00:00Z",
                    "kind": "wo_class",
                    "wo": "WO-31",
                    "tier": "T2",
                    "risk": "high",
                    "basis": "prospective",
                    "confirmed_by": "lead",
                }) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            pt_log = p / "pt.log"
            env = {**base_env, "FAKE_PT_LOG": str(pt_log), "HARNESS_G6_LOCK_FILE": str(base / "l_b3.lock")}
            r = subprocess.run(
                [PY, "harness/run_gates.py", "--role", "implementer", "--base", pre, "--slice", "WO-31", "--wo", "WO-31", "--only", "G6"],
                cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            )
            rep = json.loads((p / "reports" / "gate_report.json").read_text(encoding="utf-8")) if (p / "reports" / "gate_report.json").is_file() else {}
            g6 = next((g for g in rep.get("gates", []) if g.get("id") == "G6"), {})
            adm = g6.get("admission") or {}
            ok = r.returncode == 0 and pt_log.is_file() and adm.get("skipped") is not True
            case("H219-31-10 [B3 회귀] slices.toml risk=low + 원장 wo_class risk=high → 입장 검사 실행(생략 금지)",
                 ok, f"rc={r.returncode} pt={pt_log.exists()} adm={adm} err={r.stderr[-160:]}")

        guarded("H219-31-10", t_31_b3)

        # H219-31-11: B2 regression — associated_tests_for_mutation strips __init__. in meta keys
        def t_31_b2() -> None:
            from adapters.python import adapter as py_adapter

            wr = base / "r31_b2"
            md = wr / "mutants"
            (md / "src" / "pkg").mkdir(parents=True, exist_ok=True)
            stats = {
                "tests_by_mangled_function_name": {
                    "pkg.x_init_fn": ["tests/test_pkg.py::test_init_fn"],
                },
                "duration_by_test": {"tests/test_pkg.py::test_init_fn": 0.01},
            }
            (md / "mutmut-stats.json").write_text(json.dumps(stats), encoding="utf-8")
            meta = {
                "exit_code_by_key": {"pkg.__init__.x_init_fn__mutmut_1": 1},
                "durations_by_key": {},
            }
            (md / "src" / "pkg" / "__init__.py.meta").write_text(json.dumps(meta), encoding="utf-8")
            got = py_adapter.associated_tests_for_mutation({"_mutation_workdir": str(wr)})
            case("H219-31-11 [B2 회귀] __init__.py.meta 키 정규화로 associated_tests_for_mutation 연결",
                 got == {"tests/test_pkg.py::test_init_fn"}, f"got={got!r}")

        guarded("H219-31-11", t_31_b2)

        # H224-38-01~02: HW-38 old/old_batch suspicious never runs new tests and never raises false repro error
        def t_hw38() -> None:
            from adapters.python import per_test_mutmut as ptm

            md = base / "hw38_ptm"
            (md / "src").mkdir(parents=True, exist_ok=True)
            t_old = "tests/test_a.py::test_old"
            t_new = "tests/test_a.py::test_new"
            stats = {
                "tests_by_mangled_function_name": {"pkg.m1": [t_old, t_new]},
                "duration_by_test": {t_old: 0.01, t_new: 0.01},
            }
            (md / "mutmut-stats.json").write_text(json.dumps(stats), encoding="utf-8")
            (md / "src" / "a.py.meta").write_text(
                json.dumps({"exit_code_by_key": {"pkg.m1__mutmut_1": 1}, "durations_by_key": {}}),
                encoding="utf-8",
            )

            # pair_runner path
            pr_calls: list[str] = []
            def pr_susp(_sn, _ck, t):
                pr_calls.append(t)
                return (35 if t == t_old else 1), 0.01

            res_pr = ptm.collect_per_test_from_mutants_dir(md, pair_runner=pr_susp, focus_new_tests=[t_new])
            m_pr = res_pr["mutants"]["pkg.m1__mutmut_1"]
            ok_pr = (
                pr_calls == [t_old]
                and m_pr.get("killed_by") == []
                and m_pr.get("collection_error") == [t_old]
                and res_pr["tests"][t_new]["detected"] == []
            )
            case("H224-38-01 HW-38 pair_runner old suspicious(35) → 신규 미실행 · 미증명 · 허위 RuntimeError 없음", ok_pr,
                 f"calls={pr_calls} m={m_pr}")

            # streaming old_batch path
            st_submits: list[list[str]] = []
            class _R:
                def __init__(self, mn, rc):
                    self.mutant_name = mn
                    self.exit_code = rc
                    self.duration = 0.01
            class _Run:
                def __init__(self):
                    self.q = []
                def startup(self): pass
                def has_capacity(self): return True
                def submit(self, mn, tests, cpu_limit, est):
                    st_submits.append(list(tests))
                    self.q.append(_R(mn, 35 if tests == [t_old] else 1))
                def wait_for_result(self): return self.q.pop(0)
                def pending_count(self): return len(self.q)
                def signal_work_complete(self): pass
                def stop_all_workers(self): self.q.clear()
                def shutdown(self): pass

            res_st = ptm.collect_per_test_from_mutants_dir(
                md, focus_new_tests=[t_new], _runner_factory=lambda _w: (_Run(), 1.0, 1.0)
            )
            m_st = res_st["mutants"]["pkg.m1__mutmut_1"]
            ok_st = (
                st_submits == [[t_old]]
                and m_st.get("killed_by") == []
                and m_st.get("collection_error") == [t_old]
                and res_st["tests"][t_new]["detected"] == []
            )
            case("H224-38-02 HW-38 streaming old_batch suspicious(35) → 신규 미실행 · 미증명 · 허위 RuntimeError 없음", ok_st,
                 f"submits={st_submits} m={m_st}")

        guarded("H224-38-01~02", t_hw38)

        # H224-39-01~06: HW-39 first_killer plugin + per_test_mutmut + 100%-new skips ordering
        def t_hw39() -> None:
            from adapters.python import adapter as py_ad
            from adapters.python import mutmut_first_killer_plugin as fk_plug
            from adapters.python import per_test_mutmut as ptm

            md = base / "hw39_ptm"
            (md / "src").mkdir(parents=True, exist_ok=True)
            t_old = "tests/test_a.py::test_old"
            t_new1 = "tests/test_a.py::test_new1"
            t_new2 = "tests/test_a.py::test_new2"
            t_new3 = "tests/test_a.py::test_new3"
            stats = {
                "tests_by_mangled_function_name": {
                    "pkg.m_old": [t_old, t_new1],
                    "pkg.m_new": [t_old, t_new1, t_new2],
                    "pkg.m_miss": [t_old, t_new3],
                    "pkg.m_setup": [t_old, t_new1],
                    "pkg.m_coll": [t_old, t_new1],
                },
                "duration_by_test": {t_old: 0.01, t_new1: 0.01, t_new2: 0.01, t_new3: 0.01},
            }
            (md / "mutmut-stats.json").write_text(json.dumps(stats), encoding="utf-8")
            (md / "src" / "a.py.meta").write_text(
                json.dumps({
                    "exit_code_by_key": {
                        "pkg.m_old__mutmut_1": 1,
                        "pkg.m_new__mutmut_1": 1,
                        "pkg.m_miss__mutmut_1": 36,
                        "pkg.m_setup__mutmut_1": 1,
                        "pkg.m_coll__mutmut_1": 1,
                    },
                    "durations_by_key": {},
                }),
                encoding="utf-8",
            )
            fk_map = {
                "pkg.m_old__mutmut_1": {"mutant": "pkg.m_old__mutmut_1", "nodeid": t_old, "base_nodeid": t_old, "is_new": False, "when": "call"},
                "pkg.m_new__mutmut_1": {"mutant": "pkg.m_new__mutmut_1", "nodeid": t_new1, "base_nodeid": t_new1, "is_new": True, "when": "call"},
                "pkg.m_setup__mutmut_1": {"mutant": "pkg.m_setup__mutmut_1", "nodeid": t_new2, "base_nodeid": t_new2, "is_new": True, "when": "setup"},
                "pkg.m_coll__mutmut_1": {"mutant": "pkg.m_coll__mutmut_1", "nodeid": "tests/test_a.py", "base_nodeid": "tests/test_a.py", "is_new": False, "when": "collect"},
            }
            submits: list[tuple[str, list[str]]] = []
            class _R:
                def __init__(self, mn, rc):
                    self.mutant_name = mn
                    self.exit_code = rc
                    self.duration = 0.01
            class _Run:
                def __init__(self):
                    self.q = []
                def startup(self): pass
                def has_capacity(self): return True
                def submit(self, mn, tests, cpu_limit, est):
                    submits.append((mn, list(tests)))
                    # m_miss has no first_killer -> old_batch hits suspicious(35) -> HW-38 guard
                    self.q.append(_R(mn, 35 if tests == [t_old] else 0))
                def wait_for_result(self): return self.q.pop(0)
                def pending_count(self): return len(self.q)
                def signal_work_complete(self): pass
                def stop_all_workers(self): self.q.clear()
                def shutdown(self): pass

            res = ptm.collect_per_test_from_mutants_dir(
                md,
                focus_new_tests=[t_new1, t_new2, t_new3],
                first_killer_by_mutant=fk_map,
                _runner_factory=lambda _w: (_Run(), 1.0, 1.0),
            )
            muts = res["mutants"]
            case("H224-39-01 HW-39 first_killer old(is_new=False) → old_batch·신규 생략 + killed_by=[old]",
                 muts["pkg.m_old__mutmut_1"]["killed_by"] == [t_old]
                 and not any(mn == "pkg.m_old__mutmut_1" for mn, _ in submits),
                 f"m={muts['pkg.m_old__mutmut_1']} submits={submits}")
            case("H224-39-02 HW-39 first_killer new(is_new=True) → 즉시 증명 + old_batch 생략 + 미증명 그룹만 실행",
                 muts["pkg.m_new__mutmut_1"]["killed_by"] == [t_new1]
                 and "pkg.m_new__mutmut_1" in res["tests"][t_new1]["detected"]
                 and not any(mn == "pkg.m_new__mutmut_1" for mn, _ in submits),
                 f"m={muts['pkg.m_new__mutmut_1']} submits={submits}")
            case("H224-39-03 HW-39 first_killer 누락 → old_batch 폴백 + HW-38 가드",
                 any(mn == "pkg.m_miss__mutmut_1" and tl == [t_old] for mn, tl in submits)
                 and muts["pkg.m_miss__mutmut_1"].get("collection_error") == [t_old]
                 and muts["pkg.m_miss__mutmut_1"]["killed_by"] == [],
                 f"m={muts['pkg.m_miss__mutmut_1']} submits={submits}")
            case("H224-39-04 HW-39 first_killer setup 실패(is_new=True) → 증명 + old_batch 생략",
                 muts["pkg.m_setup__mutmut_1"]["killed_by"] == [t_new2]
                 and "pkg.m_setup__mutmut_1" in res["tests"][t_new2]["detected"],
                 f"m={muts['pkg.m_setup__mutmut_1']}")

            # Plugin collect failure (file-level, no '::') conservatively sets is_new=False
            fk_plug._reset_state()
            fk_out = base / "hw39_plug.jsonl"
            fk_focus = base / "hw39_focus.json"
            fk_focus.write_text(json.dumps({"new_tests": [t_new1]}), encoding="utf-8")
            old_env = {k: os.environ.get(k) for k in ("HARNESS_FK_OUT", "HARNESS_FK_FOCUS", "MUTANT_UNDER_TEST", "HARNESS_FK_ORDER")}
            try:
                os.environ["HARNESS_FK_OUT"] = str(fk_out)
                os.environ["HARNESS_FK_FOCUS"] = str(fk_focus)
                os.environ["MUTANT_UNDER_TEST"] = "pkg.m_c__mutmut_1"
                os.environ["HARNESS_FK_ORDER"] = "1"
                class _Rep:
                    failed = True
                    nodeid = "tests/test_a.py"
                    when = "collect"
                fk_plug.pytest_collectreport(_Rep())
                # Second report for same mutant must be ignored (write ONCE per mutant)
                fk_plug.pytest_collectreport(_Rep())
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
                fk_plug._reset_state()
            lines = [json.loads(ln) for ln in fk_out.read_text(encoding="utf-8").splitlines() if ln.strip()]
            case("H224-39-05 HW-39 collect 실패('::' 없음) → 보수적 is_new=False + 변이당 1줄 + 미증명",
                 len(lines) == 1 and lines[0]["is_new"] is False and lines[0]["when"] == "collect"
                 and muts["pkg.m_coll__mutmut_1"].get("collection_error") == ["tests/test_a.py"]
                 and muts["pkg.m_coll__mutmut_1"]["killed_by"] == [],
                 f"lines={lines} m={muts['pkg.m_coll__mutmut_1']}")

            # 100%-new file slice skips HARNESS_FK_ORDER
            wr_allnew = base / "hw39_allnew"
            (wr_allnew / "tests").mkdir(parents=True, exist_ok=True)
            (wr_allnew / "tests" / "test_only_new.py").write_text("def test_n1():\n    assert 1\n", encoding="utf-8")
            has_old, old_fs, new_only_fs = py_ad._classify_focus_test_files(
                wr_allnew,
                {"inject_tool_config": {"pytest_add_cli_args_test_selection": ["tests/test_only_new.py"]}},
                ["tests/test_only_new.py::test_n1"],
            )
            case("H224-39-06 HW-39 100% 신규 파일 슬라이스 → has_old_tests=False (정렬 생략)",
                 has_old is False and old_fs == [] and new_only_fs == ["tests/test_only_new.py"],
                 f"has_old={has_old} old={old_fs} new_only={new_only_fs}")

            # S1 regression: len(assoc) == 1 must still honor first_killer collect / is_new=False
            md_s1 = base / "hw39_s1"
            (md_s1 / "src").mkdir(parents=True, exist_ok=True)
            t_s1 = "tests/test_a.py::test_only"
            (md_s1 / "mutmut-stats.json").write_text(
                json.dumps({
                    "tests_by_mangled_function_name": {"pkg.s_coll": [t_s1], "pkg.s_old": [t_s1]},
                    "duration_by_test": {t_s1: 0.01},
                }),
                encoding="utf-8",
            )
            (md_s1 / "src" / "a.py.meta").write_text(
                json.dumps({"exit_code_by_key": {"pkg.s_coll__mutmut_1": 1, "pkg.s_old__mutmut_1": 1}, "durations_by_key": {}}),
                encoding="utf-8",
            )
            fk_s1 = {
                "pkg.s_coll__mutmut_1": {"mutant": "pkg.s_coll__mutmut_1", "nodeid": "tests/test_a.py", "base_nodeid": "tests/test_a.py", "is_new": False, "when": "collect"},
                "pkg.s_old__mutmut_1": {"mutant": "pkg.s_old__mutmut_1", "nodeid": "tests/test_old.py::test_o", "base_nodeid": "tests/test_old.py::test_o", "is_new": False, "when": "call"},
            }
            res_s1 = ptm.collect_per_test_from_mutants_dir(md_s1, focus_new_tests=[t_s1], first_killer_by_mutant=fk_s1)
            case("H224-39-07 [r1 S1] 단일 연관(len=1) 변이도 first_killer collect·is_new=False 를 존중해 신규 미증명",
                 res_s1["mutants"]["pkg.s_coll__mutmut_1"].get("collection_error") == ["tests/test_a.py"]
                 and res_s1["mutants"]["pkg.s_coll__mutmut_1"]["killed_by"] == []
                 and res_s1["mutants"]["pkg.s_old__mutmut_1"]["killed_by"] == []
                 and res_s1["tests"][t_s1]["detected"] == [],
                 f"res={res_s1}")

            # S2 regression: partial corrupt .meta returns None instead of partial set
            wr_s2 = base / "hw37_s2"
            (wr_s2 / "mutants" / "src").mkdir(parents=True, exist_ok=True)
            (wr_s2 / "mutants" / "mutmut-stats.json").write_text(
                json.dumps({"tests_by_mangled_function_name": {"pkg.m1": [t_s1]}, "duration_by_test": {t_s1: 0.01}}),
                encoding="utf-8",
            )
            (wr_s2 / "mutants" / "src" / "a.py.meta").write_text(
                json.dumps({"exit_code_by_key": {"pkg.m1__mutmut_1": 1}}),
                encoding="utf-8",
            )
            (wr_s2 / "mutants" / "src" / "b.py.meta").write_text("{broken json", encoding="utf-8")
            got_s2 = py_ad.new_killed_associated_tests_for_mutation(
                {"_mutation_workdir": str(wr_s2)},
                {"pkg.m1__mutmut_1": {"mutant": "pkg.m1__mutmut_1", "is_new": False, "when": "call"}},
            )
            case("H224-37-02 [r1 S2] 일부 .meta 파싱 실패 시 부분 집합 대신 None 반환 (fail-closed)",
                 got_s2 is None, f"got={got_s2!r}")

        guarded("H224-39-01~06", t_hw39)

        # H224-37-01: HW-37 new test whose associated detected mutants were all killed by old tests fails early before per_test_fn
        def t_hw37() -> None:
            from unittest.mock import patch
            sys.path.insert(0, str(ROOT / "harness"))
            import run_gates as rg
            from adapters.python import adapter as py_ad

            p, pre = _make_gate_repo(base, "r37_01", admission_risk=None, slice_risk="medium")
            gp = p / "config" / "gates.toml"
            gp.write_text(gp.read_text(encoding="utf-8").replace('adapter = "fake_h219"', 'adapter = "python"'), encoding="utf-8", newline="\n")
            commit(p, "config/gates.toml", gp.read_text(encoding="utf-8"), "use python adapter")
            md = p / "mutants"
            (md / "src").mkdir(parents=True, exist_ok=True)
            (md / "stats.json").write_text(
                json.dumps({"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0}),
                encoding="utf-8",
            )
            stats = {
                "tests_by_mangled_function_name": {
                    "pkg.m1": ["tests/test_old.py::test_o", "tests/test_a.py::test_const"],
                    "pkg.m2": ["tests/test_a.py::test_fn"],
                },
                "duration_by_test": {
                    "tests/test_old.py::test_o": 0.01,
                    "tests/test_a.py::test_const": 0.01,
                    "tests/test_a.py::test_fn": 0.01,
                },
            }
            (md / "mutmut-stats.json").write_text(json.dumps(stats), encoding="utf-8")
            (md / "src" / "a.py.meta").write_text(
                json.dumps({"exit_code_by_key": {"pkg.m1__mutmut_1": 1, "pkg.m2__mutmut_1": 1}}),
                encoding="utf-8",
            )
            fk_file = md / "first_killer.jsonl"
            fk_file.write_text(
                json.dumps({"mutant": "pkg.m1__mutmut_1", "nodeid": "tests/test_old.py::test_o", "base_nodeid": "tests/test_old.py::test_o", "is_new": False, "when": "call"}) + "\n"
                + json.dumps({"mutant": "pkg.m2__mutmut_1", "nodeid": "tests/test_a.py::test_fn", "base_nodeid": "tests/test_a.py::test_fn", "is_new": True, "when": "call"}) + "\n",
                encoding="utf-8",
            )
            pt_called = False
            def fake_pt(_g, _r, _e):
                nonlocal pt_called
                pt_called = True
                return {"mode": "admission_focus", "tests": {}, "mutants": {}}

            gate = {
                "id": "G6",
                "name": "mutation",
                "kind": "mutation",
                "run": ["true"],
                "stats": ["true"],
                "stats_file": "mutants/stats.json",
                "min_score": 0.8,
                "per_test_enabled": True,
                "per_test_explicit": False,
                "per_test_slice": "WO-31",
                "_g6_admission_enabled": True,
                "_g6_admission_base": pre,
                "_g6_admission_source": f"explicit:{pre[:7]}",
                "_admission_test_scope": ["tests/test_a.py"],
                "_mutation_workdir": str(p),
            }
            fake_mut_res = {
                "counts": {"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 0},
                "first_killer_file": str(fk_file),
            }
            with patch.object(rg, "ROOT", p), patch.object(py_ad, "ROOT", p), patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "run_mutation", return_value=fake_mut_res), \
                    patch.object(py_ad, "run_per_test_mutation", side_effect=fake_pt):
                ok, detail = rg.mutation_gate(gate)
                adm = dict(rg.LAST_G6_ADMISSION or {})
            good = (
                not ok
                and not pt_called
                and adm.get("early_fail") is True
                and "test_const" in detail
                and "기존 테스트가 먼저 검출" in detail
            )
            case("H224-37-01 HW-37 연관 변이 모두 기존 검출 + 근거 없음 → per_test 전 early_fail", good,
                 f"ok={ok} pt_called={pt_called} adm={adm} detail={detail[:260]}")

        guarded("H224-37-01", t_hw37)

        # H224-44-01: HW-44 g6_running.json created during lock and removed on exit
        def t_hw44() -> None:
            from unittest.mock import patch
            sys.path.insert(0, str(ROOT / "harness"))
            import run_gates as rg
            from paths import cache_root

            p, pre = _make_gate_repo(base, "r44_01")
            ev_path = p / "reports" / "events.jsonl"
            ev_before = ev_path.read_text(encoding="utf-8") if ev_path.is_file() else ""
            meta = {"wo": "WO-44", "slice": "S-44", "target_sha": pre}
            running_p = cache_root(p) / "g6_running.json"
            seen_inside: dict | None = None
            with patch.object(rg, "ROOT", p), patch.dict(os.environ, {"HARNESS_G6_LOCK_FILE": str(base / "l44.lock")}):
                with rg._g6_machine_lock(meta):
                    if running_p.is_file():
                        seen_inside = json.loads(running_p.read_text(encoding="utf-8"))
            removed_after = not running_p.exists()
            ev_after = ev_path.read_text(encoding="utf-8") if ev_path.is_file() else ""
            ok = (
                isinstance(seen_inside, dict)
                and seen_inside.get("wo") == "WO-44"
                and seen_inside.get("slice") == "S-44"
                and seen_inside.get("target_sha") == pre
                and type(seen_inside.get("pid")) is int
                and bool(seen_inside.get("started_at"))
                and removed_after
                and ev_before == ev_after
            )
            case("H224-44-01 HW-44 _g6_machine_lock(meta) → g6_running.json 생성·삭제 · events.jsonl 무오염", ok,
                 f"inside={seen_inside} removed={removed_after}")

        guarded("H224-44-01", t_hw44)

    return rows


def main() -> int:
    rows = run_cases()
    bad = 0
    for cid, ok, detail in rows:
        print(f"{'PASS' if ok else 'FAIL'} {cid}" + (f" :: {detail}" if not ok else ""))
        if not ok:
            bad += 1
    print(f"\n합계 {len(rows) - bad}/{len(rows)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
