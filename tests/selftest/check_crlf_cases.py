"""줄바꿈(CRLF) 정리 — 해시 · 비교 경로별 사례 (WO-H191).

- harness/textio.py: LF 쓰기 · CRLF→LF 정규화(단독 CR 은 그대로) · 정규화 해시 · 엄격 UTF-8 읽기.
- upgrade: 하네스 문서 비교는 정규화 뒤, 역할 구간 갱신은 구간 밖 바이트(CRLF 포함) 보존,
  `--continue-from --dry-run` 은 아무것도 쓰지 않음.
- review_gate.same_as_commit · check_protected_paths.tests_digest 는 줄 끝만 다른 파일을 같게 본다.
역할 상태 쪽(정규화 해시 저장 · 역할 상태가 있으면 upgrade 레거시 구간 갱신 생략)은 check_role_refresh_cases.py.
합성 저장소에서만 돈다. 사용: python tests/selftest/check_crlf_cases.py
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PY = sys.executable
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "harness"))
BEGIN, END = b"<!-- harness:roles:begin -->", b"<!-- harness:roles:end -->"


def run(repo: Path, *a: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(a), cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(root).parts and "__pycache__" not in p.parts}


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), detail.replace("\n", " | ")[:240]))

    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.invalid"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.invalid")):
        os.environ.setdefault(k, v)
    base = Path(tempfile.mkdtemp(prefix="crlf-"))
    try:
        # X01 textio
        try:
            import textio
            p = base / "x01.txt"
            textio.write_text_lf(p, "a\nb\n")
            raw = p.read_bytes()
            bad_ok = False
            (base / "bad.txt").write_bytes(b"\xff\n")
            try:
                textio.read_lf_text(base / "bad.txt")
            except UnicodeDecodeError:
                bad_ok = True
            case("X01 textio: LF 쓰기 · CRLF 만 정규화 · 같은 해시 · 엄격 UTF-8",
                 raw == b"a\nb\n"
                 and textio.norm_eol(b"a\r\nb\rc") == b"a\nb\rc"
                 and textio.hash_lf(b"x\r\ny\n") == textio.hash_lf(b"x\ny\n") == hashlib.sha256(b"x\ny\n").hexdigest()
                 and bad_ok, repr(raw))
        except Exception as e:  # textio 없음 = Red
            case("X01 textio: LF 쓰기 · CRLF 만 정규화 · 같은 해시 · 엄격 UTF-8", False, repr(e))

        from check_project_cases import make_upstream, new_project
        up = make_upstream(base)
        proj = base / "proj"
        r = new_project(up, proj, "--package", "demo_app", "--upstream", str(up), "--commit")
        if r.returncode != 0:
            case("X00 준비: new_project", False, r.stdout + r.stderr)
            raise SystemExit
        # 프로젝트 CLAUDE.md 를 통째로 CRLF 로, 구간 밖 메모 추가. harness-sync 도 CRLF 로(내용은 상류와 같음)
        c = proj / "CLAUDE.md"
        cb = c.read_bytes().replace(b"\r\n", b"\n") + b"\n## memo\n- outside\n"
        c.write_bytes(cb.replace(b"\n", b"\r\n"))
        hz = proj / "docs" / "harness-sync.md"
        hz.write_bytes(hz.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        run(proj, "git", "add", "-A")
        run(proj, "git", "commit", "-qm", "crlf project")
        before_c = c.read_bytes()
        with (up / "templates/roles/common/CLAUDE.md").open("a", encoding="utf-8", newline="\n") as f:
            f.write("\n- X02 new template line\n")
        with (up / "docs/harness-sync.md").open("a", encoding="utf-8", newline="\n") as f:
            f.write("\n<!-- X07 upstream -->\n")
        run(up, "git", "add", "-A")
        run(up, "git", "commit", "-qm", "template and doc")
        target = run(up, "git", "rev-parse", "HEAD").stdout.strip()

        # X05 --continue-from --dry-run 은 아무것도 쓰지 않음
        run(proj, "git", "fetch", "-q", "upstream")
        snap0 = files(proj)
        pyc0 = {p for p in proj.rglob("*.pyc")}
        idx0 = run(proj, "git", "diff", "--cached", "--name-only").stdout
        d = run(proj, PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main", "--continue-from", target, "--dry-run")
        caches = sorted({p for p in proj.rglob("*.pyc")} - pyc0)
        case("X05 --continue-from --dry-run: 파일 · 인덱스 · UPSTREAM 그대로, 캐시 없음, 계획 출력",
             d.returncode == 0 and files(proj) == snap0 and not caches
             and run(proj, "git", "diff", "--cached", "--name-only").stdout == idx0 and "CLAUDE.md" in d.stdout,
             d.stdout + d.stderr + str(caches[:2]))

        u = run(proj, PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main")
        out = u.stdout + u.stderr
        after_c = c.read_bytes()
        i_b, i_a = before_c.index(BEGIN), after_c.index(BEGIN)
        case("X02 upgrade 역할 구간: 새 템플릿 반영 · 구간 밖 바이트(CRLF) 그대로",
             u.returncode == 0 and b"X02 new template line" in after_c
             and after_c[:i_a] == before_c[:i_b]
             and after_c[after_c.index(END):] == before_c[before_c.index(END):], out)
        case("X07 upgrade 하네스 문서: 줄 끝만 다른(CRLF) 미수정 문서도 상류로 갱신",
             b"X07 upstream" in hz.read_bytes() and not any("harness-sync" in l and "건너뜀" in l for l in out.splitlines()), out)
    except SystemExit:
        pass
    finally:
        shutil.rmtree(base, ignore_errors=True)

    for name, good, detail in rows:
        print(("PASS " if good else "FAIL ") + name + ("" if good else f"  — {detail}"))
    failed = sum(1 for _, g, _ in rows if not g)
    print(f"\n{len(rows) - failed}/{len(rows)} 통과")
    return 1 if failed or not rows else 0


if __name__ == "__main__":
    raise SystemExit(main())
