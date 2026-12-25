"""하네스 자기 검사: WO-H246 실행 파일 탐색 공통화 + HW-53 + HW-52.

계약
F01 find_cli 우선순위: explicit > PATH > 알려진 위치, 없는 explicit 은 폴백 없음,
    Windows codex 만 npm codex.cmd > PATH, POSIX codex 는 PATH > 알려진 위치.
F02 Windows 알려진 위치(PATH 비움): claude 4후보 순서, agy LocalAppData, codex npm.
F03 POSIX(Linux / 모의 macOS): ~/.local/bin · /opt/homebrew/bin(macOS) · /usr/local/bin · ~/.npm-global/bin,
    실행 불가 파일 제외, nvm/Volta 자동 추측 금지 및 안내 문구.
F04 네 도구(review_run · harness_models · codex_audit · delegate_feedback)가 같은 환경에서 같은 경로 선택
    (harness_models 에서 빠졌던 Windows Claude 후보 2개 포함).
F05 delegate_feedback.py: .cmd 셸 메타문자 차단 유지 + 미발견 시 탐색 안내.
F06 codex_audit.py: --codex-bin 생략 시 자동 탐색(--print-plan) + 미발견 시 종료 2 · 찾아본 곳 · --codex-bin 안내.
F07 HW-53 review_run.py --agent agy: .agy.log 의 Created conversation <UUID> → status.json session_id,
    로그 없음/패턴 없음은 정상 종료.
F08 HW-52 harness/doctor.py: Python 3.11 AST 호환, 3.12 미만에서 .venv 있으면 재실행 명령 안내,
    없으면 py -3.12 / python3.12 안내, check_core_agnostic 금지어 없음.
F09 harness/new_project.py: Python 3.11 AST 호환, 3.12 미만에서 폴더 생성 전 종료 1 및 py -3.12 / python3.12 안내.

사용: python harness/selftest/check_h246_find_cli_cases.py
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
TOOLS = ROOT / "adapters" / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import codex_audit  # noqa: E402
import delegate_feedback  # noqa: E402
import find_cli  # noqa: E402
import harness_models  # noqa: E402
import review_run  # noqa: E402

FORBIDDEN_CORE_WORDS = (
    "pytest", "mutmut", "mypy", "xenon", "bandit", "hypothesis",
    "coverage.py", "num_branches", "pyproject", ".venv", "wsl",
)


REAL_NT = os.name == "nt"  # 아래에서 os.name 을 바꿔 끼우기 전의 실제 값
_PY311 = type("V", (tuple,), {"major": 3, "minor": 11})((3, 11, 9, "final", 0))

def _touch(path: Path, *, executable: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"#!/bin/sh\nexit 0\n" if executable else b"MZ")
    if executable and os.name != "nt":
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _load_module(path: Path, name: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_py(script: Path, *args: str, cwd: Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PY, str(script), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})},
        stdin=subprocess.DEVNULL,
        timeout=60,
    )


def main() -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), detail.replace("\n", " | ")[:320]))

    base = Path(tempfile.mkdtemp(prefix="h246-"))
    try:
        # ── F01: find_cli 우선순위 ──
        exp_ok = _touch(base / "explicit" / "custom.exe")
        exp_miss = base / "explicit" / "missing.exe"
        appdata = base / "appdata"
        npm_codex = _touch(appdata / "npm" / "codex.cmd")
        path_codex = str(base / "path" / "codex.exe")
        win_env = {
            "APPDATA": str(appdata),
            "LOCALAPPDATA": str(base / "localappdata"),
            "USERPROFILE": str(base / "home"),
        }
        with patch.object(os, "name", "nt"), patch.dict(os.environ, win_env, clear=False), \
                patch.object(shutil, "which", return_value=path_codex):
            r_exp = find_cli.find_cli("codex", explicit=str(exp_ok))
            r_exp_miss = find_cli.find_cli("codex", explicit=str(exp_miss))
            r_npm = find_cli.find_cli("codex")
            r_other = find_cli.find_cli("claude")
        posix_home = base / "phome"
        posix_codex = _touch(posix_home / ".local" / "bin" / "codex", executable=True)
        posix_path_codex = str(base / "usrbin" / "codex")
        with patch.object(os, "name", "posix"), patch.object(sys, "platform", "linux"), \
                patch.dict(os.environ, {"HOME": str(posix_home)}, clear=False), \
                patch.object(shutil, "which", return_value=posix_path_codex):
            r_px = find_cli.find_cli("codex")
        case(
            "F01 find_cli 우선순위: explicit > (Windows codex npm) > PATH > 알려진 위치, 없는 explicit 폴백 없음",
            r_exp.path == str(exp_ok) and r_exp.method == "explicit"
            and r_exp_miss.path is None and r_exp_miss.method == "not_found" and str(exp_miss) in r_exp_miss.searched
            and r_npm.path == str(npm_codex) and r_npm.method == "npm"
            and r_other.path == path_codex and r_other.method == "path"
            and r_px.path == posix_path_codex and r_px.method == "path",
            f"exp={r_exp} miss={r_exp_miss} npm={r_npm} other={r_other} px={r_px}",
        )

        # ── F02: Windows 알려진 위치(PATH 비움) — claude 4후보 순서, agy, codex ──
        win2_app = base / "w2_app"
        win2_local = base / "w2_local"
        win2_home = base / "w2_home"
        c1 = _touch(win2_app / "npm" / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe")
        c2 = _touch(win2_app / "npm" / "claude.cmd")
        c3 = _touch(win2_home / ".local" / "bin" / "claude.exe")
        c4 = _touch(win2_local / "Programs" / "claude" / "claude.exe")
        agy_exe = _touch(win2_local / "agy" / "bin" / "agy.exe")
        w2_env = {"APPDATA": str(win2_app), "LOCALAPPDATA": str(win2_local), "USERPROFILE": str(win2_home)}
        picked_claude: list[str | None] = []
        with patch.object(os, "name", "nt"), patch.dict(os.environ, w2_env, clear=False), \
                patch.object(shutil, "which", return_value=None):
            for cand in (c1, c2, c3, c4):
                picked_claude.append(find_cli.find_cli("claude").path)
                cand.unlink()
            r_agy = find_cli.find_cli("agy")
            r_codex_none = find_cli.find_cli("codex")
        case(
            "F02 Windows PATH 비움: claude 4후보 순서 · agy LocalAppData · codex npm 미존재 시 not_found",
            picked_claude == [str(c1), str(c2), str(c3), str(c4)]
            and r_agy.path == str(agy_exe) and r_agy.method == "known"
            and r_codex_none.path is None and r_codex_none.method == "not_found",
            f"claude={picked_claude} agy={r_agy} codex={r_codex_none}",
        )

        # ── F03: POSIX (Linux / 모의 macOS) 알려진 위치 + nvm/Volta 미추측 · 안내 ──
        ph = base / "posix_known"
        empty_usr_local = base / "empty_usr_local"
        empty_usr_local.mkdir()
        empty_brew = base / "empty_brew"
        empty_brew.mkdir()
        nvm_fake = _touch(ph / ".nvm" / "versions" / "node" / "v22.0.0" / "bin" / "codex", executable=True)
        volta_fake = _touch(ph / ".volta" / "bin" / "codex", executable=True)
        with patch.object(os, "name", "posix"), patch.object(sys, "platform", "linux"), \
                patch.dict(os.environ, {"HOME": str(ph)}, clear=False), \
                patch.object(find_cli, "_POSIX_USR_LOCAL_BIN", str(empty_usr_local)), \
                patch.object(find_cli, "_POSIX_HOMEBREW_BIN", str(empty_brew)), \
                patch.object(shutil, "which", return_value=None):
            r_nvm = find_cli.find_cli("codex")
            msg_nvm = find_cli.format_not_found("codex", r_nvm, option_hint="--codex-bin <경로>")
        l_local = _touch(ph / ".local" / "bin" / "claude", executable=True)
        l_npm = _touch(ph / ".npm-global" / "bin" / "claude", executable=True)
        with patch.object(os, "name", "posix"), patch.object(sys, "platform", "linux"), \
                patch.dict(os.environ, {"HOME": str(ph)}, clear=False), \
                patch.object(find_cli, "_POSIX_USR_LOCAL_BIN", str(empty_usr_local)), \
                patch.object(find_cli, "_POSIX_HOMEBREW_BIN", str(empty_brew)), \
                patch.object(shutil, "which", return_value=None):
            r_linux_1 = find_cli.find_cli("claude")
            l_local.unlink()
            r_linux_2 = find_cli.find_cli("claude")
            # POSIX 비실행 파일 무시 확인(실제 POSIX 에서만 비트 차이가 난다)
            if not REAL_NT:
                non_exec = _touch(ph / ".local" / "bin" / "nonexec_tool", executable=False)
                non_exec.chmod(0o644)
                r_nonexec = find_cli.find_cli("nonexec_tool")
            else:
                r_nonexec = find_cli.CliResult(None, "not_found", ())
        # macOS 모의: 기본 /opt/homebrew/bin 순서 확인 + 격리된 가짜 homebrew 경로에서 실제 hit 확인
        fake_brew = base / "fake_brew"
        brew_claude = _touch(fake_brew / "claude", executable=True)
        with patch.object(os, "name", "posix"), patch.object(sys, "platform", "darwin"), \
                patch.dict(os.environ, {"HOME": str(ph)}, clear=False), \
                patch.object(shutil, "which", return_value=None):
            r_mac = find_cli.find_cli("mac_only_tool")
        with patch.object(os, "name", "posix"), patch.object(sys, "platform", "darwin"), \
                patch.dict(os.environ, {"HOME": str(base / "mac_empty_home")}, clear=False), \
                patch.object(find_cli, "_POSIX_HOMEBREW_BIN", str(fake_brew)), \
                patch.object(find_cli, "_POSIX_USR_LOCAL_BIN", str(empty_usr_local)), \
                patch.object(shutil, "which", return_value=None):
            r_mac_hit = find_cli.find_cli("claude")
        mac_dirs = list(r_mac.searched)
        brew_path = os.path.join("/opt/homebrew/bin", "mac_only_tool")
        local_path = os.path.join(str(ph), ".local", "bin", "mac_only_tool")
        npm_path = os.path.join(str(ph), ".npm-global", "bin", "mac_only_tool")
        case(
            "F03 POSIX(Linux/모의 macOS): ~/.local/bin · ~/.npm-global/bin · /opt/homebrew/bin(macOS), nvm/Volta 미추측·안내",
            nvm_fake.is_file() and volta_fake.is_file()
            and r_nvm.path is None and "nvm" in msg_nvm and "Volta" in msg_nvm and "--codex-bin <경로>" in msg_nvm
            and os.path.join(str(ph), ".local", "bin", "codex") in r_nvm.searched
            and os.path.join(str(ph), ".npm-global", "bin", "codex") in r_nvm.searched
            and r_linux_1.path == str(l_local) and r_linux_2.path == str(l_npm)
            and r_nonexec.path is None
            and brew_path in mac_dirs
            and mac_dirs.index(local_path) < mac_dirs.index(brew_path) < mac_dirs.index(npm_path)
            and r_mac_hit.path == str(brew_claude) and r_mac_hit.method == "known",
            f"nvm={r_nvm} l1={r_linux_1.path} l2={r_linux_2.path} nonexec={r_nonexec.path} mac={mac_dirs} hit={r_mac_hit}",
        )

        # ── F04: 네 도구 동일 선택 (특히 harness_models 에 빠졌던 Windows claude 후보 2개) ──
        c_dir_app = base / "same_app"
        c_dir_local = base / "same_local"
        c_dir_home = base / "same_home"
        bin_pkg = _touch(c_dir_app / "npm" / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe")
        bin_prog = _touch(c_dir_local / "Programs" / "claude" / "claude.exe")
        bin_codex = _touch(c_dir_app / "npm" / "codex.cmd")
        same_env = {"APPDATA": str(c_dir_app), "LOCALAPPDATA": str(c_dir_local), "USERPROFILE": str(c_dir_home)}
        with patch.object(os, "name", "nt"), patch.dict(os.environ, same_env, clear=False), \
                patch.object(shutil, "which", return_value=None):
            rr_c1 = review_run.default_bin("claude")
            hm_c1 = harness_models.default_bin("claude")
            df_c1 = delegate_feedback.resolve_worker_bin("claude")
            bin_pkg.unlink()
            rr_c4 = review_run.default_bin("claude")
            hm_c4 = harness_models.default_bin("claude")
            df_c4 = delegate_feedback.resolve_worker_bin("claude")
            rr_x = review_run.default_bin("codex")
            hm_x = harness_models.default_bin("codex")
            ca_x = codex_audit.default_bin()
            df_x = delegate_feedback.resolve_worker_bin("codex")
        case(
            "F04 네 도구 동일 경로 선택 (harness_models 에 빠졌던 claude 후보 2개 포함)",
            rr_c1 == hm_c1 == df_c1 == str(bin_pkg)
            and rr_c4 == hm_c4 == df_c4 == str(bin_prog)
            and rr_x == hm_x == ca_x == df_x == str(bin_codex),
            f"c1={(rr_c1, hm_c1, df_c1)} c4={(rr_c4, hm_c4, df_c4)} codex={(rr_x, hm_x, ca_x, df_x)}",
        )

        # ── F05: delegate_feedback.py .cmd 차단 유지 + 미발견 안내 ──
        df_repo = base / "df_repo"
        df_repo.mkdir()
        for gcmd in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
            subprocess.run(["git", *gcmd], cwd=df_repo, check=True, capture_output=True)
        (df_repo / "src").mkdir()
        (df_repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=df_repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=df_repo, check=True, capture_output=True)
        df_base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=df_repo, check=True, capture_output=True, text=True).stdout.strip()
        missing_cmd_res = _run_py(
            TOOLS / "delegate_feedback.py",
            "--wo", "WO-F05", "--base", df_base, "--round", "r1",
            "--worker-cmd", "__no_such_worker_h246__ {prompt_file}",
            "--write", "src/a.py", "--skip-preflight", "--root", str(df_repo),
        )
        # .cmd 차단 로직 확인(Windows 실제 분기에서만 End-to-End 실행 — POSIX 에서 os.name='nt' 패치 시 pathlib.WindowsPath 오류)
        if os.name == "nt":
            fake_cmd_path = _touch(base / "dir with space" / "fake_worker.cmd")
            cmd_job = base / "df_cmd_job.json"
            with patch.object(delegate_feedback, "_run_preflight", return_value=0):
                rc_cmd = delegate_feedback.main([
                    "--wo", "WO-F05", "--base", df_base, "--round", "r2",
                    "--worker-cmd", f'"{fake_cmd_path.as_posix()}" a&echo_INJECT {{prompt_file}}',
                    "--write", "src/a.py", "--skip-preflight", "--root", str(df_repo),
                    "--job-record", str(cmd_job),
                ])
            cmd_doc = json.loads(cmd_job.read_text(encoding="utf-8")) if cmd_job.is_file() else {}
            cmd_summary = (cmd_doc.get("iterations") or [{}])[0].get("summary", "")
            cmd_ok = rc_cmd == 2 and "보안 차단" in cmd_summary and "Windows 배치 파일" in cmd_summary
            cmd_detail = f"cmd=({rc_cmd},{cmd_summary})"
        else:
            cmd_ok = True
            cmd_detail = "cmd=skip(non-nt)"
        case(
            "F05 delegate_feedback: .cmd 메타문자 보안 차단 유지(종료 2·사유) + 미발견 시 찾아본 곳 안내",
            missing_cmd_res.returncode == 2 and "찾아본 곳" in missing_cmd_res.stderr and "--worker-cmd" in missing_cmd_res.stderr
            and cmd_ok,
            f"miss=({missing_cmd_res.returncode},{missing_cmd_res.stderr[-180:]}) {cmd_detail}",
        )

        # ── F06: codex_audit.py --codex-bin 생략 시 자동 탐색 + 미발견 종료 2 · 안내 ──
        prompt_p = base / "audit_prompt.md"
        prompt_p.write_text("점검\n", encoding="utf-8")
        ca_plan_out = io.StringIO()
        ca_plan_err = io.StringIO()
        ca_plan_rc = -1
        if os.name == "nt":
            ca_app = base / "ca_app"
            ca_expected_codex = _touch(ca_app / "npm" / "codex.cmd")
            ca_env = {"APPDATA": str(ca_app), "LOCALAPPDATA": "", "USERPROFILE": ""}
        else:
            ca_home = base / "ca_home"
            ca_expected_codex = _touch(ca_home / ".local" / "bin" / "codex", executable=True)
            ca_env = {"HOME": str(ca_home)}
        with patch.dict(os.environ, ca_env, clear=False), \
                patch.object(shutil, "which", return_value=None), \
                patch.object(sys, "argv", [
                    "codex_audit.py", "--workspace", str(df_repo), "--prompt-file", str(prompt_p),
                    "--out", str(base / "ca_plan.md"), "--print-plan",
                ]), \
                redirect_stdout(ca_plan_out), redirect_stderr(ca_plan_err):
            try:
                codex_audit.main()
            except SystemExit as exc:
                ca_plan_rc = int(exc.code) if isinstance(exc.code, int) else 1
        ca_plan_cmd = json.loads(ca_plan_out.getvalue()).get("cmd", []) if ca_plan_rc == 0 else []
        ca_miss_out = io.StringIO()
        ca_miss_err = io.StringIO()
        ca_miss_rc = -1
        with patch.dict(
                os.environ,
                {"HOME": str(base / "empty_h"), "APPDATA": str(base / "empty_a"),
                 "LOCALAPPDATA": str(base / "empty_l"), "USERPROFILE": str(base / "empty_u")},
                clear=False,
        ), \
                patch.object(find_cli, "_POSIX_USR_LOCAL_BIN", str(empty_usr_local)), \
                patch.object(find_cli, "_POSIX_HOMEBREW_BIN", str(empty_brew)), \
                patch.object(shutil, "which", return_value=None), \
                patch.object(sys, "argv", [
                    "codex_audit.py", "--workspace", str(df_repo), "--prompt-file", str(prompt_p),
                    "--out", str(base / "ca_miss.md"),
                ]), \
                redirect_stdout(ca_miss_out), redirect_stderr(ca_miss_err):
            try:
                codex_audit.main()
            except SystemExit as exc:
                ca_miss_rc = int(exc.code) if isinstance(exc.code, int) else 1
        case(
            "F06 codex_audit.py: 경로 생략 시 find_cli 자동 탐색 · 미발견 시 종료 2 및 찾아본 곳/--codex-bin 안내",
            ca_plan_rc == 0 and ca_plan_cmd[:1] == [str(ca_expected_codex)]
            and ca_miss_rc == 2 and "Traceback" not in ca_miss_err.getvalue()
            and "찾아본 곳" in ca_miss_err.getvalue() and "--codex-bin" in ca_miss_err.getvalue(),
            f"plan=({ca_plan_rc},{ca_plan_cmd[:2]}) miss=({ca_miss_rc},{ca_miss_err.getvalue()[-220:]})",
        )

        # ── F07: HW-53 review_run.py --agent agy session_id 추출 ──
        agy_ws = base / "agy_ws"
        agy_ws.mkdir()
        (agy_ws / "ev.md").write_text("evidence\n", encoding="utf-8")
        agy_fake = base / "fake_agy.py"
        agy_fake.write_text(
            "import os, sys\n"
            "args = sys.argv[1:]\n"
            "log = args[args.index('--log-file') + 1]\n"
            "mode = os.environ.get('AGY_LOG_MODE', 'with_uuid')\n"
            "if mode == 'with_uuid':\n"
            "    open(log, 'w', encoding='utf-8').write('I info\\nCreated conversation 12345678-1234-4abc-8def-1234567890ab\\n')\n"
            "elif mode == 'no_uuid':\n"
            "    open(log, 'w', encoding='utf-8').write('start only\\n')\n"
            "sys.stdout.write('ok\\n\\n판정: PASS\\n')\n",
            encoding="utf-8",
        )
        u_want = "12345678-1234-4abc-8def-1234567890ab"
        r_sid_ok = _run_py(
            TOOLS / "review_run.py", "--agent", "agy", "--prompt-file", str(prompt_p),
            "--out", str(base / "agy_sid.md"), "--cwd", str(agy_ws), "--model", "fake",
            "--bin", str(agy_fake), env={"AGY_LOG_MODE": "with_uuid"},
        )
        st_sid_ok = json.loads((base / "agy_sid.md.status.json").read_text(encoding="utf-8"))
        r_sid_none = _run_py(
            TOOLS / "review_run.py", "--agent", "agy", "--prompt-file", str(prompt_p),
            "--out", str(base / "agy_nolog.md"), "--cwd", str(agy_ws), "--model", "fake",
            "--bin", str(agy_fake), env={"AGY_LOG_MODE": "absent"},
        )
        st_sid_none = json.loads((base / "agy_nolog.md.status.json").read_text(encoding="utf-8"))
        r_sid_plain = _run_py(
            TOOLS / "review_run.py", "--agent", "agy", "--prompt-file", str(prompt_p),
            "--out", str(base / "agy_plain.md"), "--cwd", str(agy_ws), "--model", "fake",
            "--bin", str(agy_fake), env={"AGY_LOG_MODE": "no_uuid"},
        )
        st_sid_plain = json.loads((base / "agy_plain.md.status.json").read_text(encoding="utf-8"))
        case(
            "F07 HW-53 review_run.py --agent agy: .agy.log UUID → session_id, 로그 없음/미일치는 정상 종료",
            r_sid_ok.returncode == 0 and st_sid_ok.get("session_id") == u_want
            and r_sid_none.returncode == 0 and "session_id" not in st_sid_none
            and r_sid_plain.returncode == 0 and "session_id" not in st_sid_plain,
            f"ok=({r_sid_ok.returncode},{st_sid_ok.get('session_id')}) none=({r_sid_none.returncode},{st_sid_none.get('session_id')}) plain=({r_sid_plain.returncode},{st_sid_plain.get('session_id')})",
        )

        # ── F08: HW-52 harness/doctor.py 3.11 호환 · 가상환경 재실행 안내 · Core 중립 ──
        doc_path = ROOT / "harness" / "doctor.py"
        doc_src = doc_path.read_text(encoding="utf-8")
        ast.parse(doc_src, filename=str(doc_path), feature_version=(3, 11))
        doc_forbidden = [
            f"{n}:{w}" for n, ln in enumerate(doc_src.splitlines(), 1)
            for w in FORBIDDEN_CORE_WORDS if re.search(re.escape(w), ln, re.IGNORECASE)
        ]
        doc_mod = _load_module(doc_path, "doctor_h246")
        fake_root_v = base / "doc_venv_root"
        venv_rel = Path(".venv") / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
        venv_exe = _touch(fake_root_v / venv_rel, executable=(os.name != "nt"))
        (fake_root_v / ".venv" / "pyvenv.cfg").write_text("home = /x\n", encoding="utf-8")
        fake_root_empty = base / "doc_empty_root"
        fake_root_empty.mkdir()
        out_v = io.StringIO()
        out_e = io.StringIO()
        with patch.object(doc_mod, "ROOT", fake_root_v), \
                patch.object(doc_mod.sys, "version_info", _PY311), \
                redirect_stdout(out_v):
            rc_v = doc_mod.main()
        with patch.object(doc_mod, "ROOT", fake_root_empty), \
                patch.object(doc_mod.sys, "version_info", _PY311), \
                redirect_stdout(out_e):
            rc_e = doc_mod.main()
        case(
            "F08 HW-52 doctor.py: 3.11 AST 호환 · Core 금지어 0 · 3.11 에서 가상환경 재실행 명령 / 3.12 안내",
            not doc_forbidden
            and rc_v == 1 and str(venv_rel) in out_v.getvalue() and "harness/doctor.py" in out_v.getvalue()
            and rc_e == 1 and "py -3.12" in out_e.getvalue() and "python3.12" in out_e.getvalue()
            and venv_exe.is_file(),
            f"forb={doc_forbidden} v=({rc_v},{out_v.getvalue()!r}) e=({rc_e},{out_e.getvalue()!r})",
        )

        # ── F09: harness/new_project.py 3.11 호환 · 생성 전 중단 · 3.12 안내 ──
        np_path = ROOT / "harness" / "new_project.py"
        np_src = np_path.read_text(encoding="utf-8")
        ast.parse(np_src, filename=str(np_path), feature_version=(3, 11))
        np_mod = _load_module(np_path, "new_project_h246")
        np_target = base / "np_should_not_exist"
        np_err = io.StringIO()
        with patch.object(np_mod.sys, "version_info", _PY311), \
                patch.object(np_mod.sys, "argv", ["new_project.py", str(np_target), "--package", "demo"]), \
                redirect_stderr(np_err):
            rc_np = np_mod.main()
        case(
            "F09 new_project.py: 3.11 AST 호환 · 3.12 미만에서 폴더 생성 전 종료 1 및 py -3.12 / python3.12 안내",
            rc_np == 1 and not np_target.exists()
            and "py -3.12" in np_err.getvalue() and "python3.12" in np_err.getvalue(),
            f"rc={rc_np} exists={np_target.exists()} err={np_err.getvalue()!r}",
        )

        # ── F08b (검토 r1 F4): 심볼릭 링크 가상환경에서도 sys.prefix 기준으로 재실행 안내 ──
        sym_root = base / "doc_sym_root"
        sym_rel = Path(".venv") / ("Scripts" if REAL_NT else "bin") / ("python.exe" if REAL_NT else "python")
        sym_exe = sym_root / sym_rel
        sym_exe.parent.mkdir(parents=True, exist_ok=True)
        (sym_root / ".venv" / "pyvenv.cfg").write_text("home = /x\n", encoding="utf-8")
        if not REAL_NT:
            os.symlink(sys.executable, sym_exe)
            with patch.object(doc_mod.sys, "prefix", str(base / "global_prefix")):
                found_sym = doc_mod._find_local_venv_python(sym_root)
            with patch.object(doc_mod.sys, "prefix", str(sym_root / ".venv")):
                same_sym = doc_mod._find_local_venv_python(sym_root)
        else:
            _touch(sym_exe)
            orig_resolve = Path.resolve

            def _fake_resolve(self, strict=False):
                if self == sym_exe:
                    return orig_resolve(Path(sys.executable), strict=strict)
                return orig_resolve(self, strict=strict)

            with patch.object(Path, "resolve", _fake_resolve), \
                    patch.object(doc_mod.sys, "prefix", str(base / "global_prefix")):
                found_sym = doc_mod._find_local_venv_python(sym_root)
            with patch.object(Path, "resolve", _fake_resolve), \
                    patch.object(doc_mod.sys, "prefix", str(sym_root / ".venv")):
                same_sym = doc_mod._find_local_venv_python(sym_root)
        case(
            "F08b doctor.py(F4): exe.resolve() 가 전역과 같아도 sys.prefix 가 다르면 가상환경 안내, 같으면 생략",
            found_sym == sym_exe and same_sym is None,
            f"found={found_sym} same={same_sym}",
        )

        # ── F10 (검토 r1 F1): codex_audit.py 여러 줄 · 메타문자 프롬프트 stdin 전달 · .cmd 안전성 ──
        ml_prompt = (
            '1줄: 마크다운 | 표 & "인용"\n'
            "2줄: %TEMP% > leak.txt\n"
            "3줄: 마지막 줄 끝\n"
        )
        ml_prompt_file = base / "ml_prompt.md"
        ml_prompt_file.write_text(ml_prompt, encoding="utf-8", newline="\n")
        ml_plan = _run_py(
            TOOLS / "codex_audit.py", "--workspace", str(df_repo), "--prompt-file", str(ml_prompt_file),
            "--out", str(base / "ml_plan.md"), "--effort", "high", "--codex-bin", "toolbin", "--print-plan",
            cwd=base,
        )
        ml_plan_cmd = json.loads(ml_plan.stdout).get("cmd", []) if ml_plan.returncode == 0 else []
        capture_py = base / "capture_stdin.py"
        capture_py.write_text(
            "import pathlib, sys\n"
            "a = sys.argv[1:]\n"
            "out = a[a.index('-o') + 1]\n"
            "data = sys.stdin.read()\n"
            "pathlib.Path(out).write_text(data, encoding='utf-8', newline='\\n')\n",
            encoding="utf-8",
        )
        ml_out_py = base / "ml_out_py.md"
        ml_py_res = _run_py(
            TOOLS / "codex_audit.py", "--workspace", str(df_repo), "--prompt-file", str(ml_prompt_file),
            "--out", str(ml_out_py), "--effort", "high", "--codex-bin", str(capture_py),
            cwd=base,
        )
        ml_py_got = ml_out_py.read_text(encoding="utf-8").replace("\r\n", "\n") if ml_out_py.is_file() else ""
        leak_base = base / "leak.txt"
        leak_repo = df_repo / "leak.txt"
        if REAL_NT:
            echo_cmd = base / "echo_stdin.cmd"
            echo_cmd.write_text(f'@echo off\n"{PY}" "{capture_py}" %*\n', encoding="utf-8", newline="\r\n")
            ml_out_cmd = base / "ml_out_cmd.md"
            ml_cmd_res = _run_py(
                TOOLS / "codex_audit.py", "--workspace", str(df_repo), "--prompt-file", str(ml_prompt_file),
                "--out", str(ml_out_cmd), "--effort", "high", "--codex-bin", str(echo_cmd),
                cwd=base,
            )
            ml_cmd_got = ml_out_cmd.read_text(encoding="utf-8").replace("\r\n", "\n") if ml_out_cmd.is_file() else ""
            bad_out_res = _run_py(
                TOOLS / "codex_audit.py", "--workspace", str(df_repo), "--prompt-file", str(ml_prompt_file),
                "--out", str(base / "bad&out.md"), "--effort", "high", "--codex-bin", str(echo_cmd),
                cwd=base,
            )
            cmd_f1_ok = (
                ml_cmd_res.returncode == 0 and ml_cmd_got == ml_prompt
                and bad_out_res.returncode == 2 and "Windows 배치 파일" in bad_out_res.stderr
            )
            cmd_f1_detail = f"cmd=({ml_cmd_res.returncode},{ml_cmd_got!r}) bad=({bad_out_res.returncode},{bad_out_res.stderr[-120:]})"
        else:
            cmd_f1_ok = True
            cmd_f1_detail = "cmd=skip(non-nt)"
        case(
            "F10 codex_audit.py(F1): 여러 줄·메타문자 프롬프트 stdin 전달 · 따옴표 없는 effort · .cmd 메타문자 인자 차단",
            ml_plan.returncode == 0 and ml_plan_cmd[-1:] == ["-"] and "model_reasoning_effort=high" in ml_plan_cmd
            and ml_prompt not in ml_plan_cmd
            and ml_py_res.returncode == 0 and ml_py_got == ml_prompt
            and not leak_base.exists() and not leak_repo.exists()
            and cmd_f1_ok,
            f"plan=({ml_plan.returncode},{ml_plan_cmd[-4:]}) py=({ml_py_res.returncode},{ml_py_got!r}) leak=({leak_base.exists()},{leak_repo.exists()}) {cmd_f1_detail}",
        )

        # ── F11 (검토 r1 F2): CP949 환경에서 codex_audit.py 미발견 안내(U+2014) 트레이스백 없음 ──
        cp949_res = _run_py(
            TOOLS / "codex_audit.py", "--workspace", str(df_repo), "--prompt-file", str(prompt_p),
            "--out", str(base / "cp949_miss.md"), "--codex-bin", "__no_such_codex_h246__",
            env={"PYTHONIOENCODING": "cp949", "PYTHONUTF8": "0"},
        )
        case(
            "F11 codex_audit.py(F2): CP949 환경에서 미발견 시 UnicodeEncodeError 없이 종료 2 · --codex-bin 안내",
            cp949_res.returncode == 2
            and "Traceback" not in cp949_res.stderr
            and "UnicodeEncodeError" not in cp949_res.stderr
            and "--codex-bin" in cp949_res.stderr,
            f"rc={cp949_res.returncode} err={cp949_res.stderr[-220:]!r}",
        )

        # ── F12 (검토 r1 F5): 작업 폴더의 동명 일반 파일을 실행 파일로 오인하지 않음 ──
        shadow_cwd = base / "shadow_cwd"
        shadow_cwd.mkdir()
        for nm in ("claude", "codex", "agy"):
            (shadow_cwd / nm).write_text("plain text file\n", encoding="utf-8")
        old_cwd = os.getcwd()
        try:
            os.chdir(shadow_cwd)
            with patch.object(os, "name", "posix"), patch.object(sys, "platform", "linux"), \
                    patch.dict(os.environ, {"HOME": str(base / "shadow_home")}, clear=False), \
                    patch.object(find_cli, "_POSIX_USR_LOCAL_BIN", str(empty_usr_local)), \
                    patch.object(find_cli, "_POSIX_HOMEBREW_BIN", str(empty_brew)), \
                    patch.object(shutil, "which", side_effect=lambda n: f"/fake/bin/{n}"):
                sh_claude = find_cli.find_cli("claude")
                sh_codex = find_cli.find_cli("codex")
                sh_exp_bare = find_cli.find_cli("claude", explicit="claude")
                sh_exp_rel = find_cli.find_cli("claude", explicit="./claude")
        finally:
            os.chdir(old_cwd)
        case(
            "F12 find_cli(F5): 작업 폴더의 동명 일반 파일 무시(PATH 탐색) · ./claude 명시 경로만 explicit",
            sh_claude.path == "/fake/bin/claude" and sh_claude.method == "path"
            and sh_codex.path == "/fake/bin/codex" and sh_codex.method == "path"
            and sh_exp_bare.path == "/fake/bin/claude" and sh_exp_bare.method == "explicit"
            and sh_exp_rel.path == "./claude" and sh_exp_rel.method == "explicit",
            f"c={sh_claude} x={sh_codex} eb={sh_exp_bare} er={sh_exp_rel}",
        )
    finally:
        shutil.rmtree(base, ignore_errors=True)

    all_good = True
    for name, good, detail in rows:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}{('  — ' + detail) if (detail and not good) else ''}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
