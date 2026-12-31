"""연결된 git 작업 폴더(worktree) 상태 점검 및 안전한 정리 (WO-H286).

표준 라이브러리만 사용한다. 기본 동작과 clean(미리보기)은 어떤 파일 · 브랜치도 지우지 않으며,
--apply 를 명시한 경우에만 모든 안전 조건을 통과한 작업 폴더를 제거한다.

사용:
  python harness/worktree_clean.py [status] [--base <기준>] [--json]
  python harness/worktree_clean.py clean [--base <기준>] [--delete-branch] [--apply] [--json]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

# 바이트코드 파일 생성으로 작업 트리가 더러워지지 않게 로컬 import 전에 끈다.
sys.dont_write_bytecode = True

USAGE = """사용법:
  python harness/worktree_clean.py [status] [--base <기준>] [--json]
  python harness/worktree_clean.py clean [--base <기준>] [--delete-branch] [--apply] [--json]

명령:
  status            연결된 git 작업 폴더 상태를 읽기 전용으로 점검합니다 (기본 명령)
  clean             정리 가능한 작업 폴더를 미리 보거나(--apply 시) 안전하게 제거합니다

옵션:
  --base <기준>     병합 여부를 판정할 기준 브랜치 또는 커밋
  --delete-branch   (clean) 작업 폴더 제거 후 병합된 로컬 브랜치도 안전 삭제(-d)
  --apply           (clean) 미리보기 대신 실제로 작업 폴더를 제거합니다
  --json            결과를 JSON 형식으로 출력합니다
  -h, --help        이 도움말을 표시합니다

참고:
  실행 기록이 손상되면 정리를 보류합니다. 사유에 표시된 파일을 확인한 뒤 다시 점검하세요.
  git update-index --skip-worktree 로 숨긴 변경은 git status 에 나타나지 않아 감지되지 않습니다.
  서로 다른 OS 환경(예: 호스트와 Linux 하위 환경)은 프로세스 공간과 경로 형식이 다르므로, 작업자가 실행 중인 같은 환경에서 점검·정리를 실행하세요.
"""

_IN_PROGRESS_MARKERS = (
    "MERGE_HEAD",
    "REBASE_HEAD",
    "rebase-merge",
    "rebase-apply",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "sequencer",
    "BISECT_LOG",
)


class WorktreeFatalError(Exception):
    """사용자 안내 후 즉시 종료해야 하는 오류."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class _GitResult:
    returncode: int
    stdout: bytes | str
    stderr: bytes | str
    error: str | None = None


@dataclass(frozen=True)
class _CliOptions:
    mode: str
    base_ref: str | None
    delete_branch: bool
    apply: bool
    as_json: bool
    show_help: bool = False


@dataclass(frozen=True)
class _ActiveRunsState:
    workdirs: tuple[Path, ...]
    read_failed: bool = False
    has_unknown_location: bool = False
    failed_path: Path | None = None


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass


def _norm_path(path: Path | str) -> Path:
    p = Path(path)
    try:
        resolved = p.resolve()
    except OSError:
        resolved = Path(os.path.abspath(str(p)))
    if os.name == "nt":
        return Path(os.path.normcase(os.path.abspath(str(resolved))))
    return resolved


def _is_zero_sha(sha: str | None) -> bool:
    return not sha or set(sha) == {"0"}


def _clean_git_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    return env


def _run_git(cwd: Path, args: list[str], *, binary: bool = False) -> _GitResult:
    cmd = ["git", "-C", str(cwd), *args]
    env = _clean_git_env()
    try:
        if binary:
            proc = subprocess.run(cmd, capture_output=True, env=env)
            return _GitResult(proc.returncode, proc.stdout, proc.stderr, None)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        return _GitResult(proc.returncode, proc.stdout, proc.stderr, None)
    except FileNotFoundError:
        empty: bytes | str = b"" if binary else ""
        return _GitResult(-1, empty, empty, "git 실행 파일을 찾을 수 없습니다.")
    except OSError as err:
        empty = b"" if binary else ""
        return _GitResult(-1, empty, empty, f"git 실행 실패: {err}")


def parse_worktree_porcelain_z(raw: bytes) -> list[dict[str, Any]]:
    """git worktree list --porcelain -z 출력을 작업 폴더 목록으로 파싱한다."""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def _finish() -> None:
        nonlocal current
        if current is not None and current.get("path"):
            entries.append(current)
        current = None

    for tok_b in raw.split(b"\x00"):
        if not tok_b:
            _finish()
            continue
        tok = tok_b.decode("utf-8", errors="replace")
        if tok.startswith("worktree "):
            _finish()
            current = {
                "path": tok[len("worktree ") :],
                "head": None,
                "branch": None,
                "detached": False,
                "bare": False,
                "locked": False,
                "lock_reason": "",
                "prunable": False,
                "prunable_reason": "",
            }
            continue
        if current is None:
            continue
        if tok.startswith("HEAD "):
            current["head"] = tok[len("HEAD ") :].strip() or None
        elif tok.startswith("branch "):
            ref = tok[len("branch ") :].strip()
            if ref.startswith("refs/heads/"):
                current["branch"] = ref[len("refs/heads/") :]
            else:
                current["branch"] = ref or None
        elif tok == "detached":
            current["detached"] = True
        elif tok == "bare":
            current["bare"] = True
        elif tok == "locked":
            current["locked"] = True
            current["lock_reason"] = ""
        elif tok.startswith("locked "):
            current["locked"] = True
            current["lock_reason"] = tok[len("locked ") :].strip()
        elif tok == "prunable":
            current["prunable"] = True
            current["prunable_reason"] = ""
        elif tok.startswith("prunable "):
            current["prunable"] = True
            current["prunable_reason"] = tok[len("prunable ") :].strip()

    _finish()
    return entries


def _is_regenerable_cache_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").strip("/")
    if not norm:
        return False
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return False
    if any(p == "__pycache__" for p in parts):
        return True
    filename = parts[-1].lower()
    return filename.endswith(".pyc") or filename.endswith(".pyo")


def parse_status_porcelain_z(raw: bytes) -> tuple[int, int, list[str]]:
    """git status --porcelain=v1 -z 출력에서 (미커밋 변경 수, 추적 안 된 파일 수, 무시된 비캐시 경로 목록)을 반환한다."""
    modified = 0
    untracked = 0
    ignored: list[str] = []
    tokens = raw.split(b"\x00")
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if not tok:
            break
        status = tok[:2]
        if status == b"??":
            untracked += 1
            i += 1
        elif status == b"!!":
            raw_path = tok[3:].decode("utf-8", errors="replace") if len(tok) > 3 else ""
            if raw_path and not _is_regenerable_cache_path(raw_path):
                ignored.append(raw_path)
            i += 1
        else:
            modified += 1
            if b"R" in status or b"C" in status:
                i += 2
            else:
                i += 1
    return modified, untracked, ignored


def _discover_raw_worktrees(start_dir: Path) -> tuple[Path, list[dict[str, Any]]]:
    if not start_dir.exists():
        raise WorktreeFatalError(f"대상 폴더를 찾을 수 없습니다: {start_dir}", exit_code=2)
    res = _run_git(start_dir, ["worktree", "list", "--porcelain", "-z"], binary=True)
    if res.error:
        raise WorktreeFatalError(res.error, exit_code=2)
    if res.returncode != 0:
        detail = res.stderr.decode("utf-8", errors="replace").strip() if isinstance(res.stderr, bytes) else str(res.stderr).strip()
        msg = "git 저장소가 아니거나 작업 폴더 목록을 읽을 수 없습니다."
        if detail:
            msg = f"{msg} ({detail.splitlines()[0]})"
        raise WorktreeFatalError(msg, exit_code=2)
    raw = res.stdout if isinstance(res.stdout, bytes) else str(res.stdout).encode("utf-8", "replace")
    entries = parse_worktree_porcelain_z(raw)
    if not entries:
        raise WorktreeFatalError("작업 폴더 정보를 찾을 수 없습니다.", exit_code=2)
    primary_root = Path(entries[0]["path"])
    return primary_root, entries


def _rev_parse_commit(primary_root: Path, ref: str) -> str | None:
    res = _run_git(primary_root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if res.error:
        raise WorktreeFatalError(res.error, exit_code=2)
    if res.returncode != 0:
        return None
    sha = str(res.stdout).strip()
    return sha or None


def _is_local_branch(primary_root: Path, name: str) -> bool:
    res = _run_git(primary_root, ["show-ref", "--verify", "--quiet", f"refs/heads/{name}"])
    return res.error is None and res.returncode == 0


def resolve_base(primary_root: Path, primary_entry: dict[str, Any], base_ref: str | None) -> dict[str, str | None]:
    """병합 기준 커밋과 브랜치를 결정한다."""
    if base_ref is not None:
        sha = _rev_parse_commit(primary_root, base_ref)
        if not sha:
            raise WorktreeFatalError(f"기준 브랜치 또는 커밋을 찾을 수 없습니다: {base_ref}", exit_code=2)
        branch: str | None = None
        if base_ref.startswith("refs/heads/"):
            cand = base_ref[len("refs/heads/") :]
            if _is_local_branch(primary_root, cand):
                branch = cand
        elif _is_local_branch(primary_root, base_ref):
            branch = base_ref
        elif base_ref == "HEAD" and isinstance(primary_entry.get("branch"), str):
            branch = primary_entry["branch"]
        return {"ref": base_ref, "sha": sha, "branch": branch}

    primary_branch = primary_entry.get("branch")
    if isinstance(primary_branch, str) and primary_branch:
        sha = _rev_parse_commit(primary_root, f"refs/heads/{primary_branch}")
        if sha:
            return {"ref": primary_branch, "sha": sha, "branch": primary_branch}

    for fallback_branch in ("main", "master"):
        sha = _rev_parse_commit(primary_root, f"refs/heads/{fallback_branch}")
        if sha:
            return {"ref": fallback_branch, "sha": sha, "branch": fallback_branch}

    primary_head = primary_entry.get("head")
    if isinstance(primary_head, str) and not _is_zero_sha(primary_head):
        sha = _rev_parse_commit(primary_root, primary_head)
        if sha:
            return {"ref": "HEAD", "sha": sha, "branch": None}

    head_sha = _rev_parse_commit(primary_root, "HEAD")
    if head_sha:
        return {"ref": "HEAD", "sha": head_sha, "branch": None}

    raise WorktreeFatalError("기준 커밋을 찾을 수 없습니다 (아직 커밋이 없는 저장소입니다).", exit_code=2)


def _resolve_protected_branches(primary_root: Path, base_branch: str | None) -> set[str]:
    protected: set[str] = {"main", "master"}
    if isinstance(base_branch, str) and base_branch:
        protected.add(base_branch)
    res = _run_git(primary_root, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"])
    if res.error is None and res.returncode == 0:
        target = str(res.stdout).strip()
        if target.startswith("origin/"):
            target = target[len("origin/") :]
        if target:
            protected.add(target)
    return protected


def _looks_like_path(value: str) -> bool:
    s = value.strip()
    if not s:
        return False
    if "/" in s or "\\" in s:
        return True
    try:
        return Path(s).is_absolute()
    except OSError:
        return False


def _extract_run_location(rec: dict[str, Any]) -> Path | None:
    raw_workdir = rec.get("workdir")
    if isinstance(raw_workdir, str) and raw_workdir.strip():
        return _norm_path(raw_workdir.strip())
    raw_scope = rec.get("scope")
    if isinstance(raw_scope, str) and _looks_like_path(raw_scope):
        return _norm_path(raw_scope.strip())
    return None


def _parse_runs_file(
    runs_file: Path,
    *,
    is_own: bool,
    self_pid: int,
    self_started: str | None,
    pid_cache: dict[int, str | None],
    live_runs_mod: Any,
) -> tuple[list[Path], bool, bool]:
    """단일 runs.jsonl 파일을 읽어 (활성 작업 폴더 목록, 읽기 실패 여부, 위치 미상 여부)를 반환한다."""
    try:
        exists = runs_file.exists() or runs_file.is_symlink()
    except OSError:
        return [], True, False

    if not exists:
        return [], False, False

    try:
        content = runs_file.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return [], True, False

    starts: dict[str, dict[str, Any]] = {}
    ended: set[str] = set()
    # 한 줄을 잃으면 실행 중인 폴더가 지워질 수 있다. JSON 문자열의 U+2028 등은 줄 경계가 아니다.
    for line in content.split("\n"):
        text = line.strip(" \t\r")
        if not text:
            continue
        try:
            rec = json.loads(text)
        except (ValueError, RecursionError):
            return [], True, False
        if not isinstance(rec, dict):
            return [], True, False
        run_id = rec.get("run")
        ev = rec.get("ev")
        if not isinstance(run_id, str) or not run_id.strip():
            return [], True, False
        if ev == "start":
            starts[run_id] = rec
        elif ev == "end":
            ended.add(run_id)
        else:
            return [], True, False

    active_workdirs: list[Path] = []
    has_unknown_location = False
    for run_id, rec in starts.items():
        if run_id in ended:
            continue
        pid = rec.get("pid")
        pid_started = rec.get("pid_started")
        workdir = rec.get("workdir")
        if not (isinstance(pid, int) and not isinstance(pid, bool) and pid > 0):
            return [], True, False
        if not (isinstance(pid_started, str) and pid_started.strip()):
            return [], True, False
        if workdir is not None and (not isinstance(workdir, str) or "\x00" in workdir):
            return [], True, False
        if pid not in pid_cache:
            try:
                pid_cache[pid] = live_runs_mod.process_started(pid)
            except Exception:
                pid_cache[pid] = None
        if pid_cache[pid] != pid_started:
            continue
        if pid == self_pid and self_started is not None and pid_started == self_started:
            continue
        try:
            loc = _extract_run_location(rec)
        except (OSError, ValueError, RuntimeError):
            return [], True, False
        if loc is None:
            if is_own:
                has_unknown_location = True
        else:
            active_workdirs.append(loc)
    return active_workdirs, False, has_unknown_location


def _load_active_runs(primary_root: Path) -> _ActiveRunsState:
    """현재 저장소 및 같은 live 폴더 아래 타 저장소의 runs.jsonl 을 읽기 전용으로 읽어 활성 작업 위치 상태를 반환한다."""
    try:
        harness_dir = str(Path(__file__).resolve().parent)
        if harness_dir not in sys.path:
            sys.path.insert(0, harness_dir)
        import live_runs
    except Exception:
        return _ActiveRunsState(workdirs=(), read_failed=True)

    try:
        own_runs_file = live_runs.live_runs_path(primary_root)
    except Exception:
        return _ActiveRunsState(workdirs=(), read_failed=True)

    self_pid = os.getpid()
    try:
        self_started = live_runs.process_started(self_pid)
    except Exception:
        self_started = None

    pid_cache: dict[int, str | None] = {}
    own_workdirs, own_failed, own_unknown = _parse_runs_file(
        own_runs_file,
        is_own=True,
        self_pid=self_pid,
        self_started=self_started,
        pid_cache=pid_cache,
        live_runs_mod=live_runs,
    )
    if own_failed:
        return _ActiveRunsState(workdirs=(), read_failed=True, failed_path=own_runs_file)

    active_workdirs: list[Path] = list(own_workdirs)
    own_norm = _norm_path(own_runs_file)
    live_base_dir = own_runs_file.parent.parent
    try:
        base_exists = live_base_dir.exists()
    except OSError:
        return _ActiveRunsState(workdirs=(), read_failed=True, failed_path=live_base_dir)

    if base_exists:
        try:
            with os.scandir(live_base_dir) as it:
                child_dirs = [Path(entry.path) for entry in it if entry.is_dir(follow_symlinks=True)]
        except OSError:
            return _ActiveRunsState(workdirs=(), read_failed=True, failed_path=live_base_dir)

        for child_dir in child_dirs:
            foreign_runs = child_dir / "runs.jsonl"
            if _norm_path(foreign_runs) == own_norm:
                continue
            f_workdirs, f_failed, _f_unknown = _parse_runs_file(
                foreign_runs,
                is_own=False,
                self_pid=self_pid,
                self_started=self_started,
                pid_cache=pid_cache,
                live_runs_mod=live_runs,
            )
            if f_failed:
                return _ActiveRunsState(workdirs=(), read_failed=True, failed_path=foreign_runs)
            active_workdirs.extend(f_workdirs)

    return _ActiveRunsState(
        workdirs=tuple(active_workdirs),
        read_failed=False,
        has_unknown_location=own_unknown,
    )


def _resolve_gitdir(wt_path: Path) -> Path | None:
    dot_git = wt_path / ".git"
    try:
        if dot_git.is_dir():
            return dot_git
        if dot_git.is_file():
            content = dot_git.read_text(encoding="utf-8", errors="replace")
            for raw_line in content.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if line.lower().startswith("gitdir:"):
                    target_raw = line[len("gitdir:") :].strip()
                    if not target_raw:
                        return None
                    target = Path(target_raw)
                    if not target.is_absolute():
                        target = (wt_path / target).resolve()
                    return target if target.is_dir() else None
                return None
    except OSError:
        return None
    return None


def _classify_entry(
    entry: dict[str, Any],
    *,
    index: int,
    primary_root: Path,
    norm_primary: Path,
    norm_cwd: Path,
    base_sha: str,
    active_runs: _ActiveRunsState,
    all_worktree_paths: list[Path],
) -> dict[str, Any]:
    wt_path = Path(entry["path"])
    norm_wt = _norm_path(wt_path)
    branch = entry.get("branch") if isinstance(entry.get("branch"), str) else None
    head = entry.get("head") if isinstance(entry.get("head"), str) else None

    if index == 0 or entry.get("bare") or norm_wt == norm_primary:
        return {
            "path": entry["path"],
            "branch": branch,
            "head": head,
            "classification": "main",
            "safe": False,
            "reasons": ["주 저장소"],
        }

    if entry.get("prunable") or not wt_path.exists():
        return {
            "path": entry["path"],
            "branch": branch,
            "head": head,
            "classification": "prunable",
            "safe": False,
            "reasons": ["폴더가 이미 없음 (git worktree prune 대상)"],
        }

    reasons: list[str] = []

    if entry.get("locked"):
        lock_reason = str(entry.get("lock_reason") or "").strip()
        if lock_reason:
            reasons.append(f"잠긴 작업 폴더: {lock_reason}")
        else:
            reasons.append("잠긴 작업 폴더")

    if norm_cwd == norm_wt or norm_cwd.is_relative_to(norm_wt):
        reasons.append("현재 작업 폴더")

    if any(other != norm_wt and other.is_relative_to(norm_wt) for other in all_worktree_paths):
        reasons.append("내부에 다른 작업 폴더 포함")

    if active_runs.read_failed:
        detail = f": {active_runs.failed_path}" if active_runs.failed_path is not None else ""
        reasons.append(f"실행 기록 확인 실패{detail}")
    else:
        if any(loc == norm_wt or loc.is_relative_to(norm_wt) for loc in active_runs.workdirs):
            reasons.append("실행 중인 작업 있음")
        if active_runs.has_unknown_location:
            reasons.append("실행 중인 작업 위치 확인 불가")

    gitdir = _resolve_gitdir(wt_path)
    if gitdir is None:
        reasons.append("git 메타데이터 확인 실패")
    elif any((gitdir / marker).exists() for marker in _IN_PROGRESS_MARKERS):
        reasons.append("진행 중인 git 작업(병합/리베이스 등)")

    status_res = _run_git(
        wt_path,
        ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching"],
        binary=True,
    )
    if status_res.error is not None or status_res.returncode != 0:
        reasons.append("git 상태 확인 실패")
    else:
        raw_status = status_res.stdout if isinstance(status_res.stdout, bytes) else b""
        modified, untracked, ignored = parse_status_porcelain_z(raw_status)
        if modified > 0:
            reasons.append(f"미커밋 변경 {modified}건")
        if untracked > 0:
            reasons.append(f"추적 안 된 파일 {untracked}건")
        if ignored:
            reasons.append(f"무시된 파일 {len(ignored)}건 (예: {ignored[0]})")

    if _is_zero_sha(head):
        reasons.append("커밋 없음(초기 상태)")
    else:
        assert head is not None
        anc_res = _run_git(primary_root, ["merge-base", "--is-ancestor", head, base_sha])
        if anc_res.error is not None:
            reasons.append("병합 여부 확인 실패")
        elif anc_res.returncode == 0:
            pass
        elif anc_res.returncode == 1:
            cnt_res = _run_git(primary_root, ["rev-list", "--count", f"{base_sha}..{head}"])
            ahead: int | None = None
            if cnt_res.error is None and cnt_res.returncode == 0:
                try:
                    val = int(str(cnt_res.stdout).strip())
                    if val > 0:
                        ahead = val
                except ValueError:
                    ahead = None
            if ahead is not None:
                reasons.append(f"미병합 커밋 {ahead}개")
            else:
                reasons.append("미병합 커밋 있음")
        else:
            reasons.append("병합 여부 확인 실패")

    if not reasons:
        return {
            "path": entry["path"],
            "branch": branch,
            "head": head,
            "classification": "safe",
            "safe": True,
            "reasons": [],
        }
    return {
        "path": entry["path"],
        "branch": branch,
        "head": head,
        "classification": "keep",
        "safe": False,
        "reasons": reasons,
    }


def _count_worktrees(worktrees: list[dict[str, Any]]) -> dict[str, int]:
    counts = {
        "total": len(worktrees),
        "main": 0,
        "safe": 0,
        "keep": 0,
        "prunable": 0,
    }
    for wt in worktrees:
        cls = wt["classification"]
        if cls in counts:
            counts[cls] += 1
    return counts


def inspect_worktrees(
    root: Path | str | None = None,
    *,
    base_ref: str | None = None,
    cwd: Path | str | None = None,
) -> dict[str, Any]:
    """연결된 git 작업 폴더를 읽기 전용으로 점검하고 결과 딕셔너리를 반환한다."""
    start_dir = Path.cwd() if root is None else Path(root)
    effective_cwd = Path.cwd() if cwd is None else Path(cwd)
    primary_root, raw_entries = _discover_raw_worktrees(start_dir)
    base = resolve_base(primary_root, raw_entries[0], base_ref)
    base_sha = base["sha"]
    assert isinstance(base_sha, str)

    norm_primary = _norm_path(primary_root)
    norm_cwd = _norm_path(effective_cwd)
    active_runs = _load_active_runs(primary_root)
    all_worktree_paths = [_norm_path(e["path"]) for e in raw_entries]

    worktrees = [
        _classify_entry(
            entry,
            index=idx,
            primary_root=primary_root,
            norm_primary=norm_primary,
            norm_cwd=norm_cwd,
            base_sha=base_sha,
            active_runs=active_runs,
            all_worktree_paths=all_worktree_paths,
        )
        for idx, entry in enumerate(raw_entries)
    ]

    return {
        "mode": "status",
        "apply": False,
        "delete_branch": False,
        "primary": str(primary_root),
        "base": base,
        "counts": _count_worktrees(worktrees),
        "worktrees": worktrees,
        "removed": [],
        "skipped": [],
        "errors": [],
    }


def clean_worktrees(
    root: Path | str | None = None,
    *,
    base_ref: str | None = None,
    delete_branch: bool = False,
    apply: bool = False,
    cwd: Path | str | None = None,
    before_remove_hook: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """안전한 작업 폴더를 미리 보거나(--apply 시) 제거한다."""
    start_dir = Path.cwd() if root is None else Path(root)
    effective_cwd = Path.cwd() if cwd is None else Path(cwd)
    doc = inspect_worktrees(start_dir, base_ref=base_ref, cwd=effective_cwd)
    doc["mode"] = "clean"
    doc["apply"] = bool(apply)
    doc["delete_branch"] = bool(delete_branch)

    if not apply:
        return doc

    primary_root = Path(doc["primary"])
    norm_primary = _norm_path(primary_root)
    norm_cwd = _norm_path(effective_cwd)
    base_sha = doc["base"]["sha"]
    base_branch = doc["base"]["branch"]
    protected_branches = _resolve_protected_branches(primary_root, base_branch)
    assert isinstance(base_sha, str)

    removed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for wt in doc["worktrees"]:
        if not wt["safe"]:
            continue

        if before_remove_hook is not None:
            before_remove_hook(wt)

        # 제거 직전 상태 재확인 (TOCTOU 방지)
        target_norm = _norm_path(wt["path"])
        try:
            _, fresh_entries = _discover_raw_worktrees(primary_root)
        except WorktreeFatalError as err:
            skipped.append(
                {
                    "path": wt["path"],
                    "branch": wt["branch"],
                    "reason": "실행 직전 상태 변경",
                    "reasons": ["실행 직전 상태 변경", str(err)],
                }
            )
            continue

        fresh_match: tuple[int, dict[str, Any]] | None = None
        for idx, entry in enumerate(fresh_entries):
            if _norm_path(entry["path"]) == target_norm:
                fresh_match = (idx, entry)
                break

        if fresh_match is None:
            skipped.append(
                {
                    "path": wt["path"],
                    "branch": wt["branch"],
                    "reason": "실행 직전 상태 변경",
                    "reasons": ["실행 직전 상태 변경", "작업 폴더 목록에서 사라짐"],
                }
            )
            continue

        fresh_runs = _load_active_runs(primary_root)
        fresh_norm_paths = [_norm_path(e["path"]) for e in fresh_entries]
        fresh_wt = _classify_entry(
            fresh_match[1],
            index=fresh_match[0],
            primary_root=primary_root,
            norm_primary=norm_primary,
            norm_cwd=norm_cwd,
            base_sha=base_sha,
            active_runs=fresh_runs,
            all_worktree_paths=fresh_norm_paths,
        )
        if not fresh_wt["safe"]:
            skipped.append(
                {
                    "path": wt["path"],
                    "branch": fresh_wt["branch"],
                    "reason": "실행 직전 상태 변경",
                    "reasons": ["실행 직전 상태 변경", *fresh_wt["reasons"]],
                }
            )
            continue

        rm_res = _run_git(primary_root, ["worktree", "remove", wt["path"]])
        if rm_res.error is not None or rm_res.returncode != 0:
            err_detail = rm_res.error or str(rm_res.stderr).strip() or str(rm_res.stdout).strip() or f"exit {rm_res.returncode}"
            errors.append(
                {
                    "path": wt["path"],
                    "branch": fresh_wt["branch"],
                    "action": "worktree_remove",
                    "message": err_detail.splitlines()[0],
                }
            )
            continue

        branch_name = fresh_wt["branch"]
        branch_deleted = False
        if delete_branch and branch_name and branch_name not in protected_branches:
            br_res = _run_git(primary_root, ["branch", "-d", branch_name])
            if br_res.error is not None or br_res.returncode != 0:
                err_detail = br_res.error or str(br_res.stderr).strip() or str(br_res.stdout).strip() or f"exit {br_res.returncode}"
                errors.append(
                    {
                        "path": wt["path"],
                        "branch": branch_name,
                        "action": "branch_delete",
                        "message": err_detail.splitlines()[0],
                    }
                )
            else:
                branch_deleted = True

        removed.append(
            {
                "path": wt["path"],
                "branch": branch_name,
                "branch_deleted": branch_deleted,
            }
        )

    doc["removed"] = removed
    doc["skipped"] = skipped
    doc["errors"] = errors
    return doc


def render_text(doc: dict[str, Any]) -> str:
    base = doc["base"]
    counts = doc["counts"]
    sha_short = str(base["sha"])[:8] if base.get("sha") else "?"
    lines = [
        f"주 저장소: {doc['primary']}",
        f"기준: {base['ref']} ({sha_short})",
        (
            f"요약: 전체 {counts['total']}개 "
            f"(주 저장소 {counts['main']}, 정리 가능 {counts['safe']}, "
            f"유지 {counts['keep']}, 폴더 없음 {counts['prunable']})"
        ),
    ]

    safe_items = [w for w in doc["worktrees"] if w["classification"] == "safe"]
    keep_items = [w for w in doc["worktrees"] if w["classification"] == "keep"]
    prunable_items = [w for w in doc["worktrees"] if w["classification"] == "prunable"]

    protected_branches: set[str] = set()
    if doc["mode"] == "clean" and not doc["apply"] and doc["delete_branch"]:
        protected_branches = _resolve_protected_branches(Path(doc["primary"]), base.get("branch"))

    if safe_items:
        lines.append(f"정리 가능 ({len(safe_items)}개):")
        for w in safe_items:
            br_label = w["branch"] or "detached"
            extra = ""
            if (
                doc["mode"] == "clean"
                and not doc["apply"]
                and doc["delete_branch"]
                and w["branch"]
                and w["branch"] not in protected_branches
            ):
                extra = f" (브랜치 '{w['branch']}' 삭제 예정)"
            lines.append(f"  - {w['path']} [{br_label}]{extra}")

    if keep_items:
        lines.append(f"유지 ({len(keep_items)}개):")
        for w in keep_items:
            br_label = w["branch"] or "detached"
            lines.append(f"  - {w['path']} [{br_label}] — {', '.join(w['reasons'])}")

    if prunable_items:
        lines.append(f"폴더 없음 ({len(prunable_items)}개):")
        for w in prunable_items:
            br_label = w["branch"] or "detached"
            lines.append(f"  - {w['path']} [{br_label}] — {', '.join(w['reasons'])}")

    if doc["mode"] == "clean":
        if not doc["apply"]:
            if counts["safe"] > 0:
                lines.append("안내: 미리보기만 실행했습니다. 실제로 정리하려면 같은 명령에 --apply 를 붙이세요.")
            else:
                lines.append("안내: 정리할 수 있는 작업 폴더가 없습니다.")
        else:
            removed = doc["removed"]
            skipped = doc["skipped"]
            errors = doc["errors"]
            lines.append(f"정리 결과: 제거 {len(removed)}개, 건너뜀 {len(skipped)}개, 오류 {len(errors)}건")
            for item in removed:
                br_note = f" (브랜치 '{item['branch']}' 삭제됨)" if item.get("branch_deleted") else ""
                lines.append(f"  제거: {item['path']}{br_note}")
            for item in skipped:
                lines.append(f"  건너뜀: {item['path']} — {', '.join(item['reasons'])}")
            for item in errors:
                lines.append(f"  오류: {item['path']} [{item['action']}] — {item['message']}")
    elif counts["safe"] > 0:
        lines.append("안내: 정리 대상을 미리 보려면 'python harness/worktree_clean.py clean' 을 실행하세요.")

    return "\n".join(lines)


def _parse_args(argv: list[str]) -> _CliOptions:
    if not argv:
        return _CliOptions("status", None, False, False, False, False)

    if argv[0] in ("-h", "--help"):
        return _CliOptions("status", None, False, False, False, True)

    if argv[0] in ("status", "clean"):
        mode = argv[0]
        rest = argv[1:]
    elif argv[0].startswith("-"):
        mode = "status"
        rest = argv
    else:
        raise WorktreeFatalError(f"알 수 없는 하위 명령입니다: {argv[0]}", exit_code=2)

    base_ref: str | None = None
    delete_branch = False
    apply = False
    as_json = False

    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok in ("-h", "--help"):
            return _CliOptions(mode, base_ref, delete_branch, apply, as_json, True)
        if tok == "--json":
            as_json = True
        elif tok == "--apply":
            if mode != "clean":
                raise WorktreeFatalError("--apply 옵션은 clean 명령에서만 사용할 수 있습니다.", exit_code=2)
            apply = True
        elif tok == "--delete-branch":
            if mode != "clean":
                raise WorktreeFatalError("--delete-branch 옵션은 clean 명령에서만 사용할 수 있습니다.", exit_code=2)
            delete_branch = True
        elif tok == "--base":
            if i + 1 >= len(rest) or not rest[i + 1].strip() or rest[i + 1].startswith("-"):
                raise WorktreeFatalError("--base 옵션 뒤에 기준 브랜치 또는 커밋을 지정하세요.", exit_code=2)
            base_ref = rest[i + 1]
            i += 1
        elif tok.startswith("--base="):
            val = tok[len("--base=") :]
            if not val.strip():
                raise WorktreeFatalError("--base 옵션 뒤에 기준 브랜치 또는 커밋을 지정하세요.", exit_code=2)
            base_ref = val
        elif tok.startswith("-"):
            raise WorktreeFatalError(f"알 수 없는 옵션입니다: {tok}", exit_code=2)
        else:
            raise WorktreeFatalError(f"알 수 없는 인자입니다: {tok}", exit_code=2)
        i += 1

    return _CliOptions(mode, base_ref, delete_branch, apply, as_json, False)


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = sys.argv[1:] if argv is None else list(argv)

    try:
        opts = _parse_args(args)
    except WorktreeFatalError as err:
        print(f"오류: {err}", file=sys.stderr)
        print(USAGE, end="", file=sys.stderr)
        return err.exit_code

    if opts.show_help:
        print(USAGE, end="")
        return 0

    try:
        cwd = Path.cwd()
        if opts.mode == "clean":
            doc = clean_worktrees(
                cwd,
                base_ref=opts.base_ref,
                delete_branch=opts.delete_branch,
                apply=opts.apply,
                cwd=cwd,
            )
        else:
            doc = inspect_worktrees(cwd, base_ref=opts.base_ref, cwd=cwd)
    except WorktreeFatalError as err:
        print(f"오류: {err}", file=sys.stderr)
        return err.exit_code

    if opts.as_json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        print(render_text(doc))

    return 1 if doc.get("errors") else 0


if __name__ == "__main__":
    sys.exit(main())
