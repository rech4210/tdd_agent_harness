"""WO-H216 묶음 A Red 사례: HW-17(suspicious) · HW-18(비ASCII ID 경고) · HW-24(다중 선행 입장 기준) · HW-26(run_gates 예비/기준 경고).

사용: python harness/selftest/check_h216_mutation_admission_cases.py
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
PY = sys.executable
sys.path[:0] = [str(ROOT / "harness"), str(ROOT)]

import run_gates  # noqa: E402
import test_meaning  # noqa: E402
from adapters.python import adapter  # noqa: E402


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def init_git(repo: Path) -> None:
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@local")


def commit_file(repo: Path, rel: str, text: str, msg: str = "c") -> str:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    git(repo, "add", rel)
    git(repo, "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


def _mock_stats_run(stats_path: Path, doc: dict, *, run_rc: int = 0, run_out: str = ""):
    def _fn(cmd):
        if "export-cicd-stats" in " ".join(str(x) for x in cmd):
            stats_path.parent.mkdir(parents=True, exist_ok=True)
            stats_path.write_text(json.dumps(doc), encoding="utf-8")
            return 0, ""
        return run_rc, run_out
    return _fn


def cases_hw17(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    gate = {
        "id": "G6",
        "name": "mutation",
        "kind": "mutation",
        "run": ["mutmut", "run"],
        "stats": ["mutmut", "export-cicd-stats"],
        "stats_file": "mutants/stats.json",
        "min_score": 0.6,
    }

    # A1-01: 일부 suspicious (killed 7, suspicious 3) → score 0.700 >= 0.6 이라도 FAIL + suspicious 카운트 · 모듈 표시
    r1 = base / "hw17_partial"
    (r1 / "mutants").mkdir(parents=True)
    doc1 = {"total": 10, "killed": 7, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 3}
    (r1 / "mutants" / "src" / "pkg").mkdir(parents=True)
    (r1 / "mutants" / "src" / "pkg" / "mod_a.py.meta").write_text(
        json.dumps({
            "exit_code_by_key": {
                "pkg.mod_a.f__mutmut_1": 35,
                "pkg.mod_a.f__mutmut_2": 35,
                "pkg.mod_a.f__mutmut_3": 35,
                "pkg.mod_a.f__mutmut_4": 1,
            }
        }),
        encoding="utf-8",
    )
    with patch.object(adapter, "ROOT", r1), patch.object(run_gates, "ADAPTER", adapter), \
            patch.object(run_gates, "run", side_effect=_mock_stats_run(r1 / "mutants" / "stats.json", doc1, run_out="worker error line")):
        ok, detail = run_gates.mutation_gate(gate)
        lm = dict(run_gates.LAST_MUTATION or {})
    good = (
        not ok
        and "0.700" in detail
        and "suspicious" in detail.lower()
        and "3" in detail
        and "mod_a" in detail
        and lm.get("suspicious") == 3
    )
    rows.append(("A1-01 HW-17 일부 suspicious(7 killed, 3 suspicious) → 점수 0.700 · G6 FAIL · 모듈/카운트 보고", good, f"ok={ok} lm={lm} detail={detail}"))

    # A1-02: stats.json 에 suspicious 키 없어도 *.meta exit 35 보충 집계
    r2 = base / "hw17_meta_fallback"
    (r2 / "mutants" / "src" / "pkg").mkdir(parents=True)
    doc2 = {"total": 5, "killed": 3, "survived": 0, "timeout": 0, "no_tests": 0}
    (r2 / "mutants" / "src" / "pkg" / "mod_b.py.meta").write_text(
        json.dumps({"exit_code_by_key": {"pkg.mod_b.g__mutmut_1": 35, "pkg.mod_b.g__mutmut_2": 35}}),
        encoding="utf-8",
    )
    with patch.object(adapter, "ROOT", r2), patch.object(run_gates, "ADAPTER", adapter), \
            patch.object(run_gates, "run", side_effect=_mock_stats_run(r2 / "mutants" / "stats.json", doc2)):
        ok2, detail2 = run_gates.mutation_gate(gate)
        lm2 = dict(run_gates.LAST_MUTATION or {})
    good2 = (not ok2 and "0.600" in detail2 and "mod_b" in detail2 and lm2.get("suspicious") == 2)
    rows.append(("A1-02 HW-17 stats.json 에 suspicious 없어도 meta exit 35 보충 → FAIL · 0.600", good2, f"ok={ok2} lm={lm2} detail={detail2}"))

    # A1-03: 전부 suspicious → "변이 전 테스트가 실패" 대신 suspicious · 작업자 오류 · 출력 줄
    r3 = base / "hw17_all_susp"
    (r3 / "mutants" / "src" / "pkg").mkdir(parents=True)
    doc3 = {"total": 4, "killed": 0, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 4}
    (r3 / "mutants" / "src" / "pkg" / "mod_c.py.meta").write_text(
        json.dumps({"exit_code_by_key": {f"pkg.mod_c.h__mutmut_{i}": 35 for i in range(4)}}),
        encoding="utf-8",
    )
    with patch.object(adapter, "ROOT", r3), patch.object(run_gates, "ADAPTER", adapter), \
            patch.object(run_gates, "run", side_effect=_mock_stats_run(r3 / "mutants" / "stats.json", doc3, run_rc=1, run_out="ERROR: not found: tests/test_x.py::test_k")):
        ok3, detail3 = run_gates.mutation_gate(gate)
    good3 = (
        not ok3
        and "변이 전 테스트가 실패" not in detail3
        and "suspicious" in detail3.lower()
        and "작업자 오류" in detail3
        and "mod_c" in detail3
        and "ERROR: not found" in detail3
    )
    rows.append(("A1-03 HW-17 전부 suspicious → 기준 실행 실패 문구 대신 suspicious·작업자 오류·출력", good3, f"ok={ok3} detail={detail3}"))

    # A1-04: suspicious == 0 이면 LAST_MUTATION 정확히 기존 6필드 (하위 호환)
    r4 = base / "hw17_zero"
    (r4 / "mutants").mkdir(parents=True)
    doc4 = {"total": 3, "killed": 3, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 0}
    with patch.object(adapter, "ROOT", r4), patch.object(run_gates, "ADAPTER", adapter), \
            patch.object(run_gates, "run", side_effect=_mock_stats_run(r4 / "mutants" / "stats.json", doc4)):
        ok4, detail4 = run_gates.mutation_gate(gate)
        lm4 = dict(run_gates.LAST_MUTATION or {})
    good4 = ok4 and set(lm4.keys()) == {"total", "killed", "survived", "timeout", "no_tests", "excluded"}
    rows.append(("A1-04 HW-17 suspicious 0 → 통과 · LAST_MUTATION 기존 6필드 유지", good4, f"ok={ok4} lm={lm4} detail={detail4}"))
    return rows


def cases_hw18(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    fn = getattr(adapter, "check_mutation_test_ids", None)
    if not callable(fn):
        rows.append(("A2-01 HW-18 adapter.check_mutation_test_ids 함수 존재", False, "missing"))
        return rows

    # 정적 AST 스캔: 비ASCII ids, pytest.param id, 비ASCII values(ids 생략), 비ASCII 함수명
    r1 = base / "hw18_ast"
    tfile = r1 / "tests" / "unit" / "test_sample.py"
    tfile.parent.mkdir(parents=True)
    tfile.write_text(
        'import pytest\n'
        'CASES = [("한글", 1)]\n'
        '@pytest.mark.parametrize("x", [1, 2], ids=["ok_1", "한글_2"])\n'
        'def test_ids(x):\n    assert x > 0\n\n'
        '@pytest.mark.parametrize("x", [pytest.param(1, id="bad\\nid")])\n'
        'def test_param(x):\n    assert x == 1\n\n'
        '@pytest.mark.parametrize("label,val", CASES)\n'
        'def test_const_vals(label, val):\n    assert val == 1\n\n'
        'def test_한글이름():\n    assert True\n',
        encoding="utf-8",
    )
    warns = fn(r1, test_scope=["tests/unit/test_sample.py"])
    joined = "\n".join(warns)
    good1 = (
        len(warns) >= 4
        and all(w.startswith("경고: 변이 도구가 다시 고르지 못할 수 있는 테스트 ID") for w in warns)
        and "ASCII" in joined
        and ("test_ids" in joined or "한글_2" in joined)
    )
    rows.append(("A2-01 HW-18 정적 AST 스캔: 비ASCII/제어문자/백슬래시 ID 4종 경고", good1, f"warns={warns}"))

    # ASCII 정상 테스트는 경고 0건
    r_ok = base / "hw18_ok"
    tok = r_ok / "tests" / "unit" / "test_ok.py"
    tok.parent.mkdir(parents=True)
    tok.write_text(
        'import pytest\n'
        '@pytest.mark.parametrize("x", [1, 2], ids=["case-1", "case_2.a"])\n'
        'def test_clean(x):\n    assert x > 0\n',
        encoding="utf-8",
    )
    warns_ok = fn(r_ok, test_scope=["tests/unit/test_ok.py"])
    rows.append(("A2-02 HW-18 ASCII 정상 테스트 ID → 경고 0건", warns_ok == [], f"warns={warns_ok}"))

    # mutmut-stats.json 스캔: 노드 ID [...] 안의 백슬래시
    r_stats = base / "hw18_stats"
    (r_stats / "mutants").mkdir(parents=True)
    (r_stats / "mutants" / "mutmut-stats.json").write_text(
        json.dumps({
            "duration_by_test": {
                r"tests/unit/test_s.py::test_k[\uaca8]": 0.01,
                "tests/unit/test_s.py::test_k[ascii_ok]": 0.01,
            },
            "tests_by_mangled_function_name": {},
        }),
        encoding="utf-8",
    )
    w_stats = fn(r_stats, test_scope=[], mutants_dir=r_stats / "mutants")
    rows.append((
        "A2-03 HW-18 mutmut-stats.json 내 \\uXXXX 백슬래시 ID 검출",
        len(w_stats) == 1 and "test_k" in w_stats[0] and "ascii_ok" not in w_stats[0],
        f"warns={w_stats}",
    ))

    # run_gates.py: 경고만 붙고 통과 여부 불변 (mutation_gate · traceability_gate)
    r_mg = base / "hw18_mg"
    (r_mg / "tests" / "unit").mkdir(parents=True)
    (r_mg / "tests" / "unit" / "test_w.py").write_text(
        "\n".join([
            "import pytest",
            '@pytest.mark.parametrize("x", [1], ids=["한글"])',
            "def test_w(x):",
            "    assert x",
            "",
        ]),
        encoding="utf-8",
    )
    (r_mg / "mutants").mkdir(parents=True)
    (r_mg / "mutants" / "stats.json").write_text(
        json.dumps({"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0}),
        encoding="utf-8",
    )
    mgate = {
        "id": "G6",
        "name": "mutation",
        "kind": "mutation",
        "run": ["mutmut", "run"],
        "stats": ["mutmut", "export-cicd-stats"],
        "stats_file": "mutants/stats.json",
        "min_score": 0.85,
        "_admission_test_scope": ["tests/unit/test_w.py"],
    }
    with patch.object(adapter, "ROOT", r_mg), patch.object(run_gates, "ROOT", r_mg), \
            patch.object(run_gates, "ADAPTER", adapter), \
            patch.object(run_gates, "run", side_effect=_mock_stats_run(r_mg / "mutants" / "stats.json", {"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0})):
        ok_m, det_m = run_gates.mutation_gate(mgate)
    rows.append((
        "A2-04 HW-18 mutation_gate 경고 출력 · 통과 여부 불변(PASS 유지)",
        ok_m and "경고: 변이 도구가 다시 고르지 못할 수 있는 테스트 ID" in det_m,
        f"ok={ok_m} det={det_m}",
    ))
    return rows


def cases_hw24(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    # 병렬 선행 A, B → 병합 커밋 M → C 테스트 커밋 T → C 기준 태그
    repo = base / "hw24_merge"
    repo.mkdir()
    init_git(repo)
    commit_file(repo, "README.md", "root\n", "root")
    git(repo, "checkout", "-q", "-b", "br-a")
    sha_a = commit_file(repo, "src/a.py", "A = 1\n", "a")
    git(repo, "tag", "-a", "a-closed", "-m", "a", sha_a)
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "br-b")
    sha_b = commit_file(repo, "src/b.py", "B = 1\n", "b")
    git(repo, "tag", "-a", "b-closed", "-m", "b", sha_b)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "br-a", "-m", "merge a")
    git(repo, "merge", "-q", "--no-ff", "br-b", "-m", "merge b")
    merge_sha = git(repo, "rev-parse", "HEAD")
    lock_sha = commit_file(repo, "tests/test_c.py", "def test_c(): assert True\n", "c-lock")
    slices = {"A": {"wo": "A"}, "B": {"wo": "B"}, "C": {"wo": "C", "depends": ["A", "B"]}}
    b_sha, b_src, b_err = test_meaning.resolve_admission_base(
        repo, slice_id="C", sl=slices["C"], slices_dict=slices, gates_doc={}, lock_commit=lock_sha
    )
    rows.append((
        "A3-01 HW-24 병렬 선행 A · B 병합 커밋 M → 최소 공통 수렴 커밋 M 자동 도출",
        b_err is None and b_sha == merge_sha and b_src.startswith("dep_closed_merge:") and "a-closed" in b_src and "b-closed" in b_src,
        f"sha={b_sha} want={merge_sha} src={b_src} err={b_err}",
    ))

    # 미병합 선행 태그가 있으면 fail-closed
    git(repo, "checkout", "-q", "-b", "br-d", sha_a)
    sha_d = commit_file(repo, "src/d.py", "D = 1\n", "d")
    git(repo, "tag", "-a", "d-closed", "-m", "d", sha_d)
    git(repo, "checkout", "-q", "main")
    slices2 = {**slices, "D": {"wo": "D"}, "E": {"wo": "E", "depends": ["B", "D"]}}
    e_sha, e_src, e_err = test_meaning.resolve_admission_base(
        repo, slice_id="E", sl=slices2["E"], slices_dict=slices2, gates_doc={}, lock_commit=lock_sha
    )
    rows.append((
        "A3-02 HW-24 미병합 선행 태그 포함 시 fail-closed",
        e_sha is None and bool(e_err) and "d-closed" in str(e_err),
        f"sha={e_sha} src={e_src} err={e_err}",
    ))

    # criss-cross 다이아몬드(최소 수렴 커밋 2개) → fail-closed
    repo2 = base / "hw24_crisscross"
    repo2.mkdir()
    init_git(repo2)
    commit_file(repo2, "README.md", "r\n", "r")
    git(repo2, "checkout", "-q", "-b", "x")
    sx = commit_file(repo2, "x.py", "X=1\n", "x")
    git(repo2, "tag", "-a", "x-closed", "-m", "x", sx)
    git(repo2, "checkout", "-q", "main")
    git(repo2, "checkout", "-q", "-b", "y")
    sy = commit_file(repo2, "y.py", "Y=1\n", "y")
    git(repo2, "tag", "-a", "y-closed", "-m", "y", sy)
    # m1 on x merges y; m2 on y merges x; main merges m1 and m2
    git(repo2, "checkout", "-q", "x")
    git(repo2, "merge", "-q", "--no-ff", "y", "-m", "m1")
    git(repo2, "checkout", "-q", "y")
    git(repo2, "merge", "-q", "--no-ff", sx, "-m", "m2")
    git(repo2, "checkout", "-q", "main")
    git(repo2, "merge", "-q", "--no-ff", "x", "-m", "top1")
    git(repo2, "merge", "-q", "--no-ff", "y", "-m", "top2")
    lc2 = commit_file(repo2, "tests/test_z.py", "def test_z(): assert True\n", "z")
    sl2 = {"X": {"wo": "X"}, "Y": {"wo": "Y"}, "Z": {"wo": "Z", "depends": ["X", "Y"]}}
    z_sha, z_src, z_err = test_meaning.resolve_admission_base(
        repo2, slice_id="Z", sl=sl2["Z"], slices_dict=sl2, gates_doc={}, lock_commit=lc2
    )
    rows.append((
        "A3-03 HW-24 criss-cross(최소 수렴 2개) → fail-closed · --admission-base 안내",
        z_sha is None and bool(z_err) and "--admission-base" in str(z_err),
        f"sha={z_sha} src={z_src} err={z_err}",
    ))

    # F3: dep_closed_merge 기준이 범위 안 테스트 파일을 이미 담고 있으면 run_gates.py 가 실패해야 한다
    repo_f3 = base / "hw24_f3"
    repo_f3.mkdir()
    shutil.copytree(ROOT / "harness", repo_f3 / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM", "selftest"))
    shutil.copytree(ROOT / "adapters", repo_f3 / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    (repo_f3 / "config").mkdir()
    (repo_f3 / "reports").mkdir()
    init_git(repo_f3)
    commit_file(repo_f3, "README.md", "root\n", "root")
    git(repo_f3, "checkout", "-q", "-b", "br-a")
    sha_a3 = commit_file(repo_f3, "src/a.py", "A = 1\n", "a")
    git(repo_f3, "tag", "-a", "a-closed", "-m", "a", sha_a3)
    git(repo_f3, "checkout", "-q", "main")
    git(repo_f3, "checkout", "-q", "-b", "br-b")
    sha_b3 = commit_file(repo_f3, "src/b.py", "B = 1\n", "b")
    git(repo_f3, "tag", "-a", "b-closed", "-m", "b", sha_b3)
    # C 브랜치가 a-closed 위에서 테스트를 먼저 커밋하고 b-closed 를 병합
    git(repo_f3, "checkout", "-q", "-b", "br-c", sha_a3)
    commit_file(repo_f3, "tests/test_c.py", "def test_c():\n    assert True\n", "c-test-before-merge")
    git(repo_f3, "merge", "-q", "--no-ff", "br-b", "-m", "merge b into c")
    m_sha = git(repo_f3, "rev-parse", "HEAD")

    import importlib.util
    spec_rg = importlib.util.spec_from_file_location("_h216_rg_f3", ROOT / "harness" / "run_gates.py")
    assert spec_rg and spec_rg.loader
    rg = importlib.util.module_from_spec(spec_rg)
    spec_rg.loader.exec_module(rg)
    rg.ROOT = repo_f3
    orig_ad = rg.ADAPTER

    class _FakeAd:
        @staticmethod
        def run_mutation(root, gate, excluded_fn=None):
            return {
                "counts": {"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0},
                "excluded": [],
            }

        @staticmethod
        def run_per_test_mutation(root, gate, report_rel):
            return True, "ok"

    rg.ADAPTER = _FakeAd()
    try:
        ok_f3, msg_f3 = rg.mutation_gate({
            "id": "G6",
            "name": "mutation",
            "kind": "mutation",
            "min_score": 0.85,
            "per_test_enabled": True,
            "per_test_slice": "C",
            "_g6_admission_enabled": True,
            "_g6_admission_base": m_sha,
            "_g6_admission_source": "dep_closed_merge:a-closed+b-closed",
            "_admission_test_scope": ["tests/test_c.py"],
        })
    finally:
        rg.ADAPTER = orig_ad
    rows.append((
        "A3-04 (r2 F3) dep_closed_merge 기준에 범위 안 테스트가 이미 있으면 G6 FAIL (fail-closed)",
        (not ok_f3) and "[새 테스트 입장(G6)] 입장 기준" in msg_f3 and m_sha[:10] in msg_f3,
        f"ok={ok_f3} msg={msg_f3}",
    ))

    # A3-05 (r3 G1): 병합 전 테스트 3개 커밋 → b-closed 병합(M) → 병합 뒤 FR-001 테스트 1개 추가(lock_sha)
    repo_g1 = base / "hw24_g1"
    repo_g1.mkdir()
    init_git(repo_g1)
    commit_file(repo_g1, "README.md", "root\n", "root")
    git(repo_g1, "checkout", "-q", "-b", "br-a")
    sha_ga = commit_file(repo_g1, "src/a.py", "A = 1\n", "a")
    git(repo_g1, "tag", "-a", "a-closed", "-m", "a", sha_ga)
    git(repo_g1, "checkout", "-q", "main")
    git(repo_g1, "checkout", "-q", "-b", "br-b")
    sha_gb = commit_file(repo_g1, "src/b.py", "B = 1\n", "b")
    git(repo_g1, "tag", "-a", "b-closed", "-m", "b", sha_gb)
    git(repo_g1, "checkout", "-q", "-b", "br-c", sha_ga)
    commit_file(
        repo_g1,
        "tests/test_c.py",
        "def test_1(): assert True\ndef test_2(): assert True\ndef test_3(): assert True\n",
        "c-pre-merge-tests",
    )
    git(repo_g1, "merge", "-q", "--no-ff", "br-b", "-m", "merge b into c")
    lock_g1 = commit_file(
        repo_g1,
        "tests/test_c.py",
        "def test_1(): assert True\ndef test_2(): assert True\ndef test_3(): assert True\ndef test_fr1(): assert True\n",
        "c-post-merge-test",
    )
    sl_g1 = {"A": {"wo": "A"}, "B": {"wo": "B"}, "C": {"wo": "C", "depends": ["A", "B"]}}
    g1_sha, g1_src, g1_err = test_meaning.resolve_admission_base(
        repo_g1, slice_id="C", sl=sl_g1["C"], slices_dict=sl_g1, gates_doc={}, lock_commit=lock_g1,
        test_scope=["tests/test_c.py"],
    )
    rows.append((
        "A3-05 (r3 G1) 병합 전 테스트 커밋 + 병합 뒤 테스트 추가 → resolver fail-closed",
        g1_sha is None and bool(g1_err) and "--admission-base" in str(g1_err),
        f"sha={g1_sha} src={g1_src} err={g1_err}",
    ))

    # A3-06 (r3 G1 가드): 병렬 선행 A(tests/test_a.py) · B(tests/test_b.py)가 각 closed 태그 전에 추가 → 병합(M) → C 테스트 추가
    repo_g1_ok = base / "hw24_g1_ok"
    repo_g1_ok.mkdir()
    init_git(repo_g1_ok)
    commit_file(repo_g1_ok, "README.md", "root\n", "root")
    git(repo_g1_ok, "checkout", "-q", "-b", "br-a")
    commit_file(repo_g1_ok, "src/a.py", "A = 1\n", "a")
    sha_oa = commit_file(repo_g1_ok, "tests/test_a.py", "def test_a(): assert True\n", "ta")
    git(repo_g1_ok, "tag", "-a", "a-closed", "-m", "a", sha_oa)
    git(repo_g1_ok, "checkout", "-q", "main")
    git(repo_g1_ok, "checkout", "-q", "-b", "br-b")
    commit_file(repo_g1_ok, "src/b.py", "B = 1\n", "b")
    sha_ob = commit_file(repo_g1_ok, "tests/test_b.py", "def test_b(): assert True\n", "tb")
    git(repo_g1_ok, "tag", "-a", "b-closed", "-m", "b", sha_ob)
    git(repo_g1_ok, "checkout", "-q", "main")
    git(repo_g1_ok, "merge", "-q", "--no-ff", "br-a", "-m", "merge a")
    git(repo_g1_ok, "merge", "-q", "--no-ff", "br-b", "-m", "merge b")
    m_ok = git(repo_g1_ok, "rev-parse", "HEAD")
    lock_ok = commit_file(repo_g1_ok, "tests/test_c.py", "def test_c(): assert True\n", "tc")
    sl_ok = {"A": {"wo": "A"}, "B": {"wo": "B"}, "C": {"wo": "C", "depends": ["A", "B"]}}
    o1_sha, o1_src, o1_err = test_meaning.resolve_admission_base(
        repo_g1_ok, slice_id="C", sl=sl_ok["C"], slices_dict=sl_ok, gates_doc={}, lock_commit=lock_ok,
        test_scope=["tests/test_c.py"],
    )
    o2_sha, o2_src, o2_err = test_meaning.resolve_admission_base(
        repo_g1_ok, slice_id="C", sl=sl_ok["C"], slices_dict=sl_ok, gates_doc={}, lock_commit=lock_ok,
        test_scope=None,
    )
    rows.append((
        "A3-06 (r3 G1 가드) 정상 병렬 선행(각 태그 전 테스트 추가) → M 정상 반환(오탐 0)",
        o1_err is None and o1_sha == m_ok and o1_src.startswith("dep_closed_merge:")
        and o2_err is None and o2_sha == m_ok and o2_src.startswith("dep_closed_merge:"),
        f"o1=({o1_sha},{o1_src},{o1_err}) o2=({o2_sha},{o2_src},{o2_err}) want={m_ok}",
    ))
    return rows


def cases_hw26(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    p = base / "hw26_rg"
    p.mkdir()
    shutil.copytree(ROOT / "harness", p / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM", "selftest"))
    shutil.copytree(ROOT / "adapters", p / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    (p / "config").mkdir()
    (p / "config" / "gates.toml").write_text(
        '[harness]\nadapter = "python"\n\n[[gate]]\nid = "OK"\nname = "ok"\n'
        'cmd = ["python", "-c", "import sys; sys.exit(0)"]\n',
        encoding="utf-8",
        newline="\n",
    )
    (p / "reports").mkdir()
    init_git(p)
    sha1 = commit_file(p, "work_orders/WO-7.md", "v1\n", "wo1")
    sha2 = commit_file(p, "work_orders/WO-7.md", "v2\n", "wo2")
    ev_lines = [
        {"ts": "2026-12-21T01:00:00Z", "kind": "base_tag", "wo": "WO-7", "tag": "wo7-base-2", "sha": sha2},
        {"ts": "2026-12-21T01:01:00Z", "kind": "model_usage", "wo": "WO-7", "role": "implementer", "speculative": True, "round": 1},
        {"ts": "2026-12-21T01:02:00Z", "kind": "test_lock", "wo": "WO-7", "files": 1, "wo_hash": "oldhash"},
    ]
    (p / "reports" / "events.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in ev_lines) + "\n", encoding="utf-8", newline="\n"
    )
    r = subprocess.run(
        [PY, "harness/run_gates.py", "--role", "implementer", "--base", sha1, "--wo", "WO-7"],
        cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rep = json.loads((p / "reports" / "gate_report.json").read_text(encoding="utf-8"))
    warns = rep.get("warnings") or []
    joined = "\n".join(warns) + "\n" + r.stderr
    good = (
        r.returncode == 0
        and len(warns) >= 2
        and "최신 기준 태그" in joined
        and "wo7-base-2" in joined
        and "재잠금 전" in joined
    )
    rows.append(("A4-01 HW-26 run_gates.py: 기준 태그 불일치 · 재잠금 전 예비 회차 → 경고 2건 · gate_report warnings 기록", good, f"rc={r.returncode} warns={warns} stderr={r.stderr}"))
    return rows


def main() -> int:
    rows: list[tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory(prefix="h216-a-") as td:
        base = Path(td)
        rows += cases_hw17(base)
        rows += cases_hw18(base)
        rows += cases_hw24(base)
        rows += cases_hw26(base)
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(f"{'OK ' if ok else 'BAD'} {name}" + ("" if ok else f"  — {detail[:320]}"))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
