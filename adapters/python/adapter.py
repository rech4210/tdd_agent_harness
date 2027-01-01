"""Python 어댑터: Core 가 모르는 Python 도구 세부를 모두 여기에 둔다.

Core(harness/) 는 이 모듈의 함수만 부른다. 다른 언어 어댑터는 같은 이름의 함수를 제공하면 된다.
도구: pytest(G2) · coverage.py JSON(G3) · mutmut(G6, Windows 에서는 WSL) · 우회 패턴(G0) · raise-message 등가 분류기(예외 메시지는 계약이 아니다)

계약 (Core ↔ Adapter)
- resolve_command(cmd) -> list[str]
- prepare_command_env(cmd, env) -> dict[str, str]     (선택) opt-in 명령 실행 환경 보강(pytest 우선순위 플러그인 주입, 기본 판정 게이트 미사용, WO-H291)
- run_priority_tests(test_args, *, plan_file, cwd=None, env=None, maxfail=1) -> CompletedProcess (선택) opt-in 빠른 실패 우선순위 테스트 실행 (WO-H291)
- stale_artifacts() -> list[str]                      실행 전 지울 도구 산출물 (저장소 루트 기준)
- read_coverage(path) -> {file: {branches_total, branches_covered, lines_total, lines_covered[, functions_total, functions_covered]}}
- mutation_config_mismatch(expected) -> str          빈 문자열이면 일치
- run_mutation(gate, run) -> {"counts": {...}} | {"error": str}
- survivor_diff(mid, run_full) -> (removed_lines, added_lines)
- equivalent(rule, removed, added) -> bool
- import_graph(src_root) -> [{file, module, imports, uses, const_member, dynamic}]   (K8, imports.py)
- GAMING_PATTERNS: list[(regex, reason) | (regex, reason, scope)]
- scaffold(root, package) -> list[str]                 (선택) init 이 부른다. 만든 파일 목록. 있는 파일은 건드리지 않는다
- doctor() -> [(name, ok, detail)]                     (선택) 도구 설치 점검
- is_test_path(rel) -> bool                            (선택) 상대 경로가 테스트 파일인지 판별 (WO-H214)
- TEST_NAME_PATTERN · ASSERT_PATTERN · QUIET_IN_TESTS  (선택) 시험 이름 · 단언 줄 모양. 시험이 약해졌는지 알리는 데 쓴다 (WO-H329)
"""

from __future__ import annotations

import json
import os
import posixpath
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from harness.paths import (
        CACHE_EXCLUDED_DOC_PATHS as _CACHE_EXCLUDED_DOC_PATHS,
        CACHE_EXCLUDED_DOC_PREFIXES as _CACHE_EXCLUDED_DOC_PREFIXES,
        cache_root as _cache_root,
        is_cache_excluded_doc as _is_cache_excluded_doc,
    )
except ImportError:
    try:
        from paths import (
            CACHE_EXCLUDED_DOC_PATHS as _CACHE_EXCLUDED_DOC_PATHS,
            CACHE_EXCLUDED_DOC_PREFIXES as _CACHE_EXCLUDED_DOC_PREFIXES,
            cache_root as _cache_root,
            is_cache_excluded_doc as _is_cache_excluded_doc,
        )
    except ImportError:
        _CACHE_EXCLUDED_DOC_PATHS = frozenset({
            "config/test_lock.json",
            "docs/HANDOFF.md",
            "docs/DECISIONS.md",
        })
        _CACHE_EXCLUDED_DOC_PREFIXES = ("work_orders/", "specs/")

        def _is_cache_excluded_doc(rel: str) -> bool:
            """변이 캐시 키에서 제외하는 비실행 운영 문서 여부 (Core paths.is_cache_excluded_doc 와 동일 규칙)."""
            norm = posixpath.normpath(rel.replace("\\", "/"))
            if norm.startswith("./"):
                norm = norm[2:]
            if norm in _CACHE_EXCLUDED_DOC_PATHS:
                return True
            return norm.endswith(".md") and any(norm.startswith(p) for p in _CACHE_EXCLUDED_DOC_PREFIXES)

        def _cache_root(root: Path | None = None) -> Path:
            """작업 트리 밖의 하네스 캐시 루트를 반환한다 (Core paths.cache_root 와 동일 규칙, WO-H214 R2-2)."""
            base = (root if root is not None else ROOT).resolve()
            if base.is_dir():
                try:
                    p = subprocess.run(
                        ["git", "rev-parse", "--git-common-dir"],
                        cwd=base,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    )
                    if p.returncode == 0:
                        raw = p.stdout.strip()
                        if raw:
                            cp = Path(raw)
                            common = cp.resolve() if cp.is_absolute() else (base / cp).resolve()
                            return common / "harness-cache"
                except OSError:
                    pass
            return base / ".harness-cache"

ROOT = Path(__file__).resolve().parents[2]


GAMING_PATTERNS: list[tuple[str, str] | tuple[str, str, str]] = [
    (r"pytest\.mark\.(skip|skipif|xfail)\b", "테스트 건너뛰기"),
    (r"@\s*mark\.(skip|skipif|xfail)\b", "테스트 건너뛰기"),
    (r"\bunittest\.skip(?:If|Unless)?\b|@\s*skip(?:If|Unless)?\b", "테스트 건너뛰기"),
    (r"pytest\.skip\(", "테스트 건너뛰기"),
    (r"pragma:\s*no\s*cover", "커버리지 제외"),
    (r"pragma:\s*no\s*mutate", "돌연변이 제외"),
    (r"#\s*type:\s*ignore", "타입 검사 무시"),
    (r"#\s*noqa", "린트 무시"),
    (r"PYTEST_CURRENT_TEST", "테스트 실행 중인지 감지 (테스트 때만 다르게 동작)"),
    (r"['\"]pytest['\"]\s+in\s+sys\.modules", "테스트 실행 중인지 감지"),
    (r"['\"]mutmut['\"]\s+in\s+sys\.modules", "변이 실행 중인지 감지 (변이 때만 다르게 동작)", "non_test"),
    (r"MUTANT_UNDER_TEST", "변이 실행 중인지 감지 (변이 때만 다르게 동작)", "non_test"),
    (r"\bexcept\s*(Exception|BaseException)?\s*:\s*(pass|\.\.\.)\s*$", "예외 삼키기"),
    (r"max_examples\s*=\s*[0-9]\b", "성질 테스트 예시 수를 한 자리로 축소"),
]


# 시험이 약해졌는지 볼 때 쓰는 모양 (harness/flow.py). 파이썬과 자바스크립트 시험을 함께 본다
TEST_NAME_PATTERN = r"""^\s*(?:(?:async\s+)?def\s+(test(?:_\w*|[A-Z]\w*))|(?:test|it)\(\s*['"`](.+?)['"`]\s*,)"""
QUIET_IN_TESTS = ("타입 검사 무시", "린트 무시", "커버리지 제외")  # 시험 파일에서는 시험을 약하게 하지 않으므로 알리지 않는다
ASSERT_PATTERN = r"^(?!\s*#)(?:(?:[^#\n]*[:;]\s*|\s*)(?:assert\b|await\s+expect\(|expect\(|assert\.\w+\(|self\.assert\w+\()|[^#\n]*\braises\()"


def resolve_command(cmd: list[str]) -> list[str]:
    """명령을 실행기 자신의 인터프리터 · 가상환경 기준으로 푼다 (Windows 에서 시스템 Python 을 잡는 문제)."""
    if cmd[0] == "python":
        return [sys.executable, *cmd[1:]]
    scripts = Path(sys.executable).parent
    for name in (cmd[0], cmd[0] + ".exe"):
        if (scripts / name).is_file():
            return [str(scripts / name), *cmd[1:]]
    return cmd


def import_graph(src_root: Path) -> list[dict]:
    from adapters.python.imports import import_graph as _graph

    return _graph(src_root)


def is_test_path(rel: str) -> bool:
    """상대 경로가 테스트 경로(tests/ 아래 또는 저장소 루트 conftest.py)인지 판별한다 (WO-H214 R6-5)."""
    if not isinstance(rel, str) or not rel:
        return False
    norm = posixpath.normpath(rel.replace("\\", "/"))
    if norm == "tests" or norm.startswith("tests/"):
        return True
    return norm == "conftest.py"


def read_coverage(path: Path) -> dict[str, dict[str, int]]:
    """coverage.py JSON → 정규화 커버리지."""
    files = json.loads(path.read_text(encoding="utf-8"))["files"]
    out: dict[str, dict[str, int]] = {}
    for name, d in files.items():
        entry = {
            "branches_total": d["summary"].get("num_branches", 0),
            "branches_covered": d["summary"].get("covered_branches", 0),
            "lines_total": d["summary"].get("num_statements", 0),
            "lines_covered": d["summary"].get("covered_lines", 0),
        }
        if "functions" in d and d["functions"] is not None:
            non_empty = [fn for fn_name, fn in d["functions"].items() if fn_name != ""]
            valid = [
                fn for fn in non_empty
                if fn.get("summary", {}).get("num_statements", 0) > 0
            ]
            entry["functions_total"] = len(valid)
            entry["functions_covered"] = sum(
                1 for fn in valid if fn.get("summary", {}).get("covered_lines", 0) > 0
            )
            excluded_names = [
                fn_name for fn_name, fn in d["functions"].items()
                if fn_name != "" and (
                    bool(fn.get("excluded_lines"))
                    or fn.get("summary", {}).get("excluded_lines", 0) > 0
                )
            ]
            if excluded_names:
                entry["functions_excluded"] = excluded_names
        out[name.replace("\\", "/")] = entry
    return out


def _is_unc_str(s: str) -> bool:
    norm = s.replace("\\", "/")
    upper = norm.upper()
    if upper.startswith(("//?/UNC/", "//./UNC/")):
        return True
    if upper.startswith(("//?/", "//./")):
        return False
    return norm.startswith("//")


def _strip_win_device_prefix(s: str) -> str:
    norm = s.replace("\\", "/")
    upper = norm.upper()
    if upper.startswith(("//?/", "//./")) and not upper.startswith(("//?/UNC/", "//./UNC/")):
        return norm[4:]
    return norm


def _is_unc_path(p: Path | str) -> bool:
    raw = str(p)
    if _is_unc_str(raw):
        return True
    upper = raw.replace("\\", "/").upper()
    if upper.startswith(("//?/", "//./")):
        return False
    if isinstance(p, Path):
        try:
            if _is_unc_str(str(p.resolve())):
                return True
        except (OSError, NotImplementedError):
            pass
    return False


def _shell_sq(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


def doctor() -> list[tuple[str, bool, str]]:
    """도구 설치 점검 (harness/doctor.py 가 부른다). 판정이 아니라 환경 확인이다."""
    import importlib.util

    try:
        import i18n as _i18n

        _t = _i18n.t
    except Exception:
        _t = lambda ko, _en: ko  # noqa: E731

    out: list[tuple[str, bool, str]] = []
    for mod in ("pytest", "hypothesis", "pytest_cov", "pytest_timeout"):
        out.append((_t(f"Python 모듈 {mod}", f"Python module {mod}"), importlib.util.find_spec(mod) is not None, ""))
    scripts = Path(sys.executable).parent
    for tool in ("mypy", "xenon", "bandit"):
        found_local = any((scripts / n).is_file() for n in (tool, tool + ".exe"))
        if found_local:
            out.append((_t(f"도구 {tool}", f"Tool {tool}"), True, str(scripts)))
        else:
            found_path = shutil.which(tool)
            if found_path:
                out.append((_t(f"도구 {tool}", f"Tool {tool}"), True, found_path))
            else:
                out.append((_t(f"도구 {tool}", f"Tool {tool}"), False, f"{scripts}, PATH"))
    return out


TEMPLATE = Path(__file__).resolve().parent / "project_template"
GITIGNORE = [
    "__pycache__/", "*.pyc", ".pytest_cache/", ".hypothesis/", ".coverage", "mutants/", ".venv/", ".venv-wsl/",
    "/.venv-wsl", "*.egg-info/", "reports/coverage.json", "reports/junit*.xml", "reports/g0_report.json",
]


def scaffold(root: Path, package: str) -> list[str]:
    """새 프로젝트 골격 (harness/init.py 가 부른다). 있는 파일은 건드리지 않는다."""
    if not package.isidentifier():
        raise ValueError(f"Python 패키지 이름이 아니다: {package}")
    files = {
        "pyproject.toml": (TEMPLATE / "pyproject.toml").read_text(encoding="utf-8").replace("<package>", package),
        f"src/{package}/__init__.py": "",
        f"src/{package}/domain/__init__.py": "",
        "tests/__init__.py": "",
        "tests/unit/__init__.py": "",
    }
    made = []
    for rel, text in files.items():
        path = root / rel
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
            made.append(rel)
    ignore = root / ".gitignore"
    have = ignore.read_text(encoding="utf-8").splitlines() if ignore.exists() else []
    add = [line for line in GITIGNORE if line not in have]
    if add:
        ignore.write_text("\n".join(have + add) + "\n", encoding="utf-8", newline="\n")
        made.append(".gitignore")
    return made


def mutation_config_draft(files: list[str], tests: list[str]) -> dict:
    """새 슬라이스 초안의 변이 도구 설정 (new_slice.py, WO-H46)."""
    return {
        "source_paths": list(files),
        "pytest_add_cli_args_test_selection": list(tests),
    }


def slice_override_draft(files: list[str], tests: list[str]) -> dict:
    """새 슬라이스 초안의 게이트 덮어쓰기 설정 (new_slice.py, WO-H53)."""
    package = ""
    if files:
        parts = files[0].replace("\\", "/").split("/")
        if parts[0] == "src" and len(parts) > 1:
            package = parts[1]
        else:
            package = parts[0]
    return {
        "G2": {
            "cmd": [
                "python",
                "-m",
                "pytest",
                "-q",
                *tests,
                f"--cov={package}",
                "--cov-branch",
                "--cov-report=json:reports/coverage.json",
                "--hypothesis-seed=0",
                "--junit-xml=reports/junit.xml",
            ],
        },
        "G3": {
            "min_branch_percent": {f: 100 for f in files},
            "min_function_percent": {f: 100 for f in files},
        },
    }

