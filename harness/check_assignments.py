"""GA: 역할 배정 제약 검사 (HD-17, HD-18).

하네스는 '어떤 모델이 어떤 역할을 맡는가'를 정하지 않는다. 정하는 것은 관계뿐이다:
같은 슬라이스 안에서 roles.toml [separation] 의 두 역할은 다른 모델 계열이어야 한다.

검사 1. config/assignments.toml 의 모든 슬라이스가 분리 제약을 지키는가
검사 2. 배정에 쓴 에이전트와 역할이 등록되어 있는가 (agents.toml, roles.toml)
검사 3. work_orders/*.md 머리말의 agent 가 그 슬라이스 · 역할의 배정과 같은가
검사 4. work_orders/*.md 머리말의 family 가 agent 의 등록 계열과 같은가 (실제 계열 대조)
검사 5. config/delegation.toml 이 있을 때: 지시서의 job 위임 기록에서 실제 계열을 읽어 대조

사용:
  python harness/check_assignments.py
  python harness/check_assignments.py --assignments <다른 파일>   # 하네스 자체 시험용
종료 코드: 0 통과, 1 위반
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
from events import (  # noqa: E402
    build_parent_map,
    is_fasttrack_exempt,
    log_event,
    read_events,
    resolve_fasttrack_advisory,
    sessions_by_wo,
    shares_context,
)
from paths import AGENTS, ASSIGNMENTS, CONFIG, ROLES  # noqa: E402
from rules import list_rule_versions, load_rule_file, load_rules_state  # noqa: E402
try:
    from harness import textio
except ImportError:  # harness/ 를 sys.path 에 두고 실행할 때
    import textio
WORK_ORDERS = ROOT / "work_orders"
DELEGATION = CONFIG / "delegation.toml"

META_KEYS = {"status", "reason", "review_route"}


def _config_file(primary: Path, name: str) -> Path:
    if primary.is_file():
        return primary
    alt = ROOT / "config" / name
    return alt if alt.is_file() else primary


def header(path: Path) -> dict[str, str]:
    """작업 지시서 첫 ```yaml 블록에서 key: value 를 읽는다 (주석 제거, 첫 단어만)."""
    text = path.read_text(encoding="utf-8")
    m = re.search(r"```yaml\n(.*?)```", text, re.S)
    out: dict[str, str] = {}
    if not m:
        return out
    for line in m.group(1).splitlines():
        km = re.match(r"^([a-z_]+):\s*(\S+)", line)
        if km:
            out[km.group(1)] = km.group(2)
    return out


def _is_valid_pair(item: object) -> bool:
    return (
        isinstance(item, list)
        and len(item) == 2
        and all(isinstance(x, str) and bool(x.strip()) for x in item)
    )


def check_with_warnings(assign_path: Path) -> tuple[list[str], list[str], list[dict]]:
    roles_path = _config_file(ROLES, "roles.toml")
    agents_path = _config_file(AGENTS, "agents.toml")
    delegation_path = _config_file(DELEGATION, "delegation.toml")
    roles = tomllib.loads(roles_path.read_text(encoding="utf-8"))
    sep = roles.get("separation", {})
    if not isinstance(sep, dict):
        sep = {}
    pairs = sep.get("pairs")
    families = {k: v["family"] for k, v in tomllib.loads(agents_path.read_text(encoding="utf-8"))["agents"].items()}
    slices = tomllib.loads(assign_path.read_text(encoding="utf-8")).get("slice", {})

    # WO-H216 HW-25: 원장의 separation_warning · review_route 기록을 안전하게 읽는다.
    try:
        ev_rows = read_events(skip_corrupt=True)
    except (OSError, UnicodeDecodeError, ValueError):
        ev_rows = []
    recorded_sep: set[tuple] = set()
    last_review_by_wo: dict[str, dict[str, tuple[str, str]]] = {}
    for ev in ev_rows:
        if not isinstance(ev, dict):
            continue
        kind = ev.get("kind")
        if (
            kind == "separation_warning"
            and isinstance(ev.get("pair"), list)
            and isinstance(ev.get("agents"), list)
        ):
            recorded_sep.add((ev.get("slice"), tuple(ev["pair"]), tuple(ev["agents"]), ev.get("family")))
        elif kind == "review_run":
            ev_wo = ev.get("wo")
            ev_route = ev.get("review_route")
            ev_reviewer = ev.get("reviewer")
            if (
                isinstance(ev_wo, str)
                and ev_wo.strip()
                and isinstance(ev_route, str)
                and ev_route.strip()
                and isinstance(ev_reviewer, str)
                and ev_reviewer.strip()
            ):
                ev_role = ev.get("reviewer_role")
                role_key = ev_role.strip() if isinstance(ev_role, str) and ev_role.strip() else "adversary"
                last_review_by_wo.setdefault(ev_wo.strip(), {})[role_key] = (ev_reviewer.strip(), ev_route.strip())

    violations: list[str] = []
    warnings: list[str] = []
    advisory_hits: list[dict] = []
    valid_pairs: list[tuple[str, str]] = []
    if pairs is None:
        violations.append("[설정] roles.toml 에 [separation] pairs 가 없다")
    elif not isinstance(pairs, list):
        violations.append("[설정] roles.toml [separation] pairs 는 목록이어야 한다")
    else:
        for item in pairs:
            if not _is_valid_pair(item):
                violations.append(
                    f"[설정] roles.toml [separation] pairs 항목은 문자열 두 개짜리 목록이어야 한다: {item!r}"
                )
                continue
            valid_pairs.append((item[0], item[1]))
    hard_pair_sets = {frozenset(p) for p in valid_pairs}
    advisory_pairs: list[tuple[str, str]] = []
    if "advisory_pairs" in sep:
        adv_raw = sep.get("advisory_pairs")
        if not isinstance(adv_raw, list):
            violations.append("[설정] roles.toml [separation] advisory_pairs 는 목록이어야 한다")
        else:
            for item in adv_raw:
                if not _is_valid_pair(item):
                    violations.append(
                        f"[설정] roles.toml [separation] advisory_pairs 항목은 문자열 두 개짜리 목록이어야 한다: {item!r}"
                    )
                    continue
                if frozenset(item) in hard_pair_sets:
                    violations.append(
                        f"[설정] roles.toml [separation] advisory_pairs 의 쌍 {item} 이 pairs 에도 있다"
                    )
                    continue
                advisory_pairs.append((item[0], item[1]))
    session_pairs: list[tuple[str, str]] = []
    if "session_pairs" in sep:
        sess_raw = sep.get("session_pairs")
        if not isinstance(sess_raw, list):
            violations.append("[설정] roles.toml [separation] session_pairs 는 목록이어야 한다")
        else:
            for item in sess_raw:
                if not _is_valid_pair(item):
                    violations.append(
                        f"[설정] roles.toml [separation] session_pairs 항목은 문자열 두 개짜리 목록이어야 한다: {item!r}"
                    )
                    continue
                session_pairs.append((item[0], item[1]))
    fasttrack_advisory, ft_err = resolve_fasttrack_advisory(sep.get("fasttrack_advisory"), ROOT)
    if ft_err:
        violations.append(f"[설정] {ft_err}")

    # WO-H213 r4 계약 23: 규칙 버전 · 관리 구간 · pin 정합성 검사
    rules_state = load_rules_state(ROOT, roles_path=roles_path)
    if rules_state["available_versions"]:
        versions = list_rule_versions(ROOT)
        latest = rules_state["latest_version"]
        region_status = rules_state["region_status"]
        if region_status == "malformed":
            violations.append(f"[규칙] roles.toml 관리 구간 형식 오류: {rules_state['region_error']}")
        elif region_status == "none":
            warnings.append(
                f"[규칙] roles.toml 에 관리 구간이 없다 — 이관하려면 python harness/rules.py sync --wo <WO> --dry-run 으로 확인 뒤 적용하십시오 (최신 v{latest})"
            )
        elif region_status == "ok":
            pin = rules_state["pin"]
            pin_error = rules_state["pin_error"]
            if pin_error:
                violations.append(f"[규칙] {pin_error}")
            if pin is not None and pin not in versions:
                violations.append(f"[규칙] [rules] pin = {pin} 에 해당하는 규칙 파일이 없다")
            if rules_state["region_toml_error"]:
                violations.append(f"[규칙] 관리 구간 TOML 오류: {rules_state['region_toml_error']}")
            if rules_state["region_extra_keys"]:
                violations.append(
                    f"[규칙] 관리 구간에 [separation] 외 키가 있다: {rules_state['region_extra_keys']}"
                )
            if rules_state["outside_has_separation"]:
                violations.append("[규칙] 관리 구간 밖에 [separation] 이 있다")
            rv = rules_state["region_version"]
            if rv not in versions:
                violations.append(f"[규칙] 관리 구간 버전 v{rv} 의 규칙 파일이 없다")
            else:
                rule = load_rule_file(versions[rv])
                if not rules_state["region_toml_error"] and rules_state["region_separation"] != rule["separation"]:
                    violations.append(
                        f"[규칙] roles.toml 관리 구간(v{rv})이 templates/config/rules/v{rv}.toml 과 다르다 (손 수정 금지)"
                    )
            # WO-H213 r5 계약 30: pin 없이 원장 마지막 적용 버전보다 낮춘 손 되돌림 금지
            last_ver = rules_state["last_applied_version"]
            if pin is None and rv is not None and last_ver is not None and rv < last_ver:
                violations.append(
                    f"[규칙] roles.toml 관리 구간(v{rv})이 원장 마지막 적용 버전(v{last_ver})보다 낮다 — [rules] pin 없이 되돌림 금지"
                )
            elif pin is None and pin_error is None and latest is not None and rv is not None and rv < latest:
                warnings.append(
                    f"[규칙] 새 규칙 v{latest} 이 있다 (현재 v{rv}) — 다음 일감 경계에서 python harness/rules.py sync --wo <WO> 로 적용하십시오"
                )
    known_roles = (
        set(roles.get("roles", {}))
        | {r for p in valid_pairs for r in p}
        | {r for p in advisory_pairs for r in p}
        | {r for p in session_pairs for r in p}
    )
    if not slices:
        violations.append(f"[설정] {assign_path.name} 에 슬라이스 배정이 없다")

    for sid, a in slices.items():
        assigned = {k: v for k, v in a.items() if k not in META_KEYS}
        for role, agent in assigned.items():
            if role not in known_roles:
                violations.append(f"[등록] {sid}: 알 수 없는 역할 '{role}'")
            if agent not in families:
                violations.append(f"[등록] {sid}: agents.toml 에 없는 에이전트 '{agent}' ({role})")
        for r1, r2 in valid_pairs:
            if r1 in assigned and r2 in assigned:
                f1, f2 = families.get(assigned[r1]), families.get(assigned[r2])
                if f1 is not None and f1 == f2:
                    violations.append(
                        f"[분리] {sid}: {r1}({assigned[r1]}) 와 {r2}({assigned[r2]}) 가 같은 계열 '{f1}'"
                    )
        cfg_route = a.get("review_route").strip() if isinstance(a.get("review_route"), str) else ""
        wo_ref = a.get("wo").strip() if isinstance(a.get("wo"), str) and a.get("wo").strip() else None
        review_overrides = last_review_by_wo.get(sid) or (last_review_by_wo.get(wo_ref) if wo_ref else None)
        route_active = bool(cfg_route) or bool(review_overrides)
        adv_assigned = dict(assigned)
        active_route = cfg_route
        if review_overrides:
            for rev_role, (rev_agent, rev_route) in review_overrides.items():
                if rev_agent in families:
                    adv_assigned[rev_role] = rev_agent
                    if not active_route:
                        active_route = rev_route
        for r1, r2 in advisory_pairs:
            if r1 in adv_assigned and r2 in adv_assigned:
                a1, a2 = adv_assigned[r1], adv_assigned[r2]
                f1, f2 = families.get(a1), families.get(a2)
                if f1 is not None and f1 == f2:
                    hit_key = (sid, tuple([r1, r2]), tuple([a1, a2]), f1)
                    if route_active and hit_key in recorded_sep:
                        continue
                    warnings.append(f"[분리 권장] {sid}: {r1}({a1}) 와 {r2}({a2}) 가 같은 계열 '{f1}'")
                    hit_item: dict = {"slice": sid, "pair": [r1, r2], "agents": [a1, a2], "family": f1}
                    if active_route:
                        hit_item["review_route"] = active_route
                    advisory_hits.append(hit_item)

    # G1: config/delegation.toml 검사
    delegation_info: dict | None = None
    if delegation_path.is_file():
        try:
            del_doc = tomllib.loads(delegation_path.read_text(encoding="utf-8"))
            del_sec = del_doc.get("delegation", {})
            if not isinstance(del_sec, dict):
                violations.append(f"[설정] {delegation_path.name}: [delegation] 섹션이 없다")
                return violations, warnings, advisory_hits
            record = del_sec.get("record")
            family_key = del_sec.get("family_key")
            require_family = del_sec.get("require_family", False)

            if not isinstance(record, str) or "{job}" not in record:
                violations.append(f"[설정] {delegation_path.name}: record 에 '{{job}}' 이 없다")
                return violations, warnings, advisory_hits

            if (
                Path(record).is_absolute()
                or record.startswith("/")
                or record.startswith("\\")
                or bool(re.match(r"^[A-Za-z]:", record))
            ):
                violations.append(f"[설정] {delegation_path.name}: record 가 절대 경로이다")
                return violations, warnings, advisory_hits

            if ".." in Path(record).parts or ".." in record.replace("\\", "/").split("/"):
                violations.append(f"[설정] {delegation_path.name}: record 에 '..' 구성 요소가 포함되어 있다")
                return violations, warnings, advisory_hits

            if not isinstance(family_key, str) or not family_key:
                violations.append(f"[설정] {delegation_path.name}: family_key 가 비어 있거나 문자열이 아니다")
                return violations, warnings, advisory_hits

            delegation_info = {
                "record": record,
                "family_key": family_key,
                "require_family": bool(require_family),
            }
        except Exception as e:
            violations.append(f"[설정] {delegation_path.name}: TOML 파싱 실패: {e}")
            return violations, warnings, advisory_hits

    for wo in sorted(WORK_ORDERS.glob("*.md")) if WORK_ORDERS.is_dir() else []:
        h = header(wo)
        agent = h.get("agent")
        actual_family = h.get("family")
        job = h.get("job")

        if agent and actual_family:
            registered_family = families.get(agent)
            if actual_family != registered_family:
                violations.append(
                    f"[계열] {wo.name}: agent '{agent}' 실제 계열 '{actual_family}' ≠ 등록 '{registered_family}'"
                )

        if delegation_info is not None:
            # G4: require_family = true 이고 agent 가 있는 지시서에 family 도 job 도 없으면
            if delegation_info["require_family"] and agent and not actual_family and not job:
                violations.append(f"[계열] {wo.name}: family 또는 job 이 없다")

            # G2: 머리말에 agent 와 job 이 있으면
            if agent and job:
                if not re.fullmatch(r"[A-Za-z0-9._-]+", job):
                    violations.append(f"[계열] {wo.name}: job '{job}' 형식이 올바르지 않다")
                elif job in (".", ".."):
                    violations.append(f"[계열] {wo.name}: job '{job}' 은 올바르지 않다")
                else:
                    rel_record = delegation_info["record"].replace("{job}", job)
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

                    if not is_inside:
                        violations.append(f"[계열] {wo.name}: 위임 기록 경로가 프로젝트 루트 밖이다")
                    elif not resolved_path.is_file():
                        violations.append(f"[계열] {wo.name}: 위임 기록 {rel_record} 파일이 없다")
                    else:
                        try:
                            rec_text = resolved_path.read_bytes().decode("utf-8-sig")
                            rec_data = json.loads(rec_text)
                            if not isinstance(rec_data, dict):
                                violations.append(f"[계열] {wo.name}: 위임 기록 {rel_record} JSON 객체가 아니다")
                            else:
                                fam_k = delegation_info["family_key"]
                                if fam_k not in rec_data:
                                    violations.append(f"[계열] {wo.name}: 위임 기록 {rel_record} 에 '{fam_k}' 키가 없다")
                                else:
                                    rec_fam = str(rec_data[fam_k])
                                    registered_family = families.get(agent)
                                    # G3: 기록 계열 ≠ 등록 계열
                                    if rec_fam != registered_family:
                                        violations.append(
                                            f"[계열] {wo.name}: agent '{agent}' 위임 기록 계열 '{rec_fam}' ≠ 등록 '{registered_family}'"
                                        )
                                    # G3: 머리말 family 도 있으면 머리말 ≠ 기록
                                    if actual_family and actual_family != rec_fam:
                                        violations.append(
                                            f"[계열] {wo.name}: 머리말 family '{actual_family}' ≠ 위임 기록 '{rec_fam}'"
                                        )
                        except Exception as e:
                            violations.append(f"[계열] {wo.name}: 위임 기록 {rel_record} JSON 파싱 실패: {e}")

        sid, role = h.get("slice"), h.get("role")
        if not (sid and role and agent):
            continue  # 슬라이스에 묶이지 않은 지시서는 검사하지 않는다
        expected = slices.get(sid, {}).get(role)
        if expected is None:
            violations.append(f"[지시서] {wo.name}: 슬라이스 {sid} 에 역할 {role} 의 배정이 없다")
        elif agent != expected:
            violations.append(f"[지시서] {wo.name}: agent '{agent}' ≠ 배정 '{expected}' (슬라이스 {sid}, {role})")

    # WO-H213 계약 6 · 14 · 15: 원장 세션 계보 분리 검사 (원장 없음 · 깨진 줄은 위반 아님)
    if session_pairs:
        try:
            evs = read_events(skip_corrupt=True)
        except (OSError, UnicodeDecodeError):
            evs = []
        parent_map = build_parent_map(evs)
        by_wo = sessions_by_wo(evs)
        for wo_id in sorted(by_wo):
            by_role = by_wo[wo_id]
            for r1, r2 in session_pairs:
                overlaps = [
                    (s1, s2)
                    for s1 in sorted(by_role.get(r1, set()))
                    for s2 in sorted(by_role.get(r2, set()))
                    if shares_context(s1, s2, parent_map)
                ]
                if not overlaps:
                    continue
                desc = ", ".join(s1 if s1 == s2 else f"{s1}↔{s2}" for s1, s2 in overlaps)
                if is_fasttrack_exempt(r1, r2, wo_id, evs, fasttrack_advisory):
                    warnings.append(
                        f"[세션 권장] {wo_id}: 패스트트랙 예외로 {r1} 와 {r2} 의 같은 세션 맥락({desc}) 공유를 허용했다"
                    )
                else:
                    violations.append(
                        f"[세션] {wo_id}: {r1} 와 {r2} 가 같은 세션 맥락({desc})을 공유했다"
                    )

    return violations, warnings, advisory_hits


def check(assign_path: Path) -> list[str]:
    violations, _, _ = check_with_warnings(assign_path)
    return violations


def record_advisory_warnings(hits: list[dict]) -> None:
    if not hits:
        return
    try:
        existing = read_events()
    except (OSError, ValueError, UnicodeDecodeError) as e:
        msg = str(e).splitlines()[0] if str(e) else e.__class__.__name__
        print(f"경고: 원장 읽기 실패: {msg}", file=sys.stderr)
        return
    seen: set[tuple] = set()
    for e in existing:
        if (
            isinstance(e, dict)
            and e.get("kind") == "separation_warning"
            and isinstance(e.get("pair"), list)
            and isinstance(e.get("agents"), list)
        ):
            seen.add((e.get("slice"), tuple(e["pair"]), tuple(e["agents"]), e.get("family")))
    for hit in hits:
        key = (hit["slice"], tuple(hit["pair"]), tuple(hit["agents"]), hit["family"])
        if key in seen:
            continue
        try:
            extra_fields = {"review_route": hit["review_route"]} if hit.get("review_route") else {}
            log_event(
                "separation_warning",
                slice=hit["slice"],
                pair=hit["pair"],
                agents=hit["agents"],
                family=hit["family"],
                **extra_fields,
            )
            seen.add(key)
        except (OSError, ValueError, UnicodeDecodeError) as e:
            msg = str(e).splitlines()[0] if str(e) else e.__class__.__name__
            print(f"경고: 원장 기록 실패: {msg}", file=sys.stderr)
            break


def main() -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser()
    ap.add_argument("--assignments", type=Path, default=_config_file(ASSIGNMENTS, "assignments.toml"))
    args = ap.parse_args()
    violations, warnings, advisory_hits = check_with_warnings(args.assignments)
    if advisory_hits:
        record_advisory_warnings(advisory_hits)
    print(
        json.dumps(
            {"gate": "GA", "violations": violations, "warnings": warnings, "passed": not violations},
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
