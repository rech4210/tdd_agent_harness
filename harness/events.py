"""이벤트 기록: KPI 의 원천 데이터.

사람의 기억이나 자기 보고가 아니라, 하네스 스크립트가 실행될 때 자동으로 남긴다.
reports/events.jsonl 에 한 줄씩 추가만 한다 (수정 · 삭제하지 않는다).

자동 기록: gate_run · feedback_run (run_gates.py), test_lock (check_protected_paths.py --write-lock), model_usage (usage.py)
수동 보조: mark.py 로 남기는 사람 이벤트 (human_*, review_run, budget_extend, budget_stop, wo_class) (없어도 KPI 의 핵심 지표는 계산된다)
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVENTS = ROOT / "reports" / "events.jsonl"
_NOTIFIED_LEDGER: set[Path] = set()
_LEDGER_ROOT_CACHE: dict[Path, tuple[Path, bool]] = {}


def _git_at(root: Path, *args: str) -> str:
    p = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return p.stdout.strip() if p.returncode == 0 else ""


def _git(*args: str) -> str:
    return _git_at(ROOT, *args)


def resolve_ledger_root(root: Path = ROOT) -> tuple[Path, bool]:
    """원장 저장소 루트를 결정한다. 연결된 git 작업 트리이면 주 작업 트리로 리디렉션."""
    if os.environ.get("HARNESS_LOCAL_LEDGER") == "1":
        return root, False
    if not root.is_dir():
        return root, False
    cache_key = root.resolve()
    cached = _LEDGER_ROOT_CACHE.get(cache_key)
    if cached is not None:
        target, redirected = cached
        return (target, True) if redirected else (root, False)
    raw = _git_at(root, "rev-parse", "--git-dir", "--git-common-dir").splitlines()
    if len(raw) != 2 or not all(raw):
        return root, False
    raw_dir, raw_common = raw
    p_dir = Path(raw_dir)
    p_common = Path(raw_common)
    git_dir = p_dir.resolve() if p_dir.is_absolute() else (root / p_dir).resolve()
    common_dir = p_common.resolve() if p_common.is_absolute() else (root / p_common).resolve()
    if git_dir != common_dir and common_dir.parent.is_dir():
        result = (common_dir.parent, True)
    else:
        result = (root, False)
    _LEDGER_ROOT_CACHE[cache_key] = result
    return result


def ledger_root(root: Path = ROOT) -> Path:
    return resolve_ledger_root(root)[0]


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_event(
    events_path: Path,
    root: Path,
    kind: str,
    *,
    redirected: bool = False,
    **fields: object,
) -> dict:
    if redirected:
        key = events_path.resolve()
        if key not in _NOTIFIED_LEDGER:
            _NOTIFIED_LEDGER.add(key)
            print(f"원장: {events_path} (주 작업 트리)", file=sys.stderr)
    event = {
        "ts": now_utc(),
        "kind": kind,
        "head": _git_at(root, "rev-parse", "--short", "HEAD"),
        "branch": _git_at(root, "rev-parse", "--abbrev-ref", "HEAD"),
        **fields,
    }
    events_path.parent.mkdir(parents=True, exist_ok=True)
    with events_path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event


def _load_events(events_path: Path, skip_corrupt: bool = False) -> list[dict]:
    if not events_path.exists():
        return []
    if not skip_corrupt:
        return [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    out: list[dict] = []
    for line in events_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def log_event(kind: str, **fields: object) -> dict:
    if EVENTS != ROOT / "reports" / "events.jsonl":
        return _write_event(EVENTS, ROOT, kind, redirected=False, **fields)
    lroot, redir = resolve_ledger_root(ROOT)
    return _write_event(lroot / "reports" / "events.jsonl", ROOT, kind, redirected=redir, **fields)


def read_events(skip_corrupt: bool = False) -> list[dict]:
    if EVENTS != ROOT / "reports" / "events.jsonl":
        return _load_events(EVENTS, skip_corrupt=skip_corrupt)
    lroot, _ = resolve_ledger_root(ROOT)
    return _load_events(lroot / "reports" / "events.jsonl", skip_corrupt=skip_corrupt)


def log_event_at(root: Path, kind: str, **fields: object) -> dict:
    if root.resolve() == ROOT.resolve():
        return log_event(kind, **fields)
    lroot, redir = resolve_ledger_root(root)
    return _write_event(lroot / "reports" / "events.jsonl", root, kind, redirected=redir, **fields)


def read_events_at(root: Path, skip_corrupt: bool = False) -> list[dict]:
    if root.resolve() == ROOT.resolve():
        return read_events(skip_corrupt=skip_corrupt)
    lroot, _ = resolve_ledger_root(root)
    return _load_events(lroot / "reports" / "events.jsonl", skip_corrupt=skip_corrupt)


def default_base_tag(wo: str, root: Path = ROOT) -> str:
    """config/gates.toml [harness] base_tag 패턴으로 기본 기준 태그 이름을 만든다."""
    pat = "{compact}-base"
    gates_path = root / "config" / "gates.toml"
    if gates_path.is_file():
        try:
            h = tomllib.loads(gates_path.read_text(encoding="utf-8")).get("harness", {})
            if isinstance(h, dict) and isinstance(h.get("base_tag"), str):
                pat = h["base_tag"]
        except Exception:
            pass
    return pat.format(compact=wo.lower().replace("-", ""), wo=wo)


def current_base_tag_record(events: list[dict], wo: str) -> dict | None:
    """원장에서 해당 WO 의 마지막 유효한 base_tag 기록을 반환한다."""
    rec: dict | None = None
    for e in events:
        if (
            isinstance(e, dict)
            and e.get("kind") == "base_tag"
            and e.get("wo") == wo
            and isinstance(e.get("tag"), str)
            and e["tag"].strip()
        ):
            rec = e
    return rec


def current_base_tag(events: list[dict], wo: str, root: Path = ROOT) -> tuple[str, str | None]:
    """해당 WO 의 현재 기준 태그와 기록된 커밋 sha 를 반환한다."""
    rec = current_base_tag_record(events, wo)
    if rec is not None:
        sha = rec.get("sha")
        return rec["tag"].strip(), (sha if isinstance(sha, str) else None)
    return default_base_tag(wo, root), None


def next_base_tag_name(cur_tag: str, pattern_base: str) -> str:
    """기준 태그 재발급 시 다음 이름(<패턴>-<N>)을 계산한다."""
    if cur_tag == pattern_base:
        return f"{pattern_base}-2"
    m = re.fullmatch(rf"{re.escape(pattern_base)}-([1-9]\d*)", cur_tag)
    if m:
        return f"{pattern_base}-{int(m.group(1)) + 1}"
    return f"{pattern_base}-2"


# 기존 원장의 구형 외부 검토 경로 키 호환용 (새 기록은 "remote" 로 통일)
LEGACY_REVIEW_ROUTE = "duet"

# WO-H213 r2/r3: 맥락 계보 · 세션 ID 정규화 · 패스트트랙 예외 공통 판정
FASTTRACK_PAIR = frozenset(("test_author", "implementer"))
SESSION_PREFIX_MIN = 8
_UUID_CHARS = frozenset("0123456789abcdef-")


def _nonempty_str(val: object) -> str | None:
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def normalize_session_id(val: object) -> str | None:
    """세션 ID 비교용 정규화(앞뒤 공백 제거 · 소문자)."""
    s = _nonempty_str(val)
    return s.lower() if s is not None else None


def _is_hex_uuid_chars(s: str) -> bool:
    """정규화 ID 가 16진 UUID 문자(0-9a-f, -)로만 이뤄졌는지 확인한다."""
    return bool(s) and all(ch in _UUID_CHARS for ch in s)


def same_session(s1: object, s2: object) -> bool:
    """정규화 후 같거나, 둘 다 16진 UUID 문자(0-9a-f, -)일 때 앞부분(8자 이상) 일치면 같은 세션."""
    n1 = normalize_session_id(s1)
    n2 = normalize_session_id(s2)
    if n1 is None or n2 is None:
        return False
    if n1 == n2:
        return True
    if not (_is_hex_uuid_chars(n1) and _is_hex_uuid_chars(n2)):
        return False
    short, long_ = (n1, n2) if len(n1) <= len(n2) else (n2, n1)
    return len(short) >= SESSION_PREFIX_MIN and long_.startswith(short)


def build_parent_map(
    events: list[dict],
    extra_edges: list[tuple[str, str]] | None = None,
) -> dict[str, set[str]]:
    """원장 전체의 부모 세션 연결을 정규화해 모은다."""
    parents: dict[str, set[str]] = {}
    for e in events:
        if not isinstance(e, dict):
            continue
        kind = e.get("kind")
        child: str | None = None
        parent: str | None = None
        if kind == "role_session":
            child = normalize_session_id(e.get("session"))
            parent = normalize_session_id(e.get("parent"))
        elif kind == "review_run":
            child = normalize_session_id(e.get("reviewer_session"))
            parent = normalize_session_id(e.get("reviewer_parent"))
        if child is not None and parent is not None:
            parents.setdefault(child, set()).add(parent)
    if extra_edges:
        for raw_child, raw_parent in extra_edges:
            child = normalize_session_id(raw_child)
            parent = normalize_session_id(raw_parent)
            if child is not None and parent is not None:
                parents.setdefault(child, set()).add(parent)
    return parents


def session_lineage(session_id: str, parent_map: dict[str, set[str]]) -> set[str]:
    """자기 자신과 모든 조상 세션을 모은다. 순환은 visited 로 끊는다."""
    start = normalize_session_id(session_id)
    if start is None:
        return set()
    visited: set[str] = set()
    stack = [start]
    while stack:
        cur = stack.pop()
        if cur in visited:
            continue
        visited.add(cur)
        for node, node_parents in parent_map.items():
            if not same_session(cur, node):
                continue
            for parent in node_parents:
                norm_parent = normalize_session_id(parent)
                if norm_parent is not None and norm_parent not in visited:
                    stack.append(norm_parent)
    return visited


def shares_context(s1: str, s2: str, parent_map: dict[str, set[str]]) -> bool:
    """두 세션의 계보(자기 + 조상)가 겹치는지 판정한다."""
    l1 = session_lineage(s1, parent_map)
    l2 = session_lineage(s2, parent_map)
    return any(same_session(a, b) for a in l1 for b in l2)


def sessions_by_wo(events: list[dict]) -> dict[str, dict[str, set[str]]]:
    """원장에서 WO 별 · 역할별 세션 ID 집합을 모은다."""
    out: dict[str, dict[str, set[str]]] = {}
    for e in events:
        if not isinstance(e, dict):
            continue
        kind = e.get("kind")
        if kind == "role_session":
            wo_id = _nonempty_str(e.get("wo"))
            role_name = _nonempty_str(e.get("role"))
            sess_id = _nonempty_str(e.get("session"))
            if wo_id is not None and role_name is not None and sess_id is not None:
                out.setdefault(wo_id, {}).setdefault(role_name, set()).add(sess_id)
        elif kind == "review_run":
            wo_id = _nonempty_str(e.get("wo"))
            sess_id = _nonempty_str(e.get("reviewer_session"))
            if wo_id is not None and sess_id is not None:
                role_name = _nonempty_str(e.get("reviewer_role")) or "reviewer"
                out.setdefault(wo_id, {}).setdefault(role_name, set()).add(sess_id)
    return out


def last_wo_classes(events: list[dict]) -> dict[str, tuple[object, object]]:
    """원장 순서대로 각 WO 의 마지막 wo_class (tier, risk) 를 구한다."""
    classes: dict[str, tuple[object, object]] = {}
    for e in events:
        if not isinstance(e, dict) or e.get("kind") != "wo_class":
            continue
        wo_id = _nonempty_str(e.get("wo"))
        if wo_id is not None:
            classes[wo_id] = (e.get("tier"), e.get("risk"))
    return classes


def is_fasttrack_exempt(
    r1: str,
    r2: str,
    wo: str,
    events: list[dict],
    fasttrack_advisory: bool,
) -> bool:
    """패스트트랙 예외(test_author↔implementer, 마지막 분류 T3 또는 T2·low) 여부."""
    if not fasttrack_advisory:
        return False
    if frozenset((r1, r2)) != FASTTRACK_PAIR:
        return False
    wo_id = _nonempty_str(wo)
    if wo_id is None:
        return False
    cls = last_wo_classes(events).get(wo_id)
    if cls is None:
        return False
    tier, risk = cls
    return tier == "T3" or (tier == "T2" and risk == "low")


def is_harness_dev_repo(root: Path) -> bool:
    """하네스 개발 저장소 표식(public/export.toml + scripts/export_public.py) 확인."""
    return (root / "public" / "export.toml").is_file() and (root / "scripts" / "export_public.py").is_file()


def resolve_fasttrack_advisory(raw: object, root: Path = ROOT) -> tuple[bool, str | None]:
    """fasttrack_advisory 설정값을 (활성 여부, 오류 메시지)로 판정한다."""
    if raw is None or raw is False or raw == "off":
        return False, None
    if raw is True or raw == "all":
        return True, None
    if raw == "harness_dev":
        return is_harness_dev_repo(root), None
    return False, f"roles.toml [separation] fasttrack_advisory 값이 올바르지 않다: {raw!r}"


def wo_test_lock_indices(
    events: list[dict],
    wo: str,
    *,
    after_first_wo_for_legacy: bool = False,
) -> list[int]:
    """해당 WO 에 적용되는 test_lock 이벤트의 인덱스를 돌려준다 (WO-H214 R5-5).

    wo 가 비어 있지 않은 문자열로 적힌 test_lock 이 등장하기 전(옛 원장 구간)의 wo 없는
    test_lock 은 모든 WO 에 적용된다. 한 번이라도 wo 있는 test_lock 이 나온 뒤에는
    wo 없는 test_lock 을 무시하고, wo 가 일치하는 잠금만 센다.
    """
    first_wo_idx = (
        next((i for i, e in enumerate(events) if isinstance(e, dict) and e.get("wo") == wo), len(events))
        if after_first_wo_for_legacy
        else -1
    )
    seen_scoped = False
    indices: list[int] = []
    for idx, e in enumerate(events):
        if not isinstance(e, dict) or e.get("kind") != "test_lock":
            continue
        raw_wo = e.get("wo")
        if isinstance(raw_wo, str) and raw_wo.strip():
            seen_scoped = True
            if raw_wo.strip() == wo:
                indices.append(idx)
        elif (raw_wo is None or (isinstance(raw_wo, str) and not raw_wo.strip())) and not seen_scoped:
            if not after_first_wo_for_legacy or idx > first_wo_idx:
                indices.append(idx)
    return indices


def review_scope(
    events: list[dict],
    review_idx: int,
    wo: str,
    lock_indices: list[int] | None = None,
    *,
    slice_id: str | None = None,
) -> str:
    """review_run 의 대상 범위('tests' | 'impl')를 반환한다 (WO-H214 R5-4 · R6-2).

    scope 가 명시돼 있으면 그대로 쓰고, 없으면 review_idx 앞의 마지막 test_lock 뒤부터
    review_idx 사이에 같은 WO · role=implementer · purpose=verdict 인 gate_run
    (슬라이스가 기록돼 있으면 같은 슬라이스)이 있는지 확인해 'impl' / 'tests' 로 추론한다.
    """
    ev = events[review_idx]
    raw_scope = ev.get("scope") if isinstance(ev, dict) else None
    if raw_scope in ("tests", "impl"):
        return raw_scope
    locks = wo_test_lock_indices(events, wo) if lock_indices is None else lock_indices
    prior_locks = [li for li in locks if li < review_idx]
    if not prior_locks:
        return "tests"
    last_lock = prior_locks[-1]
    eff_slice = _nonempty_str(slice_id)
    if eff_slice is None and isinstance(ev, dict):
        eff_slice = _nonempty_str(ev.get("slice"))
    for e in events[last_lock + 1 : review_idx]:
        if (
            not isinstance(e, dict)
            or e.get("kind") != "gate_run"
            or e.get("wo") != wo
            or e.get("role") != "implementer"
            or e.get("purpose") != "verdict"
        ):
            continue
        ev_slice = _nonempty_str(e.get("slice"))
        if eff_slice is not None and ev_slice is not None and ev_slice != eff_slice:
            continue
        return "impl"
    return "tests"
