"""환경 준비 스크립트 (Python 어댑터 전용, WO-H39 / WO-H229).

계약
준비 스크립트 adapters/python/setup_env.py (Python 어댑터 전용, Core 밖). 프로젝트 루트(작업 폴더)에서 실행한다.
  사용: python adapters/python/setup_env.py [--dry-run] [--no-wsl] [--speckit <연동 이름>]
  단계(이 순서), 키 · 하는 일:
    venv          .venv 를 Python 3.12+ 로 만든다.
                  현재 실행 중인 파이썬이 3.12 이상이면 그대로 사용하고, 미만이면 Windows 는 py -3.12,
                  그 밖은 python3.12 를 호출한다.
                  .venv 의 파이썬(Windows .venv/Scripts/python.exe, 그 밖 .venv/bin/python)과 .venv/pyvenv.cfg 가 있으면 건너뜀.
    pip           <.venv 파이썬> -m pip install -e ".[test]" — 출력을 숨기지 않는다(-q 없음). 항상 실행.
    wsl-venv      (Windows 전용, --no-wsl 이면 건너뜀) WSL 변이 도구 환경 .venv-wsl.
                  정상(.venv-wsl/bin/mutmut 있음, site-packages 에 “~” 로 시작하는 항목 없음)이면 건너뜀.
                  없으면 python3.12/python3(3.12+)로 --copies 생성. 폴더는 있는데 비정상이면 재생성(rm -rf .venv-wsl 뒤 생성).
                  macOS/Linux 는 .venv 의 mutmut 을 직접 쓰므로 건너뜀(Windows 전용).
    wsl-pip       (Windows 전용, --no-wsl 또는 wsl-venv 건너뜀이면 건너뜀)
                  .venv-wsl/bin/python -m pip install --upgrade pip 와 -e ".[test]" (-q 없음).
    speckit-init  --speckit <연동> 일 때만: specify init --here --force --non-interactive --integration <연동> --ignore-agent-tools
    speckit-preset --speckit 일 때만: specify preset add --dev templates/sdd/preset --priority 1
    doctor        <.venv 파이썬> harness/doctor.py
  출력: 단계마다 한 줄 “<키> <실행|건너뜀|재생성> :: <명령>”. --dry-run 은 계획만 출력하고 파일 · 폴더를 만들지 않는다(종료 0).
  실제 실행은 shell=False 로 순서대로 수행하고, 첫 실패에서 멈추고 종료 1. --speckit 값은 [a-z0-9-]+ 만(아니면 종료 2).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

_WSL_VENV_CREATE_SNIPPET = (
    "PY=$(command -v python3.12 || command -v python3) && "
    "\"$PY\" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' && "
    "\"$PY\" -m venv --copies .venv-wsl"
)


def _shell_sq(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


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


def _exists(p: Path) -> bool:
    """끊긴 네트워크 드라이브에서는 exists() 가 False 대신 OSError 를 낸다. 없는 것으로 본다."""
    try:
        return p.exists()
    except OSError:
        return False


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


def _to_wsl_mnt(cwd: Path) -> str:
    if _is_unc_path(cwd):
        raise ValueError(f"네트워크 경로(UNC)는 WSL 경로로 변환할 수 없습니다: {cwd}")
    raw = _strip_win_device_prefix(str(cwd))
    # POSIX 시험에서 가짜 Windows 경로(Path("C:/..."))를 넘길 때 resolve() 로 현재 폴더가 붙지 않게 한다.
    as_posix = raw if (len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha()) else _strip_win_device_prefix(cwd.resolve().as_posix())
    drive = as_posix[0].lower()
    rest = as_posix[2:]
    if not rest.startswith("/"):
        rest = "/" + rest
    return f"/mnt/{drive}{rest}"


def _quote_display(arg: str) -> str:
    if any(ch.isspace() for ch in arg):
        return f'"{arg}"'
    return arg


def wrap_wsl(cmd_str: str, cwd: Path, *, is_win: bool | None = None) -> str:
    win = (os.name == "nt") if is_win is None else is_win
    if win:
        mnt_sq = _shell_sq(_to_wsl_mnt(cwd))
        return f'wsl -e bash -c "cd {mnt_sq} && {cmd_str}"'
    return cmd_str


def _wsl_argv(cmd_str: str, cwd: Path) -> list[str]:
    mnt_sq = _shell_sq(_to_wsl_mnt(cwd))
    # 비로그인 bash -c: 터미널이 없을 때 ~/.bash_logout(clear_console -q)이 exit 0 을 1 로 바꾸지 않게 한다.
    return ["wsl", "-e", "bash", "-c", f"cd {mnt_sq} && {cmd_str}"]


def _resolve_venv_argv(is_win: bool, *, py_version: tuple[int, ...] | None = None, py_exe: str | None = None) -> list[str]:
    ver = sys.version_info[:2] if py_version is None else py_version[:2]
    exe = sys.executable if py_exe is None else py_exe
    if ver >= (3, 12):
        return [exe, "-m", "venv", ".venv"]
    if is_win:
        return ["py", "-3.12", "-m", "venv", ".venv"]
    return ["python3.12", "-m", "venv", ".venv"]


def build_plan_items(
    proj: Path,
    speckit: str | None,
    *,
    is_win: bool | None = None,
    no_wsl: bool = False,
    py_version: tuple[int, ...] | None = None,
    py_exe: str | None = None,
) -> list[tuple[str, str, str, list[str], bool]]:
    win = (os.name == "nt") if is_win is None else is_win
    steps: list[tuple[str, str, str, list[str], bool]] = []

    # 1. venv
    venv_py_rel = ".venv/Scripts/python.exe" if win else ".venv/bin/python"
    venv_py_argv = str(Path(".venv") / ("Scripts" if win else "bin") / ("python.exe" if win else "python"))
    venv_argv = _resolve_venv_argv(win, py_version=py_version, py_exe=py_exe)
    venv_disp = " ".join(_quote_display(a) for a in venv_argv)
    if _exists(proj / venv_py_rel) and _exists(proj / ".venv" / "pyvenv.cfg"):
        steps.append(("venv", "건너뜀", venv_disp, venv_argv, False))
    else:
        steps.append(("venv", "실행", venv_disp, venv_argv, False))

    # 2. pip
    pip_argv = [venv_py_argv, "-m", "pip", "install", "-e", ".[test]"]
    pip_disp = f'{venv_py_rel} -m pip install -e ".[test]"'
    steps.append(("pip", "실행", pip_disp, pip_argv, False))

    # 3. wsl-venv (Windows 전용)
    if not win:
        steps.append(("wsl-venv", "건너뜀", "Windows 전용 (POSIX 는 .venv 의 mutmut 직접 사용)", [], False))
        steps.append(("wsl-pip", "건너뜀", "Windows 전용 (POSIX 는 .venv 의 mutmut 직접 사용)", [], False))
    elif no_wsl:
        steps.append(("wsl-venv", "건너뜀", "--no-wsl 지정 (G6 변이 검사를 쓰려면 WSL 준비 후 다시 실행)", [], False))
        steps.append(("wsl-pip", "건너뜀", "--no-wsl 지정", [], False))
    elif _is_unc_path(proj):
        unc_reason = "네트워크 경로(\\\\server)에서는 WSL(/mnt/<드라이브>)을 쓸 수 없어 건너뜀 (로컬 드라이브로 옮기거나 --no-wsl 사용)"
        steps.append(("wsl-venv", "건너뜀", unc_reason, [], False))
        steps.append(("wsl-pip", "건너뜀", unc_reason, [], False))
    else:
        wsl_dir = proj / ".venv-wsl"
        if not wsl_dir.exists():
            wsl_venv_status = "실행"
            inner_venv = _WSL_VENV_CREATE_SNIPPET
        else:
            has_mutmut = False
            try:
                has_mutmut = (wsl_dir / "bin" / "mutmut").exists()
            except OSError:
                has_mutmut = False
            has_tilde = False
            try:
                for sp in wsl_dir.glob("**/site-packages"):
                    if sp.is_dir():
                        for item in sp.iterdir():
                            if item.name.startswith("~"):
                                has_tilde = True
                                break
                    if has_tilde:
                        break
            except OSError:
                has_tilde = True
            if has_mutmut and not has_tilde:
                wsl_venv_status = "건너뜀"
                inner_venv = _WSL_VENV_CREATE_SNIPPET
            else:
                wsl_venv_status = "재생성"
                inner_venv = f"rm -rf .venv-wsl && {_WSL_VENV_CREATE_SNIPPET}"
        wsl_venv_disp = wrap_wsl(inner_venv, proj, is_win=True)
        steps.append(("wsl-venv", wsl_venv_status, wsl_venv_disp, _wsl_argv(inner_venv, proj), True))

        # 4. wsl-pip
        wsl_pip_status = "건너뜀" if wsl_venv_status == "건너뜀" else "실행"
        wsl_pip_inner = ".venv-wsl/bin/python -m pip install --upgrade pip && .venv-wsl/bin/python -m pip install -e '.[test]'"
        wsl_pip_disp = wrap_wsl(wsl_pip_inner, proj, is_win=True)
        steps.append(("wsl-pip", wsl_pip_status, wsl_pip_disp, _wsl_argv(wsl_pip_inner, proj), True))

    # 5. speckit-init & speckit-preset (선택)
    if speckit is not None:
        init_argv = ["specify", "init", "--here", "--force", "--non-interactive", "--integration", speckit, "--ignore-agent-tools"]
        steps.append(("speckit-init", "실행", " ".join(init_argv), init_argv, False))
        preset_argv = ["specify", "preset", "add", "--dev", "templates/sdd/preset", "--priority", "1"]
        steps.append(("speckit-preset", "실행", " ".join(preset_argv), preset_argv, False))

    # 6. doctor
    doctor_argv = [venv_py_argv, "harness/doctor.py"]
    doctor_disp = f"{venv_py_rel} harness/doctor.py"
    if win and no_wsl:
        doctor_disp = f"HARNESS_DOCTOR_SKIP_WSL=1 {doctor_disp}"
    steps.append(("doctor", "실행", doctor_disp, doctor_argv, False))

    return steps


def build_plan(
    proj: Path,
    speckit: str | None,
    *,
    is_win: bool | None = None,
    no_wsl: bool = False,
    py_version: tuple[int, ...] | None = None,
    py_exe: str | None = None,
) -> list[tuple[str, str, str]]:
    items = build_plan_items(proj, speckit, is_win=is_win, no_wsl=no_wsl, py_version=py_version, py_exe=py_exe)
    return [(k, s, disp) for k, s, disp, _argv, _is_wsl in items]


def run_command(argv: list[str], cwd: Path, *, is_wsl: bool = False, extra_env: dict[str, str] | None = None) -> int:
    env = None
    if (is_wsl and os.name == "nt") or extra_env:
        env = dict(os.environ)
        if is_wsl and os.name == "nt":
            env.setdefault("WSL_UTF8", "1")
        if extra_env:
            env.update(extra_env)
    try:
        res = subprocess.run(argv, shell=False, cwd=cwd, env=env)
        return res.returncode
    except OSError as exc:
        print(f"오류: 명령 실행 불가 ({argv[0] if argv else '?'}): {type(exc).__name__}: {exc}", file=sys.stderr)
        return 127


def main() -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
    parser = argparse.ArgumentParser(description="환경 준비 스크립트 (adapters/python/setup_env.py)")
    parser.add_argument("--dry-run", action="store_true", help="계획만 출력하고 아무것도 만들지 않는다")
    parser.add_argument("--no-wsl", action="store_true", help="Windows 에서 WSL(.venv-wsl) 준비 단계를 건너뛴다")
    parser.add_argument("--speckit", help="Specify 연동 이름 ([a-z0-9-]+)")
    args = parser.parse_args()

    if args.speckit is not None:
        if not re.fullmatch(r"[a-z0-9-]+", args.speckit):
            print(f"오류: speckit 연동 이름은 [a-z0-9-]+ 형식이어야 합니다: '{args.speckit}'", file=sys.stderr)
            return 2

    proj = Path.cwd().resolve()
    items = build_plan_items(proj, args.speckit, no_wsl=args.no_wsl)

    if args.dry_run:
        for key, status, disp, _argv, _is_wsl in items:
            print(f"{key} {status} :: {disp}")
        return 0

    if not (proj / "pyproject.toml").is_file():
        print(
            f"오류: 현재 폴더({proj})에 pyproject.toml 이 없습니다. 생성된 프로젝트 루트에서 실행하세요.",
            file=sys.stderr,
        )
        return 1

    if args.speckit is not None and shutil.which("specify") is None:
        print(
            "오류: 'specify' CLI 를 찾을 수 없습니다. Spec Kit 을 설치한 뒤 다시 실행하거나 --speckit 을 빼세요.",
            file=sys.stderr,
        )
        return 1

    if os.name == "nt" and any(k == "wsl-venv" and s in ("실행", "재생성") for k, s, _, _, _ in items):
        if shutil.which("wsl") is None:
            print(
                "오류: 'wsl' 명령을 찾을 수 없습니다 (mutmut 은 Windows 를 지원하지 않습니다).\n"
                "  1) 관리자 PowerShell 에서: wsl --install\n"
                "  2) WSL(Ubuntu) 안에서: sudo apt install python3 python3-venv\n"
                "  3) G6 없이 먼저 시작하려면: python adapters/python/setup_env.py --no-wsl",
                file=sys.stderr,
            )
            return 1

    for key, status, disp, argv, is_wsl in items:
        print(f"{key} {status} :: {disp}", flush=True)
        if status in ("실행", "재생성"):
            extra_env = {"HARNESS_DOCTOR_SKIP_WSL": "1"} if (key == "doctor" and os.name == "nt" and args.no_wsl) else None
            code = run_command(argv, proj, is_wsl=is_wsl, extra_env=extra_env)
            if code != 0:
                print(f"오류: 단계 '{key}' 실행 실패 (종료 코드 {code})", file=sys.stderr)
                if key == "wsl-venv":
                    print(
                        "필요한 WSL 패키지: Python 3.12+, python3-venv, python3-pip "
                        "(배포판 기본 Python 이 3.12 미만이면 python3.12, python3.12-venv)\n"
                        "  WSL(Ubuntu) 안에서 설치: sudo apt update && sudo apt install -y python3 python3-venv python3-pip\n"
                        "  G6 없이 먼저 시작하려면: python adapters/python/setup_env.py --no-wsl",
                        file=sys.stderr,
                    )
                return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
