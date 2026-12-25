"""WO-H214 C 템플릿 · 안내 사례 (HW-7 · 8 · 9 · 12). 사례 이름은 C01 부터.

C1 스캐폴드 무시 목록 `/.venv-wsl` + pyproject norecursedirs · C2 test-design 안내(mutmut / derandomize)
C3 slice_graph check 의 레이어 경고 + 리드 문서 사전 권한 목록 · C4 G7 bandit -c pyproject.toml + [tool.bandit]
C5 docs/harness-sync.md 업그레이드 안내
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_kpi_cases import PY, ROOT, make_project  # noqa: E402

SLICES = '''[slice.WO-1]
title = "경로"
files = ["src/pkg/domain/paths.py", "src/pkg/app/x.py"]
depends = []
'''

ARCH_DOMAIN_ONLY = '''[architecture]
package = "pkg"
required_top_level = ["domain"]
checks = ["source_tree", "layers"]

[architecture.groups]
pure = ["__future__", "dataclasses", "typing"]

[architecture.layers]
"__init__.py" = ["@pure"]
"domain" = ["@pure", "pkg.domain"]
'''

ARCH_WITH_APP = ARCH_DOMAIN_ONLY + '"app" = ["@pure", "pkg.domain", "pkg.app"]\n'


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def git(p: Path, *a: str) -> None:
    subprocess.run(["git", *a], cwd=p, capture_output=True, text=True, check=True)


def put(p: Path, rel: str, text: str) -> None:
    f = p / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8", newline="\n")


def slice_project(base: Path, name: str, arch: str | None) -> Path:
    p = make_project(base, name)
    put(p, ".gitignore", "__pycache__/\nreports/\n")
    put(p, "config/slices.toml", SLICES)
    put(p, "src/pkg/domain/paths.py", "X = 1\n")
    put(p, "src/pkg/app/x.py", "Y = 1\n")
    if arch is not None:
        put(p, "config/architecture.toml", arch)
    git(p, "add", "-A")
    git(p, "commit", "-qm", "setup")
    return p


def sg_check(p: Path) -> tuple[int, str]:
    r = subprocess.run([PY, "harness/slice_graph.py", "check"], cwd=p, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode, r.stdout


def c01() -> tuple[bool, str]:
    sys.path.insert(0, str(ROOT / "adapters" / "python"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("py_adapter_h214", ROOT / "adapters" / "python" / "adapter.py")
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    tmp = Path(tempfile.mkdtemp(prefix="h214-c1-"))
    try:
        mod.scaffold(tmp, "pkg")
        lines = (tmp / ".gitignore").read_text(encoding="utf-8").splitlines()
        ok = "/.venv-wsl" in lines and ".venv-wsl/" in lines
        return ok, f"gitignore lines: {lines}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def c02() -> tuple[bool, str]:
    doc = tomllib.loads(read("adapters/python/project_template/pyproject.toml"))
    nr = doc.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("norecursedirs")
    ok = isinstance(nr, list) and ".venv-wsl" in nr and "mutants" in nr
    return ok, f"norecursedirs={nr}"


def c05() -> tuple[bool, str]:
    base = Path(tempfile.mkdtemp(prefix="h214-c3-"))
    try:
        p = slice_project(base, "warn", ARCH_DOMAIN_ONLY)
        code, out = sg_check(p)
        ok = "경고: [레이어]" in out and "src/pkg/app/x.py" in out
        return ok, f"code={code} out={out[-300:]}"
    finally:
        shutil.rmtree(base, ignore_errors=True)


def c06() -> tuple[bool, str]:
    base = Path(tempfile.mkdtemp(prefix="h214-c3-"))
    try:
        p = slice_project(base, "warn", ARCH_DOMAIN_ONLY)
        code_warn, out_warn = sg_check(p)
        p2 = slice_project(base, "layered", ARCH_WITH_APP)
        code2, out2 = sg_check(p2)
        ok = "경고: [레이어]" in out_warn and code_warn == code2 and "경고: [레이어]" not in out2
        return ok, f"warn code={code_warn} layered code={code2} out2={out2[-200:]}"
    finally:
        shutil.rmtree(base, ignore_errors=True)


def c07() -> tuple[bool, str]:
    base = Path(tempfile.mkdtemp(prefix="h214-c3-"))
    try:
        p = slice_project(base, "noarch", None)
        code, out = sg_check(p)
        return code == 0 and "경고: [레이어]" not in out, f"code={code} out={out[-200:]}"
    finally:
        shutil.rmtree(base, ignore_errors=True)


def c09() -> tuple[bool, str]:
    bad = []
    for rel in ("templates/config/gates.toml", "config/gates.toml"):
        doc = tomllib.loads(read(rel))
        found = False
        for g in doc.get("gate", []):
            if g.get("id") != "G7":
                continue
            for cmd in g.get("cmds", []):
                if cmd and cmd[0] == "bandit":
                    found = "-c" in cmd and cmd.index("-c") + 1 < len(cmd) and cmd[cmd.index("-c") + 1] == "pyproject.toml"
        if not found:
            bad.append(rel)
    return not bad, f"bandit -c pyproject.toml 없음: {bad}"


def c10() -> tuple[bool, str]:
    doc = tomllib.loads(read("adapters/python/project_template/pyproject.toml"))
    b = doc.get("tool", {}).get("bandit")
    skips_ok = isinstance(b, dict) and isinstance(b.get("skips"), list)
    deps = " ".join(doc.get("project", {}).get("optional-dependencies", {}).get("test", []))
    return skips_ok and "bandit[toml]" in deps, f"tool.bandit={b} deps={deps}"


CASES = [
    ("C01 스캐폴드 .gitignore 에 `/.venv-wsl` 과 `.venv-wsl/` 둘 다", c01),
    ("C02 템플릿 pyproject norecursedirs 에 .venv-wsl · mutants", c02),
    ("C05 slice_graph check: 레이어 밖 파일 → 경고: [레이어] + 경로", c05),
    ("C06 레이어 선언하면 경고 사라짐, 종료 코드 불변", c06),
    ("C07 architecture.toml 없음 → 경고 없음, 종료 0", c07),
    ("C09 G7 bandit 명령에 -c pyproject.toml (템플릿 · 하네스)", c09),
    ("C10 템플릿 [tool.bandit] skips 목록 + bandit[toml] 의존성", c10),
]


def main() -> int:
    results: list[tuple[str, bool, str]] = []
    for name, fn in CASES:
        try:
            good, detail = fn()
        except Exception as e:  # noqa: BLE001 — 사례 하나의 오류가 전체를 멈추지 않게
            good, detail = False, f"예외: {type(e).__name__}: {e}"
        results.append((name, bool(good), detail[-500:]))
    failed = 0
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'}  {name}")
        if not good:
            failed += 1
            print(f"      {detail}")
    print(f"\n{len(results) - failed}/{len(results)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
