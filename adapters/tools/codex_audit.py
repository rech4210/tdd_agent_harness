"""Codex 읽기 전용 점검 실행 감싸개 (WO-H48, WO-H55).

Codex를 '-s read-only' 샌드박스로 실행하고 결과를 출력 파일에 기록한다.
작업 사본의 변경 여부를 실행 전·후로 확인하여 환경 격리와 정합성을 보장한다.

사용법:
  python adapters/tools/codex_audit.py --workspace <git 작업 사본> --prompt-file <파일> \
    --out <파일> [--model <모델>] [--effort medium] [--cap-seconds 900] \
    [--codex-bin codex] [--print-plan] [--agents-config <agents.toml>]

모델 설정(WO-H242): --model · --effort 를 생략하면 config/agents.toml 의 [agents.codex] model · effort 를 쓴다.
model 이 비면 -m 을 붙이지 않는다(codex 기본 모델). effort 가 비면 medium. 한도(quota · limit)로 실패하면
[agents.codex].fallback 의 codex 항목을 순서대로 한 줄 알림 뒤 `<out>.fallback<N>` 으로 다시 실행한다(다른 에이전트 항목은
이 감싸개가 부를 수 없어 건너뜀). fallback 이 비면 멈춘다 — 자동으로 낮추지 않는다. 다음 실행은 늘 주 모델부터.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys


class AuditArgumentParser(argparse.ArgumentParser):
    """인자 파싱 오류 시 종료 코드 2로 종료하는 인자 파서."""

    def error(self, message: str) -> None:
        print(f"인자 오류: {message}", file=sys.stderr)
        sys.exit(2)


class WorkspaceReadError(Exception):
    """작업 사본 파일 읽기 실패 시 발생하는 예외."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


def build_workspace_hashes(workspace: Path) -> dict[str, str]:
    """작업 사본의 모든 파일(.git/ 아래 제외, 하위 모듈 작업 트리 포함)의 상대 경로 -> SHA-256 해시 표를 반환한다."""
    table: dict[str, str] = {}

    def on_walk_error(err: OSError) -> None:
        path_obj = Path(err.filename) if err.filename else workspace
        try:
            rel = path_obj.relative_to(workspace).as_posix()
        except Exception:
            rel = str(path_obj).replace("\\", "/")
        raise WorkspaceReadError(rel, str(err))

    for root, dirs, files in os.walk(workspace, onerror=on_walk_error):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            if f == ".git":
                continue
            file_path = Path(root) / f
            try:
                rel_path = file_path.relative_to(workspace).as_posix()
            except ValueError:
                try:
                    rel_path = file_path.resolve().relative_to(workspace.resolve()).as_posix()
                except Exception:
                    rel_path = str(file_path).replace("\\", "/")

            try:
                if not file_path.is_file():
                    # 열거한 파일이 사라졌으면 표가 불완전하다 → 읽기 실패로 본다 (리드 보정, Sol 검토 C16)
                    if not file_path.exists() and not file_path.is_symlink():
                        raise WorkspaceReadError(rel_path, "열거 뒤 사라짐")
                    continue
                h = hashlib.sha256()
                with open(file_path, "rb") as fp:
                    while chunk := fp.read(65536):
                        h.update(chunk)
                table[rel_path] = h.hexdigest()
            except OSError as e:
                raise WorkspaceReadError(rel_path, str(e))

    return table


BANNED_SUBSTRINGS = (
    "workspace-write",
    "danger-full-access",
    "--dangerously",
    "--full-auto",
)
AGENTS_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "agents.toml"
SUPPORTED_EFFORTS = ("low", "medium", "high", "xhigh")
CONFIG_FALLBACK_EFFORTS = ("none", "minimal", "max")


def _load_review_run_lib():
    """고위험 영역 탐지 함수 재사용 (같은 폴더 review_run.py). 없으면 None."""
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    try:
        import review_run  # type: ignore
    except Exception:
        return None
    return review_run


def _load_models_lib():
    """모델 · 세션 설정 읽기 (WO-H242, 같은 폴더 harness_models.py). 없으면 None."""
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    try:
        import harness_models  # type: ignore
    except Exception:
        return None
    return harness_models


def _load_find_cli():
    """공통 실행 파일 탐색 모듈 (WO-H246, 같은 폴더 find_cli.py)."""
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import find_cli  # type: ignore

    return find_cli


def default_bin(explicit: str = "") -> str:
    return _load_find_cli().find_cli("codex", explicit=explicit).path or explicit or "codex"


def _fallback_out(out: Path, step: int) -> Path:
    stem = re.sub(r"\.fallback\d+$", "", out.stem)  # 대체 실행에서 또 대체하면 꼬리를 갈아 끼운다
    return out.with_name(f"{stem}.fallback{step}{out.suffix}")


def get_git_status(workspace: Path) -> tuple[int, str]:
    """작업 사본의 기본 git status 결과를 반환한다 (사전 검사용)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(workspace), "status", "--porcelain", "--untracked-files=all"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return proc.returncode, proc.stdout
    except Exception as e:
        return -1, str(e)


def get_detailed_git_status(workspace: Path) -> tuple[int, str]:
    """실행 전·후 비교를 위한 상세 git 상태 (ignored 및 submodule 포함)를 반환한다."""
    proc1 = subprocess.run(
        [
            "git",
            "-C",
            str(workspace),
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            "--ignored",
            "--ignore-submodules=none",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc1.returncode != 0:
        return proc1.returncode, proc1.stderr or proc1.stdout

    proc2 = subprocess.run(
        [
            "git",
            "-C",
            str(workspace),
            "submodule",
            "foreach",
            "--recursive",
            "--quiet",
            "git status --porcelain --untracked-files=all --ignored",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc2.returncode != 0:
        return proc2.returncode, proc2.stderr or proc2.stdout

    combined = proc1.stdout
    if proc2.stdout:
        if combined and not combined.endswith("\n"):
            combined += "\n"
        combined += proc2.stdout
    return 0, combined


def main() -> None:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
    parser = AuditArgumentParser(description="Codex 읽기 전용 점검 실행 감싸개")
    parser.add_argument("--workspace", required=True, help="git 작업 사본 경로")
    parser.add_argument("--prompt-file", required=True, help="프롬프트 파일 경로")
    parser.add_argument("--out", required=True, help="결과 출력 파일 경로")
    parser.add_argument("--model", default=None, help="모델 (생략 시 config/agents.toml [agents.codex].model, 비면 codex 기본 모델)")
    parser.add_argument("--effort", default=None, help="추론 노력 수준 (생략 시 agents.toml effort, 비면 medium)")
    parser.add_argument("--cap-seconds", type=int, default=900, help="상한 초 (기본값: 900)")
    parser.add_argument("--codex-bin", default="", help="codex 실행 바이너리 (생략 시 공통 탐색으로 자동 찾기)")
    parser.add_argument("--print-plan", action="store_true", help="실행 계획 출력 후 종료")
    parser.add_argument("--agents-config", default="", help="모델 설정 파일 (기본: 이 저장소 config/agents.toml)")
    parser.add_argument("--config-agent", default="codex", help="agents.toml 에서 읽을 에이전트 이름 (기본: codex)")
    parser.add_argument("--fallback-ok", action="store_true", help="고위험 변경에서도 한도 초과 시 설정 fallback 으로 바꾸는 데 사용자가 동의함")
    parser.add_argument("--fallback-depth", type=int, default=0, help=argparse.SUPPRESS)

    args = parser.parse_args()

    hm = _load_models_lib()
    cfg_path = Path(args.agents_config) if args.agents_config else AGENTS_CONFIG_PATH
    cfg = hm.load_config(cfg_path) if hm is not None else {"agents": {}, "errors": []}
    for err in (cfg.get("errors") or []):
        print(f"경고: {err} — 모델 설정 없이 진행", file=sys.stderr)
    cfg_model, cfg_effort = hm.agent_defaults(cfg, args.config_agent) if hm is not None else ("", "")
    explicit_model = args.model is not None
    if not explicit_model:
        args.model = cfg_model
    explicit_effort = args.effort is not None
    if not explicit_effort:
        args.effort = cfg_effort or "medium"
        if args.effort in CONFIG_FALLBACK_EFFORTS:
            print(f"경고: config/agents.toml [{args.config_agent}].effort='{args.effort}' 는 codex_audit 에서 지원되지 않아 medium 으로 대체한다", file=sys.stderr)
            args.effort = "medium"

    # 인자 검사: --model, --effort 가 '-' 로 시작하면 종료 2
    if args.model.startswith("-") or args.effort.startswith("-"):
        print("인자 오류: --model 및 --effort 값은 '-'로 시작할 수 없습니다.", file=sys.stderr)
        sys.exit(2)

    # B07: --effort 는 low|medium|high|xhigh 만 허용
    if args.effort not in SUPPORTED_EFFORTS:
        print(f"인자 오류: --effort 는 low, medium, high, xhigh 만 허용됩니다: {args.effort}", file=sys.stderr)
        sys.exit(2)

    # B07: --model 은 정규식 [A-Za-z0-9._-]+ 전체 일치만 허용 (설정에서 온 빈 값은 codex 기본 모델)
    if (args.model or explicit_model) and not re.fullmatch(r"[A-Za-z0-9._-]+", args.model):
        print(f"인자 오류: --model 은 [A-Za-z0-9._-]+ 패턴과 일치해야 합니다: {args.model}", file=sys.stderr)
        sys.exit(2)

    # B05: --cap-seconds 가 1 이상이 아니면 종료 2
    if args.cap_seconds < 1:
        print(f"인자 오류: --cap-seconds 는 1 이상이어야 합니다: {args.cap_seconds}", file=sys.stderr)
        sys.exit(2)

    # 금지 인자 검사
    fc = _load_find_cli()
    raw_codex_bin = args.codex_bin
    cli_res = fc.find_cli("codex", explicit=raw_codex_bin)
    resolved_bin = cli_res.path or raw_codex_bin or "codex"

    for banned in BANNED_SUBSTRINGS:
        if any(banned in str(val) for val in (args.model, args.effort, raw_codex_bin, resolved_bin)):
            print(f"인자 오류: 금지된 인자 포함 ({banned})", file=sys.stderr)
            sys.exit(2)

    # 사전 검사 1: prompt-file 이 있고 비어 있지 않음
    prompt_path = Path(args.prompt_file)
    if not prompt_path.is_file():
        print(f"사전 검사 실패: 프롬프트 파일이 존재하지 않습니다: {args.prompt_file}", file=sys.stderr)
        sys.exit(2)
    try:
        prompt_content = prompt_path.read_text(encoding="utf-8")
    except Exception as e:
        print(f"사전 검사 실패: 프롬프트 파일 읽기 오류: {e}", file=sys.stderr)
        sys.exit(2)
    if not prompt_content.strip():
        print("사전 검사 실패: 프롬프트 파일이 비어 있습니다.", file=sys.stderr)
        sys.exit(2)

    # 사전 검사 2: workspace 가 디렉터리로 존재
    ws_path = Path(args.workspace)
    if not ws_path.is_dir():
        print(f"사전 검사 실패: 작업 공간이 디렉터리가 아닙니다: {args.workspace}", file=sys.stderr)
        sys.exit(2)

    # 사전 검사 3: --out 이 workspace 밖
    out_path = Path(args.out)
    try:
        out_resolved = out_path.resolve()
        ws_resolved = ws_path.resolve()
        out_resolved.relative_to(ws_resolved)
        print("사전 검사 실패: --out 이 작업 사본 안에 있습니다.", file=sys.stderr)
        sys.exit(2)
    except ValueError:
        pass

    # B04: --out 이 이미 있으면 종료 2
    if out_path.exists():
        print(f"사전 검사 실패: --out 파일이 이미 존재합니다: {args.out}", file=sys.stderr)
        sys.exit(2)

    # 사전 검사 4: workspace 가 git 작업 사본이고, git status --porcelain --untracked-files=all 이 비어 있음
    pre_code, pre_status = get_git_status(ws_path)
    if pre_code != 0:
        print(f"사전 검사 실패: workspace 가 git 작업 사본이 아닙니다: {pre_status}", file=sys.stderr)
        sys.exit(2)
    if pre_status.strip():
        print(f"사전 검사 실패: 작업 사본이 깨끗하지 않습니다.\n{pre_status}", file=sys.stderr)
        sys.exit(2)

    # B02: git -C <ws> ls-files -v 에서 첫 글자가 'S' 이거나 소문자인 줄이 있으면 종료 2
    ls_res = subprocess.run(
        ["git", "-C", str(ws_path), "ls-files", "-v"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if ls_res.returncode != 0:
        print(f"사전 검사 실패: git ls-files 오류: {ls_res.stderr}", file=sys.stderr)
        sys.exit(2)
    flagged = [line for line in ls_res.stdout.splitlines() if line and (line[0] == "S" or line[0].islower())]
    if flagged:
        print(f"인덱스 플래그: skip-worktree 또는 assume-unchanged 플래그가 설정된 파일이 있습니다.\n" + "\n".join(flagged), file=sys.stderr)
        sys.exit(2)

    # B01, B03: 실행 전 상세 git 상태 기록 (ignored 포함)
    pre_detailed_code, pre_detailed_status = get_detailed_git_status(ws_path)
    if pre_detailed_code != 0:
        print(f"사전 검사 실패: 작업 사본 상태 확인 실패: {pre_detailed_status}", file=sys.stderr)
        sys.exit(2)

    # 실행 명령 구성
    cmd: list[str] = []
    if resolved_bin.endswith(".py"):
        cmd.extend([sys.executable, resolved_bin])
    else:
        cmd.append(resolved_bin)

    cmd.extend([
        "exec",
        "-s",
        "read-only",
        *(["-m", args.model] if args.model else []),
        # 따옴표 없이: .cmd 경유에서 따옴표 이스케이프가 깨지지 않게 (review_run.py 와 동일)
        "-c",
        f"model_reasoning_effort={args.effort}",
        "-C",
        str(args.workspace),
        "-o",
        str(args.out),
        # 프롬프트는 argv 대신 닫힌 stdin(프롬프트 파일)으로 넘겨 .cmd 줄바꿈 절단·메타문자 해석을 막는다.
        "-",
    ])

    # 명령 검증
    joined_cmd = " ".join(cmd)
    for banned in BANNED_SUBSTRINGS:
        if banned in joined_cmd:
            print(f"오류: 금지된 인자가 명령에 포함되어 있습니다 ({banned})", file=sys.stderr)
            sys.exit(2)

    s_indices = [i for i, x in enumerate(cmd) if x == "-s"]
    if len(s_indices) != 1 or cmd[s_indices[0] + 1] != "read-only":
        print("오류: '-s read-only'가 정확히 한 번 포함되어야 합니다.", file=sys.stderr)
        sys.exit(2)

    # --print-plan 처리
    if args.print_plan:
        print(json.dumps({"cmd": cmd}))
        sys.exit(0)

    if cli_res.path is None:
        print(
            f"실행할 수 없음: {resolved_bin} — "
            f"{fc.format_not_found('codex', cli_res, option_hint='--codex-bin <실행 파일 경로>')}",
            file=sys.stderr,
        )
        sys.exit(2)

    if os.name == "nt" and resolved_bin.lower().endswith((".cmd", ".bat")):
        bad_exe = re.search(r'[&|^<>%!\r\n]', cmd[0]) is not None
        bad_arg = next((a for a in cmd[1:] if re.search(r'[&|^<>%!"\r\n]', a)), None)
        if bad_exe or bad_arg is not None:
            print(
                f"인자 오류: Windows 배치 파일({resolved_bin})에 셸 특수 문자가 포함된 경로/인자를 안전하게 전달할 수 없습니다.",
                file=sys.stderr,
            )
            sys.exit(2)

    # 실행 전 작업 사본 파일 해시 표 구성
    try:
        pre_hashes = build_workspace_hashes(ws_path)
    except WorkspaceReadError as e:
        print(f"파일을 읽을 수 없음: {e.path}", file=sys.stderr)
        sys.exit(2)

    # 실행 (B06: OSError 시 "실행할 수 없음: ...", 종료 2)
    # stderr 는 작업 사본 밖 임시 파일로 받아 끝난 뒤 그대로 다시 내보낸다 (한도 초과 판단용, WO-H242)
    import tempfile
    err_capture = tempfile.TemporaryFile()
    prompt_stdin = None
    try:
        prompt_stdin = open(prompt_path, "rb")
        if sys.platform == "win32":
            proc = subprocess.Popen(cmd, stdin=prompt_stdin, stderr=err_capture)
        else:
            proc = subprocess.Popen(cmd, stdin=prompt_stdin, stderr=err_capture, start_new_session=True)
    except OSError as e:
        if prompt_stdin is not None:
            prompt_stdin.close()
        err_capture.close()
        print(f"실행할 수 없음: {e}", file=sys.stderr)
        sys.exit(2)

    timed_out = False
    try:
        proc.wait(timeout=args.cap_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        if sys.platform == "win32":
            kill_res = subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
            )
            if kill_res.returncode != 0:
                proc.kill()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                print("트리 종료 실패: 직접 자식만 끝냄", file=sys.stderr)
            else:
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
    finally:
        if prompt_stdin is not None:
            prompt_stdin.close()

    err_capture.seek(0)
    codex_err_text = err_capture.read().decode("utf-8", errors="replace")
    err_capture.close()
    if codex_err_text:
        sys.stderr.write(codex_err_text)
        sys.stderr.flush()
    if hm is not None and args.model:
        actual = hm.reported_model("codex", codex_err_text)
        if actual and hm.model_mismatch(args.model, actual):
            print(f"알림: 요청 모델 '{args.model}' 과 codex 가 밝힌 모델 '{actual}' 이 다르다 — 자동으로 바꾸지 않는다 (차단 안 함)",
                  file=sys.stderr)

    # 1. 실행 뒤 작업 사본 파일 해시 표 구성 및 비교 (WO-H55)
    try:
        post_hashes = build_workspace_hashes(ws_path)
    except WorkspaceReadError as e:
        print(f"파일을 읽을 수 없음: {e.path}", file=sys.stderr)
        sys.exit(1)

    diff_paths = sorted(
        path for path in (set(pre_hashes) ^ set(post_hashes))
        | {path for path in pre_hashes if path in post_hashes and pre_hashes[path] != post_hashes[path]}
    )
    if diff_paths:
        print("작업 사본 변경:", file=sys.stderr)
        for p in diff_paths:
            print(p, file=sys.stderr)
        sys.exit(1)

    # 2. B08: 실행 뒤 git 상태 확인 (.git/ 내부 변경 또는 상태 확인 실패 시 종료 1)
    post_detailed_code, post_detailed_status = get_detailed_git_status(ws_path)
    if post_detailed_code != 0:
        print(f"작업 사본 상태 확인 실패: {post_detailed_status}", file=sys.stderr)
        sys.exit(1)

    # 3. git 상태 비교도 유지 (리드 보정, Sol 검토 C17 · C18): 내용이 같아도 인덱스 변경(rm --cached · 실행 비트)은 변경이다
    if post_detailed_status != pre_detailed_status:
        pre_lines = set(pre_detailed_status.splitlines())
        post_lines = post_detailed_status.splitlines()
        changed = [line for line in post_lines if line not in pre_lines]
        changed += [f"- {line}" for line in pre_lines if line not in set(post_lines)]
        print("작업 사본 변경 (git 상태):", file=sys.stderr)
        for line in changed:
            print(line, file=sys.stderr)
        sys.exit(1)

    # 상한 초과인 경우 (작업 사본 변경 없음)
    if timed_out:
        print("상한 초과: 프로세스를 끝냈습니다.", file=sys.stderr)
        sys.exit(3)

    # 실행 뒤 검사 2: codex 종료 코드가 0이 아니면 종료 1
    codex_code = proc.returncode
    if codex_code != 0:
        print(f"codex 실패 종료 (종료 코드 {codex_code})", file=sys.stderr)
        tail = codex_err_text[-4000:]
        if hm is not None and hm.is_quota_failure(tail):
            sys.exit(_quota_fallback(hm, cfg, args, prompt_content))
        if hm is not None and args.model and hm.is_model_missing(tail):
            print(f"알림: codex 가 모델 '{args.model}' 을 찾지 못했다 — 자동으로 다른 모델로 바꾸지 않는다. "
                  "확인: python adapters/tools/harness_models.py models --agent codex", file=sys.stderr)
        sys.exit(1)

    # 실행 뒤 검사 3: --out 이 없거나 비면 종료 1 + "결과 없음"
    if not out_path.is_file() or out_path.stat().st_size == 0:
        print("결과 없음: 출력 파일이 생성되지 않았거나 비어 있습니다.", file=sys.stderr)
        sys.exit(1)

    try:
        out_text = out_path.read_text(encoding="utf-8", errors="replace")
        if not out_text.strip():
            print("결과 없음: 출력 파일 내용이 비어 있습니다.", file=sys.stderr)
            sys.exit(1)
    except Exception as e:
        print(f"결과 없음: 출력 파일 읽기 실패: {e}", file=sys.stderr)
        sys.exit(1)

    sys.exit(0)


def _quota_fallback(hm, cfg: dict, args: argparse.Namespace, prompt_content: str = "") -> int:
    """한도 초과: 설정 fallback 의 codex 항목 순서대로 다시 실행한다. 빈 fallback 은 멈춘다 (WO-H242)."""
    chain = hm.fallback_chain(cfg, args.config_agent)
    total = len(chain)
    if not chain:
        print(hm.quota_notice("codex", args.model, None, 0, 0), file=sys.stderr)
        return 1
    idx = args.fallback_depth
    while idx < total and (chain[idx][0] != "codex" or chain[idx][1] == args.model):
        if chain[idx][0] != "codex":
            print(f"알림: 대체 {chain[idx][0]}:{chain[idx][1]} 는 codex 읽기 전용 점검에서 부를 수 없어 건너뛴다", file=sys.stderr)
        idx += 1
    if idx >= total:
        print(f"한도 초과: codex:{args.model or '도구 기본'} — 쓸 수 있는 대체가 남지 않았다. 멈춘다 "
              "(자동으로 더 낮추지 않음)", file=sys.stderr)
        return 1
    fa, fm, feff = chain[idx]
    triggers: list[str] = []
    rr = _load_review_run_lib()
    if rr is not None:
        try:
            triggers.extend(rr.detect_high_risk_triggers(prompt_content))
        except Exception:
            pass
    if hm.text_declares_high_risk(prompt_content):
        triggers.append("지시의 위험도 높음")
    if triggers and not args.fallback_ok:
        print(f"한도 초과 · 고위험 변경({', '.join(triggers)}): 대체 {fa}:{fm} 로 자동 전환하지 않는다 — "
              "사용자에게 묻고, 동의하면 같은 명령에 --fallback-ok 를 붙여 다시 실행한다", file=sys.stderr)
        return 1
    print(hm.quota_notice("codex", args.model, (fa, fm, feff), idx + 1, total), file=sys.stderr)
    new_out = _fallback_out(Path(args.out), idx + 1)
    child = [sys.executable, str(Path(__file__).resolve()), "--workspace", args.workspace, "--prompt-file",
             args.prompt_file, "--out", str(new_out), "--model", fm, "--effort",
             feff if feff in SUPPORTED_EFFORTS else args.effort,
             "--cap-seconds", str(args.cap_seconds),
             "--config-agent", args.config_agent, "--fallback-depth", str(idx + 1)]
    if args.codex_bin:
        child += ["--codex-bin", args.codex_bin]
    if args.agents_config:
        child += ["--agents-config", args.agents_config]
    if args.fallback_ok:
        child.append("--fallback-ok")
    print(f"대체 결과 파일: {new_out}", file=sys.stderr)
    return subprocess.run(child, stdin=subprocess.DEVNULL).returncode


if __name__ == "__main__":
    main()
