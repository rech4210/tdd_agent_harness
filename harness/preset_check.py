#!/usr/bin/env python3
"""하네스 역할 프리셋 v2 분리 · 대체 검사 도구 (WO-H118 K1).

사용:
  python harness/preset_check.py <프리셋> [--combo <이름>] [--unavailable <에이전트>[,<에이전트>...]] [--root <경로>]
"""

from __future__ import annotations

import argparse
import itertools
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import textio  # noqa: E402

COMBO_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class PresetArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        print(f"오류: 인자 파싱 실패: {message}", file=sys.stderr)
        raise SystemExit(2)


def fail_input(msg: str) -> int:
    print(f"오류: {msg}", file=sys.stderr)
    return 2


def load_toml_file(path: Path, label: str) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, f"{label} 파일을 찾을 수 없습니다: {path}"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"{label} TOML 파싱 오류 ({path}): {exc}"
    if not isinstance(data, dict):
        return None, f"{label} 최상위 구조가 테이블이 아닙니다: {path}"
    return data, None


def validate_str_dict(obj: Any, section: str, allow_empty: bool = True) -> str | None:
    if not isinstance(obj, dict):
        return f"{section} 섹션은 테이블이어야 합니다."
    if not allow_empty and not obj:
        return f"{section} 섹션이 비어 있습니다."
    for k, v in obj.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip():
            return f"{section} 섹션의 키·값은 비어 있지 않은 문자열이어야 합니다: {k!r}={v!r}"
    return None


def validate_agents_table(obj: Any, source: str) -> tuple[dict[str, str] | None, str | None]:
    if obj is None:
        return {}, None
    if not isinstance(obj, dict):
        return None, f"{source} [agents] 섹션이 테이블이 아닙니다."
    families: dict[str, str] = {}
    for agent_name, info in obj.items():
        if not isinstance(agent_name, str) or not agent_name.strip() or not isinstance(info, dict):
            return None, f"{source} [agents.{agent_name}] 항목이 올바른 테이블이 아닙니다."
        if "family" in info:
            fam = info["family"]
            if not isinstance(fam, str) or not fam.strip():
                return None, f"{source} [agents.{agent_name}].family 가 비어 있지 않은 문자열이 아닙니다."
            families[agent_name] = fam
    return families, None


def check_violations(
    role_map: dict[str, str],
    pairs: list[tuple[str, str]],
    families: dict[str, str],
) -> list[tuple[str, str, str, str, str]]:
    violations: list[tuple[str, str, str, str, str]] = []
    for r1, r2 in pairs:
        if r1 in role_map and r2 in role_map:
            a1 = role_map[r1]
            a2 = role_map[r2]
            f1 = families.get(a1)
            f2 = families.get(a2)
            if f1 and f2 and f1 == f2:
                violations.append((r1, a1, r2, a2, f1))
    return violations


def print_advisory_warnings(
    preset_name: str,
    combo_name: str,
    role_map: dict[str, str],
    advisory_pairs: list[tuple[str, str]],
    families: dict[str, str],
) -> None:
    for r1, a1, r2, a2, fam in check_violations(role_map, advisory_pairs, families):
        print(f"WARN separation-advisory {preset_name} {combo_name} {r1}({a1}) {r2}({a2}) {fam}")


def build_combo_map(
    assign: dict[str, str],
    docs: dict[str, str],
    combo_override: dict[str, str],
) -> dict[str, str]:
    merged: dict[str, str] = {}
    for k, v in assign.items():
        merged[k] = v
    for k, v in docs.items():
        merged[k] = v
    for k, v in combo_override.items():
        merged[k] = v
    return merged


def main(argv: list[str] | None = None) -> int:
    textio.configure_stdio()
    parser = PresetArgumentParser(description="하네스 역할 프리셋 v2 검사 도구")
    parser.add_argument("preset", help="프리셋 이름 (예: claude-lead, agy-lead, codex-lead)")
    parser.add_argument("--combo", default=None, help="검사할 조합 이름 (기본: 전체, --unavailable 시 A)")
    parser.add_argument(
        "--unavailable",
        action="append",
        default=None,
        help="사용 불가 에이전트 목록 (쉼표 구분 또는 반복 지정 가능)",
    )
    parser.add_argument("--root", default=None, help="저장소 루트 경로")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[1]
    preset_name = args.preset
    if not isinstance(preset_name, str) or not preset_name.strip():
        return fail_input("프리셋 이름이 비어 있습니다.")

    preset_path = root / "templates" / "roles" / preset_name / "preset.toml"
    roles_path = root / "config" / "roles.toml"
    agents_path = root / "config" / "agents.toml"

    preset_doc, err = load_toml_file(preset_path, "preset.toml")
    if err or preset_doc is None:
        return fail_input(err or "preset.toml 로드 실패")

    roles_doc, err = load_toml_file(roles_path, "roles.toml")
    if err or roles_doc is None:
        return fail_input(err or "roles.toml 로드 실패")

    base_families: dict[str, str] = {}
    if agents_path.is_file():
        agents_doc, err = load_toml_file(agents_path, "agents.toml")
        if err or agents_doc is None:
            return fail_input(err or "agents.toml 로드 실패")
        fam_map, err = validate_agents_table(agents_doc.get("agents"), "agents.toml")
        if err or fam_map is None:
            return fail_input(err or "agents.toml [agents] 오류")
        base_families.update(fam_map)

    preset_agents_raw = preset_doc.get("agents")
    preset_families, err = validate_agents_table(preset_agents_raw, "preset.toml")
    if err or preset_families is None:
        return fail_input(err or "preset.toml [agents] 오류")
    preset_agent_names = set(preset_agents_raw.keys()) if isinstance(preset_agents_raw, dict) else set()

    families = dict(base_families)
    families.update(preset_families)

    # Validate [separation].pairs and optional [separation].advisory_pairs in roles.toml
    sep = roles_doc.get("separation")
    if not isinstance(sep, dict) or "pairs" not in sep or not isinstance(sep["pairs"], list):
        return fail_input("roles.toml [separation].pairs 가 리스트가 아닙니다.")
    pairs: list[tuple[str, str]] = []
    for item in sep["pairs"]:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not all(isinstance(x, str) and bool(x.strip()) for x in item)
        ):
            return fail_input(f"roles.toml [separation].pairs 항목 형식 오류: {item!r}")
        pairs.append((item[0], item[1]))
    hard_pair_sets = {frozenset(p) for p in pairs}
    advisory_pairs: list[tuple[str, str]] = []
    if "advisory_pairs" in sep:
        if not isinstance(sep["advisory_pairs"], list):
            return fail_input("roles.toml [separation].advisory_pairs 가 리스트가 아닙니다.")
        for item in sep["advisory_pairs"]:
            if (
                not isinstance(item, list)
                or len(item) != 2
                or not all(isinstance(x, str) and bool(x.strip()) for x in item)
            ):
                return fail_input(f"roles.toml [separation].advisory_pairs 항목 형식 오류: {item!r}")
            if frozenset(item) in hard_pair_sets:
                return fail_input(f"roles.toml [separation].advisory_pairs 의 쌍 {item!r} 이 pairs 에도 있습니다.")
            advisory_pairs.append((item[0], item[1]))

    # Validate [assign]
    assign = preset_doc.get("assign")
    err = validate_str_dict(assign, "[assign]", allow_empty=False)
    if err:
        return fail_input(err)
    assert isinstance(assign, dict)

    # Validate [docs]
    if "docs" in preset_doc:
        err = validate_str_dict(preset_doc["docs"], "[docs]", allow_empty=True)
        if err:
            return fail_input(err)
        docs = dict(preset_doc["docs"])
    else:
        docs = {}
    assert isinstance(docs, dict)

    # Validate [combos]
    combos_raw = preset_doc.get("combos", {})
    if not isinstance(combos_raw, dict):
        return fail_input("[combos] 섹션이 테이블이 아닙니다.")
    combos: dict[str, dict[str, str]] = {}
    for cname, ctable in combos_raw.items():
        if not isinstance(cname, str) or cname == "A" or not COMBO_NAME_RE.match(cname):
            return fail_input(f"유효하지 않은 조합 이름: {cname!r}")
        err = validate_str_dict(ctable, f"[combos.{cname}]", allow_empty=False)
        if err:
            return fail_input(err)
        combos[cname] = dict(ctable)

    # Validate [fallback]
    fb_raw = preset_doc.get("fallback", {})
    if not isinstance(fb_raw, dict):
        return fail_input("[fallback] 섹션이 테이블이 아닙니다.")
    fallback: dict[str, list[str]] = {}
    for role_k, fb_list in fb_raw.items():
        if not isinstance(role_k, str) or not role_k.strip():
            return fail_input(f"[fallback] 키 오류: {role_k!r}")
        if not isinstance(fb_list, list) or not all(isinstance(x, str) and bool(x.strip()) for x in fb_list):
            return fail_input(f"[fallback.{role_k}] 값은 비어 있지 않은 문자열 목록이어야 합니다.")
        fallback[role_k] = list(fb_list)

    # Validate --combo
    if args.combo is not None:
        if args.combo != "A" and args.combo not in combos:
            return fail_input(f"알 수 없는 조합 이름: {args.combo}")

    # Validate --unavailable
    unavailable_list: list[str] = []
    if args.unavailable is not None:
        for raw_entry in args.unavailable:
            if not raw_entry.strip():
                return fail_input("--unavailable 값이 비어 있습니다.")
            for tok in raw_entry.split(","):
                t = tok.strip()
                if not t:
                    return fail_input(f"--unavailable 에 빈 토큰이 포함되어 있습니다: {raw_entry!r}")
                if t not in preset_agent_names:
                    return fail_input(f"--unavailable 에 프리셋 [agents] 에 없는 에이전트가 있습니다: {t}")
                if t not in unavailable_list:
                    unavailable_list.append(t)

    # Case 1 & 2: no --unavailable
    if args.unavailable is None:
        target_combos = [args.combo] if args.combo is not None else ["A", *combos.keys()]
        any_fail = False
        for cname in target_combos:
            override = {} if cname == "A" else combos[cname]
            rmap = build_combo_map(assign, docs, override)
            print_advisory_warnings(preset_name, cname, rmap, advisory_pairs, families)
            viols = check_violations(rmap, pairs, families)
            if not viols:
                print(f"PASS {preset_name} {cname}")
            else:
                any_fail = True
                for r1, a1, r2, a2, fam in viols:
                    print(f"FAIL separation {preset_name} {cname} {r1}({a1}) {r2}({a2}) {fam}")
        return 1 if any_fail else 0

    # Case 3: --unavailable substitution
    target_combo = args.combo if args.combo is not None else "A"
    override = {} if target_combo == "A" else combos[target_combo]
    base_map = build_combo_map(assign, docs, override)
    role_keys = list(base_map.keys())
    unavail_set = set(unavailable_list)

    candidates: dict[str, list[str]] = {}
    empty_roles: list[str] = []
    for r in role_keys:
        orig = base_map[r]
        if orig not in unavail_set:
            candidates[r] = [orig]
        else:
            cands = [a for a in fallback.get(r, []) if a not in unavail_set]
            candidates[r] = cands
            if not cands:
                empty_roles.append(r)

    if empty_roles:
        for r in empty_roles:
            print(f"STOP no-fallback {r} {base_map[r]}")
        print(
            "힌트: [fallback] 후보가 없거나 모두 사용 불가입니다 (맥락 분리 기준에서는 별도 세션의 다른 계열을 [fallback]에 추가할 수 있습니다)",
            file=sys.stderr,
        )
        return 3

    for choice in itertools.product(*(candidates[r] for r in role_keys)):
        cand_map = dict(zip(role_keys, choice))
        if not check_violations(cand_map, pairs, families):
            for r in role_keys:
                if cand_map[r] != base_map[r]:
                    print(f"SUBSTITUTE {r} {base_map[r]} {cand_map[r]}")
            print_advisory_warnings(preset_name, target_combo, cand_map, advisory_pairs, families)
            print(f"PASS {preset_name} {target_combo} substituted")
            return 0

    # 2단계 (WO-H194): 단순 대체가 분리를 깨면 사용 가능한 모든 에이전트로 재배정을 찾는다.
    # 후보 순서(역할별): 원래 에이전트(사용 가능할 때) → [fallback] 순 → 나머지는 프리셋 [agents] 선언 순.
    # 선택: 바뀐 역할 수 최소 → 같으면 역할 순서(role_keys)대로 후보 순번 사전식 최소. 결정적이다.
    # 새로 끌어오는 후보는 계열이 알려진 에이전트만(계열 미상은 분리 검사를 우회한다). 원래 배정 · [fallback] 후보는 1단계와 같이 그대로 인정한다.
    extra_agents = [a for a in (preset_agents_raw or {}) if a not in unavail_set and a in families]
    ordered: dict[str, list[str]] = {}
    for r in role_keys:
        orig = base_map[r]
        seq: list[str] = []
        for a in [orig, *fallback.get(r, []), *extra_agents]:
            if a not in unavail_set and a not in seq:
                seq.append(a)
        ordered[r] = seq
    best: tuple[int, tuple[int, ...]] | None = None
    best_map: dict[str, str] | None = None
    if all(ordered[r] for r in role_keys):
        for idx in itertools.product(*(range(len(ordered[r])) for r in role_keys)):
            cand_map = {r: ordered[r][i] for r, i in zip(role_keys, idx)}
            if check_violations(cand_map, pairs, families):
                continue
            key = (sum(1 for r in role_keys if cand_map[r] != base_map[r]), idx)
            if best is None or key < best:
                best, best_map = key, cand_map
    if best_map is not None:
        for r in role_keys:
            if best_map[r] != base_map[r]:
                print(f"SUBSTITUTE {r} {base_map[r]} {best_map[r]}")
        print_advisory_warnings(preset_name, target_combo, best_map, advisory_pairs, families)
        print(f"PASS {preset_name} {target_combo} reassigned")
        return 0

    print(f"STOP separation {preset_name} {target_combo}")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
