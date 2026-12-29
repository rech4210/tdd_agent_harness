"""KPI 집계: reports/events.jsonl + reports/spec_issues.md → reports/kpi.md

원칙
- 핵심 지표는 스크립트가 자동으로 남긴 이벤트에서만 계산한다 (자기 보고 · 사람 기억 불신, P5).
- 사람이 남긴 mark.py 기록은 '보조'로 따로 표시한다. 없어도 표는 채워진다.
- 명세 변경 건수 하나로 판단하지 않는다. 여러 지표를 함께 본다.

사용: python harness/kpi.py
"""

from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from events import EVENTS, LEGACY_REVIEW_ROUTE, ROOT, current_base_tag, ledger_root, read_events
try:
    from harness import textio
except ImportError:  # harness/ 를 sys.path 에 두고 실행할 때
    import textio

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

# 선택적 보조 도구 참조 (부재 환경에서는 조용히 비활성화)
_scripts_dir = ROOT / "scripts"
if _scripts_dir.is_dir() and str(_scripts_dir) not in sys.path:
    sys.path.insert(0, str(_scripts_dir))
try:
    import claims_reader
except ModuleNotFoundError as ex:
    if ex.name != "claims_reader":
        raise
    claims_reader = None  # type: ignore[assignment]

def _decision_reader():
    """Load the private decision reader only when decision data exists."""
    try:
        import check_docs_fresh
    except ModuleNotFoundError as ex:
        if ex.name != "check_docs_fresh":
            raise
        return None
    return check_docs_fresh

ISSUES = ROOT / "reports" / "spec_issues.md"
OUT = ROOT / "reports" / "kpi.md"
OUT_TIMING = ROOT / "reports" / "tdd-timing.md"


def parse_seconds(sec: Any) -> float | None:
    if isinstance(sec, bool):
        return None
    if not isinstance(sec, (int, float)):
        return None
    if math.isnan(sec) or math.isinf(sec):
        return None
    if sec < 0:
        return None
    return float(sec)


def is_proven_activity(e: Any) -> bool:
    if not isinstance(e, dict):
        return False
    return (
        e.get("time_scope") == "model_activity"
        and e.get("time_source") == "measured_activity_intervals"
    )


def parse_ts_safe(val: Any) -> datetime | None:
    if not isinstance(val, str) or not val.strip():
        return None
    try:
        s = val.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return None


def ts(e: dict) -> datetime:
    return datetime.strptime(e["ts"], "%Y-%m-%dT%H:%M:%SZ")


def minutes(a: datetime, b: datetime) -> float:
    return round((b - a).total_seconds() / 60, 1)


def full_run(e: dict) -> bool:
    return not e.get("only")


def is_verdict_run(e: dict) -> bool:
    if not isinstance(e, dict) or e.get("kind") != "gate_run":
        return False
    if "purpose" in e:
        return e.get("purpose") == "verdict"
    return not e.get("only")


def issued_at(wo: str, events: list[dict] | None = None) -> datetime | None:
    """지시서 발행 시각 = 기준 태그(예: WO-02 → wo02-base)의 태그 시각(UTC). 없으면 None."""
    tag, _ = current_base_tag(events or [], wo, ROOT)
    p = subprocess.run(
        ["git", "for-each-ref", f"refs/tags/{tag}", "--format=%(taggerdate:iso-strict)"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    text = p.stdout.strip()
    if not text:
        return None
    return datetime.fromisoformat(text).astimezone(timezone.utc).replace(tzinfo=None)


def _dedup_model_usage(events: list[dict]) -> list[dict]:
    """같은 (agent, run_id) 의 model_usage 중 마지막 기록(정정본 포함)만 남긴다."""
    last_idx_by_key: dict[tuple[Any, Any], int] = {}
    for idx, e in enumerate(events):
        if not isinstance(e, dict) or e.get("kind") != "model_usage":
            continue
        run_id = e.get("run_id")
        if run_id is not None:
            last_idx_by_key[(e.get("agent"), run_id)] = idx
    out: list[dict] = []
    for idx, e in enumerate(events):
        if not isinstance(e, dict) or e.get("kind") != "model_usage":
            continue
        run_id = e.get("run_id")
        if run_id is not None and last_idx_by_key.get((e.get("agent"), run_id)) != idx:
            continue
        out.append(e)
    return out


def assignments() -> dict[str, dict]:
    import tomllib

    from paths import ASSIGNMENTS as path
    return tomllib.loads(path.read_text(encoding="utf-8")).get("slice", {}) if path.exists() else {}


_REV_HEX_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def _harness_rev_at(commit_sha: Any, cache: dict[str, str]) -> str:
    """판정 커밋 안의 harness/UPSTREAM 앞 7자리를 돌려준다. 없거나 조회 실패면 '미확인'(현재 판 폴백 금지)."""
    if not isinstance(commit_sha, str):
        return "미확인"
    sha = commit_sha.strip()
    if not _REV_HEX_RE.fullmatch(sha):
        return "미확인"
    if sha in cache:
        return cache[sha]
    try:
        p = subprocess.run(
            ["git", "show", f"{sha}:harness/UPSTREAM"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        cache[sha] = "미확인"
        return "미확인"
    if p.returncode != 0:
        cache[sha] = "미확인"
        return "미확인"
    first_line = next((ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()), "")
    rev = first_line[:7].lower() if _REV_HEX_RE.fullmatch(first_line) else "미확인"
    cache[sha] = rev
    return rev


def _is_delegated(e: dict) -> bool:
    return e.get("delegated") is True


def _pair_waits(events: list[dict]) -> dict[str, Any]:
    """human_wait_start / human_wait_end 를 2단계로 짝짓는다 (WO-H239 B).

    1단계: (wo, stage, delegated) 완전 일치 FIFO 매칭 (교차된 단독 위임 종료 B5b 보존).
    2단계: 남은 미매칭 start/end 를 (wo, stage) 기준으로 사건 순서(s_idx < e_idx)에 맞춰 짝짓고,
           시작·끝 중 하나라도 delegated=true 면 위임 승인으로 분류한다 (시작·끝 표기가 엇갈린 위임 H3 사례).
    """
    starts_exact: dict[tuple[str, str, bool], list[int]] = defaultdict(list)
    pairs: list[tuple[int, int, bool]] = []
    start_to_end: dict[int, int] = {}
    end_to_start: dict[int, int] = {}
    unmatched_starts: list[int] = []
    unmatched_ends: list[int] = []

    for idx, e in enumerate(events):
        if not isinstance(e, dict):
            continue
        kind = e.get("kind")
        if kind not in ("human_wait_start", "human_wait_end"):
            continue
        wo = str(e.get("wo") or "")
        stage = str(e.get("stage") or "")
        is_del = _is_delegated(e)
        if kind == "human_wait_start":
            starts_exact[(wo, stage, is_del)].append(idx)
        elif kind == "human_wait_end":
            key = (wo, stage, is_del)
            if starts_exact[key]:
                s_idx = starts_exact[key].pop(0)
                pairs.append((s_idx, idx, is_del))
                start_to_end[s_idx] = idx
                end_to_start[idx] = s_idx
            else:
                unmatched_ends.append(idx)

    for idxs in starts_exact.values():
        unmatched_starts.extend(idxs)
    unmatched_starts.sort()

    rem_starts: dict[tuple[str, str], list[int]] = defaultdict(list)
    for s_idx in unmatched_starts:
        se = events[s_idx]
        rem_starts[(str(se.get("wo") or ""), str(se.get("stage") or ""))].append(s_idx)

    still_orphan_ends: list[tuple[int, bool]] = []
    for e_idx in unmatched_ends:
        ee = events[e_idx]
        key = (str(ee.get("wo") or ""), str(ee.get("stage") or ""))
        bucket = rem_starts[key]
        match_pos = next((i for i, s_idx in enumerate(bucket) if s_idx < e_idx), None)
        if match_pos is not None:
            s_idx = bucket.pop(match_pos)
            is_del = _is_delegated(events[s_idx]) or _is_delegated(ee)
            pairs.append((s_idx, e_idx, is_del))
            start_to_end[s_idx] = e_idx
            end_to_start[e_idx] = s_idx
        else:
            still_orphan_ends.append((e_idx, _is_delegated(ee)))

    open_starts: list[tuple[int, bool]] = []
    for bucket in rem_starts.values():
        for s_idx in bucket:
            open_starts.append((s_idx, _is_delegated(events[s_idx])))
    open_starts.sort(key=lambda x: x[0])
    pairs.sort(key=lambda x: (x[0], x[1]))

    delegated_start_idxs = {s_idx for s_idx, _, is_del in pairs if is_del} | {
        s_idx for s_idx, is_del in open_starts if is_del
    }
    return {
        "pairs": pairs,
        "open_starts": open_starts,
        "orphan_ends": still_orphan_ends,
        "start_to_end": start_to_end,
        "end_to_start": end_to_start,
        "delegated_start_idxs": delegated_start_idxs,
        "pair_delegated_by_end": {e_idx: is_del for _, e_idx, is_del in pairs},
        "pair_delegated_by_start": {s_idx: is_del for s_idx, _, is_del in pairs},
    }


def delegated_wait_stats(evs: list[dict]) -> tuple[int, int]:
    """위임 승인 대기(시작 또는 끝이 delegated=true) 건수와 결정 수 합계를 반환한다 (WO-H219 HW-34 · WO-H239 B)."""
    wi = _pair_waits(evs)
    delegated_count = 0
    delegated_decisions = 0
    for _, e_idx, is_del in wi["pairs"]:
        if is_del:
            delegated_count += 1
            delegated_decisions += int(evs[e_idx].get("decisions") or 0)
    for _, is_del in wi["open_starts"]:
        if is_del:
            delegated_count += 1
    for e_idx, is_del in wi["orphan_ends"]:
        if is_del:
            delegated_count += 1
            delegated_decisions += int(evs[e_idx].get("decisions") or 0)
    return delegated_count, delegated_decisions


def wait_stats(evs: list[dict]) -> tuple[str, int, int]:
    wi = _pair_waits(evs)
    total_wait = 0.0
    human_starts = 0
    human_ends = 0
    human_open = 0
    decisions_sum = 0

    for s_idx, e_idx, is_del in wi["pairs"]:
        if is_del:
            continue
        human_starts += 1
        human_ends += 1
        total_wait += minutes(ts(evs[s_idx]), ts(evs[e_idx]))
        decisions_sum += int(evs[e_idx].get("decisions") or 0)

    for _, is_del in wi["open_starts"]:
        if is_del:
            continue
        human_starts += 1
        human_open += 1

    for e_idx, is_del in wi["orphan_ends"]:
        if is_del:
            continue
        human_ends += 1
        decisions_sum += int(evs[e_idx].get("decisions") or 0)

    if human_starts == 0 and human_ends == 0:
        return "기록 없음", 0, 0

    total_wait = round(total_wait, 1)
    if human_open > 0:
        wait_text = f"{total_wait:.1f} (진행 중 {human_open})"
    else:
        wait_text = f"{total_wait:.1f}"

    return wait_text, human_starts, decisions_sum


def human_minutes(evs: list[dict]) -> float | None:
    open_: dict[str, datetime] = {}
    total = 0.0
    pairs = 0
    for e in evs:
        if e.get("kind") == "human_start" and e.get("stage"):
            open_[e["stage"]] = ts(e)
        elif e.get("kind") == "human_end" and e.get("stage") and e["stage"] in open_:
            start_t = open_.pop(e["stage"])
            total += minutes(start_t, ts(e))
            pairs += 1
    if pairs == 0:
        return None
    return round(total, 1)


def delegation_feedback_count(wo: str, default_count: int) -> str:
    del_file = ROOT / "config" / "delegation.toml"
    if not del_file.is_file():
        return str(default_count)
    try:
        import tomllib

        del_doc = tomllib.loads(del_file.read_text(encoding="utf-8"))
        del_sec = del_doc.get("delegation", {})
        if not isinstance(del_sec, dict):
            return str(default_count)
        feedback_key = del_sec.get("feedback_key")
        record_tmpl = del_sec.get("record")
        if not (isinstance(feedback_key, str) and feedback_key and isinstance(record_tmpl, str) and "{job}" in record_tmpl):
            return str(default_count)
    except Exception:
        return str(default_count)

    wo_file = ROOT / "work_orders" / f"{wo}.md"
    if not wo_file.is_file():
        return str(default_count)
    try:
        text = wo_file.read_text(encoding="utf-8")
    except Exception:
        return str(default_count)
    m = re.search(r"```yaml\n(.*?)```", text, re.S)
    if not m:
        return str(default_count)
    job_val = None
    for line in m.group(1).splitlines():
        km = re.match(r"^([a-z_]+):\s*(\S+)", line)
        if km and km.group(1) == "job":
            job_val = km.group(2)
            break
    if not job_val:
        return str(default_count)

    if not re.fullmatch(r"[A-Za-z0-9._-]+", job_val) or job_val in (".", ".."):
        return "기록 없음"

    if (
        Path(record_tmpl).is_absolute()
        or record_tmpl.startswith("/")
        or record_tmpl.startswith("\\")
        or bool(re.match(r"^[A-Za-z]:", record_tmpl))
        or ".." in Path(record_tmpl).parts
        or ".." in record_tmpl.replace("\\", "/").split("/")
    ):
        return "기록 없음"

    rel_record = record_tmpl.replace("{job}", job_val)
    rec_path = ROOT / rel_record
    try:
        resolved_path = rec_path.resolve()
        root_resolved = ROOT.resolve()
        is_inside = (
            resolved_path.is_relative_to(root_resolved)
            and resolved_path != root_resolved
        )
    except Exception:
        is_inside = False

    if not is_inside or not resolved_path.is_file():
        return "기록 없음"

    try:
        import json

        rec_text = resolved_path.read_bytes().decode("utf-8-sig")
        rec_data = json.loads(rec_text)
        if not isinstance(rec_data, dict):
            return "기록 없음"
        if feedback_key not in rec_data:
            return "기록 없음"
        val = rec_data[feedback_key]
        if type(val) is int and val >= 0:
            return str(val)
        return "기록 없음"
    except Exception:
        return "기록 없음"


VALID_TIERS = {"T1", "T2", "T3"}
VALID_RISKS = {"low", "medium", "high"}
VALID_BASES = {"prospective", "retrospective"}


def wo_class_for(events: list[dict], wo: str) -> dict[str, str] | None:
    """작업 지시서의 유효한 분류 정보 {"tier", "risk", "basis"}를 반환한다."""
    last_prospective = None
    last_retrospective = None

    for e in events:
        if not isinstance(e, dict):
            continue
        if e.get("kind") != "wo_class" or e.get("wo") != wo:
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


def per_wo(events: list[dict]) -> list[dict]:
    by_wo: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        if e.get("wo"):
            by_wo[e["wo"]].append(e)
    deduped_usage_by_wo: dict[str, list[dict]] = defaultdict(list)
    for e in _dedup_model_usage(events):
        w = e.get("wo")
        if w:
            deduped_usage_by_wo[w].append(e)
    rows = []
    for wo, evs in sorted(by_wo.items()):
        cf = wo_class_for(events, wo)
        if cf:
            basis_str = "작업 전" if cf.get("basis") == "prospective" else "소급"
            class_str = f"{cf.get('tier')} · {cf.get('risk')} · {basis_str}"
        else:
            class_str = "—"
        gate_runs = [e for e in evs if e.get("kind") == "gate_run"]
        verdict_runs = [e for e in gate_runs if is_verdict_run(e)]
        self_check_runs = [e for e in gate_runs if not is_verdict_run(e)]

        impl = [e for e in verdict_runs if e.get("role") == "implementer"]
        has_impl_gate_run = any(
            isinstance(e, dict) and e.get("kind") == "gate_run" and e.get("role") == "implementer"
            for e in evs
        )
        valid_selftest_runs = [
            e for e in evs
            if isinstance(e, dict) and e.get("kind") == "selftest_run" and is_valid_selftest_event(e)
        ]
        has_flag = any(
            isinstance(e, dict)
            and e.get("kind") == "wo_class"
            and e.get("work_kind") == "self-development"
            for e in evs
        )
        is_flagged_self_dev = (not has_impl_gate_run) and has_flag
        is_legacy_self_dev = (not has_impl_gate_run) and (not has_flag) and (len(valid_selftest_runs) >= 1)

        if has_impl_gate_run:
            impl_count_val: Any = len(impl)
            impl_rerun_val: Any = str(max(len(impl) - 1, 0)) if len(impl) >= 1 else "미관측"
            self_check_str = str(len(self_check_runs))
            self_check_rerun_val: Any = str(max(len(self_check_runs) - 1, 0)) if len(self_check_runs) >= 1 else "미관측"
        elif is_flagged_self_dev:
            impl_count_val = "미관측"
            impl_rerun_val = "미관측"
            if len(valid_selftest_runs) >= 1:
                self_check_str = str(len(valid_selftest_runs))
                self_check_rerun_val = str(max(len(valid_selftest_runs) - 1, 0))
            else:
                self_check_str = "미관측"
                self_check_rerun_val = "미관측"
        elif is_legacy_self_dev:
            impl_count_val = "미관측"
            impl_rerun_val = "미관측"
            self_check_str = str(len(valid_selftest_runs))
            self_check_rerun_val = str(max(len(valid_selftest_runs) - 1, 0))
        else:
            impl_count_val = len(impl)
            impl_rerun_val = "미관측"
            self_check_str = str(len(self_check_runs))
            self_check_rerun_val = "미관측"

        fb_runs = [e for e in evs if e.get("kind") == "feedback_run"]
        if is_flagged_self_dev:
            del_val = delegation_feedback_count(wo, -1)
            if re.fullmatch(r"\d+", del_val):
                fb_count: Any = del_val
            elif len(fb_runs) > 0:
                fb_count = str(len(fb_runs))
            else:
                fb_count = "미관측"
        else:
            fb_count = delegation_feedback_count(wo, len(fb_runs))
        green_idx = next((i for i, e in enumerate(impl) if e.get("passed") and full_run(e)), None)
        violations = [e.get("g0_violations") or 0 for e in impl if e.get("g0_violations") is not None]
        review = sorted({p for e in impl for p in e.get("review_required", [])})
        # 시작점은 지시서 발행(기준 태그) 시각. 태그가 없으면 첫 이벤트로 대신하고 표에 표시한다
        current_tag, _ = current_base_tag(events, wo, ROOT)
        current_sha = ""
        if current_tag:
            p_cur = subprocess.run(
                ["git", "rev-parse", "--verify", "-q", f"refs/tags/{current_tag}^{{commit}}"],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            if p_cur.returncode == 0:
                current_sha = p_cur.stdout.strip()
        issued = issued_at(wo, events)
        first = issued or (ts(evs[0]) if (evs and evs[0].get("ts")) else datetime.min)
        green = ts(impl[green_idx]) if (green_idx is not None and impl[green_idx].get("ts")) else None
        if issued is not None:
            passing_full = [e for e in impl if e.get("passed") and full_run(e) and e.get("ts")]
            matched = []
            for e in passing_full:
                if ts(e) < issued:
                    continue
                eb = str(e.get("base") or "").strip()
                if not eb:
                    matched.append(e)
                    continue
                if (current_tag and eb == current_tag) or (
                    current_sha and len(eb) >= 7 and (current_sha.startswith(eb) or eb.startswith(current_sha))
                ):
                    matched.append(e)
            lead_ev = matched[0] if matched else None
            lead_green = ts(lead_ev) if lead_ev is not None else None
        else:
            lead_green = green
        wait_text, blocked_count, decisions_sum = wait_stats(evs)
        delegated_count, delegated_decisions = delegated_wait_stats(evs)
        delegated_str = f"{delegated_count}건 (결정 {delegated_decisions})" if delegated_count > 0 else "0"
        human = human_minutes(evs)
        slice_id = next((e.get("slice") for e in impl if e.get("slice")), "")
        a = assignments().get(slice_id, {})

        amends_by_run: dict[str, str] = {}
        for e in evs:
            if e.get("kind") == "cause_amend":
                rf = e.get("run_file")
                if rf and e.get("cause"):
                    amends_by_run[rf] = e["cause"]

        impl_cause = 0
        test_cause = 0
        harness_cause = 0
        for e in verdict_runs:
            rf = e.get("run_file")
            eff_cause = amends_by_run.get(rf) or e.get("cause")
            role = e.get("role")
            if role == "implementer" and (eff_cause == "implementer" or not eff_cause):
                impl_cause += 1
            elif eff_cause == "test" or (not eff_cause and role == "test_author"):
                test_cause += 1
            elif eff_cause == "harness":
                harness_cause += 1

        amended_runs = {e.get("run_file") for e in verdict_runs if e.get("run_file") and e.get("run_file") in amends_by_run}
        amended_count = len(amended_runs)

        spec_confirmed_human_stops = 0
        evs_wait_info = _pair_waits(evs)
        for idx, e in enumerate(evs):
            if e.get("kind") == "human_wait_start" and idx not in evs_wait_info["delegated_start_idxs"]:
                stage = e.get("stage")
                if stage not in ("H1", "H2"):
                    spec_confirmed_human_stops += 1
                elif issued is not None:
                    try:
                        if ts(e) > issued:
                            spec_confirmed_human_stops += 1
                    except Exception:
                        pass

        review_runs = [e for e in evs if e.get("kind") == "review_run"]
        round_vals = [e.get("round") for e in review_runs if e.get("round") is not None]
        review_round = max(round_vals) if round_vals else (len(review_runs) if review_runs else 0)
        contract_defects = sum(int(e.get("contract_defects") or 0) for e in review_runs)
        budget_extends = sum(1 for e in evs if e.get("kind") == "budget_extend")
        budget_stops = sum(1 for e in evs if e.get("kind") == "budget_stop")
        fc_vals = [e.get("failed_cases") for e in impl if e.get("failed_cases") is not None]
        failed_cases_str = f"{fc_vals[0]}→{fc_vals[-1]}" if fc_vals else "—"

        if not impl:
            passes_to_green = "미판정"
            first_pass = "기록 없음"
            machine_time_val = "기록 없음"
        else:
            passes_to_green = (green_idx + 1) if green_idx is not None else "미통과"
            first_pass = "예" if impl[0].get("passed") and full_run(impl[0]) else "아니오"
            impl_secs = []
            has_valid_sec = False
            for e in impl:
                s = parse_seconds(e.get("seconds"))
                if s is not None:
                    has_valid_sec = True
                    impl_secs.append(s)
            if not has_valid_sec:
                machine_time_val = "기록 없음"
            else:
                machine_time_val = round(sum(impl_secs) / 60, 1)

        if is_flagged_self_dev:
            assign_val = "미관측"
            passes_to_green_val: Any = "미관측"
            first_pass_val = "미관측"
            most_failed_val = "미관측"
            g0_val: Any = "미관측"
            lead_time_val = "미관측"
            machine_time_final: Any = "미관측"
            review_val = "미관측"
            impl_cause_val = "미관측"
            test_cause_val = "미관측"
            harness_cause_val = "미관측"
            amended_val = "미관측"
            max_rounds_val = "미관측"
            budget_stops_val = str(budget_stops) if budget_stops > 0 else "미관측"
            failed_cases_val = "미관측"
            human_val = "미관측" if human is None else f"{human:.1f}"
        else:
            assign_val = f"{a.get('test_author', '?')} / {a.get('implementer', '?')}" if a else "—"
            passes_to_green_val = passes_to_green
            first_pass_val = first_pass
            most_failed_val = most_common([e.get("first_failed") for e in impl if e.get("first_failed")])
            g0_val = sum(violations)
            lead_time_val = (f"{minutes(first, lead_green)}" + ("" if issued else " (태그 없음, 첫 이벤트 기준)")) if lead_green else "—"
            machine_time_final = machine_time_val
            review_val = ", ".join(review) or "없음"
            impl_cause_val = str(impl_cause)
            test_cause_val = str(test_cause)
            harness_cause_val = str(harness_cause)
            amended_val = str(amended_count)
            max_rounds_val = str(impl_cause)
            budget_stops_val = str(budget_stops)
            failed_cases_val = failed_cases_str
            human_val = "기록 없음" if human is None else f"{human:.1f}"

        wo_impl_usage = [
            e for e in deduped_usage_by_wo.get(wo, [])
            if e.get("role") == "implementer"
        ]
        spec_count = sum(1 for e in wo_impl_usage if e.get("speculative") is True)
        if not wo_impl_usage:
            usage_status = "미수집"
        else:
            collected_cnt = sum(
                1 for e in wo_impl_usage
                if e.get("model_calls") is not None
                or (
                    isinstance(e.get("tokens"), dict)
                    and any(e["tokens"].get(k) is not None for k in ("input", "output", "cache_read"))
                )
            )
            if collected_cnt == 0:
                usage_status = "미수집"
            elif collected_cnt == len(wo_impl_usage):
                usage_status = f"수집 ({collected_cnt}건)"
            else:
                usage_status = f"부분 ({collected_cnt}/{len(wo_impl_usage)}건)"

        rows.append({
            "WO": wo,
            "분류": class_str,
            # 배정이 다른 슬라이스끼리 비교할 때 섞이지 않도록 모델을 함께 적는다
            "배정 (테스트 / 구현)": assign_val,
            "구현 실행 수": impl_count_val,
            "구현 재실행 수": impl_rerun_val,
            "예비": str(spec_count),
            "사용량": usage_status,
            "자체 점검 실행 수": self_check_str,
            "자체 점검 재실행 수": self_check_rerun_val,
            "판정 전 피드백 실행 수": fb_count,
            "전체 통과까지 실행 수": passes_to_green_val,
            "첫 실행 통과": first_pass_val,
            "실패가 가장 많은 게이트": most_failed_val,
            "G0 위반(건)": g0_val,
            "리드타임(분)": lead_time_val,
            "기계 실행 시간(분)": machine_time_final,
            "사람 검토 필요 경로": review_val,
            "구현자 원인 회차": impl_cause_val,
            "테스트 · 재잠금 원인 회차": test_cause_val,
            "하네스 원인 회차": harness_cause_val,
            "원인 정정": amended_val,
            "max_rounds 산정 회차": max_rounds_val,
            "검토 회차": str(review_round),
            "계약 안 결함": str(contract_defects),
            "예산 연장": str(budget_extends),
            "예산 중단": budget_stops_val,
            "실패 사례 (첫→마지막)": failed_cases_val,
            "사람 대기(분, 자동)": wait_text,
            "막힌 지점 수": blocked_count,
            "명세 확정 후 사람 멈춤": str(spec_confirmed_human_stops),
            "결정 수": decisions_sum,
            "위임 승인": delegated_str,
            "사람 시간(분, 보조)": human_val,
        })
    return rows


def approvals(events: list[dict]) -> list[dict]:
    """테스트 승인 대기: 잠금마다 직전 잠금 이후의 H3 근거(사람 H3 끝 · 과거 원장의 자동 승인 기록은 '과거 기록'으로 표시)를
    짝짓는다. 마지막 근거의 WO 로 작성 실행 · 사람 대기를 찾고, 근거가 없으면 '기록 없음'(0 아님) (WO-H77)."""
    rows: list[dict] = []
    approvals_in_interval: list[dict] = []
    h3_pairs_in_interval: dict[str, list[tuple[dict, dict]]] = defaultdict(list)
    wait_info = _pair_waits(events)
    last_author_by_wo: dict[str, dict] = {}
    last_author_any: dict | None = None

    for idx, e in enumerate(events):
        if not isinstance(e, dict):
            continue
        kind = e.get("kind")
        if kind == "gate_run" and e.get("role") == "test_author":
            wo = e.get("wo")
            if wo:
                last_author_by_wo[wo] = e
            last_author_any = e
        elif kind == "human_wait_end" and e.get("stage") == "H3":
            wo = e.get("wo")
            is_del = wait_info["pair_delegated_by_end"].get(idx, _is_delegated(e))
            if is_del:
                approvals_in_interval.append({"type": "위임(lead)", "wo": wo, "event": e})
            else:
                s_idx = wait_info["end_to_start"].get(idx)
                approvals_in_interval.append({"type": "사람", "wo": wo, "event": e})
                if wo and s_idx is not None:
                    h3_pairs_in_interval[wo].append((events[s_idx], e))
        elif kind == "auto_approval":
            wo = e.get("wo")
            # 자동 승인은 제거된 기능(WO-H190): 과거 원장의 기록은 근거로 인정하지 않고 '과거 기록'으로만 표시한다
            approvals_in_interval.append({"type": "과거 자동 승인 기록", "wo": wo, "event": e})
        elif kind == "test_lock":
            if approvals_in_interval:
                last_appr = approvals_in_interval[-1]
                appr_type = last_appr["type"]
                appr_wo = last_appr["wo"] or "기록 없음"
            else:
                appr_type = "기록 없음"
                appr_wo = "기록 없음"

            if appr_wo != "기록 없음":
                pairs = h3_pairs_in_interval.get(appr_wo, [])
                if pairs:
                    last_pair = pairs[-1]
                    wait_val = f"{minutes(ts(last_pair[0]), ts(last_pair[1])):.1f}"
                else:
                    wait_val = "기록 없음"
                author_e = last_author_by_wo.get(appr_wo)
            else:
                wait_val = "기록 없음"
                author_e = last_author_any

            elapsed = minutes(ts(author_e), ts(e)) if author_e else "작성자 실행 기록 없음"

            rows.append({
                "잠금 시각(UTC)": e["ts"],
                "잠금 커밋": e["head"],
                "테스트 파일 수": e.get("files", "?"),
                "작성 완료 → 잠금(분)": elapsed,
                "WO": appr_wo,
                "승인 근거": appr_type,
                "H3 사람 대기(분)": wait_val,
            })

            approvals_in_interval.clear()
            h3_pairs_in_interval.clear()
            # 기존 의미 유지: 한 작성 실행은 한 잠금에만 센다 (WO-H77 리드 보정)
            last_author_by_wo.clear()
            last_author_any = None

    return rows


def most_common(items: list[str]) -> str:
    if not items:
        return "—"
    counts: dict[str, int] = {}
    for x in items:
        counts[x] = counts.get(x, 0) + 1
    max_count = max(counts.values())
    top = [x for x, c in counts.items() if c == max_count]
    return " · ".join(top)


def issues() -> list[dict]:
    if not ISSUES.exists():
        return []
    counts: dict[str, dict[str, int]] = defaultdict(lambda: {"건수": 0, "미정": 0})
    for line in ISSUES.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 7 and re.fullmatch(r"\d+", cells[0]):
            kind = cells[2]
            counts[kind]["건수"] += 1
            counts[kind]["미정"] += "미정" in cells[5]
    return [{"유형": k, **v} for k, v in sorted(counts.items())]


def table(rows: list[dict]) -> str:
    if not rows:
        return "_데이터 없음_\n"
    head = list(rows[0])
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(str(r[h]) for h in head) + " |" for r in rows]
    return "\n".join(lines) + "\n"


def usage_by_role_agent(events: list[dict]) -> list[dict]:
    """역할 × 에이전트별 모델 사용량 집계."""
    deduped = _dedup_model_usage(events)

    by_group: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for e in deduped:
        role = e.get("role", "")
        agent = e.get("agent", "")
        by_group[(role, agent)].append(e)

    rows = []
    for (role, agent), runs in sorted(by_group.items()):
        n_runs = len(runs)

        def format_stat(vals: list[int | None]) -> str:
            known = [v for v in vals if v is not None]
            k_cnt = len(known)
            if k_cnt == 0:
                return "미수집"
            k_sum = sum(known)
            if k_cnt == n_runs:
                return str(k_sum)
            return f"{k_sum} 부분 (확인 {k_cnt}/{n_runs})"

        calls_stat = format_stat([e.get("model_calls") for e in runs])

        in_vals = []
        out_vals = []
        cache_vals = []
        cache_in_input_flags = []
        for e in runs:
            toks = e.get("tokens")
            if isinstance(toks, dict):
                in_vals.append(toks.get("input"))
                out_vals.append(toks.get("output"))
                cache_vals.append(toks.get("cache_read"))
                if "cache_in_input" in toks and toks["cache_in_input"] is not None:
                    cache_in_input_flags.append(toks["cache_in_input"])
            else:
                in_vals.append(None)
                out_vals.append(None)
                cache_vals.append(None)

        in_stat = format_stat(in_vals)
        out_stat = format_stat(out_vals)
        cache_stat = format_stat(cache_vals)

        if True in cache_in_input_flags and False not in cache_in_input_flags:
            cache_in_input_str = "예"
        elif False in cache_in_input_flags and True not in cache_in_input_flags:
            cache_in_input_str = "아니오"
        elif True in cache_in_input_flags and False in cache_in_input_flags:
            cache_in_input_str = "혼합"
        else:
            cache_in_input_str = "—"

        sec_vals = [
            parse_seconds(e.get("seconds"))
            for e in runs
            if is_proven_activity(e) and parse_seconds(e.get("seconds")) is not None
        ]
        if sec_vals:
            min_val = round(sum(sec_vals) / 60, 1)
            if len(sec_vals) == n_runs:
                time_str = f"{min_val}"
            else:
                time_str = f"{min_val} 부분 (확인 {len(sec_vals)}/{n_runs})"
        else:
            time_str = "미수집"

        cap_count = 0
        for e in runs:
            stop = e.get("stop")
            if (isinstance(stop, dict) and stop.get("reason") == "cap") or stop == "cap":
                cap_count += 1

        rows.append({
            "역할": role,
            "에이전트": agent,
            "위임 요청 수": str(n_runs),
            "예비": str(sum(1 for e in runs if e.get("speculative") is True)),
            "모델 내부 호출 수": calls_stat,
            "입력": in_stat,
            "출력": out_stat,
            "캐시": cache_stat,
            "캐시 입력 포함": cache_in_input_str,
            "모델 활동 시간(분)": time_str,
            "상한 도달": str(cap_count),
        })

    return rows


def timing_rows(events: list[dict], rev_cache: dict[str, str] | None = None) -> list[dict]:
    wait_info = _pair_waits(events)
    wait_start_paired_with = wait_info["start_to_end"]
    wait_end_paired_with = wait_info["end_to_start"]
    if rev_cache is None:
        rev_cache = {}

    act_starts: dict[tuple[str, str], list[int]] = defaultdict(list)
    act_start_paired_with: dict[int, int] = {}
    act_end_paired_with: dict[int, int] = {}

    for idx, e in enumerate(events):
        if not isinstance(e, dict):
            continue
        k = e.get("kind")
        wo = str(e.get("wo") or "")
        stage = str(e.get("stage") or "")
        if k == "human_start":
            act_starts[(wo, stage)].append(idx)
        elif k == "human_end":
            if act_starts[(wo, stage)]:
                s_idx = act_starts[(wo, stage)].pop(0)
                act_start_paired_with[s_idx] = idx
                act_end_paired_with[idx] = s_idx

    last_model_idx_by_key: dict[tuple[Any, Any], int] = {}
    for idx, e in enumerate(events):
        if isinstance(e, dict) and e.get("kind") == "model_usage" and e.get("run_id") is not None:
            last_model_idx_by_key[(e.get("agent"), e.get("run_id"))] = idx
    rows = []

    for idx, e in enumerate(events):
        if not isinstance(e, dict):
            continue
        k = e.get("kind")
        wo = str(e.get("wo") or "")

        if k == "human_wait_start":
            stage = str(e.get("stage") or "unknown")
            start_raw = e.get("ts")
            start_dt = parse_ts_safe(start_raw)
            start_str = str(start_raw) if start_dt is not None else "unknown"

            if idx in wait_start_paired_with:
                end_e = events[wait_start_paired_with[idx]]
                end_raw = end_e.get("ts")
                end_dt = parse_ts_safe(end_raw)
                end_str = str(end_raw) if end_dt is not None else "unknown"

                if start_dt is not None and end_dt is not None:
                    delta = (end_dt - start_dt).total_seconds()
                    sec_str = f"{delta:.1f}" if delta >= 0 else "unknown"
                else:
                    sec_str = "unknown"
                kind_label = "위임 승인" if wait_info["pair_delegated_by_start"].get(idx, False) else "사람 대기"
                rows.append({
                    "WO": wo,
                    "종류": kind_label,
                    "구간": stage,
                    "시작(UTC)": start_str,
                    "끝(UTC)": end_str,
                    "시간(초)": sec_str,
                    "출처": "기록",
                    "하네스 판": "—",
                })
            else:
                kind_label = "위임 승인" if _is_delegated(e) else "사람 대기"
                rows.append({
                    "WO": wo,
                    "종류": kind_label,
                    "구간": stage,
                    "시작(UTC)": start_str,
                    "끝(UTC)": "진행 중",
                    "시간(초)": "진행 중",
                    "출처": "기록",
                    "하네스 판": "—",
                })

        elif k == "human_wait_end":
            if idx in wait_end_paired_with:
                continue
            stage = str(e.get("stage") or "unknown")
            end_raw = e.get("ts")
            end_dt = parse_ts_safe(end_raw)
            end_str = str(end_raw) if end_dt is not None else "unknown"
            kind_label = "위임 승인" if _is_delegated(e) else "사람 대기"
            rows.append({
                "WO": wo,
                "종류": kind_label,
                "구간": stage,
                "시작(UTC)": "unknown",
                "끝(UTC)": end_str,
                "시간(초)": "unknown",
                "출처": "기록",
                "하네스 판": "—",
            })

        elif k == "human_start":
            stage = str(e.get("stage") or "unknown")
            start_raw = e.get("ts")
            start_dt = parse_ts_safe(start_raw)
            start_str = str(start_raw) if start_dt is not None else "unknown"

            if idx in act_start_paired_with:
                end_e = events[act_start_paired_with[idx]]
                end_raw = end_e.get("ts")
                end_dt = parse_ts_safe(end_raw)
                end_str = str(end_raw) if end_dt is not None else "unknown"

                if start_dt is not None and end_dt is not None:
                    delta = (end_dt - start_dt).total_seconds()
                    sec_str = f"{delta:.1f}" if delta >= 0 else "unknown"
                else:
                    sec_str = "unknown"
                rows.append({
                    "WO": wo,
                    "종류": "사람 활동",
                    "구간": stage,
                    "시작(UTC)": start_str,
                    "끝(UTC)": end_str,
                    "시간(초)": sec_str,
                    "출처": "기록",
                    "하네스 판": "—",
                })
            else:
                rows.append({
                    "WO": wo,
                    "종류": "사람 활동",
                    "구간": stage,
                    "시작(UTC)": start_str,
                    "끝(UTC)": "진행 중",
                    "시간(초)": "진행 중",
                    "출처": "기록",
                    "하네스 판": "—",
                })

        elif k == "human_end":
            if idx in act_end_paired_with:
                continue
            stage = str(e.get("stage") or "unknown")
            end_raw = e.get("ts")
            end_dt = parse_ts_safe(end_raw)
            end_str = str(end_raw) if end_dt is not None else "unknown"
            rows.append({
                "WO": wo,
                "종류": "사람 활동",
                "구간": stage,
                "시작(UTC)": "unknown",
                "끝(UTC)": end_str,
                "시간(초)": "unknown",
                "출처": "기록",
                "하네스 판": "—",
            })

        elif k == "model_usage":
            agent = e.get("agent")
            run_id = e.get("run_id")
            if run_id is not None and last_model_idx_by_key.get((agent, run_id)) != idx:
                continue

            role = e.get("role") or "unknown"
            agent_str = e.get("agent") or "unknown"
            time_scope = e.get("time_scope") or "unknown"
            if time_scope == "model_activity":
                scope_label = "model_activity" if is_proven_activity(e) else "unknown"
            else:
                scope_label = time_scope
            scope_str = f"{role}·{agent_str}·{scope_label}"

            started_raw = e.get("started")
            ended_raw = e.get("ended")
            started_dt = parse_ts_safe(started_raw)
            ended_dt = parse_ts_safe(ended_raw)
            ts_raw = e.get("ts")
            ts_dt = parse_ts_safe(ts_raw)
            sec_val = parse_seconds(e.get("seconds"))

            if started_raw is not None and ended_raw is not None:
                start_str = str(started_raw) if started_dt is not None else "unknown"
                end_str = str(ended_raw) if ended_dt is not None else "unknown"
                출처 = "기록"
                if sec_val is not None:
                    sec_str = f"{sec_val:.1f}"
                else:
                    sec_str = "unknown"
            else:
                출처 = "계산"
                ref_raw = ended_raw if ended_raw is not None else ts_raw
                ref_dt = ended_dt if ended_raw is not None else ts_dt
                end_str = str(ref_raw) if ref_dt is not None else "unknown"

                if sec_val is not None and ref_dt is not None:
                    sec_str = f"{sec_val:.1f}"
                    calc_start_dt = ref_dt - timedelta(seconds=sec_val)
                    start_str = calc_start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                else:
                    sec_str = f"{sec_val:.1f}" if sec_val is not None else "unknown"
                    start_str = "unknown"

            rows.append({
                "WO": wo,
                "종류": "모델",
                "구간": scope_str,
                "시작(UTC)": start_str,
                "끝(UTC)": end_str,
                "시간(초)": sec_str,
                "출처": 출처,
                "하네스 판": "—",
            })

        elif k == "gate_run":
            purpose = e.get("purpose")
            if purpose:
                scope_str = str(purpose)
            else:
                scope_str = "self_check" if e.get("only") else "verdict"

            ts_raw = e.get("ts")
            ts_dt = parse_ts_safe(ts_raw)
            sec_val = parse_seconds(e.get("seconds"))

            end_str = str(ts_raw) if ts_dt is not None else "unknown"
            if sec_val is not None and ts_dt is not None:
                calc_start_dt = ts_dt - timedelta(seconds=sec_val)
                start_str = calc_start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                sec_str = f"{sec_val:.1f}"
            else:
                start_str = "unknown"
                sec_str = f"{sec_val:.1f}" if sec_val is not None else "unknown"

            harness_rev = _harness_rev_at(e.get("target_sha"), rev_cache) if is_verdict_run(e) else "—"
            rows.append({
                "WO": wo,
                "종류": "게이트",
                "구간": scope_str,
                "시작(UTC)": start_str,
                "끝(UTC)": end_str,
                "시간(초)": sec_str,
                "출처": "계산",
                "하네스 판": harness_rev,
            })

        elif k == "feedback_run":
            scope_str = "feedback"
            ts_raw = e.get("ts")
            ts_dt = parse_ts_safe(ts_raw)
            sec_val = parse_seconds(e.get("seconds"))

            end_str = str(ts_raw) if ts_dt is not None else "unknown"
            if sec_val is not None and ts_dt is not None:
                calc_start_dt = ts_dt - timedelta(seconds=sec_val)
                start_str = calc_start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                sec_str = f"{sec_val:.1f}"
            else:
                start_str = "unknown"
                sec_str = f"{sec_val:.1f}" if sec_val is not None else "unknown"

            rows.append({
                "WO": wo,
                "종류": "피드백",
                "구간": scope_str,
                "시작(UTC)": start_str,
                "끝(UTC)": end_str,
                "시간(초)": sec_str,
                "출처": "계산",
                "하네스 판": "—",
            })

    return rows


def timing_summary(events: list[dict], rev_cache: dict[str, str] | None = None) -> list[dict]:
    wos = sorted({str(e["wo"]) for e in events if isinstance(e, dict) and e.get("wo")})
    if rev_cache is None:
        rev_cache = {}

    wait_info = _pair_waits(events)
    paired_waits: dict[str, list[float]] = defaultdict(list)
    open_wait_count: dict[str, int] = defaultdict(int)

    for s_idx, e_idx, is_del in wait_info["pairs"]:
        if is_del:
            continue
        s_ev = events[s_idx]
        e_ev = events[e_idx]
        wo = str(e_ev.get("wo") or "")
        s_dt = parse_ts_safe(s_ev.get("ts"))
        e_dt = parse_ts_safe(e_ev.get("ts"))
        if s_dt is not None and e_dt is not None and e_dt >= s_dt:
            paired_waits[wo].append((e_dt - s_dt).total_seconds())

    for s_idx, is_del in wait_info["open_starts"]:
        if is_del:
            continue
        wo = str(events[s_idx].get("wo") or "")
        open_wait_count[wo] += 1

    revs_by_wo: dict[str, list[str]] = defaultdict(list)
    for e in events:
        if isinstance(e, dict) and is_verdict_run(e):
            wo = str(e.get("wo") or "")
            if wo:
                rev = _harness_rev_at(e.get("target_sha"), rev_cache)
                if rev not in revs_by_wo[wo]:
                    revs_by_wo[wo].append(rev)

    model_activity_by_wo: dict[str, list[dict]] = defaultdict(list)

    for e in _dedup_model_usage(events):
        wo = str(e.get("wo") or "")
        if e.get("time_scope") == "model_activity":
            model_activity_by_wo[wo].append(e)

    rows = []
    for wo in wos:
        waits = paired_waits.get(wo, [])
        if waits:
            wait_str = f"{sum(waits):.1f}"
        else:
            wait_str = "기록 없음"

        open_count = open_wait_count.get(wo, 0)

        m_runs = model_activity_by_wo.get(wo, [])
        if not m_runs:
            model_sum_str = "unknown"
        else:
            valid_secs = []
            for r in m_runs:
                if is_proven_activity(r):
                    s = parse_seconds(r.get("seconds"))
                    if s is not None:
                        valid_secs.append(s)
            a = len(valid_secs)
            b = len(m_runs)
            if a == 0:
                model_sum_str = "unknown"
            elif a == b:
                model_sum_str = f"{sum(valid_secs):.1f}"
            else:
                model_sum_str = f"{sum(valid_secs):.1f} 부분 (확인 {a}/{b})"

        intervals = []
        for r in m_runs:
            if is_proven_activity(r):
                s_dt = parse_ts_safe(r.get("started"))
                e_dt = parse_ts_safe(r.get("ended"))
                if s_dt is not None and e_dt is not None and e_dt > s_dt:
                    intervals.append([s_dt, e_dt])

        if not intervals:
            wall_str = "unknown"
        else:
            intervals.sort(key=lambda x: x[0])
            merged = []
            for start, end in intervals:
                if not merged or start > merged[-1][1]:
                    merged.append([start, end])
                else:
                    merged[-1][1] = max(merged[-1][1], end)
            total_sec = sum((end - start).total_seconds() for start, end in merged)
            wall_str = f"{total_sec:.1f}"

        wo_revs = revs_by_wo.get(wo, [])
        rev_str = " → ".join(wo_revs) if wo_revs else "—"
        rows.append({
            "WO": wo,
            "하네스 판": rev_str,
            "사람 대기(초)": wait_str,
            "진행 중 대기": str(open_count),
            "모델 활동 합(초)": model_sum_str,
            "모델 벽시계(초)": wall_str,
        })

    return rows


def timing_report(events: list[dict]) -> str:
    rev_cache: dict[str, str] = {}
    return (
        "# TDD 단계 시간 보고 (자동 생성: python harness/kpi.py --timing)\n\n"
        "## 단계별 시각\n\n" + table(timing_rows(events, rev_cache=rev_cache)) +
        "\n## WO별 요약\n\n" + table(timing_summary(events, rev_cache=rev_cache))
    )


def is_valid_selftest_event(e: Any) -> bool:
    if not isinstance(e, dict):
        return False
    try:
        from selftest_telemetry import validate_event
        validate_event(e)
        return True
    except Exception:
        return False


def selftest_rows_with_excluded(events: list[dict]) -> tuple[list[dict], int]:
    selftest_runs = [e for e in events if isinstance(e, dict) and e.get("kind") == "selftest_run"]
    valid_runs = []
    invalid_count = 0
    for e in selftest_runs:
        if is_valid_selftest_event(e):
            valid_runs.append(e)
        else:
            invalid_count += 1

    by_id: dict[str, list[dict]] = defaultdict(list)
    for e in valid_runs:
        by_id[e["run_id"]].append(e)

    conflict_count = 0
    deduped_runs: list[dict] = []
    for run_id, run_list in by_id.items():
        first = run_list[0]
        if all(r == first for r in run_list):
            deduped_runs.append(first)
        else:
            conflict_count += len(run_list)

    by_wo: dict[str, list[dict]] = defaultdict(list)
    for e in deduped_runs:
        by_wo[e["wo"]].append(e)

    rows = []
    for wo in sorted(by_wo):
        wo_runs = by_wo[wo]
        count = len(wo_runs)
        success = sum(1 for e in wo_runs if e.get("exit_code") == 0)
        stopped = sum(1 for e in wo_runs if e.get("stopped") is True)
        fail = sum(1 for e in wo_runs if e.get("exit_code") != 0 and not e.get("stopped"))
        secs = round(sum(float(e.get("seconds", 0)) for e in wo_runs), 1)
        rows.append({
            "WO": wo,
            "실행 수": count,
            "성공": success,
            "실패": fail,
            "중단": stopped,
            "실행 시간(초)": secs,
        })

    return rows, (invalid_count + conflict_count)


def selftest_rows(events: list[dict]) -> list[dict]:
    rows, _ = selftest_rows_with_excluded(events)
    return rows


def selftest_section(events: list[dict]) -> str:
    rows, excluded = selftest_rows_with_excluded(events)
    note = f"무효 또는 내용 충돌로 제외된 이벤트: {excluded}건\n\n" if excluded > 0 else ""
    return note + table(rows)


def lane_incident_section(events: list[dict]) -> str:
    incidents = [e for e in events if isinstance(e, dict) and e.get("kind") == "lane_incident"]
    if not incidents:
        return "기록 없음\n"

    from collections import defaultdict
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for e in incidents:
        branch = str(e.get("branch") or "")
        lane = branch.split("/")[0].removeprefix("lane-") if branch.startswith("lane-") else (branch or "단일")
        cat = str(e.get("category") or "other")
        groups[(lane, cat)].append(e)

    rows = []
    for (lane, cat) in sorted(groups.keys()):
        ev_list = groups[(lane, cat)]
        count = len(ev_list)
        turns_vals = [e["turns"] for e in ev_list if e.get("turns") is not None]
        minutes_vals = [e["minutes"] for e in ev_list if e.get("minutes") is not None]
        turns_str = str(sum(turns_vals)) if turns_vals else "-"
        minutes_str = str(sum(minutes_vals)) if minutes_vals else "-"
        rows.append({
            "lane": lane,
            "분류": cat,
            "건수": str(count),
            "턴 합": turns_str,
            "분 합": minutes_str,
        })
    return table(rows)


@dataclass(frozen=True)
class BlameLine:
    text: str          # 줄 내용(줄바꿈 없음)
    at: datetime       # committer 시각(UTC, tz-aware)


def blame_lines(rel: str) -> list[BlameLine] | None:
    """`git blame --line-porcelain HEAD -- <rel>` (cwd=ROOT). 실패 · 파일 없음 · git 없음 → None.
    committer-time(유닉스 초) + committer-tz 를 읽어 UTC 로. 결과 줄 순서 = 파일 줄 순서."""
    try:
        r = subprocess.run(
            ["git", "blame", "--line-porcelain", "HEAD", "--", rel],
            cwd=ROOT,
            capture_output=True,
        )
        if r.returncode != 0:
            return None
        lines: list[BlameLine] = []
        c_time: int | None = None
        c_tz: str | None = None
        raw_lines = r.stdout.decode("utf-8", errors="replace").split("\n")
        if raw_lines and raw_lines[-1] == "":
            raw_lines.pop()
        for raw_line in raw_lines:
            if raw_line.startswith("\t"):
                text = raw_line[1:]
                if text.endswith("\r"):
                    text = text[:-1]
                if c_time is not None:
                    tz_obj = timezone.utc
                    if c_tz and len(c_tz) == 5 and (c_tz[0] in ("+", "-")):
                        try:
                            sign = -1 if c_tz[0] == "-" else 1
                            hours = int(c_tz[1:3])
                            mins = int(c_tz[3:5])
                            tz_obj = timezone(sign * timedelta(hours=hours, minutes=mins))
                        except Exception:
                            tz_obj = timezone.utc
                    at_dt = datetime.fromtimestamp(c_time, tz=tz_obj).astimezone(timezone.utc)
                    lines.append(BlameLine(text=text, at=at_dt))
                c_time = None
                c_tz = None
            else:
                hdr = raw_line[:-1] if raw_line.endswith("\r") else raw_line
                if hdr.startswith("committer-time "):
                    try:
                        c_time = int(hdr.split(" ", 1)[1].strip())
                    except ValueError:
                        c_time = None
                elif hdr.startswith("committer-tz "):
                    c_tz = hdr.split(" ", 1)[1].strip()
        return lines
    except Exception:
        return None


def fmt_utc(t: datetime) -> str:
    """ISO 8601 UTC string: YYYY-MM-DDTHH:MM:SSZ"""
    u = t.astimezone(timezone.utc) if t.tzinfo is not None else t.replace(tzinfo=timezone.utc)
    return u.strftime("%Y-%m-%dT%H:%M:%SZ")


def decision_lines(lines: list[BlameLine]) -> list[tuple[int, datetime]]:
    r"""명세 §3.1 결정 줄: `^### HD-(\d+)(?!\d)` 제목 · `^\| HD-(\d+) \|` 표 행. 번호마다 파일에서 처음 나온 줄 하나. (번호, 시각)."""
    check_docs_fresh = _decision_reader()
    seen: set[int] = set()
    results: list[tuple[int, datetime]] = []
    for line in lines:
        text = line.text
        num: int | None = None
        if check_docs_fresh is not None and text.startswith("### HD-"):
            titles = check_docs_fresh.decision_titles(text)
            if titles:
                hd_key = next(iter(titles.keys()))
                num = int(hd_key.split("-", 1)[1])
        else:
            m = re.match(r"^### HD-(\d+)(?!\d)", text)
            if m:
                num = int(m.group(1))

        if num is None:
            # 역사 색인 표 행의 기존 호환 분기 보존 (check_docs_fresh.decision_titles는 제목만 지원)
            m_table = re.match(r"^\| HD-(\d+) \|", text)
            if m_table:
                num = int(m_table.group(1))

        if num is not None:
            if num not in seen:
                seen.add(num)
                results.append((num, line.at))
    return results


TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9-])(?:"
    r"(?:WO-)?H(\d{3,})\s*~\s*H(\d{3,})(?!\d)"          # 1, 2: range
    r"|WO-H(\d+)(?!\d)"                                    # 3: WO-H<n>
    r"|H(\d{3,})(?!\d)"                                    # 4: H<n> (>=3 digits)
    r")"
)


def approval_records(lines: list[BlameLine]) -> list[tuple[int, str, datetime]]:
    r"""명세 §3.1 HD 블록 안 `완료 승인` 줄의 WO 토큰 → (HD 번호, "WO-H<n>", 그 줄 시각). 블록 안 같은 WO 는 처음 줄 하나.
    토큰: WO-H\d+, 앞이 영숫자·'-' 아닌 H\d{3,}(?!\d), 범위 (?:WO-)?H(\d{3,})\s*~\s*H(\d{3,}) 양끝 포함 펼침(앞>뒤면 두 끝만)."""
    check_docs_fresh = _decision_reader()
    records: list[tuple[int, str, datetime]] = []
    current_hd: int | None = None
    block_seen_wos: set[str] = set()

    for line in lines:
        text = line.text
        if text.startswith("### "):
            if check_docs_fresh is not None:
                titles = check_docs_fresh.decision_titles(text)
                if titles:
                    hd_key = next(iter(titles.keys()))
                    current_hd = int(hd_key.split("-", 1)[1])
                    block_seen_wos = set()
                else:
                    current_hd = None
                    block_seen_wos = set()
            else:
                m_hd = re.match(r"^### HD-(\d+)(?!\d)", text)
                if m_hd:
                    current_hd = int(m_hd.group(1))
                    block_seen_wos = set()
                else:
                    current_hd = None
                    block_seen_wos = set()

        if current_hd is not None and "완료 승인" in text:
            for m in TOKEN_RE.finditer(text):
                g1, g2, g3, g4 = m.groups()
                wos: list[str] = []
                if g1 is not None and g2 is not None:
                    s_val = int(g1)
                    e_val = int(g2)
                    if s_val <= e_val:
                        wos.extend(f"WO-H{i}" for i in range(s_val, e_val + 1))
                    else:
                        wos.append(f"WO-H{s_val}")
                        wos.append(f"WO-H{e_val}")
                elif g3 is not None:
                    wos.append(f"WO-H{int(g3)}")
                elif g4 is not None:
                    wos.append(f"WO-H{int(g4)}")

                for wo in wos:
                    if wo not in block_seen_wos:
                        block_seen_wos.add(wo)
                        records.append((current_hd, wo, line.at))

    return records


def merge_rows(lines: list[BlameLine]) -> dict[str, list[tuple[str, datetime]]]:
    """LANE-CLAIMS 표 행 중 3번째 칸 WO, 6번째 칸이 `^병합 ([0-9a-f]{7,40})$` 인 것 → {WO: [(해시, 행 시각), ...]}."""
    merges: dict[str, list[tuple[str, datetime]]] = defaultdict(list)
    for line in lines:
        if claims_reader is not None:
            parsed = claims_reader.parse_claims(line.text)
            for rec in parsed.records:
                st = rec.status
                if st.kind == "병합" and st.merge_hash and not st.marker:
                    merges[rec.wo].append((st.merge_hash, line.at))
        else:
            text = line.text.strip()
            if not text.startswith("|"):
                continue
            content = text[1:]
            if content.endswith("|"):
                content = content[:-1]
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", content)]
            if len(cells) < 6:
                continue
            wo = cells[2]
            status = cells[5]
            m = re.match(r"^병합 ([0-9a-f]{7,40})$", status)
            if m:
                merges[wo].append((m.group(1), line.at))
    return dict(merges)


def pair_approvals(
    records: list[tuple[int, str, datetime]],
    merges: dict[str, list[tuple[str, datetime]]] | None,
) -> list[dict]:
    """명세 §3.1 병합 행 짝짓기. records 를 (시각, HD, WO 번호) 순으로 보며, 그 WO 의 아직 안 쓴 행 중 시각 ≤ 끝인 가장 늦은 행.
    merges 가 None(선점 원장 못 읽음)이면 전부 미관측. 결과 dict 키: hd, wo, hash(없으면 None), start(None 가능), end, minutes(None 가능)."""
    def wo_key(w: str) -> int | str:
        m = re.search(r"\d+", w)
        return int(m.group()) if m else w

    sorted_records = sorted(records, key=lambda r: (r[2], r[0], wo_key(r[1])))
    used_indices: dict[str, set[int]] = defaultdict(set)
    results: list[dict] = []

    for hd_num, wo, end_at in sorted_records:
        h_val: str | None = None
        st_val: datetime | None = None
        min_val: float | None = None

        if merges is not None and wo in merges:
            candidate_list = merges[wo]
            best_idx: int | None = None
            best_at: datetime | None = None
            for idx, (m_hash, m_at) in enumerate(candidate_list):
                if idx in used_indices[wo]:
                    continue
                if m_at <= end_at:
                    if best_at is None or m_at > best_at:
                        best_at = m_at
                        best_idx = idx

            if best_idx is not None:
                used_indices[wo].add(best_idx)
                h_val = candidate_list[best_idx][0]
                st_val = best_at
                min_val = round((end_at - best_at).total_seconds() / 60.0, 1)

        results.append({
            "hd": hd_num,
            "wo": wo,
            "hash": h_val,
            "start": st_val,
            "end": end_at,
            "minutes": min_val,
        })

    return results


def manual_wait_pairs_by_stage(events: list[dict]) -> dict[str, list[float]]:
    """(WO, stage)별 human_wait_start / human_wait_end 를 짝짓고, 위임 승인을 제외한 stage 별 경과 분(float) 목록을 반환."""
    wi = _pair_waits(events)
    result: dict[str, list[float]] = defaultdict(list)
    for s_idx, e_idx, is_del in wi["pairs"]:
        if is_del:
            continue
        stage = str(events[e_idx].get("stage") or "")
        s_t = parse_ts_safe(events[s_idx].get("ts"))
        e_t = parse_ts_safe(events[e_idx].get("ts"))
        if s_t is None or e_t is None:
            continue
        result[stage].append((e_t - s_t).total_seconds() / 60.0)
    return result


def ledger_present_default() -> bool:
    """EVENTS 파일 존재(빈 파일 포함)."""
    if EVENTS != ROOT / "reports" / "events.jsonl":
        return EVENTS.exists()
    return (ledger_root(ROOT) / "reports" / "events.jsonl").exists()


def auto_wait_section(events: list[dict], ledger_present: bool) -> str:
    """`## 사람 대기 자동 기록 (관측분)` 절 본문(제목 줄 제외). 명세 §3.2 · §3.3 형식. 어떤 git 실패에도 예외를 내지 않는다."""
    try:
        dec_lines = blame_lines("dev/DECISIONS.md")
    except Exception:
        dec_lines = None

    try:
        claims_lines = blame_lines("dev/LANE-CLAIMS.md")
    except Exception:
        claims_lines = None

    decs = decision_lines(dec_lines) if dec_lines is not None else None
    if dec_lines is not None:
        records = approval_records(dec_lines)
        merges = merge_rows(claims_lines) if claims_lines is not None else None
        pairs = pair_approvals(records, merges)
    else:
        records = None
        pairs = None

    manual_pairs = manual_wait_pairs_by_stage(events) if ledger_present else {}

    def manual_cols(stage: str) -> tuple[str, str]:
        if not ledger_present:
            return "기록 없음", "기록 없음"
        durs = manual_pairs.get(stage, [])
        if not durs:
            return "기록 없음", "기록 없음"
        return str(len(durs)), f"{sum(durs):.1f}"

    # 1. 결정 확정
    if decs is None:
        dec_auto_cnt = "기록 없음"
        dec_auto_sum = "기록 없음"
        dec_unobs = "기록 없음"
    else:
        dec_auto_cnt = str(len(decs))
        dec_auto_sum = "기록 없음"
        dec_unobs = str(len(decs))
    m_dec_cnt, m_dec_sum = manual_cols("DEC")

    # 2. 완료 승인
    if pairs is None:
        apr_auto_cnt = "기록 없음"
        apr_auto_sum = "기록 없음"
        apr_unobs = "기록 없음"
    else:
        apr_auto_cnt = str(len(pairs))
        obs = [p for p in pairs if p["start"] is not None]
        unobs = [p for p in pairs if p["start"] is None]
        if not obs:
            apr_auto_sum = "기록 없음"
        else:
            apr_auto_sum = f"{sum(p['minutes'] for p in obs):.1f}"
        apr_unobs = str(len(unobs))
    m_apr_cnt, m_apr_sum = manual_cols("MERGE")

    # 3. H3 승인
    if not ledger_present:
        h3_auto_cnt = "기록 없음"
        h3_auto_sum = "기록 없음"
        h3_unobs = "기록 없음"
    else:
        test_locks = [e for e in events if isinstance(e, dict) and e.get("kind") == "test_lock"]
        h3_auto_cnt = str(len(test_locks))
        h3_auto_sum = "기록 없음"
        h3_unobs = str(len(test_locks))
    m_h3_cnt, m_h3_sum = manual_cols("H3")

    summary_lines = [
        "| 종류 | 자동 건수 | 자동 분 합(시작 관측분) | 시작 미관측 | 수동 기록(쌍) | 수동 분 합 |",
        "|:---|---:|---:|---:|---:|---:|",
        f"| 결정 확정 | {dec_auto_cnt} | {dec_auto_sum} | {dec_unobs} | {m_dec_cnt} | {m_dec_sum} |",
        f"| 완료 승인 | {apr_auto_cnt} | {apr_auto_sum} | {apr_unobs} | {m_apr_cnt} | {m_apr_sum} |",
        f"| H3 승인 | {h3_auto_cnt} | {h3_auto_sum} | {h3_unobs} | {m_h3_cnt} | {m_h3_sum} |",
    ]
    summary_table = "\n".join(summary_lines)

    first_para = "이 절의 시각은 모두 커밋 기록 시각 기준이며, 사람 판단이나 실제 push 시각이 아니다."

    dec_parts = ["### 결정 확정 시각\n"]
    if decs is None:
        dec_parts.append("기록 없음\n")
    elif not decs:
        dec_parts.append("0건\n")
    else:
        sorted_decs = sorted(decs, key=lambda d: (d[1], d[0]), reverse=True)
        top10 = sorted_decs[:10]
        lines = [
            "| 결정 | 확정 기록 시각 |",
            "|:---|:---|",
        ]
        for num, dt in top10:
            lines.append(f"| HD-{num:02d} | {fmt_utc(dt)} |")
        dec_parts.append("\n".join(lines) + "\n")
        if len(decs) > 10:
            dec_parts.append(f"\n(최근 10건 / 전체 {len(decs)}건)\n")

    apr_parts = ["### 완료 승인\n"]
    if pairs is None:
        apr_parts.append("기록 없음\n")
    elif not pairs:
        apr_parts.append("0건\n")
    else:
        lines = [
            "| 승인 결정 | WO | 병합 행 | 병합 행 기록 시각 | 승인 기록 시각 | 자동 분 |",
            "|:---|:---|:---|:---|:---|---:|",
        ]
        for p in pairs:
            h_str = p["hash"] if p["hash"] is not None else "없음"
            st_str = fmt_utc(p["start"]) if p["start"] is not None else "시작 미관측"
            end_str = fmt_utc(p["end"])
            min_str = f"{p['minutes']:.1f}" if p["minutes"] is not None else "시작 미관측"
            lines.append(f"| HD-{p['hd']:02d} | {p['wo']} | {h_str} | {st_str} | {end_str} | {min_str} |")
        apr_parts.append("\n".join(lines) + "\n")

    dec_block = "".join(dec_parts)
    apr_block = "".join(apr_parts)

    return f"{first_para}\n\n{summary_table}\n\n{dec_block}\n{apr_block}"


def _strict_ts(val: Any) -> datetime | None:
    """원장 시각: 날짜+시각+시간대가 모두 있어야 한다(날짜만 · 시간대 없음은 거부 — 자정 · 로컬 시각 오인 방지)."""
    if not isinstance(val, str) or "T" not in val:
        return None
    try:
        dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    try:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    except (OverflowError, ValueError):
        return None


def ready_wait_rows(events: list[dict]) -> tuple[list[dict], tuple[int, str]]:
    """준비 대기 (WO-H195): 준비 = WO 의 마지막 H3 human_wait_end, 착수 = 그 뒤 가장 이른 implementer model_usage · gate_run.
    새 수동 기록 없이 기존 원장에서 파생한다. 원장 행 순서가 아니라 시각 순으로 본다.
    반환: (WO 별 행, (동시 준비 최대 수, 그 시각))."""
    timed: list[tuple[datetime, int, dict]] = []
    for i, e in enumerate(events):
        if not isinstance(e, dict) or not isinstance(e.get("wo"), str) or not e.get("wo"):
            continue
        tt = _strict_ts(e.get("ts"))
        if tt is not None:
            timed.append((tt, i, e))
    timed.sort(key=lambda x: (x[0], x[1]))
    ready: dict[str, datetime] = {}
    start: dict[str, datetime] = {}
    for tt, _, e in timed:  # (시각, 원장 순서) 순 한 번: 재승인이 오면 그 전 착수는 버린다(같은 초는 원장 순서)
        wo = e["wo"]
        if e.get("kind") == "human_wait_end" and e.get("stage") == "H3":
            ready[wo] = tt
            start.pop(wo, None)
        elif (e.get("kind") in ("model_usage", "gate_run") and e.get("role") == "implementer"
                and wo in ready and wo not in start):
            start[wo] = tt
    rows: list[dict] = []
    points: list[tuple[datetime, int]] = []
    for wo in sorted(ready, key=lambda w: (ready[w], w)):
        r = ready[wo]
        s = start.get(wo)
        rows.append({
            "WO": wo,
            "준비(H3 끝, UTC)": fmt_utc(r),
            "착수(UTC)": fmt_utc(s) if s else "미착수",
            "준비→착수(분)": f"{minutes(r, s):.1f}" if s else "미착수",
        })
        points.append((r, 1))
        if s:
            points.append((s, -1))
    peak, peak_at, cur = 0, "—", 0
    for when, d in sorted(points, key=lambda x: (x[0], x[1])):  # 같은 시각이면 착수(-1)를 먼저: 직렬은 겹치지 않음
        cur += d
        if cur > peak:
            peak, peak_at = cur, fmt_utc(when)
    return rows, (peak, peak_at)


class DriftConfigError(ValueError):
    """status 불일치 계산에 쓸 설정이 잘못됨 — '없음' 으로 숨기지 않고 절에 표시한다."""


def status_drift(assign: dict, slices: dict, tags: set[str], settings: dict) -> list[dict]:
    """배정 status 불일치 (WO-H195): status 가 "open" 인데 종료 태그가 있는 슬라이스. 배정은 사람 소유(H10)라 고치지 않고 보고만.
    잘못된 설정(형식 · 패턴)은 DriftConfigError."""
    if not isinstance(assign, dict) or not isinstance(slices, dict) or not isinstance(settings, dict):
        raise DriftConfigError("assignments · slices · [harness] 는 표(table)여야 한다")
    pattern = settings.get("closed_tag", "{compact}-closed")
    if not isinstance(pattern, str):
        raise DriftConfigError(f"closed_tag 가 문자열이 아니다: {pattern!r}")
    out: list[dict] = []
    for sid, a in assign.items():
        if not isinstance(a, dict) or a.get("status") != "open":
            continue
        cfg = slices.get(sid)
        wo = cfg.get("wo", sid) if isinstance(cfg, dict) else sid
        if not isinstance(wo, str) or not wo:
            wo = sid
        try:
            tag = pattern.format(compact=wo.lower().replace("-", ""), wo=wo)
        except Exception as err:  # noqa: BLE001 — KeyError · AttributeError · IndexError · ValueError 모두 설정 오류
            raise DriftConfigError(f"closed_tag 패턴 오류 {pattern!r} (WO {wo}): {err!r}") from err
        if tag in tags:
            out.append({"슬라이스": sid, "WO": wo, "종료 태그": tag, "배정 status": "open"})
    return out


def _status_drift_section() -> str:
    import tomllib

    from paths import GATES, SLICES
    try:
        slices = tomllib.loads(SLICES.read_text(encoding="utf-8")).get("slice", {}) if SLICES.exists() else {}
        settings = tomllib.loads(GATES.read_text(encoding="utf-8")).get("harness", {}) if GATES.exists() else {}
        assign = assignments()
    except Exception as err:  # noqa: BLE001
        return f"설정을 읽지 못함: {err}\n"
    try:
        p = subprocess.run(
            ["git", "tag", "--list", "--no-column"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except Exception as err:  # noqa: BLE001
        return f"태그 조회 실패(판정 불가): {err}\n"
    if p.returncode != 0:
        return f"태그 조회 실패(판정 불가, git 종료 코드 {p.returncode}): {p.stderr.strip()[:200]}\n"
    tags = {line.rstrip("\r") for line in p.stdout.split("\n") if line.rstrip("\r")}  # LF 만 구분(태그 안 U+2028 등 보존)
    try:
        rows = status_drift(assign, slices, tags, settings)
    except DriftConfigError as err:
        return f"설정 오류(판정 불가): {err}\n"
    if not rows:
        return "없음\n"
    return ("종료 태그가 있는데 `config/assignments.toml` status 가 \"open\" 이다. 배정 파일은 사람 소유(H10) — "
            "도구는 고치지 않는다.\n\n" + table(rows))


def ready_wait_section(events: list[dict]) -> str:
    rows, (peak, at) = ready_wait_rows(events)
    if not rows:
        return "H3 끝 기록 없음\n"
    return f"동시 준비 최대: {peak} ({at})\n\n" + table(rows)

def review_depth_rows(events: list[dict]) -> list[dict]:
    """review_run 의 검토 경로 × 테스트 실행 조합별 횟수를 반환한다 (기록된 조합만)."""
    route_labels = {
        "remote": "다른 세션",
        LEGACY_REVIEW_ROUTE: "다른 세션",
        "local_cli": "로컬 CLI",
        "other": "기타",
    }
    tests_labels = {"ran": "실행", "not_run": "미실행", "refused": "거부됨"}
    route_order = ("다른 세션", "로컬 CLI", "기타", "미기록")
    tests_order = ("실행", "미실행", "거부됨", "미기록")
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for e in events:
        if not isinstance(e, dict) or e.get("kind") != "review_run":
            continue
        r_lbl = route_labels.get(e.get("review_route"), "미기록")
        t_lbl = tests_labels.get(e.get("tests_run"), "미기록")
        counts[(r_lbl, t_lbl)] += 1
    rows: list[dict] = []
    for r_lbl in route_order:
        for t_lbl in tests_order:
            cnt = counts.get((r_lbl, t_lbl), 0)
            if cnt > 0:
                rows.append({"검토 경로": r_lbl, "테스트 실행": t_lbl, "회": str(cnt)})
    return rows


EXPLORATION_KEYS = ("outside_files", "read_calls", "review_seconds", "index_used")


def review_exploration_rows(events: list[dict]) -> list[dict]:
    """review_run 의 탐색량 기록 · 얕음 표시 · 세션 미확인 건수를 집계한다 (WO-H213)."""
    recorded = 0
    shallow = 0
    unverified = 0
    for e in events:
        if not isinstance(e, dict) or e.get("kind") != "review_run":
            continue
        if any(e.get(k) is not None for k in EXPLORATION_KEYS):
            recorded += 1
        if e.get("shallow") is True:
            shallow += 1
        if e.get("session_check") == "unverified":
            unverified += 1
    return [
        {"항목": "탐색량 기록", "회": str(recorded)},
        {"항목": "얕음 표시", "회": str(shallow)},
        {"항목": "세션 미확인", "회": str(unverified)},
    ]


def report_body(events: list[dict], title: str, ledger_present: bool) -> str:
    core_events = [e for e in events if isinstance(e, dict) and e.get("kind") != "lane_incident"]
    return (
        f"# {title}\n\n"
        "핵심 지표는 하네스가 자동으로 남긴 이벤트에서 계산한다. "
        "'사람 대기(자동)'은 lead 가 mark.py wait-start/wait-end 로 남긴 기록에서, "
        "'사람 시간(보조)'은 사람이 찍은 start/end 에서 계산한다.\n\n"
        "## 작업 지시서별\n\n" + table(per_wo(core_events)) +
        "\n## 검토 깊이 (기록분)\n\n" + table(review_depth_rows(core_events)) +
        "\n## 검토 탐색량 (기록분)\n\n" + table(review_exploration_rows(core_events)) +
        "\n## 직접 selftest 실행\n\n" + selftest_section(core_events) +
        "\n## 사용량 (역할 × 에이전트)\n\n" + (
            (lambda u_rows: table(u_rows) if u_rows else "미수집\n")(usage_by_role_agent(core_events))
        ) +
        "\n## 테스트 승인 대기 (H3, 자동)\n\n" + table(approvals(core_events)) +
        "\n## 사람 대기 자동 기록 (관측분)\n\n" + auto_wait_section(events, ledger_present) +
        "\n## 준비 대기 (H3 끝 → 구현 착수, 자동)\n\n" + ready_wait_section(core_events) +
        "\n## 배정 status 불일치\n\n" + _status_drift_section() +
        "\n## lane 사건(자기 신고)\n\n" + lane_incident_section(events) +
        "\n## 문제 기록 (spec_issues.md)\n\n" + table(issues())
    )


def main() -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser()
    ap.add_argument("--timing", action="store_true")
    args = ap.parse_args()

    # 손상된 events.jsonl 을 빈 목록으로 삼키면 근거 없는 빈 보고서가 기존 kpi.md 를 덮는다.
    # 파일이 없을 때는 read_events 가 이미 [] 를 준다 (WO-H61 리드 보정, T17)
    events = read_events()

    if args.timing:
        core_events = [e for e in events if isinstance(e, dict) and e.get("kind") != "lane_incident"]
        body = timing_report(core_events)
        OUT_TIMING.parent.mkdir(exist_ok=True)
        OUT_TIMING.write_text(body, encoding="utf-8", newline="\n")
        print(body, end="")
        return 0

    body = report_body(events, "KPI 집계 (자동 생성: python harness/kpi.py)", ledger_present=ledger_present_default())
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(body, encoding="utf-8", newline="\n")
    print(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
