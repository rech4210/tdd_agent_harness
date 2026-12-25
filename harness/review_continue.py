"""검토 계속 근거 판정 (WO-H203). 검토 회차를 일률적으로 줄이지 않고, 남은 지적의 근거로 정한다.

사용:
  python harness/review_continue.py --wo WO-NN --round N --findings <파일.json> [--budget B] [--json] [--record]

findings 파일: 목록 또는 {"findings": [...]}. 지적마다 id · status(open | fixed | rejected).
rejected 가 아니면 검토자가 남긴 근거 넷이 있어야 한다:
  도달 경로 reach(external | internal | unreachable) + path(설명) · 기존 실패 prior_failure(bool) ·
  영향 impact(security | loss | spec | format | other) · 남은 위험 residual. files(목록)는 선택(다음 회차 범위).
findings 파일은 이번 회차의 지적만 담는다(앞 회차에서 확인을 마친 fixed 지적은 다시 넣지 않는다).
판정: 중대 = (영향이 보안 · 손실 · 명세이고 도달 가능) 또는 기존 실패. 열린 중대 지적이 남았거나 이번 회차에 고쳤으면
  continue(다음 회차는 그 변경분과 연결 경로만), 예산(기본 3 회차)에 닿았으면 escalate(사람이 정함),
  형식 · 기타만 남으면 stop(다음 회차 없이 이번 예산 안에서 반영). 도달 불가는 기록만.
종료 코드: stop 0 · continue 10 · escalate 11 · 입력 오류 2.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from events import log_event, read_events  # noqa: E402
import textio  # noqa: E402

STATUS = ("open", "fixed", "rejected")
REACH = ("external", "internal", "unreachable")
IMPACT = ("security", "loss", "spec", "format", "other")
SERIOUS_IMPACT = ("security", "loss", "spec")
CODES = {"stop": 0, "continue": 10, "escalate": 11}
DEFAULT_BUDGET = 3
DEFAULT_MAX_BUDGET = 5


def nonempty(v: object) -> bool:
    return isinstance(v, str) and bool(v.strip())


def validate(items: object) -> tuple[list[dict], list[str]]:
    if isinstance(items, dict):
        items = items.get("findings")
    if not isinstance(items, list):
        return [], ["findings 목록이 없습니다(목록 또는 {\"findings\": [...]})"]
    errors: list[str] = []
    seen: set[str] = set()
    out: list[dict] = []
    for n, it in enumerate(items, 1):
        if not isinstance(it, dict):
            errors.append(f"{n} 번째 지적이 객체가 아닙니다")
            continue
        fid = it.get("id")
        label = fid.strip() if nonempty(fid) else f"{n} 번째"
        if not nonempty(fid):
            errors.append(f"{label}: id 가 비어 있지 않은 문자열이어야 합니다")
        elif label in seen:
            errors.append(f"{label}: id 가 중복입니다")
        seen.add(label)
        st = it.get("status")
        if st not in STATUS:
            errors.append(f"{label}: status 는 {' | '.join(STATUS)} 중 하나")
            continue
        if "regression" in it and type(it.get("regression")) is not bool:
            errors.append(f"{label}: 근거 칸이 없거나 틀림 — regression(bool, 직전 수정 회귀)")
            continue
        if st == "rejected":
            if "files" in it:
                rfiles = it.get("files")
                if not (isinstance(rfiles, list) and all(nonempty(x) for x in rfiles)):
                    errors.append(f"{label}: 근거 칸이 없거나 틀림 — files(문자열 목록)")
                    continue
            out.append({**it, "id": label})
            continue
        miss = []
        if it.get("reach") not in REACH:
            miss.append(f"reach({' | '.join(REACH)})")
        if not nonempty(it.get("path")):
            miss.append("path(도달 경로)")
        if type(it.get("prior_failure")) is not bool:
            miss.append("prior_failure(bool, 기존 실패)")
        if it.get("impact") not in IMPACT:
            miss.append(f"impact({' | '.join(IMPACT)})")
        if not nonempty(it.get("residual")):
            miss.append("residual(남은 위험)")
        files = it.get("files", [])
        if not (isinstance(files, list) and all(nonempty(x) for x in files)):
            miss.append("files(문자열 목록)")
        if miss:
            errors.append(f"{label}: 근거 칸이 없거나 틀림 — " + ", ".join(miss))
        out.append({**it, "id": label})
    return out, errors


def load_prior_round(wo: str, prev_rnd: int) -> dict | None:
    if prev_rnd < 1:
        return None
    try:
        evs = read_events()
    except Exception:  # noqa: BLE001
        return None
    matched = [
        ev for ev in evs
        if isinstance(ev, dict) and ev.get("kind") == "review_continue"
        and ev.get("wo") == wo and ev.get("round") == prev_rnd
    ]
    return matched[-1] if matched else None


def decide(found: list[dict], rnd: int, budget: int, max_budget: int | None = None, prev_ev: dict | None = None) -> dict:
    eff_max = max_budget if max_budget is not None else budget
    live = [x for x in found if x.get("status") != "rejected"]

    def serious(x: dict) -> bool:
        return (x["impact"] in SERIOUS_IMPACT and x["reach"] != "unreachable") or x["prior_failure"] is True

    sev = [x for x in live if serious(x)]
    # (r1 F-02) 도달 불가 지적은 영향과 상관없이 기록만 — 형식 보강 목록(minor)에 넣지 않는다
    unreachable = [x["id"] for x in live if x["reach"] == "unreachable" and not serious(x)]
    minor_open = [x["id"] for x in live if x["status"] == "open" and not serious(x) and x["id"] not in unreachable]
    sev_ids = [x["id"] for x in sev]
    scope: list[str] = []
    for x in sev:
        for item in (x.get("files") or [x["id"]]):
            if item not in scope:
                scope.append(item)

    all_regs = [x for x in live if x.get("regression") is True]
    reg_ids = [x["id"] for x in all_regs]
    reg_files: list[str] = []
    for x in all_regs:
        for rf in (x.get("files") or []):
            if rf not in reg_files:
                reg_files.append(rf)
    cur_unscoped_reg = any(not x.get("files") for x in all_regs)

    sev_regs = [x for x in sev if x.get("regression") is True]
    sev_reg_ids = [x["id"] for x in sev_regs]
    sev_reg_files: list[str] = []
    for x in sev_regs:
        for rf in (x.get("files") or []):
            if rf not in sev_reg_files:
                sev_reg_files.append(rf)
    cur_sev_unscoped = any(not x.get("files") for x in sev_regs)

    note = f" 도달 불가로 기록만: {', '.join(unreachable)}." if unreachable else ""
    extended = False
    is_oscillating = False
    sot_warn = bool(all_regs)
    opened: list[str] = []

    if sev:
        opened = [x["id"] for x in sev if x["status"] == "open"]
        fixed = [x["id"] for x in sev if x["status"] == "fixed"]
        why = []
        if opened:
            why.append("열린 중대 지적 " + ", ".join(opened))
        if fixed:
            why.append("이번 회차에 고친 중대 지적 " + ", ".join(fixed) + "(변경 확인 필요)")

        if isinstance(prev_ev, dict) and "serious_regressions" in prev_ev:
            prev_sev_regs = prev_ev.get("serious_regressions") or []
            prev_sev_files = prev_ev.get("serious_regression_files") or []
            prev_sev_unscoped = bool(prev_ev.get("serious_unscoped_regression"))
        else:
            prev_sev_regs = (prev_ev.get("regressions") or []) if isinstance(prev_ev, dict) else []
            prev_sev_files = (prev_ev.get("regression_files") or []) if isinstance(prev_ev, dict) else []
            prev_sev_unscoped = (
                bool(prev_ev.get("unscoped_regression"))
                if (isinstance(prev_ev, dict) and "unscoped_regression" in prev_ev)
                else (not prev_sev_files)
            )
        overlap_files: list[str] = []
        if sev_regs and prev_sev_regs:
            overlap_files = [rf for rf in sev_reg_files if rf in prev_sev_files]
            is_oscillating = bool(overlap_files) or cur_sev_unscoped or prev_sev_unscoped

        warn_note = " [경고: 직전 수정 회귀 — 국소 패치 대신 정본(SOT) 직접 계산으로 재설계 필요]" if sot_warn else ""
        if is_oscillating:
            decision = "escalate"
            target_s = f"({', '.join(overlap_files)})" if overlap_files else ""
            reason = (
                f"{' · '.join(why)} — 진동 회귀 감지{target_s}: 같은 지점에서 연속 수정 회귀가 발생했습니다. "
                "국소 패치를 중단하고 정본(SOT) 기준으로 재설계하거나 사람이 판단한다." + note
            )
        elif rnd >= budget:
            raw_prev_open = prev_ev.get("open_serious_count") if isinstance(prev_ev, dict) else None
            prev_open = raw_prev_open if type(raw_prev_open) is int else None
            can_extend = (
                rnd < eff_max
                and not all_regs
                and prev_open is not None
                and len(opened) < prev_open
            )
            if can_extend:
                decision = "continue"
                extended = True
                reason = (
                    f"{' · '.join(why)} — 수렴 자동 연장(열린 중대 {prev_open}→{len(opened)} 감소 · 회귀 0, "
                    f"최대 {eff_max} 회차 중 {rnd} 회차). 다음 회차는 변경분과 연결 경로만: {', '.join(scope)}." + note
                )
            else:
                decision = "escalate"
                cap_n = eff_max if rnd >= eff_max and eff_max > budget else budget
                reason = (
                    f"{' · '.join(why)} — 검토 예산 {cap_n} 회차에 닿음.{warn_note} "
                    "사람이 예산 연장(mark.py budget-extend) 또는 남은 위험을 안고 종료를 정한다." + note
                )
        else:
            decision = "continue"
            reason = f"{' · '.join(why)} — 다음 회차는 변경분과 연결 경로만: {', '.join(scope)}.{warn_note}" + note
    else:
        decision = "stop"
        if minor_open:
            reason = f"형식 · 기타 지적만 남음({', '.join(minor_open)}) — 다음 회차 없이 이번 예산 안에서 반영." + note
        else:
            reason = "남은 중대 지적 없음." + note
    return {
        "decision": decision,
        "reason": reason,
        "serious": sev_ids,
        "minor": minor_open,
        "unreachable": unreachable,
        "next_scope": scope if decision == "continue" else [],
        "max_budget": eff_max,
        "extended": extended,
        "oscillating": is_oscillating,
        "sot_redesign_warning": sot_warn,
        "_open_serious_count": len(opened),
        "_regressions": reg_ids,
        "_regression_files": reg_files,
        "_unscoped_regression": cur_unscoped_reg,
        "_serious_regressions": sev_reg_ids,
        "_serious_regression_files": sev_reg_files,
        "_serious_unscoped_regression": cur_sev_unscoped,
    }


def main() -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser(description="검토 계속 근거 판정 (stop · continue · escalate)")
    ap.add_argument("--wo", required=True)
    ap.add_argument("--round", type=int, required=True)
    ap.add_argument("--findings", required=True)
    ap.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    ap.add_argument("--max-budget", type=int, default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--record", action="store_true")
    a = ap.parse_args()

    errors: list[str] = []
    if not a.wo.strip():  # (r1 F-04)
        errors.append("--wo 가 비어 있습니다")
    if a.round < 1:
        errors.append("--round 는 1 이상")
    if a.budget < 1:
        errors.append("--budget 는 1 이상")
    if a.max_budget is not None:
        if a.max_budget < 1:
            errors.append("--max-budget 는 1 이상")
        elif a.budget >= 1 and a.max_budget < a.budget:
            errors.append("--max-budget 는 --budget 이상이어야 합니다")
    eff_max = a.max_budget if a.max_budget is not None else (DEFAULT_MAX_BUDGET if a.budget == DEFAULT_BUDGET else a.budget)
    found: list[dict] = []
    try:
        raw = json.loads(Path(a.findings).read_text(encoding="utf-8"))
    except Exception as err:  # noqa: BLE001
        errors.append(f"findings 파일을 읽을 수 없습니다: {err}")
    else:
        # (r1 F-01) 내용이 null 이어도 검증한다 (null 을 '지적 없음' 으로 읽지 않음)
        found, errs = validate(raw)
        errors += errs
    if errors:
        print("입력 오류:\n  " + "\n  ".join(errors), file=sys.stderr)
        return 2

    prev_ev = load_prior_round(a.wo.strip(), a.round - 1)
    raw_dec = decide(found, a.round, a.budget, max_budget=eff_max, prev_ev=prev_ev)
    open_serious_cnt = raw_dec.pop("_open_serious_count")
    reg_ids = raw_dec.pop("_regressions")
    reg_files = raw_dec.pop("_regression_files")
    unscoped_reg = raw_dec.pop("_unscoped_regression")
    sev_reg_ids = raw_dec.pop("_serious_regressions")
    sev_reg_files = raw_dec.pop("_serious_regression_files")
    sev_unscoped_reg = raw_dec.pop("_serious_unscoped_regression")
    d = {"wo": a.wo, "round": a.round, "budget": a.budget, **raw_dec}
    if a.record:
        log_event(
            "review_continue",
            wo=a.wo,
            round=a.round,
            decision=d["decision"],
            reason=d["reason"],
            serious=d["serious"],
            minor=d["minor"],
            open_serious_count=open_serious_cnt,
            serious_count=len(d["serious"]),
            regressions=reg_ids,
            regression_files=reg_files,
            unscoped_regression=unscoped_reg,
            serious_regressions=sev_reg_ids,
            serious_regression_files=sev_reg_files,
            serious_unscoped_regression=sev_unscoped_reg,
            extended=d["extended"],
            oscillating=d["oscillating"],
        )
    if a.json:
        print(json.dumps(d, ensure_ascii=False, indent=2))
    else:
        print(f"판정: {d['decision']}")
        print(f"이유: {d['reason']}")
    return CODES[d["decision"]]


if __name__ == "__main__":
    sys.exit(main())
