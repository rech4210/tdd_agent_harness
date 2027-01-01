"""새 프로젝트 만들기 (HD-17).

하네스 저장소 HEAD 커밋의 내용에서 하네스 소유 경로 · 설정 틀 · 문서를 복사하고,
새 git 저장소를 초기화하며, 프로젝트 틀 문서를 렌더링하고 골격을 만든다.

사용:
  python harness/new_project.py <대상 폴더> --package <이름> [--upstream <주소>] [--commit]
"""

from __future__ import annotations

import argparse
import datetime
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HARNESS_ROOT = Path(__file__).resolve().parents[1]
OWNED_PATHS = ["harness", "adapters", "templates", "config", "docs"]
ROOT_FILES = [".gitignore", ".gitattributes"]
COMMON_ROLE_DIR = Path("templates") / "roles" / "common"
SKILL_SRC = Path("templates") / "skills"
SKILL_DESTS = (Path(".claude") / "skills", Path(".agents") / "skills")
BEGIN = "<!-- harness:roles:begin -->"
END = "<!-- harness:roles:end -->"


def _configure_stdio_replace() -> None:
    """한국어 Windows 콘솔에서도 안내 글이 깨지거나 오류로 멈추지 않게 한다."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass


def check_python_version() -> bool:
    """프로젝트를 만들기 전에 Python 3.12+ 여부를 확인하고 찾는 방법을 알린다."""
    if sys.version_info >= (3, 12):
        return True
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
    print(
        f"오류: Python 3.12+ 가 필요합니다 (현재 {py_ver}). 프로젝트를 만들지 않았습니다.\n"
        "설치된 Python 3.12+ 찾기 및 다시 실행:\n"
        "  Windows: py --list  →  py -3.12 harness/new_project.py <대상 폴더> --package <이름>\n"
        "  macOS/Linux: which python3.12  →  python3.12 harness/new_project.py <대상 폴더> --package <이름>",
        file=sys.stderr,
    )
    return False


def _check_git_identity() -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ.copy()
        env.pop("GIT_DIR", None)
        env.pop("GIT_WORK_TREE", None)
        env["GIT_CEILING_DIRECTORIES"] = str(Path(tmp).resolve().parent)
        for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
            proc = subprocess.run(
                ["git", "var", var],
                cwd=tmp, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace"
            )
            if proc.returncode != 0:
                return [
                    "--commit 옵션은 git 작성자 설정(user.name / user.email)이 필요합니다. 먼저 실행:\n"
                    '  git config --global user.name "이름"\n'
                    '  git config --global user.email "이메일"'
                ]
    return []


def validate(target_path: Path, package_name: str, commit: bool = False) -> list[str]:
    errors: list[str] = []

    # 검사 ①: 하네스 저장소의 harness · adapters · templates · config · docs 에 커밋 안 된 변경 · 추적 안 된 파일
    status_proc = subprocess.run(
        ["git", "status", "--porcelain", "--", *OWNED_PATHS],
        cwd=HARNESS_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if status_proc.returncode != 0:
        errors.append(f"git status 실패: {status_proc.stderr.strip()}")
    elif status_proc.stdout.strip():
        dirty_lines = [line for line in status_proc.stdout.splitlines() if line.strip()]
        shown = ", ".join(line.strip() for line in dirty_lines[:5])
        extra = f" 외 {len(dirty_lines) - 5}건" if len(dirty_lines) > 5 else ""
        errors.append(
            f"하네스 저장소 경로({', '.join(OWNED_PATHS)})에 커밋 안 된 변경이나 추적 안 된 파일이 있습니다: "
            f"{shown}{extra}"
        )

    # 검사 ②: 대상이 있고 비어 있지 않음 (빈 폴더는 됨)
    if target_path.exists():
        if not target_path.is_dir() or any(target_path.iterdir()):
            errors.append(f"대상 폴더 '{target_path}' 가 이미 존재하고 비어 있지 않습니다")

    # 검사 ③: 대상이 하네스 저장소 안
    try:
        target_path.relative_to(HARNESS_ROOT)
        errors.append(f"대상 폴더 '{target_path}' 가 하네스 저장소 안에 있습니다")
    except ValueError:
        pass

    # 검사 ④: 패키지 이름이 ^[a-z_][a-z0-9_]*$ 가 아님 (B2: re.fullmatch)
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", package_name):
        errors.append(f"패키지 이름 '{package_name}' 이 식별자 형식(^[a-z_][a-z0-9_]*$)이 아닙니다")

    # 검사 ⑤: --commit 옵션 시 git 작성자 설정 사전 확인
    if commit:
        errors.extend(_check_git_identity())

    return errors


def copy_head_files(target_path: Path) -> bool:
    all_targets = OWNED_PATHS + ROOT_FILES
    tree_proc = subprocess.run(
        ["git", "ls-tree", "--name-only", "HEAD", "--", *all_targets],
        cwd=HARNESS_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if tree_proc.returncode != 0:
        print(f"오류: git ls-tree 실패: {tree_proc.stderr.strip()}", file=sys.stderr)
        return False

    existing_names = set(tree_proc.stdout.splitlines())
    archive_paths = [p for p in all_targets if p in existing_names]
    if not archive_paths:
        print("오류: HEAD 에 복사할 하네스 파일이 없습니다", file=sys.stderr)
        return False

    proc = subprocess.run(
        ["git", "archive", "HEAD", "--", *archive_paths],
        cwd=HARNESS_ROOT, capture_output=True
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        print(f"오류: git archive 실패: {err}", file=sys.stderr)
        return False

    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(target_path, filter="data")
            else:
                tar.extractall(target_path)
    except Exception as e:
        print(f"오류: tar 압축 풀기 실패: {e}", file=sys.stderr)
        return False

    for rf in ROOT_FILES:
        if rf in archive_paths and not (target_path / rf).is_file():
            show_proc = subprocess.run(["git", "show", f"HEAD:{rf}"], cwd=HARNESS_ROOT, capture_output=True)
            if show_proc.returncode != 0:
                print(f"오류: git show HEAD:{rf} 실패: {show_proc.stderr.decode('utf-8', errors='replace').strip()}", file=sys.stderr)
                return False
            if not show_proc.stdout:
                print(f"오류: HEAD:{rf} 내용이 비어 있습니다", file=sys.stderr)
                return False
            (target_path / rf).write_bytes(show_proc.stdout)

    return True


def render_project_templates(target_path: Path, package_name: str, harness_ref: str) -> bool:
    tpl_dir = target_path / "templates" / "project"
    if not tpl_dir.is_dir():
        return True
    today_str = datetime.date.today().isoformat()
    try:
        for f in sorted(tpl_dir.rglob("*")):
            if f.is_file():
                rel = f.relative_to(tpl_dir)
                dest = target_path / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                text = f.read_text(encoding="utf-8")
                rendered = (
                    text.replace("{{PROJECT}}", target_path.name)
                    .replace("{{PACKAGE}}", package_name)
                    .replace("{{DATE}}", today_str)
                    .replace("{{HARNESS_REF}}", harness_ref)
                )
                dest.write_text(rendered, encoding="utf-8", newline="\n")
        return True
    except Exception as e:
        print(f"오류: 프로젝트 문서 틀 렌더링 실패: {e}", file=sys.stderr)
        return False


def install_common_role_docs(target_path: Path) -> bool:
    common_dir = target_path / COMMON_ROLE_DIR
    if not common_dir.is_dir():
        print(f"오류: 공통 안내문 디렉터리가 없습니다: {common_dir}", file=sys.stderr)
        return False
    md_files = sorted(f for f in common_dir.glob("*.md") if f.is_file())
    if not md_files:
        print(f"오류: 공통 안내문 파일이 없습니다: {common_dir}", file=sys.stderr)
        return False

    begin_b = BEGIN.encode("utf-8")
    end_b = END.encode("utf-8")
    try:
        for mf in md_files:
            dest = target_path / mf.name
            if dest.exists() and not dest.is_file():
                print(f"오류: 대상 파일 '{dest.name}' 이 일반 파일이 아닙니다", file=sys.stderr)
                return False
            doc_content = mf.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
            section_b = f"{BEGIN}\n{doc_content}\n{END}\n".encode("utf-8")
            if not dest.exists():
                dest.write_bytes(section_b)
                continue
            curr_b = dest.read_bytes()
            if b"\x00" in curr_b:
                print(f"오류: 기존 파일 '{dest.name}' 이 UTF-8 이 아닙니다", file=sys.stderr)
                return False
            try:
                curr_b.decode("utf-8")
            except UnicodeDecodeError:
                print(f"오류: 기존 파일 '{dest.name}' 이 UTF-8 이 아닙니다", file=sys.stderr)
                return False
            idx_begin = curr_b.find(begin_b)
            idx_end = curr_b.find(end_b)
            if idx_begin != -1 and idx_end != -1 and idx_end >= idx_begin:
                new_b = curr_b[:idx_begin] + section_b.rstrip(b"\n") + curr_b[idx_end + len(end_b):]
            else:
                work_b = curr_b
                if work_b and not work_b.endswith(b"\n"):
                    work_b += b"\n"
                if work_b and not (work_b.endswith(b"\n\n") or work_b.endswith(b"\r\n\r\n")):
                    work_b += b"\n"
                new_b = work_b + section_b
            dest.write_bytes(new_b)
        return True
    except Exception as e:
        print(f"오류: 공통 안내문 설치 실패: {e}", file=sys.stderr)
        return False


def _has_link_part(root: Path, rel: Path) -> bool:
    """경로가 링크 · 정션을 거치거나 루트 밖으로 풀리면 참 (Windows 정션 포함)."""
    cur = root
    isjunction = getattr(os.path, "isjunction", None)
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink() or (callable(isjunction) and isjunction(cur)):
            return True
    try:
        resolved = (root / rel).resolve()
        expected = root.resolve().joinpath(*rel.parts)
    except OSError:
        return True
    return os.path.normcase(str(resolved)) != os.path.normcase(str(expected))


def install_project_skills(target_path: Path, installed_paths: list[str] | None = None) -> bool:
    """대상 폴더에 이미 복사된 templates/skills/ 스냅샷을 .claude/skills · .agents/skills 에 설치한다."""
    src_dir = target_path / SKILL_SRC
    if _has_link_part(target_path, SKILL_SRC):
        print(f"오류: 스킬 원본 경로가 링크 또는 정션을 거칩니다: {src_dir}", file=sys.stderr)
        return False
    if not src_dir.exists():
        return True
    if not src_dir.is_dir():
        print(f"오류: 스킬 원본 경로가 일반 디렉터리가 아닙니다: {src_dir}", file=sys.stderr)
        return False
    try:
        entries = sorted(src_dir.rglob("*"))
        files: list[Path] = []
        for entry in entries:
            rel_full = entry.relative_to(target_path)
            if _has_link_part(target_path, rel_full):
                print(f"오류: 스킬 원본에 허용되지 않는 링크 경로가 있습니다: {entry}", file=sys.stderr)
                return False
            if entry.is_file():
                files.append(entry)
        for src_file in files:
            rel = src_file.relative_to(src_dir)
            data = src_file.read_bytes()
            for dest_root in SKILL_DESTS:
                dest_rel = dest_root / rel
                if _has_link_part(target_path, dest_rel):
                    print(f"오류: 스킬 설치 경로가 링크를 거칩니다: {target_path / dest_rel}", file=sys.stderr)
                    return False
                dest = target_path / dest_rel
                if dest.exists() and not dest.is_file():
                    print(f"오류: 스킬 설치 대상이 일반 파일이 아닙니다: {dest}", file=sys.stderr)
                    return False
                dest.parent.mkdir(parents=True, exist_ok=True)
                if _has_link_part(target_path, dest_rel):
                    print(f"오류: 스킬 설치 경로가 링크를 거칩니다: {dest}", file=sys.stderr)
                    return False
                dest.write_bytes(data)
                if installed_paths is not None:
                    installed_paths.append(dest_rel.as_posix())
        return True
    except Exception as e:
        print(f"오류: 프로젝트 스킬 설치 실패: {e}", file=sys.stderr)
        return False


def setup_git_repo(target_path: Path, upstream_arg: str | None) -> bool:
    init_proc = subprocess.run(
        ["git", "init", "-b", "main"], cwd=target_path, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if init_proc.returncode != 0:
        fallback = subprocess.run(
            ["git", "init"], cwd=target_path, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        if fallback.returncode != 0:
            print(f"오류: git init 실패: {fallback.stderr.strip()}", file=sys.stderr)
            return False
        co = subprocess.run(
            ["git", "checkout", "-b", "main"], cwd=target_path, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        if co.returncode != 0:
            print(f"오류: git checkout -b main 실패: {co.stderr.strip()}", file=sys.stderr)
            return False

    if upstream_arg:
        upstream_url = upstream_arg
    else:
        origin_proc = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=HARNESS_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        if origin_proc.returncode == 0 and origin_proc.stdout.strip():
            upstream_url = origin_proc.stdout.strip()
        else:
            upstream_url = str(HARNESS_ROOT.resolve())

    remote_proc = subprocess.run(
        ["git", "remote", "add", "upstream", upstream_url],
        cwd=target_path, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if remote_proc.returncode != 0:
        print(f"오류: git remote add upstream 실패: {remote_proc.stderr.strip()}", file=sys.stderr)
        return False
    return True


def main() -> int:
    _configure_stdio_replace()
    if not check_python_version():
        return 1

    ap = argparse.ArgumentParser(description="새 프로젝트 만들기")
    ap.add_argument("target", help="대상 폴더 경로")
    ap.add_argument("--package", required=True, help="프로젝트 패키지 이름 (^[a-z_][a-z0-9_]*$)")
    ap.add_argument("--upstream", help="상류 저장소 주소")
    ap.add_argument("--commit", action="store_true", help="생성 완료 후 첫 커밋")
    args = ap.parse_args()

    target_path = Path(args.target).resolve()

    # P1: 먼저 모두 검사
    errors = validate(target_path, args.package, commit=args.commit)
    if errors:
        for err in errors:
            print(f"오류: {err}", file=sys.stderr)
        return 1

    # P2: 대상 폴더 생성 및 복사
    target_created = False
    try:
        target_path.mkdir(parents=True, exist_ok=True)
        target_created = True

        # HEAD 커밋 해시 구하기 (B9: rev-parse 실패 검사)
        head_proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=HARNESS_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        if head_proc.returncode != 0:
            print(f"오류: git rev-parse HEAD 실패: {head_proc.stderr.strip()}", file=sys.stderr)
            print("대상 폴더가 일부만 만들어졌다. 지우고 다시 실행", file=sys.stderr)
            return 1
        head_full = head_proc.stdout.strip()
        harness_ref = head_full[:10]

        # P2: HEAD 커밋 내용 복사 (B8, B9)
        if not copy_head_files(target_path):
            print("대상 폴더가 일부만 만들어졌다. 지우고 다시 실행", file=sys.stderr)
            return 1

        # P3: 프로젝트 문서 틀 렌더링 (B8: 복사한 대상의 templates/project/ 읽기)
        if not render_project_templates(target_path, args.package, harness_ref):
            print("대상 폴더가 일부만 만들어졌다. 지우고 다시 실행", file=sys.stderr)
            return 1

        # P4: git init -b main 및 upstream 원격 설정
        if not setup_git_repo(target_path, args.upstream):
            print("대상 폴더가 일부만 만들어졌다. 지우고 다시 실행", file=sys.stderr)
            return 1

        # P5: harness/UPSTREAM 기록
        try:
            (target_path / "harness" / "UPSTREAM").write_text(head_full + "\n", encoding="utf-8", newline="\n")
        except Exception as e:
            print(f"오류: harness/UPSTREAM 쓰기 실패: {e}", file=sys.stderr)
            print("대상 폴더가 일부만 만들어졌다. 지우고 다시 실행", file=sys.stderr)
            return 1

        # P6: harness/init.py --package <이름> 실행
        init_env = {**os.environ, "HARNESS_LIVE_DISABLE": os.environ.get("HARNESS_LIVE_DISABLE", "1")}
        init_step = subprocess.run(
            [sys.executable, "harness/init.py", "--package", args.package],
            cwd=target_path,
            env=init_env,
        )
        if init_step.returncode != 0:
            print("오류: harness/init.py 실행 실패", file=sys.stderr)
            print("대상 폴더가 일부만 만들어졌다. 지우고 다시 실행", file=sys.stderr)
            return 1

        # P6.5: 프리셋 여부와 관계없이 공통 안내문(AGENTS.md · CLAUDE.md) 설치
        if not install_common_role_docs(target_path):
            print("대상 폴더가 일부만 만들어졌다. 지우고 다시 실행", file=sys.stderr)
            return 1

        # P7: 복사된 스냅샷의 프로젝트 스킬(templates/skills/)을 .claude/skills · .agents/skills 에 자동 설치
        installed_skills: list[str] = []
        if not install_project_skills(target_path, installed_skills):
            print("대상 폴더가 일부만 만들어졌다. 지우고 다시 실행", file=sys.stderr)
            return 1

        # P7.5: --commit 옵션
        if args.commit:
            # 작성자는 사용자 git 설정을 그대로 쓴다. 없으면 커밋이 실패하고 이유를 출력한다 (가짜 작성자를 만들지 않는다)
            add_proc = subprocess.run(
                ["git", "add", "-A"],
                cwd=target_path, capture_output=True, text=True, encoding="utf-8", errors="replace"
            )
            if add_proc.returncode != 0:
                print(f"오류: git add 실패: {add_proc.stderr.strip()}", file=sys.stderr)
                return 1
            commit_msg = f"init: project from agent-harness {head_full[:7]}"
            commit_proc = subprocess.run(
                ["git", "commit", "-m", commit_msg],
                cwd=target_path, capture_output=True, text=True, encoding="utf-8", errors="replace"
            )
            if commit_proc.returncode != 0:
                err = commit_proc.stderr.strip() or commit_proc.stdout.strip()
                print(f"오류: git commit 실패: {err}", file=sys.stderr)
                return 1
            if installed_skills:
                ls_proc = subprocess.run(
                    ["git", "ls-tree", "-r", "--name-only", "HEAD"],
                    cwd=target_path, capture_output=True, text=True, encoding="utf-8", errors="replace"
                )
                tracked = set(ls_proc.stdout.splitlines()) if ls_proc.returncode == 0 else set()
                missing_skills = sorted(set(installed_skills) - tracked)
                if missing_skills:
                    print(
                        "오류: 전역 Git 제외 설정(core.excludesFile) 등으로 프로젝트 스킬이 첫 커밋에서 빠졌습니다: "
                        + ", ".join(missing_skills),
                        file=sys.stderr,
                    )
                    print("제외 규칙을 확인한 뒤 `git add -f -- <경로>` 로 추가하거나 다시 실행하세요.", file=sys.stderr)
                    return 1

    except Exception as e:
        print(f"오류: {e}", file=sys.stderr)
        if target_created:
            print("대상 폴더가 일부만 만들어졌다. 지우고 다시 실행", file=sys.stderr)
        return 1

    # P8: 다음 단계 출력 (PowerShell 5.1 / bash 공용: 줄당 명령 1개)
    next_steps = [f'프로젝트 폴더로 이동: cd "{target_path}"']
    if not args.commit:
        next_steps.append(
            "생성된 파일을 확인하고 첫 커밋:\n"
            "     git add -A\n"
            '     git commit -m "init"'
        )
    next_steps.append(
        "어댑터 환경 설치 및 도구 상태 점검 (Python 기준, macOS/Linux는 python3 — 설치 끝에서 doctor.py 를 자동 실행한다):\n"
        "     python adapters/python/setup_env.py --dry-run\n"
        "     python adapters/python/setup_env.py"
    )
    next_steps.append("첫 일감: 명세와 config/slices.toml 의 한 칸을 커밋한 뒤 python harness/flow.py start --slice <일감>")
    next_steps.append(
        "(선택) Spec Kit 초기화 (비대화형):\n"
        "     specify init --here --force --non-interactive --integration <연동> --ignore-agent-tools\n"
        "     specify preset add --dev templates/sdd/preset --priority 1"
    )
    next_steps.append(
        "(선택) 프로젝트 원격(origin) 추가 및 푸시:\n"
        "     git remote add origin <주소>\n"
        "     git push -u origin main"
    )

    print("\n다음 단계:")
    for idx, step in enumerate(next_steps, 1):
        print(f"  {idx}. {step}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
