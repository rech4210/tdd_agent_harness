"""WO-H318 자기 검사: 생존 변이 유형별 요약 (harness/mutation_summary.py + run_gates 연동).

검증 케이스:
  S01  6개 유형 분류(비교·경계, 논리·조건, 산술·연산, 상수·리터럴, 반환·제어, 기타) 및 토큰 diff 정밀도
  S02  문자열 내부 연산자 · 부호 숫자(-1 -> 1) · 반환 화살표(->) · 공백만 다른 diff 오분류 방지
  S03  summarize_survived_mutants 결정적 타이브레이킹 · 0건 카테고리 제외 · 파일/샘플 절단
  S04  비정상/빈/비리스트 입력 방어 (예외 없음, 빈 요약 반환)
  S05  run_gates.mutation_gate fail-safe (훅 없음 · 빈 목록 · 비리스트 · 비정상 원소 · 예외 발생 · 요약기 예외)
  S06  LAST_MUTATION 정확히 6키 유지 + HW-42 LAST_G6_SURVIVED_SUMMARY / entry["survived_summary"] 보존
  S07  mutation_gate detail(before vs after) · gate_result survived_category_summary 포함/생략/깊은 복사/리셋 검증
  S08  survived==0 및 등가 규칙 전체 제외 시 생략
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
HARNESS_DIR = ROOT / "harness"
for _p in (str(ROOT), str(HARNESS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import mutation_summary as ms  # noqa: E402
import run_gates  # noqa: E402


def _make_sample_records() -> list[dict]:
    return [
        {
            "id": "pkg.auth.x_check__mutmut_1",
            "file": "src/pkg/auth.py",
            "func": "check",
            "change_sig": "@@ -3 +3 @@\n-    if age < 18:\n+    if age <= 18:",
            "func_body_hash": "h_auth_1",
            "preview": "- if age < 18: -> + if age <= 18:",
        },
        {
            "id": "pkg.auth.x_check__mutmut_2",
            "file": "src/pkg/auth.py",
            "func": "check",
            "change_sig": "@@ -4 +4 @@\n-    if ok and active:\n+    if ok or active:",
            "func_body_hash": "h_auth_1",
            "preview": "- if ok and active: -> + if ok or active:",
        },
        {
            "id": "pkg.auth.x_allow__mutmut_1",
            "file": "src/pkg/auth.py",
            "func": "allow",
            "change_sig": "@@ -9 +9 @@\n-    return True\n+    return False",
            "func_body_hash": "h_auth_2",
            "preview": "- return True -> + return False",
        },
        {
            "id": "pkg.calc.x_add__mutmut_1",
            "file": "src/pkg/calc.py",
            "func": "add",
            "change_sig": "@@ -2 +2 @@\n-    return a + b\n+    return a - b",
            "func_body_hash": "h_calc_1",
            "preview": "- return a + b -> + return a - b",
        },
        {
            "id": "pkg.calc.x_scale__mutmut_1",
            "file": "src/pkg/calc.py",
            "func": "scale",
            "change_sig": "@@ -5 +5 @@\n-    return x * 2\n+    return x * 3",
            "func_body_hash": "h_calc_2",
            "preview": "- return x * 2 -> + return x * 3",
        },
        {
            "id": "pkg.flow.x_guard__mutmut_1",
            "file": "src/pkg/flow.py",
            "func": "guard",
            "change_sig": "@@ -7 +7 @@\n-    raise ValueError('bad')\n+    pass",
            "func_body_hash": "h_flow_1",
            "preview": "- raise ValueError('bad') -> + pass",
        },
    ]


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(cid: str, ok: bool, info: str = "") -> None:
        rows.append((cid, bool(ok), info))

    # S01: All 6 categories
    sig_cases = [
        # 비교·경계
        ("-    if x < 10:\n+    if x <= 10:", ms.CAT_COMPARISON),
        ("-    if x > 0:\n+    if x >= 0:", ms.CAT_COMPARISON),
        ("-    if a == b:\n+    if a != b:", ms.CAT_COMPARISON),
        ("@@ -1 +1 @@\n-    return x < 0\n+    return x <= 0", ms.CAT_COMPARISON),
        # 논리·조건
        ("-    if a and b:\n+    if a or b:", ms.CAT_LOGICAL),
        ("-    if x:\n+    if not x:", ms.CAT_LOGICAL),
        ("-    return True\n+    return False", ms.CAT_LOGICAL),
        ("-    ok = true\n+    ok = false", ms.CAT_LOGICAL),
        ("-    if (a && b) {\n+    if (a || b) {", ms.CAT_LOGICAL),
        ("-    if (ok) {\n+    if (!ok) {", ms.CAT_LOGICAL),
        # 산술·연산
        ("-    return a + b\n+    return a - b", ms.CAT_ARITHMETIC),
        ("-    return a * b\n+    return a / b", ms.CAT_ARITHMETIC),
        ("-    return a // b\n+    return a % b", ms.CAT_ARITHMETIC),
        # 상수·리터럴
        ("-    return 0\n+    return 1", ms.CAT_LITERAL),
        ("-    return x\n+    return None", ms.CAT_LITERAL),
        ('-    msg = "hello"\n+    msg = "XXhelloXX"', ms.CAT_LITERAL),
        ("-    v = null\n+    v = 42", ms.CAT_LITERAL),
        ("-    if x == 0:\n+    if x == 1:", ms.CAT_LITERAL),
        # 반환·제어
        ("-    return value\n+    pass", ms.CAT_CONTROL),
        ("-    break\n+    continue", ms.CAT_CONTROL),
        ('-    raise ValueError("bad")\n+    pass', ms.CAT_CONTROL),
        ("-    throw new Error('x')\n+    return null", ms.CAT_CONTROL),
        # 기타
        ("", ms.CAT_OTHER),
        ("   \n@@ -1 +1 @@\n", ms.CAT_OTHER),
        ("-    foo(bar)\n+    foo(baz)", ms.CAT_OTHER),
    ]
    bad_s01 = [
        (sig, got, want)
        for sig, want in sig_cases
        if (got := ms.classify_change_sig(sig)) != want
    ]
    case("S01 6개 유형 분류 및 토큰 diff 정밀도", not bad_s01, repr(bad_s01))

    # S02: Edge cases
    edge_cases = [
        ('-    s = "a < b"\n+    s = "a <= b"', ms.CAT_LITERAL),
        ("-    return -1\n+    return 1", ms.CAT_LITERAL),
        ("-    return a[-1]\n+    return a[1]", ms.CAT_LITERAL),
        ("-    return f(-1)\n+    return f(1)", ms.CAT_LITERAL),
        ("-    return +1\n+    return +2", ms.CAT_LITERAL),
        ("-    return -1\n+    return +1", ms.CAT_LITERAL),
        ("-    return 값 - 1\n+    return 값 + 1", ms.CAT_ARITHMETIC),
        ("-    return a[0] - 1\n+    return a[0] + 1", ms.CAT_ARITHMETIC),
        ("-    return -x\n+    return x", ms.CAT_ARITHMETIC),
        ("-    def f(x) -> int:\n+    def f(x) -> str:", ms.CAT_OTHER),
        ("-    x = 1\n+    x = 1   ", ms.CAT_OTHER),
        ('-    raise ValueError("a")\n+    raise ValueError("b")', ms.CAT_LITERAL),
    ]
    bad_s02 = [
        (sig, got, want)
        for sig, want in edge_cases
        if (got := ms.classify_change_sig(sig)) != want
    ]
    case("S02 문자열 내 연산자·부호 숫자·화살표·공백만 다른 diff 오분류 방지", not bad_s02, repr(bad_s02))

    # S03: Deterministic tie-breaking + multi-file sorting + truncation
    tie_records = [
        {"file": "src/z.py", "func": "fn_b", "change_sig": "- a < b\n+ a <= b"},
        {"file": "src/z.py", "func": "fn_a", "change_sig": "- a + b\n+ a - b"},
        {"file": "src/a.py", "func": "fn_2", "change_sig": "- a == 0\n+ a == 1"},
        {"file": "src/a.py", "func": "fn_1", "change_sig": "- a == 0\n+ a == 2"},
        {"file": "src/a.py", "func": "fn_3", "change_sig": "- return x\n+ pass"},
        {"file": "src/a.py", "func": "fn_4", "change_sig": "- foo(x)\n+ foo(y)"},
        {"file": "src/b.py", "func": "fn_b1", "change_sig": "- return True\n+ return False"},
        {"file": "src/c.py", "func": "fn_c1", "change_sig": "- return True\n+ return False"},
    ]
    s_full = ms.summarize_survived_mutants(tie_records, max_files=2, max_samples=2)
    # Category counts: 논리·조건=2, 상수·리터럴=2, 기타=1, 반환·제어=1, 비교·경계=1, 산술·연산=1
    expected_cat_order = [
        ("논리·조건", 2),
        ("상수·리터럴", 2),
        ("기타", 1),
        ("반환·제어", 1),
        ("비교·경계", 1),
        ("산술·연산", 1),
    ]
    expected_file_order = [("src/a.py", 4), ("src/z.py", 2), ("src/b.py", 1), ("src/c.py", 1)]
    ok_s03 = (
        s_full["total"] == 8
        and list(s_full["by_category"].items()) == expected_cat_order
        and [(x["file"], x["count"]) for x in s_full["by_file"]] == expected_file_order
        and s_full["by_file"][0]["samples"] == ["fn_1", "fn_2"]
        and s_full["by_file"][1]["samples"] == ["fn_a", "fn_b"]
        and s_full["lines"] == [
            "생존 변이 유형 요약 (총 8건): 논리·조건 2건 · 상수·리터럴 2건 · 기타 1건 · 반환·제어 1건 · 비교·경계 1건 · 산술·연산 1건",
            "  - src/a.py (4건): fn_1, fn_2",
            "  - src/z.py (2건): fn_a, fn_b",
            "  - ... 외 2개 파일",
        ]
    )
    case("S03 결정적 타이브레이킹·다중 파일 정렬·max_files/max_samples 절단", ok_s03, repr(s_full))

    # Non-zero only check
    s_single = ms.summarize_survived_mutants([{"file": "src/one.py", "func": "f", "change_sig": "- a < b\n+ a <= b"}])
    ok_s03b = (
        s_single["by_category"] == {"비교·경계": 1}
        and s_single["lines"] == [
            "생존 변이 유형 요약 (총 1건): 비교·경계 1건",
            "  - src/one.py (1건): f",
        ]
    )
    case("S03b 0건 카테고리 제외 및 단일 파일 요약 줄", ok_s03b, repr(s_single))

    # S04: Malformed/empty/non-list inputs
    empty_res = {"total": 0, "by_category": {}, "by_file": [], "lines": []}
    s_mal = ms.summarize_survived_mutants([None, "bad", 123])  # type: ignore[list-item]
    s_nonlist = ms.summarize_survived_mutants("not-a-list")  # type: ignore[arg-type]
    s_empty = ms.summarize_survived_mutants([])
    s_missing_fields = ms.summarize_survived_mutants([{"id": "x_id"}])
    ok_s04 = (
        s_mal == empty_res
        and s_nonlist == empty_res
        and s_empty == empty_res
        and s_missing_fields["total"] == 1
        and s_missing_fields["by_category"] == {"기타": 1}
        and s_missing_fields["by_file"][0]["file"] == "<unknown>"
        and s_missing_fields["by_file"][0]["samples"] == ["x_id"]
    )
    case("S04 비정상/빈/비리스트 입력 방어 및 필드 누락 폴백", ok_s04, repr((s_mal, s_nonlist, s_missing_fields)))

    # S05-S08: Integration with run_gates.mutation_gate & gate_result
    old_adapter, old_root, old_runs, old_ms = (
        run_gates.ADAPTER,
        run_gates.ROOT,
        run_gates.RUNS,
        run_gates.mutation_summary,
    )
    mock_gate = {"id": "G6", "name": "mutation", "kind": "mutation", "min_score": 0.9}
    counts_fail = {"total": 10, "killed": 4, "survived": 6, "timeout": 0, "no_tests": 0, "suspicious": 0}
    expected_6 = {"total", "killed", "survived", "timeout", "no_tests", "excluded"}

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        run_gates.ROOT = tmp
        run_gates.RUNS = tmp / "reports" / "runs"
        try:
            # S05: fail-safe adapter cases
            fail_safe_ok = True
            fail_safe_notes: list[str] = []
            adapters = [
                ("missing_hook", SimpleNamespace(
                    run_mutation=lambda g, r, e: {"counts": dict(counts_fail)},
                    check_mutation_test_ids=lambda root, **kw: [],
                )),
                ("empty_list", SimpleNamespace(
                    run_mutation=lambda g, r, e: {"counts": dict(counts_fail)},
                    check_mutation_test_ids=lambda root, **kw: [],
                    collect_survived_mutants=lambda g: [],
                )),
                ("non_list", SimpleNamespace(
                    run_mutation=lambda g, r, e: {"counts": dict(counts_fail)},
                    check_mutation_test_ids=lambda root, **kw: [],
                    collect_survived_mutants=lambda g: {"bad": True},
                )),
                ("malformed_entries", SimpleNamespace(
                    run_mutation=lambda g, r, e: {"counts": dict(counts_fail)},
                    check_mutation_test_ids=lambda root, **kw: [],
                    collect_survived_mutants=lambda g: [None, "bad", 123],
                )),
                ("raising", SimpleNamespace(
                    run_mutation=lambda g, r, e: {"counts": dict(counts_fail)},
                    check_mutation_test_ids=lambda root, **kw: [],
                    collect_survived_mutants=lambda g: (_ for _ in ()).throw(RuntimeError("boom")),
                )),
            ]
            for label, ad in adapters:
                run_gates.ADAPTER = ad
                run_gates.LAST_MUTATION_SURVIVED_SUMMARY = {"stale": 1}
                ok_g, det_g = run_gates.mutation_gate(mock_gate)
                entry_g = run_gates.gate_result(mock_gate, ok_g, 1.0, det_g)
                if not (
                    ok_g is False
                    and set((run_gates.LAST_MUTATION or {}).keys()) == expected_6
                    and run_gates.LAST_MUTATION_SURVIVED_SUMMARY is None
                    and "survived_category_summary" not in entry_g
                    and "생존 변이 유형 요약" not in det_g
                ):
                    fail_safe_ok = False
                    fail_safe_notes.append(f"{label}: lm={run_gates.LAST_MUTATION} lms={run_gates.LAST_MUTATION_SURVIVED_SUMMARY}")

            # Raising mutation_summary.summarize_survived_mutants
            run_gates.ADAPTER = SimpleNamespace(
                run_mutation=lambda g, r, e: {"counts": dict(counts_fail)},
                check_mutation_test_ids=lambda root, **kw: [],
                collect_survived_mutants=lambda g: _make_sample_records(),
            )
            run_gates.mutation_summary = SimpleNamespace(
                summarize_survived_mutants=lambda recs: (_ for _ in ()).throw(ValueError("sum_boom"))
            )
            ok_sb, det_sb = run_gates.mutation_gate(mock_gate)
            entry_sb = run_gates.gate_result(mock_gate, ok_sb, 1.0, det_sb)
            if not (
                ok_sb is False
                and run_gates.LAST_MUTATION_SURVIVED_SUMMARY is None
                and "survived_category_summary" not in entry_sb
                and "생존 변이 유형 요약" not in det_sb
                and "[생존 변이 분류]" in det_sb
            ):
                fail_safe_ok = False
                fail_safe_notes.append("summarizer_raising")
            run_gates.mutation_summary = ms
            case("S05 어댑터/요약기 비정상·예외 fail-safe", fail_safe_ok, "; ".join(fail_safe_notes))

            # S06 & S07: Before (no hook) vs After (with hook)
            run_gates.ADAPTER = SimpleNamespace(
                run_mutation=lambda g, r, e: {"counts": dict(counts_fail)},
                check_mutation_test_ids=lambda root, **kw: [],
            )
            ok_before, det_before = run_gates.mutation_gate(mock_gate)
            entry_before = run_gates.gate_result(mock_gate, ok_before, 1.0, det_before)

            run_gates.ADAPTER = SimpleNamespace(
                run_mutation=lambda g, r, e: {"counts": dict(counts_fail)},
                check_mutation_test_ids=lambda root, **kw: [],
                collect_survived_mutants=lambda g: _make_sample_records(),
            )
            ok_after, det_after = run_gates.mutation_gate(mock_gate)
            entry_after = run_gates.gate_result(mock_gate, ok_after, 1.0, det_after)

            # Mutate entry_after copy to verify deep copy isolation
            entry_after["survived_category_summary"]["by_category"]["기타"] = 999
            entry_after_2 = run_gates.gate_result(mock_gate, ok_after, 1.0, det_after)

            ok_s06 = (
                set((run_gates.LAST_MUTATION or {}).keys()) == expected_6
                and set(entry_after["mutation"].keys()) == expected_6
                and entry_before["mutation"] == entry_after["mutation"]
                and run_gates.LAST_G6_SURVIVED_SUMMARY == {
                    "total": 6,
                    "new": 6,
                    "seen_before": 0,
                    "body_changed": 0,
                }
                and entry_after["survived_summary"] == {
                    "total": 6,
                    "new": 6,
                    "seen_before": 0,
                    "body_changed": 0,
                }
            )
            case(
                "S06 LAST_MUTATION 정확히 6키 유지 + HW-42 survived_summary 보존",
                ok_s06,
                f"mut={entry_after.get('mutation')} hw42={entry_after.get('survived_summary')}",
            )

            expected_first_summary = (
                "생존 변이 유형 요약 (총 6건): 논리·조건 2건 · 반환·제어 1건 · 비교·경계 1건 · 산술·연산 1건 · 상수·리터럴 1건"
            )
            idx_cat = det_after.find(expected_first_summary)
            idx_hw42 = det_after.find("[생존 변이 분류]")
            ok_s07 = (
                ok_before == ok_after is False
                and det_before.splitlines()[0] == det_after.splitlines()[0]
                and "생존 변이 유형 요약" not in det_before
                and "survived_category_summary" not in entry_before
                and 0 < idx_cat < idx_hw42
                and "  - src/pkg/auth.py (3건): check, allow" in det_after
                and "  - src/pkg/calc.py (2건): add, scale" in det_after
                and "  - src/pkg/flow.py (1건): guard" in det_after
                and entry_after_2["survived_category_summary"]["total"] == 6
                and "기타" not in entry_after_2["survived_category_summary"]["by_category"]
            )
            case("S07 before/after detail 비교 · survived_category_summary 깊은 복사 격리", ok_s07, det_after)

            # S08: survived==0 and all-excluded omit survived_category_summary, reset stale global
            run_gates.ADAPTER = SimpleNamespace(
                run_mutation=lambda g, r, e: {
                    "counts": {"total": 10, "killed": 10, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 0}
                },
                check_mutation_test_ids=lambda root, **kw: [],
                collect_survived_mutants=lambda g: _make_sample_records(),
            )
            ok_zero, det_zero = run_gates.mutation_gate(mock_gate)
            entry_zero = run_gates.gate_result(mock_gate, ok_zero, 1.0, det_zero)

            eq_gate = dict(mock_gate, equivalent_rules=["raise-message"])
            run_gates.ADAPTER = SimpleNamespace(
                run_mutation=lambda g, r, e: {
                    "counts": {"total": 10, "killed": 9, "survived": 1, "timeout": 0, "no_tests": 0, "suspicious": 0}
                },
                check_mutation_test_ids=lambda root, **kw: [],
                survivors=lambda rf, env: ["m1"],
                survivor_diff=lambda mid, rf, env: (["raise ValueError('a')"], ["raise ValueError('b')"]),
                equivalent=lambda rule, rem, add: rule == "raise-message",
                collect_survived_mutants=lambda g: [{"id": "m1", "file": "src/a.py", "func": "f", "change_sig": "- raise ValueError('a')\n+ raise ValueError('b')"}],
            )
            ok_eq, det_eq = run_gates.mutation_gate(eq_gate)
            entry_eq = run_gates.gate_result(eq_gate, ok_eq, 1.0, det_eq)

            ok_s08 = (
                ok_zero is True
                and run_gates.LAST_MUTATION_SURVIVED_SUMMARY is None
                and "survived_category_summary" not in entry_zero
                and "생존 변이 유형 요약" not in det_zero
                and ok_eq is True
                and run_gates.LAST_MUTATION_SURVIVED_SUMMARY is None
                and "survived_category_summary" not in entry_eq
                and "생존 변이 유형 요약" not in det_eq
            )
            case("S08 survived==0 및 등가 규칙 전체 제외 시 생략 + 이전 값 리셋", ok_s08, repr((det_zero, det_eq)))

            # S09: F04 main() early-exit resets LAST_MUTATION_SURVIVED_SUMMARY
            old_argv = sys.argv[:]
            try:
                run_gates.LAST_MUTATION_SURVIVED_SUMMARY = {"stale": 1}
                sys.argv = ["run_gates.py", "--fast-order"]
                rc_early = run_gates.main()
            finally:
                sys.argv = old_argv
            case(
                "S09 main() 조기 종료(--fast-order 단독) 시 LAST_MUTATION_SURVIVED_SUMMARY 리셋",
                rc_early == 2 and run_gates.LAST_MUTATION_SURVIVED_SUMMARY is None,
                f"rc={rc_early} val={run_gates.LAST_MUTATION_SURVIVED_SUMMARY}",
            )
        finally:
            run_gates.ADAPTER = old_adapter
            run_gates.ROOT = old_root
            run_gates.RUNS = old_runs
            run_gates.mutation_summary = old_ms

    failed = [r for r in rows if not r[1]]
    for cid, ok, info in rows:
        print(f"{'PASS' if ok else 'FAIL'}  {cid}" + (f" :: {info}" if not ok else ""))
    print(f"\n총 {len(rows)}건 중 통과 {len(rows) - len(failed)}건, 실패 {len(failed)}건")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
