"""WO-H319 자기 검사: selftest_runner --priority 연결 및 test_priority flaky 자동 해제 검증.

검증 케이스:
  PR01  기본 모드(--priority 미지정) 하위 호환: 기존 LPT 순서 · priority 요약 미출력 · 이력 미생성
  PR02  --priority --changed harness/board_items.py -> check_h255_board_items_cases Tier 1 승격 · 전수 실행(누락 0)
  PR03  --priority --sequential -> workers=1 · 우선순위 순서 실행(LPT 및 이름순보다 우선) · Tier 내 LPT 유지
  PR04  --priority --fail-fast TTFF 실측 비교(빠른 변경 실패 1개 + 느린 무관 통과 여러 개 vs 기본 LPT)
  PR05  이력 영속화 · 직전 실패 테스트 다음 실행 Tier 1 승격 · --fail-fast KILLED 결과 기록 제외
  PR06  --changed 생략 시 git diff HEAD + 미추적(무시 제외) 파일 자동 감지
  PR07  flaky 자동 해제(FLAKY_CLEAR_STREAK=5): 4회 유지 · 실패/반전 시 리셋 · 5회 연속 clean pass 해제 및 이력 보존
  PR08  손상된/쓰기 불가 --priority-history fail-safe: stderr 경고 · 종료 코드(0) 보존
  PR09  --shard K/N + --priority 호환: 합집합=전체 · 중복 0 · 누락 0 · 샤드 내부 우선순위 정렬
  PR10  Tier 2 승격(유효 결함 검출) 및 flaky 테스트의 Tier 3 강등(건너뛰지 않고 전수 실행)
  PR11  (r1-1) --priority 미지정 시 test_priority 없이도 독립 실행 가능(지연 import)
  PR12  (r1-2) 기존 비-이력 파일(selftest_weights.json) 및 손상 파일 바이트 보존(덮어쓰기 거부)
  PR13  (r1-3) ENV 결과(최초 실패 + 재실행 통과)는 clean_pass_streak 를 리셋하며 flaky 해제 불가
  PR14  (r1-4) 미추적 파일 내용 변경 시 다른 dirty_fp(내용 해시) -> false flaky 미발생 · valid_catches=1
  PR15  (r1-5) 형식 오류 필드("last_failed": "false" 등) 엄격 거부 · 경고 · Tier 1 오승격 방지
  PR16  (r2-1) 저장소 내부 미추적 --priority-history 및 .lock 파일은 dirty_fp 에서 제외
  PR17  (r2-2) non-nullable 필드("flaky": null 등) 엄격 거부 · 경고 · 원본 보존 · Tier 2 오승격 방지
  PR18  (r2-3) 거대 정수(10**400) OverflowError 방지 · 경고 · 원본 보존 · 테스트 정상 실행(종료 0)
  PR19  (r3-1) 저장소 내부 --log-dir + --priority-history(미추적)도 dirty_fp=='clean' 및 flaky 검출
  PR20  (r3-2) first_killers=10**400 등 거대 카운터 거부 · 경고 · 원본 바이트 보존 · 종료 0
  PR21  (r4-1) 기존 산출물이 쌓인 --log-dir <repo>/logs 에서 widget.py 만 changed=1, T1=1
  PR22  (r4-2) --log-dir <repo.parent> 미추적 소스 수정 구분 & --log-dir <repo> clean flaky 판정
  PR23  (r4-3) runs=10**15 경계 초과 시 사후 검증 차단 · 경고 · 바이트 보존 · 다음 실행 정상 로드
  PR24  (r5-1) --log-dir <repo> 에서 추적 check_fixture.out 및 미추적 check_user.out 미제외
  PR25  (r5-2) Windows 긴 경로(210개, >38KB) 안전 diff 및 unknown 상태 오염 방지
  PR26  (r5-3) 이력 원자적 임시파일(.history.json.*.tmp / ..history.json.*.tmp) 변경·지문 제외
  PR27  (r6-1) 혼합 unknown 전이 매트릭스(a:unknown->a:clean, a:clean->a:unknown, a:unknown->b:clean, a:unknown->b:unknown)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "harness" / "selftest_runner.py"
HARNESS_DIR = ROOT / "harness"
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
import test_priority  # noqa: E402

PY = sys.executable

HEAD = (
    'import os, sys, time\n'
    'open(os.environ["ORDER_FILE"], "a", encoding="utf-8").write(os.path.basename(__file__)[:-3] + "\\n")\n'
)
PASS = HEAD + 'print("1/1 통과")\n'
FAIL = HEAD + 'print("BAD fail")\nsys.exit(2)\n'


def _make_suite(td: Path, files: dict[str, str], *, git: bool = False) -> tuple[Path, Path, Path, Path]:
    root = td / "root"
    (root / "harness" / "selftest").mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (root / "harness" / "selftest" / f"{name}.py").write_bytes(body.encode("utf-8"))
    if git:
        g = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false"]
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run([*g, "add", "-A"], cwd=root, check=True)
        subprocess.run([*g, "commit", "-qm", "init"], cwd=root, check=True)
    return root, td / "logs", td / "order.txt", td / "history.json"


def _write_times(logs: Path, seconds_by_name: dict[str, float]) -> None:
    logs.mkdir(parents=True, exist_ok=True)
    doc = {"files": [{"name": k, "seconds": v} for k, v in seconds_by_name.items()]}
    (logs / "selftest-times.json").write_bytes((json.dumps(doc) + "\n").encode("utf-8"))


def _run_runner(root: Path, logs: Path, order: Path, *args: str) -> tuple[subprocess.CompletedProcess, float]:
    env = dict(os.environ, ORDER_FILE=str(order))
    t0 = time.monotonic()
    proc = subprocess.run(
        [PY, str(RUNNER), "--root", str(root), "--log-dir", str(logs), "--python", PY, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=180,
    )
    elapsed = time.monotonic() - t0
    return proc, elapsed


def _order_of(order: Path) -> list[str]:
    if not order.exists():
        return []
    return [ln.strip() for ln in order.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _parse_priority_line(stdout: str) -> tuple[int, int, int, int] | None:
    m = re.search(r"^priority: T1=(\d+) T2=(\d+) T3=(\d+) \(changed=(\d+)\)$", stdout, re.MULTILINE)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))


def test_pr01_default_mode_unchanged(tmp: Path) -> None:
    root, logs, order, hist = _make_suite(
        tmp,
        {"check_alpha": PASS, "check_beta": PASS, "check_gamma": PASS},
    )
    _write_times(logs, {"check_alpha": 1.0, "check_beta": 10.0, "check_gamma": 5.0})
    p, _ = _run_runner(root, logs, order, "--workers", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    assert _order_of(order) == ["check_beta", "check_gamma", "check_alpha"], _order_of(order)
    assert "priority:" not in p.stdout, p.stdout
    assert not hist.exists()
    assert not test_priority.default_history_path(root).exists()


def test_pr02_changed_promotes_board_items_and_runs_all(tmp: Path) -> None:
    root, logs, order, hist = _make_suite(
        tmp,
        {
            "check_alpha": PASS,
            "check_h255_board_items_cases": PASS,
            "check_zzz_heavy": PASS,
        },
    )
    _write_times(logs, {
        "check_alpha": 5.0,
        "check_h255_board_items_cases": 0.1,
        "check_zzz_heavy": 12.0,
    })
    p, _ = _run_runner(
        root,
        logs,
        order,
        "--workers", "1",
        "--priority",
        "--changed", "harness/board_items.py",
        "--priority-history", str(hist),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert _parse_priority_line(p.stdout) == (1, 0, 2, 1), p.stdout
    assert "DONE 3/3 (FAIL 0, TIMEOUT 0, ENV 0)" in p.stdout, p.stdout
    ran = _order_of(order)
    # Tier 1 first, then Tier 3 in LPT order (weight 12.0 before 5.0)
    assert ran == ["check_h255_board_items_cases", "check_zzz_heavy", "check_alpha"], ran
    assert hist.is_file()


def test_pr03_priority_with_sequential_runs_workers_one_in_priority_order(tmp: Path) -> None:
    root, logs, order, hist = _make_suite(
        tmp,
        {
            "check_a_slow": PASS,
            "check_b_mid": PASS,
            "check_c_changed": PASS,
            "check_d_tier2": PASS,
        },
    )
    _write_times(logs, {
        "check_a_slow": 20.0,
        "check_b_mid": 10.0,
        "check_c_changed": 0.5,
        "check_d_tier2": 1.0,
    })
    # Make check_d_tier2 a Tier 2 valid catcher (pass -> fail -> pass)
    tid_d = "harness/selftest/check_d_tier2.py"
    for idx, (sha, out) in enumerate((("c0", "pass"), ("c1", "fail"), ("c2", "pass"))):
        test_priority.record_run(
            hist,
            commit_sha=sha,
            dirty_fp="clean",
            tests={tid_d: {"outcome": out, "seconds": 1.0}},
            now_ts=100.0 + idx,
        )
    p, _ = _run_runner(
        root,
        logs,
        order,
        "--sequential",
        "--priority",
        "--changed", "harness/c_changed.py",
        "--priority-history", str(hist),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert _parse_priority_line(p.stdout) == (1, 1, 2, 1), p.stdout
    ran = _order_of(order)
    # Priority overrides alphabetical/LPT: T1(c) -> T2(d) -> T3(a:20s, b:10s)
    assert ran == ["check_c_changed", "check_d_tier2", "check_a_slow", "check_b_mid"], ran


def test_pr04_measurable_ttff_speedup_vs_default_lpt(tmp: Path) -> None:
    slow_pass = HEAD + 'time.sleep(1.5)\nprint("1/1 통과")\n'
    fast_fail = HEAD + 'time.sleep(0.05)\nprint("BAD regression")\nsys.exit(2)\n'
    files = {
        "check_fast_target": fast_fail,
        "check_slow_1": slow_pass,
        "check_slow_2": slow_pass,
        "check_slow_3": slow_pass,
    }
    weights = {
        "check_fast_target": 0.1,
        "check_slow_1": 10.0,
        "check_slow_2": 9.0,
        "check_slow_3": 8.0,
    }

    # Baseline: default LPT + --fail-fast (workers=1 makes TTFF deterministic)
    root_base, logs_base, order_base, _ = _make_suite(tmp / "base", files)
    _write_times(logs_base, weights)
    p_base, ttff_base = _run_runner(root_base, logs_base, order_base, "--workers", "1", "--fail-fast")

    # Priority: --priority --changed fast_target --fail-fast
    root_prio, logs_prio, order_prio, hist_prio = _make_suite(tmp / "prio", files)
    _write_times(logs_prio, weights)
    p_prio, ttff_prio = _run_runner(
        root_prio,
        logs_prio,
        order_prio,
        "--workers", "1",
        "--fail-fast",
        "--priority",
        "--changed", "harness/fast_target.py",
        "--priority-history", str(hist_prio),
    )

    assert p_base.returncode == 1, p_base.stdout + p_base.stderr
    assert p_prio.returncode == 1, p_prio.stdout + p_prio.stderr
    assert _order_of(order_base) == ["check_slow_1", "check_slow_2", "check_slow_3", "check_fast_target"]
    assert _order_of(order_prio) == ["check_fast_target"]
    assert ttff_prio < ttff_base * 0.5, f"expected >=2x TTFF speedup: base={ttff_base:.2f}s prio={ttff_prio:.2f}s"
    speedup = ttff_base / max(ttff_prio, 0.001)
    print(f"  TTFF measured: default_lpt={ttff_base:.2f}s priority={ttff_prio:.2f}s ({speedup:.1f}x faster)")


def test_pr05_history_persists_last_failed_and_excludes_killed(tmp: Path) -> None:
    root, logs, order, hist = _make_suite(
        tmp,
        {
            "check_alpha": PASS,
            "check_beta": FAIL,
            "check_gamma": PASS,
        },
    )
    _write_times(logs, {"check_alpha": 10.0, "check_beta": 0.5, "check_gamma": 5.0})

    # Run 1: fails check_beta -> recorded as last_failed=True
    p1, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(hist),
    )
    assert p1.returncode == 1, p1.stdout + p1.stderr
    h1 = test_priority.load_history(hist)
    assert h1["tests"]["harness/selftest/check_beta.py"]["last_failed"] is True
    assert h1["tests"]["harness/selftest/check_alpha.py"]["last_failed"] is False

    # Run 2: no --changed -> check_beta promoted to Tier 1 automatically via history!
    order.unlink(missing_ok=True)
    (root / "harness" / "selftest" / "check_beta.py").write_bytes(PASS.encode("utf-8"))
    p2, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(hist),
    )
    assert p2.returncode == 0, p2.stdout + p2.stderr
    assert _parse_priority_line(p2.stdout) == (1, 0, 2, 0), p2.stdout
    assert _order_of(order)[0] == "check_beta", _order_of(order)

    # Fail-fast with KILLED sibling: KILLED test must NOT be recorded in priority history
    hang = HEAD + 'time.sleep(60)\n'
    quick_fail = HEAD + 'time.sleep(0.4)\nprint("BAD quick")\nsys.exit(2)\n'
    root_k, logs_k, order_k, hist_k = _make_suite(
        tmp / "killed",
        {"check_hang": hang, "check_quick_fail": quick_fail},
    )
    _write_times(logs_k, {"check_hang": 10.0, "check_quick_fail": 9.0})
    pk, _ = _run_runner(
        root_k, logs_k, order_k,
        "--workers", "2",
        "--fail-fast",
        "--priority",
        "--priority-history", str(hist_k),
    )
    assert pk.returncode == 1 and "KILLED" in pk.stdout, pk.stdout + pk.stderr
    hk = test_priority.load_history(hist_k)
    assert "harness/selftest/check_quick_fail.py" in hk["tests"], hk["tests"]
    assert "harness/selftest/check_hang.py" not in hk["tests"], hk["tests"]


def test_pr06_auto_detect_changed_files_from_git(tmp: Path) -> None:
    root, logs, order, hist = _make_suite(
        tmp,
        {
            "check_alpha": PASS,
            "check_widget_cases": PASS,
            "check_new_gadget_cases": PASS,
            "check_ignored_cases": PASS,
        },
        git=True,
    )
    (root / "harness").mkdir(exist_ok=True)
    (root / "harness" / "widget.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    (root / ".gitignore").write_text("harness/ignored.py\n", encoding="utf-8", newline="\n")
    g = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false"]
    subprocess.run([*g, "add", "harness/widget.py", ".gitignore"], cwd=root, check=True)
    subprocess.run([*g, "commit", "-qm", "add widget"], cwd=root, check=True)

    # Modify tracked file + add untracked non-ignored file + add ignored file
    (root / "harness" / "widget.py").write_text("x = 2\n", encoding="utf-8", newline="\n")
    (root / "harness" / "gadget.py").write_text("y = 1\n", encoding="utf-8", newline="\n")
    (root / "harness" / "ignored.py").write_text("z = 1\n", encoding="utf-8", newline="\n")

    _write_times(logs, {
        "check_alpha": 20.0,
        "check_widget_cases": 1.0,
        "check_new_gadget_cases": 2.0,
        "check_ignored_cases": 15.0,
    })
    p, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(hist),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert _parse_priority_line(p.stdout) == (2, 0, 2, 2), p.stdout
    ran = _order_of(order)
    assert set(ran[:2]) == {"check_widget_cases", "check_new_gadget_cases"}, ran
    assert ran[:2] == ["check_new_gadget_cases", "check_widget_cases"], ran
    assert ran[2:] == ["check_alpha", "check_ignored_cases"], ran


def test_pr07_flaky_auto_clear_after_streak(tmp: Path) -> None:
    hp = tmp / "flaky_history.json"
    tid = "harness/selftest/check_flaky.py"

    assert test_priority.FLAKY_CLEAR_STREAK == 5

    # Step 1: Build a valid catch first (c0 pass -> c1 fail -> c2 pass) so Tier 2 eligibility can be checked later
    test_priority.record_run(hp, commit_sha="c0", dirty_fp="clean", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=1.0)
    test_priority.record_run(hp, commit_sha="c1", dirty_fp="clean", tests={tid: {"outcome": "fail", "seconds": 0.1}}, now_ts=2.0)
    test_priority.record_run(hp, commit_sha="c2", dirty_fp="clean", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=3.0)

    # Step 2: Flip on same state (c3: pass then fail) -> flaky=True
    test_priority.record_run(hp, commit_sha="c3", dirty_fp="same", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=10.0)
    h_flip = test_priority.record_run(hp, commit_sha="c3", dirty_fp="same", tests={tid: {"outcome": "fail", "seconds": 0.1}}, now_ts=11.0)
    rec = h_flip["tests"][tid]
    assert rec["flaky"] is True
    assert rec["flaky_count"] == 1
    assert rec["clean_pass_streak"] == 0
    assert tid in test_priority.compute_priority_plan(hp)["flaky_ids"]
    assert tid not in test_priority.compute_priority_plan(hp)["tier2_ids"]

    # Step 3: 4 consecutive clean passes -> STILL flaky
    for i in range(4):
        h_mid = test_priority.record_run(
            hp, commit_sha=f"p{i}", dirty_fp="clean", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=20.0 + i
        )
        assert h_mid["tests"][tid]["flaky"] is True
        assert h_mid["tests"][tid]["clean_pass_streak"] == i + 1

    # Step 4: Failure resets streak to 0 and keeps flaky=True
    h_fail = test_priority.record_run(
        hp, commit_sha="pf", dirty_fp="clean", tests={tid: {"outcome": "fail", "seconds": 0.1}}, now_ts=30.0
    )
    assert h_fail["tests"][tid]["flaky"] is True
    assert h_fail["tests"][tid]["clean_pass_streak"] == 0

    # Step 5: 3 clean passes then pass on ALREADY-flaky state c3:same resets streak to 0
    for i in range(3):
        test_priority.record_run(
            hp, commit_sha=f"q{i}", dirty_fp="clean", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=40.0 + i
        )
    h_old_flaky_state = test_priority.record_run(
        hp, commit_sha="c3", dirty_fp="same", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=45.0
    )
    assert h_old_flaky_state["tests"][tid]["flaky"] is True
    assert h_old_flaky_state["tests"][tid]["clean_pass_streak"] == 0

    # Step 6: 5 consecutive clean passes -> auto-clears flaky while preserving history auditability!
    h_cleared = {}
    for i in range(5):
        h_cleared = test_priority.record_run(
            hp, commit_sha=f"s{i}", dirty_fp="clean", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=50.0 + i
        )
        if i < 4:
            assert h_cleared["tests"][tid]["flaky"] is True
    rec_final = h_cleared["tests"][tid]
    assert rec_final["flaky"] is False
    assert rec_final["clean_pass_streak"] == 5
    assert rec_final["flaky_count"] >= 1, "flaky_count must remain preserved for auditability"
    assert rec_final["state_outcomes"]["c3:same"] == ["pass", "fail"], "state_outcomes must remain preserved"
    assert rec_final["flaky_cleared_ts"] == 54.0

    # Pass #6 does not overwrite flaky_cleared_ts
    h_after = test_priority.record_run(
        hp, commit_sha="s5", dirty_fp="clean", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=99.0
    )
    assert h_after["tests"][tid]["flaky_cleared_ts"] == 54.0

    # Cleared test is eligible for Tier 2 again
    plan = test_priority.compute_priority_plan(hp)
    assert tid not in plan["flaky_ids"]
    assert tid in plan["tier2_ids"]


def test_pr08_corrupt_and_unwritable_history_fail_safe(tmp: Path) -> None:
    root, logs, order, hist = _make_suite(tmp, {"check_a": PASS, "check_b": PASS})

    # Corrupt JSON history -> warns on stderr, exit code 0 preserved, original bytes preserved
    bad_bytes = b"{not valid json!!!\n"
    hist.write_bytes(bad_bytes)
    p_corrupt, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(hist),
    )
    assert p_corrupt.returncode == 0, p_corrupt.stdout + p_corrupt.stderr
    assert "경고:" in p_corrupt.stderr and "손상" in p_corrupt.stderr, p_corrupt.stderr
    assert "DONE 2/2 (FAIL 0, TIMEOUT 0, ENV 0)" in p_corrupt.stdout, p_corrupt.stdout
    assert hist.read_bytes() == bad_bytes, "corrupt history file must be preserved byte-for-byte"

    # Unwritable history path (directory instead of file) -> warns on stderr, exit code 0 preserved
    dir_hist = tmp / "hist_is_dir"
    dir_hist.mkdir()
    order.unlink(missing_ok=True)
    p_unwritable, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(dir_hist),
    )
    assert p_unwritable.returncode == 0, p_unwritable.stdout + p_unwritable.stderr
    assert "경고:" in p_unwritable.stderr, p_unwritable.stderr
    assert "DONE 2/2 (FAIL 0, TIMEOUT 0, ENV 0)" in p_unwritable.stdout, p_unwritable.stdout


def test_pr09_shard_plus_priority_compatibility(tmp: Path) -> None:
    names = ["check_a", "check_b", "check_c", "check_d", "check_e", "check_f"]
    weights = {"check_a": 10, "check_b": 9, "check_c": 2, "check_d": 2, "check_e": 1, "check_f": 1}
    root, _, _, _ = _make_suite(tmp, {n: PASS for n in names})
    (root / "harness" / "selftest_weights.json").write_bytes((json.dumps(weights) + "\n").encode("utf-8"))

    # Expected shards for N=2: {a, d, f} vs {b, c, e}. Change d and e so they jump to Tier 1 inside their own shards!
    seen_all: list[str] = []
    for k in (1, 2):
        logs_k = tmp / f"logs_{k}"
        order_k = tmp / f"order_{k}.txt"
        hist_k = tmp / f"hist_{k}.json"
        p, _ = _run_runner(
            root, logs_k, order_k,
            "--shard", f"{k}/2",
            "--workers", "1",
            "--priority",
            "--changed", "harness/d.py",
            "--changed", "harness/e.py",
            "--priority-history", str(hist_k),
        )
        assert p.returncode == 0, p.stdout + p.stderr
        ran = _order_of(order_k)
        assert len(ran) == 3, ran
        if k == 1:
            assert set(ran) == {"check_a", "check_d", "check_f"}, ran
            assert ran[0] == "check_d", ran
            assert _parse_priority_line(p.stdout) == (1, 0, 2, 2), p.stdout
        else:
            assert set(ran) == {"check_b", "check_c", "check_e"}, ran
            assert ran[0] == "check_e", ran
            assert _parse_priority_line(p.stdout) == (1, 0, 2, 2), p.stdout
        seen_all.extend(ran)

    assert len(seen_all) == len(names)
    assert set(seen_all) == set(names)


def test_pr10_tier2_promotion_and_flaky_still_executed(tmp: Path) -> None:
    root, logs, order, hist = _make_suite(
        tmp,
        {
            "check_plain": PASS,
            "check_catcher": PASS,
            "check_flaky": PASS,
        },
    )
    _write_times(logs, {"check_plain": 10.0, "check_catcher": 1.0, "check_flaky": 8.0})
    tid_catch = "harness/selftest/check_catcher.py"
    tid_flaky = "harness/selftest/check_flaky.py"

    # check_catcher: valid catch -> Tier 2
    for idx, (sha, out) in enumerate((("c0", "pass"), ("c1", "fail"), ("c2", "pass"))):
        test_priority.record_run(
            hist, commit_sha=sha, dirty_fp="clean", tests={tid_catch: {"outcome": out, "seconds": 1.0}}, now_ts=10.0 + idx
        )
    # check_flaky: flip on same state, then pass -> flaky (excluded from Tier 2, lands in Tier 3, NOT skipped)
    test_priority.record_run(hist, commit_sha="f1", dirty_fp="same", tests={tid_flaky: {"outcome": "pass", "seconds": 8.0}}, now_ts=20.0)
    test_priority.record_run(hist, commit_sha="f1", dirty_fp="same", tests={tid_flaky: {"outcome": "fail", "seconds": 8.0}}, now_ts=21.0)
    test_priority.record_run(hist, commit_sha="f2", dirty_fp="clean", tests={tid_flaky: {"outcome": "pass", "seconds": 8.0}}, now_ts=22.0)

    p, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(hist),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert _parse_priority_line(p.stdout) == (0, 1, 2, 0), p.stdout
    assert _order_of(order) == ["check_catcher", "check_plain", "check_flaky"], _order_of(order)
    assert "DONE 3/3 (FAIL 0, TIMEOUT 0, ENV 0)" in p.stdout, p.stdout


def test_pr11_standalone_runner_without_test_priority(tmp: Path) -> None:
    """r1-1: test_priority.py 없이 selftest_runner.py(+textio.py) 만으로도 기본 모드 정상 동작."""
    isolated = tmp / "isolated_harness"
    isolated.mkdir()
    shutil.copy2(RUNNER, isolated / "selftest_runner.py")
    shutil.copy2(HARNESS_DIR / "textio.py", isolated / "textio.py")
    root, logs, order, _ = _make_suite(tmp, {"check_a": PASS, "check_b": PASS})
    env = dict(os.environ, ORDER_FILE=str(order))
    p = subprocess.run(
        [PY, str(isolated / "selftest_runner.py"), "--root", str(root), "--log-dir", str(logs), "--python", PY],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=120,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "DONE 2/2 (FAIL 0, TIMEOUT 0, ENV 0)" in p.stdout, p.stdout


def test_pr12_non_history_file_preserved_byte_for_byte(tmp: Path) -> None:
    """r1-2: 기존 비-이력 JSON(예: selftest_weights.json) 지정 시 경고 + 바이트 보존 + 종료 코드 0."""
    root, logs, order, _ = _make_suite(tmp, {"check_a": PASS, "check_b": PASS})
    weights_file = root / "harness" / "selftest_weights.json"
    orig_bytes = b'{\n  "check_a": 1.25,\n  "check_b": 2.5\n}\n'
    weights_file.write_bytes(orig_bytes)

    p, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(weights_file),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "경고:" in p.stderr and "원본 보존" in p.stderr, p.stderr
    assert weights_file.read_bytes() == orig_bytes, "non-history file must NOT be overwritten"

    # Direct record_run call must also refuse to overwrite invalid existing file
    raised = False
    try:
        test_priority.record_run(
            weights_file,
            commit_sha="c1",
            dirty_fp="clean",
            tests={"harness/selftest/check_a.py": {"outcome": "pass", "seconds": 0.1}},
        )
    except ValueError:
        raised = True
    assert raised, "record_run must raise ValueError instead of overwriting non-history file"
    assert weights_file.read_bytes() == orig_bytes


def test_pr13_env_retry_does_not_clear_flaky(tmp: Path) -> None:
    """r1-3: 4회 clean pass 후 ENV(최초 실패 + 단독 재실행 통과) 1회는 clean_pass_streak 리셋 및 flaky 유지."""
    flaky_env_body = (
        HEAD
        + 'mark = os.environ["ORDER_FILE"] + ".env_once"\n'
        + 'if not os.path.exists(mark):\n'
        + '    open(mark, "w", encoding="utf-8").write("x")\n'
        + '    print("FIRST-FAIL")\n'
        + '    sys.exit(2)\n'
        + 'print("1/1 통과")\n'
    )
    root, logs, order, hist = _make_suite(tmp, {"check_flaky": flaky_env_body})
    tid = "harness/selftest/check_flaky.py"

    # Mark flaky via same-state flip, then 4 consecutive clean passes (streak=4)
    test_priority.record_run(hist, commit_sha="f0", dirty_fp="same", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=1.0)
    test_priority.record_run(hist, commit_sha="f0", dirty_fp="same", tests={tid: {"outcome": "fail", "seconds": 0.1}}, now_ts=2.0)
    for i in range(4):
        h = test_priority.record_run(
            hist, commit_sha=f"p{i}", dirty_fp="clean", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=10.0 + i
        )
        assert h["tests"][tid]["flaky"] is True
        assert h["tests"][tid]["clean_pass_streak"] == i + 1

    # 5th run produces ENV -> must NOT clear flaky, must reset streak to 0!
    p, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(hist),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "ENV 1" in p.stdout, p.stdout
    h_after = test_priority.load_history(hist)
    rec = h_after["tests"][tid]
    assert rec["flaky"] is True, f"ENV must NOT clear flaky: {rec}"
    assert rec["clean_pass_streak"] == 0, f"ENV must reset clean_pass_streak: {rec}"
    assert rec["last_outcome"] == "env", f"expected last_outcome='env': {rec}"


def test_pr14_untracked_file_content_hash_in_state_key(tmp: Path) -> None:
    """r1-4: 미추적 check_new.py 를 실패 -> 통과로 수정하면 다른 dirty_fp -> valid_catches=1, flaky=False."""
    root, logs, order, hist = _make_suite(tmp, {"check_base": PASS}, git=True)
    new_test = root / "harness" / "selftest" / "check_new.py"

    # Untracked failing check_new.py
    new_test.write_bytes(FAIL.encode("utf-8"))
    p1, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(hist),
    )
    assert p1.returncode == 1, p1.stdout + p1.stderr

    # Edit same untracked file to pass
    new_test.write_bytes(PASS.encode("utf-8"))
    p2, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(hist),
    )
    assert p2.returncode == 0, p2.stdout + p2.stderr
    h = test_priority.load_history(hist)
    rec = h["tests"]["harness/selftest/check_new.py"]
    assert rec["flaky"] is False, f"editing untracked file must not mark flaky: {rec}"
    assert rec["valid_catches"] == 1, f"expected valid_catches=1: {rec}"
    assert rec["last_failed"] is False, rec
    assert len({r["state_key"] for r in h["runs"]}) == 2, h["runs"]


def test_pr15_malformed_history_field_types_rejected(tmp: Path) -> None:
    """r1-5: 'last_failed': 'false' 같은 문자열 bool 은 거부·경고·원본 보존하며 Tier 1 오승격을 막는다."""
    root, logs, order, hist = _make_suite(tmp, {"check_heavy": PASS, "check_light": PASS})
    _write_times(logs, {"check_heavy": 10.0, "check_light": 1.0})

    bad_payload = {
        "schema": test_priority.SCHEMA_VERSION,
        "runs": [],
        "tests": {
            "harness/selftest/check_light.py": {
                "runs": 1,
                "fails": 0,
                "valid_catches": 0,
                "flaky": "false",
                "flaky_count": 0,
                "last_failed": "false",
                "last_outcome": "pass",
                "ewma_seconds": 1.0,
                "ewma_catch_rate": 0.0,
            }
        },
    }
    bad_bytes = (json.dumps(bad_payload, indent=2) + "\n").encode("utf-8")
    hist.write_bytes(bad_bytes)

    # Direct compute_priority_plan must NOT treat string "false" as True
    plan = test_priority.compute_priority_plan(hist)
    assert plan["tier1_ids"] == [], plan
    assert plan["flaky_ids"] == [], plan

    # Runner must warn, preserve file byte-for-byte, and NOT promote check_light to Tier 1
    p, _ = _run_runner(
        root, logs, order,
        "--workers", "1",
        "--priority",
        "--priority-history", str(hist),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "경고:" in p.stderr and ("last_failed" in p.stderr or "flaky" in p.stderr), p.stderr
    assert _parse_priority_line(p.stdout) == (0, 0, 2, 0), p.stdout
    assert _order_of(order) == ["check_heavy", "check_light"], _order_of(order)
    assert hist.read_bytes() == bad_bytes, "malformed history file must be preserved byte-for-byte"


def test_pr16_repo_internal_history_excluded_from_state_key(tmp: Path) -> None:
    """r2-1: 저장소 내부 미추적 history.json 및 history.json.lock 은 dirty_fp 계산에서 제외."""
    mark = tmp / "flip_once.mark"
    flip_body = (
        HEAD
        + f'if not os.path.exists({str(mark)!r}):\n'
        + f'    open({str(mark)!r}, "w", encoding="utf-8").write("x")\n'
        + '    print("BAD fail")\n'
        + '    sys.exit(2)\n'
        + 'print("1/1 통과")\n'
    )
    root, logs, order, _ = _make_suite(tmp, {"check_flaky": flip_body}, git=True)
    hist_inside = root / "history.json"
    (root / "history.json.lock").write_bytes(b"\0")

    pa, _ = _run_runner(root, logs, order, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_inside))
    pb, _ = _run_runner(root, logs, order, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_inside))
    assert pa.returncode == 1 and pb.returncode == 0, f"pa={pa.returncode} pb={pb.returncode}\n{pa.stdout}\n{pb.stdout}"
    h = test_priority.load_history(hist_inside)
    rec = h["tests"]["harness/selftest/check_flaky.py"]
    assert len({r["state_key"] for r in h["runs"]}) == 1, f"history.json/.lock must not alter state_key: {h['runs']}"
    assert all(r["dirty_fp"] == "clean" for r in h["runs"]), h["runs"]
    assert rec["flaky"] is True and rec["valid_catches"] == 0, rec


def test_pr17_flaky_null_rejected_and_preserved(tmp: Path) -> None:
    """r2-2: flaky: null 은 형식 오류로 거부 · 경고 · 원본 바이트 보존 · T2 승격 차단."""
    root, logs, order, hist = _make_suite(tmp, {"check_heavy": PASS, "check_light": PASS})
    _write_times(logs, {"check_heavy": 10.0, "check_light": 1.0})
    bad_payload = {
        "schema": test_priority.SCHEMA_VERSION,
        "runs": [],
        "tests": {
            "harness/selftest/check_light.py": {
                "runs": 3,
                "fails": 1,
                "valid_catches": 1,
                "flaky": None,
                "flaky_count": 0,
                "last_failed": False,
                "last_outcome": "pass",
                "ewma_seconds": 1.0,
                "ewma_catch_rate": 0.5,
                "state_outcomes": {},
            }
        },
    }
    bad_bytes = (json.dumps(bad_payload, indent=2) + "\n").encode("utf-8")
    hist.write_bytes(bad_bytes)

    plan = test_priority.compute_priority_plan(hist)
    assert plan["tier2_ids"] == [], plan

    p, _ = _run_runner(root, logs, order, "--workers", "1", "--priority", "--priority-history", str(hist))
    assert p.returncode == 0, p.stdout + p.stderr
    assert "경고:" in p.stderr and "flaky" in p.stderr, p.stderr
    assert _parse_priority_line(p.stdout) == (0, 0, 2, 0), p.stdout
    assert _order_of(order) == ["check_heavy", "check_light"], _order_of(order)
    assert hist.read_bytes() == bad_bytes, "history file with flaky: null must be preserved byte-for-byte"


def test_pr18_huge_json_int_overflow_handled_safely(tmp: Path) -> None:
    """r2-3: ewma_seconds=10**400 같은 거대 정수는 OverflowError 없이 거부 · 경고 · 원본 보존 · 종료 0."""
    root, logs, order, hist = _make_suite(tmp, {"check_a": PASS, "check_b": PASS})
    huge_int_str = str(10 ** 400)
    bad_bytes = (
        '{\n'
        '  "schema": 1,\n'
        '  "runs": [],\n'
        '  "tests": {\n'
        '    "harness/selftest/check_a.py": {\n'
        '      "runs": 1,\n'
        '      "fails": 0,\n'
        '      "valid_catches": 1,\n'
        '      "flaky": false,\n'
        '      "flaky_count": 0,\n'
        '      "last_failed": false,\n'
        '      "last_outcome": "pass",\n'
        f'      "ewma_seconds": {huge_int_str},\n'
        '      "ewma_catch_rate": 0.5,\n'
        '      "state_outcomes": {}\n'
        '    }\n'
        '  }\n'
        '}\n'
    ).encode("utf-8")
    hist.write_bytes(bad_bytes)

    plan = test_priority.compute_priority_plan(hist)
    assert plan["tier2_ids"] == [], plan

    p, _ = _run_runner(root, logs, order, "--workers", "1", "--priority", "--priority-history", str(hist))
    assert p.returncode == 0, p.stdout + p.stderr
    assert "경고:" in p.stderr and "ewma_seconds" in p.stderr, p.stderr
    assert "OverflowError" not in p.stderr and "Traceback" not in p.stderr, p.stderr
    assert "DONE 2/2 (FAIL 0, TIMEOUT 0, ENV 0)" in p.stdout, p.stdout
    assert hist.read_bytes() == bad_bytes, "history file with huge int must be preserved byte-for-byte"


def test_pr19_repo_internal_log_dir_and_history_excluded_from_state_key(tmp: Path) -> None:
    """r3-1: 저장소 내부 --log-dir 와 --priority-history 가 모두 미추적이어도 dirty_fp=='clean' 및 flaky 판정."""
    mark = tmp / "pr19_flip_once.mark"
    flip_body = (
        HEAD
        + f'if not os.path.exists({str(mark)!r}):\n'
        + f'    open({str(mark)!r}, "w", encoding="utf-8").write("x")\n'
        + '    print("BAD fail")\n'
        + '    sys.exit(2)\n'
        + 'print("1/1 통과")\n'
    )
    root, _, order, _ = _make_suite(tmp, {"check_flaky": flip_body}, git=True)
    log_inside = root / "logs"
    hist_inside = root / "history.json"
    (root / "history.json.lock").write_bytes(b"\0")

    pa, _ = _run_runner(root, log_inside, order, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_inside))
    pb, _ = _run_runner(root, log_inside, order, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_inside))
    assert pa.returncode == 1 and pb.returncode == 0, f"pa={pa.returncode} pb={pb.returncode}\n{pa.stdout}\n{pb.stdout}"
    h = test_priority.load_history(hist_inside)
    rec = h["tests"]["harness/selftest/check_flaky.py"]
    assert all(r["dirty_fp"] == "clean" for r in h["runs"]), h["runs"]
    assert len({r["state_key"] for r in h["runs"]}) == 1, h["runs"]
    assert rec["flaky"] is True and rec["valid_catches"] == 0, rec


def test_pr20_huge_first_killers_counter_rejected_and_preserved(tmp: Path) -> None:
    """r3-2: first_killers=10**400 엔트리 + 별도 last_failed=True 엔트리 -> 경고 · 원본 보존 · 종료 0."""
    root, logs, order, hist = _make_suite(tmp, {"check_a": PASS, "check_b": PASS})
    huge_int_str = str(10 ** 400)
    bad_bytes = (
        '{\n'
        '  "schema": 1,\n'
        '  "runs": [],\n'
        '  "tests": {\n'
        '    "harness/selftest/check_a.py": {\n'
        '      "runs": 2,\n'
        '      "fails": 1,\n'
        '      "valid_catches": 1,\n'
        '      "flaky": false,\n'
        '      "flaky_count": 0,\n'
        '      "last_failed": false,\n'
        '      "last_outcome": "pass",\n'
        '      "ewma_seconds": 0.5,\n'
        '      "ewma_catch_rate": 0.5,\n'
        f'      "first_killers": {huge_int_str},\n'
        '      "state_outcomes": {}\n'
        '    },\n'
        '    "harness/selftest/check_b.py": {\n'
        '      "runs": 1,\n'
        '      "fails": 1,\n'
        '      "valid_catches": 0,\n'
        '      "flaky": false,\n'
        '      "flaky_count": 0,\n'
        '      "last_failed": true,\n'
        '      "last_outcome": "fail",\n'
        '      "ewma_seconds": 0.5,\n'
        '      "ewma_catch_rate": 0.0,\n'
        '      "first_killers": 0,\n'
        '      "state_outcomes": {}\n'
        '    }\n'
        '  }\n'
        '}\n'
    ).encode("utf-8")
    hist.write_bytes(bad_bytes)

    plan = test_priority.compute_priority_plan(hist)
    assert plan["tier2_ids"] == [], plan
    assert plan["tier1_ids"] == ["harness/selftest/check_b.py"], plan

    p, _ = _run_runner(root, logs, order, "--workers", "1", "--priority", "--priority-history", str(hist))
    assert p.returncode == 0, p.stdout + p.stderr
    assert "경고:" in p.stderr and "first_killers" in p.stderr, p.stderr
    assert "OverflowError" not in p.stderr and "Traceback" not in p.stderr, p.stderr
    assert "DONE 2/2 (FAIL 0, TIMEOUT 0, ENV 0)" in p.stdout, p.stdout
    assert hist.read_bytes() == bad_bytes, "history file with huge first_killers must be preserved byte-for-byte"


def test_pr21_prior_log_dir_outputs_excluded_from_changed_detection(tmp: Path) -> None:
    """r4-1: 이전 실행이 채운 --log-dir <repo>/logs 상태에서 widget.py 만 추가 시 changed=1, T1=1."""
    root, _, order, _ = _make_suite(
        tmp,
        {"check_alpha": PASS, "check_widget": PASS, "check_other": PASS},
        git=True,
    )
    log_inside = root / "logs"
    hist_inside = root / "history.json"
    _write_times(log_inside, {"check_alpha": 10.0, "check_widget": 1.0, "check_other": 5.0})

    # Prior run populates logs/check_*.out, logs/selftest-times.json, history.json
    p1, _ = _run_runner(root, log_inside, order, "--workers", "1", "--priority", "--priority-history", str(hist_inside))
    assert p1.returncode == 0, p1.stdout + p1.stderr
    assert (log_inside / "check_alpha.out").is_file()
    assert (log_inside / "selftest-times.json").is_file()

    # Add only widget.py -> unrelated .out/selftest-times.json/history.json must NOT leak into changed_files
    (root / "harness" / "widget.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    p2, _ = _run_runner(root, log_inside, order, "--workers", "1", "--priority", "--priority-history", str(hist_inside))
    assert p2.returncode == 0, p2.stdout + p2.stderr
    assert _parse_priority_line(p2.stdout) == (1, 0, 2, 1), p2.stdout
    order.unlink(missing_ok=True)
    p3, _ = _run_runner(root, log_inside, order, "--workers", "1", "--priority", "--priority-history", str(hist_inside))
    assert p3.returncode == 0, p3.stdout + p3.stderr
    assert _order_of(order)[0] == "check_widget", _order_of(order)


def test_pr22_log_dir_ancestor_and_repo_root_placements(tmp: Path) -> None:
    """r4-2: (a) log_dir=repo.parent 미추적 소스 수정 -> valid_catches=1; (b) log_dir=repo -> clean flaky 검출."""
    # (a) Ancestor log_dir (root.parent) must exclude 0 repo files
    t_a = tmp / "case_a"
    root_a, _, order_a, hist_a = _make_suite(t_a, {"check_base": PASS}, git=True)
    new_test = root_a / "harness" / "selftest" / "check_new.py"
    log_parent = root_a.parent

    new_test.write_bytes(FAIL.encode("utf-8"))
    pa1, _ = _run_runner(root_a, log_parent, order_a, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_a))
    assert pa1.returncode == 1, pa1.stdout + pa1.stderr

    new_test.write_bytes(PASS.encode("utf-8"))
    pa2, _ = _run_runner(root_a, log_parent, order_a, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_a))
    assert pa2.returncode == 0, pa2.stdout + pa2.stderr
    ha = test_priority.load_history(hist_a)
    rec_a = ha["tests"]["harness/selftest/check_new.py"]
    assert rec_a["flaky"] is False and rec_a["valid_catches"] == 1 and rec_a["last_failed"] is False, rec_a
    assert len({r["state_key"] for r in ha["runs"]}) == 2, ha["runs"]

    # (b) log_dir == root must exclude only direct runner outputs (selftest-times.json, check_*.out)
    t_b = tmp / "case_b"
    mark = tmp / "pr22_flip_once.mark"
    flip_body = (
        HEAD
        + f'if not os.path.exists({str(mark)!r}):\n'
        + f'    open({str(mark)!r}, "w", encoding="utf-8").write("x")\n'
        + '    print("BAD fail")\n'
        + '    sys.exit(2)\n'
        + 'print("1/1 통과")\n'
    )
    root_b, _, order_b, _ = _make_suite(t_b, {"check_flaky": flip_body}, git=True)
    hist_b = root_b / "history.json"
    pb1, _ = _run_runner(root_b, root_b, order_b, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_b))
    pb2, _ = _run_runner(root_b, root_b, order_b, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_b))
    assert pb1.returncode == 1 and pb2.returncode == 0, f"pb1={pb1.returncode} pb2={pb2.returncode}\n{pb1.stdout}\n{pb2.stdout}"
    hb = test_priority.load_history(hist_b)
    rec_b = hb["tests"]["harness/selftest/check_flaky.py"]
    assert all(r["dirty_fp"] == "clean" for r in hb["runs"]), hb["runs"]
    assert len({r["state_key"] for r in hb["runs"]}) == 1, hb["runs"]
    assert rec_b["flaky"] is True and rec_b["valid_catches"] == 0, rec_b


def test_pr23_post_update_validation_prevents_counter_overflow_write(tmp: Path) -> None:
    """r4-3: runs == MAX_SAFE_COUNTER(10**15) 인 유효 이력은 사후 검증으로 쓰기 차단 · 경고 · 바이트 보존."""
    root, logs, order, hist = _make_suite(tmp, {"check_a": PASS, "check_b": PASS})
    limit = test_priority.MAX_SAFE_COUNTER
    payload = {
        "schema": test_priority.SCHEMA_VERSION,
        "runs": [],
        "tests": {
            "harness/selftest/check_a.py": {
                "runs": limit,
                "fails": 0,
                "valid_catches": 0,
                "flaky": False,
                "flaky_count": 0,
                "clean_pass_streak": 0,
                "last_failed": False,
                "last_outcome": "pass",
                "last_state_key": "c0:clean",
                "last_seen_ts": 1.0,
                "ewma_seconds": 0.5,
                "ewma_catch_rate": 0.0,
                "first_killers": 0,
                "pending_fail_state": None,
                "state_outcomes": {"c0:clean": ["pass"]},
            }
        },
    }
    orig_bytes = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    hist.write_bytes(orig_bytes)

    # First runner invocation: pre-read valid, post-update rejected -> warns, exits 0, preserves original bytes
    p1, _ = _run_runner(root, logs, order, "--workers", "1", "--priority", "--priority-history", str(hist))
    assert p1.returncode == 0, p1.stdout + p1.stderr
    assert "경고:" in p1.stderr, p1.stderr
    assert "DONE 2/2 (FAIL 0, TIMEOUT 0, ENV 0)" in p1.stdout, p1.stdout
    assert hist.read_bytes() == orig_bytes, "history file at MAX_SAFE_COUNTER must be preserved byte-for-byte"

    # Subsequent invocation: preserved file still passes pre-read validation cleanly (no pre-read format error)
    p2, _ = _run_runner(root, logs, order, "--workers", "1", "--priority", "--priority-history", str(hist))
    assert p2.returncode == 0, p2.stdout + p2.stderr
    assert "형식 오류" not in p2.stderr, p2.stderr
    assert hist.read_bytes() == orig_bytes

    # Direct record_run raises ValueError and preserves file bytes
    raised = False
    try:
        test_priority.record_run(
            hist,
            commit_sha="c1",
            dirty_fp="clean",
            tests={"harness/selftest/check_a.py": {"outcome": "pass", "seconds": 0.1}},
        )
    except ValueError:
        raised = True
    assert raised, "record_run must raise ValueError when post-update runs exceeds MAX_SAFE_COUNTER"
    assert hist.read_bytes() == orig_bytes


def test_pr24_tracked_and_unknown_stem_out_files_not_excluded(tmp: Path) -> None:
    """r5-1: --log-dir <repo> 에서 추적 check_fixture.out 및 알 수 없는 stem check_user.out 은 제외되지 않음."""
    mark = tmp / "pr24_flip_once.mark"
    flip_body = (
        HEAD
        + f'if not os.path.exists({str(mark)!r}):\n'
        + f'    open({str(mark)!r}, "w", encoding="utf-8").write("x")\n'
        + '    print("BAD fail")\n'
        + '    sys.exit(2)\n'
        + 'print("1/1 통과")\n'
    )
    root, _, order, hist = _make_suite(tmp, {"check_real": flip_body}, git=True)
    fixture_out = root / "check_fixture.out"
    fixture_out.write_text("v0\n", encoding="utf-8", newline="\n")
    g = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false"]
    subprocess.run([*g, "add", "check_fixture.out"], cwd=root, check=True)
    subprocess.run([*g, "commit", "-qm", "add fixture out"], cwd=root, check=True)

    # Also check untracked user file check_user.out (no check_user.py exists) is NOT excluded
    user_out = root / "check_user.out"
    user_out.write_text("user\n", encoding="utf-8", newline="\n")
    import selftest_runner as sr
    filt = sr._make_runner_output_filter(
        root,
        hist_path=hist,
        lock_path=hist.with_name(f"{hist.name}.lock"),
        log_dir=root,
        known_stems=frozenset({"check_real"}),
    )
    assert filt("check_fixture.out", tracked=True) is False
    assert filt("check_user.out", tracked=False) is False
    assert filt("check_real.out", tracked=False) is True
    assert filt("check_real.retry.out", tracked=False) is True
    user_out.unlink()

    # Edit ONLY tracked check_fixture.out across fail -> pass: changed=1, distinct dirty_fp, flaky=False, valid_catches=1
    fixture_out.write_text("v1-fail\n", encoding="utf-8", newline="\n")
    p1, _ = _run_runner(root, root, order, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist))
    assert p1.returncode == 1, p1.stdout + p1.stderr
    assert _parse_priority_line(p1.stdout) == (0, 0, 1, 1), p1.stdout

    fixture_out.write_text("v2-pass\n", encoding="utf-8", newline="\n")
    p2, _ = _run_runner(root, root, order, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist))
    assert p2.returncode == 0, p2.stdout + p2.stderr
    h = test_priority.load_history(hist)
    rec = h["tests"]["harness/selftest/check_real.py"]
    fps = [r["dirty_fp"] for r in h["runs"]]
    assert all(fp not in ("clean", "unknown") for fp in fps), h["runs"]
    assert len(set(fps)) == 2, h["runs"]
    assert rec["flaky"] is False and rec["valid_catches"] == 1, rec


def test_pr25_long_path_diff_and_unknown_state_guard(tmp: Path) -> None:
    """r5-2: (a) 210개 긴 경로(>38KB) 안전 diff (비-tracked 이력 & tracked 이력); (b) unknown 상태 오염 방지."""
    # (a) Long path stress test (210 files, each repo-relative path >= 180 chars, total > 38,000 chars)
    root_dir = tmp / "r"
    (root_dir / "harness" / "selftest").mkdir(parents=True, exist_ok=True)
    (root_dir / "harness" / "selftest" / "check_s.py").write_bytes(FAIL.encode("utf-8"))
    long_files: list[Path] = []
    seg = "a" * 44
    for i in range(210):
        sub = root_dir / f"{seg}_{i // 10:02d}" / f"{seg}_b" / f"{seg}_c" / f"{'d' * 34}"
        sub.mkdir(parents=True, exist_ok=True)
        fp = sub / f"f{i:03d}.txt"
        fp.write_text("v0\n", encoding="utf-8", newline="\n")
        long_files.append(fp)
    total_rel_chars = sum(len(f.relative_to(root_dir).as_posix()) for f in long_files)
    assert total_rel_chars > 38000, f"expected >38000 chars, got {total_rel_chars}"

    g = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false", "-c", "core.longpaths=true"]
    subprocess.run(["git", "init", "-q"], cwd=root_dir, check=True)
    subprocess.run(["git", "config", "core.longpaths", "true"], cwd=root_dir, check=True)
    subprocess.run([*g, "add", "."], cwd=root_dir, check=True)
    subprocess.run([*g, "commit", "-qm", "init long paths"], cwd=root_dir, check=True)

    # Case 1: untracked history (uses zero-path git diff --no-renames HEAD)
    hist_u = tmp / "hist_u.json"
    logs_u = tmp / "logs_u"
    order_u = tmp / "order_u.txt"
    for f in long_files:
        f.write_text("v1\n", encoding="utf-8", newline="\n")
    pu1, _ = _run_runner(root_dir, logs_u, order_u, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_u))
    assert pu1.returncode == 1, pu1.stdout + pu1.stderr
    (root_dir / "harness" / "selftest" / "check_s.py").write_bytes(PASS.encode("utf-8"))
    for f in long_files:
        f.write_text("v2\n", encoding="utf-8", newline="\n")
    pu2, _ = _run_runner(root_dir, logs_u, order_u, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_u))
    assert pu2.returncode == 0, pu2.stdout + pu2.stderr
    hu = test_priority.load_history(hist_u)
    rec_u = hu["tests"]["harness/selftest/check_s.py"]
    fps_u = [r["dirty_fp"] for r in hu["runs"]]
    assert all(fp not in ("clean", "unknown") for fp in fps_u) and len(set(fps_u)) == 2, hu["runs"]
    assert rec_u["flaky"] is False and rec_u["valid_catches"] == 1, rec_u

    # Case 2: tracked history (forces tracked_excluded_any=True -> char-budget chunked diff)
    hist_t = root_dir / "tracked_hist.json"
    init_hist = {"schema": test_priority.SCHEMA_VERSION, "runs": [], "tests": {}}
    hist_t.write_bytes((json.dumps(init_hist, indent=2) + "\n").encode("utf-8"))
    subprocess.run([*g, "add", "tracked_hist.json"], cwd=root_dir, check=True)
    subprocess.run([*g, "commit", "-qm", "track history"], cwd=root_dir, check=True)
    (root_dir / "harness" / "selftest" / "check_s.py").write_bytes(FAIL.encode("utf-8"))
    for f in long_files:
        f.write_text("v3\n", encoding="utf-8", newline="\n")
    pt1, _ = _run_runner(root_dir, logs_u, order_u, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_t))
    assert pt1.returncode == 1, pt1.stdout + pt1.stderr
    (root_dir / "harness" / "selftest" / "check_s.py").write_bytes(PASS.encode("utf-8"))
    for f in long_files:
        f.write_text("v4\n", encoding="utf-8", newline="\n")
    pt2, _ = _run_runner(root_dir, logs_u, order_u, "--workers", "1", "--fail-fast", "--priority", "--priority-history", str(hist_t))
    assert pt2.returncode == 0, pt2.stdout + pt2.stderr
    ht = test_priority.load_history(hist_t)
    rec_t = ht["tests"]["harness/selftest/check_s.py"]
    fps_t = [r["dirty_fp"] for r in ht["runs"]]
    assert all(fp not in ("clean", "unknown") for fp in fps_t) and len(set(fps_t)) == 2, ht["runs"]
    assert rec_t["flaky"] is False and rec_t["valid_catches"] == 1, rec_t

    # (b) Direct record_run with unknown dirty_fp / unknown commit_sha must NOT record state_outcomes/flaky/valid_catches
    hp_dfp = tmp / "unk_dfp.json"
    tid = "harness/selftest/check_u.py"
    test_priority.record_run(hp_dfp, commit_sha="abc123", dirty_fp="unknown", tests={tid: {"outcome": "fail", "seconds": 0.1}}, now_ts=1.0)
    h_dfp = test_priority.record_run(hp_dfp, commit_sha="abc123", dirty_fp="unknown", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=2.0)
    r_dfp = h_dfp["tests"][tid]
    assert r_dfp["flaky"] is False and r_dfp["flaky_count"] == 0 and r_dfp["valid_catches"] == 0, r_dfp
    assert r_dfp["state_outcomes"] == {} and r_dfp["last_state_key"] is None, r_dfp

    hp_sha = tmp / "unk_sha.json"
    test_priority.record_run(hp_sha, commit_sha="unknown", dirty_fp="deadbeef", tests={tid: {"outcome": "fail", "seconds": 0.1}}, now_ts=1.0)
    h_sha = test_priority.record_run(hp_sha, commit_sha="unknown", dirty_fp="deadbeef", tests={tid: {"outcome": "pass", "seconds": 0.1}}, now_ts=2.0)
    r_sha = h_sha["tests"][tid]
    assert r_sha["flaky"] is False and r_sha["flaky_count"] == 0 and r_sha["valid_catches"] == 0, r_sha
    assert r_sha["state_outcomes"] == {} and r_sha["last_state_key"] is None, r_sha


def test_pr26_atomic_history_temp_files_excluded(tmp: Path) -> None:
    """r5-3: history.json -> .history.json.*.tmp 및 .history.json -> ..history.json.*.tmp 모두 제외."""
    root, logs, order, _ = _make_suite(tmp, {"check_a": PASS}, git=True)
    for hist_name, tmp_name in (
        ("history.json", ".history.json.abc123.tmp"),
        (".history.json", "..history.json.abc123.tmp"),
    ):
        hist_p = root / hist_name
        tmp_p = root / tmp_name
        tmp_p.write_text("temp\n", encoding="utf-8", newline="\n")
        p1, _ = _run_runner(root, logs, order, "--workers", "1", "--priority", "--priority-history", str(hist_p))
        assert p1.returncode == 0, p1.stdout + p1.stderr
        assert _parse_priority_line(p1.stdout) == (0, 0, 1, 0), f"{hist_name}: {p1.stdout}"
        tmp_p.unlink()
        p2, _ = _run_runner(root, logs, order, "--workers", "1", "--priority", "--priority-history", str(hist_p))
        assert p2.returncode == 0, p2.stdout + p2.stderr
        h = test_priority.load_history(hist_p)
        assert all(r["dirty_fp"] == "clean" for r in h["runs"]), f"{hist_name}: {h['runs']}"
        assert len({r["state_key"] for r in h["runs"]}) == 1, f"{hist_name}: {h['runs']}"
        hist_p.unlink(missing_ok=True)
        hist_p.with_name(f"{hist_p.name}.lock").unlink(missing_ok=True)


def test_pr27_mixed_unknown_transition_matrix(tmp: Path) -> None:
    """r6-1: 혼합 unknown 전이 4종과 Tier 2 승격 여부 검증."""
    cases = [
        ("same_unk_to_clean", ("a", "unknown"), ("a", "clean"), 0, False),
        ("same_clean_to_unk", ("a", "clean"), ("a", "unknown"), 0, False),
        ("diff_unk_to_clean", ("a", "unknown"), ("b", "clean"), 1, True),
        ("diff_unk_to_unk", ("a", "unknown"), ("b", "unknown"), 1, True),
    ]
    for label, (s1, f1), (s2, f2), exp_catches, exp_t2 in cases:
        hp = tmp / f"{label}.json"
        tid = f"harness/selftest/check_{label}.py"
        test_priority.record_run(
            hp,
            commit_sha=s1,
            dirty_fp=f1,
            tests={tid: {"outcome": "fail", "seconds": 0.2}},
            now_ts=10.0,
        )
        h = test_priority.record_run(
            hp,
            commit_sha=s2,
            dirty_fp=f2,
            tests={tid: {"outcome": "pass", "seconds": 0.2}},
            now_ts=20.0,
        )
        rec = h["tests"][tid]
        assert rec["valid_catches"] == exp_catches, f"{label}: {rec}"
        assert rec["flaky"] is False, f"{label}: {rec}"
        plan = test_priority.compute_priority_plan(hp)
        assert (tid in plan["tier2_ids"]) is exp_t2, f"{label}: {plan}"


def main() -> int:
    tests = [
        ("PR01 기본 모드(--priority 미지정) 하위 호환", test_pr01_default_mode_unchanged),
        ("PR02 --priority --changed board_items 승격 및 전수 실행", test_pr02_changed_promotes_board_items_and_runs_all),
        ("PR03 --priority --sequential 병용 (workers=1 · 우선순위 순)", test_pr03_priority_with_sequential_runs_workers_one_in_priority_order),
        ("PR04 --priority --fail-fast 실측 TTFF 단축", test_pr04_measurable_ttff_speedup_vs_default_lpt),
        ("PR05 이력 영속화 · 직전 실패 승격 · KILLED 제외", test_pr05_history_persists_last_failed_and_excludes_killed),
        ("PR06 --changed 생략 시 git 자동 감지", test_pr06_auto_detect_changed_files_from_git),
        ("PR07 flaky 자동 해제(FLAKY_CLEAR_STREAK=5) 및 이력 보존", test_pr07_flaky_auto_clear_after_streak),
        ("PR08 손상/쓰기 불가 --priority-history fail-safe", test_pr08_corrupt_and_unwritable_history_fail_safe),
        ("PR09 --shard + --priority 호환 (누락/중복 0)", test_pr09_shard_plus_priority_compatibility),
        ("PR10 Tier 2 승격 및 flaky Tier 3 전수 실행", test_pr10_tier2_promotion_and_flaky_still_executed),
        ("PR11 독립 runner (test_priority 부재, --priority 미지정)", test_pr11_standalone_runner_without_test_priority),
        ("PR12 비-이력 파일 바이트 보존 (덮어쓰기 거부)", test_pr12_non_history_file_preserved_byte_for_byte),
        ("PR13 ENV 결과는 flaky 자동 해제 불가 (streak 리셋)", test_pr13_env_retry_does_not_clear_flaky),
        ("PR14 미추적 파일 내용 해시 기반 state_key 구분", test_pr14_untracked_file_content_hash_in_state_key),
        ("PR15 형식 오류 필드('last_failed': 'false') 엄격 거부", test_pr15_malformed_history_field_types_rejected),
        ("PR16 저장소 내부 이력/잠금 파일 dirty_fp 제외", test_pr16_repo_internal_history_excluded_from_state_key),
        ("PR17 non-nullable 필드('flaky': null) 엄격 거부", test_pr17_flaky_null_rejected_and_preserved),
        ("PR18 거대 JSON 정수(10**400) OverflowError 방지", test_pr18_huge_json_int_overflow_handled_safely),
        ("PR19 저장소 내부 --log-dir + 이력 파일 dirty_fp 제외", test_pr19_repo_internal_log_dir_and_history_excluded_from_state_key),
        ("PR20 거대 first_killers(10**400) 거부 및 원본 보존", test_pr20_huge_first_killers_counter_rejected_and_preserved),
        ("PR21 기존 산출물 채워진 --log-dir <repo>/logs changed=1 격리", test_pr21_prior_log_dir_outputs_excluded_from_changed_detection),
        ("PR22 --log-dir 상위/루트 배치 시 state_key 정확성", test_pr22_log_dir_ancestor_and_repo_root_placements),
        ("PR23 runs=10**15 사후 검증 차단 및 원본 바이트 보존", test_pr23_post_update_validation_prevents_counter_overflow_write),
        ("PR24 추적/미지 stem .out 파일 미제외 검증", test_pr24_tracked_and_unknown_stem_out_files_not_excluded),
        ("PR25 긴 경로(210개 >38KB) 안전 diff 및 unknown 상태 보호", test_pr25_long_path_diff_and_unknown_state_guard),
        ("PR26 이력 원자적 임시파일(.tmp) 변경/지문 제외", test_pr26_atomic_history_temp_files_excluded),
        ("PR27 혼합 unknown 전이 매트릭스 및 Tier 2 검증", test_pr27_mixed_unknown_transition_matrix),
    ]
    passed = 0
    for name, fn in tests:
        td = Path(tempfile.mkdtemp(prefix="h319-"))
        try:
            fn(td)
            print(f"OK   {name}")
            passed += 1
        except Exception as exc:
            print(f"FAIL {name} — {exc}")
        finally:
            shutil.rmtree(td, ignore_errors=True)
    print(f"\n{passed}/{len(tests)} 통과")
    return 0 if passed == len(tests) else 1


if __name__ == "__main__":
    sys.exit(main())
