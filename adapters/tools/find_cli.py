"""실행 파일 탐색 공통 모듈 (WO-H246).

네 도구(review_run · harness_models · codex_audit · delegate_feedback)가 같은 순서로
실행 파일을 찾고, 못 찾았을 때 찾아본 곳과 경로 지정 방법을 한 번에 안내한다.

순서:
  1. 직접 지정한 경로(explicit)
  2. (예외: Windows 의 codex 만 %APPDATA%\\npm\\codex.cmd — 아래 주석 참고)
  3. PATH (shutil.which)
  4. OS 별 알려진 설치 위치

nvm · Volta 처럼 버전이 여럿 깔리는 곳은 추측해 고르지 않고 경로를 직접 지정하라고 안내한다.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import shutil
import sys


@dataclass(frozen=True)
class CliResult:
    """실행 파일 탐색 결과."""

    path: str | None
    method: str  # "explicit" | "npm" | "path" | "known" | "not_found"
    searched: tuple[str, ...]


def _add_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def _is_path_like(value: str) -> bool:
    if "/" in value or "\\" in value:
        return True
    if os.sep in value:
        return True
    if os.altsep and os.altsep in value:
        return True
    return False


def _is_runnable_file(path: str) -> bool:
    if not path or not os.path.isfile(path):
        return False
    # Windows 는 실행 비트 대신 확장자로 실행하므로 os.X_OK 를 보지 않는다 (WSL/POSIX 모의 시험 호환)
    if os.name == "nt":
        return True
    return os.access(path, os.X_OK)


def _windows_npm_codex() -> str | None:
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        return None
    return os.path.join(appdata, "npm", "codex.cmd")


def _windows_known_candidates(name: str) -> list[str]:
    appdata = os.environ.get("APPDATA", "")
    localapp = os.environ.get("LOCALAPPDATA", "")
    userprofile = os.environ.get("USERPROFILE", "")
    key = name.strip().lower()
    candidates: list[str] = []

    if key == "claude":
        if appdata:
            candidates.append(
                os.path.join(
                    appdata, "npm", "node_modules", "@anthropic-ai", "claude-code", "bin", "claude.exe"
                )
            )
            candidates.append(os.path.join(appdata, "npm", "claude.cmd"))
        if userprofile:
            candidates.append(os.path.join(userprofile, ".local", "bin", "claude.exe"))
        if localapp:
            candidates.append(os.path.join(localapp, "Programs", "claude", "claude.exe"))
    elif key == "codex":
        if appdata:
            candidates.append(os.path.join(appdata, "npm", "codex.exe"))
        if userprofile:
            candidates.append(os.path.join(userprofile, ".local", "bin", "codex.exe"))
        if localapp:
            candidates.append(os.path.join(localapp, "Programs", "codex", "codex.exe"))
    elif key == "agy":
        if localapp:
            candidates.append(os.path.join(localapp, "agy", "bin", "agy.exe"))
        if userprofile:
            candidates.append(os.path.join(userprofile, ".local", "bin", "agy.exe"))
    else:
        if userprofile:
            candidates.append(os.path.join(userprofile, ".local", "bin", f"{name}.exe"))
        if appdata:
            candidates.append(os.path.join(appdata, "npm", f"{name}.cmd"))

    return candidates


_POSIX_HOMEBREW_BIN = "/opt/homebrew/bin"
_POSIX_USR_LOCAL_BIN = "/usr/local/bin"


def _posix_known_dirs() -> list[str]:
    # nvm · Volta 등 버전이 여럿인 곳은 추측하지 않고 경로 직접 지정으로 안내한다.
    home = os.environ.get("HOME", "")
    dirs: list[str] = []
    if home:
        dirs.append(os.path.join(home, ".local", "bin"))
    if sys.platform == "darwin":
        dirs.append(_POSIX_HOMEBREW_BIN)
    dirs.append(_POSIX_USR_LOCAL_BIN)
    if home:
        dirs.append(os.path.join(home, ".npm-global", "bin"))
    return dirs


def find_cli(name: str, explicit: str = "") -> CliResult:
    """실행 파일을 찾아 (경로, 찾은 방법, 찾아본 곳 목록) 을 돌려준다."""
    searched: list[str] = []
    exp = explicit.strip()

    if exp:
        if _is_path_like(exp) or (exp.lower().endswith(".py") and os.path.isfile(exp)):
            _add_unique(searched, exp)
            if os.path.isfile(exp):
                return CliResult(exp, "explicit", tuple(searched))
            return CliResult(None, "not_found", tuple(searched))
        _add_unique(searched, f"PATH ({exp})")
        found = shutil.which(exp)
        if found:
            return CliResult(found, "explicit", tuple(searched))
        return CliResult(None, "not_found", tuple(searched))

    raw_name = name.strip()
    if not raw_name:
        return CliResult(None, "not_found", ())

    # 맨 이름이 현재 작업 폴더의 일반 파일과 겹쳐도 경로 지정으로 오인하지 않는다.
    if _is_path_like(raw_name):
        _add_unique(searched, raw_name)
        if os.path.isfile(raw_name):
            return CliResult(raw_name, "explicit", tuple(searched))
        return CliResult(None, "not_found", tuple(searched))

    if os.name == "nt" and raw_name.lower() == "codex":
        # Windows PATH 에 구버전이 먼저 잡혀 새 모델을
        # 거부하거나 기존 사용자가 다른 버전을 쓰게 되는 일을 막기 위해 Windows codex 만
        # %APPDATA%\npm\codex.cmd 를 PATH 보다 먼저 본다.
        npm_codex = _windows_npm_codex()
        if npm_codex:
            _add_unique(searched, npm_codex)
            if _is_runnable_file(npm_codex):
                return CliResult(npm_codex, "npm", tuple(searched))

    _add_unique(searched, f"PATH ({raw_name})")
    found = shutil.which(raw_name)
    if found:
        return CliResult(found, "path", tuple(searched))

    if os.name == "nt":
        candidates = _windows_known_candidates(raw_name)
    else:
        candidates = [os.path.join(d, raw_name) for d in _posix_known_dirs()]

    for cand in candidates:
        _add_unique(searched, cand)
        if _is_runnable_file(cand):
            return CliResult(cand, "known", tuple(searched))

    return CliResult(None, "not_found", tuple(searched))


def format_not_found(
    name: str,
    result: CliResult,
    *,
    option_hint: str = "--bin <실행 파일 경로>",
) -> str:
    """못 찾았을 때 찾아본 곳과 직접 지정 방법을 한 줄로 돌려준다."""
    where = ", ".join(result.searched) if result.searched else "없음"
    return (
        f"'{name}' 실행 파일을 찾지 못했습니다. 찾아본 곳: {where}. "
        f"PATH 에 추가하거나 {option_hint} 로 경로를 직접 지정하세요 "
        "(nvm · Volta 등 버전이 여럿인 곳은 자동 추측하지 않습니다)."
    )
