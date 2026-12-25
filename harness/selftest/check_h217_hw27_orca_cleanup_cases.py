"""WO-H217 Red 사례: HW-27 3층 경계 명문화 · Orca 폐기 도구/테스트/문구 제거.

사용: python harness/selftest/check_h217_hw27_orca_cleanup_cases.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable

DELETED_PATHS = (
    "adapters/tools/orca_dispatch.py",
    "adapters/tools/orca_execution.py",
    "adapters/tools/orca_watch.py",
    "adapters/tools/orca_watch.ps1",
    "scripts/orca.ps1",
    "harness/selftest/check_orca_watch_cases.py",
    "harness/selftest/check_orca_manual_launch_cases.py",
    "harness/selftest/check_h78_run_step_cases.py",
    "harness/selftest/check_execution_observation_cases.py",
)

PRESERVED_COMMON_PATHS = (
    "harness/execution.py",
    "adapters/tools/delegate_feedback.py",
    "adapters/tools/preflight_agents.py",
    "adapters/tools/collect_usage.py",
)

PRESERVED_DEV_ONLY_PATHS = (
    "public/case-studies/orca-orchestrator-experiment.md",
    "scripts/check_delegation.py",
)

CLEAN_CODE_PATHS = (
    "harness/step.py",
    "adapters/tools/delegate_feedback.py",
)

FORBIDDEN_TOKENS = (
    "orca_watch",
    "orca_dispatch",
    "orca_execution",
    "orca.ps1",
    "비-Orca",
)


def main() -> int:
    rows: list[tuple[str, bool, str]] = []
    is_dev_repo = (ROOT / "public" / "export.toml").is_file() and (ROOT / "scripts" / "export_public.py").is_file()
    preserved_paths = PRESERVED_COMMON_PATHS + (PRESERVED_DEV_ONLY_PATHS if is_dev_repo else ())

    # A1: 폐기된 Orca 도구 · 스크립트 · 전용 셀프테스트 삭제 확인
    still_present = [rel for rel in DELETED_PATHS if (ROOT / rel).exists()]
    rows.append((
        "A1 Orca 폐기 도구 · 스크립트 · 전용 셀프테스트 9개 삭제",
        not still_present,
        f"present={still_present}",
    ))

    # A2: 보존 대상 파일 유지 확인 (상류 전용 경로는 dev 저장소에서만 확인)
    missing_preserved = [rel for rel in preserved_paths if not (ROOT / rel).is_file()]
    rows.append((
        "A2 실험 사례 · 수동 실행 경로 · 피드백/사전점검/출처대조 도구 보존",
        not missing_preserved,
        f"missing={missing_preserved}",
    ))

    # A3: execution.py CLI 에서 orca_execution import 제거 및 --runner orca/생략 시 manual-* 안내 후 실패
    exec_src = (ROOT / "harness/execution.py").read_text(encoding="utf-8")
    r_orca = subprocess.run(
        [
            PY, "harness/execution.py", "start",
            "--wo", "WO-T", "--slice", "S1", "--role", "implementer",
            "--base", "0" * 40, "--approval-ref", "ref", "--runner", "orca",
        ],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    r_none = subprocess.run(
        [
            PY, "harness/execution.py", "start",
            "--wo", "WO-T", "--slice", "S1", "--role", "implementer",
            "--base", "0" * 40, "--approval-ref", "ref",
        ],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "A3 execution.py: orca_execution import 없음 · --runner orca/생략 시 manual-start 안내 및 실패",
        "orca_execution" not in exec_src
        and r_orca.returncode != 0 and "manual-start" in (r_orca.stdout + r_orca.stderr)
        and r_none.returncode != 0 and "manual-start" in (r_none.stdout + r_none.stderr),
        f"has_import={'orca_execution' in exec_src} rc_orca={r_orca.returncode} rc_none={r_none.returncode} err={r_orca.stderr.strip()[:200]}",
    ))

    # A4: preflight_agents.py Orca 검사 제거 및 Codex/AGY 검사 정상 동작
    with tempfile.TemporaryDirectory(prefix="h217-pf-") as td:
        base = Path(td)
        codex_cfg = base / "config.toml"
        codex_cfg.write_text('sandbox_mode = "workspace-write"\napproval_policy = "on-request"\n', encoding="utf-8")
        agy_ok = base / "default-cli-project.json"
        agy_ok.write_text(json.dumps({"permissionGrants": {"permissionGrants": {"deny": ["command(*)"]}}}), encoding="utf-8")
        r_pf_ok = subprocess.run(
            [PY, "adapters/tools/preflight_agents.py", "--codex-config", str(codex_cfg), "--agy-project", str(agy_ok)],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        agy_bad = base / "agy-bad.json"
        agy_bad.write_text(json.dumps({"permissionGrants": {"permissionGrants": {"deny": []}}}), encoding="utf-8")
        r_pf_bad = subprocess.run(
            [PY, "adapters/tools/preflight_agents.py", "--codex-config", str(codex_cfg), "--agy-project", str(agy_bad)],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        r_pf_flag = subprocess.run(
            [PY, "adapters/tools/preflight_agents.py", "--orca-db", str(base / "x.db")],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        pf_src = (ROOT / "adapters/tools/preflight_agents.py").read_text(encoding="utf-8")
        rows.append((
            "A4 preflight_agents.py: Orca 인자/옵션 제거 · Codex/AGY PASS/FAIL 정상",
            "check_orca" not in pf_src
            and "sqlite3" not in pf_src
            and r_pf_ok.returncode == 0
            and r_pf_bad.returncode == 1
            and r_pf_flag.returncode != 0,
            f"ok={r_pf_ok.returncode} bad={r_pf_bad.returncode} flag={r_pf_flag.returncode} out={r_pf_ok.stdout[:200]}",
        ))

    # A6: step.py · delegate_feedback.py 에 폐기 Orca 표기 0건
    bad_hits: list[str] = []
    for rel in CLEAN_CODE_PATHS:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for tok in FORBIDDEN_TOKENS:
            if tok in text:
                bad_hits.append(f"{rel}:{tok}")
    rows.append((
        "A6 도구 코드에 폐기 Orca 표기 0건",
        not bad_hits,
        f"hits={bad_hits}",
    ))

    # A7: selftest_weights.json 에서 삭제된 4개 키 제거
    weights = json.loads((ROOT / "harness/selftest_weights.json").read_text(encoding="utf-8"))
    stale_keys = [
        k for k in (
            "check_orca_watch_cases",
            "check_orca_manual_launch_cases",
            "check_h78_run_step_cases",
            "check_execution_observation_cases",
        )
        if k in weights
    ]
    rows.append((
        "A7 harness/selftest_weights.json 삭제된 셀프테스트 키 4개 제거",
        not stale_keys,
        f"stale={stale_keys}",
    ))

    # A8: collect_usage.py 미사용 --execution-id 및 validate_execution_contract 제거 (WO-H218)
    cu_src = (ROOT / "adapters/tools/collect_usage.py").read_text(encoding="utf-8")
    r_cu_flag = subprocess.run(
        [PY, "adapters/tools/collect_usage.py", "--wo", "WO-1", "--role", "implementer", "--execution-id", "x"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "A8 collect_usage.py: validate_execution_contract · --execution-id 제거",
        "validate_execution_contract" not in cu_src
        and "--execution-id" not in cu_src
        and r_cu_flag.returncode == 2
        and "unrecognized arguments" in (r_cu_flag.stdout + r_cu_flag.stderr),
        f"has_fn={'validate_execution_contract' in cu_src} has_flag={'--execution-id' in cu_src} rc={r_cu_flag.returncode} err={r_cu_flag.stderr[:180]}",
    ))

    # A9: preflight_agents.py 미사용 상수/함수 제거 (WO-H218)
    pf_src2 = (ROOT / "adapters/tools/preflight_agents.py").read_text(encoding="utf-8")
    dead_tokens = [tok for tok in ("ALWAYS_SHOWN", "classify_args", "BYPASS_MARKS", "split_args") if tok in pf_src2]
    rows.append((
        "A9 preflight_agents.py: 미사용 ALWAYS_SHOWN · classify_args · BYPASS_MARKS · split_args 제거",
        not dead_tokens,
        f"dead={dead_tokens}",
    ))

    # A10 (r2 B1): 소비 저장소 모양(scripts/check_delegation.py · public/export.toml 없음)에서 check_delegation_cases.py 종료 0
    with tempfile.TemporaryDirectory(prefix="h218-cd-") as td_cd:
        fake_consumer = Path(td_cd)
        st_dir = fake_consumer / "harness" / "selftest"
        st_dir.mkdir(parents=True)
        (st_dir / "check_delegation_cases.py").write_bytes(
            (ROOT / "harness/selftest/check_delegation_cases.py").read_bytes()
        )
        r_cd = subprocess.run(
            [PY, "harness/selftest/check_delegation_cases.py"],
            cwd=fake_consumer, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        rows.append((
            "A10 (r2 B1) 소비 저장소에서 check_delegation_cases.py SKIP 시 종료 0",
            r_cd.returncode == 0 and "SKIP G3" in r_cd.stdout,
            f"rc={r_cd.returncode} out={r_cd.stdout.strip()[:200]} err={r_cd.stderr.strip()[:200]}",
        ))

    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(f"{'OK ' if ok else 'BAD'} {name}" + ("" if ok else f"  — {detail[:320]}"))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
