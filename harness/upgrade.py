"""하네스 업그레이드 (소유권 규칙, 가이드 §11 V7, WO-H40, WO-H42).

클론해서 쓰는 방식에서는 하네스 개선을 받을 때 **하네스 소유 경로만** 상류(upstream)에서 가져와야
프로젝트 코드 · 설정과 섞이지 않는다. 이 스크립트는 그 경로만 바꾸고 커밋은 하지 않는다(사람이 확인 후 커밋, H10).

하네스 소유: harness/ · adapters/ · templates/
하네스 소유 문서: 상류 docs/ (프로젝트가 고치지 않은 것만 갱신, 고친 것은 건너뜀)
역할 구간: 루트 CLAUDE.md · AGENTS.md 의 공통 안내문 (없으면 templates/roles/common/ 에서 생성, 고치지 않은 옛 프리셋/공통 구간은 새 공통판으로 전환 · 구간 밖 보존 및 중복 안내, 구간 안을 고친 것 · config/role-state.json 이 있는 저장소는 건너뜀 + 알림)
프로젝트 소유: 그 밖의 전부 (config/, src/, tests/, reports/, 상류에 없는 docs/ …)

- 상류에 있는 파일: 가져온다 (추가 · 변경)
- 상류에서 지운 파일: 지난번 업그레이드 기록(harness/UPSTREAM)이 있으면, 그때 상류에 있었고 지금 없는 파일만 지운다
- 상류에 한 번도 없던 파일(예: 예전 배치의 harness/*.toml 설정)은 건드리지 않는다
- 하네스 소유 문서: 대상 커밋에서 닿는 상류 이력의 어느 판과든 같으면(줄 끝 정규화) 고치지 않은 것으로 보고 갱신, 다르면 건너뜀
- 역할 구간: 상류에 templates/roles/common/<파일> 이 있으면 없으면 생성, 관리 구간이 없으면 끝에 추가, 구간 안이 예전 프리셋/공통판 이력과 같으면 새 공통판으로 교체(구간 밖 보존 + 역할 관련 중복 글 알림). config/role-state.json 이 있으면 건드리지 않고 알리기만 한다
- 자기 교체: harness/ 적용으로 upgrade.py 내용이 바뀌면 새 코드로 한 번 이어 실행해 문서 · 역할 구간 단계를 처리 (--dry-run 은 알림만 출력)
- 이 수정(WO-H42 자기 교체)이 없는 예전 판에서 올라올 때는 첫 upgrade 를 두 번 돌려야 한다 (첫 실행은 하네스 코드만 교체됨)
- 바뀐 것이 없어도 harness/UPSTREAM 을 대상 커밋으로 기록한다
- 스킬(WO-H242): 상류 templates/skills/<이름>/ 을 도구가 읽는 저장소 스킬 위치에 복사한다
  (.claude/skills/ = Claude Code, .agents/skills/ = Codex · Antigravity). 없으면 추가, 상류 이력의 어느 판과 같으면
  (줄 끝 정규화) 갱신, 다르면 사용자가 고친 것으로 보고 건너뜀 — 하네스 소유 문서와 같은 규칙
- 끝에 config/agents.toml 에 없는 새 설정 자리(model · effort · fallback · [sessions])를 알려 준다. 빈 자리 추가는
  사용자 확인 한 번으로만(대화형이면 묻고, 비대화형은 묻지 않고 건너뜀, --config-slots yes 면 바로) — 값은 사용자가 채운다

사용:
  python harness/upgrade.py --remote upstream --check                # 상류 최신 버전 · 커밋만 확인 (읽기 전용)
  python harness/upgrade.py --remote upstream --ref main --dry-run   # 바뀔 파일만 보기
  python harness/upgrade.py --remote upstream --ref main             # 하네스 소유 경로만 가져오기
  python harness/upgrade.py --remote upstream --ref main --config-slots yes   # 빈 설정 자리도 한 번에 추가
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # 소비 작업 트리에 __pycache__ 를 남기지 않는다 (dry-run 포함)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import textio  # noqa: E402  (하네스 공용 줄바꿈 함수, WO-H191)

# 다른 하네스 모듈에 의존하지 않는다. 업그레이드 전의 옛 하네스에는 그 모듈이 없을 수 있다 (자기 자신도 교체 대상)
ROOT = Path(__file__).resolve().parents[1]

_SAFE_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_REDACT_TOKEN_RE = re.compile(r"\S*(?:://|@|\?|#)\S*")


def _configure_stdio_replace() -> None:
    """CP949 등 비-UTF-8 콘솔에서 출력 문자 오류로 업그레이드가 중단되지 않게 한다."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass


def _is_safe_remote_name(remote: str) -> bool:
    return bool(_SAFE_REMOTE_RE.fullmatch(remote))


def _remote_label(remote: str) -> str:
    return remote if _is_safe_remote_name(remote) else "<지정 원격>"


def _sanitize_stderr(text: str, *secrets: str) -> str:
    cleaned = text
    for s in secrets:
        if s:
            cleaned = cleaned.replace(s, "<redacted>")
    return _REDACT_TOKEN_RE.sub("<redacted>", cleaned)


_CORE_TAG_RE = re.compile(r"^core-v(\d+(?:\.\d+)*)$")


def _parse_core_version(tag: str) -> tuple[int, ...] | None:
    m = _CORE_TAG_RE.match(tag.strip())
    if not m:
        return None
    return tuple(int(part) for part in m.group(1).split("."))


def _parse_ls_remote(stdout: str) -> tuple[dict[str, str], dict[str, str]]:
    """git ls-remote 출력에서 (refs, tags) 를 뽑는다. 주석 태그는 ^{} 커밋 OID 를 우선한다."""
    refs: dict[str, str] = {}
    tags: dict[str, str] = {}
    peeled: set[str] = set()
    for line in stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        oid, refname = parts
        if not oid or not refname:
            continue
        refs[refname] = oid
        if refname.startswith("refs/tags/"):
            raw_tag = refname[len("refs/tags/"):]
            if raw_tag.endswith("^{}"):
                tag_name = raw_tag[:-3]
                tags[tag_name] = oid
                peeled.add(tag_name)
            elif raw_tag not in peeled:
                tags[raw_tag] = oid
    return refs, tags


def _print_remote_error(action: str, remote: str, ref: str, stderr: str) -> None:
    url_proc = git("remote", "get-url", remote)
    raw_secrets = []
    if not _is_safe_remote_name(remote):
        raw_secrets.append(remote)
    if url_proc.returncode == 0 and url_proc.stdout.strip():
        raw_secrets.append(url_proc.stdout.strip())
    print(f"{action} 실패: {_sanitize_stderr(stderr.strip(), *raw_secrets)}")
    label = _remote_label(remote)
    if url_proc.returncode != 0:
        if not _is_safe_remote_name(remote):
            print(
                f"힌트: {label} 에 접근할 수 없다. "
                f"네트워크 · 경로 · 인증 · 브랜치({ref})를 확인한다."
            )
        else:
            print(f"힌트: 원격 '{label}' 이 설정되어 있지 않다. 먼저 등록하거나 다른 원격을 지정한다:")
            print(f"  git remote add {label} <상류 저장소 주소 또는 로컬 경로>")
            print(f"  또는: python harness/upgrade.py --remote <원격이름> --ref {ref}")
    else:
        print(
            f"힌트: 원격 '{label}' 에 접근할 수 없다. "
            f"네트워크 · 경로 · 원격 주소(git remote -v) · 브랜치({ref})를 확인한다."
        )


_OID_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")


def _is_ancestor(ancestor: str, descendant: str) -> bool | None:
    """로컬 git 객체만으로 조상 관계를 확인한다 (네트워크 · 파일 쓰기 없음). 알 수 없으면 None."""
    if not (_OID_RE.fullmatch(ancestor) and _OID_RE.fullmatch(descendant)):
        return None
    res = git("merge-base", "--is-ancestor", ancestor, descendant)
    if res.returncode == 0:
        return True
    if res.returncode == 1:
        return False
    return None


def check_upstream_update(remote: str, ref: str) -> int:
    """fetch 나 파일 변경 없이 git ls-remote 와 로컬 조상 검사로 상류 최신 버전 · 커밋만 확인한다."""
    res = git(
        "ls-remote",
        remote,
        f"refs/heads/{ref}",
        f"refs/tags/{ref}",
        f"refs/tags/{ref}^{{}}",
        "refs/tags/core-v*",
        "HEAD",
    )
    if res.returncode != 0:
        _print_remote_error("버전 확인", remote, ref, res.stderr)
        return 1
    refs, tags = _parse_ls_remote(res.stdout)
    current = RECORD.read_text(encoding="utf-8").strip() if RECORD.exists() else ""
    cur_txt = current[:10] if current else "기록 없음"
    label = _remote_label(remote)
    ref_oid = refs.get(f"refs/heads/{ref}") or tags.get(ref) or (refs.get("HEAD") if ref == "HEAD" else "")

    versioned = [
        (ver, tag_name, oid)
        for tag_name, oid in tags.items()
        if (ver := _parse_core_version(tag_name)) is not None
    ]
    if versioned:
        _, latest_tag, latest_oid = max(versioned, key=lambda item: item[0])
        if current and current == latest_oid:
            print(f"최신 버전입니다: {latest_tag} ({latest_oid[:10]})")
            if ref_oid and ref_oid != latest_oid:
                print(f"참고: {ref} 최신 커밋은 {ref_oid[:10]} 입니다")
        elif current and _is_ancestor(latest_oid, current) is True:
            print(f"최신 상태입니다: {cur_txt} ({latest_tag} {latest_oid[:10]} 이후 커밋)")
            if ref_oid and ref_oid != current:
                print(f"참고: {ref} 최신 커밋은 {ref_oid[:10]} 입니다")
        elif current and _is_ancestor(current, latest_oid) is True:
            print(f"새 버전이 있습니다: {latest_tag} ({latest_oid[:10]}) — 현재: {cur_txt}")
            print(f"미리보기: python harness/upgrade.py --remote {label} --ref {latest_tag} --dry-run")
        elif current and ref_oid and current == ref_oid:
            print(f"최신 상태입니다: {ref} ({ref_oid[:10]}) — 최신 태그 {latest_tag} ({latest_oid[:10]})")
        else:
            print(
                f"로컬 UPSTREAM({cur_txt})과 원격 {latest_tag} ({latest_oid[:10]})가 다릅니다 "
                "(선후 관계 미확인 — fetch 없음)"
            )
            if ref_oid and ref_oid != latest_oid:
                print(f"참고: {ref} 최신 커밋은 {ref_oid[:10]} 입니다")
            print(f"미리보기: python harness/upgrade.py --remote {label} --ref {latest_tag} --dry-run")
        return 0

    if not ref_oid:
        print(f"원격 '{label}' 에서 참조 '{ref}' 를 찾을 수 없다")
        return 1
    if current and current == ref_oid:
        print(f"최신 상태입니다: {ref} ({ref_oid[:10]})")
    elif current and _is_ancestor(ref_oid, current) is True:
        print(f"최신 상태입니다: {cur_txt} ({ref} {ref_oid[:10]} 이후 커밋)")
    elif current and _is_ancestor(current, ref_oid) is True:
        print(f"상류 업데이트가 있습니다: {ref} ({ref_oid[:10]}) — 현재: {cur_txt}")
        print(f"미리보기: python harness/upgrade.py --remote {label} --ref {ref} --dry-run")
    else:
        print(
            f"로컬 UPSTREAM({cur_txt})과 원격 {ref} ({ref_oid[:10]})가 다릅니다 "
            "(선후 관계 미확인 — fetch 없음)"
        )
        print(f"미리보기: python harness/upgrade.py --remote {label} --ref {ref} --dry-run")
    return 0

OWNED = ["harness", "adapters", "templates"]
RECORD = ROOT / "harness" / "UPSTREAM"  # 마지막으로 가져온 상류 커밋
ROLE_FILES = ["CLAUDE.md", "AGENTS.md"]
COMMON_ROLE_DIR = "templates/roles/common"
BEGIN = "<!-- harness:roles:begin -->"
END = "<!-- harness:roles:end -->"
ROLE_OUTSIDE_HINT_RE = re.compile(
    r"(?:리드|(?<![A-Za-z0-9_])lead(?![A-Za-z0-9_])|검토자?|독립\s*품질\s*검토"
    r"|(?<![A-Za-z0-9_])(?:adversary|reviewer|implementer|test_author|spec_author)(?![A-Za-z0-9_])"
    r"|구현자|역할\s*(?:배치|프리셋)|(?:codex|claude|agy)-lead)",
    re.IGNORECASE,
)
ROLE_OUTSIDE_CAP = 20
SKILL_SRC = "templates/skills"
# 도구가 읽는 저장소 스킬 위치: Claude Code(.claude/skills), Codex · Antigravity(.agents/skills)
SKILL_DESTS = (".claude/skills", ".agents/skills")


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],  # 한글 파일 이름을 "\\355..." 로 바꾸지 않게
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def git_bytes(*args: str) -> bytes:
    res = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    return res.stdout if res.returncode == 0 else b""


def tree(commit: str, paths: list[str]) -> set[str]:
    out = git("ls-tree", "-r", "-z", "--name-only", commit, "--", *paths)
    return {p for p in out.stdout.split("\0") if p} if out.returncode == 0 else set()


def norm_bytes(data: bytes) -> bytes:
    return textio.norm_eol(data)


def check_role_state_discrepancy(root: Path, dry_run: bool = False):
    state_file = root / "config" / "role-state.json"
    if not state_file.is_file():
        return
    if not (root / "harness" / "role_state.py").is_file():
        return
    try:
        import json
        if str(root / "harness") not in sys.path:
            sys.path.insert(0, str(root / "harness"))
        import role_state
        state_data = json.loads(state_file.read_text(encoding="utf-8"))
        errs = role_state.internal_check(root, state_data)
        if errs:
            approval_keys, template_keys = role_state.classify_config_change(root, state_data)
            if template_keys and not approval_keys:
                # 템플릿 문서만 바뀜: 승인 없이 관리 구간만 갱신 (HD-124). 실패하면 아래 안내로 넘어간다
                print("\n[알림] 상류 업그레이드로 역할 문서 템플릿만 바뀜 — 관리 구간 자동 갱신:")
                if role_state.refresh_template_docs(root, dry_run=dry_run) == 0:
                    if dry_run:
                        return
                    rest = role_state.internal_check(root, json.loads(state_file.read_text(encoding="utf-8")))
                    if not rest:
                        return
                    errs = rest
                else:
                    print("자동 갱신이 거부됨. 사유가 진행 중 실행 · 남은 journal 이면 확인 후 정리하십시오 "
                          "(옛 역할 관리 도구 roles.py 는 제거됨).")
            print("\n[알림] 상류 업그레이드로 인한 역할 상태 불일치 감지:")
            for e in errs:
                print(f"  - {e}")
            if approval_keys:
                print(f"승인 필요한 변경: {', '.join(approval_keys)}")
            print("옛 역할 관리 도구(roles.py)는 제거되었습니다. 현재 환경과 설정을 다음 명령으로 확인하십시오:")
            print("  python harness/doctor.py")
            print("  python adapters/tools/harness_models.py show")
    except Exception as e:
        print(f"\n[알림] 역할 상태 검사 실패: {e}")
        print("  python harness/doctor.py 로 현재 상태를 확인하십시오 (옛 roles.py 는 제거됨)")


def check_rules_update(root: Path, target: str | None = None, dry_run: bool = False) -> None:
    """새 규칙 버전 · 이관 필요 여부를 안내한다 (config/ 는 수정하지 않음)."""
    try:
        if str(root / "harness") not in sys.path:
            sys.path.insert(0, str(root / "harness"))
        import rules
        state = rules.load_rules_state(root)
        target_latest = state.get("latest_version")
        if dry_run and target:
            try:
                ref_latest = rules.latest_version_at_ref(root, target)
            except ValueError:
                ref_latest = None
            if ref_latest is not None and (target_latest is None or ref_latest > target_latest):
                target_latest = ref_latest
        if target_latest is None:
            return
        region_status = state.get("region_status")
        if region_status == "none":
            print("\n[알림] config/roles.toml 에 규칙 관리 구간이 없습니다 (이관 필요, config/ 는 건드리지 않음).")
            print(f"  최신 규칙 버전: v{target_latest}")
            print("  먼저 변경 계획을 확인한 뒤 일감 경계에서 실행하십시오:")
            print("    python harness/rules.py sync --wo <WO> --dry-run")
            print("    python harness/rules.py sync --wo <WO>")
        elif (
            region_status == "ok"
            and state.get("pin") is None
            and state.get("pin_error") is None
            and state.get("region_version") is not None
            and state["region_version"] < target_latest
        ):
            curr = state["region_version"]
            print(f"\n[알림] 새 규칙 버전 v{target_latest} 이 있습니다 (현재 v{curr}, config/ 는 건드리지 않음).")
            print("  상태 확인 및 일감 경계 적용:")
            print("    python harness/rules.py status")
            print("    python harness/rules.py sync --wo <WO>")
    except Exception as e:
        print(f"\n[알림] 규칙 버전 확인 실패: {e}")


STALE_REF_ID_RE = re.compile(r"(?<![A-Za-z0-9_-])(?:HW-\d+|WO-H\d+)(?![A-Za-z0-9_-])")
STALE_REF_FILES = ("docs/HANDOFF.md", "CLAUDE.md", "AGENTS.md")
STALE_REF_CAP = 30


def check_stale_resolved_refs(
    root: Path,
    previous: str,
    target: str,
) -> list[tuple[str, int, str, list[str]]]:
    """previous..target 커밋 제목에서 동적으로 추출한 ID 참조가 문서에 남아 있는지 읽기 전용으로 찾는다 (HW-46)."""
    if not previous or not target:
        return []
    for ref in (previous, target):
        p_chk = subprocess.run(
            ["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if p_chk.returncode != 0:
            return []
    p_log = subprocess.run(
        ["git", "log", "--format=%s", f"{previous}..{target}"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if p_log.returncode != 0 or not p_log.stdout:
        return []
    resolved_ids = sorted(set(STALE_REF_ID_RE.findall(p_log.stdout)))
    if not resolved_ids:
        return []
    id_re = re.compile(
        r"(?<![A-Za-z0-9_-])(?:" + "|".join(re.escape(i) for i in resolved_ids) + r")(?![A-Za-z0-9_-])"
    )
    hits: list[tuple[str, int, str, list[str]]] = []
    for rel in STALE_REF_FILES:
        doc_path = root / rel
        if not doc_path.is_file():
            continue
        try:
            text = doc_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            found = id_re.findall(line)
            if found:
                uniq = list(dict.fromkeys(found))
                hits.append((rel, lineno, line.strip()[:120], uniq))
    return hits


def print_stale_resolved_refs(hits: list[tuple[str, int, str, list[str]]]) -> None:
    if not hits:
        return
    print("\n[알림] 이번 업그레이드에서 해결된 요청 참조가 남아 있습니다 (자동 수정 안 함):")
    for rel, lineno, snippet, ids in hits[:STALE_REF_CAP]:
        print(f"  - {rel}:{lineno} ({', '.join(ids)}): {snippet}")
    if len(hits) > STALE_REF_CAP:
        print(f"  ... 외 {len(hits) - STALE_REF_CAP}건 (전체 {len(hits)}건)")


def check_role_outside_notes(roles_to_update: list[tuple[str, bytes]]) -> list[tuple[str, int, str]]:
    """관리 구간 밖에 역할 · 리드 · 검토자 관련 글이 남아 있는지 읽기 전용으로 찾는다 (자동 삭제 안 함)."""
    begin_b, end_b = BEGIN.encode("utf-8"), END.encode("utf-8")
    hits: list[tuple[str, int, str]] = []
    for rf, new_b in roles_to_update:
        idx_begin = new_b.find(begin_b)
        idx_end = new_b.find(end_b)
        if idx_begin == -1 or idx_end == -1 or idx_end <= idx_begin:
            continue
        span_end = idx_end + len(end_b)
        # 관리 구간을 같은 줄 수의 개행으로 바꿔 구간 밖 줄 번호를 유지한다.
        line_count = new_b[idx_begin:span_end].count(b"\n")
        outside_b = new_b[:idx_begin] + (b"\n" * line_count) + new_b[span_end:]
        outside_text = textio.norm_eol(outside_b).decode("utf-8", errors="replace")
        for lineno, line in enumerate(outside_text.splitlines(), 1):
            stripped = line.strip()
            if stripped and ROLE_OUTSIDE_HINT_RE.search(stripped):
                hits.append((rf, lineno, stripped[:120]))
    return hits


def print_role_outside_notes(hits: list[tuple[str, int, str]]) -> None:
    if not hits:
        return
    print("\n[알림] 안내문 관리 구간 밖에 역할 · 리드 · 검토자 관련 글이 남아 있습니다 (자동 삭제 안 함 — 중복이면 직접 정리):")
    for rf, lineno, snippet in hits[:ROLE_OUTSIDE_CAP]:
        print(f"  - {rf}:{lineno}: {snippet}")
    if len(hits) > ROLE_OUTSIDE_CAP:
        print(f"  ... 외 {len(hits) - ROLE_OUTSIDE_CAP}건 (전체 {len(hits)}건)")


def check_docs_and_roles(target: str):
    # 하네스 소유 문서 (docs/)
    docs_to_add: list[tuple[str, bytes]] = []
    docs_to_update: list[tuple[str, bytes]] = []
    docs_to_skip: list[str] = []

    target_docs = sorted(tree(target, ["docs"]))
    for doc_path in target_docs:
        proj_path = ROOT / doc_path
        target_blob = git_bytes("show", f"{target}:{doc_path}")

        if not proj_path.exists():
            docs_to_add.append((doc_path, target_blob))
            continue

        if proj_path.is_file():
            curr_blob = proj_path.read_bytes()
            if norm_bytes(curr_blob) == norm_bytes(target_blob):
                continue

            commits = git("log", "--format=%H", target, "--", doc_path).stdout.split()
            matched = False
            curr_norm = norm_bytes(curr_blob)
            for c in commits:
                blob = git_bytes("show", f"{c}:{doc_path}")
                if norm_bytes(blob) == curr_norm:
                    matched = True
                    break

            if matched:
                docs_to_update.append((doc_path, target_blob))
            else:
                docs_to_skip.append(doc_path)
        else:
            docs_to_skip.append(doc_path)

    # 역할 구간 (CLAUDE.md, AGENTS.md)
    roles_to_add: list[tuple[str, bytes]] = []
    roles_to_update: list[tuple[str, bytes]] = []
    roles_to_skip: list[tuple[str, str]] = []

    all_presets = set()
    for p in tree(target, ["templates/roles"]):
        parts = p.split("/")
        if len(parts) >= 3 and parts[0] == "templates" and parts[1] == "roles":
            all_presets.add(parts[2])
    log_files = git("log", "--name-only", "--format=", target, "--", "templates/roles").stdout.splitlines()
    for line in log_files:
        parts = line.strip().split("/")
        if len(parts) >= 3 and parts[0] == "templates" and parts[1] == "roles":
            all_presets.add(parts[2])
    presets = sorted(all_presets)

    role_state_active = (ROOT / "config" / "role-state.json").is_file()
    begin_b, end_b = BEGIN.encode("utf-8"), END.encode("utf-8")
    for rf in ROLE_FILES:
        proj_file = ROOT / rf
        if role_state_active:
            # 역할 상태가 관리하는 저장소는 자동 변경하지 않고 알리기만 한다 (WO-H245)
            roles_to_skip.append((rf, "역할 상태(config/role-state.json)가 관리 — 공통 안내문으로 자동 변경하지 않음"))
            continue

        common_tpl_path = f"{COMMON_ROLE_DIR}/{rf}"
        has_common = git("cat-file", "-e", f"{target}:{common_tpl_path}").returncode == 0

        if has_common:
            if _has_link_part(rf) or proj_file.is_symlink() or (proj_file.exists() and not proj_file.is_file()):
                roles_to_skip.append((rf, "일반 파일 경로 아님"))
                continue
            try:
                new_tpl_raw = git_bytes("show", f"{target}:{common_tpl_path}").decode("utf-8")
            except UnicodeDecodeError:
                roles_to_skip.append((rf, f"대상 템플릿 UTF-8 아님: {common_tpl_path}"))
                continue
            new_tpl_norm = new_tpl_raw.replace("\r\n", "\n").strip()
            new_section_b = begin_b + b"\n" + new_tpl_norm.encode("utf-8") + b"\n" + end_b

            if not proj_file.exists():
                roles_to_add.append((rf, new_section_b + b"\n"))
                continue

            curr_b = proj_file.read_bytes()
            if b"\x00" in curr_b:
                roles_to_skip.append((rf, "UTF-8 아님"))
                continue
            try:
                curr_b.decode("utf-8")
            except UnicodeDecodeError:
                roles_to_skip.append((rf, "UTF-8 아님"))
                continue
            cnt_begin = curr_b.count(begin_b)
            cnt_end = curr_b.count(end_b)
            if cnt_begin == 0 and cnt_end == 0:
                work_b = curr_b
                if work_b and not work_b.endswith(b"\n"):
                    work_b += b"\n"
                if work_b and not (work_b.endswith(b"\n\n") or work_b.endswith(b"\r\n\r\n")):
                    work_b += b"\n"
                roles_to_update.append((rf, work_b + new_section_b + b"\n"))
                continue

            if cnt_begin != 1 or cnt_end != 1:
                roles_to_skip.append((rf, "프로젝트가 수정함"))
                continue
            idx_begin = curr_b.find(begin_b)
            idx_end = curr_b.find(end_b)
            if idx_end <= idx_begin:
                roles_to_skip.append((rf, "프로젝트가 수정함"))
                continue
            try:
                curr_block = textio.norm_eol(curr_b[idx_begin + len(begin_b):idx_end]).decode("utf-8").strip()
            except UnicodeDecodeError:
                roles_to_skip.append((rf, "UTF-8 아님"))
                continue

            if curr_block == new_tpl_norm:
                continue

            matched = False
            for preset in presets:
                tpl_path = f"templates/roles/{preset}/{rf}"
                tpl_commits = git("log", "--format=%H", target, "--", tpl_path).stdout.split()
                for c in tpl_commits:
                    try:
                        raw = git_bytes("show", f"{c}:{tpl_path}").decode("utf-8")
                    except UnicodeDecodeError:
                        continue  # 잘못된 UTF-8 이력은 일치 근거로 쓰지 않는다
                    if raw.replace("\r\n", "\n").strip() == curr_block:
                        matched = True
                        break
                if matched:
                    break

            if not matched:
                roles_to_skip.append((rf, "프로젝트가 수정함"))
                continue

            # 구간 밖은 원래 바이트 그대로 (CRLF 포함), 구간 안만 LF 공통판으로 교체
            new_b = curr_b[:idx_begin] + new_section_b + curr_b[idx_end + len(end_b):]
            roles_to_update.append((rf, new_b))
            continue

        # 레거시 대상 커밋(templates/roles/common 없음): 프리셋별 1:1 갱신 유지
        if not proj_file.is_file():
            continue

        curr_b = proj_file.read_bytes()
        if b"\x00" in curr_b:
            roles_to_skip.append((rf, "UTF-8 아님"))
            continue
        try:
            curr_b.decode("utf-8")
        except UnicodeDecodeError:
            roles_to_skip.append((rf, "UTF-8 아님"))
            continue
        if curr_b.count(begin_b) != 1 or curr_b.count(end_b) != 1:
            roles_to_skip.append((rf, "프로젝트가 수정함"))
            continue
        idx_begin = curr_b.find(begin_b)
        idx_end = curr_b.find(end_b)
        if idx_end <= idx_begin:
            roles_to_skip.append((rf, "프로젝트가 수정함"))
            continue
        try:
            curr_block = textio.norm_eol(curr_b[idx_begin + len(begin_b):idx_end]).decode("utf-8").strip()
        except UnicodeDecodeError:
            roles_to_skip.append((rf, "UTF-8 아님"))
            continue

        matched_presets: list[str] = []
        for preset in presets:
            tpl_path = f"templates/roles/{preset}/{rf}"
            tpl_commits = git("log", "--format=%H", target, "--", tpl_path).stdout.split()
            for c in tpl_commits:
                try:
                    raw = git_bytes("show", f"{c}:{tpl_path}").decode("utf-8")
                except UnicodeDecodeError:
                    continue  # 잘못된 UTF-8 이력은 일치 근거로 쓰지 않는다
                tpl_block = raw.replace("\r\n", "\n").strip()
                if tpl_block == curr_block:
                    matched_presets.append(preset)
                    break

        if len(matched_presets) > 1:
            roles_to_skip.append((rf, "모호"))
            continue
        if len(matched_presets) == 0:
            roles_to_skip.append((rf, "프로젝트가 수정함"))
            continue

        matched_preset = matched_presets[0]
        target_tpl_path = f"templates/roles/{matched_preset}/{rf}"
        target_check = git("cat-file", "-e", f"{target}:{target_tpl_path}")
        if target_check.returncode != 0:
            roles_to_skip.append((rf, "맞는 프리셋 없음"))
            continue

        try:
            new_tpl_raw = git_bytes("show", f"{target}:{target_tpl_path}").decode("utf-8")
        except UnicodeDecodeError:
            roles_to_skip.append((rf, f"대상 템플릿 UTF-8 아님: {target_tpl_path}"))
            continue
        new_tpl_norm = new_tpl_raw.replace("\r\n", "\n").strip()

        if curr_block == new_tpl_norm:
            continue

        # 구간 밖은 원래 바이트 그대로 (CRLF 포함), 구간 안만 LF 템플릿으로
        new_b = curr_b[:idx_begin] + begin_b + b"\n" + new_tpl_norm.encode("utf-8") + b"\n" + end_b + curr_b[idx_end + len(end_b):]
        roles_to_update.append((rf, new_b))

    return docs_to_add, docs_to_update, docs_to_skip, roles_to_add, roles_to_update, roles_to_skip


def print_docs_and_roles(
    docs_to_add, docs_to_update, docs_to_skip, roles_to_add, roles_to_update, roles_to_skip
) -> None:
    for doc_path, _ in docs_to_add:
        print(f"A\t{doc_path}")
    for doc_path, _ in docs_to_update:
        print(f"M\t{doc_path}")
    for rf, _ in roles_to_add:
        print(f"A\t{rf}")
    for rf, _ in roles_to_update:
        print(f"M\t{rf}")
    for doc_path in docs_to_skip:
        print(f"건너뜀\t{doc_path}  (프로젝트가 수정함)")
    for rf, reason in roles_to_skip:
        print(f"건너뜀\t{rf}  ({reason})")


def apply_docs_and_roles(docs_to_add, docs_to_update, roles_to_add, roles_to_update) -> int:
    modified_paths: list[str] = []
    for doc_path, content_b in docs_to_add:
        p = ROOT / doc_path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content_b)
        modified_paths.append(doc_path)

    for doc_path, content_b in docs_to_update:
        p = ROOT / doc_path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content_b)
        modified_paths.append(doc_path)

    for rf, content_b in [*roles_to_add, *roles_to_update]:
        if _has_link_part(rf):
            print(f"건너뜀\t{rf}  (일반 파일 경로 아님)")
            continue
        p = ROOT / rf
        p.write_bytes(content_b)
        modified_paths.append(rf)

    if modified_paths:
        add_res = git("add", "--", *modified_paths)
        if add_res.returncode != 0:
            print(f"인덱스 추가 실패: {add_res.stderr.strip()}")
            return 1
    return 0


def _has_link_part(rel: str) -> bool:
    """경로가 링크 · 정션을 거치거나 루트 밖으로 풀리면 참 (Windows 정션은 is_symlink() 가 거짓이라 풀린 경로로도 본다)."""
    cur = ROOT
    isjunction = getattr(os.path, "isjunction", None)
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink() or (callable(isjunction) and isjunction(cur)):
            return True
    try:
        resolved = (ROOT / rel).resolve()
        expected = ROOT.resolve().joinpath(*Path(rel).parts)
    except OSError:
        return True
    return os.path.normcase(str(resolved)) != os.path.normcase(str(expected))


def check_skills(target: str):
    """상류 templates/skills/ 를 도구 스킬 위치에 둔다 (WO-H242). (추가, 갱신, 건너뜀) 목록.

    없으면 추가. 상류 이력의 어느 판과 같으면(줄 끝 정규화) 사용자가 안 고친 것이므로 갱신, 다르면 건너뜀.
    """
    to_add: list[tuple[str, bytes]] = []
    to_update: list[tuple[str, bytes]] = []
    to_skip: list[tuple[str, str]] = []
    for src in sorted(tree(target, [SKILL_SRC])):
        rel = src[len(SKILL_SRC) + 1:]
        if not rel:
            continue
        blob = git_bytes("show", f"{target}:{src}")
        history: set[bytes] | None = None
        for dest_root in SKILL_DESTS:
            dest = f"{dest_root}/{rel}"
            p = ROOT / dest
            if _has_link_part(dest) or p.is_symlink() or (p.exists() and not p.is_file()):
                to_skip.append((dest, "일반 파일 경로 아님"))
                continue
            if not p.exists():
                to_add.append((dest, blob))
                continue
            cur = norm_bytes(p.read_bytes())
            if cur == norm_bytes(blob):
                continue
            if history is None:
                history = {
                    norm_bytes(git_bytes("show", f"{c}:{src}"))
                    for c in git("log", "--format=%H", target, "--", src).stdout.split()
                }
            if cur in history:
                to_update.append((dest, blob))
            else:
                to_skip.append((dest, "사용자가 수정함"))
    return to_add, to_update, to_skip


def print_skills(skills_add, skills_update, skills_skip) -> None:
    for dest, _ in skills_add:
        print(f"A\t{dest}  (스킬)")
    for dest, _ in skills_update:
        print(f"M\t{dest}  (스킬)")
    for dest, reason in skills_skip:
        print(f"건너뜀\t{dest}  ({reason})")


def apply_skills(skills_add, skills_update) -> None:
    written: list[str] = []
    for dest, blob in [*skills_add, *skills_update]:
        if _has_link_part(dest):  # 확인과 쓰기 사이에 바뀐 경우도 저장소 밖에 쓰지 않는다
            print(f"건너뜀\t{dest}  (일반 파일 경로 아님)")
            continue
        p = ROOT / dest
        p.parent.mkdir(parents=True, exist_ok=True)
        if _has_link_part(dest):
            print(f"건너뜀\t{dest}  (일반 파일 경로 아님)")
            continue
        p.write_bytes(blob)
        written.append(dest)
    if written:
        res = git("add", "--", *written)
        if res.returncode != 0:
            print("[알림] 스킬 파일은 썼지만 인덱스에 올리지 못했다 (git 무시 목록일 수 있음) — 필요하면 직접 추가한다")


def _stdin_interactive() -> bool:
    """사람이 답할 수 있는 콘솔인가. Windows 의 NUL 은 isatty() 가 참이라 콘솔 모드로 한 번 더 확인한다."""
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return False
    except (AttributeError, ValueError, OSError):
        return False
    if os.name == "nt":
        try:
            import ctypes
            import msvcrt
            handle = msvcrt.get_osfhandle(sys.stdin.fileno())
            mode = ctypes.c_uint32()
            return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
        except Exception:
            return False
    return True


def report_config_slots(root: Path, mode: str = "ask", dry_run: bool = False) -> None:
    """config/agents.toml 에 없는 새 설정 자리를 알리고, 확인이 있을 때만 빈 자리를 추가한다 (WO-H242).

    비대화형 실행은 묻지 않고 바꾸지 않는다. 값은 사용자가 채운다(하네스는 빈 자리만). 설정 도구가 없는 옛 판은 조용히 지나간다.
    """
    tool = root / "adapters" / "tools" / "harness_models.py"
    cfg_path = root / "config" / "agents.toml"
    if not tool.is_file() or not cfg_path.is_file():
        return
    try:
        spec = importlib.util.spec_from_file_location("harness_models_for_upgrade", tool)
        if spec is None or spec.loader is None:
            return
        hm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hm)
        cfg = hm.load_config(cfg_path)
        if cfg.get("errors"):
            print(f"\n[알림] config/agents.toml 을 읽지 못해 새 설정 자리를 확인하지 않았다: {cfg['errors'][0]}")
            return
        slots = hm.missing_slots(cfg)
    except Exception as e:  # 알림일 뿐 업그레이드를 막지 않는다
        print(f"\n[알림] 모델 설정 자리 확인 실패: {e}")
        return
    if not slots:
        return
    print("\n[알림] config/agents.toml 에 아직 없는 새 설정 자리 (하네스가 빈 자리를 만들고 값은 사용자가 채운다):")
    print("  " + ", ".join(slots))
    if dry_run:
        print("  (미리보기 — 바꾸지 않음)")
        return
    answer = mode
    if mode == "ask":
        if not _stdin_interactive():
            print("  비대화 실행이라 추가하지 않았다. 한 번에 추가: python adapters/tools/harness_models.py slots --apply")
            return
        try:
            reply = input("  지금 빈 자리를 추가할까요? [y/N] ").strip().lower()
        except EOFError:
            reply = ""
        answer = "yes" if reply in ("y", "yes") else "no"
    if answer != "yes":
        print("  추가하지 않음. 나중에: python adapters/tools/harness_models.py slots --apply")
        return
    before = cfg_path.read_bytes().decode("utf-8")
    agent_upd, sess_upd = hm.slot_updates(cfg)
    after = hm.apply_updates(before, agent_upd, sess_upd)
    reason = hm.verify_rewrite(before, after, agent_upd, sess_upd)
    if reason:
        print(f"  추가 거부: {reason}")
        return
    hm.write_bytes_atomic(cfg_path, after.encode("utf-8"))
    print("  빈 자리를 추가함 (config/ 는 인덱스에 올리지 않음 — 확인 후 커밋). "
          "값은 /harness-models 또는 python adapters/tools/harness_models.py set 으로 채운다")


def main() -> int:
    _configure_stdio_replace()
    ap = argparse.ArgumentParser()
    ap.add_argument("--remote", default="upstream")
    ap.add_argument("--ref", default="main")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", action="store_true",
                    help="파일을 바꾸거나 fetch 하지 않고 상류 최신 버전 · 커밋만 확인")
    ap.add_argument("--continue-from", default=None)
    ap.add_argument("--prev-upstream", default=None)
    ap.add_argument("--config-slots", choices=("ask", "yes", "no"), default="ask",
                    help="없는 모델 · 세션 설정 자리 추가: ask(대화형이면 한 번 묻기) | yes | no")
    args = ap.parse_args()

    if args.check:
        return check_upstream_update(args.remote, args.ref)

    if args.continue_from:
        # 자기 교체 뒤 옛 코드가 넘긴 대상만 받는다. 커밋이 아니면 아무것도 바꾸지 않는다 (리드 보정)
        if git("rev-parse", "--verify", "-q", f"{args.continue_from}^{{commit}}").returncode != 0:
            print(f"이어 실행 대상 {args.continue_from[:10]} 이 커밋이 아니다")
            return 1
        target = args.continue_from
        present = [p for p in OWNED if git("cat-file", "-e", f"{target}:{p}").returncode == 0]
        docs_to_add, docs_to_update, docs_to_skip, roles_to_add, roles_to_update, roles_to_skip = check_docs_and_roles(target)
        print_docs_and_roles(docs_to_add, docs_to_update, docs_to_skip, roles_to_add, roles_to_update, roles_to_skip)
        skills_add, skills_update, skills_skip = check_skills(target)
        print_skills(skills_add, skills_update, skills_skip)
        if args.dry_run:
            print_role_outside_notes(check_role_outside_notes(roles_to_update))
            check_role_state_discrepancy(ROOT, dry_run=True)
            check_rules_update(ROOT, target=target, dry_run=True)
            if args.prev_upstream:
                print_stale_resolved_refs(check_stale_resolved_refs(ROOT, args.prev_upstream, target))
            report_config_slots(ROOT, args.config_slots, dry_run=True)
            return 0
        if apply_docs_and_roles(docs_to_add, docs_to_update, roles_to_add, roles_to_update) != 0:
            return 1
        apply_skills(skills_add, skills_update)
        RECORD.write_text(target + "\n", encoding="utf-8", newline="\n")
        git("add", "--", RECORD.relative_to(ROOT).as_posix())
        print(f"\n{_remote_label(args.remote)} {args.ref} ({target[:10]}) 의 {', '.join(present)} 를 가져왔다. 확인 후 커밋하고, doctor 와 업그레이드 전후 게이트 비교를 한다. 하네스 자기 검사는 문제가 의심될 때만 (docs/harness-sync.md 2절):")
        print("  python harness/doctor.py")
        check_role_state_discrepancy(ROOT)
        check_rules_update(ROOT, target=target, dry_run=False)
        print_role_outside_notes(check_role_outside_notes(roles_to_update))
        if args.prev_upstream:
            print_stale_resolved_refs(check_stale_resolved_refs(ROOT, args.prev_upstream, target))
        report_config_slots(ROOT, args.config_slots)
        return 0

    if git("status", "--porcelain", "--", *OWNED).stdout.strip():
        print("하네스 소유 경로에 커밋하지 않은 변경이 있다. 먼저 정리한다 (프로젝트는 이 경로를 고치지 않는다)")
        return 1
    fetch = git("fetch", args.remote, args.ref)
    if fetch.returncode != 0:
        _print_remote_error("가져오기", args.remote, args.ref, fetch.stderr)
        return 1
    parse = git("rev-parse", "--verify", "-q", "FETCH_HEAD^{commit}")
    target = parse.stdout.strip()
    if parse.returncode != 0 or not target:
        print("대상 커밋을 찾을 수 없다")
        return 1
    present = [p for p in OWNED if git("cat-file", "-e", f"{target}:{p}").returncode == 0]

    new_files = tree(target, present)
    previous = RECORD.read_text(encoding="utf-8").strip() if RECORD.exists() else ""
    previous_valid = False
    if previous:
        previous_valid = (git("rev-parse", "--verify", "-q", f"{previous}^{{commit}}").returncode == 0)
        if not previous_valid:
            print(f"지난 상류 커밋 {previous[:10]} 을 찾을 수 없다. 상류에서 지운 파일은 정리하지 않는다")
    old_files = tree(previous, OWNED) if previous_valid else set()
    removed = sorted(f for f in old_files - new_files if (ROOT / f).exists())

    changed = git("diff", "--name-status", "--diff-filter=d", "HEAD", target, "--", *present).stdout.split("\n")
    changed = [c for c in changed if c.strip()]

    upgrade_path = "harness/upgrade.py"
    curr_upgrade_bytes = (ROOT / upgrade_path).read_bytes() if (ROOT / upgrade_path).exists() else b""
    target_upgrade_blob = git_bytes("show", f"{target}:{upgrade_path}")
    upgrade_will_change = bool(target_upgrade_blob and norm_bytes(curr_upgrade_bytes) != norm_bytes(target_upgrade_blob))

    docs_to_add, docs_to_update, docs_to_skip, roles_to_add, roles_to_update, roles_to_skip = check_docs_and_roles(target)
    skills_add, skills_update, skills_skip = check_skills(target)

    if args.dry_run:
        for line in changed:
            print(line)
        for f in removed:
            print(f"D\t{f}  (상류에서 지움)")
        print_docs_and_roles(docs_to_add, docs_to_update, docs_to_skip, roles_to_add, roles_to_update, roles_to_skip)
        print_role_outside_notes(check_role_outside_notes(roles_to_update))
        print_skills(skills_add, skills_update, skills_skip)
        if upgrade_will_change:
            print("자기 교체 — 적용 시 새 코드로 이어 실행")
        # 스킬 복사본은 도구 연결용이라 '바뀔 것' 판단에 넣지 않는다 (줄은 위에 따로 보임)
        has_changes = bool(changed or removed or docs_to_add or docs_to_update or roles_to_add or roles_to_update)
        if not has_changes:
            print("바뀔 것 없음")
        check_role_state_discrepancy(ROOT, dry_run=True)
        check_rules_update(ROOT, target=target, dry_run=True)
        if previous_valid and previous:
            print_stale_resolved_refs(check_stale_resolved_refs(ROOT, previous, target))
        report_config_slots(ROOT, args.config_slots, dry_run=True)
        return 0

    has_changes = bool(changed or removed or docs_to_add or docs_to_update or roles_to_add or roles_to_update)
    if not has_changes:
        print("바뀔 것 없음")
        if docs_to_skip or roles_to_skip:
            print_docs_and_roles([], [], docs_to_skip, [], [], roles_to_skip)
        print_skills(skills_add, skills_update, skills_skip)
        apply_skills(skills_add, skills_update)
        RECORD.write_text(target + "\n", encoding="utf-8", newline="\n")
        git("add", "--", RECORD.relative_to(ROOT).as_posix())
        check_role_state_discrepancy(ROOT)
        check_rules_update(ROOT, target=target, dry_run=False)
        if previous_valid and previous:
            print_stale_resolved_refs(check_stale_resolved_refs(ROOT, previous, target))
        report_config_slots(ROOT, args.config_slots)
        return 0

    # 변경 적용
    for line in changed:
        print(line)
    for f in removed:
        print(f"D\t{f}  (상류에서 지움)")

    if present:
        checkout = git("checkout", target, "--", *present)
        if checkout.returncode != 0:
            print(f"적용 실패: {checkout.stderr.strip()}")
            return 1
    if removed:
        rm = git("rm", "-q", "--", *removed)
        if rm.returncode != 0:
            print(f"지우기 실패: {rm.stderr.strip()}")
            return 1

    after_upgrade_bytes = (ROOT / upgrade_path).read_bytes() if (ROOT / upgrade_path).exists() else b""
    if norm_bytes(after_upgrade_bytes) != norm_bytes(curr_upgrade_bytes):
        sub_cmd = [sys.executable, str(ROOT / upgrade_path), "--continue-from", target, "--remote", args.remote, "--ref", args.ref]
        if previous_valid and previous:
            sub_cmd.extend(["--prev-upstream", previous])
        if args.config_slots != "ask":
            sub_cmd.extend(["--config-slots", args.config_slots])
        sub_env = {**os.environ, "HARNESS_LIVE_DISABLE": os.environ.get("HARNESS_LIVE_DISABLE", "1")}
        sub = subprocess.run(sub_cmd, env=sub_env)
        return sub.returncode

    print_docs_and_roles(docs_to_add, docs_to_update, docs_to_skip, roles_to_add, roles_to_update, roles_to_skip)
    print_skills(skills_add, skills_update, skills_skip)
    if apply_docs_and_roles(docs_to_add, docs_to_update, roles_to_add, roles_to_update) != 0:
        return 1
    apply_skills(skills_add, skills_update)

    RECORD.write_text(target + "\n", encoding="utf-8", newline="\n")
    git("add", "--", RECORD.relative_to(ROOT).as_posix())
    print(f"\n{_remote_label(args.remote)} {args.ref} ({target[:10]}) 의 {', '.join(present)} 를 가져왔다. 확인 후 커밋하고, doctor 와 업그레이드 전후 게이트 비교를 한다. 하네스 자기 검사는 문제가 의심될 때만 (docs/harness-sync.md 2절):")
    print("  python harness/doctor.py")
    check_role_state_discrepancy(ROOT)
    check_rules_update(ROOT, target=target, dry_run=False)
    print_role_outside_notes(check_role_outside_notes(roles_to_update))
    if previous_valid and previous:
        print_stale_resolved_refs(check_stale_resolved_refs(ROOT, previous, target))
    report_config_slots(ROOT, args.config_slots)
    return 0


if __name__ == "__main__":
    sys.exit(main())
