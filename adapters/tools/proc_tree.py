"""하위 프로세스 트리 종료 공용 모듈 (WO-H250).

review_run.py 와 delegate_feedback.py 가 같은 방식으로 자식 · 손자 프로세스까지 끝낸다.
"""

from __future__ import annotations

import os
import signal
import subprocess
from typing import Any


def popen_group_kwargs() -> dict[str, Any]:
    """POSIX 에서 프로세스 그룹 리더로 띄우기 위한 Popen 인자."""
    return {"start_new_session": True} if os.name != "nt" else {}


def kill_tree(proc: subprocess.Popen[Any]) -> None:
    """자식 · 손자 프로세스 트리까지 종료한다."""
    try:
        if os.name == "nt":
            try:
                r = subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    capture_output=True,
                    check=False,
                )
                tree_killed = r.returncode == 0
            except OSError:
                tree_killed = False  # taskkill 을 못 찾음 — 직접 자식이라도 끝낸다
            if not tree_killed:
                proc.kill()
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
    except OSError:
        pass  # 이미 끝났거나 종료 도구가 없다 — 아래 wait 와 상태 기록은 계속한다
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
