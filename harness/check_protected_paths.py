"""G0: 보호 경로 · 테스트 우회 패턴 검사.

에이전트의 자기 보고("테스트 안 건드렸음")를 믿지 않고 git diff 로 확인한다.

검사 1. 역할별 쓰기 권한 (config/roles.toml)
검사 2. 추가된 줄의 우회 패턴 (skip, pragma: no cover, 테스트 환경 감지 등)
검사 3. 테스트 잠금: 사람이 승인한 tests/ 의 해시가 그대로인지 (config/test_lock.json)

사용:
  python harness/check_protected_paths.py --base main --role implementer
  python harness/check_protected_paths.py --write-lock --wo <WO>  # 사람이 테스트를 승인한 직후에만
종료 코드: 0 통과, 1 위반, 2 사용법 오류
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib

try:
    from harness import textio
except ImportError:  # harness/ 를 sys.path 에 두고 실행할 때
    import textio
from pathlib import Path

from adapter_loader import load_adapter

ROOT = Path(__file__).resolve().parents[1]
from paths import LOCK, ROLES, is_case_insensitive_fs  # noqa: E402

# 추가된 줄에서 찾는 우회 패턴. (정규식, 이유) 또는 (정규식, 이유, 범위)
# 추가된 줄에서 찾는 우회 패턴. 패턴은 사실상 전부 언어 · 도구별이므로 어댑터가 제공한다(가이드 K6).
# Core 는 "추가된 줄에 패턴을 적용하는 장치"만 갖는다. 언어와 무관한 패턴이 생기면 CORE_PATTERNS 에 둔다
CORE_PATTERNS: list[tuple[str, ...]] = []
ADAPTER = load_adapter()
GAMING_PATTERNS: list[tuple[str, ...]] = CORE_PATTERNS + list(ADAPTER.GAMING_PATTERNS)
_IS_TEST_PATH_FN = getattr(ADAPTER, "is_test_path", None)
# C1: 우회 패턴을 적용할 소스 확장자는 어댑터가 정한다. 비어 있으면 모든 변경 파일에 적용한다
SOURCE_SUFFIXES: tuple[str, ...] = tuple(s.lower() for s in getattr(ADAPTER, "SOURCE_SUFFIXES", ()))
# C2: 잠금에서 뺄 도구 산출 폴더 (Core 공통 + 어댑터)
LOCK_EXCLUDE_PARTS = {".git", "node_modules"} | set(getattr(ADAPTER, "LOCK_EXCLUDE_PARTS", ()))


def _is_test_file(rel: str) -> bool:
    if not callable(_IS_TEST_PATH_FN):
        return False
    try:
        return bool(_IS_TEST_PATH_FN(rel))
    except Exception:
        return False


def _has_surrogates(s: str) -> bool:
    return any("\udc80" <= ch <= "\udcff" for ch in s)


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8", errors="surrogateescape"
    ).stdout


def changed_files(base: str) -> list[str]:
    # 작업 트리까지 포함: 커밋하지 않은 변경도 잡는다
    out = git("diff", "--name-only", "-z", "--no-renames", base)
    try:
        out_head = git("diff", "--name-only", "-z", "--no-renames", base, "HEAD")
    except subprocess.CalledProcessError:
        out_head = ""
    untracked = git("ls-files", "-z", "--others", "--exclude-standard")
    diff_files = [p for p in out.split("\0") if p]
    head_files = [p for p in out_head.split("\0") if p]
    untracked_files = [p for p in untracked.split("\0") if p]
    return sorted(set(diff_files) | set(head_files) | set(untracked_files))


def added_lines(base: str, path: str, tracked: set[str] | None = None) -> list[tuple[int, str]]:
    diff = git("diff", "--text", "--no-ext-diff", "--no-textconv", "-U0", base, "--", path)
    lines, lineno = [], 0
    for raw in diff.splitlines():
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)", raw)
        if m:
            lineno = int(m.group(1))
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            lines.append((lineno, raw[1:]))
            lineno += 1
    if not lines and (ROOT / path).is_file():
        if tracked is None:
            tracked = {p for p in git("ls-files", "-z").split("\0") if p}
        if path not in tracked:
            # 새 파일(untracked)은 diff 에 안 나오므로 전체를 추가된 줄로 본다
            text = (ROOT / path).read_text(encoding="utf-8", errors="replace")
            lines = list(enumerate(text.splitlines(), start=1))
    return lines


def match_any(path: str, globs: list[str], *, case_insensitive: bool | None = None) -> bool:
    ci = is_case_insensitive_fs(ROOT) if case_insensitive is None else case_insensitive
    p = path.replace("\\", "/")
    if ci:
        pl = p.lower()
        return any(fnmatch.fnmatchcase(pl, g.replace("\\", "/").lower()) for g in globs)
    return any(fnmatch.fnmatchcase(p, g.replace("\\", "/")) for g in globs)


def locked_globs() -> list[str]:
    """C2: 잠금 대상. gates.toml [harness] locked (기본 [\"tests/**\"]). 소스 옆에 테스트를 두는 언어는 glob 으로 지정한다"""
    from adapter_loader import harness_settings

    return list(harness_settings().get("locked", ["tests/**"]))


def _glob_base(glob: str) -> Path:
    """glob 의 고정 부분(첫 와일드카드 앞 폴더)만 훑는다. 저장소 전체(가상환경 · 링크)를 훑지 않기 위해서다."""
    parts = []
    for part in glob.split("/"):
        if any(ch in part for ch in "*?["):
            break
        parts.append(part)
    return ROOT.joinpath(*parts) if parts else ROOT


def tests_digest() -> dict[str, str]:
    globs = locked_globs()
    found: set[Path] = set()
    for glob in globs:
        base = _glob_base(glob)
        if not base.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in LOCK_EXCLUDE_PARTS]
            for name in filenames:
                p = Path(dirpath) / name
                if match_any(p.relative_to(ROOT).as_posix(), globs):
                    found.add(p)
    files = sorted(found)
    return {
        # 줄바꿈을 LF 로 맞춘 뒤 해시한다. 체크아웃 환경(CRLF/LF)이 달라도 같은 내용이면 같은 해시
        str(p.relative_to(ROOT)).replace("\\", "/"): textio.hash_lf(p.read_bytes())
        for p in files
    }


def _worktree_count() -> int:
    try:
        p = subprocess.run(
            ["git", "worktree", "list", "--porcelain"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return 0
    if p.returncode != 0:
        return 0
    count = 0
    in_block = False
    prunable = False
    for raw in p.stdout.splitlines():
        if not raw.strip():
            if in_block and not prunable:
                count += 1
            in_block = False
            prunable = False
            continue
        if raw.startswith("worktree "):
            if in_block and not prunable:
                count += 1
            in_block = True
            prunable = False
        elif in_block and (raw == "prunable" or raw.startswith("prunable ")):
            prunable = True
    if in_block and not prunable:
        count += 1
    return count


def _ledger_has_scoped_test_lock() -> bool:
    from events import read_events

    try:
        evs = read_events(skip_corrupt=True)
    except Exception:
        return False
    return any(
        isinstance(e, dict)
        and e.get("kind") == "test_lock"
        and isinstance(e.get("wo"), str)
        and bool(e["wo"].strip())
        for e in evs
    )


def main() -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser()
    ap.add_argument("--base")
    ap.add_argument("--role")
    ap.add_argument("--write-lock", action="store_true")
    ap.add_argument("--wo", default="", help="작업 지시서 ID (--write-lock 시 test_lock 이벤트에 기록)")
    args = ap.parse_args()

    if args.write_lock:
        from events import log_event, resolve_ledger_root

        _, is_shared_worktree = resolve_ledger_root(ROOT)
        wo = (args.wo or "").strip()
        if not wo:
            if is_shared_worktree or _worktree_count() >= 2:
                print(
                    "오류: 연결된 작업 트리 또는 복수 작업 트리(공용 원장)에서 --write-lock 을 실행하려면 --wo <작업 ID> 가 필요합니다 "
                    "(지운 작업 트리가 남아 있으면 `git worktree prune` 으로 정리하세요)",
                    file=sys.stderr,
                )
                return 2
            if _ledger_has_scoped_test_lock():
                print(
                    "오류: 원장에 wo 가 기록된 test_lock 이 이미 있어 --write-lock 에 --wo <작업 ID> 가 필요합니다",
                    file=sys.stderr,
                )
                return 2
        digest = tests_digest()
        if not digest:
            # 0개를 잠그면 뒤의 잠금 검사가 비교할 것 없이 통과한다 (공허한 참 방지)
            print(f"잠글 테스트 파일이 없다: {', '.join(locked_globs())}. 잠금을 쓰지 않았다")
            return 1
        if not wo:
            print(
                "경고: --write-lock 에 --wo <작업 ID> 를 지정하지 않았습니다 (작업 트리가 여럿이거나 원장에 일감 ID 가 있는 잠금이 있으면 필수)",
                file=sys.stderr,
            )
        LOCK.write_text(json.dumps(digest, indent=2, ensure_ascii=False), encoding="utf-8", newline="\n")
        print(f"테스트 잠금 갱신: {LOCK.relative_to(ROOT)} ({', '.join(locked_globs())})  (사람이 승인한 직후에만 실행할 것)")
        log_fields: dict[str, object] = {
            "files": len(json.loads(LOCK.read_text(encoding="utf-8"))),
            "lock_hash": textio.hash_lf(LOCK.read_bytes()),
        }
        if wo:
            log_fields["wo"] = wo
            wo_path = ROOT / "work_orders" / f"{wo}.md"
            if wo_path.is_file():
                log_fields["wo_hash"] = textio.hash_lf(wo_path.read_bytes())
        log_event("test_lock", **log_fields)
        return 0
    if not (args.base and args.role):
        ap.print_usage()
        return 2

    roles = tomllib.loads(ROLES.read_text(encoding="utf-8"))["roles"]
    if args.role not in roles:
        print(f"알 수 없는 역할: {args.role}")
        return 2
    role = roles[args.role]

    # WO-H197 r1 F06: 기준을 먼저 커밋으로 푼다. 옵션 모양 값(예: --base=--cached)은 git diff 를 다른 뜻으로 바꿔
    # 바뀐 파일 0 개 → 거짓 통과를 만든다. 풀린 전체 해시로만 diff 한다
    try:
        base_commit = git("rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}").strip()
    except subprocess.CalledProcessError:
        base_commit = ""
    if args.base.startswith("-") or not base_commit:
        print(f"기준 커밋을 찾을 수 없다: {args.base}", file=sys.stderr)
        return 2
    requested_base, args.base = args.base, base_commit

    violations: list[str] = []
    review: list[str] = []

    # 검사 1: 쓰기 권한
    files = changed_files(args.base)
    for f in files:
        if _has_surrogates(f):
            violations.append(f"[경로] 해석할 수 없는 파일 이름: {repr(f)}")
            continue
        if match_any(f, role.get("deny", [])):
            violations.append(f"[권한] {args.role} 는 {f} 를 바꿀 수 없다")
        elif not match_any(f, role.get("allow", [])):
            violations.append(f"[권한] {f} 는 {args.role} 의 허용 경로 밖이다")
        elif match_any(f, role.get("review_required", [])):
            review.append(f)

    # 검사 2: 우회 패턴 (모든 역할. 테스트 작성자의 skip 도 사람이 봐야 한다)
    tracked = {p for p in git("ls-files", "-z").split("\0") if p}
    for f in files:
        if _has_surrogates(f):
            continue
        if (SOURCE_SUFFIXES and not f.lower().endswith(SOURCE_SUFFIXES)) or not (ROOT / f).exists():
            continue
        is_test = _is_test_file(f)
        for lineno, text in added_lines(args.base, f, tracked):
            for entry in GAMING_PATTERNS:
                pattern, reason = entry[0], entry[1]
                scope = entry[2] if len(entry) >= 3 else None
                if scope == "non_test" and is_test:
                    continue
                if re.search(pattern, text):
                    violations.append(f"[우회] {f}:{lineno} {reason}: {text.strip()}")

    # 검사 3: 테스트 잠금 (테스트 작성자 또는 lock_exempt 지정 역할 외)
    exempt = False
    if "lock_exempt" in role:
        val = role["lock_exempt"]
        if not isinstance(val, bool):
            violations.append(f"[설정] roles.toml 의 {args.role}.lock_exempt 는 true 또는 false 여야 한다")
        else:
            exempt = val

    if args.role != "test_author" and not exempt:
        if not LOCK.exists():
            violations.append(f"[잠금] 잠금 파일이 없다 ({LOCK.relative_to(ROOT).as_posix()}). 사람이 테스트 승인 후 --write-lock 해야 한다")
        else:
            locked = json.loads(LOCK.read_text(encoding="utf-8"))
            if not locked:
                violations.append("[잠금] 잠금 파일이 비어 있다. 잠긴 테스트가 0개이면 잠금 검사는 아무것도 지키지 않는다")
            now = tests_digest()
            for path in sorted(set(locked) | set(now)):
                if locked.get(path) != now.get(path):
                    violations.append(f"[잠금] 승인 후 바뀐 테스트 파일: {path}")

    # WO-H197 (인계 C3): 바뀐 파일이 0 개면 검사 1 · 2 는 아무것도 보지 않았다 — 통과와 구분해 남긴다.
    # 검사 3(잠금)은 diff 와 무관하게 돌았으므로 판정(passed · 종료 코드)은 바꾸지 않는다
    lock_checked = args.role != "test_author" and not exempt
    empty_diff = not files
    if empty_diff:
        # r1 F07: 잠금 검사를 면제받는 역할이면 잠금도 하지 않았다
        did = "잠금 검사만 했다" if lock_checked else "잠금 검사도 역할 면제로 하지 않았다 — G0 는 아무것도 검사하지 않았다"
        print(f"G0: 빈 diff — 기준 {base_commit} 대비 바뀐 파일 0 개라 권한 · 우회 검사는 하지 않았다(N/A), {did}."
              " 기준이 맞는지 확인: git tag -l '*-base'", file=sys.stderr)

    report = {
        "gate": "G0",
        "role": args.role,
        "base": requested_base,
        "base_commit": base_commit,
        "changed_count": len(files),
        "empty_diff": empty_diff,
        "lock_checked": lock_checked,
        "changed_files": [repr(f) if _has_surrogates(f) else f for f in files],
        "violations": violations,
        "review_required": review,
        "passed": not violations,
    }
    text = json.dumps(report, indent=2, ensure_ascii=False)
    # C3: 결과를 파일로도 남긴다. 실행기는 출력 텍스트가 아니라 이 파일을 읽는다 (출력은 잘릴 수 있다)
    out = ROOT / "reports" / "g0_report.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
