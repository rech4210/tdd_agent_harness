"""하네스 selftest 전체를 파일마다 독립 프로세스로 병렬 실행한다 (WO-H95 · WO-H96).

순차 실행과 같은 결과를 더 짧게 내는 것이 목적.
- 파일마다 자식 프로세스 [python, 파일] (같은 인터프리터 안 import 금지 — 환경 변수를 바꾸는 사례가 있다)
- 직전 실행 시간(<log-dir>/selftest-times.json) → 씨앗(tests/selftest_weights.json) 순 가중치로 무거운 것부터(LPT),
  모르는 새 파일은 가장 먼저
- --shard K/N: root 씨앗 무게 기준 LPT 분할 중 K 번째 분할 실행 (1 <= K <= N <= 32, WO-H103)
- --priority: test_priority 기반 3단계 우선순위 순서 실행 (누락 0, Tier 내 LPT 유지, --sequential 병용 시 workers=1 · 우선순위 순)
- 기본은 끝까지 돌려 모든 실패를 보고(종료 1), --fail-fast 면 첫 실패 뒤 새 파일을 시작하지 않는다
- 타임아웃 · Ctrl+C · fail-fast 정리는 프로세스 트리째(Windows Job Object, 그 밖 프로세스 그룹)
사용: python tests/selftest_runner.py [--workers N] [--sequential] [--fail-fast] [--timeout S]
      [--log-dir DIR] [--root DIR] [--python EXE] [--only NAME ...] [--shard K/N]
      [--priority] [--changed PATH ...] [--priority-history PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
for _p in (str(HERE), str(REPO_ROOT / "harness")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import textio  # noqa: E402
SEED = HERE / "selftest_weights.json"
TIMES = "selftest-times.json"


def _selftest_dir(root: Path) -> Path:
    tests_dir = root / "tests" / "selftest"
    if tests_dir.is_dir():
        return tests_dir
    legacy_dir = root / "harness" / "selftest"
    if legacy_dir.is_dir():
        return legacy_dir
    return tests_dir
IS_WIN = os.name == "nt"
MAX_ENV_RETRIES = 5
_PRIORITY_OUTCOME_MAP = {"OK": "pass", "ENV": "env", "FAIL": "fail", "TIMEOUT": "fail"}
_LIVE_BOARD_TESTS = frozenset({
    "check_h251_live_board_cases",
    "check_h252_board_tokens_cases",
    "check_h253_global_board_cases",
    "check_h254_run_records_cases",
    "check_h255_board_items_cases",
    "check_h257_flow_map_cases",
    "check_h286_worktree_cases",
    "check_lane_cases",
})


def _child_env(base_env: dict[str, str], test_name: str, live_dir: Path | None = None) -> dict[str, str]:
    """실행 기록 오염 방지: 항상 시험별 임시 HARNESS_LIVE_DIR 를 강제하고, 비보드 시험은 비활성화한다."""
    child = dict(base_env)
    child.pop("HARNESS_LANG", None)
    if live_dir is not None:
        child["HARNESS_LIVE_DIR"] = str(live_dir)
    if test_name not in _LIVE_BOARD_TESTS:
        child.setdefault("HARNESS_LIVE_DISABLE", "1")
    return child


def _first_fail_brief(first: dict, out_file: Path) -> str:
    """ENV 로 통과한 파일의 최초 실패 요약 한 줄."""
    summ = first.get("summary")
    if isinstance(summ, str) and summ.strip():
        return summ.strip()[:120]
    try:
        lines = [ln.strip() for ln in out_file.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        return "(출력 없음)"
    if not lines:
        return "(출력 없음)"
    for ln in lines:
        if any(tok in ln for tok in ("FAIL", "BAD", "Error", "Traceback", "AssertionError")):
            return ln[:120]
    return lines[-1][:120]


def _rmtree_onerror(func, path, exc_info):
    try:
        os.chmod(path, 0o777)
        func(path)
    except Exception:
        pass


def _cleanup_tmp(tmp_path: Path) -> None:
    # Only the absolute directory allocated by this invocation may be removed.
    if not tmp_path.is_absolute() or tmp_path.resolve() != tmp_path:
        print(f"경고: 임시 폴더 정리 실패 — 남은 1개 이상 (경로 변경: {tmp_path})", flush=True)
        return
    if not tmp_path.exists():
        return
    for _ in range(5):
        try:
            shutil.rmtree(tmp_path, onerror=_rmtree_onerror)
            break
        except Exception:
            time.sleep(0.05)
    if tmp_path.exists():
        count = 0
        for _, dirs, files in os.walk(tmp_path):
            count += len(dirs) + len(files)
        if count == 0 and tmp_path.exists():
            count = 1
        print(f"경고: 임시 폴더 정리 실패 — 남은 {count}개 ({tmp_path})", flush=True)


class _Tree:
    """자식 하나와 그 자손 전체. kill() 은 트리째 끝낸다."""

    def __init__(self, cmd: list[str], cwd: Path, env: dict, out) -> None:
        self.job = None
        if IS_WIN:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.OpenProcess.restype = wintypes.HANDLE
            self._k32 = k32
            job = k32.CreateJobObjectW(None, None)

            class _Basic(ctypes.Structure):
                _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                            ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t),
                            ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t),
                            ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

            class _Ext(ctypes.Structure):
                _fields_ = [("Basic", _Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]

            info = _Ext()
            info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
            # 멈춘 채로 만들어 Job 에 넣은 뒤 깨운다 — 손자가 Job 밖에서 태어날 틈을 없앤다
            self.proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, creationflags=0x4)  # CREATE_SUSPENDED
            h = int(self.proc._handle)  # type: ignore[attr-defined]
            if not k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(h)):
                print(f"경고: Job Object 연결 실패({ctypes.get_last_error()}) — 손자 정리 안 될 수 있음", flush=True)
            ctypes.WinDLL("ntdll").NtResumeProcess(wintypes.HANDLE(h))
            self.job = job
        else:
            self.proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, start_new_session=True)

    def kill(self) -> None:
        if IS_WIN:
            if self.job:
                from ctypes import wintypes
                self._k32.TerminateJobObject(wintypes.HANDLE(self.job), 1)
        else:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            pass

    def close(self) -> None:
        """자식이 끝난 뒤: 남은 자손을 정리하고 핸들을 닫는다(Job 닫힘 = 남은 자손 종료)."""
        if IS_WIN:
            if self.job:
                from ctypes import wintypes
                self._k32.CloseHandle(wintypes.HANDLE(self.job))
                self.job = None
        else:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


SUMMARY_RES = [
    re.compile(r"^\s*(\d+/\d+ 통과)\s*$"),
    re.compile(r"^(Ran \d+ tests?)\b"),
    re.compile(r"^(OK(?: \(.*\))?|FAILED \(.*\))\s*$"),
]


def extract_summary(text: str) -> str | None:
    """결과 줄: `k/n 통과`(마지막 것) · unittest `Ran N tests` + `OK`/`FAILED (...)`. 없으면 None."""
    found: dict[int, str] = {}
    for line in text.splitlines():
        for i, rx in enumerate(SUMMARY_RES):
            m = rx.match(line)
            if m:
                found[i] = m.group(1)
    parts = [found[i] for i in sorted(found)]
    return " · ".join(parts) if parts else None


def load_weights(log_dir: Path) -> dict[str, float]:
    w: dict[str, float] = {}
    try:
        w.update(json.loads(SEED.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    try:
        prev = json.loads((log_dir / TIMES).read_text(encoding="utf-8"))
        for f in prev.get("files", []):
            if isinstance(f.get("seconds"), (int, float)):
                w[f["name"]] = float(f["seconds"])
    except (OSError, ValueError, AttributeError):
        pass
    return w


def load_shard_weights(root: Path) -> dict[str, float]:
    """WO-H103: 분할 무게는 <root>/tests/selftest_weights.json (없으면 구형 harness/) 만 쓴다 (log-dir 기록 무시)."""
    path = root / "tests" / "selftest_weights.json"
    if not path.is_file():
        path = root / "harness" / "selftest_weights.json"
    w: dict[str, float] = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    w[str(k)] = float(v)
    except (OSError, ValueError):
        pass
    return w


def git_state(root: Path) -> str | None:
    try:
        r = subprocess.run(["git", "status", "--porcelain", "--ignored"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    # 파이썬 바이트코드 캐시(__pycache__)는 사례가 저장소에 쓴 것이 아니다 — 비교에서 뺀다 (A3, 2026-12-12).
    # 무시(!!) · 추적 안 됨(??) 항목이고 경로 구성 요소 하나가 정확히 __pycache__ 일 때만 뺀다: 추적 파일의 변경 ·
    # 이름 변경 · my__pycache__ 같은 이름은 그대로 남긴다 (검토 r1)
    # 줄은 LF 로만 나눈다 — splitlines() 는 경로 안의 U+2028 등도 줄 경계로 본다 (검토 r2 N3)
    return "\n".join(line for line in r.stdout.split("\n") if not _is_bytecode_cache(line))


def _is_bytecode_cache(line: str) -> bool:
    if not line.startswith(("!! ", "?? ")):
        return False
    path = line[3:].rstrip("\r").strip('"')
    # __pycache__ 는 폴더여야 한다: 폴더 항목은 "/" 로 끝나므로 마지막 조각을 뺀 구성 요소에 있어야 한다.
    # "?? __pycache__" 같은 일반 파일은 빼지 않는다 (검토 r2 N2)
    return "__pycache__" in path.split("/")[:-1]


def tail(path: Path, n: int = 30) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return "(출력 없음)"


def _is_same_dir(p1: Path, p2: Path) -> bool:
    try:
        if os.path.samefile(p1, p2):
            return True
    except (OSError, ValueError):
        pass
    try:
        r1 = os.path.realpath(p1)
        r2 = os.path.realpath(p2)
        if os.path.normcase(r1) == os.path.normcase(r2):
            return True
    except (OSError, ValueError):
        pass
    return False


LANE_BRANCH_RE = re.compile(r"^lane-(?:agy|codex|claude)[1-9][0-9]*/h(\d+)-[a-z0-9][a-z0-9-]*$")


def lane_wo_from_branch(root: Path) -> tuple[str | None, str]:
    """`git -C <root> branch --show-current` → (WO-H<n> 또는 None, 브랜치 이름 또는 ""). git 실패 · 예외는 (None, "")."""
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "branch", "--show-current"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if r.returncode != 0:
            return None, ""
        branch = r.stdout.strip()
        if not branch:
            return None, ""
        m = LANE_BRANCH_RE.match(branch)
        if m:
            return f"WO-H{m.group(1)}", branch
        return None, branch
    except Exception:
        return None, ""


def wo_precheck(root: Path) -> tuple[str | None, str]:
    """명시 --wo 와 같은 저장소 검사(.git 존재, show-toplevel == root, HEAD full SHA).
    통과 → (head_sha, ""), 실패 → (None, "<이유>"). 예외를 밖으로 내지 않는다."""
    try:
        if not (root / ".git").exists():
            return None, "--root 가 Git 저장소 루트가 아님 (.git 없음)"
        r_top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if r_top.returncode != 0:
            return None, "--root 가 git 저장소가 아니거나 Git 최상위 디렉터리를 확인할 수 없음"
        top_level = Path(r_top.stdout.strip()).resolve()
        if not _is_same_dir(root, top_level):
            return None, f"--root ({root}) 가 Git 최상위 디렉터리 ({top_level}) 와 일치하지 않음"
        r = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if r.returncode != 0:
            return None, "--root 에 HEAD 커밋이 없음"
        head_sha = r.stdout.strip()
        if not re.fullmatch(r"[0-9a-f]{40}", head_sha):
            return None, f"유효하지 않은 full SHA: {head_sha}"
        return head_sha, ""
    except Exception as ex:
        return None, f"git 실행 실패: {ex}"


def default_log_dir(root: Path) -> Path:
    """--log-dir 를 안 줬을 때의 로그 폴더: tempdir 아래 root 별 고유 폴더."""
    norm_root = os.path.normcase(os.path.realpath(str(root)))
    root_hash = hashlib.sha1(norm_root.encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"agent-harness-selftest-{root_hash}"


def _norm_file_key(p: Path) -> tuple[str, str]:
    """(정규화된 부모 디렉터리, 정규화된 파일명) 튜플을 반환한다."""
    return (
        os.path.normcase(os.path.realpath(os.path.dirname(str(p)))),
        os.path.normcase(os.path.basename(str(p))),
    )


def _make_runner_output_filter(
    root: Path,
    *,
    hist_path: Path | None = None,
    lock_path: Path | None = None,
    log_dir: Path | None = None,
    known_stems=(),
):
    """러너 관리 산출물만 정확히 제외하는 술어 is_excluded(rel, *, tracked=False) 를 만든다.

    - tracked/untracked 공통: hist_path 및 lock_path 정확 일치만 제외.
    - untracked 전용: __pycache__/*.pyc, 이력 원자적 임시파일(.<name>.*.tmp),
      log_dir 직하위의 selftest-times.json 및 알려진 테스트 stem 의 .out / .retry.out 만 제외.
    """
    root_real = os.path.realpath(str(root))
    exact_files: set[tuple[str, str]] = set()
    for p in (hist_path, lock_path):
        if p is not None:
            exact_files.add(_norm_file_key(p))

    hist_tmp_spec: tuple[str, str, str] | None = None
    if hist_path is not None:
        hist_parent_norm, hist_leaf_norm = _norm_file_key(hist_path)
        hist_tmp_spec = (hist_parent_norm, f".{hist_leaf_norm}.", os.path.normcase(".tmp"))

    log_dir_norm = os.path.normcase(os.path.realpath(str(log_dir))) if log_dir is not None else None
    log_dir_leaves: set[str] = {os.path.normcase(TIMES)}
    for s in known_stems:
        log_dir_leaves.add(os.path.normcase(f"{s}.out"))
        log_dir_leaves.add(os.path.normcase(f"{s}.retry.out"))

    def is_excluded(rel: str, *, tracked: bool = False) -> bool:
        norm_rel = rel.replace("\\", "/")
        while norm_rel.startswith("./"):
            norm_rel = norm_rel[2:]
        if not norm_rel:
            return False
        cand_parent_norm, cand_leaf_norm = _norm_file_key(Path(os.path.join(root_real, norm_rel)))
        if (cand_parent_norm, cand_leaf_norm) in exact_files:
            return True
        if tracked:
            return False
        parts = [s for s in norm_rel.split("/") if s]
        if "__pycache__" in parts[:-1] or norm_rel.lower().endswith(".pyc"):
            return True
        if hist_tmp_spec is not None:
            hist_parent_norm, tmp_prefix, tmp_suffix = hist_tmp_spec
            if (
                cand_parent_norm == hist_parent_norm
                and cand_leaf_norm.startswith(tmp_prefix)
                and cand_leaf_norm.endswith(tmp_suffix)
                and len(cand_leaf_norm) > len(tmp_prefix) + len(tmp_suffix)
            ):
                return True
        if log_dir_norm is not None and cand_parent_norm == log_dir_norm and cand_leaf_norm in log_dir_leaves:
            return True
        return False

    return is_excluded


def _list_filtered_repo_changes(root: Path, is_excluded=None) -> tuple[bool, list[str], bool, bool, list[str]]:
    """git diff --name-only -z --no-renames HEAD 와 미추적(무시 제외) 파일 목록을 필터링해 반환한다."""
    tracked_ok = False
    tracked_excluded_any = False
    untracked_ok = False
    tracked: list[str] = []
    untracked: list[str] = []

    def _parse_nul(stdout: str, *, is_tracked: bool) -> tuple[list[str], bool]:
        seen: set[str] = set()
        out: list[str] = []
        excluded_any = False
        for raw in stdout.split("\0"):
            if not raw:
                continue
            norm = raw.replace("\\", "/")
            while norm.startswith("./"):
                norm = norm[2:]
            if not norm:
                continue
            if is_excluded is not None and is_excluded(norm, tracked=is_tracked):
                excluded_any = True
                continue
            if norm not in seen:
                seen.add(norm)
                out.append(norm)
        out.sort()
        return out, excluded_any

    try:
        r_diff = subprocess.run(
            ["git", "-C", str(root), "diff", "--name-only", "-z", "--no-renames", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if r_diff.returncode == 0:
            tracked_ok = True
            tracked, tracked_excluded_any = _parse_nul(r_diff.stdout, is_tracked=True)
        r_untracked = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--others", "--exclude-standard", "-z"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if r_untracked.returncode == 0:
            untracked_ok = True
            untracked, _ = _parse_nul(r_untracked.stdout, is_tracked=False)
    except Exception:
        return False, [], False, False, []
    return tracked_ok, tracked, tracked_excluded_any, untracked_ok, untracked


def _detect_changed_files(root: Path, *, is_excluded=None) -> list[str]:
    """git diff --name-only -z --no-renames HEAD 와 미추적(무시 제외) 파일 목록을 필터링해 반환한다. 실패 시 []."""
    tracked_ok, tracked, _, untracked_ok, untracked = _list_filtered_repo_changes(root, is_excluded)
    if not tracked_ok and not untracked_ok:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for p in (*(tracked if tracked_ok else ()), *(untracked if untracked_ok else ())):
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _validate_history_file(hist_path: Path, tp) -> bool:
    """기존 우선순위 이력 파일이 손상되었거나 비-이력 파일/디렉터리이면 경고 후 False 를 반환한다 (원본 덮어쓰기 방지)."""
    if not hist_path.exists():
        return True
    if hist_path.is_dir():
        print(f"경고: 우선순위 이력 경로가 디렉터리임 — 빈 이력으로 진행(기록 생략): {hist_path}", file=sys.stderr)
        return False
    try:
        raw = json.loads(hist_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as ex:
        print(f"경고: 우선순위 이력 파일 손상 — 빈 이력으로 진행(원본 보존, 기록 생략): {hist_path} ({ex})", file=sys.stderr)
        return False
    errs = tp.validate_history_data(raw)
    if errs:
        print(
            f"경고: 우선순위 이력 파일 형식 오류 — 빈 이력으로 진행(원본 보존, 기록 생략): {hist_path} ({errs[0]})",
            file=sys.stderr,
        )
        return False
    return True


def _hash_untracked_files(root: Path, untracked_paths: list[str]) -> str:
    """미추적(무시 제외) 파일의 경로와 내용 해시를 직렬화한다."""
    parts: list[str] = []
    for rel in sorted(p for p in untracked_paths if p):
        full = root / rel
        try:
            if full.is_symlink():
                parts.append(f"{rel}\0symlink\0{os.readlink(full)}")
            elif full.is_file():
                h = hashlib.sha256()
                with open(full, "rb") as fh:
                    for chunk in iter(lambda: fh.read(65536), b""):
                        h.update(chunk)
                parts.append(f"{rel}\0file\0{h.hexdigest()}")
            else:
                parts.append(f"{rel}\0other")
        except OSError:
            parts.append(f"{rel}\0unreadable")
    return "\n".join(parts)


def _priority_state_key(
    root: Path,
    head_sha: str | None,
    *,
    is_excluded=None,
) -> tuple[str, str]:
    """(commit_sha, dirty_fp) 를 안전하게 산출한다. 추적 diff · 미추적 내용 해시를 포함하며 러너 산출물은 제외한다."""
    sha = head_sha or ""
    if not sha:
        try:
            r_head = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if r_head.returncode == 0:
                sha = r_head.stdout.strip()
        except Exception:
            sha = ""
    if not sha:
        sha = "unknown"

    dirty_fp = "unknown"
    tracked_ok, tracked, tracked_excluded_any, untracked_ok, untracked = _list_filtered_repo_changes(root, is_excluded)
    if tracked_ok and untracked_ok:
        diff_ok = True
        diff_parts: list[str] = []
        if tracked:
            if not tracked_excluded_any:
                try:
                    r_full = subprocess.run(
                        ["git", "-C", str(root), "diff", "--no-renames", "HEAD"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=30,
                    )
                except Exception:
                    diff_ok = False
                else:
                    if r_full.returncode != 0:
                        diff_ok = False
                    else:
                        diff_parts.append(r_full.stdout)
            else:
                max_chars = 8000
                max_items = 100
                chunks: list[list[str]] = []
                cur_chunk: list[str] = []
                cur_chars = 0
                for p in tracked:
                    p_cost = len(p) + 4
                    if cur_chunk and (len(cur_chunk) >= max_items or cur_chars + p_cost > max_chars):
                        chunks.append(cur_chunk)
                        cur_chunk = []
                        cur_chars = 0
                    cur_chunk.append(p)
                    cur_chars += p_cost
                if cur_chunk:
                    chunks.append(cur_chunk)
                for chunk in chunks:
                    try:
                        r_chunk = subprocess.run(
                            ["git", "-C", str(root), "diff", "--no-renames", "HEAD", "--", *chunk],
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=30,
                        )
                    except Exception:
                        diff_ok = False
                        break
                    if r_chunk.returncode != 0:
                        diff_ok = False
                        break
                    diff_parts.append(r_chunk.stdout)
        if diff_ok:
            diff_out = "".join(diff_parts)
            if not diff_out and not untracked:
                dirty_fp = "clean"
            else:
                untracked_sig = _hash_untracked_files(root, untracked)
                payload = diff_out + "\n--untracked--\n" + untracked_sig
                dirty_fp = hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:12]
    return sha, dirty_fp


def _order_by_priority(
    files: list[Path],
    weights: dict[str, float],
    hist_path: Path,
    changed_files: list[str],
    tp,
    selftest_rel: str | None = None,
) -> tuple[list[Path], int, int, int, bool]:
    """files 를 test_priority 3단계(T1/T2/T3)로 나누고 각 티어 내부는 LPT(가중치 내림차순, 이름 오름차순)로 정렬한다.
    어떤 파일도 누락하거나 중복하지 않는다. 반환값 마지막 bool 은 이력 기록 허용 여부.
    """
    tier1_raw: set[str] = set()
    tier2_raw: set[str] = set()
    history_ok = _validate_history_file(hist_path, tp)
    if history_ok:
        try:
            plan = tp.compute_priority_plan(hist_path, changed_files=changed_files)
            tier1_raw = {str(x).replace("\\", "/") for x in plan.get("tier1_ids", [])}
            tier2_raw = {str(x).replace("\\", "/") for x in plan.get("tier2_ids", [])}
        except Exception as ex:
            history_ok = False
            print(
                f"경고: 우선순위 계획 계산 실패 — 변경 파일 매칭 및 LPT 로 진행(원본 보존, 기록 생략): {hist_path} ({ex})",
                file=sys.stderr,
            )

    changed_tokens = tp._prepare_changed_tokens(changed_files)
    t1: list[Path] = []
    t2: list[Path] = []
    t3: list[Path] = []
    for f in files:
        rel_id = (
            f"{selftest_rel}/{f.name}"
            if selftest_rel
            else (f.relative_to(Path(files[0]).parents[2]).as_posix() if len(f.parents) >= 3 else f"tests/selftest/{f.name}")
        )
        stem_id = f.stem
        if rel_id in tier1_raw or stem_id in tier1_raw or tp._matches_changed_files(rel_id, changed_tokens):
            t1.append(f)
        elif rel_id in tier2_raw or stem_id in tier2_raw:
            t2.append(f)
        else:
            t3.append(f)

    def lpt_key(f: Path) -> tuple[float, str]:
        return (-weights.get(f.stem, float("inf")), f.stem)

    t1.sort(key=lpt_key)
    t2.sort(key=lpt_key)
    t3.sort(key=lpt_key)
    return [*t1, *t2, *t3], len(t1), len(t2), len(t3), history_ok


def _record_priority_results(
    hist_path: Path,
    results: list[dict],
    *,
    root: Path,
    head_sha: str | None,
    tp,
    writable: bool,
    log_dir: Path | None = None,
    state_key: tuple[str, str] | None = None,
    is_excluded=None,
    known_stems=(),
    selftest_rel: str | None = None,
) -> None:
    """실행 완료된(KILLED 제외) 결과를 우선순위 이력에 fail-safe 로 기록한다. 기존 비-이력/손상 파일은 덮어쓰지 않는다."""
    if not writable:
        return
    rel_dir = selftest_rel or _selftest_dir(root).relative_to(root).as_posix()
    recorded: dict[str, dict[str, object]] = {}
    for r in results:
        outcome = _PRIORITY_OUTCOME_MAP.get(str(r.get("status") or ""))
        if outcome is None:
            continue
        name = r.get("name")
        if not name:
            continue
        recorded[f"{rel_dir}/{name}.py"] = {
            "outcome": outcome,
            "seconds": float(r.get("seconds") or 0.0),
        }
    if not recorded:
        return
    if state_key is not None:
        commit_sha, dirty_fp = state_key
    else:
        filt = is_excluded
        if filt is None:
            lock_path = hist_path.with_name(f"{hist_path.name}.lock")
            filt = _make_runner_output_filter(
                root,
                hist_path=hist_path,
                lock_path=lock_path,
                log_dir=log_dir,
                known_stems=known_stems,
            )
        commit_sha, dirty_fp = _priority_state_key(root, head_sha, is_excluded=filt)
    try:
        tp.record_run(
            hist_path,
            commit_sha=commit_sha,
            dirty_fp=dirty_fp,
            tests=recorded,
        )
    except Exception as ex:
        print(f"경고: 우선순위 이력 기록 실패: {hist_path} ({ex})", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser(description="하네스 selftest 병렬 러너 (WO-H95)")
    ap.add_argument("--workers", type=int, default=min(os.cpu_count() or 1, 8))
    ap.add_argument("--sequential", action="store_true", help="워커 1 · 이름순")
    ap.add_argument("--fail-fast", action="store_true", help="첫 실패 뒤 새 파일을 시작하지 않음")
    ap.add_argument("--timeout", type=float, default=1800.0, help="파일마다 초(기본 1800)")
    ap.add_argument("--log-dir", default=None, help="로그 폴더 (기본: tempdir 아래 root별 고유 폴더)")
    ap.add_argument("--root", default=".")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--only", nargs="+", default=None, help="파일 이름(확장자 없이)으로 좁힘")
    ap.add_argument("--shard", default=None, help="기계 간 분할 K/N (1 <= K <= N <= 32)")
    ap.add_argument("--priority", action="store_true", help="test_priority 기반 3단계 우선순위 순서 실행 (누락 0, --sequential 병용 시 workers=1 · 우선순위 순)")
    ap.add_argument("--changed", action="append", default=None, metavar="PATH", help="Tier 1 매칭용 변경 파일 경로 (반복 가능, 생략 시 git 자동 감지)")
    ap.add_argument("--priority-history", default=None, metavar="PATH", help="우선순위 이력 JSON 경로 (기본: test_priority.default_history_path(root))")
    ap.add_argument("--wo", default=None, help="작업 ID (지정 시 직접 selftest 실행 관측)")
    a = ap.parse_args(argv)
    if not 1 <= a.workers <= 32:
        print("오류: --workers 는 1 ~ 32", file=sys.stderr)
        return 2
    if a.timeout <= 0:
        print("오류: --timeout 은 양수", file=sys.stderr)
        return 2
    shard_k: int | None = None
    shard_n: int | None = None
    if a.shard is not None:
        m = re.fullmatch(r"^(\d+)/(\d+)$", a.shard)
        if not m:
            print(f"오류: 유효하지 않은 --shard 형식: {a.shard}", file=sys.stderr)
            return 2
        try:
            if len(m.group(1)) > 4 or len(m.group(2)) > 4:
                raise ValueError("자릿수 초과")
            shard_k, shard_n = int(m.group(1)), int(m.group(2))
        except ValueError:
            print(f"오류: --shard 범위 위반 (1 <= K <= N <= 32): {a.shard}", file=sys.stderr)
            return 2
        if not (1 <= shard_k <= shard_n <= 32):
            print(f"오류: --shard 범위 위반 (1 <= K <= N <= 32): {a.shard}", file=sys.stderr)
            return 2
    root = Path(a.root).resolve()
    head_sha: str | None = None
    if a.wo is not None:
        wo_pat = re.compile(r"([A-Za-z][A-Za-z0-9]*-[A-Za-z]*\d+[a-z]?|(?:S\d+|\d{2,})-[a-z0-9-]+)")
        if not a.wo or not wo_pat.fullmatch(a.wo):
            print(f"오류: 유효하지 않은 --wo 형식: {a.wo}", file=sys.stderr)
            return 2
        sha, reason = wo_precheck(root)
        if sha is None:
            print(f"오류: {reason}", file=sys.stderr)
            return 2
        head_sha = sha
    else:
        wo_candidate, branch_name = lane_wo_from_branch(root)
        if wo_candidate is None:
            print("계측 생략: WO 를 알 수 없음 — --wo 를 주거나 lane 브랜치(lane-<id>/h<n>-…)에서 실행", file=sys.stderr)
        else:
            sha, reason = wo_precheck(root)
            if sha is None:
                print(f"계측 생략: {reason}", file=sys.stderr)
            else:
                print(f"계측: WO 자동 채움 {wo_candidate} (브랜치 {branch_name})", file=sys.stderr)
                a.wo = wo_candidate
                head_sha = sha

    selftest_dir = _selftest_dir(root)
    selftest_rel = selftest_dir.relative_to(root).as_posix()
    files = sorted(selftest_dir.glob("check_*.py"))
    all_test_stems = frozenset(f.stem for f in files)
    if a.only:
        names = {f.stem for f in files}
        missing = [n for n in a.only if n not in names]
        if missing:
            print(f"오류: 없는 파일 {missing}", file=sys.stderr)
            return 2
        files = [f for f in files if f.stem in set(a.only)]
    if not files:
        print(f"오류: {selftest_dir}/check_*.py 없음", file=sys.stderr)
        return 2

    # WO-H103: --shard K/N 기계 간 분할
    if a.shard is not None and shard_k is not None and shard_n is not None:
        total_files = len(files)
        shard_weights = load_shard_weights(root)
        default_shard_weight = max(shard_weights.values()) if shard_weights else 1.0

        # (무게 내림차순, 이름 오름차순)으로 정렬
        sorted_files = sorted(
            files,
            key=lambda f: (-shard_weights.get(f.stem, default_shard_weight), f.stem),
        )
        buckets: list[list[Path]] = [[] for _ in range(shard_n)]
        bucket_loads: list[float] = [0.0] * shard_n
        for f in sorted_files:
            wt = shard_weights.get(f.stem, default_shard_weight)
            best_idx = min(range(shard_n), key=lambda idx: (bucket_loads[idx], idx))
            buckets[best_idx].append(f)
            bucket_loads[best_idx] += wt

        files = sorted(buckets[shard_k - 1], key=lambda f: f.stem)
        if not files:
            print(f"오류: 분할 {a.shard} 에 배정된 파일 없음", file=sys.stderr)
            return 2
        print(f"shard {a.shard}: {len(files)}/{total_files} files", flush=True)

    log_dir = Path(a.log_dir).resolve() if a.log_dir is not None else default_log_dir(root)
    log_dir.mkdir(parents=True, exist_ok=True)

    child_tmp: Path | None = None
    try:
        child_tmp = Path(tempfile.mkdtemp(prefix="selftest-run-")).resolve()

        workers = 1 if a.sequential else a.workers
        priority_hist_path: Path | None = None
        priority_tp = None
        priority_history_writable = False
        priority_state_key: tuple[str, str] | None = None
        priority_output_filter = None
        if a.priority:
            import test_priority as priority_tp  # lazy import: keep standalone export runner independent

            priority_hist_path = (
                Path(a.priority_history).resolve()
                if a.priority_history is not None
                else priority_tp.default_history_path(root)
            )
            priority_lock_path = priority_hist_path.with_name(f"{priority_hist_path.name}.lock")
            priority_output_filter = _make_runner_output_filter(
                root,
                hist_path=priority_hist_path,
                lock_path=priority_lock_path,
                log_dir=log_dir,
                known_stems=all_test_stems,
            )
            priority_state_key = _priority_state_key(
                root,
                head_sha,
                is_excluded=priority_output_filter,
            )
            changed_files = (
                list(a.changed)
                if a.changed is not None
                else _detect_changed_files(root, is_excluded=priority_output_filter)
            )
            w = load_weights(log_dir)
            queue, n1, n2, n3, priority_history_writable = _order_by_priority(
                files, w, priority_hist_path, changed_files, priority_tp, selftest_rel=selftest_rel
            )
            print(f"priority: T1={n1} T2={n2} T3={n3} (changed={len(changed_files)})", flush=True)
        elif a.sequential:
            queue = list(files)
        else:
            w = load_weights(log_dir)
            queue = sorted(files, key=lambda f: (-w.get(f.stem, float("inf")), f.stem))
        env = dict(os.environ)
        # 순차 러너와 같은 환경: 더하지 않는다(사례가 dict(**environ, PYTHONIOENCODING=...) 로 직접 넣는다 — 겹치면 TypeError)
        env.pop("PYTHONDONTWRITEBYTECODE", None)
        env["TEMP"] = str(child_tmp)
        env["TMP"] = str(child_tmp)
        env["TMPDIR"] = str(child_tmp)

        before = git_state(root)
        started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        t_start = time.monotonic()
        n = len(files)
        running: dict[str, tuple[_Tree, float, object]] = {}
        results: list[dict] = []
        stop = False
        interrupted = False
        stopped_by_fail_fast = False

        file_by_name = {f.stem: f for f in files}
        retry_queue: list[tuple[Path, dict]] = []

        def finish(name: str, status: str, rc: int | None, secs: float, first: dict | None = None) -> None:
            out = (log_dir / f"{name}.retry.out") if first is not None else (log_dir / f"{name}.out")
            try:
                summary = extract_summary(out.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                summary = None
            entry: dict[str, Any] = {"name": name, "seconds": round(secs, 2), "rc": rc, "status": status, "summary": summary}
            if first is not None:
                entry["first"] = first
            results.append(entry)
            shown = status if status != "FAIL" else f"FAIL({rc})"
            extra = ""
            if first is not None:
                f_st = first.get("status")
                f_rc = first.get("rc")
                f_str = f"최초 FAIL({f_rc})" if f_st == "FAIL" else f"최초 {f_st}"
                extra = f", {f_str}"
            print(f"[{len(results)}/{n}] {name} ... {shown} ({secs:.1f}s{extra})", flush=True)

        def reap(tree: _Tree, fh) -> None:
            tree.close()
            fh.close()

        try:
            while queue or running:
                while queue and len(running) < workers and not stop:
                    f = queue.pop(0)
                    fh = open(log_dir / f"{f.stem}.out", "wb")
                    running[f.stem] = (
                        _Tree([a.python, str(f)], root, _child_env(env, f.stem, live_dir=child_tmp / "harness-live" / f.stem), fh),
                        time.monotonic(),
                        fh,
                    )
                if stop and not running:
                    break
                time.sleep(0.05)
                for name in list(running):
                    tree, t0, fh = running[name]
                    rc = tree.proc.poll()
                    secs = time.monotonic() - t0
                    if rc is None and secs > a.timeout:
                        tree.kill()
                        reap(tree, fh)
                        del running[name]
                        status = "TIMEOUT"
                        rc = tree.proc.returncode
                    elif rc is not None:
                        reap(tree, fh)
                        del running[name]
                        status = "OK" if rc == 0 else "FAIL"
                    else:
                        continue

                    if status in ("FAIL", "TIMEOUT") and not a.fail_fast:
                        out = log_dir / f"{name}.out"
                        try:
                            summary = extract_summary(out.read_text(encoding="utf-8", errors="replace"))
                        except OSError:
                            summary = None
                        first_info = {"status": status, "rc": rc, "seconds": round(secs, 2), "summary": summary}
                        retry_queue.append((file_by_name[name], first_info))
                    else:
                        finish(name, status, rc, secs)
                        if a.fail_fast and status != "OK" and not stop:
                            stop = True
                            if queue:
                                stopped_by_fail_fast = True
                                queue.clear()

                if stop and running:
                    stopped_by_fail_fast = True
                    for name in list(running):
                        tree, t0, fh = running.pop(name)
                        tree.kill()
                        reap(tree, fh)
                        finish(name, "KILLED", tree.proc.returncode, time.monotonic() - t0)

            if not interrupted and retry_queue:
                if len(retry_queue) > MAX_ENV_RETRIES:
                    for f, first_info in retry_queue:
                        finish(f.stem, first_info["status"], first_info["rc"], first_info["seconds"])
                else:
                    for f, first_info in retry_queue:
                        if interrupted:
                            break
                        name = f.stem
                        retry_out = log_dir / f"{name}.retry.out"
                        fh = open(retry_out, "wb")
                        t0 = time.monotonic()
                        tree = _Tree([a.python, str(f)], root, _child_env(env, name, live_dir=child_tmp / "harness-live" / f"{name}.retry"), fh)
                        running[name] = (tree, t0, fh)
                        retry_timed_out = False
                        while True:
                            time.sleep(0.05)
                            rc = tree.proc.poll()
                            secs = time.monotonic() - t0
                            if rc is None and secs > a.timeout:
                                tree.kill()
                                reap(tree, fh)
                                del running[name]
                                retry_timed_out = True
                                rc = tree.proc.returncode
                                break
                            elif rc is not None:
                                reap(tree, fh)
                                del running[name]
                                break

                        if retry_timed_out:
                            final_status = "TIMEOUT"
                        elif rc == 0:
                            final_status = "ENV"
                        else:
                            final_status = "FAIL"
                        finish(name, final_status, rc, secs, first=first_info)
        except KeyboardInterrupt:
            interrupted = True
            pending_first = {f.stem: first for f, first in retry_queue}
            for name in list(running):
                tree, t0, fh = running.pop(name)
                tree.kill()
                reap(tree, fh)
                finish(name, "KILLED", tree.proc.returncode, time.monotonic() - t0,
                       first=pending_first.get(name))
            finished_names = {r["name"] for r in results}
            for f, first in retry_queue:
                if f.stem not in finished_names:
                    finish(f.stem, first["status"], first["rc"], first["seconds"])
            print("중단(Ctrl+C) — 돌던 파일을 트리째 정리했다", flush=True)
            stop = True
        finally:
            # Unexpected launch/log errors must not leave children using a directory
            # that the outer finally is about to delete.
            for name in list(running):
                tree, _, fh = running.pop(name)
                try:
                    tree.kill()
                finally:
                    reap(tree, fh)

        total = time.monotonic() - t_start
        ended_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        stopped = interrupted or stopped_by_fail_fast
        completed = (len(results) == n) and (not stopped)
        ok = sum(r["status"] in ("OK", "ENV") for r in results)
        fail = sum(r["status"] == "FAIL" for r in results)
        tmo = sum(r["status"] == "TIMEOUT" for r in results)
        env_count = sum(r["status"] == "ENV" for r in results)
        print(f"DONE {ok}/{n} (FAIL {fail}, TIMEOUT {tmo}, ENV {env_count}) {total:.1f}s", flush=True)
        for r in results:
            if r["status"] == "ENV":
                first_obj = r.get("first") if isinstance(r.get("first"), dict) else {}
                f_st = first_obj.get("status", "FAIL")
                f_rc = first_obj.get("rc")
                f_head = f"FAIL({f_rc})" if f_st == "FAIL" else str(f_st)
                brief = _first_fail_brief(first_obj, log_dir / f"{r['name']}.out")
                print(f"ENV  {r['name']}: 최초 {f_head} — {brief}", flush=True)
        for r in results:
            if r["status"] in ("FAIL", "TIMEOUT"):
                retry_out = log_dir / (r['name'] + '.retry.out')
                out_file = retry_out if "first" in r else (log_dir / (r['name'] + '.out'))
                print(f"\n--- {r['name']} ({r['status']}) 마지막 30줄 ---\n{tail(out_file)}", flush=True)

        # 다음 실행 가중치: 이번에 안 돌린 파일(--only · fail-fast)은 직전 기록을 남긴다
        merged = {r["name"]: r for r in results if r["status"] in ("OK", "FAIL", "TIMEOUT", "ENV")}
        try:
            prev = json.loads((log_dir / TIMES).read_text(encoding="utf-8")).get("files", [])
            for p in prev:
                merged.setdefault(p["name"], p)
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            pass
        doc = {"workers": workers, "total_seconds": round(total, 2), "started_at": started_at,
               "files": sorted(merged.values(), key=lambda r: r["name"])}
        (log_dir / TIMES).write_bytes((json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

        after = git_state(root)
        if before is not None and after is not None and before != after:
            print("경고: 실행 전후 저장소 상태(git status --porcelain --ignored)가 다르다 — 사례가 저장소에 썼을 수 있음",
                  flush=True)

        exit_code = 0 if (ok == n and not stop and completed) else 1

        if priority_hist_path is not None and priority_tp is not None:
            _record_priority_results(
                priority_hist_path,
                results,
                root=root,
                head_sha=head_sha,
                tp=priority_tp,
                writable=priority_history_writable,
                log_dir=log_dir,
                state_key=priority_state_key,
                is_excluded=priority_output_filter,
                known_stems=all_test_stems,
                selftest_rel=selftest_rel,
            )

        if a.wo is not None:
            import uuid
            import selftest_telemetry

            telemetry_event = {
                "schema": 1,
                "kind": "selftest_run",
                "wo": a.wo,
                "run_id": uuid.uuid4().hex,
                "head": head_sha,
                "started_at": started_at,
                "ended_at": ended_at,
                "seconds": round(total, 2),
                "planned": n,
                "executed": len(results),
                "files": sorted(results, key=lambda r: r["name"]),
                "completed": completed,
                "stopped": stopped,
                "exit_code": exit_code,
            }
            if a.shard is not None:
                telemetry_event["shard"] = a.shard
            try:
                selftest_telemetry.record(root, telemetry_event)
            except Exception as ex:
                events_path = root / "reports" / "events.jsonl"
                print(f"계측 기록 실패: {events_path} ({ex})", file=sys.stderr)
                return 1

        return exit_code
    finally:
        if child_tmp is not None:
            _cleanup_tmp(child_tmp)


if __name__ == "__main__":
    sys.exit(main())
