"""하네스 자기 검사: 문서 점검 (WO-H41, WO-H190 축소).

계약: scripts/check_docs_fresh.py 머리말 — 남은 점검은 C2 링크 · C6 공개 금지 단어 · C7 WO 번호뿐.
(C1 · C3 · C4 · C5 · C8 · C9 는 HD-120 으로 폐지)

사용: python tests/selftest/check_docs_fresh_cases.py
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
TOOL = ROOT / "scripts" / "check_docs_fresh.py"

RULES = """[scope]

"""
EXPORT = """[export]
include = ["harness/**", "docs/**", "tests/**"]

[scan]
deny_words = ["secretname", "zzforbid"]
"""


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def fixture(base: Path, name: str) -> Path:
    r = base / name
    write(r, "dev/DECISIONS.md", "# 원장\n\n| HD-01 | 첫 결정 |\n\n### HD-02 (둘째)\n\n### HD-03 (셋째)\n")
    write(r, "dev/doc-rules.toml", RULES)
    write(r, "public/export.toml", EXPORT)
    write(r, "HARNESS_STATUS.md", "# 현황\n\n> WO-H01 수용. [판정](dev/review/JUDGE-wo-h01.md)\n> WO-H02 진행.\n")
    write(r, "dev/WO-H01.md", "# WO-H01\n")
    write(r, "dev/WO-H02.md", "# WO-H02\n")
    write(r, "dev/review/JUDGE-wo-h01.md", "# 판정 (옛 보류 문구는 이력이라 괜찮다)\n")
    write(r, "docs/a.md", "# A\n\n[B](b.md#절) · [밖](https://example.com) · [위](#a) · HD-03 참고\n")
    write(r, "docs/b.md", "# B\n\n```\n[코드 안](없음.md)\n```\n")
    write(r, "templates/roles/lead/CLAUDE.md", "## 안내\n- 필수 단계\n")
    write(r, "harness/core.py", "VALUE = 1\n")
    write(r, "dev/note.md", "zzforbid 는 비공개 경로라 괜찮다\n")
    write(r, "dev/START-HERE.md", "# 시작\n\n[PLAN-current.md](PLAN-current.md)\n")
    write(r, "dev/PLAN-current.md", "# 현행 계획\n")
    subprocess.run(["git", "init", "-q"], cwd=r, capture_output=True)
    return r


def run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([PY, str(TOOL), "--root", str(root)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def rows(out: str, check: str, result: str) -> list[str]:
    return [l for l in out.splitlines() if l.startswith(f"| {check}") and f"| {result} |" in l]


def digest(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and ".git" not in p.parts}


def git_cmd(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = [
        "git",
        "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.invalid",
        *args,
    ]
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def main() -> int:
    is_dev_repo = (ROOT / "public" / "export.toml").is_file() and (ROOT / "scripts" / "export_public.py").is_file()
    if not TOOL.exists() and not is_dev_repo:
        print("알림: 비공개 도구가 없는 공개본이라 건너뜁니다.")
        return 0
    has = TOOL.exists()
    out_rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        out_rows.append((name, bool(good), detail.replace("\n", " | ")[:220]))

    base = Path(tempfile.mkdtemp(prefix="docs-fresh-"))
    try:
        r0 = fixture(base, "d01")
        before = digest(r0)
        p = run(r0) if has else None
        o = p.stdout if p else ""
        case("D01 깨끗한 저장소 → 종료 0, FAIL 없음, C2 · C6 · C7 마다 행, 판정 줄",
             has and p.returncode == 0 and not any(rows(o, f"C{i}", "FAIL") for i in (2, 6, 7))
             and all(any(l.startswith(f"| C{i}") for l in o.splitlines()) for i in (2, 6, 7)) and "판정:" in o and not any(l.startswith(("| C1 ", "| C3", "| C4", "| C5", "| C8", "| C9")) for l in o.splitlines()),
             (o + (p.stderr if p else ""))[-300:])
        case("D08 읽기 전용 (파일 그대로)", has and digest(r0) == before)

        r = fixture(base, "d03")
        write(r, "docs/a.md", "[없는 곳](missing.md) · [있는 곳](b.md)\n")
        p = run(r) if has else None
        f = rows(p.stdout, "C2", "FAIL") if p else []
        case("D03 C2: 없는 대상 링크 → FAIL(경로 · 대상), 코드 블록 · 외부 · # 링크는 무시",
             has and len(f) == 1 and "docs/a.md" in f[0] and "missing.md" in f[0], str(f)[:220])

        r = fixture(base, "d07")
        write(r, "harness/leak.py", "# ZZForbid 이름이 새어 나감\n")
        write(r, "tests/selftest/check_export_cases.py", "WORDS = ['secretname']\n")
        p = run(r) if has else None
        f = rows(p.stdout, "C6", "FAIL") if p else []
        case("D07 C6: 공개 경로의 금지 단어(대소문자 무시) → FAIL, 비공개 경로 · 제외 파일은 무시",
             has and len(f) == 1 and "harness/leak.py" in f[0], str(f)[:220])

        # WO-H41 실제 저장소 첫 실행에서 나온 오탐 3종 (리드 보정)
        r = fixture(base, "d12")
        write(r, "dev/archive/copy.md", "[바깥 저장소 경로](../../other/x.md)\n")
        with (r / "dev" / "doc-rules.toml").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write("")
        rules = (r / "dev" / "doc-rules.toml").read_text(encoding="utf-8").replace(
            "[scope]\n", '[scope]\nlink_exclude = ["dev/archive/**"]\n', 1)
        write(r, "dev/doc-rules.toml", rules)
        p = run(r) if has else None
        case("D12 C2: [scope] link_exclude 경로의 링크는 보지 않는다",
             has and not rows(p.stdout, "C2", "FAIL"), p.stdout[-200:] if p else "")
        r = fixture(base, "w01")
        p = run(r) if has else None
        c7_pass = rows(p.stdout, "C7", "PASS") if p else []
        c7_fail = rows(p.stdout, "C7", "FAIL") if p else []
        c1_6_ok = (not any(rows(p.stdout, f"C{i}", "FAIL") for i in (2, 6)) and
                   all(any(l.startswith(f"| C{i}") for l in p.stdout.splitlines()) for i in (2, 6))) if p else False
        case("W01 git 저장소, 커밋 없음 → C7 PASS 1개, C2 · C6 불변, 종료 0",
             has and p.returncode == 0 and len(c7_pass) == 1 and not c7_fail and c1_6_ok,
             p.stdout[-200:] if p else "")

        r = fixture(base, "w02")
        git_cmd(r, "checkout", "-B", "main")
        write(r, "dev/WO-H01.md", "# WO-H01 — 가\n")
        git_cmd(r, "add", "-A")
        git_cmd(r, "commit", "-qm", "main commit")
        git_cmd(r, "checkout", "--orphan", "b")
        git_cmd(r, "rm", "-rf", ".")
        (r / "dev").mkdir(parents=True, exist_ok=True)
        write(r, "dev/WO-H01.md", "# WO-H01 — 나\n")
        git_cmd(r, "add", "dev/WO-H01.md")
        git_cmd(r, "commit", "-qm", "b commit")
        git_cmd(r, "checkout", "main")
        p = run(r) if has else None
        c7_fail = rows(p.stdout, "C7", "FAIL") if p else []
        case("W02 main과 다른 커밋·다른 제목의 브랜치 b → C7 FAIL 1행 (WO-H01, b, 두 제목), 종료 1",
             has and p.returncode == 1 and len(c7_fail) == 1
             and "WO-H01" in c7_fail[0] and "b" in c7_fail[0]
             and ("WO-H01 — 가" in c7_fail[0]) and ("WO-H01 — 나" in c7_fail[0]),
             str(c7_fail)[:220])

        r = fixture(base, "w03")
        git_cmd(r, "checkout", "-B", "main")
        write(r, "dev/WO-H01.md", "# WO-H01 — 가\n")
        git_cmd(r, "add", "-A")
        git_cmd(r, "commit", "-qm", "main commit")
        git_cmd(r, "checkout", "--orphan", "b")
        git_cmd(r, "rm", "-rf", ".")
        (r / "dev").mkdir(parents=True, exist_ok=True)
        write(r, "dev/WO-H01.md", "# WO-H01 — 가\n")
        git_cmd(r, "add", "dev/WO-H01.md")
        git_cmd(r, "commit", "-qm", "b commit")
        git_cmd(r, "checkout", "main")
        p = run(r) if has else None
        c7_pass = rows(p.stdout, "C7", "PASS") if p else []
        case("W03 정체만 다르고 제목 같음(cherry-pick) → C7 PASS, 종료 0",
             has and p.returncode == 0 and len(c7_pass) == 1 and not rows(p.stdout, "C7", "FAIL"),
             p.stdout[-200:] if p else "")

        r = fixture(base, "w05")
        git_cmd(r, "checkout", "-B", "main")
        write(r, "dev/WO-H01.md", "# WO-H01 — 가\n")
        git_cmd(r, "add", "-A")
        git_cmd(r, "commit", "-qm", "main commit")
        git_cmd(r, "checkout", "--orphan", "temp_x")
        git_cmd(r, "rm", "-rf", ".")
        (r / "dev").mkdir(parents=True, exist_ok=True)
        write(r, "dev/WO-H01.md", "# WO-H01 — 딴\n")
        git_cmd(r, "add", "dev/WO-H01.md")
        git_cmd(r, "commit", "-qm", "commit x")
        commit_x = git_cmd(r, "rev-parse", "HEAD").stdout.strip()
        git_cmd(r, "checkout", "main")
        git_cmd(r, "branch", "-D", "temp_x")
        git_cmd(r, "update-ref", "refs/remotes/origin/x", commit_x)
        p = run(r) if has else None
        c7_fail = rows(p.stdout, "C7", "FAIL") if p else []
        case("W05 원격 추적 ref(origin/x)만 겹침 → C7 FAIL, 내용에 origin/x",
             has and p.returncode == 1 and len(c7_fail) == 1 and "origin/x" in c7_fail[0],
             str(c7_fail)[:220])

        r = fixture(base, "w04")
        git_cmd(r, "checkout", "-B", "main")
        write(r, "dev/WO-H01.md", "# WO-H01 — 가\n")
        git_cmd(r, "add", "-A")
        git_cmd(r, "commit", "-qm", "main commit")
        git_cmd(r, "checkout", "-b", "b", "main")
        write(r, "dev/WO-H01.md", "# WO-H01 — 가(개정)\n")
        git_cmd(r, "add", "dev/WO-H01.md")
        git_cmd(r, "commit", "-qm", "revise title on b")
        git_cmd(r, "checkout", "main")
        p = run(r) if has else None
        c7_pass = rows(p.stdout, "C7", "PASS") if p else []
        case("W04 정체 같고 제목만 개정 → C7 PASS (정체 같음), 종료 0",
             has and p.returncode == 0 and len(c7_pass) == 1 and not rows(p.stdout, "C7", "FAIL"),
             p.stdout[-200:] if p else "")

        r = fixture(base, "w07")
        (r / "dev" / "WO-H02.md").unlink(missing_ok=True)
        git_cmd(r, "checkout", "-B", "main")
        git_cmd(r, "add", "-A")
        git_cmd(r, "commit", "-qm", "main initial without H02")
        git_cmd(r, "checkout", "-b", "b", "main")
        write(r, "dev/WO-H02.md", "# WO-H02 — 딴\n")
        git_cmd(r, "add", "dev/WO-H02.md")
        git_cmd(r, "commit", "-qm", "b commit H02")
        git_cmd(r, "checkout", "main")
        write(r, "dev/WO-H02.md", "# WO-H02 — 새\n")
        p = run(r) if has else None
        c7_fail = rows(p.stdout, "C7", "FAIL") if p else []
        case("W07 작업 트리 미커밋 새 WO 와 브랜치 b 의 다른 제목 → C7 FAIL",
             has and p.returncode == 1 and len(c7_fail) == 1 and "WO-H02" in c7_fail[0],
             str(c7_fail)[:220])

        r = fixture(base, "w08")
        shutil.rmtree(r / ".git", ignore_errors=True)
        p = run(r) if has else None
        c7_warn = rows(p.stdout, "C7", "WARN") if p else []
        c7_fail = rows(p.stdout, "C7", "FAIL") if p else []
        case("W08 git 저장소가 아닌 root → C7 WARN 1행 'git 조회 불가', 종료 0",
             has and p.returncode == 0 and len(c7_warn) == 1 and "git 조회 불가" in c7_warn[0] and not c7_fail,
             (p.stdout + p.stderr)[-200:] if p else "")

        r = fixture(base, "w10")
        git_cmd(r, "checkout", "-B", "main")
        git_cmd(r, "add", "-A")
        git_cmd(r, "commit", "-qm", "main commit w10")
        before_files = digest(r)
        before_refs = git_cmd(r, "for-each-ref").stdout
        p = run(r) if has else None
        after_files = digest(r)
        after_refs = git_cmd(r, "for-each-ref").stdout
        c7_pass = rows(p.stdout, "C7", "PASS") if p else []
        case("W10 실행 전후 작업 트리와 .git ref 불변 (읽기 전용)",
             has and len(c7_pass) == 1 and before_files == after_files and before_refs == after_refs,
             p.stdout[-200:] if p else "")

        # D13: 구형 검토 경로는 호환 상수 한 줄만 예외다. 다른 금지어도 계속 검사한다.
        sys.path.insert(0, str(ROOT / "harness"))
        from events import LEGACY_REVIEW_ROUTE as legacy

        r = fixture(base, "d13")
        line = f'LEGACY_REVIEW_ROUTE = "{legacy}"'
        config = EXPORT.replace('"zzforbid"]', f'"zzforbid", "{legacy}"]')
        write(r, "public/export.toml", config)

        def scan(contents: str) -> int | None:
            write(r, "harness/events.py", contents + "\n")
            return run(r).returncode if has else None

        allowed = scan(line)
        # 두 줄이 같을 때 사용자가 지워야 하는 쪽은 두 번째 줄이다.
        write(r, "harness/events.py", f"{line}\n{line}\n")
        duplicate = run(r) if has else None
        rejected = {
            "comment": scan(f"{line} # note"),
            "space": scan(line + " "),
            "case": scan(line.upper()),
            "other line": scan(f"{line}\n# zzforbid"),
        }
        write(r, "docs/extra.md", line + "\n")
        rejected["other file"] = scan(line)
        case("D13 C6 호환 상수 한 줄만 허용하고 중복·변형·다른 파일의 구형 경로를 잡는다",
             allowed == 0 and all(rc == 1 for rc in rejected.values())
             and duplicate is not None and duplicate.returncode == 1 and "harness/events.py:2" in duplicate.stdout,
             f"allowed={allowed}, rejected={rejected}, duplicate={duplicate.stdout if duplicate else None}")
        write(r, "docs/extra.md", "")
        write(r, "public/export.toml", config.replace('"zzforbid"', '"zzforbid", "legacy_review_route"'))
        other = scan(line)
        case("D13b 호환 상수 줄에서 다른 금지어는 계속 검사", other == 1, f"rc={other}")

        # D14: 실행 명령이 없는 harness/*.py · adapters/**/*.py · board/*.py 를 가리키지 않는지 상시 검사
        scan_dirs = ("templates", "docs", "public", "skills", "harness", "adapters", "board")
        cmd_re = re.compile(
            r"(?:python3?|py\s+-3(?:\.\d+)?)\s+(?:-\S+\s+)*((?:harness|board)/[A-Za-z0-9_/-]+\.py|adapters/[A-Za-z0-9_/-]+\.py)\b"
        )
        exempt_files = {"harness/run_gates.py", "public/CHANGELOG.md"}
        hist_re = re.compile(r"(?:제거|옛\s*절차|legacy|retired|historical|호환)", re.IGNORECASE)
        dead_hits: list[str] = []
        for d in scan_dirs:
            dp = ROOT / d
            if not dp.is_dir():
                continue
            for fp in sorted(dp.rglob("*")):
                if not fp.is_file() or fp.suffix not in {".py", ".md", ".yml", ".yaml", ".toml"}:
                    continue
                rel = fp.relative_to(ROOT).as_posix()
                if rel in exempt_files:
                    continue
                try:
                    txt = fp.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                for lineno, line in enumerate(txt.splitlines(), 1):
                    if hist_re.search(line):
                        continue
                    for m in cmd_re.finditer(line):
                        target = m.group(1)
                        if not (ROOT / target).is_file():
                            dead_hits.append(f"{rel}:{lineno}: {target}")
        case("D14 문서 · 템플릿 · 스크립트의 실행 명령이 존재하지 않는 harness/adapters/board 스크립트를 가리키지 않는다",
             not dead_hits, "; ".join(dead_hits[:10]))

        t0 = time.perf_counter()
    finally:
        shutil.rmtree(base, ignore_errors=True)

    all_good = True
    for name, good, detail in out_rows:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}  — {detail}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
