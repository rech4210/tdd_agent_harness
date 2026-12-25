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

사용: python harness/selftest/check_h250_portability_cases.py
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
for _p in (str(ROOT), str(HARNESS_DIR), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import check_protected_paths  # noqa: E402
import delegate_feedback  # noqa: E402
import execution  # noqa: E402
import paths  # noqa: E402
import prepush  # noqa: E402
import role_state  # noqa: E402
import test_scope  # noqa: E402
import textio  # noqa: E402
import workspace  # noqa: E402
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


def _test_p03_case_insensitive_paths(base: Path) -> tuple[bool, str]:
    ci_unit = (
        check_protected_paths.match_any("TESTS/a.py", ["tests/**"], case_insensitive=True) is True
        and check_protected_paths.match_any("TESTS/a.py", ["tests/**"], case_insensitive=False) is False
        and execution._match_any("TESTS/a.py", ["tests/**"], case_insensitive=True) is True
        and execution._match_any("TESTS/a.py", ["tests/**"], case_insensitive=False) is False
        and delegate_feedback._match_glob("TESTS/a.py", "tests/**", case_insensitive=True) is True
        and delegate_feedback._match_glob("TESTS/a.py", "tests/**", case_insensitive=False) is False
    )
    df_ci_repo = base / "p03_df_ci"
    (df_ci_repo / "config").mkdir(parents=True, exist_ok=True)
    (df_ci_repo / "config" / "gates.toml").write_text('[harness]\nlocked = ["tests/**"]\n', encoding="utf-8")
    with patch.object(delegate_feedback, "_is_case_insensitive_root", return_value=True):
        df_lock_hit = delegate_feedback._find_locked_write(df_ci_repo, ["TESTS/x.py"])
    with patch.object(delegate_feedback, "_is_case_insensitive_root", return_value=False):
        df_lock_miss = delegate_feedback._find_locked_write(df_ci_repo, ["TESTS/x.py"])
    ci_unit = ci_unit and df_lock_hit is not None and df_lock_miss is None
    repo = base / "p03_repo"
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM"))
    shutil.copytree(ROOT / "adapters", repo / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "config").mkdir(parents=True, exist_ok=True)
    (repo / "config" / "gates.toml").write_text('[harness]\nadapter = "python"\nlocked = ["tests/**"]\n', encoding="utf-8")
    (repo / "config" / "roles.toml").write_text(
        '[roles.implementer]\nallow = ["src/**", "reports/**", "SECRET/**"]\ndeny = ["tests/**", "secret/**", "config/**"]\n',
        encoding="utf-8",
    )
    (repo / "tests" / "unit").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "unit" / "test_x.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (repo / ".gitignore").write_text("__pycache__/\n*.pyc\nreports/g0_report.json\n", encoding="utf-8")
    _init_repo(repo)
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "init")
    subprocess.run([PY, "harness/check_protected_paths.py", "--write-lock"], cwd=repo, check=True, capture_output=True)
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "lock")
    _git(repo, "tag", "base")

    probe_same = False
    try:
        probe_same = (repo / ".git").exists() and (repo / ".GIT").exists() and os.path.samefile(repo / ".git", repo / ".GIT")
    except OSError:
        probe_same = False
    fs_match = paths.is_case_insensitive_fs(repo) == probe_same

    e2e_ok = True
    e2e_detail = "case-sensitive-fs"
    if probe_same:
        # 대소문자 무시 FS 에서 SECRET/bypass.py 는 allow SECRET/** 보다 deny secret/** 로 거부되어야 한다.
        (repo / "SECRET").mkdir(parents=True, exist_ok=True)
        (repo / "SECRET" / "bypass.py").write_text("x = 1\n", encoding="utf-8")
        p_g0 = subprocess.run(
            [PY, "harness/check_protected_paths.py", "--base", "base", "--role", "implementer"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        rep = json.loads((repo / "reports" / "g0_report.json").read_text(encoding="utf-8"))
        e2e_ok = p_g0.returncode == 1 and any(
            "[권한]" in v and "bypass.py" in v and "바꿀 수 없다" in v
            for v in rep.get("violations", [])
        )
        e2e_detail = f"rc={p_g0.returncode} viol={rep.get('violations', [])[:2]}"
    return ci_unit and fs_match and e2e_ok, f"unit={ci_unit} fs_match={fs_match} {e2e_detail}"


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
        p_hs = subprocess.run(
            [PY, str(TOOLS_DIR / "check_handoff_state.py"), "--base", "__no_such_rev_h250__"],
            env=env,
            capture_output=True,
            timeout=30,
        )
        rs_err = p_rs.stderr.decode("utf-8")
        hs_err = p_hs.stderr.decode("utf-8")
        ok = (
            p_rs.returncode == 1
            and "오류" in rs_err
            and b"UnicodeEncodeError" not in p_rs.stderr
            and p_hs.returncode == 2
            and "오류" in hs_err
            and b"UnicodeEncodeError" not in p_hs.stderr
        )
        sub_ok &= ok
        details.append(f"{enc}:rs={p_rs.returncode},hs={p_hs.returncode}")
    return unit_ok and sub_ok, f"unit={unit_ok} {' '.join(details)}"


def _test_p06_korean_git_paths(base: Path) -> tuple[bool, str]:
    repo = base / "p06_repo"
    _init_repo(repo, quote_path=True)
    shutil.copytree(ROOT / "adapters", repo / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "config").mkdir(parents=True, exist_ok=True)
    (repo / "config" / "workspace.toml").write_text(
        'schema = 1\n\n[profiles.p]\ninclude = ["docs/**"]\nexclude = []\nrequired = ["docs/한글_인계.md"]\n',
        encoding="utf-8",
        newline="\n",
    )
    ko_doc = repo / "docs" / "한글_인계.md"
    ko_doc.parent.mkdir(parents=True, exist_ok=True)
    ko_doc.write_text("상태: v1\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "init ko")
    base_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    plan = workspace.build_plan(repo, base_sha, "p")
    plan_paths = [f["path"] for f in plan["files"]]

    ko_doc.write_text("상태: v2\n", encoding="utf-8", newline="\n")
    ko_new = repo / "src" / "한글_모듈.py"
    ko_new.parent.mkdir(parents=True, exist_ok=True)
    ko_new.write_text("x = 1\n", encoding="utf-8", newline="\n")

    changed = test_scope.changed_files(repo, base_sha)
    p_diff = subprocess.run(
        [PY, "adapters/tools/check_handoff_state.py", "--base", base_sha, "--file", "docs/한글_인계.md"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    ko_doc.write_text("상태: v1\n", encoding="utf-8", newline="\n")
    p_same = subprocess.run(
        [PY, "adapters/tools/check_handoff_state.py", "--base", base_sha, "--file", "docs/한글_인계.md"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    good = (
        "docs/한글_인계.md" in plan_paths
        and "docs/한글_인계.md" in changed
        and "src/한글_모듈.py" in changed
        and p_diff.returncode == 1
        and "v1" in p_diff.stdout
        and "v2" in p_diff.stdout
        and p_same.returncode == 0
    )
    return good, f"plan={plan_paths} changed={changed} diff_rc={p_diff.returncode} same_rc={p_same.returncode}"


def _test_p07_wsl_unc_and_doctor(base: Path) -> tuple[bool, str]:
    win_root = Path("C:/repo/demo")
    ext_local = Path(r"\\?\C:\repo\demo")
    dev_local = Path(r"\\.\C:\repo\demo")
    unc_root = Path(r"\\server\share\proj")
    ext_unc = Path(r"\\?\UNC\server\share\proj")
    dev_unc = Path(r"\\.\UNC\server\share\proj")
    fake_nt = SimpleNamespace(name="nt", environ={})
    with patch.object(py_ad, "os", fake_nt), patch.object(py_ad, "ROOT", win_root):
        wm_cmd = py_ad.wrap_mutation(["mutmut", "results"], {})
    se_items = setup_env.build_plan_items(win_root, None, is_win=True)
    se_wsl = next((it for it in se_items if it[0] == "wsl-venv"), None)

    # 확장/장치 로컬 경로는 UNC 로 오분류되지 않고 /mnt/c/... 로 변환되어야 한다 (F02).
    ext_local_ok = True
    ext_local_details: list[str] = []
    for lp in (ext_local, dev_local):
        lp_is_unc_ad = py_ad._is_unc_path(lp)
        lp_is_unc_se = setup_env._is_unc_path(lp)
        lp_wsl_ad = py_ad._to_wsl_path(lp)
        lp_wsl_se = setup_env._to_wsl_mnt(lp)
        lp_se_items = setup_env.build_plan_items(lp, None, is_win=True)
        lp_se_wsl = next((it for it in lp_se_items if it[0] == "wsl-venv"), None)
        with patch.object(py_ad, "os", fake_nt), patch.object(py_ad, "ROOT", lp):
            lp_wm = py_ad.wrap_mutation(["mutmut", "results"], {})
        ok_one = (
            not lp_is_unc_ad
            and not lp_is_unc_se
            and lp_wsl_ad == "/mnt/c/repo/demo"
            and lp_wsl_se == "/mnt/c/repo/demo"
            and lp_se_wsl is not None
            and lp_se_wsl[1] != "건너뜀"
            and "/mnt/c/repo/demo" in lp_se_wsl[2]
            and lp_wm[:4] == ["wsl", "-e", "bash", "-c"]
            and "/mnt/c/repo/demo" in lp_wm[4]
        )
        ext_local_ok &= ok_one
        ext_local_details.append(f"{lp}:unc=({lp_is_unc_ad},{lp_is_unc_se}),wsl=({lp_wsl_ad},{lp_wsl_se}),ok={ok_one}")

    # 일반 · 확장 · 장치 UNC 경로는 모두 네트워크 경로로 건너뛰어야 한다 (F02).
    unc_all_ok = True
    unc_details: list[str] = []
    for up in (unc_root, ext_unc, dev_unc):
        se_unc_items = setup_env.build_plan_items(up, None, is_win=True)
        se_unc_map = {k: (st, disp) for k, st, disp, _a, _w in se_unc_items}
        up_raises = False
        with patch.object(py_ad, "os", fake_nt), patch.object(py_ad, "ROOT", up):
            try:
                py_ad.wrap_mutation(["mutmut"], {})
            except ValueError:
                up_raises = True
            doc_unc = py_ad.doctor()
        doc_unc_row = next((r for r in doc_unc if r[0].startswith("WSL 변이 도구")), None)
        ok_one = (
            py_ad._is_unc_path(up)
            and setup_env._is_unc_path(up)
            and se_unc_map.get("wsl-venv", ("", ""))[0] == "건너뜀"
            and "네트워크 경로" in se_unc_map.get("wsl-venv", ("", ""))[1]
            and se_unc_map.get("wsl-pip", ("", ""))[0] == "건너뜀"
            and up_raises
            and doc_unc_row is not None
            and doc_unc_row[1] is True
            and "네트워크 경로" in doc_unc_row[2]
        )
        unc_all_ok &= ok_one
        unc_details.append(f"{up}:ok={ok_one},raises={up_raises}")

    # UNC ROOT + inject_tool_config 시 복사(_prepare_injected_workdir) 전에 즉시 건너뛴다 (F04).
    prep_called = False

    def _fail_prepare(_gate):
        nonlocal prep_called
        prep_called = True
        raise AssertionError("_prepare_injected_workdir should not be called for UNC ROOT")

    with patch.object(py_ad, "os", fake_nt), patch.object(py_ad, "ROOT", unc_root), \
            patch.object(py_ad, "_prepare_injected_workdir", side_effect=_fail_prepare):
        f04_res = py_ad.run_mutation(
            {"run": ["mutmut", "run"], "inject_tool_config": {"paths_to_mutate": ["src"]}},
            lambda _cmd: (0, ""),
            {},
        )
    f04_ok = (
        not prep_called
        and f04_res.get("env_error") is True
        and "네트워크 경로" in str(f04_res.get("error", ""))
    )

    def _fake_which(name: str) -> str | None:
        if name in ("mypy", "xenon", "bandit"):
            return f"/fake/path/{name}"
        if name == "wsl":
            return "wsl"
        return None

    local_root = base / "p07_local"
    local_root.mkdir(parents=True, exist_ok=True)
    fake_py = local_root / "empty_bin" / "python"
    fake_py.parent.mkdir(parents=True, exist_ok=True)
    with patch.object(py_ad, "os", fake_nt), patch.object(py_ad, "ROOT", local_root), \
            patch.object(py_ad.sys, "executable", str(fake_py)), \
            patch.object(py_ad.shutil, "which", side_effect=_fake_which):
        doc_local = py_ad.doctor()
    tool_rows = {r[0]: r for r in doc_local if r[0].startswith("도구 ")}
    doc_wsl_row = next((r for r in doc_local if r[0].startswith("WSL 변이 도구")), None)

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
        wm_cmd[:4] == ["wsl", "-e", "bash", "-c"]
        and se_wsl is not None
        and se_wsl[3][:4] == ["wsl", "-e", "bash", "-c"]
        and "bash -c" in se_wsl[2]
        and "bash -lc" not in se_wsl[2]
        and ext_local_ok
        and unc_all_ok
        and f04_ok
        and all(tool_rows.get(f"도구 {t}", ("", False, ""))[1] is True for t in ("mypy", "xenon", "bandit"))
        and all(tool_rows.get(f"도구 {t}", ("", False, ""))[2] == f"/fake/path/{t}" for t in ("mypy", "xenon", "bandit"))
        and doc_wsl_row is not None
        and "setup_env.py" in doc_wsl_row[2]
        and "setup_wsl.sh" not in doc_wsl_row[2]
        and se_rc == 1
        and "python3-venv" in se_err.getvalue()
        and "sudo apt" in se_err.getvalue()
    )
    return good, (
        f"wm={wm_cmd[:4]} se_wsl={se_wsl[3][:4] if se_wsl else None} "
        f"ext_local=({ext_local_ok},{ext_local_details}) unc=({unc_all_ok},{unc_details}) "
        f"f04=({f04_ok},prep={prep_called},{f04_res}) doc_wsl={doc_wsl_row} se_rc={se_rc}"
    )


def _test_p08_prepush_and_slice_rebase(base: Path) -> tuple[bool, str]:
    hook_repo = base / "p08_hook_repo"
    _init_repo(hook_repo)
    tricky_exe = base / "dir with $x space" / "python"
    tricky_exe.parent.mkdir(parents=True, exist_ok=True)
    tricky_exe.write_text("", encoding="utf-8")
    expected_posix = Path(os.path.abspath(tricky_exe)).as_posix()
    with patch.object(prepush, "ROOT", hook_repo), patch.object(prepush.sys, "executable", str(tricky_exe)):
        rc_hook = prepush.install_hook()
    hook_text = (hook_repo / ".git" / "hooks" / "pre-push").read_text(encoding="utf-8")
    hook_ok = (
        rc_hook == 0
        and f"exec {shlex.quote(expected_posix)} " in hook_text
        and f'exec "{expected_posix}"' not in hook_text
    )

    rb_repo = base / "p08_rebase_repo"
    _init_repo(rb_repo, set_author=False)
    empty_global = base / "p08_empty_gitconfig"
    empty_global.write_text("", encoding="utf-8")
    author_env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": str(empty_global),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "setup",
        "GIT_AUTHOR_EMAIL": "setup@example.invalid",
        "GIT_COMMITTER_NAME": "setup",
        "GIT_COMMITTER_EMAIL": "setup@example.invalid",
    }
    (rb_repo / "config").mkdir(parents=True, exist_ok=True)
    (rb_repo / "config" / "test_lock.json").write_text("{}\n", encoding="utf-8")
    _git(rb_repo, "add", "-A", env=author_env)
    _git(rb_repo, "-c", "commit.gpgsign=false", "commit", "-qm", "base", env=author_env)
    base_sha = _git(rb_repo, "rev-parse", "HEAD", env=author_env).stdout.strip()
    _git(rb_repo, "tag", "wo01-base", env=author_env)
    (rb_repo / "a.txt").write_text("hi\n", encoding="utf-8")
    _git(rb_repo, "add", "-A", env=author_env)
    _git(rb_repo, "-c", "commit.gpgsign=false", "commit", "-qm", "work", env=author_env)
    orig_head = _git(rb_repo, "rev-parse", "HEAD", env=author_env).stdout.strip()

    no_id_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL")
    }
    no_id_env["GIT_CONFIG_GLOBAL"] = str(empty_global)
    no_id_env["GIT_CONFIG_NOSYSTEM"] = "1"
    p_rb = subprocess.run(
        [PY, str(HARNESS_DIR / "slice_rebase.py"), "--wo", "WO-01", "--onto", base_sha, "--worktree", str(rb_repo)],
        env=no_id_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    after_head = _git(rb_repo, "rev-parse", "HEAD", env=author_env).stdout.strip()
    p_rb_env_ok = subprocess.run(
        [PY, str(HARNESS_DIR / "slice_rebase.py"), "--wo", "WO-01", "--onto", base_sha, "--worktree", str(rb_repo), "--dry-run"],
        env=author_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    _git(rb_repo, "config", "user.name", "Local Author", env=no_id_env)
    _git(rb_repo, "config", "user.email", "local@example.invalid", env=no_id_env)
    p_rb_cfg_ok = subprocess.run(
        [PY, str(HARNESS_DIR / "slice_rebase.py"), "--wo", "WO-01", "--onto", base_sha, "--worktree", str(rb_repo), "--dry-run"],
        env=no_id_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    rb_ok = (
        p_rb.returncode == 2
        and "user.name" in p_rb.stderr
        and "user.email" in p_rb.stderr
        and after_head == orig_head
        and p_rb_env_ok.returncode == 0
        and p_rb_env_ok.stderr == ""
        and p_rb_cfg_ok.returncode == 0
        and p_rb_cfg_ok.stderr == ""
    )
    return hook_ok and rb_ok, (
        f"hook_ok={hook_ok} rb_rc={p_rb.returncode} env_ok=({p_rb_env_ok.returncode},{p_rb_env_ok.stderr!r}) "
        f"cfg_ok=({p_rb_cfg_ok.returncode},{p_rb_cfg_ok.stderr!r}) head_same={after_head == orig_head} err={p_rb.stderr.strip()}"
    )


def main() -> int:
    textio.configure_stdio()
    rows: list[tuple[str, bool, str]] = []
    base = Path(tempfile.mkdtemp(prefix="h250-port-"))
    try:
        checks = [
            ("P01 delegate_feedback --worker-timeout 초과 시 ENV · 닫힌 stdin · 손자 프로세스 종료", _test_p01_worker_timeout_and_grandchild),
            ("P02 delegate_feedback 전역 commit.gpgsign=true 환경에서 격리 커밋 성공(전역 불변)", _test_p02_gpgsign_isolation),
            ("P03 check_protected_paths · execution 대소문자 무시 FS 보호 경로 우회 차단", _test_p03_case_insensitive_paths),
            ("P04 role_state.role_lock 비어 있지 않은 lock 파일에서 잠금 · 해제 범위 일치", _test_p04_role_lock_nonempty),
            ("P05 textio.configure_stdio · CLI 도구 cp949/cp1252 파이프 한글 출력", _test_p05_cp949_cp1252_output),
            ("P06 core.quotepath=true 환경 한글 파일명 처리 (workspace · test_scope · check_handoff_state)", _test_p06_korean_git_paths),
            ("P07 WSL bash -c · UNC 건너뜀 · doctor PATH/setup_env 안내 · wsl-venv 실패 안내", _test_p07_wsl_unc_and_doctor),
            ("P08 prepush 파이썬 경로 안전 인용 · slice_rebase 작성자 사전 점검", _test_p08_prepush_and_slice_rebase),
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
