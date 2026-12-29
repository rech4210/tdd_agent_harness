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
- survivors(run_full) -> list[str]                    생존 변이 ID
- survivor_diff(mid, run_full) -> (removed_lines, added_lines)
- equivalent(rule, removed, added) -> bool
- import_graph(src_root) -> [{file, module, imports, uses, const_member, dynamic}]   (K8, imports.py)
- GAMING_PATTERNS: list[(regex, reason) | (regex, reason, scope)]
- wrap_mutation(cmd, env) -> list[str]
- scaffold(root, package) -> list[str]                 (선택) init 이 부른다. 만든 파일 목록. 있는 파일은 건드리지 않는다
- doctor() -> [(name, ok, detail)]                     (선택) 도구 설치 점검
- derive_slice_mutation_config(sl, gate=None) -> dict  (선택) 슬라이스 선언에서 변이 대상 설정 자동 도출 (WO-H208)
- render_mutation_config(expected) -> (block, warn)    (선택) 붙여 넣을 변이 설정 TOML 블록 인쇄 (WO-H208)
- preflight_link_dirs() -> list[str]                   (선택) 격리 사전 게이트 사본에 연결할 도구 환경 폴더 (WO-H209)
- cache_ignore_names() -> list[str]                    (선택) 재사용 키 계산에서 제외할 도구 캐시 폴더 이름 (WO-H214)
- tool_config_files() -> list[str]                     (선택) 변이 설정을 담은 도구 설정 파일 경로 (WO-H214)
- cache_identity() -> str                              (선택) 재사용 키에 포함할 도구 판 식별자 (WO-H214)
- is_test_path(rel) -> bool                            (선택) 상대 경로가 테스트 파일인지 판별 (WO-H214)
- mutation_run_summary(gate) -> {"all_mutants": set[str], "detected_mutants": set[str]} | None (선택) 본 변이 실행의 변이 ID · 잡힌 변이 집합 (WO-H214 R6-6)
- collect_survived_mutants(gate) -> list[dict]          (선택) 생존 변이 정규화 메타 목록 (WO-H227 HW-42)
- collect_mutation_cost_diagnostics(gate, ...) -> dict  (선택) G6 비차단 변이 비용 진단 수집 (WO-H313)
"""

from __future__ import annotations

import ast
import difflib
import fnmatch
import hashlib
import inspect
import json
import math
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import textwrap
import time
import tomllib
import uuid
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
PYPROJECT = ROOT / "pyproject.toml"
_ACTIVE_MUTATION_WORKDIR: Path | None = None
_ACTIVE_WSL_STAGING: dict | None = None
_WSL_MUTMUT_STAGE_BASE = "/tmp/agent-harness-mutmut"
_WSL_VENV_STAGE_BASE = "/tmp/agent-harness-venv"
_WSL_VENV_META_FILE = ".agent_harness_env.json"
_WSL_VENV_SCHEMA = 1
_WSL_LOCKFILE_CANDIDATES = (
    "uv.lock",
    "poetry.lock",
    "pdm.lock",
    "Pipfile.lock",
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-test.txt",
)

SOURCE_SUFFIXES = (".py",)  # 우회 패턴을 적용할 파일 (C1)
LOCK_EXCLUDE_PARTS = ("__pycache__", ".hypothesis", ".pytest_cache")  # 잠금에서 뺄 도구 산출물 (C2)

GAMING_PATTERNS: list[tuple[str, str] | tuple[str, str, str]] = [
    (r"pytest\.mark\.(skip|skipif|xfail)\b", "테스트 건너뛰기"),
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


def resolve_command(cmd: list[str]) -> list[str]:
    """명령을 실행기 자신의 인터프리터 · 가상환경 기준으로 푼다 (Windows 에서 시스템 Python 을 잡는 문제)."""
    if cmd[0] == "python":
        return [sys.executable, *cmd[1:]]
    scripts = Path(sys.executable).parent
    for name in (cmd[0], cmd[0] + ".exe"):
        if (scripts / name).is_file():
            return [str(scripts / name), *cmd[1:]]
    return cmd


PRIORITY_PLUGIN_DIR = Path(__file__).resolve().parent / "pytest_plugins"


def _is_pytest_command(cmd: list[str]) -> bool:
    if not isinstance(cmd, list) or not cmd:
        return False
    return _pytest_arg_start([str(x) for x in cmd]) is not None


def _has_python_isolated_flag(tokens: list[str]) -> bool:
    """python -I / -E 등 PYTHONPATH 를 무시하는 격리 인터프리터 옵션이 있는지 확인한다."""
    if not tokens:
        return False
    first_base = Path(tokens[0].replace("\\", "/")).name.lower()
    is_py_launcher = first_base in ("py", "py.exe") or first_base.startswith("python")
    if not is_py_launcher:
        return False
    idx = 1
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "-m" or tok.lower().startswith("-m"):
            return False
        if not tok.startswith("-") or tok == "-" or tok == "--":
            return False
        if tok.startswith("--"):
            if tok in _PY_INTERP_VALUE_OPTS and "=" not in tok:
                idx += 2
            else:
                idx += 1
            continue
        if first_base in ("py", "py.exe") and len(tok) >= 2 and tok[1].isdigit():
            idx += 1
            continue
        if "=" in tok:
            idx += 1
            continue
        if tok in _PY_INTERP_VALUE_OPTS:
            idx += 2
            continue
        for ch in tok[1:]:
            if ch in ("W", "X"):
                break
            if ch in ("I", "E"):
                return True
        idx += 1
    return False


def prepare_command_env(cmd: list[str], env: dict[str, str]) -> dict[str, str]:
    """opt-in pytest 실행에 HARNESS_TEST_PRIORITY_FILE 이 유효한 파일로 주어지면 우선순위 플러그인을 주입한다 (WO-H291).

    - 기본 판정 게이트 경로는 HARNESS_TEST_PRIORITY_FILE 을 설정하지 않으므로 이 경로를 타지 않는다.
    - 플러그인 전용 디렉터리(adapters/python/pytest_plugins)만 PYTHONPATH 끝에 추가(append)해 사용자 모듈을 가리지 않는다.
    - python -I / -E 등 PYTHONPATH 가 무시되는 격리 실행이나 플러그인 파일 부재 시 주입을 건너뛴다(fail-open).
    """
    out = dict(env) if isinstance(env, dict) else {}
    if not _is_pytest_command(cmd):
        return out
    tokens = [str(x) for x in cmd]
    if _has_python_isolated_flag(tokens):
        return out
    plan_file = str(out.get("HARNESS_TEST_PRIORITY_FILE") or "").strip()
    if not plan_file:
        return out
    try:
        if not Path(plan_file).is_file():
            return out
        if not (PRIORITY_PLUGIN_DIR / "pytest_priority_plugin.py").is_file():
            return out
    except OSError:
        return out

    plugin_dir = str(PRIORITY_PLUGIN_DIR)
    prev_pp = out.get("PYTHONPATH", "")
    pp_parts = [p for p in prev_pp.split(os.pathsep) if p]
    if plugin_dir not in pp_parts:
        pp_parts.append(plugin_dir)
    out["PYTHONPATH"] = os.pathsep.join(pp_parts)

    prev_pl = out.get("PYTEST_PLUGINS", "")
    pl_parts = [p.strip() for p in prev_pl.split(",") if p.strip()]
    if "pytest_priority_plugin" not in pl_parts:
        pl_parts.append("pytest_priority_plugin")
    out["PYTEST_PLUGINS"] = ",".join(pl_parts)
    return out


def run_priority_pytest(
    pytest_args: list[str] | None = None,
    *,
    plan_file: str | Path,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    maxfail: int | None = 1,
) -> subprocess.CompletedProcess[str]:
    """명시적 opt-in 빠른 실패(fast-fail) 우선순위 순서로 pytest 를 실행한다 (기본 판정 게이트 미사용)."""
    args = [str(a) for a in pytest_args] if pytest_args else []
    has_fail_opt = any(
        a in ("-x", "--exitfirst") or a == "--maxfail" or a.startswith("--maxfail=")
        for a in args
    )
    if maxfail is not None and maxfail > 0 and not has_fail_opt:
        if maxfail == 1:
            args = ["-x", *args]
        else:
            args = [f"--maxfail={maxfail}", *args]
    cmd = resolve_command(["python", "-m", "pytest", *args])
    base_env = dict(os.environ if env is None else env)
    base_env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    base_env.setdefault("PYTHONUTF8", "1")
    base_env["HARNESS_TEST_PRIORITY_FILE"] = str(Path(plan_file))
    run_env = prepare_command_env(cmd, base_env)
    work_dir = Path(cwd) if cwd is not None else ROOT
    return subprocess.run(
        cmd,
        cwd=work_dir,
        env=run_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def run_priority_tests(
    test_args: list[str] | None = None,
    *,
    plan_file: str | Path,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    maxfail: int | None = 1,
) -> subprocess.CompletedProcess[str]:
    """Core 언어 중립 호출용 opt-in 우선순위 테스트 실행기 래퍼."""
    return run_priority_pytest(
        test_args,
        plan_file=plan_file,
        cwd=cwd,
        env=env,
        maxfail=maxfail,
    )


def import_graph(src_root: Path) -> list[dict]:
    from adapters.python.imports import import_graph as _graph

    return _graph(src_root)


def stale_artifacts() -> list[str]:
    return [".coverage", "mutants"]


def preflight_link_dirs() -> list[str]:
    """격리 사전 게이트(preflight_gates.py) 사본에 읽기용으로 연결할 도구 실행 환경 폴더 (WO-H209)."""
    return [".venv-wsl"]


def cache_ignore_names() -> list[str]:
    """재사용 키의 작업 트리 검사에서 제외할 도구 캐시 폴더 이름 (WO-H214)."""
    return [".pytest_cache", ".hypothesis", ".mypy_cache", ".ruff_cache", "__pycache__", "mutants", ".venv", ".venv-wsl"]


def tool_config_files() -> list[str]:
    """변이 설정을 담은 도구 설정 파일 경로 (재사용 키 포함 · C6 lead/사람 소유 허용, WO-H214)."""
    return ["pyproject.toml"]


def cache_identity() -> str:
    """재사용 키에 포함할 도구 판 식별자 (WO-H214 R5-1)."""
    try:
        import importlib.metadata
    except Exception:
        return ""
    versions: list[str] = []
    for pkg in ("mutmut", "pytest"):
        try:
            ver = importlib.metadata.version(pkg)
            versions.append(ver if isinstance(ver, str) else "")
        except Exception:
            versions.append("")
    if not any(versions):
        return ""
    return f"mutmut={versions[0]};pytest={versions[1]}"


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


def _to_wsl_path(p: Path) -> str:
    raw = str(p)
    if raw.startswith("/mnt/") or _is_unc_path(raw):
        return raw.replace("\\", "/")
    stripped = _strip_win_device_prefix(raw)
    # POSIX 시험에서 가짜 Windows 경로(Path("C:/..."))를 넘길 때 resolve() 로 현재 폴더가 붙지 않게 한다.
    s = stripped if (len(stripped) >= 2 and stripped[1] == ":" and stripped[0].isalpha()) else _strip_win_device_prefix(str(p.resolve()))
    if len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        rest = s[2:].replace("\\", "/")
        if not rest.startswith("/"):
            rest = "/" + rest
        return f"/mnt/{s[0].lower()}{rest}"
    return s.replace("\\", "/")


def _shell_sq(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


def wrap_mutation(cmd: list[str], env: dict[str, str], workdir: Path | None = None) -> list[str]:
    """mutmut 은 Windows 를 지원하지 않는다. Windows 에서는 같은 작업 트리를 WSL 의 .venv-wsl 로 돌린다.
    WSL 은 Windows 환경변수를 넘겨받지 않으므로 env 를 명령 앞에 붙인다."""
    if os.name != "nt" or not cmd:
        return cmd
    if _is_unc_path(ROOT) or (workdir is not None and _is_unc_path(workdir)):
        bad = workdir if (workdir is not None and _is_unc_path(workdir)) else ROOT
        raise ValueError(f"네트워크 경로(\\\\server)에서는 WSL 변이 명령을 실행할 수 없습니다: {bad}")
    environ = getattr(os, "environ", None)
    if environ is not None and hasattr(environ, "setdefault"):
        environ.setdefault("WSL_UTF8", "1")
    root_wsl = _to_wsl_path(ROOT)
    pairs = " ".join(f"{k}={_shell_sq(v)}" for k, v in env.items())
    prefix = f"env {pairs} " if pairs else ""
    rest_args = "".join(f" {_shell_sq(arg)}" for arg in cmd[1:])
    if workdir is None or workdir == ROOT:
        bin_cmd = _shell_sq(f".venv-wsl/bin/{cmd[0]}")
        return ["wsl", "-e", "bash", "-c", f"cd {_shell_sq(root_wsl)} && {prefix}{bin_cmd}{rest_args}"]
    work_wsl = _to_wsl_path(workdir)
    bin_cmd = _shell_sq(f"{root_wsl}/.venv-wsl/bin/{cmd[0]}")
    return [
        "wsl",
        "-e",
        "bash",
        "-c",
        f"cd {_shell_sq(work_wsl)} && {prefix}{bin_cmd}{rest_args}",
    ]


def _toml_str(s: str) -> str:
    """TOML 기본 문자열. 제어 문자와 DEL(U+007F)은 \\uXXXX — JSON 은 DEL 을 그대로 두어 TOML 이 거부한다 (r1 F02)."""
    out = []
    for ch in s:
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else _toml_str(key)


def _same_toml(a: object, b: object) -> bool:
    """TOML 값 동등 — 타입까지 같아야 한다. 파이썬은 0 == False · 4.0 == 4 · [1] == [True] 라 그냥 == 면
    불일치를 놓쳐 거짓 통과한다 (r1 F04)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_same_toml(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same_toml(a[k], b[k]) for k in a)
    if isinstance(a, float) and math.isnan(a):
        return math.isnan(b)  # TOML nan 은 양쪽 nan 이면 같은 설정 (r2 N03)
    return a == b


def _toml_value(value: object) -> str:
    """TOML 값 하나 (붙여 넣으면 tomllib 로 같은 값 · 같은 타입으로 읽혀야 한다)."""
    import datetime as _dt

    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return _toml_str(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()  # TOML 날짜 · 시각 리터럴(따옴표 없음) (r1 F03)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items()) + " }"
    return _toml_str(str(value))


def mutation_config_mismatch(expected: dict) -> str:
    """슬라이스가 요구하는 mutmut 설정과 pyproject 가 다르면 이유와 고칠 내용을, 같으면 빈 문자열.

    WO-H199 (인계 C2 ①, 사용자 결정 "나"): 판정 때 자동 주입은 하지 않는다 — pyproject 는 사람 소유(H10)이고 이 대조가
    그 신뢰 구조다. 대신 붙여 넣을 [tool.mutmut] 표 전체를 출력한다(슬라이스 밖 기존 키는 그대로)."""
    problem = ""
    actual: dict = {}
    try:
        tool = tomllib.loads(PYPROJECT.read_text(encoding="utf-8")).get("tool", {})
        actual = tool.get("mutmut", {}) if isinstance(tool, dict) else None  # r1 F01: tool = 1 같은 비-표
        if not isinstance(actual, dict):
            problem, actual = "[tool] 또는 [tool.mutmut] 이 표가 아니다", {}
    except FileNotFoundError:
        problem = f"{PYPROJECT.name} 이 없다"
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        problem = f"{PYPROJECT.name} 을 읽을 수 없다 ({e.__class__.__name__}: {e}) — 아래 표를 넣기 전에 파일을 먼저 고친다"
    diffs = [f"  {k}: pyproject={actual.get(k)!r}, 슬라이스={v!r}" for k, v in expected.items()
             if k not in actual or not _same_toml(actual[k], v)]
    if not problem and not diffs:
        return ""
    merged = {**actual, **expected}
    block = "[tool.mutmut]\n" + "\n".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in merged.items())
    head = problem or f"{PYPROJECT.name} 의 [tool.mutmut] 이 슬라이스와 다르다"
    # r1 F05: 기존 표를 못 읽었으면 '그대로 두었다' 고 쓰지 않는다
    kept = ("슬라이스 밖 키는 그대로 두었다" if not problem
            else "기존 [tool.mutmut] 를 읽지 못해 슬라이스 값만 담았다 — 기존 키는 직접 옮긴다")
    sub = [k for k, v in merged.items() if isinstance(v, dict)]
    note = (f"\n주의: 하위 표({', '.join(f'[tool.mutmut.{_toml_key(k)}]' for k in sub)}) 절이 따로 있으면 그 절은 지운다"
            "(아래 표에 인라인으로 들어 있다)" if sub else "")  # r1 F06
    return (f"{head}. pyproject 는 사람 소유(H10) — 사람이 고친 뒤 다시 실행한다:\n" + "\n".join(diffs)
            + f"\n고칠 내용 — {PYPROJECT.name} 의 [tool.mutmut] 표 전체를 아래로 바꾼다({kept}):{note}\n"
            + block + "\n")


_PYTEST_SHORT_VALUE_CHARS = frozenset("mkcopWrn")
_PYTEST_VALUE_OPTS = frozenset({
    "-m", "-k", "-c", "-o", "-p", "-W", "-r", "-n",
    "--assert", "--basetemp", "--capture", "--code-highlight", "--color", "--confcutdir",
    "--cov", "--cov-config", "--cov-context", "--cov-fail-under", "--cov-report",
    "--deselect", "--dist", "--doctest-glob", "--durations", "--durations-min",
    "--hypothesis-profile", "--hypothesis-seed", "--hypothesis-verbosity",
    "--ignore", "--ignore-glob", "--import-mode",
    "--junit-prefix", "--junit-xml", "--junitxml",
    "--last-failed-no-failures", "--lfnf",
    "--log-cli-date-format", "--log-cli-format", "--log-cli-level",
    "--log-date-format", "--log-file", "--log-file-date-format", "--log-file-format", "--log-file-level",
    "--log-format", "--log-level",
    "--maxfail", "--numprocesses", "--override-ini", "--pastebin", "--pythonwarnings",
    "--rootdir", "--show-capture", "--tb", "--timeout", "--timeout-method", "--verbosity",
})
_PY_INTERP_VALUE_OPTS = frozenset({"-W", "-X", "--check-hash-based-pycs"})
_PLACEHOLDER_RE = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")


def _norm_target_path(raw: str) -> str:
    s = raw.strip()
    if not s:
        return ""
    path_part, sep, node_part = s.partition("::")
    norm_p = path_part.replace("\\", "/").strip()
    while "//" in norm_p:
        norm_p = norm_p.replace("//", "/")
    if len(norm_p) > 1 and norm_p.endswith("/"):
        norm_p = norm_p.rstrip("/")
    return f"{norm_p}{sep}{node_part}" if sep else norm_p


def _python_cli_arg_start(
    tokens: list[str],
    direct_bins: tuple[str, ...],
    module_names: tuple[str, ...],
) -> int | None:
    if not tokens:
        return None
    first_base = Path(tokens[0].replace("\\", "/")).name.lower()
    if first_base in direct_bins:
        return 1
    is_py_launcher = first_base in ("py", "py.exe") or first_base.startswith("python")
    if not is_py_launcher:
        return None
    idx = 1
    mod_flags = tuple(f"-m{m}" for m in module_names)
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "-m":
            if idx + 1 < len(tokens) and tokens[idx + 1].lower() in module_names:
                return idx + 2
            return None
        if tok.lower() in mod_flags:
            return idx + 1
        if not tok.startswith("-") or tok == "-":
            return None
        if "=" in tok:
            idx += 1
        elif tok in _PY_INTERP_VALUE_OPTS:
            idx += 2
        else:
            idx += 1
    return None


def _pytest_arg_start(tokens: list[str]) -> int | None:
    return _python_cli_arg_start(
        tokens,
        ("pytest", "pytest.exe", "py.test", "py.test.exe"),
        ("pytest", "py.test"),
    )


def _gate_uses_mutmut(gate: dict | None) -> bool:
    """변이 게이트 명령이 mutmut 실행기인지 확인한다 (gate 미지정 시 기본 도출 허용)."""
    if not isinstance(gate, dict):
        return True
    run_cmd = gate.get("run")
    if not isinstance(run_cmd, list) or not run_cmd:
        return True
    tokens = [str(x) for x in run_cmd]
    return _python_cli_arg_start(tokens, ("mutmut", "mutmut.exe"), ("mutmut",)) is not None


def _short_opt_step(tok: str) -> int:
    """단일 하이픈 단축 옵션(-q, -qm, -vk, -rA, -Wignore 등)이 소비할 토큰 수(1 또는 2)."""
    chars = tok[1:]
    for idx, ch in enumerate(chars):
        if ch in _PYTEST_SHORT_VALUE_CHARS:
            return 2 if idx == len(chars) - 1 else 1
    return 1


def _extract_pytest_targets_from_cmd(cmd: object) -> list[str]:
    if not isinstance(cmd, list) or not all(isinstance(x, str) for x in cmd):
        return []
    tokens = [str(x) for x in cmd]
    start = _pytest_arg_start(tokens)
    if start is None:
        return []
    targets: list[str] = []
    i = start
    after_sep = False
    while i < len(tokens):
        tok = tokens[i]
        if not after_sep and tok == "--":
            after_sep = True
            i += 1
            continue
        if not after_sep and tok.startswith("-") and tok != "-":
            if "=" in tok:
                i += 1
            elif tok.startswith("--"):
                i += 2 if tok in _PYTEST_VALUE_OPTS else 1
            else:
                i += _short_opt_step(tok)
            continue
        if not _PLACEHOLDER_RE.search(tok):
            norm = _norm_target_path(tok)
            if norm and norm not in targets:
                targets.append(norm)
        i += 1
    return targets


def derive_slice_mutation_config(sl: dict, gate: dict | None = None) -> dict:
    """슬라이스 선언([slice.<ID>] 의 files · tests · override.G2)에서 mutmut 대상 설정을 자동 도출한다 (WO-H208).

    gate 가 주어졌을 때 mutmut 이 아닌 사용자 정의 실행기(예: python fake_mut.py)면 [tool.mutmut] 자동 도출을 강제하지 않는다."""
    if not isinstance(sl, dict) or not _gate_uses_mutmut(gate):
        return {}
    derived: dict = {}

    files_raw = sl.get("files")
    if isinstance(files_raw, list):
        src_paths: list[str] = []
        for item in files_raw:
            if isinstance(item, str):
                norm = _norm_target_path(item)
                if norm and norm not in src_paths:
                    src_paths.append(norm)
        if src_paths:
            derived["source_paths"] = src_paths

    test_paths: list[str] = []
    if "tests" in sl and isinstance(sl["tests"], list):
        for item in sl["tests"]:
            if isinstance(item, str):
                norm = _norm_target_path(item)
                if norm and norm not in test_paths:
                    test_paths.append(norm)
    if test_paths:
        derived["pytest_add_cli_args_test_selection"] = test_paths
    else:
        ovr = sl.get("override")
        g2_ovr = ovr.get("G2") if isinstance(ovr, dict) else None
        if isinstance(g2_ovr, dict):
            cmd_lists: list[object] = []
            cmds_val = g2_ovr.get("cmds")
            if isinstance(cmds_val, list) and cmds_val:
                cmd_lists.extend(cmds_val)
            elif isinstance(g2_ovr.get("cmd"), list):
                cmd_lists.append(g2_ovr["cmd"])
            extracted: list[str] = []
            for c in cmd_lists:
                for t in _extract_pytest_targets_from_cmd(c):
                    if t not in extracted:
                        extracted.append(t)
            if extracted:
                derived["pytest_add_cli_args_test_selection"] = extracted

    return derived


def derive_slice_test_scope(sl: dict) -> list[str]:
    """슬라이스 선언에서 테스트 범위(파일 · 디렉터리 · nodeid)를 도출한다 (WO-H214 A3)."""
    if not isinstance(sl, dict):
        return []
    out: list[str] = []

    tests_raw = sl.get("tests")
    if isinstance(tests_raw, list):
        for item in tests_raw:
            if isinstance(item, str):
                norm = _norm_target_path(item)
                if norm and norm not in out:
                    out.append(norm)
        if out:
            return out

    mc = sl.get("mutation_config")
    if isinstance(mc, dict):
        sel_raw = mc.get("pytest_add_cli_args_test_selection")
        if isinstance(sel_raw, list):
            for item in sel_raw:
                if isinstance(item, str):
                    norm = _norm_target_path(item)
                    if norm and norm not in out:
                        out.append(norm)
            if out:
                return out

    ovr = sl.get("override")
    g2_ovr = ovr.get("G2") if isinstance(ovr, dict) else None
    if isinstance(g2_ovr, dict):
        cmd_lists: list[object] = []
        cmds_val = g2_ovr.get("cmds")
        if isinstance(cmds_val, list) and cmds_val:
            cmd_lists.extend(cmds_val)
        elif isinstance(g2_ovr.get("cmd"), list):
            cmd_lists.append(g2_ovr["cmd"])
        for c in cmd_lists:
            for t in _extract_pytest_targets_from_cmd(c):
                if t not in out:
                    out.append(t)

    return out


_TOML_HEADER_RE = re.compile(r"^\s*\[")
_MUTMUT_HEADER_RE = re.compile(r"""^\s*\[{1,2}\s*tool\.(?:mutmut|"mutmut"|'mutmut')(?:\s*\]|\.)""")
_WORKDIR_SKIP_TOP = frozenset({
    ".git",
    ".harness-cache",
    "reports",
    "mutants",
    ".venv",
    ".venv-wsl",
    "__pycache__",
    ".pytest_cache",
    ".hypothesis",
    ".mypy_cache",
    ".jobs",
})
_WORKDIR_SKIP_TOP_DIRS = frozenset({"dist", "build"})


def _is_workdir_skip_top(
    name: str,
    *,
    is_dir: bool = False,
    is_symlink: bool = False,
    include_build_logs: bool = False,
) -> bool:
    if name in _WORKDIR_SKIP_TOP:
        return True
    if is_dir and not is_symlink and name.endswith(".egg-info"):
        return True
    if not is_dir and (name == ".coverage" or name.startswith(".coverage.")):
        return True
    if include_build_logs and not is_symlink:
        if is_dir and name in _WORKDIR_SKIP_TOP_DIRS:
            return True
        if not is_dir and name.endswith(".log"):
            return True
    return False


_WORKDIR_IGNORE_NAMES = (
    "__pycache__", "*.pyc", ".pytest_cache", ".hypothesis", ".mypy_cache", "*.egg-info"
)
_WORKDIR_IGNORE_PATTERNS = shutil.ignore_patterns(*_WORKDIR_IGNORE_NAMES)


def _scan_toml_multiline_state(line: str, in_ml: str | None) -> str | None:
    i = 0
    n = len(line)
    in_single: str | None = None
    while i < n:
        if in_ml is not None:
            if in_ml == '"""' and line[i] == "\\":
                i += 2
                continue
            if line.startswith(in_ml, i):
                in_ml = None
                i += 3
                continue
            i += 1
            continue
        if in_single is not None:
            if in_single == '"' and line[i] == "\\":
                i += 2
                continue
            if line[i] == in_single:
                in_single = None
            i += 1
            continue
        ch = line[i]
        if ch == "#":
            break
        if line.startswith('"""', i):
            in_ml = '"""'
            i += 3
            continue
        if line.startswith("'''", i):
            in_ml = "'''"
            i += 3
            continue
        if ch in ('"', "'"):
            in_single = ch
        i += 1
    return in_ml


def _strip_mutmut_sections(text: str) -> str:
    """TOML 원문에서 [tool.mutmut] / [tool.mutmut.*] / [[tool.mutmut*]] 절을 제거한다."""
    out: list[str] = []
    skipping = False
    in_ml: str | None = None
    for line in text.splitlines(keepends=True):
        if in_ml is None and _TOML_HEADER_RE.match(line):
            skipping = bool(_MUTMUT_HEADER_RE.match(line))
        in_ml = _scan_toml_multiline_state(line, in_ml)
        if not skipping:
            out.append(line)
    return "".join(out)


def _dump_toml_fallback(doc: dict) -> str:
    """비정형 TOML 입력에 대한 최소 직렬화 폴백."""
    lines: list[str] = []
    tables: list[tuple[str, dict]] = []
    for k, v in doc.items():
        if isinstance(v, dict):
            tables.append((k, v))
        else:
            lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
    for tk, tv in tables:
        if tk == "tool":
            scalars = [(sk, sv) for sk, sv in tv.items() if not isinstance(sv, dict)]
            subtabs = [(sk, sv) for sk, sv in tv.items() if isinstance(sv, dict)]
            if scalars:
                if lines:
                    lines.append("")
                lines.append("[tool]")
                for sk, sv in scalars:
                    lines.append(f"{_toml_key(sk)} = {_toml_value(sv)}")
            for sk, sv in subtabs:
                if lines:
                    lines.append("")
                lines.append(f"[tool.{_toml_key(sk)}]")
                for mk, mv in sv.items():
                    lines.append(f"{_toml_key(mk)} = {_toml_value(mv)}")
        else:
            if lines:
                lines.append("")
            lines.append(f"[{_toml_key(tk)}]")
            for sk, sv in tv.items():
                lines.append(f"{_toml_key(sk)} = {_toml_value(sv)}")
    return "\n".join(lines) + "\n"


def _build_injected_pyproject(src_pyproject: Path, injected: dict) -> str:
    """원본 pyproject.toml 은 건드리지 않고 [tool.mutmut] 만 슬라이스 값으로 병합한 텍스트를 만든다 (WO-H214 A1)."""
    actual: dict = {}
    raw_text = ""
    parsed_src: dict | None = None
    if src_pyproject.is_file():
        raw_text = src_pyproject.read_text(encoding="utf-8")
        try:
            doc = tomllib.loads(raw_text)
            if isinstance(doc, dict):
                parsed_src = doc
                tool = doc.get("tool", {})
                if isinstance(tool, dict) and isinstance(tool.get("mutmut"), dict):
                    actual = dict(tool["mutmut"])
        except tomllib.TOMLDecodeError:
            parsed_src = None

    merged = {**actual, **injected}
    mutmut_block = (
        "[tool.mutmut]\n"
        + "\n".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in merged.items())
        + "\n"
    )

    if parsed_src is not None:
        stripped = _strip_mutmut_sections(raw_text)
        sep = "" if (not stripped or stripped.endswith("\n")) else "\n"
        lead_blank = "\n" if stripped.strip() else ""
        candidate = stripped + sep + lead_blank + mutmut_block
        try:
            chk = tomllib.loads(candidate)
            chk_tool = chk.get("tool") if isinstance(chk, dict) else None
            if isinstance(chk_tool, dict) and _same_toml(chk_tool.get("mutmut"), merged):
                return candidate
        except tomllib.TOMLDecodeError:
            pass

        rebuilt = dict(parsed_src)
        tool_tbl = dict(rebuilt["tool"]) if isinstance(rebuilt.get("tool"), dict) else {}
        tool_tbl["mutmut"] = merged
        rebuilt["tool"] = tool_tbl
        fallback = _dump_toml_fallback(rebuilt)
        chk2 = tomllib.loads(fallback)
        if isinstance(chk2.get("tool"), dict) and _same_toml(chk2["tool"].get("mutmut"), merged):
            return fallback
        raise ValueError("주입한 pyproject.toml 검증 실패")

    chk_only = tomllib.loads(mutmut_block)
    if not (isinstance(chk_only.get("tool"), dict) and _same_toml(chk_only["tool"].get("mutmut"), merged)):
        raise ValueError("주입한 [tool.mutmut] 검증 실패")
    return mutmut_block


def _prepare_injected_workdir(gate: dict) -> Path:
    """git 공용 폴더의 harness-cache/mutation/<slice>(비-git 은 .harness-cache)에 작업 트리 사본과 주입된 pyproject.toml 을 준비한다 (WO-H214 A1/A2 · R2-2)."""
    raw_name = str(gate.get("per_test_slice") or "slice")
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).strip("._") or "slice"
    work_root = _cache_root(ROOT) / "mutation" / safe_name
    shutil.rmtree(work_root, ignore_errors=True)
    work_root.mkdir(parents=True, exist_ok=True)

    for entry in ROOT.iterdir():
        entry_is_symlink = entry.is_symlink()
        entry_real_dir = entry.is_dir() and not entry_is_symlink
        if _is_workdir_skip_top(
            entry.name,
            is_dir=entry_real_dir,
            is_symlink=entry_is_symlink,
            include_build_logs=True,
        ):
            continue
        dst = work_root / entry.name
        if entry.is_symlink():
            try:
                os.symlink(os.readlink(entry), dst)
            except OSError:
                if entry.is_dir():
                    shutil.copytree(entry, dst, ignore=_WORKDIR_IGNORE_PATTERNS)
                elif entry.is_file():
                    shutil.copy2(entry, dst)
        elif entry.is_dir():
            shutil.copytree(entry, dst, ignore=_WORKDIR_IGNORE_PATTERNS, symlinks=True)
        elif entry.is_file():
            shutil.copy2(entry, dst)

    injected_text = _build_injected_pyproject(ROOT / "pyproject.toml", gate["inject_tool_config"])
    (work_root / "pyproject.toml").write_text(injected_text, encoding="utf-8", newline="\n")
    return work_root


def _active_staging_for(work_root: Path, gate: dict | None = None) -> dict | None:
    if isinstance(gate, dict):
        st = gate.get("_wsl_staging")
        if isinstance(st, dict) and st.get("ext4_workdir") and st.get("ext4_venv"):
            return st
    if (
        isinstance(_ACTIVE_WSL_STAGING, dict)
        and _ACTIVE_WSL_STAGING.get("ext4_workdir")
        and _ACTIVE_WSL_STAGING.get("ext4_venv")
        and _ACTIVE_WSL_STAGING.get("work_root") == str(work_root)
    ):
        return _ACTIVE_WSL_STAGING
    return None


def _format_wsl_ext4_cmd(cmd: list[str], env: dict[str, str], staging: dict) -> list[str]:
    environ = getattr(os, "environ", None)
    if environ is not None and hasattr(environ, "setdefault"):
        environ.setdefault("WSL_UTF8", "1")
    ext4_workdir = str(staging["ext4_workdir"])
    ext4_venv = str(staging["ext4_venv"])
    first = str(cmd[0])
    first_base = Path(first.replace("\\", "/")).name.lower()
    first_name = Path(first.replace("\\", "/")).name
    if first_base in ("mutmut", "mutmut.exe"):
        resolved_cmd = [f"{ext4_venv}/bin/python", "-m", "mutmut", *cmd[1:]]
    elif first_base.startswith("python"):
        resolved_cmd = [f"{ext4_venv}/bin/python", *cmd[1:]]
    else:
        resolved_cmd = [f"{ext4_venv}/bin/{first_name}", *cmd[1:]]
    pairs = " ".join(f"{k}={_shell_sq(v)}" for k, v in env.items())
    prefix = f"env {pairs} " if pairs else ""
    cmd_str = " ".join(_shell_sq(str(a)) for a in resolved_cmd)
    return ["wsl", "-e", "bash", "-c", f"cd {_shell_sq(ext4_workdir)} && {prefix}{cmd_str}"]


def _wrap_mutation_cmd(cmd: list[str], env: dict[str, str], work_root: Path) -> list[str]:
    """격리 실행이 아닌 경우(work_root == ROOT) wrap_mutation 을 예전 인자 그대로(cmd, env) 부른다 (WO-H214 R2-4)."""
    eff_staging = _active_staging_for(work_root)
    if os.name == "nt" and eff_staging is not None and cmd:
        return _format_wsl_ext4_cmd(cmd, env, eff_staging)
    if work_root == ROOT:
        return wrap_mutation(cmd, env)
    return wrap_mutation(cmd, env, workdir=work_root)


def _invoke_run(run_fn, cmd: list[str], work_root: Path):
    if work_root == ROOT or os.name == "nt":
        return run_fn(cmd)
    try:
        sig = inspect.signature(run_fn)
        accepts_cwd = "cwd" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_cwd = False
    if accepts_cwd:
        return run_fn(cmd, cwd=work_root)
    return run_fn(cmd)


def render_mutation_config(expected: dict) -> tuple[str, str]:
    """기존 pyproject.toml 의 슬라이스 밖 키를 보존하여 붙여 넣을 [tool.mutmut] TOML 블록을 반환한다 (WO-H208)."""
    warn = ""
    actual: dict = {}
    try:
        tool = tomllib.loads(PYPROJECT.read_text(encoding="utf-8")).get("tool", {})
        cand = tool.get("mutmut", {}) if isinstance(tool, dict) else None
        if not isinstance(cand, dict):
            warn, actual = f"{PYPROJECT.name} 의 [tool] 또는 [tool.mutmut] 이 표가 아니어서 슬라이스 값만 담았다", {}
        else:
            actual = cand
    except FileNotFoundError:
        actual = {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        warn = f"{PYPROJECT.name} 을 읽을 수 없어 슬라이스 값만 담았다 ({e.__class__.__name__}: {e})"
        actual = {}
    merged = {**actual, **expected}
    sub = [k for k, v in merged.items() if isinstance(v, dict)]
    if sub:
        sub_note = f"하위 표({', '.join(f'[tool.mutmut.{_toml_key(k)}]' for k in sub)}) 절이 따로 있으면 지운다"
        warn = f"{warn}; {sub_note}" if warn else sub_note
    block = "[tool.mutmut]\n" + "\n".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in merged.items()) + "\n"
    return block, warn


def _load_classify_exit_code():
    import importlib.util
    try:
        spec = importlib.util.spec_from_file_location(
            "_h214_per_test_mutmut", Path(__file__).resolve().parent / "per_test_mutmut.py"
        )
        if spec is None or spec.loader is None:
            return None
        ptm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ptm)
        return ptm.classify_exit_code
    except Exception:  # noqa: BLE001
        return None


def _scan_suspicious_meta(mutants_dir: Path) -> dict[str, int]:
    """mutants/**/*.meta 에서 classify_exit_code == 'suspicious' 인 변이를 모듈별로 집계한다 (WO-H216 HW-17)."""
    if not mutants_dir.is_dir():
        return {}
    classify_exit_code = _load_classify_exit_code()
    if not callable(classify_exit_code):
        return {}
    counts_by_mod: dict[str, int] = {}
    for mf in sorted(mutants_dir.rglob("*.meta")):
        try:
            mdoc = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(mdoc, dict):
            continue
        exits = mdoc.get("exit_code_by_key")
        if not isinstance(exits, dict):
            continue
        rel_mod = mf.relative_to(mutants_dir).as_posix()
        if rel_mod.endswith(".meta"):
            rel_mod = rel_mod[:-5]
        for key, code in exits.items():
            if isinstance(code, int) and not isinstance(code, bool) and classify_exit_code(code) == "suspicious":
                key_s = str(key)
                if "__mutmut_" in key_s:
                    prefix = key_s.partition("__mutmut_")[0]
                    mod_name = prefix.rsplit(".", 1)[0] if "." in prefix else prefix
                else:
                    mod_name = rel_mod
                mod_name = mod_name or rel_mod
                counts_by_mod[mod_name] = counts_by_mod.get(mod_name, 0) + 1
    return counts_by_mod


def _has_unsafe_test_id_char(text: str) -> bool:
    return any(ord(ch) > 127 or ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in text)


def _safe_id_repr(text: str) -> str:
    return repr(text) if any(ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in text) else f"'{text}'"


def _collect_str_literals(node: ast.AST, module_consts: dict[str, ast.AST], _seen: set[str] | None = None) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple)):
        out: list[str] = []
        for elt in node.elts:
            out.extend(_collect_str_literals(elt, module_consts, _seen))
        return out
    if isinstance(node, ast.Name) and node.id in module_consts:
        seen = set() if _seen is None else set(_seen)
        if node.id in seen:
            return []
        seen.add(node.id)
        return _collect_str_literals(module_consts[node.id], module_consts, seen)
    return []


def _is_parametrize_call(dec: ast.expr) -> ast.Call | None:
    if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr == "parametrize":
        return dec
    return None


def _is_pytest_param_call(node: ast.expr) -> ast.Call | None:
    if not isinstance(node, ast.Call):
        return None
    if isinstance(node.func, ast.Attribute) and node.func.attr == "param":
        if isinstance(node.func.value, ast.Name) and node.func.value.id == "pytest":
            return node
    elif isinstance(node.func, ast.Name) and node.func.id == "param":
        return node
    return None


def _resolve_id_scan_targets(root: Path, test_scope: list[str] | None) -> list[tuple[Path, str, set[str] | None]]:
    """(절대경로, 상대경로, 허용 qualname 접두 집합 또는 None) 목록을 반환한다."""
    if test_scope is None:
        files: set[Path] = set()
        for pat in ("tests/**/test_*.py", "tests/**/*_test.py", "tests/test_*.py", "tests/*_test.py"):
            files |= {p for p in root.glob(pat) if p.is_file()}
        return sorted(
            ((p, p.relative_to(root).as_posix(), None) for p in files),
            key=lambda it: it[1],
        )
    if not test_scope:
        return []
    file_filters: dict[Path, set[str] | None] = {}
    for raw in test_scope:
        if not isinstance(raw, str):
            continue
        s = raw.strip()
        if not s:
            continue
        file_part, sep, node_part = s.partition("::")
        target = root / file_part.replace("\\", "/")
        if target.is_dir():
            for pat in ("**/test_*.py", "**/*_test.py", "test_*.py", "*_test.py"):
                for p in target.glob(pat):
                    if p.is_file():
                        file_filters[p.resolve()] = None
        elif target.is_file() and target.suffix == ".py":
            rp = target.resolve()
            if not sep or not node_part.strip():
                file_filters[rp] = None
            else:
                base_node = node_part.split("[", 1)[0].strip()
                if rp in file_filters and file_filters[rp] is None:
                    continue
                file_filters.setdefault(rp, set())
                if base_node:
                    file_filters[rp].add(base_node)  # type: ignore[union-attr]
    out: list[tuple[Path, str, set[str] | None]] = []
    root_res = root.resolve()
    for rp, nset in file_filters.items():
        try:
            rel = rp.relative_to(root_res).as_posix()
        except ValueError:
            rel = rp.as_posix()
        out.append((rp, rel, nset))
    return sorted(out, key=lambda it: it[1])


def _fmt_test_id_warn(location: str, summary: str) -> str:
    return f"경고: 변이 도구가 다시 고르지 못할 수 있는 테스트 ID ({location}: {summary}) — ASCII 영숫자 · _ · . · - 로 지정하세요"


def _scan_file_test_ids(path: Path, rel: str, node_filter: set[str] | None) -> list[str]:
    try:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return []

    module_consts: dict[str, ast.AST] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            module_consts[stmt.targets[0].id] = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            module_consts[stmt.target.id] = stmt.value

    warns: list[str] = []

    def _in_filter(qualname: str) -> bool:
        if node_filter is None:
            return True
        return any(
            qualname == nf or qualname.startswith(nf + "::") or nf.startswith(qualname + "::")
            for nf in node_filter
        )

    def _check_parametrize_decorators(node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef, qualname: str) -> None:
        for dec in node.decorator_list:
            call = _is_parametrize_call(dec)
            if call is None:
                continue
            argvalues_node: ast.expr | None = call.args[1] if len(call.args) >= 2 else None
            ids_node: ast.expr | None = None
            for kw in call.keywords:
                if kw.arg == "argvalues":
                    argvalues_node = kw.value
                elif kw.arg == "ids":
                    ids_node = kw.value
            has_explicit_ids = ids_node is not None and not (isinstance(ids_node, ast.Constant) and ids_node.value is None)
            if has_explicit_ids and ids_node is not None:
                for val in _collect_str_literals(ids_node, module_consts):
                    if _has_unsafe_test_id_char(val):
                        warns.append(_fmt_test_id_warn(f"{rel}:{call.lineno}", f"{qualname} ids={_safe_id_repr(val)}"))
            if argvalues_node is None:
                continue
            seq_node: ast.AST = argvalues_node
            seen_names: set[str] = set()
            while isinstance(seq_node, ast.Name) and seq_node.id in module_consts and seq_node.id not in seen_names:
                seen_names.add(seq_node.id)
                seq_node = module_consts[seq_node.id]
            if not isinstance(seq_node, (ast.List, ast.Tuple)):
                continue
            for elt in seq_node.elts:
                pcall = _is_pytest_param_call(elt)
                if pcall is not None:
                    for kw in pcall.keywords:
                        if kw.arg == "id" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            if _has_unsafe_test_id_char(kw.value.value):
                                warns.append(_fmt_test_id_warn(f"{rel}:{pcall.lineno}", f"{qualname} param id={_safe_id_repr(kw.value.value)}"))
                elif not has_explicit_ids:
                    for val in _collect_str_literals(elt, module_consts):
                        if _has_unsafe_test_id_char(val):
                            warns.append(_fmt_test_id_warn(f"{rel}:{node.lineno}", f"{qualname} 값={_safe_id_repr(val)}"))

    def _visit(body: list[ast.stmt], class_chain: list[str]) -> None:
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                qual = "::".join([*class_chain, stmt.name]) if class_chain else stmt.name
                if stmt.name.startswith("Test") and _in_filter(qual):
                    if not stmt.name.isascii():
                        warns.append(_fmt_test_id_warn(f"{rel}:{stmt.lineno}", f"클래스명 {qual}"))
                    _check_parametrize_decorators(stmt, qual)
                _visit(stmt.body, [*class_chain, stmt.name])
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name.startswith("test"):
                qual = "::".join([*class_chain, stmt.name]) if class_chain else stmt.name
                if _in_filter(qual):
                    if not stmt.name.isascii():
                        warns.append(_fmt_test_id_warn(f"{rel}:{stmt.lineno}", f"함수명 {qual}"))
                    _check_parametrize_decorators(stmt, qual)

    _visit(tree.body, [])
    return warns


def _scan_mutmut_stats_test_ids(mutants_dir: Path) -> list[str]:
    stats_path = mutants_dir / "mutmut-stats.json"
    if not stats_path.is_file():
        return []
    try:
        doc = json.loads(stats_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    if not isinstance(doc, dict):
        return []
    candidates: list[str] = []
    dur = doc.get("duration_by_test")
    if isinstance(dur, dict):
        candidates.extend(k for k in dur.keys() if isinstance(k, str))
    by_fn = doc.get("tests_by_mangled_function_name")
    if isinstance(by_fn, dict):
        for vals in by_fn.values():
            if isinstance(vals, list):
                candidates.extend(v for v in vals if isinstance(v, str))
    warns: list[str] = []
    for nid in candidates:
        if "[" not in nid or "]" not in nid:
            continue
        bracket = nid[nid.find("[") : nid.rfind("]") + 1]
        if "\\" in bracket or any(ord(ch) > 127 or ord(ch) < 32 or ord(ch) == 127 for ch in bracket):
            warns.append(_fmt_test_id_warn("mutmut-stats.json", nid))
    return warns


def _collect_pytest_node_ids(
    root: Path,
    targets: list[tuple[Path, str, set[str] | None]],
) -> list[str] | None:
    """pytest --collect-only 로 실제 수집되는 노드 ID 목록을 얻는다. 실패/타임아웃 시 None (AST 폴백 유도, WO-H219 HW-30)."""
    pytest_args: list[str] = []
    for _, rel, node_filter in targets:
        if node_filter is None:
            pytest_args.append(rel)
        else:
            for nf in sorted(node_filter):
                pytest_args.append(f"{rel}::{nf}")
    if not pytest_args:
        return []
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "--no-header",
        "--disable-warnings",
        "-o",
        "addopts=",
        "--",
        *pytest_args,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    node_ids: list[str] = []
    saw_tree_output = False
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        if not line:
            if node_ids:
                break
            continue
        if line.startswith(("<Module ", "<Function ")) or (not node_ids and line.startswith("<")):
            saw_tree_output = True
        if "::" in line and not line.startswith(("=", "-", "ERROR", "WARNING")):
            node_ids.append(line)
        elif node_ids:
            break
    if saw_tree_output or (not node_ids and "<" in proc.stdout):
        return None
    return node_ids


def _node_id_has_unsafe_chars(nid: str) -> bool:
    """수집된 노드 ID 의 파일/함수부 또는 [...] 매개변수부에 비-ASCII/제어문자/백슬래시가 있는지 검사한다."""
    head = nid.split("[", 1)[0]
    if any(ord(ch) > 127 or ord(ch) < 32 or ord(ch) == 127 for ch in head):
        return True
    if "[" in nid and "]" in nid:
        bracket = nid[nid.find("[") : nid.rfind("]") + 1]
        if "\\" in bracket or any(ord(ch) > 127 or ord(ch) < 32 or ord(ch) == 127 for ch in bracket):
            return True
    return False


def check_mutation_test_ids(
    root: Path,
    test_scope: list[str] | None = None,
    mutants_dir: Path | None = None,
) -> list[str]:
    """변이 도구가 다시 고르지 못할 수 있는 비-ASCII/제어문자/백슬래시 테스트 ID 를 경고 전용으로 탐지한다 (WO-H216 HW-18 · WO-H219 HW-30)."""
    warns: list[str] = []
    targets = _resolve_id_scan_targets(root, test_scope)
    if targets:
        collected = _collect_pytest_node_ids(root, targets)
        if collected is not None:
            for nid in collected:
                if _node_id_has_unsafe_chars(nid):
                    warns.append(_fmt_test_id_warn("collect-only", nid))
        elif len(targets) == 1:
            warns.extend(_scan_file_test_ids(*targets[0]))
        else:
            for target in targets:
                single = _collect_pytest_node_ids(root, [target])
                if single is not None:
                    for nid in single:
                        if _node_id_has_unsafe_chars(nid):
                            warns.append(_fmt_test_id_warn("collect-only", nid))
                else:
                    warns.extend(_scan_file_test_ids(*target))
    if mutants_dir is not None:
        warns.extend(_scan_mutmut_stats_test_ids(Path(mutants_dir)))
    return sorted(set(warns))[:20]


_ASSERT_CALL_ATTRS = frozenset({"raises", "warns", "fail", "xfail"})


def _iter_func_body_nodes(func_node: ast.FunctionDef | ast.AsyncFunctionDef):
    """함수 본문 노드를 순회하되 중첩 def/class 내부는 건너뛴다."""
    stack: list[ast.AST] = list(reversed(func_node.body))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield node
        children = list(ast.iter_child_nodes(node))
        if children:
            stack.extend(reversed(children))


def _func_assertion_info(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[bool, set[str], set[str]]:
    """(직접 단언 보유 여부, 일반 함수 호출 이름 집합, self/cls 메서드 호출 이름 집합)."""
    has_direct = False
    bare_calls: set[str] = set()
    self_calls: set[str] = set()
    for node in _iter_func_body_nodes(func_node):
        if isinstance(node, ast.Assert):
            has_direct = True
            continue
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name):
                cname = fn.id
                if cname in _ASSERT_CALL_ATTRS or "assert" in cname.lower():
                    has_direct = True
                bare_calls.add(cname)
            elif isinstance(fn, ast.Attribute):
                aname = fn.attr
                if aname in _ASSERT_CALL_ATTRS or "assert" in aname.lower():
                    has_direct = True
                if isinstance(fn.value, ast.Name) and fn.value.id in ("self", "cls"):
                    self_calls.add(aname)
    return has_direct, bare_calls, self_calls


def _scan_file_assertionless_tests(path: Path, rel: str, node_filter: set[str] | None) -> list[str]:
    try:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return []

    def _in_filter(qualname: str) -> bool:
        if node_filter is None:
            return True
        return any(
            qualname == nf or qualname.startswith(nf + "::") or nf.startswith(qualname + "::")
            for nf in node_filter
        )

    top_funcs: dict[str, tuple[bool, set[str], set[str]]] = {}
    cls_methods: dict[tuple[str, str], tuple[bool, set[str], set[str]]] = {}
    test_funcs: list[tuple[str, int, str, str | None, tuple[bool, set[str], set[str]]]] = []

    def _visit(body: list[ast.stmt], class_chain: list[str]) -> None:
        cls_qual = "::".join(class_chain) if class_chain else None
        in_test_class = bool(class_chain) and all(c.startswith("Test") for c in class_chain)
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                _visit(stmt.body, [*class_chain, stmt.name])
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                info = _func_assertion_info(stmt)
                if cls_qual is None:
                    top_funcs[stmt.name] = info
                    if stmt.name.startswith("test") and _in_filter(stmt.name):
                        test_funcs.append((stmt.name, stmt.lineno, stmt.name, None, info))
                else:
                    cls_methods[(cls_qual, stmt.name)] = info
                    if in_test_class and stmt.name.startswith("test"):
                        qual = f"{cls_qual}::{stmt.name}"
                        if _in_filter(qual):
                            test_funcs.append((qual, stmt.lineno, stmt.name, cls_qual, info))

    _visit(tree.body, [])

    asserting_top: set[str] = {
        name for name, (has_direct, _, _) in top_funcs.items()
        if has_direct or (not name.startswith("test") and "assert" in name.lower())
    }
    asserting_methods: set[tuple[str, str]] = {
        key for key, (has_direct, _, _) in cls_methods.items()
        if has_direct or (not key[1].startswith("test") and "assert" in key[1].lower())
    }

    changed = True
    while changed:
        changed = False
        for name, (_, bare_calls, _) in top_funcs.items():
            if name not in asserting_top and (bare_calls & asserting_top):
                asserting_top.add(name)
                changed = True
        for (cls_qual, mname), (_, bare_calls, self_calls) in cls_methods.items():
            if (cls_qual, mname) in asserting_methods:
                continue
            if (bare_calls & asserting_top) or any((cls_qual, sc) in asserting_methods for sc in self_calls):
                asserting_methods.add((cls_qual, mname))
                changed = True

    warns: list[str] = []
    for qual, lineno, name, cls_qual, (has_direct, bare_calls, self_calls) in test_funcs:
        if has_direct:
            continue
        if bare_calls & asserting_top:
            continue
        if cls_qual is not None and any((cls_qual, sc) in asserting_methods for sc in self_calls):
            continue
        warns.append(f"경고: 단언 없는 테스트 ({rel}:{lineno} {qual}) — 예외 없음 검증이 의도라면 무시하세요")
    return warns


def check_assertionless_tests(
    root: Path,
    test_scope: list[str] | None = None,
    modules: list[str] | None = None,
) -> list[str]:
    """단언(assert · raises/warns/fail/xfail · 단언 도우미 호출)이 없는 테스트 함수를 경고 전용으로 탐지한다 (WO-H219 HW-32)."""
    if test_scope is not None:
        targets = _resolve_id_scan_targets(root, test_scope)
    elif modules is not None:
        files: set[Path] = set()
        root_res = root.resolve()
        for pat in modules:
            if not isinstance(pat, str) or not pat.strip():
                continue
            for p in root.glob(pat.strip()):
                if p.is_file() and p.suffix == ".py":
                    files.add(p.resolve())
        targets = []
        for rp in sorted(files, key=lambda p: p.as_posix()):
            try:
                rel = rp.relative_to(root_res).as_posix()
            except ValueError:
                rel = rp.as_posix()
            targets.append((rp, rel, None))
        targets.sort(key=lambda it: it[1])
    else:
        targets = _resolve_id_scan_targets(root, None)
    warns: list[str] = []
    for fpath, rel, node_filter in targets:
        warns.extend(_scan_file_assertionless_tests(fpath, rel, node_filter))
    return sorted(set(warns))[:30]


_INC_CACHE_SCHEMA = 4
_INC_NON_TEST_EXCLUDED_PATHS = _CACHE_EXCLUDED_DOC_PATHS
_INC_NON_EXEC_DOC_PREFIXES = _CACHE_EXCLUDED_DOC_PREFIXES
_WSL_INFRA_LINE_RE = re.compile(r"(?m)^(?:Error code:\s*)?Wsl/(?:Service|RegisterDistribution)/")


def _is_inc_non_test_excluded(norm_p: str) -> bool:
    return _is_cache_excluded_doc(norm_p)


def _is_wsl_vm_infra_error(exit_code: int, output: str) -> bool:
    if exit_code == 0:
        return False
    if exit_code in (-1, 4294967295):
        return True
    return bool(_WSL_INFRA_LINE_RE.search(output))
_SNAP_DIR_RE = re.compile(r"^snap_[0-9a-f]{32}$")
_EPHEMERAL_MUTANT_FILES = frozenset({
    "first_killer.jsonl",
    "first_killer_raw.jsonl",
    "fk_focus.json",
    "per_test_raw.json",
    "focus_new_tests.json",
    "mutmut-cicd-stats.json",
})
_EPHEMERAL_ENV_KEYS = frozenset({"HARNESS_FK_OUT", "HARNESS_FK_FOCUS", "HARNESS_FK_ORDER", "PYTHONPATH", "PYTEST_PLUGINS"})
_INC_REC_IGNORE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".hypothesis", ".mypy_cache"})
_RUNTIME_ID_CACHE: dict[tuple[str, int | None, str], str | None] = {}


def _is_inc_reports_path(rel: str) -> bool:
    norm = rel.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.rstrip("/")
    return norm == "reports" or norm.startswith("reports/")


def _is_inc_test_file(rel: str) -> bool:
    norm = posixpath.normpath(rel.replace("\\", "/"))
    if not norm.startswith("tests/"):
        return False
    base = posixpath.basename(norm)
    return base.startswith("test_") and base.endswith(".py")


def find_unexpected_ignored_file(root: Path | None = None, *, isolated: bool = False) -> str | None:
    """격리 사본(_prepare_injected_workdir)에 복사되거나 비격리 실행(ROOT 직접)에서 보이는 첫 비-캐시 git 무시 파일 경로. 없으면 '', git 오류 시 None."""
    base = root if root is not None else ROOT
    try:
        p_ign = subprocess.run(
            ["git", "-c", "core.quotepath=false", "ls-files", "-z", "--others", "--ignored", "--exclude-standard"],
            cwd=base,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None
    if p_ign.returncode != 0:
        return None
    for ig_path in p_ign.stdout.split("\0"):
        if not ig_path or _is_inc_reports_path(ig_path):
            continue
        norm_ig = ig_path.replace("\\", "/")
        parts = [pt for pt in norm_ig.split("/") if pt and pt != "."]
        if not parts:
            continue
        # S3-1: _prepare_injected_workdir 와 동일하게 최상위(parts[0])는 _is_workdir_skip_top 으로 판정하고,
        # 하위 경로(parts[1:])는 copytree(_WORKDIR_IGNORE_NAMES, 대소문자 구분) 규칙만 제외한다.
        # dist/build/*.log 제외는 격리 사본(isolated=True)에서 심볼릭 링크가 아닌 실제 디렉터리/정규 파일에만 적용한다.
        top_name = parts[0]
        top_is_dir = len(parts) > 1
        top_is_symlink = False
        try:
            top_st = os.lstat(base / top_name)
            top_is_symlink = stat.S_ISLNK(top_st.st_mode)
            if top_is_symlink:
                top_is_dir = False
        except OSError:
            top_is_symlink = True
        if _is_workdir_skip_top(
            top_name,
            is_dir=top_is_dir,
            is_symlink=top_is_symlink,
            include_build_logs=isolated,
        ):
            continue
        if any(fnmatch.fnmatchcase(pt, pat) for pt in parts[1:] for pat in _WORKDIR_IGNORE_NAMES):
            continue
        return norm_ig
    return ""


def has_unexpected_ignored_files(root: Path | None = None, *, isolated: bool = False) -> bool | None:
    """격리 사본(_prepare_injected_workdir) 또는 비격리 실행(ROOT)의 비-캐시 git 무시 파일 존재 여부. git 오류 시 None (S3-1)."""
    bad = find_unexpected_ignored_file(root, isolated=isolated)
    return None if bad is None else bool(bad)


def _check_clean_git_for_inc_with_reason(
    root: Path,
    *,
    isolated: bool = False,
) -> tuple[list[tuple[str, str, str]] | None, str | None]:
    """증분 캐시용으로 git 작업 트리가 깨끗한지 검사하고 (HEAD ls-tree 항목, 실패 사유)를 반환한다."""
    try:
        p = subprocess.run(
            ["git", "-c", "core.quotepath=false", "status", "--porcelain", "-z"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None, "git 상태 확인 실패"
    if p.returncode != 0:
        return None, "git 상태 확인 실패"
    toks = p.stdout.split("\0")
    ti = 0
    while ti < len(toks):
        tok = toks[ti]
        if not tok:
            ti += 1
            continue
        if len(tok) >= 4:
            xy = tok[:2]
            p1 = tok[3:]
            if not _is_inc_reports_path(p1):
                return None, f"미커밋 변경: {p1}"
            if ("R" in xy or "C" in xy) and ti + 1 < len(toks):
                p2 = toks[ti + 1]
                if not _is_inc_reports_path(p2):
                    return None, f"미커밋 변경: {p2}"
                ti += 2
                continue
        ti += 1

    try:
        p_flags = subprocess.run(
            ["git", "-c", "core.quotepath=false", "ls-files", "-v", "-z"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None, "git 인덱스 확인 실패"
    if p_flags.returncode != 0:
        return None, "git 인덱스 확인 실패"
    for entry in p_flags.stdout.split("\0"):
        if len(entry) >= 3 and entry[1] == " ":
            tag = entry[0]
            fpath = entry[2:]
            if not _is_inc_reports_path(fpath) and (tag in ("S", "s") or tag.islower()):
                return None, f"git 인덱스 예외 플래그: {fpath}"

    bad_ig = find_unexpected_ignored_file(root, isolated=isolated)
    if bad_ig is None:
        return None, "무시 파일 검사 실패"
    if bad_ig:
        return None, f"예상 밖의 무시 파일: {bad_ig}"

    try:
        p_tree = subprocess.run(
            ["git", "-c", "core.quotepath=false", "ls-tree", "-r", "-z", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None, "git HEAD 트리 읽기 실패"
    if p_tree.returncode != 0:
        return None, "git HEAD 트리 읽기 실패"

    entries: list[tuple[str, str, str]] = []
    for entry in p_tree.stdout.split("\0"):
        if not entry:
            continue
        header, sep, path = entry.partition("\t")
        if not sep:
            continue
        hdr_parts = header.split()
        if len(hdr_parts) != 3:
            continue
        mode, _otype, obj_hash = hdr_parts
        if _is_inc_reports_path(path):
            continue
        entries.append((path, mode, obj_hash))
    entries.sort()
    return entries, None


def _check_clean_git_for_inc(root: Path, *, isolated: bool = False) -> list[tuple[str, str, str]] | None:
    """증분 캐시용으로 git 작업 트리가 깨끗한지 검사하고 HEAD ls-tree 항목을 반환한다. 실패/dirty 시 None."""
    return _check_clean_git_for_inc_with_reason(root, isolated=isolated)[0]


def _probe_python_runtime_id(
    py_cmd: list[str],
    *,
    use_wsl: bool = False,
    env: dict[str, str] | None = None,
) -> str | None:
    probe = (
        "import sys, importlib.metadata as m\n"
        "vers = []\n"
        "for p in ('mutmut', 'pytest'):\n"
        "    try:\n"
        "        vers.append(f'{p}={m.version(p)}')\n"
        "    except m.PackageNotFoundError:\n"
        "        vers.append(f'{p}=missing')\n"
        "print(sys.version + '|' + ';'.join(vers))\n"
    )
    eff_env = {**os.environ, **env} if env else None
    try:
        if use_wsl:
            wsl_env = {**(eff_env if eff_env is not None else os.environ)}
            wsl_env.setdefault("WSL_UTF8", "1")
            cmd_line = " ".join(_shell_sq(x) for x in [*py_cmd, "-c", probe])
            p = subprocess.run(
                ["wsl", "-e", "bash", "-c", cmd_line],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=wsl_env,
                timeout=15,
            )
        else:
            p = subprocess.run(
                [*py_cmd, "-c", probe],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=eff_env,
                timeout=15,
            )
        return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _posix_shebang_python(script_path: str) -> list[str] | None:
    try:
        with open(script_path, "rb") as fh:
            first = fh.readline(512).decode("utf-8", errors="ignore").strip()
    except OSError:
        return None
    if not first.startswith("#!"):
        return None
    parts = first[2:].strip().split()
    if not parts:
        return None
    # S3-2: Python 인터프리터가 아닌 shebang(예: /bin/sh 래퍼)은 fail-closed (None)
    exe_name = Path(parts[0]).name.lower()
    if exe_name == "env":
        if len(parts) < 2:
            return None
        target_name = Path(parts[1]).name.lower()
        return parts if target_name.startswith("python") else None
    return parts if exe_name.startswith("python") else None


def _runtime_cache_identity(root: Path, env: dict[str, str] | None = None, gate: dict | None = None) -> str | None:
    """실제 변이 실행 환경(Windows 면 WSL .venv-wsl, POSIX 면 실제 실행 명령 인터프리터)의 Python·패키지 버전 지문 (HW-40 S3)."""
    eff_env = env or {}
    eff_path = eff_env.get("PATH") or os.environ.get("PATH") or ""
    if os.name == "nt":
        if _is_unc_path(root):
            return None
        if not (root / ".venv-wsl").exists():
            return None
        venv_py = root / ".venv-wsl" / "bin" / "python"
        mtime_ns: int | None = None
        resolved_py = str(venv_py)
        try:
            if not venv_py.is_file():
                return None
            mtime_ns = venv_py.stat().st_mtime_ns
            resolved_py = str(venv_py.resolve())
        except OSError:
            # WSL 심볼릭 링크를 Windows 에서 직접 조회할 때 WinError 1920 등이 날 수 있다 → WSL 내부 프로브로 폴백.
            resolved_py = str(venv_py)
        cache_k = (resolved_py, mtime_ns, eff_path)
        if cache_k in _RUNTIME_ID_CACHE:
            return _RUNTIME_ID_CACHE[cache_k]
        res = _probe_python_runtime_id([_to_wsl_path(venv_py)], use_wsl=True, env=eff_env)
        _RUNTIME_ID_CACHE[cache_k] = res
        return res

    # POSIX: 실행 시와 동일하게 resolve_command() 를 먼저 적용한 뒤 PATH 폴백으로 실제 실행 파일 인터프리터를 조사한다 (S3-2).
    run_cmd = gate.get("run") if isinstance(gate, dict) else None
    py_cmd: list[str] | None = None
    id_key = sys.executable
    if isinstance(run_cmd, list) and run_cmd:
        first = str(run_cmd[0])
        base = Path(first).name.lower()
        if base in ("python", "python3") or base.startswith("python"):
            resolved = resolve_command([first])[0]
            py_cmd = [resolved]
            id_key = resolved
        elif base in ("mutmut", "mutmut.exe"):
            resolved_first = resolve_command([first])[0]
            has_sep = os.sep in resolved_first or "/" in resolved_first
            if has_sep and Path(resolved_first).is_file():
                mm_bin = resolved_first
            else:
                mm_bin = shutil.which(resolved_first, path=eff_path) or shutil.which(first, path=eff_path)
            if not mm_bin:
                return None
            id_key = mm_bin
            py_cmd = _posix_shebang_python(mm_bin)
            if not py_cmd:
                return None
    if py_cmd is None:
        py_cmd = [sys.executable]
    try:
        mtime_ns = Path(id_key).stat().st_mtime_ns if Path(id_key).exists() else None
    except OSError:
        mtime_ns = None
    cache_k = (f"{id_key}|{' '.join(py_cmd)}", mtime_ns, eff_path)
    if cache_k in _RUNTIME_ID_CACHE:
        return _RUNTIME_ID_CACHE[cache_k]
    res = _probe_python_runtime_id(py_cmd, use_wsl=False, env=eff_env)
    if res is not None:
        res = f"bin={id_key}|{res}"
    _RUNTIME_ID_CACHE[cache_k] = res
    return res


def runtime_cache_identity(root: Path | None = None, env: dict[str, str] | None = None, gate: dict | None = None) -> str | None:
    """run_gates 의 기존 G6 테스트별 캐시와 증분 캐시가 동일한 실행 환경 지문(버전 + 사용자 PYTHONPATH/PYTEST_PLUGINS)을 공유하도록 노출한다 (S3)."""
    eff_env = env or {}
    base_id = _runtime_cache_identity(root if root is not None else ROOT, eff_env, gate)
    if base_id is None:
        return None
    user_pp = eff_env.get("PYTHONPATH", "") or (os.environ.get("PYTHONPATH", "") if os.name != "nt" else "")
    user_pl = eff_env.get("PYTEST_PLUGINS", "") or (os.environ.get("PYTEST_PLUGINS", "") if os.name != "nt" else "")
    env_sig = json.dumps({"PYTHONPATH": user_pp, "PYTEST_PLUGINS": user_pl}, sort_keys=True, separators=(",", ":"))
    return f"{base_id}|env={env_sig}"


def _compute_inc_src_cfg_key_and_meta(
    tree_entries: list[tuple[str, str, str]],
    gate: dict,
    env: dict[str, str],
    *,
    focus_new_tests: list[str] | None = None,
    order_enabled: bool = False,
    runtime_identity: str | None = None,
) -> tuple[str, dict]:
    h = hashlib.sha256()
    h.update(b"SECTION:non_test_tree\0")
    non_test_files: dict[str, str] = {}
    for path, mode, obj_hash in tree_entries:
        norm_p = posixpath.normpath(path.replace("\\", "/"))
        if _is_inc_test_file(norm_p) or _is_inc_non_test_excluded(norm_p):
            continue
        non_test_files[path] = f"{mode}:{obj_hash}"
        h.update(path.encode("utf-8"))
        h.update(b"\0")
        h.update(mode.encode("ascii"))
        h.update(b"\0")
        h.update(obj_hash.encode("ascii"))
        h.update(b"\0")
    cfg_obj = gate.get("inject_tool_config") or gate.get("expected_tool_config") or {}
    clean_env = {k: v for k, v in sorted(env.items()) if k not in _EPHEMERAL_ENV_KEYS}
    user_pp = env.get("PYTHONPATH", "") or (os.environ.get("PYTHONPATH", "") if os.name != "nt" else "")
    user_pl = env.get("PYTEST_PLUGINS", "") or (os.environ.get("PYTEST_PLUGINS", "") if os.name != "nt" else "")
    eff_focus = (
        sorted({_canon_base_nodeid(str(x)) for x in focus_new_tests if _canon_base_nodeid(str(x))})
        if isinstance(focus_new_tests, list)
        else sorted({
            _canon_base_nodeid(str(x))
            for x in (gate.get("per_test_focus_new_tests") or [])
            if _canon_base_nodeid(str(x))
        })
        if not gate.get("per_test_explicit")
        else []
    )
    eff_rt = runtime_identity if runtime_identity is not None else (f"py={sys.version}|" + cache_identity())
    meta_obj = {
        "inc_schema": _INC_CACHE_SCHEMA,
        "cfg": cfg_obj,
        "gate_env": clean_env,
        "user_pythonpath": user_pp,
        "user_pytest_plugins": user_pl,
        "per_test_explicit": bool(gate.get("per_test_explicit")),
        "focus_new_tests": eff_focus,
        "admission_base": str(gate.get("_g6_admission_base") or ""),
        "order_enabled": bool(order_enabled),
        "runtime_identity": eff_rt,
        "run": gate.get("run"),
        "stats": gate.get("stats"),
        "stats_file": gate.get("stats_file"),
    }
    h.update(b"SECTION:meta\0")
    h.update(json.dumps(meta_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    hex_digest = h.hexdigest()
    meta_hashes = {
        k: hashlib.sha256(
            json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:16]
        for k, v in meta_obj.items()
        if k != "inc_schema"
    }
    key_meta = {
        "inc_schema": _INC_CACHE_SCHEMA,
        "src_cfg_key": hex_digest,
        "non_test_files": non_test_files,
        "meta_hashes": meta_hashes,
    }
    return hex_digest, key_meta


def _compute_inc_src_cfg_key(
    tree_entries: list[tuple[str, str, str]],
    gate: dict,
    env: dict[str, str],
    *,
    focus_new_tests: list[str] | None = None,
    order_enabled: bool = False,
    runtime_identity: str | None = None,
) -> str:
    hex_digest, _ = _compute_inc_src_cfg_key_and_meta(
        tree_entries,
        gate,
        env,
        focus_new_tests=focus_new_tests,
        order_enabled=order_enabled,
        runtime_identity=runtime_identity,
    )
    return hex_digest


def _safe_inc_slice_name(gate: dict) -> str:
    slice_id = str(gate.get("per_test_slice") or gate.get("_g6_slice_id") or "").strip()
    if slice_id:
        canonical = f"slice:{slice_id}"
        raw_label = slice_id
    else:
        wo = str(gate.get("_g6_wo") or "").strip()
        if wo:
            canonical = f"wo:{wo}"
            raw_label = wo
        else:
            src = str(gate.get("inject_tool_config_source") or gate.get("expected_tool_config_source") or "").strip()
            if not src:
                return "_default"
            canonical = f"src:{src}"
            raw_label = src
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    safe_prefix = re.sub(r"[^A-Za-z0-9._-]", "_", raw_label).strip("._")[:32] or "slice"
    return f"{safe_prefix}_{digest}"


def _save_last_inc_key_meta(slice_key: str, key_meta: dict) -> None:
    meta_dir = _cache_root(ROOT) / "g6_inc" / "last_key_meta"
    dst = meta_dir / f"{slice_key}.json"
    tmp = meta_dir / f".{slice_key}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        meta_dir.mkdir(parents=True, exist_ok=True)
        tmp.write_text(
            json.dumps(key_meta, ensure_ascii=False, separators=(",", ":")) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(tmp, dst)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _describe_inc_key_miss(
    slice_key: str | None,
    src_cfg_key: str,
    key_meta: dict | None,
) -> str | None:
    if not slice_key or not isinstance(key_meta, dict):
        return None
    cur_files = key_meta.get("non_test_files")
    cur_meta = key_meta.get("meta_hashes")
    if not isinstance(cur_files, dict) or not isinstance(cur_meta, dict):
        return None
    meta_path = _cache_root(ROOT) / "g6_inc" / "last_key_meta" / f"{slice_key}.json"
    try:
        prev = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(prev, dict) or prev.get("inc_schema") != _INC_CACHE_SCHEMA:
        return None
    prev_key = prev.get("src_cfg_key")
    if not isinstance(prev_key, str) or not re.fullmatch(r"[0-9a-f]{64}", prev_key) or prev_key == src_cfg_key:
        return None
    prev_files = prev.get("non_test_files")
    prev_meta = prev.get("meta_hashes")
    if not isinstance(prev_files, dict) or not isinstance(prev_meta, dict):
        return None
    if not all(
        isinstance(k, str) and bool(k) and isinstance(v, str) and bool(re.fullmatch(r"[0-7]+:[0-9a-f]+", v))
        for k, v in prev_files.items()
    ):
        return None
    if not all(
        isinstance(k, str) and isinstance(v, str) and bool(re.fullmatch(r"[0-9a-f]{16}", v))
        for k, v in prev_meta.items()
    ):
        return None
    if set(prev_meta.keys()) != set(cur_meta.keys()):
        return None
    changed_files = sorted(
        fp for fp in (set(prev_files) | set(cur_files)) if prev_files.get(fp) != cur_files.get(fp)
    )
    changed_meta = sorted(
        k for k in cur_meta if prev_meta[k] != cur_meta[k]
    )
    parts: list[str] = []
    if changed_files:
        shown = ", ".join(changed_files[:5])
        extra = f" 외 {len(changed_files) - 5}건" if len(changed_files) > 5 else ""
        parts.append(f"파일 {len(changed_files)}건: {shown}{extra}")
    if changed_meta:
        parts.append(f"설정·환경: {', '.join(changed_meta)}")
    if not parts:
        return None
    return f"키 변경({'; '.join(parts)})"


def _has_shadowed_pytest(tree: ast.AST) -> bool:
    """모듈 어딘가에서 pytest 이름이 import 별칭·대입·for·with·except·match·인자·def·class 등으로 재바인딩되었는지 확인한다 (B2-2)."""
    match_types = tuple(t for t in (getattr(ast, "MatchAs", None), getattr(ast, "MatchStar", None)) if t is not None)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".", 1)[0]
                if bound == "pytest" and alias.name != "pytest":
                    return True
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                bound = alias.asname or alias.name
                if bound == "pytest":
                    return True
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for tgt in targets:
                for sub in ast.walk(tgt):
                    if isinstance(sub, ast.Name) and sub.id == "pytest":
                        return True
        elif isinstance(node, ast.Name) and node.id == "pytest" and isinstance(node.ctx, ast.Store):
            return True
        elif isinstance(node, ast.ExceptHandler) and node.name == "pytest":
            return True
        elif isinstance(node, ast.arg) and node.arg == "pytest":
            return True
        elif match_types and isinstance(node, match_types) and getattr(node, "name", None) == "pytest":
            return True
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == "pytest":
            return True
    return False


def _referenced_test_names(tree: ast.AST) -> set[str]:
    """모듈 AST 내에서 참조된 test* 이름(test_input.__test__=False, 도우미 호출 등)을 수집한다 (B2-2)."""
    refs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id.startswith("test"):
            refs.add(node.id)
        elif isinstance(node, ast.Attribute) and node.attr.startswith("test"):
            refs.add(node.attr)
    return refs


def _is_safe_test_decorator(dec: ast.expr, pytest_shadowed: bool) -> bool:
    """비-별칭 리터럴 @pytest.mark.<ident> 또는 @pytest.mark.<ident>(...) 만 안전한 테스트 데코레이터로 허용한다 (B2)."""
    if pytest_shadowed:
        return False
    cur: ast.AST = dec.func if isinstance(dec, ast.Call) else dec
    return (
        isinstance(cur, ast.Attribute)
        and isinstance(cur.value, ast.Attribute)
        and isinstance(cur.value.value, ast.Name)
        and cur.value.value.id == "pytest"
        and cur.value.attr == "mark"
        and cur.attr.isidentifier()
    )


def _clone_stripped_func(node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.FunctionDef | ast.AsyncFunctionDef:
    cloned = ast.FunctionDef(
        name=node.name,
        args=node.args,
        body=[ast.Pass()],
        decorator_list=node.decorator_list,
        returns=node.returns,
        type_comment=getattr(node, "type_comment", None),
    ) if isinstance(node, ast.FunctionDef) else ast.AsyncFunctionDef(
        name=node.name,
        args=node.args,
        body=[ast.Pass()],
        decorator_list=node.decorator_list,
        returns=node.returns,
        type_comment=getattr(node, "type_comment", None),
    )
    if hasattr(node, "type_params"):
        cloned.type_params = node.type_params  # type: ignore[attr-defined]
    return ast.copy_location(cloned, node)


def _strip_module_test_bodies(tree: ast.Module) -> ast.Module:
    """모듈 직속 test* 함수와 최상위 Test* 클래스 직속 test* 메서드 본문만 pass 로 치환한다 (B2-1 · B2-2).

    if/try/for/함수 내부·중첩 클래스는 절대 내려가지 않으며, 참조되는 test* 이름이나 pytest 재바인딩 시 본문을 그대로 유지한다.
    """
    pytest_shadowed = _has_shadowed_pytest(tree)
    referenced = _referenced_test_names(tree)

    def _can_strip(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
        return (
            fn.name.startswith("test")
            and fn.name not in referenced
            and all(_is_safe_test_decorator(d, pytest_shadowed) for d in fn.decorator_list)
        )

    new_body: list[ast.stmt] = []
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            new_body.append(_clone_stripped_func(stmt) if _can_strip(stmt) else stmt)
        elif (
            isinstance(stmt, ast.ClassDef)
            and stmt.name.startswith("Test")
            and all(_is_safe_test_decorator(d, pytest_shadowed) for d in stmt.decorator_list)
        ):
            cls_body: list[ast.stmt] = []
            for m in stmt.body:
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and _can_strip(m):
                    cls_body.append(_clone_stripped_func(m))
                else:
                    cls_body.append(m)
            new_cls = ast.ClassDef(
                name=stmt.name,
                bases=stmt.bases,
                keywords=stmt.keywords,
                body=cls_body,
                decorator_list=stmt.decorator_list,
            )
            if hasattr(stmt, "type_params"):
                new_cls.type_params = stmt.type_params  # type: ignore[attr-defined]
            new_body.append(ast.copy_location(new_cls, stmt))
        else:
            new_body.append(stmt)
    return ast.Module(body=new_body, type_ignores=tree.type_ignores)


def _compute_test_file_ast_hashes(
    root: Path,
    tree_entries: list[tuple[str, str, str]],
) -> dict[str, dict] | None:
    out: dict[str, dict] = {}
    for rel, _mode, _obj in tree_entries:
        if not _is_inc_test_file(rel):
            continue
        p = root / rel
        if not p.is_file():
            continue
        try:
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel)
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            return None
        skel = _strip_module_test_bodies(tree)
        skel_hash = hashlib.sha256(ast.dump(skel, include_attributes=False).encode("utf-8")).hexdigest()
        fns, parse_err = extract_test_functions(src, rel)
        if parse_err is not None:
            return None
        func_hashes: dict[str, str] = {}
        for fn in fns:
            bn = _canon_base_nodeid(fn["nodeid"])
            if bn:
                func_hashes[bn] = hashlib.sha256(fn["scope_text"].encode("utf-8")).hexdigest()
        out[rel] = {
            "module_skeleton_hash": skel_hash,
            "func_hashes": func_hashes,
        }
    return out


def _load_fk_jsonl(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    out: dict[str, dict] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            m = rec.get("mutant")
            if isinstance(m, str) and m.strip():
                out[m.strip()] = rec
    return out


def _write_fk_jsonl(path: Path, fk_map: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(fk_map[k], ensure_ascii=False) for k in sorted(fk_map.keys())]
    path.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8", newline="\n")


def _lookup_fk(fk_map: dict[str, dict], key: str) -> tuple[str, dict] | tuple[None, None]:
    if key in fk_map and isinstance(fk_map[key], dict):
        return key, fk_map[key]
    stripped = key.replace("__init__.", "")
    if stripped in fk_map and isinstance(fk_map[stripped], dict):
        return stripped, fk_map[stripped]
    for k, v in fk_map.items():
        if isinstance(v, dict) and str(k).replace("__init__.", "") == stripped:
            return k, v
    return None, None


def _compute_changed_or_deleted_tests(old_files: dict[str, dict], cur_files: dict[str, dict]) -> set[str]:
    changed: set[str] = set()
    for fp in set(old_files.keys()) | set(cur_files.keys()):
        old_info = old_files.get(fp)
        cur_info = cur_files.get(fp)
        if old_info is None and isinstance(cur_info, dict):
            fh = cur_info.get("func_hashes") or {}
            if isinstance(fh, dict):
                changed.update(str(k) for k in fh.keys())
            continue
        if cur_info is None and isinstance(old_info, dict):
            fh = old_info.get("func_hashes") or {}
            if isinstance(fh, dict):
                changed.update(str(k) for k in fh.keys())
            continue
        if not isinstance(old_info, dict) or not isinstance(cur_info, dict):
            continue
        old_fh = old_info.get("func_hashes") if isinstance(old_info.get("func_hashes"), dict) else {}
        cur_fh = cur_info.get("func_hashes") if isinstance(cur_info.get("func_hashes"), dict) else {}
        if old_info.get("module_skeleton_hash") != cur_info.get("module_skeleton_hash"):
            changed.update(str(k) for k in old_fh.keys())
            changed.update(str(k) for k in cur_fh.keys())
            continue
        for bn in set(old_fh.keys()) | set(cur_fh.keys()):
            if old_fh.get(bn) != cur_fh.get(bn):
                changed.add(str(bn))
    return changed


def _resolve_active_inc_snapshot(key_dir: Path) -> Path | None:
    ptr = key_dir / "current.json"
    if not ptr.is_file():
        return None
    try:
        pdoc = json.loads(ptr.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    snap_name = pdoc.get("snap") if isinstance(pdoc, dict) else None
    if not isinstance(snap_name, str) or not _SNAP_DIR_RE.fullmatch(snap_name):
        return None
    snap_dir = key_dir / snap_name
    try:
        if snap_dir.resolve().parent != key_dir.resolve():
            return None
    except OSError:
        return None
    return snap_dir if snap_dir.is_dir() else None


def _resolve_stats_path_in_workroot(work_root: Path, stats_file_rel: object) -> tuple[Path | None, str | None]:
    """stats_file 경로가 작업 폴더 내부 상대 경로이고 심볼릭 링크를 포함하지 않는지 검증한다 (R5 · N1)."""
    if not isinstance(stats_file_rel, str) or not stats_file_rel.strip():
        return None, "stats_file 경로가 비어 있습니다"
    raw = stats_file_rel.strip().replace("\\", "/")
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha()):
        return None, f"stats_file 절대 경로가 허용되지 않습니다: {stats_file_rel}"
    parts = [pt for pt in raw.split("/") if pt and pt != "."]
    if not parts or any(pt == ".." for pt in parts):
        return None, f"stats_file 상위 경로 참조가 허용되지 않습니다: {stats_file_rel}"
    try:
        # N1: 어떤 구성 요소(최종 stats_file 포함)라도 심볼릭 링크면 거부하고, 비-해석 경로를 돌려준다.
        cur = work_root
        for pt in parts:
            cur = cur / pt
            if cur.is_symlink():
                return None, f"stats_file 경로에 심볼릭 링크가 허용되지 않습니다: {stats_file_rel}"
        root_res = work_root.resolve()
        cand_res = cur.resolve()
        if cand_res == root_res or not cand_res.is_relative_to(root_res):
            return None, f"stats_file 경로가 작업 폴더 밖을 가리킵니다: {stats_file_rel}"
        return cur, None
    except OSError as exc:
        return None, f"stats_file 경로 확인 실패 ({exc})"


def _restore_incremental_cache(
    work_root: Path,
    src_cfg_key: str,
    cur_test_files: dict[str, dict],
    stats_file_rel: str | None = None,
    *,
    focus_canon: set[str] | None = None,
    reason_out: list[str] | None = None,
    key_meta: dict | None = None,
    slice_key: str | None = None,
) -> tuple[bool, int, int, dict[str, dict]]:
    """증분 캐시를 복원하고 변경·삭제된 테스트에 해당하는 변이 결과와 통계만 선택 초기화한다 (HW-40)."""
    def _set_reason(msg: str) -> None:
        if reason_out is not None and not reason_out:
            reason_out.append(msg)

    key_dir = _cache_root(ROOT) / "g6_inc" / src_cfg_key
    snap_dir = _resolve_active_inc_snapshot(key_dir)
    if snap_dir is None:
        _set_reason(_describe_inc_key_miss(slice_key, src_cfg_key, key_meta) or "이전 캐시 없음(소스·설정 기준 첫 실행)")
        return False, 0, 0, {}
    manifest_path = snap_dir / "manifest.json"
    cached_mutants = snap_dir / "mutants"
    if not manifest_path.is_file() or not cached_mutants.is_dir():
        _set_reason(_describe_inc_key_miss(slice_key, src_cfg_key, key_meta) or "이전 캐시 없음(소스·설정 기준 첫 실행)")
        return False, 0, 0, {}
    dst_mutants = work_root / "mutants"
    extra_ephemeral: set[str] = set(_EPHEMERAL_MUTANT_FILES)
    safe_stats_path: Path | None = None
    if stats_file_rel:
        safe_stats_path, sp_err = _resolve_stats_path_in_workroot(work_root, stats_file_rel)
        if sp_err is not None:
            _set_reason("변이 통계 경로 확인 실패")
            return False, 0, 0, {}
        sf_norm = stats_file_rel.replace("\\", "/")
        if sf_norm.startswith("mutants/"):
            extra_ephemeral.add(posixpath.basename(sf_norm))
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            _set_reason("캐시 스냅샷 손상·복원 실패")
            return False, 0, 0, {}
        if manifest.get("inc_schema") != _INC_CACHE_SCHEMA or manifest.get("src_cfg_key") != src_cfg_key:
            _set_reason("이전 캐시 스키마·키 불일치")
            return False, 0, 0, {}
        old_test_files = manifest.get("test_files")
        cached_fk = manifest.get("first_killer")
        if not isinstance(old_test_files, dict) or not isinstance(cached_fk, dict):
            _set_reason("캐시 스냅샷 손상·복원 실패")
            return False, 0, 0, {}
        # B2-1: 어떤 테스트 파일이라도 module_skeleton_hash 가 바뀌거나(if True: def test_* 등 혼합 파일 포함)
        # 파일이 추가·삭제되었으면 전체 재실행으로 fail-closed 한다.
        for fp in sorted(set(old_test_files.keys()) | set(cur_test_files.keys())):
            old_info = old_test_files.get(fp)
            cur_info = cur_test_files.get(fp)
            if old_info is None or cur_info is None:
                _set_reason(f"테스트 파일 추가·삭제: {fp}")
                return False, 0, 0, {}
            if (
                not isinstance(old_info, dict)
                or not isinstance(cur_info, dict)
                or old_info.get("module_skeleton_hash") != cur_info.get("module_skeleton_hash")
            ):
                _set_reason(f"테스트 모듈 골격 변경: {fp}")
                return False, 0, 0, {}
        changed_tests = _compute_changed_or_deleted_tests(old_test_files, cur_test_files)
        # B1: 기존 테스트(비-focus)가 추가·변경되었으면 이전 실행의 is_new=True 증명이 무효화될 수 있으므로 모두 재실행한다.
        old_test_changed = (
            any(bn not in focus_canon for bn in changed_tests)
            if focus_canon is not None
            else bool(changed_tests)
        )
        shutil.rmtree(dst_mutants, ignore_errors=True)

        def _ignore_ephemeral(_dirpath: str, names: list[str]) -> set[str]:
            return {n for n in names if n in extra_ephemeral}

        shutil.copytree(cached_mutants, dst_mutants, ignore=_ignore_ephemeral)
        if safe_stats_path is not None:
            safe_stats_path.unlink(missing_ok=True)
        (dst_mutants / "mutmut-cicd-stats.json").unlink(missing_ok=True)

        stats_path = dst_mutants / "mutmut-stats.json"
        if not stats_path.is_file():
            shutil.rmtree(dst_mutants, ignore_errors=True)
            _set_reason("캐시 스냅샷 손상·복원 실패")
            return False, 0, 0, {}
        stats_doc = json.loads(stats_path.read_text(encoding="utf-8"))
        if not isinstance(stats_doc, dict):
            shutil.rmtree(dst_mutants, ignore_errors=True)
            _set_reason("캐시 스냅샷 손상·복원 실패")
            return False, 0, 0, {}

        meta_files = sorted(dst_mutants.rglob("*.meta"))
        if not meta_files:
            shutil.rmtree(dst_mutants, ignore_errors=True)
            _set_reason("캐시 스냅샷 손상·복원 실패")
            return False, 0, 0, {}

        reused = 0
        rerun = 0
        dropped_changed_killer = 0
        dropped_old_changed_new = 0
        kept_fk: dict[str, dict] = {}
        for mf in meta_files:
            mdoc = json.loads(mf.read_text(encoding="utf-8"))
            if not isinstance(mdoc, dict):
                shutil.rmtree(dst_mutants, ignore_errors=True)
                _set_reason("캐시 스냅샷 손상·복원 실패")
                return False, 0, 0, {}
            exits = mdoc.get("exit_code_by_key")
            if not isinstance(exits, dict):
                continue
            dirty = False
            for key, prev_code in list(exits.items()):
                key_s = str(key)
                fk_k, fk_rec = _lookup_fk(cached_fk, key_s)
                keep = False
                if (
                    isinstance(prev_code, int)
                    and not isinstance(prev_code, bool)
                    and prev_code == 1
                    and fk_rec is not None
                    and fk_rec.get("when") != "collect"
                ):
                    if old_test_changed and fk_rec.get("is_new") is True:
                        dropped_old_changed_new += 1
                    else:
                        fk_base = _canon_base_nodeid(str(fk_rec.get("base_nodeid") or fk_rec.get("nodeid") or ""))
                        if fk_base and fk_base not in changed_tests:
                            keep = True
                        elif fk_base and fk_base in changed_tests:
                            dropped_changed_killer += 1
                if keep and fk_k is not None and fk_rec is not None:
                    reused += 1
                    kept_fk[fk_k] = fk_rec
                else:
                    if exits[key] is not None:
                        exits[key] = None
                        dirty = True
                    rerun += 1
            if dirty:
                mf.write_text(json.dumps(mdoc, ensure_ascii=False, indent=4), encoding="utf-8", newline="\n")

        raw_dur = stats_doc.get("duration_by_test")
        if isinstance(raw_dur, dict):
            stats_doc["duration_by_test"] = {
                k: v for k, v in raw_dur.items() if _canon_base_nodeid(str(k)) not in changed_tests
            }
        raw_assoc = stats_doc.get("tests_by_mangled_function_name")
        if isinstance(raw_assoc, dict):
            stats_doc["tests_by_mangled_function_name"] = {
                k: [t for t in v if _canon_base_nodeid(str(t)) not in changed_tests]
                for k, v in raw_assoc.items()
                if isinstance(v, list)
            }
        # mutmut 3.10.0 이 파일 단위 해시 변경으로 유지한 killed 변이를 일괄 초기화하지 않도록 비운다.
        stats_doc["test_file_hashes"] = {}
        stats_path.write_text(json.dumps(stats_doc, ensure_ascii=False, indent=4), encoding="utf-8", newline="\n")
        if reused == 0:
            if rerun == 0:
                _set_reason("캐시에 재사용할 변이 없음")
            elif dropped_changed_killer > 0 and dropped_old_changed_new > 0:
                _set_reason("변경된 테스트가 검출자이거나 기존 테스트 변경으로 재사용 가능 변이 없음")
            elif dropped_changed_killer > 0:
                _set_reason("변경된 테스트가 검출한 변이뿐이라 재사용 가능 변이 없음")
            elif dropped_old_changed_new > 0:
                _set_reason("기존 테스트 변경으로 신규 검출 변이 무효화(재사용 가능 변이 없음)")
            else:
                _set_reason("캐시에 재사용 가능한 검출 변이 없음")
        return True, reused, rerun, kept_fk
    except Exception:  # noqa: BLE001
        shutil.rmtree(dst_mutants, ignore_errors=True)
        _set_reason("캐시 스냅샷 손상·복원 실패")
        return False, 0, 0, {}


def _save_incremental_cache(
    work_root: Path,
    src_cfg_key: str,
    cur_test_files: dict[str, dict],
    merged_fk: dict[str, dict],
    stats_file_rel: str | None = None,
    *,
    key_meta: dict | None = None,
    slice_key: str | None = None,
) -> None:
    src_mutants = work_root / "mutants"
    if not src_mutants.is_dir():
        return
    key_dir = _cache_root(ROOT) / "g6_inc" / src_cfg_key
    prev_snap = _resolve_active_inc_snapshot(key_dir)
    snap_name = f"snap_{uuid.uuid4().hex}"
    snap_dir = key_dir / snap_name
    tmp_ptr = key_dir / f".current.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    ptr_file = key_dir / "current.json"
    extra_ephemeral: set[str] = set(_EPHEMERAL_MUTANT_FILES)
    if stats_file_rel:
        sf_norm = stats_file_rel.replace("\\", "/")
        if sf_norm.startswith("mutants/"):
            extra_ephemeral.add(posixpath.basename(sf_norm))
    try:
        key_dir.mkdir(parents=True, exist_ok=True)
        snap_dir.mkdir(parents=True, exist_ok=True)

        def _ignore_ephemeral(_dirpath: str, names: list[str]) -> set[str]:
            return {n for n in names if n in extra_ephemeral}

        shutil.copytree(src_mutants, snap_dir / "mutants", ignore=_ignore_ephemeral)
        manifest = {
            "inc_schema": _INC_CACHE_SCHEMA,
            "src_cfg_key": src_cfg_key,
            "test_files": cur_test_files,
            "first_killer": merged_fk,
        }
        (snap_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        # 단일 포인터 파일(current.json)만 os.replace 로 원자 교체해 빈 구간이 생기지 않게 한다.
        tmp_ptr.write_text(
            json.dumps({"snap": snap_name}, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(tmp_ptr, ptr_file)
        if slice_key and isinstance(key_meta, dict):
            _save_last_inc_key_meta(slice_key, key_meta)
        if (
            prev_snap is not None
            and prev_snap != snap_dir
            and _SNAP_DIR_RE.fullmatch(prev_snap.name)
            and prev_snap.resolve().parent == key_dir.resolve()
            and prev_snap.exists()
        ):
            shutil.rmtree(prev_snap, ignore_errors=True)
    except Exception:  # noqa: BLE001
        tmp_ptr.unlink(missing_ok=True)
        shutil.rmtree(snap_dir, ignore_errors=True)


def _read_test_selection_for_fk(work_root: Path, gate: dict) -> list[str] | None:
    for cfg_key in ("inject_tool_config", "expected_tool_config"):
        cfg = gate.get(cfg_key)
        if isinstance(cfg, dict):
            sel = cfg.get("pytest_add_cli_args_test_selection")
            if isinstance(sel, list) and all(isinstance(x, str) and x.strip() for x in sel):
                return list(sel)
    pyp = work_root / "pyproject.toml"
    if pyp.is_file():
        try:
            tool = tomllib.loads(pyp.read_text(encoding="utf-8")).get("tool", {})
            mm = tool.get("mutmut", {}) if isinstance(tool, dict) else {}
            sel = mm.get("pytest_add_cli_args_test_selection") if isinstance(mm, dict) else None
            if isinstance(sel, list) and all(isinstance(x, str) and x.strip() for x in sel):
                return list(sel)
        except Exception:  # noqa: BLE001
            pass
    return None


def _classify_focus_test_files(
    work_root: Path,
    gate: dict,
    focus_list: list[str],
) -> tuple[bool, list[str], list[str]]:
    """(기존 테스트 존재 여부, 기존 테스트가 포함된 파일 목록, 신규 테스트만 있는 파일 목록)을 판정한다 (HW-39)."""
    focus_canon = {c for c in (_canon_base_nodeid(str(x)) for x in focus_list) if c}
    if not focus_canon:
        return True, [], []
    test_sel = _read_test_selection_for_fk(work_root, gate)
    targets = _resolve_id_scan_targets(work_root, test_sel)
    if not targets:
        return True, [], []
    old_files: list[str] = []
    new_only_files: list[str] = []
    found_old = False
    found_new = False
    for fpath, rel, node_filter in targets:
        try:
            src = fpath.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return True, [], []
        fns, parse_err = extract_test_functions(src, rel)
        if parse_err is not None:
            return True, [], []
        file_has_old = False
        file_has_new = False
        for fn in fns:
            qual = fn["qualname"]
            if node_filter is not None and not any(
                qual == nf or qual.startswith(nf + "::") or nf.startswith(qual + "::")
                for nf in node_filter
            ):
                continue
            bn = _canon_base_nodeid(fn["nodeid"])
            if bn in focus_canon:
                file_has_new = True
                found_new = True
            else:
                file_has_old = True
                found_old = True
        if file_has_old:
            old_files.append(rel)
        elif file_has_new:
            new_only_files.append(rel)
    if not found_new:
        return True, sorted(set(old_files)), []
    return found_old, sorted(set(old_files)), sorted(set(new_only_files))


def _should_use_wsl_ext4_staging(gate: dict) -> bool:
    if os.name != "nt" or not _gate_uses_mutmut(gate) or _is_unc_path(ROOT):
        return False
    return os.environ.get("HARNESS_DISABLE_WSL_EXT4", "").strip() != "1"


def _wsl_repo_hash(root: Path | None = None) -> str:
    base = root if root is not None else ROOT
    norm = str(base.resolve()).replace("\\", "/").lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]


def _wsl_slice_label(gate: dict) -> str:
    raw = str(gate.get("per_test_slice") or gate.get("_g6_slice_id") or "").strip()
    if not raw:
        return "full"
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", raw).strip("._")[:48]
    return safe or "full"


def _wsl_run_bash(
    script: str,
    *,
    env: dict[str, str] | None = None,
    timeout: int = 300,
    stdin_text: str | None = None,
) -> tuple[int, str]:
    wsl_env = dict(os.environ)
    if env:
        wsl_env.update(env)
    wsl_env.setdefault("WSL_UTF8", "1")
    try:
        # Use non-login `bash -c` so Ubuntu's `~/.bash_logout` (`clear_console -q`)
        # never turns `exit 0` into exit 1 when no TTY is attached.
        p = subprocess.run(
            ["wsl", "-e", "bash", "-c", script],
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=wsl_env,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, f"WSL 명령 시간 초과 ({timeout}s)"
    except OSError as exc:
        return 127, f"WSL 실행 실패 ({type(exc).__name__}: {exc})"
    out_s = p.stdout or ""
    err_s = p.stderr or ""
    sep = "\n" if out_s and err_s and not out_s.endswith("\n") else ""
    return p.returncode, out_s + sep + err_s


def _sha256_file_if_present(path: Path) -> str | None:
    try:
        if not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _read_project_name_from_pyproject(root: Path) -> str:
    pyp = root / "pyproject.toml"
    try:
        if not pyp.is_file():
            return ""
        doc = tomllib.loads(pyp.read_text(encoding="utf-8"))
        proj = doc.get("project") if isinstance(doc, dict) else None
        name = proj.get("name") if isinstance(proj, dict) else None
        return name.strip() if isinstance(name, str) else ""
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return ""


def _compute_wsl_venv_fingerprint(
    root: Path,
    src_venv: Path,
    *,
    env: dict[str, str] | None = None,
) -> tuple[str | None, dict | None, str | None]:
    src_venv_wsl = _to_wsl_path(src_venv)
    probe_py = (
        "import glob, hashlib, importlib.metadata as m, json, os, sys\n"
        "venv_dir = sys.argv[1]\n"
        "pkgs = []\n"
        "for d in m.distributions():\n"
        "    name = (d.metadata['Name'] if d.metadata and 'Name' in d.metadata else '') or ''\n"
        "    if name:\n"
        "        pkgs.append(f'{name.lower()}=={d.version}')\n"
        "pkgs.sort()\n"
        "def _h(fp):\n"
        "    try:\n"
        "        with open(fp, 'rb') as fh:\n"
        "            return hashlib.sha256(fh.read()).hexdigest()\n"
        "    except OSError:\n"
        "        return ''\n"
        "cfg_hash = _h(os.path.join(venv_dir, 'pyvenv.cfg'))\n"
        "py_p = os.path.join(venv_dir, 'bin', 'python')\n"
        "py_stat = ''\n"
        "if os.path.exists(py_p):\n"
        "    st = os.stat(py_p)\n"
        "    py_stat = f'{st.st_size}:{st.st_mtime_ns}'\n"
        "editable_meta = {}\n"
        "for sp in sorted(glob.glob(os.path.join(venv_dir, 'lib', 'python*', 'site-packages'))):\n"
        "    sp_key = os.path.relpath(sp, venv_dir)\n"
        "    for pat in ('*.pth', '__editable___*_finder.py', '*.dist-info/direct_url.json'):\n"
        "        for fp in sorted(glob.glob(os.path.join(sp, pat))):\n"
        "            if os.path.isfile(fp):\n"
        "                editable_meta[os.path.join(sp_key, os.path.relpath(fp, sp)).replace('\\\\', '/')] = _h(fp)\n"
        "print(json.dumps({\n"
        "    'python_version': sys.version,\n"
        "    'packages': pkgs,\n"
        "    'pyvenv_cfg': cfg_hash,\n"
        "    'py_stat': py_stat,\n"
        "    'editable_meta': editable_meta,\n"
        "}, sort_keys=True))\n"
    )
    script = (
        f"PY={_shell_sq(src_venv_wsl + '/bin/python')}; "
        f"if [ ! -x \"$PY\" ]; then echo 'MISSING_VENV_PYTHON' >&2; exit 2; fi; "
        f"\"$PY\" -c {_shell_sq(probe_py)} {_shell_sq(src_venv_wsl)}"
    )
    rc, out = _wsl_run_bash(script, env=env, timeout=30)
    if rc != 0:
        tail = (out or "").strip().splitlines()[-1:] or [f"exit {rc}"]
        return None, None, f"WSL venv 지문 확인 실패 ({tail[0]})"
    try:
        probe_data = json.loads((out or "").strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        return None, None, f"WSL venv 지문 파싱 실패 ({exc})"
    if not isinstance(probe_data, dict):
        return None, None, "WSL venv 지문 형식 오류"

    lockfiles: dict[str, str] = {}
    for fname in _WSL_LOCKFILE_CANDIDATES:
        fh = _sha256_file_if_present(root / fname)
        if fh is not None:
            lockfiles[fname] = fh
    pyproject_hash = _sha256_file_if_present(root / "pyproject.toml") or ""
    repo_hash = _wsl_repo_hash(root)
    payload = {
        "schema": _WSL_VENV_SCHEMA,
        "repo_hash": repo_hash,
        "src_venv_wsl": src_venv_wsl,
        "python_version": probe_data.get("python_version", ""),
        "packages": probe_data.get("packages", []),
        "pyvenv_cfg": probe_data.get("pyvenv_cfg", ""),
        "py_stat": probe_data.get("py_stat", ""),
        "editable_meta": probe_data.get("editable_meta", {}),
        "pyproject_sha256": pyproject_hash,
        "lockfiles": lockfiles,
    }
    env_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    meta = {
        "schema": _WSL_VENV_SCHEMA,
        "env_hash": env_hash,
        "repo_hash": repo_hash,
        "src_venv_wsl": src_venv_wsl,
    }
    return env_hash, meta, None


def _ensure_wsl_ext4_venv(
    root: Path,
    *,
    env: dict[str, str] | None = None,
) -> tuple[str | None, str | None, str | None]:
    """WSL ext4 캐시 venv(/tmp/agent-harness-venv/<env-hash>)를 준비/재사용한다."""
    src_venv = root / ".venv-wsl"
    if not src_venv.exists():
        return None, None, ".venv-wsl 디렉터리 없음"
    env_hash, meta, err = _compute_wsl_venv_fingerprint(root, src_venv, env=env)
    if err or not env_hash or meta is None:
        return None, None, err or "WSL venv 지문 확인 실패"

    src_venv_wsl = _to_wsl_path(src_venv)
    repo_wsl = _to_wsl_path(root)
    dest_venv = f"{_WSL_VENV_STAGE_BASE}/{env_hash}"
    project_name = _read_project_name_from_pyproject(root)
    meta_json = json.dumps(meta, sort_keys=True, separators=(",", ":"))
    rewrite_py = (
        "import glob, os, re, sys\n"
        "dest, src, repo_wsl, proj_name = sys.argv[1:5]\n"
        "dest_py = os.path.join(dest, 'bin', 'python')\n"
        "src_pref_l = src.rstrip('/').lower() + '/'\n"
        "venv_shebang_re = re.compile(r'^/mnt/[a-zA-Z]/.*?/\\.venv-wsl/bin/python[0-9.]*$')\n"
        "bin_dir = os.path.join(dest, 'bin')\n"
        "if os.path.isdir(bin_dir):\n"
        "    for name in os.listdir(bin_dir):\n"
        "        fp = os.path.join(bin_dir, name)\n"
        "        if os.path.islink(fp) or not os.path.isfile(fp):\n"
        "            continue\n"
        "        try:\n"
        "            with open(fp, 'rb') as fh:\n"
        "                raw = fh.read()\n"
        "        except OSError:\n"
        "            continue\n"
        "        if not raw.startswith(b'#!'):\n"
        "            continue\n"
        "        nl = raw.find(b'\\n')\n"
        "        first = raw if nl < 0 else raw[:nl]\n"
        "        shebang = first[2:].strip().decode('utf-8', errors='ignore')\n"
        "        sb_l = shebang.lower()\n"
        "        if (sb_l.startswith(src_pref_l) and re.search(r'/bin/python[0-9.]*$', sb_l)) or venv_shebang_re.match(shebang):\n"
        "            new_first = f'#!{dest_py}'.encode('utf-8')\n"
        "            rest = b'' if nl < 0 else raw[nl:]\n"
        "            with open(fp, 'wb') as fh:\n"
        "                fh.write(new_first + rest)\n"
        "norm_proj = re.sub(r'[-_.]+', '_', proj_name.lower()) if proj_name else ''\n"
        "repo_pref_l = repo_wsl.rstrip('/').lower()\n"
        "def _matches_repo_mnt(path_str):\n"
        "    s_l = path_str.strip().rstrip('/').lower()\n"
        "    if not s_l.startswith('/mnt/'):\n"
        "        return False\n"
        "    if repo_pref_l and (s_l == repo_pref_l or s_l.startswith(repo_pref_l + '/')):\n"
        "        return True\n"
        "    return False\n"
        "def _matches_proj_pth(filename):\n"
        "    if not norm_proj:\n"
        "        return False\n"
        "    fn_l = filename.lower()\n"
        "    if fn_l.startswith('__editable__.') and fn_l.endswith('.pth'):\n"
        "        dist = fn_l[len('__editable__.'):-4].split('-', 1)[0]\n"
        "        return re.sub(r'[-_.]+', '_', dist) == norm_proj\n"
        "    if fn_l.endswith('.pth'):\n"
        "        stem = fn_l[:-4].lstrip('_')\n"
        "        return re.sub(r'[-_.]+', '_', stem) == norm_proj\n"
        "    return False\n"
        "def _matches_proj_finder(filename):\n"
        "    if not norm_proj:\n"
        "        return False\n"
        "    fn_l = filename.lower()\n"
        "    return bool(re.match(rf'^__editable___{re.escape(norm_proj)}_[0-9].*_finder\\.py$', fn_l))\n"
        "removed_finders = set()\n"
        "for sp in glob.glob(os.path.join(dest, 'lib', 'python*', 'site-packages')):\n"
        "    for finder in glob.glob(os.path.join(sp, '__editable___*_finder.py')):\n"
        "        try:\n"
        "            ftxt = open(finder, encoding='utf-8').read()\n"
        "        except OSError:\n"
        "            continue\n"
        "        bn = os.path.basename(finder)\n"
        "        mnt_hits = re.findall(r'''['\"](/mnt/[^'\"\\n]+)['\"]''', ftxt)\n"
        "        if any(_matches_repo_mnt(h) for h in mnt_hits) or (mnt_hits and _matches_proj_finder(bn)):\n"
        "            mod_name = bn[:-3]\n"
        "            removed_finders.add(mod_name)\n"
        "            try:\n"
        "                os.unlink(finder)\n"
        "            except OSError:\n"
        "                pass\n"
        "    for pth in glob.glob(os.path.join(sp, '*.pth')):\n"
        "        bn = os.path.basename(pth)\n"
        "        try:\n"
        "            lines = open(pth, encoding='utf-8').read().splitlines()\n"
        "        except OSError:\n"
        "            continue\n"
        "        kept = []\n"
        "        changed = False\n"
        "        is_ed = _matches_proj_pth(bn) or (not norm_proj and bn.lower().startswith('__editable__'))\n"
        "        for ln in lines:\n"
        "            s = ln.strip()\n"
        "            drop = False\n"
        "            if s.lower().startswith('/mnt/'):\n"
        "                if _matches_repo_mnt(s) or is_ed:\n"
        "                    drop = True\n"
        "            elif removed_finders and any(rf in s for rf in removed_finders):\n"
        "                drop = True\n"
        "            if drop:\n"
        "                changed = True\n"
        "            else:\n"
        "                kept.append(ln)\n"
        "        if changed:\n"
        "            with open(pth, 'w', encoding='utf-8', newline='\\n') as fh:\n"
        "                fh.write('\\n'.join(kept) + ('\\n' if kept else ''))\n"
    )
    script = f"""set -euo pipefail
BASE={_shell_sq(_WSL_VENV_STAGE_BASE)}
HASH={_shell_sq(env_hash)}
SRC={_shell_sq(src_venv_wsl)}
DEST={_shell_sq(dest_venv)}
META_NAME={_shell_sq(_WSL_VENV_META_FILE)}
LOCK="$BASE/.lock-$HASH"
mkdir -p "$BASE"
exec 9>"$LOCK"
flock 9
if [ -x "$DEST/bin/python" ] && [ -f "$DEST/$META_NAME" ]; then
  if "$DEST/bin/python" -c {_shell_sq(
      "import json, mutmut, pytest, sys; d=json.load(open(sys.argv[1], encoding='utf-8')); "
      "sys.exit(0 if d.get('schema')==int(sys.argv[2]) and d.get('env_hash')==sys.argv[3] else 1)"
  )} "$DEST/$META_NAME" "{_WSL_VENV_SCHEMA}" "$HASH" 2>/dev/null; then
    exit 0
  fi
fi
TMP="$BASE/.build-$HASH-$$-$RANDOM"
OLD="$BASE/.old-$HASH-$$-$RANDOM"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP"
cp -rP --preserve=mode "$SRC/." "$TMP/"
chmod -R u+rwX "$TMP"
"$TMP/bin/python" -c {_shell_sq(rewrite_py)} "$TMP" "$SRC" {_shell_sq(repo_wsl)} {_shell_sq(project_name)}
printf '%s\\n' {_shell_sq(meta_json)} > "$TMP/$META_NAME"
if [ -e "$DEST" ]; then
  mv "$DEST" "$OLD"
fi
mv "$TMP" "$DEST"
trap - EXIT
rm -rf "$OLD"
"""
    rc, out = _wsl_run_bash(script, env=env, timeout=300)
    if rc != 0:
        tail = (out or "").strip().splitlines()[-1:] or [f"exit {rc}"]
        return None, None, f"WSL ext4 venv 준비 실패 ({tail[0]})"
    return dest_venv, env_hash, None


def _stage_workdir_to_wsl_ext4(
    work_root: Path,
    repo_hash: str,
    slice_label: str,
    *,
    include_mutants: bool = False,
) -> tuple[dict | None, str | None]:
    """작업 트리와 하네스 플러그인을 WSL ext4(/tmp/agent-harness-mutmut/<repo>/<slice>-<unique>)에 복사한다."""
    run_id = f"{slice_label}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    run_root = f"{_WSL_MUTMUT_STAGE_BASE}/{repo_hash}/{run_id}"
    ext4_workdir = f"{run_root}/work"
    ext4_plugin_dir = f"{run_root}/plugin"
    src_wsl = _to_wsl_path(work_root)
    plug_src_wsl = _to_wsl_path(Path(__file__).resolve().parent)

    skip_top = sorted(
        name for name in _WORKDIR_SKIP_TOP if not (include_mutants and name == "mutants")
    )
    excludes: list[str] = []
    for name in skip_top:
        excludes.append(f"--exclude={_shell_sq('./' + name)}")
    excludes.extend([
        "--exclude='./*.egg-info'",
        "--exclude='./.coverage'",
        "--exclude='./.coverage.*'",
    ])
    for pat in _WORKDIR_IGNORE_NAMES:
        excludes.append(f"--exclude={_shell_sq(pat)}")
    exclude_args = " ".join(excludes)

    script = f"""set -euo pipefail
RUN_ROOT={_shell_sq(run_root)}
WORK={_shell_sq(ext4_workdir)}
PLUG={_shell_sq(ext4_plugin_dir)}
SRC={_shell_sq(src_wsl)}
PLUG_SRC={_shell_sq(plug_src_wsl)}
trap 'rm -rf "$RUN_ROOT"' EXIT
mkdir -p "$WORK" "$PLUG"
tar -C "$SRC" {exclude_args} -cf - . | tar -C "$WORK" -xf -
for f in mutmut_first_killer_plugin.py per_test_mutmut.py; do
  if [ -f "$PLUG_SRC/$f" ]; then
    cp --preserve=mode "$PLUG_SRC/$f" "$PLUG/$f"
  fi
done
trap - EXIT
"""
    rc, out = _wsl_run_bash(script, timeout=300)
    if rc != 0:
        tail = (out or "").strip().splitlines()[-1:] or [f"exit {rc}"]
        return None, f"WSL ext4 작업 사본 스테이징 실패 ({tail[0]})"
    return {
        "run_root": run_root,
        "ext4_workdir": ext4_workdir,
        "ext4_plugin_dir": ext4_plugin_dir,
        "work_root": str(work_root),
        "repo_hash": repo_hash,
        "run_id": run_id,
    }, None


def _copy_file_to_wsl_ext4(src_path: Path, dst_wsl: str) -> tuple[bool, str | None]:
    src_wsl = _to_wsl_path(src_path)
    dst_dir = posixpath.dirname(dst_wsl)
    script = f"set -euo pipefail; mkdir -p {_shell_sq(dst_dir)}; cp {_shell_sq(src_wsl)} {_shell_sq(dst_wsl)}"
    rc, out = _wsl_run_bash(script, timeout=60)
    if rc != 0:
        tail = (out or "").strip().splitlines()[-1:] or [f"exit {rc}"]
        return False, tail[0]
    return True, None


def _retrieve_wsl_ext4_artifacts(
    staging: dict,
    work_root: Path,
    *,
    stats_file_rel: str = "",
    include_per_test_raw: bool = False,
    include_fk_raw: bool = True,
    replace_meta: bool = True,
    include_meta: bool = True,
    include_stats: bool = True,
) -> tuple[bool, str | None]:
    """필수 결과 산출물(stats · first_killer_raw · **/*.meta · optional stats_file/per_test_raw)만 원래 작업 폴더로 회수한다.

    include_meta=False 면 .meta 삭제와 복사를 모두 건너뛰며,
    include_stats=False 면 mutmut-stats.json / mutmut-cicd-stats.json 복사를 건너뛴다.
    """
    ext4_workdir = str(staging.get("ext4_workdir") or "")
    if not ext4_workdir.startswith(f"{_WSL_MUTMUT_STAGE_BASE}/"):
        return False, "잘못된 WSL 스테이징 경로"
    norm_stats_rel = ""
    if stats_file_rel:
        safe_sp, sp_err = _resolve_stats_path_in_workroot(work_root, stats_file_rel)
        if sp_err is not None or safe_sp is None:
            return False, f"stats_file 검증 실패: {sp_err}"
        norm_stats_rel = safe_sp.relative_to(work_root).as_posix()

    dst_wsl = _to_wsl_path(work_root)
    extra_files: list[str] = []
    if include_stats:
        extra_files.extend([
            "mutants/mutmut-stats.json",
            "mutants/mutmut-cicd-stats.json",
        ])
    if include_fk_raw:
        extra_files.append("mutants/first_killer_raw.jsonl")
    if include_per_test_raw:
        extra_files.append("mutants/per_test_raw.json")
    if norm_stats_rel and norm_stats_rel not in extra_files:
        extra_files.append(norm_stats_rel)

    retrieve_py = (
        "import json, os, shutil, sys\n"
        "src_root, dst_root, replace_meta_s, include_meta_s, extras_json = sys.argv[1:6]\n"
        "include_meta = include_meta_s == '1'\n"
        "replace_meta = replace_meta_s == '1' and include_meta\n"
        "extras = json.loads(extras_json)\n"
        "real_src = os.path.realpath(src_root)\n"
        "real_dst = os.path.realpath(dst_root)\n"
        "def _check_safe_rel(root, real_root, rel, *, allow_missing=True):\n"
        "    parts = [pt for pt in rel.replace('\\\\', '/').split('/') if pt and pt != '.']\n"
        "    if not parts or any(pt == '..' for pt in parts):\n"
        "        raise ValueError(f'unsafe relative path: {rel}')\n"
        "    cur = root\n"
        "    for pt in parts:\n"
        "        cur = os.path.join(cur, pt)\n"
        "        if os.path.islink(cur):\n"
        "            raise ValueError(f'symlink not allowed: {rel}')\n"
        "    if not allow_missing and not os.path.exists(cur):\n"
        "        return None\n"
        "    rc = os.path.realpath(cur)\n"
        "    if os.path.commonpath([real_root, rc]) != real_root or rc == real_root:\n"
        "        raise ValueError(f'path escapes root: {rel}')\n"
        "    return cur\n"
        "src_mut = _check_safe_rel(src_root, real_src, 'mutants')\n"
        "dst_mut = _check_safe_rel(dst_root, real_dst, 'mutants')\n"
        "if replace_meta and os.path.isdir(dst_mut):\n"
        "    for cur, dirs, files in os.walk(dst_mut, followlinks=False):\n"
        "        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(cur, d))]\n"
        "        for fn in files:\n"
        "            if not fn.endswith('.meta'):\n"
        "                continue\n"
        "            fp = os.path.join(cur, fn)\n"
        "            rel_p = os.path.relpath(fp, dst_root)\n"
        "            safe_fp = _check_safe_rel(dst_root, real_dst, rel_p)\n"
        "            if os.path.isfile(safe_fp):\n"
        "                os.unlink(safe_fp)\n"
        "to_copy = []\n"
        "for rel in extras:\n"
        "    sp = _check_safe_rel(src_root, real_src, rel)\n"
        "    if os.path.isfile(sp):\n"
        "        dp = _check_safe_rel(dst_root, real_dst, rel)\n"
        "        to_copy.append((sp, dp))\n"
        "if include_meta and os.path.isdir(src_mut):\n"
        "    for cur, dirs, files in os.walk(src_mut, followlinks=False):\n"
        "        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(cur, d))]\n"
        "        for fn in files:\n"
        "            if not fn.endswith('.meta'):\n"
        "                continue\n"
        "            sp_raw = os.path.join(cur, fn)\n"
        "            rel = os.path.relpath(sp_raw, src_root)\n"
        "            sp = _check_safe_rel(src_root, real_src, rel)\n"
        "            if os.path.isfile(sp):\n"
        "                dp = _check_safe_rel(dst_root, real_dst, rel)\n"
        "                to_copy.append((sp, dp))\n"
        "for sp, dp in to_copy:\n"
        "    os.makedirs(os.path.dirname(dp), exist_ok=True)\n"
        "    shutil.copy2(sp, dp, follow_symlinks=False)\n"
    )
    py_bin = f"{staging.get('ext4_venv', '')}/bin/python" if staging.get("ext4_venv") else "python3"
    script = (
        f"set -euo pipefail; "
        f"{_shell_sq(py_bin)} -c {_shell_sq(retrieve_py)} "
        f"{_shell_sq(ext4_workdir)} {_shell_sq(dst_wsl)} "
        f"{'1' if (replace_meta and include_meta) else '0'} "
        f"{'1' if include_meta else '0'} "
        f"{_shell_sq(json.dumps(extra_files))}"
    )
    rc, out = _wsl_run_bash(script, timeout=120)
    if rc != 0:
        tail = (out or "").strip().splitlines()[-1:] or [f"exit {rc}"]
        return False, f"WSL ext4 산출물 회수 실패 ({tail[0]})"
    return True, None


def _cleanup_wsl_ext4_staging(staging: dict | None) -> None:
    global _ACTIVE_WSL_STAGING
    if not isinstance(staging, dict):
        return
    if _ACTIVE_WSL_STAGING is staging or (
        isinstance(_ACTIVE_WSL_STAGING, dict)
        and _ACTIVE_WSL_STAGING.get("run_root") == staging.get("run_root")
    ):
        _ACTIVE_WSL_STAGING = None
    run_root = str(staging.get("run_root") or "")
    if not run_root.startswith(f"{_WSL_MUTMUT_STAGE_BASE}/") or "/.." in run_root:
        return
    _wsl_run_bash(f"rm -rf {_shell_sq(run_root)}", timeout=60)


def cleanup_mutation_staging(gate: dict | None = None) -> None:
    """활성 WSL ext4 작업 사본을 안전하게 정리한다 (실패·시간 초과 포함)."""
    if isinstance(gate, dict):
        st = gate.pop("_wsl_staging", None)
        if isinstance(st, dict):
            _cleanup_wsl_ext4_staging(st)
            return
    if isinstance(_ACTIVE_WSL_STAGING, dict):
        _cleanup_wsl_ext4_staging(_ACTIVE_WSL_STAGING)


def run_mutation(gate: dict, run, env: dict[str, str]) -> dict:
    """mutmut 실행 → 정규화 통계. run(cmd) -> (code, tail)."""
    global _ACTIVE_MUTATION_WORKDIR, _ACTIVE_WSL_STAGING
    _ACTIVE_MUTATION_WORKDIR = None
    _ACTIVE_WSL_STAGING = None
    if isinstance(gate, dict):
        gate.pop("_wsl_staging", None)
    staging: dict | None = None
    fallback_reason = ""

    def _with_fallback(payload: dict) -> dict:
        if staging is not None:
            payload["staging"] = "ext4"
        elif fallback_reason or os.name == "nt":
            payload["staging"] = "mnt_c"
        else:
            payload["staging"] = "native"
        if fallback_reason:
            payload["fallback_reason"] = fallback_reason
        return payload

    uses_mutmut = _gate_uses_mutmut(gate)
    if os.name == "nt" and uses_mutmut and _is_unc_path(ROOT):
        return _with_fallback({
            "error": f"네트워크 경로({ROOT})에서는 WSL 변이 검사를 건너뜁니다 — 로컬 드라이브로 옮겨 실행하세요",
            "env_error": True,
        })
    inject_cfg = gate.get("inject_tool_config")
    if isinstance(inject_cfg, dict) and inject_cfg:
        try:
            work_root = _prepare_injected_workdir(gate)
        except Exception as e:
            return _with_fallback({"error": f"격리 변이 실행 폴더 준비 실패: {e}"})
        _ACTIVE_MUTATION_WORKDIR = work_root
        gate["_mutation_workdir"] = str(work_root)
    else:
        work_root = ROOT
        if isinstance(gate, dict):
            gate.pop("_mutation_workdir", None)

    if os.name == "nt" and uses_mutmut and _is_unc_path(work_root):
        return _with_fallback({
            "error": f"네트워크 경로({work_root})에서는 WSL 변이 검사를 건너뜁니다 — 로컬 드라이브로 옮겨 실행하세요",
            "env_error": True,
        })
    stats_file_rel = str(gate.get("stats_file") or "")
    focus_list = gate.get("per_test_focus_new_tests")
    has_focus = isinstance(focus_list, list) and bool(focus_list) and not gate.get("per_test_explicit")
    has_old_tests = True
    old_files: list[str] = []
    new_only_files: list[str] = []
    if uses_mutmut and has_focus:
        has_old_tests, old_files, new_only_files = _classify_focus_test_files(work_root, gate, focus_list)
    order_enabled = bool(uses_mutmut and has_focus and has_old_tests)
    focus_active = bool(uses_mutmut and has_focus)

    inc_src_cfg_key: str | None = None
    inc_key_meta: dict | None = None
    inc_slice_key: str | None = None
    inc_cur_tests: dict[str, dict] | None = None
    inc_used = False
    inc_reused = 0
    inc_rerun = 0
    inc_skip_reason: str | None = None
    kept_fk: dict[str, dict] = {}
    if uses_mutmut:
        if gate.get("_no_g6_cache"):
            inc_skip_reason = "--no-g6-cache 옵션"
        elif work_root == ROOT:
            inc_skip_reason = "비격리 실행(슬라이스 변이 설정 주입 없음)"
        else:
            tree_entries, git_reason = _check_clean_git_for_inc_with_reason(ROOT, isolated=True)
            if tree_entries is None:
                inc_skip_reason = git_reason or "git 작업 트리 확인 실패"
            else:
                rt_id = _runtime_cache_identity(ROOT, env, gate)
                if rt_id is None:
                    inc_skip_reason = "실행 환경 지문 확인 실패"
                else:
                    ast_hashes = _compute_test_file_ast_hashes(work_root, tree_entries)
                    if ast_hashes is None:
                        inc_skip_reason = "테스트 AST 해시 계산 실패"
                    else:
                        inc_src_cfg_key, inc_key_meta = _compute_inc_src_cfg_key_and_meta(
                            tree_entries,
                            gate,
                            env,
                            focus_new_tests=focus_list if has_focus else [],
                            order_enabled=order_enabled,
                            runtime_identity=rt_id,
                        )
                        inc_slice_key = _safe_inc_slice_name(gate)
                        inc_cur_tests = ast_hashes
                        focus_canon_for_inc = (
                            {_canon_base_nodeid(str(x)) for x in focus_list if _canon_base_nodeid(str(x))}
                            if has_focus
                            else None
                        )
                        restore_reasons: list[str] = []
                        inc_used, inc_reused, inc_rerun, kept_fk = _restore_incremental_cache(
                            work_root,
                            inc_src_cfg_key,
                            inc_cur_tests,
                            stats_file_rel=stats_file_rel,
                            focus_canon=focus_canon_for_inc,
                            reason_out=restore_reasons,
                            key_meta=inc_key_meta,
                            slice_key=inc_slice_key,
                        )
                        if not inc_used or inc_reused == 0:
                            inc_skip_reason = (
                                restore_reasons[0]
                                if restore_reasons
                                else ("재사용 가능한 변이 없음" if inc_used else "캐시 복원 불가")
                            )

    if _should_use_wsl_ext4_staging(gate):
        ext4_venv, env_hash, venv_err = _ensure_wsl_ext4_venv(ROOT, env=env)
        if venv_err or not ext4_venv:
            fallback_reason = f"WSL ext4 스테이징 실패로 /mnt/c 폴백: {venv_err or 'venv 준비 실패'}"
        else:
            st_info, st_err = _stage_workdir_to_wsl_ext4(
                work_root,
                _wsl_repo_hash(ROOT),
                _wsl_slice_label(gate),
                include_mutants=inc_used,
            )
            if st_err or st_info is None:
                fallback_reason = f"WSL ext4 스테이징 실패로 /mnt/c 폴백: {st_err or '작업 사본 복사 실패'}"
            else:
                st_info["ext4_venv"] = ext4_venv
                st_info["env_hash"] = env_hash
                staging = st_info

    defer_cleanup = bool(isinstance(gate, dict) and gate.get("_defer_staging_cleanup"))
    if staging is not None:
        _ACTIVE_WSL_STAGING = staging
        if isinstance(gate, dict):
            gate["_wsl_staging"] = staging

    try:
        run_env = dict(env)
        fk_dir = work_root / "mutants"
        fk_raw_path = fk_dir / "first_killer_raw.jsonl"
        fk_merged_path = fk_dir / "first_killer.jsonl"
        fk_focus_path = fk_dir / "fk_focus.json"
        injected_env_keys: list[str] = []
        if uses_mutmut:
            fk_dir.mkdir(parents=True, exist_ok=True)
            fk_raw_path.unlink(missing_ok=True)
            fk_merged_path.unlink(missing_ok=True)
            fk_focus_path.unlink(missing_ok=True)
            plug_dir = Path(__file__).resolve().parent
            if has_focus:
                focus_payload: dict = {"new_tests": [str(x) for x in focus_list]}
                if old_files or new_only_files:
                    focus_payload["old_test_files"] = old_files
                    focus_payload["new_only_files"] = new_only_files
                fk_focus_path.write_text(
                    json.dumps(focus_payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                    newline="\n",
                )
                if staging is not None:
                    ext4_focus = f"{staging['ext4_workdir']}/mutants/fk_focus.json"
                    ok_cp, cp_err = _copy_file_to_wsl_ext4(fk_focus_path, ext4_focus)
                    if not ok_cp:
                        _cleanup_wsl_ext4_staging(staging)
                        staging = None
                        if isinstance(gate, dict):
                            gate.pop("_wsl_staging", None)
                        fallback_reason = f"WSL ext4 스테이징 실패로 /mnt/c 폴백: fk_focus 복사 실패 ({cp_err})"
                    else:
                        run_env["HARNESS_FK_FOCUS"] = ext4_focus
                if staging is None:
                    run_env["HARNESS_FK_FOCUS"] = _to_wsl_path(fk_focus_path) if os.name == "nt" else str(fk_focus_path)
                injected_env_keys.append("HARNESS_FK_FOCUS")
                if order_enabled:
                    run_env["HARNESS_FK_ORDER"] = "1"
                    injected_env_keys.append("HARNESS_FK_ORDER")
            if staging is not None:
                run_env["HARNESS_FK_OUT"] = f"{staging['ext4_workdir']}/mutants/first_killer_raw.jsonl"
                plug_dir_str = str(staging["ext4_plugin_dir"])
            else:
                run_env["HARNESS_FK_OUT"] = _to_wsl_path(fk_raw_path) if os.name == "nt" else str(fk_raw_path)
                plug_dir_str = _to_wsl_path(plug_dir) if os.name == "nt" else str(plug_dir)
            injected_env_keys.append("HARNESS_FK_OUT")
            prev_pp = run_env.get("PYTHONPATH", "") or (os.environ.get("PYTHONPATH", "") if os.name != "nt" else "")
            run_env["PYTHONPATH"] = f"{plug_dir_str}:{prev_pp}" if prev_pp else plug_dir_str
            injected_env_keys.append("PYTHONPATH")
            prev_pl = run_env.get("PYTEST_PLUGINS", "") or (os.environ.get("PYTEST_PLUGINS", "") if os.name != "nt" else "")
            pl_parts = [x.strip() for x in prev_pl.split(",") if x.strip()]
            if "mutmut_first_killer_plugin" not in pl_parts:
                pl_parts.append("mutmut_first_killer_plugin")
            run_env["PYTEST_PLUGINS"] = ",".join(pl_parts)
            injected_env_keys.append("PYTEST_PLUGINS")

        saved_os_env: dict[str, str | None] = {}
        try:
            if os.name != "nt" and injected_env_keys:
                for k in injected_env_keys:
                    saved_os_env[k] = os.environ.get(k)
                    os.environ[k] = run_env[k]
            code, out = _invoke_run(run, _wrap_mutation_cmd(gate["run"], run_env, work_root), work_root)
        finally:
            if os.name != "nt" and saved_os_env:
                for k, old_v in saved_os_env.items():
                    if old_v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = old_v
            fk_focus_path.unlink(missing_ok=True)
        if _is_wsl_vm_infra_error(code, out):
            return _with_fallback({"error": f"환경 오류(WSL VM 기동 실패, exit {code})\n{out}", "env_error": True})
        # 127 = 명령을 실행하지 못함(run_gates.run 의 도구 없음 · WSL bash 의 command not found).
        # 이때 남은 통계 파일로 판정하면 지난 결과로 통과한다 (WO-H196 r1)
        if code == 127:
            return _with_fallback({"error": f"변이 도구를 실행하지 못함 (exit 127)\n{out}"})
        # B3 · R5: 통계 파일 경로가 작업 폴더 내부인지 검증한 뒤, 격리 여부와 무관하게 사전 삭제하고 종료 0 + 새 파일 생성을 요구한다.
        stats_path, sp_err = _resolve_stats_path_in_workroot(work_root, gate.get("stats_file"))
        if sp_err is not None or stats_path is None:
            return _with_fallback({"error": f"변이 통계 파일 경로 오류: {sp_err}"})
        stats_path.unlink(missing_ok=True)
        if staging is not None:
            norm_sf = stats_path.relative_to(work_root).as_posix()
            if norm_sf:
                _wsl_run_bash(f"rm -f {_shell_sq(staging['ext4_workdir'] + '/' + norm_sf)}", timeout=30)
        code2, out2 = _invoke_run(run, _wrap_mutation_cmd(gate["stats"], env, work_root), work_root)
        if _is_wsl_vm_infra_error(code2, out2):
            return _with_fallback({"error": f"환경 오류(WSL VM 기동 실패, exit {code2})\n{out2}", "env_error": True})
        if code2 == 127:
            return _with_fallback({"error": f"변이 통계 명령을 실행하지 못함 (exit 127)\n{out2}"})
        if code2 != 0:
            return _with_fallback({"error": f"변이 통계 명령 실패 (exit {code2})\n{out2}"})
        if staging is not None:
            ok_ret, ret_err = _retrieve_wsl_ext4_artifacts(
                staging,
                work_root,
                stats_file_rel=stats_file_rel,
                replace_meta=True,
            )
            if not ok_ret:
                return _with_fallback({"error": f"변이 산출물 회수 실패: {ret_err}"})
        if not stats_path.exists():
            return _with_fallback({"error": f"돌연변이 통계 파일 없음: {gate['stats_file']}\n{out}\n{out2}"})
        s = json.loads(stats_path.read_text(encoding="utf-8"))
        counts = {k: s.get(k, 0) for k in ("total", "killed", "timeout", "survived", "no_tests")}
        suspicious = s.get("suspicious", 0)
        suspicious_modules = _scan_suspicious_meta(work_root / "mutants")
        if ("suspicious" not in s or (type(suspicious) is int and suspicious == 0)) and suspicious_modules:
            suspicious = sum(suspicious_modules.values())
        counts["suspicious"] = suspicious

        timeout_v = counts.get("timeout", 0)
        timeout_mutants: list[str] | None = None
        timeout_mutants_total: int | None = None
        if type(timeout_v) is int and timeout_v > 0:
            timeout_mids = _parse_timeout_mutant_ids(out)
            if len(timeout_mids) < timeout_v and out2:
                extra_mids = _parse_timeout_mutant_ids(out2)
                if extra_mids:
                    timeout_mids = sorted(set(timeout_mids) | set(extra_mids))
            if len(timeout_mids) < timeout_v and uses_mutmut:
                res_runner = (
                    gate.get("_run_full")
                    if isinstance(gate, dict) and callable(gate.get("_run_full"))
                    else run
                )
                res_cmd = _build_mutmut_subcmd(gate, ["results"])
                try:
                    rc_res, out_res = _invoke_run(
                        res_runner,
                        _wrap_mutation_cmd(res_cmd, env, work_root),
                        work_root,
                    )
                    if rc_res == 0 and isinstance(out_res, str) and out_res:
                        parsed_res = _parse_timeout_mutant_ids(out_res)
                        if parsed_res:
                            timeout_mids = sorted(set(timeout_mids) | set(parsed_res))
                except Exception:  # noqa: BLE001
                    pass
            timeout_mutants = timeout_mids[:_TIMEOUT_MUTANT_LIMIT]
            timeout_mutants_total = len(timeout_mids)

        new_fk = _load_fk_jsonl(fk_raw_path) if uses_mutmut else {}
        fk_raw_path.unlink(missing_ok=True)
        merged_fk = {**kept_fk, **new_fk}
        if uses_mutmut and merged_fk:
            try:
                _write_fk_jsonl(fk_merged_path, merged_fk)
            except OSError:
                pass

        if inc_src_cfg_key is not None and inc_cur_tests is not None and type(suspicious) is int and suspicious == 0:
            _save_incremental_cache(
                work_root,
                inc_src_cfg_key,
                inc_cur_tests,
                merged_fk,
                stats_file_rel=stats_file_rel,
                key_meta=inc_key_meta,
                slice_key=inc_slice_key,
            )

        res: dict = {"counts": counts, "focus_active": focus_active}
        if timeout_mutants is not None:
            res["timeout_mutants"] = timeout_mutants
            res["timeout_mutants_total"] = timeout_mutants_total
        if uses_mutmut and fk_merged_path.is_file():
            res["first_killer_file"] = str(fk_merged_path)
        if inc_used:
            res["incremental"] = {"reused": inc_reused, "rerun": inc_rerun}
        elif inc_src_cfg_key is not None:
            total_v = counts.get("total", 0)
            res["incremental"] = {"reused": 0, "rerun": total_v if type(total_v) is int else 0}
        if uses_mutmut and inc_skip_reason and (not inc_used or inc_reused == 0):
            res["incremental_skip_reason"] = inc_skip_reason
        if type(suspicious) is int and suspicious > 0:
            res["suspicious_detail"] = {"modules": suspicious_modules, "output": (out or "").strip()}
        return _with_fallback(res)
    finally:
        if staging is not None and not defer_cleanup:
            _cleanup_wsl_ext4_staging(staging)
            if isinstance(gate, dict):
                gate.pop("_wsl_staging", None)


_TIMEOUT_EXIT_CODES = frozenset({36, -24, 24, 152, 255})
_KILLED_EXIT_CODES = frozenset({1, 3, -11, -9, 37})
_TIMEOUT_MUTANT_LIMIT = 50


def _parse_timeout_mutant_ids(text: str) -> list[str]:
    return sorted({
        line.strip().rsplit(":", 1)[0].strip()
        for line in (text or "").splitlines()
        if line.strip().endswith(": timeout") and line.strip().rsplit(":", 1)[0].strip()
    })


def _read_mutant_exit_codes(mutants_dir: Path, target_ids: set[str]) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    if not mutants_dir.is_dir() or not target_ids:
        return out
    for mf in sorted(mutants_dir.rglob("*.meta")):
        try:
            mdoc = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(mdoc, dict):
            continue
        exits = mdoc.get("exit_code_by_key")
        if not isinstance(exits, dict):
            continue
        for key, code in exits.items():
            ks = str(key)
            if ks in target_ids:
                out[ks] = code if isinstance(code, int) and not isinstance(code, bool) else None
    return out


def _build_mutmut_subcmd(gate: dict, subargs: list[str]) -> list[str]:
    """gate['run'] 의 실행 접두(venv · python -m 등)를 유지하고 run 하위 명령을 교체한다."""
    raw = gate.get("run")
    prefix: list[str] = []
    if isinstance(raw, list) and raw:
        parts = [str(x) for x in raw]
        i = 0
        saw_run = False
        while i < len(parts):
            tok = parts[i]
            if tok == "--max-children":
                i += 2
                continue
            if tok.startswith("--max-children="):
                i += 1
                continue
            if tok == "run":
                saw_run = True
                break
            prefix.append(tok)
            i += 1
        if not saw_run:
            prefix = ["mutmut"]
    else:
        prefix = ["mutmut"]
    return [*prefix, *subargs]


def _build_single_mutant_run_cmd(gate: dict, submit_mid: str) -> list[str]:
    """gate['run'] 의 접두 명령을 유지하면서 --max-children 1 과 단일 변이 ID 만 남긴 명령을 만든다."""
    return _build_mutmut_subcmd(gate, ["run", "--max-children", "1", submit_mid])


def recheck_timeout_mutants(gate: dict, run, env: dict[str, str]) -> dict | None:
    """현재 변이 대상의 시간 초과 변이를 --max-children 1 로 단독 재확인하고 갱신된 통계를 돌려준다 (WO-H238)."""
    if not _gate_uses_mutmut(gate):
        return None
    work_root = (
        Path(gate["_mutation_workdir"])
        if isinstance(gate, dict) and gate.get("_mutation_workdir")
        else (_ACTIVE_MUTATION_WORKDIR or ROOT)
    )
    mutants_dir = work_root / "mutants"
    if not mutants_dir.is_dir():
        return None
    def _tail(text: str) -> str:
        return "\n".join((text or "").strip().splitlines()[-30:])

    # 비격리 실행에서 삭제/제외된 과거 파일의 .meta 가 남을 수 있으므로 현재 대상만 반환하는 `mutmut results` 를 정본으로 쓴다.
    staging = _active_staging_for(work_root, gate)
    res_cmd = _build_mutmut_subcmd(gate, ["results"])
    rc_list, out_list = _invoke_run(run, _wrap_mutation_cmd(res_cmd, env, work_root), work_root)
    if _is_wsl_vm_infra_error(rc_list, out_list):
        return {"error": f"환경 오류(WSL VM 기동 실패, exit {rc_list})\n{_tail(out_list)}", "env_error": True}
    if rc_list == 127:
        return {"error": f"변이 목록 명령을 실행하지 못함 (exit 127)\n{_tail(out_list)}"}
    if rc_list != 0:
        return {"error": f"변이 목록 명령 실패 (exit {rc_list})\n{_tail(out_list)}"}
    timeout_mids = _parse_timeout_mutant_ids(out_list)
    if not timeout_mids:
        return {"error": "시간 초과 변이 목록을 mutmut results 에서 찾지 못함 — 단독 재확인 불가"}
    elapsed_by_mid: dict[str, float] = {}
    for mid in timeout_mids:
        submit_mid = mid.replace("__init__.", "")
        cmd = _build_single_mutant_run_cmd(gate, submit_mid)
        t_start = time.monotonic()
        code, out = _invoke_run(run, _wrap_mutation_cmd(cmd, env, work_root), work_root)
        elapsed_by_mid[mid] = round(max(0.0, time.monotonic() - t_start), 3)
        if _is_wsl_vm_infra_error(code, out):
            return {"error": f"환경 오류(WSL VM 기동 실패, exit {code})\n{_tail(out)}", "env_error": True}
        if code == 127:
            return {"error": f"변이 시간 초과 재확인 도구를 실행하지 못함 (exit 127)\n{_tail(out)}"}
        if code != 0:
            return {"error": f"변이 시간 초과 단독 재확인 실패 ({submit_mid}, exit {code})\n{_tail(out)}"}

    lookup_ids = set(timeout_mids) | {m.replace("__init__.", "") for m in timeout_mids}
    stats_path, sp_err = _resolve_stats_path_in_workroot(work_root, gate.get("stats_file"))
    if sp_err is not None or stats_path is None:
        return {"error": f"변이 통계 파일 경로 오류: {sp_err}"}
    stats_path.unlink(missing_ok=True)
    if staging is not None:
        norm_sf = stats_path.relative_to(work_root).as_posix()
        if norm_sf:
            _wsl_run_bash(f"rm -f {_shell_sq(staging['ext4_workdir'] + '/' + norm_sf)}", timeout=30)
    code2, out2 = _invoke_run(run, _wrap_mutation_cmd(gate["stats"], env, work_root), work_root)
    if _is_wsl_vm_infra_error(code2, out2):
        return {"error": f"환경 오류(WSL VM 기동 실패, exit {code2})\n{_tail(out2)}", "env_error": True}
    if code2 == 127:
        return {"error": f"변이 통계 명령을 실행하지 못함 (exit 127)\n{_tail(out2)}"}
    if code2 != 0:
        return {"error": f"변이 통계 명령 실패 (exit {code2})\n{_tail(out2)}"}
    if staging is not None:
        ok_ret, ret_err = _retrieve_wsl_ext4_artifacts(
            staging,
            work_root,
            stats_file_rel=str(gate.get("stats_file") or ""),
            include_fk_raw=False,
            replace_meta=True,
        )
        if not ok_ret:
            return {"error": f"변이 산출물 회수 실패: {ret_err}"}
    if not stats_path.exists():
        return {"error": f"돌연변이 통계 파일 없음: {gate['stats_file']}\n{_tail(out2)}"}
    updated = _read_mutant_exit_codes(mutants_dir, lookup_ids)
    still_timeout = 0
    became_survived = 0
    became_killed = 0
    items: list[dict] = []
    for mid in timeout_mids:
        rc = updated.get(mid)
        if rc is None:
            rc = updated.get(mid.replace("__init__.", ""))
        if rc in _TIMEOUT_EXIT_CODES:
            still_timeout += 1
            outcome = "still_timeout"
        elif rc == 0:
            became_survived += 1
            outcome = "became_survived"
        elif rc in _KILLED_EXIT_CODES:
            became_killed += 1
            outcome = "became_killed"
        else:
            outcome = "other"
        if len(items) < _TIMEOUT_MUTANT_LIMIT:
            items.append({
                "id": mid,
                "outcome": outcome,
                "seconds": elapsed_by_mid.get(mid, 0.0),
            })
    s = json.loads(stats_path.read_text(encoding="utf-8"))
    counts = {k: s.get(k, 0) for k in ("total", "killed", "timeout", "survived", "no_tests")}
    suspicious = s.get("suspicious", 0)
    suspicious_modules = _scan_suspicious_meta(mutants_dir)
    if ("suspicious" not in s or (type(suspicious) is int and suspicious == 0)) and suspicious_modules:
        suspicious = sum(suspicious_modules.values())
    counts["suspicious"] = suspicious
    res: dict = {
        "counts": counts,
        "rechecked": len(timeout_mids),
        "still_timeout": still_timeout,
        "became_survived": became_survived,
        "became_killed": became_killed,
        "items": items,
    }
    if type(suspicious) is int and suspicious > 0:
        res["suspicious_detail"] = {"modules": suspicious_modules, "output": ""}
    return res


def mutation_run_summary(gate: dict) -> dict[str, set[str]] | None:
    """본 변이 실행의 mutants/*.meta 에서 전체 변이 ID · 잡힌 변이 집합을 추출한다 (WO-H214 R6-6 · R7-2)."""
    classify_exit_code = _load_classify_exit_code()
    if not callable(classify_exit_code):
        return None
    work_root = (
        Path(gate["_mutation_workdir"])
        if isinstance(gate, dict) and gate.get("_mutation_workdir")
        else (_ACTIVE_MUTATION_WORKDIR or ROOT)
    )
    mutants_dir = work_root / "mutants"
    if not mutants_dir.is_dir():
        return None
    meta_files = sorted(mutants_dir.rglob("*.meta"))
    if not meta_files:
        return None
    all_mutants: set[str] = set()
    detected_mutants: set[str] = set()
    for mf in meta_files:
        try:
            mdoc = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(mdoc, dict):
            return None
        exits = mdoc.get("exit_code_by_key")
        if not isinstance(exits, dict):
            continue
        for key, code in exits.items():
            mid = str(key)
            all_mutants.add(mid)
            if isinstance(code, int) and not isinstance(code, bool) and classify_exit_code(code) == "detected":
                detected_mutants.add(mid)
    if not all_mutants:
        return None
    return {"all_mutants": all_mutants, "detected_mutants": detected_mutants}


_MUTMUT_CLASS_SEP = "\u01c1"


def _parse_mutmut_generated_name(mutant_key: str) -> tuple[str, str, str, str]:
    """mutmut 변이 키에서 (gen_name, orig_gen_name, orig_fn_name, qual_func) 를 분리한다 (WO-H227 HW-42)."""
    gen_name = mutant_key.rpartition(".")[-1]
    mangled = gen_name.partition("__mutmut_")[0]
    orig_gen_name = f"{mangled}__mutmut_orig"
    if _MUTMUT_CLASS_SEP in mangled:
        first = mangled.index(_MUTMUT_CLASS_SEP)
        last = mangled.rindex(_MUTMUT_CLASS_SEP)
        cls_name = mangled[first + 1 : last]
        orig_fn_name = mangled[last + 1 :]
        qual_func = f"{cls_name}.{orig_fn_name}"
    elif mangled.startswith("x_"):
        orig_fn_name = mangled[2:]
        qual_func = orig_fn_name
    else:
        orig_fn_name = mangled
        qual_func = mangled
    return gen_name, orig_gen_name, orig_fn_name, qual_func


def _index_mutated_module_funcs(
    tree: ast.Module,
) -> tuple[
    dict[tuple[str, str], ast.FunctionDef | ast.AsyncFunctionDef],
    dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
]:
    """모듈 최상위 및 (중첩) 클래스 본문의 함수 노드를 (class_path, name) 과 name 으로 색인한다 (WO-H227 HW-42)."""
    by_class_name: dict[tuple[str, str], ast.FunctionDef | ast.AsyncFunctionDef] = {}
    by_name: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}

    def _walk_body(body: list[ast.stmt], class_path: str) -> None:
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                next_path = f"{class_path}.{stmt.name}" if class_path else stmt.name
                _walk_body(stmt.body, next_path)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                by_class_name.setdefault((class_path, stmt.name), stmt)
                by_name.setdefault(stmt.name, stmt)

    _walk_body(tree.body, "")
    return by_class_name, by_name


def _unparse_normalized_func(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    orig_fn_name: str,
) -> str:
    """함수 이름을 원본 이름으로 치환해 정규화된 소스를 만든 뒤 원래 이름을 복원한다 (WO-H227 HW-42)."""
    saved_name = node.name
    node.name = orig_fn_name
    try:
        return ast.unparse(node)
    finally:
        node.name = saved_name


def _normalized_change_and_preview(orig_src: str, mut_src: str) -> tuple[str, str]:
    """두 정규화 함수 소스의 무문맥(n=0) diff 에서 change_sig 와 preview 를 만든다 (WO-H227 HW-42)."""
    diff_lines = list(
        difflib.unified_diff(orig_src.splitlines(), mut_src.splitlines(), n=0, lineterm="")
    )
    body_lines = (
        diff_lines[2:]
        if len(diff_lines) >= 2 and diff_lines[0].startswith("---") and diff_lines[1].startswith("+++")
        else diff_lines
    )
    sig_lines = [ln for ln in body_lines if ln.startswith(("@@", "-", "+"))]
    change_sig = "\n".join(sig_lines)
    ops = [ln for ln in body_lines if ln.startswith(("-", "+"))]
    first_rem = next((x[1:].strip() for x in ops if x.startswith("-")), "")
    first_add = next((x[1:].strip() for x in ops if x.startswith("+")), "")
    preview = (f"- {first_rem} -> + {first_add}" if (first_rem or first_add) else "")[:120]
    return change_sig, preview


def _lookup_indexed_func(
    by_class_name: dict[tuple[str, str], ast.FunctionDef | ast.AsyncFunctionDef],
    by_name: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    cls_part: str,
    fn_name: str,
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    if cls_part:
        node = by_class_name.get((cls_part, fn_name))
        if node is not None:
            return node
        if _MUTMUT_CLASS_SEP in cls_part:
            node = by_class_name.get((cls_part.replace(_MUTMUT_CLASS_SEP, "."), fn_name))
            if node is not None:
                return node
    node = by_class_name.get(("", fn_name))
    if node is not None:
        return node
    return by_name.get(fn_name)


def _collect_survived_mutants_from_dir(mutants_dir: Path) -> list[dict]:
    if not mutants_dir.is_dir():
        return []
    classify_exit_code = _load_classify_exit_code()
    if not callable(classify_exit_code):
        classify_exit_code = lambda c: "survived" if c == 0 else "other"

    records: list[dict] = []
    for mf in sorted(mutants_dir.rglob("*.meta")):
        try:
            mdoc = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(mdoc, dict):
            continue
        exits = mdoc.get("exit_code_by_key")
        if not isinstance(exits, dict):
            continue
        survived_keys = [
            str(key)
            for key, code in exits.items()
            if isinstance(code, int)
            and not isinstance(code, bool)
            and classify_exit_code(code) == "survived"
        ]
        if not survived_keys:
            continue

        rel_file = mf.relative_to(mutants_dir).as_posix()
        if rel_file.endswith(".meta"):
            rel_file = rel_file[:-5]
        py_name = mf.name[:-5] if mf.name.endswith(".meta") else mf.stem
        py_path = mf.with_name(py_name)

        by_class_name: dict[tuple[str, str], ast.FunctionDef | ast.AsyncFunctionDef] | None = None
        by_name: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] | None = None
        if py_path.is_file():
            try:
                tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel_file)
                by_class_name, by_name = _index_mutated_module_funcs(tree)
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
                by_class_name = None
                by_name = None

        orig_cache: dict[str, tuple[str, str] | None] = {}
        for mid in survived_keys:
            gen_name, orig_gen_name, orig_fn_name, qual_func = _parse_mutmut_generated_name(mid)
            cls_part = qual_func.rpartition(".")[0] if "." in qual_func else ""
            change_sig = ""
            func_body_hash = ""
            preview = ""
            if by_class_name is not None and by_name is not None:
                if orig_gen_name not in orig_cache:
                    orig_node = _lookup_indexed_func(by_class_name, by_name, cls_part, orig_gen_name)
                    if orig_node is not None:
                        orig_src = _unparse_normalized_func(orig_node, orig_fn_name)
                        orig_hash = hashlib.sha256(orig_src.encode("utf-8")).hexdigest()[:16]
                        orig_cache[orig_gen_name] = (orig_src, orig_hash)
                    else:
                        orig_cache[orig_gen_name] = None
                orig_entry = orig_cache[orig_gen_name]
                mut_node = _lookup_indexed_func(by_class_name, by_name, cls_part, gen_name)
                if orig_entry is not None and mut_node is not None:
                    orig_src, func_body_hash = orig_entry
                    mut_src = _unparse_normalized_func(mut_node, orig_fn_name)
                    change_sig, preview = _normalized_change_and_preview(orig_src, mut_src)

            records.append(
                {
                    "id": mid,
                    "file": rel_file,
                    "func": qual_func,
                    "change_sig": change_sig,
                    "func_body_hash": func_body_hash,
                    "preview": preview,
                }
            )

    records.sort(key=lambda r: (r["file"], r["func"], r["id"]))
    return records


def _collect_survived_mutants_wsl(staging: dict) -> list[dict] | None:
    ext4_mutants = f"{staging['ext4_workdir']}/mutants"
    ext4_venv = str(staging.get("ext4_venv") or "")
    adapter_dir_wsl = _to_wsl_path(Path(__file__).resolve().parent)
    py_bin = f"{ext4_venv}/bin/python" if ext4_venv else "python3"
    code = (
        "import importlib.util, json, sys\n"
        "from pathlib import Path\n"
        "ad_dir, m_dir = sys.argv[1], Path(sys.argv[2])\n"
        "if not m_dir.is_dir():\n"
        "    sys.exit(2)\n"
        "spec = importlib.util.spec_from_file_location('_ad', str(Path(ad_dir) / 'adapter.py'))\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "print(json.dumps(mod._collect_survived_mutants_from_dir(m_dir), ensure_ascii=False))\n"
    )
    script = f"{_shell_sq(py_bin)} -c {_shell_sq(code)} {_shell_sq(adapter_dir_wsl)} {_shell_sq(ext4_mutants)}"
    rc, out = _wsl_run_bash(script, timeout=120)
    if rc != 0:
        return None
    try:
        parsed = json.loads((out or "").strip().splitlines()[-1])
        return parsed if isinstance(parsed, list) else None
    except (IndexError, json.JSONDecodeError):
        return None


def _unmeasured_cost_diag(reason: str, label: str = "") -> dict:
    safe_reason = str(reason).encode("utf-8", errors="replace").decode("utf-8")
    shown = (str(label) if label else safe_reason).encode("utf-8", errors="replace").decode("utf-8")
    return {
        "schema": 1,
        "status": "unmeasured",
        "reason": safe_reason,
        "summary_line": f"비용 진단: 미측정 ({shown})",
    }


def collect_mutation_cost_diagnostics(
    gate: dict,
    *,
    focus_active: bool = False,
    incremental: dict | None = None,
    recheck_applied: bool = False,
    timeout_before_recheck: int | None = None,
    timeout_after_recheck: int | None = None,
    top_n: int = 5,
) -> dict:
    """mutants/**/*.meta · mutmut-stats.json · first_killer.jsonl 에서 G6 비차단 비용 진단을 수집한다 (WO-H313)."""
    try:
        work_root = (
            Path(gate["_mutation_workdir"])
            if isinstance(gate, dict) and gate.get("_mutation_workdir")
            else (_ACTIVE_MUTATION_WORKDIR or ROOT)
        )
        isolated = bool(isinstance(gate, dict) and gate.get("_mutation_workdir"))
        mutants_dir = work_root / "mutants"
        limit = max(0, top_n) if type(top_n) is int else 5
        if not mutants_dir.is_dir():
            return _unmeasured_cost_diag("mutants 디렉터리 없음", "mutants 없음")
        meta_files = sorted(mutants_dir.rglob("*.meta"))
        if not meta_files:
            return _unmeasured_cost_diag("*.meta 파일 없음", ".meta 없음")

        reused_mutants = (
            incremental.get("reused")
            if isinstance(incremental, dict) and type(incremental.get("reused")) is int
            else None
        )
        includes_reused_cache = bool(isinstance(reused_mutants, int) and reused_mutants > 0)
        time_basis = (
            "final_meta_worker_elapsed_seconds_including_cache"
            if includes_reused_cache
            else "worker_elapsed_seconds"
        )
        recheck_flag = bool(recheck_applied)
        tb_recheck = timeout_before_recheck if type(timeout_before_recheck) is int else None
        ta_recheck = timeout_after_recheck if type(timeout_after_recheck) is int else None

        notes: list[str] = []
        status = "ok"
        if includes_reused_cache:
            notes.append(f"증분 캐시 재사용 변이 {reused_mutants}개가 최종 .meta 워커 경과 시간에 포함됨")
        if not isolated:
            status = "partial"
            notes.append("비격리 실행으로 이전 .meta 가 섞여 있을 수 있음")
        if recheck_flag:
            notes.append("시간 초과 단독 재확인 이후 최종 .meta 기준이며 재확인 소요 시간(items.seconds)은 합산하지 않음")

        fk_map: dict[str, dict] = {}
        fk_candidates: list[Path] = []
        if isinstance(gate, dict) and isinstance(gate.get("_first_killer_file"), str) and gate["_first_killer_file"].strip():
            fk_candidates.append(Path(gate["_first_killer_file"].strip()))
        fk_candidates.append(mutants_dir / "first_killer.jsonl")
        for cand in fk_candidates:
            if cand.is_file():
                fk_map = _load_fk_jsonl(cand)
                break

        valid_meta_count = 0
        corrupt_meta_count = 0
        mutants_total = 0
        missing_duration_count = 0
        corrupt_exit_count = 0
        killed_old = 0
        killed_new = 0
        killed_unknown = 0
        survived = 0
        timeout = 0
        no_tests = 0
        suspicious = 0
        not_checked = 0
        skipped = 0
        type_check = 0
        interrupted = 0
        total_elapsed_s = 0.0
        file_agg: dict[str, dict] = {}
        func_agg: dict[str, dict] = {}
        mangled_to_mutants: dict[str, set[str]] = {}

        for mf in meta_files:
            try:
                mdoc = json.loads(mf.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                corrupt_meta_count += 1
                continue
            if not isinstance(mdoc, dict):
                corrupt_meta_count += 1
                continue
            exits = mdoc.get("exit_code_by_key")
            if not isinstance(exits, dict):
                corrupt_meta_count += 1
                continue
            valid_meta_count += 1
            if "durations_by_key" not in mdoc:
                durations = {}
            elif not isinstance(mdoc["durations_by_key"], dict):
                durations = {}
                status = "partial"
                notes.append(f"손상된 durations_by_key ({mf.relative_to(mutants_dir).as_posix()})")
            else:
                durations = mdoc["durations_by_key"]
            rel_file = mf.relative_to(mutants_dir).as_posix().removesuffix(".meta")

            for raw_key, code in exits.items():
                key = str(raw_key)
                mutants_total += 1
                canon_key = key.replace("__init__.", "")
                fn_key = canon_key.partition("__mutmut_")[0]
                raw_fn_key = key.partition("__mutmut_")[0]
                mangled_to_mutants.setdefault(fn_key, set()).add(key)
                mangled_to_mutants.setdefault(raw_fn_key, set()).add(key)

                dur = 0.0
                is_survived = False
                if code is None:
                    not_checked += 1
                elif type(code) is not int:
                    corrupt_exit_count += 1
                    status = "partial"
                    continue
                else:
                    raw_d = durations.get(raw_key) if raw_key in durations else durations.get(key)
                    if (
                        isinstance(raw_d, (int, float))
                        and not isinstance(raw_d, bool)
                        and math.isfinite(float(raw_d))
                        and float(raw_d) >= 0.0
                    ):
                        dur = float(raw_d)
                    else:
                        missing_duration_count += 1

                    if code == 0:
                        survived += 1
                        is_survived = True
                    elif code in (5, 33):
                        no_tests += 1
                    elif code == 34:
                        skipped += 1
                    elif code == 37:
                        type_check += 1
                    elif code == 2:
                        interrupted += 1
                    elif code in _TIMEOUT_EXIT_CODES:
                        timeout += 1
                    elif code in (1, 3, -11, -9):
                        if focus_active is True:
                            _fk_k, fk_rec = _lookup_fk(fk_map, key)
                            if isinstance(fk_rec, dict) and type(fk_rec.get("is_new")) is bool:
                                if (
                                    str(fk_rec.get("when") or "call") == "collect"
                                    and "::" not in str(fk_rec.get("nodeid") or "")
                                ):
                                    killed_unknown += 1
                                elif fk_rec["is_new"] is True:
                                    killed_new += 1
                                else:
                                    killed_old += 1
                            else:
                                killed_unknown += 1
                        else:
                            killed_unknown += 1
                    else:
                        suspicious += 1

                total_elapsed_s += dur
                frec = file_agg.setdefault(rel_file, {"mutants": 0, "worker_elapsed_s": 0.0, "survived": 0})
                frec["mutants"] += 1
                frec["worker_elapsed_s"] += dur
                if is_survived:
                    frec["survived"] += 1
                fnrec = func_agg.setdefault(fn_key, {"mutants": 0, "worker_elapsed_s": 0.0, "survived": 0})
                fnrec["mutants"] += 1
                fnrec["worker_elapsed_s"] += dur
                if is_survived:
                    fnrec["survived"] += 1

        if valid_meta_count == 0:
            return _unmeasured_cost_diag("유효한 *.meta 파일 없음", ".meta 오류")

        if corrupt_meta_count > 0:
            status = "partial"
            notes.append(f"손상된 .meta 파일 {corrupt_meta_count}건 건너뜀")
        if corrupt_exit_count > 0:
            notes.append(f"비정수 exit code {corrupt_exit_count}건 건너뜀")
        if missing_duration_count > 0:
            status = "partial"
            notes.append(f"누락·비정상 경과 시간 {missing_duration_count}건(0초 처리)")

        top_files = [
            {
                "file": f,
                "mutants": v["mutants"],
                "worker_elapsed_s": round(v["worker_elapsed_s"], 3),
                "survived": v["survived"],
            }
            for f, v in sorted(
                file_agg.items(),
                key=lambda kv: (-kv[1]["worker_elapsed_s"], -kv[1]["mutants"], kv[0]),
            )[:limit]
        ]
        top_functions = [
            {
                "function": fn,
                "mutants": v["mutants"],
                "worker_elapsed_s": round(v["worker_elapsed_s"], 3),
                "survived": v["survived"],
            }
            for fn, v in sorted(
                func_agg.items(),
                key=lambda kv: (-kv[1]["worker_elapsed_s"], -kv[1]["mutants"], kv[0]),
            )[:limit]
        ]

        stats_status = "ok"
        top_tests_by_baseline: list[dict] = []
        top_tests_by_assoc: list[dict] = []
        stats_path = mutants_dir / "mutmut-stats.json"
        try:
            if not stats_path.is_file():
                raise FileNotFoundError("mutmut-stats.json 없음")
            sdoc = json.loads(stats_path.read_text(encoding="utf-8"))
            if not isinstance(sdoc, dict):
                raise ValueError("mutmut-stats.json 이 객체가 아님")
            has_dur_key = "duration_by_test" in sdoc
            has_assoc_key = "tests_by_mangled_function_name" in sdoc
            dur_by_test = sdoc.get("duration_by_test")
            tests_by_fn = sdoc.get("tests_by_mangled_function_name")
            has_dur = has_dur_key and isinstance(dur_by_test, dict)
            has_assoc = has_assoc_key and isinstance(tests_by_fn, dict)
            if (has_dur_key and not has_dur) or (has_assoc_key and not has_assoc):
                raise ValueError("mutmut-stats.json 필수 항목 타입 오류")
            if not has_dur and not has_assoc:
                raise ValueError("필수 통계 키 없음")

            valid_durs: dict[str, float] = {}
            if has_dur:
                for t_name, raw_t_dur in dur_by_test.items():
                    if not isinstance(t_name, str) or not t_name.strip():
                        continue
                    if (
                        isinstance(raw_t_dur, (int, float))
                        and not isinstance(raw_t_dur, bool)
                        and math.isfinite(float(raw_t_dur))
                        and float(raw_t_dur) >= 0.0
                    ):
                        valid_durs[t_name] = float(raw_t_dur)

            test_to_mutants: dict[str, set[str]] = {}
            if has_assoc:
                for m_fn, t_list in tests_by_fn.items():
                    if not isinstance(t_list, list):
                        continue
                    m_fn_s = str(m_fn)
                    matched_muts = set(mangled_to_mutants.get(m_fn_s, ()))
                    m_fn_norm = m_fn_s.replace("__init__.", "")
                    if m_fn_norm != m_fn_s:
                        matched_muts.update(mangled_to_mutants.get(m_fn_norm, ()))
                    seen_tests_in_fn: set[str] = set()
                    for t_nid in t_list:
                        if not isinstance(t_nid, str) or not t_nid.strip():
                            continue
                        if t_nid in seen_tests_in_fn:
                            continue
                        seen_tests_in_fn.add(t_nid)
                        if matched_muts:
                            test_to_mutants.setdefault(t_nid, set()).update(matched_muts)

            if has_dur and has_assoc:
                baseline_rows = [
                    {
                        "test": t_nid,
                        "baseline_s": round(b_s, 3),
                        "associated_mutants": len(test_to_mutants.get(t_nid, ())),
                        "_raw_b": b_s,
                    }
                    for t_nid, b_s in valid_durs.items()
                ]
                top_tests_by_baseline = [
                    {k: r[k] for k in ("test", "baseline_s", "associated_mutants")}
                    for r in sorted(
                        baseline_rows,
                        key=lambda r: (-r["_raw_b"], -r["associated_mutants"], r["test"]),
                    )[:limit]
                ]
                assoc_union = set(valid_durs.keys()) | set(test_to_mutants.keys())
                assoc_rows = [
                    {
                        "test": t_nid,
                        "baseline_s": round(valid_durs[t_nid], 3) if t_nid in valid_durs else None,
                        "associated_mutants": len(test_to_mutants.get(t_nid, ())),
                        "_raw_b": valid_durs[t_nid] if t_nid in valid_durs else -1.0,
                    }
                    for t_nid in assoc_union
                ]
                top_tests_by_assoc = [
                    {k: r[k] for k in ("test", "baseline_s", "associated_mutants")}
                    for r in sorted(
                        assoc_rows,
                        key=lambda r: (-r["associated_mutants"], -r["_raw_b"], r["test"]),
                    )[:limit]
                ]
            elif has_dur and not has_assoc:
                stats_status = "partial"
                status = "partial"
                notes.append("mutmut-stats.json 에 tests_by_mangled_function_name 누락(연관 변이 미측정)")
                baseline_rows = [
                    {
                        "test": t_nid,
                        "baseline_s": round(b_s, 3),
                        "associated_mutants": None,
                        "_raw_b": b_s,
                    }
                    for t_nid, b_s in valid_durs.items()
                ]
                top_tests_by_baseline = [
                    {k: r[k] for k in ("test", "baseline_s", "associated_mutants")}
                    for r in sorted(
                        baseline_rows,
                        key=lambda r: (-r["_raw_b"], r["test"]),
                    )[:limit]
                ]
                top_tests_by_assoc = []
            else:
                stats_status = "partial"
                status = "partial"
                notes.append("mutmut-stats.json 에 duration_by_test 누락(기준 시간 미측정)")
                top_tests_by_baseline = []
                top_tests_by_assoc = [
                    {
                        "test": t_nid,
                        "baseline_s": None,
                        "associated_mutants": len(muts),
                    }
                    for t_nid, muts in sorted(
                        test_to_mutants.items(),
                        key=lambda kv: (-len(kv[1]), kv[0]),
                    )[:limit]
                ]
        except Exception as exc:
            stats_status = "unmeasured"
            status = "partial"
            top_tests_by_baseline = []
            top_tests_by_assoc = []
            notes.append(f"mutmut-stats.json 미측정 ({type(exc).__name__})")

        tags: list[str] = []
        if status == "partial":
            tags.append("부분")
        if not isolated:
            tags.append("비격리")
        basis_label = "워커 경과·캐시 포함" if includes_reused_cache else "워커 경과"
        tag_str = f"·{'·'.join(tags)}" if tags else ""
        prefix = f"비용 진단({basis_label}{tag_str}, 판정 미사용):"
        parts = [
            f"변이 {mutants_total}개",
            f"합계 {round(total_elapsed_s, 3):.3f}s",
        ]
        if focus_active is True:
            parts.append(f"검출(기존 {killed_old}/신규 {killed_new}/불명 {killed_unknown})")
        else:
            parts.append(f"검출 {killed_old + killed_new + killed_unknown}")
        parts.append(f"생존 {survived}")
        parts.append(f"시간초과 {timeout}")
        if top_files:
            parts.append(f"최장 파일 {top_files[0]['file']}({top_files[0]['worker_elapsed_s']:.3f}s)")
        summary_line = f"{prefix} " + " · ".join(parts)

        payload = {
            "schema": 1,
            "status": status,
            "isolated": isolated,
            "reused_mutants": reused_mutants,
            "includes_reused_cache": includes_reused_cache,
            "recheck_applied": recheck_flag,
            "timeout_before_recheck": tb_recheck,
            "timeout_after_recheck": ta_recheck,
            "time_basis": time_basis,
            "meta_files": valid_meta_count,
            "mutants_total": mutants_total,
            "worker_elapsed_total_s": round(total_elapsed_s, 3),
            "missing_duration_count": missing_duration_count,
            "corrupt_exit_count": corrupt_exit_count,
            "stats_status": stats_status,
            "outcomes": {
                "focus_active": bool(focus_active is True),
                "killed_old": killed_old,
                "killed_new": killed_new,
                "killed_unknown": killed_unknown,
                "survived": survived,
                "timeout": timeout,
                "no_tests": no_tests,
                "suspicious": suspicious,
                "other": {
                    "not_checked": not_checked,
                    "skipped": skipped,
                    "type_check": type_check,
                    "interrupted": interrupted,
                },
            },
            "top_files": top_files,
            "top_functions": top_functions,
            "top_tests_by_baseline": top_tests_by_baseline,
            "top_tests_by_assoc": top_tests_by_assoc,
            "notes": notes,
            "summary_line": summary_line,
        }
        json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return payload
    except Exception as exc:
        return _unmeasured_cost_diag(f"{type(exc).__name__}: {exc}", type(exc).__name__)


def collect_survived_mutants(gate: dict) -> list[dict]:
    """mutants/**/*.meta 와 변이된 .py 에서 생존 변이 정규화 메타 목록을 추출한다 (WO-H227 HW-42)."""
    work_root = (
        Path(gate["_mutation_workdir"])
        if isinstance(gate, dict) and gate.get("_mutation_workdir")
        else (_ACTIVE_MUTATION_WORKDIR or ROOT)
    )
    staging = _active_staging_for(work_root, gate)
    if staging is not None:
        wsl_res = _collect_survived_mutants_wsl(staging)
        if wsl_res is not None:
            return wsl_res
    return _collect_survived_mutants_from_dir(work_root / "mutants")


def _canon_base_nodeid(nid: str) -> str:
    """매개변수화 접미사([...])와 경로 구분자를 정규화한 기준 테스트 함수 nodeid 를 돌려준다 (per_test_mutmut 와 동일 규칙)."""
    s = nid.strip().replace("\\", "/")
    if not s:
        return ""
    file_part, sep, rest = s.partition("::")
    if sep:
        if file_part.startswith("./"):
            file_part = file_part[2:]
        norm_file = posixpath.normpath(file_part) if file_part else ""
        base_rest = rest.split("[", 1)[0]
        return f"{norm_file}::{base_rest}"
    base_only = file_part.split("[", 1)[0]
    if base_only.startswith("./"):
        base_only = base_only[2:]
    return posixpath.normpath(base_only) if base_only else ""


def new_killed_associated_tests_for_mutation(
    gate: dict,
    first_killer_by_mutant: dict[str, dict],
) -> set[str] | None:
    """mutmut-stats.json · *.meta · first_killer 를 결합해 '기존 테스트가 먼저 검출하지 않은' 검출 변이와 연관된 기준 테스트 집합을 반환한다 (HW-37)."""
    if not first_killer_by_mutant:
        return None
    work_root = (
        Path(gate["_mutation_workdir"])
        if isinstance(gate, dict) and gate.get("_mutation_workdir")
        else (_ACTIVE_MUTATION_WORKDIR or ROOT)
    )
    mutants_dir = work_root / "mutants"
    stats_path = mutants_dir / "mutmut-stats.json"
    if not stats_path.is_file() or not mutants_dir.is_dir():
        return None
    try:
        doc = json.loads(stats_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    by_fn = doc.get("tests_by_mangled_function_name") if isinstance(doc, dict) else None
    if not isinstance(by_fn, dict):
        return None
    classify_exit_code = _load_classify_exit_code()
    if not callable(classify_exit_code):
        return None
    meta_files = sorted(mutants_dir.rglob("*.meta"))
    if not meta_files:
        return None
    non_old_mangled: set[str] = set()
    for mf in meta_files:
        try:
            mdoc = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(mdoc, dict):
            return None
        exits = mdoc.get("exit_code_by_key")
        if not isinstance(exits, dict):
            return None
        for key, code in exits.items():
            if not (isinstance(code, int) and not isinstance(code, bool) and classify_exit_code(code) == "detected"):
                continue
            mid = str(key)
            _fk_k, fk_rec = _lookup_fk(first_killer_by_mutant, mid)
            if fk_rec is not None and fk_rec.get("is_new") is False:
                continue
            raw_m = mid.partition("__mutmut_")[0]
            non_old_mangled.add(raw_m)
            non_old_mangled.add(raw_m.replace("__init__.", ""))
    out: set[str] = set()
    for mangled_name, tests in by_fn.items():
        if not isinstance(tests, list) or str(mangled_name) not in non_old_mangled:
            continue
        for t in tests:
            if isinstance(t, str):
                canon = _canon_base_nodeid(t)
                if canon:
                    out.add(canon)
    return out


def associated_tests_for_mutation(gate: dict) -> set[str] | None:
    """mutants/mutmut-stats.json 과 *.meta 에서 검출 변이와 연관된 기준 테스트 nodeid 집합을 반환한다 (WO-H219 HW-31)."""
    work_root = (
        Path(gate["_mutation_workdir"])
        if isinstance(gate, dict) and gate.get("_mutation_workdir")
        else (_ACTIVE_MUTATION_WORKDIR or ROOT)
    )
    mutants_dir = work_root / "mutants"
    stats_path = mutants_dir / "mutmut-stats.json"
    if not stats_path.is_file():
        return None
    try:
        doc = json.loads(stats_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(doc, dict):
        return None
    by_fn = doc.get("tests_by_mangled_function_name")
    if not isinstance(by_fn, dict):
        return None

    detected_mangled: set[str] | None = None
    meta_files = sorted(mutants_dir.rglob("*.meta")) if mutants_dir.is_dir() else []
    classify_exit_code = _load_classify_exit_code() if meta_files else None
    if meta_files and callable(classify_exit_code):
        parsed_any = False
        found_mangled: set[str] = set()
        for mf in meta_files:
            try:
                mdoc = json.loads(mf.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(mdoc, dict):
                continue
            exits = mdoc.get("exit_code_by_key")
            if not isinstance(exits, dict):
                continue
            parsed_any = True
            for key, code in exits.items():
                if isinstance(code, int) and not isinstance(code, bool) and classify_exit_code(code) == "detected":
                    raw_m = str(key).partition("__mutmut_")[0]
                    found_mangled.add(raw_m)
                    found_mangled.add(raw_m.replace("__init__.", ""))
        if parsed_any:
            detected_mangled = found_mangled

    associated: set[str] = set()
    for mangled_name, tests in by_fn.items():
        if not isinstance(tests, list) or not tests:
            continue
        if detected_mangled is not None and str(mangled_name) not in detected_mangled:
            continue
        for t in tests:
            if isinstance(t, str):
                canon = _canon_base_nodeid(t)
                if canon:
                    associated.add(canon)
    return associated


def run_per_test_mutation(gate: dict, run, env: dict[str, str]) -> dict:
    """테스트별 변이 검출 집합과 실행 비용을 수집한다 (WO-H206 · WO-H211)."""
    work_root = (
        Path(gate["_mutation_workdir"])
        if gate.get("_mutation_workdir")
        else (_ACTIVE_MUTATION_WORKDIR or ROOT)
    )
    if os.name == "nt" and (_is_unc_path(ROOT) or _is_unc_path(work_root)):
        bad_path = work_root if _is_unc_path(work_root) else ROOT
        return {
            "error": f"네트워크 경로({bad_path})에서는 WSL 테스트별 변이 수집을 건너뜁니다 — 로컬 드라이브로 옮겨 실행하세요",
            "env_error": True,
        }
    raw_rel = "mutants/per_test_raw.json"
    raw_path = work_root / raw_rel
    raw_path.unlink(missing_ok=True)
    focus_rel = "mutants/focus_new_tests.json"
    focus_path = work_root / focus_rel
    focus_path.unlink(missing_ok=True)

    staging = _active_staging_for(work_root, gate)
    custom = gate.get("per_test")
    if isinstance(custom, list) and custom:
        cmd = [str(c).format(out=raw_rel) for c in custom]
    else:
        rel_script = "adapters/python/per_test_mutmut.py"
        if (work_root / rel_script).is_file():
            script_arg = rel_script
        elif staging is not None and staging.get("ext4_plugin_dir"):
            script_arg = f"{staging['ext4_plugin_dir']}/per_test_mutmut.py"
        else:
            here_script = Path(__file__).resolve().parent / "per_test_mutmut.py"
            script_arg = _to_wsl_path(here_script) if os.name == "nt" else str(here_script)
        cmd = ["python", script_arg, "--out", raw_rel]
        focus_list = gate.get("per_test_focus_new_tests")
        if isinstance(focus_list, list) and not gate.get("per_test_explicit"):
            focus_path.parent.mkdir(parents=True, exist_ok=True)
            focus_path.write_text(
                json.dumps({"new_tests": [str(x) for x in focus_list]}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            if staging is not None:
                ok_fp, fp_err = _copy_file_to_wsl_ext4(focus_path, f"{staging['ext4_workdir']}/{focus_rel}")
                if not ok_fp:
                    return {"error": f"테스트별 변이 focus 파일 스테이징 실패: {fp_err}"}
            cmd.extend(["--focus-new-tests-file", focus_rel])
            fk_raw_arg = gate.get("_first_killer_file")
            fk_candidate = Path(str(fk_raw_arg)) if fk_raw_arg else (work_root / "mutants" / "first_killer.jsonl")
            if fk_candidate.is_file():
                try:
                    fk_arg = fk_candidate.resolve().relative_to(work_root.resolve()).as_posix()
                    if staging is not None:
                        ok_fk, fk_err = _copy_file_to_wsl_ext4(fk_candidate, f"{staging['ext4_workdir']}/{fk_arg}")
                        if not ok_fk:
                            return {"error": f"테스트별 변이 first_killer 파일 스테이징 실패: {fk_err}"}
                except ValueError:
                    fk_arg = _to_wsl_path(fk_candidate) if os.name == "nt" else str(fk_candidate)
                cmd.extend(["--first-killer-file", fk_arg])

    try:
        if staging is not None:
            _wsl_run_bash(f"rm -f {_shell_sq(staging['ext4_workdir'] + '/' + raw_rel)}", timeout=30)
        code, out = _invoke_run(run, _wrap_mutation_cmd(cmd, env, work_root), work_root)
        if staging is not None and code == 0:
            ok_ret, ret_err = _retrieve_wsl_ext4_artifacts(
                staging,
                work_root,
                include_per_test_raw=True,
                include_fk_raw=False,
                replace_meta=False,
                include_meta=False,
                include_stats=False,
            )
            if not ok_ret:
                return {"error": f"테스트별 변이 산출물 회수 실패: {ret_err}"}
    finally:
        focus_path.unlink(missing_ok=True)
    if code == 127:
        return {"error": f"테스트별 변이 수집 명령을 실행하지 못함 (exit 127)\n{out}"}
    if code != 0:
        return {"error": f"테스트별 변이 수집 실패 (exit {code})\n{out}"}
    if not raw_path.is_file():
        return {"error": f"테스트별 변이 산출물 없음: {raw_rel}\n{out}"}
    try:
        doc = json.loads(raw_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {"error": f"테스트별 변이 산출물 파싱 실패: {exc}"}
    if not isinstance(doc, dict) or not isinstance(doc.get("tests"), dict) or not isinstance(doc.get("mutants"), dict):
        return {"error": f"테스트별 변이 산출물 형식 오류: {raw_rel}"}
    return doc


_MODULE_HEADER_KEY_RE = re.compile(r"^[\s#/*\"'`;!-]*(guards|technique|checklist)\s*:", re.IGNORECASE)
_DIFF_TEST_DEF_RE = re.compile(r"^(\s*)(?:async\s+)?def\s+(test\w*)\s*\(")


def _leading_comments(lines: list[str], start_lineno: int) -> list[str]:
    """데코레이터/선언 바로 위에 빈 줄 없이 붙어 있는 `#` 주석 블록(모듈 머리말 키 줄 제외)."""
    collected: list[str] = []
    idx = start_lineno - 2
    while idx >= 0:
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped.startswith("#"):
            break
        if not _MODULE_HEADER_KEY_RE.match(stripped):
            collected.append(raw)
        idx -= 1
    collected.reverse()
    return collected


def extract_test_functions(source_text: str, rel_path: str) -> tuple[list[dict], str | None]:
    """테스트 모듈에서 테스트 함수 목록과 함수 범위 텍스트(클래스 머리말 포함, 모듈 머리말 제외)를 추출한다 (WO-H206)."""
    try:
        tree = ast.parse(source_text, filename=rel_path)
    except (SyntaxError, ValueError) as exc:
        lineno = getattr(exc, "lineno", None) or 1
        msg = getattr(exc, "msg", str(exc))
        return [], f"문법 오류 ({rel_path}:{lineno}): {msg}"

    lines = source_text.splitlines()
    found: list[dict] = []

    def visit_suite(body: list[ast.stmt], class_chain: list[str], class_context: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                c_start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                c_parts = _leading_comments(lines, c_start)
                c_doc = ast.get_docstring(node, clean=False)
                if c_doc:
                    c_parts.append(c_doc)
                next_ctx = "\n".join(p for p in [class_context, *c_parts] if p)
                visit_suite(node.body, [*class_chain, node.name], next_ctx)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                f_start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                f_end = getattr(node, "end_lineno", None) or node.lineno
                lead = _leading_comments(lines, f_start)
                body_text = "\n".join(lines[f_start - 1 : f_end])
                scope_chunks = [p for p in [class_context, *lead, body_text] if p]
                qualname = "::".join([*class_chain, node.name]) if class_chain else node.name
                found.append(
                    {
                        "qualname": qualname,
                        "name": node.name,
                        "nodeid": f"{rel_path}::{qualname}",
                        "lineno": f_start,
                        "end_lineno": f_end,
                        "scope_text": "\n".join(scope_chunks),
                    }
                )

    visit_suite(tree.body, [], "")
    return found, None


def extract_diff_test_defs(lines: list[str]) -> list[str]:
    """unified diff 의 추가/삭제 줄 목록에서 테스트 함수 정의 이름(유니코드 식별자 포함)을 순서대로 추출한다."""
    out: list[str] = []
    for ln in lines:
        m = _DIFF_TEST_DEF_RE.match(ln)
        if m and m.group(2).isidentifier() and m.group(2) not in out:
            out.append(m.group(2))
    return out


_BODY_STMT_PREFIXES = (
    "assert ",
    "assert(",
    "return",
    "raise ",
    "yield",
    "pass",
    "if ",
    "elif ",
    "else:",
    "for ",
    "while ",
    "with ",
    "try:",
    "except",
    "finally:",
)


def _is_valid_new_test_indent(hunk_ops: list[tuple[str, str]], def_idx: int, def_indent: int) -> bool:
    """def_indent > 0 인 새 테스트가 클래스 메서드인지(True), 기존 함수/문장 블록 안 중첩 함수인지(False) 판별 (맹검 r1 F03)."""
    if def_indent == 0:
        return True
    nearest_same: str | None = None
    for p in range(def_idx - 1, -1, -1):
        op_p, txt_p = hunk_ops[p]
        if op_p == "-":
            continue
        s_p = txt_p.strip()
        if not s_p or s_p.startswith("#"):
            continue
        ind_p = len(txt_p.expandtabs(4)) - len(txt_p.expandtabs(4).lstrip())
        if ind_p < def_indent:
            return s_p.startswith("class ")
        if ind_p == def_indent and nearest_same is None:
            nearest_same = s_p
    if nearest_same is not None:
        if any(nearest_same == kw or nearest_same.startswith(kw) for kw in _BODY_STMT_PREFIXES):
            return False
        if not nearest_same.startswith(("def ", "async def ", "@", "class ")):
            return False
    return True


def hunk_modifies_existing(hunk_ops: list[tuple[str, str]]) -> bool:
    """hunk 연산 목록((' ', text) | ('+', text) | ('-', text))에서 기존 테스트/코드 수정이 포함되었는지 판별한다 (r1 F12, r2 R2-01, 맹검 F03)."""
    minus_lines = [txt for op, txt in hunk_ops if op == "-"]
    if minus_lines:
        return True
    plus_lines = [txt for op, txt in hunk_ops if op == "+"]
    if not plus_lines:
        return False

    # 연속된 '+' 줄 묶음마다 AST 파싱을 먼저 시도해 여러 줄 데코레이터(@parametrize(...))나
    # 여러 줄 함수 서명(def test_x(\n a,\n):)으로만 이루어진 순수 신규 테스트 추가를 정확히 가려낸다 (r2 R2-01).
    plus_indices = [idx for idx, (op, _) in enumerate(hunk_ops) if op == "+"]
    covered_plus: set[int] = set()

    run_start = 0
    while run_start < len(hunk_ops):
        if hunk_ops[run_start][0] != "+":
            run_start += 1
            continue
        run_end = run_start
        while run_end < len(hunk_ops) and hunk_ops[run_end][0] == "+":
            run_end += 1
        block_lines = [hunk_ops[k][1] for k in range(run_start, run_end)]
        non_empty_inds = [
            len(ln.expandtabs(4)) - len(ln.expandtabs(4).lstrip())
            for ln in block_lines
            if ln.strip()
        ]
        min_ind = min(non_empty_inds) if non_empty_inds else 0
        dedented = textwrap.dedent("\n".join(block_lines))
        parsed_ok = False
        if _is_valid_new_test_indent(hunk_ops, run_start, min_ind):
            # 첫 비빈 줄이 주석인데 그 뒤 def 와 들여쓰기가 다르면(기존 함수 꼬리 주석 + 새 top-level def) AST 일괄 통과에서 제외 (맹검 F03)
            first_non_empty_ind = non_empty_inds[0] if non_empty_inds else 0
            has_mixed_comment_indent = first_non_empty_ind != min_ind
            if not has_mixed_comment_indent:
                try:
                    mod = ast.parse(dedented)
                    if mod.body and all(
                        isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name.startswith("test")
                        for stmt in mod.body
                    ):
                        for k in range(run_start, run_end):
                            covered_plus.add(k)
                        parsed_ok = True
                except (SyntaxError, ValueError):
                    parsed_ok = False

        if not parsed_ok:
            # 같은 '+' 묶음 안에 기존 함수 꼬리 줄과 새 def 가 섞인 경우(F12 · F03) 줄 단위로 새 함수 영역만 표시
            i = run_start
            while i < run_end:
                txt = hunk_ops[i][1]
                m = _DIFF_TEST_DEF_RE.match(txt)
                if m and m.group(2).isidentifier():
                    def_indent = len(m.group(1).expandtabs(4))
                    if not _is_valid_new_test_indent(hunk_ops, i, def_indent):
                        i += 1
                        continue
                    k = i - 1
                    paren_balance = 0
                    while k >= run_start:
                        prev_raw = hunk_ops[k][1]
                        prev_s = prev_raw.strip()
                        prev_ind = len(prev_raw.expandtabs(4)) - len(prev_raw.expandtabs(4).lstrip())
                        paren_balance += prev_s.count(")") + prev_s.count("]") + prev_s.count("}")
                        paren_balance -= prev_s.count("(") + prev_s.count("[") + prev_s.count("{")
                        if not prev_s or (prev_ind == def_indent and prev_s.startswith(("#", "@"))) or paren_balance > 0:
                            covered_plus.add(k)
                            k -= 1
                        else:
                            break
                    covered_plus.add(i)
                    sig_balance = txt.count("(") - txt.count(")")
                    j = i + 1
                    while j < run_end:
                        sub_txt = hunk_ops[j][1]
                        sub_s = sub_txt.strip()
                        if not sub_s:
                            covered_plus.add(j)
                            j += 1
                            continue
                        if sig_balance > 0:
                            sig_balance += sub_txt.count("(") - sub_txt.count(")")
                            covered_plus.add(j)
                            j += 1
                            continue
                        sub_ind = len(sub_txt.expandtabs(4)) - len(sub_txt.expandtabs(4).lstrip())
                        if sub_ind > def_indent:
                            covered_plus.add(j)
                            j += 1
                        else:
                            break
                    i = j
                    continue
                i += 1
        run_start = run_end

    for idx in plus_indices:
        if idx not in covered_plus and hunk_ops[idx][1].strip():
            return True
    return False


def survivors(run_full, env: dict[str, str]) -> list[str]:
    work_root = _ACTIVE_MUTATION_WORKDIR or ROOT
    out = []
    for line in _invoke_run(run_full, _wrap_mutation_cmd(["mutmut", "results"], env, work_root), work_root).splitlines():
        if line.strip().endswith(": survived"):
            out.append(line.strip().rsplit(":", 1)[0])
    return out


def _extract_raise_stmt(hunk: list[tuple[int, str]], changed_indices: set[int]) -> tuple[list[str], set[int]] | None:
    """hunk 에서 changed_indices 를 포함하는 단일 raise 문을 찾는다."""
    for start_idx, (_, text) in enumerate(hunk):
        if not re.match(r"^\s*raise\b", text):
            continue
        for end_idx in range(start_idx + 1, len(hunk) + 1):
            hunk_indices = {hunk[k][0] for k in range(start_idx, end_idx)}
            chunk_lines = [t for (_, t) in hunk[start_idx:end_idx]]
            code = textwrap.dedent("\n".join(chunk_lines))
            try:
                tree = ast.parse(code)
            except (SyntaxError, ValueError):
                continue
            if len(tree.body) == 1 and isinstance(tree.body[0], ast.Raise):
                if end_idx < len(hunk) and hunk[end_idx][1].lstrip().startswith("from "):
                    continue
                if hunk_indices & changed_indices:
                    return chunk_lines, hunk_indices
    return None


def _extract_multiline_raise_diff(diff: list[str]) -> tuple[list[str], list[str]] | None:
    """mutmut unified diff 에서 여러 줄 raise 문의 이전/이후 문장을 복원한다."""
    hunk_lines = [
        d for d in diff
        if d.startswith(" ") or (d.startswith("-") and not d.startswith("---")) or (d.startswith("+") and not d.startswith("+++"))
    ]
    if not hunk_lines:
        return None

    old_hunk = [(i, d[1:]) for i, d in enumerate(hunk_lines) if d.startswith(" ") or d.startswith("-")]
    new_hunk = [(i, d[1:]) for i, d in enumerate(hunk_lines) if d.startswith(" ") or d.startswith("+")]

    removed_changed = {i for i, d in enumerate(hunk_lines) if d.startswith("-") and not d.startswith("---")}
    added_changed = {i for i, d in enumerate(hunk_lines) if d.startswith("+") and not d.startswith("+++")}

    old_res = _extract_raise_stmt(old_hunk, removed_changed)
    new_res = _extract_raise_stmt(new_hunk, added_changed)
    if old_res is None or new_res is None:
        return None

    old_lines, old_indices = old_res
    new_lines, new_indices = new_res
    raise_indices = old_indices | new_indices

    all_changed = removed_changed | added_changed
    # diff 안의 모든 변경이 raise 문 안에서만 일어났어야 한다 (N05, N13 방지)
    if not all_changed or not all_changed.issubset(raise_indices):
        return None

    if not (removed_changed & old_indices) or not (added_changed & new_indices):
        return None

    return old_lines, new_lines


def _parse_survivor_diff_lines(diff: list[str]) -> tuple[list[str], list[str]]:
    raw_removed = [d[1:] for d in diff if d.startswith("-") and not d.startswith("---")]
    raw_added = [d[1:] for d in diff if d.startswith("+") and not d.startswith("+++")]
    if not raw_removed or not raw_added:
        return raw_removed, raw_added

    # 한 줄 raise 인 경우 기존 동작 유지 (S1, D01)
    if (
        len(raw_removed) == 1
        and len(raw_added) == 1
        and re.match(r"^\s*raise\b", raw_removed[0])
        and re.match(r"^\s*raise\b", raw_added[0])
    ):
        try:
            tree_r = ast.parse(textwrap.dedent(raw_removed[0]))
            tree_a = ast.parse(textwrap.dedent(raw_added[0]))
            if (
                len(tree_r.body) == 1
                and isinstance(tree_r.body[0], ast.Raise)
                and len(tree_a.body) == 1
                and isinstance(tree_a.body[0], ast.Raise)
            ):
                return raw_removed, raw_added
        except (SyntaxError, ValueError):
            pass

    # 여러 줄 diff 에서 문맥(context) 줄을 포함해 raise 문 복원 시도
    multi_raise = _extract_multiline_raise_diff(diff)
    if multi_raise is not None:
        return multi_raise

    return raw_removed, raw_added


def _slice_normalized_func_lines(
    py_lines: list[str],
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    orig_fn_name: str,
) -> list[str] | None:
    if node.lineno is None or node.end_lineno is None:
        return None
    dec_lines = [d.lineno for d in node.decorator_list if getattr(d, "lineno", None) is not None]
    start = min([node.lineno, *dec_lines]) - 1
    end = node.end_lineno
    if start < 0 or end > len(py_lines) or start >= end:
        return None
    def_rel = node.lineno - 1 - start
    if def_rel < 0 or def_rel >= (end - start):
        return None
    chunk = list(py_lines[start:end])
    chunk[def_rel] = re.sub(
        r"^(\s*(?:async\s+)?def\s+)" + re.escape(node.name) + r"\b",
        lambda m: f"{m.group(1)}{orig_fn_name}",
        chunk[def_rel],
        count=1,
    )
    return chunk


def _survivor_diffs_from_dir(mutants_dir: Path, mids: list[str]) -> dict[str, tuple[list[str], list[str]]]:
    if not mids or not mutants_dir.is_dir():
        return {}
    wanted = set(mids)
    by_py: dict[Path, list[str]] = {}
    found: set[str] = set()
    for mf in sorted(mutants_dir.rglob("*.meta")):
        try:
            mdoc = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(mdoc, dict):
            continue
        exits = mdoc.get("exit_code_by_key")
        if not isinstance(exits, dict):
            continue
        matched = [str(k) for k in exits if str(k) in wanted and str(k) not in found]
        if not matched:
            continue
        py_name = mf.name[:-5] if mf.name.endswith(".meta") else mf.stem
        py_path = mf.with_name(py_name)
        if not py_path.is_file():
            continue
        by_py.setdefault(py_path, []).extend(matched)
        found.update(matched)
        if found >= wanted:
            break

    out: dict[str, tuple[list[str], list[str]]] = {}
    for py_path, file_mids in by_py.items():
        try:
            py_text = py_path.read_text(encoding="utf-8")
            tree = ast.parse(py_text, filename=py_path.name)
            by_class_name, by_name = _index_mutated_module_funcs(tree)
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue
        py_lines = py_text.splitlines()
        orig_cache: dict[str, list[str] | None] = {}
        for mid in file_mids:
            gen_name, orig_gen_name, orig_fn_name, qual_func = _parse_mutmut_generated_name(mid)
            cls_part = qual_func.rpartition(".")[0] if "." in qual_func else ""
            cache_key = f"{cls_part}::{orig_gen_name}"
            if cache_key not in orig_cache:
                orig_node = _lookup_indexed_func(by_class_name, by_name, cls_part, orig_gen_name)
                orig_cache[cache_key] = (
                    _slice_normalized_func_lines(py_lines, orig_node, orig_fn_name)
                    if orig_node is not None
                    else None
                )
            orig_lines = orig_cache[cache_key]
            mut_node = _lookup_indexed_func(by_class_name, by_name, cls_part, gen_name)
            if orig_lines is None or mut_node is None:
                continue
            mut_lines = _slice_normalized_func_lines(py_lines, mut_node, orig_fn_name)
            if mut_lines is None:
                continue
            diff_lines = list(difflib.unified_diff(orig_lines, mut_lines, n=3, lineterm=""))
            if not diff_lines:
                continue
            out[mid] = _parse_survivor_diff_lines(diff_lines)
    return out


def _survivor_diffs_wsl(staging: dict, mids: list[str]) -> dict[str, tuple[list[str], list[str]]]:
    ext4_mutants = f"{staging['ext4_workdir']}/mutants"
    ext4_venv = str(staging.get("ext4_venv") or "")
    adapter_dir_wsl = _to_wsl_path(Path(__file__).resolve().parent)
    py_bin = f"{ext4_venv}/bin/python" if ext4_venv else "python3"
    code = (
        "import importlib.util, json, sys\n"
        "from pathlib import Path\n"
        "ad_dir, m_dir = sys.argv[1], Path(sys.argv[2])\n"
        "mids = json.load(sys.stdin)\n"
        "spec = importlib.util.spec_from_file_location('_ad', str(Path(ad_dir) / 'adapter.py'))\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "res = mod._survivor_diffs_from_dir(m_dir, mids)\n"
        "print(json.dumps({k: [list(v[0]), list(v[1])] for k, v in res.items()}, ensure_ascii=False))\n"
    )
    script = (
        f"{_shell_sq(py_bin)} -c {_shell_sq(code)} "
        f"{_shell_sq(adapter_dir_wsl)} {_shell_sq(ext4_mutants)}"
    )
    rc, out = _wsl_run_bash(script, timeout=120, stdin_text=json.dumps(mids))
    if rc != 0:
        return {}
    try:
        parsed = json.loads((out or "").strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {
        str(k): (list(v[0]), list(v[1]))
        for k, v in parsed.items()
        if isinstance(v, list) and len(v) == 2 and isinstance(v[0], list) and isinstance(v[1], list)
    }


def survivor_diffs(mids: list[str], run_full, env: dict[str, str]) -> dict[str, tuple[list[str], list[str]]]:
    """생존 변이 목록의 diff 를 mutants/**/*.meta 와 변이 .py 에서 일괄 추출한다.

    실패하거나 누락된 변이는 결과 딕셔너리에서 빼 호출자가 survivor_diff 단건 조회로 폴백하게 한다.
    """
    if not mids:
        return {}
    work_root = _ACTIVE_MUTATION_WORKDIR or ROOT
    staging = _active_staging_for(work_root)
    if staging is not None:
        return _survivor_diffs_wsl(staging, mids)
    return _survivor_diffs_from_dir(work_root / "mutants", mids)


def survivor_diff(mid: str, run_full, env: dict[str, str]) -> tuple[list[str], list[str]]:
    work_root = _ACTIVE_MUTATION_WORKDIR or ROOT
    diff = _invoke_run(run_full, _wrap_mutation_cmd(["mutmut", "show", mid], env, work_root), work_root).splitlines()
    return _parse_survivor_diff_lines(diff)


def _message_only(removed: str | list[str], added: str | list[str]) -> bool:
    """두 코드 조각이 같은 예외를 raise 하고, 인자만 문자열 리터럴 · None 사이에서 바뀌었는가."""
    code_a = removed if isinstance(removed, str) else "\n".join(removed)
    code_b = added if isinstance(added, str) else "\n".join(added)
    try:
        mod_a = ast.parse(textwrap.dedent(code_a).strip())
        mod_b = ast.parse(textwrap.dedent(code_b).strip())
    except (SyntaxError, ValueError):
        return False
    if len(mod_a.body) != 1 or len(mod_b.body) != 1:
        return False
    ra, rb = mod_a.body[0], mod_b.body[0]
    if not isinstance(ra, ast.Raise) or not isinstance(rb, ast.Raise):
        return False
    if ra.cause is not None or rb.cause is not None:
        return False
    ca, cb = ra.exc, rb.exc
    if not isinstance(ca, ast.Call) or not isinstance(cb, ast.Call):
        return False
    if ast.dump(ca.func) != ast.dump(cb.func):
        return False
    if ca.keywords or cb.keywords:
        return False
    if len(ca.args) > 1 or len(cb.args) > 1:
        return False

    def _arg_val(call: ast.Call):
        if not call.args:
            return None
        arg = call.args[0]
        if not isinstance(arg, ast.Constant):
            return ...
        return arg.value

    va, vb = _arg_val(ca), _arg_val(cb)
    if va is ... or vb is ...:
        return False
    return (va is None or isinstance(va, str)) and (vb is None or isinstance(vb, str))


def equivalent(rule: str, removed: list[str], added: list[str]) -> bool:
    """어댑터가 아는 등가 규칙. 모르는 규칙이면 거짓(제외하지 않음)."""
    if rule == "raise-message":
        if not removed or not added:
            return False
        return _message_only(removed, added)
    return False


def doctor() -> list[tuple[str, bool, str]]:
    """도구 설치 점검 (harness/doctor.py 가 부른다). 판정이 아니라 환경 확인이다."""
    import importlib.util
    import subprocess

    out: list[tuple[str, bool, str]] = []
    for mod in ("pytest", "hypothesis", "pytest_cov", "pytest_timeout"):
        out.append((f"Python 모듈 {mod}", importlib.util.find_spec(mod) is not None, ""))
    scripts = Path(sys.executable).parent
    for tool in ("mypy", "xenon", "bandit"):
        found_local = any((scripts / n).is_file() for n in (tool, tool + ".exe"))
        if found_local:
            out.append((f"도구 {tool}", True, str(scripts)))
        else:
            found_path = shutil.which(tool)
            if found_path:
                out.append((f"도구 {tool}", True, found_path))
            else:
                out.append((f"도구 {tool}", False, f"{scripts}, PATH"))
    if os.name == "nt":
        if os.environ.get("HARNESS_DOCTOR_SKIP_WSL") == "1":
            out.append((
                "WSL 변이 도구 (.venv-wsl/bin/mutmut)",
                True,
                "--no-wsl 건너뜀 (G6 사용 시 WSL 준비 후 setup_env.py 재실행)",
            ))
        elif _is_unc_path(ROOT):
            out.append((
                "WSL 변이 도구 (.venv-wsl/bin/mutmut)",
                True,
                "네트워크 경로(\\\\server)에서는 WSL 을 쓸 수 없어 건너뜀 (G6 사용 시 로컬 드라이브에서 실행)",
            ))
        else:
            venv = ROOT / ".venv-wsl" / "bin" / "mutmut"
            try:
                venv_ok = venv.exists()
            except OSError:
                venv_ok = os.path.lexists(venv)
            out.append((
                "WSL 변이 도구 (.venv-wsl/bin/mutmut)",
                venv_ok,
                "없으면 python adapters/python/setup_env.py 실행 (G6 없이 시작하려면 --no-wsl)",
            ))
    else:
        mm_cmd = resolve_command(["mutmut", "--version"])
        try:
            ok_mm = subprocess.run(mm_cmd, capture_output=True).returncode == 0
            detail_mm = "" if ok_mm else "설치 필요: pip install -e '.[test]'"
        except OSError:
            ok_mm = False
            detail_mm = "설치 필요: pip install -e '.[test]'"
        out.append(("변이 도구 mutmut", ok_mm, detail_mm))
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

