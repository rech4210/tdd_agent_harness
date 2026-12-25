"""WO-H219 셀프테스트: HW-30 (동적 ids 테스트 ID 경고), HW-32 (단언 없는 테스트 경고), HW-34 (위임 승인 분리 기록).

소비 저장소 호환: 임시 폴더만 사용하며 dev/ · public/ 에 의존하지 않는다.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_h200_close_evidence_cases import rev  # noqa: E402
from check_kpi_cases import PY, events as ledger, kpi_rows, make_project  # noqa: E402
from check_step_cases import T1, cls, codes, commit, git, step  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

ENV = {**os.environ, "HARNESS_LOCAL_LEDGER": "1"}


def _run(cwd: Path, *args: str, env: dict | None = None) -> tuple[int, str, str]:
    r = subprocess.run([PY, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env or ENV)
    return r.returncode, r.stdout, r.stderr


def run_cases() -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []

    def case(cid: str, ok: bool, detail: str = "") -> None:
        rows.append((cid, bool(ok), str(detail)[:400]))

    def guarded(cid: str, fn) -> None:
        try:
            fn()
        except Exception as exc:
            case(cid, False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}")

    with tempfile.TemporaryDirectory(prefix="h219-30-32-34-") as tmp:
        base = Path(tmp)

        # ── HW-30: check_mutation_test_ids dynamic ids=func ──
        def t_hw30() -> None:
            from adapters.python import adapter

            r30 = base / "r30"
            (r30 / "tests").mkdir(parents=True, exist_ok=True)
            f_dyn = r30 / "tests" / "test_dyn.py"
            f_dyn.write_text("\n".join([
                "import pytest",
                "def make_id(v):",
                '    return repr(v).encode("ascii", "backslashreplace").decode()',
                '@pytest.mark.parametrize("v", ["é"], ids=make_id)',
                "def test_x(v):",
                "    assert isinstance(v, str)",
                "",
            ]), encoding="utf-8", newline="\n")
            warns = adapter.check_mutation_test_ids(r30, ["tests/test_dyn.py"])
            case("H219-30-01 HW-30 ids=함수 백슬래시 이스케이프 노드 ID → 경고 반환",
                 bool(warns), f"warns={warns}")

            f_clean = r30 / "tests" / "test_clean.py"
            f_clean.write_text("\n".join([
                "import pytest",
                '@pytest.mark.parametrize("v", ["é"], ids=lambda v: "case_ok")',
                "def test_clean(v):",
                "    assert isinstance(v, str)",
                "",
            ]), encoding="utf-8", newline="\n")
            warns_clean = adapter.check_mutation_test_ids(r30, ["tests/test_clean.py"])
            case("H219-30-02 HW-30 [가드] ASCII ids=lambda → 경고 없음",
                 warns_clean == [], f"warns={warns_clean}")

            f_broken = r30 / "tests" / "test_broken.py"
            f_broken.write_text("\n".join([
                "import nonexistent_module_h219_xyz",
                "import pytest",
                '@pytest.mark.parametrize("v", ["한글값"])',
                "def test_b(v):",
                "    assert v",
                "",
            ]), encoding="utf-8", newline="\n")
            warns_fb = adapter.check_mutation_test_ids(r30, ["tests/test_broken.py"])
            case("H219-30-03 HW-30 수집 실패 시 AST 폴백으로 한글 리터럴 경고 유지",
                 bool(warns_fb), f"warns={warns_fb}")

            r30_addopts = base / "r30_addopts"
            (r30_addopts / "tests").mkdir(parents=True, exist_ok=True)
            (r30_addopts / "pyproject.toml").write_text(
                '[tool.pytest.ini_options]\naddopts = "-v"\n',
                encoding="utf-8",
                newline="\n",
            )
            f_v = r30_addopts / "tests" / "test_dyn_v.py"
            f_v.write_text("\n".join([
                "import pytest",
                "def make_id(v):",
                '    return repr(v).encode("ascii", "backslashreplace").decode()',
                '@pytest.mark.parametrize("v", ["é"], ids=make_id)',
                "def test_v(v):",
                "    assert isinstance(v, str)",
                "",
            ]), encoding="utf-8", newline="\n")
            warns_v = adapter.check_mutation_test_ids(r30_addopts, ["tests/test_dyn_v.py"])
            case("H219-30-04 HW-30 [회귀 B4] addopts=-v 환경에서도 동적 이스케이프 노드 ID 경고 반환",
                 bool(warns_v), f"warns={warns_v}")

        guarded("H219-30-01~04", t_hw30)

        # ── HW-32: check_assertionless_tests & GT non-blocking warning ──
        def t_hw32() -> None:
            from adapters.python import adapter

            fn = getattr(adapter, "check_assertionless_tests", None)
            if not callable(fn):
                case("H219-32-01 HW-32 adapter.check_assertionless_tests 존재", False, "missing")
                case("H219-32-02 HW-32 GT 실행 시 단언 없는 테스트 비차단 경고", False, "missing")
                return

            r32 = base / "r32"
            (r32 / "tests").mkdir(parents=True, exist_ok=True)
            tfile = r32 / "tests" / "test_a.py"
            tfile.write_text("\n".join([
                "# guards: FR-001",
                "# technique: example",
                "# checklist: C1",
                "import pytest",
                "",
                "def _check_ok(x):",
                "    assert x == 1",
                "",
                "def assert_valid(x):",
                "    return x",
                "",
                "def test_no_assert():",
                "    str(123)",
                "",
                "def test_with_assert():",
                "    assert 1 == 1",
                "",
                "def test_with_raises():",
                "    with pytest.raises(ValueError):",
                '        int("x")',
                "",
                "def test_with_helper():",
                "    _check_ok(1)",
                "",
                "def test_with_assert_helper_name():",
                "    assert_valid(1)",
                "",
            ]), encoding="utf-8", newline="\n")
            warns = fn(r32, ["tests/test_a.py"])
            joined = "\n".join(warns)
            ok_fn = (
                "test_no_assert" in joined
                and "test_with_assert " not in joined
                and "test_with_raises" not in joined
                and "test_with_helper" not in joined
                and "test_with_assert_helper_name" not in joined
            )
            case("H219-32-01 HW-32 check_assertionless_tests: 단언 없는 함수만 경고(assert·raises·도우미 제외)",
                 ok_fn, f"warns={warns}")

            # GT integration (non-blocking warning)
            p = make_project(base, "r32_gt")
            commit(p, ".gitignore", "reports/runs/\nreports/events.jsonl\nreports/gate_report.json\n__pycache__/\n", "ignore")
            gates_toml = (
                '[harness]\nadapter = "python"\n\n'
                '[[gate]]\nid = "GT"\nname = "trace"\nkind = "traceability"\n'
                'requirements = ["specs/*/spec.md"]\n'
                'decisions = ["reports/decisions.md"]\n'
                'modules = ["tests/test_*.py"]\n'
            )
            commit(p, "config/gates.toml", gates_toml, "gates")
            commit(p, "specs/001-a/spec.md", "# Spec\n\n- FR-001: ok\n", "spec")
            commit(p, "reports/decisions.md", "# Dec\n\n## D-01\n\n- ok\n", "dec")
            pre = commit(p, "tests/test_a.py", tfile.read_text(encoding="utf-8"), "tests")
            rc, out, err = _run(p, "harness/run_gates.py", "--role", "test_author", "--base", pre, "--only", "GT")
            rep = json.loads((p / "reports" / "gate_report.json").read_text(encoding="utf-8")) if (p / "reports" / "gate_report.json").is_file() else {}
            gt = next((g for g in rep.get("gates", []) if g.get("id") == "GT"), {})
            detail = str(gt.get("detail") or "")
            case("H219-32-02 HW-32 GT 실행 시 단언 없는 테스트 경고 출력 · 종료 0(비차단)",
                 rc == 0 and gt.get("passed") is True and "test_no_assert" in detail,
                 f"rc={rc} detail={detail[:260]} err={err[-160:]}")

        guarded("H219-32-01~02", t_hw32)

        # ── HW-34: mark.py --delegated & kpi.py split ──
        def t_hw34() -> None:
            p = make_project(base, "r34")
            commit(p, ".gitignore", "reports/\n__pycache__/\n", "ignore")
            commit(p, "config/gates.toml", '[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\n', "gates")
            commit(p, "config/slices.toml", '[slice.WO-34]\ntitle = "s"\nfiles = ["src/a.py"]\n', "slices")
            commit(p, "config/test_lock.json", "{}\n", "lock")
            git(p, "tag", "-a", "wo34-base", "-m", "base")

            # pair with --delegated
            rc_s, _, err_s = _run(p, "harness/mark.py", "wait-start", "H3", "--wo", "WO-34", "--delegated")
            rc_e, _, err_e = _run(p, "harness/mark.py", "wait-end", "H3", "--wo", "WO-34", "--decisions", "1", "--delegated")
            evs = [e for e in ledger(p) if e.get("wo") == "WO-34" and e.get("kind") in ("human_wait_start", "human_wait_end")]
            case("H219-34-01 HW-34 mark.py wait-start/wait-end --delegated → delegated: true 기록",
                 rc_s == 0 and rc_e == 0 and len(evs) == 2 and all(e.get("delegated") is True for e in evs),
                 f"rc=({rc_s},{rc_e}) err={err_s}{err_e} evs={evs}")

            # standalone wait-end --delegated
            rc_solo, _, err_solo = _run(p, "harness/mark.py", "wait-end", "H3", "--wo", "WO-34b", "--decisions", "1", "--delegated")
            case("H219-34-02 HW-34 mark.py wait-end --delegated 단독 호출(wait-start 없음) 허용",
                 rc_solo == 0, f"rc={rc_solo} err={err_solo}")

            # guard: wait-end without --delegated and without wait-start fails exit 2
            rc_bad, _, _ = _run(p, "harness/mark.py", "wait-end", "H3", "--wo", "WO-34c", "--decisions", "1")
            case("H219-34-03 HW-34 [가드] --delegated 없는 단독 wait-end → 종료 2 유지",
                 rc_bad == 2, f"rc={rc_bad}")

            # step.py D4 accepts delegated H3
            evs_step = [
                {"ts": "2026-12-22T00:00:00Z", "kind": "wo_class", "wo": "WO-34", "tier": "T2", "risk": "low", "basis": "prospective", "confirmed_by": "lead"},
                {"ts": "2026-12-22T00:00:30Z", "kind": "review_run", "wo": "WO-34", "round": 1, "contract_defects": 0, "new_defects": 0, "scope": "tests", "head": "x"},
                {"ts": "2026-12-22T00:01:00Z", "kind": "test_lock", "wo": "WO-34"},
                {"ts": "2026-12-22T00:02:00Z", "kind": "human_wait_end", "wo": "WO-34", "stage": "H3", "decisions": 1, "delegated": True},
            ]
            # Write directly to reports/events.jsonl
            (p / "reports" / "events.jsonl").write_text(
                "\n".join(json.dumps(e) for e in evs_step) + "\n", encoding="utf-8", newline="\n"
            )
            rc_d4, d4, out_d4 = step(p, "--slice", "WO-34", "--check", "delegate")
            case("H219-34-04 HW-34 step.py D4: 위임된 H3 로 통과",
                 rc_d4 == 0 and "D4" not in codes(d4), f"rc={rc_d4} codes={codes(d4)} out={out_d4[:200]}")

            # kpi.py splits human vs delegated
            kpi_evs = [
                # Delegated-only WO-34
                {"ts": "2026-12-22T00:00:00Z", "kind": "human_wait_start", "wo": "WO-34", "stage": "H3", "delegated": True},
                {"ts": "2026-12-22T00:00:01Z", "kind": "human_wait_end", "wo": "WO-34", "stage": "H3", "decisions": 1, "delegated": True},
                {"ts": "2026-12-22T00:00:02Z", "kind": "test_lock", "wo": "WO-34", "head": "abc1234"},
                # Mixed WO-35: 1 human (10m, 2 dec) + 1 delegated (1s, 1 dec)
                {"ts": "2026-12-22T00:10:00Z", "kind": "human_wait_start", "wo": "WO-35", "stage": "H3"},
                {"ts": "2026-12-22T00:20:00Z", "kind": "human_wait_end", "wo": "WO-35", "stage": "H3", "decisions": 2},
                {"ts": "2026-12-22T00:21:00Z", "kind": "human_wait_start", "wo": "WO-35", "stage": "H3", "delegated": True},
                {"ts": "2026-12-22T00:21:01Z", "kind": "human_wait_end", "wo": "WO-35", "stage": "H3", "decisions": 1, "delegated": True},
            ]
            (p / "reports" / "events.jsonl").write_text(
                "\n".join(json.dumps(e) for e in kpi_evs) + "\n", encoding="utf-8", newline="\n"
            )
            rc_k, out_k, err_k = _run(p, "harness/kpi.py")
            rc_t, out_t, _ = _run(p, "harness/kpi.py", "--timing")
            wrows = kpi_rows(p) if rc_k == 0 else {}
            r34 = wrows.get("WO-34", {})
            r35 = wrows.get("WO-35", {})
            kpi_md = (p / "reports" / "kpi.md").read_text(encoding="utf-8") if (p / "reports" / "kpi.md").is_file() else ""
            timing_md = (p / "reports" / "tdd-timing.md").read_text(encoding="utf-8") if (p / "reports" / "tdd-timing.md").is_file() else ""
            ok_kpi = (
                rc_k == 0
                and r34.get("막힌 지점 수") == "0"
                and r34.get("결정 수") == "0"
                and "1" in str(r34.get("위임 승인") or "")
                and r35.get("막힌 지점 수") == "1"
                and r35.get("결정 수") == "2"
                and (r35.get("사람 대기(분, 자동)") or "").startswith("10.0")
                and "1" in str(r35.get("위임 승인") or "")
                and "위임(lead)" in kpi_md
                and rc_t == 0 and "위임 승인" in timing_md
            )
            case("H219-34-05 HW-34 kpi.py: 위임 승인을 사람 대기·결정 수에서 분리 집계 · approvals/timing 표시",
                 ok_kpi, f"rc=({rc_k},{rc_t}) r34={r34} r35={r35} err={err_k[-160:]}")

            # B5a: mark.py interleaved human wait-start + standalone delegated wait-end + human wait-end
            rc_ms, _, err_ms = _run(p, "harness/mark.py", "wait-start", "H3", "--wo", "WO-35i")
            rc_md, _, err_md = _run(p, "harness/mark.py", "wait-end", "H3", "--wo", "WO-35i", "--decisions", "1", "--delegated")
            rc_me, _, err_me = _run(p, "harness/mark.py", "wait-end", "H3", "--wo", "WO-35i", "--decisions", "2")
            case("H219-34-06 HW-34 [회귀 B5a] 열린 사람 대기 중 단독 wait-end --delegated 가 사람 큐를 빼앗지 않음",
                 rc_ms == 0 and rc_md == 0 and rc_me == 0,
                 f"rc=({rc_ms},{rc_md},{rc_me}) err={err_ms}{err_md}{err_me}")

            # B5b: kpi.py interleaved human + standalone delegated on same (wo, stage)
            inter_evs = [
                {"ts": "2026-12-22T00:00:00Z", "kind": "human_wait_start", "wo": "WO-35i", "stage": "H3"},
                {"ts": "2026-12-22T00:05:00Z", "kind": "human_wait_end", "wo": "WO-35i", "stage": "H3", "decisions": 1, "delegated": True},
                {"ts": "2026-12-22T00:30:00Z", "kind": "human_wait_end", "wo": "WO-35i", "stage": "H3", "decisions": 2},
            ]
            (p / "reports" / "events.jsonl").write_text(
                "\n".join(json.dumps(e) for e in inter_evs) + "\n", encoding="utf-8", newline="\n"
            )
            rc_ki, _, err_ki = _run(p, "harness/kpi.py")
            wrows_i = kpi_rows(p) if rc_ki == 0 else {}
            r35i = wrows_i.get("WO-35i", {})
            ok_inter = (
                rc_ki == 0
                and r35i.get("사람 대기(분, 자동)") == "30.0"
                and r35i.get("막힌 지점 수") == "1"
                and r35i.get("결정 수") == "2"
                and r35i.get("위임 승인") == "1건 (결정 1)"
            )
            case("H219-34-07 HW-34 [회귀 B5b] 교차된 단독 위임 종료 시 사람 대기(30.0)·막힌 지점(1)·결정(2)·위임(1건 (결정 1)) 분리 정확",
                 ok_inter, f"rc={rc_ki} r35i={r35i} err={err_ki[-160:]}")

            # H239-B01: wait-start (no --delegated) + wait-end --delegated on same (WO, H3) + normal H9
            mix_evs = [
                {"ts": "2026-12-24T10:39:59Z", "kind": "human_wait_start", "wo": "WO-13", "stage": "H3"},
                {"ts": "2026-12-24T10:39:59Z", "kind": "human_wait_end", "wo": "WO-13", "stage": "H3", "decisions": 3, "delegated": True},
                {"ts": "2026-12-24T10:40:00Z", "kind": "test_lock", "wo": "WO-13", "head": "abc1234"},
                {"ts": "2026-12-24T10:55:59Z", "kind": "human_wait_start", "wo": "WO-13", "stage": "H9"},
                {"ts": "2026-12-24T10:56:59Z", "kind": "human_wait_end", "wo": "WO-13", "stage": "H9", "decisions": 1},
            ]
            (p / "reports" / "events.jsonl").write_text(
                "\n".join(json.dumps(e) for e in mix_evs) + "\n", encoding="utf-8", newline="\n"
            )
            rc_km, _, err_km = _run(p, "harness/kpi.py")
            rc_tm, _, err_tm = _run(p, "harness/kpi.py", "--timing")
            wrows_m = kpi_rows(p) if rc_km == 0 else {}
            r13 = wrows_m.get("WO-13", {})
            kpi_md_m = (p / "reports" / "kpi.md").read_text(encoding="utf-8") if (p / "reports" / "kpi.md").is_file() else ""
            timing_md_m = (p / "reports" / "tdd-timing.md").read_text(encoding="utf-8") if (p / "reports" / "tdd-timing.md").is_file() else ""
            h3_rows = [ln for ln in timing_md_m.splitlines() if ln.startswith("| WO-13 |") and "| H3 |" in ln]
            h9_rows = [ln for ln in timing_md_m.splitlines() if ln.startswith("| WO-13 |") and "| H9 |" in ln]
            ok_mix = (
                rc_km == 0
                and rc_tm == 0
                and r13.get("위임 승인") == "1건 (결정 3)"
                and r13.get("사람 대기(분, 자동)") == "1.0"
                and r13.get("막힌 지점 수") == "1"
                and r13.get("결정 수") == "1"
                and "위임(lead)" in kpi_md_m
                and len(h3_rows) == 1 and "| 위임 승인 |" in h3_rows[0]
                and len(h9_rows) == 1 and "| 사람 대기 |" in h9_rows[0]
            )
            case(
                "H239-B01 wait-start(일반) + wait-end(--delegated): 위임 승인 1줄 병합 · 사람 대기(H9) 보존",
                ok_mix,
                f"rc=({rc_km},{rc_tm}) r13={r13} h3={h3_rows} h9={h9_rows} err={err_km}{err_tm}",
            )

            # H243-D01: delegated 1-liner passes delegate check and adds zero human wait time in KPI
            p_del = make_project(base, "r34_h243")
            commit(p_del, ".gitignore", "reports/\n__pycache__/\n", "ignore")
            commit(p_del, "config/gates.toml", '[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\n', "gates")
            commit(p_del, "config/slices.toml", '[slice.WO-34d]\ntitle = "s"\nfiles = ["src/a.py"]\nrisk = "low"\n', "slices")
            commit(p_del, "config/test_lock.json", "{}\n", "lock")
            git(p_del, "tag", "-a", "wo34d-base", "-m", "base")
            del_pre = [
                {"ts": "2026-12-25T00:00:00Z", "kind": "wo_class", "wo": "WO-34d", "tier": "T2", "risk": "low", "basis": "prospective", "confirmed_by": "lead"},
                {"ts": "2026-12-25T00:00:30Z", "kind": "review_run", "wo": "WO-34d", "round": 1, "contract_defects": 0, "new_defects": 0, "scope": "tests", "head": "x"},
                {"ts": "2026-12-25T00:01:00Z", "kind": "test_lock", "wo": "WO-34d", "head": "abc1234"},
            ]
            (p_del / "reports" / "events.jsonl").write_text(
                "\n".join(json.dumps(e) for e in del_pre) + "\n", encoding="utf-8", newline="\n"
            )
            rc_1l, _, err_1l = _run(p_del, "harness/mark.py", "wait-end", "H3", "--wo", "WO-34d", "--decisions", "1", "--delegated")
            rc_1d, d_1d, out_1d = step(p_del, "--slice", "WO-34d", "--check", "delegate")
            rc_1k, _, err_1k = _run(p_del, "harness/kpi.py")
            wrows_1l = kpi_rows(p_del) if rc_1k == 0 else {}
            r34d = wrows_1l.get("WO-34d", {})
            case(
                "H243-D01 위임 한 줄(wait-end H3 --delegated) → delegate 통과 · 사람 대기 0(기록 없음) · 위임 승인 1건",
                rc_1l == 0 and rc_1d == 0 and "D4" not in codes(d_1d) and rc_1k == 0
                and r34d.get("사람 대기(분, 자동)") == "기록 없음"
                and r34d.get("막힌 지점 수") == "0"
                and r34d.get("결정 수") == "0"
                and r34d.get("위임 승인") == "1건 (결정 1)",
                f"rc=({rc_1l},{rc_1d},{rc_1k}) r34d={r34d} err={err_1l}{err_1k} out={out_1d[:180]}",
            )

        guarded("H219-34-01~07", t_hw34)

        # ── HW-48 / HW-47: passed-gate warning stdout visibility & incremental skip reason ──
        def t_hw48() -> None:
            # H226-48-01: GT pass with non-ASCII parametrize ID prints warning line on stdout
            p1 = make_project(base, "r48_ko")
            commit(p1, ".gitignore", "reports/runs/\nreports/events.jsonl\nreports/gate_report.json\n__pycache__/\n", "ignore")
            gt_toml = (
                '[harness]\nadapter = "python"\n\n'
                '[[gate]]\nid = "GT"\nname = "trace"\nkind = "traceability"\n'
                'requirements = ["specs/*/spec.md"]\n'
                'decisions = ["reports/decisions.md"]\n'
                'modules = ["tests/test_*.py"]\n'
            )
            commit(p1, "config/gates.toml", gt_toml, "gates")
            commit(p1, "specs/001-a/spec.md", "# Spec\n\n- FR-001: ok\n", "spec")
            commit(p1, "reports/decisions.md", "# Dec\n\n## D-01\n\n- ok\n", "dec")
            ko_src = "\n".join([
                "# guards: FR-001",
                "# technique: example",
                "# checklist: C1",
                "import pytest",
                "",
                '@pytest.mark.parametrize("v", ["한글"])',
                "def test_ko(v):",
                "    assert v",
                "",
            ])
            pre1 = commit(p1, "tests/test_ko.py", ko_src, "tests")
            rc1, out1, err1 = _run(p1, "harness/run_gates.py", "--role", "test_author", "--base", pre1, "--only", "GT")
            out1_lines = out1.splitlines()
            case("H226-48-01 HW-48 통과한 GT 의 비ASCII 테스트 ID 경고가 stdout 에 표시됨",
                 rc1 == 0 and any(ln.startswith("GT PASS") for ln in out1_lines) and any(ln.startswith("  경고:") for ln in out1_lines),
                 f"rc={rc1} out={out1[:300]} err={err1[-160:]}")

            # H226-48-02: clean ASCII test only -> GT PASS and NO warning line
            p2 = make_project(base, "r48_ok")
            commit(p2, ".gitignore", "reports/runs/\nreports/events.jsonl\nreports/gate_report.json\n__pycache__/\n", "ignore")
            commit(p2, "config/gates.toml", gt_toml, "gates")
            commit(p2, "specs/001-a/spec.md", "# Spec\n\n- FR-001: ok\n", "spec")
            commit(p2, "reports/decisions.md", "# Dec\n\n## D-01\n\n- ok\n", "dec")
            ok_src = "\n".join([
                "# guards: FR-001",
                "# technique: example",
                "# checklist: C1",
                "import pytest",
                "",
                '@pytest.mark.parametrize("v", ["ascii_ok"])',
                "def test_ok(v):",
                "    assert v == 'ascii_ok'",
                "",
            ])
            pre2 = commit(p2, "tests/test_ok.py", ok_src, "tests")
            rc2, out2, err2 = _run(p2, "harness/run_gates.py", "--role", "test_author", "--base", pre2, "--only", "GT")
            out2_lines = out2.splitlines()
            case("H226-48-02 HW-48 [가드] 정상 ASCII 테스트 GT PASS 시 stdout 에 경고 줄 없음",
                 rc2 == 0 and any(ln.startswith("GT PASS") for ln in out2_lines) and not any("경고:" in ln for ln in out2_lines),
                 f"rc={rc2} out={out2[:300]} err={err2[-160:]}")

            # H226-48-03: 7 warning lines in passed gate -> first 5 + overflow line (gate_report & feedback_report)
            p3 = make_project(base, "r48_cap")
            commit(p3, ".gitignore", "reports/\n__pycache__/\n", "ignore")
            py_posix = Path(PY).as_posix()
            warn_script = "for i in range(1, 8): print('경고: 항목 ' + str(i))"
            cap_toml = (
                '[harness]\nadapter = "python"\nfeedback_gates = ["GW"]\n\n'
                '[[gate]]\nid = "GW"\nname = "warn"\n'
                f'cmd = ["{py_posix}", "-c", "{warn_script}"]\n'
            )
            pre3 = commit(p3, "config/gates.toml", cap_toml, "gates")
            rc3, out3, err3 = _run(p3, "harness/run_gates.py", "--role", "test_author", "--base", pre3, "--only", "GW")
            lns3 = out3.splitlines()
            expected_5 = [f"  경고: 항목 {i}" for i in range(1, 6)]
            ok3_norm = (
                rc3 == 0
                and any(ln.startswith("GW PASS") for ln in lns3)
                and all(e in lns3 for e in expected_5)
                and "  경고: 항목 6" not in lns3
                and "  경고: 항목 7" not in lns3
                and "  ... 외 2건 (전체: reports/gate_report.json)" in lns3
            )
            rc3f, out3f, err3f = _run(p3, "harness/run_gates.py", "--role", "test_author", "--base", pre3, "--feedback")
            lns3f = out3f.splitlines()
            ok3_fb = (
                rc3f == 0
                and any(ln.startswith("GW PASS") for ln in lns3f)
                and all(e in lns3f for e in expected_5)
                and "  경고: 항목 6" not in lns3f
                and "  경고: 항목 7" not in lns3f
                and "  ... 외 2건 (전체: reports/feedback_report.json)" in lns3f
            )
            case("H226-48-03 HW-48 통과 게이트 경고 7건 → 상위 5건 + 외 2건 안내(gate_report/feedback_report)",
                 ok3_norm and ok3_fb,
                 f"rc=({rc3},{rc3f}) out3={out3[:220]} out3f={out3f[:220]} err={err3}{err3f}"[:400])

            # H226-47-04: mutation_gate incremental_skip_reason without 경고: prefix
            from types import SimpleNamespace
            harness_dir = str(ROOT / "harness")
            if harness_dir not in sys.path:
                sys.path.insert(0, harness_dir)
            import run_gates  # noqa: E402

            skip_reason = "예상 밖의 무시 파일: extra.bin"
            expected_line = f"증분 재사용 안 함: {skip_reason}"
            mock_gate = {"id": "G6", "name": "mut", "kind": "mutation", "min_score": 0.5}
            old_adapter, old_root = run_gates.ADAPTER, run_gates.ROOT
            try:
                run_gates.ROOT = p2
                run_gates.ADAPTER = SimpleNamespace(
                    run_mutation=lambda g, r, e: {
                        "counts": {"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 0},
                        "incremental_skip_reason": skip_reason,
                    },
                    check_mutation_test_ids=lambda root, **kw: [],
                )
                passed_m, detail_m = run_gates.mutation_gate(mock_gate)
                m_lines = detail_m.splitlines()
                warn_m = run_gates._extract_warning_lines(detail_m)

                run_gates.ADAPTER = SimpleNamespace(
                    run_mutation=lambda g, r, e: {
                        "counts": {"total": 2, "killed": 0, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 2},
                        "incremental_skip_reason": skip_reason,
                    },
                    check_mutation_test_ids=lambda root, **kw: [],
                )
                passed_s, detail_s = run_gates.mutation_gate(mock_gate)
                s_lines = detail_s.splitlines()
                warn_s = run_gates._extract_warning_lines(detail_s)

                no_cache_reason = "--no-g6-cache 옵션"
                no_cache_line = f"증분 재사용 안 함: {no_cache_reason}"
                run_gates.ADAPTER = SimpleNamespace(
                    run_mutation=lambda g, r, e: {
                        "counts": {"total": 2, "killed": 0, "survived": 0, "timeout": 0, "no_tests": 2, "suspicious": 0},
                        "incremental_skip_reason": no_cache_reason,
                    },
                    check_mutation_test_ids=lambda root, **kw: [],
                )
                passed_nt, detail_nt = run_gates.mutation_gate(mock_gate)
                nt_lines = detail_nt.splitlines()
                warn_nt = run_gates._extract_warning_lines(detail_nt)

                run_gates.ADAPTER = SimpleNamespace(
                    run_mutation=lambda g, r, e: {
                        "counts": {"total": 0, "killed": 0, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 0},
                        "incremental_skip_reason": no_cache_reason,
                    },
                    check_mutation_test_ids=lambda root, **kw: [],
                )
                passed_z, detail_z = run_gates.mutation_gate(mock_gate)
                z_lines = detail_z.splitlines()
                warn_z = run_gates._extract_warning_lines(detail_z)
            finally:
                run_gates.ADAPTER = old_adapter
                run_gates.ROOT = old_root

            ok47 = (
                passed_m is True
                and expected_line in m_lines
                and warn_m == []
                and not any(ln.strip().startswith("경고:") for ln in m_lines)
                and passed_s is False
                and expected_line in s_lines
                and warn_s == []
                and passed_nt is False
                and nt_lines == ["변이 전 테스트가 실패한다 — G2 를 먼저 통과시킬 것", no_cache_line]
                and warn_nt == []
                and passed_z is False
                and z_lines == ["변이가 0개다. 대상 경로 설정을 확인할 것", no_cache_line]
                and warn_z == []
            )
            case("H226-47-04 HW-47 mutation_gate incremental_skip_reason 출력(경고 접두 없음 · 판정 불변)",
                 ok47, f"passed=({passed_m},{passed_s},{passed_nt},{passed_z}) nt={nt_lines} z={z_lines}")

        guarded("H226-48/47", t_hw48)

        # ── HW-42: survived mutant classification (display-only, fail-closed, C9 unchanged) ──
        def t_hw42() -> None:
            from types import SimpleNamespace
            harness_dir = str(ROOT / "harness")
            if harness_dir not in sys.path:
                sys.path.insert(0, harness_dir)
            import run_gates  # noqa: E402

            def _make_sample_records() -> list[dict]:
                return [
                    {
                        "id": "src.calc.x_add__mutmut_1",
                        "file": "src/calc.py",
                        "func": "add",
                        "change_sig": "- return a + b\n+ return a - b",
                        "func_body_hash": "hash_v1_same",
                        "preview": "- return a + b -> + return a - b",
                    },
                    {
                        "id": "src.calc.x_mul__mutmut_3",
                        "file": "src/calc.py",
                        "func": "mul",
                        "change_sig": "- return a * b\n+ return a / b",
                        "func_body_hash": "hash_v2_changed",
                        "preview": "- return a * b -> + return a / b",
                    },
                    {
                        "id": "src.calc.x_sub__mutmut_2",
                        "file": "src/calc.py",
                        "func": "sub",
                        "change_sig": "- return a - b\n+ return a + b",
                        "func_body_hash": "hash_v3_new",
                        "preview": "- return a - b -> + return a + b",
                    },
                ]

            mock_gate = {"id": "G6", "name": "mut", "kind": "mutation", "min_score": 0.5}
            counts_3 = {"total": 10, "killed": 7, "survived": 3, "timeout": 0, "no_tests": 0, "suspicious": 0}
            old_adapter, old_root, old_runs = run_gates.ADAPTER, run_gates.ROOT, run_gates.RUNS

            # H227-42-04: missing runs/ dir, corrupt JSON, and suspicious > 0 prior run -> all ignored (fail-closed)
            p42_fc = base / "r42_fc"
            p42_fc.mkdir(parents=True, exist_ok=True)
            try:
                run_gates.ROOT = p42_fc
                run_gates.RUNS = p42_fc / "reports" / "runs"
                run_gates.ADAPTER = SimpleNamespace(
                    run_mutation=lambda g, r, e: {"counts": dict(counts_3)},
                    check_mutation_test_ids=lambda root, **kw: [],
                    collect_survived_mutants=lambda g: _make_sample_records(),
                )
                # (a) missing runs/ directory
                passed_a, detail_a = run_gates.mutation_gate(mock_gate)
                recs_a = list(run_gates.LAST_G6_SURVIVED_RECORDS or [])
                sum_a = dict(run_gates.LAST_G6_SURVIVED_SUMMARY or {})

                # (b) corrupt JSON + suspicious > 0 prior run
                runs_fc = p42_fc / "reports" / "runs"
                runs_fc.mkdir(parents=True, exist_ok=True)
                (runs_fc / "20261220T000000Z_WO-1_implementer.json").write_text(
                    "{corrupt json survived_records", encoding="utf-8", newline="\n"
                )
                susp_doc = {
                    "wo": "WO-SUSP",
                    "started_at": "2026-12-21T00:00:00Z",
                    "gates": [
                        {
                            "id": "G6",
                            "mutation": {"total": 10, "killed": 7, "survived": 3, "timeout": 0, "no_tests": 0, "excluded": 0, "suspicious": 1},
                            "survived_records": _make_sample_records(),
                        }
                    ],
                }
                (runs_fc / "20261221T000000Z_WO-SUSP_implementer.json").write_text(
                    json.dumps(susp_doc, ensure_ascii=False), encoding="utf-8", newline="\n"
                )
                passed_b, detail_b = run_gates.mutation_gate(mock_gate)
                recs_b = list(run_gates.LAST_G6_SURVIVED_RECORDS or [])
                sum_b = dict(run_gates.LAST_G6_SURVIVED_SUMMARY or {})
            finally:
                run_gates.ADAPTER, run_gates.ROOT, run_gates.RUNS = old_adapter, old_root, old_runs

            ok42_04 = (
                passed_a is True
                and len(recs_a) == 3
                and all(r.get("status") == "new" and r.get("prev_run") is None for r in recs_a)
                and sum_a == {"total": 3, "new": 3, "seen_before": 0, "body_changed": 0}
                and "새로 볼 것 (3개):" in detail_a
                and "이전에도 생존 (0개):" in detail_a
                and passed_b is True
                and len(recs_b) == 3
                and all(r.get("status") == "new" and r.get("prev_run") is None for r in recs_b)
                and sum_b == {"total": 3, "new": 3, "seen_before": 0, "body_changed": 0}
                and "WO-SUSP" not in detail_b
            )
            # (c) strict fail-closed matrix on mutation / suspicious types (r1 finding #1)
            matrix_results: dict[str, bool] = {}
            bad_mutations = [
                ("missing", None, False),
                ("str_mut", "invalid", True),
                ("susp_str", {"total": 10, "killed": 7, "survived": 3, "timeout": 0, "no_tests": 0, "excluded": 0, "suspicious": "1"}, True),
                ("susp_float", {"total": 10, "killed": 7, "survived": 3, "timeout": 0, "no_tests": 0, "excluded": 0, "suspicious": 1.0}, True),
                ("susp_bool", {"total": 10, "killed": 7, "survived": 3, "timeout": 0, "no_tests": 0, "excluded": 0, "suspicious": True}, True),
                ("susp_int1", {"total": 10, "killed": 7, "survived": 3, "timeout": 0, "no_tests": 0, "excluded": 0, "suspicious": 1}, True),
                ("susp_none", {"total": 10, "killed": 7, "survived": 3, "timeout": 0, "no_tests": 0, "excluded": 0, "suspicious": None}, True),
            ]
            for label, mut_val, include_key in bad_mutations:
                m_dir = base / f"r42_m_{label}" / "reports" / "runs"
                m_dir.mkdir(parents=True, exist_ok=True)
                g6_entry: dict = {"id": "G6", "survived_records": _make_sample_records()}
                if include_key:
                    g6_entry["mutation"] = mut_val
                doc_m = {"wo": f"WO-{label}", "started": "2026-12-23T00:00:00Z", "gates": [g6_entry]}
                (m_dir / "20261223T000000Z_bad_implementer.json").write_text(
                    json.dumps(doc_m, ensure_ascii=False), encoding="utf-8", newline="\n"
                )
                idx_m = run_gates._load_prior_survived_index(m_dir)
                matrix_results[label] = (idx_m == {})

            ok_mut_dir = base / "r42_m_ok6" / "reports" / "runs"
            ok_mut_dir.mkdir(parents=True, exist_ok=True)
            doc_ok6 = {
                "wo": "WO-OK6",
                "started": "2026-12-23T00:00:00Z",
                "gates": [
                    {
                        "id": "G6",
                        "mutation": {"total": 10, "killed": 7, "survived": 3, "timeout": 0, "no_tests": 0, "excluded": 0},
                        "survived_records": _make_sample_records(),
                    }
                ],
            }
            (ok_mut_dir / "20261223T000000Z_ok6_implementer.json").write_text(
                json.dumps(doc_ok6, ensure_ascii=False), encoding="utf-8", newline="\n"
            )
            idx_ok6 = run_gates._load_prior_survived_index(ok_mut_dir)
            matrix_results["valid_6field"] = (len(idx_ok6) == 3)

            ok42_04 = ok42_04 and all(matrix_results.values())
            case("H227-42-04 HW-42 runs/ 부재 · 손상 JSON · 비정상 mutation/suspicious 무시(fail-closed) · 6필드 정상 수용",
                 ok42_04, f"sum_a={sum_a} sum_b={sum_b} matrix={matrix_results}")

            # H227-42-05: matching hash -> 이전에도 생존, changed hash -> 주변 코드 바뀜 inside 새로 볼 것, fact-only wording
            p42_cls = base / "r42_cls"
            runs_cls = p42_cls / "reports" / "runs"
            runs_cls.mkdir(parents=True, exist_ok=True)
            prior_old = {
                "wo": "WO-OLD",
                "started_at": "2026-12-20T01:02:03Z",
                "gates": [
                    {
                        "id": "G6",
                        "mutation": {"total": 10, "killed": 8, "survived": 2, "timeout": 0, "no_tests": 0, "excluded": 0},
                        "survived_records": [
                            {
                                "id": "src.calc.x_add__mutmut_9",
                                "file": "src/calc.py",
                                "func": "add",
                                "change_sig": "- return a + b\n+ return a - b",
                                "func_body_hash": "hash_v1_same",
                            },
                            {
                                "id": "src.calc.x_mul__mutmut_7",
                                "file": "src/calc.py",
                                "func": "mul",
                                "change_sig": "- return a * b\n+ return a / b",
                                "func_body_hash": "hash_v2_old",
                            },
                        ],
                    }
                ],
            }
            (runs_cls / "20261220T010203Z_WO-OLD_implementer.json").write_text(
                json.dumps(prior_old, ensure_ascii=False), encoding="utf-8", newline="\n"
            )
            try:
                run_gates.ROOT = p42_cls
                run_gates.RUNS = runs_cls
                run_gates.ADAPTER = SimpleNamespace(
                    run_mutation=lambda g, r, e: {"counts": dict(counts_3)},
                    check_mutation_test_ids=lambda root, **kw: [],
                    collect_survived_mutants=lambda g: _make_sample_records(),
                )
                passed_c, detail_c = run_gates.mutation_gate(mock_gate)
                recs_c = list(run_gates.LAST_G6_SURVIVED_RECORDS or [])
                sum_c = dict(run_gates.LAST_G6_SURVIVED_SUMMARY or {})
                warn_c = run_gates._extract_warning_lines(detail_c)
            finally:
                run_gates.ADAPTER, run_gates.ROOT, run_gates.RUNS = old_adapter, old_root, old_runs

            idx_new = detail_c.find("새로 볼 것 (2개):")
            idx_seen = detail_c.find("이전에도 생존 (1개):")
            idx_bc = detail_c.find("주변 코드 바뀜 (이전 판정 WO-OLD(2026-12-20T01:02:03)에서도 생존)")
            idx_prev = detail_c.find("이전 판정 WO-OLD(2026-12-20T01:02:03)에서도 생존", idx_seen if idx_seen >= 0 else 0)
            cls_block = detail_c[detail_c.find("[생존 변이 분류]"):] if "[생존 변이 분류]" in detail_c else ""
            ok42_05 = (
                passed_c is True
                and sum_c == {"total": 3, "new": 2, "seen_before": 1, "body_changed": 1}
                and len(recs_c) == 3
                and [r.get("status") for r in recs_c] == ["body_changed", "new", "seen_before"]
                and "[생존 변이 분류] 전체 3개 (새로 볼 것 2개 · 이전에도 생존 1개)" in detail_c
                and 0 <= idx_new < idx_bc < idx_seen < idx_prev
                and "[기판단]" not in cls_block
                and "동등" not in cls_block
                and "경고:" not in cls_block
                and warn_c == []
            )
            # Duplicate collision defense-in-depth + "started" key without trailing "_" (r1 #2, #3)
            dup_rec_1 = {
                "id": "src.calc.x_dup__mutmut_1",
                "file": "src/calc.py",
                "func": "dup",
                "change_sig": "@@ -2 +2 @@\n- return x + 1\n+ return x - 1",
                "func_body_hash": "hash_dup",
                "preview": "- return x + 1 -> + return x - 1",
            }
            dup_rec_2 = {**dup_rec_1, "id": "src.calc.x_dup__mutmut_2"}
            runs_dup1 = base / "r42_dup1" / "reports" / "runs"
            runs_dup1.mkdir(parents=True, exist_ok=True)
            doc_started = {
                "wo": "WO-START",
                "started": "2026-12-23T00:58:50Z",
                "gates": [
                    {
                        "id": "G6",
                        "mutation": {"total": 5, "killed": 4, "survived": 1, "timeout": 0, "no_tests": 0, "excluded": 0},
                        "survived_records": [dup_rec_1],
                    }
                ],
            }
            (runs_dup1 / "20261223T005850Z_WO-START_implementer.json").write_text(
                json.dumps(doc_started, ensure_ascii=False), encoding="utf-8", newline="\n"
            )
            idx_dup1 = run_gates._load_prior_survived_index(runs_dup1)
            new_d1, seen_d1 = run_gates._classify_survived_mutants([dup_rec_1, dup_rec_2], idx_dup1)
            started_label = next(iter(idx_dup1.values()), {}).get("run") if idx_dup1 else ""

            # 2 prior duplicates in same run vs 1 current -> ambiguous -> new_to_review
            runs_dup2 = base / "r42_dup2" / "reports" / "runs"
            runs_dup2.mkdir(parents=True, exist_ok=True)
            doc_dup2 = {
                "wo": "WO-STEM",
                "gates": [
                    {
                        "id": "G6",
                        "mutation": {"total": 5, "killed": 3, "survived": 2, "timeout": 0, "no_tests": 0, "excluded": 0},
                        "survived_records": [dup_rec_1, dup_rec_2],
                    }
                ],
            }
            (runs_dup2 / "2026-12-23T005850Z_WO-STEM_implementer.json").write_text(
                json.dumps(doc_dup2, ensure_ascii=False), encoding="utf-8", newline="\n"
            )
            idx_dup2 = run_gates._load_prior_survived_index(runs_dup2)
            new_d2, seen_d2 = run_gates._classify_survived_mutants([dup_rec_1], idx_dup2)
            stem_label = next(iter(idx_dup2.values()), {}).get("run") if idx_dup2 else ""

            ok_r1_ext = (
                started_label == "WO-START(2026-12-23T00:58:50)"
                and stem_label == "WO-STEM(2026-12-23T005850Z)"
                and len(new_d1) == 2 and len(seen_d1) == 0
                and all(x.get("status") == "new" and x.get("prev_run") is None for x in new_d1)
                and len(new_d2) == 1 and len(seen_d2) == 0
                and new_d2[0].get("status") == "new" and new_d2[0].get("prev_run") is None
            )
            # Same-second run file ordering regression (r2 finding: <base>.json < <base>-2.json < <base>-10.json)
            def _write_run_doc(target_dir: Path, fname: str, wo: str, started: str, recs: list[dict]) -> None:
                doc_s = {
                    "wo": wo,
                    "started": started,
                    "gates": [
                        {
                            "id": "G6",
                            "mutation": {"total": 5, "killed": max(0, 5 - len(recs)), "survived": len(recs), "timeout": 0, "no_tests": 0, "excluded": 0},
                            "survived_records": recs,
                        }
                    ],
                }
                (target_dir / fname).write_text(json.dumps(doc_s, ensure_ascii=False), encoding="utf-8", newline="\n")

            # Case A: unique (.json) -> dup (-2.json) => dup wins (ambiguous=True -> new)
            r_seq_a = base / "r42_seq_a" / "reports" / "runs"
            r_seq_a.mkdir(parents=True, exist_ok=True)
            _write_run_doc(r_seq_a, "2026-12-23T010824Z_WO-S_implementer.json", "WO-S", "2026-12-23T01:08:24Z", [dup_rec_1])
            _write_run_doc(r_seq_a, "2026-12-23T010824Z_WO-S_implementer-2.json", "WO-S2", "2026-12-23T01:08:24Z", [dup_rec_1, dup_rec_2])
            idx_sa = run_gates._load_prior_survived_index(r_seq_a)
            new_sa, seen_sa = run_gates._classify_survived_mutants([dup_rec_1], idx_sa)

            # Case B: dup (.json) -> unique (-2.json) => unique wins (seen_before)
            r_seq_b = base / "r42_seq_b" / "reports" / "runs"
            r_seq_b.mkdir(parents=True, exist_ok=True)
            _write_run_doc(r_seq_b, "2026-12-23T010825Z_WO-S_implementer.json", "WO-S", "2026-12-23T01:08:25Z", [dup_rec_1, dup_rec_2])
            _write_run_doc(r_seq_b, "2026-12-23T010825Z_WO-S_implementer-2.json", "WO-S2", "2026-12-23T01:08:25Z", [dup_rec_1])
            idx_sb = run_gates._load_prior_survived_index(r_seq_b)
            new_sb, seen_sb = run_gates._classify_survived_mutants([dup_rec_1], idx_sb)

            # Case C: -2.json vs -10.json numeric order => -10.json wins
            r_seq_c = base / "r42_seq_c" / "reports" / "runs"
            r_seq_c.mkdir(parents=True, exist_ok=True)
            rec_10 = {**dup_rec_1, "func_body_hash": "hash_10"}
            rec_2 = {**dup_rec_1, "func_body_hash": "hash_2"}
            _write_run_doc(r_seq_c, "2026-12-23T010826Z_WO-S_implementer-2.json", "WO-S2", "2026-12-23T01:08:26Z", [rec_2])
            _write_run_doc(r_seq_c, "2026-12-23T010826Z_WO-S_implementer-10.json", "WO-S10", "2026-12-23T01:08:26Z", [rec_10])
            idx_sc = run_gates._load_prior_survived_index(r_seq_c)
            new_sc, seen_sc = run_gates._classify_survived_mutants([rec_10], idx_sc)

            ok_seq = (
                len(new_sa) == 1 and len(seen_sa) == 0 and new_sa[0].get("status") == "new"
                and len(new_sb) == 0 and len(seen_sb) == 1 and seen_sb[0].get("status") == "seen_before"
                and seen_sb[0].get("prev_run") == "WO-S2(2026-12-23T01:08:25)"
                and len(new_sc) == 0 and len(seen_sc) == 1 and seen_sc[0].get("prev_run") == "WO-S10(2026-12-23T01:08:26)"
            )
            ok42_05 = ok42_05 and ok_r1_ext and ok_seq
            case("H227-42-05 HW-42 동일 해시→이전에도 생존 · 해시 변경/중복 키 충돌→새로 볼 것 · started 라벨 · 같은 초 실행 정렬",
                 ok42_05, f"sum_c={sum_c} started={started_label} stem={stem_label} d1=({len(new_d1)},{len(seen_d1)}) d2=({len(new_d2)},{len(seen_d2)}) seq=({len(new_sa)},{len(seen_sb)},{len(seen_sc)})")

            # H227-42-06: parity with vs without collect_survived_mutants (score/passed/6-field mutation/mutation_survived/C9)
            expected_6 = {"total", "killed", "survived", "timeout", "no_tests", "excluded"}
            pairs: list[tuple[bool, str, dict, int | None, int, list[str]]] = []
            for tag, with_collect in (("wo", False), ("with", True)):
                pr = make_project(base, f"r42_c9_{tag}")
                commit(pr, ".gitignore", "reports/\n__pycache__/\n", "ignore")
                commit(
                    pr,
                    "config/gates.toml",
                    '[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\n\n'
                    '[[gate]]\nid = "G6"\nname = "mut"\nkind = "mutation"\nmin_score = 0.5\n',
                    "gates",
                )
                commit(pr, "config/slices.toml", '[slice.WO-42]\ntitle = "s"\nfiles = ["src/a.py"]\n', "slices")
                commit(pr, "config/test_lock.json", "{}\n", "lock")
                sha = commit(pr, "src/a.py", "def f(x):\n    return x\n", "impl")
                git(pr, "tag", "-a", "wo42-base", "-m", "base")
                runs_p = pr / "reports" / "runs"
                runs_p.mkdir(parents=True, exist_ok=True)
                all_seen_recs = [
                    {
                        "id": "src.a.x_f__mutmut_1",
                        "file": "src/a.py",
                        "func": "f",
                        "change_sig": "- return x\n+ return None",
                        "func_body_hash": "same_hash_42",
                        "preview": "- return x -> + return None",
                    },
                    {
                        "id": "src.a.x_f__mutmut_2",
                        "file": "src/a.py",
                        "func": "f",
                        "change_sig": "- return x\n+ return 0",
                        "func_body_hash": "same_hash_42",
                        "preview": "- return x -> + return 0",
                    },
                ]
                if with_collect:
                    prior_p = {
                        "wo": "WO-41",
                        "started_at": "2026-12-21T00:00:00Z",
                        "gates": [
                            {
                                "id": "G6",
                                "mutation": {"total": 10, "killed": 8, "survived": 2, "timeout": 0, "no_tests": 0, "excluded": 0},
                                "survived_records": all_seen_recs,
                            }
                        ],
                    }
                    (runs_p / "20261221T000000Z_WO-41_implementer.json").write_text(
                        json.dumps(prior_p, ensure_ascii=False), encoding="utf-8", newline="\n"
                    )
                ns = SimpleNamespace(
                    run_mutation=lambda g, r, e: {
                        "counts": {"total": 10, "killed": 8, "survived": 2, "timeout": 0, "no_tests": 0, "suspicious": 0},
                    },
                    check_mutation_test_ids=lambda root, **kw: [],
                )
                if with_collect:
                    ns.collect_survived_mutants = lambda g: [dict(r) for r in all_seen_recs]
                try:
                    run_gates.ROOT = pr
                    run_gates.RUNS = runs_p
                    run_gates.ADAPTER = ns
                    g_passed, g_detail = run_gates.mutation_gate(mock_gate)
                    g_entry = run_gates.gate_result(mock_gate, g_passed, 1.0, g_detail)
                finally:
                    run_gates.ADAPTER, run_gates.ROOT, run_gates.RUNS = old_adapter, old_root, old_runs

                mut = g_entry.get("mutation") or {}
                mut_surv = (
                    max(0, mut["survived"] - mut["excluded"])
                    if type(mut.get("survived")) is int and type(mut.get("excluded")) is int
                    else None
                )
                run_rel = "reports/runs/20261222T000500Z_WO-42_implementer.json"
                run_doc = {
                    "wo": "WO-42",
                    "slice": "WO-42",
                    "role": "implementer",
                    "started_at": "2026-12-22T00:05:00Z",
                    "target_sha": sha,
                    "passed": True,
                    "gates": [g_entry],
                }
                (pr / run_rel).write_text(json.dumps(run_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
                evs_42 = [
                    {"ts": "2026-12-22T00:00:00Z", "kind": "wo_class", "wo": "WO-42", "tier": "T2", "risk": "high", "basis": "prospective", "confirmed_by": "lead"},
                    {"ts": "2026-12-22T00:05:00Z", "kind": "gate_run", "wo": "WO-42", "slice": "WO-42", "role": "implementer",
                     "base": "wo42-base", "passed": True, "only": [], "gates": {"G6": True}, "target_sha": sha, "run_file": run_rel,
                     "mutation_survived": mut_surv},
                ]
                (pr / "reports" / "events.jsonl").write_text(
                    "\n".join(json.dumps(e) for e in evs_42) + "\n", encoding="utf-8", newline="\n"
                )
                rc_cl, doc_cl, _ = step(pr, "--slice", "WO-42", "--check", "close")
                score_line = g_detail.splitlines()[0] if g_detail else ""
                pairs.append((g_passed, score_line, mut, mut_surv, rc_cl, codes(doc_cl)))

            p_wo, p_wi = pairs[0], pairs[1]
            ok42_06 = (
                p_wo[0] == p_wi[0] is True
                and p_wo[1] == p_wi[1]
                and set(p_wo[2].keys()) == expected_6
                and set(p_wi[2].keys()) == expected_6
                and p_wo[2] == p_wi[2]
                and p_wo[3] == p_wi[3] == 2
                and p_wo[4] == p_wi[4]
                and p_wo[5] == p_wi[5]
                and "C9" in p_wo[5]
                and "C9" in p_wi[5]
            )
            case("H227-42-06 HW-42 collect_survived_mutants 유무 대비 점수·판정·6필드 mutation·mutation_survived·C9 100% 동일",
                 ok42_06, f"wo={p_wo} with={p_wi}"[:400])

        guarded("H227-42-04~06", t_hw42)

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
