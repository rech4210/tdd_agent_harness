"""상태 판정기 · 위임/종료 강제 (WO-H45).

슬라이스의 생명주기 상태(stage)를 git 태그 · 이벤트 · 설정에서 결정하고,
위임(--check delegate) 및 종료(--check close) 전 필수 증거를 검증한다.

사용:
  python harness/step.py --slice <ID> [--json]
  python harness/step.py --slice <ID> --check delegate [--json]
  python harness/step.py --slice <ID> --check close [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from events import (
    ROOT,
    current_base_tag_record,
    ledger_root,
    next_base_tag_name,
    read_events,
    review_scope,
    wo_test_lock_indices,
)
from paths import ASSIGNMENTS, GATES, SLICES, cache_root, is_case_insensitive_fs as _is_case_insensitive_fs
try:
    from harness import textio
except ImportError:  # harness/ 를 sys.path 에 두고 실행할 때
    import textio


def _git_at(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return _git_at(ROOT, *args)


def parse_ts(val: Any) -> datetime | None:
    if not val or not isinstance(val, str):
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
    except Exception:
        return None
    # datetime.min(naive) 과 비교하므로 UTC naive 로 맞춘다 (WO-H45 리드 보정, C13)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def get_harness_settings() -> dict:
    if GATES.is_file():
        try:
            return tomllib.loads(GATES.read_text(encoding="utf-8")).get("harness", {})
        except Exception:
            return {}
    return {}


VALID_TIERS = {"T1", "T2", "T3"}
VALID_RISKS = {"low", "medium", "high"}
RISK_ORDER = {"low": 0, "medium": 1, "high": 2}
VALID_BASES = {"prospective", "retrospective"}


def _wait_guidance(stage: str, wo: str, decisions_arg: str = "<결정 수>") -> str:
    """위임 승인(한 줄, 사람 대기 0) / 직접 사람 승인(실제 대기 측정) 두 갈래 안내."""
    return (
        f"위임 승인(사람 대기 0): python harness/mark.py wait-end {stage} --wo {wo} --decisions {decisions_arg} --delegated | "
        f"직접 사람 승인(실제 대기 측정): python harness/mark.py wait-start {stage} --wo {wo} ; "
        f"python harness/mark.py wait-end {stage} --wo {wo} --decisions {decisions_arg}"
    )


def _doc_audit_cmd(target: str) -> str:
    """문서 감사 안내 명령 (WO-H247). 사용자나 다음 리드가 문서를 믿고 움직이기 직전 단계에서만 보인다."""
    return f"python adapters/tools/review_run.py --agent <에이전트> --doc-audit {target} --cwd . --out <저장소 밖 결과.md>"


def _resolve_c9_risk(raw_slice_risk: object, wo_cls: dict[str, str] | None) -> str:
    """C9 위험도 판정: slices.toml 과 prospective 분류 중 더 높은 위험도, 미분류·알 수 없음이면 high."""
    if raw_slice_risk is not None and not (isinstance(raw_slice_risk, str) and raw_slice_risk in RISK_ORDER):
        return "high"
    candidates: list[str] = []
    if isinstance(raw_slice_risk, str) and raw_slice_risk in RISK_ORDER:
        candidates.append(raw_slice_risk)
    if (
        isinstance(wo_cls, dict)
        and wo_cls.get("basis") == "prospective"
        and wo_cls.get("risk") in RISK_ORDER
    ):
        candidates.append(wo_cls["risk"])
    if not candidates:
        return "high"
    return max(candidates, key=lambda r: RISK_ORDER[r])


def get_wo_class(events: list[dict], wo: str) -> dict[str, str] | None:
    last_prospective = None
    last_retrospective = None
    for e in events:
        if not isinstance(e, dict) or e.get("kind") != "wo_class" or e.get("wo") != wo:
            continue
        by = e.get("confirmed_by")
        if not isinstance(by, str) or not by.strip():
            continue
        tier = e.get("tier")
        risk = e.get("risk")
        basis = e.get("basis")
        if tier not in VALID_TIERS or risk not in VALID_RISKS or basis not in VALID_BASES:
            continue
        item = {"tier": str(tier), "risk": str(risk), "basis": str(basis)}
        if basis == "prospective":
            last_prospective = item
        elif basis == "retrospective":
            last_retrospective = item
    if last_prospective is not None:
        return last_prospective
    return last_retrospective


def is_verdict_run(e: dict, wo: str, slice_id: str) -> bool:
    if not isinstance(e, dict) or e.get("kind") != "gate_run":
        return False
    if e.get("role") != "implementer":
        return False
    if e.get("wo") != wo:
        return False
    if "slice" in e and e.get("slice") is not None and e.get("slice") != slice_id:
        return False
    if "purpose" in e:
        return e.get("purpose") == "verdict"
    return not e.get("only")


def get_human_minutes(events: list[dict], wo: str) -> float | None:
    open_: dict[str, datetime] = {}
    total = 0.0
    pairs = 0
    for e in events:
        if not isinstance(e, dict) or e.get("wo") != wo:
            continue
        kind = e.get("kind")
        stage = e.get("stage")
        if not stage:
            continue
        if kind == "human_start":
            dt = parse_ts(e.get("ts"))
            if dt:
                open_[stage] = dt
        elif kind == "human_end" and stage in open_:
            start_t = open_.pop(stage)
            dt = parse_ts(e.get("ts"))
            if dt:
                total += (dt - start_t).total_seconds() / 60
                pairs += 1
    if pairs == 0:
        return None
    return round(total, 1)


def is_case_insensitive_fs(base: Path = ROOT) -> bool:
    return _is_case_insensitive_fs(base)


def _load_required_gate_ids() -> set[str]:
    if not GATES.is_file():
        return set()
    try:
        doc = tomllib.loads(GATES.read_text(encoding="utf-8"))
    except Exception:
        return set()
    gates = doc.get("gate", [])
    if not isinstance(gates, list):
        return set()
    return {
        g["id"].strip()
        for g in gates
        if isinstance(g, dict) and isinstance(g.get("id"), str) and g["id"].strip()
    }


def _load_mutation_gate_ids() -> set[str]:
    if not GATES.is_file():
        return {"G6"}
    try:
        doc = tomllib.loads(GATES.read_text(encoding="utf-8"))
    except Exception:
        return {"G6"}
    gates = doc.get("gate", [])
    if not isinstance(gates, list):
        return {"G6"}
    ids = {
        g["id"].strip()
        for g in gates
        if isinstance(g, dict)
        and g.get("kind") == "mutation"
        and isinstance(g.get("id"), str)
        and g["id"].strip()
    }
    return ids if ids else {"G6"}


def _shas_match(a: object, b: object) -> bool:
    if not (isinstance(a, str) and isinstance(b, str)):
        return False
    sa = a.strip().lower()
    sb = b.strip().lower()
    if not (re.fullmatch(r"[0-9a-f]{7,40}", sa) and re.fullmatch(r"[0-9a-f]{7,40}", sb)):
        return False
    return sa == sb or sa.startswith(sb) or sb.startswith(sa)


def _pid_alive(pid: object) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    if sys.platform == "win32":
        if pid > 0xFFFFFFFF:
            return False
        try:
            import ctypes
            from ctypes import wintypes
            process_query_limited = 0x1000
            still_active = 259
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = kernel32.OpenProcess(process_query_limited, False, pid)
            if not handle:
                return ctypes.get_last_error() == 5
            try:
                exit_code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == still_active
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, ValueError, OSError):
        return False


def _load_slice_assigned(slice_id: str, wo: str) -> dict[str, str]:
    if not ASSIGNMENTS.is_file():
        return {}
    try:
        doc = tomllib.loads(ASSIGNMENTS.read_text(encoding="utf-8"))
    except Exception:
        return {}
    slice_tbl = doc.get("slice")
    if not isinstance(slice_tbl, dict):
        return {}
    entry = slice_tbl.get(slice_id)
    if not isinstance(entry, dict) and wo and wo != slice_id:
        entry = slice_tbl.get(wo)
    if not isinstance(entry, dict):
        for scfg in slice_tbl.values():
            if isinstance(scfg, dict) and scfg.get("wo") == wo:
                entry = scfg
                break
    if not isinstance(entry, dict):
        return {}
    meta_keys = {"status", "reason", "review_route", "wo"}
    return {
        k: v.strip()
        for k, v in entry.items()
        if k not in meta_keys and isinstance(v, str) and v.strip()
    }


def _resolve_preview_status(
    events: list[dict],
    wo: str,
    slice_id: str,
    required_gates: set[str],
) -> dict[str, Any] | None:
    """HW-44: 빠른 게이트 + impl 검토가 같은 코드 커밋에서 통과하고 G6 미완료일 때 미리 보기 상태를 계산한다."""
    mutation_gates = _load_mutation_gate_ids()
    fast_required = required_gates - mutation_gates
    if not fast_required:
        return None
    lock_indices = wo_test_lock_indices(events, wo)
    if not lock_indices:
        return None
    last_lock_idx = lock_indices[-1]

    def _allowed_diff_path(path: str) -> bool:
        return path.startswith("reports/") or path == "docs/HANDOFF.md"

    head_match_cache: dict[str, bool] = {}
    p_hd_ref = git("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    full_head = p_hd_ref.stdout.strip().lower() if p_hd_ref.returncode == 0 else ""

    def _head_matches_commit(target_sha: object) -> bool:
        sha_s = target_sha.strip().lower() if isinstance(target_sha, str) else ""
        if not full_head or not re.fullmatch(r"[0-9a-f]{7,40}", sha_s):
            return False
        if sha_s in head_match_cache:
            return head_match_cache[sha_s]
        p_th = git("rev-parse", "--verify", "--quiet", sha_s + "^{commit}")
        if p_th.returncode != 0:
            head_match_cache[sha_s] = False
            return False
        full_t = p_th.stdout.strip().lower()
        if not full_t.startswith(sha_s):
            head_match_cache[sha_s] = False
            return False
        if full_t == full_head:
            head_match_cache[sha_s] = True
            return True
        p_rd = git("-c", "diff.renames=false", "diff", "--no-renames", "--name-only", "-z", full_t, full_head)
        if p_rd.returncode != 0:
            head_match_cache[sha_s] = False
            return False
        changed = [ln for ln in p_rd.stdout.split("\0") if ln]
        ok = all(_allowed_diff_path(c) for c in changed)
        head_match_cache[sha_s] = ok
        return ok

    # HEAD 와 코드가 동일한 모든 커밋을 하나의 판정 범위로 묶어 최신 실패가 과거 성공을 덮도록 한다 (r2 S4)
    head_gates: dict[str, tuple[bool, int, dict, str]] = {}
    head_failed_mutation = False
    for idx in range(last_lock_idx + 1, len(events)):
        e = events[idx]
        if not isinstance(e, dict) or e.get("kind") != "gate_run":
            continue
        if e.get("role") != "implementer" or e.get("wo") != wo:
            continue
        if "slice" in e and e.get("slice") is not None and e.get("slice") != slice_id:
            continue
        if e.get("purpose") == "speculative":
            continue
        cand = e.get("candidate_digest")
        if isinstance(cand, str) and cand.strip():
            continue
        t_sha = e.get("target_sha")
        if not (isinstance(t_sha, str) and re.fullmatch(r"[0-9a-fA-F]{7,40}", t_sha.strip())):
            continue
        sha = t_sha.strip().lower()
        if not _head_matches_commit(sha):
            continue
        gates_map = e.get("gates")
        if isinstance(gates_map, dict) and gates_map:
            gate_entries = list(gates_map.items())
        elif isinstance(e.get("only"), list) and e["only"]:
            gate_entries = [(g, e.get("passed") is True) for g in e["only"] if isinstance(g, str) and g]
        else:
            continue
        for gid, val in gate_entries:
            if not isinstance(gid, str) or not gid.strip():
                continue
            gid_s = gid.strip()
            gate_ok = (e.get("passed") is True) and (val is not False)
            head_gates[gid_s] = (gate_ok, idx, e, sha)
            if gid_s in mutation_gates and not gate_ok:
                head_failed_mutation = True

    if head_failed_mutation:
        return None
    if not fast_required.issubset(head_gates.keys()):
        return None
    if not all(head_gates[g][0] is True for g in fast_required):
        return None
    by_idx = {head_gates[g][1]: head_gates[g][2] for g in fast_required}
    if any(verdict_artifact_problem(ev, wo, slice_id, allow_only_scope=True) is not None for ev in by_idx.values()):
        return None
    matched_sha = max((head_gates[g] for g in fast_required), key=lambda info: info[1])[3]

    impl_reviews = [
        events[idx]
        for idx in range(last_lock_idx + 1, len(events))
        if isinstance(events[idx], dict)
        and events[idx].get("kind") == "review_run"
        and events[idx].get("wo") == wo
        and review_scope(events, idx, wo, lock_indices, slice_id=slice_id) == "impl"
    ]
    matching_reviews = [rv for rv in impl_reviews if _head_matches_commit(rv.get("head"))]
    if not matching_reviews:
        return None
    last_rv = matching_reviews[-1]
    if type(last_rv.get("contract_defects")) is not int or last_rv.get("contract_defects") != 0:
        return None

    state = "ready_no_g6"
    label = "써 볼 수 있음 (변이 검사 결과 없음)"
    g6_file = cache_root(ROOT) / "g6_running.json"
    if g6_file.is_file():
        try:
            g6_rec = json.loads(g6_file.read_text(encoding="utf-8"))
        except Exception:
            g6_rec = None
        if (
            isinstance(g6_rec, dict)
            and g6_rec.get("wo") == wo
            and g6_rec.get("slice") in (None, slice_id)
            and _shas_match(g6_rec.get("target_sha"), matched_sha)
            and _pid_alive(g6_rec.get("pid"))
        ):
            state = "verifying"
            label = "써 볼 수 있음 (검증 중 — G6 실행 중)"

    return {
        "state": state,
        "label": label,
        "target_sha": matched_sha,
        "fast_gates": sorted(fast_required),
        "notice": "완료 전에는 병합 · 공개 · 배포하지 않는다",
    }


def _resolve_composite_verdict(
    events: list[dict],
    wo: str,
    slice_id: str,
    required_gates: set[str],
) -> tuple[int, list[dict]] | None:
    if not required_gates:
        return None
    lock_indices = wo_test_lock_indices(events, wo)
    if not lock_indices:
        return None
    last_lock_idx = lock_indices[-1]

    per_sha_gates: dict[str, dict[str, tuple[bool, int, dict]]] = {}
    for idx in range(last_lock_idx + 1, len(events)):
        e = events[idx]
        if not isinstance(e, dict) or e.get("kind") != "gate_run":
            continue
        if e.get("role") != "implementer" or e.get("wo") != wo:
            continue
        if "slice" in e and e.get("slice") is not None and e.get("slice") != slice_id:
            continue
        if e.get("purpose") == "speculative":
            continue
        cand = e.get("candidate_digest")
        if isinstance(cand, str) and cand.strip():
            continue
        t_sha = e.get("target_sha")
        if not (isinstance(t_sha, str) and re.fullmatch(r"[0-9a-fA-F]{7,40}", t_sha.strip())):
            continue
        sha = t_sha.strip().lower()
        gates_map = e.get("gates")
        if isinstance(gates_map, dict) and gates_map:
            gate_entries = list(gates_map.items())
        elif e.get("passed") is False and isinstance(e.get("only"), list) and e["only"]:
            gate_entries = [(g, False) for g in e["only"] if isinstance(g, str) and g]
        else:
            continue
        gmap = per_sha_gates.setdefault(sha, {})
        for gid, val in gate_entries:
            if not isinstance(gid, str) or not gid.strip():
                continue
            gate_ok = (e.get("passed") is True) and (val is not False)
            gmap[gid.strip()] = (gate_ok, idx, e)

    best: tuple[int, list[dict]] | None = None
    for gmap in per_sha_gates.values():
        if not required_gates.issubset(gmap.keys()):
            continue
        if not all(gmap[g][0] is True for g in required_gates):
            continue
        by_idx = {gmap[g][1]: gmap[g][2] for g in required_gates}
        comp_evs = [by_idx[i] for i in sorted(by_idx)]
        comp_idx = max(by_idx)
        if best is None or comp_idx > best[0]:
            best = (comp_idx, comp_evs)
    return best


def _resolve_final_verdict(
    events: list[dict],
    wo: str,
    slice_id: str,
    required_gates: set[str],
) -> tuple[bool, int, list[dict], dict | None]:
    """원장에서 슬라이스의 최종 판정(단일 실행 또는 합성 판정 중 더 뒤에 완성된 것)을 구한다."""
    last_verdict_idx = -1
    last_verdict: dict | None = None
    for idx, e in enumerate(events):
        if is_verdict_run(e, wo, slice_id):
            last_verdict_idx = idx
            last_verdict = e

    comp_res = _resolve_composite_verdict(events, wo, slice_id, required_gates)
    if comp_res is not None and comp_res[0] > last_verdict_idx:
        comp_events = comp_res[1]
        return True, comp_res[0], comp_events, comp_events[-1]
    if last_verdict is not None:
        return False, last_verdict_idx, [last_verdict], last_verdict
    return False, -1, [], None


def _mutant_label(rec: dict) -> str:
    """변이 레코드에서 구체적 식별자를 뽑는다. 없으면 빈 문자열(자리표시자 금지)."""
    if not isinstance(rec, dict):
        return ""
    mid = rec.get("id")
    if isinstance(mid, str) and mid.strip():
        return mid.strip()
    raw_f = rec.get("file")
    raw_fn = rec.get("func")
    f = raw_f.strip() if isinstance(raw_f, str) else ""
    fn = raw_fn.strip() if isinstance(raw_fn, str) else ""
    if f or fn:
        return f"{f}:{fn}".strip(":")
    return ""


def _validate_survived_records(raw_recs: object, surv: int) -> tuple[bool, list[dict]]:
    """surv > 0 일 때 모든 항목이 중복 없는 유효 식별자를 가진 dict 이고 len >= surv 일 때만 True."""
    if surv <= 0 or not isinstance(raw_recs, list):
        return False, []
    if len(raw_recs) < surv:
        return False, []
    valid: list[dict] = []
    seen_labels: set[str] = set()
    for r in raw_recs:
        if not isinstance(r, dict):
            return False, []
        lbl = _mutant_label(r)
        if not lbl or lbl in seen_labels:
            return False, []
        seen_labels.add(lbl)
        valid.append(r)
    return True, valid


def _read_g6_survived_records(ev: dict, lroot: Path, surv: int) -> tuple[bool, list[dict]]:
    rf = ev.get("run_file")
    if not (isinstance(rf, str) and rf and "\\" not in rf and not rf.startswith("/")):
        return False, []
    p = lroot / rf
    try:
        resolved = p.resolve()
        if not (resolved.is_relative_to(lroot.resolve()) and resolved.is_file()):
            return False, []
        doc = json.loads(resolved.read_text(encoding="utf-8"))
    except Exception:
        return False, []
    if not isinstance(doc, dict):
        return False, []
    gates_list = doc.get("gates")
    if not isinstance(gates_list, list):
        return False, []
    for g in gates_list:
        if not isinstance(g, dict):
            continue
        if g.get("id") == "G6" or isinstance(g.get("mutation"), dict):
            return _validate_survived_records(g.get("survived_records"), surv)
    return False, []


_RUN_SEQ_RE = re.compile(r"^(.*?)(?:-([1-9]\d*))?$")


def _run_file_sort_key(path: Path) -> tuple[str, int, str]:
    """<base>.json -> 1, <base>-2.json -> 2, <base>-10.json -> 10 순으로 시간순 정렬한다."""
    m = _RUN_SEQ_RE.match(path.stem)
    if m and m.group(2):
        return (m.group(1), int(m.group(2)), path.name)
    return (path.stem, 1, path.name)


def _load_other_wo_survived_keys(
    lroot: Path,
    exclude_ids: set[str],
) -> set[tuple[str, str, str, str]]:
    """다른 WO/슬라이스의 유효한 통과 구현 G6 최신 실행(suspicious=0, 비모호, 해시 있음)에서 생존한 변이 키 집합."""
    latest_by_unit: dict[tuple[str, str], set[tuple[str, str, str, str]]] = {}
    runs_dir = lroot / "reports" / "runs"
    if not runs_dir.is_dir():
        return set()
    for rf in sorted(runs_dir.glob("*.json"), key=_run_file_sort_key):
        try:
            doc = json.loads(rf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(doc, dict):
            continue
        if doc.get("role") != "implementer" or doc.get("passed") is not True:
            continue
        r_wo = str(doc.get("wo") or "").strip()
        r_slice = str(doc.get("slice") or "").strip()
        if not r_wo or r_wo in exclude_ids or (r_slice and r_slice in exclude_ids):
            continue
        gates = doc.get("gates")
        if not isinstance(gates, list):
            continue
        g6 = next(
            (g for g in gates if isinstance(g, dict) and (g.get("id") == "G6" or isinstance(g.get("mutation"), dict))),
            None,
        )
        if not isinstance(g6, dict) or g6.get("passed") is not True:
            continue
        mut = g6.get("mutation")
        if not isinstance(mut, dict):
            continue
        if "suspicious" in mut and not (type(mut["suspicious"]) is int and mut["suspicious"] == 0):
            continue
        raw_recs = g6.get("survived_records")
        unit = (r_wo, r_slice)
        unit_keys: set[tuple[str, str, str, str]] = set()
        if isinstance(raw_recs, list):
            counts: dict[tuple[str, str, str], int] = {}
            entries: list[tuple[tuple[str, str, str], str]] = []
            for rec in raw_recs:
                if not isinstance(rec, dict):
                    continue
                f = rec.get("file")
                fn = rec.get("func")
                sig = rec.get("change_sig")
                bhash = rec.get("func_body_hash")
                if all(isinstance(x, str) and x.strip() for x in (f, fn, sig)):
                    ck = (f, fn, sig)
                    counts[ck] = counts.get(ck, 0) + 1
                    entries.append((ck, bhash.strip() if isinstance(bhash, str) else ""))
            for (f, fn, sig), bhash in entries:
                if counts[(f, fn, sig)] == 1 and bhash:
                    unit_keys.add((f, fn, sig, bhash))
        # 최신 통과 G6 실행으로 덮어쓴다(생존 0개면 이전 생존 키 해제)
        latest_by_unit[unit] = unit_keys
    if not latest_by_unit:
        return set()
    return set().union(*latest_by_unit.values())


def _is_prior_other_wo_survivor(
    rec: dict,
    exclude_ids: set[str],
    other_keys_cache: list[set[tuple[str, str, str, str]] | None],
    lroot: Path,
) -> bool:
    """run_gates.py 의 status=seen_before 가 실제로 다른 WO/슬라이스의 최신 통과 구현 G6 에서 생존했는지 검증."""
    if rec.get("status") != "seen_before":
        return False
    f = rec.get("file")
    fn = rec.get("func")
    sig = rec.get("change_sig")
    bhash = rec.get("func_body_hash")
    if not all(isinstance(x, str) and x.strip() for x in (f, fn, sig, bhash)):
        return False
    if other_keys_cache[0] is None:
        other_keys_cache[0] = _load_other_wo_survived_keys(lroot, exclude_ids)
    return (f, fn, sig, bhash.strip()) in other_keys_cache[0]


def _verdict_mutation_info(
    verdict_events: list[dict],
    lroot: Path,
    *,
    wo: str = "",
    slice_id: str = "",
    exclude_ids: set[str] | None = None,
) -> dict[str, Any]:
    """최종 판정(합성 포함)의 G6 생존 변이 수와 survived_records 목록(새 생존 / 이전 WO 생존)을 추출한다."""
    empty: dict[str, Any] = {
        "survived": None,
        "has_records": False,
        "all_records": [],
        "new_survivors": [],
        "seen_before": [],
    }
    eff_exclude = {x.strip() for x in (wo, slice_id) if isinstance(x, str) and x.strip()}
    if exclude_ids:
        eff_exclude.update(x.strip() for x in exclude_ids if isinstance(x, str) and x.strip())
    for ev in reversed(verdict_events):
        if not isinstance(ev, dict):
            continue
        surv: int | None = None
        has_records = False
        all_records: list[dict] = []
        if "mutation_survived" in ev and type(ev["mutation_survived"]) is int:
            surv = max(0, ev["mutation_survived"])
            if surv > 0:
                has_records, all_records = _read_g6_survived_records(ev, lroot, surv)
        else:
            rf = ev.get("run_file")
            if isinstance(rf, str) and rf and "\\" not in rf and not rf.startswith("/"):
                p = lroot / rf
                try:
                    resolved = p.resolve()
                    if resolved.is_relative_to(lroot.resolve()) and resolved.is_file():
                        doc = json.loads(resolved.read_text(encoding="utf-8"))
                        if isinstance(doc, dict):
                            gates_list = doc.get("gates")
                            if isinstance(gates_list, list):
                                for g in gates_list:
                                    if not isinstance(g, dict):
                                        continue
                                    if g.get("id") == "G6" or isinstance(g.get("mutation"), dict):
                                        mut = g.get("mutation")
                                        if isinstance(mut, dict) and type(mut.get("survived")) is int:
                                            exc = mut.get("excluded", 0)
                                            if type(exc) is int:
                                                surv = max(0, mut["survived"] - exc)
                                        if surv is not None and surv > 0:
                                            has_records, all_records = _validate_survived_records(
                                                g.get("survived_records"), surv
                                            )
                                        break
                except Exception:
                    pass
        if surv is not None:
            other_keys_cache: list[set[tuple[str, str, str, str]] | None] = [None]
            new_survivors: list[dict] = []
            seen_before: list[dict] = []
            for r in all_records:
                if _is_prior_other_wo_survivor(r, eff_exclude, other_keys_cache, lroot):
                    seen_before.append(r)
                else:
                    new_survivors.append(r)
            return {
                "survived": surv,
                "has_records": has_records,
                "all_records": all_records,
                "new_survivors": new_survivors,
                "seen_before": seen_before,
            }
    return empty


def _find_closure_paths(slice_id: str, wo: str, lroot: Path) -> list[Path]:
    names = _unique_strs([f"{wo}-closure.md", f"{slice_id}-closure.md"])
    roots: list[Path] = []
    seen_roots: set[Path] = set()
    for r in (ROOT, lroot):
        try:
            rr = r.resolve()
        except OSError:
            rr = r
        if rr not in seen_roots:
            seen_roots.add(rr)
            roots.append(r)
    out: list[Path] = []
    for base in roots:
        for name in names:
            cand = base / "reports" / name
            if cand.is_file():
                out.append(cand)
    return out


def _read_closure_text(paths: list[Path]) -> str:
    chunks: list[str] = []
    for path in paths:
        try:
            chunks.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return "\n".join(chunks)


def _clean_reason_text(raw: str) -> str:
    s = raw.strip().strip("|").strip().strip("`").strip()
    if not s:
        return ""
    if re.fullmatch(r"<[^<>]+>", s):
        return ""
    if not re.search(r"[A-Za-z0-9가-힣]", s):
        return ""
    return s


_REASON_TIER1_RE = re.compile(r"(?:이유|사유|근거|reason|rationale)", re.I)
_REASON_TIER2_RE = re.compile(r"(?:설명|비고|explanation|description|note|comment)", re.I)
_REASON_TIER3_RE = re.compile(r"(?:판정|verdict)", re.I)
_MD_SEP_CELL_RE = re.compile(r"^:?-{3,}:?$")


def _split_md_table_row(line: str) -> list[str] | None:
    s = line.strip()
    if not s.startswith("|"):
        return None
    inner = s[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    cells = [c.strip() for c in re.split(r"(?<!\\)\|", inner)]
    return cells if len(cells) >= 2 else None


def _is_md_table_sep(cells: list[str] | None) -> bool:
    return bool(cells) and all(_MD_SEP_CELL_RE.fullmatch(c.strip()) for c in cells)


def _strip_cell_md(cell: str) -> str:
    s = re.sub(r"^[`*\s]+|[`*\s]+$", "", cell)
    s = re.sub(r"(?:\s*(?:\([^()|\n]*\)|\[[^\[\]|\n]*\]))+$", "", s)
    return re.sub(r"^[`*\s]+|[`*\s]+$", "", s)


def _reason_col_indices(header_cells: list[str]) -> list[int]:
    for pat_re in (_REASON_TIER1_RE, _REASON_TIER2_RE, _REASON_TIER3_RE):
        matches = [i for i, h in enumerate(header_cells) if pat_re.search(h)]
        if matches:
            return [matches[-1]]
    return []


def _line_has_mutant_reason(text: str, pat: re.Pattern[str]) -> bool:
    for m in pat.finditer(text):
        after = text[m.end():]
        # Optional closing markdown emphasis/backticks + optional (...) or [...] annotations (never crossing '|')
        after = re.sub(
            r"^(?:[`*'\"]+)?(?:\s*(?:\([^()|\n]*\)|\[[^\[\]|\n]*\]))*(?:[`*'\"]+)?\s*",
            "",
            after,
        )
        sep = re.match(r"^(?:[:—–→=]|->|-)\s*(.*)$", after)
        if not sep:
            continue
        if _clean_reason_text(sep.group(1)):
            return True
    return False


def _has_mutant_reason(closure_text: str, mutant_id: str) -> bool:
    """종료 기록에 해당 변이 ID 옆 한 줄 이유(빈 값·자리표시자·HTML 주석·자동 초안 제외)가 적혀 있는지 확인한다."""
    if not closure_text or not mutant_id:
        return False
    cleaned = re.sub(
        r"<!--.*?-->",
        lambda m: "\n" if "\n" in m.group(0) else "",
        closure_text,
        flags=re.S,
    )
    pat = re.compile(rf"(?<![A-Za-z0-9_./-]){re.escape(mutant_id)}(?![A-Za-z0-9_./-])")
    lines = cleaned.splitlines()
    table_reason_cols: list[int] | None = None
    in_headered_table = False
    i = 0
    while i < len(lines):
        line = lines[i]
        cells = _split_md_table_row(line)
        if cells is not None:
            # Skip auto-generated --closure-draft summary text
            if "위험 medium — 이유 누락" in line:
                i += 1
                continue
            # Detect table header followed by separator row
            next_cells = _split_md_table_row(lines[i + 1]) if (i + 1 < len(lines)) else None
            if _is_md_table_sep(next_cells):
                table_reason_cols = _reason_col_indices(cells)
                in_headered_table = True
                i += 2
                continue
            if _is_md_table_sep(cells):
                i += 1
                continue
            if in_headered_table:
                if table_reason_cols:
                    for cid_idx, cell in enumerate(cells):
                        if _strip_cell_md(cell) == mutant_id:
                            for r_idx in table_reason_cols:
                                if r_idx != cid_idx and r_idx < len(cells):
                                    if _clean_reason_text(cells[r_idx]):
                                        return True
                else:
                    # Key-value tables (e.g. | 조건 | 결과 |): allow "mutant_id: reason" within a single cell
                    for cell in cells:
                        if _line_has_mutant_reason(cell, pat):
                            return True
            else:
                # Headerless table row: mutant ID must be cell 0, and reason must be cell 1
                if _strip_cell_md(cells[0]) == mutant_id and len(cells) >= 2:
                    if _clean_reason_text(cells[1]):
                        return True
            i += 1
            continue
        # Non-table line resets table header tracking
        in_headered_table = False
        table_reason_cols = None
        if "위험 medium — 이유 누락" in line:
            i += 1
            continue
        if _line_has_mutant_reason(line, pat):
            return True
        i += 1
    return False


def _norm_rel(p: str) -> str:
    s = p.replace("\\", "/").strip()
    while s.startswith("./"):
        s = s[2:]
    return s.rstrip("/")


def _clean_doc_entry(raw: str) -> str:
    s = _norm_rel(raw)
    if s.endswith("/**"):
        s = s[:-3].rstrip("/")
    if not s or s in (".", "..", "*", "**") or s.startswith("/") or ".." in s.split("/"):
        return ""
    return s


def _slice_doc_entries(sid: str, scfg: dict, *, exclude_ids: set[str] | None = None) -> list[str]:
    """슬라이스 소유 명세 · 작업 지시서 경로 목록을 구한다 (HW-36)."""
    if not isinstance(scfg, dict):
        return []
    excluded = {x for x in (exclude_ids or set()) if isinstance(x, str) and x.strip()}
    out: list[str] = []
    for key in ("spec", "specs", "work_order", "work_orders"):
        val = scfg.get(key)
        if isinstance(val, str) and val.strip():
            cleaned = _clean_doc_entry(val)
            if cleaned:
                out.append(cleaned)
        elif isinstance(val, list):
            for x in val:
                if isinstance(x, str) and x.strip():
                    cleaned = _clean_doc_entry(x)
                    if cleaned:
                        out.append(cleaned)
    if sid and sid not in excluded:
        out.append(f"specs/{sid}")
        out.append(f"work_orders/{sid}.md")
    raw_wo = scfg.get("wo")
    other_wo = raw_wo.strip() if isinstance(raw_wo, str) and raw_wo.strip() else ""
    if other_wo and other_wo != sid and other_wo not in excluded:
        out.append(f"specs/{other_wo}")
        out.append(f"work_orders/{other_wo}.md")
    return _unique_strs(out)


def _path_matches_entry(rel: str, entry: str) -> bool:
    target = _norm_rel(entry.split("::", 1)[0])
    if target.endswith("/**"):
        target = target[:-3].rstrip("/")
    if not target:
        return False
    return rel == target or rel.startswith(target + "/")


def _is_lead_owned_path(path: str, tool_config_files: set[str] | frozenset[str] | None = None) -> bool:
    """주인 없는 경로 중 C6 에서 허용하는 lead · 사람 소유 경로인지 판별한다 (WO-H214 R2-5)."""
    if path in ("config/gates.toml", "config/test_lock.json"):
        return False
    if path.startswith(("reports/", "docs/", "scripts/", "config/")):
        return True
    extra = _adapter_tool_config_files(_load_adapter_safe()) if tool_config_files is None else tool_config_files
    if path == ".gitignore" or path in extra:
        return True
    if "/" not in path and path.endswith(".md") and len(path) > 3 and not path[0].isspace():
        return True
    return False


def _load_adapter_safe() -> object | None:
    try:
        import adapter_loader
        return adapter_loader.load_adapter()
    except Exception:
        return None


def _adapter_tool_config_files(adapter: object | None) -> set[str]:
    fn = getattr(adapter, "tool_config_files", None) if adapter is not None else None
    if not callable(fn):
        return set()
    try:
        raw = fn()
    except Exception:
        return set()
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return set()
    return {_norm_rel(x) for x in raw if isinstance(x, str) and _norm_rel(x)}


def _is_positive_number(val: Any) -> bool:
    return (
        val is not None
        and isinstance(val, (int, float))
        and not isinstance(val, bool)
        and val > 0
    )


def _verdict_aggregates(
    is_composite: bool,
    verdict_events: list[dict],
    final_verdict: dict | None,
) -> tuple[Any, Any, Any]:
    """최종 판정(단일 또는 합성)의 failed_cases · g0_violations · review_required 를 집계한다 (WO-H215 R1)."""
    if is_composite:
        fc_vals = [
            e.get("failed_cases")
            for e in verdict_events
            if isinstance(e.get("failed_cases"), (int, float)) and not isinstance(e.get("failed_cases"), bool)
        ]
        agg_failed_cases: Any = sum(fc_vals) if fc_vals else None
        g0_vals = [
            e.get("g0_violations")
            for e in verdict_events
            if isinstance(e.get("g0_violations"), (int, float)) and not isinstance(e.get("g0_violations"), bool)
        ]
        agg_g0_viol: Any = sum(g0_vals) if g0_vals else None
        agg_review_req_list: list[Any] = []
        for e in verdict_events:
            rr = e.get("review_required")
            if isinstance(rr, list):
                agg_review_req_list.extend(rr)
            elif rr:
                agg_review_req_list.append(rr)
        return agg_failed_cases, agg_g0_viol, agg_review_req_list
    if final_verdict is not None:
        return (
            final_verdict.get("failed_cases"),
            final_verdict.get("g0_violations"),
            final_verdict.get("review_required"),
        )
    return None, None, None


def _verdict_artifact_check(
    is_composite: bool,
    verdict_events: list[dict],
    final_verdict: dict | None,
    wo: str,
    slice_id: str,
) -> str | None:
    """최종 판정(단일 또는 합성)의 C1 산출물을 검사한다 (WO-H215 R1)."""
    if is_composite:
        if not verdict_events:
            return "합성 판정 구성 실행이 없습니다"
        for comp_ev in verdict_events:
            problem = verdict_artifact_problem(comp_ev, wo, slice_id, allow_only_scope=True)
            if problem:
                return problem
        return None
    if final_verdict is None:
        return "최종 판정 이벤트가 없습니다"
    return verdict_artifact_problem(final_verdict, wo, slice_id, allow_only_scope=False)


def _verdict_check_problem(
    is_composite: bool,
    verdict_events: list[dict],
    final_verdict: dict | None,
    wo: str,
    slice_id: str,
) -> str | None:
    """최종 판정에 C1 산출물 · C2 · C3 검사를 적용해 문제 문구를 돌려준다 (WO-H215 R1)."""
    art_prob = _verdict_artifact_check(is_composite, verdict_events, final_verdict, wo, slice_id)
    if art_prob is not None:
        return art_prob
    agg_failed, agg_g0, agg_review_req = _verdict_aggregates(is_composite, verdict_events, final_verdict)
    if _is_positive_number(agg_failed):
        return f"C2: failed_cases = {agg_failed}"
    has_g0 = _is_positive_number(agg_g0)
    has_rev = bool(agg_review_req)
    if has_g0 and has_rev:
        return "C3: G0 위반 및 review_required 남음"
    if has_g0:
        return f"C3: G0 위반(g0_violations={agg_g0})"
    if has_rev:
        return "C3: review_required 남음"
    return None


def _is_partial_gate_run(e: dict, wo: str, slice_id: str) -> bool:
    """합성 판정 후보가 되는 구현자 --only 부분 실행인지 판별한다 (WO-H215 R3)."""
    if not isinstance(e, dict) or e.get("kind") != "gate_run":
        return False
    if e.get("role") != "implementer" or e.get("wo") != wo:
        return False
    if "slice" in e and e.get("slice") is not None and e.get("slice") != slice_id:
        return False
    only = e.get("only")
    if not (isinstance(only, list) and len(only) > 0):
        return False
    if e.get("purpose") == "speculative":
        return False
    cand = e.get("candidate_digest")
    if isinstance(cand, str) and cand.strip():
        return False
    return True


def _resolve_new_slice_verdict_scope(
    sid: str,
    scfg: dict,
    events: list[dict],
    required_gates: set[str],
    adapter: object | None,
) -> tuple[str | None, list[str], str | None]:
    """새 슬라이스의 통과한 최종 판정 커밋(T_S) · 소유 경로 목록 또는 불가 사유를 구한다 (WO-H214 R8-1 · WO-H215 R1~R3)."""
    raw_wo = scfg.get("wo")
    wo_s = raw_wo.strip() if isinstance(raw_wo, str) and raw_wo.strip() else sid
    s_is_comp, _, s_verdict_events, s_final = _resolve_final_verdict(events, wo_s, sid, required_gates)
    if s_final is None:
        has_partial = any(_is_partial_gate_run(e, wo_s, sid) for e in events)
        if not has_partial:
            return None, [], "자기 판정 기록 없음"
        if not wo_test_lock_indices(events, wo_s):
            return None, [], f"합성 판정 미완성: 원장에 {wo_s} 의 잠금(test_lock) 기록 없음"
        return None, [], "합성 판정 미완성: 필수 게이트를 다 덮지 못함"
    if not s_is_comp and s_final.get("passed") is not True:
        return None, [], "마지막 판정이 통과 아님"
    check_prob = _verdict_check_problem(s_is_comp, s_verdict_events, s_final, wo_s, sid)
    if check_prob is not None:
        return None, [], f"판정 검사 실패 ({check_prob})"
    t_sha_raw = s_final.get("target_sha")
    if not (isinstance(t_sha_raw, str) and re.fullmatch(r"[0-9a-fA-F]{7,40}", t_sha_raw.strip())):
        return None, [], "판정 커밋 없음"
    t_s = t_sha_raw.strip()
    if git("cat-file", "-e", f"{t_s}^{{commit}}").returncode != 0:
        return None, [], "판정 커밋 없음"
    ts_slices = _load_slices_at_commit(t_s)
    if not isinstance(ts_slices, dict):
        return None, [], f"판정 시점 slices.toml 에 {sid} 선언 없음"
    s_at_ts = ts_slices.get(sid)
    if not isinstance(s_at_ts, dict):
        return None, [], f"판정 시점 slices.toml 에 {sid} 선언 없음"
    raw_ts_wo = s_at_ts.get("wo")
    wo_ts = raw_ts_wo.strip() if isinstance(raw_ts_wo, str) and raw_ts_wo.strip() else sid
    if wo_ts != wo_s:
        return None, [], f"판정 시점 일감 ID 다름 (판정 시점 {wo_ts} · 지금 {wo_s})"
    ts_files = s_at_ts.get("files") if isinstance(s_at_ts.get("files"), list) else []
    ts_entries = _unique_strs(
        [x for x in ts_files if isinstance(x, str) and x.strip()]
        + _slice_test_scope(s_at_ts, adapter)
        + _slice_doc_entries(sid, s_at_ts)
    )
    return t_s, ts_entries, None


def _load_tree_entries(
    commit: str,
    cache: dict[str, dict[str, tuple[str, str]]],
) -> dict[str, tuple[str, str]]:
    """커밋의 전체 트리를 `git ls-tree -r -z` 한 번으로 읽어 {path: (type, oid)} 표를 만든다 (WO-H215 R4)."""
    if commit in cache:
        return cache[commit]
    entries: dict[str, tuple[str, str]] = {}
    p = git("-c", "core.quotepath=false", "ls-tree", "-r", "-z", commit)
    if p.returncode == 0 and p.stdout:
        for rec in p.stdout.split("\0"):
            if not rec:
                continue
            meta, sep, path = rec.partition("\t")
            if not sep or not path:
                continue
            parts = meta.split(" ")
            if len(parts) == 3:
                _, obj_type, oid = parts
                if obj_type and oid:
                    entries[path] = (obj_type, oid)
    cache[commit] = entries
    return entries


def _same_blob_in_trees(
    commit_a: str,
    commit_b: str,
    rel_path: str,
    cache: dict[str, dict[str, tuple[str, str]]],
) -> bool:
    """두 커밋 트리 캐시에서 rel_path 가 동일한 blob 객체를 가리키는지 확인한다 (WO-H215 R4)."""
    tree_a = _load_tree_entries(commit_a, cache)
    tree_b = _load_tree_entries(commit_b, cache)
    ent_a = tree_a.get(rel_path)
    ent_b = tree_b.get(rel_path)
    if ent_a is None or ent_b is None:
        return False
    return ent_a[0] == "blob" and ent_b[0] == "blob" and ent_a[1] == ent_b[1]


def _unique_strs(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _load_slices_at_commit(sha: str) -> dict | None:
    try:
        slices_rel = SLICES.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        slices_rel = "config/slices.toml"
    p_show = git("show", f"{sha}:{slices_rel}")
    if p_show.returncode != 0 or not p_show.stdout:
        return None
    try:
        doc = tomllib.loads(p_show.stdout)
    except Exception:
        return None
    loaded = doc.get("slice") if isinstance(doc, dict) else None
    return loaded if isinstance(loaded, dict) else None


def _slice_test_scope(sl: dict, adapter: object | None) -> list[str]:
    if not isinstance(sl, dict):
        return []
    fn = getattr(adapter, "derive_slice_test_scope", None) if adapter is not None else None
    if callable(fn):
        try:
            res = fn(sl)
            if isinstance(res, list):
                return [x for x in res if isinstance(x, str) and x.strip()]
        except Exception:
            pass
    raw = sl.get("tests")
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, str) and x.strip()]
    return []


def _json_loads_no_dups(raw: str) -> object:
    def _hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        out: dict[str, object] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"중복 키: {k}")
            out[k] = v
        return out

    return json.loads(raw, object_pairs_hook=_hook)


def _parse_lock_doc(doc: object) -> tuple[dict[str, str], str] | None:
    if not isinstance(doc, dict):
        return None
    if "locked" in doc and isinstance(doc.get("locked"), dict):
        if len(doc) > 1:
            return None
        src: dict[object, object] = doc["locked"]
        wrap_kind = "nested"
    else:
        src = doc
        wrap_kind = "flat"
    out: dict[str, str] = {}
    for k, v in src.items():
        if not isinstance(k, str):
            return None
        nk = _norm_rel(k)
        if not nk or nk in out:
            return None
        out[nk] = v if isinstance(v, str) else json.dumps(v, sort_keys=True, ensure_ascii=False)
    return out, wrap_kind


def _load_lock_map_at_commit(rev: str) -> tuple[dict[str, str], str] | None:
    p_show = git("show", f"{rev}:config/test_lock.json")
    if p_show.returncode != 0:
        return None
    try:
        doc = _json_loads_no_dups(p_show.stdout)
    except Exception:
        return None
    return _parse_lock_doc(doc)


def _load_locked_targets() -> set[str]:
    text: str | None = None
    lock_path = ROOT / "config" / "test_lock.json"
    if lock_path.is_file():
        try:
            text = lock_path.read_text(encoding="utf-8")
        except Exception:
            text = None
    if text is None:
        p_show = git("show", "HEAD:config/test_lock.json")
        if p_show.returncode == 0:
            text = p_show.stdout
    if text is None:
        return set()
    try:
        doc = json.loads(text)
    except Exception:
        return set()
    if not isinstance(doc, dict):
        return set()
    src = doc["locked"] if (len(doc) == 1 and isinstance(doc.get("locked"), dict)) else doc
    return {_norm_rel(k) for k in src.keys() if isinstance(k, str) and _norm_rel(k)}


def verdict_artifact_problem(
    event: dict,
    wo: str,
    slice_id: str,
    *,
    allow_only_scope: bool = False,
) -> str | None:
    if not isinstance(event, dict):
        return "이벤트가 딕셔너리가 아닙니다"

    # V1: run_file 형식 검증
    run_file = event.get("run_file")
    if not isinstance(run_file, str) or not run_file:
        return "run_file 필드가 없거나 비어 있습니다"
    if "\\" in run_file:
        return f"run_file 경로에 역슬래시가 포함되어 있습니다: {run_file}"
    parts = run_file.split("/")
    if len(parts) != 3 or parts[0] != "reports" or parts[1] != "runs":
        return f"run_file 형식이 올바르지 않습니다 (reports/runs/<이름>.json 필요): {run_file}"
    filename = parts[2]
    if not filename.endswith(".json") or len(filename) <= 5:
        return f"run_file 확장자가 .json이 아니거나 파일 이름이 없습니다: {filename}"
    stem = filename[:-5]
    if stem in (".", "..") or "/" in stem or "\\" in stem or ".." in stem:
        return f"run_file 파일 이름이 올바르지 않습니다: {filename}"
    if any(c in filename for c in ("*", "?", "[", "]")):
        return f"run_file 파일 이름에 와일드카드가 포함되어 있습니다: {filename}"

    lroot = ledger_root(ROOT)

    # V2: 작업 트리의 일반 파일 여부 확인 (경로 상의 심볼릭 링크 불가, 일반 파일 필요, 디렉터리 불가)
    cur = lroot
    for part in run_file.split("/"):
        cur = cur / part
        try:
            if cur.is_symlink():
                return f"심볼릭 링크 경로는 거부됩니다: {cur.relative_to(lroot).as_posix()}"
        except OSError:
            pass

    target_path = lroot / run_file
    if not target_path.exists():
        return f"산출물 파일이 없습니다: {run_file}"
    if not target_path.is_file():
        return f"산출물이 일반 파일이 아닙니다: {run_file}"

    # V3: git 추적 여부 확인 (색인 및 HEAD 모두 추적되지 않아야 함)
    # git 에 물어 조회 실패 시 C1 로 차단 (색인 및 HEAD 모두 적용)
    try:
        p_idx = _git_at(lroot, "-c", "core.quotepath=false", "ls-files", "-z")
    except Exception as err:
        return f"git 색인 추적 조회 실행 실패: {err}"
    if p_idx.returncode != 0:
        return f"git 색인 추적 조회 실패 (exit code {p_idx.returncode})"

    try:
        p_head = _git_at(lroot, "-c", "core.quotepath=false", "ls-tree", "-z", "-r", "--name-only", "HEAD")
    except Exception as err:
        return f"git HEAD 추적 조회 실행 실패: {err}"
    if p_head.returncode != 0:
        return f"git HEAD 추적 조회 실패 (exit code {p_head.returncode})"

    index_files = [f for f in p_idx.stdout.split("\0") if f]
    head_files = [f for f in p_head.stdout.split("\0") if f]

    # 대소문자를 구분하지 않는 파일 시스템에서는 철자만 다른 경로도 동일 파일로 취급하여 추적으로 판정
    is_case_insensitive = is_case_insensitive_fs(lroot)
    target_cmp = run_file.casefold() if is_case_insensitive else run_file

    for idx_file in index_files:
        cand = idx_file.casefold() if is_case_insensitive else idx_file
        if cand == target_cmp:
            return f"git 색인에 추적된 산출물입니다: {run_file}"

    for head_file in head_files:
        cand = head_file.casefold() if is_case_insensitive else head_file
        if cand == target_cmp:
            return f"git HEAD에 추적된 산출물입니다: {run_file}"

    # 사본 파일 읽기 및 JSON 파싱 (UTF-8 BOM 거부)
    try:
        raw_bytes = target_path.read_bytes()
    except Exception as err:
        return f"산출물 읽기 실패: {err}"

    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return "산출물에 UTF-8 BOM이 포함되어 있어 거부됩니다"

    try:
        text = raw_bytes.decode("utf-8")
    except Exception as err:
        return f"산출물 UTF-8 디코딩 실패: {err}"

    try:
        data = json.loads(text)
    except Exception as err:
        return f"산출물 JSON 파싱 실패: {err}"

    if not isinstance(data, dict):
        return "산출물 최상위가 JSON 객체(dict)가 아닙니다"

    # V4: 사본 JSON 필드 검증 (role, wo, slice, passed)
    if "role" not in data or data["role"] != "implementer":
        return "사본 role 필드가 없거나 'implementer'가 아닙니다"
    if "wo" not in data or data["wo"] != wo:
        return f"사본 wo 필드가 없거나 대상 WO('{wo}')와 일치하지 않습니다"
    if "slice" not in data:
        return "사본 slice 필드가 없습니다"
    if data["slice"] != slice_id:
        ev_obj = data.get("evidence")
        if not (data["slice"] is None and isinstance(ev_obj, dict) and ev_obj.get("scope") == "full"):
            return f"사본 slice 필드가 없거나 대상 슬라이스('{slice_id}')와 일치하지 않습니다"
    if "passed" not in data or type(data["passed"]) is not bool or data["passed"] is not True:
        return "사본 passed 필드가 없거나 true(bool)가 아닙니다"

    # V5: 사본 evidence 검증 (schema, target_sha, scope, dirty, exit_code)
    if "evidence" not in data or not isinstance(data["evidence"], dict):
        return "사본 evidence 필드가 없거나 객체가 아닙니다"

    ev = data["evidence"]

    if "schema" not in ev or type(ev["schema"]) is not int or ev["schema"] != 1:
        return "사본 evidence.schema 필드가 없거나 정수 1이 아닙니다"

    expected_sha = event.get("target_sha")
    if "target_sha" not in ev or not isinstance(ev["target_sha"], str) or ev["target_sha"] != expected_sha:
        return f"사본 evidence.target_sha 필드가 없거나 이벤트 target_sha('{expected_sha}')와 일치하지 않습니다"

    if "scope" not in ev:
        return "사본 evidence.scope 필드가 없습니다"
    ev_scope = ev["scope"]
    is_valid_scope = (ev_scope == "full" or ev_scope == {"slice": slice_id})
    if not is_valid_scope and allow_only_scope:
        ev_only = event.get("only")
        if (
            isinstance(ev_scope, dict)
            and set(ev_scope.keys()) == {"only"}
            and isinstance(ev_scope["only"], list)
            and len(ev_scope["only"]) > 0
            and all(isinstance(x, str) and x for x in ev_scope["only"])
            and (not ev_only or set(ev_scope["only"]) == set(ev_only))
        ):
            is_valid_scope = True
    if not is_valid_scope:
        return f"사본 evidence.scope 필드가 {{'slice': '{slice_id}'}} 또는 'full'이 아닙니다"

    if "dirty" not in ev or type(ev["dirty"]) is not bool:
        return "사본 evidence.dirty 필드가 없거나 bool 타입이 아닙니다"

    if ev["dirty"] is True:
        art_eid = ev.get("execution_id")
        evt_eid = event.get("execution_id")
        if not (isinstance(art_eid, str) and art_eid.strip() and isinstance(evt_eid, str) and art_eid == evt_eid):
            return "사본 evidence.dirty가 true이나 execution_id가 비어있지 않은 문자열이 아니거나 이벤트와 일치하지 않습니다"
        art_digest = ev.get("candidate_digest")
        evt_digest = event.get("candidate_digest")
        if not (isinstance(art_digest, str) and art_digest.strip() and isinstance(evt_digest, str) and art_digest == evt_digest):
            return "사본 evidence.dirty가 true이나 candidate_digest가 비어있지 않은 문자열이 아니거나 이벤트와 일치하지 않습니다"

    if "exit_code" not in ev or type(ev["exit_code"]) is not int or ev["exit_code"] != 0:
        return "사본 evidence.exit_code 필드가 없거나 정수 0이 아닙니다"

    return None


def main() -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser(description="상태 판정기 · 위임/종료 강제")
    ap.add_argument("--slice", required=True, help="슬라이스 ID")
    ap.add_argument("--json", action="store_true", help="JSON 형식 출력")
    ap.add_argument("--check", choices=["delegate", "close"], default=None, help="강제 검사 (delegate|close)")
    ap.add_argument("--speculative", action="store_true", help="예비 구현 위임 검사 (D3 · D5 건너뜀)")
    ap.add_argument("--closure-draft", action="store_true", help="종료 기록 초안 출력")
    args = ap.parse_args()

    if args.speculative and args.check != "delegate":
        print("오류: --speculative 는 --check delegate 와 함께 사용해야 합니다.", file=sys.stderr)
        return 2

    if args.closure_draft:
        if args.json or args.check is not None:
            print("오류: --closure-draft 는 --json 또는 --check 와 함께 지정할 수 없습니다.", file=sys.stderr)
            return 2
        template_path = ROOT / "templates" / "slice-closure.md"
        if not template_path.is_file():
            print(f"오류: 슬라이스 종료 기록 템플릿이 없습니다: {template_path}", file=sys.stderr)
            return 2

    slice_id = args.slice
    if not SLICES.is_file():
        print(f"설정 파일이 없습니다: {SLICES}", file=sys.stderr)
        return 2

    try:
        slices_doc = tomllib.loads(SLICES.read_text(encoding="utf-8"))
        slices_dict = slices_doc.get("slice", {})
    except Exception as err:
        print(f"슬라이스 설정을 읽을 수 없습니다: {err}", file=sys.stderr)
        return 2

    if slice_id not in slices_dict:
        print(f"slices.toml에 없는 슬라이스입니다: {slice_id}", file=sys.stderr)
        return 2

    slice_cfg = slices_dict[slice_id]
    wo = slice_cfg.get("wo", slice_id) if isinstance(slice_cfg, dict) else slice_id

    try:
        events = read_events()
    except Exception as err:
        print(f"reports/events.jsonl 손상: {err}", file=sys.stderr)
        return 2
    wo_cls = get_wo_class(events, wo)
    risk = wo_cls.get("risk") if wo_cls else "low"

    compact = wo.lower().replace("-", "")
    hsettings = get_harness_settings()
    base_pattern = hsettings.get("base_tag", "{compact}-base")
    closed_pattern = hsettings.get("closed_tag", "{compact}-closed")
    pattern_base_tag = base_pattern.format(compact=compact, wo=wo)
    base_rec = current_base_tag_record(events, wo)
    base_tag = base_rec["tag"].strip() if base_rec else pattern_base_tag
    recorded_base_sha = base_rec.get("sha") if base_rec and isinstance(base_rec.get("sha"), str) else None
    next_tag = next_base_tag_name(base_tag, pattern_base_tag)
    closed_tag = closed_pattern.format(compact=compact, wo=wo)
    lroot = ledger_root(ROOT)

    # 막힘 메시지에 싣는 정확한 명령 (WO-H193). 분류는 lead 가 기록하고 사용자는 최종 보고에서 사후 확인한다 (HD-82)
    raw_slice_risk = slice_cfg.get("risk") if isinstance(slice_cfg, dict) else None
    slice_risk = raw_slice_risk if isinstance(raw_slice_risk, str) and raw_slice_risk in VALID_RISKS else None
    c9_risk = _resolve_c9_risk(raw_slice_risk, wo_cls)
    c9_exclude_ids: set[str] = {x for x in (wo, slice_id) if isinstance(x, str) and x.strip()}
    for sid, scfg in slices_dict.items():
        if isinstance(scfg, dict) and scfg.get("wo") == wo and isinstance(sid, str) and sid.strip():
            c9_exclude_ids.add(sid.strip())
    risk_arg = slice_risk if slice_risk else "<low|medium|high>"
    risk_note = f" (슬라이스 사전 등록 risk = {slice_risk}, config/slices.toml 인용)" if slice_risk else " (config/slices.toml 에 사전 등록한 risk 가 있으면 그 값을 인용)"
    classify_cmd = (f'python harness/mark.py classify "<근거>" --wo {wo} --tier <T1|T2|T3> --risk {risk_arg} '
                    "--basis prospective --by lead")
    review_base_cmd = f"python harness/mark.py review <검토자> --wo {wo} --round <N> --defects <K> --new-defects <M>"
    review_tests_cmd = f"{review_base_cmd} --scope tests --from-status <status.json>"
    review_impl_cmd = f"{review_base_cmd} --scope impl --from-status <status.json>"
    gates_cmd = f"python harness/run_gates.py --role implementer --base {base_tag} --slice {slice_id} --wo {wo}"

    p_closed = git("rev-parse", "-q", "--verify", f"refs/tags/{closed_tag}^{{commit}}")
    closed_tag_exists = (p_closed.returncode == 0)

    p_base = git("rev-parse", "-q", "--verify", f"refs/tags/{base_tag}^{{commit}}")
    base_tag_exists = (p_base.returncode == 0)
    base_tag_commit = p_base.stdout.strip() if base_tag_exists else ""
    base_tag_moved = bool(
        recorded_base_sha
        and base_tag_exists
        and base_tag_commit
        and base_tag_commit != recorded_base_sha
    )

    verdict_runs = [(idx, e) for idx, e in enumerate(events) if is_verdict_run(e, wo, slice_id)]
    required_gates = _load_required_gate_ids()
    is_composite, final_verdict_idx, final_verdict_events, final_verdict = _resolve_final_verdict(
        events, wo, slice_id, required_gates
    )

    agg_failed_cases, agg_g0_viol, agg_review_req = _verdict_aggregates(
        is_composite, final_verdict_events, final_verdict
    )

    has_h9_after = (
        final_verdict_idx >= 0
        and any(
            isinstance(e, dict)
            and e.get("kind") == "human_wait_end"
            and e.get("wo") == wo
            and e.get("stage") == "H9"
            for e in events[final_verdict_idx + 1:]
        )
    )

    if args.closure_draft:
        template_raw = template_path.read_text(encoding="utf-8")
        marker = "아래부터 복사해서 쓴다."
        if marker not in template_raw:
            print("오류: 템플릿 형식이 올바르지 않습니다.", file=sys.stderr)
            return 2
        draft = template_raw.split(marker, 1)[1].lstrip("\r\n")

        title = slice_cfg.get("title", "") if isinstance(slice_cfg, dict) else ""
        draft = draft.replace("# <슬라이스 ID> 슬라이스 종료 기록 (<슬라이스 이름>)", f"# {slice_id} 슬라이스 종료 기록 ({title})")
        draft = draft.replace("<슬라이스 ID>-closed", closed_tag)
        draft = draft.replace("<슬라이스 ID>", slice_id)
        draft = draft.replace("<슬라이스 이름>", title)

        passed = (final_verdict is not None and (is_composite or final_verdict.get("passed") is True))
        if passed:
            t_sha = final_verdict.get("target_sha") or ""
            sha_text = t_sha[:7] if t_sha else "—"
            draft = draft.replace("<실행 커밋>", sha_text)
        else:
            draft = draft.replace("SLICE PASS", "미통과" if final_verdict else "미판정")
            draft = draft.replace("<실행 커밋>", "미실행")

        verdicts_for_wo = [e for _, e in verdict_runs]
        mut_draft = _verdict_mutation_info(final_verdict_events, lroot, wo=wo, slice_id=slice_id, exclude_ids=c9_exclude_ids) if final_verdict_events else {
            "survived": None, "has_records": False, "all_records": [], "new_survivors": [], "seen_before": [],
        }
        surv_draft = mut_draft["survived"]
        if surv_draft is None:
            h9_draft_str = "미확인"
        elif surv_draft == 0:
            h9_draft_str = "없음"
        elif has_h9_after:
            h9_draft_str = f"대상 {surv_draft} · 판정 기록"
        elif c9_risk == "low":
            new_cnt = len(mut_draft["new_survivors"])
            h9_draft_str = (
                f"대상 {surv_draft} (위험 low — 참고 표시, 새 생존 {new_cnt}개)"
                if mut_draft["has_records"]
                else f"대상 {surv_draft} (위험 low — 참고 표시)"
            )
        elif c9_risk == "medium":
            if mut_draft["has_records"]:
                new_survs_d = mut_draft["new_survivors"]
                c_text_d = _read_closure_text(_find_closure_paths(slice_id, wo, lroot))
                missing_d = [_mutant_label(r) for r in new_survs_d if not _has_mutant_reason(c_text_d, _mutant_label(r))]
                if not new_survs_d:
                    h9_draft_str = f"대상 {surv_draft} (위험 medium — 새 생존 0개)"
                elif not missing_d:
                    h9_draft_str = f"대상 {surv_draft} (위험 medium — 새 생존 {len(new_survs_d)}개 이유 기록 완료)"
                else:
                    h9_draft_str = f"대상 {surv_draft} (위험 medium — 이유 누락 {len(missing_d)}개: {', '.join(missing_d)})"
            else:
                h9_draft_str = f"대상 {surv_draft} (위험 medium — 생존 목록 없음, H9 판정 필요)"
        else:
            h9_draft_str = f"대상 {surv_draft} (사람 판정 필요)"

        draft_lines = []
        for line in draft.splitlines():
            if line.startswith("| 생존 변이 판정 (H9) |"):
                draft_lines.append(f"| 생존 변이 판정 (H9) | {h9_draft_str} |")
            elif line.startswith("| 열린 문제 |"):
                draft_lines.append("| 열린 문제 | 미확인 |")
            elif line.startswith("| 판정 실행 수 |"):
                draft_lines.append(f"| 판정 실행 수 | {len(verdicts_for_wo)} | 하네스 · 환경 원인 실행은 구현자 KPI에서 제외 |")
            elif line.startswith("| 첫 실행 통과 |"):
                first_passed = "예" if (verdicts_for_wo and verdicts_for_wo[0].get("passed") is True and not verdicts_for_wo[0].get("only")) else "아니오"
                draft_lines.append(f"| 첫 실행 통과 | {first_passed} | |")
            elif line.startswith("| 사람 시간 (H 구간) |"):
                hm_val = get_human_minutes(events, wo)
                hm_str = "기록 없음" if hm_val is None else f"{hm_val:.1f}"
                draft_lines.append(f"| 사람 시간 (H 구간) | {hm_str} | `harness mark` 기록 |")
            else:
                draft_lines.append(line)
        draft = "\n".join(draft_lines) + "\n"
        draft = f"> **미판정 초안**\n\n{draft}"
        print(draft, end="")
        return 0

    # stage 결정 (위에서부터 첫 일치)
    if closed_tag_exists:
        stage = "closed"
        next_action = None
        commands: list[str] = []
        stage_tools: list[dict[str, str]] = [
            {"cmd": "python harness/slice_graph.py plan", "purpose": "다음 착수 가능한 슬라이스 확인"},
            {"cmd": "python harness/resume.py", "purpose": "재개 상태 · 다음 일감 확인"},
        ]
    elif final_verdict is not None:
        if is_composite or final_verdict.get("passed") is True:
            stage = "S10"
            next_action = "종료 태그 발행 및 병합 대기"
            commands = [
                f"python harness/step.py --slice {slice_id} --check close",
                f'git tag -a {closed_tag} -m "<종료>"',
            ]
            stage_tools = [
                {"cmd": "python harness/kpi.py --timing", "purpose": "단계별 소요 시간 · KPI 점검"},
                {"cmd": "python harness/slice_graph.py plan", "purpose": "다음 착수 가능한 슬라이스 확인"},
                {"cmd": _doc_audit_cmd("docs/HANDOFF.md"), "purpose": "리드 · 세션을 넘기거나 여러 문서를 고쳤을 때 사실 확인 (권장)"},
            ]
        else:
            stage = "S8"
            next_action = "구현 수정 후 판정 재실행"
            commands = [
                f"python harness/run_gates.py --role implementer --base {base_tag} --slice {slice_id} --wo {wo}",
            ]
            stage_tools = [
                {"cmd": "python adapters/tools/preflight_agents.py", "purpose": "위임 전 에이전트 샌드박스 · 권한 사전 점검"},
                {"cmd": f'python adapters/tools/delegate_feedback.py --wo {wo} --base {base_tag} --round <N> --worker-cmd "<명령>"', "purpose": "격리 피드백 루프 실행"},
                {"cmd": f"python harness/run_gates.py --feedback --role implementer --base {base_tag} --wo {wo}", "purpose": "피드백 전용 게이트 실행"},
            ]
    elif base_tag_exists:
        stage = "S7"
        next_action = "구현 및 판정 실행"
        commands = [
            f"python harness/step.py --slice {slice_id} --check delegate",
            f"python harness/run_gates.py --feedback --role implementer --base {base_tag} --wo {wo}",
            gates_cmd,
            review_impl_cmd,
        ]
        stage_tools = [
            {"cmd": "python adapters/tools/preflight_agents.py", "purpose": "위임 전 에이전트 샌드박스 · 권한 사전 점검"},
            {"cmd": f'python adapters/tools/delegate_feedback.py --wo {wo} --base {base_tag} --round <N> --worker-cmd "<명령>"', "purpose": "격리 피드백 루프 실행"},
            {"cmd": f"python harness/run_gates.py --feedback --role implementer --base {base_tag} --wo {wo}", "purpose": "피드백 전용 게이트 실행"},
            {"cmd": f"python harness/run_gates.py --role implementer --base {base_tag} --slice {slice_id} --wo {wo} --only <G6 제외, GT 포함> --admission-base <시험 작성 전 커밋>", "purpose": "조기 S9 용 G6 제외 정식 부분 판정"},
            {"cmd": "python harness/test_meaning.py s9-input --gate-report reports/gate_report.json --check-review <검토.status.json>", "purpose": "G6 뒤 S9 검토 전달 목록 누락 대조"},
        ]
    elif any(isinstance(e, dict) and e.get("kind") == "review_run" and e.get("wo") == wo for e in events):
        stage = "S6"
        next_action = "H3 승인 · 잠금 · 기준 태그 발행"
        commands = [
            f"python harness/check_protected_paths.py --write-lock --wo {wo}",
            f'git tag -a {base_tag} -m "<잠금 + 지시서 확정>"',
            f"python harness/step.py --slice {slice_id} --check delegate",
        ]
        stage_tools = [
            {"cmd": "python adapters/tools/preflight_agents.py", "purpose": "위임 전 에이전트 샌드박스 · 권한 사전 점검"},
            {"cmd": _doc_audit_cmd("<승인 자료>"), "purpose": "사용자에게 보일 승인 자료의 사실 확인 (권장)"},
        ]
    else:
        stage = "S1-S5"
        next_action = "명세 · 테스트 작성 및 검토"
        commands = [
            f"python harness/run_gates.py --role test_author --base HEAD --only GT --wo {wo} --slice {slice_id}",
            review_tests_cmd,
        ]
        stage_tools = [
            {"cmd": "python harness/slice_graph.py plan", "purpose": "다음 착수 가능한 슬라이스 · 의존 관계 확인"},
            {"cmd": "python harness/decisions.py expand", "purpose": "결정 기록 확장 · 최신화 확인"},
            {"cmd": "python harness/preflight_gates.py --ref-dir <참조 구현>", "purpose": "게이트 · 테스트 사전 점검"},
        ]

    # H3 증거 확인 (D4, C4 공통)
    has_human_h3 = any(
        isinstance(e, dict)
        and e.get("kind") == "human_wait_end"
        and e.get("wo") == wo
        and e.get("stage") == "H3"
        for e in events
    )

    has_h3 = has_human_h3

    blockers: list[str] = []
    notes: list[str] = []
    c6_ignored: list[str] = []
    if stage == "S7":
        notes.append("참고: 조기 구현 검토(S9)는 구현 커밋 뒤 G6 제외 부분 판정(--only <G6 제외, GT 포함> --admission-base <시험 작성 전 커밋>) → 독립 구현 검토(review_run.py --scope impl --gate-report) → 같은 커밋 G6 단독 실행 + test_meaning.py s9-input --check-review <검토.status.json> 순으로 진행합니다. 같은 커밋에서 G6 과 구현 검토를 병행할 때는 같은 폴더의 reports/ 갱신이 쓰기 금지 검사에 걸리므로 검토용 별도 체크아웃/워크트리를 쓰세요.")

    # HW-46 (#1): 기준 태그 전이고 tests 검토가 1회 이상 있으면 예비 구현 위임 검사 도구를 안내한다
    if not base_tag_exists:
        all_lock_for_hint = wo_test_lock_indices(events, wo)
        has_tests_review = any(
            isinstance(e, dict)
            and e.get("kind") == "review_run"
            and e.get("wo") == wo
            and review_scope(events, idx, wo, all_lock_for_hint, slice_id=slice_id) == "tests"
            for idx, e in enumerate(events)
        )
        if has_tests_review:
            stage_tools.append({
                "cmd": f"python harness/step.py --slice {slice_id} --check delegate --speculative",
                "purpose": "잠금 전 예비 구현 위임 가능 여부 검사 (같은 세션 시험·구현 겸임 시 잠금 전 예비 구현 금지)",
            })

    # HW-44: 최종 판정 전 + 기준 태그 있음일 때 선택적 미리 보기 상태 계산 (막힘 · 종료 코드 불변)
    preview: dict[str, Any] | None = None
    if final_verdict is None and base_tag_exists and not closed_tag_exists:
        preview = _resolve_preview_status(events, wo, slice_id, required_gates)

    # HW-26: 예비 구현 회차가 재잠금 전 지시서 · 잠금 기준인지 경고
    wo_lock_indices = wo_test_lock_indices(events, wo)
    if wo_lock_indices:
        last_wo_lock_idx = wo_lock_indices[-1]
        has_spec_before_lock = any(
            isinstance(e, dict)
            and e.get("kind") == "model_usage"
            and e.get("wo") == wo
            and e.get("role") == "implementer"
            and e.get("speculative") is True
            for e in events[:last_wo_lock_idx]
        )
        has_impl_after_lock = any(
            isinstance(e, dict)
            and e.get("kind") == "model_usage"
            and e.get("wo") == wo
            and e.get("role") == "implementer"
            for e in events[last_wo_lock_idx + 1:]
        )
        if has_spec_before_lock and not has_impl_after_lock:
            notes.append("경고: 예비 회차가 재잠금 전 지시서·잠금 기준입니다 — 최신 잠금 기준 재위임 확인")

    if args.check == "delegate":
        # D2: 작업 전 분류 없음
        has_prospective = any(
            isinstance(e, dict)
            and e.get("kind") == "wo_class"
            and e.get("wo") == wo
            and e.get("basis") == "prospective"
            and isinstance(e.get("confirmed_by"), str)
            and bool(e.get("confirmed_by").strip())
            for e in events
        )
        if not has_prospective:
            blockers.append(f"D2: 작업 전 분류(wo_class prospective)가 없습니다. 위임 전에 lead 가 기록하세요{risk_note}: {classify_cmd}")

        # D3: S5 검토 기록 없음 (예비 구현에서는 건너뜀)
        if not args.speculative:
            review_runs = [e for e in events if isinstance(e, dict) and e.get("kind") == "review_run" and e.get("wo") == wo]
            valid_reviews = [
                e for e in review_runs
                if e.get("contract_defects") is not None and isinstance(e.get("contract_defects"), (int, float))
            ]
            if not valid_reviews:
                blockers.append(f"D3: S5 검토 기록(review_run contract_defects)이 없습니다. 기록하세요: {review_tests_cmd}")

        # D4: H3 증거 없음
        if not has_h3:
            blockers.append(
                f"D4: H3 증거(human_wait_end H3)가 없습니다. H3 승인을 기록하세요 — {_wait_guidance('H3', wo, '<결정 수>')}"
            )

        # D5: 잠금 없음 (예비 구현에서는 건너뜀)
        if not args.speculative:
            lock_indices = wo_test_lock_indices(events, wo)
            last_tests_review_idx = -1
            for idx, e in enumerate(events):
                if (
                    isinstance(e, dict)
                    and e.get("kind") == "review_run"
                    and e.get("wo") == wo
                    and review_scope(events, idx, wo, lock_indices, slice_id=slice_id) == "tests"
                ):
                    last_tests_review_idx = idx

            has_valid_lock = last_tests_review_idx != -1 and any(li > last_tests_review_idx for li in lock_indices)
            if not has_valid_lock:
                blockers.append(
                    "D5: 마지막 테스트 검토 이후 잠금(test_lock)이 없습니다. 검토 반영 뒤(검토 기록 다음) 잠금을 실행하세요: "
                    f"python harness/check_protected_paths.py --write-lock --wo {wo}"
                )

        # D6: 기준 태그 옮김 · 없음 · 기준 태그 커밋에 config/test_lock.json 없음
        if base_tag_moved and recorded_base_sha:
            blockers.append(
                f"D6: 기준 태그({base_tag})가 기록 시점({recorded_base_sha[:10]})에서 {base_tag_commit[:10]} 로 옮겨졌습니다. "
                f"기존 태그를 되돌리거나 새 이름으로 재발급하세요: git tag -a {next_tag} -m \"<잠금 + 지시서 확정>\" ; "
                f"python harness/mark.py base-tag --wo {wo} --tag {next_tag}"
            )
        elif not base_tag_exists or not base_tag_commit:
            blockers.append(f"D6: 기준 태그({base_tag})가 없습니다. 잠금 파일을 커밋한 뒤 태그를 만드세요 (이미 커밋했으면 commit 은 건너뜀): "
                            f"git add config/test_lock.json <잠금 대상 파일(배정 시 지시서 포함)> ; git commit -m \"<잠금 + 지시서 확정>\" ; git tag -a {base_tag} -m \"<잠금 + 지시서 확정>\"")
        else:
            p_lock_file = git("cat-file", "-e", f"{base_tag_commit}:config/test_lock.json")
            if p_lock_file.returncode != 0:
                blockers.append(
                    f"D6: 기준 태그({base_tag}) 커밋에 config/test_lock.json 파일이 없습니다. 잠금 파일을 커밋에 포함한 새 커밋을 만들고, "
                    f"기존 태그는 옮기지 말고 새 이름으로 재발급하세요: git tag -a {next_tag} -m \"<잠금 + 지시서 확정>\" ; "
                    f"python harness/mark.py base-tag --wo {wo} --tag {next_tag}"
                )

        if args.speculative and not blockers:
            notes.append("예비 구현: D3 · D5 건너뜀")

    elif args.check == "close":
        # C1: 마지막 판정 실행(또는 합성 판정)이 통과가 아니거나 target_sha 가 없거나 HEAD 의 조상(같음 포함)이 아님
        c1_fail = False
        target_sha_val: str | None = None
        is_target_ancestor = False
        if not final_verdict:
            c1_fail = True
        else:
            if not is_composite and final_verdict.get("passed") is not True:
                c1_fail = True
            t_sha = final_verdict.get("target_sha")
            if not (isinstance(t_sha, str) and t_sha.strip()):
                c1_fail = True
            elif not re.fullmatch(r"[0-9a-fA-F]{7,40}", t_sha.strip()):
                # (r3 F3-02) target_sha 는 커밋 해시만 — '-' 로 시작하는 값이 git 옵션으로 읽히지 않게
                c1_fail = True
            else:
                target_sha_val = t_sha.strip()
                p_anc = git("merge-base", "--is-ancestor", target_sha_val, "HEAD")
                if p_anc.returncode == 0:
                    is_target_ancestor = True
                else:
                    c1_fail = True
        artifact_problem: str | None = None
        if c1_fail:
            blockers.append("C1: 마지막 판정 실행이 통과가 아니거나 target_sha가 없거나 HEAD의 조상이 아닙니다. "
                            f"변경을 먼저 커밋한 뒤 최종 판정을 다시 실행하세요: {gates_cmd}")
        else:
            artifact_problem = _verdict_artifact_check(
                is_composite, final_verdict_events, final_verdict, wo, slice_id
            )
            if artifact_problem:
                blockers.append(f"C1: 판정 실행 산출물 확인 실패 ({artifact_problem}). "
                                f"커밋 전에 돌린 판정(evidence dirty)이면 변경을 커밋한 뒤 다시 실행하세요: {gates_cmd}")

        if base_tag_moved and recorded_base_sha:
            blockers.append(
                f"C1: 기준 태그({base_tag})가 기록 시점({recorded_base_sha[:10]})에서 {base_tag_commit[:10]} 로 옮겨졌습니다. "
                f"기존 태그를 되돌리거나 새 이름으로 재발급하세요: git tag -a {next_tag} -m \"<잠금 + 지시서 확정>\" ; "
                f"python harness/mark.py base-tag --wo {wo} --tag {next_tag}"
            )

        # C2: 그 실행(또는 합성 구성 실행 합)의 failed_cases > 0
        c2_fail = bool(final_verdict and _is_positive_number(agg_failed_cases))
        if c2_fail:
            blockers.append("C2: 마지막 판정 실행에 실패한 사례(failed_cases > 0)가 있습니다. 테스트 실패를 해결하세요.")

        # C3: 그 실행(또는 합성 구성 실행 합)의 g0_violations > 0 또는 review_required 비지 않음
        c3_fail = False
        if final_verdict:
            has_g0 = _is_positive_number(agg_g0_viol)
            has_review = bool(agg_review_req)
            if has_g0 or has_review:
                c3_fail = True
                blockers.append("C3: 마지막 판정 실행에 G0 위반이 있거나 review_required가 남아있습니다. 보호 경로 위반을 해결하세요.")

        # C4: H3 증거 없음
        if not has_h3:
            blockers.append(
                f"C4: H3 증거(human_wait_end H3)가 없습니다. H3 승인을 기록하세요 — {_wait_guidance('H3', wo, '<결정 수>')}"
            )

        # C5: 지표 누락: prospective 분류 · role implementer 의 model_usage(예비 제외) · review_run 중 하나라도 없음
        has_prospective = any(
            isinstance(e, dict)
            and e.get("kind") == "wo_class"
            and e.get("wo") == wo
            and e.get("basis") == "prospective"
            and isinstance(e.get("confirmed_by"), str)
            and bool(e.get("confirmed_by").strip())
            for e in events
        )
        impl_usage = [
            e for e in events
            if isinstance(e, dict)
            and e.get("kind") == "model_usage"
            and e.get("wo") == wo
            and e.get("role") == "implementer"
            and e.get("speculative") is not True
        ]
        has_impl_usage = bool(impl_usage)
        usage_for_rounds = impl_usage
        if (
            not has_impl_usage
            and final_verdict is not None
            and not c1_fail
            and artifact_problem is None
            and not c2_fail
            and not c3_fail
            and (is_composite or final_verdict.get("passed") is True)
        ):
            spec_impl_usage = [
                e for e in events
                if isinstance(e, dict)
                and e.get("kind") == "model_usage"
                and e.get("wo") == wo
                and e.get("role") == "implementer"
                and e.get("speculative") is True
            ]
            if spec_impl_usage:
                has_impl_usage = True
                usage_for_rounds = spec_impl_usage
                notes.append("C5: 최종 판정 통과로 예비 구현 사용량 인정")
        has_any_review = any(
            isinstance(e, dict)
            and e.get("kind") == "review_run"
            and e.get("wo") == wo
            for e in events
        )
        # WO-H200: 회차가 적힌 구현 사용량은 1..최대 회차가 모두 있어야 한다 (빠진 회차를 번호로 보인다)
        # (r1 F-05) 같은 run_id 의 뒤 기록이 앞 기록을 고친다(추가 전용 원장의 정정). 회차가 적힌 기록이 하나라도
        # 있으면 회차 없는 구현 사용량 기록도 막는다(2 회차부터 --round 를 빠뜨린 것을 숨기지 않게)
        # (r2 F2-02) 정정은 round 가 적힌 기록끼리만 — round 없는 뒤 기록이 회차 기록을 지우지 못한다
        latest_by_run: dict[str, int] = {}
        for i, e in enumerate(usage_for_rounds):
            rid = e.get("run_id")
            if isinstance(rid, str) and rid.strip() and e.get("round") is not None:
                latest_by_run[rid.strip()] = i
        usage_rounds: set[int] = set()
        bad_round = False
        no_round = 0
        for i, e in enumerate(usage_for_rounds):
            rid = e.get("run_id")
            # (r3 F3-01) 같은 run_id 의 뒤 회차 기록은 그 앞의 기록(회차 · round 없음 모두)을 고친다 —
            # 안내대로 round 를 붙여 다시 기록하면 풀린다. 마지막 회차 기록 뒤의 round 없는 기록은 남는다(F2-02)
            if isinstance(rid, str) and rid.strip() and i < latest_by_run.get(rid.strip(), -1):
                continue  # 같은 run_id 의 뒤 회차 기록이 고침
            rv = e.get("round")
            if rv is None:
                no_round += 1
            elif isinstance(rv, bool) or not isinstance(rv, int) or rv < 1:
                bad_round = True
            else:
                usage_rounds.add(rv)
        missing_rounds = sorted(set(range(1, max(usage_rounds) + 1)) - usage_rounds) if usage_rounds else []
        mixed_no_round = no_round > 0 and (bool(usage_rounds) or bad_round)
        usage_cmd = (f"python adapters/tools/collect_usage.py --wo {wo} --role implementer "
                     "--delegation-job .jobs/<작업> (또는 --agy-transcript <경로> | --codex-session <경로>)")
        if has_impl_usage and (missing_rounds or bad_round or mixed_no_round):
            parts = []
            if missing_rounds:
                parts.append("구현 사용량에 빠진 회차 " + ", ".join(str(r) for r in missing_rounds)
                             + f" — 회차마다 기록하세요: {usage_cmd} --round <N>")
            if bad_round:
                parts.append("구현 사용량의 round 가 1 이상의 정수가 아닙니다 — 같은 run_id 로 바른 round 를 다시 기록하세요")
            if mixed_no_round:
                parts.append(f"회차가 적힌 구현 사용량과 round 없는 기록 {no_round} 건이 섞여 있습니다 — "
                             "같은 run_id 로 round 를 붙여 다시 기록하세요")
            notes.append("경고: C5: 사용량 기록이 불완전합니다 (차단 아님). " + " ; ".join(parts))
        if not has_impl_usage:
            notes.append(f"경고: C5: implementer model_usage 미수집 (차단 아님, KPI 에 '미수집' 으로 표시) → {usage_cmd}")
        if not (has_prospective and has_any_review):
            c5_missing: list[str] = []
            if not has_prospective:
                c5_missing.append(f"prospective 분류{risk_note} → {classify_cmd}")
            if not has_any_review:
                c5_review_cmd = review_impl_cmd if final_verdict is not None else review_tests_cmd
                c5_missing.append(f"review_run → {c5_review_cmd}")
            blockers.append("C5: 필수 지표가 누락되었습니다. 누락된 것만 기록하세요: " + " ; ".join(c5_missing))

        # C6: target_sha..HEAD 변경 경로 중 이 슬라이스 · 잠금 · 게이트 설정 · 미소유(lead · 사람 소유 제외) 경로를 막음 (B3 · R2-5 · R8-1), 또는 종료 태그가 이미 있음
        c6_blocked: list[str] = []
        c6_new_slice_reasons: dict[str, str] = {}
        target_slices_loaded = True
        if is_target_ancestor and target_sha_val:
            # 이름 바꾸기 감지를 끈다: 켜 두면 src → reports 이동이 새 이름만 보여 삭제가 숨는다 (리드 보정, C12)
            # (r2 F2-03) -z: 경로를 따옴표로 감싸거나 앞뒤 공백을 잘라 내지 않는다
            p_diff = git("-c", "core.quotepath=false", "-c", "diff.renames=false", "diff", "--no-renames", "--name-only", "-z",
                         f"{target_sha_val}..HEAD")
            if p_diff.returncode == 0:
                target_slices_raw = _load_slices_at_commit(target_sha_val)
                target_slices_loaded = target_slices_raw is not None
                target_slices = target_slices_raw if target_slices_raw is not None else {}
                head_sl = slice_cfg if isinstance(slice_cfg, dict) else {}
                target_sl_raw = target_slices.get(slice_id)
                target_sl = target_sl_raw if isinstance(target_sl_raw, dict) else {}
                head_files = head_sl.get("files") if isinstance(head_sl.get("files"), list) else []
                target_files = target_sl.get("files") if isinstance(target_sl.get("files"), list) else []
                my_files = _unique_strs(
                    [x for x in head_files if isinstance(x, str) and x.strip()]
                    + [x for x in target_files if isinstance(x, str) and x.strip()]
                )
                adapter = _load_adapter_safe()
                tool_cfg_files = _adapter_tool_config_files(adapter)
                my_tests = _unique_strs(
                    _slice_test_scope(head_sl, adapter)
                    + _slice_test_scope(target_sl, adapter)
                )
                my_doc_entries = _unique_strs(
                    _slice_doc_entries(slice_id, head_sl)
                    + _slice_doc_entries(slice_id, target_sl)
                )
                my_ids = {
                    x for x in (
                        slice_id,
                        wo,
                        head_sl.get("wo").strip() if isinstance(head_sl.get("wo"), str) else "",
                        target_sl.get("wo").strip() if isinstance(target_sl.get("wo"), str) else "",
                    )
                    if x
                }
                other_owned_entries: list[str] = []
                for sid, scfg in target_slices.items():
                    if sid != slice_id and isinstance(scfg, dict):
                        scfg_files = scfg.get("files") if isinstance(scfg.get("files"), list) else []
                        other_owned_entries.extend(
                            x for x in scfg_files if isinstance(x, str) and x.strip()
                        )
                        other_owned_entries.extend(_slice_test_scope(scfg, adapter))
                        other_owned_entries.extend(_slice_doc_entries(sid, scfg, exclude_ids=my_ids))
                new_slice_configs: dict[str, dict] = {}
                new_slice_entries: list[tuple[str, list[str]]] = []
                if target_slices_loaded:
                    for sid, scfg in slices_dict.items():
                        if sid != slice_id and sid not in target_slices and isinstance(scfg, dict):
                            scfg_files = scfg.get("files") if isinstance(scfg.get("files"), list) else []
                            entries = _unique_strs(
                                [x for x in scfg_files if isinstance(x, str) and x.strip()]
                                + _slice_test_scope(scfg, adapter)
                                + _slice_doc_entries(sid, scfg, exclude_ids=my_ids)
                            )
                            if entries:
                                new_slice_configs[sid] = scfg
                                new_slice_entries.append((sid, entries))
                target_tree_files: set[str] | None = None
                if new_slice_entries:
                    p_tt = git("-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", "-z", target_sha_val)
                    if p_tt.returncode == 0:
                        target_tree_files = {p for p in p_tt.stdout.split("\0") if p}
                new_slice_verdict_cache: dict[str, tuple[str | None, list[str], str | None]] = {}
                commit_tree_cache: dict[str, dict[str, tuple[str, str]]] = {}

                def _new_slice_verdict_reason(sid: str, path: str) -> str | None:
                    if sid not in new_slice_verdict_cache:
                        new_slice_verdict_cache[sid] = _resolve_new_slice_verdict_scope(
                            sid, new_slice_configs[sid], events, required_gates, adapter
                        )
                    t_s, ts_entries, err_reason = new_slice_verdict_cache[sid]
                    if err_reason is not None or t_s is None:
                        return err_reason or "자기 판정 기록 없음"
                    if not any(_path_matches_entry(path, entry) for entry in ts_entries):
                        return f"판정 시점 {sid} 범위 밖"
                    if not _same_blob_in_trees(t_s, "HEAD", path, commit_tree_cache):
                        return "판정 뒤 내용 바뀜"
                    return None

                diff_paths = [line for line in p_diff.stdout.split("\0") if line]
                old_lock_info = _load_lock_map_at_commit(target_sha_val)
                new_lock_info = _load_lock_map_at_commit("HEAD")
                locked_targets = set(_load_locked_targets())
                if old_lock_info is not None:
                    locked_targets.update(old_lock_info[0].keys())
                if new_lock_info is not None:
                    locked_targets.update(new_lock_info[0].keys())
                for raw_path in diff_paths:
                    if raw_path.startswith("reports/") or raw_path == "docs/HANDOFF.md":
                        continue
                    if raw_path == "config/test_lock.json":
                        if old_lock_info is None or new_lock_info is None:
                            c6_blocked.append(raw_path)
                            continue
                        old_lock_map, old_wrap = old_lock_info
                        new_lock_map, new_wrap = new_lock_info
                        if old_wrap != new_wrap or (not new_lock_map and bool(old_lock_map)):
                            c6_blocked.append(raw_path)
                            continue
                        changed_keys = [
                            k
                            for k in sorted(set(old_lock_map) | set(new_lock_map))
                            if old_lock_map.get(k) != new_lock_map.get(k)
                        ]
                        if not changed_keys:
                            c6_ignored.append(raw_path)
                            continue
                        lock_ok = True
                        first_lock_reason: str | None = None
                        for k in changed_keys:
                            if (
                                any(_path_matches_entry(k, f) for f in my_files)
                                or any(_path_matches_entry(k, t) for t in my_tests)
                                or any(_path_matches_entry(k, d) for d in my_doc_entries)
                                or k == "docs/PRODUCT.md"
                                or k == "config/gates.toml"
                            ):
                                lock_ok = False
                                break
                            if any(_path_matches_entry(k, entry) for entry in other_owned_entries):
                                continue
                            matching_new_key_sids = (
                                [
                                    sid
                                    for sid, entries in new_slice_entries
                                    if any(_path_matches_entry(k, entry) for entry in entries)
                                ]
                                if target_slices_loaded and target_tree_files is not None and k not in target_tree_files
                                else []
                            )
                            key_covered = False
                            key_first_reason: tuple[str, str] | None = None
                            for sid in matching_new_key_sids:
                                reason = _new_slice_verdict_reason(sid, k)
                                if reason is None:
                                    key_covered = True
                                    break
                                if key_first_reason is None:
                                    key_first_reason = (sid, reason)
                            if not key_covered:
                                lock_ok = False
                                if key_first_reason is not None and first_lock_reason is None:
                                    first_lock_reason = f"새 슬라이스 {key_first_reason[0]}: {key_first_reason[1]}"
                                break
                        if lock_ok:
                            c6_ignored.append(raw_path)
                        else:
                            c6_blocked.append(raw_path)
                            if first_lock_reason is not None:
                                c6_new_slice_reasons[raw_path] = first_lock_reason
                        continue
                    is_my_or_gate = (
                        any(_path_matches_entry(raw_path, f) for f in my_files)
                        or any(_path_matches_entry(raw_path, t) for t in my_tests)
                        or any(_path_matches_entry(raw_path, d) for d in my_doc_entries)
                        or raw_path == "docs/PRODUCT.md"
                        or raw_path == "config/gates.toml"
                    )
                    if is_my_or_gate:
                        c6_blocked.append(raw_path)
                    elif any(_path_matches_entry(raw_path, entry) for entry in other_owned_entries):
                        c6_ignored.append(raw_path)
                    elif raw_path in locked_targets:
                        c6_blocked.append(raw_path)
                    elif _is_lead_owned_path(raw_path, tool_cfg_files):
                        c6_ignored.append(raw_path)
                    else:
                        matching_new_sids = (
                            [
                                sid
                                for sid, entries in new_slice_entries
                                if any(_path_matches_entry(raw_path, entry) for entry in entries)
                            ]
                            if target_slices_loaded and target_tree_files is not None and raw_path not in target_tree_files
                            else []
                        )
                        if matching_new_sids:
                            covered = False
                            first_reason: tuple[str, str] | None = None
                            for sid in matching_new_sids:
                                reason = _new_slice_verdict_reason(sid, raw_path)
                                if reason is None:
                                    covered = True
                                    break
                                if first_reason is None:
                                    first_reason = (sid, reason)
                            if covered:
                                c6_ignored.append(raw_path)
                            else:
                                c6_blocked.append(raw_path)
                                if first_reason is not None:
                                    c6_new_slice_reasons[raw_path] = f"새 슬라이스 {first_reason[0]}: {first_reason[1]}"
                        else:
                            c6_blocked.append(raw_path)
        c6_ignored = c6_ignored[:20]

        if c6_blocked or closed_tag_exists:
            if c6_blocked:
                shown_items = [
                    f"{p} ({c6_new_slice_reasons[p]})"
                    if p in c6_new_slice_reasons
                    else p
                    for p in c6_blocked[:10]
                ]
                shown = ", ".join(shown_items) + (" …" if len(c6_blocked) > 10 else "")
                slices_note = (
                    " 판정 시점 slices.toml 을 읽지 못해 다른 슬라이스 소유를 인정하지 않음."
                    if not target_slices_loaded
                    else ""
                )
                blockers.append(
                    f"C6: 판정 이후 변경 경로({shown})가 이 슬라이스 · 잠금 · 게이트 설정 범위에 있거나 종료 태그가 이미 존재합니다.{slices_note} "
                    f"변경이 판정 뒤 커밋이면 커밋한 다음 최종 판정을 다시 실행하세요: {gates_cmd} (종료 태그가 이미 있으면 옮기지 않는다)"
                )
            else:
                blockers.append(
                    "C6: 종료 태그가 이미 존재합니다. "
                    f"변경이 판정 뒤 커밋이면 커밋한 다음 최종 판정을 다시 실행하세요: {gates_cmd} (종료 태그가 이미 있으면 옮기지 않는다)"
                )

        # C7: 분류 위험도가 medium · high 인데 마지막 판정 실행 이후 review_run 이 없거나, 그 마지막 것의 contract_defects > 0
        c7_review: dict | None = None
        if risk in ("medium", "high"):
            c7_fail = False
            c7_detail = ""
            if final_verdict_idx == -1:
                c7_fail = True
            else:
                all_lock_indices = wo_test_lock_indices(events, wo)
                post_reviews = [
                    events[idx]
                    for idx in range(final_verdict_idx + 1, len(events))
                    if isinstance(events[idx], dict)
                    and events[idx].get("kind") == "review_run"
                    and events[idx].get("wo") == wo
                    and review_scope(events, idx, wo, all_lock_indices, slice_id=slice_id) == "impl"
                ]
                # (r1 F-04) 결함 수는 정수 0 만 통과 — 0.0 · 음수 · NaN · bool 은 결함 0 이 아니다 (mark.py 는 정수만 쓴다)
                def zero_defects(rv: object) -> bool:
                    return type(rv) is int and rv == 0

                def allowed(path: str) -> bool:
                    return path.startswith("reports/") or path == "docs/HANDOFF.md"

                if post_reviews:
                    last_post = post_reviews[-1]
                    if not zero_defects(last_post.get("contract_defects")):
                        c7_fail = True
                    else:
                        c7_review = {"head": last_post.get("head"), "round": last_post.get("round"), "reused": False}
                else:
                    # WO-H200: 판정 재실행 앞의 마지막 검토를 참조한다 — 검토 시점 커밋과 판정 대상의 차이가
                    # reports/** · docs/HANDOFF.md 뿐일 때만(코드 · 시험 잠금 · 게이트 설정이 같음). 아니면 재검토.
                    # (r1 F-01) 구현 검토(S9)만 참조한다: 이 WO 의 마지막 시험 잠금 · H3 승인 뒤에 적힌 검토만.
                    # 그 앞의 검토는 명세 · 시험(S5) 검토다.
                    # (r2 F2-01) 잠금과 H3 가 둘 다 판정 앞에 있어야 하고, 경계는 둘 중 늦은 것. wo 없는 잠금은
                    # 이 WO 의 첫 기록 뒤의 것만 이 WO 의 잠금으로 본다(앞 WO 의 잠금이 섞이지 않게)
                    pre_locks = wo_test_lock_indices(events[:final_verdict_idx], wo, after_first_wo_for_legacy=True)
                    last_lock = pre_locks[-1] if pre_locks else -1
                    last_h3 = -1
                    for idx, e in enumerate(events[:final_verdict_idx]):
                        if isinstance(e, dict) and e.get("kind") == "human_wait_end" and e.get("wo") == wo and e.get("stage") == "H3":
                            last_h3 = idx
                    boundary = max(last_lock, last_h3)
                    pre_reviews = [
                        e for e in events[boundary + 1:final_verdict_idx]
                        if isinstance(e, dict)
                        and e.get("kind") == "review_run"
                        and e.get("wo") == wo
                        and e.get("scope") != "tests"
                    ] if last_lock >= 0 and last_h3 >= 0 else []
                    c7_fail = True
                    cand = final_verdict.get("candidate_digest") if isinstance(final_verdict, dict) else None
                    if not pre_reviews:
                        c7_detail = " 판정 앞에 이 WO 의 시험 잠금 · H3 뒤에 적힌 구현 검토가 없습니다."
                    elif isinstance(cand, str) and cand.strip():
                        # (r1 F-03) 커밋 전 작업 트리로 돌린 판정은 검토 시점 커밋과 비교할 수 없다
                        c7_detail = " 마지막 판정이 커밋 전 작업 트리(evidence dirty)라 원검토를 참조할 수 없습니다."
                    elif not (is_target_ancestor and target_sha_val):
                        # (r3 F3-02) 판정 대상이 HEAD 의 조상이 아니면 검토 시점과 비교하지 않는다
                        c7_detail = " 판정 대상(target_sha)이 HEAD 의 조상 커밋이 아니라 원검토를 참조할 수 없습니다."
                    else:
                        prev = pre_reviews[-1]
                        head = prev.get("head")
                        head_s = head.strip().lower() if isinstance(head, str) else ""
                        # (r1 F-02) 검토 시점은 커밋 해시로만 — HEAD · 가지 이름 · 태그는 지금 시점으로 풀린다
                        if not zero_defects(prev.get("contract_defects")):
                            pass
                        elif not re.fullmatch(r"[0-9a-f]{7,40}", head_s):
                            c7_detail = f" 참조할 검토의 head 가 커밋 해시가 아닙니다: {head!r}"
                        else:
                            p_h = git("rev-parse", "--verify", "--quiet", head_s + "^{commit}")
                            full = p_h.stdout.strip().lower()
                            if p_h.returncode == 0 and full.startswith(head_s):
                                p_rd = git("-c", "diff.renames=false", "diff", "--no-renames", "--name-only", "-z",
                                           full, target_sha_val)
                                # (r1 F-03) 작업 트리의 커밋 안 된 변경도 본다 (추적 파일만)
                                p_st = git("status", "--porcelain", "-z", "-uno", "--no-renames")
                                if p_rd.returncode == 0 and p_st.returncode == 0:
                                    changed = [ln for ln in p_rd.stdout.split("\0") if ln]
                                    dirty = [ln[3:] for ln in p_st.stdout.split("\0") if len(ln) > 3]
                                    outside = [c for c in changed + dirty if not allowed(c)]
                                    if not outside:
                                        c7_fail = False
                                        c7_review = {"head": full, "round": prev.get("round"), "reused": True}
                                    else:
                                        c7_detail = (" 검토 뒤 바뀐 경로: " + ", ".join(outside[:5])
                                                     + (" …" if len(outside) > 5 else ""))
            if c7_fail:
                blockers.append(
                    "C7: 위험도 medium/high 작업에서 판정 이후 S9 검토 기록이 없거나 결함(contract_defects > 0)이 남아있습니다. "
                    f"판정 대상이 마지막 검토 시점과 reports/** · docs/HANDOFF.md 밖에서 다르면 다시 검토하고 기록하세요: {review_impl_cmd}"
                    + c7_detail
                )

        # C9: 위험도별 G6 생존 변이 처리 (high·미분류=H9 필수 / medium=새 생존 변이마다 종료 기록 이유 / low=표시 후 통과)
        if final_verdict_events:
            mut_info = _verdict_mutation_info(final_verdict_events, lroot, wo=wo, slice_id=slice_id, exclude_ids=c9_exclude_ids)
            surv = mut_info["survived"]
            if surv is not None and surv >= 1 and not has_h9_after:
                new_survs = mut_info["new_survivors"]
                seen_survs = mut_info["seen_before"]
                new_labels = [_mutant_label(r) for r in new_survs]
                h9_guide = _wait_guidance("H9", wo, "1")
                if c9_risk == "low":
                    if mut_info["has_records"]:
                        new_desc = ", ".join(new_labels) if new_labels else "없음"
                        notes.append(
                            f"C9 (위험 low — 통과): G6 생존 변이 {surv}개 "
                            f"(새 생존 {len(new_labels)}개: {new_desc} · 이전에도 생존 {len(seen_survs)}개)"
                        )
                    else:
                        notes.append(f"C9 (위험 low — 통과): G6 생존 변이 {surv}개 (새 생존 목록 없음)")
                elif c9_risk == "medium":
                    if mut_info["has_records"]:
                        if not new_survs:
                            notes.append(
                                f"C9 (위험 medium — 통과): G6 생존 변이 {surv}개 "
                                f"(새 생존 0개 · 이전에도 생존 {len(seen_survs)}개)"
                            )
                        else:
                            closure_paths = _find_closure_paths(slice_id, wo, lroot)
                            closure_text = _read_closure_text(closure_paths)
                            missing_ids = [
                                label for label in new_labels
                                if not _has_mutant_reason(closure_text, label)
                            ]
                            if not missing_ids:
                                ref_name = closure_paths[0].name if closure_paths else f"{wo}-closure.md"
                                notes.append(
                                    f"C9 (위험 medium — 통과): G6 생존 변이 {surv}개 "
                                    f"(새 생존 {len(new_labels)}개 모두 {ref_name} 에 이유 기록)"
                                )
                            else:
                                example_lines = " ; ".join(f"- {mid}: <한 줄 이유>" for mid in missing_ids)
                                blockers.append(
                                    f"C9 (위험 medium): 최종 판정의 G6 생존 변이 {surv}개 중 새 생존 변이 "
                                    f"{len(missing_ids)}개에 종료 기록 이유가 없습니다: {', '.join(missing_ids)}. "
                                    f"reports/{wo}-closure.md 에 변이별 한 줄 이유를 남기세요 ({example_lines}) "
                                    f"또는 H9 판정을 기록하세요 — {h9_guide}"
                                )
                    else:
                        blockers.append(
                            f"C9 (위험 medium): 최종 판정의 G6 생존 변이가 {surv}개 남았으나 "
                            f"새 생존 변이 목록(survived_records)이 없어 이유 대조를 할 수 없습니다. "
                            f"H9 판정을 기록하세요 — {h9_guide}"
                        )
                else:
                    blockers.append(
                        f"C9: 최종 판정의 G6 생존 변이가 {surv}개 남았으나 판정 뒤 H9 사람 판정 기록이 없습니다. "
                        f"기록하세요 — {h9_guide}"
                    )

    approvals_doc: dict | None = None
    if args.check == "close":
        # WO-H202 C8: 이 WO 에 배정된 승인 결정이 시험 · 이월 · 변경 · (없음) 중 어디로 갔는지 (보고 항목은 evidence)
        try:
            import approvals as _approvals  # noqa: PLC0415
            approvals_doc = _approvals.audit(wo)
        except Exception as err:  # noqa: BLE001
            approvals_doc = {"error": str(err)}
            blockers.append(f"C8: 승인 대조를 할 수 없습니다 ({err}). reports/decisions.md · docs/approvals.json 을 확인하세요: "
                            f"python harness/approvals.py --wo {wo}")
        else:
            if approvals_doc.get("blockers"):
                blockers.append("C8: 배정된 승인 결정의 지키는 테스트가 정해지지 않았습니다 — reports/decisions.md 의 "
                                "지키는 테스트 칸을 채우세요: " + " ; ".join(approvals_doc["blockers"]))

    last_verdict_ev: dict[str, Any] | None = None
    if final_verdict is not None:
        last_verdict_ev = {
            "passed": True if is_composite else final_verdict.get("passed"),
            "target_sha": final_verdict.get("target_sha"),
            "failed_cases": agg_failed_cases,
            "g0_violations": agg_g0_viol,
        }
        if is_composite:
            last_verdict_ev["composite"] = [e.get("run_file") for e in final_verdict_events]

    assigned = _load_slice_assigned(slice_id, wo)
    evidence: dict[str, Any] = {
        "wo": wo,
        "base_tag": base_tag,
        "base_tag_exists": base_tag_exists,
        "closed_tag": closed_tag,
        "closed_tag_exists": closed_tag_exists,
        "wo_class": wo_cls,
        "risk": risk,
        "has_h3": has_h3,
        "c7_review": c7_review if args.check == "close" else None,
        "approvals": approvals_doc,
        "last_verdict": last_verdict_ev,
        "assigned": assigned,
    }
    if args.check == "close":
        evidence["c6_ignored"] = c6_ignored

    doc: dict[str, Any] = {
        "slice": slice_id,
        "stage": stage,
        "next": next_action,
        "commands": commands,
        "stage_tools": stage_tools,
        "blockers": blockers,
        "evidence": evidence,
    }
    if preview is not None:
        doc["preview"] = preview
    if notes:
        doc["notes"] = notes

    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=2, default=str))  # WO-H202 r1 F-04: TOML 날짜 값
    else:
        print(f"상태: {stage}")
        if next_action:
            print(f"다음: {next_action}")
        else:
            print("다음: 없음")
        if assigned:
            print("배정: " + ", ".join(f"{k}={v}" for k, v in assigned.items()))
        if preview is not None:
            print(f"미리 보기: {preview['label']} (대상 {preview['target_sha'][:7]})")
            print(preview["notice"])
        for cmd in commands:
            print(f"  $ {cmd}")
        if stage_tools:
            print("이 단계 도구:")
            for tool in stage_tools:
                print(f"  - {tool['cmd']} — {tool['purpose']}")
        for note in notes:
            print(note)
        if blockers:
            print("막힘:")
            for b in blockers:
                print(f"  - {b}")

    if args.check is not None:
        return 1 if blockers else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
