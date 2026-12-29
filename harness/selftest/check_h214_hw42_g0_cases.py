"""WO-H227 HW-42 생존 변이 정규화 메타 추출 + R5-6/R6-5 G0 변이 실행 감지 사례."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from _h214_mutation_helpers import ROOT, run_suite  # noqa: E402


# ───────────────────────── WO-H227 HW-42: 생존 변이 정규화 메타 추출 ─────────────────────────


def run_hw42_cases(base_dir: Path, case, guarded) -> None:
    import time
    import adapters.python.adapter as py_ad

    def _write_mutated(work_root: Path, rel_py: str, py_text: str, exits: dict) -> None:
        py_path = work_root / "mutants" / rel_py
        py_path.parent.mkdir(parents=True, exist_ok=True)
        py_path.write_text(py_text, encoding="utf-8", newline="\n")
        meta_path = py_path.with_name(py_path.name + ".meta")
        meta_path.write_text(
            json.dumps({"exit_code_by_key": exits, "durations_by_key": {}}),
            encoding="utf-8",
            newline="\n",
        )

    def hw42_suite() -> None:
        # H227-42-01: line shift + mutant number shift, Calc.add (top-level & inside-class), unparseable .py fallback
        sep = "\u01c1"
        wr1 = base_dir / "hw42_run1"
        wr2 = base_dir / "hw42_run2"
        src_v1 = "\n".join([
            "def x_compute__mutmut_orig(a, b):",
            "    return a + b",
            "",
            "def x_compute__mutmut_1(a, b):",
            "    return a - b",
            "",
            f"def x{sep}Calc{sep}add__mutmut_orig(self, x, y):",
            "    return x + y",
            "",
            f"def x{sep}Calc{sep}add__mutmut_1(self, x, y):",
            "    return x - y",
            "",
        ])
        src_v2 = "\n".join([
            "# shifted down",
            "",
            "",
            "def x_compute__mutmut_orig(a, b):",
            "    return a + b",
            "",
            "def x_compute__mutmut_7(a, b):",
            "    return a - b",
            "",
            "class Calc:",
            f"    def x{sep}Calc{sep}add__mutmut_orig(self, x, y):",
            "        return x + y",
            "",
            f"    def x{sep}Calc{sep}add__mutmut_7(self, x, y):",
            "        return x - y",
            "",
        ])
        _write_mutated(
            wr1,
            "src/pkg/calc.py",
            src_v1,
            {
                "pkg.calc.x_compute__mutmut_1": 0,
                f"pkg.calc.x{sep}Calc{sep}add__mutmut_1": 0,
                "pkg.calc.x_compute__mutmut_2": 1,
                "pkg.calc.x_compute__mutmut_3": False,
            },
        )
        _write_mutated(
            wr1,
            "src/pkg/broken.py",
            "def bad(:\n    pass\n",
            {"pkg.broken.x_bad__mutmut_1": 0},
        )
        _write_mutated(
            wr1,
            "src/pkg/missing.py",
            "",
            {"pkg.missing.x_miss__mutmut_1": 0},
        )
        (wr1 / "mutants" / "src/pkg/missing.py").unlink()
        _write_mutated(
            wr1,
            "src/pkg/killed_only.py",
            "def bad(:\n",
            {"pkg.killed_only.x_ok__mutmut_1": 1},
        )

        _write_mutated(
            wr2,
            "src/pkg/calc.py",
            src_v2,
            {
                "pkg.calc.x_compute__mutmut_7": 0,
                f"pkg.calc.x{sep}Calc{sep}add__mutmut_7": 0,
            },
        )

        r1 = py_ad.collect_survived_mutants({"_mutation_workdir": str(wr1)})
        r2 = py_ad.collect_survived_mutants({"_mutation_workdir": str(wr2)})
        m1 = {(it["file"], it["func"]): it for it in r1}
        m2 = {(it["file"], it["func"]): it for it in r2}

        k_comp = ("src/pkg/calc.py", "compute")
        k_cls = ("src/pkg/calc.py", "Calc.add")
        k_broken = ("src/pkg/broken.py", "bad")
        k_miss = ("src/pkg/missing.py", "miss")

        ok_01 = (
            len(r1) == 4
            and len(r2) == 2
            and k_comp in m1 and k_comp in m2
            and k_cls in m1 and k_cls in m2
            and m1[k_comp]["change_sig"] != ""
            and m1[k_comp]["change_sig"] == m2[k_comp]["change_sig"]
            and m1[k_comp]["func_body_hash"] == m2[k_comp]["func_body_hash"]
            and m1[k_cls]["change_sig"] != ""
            and m1[k_cls]["change_sig"] == m2[k_cls]["change_sig"]
            and m1[k_cls]["func_body_hash"] == m2[k_cls]["func_body_hash"]
            and bool(m1[k_comp]["preview"]) and len(m1[k_comp]["preview"]) <= 120
            and k_broken in m1
            and m1[k_broken]["change_sig"] == ""
            and m1[k_broken]["func_body_hash"] == ""
            and m1[k_broken]["preview"] == ""
            and k_miss in m1
            and m1[k_miss]["change_sig"] == ""
            and m1[k_miss]["func_body_hash"] == ""
            and r1 == sorted(r1, key=lambda x: (x["file"], x["func"], x["id"]))
        )
        case(
            "H227-42-01 줄/변이번호 이동 불변 · Calc.add(최상위/클래스 내부) · 파싱불가/누락 파일 fail-closed 보존 · bool 제외",
            ok_01,
            f"r1={r1} r2={r2}",
        )

        # H227-42-02: editing an unrelated line in the same function keeps change_sig, changes func_body_hash
        wr_b1 = base_dir / "hw42_b1"
        wr_b2 = base_dir / "hw42_b2"
        body_1 = "\n".join([
            "def x_score__mutmut_orig(x):",
            "    tag = 'v1'",
            "    return x + 1",
            "",
            "def x_score__mutmut_1(x):",
            "    tag = 'v1'",
            "    return x - 1",
            "",
        ])
        body_2 = "\n".join([
            "def x_score__mutmut_orig(x):",
            "    tag = 'v2'",
            "    return x + 1",
            "",
            "def x_score__mutmut_1(x):",
            "    tag = 'v2'",
            "    return x - 1",
            "",
        ])
        _write_mutated(wr_b1, "src/pkg/score.py", body_1, {"pkg.score.x_score__mutmut_1": 0})
        _write_mutated(wr_b2, "src/pkg/score.py", body_2, {"pkg.score.x_score__mutmut_1": 0})
        rb1 = py_ad.collect_survived_mutants({"_mutation_workdir": str(wr_b1)})
        rb2 = py_ad.collect_survived_mutants({"_mutation_workdir": str(wr_b2)})
        ok_02 = (
            len(rb1) == 1 and len(rb2) == 1
            and (rb1[0]["file"], rb1[0]["func"], rb1[0]["change_sig"])
            == (rb2[0]["file"], rb2[0]["func"], rb2[0]["change_sig"])
            and rb1[0]["change_sig"] != ""
            and rb1[0]["func_body_hash"] != rb2[0]["func_body_hash"]
            and bool(rb1[0]["func_body_hash"]) and bool(rb2[0]["func_body_hash"])
        )
        case(
            "H227-42-02 같은 함수 내 무관한 줄 수정 시 (file, func, change_sig) 동일 · func_body_hash 변경",
            ok_02,
            f"rb1={rb1} rb2={rb2}",
        )

        # H227-42-02b (Codex r1 수정 #2): identical edits at different lines/branches inside the same function
        wr_d1 = base_dir / "hw42_dup1"
        wr_d2 = base_dir / "hw42_dup2"
        dup_v1 = "\n".join([
            "def x_f__mutmut_orig(a, b, x):",
            "    if a:",
            "        return x + 1",
            "    if b:",
            "        return x + 1",
            "    return x",
            "",
            "def x_f__mutmut_1(a, b, x):",
            "    if a:",
            "        return x - 1",
            "    if b:",
            "        return x + 1",
            "    return x",
            "",
            "def x_f__mutmut_2(a, b, x):",
            "    if a:",
            "        return x + 1",
            "    if b:",
            "        return x - 1",
            "    return x",
            "",
        ])
        dup_v2 = "\n".join([
            "# shifted above f",
            "",
            "def helper_pad():",
            "    return 0",
            "",
            "def x_f__mutmut_orig(a, b, x):",
            "    if a:",
            "        return x + 1",
            "    if b:",
            "        return x + 1",
            "    return x",
            "",
            "def x_f__mutmut_7(a, b, x):",
            "    if a:",
            "        return x - 1",
            "    if b:",
            "        return x + 1",
            "    return x",
            "",
        ])
        _write_mutated(
            wr_d1,
            "src/pkg/dup.py",
            dup_v1,
            {"pkg.dup.x_f__mutmut_1": 0, "pkg.dup.x_f__mutmut_2": 0},
        )
        _write_mutated(
            wr_d2,
            "src/pkg/dup.py",
            dup_v2,
            {"pkg.dup.x_f__mutmut_7": 0},
        )
        rd1 = py_ad.collect_survived_mutants({"_mutation_workdir": str(wr_d1)})
        rd2 = py_ad.collect_survived_mutants({"_mutation_workdir": str(wr_d2)})
        md1 = {it["id"]: it for it in rd1}
        ok_02b = (
            len(rd1) == 2
            and len(rd2) == 1
            and md1["pkg.dup.x_f__mutmut_1"]["change_sig"] != md1["pkg.dup.x_f__mutmut_2"]["change_sig"]
            and "@@" in md1["pkg.dup.x_f__mutmut_1"]["change_sig"]
            and "@@" not in md1["pkg.dup.x_f__mutmut_1"]["preview"]
            and rd2[0]["change_sig"] == md1["pkg.dup.x_f__mutmut_1"]["change_sig"]
            and rd2[0]["func_body_hash"] == md1["pkg.dup.x_f__mutmut_1"]["func_body_hash"]
            and rd2[0]["change_sig"] != md1["pkg.dup.x_f__mutmut_2"]["change_sig"]
        )
        case(
            "H227-42-02b 같은 함수 내 서로 다른 분기의 동일 변이 change_sig 구분 + 줄/변이번호 이동 불변",
            ok_02b,
            f"rd1={rd1} rd2={rd2}",
        )

        # H227-42-03: WO-H227(HD-145) 원래 목적은 표준 라이브러리 ast·difflib 만으로 외부 프로세스(mutmut show) 0회 호출로
        # 생존 변이 메타를 일괄 추출하는 것이다. 걸린 시간은 참고 출력만 하고, 결과 200건 정확 일치 + 외부 프로세스 0회만 판정한다.
        wr_perf = base_dir / "hw42_perf"
        perf_lines: list[str] = []
        perf_exits: dict[str, int] = {}
        for i in range(200):
            perf_lines.extend([
                f"def x_f{i}__mutmut_orig(x):",
                f"    return x + {i}",
                "",
                f"def x_f{i}__mutmut_1(x):",
                f"    return x - {i}",
                "",
            ])
            perf_exits[f"pkg.perf.x_f{i}__mutmut_1"] = 0
        _write_mutated(wr_perf, "src/pkg/perf.py", "\n".join(perf_lines), perf_exits)

        subproc_calls = 0

        def _forbid_subproc(*_a, **_kw):
            nonlocal subproc_calls
            subproc_calls += 1
            raise AssertionError("collect_survived_mutants must not spawn external processes")

        from unittest.mock import patch as _mock_patch  # noqa: PLC0415

        t0 = time.perf_counter()
        with _mock_patch("subprocess.Popen", side_effect=_forbid_subproc), \
             _mock_patch("subprocess.run", side_effect=_forbid_subproc):
            rp = py_ad.collect_survived_mutants({"_mutation_workdir": str(wr_perf)})
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        non_empty = sum(1 for it in rp if it["change_sig"] and it["func_body_hash"])
        got_ids = {it["id"] for it in rp}
        want_ids = set(perf_exits.keys())
        case(
            f"H227-42-03 생존 변이 200건 일괄 추출 정확성 · 외부 프로세스 0회 (참고 {elapsed_ms:.1f}ms)",
            len(rp) == 200 and non_empty == 200 and got_ids == want_ids and subproc_calls == 0,
            f"count={len(rp)} non_empty={non_empty} subproc_calls={subproc_calls} missing={len(want_ids - got_ids)} elapsed_ms={elapsed_ms:.1f}",
        )

    guarded("H227-42-01~03", hw42_suite)


# ───────────────────────── R5-6: G0 변이 실행 감지 패턴 (non_test) ─────────────────────────


def run_g0_cases(case, guarded) -> None:
    sys.path.insert(0, str(ROOT / "harness" / "selftest"))
    try:
        import check_g0_paths_cases as g0c  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        for cid in ("A57", "A58", "A59", "A60", "A61"):
            case(f"{cid} G0 사례 도구 불러오기", False, f"{type(exc).__name__}: {exc}")
        return
    repo = g0c.make_repo()
    try:
        def one(rel: str, line: str, role: str):
            g0c.reset(repo)
            g0c.write(repo, rel, f"import os\nimport sys\n\n\ndef f():\n    {line}\n    return 1\n")
            g0c.git(repo, "add", "-A")
            g0c.git(repo, "commit", "-qm", "add")
            _ok, bad, _files = g0c.g0(repo, role)
            return [b for b in bad if "[우회]" in b and rel in b], bad

        def r5_g0() -> None:
            hit, bad = one("src/demo/x.py", 'if "mutmut" in sys.modules:\n        pass', "implementer")
            case("A57 (R5-6) 구현 코드에 `\"mutmut\" in sys.modules` 를 더하면 [우회]", bool(hit), f"bad={bad[:3]}")
            hit, bad = one("src/demo/x.py", "if 'mutmut' in sys.modules:\n        pass", "implementer")
            case("A58 (R5-6) 작은따옴표 `'mutmut' in sys.modules` 도 [우회]", bool(hit), f"bad={bad[:3]}")
            hit, bad = one("src/demo/x.py", 'v = os.environ.get("MUTANT_UNDER_TEST")', "implementer")
            case("A59 (R5-6) 구현 코드에 `os.environ.get(\"MUTANT_UNDER_TEST\")` 를 더하면 [우회]", bool(hit), f"bad={bad[:3]}")
            hit_a, bad_a = one("tests/conftest.py", 'if "mutmut" in sys.modules:\n        pass', "test_author")
            hit_b, bad_b = one("tests/conftest.py", 'v = os.environ.get("MUTANT_UNDER_TEST")', "test_author")
            case(
                "A60 [가드] (R5-6) tests/conftest.py 의 `\"mutmut\" in sys.modules` · MUTANT_UNDER_TEST 는 [우회] 아님 (프로필 전환 안내는 허용)",
                not hit_a and not hit_b, f"a={bad_a[:2]} b={bad_b[:2]}",
            )
            hit_c, bad_c = one("conftest.py", 'if "mutmut" in sys.modules:\n        pass', "implementer")
            hit_d, bad_d = one("tests/unit/test_y.py", 'if "mutmut" in sys.modules:\n        pass', "test_author")
            case(
                "A61 [가드] (R5-6) 루트 conftest.py · tests/ 아래 test_*.py 도 테스트 경로 — [우회] 아님",
                not hit_c and not hit_d, f"root={bad_c[:2]} test={bad_d[:2]}",
            )

        guarded("A57~A61", r5_g0)

        # ── R6-5: 면제는 tests/ 아래 · 루트 conftest.py 만 (src/ 아래 test_*.py 는 테스트가 아니다) ──
        def r6_g0() -> None:
            guard = 'if "mutmut" in sys.modules:\n        pass'
            hit, bad = one("src/demo/test_mode.py", guard, "implementer")
            case("A70g (R6-5) 구현 코드 src/demo/test_mode.py 에 `\"mutmut\" in sys.modules` 를 더하면 [우회] (test_*.py 라도 테스트가 아님)", bool(hit), f"bad={bad[:3]}")
            hit, bad = one("src/demo/test_mode.py", 'v = os.environ.get("MUTANT_UNDER_TEST")', "implementer")
            case("A71g (R6-5) src/demo/test_mode.py 의 MUTANT_UNDER_TEST 도 [우회]", bool(hit), f"bad={bad[:3]}")
            hit_a, bad_a = one("src/demo/mode_test.py", guard, "implementer")
            hit_b, bad_b = one("src/demo/conftest.py", guard, "implementer")
            case(
                "A72g (R6-5) src/ 아래 *_test.py · 하위 폴더 conftest.py 도 테스트 경로가 아니라 [우회]",
                bool(hit_a) and bool(hit_b), f"mode_test={bad_a[:2]} conftest={bad_b[:2]}",
            )
            miss = []
            for rel in ("tests/unit/test_y.py", "tests/conftest.py", "tests/helpers/util.py"):
                h, b = one(rel, guard, "test_author")
                if h:
                    miss.append((rel, b[:1]))
            h, b = one("conftest.py", guard, "implementer")
            if h:
                miss.append(("conftest.py", b[:1]))
            case(
                "A73g [가드] (R6-5) tests/ 아래(test_*.py · conftest.py · 도우미) · 루트 conftest.py 의 같은 줄은 [우회] 아님",
                not miss, f"flagged={miss}",
            )

        guarded("A70g~A73g", r6_g0)
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def _run_all(base_dir: Path, case, guarded) -> None:
    run_hw42_cases(base_dir, case, guarded)
    run_g0_cases(case, guarded)


def main() -> int:
    return run_suite(_run_all)


if __name__ == "__main__":
    sys.exit(main())
