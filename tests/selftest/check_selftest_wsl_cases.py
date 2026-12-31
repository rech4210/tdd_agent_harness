"""하네스 자기 검사: selftest WSL 실행 경로 (WS2, PLAN v1.55 · v1.64).

계약: scripts/selftest_wsl.py 머리말 (비공개 도구 — 공개본에는 없으므로 SKIP).
사례: W01 ~ W07. WSL 은 띄우지 않는다(순수 함수 · 임시 git 저장소 · WSL 찾기를 바꿔 끼움). OS 무관 — WSL selftest 안에서도 돈다.
실제 WSL 전체 실행은 수용 증거로 WO 에 남긴다(HD-99).
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MOD = ROOT / "scripts" / "selftest_wsl.py"


def load():
    for p in (ROOT / "scripts", ROOT / "harness", ROOT / "tests"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    spec = importlib.util.spec_from_file_location("selftest_wsl_t", MOD)
    m = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(m)  # type: ignore[union-attr]
    return m


def g(r: Path, *a: str) -> None:
    subprocess.run(["git", *a], cwd=r, check=True, capture_output=True)


def main() -> int:
    if not MOD.is_file():
        print("SKIP: selftest_wsl.py 없음 (공개본)")
        return 0
    m = load()
    passed = total = 0

    def case(name, cond, detail=""):
        nonlocal passed, total
        total += 1
        passed += bool(cond)
        print(f"[{'OK' if cond else 'FAIL'}] {name}" + ("" if cond else f"\n    {str(detail)[-600:]}"))

    try:
        m.to_wsl_path("relative/x")
        rel_rejected = False
    except ValueError:
        rel_rejected = True
    case("W01 경로 변환: C:\\a b\\c → /mnt/c/a b/c, 드라이브 없는 경로 거부",
         m.to_wsl_path(r"C:\work\a b\c.txt") == "/mnt/c/work/a b/c.txt"  # 사용자 폴더 경로는 공개본 누출 검사(E15)에 걸림
         and m.to_wsl_path("D:/x") == "/mnt/d/x" and rel_rejected)

    base = Path(tempfile.mkdtemp(prefix="selftest_wsl_"))
    try:
        r = base / "agent-harness-lane-zz8"
        r.mkdir()
        g(r, "init", "-q")
        g(r, "config", "user.name", "t")
        g(r, "config", "user.email", "t@t")
        g(r, "config", "core.autocrlf", "false")
        (r / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        for f in ("keep.txt", "edit.txt", "gone.txt", "run.sh"):
            (r / f).write_text(f + "\n", encoding="utf-8")
        g(r, "add", ".")
        g(r, "update-index", "--chmod=+x", "run.sh")
        g(r, "commit", "-q", "-m", "c")
        (r / "edit.txt").write_bytes(b"changed\n")  # 바이트로 — Windows write_text 는 CRLF 로 바꾼다
        (r / "run.sh").write_text("changed sh\n", encoding="utf-8")
        (r / "gone.txt").unlink()
        (r / "new.txt").write_text("new\n", encoding="utf-8")
        (r / "ignored.txt").write_text("x\n", encoding="utf-8")
        changed, gone, modes = m.overlay_lists(r)
        case("W02 덮어쓸 파일 = 수정 + 추적 안 된 비무시, 지운 파일 따로, 무시 파일 제외",
             changed == ["edit.txt", "new.txt", "run.sh"] and gone == ["gone.txt"], [changed, gone])

        tar = base / "o.tar"
        m.build_tar(r, changed, modes, tar)
        with tarfile.open(tar) as tf:
            got = {ti.name: (ti.mode, tf.extractfile(ti).read()) for ti in tf.getmembers()}  # type: ignore[union-attr]
        case("W03 tar: 인덱스 100755 → 0755, 그 밖 0644, 작업 사본 내용",
             got.get("run.sh", (0,))[0] == 0o755 and got.get("new.txt", (0,))[0] == 0o644
             and got.get("edit.txt", (0, b""))[1] == b"changed\n", got)

        kw = dict(lane="zz8", head="a" * 40, bundle="/mnt/c/t/b", overlay="/mnt/c/t/o.tar", deleted="/mnt/c/t/d",
                  exclude="/mnt/c/t/e", win_logs="/mnt/c/logs-wsl", runner_args=["--only", "x y"], keep=False)
        s = m.remote_script(branch="lane-zz8/h1-k", **kw)
        sd = m.remote_script(branch=None, **{**kw, "keep": True})
        path_lines = [ln for ln in s.splitlines() if ln.startswith("export PATH=")]
        case("W04 원격 스크립트: PATH 격리(/mnt 없음) · exec 래퍼(심볼릭 링크 없음) · 로컬 무시 규칙 복사 · 인자 인용",
             path_lines and all("/mnt" not in ln and "$PATH" not in ln for ln in path_lines)
             and "exec \"%s\"" in s and "ln -s" not in s and '"$R/.git/info/exclude"' in s
             and "'x y'" in s and "--log-dir \"$W/logs\"" in s, s)
        case("W05 브랜치면 같은 브랜치로, detached 면 HEAD 로 · --keep 이면 복제본 남김",
             "refs/heads/lane-zz8/h1-k:refs/heads/lane-zz8/h1-k" in s and "checkout -q lane-zz8/h1-k" in s
             and f"checkout -q --detach {'a' * 40}" in sd and 'rm -rf "$R"' in s and 'rm -rf "$R"' not in sd,
             sd)
        case("W06 시간 줄 읽기", m.parse_times("x\nWSL_TIMES prep=1.50 run=100.25 collect=0.10\n")
             == {"prep": 1.5, "run": 100.25, "collect": 0.1})

        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc_bad = m.main(["--root", str(r), "--", "--log-dir", "x"])
            m.find_wsl = lambda: None
            rc_none = m.main(["--root", str(r)])
        case("W07 러너 인자에 --log-dir → 2, WSL 없음 → 실행 없이 안내 · 3",
             rc_bad == 2 and rc_none == 3 and "WSL 이 없어" in out.getvalue(), [rc_bad, rc_none, out.getvalue()])
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print(f"\n결과: {passed}/{total} 통과")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
