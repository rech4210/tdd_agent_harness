"""Opt-in pytest 플러그인: HARNESS_TEST_PRIORITY_FILE 계획에 따라 테스트 수집 순서를 앞당긴다 (WO-H291).

이 플러그인은 기본 판정 게이트 경로(run_gates.py 기본 실행)에는 절대 주입되지 않으며,
명시적 opt-in 실행(--fast-order, adapter.run_priority_pytest, test_priority.py run)에서만 사용된다.
격리를 위해 전용 플러그인 디렉터리(adapters/python/pytest_plugins/)에 단독 배치하고
PYTHONPATH 끝에 추가(append)하므로 사용자 프로젝트 모듈(imports · adapter · setup_env 등)을 가리지 않는다.
python -I / -E 등 PYTHONPATH 를 무시하는 격리 인터프리터 실행에서는 어댑터가 플러그인 주입을 건너뛴다.

동작 규칙:
- HARNESS_TEST_PRIORITY_FILE 환경변수가 없거나 비어 있거나 파일을 읽을 수 없거나 JSON 이 잘못되었으면 완전히 no-op.
- 정렬 순서:
    1) Tier 1 (tier1_ids, 또는 tier1_ids/tier2_ids 미구분 시 priority_ids 전체)
    2) 계획에 아직 없는 변경 파일 소속 신규 테스트 (changed_files 매칭, 원래 수집 순서 보존)
    3) Tier 2 (tier2_ids)
    4) Tier 3 (나머지 전체, 원래 수집 순서 보존)
- 항목 수를 절대 줄이거나 중복시키지 않는 전단사(bijective) 순열만 수행한다.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

try:
    import pytest

    _hookimpl = pytest.hookimpl
except ImportError:  # pragma: no cover - pytest 없는 단위 테스트용 폴백
    def _hookimpl(**_kwargs: Any):  # type: ignore[misc]
        def _dec(fn):
            return fn
        return _dec


def _norm_id(raw: str) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def _dedup_norm_list(raw_list: Any, *, strip_slash: bool = False) -> list[str]:
    if not isinstance(raw_list, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw_list:
        if not isinstance(item, str):
            continue
        norm = _norm_id(item)
        if strip_slash:
            norm = norm.strip("/")
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _load_priority_plan() -> tuple[list[str], list[str], list[str]]:
    """(tier1_ids, tier2_ids, changed_files) 를 반환한다. 없거나 손상되면 빈 목록 3개."""
    plan_file = os.environ.get("HARNESS_TEST_PRIORITY_FILE", "").strip()
    if not plan_file:
        return [], [], []
    try:
        raw = json.loads(Path(plan_file).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return [], [], []
    if not isinstance(raw, dict):
        return [], [], []

    changed_files = _dedup_norm_list(raw.get("changed_files"), strip_slash=True)

    has_split_tiers = isinstance(raw.get("tier1_ids"), list) or isinstance(raw.get("tier2_ids"), list)
    if has_split_tiers:
        tier1_ids = _dedup_norm_list(raw.get("tier1_ids"))
        tier1_set = set(tier1_ids)
        tier2_raw = _dedup_norm_list(raw.get("tier2_ids"))
        tier2_ids = [pid for pid in tier2_raw if pid not in tier1_set]
        seen_all = tier1_set | set(tier2_ids)
        for pid in _dedup_norm_list(raw.get("priority_ids")):
            if pid not in seen_all:
                seen_all.add(pid)
                tier2_ids.append(pid)
        return tier1_ids, tier2_ids, changed_files

    tier1_ids = _dedup_norm_list(raw.get("priority_ids"))
    return tier1_ids, [], changed_files


def _item_match_candidates(nodeid: str) -> tuple[list[str], list[str], str]:
    """pytest item.nodeid 에서 (정확 키 목록, 접미사 키 목록, bare 이름) 을 생성한다."""
    norm = _norm_id(nodeid)
    if not norm:
        return [], [], ""
    exact: list[str] = [norm]
    suffixes: list[str] = []
    parts = norm.split("::")
    bare = parts[-1] if parts else norm

    if len(parts) >= 2:
        file_part = parts[0]
        mod_path = file_part[:-3] if file_part.endswith(".py") else file_part
        mod_dotted = mod_path.strip("/").replace("/", ".")
        mod_base = mod_dotted.rsplit(".", 1)[-1] if mod_dotted else ""

        if mod_dotted:
            if len(parts) == 2:
                junit_key = f"{mod_dotted}::{parts[1]}"
                if junit_key not in exact:
                    exact.append(junit_key)
            else:
                cls_dotted = ".".join(p for p in parts[1:-1] if p)
                junit_key = f"{mod_dotted}.{cls_dotted}::{parts[-1]}" if cls_dotted else f"{mod_dotted}::{parts[-1]}"
                if junit_key not in exact:
                    exact.append(junit_key)

        for idx in range(1, len(parts) - 1):
            suf = "::".join(parts[idx:])
            if suf and suf not in suffixes:
                suffixes.append(suf)
        if len(parts) >= 3:
            cls_name = f"{parts[-2]}::{parts[-1]}"
            if cls_name not in suffixes:
                suffixes.append(cls_name)
        if mod_base:
            mod_suf = f"{mod_base}::{parts[-1]}"
            if mod_suf not in suffixes:
                suffixes.append(mod_suf)
    return exact, suffixes, bare


def _build_rank_maps(ids: list[str]) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    exact_map: dict[str, int] = {}
    suffix_map: dict[str, int] = {}
    bare_map: dict[str, int] = {}
    for rank, pid in enumerate(ids):
        exact_map.setdefault(pid, rank)
        if "::" in pid:
            suffix_map.setdefault(pid, rank)
        else:
            bare_map.setdefault(pid, rank)
    return exact_map, suffix_map, bare_map


def _match_rank(
    nodeid: str,
    exact_map: dict[str, int],
    suffix_map: dict[str, int],
    bare_map: dict[str, int],
) -> int | None:
    exact_keys, suffix_keys, bare = _item_match_candidates(nodeid)
    for k in exact_keys:
        if k in exact_map:
            return exact_map[k]
    for k in suffix_keys:
        if k in suffix_map:
            return suffix_map[k]
    if bare and bare in bare_map:
        return bare_map[bare]
    return None


def _matches_changed_file(item: Any, nodeid: str, changed_files: list[str]) -> bool:
    if not changed_files:
        return False
    candidates: list[str] = []
    norm_nid = _norm_id(nodeid)
    if norm_nid:
        file_part = norm_nid.split("::", 1)[0].strip("/")
        if file_part:
            candidates.append(file_part)
    raw_path = getattr(item, "path", None)
    if raw_path is not None:
        norm_p = _norm_id(str(raw_path)).strip("/")
        if norm_p and norm_p not in candidates:
            candidates.append(norm_p)
    if not candidates:
        return False
    fold = os.name == "nt"
    for cand in candidates:
        c = cand.lower() if fold else cand
        for cf in changed_files:
            t = cf.lower() if fold else cf
            if c == t or c.endswith("/" + t) or t.endswith("/" + c):
                return True
    return False


@_hookimpl(trylast=True)
def pytest_collection_modifyitems(items: list[Any]) -> None:
    if not items:
        return
    tier1_ids, tier2_ids, changed_files = _load_priority_plan()
    if not tier1_ids and not tier2_ids and not changed_files:
        return

    t1_exact, t1_suffix, t1_bare = _build_rank_maps(tier1_ids)
    t2_exact, t2_suffix, t2_bare = _build_rank_maps(tier2_ids)

    tagged: list[tuple[int, int, int, Any]] = []
    for orig_idx, item in enumerate(items):
        nodeid = str(getattr(item, "nodeid", "") or "")
        t1_rank = _match_rank(nodeid, t1_exact, t1_suffix, t1_bare)
        if t1_rank is not None:
            tagged.append((0, t1_rank, orig_idx, item))
            continue
        t2_rank = _match_rank(nodeid, t2_exact, t2_suffix, t2_bare)
        if t2_rank is not None:
            tagged.append((2, t2_rank, orig_idx, item))
            continue
        if _matches_changed_file(item, nodeid, changed_files):
            tagged.append((1, 0, orig_idx, item))
        else:
            tagged.append((3, 0, orig_idx, item))

    tagged.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
    items[:] = [entry[3] for entry in tagged]
