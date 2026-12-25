"""WO-H206 테스트 의미 판정 5종 사례 (GOAL5 후보 2, astra 후보 5 change + 사용자 결정 1~3).

계약 (harness/test_meaning.py · harness/run_gates.py · adapters/python/per_test_mutmut.py, dev/WO-H206.md):
  1. 측정 범위: run_gates.py 는 --slice 또는 --per-test-mutation 일 때만 테스트별 변이를 측정해
     reports/test_mutation.json 에 저장하고 G6 항목에 per_test 요약을 남긴다. 전체 게이트에서는
     측정하지 않으며 지난 reports/test_mutation.json 을 지운다. 등가 제외 변이는 분모·손실에서 뺀다.
  2. 단독 변이 0 후보: python harness/test_meaning.py candidates --report <경로> [--drop T1,T2] [--json]
     자동 삭제·게이트 차단 없이 후보로만 보고하고 개별 손실·공동 검출·일괄 제거 손실·순차 안전 부분집합을 비교한다.
  3. 검토자 패치 제안: python harness/test_meaning.py patch-check --patch <diff> [--root <경로>] [--json]
     작업 트리를 고치지 않고(applied=false) 테스트 경로 한정·이름 바꿈 양쪽 경로·탈출·바이너리를 검증하며
     기존 테스트 수정과 새 테스트 추가를 구분한다.
  4·5. 새 테스트 입장: python harness/test_meaning.py admission --base <기준> [--report <경로>] [--root <경로>] [--json]
     기준 대비 새로 추가된 테스트 함수에 요구·불변식·사고 ID(FR-### · INV-# · INV-G# · INC-#, 명세 정의 대조) 중 하나와
     입장 근거 4종(mutant · repro · boundary · independent) 중 하나를 요구한다. 기존 미태그 테스트는 보존한다.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "harness"), str(ROOT / "harness" / "selftest"), str(ROOT)]
from check_kpi_cases import PY, make_project  # noqa: E402


SPEC_BASIC = """# 기능 명세

## Requirements

- **FR-001**: 양수 금액을 받는다
- **FR-002**: 합계를 돌려준다

## Invariants

- **INV-1**: 잔액은 0 이상이다

## Boundary tables

| 입력 | 정의역 | 단위 | 근거 |
|:---|:---|:---|:---|
| amount | 0 이상 정수 | 원 | D-01 |
"""

PRODUCT_BASIC = """# 제품 불변식

- **INV-G1**: 거부된 요청은 상태를 바꾸지 않는다
"""


def git(p: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=p, capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()


def put(p: Path, rel: str, text: str) -> None:
    f = p / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8", newline="\n")


def commit(p: Path, files: dict[str, str], msg: str = "c") -> str:
    for rel, text in files.items():
        put(p, rel, text)
    git(p, "add", "-A")
    git(p, "commit", "-qm", msg)
    return git(p, "rev-parse", "HEAD")


def tm(cwd: Path, *a: str, as_json: bool = True) -> tuple[int, dict, str]:
    cmd = [PY, str(ROOT / "harness" / "test_meaning.py"), *a]
    if as_json:
        cmd.append("--json")
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    doc: dict = {}
    if as_json:
        try:
            doc = json.loads(r.stdout)
        except Exception:
            doc = {}
    return r.returncode, doc, (r.stdout + r.stderr)


def make_admission_repo(base_dir: Path, name: str, extra: dict[str, str] | None = None) -> tuple[Path, str]:
    p = base_dir / name
    p.mkdir(parents=True, exist_ok=True)
    git(p, "init", "-q")
    git(p, "config", "user.email", "t@example.com")
    git(p, "config", "user.name", "tester")
    git(p, "config", "gc.auto", "0")
    files = {
        ".gitignore": "__pycache__/\nreports/\n",
        "specs/001-demo/spec.md": SPEC_BASIC,
        "docs/PRODUCT.md": PRODUCT_BASIC,
        "tests/unit/test_money.py": (
            '"""금액 시험.\n\nguards: FR-001, INV-1\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_legacy_untagged_one():\n    assert 1 + 1 == 2\n\n"
            "def test_legacy_untagged_two():\n    assert 2 + 2 == 4\n"
        ),
    }
    if extra:
        files.update(extra)
    sha = commit(p, files, "base")
    return p, sha


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, bool(good), detail[-500:]))

    base = Path(tempfile.mkdtemp(prefix="h206-"))
    try:
        # ── ① 측정 범위 · 등가 제외 · Python 어댑터 수집 (T01 ~ T08) ──
        p1 = make_project(base, "rg_scope")
        fake_mut = p1 / "fake_mut.py"
        put(
            p1,
            "fake_mut.py",
            "import json, pathlib, sys\n"
            "mode = sys.argv[1]\n"
            "pathlib.Path('mutants').mkdir(exist_ok=True)\n"
            "if mode == 'stats':\n"
            "    pathlib.Path('mutants/mutmut-cicd-stats.json').write_text("
            "json.dumps({'total': 3, 'killed': 2, 'survived': 1, 'timeout': 0, 'no_tests': 0}), encoding='utf-8')\n"
            "elif mode == 'per_test':\n"
            "    out = sys.argv[2]\n"
            "    raw = {\n"
            "        'tests': {\n"
            "            'tests/unit/test_a.py::test_alpha': {'detected': ['m1', 'm2'], 'seconds': 0.05, 'runs': 2},\n"
            "            'tests/unit/test_a.py::test_beta': {'detected': ['m2'], 'seconds': 0.03, 'runs': 2},\n"
            "        },\n"
            "        'mutants': {\n"
            "            'm1': {'status': 'detected', 'killed_by': ['tests/unit/test_a.py::test_alpha']},\n"
            "            'm2': {'status': 'detected', 'killed_by': ['tests/unit/test_a.py::test_alpha', 'tests/unit/test_a.py::test_beta']},\n"
            "            'm3': {'status': 'survived', 'killed_by': []},\n"
            "        },\n"
            "    }\n"
            "    pathlib.Path(out).parent.mkdir(parents=True, exist_ok=True)\n"
            "    pathlib.Path(out).write_text(json.dumps(raw), encoding='utf-8')\n",
        )
        gates_toml = (
            '[harness]\nadapter = "python"\nlocked = ["tests/**"]\nfeedback_gates = ["G2"]\n\n'
            '[[gate]]\nid = "G2"\nname = "단위"\ncmd = ["python", "-c", "pass"]\n\n'
            '[[gate]]\nid = "G6"\nname = "변이"\nkind = "mutation"\n'
            'run = ["python", "fake_mut.py", "run"]\n'
            'stats = ["python", "fake_mut.py", "stats"]\n'
            'per_test = ["python", "fake_mut.py", "per_test", "{out}"]\n'
            'stats_file = "mutants/mutmut-cicd-stats.json"\nmin_score = 0.5\n'
        )
        slices_toml = '[slice.WO-1]\ntitle = "첫 조각"\nfiles = ["src/demo/a.py"]\ndepends = []\n'
        commit(p1, {"README.md": "# demo\n"}, "repo-init")
        base_sha = commit(
            p1,
            {
                "config/gates.toml": gates_toml,
                "config/slices.toml": slices_toml,
                "src/demo/a.py": "X = 1\n",
            },
            "init",
        )

        # T01: 슬라이스·옵션 없는 전체 게이트 → per_test 미실행 + 지난 test_mutation.json 삭제
        put(p1, "reports/test_mutation.json", '{"stale": true}\n')
        r_help = subprocess.run(
            [PY, "harness/run_gates.py", "--help"],
            cwd=p1, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        # Windows 에서 wrap_mutation 이 WSL 을 타지 않도록 Linux/직접 실행과 동등하게 adapter.wrap_mutation 을 확인하기 위해
        # p1 의 adapters/python/adapter.py 에 fake_mut 직접 호출 허용 또는 os.name 패치 대신 python 모듈 호출로 검증
        import run_gates as rg_mod
        from adapters.python import adapter as py_ad

        def run_g6_in_repo(repo: Path, cli_args: list[str], eq_survivors: list[tuple[str, str]] | None = None) -> tuple[int, str]:
            saved_root_rg = rg_mod.ROOT
            saved_gates = rg_mod.GATES
            saved_slices = rg_mod.SLICES
            saved_report = rg_mod.REPORT
            saved_runs = rg_mod.RUNS
            saved_ad_root = py_ad.ROOT
            saved_ad_pyproj = py_ad.PYPROJECT
            saved_argv = sys.argv[:]
            try:
                rg_mod.ROOT = repo
                rg_mod.GATES = repo / "config" / "gates.toml"
                rg_mod.SLICES = repo / "config" / "slices.toml"
                rg_mod.REPORT = repo / "reports" / "gate_report.json"
                rg_mod.RUNS = repo / "reports" / "runs"
                rg_mod.ADAPTER = py_ad
                py_ad.ROOT = repo
                py_ad.PYPROJECT = repo / "pyproject.toml"
                sys.argv = ["run_gates.py", *cli_args]
                with patch.object(py_ad, "wrap_mutation", side_effect=lambda cmd, env: cmd), \
                     patch("events.ROOT", repo), \
                     patch("events.EVENTS", repo / "reports" / "events.jsonl"):
                    if eq_survivors is not None:
                        with patch.object(rg_mod, "equivalent_survivors", return_value=eq_survivors):
                            rc = rg_mod.main()
                    else:
                        rc = rg_mod.main()
                rep_txt = (repo / "reports" / "gate_report.json").read_text(encoding="utf-8") if (repo / "reports" / "gate_report.json").is_file() else ""
                return rc, rep_txt
            except SystemExit as exc:
                return int(exc.code or 0), ""
            finally:
                rg_mod.ROOT = saved_root_rg
                rg_mod.GATES = saved_gates
                rg_mod.SLICES = saved_slices
                rg_mod.REPORT = saved_report
                rg_mod.RUNS = saved_runs
                py_ad.ROOT = saved_ad_root
                py_ad.PYPROJECT = saved_ad_pyproj
                sys.argv = saved_argv

        rc1, rep1 = run_g6_in_repo(p1, ["--role", "implementer", "--base", base_sha, "--only", "G6"])
        case(
            "T01 전체 게이트(--slice·--per-test-mutation 없음) → 측정 안 함 + 지난 test_mutation.json 삭제",
            "--per-test-mutation" in r_help.stdout
            and rc1 == 0
            and not (p1 / "reports" / "test_mutation.json").exists()
            and '"per_test"' not in rep1,
            rep1,
        )

        # T02: --slice 지정 → 자동 측정 + reports/test_mutation.json + gate_report per_test 요약
        rc2, rep2 = run_g6_in_repo(p1, ["--role", "implementer", "--base", base_sha, "--slice", "WO-1", "--only", "G6"])
        tm_file = p1 / "reports" / "test_mutation.json"
        tm_doc2 = json.loads(tm_file.read_text(encoding="utf-8")) if tm_file.is_file() else {}
        rep_doc2 = json.loads(rep2) if rep2 else {}
        g6_entry2 = next((g for g in rep_doc2.get("gates", []) if g.get("id") == "G6"), {})
        case(
            "T02 --slice WO-1 → test_mutation.json 저장(검출·단독·비용) + G6 per_test 요약",
            rc2 == 0
            and tm_doc2.get("slice") == "WO-1"
            and tm_doc2.get("tests", {}).get("tests/unit/test_a.py::test_alpha", {}).get("solo") == ["m1"]
            and tm_doc2.get("tests", {}).get("tests/unit/test_a.py::test_beta", {}).get("solo") == []
            and tm_doc2.get("zero_solo_candidates") == ["tests/unit/test_a.py::test_beta"]
            and g6_entry2.get("per_test", {}).get("zero_solo_candidates") == 1,
            json.dumps(tm_doc2, ensure_ascii=False),
        )

        # T03: --slice 없이 --per-test-mutation 명시 옵션만 지정해도 측정·저장
        tm_file.unlink(missing_ok=True)
        rc3, rep3 = run_g6_in_repo(p1, ["--role", "implementer", "--base", base_sha, "--only", "G6", "--per-test-mutation"])
        tm_doc3 = json.loads(tm_file.read_text(encoding="utf-8")) if tm_file.is_file() else {}
        case(
            "T03 --per-test-mutation 명시 옵션 → 슬라이스 없어도 측정·저장",
            rc3 == 0 and tm_file.is_file() and tm_doc3.get("slice") in ("", None)
            and "tests/unit/test_a.py::test_alpha" in tm_doc3.get("tests", {}),
            json.dumps(tm_doc3, ensure_ascii=False),
        )

        # T04: equivalent_rules 로 제외된 변이는 excluded_mutants 로 빠지고 detected·solo·손실에서 제외
        rc4, _ = run_g6_in_repo(
            p1,
            ["--role", "implementer", "--base", base_sha, "--slice", "WO-1", "--only", "G6"],
            eq_survivors=[("m3", "raise-message"), ("m1", "raise-message")],
        )
        tm_doc4 = json.loads(tm_file.read_text(encoding="utf-8")) if tm_file.is_file() else {}
        case(
            "T04 등가 제외 변이는 excluded_mutants 로 분리되고 테스트 detected·solo 에서 빠진다",
            rc4 == 0
            and sorted(tm_doc4.get("excluded_mutants", [])) == ["m1", "m3"]
            and "m1" not in tm_doc4.get("tests", {}).get("tests/unit/test_a.py::test_alpha", {}).get("detected", [])
            and "m3" not in tm_doc4.get("mutants", {}),
            json.dumps(tm_doc4, ensure_ascii=False),
        )

        # T05: 변이 전 기본 테스트 실패(killed=0, survived=0, total>0) → test_mutation.json 안 쓰고 실패
        tm_file.unlink(missing_ok=True)
        put(
            p1,
            "fake_mut_zero.py",
            "import json, pathlib\n"
            "pathlib.Path('mutants').mkdir(exist_ok=True)\n"
            "pathlib.Path('mutants/mutmut-cicd-stats.json').write_text("
            "json.dumps({'total': 4, 'killed': 0, 'survived': 0, 'timeout': 0, 'no_tests': 0}), encoding='utf-8')\n",
        )
        put(p1, "config/gates.toml", gates_toml.replace('["python", "fake_mut.py", "stats"]', '["python", "fake_mut_zero.py"]'))
        rc5, rep5 = run_g6_in_repo(p1, ["--role", "implementer", "--base", base_sha, "--only", "G6", "--per-test-mutation"])
        put(p1, "config/gates.toml", gates_toml)
        case(
            "T05 변이 전 테스트 실패 시 test_mutation.json 미생성 + G6 실패",
            rc5 == 1 and "변이 전 테스트가 실패" in rep5 and not tm_file.exists(),
            rep5,
        )

        # T06 ~ T08: adapters/python/per_test_mutmut.py 수집기 검증 (가짜 mutants/ + 가짜 러너)
        try:
            from adapters.python import per_test_mutmut as ptm
        except Exception as exc:
            ptm = None
            ptm_err = str(exc)
        else:
            ptm_err = ""

        if ptm is None:
            case("T06 per_test_mutmut 파동 실행·단일 테스트 단축·원본 meta 보존", False, ptm_err)
            case("T07 per_test_mutmut 미호출 수집 테스트(duration_by_test 전용) 포함", False, ptm_err)
            case("T08 per_test_mutmut __init__. 변이 키 충돌 분리 및 원래 키 귀속", False, ptm_err)
        else:
            mdir = base / "mut_unit" / "mutants"
            (mdir / "src" / "pkg").mkdir(parents=True, exist_ok=True)
            stats_payload = {
                "tests_by_mangled_function_name": {
                    "pkg.a.x_f": ["tests/test_a.py::test_1", "tests/test_a.py::test_2"],
                    "pkg.a.x_only": ["tests/test_a.py::test_1"],
                    "pkg.x_dup": ["tests/test_a.py::test_1", "tests/test_a.py::test_2"],
                },
                "duration_by_test": {
                    "tests/test_a.py::test_1": 0.01,
                    "tests/test_a.py::test_2": 0.02,
                    "tests/test_a.py::test_idle": 0.005,
                },
            }
            (mdir / "mutmut-stats.json").write_text(json.dumps(stats_payload), encoding="utf-8")
            meta_a = {
                "exit_code_by_key": {
                    "pkg.a.x_f__mutmut_1": 1,       # killed, 2 assoc tests -> wave run
                    "pkg.a.x_f__mutmut_2": 36,      # timeout, 2 assoc tests -> wave run
                    "pkg.a.x_f__mutmut_3": 0,       # survived -> 0 runs
                    "pkg.a.x_only__mutmut_1": 1,    # killed, 1 assoc test -> 0 extra runs (shortcut!)
                    "pkg.a.x_untested__mutmut_1": 33,  # no tests -> 0 runs
                },
                "durations_by_key": {
                    "pkg.a.x_f__mutmut_1": 0.04,
                    "pkg.a.x_f__mutmut_2": 0.5,
                    "pkg.a.x_f__mutmut_3": 0.03,
                    "pkg.a.x_only__mutmut_1": 0.015,
                    "pkg.a.x_untested__mutmut_1": 0.0,
                },
                "hash_by_function_name": {},
                "type_check_error_by_key": {},
                "estimated_durations_by_key": {},
                "source_span_by_key": {},
                "removed_span_by_key": {},
            }
            meta_init = {
                "exit_code_by_key": {
                    "pkg.__init__.x_dup__mutmut_1": 1,
                    "pkg.x_dup__mutmut_1": 1,
                },
                "durations_by_key": {
                    "pkg.__init__.x_dup__mutmut_1": 0.02,
                    "pkg.x_dup__mutmut_1": 0.02,
                },
                "hash_by_function_name": {},
                "type_check_error_by_key": {},
                "estimated_durations_by_key": {},
                "source_span_by_key": {},
                "removed_span_by_key": {},
            }
            meta_a_path = mdir / "src" / "pkg" / "a.py.meta"
            meta_i_path = mdir / "src" / "pkg" / "__init__.py.meta"
            meta_a_bytes = json.dumps(meta_a, indent=2).encode("utf-8")
            meta_a_path.write_bytes(meta_a_bytes)
            meta_i_path.write_text(json.dumps(meta_init, indent=2), encoding="utf-8")

            calls: list[tuple[str, str]] = []

            def fake_eval_pair(mutant_submit_name: str, canonical_key: str, test_name: str) -> tuple[int, float]:
                calls.append((canonical_key, test_name))
                # mutmut_1 killed by both test_1 and test_2; mutmut_2 timed out only on test_2
                if canonical_key == "pkg.a.x_f__mutmut_1":
                    return 1, 0.012
                if canonical_key == "pkg.a.x_f__mutmut_2":
                    return (36, 0.25) if test_name.endswith("test_2") else (0, 0.01)
                if canonical_key == "pkg.__init__.x_dup__mutmut_1":
                    return (1, 0.011) if test_name.endswith("test_1") else (0, 0.01)
                if canonical_key == "pkg.x_dup__mutmut_1":
                    return (1, 0.013) if test_name.endswith("test_2") else (0, 0.01)
                return 0, 0.01

            raw_res = ptm.collect_per_test_from_mutants_dir(mdir, pair_runner=fake_eval_pair)
            called_keys = {k for k, _ in calls}
            case(
                "T06 per_test_mutmut 파동 실행·단일 테스트 단축·survived 생략·원본 meta 불변",
                "pkg.a.x_only__mutmut_1" not in called_keys
                and "pkg.a.x_f__mutmut_3" not in called_keys
                and raw_res["mutants"]["pkg.a.x_only__mutmut_1"]["killed_by"] == ["tests/test_a.py::test_1"]
                and raw_res["mutants"]["pkg.a.x_f__mutmut_1"]["killed_by"] == ["tests/test_a.py::test_1", "tests/test_a.py::test_2"]
                and raw_res["mutants"]["pkg.a.x_f__mutmut_2"]["killed_by"] == ["tests/test_a.py::test_2"]
                and raw_res["mutants"]["pkg.a.x_f__mutmut_3"]["status"] == "survived"
                and meta_a_path.read_bytes() == meta_a_bytes,
                json.dumps(raw_res, ensure_ascii=False),
            )
            case(
                "T07 per_test_mutmut 변이 미호출 수집 테스트(test_idle)도 detected=[]·runs=0 으로 보존",
                "tests/test_a.py::test_idle" in raw_res["tests"]
                and raw_res["tests"]["tests/test_a.py::test_idle"]["detected"] == []
                and raw_res["tests"]["tests/test_a.py::test_idle"]["runs"] == 0,
                json.dumps(raw_res.get("tests", {}), ensure_ascii=False),
            )
            case(
                "T08 per_test_mutmut __init__. 변이 키와 일반 모듈 키 충돌 없이 원래 키로 귀속",
                raw_res["mutants"]["pkg.__init__.x_dup__mutmut_1"]["killed_by"] == ["tests/test_a.py::test_1"]
                and raw_res["mutants"]["pkg.x_dup__mutmut_1"]["killed_by"] == ["tests/test_a.py::test_2"],
                json.dumps(raw_res.get("mutants", {}), ensure_ascii=False),
            )

        # ── ② 단독 변이 0 후보 보고 및 제거 손실 비교 (T09 ~ T14) ──
        rep_cand_path = base / "cand_report.json"
        # t_keep: kills m_solo (solo) + m_safe
        # t_safe_dup: kills only m_safe (zero solo, co-detected with t_keep -> safe even if all candidates dropped!)
        # t_pair_a, t_pair_b: both kill m_pair (zero solo each, but dropping BOTH loses m_pair!)
        # t_empty: kills nothing (zero solo, unlinked)
        sample_raw = {
            "schema": 1,
            "slice": "WO-2",
            "tests": {
                "tests/test_x.py::test_keep": {"detected": ["m_solo", "m_safe"], "solo": ["m_solo"], "seconds": 0.04, "runs": 2},
                "tests/test_x.py::test_safe_dup": {"detected": ["m_safe"], "solo": [], "seconds": 0.03, "runs": 1},
                "tests/test_x.py::test_pair_a": {"detected": ["m_pair"], "solo": [], "seconds": 0.05, "runs": 1},
                "tests/test_x.py::test_pair_b": {"detected": ["m_pair"], "solo": [], "seconds": 0.06, "runs": 1},
                "tests/test_x.py::test_empty": {"detected": [], "solo": [], "seconds": 0.01, "runs": 0},
            },
            "mutants": {
                "m_solo": {"status": "detected", "killed_by": ["tests/test_x.py::test_keep"]},
                "m_safe": {"status": "detected", "killed_by": ["tests/test_x.py::test_keep", "tests/test_x.py::test_safe_dup"]},
                "m_pair": {"status": "detected", "killed_by": ["tests/test_x.py::test_pair_a", "tests/test_x.py::test_pair_b"]},
                "m_surv": {"status": "survived", "killed_by": []},
            },
            "excluded_mutants": [],
        }
        rep_cand_path.write_text(json.dumps(sample_raw), encoding="utf-8")

        c9, doc9, out9 = tm(base, "candidates", "--report", str(rep_cand_path))
        cand_ids = [c["test"] for c in doc9.get("candidates", [])]
        case(
            "T09 단독 변이 0 후보 4건 보고, 종료 0(게이트 차단·파일 삭제 없음)",
            c9 == 0
            and cand_ids == [
                "tests/test_x.py::test_empty",
                "tests/test_x.py::test_pair_a",
                "tests/test_x.py::test_pair_b",
                "tests/test_x.py::test_safe_dup",
            ]
            and rep_cand_path.is_file(),
            out9,
        )

        by_test = {c["test"]: c for c in doc9.get("candidates", [])}
        case(
            "T10 공동 검출 쌍(t_pair_a·t_pair_b): 개별 손실 0 이지만 후보 일괄 제거 손실에 m_pair 보고",
            by_test.get("tests/test_x.py::test_pair_a", {}).get("single_loss") == []
            and by_test.get("tests/test_x.py::test_pair_a", {}).get("at_risk_if_all_candidates_dropped") == ["m_pair"]
            and doc9.get("drop_all_candidates_lost") == ["m_pair"],
            json.dumps(doc9, ensure_ascii=False),
        )

        case(
            "T11 필수 테스트(t_keep)가 함께 잡는 m_safe 는 후보 전부를 지워도 잃지 않는다",
            by_test.get("tests/test_x.py::test_safe_dup", {}).get("at_risk_if_all_candidates_dropped") == []
            and "m_safe" not in doc9.get("drop_all_candidates_lost", []),
            json.dumps(by_test.get("tests/test_x.py::test_safe_dup", {}), ensure_ascii=False),
        )

        safe_sub = set(doc9.get("safe_drop_subset", []))
        case(
            "T12 손실 0 안전 제거 부분집합(safe_drop_subset)은 쌍 중 하나만 포함하고 둘 다 넣지 않는다",
            "tests/test_x.py::test_empty" in safe_sub
            and "tests/test_x.py::test_safe_dup" in safe_sub
            and len(safe_sub & {"tests/test_x.py::test_pair_a", "tests/test_x.py::test_pair_b"}) == 1,
            json.dumps(doc9, ensure_ascii=False),
        )

        c13a, doc13a, _ = tm(base, "candidates", "--report", str(rep_cand_path), "--drop", "tests/test_x.py::test_pair_a")
        c13b, doc13b, _ = tm(
            base,
            "candidates",
            "--report",
            str(rep_cand_path),
            "--drop",
            "tests/test_x.py::test_pair_a,tests/test_x.py::test_pair_b",
        )
        case(
            "T13 --drop 하나만 빼면 손실 0, 쌍 둘 다 빼면 m_pair 손실과 절감 비용 계산",
            c13a == 0
            and doc13a.get("dropped_lost") == []
            and c13b == 0
            and doc13b.get("dropped_lost") == ["m_pair"]
            and abs(float(doc13b.get("saved_seconds", 0.0)) - 0.11) < 1e-6,
            json.dumps(doc13b, ensure_ascii=False),
        )

        c14, _, out14 = tm(base, "candidates", "--report", str(rep_cand_path), "--drop", "tests/test_x.py::no_such_test", as_json=False)
        case(
            "T14 --drop 에 보고서에 없는 테스트 이름 → 종료 2 (오타로 손실 0 오판 방지)",
            c14 == 2 and ("없는 테스트" in out14 or "찾을 수 없" in out14),
            out14,
        )

        # ── ③ 독립 검토자 패치 제안 검증 (patch-check, T15 ~ T20) ──
        prepo, _ = make_admission_repo(base, "patch_repo")
        orig_test_bytes = (prepo / "tests" / "unit" / "test_money.py").read_bytes()

        diff_modify = (
            "diff --git a/tests/unit/test_money.py b/tests/unit/test_money.py\n"
            "--- a/tests/unit/test_money.py\n"
            "+++ b/tests/unit/test_money.py\n"
            "@@ -7,2 +7,3 @@ def test_legacy_untagged_one():\n"
            "-    assert 1 + 1 == 2\n"
            "+    assert 1 + 1 == 2\n"
            "+    assert 0 + 1 == 1\n"
        )
        f_mod = base / "mod.diff"
        f_mod.write_text(diff_modify, encoding="utf-8")
        c15, doc15, out15 = tm(prepo, "patch-check", "--patch", str(f_mod), "--root", str(prepo))
        case(
            "T15 기존 테스트만 수정하는 제안 diff → 종료 0, applied=false, strategy=modify_only, 작업 트리 불변",
            c15 == 0
            and doc15.get("applied") is False
            and doc15.get("mode") == "proposal_only"
            and doc15.get("strategy") == "modify_only"
            and doc15.get("added_tests") == []
            and (prepo / "tests" / "unit" / "test_money.py").read_bytes() == orig_test_bytes,
            out15,
        )

        diff_add = (
            "diff --git a/tests/unit/test_money.py b/tests/unit/test_money.py\n"
            "--- a/tests/unit/test_money.py\n"
            "+++ b/tests/unit/test_money.py\n"
            "@@ -10,0 +11,4 @@\n"
            "+def test_brand_new_case():\n"
            "+    # FR-001 | basis: boundary: 0 경계\n"
            "+    assert 0 >= 0\n"
        )
        f_add = base / "add.diff"
        f_add.write_text(diff_add, encoding="utf-8")
        c16, doc16, out16 = tm(prepo, "patch-check", "--patch", str(f_add), "--root", str(prepo))
        case(
            "T16 새 테스트 함수만 추가하는 제안 diff → 종료 0, added_tests 집계 + 기존 테스트 수정 우선 안내",
            c16 == 0
            and doc16.get("applied") is False
            and doc16.get("added_tests") == ["test_brand_new_case"]
            and bool(doc16.get("prefer_existing_note"))
            and (prepo / "tests" / "unit" / "test_money.py").read_bytes() == orig_test_bytes,
            out16,
        )

        diff_src = (
            "diff --git a/src/demo/money.py b/src/demo/money.py\n"
            "--- a/src/demo/money.py\n"
            "+++ b/src/demo/money.py\n"
            "@@ -1 +1 @@\n"
            "-X = 1\n"
            "+X = 2\n"
        )
        diff_spec = (
            "diff --git a/specs/001-demo/spec.md b/specs/001-demo/spec.md\n"
            "--- a/specs/001-demo/spec.md\n"
            "+++ b/specs/001-demo/spec.md\n"
            "@@ -1 +1 @@\n"
            "-# 기능 명세\n"
            "+# 바뀐 명세\n"
        )
        f_src = base / "src.diff"
        f_spec = base / "spec.diff"
        f_src.write_text(diff_src, encoding="utf-8")
        f_spec.write_text(diff_spec, encoding="utf-8")
        c17a, doc17a, _ = tm(prepo, "patch-check", "--patch", str(f_src), "--root", str(prepo))
        c17b, doc17b, _ = tm(prepo, "patch-check", "--patch", str(f_spec), "--root", str(prepo))
        case(
            "T17 제품 코드(src/) 또는 명세(specs/)를 건드리는 패치 제안 → 종료 1 차단",
            c17a == 1
            and "src/demo/money.py" in json.dumps(doc17a)
            and c17b == 1
            and "specs/001-demo/spec.md" in json.dumps(doc17b),
            f"{doc17a} / {doc17b}",
        )

        diff_rename = (
            "diff --git a/src/demo/money.py b/tests/unit/test_renamed.py\n"
            "similarity index 90%\n"
            "rename from src/demo/money.py\n"
            "rename to tests/unit/test_renamed.py\n"
            "--- a/src/demo/money.py\n"
            "+++ b/tests/unit/test_renamed.py\n"
            "@@ -1 +1 @@\n"
            "-X = 1\n"
            "+def test_ok(): assert True\n"
        )
        f_ren = base / "ren.diff"
        f_ren.write_text(diff_rename, encoding="utf-8")
        c18, doc18, _ = tm(prepo, "patch-check", "--patch", str(f_ren), "--root", str(prepo))
        case(
            "T18 비테스트 경로에서 테스트 경로로 이름 바꾸기(rename) 패치 → 양쪽 경로 검사로 종료 1 차단",
            c18 == 1 and "src/demo/money.py" in json.dumps(doc18),
            json.dumps(doc18, ensure_ascii=False),
        )

        diff_trav = (
            "--- a/../outside/test_evil.py\n"
            "+++ b/../outside/test_evil.py\n"
            "@@ -0,0 +1 @@\n"
            "+def test_x(): pass\n"
        )
        diff_bin = (
            "diff --git a/tests/unit/test_bin.py b/tests/unit/test_bin.py\n"
            "GIT binary patch\n"
            "literal 4\n"
            "LcmZQz0000000000\n"
        )
        f_trav = base / "trav.diff"
        f_bin = base / "bin.diff"
        f_empty = base / "empty.diff"
        f_trav.write_text(diff_trav, encoding="utf-8")
        f_bin.write_text(diff_bin, encoding="utf-8")
        f_empty.write_text("그냥 설명 글입니다\n", encoding="utf-8")
        c19a, _, _ = tm(prepo, "patch-check", "--patch", str(f_trav), "--root", str(prepo))
        c19b, _, _ = tm(prepo, "patch-check", "--patch", str(f_bin), "--root", str(prepo))
        c19c, _, out19c = tm(prepo, "patch-check", "--patch", str(f_empty), "--root", str(prepo), as_json=False)
        case(
            "T19 경로 탈출(..)·바이너리 패치 → 종료 1 차단, diff 헤더 없는 텍스트 → 종료 2",
            c19a == 1 and c19b == 1 and c19c == 2 and "diff" in out19c.lower(),
            out19c,
        )

        # ── ④·⑤ 새 테스트 입장 조건 (admission, T21 ~ T32) ──
        # T21: 기존 미태그 테스트 본문 수정 → 새 테스트 아님 → 통과
        arepo, asha = make_admission_repo(base, "adm_21")
        put(
            arepo,
            "tests/unit/test_money.py",
            '"""금액 시험.\n\nguards: FR-001, INV-1\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_legacy_untagged_one():\n    assert 1 + 1 == 2\n    assert 3 + 3 == 6\n\n"
            "def test_legacy_untagged_two():\n    assert 2 + 2 == 4\n",
        )
        c21, doc21, out21 = tm(arepo, "admission", "--base", asha, "--root", str(arepo))
        case(
            "T21 기준 커밋에 이미 있던 미태그 테스트 본문 수정 → 새 테스트 0건으로 종료 0 통과",
            c21 == 0 and doc21.get("new_tests") == [] and doc21.get("violations") == [],
            out21,
        )

        # T22: 모듈 머리말에 guards 가 있어도 새 테스트 함수에 ID 가 없으면 차단
        arepo22, asha22 = make_admission_repo(base, "adm_22")
        put(
            arepo22,
            "tests/unit/test_money.py",
            (arepo22 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + "\ndef test_new_without_id():\n    # basis: boundary: 0원 경계\n    assert 0 == 0\n",
        )
        c22, doc22, _ = tm(arepo22, "admission", "--base", asha22, "--root", str(arepo22))
        case(
            "T22 모듈 머리말 guards 가 있어도 새 테스트 함수에 요구·불변식·사고 ID 없으면 종료 1(missing_id)",
            c22 == 1 and any(v.get("kind") == "missing_id" for v in doc22.get("violations", [])),
            json.dumps(doc22, ensure_ascii=False),
        )

        # T23: 요구 ID(FR-001) + 변이 보고서에서 기존 테스트가 못 잡는 변이 검출(매개변수화 포함) → basis 주석 없이도 자동 mutant 증명
        arepo23, asha23 = make_admission_repo(base, "adm_23")
        put(
            arepo23,
            "tests/unit/test_money.py",
            (arepo23 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + '\ndef test_new_kills_novel():\n    """FR-001 양수 검증."""\n    assert 5 > 0\n',
        )
        rep23 = base / "rep23.json"
        rep23.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "tests": {
                        "tests/unit/test_money.py::test_legacy_untagged_one": {"detected": ["m_old"], "solo": [], "seconds": 0.01, "runs": 1},
                        "tests/unit/test_money.py::test_new_kills_novel[case1]": {"detected": ["m_old", "m_novel"], "solo": ["m_novel"], "seconds": 0.01, "runs": 1},
                    },
                    "mutants": {
                        "m_old": {"status": "detected", "killed_by": ["tests/unit/test_money.py::test_legacy_untagged_one", "tests/unit/test_money.py::test_new_kills_novel[case1]"]},
                        "m_novel": {"status": "detected", "killed_by": ["tests/unit/test_money.py::test_new_kills_novel[case1]"]},
                    },
                }
            ),
            encoding="utf-8",
        )
        c23, doc23, out23 = tm(arepo23, "admission", "--base", asha23, "--report", str(rep23), "--root", str(arepo23))
        case(
            "T23 요구 ID + 변이 보고서 신규 변이 검출(매개변수화 포함) → mutant 근거 자동 인정으로 종료 0",
            c23 == 0
            and len(doc23.get("new_tests", [])) == 1
            and doc23["new_tests"][0].get("basis") == "mutant"
            and doc23["new_tests"][0].get("novel_mutants") == ["m_novel"],
            out23,
        )

        # T24: 불변식 ID(INV-1, INV-G1) + basis: boundary → 신규 변이 0개 보고서가 있어도 종료 0 통과
        arepo24, asha24 = make_admission_repo(base, "adm_24")
        put(
            arepo24,
            "tests/unit/test_money.py",
            (arepo24 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + "\n# INV-1, INV-G1\n# basis: boundary: 0원 하한과 최대 정수 직전 경계\ndef test_zero_boundary():\n    assert 0 >= 0\n",
        )
        rep24_zero = base / "rep24_zero.json"
        rep24_zero.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "tests": {
                        "tests/unit/test_money.py::test_legacy_untagged_one": {"detected": ["m_old"], "solo": [], "seconds": 0.01, "runs": 1},
                        "tests/unit/test_money.py::test_zero_boundary": {"detected": ["m_old"], "solo": [], "seconds": 0.01, "runs": 1},
                    },
                    "mutants": {
                        "m_old": {"status": "detected", "killed_by": ["tests/unit/test_money.py::test_legacy_untagged_one", "tests/unit/test_money.py::test_zero_boundary"]},
                    },
                }
            ),
            encoding="utf-8",
        )
        c24, doc24, out24 = tm(arepo24, "admission", "--base", asha24, "--report", str(rep24_zero), "--root", str(arepo24))
        case(
            "T24 불변식 ID(INV-1·INV-G1) + 새 경계(boundary) 근거 → 신규 변이 0개여도 종료 0 통과",
            c24 == 0 and doc24.get("new_tests", [{}])[0].get("basis") == "boundary",
            out24,
        )

        # T25: 사고 ID(INC-12) + 실제 정의된 사고 원장(reports/incidents.md) + 기존 실패 재현(repro) → 종료 0 통과
        arepo25, asha25 = make_admission_repo(
            base,
            "adm_25",
            extra={"reports/incidents.md": "# 사고 기록\n\n## INC-12 한글 조합 중 Enter 이중 전송\n"},
        )
        put(
            arepo25,
            "tests/unit/test_money.py",
            (arepo25 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + '\ndef test_incident_repro():\n    """INC-12 | basis: repro: INC-12 한글 조합 중 Enter 이중 전송 회귀 재현."""\n    assert True\n',
        )
        c25, doc25, out25 = tm(arepo25, "admission", "--base", asha25, "--root", str(arepo25))
        case(
            "T25 실재하는 사고 ID(INC-12) + 기존 실패 재현(repro) → 종료 0 통과",
            c25 == 0
            and doc25.get("new_tests", [{}])[0].get("ids") == ["INC-12"]
            and doc25.get("new_tests", [{}])[0].get("basis") == "repro",
            out25,
        )

        # T26: 한글 표기 '입장 근거: 독립 검증 — ...' + 클래스 독스트링 요구 ID 상속 → 종료 0 통과
        arepo26, asha26 = make_admission_repo(base, "adm_26")
        put(
            arepo26,
            "tests/unit/test_money.py",
            (arepo26 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + '\nclass TestHttpLayer:\n    """FR-002 계층 검증."""\n\n'
            + '    def test_roundtrip_http(self):\n        # 입장 근거: 독립 검증 — 도메인 계산과 HTTP 직렬화 응답 계층 교차 확인\n        assert True\n',
        )
        c26, doc26, out26 = tm(arepo26, "admission", "--base", asha26, "--report", str(rep24_zero), "--root", str(arepo26))
        case(
            "T26 클래스 독스트링 FR-002 + 한글 '입장 근거: 독립 검증' → 신규 변이 0개여도 종료 0 통과",
            c26 == 0
            and doc26.get("new_tests", [{}])[0].get("basis") == "independent"
            and "FR-002" in doc26.get("new_tests", [{}])[0].get("ids", []),
            out26,
        )

        # T27: 요구 ID 는 있으나 신규 변이 검출도 0이고 비변이 근거 표기도 없음 → 종료 1 (missing_basis)
        arepo27, asha27 = make_admission_repo(base, "adm_27")
        put(
            arepo27,
            "tests/unit/test_money.py",
            (arepo27 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + '\ndef test_no_basis():\n    """FR-001 단순 중복 단언."""\n    assert 1 > 0\n',
        )
        c27, doc27, _ = tm(arepo27, "admission", "--base", asha27, "--report", str(rep24_zero), "--root", str(arepo27))
        case(
            "T27 ID 는 있으나 신규 변이도 0이고 입장 근거 표기도 없으면 종료 1(missing_basis)",
            c27 == 1 and any(v.get("kind") == "missing_basis" for v in doc27.get("violations", [])),
            json.dumps(doc27, ensure_ascii=False),
        )

        # T28: basis: mutant 라고 주장했으나 실제 변이 보고서에서 신규 변이 검출이 0건 → 종료 1 (mutant_not_proven)
        arepo28, asha28 = make_admission_repo(base, "adm_28")
        put(
            arepo28,
            "tests/unit/test_money.py",
            (arepo28 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + '\ndef test_fake_mutant_claim():\n    """FR-001 | basis: mutant: 새 변이를 잡는다고 주장."""\n    assert 1 > 0\n',
        )
        c28, doc28, _ = tm(arepo28, "admission", "--base", asha28, "--report", str(rep24_zero), "--root", str(arepo28))
        case(
            "T28 basis: mutant 주장이나 변이 보고서에서 신규 검출 변이가 0개면 종료 1(mutant_not_proven)",
            c28 == 1 and any(v.get("kind") == "mutant_not_proven" for v in doc28.get("violations", [])),
            json.dumps(doc28, ensure_ascii=False),
        )

        # T29: 명세에 정의되지 않은 가짜 FR-999 / INV-999 인용 → 종료 1 (undefined_id)
        arepo29, asha29 = make_admission_repo(base, "adm_29")
        put(
            arepo29,
            "tests/unit/test_money.py",
            (arepo29 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + '\ndef test_bogus_id():\n    """FR-999 | basis: boundary: 없는 요구 번호 복사."""\n    assert True\n',
        )
        c29, doc29, _ = tm(arepo29, "admission", "--base", asha29, "--root", str(arepo29))
        case(
            "T29 명세에 없는 가짜 ID(FR-999) 인용 → 종료 1(undefined_id)",
            c29 == 1 and any(v.get("kind") == "undefined_id" for v in doc29.get("violations", [])),
            json.dumps(doc29, ensure_ascii=False),
        )

        # T30: 설명 없는 빈 근거 태그('# basis: boundary:') → 종료 1 (missing_basis_detail)
        arepo30, asha30 = make_admission_repo(base, "adm_30")
        put(
            arepo30,
            "tests/unit/test_money.py",
            (arepo30 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + '\ndef test_empty_detail():\n    """FR-001\n    basis: boundary:\n    """\n    assert True\n',
        )
        c30, doc30, _ = tm(arepo30, "admission", "--base", asha30, "--root", str(arepo30))
        case(
            "T30 구체 설명이 비어 있는 형식만 복사한 근거(basis: boundary:) → 종료 1(missing_basis_detail)",
            c30 == 1 and any(v.get("kind") == "missing_basis_detail" for v in doc30.get("violations", [])),
            json.dumps(doc30, ensure_ascii=False),
        )

        # T31: 미추적(untracked) 한글 경로 새 테스트 파일의 미태그 테스트도 검출
        arepo31, asha31 = make_admission_repo(base, "adm_31")
        put(arepo31, "tests/unit/test_새파일.py", "def test_untracked_untagged():\n    assert True\n")
        c31, doc31, _ = tm(arepo31, "admission", "--base", asha31, "--root", str(arepo31))
        case(
            "T31 미추적(untracked) 한글 경로 새 테스트 파일도 빠짐없이 검사해 종료 1 차단",
            c31 == 1 and any("test_새파일.py" in v.get("test", "") for v in doc31.get("violations", [])),
            json.dumps(doc31, ensure_ascii=False),
        )

        # T32: 문법 오류(SyntaxError) 새 테스트 파일 → 종료 1(syntax_error), 잘못된 --base/--report → 종료 2
        arepo32, asha32 = make_admission_repo(base, "adm_32")
        put(arepo32, "tests/unit/test_broken.py", "def test_oops(:\n    pass\n")
        c32a, doc32a, _ = tm(arepo32, "admission", "--base", asha32, "--root", str(arepo32))
        c32b, _, out32b = tm(arepo32, "admission", "--base", "--bad-flag", "--root", str(arepo32), as_json=False)
        c32c, _, out32c = tm(arepo32, "admission", "--base", asha32, "--report", str(base / "no_file.json"), "--root", str(arepo32), as_json=False)
        case(
            "T32 문법 오류 테스트 파일 → 종료 1(syntax_error), 잘못된 --base·없는 --report → 종료 2",
            c32a == 1
            and any(v.get("kind") == "syntax_error" for v in doc32a.get("violations", []))
            and c32b == 2
            and ("기준" in out32b or "인자" in out32b)
            and c32c == 2
            and ("보고서" in out32c or "파일" in out32c),
            f"{doc32a} | {out32b} | {out32c}",
        )

        # ── r1 독립 품질 검토(Codex gpt-6.3-astra) 지적 재현 사례 (T33 ~ T44) ──
        # T33 (F01 차단): per_test_file = "reports/" 또는 디렉터리 경로 → 보호 경로 침범으로 거부 & reports 폴더 삭제 금지
        p_f01 = make_project(base, "rg_f01")
        put(p_f01, "fake_mut.py", (p1 / "fake_mut.py").read_text(encoding="utf-8"))
        gates_f01 = gates_toml + 'per_test_file = "reports/"\n'
        sha_f01 = commit(
            p_f01,
            {"config/gates.toml": gates_f01, "config/slices.toml": slices_toml, "src/demo/a.py": "X = 1\n"},
            "init-f01",
        )
        put(p_f01, "reports/events.jsonl", '{"kind":"keep"}\n')
        rc_f01_full, _ = run_g6_in_repo(p_f01, ["--role", "implementer", "--base", sha_f01, "--only", "G6"])
        events_survived = (p_f01 / "reports" / "events.jsonl").is_file() and '{"kind":"keep"}' in (p_f01 / "reports" / "events.jsonl").read_text(encoding="utf-8")
        rc_f01_pt, rep_f01_pt = run_g6_in_repo(p_f01, ["--role", "implementer", "--base", sha_f01, "--slice", "WO-1", "--only", "G6"])
        case(
            "T33 (r1 F01) per_test_file='reports/' 디렉터리 설정 시 reports 삭제 금지 및 G6 경로 거부",
            events_survived and not rg_mod._valid_per_test_rel("reports/") and not rg_mod._valid_per_test_rel("reports") and rc_f01_pt == 1 and "허용되지 않" in rep_f01_pt,
            f"events={events_survived} rc={rc_f01_pt} rep={rep_f01_pt[-200:]}",
        )

        # T34 (F02 차단): per_test_mutmut 실행 중 pytest 오류(exit 2/4) 또는 detected 변이의 개별 검출자 0개 불일치 → 예외로 실패
        if ptm is None:
            case("T34 (r1 F02) per_test_mutmut 실행 오류·검출 불일치 시 조용히 killed_by=[] 저장하지 않고 실패", False, "no ptm")
        else:
            err_caught_4 = False
            err_caught_zero = False
            try:
                ptm.collect_per_test_from_mutants_dir(mdir, pair_runner=lambda sn, ck, t: (2, 0.01))
            except RuntimeError:
                err_caught_4 = True
            try:
                ptm.collect_per_test_from_mutants_dir(mdir, pair_runner=lambda sn, ck, t: (0, 0.01))
            except RuntimeError:
                err_caught_zero = True
            case(
                "T34 (r1 F02 · H214 A6) per_test_mutmut 실행 중단(exit 2)·검출 변이 재현 0건 불일치 시 실패 (exit 4 등 suspicious 는 A6 로 수집 오류 처리)",
                err_caught_4 and err_caught_zero,
                f"exit2={err_caught_4} zero={err_caught_zero}",
            )

        # T35 (F03 차단): difflib.unified_diff 형식(diff --git · a/ 접두 없이 두 파일 연속)에서 뒤 파일 src/ 변경 차단
        diff_difflib = (
            "--- tests/unit/test_money.py\n"
            "+++ tests/unit/test_money.py\n"
            "@@ -7,1 +7,1 @@\n"
            "-    assert 1 + 1 == 2\n"
            "+    assert 1 + 1 == 2  # ok\n"
            "--- src/pay.py\n"
            "+++ src/pay.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-x = 1\n"
            "+x = 2\n"
        )
        f_difflib = base / "difflib_multi.diff"
        f_difflib.write_text(diff_difflib, encoding="utf-8")
        c35, doc35, _ = tm(prepo, "patch-check", "--patch", str(f_difflib), "--root", str(prepo))
        case(
            "T35 (r1 F03) difflib.unified_diff 연속 다중 파일에서 두 번째 src/pay.py 헤더 감지 및 종료 1 차단",
            c35 == 1 and "src/pay.py" in json.dumps(doc35),
            json.dumps(doc35, ensure_ascii=False),
        )

        # T36 (F04 차단): 미태그 새 테스트를 git add(스테이지)한 뒤 작업 트리 파일만 원복해도 스테이지 본문 검사로 차단
        arepo36, asha36 = make_admission_repo(base, "adm_36")
        orig_36 = (arepo36 / "tests/unit/test_money.py").read_text(encoding="utf-8")
        put(arepo36, "tests/unit/test_money.py", orig_36 + "\ndef test_staged_sneak():\n    assert True\n")
        git(arepo36, "add", "tests/unit/test_money.py")
        put(arepo36, "tests/unit/test_money.py", orig_36)
        c36, doc36, _ = tm(arepo36, "admission", "--base", asha36, "--root", str(arepo36))
        case(
            "T36 (r1 F04) 스테이지(git add)에만 남고 작업 트리에서 되돌린 미태그 신규 테스트도 종료 1 차단",
            c36 == 1 and any("test_staged_sneak" in v.get("test", "") for v in doc36.get("violations", [])),
            json.dumps(doc36, ensure_ascii=False),
        )

        # T37 (F05 수정): 보고서의 detected 가 문자열("m1") 등 잘못된 스키마면 문자 순회 대신 종료 2 거부
        bad_rep37 = base / "bad_rep37.json"
        bad_rep37.write_text(
            json.dumps({"tests": {"tests/unit/test_money.py::test_x": {"detected": "m1"}}, "mutants": {}}),
            encoding="utf-8",
        )
        arepo37, asha37 = make_admission_repo(base, "adm_37")
        put(
            arepo37,
            "tests/unit/test_money.py",
            (arepo37 / "tests/unit/test_money.py").read_text(encoding="utf-8") + '\ndef test_x():\n    """FR-001"""\n    assert True\n',
        )
        c37a, _, out37a = tm(arepo37, "admission", "--base", asha37, "--report", str(bad_rep37), "--root", str(arepo37), as_json=False)
        c37b, _, out37b = tm(base, "candidates", "--report", str(bad_rep37), as_json=False)
        case(
            "T37 (r1 F05) 변이 보고서의 detected 가 배열이 아닌 문자열이면 admission·candidates 모두 종료 2 거부",
            c37a == 2 and c37b == 2,
            f"{c37a}:{out37a} | {c37b}:{out37b}",
        )

        # T38 (F06 수정): mutant 와 구체적 boundary 근거를 함께 적었을 때 신규 변이가 0개여도 유효한 boundary 근거로 통과
        arepo38, asha38 = make_admission_repo(base, "adm_38")
        put(
            arepo38,
            "tests/unit/test_money.py",
            (arepo38 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + "\n# FR-001\n# basis: mutant: 변이 기대\n# basis: boundary: 0원 하한 경계\ndef test_dual_basis():\n    assert 0 == 0\n",
        )
        c38, doc38, _ = tm(arepo38, "admission", "--base", asha38, "--report", str(rep24_zero), "--root", str(arepo38))
        case(
            "T38 (r1 F06) mutant 와 유효한 boundary 근거 병기 시 신규 변이 0개여도 boundary 로 종료 0 통과",
            c38 == 0 and doc38.get("new_tests", [{}])[0].get("basis") == "boundary",
            json.dumps(doc38, ensure_ascii=False),
        )

        # T39 (F07 수정): 기존 미태그 테스트 파일을 내용 변경 없이 git mv 이름 바꿈하면 기존 함수 하위 호환 유지(종료 0)
        arepo39, asha39 = make_admission_repo(base, "adm_39")
        git(arepo39, "mv", "tests/unit/test_money.py", "tests/unit/test_money_renamed.py")
        c39, doc39, _ = tm(arepo39, "admission", "--base", asha39, "--root", str(arepo39))
        case(
            "T39 (r1 F07) 기존 미태그 테스트 파일 git mv 이름 바꿈 시 기존 함수를 신규로 오판하지 않고 종료 0 통과",
            c39 == 0 and doc39.get("new_tests") == [],
            json.dumps(doc39, ensure_ascii=False),
        )

        # T40 (F08 수정): 직전 주석에 FR-001, 함수 독스트링 첫머리에 '''\"\"\"basis: boundary: 0원 하한\"\"\"''' 작성 시 인정
        arepo40, asha40 = make_admission_repo(base, "adm_40")
        put(
            arepo40,
            "tests/unit/test_money.py",
            (arepo40 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + '\n# FR-001\ndef test_doc_head_basis():\n    """basis: boundary: 0원 하한"""\n    assert True\n',
        )
        c40, doc40, _ = tm(arepo40, "admission", "--base", asha40, "--root", str(arepo40))
        case(
            "T40 (r1 F08) 독스트링 첫머리에 바로 적은 '\"\"\"basis: boundary: ...\"\"\"' 도 정상 인식해 종료 0 통과",
            c40 == 0 and doc40.get("new_tests", [{}])[0].get("basis") == "boundary",
            json.dumps(doc40, ensure_ascii=False),
        )

        # T41 (F09 수정): m1={A,B}, m2={A,C} 에서 최대 안전 제거 부분집합은 [A] (1개) 가 아니라 [B, C] (2개)
        rep_f09 = base / "rep_f09.json"
        rep_f09.write_text(
            json.dumps(
                {
                    "tests": {
                        "tests/t.py::test_a": {"detected": ["m1", "m2"], "seconds": 0.02, "runs": 2},
                        "tests/t.py::test_b": {"detected": ["m1"], "seconds": 0.02, "runs": 1},
                        "tests/t.py::test_c": {"detected": ["m2"], "seconds": 0.02, "runs": 1},
                    },
                    "mutants": {
                        "m1": {"status": "detected", "killed_by": ["tests/t.py::test_a", "tests/t.py::test_b"]},
                        "m2": {"status": "detected", "killed_by": ["tests/t.py::test_a", "tests/t.py::test_c"]},
                    },
                }
            ),
            encoding="utf-8",
        )
        c41, doc41, _ = tm(base, "candidates", "--report", str(rep_f09))
        case(
            "T41 (r1 F09) m1={A,B}·m2={A,C} 에서 최대 안전 제거 부분집합(safe_drop_subset)은 [B, C] 2개",
            c41 == 0 and doc41.get("safe_drop_subset") == ["tests/t.py::test_b", "tests/t.py::test_c"],
            json.dumps(doc41, ensure_ascii=False),
        )

        # T42 (F10 수정): 매개변수화 이름 안의 쉼표(tests/test_a.py::test_a[0,1])를 --drop 에 전달해도 쪼개지지 않음
        rep_f10 = base / "rep_f10.json"
        rep_f10.write_text(
            json.dumps(
                {
                    "tests": {
                        "tests/test_a.py::test_a[0,1]": {"detected": ["m1"], "seconds": 0.03, "runs": 1},
                        "tests/test_a.py::test_b": {"detected": ["m1"], "seconds": 0.02, "runs": 1},
                    },
                    "mutants": {
                        "m1": {"status": "detected", "killed_by": ["tests/test_a.py::test_a[0,1]", "tests/test_a.py::test_b"]},
                    },
                }
            ),
            encoding="utf-8",
        )
        c42, doc42, _ = tm(base, "candidates", "--report", str(rep_f10), "--drop", "tests/test_a.py::test_a[0,1]")
        case(
            "T42 (r1 F10) 매개변수화 테스트 이름 안의 쉼표(test_a[0,1])를 --drop 에서 대괄호 보존으로 정확히 해석",
            c42 == 0 and doc42.get("drop") == ["tests/test_a.py::test_a[0,1]"] and doc42.get("dropped_lost") == [],
            json.dumps(doc42, ensure_ascii=False),
        )

        # T43 (F11 수정): 한글 식별자 테스트 함수(def test_잔액():) 추가 패치도 added_tests 와 prefer_existing_note 집계
        diff_kor_fn = (
            "--- a/tests/unit/test_money.py\n"
            "+++ b/tests/unit/test_money.py\n"
            "@@ -10,0 +11,3 @@\n"
            "+def test_잔액():\n"
            "+    assert 100 > 0\n"
        )
        f_kor = base / "kor_fn.diff"
        f_kor.write_text(diff_kor_fn, encoding="utf-8")
        c43, doc43, _ = tm(prepo, "patch-check", "--patch", str(f_kor), "--root", str(prepo))
        case(
            "T43 (r1 F11) 한글 식별자 신규 테스트(def test_잔액) 패치도 added_tests·strategy=add_only 집계",
            c43 == 0 and doc43.get("added_tests") == ["test_잔액"] and doc43.get("strategy") == "add_only" and bool(doc43.get("prefer_existing_note")),
            json.dumps(doc43, ensure_ascii=False),
        )

        # T44 (F12 수정): 한 hunk 안에서 기존 함수 단언 추가 + 새 테스트 함수 추가가 함께 있으면 modified_hunks=1 · strategy=mixed
        diff_mixed_hunk = (
            "--- a/tests/unit/test_money.py\n"
            "+++ b/tests/unit/test_money.py\n"
            "@@ -8,2 +8,6 @@ def test_legacy_untagged_one():\n"
            "     assert 1 + 1 == 2\n"
            "+    assert 2 + 2 == 4\n"
            "+\n"
            "+def test_added_in_same_hunk():\n"
            "+    assert 3 + 3 == 6\n"
        )
        f_mix = base / "mixed_hunk.diff"
        f_mix.write_text(diff_mixed_hunk, encoding="utf-8")
        c44, doc44, _ = tm(prepo, "patch-check", "--patch", str(f_mix), "--root", str(prepo))
        case(
            "T44 (r1 F12) 같은 hunk 에서 기존 함수 수정과 신규 함수 추가가 함께 있으면 modified_hunks=1·strategy=mixed",
            c44 == 0 and doc44.get("modified_hunks") == 1 and doc44.get("added_tests") == ["test_added_in_same_hunk"] and doc44.get("strategy") == "mixed",
            json.dumps(doc44, ensure_ascii=False),
        )

        # T45 (r2 R2-01 권고): 여러 줄 데코레이터(@parametrize(\n ... \n))와 여러 줄 서명 신규 테스트만 추가한 hunk → modified_hunks=0 · strategy=add_only
        diff_multiline_new = (
            "--- a/tests/unit/test_money.py\n"
            "+++ b/tests/unit/test_money.py\n"
            "@@ -10,0 +11,8 @@\n"
            "+@mark_param(\n"
            "+    'x',\n"
            "+    [1, 2],\n"
            "+)\n"
            "+def test_multi_sig(\n"
            "+    x,\n"
            "+):\n"
            "+    assert x > 0\n"
        )
        f_ml = base / "ml_new.diff"
        f_ml.write_text(diff_multiline_new, encoding="utf-8")
        c45, doc45, _ = tm(prepo, "patch-check", "--patch", str(f_ml), "--root", str(prepo))
        case(
            "T45 (r2 R2-01) 여러 줄 데코레이터·여러 줄 서명 신규 테스트 순수 추가 hunk → modified_hunks=0·strategy=add_only",
            c45 == 0 and doc45.get("modified_hunks") == 0 and doc45.get("added_tests") == ["test_multi_sig"] and doc45.get("strategy") == "add_only",
            json.dumps(doc45, ensure_ascii=False),
        )

        # ── Claude 맹검 재검토 r1 지적(F01 ~ F03) 및 사용자 확정 1-A / 2-A 추가 조건 (T46 ~ T52) ──
        # T46 (맹검 r1 F02): --report 없이 'basis: mutant: ...' 주석만 적으면 증명되지 않은 mutant 로 거부(exit 1)
        arepo46, asha46 = make_admission_repo(base, "adm_46")
        put(
            arepo46,
            "tests/unit/test_money.py",
            (arepo46 / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + '\ndef test_unproven_mutant_no_report():\n    """FR-001 | basis: mutant: 보고서 없이 주석만 적음."""\n    assert 1 == 1\n',
        )
        c46, doc46, _ = tm(arepo46, "admission", "--base", asha46, "--root", str(arepo46))
        case(
            "T46 (맹검 F02) --report 없이 basis: mutant 주석만 적으면 mutant_not_proven 으로 종료 1 거부",
            c46 == 1 and any(v.get("kind") == "mutant_not_proven" for v in doc46.get("violations", [])),
            json.dumps(doc46, ensure_ascii=False),
        )

        # T47 (1-A 1단계): GT 게이트가 새 테스트 함수의 ID 누락을 잠금 전에 차단하고, ID 가 있으면 통과하며 기준 커밋을 출력·로그에 기록
        p_gt = make_project(base, "rg_1a_gt")
        gt_gates_toml = (
            '[harness]\nadapter = "python"\nlocked = ["tests/**"]\n\n'
            '[[gate]]\nid = "GT"\nname = "요구 추적성"\nkind = "traceability"\n'
            'requirements = ["specs/*/spec.md"]\ndecisions = ["reports/decisions.md"]\n'
            'modules = ["tests/**/test_*.py"]\nchecks = ["header", "id_format", "forward", "backward"]\n'
        )
        gt_slices_toml = '[slice.WO-1]\ntitle = "첫 조각"\nfiles = ["src/demo/a.py"]\ndepends = []\n'
        gt_base_sha = commit(
            p_gt,
            {
                "config/gates.toml": gt_gates_toml,
                "config/slices.toml": gt_slices_toml,
                "specs/001-demo/spec.md": "# Spec\n\n- **FR-001**: 양수 허용\n",
                "reports/decisions.md": "# 결정\n\n## D-01 정수 단위\n",
                "tests/unit/test_a.py": (
                    '"""모듈 머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_existing_legacy():\n    assert 1 == 1\n"
                ),
            },
            "gt-base",
        )
        put(
            p_gt,
            "tests/unit/test_a.py",
            (p_gt / "tests/unit/test_a.py").read_text(encoding="utf-8")
            + "\ndef test_missing_id_in_gt():\n    assert 2 == 2\n",
        )
        rc47_fail, rep47_fail = run_g6_in_repo(
            p_gt, ["--role", "test_author", "--base", gt_base_sha, "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        put(
            p_gt,
            "tests/unit/test_a.py",
            '"""모듈 머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_existing_legacy():\n    assert 1 == 1\n\n"
            "def test_tagged_for_gt():\n    \"\"\"FR-001: 변이 보고서 전 단계에서도 ID 만 있으면 GT 통과.\"\"\"\n    assert 2 == 2\n",
        )
        rc47_ok, rep47_ok = run_g6_in_repo(
            p_gt, ["--role", "test_author", "--base", gt_base_sha, "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        rep47_doc = json.loads(rep47_ok) if rep47_ok else {}
        gt_entry47 = next((g for g in rep47_doc.get("gates", []) if g.get("id") == "GT"), {})
        ev47_lines = [
            json.loads(ln)
            for ln in (p_gt / "reports" / "events.jsonl").read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ] if (p_gt / "reports" / "events.jsonl").is_file() else []
        last_ev47 = ev47_lines[-1] if ev47_lines else {}
        case(
            "T47 (1-A 1단계) GT 가 새 테스트 함수 ID 누락을 차단하고 ID 기재 시 통과하며 기준 커밋을 게이트 출력·보고서·로그에 기록",
            rc47_fail == 1
            and "missing_id" in rep47_fail
            and rc47_ok == 0
            and gt_entry47.get("admission", {}).get("base_sha") == gt_base_sha
            and gt_entry47.get("admission", {}).get("new_tests_count") == 1
            and gt_base_sha[:10] in gt_entry47.get("detail", "")
            and last_ev47.get("gt_admission_base") == gt_base_sha
            and last_ev47.get("gt_new_tests") == 1,
            f"fail=({rc47_fail},{rep47_fail[-160:]}) ok=({rc47_ok},{gt_entry47},{last_ev47})",
        )

        # T48 (1-A 2단계 + 1-A 추가): G6 잠금 전 기준 우선순위(명시 옵션 > 선행 closed 태그 > 잠금 커밋 부모) 및 기준 미해석 시 실패
        p_g6 = make_project(base, "rg_1a_g6")
        put(
            p_g6,
            "fake_mut_1a.py",
            "import json, pathlib, sys\n"
            "mode = sys.argv[1]\n"
            "pathlib.Path('mutants').mkdir(exist_ok=True)\n"
            "if mode == 'stats':\n"
            "    pathlib.Path('mutants/mutmut-cicd-stats.json').write_text("
            "json.dumps({'total': 2, 'killed': 2, 'survived': 0, 'timeout': 0, 'no_tests': 0}), encoding='utf-8')\n"
            "elif mode == 'per_test':\n"
            "    out = sys.argv[2]\n"
            "    novel = pathlib.Path('NOVEL_FLAG').exists()\n"
            "    new_det = ['m2'] if novel else ['m1']\n"
            "    m2_killers = ['tests/unit/test_a.py::test_new_in_slice'] if novel else ['tests/unit/test_a.py::test_old']\n"
            "    raw = {\n"
            "        'tests': {\n"
            "            'tests/unit/test_a.py::test_old': {'detected': ['m1'] if novel else ['m1', 'm2'], 'seconds': 0.01, 'runs': 1},\n"
            "            'tests/unit/test_a.py::test_new_in_slice': {'detected': new_det, 'seconds': 0.01, 'runs': 1},\n"
            "        },\n"
            "        'mutants': {\n"
            "            'm1': {'status': 'detected', 'killed_by': ['tests/unit/test_a.py::test_old']},\n"
            "            'm2': {'status': 'detected', 'killed_by': m2_killers},\n"
            "        },\n"
            "    }\n"
            "    pathlib.Path(out).write_text(json.dumps(raw), encoding='utf-8')\n",
        )
        g6_1a_gates = (
            '[harness]\nadapter = "python"\nlocked = ["tests/**"]\n\n'
            '[[gate]]\nid = "G6"\nname = "변이"\nkind = "mutation"\n'
            'run = ["python", "fake_mut_1a.py", "run"]\n'
            'stats = ["python", "fake_mut_1a.py", "stats"]\n'
            'per_test = ["python", "fake_mut_1a.py", "per_test", "{out}"]\n'
            'stats_file = "mutants/mutmut-cicd-stats.json"\nmin_score = 0.5\n'
        )
        g6_1a_slices = (
            '[slice.WO-0]\ntitle = "선행"\nfiles = ["src/demo/pre.py"]\ndepends = []\n\n'
            '[slice.WO-1]\ntitle = "현재"\nfiles = ["src/demo/a.py"]\ndepends = ["WO-0"]\n'
        )
        sha_wo0_closed = commit(
            p_g6,
            {
                "config/gates.toml": g6_1a_gates,
                "config/slices.toml": g6_1a_slices,
                "specs/001-demo/spec.md": "# Spec\n\n- **FR-001**: 양수 허용\n",
                "src/demo/a.py": "X = 0\n",
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n"
                ),
            },
            "wo0-done",
        )
        git(p_g6, "tag", "wo0-closed")
        # 중간 커밋(wo0-closed 와 잠금 커밋 부모를 구분하기 위해 별도 문서 커밋 1개 추가)
        sha_mid = commit(p_g6, {"docs/note.md": "mid\n"}, "mid-note")
        # 잠금 커밋(wo1-base): 새 테스트가 <slice>-base 에 이미 커밋됨!
        sha_wo1_base = commit(
            p_g6,
            {
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n\n"
                    "def test_new_in_slice():\n    \"\"\"FR-001: 새 변이 검출 예정 테스트.\"\"\"\n    assert 1 == 1\n"
                ),
            },
            "wo1-lock-base",
        )
        git(p_g6, "tag", "wo1-base")
        # 구현 커밋: diff(wo1-base..HEAD) 에는 src/demo/a.py 만 있고 tests/ 변경은 0건!
        commit(p_g6, {"src/demo/a.py": "X = 1\n"}, "wo1-impl")

        # (a) NOVEL_FLAG 없음 → 새 테스트의 신규 변이 0개 & 예외 근거 없음 → 선행 wo0-closed 기준으로 찾아 G6 실패!
        rc48_fail, rep48_fail = run_g6_in_repo(
            p_g6, ["--role", "implementer", "--base", sha_wo1_base, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        # (b) NOVEL_FLAG 있음 → 신규 변이 m2 검출 → 통과 + 사용한 기준 커밋이 sha_wo0_closed(dep_closed_tag:wo0-closed)!
        put(p_g6, "NOVEL_FLAG", "1\n")
        rc48_dep, rep48_dep = run_g6_in_repo(
            p_g6, ["--role", "implementer", "--base", sha_wo1_base, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        doc48_dep = json.loads(rep48_dep) if rep48_dep else {}
        g6_48_dep = next((g for g in doc48_dep.get("gates", []) if g.get("id") == "G6"), {})

        # (c) 명시 옵션 --admission-base sha_mid 지정 시 선행 closed 태그보다 우선 적용!
        rc48_exp, rep48_exp = run_g6_in_repo(
            p_g6,
            [
                "--role", "implementer", "--base", sha_wo1_base, "--slice", "WO-1", "--wo", "WO-1",
                "--only", "G6", "--admission-base", sha_mid,
            ],
        )
        doc48_exp = json.loads(rep48_exp) if rep48_exp else {}
        g6_48_exp = next((g for g in doc48_exp.get("gates", []) if g.get("id") == "G6"), {})

        # (d) 선행 closed 태그가 없을 때(wo0-closed 태그 제거) 잠금 커밋 부모(sha_wo1_base^1 == sha_mid)로 자동 폴백!
        git(p_g6, "tag", "-d", "wo0-closed")
        rc48_par, rep48_par = run_g6_in_repo(
            p_g6, ["--role", "implementer", "--base", sha_wo1_base, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        doc48_par = json.loads(rep48_par) if rep48_par else {}
        g6_48_par = next((g for g in doc48_par.get("gates", []) if g.get("id") == "G6"), {})
        ev48_last = json.loads((p_g6 / "reports" / "events.jsonl").read_text(encoding="utf-8").splitlines()[-1])

        # (e) 부모 없는 진짜 루트 커밋을 --base 로 주고 closed 태그도 --admission-base 도 없으면(또는 미존재 --admission-base) 기준 해석 불가로 G6 실패!
        p_root_only = base / "rg_1a_true_root"
        p_root_only.mkdir(parents=True, exist_ok=True)
        shutil.copytree(ROOT / "harness", p_root_only / "harness", ignore=shutil.ignore_patterns("__pycache__", "selftest"))
        shutil.copytree(ROOT / "adapters", p_root_only / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
        git(p_root_only, "init", "-q", "-b", "main")
        git(p_root_only, "config", "user.email", "t@example.com")
        git(p_root_only, "config", "user.name", "tester")
        put(p_root_only, "fake_mut_1a.py", (p_g6 / "fake_mut_1a.py").read_text(encoding="utf-8"))
        sha_root_only = commit(
            p_root_only,
            {
                "config/gates.toml": g6_1a_gates,
                "config/slices.toml": '[slice.WO-1]\ntitle = "루트"\nfiles = ["src/demo/a.py"]\ndepends = []\n',
                "src/demo/a.py": "X = 1\n",
            },
            "single-root",
        )
        rc48_unres, rep48_unres = run_g6_in_repo(
            p_root_only, ["--role", "implementer", "--base", sha_root_only, "--slice", "WO-1", "--only", "G6"]
        )
        rc48_bad_opt, rep48_bad_opt = run_g6_in_repo(
            p_g6,
            [
                "--role", "implementer", "--base", sha_wo1_base, "--slice", "WO-1",
                "--only", "G6", "--admission-base", "nonexistent-ref-xyz",
            ],
        )

        case(
            "T48 (1-A 추가) G6 잠금 전 기준 우선순위(명시 옵션 > 선행 closed 태그 > 잠금 커밋 부모), 기준 미해석 시 실패, 출력·보고서·로그 기록",
            rc48_fail == 1
            and "missing_basis" in rep48_fail
            and rc48_dep == 0
            and g6_48_dep.get("admission", {}).get("base_sha") == sha_wo0_closed
            and "wo0-closed" in str(g6_48_dep.get("admission", {}).get("base_source", ""))
            and sha_wo0_closed[:10] in g6_48_dep.get("detail", "")
            and rc48_exp == 0
            and g6_48_exp.get("admission", {}).get("base_sha") == sha_mid
            and "explicit" in str(g6_48_exp.get("admission", {}).get("base_source", ""))
            and rc48_par == 0
            and g6_48_par.get("admission", {}).get("base_sha") == sha_mid
            and "lock_parent" in str(g6_48_par.get("admission", {}).get("base_source", ""))
            and ev48_last.get("g6_admission_base") == sha_mid
            and rc48_unres == 1
            and rc48_bad_opt == 1,
            f"fail={rc48_fail} dep=({rc48_dep},{g6_48_dep.get('admission')}) exp=({rc48_exp},{g6_48_exp.get('admission')}) par=({rc48_par},{g6_48_par.get('admission')}) unres=({rc48_unres},{rep48_unres[-160:]})",
        )

        # T49 (1-A 추가): GT 에서 새 테스트가 있었는데(테스트 커밋과 잠금 커밋 분리 등) G6 에서 새 테스트 0개로 나오면 실패
        p_mismatch = make_project(base, "rg_1a_mismatch")
        put(p_mismatch, "fake_mut_1a.py", (p_g6 / "fake_mut_1a.py").read_text(encoding="utf-8"))
        put(p_mismatch, "NOVEL_FLAG", "1\n")
        mm_gates = (
            '[harness]\nadapter = "python"\nlocked = ["tests/**"]\n\n'
            '[[gate]]\nid = "GT"\nname = "추적성"\nkind = "traceability"\n'
            'requirements = ["specs/*/spec.md"]\nmodules = ["tests/**/test_*.py"]\n'
            'checks = ["header", "id_format", "forward", "backward"]\n\n'
            + g6_1a_gates.split("\n\n", 1)[1]
        )
        sha_mm_pre = commit(
            p_mismatch,
            {
                "config/gates.toml": mm_gates,
                "config/slices.toml": '[slice.WO-1]\ntitle = "분리"\nfiles = ["src/demo/a.py"]\ndepends = []\n',
                "specs/001-demo/spec.md": "# Spec\n\n- **FR-001**: 양수 허용\n",
                "src/demo/a.py": "X = 0\n",
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n"
                ),
            },
            "pre-tests",
        )
        # Commit A: 테스트만 먼저 커밋하고 GT 실행 → 새 테스트 1개 기록됨!
        sha_mm_tests = commit(
            p_mismatch,
            {
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n\n"
                    "def test_new_in_slice():\n    \"\"\"FR-001: 새 테스트.\"\"\"\n    assert 1 == 1\n"
                ),
            },
            "commit-a-tests",
        )
        rc49_gt, _ = run_g6_in_repo(
            p_mismatch, ["--role", "test_author", "--base", sha_mm_pre, "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        # Commit B (잠금 커밋): test_lock.json 만 커밋 → sha_mm_lock^1 == sha_mm_tests(이미 새 테스트 포함!)
        sha_mm_lock = commit(p_mismatch, {"config/test_lock.json": "{}\n"}, "commit-b-lock")
        commit(p_mismatch, {"src/demo/a.py": "X = 1\n"}, "impl")

        rc49_g6_fail, rep49_g6_fail = run_g6_in_repo(
            p_mismatch, ["--role", "implementer", "--base", sha_mm_lock, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        rc49_g6_ok, _ = run_g6_in_repo(
            p_mismatch,
            [
                "--role", "implementer", "--base", sha_mm_lock, "--slice", "WO-1", "--wo", "WO-1",
                "--only", "G6", "--admission-base", sha_mm_pre,
            ],
        )
        case(
            "T49 (1-A 추가) GT 에서 새 테스트가 있었는데 G6 잠금 전 기준에서 0개로 나오면 실패하고 --admission-base 명시 시 통과",
            rc49_gt == 0 and rc49_g6_fail == 1 and "0개" in rep49_g6_fail and rc49_g6_ok == 0,
            f"gt={rc49_gt} g6_fail=({rc49_g6_fail},{rep49_g6_fail[-200:]}) g6_ok={rc49_g6_ok}",
        )

        # T50 (2-A 추가 (1)): INC-# · D-## · DEF-## · spec.md 경계 표 실재 확인 (형식만 맞는 인용은 불통과)
        spec_no_bt = "# 기능 명세\n\n## Requirements\n\n- **FR-001**: 양수 금액\n"
        # (a) repro: 사고 문서 없거나 미정의 INC-99 인용 시 불통과
        arepo50a, asha50a = make_admission_repo(base, "adm_50a", extra={"specs/001-demo/spec.md": spec_no_bt})
        put(
            arepo50a,
            "tests/unit/test_money.py",
            (arepo50a / "tests/unit/test_money.py").read_text(encoding="utf-8")
            + '\ndef test_fake_inc():\n    """FR-001 | basis: repro: INC-99 없는 사고 번호만 형식 맞춰 인용."""\n    assert True\n',
        )
        c50a, doc50a, _ = tm(arepo50a, "admission", "--base", asha50a, "--root", str(arepo50a))

        # (b) boundary: spec.md 에 경계 표도 없고 실재하는 D-## / DEF-## 도 없으면 불통과, 가짜 D-99 / DEF-99 인용도 불통과
        arepo50b, asha50b = make_admission_repo(
            base,
            "adm_50b",
            extra={
                "specs/001-demo/spec.md": spec_no_bt,
                "reports/decisions.md": "# 결정\n\n## D-01 실제 결정\n",
                "docs/DEFAULTS.md": "# 기본값\n\n| ID | 규칙 | 승인 |\n|:---|:---|:---|\n| DEF-01 | 타임아웃 5초 | D-01 |\n",
            },
        )
        orig_50b = (arepo50b / "tests/unit/test_money.py").read_text(encoding="utf-8")
        put(
            arepo50b,
            "tests/unit/test_money.py",
            orig_50b + '\ndef test_bt_missing():\n    """FR-001 | basis: boundary: 경계 표도 결정도 없음."""\n    assert True\n',
        )
        c50b_none, _, _ = tm(arepo50b, "admission", "--base", asha50b, "--root", str(arepo50b))
        put(
            arepo50b,
            "tests/unit/test_money.py",
            orig_50b + '\ndef test_bt_fake_d():\n    """FR-001 | basis: boundary: D-99 가짜 결정 번호."""\n    assert True\n',
        )
        c50b_fake_d, _, _ = tm(arepo50b, "admission", "--base", asha50b, "--root", str(arepo50b))
        put(
            arepo50b,
            "tests/unit/test_money.py",
            orig_50b + '\ndef test_bt_fake_def():\n    """FR-001 | basis: boundary: DEF-99 가짜 기본값 번호."""\n    assert True\n',
        )
        c50b_fake_def, _, _ = tm(arepo50b, "admission", "--base", asha50b, "--root", str(arepo50b))
        put(
            arepo50b,
            "tests/unit/test_money.py",
            orig_50b + '\ndef test_bt_real_d():\n    """FR-001 | basis: boundary: D-01 과 DEF-01 실제 정의 인용."""\n    assert True\n',
        )
        c50b_real, doc50b_real, _ = tm(arepo50b, "admission", "--base", asha50b, "--root", str(arepo50b))

        # (c) independent: 가짜 D-99 인용 시 불통과, 실제 D-01 인용 시 통과
        put(
            arepo50b,
            "tests/unit/test_money.py",
            orig_50b + '\ndef test_ind_fake_d():\n    """FR-001 | basis: independent: D-99 가짜 결정 인용."""\n    assert True\n',
        )
        c50c_fake, _, _ = tm(arepo50b, "admission", "--base", asha50b, "--root", str(arepo50b))
        put(
            arepo50b,
            "tests/unit/test_money.py",
            orig_50b + '\ndef test_ind_real_d():\n    """FR-001 | basis: independent: D-01 독립 오라클 대조."""\n    assert True\n',
        )
        c50c_real, _, _ = tm(arepo50b, "admission", "--base", asha50b, "--root", str(arepo50b))

        case(
            "T50 (2-A 추가 1) INC-#·D-##·DEF-##·spec.md 경계 표의 실제 존재 여부를 확인하고 형식만 맞는 가짜 인용은 모두 종료 1 거부",
            c50a == 1
            and c50b_none == 1
            and c50b_fake_d == 1
            and c50b_fake_def == 1
            and c50b_real == 0
            and "D-01" in doc50b_real.get("new_tests", [{}])[0].get("anchors", [])
            and c50c_fake == 1
            and c50c_real == 0,
            f"50a=({c50a},{doc50a}) 50b=({c50b_none},{c50b_fake_d},{c50b_fake_def},{c50b_real}) 50c=({c50c_fake},{c50c_real})",
        )

        # T51 (2-A + 2-A 추가 2): 예외 사유 통과 테스트 목록이 gate_report.json 및 S9 구현 검토 입력(s9-input · review_run.py)에 포함되고 사람 확인 단계는 추가되지 않음
        p_s9 = make_project(base, "rg_2a_s9")
        put(p_s9, "fake_mut_1a.py", (p_g6 / "fake_mut_1a.py").read_text(encoding="utf-8"))
        sha_s9_pre = commit(
            p_s9,
            {
                "config/gates.toml": g6_1a_gates,
                "config/slices.toml": '[slice.WO-1]\ntitle = "S9"\nfiles = ["src/demo/a.py"]\ndepends = []\n',
                "specs/001-demo/spec.md": SPEC_BASIC,
                "reports/decisions.md": "# 결정\n\n## D-01 0원 하한 결정\n",
                "src/demo/a.py": "X = 0\n",
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n"
                ),
            },
            "s9-pre",
        )
        sha_s9_base = commit(
            p_s9,
            {
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n\n"
                    "def test_new_in_slice():\n    \"\"\"FR-001 | basis: boundary: D-01 0원 하한 경계 검증.\"\"\"\n    assert 0 == 0\n"
                ),
            },
            "s9-lock",
        )
        commit(p_s9, {"src/demo/a.py": "X = 1\n"}, "s9-impl")
        # NOVEL_FLAG 없음 → 신규 변이 0개이나 실재 D-01 + spec.md 경계 표 인용 boundary 예외 사유로 G6 통과!
        rc51_g6, rep51_txt = run_g6_in_repo(
            p_s9, ["--role", "implementer", "--base", sha_s9_base, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        rep51_doc = json.loads(rep51_txt) if rep51_txt else {}
        g6_51 = next((g for g in rep51_doc.get("gates", []) if g.get("id") == "G6"), {})
        exc_list51 = g6_51.get("admission", {}).get("exception_admitted", [])
        s9_top51 = rep51_doc.get("s9_review_input", {}).get("exception_admitted_tests", [])

        # s9-input CLI 출력 확인
        c51_s9, _, out51_s9 = tm(
            p_s9, "s9-input", "--gate-report", str(p_s9 / "reports" / "gate_report.json"), as_json=False
        )
        # review_run.py 가 작업 폴더의 reports/gate_report.json(또는 --gate-report) 예외 목록을 S9 프롬프트에 자동 첨부하는지 확인
        fake_rev = base / "fake_s9_reviewer.py"
        fake_rev.write_text("import sys\n_ = sys.stdin.read()\nprint('검토 완료\\n\\n판정: PASS')\n", encoding="utf-8")
        s9_ws = base / "s9_ws"
        (s9_ws / "reports").mkdir(parents=True)
        shutil.copy2(p_s9 / "reports" / "gate_report.json", s9_ws / "reports" / "gate_report.json")
        s9_prompt = base / "s9_prompt.md"
        s9_prompt.write_text("S9 구현 검토 요청: src/ 변경을 검토하라.\n", encoding="utf-8")
        s9_out = base / "s9_out.md"
        r51_rev = subprocess.run(
            [
                PY,
                str(ROOT / "adapters" / "tools" / "review_run.py"),
                "--agent", "agy",
                "--model", "gemini-4-neon-high",
                "--bin", str(fake_rev),
                "--cwd", str(s9_ws),
                "--prompt-file", str(s9_prompt),
                "--out", str(s9_out),
                "--cap-seconds", "30",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        sent51 = Path(str(s9_out) + ".prompt.md").read_text(encoding="utf-8") if Path(str(s9_out) + ".prompt.md").is_file() else ""
        ev51_last = json.loads((p_s9 / "reports" / "events.jsonl").read_text(encoding="utf-8").splitlines()[-1]) if (p_s9 / "reports" / "events.jsonl").is_file() else {}
        case(
            "T51 (2-A 추가 2) 예외 사유 통과 테스트가 gate_report · s9-input · review_run S9 프롬프트에 자동 포함되고 사람 멈춤(review_required)은 추가 안 됨",
            rc51_g6 == 0
            and len(exc_list51) == 1
            and exc_list51[0].get("test") == "tests/unit/test_a.py::test_new_in_slice"
            and len(s9_top51) == 1
            and c51_s9 == 0
            and "test_new_in_slice" in out51_s9
            and "관련성" in out51_s9
            and r51_rev.returncode == 0
            and "test_new_in_slice" in sent51
            and "D-01" in sent51
            and not ev51_last.get("review_required"),
            f"g6={rc51_g6} exc={exc_list51} s9_cli=({c51_s9},{out51_s9[:120]}) rev=({r51_rev.returncode},{r51_rev.stderr[-120:]}) sent_has={'test_new_in_slice' in sent51}",
        )

        # T52 (맹검 r1 F03 권고 반영): hunk_modifies_existing 주석 꼬리 + 새 def 및 함수 내 중첩 def test_inner vs 클래스 메서드 구분
        diff_f03_comment_tail = (
            "--- a/tests/unit/test_money.py\n"
            "+++ b/tests/unit/test_money.py\n"
            "@@ -8,2 +8,5 @@ def test_legacy_untagged_one():\n"
            "     assert 1 + 1 == 2\n"
            "+    # 기존 테스트 내부 주석 추가\n"
            "+def test_after_tail_comment():\n"
            "+    assert 3 == 3\n"
        )
        diff_f03_nested_fn = (
            "--- a/tests/unit/test_money.py\n"
            "+++ b/tests/unit/test_money.py\n"
            "@@ -8,2 +8,4 @@ def test_legacy_untagged_one():\n"
            "     assert 1 + 1 == 2\n"
            "+    def test_inner_helper():\n"
            "+        return 1\n"
        )
        diff_f03_class_method = (
            "--- a/tests/unit/test_money.py\n"
            "+++ b/tests/unit/test_money.py\n"
            "@@ -8,2 +8,4 @@ class TestMoneyGroup:\n"
            "     def test_existing_m(self):\n"
            "         assert True\n"
            "+    def test_brand_new_method(self):\n"
            "+        assert True\n"
        )
        f52a, f52b, f52c = base / "f52a.diff", base / "f52b.diff", base / "f52c.diff"
        f52a.write_text(diff_f03_comment_tail, encoding="utf-8")
        f52b.write_text(diff_f03_nested_fn, encoding="utf-8")
        f52c.write_text(diff_f03_class_method, encoding="utf-8")
        c52a, doc52a, _ = tm(prepo, "patch-check", "--patch", str(f52a), "--root", str(prepo))
        c52b, doc52b, _ = tm(prepo, "patch-check", "--patch", str(f52b), "--root", str(prepo))
        c52c, doc52c, _ = tm(prepo, "patch-check", "--patch", str(f52c), "--root", str(prepo))
        case(
            "T52 (맹검 F03) 기존 함수 주석 꼬리+새 함수 및 중첩 def test_inner 는 modified_hunks=1, 클래스 새 메서드는 modified_hunks=0",
            c52a == 0
            and doc52a.get("modified_hunks") == 1
            and doc52a.get("strategy") == "mixed"
            and c52b == 0
            and doc52b.get("modified_hunks") == 1
            and c52c == 0
            and doc52c.get("modified_hunks") == 0
            and doc52c.get("strategy") == "add_only",
            f"52a={doc52a} 52b={doc52b} 52c={doc52c}",
        )

        # T53 (맹검 r2 R2-01 · R2-03): GT 가 먼저 양수(새 테스트 1개)를 기록한 뒤 테스트 커밋 후 재실행으로 gt_new_tests=0 이 덮여도 G6 가 0개 불일치를 놓치지 않고 차단 + S5 검토 프롬프트에는 S9 절 미첨부
        p_r2 = make_project(base, "rg_r2_01")
        put(p_r2, "fake_mut_1a.py", (p_g6 / "fake_mut_1a.py").read_text(encoding="utf-8"))
        put(p_r2, "NOVEL_FLAG", "1\n")
        sha_r2_pre = commit(
            p_r2,
            {
                "config/gates.toml": mm_gates,
                "config/slices.toml": '[slice.WO-1]\ntitle = "R2-01"\nfiles = ["src/demo/a.py"]\ndepends = []\n',
                "specs/001-demo/spec.md": "# Spec\n\n- **FR-001**: 양수 허용\n",
                "src/demo/a.py": "X = 0\n",
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n"
                ),
            },
            "r2-pre",
        )
        # ① 미커밋 새 테스트 상태에서 step.py 공식 명령(--base HEAD)과 동일하게 GT 실행 → gt_new_tests=1 기록
        put(
            p_r2,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert True\n\n"
            "def test_new_in_slice():\n    \"\"\"FR-001: 새 테스트.\"\"\"\n    assert 1 == 1\n",
        )
        rc53_gt1, _ = run_g6_in_repo(
            p_r2, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        # ② 테스트 커밋 후 기존 테스트만 수정하고 다시 --base HEAD 로 GT 실행 → gt_new_tests=0 기록이 뒤에 추가됨!
        commit(p_r2, {}, "commit-tests")
        put(
            p_r2,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert 1 == 1\n\n"
            "def test_new_in_slice():\n    \"\"\"FR-001: 새 테스트.\"\"\"\n    assert 1 == 1\n",
        )
        rc53_gt2, _ = run_g6_in_repo(
            p_r2, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        commit(p_r2, {}, "commit-old-test-edit")
        # ③ 별도 잠금 커밋 생성 → lock^1 에 이미 테스트가 들어 있어 G6(lock^1..HEAD)는 0개로 계산됨
        sha_r2_lock = commit(p_r2, {"config/test_lock.json": "{}\n"}, "lock-commit")
        commit(p_r2, {"src/demo/a.py": "X = 1\n"}, "impl-commit")
        rc53_g6_fail, rep53_g6_fail = run_g6_in_repo(
            p_r2, ["--role", "implementer", "--base", sha_r2_lock, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        rc53_g6_ok, _ = run_g6_in_repo(
            p_r2,
            [
                "--role", "implementer", "--base", sha_r2_lock, "--slice", "WO-1", "--wo", "WO-1",
                "--only", "G6", "--admission-base", sha_r2_pre,
            ],
        )
        # R2-03: S5 테스트 검토 프롬프트에는 작업 폴더에 이전 gate_report.json 이 있어도 S9 확인 절을 자동 첨부하지 않고,
        # 본문에 'S5 테스트 검토' 언급이 있는 S9 프롬프트에는 정상 첨부한다
        s5_prompt = base / "s5_prompt.md"
        s5_prompt.write_text("# S5 테스트 검토 지시 양식\n\n테스트를 검토하라.\n", encoding="utf-8")
        s5_out = base / "s5_out.md"
        r53_s5 = subprocess.run(
            [
                PY,
                str(ROOT / "adapters" / "tools" / "review_run.py"),
                "--agent", "agy",
                "--model", "gemini-4-neon-high",
                "--bin", str(fake_rev),
                "--cwd", str(s9_ws),
                "--prompt-file", str(s5_prompt),
                "--out", str(s5_out),
                "--cap-seconds", "30",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        sent53_s5 = Path(str(s5_out) + ".prompt.md").read_text(encoding="utf-8") if Path(str(s5_out) + ".prompt.md").is_file() else ""
        s9_mention_s5 = base / "s9_mention_s5.md"
        s9_mention_s5.write_text("# S9 구현 검토 요청\n\n선행 S5 테스트 검토를 통과한 슬라이스의 구현을 검토하라.\n", encoding="utf-8")
        s9_mention_out = base / "s9_mention_out.md"
        r53_s9m = subprocess.run(
            [
                PY,
                str(ROOT / "adapters" / "tools" / "review_run.py"),
                "--agent", "agy",
                "--model", "gemini-4-neon-high",
                "--bin", str(fake_rev),
                "--cwd", str(s9_ws),
                "--prompt-file", str(s9_mention_s5),
                "--out", str(s9_mention_out),
                "--cap-seconds", "30",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        sent53_s9m = Path(str(s9_mention_out) + ".prompt.md").read_text(encoding="utf-8") if Path(str(s9_mention_out) + ".prompt.md").is_file() else ""
        case(
            "T53 (맹검 r2 R2-01·R2-03) 뒤따른 GT 0개 기록이 앞선 양수 증거를 덮지 않아 G6 0개 불일치를 차단하고 S5 프롬프트에는 S9 절 미첨부",
            rc53_gt1 == 0
            and rc53_gt2 == 0
            and rc53_g6_fail == 1
            and "0개" in rep53_g6_fail
            and rc53_g6_ok == 0
            and r53_s5.returncode == 0
            and "S9 검토 필수 확인" not in sent53_s5
            and r53_s9m.returncode == 0
            and "S9 검토 필수 확인" in sent53_s9m,
            f"gt=({rc53_gt1},{rc53_gt2}) g6_fail=({rc53_g6_fail},{rep53_g6_fail[-180:]}) g6_ok={rc53_g6_ok} s5_has_s9={'S9 검토 필수 확인' in sent53_s5} s9m_has_s9={'S9 검토 필수 확인' in sent53_s9m}",
        )

        # T54 (맹검 r3 R3-01):
        # (a) GT 에서 새 테스트가 기록된 뒤 S5/사람 결정으로 그 새 테스트를 실제 삭제한 경우 기본 G6 가 영구 차단되지 않고 통과
        # (b) 2개 중 1개만 삭제하고 1개는 lock 전에 커밋해 남아 있으면 기본 G6 는 여전히 0개 불일치로 차단
        # (c) 예전 이벤트(gt_new_test_ids 없음)로 불일치가 난 경우에도 안내대로 --admission-base 를 명시하면 0개여도 통과
        p_r3a = make_project(base, "rg_r3_del_all")
        put(p_r3a, "fake_mut_1a.py", (p_g6 / "fake_mut_1a.py").read_text(encoding="utf-8"))
        put(p_r3a, "NOVEL_FLAG", "1\n")
        sha_r3a_pre = commit(
            p_r3a,
            {
                "config/gates.toml": mm_gates,
                "config/slices.toml": '[slice.WO-1]\ntitle = "R3-01a"\nfiles = ["src/demo/a.py"]\ndepends = []\n',
                "specs/001-demo/spec.md": "# Spec\n\n- **FR-001**: 양수 허용\n",
                "src/demo/a.py": "X = 0\n",
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n"
                ),
            },
            "r3a-pre",
        )
        put(
            p_r3a,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert True\n\n"
            "def test_candidate_to_drop():\n    \"\"\"FR-001: 후보 테스트.\"\"\"\n    assert 1 == 1\n",
        )
        rc54a_gt1, _ = run_g6_in_repo(
            p_r3a, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        # 사람이 후보 테스트를 삭제하고 기존 테스트만 보강한 뒤 다시 GT 실행
        put(
            p_r3a,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert 1 == 1\n",
        )
        rc54a_gt2, _ = run_g6_in_repo(
            p_r3a, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        commit(p_r3a, {}, "r3a-commit-dropped")
        sha_r3a_lock = commit(p_r3a, {"config/test_lock.json": "{}\n"}, "r3a-lock")
        commit(p_r3a, {"src/demo/a.py": "X = 1\n"}, "r3a-impl")
        rc54a_g6, rep54a_g6 = run_g6_in_repo(
            p_r3a, ["--role", "implementer", "--base", sha_r3a_lock, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )

        # (b) 2개 중 1개만 지우고 1개(test_new_in_slice)는 남긴 채 잠금 전에 커밋 → 기본 G6 는 차단, --admission-base 명시 시 통과
        p_r3b = make_project(base, "rg_r3_del_partial")
        put(p_r3b, "fake_mut_1a.py", (p_g6 / "fake_mut_1a.py").read_text(encoding="utf-8"))
        put(p_r3b, "NOVEL_FLAG", "1\n")
        sha_r3b_pre = commit(
            p_r3b,
            {
                "config/gates.toml": mm_gates,
                "config/slices.toml": '[slice.WO-1]\ntitle = "R3-01b"\nfiles = ["src/demo/a.py"]\ndepends = []\n',
                "specs/001-demo/spec.md": "# Spec\n\n- **FR-001**: 양수 허용\n",
                "src/demo/a.py": "X = 0\n",
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n"
                ),
            },
            "r3b-pre",
        )
        put(
            p_r3b,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert True\n\n"
            "def test_new_in_slice():\n    \"\"\"FR-001: 유지할 새 테스트.\"\"\"\n    assert 1 == 1\n\n"
            "def test_drop_me():\n    \"\"\"FR-001: 삭제할 새 테스트.\"\"\"\n    assert 2 == 2\n",
        )
        rc54b_gt1, _ = run_g6_in_repo(
            p_r3b, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        put(
            p_r3b,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert True\n\n"
            "def test_new_in_slice():\n    \"\"\"FR-001: 유지할 새 테스트.\"\"\"\n    assert 1 == 1\n",
        )
        commit(p_r3b, {}, "r3b-commit-kept-one")
        rc54b_gt2, _ = run_g6_in_repo(
            p_r3b, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        sha_r3b_lock = commit(p_r3b, {"config/test_lock.json": "{}\n"}, "r3b-lock")
        commit(p_r3b, {"src/demo/a.py": "X = 1\n"}, "r3b-impl")
        rc54b_g6_fail, _ = run_g6_in_repo(
            p_r3b, ["--role", "implementer", "--base", sha_r3b_lock, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        rc54b_g6_ok, _ = run_g6_in_repo(
            p_r3b,
            [
                "--role", "implementer", "--base", sha_r3b_lock, "--slice", "WO-1", "--wo", "WO-1",
                "--only", "G6", "--admission-base", sha_r3b_pre,
            ],
        )

        # (c) gt_admission_base/gt_new_test_ids 가 없는 예전 이벤트가 남아 있어도 --admission-base 를 명시하면 0개 시 통과
        ev_r3a = p_r3a / "reports" / "events.jsonl"
        ev_r3a.parent.mkdir(parents=True, exist_ok=True)
        with ev_r3a.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "kind": "gate_run",
                        "slice": "WO-1",
                        "wo": "WO-1",
                        "role": "test_author",
                        "gt_new_tests": 1,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        rc54c_legacy_fail, _ = run_g6_in_repo(
            p_r3a, ["--role", "implementer", "--base", sha_r3a_lock, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        rc54c_legacy_ok, _ = run_g6_in_repo(
            p_r3a,
            [
                "--role", "implementer", "--base", sha_r3a_lock, "--slice", "WO-1", "--wo", "WO-1",
                "--only", "G6", "--admission-base", sha_r3a_pre,
            ],
        )
        case(
            "T54 (맹검 r3 R3-01) 삭제된 후보 테스트는 G6 0개 불일치에서 제외되어 통과하고 생존 테스트는 차단하며 명시 --admission-base 해소 경로 작동",
            rc54a_gt1 == 0
            and rc54a_gt2 == 0
            and rc54a_g6 == 0
            and rc54b_gt1 == 0
            and rc54b_gt2 == 0
            and rc54b_g6_fail == 1
            and rc54b_g6_ok == 0
            and rc54c_legacy_fail == 1
            and rc54c_legacy_ok == 0,
            f"54a=({rc54a_gt1},{rc54a_gt2},g6={rc54a_g6},{rep54a_g6[-140:]}) 54b=({rc54b_gt1},{rc54b_gt2},fail={rc54b_g6_fail},ok={rc54b_g6_ok}) 54c=(fail={rc54c_legacy_fail},ok={rc54c_legacy_ok})",
        )

        # T55 (맹검 r4 R4-01): GT 기록 뒤 S5 반영 과정에서 새 테스트 함수 이름을 바꾸거나 다른 파일로 옮긴 뒤
        # 잠금 전에 미리 커밋한 경우에도 삭제된 것으로 오판하지 않고 기본 G6 가 0개 불일치로 차단해야 한다
        p_r4 = make_project(base, "rg_r4_rename")
        put(p_r4, "fake_mut_1a.py", (p_g6 / "fake_mut_1a.py").read_text(encoding="utf-8"))
        sha_r4_pre = commit(
            p_r4,
            {
                "config/gates.toml": mm_gates,
                "config/slices.toml": '[slice.WO-1]\ntitle = "R4-01"\nfiles = ["src/demo/a.py"]\ndepends = []\n',
                "specs/001-demo/spec.md": "# Spec\n\n- **FR-001**: 양수 허용\n",
                "src/demo/a.py": "X = 0\n",
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n"
                ),
            },
            "r4-pre",
        )
        put(
            p_r4,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert True\n\n"
            "def test_initial_name():\n    \"\"\"FR-001: 최초 이름.\"\"\"\n    assert 1 == 1\n",
        )
        rc55_gt1, _ = run_g6_in_repo(
            p_r4, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        # S5 검토 후 함수 이름을 test_renamed_behavior 로 바꾸고(입장 근거 없음) 커밋한 뒤 다시 GT(--base HEAD) 실행 → gt_new_tests=0
        put(
            p_r4,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert True\n\n"
            "def test_renamed_behavior():\n    \"\"\"FR-001: 이름 변경된 새 테스트(입장 근거 없음).\"\"\"\n    assert 1 == 1\n",
        )
        commit(p_r4, {}, "r4-commit-renamed-fn")
        rc55_gt2, _ = run_g6_in_repo(
            p_r4, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        sha_r4_lock = commit(p_r4, {"config/test_lock.json": "{}\n"}, "r4-lock")
        commit(p_r4, {"src/demo/a.py": "X = 1\n"}, "r4-impl")
        # 기본 G6 는 0개 불일치로 차단해야 하고, --admission-base 로 실제 검사하면 입장 근거 부족(NOVEL_FLAG=0)으로 역시 차단되어야 함
        rc55_g6_default_fail, rep55_g6_default = run_g6_in_repo(
            p_r4, ["--role", "implementer", "--base", sha_r4_lock, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        rc55_g6_explicit_fail, _ = run_g6_in_repo(
            p_r4,
            [
                "--role", "implementer", "--base", sha_r4_lock, "--slice", "WO-1", "--wo", "WO-1",
                "--only", "G6", "--admission-base", sha_r4_pre,
            ],
        )
        # 다른 파일(tests/unit/test_moved.py)로 옮기고 이름을 바꾼 경우도 동일하게 차단되어야 함
        p_r4m = make_project(base, "rg_r4_moved")
        put(p_r4m, "fake_mut_1a.py", (p_g6 / "fake_mut_1a.py").read_text(encoding="utf-8"))
        put(p_r4m, "NOVEL_FLAG", "1\n")
        sha_r4m_pre = commit(
            p_r4m,
            {
                "config/gates.toml": mm_gates,
                "config/slices.toml": '[slice.WO-1]\ntitle = "R4-01m"\nfiles = ["src/demo/a.py"]\ndepends = []\n',
                "specs/001-demo/spec.md": "# Spec\n\n- **FR-001**: 양수 허용\n",
                "src/demo/a.py": "X = 0\n",
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n"
                ),
            },
            "r4m-pre",
        )
        put(
            p_r4m,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert True\n\n"
            "def test_initial_name():\n    \"\"\"FR-001: 최초 이름.\"\"\"\n    assert 1 == 1\n",
        )
        rc55m_gt1, _ = run_g6_in_repo(
            p_r4m, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        put(
            p_r4m,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert True\n",
        )
        put(
            p_r4m,
            "tests/unit/test_moved.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_moved_behavior():\n    \"\"\"FR-001: 다른 파일로 이동한 새 테스트.\n    basis: independent: 파일 이동 후에도 기준 대비 입장 검사 수행\n    \"\"\"\n    assert 1 == 1\n",
        )
        commit(p_r4m, {}, "r4m-move-commit")
        rc55m_gt2, _ = run_g6_in_repo(
            p_r4m, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        sha_r4m_lock = commit(p_r4m, {"config/test_lock.json": "{}\n"}, "r4m-lock")
        commit(p_r4m, {"src/demo/a.py": "X = 1\n"}, "r4m-impl")
        rc55m_g6_fail, _ = run_g6_in_repo(
            p_r4m, ["--role", "implementer", "--base", sha_r4m_lock, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        rc55m_g6_ok, _ = run_g6_in_repo(
            p_r4m,
            [
                "--role", "implementer", "--base", sha_r4m_lock, "--slice", "WO-1", "--wo", "WO-1",
                "--only", "G6", "--admission-base", sha_r4m_pre,
            ],
        )
        case(
            "T55 (맹검 r4 R4-01) GT 이후 새 테스트 함수 이름 변경·다른 파일 이동 후 잠금 전 커밋 시에도 삭제 오판 없이 G6 가 차단",
            rc55_gt1 == 0
            and rc55_gt2 == 0
            and rc55_g6_default_fail == 1
            and "0개" in rep55_g6_default
            and rc55_g6_explicit_fail == 1
            and rc55m_gt1 == 0
            and rc55m_gt2 == 0
            and rc55m_g6_fail == 1
            and rc55m_g6_ok == 0,
            f"gt=({rc55_gt1},{rc55_gt2}) def_fail=({rc55_g6_default_fail},{rep55_g6_default[-140:]}) exp_fail={rc55_g6_explicit_fail} moved=({rc55m_g6_fail},{rc55m_g6_ok})",
        )

        # T56 (맹검 r5 Codex R5-01): 선행 슬라이스 closed 태그(adm_base)에 있던 테스트가 중간 커밋(gt_base)에서 삭제된 뒤
        # 다음 슬라이스에서 같은 이름으로 입장 근거 없이 재작성·커밋된 경우, adm_base 가 gt_base 의 조상이라는 이유로
        # 불일치 검사를 생략하지 않고 gt_base 대비 실재 신규 함수를 감지해 차단해야 한다
        p_r5 = make_project(base, "rg_r5_reused_name")
        put(p_r5, "fake_mut_1a.py", (p_g6 / "fake_mut_1a.py").read_text(encoding="utf-8"))
        sha_r5_wo0 = commit(
            p_r5,
            {
                "config/gates.toml": mm_gates,
                "config/slices.toml": (
                    '[slice.WO-0]\ntitle = "Base"\nfiles = ["src/demo/a.py"]\ndepends = []\n\n'
                    '[slice.WO-1]\ntitle = "R5-01"\nfiles = ["src/demo/a.py"]\ndepends = ["WO-0"]\n'
                ),
                "specs/001-demo/spec.md": "# Spec\n\n- **FR-001**: 양수 허용\n",
                "src/demo/a.py": "X = 0\n",
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n\n"
                    "def test_reused_name():\n    assert True\n"
                ),
            },
            "r5-wo0-closed",
        )
        subprocess.run(["git", "tag", "wo0-closed", sha_r5_wo0], cwd=p_r5, check=True)
        # 중간 커밋에서 test_reused_name 삭제 (이 커밋이 GT 의 기준 gt_base 가 됨)
        sha_r5_deleted = commit(
            p_r5,
            {
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old():\n    assert True\n"
                ),
            },
            "r5-delete-old-test",
        )
        # WO-1 에서 같은 이름 test_reused_name 으로 입장 근거 없는 새 테스트 작성 후 GT 실행 → gt_new_tests=1
        put(
            p_r5,
            "tests/unit/test_a.py",
            '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert True\n\n"
            "def test_reused_name():\n    \"\"\"FR-001: 같은 이름으로 재작성한 새 테스트(입장 근거 없음).\"\"\"\n    assert 2 == 2\n",
        )
        rc56_gt1, _ = run_g6_in_repo(
            p_r5, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        commit(p_r5, {}, "r5-commit-reused-test")
        rc56_gt2, _ = run_g6_in_repo(
            p_r5, ["--role", "test_author", "--base", "HEAD", "--slice", "WO-1", "--wo", "WO-1", "--only", "GT"]
        )
        sha_r5_lock = commit(p_r5, {"config/test_lock.json": "{}\n"}, "r5-lock")
        commit(p_r5, {"src/demo/a.py": "X = 1\n"}, "r5-impl")
        # G6 기본 기준(wo0-closed)은 sha_r5_deleted 의 조상이지만 wo0-closed..HEAD 는 신규 함수가 0개이고
        # sha_r5_deleted..HEAD 는 신규 함수가 1개이므로 기본 G6 가 0개 불일치로 차단해야 한다
        rc56_g6_default_fail, rep56_g6_default = run_g6_in_repo(
            p_r5, ["--role", "implementer", "--base", sha_r5_lock, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
        )
        rc56_g6_gtbase_fail, rep56_g6_gtbase = run_g6_in_repo(
            p_r5,
            [
                "--role", "implementer", "--base", sha_r5_lock, "--slice", "WO-1", "--wo", "WO-1",
                "--only", "G6", "--admission-base", sha_r5_deleted,
            ],
        )
        case(
            "T56 (맹검 r5 R5-01) 선행 closed 태그 대비 삭제 후 동일 이름으로 재작성된 신규 테스트도 조상 단축 면제 없이 G6 가 차단",
            rc56_gt1 == 0
            and rc56_gt2 == 0
            and rc56_g6_default_fail == 1
            and "0개" in rep56_g6_default
            and rc56_g6_gtbase_fail == 1
            and "missing_basis" in rep56_g6_gtbase,
            f"gt=({rc56_gt1},{rc56_gt2}) def_fail=({rc56_g6_default_fail},{rep56_g6_default[-140:]}) gtbase_fail=({rc56_g6_gtbase_fail},{rep56_g6_gtbase[-140:]})",
        )

        # ── WO-H211: 슬라이스 admission_focus 단축 측정 · 단일 MutantRunner 스트리밍 · 오용 fail-closed (T57 ~ T58) ──
        import adapters.python.per_test_mutmut as ptm_mod

        md57 = base / "ptm_focus_57"
        (md57 / "src").mkdir(parents=True, exist_ok=True)
        old_50 = [f"tests/unit/test_old.py::test_o{i}" for i in range(50)]
        stats57 = {
            "tests_by_mangled_function_name": {
                "pkg.x_unrel": old_50,
                "pkg.x_old_killed": [*old_50, "tests/unit/test_new.py::test_n1"],
                "pkg.x_novel": [*old_50[:5], "tests/unit/test_new.py::test_n1[caseA]", "tests/unit/test_new.py::test_n2"],
            },
            "duration_by_test": {
                **{t: 0.01 * (i + 1) for i, t in enumerate(old_50)},
                "tests/unit/test_new.py::test_n1[caseA]": 0.02,
                "tests/unit/test_new.py::test_n1": 0.02,
                "tests/unit/test_new.py::test_n2": 0.02,
            },
        }
        (md57 / "mutmut-stats.json").write_text(json.dumps(stats57), encoding="utf-8")
        meta57 = {
            "exit_code_by_key": {
                "pkg.x_unrel__mutmut_1": 1,
                "pkg.x_old_killed__mutmut_1": 1,
                "pkg.x_novel__mutmut_1": 1,
            },
            "durations_by_key": {},
        }
        (md57 / "src" / "a.py.meta").write_text(json.dumps(meta57), encoding="utf-8")
        calls57: list[tuple[str, str]] = []

        def pair57(sn: str, ck: str, t: str) -> tuple[int, float]:
            calls57.append((ck, t))
            if ck == "pkg.x_old_killed__mutmut_1" and t == "tests/unit/test_old.py::test_o0":
                return 1, 0.01
            if ck == "pkg.x_novel__mutmut_1" and t == "tests/unit/test_new.py::test_n1[caseA]":
                return 1, 0.02
            return 0, 0.01

        focus_set57 = {"tests/unit/test_new.py::test_n1", "tests/unit/test_new.py::test_n2"}
        try:
            res57_pair = ptm_mod.collect_per_test_from_mutants_dir(
                md57, pair_runner=pair57, focus_new_tests=focus_set57
            )
        except TypeError:
            res57_pair = {}

        # 단일 MutantRunner 스트리밍 검증: startup 1회 · shutdown 1회 · 동일 submit_name 동시 실행 0건 · old_batch 일괄 submit
        stream_state = {"startups": 0, "shutdowns": 0, "collision": False, "batches": []}

        class FakeMutResult:
            def __init__(self, mutant_name: str, exit_code: int, duration: float) -> None:
                self.mutant_name = mutant_name
                self.exit_code = exit_code
                self.duration = duration

        class FakeStreamRunner:
            def __init__(self) -> None:
                self.active: dict[str, list[str]] = {}
                self.done: list[FakeMutResult] = []

            def startup(self) -> None:
                stream_state["startups"] += 1

            def has_capacity(self) -> bool:
                return len(self.active) < 4

            def submit(self, mutant_name: str, tests: list[str], cpu_limit: int, est: float) -> None:
                if mutant_name in self.active:
                    stream_state["collision"] = True
                self.active[mutant_name] = list(tests)
                stream_state["batches"].append((mutant_name, list(tests)))
                rc = 0
                if mutant_name == "pkg.x_old_killed__mutmut_1" and "tests/unit/test_old.py::test_o0" in tests:
                    rc = 1
                elif mutant_name == "pkg.x_novel__mutmut_1" and "tests/unit/test_new.py::test_n1[caseA]" in tests:
                    rc = 1
                self.done.append(FakeMutResult(mutant_name, rc, 0.01))

            def wait_for_result(self) -> FakeMutResult:
                r = self.done.pop(0)
                self.active.pop(r.mutant_name, None)
                return r

            def pending_count(self) -> int:
                return len(self.active) + len(self.done)

            def signal_work_complete(self) -> None:
                pass

            def stop_all_workers(self) -> None:
                self.active.clear()
                self.done.clear()

            def shutdown(self) -> None:
                stream_state["shutdowns"] += 1

        try:
            res57_stream = ptm_mod.collect_per_test_from_mutants_dir(
                md57,
                focus_new_tests=focus_set57,
                _runner_factory=lambda _w: (FakeStreamRunner(), 1.0, 1.0),
            )
        except TypeError:
            res57_stream = {}

        # R1-F01 · 단순화 수렴 검증: 기본 _open_stream_runner(POSIX)가 pytest_add_cli_args 를 변형하지 않아
        # cache 픽스처와 사용자 pytest 설정을 그대로 보존하고, 미설정 HYPOTHESIS_STORAGE_DIRECTORY 만 임시 경로로 두었다가 정리하는지 확인
        import os
        import types as _types57

        class _FakeCfg57:
            pytest_add_cli_args = ["-q"]
            timeout_constant = 1.0
            timeout_multiplier = 1.0

        class _FakeState57:
            def __init__(self) -> None:
                self.duration_by_test: dict[str, float] = {}

        fake_cfg_obj57 = _FakeCfg57()
        fake_state_obj57 = _FakeState57()
        seen_cli_during57: list[str] = []
        seen_hyp_during57 = ""

        class _NoopRunner57:
            def startup(self) -> None:
                nonlocal seen_cli_during57, seen_hyp_during57
                seen_cli_during57 = list(fake_cfg_obj57.pytest_add_cli_args)
                seen_hyp_during57 = os.environ.get("HYPOTHESIS_STORAGE_DIRECTORY", "")

            def shutdown(self) -> None:
                pass

        m_root57 = _types57.ModuleType("mutmut")
        m_cfg57 = _types57.ModuleType("mutmut.configuration")
        m_cfg57.config = lambda: fake_cfg_obj57  # type: ignore[attr-defined]
        m_st57 = _types57.ModuleType("mutmut.state")
        m_st57.state = lambda: fake_state_obj57  # type: ignore[attr-defined]
        m_wk57 = _types57.ModuleType("mutmut.workers")
        m_iso57 = _types57.ModuleType("mutmut.workers.isolation")
        m_iso57.get_mutant_runner = lambda _w: _NoopRunner57()  # type: ignore[attr-defined]

        saved_hyp57 = os.environ.pop("HYPOTHESIS_STORAGE_DIRECTORY", None)
        try:
            with patch.dict(
                sys.modules,
                {
                    "mutmut": m_root57,
                    "mutmut.configuration": m_cfg57,
                    "mutmut.state": m_st57,
                    "mutmut.workers": m_wk57,
                    "mutmut.workers.isolation": m_iso57,
                },
            ), patch.object(ptm_mod, "_is_non_windows", return_value=True):
                with ptm_mod._open_stream_runner(2, {"tests/unit/test_a.py::test_1": 0.02}, None):
                    pass
                default_hyp57 = seen_hyp_during57
                os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = "/custom/hyp-dir"
                with ptm_mod._open_stream_runner(2, {}, None):
                    pass
                explicit_hyp57 = seen_hyp_during57
        finally:
            if saved_hyp57 is not None:
                os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = saved_hyp57
            else:
                os.environ.pop("HYPOTHESIS_STORAGE_DIRECTORY", None)

        r1_f01_ok = (
            seen_cli_during57 == ["-q"]
            and fake_cfg_obj57.pytest_add_cli_args == ["-q"]
            and bool(default_hyp57)
            and not Path(default_hyp57).parent.exists()
            and explicit_hyp57 == "/custom/hyp-dir"
            and (os.environ.get("HYPOTHESIS_STORAGE_DIRECTORY") == saved_hyp57)
        )

        case(
            "T57 (WO-H211) per_test_mutmut focus_new_tests 단축(무관 변이 0회 · 기존 검출 즉시 중단 · 매개변수화 신규 귀속), 단일 Runner 스트리밍 및 pytest 설정 무변형 보존",
            res57_pair.get("mode") == "admission_focus"
            and not any(ck == "pkg.x_unrel__mutmut_1" for ck, _ in calls57)
            and sum(1 for ck, _ in calls57 if ck == "pkg.x_old_killed__mutmut_1") == 1
            and "pkg.x_novel__mutmut_1" in res57_pair.get("tests", {}).get("tests/unit/test_new.py::test_n1[caseA]", {}).get("detected", [])
            and "pkg.x_old_killed__mutmut_1" not in res57_pair.get("tests", {}).get("tests/unit/test_new.py::test_n1", {}).get("detected", [])
            and res57_stream.get("mode") == "admission_focus"
            and stream_state["startups"] == 1
            and stream_state["shutdowns"] == 1
            and not stream_state["collision"]
            and any(mn == "pkg.x_old_killed__mutmut_1" and len(ts) == 50 for mn, ts in stream_state["batches"])
            and "pkg.x_novel__mutmut_1" in res57_stream.get("tests", {}).get("tests/unit/test_new.py::test_n1[caseA]", {}).get("detected", [])
            and r1_f01_ok,
            f"calls={len(calls57)} pair={res57_pair} stream_state={stream_state} r1_f01=({r1_f01_ok},{seen_cli_during57})",
        )

        # T58: run_gates --slice 기본 admission_focus 종단 통과 + 단축 보고서의 candidates / 범위 밖 admission 종료 2 거부 + --per-test-mutation 시 full 보고서 생성
        p58 = make_project(base, "rg_h211_e2e")
        put(
            p58,
            "fake_mut_211.py",
            "import json, pathlib, sys\n"
            "mode = sys.argv[1]\n"
            "md = pathlib.Path('mutants')\n"
            "md.mkdir(exist_ok=True)\n"
            "if mode == 'run':\n"
            "    stats = {\n"
            "        'tests_by_mangled_function_name': {\n"
            "            'demo.a.x_f': ['tests/unit/test_a.py::test_old1', 'tests/unit/test_a.py::test_old2', 'tests/unit/test_a.py::test_new_ok'],\n"
            "        },\n"
            "        'duration_by_test': {\n"
            "            'tests/unit/test_a.py::test_old1': 0.01,\n"
            "            'tests/unit/test_a.py::test_old2': 0.01,\n"
            "            'tests/unit/test_a.py::test_new_ok': 0.01,\n"
            "        },\n"
            "    }\n"
            "    (md / 'mutmut-stats.json').write_text(json.dumps(stats), encoding='utf-8')\n"
            "    (md / 'a.py.meta').write_text(json.dumps({'exit_code_by_key': {'demo.a.x_f__mutmut_1': 1}, 'durations_by_key': {}}), encoding='utf-8')\n"
            "elif mode == 'stats':\n"
            "    (md / 'mutmut-cicd-stats.json').write_text(json.dumps({'total': 1, 'killed': 1, 'survived': 0, 'timeout': 0, 'no_tests': 0}), encoding='utf-8')\n",
        )
        gates58 = (
            '[harness]\nadapter = "python"\nlocked = ["tests/**"]\n\n'
            '[[gate]]\nid = "G6"\nname = "변이"\nkind = "mutation"\n'
            'run = ["python", "fake_mut_211.py", "run"]\n'
            'stats = ["python", "fake_mut_211.py", "stats"]\n'
            'stats_file = "mutants/mutmut-cicd-stats.json"\nmin_score = 0.5\n'
        )
        slices58 = (
            '[slice.WO-0]\ntitle = "선행"\nfiles = ["src/demo/pre.py"]\ndepends = []\n\n'
            '[slice.WO-1]\ntitle = "단축"\nfiles = ["src/demo/a.py"]\ndepends = ["WO-0"]\n'
        )
        sha58_early = commit(
            p58,
            {
                "config/gates.toml": gates58,
                "config/slices.toml": slices58,
                "specs/001-demo/spec.md": "# Spec\n\n- **FR-001**: 양수\n",
                "src/demo/a.py": "X = 0\n",
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old1():\n    assert True\n"
                ),
            },
            "h211-early",
        )
        sha58_wo0 = commit(
            p58,
            {
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old1():\n    assert True\n\n"
                    "def test_old2():\n    \"\"\"FR-001\"\"\"\n    assert True\n"
                ),
            },
            "h211-wo0-closed",
        )
        git(p58, "tag", "wo0-closed")
        sha58_lock = commit(
            p58,
            {
                "tests/unit/test_a.py": (
                    '"""머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
                    "def test_old1():\n    assert True\n\n"
                    "def test_old2():\n    \"\"\"FR-001\"\"\"\n    assert True\n\n"
                    "def test_new_ok():\n    \"\"\"FR-001: 신규 변이 검출.\"\"\"\n    assert 1 == 1\n"
                ),
            },
            "h211-wo1-lock",
        )
        commit(p58, {"src/demo/a.py": "X = 1\n"}, "h211-wo1-impl")

        class FakeE2ERunner:
            def __init__(self) -> None:
                self.q: list[FakeMutResult] = []

            def startup(self) -> None:
                pass

            def has_capacity(self) -> bool:
                return True

            def submit(self, mutant_name: str, tests: list[str], cpu_limit: int, est: float) -> None:
                rc = 1 if "tests/unit/test_a.py::test_new_ok" in tests else 0
                self.q.append(FakeMutResult(mutant_name, rc, 0.01))

            def wait_for_result(self) -> FakeMutResult:
                return self.q.pop(0)

            def pending_count(self) -> int:
                return len(self.q)

            def signal_work_complete(self) -> None:
                pass

            def stop_all_workers(self) -> None:
                self.q.clear()

            def shutdown(self) -> None:
                pass

        orig_collect58 = ptm_mod.collect_per_test_from_mutants_dir

        def fake_per_test_exec(gate_d, _run_fn, _env_d):
            focus_l = gate_d.get("per_test_focus_new_tests")
            focus_s = set(focus_l) if isinstance(focus_l, list) and not gate_d.get("per_test_explicit") else None
            return orig_collect58(
                p58 / "mutants",
                focus_new_tests=focus_s,
                _runner_factory=lambda _w: (FakeE2ERunner(), 1.0, 1.0),
            )

        with patch.object(py_ad, "run_per_test_mutation", side_effect=fake_per_test_exec):
            rc58_slice, _ = run_g6_in_repo(
                p58, ["--role", "implementer", "--base", sha58_lock, "--slice", "WO-1", "--wo", "WO-1", "--only", "G6"]
            )
            rep58_focus_path = p58 / "reports" / "test_mutation.json"
            doc58_focus = json.loads(rep58_focus_path.read_text(encoding="utf-8")) if rep58_focus_path.is_file() else {}

            r58_cand_reject = subprocess.run(
                [PY, str(ROOT / "harness" / "test_meaning.py"), "candidates", "--report", str(rep58_focus_path)],
                cwd=p58, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            r58_adm_wider_reject = subprocess.run(
                [
                    PY, str(ROOT / "harness" / "test_meaning.py"), "admission",
                    "--root", str(p58), "--base", sha58_early, "--report", str(rep58_focus_path),
                ],
                cwd=p58, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            r58_adm_same_ok = subprocess.run(
                [
                    PY, str(ROOT / "harness" / "test_meaning.py"), "admission",
                    "--root", str(p58), "--base", sha58_wo0, "--report", str(rep58_focus_path),
                ],
                cwd=p58, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )

            rc58_full, _ = run_g6_in_repo(
                p58,
                [
                    "--role", "implementer", "--base", sha58_lock, "--slice", "WO-1", "--wo", "WO-1",
                    "--only", "G6", "--per-test-mutation",
                ],
            )
            doc58_full = json.loads(rep58_focus_path.read_text(encoding="utf-8")) if rep58_focus_path.is_file() else {}
            r58_cand_full_ok = subprocess.run(
                [PY, str(ROOT / "harness" / "test_meaning.py"), "candidates", "--report", str(rep58_focus_path)],
                cwd=p58, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )

        case(
            "T58 (WO-H211) --slice 기본 admission_focus 통과 + 단축 보고서의 candidates·범위 밖 admission 종료 2 거부 + --per-test-mutation 시 full 전환",
            rc58_slice == 0
            and doc58_focus.get("mode") == "admission_focus"
            and r58_cand_reject.returncode == 2
            and "--per-test-mutation" in r58_cand_reject.stderr
            and r58_adm_wider_reject.returncode == 2
            and "focus_new_tests" in r58_adm_wider_reject.stderr
            and r58_adm_same_ok.returncode == 0
            and rc58_full == 0
            and doc58_full.get("mode") == "full"
            and r58_cand_full_ok.returncode == 0,
            f"slice=({rc58_slice},{doc58_focus.get('mode')}) cand_rej=({r58_cand_reject.returncode},{r58_cand_reject.stderr.strip()}) adm_rej=({r58_adm_wider_reject.returncode},{r58_adm_wider_reject.stderr.strip()}) adm_ok={r58_adm_same_ok.returncode} full=({rc58_full},{doc58_full.get('mode')},{r58_cand_full_ok.returncode})",
        )
    finally:
        shutil.rmtree(base, ignore_errors=True)

    passed = sum(1 for _, ok, _ in results if ok)
    for name, ok, detail in results:
        mark = "PASS" if ok else "FAIL"
        extra = f" — {detail}" if not ok and detail else ""
        print(f"{mark}  {name}{extra}")
    print(f"\n{passed}/{len(results)} 통과")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
