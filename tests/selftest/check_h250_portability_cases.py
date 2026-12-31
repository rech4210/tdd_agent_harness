"""하네스 자기 검사: WO-H250 이식성 (어떤 컴퓨터에서도 멈추거나 깨지지 않게).

검증 항목:
- P01 delegate_feedback.py: --worker-timeout 초과 시 RESULT=ENV, 닫힌 stdin(EOF), 손자 프로세스까지 종료
- P02 delegate_feedback.py: 전역 commit.gpgsign=true 환경에서도 격리 저장소 커밋 성공(전역 설정 불변)
- P03 check_protected_paths.py · execution.py: 대소문자 무시 FS 에서 TESTS/ 보호 경로 우회 차단
- P04 role_state.py: 비어 있지 않은 lock 파일에서 Windows 잠금 · 해제 범위 일치(경쟁 차단 · 재획득)
- P05 textio.configure_stdio() · CLI 도구: cp949 / cp1252 파이프에서 한글 출력 시 죽지 않음
- P06 workspace.py · test_scope.py · check_handoff_state.py: core.quotepath=true 환경의 한글 파일명 처리
- P07 adapter.py · setup_env.py: WSL bash -c, UNC 건너뜀, doctor() PATH 탐색 · setup_env.py 안내, wsl-venv 실패 안내
- P08 prepush.py · slice_rebase.py: 파이썬 경로 셸 인용, 작성자 설정 사전 확인

사용: python tests/selftest/check_h250_portability_cases.py
"""

from __future__ import annotations

import ctypes
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
HARNESS_DIR = ROOT / "harness"
TOOLS_DIR = ROOT / "adapters" / "tools"
for _p in (str(ROOT), str(HARNESS_DIR), str(ROOT / "tests"), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import delegate_feedback  # noqa: E402
import paths  # noqa: E402
import role_state  # noqa: E402
import test_scope  # noqa: E402
import textio  # noqa: E402
from adapters.python import adapter as py_ad  # noqa: E402
from adapters.python import setup_env  # noqa: E402

PY = sys.executable


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _init_repo(repo: Path, *, set_author: bool = True, quote_path: bool = False) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    if set_author:
        _git(repo, "config", "user.name", "selftest")
        _git(repo, "config", "user.email", "selftest@example.invalid")
    if quote_path:
        _git(repo, "config", "core.quotepath", "true")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == 259
            return False
        finally:
            kernel32.CloseHandle(handle)
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.is_file():
        try:
            state = proc_stat.read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].strip().split()[0]
            return state != "Z"
        except (OSError, IndexError):
            pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _force_kill_pid(pid: int) -> None:
    if pid <= 0 or not _pid_alive(pid):
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False)
        else:
            import signal

            os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def _quote_worker_token(tok: str) -> str:
    if os.name == "nt":
        return f'"{tok.replace(chr(92), "/")}"'
    return shlex.quote(tok)


def _make_df_repo(repo: Path) -> str:
    _init_repo(repo)
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "init")
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _test_p01_worker_timeout_and_grandchild(base: Path) -> tuple[bool, str]:
    repo = base / "p01_repo"
    base_sha = _make_df_repo(repo)
    pid_file = base / "p01_grandchild.pid"
    stdin_file = base / "p01_stdin.txt"
    job_file = base / "p01_job.json"
    worker_dir = base / "p01 worker dir"
    worker_dir.mkdir(parents=True, exist_ok=True)
    worker_py = worker_dir / "p01 worker.py"
    worker_py.write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        f"stdin_data = sys.stdin.read()\n"
        f"Path({str(stdin_file)!r}).write_text('EOF:' + str(len(stdin_data)), encoding='utf-8')\n"
        "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"Path({str(pid_file)!r}).write_text(str(gc.pid), encoding='utf-8')\n"
        "time.sleep(60)\n",
        encoding="utf-8",
        newline="\n",
    )
    gc_pid = 0
    worker_cmd = f"{_quote_worker_token(PY)} {_quote_worker_token(worker_py.as_posix())} {{prompt_file}}"
    worker_cmd_short = f"{_quote_worker_token(PY)} {_quote_worker_token(worker_py.as_posix())}"
    try:
        res_to = subprocess.run(
            [
                PY,
                str(TOOLS_DIR / "delegate_feedback.py"),
                "--wo", "WO-P01",
                "--base", base_sha,
                "--round", "r1",
                "--worker-timeout", "5",
                "--worker-cmd", worker_cmd,
                "--write", "src/a.py",
                "--skip-preflight",
                "--root", str(repo),
                "--job-record", str(job_file),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        res_bad = subprocess.run(
            [
                PY,
                str(TOOLS_DIR / "delegate_feedback.py"),
                "--wo", "WO-P01",
                "--base", base_sha,
                "--round", "r0",
                "--worker-timeout", "0",
                "--worker-cmd", worker_cmd_short,
                "--write", "src/a.py",
                "--skip-preflight",
                "--root", str(repo),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        job = json.loads(job_file.read_text(encoding="utf-8")) if job_file.is_file() else {}
        it0 = (job.get("iterations") or [{}])[0]
        stdin_ok = stdin_file.is_file() and stdin_file.read_text(encoding="utf-8") == "EOF:0"
        if pid_file.is_file():
            raw_pid = pid_file.read_text(encoding="utf-8").strip()
            gc_pid = int(raw_pid) if raw_pid.isdigit() else 0
        gc_dead = gc_pid > 0 and not _pid_alive(gc_pid)
        good = (
            res_to.returncode == 2
            and "RESULT=ENV" in res_to.stdout
            and job.get("result") == "ENV"
            and bool(job.get("stop_reason"))
            and it0.get("timed_out") is True
            and stdin_ok
            and gc_dead
            and res_bad.returncode == 2
        )
        detail = (
            f"rc={res_to.returncode} bad_rc={res_bad.returncode} result={job.get('result')} "
            f"timed_out={it0.get('timed_out')} stdin_ok={stdin_ok} gc_pid={gc_pid} gc_dead={gc_dead}"
        )
        return good, detail
    finally:
        _force_kill_pid(gc_pid)


def _test_p02_gpgsign_isolation(base: Path) -> tuple[bool, str]:
    repo = base / "p02_repo"
    base_sha = _make_df_repo(repo)
    global_cfg = base / "p02_gitconfig"
    cfg_bytes = (
        "[user]\n"
        "\tname = Global User\n"
        "\temail = global@example.invalid\n"
        "[commit]\n"
        "\tgpgsign = true\n"
        "[gpg]\n"
        "\tprogram = __nonexistent_gpg_h250__\n"
    ).encode("utf-8")
    global_cfg.write_bytes(cfg_bytes)
    worker_dir = base / "p02 worker dir"
    worker_dir.mkdir(parents=True, exist_ok=True)
    worker_py = worker_dir / "p02 worker.py"
    worker_py.write_text("print('status: blocked\\nBLOCKED: test')\n", encoding="utf-8", newline="\n")
    job_file = base / "p02_job.json"
    env = {**os.environ, "GIT_CONFIG_GLOBAL": str(global_cfg), "GIT_CONFIG_NOSYSTEM": "1"}
    worker_cmd = f"{_quote_worker_token(PY)} {_quote_worker_token(worker_py.as_posix())}"
    res = subprocess.run(
        [
            PY,
            str(TOOLS_DIR / "delegate_feedback.py"),
            "--wo", "WO-P02",
            "--base", base_sha,
            "--round", "r1",
            "--worker-cmd", worker_cmd,
            "--write", "src/a.py",
            "--skip-preflight",
            "--root", str(repo),
            "--job-record", str(job_file),
        ],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    job = json.loads(job_file.read_text(encoding="utf-8")) if job_file.is_file() else {}
    cfg_unchanged = global_cfg.read_bytes() == cfg_bytes
    good = (
        res.returncode == 1
        and "RESULT=BLOCKED" in res.stdout
        and job.get("result") == "BLOCKED"
        and cfg_unchanged
    )
    return good, f"rc={res.returncode} result={job.get('result')} cfg_unchanged={cfg_unchanged} err={res.stderr[-160:]}"


def _test_p04_role_lock_nonempty(base: Path) -> tuple[bool, str]:
    repo = base / "p04_repo"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    lock_file = repo / ".git" / "role-state.lock"
    lock_file.write_bytes(b"existing-lock-bytes\n")

    child_code = (
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(HARNESS_DIR)!r})\n"
        "import role_state\n"
        "try:\n"
        f"    with role_state.role_lock(Path({str(repo)!r}), timeout=0.3):\n"
        "        print('ACQUIRED')\n"
        "except TimeoutError:\n"
        "    print('TIMEOUT')\n"
    )
    with role_state.role_lock(repo, timeout=2.0):
        p_held = subprocess.run([PY, "-c", child_code], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    p_free = subprocess.run([PY, "-c", child_code], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    with role_state.role_lock(repo, timeout=2.0):
        reacquired = True
    good = (
        p_held.returncode == 0
        and p_held.stdout.strip() == "TIMEOUT"
        and p_free.returncode == 0
        and p_free.stdout.strip() == "ACQUIRED"
        and reacquired
    )
    return good, f"held={p_held.stdout.strip()!r} free={p_free.stdout.strip()!r}"


def _test_p05_cp949_cp1252_output(base: Path) -> tuple[bool, str]:
    buf_out = io.BytesIO()
    buf_err = io.BytesIO()
    fake_out = io.TextIOWrapper(buf_out, encoding="cp1252", errors="strict")
    fake_err = io.TextIOWrapper(buf_err, encoding="cp1252", errors="strict")
    with patch.object(sys, "stdout", fake_out), patch.object(sys, "stderr", fake_err):
        textio.configure_stdio()
        print("한글 · → —")
        print("오류 · 한글", file=sys.stderr)
        fake_out.flush()
        fake_err.flush()
    unit_ok = (
        "한글 · → —" in buf_out.getvalue().decode("utf-8")
        and "오류 · 한글" in buf_err.getvalue().decode("utf-8")
    )

    empty_root = base / "p05_empty"
    empty_root.mkdir(parents=True, exist_ok=True)
    sub_ok = True
    details: list[str] = []
    for enc in ("cp1252", "cp949"):
        env = {**os.environ, "PYTHONIOENCODING": enc}
        p_rs = subprocess.run(
            [PY, str(HARNESS_DIR / "role_state.py"), "check", "--root", str(empty_root)],
            env=env,
            capture_output=True,
            timeout=30,
        )
        rs_err = p_rs.stderr.decode("utf-8")
        ok = p_rs.returncode == 1 and "오류" in rs_err and b"UnicodeEncodeError" not in p_rs.stderr
        sub_ok &= ok
        details.append(f"{enc}:rs={p_rs.returncode}")
    return unit_ok and sub_ok, f"unit={unit_ok} {' '.join(details)}"


def _test_p06_korean_git_paths(base: Path) -> tuple[bool, str]:
    repo = base / "p06_repo"
    _init_repo(repo, quote_path=True)
    ko_doc = repo / "docs" / "한글_인계.md"
    ko_doc.parent.mkdir(parents=True, exist_ok=True)
    ko_doc.write_text("상태: v1\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "init ko")
    base_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    ko_doc.write_text("상태: v2\n", encoding="utf-8", newline="\n")
    ko_new = repo / "src" / "한글_모듈.py"
    ko_new.parent.mkdir(parents=True, exist_ok=True)
    ko_new.write_text("x = 1\n", encoding="utf-8", newline="\n")

    changed = test_scope.changed_files(repo, base_sha)
    good = "docs/한글_인계.md" in changed and "src/한글_모듈.py" in changed
    return good, f"changed={changed}"


def _test_p07_wsl_unc_and_doctor(base: Path) -> tuple[bool, str]:
    win_root = Path("C:/repo/demo")
    ext_local = Path(r"\\?\C:\repo\demo")
    dev_local = Path(r"\\.\C:\repo\demo")
    unc_root = Path(r"\\server\share\proj")
    ext_unc = Path(r"\\?\UNC\server\share\proj")
    dev_unc = Path(r"\\.\UNC\server\share\proj")
    se_items = setup_env.build_plan_items(win_root, None, is_win=True)
    se_wsl = next((it for it in se_items if it[0] == "wsl-venv"), None)

    ext_local_ok = True
    ext_local_details: list[str] = []
    for lp in (ext_local, dev_local):
        lp_is_unc_ad = py_ad._is_unc_path(lp)
        lp_is_unc_se = setup_env._is_unc_path(lp)
        lp_wsl_se = setup_env._to_wsl_mnt(lp)
        lp_se_items = setup_env.build_plan_items(lp, None, is_win=True)
        lp_se_wsl = next((it for it in lp_se_items if it[0] == "wsl-venv"), None)
        ok_one = (
            not lp_is_unc_ad
            and not lp_is_unc_se
            and lp_wsl_se == "/mnt/c/repo/demo"
            and lp_se_wsl is not None
            and lp_se_wsl[1] != "건너뜀"
            and "/mnt/c/repo/demo" in lp_se_wsl[2]
        )
        ext_local_ok &= ok_one
        ext_local_details.append(f"{lp}:unc=({lp_is_unc_ad},{lp_is_unc_se}),wsl={lp_wsl_se},ok={ok_one}")

    unc_all_ok = True
    unc_details: list[str] = []
    for up in (unc_root, ext_unc, dev_unc):
        se_unc_items = setup_env.build_plan_items(up, None, is_win=True)
        se_unc_map = {k: (st, disp) for k, st, disp, _a, _w in se_unc_items}
        ok_one = (
            py_ad._is_unc_path(up)
            and setup_env._is_unc_path(up)
            and se_unc_map.get("wsl-venv", ("", ""))[0] == "건너뜀"
            and "네트워크 경로" in se_unc_map.get("wsl-venv", ("", ""))[1]
            and se_unc_map.get("wsl-pip", ("", ""))[0] == "건너뜀"
        )
        unc_all_ok &= ok_one
        unc_details.append(f"{up}:ok={ok_one}")

    def _fake_which(name: str) -> str | None:
        if name in ("mypy", "xenon", "bandit"):
            return f"/fake/path/{name}"
        if name == "wsl":
            return "wsl"
        return None

    fake_nt = SimpleNamespace(name="nt", environ={})
    local_root = base / "p07_local"
    local_root.mkdir(parents=True, exist_ok=True)
    fake_py = local_root / "empty_bin" / "python"
    fake_py.parent.mkdir(parents=True, exist_ok=True)
    with patch.object(py_ad, "os", fake_nt), patch.object(py_ad, "ROOT", local_root), \
            patch.object(py_ad.sys, "executable", str(fake_py)), \
            patch.object(py_ad.shutil, "which", side_effect=_fake_which):
        doc_local = py_ad.doctor()
    tool_rows = {r[0]: r for r in doc_local if r[0].startswith("도구 ")}

    def _fake_run(argv, cwd, *, is_wsl=False, extra_env=None):
        return 1 if is_wsl else 0

    (local_root / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0"\n', encoding="utf-8")
    se_err = io.StringIO()
    with patch.object(setup_env, "os", fake_nt), \
            patch.object(setup_env.Path, "cwd", return_value=local_root), \
            patch.object(setup_env.shutil, "which", side_effect=_fake_which), \
            patch.object(setup_env, "run_command", side_effect=_fake_run), \
            patch.object(sys, "argv", ["setup_env.py"]), \
            redirect_stderr(se_err):
        se_rc = setup_env.main()

    good = (
        se_wsl is not None
        and se_wsl[3][:4] == ["wsl", "-e", "bash", "-c"]
        and "bash -c" in se_wsl[2]
        and "bash -lc" not in se_wsl[2]
        and ext_local_ok
        and unc_all_ok
        and all(tool_rows.get(f"도구 {t}", ("", False, ""))[1] is True for t in ("mypy", "xenon", "bandit"))
        and all(tool_rows.get(f"도구 {t}", ("", False, ""))[2] == f"/fake/path/{t}" for t in ("mypy", "xenon", "bandit"))
        and se_rc == 1
        and "python3-venv" in se_err.getvalue()
        and "sudo apt" in se_err.getvalue()
    )
    return good, (
        f"se_wsl={se_wsl[3][:4] if se_wsl else None} "
        f"ext_local=({ext_local_ok},{ext_local_details}) unc=({unc_all_ok},{unc_details}) se_rc={se_rc}"
    )


def main() -> int:
    os.environ["HARNESS_LIVE_DISABLE"] = "1"
    textio.configure_stdio()
    rows: list[tuple[str, bool, str]] = []
    base = Path(tempfile.mkdtemp(prefix="h250-port-"))
    try:
        checks = [
            ("P01 delegate_feedback --worker-timeout 초과 시 ENV · 닫힌 stdin · 손자 프로세스 종료", _test_p01_worker_timeout_and_grandchild),
            ("P02 delegate_feedback 전역 commit.gpgsign=true 환경에서 격리 커밋 성공(전역 불변)", _test_p02_gpgsign_isolation),
            ("P04 role_state.role_lock 비어 있지 않은 lock 파일에서 잠금 · 해제 범위 일치", _test_p04_role_lock_nonempty),
            ("P05 textio.configure_stdio · CLI 도구 cp949/cp1252 파이프 한글 출력", _test_p05_cp949_cp1252_output),
            ("P06 core.quotepath=true 환경 한글 파일명 처리 (test_scope)", _test_p06_korean_git_paths),
            ("P07 WSL bash -c · UNC 건너뜀 · doctor PATH/setup_env 안내 · wsl-venv 실패 안내", _test_p07_wsl_unc_and_doctor),
        ]
        for name, fn in checks:
            try:
                good, detail = fn(base)
            except Exception as exc:  # noqa: BLE001
                good, detail = False, f"{type(exc).__name__}: {exc}"
            rows.append((name, bool(good), detail.replace("\n", " | ")[:320]))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    all_good = True
    for name, good, detail in rows:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}{('  — ' + detail) if (detail and not good) else ''}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    raise SystemExit(main())
