"""WO-H214 묶음 A (변이 · 입장) Red 사례 — HW-1 · 2 · 5 · 11 · 15.

계약 (dev/WO-H214.md "A. 변이 · 입장"):
  A1 설정 주입  : run_gates --slice <S> 의 G6 은 슬라이스가 해석한 변이 설정을 실행에 주입한다
                  (pyproject 와 달라도 불일치로 실패하지 않음 · 저장소 pyproject 바이트 불변 · 전체 실행은 pyproject 그대로)
  A2 범위       : 슬라이스 테스트 선택 밖의 테스트 모듈은 주입된 실행에서 수집되지 않는다
  A3 입장 범위  : --slice 가 있으면 G6 · GT 의 새 테스트 입장 대상은 슬라이스 테스트 범위 안의 것만
  A4 기준 경고  : 범위 안 새 테스트 0개 + 범위 안 테스트 파일이 기준에 이미 있으면 명시 기준은 G6 실패, 그 밖은 경고 줄
  A5 재사용     : 입장용 테스트별 변이 보고서를 키로 저장 · 재사용 (<git 공용 폴더>/harness-cache/g6/<키>.json, --no-g6-cache · R2-2)
  A6 수집 오류  : 개별 테스트 실행의 suspicious 종료 코드는 실패가 아니라 collection_error 로 남긴다

방식: 진짜 mutmut 은 selftest 환경에 없다. 가짜 `mutmut` 패키지(`python -m mutmut run`)가 실행 폴더의
./pyproject.toml [tool.mutmut] 만 읽고, 설정이 슬라이스와 맞고 수집 오류가 없을 때만 통계를 통과로 낸다.
테스트별 변이는 게이트의 `per_test` 사용자 명령(가짜 스크립트)이 보고서를 쓴다. 어댑터가 격리 실행 폴더를 쓰든
말든 관찰 가능한 출력(게이트 상세 · 원장 · 가짜 도구가 남긴 기록 · 저장소 바이트)만 본다.
Windows 에서는 변이 도구가 WSL 로 가므로 저장소 실행 사례는 건너뛴다(통과 · SKIP 표기). 리눅스에서 돌린다
(scripts/selftest_wsl.py -- --only check_h214_mutation_admission_cases).

이름에 [가드] 가 붙은 사례는 지금 동작이라 처음부터 통과해야 하며 회귀 방지용이다.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
sys.path[:0] = [str(ROOT / "harness"), str(ROOT)]

IS_WINDOWS = os.name == "nt"

FAKE_MUTMUT_MAIN = r'''
"""가짜 mutmut — 실행 폴더의 ./pyproject.toml [tool.mutmut] 만 읽는다 (mutmut 3 과 같은 제약)."""
import ast, json, os, sys, tomllib
from pathlib import Path

def load_cfg():
    p = Path("pyproject.toml")
    if not p.is_file():
        return {}
    tool = tomllib.loads(p.read_text(encoding="utf-8")).get("tool", {})
    mm = tool.get("mutmut", {}) if isinstance(tool, dict) else {}
    return mm if isinstance(mm, dict) else {}

def imported_files(test_file):
    out = []
    try:
        tree = ast.parse(Path(test_file).read_text(encoding="utf-8"))
    except Exception:
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("demo."):
            out.append("src/demo/" + node.module.split(".")[1] + ".py")
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("demo."):
                    out.append("src/demo/" + a.name.split(".")[1] + ".py")
    return out

def selected_test_files(cfg):
    sel = cfg.get("pytest_add_cli_args_test_selection") or []
    files = []
    if sel:
        for s in sel:
            f = str(s).replace("\\", "/").split("::")[0]
            p = Path(f)
            if p.is_dir():
                files += sorted(x.as_posix() for x in p.rglob("test_*.py"))
            else:
                files.append(f)
    else:
        files = sorted(x.as_posix() for x in Path("tests").rglob("test_*.py"))
    return files

def write_meta():
    """진짜 mutmut 처럼 본 실행 결과를 mutants/**/*.meta 의 exit_code_by_key 로 남긴다 (R6-6: 재사용 대조용).
    변이 ID 는 테스트별 가짜 명세(pt_spec.json)와 같다. FAKE_MUT_SURVIVE=id,id 면 그 변이는 살아남은 것으로 쓴다."""
    cands = []
    if os.environ.get("FAKE_PT_SPEC"):
        cands.append(Path(os.environ["FAKE_PT_SPEC"]))
    cands += [Path("pt_spec.json"), Path(__file__).resolve().parent.parent / "pt_spec.json"]
    spec = None
    for c in cands:
        if c.is_file():
            spec = json.loads(c.read_text(encoding="utf-8"))
            break
    if not isinstance(spec, dict):
        return
    keys = {}
    for mid, info in (spec.get("mutants") or {}).items():
        keys[mid] = 1 if isinstance(info, dict) and info.get("status") == "detected" else 0
    for mid in [x for x in os.environ.get("FAKE_MUT_SURVIVE", "").split(",") if x]:
        if mid in keys:
            keys[mid] = 0
    for pair in [x for x in os.environ.get("FAKE_MUT_CODE", "").split(",") if "=" in x]:
        mid, _, code = pair.partition("=")
        if mid in keys:
            keys[mid] = int(code)
    Path("mutants/src/demo").mkdir(parents=True, exist_ok=True)
    Path("mutants/src/demo/a.py.meta").write_text(
        json.dumps({"exit_code_by_key": keys, "durations_by_key": {}}), encoding="utf-8"
    )

def main():
    cfg = load_cfg()
    files = selected_test_files(cfg)
    errors, imported = [], set()
    for f in files:
        for mod_file in imported_files(f):
            if not Path(mod_file).is_file():
                if f not in errors:
                    errors.append(f)
            imported.add(mod_file)
    sp = {str(x).replace("\\", "/") for x in (cfg.get("source_paths") or [])}
    consistent = bool(sp) and sp == imported
    if errors:
        stats = {"total": 10, "killed": 0, "survived": 0, "timeout": 0, "no_tests": 0}
    elif consistent:
        stats = {"total": 10, "killed": 10, "survived": 0, "timeout": 0, "no_tests": 0}
    else:
        stats = {"total": 10, "killed": 1, "survived": 9, "timeout": 0, "no_tests": 0}
    sub = sys.argv[1] if len(sys.argv) > 1 else ""
    if sub == "run":
        log = os.environ.get("FAKE_MUT_LOG")
        if log:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"cfg": cfg, "errors": errors, "consistent": consistent}, ensure_ascii=False) + "\n")
    Path("mutants").mkdir(exist_ok=True)
    Path("mutants/mutmut-cicd-stats.json").write_text(json.dumps(stats), encoding="utf-8")
    if sub == "run":
        write_meta()
    return 0

sys.exit(main())
'''

FAKE_PT = r'''
"""가짜 테스트별 변이 수집기 — 사용자 명령(per_test)이다. 호출 횟수를 FAKE_PT_LOG 에 남긴다."""
import json, os, sys
from pathlib import Path

out = Path(sys.argv[1])
log = os.environ.get("FAKE_PT_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("call\n")
if os.environ.get("FAKE_PT_FAIL"):
    print("가짜 수집기 실패", file=sys.stderr)
    sys.exit(3)
spec_path = os.environ.get("FAKE_PT_SPEC") or str(Path(__file__).resolve().parent / "pt_spec.json")
doc = json.loads(Path(spec_path).read_text(encoding="utf-8"))
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(doc), encoding="utf-8")
'''

SPEC_MD = """# 명세

## Requirements

- **FR-001**: 양수를 받는다
"""

GATES_TOML = (
    '[harness]\nadapter = "python"\n\n'
    '[[gate]]\nid = "G6"\nname = "돌연변이 점수"\nkind = "mutation"\n'
    'run = ["python", "-m", "mutmut", "run"]\n'
    'stats = ["python", "-m", "mutmut", "export-cicd-stats"]\n'
    'stats_file = "mutants/mutmut-cicd-stats.json"\nmin_score = 0.85\n'
    'per_test = ["python", "fake_pt.py", "{out}"]\n'
)

SLICES_TOML = """
[slice.A]
title = "A"
files = ["src/demo/a.py"]
tests = ["tests/unit/test_a.py"]

[slice.B]
title = "B"
files = ["src/demo/b.py"]
tests = ["tests/unit/test_b.py"]

[slice.D]
title = "D (nodeid 범위)"
files = ["src/demo/d.py"]
tests = ["tests/unit/test_d.py::TestK"]

[slice.E]
title = "E (범위 안 새 테스트에 ID 없음)"
files = ["src/demo/e.py"]
tests = ["tests/unit/test_e.py"]

[slice.F]
title = "F (명시 mutation_config)"
files = ["src/demo/a.py"]
tests = ["tests/unit/test_a.py"]

[slice.F.mutation_config]
source_paths = ["src/demo/a.py"]
pytest_add_cli_args_test_selection = ["tests/unit/test_a.py"]
debug = false
"""

KIND_CFG = {
    "A": ('["src/demo/a.py"]', '["tests/unit/test_a.py"]'),
    "B": ('["src/demo/b.py"]', '["tests/unit/test_b.py"]'),
    "D": ('["src/demo/d.py"]', '["tests/unit/test_d.py::TestK"]'),
    "E": ('["src/demo/e.py"]', '["tests/unit/test_e.py"]'),
}

T = "tests/unit"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True
    ).stdout.strip()


def put(repo: Path, rel: str, text: str) -> None:
    f = repo / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8", newline="\n")


def commit_all(repo: Path, msg: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "--allow-empty", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


def _test_src(mod: str, body: str) -> str:
    return f"from demo.{mod} import f\n\n{body}"


def _spec_tests(noisy: bool) -> dict[str, str]:
    """noisy=True 면 슬라이스 밖 새 테스트(ID · 근거 없음)를 섞는다 (A3 용)."""
    id_doc = lambda n: f'def {n}():\n    """FR-001 양수."""\n    assert f(1) == 1\n'  # noqa: E731
    no_id = lambda n: f"def {n}():\n    assert f(1) == 1\n"  # noqa: E731
    pick = no_id if noisy else id_doc
    return {
        f"{T}/test_a.py": _test_src("a", id_doc("test_a1") + "\n" + id_doc("test_a2")),
        f"{T}/test_b.py": _test_src("b", id_doc("test_b1")),
        # test_c.py 는 아직 없는 모듈 demo.c 를 import 한다 — 다른 슬라이스(C)의 테스트 (A2)
        f"{T}/test_c.py": "from demo.c import f\n\n" + pick("test_c1"),
        f"{T}/test_d.py": _test_src(
            "d",
            "class TestK:\n"
            '    def test_k1(self):\n        """FR-001 양수."""\n        assert f(1) == 1\n\n'
            '    def test_k2(self):\n        """FR-001 합."""\n        assert f(2) == 2\n\n'
            "class TestOther:\n"
            + ("    def test_o1(self):\n        assert f(1) == 1\n" if noisy else '    def test_o1(self):\n        """FR-001 양수."""\n        assert f(1) == 1\n')
            + "\n"
            + pick("test_top"),
        ),
        f"{T}/test_e.py": _test_src("e", pick("test_e1")),
    }


def _pt_spec(noisy: bool) -> dict:
    ids = [
        f"{T}/test_a.py::test_a1",
        f"{T}/test_a.py::test_a2",
        f"{T}/test_b.py::test_b1",
        f"{T}/test_d.py::TestK::test_k1",
        f"{T}/test_d.py::TestK::test_k2",
    ]
    tests = {t: {"detected": [f"m_{i}"], "seconds": 0.01, "runs": 1} for i, t in enumerate(ids)}
    mutants = {f"m_{i}": {"status": "detected", "killed_by": [t]} for i, t in enumerate(ids)}
    if not noisy:
        extra = [f"{T}/test_c.py::test_c1", f"{T}/test_d.py::TestOther::test_o1", f"{T}/test_d.py::test_top", f"{T}/test_e.py::test_e1"]
        for j, t in enumerate(extra):
            tests[t] = {"detected": [f"m_x{j}"], "seconds": 0.01, "runs": 1}
            mutants[f"m_x{j}"] = {"status": "detected", "killed_by": [t]}
    return {"mode": "full", "tests": tests, "mutants": mutants}


def build_base(base_dir: Path, name: str, noisy: bool) -> tuple[Path, str, str]:
    """(저장소, 테스트 이전 커밋, 테스트 잠금 커밋). src 는 이전 커밋에, 테스트는 잠금 커밋에 들어 있다."""
    repo = base_dir / name
    repo.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "selftest"))
    shutil.copytree(ROOT / "adapters", repo / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    put(repo, ".gitignore", "reports/\nmutants/\n__pycache__/\n*.pyc\n.pytest_cache/\n")
    put(repo, "config/gates.toml", GATES_TOML)
    put(repo, "config/slices.toml", SLICES_TOML)
    put(repo, "pyproject.toml", '[project]\nname = "demo"\n\n[tool.mutmut]\nsource_paths = ["src/demo/stale.py"]\ndebug = true\n')
    put(repo, "specs/001-demo/spec.md", SPEC_MD)
    put(repo, "mutmut/__init__.py", "")
    put(repo, "mutmut/__main__.py", FAKE_MUTMUT_MAIN)
    put(repo, "fake_pt.py", FAKE_PT)
    put(repo, "pt_spec.json", json.dumps(_pt_spec(noisy)))
    put(repo, "src/demo/__init__.py", "")
    for m in ("a", "b", "d", "e"):
        put(repo, f"src/demo/{m}.py", "def f(x):\n    return x\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "tester")
    git(repo, "config", "gc.auto", "0")
    sha_pre = commit_all(repo, "pre")
    for rel, text in _spec_tests(noisy).items():
        put(repo, rel, text)
    sha_tests = commit_all(repo, "tests")
    return repo, sha_pre, sha_tests


def variant(base_repo: Path, dst: Path, kind: str) -> tuple[Path, str]:
    """저장소를 복사하고 pyproject [tool.mutmut] 를 kind 로 맞춰 커밋한다. kind = global | A | B | D | E."""
    shutil.copytree(base_repo, dst)
    if kind == "global":
        body = '[tool.mutmut]\nsource_paths = ["src/demo/stale.py"]\ndebug = true\n'
    else:
        sp, sel = KIND_CFG[kind]
        body = f"[tool.mutmut]\nsource_paths = {sp}\npytest_add_cli_args_test_selection = {sel}\ndebug = true\n"
    put(dst, "pyproject.toml", '[project]\nname = "demo"\n\n' + body)
    return dst, commit_all(dst, f"cfg-{kind}")


def run_gates(repo: Path, base: str, sl: str | None, *extra: str, env: dict[str, str] | None = None, only: str = "G6"):
    rep_path = repo / "reports" / "gate_report.json"
    rep_path.unlink(missing_ok=True)
    cmd = [PY, "harness/run_gates.py", "--role", "implementer", "--base", base, "--only", only]
    if sl:
        cmd += ["--slice", sl]
    cmd += list(extra)
    full_env = {**os.environ, **(env or {})}
    r = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", env=full_env)
    rep = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    gate = next((g for g in rep.get("gates", []) if g.get("id") == only), {})
    return r, gate


def last_events(repo: Path, kind: str = "gate_run") -> list[dict]:
    p = repo / "reports" / "events.jsonl"
    out: list[dict] = []
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                ev = json.loads(line)
            except Exception:
                continue
            if isinstance(ev, dict) and ev.get("kind") == kind:
                out.append(ev)
    return out


def read_log(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except Exception:
            pass
    return rows


def count_lines(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else 0


def common_dir(repo: Path) -> Path:
    raw = git(repo, "rev-parse", "--git-common-dir")
    cp = Path(raw)
    return cp if cp.is_absolute() else (repo / cp).resolve()


def cache_files(repo: Path) -> list[Path]:
    # WO-H214 R2-2: 재사용 저장소는 git 공용 폴더 아래 harness-cache/g6/
    d = common_dir(repo) / "harness-cache" / "g6"
    return sorted(d.glob("*.json")) if d.is_dir() else []


def worktree_leftovers(repo: Path) -> list[str]:
    # 작업 트리 안에 격리 실행 폴더 · 재사용 저장소가 남으면 안 된다 (R2-2)
    out = git(repo, "status", "--porcelain", "--untracked-files=all", "--ignored")
    bad = []
    for line in out.splitlines():
        path = line[3:]
        if any(k in path for k in ("mutmut_work", "cache/g6", ".harness-cache", "harness-cache")):
            bad.append(path)
    return bad


def tracked_clean(repo: Path) -> bool:
    return git(repo, "status", "--porcelain", "--untracked-files=no") == ""


# ───────────────────────── A6 단위 (per_test_mutmut) ─────────────────────────

T1 = "tests/test_a.py::test_1"
T2 = "tests/test_a.py::test_2"
MK = "pkg.a.x_f__mutmut_1"


def make_mutants_dir(base: Path, name: str) -> Path:
    mdir = base / name / "mutants"
    (mdir / "src" / "pkg").mkdir(parents=True, exist_ok=True)
    (mdir / "mutmut-stats.json").write_text(
        json.dumps(
            {
                "tests_by_mangled_function_name": {"pkg.a.x_f": [T1, T2]},
                "duration_by_test": {T1: 0.01, T2: 0.02},
            }
        ),
        encoding="utf-8",
    )
    (mdir / "src" / "pkg" / "a.py.meta").write_text(
        json.dumps({"exit_code_by_key": {MK: 1}, "durations_by_key": {MK: 0.04}}), encoding="utf-8"
    )
    return mdir


class FakeMutResult:
    def __init__(self, mutant_name: str, exit_code: int, duration: float) -> None:
        self.mutant_name = mutant_name
        self.exit_code = exit_code
        self.duration = duration


def make_stream_runner(code_for):
    class FakeRunner:
        def __init__(self) -> None:
            self.active: dict[str, list[str]] = {}
            self.done: list[FakeMutResult] = []

        def startup(self) -> None:
            pass

        def has_capacity(self) -> bool:
            return len(self.active) < 4

        def submit(self, mutant_name: str, tests: list[str], cpu_limit: int, est: float) -> None:
            self.active[mutant_name] = list(tests)
            self.done.append(FakeMutResult(mutant_name, code_for(mutant_name, list(tests)), 0.01))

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
            pass

    return FakeRunner()


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), str(detail)[-500:]))

    def guarded(name: str, fn) -> None:
        """사례 하나가 예외를 내도 파일 전체가 죽지 않고 그 사례만 실패한다."""
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            case(name, False, f"예외 {type(exc).__name__}: {exc} | {traceback.format_exc()[-300:]}")

    base_dir = Path(tempfile.mkdtemp(prefix="h214-"))
    try:
        if IS_WINDOWS:
            for nm in (
                "A01 슬라이스 주입 G6 통과", "A05 슬라이스 B 같은 커밋 통과", "A11 입장 범위", "A16 입장 기준 경고",
                "A21 재사용 저장", "A22 재사용",
            ):
                case(f"{nm} (SKIP: Windows 는 변이 도구가 WSL 로 감 — 리눅스에서 실행)", True, "SKIP")
        else:
            run_repo_cases(base_dir, case, guarded)
        run_unit_cases(base_dir, case, guarded)
        run_hw40_cases(base_dir, case, guarded)
        run_hw42_cases(base_dir, case, guarded)
        run_g0_cases(case, guarded)
    finally:
        shutil.rmtree(base_dir, ignore_errors=True)

    passed = sum(1 for _, ok, _ in rows if ok)
    for name, ok, detail in rows:
        mark = "PASS" if ok else "FAIL"
        extra = f" — {detail}" if not ok and detail else ""
        print(f"{mark}  {name}{extra}")
    print(f"\n{passed}/{len(rows)} 통과")
    return 0 if passed == len(rows) else 1


# ───────────────────────── 저장소 사례 (A1 · A2 · A3 · A4 · A5 · A6 종단) ─────────────────────────


def run_repo_cases(base_dir: Path, case, guarded) -> None:
    clean_base, pre_c, tests_c = build_base(base_dir, "base_clean", noisy=False)
    noisy_base, pre_n, tests_n = build_base(base_dir, "base_noisy", noisy=True)

    # ── A1 · A2: 전역 pyproject 에서 슬라이스 A · B 가 같은 커밋으로 각각 통과 ──
    def a1_a2() -> None:
        repo, head = variant(clean_base, base_dir / "g_global", "global")
        pyproj_before = (repo / "pyproject.toml").read_bytes()
        mut_log = base_dir / "g_global_mut.log"
        pt_log = base_dir / "g_global_pt.log"
        env = {"FAKE_MUT_LOG": str(mut_log), "FAKE_PT_LOG": str(pt_log)}

        ra, ga = run_gates(repo, tests_c, "A", env=env)
        log_a = read_log(mut_log)
        seen_a = log_a[-1] if log_a else {}
        case(
            "A01 --slice A: pyproject 가 전역 값이어도 G6 통과 (슬라이스 설정 주입, 불일치로 실패하지 않음)",
            ra.returncode == 0 and ga.get("passed") is True,
            f"rc={ra.returncode} detail={ga.get('detail', '')[:400]} err={ra.stderr[-200:]}",
        )
        case(
            "A02 G6 상세에 `변이 설정: 슬라이스 주입` 한 줄",
            "변이 설정: 슬라이스 주입" in ga.get("detail", ""),
            ga.get("detail", "")[:300],
        )
        cfg_a = seen_a.get("cfg", {})
        case(
            "A03 변이 도구가 본 설정 = 슬라이스 값(source_paths · 테스트 선택) + pyproject 의 슬라이스 밖 키(debug=true)",
            cfg_a.get("source_paths") == ["src/demo/a.py"]
            and cfg_a.get("pytest_add_cli_args_test_selection") == ["tests/unit/test_a.py"]
            and cfg_a.get("debug") is True,
            f"seen={seen_a}",
        )
        case(
            "A04 (A2) 주입된 실행은 슬라이스 테스트 선택 밖 모듈(test_c.py → 아직 없는 demo.c)을 수집하지 않는다",
            bool(log_a) and seen_a.get("errors") == [],
            f"seen={seen_a}",
        )

        rb, gb = run_gates(repo, tests_c, "B", env=env)
        log_b = read_log(mut_log)
        seen_b = log_b[-1].get("cfg", {}) if log_b else {}
        case(
            "A05 같은 커밋에서 pyproject 를 바꾸지 않고 --slice B 도 통과하며 B 의 설정이 주입된다 (A2)",
            rb.returncode == 0
            and gb.get("passed") is True
            and seen_b.get("source_paths") == ["src/demo/b.py"]
            and seen_b.get("pytest_add_cli_args_test_selection") == ["tests/unit/test_b.py"]
            and len(log_b) == len(log_a) + 1,
            f"rc={rb.returncode} seen={seen_b} detail={gb.get('detail', '')[:300]}",
        )
        case(
            "A06 저장소 pyproject.toml 은 실행 전후 바이트 불변이고 추적 파일도 깨끗하다 (덮어쓰고 되돌리기 금지)",
            (repo / "pyproject.toml").read_bytes() == pyproj_before
            and tracked_clean(repo)
            and git(repo, "rev-parse", "HEAD") == head,
            f"same={(repo / 'pyproject.toml').read_bytes() == pyproj_before} clean={tracked_clean(repo)}",
        )

        # 명시 mutation_config 도 주입 (슬라이스 값이 pyproject 값을 이긴다)
        rf, gf = run_gates(repo, tests_c, "F", env=env)
        log_f = read_log(mut_log)
        seen_f = log_f[-1].get("cfg", {}) if log_f else {}
        case(
            "A07 명시 mutation_config(debug=false 포함)도 주입 — 변이 도구가 debug=false 를 본다 · 불일치 실패 없음",
            rf.returncode == 0 and gf.get("passed") is True and seen_f.get("debug") is False
            and seen_f.get("source_paths") == ["src/demo/a.py"],
            f"rc={rf.returncode} seen={seen_f} detail={gf.get('detail', '')[:300]}",
        )
        case(
            "A08 A1 실행 뒤에도 저장소 pyproject.toml 불변 (명시 mutation_config 실행 포함)",
            (repo / "pyproject.toml").read_bytes() == pyproj_before and tracked_clean(repo),
            "",
        )
        left = worktree_leftovers(repo)
        case(
            "A40 (R2-2) 슬라이스 G6 뒤 작업 트리 안에 격리 실행 폴더 · 재사용 저장소가 없고, git 공용 폴더 harness-cache/mutation/ 에 있다",
            left == [] and (common_dir(repo) / "harness-cache" / "mutation").is_dir(),
            f"leftovers={left[:5]} mutation_dir={(common_dir(repo) / 'harness-cache' / 'mutation').is_dir()}",
        )

        # R2-1: 예비 기간(결함 0 검토 → 잠금 없음)의 --only 실행은 purpose speculative, 검토 PASS 뒤 잠금이 오면 self_check
        r_s, _g = run_gates(repo, tests_c, "A", "--wo", "WO-R21", env=env)
        ev_s = [e for e in last_events(repo) if e.get("wo") == "WO-R21"]
        case(
            "A41 (R2-1) 검토 기록 없는 WO 의 --only 실행 → gate_run purpose = speculative",
            bool(ev_s) and ev_s[-1].get("purpose") == "speculative",
            f"rc={r_s.returncode} purpose={ev_s[-1].get('purpose') if ev_s else None}",
        )
        ledger = repo / "reports" / "events.jsonl"
        with ledger.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"ts": "2099-01-01T00:00:00Z", "kind": "review_run", "wo": "WO-R21", "reviewer": "x",
                                 "round": 1, "contract_defects": 0, "head": head}) + "\n")
            fh.write(json.dumps({"ts": "2099-01-01T00:00:01Z", "kind": "test_lock", "wo": "WO-R21"}) + "\n")
        r_v, _g = run_gates(repo, tests_c, "A", "--wo", "WO-R21", env=env)
        ev_v = [e for e in last_events(repo) if e.get("wo") == "WO-R21"]
        case(
            "A42 (R2-1) 결함 0 검토 → 잠금 뒤의 --only 실행 → purpose = self_check (예비 아님)",
            len(ev_v) >= 2 and ev_v[-1].get("purpose") == "self_check",
            f"rc={r_v.returncode} purpose={ev_v[-1].get('purpose') if ev_v else None}",
        )

    guarded("A01~A08", a1_a2)

    # ── 전체 실행(--slice 없음)은 pyproject 그대로: 가드 ──
    def full_run_guard() -> None:
        repo, head = variant(clean_base, base_dir / "g_full", "global")
        mut_log = base_dir / "g_full_mut.log"
        env = {"FAKE_MUT_LOG": str(mut_log)}
        r, g = run_gates(repo, tests_c, None, env=env)
        seen = (read_log(mut_log) or [{}])[-1]
        cfg = seen.get("cfg", {})
        case(
            "A09 [가드] --slice 없는 전체 실행은 주입하지 않고 pyproject 그대로 쓴다 (전역 값 · 테스트 선택 없음 · test_c 수집 오류로 G6 실패)",
            bool(seen)
            and cfg.get("source_paths") == ["src/demo/stale.py"]
            and "pytest_add_cli_args_test_selection" not in cfg
            and seen.get("errors") and r.returncode == 1,
            f"rc={r.returncode} seen={seen}",
        )
        # H199 불일치 경로: 게이트 자체 expected_tool_config 가 pyproject 와 다르면 전체 실행에서 실패
        gates_path = repo / "config" / "gates.toml"
        gates_path.write_text(
            GATES_TOML + 'expected_tool_config = { source_paths = ["src/demo/a.py"] }\n', encoding="utf-8", newline="\n"
        )
        mut_log.unlink(missing_ok=True)
        r2, g2 = run_gates(repo, tests_c, None, env=env)
        case(
            "A10 [가드] 전체 실행의 H199 설정 대조(게이트 expected_tool_config)는 그대로 — 불일치 실패 · 변이 도구 미실행",
            r2.returncode == 1 and "pyproject" in g2.get("detail", "") and "source_paths" in g2.get("detail", "")
            and read_log(mut_log) == [],
            f"rc={r2.returncode} detail={g2.get('detail', '')[:300]}",
        )

    guarded("A09~A10", full_run_guard)

    # ── A3: 입장 범위 (슬라이스 밖 새 테스트는 세지도 검사하지도 않음) ──
    def a3() -> None:
        repo, head = variant(noisy_base, base_dir / "n_A", "A")
        ra, ga = run_gates(repo, tests_n, "A")
        det = ga.get("detail", "")
        evs = [e for e in last_events(repo) if e.get("slice") == "A"]
        case(
            "A11 --slice A: 슬라이스 밖 새 테스트(ID · 근거 없음: test_c1 · test_o1 · test_top · test_e1)가 있어도 입장 통과, 새 테스트 2개만 센다",
            ra.returncode == 0 and ga.get("passed") is True and "새 테스트 2개" in det,
            f"rc={ra.returncode} detail={det[-500:]}",
        )
        case(
            "A12 gate_run 의 g6_new_tests 도 범위 안 개수(2)",
            bool(evs) and evs[-1].get("g6_new_tests") == 2,
            f"events={[e.get('g6_new_tests') for e in evs]}",
        )

        repo_d, _ = variant(noisy_base, base_dir / "n_D", "D")
        rd, gd = run_gates(repo_d, tests_n, "D")
        det_d = gd.get("detail", "")
        case(
            "A13 nodeid 범위(`파일::TestK`): 그 클래스 아래 새 테스트 2개만 대상 — TestOther · 최상위 test_top 은 세지 않고 통과",
            rd.returncode == 0 and gd.get("passed") is True and "새 테스트 2개" in det_d,
            f"rc={rd.returncode} detail={det_d[-500:]}",
        )

        repo_e, _ = variant(noisy_base, base_dir / "n_E", "E")
        re_, ge = run_gates(repo_e, tests_n, "E")
        det_e = ge.get("detail", "")
        case(
            "A14 [가드] 범위 안 새 테스트에 ID · 근거가 없으면 G6 입장 실패 — test_e1 이 위반으로 나온다",
            re_.returncode == 1 and ge.get("passed") is False and "test_e1" in det_e,
            f"rc={re_.returncode} detail={det_e[-400:]}",
        )
        case(
            "A15 슬라이스 E 의 위반 목록에 다른 슬라이스 테스트(test_c1 · test_o1 · test_top)는 나오지 않는다",
            "test_e1" in det_e and not any(x in det_e for x in ("test_c1", "test_o1", "test_top")),
            f"detail={det_e[-500:]}",
        )

    guarded("A11~A15", a3)

    # ── A3: GT 도 같은 범위 (추적성 게이트를 가진 저장소) ──
    def a3_gt() -> None:
        repo, head = variant(noisy_base, base_dir / "n_GT", "A")
        gp = repo / "config" / "gates.toml"
        gp.write_text(
            GATES_TOML + '\n[[gate]]\nid = "GT"\nname = "추적성"\nkind = "traceability"\n', encoding="utf-8", newline="\n"
        )
        commit_all(repo, "gt")
        r, g = run_gates(repo, tests_n, "A", "--admission-base", pre_n, only="GT")
        evs = [e for e in last_events(repo) if e.get("slice") == "A"]
        det = g.get("detail", "")
        case(
            "A16 GT(--slice A): 새 테스트 입장도 슬라이스 범위 안만 — 슬라이스 밖 test_c1 · test_o1 등은 세지 않고, gt_new_tests=2",
            bool(evs) and evs[-1].get("gt_new_tests") == 2 and not any(x in det for x in ("test_c1", "test_o1", "test_e1")),
            f"rc={r.returncode} gt_new_tests={[e.get('gt_new_tests') for e in evs]} detail={det[-900:]}",
        )

    guarded("A16", a3_gt)

    # ── A4: 입장 기준 경고 ──
    def a4() -> None:
        repo, cfg_sha = variant(clean_base, base_dir / "c_A4", "A")
        # 테스트가 이미 기준에 들어 있는 명시 기준 (테스트 커밋 자체)
        r1, g1 = run_gates(repo, cfg_sha, "A", "--admission-base", tests_c)
        det1 = g1.get("detail", "")
        case(
            "A17 명시 입장 기준이 테스트 커밋 뒤(새 테스트 0개 · 파일은 기준에 이미 있음) → G6 실패, `입장 기준` · 기준 앞 10자 · 확인 명령",
            r1.returncode == 1 and g1.get("passed") is False
            and "입장 기준" in det1 and tests_c[:10] in det1
            and "git merge-base --is-ancestor" in det1,
            f"rc={r1.returncode} detail={det1[-500:]}",
        )
        # 선행 태그 · lock_parent 같은 명시 아님: 통과 + 경고 줄
        r2, g2 = run_gates(repo, cfg_sha, "A")  # --base = 설정 커밋 → 잠금 부모 = 테스트 커밋
        det2 = g2.get("detail", "")
        case(
            "A18 명시가 아닌 기준(lock_parent)에서 같은 상황이면 통과를 바꾸지 않고 G6 상세에 `경고: 입장 기준` 줄",
            r2.returncode == 0 and g2.get("passed") is True and "경고: 입장 기준" in det2,
            f"rc={r2.returncode} detail={det2[-500:]}",
        )
        r3, g3 = run_gates(repo, tests_c, "A")  # 진짜 새 테스트: 잠금 부모 = 테스트 이전 커밋
        det3 = g3.get("detail", "")
        case(
            "A19 [가드] 새 테스트가 실제로 있으면(기준 = 테스트 이전 커밋) 통과하고 입장 기준 경고도 실패도 없다",
            r3.returncode == 0 and g3.get("passed") is True and "경고: 입장 기준" not in det3 and "이미" not in det3,
            f"rc={r3.returncode} detail={det3[-400:]}",
        )
        r4, g4 = run_gates(repo, cfg_sha, "A", "--admission-base", pre_c)
        case(
            "A20 [가드] 명시 기준이 테스트 이전 커밋이면 통과",
            r4.returncode == 0 and g4.get("passed") is True,
            f"rc={r4.returncode} detail={g4.get('detail', '')[-300:]}",
        )
        # slices.toml admission_base 명시도 같은 취급
        sl_path = repo / "config" / "slices.toml"
        sl_path.write_text(
            sl_path.read_text(encoding="utf-8").replace(
                'tests = ["tests/unit/test_a.py"]\n\n[slice.B]', f'tests = ["tests/unit/test_a.py"]\nadmission_base = "{tests_c}"\n\n[slice.B]', 1
            ),
            encoding="utf-8",
            newline="\n",
        )
        r5, g5 = run_gates(repo, cfg_sha, "A")
        det5 = g5.get("detail", "")
        case(
            "A21 slices.toml admission_base 명시도 명시 기준 — 이미 테스트가 들어 있으면 G6 실패(`입장 기준`)",
            "admission_base" in sl_path.read_text(encoding="utf-8") and r5.returncode == 1 and "입장 기준" in det5,
            f"rc={r5.returncode} detail={det5[-400:]}",
        )

    guarded("A17~A21", a4)

    # ── A5: 테스트별 변이 보고서 재사용 ──
    def a5() -> None:
        repo, cfg_sha = variant(clean_base, base_dir / "c_A5", "A")
        pt_log = base_dir / "a5_pt.log"
        pt_log.unlink(missing_ok=True)
        env = {"FAKE_PT_LOG": str(pt_log)}
        r1, g1 = run_gates(repo, tests_c, "A", env=env)
        files1 = cache_files(repo)
        case(
            "A22 첫 실행: 테스트별 실행 1회 · <git 공용 폴더>/harness-cache/g6/<키>.json 1개 저장 · 재사용 표시 없음",
            r1.returncode == 0 and count_lines(pt_log) == 1 and len(files1) == 1
            and "테스트별 변이 재사용" not in g1.get("detail", ""),
            f"rc={r1.returncode} calls={count_lines(pt_log)} cache={[f.name for f in files1]} detail={g1.get('detail', '')[-300:]}",
        )
        key = files1[0].stem if files1 else ""
        r2, g2 = run_gates(repo, tests_c, "A", env=env)
        det2 = g2.get("detail", "")
        evs = last_events(repo)
        case(
            "A23 같은 입력 두 번째 실행: 테스트별 실행기를 부르지 않고(호출 1회 그대로) `테스트별 변이 재사용: <키 앞 12자>`",
            r2.returncode == 0 and count_lines(pt_log) == 1 and bool(key)
            and f"테스트별 변이 재사용: {key[:12]}" in det2,
            f"rc={r2.returncode} calls={count_lines(pt_log)} key={key[:12]} detail={det2[-400:]}",
        )
        case(
            "A24 gate_run 의 g6_reuse = 키, 첫 실행 기록에는 재사용 키 없음",
            len(evs) >= 2 and evs[-1].get("g6_reuse") == key and key != "" and not evs[0].get("g6_reuse"),
            f"g6_reuse={[e.get('g6_reuse') for e in evs]} key={key}",
        )
        case(
            "A25 [가드] 재사용해도 입장 판정은 매번 다시 한다 — G6 상세에 `[새 테스트 입장(G6)]` · `통과`",
            "[새 테스트 입장(G6)]" in det2 and "통과" in det2.split("[새 테스트 입장(G6)]", 1)[-1],
            det2[-300:],
        )
        r3, g3 = run_gates(repo, tests_c, "A", "--no-g6-cache", env=env)
        case(
            "A26 `--no-g6-cache`: 재사용하지 않고 테스트별 실행을 다시 한다(호출 2회)",
            r3.returncode == 0 and count_lines(pt_log) == 2 and "테스트별 변이 재사용" not in g3.get("detail", ""),
            f"rc={r3.returncode} calls={count_lines(pt_log)} err={r3.stderr[-200:]} detail={g3.get('detail', '')[-300:]}",
        )

        # 테스트 파일 · 대상 소스 내용이 바뀌면 키가 바뀌어 재사용하지 않는다
        for label, rel, extra_line in (("테스트 파일", f"{T}/test_a.py", "# 바꿈\n"), ("슬라이스 대상 소스", "src/demo/a.py", "# 바꿈\n")):
            rp, _ = variant(clean_base, base_dir / f"c_A5_{label[:2]}", "A")
            lg = base_dir / f"a5_{label[:2]}.log"
            lg.unlink(missing_ok=True)
            e2 = {"FAKE_PT_LOG": str(lg)}
            run_gates(rp, tests_c, "A", env=e2)
            put(rp, rel, (rp / rel).read_text(encoding="utf-8") + extra_line)
            commit_all(rp, "change")
            rr, gg = run_gates(rp, tests_c, "A", env=e2)
            case(
                f"A27 {label} 내용이 커밋으로 바뀌면 재사용하지 않고 다시 실행(호출 2회) · 저장은 새 키",
                rr.returncode == 0 and count_lines(lg) == 2 and "테스트별 변이 재사용" not in gg.get("detail", "")
                and len(cache_files(rp)) == 2,
                f"rc={rr.returncode} calls={count_lines(lg)} cache={len(cache_files(rp))} detail={gg.get('detail', '')[-200:]}",
            )

        # 키 대상 파일에 커밋 안 된 변경(추적 파일)이 있으면 저장도 재사용도 하지 않는다
        rd, _ = variant(clean_base, base_dir / "c_A5_dirty", "A")
        lgd = base_dir / "a5_dirty.log"
        lgd.unlink(missing_ok=True)
        ed = {"FAKE_PT_LOG": str(lgd)}
        put(rd, "src/demo/a.py", (rd / "src/demo/a.py").read_text(encoding="utf-8") + "# 커밋 안 함\n")
        d1, _ = run_gates(rd, tests_c, "A", env=ed)
        d2, gd2 = run_gates(rd, tests_c, "A", env=ed)
        case(
            "A28 [가드] 키 대상 추적 파일(src/demo/a.py)에 커밋 안 된 변경이 있으면 저장 · 재사용 없음 — 두 번 모두 실행(호출 2회) · 캐시 파일 0개",
            count_lines(lgd) == 2 and cache_files(rd) == [] and "테스트별 변이 재사용" not in gd2.get("detail", ""),
            f"calls={count_lines(lgd)} cache={[f.name for f in cache_files(rd)]} detail={gd2.get('detail', '')[-200:]}",
        )

        # 도구 실행 실패는 저장하지 않는다
        rf, _ = variant(clean_base, base_dir / "c_A5_fail", "A")
        lgf = base_dir / "a5_fail.log"
        lgf.unlink(missing_ok=True)
        f1, gf1 = run_gates(rf, tests_c, "A", env={"FAKE_PT_LOG": str(lgf), "FAKE_PT_FAIL": "1"})
        failed_cache = cache_files(rf)
        f2, gf2 = run_gates(rf, tests_c, "A", env={"FAKE_PT_LOG": str(lgf)})
        case(
            "A29 테스트별 도구 실행 실패(exit 3)는 G6 실패 · 아무것도 저장하지 않고, 다음 정상 실행은 재사용 없이 실제로 실행한다",
            f1.returncode == 1 and failed_cache == [] and f2.returncode == 0 and count_lines(lgf) == 2
            and "테스트별 변이 재사용" not in gf2.get("detail", "") and len(cache_files(rf)) == 1,
            f"fail_rc={f1.returncode} cache_after_fail={[f.name for f in failed_cache]} rc2={f2.returncode} calls={count_lines(lgf)}",
        )

    guarded("A22~A29", a5)

    # ── A6 종단: 수집 오류 변이는 G6 에 경고 줄을 남기고 어느 테스트의 입장 근거도 되지 않는다 ──
    def a6_e2e() -> None:
        repo, cfg_sha = variant(clean_base, base_dir / "c_A6", "A")
        spec = _pt_spec(noisy=False)
        t_a1 = f"{T}/test_a.py::test_a1"
        spec["tests"][t_a1]["detected"] = []
        spec["mutants"]["m_0"] = {"status": "detected", "killed_by": [], "collection_error": [t_a1]}
        spec_path = base_dir / "a6_spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        r, g = run_gates(repo, tests_c, "A", env={"FAKE_PT_SPEC": str(spec_path)})
        det = g.get("detail", "")
        case(
            "A30 collection_error 변이: G6 상세에 `경고: 테스트 모듈이 불러오는 시점에 구현을 부름 — <테스트 파일> (변이 <id>)`",
            "경고: 테스트 모듈이 불러오는 시점에 구현을 부름" in det and "tests/unit/test_a.py" in det and "m_0" in det,
            f"rc={r.returncode} detail={det[-500:]}",
        )
        case(
            "A31 [가드] collection_error 로 잡힌 변이는 어느 테스트의 입장 근거도 되지 않는다 — test_a1 은 근거 없음으로 G6 실패",
            r.returncode == 1 and g.get("passed") is False and "test_a1" in det,
            f"rc={r.returncode} detail={det[-400:]}",
        )

    guarded("A30~A31", a6_e2e)


    # ── R5-1 · R5-2: 재사용 키 = 판정 대상 전체 트리 · 캐시 오류는 캐시 끔 (WO-H214 r5 추가 계약) ──
    def r5_cache() -> None:
        def reuse_in(g: dict) -> bool:
            return "테스트별 변이 재사용:" in g.get("detail", "")

        def two_runs(repo: Path, tag: str, sl: str | None, mutate, *extra: str):
            """첫 실행(저장) → 커밋으로 mutate → 두 번째 실행. (r1, g1, files1, r2, g2, calls, evs)"""
            lg = base_dir / f"r5_{tag}.log"
            lg.unlink(missing_ok=True)
            env = {"FAKE_PT_LOG": str(lg)}
            r1, g1 = run_gates(repo, tests_c, sl, *extra, env=env)
            files1 = cache_files(repo)
            mutate(repo)
            r2, g2 = run_gates(repo, tests_c, sl, *extra, env=env)
            return r1, g1, files1, r2, g2, count_lines(lg), last_events(repo)

        def show(r1, g1, files1, r2, g2, calls, evs) -> str:
            return (
                f"rc1={r1.returncode} cache1={len(files1)} rc2={r2.returncode} calls={calls} "
                f"reuse_ev={[e.get('g6_reuse') for e in evs]} detail2={g2.get('detail', '')[-250:]} err2={r2.stderr[-150:]}"
            )

        def no_reuse_ok(res) -> bool:
            r1, g1, files1, r2, g2, calls, evs = res
            return (
                r1.returncode == 0 and len(files1) == 1 and r2.returncode == 0 and calls == 2
                and not reuse_in(g2) and not (evs and evs[-1].get("g6_reuse"))
            )

        # (a) --slice 없이 --admission-base 만: 키에 판정 대상 소스가 들어가야 한다
        def make_noslice(name: str) -> Path:
            rp = base_dir / name
            shutil.copytree(clean_base, rp)
            put(rp, "src/demo/c.py", "def f(x):\n    return x\n")
            sp = '["src/demo/a.py", "src/demo/b.py", "src/demo/c.py", "src/demo/d.py", "src/demo/e.py"]'
            put(rp, "pyproject.toml", f'[project]\nname = "demo"\n\n[tool.mutmut]\nsource_paths = {sp}\ndebug = true\n')
            commit_all(rp, "cfg-noslice")
            return rp

        rp = make_noslice("c_R5_noslice")
        res = two_runs(
            rp, "a", None,
            lambda r: (put(r, "src/demo/a.py", "def f(x):\n    return x + 0\n"), commit_all(r, "src change")),
            "--admission-base", pre_c,
        )
        case(
            "A50 (R5-1) --slice 없이 --admission-base: 변이 대상 소스를 커밋으로 고치면 재사용하지 않고 다시 실행(호출 2회 · 재사용 표시 · g6_reuse 없음)",
            no_reuse_ok(res), show(*res),
        )

        # (b) 슬라이스 파일이 import 하는 슬라이스 밖 모듈
        rb, _ = variant(clean_base, base_dir / "c_R5_dep", "A")
        put(rb, "src/demo/helper.py", "def h(x):\n    return x\n")
        put(rb, "src/demo/a.py", "from demo.helper import h\n\n\ndef f(x):\n    return h(x)\n")
        commit_all(rb, "helper")
        res = two_runs(
            rb, "b", "A",
            lambda r: (put(r, "src/demo/helper.py", "def h(x):\n    return x + 0\n"), commit_all(r, "helper change")),
        )
        case(
            "A51 (R5-1) 슬라이스 밖 모듈(슬라이스 파일이 import)을 커밋으로 고치면 재사용하지 않는다",
            no_reuse_ok(res), show(*res),
        )

        # (c) conftest.py (tests/ 아래 · 저장소 루트)
        for label, rel in (("tests/conftest.py", "tests/conftest.py"), ("루트 conftest.py", "conftest.py")):
            rc_, _ = variant(clean_base, base_dir / f"c_R5_cf_{label[0]}", "A")
            res = two_runs(
                rc_, f"c{label[0]}", "A",
                lambda r, rel=rel: (put(r, rel, "K = 1\n\n\ndef k():\n    return K\n"), commit_all(r, "conftest")),
            )
            case(f"A52{'a' if rel.startswith('tests') else 'b'} (R5-1) {label} 를 커밋으로 더하면 재사용하지 않는다", no_reuse_ok(res), show(*res))

        # (d) [가드] 원장 위치 reports/ 아래 변경은 키에 들어가지 않는다 → 재사용
        rd, _ = variant(clean_base, base_dir / "c_R5_ledger", "A")

        def _ledger(r: Path) -> None:
            put(r, "reports/ledger_note.txt", "원장 기록\n")
            git(r, "add", "-f", "reports/ledger_note.txt")
            git(r, "commit", "-qm", "ledger")

        res = two_runs(rd, "d", "A", _ledger)
        r1, g1, files1, r2, g2, calls, evs = res
        case(
            "A53 [가드] 커밋된 reports/ 아래 변경만 있으면 키가 같아 재사용한다(호출 1회 · `테스트별 변이 재사용:` · g6_reuse = 키)",
            r1.returncode == 0 and len(files1) == 1 and r2.returncode == 0 and calls == 1 and reuse_in(g2)
            and bool(evs) and evs[-1].get("g6_reuse") == files1[0].stem,
            show(*res),
        )

        # (e) [가드] 무시되지 않은 미추적 파일이 있으면 저장도 재사용도 없다
        re_, _ = variant(clean_base, base_dir / "c_R5_untracked", "A")
        lge = base_dir / "r5_e.log"
        lge.unlink(missing_ok=True)
        put(re_, "scratch_notes.txt", "미추적\n")
        ee = {"FAKE_PT_LOG": str(lge)}
        e1, _ = run_gates(re_, tests_c, "A", env=ee)
        e2, ge2 = run_gates(re_, tests_c, "A", env=ee)
        case(
            "A54 [가드] 무시되지 않은 미추적 파일이 있으면 저장 · 재사용 없음 — 두 번 모두 실행(호출 2회) · 캐시 파일 0개",
            count_lines(lge) == 2 and cache_files(re_) == [] and not reuse_in(ge2),
            f"calls={count_lines(lge)} cache={[f.name for f in cache_files(re_)]} detail={ge2.get('detail', '')[-200:]}",
        )

        # R5-2: 저장소 쓰기 불가 (g6 자리에 파일)
        rw, _ = variant(clean_base, base_dir / "c_R5_nowrite", "A")
        hc = common_dir(rw) / "harness-cache"
        hc.mkdir(parents=True, exist_ok=True)
        (hc / "g6").write_text("폴더가 아니라 파일\n", encoding="utf-8")
        lgw = base_dir / "r5_w.log"
        lgw.unlink(missing_ok=True)
        w1, gw1 = run_gates(rw, tests_c, "A", env={"FAKE_PT_LOG": str(lgw)})
        case(
            "A55 (R5-2) 캐시 저장소를 쓸 수 없어도(g6 자리가 파일) G6 는 정상 결과(종료 0 · 트레이스백 없음) · 상세에 `테스트별 변이 재사용 안 함`",
            w1.returncode == 0 and gw1.get("passed") is True and "Traceback" not in w1.stderr
            and "테스트별 변이 재사용 안 함" in gw1.get("detail", ""),
            f"rc={w1.returncode} passed={gw1.get('passed')} err={w1.stderr[-300:]} detail={gw1.get('detail', '')[-250:]}",
        )

        # R5-2: 깨진 JSON
        rj, _ = variant(clean_base, base_dir / "c_R5_corrupt", "A")
        lgj = base_dir / "r5_j.log"
        lgj.unlink(missing_ok=True)
        ej = {"FAKE_PT_LOG": str(lgj)}
        j1, _ = run_gates(rj, tests_c, "A", env=ej)
        fj = cache_files(rj)
        for f in fj:
            f.write_text("{깨진 json", encoding="utf-8")
        j2, gj2 = run_gates(rj, tests_c, "A", env=ej)
        case(
            "A56 (R5-2) 저장된 캐시 JSON 이 깨져 있으면 캐시 끔: G6 정상 결과(종료 0 · 트레이스백 없음) · 다시 실행(호출 2회) · 상세에 `테스트별 변이 재사용 안 함` · 재사용 표시 없음",
            j1.returncode == 0 and len(fj) == 1 and j2.returncode == 0 and "Traceback" not in j2.stderr
            and count_lines(lgj) == 2 and "테스트별 변이 재사용 안 함" in gj2.get("detail", "")
            and "테스트별 변이 재사용:" not in gj2.get("detail", ""),
            f"rc1={j1.returncode} rc2={j2.returncode} calls={count_lines(lgj)} err={j2.stderr[-200:]} detail={gj2.get('detail', '')[-250:]}",
        )

        # ── R6-6: 재사용 검증 (WO-H214 r6 추가 계약) ──
        def r6_reuse() -> None:
            def tamper(repo: Path, fn) -> None:
                for f in cache_files(repo):
                    doc = json.loads(f.read_text(encoding="utf-8"))
                    fn(doc["raw"])
                    f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

            def mismatch_ok(res) -> bool:
                r1, g1, files1, r2, g2, calls, evs = res
                det = g2.get("detail", "")
                return (
                    no_reuse_ok(res) and "테스트별 변이 재사용 안 함" in det and "변이 결과 불일치" in det
                )

            def tampered(tag: str, fn):
                rp_, _ = variant(clean_base, base_dir / f"c_R6_{tag}", "A")
                return two_runs(rp_, f"r6{tag}", "A", lambda r: tamper(r, fn))

            # (a) 저장된 원자료가 본 변이 실행 결과와 다르면 재사용하지 않는다
            def drop_mutant(raw: dict) -> None:
                raw["mutants"].pop("m_0", None)

            res = tampered("drop", drop_mutant)
            case(
                "A70 (R6-6a) 저장된 원자료에서 변이 ID 하나(m_0)가 빠지면 재사용하지 않고 테스트별 실행을 다시 한다(호출 2회) · `테스트별 변이 재사용 안 함` · `변이 결과 불일치`",
                mismatch_ok(res), show(*res),
            )

            def flip_survived(raw: dict) -> None:
                # 본 실행은 m_1 을 잡았다(detected)고 하는데 저장 원자료는 아무 테스트도 못 잡은 것으로 적혀 있다
                raw["mutants"]["m_1"] = {"status": "survived", "killed_by": []}
                for tinfo in raw["tests"].values():
                    tinfo["detected"] = [m for m in tinfo.get("detected", []) if m != "m_1"]

            res = tampered("flip", flip_survived)
            case(
                "A71 (R6-6a) 저장된 원자료에서 본 실행이 잡은 변이(m_1)가 안 잡힌 것으로 바뀌면(어느 테스트에도 안 잡힘) 재사용하지 않는다 · `변이 결과 불일치`",
                mismatch_ok(res), show(*res),
            )

            res = tampered("empty", lambda raw: (raw.__setitem__("tests", {}), raw.__setitem__("mutants", {})))
            case(
                "A72 (R6-6a) 저장된 원자료가 비어 있으면(tests · mutants 모두 빈 객체) 재사용하지 않는다 · `변이 결과 불일치`",
                mismatch_ok(res), show(*res),
            )

            # 본 변이 실행 결과가 같은 트리에서 달라지면(가짜 mutmut 이 m_0 을 살아남은 것으로 씀) 저장 원자료와 어긋난다
            rs_, _ = variant(clean_base, base_dir / "c_R6_survive", "A")
            lgs = base_dir / "r6_survive.log"
            lgs.unlink(missing_ok=True)
            s1, gs1 = run_gates(rs_, tests_c, "A", env={"FAKE_PT_LOG": str(lgs)})
            fs1 = cache_files(rs_)
            s2, gs2 = run_gates(rs_, tests_c, "A", env={"FAKE_PT_LOG": str(lgs), "FAKE_MUT_SURVIVE": "m_0"})
            ds2 = gs2.get("detail", "")
            case(
                "A73 (R6-6a) 같은 트리 · 같은 키인데 본 변이 실행이 m_0 을 살아남은 것으로 보고하면 재사용하지 않는다(호출 2회) · `변이 결과 불일치`",
                s1.returncode == 0 and len(fs1) == 1 and s2.returncode == 0 and count_lines(lgs) == 2
                and "테스트별 변이 재사용:" not in ds2 and "테스트별 변이 재사용 안 함" in ds2 and "변이 결과 불일치" in ds2,
                f"rc1={s1.returncode} rc2={s2.returncode} calls={count_lines(lgs)} detail={ds2[-300:]}",
            )

            rg_, _ = variant(clean_base, base_dir / "c_R6_guard", "A")
            res = two_runs(rg_, "r6guard", "A", lambda r: None)
            r1, g1, files1, r2, g2, calls, evs = res
            case(
                "A74 [가드] (R6-6a) 원자료 조작 · 본 실행 변화가 없으면 재사용한다(호출 1회 · `테스트별 변이 재사용:` · 불일치 문구 없음)",
                r1.returncode == 0 and len(files1) == 1 and r2.returncode == 0 and calls == 1 and reuse_in(g2)
                and "변이 결과 불일치" not in g2.get("detail", ""),
                show(*res),
            )

            # (b) 깨끗함 판정: 보이지 않는 입력이 있으면 저장 · 재사용 없음
            def refused_ok(repo: Path, res) -> bool:
                r1, g1, files1, r2, g2, calls, evs = res
                return (
                    r1.returncode == 0 and r2.returncode == 0 and calls == 2 and files1 == [] and cache_files(repo) == []
                    and not reuse_in(g2) and not (evs and evs[-1].get("g6_reuse"))
                )

            # (1) git 무시된 소스 확장자 파일 (src/ 아래, 어댑터 캐시 폴더 · reports/ 밖)
            ri, _ = variant(clean_base, base_dir / "c_R6_ignored", "A")
            put(ri, ".gitignore", (ri / ".gitignore").read_text(encoding="utf-8") + "src/demo/_gen.py\n")
            commit_all(ri, "ignore gen")
            put(ri, "src/demo/_gen.py", "GEN = 1\n")
            res = two_runs(ri, "r6ign", "A", lambda r: None)
            st = git(ri, "status", "--porcelain", "--ignored")
            case(
                "A75 (R6-6b) git 이 무시하는 소스 파일(src/demo/_gen.py)이 있으면 저장도 재사용도 없다 — 두 번 모두 실행(호출 2회) · 캐시 파일 0개",
                refused_ok(ri, res), show(*res) + f" status={st[-120:]}",
            )

            # (2) assume-unchanged 로 가린 추적 파일 변경
            # (3) skip-worktree 로 가린 추적 파일 변경
            for cid, label, flag in (
                ("A76", "assume-unchanged", "--assume-unchanged"),
                ("A77", "skip-worktree", "--skip-worktree"),
            ):
                rh, _ = variant(clean_base, base_dir / f"c_R6_{label}", "A")
                put(rh, "src/demo/a.py", (rh / "src/demo/a.py").read_text(encoding="utf-8") + "# 숨긴 변경\n")
                git(rh, "update-index", flag, "src/demo/a.py")
                visible = git(rh, "status", "--porcelain", "--untracked-files=no")
                res = two_runs(rh, f"r6{label[:3]}", "A", lambda r: None)
                case(
                    f"{cid} (R6-6b) `git update-index {flag}` 로 가린 추적 파일(src/demo/a.py) 변경이 있으면 저장도 재사용도 없다 — 두 번 모두 실행(호출 2회) · 캐시 파일 0개",
                    visible == "" and refused_ok(rh, res), show(*res) + f" visible_status={visible!r}",
                )

            # (4) [가드] 어댑터 캐시 폴더 · reports/ 안의 무시된 파일은 깨끗함을 깨지 않는다
            rk, _ = variant(clean_base, base_dir / "c_R6_cachedirs", "A")
            put(rk, ".pytest_cache/x.py", "X = 1\n")
            put(rk, "src/demo/__pycache__/x.py", "X = 1\n")
            put(rk, "reports/x.py", "X = 1\n")
            res = two_runs(rk, "r6dirs", "A", lambda r: None)
            r1, g1, files1, r2, g2, calls, evs = res
            case(
                "A78 [가드] (R6-6b) 무시된 .pytest_cache/ · __pycache__/ · reports/ 아래의 .py 파일은 깨끗함을 깨지 않는다 — 재사용(호출 1회 · 캐시 1개)",
                r1.returncode == 0 and len(files1) == 1 and r2.returncode == 0 and calls == 1 and reuse_in(g2),
                show(*res),
            )

            # 계약 모호: mutants/ 는 cache_ignore_names 에 없지만 실제 변이 도구가 전체 실행 때 저장소 루트에 만든다
            rm_, _ = variant(clean_base, base_dir / "c_R6_mutants", "A")
            put(rm_, "mutants/x.py", "X = 1\n")
            res = two_runs(rm_, "r6mut", "A", lambda r: None)
            r1, g1, files1, r2, g2, calls, evs = res
            case(
                "A79 [가드·계약 모호] (R6-6b) 무시된 mutants/ 아래의 .py 파일(변이 도구 산출물)도 깨끗함을 깨지 않는다 — 재사용(호출 1회)",
                r1.returncode == 0 and len(files1) == 1 and r2.returncode == 0 and calls == 1 and reuse_in(g2),
                show(*res),
            )

        guarded("A70~A79", r6_reuse)

        # ── R7-2: 재사용 대조의 "잡힘" = classify_exit_code == detected (WO-H214 r7) ──
        def r7_codes() -> None:
            def flip_m1(repo: Path) -> None:
                for f in cache_files(repo):
                    doc = json.loads(f.read_text(encoding="utf-8"))
                    raw = doc["raw"]
                    raw["mutants"]["m_1"] = {"status": "survived", "killed_by": []}
                    for tinfo in raw["tests"].values():
                        tinfo["detected"] = [m for m in tinfo.get("detected", []) if m != "m_1"]
                    f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

            def coded(tag: str, code: int):
                rp_, _ = variant(clean_base, base_dir / f"c_R7_{tag}", "A")
                lg = base_dir / f"r7_{tag}.log"
                lg.unlink(missing_ok=True)
                c1, g1 = run_gates(rp_, tests_c, "A", env={"FAKE_PT_LOG": str(lg)})
                f1 = cache_files(rp_)
                flip_m1(rp_)
                c2, g2 = run_gates(rp_, tests_c, "A", env={"FAKE_PT_LOG": str(lg), "FAKE_MUT_CODE": f"m_1={code}"})
                return c1, f1, c2, g2, count_lines(lg)

            for cid, tag, code, want_reuse, label in (
                ("A80", "c35", 35, True, "35(suspicious)"),
                ("A81", "c77", 77, True, "모르는 코드 77"),
                ("A82", "c3", 3, False, "3(잡힘)"),
            ):
                c1, f1, c2, g2, calls = coded(tag, code)
                det = g2.get("detail", "")
                if want_reuse:
                    # 조작으로 m_1 을 못 잡게 했으니 입장은 실패할 수 있다 — 재사용 여부만 본다
                    good = (c1.returncode == 0 and len(f1) == 1 and calls == 1
                            and "테스트별 변이 재사용:" in det and "변이 결과 불일치" not in det)
                    name = (f"{cid} (R7-2) 본 실행이 m_1 을 {label} 로 보고하고 저장 원자료도 m_1 을 못 잡은 것으로 적혀 있으면 "
                            "일치 → 재사용(호출 1회 · 불일치 문구 없음, 입장 결과는 보지 않음)")
                else:
                    good = (c1.returncode == 0 and len(f1) == 1 and c2.returncode == 0 and calls == 2
                            and "변이 결과 불일치" in det)
                    name = (f"{cid} [가드] (R7-2) 본 실행이 m_1 을 {label} 로 보고하는데 저장 원자료는 못 잡은 것 → "
                            "불일치 → 다시 실행(호출 2회)")
                case(name, good, f"rc1={c1.returncode} rc2={c2.returncode} calls={calls} detail={det[-250:]}")

        guarded("A80~A82", r7_codes)

    guarded("A50~A56", r5_cache)


# ───────────────────────── A6 단위 (per_test_mutmut) ─────────────────────────


def run_unit_cases(base_dir: Path, case, guarded) -> None:
    try:
        from adapters.python import per_test_mutmut as ptm
    except Exception as exc:  # noqa: BLE001
        for cid in ("A32", "A33", "A34", "A35", "A36", "A37", "A38", "A39"):
            case(f"{cid} per_test_mutmut 불러오기", False, f"{type(exc).__name__}: {exc}")
        return

    def collect(name: str, runner=None, **kw):
        mdir = make_mutants_dir(base_dir, name)
        return ptm.collect_per_test_from_mutants_dir(mdir, pair_runner=runner, **kw)

    def a6_pair_collection_error() -> None:
        err = ""
        res: dict = {}
        try:
            res = collect("u32", lambda sn, ck, t: (35, 0.01) if t == T1 else (0, 0.02))
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        m = res.get("mutants", {}).get(MK, {})
        case(
            "A32 개별 실행에서 한 테스트가 suspicious(35): RuntimeError 없이 status=detected · killed_by=[] · collection_error=[그 테스트]",
            not err and m.get("status") == "detected" and m.get("killed_by") == [] and m.get("collection_error") == [T1],
            f"err={err} mutant={m}",
        )
        t1 = res.get("tests", {}).get(T1, {})
        t2 = res.get("tests", {}).get(T2, {})
        case(
            "A33 collection_error 테스트는 그 변이의 검출로 세지 않는다 (tests[T1].detected 에 없음, 다른 테스트에도 귀속 안 함)",
            bool(res) and MK not in t1.get("detected", [MK]) and MK not in t2.get("detected", [MK]),
            f"t1={t1} t2={t2}",
        )

    guarded("A32~A33", a6_pair_collection_error)

    def a6_other_test_kills() -> None:
        err = ""
        res: dict = {}
        try:
            res = collect("u34", lambda sn, ck, t: (35, 0.01) if t == T1 else (1, 0.02))
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        m = res.get("mutants", {}).get(MK, {})
        case(
            "A34 같은 변이를 다른 테스트가 실제로 잡으면 그 검출은 그대로 — killed_by=[T2], T1 은 귀속 안 됨",
            not err and m.get("killed_by") == [T2] and MK in res.get("tests", {}).get(T2, {}).get("detected", [])
            and MK not in res.get("tests", {}).get(T1, {}).get("detected", [MK]),
            f"err={err} mutant={m}",
        )

    guarded("A34", a6_other_test_kills)

    def a6_guards() -> None:
        interrupted = False
        try:
            collect("u35", lambda sn, ck, t: (2, 0.01))
        except RuntimeError:
            interrupted = True
        case("A35 [가드] interrupted(2) 는 지금처럼 RuntimeError 로 실패", interrupted, "")
        no_repro = False
        msg = ""
        try:
            collect("u36", lambda sn, ck, t: (0, 0.01))
        except RuntimeError as exc:
            no_repro = True
            msg = str(exc)
        case(
            "A36 [가드] collection_error 도 없이 개별 재현이 0건이면 `재현되지 않았습니다` RuntimeError 그대로",
            no_repro and "재현되지 않았습니다" in msg,
            msg,
        )

    guarded("A35~A36", a6_guards)

    def a6_focus() -> None:
        err = ""
        res: dict = {}
        try:
            # 입장 단축 모드: T1 이 새 테스트, T2 는 기존. 기존(T2)은 못 잡고(0) 새 테스트(T1)는 수집 오류(35)
            res = collect(
                "u37", lambda sn, ck, t: (35, 0.01) if t == T1 else (0, 0.02), focus_new_tests=[T1]
            )
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        m = res.get("mutants", {}).get(MK, {})
        case(
            "A37 입장 단축 모드(새 테스트가 수집 오류): RuntimeError 없이 collection_error=[새 테스트] · killed_by=[]",
            not err and m.get("killed_by") == [] and m.get("collection_error") == [T1],
            f"err={err} mutant={m}",
        )

    guarded("A37", a6_focus)

    def a6_stream() -> None:
        err = ""
        res: dict = {}
        try:
            mdir = make_mutants_dir(base_dir, "u38")
            res = ptm.collect_per_test_from_mutants_dir(
                mdir,
                _runner_factory=lambda _w: (make_stream_runner(lambda sn, tl: 35 if tl == [T1] else 1), 1.0, 1.0),
            )
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        m = res.get("mutants", {}).get(MK, {})
        case(
            "A38 스트리밍 러너 경로도 같다: T1 이 35 면 collection_error=[T1], T2 의 검출은 killed_by=[T2] 로 남는다",
            not err and m.get("collection_error") == [T1] and m.get("killed_by") == [T2],
            f"err={err} mutant={m}",
        )
        interrupted = False
        try:
            mdir = make_mutants_dir(base_dir, "u38b")
            ptm.collect_per_test_from_mutants_dir(
                mdir, _runner_factory=lambda _w: (make_stream_runner(lambda sn, tl: 2), 1.0, 1.0)
            )
        except RuntimeError:
            interrupted = True
        case("A39 [가드] 스트리밍 경로에서도 interrupted(2) 는 RuntimeError", interrupted, "")

    guarded("A38~A39", a6_stream)


# ───────────────────────── HW-40: G6 증분 캐시 단위/통합 ─────────────────────────


def run_hw40_cases(base_dir: Path, case, guarded) -> None:
    from unittest.mock import patch
    from adapters.python import adapter as py_ad
    import run_gates as rg

    def _make_inc_repo(name: str) -> Path:
        rp = base_dir / name
        rp.mkdir(parents=True, exist_ok=True)
        put(rp, ".gitignore", "mutants/\nreports/\n__pycache__/\n")
        put(rp, "pyproject.toml", '[project]\nname = "demo"\n\n[tool.mutmut]\nsource_paths = ["src/demo"]\npytest_add_cli_args_test_selection = ["tests/test_a.py"]\n')
        put(rp, "src/demo/__init__.py", "")
        put(rp, "src/demo/a.py", "def fa(x):\n    return x + 1\n\ndef fb(x):\n    return x * 2\n")
        put(
            rp,
            "tests/test_a.py",
            "from demo.a import fa, fb\n\n"
            "def _helper(v):\n    return v\n\n"
            "def test_a():\n    assert fa(1) == _helper(2)\n\n"
            "def test_b():\n    assert fb(2) == 4\n",
        )
        git(rp, "init", "-q", "-b", "main")
        git(rp, "config", "user.email", "t@example.invalid")
        git(rp, "config", "user.name", "tester")
        commit_all(rp, "init")
        return rp

    def _seed_mutants(wr: Path, meta_codes: dict[str, int]) -> None:
        md = wr / "mutants"
        (md / "src" / "demo").mkdir(parents=True, exist_ok=True)
        (md / "src" / "demo" / "a.py.meta").write_text(
            json.dumps({"exit_code_by_key": meta_codes, "durations_by_key": {}}),
            encoding="utf-8",
        )
        (md / "mutmut-stats.json").write_text(
            json.dumps({
                "tests_by_mangled_function_name": {
                    "demo.a.x_fa": ["tests/test_a.py::test_a"],
                    "demo.a.x_fb": ["tests/test_a.py::test_b"],
                },
                "duration_by_test": {
                    "tests/test_a.py::test_a": 0.01,
                    "tests/test_a.py::test_b": 0.01,
                },
                "test_file_hashes": {"tests/test_a.py": "stale-hash"},
            }),
            encoding="utf-8",
        )

    def hw40_suite() -> None:
        rp = _make_inc_repo("hw40_repo")
        wr = base_dir / "hw40_work"
        wr.mkdir(parents=True, exist_ok=True)
        for rel in ("pyproject.toml", "src/demo/__init__.py", "src/demo/a.py", "tests/test_a.py"):
            put(wr, rel, (rp / rel).read_text(encoding="utf-8"))
        _seed_mutants(wr, {"demo.a.x_fa__mutmut_1": 1, "demo.a.x_fb__mutmut_1": 1})
        fk_init = {
            "demo.a.x_fa__mutmut_1": {"mutant": "demo.a.x_fa__mutmut_1", "nodeid": "tests/test_a.py::test_a", "base_nodeid": "tests/test_a.py::test_a", "is_new": False, "when": "call"},
            "demo.a.x_fb__mutmut_1": {"mutant": "demo.a.x_fb__mutmut_1", "nodeid": "tests/test_a.py::test_b", "base_nodeid": "tests/test_a.py::test_b", "is_new": True, "when": "call"},
        }
        gate = {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "mutants/mutmut-cicd-stats.json"}
        with patch.object(py_ad, "ROOT", rp):
            e1 = py_ad._check_clean_git_for_inc(rp)
            h1 = py_ad._compute_test_file_ast_hashes(wr, e1)
            k1 = py_ad._compute_inc_src_cfg_key(e1, gate, {})
            py_ad._save_incremental_cache(wr, k1, h1, fk_init)

            # 1) Assertion added to test_b -> selective reset (fa reused, fb reset)
            new_src_add = (
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n\n"
                "def test_b():\n    assert fb(2) == 4\n    assert fb(3) == 6\n"
            )
            put(rp, "tests/test_a.py", new_src_add)
            put(wr, "tests/test_a.py", new_src_add)
            commit_all(rp, "add assertion to test_b")
            e2 = py_ad._check_clean_git_for_inc(rp)
            h2 = py_ad._compute_test_file_ast_hashes(wr, e2)
            k2 = py_ad._compute_inc_src_cfg_key(e2, gate, {})
            ok2, r2, rr2, kept2 = py_ad._restore_incremental_cache(wr, k2, h2)
            meta2 = json.loads((wr / "mutants" / "src" / "demo" / "a.py.meta").read_text(encoding="utf-8"))
            st2 = json.loads((wr / "mutants" / "mutmut-stats.json").read_text(encoding="utf-8"))
            case(
                "H224-40-01 HW-40 assertion 추가 → 선택 초기화 (fa 재사용=1 · fb 재실행=1 · stats 제거 · test_file_hashes 초기화)",
                k1 == k2 and ok2 and r2 == 1 and rr2 == 1
                and meta2["exit_code_by_key"] == {"demo.a.x_fa__mutmut_1": 1, "demo.a.x_fb__mutmut_1": None}
                and "tests/test_a.py::test_b" not in st2["duration_by_test"]
                and "tests/test_a.py::test_a" in st2["duration_by_test"]
                and st2["test_file_hashes"] == {},
                f"k_eq={k1 == k2} ok={ok2} r={r2} rr={rr2} meta={meta2} st={st2}",
            )

            # 2) Assertion removed from test_b -> reset & run_mutation re-runs fb to survivor(0)
            weak_src = (
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n\n"
                "def test_b():\n    fb(2)\n"
            )
            put(rp, "tests/test_a.py", weak_src)
            put(wr, "tests/test_a.py", weak_src)
            commit_all(rp, "remove assertion from test_b")
            e3 = py_ad._check_clean_git_for_inc(rp)
            h3 = py_ad._compute_test_file_ast_hashes(wr, e3)
            k3 = py_ad._compute_inc_src_cfg_key(e3, gate, {})
            ok3, r3, rr3, _ = py_ad._restore_incremental_cache(wr, k3, h3)
            meta3 = json.loads((wr / "mutants" / "src" / "demo" / "a.py.meta").read_text(encoding="utf-8"))
            # Simulate mutmut re-running None entry (fb) as survived (0)
            if meta3["exit_code_by_key"]["demo.a.x_fb__mutmut_1"] is None:
                meta3["exit_code_by_key"]["demo.a.x_fb__mutmut_1"] = 0
            case(
                "H224-40-02 HW-40 assertion 삭제 → fb 초기화 후 재실행 시 survivor(0)",
                ok3 and r3 == 1 and rr3 == 1 and meta3["exit_code_by_key"]["demo.a.x_fb__mutmut_1"] == 0,
                f"ok={ok3} r={r3} rr={rr3} meta={meta3}",
            )

            # 3) Module helper in test_a.py changed -> module_skeleton_hash changes -> ALL tests invalidated
            helper_src = (
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v + 0\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n\n"
                "def test_b():\n    assert fb(2) == 4\n"
            )
            put(rp, "tests/test_a.py", helper_src)
            put(wr, "tests/test_a.py", helper_src)
            commit_all(rp, "change helper in test_a.py")
            e4 = py_ad._check_clean_git_for_inc(rp)
            h4 = py_ad._compute_test_file_ast_hashes(wr, e4)
            k4 = py_ad._compute_inc_src_cfg_key(e4, gate, {})
            ok4, r4, rr4, _ = py_ad._restore_incremental_cache(wr, k4, h4)
            case(
                "H224-40-03 HW-40 테스트 파일 내 helper 변경 → module_skeleton_hash 변경 → 전체 재실행(fail-closed · 재사용 0)",
                (not ok4) and r4 == 0,
                f"ok={ok4} r={r4} rr={rr4}",
            )

            # 4) conftest.py added -> src_cfg_key changes -> cache miss (full rerun)
            put(rp, "tests/conftest.py", "X = 1\n")
            commit_all(rp, "add conftest")
            e5 = py_ad._check_clean_git_for_inc(rp)
            k5 = py_ad._compute_inc_src_cfg_key(e5, gate, {})
            case(
                "H224-40-04 HW-40 conftest.py 변경 → src_cfg_key 변경 → 전체 재실행(캐시 미스)",
                k5 != k1 and not py_ad._restore_incremental_cache(wr, k5, h4)[0],
                f"k1={k1[:12]} k5={k5[:12]}",
            )

            # 5) --no-g6-cache skips restore & save in run_mutation
            mg = {
                "id": "G6",
                "name": "mutation",
                "kind": "mutation",
                "run": ["mutmut", "run"],
                "stats": ["mutmut", "export-cicd-stats"],
                "stats_file": "mutants/stats.json",
                "min_score": 0.8,
                "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
                "per_test_slice": "HW40-NC",
                "_no_g6_cache": True,
            }
            def _fake_run(_cmd, cwd=None):
                target_d = (cwd or py_ad._ACTIVE_MUTATION_WORKDIR or rp) / "mutants"
                target_d.mkdir(parents=True, exist_ok=True)
                (target_d / "stats.json").write_text(
                    json.dumps({"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0}),
                    encoding="utf-8",
                )
                return 0, ""

            with patch.object(rg, "ROOT", rp), patch.object(rg, "ADAPTER", py_ad), patch.object(rg, "run", side_effect=_fake_run), \
                    patch.object(py_ad, "_restore_incremental_cache", side_effect=AssertionError("must skip restore")), \
                    patch.object(py_ad, "_save_incremental_cache", side_effect=AssertionError("must skip save")):
                ok_nc, det_nc = rg.mutation_gate(mg)
            case(
                "H224-40-05 HW-40 --no-g6-cache → 증분 복원·저장 생략 (전체 재실행)",
                ok_nc
                and rg.LAST_G6_INCREMENTAL is None
                and "증분 재사용 안 함: --no-g6-cache 옵션" in det_nc,
                f"ok={ok_nc} inc={rg.LAST_G6_INCREMENTAL} det={det_nc}",
            )

            # 6) G6 summary shows incremental reused/rerun and keeps 6-field LAST_MUTATION
            mg_rep = dict(mg)
            mg_rep.pop("_no_g6_cache", None)
            with patch.object(rg, "ROOT", rp), patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "run_mutation", return_value={
                        "counts": {"total": 5, "killed": 5, "survived": 0, "timeout": 0, "no_tests": 0, "suspicious": 0},
                        "incremental": {"reused": 3, "rerun": 2},
                    }):
                ok_rp, det_rp = rg.mutation_gate(mg_rep)
                lm_rp = dict(rg.LAST_MUTATION or {})
                gr_rp = rg.gate_result(mg_rep, ok_rp, 0.1, det_rp)
            case(
                "H224-40-06 HW-40 보고서에 `증분 재사용 3개 · 재실행 2개` 표시 + LAST_MUTATION 6필드 유지",
                ok_rp
                and "증분 재사용 3개 · 재실행 2개" in det_rp
                and set(lm_rp.keys()) == {"total", "killed", "survived", "timeout", "no_tests", "excluded"}
                and gr_rp.get("incremental") == {"reused": 3, "rerun": 2},
                f"ok={ok_rp} lm={lm_rp} gr_inc={gr_rp.get('incremental')} det={det_rp}",
            )

            # 7) B1 regression: focus_new_tests, admission_base, order_enabled change src_cfg_key
            k_f1 = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "aaa"}, {}, focus_new_tests=["tests/test_a.py::test_a"], order_enabled=True, runtime_identity="rt1")
            k_f2 = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "aaa"}, {}, focus_new_tests=["tests/test_a.py::test_b"], order_enabled=True, runtime_identity="rt1")
            k_b2 = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "bbb"}, {}, focus_new_tests=["tests/test_a.py::test_a"], order_enabled=True, runtime_identity="rt1")
            k_o2 = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "aaa"}, {}, focus_new_tests=["tests/test_a.py::test_a"], order_enabled=False, runtime_identity="rt1")
            k_pp = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "aaa"}, {"PYTHONPATH": "/custom"}, focus_new_tests=["tests/test_a.py::test_a"], order_enabled=True, runtime_identity="rt1")
            k_rt = py_ad._compute_inc_src_cfg_key(e5, {**gate, "_g6_admission_base": "aaa"}, {}, focus_new_tests=["tests/test_a.py::test_a"], order_enabled=True, runtime_identity="rt2")
            case(
                "H224-40-07 [r1 B1·S3] focus/admission_base/order_enabled/PYTHONPATH/runtime 변경 시 src_cfg_key 변경",
                len({k_f1, k_f2, k_b2, k_o2, k_pp, k_rt}) == 6,
                f"uniq={len({k_f1, k_f2, k_b2, k_o2, k_pp, k_rt})}",
            )

            # 8) B2 regression: @pytest.fixture def test_input() body kept in module_skeleton_hash
            rp_fix = _make_inc_repo("hw40_fixture_repo")
            fx1 = (
                "import pytest\nfrom demo.a import fa\n\n"
                "@pytest.fixture\ndef test_input():\n    return 1\n\n"
                "def test_kill(test_input):\n    assert fa(test_input) == 2\n"
            )
            fx2 = fx1.replace("return 1", "return 2")
            put(rp_fix, "tests/test_a.py", fx1)
            commit_all(rp_fix, "fx1")
            with patch.object(py_ad, "ROOT", rp_fix):
                ef1 = py_ad._check_clean_git_for_inc(rp_fix)
                hf1 = py_ad._compute_test_file_ast_hashes(rp_fix, ef1)
                put(rp_fix, "tests/test_a.py", fx2)
                commit_all(rp_fix, "fx2")
                ef2 = py_ad._check_clean_git_for_inc(rp_fix)
                hf2 = py_ad._compute_test_file_ast_hashes(rp_fix, ef2)
                chg_fx = py_ad._compute_changed_or_deleted_tests(hf1, hf2)
            case(
                "H224-40-08 [r1 B2] @pytest.fixture def test_input() 본문 변경 → test_kill 까지 파일 전체 무효화",
                "tests/test_a.py::test_kill" in chg_fx,
                f"changed={chg_fx}",
            )

            # 9) B3 · R6 regression: run exits 0, stats exits 2 (stale stats untouched); also exit 0 without creating stats fails
            mg_b3 = {
                "id": "G6",
                "name": "mutation",
                "kind": "mutation",
                "run": ["mutmut", "run"],
                "stats": ["mutmut", "export-cicd-stats"],
                "stats_file": "mutants/mutmut-cicd-stats.json",
                "min_score": 0.8,
                "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
                "per_test_slice": "HW40-B3",
                "_no_g6_cache": True,
            }
            stats_calls_b3 = 0
            def _fail_stats_run(cmd, cwd=None):
                nonlocal stats_calls_b3
                target_d = (cwd or py_ad._ACTIVE_MUTATION_WORKDIR or rp) / "mutants"
                target_d.mkdir(parents=True, exist_ok=True)
                if "export-cicd-stats" in " ".join(str(x) for x in cmd):
                    stats_calls_b3 += 1
                    return 2, "stats boom"
                (target_d / "mutmut-cicd-stats.json").write_text(
                    json.dumps({"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0}),
                    encoding="utf-8",
                )
                return 0, ""

            with patch.object(py_ad, "ROOT", rp):
                b3_res = py_ad.run_mutation(mg_b3, _fail_stats_run, {})
                b3_nofile_res = py_ad.run_mutation(mg_b3, lambda _c, cwd=None: (0, ""), {})
            b3_err = str(b3_res.get("error") or "")
            b3_nofile_err = str(b3_nofile_res.get("error") or "")
            # Also confirm atomic current.json pointer exists and mutmut-cicd-stats.json is excluded from snapshot
            snap_ptr = py_ad._cache_root(rp) / "g6_inc" / k1 / "current.json"
            snap_dir = py_ad._resolve_active_inc_snapshot(py_ad._cache_root(rp) / "g6_inc" / k1)
            no_cached_stats = snap_dir is not None and not (snap_dir / "mutants" / "mutmut-cicd-stats.json").exists()
            case(
                "H224-40-09 [r1 B3·원자·r3 R6] run=0·stats=2 실패 차단 + stats=0 미생성 실패 + current.json 스냅샷 포인터",
                stats_calls_b3 == 1
                and "변이 통계 명령 실패 (exit 2)" in b3_err
                and "돌연변이 통계 파일 없음" in b3_nofile_err
                and snap_ptr.is_file()
                and no_cached_stats,
                f"calls={stats_calls_b3} res={b3_res} nofile={b3_nofile_res} ptr={snap_ptr.exists()} no_cached_stats={no_cached_stats}",
            )

            # 10) S3 regression: ignored data file (.json, .bin, ext-less) outside cache dirs disables incremental cache
            rp_data = _make_inc_repo("hw40_ign_data")
            put(rp_data, ".gitignore", (rp_data / ".gitignore").read_text(encoding="utf-8") + "tests/fixture_local.json\ntests/raw_blob\ntests/sample.bin\n")
            commit_all(rp_data, "ignore data")
            put(rp_data, "tests/fixture_local.json", '{"v": 1}\n')
            ign_json = py_ad._check_clean_git_for_inc(rp_data)
            (rp_data / "tests/fixture_local.json").unlink()
            put(rp_data, "tests/sample.bin", "bin\n")
            ign_bin = py_ad._check_clean_git_for_inc(rp_data)
            (rp_data / "tests/sample.bin").unlink()
            put(rp_data, "tests/raw_blob", "noext\n")
            ign_noext = py_ad._check_clean_git_for_inc(rp_data)
            case(
                "H224-40-10 [r2 S3] git 무시 데이터(.json/.bin/무확장자) 존재 시 증분 캐시 fail-closed(None)",
                ign_json is None and ign_bin is None and ign_noext is None,
                f"json={ign_json} bin={ign_bin} noext={ign_noext}",
            )

            # 11) B1 r2 regression: editing an old test resets prior is_new=True mutants (keeps is_new=False)
            rp_b1 = _make_inc_repo("hw40_b1_r2")
            wr_b1 = base_dir / "hw40_b1_r2_work"
            wr_b1.mkdir(parents=True, exist_ok=True)
            for rel in ("pyproject.toml", "src/demo/__init__.py", "src/demo/a.py", "tests/test_a.py"):
                put(wr_b1, rel, (rp_b1 / rel).read_text(encoding="utf-8"))
            _seed_mutants(wr_b1, {"demo.a.x_fa__mutmut_1": 1, "demo.a.x_fb__mutmut_1": 1})
            with patch.object(py_ad, "ROOT", rp_b1):
                eb1 = py_ad._check_clean_git_for_inc(rp_b1)
                hb1 = py_ad._compute_test_file_ast_hashes(wr_b1, eb1)
                kb1 = py_ad._compute_inc_src_cfg_key(eb1, gate, {}, focus_new_tests=["tests/test_a.py::test_b"], order_enabled=True, runtime_identity="rt")
                py_ad._save_incremental_cache(wr_b1, kb1, hb1, fk_init)
                old_edit = (
                    "from demo.a import fa, fb\n\n"
                    "def _helper(v):\n    return v\n\n"
                    "def test_a():\n    assert fa(1) == _helper(2)\n    assert fb(2) == 4\n\n"
                    "def test_b():\n    assert fb(2) == 4\n"
                )
                put(rp_b1, "tests/test_a.py", old_edit)
                put(wr_b1, "tests/test_a.py", old_edit)
                commit_all(rp_b1, "old test_a also kills fb")
                eb1_2 = py_ad._check_clean_git_for_inc(rp_b1)
                hb1_2 = py_ad._compute_test_file_ast_hashes(wr_b1, eb1_2)
                ok_b1, r_b1, rr_b1, kept_b1 = py_ad._restore_incremental_cache(
                    wr_b1, kb1, hb1_2, focus_canon={"tests/test_a.py::test_b"}
                )
            case(
                "H224-40-11 [r2 B1] 기존 테스트(test_a) 변경 시 이전 is_new=True(fb) 변이도 재실행으로 초기화",
                ok_b1 and r_b1 == 0 and rr_b1 == 2 and "demo.a.x_fb__mutmut_1" not in kept_b1,
                f"ok={ok_b1} r={r_b1} rr={rr_b1} kept={list(kept_b1.keys())}",
            )

            # 12) B2 r2 regression: fixture alias (@fx, @fx(), @getattr(pytest, 'fixture')) & nested test_* invalidate file
            b2_results = {}
            for tag, hdr, dec in (
                ("alias", "from pytest import fixture as fx\n", "@fx\n"),
                ("alias_call", "from pytest import fixture as fx\n", "@fx()\n"),
                ("getattr", "import pytest\n", "@getattr(pytest, 'fixture')\n"),
            ):
                rp_fx = _make_inc_repo(f"hw40_b2_{tag}")
                src1 = f"{hdr}from demo.a import fa\n\n{dec}def test_input():\n    return 1\n\ndef test_kill(test_input):\n    assert fa(test_input) == 2\n"
                src2 = src1.replace("return 1", "return 2")
                put(rp_fx, "tests/test_a.py", src1)
                commit_all(rp_fx, "s1")
                with patch.object(py_ad, "ROOT", rp_fx):
                    ea = py_ad._check_clean_git_for_inc(rp_fx)
                    ha = py_ad._compute_test_file_ast_hashes(rp_fx, ea)
                    put(rp_fx, "tests/test_a.py", src2)
                    commit_all(rp_fx, "s2")
                    eb = py_ad._check_clean_git_for_inc(rp_fx)
                    hb = py_ad._compute_test_file_ast_hashes(rp_fx, eb)
                    b2_results[tag] = "tests/test_a.py::test_kill" in py_ad._compute_changed_or_deleted_tests(ha, hb)
            case(
                "H224-40-12 [r2 B2] 별칭/동적 fixture(@fx, @fx(), @getattr) 본문 변경 → test_kill 무효화",
                all(b2_results.values()),
                f"results={b2_results}",
            )

            # 13) R4 & R5 & B3 non-isolated & _cached_raw_matches_run(raw, None)
            bad_ptr_dir = py_ad._cache_root(rp) / "g6_inc" / "bad_r4"
            bad_ptr_dir.mkdir(parents=True, exist_ok=True)
            (bad_ptr_dir / "current.json").write_text(json.dumps({"snap": "."}), encoding="utf-8")
            r4_bad = py_ad._resolve_active_inc_snapshot(bad_ptr_dir)
            _r5_p, r5_err = py_ad._resolve_stats_path_in_workroot(rp, "../escape.json")
            # B3 non-isolated stale stats blocked when run=0, stats=2 (and stats=0 without recreating file)
            rp_ni = _make_inc_repo("hw40_b3_ni")
            (rp_ni / "mutants").mkdir(parents=True, exist_ok=True)
            (rp_ni / "mutants" / "stats.json").write_text(json.dumps({"total": 1, "killed": 1}), encoding="utf-8")
            mg_ni = {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "mutants/stats.json"}
            ni_stats_calls = 0
            def _ni_fail_stats(cmd):
                nonlocal ni_stats_calls
                if "export-cicd-stats" in " ".join(str(x) for x in cmd):
                    ni_stats_calls += 1
                    return 2, "ni stats err"
                return 0, ""
            with patch.object(py_ad, "ROOT", rp_ni):
                ni_res = py_ad.run_mutation(mg_ni, _ni_fail_stats, {})
                ni_nofile_res = py_ad.run_mutation(mg_ni, lambda _c: (0, ""), {})
            raw_match_none = rg._cached_raw_matches_run({"tests": {"t": {}}, "mutants": {"m": {}}}, None)
            case(
                "H224-40-13 [r2 B3·S3·R4·R5·r4 R6] snap='.' 거부 · ../escape 거부 · 비격리 run=0/stats=2·미생성 차단 · run_summary=None 불일치",
                r4_bad is None
                and r5_err is not None
                and ni_stats_calls == 1
                and "변이 통계 명령 실패 (exit 2)" in str(ni_res.get("error") or "")
                and "돌연변이 통계 파일 없음" in str(ni_nofile_res.get("error") or "")
                and raw_match_none is False,
                f"r4={r4_bad} r5_err={r5_err} calls={ni_stats_calls} ni={ni_res} nofile={ni_nofile_res} raw_none={raw_match_none}",
            )

            # 14) r3 B2-1/B2-2, N1 (symlink stats_file), S3-1 (shared ignored check), S3-2 (non-python shebang)
            r3_b2 = {}
            for tag, s1, s2 in (
                ("if_block", "from demo.a import fa\n\nif True:\n    def test_a():\n        assert fa(1) == 2\n",
                 "from demo.a import fa\n\nif True:\n    def test_a():\n        assert fa(1) == 99\n"),
                ("ref_helper", "from demo.a import fa\n\ndef test_input():\n    return 1\ntest_input.__test__ = False\n\ndef test_kill():\n    assert fa(test_input()) == 2\n",
                 "from demo.a import fa\n\ndef test_input():\n    return 2\ntest_input.__test__ = False\n\ndef test_kill():\n    assert fa(test_input()) == 2\n"),
                ("nested_cls", "from demo.a import fa\n\nclass TestA:\n    class TestB:\n        def test_input(self):\n            return 1\n    def test_kill(self):\n        assert fa(self.TestB().test_input()) == 2\n",
                 "from demo.a import fa\n\nclass TestA:\n    class TestB:\n        def test_input(self):\n            return 2\n    def test_kill(self):\n        assert fa(self.TestB().test_input()) == 2\n"),
                ("rebind_pytest", "\n".join([
                    "import pytest as _p",
                    "class _NS:",
                    "    def __init__(self, **kw):",
                    "        self.__dict__.update(kw)",
                    "pytest = _NS(mark=_NS(fx=_p.fixture))",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx",
                    "def test_input():",
                    "    return 1",
                    "",
                    "def test_kill(test_input):",
                    "    assert fa(test_input) == 2",
                    "",
                ]),
                 "\n".join([
                    "import pytest as _p",
                    "class _NS:",
                    "    def __init__(self, **kw):",
                    "        self.__dict__.update(kw)",
                    "pytest = _NS(mark=_NS(fx=_p.fixture))",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx",
                    "def test_input():",
                    "    return 2",
                    "",
                    "def test_kill(test_input):",
                    "    assert fa(test_input) == 2",
                    "",
                ])),
                ("for_pytest", "\n".join([
                    "import pytest as _p",
                    "class _NS:",
                    "    def __init__(self, **kw):",
                    "        self.__dict__.update(kw)",
                    "for pytest in [_NS(mark=_NS(fx=_p.fixture))]:",
                    "    pass",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx(name=\"data\")",
                    "def test_input():",
                    "    return 1",
                    "",
                    "def test_kill(data):",
                    "    assert fa(data) == 2",
                    "",
                ]),
                 "\n".join([
                    "import pytest as _p",
                    "class _NS:",
                    "    def __init__(self, **kw):",
                    "        self.__dict__.update(kw)",
                    "for pytest in [_NS(mark=_NS(fx=_p.fixture))]:",
                    "    pass",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx(name=\"data\")",
                    "def test_input():",
                    "    return 2",
                    "",
                    "def test_kill(data):",
                    "    assert fa(data) == 2",
                    "",
                ])),
                ("attr_assign_pytest", "\n".join([
                    "import pytest",
                    "pytest.mark.fx = pytest.fixture",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx(name=\"data\")",
                    "def test_input():",
                    "    return 1",
                    "",
                    "def test_kill(data):",
                    "    assert fa(data) == 2",
                    "",
                ]),
                 "\n".join([
                    "import pytest",
                    "pytest.mark.fx = pytest.fixture",
                    "from demo.a import fa",
                    "",
                    "@pytest.mark.fx(name=\"data\")",
                    "def test_input():",
                    "    return 2",
                    "",
                    "def test_kill(data):",
                    "    assert fa(data) == 2",
                    "",
                ])),
            ):
                rp_r3 = _make_inc_repo(f"hw40_r3_{tag}")
                put(rp_r3, "tests/test_a.py", s1)
                commit_all(rp_r3, "s1")
                with patch.object(py_ad, "ROOT", rp_r3):
                    e_a = py_ad._check_clean_git_for_inc(rp_r3)
                    h_a = py_ad._compute_test_file_ast_hashes(rp_r3, e_a)
                    put(rp_r3, "tests/test_a.py", s2)
                    commit_all(rp_r3, "s2")
                    e_b = py_ad._check_clean_git_for_inc(rp_r3)
                    h_b = py_ad._compute_test_file_ast_hashes(rp_r3, e_b)
                    # For if_block, skeleton hash must differ AND _restore_incremental_cache must fail closed (reused=0).
                    if tag == "if_block":
                        wr_if = base_dir / "hw40_r4_if_work"
                        wr_if.mkdir(parents=True, exist_ok=True)
                        _seed_mutants(wr_if, {"demo.a.x_fa__mutmut_1": 1})
                        k_if = py_ad._compute_inc_src_cfg_key(e_a, gate, {}, runtime_identity="rt")
                        py_ad._save_incremental_cache(wr_if, k_if, h_a, {"demo.a.x_fa__mutmut_1": {"mutant": "demo.a.x_fa__mutmut_1", "nodeid": "tests/test_a.py::test_a", "base_nodeid": "tests/test_a.py::test_a", "is_new": True, "when": "call"}})
                        ok_if, r_if, _rr_if, _k_if = py_ad._restore_incremental_cache(wr_if, k_if, h_b)
                        # r5 B2-1: mixed file (def test_other + if True: def test_kill) with is_new=False must also fail closed
                        rp_mix = _make_inc_repo("hw40_r5_mixed")
                        s_mix1 = "from demo.a import fa\n\ndef test_other():\n    pass\n\nif True:\n    def test_kill():\n        assert fa(1) == 2\n"
                        s_mix2 = s_mix1.replace("fa(1) == 2", "fa(2) == 2")
                        put(rp_mix, "tests/test_a.py", s_mix1)
                        commit_all(rp_mix, "mix1")
                        em1 = py_ad._check_clean_git_for_inc(rp_mix)
                        hm1 = py_ad._compute_test_file_ast_hashes(rp_mix, em1)
                        put(rp_mix, "tests/test_a.py", s_mix2)
                        commit_all(rp_mix, "mix2")
                        em2 = py_ad._check_clean_git_for_inc(rp_mix)
                        hm2 = py_ad._compute_test_file_ast_hashes(rp_mix, em2)
                        wr_mix = base_dir / "hw40_r5_mixed_work"
                        wr_mix.mkdir(parents=True, exist_ok=True)
                        _seed_mutants(wr_mix, {"demo.a.x_fa__mutmut_1": 1})
                        k_mix = py_ad._compute_inc_src_cfg_key(em1, gate, {}, runtime_identity="rt")
                        py_ad._save_incremental_cache(wr_mix, k_mix, hm1, {"demo.a.x_fa__mutmut_1": {"mutant": "demo.a.x_fa__mutmut_1", "nodeid": "tests/test_a.py::test_kill", "base_nodeid": "tests/test_a.py::test_kill", "is_new": False, "when": "call"}})
                        ok_mix, r_mix, _rr_mix, _k_mix = py_ad._restore_incremental_cache(wr_mix, k_mix, hm2)
                        r3_b2[tag] = (
                            h_a["tests/test_a.py"]["module_skeleton_hash"] != h_b["tests/test_a.py"]["module_skeleton_hash"]
                            and (not ok_if)
                            and r_if == 0
                            and (not ok_mix)
                            and r_mix == 0
                        )
                    elif tag == "nested_cls":
                        r3_b2[tag] = "tests/test_a.py::TestA::test_kill" in py_ad._compute_changed_or_deleted_tests(h_a, h_b)
                    else:
                        r3_b2[tag] = "tests/test_a.py::test_kill" in py_ad._compute_changed_or_deleted_tests(h_a, h_b)

            # N1: symlink stats_file must be rejected without deleting target
            rp_n1 = _make_inc_repo("hw40_n1_sym")
            real_cfg = rp_n1 / "src" / "config.json"
            real_cfg.write_text('{"keep": true}', encoding="utf-8")
            sym_stats = rp_n1 / "stats.json"
            n1_ok = True
            try:
                os.symlink(real_cfg, sym_stats)
                with patch.object(py_ad, "ROOT", rp_n1):
                    n1_res = py_ad.run_mutation({"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"}, lambda _c: (0, ""), {})
                n1_ok = "error" in n1_res and real_cfg.is_file() and real_cfg.read_text(encoding="utf-8") == '{"keep": true}'
            except OSError:
                # Windows without symlink privilege: mock is_symlink()
                with patch.object(py_ad, "ROOT", rp_n1), patch.object(Path, "is_symlink", return_value=True):
                    n1_res = py_ad.run_mutation({"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"}, lambda _c: (0, ""), {})
                n1_ok = "error" in n1_res and real_cfg.is_file()

            # S3-1: shared ignored check catches .bin, nested tests/.jobs/data.py, node_modules/data.py, tests/.coverage.data, tests/data.PYC, top-level input.pyc & input.pyc/data.py
            rp_s31 = _make_inc_repo("hw40_s31_bin")
            put(rp_s31, ".gitignore", (rp_s31 / ".gitignore").read_text(encoding="utf-8") + "tests/data.bin\ntests/.jobs/\nnode_modules/\ntests/.coverage.data\ntests/data.PYC\ninput.pyc\ninput.pyc/\n")
            commit_all(rp_s31, "ign bin")
            s31_cases = {}
            for s31_tag, s31_rel in (
                ("bin", "tests/data.bin"),
                ("nested_jobs", "tests/.jobs/data.py"),
                ("node_modules", "node_modules/data.py"),
                ("cov_data", "tests/.coverage.data"),
                ("upper_pyc", "tests/data.PYC"),
                ("top_pyc_file", "input.pyc"),
                ("top_pyc_dir", "input.pyc/data.py"),
            ):
                p_s31 = rp_s31 / s31_rel
                p_s31.parent.mkdir(parents=True, exist_ok=True)
                p_s31.write_text("X = 1\n", encoding="utf-8")
                with patch.object(rg, "ROOT", rp_s31), patch.object(py_ad, "ROOT", rp_s31), patch.object(rg, "ADAPTER", py_ad):
                    gk_s31, _ = rg._compute_g6_cache_key({"_g6_admission_enabled": True})
                    inc_s31 = py_ad.has_unexpected_ignored_files(rp_s31)
                s31_cases[s31_tag] = (gk_s31 is None and inc_s31 is True)
                p_s31.unlink()
                cur_par = p_s31.parent
                while cur_par != rp_s31:
                    try:
                        cur_par.rmdir()
                    except OSError:
                        break
                    cur_par = cur_par.parent

            # S3-2: non-python shebang returns None
            sh_script = base_dir / "fake_sh_mutmut"
            sh_script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            s32_shebang = py_ad._posix_shebang_python(str(sh_script))

            case(
                "H224-40-14 [r3·r4·r5·r6 B2-1·B2-2·N1·S3-1·S3-2·R7] 혼합 if/참조/중첩클래스/pytest재바인딩(for·attr)/심볼릭링크/무시7종/비-python shebang",
                all(r3_b2.values()) and n1_ok and all(s31_cases.values()) and s32_shebang is None,
                f"b2={r3_b2} n1={n1_ok} s31={s31_cases} s32={s32_shebang}",
            )

    guarded("H224-40-01~06", hw40_suite)

    def hw47_suite() -> None:
        # H226-47-01: top-level .coverage / .coverage.* files skipped vs dirs & nested flagged
        rp_cov = _make_inc_repo("hw47_cov")
        put(
            rp_cov,
            ".gitignore",
            (rp_cov / ".gitignore").read_text(encoding="utf-8")
            + ".coverage\n.coverage.*\ntests/.coverage.data\n",
        )
        commit_all(rp_cov, "ignore coverage")
        cov_ok_map = {}
        for tag, rel in (("dot_cov", ".coverage"), ("cov_host", ".coverage.host.1234")):
            fp = rp_cov / rel
            fp.write_text("cov-bytes", encoding="utf-8")
            with patch.object(rg, "ROOT", rp_cov), patch.object(py_ad, "ROOT", rp_cov), \
                    patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "runtime_cache_identity", return_value="rt-hw47"):
                wr_cov = py_ad._prepare_injected_workdir({"per_test_slice": f"cov_{tag}", "inject_tool_config": {"source_paths": ["src/demo"]}})
                skipped = not (wr_cov / rel).exists()
                has_unexp = py_ad.has_unexpected_ignored_files(rp_cov)
                found_unexp = py_ad.find_unexpected_ignored_file(rp_cov)
                gk, _ = rg._compute_g6_cache_key({"_g6_admission_enabled": True})
            cov_ok_map[tag] = skipped and has_unexp is False and found_unexp == "" and gk is not None
            fp.unlink()
            shutil.rmtree(wr_cov, ignore_errors=True)

        cov_bad_map = {}
        for tag, rel, top_entry in (
            ("cov_dir", ".coverage/pkg.py", ".coverage"),
            ("cov_dotdir", ".coverage.dir/pkg.py", ".coverage.dir"),
            ("nested_cov", "tests/.coverage.data", "tests/.coverage.data"),
        ):
            fp = rp_cov / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text("X = 1\n", encoding="utf-8")
            with patch.object(rg, "ROOT", rp_cov), patch.object(py_ad, "ROOT", rp_cov), \
                    patch.object(rg, "ADAPTER", py_ad), \
                    patch.object(py_ad, "runtime_cache_identity", return_value="rt-hw47"):
                wr_cov = py_ad._prepare_injected_workdir({"per_test_slice": f"cov_{tag}", "inject_tool_config": {"source_paths": ["src/demo"]}})
                copied = (wr_cov / rel).exists()
                has_unexp = py_ad.has_unexpected_ignored_files(rp_cov)
                found_unexp = py_ad.find_unexpected_ignored_file(rp_cov)
                gk, _ = rg._compute_g6_cache_key({"_g6_admission_enabled": True})
            cov_bad_map[tag] = copied and has_unexp is True and bool(found_unexp) and gk is None
            fp.unlink()
            cur_par = fp.parent
            while cur_par != rp_cov:
                try:
                    cur_par.rmdir()
                except OSError:
                    break
                cur_par = cur_par.parent
            shutil.rmtree(wr_cov, ignore_errors=True)

        case(
            "H226-47-01 WO-H226 최상위 .coverage/.coverage.* 파일 제외(캐시 키 생성) · 동명 디렉터리 및 중첩 파일 탐지",
            all(cov_ok_map.values()) and all(cov_bad_map.values()),
            f"ok={cov_ok_map} bad={cov_bad_map}",
        )

        # H226-47-02: config/test_lock.json & docs/HANDOFF.md excluded; docs/guide.md included
        rp_ex = _make_inc_repo("hw47_excl")
        put(rp_ex, "config/test_lock.json", '{"v": 1}\n')
        put(rp_ex, "docs/HANDOFF.md", "handoff v1\n")
        put(rp_ex, "docs/guide.md", "guide v1\n")
        commit_all(rp_ex, "add meta files")
        wr_ex = base_dir / "hw47_excl_work"
        wr_ex.mkdir(parents=True, exist_ok=True)
        for rel in ("pyproject.toml", "src/demo/__init__.py", "src/demo/a.py", "tests/test_a.py"):
            put(wr_ex, rel, (rp_ex / rel).read_text(encoding="utf-8"))
        _seed_mutants(wr_ex, {"demo.a.x_fa__mutmut_1": 1, "demo.a.x_fb__mutmut_1": 1})
        fk_ex = {
            "demo.a.x_fa__mutmut_1": {"mutant": "demo.a.x_fa__mutmut_1", "nodeid": "tests/test_a.py::test_a", "base_nodeid": "tests/test_a.py::test_a", "is_new": False, "when": "call"},
            "demo.a.x_fb__mutmut_1": {"mutant": "demo.a.x_fb__mutmut_1", "nodeid": "tests/test_a.py::test_b", "base_nodeid": "tests/test_a.py::test_b", "is_new": False, "when": "call"},
        }
        gate_ex = {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "mutants/mutmut-cicd-stats.json"}
        with patch.object(py_ad, "ROOT", rp_ex):
            ex_e1 = py_ad._check_clean_git_for_inc(rp_ex)
            ex_h1 = py_ad._compute_test_file_ast_hashes(wr_ex, ex_e1)
            ex_k1 = py_ad._compute_inc_src_cfg_key(ex_e1, gate_ex, {}, runtime_identity="rt")
            py_ad._save_incremental_cache(wr_ex, ex_k1, ex_h1, fk_ex)

            new_test_body = (
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n\n"
                "def test_b():\n    assert fb(2) == 4\n    assert fb(3) == 6\n"
            )
            put(rp_ex, "tests/test_a.py", new_test_body)
            put(wr_ex, "tests/test_a.py", new_test_body)
            put(rp_ex, "config/test_lock.json", '{"v": 2}\n')
            put(rp_ex, "docs/HANDOFF.md", "handoff v2\n")
            commit_all(rp_ex, "edit test body and excluded files")
            ex_e2 = py_ad._check_clean_git_for_inc(rp_ex)
            ex_h2 = py_ad._compute_test_file_ast_hashes(wr_ex, ex_e2)
            ex_k2 = py_ad._compute_inc_src_cfg_key(ex_e2, gate_ex, {}, runtime_identity="rt")
            ex_ok2, ex_r2, ex_rr2, _ = py_ad._restore_incremental_cache(wr_ex, ex_k2, ex_h2)

            put(rp_ex, "docs/guide.md", "guide v2\n")
            commit_all(rp_ex, "edit docs/guide.md")
            ex_e3 = py_ad._check_clean_git_for_inc(rp_ex)
            ex_k3 = py_ad._compute_inc_src_cfg_key(ex_e3, gate_ex, {}, runtime_identity="rt")

        case(
            "H226-47-02 WO-H226 테스트 본문+test_lock.json+HANDOFF.md 변경 시 키 유지·재사용, docs/guide.md 변경 시 키 변경",
            ex_k1 == ex_k2 and ex_ok2 and ex_r2 > 0 and ex_rr2 == 1 and ex_k3 != ex_k1,
            f"k12={ex_k1 == ex_k2} ok={ex_ok2} r={ex_r2} rr={ex_rr2} k13_diff={ex_k3 != ex_k1}",
        )

        # H226-47-03: run_mutation exact incremental_skip_reason across all skip paths
        rp_sr = _make_inc_repo("hw47_skip_reason")
        put(rp_sr, ".gitignore", (rp_sr / ".gitignore").read_text(encoding="utf-8") + "extra.bin\n")
        commit_all(rp_sr, "ignore extra.bin")

        def _fake_mutmut_run(gate_obj: dict):
            def _runner(cmd, cwd=None):
                cmd_s = " ".join(str(x) for x in cmd)
                if "export-cicd-stats" in cmd_s:
                    wr_p = Path(gate_obj["_mutation_workdir"]) if gate_obj.get("_mutation_workdir") else rp_sr
                    sp = wr_p / gate_obj["stats_file"]
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    sp.write_text(json.dumps({"total": 1, "killed": 1, "timeout": 0, "survived": 0, "no_tests": 0, "suspicious": 0}), encoding="utf-8")
                    # Ensure mutants/ exists for save
                    if not (wr_p / "mutants" / "mutmut-stats.json").is_file():
                        _seed_mutants(wr_p, {"demo.a.x_fa__mutmut_1": 1})
                return 0, ""
            return _runner

        base_mg = {
            "id": "G6",
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "mutants/stats.json",
            "per_test_slice": "hw47_sr",
            "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
        }
        sr = {}
        with patch.object(py_ad, "ROOT", rp_sr), \
                patch.object(py_ad, "_wrap_mutation_cmd", side_effect=lambda c, e, w: list(c)), \
                patch.object(py_ad, "_runtime_cache_identity", return_value="rt-hw47"):
            # 1) --no-g6-cache
            g_nc = {**base_mg, "_no_g6_cache": True}
            sr["no_cache"] = py_ad.run_mutation(g_nc, _fake_mutmut_run(g_nc), {}).get("incremental_skip_reason")

            # 2) non-isolated (work_root == ROOT)
            g_ni = {"id": "G6", "run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "mutants/stats.json"}
            sr["non_iso"] = py_ad.run_mutation(g_ni, _fake_mutmut_run(g_ni), {}).get("incremental_skip_reason")

            # 3) uncommitted file
            (rp_sr / "dirty.txt").write_text("dirty\n", encoding="utf-8")
            g_dirty = dict(base_mg)
            sr["dirty"] = py_ad.run_mutation(g_dirty, _fake_mutmut_run(g_dirty), {}).get("incremental_skip_reason")
            (rp_sr / "dirty.txt").unlink()

            # 4) unexpected ignored file (extra.bin)
            (rp_sr / "extra.bin").write_text("x\n", encoding="utf-8")
            g_ign = dict(base_mg)
            sr["ignored"] = py_ad.run_mutation(g_ign, _fake_mutmut_run(g_ign), {}).get("incremental_skip_reason")
            (rp_sr / "extra.bin").unlink()

            # 5) no prior cache (also saves snapshot for steps 6 and 7)
            g_first = dict(base_mg)
            sr["first"] = py_ad.run_mutation(g_first, _fake_mutmut_run(g_first), {}).get("incremental_skip_reason")

            # 6) test file added
            put(rp_sr, "tests/test_extra.py", "def test_extra():\n    assert True\n")
            commit_all(rp_sr, "add test_extra")
            g_add = dict(base_mg)
            sr["test_add"] = py_ad.run_mutation(g_add, _fake_mutmut_run(g_add), {}).get("incremental_skip_reason")

            # 7) test file deleted
            (rp_sr / "tests" / "test_extra.py").unlink()
            commit_all(rp_sr, "del test_extra")
            g_del = dict(base_mg)
            sr["test_del"] = py_ad.run_mutation(g_del, _fake_mutmut_run(g_del), {}).get("incremental_skip_reason")

            # 8) module skeleton change
            skel_src = (
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v + 0\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n\n"
                "def test_b():\n    assert fb(2) == 4\n"
            )
            put(rp_sr, "tests/test_a.py", skel_src)
            commit_all(rp_sr, "change helper skeleton")
            g_skel = dict(base_mg)
            sr["skeleton"] = py_ad.run_mutation(g_skel, _fake_mutmut_run(g_skel), {}).get("incremental_skip_reason")

        expected_sr = {
            "no_cache": "--no-g6-cache 옵션",
            "non_iso": "비격리 실행(슬라이스 변이 설정 주입 없음)",
            "dirty": "미커밋 변경: dirty.txt",
            "ignored": "예상 밖의 무시 파일: extra.bin",
            "first": "이전 캐시 없음(소스·설정 기준 첫 실행)",
            "test_add": "테스트 파일 추가·삭제: tests/test_extra.py",
            "test_del": "테스트 파일 추가·삭제: tests/test_extra.py",
            "skeleton": "테스트 모듈 골격 변경: tests/test_a.py",
        }
        case(
            "H226-47-03 WO-H226 run_mutation 증분 캐시 미적용 사유(incremental_skip_reason) 8종 정확 일치",
            sr == expected_sr,
            f"got={sr} expected={expected_sr}",
        )

        # H226-47-03b (r1 REVISE): inc_used=True with reused=0 must still emit specific incremental_skip_reason
        rp_z = _make_inc_repo("hw47_zero_reused")
        g_z = {
            "id": "G6",
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "mutants/stats.json",
            "per_test_slice": "hw47_z",
            "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
        }
        with patch.object(py_ad, "ROOT", rp_z), \
                patch.object(py_ad, "_wrap_mutation_cmd", side_effect=lambda c, e, w: list(c)), \
                patch.object(py_ad, "_runtime_cache_identity", return_value="rt-hw47"):
            # Seed cache where test_a is the sole killer of all cached killed mutants
            g_z1 = dict(g_z)

            def _seed_z_run(cmd, cwd=None):
                cmd_s = " ".join(str(x) for x in cmd)
                wr_p = Path(g_z1["_mutation_workdir"])
                if "export-cicd-stats" in cmd_s:
                    sp = wr_p / g_z1["stats_file"]
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    sp.write_text(json.dumps({"total": 1, "killed": 1, "timeout": 0, "survived": 0, "no_tests": 0, "suspicious": 0}), encoding="utf-8")
                    _seed_mutants(wr_p, {"demo.a.x_fa__mutmut_1": 1})
                    (wr_p / "mutants" / "first_killer_raw.jsonl").write_text(
                        json.dumps({"mutant": "demo.a.x_fa__mutmut_1", "nodeid": "tests/test_a.py::test_a", "base_nodeid": "tests/test_a.py::test_a", "is_new": False, "when": "call"}) + "\n",
                        encoding="utf-8",
                    )
                return 0, ""

            py_ad.run_mutation(g_z1, _seed_z_run, {})
            # Modify sole killer test_a body (same skeleton)
            put(
                rp_z,
                "tests/test_a.py",
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n    assert fa(2) == _helper(3)\n\n"
                "def test_b():\n    assert fb(2) == 4\n",
            )
            commit_all(rp_z, "edit sole killer test_a")
            g_z2 = dict(g_z)

            def _stats_only_run(cmd, cwd=None):
                cmd_s = " ".join(str(x) for x in cmd)
                if "export-cicd-stats" in cmd_s:
                    wr_p = Path(g_z2["_mutation_workdir"])
                    sp = wr_p / g_z2["stats_file"]
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    sp.write_text(json.dumps({"total": 1, "killed": 1, "timeout": 0, "survived": 0, "no_tests": 0, "suspicious": 0}), encoding="utf-8")
                return 0, ""

            res_z2 = py_ad.run_mutation(g_z2, _stats_only_run, {})

            # Also check old_test_changed invalidating sole is_new=True killer
            e_z2 = py_ad._check_clean_git_for_inc(rp_z)
            wr_zn = base_dir / "hw47_zn_work"
            wr_zn.mkdir(parents=True, exist_ok=True)
            for rel in ("pyproject.toml", "src/demo/__init__.py", "src/demo/a.py", "tests/test_a.py"):
                put(wr_zn, rel, (rp_z / rel).read_text(encoding="utf-8"))
            h_zn1 = py_ad._compute_test_file_ast_hashes(wr_zn, e_z2)
            k_zn1 = py_ad._compute_inc_src_cfg_key(e_z2, g_z, {}, runtime_identity="rt-hw47")
            _seed_mutants(wr_zn, {"demo.a.x_fb__mutmut_1": 1})
            py_ad._save_incremental_cache(
                wr_zn,
                k_zn1,
                h_zn1,
                {"demo.a.x_fb__mutmut_1": {"mutant": "demo.a.x_fb__mutmut_1", "nodeid": "tests/test_a.py::test_b", "base_nodeid": "tests/test_a.py::test_b", "is_new": True, "when": "call"}},
            )
            put(
                rp_z,
                "tests/test_a.py",
                "from demo.a import fa, fb\n\n"
                "def _helper(v):\n    return v\n\n"
                "def test_a():\n    assert fa(1) == _helper(2)\n    assert fa(3) == _helper(4)\n\n"
                "def test_b():\n    assert fb(2) == 4\n",
            )
            put(wr_zn, "tests/test_a.py", (rp_z / "tests" / "test_a.py").read_text(encoding="utf-8"))
            commit_all(rp_z, "edit old test_a with new killer test_b")
            e_zn2 = py_ad._check_clean_git_for_inc(rp_z)
            h_zn2 = py_ad._compute_test_file_ast_hashes(wr_zn, e_zn2)
            k_zn2 = py_ad._compute_inc_src_cfg_key(e_zn2, g_z, {}, runtime_identity="rt-hw47")
            r_zn: list[str] = []
            ok_zn, reused_zn, rerun_zn, _ = py_ad._restore_incremental_cache(
                wr_zn, k_zn2, h_zn2, focus_canon={"tests/test_a.py::test_b"}, reason_out=r_zn,
            )

        case(
            "H226-47-03b WO-H226 복원 성공(reused=0) 시 미적용 사유 기록(유일 검출자 변경 · 기존 변경으로 신규 무효화)",
            res_z2.get("incremental") == {"reused": 0, "rerun": 1}
            and res_z2.get("incremental_skip_reason") == "변경된 테스트가 검출한 변이뿐이라 재사용 가능 변이 없음"
            and ok_zn and reused_zn == 0 and rerun_zn == 1
            and r_zn == ["기존 테스트 변경으로 신규 검출 변이 무효화(재사용 가능 변이 없음)"],
            f"res_z2={res_z2} ok_zn={ok_zn} reused_zn={reused_zn} rerun_zn={rerun_zn} r_zn={r_zn}",
        )

        # WO-H228: HW-47 키 변경 원인 1줄 진단 (H228-47-01..05)
        rp_km = _make_inc_repo("hw47_key_miss")
        base_km = {
            "id": "G6",
            "run": ["mutmut", "run"],
            "stats": ["mutmut", "export-cicd-stats"],
            "stats_file": "mutants/stats.json",
            "per_test_slice": "hw47_km",
            "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
        }
        secret_val = "SECRET_TOKEN_XYZ"
        with patch.object(py_ad, "ROOT", rp_km), \
                patch.object(py_ad, "_wrap_mutation_cmd", side_effect=lambda c, e, w: list(c)), \
                patch.object(py_ad, "_runtime_cache_identity", return_value="rt-hw47-km"):
            def _run_km(env_map: dict[str, str]):
                g_cur = dict(base_km)
                return py_ad.run_mutation(g_cur, _fake_mutmut_run(g_cur), env_map)

            # Initial run (first cache miss -> saves last_key_meta)
            r_km0 = _run_km({})

            # 1) 1 non-test file change
            put(rp_km, "web/player.js", "export const v = 1;\n")
            commit_all(rp_km, "add player.js")
            r_km1 = _run_km({})

            # 2) 2 non-test file changes
            put(rp_km, "web/media.js", "export const m = 1;\n")
            put(rp_km, "web/player.js", "export const v = 2;\n")
            commit_all(rp_km, "change media.js and player.js")
            r_km2 = _run_km({})

            # 3) 6 non-test file changes (truncated to first 5 sorted + ' 외 1건')
            for idx in range(6):
                put(rp_km, f"web/f{idx}.js", f"export const f{idx} = {idx};\n")
            commit_all(rp_km, "add 6 js files")
            r_km3 = _run_km({})

            # 4) gate_env change with secret (must not leak secret into meta JSON or skip reason)
            r_km4 = _run_km({"API_TOKEN": secret_val})
            meta_file_km = py_ad._cache_root(rp_km) / "g6_inc" / "last_key_meta" / f"{py_ad._safe_inc_slice_name(base_km)}.json"
            meta_raw_km = meta_file_km.read_text(encoding="utf-8") if meta_file_km.is_file() else ""

            # 5) Combined non-test file + meta change
            put(rp_km, "web/player.js", "export const v = 3;\n")
            commit_all(rp_km, "bump player.js again")
            r_km5 = _run_km({"API_TOKEN": "OTHER"})

            # 6) Corrupted last_key_meta JSON -> fallback to default first-run message
            meta_file_km.write_text("{broken-json", encoding="utf-8")
            put(rp_km, "web/player.js", "export const v = 4;\n")
            commit_all(rp_km, "corrupt meta fallback")
            r_km6 = _run_km({"API_TOKEN": "OTHER"})

            # 7) Deleted snapshot with same src_cfg_key -> fallback to default first-run message
            km_slice_key = py_ad._safe_inc_slice_name(base_km)
            shutil.rmtree(py_ad._cache_root(rp_km) / "g6_inc", ignore_errors=True)
            same_trees, _ = py_ad._check_clean_git_for_inc_with_reason(rp_km)
            same_k, same_meta = py_ad._compute_inc_src_cfg_key_and_meta(
                same_trees, base_km, {"API_TOKEN": "OTHER"}, runtime_identity="rt-hw47-km",
            )
            py_ad._save_last_inc_key_meta(km_slice_key, same_meta)
            r_km7 = _run_km({"API_TOKEN": "OTHER"})

            # 8) r1/r2 findings: partial meta_hashes missing gate_env, extra key, non-str, empty string,
            #    bad hex, invalid src_cfg_key, or invalid non_test_files value -> fallback
            partial_meta = {
                **same_meta,
                "src_cfg_key": "a" * 64,
                "meta_hashes": {k: v for k, v in same_meta["meta_hashes"].items() if k != "gate_env"},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, partial_meta)
            put(rp_km, "web/player.js", "export const v = 5;\n")
            commit_all(rp_km, "partial meta missing gate_env")
            r_km8 = _run_km({"API_TOKEN": "OTHER"})

            extra_meta = {
                **same_meta,
                "src_cfg_key": "b" * 64,
                "meta_hashes": {**same_meta["meta_hashes"], "unknown_key": "0" * 16},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, extra_meta)
            put(rp_km, "web/player.js", "export const v = 6;\n")
            commit_all(rp_km, "extra meta key")
            r_km9 = _run_km({"API_TOKEN": "OTHER"})

            nonstr_meta = {
                **same_meta,
                "src_cfg_key": "c" * 64,
                "meta_hashes": {**same_meta["meta_hashes"], "gate_env": 123},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, nonstr_meta)
            put(rp_km, "web/player.js", "export const v = 7;\n")
            commit_all(rp_km, "non-str meta value")
            r_km10 = _run_km({"API_TOKEN": "OTHER"})

            empty_env_meta = {
                **same_meta,
                "src_cfg_key": "d" * 64,
                "meta_hashes": {**same_meta["meta_hashes"], "gate_env": ""},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, empty_env_meta)
            put(rp_km, "web/player.js", "export const v = 8;\n")
            commit_all(rp_km, "empty meta gate_env")
            r_km11 = _run_km({"API_TOKEN": "OTHER"})

            bad_hex_meta = {
                **same_meta,
                "src_cfg_key": "e" * 64,
                "meta_hashes": {**same_meta["meta_hashes"], "gate_env": "zzzz"},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, bad_hex_meta)
            put(rp_km, "web/player.js", "export const v = 9;\n")
            commit_all(rp_km, "bad hex meta gate_env")
            r_km12 = _run_km({"API_TOKEN": "OTHER"})

            bad_key_meta = {
                **same_meta,
                "src_cfg_key": "",
            }
            py_ad._save_last_inc_key_meta(km_slice_key, bad_key_meta)
            put(rp_km, "web/player.js", "export const v = 10;\n")
            commit_all(rp_km, "empty src_cfg_key")
            r_km13 = _run_km({"API_TOKEN": "OTHER"})

            bad_key_short_meta = {
                **same_meta,
                "src_cfg_key": "deadbeef",
            }
            py_ad._save_last_inc_key_meta(km_slice_key, bad_key_short_meta)
            put(rp_km, "web/player.js", "export const v = 11;\n")
            commit_all(rp_km, "short src_cfg_key")
            r_km14 = _run_km({"API_TOKEN": "OTHER"})

            bad_file_val_meta = {
                **same_meta,
                "src_cfg_key": "f" * 64,
                "non_test_files": {"web/player.js": ""},
            }
            py_ad._save_last_inc_key_meta(km_slice_key, bad_file_val_meta)
            put(rp_km, "web/player.js", "export const v = 12;\n")
            commit_all(rp_km, "empty non_test_files value")
            r_km15 = _run_km({"API_TOKEN": "OTHER"})

            # 9) r1/r2 findings: low slices without per_test_slice do not collide via _g6_slice_id/source;
            #    sanitized-name lookalikes (WO-1/a vs WO-1_a) do not collide;
            #    and adding a file to the same slice keeps the meta key and reports 설정·환경: cfg.
            low_a = {
                "id": "G6",
                "run": ["mutmut", "run"],
                "stats": ["mutmut", "export-cicd-stats"],
                "stats_file": "mutants/stats.json",
                "_g6_slice_id": "WO-LOW-A",
                "_slice_files": ["src/demo/a.py"],
                "inject_tool_config_source": "config/slices.toml [slice.WO-LOW-A] (자동 도출)",
                "inject_tool_config": {"source_paths": ["src/demo"], "pytest_add_cli_args_test_selection": ["tests/test_a.py"]},
            }
            low_b = {
                "id": "G6",
                "run": ["mutmut", "run"],
                "stats": ["mutmut", "export-cicd-stats"],
                "stats_file": "mutants/stats.json",
                "_g6_slice_id": "WO-LOW-B",
                "_slice_files": ["src/demo/b.py"],
                "inject_tool_config_source": "config/slices.toml [slice.WO-LOW-B] (자동 도출)",
                "inject_tool_config": {"source_paths": ["src/demo/b"], "pytest_add_cli_args_test_selection": ["tests/test_b.py"]},
            }
            low_a_expanded = {
                **low_a,
                "_slice_files": ["src/demo/a.py", "src/demo/b.py"],
                "inject_tool_config": {
                    "source_paths": ["src/demo", "src/demo/b.py"],
                    "pytest_add_cli_args_test_selection": ["tests/test_a.py"],
                },
            }
            g_la = dict(low_a)
            r_la = py_ad.run_mutation(g_la, _fake_mutmut_run(g_la), {})
            g_lb = dict(low_b)
            r_lb = py_ad.run_mutation(g_lb, _fake_mutmut_run(g_lb), {})
            g_la2 = dict(low_a_expanded)
            r_la2 = py_ad.run_mutation(g_la2, _fake_mutmut_run(g_la2), {})
            k_la = py_ad._safe_inc_slice_name(low_a)
            k_la2 = py_ad._safe_inc_slice_name(low_a_expanded)
            k_lb = py_ad._safe_inc_slice_name(low_b)
            k_slash = py_ad._safe_inc_slice_name({"per_test_slice": "WO-1/a"})
            k_under = py_ad._safe_inc_slice_name({"per_test_slice": "WO-1_a"})

        case(
            "H228-47-01 WO-H228 비테스트 파일 1~2건 변경 시 키 변경 원인 표시",
            r_km0.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)"
            and r_km1.get("incremental_skip_reason") == "키 변경(파일 1건: web/player.js)"
            and r_km2.get("incremental_skip_reason") == "키 변경(파일 2건: web/media.js, web/player.js)",
            f"r0={r_km0.get('incremental_skip_reason')!r} r1={r_km1.get('incremental_skip_reason')!r} r2={r_km2.get('incremental_skip_reason')!r}",
        )
        case(
            "H228-47-02 WO-H228 비테스트 파일 6건 변경 시 정렬 상위 5건 + 외 1건 축약",
            r_km3.get("incremental_skip_reason")
            == "키 변경(파일 6건: web/f0.js, web/f1.js, web/f2.js, web/f3.js, web/f4.js 외 1건)",
            f"r3={r_km3.get('incremental_skip_reason')!r}",
        )
        case(
            "H228-47-03 WO-H228 gate_env 변경 시 설정·환경 표시 및 비밀 값 비저장·비노출",
            r_km4.get("incremental_skip_reason") == "키 변경(설정·환경: gate_env)"
            and secret_val not in meta_raw_km
            and secret_val not in str(r_km4.get("incremental_skip_reason") or ""),
            f"r4={r_km4.get('incremental_skip_reason')!r} leaked={secret_val in meta_raw_km}",
        )
        case(
            "H228-47-04 WO-H228 파일 + 설정·환경 동시 변경 시 함께 표시",
            r_km5.get("incremental_skip_reason") == "키 변경(파일 1건: web/player.js; 설정·환경: gate_env)",
            f"r5={r_km5.get('incremental_skip_reason')!r}",
        )
        case(
            "H228-47-05 WO-H228 last_key_meta 손상 · 동일 키 스냅샷 부재 시 기본 첫 실행 문구 폴백",
            r_km6.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)"
            and r_km7.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)",
            f"r6={r_km6.get('incremental_skip_reason')!r} r7={r_km7.get('incremental_skip_reason')!r}",
        )
        case(
            "H228-47-06 [r1·r2 F1] meta_hashes 키 누락·잉여·비문자열·빈 문자열·비hex·잘못된 key/file 값 손상 시 기본 첫 실행 문구 폴백",
            all(
                r.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)"
                for r in (r_km8, r_km9, r_km10, r_km11, r_km12, r_km13, r_km14, r_km15)
            ),
            f"reasons={[r.get('incremental_skip_reason') for r in (r_km8, r_km9, r_km10, r_km11, r_km12, r_km13, r_km14, r_km15)]}",
        )
        case(
            "H228-47-07 [r1·r2 F2] low 슬라이스 교차 격리 · WO-1/a·WO-1_a 분리 · 동일 슬라이스 files 추가 시 cfg 변경 유지",
            k_la != k_lb
            and k_la == k_la2
            and k_slash != k_under
            and r_la.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)"
            and r_lb.get("incremental_skip_reason") == "이전 캐시 없음(소스·설정 기준 첫 실행)"
            and r_la2.get("incremental_skip_reason") == "키 변경(설정·환경: cfg)",
            f"k_la={k_la} k_la2={k_la2} k_lb={k_lb} r_la2={r_la2.get('incremental_skip_reason')!r}",
        )

        # WO-H229: DEP-E07 (*.egg-info), DEP-E05 (WinError 1920), DEP-E09 (per_test script_arg no double-quote)
        rp_e7 = _make_inc_repo("hw229_egg_info")
        put(rp_e7, ".gitignore", (rp_e7 / ".gitignore").read_text(encoding="utf-8") + "*.egg-info/\n")
        commit_all(rp_e7, "ignore egg-info")
        put(rp_e7, "src/demo.egg-info/PKG-INFO", "Name: demo\n")
        put(rp_e7, "top.egg-info/PKG-INFO", "Name: top\n")
        bad_egg = py_ad.find_unexpected_ignored_file(rp_e7)
        case(
            "H229-E07 WO-H229 src/*.egg-info · 최상위 *.egg-info 무시 산출물 허용",
            bad_egg == "" and py_ad._is_workdir_skip_top("top.egg-info", is_dir=True) is True,
            f"bad_egg={bad_egg!r}",
        )

        # DEP-E05: missing .venv-wsl returns None without probing WSL; OSError(WinError 1920) falls back to WSL probe
        from types import SimpleNamespace
        fake_nt_os = SimpleNamespace(name="nt", sep=os.sep, environ=os.environ)
        rp_no_wsl = base_dir / "hw229_no_wsl"
        rp_no_wsl.mkdir(exist_ok=True)
        with patch.object(py_ad, "os", fake_nt_os), \
                patch.object(py_ad, "_probe_python_runtime_id", return_value="wsl-rt") as mock_probe:
            id_missing = py_ad._runtime_cache_identity(rp_no_wsl, {}, None)
            called_when_missing = mock_probe.called
        rp_sym = base_dir / "hw229_sym_wsl"
        (rp_sym / ".venv-wsl" / "bin").mkdir(parents=True, exist_ok=True)
        with patch.object(py_ad, "os", fake_nt_os), \
                patch.object(Path, "is_file", side_effect=OSError(1920, "WinError 1920")), \
                patch.object(py_ad, "_probe_python_runtime_id", return_value="wsl-rt-fallback") as mock_probe2:
            id_sym = py_ad._runtime_cache_identity(rp_sym, {}, None)
            called_when_sym = mock_probe2.called
        case(
            "H229-E05 WO-H229 .venv-wsl 부재 시 WSL 미호출(None) · 심볼릭 링크 WinError 1920 시 WSL 프로브 폴백",
            id_missing is None and not called_when_missing and id_sym == "wsl-rt-fallback" and called_when_sym,
            f"missing={id_missing!r}/{called_when_missing} sym={id_sym!r}/{called_when_sym}",
        )

        # DEP-E09: run_per_test_mutation fallback script_arg on Windows must NOT pre-quote /mnt/... before wrap_mutation
        rp_pt = base_dir / "hw229_pt_quote"
        rp_pt.mkdir(exist_ok=True)
        seen_pt_cmds: list[list[str]] = []

        def _fake_pt_runner(cmd, cwd=None):
            seen_pt_cmds.append(list(cmd))
            raw_p = rp_pt / "mutants" / "per_test_raw.json"
            raw_p.parent.mkdir(parents=True, exist_ok=True)
            raw_p.write_text(json.dumps({"tests": {}, "mutants": {}}), encoding="utf-8")
            return 0, ""

        with patch.object(py_ad, "os", fake_nt_os), \
                patch.object(py_ad, "ROOT", rp_pt), \
                patch.object(py_ad, "_wrap_mutation_cmd", side_effect=lambda c, e, w: list(c)):
            res_pt = py_ad.run_per_test_mutation({"id": "G6", "_mutation_workdir": str(rp_pt)}, _fake_pt_runner, {})
        script_arg_got = seen_pt_cmds[0][1] if seen_pt_cmds and len(seen_pt_cmds[0]) > 1 else ""
        case(
            "H229-E09 WO-H229 run_per_test_mutation Windows 폴백 인자 중복 작은따옴표 제거",
            "error" not in res_pt and (script_arg_got.startswith("/mnt/") or os.name != "nt") and not script_arg_got.startswith("'"),
            f"script_arg={script_arg_got!r} res={res_pt}",
        )

        # H232-B01: 비실행 프로세스 문서(work_orders/specs/*.md) 는 증분 키에서 제외, tests/browser/*.md · docs/guide.md · 정적 자산 · json 은 유지 (F01)
        rp_doc = _make_inc_repo("h232_b01_docs")
        e_doc0 = py_ad._check_clean_git_for_inc(rp_doc)
        k_doc0 = py_ad._compute_inc_src_cfg_key(e_doc0, {"id": "G6"}, {}, runtime_identity="rt-b01")
        for md_rel in ("work_orders/WO-01.md", "specs/001/spec.md"):
            put(rp_doc, md_rel, "# doc update\n")
        commit_all(rp_doc, "non-exec docs")
        e_doc1 = py_ad._check_clean_git_for_inc(rp_doc)
        k_doc1 = py_ad._compute_inc_src_cfg_key(e_doc1, {"id": "G6"}, {}, runtime_identity="rt-b01")
        put(rp_doc, "tests/browser/cases.md", "# browser input fixture\n")
        commit_all(rp_doc, "browser fixture md")
        e_tb = py_ad._check_clean_git_for_inc(rp_doc)
        k_tb = py_ad._compute_inc_src_cfg_key(e_tb, {"id": "G6"}, {}, runtime_identity="rt-b01")
        put(rp_doc, "docs/guide.md", "# guide update\n")
        commit_all(rp_doc, "guide md")
        e_guide = py_ad._check_clean_git_for_inc(rp_doc)
        k_guide = py_ad._compute_inc_src_cfg_key(e_guide, {"id": "G6"}, {}, runtime_identity="rt-b01")
        put(rp_doc, "src/demo/app.js", "export const x = 1;\n")
        commit_all(rp_doc, "static js")
        e_js = py_ad._check_clean_git_for_inc(rp_doc)
        k_js = py_ad._compute_inc_src_cfg_key(e_js, {"id": "G6"}, {}, runtime_identity="rt-b01")
        put(rp_doc, "docs/data.json", '{"a": 1}\n')
        commit_all(rp_doc, "docs json")
        e_json = py_ad._check_clean_git_for_inc(rp_doc)
        k_json = py_ad._compute_inc_src_cfg_key(e_json, {"id": "G6"}, {}, runtime_identity="rt-b01")
        case(
            "H232-B01 G6 증분 캐시: work_orders/specs .md 제외, tests/browser/*.md · docs/guide.md · .js · .json 변경 시 키 변경",
            k_doc1 == k_doc0 and k_tb != k_doc0 and k_guide != k_tb and k_js != k_guide and k_json != k_js,
            f"same_md={k_doc1 == k_doc0} tb_diff={k_tb != k_doc0} guide_diff={k_guide != k_tb} js_diff={k_js != k_guide} json_diff={k_json != k_js}",
        )

        # H232-C01: UTF-16LE 디코딩 + VM 기동 실패 env_error=True(exit 1 일반 Assertion 오분류 방지) + run_gates cause=harness 자동 분류 + --execution --cause 전달
        vm_err_text = "Wsl/Service/" + "CreateInstance/" + "CreateVm/" + "HCS/" + "ERROR_NO_SYSTEM_RESOURCES"
        decoded_u16 = rg._decode_proc_bytes(vm_err_text.encode("utf-16-le"))
        with patch.object(py_ad, "ROOT", rp_pt):
            vm_res = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (4294967295, vm_err_text),
                {},
            )
            vm_res_assert = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (1, "E   AssertionError: expected ERROR_NO_SYSTEM_RESOURCES"),
                {},
            )
            vm_res_ok_code = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (1, "normal test failure"),
                {},
            )
            vm_res_exit3_assert = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (3, "INTERNALERROR> AssertionError: expected ERROR_NO_SYSTEM_RESOURCES"),
                {},
            )
            vm_res_exit127_path = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (127, "/tmp/HCS/missing: not found"),
                {},
            )
            vm_res_exit1_wsl_line = py_ad.run_mutation(
                {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "stats.json"},
                lambda _c: (1, vm_err_text),
                {},
            )
        rp_env = _make_inc_repo("h232_c01_cause")
        put(
            rp_env,
            "config/gates.toml",
            '[[gate]]\nid = "G6"\nname = "G6"\nkind = "mutation"\nmin_score = 0.8\nrun = ["mutmut", "run"]\nstats = ["mutmut", "export-cicd-stats"]\nstats_file = "stats.json"\n',
        )
        commit_all(rp_env, "env gates")
        captured_causes: list[str] = []
        exec_extra_seen: list[list[str]] = []

        def _fake_log_event(kind: str, **kw):
            if kind == "gate_run":
                captured_causes.append(str(kw.get("cause")))

        with patch.object(rg, "ROOT", rp_env), \
                patch.object(rg, "GATES", rp_env / "config" / "gates.toml"), \
                patch.object(rg, "SLICES", rp_env / "config" / "slices.toml"), \
                patch.object(rg, "REPORT", rp_env / "reports" / "gate_report.json"), \
                patch.object(rg, "RUNS", rp_env / "reports" / "runs"), \
                patch.object(rg, "ADAPTER", py_ad), \
                patch.object(rg, "log_event", side_effect=_fake_log_event), \
                patch.object(py_ad, "run_mutation", return_value={"error": "환경 오류", "env_error": True}):
            with patch.object(sys, "argv", ["run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G6"]):
                rc_auto = rg.main()
            with patch.object(sys, "argv", ["run_gates.py", "--role", "implementer", "--base", "HEAD", "--only", "G6", "--cause", "implementer"]):
                rc_expl = rg.main()

        # F03: --execution 경로에서도 명시 --cause 가 하위 실행 extra_args 에 전달되는지 검증
        exec_dir = rp_env / "reports" / "executions" / "EX-1"
        exec_ws = base_dir / "h232_c01_ws"
        exec_ws.mkdir(parents=True, exist_ok=True)
        exec_dir.mkdir(parents=True, exist_ok=True)
        (exec_dir / "contract.json").write_text(
            json.dumps({
                "role": "implementer",
                "base": "HEAD",
                "wo": "WO-1",
                "slice": "S1",
                "workspace": str(exec_ws),
                "worker_start_snapshot": {},
            }),
            encoding="utf-8",
        )
        import execution as _exec_mod
        with patch.object(rg, "ROOT", rp_env), \
                patch.object(_exec_mod, "_validate_origin_drift_with_handover"), \
                patch.object(_exec_mod, "_snapshot_directory", return_value={}), \
                patch.object(_exec_mod, "_diff_snapshots", return_value=[]), \
                patch.object(_exec_mod, "_run_trusted_gates", side_effect=lambda *a, **kw: (exec_extra_seen.append(list(kw.get("extra_args") or [])) or {"returncode": 0})), \
                patch.object(sys, "argv", ["run_gates.py", "--execution", "EX-1", "--cause", "implementer"]):
            rc_exec = rg.main()
        case(
            "H232-C01 UTF-16LE 디코딩 · VM 오류 env_error=True(exit 1 Assertion 오분류 방지) · cause 자동/명시 보존 · --execution 전달",
            decoded_u16 == vm_err_text
            and vm_res.get("env_error") is True
            and vm_res_assert.get("env_error") is not True
            and vm_res_ok_code.get("env_error") is not True
            and vm_res_exit3_assert.get("env_error") is not True
            and vm_res_exit127_path.get("env_error") is not True
            and vm_res_exit1_wsl_line.get("env_error") is True
            and rc_auto == 1 and rc_expl == 1
            and captured_causes == ["harness", "implementer"]
            and rc_exec == 0 and exec_extra_seen == [["--cause", "implementer"]],
            f"dec={decoded_u16!r} vm={vm_res!r} assert={vm_res_assert!r} ex3={vm_res_exit3_assert!r} ex127={vm_res_exit127_path!r} ex1={vm_res_exit1_wsl_line!r} causes={captured_causes!r} exec={exec_extra_seen!r}",
        )

    guarded("H226-47-01~03", hw47_suite)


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


if __name__ == "__main__":
    sys.exit(main())
