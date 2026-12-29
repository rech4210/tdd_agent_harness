"""테스트 실행 우선순위 산출 · 이력 저장기 (Core, 언어 중립, 표준 라이브러리 전용).

과거 테스트 실행 이력(결함 검출 · 불안정 반전 · 실행 시간 · 첫 변이 검출)을 바탕으로
빠른 피드백용 3단계(Tier 1/2/3) 실행 순서를 계산한다.
테스트를 건너뛰거나 버리지 않고 순서만 앞당긴다(전수 실행 유지).

사용:
  python harness/test_priority.py status [--json]
  python harness/test_priority.py plan [--changed path ...] [--json]
  python harness/test_priority.py run [--changed path ...] [-x | --maxfail N] [-- <runner args...>]
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

try:
    from paths import ROOT, cache_root
except ImportError:
    from harness.paths import ROOT, cache_root

try:
    from textio import configure_stdio
except ImportError:
    try:
        from harness.textio import configure_stdio
    except ImportError:
        def configure_stdio(*, newline: str | None = None) -> None:  # type: ignore[misc]
            for stream in (sys.stdout, sys.stderr):
                if hasattr(stream, "reconfigure"):
                    try:
                        stream.reconfigure(encoding="utf-8", errors="replace")
                    except (AttributeError, ValueError, OSError):
                        pass

SCHEMA_VERSION = 1
HISTORY_FILENAME = "test_priority_history.json"
MAX_RUNS = 200
MAX_TESTS = 2000
MAX_STATE_OUTCOMES_PER_TEST = 32
FLAKY_CLEAR_STREAK = 5
EWMA_SECONDS_ALPHA = 0.3
EWMA_CATCH_RATE_ALPHA = 0.25
MIN_COST_SECONDS = 0.2
FIRST_KILLER_WEIGHT = 0.5
# 기본 Tier 2 승격 비율(0.30) 설정 근거 (2026-12-28, HD-206):
# - 당시 harness/selftest_weights.json 기준 59개(전체 115개 중 가중치 등록 항목, 순차 총합 2,496.3초),
#   60사이클 이력 · 600회 결함 시행(65% 고능률/25% 중능률/10% 무작위).
# - 0.20: 전면 4개(29.6초), 평균 TTFF 871.5초, APFD 0.634.
# - 0.30: 전면 6개(65.7초), 평균 TTFF 702.8초(-19.4%), APFD 0.697 — 40-seed 확인 기준 잠정 중간값.
# - 짧은 테스트 무조건 선배치(원본 <=2초 13개, 7.4초)는 실패 분포에 크게 좌우되므로,
#   실제 실패 이력이 충분히 쌓이고 selftest_runner.py 와 연결한 뒤 시간 예산(30~60초) 전환을 재검토한다.
DEFAULT_TOP_RATIO = 0.30
_GENERIC_STEMS = frozenset({"__init__", "__main__", "init", "main"})


def default_history_path(root: Path | None = None) -> Path:
    """하네스 캐시 루트 아래의 테스트 우선순위 이력 파일 경로를 반환한다."""
    return cache_root(root if root is not None else ROOT) / HISTORY_FILENAME


def _norm_test_id(raw: str) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def _to_junit_equivalent_id(test_id: str) -> str:
    """파일 경로 형태(a/b/test_x.py::Cls::fn)를 JUnit 클래스명 형태(a.b.test_x.Cls::fn)로 변환한다."""
    norm = _norm_test_id(test_id)
    if "::" not in norm:
        return norm
    parts = norm.split("::")
    file_part = parts[0]
    if not ("/" in file_part or file_part.endswith(".py")):
        return norm
    mod_path = file_part[:-3] if file_part.endswith(".py") else file_part
    mod_dotted = mod_path.strip("/").replace("/", ".")
    if not mod_dotted:
        return norm
    if len(parts) == 2:
        return f"{mod_dotted}::{parts[1]}"
    cls_part = ".".join(p for p in parts[1:-1] if p)
    prefix = f"{mod_dotted}.{cls_part}" if cls_part else mod_dotted
    return f"{prefix}::{parts[-1]}"


def _empty_history() -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "runs": [],
        "tests": {},
    }


_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


def _get_thread_lock(lock_path: Path) -> threading.Lock:
    try:
        key = str(lock_path.resolve())
    except OSError:
        key = str(lock_path)
    with _THREAD_LOCKS_GUARD:
        lk = _THREAD_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _THREAD_LOCKS[key] = lk
        return lk


@contextlib.contextmanager
def _history_file_lock(history_path: str | Path, *, timeout: float = 15.0):
    """이력 파일의 read-modify-write 갱신을 동시 작업 트리 · 스레드 간 직렬화하는 크로스플랫폼 advisory 잠금."""
    target = Path(history_path)
    lock_path = target.with_name(f"{target.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    tlock = _get_thread_lock(lock_path)
    with tlock:
        fh = open(lock_path, "a+b")
        locked = False
        deadline = time.monotonic() + max(0.1, float(timeout))
        try:
            if sys.platform == "win32":
                import msvcrt

                try:
                    fh.seek(0, os.SEEK_END)
                    if fh.tell() == 0:
                        fh.write(b"\0")
                        fh.flush()
                except OSError:
                    pass
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"history lock timeout: {lock_path}")
                        time.sleep(0.01)
            else:
                import fcntl

                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"history lock timeout: {lock_path}")
                        time.sleep(0.01)
            yield
        finally:
            if locked:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            fh.close()


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        for attempt in range(10):
            try:
                os.replace(tmp_path, target)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


_NON_NEG_INT_FIELDS = (
    "runs",
    "fails",
    "valid_catches",
    "flaky_count",
    "clean_pass_streak",
    "first_killers",
)
MAX_SAFE_COUNTER = 10**15
_NON_NULL_FINITE_NUM_FIELDS = (
    "last_seen_ts",
    "ewma_catch_rate",
    "flaky_cleared_ts",
)
_NULLABLE_FINITE_NUM_FIELDS = ("ewma_seconds",)
_BOOL_FIELDS = ("flaky", "last_failed")
_VALID_LAST_OUTCOMES = ("pass", "fail", "env")


def validate_history_entry(rec: Any, tid: str = "") -> list[str]:
    """단일 테스트 이력 레코드의 필드 타입을 엄격히 검사해 오류 목록을 반환한다."""
    prefix = f"tests[{tid!r}]" if tid else "entry"
    if not isinstance(rec, dict):
        return [f"{prefix} must be dict"]
    errs: list[str] = []
    for k in _BOOL_FIELDS:
        if k in rec and type(rec[k]) is not bool:
            errs.append(f"{prefix}.{k} must be bool, got {type(rec[k]).__name__}")
    for k in _NON_NEG_INT_FIELDS:
        if k in rec:
            v = rec[k]
            if type(v) is not int or v < 0 or v > MAX_SAFE_COUNTER:
                errs.append(f"{prefix}.{k} must be int in 0..{MAX_SAFE_COUNTER}")
    for k in _NON_NULL_FINITE_NUM_FIELDS:
        if k in rec and not _is_finite_number(rec[k]):
            errs.append(f"{prefix}.{k} must be finite number")
    for k in _NULLABLE_FINITE_NUM_FIELDS:
        if k in rec and rec[k] is not None and not _is_finite_number(rec[k]):
            errs.append(f"{prefix}.{k} must be finite number or null")
    if "last_outcome" in rec and rec["last_outcome"] is not None:
        lo = rec["last_outcome"]
        if not isinstance(lo, str) or lo not in _VALID_LAST_OUTCOMES:
            errs.append(f"{prefix}.last_outcome invalid: {lo!r}")
    for k in ("last_state_key", "pending_fail_state"):
        if k in rec and rec[k] is not None and not isinstance(rec[k], str):
            errs.append(f"{prefix}.{k} must be str or null")
    if "state_outcomes" in rec:
        so = rec["state_outcomes"]
        if not isinstance(so, dict):
            errs.append(f"{prefix}.state_outcomes must be dict")
        else:
            for sk, sv in so.items():
                if not isinstance(sk, str) or not isinstance(sv, list):
                    errs.append(f"{prefix}.state_outcomes[{sk!r}] invalid")
                    break
                if any(not isinstance(it, str) or it not in ("pass", "fail") for it in sv):
                    errs.append(f"{prefix}.state_outcomes[{sk!r}] contains invalid outcome")
                    break
    return errs


def validate_history_data(raw: Any) -> list[str]:
    """이력 JSON 전체 스키마와 엔트리 필드 타입을 엄격히 검사해 오류 목록을 반환한다."""
    if not isinstance(raw, dict):
        return ["root must be dict"]
    errs: list[str] = []
    schema = raw.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        errs.append(f"schema must be int {SCHEMA_VERSION}, got {schema!r}")
    runs = raw.get("runs")
    if not isinstance(runs, list):
        errs.append("runs must be list")
    else:
        for i, r in enumerate(runs):
            if not isinstance(r, dict):
                errs.append(f"runs[{i}] must be dict")
                break
    tests = raw.get("tests")
    if not isinstance(tests, dict):
        errs.append("tests must be dict")
    else:
        for tid, rec in tests.items():
            if not isinstance(tid, str):
                errs.append(f"test key must be str, got {type(tid).__name__}")
                break
            entry_errs = validate_history_entry(rec, tid)
            if entry_errs:
                errs.extend(entry_errs[:3])
                break
    return errs


def _read_and_validate_history_file(history_path: str | Path) -> tuple[dict[str, Any] | None, list[str]]:
    """이력 파일을 읽어 엄격 검증한다. 파일이 없으면 (None, []). 손상/비호환이면 (None, [오류...])."""
    p = Path(history_path)
    if not p.exists():
        return None, []
    if p.is_dir():
        return None, [f"history path is a directory: {p}"]
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as ex:
        return None, [f"invalid JSON: {ex}"]
    errs = validate_history_data(raw)
    if errs:
        return None, errs
    return raw, []


def load_history(history_path: str | Path) -> dict[str, Any]:
    """이력 JSON 을 안전하게 읽는다. 없거나 손상되었으면 빈 이력을 반환하고 잘못된 엔트리는 제외한다."""
    p = Path(history_path)
    if not p.is_file():
        return _empty_history()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return _empty_history()
    if not isinstance(raw, dict):
        return _empty_history()
    schema = raw.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        return _empty_history()
    runs = raw.get("runs")
    tests = raw.get("tests")
    if not isinstance(runs, list) or not isinstance(tests, dict):
        return _empty_history()
    clean_tests: dict[str, dict[str, Any]] = {}
    for tid, rec in tests.items():
        if not isinstance(tid, str) or not isinstance(rec, dict):
            continue
        if validate_history_entry(rec, tid):
            print(f"경고: 우선순위 이력 엔트리 무시(형식 오류): {tid}", file=sys.stderr)
            continue
        norm_tid = _norm_test_id(tid)
        if norm_tid:
            clean_tests[norm_tid] = dict(rec)
    clean_runs = [dict(r) for r in runs if isinstance(r, dict)]
    return {
        "schema": SCHEMA_VERSION,
        "runs": clean_runs,
        "tests": clean_tests,
    }


def _is_known_token(val: Any) -> bool:
    s = str(val or "").strip()
    return bool(s) and s.lower() != "unknown"


def _is_proven_state_transition(pending_fail: str, commit_sha: Any, dirty_fp: Any) -> bool:
    pf_sha, sep, pf_fp = pending_fail.partition(":")
    if not sep:
        return False
    cur_sha = str(commit_sha or "").strip()
    cur_fp = str(dirty_fp or "").strip()
    if not (_is_known_token(pf_sha) and _is_known_token(cur_sha)):
        return False
    if _is_known_token(pf_fp) and _is_known_token(cur_fp):
        return f"{cur_sha}:{cur_fp}" != f"{pf_sha.strip()}:{pf_fp.strip()}"
    return cur_sha != pf_sha.strip()


def _safe_seconds(raw: Any) -> float:
    if isinstance(raw, bool):
        return 0.0
    try:
        val = float(raw)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(val) or val < 0.0:
        return 0.0
    return val


def _is_finite_number(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    try:
        return math.isfinite(float(val))
    except (OverflowError, ValueError, TypeError):
        return False


def _new_test_entry(ts: float) -> dict[str, Any]:
    return {
        "runs": 0,
        "fails": 0,
        "valid_catches": 0,
        "flaky": False,
        "flaky_count": 0,
        "clean_pass_streak": 0,
        "last_outcome": None,
        "last_failed": False,
        "last_state_key": None,
        "last_seen_ts": ts,
        "ewma_seconds": None,
        "ewma_catch_rate": 0.0,
        "first_killers": 0,
        "pending_fail_state": None,
        "state_outcomes": {},
    }


def _normalize_state_outcomes(raw: Any) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[str]] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not isinstance(v, list):
            continue
        items: list[str] = []
        for item in v:
            s = str(item).strip().lower()
            if s in ("pass", "fail") and s not in items:
                items.append(s)
        if items:
            out[k] = items
    return out


def _cap_tests_ring(tests_map: dict[str, dict[str, Any]], max_tests: int) -> dict[str, dict[str, Any]]:
    if max_tests <= 0:
        return {}
    if len(tests_map) <= max_tests:
        return tests_map
    ranked = sorted(
        tests_map.items(),
        key=lambda kv: (
            float(kv[1].get("last_seen_ts") or 0.0),
            int(kv[1].get("valid_catches") or 0),
            int(kv[1].get("runs") or 0),
            kv[0],
        ),
    )
    keep = ranked[-max_tests:]
    return {k: v for k, v in keep}


def record_run(
    history_path: str | Path,
    *,
    commit_sha: str,
    dirty_fp: str,
    tests: dict[str, dict[str, Any]],
    env_error: bool = False,
    first_killer_counts: dict[str, int] | None = None,
    now_ts: float | None = None,
    max_runs: int = MAX_RUNS,
    max_tests: int = MAX_TESTS,
) -> dict[str, Any]:
    """한 번의 테스트 실행 결과를 이력에 누적 기록한다.

    - env_error=True 이면 점수 산정을 완전히 건너뛴다.
    - 'error' · 'skip' 결과는 결함 검출 · 불안정 점수에서 무시한다.
    - 'env'(최초 실패 후 단독 재실행 통과) 결과는 clean_pass_streak 를 0 으로 리셋하며 flaky 해제나 valid_catches 증가를 일으키지 않는다.
    - 기존 파일이 존재하지만 유효한 우선순위 이력 JSON 이 아니면 원본을 덮어쓰지 않고 ValueError 를 발생시킨다.
    - 동일 state_key (commit_sha:dirty_fp) 에서 pass/fail 이 모두 관측되면 flaky=True 로 표시한다.
    - flaky 상태인 테스트가 반전·실패 없이 FLAKY_CLEAR_STREAK 회 연속 pass 하면 이력(flaky_count·state_outcomes)을 보존한 채 flaky 플래그를 자동 해제한다.
    - 이전 상태(또는 최초 실패)의 비-flaky 실패 뒤 다른 상태에서 pass 되면 valid_catches 를 1 증가시킨다.
    """
    if env_error:
        return load_history(history_path)

    with _history_file_lock(history_path):
        existing_raw, existing_errs = _read_and_validate_history_file(history_path)
        if existing_errs:
            raise ValueError(
                f"refusing to overwrite invalid priority history file {history_path}: {'; '.join(existing_errs)}"
            )
        history = _empty_history() if existing_raw is None else {
            "schema": SCHEMA_VERSION,
            "runs": [dict(r) for r in existing_raw["runs"]],
            "tests": {
                _norm_test_id(tid): dict(rec)
                for tid, rec in existing_raw["tests"].items()
                if _norm_test_id(tid)
            },
        }
        ts = float(now_ts) if now_ts is not None else time.time()
        state_key = f"{commit_sha}:{dirty_fp}"
        tests_map: dict[str, dict[str, Any]] = history["tests"]

        scored_total = 0
        scored_failed = 0

        if isinstance(tests, dict):
            for raw_tid, info in tests.items():
                if not isinstance(info, dict):
                    continue
                tid = _norm_test_id(raw_tid)
                if not tid:
                    continue
                outcome = str(info.get("outcome") or "").strip().lower()
                if outcome not in ("pass", "fail", "env"):
                    continue

                seconds = _safe_seconds(info.get("seconds", 0.0))
                sha_str = str(commit_sha or "").strip()
                sha_known = _is_known_token(commit_sha)
                fp_known = _is_known_token(dirty_fp)
                state_known = sha_known and fp_known
                if outcome == "env":
                    entry = tests_map.get(tid)
                    if entry is None:
                        entry = _new_test_entry(ts)
                        tests_map[tid] = entry
                    scored_total += 1
                    entry["clean_pass_streak"] = 0
                    entry["runs"] = int(entry.get("runs") or 0) + 1
                    prev_ewma_s = entry.get("ewma_seconds")
                    if prev_ewma_s is None:
                        entry["ewma_seconds"] = seconds
                    else:
                        entry["ewma_seconds"] = (
                            EWMA_SECONDS_ALPHA * seconds
                            + (1.0 - EWMA_SECONDS_ALPHA) * _safe_seconds(prev_ewma_s)
                        )
                    entry["last_outcome"] = "env"
                    entry["last_failed"] = False
                    entry["last_state_key"] = state_key if state_known else None
                    entry["last_seen_ts"] = ts
                    entry.setdefault("first_killers", 0)
                    continue

                scored_total += 1
                if outcome == "fail":
                    scored_failed += 1

                entry = tests_map.get(tid)
                if entry is None:
                    entry = _new_test_entry(ts)
                    tests_map[tid] = entry

                if not state_known:
                    caught_valid = False
                    state_outcomes = _normalize_state_outcomes(entry.get("state_outcomes"))
                    pending_fail = entry.get("pending_fail_state")
                    if outcome == "fail":
                        entry["clean_pass_streak"] = 0
                        entry["fails"] = int(entry.get("fails") or 0) + 1
                        if sha_known:
                            entry["pending_fail_state"] = f"{sha_str}:unknown"
                    else:
                        if isinstance(pending_fail, str) and pending_fail:
                            pf_outcomes = state_outcomes.get(pending_fail, [])
                            pf_flaky = "pass" in pf_outcomes and "fail" in pf_outcomes
                            if _is_proven_state_transition(pending_fail, commit_sha, dirty_fp) and not pf_flaky:
                                entry["valid_catches"] = int(entry.get("valid_catches") or 0) + 1
                                caught_valid = True
                        entry["pending_fail_state"] = None
                        prev_catch_rate = float(entry.get("ewma_catch_rate") or 0.0)
                        catch_obs = 1.0 if caught_valid else 0.0
                        entry["ewma_catch_rate"] = (
                            EWMA_CATCH_RATE_ALPHA * catch_obs
                            + (1.0 - EWMA_CATCH_RATE_ALPHA) * prev_catch_rate
                        )
                    entry["runs"] = int(entry.get("runs") or 0) + 1
                    prev_ewma_s = entry.get("ewma_seconds")
                    if prev_ewma_s is None:
                        entry["ewma_seconds"] = seconds
                    else:
                        entry["ewma_seconds"] = (
                            EWMA_SECONDS_ALPHA * seconds
                            + (1.0 - EWMA_SECONDS_ALPHA) * _safe_seconds(prev_ewma_s)
                        )
                    entry["last_outcome"] = outcome
                    entry["last_failed"] = outcome == "fail"
                    entry["last_state_key"] = None
                    entry["last_seen_ts"] = ts
                    entry.setdefault("first_killers", 0)
                    continue

                state_outcomes = _normalize_state_outcomes(entry.get("state_outcomes"))
                prev_outcomes = list(state_outcomes.get(state_key, []))
                already_flaky_on_state = "pass" in prev_outcomes and "fail" in prev_outcomes

                cur_outcomes = list(prev_outcomes)
                if outcome not in cur_outcomes:
                    cur_outcomes.append(outcome)
                if state_key in state_outcomes:
                    del state_outcomes[state_key]
                state_outcomes[state_key] = cur_outcomes
                while len(state_outcomes) > MAX_STATE_OUTCOMES_PER_TEST:
                    oldest_key = next(iter(state_outcomes))
                    del state_outcomes[oldest_key]
                entry["state_outcomes"] = state_outcomes

                is_flaky_on_state = "pass" in cur_outcomes and "fail" in cur_outcomes
                prev_last_state = entry.get("last_state_key")
                prev_last_outcome = entry.get("last_outcome")

                if is_flaky_on_state:
                    entry["flaky"] = True
                    entry["clean_pass_streak"] = 0
                    if (not already_flaky_on_state) or (
                        prev_last_state == state_key
                        and prev_last_outcome in ("pass", "fail")
                        and prev_last_outcome != outcome
                    ):
                        entry["flaky_count"] = int(entry.get("flaky_count") or 0) + 1
                    if entry.get("pending_fail_state") in (state_key, f"{sha_str}:unknown"):
                        entry["pending_fail_state"] = None
                elif outcome == "fail":
                    entry["clean_pass_streak"] = 0
                else:
                    streak = int(entry.get("clean_pass_streak") or 0) + 1
                    entry["clean_pass_streak"] = streak
                    if bool(entry.get("flaky")) and streak >= FLAKY_CLEAR_STREAK:
                        entry["flaky"] = False
                        entry["flaky_cleared_ts"] = ts

                caught_valid = False
                pending_fail = entry.get("pending_fail_state")
                if outcome == "fail":
                    if not is_flaky_on_state:
                        entry["pending_fail_state"] = state_key
                    elif pending_fail == state_key:
                        entry["pending_fail_state"] = None
                else:
                    if isinstance(pending_fail, str) and pending_fail:
                        pf_outcomes = state_outcomes.get(pending_fail, [])
                        pf_flaky = "pass" in pf_outcomes and "fail" in pf_outcomes
                        if _is_proven_state_transition(pending_fail, commit_sha, dirty_fp) and not pf_flaky:
                            entry["valid_catches"] = int(entry.get("valid_catches") or 0) + 1
                            caught_valid = True
                        entry["pending_fail_state"] = None

                entry["runs"] = int(entry.get("runs") or 0) + 1
                if outcome == "fail":
                    entry["fails"] = int(entry.get("fails") or 0) + 1

                prev_ewma_s = entry.get("ewma_seconds")
                if prev_ewma_s is None:
                    entry["ewma_seconds"] = seconds
                else:
                    entry["ewma_seconds"] = (
                        EWMA_SECONDS_ALPHA * seconds
                        + (1.0 - EWMA_SECONDS_ALPHA) * _safe_seconds(prev_ewma_s)
                    )

                prev_catch_rate = float(entry.get("ewma_catch_rate") or 0.0)
                catch_obs = 1.0 if caught_valid else 0.0
                entry["ewma_catch_rate"] = (
                    EWMA_CATCH_RATE_ALPHA * catch_obs
                    + (1.0 - EWMA_CATCH_RATE_ALPHA) * prev_catch_rate
                )

                entry["last_outcome"] = outcome
                entry["last_failed"] = outcome == "fail"
                entry["last_state_key"] = state_key
                entry["last_seen_ts"] = ts
                entry.setdefault("first_killers", 0)

        merged_fk = False
        if isinstance(first_killer_counts, dict):
            for raw_fk_tid, raw_cnt in first_killer_counts.items():
                if isinstance(raw_cnt, bool) or not isinstance(raw_cnt, int) or raw_cnt <= 0:
                    continue
                fk_tid = _norm_test_id(raw_fk_tid)
                if not fk_tid:
                    continue
                target_tid = fk_tid
                if target_tid not in tests_map:
                    alt = _to_junit_equivalent_id(fk_tid)
                    if alt in tests_map:
                        target_tid = alt
                entry = tests_map.get(target_tid)
                if entry is None:
                    entry = _new_test_entry(ts)
                    tests_map[target_tid] = entry
                entry["first_killers"] = int(entry.get("first_killers") or 0) + raw_cnt
                entry["last_seen_ts"] = max(float(entry.get("last_seen_ts") or 0.0), ts)
                merged_fk = True

        if scored_total == 0 and not merged_fk:
            return history

        if scored_total > 0:
            history["runs"].append({
                "ts": ts,
                "commit_sha": str(commit_sha),
                "dirty_fp": str(dirty_fp),
                "state_key": state_key,
                "scored": scored_total,
                "failed": scored_failed,
            })
            if max_runs > 0 and len(history["runs"]) > max_runs:
                history["runs"] = history["runs"][-max_runs:]
            elif max_runs <= 0:
                history["runs"] = []

        history["tests"] = _cap_tests_ring(tests_map, max_tests)
        post_errs = validate_history_data(history)
        if post_errs:
            raise ValueError(
                f"refusing to write invalid priority history file {history_path}: {'; '.join(post_errs)}"
            )
        _atomic_write_json(Path(history_path), history)
        return history


def _normalize_changed_files(changed_files: list[str] | None) -> list[str]:
    if not changed_files:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in changed_files:
        if not isinstance(raw, str):
            continue
        norm = _norm_test_id(raw).strip("/")
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _prepare_changed_tokens(changed_files: list[str] | None) -> list[tuple[str, str, str, str]]:
    """변경 파일 목록에서 (norm_path, dotted_no_ext, basename, stem) 튜플 목록을 추출한다."""
    if not changed_files:
        return []
    out: list[tuple[str, str, str, str]] = []
    for raw in changed_files:
        if not isinstance(raw, str):
            continue
        norm = raw.strip().replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        norm = norm.strip("/")
        if not norm:
            continue
        low = norm.lower()
        base = low.rsplit("/", 1)[-1]
        no_ext = low.rsplit(".", 1)[0] if "." in base else low
        stem = base.rsplit(".", 1)[0] if "." in base else base
        dotted = no_ext.replace("/", ".")
        out.append((low, dotted, base, stem))
    return out


def _matches_changed_files(test_id: str, changed_tokens: list[tuple[str, str, str, str]]) -> bool:
    if not changed_tokens:
        return False
    norm_tid = _norm_test_id(test_id).lower()
    if not norm_tid:
        return False
    tid_head = norm_tid.split("::", 1)[0]
    tid_base = tid_head.rsplit("/", 1)[-1]
    tid_head_no_ext = tid_head[:-3] if tid_head.endswith(".py") else tid_head
    tid_base_no_ext = tid_base[:-3] if tid_base.endswith(".py") else tid_base
    for norm_path, dotted, basename, stem in changed_tokens:
        if tid_head == norm_path or tid_head.endswith("/" + norm_path):
            return True
        if dotted and (tid_head == dotted or tid_head.startswith(dotted + ".") or tid_head.endswith("." + dotted)):
            return True
        if basename and tid_base == basename:
            return True
        if stem and stem not in _GENERIC_STEMS:
            pat = rf"(?:^|[/_.-]){re.escape(stem)}(?:$|[/_.-])"
            if re.search(pat, tid_head_no_ext) or re.search(pat, tid_base_no_ext):
                return True
    return False


def _first_killer_rate(entry: dict[str, Any]) -> float:
    try:
        fk = max(0, int(entry.get("first_killers") or 0))
        if fk <= 0:
            return 0.0
        runs = max(1, int(entry.get("runs") or 0))
        rate = float(fk) / float(fk + runs)
        return rate if math.isfinite(rate) else 0.0
    except (OverflowError, ValueError, TypeError):
        return 0.0


def compute_priority_plan(
    history_path: str | Path,
    *,
    changed_files: list[str] | None = None,
    top_ratio: float = DEFAULT_TOP_RATIO,
    min_catches: int = 1,
    max_tier2: int | None = None,
) -> dict[str, Any]:
    """이력과 변경 파일 목록을 바탕으로 3단계(Tier 1/2/3) 실행 우선순위 계획을 계산한다."""
    history = load_history(history_path)
    tests_map: dict[str, dict[str, Any]] = history["tests"]
    norm_changed = _normalize_changed_files(changed_files)
    changed_tokens = _prepare_changed_tokens(norm_changed)

    flaky_ids = sorted(tid for tid, e in tests_map.items() if e.get("flaky") is True)

    tier1_pairs: list[tuple[float, str]] = []
    tier1_set: set[str] = set()
    for tid, entry in tests_map.items():
        if (entry.get("last_failed") is True) or _matches_changed_files(tid, changed_tokens):
            sec = _safe_seconds(entry.get("ewma_seconds", 0.0))
            tier1_pairs.append((sec, tid))
            tier1_set.add(tid)
    tier1_pairs.sort(key=lambda pair: (pair[0], pair[1]))
    tier1_ids = [tid for _, tid in tier1_pairs]

    eligible: list[tuple[float, float, str]] = []
    scores_map: dict[str, float] = {}
    for tid, entry in tests_map.items():
        if tid in tier1_set:
            continue
        if entry.get("flaky") is True:
            continue
        catches = int(entry.get("valid_catches") or 0)
        if catches < min_catches:
            continue
        try:
            ewma_catch_rate = max(0.0, float(entry.get("ewma_catch_rate") or 0.0))
        except (OverflowError, ValueError, TypeError):
            ewma_catch_rate = 0.0
        if not math.isfinite(ewma_catch_rate):
            ewma_catch_rate = 0.0
        fk_rate = _first_killer_rate(entry)
        ewma_sec = _safe_seconds(entry.get("ewma_seconds", 0.0))
        cost = max(ewma_sec, MIN_COST_SECONDS)
        score = (ewma_catch_rate + FIRST_KILLER_WEIGHT * fk_rate) / cost
        scores_map[tid] = round(score, 6)
        eligible.append((score, ewma_sec, tid))

    eligible.sort(key=lambda item: (-item[0], item[1], item[2]))

    tier2_ids: list[str] = []
    if eligible:
        ratio = max(0.0, float(top_ratio))
        take = max(1, math.ceil(len(eligible) * ratio))
        if max_tier2 is not None:
            take = min(take, max(0, int(max_tier2)))
        tier2_ids = [tid for _, _, tid in eligible[:take]]

    priority_ids = [*tier1_ids, *tier2_ids]
    return {
        "priority_ids": priority_ids,
        "tier1_ids": tier1_ids,
        "tier2_ids": tier2_ids,
        "changed_files": norm_changed,
        "flaky_ids": flaky_ids,
        "stats": {
            "total_tracked": len(tests_map),
            "runs_recorded": len(history["runs"]),
            "tier1_count": len(tier1_ids),
            "tier2_count": len(tier2_ids),
            "eligible_tier2_count": len(eligible),
            "flaky_count": len(flaky_ids),
            "scores": scores_map,
        },
    }


def write_priority_plan(
    plan_path: str | Path,
    history_path: str | Path,
    **kw: Any,
) -> bool:
    """우선순위 계획을 원자적으로 JSON 저장한다. priority_ids 와 changed_files 가 모두 비어 있으면 쓰지 않고 False."""
    plan = compute_priority_plan(history_path, **kw)
    if not plan["priority_ids"] and not plan.get("changed_files"):
        return False
    _atomic_write_json(Path(plan_path), plan)
    return True


_OUTCOME_RANK = {"pass": 0, "skip": 1, "error": 2, "fail": 3}


def parse_junit_outcomes(xml_path: str | Path) -> dict[str, dict[str, Any]]:
    """JUnit XML 보고서에서 testcase 별 결과(pass|fail|skip|error)와 실행 시간(seconds)을 추출한다."""
    p = Path(xml_path)
    if not p.is_file():
        return {}
    try:
        root = ET.parse(p).getroot()
    except (OSError, ET.ParseError, ValueError):
        return {}
    outcomes: dict[str, dict[str, Any]] = {}
    for tc in root.iter("testcase"):
        classname = (tc.attrib.get("classname") or "").strip()
        name = (tc.attrib.get("name") or "").strip()
        if classname and name:
            tid = f"{classname}::{name}"
        elif name:
            tid = name
        elif classname:
            tid = classname
        else:
            continue
        if tc.find("failure") is not None:
            outcome = "fail"
        elif tc.find("error") is not None:
            outcome = "error"
        elif tc.find("skipped") is not None:
            outcome = "skip"
        else:
            outcome = "pass"
        sec = _safe_seconds(tc.attrib.get("time", 0.0))
        prev = outcomes.get(tid)
        if prev is None:
            outcomes[tid] = {"outcome": outcome, "seconds": sec}
        else:
            if _OUTCOME_RANK[outcome] > _OUTCOME_RANK[prev["outcome"]]:
                prev["outcome"] = outcome
            prev["seconds"] = float(prev["seconds"]) + sec
    return outcomes


def record_junit(
    history_path: str | Path,
    xml_path: str | Path,
    *,
    commit_sha: str,
    dirty_fp: str,
    env_error: bool = False,
    first_killer_counts: dict[str, int] | None = None,
    now_ts: float | None = None,
    max_runs: int = MAX_RUNS,
    max_tests: int = MAX_TESTS,
) -> bool:
    """JUnit XML 보고서를 파싱해 우선순위 이력에 기록한다. 기록할 결과가 없으면 False."""
    outcomes = parse_junit_outcomes(xml_path)
    if not outcomes and not first_killer_counts:
        return False
    record_run(
        history_path,
        commit_sha=commit_sha,
        dirty_fp=dirty_fp,
        tests=outcomes,
        env_error=env_error,
        first_killer_counts=first_killer_counts,
        now_ts=now_ts,
        max_runs=max_runs,
        max_tests=max_tests,
    )
    return True


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    ap = argparse.ArgumentParser(description="테스트 실행 우선순위 이력 조회 · 계획 산출 도구")
    ap.add_argument(
        "--history",
        default="",
        help="이력 JSON 경로 (생략 시 하네스 캐시 루트 기본 경로)",
    )
    sub = ap.add_subparsers(dest="subcommand", required=True)

    st = sub.add_parser("status", help="누적 테스트 우선순위 이력 요약 조회")
    st.add_argument("--json", action="store_true", dest="as_json", help="JSON 형식으로 출력")

    pl = sub.add_parser("plan", help="현재 이력 기준 3단계 우선순위 계획 산출")
    pl.add_argument("--changed", nargs="*", default=[], action="extend", help="변경된 파일 경로 목록")
    pl.add_argument("--top-ratio", type=float, default=DEFAULT_TOP_RATIO, help=f"Tier 2 승격 비율 (기본 {DEFAULT_TOP_RATIO})")
    pl.add_argument("--min-catches", type=int, default=1, help="Tier 2 최소 유효 결함 검출 횟수 (기본 1)")
    pl.add_argument("--max-tier2", type=int, default=None, help="Tier 2 최대 항목 수")
    pl.add_argument("--json", action="store_true", dest="as_json", help="JSON 형식으로 출력")

    rn = sub.add_parser("run", help="선택(opt-in): 우선순위 순서로 빠른 실패 테스트 실행")
    rn.add_argument("--changed", nargs="*", default=[], action="extend", help="변경된 파일 경로 목록")
    rn.add_argument("--top-ratio", type=float, default=DEFAULT_TOP_RATIO, help=f"Tier 2 승격 비율 (기본 {DEFAULT_TOP_RATIO})")
    rn.add_argument("--min-catches", type=int, default=1, help="Tier 2 최소 유효 결함 검출 횟수 (기본 1)")
    rn.add_argument("--max-tier2", type=int, default=None, help="Tier 2 최대 항목 수")
    rn.add_argument("-x", "--exitfirst", action="store_true", help="첫 실패 시 즉시 중단 (maxfail=1)")
    rn.add_argument("--maxfail", type=int, default=None, help="지정 횟수 실패 시 중단 (기본 1, 0 이하이면 끔)")
    rn.add_argument("runner_args", nargs=argparse.REMAINDER, help="테스트 실행기에 넘길 추가 인자 (예: -- tests/unit)")

    args = ap.parse_args(argv)
    hist_path = Path(args.history) if args.history else default_history_path(ROOT)

    if args.subcommand == "status":
        hist = load_history(hist_path)
        tests_map = hist["tests"]
        flaky = sorted(tid for tid, e in tests_map.items() if e.get("flaky") is True)
        last_failed = sorted(tid for tid, e in tests_map.items() if e.get("last_failed") is True)
        top_catches = sorted(
            (
                {
                    "id": tid,
                    "valid_catches": int(e.get("valid_catches") or 0),
                    "runs": int(e.get("runs") or 0),
                    "ewma_seconds": round(_safe_seconds(e.get("ewma_seconds", 0.0)), 4),
                    "first_killers": int(e.get("first_killers") or 0),
                }
                for tid, e in tests_map.items()
                if int(e.get("valid_catches") or 0) > 0 and e.get("flaky") is not True
            ),
            key=lambda x: (-x["valid_catches"], x["ewma_seconds"], x["id"]),
        )[:10]
        summary = {
            "history_path": str(hist_path),
            "exists": hist_path.is_file(),
            "runs_recorded": len(hist["runs"]),
            "total_tracked": len(tests_map),
            "last_failed_count": len(last_failed),
            "flaky_count": len(flaky),
            "flaky_ids": flaky,
            "top_catchers": top_catches,
        }
        if args.as_json:
            print(json.dumps(summary, indent=2, ensure_ascii=False))
        else:
            print(f"이력 파일: {hist_path} ({'존재' if summary['exists'] else '없음'})")
            print(
                f"기록 실행: {summary['runs_recorded']}회 · 추적 테스트: {summary['total_tracked']}개 · "
                f"직전 실패: {summary['last_failed_count']}개 · 불안정(flaky): {summary['flaky_count']}개"
            )
            for item in top_catches:
                print(
                    f"  - {item['id']} (유효 검출 {item['valid_catches']}회, "
                    f"실행 {item['runs']}회, 평균 {item['ewma_seconds']:.3f}s)"
                )
        return 0

    if args.subcommand == "plan":
        plan = compute_priority_plan(
            hist_path,
            changed_files=args.changed,
            top_ratio=args.top_ratio,
            min_catches=args.min_catches,
            max_tier2=args.max_tier2,
        )
        if args.as_json:
            print(json.dumps(plan, indent=2, ensure_ascii=False))
        else:
            s = plan["stats"]
            print(
                f"우선순위 계획: 전체 우선 {len(plan['priority_ids'])}개 "
                f"(Tier 1: {s['tier1_count']}, Tier 2: {s['tier2_count']}, flaky 제외: {s['flaky_count']})"
            )
            for tid in plan["tier1_ids"]:
                print(f"  [T1] {tid}")
            for tid in plan["tier2_ids"]:
                sc = s["scores"].get(tid, 0.0)
                print(f"  [T2] {tid} (score={sc:.4f})")
        return 0

    if args.subcommand == "run":
        try:
            from adapter_loader import load_adapter
        except ImportError:
            from harness.adapter_loader import load_adapter
        adapter = load_adapter()
        runner_fn = getattr(adapter, "run_priority_tests", None)
        if not callable(runner_fn):
            print("오류: 현재 어댑터가 opt-in 우선순위 테스트 실행(run_priority_tests)을 지원하지 않습니다", file=sys.stderr)
            return 2
        extra_args = list(args.runner_args or [])
        if extra_args and extra_args[0] == "--":
            extra_args = extra_args[1:]
        if args.exitfirst:
            eff_maxfail: int | None = 1
        elif args.maxfail is not None:
            eff_maxfail = args.maxfail if args.maxfail > 0 else None
        else:
            eff_maxfail = 1
        tmp_path: Path | None = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix="harness_test_priority_", suffix=".json")
            os.close(fd)
            tmp_path = Path(tmp_name)
            plan = compute_priority_plan(
                hist_path,
                changed_files=args.changed,
                top_ratio=args.top_ratio,
                min_catches=args.min_catches,
                max_tier2=args.max_tier2,
            )
            _atomic_write_json(tmp_path, plan)
            proc = runner_fn(extra_args, plan_file=tmp_path, cwd=ROOT, maxfail=eff_maxfail)
            if proc.stdout:
                sys.stdout.write(proc.stdout)
            if proc.stderr:
                sys.stderr.write(proc.stderr)
            return int(proc.returncode)
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)

    return 1


if __name__ == "__main__":
    sys.exit(main())
