"""환경 점검 (S7): 클론 직후 하네스가 돌 수 있는지 확인한다. 판정은 하지 않는다.

Core 점검: git 저장소인가 · 설정 파일이 있는가 · 어댑터를 불러올 수 있는가 · 역할 배정 검사가 통과하는가
어댑터 점검: 어댑터가 doctor() 를 제공하면 그 결과를 함께 보여 준다 (도구 설치 여부 등)

사용: python harness/doctor.py
종료 코드: 0 준비됨, 1 문제 있음
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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
        return f"저장소 가상환경으로 다시 실행: {rel} harness/doctor.py"
    return "Python 3.12+ 로 다시 실행: Windows는 'py -3.12 harness/doctor.py', 그 밖은 'python3.12 harness/doctor.py'"


def main() -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
    if sys.version_info < (3, 12):
        # 3.12 미만에서는 tomllib 등 3.12+ 전용 import 전에 안내만 보여 주고 종료한다.
        check("Python 버전", False, f"{py_ver} (3.12+ 필요)")
        print(f"안내: {_rerun_hint(ROOT)}")
        print("\n문제 있음: 위의 BAD 항목을 고친 뒤 다시 실행한다")
        return 1

    import tomllib

    from adapter_loader import load_adapter
    from check_assignments import check as check_assignments
    from paths import ASSIGNMENTS, CONFIG, GATES, ROLES, SLICES

    ok = True
    ok &= check("Python 버전", True, f"{py_ver} (3.12+ 필요)")
    inside = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    ok &= check("git 저장소", inside.stdout.strip() == "true", "G0 은 git diff 로 판정한다")
    ok &= check("설정 위치", CONFIG.is_dir(), str(CONFIG.relative_to(ROOT)))
    assignments_ok = False
    for path in (GATES, ROLES, SLICES, ASSIGNMENTS):
        exists = path.is_file()
        ok &= check(f"설정 {path.name}", exists)
        if exists:
            try:
                tomllib.loads(path.read_text(encoding="utf-8"))
                if path == ASSIGNMENTS:
                    assignments_ok = True
            except tomllib.TOMLDecodeError as e:
                ok &= check(f"  {path.name} 문법", False, str(e))
    try:
        adapter = load_adapter()
        ok &= check("어댑터", True, adapter.__name__)
        if hasattr(adapter, "doctor"):
            for name, good, detail in adapter.doctor():
                ok &= check(f"  {name}", good, detail)
    except Exception as e:  # 점검 도구이므로 원인을 보여 주고 실패로 끝낸다
        ok &= check("어댑터", False, f"{type(e).__name__}: {e}")
    if assignments_ok:
        violations = check_assignments(ASSIGNMENTS)
        if not tomllib.loads(ASSIGNMENTS.read_text(encoding="utf-8")).get("slice"):
            # 클론 직후에는 배정이 없는 것이 정상이다. 게이트 GA 는 배정 없이 통과하지 않는다 (공허한 참 방지)
            print("WARN 역할 배정 (GA) — 아직 슬라이스 배정이 없다. 첫 슬라이스 전에 config/assignments.toml 을 채운다")
        else:
            ok &= check("역할 배정 제약 (GA)", not violations, "; ".join(violations[:3]))
    if not ok and _find_local_venv_python(ROOT) is not None:
        print(f"안내: {_rerun_hint(ROOT)}")
    print("\n준비됨" if ok else "\n문제 있음: 위의 BAD 항목을 고친 뒤 다시 실행한다")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
