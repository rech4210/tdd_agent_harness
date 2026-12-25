"""사전 등록 시 저장소 밖 참조 구현으로 전체 게이트를 격리 사본에서 미리 실행하는 도구 (WO-H209).

잠금(check_protected_paths.py --write-lock)과 기준 태그(<slice>-base) 확정 전에,
현재 작업 트리의 사전 등록 상태(명세 · 테스트 · 설정)와 저장소 밖의 버리는 참조 구현(--ref-dir)을
임시 격리 사본에서 합쳐 전체 게이트를 실행한다. 원본 저장소는 한 바이트도 바꾸지 않는다.

사용:
  python harness/preflight_gates.py --ref-dir <저장소 밖 폴더> [--slice <ID>] [--wo <ID>]
      [--base <커밋>] [--role implementer] [--only G1,G2,...] [--fail-fast] [--keep-lock]
      [--per-test-mutation] [--out <저장소 밖 JSON 경로>]
종료 코드: 0 모든 게이트 통과 · 1 게이트 또는 사전 잠금 실패 · 2 인자 또는 격리 위반
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

HARNESS_DIR = Path(__file__).resolve().parent
ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapter_loader import load_adapter  # noqa: E402
import textio  # noqa: E402

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

FORBIDDEN_REF_PREFIXES = (
    ".git/",
    "harness/",
    "adapters/",
    "config/",
    "templates/",
    "reports/",
)
FORBIDDEN_REF_EXACT = frozenset({".git", "harness", "adapters", "config", "templates", "reports"})

RUNTIME_REPORT_EXACT = frozenset({
    "reports/gate_report.json",
    "reports/feedback_report.json",
    "reports/g0_report.json",
    "reports/test_mutation.json",
    "reports/events.jsonl",
})
RUNTIME_REPORT_PREFIXES = (
    "reports/runs/",
    "reports/executions/",
    "reports/watch/",
)


class PreflightParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        print(f"인자 오류: {message}", file=sys.stderr)
        sys.exit(2)


def _strip_trailing_sep(raw: str) -> str:
    stripped = raw.rstrip("/\\")
    if not stripped:
        return raw
    if os.name == "nt" and len(stripped) == 2 and stripped[1] == ":":
        return stripped + "\\"
    return stripped


def _is_link_or_junction(path: Path | str) -> bool:
    """심볼릭 링크 및 Windows NTFS 디렉터리 정션(reparse point) 여부를 판정한다 (후행 슬래시 우회 방어, r1 F03)."""
    target = _strip_trailing_sep(str(path))
    if os.path.islink(target):
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if is_junc(target):
                return True
        except OSError:
            pass
    if os.name == "nt":
        try:
            st = os.lstat(target)
            if getattr(st, "st_file_attributes", 0) & REPARSE_ATTR:
                return True
        except OSError:
            pass
    return False


def _is_runtime_report(rel_posix: str) -> bool:
    low = rel_posix.lower()
    if low in RUNTIME_REPORT_EXACT:
        return True
    return any(low.startswith(pfx) for pfx in RUNTIME_REPORT_PREFIXES)


def _is_in_dir_set(rel_posix: str, dir_set: frozenset[str]) -> bool:
    if not dir_set:
        return False
    low = rel_posix.lower()
    return low in dir_set or any(low.startswith(f"{d}/") for d in dir_set)


def _is_forbidden_ref_path(rel_posix: str, extra_forbidden: frozenset[str] = frozenset()) -> bool:
    low = rel_posix.lower()
    if low in FORBIDDEN_REF_EXACT:
        return True
    if any(low.startswith(pfx) for pfx in FORBIDDEN_REF_PREFIXES):
        return True
    return _is_in_dir_set(low, extra_forbidden)


def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW if os.name == "nt" else 0,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )


def _robust_rmtree(path: Path) -> None:
    if not path.exists() and not os.path.lexists(path):
        return

    def on_error(func, p, exc_info):
        try:
            os.chmod(p, 0o777)
            func(p)
        except Exception:
            pass

    shutil.rmtree(path, onerror=on_error)


def _safe_rel_dir_name(raw: str) -> str | None:
    s = raw.strip().replace("\\", "/")
    if not s:
        return None
    norm = posixpath.normpath(s)
    if (
        not norm
        or norm == "."
        or norm == ".."
        or norm.startswith("/")
        or norm.startswith("../")
        or (len(norm) > 1 and norm[1] == ":")
        or _is_forbidden_ref_path(norm)
    ):
        return None
    return norm


def _resolve_adapter_link_dirs() -> list[str]:
    try:
        adapter = load_adapter()
        link_fn = getattr(adapter, "preflight_link_dirs", None)
        raw_dirs = link_fn() if callable(link_fn) else []
    except Exception:
        raw_dirs = []
    out: list[str] = []
    if isinstance(raw_dirs, (list, tuple)):
        for raw_d in raw_dirs:
            if isinstance(raw_d, str):
                safe = _safe_rel_dir_name(raw_d)
                if safe and safe not in out:
                    out.append(safe)
    return out


def _link_dir(src: Path, dst: Path) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi

        create_junc = getattr(_winapi, "CreateJunction", None)
        if callable(create_junc):
            create_junc(str(src), str(dst))
            return _is_link_or_junction(dst)
        if any(c in str(src) + str(dst) for c in ('"', "\r", "\n")):
            return False
        comspec = os.environ.get("ComSpec") or "cmd.exe"
        cmd_line = f'"{comspec}" /d /s /c "mklink /J "{dst}" "{src}""'
        r = subprocess.run(
            cmd_line,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            creationflags=NO_WINDOW,
        )
        return r.returncode == 0 and _is_link_or_junction(dst)
    os.symlink(src, dst, target_is_directory=True)
    return _is_link_or_junction(dst)


def _unlink_linked_dirs(linked_dirs: list[Path]) -> None:
    """정션·심볼릭 링크 자체만 제거한다. 해제 실패 시 rmtree 가 원본을 순회하지 못하도록 예외를 낸다 (r1 A01)."""
    for ld in reversed(linked_dirs):
        try:
            if os.path.islink(ld):
                ld.unlink()
            elif _is_link_or_junction(ld) or os.path.lexists(ld):
                os.rmdir(ld)
        except OSError:
            try:
                os.unlink(ld)
            except OSError:
                pass
        if os.path.lexists(ld) or _is_link_or_junction(ld):
            raise RuntimeError(f"연결 디렉터리 해제 실패(원본 보호를 위해 임시 폴더 재귀 삭제 중단): {ld}")


def _collect_ref_files(
    raw_ref_arg: str,
    root_res: Path,
    extra_forbidden: frozenset[str] = frozenset(),
) -> tuple[Path | None, list[tuple[str, Path]], str | None]:
    if not raw_ref_arg or not raw_ref_arg.strip():
        return None, [], "오류: --ref-dir 경로가 비어 있습니다"
    stripped_arg = _strip_trailing_sep(raw_ref_arg.strip())
    if _is_link_or_junction(stripped_arg):
        return None, [], f"오류: --ref-dir 에 심볼릭 링크 또는 정션은 허용되지 않습니다: {raw_ref_arg}"

    ref_path = Path(stripped_arg)
    if not ref_path.exists() or not ref_path.is_dir():
        return None, [], f"오류: --ref-dir 디렉터리를 찾을 수 없습니다: {raw_ref_arg}"

    ref_res = ref_path.resolve()
    if ref_res == root_res or ref_res.is_relative_to(root_res) or root_res.is_relative_to(ref_res):
        return (
            None,
            [],
            f"오류: --ref-dir 는 저장소({root_res}) 바깥의 독립 폴더여야 합니다: {ref_res}",
        )

    collected: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(ref_res, followlinks=False):
        base = Path(dirpath)
        for dname in list(dirnames):
            dp = base / dname
            rel_d = dp.relative_to(ref_res).as_posix()
            if _is_link_or_junction(dp):
                return None, [], f"오류: --ref-dir 내부 심볼릭 링크 또는 정션은 허용되지 않습니다: {rel_d}"
            if _is_forbidden_ref_path(rel_d, extra_forbidden):
                return None, [], f"오류: --ref-dir 에 하네스·설정·보고서·연결 환경·.git 경로를 포함할 수 없습니다: {rel_d}"
        for fname in sorted(filenames):
            fp = base / fname
            rel_f = fp.relative_to(ref_res).as_posix()
            if _is_link_or_junction(fp):
                return None, [], f"오류: --ref-dir 내부 심볼릭 링크 또는 정션은 허용되지 않습니다: {rel_f}"
            if _is_forbidden_ref_path(rel_f, extra_forbidden):
                return None, [], f"오류: --ref-dir 에 하네스·설정·보고서·연결 환경·.git 경로를 포함할 수 없습니다: {rel_f}"
            if fp.is_file():
                collected.append((rel_f, fp))

    collected.sort(key=lambda item: item[0])
    if not collected:
        return None, [], f"오류: --ref-dir 에 일반 파일이 없습니다: {ref_res}"
    return ref_res, collected, None


def _prepare_file_parent(tmp_repo: Path, dst_p: Path) -> None:
    """파일↔디렉터리 타입 변경 충돌을 정리하고 상위 디렉터리를 준비한다."""
    ancestors: list[Path] = []
    cur = dst_p.parent
    while cur != tmp_repo and tmp_repo in cur.parents:
        ancestors.append(cur)
        cur = cur.parent
    for anc in reversed(ancestors):
        if anc.exists() and not anc.is_dir():
            anc.unlink(missing_ok=True)
    if dst_p.exists() and dst_p.is_dir():
        _robust_rmtree(dst_p)
    dst_p.parent.mkdir(parents=True, exist_ok=True)


def _sync_working_tree_to_scratch(
    root_res: Path,
    tmp_repo: Path,
    link_dirs: frozenset[str] = frozenset(),
) -> str | None:
    """현재 저장소 작업 트리(추적 수정·스테이지 삭제·작업 트리 삭제 + 미추적 비무시 파일)를 격리 사본에 동기화한다."""
    p_tracked = _run_git(root_res, "-c", "core.quotepath=false", "ls-files", "-z")
    if p_tracked.returncode != 0:
        return f"오류: git ls-files 실패: {p_tracked.stderr.strip()}"
    p_untracked = _run_git(root_res, "-c", "core.quotepath=false", "ls-files", "--others", "--exclude-standard", "-z")
    if p_untracked.returncode != 0:
        return f"오류: git ls-files --others 실패: {p_untracked.stderr.strip()}"
    p_cloned = _run_git(tmp_repo, "-c", "core.quotepath=false", "ls-files", "-z")
    if p_cloned.returncode != 0:
        return f"오류: 사본 git ls-files 실패: {p_cloned.stderr.strip()}"

    tracked = [x.replace("\\", "/") for x in p_tracked.stdout.split("\0") if x]
    untracked = [x.replace("\\", "/") for x in p_untracked.stdout.split("\0") if x]
    cloned = [x.replace("\\", "/") for x in p_cloned.stdout.split("\0") if x]

    # 원본에서 유지될 파일 집합 계산 (git rm 삭제 파일 · 런타임 보고서 · 어댑터 연결 환경 디렉터리는 제외, r1 F04 · r2 R2-02)
    keep_files: list[str] = []
    seen_keep: set[str] = set()
    for rel_posix in [*tracked, *untracked]:
        if rel_posix in seen_keep or _is_runtime_report(rel_posix) or _is_in_dir_set(rel_posix, link_dirs):
            continue
        src_p = root_res / rel_posix
        if _is_link_or_junction(src_p):
            return f"오류: 작업 트리에 심볼릭 링크 또는 정션이 있습니다: {rel_posix}"
        if src_p.is_file():
            seen_keep.add(rel_posix)
            keep_files.append(rel_posix)

    # 복제본(HEAD)에 있었으나 현재 작업 트리/인덱스에서 사라진 파일(git rm · git mv · rm) 및 런타임 보고서 제거
    for c_rel in cloned:
        if c_rel not in seen_keep:
            c_dst = tmp_repo / c_rel
            if c_dst.is_file() or _is_link_or_junction(c_dst):
                c_dst.unlink(missing_ok=True)

    for rel_posix in keep_files:
        src_p = root_res / rel_posix
        dst_p = tmp_repo / rel_posix
        _prepare_file_parent(tmp_repo, dst_p)
        dst_p.write_bytes(src_p.read_bytes())
        try:
            os.chmod(dst_p, stat.S_IMODE(src_p.stat().st_mode))
        except OSError:
            pass

    for rt_exact in RUNTIME_REPORT_EXACT:
        (tmp_repo / rt_exact).unlink(missing_ok=True)
    for rt_pfx in RUNTIME_REPORT_PREFIXES:
        rt_dir = tmp_repo / rt_pfx.rstrip("/")
        if rt_dir.is_dir():
            _robust_rmtree(rt_dir)

    return None


def _has_linked_ancestor(tmp_repo: Path, dst_f: Path) -> bool:
    cur = dst_f
    while cur != tmp_repo:
        if _is_link_or_junction(cur):
            return True
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def main(argv: list[str] | None = None) -> int:
    textio.configure_stdio()
    ap = PreflightParser(description="사전 등록 시 저장소 밖 참조 구현으로 전체 게이트 격리 실행")
    ap.add_argument("--ref-dir", required=True, help="저장소 밖 참조 구현 디렉터리 경로")
    ap.add_argument("--slice", default="", help="슬라이스 ID (config/slices.toml)")
    ap.add_argument("--wo", default="", help="작업 지시서 ID (기본: --slice 또는 PREFLIGHT)")
    ap.add_argument("--base", default="", help="명시적 기준 커밋 (생략 시 현재 작업 트리 + 임시 잠금으로 기준 생성)")
    ap.add_argument("--role", default="implementer", help="판정 역할 (기본: implementer)")
    ap.add_argument("--only", default="", help="실행할 게이트 목록 (쉼표 구분)")
    ap.add_argument("--fail-fast", action="store_true", help="첫 실패 게이트에서 즉시 중단 (기본은 전체 실행)")
    ap.add_argument("--keep-going", action="store_true", help="실패 게이트가 있어도 끝까지 실행 (기본 활성)")
    ap.add_argument("--keep-lock", action="store_true", help="임시 잠금(--write-lock)을 새로 생성하지 않고 현재 잠금 유지")
    ap.add_argument("--per-test-mutation", action="store_true", help="테스트별 변이 측정 옵션 전달")
    ap.add_argument("--out", default="", help="저장소 밖 사전 실행 보고서(JSON) 저장 경로")
    args = ap.parse_args(argv)

    root_res = ROOT.resolve()
    adapter_link_dirs = _resolve_adapter_link_dirs()
    extra_forbidden = frozenset(d.lower() for d in adapter_link_dirs)

    ref_res, ref_files, ref_err = _collect_ref_files(args.ref_dir, root_res, extra_forbidden=extra_forbidden)
    if ref_err or ref_res is None:
        print(ref_err or "오류: --ref-dir 검증 실패", file=sys.stderr)
        return 2

    out_path: Path | None = None
    if args.out:
        stripped_out = _strip_trailing_sep(args.out.strip())
        if _is_link_or_junction(stripped_out):
            print(f"오류: --out 에 심볼릭 링크 또는 정션은 허용되지 않습니다: {args.out}", file=sys.stderr)
            return 2
        cand_out = Path(stripped_out).resolve()
        if cand_out == root_res or cand_out.is_relative_to(root_res) or root_res.is_relative_to(cand_out):
            print(f"오류: --out 은 원본 저장소({root_res}) 바깥 경로여야 합니다: {cand_out}", file=sys.stderr)
            return 2
        if cand_out.exists() and cand_out.is_dir():
            print(f"오류: --out 경로가 디렉터리입니다: {cand_out}", file=sys.stderr)
            return 2
        out_path = cand_out

    explicit_base_sha = ""
    if args.base:
        if args.base.startswith("-"):
            print(f"오류: 유효하지 않은 --base 값입니다: {args.base}", file=sys.stderr)
            return 2
        p_rev = _run_git(root_res, "rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}")
        if p_rev.returncode != 0:
            print(f"오류: 기준 커밋을 찾을 수 없습니다: {args.base}", file=sys.stderr)
            return 2
        explicit_base_sha = p_rev.stdout.strip()

    tmp_dir = Path(tempfile.mkdtemp(prefix="h209-preflight-"))
    tmp_repo = tmp_dir / "repo"
    linked_dirs: list[Path] = []
    try:
        p_clone = _run_git(root_res, "clone", "--quiet", "--no-hardlinks", str(root_res), str(tmp_repo))
        if p_clone.returncode != 0:
            print(f"오류: 임시 격리 저장소 복제 실패: {p_clone.stderr.strip()}", file=sys.stderr)
            return 2

        for k, v in (
            ("user.name", "preflight"),
            ("user.email", "preflight@example.invalid"),
            ("gc.auto", "0"),
            ("commit.gpgsign", "false"),
        ):
            _run_git(tmp_repo, "config", k, v)

        auto_locked = False
        if explicit_base_sha:
            p_co = _run_git(tmp_repo, "checkout", "--quiet", "-f", explicit_base_sha)
            if p_co.returncode != 0:
                print(f"오류: 기준 커밋 체크아웃 실패 ({explicit_base_sha}): {p_co.stderr.strip()}", file=sys.stderr)
                return 2
            base_sha = explicit_base_sha
        else:
            sync_err = _sync_working_tree_to_scratch(root_res, tmp_repo, link_dirs=extra_forbidden)
            if sync_err:
                print(sync_err, file=sys.stderr)
                return 2

            if not args.keep_lock:
                lock_script = tmp_repo / "harness" / "check_protected_paths.py"
                p_lock = subprocess.run(
                    [sys.executable, "-B", str(lock_script), "--write-lock"],
                    cwd=tmp_repo,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=NO_WINDOW if os.name == "nt" else 0,
                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                )
                if p_lock.returncode != 0:
                    msg = (p_lock.stdout + "\n" + p_lock.stderr).strip()
                    print(f"[사전 게이트] 임시 잠금 실패:\n{msg}", file=sys.stderr)
                    return 1
                auto_locked = True

            p_add = _run_git(tmp_repo, "add", "-A")
            if p_add.returncode != 0:
                print(f"오류: 임시 기준 스테이지 실패: {p_add.stderr.strip()}", file=sys.stderr)
                return 2
            p_cm = _run_git(tmp_repo, "commit", "--allow-empty", "-qm", "preflight-base")
            if p_cm.returncode != 0:
                print(f"오류: 임시 기준 커밋 생성 실패: {p_cm.stderr.strip()}", file=sys.stderr)
                return 2

            # 워커 워크트리가 <slice>-base 를 체크아웃할 때와 동일하게 .gitattributes 필터를 거쳐 재체크아웃한다
            p_ls_tmp = _run_git(tmp_repo, "-c", "core.quotepath=false", "ls-files", "-z")
            if p_ls_tmp.returncode == 0:
                for rel_t in p_ls_tmp.stdout.split("\0"):
                    if rel_t:
                        tp = tmp_repo / rel_t
                        if tp.is_file() or _is_link_or_junction(tp):
                            tp.unlink(missing_ok=True)
            p_re_co = _run_git(tmp_repo, "checkout", "-f", "-q", "HEAD")
            if p_re_co.returncode != 0:
                print(f"오류: 임시 기준 재체크아웃 실패: {p_re_co.stderr.strip()}", file=sys.stderr)
                return 2

            p_head = _run_git(tmp_repo, "rev-parse", "HEAD")
            if p_head.returncode != 0:
                print(f"오류: 임시 기준 커밋 확인 실패: {p_head.stderr.strip()}", file=sys.stderr)
                return 2
            base_sha = p_head.stdout.strip()

        # 어댑터 실행 환경 디렉터리 연결 (있는 경우에만; .git/info/exclude 에 등록하고 정리 시 링크만 먼저 해제)
        git_exclude = tmp_repo / ".git" / "info" / "exclude"
        for safe_d in adapter_link_dirs:
            src_env = root_res / safe_d
            dst_env = tmp_repo / safe_d
            if (
                src_env.is_dir()
                and not _is_link_or_junction(src_env)
                and not dst_env.exists()
                and not os.path.lexists(dst_env)
            ):
                try:
                    linked_ok = _link_dir(src_env, dst_env)
                except OSError as exc:
                    print(f"오류: 실행 환경 디렉터리 연결 실패 ({safe_d}): {exc}", file=sys.stderr)
                    return 2
                if not linked_ok:
                    print(f"오류: 실행 환경 디렉터리 연결을 생성하지 못했습니다: {safe_d}", file=sys.stderr)
                    return 2
                linked_dirs.append(dst_env)
                git_exclude.parent.mkdir(parents=True, exist_ok=True)
                prev_ex = git_exclude.read_text(encoding="utf-8", errors="replace") if git_exclude.is_file() else ""
                sep = "" if (not prev_ex or prev_ex.endswith("\n")) else "\n"
                git_exclude.write_text(f"{prev_ex}{sep}/{safe_d}\n/{safe_d}/\n", encoding="utf-8", newline="\n")

        # 참조 구현 파일을 임시 기준 커밋 위에 덮어쓴다 (연결 디렉터리 침범 이중 차단 + 파일 모드 보존, r1 F01·A02 · r2 R2-03)
        for rel_f, src_f in ref_files:
            dst_f = tmp_repo / rel_f
            if _has_linked_ancestor(tmp_repo, dst_f) or any(
                dst_f == ld or dst_f in ld.parents for ld in linked_dirs
            ):
                print(f"오류: --ref-dir 경로가 연결된 환경 디렉터리와 충돌합니다: {rel_f}", file=sys.stderr)
                return 2
            _prepare_file_parent(tmp_repo, dst_f)
            dst_f.write_bytes(src_f.read_bytes())
            try:
                os.chmod(dst_f, stat.S_IMODE(src_f.stat().st_mode))
            except OSError:
                pass

        wo_val = args.wo or args.slice or "PREFLIGHT"
        gate_cmd = [
            sys.executable,
            "-B",
            str(tmp_repo / "harness" / "run_gates.py"),
            "--role",
            args.role,
            "--base",
            base_sha,
            "--wo",
            wo_val,
        ]
        if args.slice:
            gate_cmd.extend(["--slice", args.slice])
        if args.only:
            gate_cmd.extend(["--only", args.only])
        if not args.fail_fast:
            gate_cmd.append("--keep-going")
        if args.per_test_mutation:
            gate_cmd.append("--per-test-mutation")

        print(
            f"[사전 게이트 — 격리 사본 실행 (원본 무변경, 참조 구현 파일 {len(ref_files)}개"
            f"{', 임시 잠금 적용' if auto_locked else ''})]"
        )
        p_gates = subprocess.run(
            gate_cmd,
            cwd=tmp_repo,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW if os.name == "nt" else 0,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        if p_gates.stdout:
            sys.stdout.write(p_gates.stdout)
            sys.stdout.flush()
        if p_gates.stderr:
            sys.stderr.write(p_gates.stderr)
            sys.stderr.flush()

        scratch_rep = tmp_repo / "reports" / "gate_report.json"
        if out_path is not None and scratch_rep.is_file():
            try:
                rep_doc = json.loads(scratch_rep.read_text(encoding="utf-8"))
                if isinstance(rep_doc, dict):
                    rep_doc["preflight"] = {
                        "isolated": True,
                        "ref_dir": str(ref_res),
                        "base_mode": "explicit" if explicit_base_sha else "working_tree",
                        "scratch_base_sha": base_sha,
                        "auto_locked": auto_locked,
                        "overlaid_files": [r for r, _ in ref_files],
                    }
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_text(
                        json.dumps(rep_doc, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                        newline="\n",
                    )
            except Exception as e:
                print(f"오류: 사전 실행 보고서 저장 실패 ({out_path}): {e}", file=sys.stderr)
                return 2

        return p_gates.returncode
    finally:
        _unlink_linked_dirs(linked_dirs)
        _robust_rmtree(tmp_dir)


if __name__ == "__main__":
    sys.exit(main())
