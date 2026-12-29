"""테스트 의미 판정 도구 (Core, WO-H206).

언어 · 개별 실행 도구를 모른다. 도구별 테스트 수집 · 구문 추출은 어댑터가 맡는다.
표준 라이브러리만 사용한다.

하위 명령:
  python harness/test_meaning.py candidates --report <경로> [--drop T1,T2,...] [--json]
  python harness/test_meaning.py patch-check --patch <diff경로> [--root <경로>] [--test-glob <패턴>...] [--json]
  python harness/test_meaning.py admission --base <기준커밋> [--report <경로>] [--root <경로>] [--json]
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import math
import posixpath
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, Iterable, NamedTuple

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from adapter_loader import load_adapter  # noqa: E402
import textio  # noqa: E402
from traceability import (  # noqa: E402
    DEFAULT_DECISION_DEF,
    DEFAULT_DEFAULTS_DEF,
    DEFAULT_IDS,
    DEFAULT_REQUIREMENT_DEF,
    _split_table_row,
    strip_code_blocks,
    strip_html_comments,
)

DEFAULT_TEST_GLOBS = [
    "tests/**/test_*.py",
    "tests/**/*_test.py",
    "tests/test_*.py",
    "tests/*_test.py",
]
DEFAULT_INCIDENT_ID = r"INC-\d+"
DEFAULT_PI_DEF = (
    r"^\s*(?:(?:[-*+]|\d+\.)\s+\*{0,2}(INV-G\d+)\*{0,2}(?=\s|:|\.|$|[^\w-])"
    r"|#+\s*\*{0,2}(INV-G\d+)\*{0,2}(?=\s|:|\.|$|[^\w-])"
    r"|\|\s*\*{0,2}(INV-G\d+)\*{0,2}\s*\|)"
)
DEFAULT_INCIDENT_DEF = (
    r"^\s*(?:(?:[-*+]|\d+\.)\s+\*{0,2}(INC-\d+)\*{0,2}(?=\s|:|\.|$|[^\w-])"
    r"|#+\s*\*{0,2}(INC-\d+)\*{0,2}(?=\s|:|\.|$|[^\w-])"
    r"|\|\s*\*{0,2}(INC-\d+)\*{0,2}\s*\|)"
)

BASIS_ALIASES: dict[str, str] = {
    "mutant": "mutant",
    "새 변이": "mutant",
    "새 변이 검출": "mutant",
    "신규 변이": "mutant",
    "신규 변이 검출": "mutant",
    "변이": "mutant",
    "변이 검출": "mutant",
    "repro": "repro",
    "reproduction": "repro",
    "기존 실패 재현": "repro",
    "실패 재현": "repro",
    "사고 재현": "repro",
    "회귀 재현": "repro",
    "boundary": "boundary",
    "새 경계": "boundary",
    "경계": "boundary",
    "independent": "independent",
    "독립 검증": "independent",
    "계층 검증": "independent",
}

BASIS_MARKER_RE = re.compile(
    r"""(?:^|[|;\n])\s*(?:(?:#|\"\"\"|'''|\"|'|-|\*)\s*)*(?:입장\s*근거|admission(?:\s+basis)?|basis|근거)\s*[:：]\s*([^\n]+)""",
    re.IGNORECASE,
)
HUNK_HEADER_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")


class MeaningParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        print(f"오류: 인자 파싱 실패: {message}", file=sys.stderr)
        raise SystemExit(2)


def _norm_rel(path_str: str) -> str:
    s = path_str.strip().replace("\\", "/")
    if s.startswith("./"):
        s = s[2:]
    return posixpath.normpath(s) if s else ""


def _norm_nodeid_base(nid: str) -> str:
    """매개변수화 접미사([...])와 경로 구분자를 정규화한 기준 테스트 함수 nodeid 를 돌려준다."""
    s = nid.strip().replace("\\", "/")
    if not s:
        return ""
    file_part, sep, rest = s.partition("::")
    if sep:
        return f"{_norm_rel(file_part)}::{rest.split('[', 1)[0]}"
    return _norm_rel(file_part.split("[", 1)[0])


def _bad_rel_path(path_str: str) -> bool:
    raw = path_str.strip().replace("\\", "/")
    if not raw:
        return True
    if raw.startswith("/") or bool(re.match(r"^[A-Za-z]:", raw)):
        return True
    parts = [p for p in raw.split("/") if p]
    if not parts or any(p == ".." for p in parts):
        return True
    norm = posixpath.normpath(raw)
    return norm in ("", ".", "..") or norm.startswith("../")


def _matches_glob(rel_posix: str, pattern: str) -> bool:
    pat = pattern.replace("\\", "/")
    variants = {pat}
    while True:
        expanded = {v.replace("**/", "", 1) for v in variants if "**/" in v}
        if not expanded or expanded <= variants:
            break
        variants |= expanded
    for v in variants:
        if "**" not in v:
            p_parts = rel_posix.split("/")
            v_parts = v.split("/")
            if len(p_parts) == len(v_parts) and all(fnmatch.fnmatchcase(a, b) for a, b in zip(p_parts, v_parts)):
                return True
        elif fnmatch.fnmatchcase(rel_posix, v):
            return True
    return False


def _matches_any_glob(rel_posix: str, patterns: Iterable[str]) -> bool:
    return any(_matches_glob(rel_posix, pat) for pat in patterns)


def _valid_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_str_list(val: Any) -> bool:
    return isinstance(val, list) and all(isinstance(x, str) for x in val)


def validate_mutation_report(doc: Any, *, require_mutants: bool = True) -> str | None:
    """변이 보고서 JSON 스키마를 검증한다. 잘못된 타입(문자열 detected 등, r1 F05)은 거부한다."""
    if not isinstance(doc, dict):
        return "변이 보고서 최상위 구조가 객체가 아닙니다"
    raw_tests = doc.get("tests")
    if not isinstance(raw_tests, dict):
        return "변이 보고서의 tests 가 객체가 아닙니다"
    for t_key, tinfo in raw_tests.items():
        if not isinstance(t_key, str) or not isinstance(tinfo, dict):
            return f"변이 보고서 tests[{t_key!r}] 항목이 객체가 아닙니다"
        if "detected" in tinfo and not _is_str_list(tinfo["detected"]):
            return f"변이 보고서 tests[{t_key!r}].detected 는 문자열 배열이어야 합니다"
        if "solo" in tinfo and not _is_str_list(tinfo["solo"]):
            return f"변이 보고서 tests[{t_key!r}].solo 는 문자열 배열이어야 합니다"
        if "seconds" in tinfo and (not _valid_finite_number(tinfo["seconds"]) or float(tinfo["seconds"]) < 0):
            return f"변이 보고서 tests[{t_key!r}].seconds 는 0 이상의 유한 실수여야 합니다"
        if "runs" in tinfo and (not isinstance(tinfo["runs"], int) or isinstance(tinfo["runs"], bool) or tinfo["runs"] < 0):
            return f"변이 보고서 tests[{t_key!r}].runs 는 0 이상의 정수여야 합니다"

    if require_mutants or "mutants" in doc:
        raw_mutants = doc.get("mutants")
        if not isinstance(raw_mutants, dict):
            return "변이 보고서의 mutants 가 객체가 아닙니다"
        for m_key, minfo in raw_mutants.items():
            if not isinstance(m_key, str) or not isinstance(minfo, dict):
                return f"변이 보고서 mutants[{m_key!r}] 항목이 객체가 아닙니다"
            if "killed_by" in minfo and not _is_str_list(minfo["killed_by"]):
                return f"변이 보고서 mutants[{m_key!r}].killed_by 는 문자열 배열이어야 합니다"
            if "collection_error" in minfo and minfo["collection_error"] is not None and not _is_str_list(minfo["collection_error"]):
                return f"변이 보고서 mutants[{m_key!r}].collection_error 는 문자열 배열이어야 합니다"
            if "status" in minfo and not isinstance(minfo["status"], str):
                return f"변이 보고서 mutants[{m_key!r}].status 는 문자열이어야 합니다"

    if "excluded_mutants" in doc and doc["excluded_mutants"] is not None and not _is_str_list(doc["excluded_mutants"]):
        return "변이 보고서 excluded_mutants 는 문자열 배열이어야 합니다"
    if "mode" in doc and doc["mode"] is not None and doc["mode"] not in ("full", "admission_focus"):
        return f"변이 보고서 mode 값이 올바르지 않습니다: {doc['mode']!r}"
    if "focus_new_tests" in doc and doc["focus_new_tests"] is not None and not _is_str_list(doc["focus_new_tests"]):
        return "변이 보고서 focus_new_tests 는 문자열 배열이어야 합니다"
    if doc.get("mode") == "admission_focus" and not _is_str_list(doc.get("focus_new_tests")):
        return "입장 단축 모드(admission_focus) 변이 보고서에는 문자열 배열 focus_new_tests 가 필요합니다"
    return None


def _split_drop_items(raw_items: Iterable[str]) -> list[str]:
    """매개변수화 이름의 대괄호·소괄호·중괄호·따옴표 안 쉼표는 보존하고 바깥 쉼표로만 나눈다 (r1 F10)."""
    out: list[str] = []
    for raw in raw_items:
        if not raw:
            continue
        buf: list[str] = []
        depth = 0
        quote: str | None = None
        i = 0
        while i < len(raw):
            ch = raw[i]
            if quote is not None:
                buf.append(ch)
                if ch == "\\" and i + 1 < len(raw):
                    i += 1
                    buf.append(raw[i])
                elif ch == quote:
                    quote = None
                i += 1
                continue
            if ch in ('"', "'"):
                quote = ch
                buf.append(ch)
            elif ch in "[({":
                depth += 1
                buf.append(ch)
            elif ch in "])}":
                depth = max(0, depth - 1)
                buf.append(ch)
            elif ch == "," and depth == 0:
                tok = "".join(buf).strip()
                if tok and tok not in out:
                    out.append(tok)
                buf = []
            else:
                buf.append(ch)
            i += 1
        tok = "".join(buf).strip()
        if tok and tok not in out:
            out.append(tok)
    return out


def _max_safe_drop_subset(
    zero_solo: list[str],
    active_killers: dict[str, set[str]],
    test_seconds: dict[str, float],
) -> list[str]:
    """변이 손실 0개를 유지하면서 지울 수 있는 최대 크기(동률 시 최대 절감 시간 · 사전식) 후보 부분집합을 구한다 (r1 F09).

    모든 위험 변이 집합(검출자가 모두 zero_solo 안에 있는 변이)을 최소 개수의 유지 테스트로 덮는
    최소 타격 집합(minimum hitting set)의 여집합이다.
    """
    zero_set = set(zero_solo)
    risk_clauses: list[frozenset[str]] = []
    seen_clauses: set[frozenset[str]] = set()
    for ks in active_killers.values():
        if ks and ks.issubset(zero_set):
            fz = frozenset(ks)
            if fz not in seen_clauses:
                seen_clauses.add(fz)
                risk_clauses.append(fz)

    if not risk_clauses:
        return list(zero_solo)

    # 상위 집합 절 제거(부분집합 절만 덮으면 상위 집합도 자동으로 덮인다)
    risk_clauses.sort(key=len)
    reduced: list[frozenset[str]] = []
    for cl in risk_clauses:
        if not any(existing.issubset(cl) for existing in reduced):
            reduced.append(cl)

    def keep_rank(kept: set[str]) -> tuple[int, float, tuple[str, ...]]:
        # 유지 수 최소 → 유지 시간 최소(= 절감 시간 최대) → 유지 목록 역순(= 제거 목록 사전식 최소)
        dropped = tuple(t for t in zero_solo if t not in kept)
        kept_sec = round(sum(test_seconds.get(t, 0.0) for t in kept), 6)
        # len(kept) 최소 == -len(dropped) 최소
        return (len(kept), kept_sec, dropped)

    # 1단계: 탐욕(가장 많은 미해결 위험 변이를 덮는 테스트를 유지)으로 상한 확보
    uncovered = list(reduced)
    greedy_keep: set[str] = set()
    while uncovered:
        counts: dict[str, int] = {}
        for cl in uncovered:
            for t in cl:
                counts[t] = counts.get(t, 0) + 1
        pick = min(
            counts.keys(),
            key=lambda t: (-counts[t], test_seconds.get(t, 0.0), t),
        )
        greedy_keep.add(pick)
        uncovered = [cl for cl in uncovered if pick not in cl]

    best_keep = set(greedy_keep)
    best_score = keep_rank(best_keep)
    nodes = 0
    node_cap = 40000

    def search(rem_clauses: list[frozenset[str]], cur_keep: set[str]) -> None:
        nonlocal best_keep, best_score, nodes
        nodes += 1
        if nodes > node_cap:
            return
        if not rem_clauses:
            sc = keep_rank(cur_keep)
            if sc < best_score:
                best_score = sc
                best_keep = set(cur_keep)
            return
        # 이미 최선 크기 이상이면 가지치기(동일 크기에서 더 나은 시간/사전식은 len(cur_keep) + 1 > best_len 일 때만 차단)
        if len(cur_keep) >= best_score[0]:
            if len(cur_keep) > best_score[0]:
                return
            # 같은 크기면 최소 1개는 더 넣어야 하므로 best 보다 작아질 수 없다
            return

        # 가장 작은 절을 먼저 분기해 분기 계수를 최소화한다
        smallest = min(rem_clauses, key=len)
        ordered_choices = sorted(
            smallest,
            key=lambda t: (-sum(1 for cl in rem_clauses if t in cl), test_seconds.get(t, 0.0), t),
        )
        for choice in ordered_choices:
            cur_keep.add(choice)
            nxt = [cl for cl in rem_clauses if choice not in cl]
            search(nxt, cur_keep)
            cur_keep.remove(choice)
            if nodes > node_cap:
                return

    search(reduced, set())
    return [t for t in zero_solo if t not in best_keep]


def analyze_candidates_data(
    doc: dict,
    drop_tests: list[str] | None = None,
) -> tuple[dict, str | None]:
    schema_err = validate_mutation_report(doc, require_mutants=True)
    if schema_err:
        return {}, schema_err
    if doc.get("mode") == "admission_focus":
        return (
            {},
            "입장 단축 모드(admission_focus)로 생성된 보고서에서는 단독 0 후보·제거 손실을 계산할 수 없습니다 "
            "— --per-test-mutation 옵션으로 전체 측정 후 실행하세요",
        )

    raw_tests = doc["tests"]
    raw_mutants = doc["mutants"]
    excluded_set = {str(m) for m in (doc.get("excluded_mutants") or [])}

    all_test_names: set[str] = set(raw_tests.keys())
    active_killers: dict[str, set[str]] = {}
    survived_mutants: set[str] = set()

    for mid, minfo in raw_mutants.items():
        if mid in excluded_set:
            continue
        status = str(minfo.get("status", ""))
        klist = list(minfo.get("killed_by") or [])
        for t in klist:
            all_test_names.add(t)
        if status == "detected" or klist:
            active_killers.setdefault(mid, set()).update(klist)
        elif status == "survived":
            survived_mutants.add(mid)

    test_seconds: dict[str, float] = {}
    test_runs: dict[str, int] = {}
    for t, tinfo in raw_tests.items():
        test_seconds[t] = float(tinfo.get("seconds", 0.0))
        test_runs[t] = int(tinfo.get("runs", 0))
        for mid in (tinfo.get("detected") or []):
            if mid in excluded_set:
                continue
            if mid in raw_mutants:
                st = str(raw_mutants[mid].get("status", "detected"))
                if st not in ("detected", ""):
                    continue
            active_killers.setdefault(mid, set()).add(t)

    sorted_tests = sorted(all_test_names)
    if drop_tests:
        unknown = [t for t in drop_tests if t not in all_test_names]
        if unknown:
            return {}, f"보고서에 없는 테스트입니다: {', '.join(unknown)}"

    detected_by_test: dict[str, list[str]] = {t: [] for t in sorted_tests}
    for mid in sorted(active_killers.keys()):
        for t in sorted(active_killers[mid]):
            detected_by_test[t].append(mid)

    solo_by_test: dict[str, list[str]] = {}
    for t in sorted_tests:
        solo_by_test[t] = [mid for mid in detected_by_test[t] if len(active_killers.get(mid, ())) == 1]

    zero_solo = [t for t in sorted_tests if not solo_by_test[t]]
    zero_solo_set = set(zero_solo)

    candidates_out: list[dict] = []
    for t in zero_solo:
        det = detected_by_test[t]
        shared = {
            mid: sorted(o for o in active_killers.get(mid, set()) if o != t)
            for mid in det
        }
        at_risk = sorted(
            mid for mid in det if active_killers.get(mid) and active_killers[mid].issubset(zero_solo_set)
        )
        candidates_out.append(
            {
                "test": t,
                "kind": "unlinked" if not det else "shared",
                "detected_count": len(det),
                "detected": det,
                "single_loss": [],
                "shared_mutants": shared,
                "at_risk_if_all_candidates_dropped": at_risk,
                "seconds": round(test_seconds.get(t, 0.0), 6),
                "runs": test_runs.get(t, 0),
            }
        )

    drop_all_lost = sorted(
        mid for mid, ks in active_killers.items() if ks and ks.issubset(zero_solo_set)
    )

    seq_rem = {mid: set(ks) for mid, ks in active_killers.items() if ks}
    stepwise: list[dict] = []
    for t in zero_solo:
        det = detected_by_test[t]
        newly_lost = sorted(mid for mid in det if seq_rem.get(mid) == {t})
        for mid in det:
            if mid in seq_rem:
                seq_rem[mid].discard(t)
        stepwise.append({"test": t, "newly_lost": newly_lost})

    safe_drop_subset = _max_safe_drop_subset(zero_solo, active_killers, test_seconds)

    drop_list = [t for t in (drop_tests or []) if t]
    drop_set = set(drop_list)
    dropped_lost = sorted(
        mid for mid, ks in active_killers.items() if ks and ks.issubset(drop_set)
    )
    saved_seconds = round(sum(test_seconds.get(t, 0.0) for t in drop_set), 6)

    result = {
        "total_tests": len(sorted_tests),
        "detected_mutants": len(active_killers),
        "survived_mutants": len(survived_mutants),
        "excluded_mutants": sorted(excluded_set),
        "zero_solo_candidates": zero_solo,
        "candidates": candidates_out,
        "drop_all_candidates_lost": drop_all_lost,
        "safe_drop_subset": safe_drop_subset,
        "stepwise": stepwise,
        "drop": drop_list,
        "dropped_lost": dropped_lost,
        "saved_seconds": saved_seconds,
    }
    return result, None


def build_report(
    raw: dict,
    *,
    slice_id: str = "",
    excluded: Iterable[str] = (),
) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("어댑터 결과 최상위 구조가 객체가 아닙니다")
    excluded_set = {str(x) for x in excluded if isinstance(x, str) and x}
    raw_mode = raw.get("mode")
    mode = "full" if raw_mode is None else raw_mode
    base_doc: dict[str, Any] = {
        "mode": mode,
        "tests": raw.get("tests"),
        "mutants": raw.get("mutants"),
        "excluded_mutants": sorted(excluded_set),
    }
    if "focus_new_tests" in raw or mode == "admission_focus":
        base_doc["focus_new_tests"] = raw.get("focus_new_tests")
    schema_err = validate_mutation_report(base_doc, require_mutants=True)
    if schema_err:
        raise ValueError(schema_err)

    analysis: dict[str, Any] | None = None
    focus_clean: list[str] = []
    focus_canon_set: set[str] = set()
    if mode == "admission_focus":
        focus_canon_set = {
            _norm_nodeid_base(x) for x in (raw.get("focus_new_tests") or []) if isinstance(x, str) and x.strip()
        }
        focus_clean = sorted(focus_canon_set)
    else:
        analysis, err = analyze_candidates_data(base_doc)
        if err:
            raise ValueError(err)

    raw_tests = raw["tests"]
    raw_mutants = raw["mutants"]

    mutants_clean: dict[str, dict] = {}
    all_test_names: set[str] = set(raw_tests.keys())

    for mid, minfo in sorted(raw_mutants.items(), key=lambda kv: kv[0]):
        if mid in excluded_set:
            continue
        st = str(minfo.get("status", ""))
        killers = sorted(set(minfo.get("killed_by") or []))
        for t in killers:
            all_test_names.add(t)
        entry_m: dict[str, Any] = {"status": st, "killed_by": killers}
        raw_cerr = minfo.get("collection_error")
        if raw_cerr:
            entry_m["collection_error"] = sorted(set(raw_cerr))
        mutants_clean[mid] = entry_m

    for t, tinfo in raw_tests.items():
        for mid in (tinfo.get("detected") or []):
            if mid in excluded_set:
                continue
            entry = mutants_clean.setdefault(mid, {"status": "detected", "killed_by": []})
            if entry["status"] in ("detected", "") and t not in entry["killed_by"]:
                entry["killed_by"] = sorted({*entry["killed_by"], t})

    tests_clean: dict[str, dict] = {}
    for t in sorted(all_test_names):
        tinfo = raw_tests.get(t, {})
        det = sorted(
            mid
            for mid, mdata in mutants_clean.items()
            if mdata.get("status") == "detected" and t in mdata.get("killed_by", [])
        )
        if mode == "admission_focus" and _norm_nodeid_base(t) not in focus_canon_set:
            solo: list[str] = []
        else:
            solo = [mid for mid in det if mutants_clean[mid]["killed_by"] == [t]]
        tests_clean[t] = {
            "detected": det,
            "solo": solo,
            "seconds": round(float(tinfo.get("seconds", 0.0)), 6),
            "runs": int(tinfo.get("runs", 0)),
        }

    out_rep: dict[str, Any] = {
        "schema": 1,
        "mode": mode,
        "slice": slice_id or None,
        "tests": tests_clean,
        "mutants": mutants_clean,
        "excluded_mutants": sorted(excluded_set),
    }
    if mode == "admission_focus":
        out_rep["focus_new_tests"] = focus_clean
        out_rep["zero_solo_candidates"] = []
        out_rep["removal_loss"] = None
    else:
        assert analysis is not None
        out_rep["zero_solo_candidates"] = analysis["zero_solo_candidates"]
        out_rep["removal_loss"] = {
            "drop_all_candidates_lost": analysis["drop_all_candidates_lost"],
            "safe_drop_subset": analysis["safe_drop_subset"],
            "stepwise": analysis["stepwise"],
        }
    return out_rep


def _unquote_diff_token(raw: str) -> str:
    s = raw.strip()
    if "\t" in s and not s.startswith('"'):
        s = s.split("\t", 1)[0].strip()
    if len(s) >= 2 and s.startswith('"') and s.endswith('"'):
        inner = s[1:-1]
        out_bytes = bytearray()
        i = 0
        while i < len(inner):
            ch = inner[i]
            if ch == "\\" and i + 1 < len(inner):
                nxt = inner[i + 1]
                if nxt in "01234567" and i + 3 < len(inner) and all(c in "01234567" for c in inner[i + 1 : i + 4]):
                    out_bytes.append(int(inner[i + 1 : i + 4], 8))
                    i += 4
                    continue
                esc_map = {"n": ord("\n"), "t": ord("\t"), "r": ord("\r"), "\\": ord("\\"), '"': ord('"')}
                if nxt in esc_map:
                    out_bytes.append(esc_map[nxt])
                    i += 2
                    continue
            out_bytes.extend(ch.encode("utf-8"))
            i += 1
        s = out_bytes.decode("utf-8", errors="replace")
    return s


def _strip_diff_prefix(raw_path: str, side: str) -> str:
    s = _unquote_diff_token(raw_path)
    if s == "/dev/null":
        return ""
    # 표준 unified diff(a/ 접두 없음)에서 실제 'a/...' 폴더와 구분하기 위해 git 형식일 때만 뗀다
    if side == "a" and s.startswith("a/"):
        return s[2:]
    if side == "b" and s.startswith("b/"):
        return s[2:]
    return s


def _parse_diff_git_header(rest: str) -> list[str]:
    s = rest.strip()
    if not s:
        return []
    if s.startswith('"'):
        i = 1
        while i < len(s):
            if s[i] == "\\":
                i += 2
                continue
            if s[i] == '"':
                first = s[: i + 1]
                second = s[i + 1 :].strip()
                p1 = _strip_diff_prefix(first, "a")
                p2 = _strip_diff_prefix(second, "b")
                return [p for p in (p1, p2) if p]
            i += 1
    m = re.match(r"^a/(.+?)\s+b/(.+)$", s)
    if m:
        return [m.group(1), m.group(2)]
    parts = s.split()
    if len(parts) == 2:
        return [p for p in (_strip_diff_prefix(parts[0], "a"), _strip_diff_prefix(parts[1], "b")) if p]
    return []


def _load_gate_traceability_cfg(root: Path) -> dict:
    gates_path = root / "config" / "gates.toml"
    if not gates_path.is_file():
        return {}
    try:
        doc = tomllib.loads(gates_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    for g in doc.get("gate", []) if isinstance(doc.get("gate"), list) else []:
        if isinstance(g, dict) and g.get("kind") == "traceability":
            return g
    return {}


def _resolve_test_globs(root: Path, custom_globs: list[str] | None = None) -> list[str]:
    if custom_globs:
        return list(custom_globs)
    gt = _load_gate_traceability_cfg(root)
    mods = gt.get("modules")
    if isinstance(mods, list) and mods and all(isinstance(x, str) and x.strip() for x in mods):
        return list(mods)
    return list(DEFAULT_TEST_GLOBS)


def _load_repo_adapter(root: Path):
    gates_path = root / "config" / "gates.toml"
    adapter_name: str | None = None
    if gates_path.is_file():
        try:
            doc = tomllib.loads(gates_path.read_text(encoding="utf-8"))
            raw_name = doc.get("harness", {}).get("adapter") if isinstance(doc.get("harness"), dict) else None
            if isinstance(raw_name, str) and raw_name.strip():
                adapter_name = raw_name.strip()
        except Exception:
            adapter_name = None
    return load_adapter(adapter_name)


def _fallback_hunk_modifies_existing(
    hunk_ops: list[tuple[str, str]],
    extract_defs,
) -> bool:
    minus_lines = [txt for op, txt in hunk_ops if op == "-"]
    if minus_lines:
        return True
    plus_lines = [txt for op, txt in hunk_ops if op == "+"]
    if not plus_lines:
        return False
    plus_defs = extract_defs(plus_lines) if callable(extract_defs) else []
    return not bool(plus_defs)


def check_patch_proposal(
    patch_text: str,
    root: Path,
    test_globs: list[str] | None = None,
) -> tuple[int, dict, str]:
    allowed_globs = _resolve_test_globs(root, test_globs)
    adapter = _load_repo_adapter(root)
    extract_defs = getattr(adapter, "extract_diff_test_defs", None)
    hunk_mod_fn = getattr(adapter, "hunk_modifies_existing", None)

    has_header = False
    binary_seen = False
    touched_raw: list[str] = []
    file_plus: dict[str, list[str]] = {}
    file_minus: dict[str, list[str]] = {}
    cur_file = ""
    in_hunk = False
    old_rem = 0
    new_rem = 0
    hunk_count = 0
    hunk_ops: list[tuple[str, str]] = []
    modified_hunks = 0

    def flush_hunk() -> None:
        nonlocal modified_hunks, hunk_ops
        if not hunk_ops:
            return
        if callable(hunk_mod_fn):
            if hunk_mod_fn(hunk_ops):
                modified_hunks += 1
        elif _fallback_hunk_modifies_existing(hunk_ops, extract_defs):
            modified_hunks += 1
        hunk_ops = []

    lines = patch_text.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        nxt_line = lines[idx + 1] if idx + 1 < len(lines) else ""

        if line.startswith("GIT binary patch") or (line.startswith("Binary files ") and line.endswith(" differ")):
            flush_hunk()
            in_hunk = False
            has_header = True
            binary_seen = True
            idx += 1
            continue

        if line.startswith("diff --git "):
            flush_hunk()
            in_hunk = False
            has_header = True
            paths = _parse_diff_git_header(line[len("diff --git ") :])
            for p in paths:
                touched_raw.append(p)
            if paths:
                cur_file = paths[-1]
            idx += 1
            continue

        # hunk 밖이거나, 다음 줄이 '+++ ' 인 표준 unified diff 파일 헤더 쌍('--- old' + '+++ new', r1 F03)
        is_file_pair = line.startswith("--- ") and nxt_line.startswith("+++ ")
        if is_file_pair and (not in_hunk or old_rem <= 0 or not line.startswith("--- -")):
            flush_hunk()
            in_hunk = False
            has_header = True
            p_old = _strip_diff_prefix(line[4:], "a")
            p_new = _strip_diff_prefix(nxt_line[4:], "b")
            if p_old:
                touched_raw.append(p_old)
            if p_new:
                touched_raw.append(p_new)
            cur_file = p_new or p_old
            idx += 2
            continue

        if not in_hunk and line.startswith(("rename from ", "copy from ")):
            has_header = True
            prefix = "rename from " if line.startswith("rename from ") else "copy from "
            p = _unquote_diff_token(line[len(prefix) :])
            if p:
                touched_raw.append(p)
            idx += 1
            continue

        if not in_hunk and line.startswith(("rename to ", "copy to ")):
            has_header = True
            prefix = "rename to " if line.startswith("rename to ") else "copy to "
            p = _unquote_diff_token(line[len(prefix) :])
            if p:
                touched_raw.append(p)
                cur_file = p
            idx += 1
            continue

        if not in_hunk and line.startswith("--- "):
            has_header = True
            p = _strip_diff_prefix(line[4:], "a")
            if p:
                touched_raw.append(p)
                cur_file = p
            idx += 1
            continue

        if not in_hunk and line.startswith("+++ "):
            has_header = True
            p = _strip_diff_prefix(line[4:], "b")
            if p:
                touched_raw.append(p)
                cur_file = p
            idx += 1
            continue

        m_hunk = HUNK_HEADER_RE.match(line)
        if m_hunk:
            flush_hunk()
            has_header = True
            old_rem = int(m_hunk.group(2)) if m_hunk.group(2) is not None else 1
            new_rem = int(m_hunk.group(4)) if m_hunk.group(4) is not None else 1
            in_hunk = (old_rem > 0 or new_rem > 0)
            hunk_count += 1
            idx += 1
            continue

        if in_hunk:
            if line.startswith("\\"):
                # '\ No newline at end of file'
                idx += 1
                continue
            if line.startswith("+"):
                content = line[1:]
                hunk_ops.append(("+", content))
                file_plus.setdefault(cur_file, []).append(content)
                new_rem -= 1
            elif line.startswith("-"):
                content = line[1:]
                hunk_ops.append(("-", content))
                file_minus.setdefault(cur_file, []).append(content)
                old_rem -= 1
            elif line.startswith(" ") or line == "":
                content = line[1:] if line.startswith(" ") else ""
                hunk_ops.append((" ", content))
                old_rem -= 1
                new_rem -= 1
            if old_rem <= 0 and new_rem <= 0:
                flush_hunk()
                in_hunk = False

        idx += 1

    flush_hunk()

    if not has_header or (not touched_raw and not binary_seen):
        err_msg = "오류: 유효한 unified diff 헤더가 없습니다"
        return 2, {"error": err_msg}, err_msg

    violations: list[dict] = []
    if binary_seen:
        violations.append({"kind": "binary_patch", "detail": "바이너리 패치는 테스트 제안으로 허용되지 않습니다"})

    seen_paths: list[str] = []
    non_test_paths: list[str] = []
    invalid_paths: list[str] = []

    for raw_p in touched_raw:
        if _bad_rel_path(raw_p):
            if raw_p not in invalid_paths:
                invalid_paths.append(raw_p)
                violations.append({"kind": "invalid_path", "path": raw_p, "detail": f"허용되지 않는 경로 형식: {raw_p}"})
            continue
        norm_p = _norm_rel(raw_p)
        if norm_p not in seen_paths:
            seen_paths.append(norm_p)
        candidate = root / norm_p
        try:
            resolved_root = root.resolve()
            cur_check = root
            escaped = False
            for part in norm_p.split("/"):
                cur_check = cur_check / part
                if cur_check.is_symlink():
                    escaped = True
                    break
            if escaped or not candidate.resolve().is_relative_to(resolved_root):
                if norm_p not in invalid_paths:
                    invalid_paths.append(norm_p)
                    violations.append({"kind": "invalid_path", "path": norm_p, "detail": f"저장소 밖 또는 링크 경로: {norm_p}"})
                continue
        except OSError:
            pass
        if not _matches_any_glob(norm_p, allowed_globs):
            if norm_p not in non_test_paths:
                non_test_paths.append(norm_p)
                violations.append(
                    {
                        "kind": "non_test_paths",
                        "path": norm_p,
                        "detail": f"테스트 경로 밖의 파일은 검토자 패치 제안에 넣을 수 없습니다: {norm_p}",
                    }
                )

    added_tests: list[str] = []
    if callable(extract_defs):
        for fp, plines in file_plus.items():
            p_defs = extract_defs(plines)
            m_defs = set(extract_defs(file_minus.get(fp, [])))
            for fn_name in p_defs:
                if fn_name not in m_defs and fn_name not in added_tests:
                    added_tests.append(fn_name)

    if added_tests and modified_hunks > 0:
        strategy = "mixed"
    elif added_tests:
        strategy = "add_only"
    elif modified_hunks > 0:
        strategy = "modify_only"
    else:
        strategy = "noop"

    prefer_note = (
        "새 테스트 함수를 더하기 전에 기존 테스트 수정이나 입력 표 확장으로 실패를 잡을 수 있는지 작성자가 먼저 판정합니다."
        if added_tests
        else ""
    )

    ok = len(violations) == 0
    doc = {
        "ok": ok,
        "mode": "proposal_only",
        "applied": False,
        "files": seen_paths,
        "hunks": hunk_count,
        "modified_hunks": modified_hunks,
        "added_tests": added_tests,
        "strategy": strategy,
        "prefer_existing_note": prefer_note,
        "violations": violations,
    }
    if ok:
        summary = f"패치 제안 검사 통과 (제안 전용 · 미적용, 파일 {len(seen_paths)}개, 전략 {strategy}, 새 테스트 {len(added_tests)}개)"
        if prefer_note:
            summary += f"\n안내: {prefer_note}"
    else:
        summary = "패치 제안 거부:\n" + "\n".join(f"  - [{v['kind']}] {v['detail']}" for v in violations)
    return (0 if ok else 1), doc, summary


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _changed_files_and_renames(root: Path, base_sha: str) -> tuple[list[str], dict[str, str]]:
    """변경된 파일 전체(--no-renames + 스테이지 + 미추적)와 이름 바꿈 원본 매핑(new_rel -> old_rel, r1 F07)을 구한다."""
    changed: set[str] = set()
    rename_origin: dict[str, str] = {}

    for extra in ((), ("--cached",)):
        r = _run_git(root, "-c", "core.quotepath=false", "diff", *extra, "--no-renames", "--name-only", "-z", base_sha)
        if r.returncode == 0:
            for item in r.stdout.split("\0"):
                if item:
                    changed.add(_norm_rel(item))

        rm = _run_git(root, "-c", "core.quotepath=false", "diff", *extra, "-M", "--name-status", "-z", base_sha)
        if rm.returncode == 0:
            toks = rm.stdout.split("\0")
            ti = 0
            while ti < len(toks):
                st = toks[ti]
                if not st:
                    ti += 1
                    continue
                if st.startswith(("R", "C")) and ti + 2 < len(toks):
                    old_p = _norm_rel(toks[ti + 1])
                    new_p = _norm_rel(toks[ti + 2])
                    if old_p and new_p and st.startswith("R"):
                        rename_origin.setdefault(new_p, old_p)
                    ti += 3
                else:
                    ti += 2

    r_u = _run_git(root, "-c", "core.quotepath=false", "ls-files", "--others", "--exclude-standard", "-z")
    if r_u.returncode == 0:
        for item in r_u.stdout.split("\0"):
            if item:
                changed.add(_norm_rel(item))

    return sorted(changed), rename_origin


def _collect_defined_ids(
    root: Path,
    globs_list: list[str],
    def_pattern: str,
) -> tuple[bool, set[str]]:
    files: set[Path] = set()
    for pat in globs_list:
        files |= {p for p in root.glob(pat) if p.is_file()}
    if not files:
        return False, set()
    defined: set[str] = set()
    rx = re.compile(def_pattern)
    for f in sorted(files):
        raw = f.read_text(encoding="utf-8", errors="replace")
        cleaned, _ = strip_code_blocks(strip_html_comments(raw))
        for line in cleaned.splitlines():
            m = rx.search(line)
            if m:
                tok = next((g for g in m.groups() if g), None)
                if tok:
                    defined.add(tok.strip("* "))
    return True, defined


def _collect_spec_boundary_tables(root: Path, globs_list: list[str]) -> list[str]:
    """명세 파일(spec.md 등)에서 실제 데이터 행이 있는 Boundary tables(경계 표) 존재 여부를 확인한다 (2-A 추가 1)."""
    files: set[Path] = set()
    for pat in globs_list:
        files |= {p for p in root.glob(pat) if p.is_file()}
    heading_re = re.compile(r"^#+\s*(?:Boundary\s+tables|경계)", re.IGNORECASE)
    found_anchors: list[str] = []

    def _is_delim_row(cells: list[str], raw_line: str) -> bool:
        return "|" in raw_line and len(cells) > 0 and all(bool(re.fullmatch(r":?-+:?", c)) for c in cells)

    for f in sorted(files):
        rel = f.relative_to(root).as_posix()
        cleaned, _ = strip_code_blocks(strip_html_comments(f.read_text(encoding="utf-8", errors="replace")))
        in_section = False
        section_level = 0
        table_lines: list[str] = []
        has_valid_rows = False

        def _check_table(rows: list[str]) -> bool:
            i = 0
            while i < len(rows):
                d_idx = -1
                for j in range(i + 1, len(rows)):
                    cells = _split_table_row(rows[j])
                    if _is_delim_row(cells, rows[j]):
                        d_idx = j
                        break
                if d_idx == -1:
                    break
                header_cols = len(_split_table_row(rows[d_idx - 1]))
                r_idx = d_idx + 1
                data_rows = 0
                while r_idx < len(rows):
                    if "|" not in rows[r_idx]:
                        break
                    if r_idx + 1 < len(rows) and _is_delim_row(_split_table_row(rows[r_idx + 1]), rows[r_idx + 1]):
                        break
                    cells = _split_table_row(rows[r_idx])
                    r_idx += 1
                    if len(cells) == header_cols and any(c for c in cells) and "[결정 대기]" not in cells[-1]:
                        data_rows += 1
                if data_rows > 0:
                    return True
                i = r_idx
            return False

        for line in cleaned.splitlines():
            h = re.match(r"^(#+)\s", line)
            if h:
                if table_lines and _check_table(table_lines):
                    has_valid_rows = True
                table_lines = []
                if heading_re.match(line):
                    in_section = True
                    section_level = len(h.group(1))
                elif in_section and len(h.group(1)) <= section_level:
                    in_section = False
                continue
            if not in_section:
                continue
            stripped = line.strip()
            if stripped:
                table_lines.append(stripped)
            elif table_lines:
                if _check_table(table_lines):
                    has_valid_rows = True
                table_lines = []
        if table_lines and _check_table(table_lines):
            has_valid_rows = True
        if has_valid_rows:
            found_anchors.append(f"{rel}#boundary-tables")
    return found_anchors


def _git_tree_blobs(root: Path, rev: str) -> tuple[dict[str, str] | None, str | None]:
    """지정 리비전의 트리 blob 경로 → oid 매핑을 ls-tree 1회 호출로 구한다."""
    r = _run_git(root, "-c", "core.quotepath=false", "ls-tree", "-r", "-z", rev)
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip() or f"exit {r.returncode}"
        return None, err
    blobs: dict[str, str] = {}
    for entry in r.stdout.split("\0"):
        if not entry or "\t" not in entry:
            continue
        meta, raw_path = entry.split("\t", 1)
        parts = meta.split()
        if len(parts) < 3 or parts[1] != "blob":
            continue
        rel = _norm_rel(raw_path)
        if rel:
            blobs[rel] = parts[2]
    return blobs, None


def resolve_admission_base(
    root: Path,
    *,
    explicit_opt: str = "",
    slice_id: str = "",
    sl: dict | None = None,
    slices_dict: dict | None = None,
    gates_doc: dict | None = None,
    lock_commit: str = "",
    test_scope: Iterable[str] | None = None,
) -> tuple[str | None, str, str | None]:
    """잠금 전 기준 커밋 해석 (1-A 추가): 명시 옵션 우선 → 선행 슬라이스 closed 태그 → 잠금 커밋 부모."""
    sl_obj = sl if isinstance(sl, dict) else {}
    sl_opt = str(sl_obj.get("admission_base") or "").strip() if isinstance(sl_obj.get("admission_base"), str) else ""
    chosen_explicit = (explicit_opt or "").strip() or sl_opt
    if chosen_explicit:
        if chosen_explicit.startswith("-"):
            return None, "explicit", f"입장 검사 기준 커밋 인자가 올바르지 않습니다: {chosen_explicit!r}"
        r_exp = _run_git(root, "rev-parse", "-q", "--verify", f"{chosen_explicit}^{{commit}}")
        if r_exp.returncode != 0 or not r_exp.stdout.strip():
            return None, "explicit", f"명시된 입장 검사 기준 커밋을 찾을 수 없습니다: {chosen_explicit}"
        return r_exp.stdout.strip(), f"explicit:{chosen_explicit}", None

    depends = sl_obj.get("depends") if isinstance(sl_obj.get("depends"), list) else []
    h_cfg = gates_doc.get("harness", {}) if isinstance(gates_doc, dict) and isinstance(gates_doc.get("harness"), dict) else {}
    closed_pattern = str(h_cfg.get("closed_tag") or "{compact}-closed")
    all_slices = slices_dict if isinstance(slices_dict, dict) else {}

    resolved_deps: list[tuple[str, str]] = []
    seen_shas: set[str] = set()
    for dep in depends:
        if not isinstance(dep, str) or not dep.strip():
            continue
        dep_id = dep.strip()
        dep_cfg = all_slices.get(dep_id) if isinstance(all_slices.get(dep_id), dict) else {}
        dep_wo = str(dep_cfg.get("wo") or dep_id)
        cand_tags: list[str] = []
        for raw_w in (dep_wo, dep_id):
            comp = raw_w.lower().replace("-", "")
            try:
                tname = closed_pattern.format(compact=comp, wo=raw_w)
            except Exception:
                tname = f"{comp}-closed"
            if tname not in cand_tags:
                cand_tags.append(tname)
        for tname in cand_tags:
            r_tag = _run_git(root, "rev-parse", "-q", "--verify", f"refs/tags/{tname}^{{commit}}")
            if r_tag.returncode == 0 and r_tag.stdout.strip():
                sha = r_tag.stdout.strip()
                if sha not in seen_shas:
                    seen_shas.add(sha)
                    resolved_deps.append((sha, tname))
                break

    if len(resolved_deps) == 1:
        sha, tname = resolved_deps[0]
        return sha, f"dep_closed_tag:{tname}", None
    if len(resolved_deps) > 1:
        for cand_sha, cand_tag in resolved_deps:
            if all(
                other_sha == cand_sha
                or _run_git(root, "merge-base", "--is-ancestor", other_sha, cand_sha).returncode == 0
                for other_sha, _ in resolved_deps
            ):
                return cand_sha, f"dep_closed_tag:{cand_tag}", None
        tags_joined = ", ".join(t for _, t in resolved_deps)
        anchor_ref = (lock_commit or "").strip() or "HEAD"
        if anchor_ref.startswith("-"):
            return (
                None,
                "dep_closed_tag",
                f"선행 슬라이스 closed 태그({tags_joined}) 수렴 기준 커밋 인자가 올바르지 않습니다: {anchor_ref!r} — --admission-base 를 명시하세요",
            )
        r_anc = _run_git(root, "rev-parse", "-q", "--verify", f"{anchor_ref}^{{commit}}")
        if r_anc.returncode != 0 or not r_anc.stdout.strip():
            return (
                None,
                "dep_closed_tag",
                f"선행 슬라이스 closed 태그({tags_joined})의 수렴 기준 커밋({anchor_ref})을 찾을 수 없습니다 — --admission-base 를 명시하세요",
            )
        anchor_sha = r_anc.stdout.strip()
        missing_tags = [
            dep_tag
            for dep_sha, dep_tag in resolved_deps
            if dep_sha != anchor_sha
            and _run_git(root, "merge-base", "--is-ancestor", dep_sha, anchor_sha).returncode != 0
        ]
        if missing_tags:
            return (
                None,
                "dep_closed_tag",
                f"선행 슬라이스 closed 태그({', '.join(missing_tags)})가 기준 커밋({anchor_sha[:10]})의 조상이 아닙니다 — --admission-base 를 명시하세요",
            )

        common: set[str] | None = None
        for dep_sha, _ in resolved_deps:
            r_rl = _run_git(root, "rev-list", "--ancestry-path", f"{dep_sha}..{anchor_sha}")
            if r_rl.returncode != 0:
                return (
                    None,
                    "dep_closed_tag",
                    f"선행 슬라이스 closed 태그({tags_joined})의 계보를 조회하지 못했습니다 — --admission-base 를 명시하세요",
                )
            reach = {dep_sha} | {ln.strip() for ln in r_rl.stdout.splitlines() if ln.strip()}
            common = reach if common is None else (common & reach)
            if not common:
                break

        if common:
            dep0 = resolved_deps[0][0]
            r_par = _run_git(root, "rev-list", "--ancestry-path", "--parents", f"{dep0}..{anchor_sha}")
            if r_par.returncode != 0:
                return (
                    None,
                    "dep_closed_tag",
                    f"선행 슬라이스 closed 태그({tags_joined})의 부모 계보를 조회하지 못했습니다 — --admission-base 를 명시하세요",
                )
            parents_map: dict[str, list[str]] = {}
            for ln in r_par.stdout.splitlines():
                parts = ln.strip().split()
                if parts:
                    parents_map[parts[0]] = parts[1:]
            r_dep0 = _run_git(root, "rev-list", "-n", "1", "--parents", dep0)
            if r_dep0.returncode == 0 and r_dep0.stdout.strip():
                parts0 = r_dep0.stdout.strip().split()
                if parts0:
                    parents_map[parts0[0]] = parts0[1:]
            minimals = sorted(
                sha for sha in common if not any(par in common for par in parents_map.get(sha, ()))
            )
            if len(minimals) == 1:
                m_sha = minimals[0]
                m_blobs, m_err = _git_tree_blobs(root, m_sha)
                dep_blob_maps: list[dict[str, str]] = []
                if m_err is None and m_blobs is not None:
                    for dep_sha, _ in resolved_deps:
                        d_blobs, d_err = _git_tree_blobs(root, dep_sha)
                        if d_err is not None or d_blobs is None:
                            m_err = d_err or "ls-tree failed"
                            break
                        dep_blob_maps.append(d_blobs)
                if m_err is not None or m_blobs is None:
                    return (
                        None,
                        "dep_closed_merge",
                        f"선행 슬라이스 closed 태그({tags_joined})의 최소 수렴 커밋({m_sha[:10]}) 트리 조회 실패 — --admission-base 를 명시하세요",
                    )
                test_globs = _resolve_test_globs(root)
                parsed_scope = _parse_test_scope(test_scope)
                introduced_tests = [
                    rel
                    for rel, oid in m_blobs.items()
                    if _matches_any_glob(rel, test_globs)
                    and (not parsed_scope or _file_in_scope(rel, parsed_scope))
                    and oid not in {dm.get(rel) for dm in dep_blob_maps}
                ]
                if introduced_tests:
                    sample = ", ".join(sorted(introduced_tests)[:5])
                    return (
                        None,
                        "dep_closed_merge",
                        f"선행 슬라이스 closed 태그({tags_joined})의 최소 수렴 커밋({m_sha[:10]})에 선행 태그 밖에서 변경된 테스트 파일({sample})이 이미 포함되어 있습니다 — --admission-base 를 명시하세요",
                    )
                merge_tags = "+".join(t for _, t in resolved_deps)
                return m_sha, f"dep_closed_merge:{merge_tags}", None
            cand_s = ", ".join(s[:10] for s in minimals) if minimals else "없음"
            return (
                None,
                "dep_closed_tag",
                f"선행 슬라이스 closed 태그({tags_joined})의 최소 수렴 커밋이 유일하지 않습니다(후보: {cand_s}) — --admission-base 를 명시하세요",
            )

        return (
            None,
            "dep_closed_tag",
            f"선행 슬라이스 closed 태그({tags_joined})가 단일 계보로 수렴하지 않습니다 — --admission-base 를 명시하세요",
        )

    clean_lock = (lock_commit or "").strip()
    if clean_lock and not clean_lock.startswith("-"):
        r_par = _run_git(root, "rev-parse", "-q", "--verify", f"{clean_lock}^1^{{commit}}")
        if r_par.returncode == 0 and r_par.stdout.strip():
            return r_par.stdout.strip(), f"lock_parent:{clean_lock[:10]}^1", None

    return (
        None,
        "unresolved",
        f"잠금 전 기준 커밋을 해석할 수 없습니다 (선행 슬라이스 closed 태그 없음 · 기준 커밋 {clean_lock[:10] or '?'} 의 부모 커밋 없음) — --admission-base 를 지정하세요",
    )


_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_S9_NO_PASS_RULE = (
    "표에 실린 테스트 중 하나라도 근거를 확인하지 못했거나 인용이 무관하면 "
    "`확인 필요` 또는 `수정` 으로 지적하고 `판정: PASS` 를 내지 마세요(`판정: REVISE`)."
)


def _norm_hex40(val: Any) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip().lower()
    return s if _HEX40_RE.fullmatch(s) else None


def is_post_g6_admission_report(report_doc: dict) -> tuple[bool, str]:
    """사후 대조(--check-review)에 사용할 수 있는 G6 이후 입장 근거 포함 보고서인지 검증한다."""
    if not isinstance(report_doc, dict):
        return False, "게이트 보고서 최상위 구조가 JSON 객체가 아닙니다"
    gates = report_doc.get("gates")
    if isinstance(gates, list):
        for g in gates:
            if not isinstance(g, dict):
                continue
            if g.get("id") == "G6" or isinstance(g.get("mutation"), dict):
                adm = g.get("admission")
                if isinstance(adm, dict) and (
                    adm.get("passed") is False or bool(adm.get("error"))
                ):
                    return False, "G6 입장 검사가 실패한 게이트 보고서는 사후 대조(--check-review)에 사용할 수 없습니다"
    s9_top = report_doc.get("s9_review_input")
    has_post_g6 = False
    if isinstance(s9_top, dict):
        if s9_top.get("mode") == "pre_g6":
            return False, "G6 전 부분 판정 보고서(mode=pre_g6)는 사후 대조(--check-review)에 사용할 수 없습니다"
        if isinstance(s9_top.get("exception_admitted_tests"), list):
            has_post_g6 = True
    if not has_post_g6 and isinstance(gates, list):
        for g in gates:
            if not isinstance(g, dict):
                continue
            if g.get("id") == "G6" or isinstance(g.get("mutation"), dict):
                adm = g.get("admission")
                if isinstance(adm, dict) and (
                    isinstance(adm.get("exception_admitted"), list)
                    or adm.get("skipped") is True
                ):
                    has_post_g6 = True
                    break
    if not has_post_g6:
        return False, "G6 사후 입장 근거(exception_admitted 또는 skipped=true)가 없는 게이트 보고서는 사후 대조(--check-review)에 사용할 수 없습니다"
    ev = report_doc.get("evidence")
    if not isinstance(ev, dict):
        return False, "게이트 보고서에 evidence 객체가 없어 사후 대조(--check-review)에 사용할 수 없습니다"
    if _norm_hex40(ev.get("target_sha")) is None:
        return False, "게이트 보고서 evidence.target_sha 가 40자리 커밋 해시가 아닙니다"
    if ev.get("dirty") is not False:
        return False, "dirty 상태에서 생성된 게이트 보고서는 사후 대조(--check-review)에 사용할 수 없습니다 (evidence.dirty != false)"
    return True, ""


def extract_exception_admitted_from_gate_report(report_doc: dict) -> list[dict]:
    """gate_report.json 에서 예외 사유(비변이 근거)로 통과한 테스트 목록을 꺼낸다."""
    if not isinstance(report_doc, dict):
        return []
    s9_top = report_doc.get("s9_review_input")
    if (
        isinstance(s9_top, dict)
        and s9_top.get("mode") != "pre_g6"
        and isinstance(s9_top.get("exception_admitted_tests"), list)
    ):
        return [x for x in s9_top["exception_admitted_tests"] if isinstance(x, dict)]
    for g in report_doc.get("gates", []) if isinstance(report_doc.get("gates"), list) else []:
        if isinstance(g, dict) and isinstance(g.get("admission"), dict):
            exc = g["admission"].get("exception_admitted")
            if isinstance(exc, list) and exc:
                return [x for x in exc if isinstance(x, dict)]
    return []


def render_s9_exception_section(items: list[dict]) -> str:
    """S9 구현 검토자(Claude 등)에게 전달할 예외 사유 입장 테스트 인용 관련성 점검 표 (2-A 추가 2)."""
    if not items:
        return ""
    lines = [
        "## S9 검토 필수 확인 — 예외 사유(비변이 근거) 입장 테스트",
        "",
        "아래 신규 테스트는 신규 검출 변이 0개 상태에서 문서 인용 예외 사유(`repro` · `boundary` · `independent`)로 게이트 입장을 통과했습니다.",
        "게이트는 인용된 문서 항목(`INC-#` · `D-##` · `DEF-##` · `spec.md` 경계 표)의 **실제 존재 여부만** 확인했으므로, S9 독립 품질 검토자는 각 테스트의 검증 내용과 인용 항목의 실질적 관련성(무관한 ID 차용 우회가 아닌지)을 판단하고 무관한 차용이면 `수정` 이상으로 지적하세요.",
        _S9_NO_PASS_RULE,
        "",
        "| 테스트 | 추적 ID | 예외 사유 | 실재 확인된 문서 근거 | 작성자 설명 |",
        "|:---|:---|:---|:---|:---|",
    ]
    for it in items:
        tname = str(it.get("test") or "")
        ids_s = ", ".join(str(x) for x in (it.get("ids") or [])) or "-"
        basis_s = str(it.get("basis") or "")
        anchors_s = ", ".join(str(x) for x in (it.get("anchors") or [])) or "-"
        detail_s = str(it.get("basis_detail") or "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| `{tname}` | `{ids_s}` | `{basis_s}` | `{anchors_s}` | {detail_s} |")
    return "\n".join(lines) + "\n"


def extract_pre_g6_new_tests_from_gate_report(report_doc: dict) -> tuple[list[dict], str]:
    """G6 전(앞당긴 검토) gate_report.json 에서 잠금 전 기준 대비 새 테스트 목록과 기준 SHA 를 꺼낸다."""
    if not isinstance(report_doc, dict):
        return [], ""
    s9_top = report_doc.get("s9_review_input")
    if isinstance(s9_top, dict) and isinstance(s9_top.get("new_tests"), list) and s9_top["new_tests"]:
        items = [x for x in s9_top["new_tests"] if isinstance(x, dict)]
        if items:
            return items, str(s9_top.get("admission_base") or "")
    gates = report_doc.get("gates")
    if not isinstance(gates, list):
        return [], ""
    has_g6 = any(
        isinstance(g, dict) and (g.get("id") == "G6" or isinstance(g.get("mutation"), dict))
        for g in gates
    )
    if has_g6:
        return [], ""
    for g in gates:
        if not isinstance(g, dict):
            continue
        adm = g.get("admission")
        if not isinstance(adm, dict):
            continue
        if adm.get("stage") == "GT" or g.get("id") == "GT":
            raw_new = adm.get("new_tests")
            if isinstance(raw_new, list) and raw_new:
                items = [x for x in raw_new if isinstance(x, dict)]
                if items:
                    return items, str(adm.get("base_sha") or "")
    return [], ""


def render_s9_pre_g6_section(items: list[dict], *, admission_base: str = "") -> str:
    """G6 전 앞당긴 S9 구현 검토자에게 전달할 신규 테스트 · 인용 근거 점검 표."""
    if not items:
        return ""
    short_base = admission_base.strip()[:10] if isinstance(admission_base, str) and admission_base.strip() else ""
    base_note = f" (기준 커밋 `{short_base}`)" if short_base else ""
    lines = [
        "## S9 검토 필수 확인 — 앞당긴 검토 신규 테스트 · 인용 근거 (G6 전)",
        "",
        f"G6 변이 검사 전 앞당긴 구현 검토 입력입니다. 잠금 전 기준{base_note} 대비 새 테스트 전부와 각 테스트가 인용한 근거입니다.",
        "S9 독립 품질 검토자는 각 테스트의 검증 내용과 인용 근거(`FR-` · `INV-` · `INC-#` · `D-##` · `DEF-##` · `spec.md` 경계 표)의 실질적 관련성을 확인하고, 무관한 ID 차용 우회이면 `수정` 이상으로 지적하세요.",
        _S9_NO_PASS_RULE,
        "",
        "| 테스트 | 추적 ID | 선언 근거 | 실재 확인된 문서 근거 | 작성자 설명 |",
        "|:---|:---|:---|:---|:---|",
    ]
    for it in items:
        tname = str(it.get("test") or "").replace("|", "\\|").replace("\n", " ")
        ids_s = ", ".join(str(x) for x in (it.get("ids") or [])) or "-"
        raw_basis = it.get("basis")
        basis_s = str(raw_basis).strip().replace("|", "\\|").replace("\n", " ") if raw_basis is not None and str(raw_basis).strip() else "-"
        anchors_s = ", ".join(str(x) for x in (it.get("anchors") or [])) or "-"
        anchors_s = anchors_s.replace("|", "\\|").replace("\n", " ")
        detail_s = str(it.get("basis_detail") or "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| `{tname}` | `{ids_s}` | `{basis_s}` | `{anchors_s}` | {detail_s} |")
    return "\n".join(lines) + "\n"


def check_s9_review_statuses(
    exception_items: list[dict],
    status_entries: list[tuple[str, dict]],
    *,
    target_sha: str,
) -> dict:
    """검토 상태 파일(.status.json)들의 신뢰도와 S9 전달 목록 합집합으로 G6 예외 입장 테스트 커버리지를 검증한다."""
    want_sha = _norm_hex40(target_sha) or ""
    rejected_statuses: list[dict[str, Any]] = []
    delivered_set: set[str] = set()

    for path_str, st in status_entries:
        reasons: list[str] = []
        if st.get("valid") is not True:
            msg = "유효하지 않은 실행 (valid != true)"
            fb = st.get("fallback_next")
            if isinstance(fb, dict) and isinstance(fb.get("out"), str) and fb["out"].strip():
                msg += f" — 대체 실행 상태를 확인하세요: {fb['out'].strip()}.status.json"
            reasons.append(msg)
        if st.get("verdict") != "PASS":
            reasons.append(f"판정이 PASS 가 아님 (verdict={st.get('verdict')!r})")
        if st.get("fresh_session") is not True:
            reasons.append("새 독립 세션이 아님 (fresh_session != true)")
        if bool(st.get("changed")):
            reasons.append("검토 중 작업 폴더 변경 감지 (changed 비어 있지 않음)")
        if bool(st.get("doc_audit")):
            reasons.append("문서 감사 실행은 S9 구현 검토로 인정되지 않음 (doc_audit)")
        if st.get("scope") == "tests":
            reasons.append("테스트 검토(scope=tests)는 S9 구현 검토로 인정되지 않음")
        if st.get("head_dirty") is not False:
            reasons.append(f"검토 시점 작업 트리가 깨끗하지 않거나 미확인 (head_dirty={st.get('head_dirty')!r})")
        raw_head_sha = st.get("head_sha")
        norm_head_sha = _norm_hex40(raw_head_sha)
        if not want_sha or norm_head_sha is None:
            reasons.append(f"검토 시점 head_sha 가 40자리 16진수가 아님 ({raw_head_sha!r})")
        elif norm_head_sha != want_sha:
            reasons.append(f"커밋 불일치 (head_sha={norm_head_sha[:10]} != target_sha={want_sha[:10]})")

        if "s9_delivered_tests" not in st:
            reasons.append("s9_delivered_tests 필드가 없음 (review_run.py 최신 실행 상태 파일 필요)")
        elif not _is_str_list(st.get("s9_delivered_tests")):
            reasons.append("s9_delivered_tests 는 문자열 배열이어야 함")
        else:
            delivered_raw = st["s9_delivered_tests"]
            if delivered_raw:
                d_mode = st.get("s9_delivered_mode")
                if d_mode not in ("pre_g6", "post_g6"):
                    reasons.append(f"s9_delivered_mode 가 pre_g6/post_g6 가 아님 ({d_mode!r})")
                raw_gate_sha = st.get("s9_gate_target_sha")
                norm_gate_sha = _norm_hex40(raw_gate_sha)
                if not want_sha or norm_gate_sha is None:
                    reasons.append(f"s9_gate_target_sha 가 40자리 16진수가 아님 ({raw_gate_sha!r})")
                elif norm_gate_sha != want_sha:
                    reasons.append(
                        f"첨부 게이트 보고서 커밋 불일치 (s9_gate_target_sha={norm_gate_sha[:10]} != target_sha={want_sha[:10]})"
                    )
                if st.get("s9_gate_dirty") is not False:
                    reasons.append(
                        "첨부된 게이트 보고서 생성 시 작업 트리가 깨끗하지 않았거나 dirty 증거가 없습니다 "
                        f"(s9_gate_dirty={st.get('s9_gate_dirty')!r})"
                    )

        if reasons:
            rejected_statuses.append({"path": path_str, "reasons": reasons})
            continue
        for raw_t in st["s9_delivered_tests"]:
            canon = _norm_nodeid_base(raw_t)
            if canon and "::" in canon:
                delivered_set.add(canon)

    confirmed: list[dict] = []
    missing: list[dict] = []
    for item in exception_items:
        if not isinstance(item, dict):
            continue
        canon = _norm_nodeid_base(str(item.get("test") or ""))
        if canon and "::" in canon and canon in delivered_set:
            confirmed.append(item)
        else:
            missing.append(item)

    return {
        "ok": (not rejected_statuses) and (not missing),
        "target_sha": want_sha,
        "checked_statuses": [p for p, _ in status_entries],
        "rejected_statuses": rejected_statuses,
        "exception_admitted_tests": list(exception_items),
        "delivered_tests": sorted(delivered_set),
        "confirmed_tests": confirmed,
        "missing_tests": missing,
        "missing_markdown": render_s9_exception_section(missing),
    }


def _parse_explicit_bases(scope_text: str) -> list[tuple[str | None, str, str]]:
    """(정규화 근거 종류 또는 None, 설명 텍스트, 원문 조각) 목록을 돌려준다."""
    found: list[tuple[str | None, str, str]] = []
    sorted_aliases = sorted(BASIS_ALIASES.keys(), key=len, reverse=True)

    for m in BASIS_MARKER_RE.finditer(scope_text):
        rest = m.group(1).strip()
        for quote in ('"""', "'''"):
            if quote in rest:
                rest = rest.split(quote, 1)[0].strip()
        if rest.endswith(('"', "'")) and rest.count(rest[-1]) % 2 == 1:
            rest = rest[:-1].strip()
        rest = rest.rstrip().strip()
        if not rest:
            found.append((None, "", m.group(0).strip()))
            continue

        matched_kind: str | None = None
        detail = ""
        low = rest.lower()
        for alias in sorted_aliases:
            if low.startswith(alias.lower()):
                tail = rest[len(alias) :]
                if alias.isascii() and tail and (tail[0].isalnum() or tail[0] == "_"):
                    continue
                matched_kind = BASIS_ALIASES[alias]
                detail = re.sub(r"^[\s:：—–\-|()]+", "", tail).strip()
                if detail.endswith(")") and "(" not in detail:
                    detail = detail[:-1].strip()
                break
        if matched_kind is None:
            parts = re.split(r"[:：—–\-|]", rest, maxsplit=1)
            raw_k = parts[0].strip().lower()
            matched_kind = BASIS_ALIASES.get(raw_k)
            detail = parts[1].strip() if len(parts) > 1 else ""
        found.append((matched_kind, detail, rest))
    return found


def _parse_test_scope(test_scope: Iterable[str] | None) -> list[tuple[str, str | None]]:
    """테스트 범위 항목(디렉터리 · 파일 · 파일::이름)을 정규화한다 (WO-H214 A3)."""
    if not test_scope:
        return []
    parsed: list[tuple[str, str | None]] = []
    for raw in test_scope:
        if not isinstance(raw, str):
            continue
        s = raw.strip()
        if not s:
            continue
        if "::" in s:
            fp, _, qp = s.partition("::")
            norm_fp = _norm_rel(fp)
            norm_qp = qp.split("[", 1)[0].strip()
            if norm_fp:
                parsed.append((norm_fp, norm_qp or None))
        else:
            norm_fp = _norm_rel(s).rstrip("/")
            if norm_fp:
                parsed.append((norm_fp, None))
    return parsed


def _file_in_scope(rel: str, parsed_scope: list[tuple[str, str | None]]) -> bool:
    if not parsed_scope:
        return True
    norm = _norm_rel(rel)
    for sf, sq in parsed_scope:
        if sq is not None:
            if norm == sf:
                return True
        else:
            if sf == "." or norm == sf or norm.startswith(sf.rstrip("/") + "/"):
                return True
    return False


def _nodeid_in_scope(canon_nid: str, parsed_scope: list[tuple[str, str | None]]) -> bool:
    if not parsed_scope:
        return True
    nid = _norm_nodeid_base(canon_nid)
    rel, _, _ = nid.partition("::")
    for sf, sq in parsed_scope:
        if sq is None:
            if sf == "." or rel == sf or rel.startswith(sf.rstrip("/") + "/"):
                return True
        else:
            prefix = f"{sf}::{sq}"
            if nid == prefix or nid.startswith(prefix + "::"):
                return True
    return False


def collect_scoped_test_files(root: Path, test_scope: Iterable[str] | None = None) -> list[str]:
    """저장소 안에서 테스트 글롭과 선택적 테스트 범위에 드는 현재 파일 목록을 돌려준다."""
    test_globs = _resolve_test_globs(root)
    parsed_scope = _parse_test_scope(test_scope)
    found: set[str] = set()
    for pat in test_globs:
        for p in root.glob(pat):
            if not p.is_file():
                continue
            rel = _norm_rel(p.relative_to(root).as_posix())
            if not rel or rel.startswith((".git/", "reports/")) or "/__pycache__/" in f"/{rel}/":
                continue
            if not parsed_scope or _file_in_scope(rel, parsed_scope):
                found.add(rel)
    return sorted(found)


def check_admission_base_already_contains_tests(
    root: Path,
    base_sha: str,
    test_scope: Iterable[str] | None = None,
) -> tuple[bool, str]:
    """범위 안 테스트 파일이 기준 커밋에 이미 모두 있고 HEAD 에 테스트 함수가 1개 이상인지 확인한다 (WO-H214 A4)."""
    files = collect_scoped_test_files(root, test_scope=test_scope)
    if not files:
        return False, ""
    for rel in files:
        if _run_git(root, "cat-file", "-e", f"{base_sha}:{rel}").returncode != 0:
            return False, ""
    for diff_args in (
        ("diff", "--quiet", base_sha, "--", *files),
        ("diff", "--cached", "--quiet", base_sha, "--", *files),
        ("diff", "--quiet", base_sha, "HEAD", "--", *files),
    ):
        if _run_git(root, *diff_args).returncode == 1:
            return False, ""
    try:
        adapter = _load_repo_adapter(root)
    except Exception:
        return False, ""
    extract_fns = getattr(adapter, "extract_test_functions", None)
    if not callable(extract_fns):
        return False, ""

    parsed_scope = _parse_test_scope(test_scope)
    total_fns = 0
    for rel in files:
        r_show = _run_git(root, "show", f"HEAD:{rel}")
        if r_show.returncode == 0:
            src_text = r_show.stdout
        else:
            fp = root / rel
            if not fp.is_file():
                continue
            src_text = fp.read_text(encoding="utf-8", errors="replace")
        fn_list, parse_err = extract_fns(src_text, rel)
        if parse_err is not None:
            continue
        for fn in fn_list:
            if not parsed_scope or _nodeid_in_scope(str(fn["nodeid"]), parsed_scope):
                total_fns += 1
    if total_fns == 0:
        return False, ""

    r_log = _run_git(root, "log", "-n", "1", "--format=%H", "--", *files)
    last_commit = r_log.stdout.strip() if r_log.returncode == 0 and r_log.stdout.strip() else "HEAD"
    return True, last_commit


class _AdmissionDefs(NamedTuple):
    has_specs: bool
    defined_req: set[str]
    has_pi: bool
    defined_pi: set[str]
    defined_inc: set[str]
    defined_dec: set[str]
    defined_def: set[str]
    spec_boundary_anchors: list[str]


class _AdmissionIdPatterns(NamedTuple):
    req_rx: re.Pattern[str]
    pi_rx: re.Pattern[str]
    inv_rx: re.Pattern[str]
    inc_rx: re.Pattern[str]
    dec_rx: re.Pattern[str]
    def_rx: re.Pattern[str]


class _CitedIds(NamedTuple):
    cited_ids: list[str]
    incs: list[str]
    decs: list[str]
    defs: list[str]
    undef_refs: list[str]


def _validate_base_rev(root: Path, base_rev: str) -> tuple[str | None, str | None]:
    clean_rev = (base_rev or "").strip()
    if not clean_rev or clean_rev.startswith("-"):
        return None, f"오류: 기준 커밋 인자가 올바르지 않습니다: {base_rev!r}"
    r_rev = _run_git(root, "rev-parse", "--verify", f"{clean_rev}^{{commit}}")
    if r_rev.returncode != 0:
        return None, f"오류: 기준 커밋을 찾을 수 없습니다: {clean_rev}"
    return r_rev.stdout.strip(), None


def _load_admission_report(report_path: Path) -> tuple[dict | None, str | None]:
    if not report_path.is_file():
        return None, f"오류: 변이 보고서 파일이 없습니다: {report_path}"
    try:
        loaded = json.loads(report_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"오류: 변이 보고서를 읽을 수 없습니다 ({report_path}): {exc}"
    rep_err = validate_mutation_report(loaded, require_mutants=False)
    if rep_err:
        return None, f"오류: 변이 보고서 형식이 올바르지 않습니다 ({report_path}): {rep_err}"
    return loaded, None


def _collect_admission_defs(root: Path, gt: dict) -> _AdmissionDefs:
    req_globs = gt.get("requirements") if isinstance(gt.get("requirements"), list) else ["specs/*/spec.md"]
    pi_globs = gt.get("product_invariants") if isinstance(gt.get("product_invariants"), list) else ["docs/PRODUCT.md"]
    inc_globs = (
        gt.get("incidents")
        if isinstance(gt.get("incidents"), list)
        else ["reports/incidents.md", "reports/issues.md", "reports/spec_issues.md"]
    )
    dec_globs = gt.get("decisions") if isinstance(gt.get("decisions"), list) else ["reports/decisions.md"]
    def_globs = gt.get("defaults") if isinstance(gt.get("defaults"), list) else ["docs/DEFAULTS.md"]

    has_specs, defined_req = _collect_defined_ids(
        root,
        [str(x) for x in req_globs],
        gt.get("requirement_definition", DEFAULT_REQUIREMENT_DEF),
    )
    has_pi, defined_pi = _collect_defined_ids(
        root,
        [str(x) for x in pi_globs],
        gt.get("product_invariant_definition", DEFAULT_PI_DEF),
    )
    _, defined_inc = _collect_defined_ids(
        root,
        [str(x) for x in inc_globs],
        gt.get("incident_definition", DEFAULT_INCIDENT_DEF),
    )
    _, defined_dec = _collect_defined_ids(
        root,
        [str(x) for x in dec_globs],
        gt.get("decision_definition", DEFAULT_DECISION_DEF),
    )
    _, defined_def = _collect_defined_ids(
        root,
        [str(x) for x in def_globs],
        gt.get("default_definition", DEFAULT_DEFAULTS_DEF),
    )
    spec_boundary_anchors = _collect_spec_boundary_tables(root, [str(x) for x in req_globs])
    return _AdmissionDefs(
        has_specs=has_specs,
        defined_req=defined_req,
        has_pi=has_pi,
        defined_pi=defined_pi,
        defined_inc=defined_inc,
        defined_dec=defined_dec,
        defined_def=defined_def,
        spec_boundary_anchors=spec_boundary_anchors,
    )


def _read_test_snapshots(root: Path, rel: str) -> list[tuple[str, str]]:
    snapshots: list[tuple[str, str]] = []
    fpath = root / rel
    wt_src: str | None = None
    if fpath.is_file():
        wt_src = fpath.read_text(encoding="utf-8", errors="replace")
        snapshots.append((rel, wt_src))

    # 스테이지 인덱스(:0:<rel>)도 함께 검사한다 — git add 뒤 작업 트리만 원복한 우회 방지 (r1 F04)
    if _run_git(root, "cat-file", "-e", f":0:{rel}").returncode == 0:
        r_idx = _run_git(root, "show", f":0:{rel}")
        if r_idx.returncode == 0 and r_idx.stdout != wt_src:
            label_rel = rel if wt_src is None else f"{rel} (staged)"
            snapshots.append((label_rel, r_idx.stdout))
    return snapshots


def _load_base_test_qualnames(
    root: Path,
    base_sha: str,
    rel: str,
    rename_origin: dict[str, str],
    extract_fns,
) -> set[str]:
    base_quals: set[str] = set()
    base_lookup_rel = rel
    if _run_git(root, "cat-file", "-e", f"{base_sha}:{base_lookup_rel}").returncode != 0:
        orig_rel = rename_origin.get(rel)
        if orig_rel and _run_git(root, "cat-file", "-e", f"{base_sha}:{orig_rel}").returncode == 0:
            base_lookup_rel = orig_rel
    if _run_git(root, "cat-file", "-e", f"{base_sha}:{base_lookup_rel}").returncode == 0:
        r_show = _run_git(root, "show", f"{base_sha}:{base_lookup_rel}")
        if r_show.returncode == 0:
            base_list, base_err = extract_fns(r_show.stdout, base_lookup_rel)
            if base_err is None:
                base_quals = {str(item["qualname"]) for item in base_list}
    return base_quals


def _collect_new_tests(
    root: Path,
    base_sha: str,
    test_globs: list[str],
    parsed_scope: list[tuple[str, str | None]],
    extract_fns,
) -> tuple[list[dict], list[dict]]:
    all_changed, rename_origin = _changed_files_and_renames(root, base_sha)
    changed_rel = [
        rel
        for rel in all_changed
        if _matches_any_glob(rel, test_globs) and (not parsed_scope or _file_in_scope(rel, parsed_scope))
    ]

    violations: list[dict] = []
    new_fns: list[dict] = []
    seen_fn_keys: set[tuple[str, str]] = set()

    for rel in changed_rel:
        snapshots = _read_test_snapshots(root, rel)
        if not snapshots:
            continue

        base_quals = _load_base_test_qualnames(root, base_sha, rel, rename_origin, extract_fns)

        for snap_label, src_text in snapshots:
            cur_list, parse_err = extract_fns(src_text, rel)
            if parse_err is not None:
                violations.append({"kind": "syntax_error", "test": snap_label, "detail": parse_err})
                continue
            for fn in cur_list:
                if parsed_scope and not _nodeid_in_scope(str(fn["nodeid"]), parsed_scope):
                    continue
                qual = str(fn["qualname"])
                if qual not in base_quals:
                    dedup_k = (str(fn["nodeid"]), str(fn.get("scope_text", "")))
                    if dedup_k in seen_fn_keys:
                        continue
                    seen_fn_keys.add(dedup_k)
                    display_nid = f"{snap_label}::{qual}" if snap_label != rel else str(fn["nodeid"])
                    new_fns.append(
                        {**fn, "file": rel, "canonical_nodeid": str(fn["nodeid"]), "display_nodeid": display_nid}
                    )
    return new_fns, violations


def _collect_report_detections(
    report_doc: dict,
    report_path: Path | None,
    all_new_nodeids: set[str],
) -> tuple[dict[str, set[str]], set[str], dict | None]:
    if report_doc.get("mode") == "admission_focus":
        covered_focus = {_norm_nodeid_base(str(x)) for x in (report_doc.get("focus_new_tests") or []) if x}
        uncovered_new = sorted(all_new_nodeids - covered_focus)
        if uncovered_new:
            msg = (
                f"오류: 입장 단축 변이 보고서({report_path})의 측정 범위(focus_new_tests) 밖 신규 테스트가 있습니다: "
                f"{', '.join(uncovered_new)} — 해당 --base 로 G6 를 다시 실행하거나 --per-test-mutation 전체 보고서를 사용하세요"
            )
            return {}, set(), {"error": msg, "uncovered_new_tests": uncovered_new}
    excluded_set = {str(x) for x in (report_doc.get("excluded_mutants") or [])}
    detected_by_nodeid: dict[str, set[str]] = {nid: set() for nid in all_new_nodeids}
    old_detected: set[str] = set()
    rep_tests = report_doc.get("tests", {})
    for rk, rinfo in rep_tests.items():
        base_nid = _norm_nodeid_base(rk)
        dets = {m for m in (rinfo.get("detected") or []) if m not in excluded_set}
        if base_nid in all_new_nodeids:
            detected_by_nodeid[base_nid].update(dets)
        else:
            old_detected.update(dets)
    return detected_by_nodeid, old_detected, None


def _compile_admission_id_patterns(ids_cfg: dict) -> _AdmissionIdPatterns:
    req_rx = re.compile(rf"\b({ids_cfg['requirement']})\b")
    pi_rx = re.compile(rf"\b({ids_cfg['product_invariant']})\b")
    inv_rx = re.compile(rf"\b({ids_cfg['invariant']})\b")
    inc_rx = re.compile(rf"\b({ids_cfg['incident']})\b")
    dec_pat = ids_cfg.get("decision", r"D-\d+")
    dec_rx = re.compile(rf"\b({dec_pat})\b")
    def_rx = re.compile(r"\b(DEF-\d+)\b")
    return _AdmissionIdPatterns(req_rx, pi_rx, inv_rx, inc_rx, dec_rx, def_rx)


def _check_cited_ids(
    nid: str,
    stext: str,
    defs: _AdmissionDefs,
    patterns: _AdmissionIdPatterns,
) -> tuple[_CitedIds, list[dict]]:
    reqs = sorted(set(patterns.req_rx.findall(stext)))
    pis = sorted(set(patterns.pi_rx.findall(stext)))
    invs = sorted(set(patterns.inv_rx.findall(stext)) - set(pis))
    incs = sorted(set(patterns.inc_rx.findall(stext)))
    decs = sorted(set(patterns.dec_rx.findall(stext)))
    def_ids = sorted(set(patterns.def_rx.findall(stext)))
    cited_ids = reqs + invs + pis + incs

    id_violations: list[dict] = []
    if not cited_ids:
        id_violations.append(
            {
                "kind": "missing_id",
                "test": nid,
                "detail": f"{nid}: 새 테스트에 요구(FR-) · 불변식(INV-/INV-G) · 사고(INC-) ID 중 하나가 필요합니다",
            }
        )
    else:
        undef: list[str] = []
        if defs.has_specs:
            undef.extend(x for x in reqs if x not in defs.defined_req)
            undef.extend(x for x in invs if x not in defs.defined_req)
        if defs.has_pi:
            undef.extend(x for x in pis if x not in defs.defined_pi)
        # 2-A 추가 (1): 인용한 INC-# 는 사고 문서가 없어도 형식만으로 통과시키지 않고 실제 정의를 확인한다
        undef.extend(x for x in incs if x not in defs.defined_inc)
        if undef:
            id_violations.append(
                {
                    "kind": "undefined_id",
                    "test": nid,
                    "ids": undef,
                    "detail": f"{nid}: 명세 · 기록에 실제로 정의되지 않은 ID 인용: {', '.join(undef)}",
                }
            )

    # 2-A 추가 (1): 인용한 D-## / DEF-## 도 실제 문서 존재 여부를 확인한다(형식만 맞는 가짜 인용 불통과)
    undef_refs: list[str] = [x for x in decs if x not in defs.defined_dec] + [
        x for x in def_ids if x not in defs.defined_def
    ]
    if undef_refs:
        id_violations.append(
            {
                "kind": "unverified_basis_ref",
                "test": nid,
                "ids": undef_refs,
                "detail": f"{nid}: 실제 문서(decisions.md · DEFAULTS.md)에 정의되지 않은 인용: {', '.join(undef_refs)}",
            }
        )
    return _CitedIds(cited_ids, incs, decs, def_ids, undef_refs), id_violations


def _resolve_admission_basis(
    nid: str,
    stext: str,
    cited: _CitedIds,
    defs: _AdmissionDefs,
    novel_mutants: list[str],
    *,
    has_report: bool,
    require_basis: bool,
    prior_violations: list[dict],
) -> tuple[str | None, str, list[str], list[dict]]:
    explicit_bases = _parse_explicit_bases(stext)
    resolved_basis: str | None = None
    resolved_detail = ""
    resolved_anchors: list[str] = []

    # 유효한 근거 후보들을 먼저 수집한다 (여러 근거 병기 시 하나 이상 충족되면 인정, r1 F06)
    valid_candidates: list[tuple[str, str, list[str]]] = []
    invalid_tags: list[str] = []
    empty_detail_tags: list[str] = []
    basis_anchor_errors: list[str] = []
    unproven_mutant = False
    unproven_no_report = False

    if has_report and novel_mutants:
        valid_candidates.append(("mutant", f"신규 변이 {len(novel_mutants)}개 검출", list(novel_mutants)))

    valid_incs = [x for x in cited.incs if x in defs.defined_inc]
    valid_decs = [x for x in cited.decs if x in defs.defined_dec]
    valid_defs = [x for x in cited.defs if x in defs.defined_def]

    for b_kind, b_detail, raw_b in explicit_bases:
        if b_kind is None:
            invalid_tags.append(raw_b)
        elif b_kind == "mutant":
            # 맹검 r1 F02: --report 가 없을 때 주석만으로 mutant 근거를 인정하지 않는다 (단 GT require_basis=False 단계에서는 G6 까지 유예)
            if has_report:
                if not novel_mutants:
                    unproven_mutant = True
            elif require_basis:
                unproven_mutant = True
                unproven_no_report = True
        elif not b_detail:
            empty_detail_tags.append(b_kind)
        elif b_kind == "repro":
            if not valid_incs or cited.undef_refs or any(x not in defs.defined_inc for x in cited.incs):
                basis_anchor_errors.append(
                    f"{nid}: repro 입장 근거는 실제 사고 기록 문서에 정의된 INC-# 인용이 필요합니다"
                )
            else:
                valid_candidates.append(("repro", b_detail, list(valid_incs)))
        elif b_kind == "boundary":
            b_anchors = [*valid_decs, *valid_defs, *defs.spec_boundary_anchors]
            if cited.undef_refs or not b_anchors:
                basis_anchor_errors.append(
                    f"{nid}: boundary 입장 근거는 실제 존재하는 spec.md 경계 표(Boundary tables) 또는 정의된 D-## / DEF-## 인용이 필요합니다"
                )
            else:
                valid_candidates.append(("boundary", b_detail, b_anchors))
        elif b_kind == "independent":
            if cited.undef_refs or any(x not in defs.defined_inc for x in cited.incs):
                basis_anchor_errors.append(
                    f"{nid}: independent 입장 근거에 인용된 문서 ID 가 실제 존재하지 않습니다"
                )
            else:
                ind_anchors = [*valid_decs, *valid_defs, *valid_incs] or [f"target:{b_detail[:80]}"]
                valid_candidates.append(("independent", b_detail, ind_anchors))

    basis_violations: list[dict] = []
    if invalid_tags:
        for raw_b in invalid_tags:
            basis_violations.append({"kind": "invalid_basis", "test": nid, "detail": f"{nid}: 알 수 없는 입장 근거 표기: {raw_b}"})
    if empty_detail_tags:
        for bk in empty_detail_tags:
            basis_violations.append(
                {
                    "kind": "missing_basis_detail",
                    "test": nid,
                    "detail": f"{nid}: 입장 근거 '{bk}' 뒤에 구체 설명이 필요합니다",
                }
            )

    if valid_candidates and not invalid_tags and not empty_detail_tags and not cited.undef_refs:
        resolved_basis, resolved_detail, resolved_anchors = valid_candidates[0]
    elif not valid_candidates and not invalid_tags and not empty_detail_tags:
        if basis_anchor_errors:
            for b_err in basis_anchor_errors:
                if not cited.undef_refs and not any(
                    v.get("test") == nid and v.get("kind") == "undefined_id" for v in prior_violations
                ):
                    basis_violations.append({"kind": "unverified_basis_ref", "test": nid, "detail": b_err})
        elif require_basis:
            if unproven_mutant:
                msg_mut = (
                    f"{nid}: mutant 입장 근거는 주석만으로 인정되지 않으며 변이 보고서(--report)의 신규 변이 검출 증명이 필요합니다"
                    if unproven_no_report
                    else f"{nid}: mutant 입장 근거를 적었으나 변이 보고서에서 기존 테스트가 못 잡는 신규 변이가 0개입니다"
                )
                basis_violations.append({"kind": "mutant_not_proven", "test": nid, "detail": msg_mut})
            else:
                basis_violations.append(
                    {
                        "kind": "missing_basis",
                        "test": nid,
                        "detail": f"{nid}: 신규 검출 변이가 없으며 실재 문서에 연결된 입장 근거(repro · boundary · independent) 표기도 없습니다",
                    }
                )
    return resolved_basis, resolved_detail, resolved_anchors, basis_violations


def _build_admission_result(
    base_sha: str,
    report_path: Path | None,
    require_basis: bool,
    all_new_nodeids: set[str],
    admitted_out: list[dict],
    violations: list[dict],
) -> tuple[int, dict, str]:
    exception_admitted = [
        item
        for item in admitted_out
        if item.get("basis") in ("repro", "boundary", "independent")
    ]
    ok = len(violations) == 0
    doc = {
        "ok": ok,
        "base": base_sha,
        "report": str(report_path) if report_path is not None else None,
        "require_basis": require_basis,
        "canonical_new_nodeids": sorted(all_new_nodeids),
        "new_tests": admitted_out,
        "exception_admitted": exception_admitted,
        "violations": violations,
    }
    if ok:
        summary = f"새 테스트 입장 검사 통과 (새 테스트 {len(admitted_out)}개)"
    else:
        summary = f"새 테스트 입장 검사 실패 ({len(violations)}건):\n" + "\n".join(
            f"  - [{v['kind']}] {v['detail']}" for v in violations
        )
    return (0 if ok else 1), doc, summary


def check_admission(
    root: Path,
    base_rev: str,
    report_path: Path | None = None,
    *,
    require_basis: bool = True,
    test_scope: Iterable[str] | None = None,
) -> tuple[int, dict, str]:
    base_sha, base_err = _validate_base_rev(root, base_rev)
    if base_err is not None:
        return 2, {"error": base_err}, base_err
    assert base_sha is not None

    report_doc: dict | None = None
    if report_path is not None:
        report_doc, rep_err = _load_admission_report(report_path)
        if rep_err is not None:
            return 2, {"error": rep_err}, rep_err

    gt = _load_gate_traceability_cfg(root)
    test_globs = _resolve_test_globs(root)
    ids_cfg = {**DEFAULT_IDS, "incident": DEFAULT_INCIDENT_ID, **(gt.get("ids") if isinstance(gt.get("ids"), dict) else {})}
    defs = _collect_admission_defs(root, gt)

    adapter = _load_repo_adapter(root)
    extract_fns = getattr(adapter, "extract_test_functions", None)
    if not callable(extract_fns):
        msg = "오류: 어댑터가 extract_test_functions 를 지원하지 않습니다"
        return 2, {"error": msg}, msg

    parsed_scope = _parse_test_scope(test_scope)
    new_fns, violations = _collect_new_tests(root, base_sha, test_globs, parsed_scope, extract_fns)

    all_new_nodeids = {_norm_nodeid_base(str(fn["canonical_nodeid"])) for fn in new_fns}
    old_detected: set[str] = set()
    detected_by_nodeid: dict[str, set[str]] = {}
    if report_doc is not None:
        detected_by_nodeid, old_detected, focus_err = _collect_report_detections(
            report_doc, report_path, all_new_nodeids
        )
        if focus_err is not None:
            return 2, focus_err, focus_err["error"]

    patterns = _compile_admission_id_patterns(ids_cfg)
    admitted_out: list[dict] = []
    has_report = report_doc is not None

    for fn in new_fns:
        canon_nid = _norm_nodeid_base(str(fn["canonical_nodeid"]))
        nid = str(fn["display_nodeid"])
        stext = str(fn.get("scope_text", ""))

        cited, id_violations = _check_cited_ids(nid, stext, defs, patterns)
        violations.extend(id_violations)

        novel_mutants = (
            sorted(detected_by_nodeid.get(canon_nid, set()) - old_detected) if has_report else []
        )
        resolved_basis, resolved_detail, resolved_anchors, basis_violations = _resolve_admission_basis(
            nid,
            stext,
            cited,
            defs,
            novel_mutants,
            has_report=has_report,
            require_basis=require_basis,
            prior_violations=violations,
        )
        violations.extend(basis_violations)

        admitted_out.append(
            {
                "test": nid,
                "ids": cited.cited_ids,
                "basis": resolved_basis,
                "basis_detail": resolved_detail,
                "anchors": resolved_anchors,
                "novel_mutants": novel_mutants,
            }
        )

    return _build_admission_result(
        base_sha, report_path, require_basis, all_new_nodeids, admitted_out, violations
    )


def count_new_tests_since(
    root: Path,
    base_rev: str,
    *,
    test_scope: Iterable[str] | None = None,
) -> int | None:
    """기준 커밋(base_rev) 대비 현재 작업 트리·스테이지에 존재하는 신규 테스트 함수 수를 센다.
    함수 이름 변경·클래스 이동·파일 간 이동·삭제 후 동일 이름 재작성을 모두 포착하며, 기준 해석 실패나 문법 오류 시 fail-closed 를 위해 None 을 반환한다 (맹검 r3 R3-01 · r4 R4-01 · r5 R5-01)."""
    rc, doc, _ = check_admission(root, base_rev, report_path=None, require_basis=False, test_scope=test_scope)
    if rc == 2 or not isinstance(doc, dict):
        return None
    if any(isinstance(v, dict) and v.get("kind") == "syntax_error" for v in (doc.get("violations") or [])):
        return None
    new_list = doc.get("new_tests")
    return len(new_list) if isinstance(new_list, list) else None


def _cmd_candidates(args: argparse.Namespace) -> int:
    rep_path = Path(args.report)
    if not rep_path.is_file():
        msg = f"오류: 변이 보고서 파일을 찾을 수 없습니다: {rep_path}"
        if args.as_json:
            print(json.dumps({"error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 2
    try:
        doc = json.loads(rep_path.read_text(encoding="utf-8"))
    except Exception as exc:
        msg = f"오류: 변이 보고서 파싱 실패 ({rep_path}): {exc}"
        if args.as_json:
            print(json.dumps({"error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 2

    drop_list = _split_drop_items(args.drop or [])
    res, err = analyze_candidates_data(doc, drop_tests=drop_list)
    if err:
        msg = f"오류: {err}"
        if args.as_json:
            print(json.dumps({"error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        cands = res["candidates"]
        print(
            f"단독 변이 0 정리 후보: {len(cands)}/{res['total_tests']}개 "
            f"(검출 변이 {res['detected_mutants']} · 생존 {res['survived_mutants']} · 등가 제외 {len(res['excluded_mutants'])})"
        )
        for c in cands:
            risk = f", 일괄 제거 시 위험: {', '.join(c['at_risk_if_all_candidates_dropped'])}" if c["at_risk_if_all_candidates_dropped"] else ""
            print(f"  - {c['test']} [{c['kind']}] 검출 {c['detected_count']}개, 비용 {c['seconds']}s{risk}")
        print(f"후보 전체 일괄 제거 손실: {len(res['drop_all_candidates_lost'])}개 {res['drop_all_candidates_lost']}")
        print(f"손실 0 안전 제거 부분집합({len(res['safe_drop_subset'])}개): {res['safe_drop_subset']}")
        if drop_list:
            print(f"지정 제거(--drop {len(drop_list)}개) 손실: {len(res['dropped_lost'])}개 {res['dropped_lost']}, 절감 {res['saved_seconds']}s")
    return 0


def _cmd_patch_check(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve() if args.root else HERE.parent
    patch_file = Path(args.patch)
    if not patch_file.is_file():
        msg = f"오류: 패치 파일을 찾을 수 없습니다: {patch_file}"
        if args.as_json:
            print(json.dumps({"error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 2
    try:
        patch_text = patch_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"오류: 패치 파일을 UTF-8 로 읽을 수 없습니다: {exc}"
        if args.as_json:
            print(json.dumps({"error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 2

    code, doc, summary = check_patch_proposal(patch_text, root, test_globs=args.test_glob or None)
    if args.as_json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        stream = sys.stderr if code == 2 else sys.stdout
        print(summary, file=stream)
    return code


def _cmd_admission(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve() if args.root else HERE.parent
    rep = Path(args.report) if args.report else None
    code, doc, summary = check_admission(root, args.base, report_path=rep, require_basis=not args.id_only)
    if args.as_json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        stream = sys.stderr if code == 2 else sys.stdout
        print(summary, file=stream)
    return code


def _cmd_s9_input(args: argparse.Namespace) -> int:
    rep_path = Path(args.gate_report)
    if not rep_path.is_file():
        msg = f"오류: 게이트 보고서 파일을 찾을 수 없습니다: {rep_path}"
        if args.as_json:
            print(json.dumps({"error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 2
    try:
        doc = json.loads(rep_path.read_text(encoding="utf-8"))
    except Exception as exc:
        msg = f"오류: 게이트 보고서 파싱 실패 ({rep_path}): {exc}"
        if args.as_json:
            print(json.dumps({"error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 2
    if not isinstance(doc, dict):
        msg = f"오류: 게이트 보고서 최상위 구조가 JSON 객체가 아닙니다: {rep_path}"
        if args.as_json:
            print(json.dumps({"error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 2

    check_paths = list(getattr(args, "check_review", None) or [])
    if check_paths:
        valid_rep, rep_err = is_post_g6_admission_report(doc)
        if not valid_rep:
            msg = f"오류: {rep_err}"
            if args.as_json:
                print(json.dumps({"error": msg}, ensure_ascii=False))
            else:
                print(msg, file=sys.stderr)
            return 2
        target_sha = _norm_hex40(doc["evidence"]["target_sha"]) or ""
        status_entries: list[tuple[str, dict]] = []
        for raw_rp in check_paths:
            rv_path = Path(raw_rp)
            if rv_path.suffix.lower() == ".md":
                msg = f"오류: 마크다운(.md)이 아니라 검토 상태 파일(.status.json)을 전달하세요 (예: {rv_path}.status.json)"
                if args.as_json:
                    print(json.dumps({"error": msg}, ensure_ascii=False))
                else:
                    print(msg, file=sys.stderr)
                return 2
            if not rv_path.is_file():
                msg = f"오류: 검토 상태 파일을 찾을 수 없습니다: {rv_path}"
                if args.as_json:
                    print(json.dumps({"error": msg}, ensure_ascii=False))
                else:
                    print(msg, file=sys.stderr)
                return 2
            try:
                st_doc = json.loads(rv_path.read_text(encoding="utf-8"))
            except Exception as exc:
                msg = f"오류: 검토 상태 파일 JSON 파싱 실패 ({rv_path}): {exc}"
                if args.as_json:
                    print(json.dumps({"error": msg}, ensure_ascii=False))
                else:
                    print(msg, file=sys.stderr)
                return 2
            if not isinstance(st_doc, dict):
                msg = f"오류: 검토 상태 파일 최상위 구조가 JSON 객체가 아닙니다: {rv_path}"
                if args.as_json:
                    print(json.dumps({"error": msg}, ensure_ascii=False))
                else:
                    print(msg, file=sys.stderr)
                return 2
            if "s9_delivered_tests" in st_doc and not _is_str_list(st_doc["s9_delivered_tests"]):
                msg = f"오류: 검토 상태 파일의 s9_delivered_tests 는 문자열 배열이어야 합니다: {rv_path}"
                if args.as_json:
                    print(json.dumps({"error": msg}, ensure_ascii=False))
                else:
                    print(msg, file=sys.stderr)
                return 2
            status_entries.append((str(rv_path), st_doc))
        exc_items = extract_exception_admitted_from_gate_report(doc)
        res = check_s9_review_statuses(exc_items, status_entries, target_sha=target_sha)
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res["ok"] else 1
        if res["ok"]:
            if not exc_items:
                print("예외 사유(비변이 근거)로 통과한 신규 테스트 없음 — 검토 상태 검증 통과")
            else:
                print(
                    f"G6 예외 입장 테스트 대조 통과: {len(res['confirmed_tests'])}/{len(exc_items)}건 모두 신뢰된 검토에 전달·통과됨"
                )
            return 0
        if res["rejected_statuses"]:
            print(f"검토 상태 파일 검증 실패 ({len(res['rejected_statuses'])}건):")
            for rej in res["rejected_statuses"]:
                reason_s = "; ".join(rej.get("reasons") or [])
                print(f"- {rej.get('path')}: {reason_s}")
        if res["missing_tests"]:
            only_args = " ".join(
                f'--s9-only-test "{str(it.get("test") or "").strip()}"'
                for it in res["missing_tests"]
                if str(it.get("test") or "").strip()
            )
            hint_opts = f" {only_args}" if only_args else " --s9-only-test <누락 nodeid>"
            print(
                f"G6 예외 입장 테스트 대조 누락: {len(res['missing_tests'])}/{len(exc_items)}건이 신뢰된 검토에 전달되지 않음 "
                f"— 후속 검토는 `adapters/tools/review_run.py --scope impl --gate-report <보고서>{hint_opts}` 자동 첨부를 사용하세요 "
                "(프롬프트에 `## S9 검토 필수 확인` 제목 수동 복사 금지)"
            )
            if res["missing_markdown"]:
                sys.stdout.write(res["missing_markdown"])
        return 1

    items = extract_exception_admitted_from_gate_report(doc)
    if items:
        md = render_s9_exception_section(items)
        if args.as_json:
            print(json.dumps({"exception_admitted_tests": items, "markdown": md}, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(md)
        return 0
    pre_items, adm_base = extract_pre_g6_new_tests_from_gate_report(doc)
    if pre_items:
        md = render_s9_pre_g6_section(pre_items, admission_base=adm_base)
        if args.as_json:
            print(
                json.dumps(
                    {
                        "mode": "pre_g6",
                        "admission_base": adm_base,
                        "new_tests": pre_items,
                        "exception_admitted_tests": [],
                        "markdown": md,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            sys.stdout.write(md)
        return 0
    if args.as_json:
        print(json.dumps({"exception_admitted_tests": [], "markdown": ""}, ensure_ascii=False, indent=2))
    else:
        print("예외 사유(비변이 근거)로 통과한 신규 테스트 없음")
    return 0


def main(argv: list[str] | None = None) -> int:
    textio.configure_stdio()
    ap = MeaningParser(description="테스트 의미 판정 도구 (WO-H206)")
    sub = ap.add_subparsers(dest="subcmd", required=True)

    p_cand = sub.add_parser("candidates", help="단독 변이 0 후보 및 제거 손실 비교")
    p_cand.add_argument("--report", required=True, help="테스트별 변이 보고서 경로 (reports/test_mutation.json)")
    p_cand.add_argument("--drop", action="append", default=[], help="제거 손실을 시뮬레이션할 테스트 목록 (쉼표 구분 또는 반복 지정)")
    p_cand.add_argument("--json", dest="as_json", action="store_true", help="JSON 출력")
    p_cand.set_defaults(func=_cmd_candidates)

    p_patch = sub.add_parser("patch-check", help="검토자 테스트 패치 제안 검사 (미적용)")
    p_patch.add_argument("--patch", required=True, help="unified diff 파일 경로")
    p_patch.add_argument("--root", default="", help="저장소 루트 경로")
    p_patch.add_argument("--test-glob", action="append", default=[], help="허용 테스트 경로 glob (반복 가능)")
    p_patch.add_argument("--json", dest="as_json", action="store_true", help="JSON 출력")
    p_patch.set_defaults(func=_cmd_patch_check)

    p_adm = sub.add_parser("admission", help="새 테스트 입장 조건 검사")
    p_adm.add_argument("--base", required=True, help="기준 커밋")
    p_adm.add_argument("--report", default="", help="테스트별 변이 보고서 경로 (선택)")
    p_adm.add_argument("--root", default="", help="저장소 루트 경로")
    p_adm.add_argument("--id-only", action="store_true", help="변이 보고서 생성 전(GT 단계) ID 및 명시 인용 실재 여부만 검사")
    p_adm.add_argument("--json", dest="as_json", action="store_true", help="JSON 출력")
    p_adm.set_defaults(func=_cmd_admission)

    p_s9 = sub.add_parser("s9-input", help="S9 구현 검토용 예외 사유 입장 테스트 표 출력")
    p_s9.add_argument("--gate-report", default="reports/gate_report.json", help="게이트 보고서 경로")
    p_s9.add_argument(
        "--check-review",
        action="append",
        default=[],
        metavar="검토상태.status.json",
        help="앞당긴/후속 검토 상태(.status.json)로 G6 예외 입장 테스트가 모두 전달·통과되었는지 대조 (반복 가능)",
    )
    p_s9.add_argument("--json", dest="as_json", action="store_true", help="JSON 출력")
    p_s9.set_defaults(func=_cmd_s9_input)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
