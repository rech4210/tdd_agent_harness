"""게이트 실행기 (Core): config/gates.toml 의 게이트를 순서대로 돌리고 결과를 기록한다.

Core 는 언어 · 도구를 모른다. 도구 실행과 결과 해석은 어댑터(adapters/<이름>/adapter.py)가 하고,
Core 는 정규화된 결과에 판정 규칙(임계값, 분기 없는 파일 처리, 등가 제외 집계, SKIP)을 적용한다.

모델 호출 없음. 판정은 전부 결정적인 스크립트와 도구가 한다 (원칙 P5).
에이전트의 보고서가 아니라 이 실행기가 쓴 reports/gate_report.json 이 병합 판단의 근거다.

사용:
  python harness/run_gates.py --role implementer --base main
  python harness/run_gates.py --role implementer --base main --only G0,G1,G2
  python harness/run_gates.py ... --keep-going     # 실패해도 끝까지 (진단용)
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import inspect
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

sys.dont_write_bytecode = True

from adapter_loader import load_adapter
try:
    import live_runs
except Exception:  # 보기 전용 기록이 판정을 막지 않는다 (WO-H251)
    live_runs = None  # type: ignore[assignment]
try:
    import test_priority
except Exception:  # 우선순위 기록 · 계획은 실패해도 판정을 막지 않는다 (WO-H291)
    test_priority = None  # type: ignore[assignment]
try:
    import mutation_summary
except Exception:  # 생존 변이 유형 요약 실패가 판정을 막지 않는다 (WO-H318)
    mutation_summary = None  # type: ignore[assignment]
from events import current_base_tag_record, log_event, now_utc, read_events, review_scope, wo_test_lock_indices
from evidence import check_dirty
from arch import check_architecture
from paths import ARCHITECTURE, GATES, ROOT, SLICES, cache_root, is_cache_excluded_doc
from test_meaning import (
    _norm_nodeid_base,
    build_report as build_per_test_report,
    check_admission,
    check_admission_base_already_contains_tests,
    count_new_tests_since,
    resolve_admission_base,
    validate_mutation_report,
)
from traceability import check_traceability

try:
    from events import ledger_root
except ImportError:
    def ledger_root(root: Path = ROOT) -> Path:
        return root

REPORT = ROOT / "reports" / "gate_report.json"
RUNS = ROOT / "reports" / "runs"  # 실행마다 사본. 재시도 횟수 · 첫 통과 여부의 원천
PER_TEST_REPORT_REL = "reports/test_mutation.json"

ADAPTER = load_adapter()

# gates.toml [env]: 모든 게이트 하위 프로세스에 강제로 넘기는 환경변수.
# 예: TZ 를 서비스 시간대와 다르게 고정해, 실행 기계의 현지 시간대에 기대는 코드를 드러낸다
GATE_ENV: dict[str, str] = {}
FULL_NOTICE = ("GT 를 슬라이스 범위 없이 돌립니다(릴리스 기준) — 명세의 모든 요구를 보고 deferred 를 허용하지 않습니다."
               " 슬라이스 범위로 판정하려면 --slice <ID> (config/slices.toml)")
LAST_MUTATION: dict | None = None
LAST_MUTATION_STAGING: str | None = None
LAST_G6_TIMEOUT_MUTANTS: list[str] | None = None
LAST_G6_TIMEOUT_MUTANTS_TOTAL: int | None = None
LAST_G6_TIMEOUT_RECHECK: dict | None = None
LAST_PER_TEST: dict | None = None
LAST_ADMISSION: dict | None = None
LAST_GT_ADMISSION: dict | None = None
LAST_G6_ADMISSION: dict | None = None
LAST_G6_REUSE: str | None = None
LAST_G6_INCREMENTAL: dict | None = None
LAST_G6_SURVIVED_RECORDS: list[dict] | None = None
LAST_G6_SURVIVED_SUMMARY: dict | None = None
LAST_MUTATION_SURVIVED_SUMMARY: dict | None = None
LAST_G6_COST_DIAGNOSTICS: dict | None = None
LAST_RUN_ENV_ERROR: bool = False


def _is_ga_empty_only_failure(detail: str) -> bool:
    """GA 출력 JSON 의 violations 가 빈 배정 안내 정확히 1건일 때만 True."""
    decoder = json.JSONDecoder()
    idx = detail.find("{")
    while idx != -1:
        try:
            obj, _ = decoder.raw_decode(detail, idx)
        except ValueError:
            idx = detail.find("{", idx + 1)
            continue
        if isinstance(obj, dict) and obj.get("gate") == "GA" and isinstance(obj.get("violations"), list):
            viols = obj["violations"]
            return len(viols) == 1 and isinstance(viols[0], str) and "에 슬라이스 배정이 없다" in viols[0]
        idx = detail.find("{", idx + 1)
    return False


def _decode_proc_bytes(raw: bytes | str | None) -> str:
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace").lstrip("\ufeff")
    if b"\x00" in raw and len(raw) >= 4:
        odd_zeros = sum(1 for i in range(1, len(raw), 2) if raw[i] == 0)
        even_zeros = sum(1 for i in range(0, len(raw), 2) if raw[i] == 0)
        if odd_zeros / (len(raw) // 2) >= 0.3 and odd_zeros > even_zeros:
            return raw.decode("utf-16-le", errors="replace").lstrip("\ufeff").replace("\x00", "")
    return raw.decode("utf-8", errors="replace")


def _is_protected_report(path_str: str) -> bool:
    try:
        p = (ROOT / path_str).resolve()
        gate_rep = (ROOT / "reports" / "gate_report.json").resolve()
        runs_dir = (ROOT / "reports" / "runs").resolve()
        return p == gate_rep or p == runs_dir or p.is_relative_to(runs_dir)
    except Exception:
        return False


def proc_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    env = {**os.environ, **GATE_ENV, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    # 기본 판정 게이트는 외부 환경변수로 우선순위 재정렬이 유입되지 않도록 차단한다 (WO-H291)
    env.pop("HARNESS_TEST_PRIORITY_FILE", None)
    if extra_env:
        env.update(extra_env)
    return env


def resolve(cmd: list[str]) -> list[str]:
    """C9: Core 자신의 스크립트(harness/*.py)는 Core 를 돌리는 인터프리터로 실행한다. 나머지는 어댑터가 푼다."""
    if len(cmd) > 1 and cmd[0] == "python" and cmd[1].replace("\\", "/").startswith("harness/"):
        return [sys.executable, "-B", *cmd[1:]]
    return ADAPTER.resolve_command(cmd)


def run_capture_full(
    cmd: list[str],
    cwd: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, str]:
    """종료 코드와 출력 전체(stdout + stderr)를 잘라내지 않고 반환한다."""
    work_dir = cwd or ROOT
    name = cmd[0] if cmd else "?"
    try:
        cmd = resolve(cmd)
        name = cmd[0]
        env = proc_env(extra_env)
        if extra_env and extra_env.get("HARNESS_TEST_PRIORITY_FILE"):
            prep_env = getattr(ADAPTER, "prepare_command_env", None)
            if callable(prep_env):
                try:
                    updated = prep_env(cmd, env)
                    if isinstance(updated, dict):
                        env = updated
                except Exception:
                    pass
        p = subprocess.run(cmd, cwd=work_dir, capture_output=True, env=env)
    except OSError as e:
        # WO-H196 F2: 실행하지 못하면 트레이스백으로 실행 전체를 죽이지 않고 그 게이트만 실패시킨다 (127 = 명령 없음).
        # 호출자(변이 게이트 등)는 127 을 '판정 불가' 로 다룬다 — 남은 산출물로 통과시키지 않는다
        try:
            cwd_ok = work_dir.is_dir()
        except OSError:
            cwd_ok = False
        what = "도구 없음" if isinstance(e, FileNotFoundError) and cwd_ok else "실행 불가"
        return 127, f"{what}: {name} ({type(e).__name__}: {e}) — 도구 설치 상태는 python harness/doctor.py"
    out_s = _decode_proc_bytes(p.stdout)
    err_s = _decode_proc_bytes(p.stderr)
    sep = "\n" if out_s and err_s and not out_s.endswith("\n") else ""
    return p.returncode, out_s + sep + err_s


def run(
    cmd: list[str],
    cwd: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, str]:
    rc, combined = run_capture_full(cmd, cwd, extra_env=extra_env)
    tail = combined.strip().splitlines()[-30:]
    return rc, "\n".join(tail)


_DEFAULT_RUN = run


def run_full(cmd: list[str], cwd: Path | None = None) -> str:
    """출력 전체가 필요할 때 (run 은 마지막 30줄만 남긴다)."""
    work_dir = cwd or ROOT
    p = subprocess.run(
        resolve(cmd), cwd=work_dir, capture_output=True,
        env=proc_env(),
    )
    return _decode_proc_bytes(p.stdout)


def coverage_gate(gate: dict) -> tuple[bool, str]:
    path = ROOT / gate["report"]
    if not path.exists():
        return False, f"커버리지 보고서 없음: {gate['report']} (G2 가 먼저 돌아야 한다 — 단독으로 볼 때는 --only G2,G3)"
    files = ADAPTER.read_coverage(path)  # 정규화: {파일: branches_total · branches_covered · lines_total · lines_covered}
    lines, ok = [], True
    for prefix, minimum in gate["min_branch_percent"].items():
        total = covered = stmts = run_stmts = 0
        matched = False
        pref_boundary = prefix.rstrip("/") + "/"
        for name, data in files.items():
            if name == prefix or name.startswith(pref_boundary):
                matched = True
                total += data["branches_total"]
                covered += data["branches_covered"]
                stmts += data["lines_total"]
                run_stmts += data["lines_covered"]
        if not matched:
            ok = False
            lines.append(f"{prefix}: 측정 기록 없음 (파일이 없거나 import 되지 않음) → 실패")
            continue
        if total == 0:
            # 분기가 없는 파일(Enum, 예외 정의 등)은 줄 커버리지로 판정한다. 0줄이면 실패
            if stmts == 0:
                ok = False
                lines.append(f"{prefix}: 분기 0개 · 문장 0개 → 실패")
                continue
            pct = 100.0 * run_stmts / stmts
            passed = pct >= minimum
            ok &= passed
            lines.append(f"{prefix}: 분기 없음, 줄 {pct:.1f}% (기준 {minimum}%) {'통과' if passed else '실패'}")
            continue
        pct = 100.0 * covered / total
        passed = pct >= minimum
        ok &= passed
        lines.append(f"{prefix}: {pct:.1f}% (기준 {minimum}%) {'통과' if passed else '실패'}")
    if "min_function_percent" in gate:
        for prefix, minimum in gate["min_function_percent"].items():
            pref_boundary = prefix.rstrip("/") + "/"
            matched = [(n, d) for n, d in files.items() if n == prefix or n.startswith(pref_boundary)]
            if not matched:
                ok = False
                lines.append(f"{prefix}: 측정 기록 없음 (파일이 없거나 import 되지 않음) → 실패")
                continue
            missing = [n for n, d in matched if "functions_total" not in d]
            if missing:
                ok = False
                lines.append(f"{prefix}: 함수 측정 없음 ({', '.join(missing)}) → 실패")
                continue
            funcs = [d["functions_total"] for _, d in matched]
            if sum(funcs) == 0:
                ok = False
                lines.append(f"{prefix}: 함수 측정 없음 → 실패")
                continue
            f_total = sum(funcs)
            f_cov = sum(d.get("functions_covered", 0) for _, d in matched)
            pct = 100.0 * f_cov / f_total
            passed = pct >= minimum
            ok &= passed
            lines.append(f"{prefix}: 함수 {pct:.1f}% (기준 {minimum}%) {'통과' if passed else '실패'}")
            excluded_fns = []
            for _, d in matched:
                for fn_name in d.get("functions_excluded", []):
                    if fn_name not in excluded_fns:
                        excluded_fns.append(fn_name)
            if excluded_fns:
                lines.append(f"제외로 측정 안 된 함수: {', '.join(excluded_fns)}")
    return ok, "\n".join(lines)


def architecture_gate(gate: dict) -> tuple[bool, str]:
    """K8: 어댑터가 소스에서 사실(import · 사용 이름 · 동적 접근)을 추출하고, Core 가 설정의 레이어 규칙을 적용한다.
    게이트 설정의 키(only_layers, never_import_from, checks 등)는 architecture.toml 의 값을 덮어쓴다 (슬라이스 범위)."""
    if not ARCHITECTURE.exists():
        return False, f"아키텍처 설정 없음: {ARCHITECTURE.relative_to(ROOT).as_posix()}"
    cfg = tomllib.loads(ARCHITECTURE.read_text(encoding="utf-8"))["architecture"]
    cfg = {**cfg, **{k: v for k, v in gate.items() if k in {"only_layers", "never_import_from", "checks"}}}
    src = ROOT / gate.get("src", "src")
    pkg = src / cfg["package"]
    if not pkg.is_dir():
        return False, f"소스 패키지 없음: {pkg.relative_to(ROOT).as_posix()} (Red 상태라면 정상)"
    tops = {d.name for d in pkg.iterdir() if d.is_dir() and not d.name.startswith(("_", "."))}
    ok, bad = check_architecture(cfg, ADAPTER.import_graph(src), tops)
    detail = f"위반 {len(bad)}건" + ("\n" + "\n".join(bad[:30]) if bad else "")
    if not ok:
        # WO-H196 F3: 어디를 고치는지 — 레이어 규칙은 사람 소유 설정이다
        detail += "\n안내: 레이어 · 허용 import 규칙은 config/architecture.toml (사람 소유, H10)"
    return ok, detail


import contextlib


@contextlib.contextmanager
def _g6_machine_lock(meta: dict | None = None):
    """같은 기계에서 여러 변이 판정(G6)이 겹쳐 돌지 않도록 직렬화한다 (WO-H219 HW-33 · WO-H224 HW-44)."""
    env_lock = os.environ.get("HARNESS_G6_LOCK_FILE", "").strip()
    lock_path = Path(env_lock) if env_lock else (Path(tempfile.gettempdir()) / "agent-harness-g6.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    f = open(lock_path, "a+b")
    locked = False
    announced = False
    running_meta_path: Path | None = None
    wait_msg = "알림: 같은 기계에서 다른 변이 판정(G6)이 실행 중입니다 — 끝날 때까지 기다립니다..."
    try:
        if sys.platform == "win32":
            import msvcrt

            try:
                f.seek(0, os.SEEK_END)
                if f.tell() == 0:
                    f.write(b"\0")
                    f.flush()
            except OSError:
                pass
            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if not announced:
                        print(wait_msg, file=sys.stderr, flush=True)
                        announced = True
                    time.sleep(0.15)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError:
                    if not announced:
                        print(wait_msg, file=sys.stderr, flush=True)
                        announced = True
                    time.sleep(0.15)
        if meta is not None:
            try:
                target_path = cache_root(ROOT) / "g6_running.json"
                target_path.parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "wo": str(meta.get("wo") or ""),
                    "slice": str(meta.get("slice") or ""),
                    "target_sha": str(meta.get("target_sha") or ""),
                    "pid": os.getpid(),
                    "started_at": now_utc(),
                }
                tmp_path = target_path.with_name(f".g6_running.{os.getpid()}.tmp")
                tmp_path.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                    newline="\n",
                )
                os.replace(tmp_path, target_path)
                running_meta_path = target_path
            except OSError:
                running_meta_path = None
        yield
    finally:
        if running_meta_path is not None:
            try:
                running_meta_path.unlink(missing_ok=True)
            except OSError:
                pass
        if locked:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        f.close()


def _collect_assertionless_warnings(gate: dict) -> list[str]:
    """어댑터가 단언 없는 테스트 검사를 지원하면 비차단 경고 목록을 수집한다 (WO-H219 HW-32)."""
    fn = getattr(ADAPTER, "check_assertionless_tests", None)
    if not callable(fn):
        return []
    try:
        scope = gate.get("_admission_test_scope") or None
        modules = gate.get("modules") or None
        sig = inspect.signature(fn)
        params = list(sig.parameters.values())
        has_var_pos = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        pos_params = [
            p
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if has_var_pos or len(pos_params) >= 3:
            res = fn(ROOT, scope, modules)
        elif len(pos_params) == 2:
            if "modules" in sig.parameters or has_var_kw:
                res = fn(ROOT, scope, modules=modules)
            else:
                res = fn(ROOT, scope)
        elif "test_scope" in sig.parameters or has_var_kw:
            res = fn(ROOT, test_scope=scope)
        else:
            res = fn(ROOT)
    except Exception:
        return []
    if not isinstance(res, (list, tuple)):
        return []
    return [w for w in res if isinstance(w, str) and w]


def _resolve_slice_risk(sl: dict, wo: str, slice_id: str = "") -> str | None:
    """원장 wo_class 의 최신 위험도를 우선 해석하고, 없을 때만 슬라이스 선언 risk 로 폴백한다 (WO-H219 HW-31 · B3)."""
    sl_wo = sl.get("wo").strip() if isinstance(sl, dict) and isinstance(sl.get("wo"), str) else ""
    wo_id = (wo or "").strip() or sl_wo or (slice_id or "").strip()
    if wo_id:
        try:
            events = read_events(skip_corrupt=True)
        except Exception:
            events = []
        latest: str | None = None
        for ev in events:
            if not isinstance(ev, dict) or ev.get("kind") != "wo_class" or ev.get("wo") != wo_id:
                continue
            ev_r = ev.get("risk")
            if isinstance(ev_r, str):
                norm = ev_r.strip().lower()
                if norm in {"low", "medium", "high"}:
                    latest = norm
        if latest is not None:
            return latest
    raw = sl.get("risk") if isinstance(sl, dict) else None
    if isinstance(raw, str):
        norm = raw.strip().lower()
        if norm in {"low", "medium", "high"}:
            return norm
    return None


def _collect_test_id_warnings(gate: dict, *, mutants_dir: Path | None = None) -> list[str]:
    fn = getattr(ADAPTER, "check_mutation_test_ids", None)
    if not callable(fn):
        return []
    try:
        scope = gate.get("_admission_test_scope")
        res = fn(ROOT, test_scope=scope if isinstance(scope, list) else None, mutants_dir=mutants_dir)
    except Exception:
        return []
    if not isinstance(res, (list, tuple)):
        return []
    return [w for w in res if isinstance(w, str) and w]


def _file_lf_sha256(path: Path) -> str | None:
    try:
        data = path.read_bytes().replace(b"\r\n", b"\n")
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()


def _collect_stale_warnings(wo: str, role: str, base_sha: str) -> list[str]:
    """구현자 실행 시 기준 태그 불일치 · 재잠금 전 예비 구현/지시서 해시 변경을 경고한다 (WO-H216 HW-26)."""
    if role != "implementer" or not wo:
        return []
    try:
        events = read_events(skip_corrupt=True)
    except Exception:
        return []
    warnings: list[str] = []
    rec = current_base_tag_record(events, wo)
    if rec is not None and isinstance(rec.get("sha"), str) and rec["sha"].strip():
        rec_sha = rec["sha"].strip()
        if rec_sha != base_sha:
            tag_name = str(rec.get("tag") or "").strip()
            warnings.append(
                f"경고: 최신 기준 태그 {tag_name} ({rec_sha[:10]}) 와 실행 --base ({base_sha[:10]}) 가 다릅니다"
            )
    wo_locks = wo_test_lock_indices(events, wo)
    if wo_locks:
        last_lock_idx = wo_locks[-1]
        last_lock_ev = events[last_lock_idx]
        spec_before = any(
            isinstance(e, dict)
            and e.get("kind") == "model_usage"
            and e.get("wo") == wo
            and e.get("role") == "implementer"
            and e.get("speculative") is True
            for e in events[:last_lock_idx]
        )
        newer_usage = any(
            isinstance(e, dict)
            and e.get("kind") == "model_usage"
            and e.get("wo") == wo
            and e.get("role") == "implementer"
            for e in events[last_lock_idx + 1 :]
        )
        spec_stale = spec_before and not newer_usage
        hash_changed = False
        cur_lock_hash = last_lock_ev.get("wo_hash") if isinstance(last_lock_ev, dict) else None
        if isinstance(cur_lock_hash, str) and cur_lock_hash:
            if len(wo_locks) >= 2:
                prev_ev = events[wo_locks[-2]]
                prev_hash = prev_ev.get("wo_hash") if isinstance(prev_ev, dict) else None
                if isinstance(prev_hash, str) and prev_hash and prev_hash != cur_lock_hash:
                    hash_changed = True
            wo_path = ROOT / "work_orders" / f"{wo}.md"
            if wo_path.is_file():
                cur_wo_hash = _file_lf_sha256(wo_path)
                if cur_wo_hash and cur_wo_hash != cur_lock_hash:
                    hash_changed = True
        if spec_stale and hash_changed:
            warnings.append(
                "경고: 재잠금 전 예비 구현(model_usage speculative) 이후 새 기록이 없고 작업 지시서 해시(wo_hash)도 바뀌었습니다"
            )
        elif spec_stale:
            warnings.append(
                "경고: 재잠금 전 예비 구현(model_usage speculative) 이후 새 model_usage 기록이 없습니다"
            )
        elif hash_changed:
            warnings.append(
                "경고: 재잠금 전·후 작업 지시서 해시(wo_hash)가 변경되었습니다 — 구현 재확인이 필요합니다"
            )
    return warnings


def _resolve_slice_dep_closed_sha(
    slice_id: str,
    sl: dict,
    slices_all: dict,
    gates_doc: dict,
    base_sha: str,
    test_scope,
) -> str:
    """슬라이스의 선행 closed 태그 단일 기준 SHA 를 반환한다(없거나 병합/부모 기준이면 빈 문자열)."""
    if not slice_id or not isinstance(sl, dict) or not sl.get("depends"):
        return ""
    dep_b, dep_s, dep_e = resolve_admission_base(
        ROOT,
        explicit_opt="",
        slice_id=slice_id,
        sl={k: v for k, v in sl.items() if k != "admission_base"},
        slices_dict=slices_all,
        gates_doc=gates_doc,
        lock_commit=base_sha,
        test_scope=test_scope,
    )
    if (
        dep_e is None
        and isinstance(dep_b, str)
        and dep_b.strip()
        and str(dep_s or "").startswith("dep_closed_tag:")
    ):
        return dep_b.strip().lower()
    return ""


def traceability_gate(gate: dict) -> tuple[bool, str]:
    """SDD 통합: 명세의 요구 ID ↔ 테스트 머리말 guards 양방향 대조, 가정 승격 검사 + 새 테스트 함수 ID 입장 검사 (1-A 1단계)."""
    global LAST_ADMISSION, LAST_GT_ADMISSION
    LAST_ADMISSION = None
    LAST_GT_ADMISSION = None
    ok, bad, notes = check_traceability(gate, ROOT)
    lines = bad[:40] + notes

    gt_base_raw = str(gate.get("_gt_admission_base") or "").strip()
    gt_base_src = str(gate.get("_gt_admission_source") or "args.base")
    if gt_base_raw:
        if gate.get("_gt_admission_err"):
            err_s = str(gate["_gt_admission_err"])
            LAST_ADMISSION = {"stage": "GT", "base_sha": None, "base_source": gt_base_src, "error": err_s, "passed": False}
            LAST_GT_ADMISSION = dict(LAST_ADMISSION)
            lines.append(f"[새 테스트 입장(GT)] 기준 해석 실패: {err_s}")
            return False, (f"위반 {len(bad) + 1}건\n" + "\n".join(lines))
        adm_rc, adm_doc, adm_sum = check_admission(
            ROOT,
            gt_base_raw,
            report_path=None,
            require_basis=False,
            test_scope=gate.get("_admission_test_scope") or None,
        )
        raw_new = adm_doc.get("new_tests", []) if isinstance(adm_doc, dict) else []
        new_test_items = [
            {
                "test": str(it.get("test") or "").strip(),
                "ids": list(it.get("ids") or []) if isinstance(it.get("ids"), list) else [],
                "basis": it.get("basis"),
                "anchors": list(it.get("anchors") or []) if isinstance(it.get("anchors"), list) else [],
                "basis_detail": str(it.get("basis_detail") or ""),
            }
            for it in raw_new
            if isinstance(it, dict) and str(it.get("test") or "").strip()
        ]
        new_test_ids = [it["test"] for it in new_test_items]
        new_cnt = len(raw_new)
        gt_blocked = False
        if gate.get("_gt_role") == "implementer" and bool(gate.get("_gt_slice")) and new_cnt == 0:
            gt_scope = gate.get("_admission_test_scope") or None
            prior_gt_cnt, prior_gt_base = _prior_gt_new_tests(
                str(gate.get("_gt_slice") or ""),
                str(gate.get("_gt_wo") or ""),
                gt_base_src,
                test_scope=gt_scope,
            )
            if prior_gt_cnt > 0:
                mm_msg = (
                    f"[새 테스트 입장(GT)] 기준 {gt_base_raw} ({gt_base_src}) 불일치: "
                    f"앞선 GT(기준 {prior_gt_base[:10] or '?'})에서는 새 테스트 {prior_gt_cnt}개가 있었으나 "
                    f"구현 판정 GT 기준에서는 0개로 계산되었습니다 — --admission-base <시험 작성 전 커밋> 을 명시하세요"
                )
                LAST_ADMISSION = {
                    "stage": "GT",
                    "base_sha": gt_base_raw,
                    "base_source": gt_base_src,
                    "new_tests_count": 0,
                    "new_test_ids": [],
                    "new_tests": [],
                    "prior_gt_new_tests": prior_gt_cnt,
                    "error": mm_msg,
                    "passed": False,
                }
                LAST_GT_ADMISSION = dict(LAST_ADMISSION)
                ok = False
                lines.append(mm_msg)
                bad = [*bad, mm_msg]
                gt_blocked = True
            else:
                already, test_commit = check_admission_base_already_contains_tests(
                    ROOT, gt_base_raw, test_scope=gt_scope
                )
                dep_closed_sha = str(gate.get("_dep_closed_base_sha") or "").strip().lower()
                is_dep_closed_explicit = (
                    bool(dep_closed_sha)
                    and gt_base_src.startswith("explicit:")
                    and gt_base_raw.strip().lower() == dep_closed_sha
                )
                if already and (
                    gt_base_src.startswith("dep_closed_merge:")
                    or (gt_base_src.startswith("explicit:") and not is_dep_closed_explicit)
                    or (
                        gt_base_src.startswith("lock_parent:")
                        and test_commit == gt_base_raw
                        and subprocess.run(
                            ["git", "rev-parse", "-q", "--verify", f"{gt_base_raw}^1^{{commit}}"],
                            cwd=ROOT,
                            capture_output=True,
                        ).returncode == 0
                    )
                ):
                    alr_msg = (
                        f"[새 테스트 입장(GT)] 입장 기준 {gt_base_raw[:10]} ({gt_base_src}) 에 "
                        f"범위 안 테스트 파일이 이미 모두 있습니다 — 확인: "
                        f"git merge-base --is-ancestor {gt_base_raw[:10]} {test_commit or 'HEAD'}; "
                        f"시험 작성 전 커밋을 --admission-base 로 명시하세요"
                    )
                    LAST_ADMISSION = {
                        "stage": "GT",
                        "base_sha": gt_base_raw,
                        "base_source": gt_base_src,
                        "new_tests_count": 0,
                        "new_test_ids": [],
                        "new_tests": [],
                        "error": alr_msg,
                        "passed": False,
                    }
                    LAST_GT_ADMISSION = dict(LAST_ADMISSION)
                    ok = False
                    lines.append(alr_msg)
                    bad = [*bad, alr_msg]
                    gt_blocked = True
        if not gt_blocked:
            LAST_ADMISSION = {
                "stage": "GT",
                "base_sha": gt_base_raw,
                "base_source": gt_base_src,
                "new_tests_count": new_cnt,
                "new_test_ids": new_test_ids,
                "new_tests": new_test_items,
                "passed": adm_rc == 0,
            }
            LAST_GT_ADMISSION = dict(LAST_ADMISSION)
            lines.append(
                f"[새 테스트 입장(GT)] 기준 {gt_base_raw} ({gt_base_src}), 새 테스트 {new_cnt}개 — {'통과' if adm_rc == 0 else '실패'}"
            )
            if adm_rc != 0:
                ok = False
                lines.append(adm_sum)
                bad = [*bad, adm_sum]
    id_warnings = _collect_test_id_warnings(gate)
    if id_warnings:
        lines.extend(id_warnings)
    assert_warnings = _collect_assertionless_warnings(gate)
    if assert_warnings:
        lines.extend(assert_warnings)
    return ok, (f"위반 {len(bad)}건" + ("\n" + "\n".join(lines) if lines else ""))


def _valid_per_test_rel(path_str: str) -> bool:
    raw = path_str.strip().replace("\\", "/")
    if not raw or raw.startswith("/") or raw.endswith("/") or ":" in raw.split("/", 1)[0]:
        return False
    parts = [p for p in raw.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return False
    if _is_protected_report(raw):
        return False
    try:
        root_res = ROOT.resolve()
        resolved = (ROOT / raw).resolve()
        if resolved == root_res or not resolved.is_relative_to(root_res):
            return False
        if resolved.exists() and resolved.is_dir():
            return False
        # reports 폴더 자체이거나 판정·원장·실행 기록의 상위 경로이면 거부 (r1 F01)
        protected_targets = [
            (ROOT / "reports").resolve(),
            (ROOT / "reports" / "gate_report.json").resolve(),
            (ROOT / "reports" / "runs").resolve(),
            (ROOT / "reports" / "events.jsonl").resolve(),
            (ROOT / "reports" / "decisions.md").resolve(),
        ]
        for pt in protected_targets:
            if resolved == pt or pt.is_relative_to(resolved):
                return False
        return True
    except Exception:
        return False


def resolve_slice_mutation_config(
    slice_id: str, sl: dict, adapter: object, gate: dict | None = None
) -> tuple[dict | None, str, str | None]:
    """슬라이스 선언에서 자동 도출한 변이 설정과 명시 mutation_config 를 병합한다 (WO-H208)."""
    if not isinstance(sl, dict):
        return None, "", f"config/slices.toml [slice.{slice_id}] 가 테이블이 아닙니다"

    if "files" in sl:
        f_val = sl["files"]
        if not isinstance(f_val, list) or not all(isinstance(x, str) and x.strip() for x in f_val):
            src = f"config/slices.toml [slice.{slice_id}].files"
            return None, src, f"{src} 는 비어 있지 않은 문자열 목록이어야 합니다"

    if "tests" in sl:
        t_val = sl["tests"]
        if not isinstance(t_val, list) or not all(isinstance(x, str) and x.strip() for x in t_val):
            src = f"config/slices.toml [slice.{slice_id}].tests"
            return None, src, f"{src} 는 비어 있지 않은 문자열 목록이어야 합니다"

    if "override" in sl:
        o_val = sl["override"]
        if not isinstance(o_val, dict) or not all(isinstance(v, dict) for v in o_val.values()):
            src = f"config/slices.toml [slice.{slice_id}].override"
            return None, src, f"{src} 및 하위 게이트 절은 테이블이어야 합니다"

    derive_fn = getattr(adapter, "derive_slice_mutation_config", None)
    derived_raw: object = {}
    if callable(derive_fn):
        eff_gate = None if "mutation_config" in sl else gate
        try:
            sig = inspect.signature(derive_fn)
            accepts_gate = (
                "gate" in sig.parameters
                or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in sig.parameters.values()
                )
            )
        except (TypeError, ValueError):
            accepts_gate = False
        derived_raw = derive_fn(sl, gate=eff_gate) if accepts_gate else derive_fn(sl)
    derived = dict(derived_raw) if isinstance(derived_raw, dict) else {}

    if "mutation_config" in sl:
        explicit = sl["mutation_config"]
        base_src = f"config/slices.toml [slice.{slice_id}].mutation_config"
        if not isinstance(explicit, dict):
            return None, base_src, f"{base_src} 가 테이블이 아닙니다"
        merged = {**derived, **explicit}
        used_derived = any(k not in explicit for k in derived)
        src = f"{base_src} (+ 슬라이스 자동 도출)" if used_derived else base_src
        return merged, src, None

    if derived:
        return derived, f"config/slices.toml [slice.{slice_id}] (자동 도출)", None
    return None, "", None


def _resolve_slice_test_scope(sl: dict, adapter: object) -> list[str] | None:
    """슬라이스 선언에서 입장 검사 테스트 범위를 도출한다 (WO-H214 A3 · R2-6)."""
    if not isinstance(sl, dict) or not sl:
        return None
    derive_fn = getattr(adapter, "derive_slice_test_scope", None)
    if callable(derive_fn):
        raw = derive_fn(sl)
    else:
        t_val = sl.get("tests")
        raw = [x.strip() for x in t_val if isinstance(x, str) and x.strip()] if isinstance(t_val, list) else []
    if isinstance(raw, (list, tuple, set)):
        cleaned = [str(x).strip() for x in raw if isinstance(x, str) and str(x).strip()]
        return cleaned or None
    return None


def _last_tests_review(events: list[dict], wo: str, slice_id: str = "") -> tuple[int, dict | None]:
    """원장에서 해당 WO/슬라이스의 마지막 테스트 범위 검토 이벤트와 인덱스를 반환한다."""
    lock_indices = wo_test_lock_indices(events, wo)
    last_tests_idx = -1
    last_tests_ev: dict | None = None
    for idx, e in enumerate(events):
        if not isinstance(e, dict) or e.get("kind") != "review_run" or e.get("wo") != wo:
            continue
        if review_scope(events, idx, wo, lock_indices, slice_id=slice_id or None) == "tests":
            last_tests_idx = idx
            last_tests_ev = e
    return last_tests_idx, last_tests_ev


def _determine_implementer_purpose(wo: str, only: set[str], role: str, slice_id: str = "") -> tuple[str, bool]:
    """구현자 실행의 purpose(self_check | speculative | verdict)와 예비 판정 여부를 결정한다 (WO-H214 B9 · R2-1 · R5-4 · R5-5 · R6-2)."""
    default_purpose = "self_check" if only else "verdict"
    if role != "implementer" or not wo:
        return default_purpose, False
    try:
        events = read_events(skip_corrupt=True)
    except Exception:
        return "speculative", True
    lock_indices = wo_test_lock_indices(events, wo)
    last_tests_idx, last_tests_ev = _last_tests_review(events, wo, slice_id)
    if (
        last_tests_ev is None
        or not (type(last_tests_ev.get("contract_defects")) is int and last_tests_ev.get("contract_defects") == 0)
        or not any(li > last_tests_idx for li in lock_indices)
    ):
        return "speculative", True
    return default_purpose, False


def _is_reports_path(rel: str) -> bool:
    """경로가 reports/ 하위(또는 reports 자체)인지 판별한다. 앞 공백은 유지하고 ./ 만 반복 제거 (WO-H214 R5-1)."""
    norm = rel.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.rstrip("/")
    return norm == "reports" or norm.startswith("reports/")


def _adapter_source_suffixes() -> tuple[str, ...]:
    """어댑터가 선언한 소스 파일 확장자 목록을 소문자 튜플로 반환한다 (WO-H214 R6-6)."""
    fn = getattr(ADAPTER, "source_suffixes", None)
    raw: object = ()
    if callable(fn):
        try:
            raw = fn()
        except Exception:
            raw = ()
    else:
        raw = getattr(ADAPTER, "SOURCE_SUFFIXES", ())
    if isinstance(raw, (list, tuple, set, frozenset)):
        return tuple(s.lower() for s in raw if isinstance(s, str) and s)
    return ()


def _adapter_cache_ignore_names() -> set[str]:
    """캐시 키의 무시 파일 검사에서 건너뛸 도구 캐시 폴더 이름 집합을 반환한다 (WO-H214 R6-6)."""
    names: set[str] = {".git", ".harness-cache", "node_modules"}
    fn = getattr(ADAPTER, "cache_ignore_names", None)
    if callable(fn):
        try:
            raw = fn()
        except Exception:
            raw = None
        if isinstance(raw, (list, tuple, set, frozenset)):
            for s in raw:
                if isinstance(s, str):
                    cleaned = s.strip().strip("/")
                    if cleaned:
                        names.add(cleaned)
    return names


def _cached_raw_matches_run(raw: dict, run_summary: dict | None) -> bool:
    """캐시된 테스트별 변이 원자료가 이번 변이 실행의 변이 집합 · 잡힌 집합과 일치하는지 검증한다 (WO-H214 R6-6 · S3)."""
    raw_tests = raw.get("tests")
    raw_mutants = raw.get("mutants")
    if not isinstance(raw_tests, dict) or not isinstance(raw_mutants, dict) or not raw_tests or not raw_mutants:
        return False
    if run_summary is None:
        return False
    run_all = set(run_summary.get("all_mutants") or ())
    run_detected = set(run_summary.get("detected_mutants") or ())
    if set(raw_mutants.keys()) != run_all:
        return False
    raw_detected = {
        mid for mid, minfo in raw_mutants.items() if isinstance(minfo, dict) and minfo.get("status") == "detected"
    }
    return raw_detected == run_detected


def _compute_g6_cache_key(gate: dict) -> tuple[str | None, str | None]:
    """입장용 테스트별 변이 원자료(pt_raw) 재사용 키를 계산한다. 캐시 비활성 · 미커밋 변경 시 (None, None), git 오류 시 (None, 사유) (WO-H214 A5 · R5-1)."""
    if gate.get("_no_g6_cache") or not gate.get("_g6_admission_enabled"):
        return None, None
    try:
        p = subprocess.run(
            ["git", "-c", "core.quotepath=false", "status", "--porcelain", "-z"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        return None, f"git status 실패 ({type(exc).__name__}: {exc})"
    if p.returncode != 0:
        err_lines = (p.stderr or p.stdout or "").strip().splitlines()
        tail = err_lines[-1] if err_lines else f"exit {p.returncode}"
        return None, f"git status 실패 ({tail})"

    dirty_paths: set[str] = set()
    toks = p.stdout.split("\0")
    ti = 0
    while ti < len(toks):
        tok = toks[ti]
        if not tok:
            ti += 1
            continue
        if len(tok) >= 4:
            xy = tok[:2]
            p1 = tok[3:]
            dirty_paths.add(p1)
            if ("R" in xy or "C" in xy) and ti + 1 < len(toks):
                p2 = toks[ti + 1]
                dirty_paths.add(p2)
                ti += 2
                continue
        ti += 1

    for dp in dirty_paths:
        if not _is_reports_path(dp):
            return None, None

    try:
        p_flags = subprocess.run(
            ["git", "-c", "core.quotepath=false", "ls-files", "-v", "-z"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        return None, f"git ls-files 실패 ({type(exc).__name__}: {exc})"
    if p_flags.returncode != 0:
        err_lines = (p_flags.stderr or p_flags.stdout or "").strip().splitlines()
        tail = err_lines[-1] if err_lines else f"exit {p_flags.returncode}"
        return None, f"git ls-files 실패 ({tail})"

    for entry in p_flags.stdout.split("\0"):
        if len(entry) >= 3 and entry[1] == " ":
            tag = entry[0]
            fpath = entry[2:]
            if not _is_reports_path(fpath) and (tag in ("S", "s") or tag.islower()):
                return None, None

    inject_cfg = gate.get("inject_tool_config")
    isolated = bool(isinstance(inject_cfg, dict) and inject_cfg)

    def _call_unexp(fn):
        try:
            sig = inspect.signature(fn)
            if "isolated" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                return fn(ROOT, isolated=isolated)
        except (TypeError, ValueError):
            pass
        return fn(ROOT)

    unexp_fn = getattr(ADAPTER, "has_unexpected_ignored_files", None)
    if callable(unexp_fn):
        try:
            unexp_res = _call_unexp(unexp_fn)
        except Exception as exc:
            return None, f"무시 파일 검사 실패 ({type(exc).__name__}: {exc})"
        if unexp_res is None:
            return None, "무시 파일 검사 실패"
        if unexp_res:
            find_fn = getattr(ADAPTER, "find_unexpected_ignored_file", None)
            bad_ig = None
            if callable(find_fn):
                try:
                    bad_ig = _call_unexp(find_fn)
                except Exception:
                    bad_ig = None
            if isinstance(bad_ig, str) and bad_ig.strip():
                return None, f"예상 밖의 무시 파일: {bad_ig.strip()}"
            return None, "예상 밖의 무시 파일"
    else:
        source_suffixes = _adapter_source_suffixes()
        if source_suffixes:
            try:
                p_ign = subprocess.run(
                    ["git", "-c", "core.quotepath=false", "ls-files", "-z", "--others", "--ignored", "--exclude-standard"],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except OSError as exc:
                return None, f"git ls-files 실패 ({type(exc).__name__}: {exc})"
            if p_ign.returncode != 0:
                err_lines = (p_ign.stderr or p_ign.stdout or "").strip().splitlines()
                tail = err_lines[-1] if err_lines else f"exit {p_ign.returncode}"
                return None, f"git ls-files 실패 ({tail})"

            ignore_names = _adapter_cache_ignore_names()
            for ig_path in p_ign.stdout.split("\0"):
                if not ig_path or _is_reports_path(ig_path):
                    continue
                norm_ig = ig_path.replace("\\", "/")
                parts = [p for p in norm_ig.split("/") if p and p != "."]
                if any(p in ignore_names for p in parts):
                    continue
                if norm_ig.lower().endswith(source_suffixes):
                    return None, None

    try:
        p_tree = subprocess.run(
            ["git", "-c", "core.quotepath=false", "ls-tree", "-r", "-z", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        return None, f"git ls-tree 실패 ({type(exc).__name__}: {exc})"
    if p_tree.returncode != 0:
        err_lines = (p_tree.stderr or p_tree.stdout or "").strip().splitlines()
        tail = err_lines[-1] if err_lines else f"exit {p_tree.returncode}"
        return None, f"git ls-tree 실패 ({tail})"

    tree_entries: list[tuple[str, str, str]] = []
    for entry in p_tree.stdout.split("\0"):
        if not entry:
            continue
        header, sep, path = entry.partition("\t")
        if not sep:
            continue
        hdr_parts = header.split()
        if len(hdr_parts) != 3:
            continue
        mode, _otype, obj_hash = hdr_parts
        if _is_reports_path(path) or is_cache_excluded_doc(path):
            continue
        tree_entries.append((path, mode, obj_hash))
    tree_entries.sort()

    h = hashlib.sha256()
    h.update(b"SECTION:git_tree\0")
    for path, mode, obj_hash in tree_entries:
        h.update(path.encode("utf-8"))
        h.update(b"\0")
        h.update(mode.encode("ascii"))
        h.update(b"\0")
        h.update(obj_hash.encode("ascii"))
        h.update(b"\0")

    cfg_obj = gate.get("inject_tool_config") or gate.get("expected_tool_config") or {}
    cfg_json = json.dumps(cfg_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    h.update(b"SECTION:cfg\0")
    h.update(cfg_json.encode("utf-8"))
    h.update(b"\0")

    cache_id = ""
    cache_id_fn = getattr(ADAPTER, "cache_identity", None)
    if callable(cache_id_fn):
        try:
            raw_id = cache_id_fn()
            if isinstance(raw_id, str):
                cache_id = raw_id
        except Exception:
            cache_id = ""

    rt_id: str | None = ""
    rt_id_fn = getattr(ADAPTER, "runtime_cache_identity", None)
    if callable(rt_id_fn):
        try:
            rt_id = rt_id_fn(ROOT, GATE_ENV, gate)
        except Exception:
            rt_id = None
        if rt_id is None:
            return None, "실행 환경 지문 확인 실패"

    meta_obj = {
        "cache_schema": 4,
        "admission_base": str(gate.get("_g6_admission_base") or ""),
        "test_scope": list(gate.get("_admission_test_scope") or []),
        "per_test_explicit": bool(gate.get("per_test_explicit")),
        "per_test_file": str(gate.get("per_test_file", PER_TEST_REPORT_REL)).replace("\\", "/"),
        "per_test_slice": str(gate.get("per_test_slice") or ""),
        "focus_new_tests": sorted(str(x) for x in (gate.get("per_test_focus_new_tests") or [])),
        "per_test": gate.get("per_test"),
        "run": gate.get("run"),
        "stats": gate.get("stats"),
        "stats_file": gate.get("stats_file"),
        "equivalent_rules": list(gate.get("equivalent_rules") or []),
        "gate_env": dict(sorted(GATE_ENV.items())),
        "cache_identity": cache_id,
        "runtime_identity": rt_id,
        "python_version": sys.version,
    }
    h.update(b"SECTION:meta\0")
    h.update(json.dumps(meta_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return h.hexdigest(), None


def _prior_gt_new_tests(
    slice_id: str,
    wo: str,
    adm_src: str = "",
    test_scope: list[str] | None = None,
) -> tuple[int, str]:
    """현재 실행 또는 이전 events.jsonl 에서 같은 슬라이스/WO 의 GT 가 확인한 양수 신규 테스트 중 해당 GT 기준 시점 대비 현재 저장소에 여전히 존재하는 증거를 조회한다 (1-A 추가 · 맹검 r2 R2-01 · r3 R3-01 · r4 R4-01 · r5 R5-01)."""
    # 사용자가 --admission-base 또는 slices.toml admission_base 로 잠금 전 기준을 명시한 경우 그 기준의 계산(0개 포함)을 따른다 (R3-01 가 · R4-02)
    if str(adm_src or "").startswith("explicit:"):
        return 0, ""

    since_cache: dict[str, int | None] = {}

    def _effective_count(cnt: int, gt_base: str) -> int:
        if cnt <= 0:
            return 0
        clean_gt = (gt_base or "").strip()
        if not clean_gt:
            return cnt
        if clean_gt not in since_cache:
            since_cache[clean_gt] = count_new_tests_since(ROOT, clean_gt, test_scope=test_scope)
        rem = since_cache[clean_gt]
        return cnt if rem is None else rem

    max_cnt = 0
    first_pos_base = ""
    if isinstance(LAST_GT_ADMISSION, dict):
        cur_base = str(LAST_GT_ADMISSION.get("base_sha") or "")
        cur_cnt = _effective_count(
            int(LAST_GT_ADMISSION.get("new_tests_count") or 0),
            cur_base,
        )
        if cur_cnt > 0:
            max_cnt = cur_cnt
            first_pos_base = cur_base
    try:
        evs = read_events()
    except Exception:
        return max_cnt, first_pos_base
    for ev in evs:
        if not isinstance(ev, dict) or ev.get("kind") != "gate_run":
            continue
        ev_slice = str(ev.get("slice") or "")
        ev_wo = str(ev.get("wo") or "")
        matched = (bool(slice_id) and ev_slice == slice_id) or (
            bool(wo) and ev_wo == wo and (not ev_slice or not slice_id or ev_slice == slice_id)
        )
        if not matched:
            continue
        raw_cnt = ev.get("gt_new_tests")
        if raw_cnt is None:
            continue
        try:
            cnt = int(raw_cnt)
        except (TypeError, ValueError):
            continue
        ev_base = str(ev.get("gt_admission_base") or "")
        eff_cnt = _effective_count(cnt, ev_base)
        if eff_cnt > 0:
            if not first_pos_base:
                first_pos_base = ev_base
            if eff_cnt > max_cnt:
                max_cnt = eff_cnt
    return max_cnt, first_pos_base


def _load_first_killer_map(path_str: str | None) -> dict[str, dict]:
    if not path_str:
        return {}
    p = Path(path_str)
    if not p.is_file():
        return {}
    out: dict[str, dict] = {}
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            m = rec.get("mutant")
            if isinstance(m, str) and m.strip():
                out[m.strip()] = rec
    return out


_RUN_FILE_SEQ_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{6}Z_[^_]+_.+?)-(\d+)$")


def _run_file_sort_key(path: Path) -> tuple[str, int, str]:
    """같은 초에 저장된 실행 파일(<base>.json, <base>-2.json, ..., <base>-10.json)을 생성 순서대로 정렬한다."""
    stem = path.stem
    m = _RUN_FILE_SEQ_RE.match(stem)
    if m:
        seq = int(m.group(2))
        if seq >= 2:
            return (m.group(1), seq, stem)
    return (stem, 1, stem)


def _load_prior_survived_index(runs_dir: Path) -> dict[tuple[str, str, str], dict]:
    """이전 실행 기록(reports/runs/*.json)에서 의심 변이(suspicious)가 0건인 G6 생존 변이 이력을 색인한다."""
    index: dict[tuple[str, str, str], dict] = {}
    try:
        if not runs_dir.is_dir():
            return index
        run_files = sorted(runs_dir.glob("*.json"), key=_run_file_sort_key)
    except OSError:
        return index
    for rf in run_files:
        try:
            raw = rf.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "survived_records" not in raw:
            continue
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(doc, dict):
            continue
        gates = doc.get("gates")
        if not isinstance(gates, list):
            continue
        g6 = next((g for g in gates if isinstance(g, dict) and g.get("id") == "G6"), None)
        if g6 is None:
            continue
        mut = g6.get("mutation")
        if not isinstance(mut, dict):
            continue
        if "suspicious" in mut and not (type(mut["suspicious"]) is int and mut["suspicious"] == 0):
            continue
        raw_recs = g6.get("survived_records")
        if not isinstance(raw_recs, list):
            continue
        wo = str(doc.get("wo") or "").strip()
        ts = str(doc.get("started") or doc.get("started_at") or rf.stem)[:19].rstrip("_")
        run_label = f"{wo}({ts})" if wo else ts
        run_counts: dict[tuple[str, str, str], int] = {}
        run_entries: list[tuple[tuple[str, str, str], str]] = []
        for rec in raw_recs:
            if not isinstance(rec, dict):
                continue
            f = rec.get("file")
            fn = rec.get("func")
            sig = rec.get("change_sig")
            if (
                isinstance(f, str) and f.strip()
                and isinstance(fn, str) and fn.strip()
                and isinstance(sig, str) and sig.strip()
            ):
                key = (f, fn, sig)
                run_counts[key] = run_counts.get(key, 0) + 1
                run_entries.append((key, str(rec.get("func_body_hash") or "")))
        for key, bhash in run_entries:
            index[key] = {
                "run": run_label,
                "func_body_hash": bhash,
                "ambiguous": run_counts[key] > 1,
            }
    return index


def _classify_survived_mutants(
    records: list[dict],
    prior_index: dict[tuple[str, str, str], dict],
) -> tuple[list[dict], list[dict]]:
    """현재 생존 변이 목록을 (새로 볼 것, 이전에도 생존) 두 묶음으로 분류한다. 판정·점수에는 영향을 주지 않는다."""
    new_to_review: list[dict] = []
    seen_before: list[dict] = []
    cur_counts: dict[tuple[str, str, str], int] = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        f = rec.get("file")
        fn = rec.get("func")
        sig = rec.get("change_sig")
        if (
            isinstance(f, str) and f.strip()
            and isinstance(fn, str) and fn.strip()
            and isinstance(sig, str) and sig.strip()
        ):
            key = (f, fn, sig)
            cur_counts[key] = cur_counts.get(key, 0) + 1
    for rec in records:
        if not isinstance(rec, dict):
            continue
        item = dict(rec)
        f = item.get("file")
        fn = item.get("func")
        sig = item.get("change_sig")
        bhash = str(item.get("func_body_hash") or "")
        key = (f, fn, sig) if (
            isinstance(f, str) and f.strip()
            and isinstance(fn, str) and fn.strip()
            and isinstance(sig, str) and sig.strip()
        ) else None
        if key is not None and key in prior_index:
            prev = prior_index[key]
            if prev.get("ambiguous") or cur_counts.get(key, 0) > 1:
                item["status"] = "new"
                item["prev_run"] = None
                new_to_review.append(item)
            else:
                prev_run = str(prev.get("run") or "")
                prev_hash = str(prev.get("func_body_hash") or "")
                if bhash and prev_hash and bhash == prev_hash:
                    item["status"] = "seen_before"
                    item["prev_run"] = prev_run
                    seen_before.append(item)
                else:
                    item["status"] = "body_changed"
                    item["prev_run"] = prev_run
                    new_to_review.append(item)
        else:
            item["status"] = "new"
            item["prev_run"] = None
            new_to_review.append(item)
    return new_to_review, seen_before


def mutation_gate(gate: dict) -> tuple[bool, str]:
    global LAST_MUTATION, LAST_MUTATION_STAGING, LAST_G6_TIMEOUT_MUTANTS, LAST_G6_TIMEOUT_MUTANTS_TOTAL, LAST_G6_TIMEOUT_RECHECK
    global LAST_PER_TEST, LAST_ADMISSION, LAST_G6_ADMISSION, LAST_G6_REUSE, LAST_G6_INCREMENTAL
    global LAST_G6_SURVIVED_RECORDS, LAST_G6_SURVIVED_SUMMARY, LAST_MUTATION_SURVIVED_SUMMARY, LAST_G6_COST_DIAGNOSTICS
    LAST_MUTATION = None
    LAST_MUTATION_STAGING = None
    LAST_G6_TIMEOUT_MUTANTS = None
    LAST_G6_TIMEOUT_MUTANTS_TOTAL = None
    LAST_G6_TIMEOUT_RECHECK = None
    LAST_PER_TEST = None
    LAST_ADMISSION = None
    LAST_G6_REUSE = None
    LAST_G6_INCREMENTAL = None
    LAST_G6_SURVIVED_RECORDS = None
    LAST_G6_SURVIVED_SUMMARY = None
    LAST_MUTATION_SURVIVED_SUMMARY = None
    LAST_G6_COST_DIAGNOSTICS = None
    if gate.get("mutation_config_error"):
        return False, str(gate["mutation_config_error"])
    inject_line = ""
    if gate.get("inject_tool_config"):
        inject_src = str(gate.get("inject_tool_config_source") or "")
        inject_line = f"변이 설정: 슬라이스 주입 ({inject_src})" if inject_src else "변이 설정: 슬라이스 주입"
    elif gate.get("expected_tool_config"):
        mismatch = ADAPTER.mutation_config_mismatch(gate["expected_tool_config"])
        if mismatch:
            source = gate.get("expected_tool_config_source")
            return False, (f"[변이 설정 기준: {source}]\n" if source else "") + mismatch

    def _with_inject(msg: str) -> str:
        return f"{inject_line}\n{msg}" if inject_line else msg

    # HW-39: 입장 사전 검사(pre_doc · per_test_focus_new_tests)를 ADAPTER.run_mutation 전에 실행한다.
    per_test_fn = getattr(ADAPTER, "run_per_test_mutation", None) if gate.get("per_test_enabled") else None
    pre_doc: dict | None = None
    pre_new_list: list = []
    pre_warns: list[str] = []
    test_scope = gate.get("_admission_test_scope") or None
    if gate.get("per_test_enabled") and callable(per_test_fn):
        gate = dict(gate)
        gate.pop("per_test_focus_new_tests", None)
        gate.pop("_first_killer_file", None)
        if gate.get("_g6_admission_enabled"):
            adm_base = gate.get("_g6_admission_base")
            adm_src = str(gate.get("_g6_admission_source") or "")
            adm_err = gate.get("_g6_admission_err")
            if adm_err or not adm_base:
                err_msg = str(adm_err or "잠금 전 기준 커밋을 해석하지 못했습니다")
                LAST_ADMISSION = {
                    "stage": "G6",
                    "base_sha": None,
                    "base_source": adm_src,
                    "error": err_msg,
                    "passed": False,
                }
                LAST_G6_ADMISSION = dict(LAST_ADMISSION)
                return False, _with_inject(f"[새 테스트 입장(G6)] 기준 해석 실패: {err_msg}")

            pre_rc, pre_doc, pre_sum = check_admission(
                ROOT,
                str(adm_base),
                report_path=None,
                require_basis=False,
                test_scope=test_scope,
            )
            pre_viols = pre_doc.get("violations", []) if isinstance(pre_doc, dict) else []
            has_syntax_err = any(isinstance(v, dict) and v.get("kind") == "syntax_error" for v in pre_viols)
            if pre_rc == 2 or has_syntax_err:
                LAST_ADMISSION = {
                    "stage": "G6",
                    "base_sha": str(adm_base),
                    "base_source": adm_src,
                    "error": pre_sum,
                    "passed": False,
                }
                LAST_G6_ADMISSION = dict(LAST_ADMISSION)
                return False, _with_inject(f"[새 테스트 입장(G6)] 기준 {adm_base} ({adm_src}) 사전 검사 실패:\n{pre_sum}")

            pre_new_list = pre_doc.get("new_tests", []) if isinstance(pre_doc, dict) else []
            prior_gt_cnt, prior_gt_base = (
                _prior_gt_new_tests(
                    str(gate.get("per_test_slice") or ""),
                    str(gate.get("_g6_wo") or ""),
                    adm_src,
                    test_scope=test_scope,
                )
                if len(pre_new_list) == 0
                else (0, "")
            )
            if prior_gt_cnt > 0 and len(pre_new_list) == 0:
                mm_msg = (
                    f"[새 테스트 입장(G6)] 기준 {adm_base} ({adm_src}) 불일치: "
                    f"GT(기준 {prior_gt_base[:10] or '?'})에서는 새 테스트 {prior_gt_cnt}개가 있었으나 "
                    f"G6 잠금 전 기준에서는 0개로 계산되었습니다 — --admission-base 로 잠금 전 기준을 명시하세요"
                )
                LAST_ADMISSION = {
                    "stage": "G6",
                    "base_sha": str(adm_base),
                    "base_source": adm_src,
                    "new_tests_count": 0,
                    "prior_gt_new_tests": prior_gt_cnt,
                    "exception_admitted": [],
                    "passed": False,
                }
                LAST_G6_ADMISSION = dict(LAST_ADMISSION)
                return False, _with_inject(mm_msg)

            if len(pre_new_list) == 0:
                already, test_commit = check_admission_base_already_contains_tests(
                    ROOT, str(adm_base), test_scope=test_scope
                )
                if already:
                    verify_cmd = f"git merge-base --is-ancestor {str(adm_base)[:10]} {test_commit or 'HEAD'}"
                    dep_closed_sha = str(gate.get("_dep_closed_base_sha") or "").strip().lower()
                    is_dep_closed_explicit = (
                        bool(dep_closed_sha)
                        and adm_src.startswith("explicit:")
                        and str(adm_base).strip().lower() == dep_closed_sha
                    )
                    if adm_src.startswith("dep_closed_merge:") or (
                        adm_src.startswith("explicit:") and not is_dep_closed_explicit
                    ):
                        LAST_ADMISSION = {
                            "stage": "G6",
                            "base_sha": str(adm_base),
                            "base_source": adm_src,
                            "new_tests_count": 0,
                            "exception_admitted": [],
                            "passed": False,
                        }
                        LAST_G6_ADMISSION = dict(LAST_ADMISSION)
                        return False, _with_inject(
                            f"[새 테스트 입장(G6)] 입장 기준 {str(adm_base)[:10]} ({adm_src}) 에 "
                            f"범위 안 테스트 파일이 이미 모두 있습니다 — 확인: {verify_cmd}; "
                            f"--admission-base 를 명시하세요"
                        )
                    pre_warns.append(
                        f"경고: 입장 기준 {str(adm_base)[:10]} ({adm_src}) 에 "
                        f"범위 안 테스트 파일이 이미 모두 있습니다 — 확인: {verify_cmd}"
                    )

            if not gate.get("per_test_explicit"):
                gate["per_test_focus_new_tests"] = list(pre_doc.get("canonical_new_nodeids", []))

    gate = dict(gate)
    gate["_defer_staging_cleanup"] = True
    cleanup_fn = getattr(ADAPTER, "cleanup_mutation_staging", None)
    try:
        return _mutation_gate_body(gate, _with_inject, inject_line, per_test_fn, pre_doc, pre_new_list, pre_warns, test_scope)
    finally:
        if callable(cleanup_fn):
            try:
                cleanup_fn(gate)
            except Exception:
                pass


def _mutation_gate_body(
    gate: dict,
    _with_inject,
    inject_line: str,
    per_test_fn,
    pre_doc: dict | None,
    pre_new_list: list,
    pre_warns: list[str],
    test_scope,
) -> tuple[bool, str]:
    global LAST_MUTATION, LAST_MUTATION_STAGING, LAST_G6_TIMEOUT_MUTANTS, LAST_G6_TIMEOUT_MUTANTS_TOTAL, LAST_G6_TIMEOUT_RECHECK
    global LAST_PER_TEST, LAST_ADMISSION, LAST_G6_ADMISSION, LAST_G6_REUSE, LAST_G6_INCREMENTAL
    global LAST_G6_SURVIVED_RECORDS, LAST_G6_SURVIVED_SUMMARY, LAST_MUTATION_SURVIVED_SUMMARY, LAST_G6_COST_DIAGNOSTICS, LAST_RUN_ENV_ERROR
    if run is _DEFAULT_RUN:
        gate["_run_full"] = run_capture_full
    else:
        gate.pop("_run_full", None)
    result = ADAPTER.run_mutation(gate, run, GATE_ENV)
    staging_raw = result.get("staging")
    staging_val = staging_raw.strip() if isinstance(staging_raw, str) and staging_raw.strip() else None
    LAST_MUTATION_STAGING = staging_val
    raw_tm = result.get("timeout_mutants")
    raw_tm_total = result.get("timeout_mutants_total")
    timeout_mutants_val: list[str] | None = (
        [x.strip() for x in raw_tm[:50] if isinstance(x, str) and x.strip()]
        if isinstance(raw_tm, list)
        else None
    )
    timeout_mutants_total_val: int | None = (
        raw_tm_total
        if type(raw_tm_total) is int and raw_tm_total >= 0
        else (len(timeout_mutants_val) if timeout_mutants_val is not None else None)
    )
    fallback_raw = result.get("fallback_reason")
    fallback_line = (
        f"실행 환경 폴백: {fallback_raw.strip()}"
        if isinstance(fallback_raw, str) and fallback_raw.strip()
        else ""
    )
    if "error" in result:
        if result.get("env_error") is True:
            LAST_RUN_ENV_ERROR = True
        err_text = result["error"]
        if fallback_line:
            err_text = f"{err_text}\n{fallback_line}"
        return False, _with_inject(err_text)
    inc_info = result.get("incremental")
    if isinstance(inc_info, dict) and type(inc_info.get("reused")) is int and type(inc_info.get("rerun")) is int:
        LAST_G6_INCREMENTAL = {"reused": inc_info["reused"], "rerun": inc_info["rerun"]}
    inc_skip_raw = result.get("incremental_skip_reason")
    inc_skip_line = (
        f"증분 재사용 안 함: {inc_skip_raw.strip()}"
        if isinstance(inc_skip_raw, str) and inc_skip_raw.strip()
        else ""
    )
    fk_file_from_res = result.get("first_killer_file")
    if isinstance(fk_file_from_res, str) and fk_file_from_res.strip():
        gate["_first_killer_file"] = fk_file_from_res.strip()
    s = result["counts"]
    detected = s.get("killed", 0) + s.get("timeout", 0)
    undetected = s.get("survived", 0) + s.get("no_tests", 0)
    suspicious = s.get("suspicious", 0)
    excluded = equivalent_survivors(gate.get("equivalent_rules", []))
    undetected -= len(excluded)
    suspicious_ok_int = type(suspicious) is int
    suspicious_pos = suspicious_ok_int and suspicious > 0
    if suspicious_pos:
        undetected += suspicious
    denom = detected + undetected
    timeout_recheck_info: dict | None = None
    timeout_v = s.get("timeout", 0)
    pre_recheck_timeout_v = timeout_v if type(timeout_v) is int else None
    focus_active_flag = bool(result.get("focus_active") is True)
    killed_v = s.get("killed", 0)
    if (
        type(timeout_v) is int
        and type(killed_v) is int
        and timeout_v > 0
        and denom > 0
        and not suspicious_pos
        and (detected / denom) >= gate["min_score"]
        and (killed_v / denom) < gate["min_score"]
    ):
        recheck_fn = getattr(ADAPTER, "recheck_timeout_mutants", None)
        if callable(recheck_fn):
            recheck = recheck_fn(gate, run_capture_full, GATE_ENV)
            if isinstance(recheck, dict):
                if "error" in recheck:
                    LAST_MUTATION = None
                    if recheck.get("env_error") is True:
                        LAST_RUN_ENV_ERROR = True
                    err_text = recheck["error"]
                    if fallback_line:
                        err_text = f"{err_text}\n{fallback_line}"
                    return False, _with_inject(err_text)
                if isinstance(recheck.get("counts"), dict):
                    s = recheck["counts"]
                    if isinstance(recheck.get("suspicious_detail"), dict):
                        result = {**result, "suspicious_detail": recheck["suspicious_detail"]}
                    detected = s.get("killed", 0) + s.get("timeout", 0)
                    undetected = s.get("survived", 0) + s.get("no_tests", 0)
                    suspicious = s.get("suspicious", 0)
                    excluded = equivalent_survivors(gate.get("equivalent_rules", []))
                    undetected -= len(excluded)
                    suspicious_ok_int = type(suspicious) is int
                    suspicious_pos = suspicious_ok_int and suspicious > 0
                    if suspicious_pos:
                        undetected += suspicious
                    denom = detected + undetected
                    timeout_recheck_info = {
                        k: recheck[k]
                        for k in ("rechecked", "still_timeout", "became_survived", "became_killed")
                        if type(recheck.get(k)) is int
                    }
                    raw_items = recheck.get("items")
                    if isinstance(raw_items, list):
                        timeout_recheck_info["items"] = [
                            {
                                "id": it["id"].strip(),
                                "outcome": it["outcome"].strip(),
                                "seconds": round(max(0.0, float(it["seconds"])), 3),
                            }
                            for it in raw_items[:50]
                            if isinstance(it, dict)
                            and isinstance(it.get("id"), str)
                            and it["id"].strip()
                            and isinstance(it.get("outcome"), str)
                            and it["outcome"].strip()
                            and isinstance(it.get("seconds"), (int, float))
                            and not isinstance(it.get("seconds"), bool)
                            and math.isfinite(float(it["seconds"]))
                        ]
    total = s.get("total", denom)
    counts = {
        "total": total,
        "killed": s.get("killed", 0),
        "survived": s.get("survived", 0),
        "timeout": s.get("timeout", 0),
        "no_tests": s.get("no_tests", 0),
        "excluded": len(excluded),
    }
    if suspicious_pos:
        counts["suspicious"] = suspicious
    # 정수가 아닌 집계(실수 · bool)는 잘라 저장하지 않는다 — 비교 근거로 쓸 수 없으면 집계 없음 (WO-H80 리드 보정, 경계 사례 R01)
    LAST_MUTATION = counts if (suspicious_ok_int and all(type(v) is int for v in counts.values())) else None
    if (
        timeout_mutants_val is None
        and isinstance(timeout_recheck_info, dict)
        and isinstance(timeout_recheck_info.get("items"), list)
    ):
        timeout_mutants_val = [it["id"] for it in timeout_recheck_info["items"][:50]]
        timeout_mutants_total_val = (
            timeout_recheck_info["rechecked"]
            if type(timeout_recheck_info.get("rechecked")) is int
            else len(timeout_mutants_val)
        )
    if timeout_mutants_val is not None:
        LAST_G6_TIMEOUT_MUTANTS = list(timeout_mutants_val)
        LAST_G6_TIMEOUT_MUTANTS_TOTAL = (
            timeout_mutants_total_val
            if type(timeout_mutants_total_val) is int
            else len(timeout_mutants_val)
        )
    if timeout_recheck_info:
        LAST_G6_TIMEOUT_RECHECK = copy.deepcopy(timeout_recheck_info)

    cost_diag_line = ""
    cost_diag_fn = getattr(ADAPTER, "collect_mutation_cost_diagnostics", None)
    if callable(cost_diag_fn):
        recheck_applied_flag = bool(isinstance(timeout_recheck_info, dict))
        post_recheck_timeout_v = (
            s.get("timeout")
            if recheck_applied_flag and type(s.get("timeout")) is int
            else None
        )
        try:
            raw_diag = cost_diag_fn(
                gate,
                focus_active=focus_active_flag,
                incremental=LAST_G6_INCREMENTAL,
                recheck_applied=recheck_applied_flag,
                timeout_before_recheck=pre_recheck_timeout_v,
                timeout_after_recheck=post_recheck_timeout_v,
            )
            if not isinstance(raw_diag, dict):
                raise ValueError("비용 진단 반환값이 객체가 아님")
            json.dumps(raw_diag, ensure_ascii=False, allow_nan=False).encode("utf-8")
            LAST_G6_COST_DIAGNOSTICS = raw_diag
        except Exception as exc:
            safe_reason = f"{type(exc).__name__}: {exc}".encode("utf-8", errors="replace").decode("utf-8")
            LAST_G6_COST_DIAGNOSTICS = {
                "schema": 1,
                "status": "unmeasured",
                "reason": safe_reason,
                "summary_line": "비용 진단: 미측정 (수집 오류)",
            }
        s_line = LAST_G6_COST_DIAGNOSTICS.get("summary_line")
        if isinstance(s_line, str) and s_line.strip() and not s_line.strip().startswith("경고:"):
            cost_diag_line = s_line.strip()

    def _format_suspicious_lines() -> list[str]:
        extra: list[str] = []
        sdetail = result.get("suspicious_detail")
        if isinstance(sdetail, dict):
            mods = sdetail.get("modules")
            if isinstance(mods, dict) and mods:
                top = sorted(
                    ((str(k), v) for k, v in mods.items() if type(v) is int and v > 0),
                    key=lambda kv: (-kv[1], kv[0]),
                )[:10]
                if top:
                    extra.append("suspicious 모듈: " + ", ".join(f"{m}({c})" for m, c in top))
            raw_out = str(sdetail.get("output") or "").strip()
            if raw_out:
                tail = raw_out.splitlines()[-15:]
                extra.append("도구 출력(마지막 15줄):")
                extra.extend(tail)
        return extra

    mutants_dir = (
        Path(gate["_mutation_workdir"]) / "mutants"
        if gate.get("_mutation_workdir")
        else ROOT / "mutants"
    )
    id_warnings = _collect_test_id_warnings(gate, mutants_dir=mutants_dir)

    if suspicious_pos and detected == 0 and s.get("survived", 0) == 0:
        s_lines = [
            f"suspicious 변이 {suspicious}개 (전체 {total}개) — 작업자 오류로 판정 불가 → G6 실패",
            *_format_suspicious_lines(),
            *id_warnings,
        ]
        if inc_skip_line:
            s_lines.append(inc_skip_line)
        if fallback_line:
            s_lines.append(fallback_line)
        return False, _with_inject("\n".join(s_lines))
    if total > 0 and s.get("killed", 0) == 0 and s.get("survived", 0) == 0 and detected == 0:
        msg = "변이 전 테스트가 실패한다 — G2 를 먼저 통과시킬 것"
        if inc_skip_line:
            msg = f"{msg}\n{inc_skip_line}"
        if fallback_line:
            msg = f"{msg}\n{fallback_line}"
        return False, _with_inject(msg)
    if denom == 0:
        msg = "변이가 0개다. 대상 경로 설정을 확인할 것"
        if inc_skip_line:
            msg = f"{msg}\n{inc_skip_line}"
        if fallback_line:
            msg = f"{msg}\n{fallback_line}"
        return False, _with_inject(msg)
    score = detected / denom
    passed = score >= gate["min_score"]
    if suspicious_pos:
        passed = False
    summary_parts = [
        f"점수 {score:.3f} (기준 {gate['min_score']})",
        f"잡힘 {detected}",
        f"시간 초과 {s.get('timeout', 0)}",
        f"살아남음 {s.get('survived', 0) - len(excluded)}",
        f"테스트 없음 {s.get('no_tests', 0)}",
    ]
    if suspicious_pos:
        summary_parts.append(f"suspicious {suspicious}")
    summary_parts.append(f"규칙으로 제외 {len(excluded)}")
    if staging_val is not None:
        summary_parts.append(f"실행={staging_val}")
    lines = [
        ", ".join(summary_parts),
        "살아남은 변이 목록은 어댑터의 변이 도구로 보고, 테스트 작성자에게 넘긴다 (구현자 아님)",
    ]
    if timeout_recheck_info and timeout_recheck_info.get("rechecked", 0) > 0:
        lines.append(
            f"시간 초과 단독 재확인 {timeout_recheck_info['rechecked']}건: "
            f"유지 {timeout_recheck_info.get('still_timeout', 0)}, "
            f"살아남음 전환 {timeout_recheck_info.get('became_survived', 0)}, "
            f"잡힘 전환 {timeout_recheck_info.get('became_killed', 0)}"
        )
    if inject_line:
        lines.insert(1, inject_line)
    if isinstance(LAST_G6_INCREMENTAL, dict):
        lines.append(
            f"증분 재사용 {LAST_G6_INCREMENTAL['reused']}개 · 재실행 {LAST_G6_INCREMENTAL['rerun']}개"
        )
    if inc_skip_line:
        lines.append(inc_skip_line)
    if fallback_line:
        lines.append(fallback_line)
    if suspicious_pos:
        lines.append(f"suspicious 변이 {suspicious}개 발견 → G6 실패")
        lines.extend(_format_suspicious_lines())
    lines += [f"제외 ({rule}): {mid}" for mid, rule in excluded]

    if gate.get("per_test_enabled"):
        per_test_rel = str(gate.get("per_test_file", PER_TEST_REPORT_REL)).replace("\\", "/")
        if not _valid_per_test_rel(per_test_rel):
            return False, _with_inject(f"테스트별 변이 보고서 경로가 허용되지 않습니다: {per_test_rel}")
        if not callable(per_test_fn):
            if gate.get("per_test_explicit"):
                return False, _with_inject("어댑터가 테스트별 변이 측정을 지원하지 않습니다")
            lines.append("테스트별 변이 측정 건너뜀 (어댑터 미지원)")
        else:
            lines.extend(pre_warns)
            if gate.get("_g6_admission_enabled"):
                adm_base = gate.get("_g6_admission_base")
                adm_src = str(gate.get("_g6_admission_source") or "")
                fk_path_cand = gate.get("_first_killer_file") or str(mutants_dir / "first_killer.jsonl")
                fk_map = _load_first_killer_map(str(fk_path_cand) if fk_path_cand else None)
                non_old_fn = getattr(ADAPTER, "new_killed_associated_tests_for_mutation", None)
                non_old_assoc_norm: set[str] | None = None
                if fk_map and callable(non_old_fn):
                    try:
                        raw_non_old = non_old_fn(gate, fk_map)
                        if raw_non_old is not None:
                            non_old_assoc_norm = {_norm_nodeid_base(str(x)) for x in raw_non_old if str(x).strip()}
                    except Exception:
                        non_old_assoc_norm = None

                assoc_fn = getattr(ADAPTER, "associated_tests_for_mutation", None)
                if (callable(assoc_fn) or non_old_assoc_norm is not None) and pre_new_list and not gate.get("per_test_explicit"):
                    assoc_tests: set[str] | None = None
                    if callable(assoc_fn):
                        try:
                            assoc_tests = assoc_fn(gate)
                        except Exception:
                            assoc_tests = None
                    if assoc_tests is not None or non_old_assoc_norm is not None:
                        assoc_norm = (
                            {_norm_nodeid_base(str(x)) for x in assoc_tests if str(x).strip()}
                            if assoc_tests is not None
                            else set()
                        )
                        _basis_rc, basis_doc, _basis_sum = check_admission(
                            ROOT,
                            str(adm_base),
                            report_path=None,
                            require_basis=True,
                            test_scope=test_scope,
                        )
                        basis_new_list = basis_doc.get("new_tests", []) if isinstance(basis_doc, dict) else []
                        zero_pair_missing: list[tuple[dict, str]] = []
                        for item in basis_new_list:
                            if not (isinstance(item, dict) and item.get("basis") is None):
                                continue
                            norm_t = _norm_nodeid_base(str(item.get("test") or "").replace(" (staged)::", "::"))
                            if assoc_tests is not None and norm_t not in assoc_norm:
                                zero_pair_missing.append((item, "연관 변이 0개, 유효한 예외 근거 없음"))
                            elif non_old_assoc_norm is not None and norm_t not in non_old_assoc_norm:
                                if assoc_tests is None and norm_t not in assoc_norm:
                                    zero_pair_missing.append((item, "연관 변이 0개, 유효한 예외 근거 없음"))
                                else:
                                    zero_pair_missing.append(
                                        (item, "연관 변이 모두 기존 테스트가 먼저 검출, 유효한 예외 근거 없음")
                                    )
                        if zero_pair_missing:
                            LAST_ADMISSION = {
                                "stage": "G6",
                                "base_sha": str(adm_base),
                                "base_source": adm_src,
                                "new_tests_count": len(pre_new_list),
                                "mutant_admitted_count": 0,
                                "exception_admitted": [],
                                "early_fail": True,
                                "zero_pair_missing_basis": [str(x.get("test") or "") for x, _ in zero_pair_missing],
                                "passed": False,
                            }
                            LAST_G6_ADMISSION = dict(LAST_ADMISSION)
                            lines.append(
                                f"[새 테스트 입장(G6)] 짝 실행 전 사전 실패 (missing_basis, {len(zero_pair_missing)}건) — 짝 실행 0회:"
                            )
                            for x, reason_msg in zero_pair_missing:
                                lines.append(
                                    f"  - {x.get('test', '')}: missing_basis ({reason_msg})"
                                )
                            if id_warnings:
                                lines.extend(id_warnings)
                            if cost_diag_line:
                                lines.append(cost_diag_line)
                            return False, "\n".join(lines)

            cache_key, cache_err = _compute_g6_cache_key(gate)
            if cache_err:
                lines.append(f"테스트별 변이 재사용 안 함: {cache_err}")
            cache_file: Path | None = None
            if cache_key:
                try:
                    cache_file = cache_root(ROOT) / "g6" / f"{cache_key}.json"
                except OSError as exc:
                    lines.append(f"테스트별 변이 재사용 안 함: 캐시 경로 확인 실패 ({type(exc).__name__}: {exc})")
                    cache_file = None
            pt_doc: dict | None = None
            excluded_mids = [mid for mid, _ in excluded]
            if cache_file is not None:
                try:
                    has_cache_file = cache_file.is_file()
                except OSError as exc:
                    has_cache_file = False
                    lines.append(f"테스트별 변이 재사용 안 함: 캐시 읽기 실패 ({type(exc).__name__}: {exc})")
                    cache_file = None
                if has_cache_file:
                    try:
                        cached_obj = json.loads(cache_file.read_text(encoding="utf-8"))
                        if (
                            isinstance(cached_obj, dict)
                            and cached_obj.get("cache_schema") == 4
                            and isinstance(cached_obj.get("raw"), dict)
                            and validate_mutation_report(cached_obj["raw"], require_mutants=True) is None
                        ):
                            summary_fn = getattr(ADAPTER, "mutation_run_summary", None)
                            if callable(summary_fn):
                                try:
                                    run_summary = summary_fn(gate)
                                except Exception:
                                    run_summary = None
                            else:
                                run_summary = None
                            if _cached_raw_matches_run(cached_obj["raw"], run_summary):
                                pt_doc = build_per_test_report(
                                    cached_obj["raw"],
                                    slice_id=str(gate.get("per_test_slice", "")),
                                    excluded=excluded_mids,
                                )
                                LAST_G6_REUSE = cache_key
                                lines.append(f"테스트별 변이 재사용: {cache_key[:12]}")
                            else:
                                pt_doc = None
                                lines.append("테스트별 변이 재사용 안 함: 변이 결과 불일치")
                        else:
                            lines.append("테스트별 변이 재사용 안 함: 캐시 형식 불일치")
                    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                        pt_doc = None
                        lines.append(f"테스트별 변이 재사용 안 함: 캐시 읽기 실패 ({type(exc).__name__}: {exc})")

            if pt_doc is None:
                pt_raw = per_test_fn(gate, run, GATE_ENV)
                if "error" in pt_raw:
                    err_text = pt_raw["error"]
                    if fallback_line:
                        err_text = f"{err_text}\n{fallback_line}"
                    if cost_diag_line:
                        err_text = f"{err_text}\n{cost_diag_line}"
                    return False, _with_inject(err_text)
                try:
                    pt_doc = build_per_test_report(
                        pt_raw,
                        slice_id=str(gate.get("per_test_slice", "")),
                        excluded=excluded_mids,
                    )
                except ValueError as exc:
                    err_text = f"테스트별 변이 보고서 조립 실패: {exc}"
                    if fallback_line:
                        err_text = f"{err_text}\n{fallback_line}"
                    if cost_diag_line:
                        err_text = f"{err_text}\n{cost_diag_line}"
                    return False, _with_inject(err_text)
                if cache_file is not None:
                    try:
                        cache_file.parent.mkdir(parents=True, exist_ok=True)
                        cache_file.write_text(
                            json.dumps({"cache_schema": 4, "raw": pt_raw}, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8",
                            newline="\n",
                        )
                    except OSError as exc:
                        lines.append(f"테스트별 변이 재사용 안 함: 캐시 쓰기 실패 ({type(exc).__name__}: {exc})")

            seen_cerr_warn: set[tuple[str, str]] = set()
            muts_map = pt_doc.get("mutants") if isinstance(pt_doc, dict) else None
            if isinstance(muts_map, dict):
                for mid in sorted(muts_map.keys()):
                    minfo = muts_map.get(mid)
                    if not isinstance(minfo, dict):
                        continue
                    for t_nid in (minfo.get("collection_error") or []):
                        t_file = str(t_nid).replace("\\", "/").split("::", 1)[0]
                        pair = (t_file, str(mid))
                        if pair not in seen_cerr_warn:
                            seen_cerr_warn.add(pair)
                            lines.append(f"경고: 테스트 모듈이 불러오는 시점에 구현을 부름 — {t_file} (변이 {mid})")

            out_file = ROOT / per_test_rel
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text(
                json.dumps(pt_doc, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            pt_mode = str(pt_doc.get("mode") or "full")
            LAST_PER_TEST = {
                "report": per_test_rel,
                "mode": pt_mode,
                "tests": len(pt_doc["tests"]),
                "zero_solo_candidates": None if pt_mode == "admission_focus" else len(pt_doc["zero_solo_candidates"]),
            }
            if pt_mode == "admission_focus":
                focus_cnt = len(pt_doc.get("focus_new_tests") or [])
                LAST_PER_TEST["focus_new_tests"] = focus_cnt
                lines.append(
                    f"테스트별 변이 저장: {per_test_rel} "
                    f"(모드: admission_focus, 신규 초점 테스트 {focus_cnt}개, 기록 테스트 {LAST_PER_TEST['tests']}개)"
                )
            else:
                lines.append(
                    f"테스트별 변이 저장: {per_test_rel} "
                    f"(테스트 {LAST_PER_TEST['tests']}개, 단독 0 후보 {LAST_PER_TEST['zero_solo_candidates']}개)"
                )
            if gate.get("_g6_admission_enabled"):
                adm_base = gate.get("_g6_admission_base")
                adm_src = str(gate.get("_g6_admission_source") or "")
                adm_rc, adm_doc, adm_sum = check_admission(
                    ROOT,
                    str(adm_base),
                    report_path=out_file,
                    require_basis=True,
                    test_scope=test_scope,
                )
                new_list = adm_doc.get("new_tests", []) if isinstance(adm_doc, dict) else []
                exc_list = adm_doc.get("exception_admitted", []) if isinstance(adm_doc, dict) else []
                mut_cnt = sum(1 for item in new_list if isinstance(item, dict) and item.get("basis") == "mutant")

                LAST_ADMISSION = {
                    "stage": "G6",
                    "base_sha": str(adm_base),
                    "base_source": adm_src,
                    "new_tests_count": len(new_list),
                    "mutant_admitted_count": mut_cnt,
                    "exception_admitted": exc_list,
                    "passed": adm_rc == 0,
                }
                LAST_G6_ADMISSION = dict(LAST_ADMISSION)
                lines.append(
                    f"[새 테스트 입장(G6)] 기준 {adm_base} ({adm_src}), 새 테스트 {len(new_list)}개 "
                    f"(변이 실증 {mut_cnt}개 · 예외 사유 {len(exc_list)}개) — {'통과' if adm_rc == 0 else '실패'}"
                )
                for exc_it in exc_list:
                    t_s = exc_it.get("test", "")
                    b_s = exc_it.get("basis", "")
                    anc_s = ", ".join(str(a) for a in (exc_it.get("anchors") or []))
                    lines.append(f"  [예외 사유 통과 → S9 검토 입력] {t_s} ({b_s}, 근거: {anc_s}): {exc_it.get('basis_detail', '')}")
                if adm_rc != 0:
                    passed = False
                    lines.append(adm_sum)
    elif gate.get("_g6_admission_skipped_risk"):
        skip_risk = str(gate["_g6_admission_skipped_risk"])
        LAST_ADMISSION = {
            "stage": "G6",
            "skipped": True,
            "skip_reason": f"위험 {skip_risk}",
            "risk": skip_risk,
            "passed": True,
        }
        LAST_G6_ADMISSION = dict(LAST_ADMISSION)
        lines.append(f"[새 테스트 입장(G6)] 생략(위험 {skip_risk})")
    if not suspicious_pos and (s.get("survived", 0) - len(excluded)) > 0:
        collect_fn = getattr(ADAPTER, "collect_survived_mutants", None)
        if callable(collect_fn):
            try:
                raw_surv = collect_fn(gate)
            except Exception:
                raw_surv = None
            excluded_ids = {mid for mid, _ in excluded}
            surv_records = (
                [dict(r) for r in raw_surv if isinstance(r, dict) and r.get("id") not in excluded_ids]
                if isinstance(raw_surv, list)
                else []
            )
            if surv_records:
                if mutation_summary is not None:
                    try:
                        cat_sum = mutation_summary.summarize_survived_mutants(surv_records)
                        if isinstance(cat_sum, dict) and cat_sum.get("total", 0) > 0:
                            LAST_MUTATION_SURVIVED_SUMMARY = cat_sum
                            lines.extend(cat_sum.get("lines") or [])
                    except Exception:
                        LAST_MUTATION_SURVIVED_SUMMARY = None
                runs_dir = (ledger_root(ROOT) / "reports" / "runs") if RUNS == ROOT / "reports" / "runs" else RUNS
                prior_idx = _load_prior_survived_index(runs_dir)
                new_items, seen_items = _classify_survived_mutants(surv_records, prior_idx)
                LAST_G6_SURVIVED_RECORDS = new_items + seen_items
                LAST_G6_SURVIVED_SUMMARY = {
                    "total": len(surv_records),
                    "new": len(new_items),
                    "seen_before": len(seen_items),
                    "body_changed": sum(1 for x in new_items if x.get("status") == "body_changed"),
                }
                lines.append(
                    f"[생존 변이 분류] 전체 {len(surv_records)}개 (새로 볼 것 {len(new_items)}개 · 이전에도 생존 {len(seen_items)}개)"
                )
                lines.append(f"새로 볼 것 ({len(new_items)}개):")
                for x in new_items:
                    pv = f" [{x['preview']}]" if x.get("preview") else ""
                    extra = (
                        f" — 주변 코드 바뀜 (이전 판정 {x['prev_run']}에서도 생존)"
                        if x.get("status") == "body_changed"
                        else ""
                    )
                    lines.append(f"  - {x.get('id', '')}{pv}{extra}")
                lines.append(f"이전에도 생존 ({len(seen_items)}개):")
                for x in seen_items:
                    pv = f" [{x['preview']}]" if x.get("preview") else ""
                    lines.append(f"  - {x.get('id', '')}{pv} — 이전 판정 {x['prev_run']}에서도 생존")
    if id_warnings:
        lines.extend(id_warnings)
    if cost_diag_line:
        lines.append(cost_diag_line)
    return passed, "\n".join(lines)


def equivalent_survivors(rules: list[str]) -> list[tuple[str, str]]:
    """사람이 결정한 등가 규칙에 맞는 생존 변이를 찾는다. 규칙이 없으면 아무것도 빼지 않는다.

    규칙의 의미(어떤 diff 가 등가인가)는 어댑터가 판단한다. Core 는 규칙 이름과 제외 집계만 다룬다.
    """
    if not rules:
        return []
    mids = list(ADAPTER.survivors(run_full, GATE_ENV))
    if not mids:
        return []
    batch_diffs: dict[str, tuple[list[str], list[str]]] = {}
    batch_fn = getattr(ADAPTER, "survivor_diffs", None)
    if callable(batch_fn):
        try:
            got = batch_fn(mids, run_full, GATE_ENV)
            if isinstance(got, dict):
                batch_diffs = got
        except Exception:
            batch_diffs = {}
    out: list[tuple[str, str]] = []
    for mid in mids:
        pair = batch_diffs.get(mid)
        if isinstance(pair, tuple) and len(pair) == 2:
            removed, added = pair
        else:
            removed, added = ADAPTER.survivor_diff(mid, run_full, GATE_ENV)
        rule = next((r for r in rules if ADAPTER.equivalent(r, removed, added)), None)
        if rule:
            out.append((mid, rule))
    return out


def gate_result(gate: dict, passed, seconds: float, detail: str) -> dict:
    """게이트 실행 결과 항목을 조립한다 (WO-H80)."""
    entry = {
        "id": gate["id"],
        "name": gate["name"],
        "passed": passed,
        "seconds": round(seconds, 1),
        "detail": detail,
    }
    if gate.get("kind") == "mutation" and isinstance(LAST_MUTATION, dict):
        entry["mutation"] = dict(LAST_MUTATION)
    if gate.get("kind") == "mutation":
        if isinstance(LAST_MUTATION_STAGING, str) and LAST_MUTATION_STAGING:
            entry["staging"] = LAST_MUTATION_STAGING
        if isinstance(LAST_G6_TIMEOUT_MUTANTS, list):
            entry["timeout_mutants"] = list(LAST_G6_TIMEOUT_MUTANTS)
            entry["timeout_mutants_total"] = (
                LAST_G6_TIMEOUT_MUTANTS_TOTAL
                if type(LAST_G6_TIMEOUT_MUTANTS_TOTAL) is int
                else len(LAST_G6_TIMEOUT_MUTANTS)
            )
        if isinstance(LAST_G6_TIMEOUT_RECHECK, dict):
            entry["timeout_recheck"] = copy.deepcopy(LAST_G6_TIMEOUT_RECHECK)
    if gate.get("kind") == "mutation" and isinstance(LAST_G6_INCREMENTAL, dict):
        entry["incremental"] = dict(LAST_G6_INCREMENTAL)
    if gate.get("kind") == "mutation" and LAST_G6_SURVIVED_RECORDS:
        entry["survived_records"] = [dict(r) for r in LAST_G6_SURVIVED_RECORDS]
        if isinstance(LAST_G6_SURVIVED_SUMMARY, dict):
            entry["survived_summary"] = dict(LAST_G6_SURVIVED_SUMMARY)
    if gate.get("kind") == "mutation" and isinstance(LAST_MUTATION_SURVIVED_SUMMARY, dict):
        entry["survived_category_summary"] = copy.deepcopy(LAST_MUTATION_SURVIVED_SUMMARY)
    if gate.get("kind") == "mutation" and isinstance(LAST_PER_TEST, dict):
        entry["per_test"] = dict(LAST_PER_TEST)
    if gate.get("kind") == "mutation" and isinstance(LAST_G6_COST_DIAGNOSTICS, dict):
        entry["cost_diagnostics"] = copy.deepcopy(LAST_G6_COST_DIAGNOSTICS)
    if gate.get("kind") in ("traceability", "mutation") and isinstance(LAST_ADMISSION, dict):
        entry["admission"] = dict(LAST_ADMISSION)
    return entry


def test_report_check(gate: dict) -> tuple[bool, str]:
    """C4: 종료 코드만 믿지 않는다. JUnit XML(언어 간 표준 형식)로 테스트 수 · 실패 · 건너뜀을 확인한다.
    테스트 0개, 건너뛴 테스트, 실패가 있으면 실패다 (도구가 종료 코드 0 을 내도)."""
    path = ROOT / gate["test_report"]
    if not path.exists():
        return False, f"테스트 보고서 없음: {gate['test_report']}"
    root = ET.parse(path).getroot()
    # testcase 요소를 직접 센다. 도구마다 testsuite 속성 · 중첩 방식이 달라(도구마다 다름) 속성 합계는 틀릴 수 있다
    cases = list(root.iter("testcase"))
    count = {"tests": len(cases)}
    for tag, key in (("failure", "failures"), ("error", "errors"), ("skipped", "skipped")):
        count[key] = sum(1 for c in cases if c.find(tag) is not None)
    ran = count["tests"] - count["skipped"]
    problems = []
    if count["failures"] or count["errors"]:
        problems.append(f"실패 {count['failures']} · 오류 {count['errors']}")
    if count["skipped"] > gate.get("allow_skipped", 0):
        problems.append(f"건너뛴 테스트 {count['skipped']}개")
    if ran < gate.get("min_tests", 1):
        problems.append(f"실행된 테스트 {ran}개 < 최소 {gate.get('min_tests', 1)}개")
    summary = f"테스트 보고서: 실행 {ran}, 실패 {count['failures']}, 오류 {count['errors']}, 건너뜀 {count['skipped']}"
    return not problems, summary + (" → " + "; ".join(problems) if problems else "")


def count_failed_cases(path: str | Path) -> int | None:
    """JUnit XML 보고서에서 failure 또는 error 자식을 가진 testcase 수를 센다. 파일이 없으면 None."""
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists() or not p.is_file():
        return None
    try:
        root = ET.parse(p).getroot()
        cases = list(root.iter("testcase"))
        return sum(1 for c in cases if c.find("failure") is not None or c.find("error") is not None)
    except Exception:
        return None


def _is_ignored_priority_path(path_str: str) -> bool:
    norm = path_str.strip().strip('"').replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if norm == "reports" or norm.startswith("reports/"):
        return True
    return "__pycache__" in norm.split("/")


def _short_dirty_diff_hash(root: Path) -> str:
    """작업 트리의 비-보고서 변경 지문을 짧은 해시로 계산한다 (깨끗하면 'clean', 실패 시 'unknown')."""
    try:
        st = subprocess.run(
            ["git", "-c", "core.quotepath=false", "status", "--porcelain"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if st.returncode != 0:
            return "unknown"
        dirty_lines: list[str] = []
        untracked: list[str] = []
        for raw in st.stdout.splitlines():
            if len(raw) < 4:
                continue
            path_part = raw[3:].strip()
            if " -> " in path_part:
                p1, p2 = [x.strip() for x in path_part.split(" -> ", 1)]
                if _is_ignored_priority_path(p1) and _is_ignored_priority_path(p2):
                    continue
            elif _is_ignored_priority_path(path_part):
                continue
            dirty_lines.append(raw)
            if raw.startswith("?? "):
                untracked.append(path_part.strip('"'))
        if not dirty_lines:
            return "clean"
        h = hashlib.sha256()
        h.update("\n".join(sorted(dirty_lines)).encode("utf-8", errors="replace"))
        diff = subprocess.run(
            ["git", "-c", "core.quotepath=false", "diff", "HEAD", "--", ".", ":(exclude)reports"],
            cwd=root,
            capture_output=True,
        )
        if diff.returncode == 0 and diff.stdout:
            h.update(b"\n--diff--\n")
            h.update(diff.stdout)
        for rel in sorted(untracked)[:64]:
            fp = root / rel
            if fp.is_file():
                try:
                    data = fp.read_bytes()[:65536]
                except OSError:
                    data = b""
                h.update(b"\n--untracked:" + rel.encode("utf-8", errors="replace") + b"\n")
                h.update(data)
        return h.hexdigest()[:12]
    except Exception:
        return "unknown"


def _changed_files_for_priority(root: Path, base_sha: str) -> list[str]:
    """기준 커밋 이후 변경 · 미추적 파일 목록을 수집한다 (실패 시 빈 목록)."""
    changed: list[str] = []
    seen: set[str] = set()
    try:
        if base_sha:
            p = subprocess.run(
                ["git", "-c", "core.quotepath=false", "diff", "--name-only", base_sha],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if p.returncode == 0:
                for line in p.stdout.splitlines():
                    norm = line.strip().replace("\\", "/")
                    if norm and not _is_ignored_priority_path(norm) and norm not in seen:
                        seen.add(norm)
                        changed.append(norm)
        st = subprocess.run(
            ["git", "-c", "core.quotepath=false", "status", "--porcelain"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if st.returncode == 0:
            for raw in st.stdout.splitlines():
                if len(raw) < 4:
                    continue
                part = raw[3:].strip()
                if " -> " in part:
                    part = part.split(" -> ", 1)[1].strip()
                norm = part.strip('"').replace("\\", "/")
                if norm and not _is_ignored_priority_path(norm) and norm not in seen:
                    seen.add(norm)
                    changed.append(norm)
    except Exception:
        return []
    return changed


def _prepare_priority_plan_env(gate: dict, *, base_sha: str = "") -> tuple[dict[str, str] | None, Path | None]:
    """opt-in(--fast-order) 실행 전 유효한 우선순위 이력이나 변경 파일이 있으면 임시 계획 JSON 을 만든다 (fail-open)."""
    if test_priority is None or not gate.get("test_report"):
        return None, None
    tmp_path: Path | None = None
    try:
        hist_path = test_priority.default_history_path(ROOT)
        changed = _changed_files_for_priority(ROOT, base_sha)
        if not hist_path.is_file() and not changed:
            return None, None
        fd, tmp_name = tempfile.mkstemp(prefix="harness_test_priority_", suffix=".json")
        os.close(fd)
        tmp_path = Path(tmp_name)
        if test_priority.write_priority_plan(tmp_path, hist_path, changed_files=changed):
            return {"HARNESS_TEST_PRIORITY_FILE": str(tmp_path)}, tmp_path
        tmp_path.unlink(missing_ok=True)
        return None, None
    except Exception:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
        return None, None


def _record_test_priority_outcome(gate: dict, *, commit_sha: str, env_error: bool = False) -> bool:
    """테스트 보고서(JUnit XML) 결과를 우선순위 이력에 기록한다. 실패해도 판정 결과를 바꾸지 않는다 (fail-open)."""
    if test_priority is None or not gate.get("test_report"):
        return False
    try:
        xml_path = ROOT / gate["test_report"]
        if not xml_path.is_file():
            return False
        hist_path = test_priority.default_history_path(ROOT)
        dirty_fp = _short_dirty_diff_hash(ROOT)
        return bool(
            test_priority.record_junit(
                hist_path,
                xml_path,
                commit_sha=commit_sha or "unknown",
                dirty_fp=dirty_fp,
                env_error=env_error,
            )
        )
    except Exception:
        return False


def _invoke_run_with_env(cmd: list[str], extra_env: dict[str, str] | None) -> tuple[int, str]:
    """monkeypatch 된 run(cmd) 호환을 유지하면서 가능할 때만 extra_env 를 전달한다."""
    if not extra_env:
        return run(cmd)
    if run is _DEFAULT_RUN:
        return run(cmd, extra_env=extra_env)
    try:
        sig = inspect.signature(run)
        if "extra_env" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            return run(cmd, extra_env=extra_env)
    except (TypeError, ValueError):
        pass
    return run(cmd)


def _execute_command_gate(
    gate: dict,
    *,
    base: str,
    role: str,
    slice_id: str = "",
    commit_sha: str = "",
    fast_order: bool = False,
) -> tuple[bool, str]:
    """명령형 게이트 실행 + test_report 가 있으면 이력 기록 훅을 적용한다.

    기본 판정 경로(fast_order=False)는 테스트 순서를 절대 바꾸지 않고 우선순위 플러그인도 주입하지 않는다.
    """
    cmds = gate.get("cmds") or [gate["cmd"]]
    passed, details = True, []
    has_test_report = bool(gate.get("test_report"))
    extra_env: dict[str, str] | None = None
    plan_tmp: Path | None = None
    if fast_order and has_test_report:
        extra_env, plan_tmp = _prepare_priority_plan_env(gate, base_sha=base)
    gate_env_error = False
    try:
        for cmd in cmds:
            formatted = [c.format(base=base, role=role, slice=slice_id) for c in cmd]
            code, out = _invoke_run_with_env(formatted, extra_env)
            if code == 127:
                gate_env_error = True
            passed &= code == 0
            details.append(f"$ {' '.join(formatted)}  → exit {code}\n{out}")
    finally:
        if plan_tmp is not None:
            with contextlib.suppress(OSError):
                plan_tmp.unlink(missing_ok=True)
    if passed and has_test_report:
        ok_report, summary = test_report_check(gate)
        passed &= ok_report
        details.append(summary)
    if has_test_report and not fast_order:
        _record_test_priority_outcome(
            gate,
            commit_sha=commit_sha,
            env_error=gate_env_error or LAST_RUN_ENV_ERROR,
        )
    return passed, "\n".join(details)


def _g0_json(g0: dict | None) -> dict:
    # C3: 출력 텍스트(잘릴 수 있음) 대신 G0 결과 파일을 읽는다. 파일이 없으면 예전 방식으로 읽는다
    g0_file = ROOT / "reports" / "g0_report.json"
    if g0 and g0_file.exists():
        try:
            return json.loads(g0_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    if not g0:
        return {}
    text = g0["detail"]
    start, end = text.find("{"), text.rfind("}")
    try:
        return json.loads(text[start : end + 1]) if start >= 0 else {}
    except json.JSONDecodeError:
        return {}


def g0_violation_count(g0: dict | None) -> int | None:
    data = _g0_json(g0)
    # 잠금 미존재는 구현자의 위반이 아니라 사람 단계 미완료이므로 우회 시도 수에서 뺀다
    return len([v for v in data.get("violations", []) if not v.startswith("[잠금] 잠금 파일이 없다")]) if data else None


def g0_review_required(g0: dict | None) -> list[str]:
    return _g0_json(g0).get("review_required", [])


def _extract_warning_lines(detail: str) -> list[str]:
    out: list[str] = []
    for raw in (detail or "").splitlines():
        s = raw.strip()
        if s.startswith("경고:"):
            out.append(s)
    return out


def _main(live: dict) -> int:
    global LAST_MUTATION_SURVIVED_SUMMARY
    LAST_MUTATION_SURVIVED_SUMMARY = None
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", default=None, help="역할")
    ap.add_argument("--base", default=None, help="기준 커밋")
    ap.add_argument("--only", default="")
    ap.add_argument("--feedback", action="store_true", help="판정 전 피드백 모드 (HD-24)")
    ap.add_argument("--fast-order", action="store_true", help="선택(opt-in, --feedback 필수): 이력 기반 테스트 실행 순서 앞당기기 (정식 판정 게이트는 원래 순서 유지)")
    ap.add_argument("--keep-going", action="store_true")
    ap.add_argument("--slice", default="", help="config/slices.toml 의 슬라이스 ID. 없으면 전체 게이트")
    ap.add_argument("--wo", default="", help="작업 지시서 ID (예: WO-02). KPI 를 지시서별로 묶는다")
    ap.add_argument("--cause", choices=["implementer", "test", "harness"], default=None, help="판정 실행 원인 (implementer | test | harness)")
    ap.add_argument("--execution", default="", help="실행 계약 ID 연결 (reports/executions/<ID>/contract.json)")
    ap.add_argument("--per-test-mutation", action="store_true", help="테스트별 변이 검출 집합 · 실행 비용 측정 및 저장 (WO-H206)")
    ap.add_argument("--no-g6-cache", action="store_true", help="테스트별 변이 보고서 캐시 재사용 · 저장 끄기 (WO-H214)")
    ap.add_argument("--admission-base", default="", help="새 테스트 입장 검사의 잠금 전 기준 커밋 명시 (1-A 추가)")
    ap.add_argument("--print-mutation-config", action="store_true", help="슬라이스 변이 설정 블록을 표준 출력으로 인쇄하고 종료 (WO-H208)")
    args = ap.parse_args()

    if args.fast_order and not args.feedback:
        print("오류: --fast-order 는 --feedback 과 함께만 사용할 수 있습니다 (정식 판정 게이트는 원래 순서를 유지합니다).", file=sys.stderr)
        return 2

    if args.print_mutation_config:
        if not args.slice:
            print("오류: --print-mutation-config 에는 --slice <ID> 가 필요합니다", file=sys.stderr)
            return 2
        if not SLICES.is_file():
            print("오류: config/slices.toml 파일을 찾을 수 없습니다", file=sys.stderr)
            return 2
        try:
            slices_doc = tomllib.loads(SLICES.read_text(encoding="utf-8")).get("slice", {})
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
            print(f"오류: config/slices.toml 파싱 실패: {e}", file=sys.stderr)
            return 2
        if not isinstance(slices_doc, dict) or args.slice not in slices_doc:
            defined = sorted(slices_doc) if isinstance(slices_doc, dict) else []
            print(f"슬라이스 없음: {args.slice}. 정의된 슬라이스: {defined}", file=sys.stderr)
            return 2
        sl_target = slices_doc[args.slice]
        exp_cfg, exp_src, exp_err = resolve_slice_mutation_config(args.slice, sl_target, ADAPTER)
        if not exp_err and isinstance(sl_target, dict) and "mutation_config" not in sl_target and GATES.is_file():
            try:
                g_list = tomllib.loads(GATES.read_text(encoding="utf-8")).get("gate", [])
                mut_ids = [g.get("id") for g in g_list if isinstance(g, dict) and g.get("kind") == "mutation" and g.get("id")]
                sl_ovr_map = sl_target.get("override")
                if isinstance(sl_ovr_map, dict):
                    for mid in mut_ids:
                        m_ovr = sl_ovr_map.get(mid)
                        if isinstance(m_ovr, dict) and "expected_tool_config" in m_ovr:
                            ovr_val = m_ovr["expected_tool_config"]
                            ovr_src = f"config/slices.toml [slice.{args.slice}.override.{mid}].expected_tool_config"
                            if not isinstance(ovr_val, dict):
                                exp_cfg, exp_src, exp_err = None, ovr_src, f"{ovr_src} 가 테이블이 아닙니다"
                            else:
                                exp_cfg, exp_src = ovr_val, str(m_ovr.get("expected_tool_config_source") or ovr_src)
                            break
            except Exception:
                pass
        if exp_err:
            print(f"오류: {exp_err}", file=sys.stderr)
            return 2
        if not exp_cfg:
            print(f"오류: 슬라이스 {args.slice} 에서 도출하거나 선언된 변이 설정이 없습니다", file=sys.stderr)
            return 2
        render_fn = getattr(ADAPTER, "render_mutation_config", None)
        if not callable(render_fn):
            print("오류: 현재 어댑터가 변이 설정 인쇄를 지원하지 않습니다", file=sys.stderr)
            return 2
        block, warn = render_fn(exp_cfg)
        if warn:
            print(f"주의: {warn}", file=sys.stderr)
        sys.stdout.write(f"# 기준: {exp_src}\n{block}")
        return 0

    contract = {}
    if args.execution:
        contract_file = ROOT / "reports" / "executions" / args.execution / "contract.json"
        if not contract_file.is_file():
            print(f"실행 계약 파일을 찾을 수 없습니다: {contract_file}", file=sys.stderr)
            return 2
        try:
            contract = json.loads(contract_file.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"실행 계약 파싱 실패: {e}", file=sys.stderr)
            return 2
        # 1. 역할 대조
        if args.role and args.role != contract.get("role"):
            print(f"실행 계약의 역할 '{contract.get('role')}' 과 인자 '{args.role}' 가 일치하지 않습니다", file=sys.stderr)
            return 2
        if not args.role:
            args.role = contract.get("role")

        # 2. 기준 커밋 대조
        contract_base = contract.get("base")
        if args.base:
            p_b = subprocess.run(
                ["git", "rev-parse", "--verify", f"{args.base}^{{commit}}"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            resolved_b = p_b.stdout.strip() if p_b.returncode == 0 else args.base
            if args.base != contract_base and resolved_b != contract_base:
                print(f"실행 계약의 기준 커밋 '{contract_base}' 과 인자 '{args.base}' 가 일치하지 않습니다", file=sys.stderr)
                return 2
        if not args.base:
            args.base = contract_base

        # 3. 작업 지시서(wo) 대조
        contract_wo = contract.get("wo", "")
        if args.wo and args.wo != contract_wo:
            print(f"실행 계약의 작업 지시서 '{contract_wo}' 과 인자 '{args.wo}' 가 일치하지 않습니다", file=sys.stderr)
            return 2
        if not args.wo:
            args.wo = contract_wo

        # 4. 슬라이스(slice) 대조
        contract_slice = contract.get("slice", "")
        if args.slice and args.slice != contract_slice:
            print(f"실행 계약의 슬라이스 '{contract_slice}' 과 인자 '{args.slice}' 가 일치하지 않습니다", file=sys.stderr)
            return 2
        if not args.slice:
            args.slice = contract_slice

        # 5. origin/state 드리프트 또는 승인된 역할 인계(handover) 검증
        import execution
        try:
            execution._validate_origin_drift_with_handover(ROOT, contract)
        except Exception as e:
            print(f"원본 또는 역할 상태 검증 실패: {e}", file=sys.stderr)
            return 2

        # execution 경계로 연결하여 신뢰 scratch clone+diff overlay에서 전체 slice gates 실행
        ws_path = Path(contract["workspace"]).resolve()
        start_snap = contract.get("worker_start_snapshot", {})
        cur_snap = execution._snapshot_directory(ws_path)
        changed_files = execution._diff_snapshots(start_snap, cur_snap)

        extra_args = []
        if args.only:
            extra_args.extend(["--only", args.only])
        if args.feedback:
            extra_args.append("--feedback")
        if args.fast_order:
            extra_args.append("--fast-order")
        if args.keep_going:
            extra_args.append("--keep-going")
        if args.per_test_mutation:
            extra_args.append("--per-test-mutation")
        if args.no_g6_cache:
            extra_args.append("--no-g6-cache")
        if args.admission_base:
            extra_args.extend(["--admission-base", args.admission_base])
        if args.cause is not None:
            extra_args.extend(["--cause", args.cause])

        res = execution._run_trusted_gates(
            ROOT,
            args.base,
            args.role,
            changed_files,
            ws_path,
            run_id=args.execution,
            wo=args.wo,
            slice_id=args.slice,
            full_slice=True,
            extra_args=extra_args,
        )
        return res["returncode"]

    if not args.role:
        # 자기 신고 값이라 필수로 막아도 우회 방지 효과가 없다(HD-123). 가장 흔한 역할로 두고 알린다.
        args.role = "implementer"
        print("알림: --role 미지정 → implementer 로 판정합니다 (다른 역할이면 --role 을 지정)", file=sys.stderr)
    if not args.base:
        print("오류: --base 는 필수 인자입니다 (또는 유효한 --execution 지정 필요)", file=sys.stderr)
        return 2

    explicit_cause = args.cause is not None
    if args.cause is None:
        args.cause = "implementer" if args.role == "implementer" else "test"

    started = now_utc()
    gates_doc = tomllib.loads(GATES.read_text(encoding="utf-8"))
    gates = gates_doc["gate"]

    sl: dict = {}
    slices_all: dict = {}
    if SLICES.is_file():
        try:
            loaded_slices = tomllib.loads(SLICES.read_text(encoding="utf-8")).get("slice", {})
            if isinstance(loaded_slices, dict):
                slices_all = loaded_slices
        except Exception:
            slices_all = {}
    if args.slice:
        reg_hint = (
            "등록 순서 (사람, H10): ① python harness/new_slice.py --slice <ID> ... 로 초안 출력"
            " → ② config/slices.toml 에 [slice.<ID>] → ③ config/assignments.toml 에 [slice.<ID>]"
            " → ④ G1 이 허용되지 않은 import 로 실패하면 config/architecture.toml. 등록 전에는 --only 로 슬라이스와 무관한 게이트(예: GC,G1,G2)만 돌린다"
        )
        if not SLICES.is_file():
            print(f"오류: config/slices.toml 이 없어 슬라이스 '{args.slice}' 를 찾을 수 없습니다.", file=sys.stderr)
            print(reg_hint, file=sys.stderr)
            return 2
        try:
            loaded = tomllib.loads(SLICES.read_text(encoding="utf-8")).get("slice", {})
        except Exception as err:
            print(f"오류: config/slices.toml 파싱 실패: {err}", file=sys.stderr)
            return 2
        slices = loaded if isinstance(loaded, dict) else {}
        if args.slice not in slices:
            print(f"슬라이스 없음: {args.slice}. 정의된 슬라이스: {sorted(slices)}")
            # WO-H196 F4: 등록은 사람 소유(H10) 파일 셋 — 순서를 한 곳에서 안내한다
            print(reg_hint)
            return 2
        sl = slices[args.slice]
        if not isinstance(sl, dict):
            print(
                f"오류: config/slices.toml [slice.{args.slice}] 형식이 테이블(dict)이 아닙니다 ({type(sl).__name__}).",
                file=sys.stderr,
            )
            return 2
        slices_all = slices

    overrides = sl.get("override", {})
    if isinstance(overrides, dict):
        for gid, ovr in overrides.items():
            if isinstance(ovr, dict) and "id" in ovr and ovr["id"] != gid:
                print(f"슬라이스 override 가 게이트 ID 를 바꿀 수 없습니다: {gid} -> {ovr['id']}", file=sys.stderr)
                return 2

    merged_gates = []
    for g in gates:
        gid = g["id"]
        if isinstance(overrides, dict) and gid in overrides and isinstance(overrides[gid], dict):
            merged_gates.append({**g, **overrides[gid]})
        else:
            merged_gates.append(dict(g))
    gates = merged_gates

    only = {g.strip() for g in args.only.split(",") if g.strip()}
    if only:
        defined_ids = {g["id"] for g in gates}
        unknown = only - defined_ids
        if unknown:
            print(f"정의되지 않은 게이트: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2

    if args.feedback:
        feedback_gates = gates_doc.get("harness", {}).get("feedback_gates")
        if not isinstance(feedback_gates, list) or not feedback_gates:
            print("feedback_gates 설정이 없거나 비어 있습니다.", file=sys.stderr)
            return 2

        kinds_by_id = {g["id"]: g.get("kind", "") for g in gates}
        for gid in feedback_gates:
            if gid not in kinds_by_id:
                print(f"feedback_gates 의 게이트 '{gid}' 가 gates.toml 에 정의되지 않았습니다.", file=sys.stderr)
                return 2
            if kinds_by_id[gid] == "coverage":
                print(f"feedback_gates 에 커버리지 종류 게이트 '{gid}' 를 포함할 수 없습니다.", file=sys.stderr)
                return 2

        if only:
            diff_gates = only - set(feedback_gates)
            if diff_gates:
                print(f"--only 에 feedback_gates 밖의 게이트가 포함되어 있습니다: {diff_gates}", file=sys.stderr)
                return 2

    # WO-H196 F1: 슬라이스 없이 추적성 게이트(GT)를 돌리면 릴리스 판정이다 — 과거 슬라이스 요구까지 실패로 나온다.
    # GT 가 이번 실행에 없으면(--only · 피드백) 알리지 않는다 (r1)
    if not args.slice:
        selected = only or (set(feedback_gates) if args.feedback else {g["id"] for g in gates})
        if any(g.get("kind") == "traceability" and g["id"] in selected for g in gates):
            print(f"알림: --slice 없음 → {FULL_NOTICE}", file=sys.stderr)

    GATE_ENV.update({k: str(v) for k, v in gates_doc.get("env", {}).items()})

    # HD-28 0a: 게이트를 돌리기 전에 --base 를 전체 해시로 푼다
    p_base = subprocess.run(
        ["git", "rev-parse", "--verify", f"{args.base}^{{commit}}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if p_base.returncode != 0:
        print(f"기준 커밋을 찾을 수 없다: {args.base}", file=sys.stderr)
        return 2
    base_sha = p_base.stdout.strip()
    args.base = base_sha

    p_head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD^{commit}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if p_head.returncode != 0:
        print("HEAD 커밋을 찾을 수 없다", file=sys.stderr)
        return 2
    target_sha = p_head.stdout.strip()
    dirty = check_dirty(ROOT)

    upstream_file = ROOT / "harness" / "UPSTREAM"
    harness_version = None
    if upstream_file.is_file():
        text = upstream_file.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            harness_version = text.splitlines()[0].strip()

    target_only = only if only else (set(feedback_gates) if args.feedback else set())

    # 이전 실행의 산출물을 지운다. 남겨 두면 G3 · G6 이 지난 결과를 읽고 통과할 수 있다
    # (소스가 없는데 G3 · G6 이 통과한 것을 dry run 에서 확인함)
    if args.feedback:
        for g in gates:
            if g["id"] in target_only and "test_report" in g:
                if _is_protected_report(g["test_report"]):
                    print(f"피드백 게이트의 test_report 가 판정 산출물 경로와 겹칩니다: {g['test_report']}", file=sys.stderr)
                    return 2
        stale_paths = [ROOT / g["test_report"] for g in gates if g["id"] in target_only and "test_report" in g]
    else:
        REPORT.parent.mkdir(exist_ok=True)  # C5: 도구가 보고서를 쓰기 전에 폴더가 있어야 한다
        stale_paths = [ROOT / g["report"] for g in gates if g.get("kind") == "coverage" and "report" in g]
        stale_paths += [ROOT / g["test_report"] for g in gates if "test_report" in g]
        stale_paths += [ROOT / "reports" / "g0_report.json"]
        stale_paths += [ROOT / p for p in ADAPTER.stale_artifacts()]
        per_test_stales = [ROOT / PER_TEST_REPORT_REL] + [
            ROOT / str(g["per_test_file"])
            for g in gates
            if g.get("kind") == "mutation" and "per_test_file" in g and _valid_per_test_rel(str(g["per_test_file"]))
        ]
        for pt_file in per_test_stales:
            if pt_file.is_file():
                pt_file.unlink(missing_ok=True)
    for stale in stale_paths:
        if stale.is_dir():
            shutil.rmtree(stale, ignore_errors=True)
        else:
            stale.unlink(missing_ok=True)
    results = []
    with contextlib.suppress(Exception):
        live["run"] = live_runs.start_run(
            ROOT, tool="run_gates", role="gate", wo=args.wo or args.slice or None,
            task=" · ".join(x for x in ("피드백 검사" if args.feedback else "게이트 판정", args.slice, ",".join(sorted(only))) if x),
            workdir=ROOT,
        )
    all_passed = True
    g0_empty: bool | None = None  # WO-H197: G0 가 돌았고 빈 diff 였는지 (안 돌았으면 None)

    global LAST_MUTATION, LAST_MUTATION_STAGING, LAST_G6_TIMEOUT_MUTANTS, LAST_G6_TIMEOUT_MUTANTS_TOTAL, LAST_G6_TIMEOUT_RECHECK
    global LAST_PER_TEST, LAST_ADMISSION, LAST_GT_ADMISSION, LAST_G6_ADMISSION, LAST_G6_REUSE, LAST_G6_INCREMENTAL
    global LAST_G6_SURVIVED_RECORDS, LAST_G6_SURVIVED_SUMMARY, LAST_G6_COST_DIAGNOSTICS, LAST_RUN_ENV_ERROR
    LAST_MUTATION = None
    LAST_MUTATION_STAGING = None
    LAST_G6_TIMEOUT_MUTANTS = None
    LAST_G6_TIMEOUT_MUTANTS_TOTAL = None
    LAST_G6_TIMEOUT_RECHECK = None
    LAST_GT_ADMISSION = None
    LAST_G6_ADMISSION = None
    LAST_G6_REUSE = None
    LAST_G6_INCREMENTAL = None
    LAST_G6_SURVIVED_RECORDS = None
    LAST_G6_SURVIVED_SUMMARY = None
    LAST_MUTATION_SURVIVED_SUMMARY = None
    LAST_G6_COST_DIAGNOSTICS = None
    LAST_RUN_ENV_ERROR = False
    start_warnings: list[str] = []
    if not args.feedback and args.wo:
        try:
            _evs_start = read_events(skip_corrupt=True)
            _lt_idx, _lt_ev = _last_tests_review(_evs_start, args.wo, args.slice)
            if isinstance(_lt_ev, dict):
                _cd = _lt_ev.get("contract_defects")
                if isinstance(_cd, (int, float)) and not isinstance(_cd, bool) and math.isfinite(_cd) and _cd > 0:
                    _msg = f"알림: {args.wo} 마지막 테스트 검토에 결함 {_cd}건이 남아 있습니다 (비차단)"
                    print(_msg, file=sys.stderr, flush=True)
                    start_warnings.append(_msg)
        except Exception:
            pass
    for gate in gates:
        if target_only and gate["id"] not in target_only:
            continue
        # 변이 게이트가 환경 부족 등으로 mutation_gate 를 거치지 않아도 앞 게이트의 집계가 붙지 않게 (WO-H80 리드 보정)
        LAST_MUTATION = None
        LAST_MUTATION_STAGING = None
        LAST_G6_TIMEOUT_MUTANTS = None
        LAST_G6_TIMEOUT_MUTANTS_TOTAL = None
        LAST_G6_TIMEOUT_RECHECK = None
        LAST_PER_TEST = None
        LAST_ADMISSION = None
        LAST_G6_SURVIVED_RECORDS = None
        LAST_G6_SURVIVED_SUMMARY = None
        LAST_MUTATION_SURVIVED_SUMMARY = None
        LAST_G6_COST_DIAGNOSTICS = None
        if gate["id"] == "G0":
            # WO-H197 r1 F04: 피드백 모드도 지난 G0 보고서를 지운다 — 이번 G0 가 쓰지 않았으면 읽을 것이 없어야 한다
            (ROOT / "reports" / "g0_report.json").unlink(missing_ok=True)
        t0 = time.monotonic()
        if gate["id"] in sl.get("skip", {}):
            # 범위 밖은 '통과'가 아니라 SKIP 으로 남긴다. 전체 판정에서는 세지 않는다
            results.append({"id": gate["id"], "name": gate["name"], "passed": None,
                            "seconds": 0.0, "detail": f"SKIP (슬라이스 {args.slice}): {sl['skip'][gate['id']]}"})
            print(f"{gate['id']} SKIP  {gate['name']}")
            continue
        sl_ovr = sl.get("override") if isinstance(sl, dict) else None
        gate_ovr = sl_ovr.get(gate["id"]) if isinstance(sl_ovr, dict) else None
        if isinstance(gate_ovr, dict):
            gate = {**gate, **gate_ovr}
        has_gate_ovr_expected = isinstance(gate_ovr, dict) and "expected_tool_config" in gate_ovr
        # WO-H199 H09 구문 트리(AST) 호환 유지: 아래 3줄 분기는 삭제·변경하지 않는다
        if gate.get("kind") == "mutation" and "mutation_config" in sl:
            gate["expected_tool_config"] = sl["mutation_config"]
            gate["expected_tool_config_source"] = f"config/slices.toml [slice.{args.slice}].mutation_config"
        if gate.get("kind") == "mutation" and args.slice:
            exp_cfg, exp_src, exp_err = resolve_slice_mutation_config(args.slice, sl, ADAPTER, gate=gate)
            if exp_err:
                gate.pop("expected_tool_config", None)
                gate.pop("inject_tool_config", None)
                gate["mutation_config_error"] = exp_err
            elif has_gate_ovr_expected and "mutation_config" not in sl:
                ovr_expected = gate_ovr["expected_tool_config"]
                ovr_src = f"config/slices.toml [slice.{args.slice}.override.{gate['id']}].expected_tool_config"
                if not isinstance(ovr_expected, dict):
                    gate.pop("expected_tool_config", None)
                    gate.pop("inject_tool_config", None)
                    gate["mutation_config_error"] = f"{ovr_src} 가 테이블이 아닙니다"
                else:
                    gate["inject_tool_config"] = ovr_expected
                    gate["inject_tool_config_source"] = str(gate.get("expected_tool_config_source") or ovr_src)
                    gate.pop("expected_tool_config", None)
            elif exp_cfg is not None:
                gate["inject_tool_config"] = exp_cfg
                gate["inject_tool_config_source"] = exp_src
                gate.pop("expected_tool_config", None)
        if gate.get("kind") == "traceability":
            gate["_gt_role"] = args.role
            gate["_gt_slice"] = args.slice or ""
            gate["_gt_wo"] = args.wo or ""
            if args.slice:
                gate["_admission_test_scope"] = _resolve_slice_test_scope(sl, ADAPTER)
            sl_adm_base = sl.get("admission_base").strip() if isinstance(sl.get("admission_base"), str) else ""
            if args.admission_base or sl_adm_base:
                gt_b, gt_s, gt_e = resolve_admission_base(
                    ROOT,
                    explicit_opt=args.admission_base,
                    slice_id=args.slice,
                    sl=sl,
                    slices_dict=slices_all,
                    gates_doc=gates_doc,
                    lock_commit=base_sha,
                    test_scope=gate.get("_admission_test_scope"),
                )
                gate["_gt_admission_base"] = gt_b or args.admission_base or sl_adm_base
                gate["_gt_admission_source"] = gt_s
                gate["_gt_admission_err"] = gt_e
                gate["_dep_closed_base_sha"] = _resolve_slice_dep_closed_sha(
                    args.slice, sl, slices_all, gates_doc, base_sha, gate.get("_admission_test_scope")
                )
            elif args.role == "implementer" and bool(args.slice):
                already_contains, _ = check_admission_base_already_contains_tests(
                    ROOT, base_sha, test_scope=gate.get("_admission_test_scope")
                )
                if already_contains:
                    gt_b, gt_s, gt_e = resolve_admission_base(
                        ROOT,
                        explicit_opt="",
                        slice_id=args.slice,
                        sl=sl,
                        slices_dict=slices_all,
                        gates_doc=gates_doc,
                        lock_commit=base_sha,
                        test_scope=gate.get("_admission_test_scope"),
                    )
                    if gt_e is None and gt_b:
                        gate["_gt_admission_base"] = gt_b
                        gate["_gt_admission_source"] = gt_s
                        gate["_gt_admission_err"] = None
                    elif gt_e is not None:
                        p_lock = subprocess.run(
                            ["git", "cat-file", "-e", f"{base_sha}:config/test_lock.json"],
                            cwd=ROOT,
                            capture_output=True,
                        )
                        if p_lock.returncode == 0:
                            gate["_gt_admission_base"] = base_sha
                            gate["_gt_admission_source"] = gt_s
                            gate["_gt_admission_err"] = gt_e
                        else:
                            gate["_gt_admission_base"] = base_sha
                            gate["_gt_admission_source"] = "args.base"
                            gate["_gt_admission_err"] = None
                    else:
                        gate["_gt_admission_base"] = base_sha
                        gate["_gt_admission_source"] = "args.base"
                        gate["_gt_admission_err"] = None
                else:
                    gate["_gt_admission_base"] = base_sha
                    gate["_gt_admission_source"] = "args.base"
                    gate["_gt_admission_err"] = None
            else:
                gate["_gt_admission_base"] = base_sha
                gate["_gt_admission_source"] = "args.base"
                gate["_gt_admission_err"] = None
        if gate.get("kind") == "mutation":
            if args.slice:
                gate["_g6_slice_id"] = args.slice
                gate["_admission_test_scope"] = _resolve_slice_test_scope(sl, ADAPTER)
                gate["_slice_files"] = (
                    [x for x in (sl.get("files") or []) if isinstance(x, str) and x.strip()]
                    if isinstance(sl.get("files"), list)
                    else []
                )
            gate["_no_g6_cache"] = bool(args.no_g6_cache)
        if gate.get("kind") == "mutation" and (bool(args.slice) or bool(args.per_test_mutation) or bool(args.admission_base)):
            raw_adm_risk = (
                gate["admission_risk"]
                if "admission_risk" in gate
                else gates_doc.get("harness", {}).get("admission_risk")
            )
            if isinstance(raw_adm_risk, (list, tuple, set)):
                allowed_risks = {str(x).strip().lower() for x in raw_adm_risk if isinstance(x, str) and str(x).strip()}
            else:
                allowed_risks = {"low", "medium", "high"}
            slice_risk = _resolve_slice_risk(sl, args.wo, slice_id=args.slice)
            if (
                bool(args.slice)
                and not bool(args.per_test_mutation)
                and not bool(args.admission_base)
                and slice_risk is not None
                and slice_risk not in allowed_risks
            ):
                gate["_g6_admission_skipped_risk"] = slice_risk
            else:
                gate["per_test_enabled"] = True
                gate["per_test_explicit"] = bool(args.per_test_mutation)
                gate["per_test_slice"] = args.slice or ""
                if bool(args.slice) or bool(args.admission_base):
                    g6_b, g6_s, g6_e = resolve_admission_base(
                        ROOT,
                        explicit_opt=args.admission_base,
                        slice_id=args.slice,
                        sl=sl,
                        slices_dict=slices_all,
                        gates_doc=gates_doc,
                        lock_commit=base_sha,
                        test_scope=gate.get("_admission_test_scope"),
                    )
                    gate["_g6_admission_enabled"] = True
                    gate["_g6_admission_base"] = g6_b
                    gate["_g6_admission_source"] = g6_s
                    gate["_g6_admission_err"] = g6_e
                    gate["_g6_wo"] = args.wo or ""
                    sl_adm_base_g6 = sl.get("admission_base").strip() if isinstance(sl.get("admission_base"), str) else ""
                    if args.admission_base or sl_adm_base_g6:
                        gate["_dep_closed_base_sha"] = _resolve_slice_dep_closed_sha(
                            args.slice, sl, slices_all, gates_doc, base_sha, gate.get("_admission_test_scope")
                        )
        missing = [e for e in gate.get("needs_env", []) if not os.environ.get(e)]
        if missing:
            # 환경이 없으면 '통과'가 아니라 '실패'. 조용한 건너뛰기를 허용하지 않는다
            passed, detail = False, f"필요한 환경변수 없음: {missing}"
        elif gate.get("kind") == "coverage":
            passed, detail = coverage_gate(gate)
        elif gate.get("kind") == "mutation":
            with _g6_machine_lock({"wo": args.wo or "", "slice": args.slice or "", "target_sha": target_sha}):
                passed, detail = mutation_gate(gate)
        elif gate.get("kind") == "architecture":
            passed, detail = architecture_gate(gate)
        elif gate.get("kind") == "traceability":
            passed, detail = traceability_gate(gate)
        else:
            passed, detail = _execute_command_gate(
                gate,
                base=args.base,
                role=args.role,
                slice_id=args.slice or "",
                commit_sha=target_sha,
                fast_order=bool(args.fast_order),
            )

        ga_empty_hint = ""
        if gate["id"] == "GA" and not passed and not slices_all and _is_ga_empty_only_failure(detail):
            ga_empty_hint = (
                "안내: 아직 만들기 시작한 기능이 없어서입니다. 정상입니다. "
                "다음 할 일: 만들고 싶은 기능을 AI에게 말로 설명하거나 'python harness/cli.py status' 로 안내를 확인하세요."
            )
            detail = f"{detail}\n{ga_empty_hint}" if detail else ga_empty_hint

        results.append(gate_result(gate, passed, time.monotonic() - t0, detail))
        note = ""
        if gate["id"] == "G0":
            # WO-H197 (인계 C3): 무엇을 대상으로 검사했는지(기준 · 파일 수)를 게이트 줄에 남긴다
            g0_data = _g0_json(results[-1])
            # 이번 실행의 보고서만 남아 있다: G0 직전에 지난 보고서를 지웠다(r1 F04). 없으면 출력 텍스트에서 읽는다
            if "empty_diff" in g0_data:
                g0_empty = bool(g0_data["empty_diff"])
                short = (g0_data.get("base_commit") or str(args.base))[:7]
                checked = "잠금만 검사" if g0_data.get("lock_checked", True) else "잠금도 역할 면제 — 검사 없음"
                note = (f"  (N/A: 빈 diff — 기준 {short}, 파일 0, {checked})" if g0_empty
                        else f"  (기준 {short}, 파일 {g0_data.get('changed_count')})")
        elif gate.get("kind") == "mutation":
            g6_staging = (
                results[-1].get("staging")
                if isinstance(results[-1].get("staging"), str)
                else LAST_MUTATION_STAGING
            )
            if isinstance(g6_staging, str) and g6_staging.strip():
                note = f"  (실행={g6_staging.strip()})"
        print(f"{gate['id']} {'PASS' if passed else 'FAIL'}  {gate['name']}{note}")
        if ga_empty_hint:
            print(f"  {ga_empty_hint}")
        if passed and detail:
            warn_lines = _extract_warning_lines(detail)
            if warn_lines:
                max_show = 5
                for wl in warn_lines[:max_show]:
                    print(f"  {wl}")
                if len(warn_lines) > max_show:
                    rep_rel = "reports/feedback_report.json" if args.feedback else "reports/gate_report.json"
                    print(f"  ... 외 {len(warn_lines) - max_show}건 (전체: {rep_rel})")
        if gate.get("kind") == "mutation" and isinstance(results[-1].get("cost_diagnostics"), dict):
            cd_line = results[-1]["cost_diagnostics"].get("summary_line")
            if isinstance(cd_line, str) and cd_line.strip() and not cd_line.strip().startswith("경고:"):
                print(f"  {cd_line.strip()}")
        all_passed &= passed
        if not passed and not args.keep_going:
            break

    with contextlib.suppress(Exception):
        reports = {g["id"]: ROOT / g["test_report"] for g in gates if "test_report" in g}
        live["failed"] = [
            {"id": r["id"], "name": r["name"], "cases": count_failed_cases(reports[r["id"]]) if r["id"] in reports else None}
            for r in results
            if r["passed"] is False
        ]
        if LAST_RUN_ENV_ERROR and len(live["failed"]) == 1:
            live["failed"][0]["env"] = True  # 코드가 아니라 실행 환경 문제였다

    if args.feedback:
        for g in gates:
            if g.get("kind") == "coverage" and "report" in g:
                cov_rep = ROOT / g["report"]
                if cov_rep.is_dir():
                    shutil.rmtree(cov_rep, ignore_errors=True)
                else:
                    cov_rep.unlink(missing_ok=True)

        fb_report = {
            "wo": args.wo,
            "passed": all_passed,
            "fast_order": bool(args.fast_order),
            "gates": [
                {
                    "id": r["id"],
                    "passed": r["passed"],
                    "detail": r["detail"],
                }
                for r in results
            ],
        }
        fb_path = ROOT / "reports" / "feedback_report.json"
        fb_path.parent.mkdir(exist_ok=True)
        fb_path.write_text(json.dumps(fb_report, indent=2, ensure_ascii=False), encoding="utf-8", newline="\n")
        log_event(
            "feedback_run",
            wo=args.wo,
            slice=args.slice,
            role=args.role,
            passed=all_passed,
            gates={r["id"]: r["passed"] for r in results},
        )
        verdict = "FEEDBACK PASS" if all_passed else "FEEDBACK FAIL"
        live["note"] = verdict
        print(f"\n피드백 보고서: {fb_path.relative_to(ROOT)}  →  {verdict}")
        return 0 if all_passed else 1

    if only:
        scope = {"only": sorted(only)}
    elif args.slice:
        scope = {"slice": args.slice}
    else:
        scope = "full"

    if all_passed:
        base_verdict = "PARTIAL PASS" if only else ("SLICE PASS" if args.slice else "ALL PASS")
    else:
        base_verdict = "FAIL"

    if not all_passed and LAST_RUN_ENV_ERROR and not explicit_cause:
        args.cause = "harness"
        print(
            "알림: 게이트 실행 중 환경/인프라 오류가 감지되어 cause 를 harness 로 자동 분류합니다.",
            file=sys.stderr,
        )

    evidence = {
        "schema": 1,
        "target_sha": target_sha,
        "base_sha": base_sha,
        "dirty": dirty,
        "harness_version": harness_version,
        "scope": scope,
        "exit_code": 0 if all_passed else 1,
        "verdict": base_verdict,
    }
    if g0_empty is not None:
        evidence["g0_empty_diff"] = g0_empty
    if args.execution:
        evidence["execution_id"] = args.execution
    report_obj: dict = {
        "wo": args.wo,
        "slice": args.slice,
        "role": args.role,
        "cause": args.cause,
        "base": args.base,
        "started": started,
        "passed": all_passed,
        "gates": results,
        "evidence": evidence,
    }
    if isinstance(LAST_G6_ADMISSION, dict) and LAST_G6_ADMISSION.get("exception_admitted"):
        report_obj["s9_review_input"] = {
            "exception_admitted_tests": list(LAST_G6_ADMISSION["exception_admitted"]),
            "instruction": (
                "신규 변이 0개 상태에서 문서 실재 인용 예외 사유(repro·boundary·independent)로 통과한 테스트 목록입니다. "
                "S9 독립 품질 검토자는 각 테스트의 검증 내용이 인용 항목과 실질적으로 관련되는지 판단하세요. "
                "표에 실린 테스트 중 하나라도 근거를 확인하지 못했거나 인용이 무관하면 `확인 필요` 또는 `수정` 으로 지적하고 "
                "`판정: PASS` 를 내지 마세요(`판정: REVISE`)."
            ),
        }
    elif (
        args.role == "implementer"
        and LAST_G6_ADMISSION is None
        and isinstance(LAST_GT_ADMISSION, dict)
        and LAST_GT_ADMISSION.get("new_tests")
    ):
        report_obj["s9_review_input"] = {
            "mode": "pre_g6",
            "admission_base": LAST_GT_ADMISSION.get("base_sha"),
            "new_tests": list(LAST_GT_ADMISSION["new_tests"]),
            "instruction": (
                "G6 변이 검사 전 앞당긴 S9 구현 검토 입력입니다. 잠금 전 기준 대비 새 테스트 전부와 각 테스트가 인용한 근거입니다. "
                "S9 독립 품질 검토자는 각 테스트의 검증 내용과 인용 근거의 실질적 관련성을 확인하고, "
                "표에 실린 테스트 중 하나라도 근거를 확인하지 못했거나 인용이 무관하면 `확인 필요` 또는 `수정` 으로 지적하고 "
                "`판정: PASS` 를 내지 마세요(`판정: REVISE`)."
            ),
        }
    stale_warnings = _collect_stale_warnings(args.wo, args.role, base_sha)
    if stale_warnings:
        for sw in stale_warnings:
            print(sw, file=sys.stderr)
    all_warnings = [*start_warnings, *stale_warnings]
    if all_warnings:
        report_obj["warnings"] = all_warnings
    report = json.dumps(report_obj, indent=2, ensure_ascii=False)
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(report, encoding="utf-8", newline="\n")
    if args.execution:
        exec_gate_rep = ROOT / "reports" / "executions" / args.execution / "gate_report.json"
        try:
            exec_gate_rep.write_text(report, encoding="utf-8", newline="\n")
        except Exception:
            pass
    runs_dir = (ledger_root(ROOT) / "reports" / "runs") if RUNS == ROOT / "reports" / "runs" else RUNS
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_file = runs_dir / f"{started.replace(':', '')}_{args.wo or 'none'}_{args.role}.json"
    n = 2
    while run_file.exists():  # 같은 초의 실행이 앞 기록을 덮지 않게 (WO-H44 M06)
        run_file = runs_dir / f"{started.replace(':', '')}_{args.wo or 'none'}_{args.role}-{n}.json"
        n += 1
    run_file.write_text(report, encoding="utf-8", newline="\n")
    if RUNS == ROOT / "reports" / "runs":
        run_file_rel = f"reports/runs/{run_file.name}"
    else:
        try:
            run_file_rel = run_file.relative_to(ROOT).as_posix()
        except ValueError:
            run_file_rel = f"reports/runs/{run_file.name}"
    g0 = next((r for r in results if r["id"] == "G0"), None)
    failed_cases: int | None = None
    for r in results:
        g = next((x for x in gates if x["id"] == r["id"]), None)
        if g and "test_report" in g:
            cnt = count_failed_cases(ROOT / g["test_report"])
            if cnt is not None:
                if failed_cases is None:
                    failed_cases = cnt
                else:
                    failed_cases += cnt

    extra_ev: dict = {}
    if isinstance(LAST_GT_ADMISSION, dict):
        extra_ev["gt_admission_base"] = LAST_GT_ADMISSION.get("base_sha")
        extra_ev["gt_admission_base_source"] = LAST_GT_ADMISSION.get("base_source")
        extra_ev["gt_new_tests"] = LAST_GT_ADMISSION.get("new_tests_count")
        if isinstance(LAST_GT_ADMISSION.get("new_test_ids"), list):
            extra_ev["gt_new_test_ids"] = list(LAST_GT_ADMISSION["new_test_ids"])
    if isinstance(LAST_G6_ADMISSION, dict):
        if LAST_G6_ADMISSION.get("skipped") is True:
            extra_ev["g6_admission_skipped"] = f"생략(위험 {LAST_G6_ADMISSION.get('risk')})"
            extra_ev["g6_admission_risk"] = LAST_G6_ADMISSION.get("risk")
        else:
            extra_ev["g6_admission_base"] = LAST_G6_ADMISSION.get("base_sha")
            extra_ev["g6_admission_base_source"] = LAST_G6_ADMISSION.get("base_source")
            extra_ev["g6_new_tests"] = LAST_G6_ADMISSION.get("new_tests_count")
            if LAST_G6_ADMISSION.get("exception_admitted"):
                extra_ev["exception_admitted_tests"] = [
                    x.get("test") for x in LAST_G6_ADMISSION["exception_admitted"] if isinstance(x, dict)
                ]
    mut_res = next(
        (r for r in results if r.get("id") == "G6" and isinstance(r.get("mutation"), dict)),
        None,
    )
    if mut_res is None:
        mut_res = next((r for r in results if isinstance(r.get("mutation"), dict)), None)
    if mut_res is not None:
        mut = mut_res["mutation"]
        if type(mut.get("survived")) is int and type(mut.get("excluded")) is int:
            extra_ev["mutation_survived"] = max(0, mut["survived"] - mut["excluded"])
    if LAST_G6_REUSE:
        extra_ev["g6_reuse"] = LAST_G6_REUSE

    purpose, is_spec = _determine_implementer_purpose(args.wo, only, args.role, args.slice)
    live["prelim"] = bool(is_spec)
    if is_spec:
        print("예비 판정: 결함 0 테스트 검토 뒤 테스트 잠금 전 실행 — 판정으로 인정되지 않는다")

    log_event(
        "gate_run",
        wo=args.wo,
        slice=args.slice,
        role=args.role,
        cause=args.cause,
        base=args.base,
        only=sorted(only),
        passed=all_passed,
        gates={r["id"]: r["passed"] for r in results},
        first_failed=next((r["id"] for r in results if r["passed"] is False), None),
        g0_violations=g0_violation_count(g0),
        review_required=g0_review_required(g0),
        skipped=[r["id"] for r in results if r["passed"] is None],
        failed_cases=failed_cases,
        seconds=round(sum(r["seconds"] for r in results), 1),
        run_file=run_file_rel,
        purpose=purpose,
        gate_seconds={r["id"]: r["seconds"] for r in results},
        target_sha=target_sha,
        **extra_ev,
    )
    skipped = [r["id"] for r in results if r["passed"] is None]
    verdict = base_verdict
    live["note"] = verdict
    if skipped:
        verdict += f"  (SKIP: {', '.join(skipped)})"
    if g0_empty:
        verdict += "  (G0 권한 · 우회 검사 N/A: 빈 diff)"
    print(f"\n보고서: {REPORT.relative_to(ROOT)}  →  {verdict}")
    return 0 if all_passed else 1


def main() -> int:
    """판정을 돌리고, 현황판용 시작 · 끝 기록을 남긴다 (WO-H251). 기록은 판정에 쓰이지 않는다."""
    live: dict = {"run": "", "note": None, "prelim": False, "failed": []}
    status = "fail"
    try:
        code = _main(live)
        status = "ok" if code == 0 else "fail"
        return code
    except subprocess.TimeoutExpired:
        status = "timeout"
        raise
    finally:
        with contextlib.suppress(Exception):
            note = live["note"] or (None if status == "ok" else "검사를 끝내지 못함")
            live_runs.end_run(live["run"], status=status, note=note, prelim=live["prelim"], failed=live["failed"])


if __name__ == "__main__":
    sys.exit(main())
