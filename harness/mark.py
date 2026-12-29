"""사람 이벤트 보조 기록. KPI 의 핵심 지표는 이 기록 없이도 자동 이벤트로 계산된다.

사람이 시각을 직접 적지 않는다. 명령을 친 순간의 시각을 스크립트가 찍는다.
기억에 의존한 사후 기록을 막기 위해, 지난 시각은 받지 않는다.

사용:
  python harness/mark.py start H3 --wo WO-02           # 사람 단계 시작
  python harness/mark.py end H3 --wo WO-02             # 사람 단계 끝
  python harness/mark.py wait-start H3 --wo WO-AK01                                # 직접 사람 승인 대기 시작 (lead)
  python harness/mark.py wait-end H3 --wo WO-AK01 --decisions 4                  # 직접 사람 승인 대기 끝 (실제 대기 측정)
  python harness/mark.py wait-end H3 --wo WO-AK01 --decisions 1 --delegated      # 위임 승인 한 줄 기록 (사람 대기 0)
  python harness/mark.py note "..." --wo WO-02         # 메모
  python harness/mark.py review codex --round 1 --defects 2 --wo WO-02 [--role reviewer|adversary] [--head <커밋>] [--scope tests|impl] [--session <세션 ID>] [--parent <세션 ID>] [--from-status <status.json>] [--outside-files N] [--read-calls N] [--seconds S] [--index-used yes|no] [--tests ran|not_run|refused] [--route remote|local_cli|other]  # 검토 기록
  python harness/mark.py session --wo WO-02 --role test_author|implementer --value <세션 ID> [--parent <세션 ID>]  # 역할 세션 기록 (WO-H213)
  python harness/mark.py budget-extend "이유" --wo WO-02   # 예산 연장
  python harness/mark.py budget-stop "이유" --wo WO-02     # 예산 중단
  python harness/mark.py classify "근거" --wo WO-02 --tier T2 --risk low --basis prospective --by lead  # 위임 전 lead 가 분류 (슬라이스 사전 등록 risk 인용, 사용자는 최종 보고에서 사후 확인 · 이견이면 --by user 로 새 분류)
  python harness/mark.py classify "근거" --wo WO-02 --tier T1 --risk low --basis prospective --by lead --self-dev  # 자기 개발 작업 지시서 분류
  python harness/mark.py incident "..." --wo WO-H136 --category skipped_step --turns 0 --minutes 15  # lane 사건 기록 (WO-H136 L7)
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

from events import (
    LEGACY_REVIEW_ROUTE,
    build_parent_map,
    default_base_tag,
    is_fasttrack_exempt,
    log_event,
    read_events,
    resolve_fasttrack_advisory,
    sessions_by_wo,
    shares_context,
)
from paths import AGENTS, ASSIGNMENTS, ROLES, ROOT
import usage

STAGES = {
    "H1", "H2", "H3", "H4", "H5", "H6", "H7", "H8", "H9", "H10", "H11", "QA",
    "DEC", "MERGE",
}

INCIDENT_CATEGORIES = {
    "review_delay",
    "review_loop",
    "turn_count_anomaly",
    "skipped_step",
    "rework",
    "tool_defect",
    "spec_ambiguity",
    "limit_stop",
    "other",
}


SESSION_ROLES = {"test_author", "implementer"}
REVIEW_ROLES = {"reviewer", "adversary"}


def _config_file(primary: Path, name: str) -> Path:
    if primary.is_file():
        return primary
    alt = ROOT / "config" / name
    return alt if alt.is_file() else primary


def _load_session_config() -> tuple[list[tuple[str, str]] | None, bool]:
    """roles.toml [separation] session_pairs 와 fasttrack_advisory 를 읽는다."""
    roles_path = _config_file(ROLES, "roles.toml")
    if not roles_path.is_file():
        return None, False
    try:
        doc = tomllib.loads(roles_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        print(f"경고: 역할 설정 읽기 실패: {e}", file=sys.stderr)
        return None, False
    sep = doc.get("separation", {})
    if not isinstance(sep, dict):
        return None, False
    fasttrack_advisory, ft_err = resolve_fasttrack_advisory(sep.get("fasttrack_advisory"), ROOT)
    if ft_err:
        print(f"경고: {ft_err}", file=sys.stderr)
    if "session_pairs" not in sep:
        return None, fasttrack_advisory
    raw = sep.get("session_pairs")
    if not isinstance(raw, list):
        return None, fasttrack_advisory
    out: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, list) and len(item) == 2 and all(isinstance(x, str) and x.strip() for x in item):
            out.append((item[0].strip(), item[1].strip()))
    return out, fasttrack_advisory


def _warn_route_advisory_once(
    wo: str,
    reviewer: str,
    reviewer_role: str,
    route: str,
) -> None:
    """HW-25: review --route 시 실제 검토자 계열을 advisory_pairs 와 대조해 슬라이스당 1회만 경고 · 기록한다."""
    roles_path = _config_file(ROLES, "roles.toml")
    agents_path = _config_file(AGENTS, "agents.toml")
    assign_path = _config_file(ASSIGNMENTS, "assignments.toml")
    if not (roles_path.is_file() and agents_path.is_file() and assign_path.is_file()):
        return
    try:
        roles_doc = tomllib.loads(roles_path.read_text(encoding="utf-8"))
        agents_doc = tomllib.loads(agents_path.read_text(encoding="utf-8"))
        assign_doc = tomllib.loads(assign_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return

    sep = roles_doc.get("separation", {})
    raw_pairs = sep.get("advisory_pairs", []) if isinstance(sep, dict) else []
    advisory_pairs: list[tuple[str, str]] = []
    if isinstance(raw_pairs, list):
        for item in raw_pairs:
            if isinstance(item, list) and len(item) == 2 and all(isinstance(x, str) and x.strip() for x in item):
                advisory_pairs.append((item[0].strip(), item[1].strip()))
    if not advisory_pairs:
        return

    agents_tbl = agents_doc.get("agents", {})
    families: dict[str, str] = {}
    if isinstance(agents_tbl, dict):
        for name, info in agents_tbl.items():
            if isinstance(name, str) and isinstance(info, dict) and isinstance(info.get("family"), str) and info["family"].strip():
                families[name] = info["family"].strip()
    reviewer_fam = families.get(reviewer)
    if not reviewer_fam:
        return

    slice_tbl = assign_doc.get("slice", {})
    if not isinstance(slice_tbl, dict):
        return
    slice_id: str | None = None
    slice_data: dict[str, Any] | None = None
    if wo in slice_tbl and isinstance(slice_tbl[wo], dict):
        slice_id, slice_data = wo, slice_tbl[wo]
    else:
        for sid, sdata in slice_tbl.items():
            if isinstance(sdata, dict) and sdata.get("wo") == wo:
                slice_id, slice_data = sid, sdata
                break
    if slice_id is None or slice_data is None:
        return

    meta_keys = {"status", "reason", "review_route", "wo"}
    assigned = {
        k: v.strip()
        for k, v in slice_data.items()
        if k not in meta_keys and isinstance(v, str) and v.strip()
    }
    has_exact = any(reviewer_role in p for p in advisory_pairs)
    match_role = reviewer_role if (has_exact or reviewer_role != "reviewer") else "adversary"

    existing_evs = _read_events_safe()
    recorded_sep: set[tuple] = set()
    recorded_wo: set[tuple] = set()
    for ev in existing_evs:
        if (
            isinstance(ev, dict)
            and ev.get("kind") == "separation_warning"
            and isinstance(ev.get("pair"), list)
            and isinstance(ev.get("agents"), list)
        ):
            recorded_sep.add((ev.get("slice"), tuple(ev["pair"]), tuple(ev["agents"]), ev.get("family")))
            if isinstance(ev.get("wo"), str):
                recorded_wo.add((ev.get("wo"), tuple(ev["pair"]), tuple(ev["agents"]), ev.get("family")))

    for r1, r2 in advisory_pairs:
        if r1 == match_role and r2 in assigned:
            a1, a2 = reviewer, assigned[r2]
        elif r2 == match_role and r1 in assigned:
            a1, a2 = assigned[r1], reviewer
        else:
            continue
        f1, f2 = families.get(a1), families.get(a2)
        if not (f1 and f2 and f1 == f2):
            continue
        key = (slice_id, (r1, r2), (a1, a2), f1)
        wo_key = (wo, (r1, r2), (a1, a2), f1)
        if key in recorded_sep or wo_key in recorded_wo:
            continue
        print(
            f"경고: [분리 권장] {slice_id}: {r1}({a1}) 와 {r2}({a2}) 가 같은 계열 '{f1}' (review_route={route})",
            file=sys.stderr,
        )
        _safe_log_event(
            "separation_warning",
            slice=slice_id,
            wo=wo,
            pair=[r1, r2],
            agents=[a1, a2],
            family=f1,
            review_route=route,
        )
        recorded_sep.add(key)
        recorded_wo.add(wo_key)


def _counterpart_roles(session_pairs: list[tuple[str, str]], role: str) -> list[str]:
    others: list[str] = []
    for r1, r2 in session_pairs:
        if r1 == role and r2 not in others:
            others.append(r2)
        elif r2 == role and r1 not in others:
            others.append(r1)
    return others


def _read_events_safe() -> list[dict]:
    """원장을 읽고 깨진 줄은 건너뛴다. 읽기 실패 시 경고 후 빈 목록."""
    try:
        return read_events(skip_corrupt=True)
    except (OSError, UnicodeDecodeError) as e:
        msg = str(e).splitlines()[0] if str(e) else e.__class__.__name__
        print(f"경고: 원장 읽기 실패: {msg}", file=sys.stderr)
        return []


def _safe_log_event(kind: str, **fields: object) -> dict | None:
    try:
        return log_event(kind, **fields)
    except OSError as e:
        msg = str(e).splitlines()[0] if str(e) else e.__class__.__name__
        print(f"경고: 원장 기록 실패: {msg}", file=sys.stderr)
        return None


def _nonneg_int(val: object) -> int | None:
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        return None
    return val


def _nonneg_float(val: object) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    if math.isnan(f) or math.isinf(f) or f < 0:
        return None
    return f


def _valid_iso_ts(val: object) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s or "T" not in s:
        return None
    try:
        datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return s


def main() -> int:
    try:
        from harness import textio
    except ImportError:  # harness/ 를 sys.path 에 두고 실행할 때
        import textio
    textio.configure_stdio()
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["start", "end", "note", "wait-start", "wait-end", "review", "session", "base-tag", "amend-usage", "budget-extend", "budget-stop", "classify", "amend-cause", "incident"])
    ap.add_argument("value", nargs="?", default=None, help="단계(H1~H11, QA, DEC, MERGE), 검토자, 메모 또는 이유")
    ap.add_argument("--wo", default="")
    ap.add_argument("--decisions", type=int, default=0, help="결정 수 (0 이상)")
    ap.add_argument("--delegated", action="store_true", default=False, help="위임된 승인 표시 (wait-end 단독 한 줄이면 사람 대기 0, wait-start 도 호환)")
    ap.add_argument("--round", type=int, default=None, help="회차 (review: 0 이상, amend-usage: 1 이상)")
    ap.add_argument("--defects", type=int, default=None, help="계약 안 결함 수 (0 이상)")
    ap.add_argument("--new-defects", type=int, default=None, help="새로 찾은 결함 수 (0 이상)")
    ap.add_argument("--head", default=None, help="검토 대상 커밋 (review 전용)")
    ap.add_argument("--scope", default=None, help="검토 범위 (tests|impl, review 전용)")
    ap.add_argument("--tag", default=None, help="기준 태그 이름 (base-tag 전용)")
    ap.add_argument("--run-id", default=None, help="정정 대상 run_id (amend-usage 전용)")
    ap.add_argument("--reason", default=None, help="정정 이유 (amend-usage 전용)")
    ap.add_argument("--role", default=None, help="역할 (session: test_author|implementer, review: reviewer|adversary)")
    ap.add_argument("--value", dest="session_value", default=None, help="세션 ID (session 전용)")
    ap.add_argument("--session", default=None, help="검토 세션 ID (review 전용)")
    ap.add_argument("--parent", default=None, help="부모 세션 ID (session · review 전용)")
    ap.add_argument("--from-status", default=None, help="review_run status.json 경로 (review 전용)")
    ap.add_argument("--outside-files", type=int, default=None, help="변경 파일 밖 열람 파일 수 (review 전용)")
    ap.add_argument("--read-calls", type=int, default=None, help="Read·Grep·Glob 호출 수 (review 전용)")
    ap.add_argument("--seconds", type=float, default=None, help="검토 소요 초 (review 전용)")
    ap.add_argument("--index-used", default=None, help="참고 색인 파일 열람 여부 yes|no (review 전용)")
    ap.add_argument("--tests", default=None, help="검토 중 테스트 실행 여부 (ran|not_run|refused, review 전용)")
    ap.add_argument("--route", default=None, help="검토 경로 (remote|local_cli|other, review 전용)")
    ap.add_argument("--tier", default=None, help="티어 (T1|T2|T3)")
    ap.add_argument("--risk", default=None, help="위험도 (low|medium|high)")
    ap.add_argument("--basis", default=None, help="근거 (prospective|retrospective)")
    ap.add_argument("--by", default=None, help="분류 기록자: lead(위임 전 분류, 사용자는 최종 보고에서 사후 확인) 또는 user")
    ap.add_argument("--self-dev", action="store_true", default=False, help="자기 개발 작업 지시서 표식")
    ap.add_argument("--run", default=None, help="게이트 실행 파일 경로 (amend-cause 전용)")
    ap.add_argument("--cause", default=None, help="정정할 원인 (amend-cause 전용)")
    ap.add_argument("--category", default=None, help="사건 분류 (incident 전용)")
    ap.add_argument("--turns", type=int, default=None, help="사건 관련 턴 수 (incident 전용)")
    ap.add_argument("--minutes", type=int, default=None, help="사건 관련 시간(분) (incident 전용)")
    args = ap.parse_args()

    if args.action != "incident" and any(x is not None for x in (args.category, args.turns, args.minutes)):
        print("--category, --turns, --minutes는 incident에서만 쓸 수 있다")
        return 2

    if args.action != "classify" and any(x is not None for x in (args.tier, args.risk, args.basis)):
        print("--tier, --risk, --basis는 classify에서만 쓸 수 있다")
        return 2
    if args.action != "classify" and args.self_dev:
        print("--self-dev는 classify에서만 쓸 수 있다")
        return 2
    if args.action not in ("classify", "amend-cause") and args.by is not None:
        print("--by는 classify 또는 amend-cause에서만 쓸 수 있다")
        return 2
    if args.action != "amend-cause" and any(x is not None for x in (args.run, args.cause)):
        print("--run, --cause는 amend-cause에서만 쓸 수 있다")
        return 2
    if args.action in ("start", "end", "wait-start", "wait-end") and args.value not in STAGES:
        print(f"알 수 없는 단계: {args.value}. 가능한 값: {sorted(STAGES)}")
        return 2
    if args.wo and not re.fullmatch(r"([A-Za-z][A-Za-z0-9]*-[A-Za-z]*\d+[a-z]?|(?:S\d+|\d{2,})-[a-z0-9-]+)", args.wo):
        print(f"작업 ID 또는 슬라이스 ID 형식이 아니다: {args.wo} (예: WO-02, WO-01b, JS-01, WO-AK01, WO-H11, S01-app-state)")
        return 2
    if args.decisions < 0:
        print(f"--decisions는 0 이상의 정수여야 한다: {args.decisions}")
        return 2
    if args.action != "wait-end" and args.decisions != 0:
        print("--decisions는 wait-end에서만 쓸 수 있다")
        return 2
    if args.action not in ("wait-start", "wait-end") and args.delegated:
        print("--delegated는 wait-start 또는 wait-end에서만 쓸 수 있다")
        return 2
    if args.action != "review" and args.defects is not None:
        print("--defects는 review에서만 쓸 수 있다")
        return 2
    if args.action != "review" and args.new_defects is not None:
        print("--new-defects는 review에서만 쓸 수 있다")
        return 2
    if args.action not in ("session", "base-tag", "amend-usage") and args.value is None:
        print(f"{args.action} 에는 값 인자가 필요하다")
        return 2
    if args.action not in ("review", "amend-usage") and args.round is not None:
        print("--round는 review 또는 amend-usage에서만 쓸 수 있다")
        return 2
    if args.action != "review" and args.head is not None:
        print("--head는 review에서만 쓸 수 있다")
        return 2
    if args.action != "review" and args.scope is not None:
        print("--scope는 review에서만 쓸 수 있다")
        return 2
    if args.action != "base-tag" and args.tag is not None:
        print("--tag는 base-tag에서만 쓸 수 있다")
        return 2
    if args.action != "amend-usage" and any(x is not None for x in (args.run_id, args.reason)):
        print("--run-id, --reason은 amend-usage에서만 쓸 수 있다")
        return 2
    if args.action != "session" and args.session_value is not None:
        print("--value는 session에서만 쓸 수 있다")
        return 2
    if args.action not in ("session", "review") and args.role is not None:
        print("--role은 session 또는 review에서만 쓸 수 있다")
        return 2
    if args.action not in ("session", "review") and args.parent is not None:
        print("--parent는 session 또는 review에서만 쓸 수 있다")
        return 2
    if args.action != "review" and any(
        x is not None for x in (args.session, args.from_status, args.outside_files, args.read_calls, args.seconds, args.index_used)
    ):
        print("--session, --from-status, --outside-files, --read-calls, --seconds, --index-used는 review에서만 쓸 수 있다")
        return 2
    if args.action != "review" and args.tests is not None:
        print("--tests는 review에서만 쓸 수 있다")
        return 2
    if args.action != "review" and args.route is not None:
        print("--route는 review에서만 쓸 수 있다")
        return 2

    if args.action == "base-tag":
        if args.value is not None:
            print("base-tag 에는 위치 인자 대신 --tag 를 쓴다")
            return 2
        if not args.wo or not args.wo.strip():
            print("--wo가 필요하다")
            return 2
        if not args.tag or not args.tag.strip():
            print("--tag가 필요하다")
            return 2
        tag = args.tag.strip()
        pat = default_base_tag(args.wo, ROOT)
        m_tag = re.fullmatch(rf"{re.escape(pat)}-([1-9]\d*)", tag)
        if not (tag == pat or (m_tag is not None and int(m_tag.group(1)) >= 2)):
            print(f"--tag 이름({tag})은 기준 태그 패턴({pat} 또는 {pat}-<N>, N>=2)과 일치해야 한다")
            return 2
        p_tag = subprocess.run(
            ["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        sha = p_tag.stdout.strip()
        if p_tag.returncode != 0 or not sha:
            print(f"태그를 커밋으로 확인할 수 없다: {tag}")
            return 2
        p_lock = subprocess.run(
            ["git", "cat-file", "-e", f"{sha}:config/test_lock.json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if p_lock.returncode != 0:
            print(f"태그({tag}) 커밋에 config/test_lock.json 파일이 없다")
            return 2
        e = log_event("base_tag", wo=args.wo, tag=tag, sha=sha)
        print(f"기록: {e['ts']} {e['kind']} {args.wo} tag={tag} sha={sha}")
        return 0

    if args.action == "amend-usage":
        if args.value is not None:
            print("amend-usage 에는 위치 인자를 쓰지 않는다")
            return 2
        if not args.wo or not args.wo.strip():
            print("--wo가 필요하다")
            return 2
        if not args.run_id or not args.run_id.strip():
            print("--run-id가 필요하다")
            return 2
        if args.round is None or isinstance(args.round, bool) or args.round < 1:
            print(f"--round는 1 이상의 정수여야 한다: {args.round}")
            return 2
        if not args.reason or not args.reason.strip():
            print("--reason이 필요하다")
            return 2
        run_id = args.run_id.strip()
        reason = args.reason.strip()
        matches = [
            e for e in read_events()
            if isinstance(e, dict)
            and e.get("kind") == "model_usage"
            and e.get("wo") == args.wo
            and e.get("run_id") == run_id
        ]
        if not matches:
            print(f"같은 WO({args.wo})에 run_id={run_id} 인 model_usage 기록이 없다")
            return 2
        orig = matches[-1]
        payload = {k: v for k, v in orig.items() if k not in ("ts", "head", "branch", "kind", "correction")}
        payload["round"] = args.round
        payload["correction"] = {
            "of_ts": orig.get("ts"),
            "field": "round",
            "from": orig.get("round"),
            "to": args.round,
            "by": "lead",
            "reason": reason,
        }
        try:
            e = usage.record(**payload)
        except ValueError as err:
            print(f"정정 기록 검증 오류: {err}")
            return 2
        if e is None:
            print("정정 기록 저장에 실패했다")
            return 2
        print(f"기록: {e['ts']} {e['kind']} {args.wo} run_id={run_id} round={args.round}")
        return 0

    if args.action == "session":
        if args.value is not None:
            print("session 에는 위치 인자 대신 --value 를 쓴다")
            return 2
        if not args.wo or not args.wo.strip():
            print("--wo가 필요하다")
            return 2
        if args.role not in SESSION_ROLES:
            print(f"--role은 {sorted(SESSION_ROLES)} 중 하나여야 한다: {args.role}")
            return 2
        if not args.session_value or not args.session_value.strip():
            print("--value(세션 ID)는 비어 있을 수 없다")
            return 2
        if args.parent is not None and not args.parent.strip():
            print("--parent는 비어 있을 수 없다")
            return 2
        session_id = args.session_value.strip()
        parent_session = args.parent.strip() if args.parent is not None else None
        session_pairs, fasttrack_advisory = _load_session_config()
        fasttrack_shared = False
        fasttrack_warnings: list[str] = []
        if session_pairs:
            others = _counterpart_roles(session_pairs, args.role)
            if others:
                evs = _read_events_safe()
                by_role = sessions_by_wo(evs).get(args.wo, {})
                extra = [(session_id, parent_session)] if parent_session is not None else None
                parent_map = build_parent_map(evs, extra_edges=extra)
                for other in others:
                    other_sessions = sorted(by_role.get(other, set()))
                    if any(shares_context(session_id, s, parent_map) for s in other_sessions):
                        if is_fasttrack_exempt(args.role, other, args.wo, evs, fasttrack_advisory):
                            fasttrack_shared = True
                            fasttrack_warnings.append(
                                f"경고: 패스트트랙 예외({args.wo})로 {other} 와 {args.role} 의 같은 세션 맥락('{session_id}') 공유를 허용한다"
                            )
                        else:
                            print(
                                f"오류: 같은 WO({args.wo})의 {other} 와 {args.role} 이 같은 세션 맥락(세션 '{session_id}')을 공유할 수 없다",
                                file=sys.stderr,
                            )
                            return 1
        for msg in fasttrack_warnings:
            print(msg, file=sys.stderr)
        session_fields: dict[str, Any] = {"wo": args.wo, "role": args.role, "session": session_id}
        if parent_session is not None:
            session_fields["parent"] = parent_session
        if fasttrack_shared:
            session_fields["context_check"] = "fasttrack_shared"
        e = _safe_log_event("role_session", **session_fields)
        if e is not None:
            print(f"기록: {e['ts']} {e['kind']} {args.wo} role={args.role} session={session_id}")
        return 0

    if args.action == "incident":
        if not args.value or not args.value.strip():
            print("메모가 필요하다")
            return 2
        if not args.wo or not args.wo.strip():
            print("--wo가 필요하다")
            return 2
        if not args.category or not args.category.strip():
            print("--category가 필요하다")
            return 2
        if args.category not in INCIDENT_CATEGORIES:
            print(f"--category는 {sorted(INCIDENT_CATEGORIES)} 중 하나여야 한다: {args.category}")
            return 2
        if args.turns is not None and args.turns < 0:
            print(f"--turns는 0 이상의 정수여야 한다: {args.turns}")
            return 2
        if args.minutes is not None and args.minutes < 0:
            print(f"--minutes는 0 이상의 정수여야 한다: {args.minutes}")
            return 2

        e = log_event(
            "lane_incident",
            wo=args.wo,
            category=args.category,
            turns=args.turns,
            minutes=args.minutes,
            note=args.value.strip(),
        )
        print(f"기록: {e['ts']} {e['kind']} {args.wo} category={args.category} turns={args.turns} minutes={args.minutes} note={args.value.strip()}")
        return 0

    if args.action == "classify":
        if not args.value or not args.value.strip():
            print("근거가 필요하다")
            return 2
        if not args.wo or not args.wo.strip():
            print("--wo가 필요하다")
            return 2
        if args.tier not in ("T1", "T2", "T3"):
            print(f"--tier는 T1, T2, T3 중 하나여야 한다: {args.tier}")
            return 2
        if args.risk not in ("low", "medium", "high"):
            print(f"--risk는 low, medium, high 중 하나여야 한다: {args.risk}")
            return 2
        if args.basis not in ("prospective", "retrospective"):
            print(f"--basis는 prospective, retrospective 중 하나여야 한다: {args.basis}")
            return 2
        if not args.by or not args.by.strip():
            print("--by(확인자)가 필요하다")
            return 2
        event_fields: dict[str, Any] = {
            "wo": args.wo,
            "tier": args.tier,
            "risk": args.risk,
            "reason": args.value.strip(),
            "basis": args.basis,
            "confirmed_by": args.by.strip(),
        }
        if args.self_dev:
            event_fields["work_kind"] = "self-development"
        e = log_event(
            "wo_class",
            **event_fields,
        )
        print(f"기록: {e['ts']} {e['kind']} {args.wo} tier={args.tier} risk={args.risk} basis={args.basis} by={args.by}")
        return 0

    if args.action == "amend-cause":
        if not args.value or not args.value.strip():
            print("근거가 필요하다")
            return 2
        if not args.wo or not args.wo.strip():
            print("--wo가 필요하다")
            return 2
        if not args.run or not args.run.strip():
            print("--run이 필요하다")
            return 2
        if args.cause not in ("implementer", "test", "harness"):
            print(f"--cause는 implementer, test, harness 중 하나여야 한다: {args.cause}")
            return 2
        if not args.by or not args.by.strip():
            print("--by(확인자)가 필요하다")
            return 2
        matching_runs = [
            e for e in read_events()
            if e.get("kind") == "gate_run"
            and e.get("wo") == args.wo
            and e.get("run_file") == args.run
        ]
        if not matching_runs:
            print(f"--run 이 같은 WO ({args.wo})의 gate_run 에 없습니다: {args.run}")
            return 2
        e = log_event(
            "cause_amend",
            wo=args.wo,
            run_file=args.run,
            cause=args.cause,
            reason=args.value.strip(),
            by=args.by.strip(),
        )
        print(f"기록: {e['ts']} {e['kind']} {args.wo} run_file={args.run} cause={args.cause} by={args.by}")
        return 0

    if args.action == "review":
        if not args.value or not args.value.strip():
            print("검토자 이름이 필요하다")
            return 2
        if args.round is None or args.round < 0:
            print(f"--round는 0 이상의 정수여야 한다: {args.round}")
            return 2
        if args.defects is None or args.defects < 0:
            print(f"--defects는 0 이상의 정수여야 한다: {args.defects}")
            return 2
        if args.new_defects is not None and (args.new_defects < 0 or args.new_defects > args.defects):
            print(f"--new-defects는 0 이상 {args.defects} 이하의 정수여야 한다: {args.new_defects}")
            return 2
        reviewer_role = args.role if args.role is not None else "reviewer"
        if reviewer_role not in REVIEW_ROLES:
            print(f"review --role은 {sorted(REVIEW_ROLES)} 중 하나여야 한다: {args.role}")
            return 2
        if args.session is not None and not args.session.strip():
            print("--session은 비어 있을 수 없다")
            return 2
        if args.parent is not None and not args.parent.strip():
            print("--parent는 비어 있을 수 없다")
            return 2
        parent_session = args.parent.strip() if args.parent is not None else None
        if args.outside_files is not None and args.outside_files < 0:
            print(f"--outside-files는 0 이상의 정수여야 한다: {args.outside_files}")
            return 2
        if args.read_calls is not None and args.read_calls < 0:
            print(f"--read-calls는 0 이상의 정수여야 한다: {args.read_calls}")
            return 2
        if args.seconds is not None and (math.isnan(args.seconds) or math.isinf(args.seconds) or args.seconds < 0):
            print(f"--seconds는 0 이상의 유한한 숫자여야 한다: {args.seconds}")
            return 2
        if args.index_used is not None and args.index_used not in ("yes", "no"):
            print(f"--index-used는 yes 또는 no여야 한다: {args.index_used}")
            return 2
        if args.tests is not None and args.tests not in ("ran", "not_run", "refused"):
            print(f"--tests는 ran, not_run, refused 중 하나여야 한다: {args.tests}")
            return 2
        if args.route == LEGACY_REVIEW_ROUTE:
            args.route = "remote"
        if args.route is not None and args.route not in ("remote", "local_cli", "other"):
            print(f"--route는 remote, local_cli, other 중 하나여야 한다: {args.route}")
            return 2
        if args.scope is not None and args.scope not in ("tests", "impl"):
            print(f"--scope는 tests 또는 impl 중 하나여야 한다: {args.scope}")
            return 2
        review_head: str | None = None
        if args.head is not None:
            raw_head = args.head.strip()
            if not raw_head or raw_head.startswith("-"):
                print(f"--head 값이 올바르지 않다: {args.head!r}")
                return 2
            p_head = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", f"{raw_head}^{{commit}}"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            full_sha = p_head.stdout.strip()
            if p_head.returncode != 0 or not re.fullmatch(r"[0-9a-fA-F]{40}", full_sha):
                print(f"--head 커밋을 확인할 수 없다: {args.head}")
                return 2
            review_head = full_sha

        st_session: str | None = None
        st_outside: int | None = None
        st_reads: int | None = None
        st_seconds: float | None = None
        st_index_used: bool | None = None
        st_finished_at: str | None = None
        st_head: str | None = None
        if args.from_status is not None:
            st_path = Path(args.from_status)
            try:
                st_doc = json.loads(st_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                print(f"--from-status 파일을 읽을 수 없다: {args.from_status} ({exc.__class__.__name__})")
                return 2
            if not isinstance(st_doc, dict):
                print(f"--from-status JSON 객체가 아니다: {args.from_status}")
                return 2
            raw_sid = st_doc.get("session_id")
            if isinstance(raw_sid, str) and raw_sid.strip():
                st_session = raw_sid.strip()
            depth = st_doc.get("depth")
            if isinstance(depth, dict):
                st_outside = _nonneg_int(depth.get("outside_files"))
                st_reads = _nonneg_int(depth.get("read_calls"))
                st_seconds = _nonneg_float(depth.get("seconds"))
                if isinstance(depth.get("index_used"), bool):
                    st_index_used = depth.get("index_used")
            if st_seconds is None:
                st_seconds = _nonneg_float(st_doc.get("seconds"))
            st_finished_at = _valid_iso_ts(st_doc.get("finished_at"))
            if review_head is None and st_doc.get("head_dirty") is False:
                raw_st_head = st_doc.get("head_sha")
                if isinstance(raw_st_head, str):
                    cand_st_head = raw_st_head.strip()
                    if re.fullmatch(r"[0-9a-fA-F]{40}", cand_st_head):
                        p_st_head = subprocess.run(
                            ["git", "rev-parse", "--verify", "--quiet", f"{cand_st_head}^{{commit}}"],
                            cwd=ROOT,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                        )
                        full_st_sha = p_st_head.stdout.strip()
                        if p_st_head.returncode == 0 and re.fullmatch(r"[0-9a-fA-F]{40}", full_st_sha):
                            st_head = full_st_sha
        if review_head is None and st_head is not None:
            review_head = st_head

        reviewer_session = args.session.strip() if args.session is not None else st_session
        outside_files = args.outside_files if args.outside_files is not None else st_outside
        read_calls = args.read_calls if args.read_calls is not None else st_reads
        review_seconds = args.seconds if args.seconds is not None else st_seconds
        index_used: bool | None = (args.index_used == "yes") if args.index_used is not None else st_index_used

        session_pairs, _ = _load_session_config()
        others = _counterpart_roles(session_pairs, reviewer_role) if session_pairs else []
        if not session_pairs or not others:
            session_check = "not_configured"
        else:
            evs = _read_events_safe() if args.wo else []
            by_role = sessions_by_wo(evs).get(args.wo, {}) if args.wo else {}
            counterpart_sessions: set[str] = set()
            for other in others:
                counterpart_sessions.update(by_role.get(other, set()))
            if reviewer_session is None or not counterpart_sessions:
                if reviewer_session is None and parent_session is not None and counterpart_sessions:
                    parent_map = build_parent_map(evs)
                    if any(shares_context(parent_session, cs, parent_map) for cs in sorted(counterpart_sessions)):
                        print(
                            f"오류: 같은 WO({args.wo})의 상대 역할과 {reviewer_role} 이 같은 세션 맥락(부모 세션 '{parent_session}')을 공유할 수 없다",
                            file=sys.stderr,
                        )
                        return 1
                session_check = "unverified"
                print(
                    f"경고: 검토 세션 대조 미확인 (wo={args.wo}, role={reviewer_role}, reviewer_session={reviewer_session})",
                    file=sys.stderr,
                )
            else:
                extra = [(reviewer_session, parent_session)] if parent_session is not None else None
                parent_map = build_parent_map(evs, extra_edges=extra)
                if any(shares_context(reviewer_session, cs, parent_map) for cs in sorted(counterpart_sessions)):
                    print(
                        f"오류: 같은 WO({args.wo})의 상대 역할과 {reviewer_role} 이 같은 세션 맥락(세션 '{reviewer_session}')을 공유할 수 없다",
                        file=sys.stderr,
                    )
                    return 1
                session_check = "distinct"

        is_shallow: bool | None = None
        if outside_files is not None or read_calls is not None:
            is_shallow = (outside_files == 0) or (read_calls is not None and read_calls < 5)
            if is_shallow:
                print(
                    f"경고: 얕은 검토 (outside_files={outside_files}, read_calls={read_calls})",
                    file=sys.stderr,
                )

        new_defects = args.new_defects if args.new_defects is not None else (args.defects if args.round <= 1 else None)
        review_fields: dict[str, Any] = {
            "reviewer": args.value.strip(),
            "round": args.round,
            "contract_defects": args.defects,
            "new_defects": new_defects,
            "wo": args.wo,
            "reviewer_role": reviewer_role,
            "session_check": session_check,
        }
        if reviewer_session is not None:
            review_fields["reviewer_session"] = reviewer_session
        if parent_session is not None:
            review_fields["reviewer_parent"] = parent_session
        if outside_files is not None:
            review_fields["outside_files"] = outside_files
        if read_calls is not None:
            review_fields["read_calls"] = read_calls
        if review_seconds is not None:
            review_fields["review_seconds"] = review_seconds
        if index_used is not None:
            review_fields["index_used"] = index_used
        if is_shallow is not None:
            review_fields["shallow"] = is_shallow
        if args.tests is not None:
            review_fields["tests_run"] = args.tests
        if args.route is not None:
            review_fields["review_route"] = args.route
        if review_head is not None:
            review_fields["head"] = review_head
        if args.scope is not None:
            review_fields["scope"] = args.scope
        if st_finished_at is not None:
            review_fields["review_finished_at"] = st_finished_at
        e = _safe_log_event("review_run", **review_fields)
        if e is not None:
            print(f"기록: {e['ts']} {e['kind']} {args.value} round={args.round} defects={args.defects} {args.wo}")
        if args.route and args.wo:
            _warn_route_advisory_once(args.wo, args.value.strip(), reviewer_role, args.route)
        return 0

    if args.action in ("budget-extend", "budget-stop"):
        if not args.value or not args.value.strip():
            print("이유가 필요하다")
            return 2
        kind = "budget_extend" if args.action == "budget-extend" else "budget_stop"
        e = log_event(kind, reason=args.value.strip(), wo=args.wo)
        print(f"기록: {e['ts']} {e['kind']} {args.value} {args.wo}")
        return 0

    if args.action in ("wait-start", "wait-end"):
        open_human = 0
        open_delegated = 0
        for e in read_events():
            if e.get("stage") == args.value and e.get("wo", "") == args.wo:
                is_del = e.get("delegated") is True
                if e.get("kind") == "human_wait_start":
                    if is_del:
                        open_delegated += 1
                    else:
                        open_human += 1
                elif e.get("kind") == "human_wait_end":
                    if is_del:
                        open_delegated = max(0, open_delegated - 1)
                    else:
                        open_human = max(0, open_human - 1)
        matching_open = open_delegated if args.delegated else open_human
        if args.action == "wait-end" and not args.delegated and open_human <= 0:
            print(
                f"열린 wait-start가 없다: 구간={args.value}, wo={args.wo} "
                f"(직접 사람 승인이면 wait-start {args.value} --wo {args.wo} 먼저 | "
                f"위임 승인(사람 대기 0)이면: python harness/mark.py wait-end {args.value} --wo {args.wo} --decisions <결정 수> --delegated)"
            )
            return 2
        if args.action == "wait-start" and matching_open > 0:
            print(f"이미 열린 wait-start가 있다: 구간={args.value}, wo={args.wo}")
            return 2

    fields: dict[str, object] = {
        "stage": args.value if args.action != "note" else None,
        "note": args.value if args.action == "note" else None,
        "wo": args.wo,
    }
    if args.action == "wait-end":
        fields["decisions"] = args.decisions
    if args.delegated:
        fields["delegated"] = True

    e = log_event(f"human_{args.action.replace('-', '_')}", **fields)
    print(f"기록: {e['ts']} {e['kind']} {args.value} {args.wo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
