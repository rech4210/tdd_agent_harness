"""WO-H207 위임 · 검토 명령 표준 입력 닫기와 시간 제한 · 프로세스 트리 종료 사례.

계약 (dev/WO-H207.md):
  1. scripts/run_claude_worker.py: --cap-seconds · --bin 지원, stdin 닫힘, 상한 초과 트리 종료(exit 3), 빈 출력 실패(exit 1).
  2. adapters/tools/review_run.py: Windows 에서 shutil.which('agy') 부재 시 %LOCALAPPDATA%\\agy\\bin\\agy.exe 해석.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
sys.path[:0] = [str(ROOT / "adapters" / "tools"), str(ROOT / "harness"), str(ROOT)]


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        r = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def wait_pid_dead(pid: int, max_wait: float = 10.0, interval: float = 0.1) -> bool:
    if pid <= 0:
        return False
    deadline = time.monotonic() + max_wait
    while True:
        if not pid_alive(pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def kill_if_alive(pid: int) -> None:
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
        else:
            os.kill(pid, 9)
    except Exception:
        pass


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()


def make_git_repo(path: Path, files: dict[str, str]) -> str:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@example.invalid")
    git(path, "config", "user.name", "tester")
    git(path, "config", "gc.auto", "0")
    for rel, txt in files.items():
        f = path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(txt, encoding="utf-8", newline="\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "init")
    return git(path, "rev-parse", "HEAD")


def run_with_open_stdin(cmd: list[str], cwd: Path, timeout: float = 10.0, env: dict | None = None) -> tuple[int | None, str, bool]:
    """부모가 닫지 않은 stdin 파이프를 물린 채 자식을 띄운다. 자식이 손자까지 stdin 을 닫지 않으면 시간 초과가 난다."""
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    try:
        # proc.stdin 을 일부러 닫지 않고 wait 만 건다!
        t0 = time.monotonic()
        while proc.poll() is None:
            if time.monotonic() - t0 > timeout:
                kill_if_alive(proc.pid)
                try:
                    proc.stdin.close()  # type: ignore[union-attr]
                except Exception:
                    pass
                proc.stdin = None
                out, err = proc.communicate(timeout=3)
                return None, out + err, True
            time.sleep(0.05)
        try:
            proc.stdin.close()  # type: ignore[union-attr]
        except Exception:
            pass
        proc.stdin = None
        out, err = proc.communicate(timeout=3)
        return proc.returncode, out + err, False
    finally:
        kill_if_alive(proc.pid)


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), detail[-400:]))

    base = Path(tempfile.mkdtemp(prefix="h207-"))
    spawned_pids: list[int] = []
    try:
        # ── D07 · D08: scripts/run_claude_worker.py (비공개 도구 — 공개본에서는 건너뛴다) ──
        claude_worker = ROOT / "scripts" / "run_claude_worker.py"
        if claude_worker.is_file():
            pid_file_d07 = base / "d07_grandchild.pid"
            fake_claude = base / "fake_claude.py"
            fake_claude.write_text(
                "import os, pathlib, subprocess, sys, time\n"
                "_ = sys.stdin.read()\n"
                "mode = os.environ.get('FAKE_CLAUDE_MODE', 'ok')\n"
                "if mode == 'hang':\n"
                "    g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                f"    pathlib.Path({str(pid_file_d07)!r}).write_text(str(g.pid), encoding='utf-8')\n"
                "    time.sleep(60)\n"
                "elif mode == 'empty':\n"
                "    sys.exit(0)\n"
                "else:\n"
                "    print('정상 응답 완료')\n",
                encoding="utf-8",
            )
            cw_dir = base / "claude_wt" / "briefs"
            cw_dir.mkdir(parents=True, exist_ok=True)
            cw_prompt = cw_dir / "prompt.md"
            cw_prompt.write_text("프롬프트 본문", encoding="utf-8")
            out_hang = base / "cw_hang.md"
            out_empty = base / "cw_empty.md"
            out_ok = base / "cw_ok.md"

            rc7_hang, out7_hang, hung7_hang = run_with_open_stdin(
                [PY, str(claude_worker), str(cw_prompt), str(out_hang), "--bin", str(fake_claude), "--cap-seconds", "1"],
                cwd=base,
                timeout=35.0,
                env={**os.environ, "FAKE_CLAUDE_MODE": "hang"},
            )
            gpid7 = int(pid_file_d07.read_text(encoding="utf-8").strip()) if pid_file_d07.is_file() else -1
            if gpid7 > 0:
                spawned_pids.append(gpid7)
            alive7 = (not wait_pid_dead(gpid7, max_wait=10.0)) if gpid7 > 0 else True

            rc7_empty, out7_empty, hung7_empty = run_with_open_stdin(
                [PY, str(claude_worker), str(cw_prompt), str(out_empty), "--bin", str(fake_claude), "--cap-seconds", "5"],
                cwd=base,
                timeout=35.0,
                env={**os.environ, "FAKE_CLAUDE_MODE": "empty"},
            )
            rc7_bad, _, _ = run_with_open_stdin(
                [PY, str(claude_worker), str(cw_prompt), str(out_empty), "--cap-seconds", "0"],
                cwd=base,
                timeout=35.0,
            )
            case(
                "D07 run_claude_worker.py: 상한 초과 시 손자 트리 종료·exit 3, 0바이트 빈 출력 시 exit 1, 잘못된 cap 은 exit 2",
                not hung7_hang
                and rc7_hang == 3
                and gpid7 > 0
                and not alive7
                and not hung7_empty
                and rc7_empty == 1
                and rc7_bad == 2,
                f"hang=({hung7_hang},{rc7_hang},gpid={gpid7},alive={alive7}) empty={rc7_empty} bad={rc7_bad} out={out7_hang} | {out7_empty}",
            )

            rc8, out8, hung8 = run_with_open_stdin(
                [PY, str(claude_worker), str(cw_prompt), str(out_ok), "--bin", str(fake_claude), "--cap-seconds", "10"],
                cwd=base,
                timeout=45.0,
                env={**os.environ, "FAKE_CLAUDE_MODE": "ok"},
            )
            case(
                "D08 run_claude_worker.py: 열린 부모 stdin 하에서도 정상 완료(exit 0) 및 결과·로그 저장",
                not hung8 and rc8 == 0 and out_ok.is_file() and "정상 응답 완료" in out_ok.read_text(encoding="utf-8"),
                f"hung={hung8} rc={rc8} out={out8}",
            )
        else:
            print("SKIP  D07·D08 비공개 도구 scripts/run_claude_worker.py 없음(공개본)")

        # ── D09: review_run.default_bin("agy") Windows %LOCALAPPDATA%\agy\bin\agy.exe 폴백 ──
        import review_run

        fake_localapp = base / "localappdata"
        fake_agy_exe = fake_localapp / "agy" / "bin" / "agy.exe"
        fake_agy_exe.parent.mkdir(parents=True, exist_ok=True)
        fake_agy_exe.write_bytes(b"MZ")
        with patch.object(review_run.os, "name", "nt"), \
             patch.object(review_run.shutil, "which", return_value=None), \
             patch.dict(review_run.os.environ, {"LOCALAPPDATA": str(fake_localapp)}, clear=False):
            resolved_agy = review_run.default_bin("agy")
        case(
            "D09 review_run.default_bin('agy'): PATH 에 없어도 Windows %LOCALAPPDATA%\\agy\\bin\\agy.exe 를 찾는다",
            Path(resolved_agy) == fake_agy_exe,
            f"resolved={resolved_agy!r} expected={str(fake_agy_exe)!r}",
        )

    finally:
        for gpid in spawned_pids:
            kill_if_alive(gpid)
        shutil.rmtree(base, ignore_errors=True)

    passed = sum(1 for _, ok, _ in rows if ok)
    for name, ok, detail in rows:
        mark = "PASS" if ok else "FAIL"
        extra = f" — {detail}" if not ok and detail else ""
        print(f"{mark}  {name}{extra}")
    print(f"\n{passed}/{len(rows)} 통과")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
