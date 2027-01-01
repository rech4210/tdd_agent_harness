"""환경 점검 (S7): 클론 직후 하네스가 돌 수 있는지 확인한다. 판정은 하지 않는다.

Core 점검: git 저장소인가 · 설정 파일이 있는가 · 어댑터를 불러올 수 있는가 · 역할 배정 검사가 통과하는가
어댑터 점검: 어댑터가 doctor() 를 제공하면 그 결과를 함께 보여 준다 (도구 설치 여부 등)

사용: python harness/doctor.py [--lang ko|en]
종료 코드: 0 준비됨, 1 문제 있음
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent
ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
import i18n  # noqa: E402


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"{'OK ' if ok else 'BAD'} {name}{(' — ' + detail) if detail else ''}")
    return ok


def _find_local_venv_python(root: Path) -> Path | None:
    """저장소 직속 가상환경의 Python 실행 파일을 찾는다(3.11 에서도 안내용으로 동작)."""
    try:
        entries = [entry for entry in root.iterdir() if entry.is_dir()]
    except OSError:
        return None
    candidates = [
        entry for entry in entries
        if (entry / "pyvenv.cfg").is_file() or entry.name.lstrip(".") == "venv"
    ]
    candidates.sort(key=lambda entry: (entry.name.lstrip(".") != "venv", not entry.name.startswith("."), entry.name))
    rel_exes = (("Scripts", "python.exe"),) if os.name == "nt" else (("bin", "python"), ("bin", "python3"))
    cur_prefix = Path(sys.prefix).resolve()
    for entry in candidates:
        # POSIX 가상환경은 bin/python 이 전역 Python 의 심볼릭 링크라 exe.resolve() 가 같다.
        # 현재 실행 환경 여부는 sys.prefix 로 비교한다.
        try:
            if entry.resolve() == cur_prefix:
                continue
        except OSError:
            pass
        for parts in rel_exes:
            exe = entry.joinpath(*parts)
            if exe.is_file():
                return exe
    return None


def _rerun_hint(root: Path) -> str:
    exe = _find_local_venv_python(root)
    if exe is not None:
        rel = str(exe.relative_to(root))
        return i18n.t(
            f"저장소 가상환경으로 다시 실행: {rel} harness/doctor.py",
            f"Re-run with the repository virtual environment: {rel} harness/doctor.py",
        )
    return i18n.t(
        "Python 3.12+ 로 다시 실행: Windows는 'py -3.12 harness/doctor.py', 그 밖은 'python3.12 harness/doctor.py'",
        "Re-run with Python 3.12+: on Windows 'py -3.12 harness/doctor.py', otherwise 'python3.12 harness/doctor.py'",
    )


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    i18n.set_lang(i18n.parse_lang_early(raw_argv))
    ap = argparse.ArgumentParser(description=i18n.t("환경 점검 (S7)", "Environment check (S7)"))
    i18n.add_lang_arg(ap)
    args = ap.parse_args(raw_argv)
    i18n.set_lang(args.lang)

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
    if sys.version_info < (3, 12):
        # 3.12 미만에서는 tomllib 등 3.12+ 전용 import 전에 안내만 보여 주고 종료한다.
        check(i18n.t("Python 버전", "Python version"), False, i18n.t(f"{py_ver} (3.12+ 필요)", f"{py_ver} (3.12+ required)"))
        print(f"{i18n.t('안내', 'Hint')}: {_rerun_hint(ROOT)}")
        print(i18n.t(
            "\n문제 있음: 위의 BAD 항목을 고친 뒤 다시 실행한다",
            "\nIssues found: fix the BAD items above and re-run",
        ))
        return 1

    import tomllib

    from adapter_loader import load_adapter
    from paths import ASSIGNMENTS, CONFIG, GATES, ROLES, SLICES

    ok = True
    ok &= check(i18n.t("Python 버전", "Python version"), True, i18n.t(f"{py_ver} (3.12+ 필요)", f"{py_ver} (3.12+ required)"))
    inside = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    ok &= check(
        i18n.t("git 저장소", "git repository"),
        inside.stdout.strip() == "true",
        i18n.t("바뀐 파일을 git 으로 본다", "Tracks changed files with git"),
    )
    ok &= check(i18n.t("설정 위치", "Config directory"), CONFIG.is_dir(), str(CONFIG.relative_to(ROOT)))
    for path in (GATES, ROLES, SLICES, ASSIGNMENTS):
        exists = path.is_file()
        ok &= check(i18n.t(f"설정 {path.name}", f"Config {path.name}"), exists)
        if exists:
            try:
                tomllib.loads(path.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as e:
                ok &= check(i18n.t(f"  {path.name} 문법", f"  {path.name} syntax"), False, str(e))
    try:
        adapter = load_adapter()
        ok &= check(i18n.t("어댑터", "Adapter"), True, adapter.__name__)
        if hasattr(adapter, "doctor"):
            for name, good, detail in adapter.doctor():
                ok &= check(f"  {name}", good, detail)
    except Exception as e:  # 점검 도구이므로 원인을 보여 주고 실패로 끝낸다
        ok &= check(i18n.t("어댑터", "Adapter"), False, f"{type(e).__name__}: {e}")
    if not ok and _find_local_venv_python(ROOT) is not None:
        print(f"{i18n.t('안내', 'Hint')}: {_rerun_hint(ROOT)}")
    print(i18n.t(
        "\n준비됨" if ok else "\n문제 있음: 위의 BAD 항목을 고친 뒤 다시 실행한다",
        "\nReady" if ok else "\nIssues found: fix the BAD items above and re-run",
    ))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
