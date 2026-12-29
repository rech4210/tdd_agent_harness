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
# 공유 도우미: _h214_mutation_helpers.py (병렬 실행 분할: admission / cache_a5_r5 / cache_r6_r7 / hw40 / hw47 / hw42_g0).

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


def reuse_in(g: dict) -> bool:
    return "테스트별 변이 재사용:" in g.get("detail", "")


def two_cache_runs(base_dir: Path, tests_c: str, repo: Path, tag: str, sl: str | None, mutate, *extra: str):
    """첫 실행(저장) → 커밋으로 mutate → 두 번째 실행. (r1, g1, files1, r2, g2, calls, evs)"""
    lg = base_dir / f"r5_{tag}.log"
    lg.unlink(missing_ok=True)
    env = {"FAKE_PT_LOG": str(lg)}
    r1, g1 = run_gates(repo, tests_c, sl, *extra, env=env)
    files1 = cache_files(repo)
    mutate(repo)
    r2, g2 = run_gates(repo, tests_c, sl, *extra, env=env)
    return r1, g1, files1, r2, g2, count_lines(lg), last_events(repo)


def show_cache_run(r1, g1, files1, r2, g2, calls, evs) -> str:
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


# ───────────────────────── 증분 캐시 테스트 공용 도우미 (HW-40 · HW-47) ─────────────────────────


def _make_inc_repo(base_dir: Path, name: str) -> Path:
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


def run_suite(runner_fn) -> int:
    """임시 작업 폴더 · case · guarded 를 묶어 사례 모음을 실행하고 요약을 출력한다."""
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
        runner_fn(base_dir, case, guarded)
    finally:
        shutil.rmtree(base_dir, ignore_errors=True)

    passed = sum(1 for _, ok, _ in rows if ok)
    for name, ok, detail in rows:
        mark = "PASS" if ok else "FAIL"
        extra = f" — {detail}" if not ok and detail else ""
        print(f"{mark}  {name}{extra}")
    print(f"\n{passed}/{len(rows)} 통과")
    return 0 if passed == len(rows) else 1
