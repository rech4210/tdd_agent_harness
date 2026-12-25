"""병렬 슬라이스 기준 커밋 재배치 도구 (HW-35).

현재 작업 브랜치의 구현 커밋들을 새 잠금 커밋(--onto) 위로 체리픽으로 옮기고,
새 이름의 주석 태그를 --onto 커밋에 발행한 뒤 mark.py base-tag 으로 원장에 기록한다.
충돌이 나면 원래 HEAD 로 원자적 롤백한다 (태그 · 원장 기록 없음).

종료 코드: 0 성공 · dry-run, 1 체리픽 충돌 · 실행 실패(롤백), 2 사전 검증 오류
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import re
import subprocess
import sys
from pathlib import Path

from events import (
    current_base_tag_record,
    default_base_tag,
    ledger_root,
    log_event_at,
    next_base_tag_name,
    read_events_at,
)
from paths import ROOT
try:
    from harness import textio
except ImportError:  # harness/ 를 sys.path 에 두고 실행할 때
    import textio

_WO_RE = re.compile(r"([A-Za-z][A-Za-z0-9]*-[A-Za-z]*\d+[a-z]?|(?:S\d+|\d{2,})-[a-z0-9-]+)")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _is_ignored_status_line(line: str) -> bool:
    if not line.strip():
        return True
    path = line[3:].strip() if len(line) > 3 else ""
    if " -> " in path:
        path = path.split(" -> ", 1)[1].strip()
    path = path.strip('"').replace("\\", "/")
    return path == "reports/events.jsonl" or path.startswith("reports/runs/")


def _resolve_commit(cwd: Path, rev: str) -> str | None:
    if not rev or rev.startswith("-"):
        return None
    p = _git(cwd, "rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}")
    sha = p.stdout.strip()
    if p.returncode != 0 or not sha:
        return None
    return sha


def _restore_raw_events(events_file: Path, saved_bytes: bytes | None) -> None:
    if saved_bytes is not None:
        events_file.parent.mkdir(parents=True, exist_ok=True)
        events_file.write_bytes(saved_bytes)
    else:
        events_file.unlink(missing_ok=True)


def _ensure_trailing_newline(path: Path) -> None:
    if not path.is_file():
        return
    raw = path.read_bytes()
    if raw and not raw.endswith(b"\n"):
        path.write_bytes(raw + b"\n")


def _extract_ts(line: str) -> str | None:
    try:
        obj = json.loads(line)
    except (ValueError, TypeError):
        return None
    if isinstance(obj, dict) and isinstance(obj.get("ts"), str):
        ts = obj["ts"].strip()
        return ts if ts else None
    return None


def _merge_missing_events_by_ts(events_file: Path, saved_bytes: bytes | None) -> None:
    if saved_bytes is None:
        return
    saved_lines = [ln for ln in saved_bytes.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    cur_lines = (
        [ln for ln in events_file.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        if events_file.is_file()
        else []
    )
    remaining = Counter(cur_lines)
    missing: list[tuple[int, str]] = []
    for idx, ln in enumerate(saved_lines):
        if remaining[ln] > 0:
            remaining[ln] -= 1
        else:
            missing.append((idx, ln))
    if not missing:
        _ensure_trailing_newline(events_file)
        return

    merged = list(cur_lines)
    for idx_in_saved, m_ln in missing:
        m_ts = _extract_ts(m_ln)
        if m_ts is not None:
            insert_at: int | None = None
            for i in range(len(merged) - 1, -1, -1):
                cur_ts = _extract_ts(merged[i])
                if cur_ts is not None and cur_ts <= m_ts:
                    insert_at = i + 1
                    break
            if insert_at is None:
                for j, ln in enumerate(merged):
                    cur_ts = _extract_ts(ln)
                    if cur_ts is not None and cur_ts > m_ts:
                        insert_at = j
                        break
            if insert_at is not None:
                merged.insert(insert_at, m_ln)
            else:
                merged.append(m_ln)
        else:
            prev_ln = saved_lines[idx_in_saved - 1] if idx_in_saved > 0 else None
            insert_at = None
            if prev_ln is not None:
                for i in range(len(merged) - 1, -1, -1):
                    if merged[i] == prev_ln:
                        insert_at = i + 1
                        break
            if insert_at is not None:
                merged.insert(insert_at, m_ln)
            else:
                merged.append(m_ln)

    events_file.parent.mkdir(parents=True, exist_ok=True)
    events_file.write_text("\n".join(merged) + "\n", encoding="utf-8", newline="\n")


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="슬라이스 구현 커밋을 새 잠금 커밋 위로 재배치")
    ap.add_argument("--wo", required=True, help="작업 지시서 ID")
    ap.add_argument("--onto", required=True, help="대상 잠금 커밋 리비전")
    ap.add_argument("--tag", default="", help="새 주석 기준 태그 이름 (기본: 다음 순번 태그)")
    ap.add_argument("--from-base", dest="from_base", default="", help="기존 기준 리비전 (기본: 현재 기준 태그)")
    ap.add_argument("--worktree", type=Path, default=None, help="대상 git 작업 트리 경로 (기본: 저장소 루트)")
    ap.add_argument("--dry-run", action="store_true", help="실제 변경 없이 계획만 출력")
    return ap.parse_args(argv)


def _check_git_identity(wt: Path) -> str | None:
    """체리픽 · 주석 태그 생성 전에 git 작성자 설정을 확인한다."""
    for var_name in ("GIT_COMMITTER_IDENT", "GIT_AUTHOR_IDENT"):
        # user.useConfigOnly=true 로 macOS/Linux/도메인 Windows 의 OS 자동 추측 작성자를 막는다.
        p = _git(wt, "-c", "user.useConfigOnly=true", "var", var_name)
        if p.returncode != 0 or not p.stdout.strip():
            return (
                "git 작성자 설정(user.name, user.email)이 없습니다. "
                '먼저 설정하세요: git config user.name "<이름>" ; git config user.email "<이메일>"'
            )
    return None


def main(argv: list[str] | None = None) -> int:
    textio.configure_stdio()

    args = _parse_args(argv)
    wo = args.wo.strip()
    if not wo or not _WO_RE.fullmatch(wo):
        print(
            f"오류: 작업 ID 또는 슬라이스 ID 형식이 아니다: {args.wo} (예: WO-02, WO-01b, JS-01, WO-AK01, WO-H11, S01-app-state)",
            file=sys.stderr,
        )
        return 2

    wt = (args.worktree if args.worktree is not None else ROOT).resolve()
    if not wt.is_dir():
        print(f"오류: 작업 트리 디렉터리가 없습니다: {wt}", file=sys.stderr)
        return 2

    p_repo = _git(wt, "rev-parse", "--is-inside-work-tree")
    if p_repo.returncode != 0:
        print(f"오류: git 저장소가 아닙니다: {wt}", file=sys.stderr)
        return 2

    p_top = _git(wt, "rev-parse", "--show-toplevel")
    if p_top.returncode != 0 or not p_top.stdout.strip():
        print(f"오류: git 작업 트리 루트를 확인할 수 없습니다: {wt}", file=sys.stderr)
        return 2
    wt = Path(p_top.stdout.strip()).resolve()

    p_status = _git(wt, "status", "--porcelain")
    if p_status.returncode != 0:
        print(f"오류: 작업 트리 상태를 확인할 수 없습니다: {p_status.stderr.strip()}", file=sys.stderr)
        return 2
    dirty = [ln for ln in p_status.stdout.splitlines() if not _is_ignored_status_line(ln)]
    if dirty:
        print("오류: 작업 트리가 깨끗하지 않습니다. 변경을 정리한 뒤 다시 실행하세요.", file=sys.stderr)
        return 2

    onto_sha = _resolve_commit(wt, args.onto.strip())
    if onto_sha is None:
        print(f"오류: --onto 커밋을 확인할 수 없습니다: {args.onto}", file=sys.stderr)
        return 2

    p_lock = _git(wt, "cat-file", "-e", f"{onto_sha}:config/test_lock.json")
    if p_lock.returncode != 0:
        print(f"오류: --onto({onto_sha[:7]}) 커밋에 config/test_lock.json 이 없습니다.", file=sys.stderr)
        return 2

    events = read_events_at(wt, skip_corrupt=True)
    pattern_base = default_base_tag(wo, wt)
    cur_rec = current_base_tag_record(events, wo)
    cur_tag = cur_rec["tag"].strip() if cur_rec is not None else pattern_base

    from_base_ref = args.from_base.strip() or cur_tag
    from_base_sha = _resolve_commit(wt, from_base_ref)
    if from_base_sha is None:
        print(f"오류: --from-base 커밋을 확인할 수 없습니다: {from_base_ref}", file=sys.stderr)
        return 2

    new_tag = args.tag.strip() or next_base_tag_name(cur_tag, pattern_base)
    if not new_tag or new_tag.startswith("-"):
        print(f"오류: 허용되지 않는 태그 이름입니다: {new_tag}", file=sys.stderr)
        return 2
    m_tag = re.fullmatch(rf"{re.escape(pattern_base)}-([1-9]\d*)", new_tag)
    if not (new_tag == pattern_base or (m_tag is not None and int(m_tag.group(1)) >= 2)):
        print(
            f"오류: --tag 이름({new_tag})은 기준 태그 패턴({pattern_base} 또는 {pattern_base}-<N>, N>=2)과 일치해야 합니다.",
            file=sys.stderr,
        )
        return 2
    if _git(wt, "check-ref-format", f"refs/tags/{new_tag}").returncode != 0:
        print(f"오류: 올바른 git 태그 이름이 아닙니다: {new_tag}", file=sys.stderr)
        return 2
    if _git(wt, "rev-parse", "-q", "--verify", f"refs/tags/{new_tag}").returncode == 0:
        print(f"오류: 태그가 이미 존재합니다 (기존 태그는 옮기지 않습니다): {new_tag}", file=sys.stderr)
        return 2

    p_anc = _git(wt, "merge-base", "--is-ancestor", from_base_sha, "HEAD")
    if p_anc.returncode != 0:
        print(
            f"오류: --from-base({from_base_ref}, {from_base_sha[:7]}) 가 현재 HEAD 의 조상이 아닙니다.",
            file=sys.stderr,
        )
        return 2

    p_list = _git(wt, "rev-list", "--reverse", "--no-merges", f"{from_base_sha}..HEAD")
    if p_list.returncode != 0:
        print(f"오류: 커밋 목록을 수집할 수 없습니다: {p_list.stderr.strip()}", file=sys.stderr)
        return 2
    commits = [c.strip() for c in p_list.stdout.splitlines() if c.strip()]

    id_err = _check_git_identity(wt)
    if args.dry_run:
        if id_err is not None:
            print(f"경고: {id_err}", file=sys.stderr)
        print(f"from_base: {from_base_ref} ({from_base_sha[:7]})")
        print(f"onto: {onto_sha[:7]}")
        print(f"tag: {new_tag}")
        print(f"commits: {len(commits)}")
        for c in commits:
            print(f"  {c}")
        return 0

    if id_err is not None:
        print(f"오류: {id_err}", file=sys.stderr)
        return 2

    p_orig = _git(wt, "rev-parse", "HEAD")
    if p_orig.returncode != 0 or not p_orig.stdout.strip():
        print("오류: 현재 HEAD 를 확인할 수 없습니다.", file=sys.stderr)
        return 2
    orig_head = p_orig.stdout.strip()

    events_file = wt / "reports" / "events.jsonl"
    saved_events_bytes = events_file.read_bytes() if events_file.is_file() else None

    p_reset = _git(wt, "reset", "--hard", onto_sha)
    if p_reset.returncode != 0:
        _restore_raw_events(events_file, saved_events_bytes)
        print(f"오류: --onto 로 이동 실패: {p_reset.stderr.strip()}", file=sys.stderr)
        return 1

    for c in commits:
        p_cp = _git(wt, "cherry-pick", c)
        if p_cp.returncode != 0:
            _git(wt, "cherry-pick", "--abort")
            _git(wt, "reset", "--hard", orig_head)
            _restore_raw_events(events_file, saved_events_bytes)
            detail = (p_cp.stderr or p_cp.stdout).strip()
            print(f"오류: 체리픽 충돌 ({c[:7]}) — 원래 HEAD({orig_head[:7]})로 롤백했습니다. {detail}", file=sys.stderr)
            return 1

    p_tag = _git(wt, "tag", "-a", new_tag, onto_sha, "-m", f"{wo} 기준 재발급 (onto {onto_sha[:7]})")
    if p_tag.returncode != 0:
        _git(wt, "reset", "--hard", orig_head)
        _restore_raw_events(events_file, saved_events_bytes)
        print(f"오류: 태그 생성 실패 ({new_tag}) — 원래 HEAD({orig_head[:7]})로 롤백했습니다: {p_tag.stderr.strip()}", file=sys.stderr)
        return 1

    try:
        _merge_missing_events_by_ts(events_file, saved_events_bytes)
        _ensure_trailing_newline(events_file)
        ledger_events_file = ledger_root(wt).resolve() / "reports" / "events.jsonl"
        if ledger_events_file.resolve() != events_file.resolve():
            _ensure_trailing_newline(ledger_events_file)
    except Exception as exc:
        _git(wt, "tag", "-d", new_tag)
        _git(wt, "reset", "--hard", orig_head)
        _restore_raw_events(events_file, saved_events_bytes)
        print(f"오류: events.jsonl 병합 실패 — 태그({new_tag}) 삭제 및 원래 HEAD({orig_head[:7]})로 롤백했습니다: {exc}", file=sys.stderr)
        return 1

    mark_py = wt / "harness" / "mark.py"
    if mark_py.is_file():
        try:
            p_mark = subprocess.run(
                [sys.executable, str(mark_py), "base-tag", "--wo", wo, "--tag", new_tag],
                cwd=wt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            _git(wt, "tag", "-d", new_tag)
            _git(wt, "reset", "--hard", orig_head)
            _restore_raw_events(events_file, saved_events_bytes)
            print(f"오류: mark.py base-tag 실행 실패 — 태그({new_tag}) 삭제 및 원래 HEAD({orig_head[:7]})로 롤백했습니다: {exc}", file=sys.stderr)
            return 1
        if p_mark.returncode != 0:
            _git(wt, "tag", "-d", new_tag)
            _git(wt, "reset", "--hard", orig_head)
            _restore_raw_events(events_file, saved_events_bytes)
            detail = (p_mark.stderr or p_mark.stdout).strip()
            print(f"오류: mark.py base-tag 기록 실패 — 태그({new_tag}) 삭제 및 원래 HEAD({orig_head[:7]})로 롤백했습니다: {detail}", file=sys.stderr)
            return 1
    else:
        try:
            log_event_at(wt, "base_tag", wo=wo, tag=new_tag, sha=onto_sha)
        except Exception as exc:
            _git(wt, "tag", "-d", new_tag)
            _git(wt, "reset", "--hard", orig_head)
            _restore_raw_events(events_file, saved_events_bytes)
            print(f"오류: base_tag 원장 기록 실패 — 태그({new_tag}) 삭제 및 원래 HEAD({orig_head[:7]})로 롤백했습니다: {exc}", file=sys.stderr)
            return 1

    new_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
    print(f"재배치 완료: tag={new_tag} onto={onto_sha[:7]} commits={len(commits)} head={new_head[:7]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
