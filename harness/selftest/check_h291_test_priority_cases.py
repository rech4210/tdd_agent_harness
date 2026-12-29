"""WO-H291 자기 검사: 테스트 실행 우선순위(test_priority) · pytest 플러그인 · run_gates 훅 검증.

검증 케이스:
  P01  유효 결함 검출(Pass -> Fail(A) -> Pass(B)) 시 valid_catches=1 및 Tier 2 승격
  P02  동일 commit+dirty_fp 반전(Pass+Fail) 시 flaky=True 및 Tier 2 제외
  P03  env_error=True 및 수집 'error'/'skip' 결과의 점수 제외
  P04  Yield/Cost 순위: 동일 valid_catches 에서 빠른 테스트가 느린 테스트보다 우선
  P05  3-Tier 순서: last_failed + changed_files(Tier 1) -> high-yield(Tier 2), flaky 제외
  P06  first_killer_counts 가 Yield 점수를 단조 증가시키는 보정
  P07  pytest_priority_plugin 무동작(env 없음/손상) · 전단사 순열(누락 0, 중복 0) · changed_files · adapter append/격리 주입
  P08  parse_junit_outcomes + record_junit + run_gates 기본 미주입/opt-in 주입 및 fail-open
  P09  링 버퍼 상한(max_runs=200, max_tests=2000) 및 원자적 저장(임시 파일 잔류 없음)
  P10  회귀(a): 기본 run_gates._execute_command_gate() 순서 보존 · PYTHONPATH 미주입 · 전역 캐시 오염 거짓 통과 방지
  P11  회귀(b): 기본 run_gates._execute_command_gate() 상태 의존 순차 테스트 수정 직후 즉시 PASS (고착 거짓 실패 방지)
  P12  회귀(c): 기본 run_gates._execute_command_gate() 사용자 imports.py 모듈 가림(shadowing) 방지
  P13  회귀(d): opt-in 우선순위 실행(-x) Tier 1 -> changed 신규 -> Tier 2 -> Tier 3 정렬 및 imports.py 미가림
  P14  회귀(e): 동시 프로세스 · 스레드 이력 기록의 advisory 파일 잠금 무손실 보존
  P15  회귀(f): --fast-order 단독 거부(종료 2 · gate_report.json 미생성) 및 --feedback --fast-order 표시/이력 미오염
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
HARNESS_DIR = ROOT / "harness"
ADAPTER_PY_DIR = ROOT / "adapters" / "python"
PLUGIN_DIR = ADAPTER_PY_DIR / "pytest_plugins"
for _p in (str(ROOT), str(HARNESS_DIR), str(PLUGIN_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_priority  # noqa: E402
import run_gates  # noqa: E402
import pytest_priority_plugin  # noqa: E402
from adapters.python import adapter as py_adapter  # noqa: E402


def test_p01_valid_catch_promotes_to_tier2() -> None:
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "test_priority_history.json"
        test_priority.record_run(
            hp,
            commit_sha="commit0",
            dirty_fp="clean",
            tests={
                "tests/test_calc.py::test_add": {"outcome": "pass", "seconds": 0.1},
                "tests/test_calc.py::test_mul": {"outcome": "pass", "seconds": 0.1},
            },
            now_ts=100.0,
        )
        test_priority.record_run(
            hp,
            commit_sha="commitA",
            dirty_fp="clean",
            tests={
                "tests/test_calc.py::test_add": {"outcome": "fail", "seconds": 0.1},
                "tests/test_calc.py::test_mul": {"outcome": "pass", "seconds": 0.1},
            },
            now_ts=200.0,
        )
        hist = test_priority.record_run(
            hp,
            commit_sha="commitB",
            dirty_fp="clean",
            tests={
                "tests/test_calc.py::test_add": {"outcome": "pass", "seconds": 0.1},
                "tests/test_calc.py::test_mul": {"outcome": "pass", "seconds": 0.1},
            },
            now_ts=300.0,
        )
        add_rec = hist["tests"]["tests/test_calc.py::test_add"]
        mul_rec = hist["tests"]["tests/test_calc.py::test_mul"]
        assert add_rec["valid_catches"] == 1, f"expected valid_catches=1, got {add_rec}"
        assert add_rec["flaky"] is False
        assert add_rec["last_failed"] is False
        assert add_rec["ewma_catch_rate"] > 0.0
        assert mul_rec["valid_catches"] == 0

        plan = test_priority.compute_priority_plan(hp)
        assert plan["tier1_ids"] == []
        assert plan["tier2_ids"] == ["tests/test_calc.py::test_add"]
        assert plan["priority_ids"] == ["tests/test_calc.py::test_add"]
        assert plan["flaky_ids"] == []


def test_p02_flaky_same_state_excluded_from_tier2() -> None:
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "test_priority_history.json"
        # 동일 commit+dirty_fp 에서 pass 후 fail -> flaky
        test_priority.record_run(
            hp,
            commit_sha="same1",
            dirty_fp="abc123",
            tests={"tests/test_net.py::test_flaky": {"outcome": "pass", "seconds": 0.1}},
            now_ts=100.0,
        )
        test_priority.record_run(
            hp,
            commit_sha="same1",
            dirty_fp="abc123",
            tests={"tests/test_net.py::test_flaky": {"outcome": "fail", "seconds": 0.1}},
            now_ts=110.0,
        )
        hist = test_priority.record_run(
            hp,
            commit_sha="next2",
            dirty_fp="clean",
            tests={"tests/test_net.py::test_flaky": {"outcome": "pass", "seconds": 0.1}},
            now_ts=120.0,
        )
        rec = hist["tests"]["tests/test_net.py::test_flaky"]
        assert rec["flaky"] is True
        assert rec["flaky_count"] >= 1
        assert rec["valid_catches"] == 0

        # 기존 valid_catches 가 있어도 동일 상태 반전이 생기면 Tier 2 에서 제외
        test_priority.record_run(
            hp,
            commit_sha="c0",
            dirty_fp="clean",
            tests={"tests/test_net.py::test_flaky_after_catch": {"outcome": "pass", "seconds": 0.1}},
            now_ts=200.0,
        )
        test_priority.record_run(
            hp,
            commit_sha="c1",
            dirty_fp="clean",
            tests={"tests/test_net.py::test_flaky_after_catch": {"outcome": "fail", "seconds": 0.1}},
            now_ts=210.0,
        )
        test_priority.record_run(
            hp,
            commit_sha="c2",
            dirty_fp="clean",
            tests={"tests/test_net.py::test_flaky_after_catch": {"outcome": "pass", "seconds": 0.1}},
            now_ts=220.0,
        )
        test_priority.record_run(
            hp,
            commit_sha="c2",
            dirty_fp="clean",
            tests={"tests/test_net.py::test_flaky_after_catch": {"outcome": "fail", "seconds": 0.1}},
            now_ts=230.0,
        )
        test_priority.record_run(
            hp,
            commit_sha="c3",
            dirty_fp="clean",
            tests={"tests/test_net.py::test_flaky_after_catch": {"outcome": "pass", "seconds": 0.1}},
            now_ts=240.0,
        )

        plan = test_priority.compute_priority_plan(hp)
        assert "tests/test_net.py::test_flaky" in plan["flaky_ids"]
        assert "tests/test_net.py::test_flaky_after_catch" in plan["flaky_ids"]
        assert plan["tier2_ids"] == []
        assert plan["priority_ids"] == []


def test_p03_env_error_and_collection_errors_ignored() -> None:
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "test_priority_history.json"
        test_priority.record_run(
            hp,
            commit_sha="c0",
            dirty_fp="clean",
            tests={
                "tests/test_x.py::test_ok": {"outcome": "pass", "seconds": 0.2},
                "tests/test_x.py::test_collect_err": {"outcome": "error", "seconds": 0.0},
                "tests/test_x.py::test_skipped": {"outcome": "skip", "seconds": 0.0},
            },
            now_ts=10.0,
        )
        # env_error=True 실행은 완전히 무시되어야 한다
        test_priority.record_run(
            hp,
            commit_sha="c1",
            dirty_fp="clean",
            tests={"tests/test_x.py::test_ok": {"outcome": "fail", "seconds": 0.2}},
            env_error=True,
            now_ts=20.0,
        )
        # error outcome 도 실패/결함 점수에 반영되지 않아야 한다
        test_priority.record_run(
            hp,
            commit_sha="c2",
            dirty_fp="clean",
            tests={"tests/test_x.py::test_ok": {"outcome": "error", "seconds": 0.2}},
            now_ts=30.0,
        )
        hist = test_priority.record_run(
            hp,
            commit_sha="c3",
            dirty_fp="clean",
            tests={"tests/test_x.py::test_ok": {"outcome": "pass", "seconds": 0.2}},
            now_ts=40.0,
        )
        assert "tests/test_x.py::test_collect_err" not in hist["tests"]
        assert "tests/test_x.py::test_skipped" not in hist["tests"]
        ok_rec = hist["tests"]["tests/test_x.py::test_ok"]
        assert ok_rec["runs"] == 2
        assert ok_rec["fails"] == 0
        assert ok_rec["valid_catches"] == 0
        assert ok_rec["flaky"] is False


def test_p04_yield_cost_ranking_fast_outranks_slow() -> None:
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "test_priority_history.json"
        for idx, (sha, outcome) in enumerate((("c0", "pass"), ("c1", "fail"), ("c2", "pass"))):
            test_priority.record_run(
                hp,
                commit_sha=sha,
                dirty_fp="clean",
                tests={
                    "tests/test_perf.py::test_slow": {"outcome": outcome, "seconds": 5.0},
                    "tests/test_perf.py::test_fast": {"outcome": outcome, "seconds": 0.05},
                },
                now_ts=100.0 + idx * 10,
            )
        plan_all = test_priority.compute_priority_plan(hp, top_ratio=1.0)
        assert plan_all["tier2_ids"] == [
            "tests/test_perf.py::test_fast",
            "tests/test_perf.py::test_slow",
        ]
        scores = plan_all["stats"]["scores"]
        assert scores["tests/test_perf.py::test_fast"] > scores["tests/test_perf.py::test_slow"]

        assert test_priority.DEFAULT_TOP_RATIO == 0.30
        plan_top = test_priority.compute_priority_plan(hp, top_ratio=0.2)
        assert plan_top["tier2_ids"] == ["tests/test_perf.py::test_fast"]


def test_p05_three_tier_ordering_and_flaky_exclusion() -> None:
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "test_priority_history.json"
        # Pass -> Fail -> Pass 로 high_yield 생성, flaky 는 동일 상태 반전, fail_last 는 직전 실패
        test_priority.record_run(
            hp,
            commit_sha="c0",
            dirty_fp="clean",
            tests={
                "tests/test_billing.py::test_changed_fast": {"outcome": "pass", "seconds": 0.05},
                "tests/test_other.py::test_last_failed_slow": {"outcome": "pass", "seconds": 1.2},
                "tests/test_core.py::test_high_yield": {"outcome": "pass", "seconds": 0.2},
                "tests/test_flaky.py::test_flaky": {"outcome": "pass", "seconds": 0.1},
                "tests/test_plain.py::test_tier3": {"outcome": "pass", "seconds": 0.1},
            },
            now_ts=10.0,
        )
        test_priority.record_run(
            hp,
            commit_sha="c0",
            dirty_fp="clean",
            tests={
                "tests/test_flaky.py::test_flaky": {"outcome": "fail", "seconds": 0.1},
            },
            now_ts=15.0,
        )
        test_priority.record_run(
            hp,
            commit_sha="c1",
            dirty_fp="clean",
            tests={
                "tests/test_core.py::test_high_yield": {"outcome": "fail", "seconds": 0.2},
            },
            now_ts=20.0,
        )
        test_priority.record_run(
            hp,
            commit_sha="c2",
            dirty_fp="clean",
            tests={
                "tests/test_billing.py::test_changed_fast": {"outcome": "pass", "seconds": 0.05},
                "tests/test_other.py::test_last_failed_slow": {"outcome": "fail", "seconds": 1.2},
                "tests/test_core.py::test_high_yield": {"outcome": "pass", "seconds": 0.2},
                "tests/test_flaky.py::test_flaky": {"outcome": "pass", "seconds": 0.1},
                "tests/test_plain.py::test_tier3": {"outcome": "pass", "seconds": 0.1},
            },
            now_ts=30.0,
        )

        plan = test_priority.compute_priority_plan(
            hp,
            changed_files=[r"src\pkg\billing.py"],
            top_ratio=0.5,
        )
        assert plan["tier1_ids"] == [
            "tests/test_billing.py::test_changed_fast",
            "tests/test_other.py::test_last_failed_slow",
        ], f"unexpected tier1: {plan['tier1_ids']}"
        assert plan["tier2_ids"] == ["tests/test_core.py::test_high_yield"]
        assert plan["priority_ids"] == plan["tier1_ids"] + plan["tier2_ids"]
        assert "tests/test_flaky.py::test_flaky" in plan["flaky_ids"]
        assert "tests/test_flaky.py::test_flaky" not in plan["priority_ids"]
        assert "tests/test_plain.py::test_tier3" not in plan["priority_ids"]


def test_p06_first_killer_counts_boost_score() -> None:
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "test_priority_history.json"
        for idx, (sha, outcome) in enumerate((("c0", "pass"), ("c1", "fail"), ("c2", "pass"))):
            fk = {"tests/test_m.py::test_killer": 5} if sha == "c2" else None
            test_priority.record_run(
                hp,
                commit_sha=sha,
                dirty_fp="clean",
                tests={
                    "tests/test_m.py::test_baseline": {"outcome": outcome, "seconds": 0.5},
                    "tests/test_m.py::test_killer": {"outcome": outcome, "seconds": 0.5},
                },
                first_killer_counts=fk,
                now_ts=100.0 + idx * 10,
            )
        plan = test_priority.compute_priority_plan(hp, top_ratio=1.0)
        assert plan["tier2_ids"] == [
            "tests/test_m.py::test_killer",
            "tests/test_m.py::test_baseline",
        ]
        scores = plan["stats"]["scores"]
        assert scores["tests/test_m.py::test_killer"] > scores["tests/test_m.py::test_baseline"]


def test_p07_pytest_plugin_bijection_and_adapter_injection() -> None:
    assert Path(pytest_priority_plugin.__file__).resolve() == (PLUGIN_DIR / "pytest_priority_plugin.py").resolve()
    assert py_adapter.PRIORITY_PLUGIN_DIR.resolve() == PLUGIN_DIR.resolve()

    def _make_items() -> list[SimpleNamespace]:
        return [
            SimpleNamespace(nodeid="tests/unit/test_a.py::test_1"),
            SimpleNamespace(nodeid="tests/unit/test_a.py::TestCls::test_2"),
            SimpleNamespace(nodeid="tests/unit/test_b.py::test_3"),
            SimpleNamespace(nodeid="tests/unit/test_c.py::test_4"),
            SimpleNamespace(nodeid="tests/unit/test_d.py::test_5"),
        ]

    saved_env = os.environ.get("HARNESS_TEST_PRIORITY_FILE")
    try:
        # 1) env 없음 -> no-op
        os.environ.pop("HARNESS_TEST_PRIORITY_FILE", None)
        items_noop = _make_items()
        orig_order = [x.nodeid for x in items_noop]
        pytest_priority_plugin.pytest_collection_modifyitems(items_noop)
        assert [x.nodeid for x in items_noop] == orig_order

        with tempfile.TemporaryDirectory() as td:
            # 2) 잘못된 JSON / 존재하지 않는 파일 -> no-op
            bad_file = Path(td) / "bad.json"
            bad_file.write_text("{corrupt", encoding="utf-8", newline="\n")
            os.environ["HARNESS_TEST_PRIORITY_FILE"] = str(bad_file)
            items_bad = _make_items()
            pytest_priority_plugin.pytest_collection_modifyitems(items_bad)
            assert [x.nodeid for x in items_bad] == orig_order

            os.environ["HARNESS_TEST_PRIORITY_FILE"] = str(Path(td) / "missing.json")
            items_miss = _make_items()
            pytest_priority_plugin.pytest_collection_modifyitems(items_miss)
            assert [x.nodeid for x in items_miss] == orig_order

            # 3) 정상 plan -> exact nodeid, JUnit dotted id, class::name suffix 순서대로 앞당기고 전단사 순열 보장
            plan_file = Path(td) / "plan.json"
            plan_file.write_text(
                json.dumps({
                    "priority_ids": [
                        "tests.unit.test_d::test_5",
                        "TestCls::test_2",
                        r"tests\unit\test_b.py::test_3",
                        "tests/unit/test_nonexistent.py::test_ghost",
                    ]
                }) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            os.environ["HARNESS_TEST_PRIORITY_FILE"] = str(plan_file)
            items_perm = _make_items()
            orig_ids = [id(x) for x in items_perm]
            pytest_priority_plugin.pytest_collection_modifyitems(items_perm)

            got_order = [x.nodeid for x in items_perm]
            assert got_order == [
                "tests/unit/test_d.py::test_5",
                "tests/unit/test_a.py::TestCls::test_2",
                "tests/unit/test_b.py::test_3",
                "tests/unit/test_a.py::test_1",
                "tests/unit/test_c.py::test_4",
            ], f"unexpected order: {got_order}"
            assert len(items_perm) == len(orig_ids)
            assert set(id(x) for x in items_perm) == set(orig_ids)

            # 3b) Tier 1 / changed_files 신규 테스트 / Tier 2 / Tier 3 전단사 순열 검증
            split_plan = Path(td) / "split_plan.json"
            split_plan.write_text(
                json.dumps({
                    "tier1_ids": ["tests/unit/test_d.py::test_5"],
                    "tier2_ids": ["tests/unit/test_b.py::test_3"],
                    "priority_ids": ["tests/unit/test_d.py::test_5", "tests/unit/test_b.py::test_3"],
                    "changed_files": [r"tests\unit\test_c.py"],
                }) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            os.environ["HARNESS_TEST_PRIORITY_FILE"] = str(split_plan)
            items_split = [
                SimpleNamespace(nodeid="tests/unit/test_a.py::test_1"),
                SimpleNamespace(nodeid="tests/unit/test_b.py::test_3"),
                SimpleNamespace(nodeid="tests/unit/test_c.py::test_new_1"),
                SimpleNamespace(nodeid="tests/unit/test_c.py::test_new_2"),
                SimpleNamespace(nodeid="tests/unit/test_d.py::test_5"),
            ]
            split_ids = [id(x) for x in items_split]
            pytest_priority_plugin.pytest_collection_modifyitems(items_split)
            assert [x.nodeid for x in items_split] == [
                "tests/unit/test_d.py::test_5",
                "tests/unit/test_c.py::test_new_1",
                "tests/unit/test_c.py::test_new_2",
                "tests/unit/test_b.py::test_3",
                "tests/unit/test_a.py::test_1",
            ]
            assert len(items_split) == len(split_ids)
            assert set(id(x) for x in items_split) == set(split_ids)

            # 4) adapter.prepare_command_env: 전용 플러그인 디렉터리를 PYTHONPATH 끝에 append (prepend 금지)
            base_env = {
                "HARNESS_TEST_PRIORITY_FILE": str(plan_file),
                "PYTHONPATH": "/existing/path",
                "PYTEST_PLUGINS": "existing_plugin",
            }
            inj = py_adapter.prepare_command_env(["python", "-m", "pytest", "-q", "tests/unit"], base_env)
            pp_parts = inj["PYTHONPATH"].split(os.pathsep)
            assert pp_parts == ["/existing/path", str(PLUGIN_DIR)], f"expected append of PLUGIN_DIR, got {pp_parts}"
            assert str(ADAPTER_PY_DIR) not in pp_parts
            assert inj["PYTEST_PLUGINS"].split(",") == ["existing_plugin", "pytest_priority_plugin"]

            # 비-pytest 명령은 건드리지 않음
            non_py = py_adapter.prepare_command_env(["mypy", "--strict", "src/pkg"], base_env)
            assert non_py["PYTHONPATH"] == "/existing/path"
            assert non_py["PYTEST_PLUGINS"] == "existing_plugin"

            # 격리 인터프리터(-I / -E)는 PYTHONPATH 가 무시되므로 플러그인 주입을 건너뜀
            for iso_cmd in (
                ["python", "-I", "-m", "pytest", "-q"],
                ["python", "-BI", "-m", "pytest", "-q"],
                ["python", "-E", "-m", "pytest", "-q"],
            ):
                iso_res = py_adapter.prepare_command_env(iso_cmd, base_env)
                assert iso_res["PYTHONPATH"] == "/existing/path"
                assert iso_res["PYTEST_PLUGINS"] == "existing_plugin"

            # 존재하지 않는 파일은 건드리지 않음
            miss_env = {**base_env, "HARNESS_TEST_PRIORITY_FILE": str(Path(td) / "nope.json")}
            no_inj = py_adapter.prepare_command_env(["pytest", "-q"], miss_env)
            assert no_inj["PYTEST_PLUGINS"] == "existing_plugin"
    finally:
        if saved_env is None:
            os.environ.pop("HARNESS_TEST_PRIORITY_FILE", None)
        else:
            os.environ["HARNESS_TEST_PRIORITY_FILE"] = saved_env


def test_p08_junit_parse_and_run_gates_fail_open() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp_root = Path(td)
        rep_dir = tmp_root / "reports"
        rep_dir.mkdir(parents=True, exist_ok=True)
        xml_path = rep_dir / "junit.xml"
        xml_path.write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<testsuite tests="4" failures="1" errors="1" skipped="1">\n'
            '  <testcase classname="tests.unit.test_a" name="test_pass" time="0.12" />\n'
            '  <testcase classname="tests.unit.test_a" name="test_fail" time="0.34">'
            '<failure message="boom">trace</failure></testcase>\n'
            '  <testcase classname="tests.unit.test_a" name="test_err" time="0.05">'
            '<error message="import err">trace</error></testcase>\n'
            '  <testcase name="test_skip_bare" time="0.01"><skipped /></testcase>\n'
            '</testsuite>\n',
            encoding="utf-8",
            newline="\n",
        )
        parsed = test_priority.parse_junit_outcomes(xml_path)
        assert parsed["tests.unit.test_a::test_pass"] == {"outcome": "pass", "seconds": 0.12}
        assert parsed["tests.unit.test_a::test_fail"] == {"outcome": "fail", "seconds": 0.34}
        assert parsed["tests.unit.test_a::test_err"] == {"outcome": "error", "seconds": 0.05}
        assert parsed["test_skip_bare"] == {"outcome": "skip", "seconds": 0.01}

        hist_path = tmp_root / "cache" / "test_priority_history.json"
        saved_root = run_gates.ROOT
        saved_run = run_gates.run
        saved_def_hist = test_priority.default_history_path
        captured_env_files: list[tuple[str | None, bool]] = []
        try:
            run_gates.ROOT = tmp_root
            test_priority.default_history_path = lambda root=None: hist_path

            # 1) 기본 경로 실패 실행 -> 플러그인 미주입 + 이력 기록(record_junit) 확인
            def fake_run_fail(cmd, cwd=None, extra_env=None):
                pf = (extra_env or {}).get("HARNESS_TEST_PRIORITY_FILE")
                captured_env_files.append((pf, bool(pf and Path(pf).is_file())))
                return 1, "1 failed"

            run_gates.run = fake_run_fail
            gate = {"id": "G2", "name": "tests", "cmd": ["fake", "runner"], "test_report": "reports/junit.xml"}
            ok1, _ = run_gates._execute_command_gate(gate, base="HEAD", role="implementer", commit_sha="sha1")
            assert ok1 is False
            assert captured_env_files[-1] == (None, False)
            assert hist_path.is_file()
            h1 = test_priority.load_history(hist_path)
            assert h1["tests"]["tests.unit.test_a::test_fail"]["last_failed"] is True
            assert "tests.unit.test_a::test_err" not in h1["tests"]

            # 2) 기본 경로 다음 실행 -> 이력이 있어도 우선순위 계획 미주입 + Pass 기록(valid_catches=1)
            xml_path.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<testsuite tests="2" failures="0" errors="0" skipped="0">\n'
                '  <testcase classname="tests.unit.test_a" name="test_pass" time="0.10" />\n'
                '  <testcase classname="tests.unit.test_a" name="test_fail" time="0.20" />\n'
                '</testsuite>\n',
                encoding="utf-8",
                newline="\n",
            )
            seen_plan_content: list[dict] = []

            def fake_run_pass(cmd, cwd=None, extra_env=None):
                pf = (extra_env or {}).get("HARNESS_TEST_PRIORITY_FILE")
                exists = bool(pf and Path(pf).is_file())
                captured_env_files.append((pf, exists))
                if exists and pf:
                    seen_plan_content.append(json.loads(Path(pf).read_text(encoding="utf-8")))
                return 0, "2 passed"

            run_gates.run = fake_run_pass
            ok2, _ = run_gates._execute_command_gate(gate, base="HEAD", role="implementer", commit_sha="sha2")
            assert ok2 is True
            assert captured_env_files[-1] == (None, False), "default verdict gate must not inject priority plan"
            h2 = test_priority.load_history(hist_path)
            assert h2["tests"]["tests.unit.test_a::test_fail"]["valid_catches"] == 1

            # 2b) 명시적 opt-in(fast_order=True) 실행 -> 임시 계획 파일 전달 및 종료 후 삭제
            ok2_opt, _ = run_gates._execute_command_gate(
                gate, base="HEAD", role="implementer", commit_sha="sha2b", fast_order=True
            )
            assert ok2_opt is True
            plan_path_str, existed_during_run = captured_env_files[-1]
            assert plan_path_str is not None and existed_during_run is True
            assert not Path(plan_path_str).exists(), "temp priority plan file must be deleted in finally"
            assert seen_plan_content and "tests.unit.test_a::test_fail" in seen_plan_content[0]["priority_ids"]

            # 3) 손상된 이력 JSON 에서도 fail-open 으로 통과 유지
            hist_path.write_text("{corrupt json!!!", encoding="utf-8", newline="\n")
            ok3, _ = run_gates._execute_command_gate(gate, base="HEAD", role="implementer", commit_sha="sha3")
            assert ok3 is True

            # 4) XML 부재 시에도 _record_test_priority_outcome 은 예외 없이 False 반환
            xml_path.unlink(missing_ok=True)
            assert run_gates._record_test_priority_outcome(gate, commit_sha="sha4") is False
        finally:
            run_gates.ROOT = saved_root
            run_gates.run = saved_run
            test_priority.default_history_path = saved_def_hist


def test_p09_ring_buffer_bounds_and_atomic_write() -> None:
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "test_priority_history.json"

        # 205회 실행 -> runs 링 버퍼 200 상한
        for i in range(205):
            test_priority.record_run(
                hp,
                commit_sha=f"c{i}",
                dirty_fp="clean",
                tests={"tests/test_ring.py::test_keep": {"outcome": "pass", "seconds": 0.01}},
                now_ts=1000.0 + i,
            )
        hist_runs = test_priority.load_history(hp)
        assert len(hist_runs["runs"]) == test_priority.MAX_RUNS == 200
        assert hist_runs["runs"][0]["commit_sha"] == "c5"
        assert hist_runs["runs"][-1]["commit_sha"] == "c204"

        # 2050개 테스트 -> tests 링 버퍼 2000 상한 (오래된 항목부터 퇴거)
        old_batch = {f"tests/test_old.py::test_{i}": {"outcome": "pass", "seconds": 0.01} for i in range(1050)}
        new_batch = {f"tests/test_new.py::test_{i}": {"outcome": "pass", "seconds": 0.01} for i in range(1000)}
        test_priority.record_run(hp, commit_sha="old_sha", dirty_fp="clean", tests=old_batch, now_ts=2000.0)
        hist_tests = test_priority.record_run(hp, commit_sha="new_sha", dirty_fp="clean", tests=new_batch, now_ts=3000.0)
        assert len(hist_tests["tests"]) == test_priority.MAX_TESTS == 2000
        assert "tests/test_new.py::test_999" in hist_tests["tests"]

        # 원자적 쓰기 검증: 잔류 .tmp 없음, LF 줄바꿈, 유효 JSON
        leftovers = [p.name for p in Path(td).iterdir() if p.name.endswith(".tmp")]
        assert leftovers == [], f"leftover temp files: {leftovers}"
        raw_bytes = hp.read_bytes()
        assert b"\r\n" not in raw_bytes
        parsed = json.loads(raw_bytes.decode("utf-8"))
        assert isinstance(parsed, dict) and parsed["schema"] == 1


def _has_pytest() -> bool:
    return importlib.util.find_spec("pytest") is not None


def test_p10_default_verdict_gate_preserves_order_and_no_false_pass() -> None:
    if not _has_pytest():
        print("  SKIP (pytest not installed in current Python)")
        return
    with tempfile.TemporaryDirectory() as td:
        tmp_root = Path(td)
        (tmp_root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8", newline="\n")
        (tmp_root / "reports").mkdir(parents=True, exist_ok=True)
        (tmp_root / "tests").mkdir(parents=True, exist_ok=True)
        trace_file = tmp_root / "run_trace.json"
        (tmp_root / "tests" / "test_cache_pollution.py").write_text(
            "import json\n"
            "import os\n"
            "from pathlib import Path\n\n"
            "_CACHE = {}\n"
            "_TRACE = Path(__file__).resolve().parents[1] / 'run_trace.json'\n\n"
            "def _record(name: str) -> None:\n"
            "    data = json.loads(_TRACE.read_text(encoding='utf-8')) if _TRACE.is_file() else {'order': []}\n"
            "    data['order'].append(name)\n"
            "    data['pythonpath'] = os.environ.get('PYTHONPATH', '')\n"
            "    data['pytest_plugins'] = os.environ.get('PYTEST_PLUGINS', '')\n"
            "    data['priority_file'] = os.environ.get('HARNESS_TEST_PRIORITY_FILE', '')\n"
            "    _TRACE.write_text(json.dumps(data), encoding='utf-8', newline='\\n')\n\n"
            "def test_first():\n"
            "    _record('test_first')\n"
            "    _CACHE['rate'] = 0.25\n"
            "    assert _CACHE['rate'] == 0.25\n\n"
            "def test_other_rate():\n"
            "    _record('test_other_rate')\n"
            "    assert _CACHE.get('rate', 0.1) == 0.1\n",
            encoding="utf-8",
            newline="\n",
        )
        hist_path = tmp_root / "cache" / "test_priority_history.json"
        ambient_plan = tmp_root / "ambient_plan.json"
        ambient_plan.write_text(
            json.dumps({"priority_ids": ["tests/test_cache_pollution.py::test_other_rate"]}) + "\n",
            encoding="utf-8",
            newline="\n",
        )

        gate = {
            "id": "G2",
            "name": "cache pollution repro",
            "cmd": [
                "python", "-m", "pytest", "-q",
                "tests/test_cache_pollution.py",
                "--junit-xml=reports/junit.xml",
            ],
            "test_report": "reports/junit.xml",
        }
        saved_root = run_gates.ROOT
        saved_def_hist = test_priority.default_history_path
        saved_pf = os.environ.get("HARNESS_TEST_PRIORITY_FILE")
        adapter_norm = os.path.normcase(str(ADAPTER_PY_DIR.resolve()))
        plugin_norm = os.path.normcase(str(PLUGIN_DIR.resolve()))
        try:
            run_gates.ROOT = tmp_root
            test_priority.default_history_path = lambda root=None: hist_path

            # 1차 실행: 원래 순서로 FAIL 및 last_failed 이력 기록
            os.environ.pop("HARNESS_TEST_PRIORITY_FILE", None)
            trace_file.unlink(missing_ok=True)
            ok1, detail1 = run_gates._execute_command_gate(gate, base="HEAD", role="implementer", commit_sha="sha1")
            assert ok1 is False, f"expected FAIL on run 1, got PASS: {detail1}"
            t1 = json.loads(trace_file.read_text(encoding="utf-8"))
            assert t1["order"] == ["test_first", "test_other_rate"], f"unexpected order on run 1: {t1}"
            assert t1["priority_file"] == ""
            assert "pytest_priority_plugin" not in t1["pytest_plugins"]
            pp1 = [os.path.normcase(os.path.abspath(p)) for p in t1["pythonpath"].split(os.pathsep) if p]
            assert adapter_norm not in pp1 and plugin_norm not in pp1

            h1 = test_priority.load_history(hist_path)
            fail_keys = [k for k in h1["tests"] if k.endswith("::test_other_rate")]
            assert fail_keys and h1["tests"][fail_keys[0]]["last_failed"] is True

            # 2차 실행: 이력에 last_failed 존재 + 외부 환경변수 설정 상태에서도 순서 보존 및 동일 FAIL (거짓 통과 없음)
            os.environ["HARNESS_TEST_PRIORITY_FILE"] = str(ambient_plan)
            trace_file.unlink(missing_ok=True)
            ok2, detail2 = run_gates._execute_command_gate(gate, base="HEAD", role="implementer", commit_sha="sha2")
            assert ok2 is False, f"false PASS detected on run 2: {detail2}"
            t2 = json.loads(trace_file.read_text(encoding="utf-8"))
            assert t2["order"] == ["test_first", "test_other_rate"], f"unexpected order on run 2: {t2}"
            assert t2["priority_file"] == ""
            assert "pytest_priority_plugin" not in t2["pytest_plugins"]
            pp2 = [os.path.normcase(os.path.abspath(p)) for p in t2["pythonpath"].split(os.pathsep) if p]
            assert adapter_norm not in pp2 and plugin_norm not in pp2
        finally:
            run_gates.ROOT = saved_root
            test_priority.default_history_path = saved_def_hist
            if saved_pf is None:
                os.environ.pop("HARNESS_TEST_PRIORITY_FILE", None)
            else:
                os.environ["HARNESS_TEST_PRIORITY_FILE"] = saved_pf


def test_p11_default_verdict_gate_stateful_sequence_no_sticky_fail() -> None:
    if not _has_pytest():
        print("  SKIP (pytest not installed in current Python)")
        return
    with tempfile.TemporaryDirectory() as td:
        tmp_root = Path(td)
        (tmp_root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8", newline="\n")
        (tmp_root / "reports").mkdir(parents=True, exist_ok=True)
        (tmp_root / "tests").mkdir(parents=True, exist_ok=True)
        cart_py = tmp_root / "cart.py"
        trace_file = tmp_root / "cart_trace.json"
        cart_py.write_text("def compute_total(xs):\n    return sum(xs) + 1\n", encoding="utf-8", newline="\n")
        (tmp_root / "tests" / "test_cart_flow.py").write_text(
            "import json\n"
            "import sys\n"
            "from pathlib import Path\n\n"
            "_ROOT = Path(__file__).resolve().parents[1]\n"
            "if str(_ROOT) not in sys.path:\n"
            "    sys.path.insert(0, str(_ROOT))\n"
            "import cart\n\n"
            "_TRACE = _ROOT / 'cart_trace.json'\n\n"
            "def _rec(name: str) -> None:\n"
            "    arr = json.loads(_TRACE.read_text(encoding='utf-8')) if _TRACE.is_file() else []\n"
            "    arr.append(name)\n"
            "    _TRACE.write_text(json.dumps(arr), encoding='utf-8', newline='\\n')\n\n"
            "class TestCartFlow:\n"
            "    items = []\n\n"
            "    def test_1_add(self):\n"
            "        _rec('test_1_add')\n"
            "        type(self).items.clear()\n"
            "        type(self).items.append(10)\n"
            "        assert len(type(self).items) == 1\n\n"
            "    def test_2_total(self):\n"
            "        _rec('test_2_total')\n"
            "        assert cart.compute_total(type(self).items) == 10\n\n"
            "    def test_3_clear(self):\n"
            "        _rec('test_3_clear')\n"
            "        type(self).items.clear()\n"
            "        assert len(type(self).items) == 0\n",
            encoding="utf-8",
            newline="\n",
        )
        hist_path = tmp_root / "cache" / "test_priority_history.json"
        gate = {
            "id": "G2",
            "name": "stateful cart flow",
            "cmd": [
                "python", "-m", "pytest", "-q",
                "tests/test_cart_flow.py",
                "--junit-xml=reports/junit.xml",
            ],
            "test_report": "reports/junit.xml",
        }
        saved_root = run_gates.ROOT
        saved_def_hist = test_priority.default_history_path
        try:
            run_gates.ROOT = tmp_root
            test_priority.default_history_path = lambda root=None: hist_path

            # 1) 버그 상태에서 test_2_total 실패 -> 이력에 last_failed 기록
            ok_bug, detail_bug = run_gates._execute_command_gate(
                gate, base="HEAD", role="implementer", commit_sha="sha_bug"
            )
            assert ok_bug is False, f"expected FAIL with buggy cart: {detail_bug}"
            h1 = test_priority.load_history(hist_path)
            t2_keys = [k for k in h1["tests"] if k.endswith("::test_2_total")]
            assert t2_keys and h1["tests"][t2_keys[0]]["last_failed"] is True

            # 2) 버그 수정 직후 -> 기본 게이트는 순서를 유지해 즉시 PASS (고착 거짓 실패 없음)
            cart_py.write_text("def compute_total(xs):\n    return sum(xs)\n", encoding="utf-8", newline="\n")
            trace_file.unlink(missing_ok=True)
            ok_fix, detail_fix = run_gates._execute_command_gate(
                gate, base="HEAD", role="implementer", commit_sha="sha_fix"
            )
            assert ok_fix is True, f"sticky false FAIL after fix: {detail_fix}"
            order = json.loads(trace_file.read_text(encoding="utf-8"))
            assert order == ["test_1_add", "test_2_total", "test_3_clear"], f"unexpected order: {order}"

            h2 = test_priority.load_history(hist_path)
            assert h2["tests"][t2_keys[0]]["last_failed"] is False
            assert h2["tests"][t2_keys[0]]["valid_catches"] == 1
        finally:
            run_gates.ROOT = saved_root
            test_priority.default_history_path = saved_def_hist


def test_p12_default_verdict_gate_no_imports_module_shadowing() -> None:
    if not _has_pytest():
        print("  SKIP (pytest not installed in current Python)")
        return
    with tempfile.TemporaryDirectory() as td:
        tmp_root = Path(td)
        (tmp_root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8", newline="\n")
        (tmp_root / "reports").mkdir(parents=True, exist_ok=True)
        (tmp_root / "src").mkdir(parents=True, exist_ok=True)
        (tmp_root / "tests").mkdir(parents=True, exist_ok=True)
        (tmp_root / "src" / "imports.py").write_text(
            "PROJECT_MARKER = 'user_project_imports'\n",
            encoding="utf-8",
            newline="\n",
        )
        (tmp_root / "tests" / "test_imports_shadow.py").write_text(
            "import imports\n\n"
            "def test_imports_is_user_module():\n"
            "    assert getattr(imports, 'PROJECT_MARKER', None) == 'user_project_imports'\n",
            encoding="utf-8",
            newline="\n",
        )
        hist_path = tmp_root / "cache" / "test_priority_history.json"
        test_priority.record_run(
            hist_path,
            commit_sha="c0",
            dirty_fp="clean",
            tests={"tests/test_imports_shadow.py::test_imports_is_user_module": {"outcome": "fail", "seconds": 0.05}},
            now_ts=10.0,
        )
        gate = {
            "id": "G2",
            "name": "imports shadowing check",
            "cmd": [
                "python", "-m", "pytest", "-q",
                "tests/test_imports_shadow.py",
                "--junit-xml=reports/junit.xml",
            ],
            "test_report": "reports/junit.xml",
        }
        saved_root = run_gates.ROOT
        saved_def_hist = test_priority.default_history_path
        saved_pp = os.environ.get("PYTHONPATH")
        try:
            run_gates.ROOT = tmp_root
            test_priority.default_history_path = lambda root=None: hist_path
            os.environ["PYTHONPATH"] = str(tmp_root / "src")
            ok, detail = run_gates._execute_command_gate(
                gate, base="HEAD", role="implementer", commit_sha="sha_imp"
            )
            assert ok is True, f"user imports.py was shadowed in default verdict gate: {detail}"
        finally:
            run_gates.ROOT = saved_root
            test_priority.default_history_path = saved_def_hist
            if saved_pp is None:
                os.environ.pop("PYTHONPATH", None)
            else:
                os.environ["PYTHONPATH"] = saved_pp


def test_p13_opt_in_priority_ordering_changed_new_tests_and_no_shadowing() -> None:
    if not _has_pytest():
        print("  SKIP (pytest not installed in current Python)")
        return
    with tempfile.TemporaryDirectory() as td:
        tmp_root = Path(td)
        (tmp_root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8", newline="\n")
        (tmp_root / "src").mkdir(parents=True, exist_ok=True)
        (tmp_root / "tests").mkdir(parents=True, exist_ok=True)
        (tmp_root / "src" / "imports.py").write_text(
            "PROJECT_MARKER = 'user_project_imports'\n",
            encoding="utf-8",
            newline="\n",
        )
        log_helper = (
            "import json\n"
            "import os\n"
            "from pathlib import Path\n"
            "import imports\n\n"
            "_LOG = Path(__file__).resolve().parents[1] / 'opt_order.json'\n\n"
            "def _log(name: str) -> None:\n"
            "    assert getattr(imports, 'PROJECT_MARKER', None) == 'user_project_imports'\n"
            "    arr = json.loads(_LOG.read_text(encoding='utf-8')) if _LOG.is_file() else []\n"
            "    arr.append(name)\n"
            "    _LOG.write_text(json.dumps(arr), encoding='utf-8', newline='\\n')\n\n"
        )
        # 알파벳 순서는 Tier 3 -> Tier 2 -> Tier 1 -> changed 신규 테스트로 배치해 실제 재정렬을 증명한다
        (tmp_root / "tests" / "test_01_unrelated.py").write_text(
            log_helper + "def test_z_unrelated():\n    _log('test_z_unrelated')\n",
            encoding="utf-8",
            newline="\n",
        )
        (tmp_root / "tests" / "test_02_high_yield.py").write_text(
            log_helper + "def test_y_high_yield():\n    _log('test_y_high_yield')\n",
            encoding="utf-8",
            newline="\n",
        )
        (tmp_root / "tests" / "test_03_last_failed.py").write_text(
            log_helper
            + "def test_x_last_failed():\n"
            + "    _log('test_x_last_failed')\n"
            + "    assert os.environ.get('FAIL_TIER1') != '1'\n",
            encoding="utf-8",
            newline="\n",
        )
        (tmp_root / "tests" / "test_04_changed_new.py").write_text(
            log_helper
            + "def test_brand_new_a():\n    _log('test_brand_new_a')\n\n"
            + "def test_brand_new_b():\n    _log('test_brand_new_b')\n",
            encoding="utf-8",
            newline="\n",
        )

        hist_path = tmp_root / "cache" / "test_priority_history.json"
        test_priority.record_run(
            hist_path,
            commit_sha="c0",
            dirty_fp="clean",
            tests={
                "tests/test_01_unrelated.py::test_z_unrelated": {"outcome": "pass", "seconds": 0.1},
                "tests/test_02_high_yield.py::test_y_high_yield": {"outcome": "pass", "seconds": 0.1},
                "tests/test_03_last_failed.py::test_x_last_failed": {"outcome": "pass", "seconds": 0.1},
            },
            now_ts=10.0,
        )
        test_priority.record_run(
            hist_path,
            commit_sha="c1",
            dirty_fp="clean",
            tests={
                "tests/test_02_high_yield.py::test_y_high_yield": {"outcome": "fail", "seconds": 0.1},
            },
            now_ts=20.0,
        )
        test_priority.record_run(
            hist_path,
            commit_sha="c2",
            dirty_fp="clean",
            tests={
                "tests/test_01_unrelated.py::test_z_unrelated": {"outcome": "pass", "seconds": 0.1},
                "tests/test_02_high_yield.py::test_y_high_yield": {"outcome": "pass", "seconds": 0.1},
                "tests/test_03_last_failed.py::test_x_last_failed": {"outcome": "fail", "seconds": 0.1},
            },
            now_ts=30.0,
        )

        plan_path = tmp_root / "plan.json"
        wrote = test_priority.write_priority_plan(
            plan_path,
            hist_path,
            changed_files=["tests/test_04_changed_new.py"],
            top_ratio=1.0,
        )
        assert wrote is True
        plan_doc = json.loads(plan_path.read_text(encoding="utf-8"))
        assert plan_doc["changed_files"] == ["tests/test_04_changed_new.py"]

        log_path = tmp_root / "opt_order.json"
        base_env = {**os.environ, "PYTHONPATH": str(tmp_root / "src")}
        base_env.pop("FAIL_TIER1", None)

        # 1) 전체 통과 시 순서: Tier 1 -> changed 신규(수집 순서 유지) -> Tier 2 -> Tier 3, imports.py 미가림
        proc = py_adapter.run_priority_pytest(
            ["-q", "tests"],
            plan_file=plan_path,
            cwd=tmp_root,
            env=base_env,
            maxfail=1,
        )
        assert proc.returncode == 0, f"opt-in priority run failed: {proc.stdout}\n{proc.stderr}"
        got_order = json.loads(log_path.read_text(encoding="utf-8"))
        assert got_order == [
            "test_x_last_failed",
            "test_brand_new_a",
            "test_brand_new_b",
            "test_y_high_yield",
            "test_z_unrelated",
        ], f"unexpected opt-in order: {got_order}"

        # 2) Tier 1 실패 시 -x 로 즉시 중단 (Tier 2/3 미실행)
        log_path.unlink(missing_ok=True)
        proc_fail = py_adapter.run_priority_pytest(
            ["-q", "tests"],
            plan_file=plan_path,
            cwd=tmp_root,
            env={**base_env, "FAIL_TIER1": "1"},
            maxfail=1,
        )
        assert proc_fail.returncode != 0
        fail_order = json.loads(log_path.read_text(encoding="utf-8"))
        assert fail_order == ["test_x_last_failed"], f"expected fast-fail after tier 1, got {fail_order}"


def test_p14_concurrent_history_writes_preserved_by_lock() -> None:
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "test_priority_history.json"
        per_worker = 15

        # 1) 두 별도 프로세스의 동시 기록
        worker_code = (
            "import sys\n"
            f"sys.path.insert(0, {str(HARNESS_DIR)!r})\n"
            "import test_priority\n"
            "hp, prefix, count = sys.argv[1], sys.argv[2], int(sys.argv[3])\n"
            "for i in range(count):\n"
            "    test_priority.record_run(\n"
            "        hp,\n"
            "        commit_sha=f'{prefix}_{i}',\n"
            "        dirty_fp='clean',\n"
            "        tests={f'tests/test_{prefix}.py::test_{i}': {'outcome': 'pass', 'seconds': 0.01}},\n"
            "        now_ts=1000.0 + i,\n"
            "    )\n"
        )
        p1 = subprocess.Popen(
            [sys.executable, "-B", "-c", worker_code, str(hp), "procA", str(per_worker)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        p2 = subprocess.Popen(
            [sys.executable, "-B", "-c", worker_code, str(hp), "procB", str(per_worker)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        out1, err1 = p1.communicate(timeout=30)
        out2, err2 = p2.communicate(timeout=30)
        assert p1.returncode == 0, f"procA failed: {out1}\n{err1}"
        assert p2.returncode == 0, f"procB failed: {out2}\n{err2}"

        # 2) 두 스레드의 동시 기록
        barrier = threading.Barrier(2)
        thread_errors: list[BaseException] = []

        def _thread_worker(prefix: str) -> None:
            try:
                barrier.wait(timeout=5.0)
                for i in range(per_worker):
                    test_priority.record_run(
                        hp,
                        commit_sha=f"{prefix}_{i}",
                        dirty_fp="clean",
                        tests={f"tests/test_{prefix}.py::test_{i}": {"outcome": "pass", "seconds": 0.01}},
                        now_ts=2000.0 + i,
                    )
            except BaseException as exc:
                thread_errors.append(exc)

        t1 = threading.Thread(target=_thread_worker, args=("thrA",))
        t2 = threading.Thread(target=_thread_worker, args=("thrB",))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        assert not thread_errors, f"thread write errors: {thread_errors}"

        hist = test_priority.load_history(hp)
        for prefix in ("procA", "procB", "thrA", "thrB"):
            for i in range(per_worker):
                tid = f"tests/test_{prefix}.py::test_{i}"
                assert tid in hist["tests"], f"missing concurrent record: {tid}"
        assert len(hist["runs"]) == per_worker * 4, f"expected {per_worker * 4} runs, got {len(hist['runs'])}"
        assert hp.with_name(f"{hp.name}.lock").is_file()
        leftovers = [p.name for p in Path(td).iterdir() if p.name.endswith(".tmp")]
        assert leftovers == [], f"leftover temp files: {leftovers}"
        assert b"\r\n" not in hp.read_bytes()


def test_p15_fast_order_requires_feedback_and_never_writes_verdict_report() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp_root = Path(td)
        (tmp_root / "config").mkdir(parents=True, exist_ok=True)
        (tmp_root / "tests").mkdir(parents=True, exist_ok=True)
        (tmp_root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8", newline="\n")
        (tmp_root / "config" / "gates.toml").write_text(
            '[harness]\n'
            'feedback_gates = ["G2"]\n\n'
            '[[gate]]\n'
            'id = "G2"\n'
            'name = "unit tests"\n'
            'cmd = ["python", "-m", "pytest", "-q", "tests", "--junit-xml=reports/junit.xml"]\n'
            'test_report = "reports/junit.xml"\n',
            encoding="utf-8",
            newline="\n",
        )
        (tmp_root / "tests" / "test_sample.py").write_text(
            "def test_ok():\n    assert True\n",
            encoding="utf-8",
            newline="\n",
        )
        shutil.copytree(HARNESS_DIR, tmp_root / "harness", ignore=shutil.ignore_patterns("__pycache__", "selftest"))
        shutil.copytree(ROOT / "adapters", tmp_root / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
        git_env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        subprocess.run(["git", "init", "-q"], cwd=tmp_root, env=git_env, check=True)
        subprocess.run(["git", "add", "."], cwd=tmp_root, env=git_env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_root, env=git_env, check=True)

        rg_script = str(tmp_root / "harness" / "run_gates.py")
        run_env = {**os.environ, "HARNESS_LIVE_DISABLE": "1"}
        # 1) --fast-order 단독 실행은 종료 코드 2 로 거부되고 gate_report.json 을 만들지 않는다
        p_rej = subprocess.run(
            [sys.executable, "-B", rg_script, "--base", "HEAD", "--role", "implementer", "--wo", "WO-1", "--fast-order"],
            cwd=tmp_root,
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert p_rej.returncode == 2, f"expected exit 2, got {p_rej.returncode}: {p_rej.stdout}\n{p_rej.stderr}"
        assert "--feedback" in p_rej.stderr, f"expected --feedback hint in stderr: {p_rej.stderr}"
        assert not (tmp_root / "reports" / "gate_report.json").exists(), "gate_report.json must not be created"

        # 2) --feedback --fast-order 는 feedback_report.json(fast_order=True) 만 쓰고 이력을 오염시키지 않는다
        if not _has_pytest():
            print("  SKIP pytest subcase (pytest not installed in current Python)")
            return
        p_fb = subprocess.run(
            [sys.executable, "-B", rg_script, "--base", "HEAD", "--role", "implementer", "--wo", "WO-1", "--feedback", "--fast-order"],
            cwd=tmp_root,
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert p_fb.returncode == 0, f"expected exit 0 for feedback fast-order, got {p_fb.returncode}: {p_fb.stdout}\n{p_fb.stderr}"
        assert not (tmp_root / "reports" / "gate_report.json").exists(), "gate_report.json must not be created in feedback mode"
        fb_path = tmp_root / "reports" / "feedback_report.json"
        assert fb_path.is_file(), "feedback_report.json missing"
        fb_doc = json.loads(fb_path.read_text(encoding="utf-8"))
        assert fb_doc.get("fast_order") is True, f"expected fast_order=True in feedback report: {fb_doc}"
        assert fb_doc.get("passed") is True
        hist_path = test_priority.default_history_path(tmp_root)
        assert not hist_path.exists(), f"reordered fast-order feedback run must not write priority history: {hist_path}"


CASES = [
    ("P01", test_p01_valid_catch_promotes_to_tier2),
    ("P02", test_p02_flaky_same_state_excluded_from_tier2),
    ("P03", test_p03_env_error_and_collection_errors_ignored),
    ("P04", test_p04_yield_cost_ranking_fast_outranks_slow),
    ("P05", test_p05_three_tier_ordering_and_flaky_exclusion),
    ("P06", test_p06_first_killer_counts_boost_score),
    ("P07", test_p07_pytest_plugin_bijection_and_adapter_injection),
    ("P08", test_p08_junit_parse_and_run_gates_fail_open),
    ("P09", test_p09_ring_buffer_bounds_and_atomic_write),
    ("P10", test_p10_default_verdict_gate_preserves_order_and_no_false_pass),
    ("P11", test_p11_default_verdict_gate_stateful_sequence_no_sticky_fail),
    ("P12", test_p12_default_verdict_gate_no_imports_module_shadowing),
    ("P13", test_p13_opt_in_priority_ordering_changed_new_tests_and_no_shadowing),
    ("P14", test_p14_concurrent_history_writes_preserved_by_lock),
    ("P15", test_p15_fast_order_requires_feedback_and_never_writes_verdict_report),
]


def main() -> int:
    failed = 0
    for code, fn in CASES:
        try:
            fn()
            print(f"{code} PASS  {fn.__name__}")
        except Exception as exc:
            failed += 1
            print(f"{code} FAIL  {fn.__name__}: {type(exc).__name__}: {exc}", file=sys.stderr)
    print(f"WO-H291 selftest: {len(CASES) - failed}/{len(CASES)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
