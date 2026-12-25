"""WO-H208 변이 대상을 슬라이스 설정에서 자동 도출 자기 검사 사례.

계약 (dev/WO-H208.md):
  M01~M03: adapters/python/adapter.py derive_slice_mutation_config (files, tests 우선, override.G2 cmd/cmds pytest 대상 추출)
  M04~M07: harness/run_gates.py resolve_slice_mutation_config (자동 도출, 부분 병합, 명시 덮어쓰기, 비-테이블 오류)
  M08~M09: run_gates.py --slice G6 종단 실행에서 mutation_config 생략 슬라이스의 불일치 검출 및 일치 통과
  M10~M11: run_gates.py --print-mutation-config --slice <ID> 출력 왕복·무변경 및 오류 종료 2
  M12: new_slice.py --omit-mutation-config 및 기본 출력 하위 호환
  M13: 전체 게이트(--slice 없음)는 슬라이스 도출 설정을 주입하지 않음
  M14: Core 언어·도구 중립성(check_core_agnostic.py) 및 기존 WO-H199(H09 포함) 호환
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
sys.path[:0] = [str(ROOT / "harness"), str(ROOT)]

import run_gates  # noqa: E402
from adapters.python import adapter as py_adapter  # noqa: E402


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip()


def snapshot_files(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(root).parts and "__pycache__" not in p.parts
    }


def make_gate_repo(base: Path) -> tuple[Path, str]:
    repo = base / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "selftest"))
    shutil.copytree(ROOT / "adapters", repo / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "templates").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "templates" / "work-order-implementer.md", repo / "templates" / "work-order-implementer.md")
    (repo / "config").mkdir(parents=True, exist_ok=True)
    (repo / "config" / "gates.toml").write_text(
        '[harness]\nadapter = "python"\n\n'
        '[[gate]]\nid = "G6"\nname = "돌연변이 점수"\nkind = "mutation"\n'
        'run = ["mutmut", "run"]\nstats = ["mutmut", "export-cicd-stats"]\n'
        'stats_file = "mutants/mutmut-cicd-stats.json"\nmin_score = 0.85\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "config" / "slices.toml").write_text(
        '[slice.WO-01]\n'
        'title = "금액 계산"\n'
        'files = ["src/demo/money.py", "src/demo/tax.py"]\n'
        'risk = "low"\n\n'
        '[slice.WO-01.override.G2]\n'
        'cmd = ["python", "-m", "pytest", "-q", "-m", "not integration", '
        '"tests/unit/test_money.py", "tests/unit/test_tax.py::test_vat", '
        '"--cov=demo", "--cov-branch", "--junit-xml=reports/junit.xml"]\n\n'
        '[slice.WO-02]\n'
        'title = "표본 포함"\n'
        'files = ["src/demo/csv_io.py"]\n'
        'tests = ["tests/unit/test_csv_io.py"]\n\n'
        '[slice.WO-02.mutation_config]\n'
        'also_copy = ["samples/"]\n\n'
        '[slice.WO-BAD-MC]\n'
        'title = "잘못된 변이 설정"\n'
        'files = ["src/demo/money.py"]\n'
        'mutation_config = "not-a-table"\n\n'
        '[slice.WO-EMPTY]\n'
        'title = "대상 없음"\n'
        'risk = "low"\n\n'
        '[slice.WO-OVR-G6]\n'
        'title = "G6 직접 덮어쓰기"\n'
        'files = ["src/demo/money.py"]\n\n'
        '[slice.WO-OVR-G6.override.G6]\n'
        'expected_tool_config = { source_paths = ["src/demo/custom_ovr.py"] }\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "demo"\n\n'
        '[tool.mutmut]\n'
        'source_paths = ["src/demo/stale.py"]\n'
        'debug = true\n',
        encoding="utf-8",
        newline="\n",
    )
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "tester")
    git(repo, "config", "gc.auto", "0")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    sha = git(repo, "rev-parse", "HEAD")
    return repo, sha


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), detail[-400:]))

    derive_fn = getattr(py_adapter, "derive_slice_mutation_config", None)
    render_fn = getattr(py_adapter, "render_mutation_config", None)
    resolve_fn = getattr(run_gates, "resolve_slice_mutation_config", None)

    # ── M01: files + override.G2.cmd 에서 source_paths 및 pytest 대상 자동 도출 ──
    sl_m01 = {
        "files": ["src\\demo\\a.py", "src/demo/b.py", "src/demo/a.py"],
        "override": {
            "G2": {
                "cmd": [
                    "python",
                    "-m",
                    "pytest",
                    "-q",
                    "-m",
                    "not integration",
                    "-k",
                    "money and not slow",
                    "tests\\unit\\test_a.py",
                    "tests/unit/test_b.py::TestB::test_calc",
                    "--cov",
                    "demo",
                    "--cov-branch",
                    "--cov-report=json:reports/coverage.json",
                    "--hypothesis-seed",
                    "0",
                    "--junit-xml=reports/junit.xml",
                ]
            }
        },
    }
    got_m01 = derive_fn(sl_m01) if callable(derive_fn) else None
    want_m01 = {
        "source_paths": ["src/demo/a.py", "src/demo/b.py"],
        "pytest_add_cli_args_test_selection": [
            "tests/unit/test_a.py",
            "tests/unit/test_b.py::TestB::test_calc",
        ],
    }
    case(
        "M01 derive_slice_mutation_config: files + override.G2.cmd 에서 옵션값을 빼고 source_paths · 테스트 선택 도출",
        got_m01 == want_m01,
        f"got={got_m01}",
    )

    # ── M02: sl['tests'] 가 있으면 override.G2.cmd 보다 우선 ──
    sl_m02 = {
        "files": ["src/demo/only.py"],
        "tests": ["tests/unit/test_explicit.py", "tests\\unit\\test_explicit.py"],
        "override": {"G2": {"cmd": ["python", "-m", "pytest", "tests/unit/test_other.py"]}},
    }
    got_m02 = derive_fn(sl_m02) if callable(derive_fn) else None
    case(
        "M02 derive_slice_mutation_config: 슬라이스 tests 키가 있으면 override.G2 보다 우선 사용",
        got_m02
        == {
            "source_paths": ["src/demo/only.py"],
            "pytest_add_cli_args_test_selection": ["tests/unit/test_explicit.py"],
        },
        f"got={got_m02}",
    )

    # ── M03: override.G2.cmds 다중 명령(비-pytest 명령 무시, 직접 pytest 호출, -- 구분자 지원) ──
    sl_m03 = {
        "files": ["src/demo/c.py"],
        "override": {
            "G2": {
                "cmds": [
                    ["python", "scripts/prep_fixture.py", "tests/not_a_pytest_arg.py"],
                    ["pytest", "-vv", "--maxfail", "1", "--", "tests/unit/test_c1.py", "tests/unit/test_c2.py"],
                    ["python", "-m", "py.test", "tests/unit/test_c1.py", "tests/contract/test_c3.py"],
                ]
            }
        },
    }
    got_m03 = derive_fn(sl_m03) if callable(derive_fn) else None
    case(
        "M03 derive_slice_mutation_config: override.G2.cmds 다중 명령에서 비-pytest 명령을 제외하고 테스트 경로만 병합",
        got_m03
        == {
            "source_paths": ["src/demo/c.py"],
            "pytest_add_cli_args_test_selection": [
                "tests/unit/test_c1.py",
                "tests/unit/test_c2.py",
                "tests/contract/test_c3.py",
            ],
        },
        f"got={got_m03}",
    )

    # ── M04 ~ M07: resolve_slice_mutation_config ──
    if callable(resolve_fn):
        cfg4, src4, err4 = resolve_fn("WO-04", sl_m01, py_adapter)
        case(
            "M04 resolve_slice_mutation_config: mutation_config 생략 시 자동 도출 설정과 '(자동 도출)' 출처 반환",
            err4 is None and cfg4 == want_m01 and src4 == "config/slices.toml [slice.WO-04] (자동 도출)",
            f"cfg={cfg4} src={src4!r} err={err4!r}",
        )

        sl_m05 = {**sl_m01, "mutation_config": {"also_copy": ["samples/"]}}
        cfg5, src5, err5 = resolve_fn("WO-05", sl_m05, py_adapter)
        case(
            "M05 resolve_slice_mutation_config: 부분 mutation_config(also_copy 만 선언)에 자동 도출 대상을 병합",
            err5 is None
            and cfg5 == {**want_m01, "also_copy": ["samples/"]}
            and src5 == "config/slices.toml [slice.WO-05].mutation_config (+ 슬라이스 자동 도출)",
            f"cfg={cfg5} src={src5!r} err={err5!r}",
        )

        sl_m06 = {
            **sl_m01,
            "mutation_config": {
                "source_paths": ["src/demo/custom.py"],
                "pytest_add_cli_args_test_selection": [],
            },
        }
        cfg6, src6, err6 = resolve_fn("WO-06", sl_m06, py_adapter)
        case(
            "M06 resolve_slice_mutation_config: 명시 mutation_config 키(빈 목록 포함)가 자동 도출을 덮어쓰고 기존 출처 유지",
            err6 is None
            and cfg6 == {"source_paths": ["src/demo/custom.py"], "pytest_add_cli_args_test_selection": []}
            and src6 == "config/slices.toml [slice.WO-06].mutation_config",
            f"cfg={cfg6} src={src6!r} err={err6!r}",
        )

        sl_m07 = {**sl_m01, "mutation_config": "not-a-table"}
        cfg7, src7, err7 = resolve_fn("WO-07", sl_m07, py_adapter)
        calls_m07: list[str] = []
        with patch.object(run_gates.ADAPTER, "run_mutation", side_effect=lambda *a, **k: calls_m07.append("run") or {"counts": {}}):
            ok7, detail7 = run_gates.mutation_gate({"id": "G6", "mutation_config_error": err7 or "missing"})
        case(
            "M07 비-테이블 mutation_config: 예외 없이 오류를 반환하고 mutation_gate 가 변이 도구 실행 전 실패",
            cfg7 is None and bool(err7) and not ok7 and "테이블" in detail7 and not calls_m07,
            f"cfg={cfg7} err={err7!r} ok7={ok7} detail7={detail7!r}",
        )
    else:
        for cid, desc in (
            ("M04", "resolve_slice_mutation_config 미구현"),
            ("M05", "resolve_slice_mutation_config 미구현"),
            ("M06", "resolve_slice_mutation_config 미구현"),
            ("M07", "resolve_slice_mutation_config 미구현"),
        ):
            case(f"{cid} {desc}", False, "resolve_slice_mutation_config 함수 없음")

    base = Path(tempfile.mkdtemp(prefix="h208-"))
    try:
        repo, sha = make_gate_repo(base)

        # ── M08: mutation_config 없는 슬라이스에서 낡은 pyproject.toml 불일치를 G6 이 자동 도출로 차단 ──
        r8 = subprocess.run(
            [PY, "harness/run_gates.py", "--role", "implementer", "--base", sha, "--slice", "WO-01", "--only", "G6"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        rep8_path = repo / "reports" / "gate_report.json"
        rep8 = json.loads(rep8_path.read_text(encoding="utf-8")) if rep8_path.is_file() else {}
        g6_detail8 = next((g.get("detail", "") for g in rep8.get("gates", []) if g.get("id") == "G6"), "")
        case(
            "M08 (H214 A1) run_gates --slice WO-01 --only G6: 낡은 pyproject.toml 이어도 불일치 실패 대신 자동 도출 설정을 주입해 도구를 돌림",
            "슬라이스 주입" in g6_detail8
            and "자동 도출" in g6_detail8
            and "고칠 내용" not in g6_detail8
            and 'source_paths = ["src/demo/stale.py"]' in (repo / "pyproject.toml").read_text(encoding="utf-8"),
            f"rc={r8.returncode} detail={g6_detail8}",
        )

        # ── M10 · M11: --print-mutation-config --slice <ID> (파일 변경 없음 · TOML 왕복 · 오류 시 exit 2) ──
        shutil.rmtree(repo / "reports", ignore_errors=True)
        before_snap = snapshot_files(repo)
        r10 = subprocess.run(
            [PY, "harness/run_gates.py", "--print-mutation-config", "--slice", "WO-02"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        after_snap = snapshot_files(repo)
        parsed10 = {}
        try:
            parsed10 = tomllib.loads(r10.stdout).get("tool", {}).get("mutmut", {})
        except Exception:
            parsed10 = {}
        case(
            "M10 run_gates --print-mutation-config --slice WO-02: --base 없이 병합된 [tool.mutmut] 출력 · 파일 무변경",
            r10.returncode == 0
            and before_snap == after_snap
            and callable(render_fn)
            and parsed10
            == {
                "source_paths": ["src/demo/csv_io.py"],
                "pytest_add_cli_args_test_selection": ["tests/unit/test_csv_io.py"],
                "also_copy": ["samples/"],
                "debug": True,
            },
            f"rc={r10.returncode} same_snap={before_snap == after_snap} parsed={parsed10} out={r10.stdout+r10.stderr}",
        )

        r11_no_slice = subprocess.run(
            [PY, "harness/run_gates.py", "--print-mutation-config"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        r11_bad_slice = subprocess.run(
            [PY, "harness/run_gates.py", "--print-mutation-config", "--slice", "WO-999"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        r11_bad_mc = subprocess.run(
            [PY, "harness/run_gates.py", "--print-mutation-config", "--slice", "WO-BAD-MC"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        r11_empty = subprocess.run(
            [PY, "harness/run_gates.py", "--print-mutation-config", "--slice", "WO-EMPTY"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        case(
            "M11 run_gates --print-mutation-config: --slice 누락 · 미정의 · 비-테이블 · 빈 도출은 안내와 함께 종료 2 (r1 V2)",
            r11_no_slice.returncode == 2
            and "--slice" in (r11_no_slice.stdout + r11_no_slice.stderr)
            and r11_bad_slice.returncode == 2
            and "WO-999" in (r11_bad_slice.stdout + r11_bad_slice.stderr)
            and r11_bad_mc.returncode == 2
            and "테이블" in (r11_bad_mc.stdout + r11_bad_mc.stderr)
            and r11_empty.returncode == 2
            and "WO-EMPTY" in (r11_empty.stdout + r11_empty.stderr),
            f"no_slice={r11_no_slice.returncode} bad={r11_bad_slice.returncode} bad_mc={r11_bad_mc.returncode} empty={r11_empty.returncode}",
        )

        # ── M15 (r1 F01 · V3): 결합 단축 옵션(-qm, -vk), 인터프리터 플래그(py -3.12 -B -m pytest), 자리표시자·//·끝 / 정규화 ──
        sl_m15 = {
            "files": ["  src//demo//sub/  "],
            "tests": [],
            "override": {
                "G2": {
                    "cmds": [],
                    "cmd": [
                        "py",
                        "-3.12",
                        "-B",
                        "-u",
                        "-W",
                        "ignore",
                        "-m",
                        "pytest",
                        "-qm",
                        "not integration",
                        "-vk",
                        "money",
                        "-rA",
                        "--verbosity",
                        "2",
                        "{base}",
                        "tests//unit//test_short.py/",
                        "--",
                        "-odd_named_target.py",
                    ],
                }
            },
        }
        got_m15 = derive_fn(sl_m15) if callable(derive_fn) else None
        case(
            "M15 derive_slice_mutation_config: 결합 단축 옵션(-qm·-vk), py 런처·선행 플래그, 빈 tests/cmds 폴백, 자리표시자·슬래시 정규화 (r1 F01·F02·V3)",
            got_m15
            == {
                "source_paths": ["src/demo/sub"],
                "pytest_add_cli_args_test_selection": ["tests/unit/test_short.py", "-odd_named_target.py"],
            },
            f"got={got_m15}",
        )

        # ── M16 (r1 F02): 잘못된 타입의 files · tests · override 는 조용히 누락하지 않고 오류 반환 (fail-closed) ──
        bad_decls = [
            {"files": "src/demo/a.py"},
            {"files": ["src/demo/a.py", ""]},
            {"files": ["src/demo/a.py"], "tests": "tests/unit/test_a.py"},
            {"files": ["src/demo/a.py"], "override": "not-a-dict"},
            {"files": ["src/demo/a.py"], "override": {"G2": "not-a-dict"}},
        ]
        m16_results = [resolve_fn("WO-BAD", d, py_adapter) for d in bad_decls] if callable(resolve_fn) else []
        case(
            "M16 resolve_slice_mutation_config: 잘못된 타입의 files · tests · override 는 조용히 건너뛰지 않고 오류 반환 (r1 F02)",
            len(m16_results) == len(bad_decls) and all(cfg is None and bool(err) for cfg, _, err in m16_results),
            f"res={m16_results}",
        )

        # ── M17 (r1 V1): 비-테이블 mutation_config 종단 실행이 트레이스백 없이 G6 실패(exit 1)로 기록 ──
        r17 = subprocess.run(
            [PY, "harness/run_gates.py", "--role", "implementer", "--base", sha, "--slice", "WO-BAD-MC", "--only", "G6"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        rep17 = json.loads((repo / "reports" / "gate_report.json").read_text(encoding="utf-8"))
        g6_17 = next((g for g in rep17.get("gates", []) if g.get("id") == "G6"), {})
        case(
            "M17 run_gates --slice WO-BAD-MC --only G6: 비-테이블 mutation_config 종단 실행이 트레이스백 없이 G6 실패(exit 1) (r1 V1)",
            r17.returncode == 1
            and "Traceback" not in (r17.stdout + r17.stderr)
            and g6_17.get("passed") is False
            and "테이블" in g6_17.get("detail", ""),
            f"rc={r17.returncode} g6={g6_17} err={r17.stderr}",
        )

        # ── M18 (r1 F03): override.G6.expected_tool_config 가 명시된 슬라이스는 자동 도출이 덮어쓰지 않음 ──
        r18 = subprocess.run(
            [PY, "harness/run_gates.py", "--role", "implementer", "--base", sha, "--slice", "WO-OVR-G6", "--only", "G6"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        rep18 = json.loads((repo / "reports" / "gate_report.json").read_text(encoding="utf-8"))
        g6_18 = next((g for g in rep18.get("gates", []) if g.get("id") == "G6"), {})
        case(
            "M18 run_gates --slice WO-OVR-G6 --only G6: 명시 override.G6.expected_tool_config 를 자동 도출이 덮어쓰지 않음 (r1 F03 · H214 A1 주입 출처)",
            "슬라이스 주입" in g6_18.get("detail", "")
            and "override.G6" in g6_18.get("detail", "")
            and "고칠 내용" not in g6_18.get("detail", ""),
            f"rc={r18.returncode} detail={g6_18.get('detail', '')}",
        )

        # ── M20 (r2 R2-01): --print-mutation-config 도 override.G6.expected_tool_config 우선순위를 동일하게 반영 ──
        r20 = subprocess.run(
            [PY, "harness/run_gates.py", "--print-mutation-config", "--slice", "WO-OVR-G6"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        parsed20 = tomllib.loads(r20.stdout).get("tool", {}).get("mutmut", {}) if r20.returncode == 0 else {}
        case(
            "M20 --print-mutation-config --slice WO-OVR-G6: override.G6.expected_tool_config 직접 덮어쓰기도 동일 반영 (r2 R2-01)",
            r20.returncode == 0 and parsed20.get("source_paths") == ["src/demo/custom_ovr.py"],
            f"rc={r20.returncode} parsed={parsed20} out={r20.stdout+r20.stderr}",
        )

        # ── M19 (r1 V4): 깨진 pyproject.toml / 하위 표에서도 --print-mutation-config 가 경고(stderr) + 유효 TOML(stdout) 출력 ──
        (repo / "pyproject.toml").write_text("[tool.mutmut\nbroken =", encoding="utf-8", newline="\n")
        r19a = subprocess.run(
            [PY, "harness/run_gates.py", "--print-mutation-config", "--slice", "WO-01"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        parsed19a = tomllib.loads(r19a.stdout).get("tool", {}).get("mutmut", {}) if r19a.returncode == 0 else {}
        (repo / "pyproject.toml").write_text(
            '[tool.mutmut]\nsource_paths = ["old.py"]\n\n[tool.mutmut.sub]\nflag = true\n',
            encoding="utf-8",
            newline="\n",
        )
        r19b = subprocess.run(
            [PY, "harness/run_gates.py", "--print-mutation-config", "--slice", "WO-01"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        parsed19b = tomllib.loads(r19b.stdout).get("tool", {}).get("mutmut", {}) if r19b.returncode == 0 else {}
        case(
            "M19 --print-mutation-config: 깨진 pyproject · 하위 표가 있어도 stderr 경고와 함께 유효 [tool.mutmut] TOML 출력 (r1 V4)",
            r19a.returncode == 0
            and "주의:" in r19a.stderr
            and parsed19a.get("source_paths") == ["src/demo/money.py", "src/demo/tax.py"]
            and r19b.returncode == 0
            and "[tool.mutmut.sub]" in r19b.stderr
            and parsed19b.get("sub") == {"flag": True},
            f"19a=({r19a.returncode},{r19a.stderr},{parsed19a}) 19b=({r19b.returncode},{r19b.stderr},{parsed19b})",
        )

        # ── M09: --print-mutation-config 출력을 pyproject.toml 에 반영하면 불일치 통과 ──
        r10_wo1 = subprocess.run(
            [PY, "harness/run_gates.py", "--print-mutation-config", "--slice", "WO-01"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if r10_wo1.returncode == 0 and "[tool.mutmut]" in r10_wo1.stdout:
            (repo / "pyproject.toml").write_text(
                '[project]\nname = "demo"\n\n' + r10_wo1.stdout,
                encoding="utf-8",
                newline="\n",
            )
        saved_pyp = py_adapter.PYPROJECT
        try:
            py_adapter.PYPROJECT = repo / "pyproject.toml"
            mismatch9 = py_adapter.mutation_config_mismatch(
                {
                    "source_paths": ["src/demo/money.py", "src/demo/tax.py"],
                    "pytest_add_cli_args_test_selection": [
                        "tests/unit/test_money.py",
                        "tests/unit/test_tax.py::test_vat",
                    ],
                }
            )
        finally:
            py_adapter.PYPROJECT = saved_pyp
        case(
            "M09 --print-mutation-config 출력을 pyproject.toml 에 붙여 넣으면 변이 설정 대조 일치(빈 문자열)",
            r10_wo1.returncode == 0 and mismatch9 == "",
            f"rc={r10_wo1.returncode} mismatch={mismatch9!r}",
        )

        # ── M12: new_slice.py --omit-mutation-config 지원 및 기본 출력 하위 호환 ──
        (repo / "config" / "assignments.toml").write_text(
            '[slice.WO-01]\nstatus = "closed"\nspec_author = "claude"\ntest_author = "claude"\n'
            'implementer = "agy"\nadversary = "codex"\nreason = "init"\n',
            encoding="utf-8",
            newline="\n",
        )
        r12_default = subprocess.run(
            [
                PY,
                "harness/new_slice.py",
                "--slice",
                "WO-12",
                "--title",
                "기본 초안",
                "--files",
                "src/demo/f.py",
                "--tests",
                "tests/unit/test_f.py",
                "--risk",
                "low",
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        r12_omit = subprocess.run(
            [
                PY,
                "harness/new_slice.py",
                "--slice",
                "WO-12",
                "--title",
                "간결 초안",
                "--files",
                "src/demo/f.py",
                "--tests",
                "tests/unit/test_f.py",
                "--risk",
                "low",
                "--omit-mutation-config",
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        case(
            "M12 new_slice.py: 기본은 mutation_config 포함(하위 호환), --omit-mutation-config 지정 시 생략",
            r12_default.returncode == 0
            and "[slice.WO-12.mutation_config]" in r12_default.stdout
            and r12_omit.returncode == 0
            and "[slice.WO-12.mutation_config]" not in r12_omit.stdout
            and "[slice.WO-12.override.G2]" in r12_omit.stdout,
            f"def_rc={r12_default.returncode} omit_rc={r12_omit.returncode} omit_out={r12_omit.stdout[:300]}",
        )

        # ── M13: --slice 없는 전체 게이트에서는 슬라이스 변이 설정을 주입하지 않음 ──
        (repo / "pyproject.toml").write_text(
            '[project]\nname = "demo"\n\n[tool.mutmut]\nsource_paths = ["src/demo"]\n',
            encoding="utf-8",
            newline="\n",
        )
        # 가짜 G6 run/stats 로 변이 도구만 대체해 expected_tool_config 불일치가 걸리지 않음을 확인
        (repo / "fake_mut.py").write_text(
            "import json, pathlib, sys\n"
            "p = pathlib.Path('mutants/mutmut-cicd-stats.json')\n"
            "p.parent.mkdir(parents=True, exist_ok=True)\n"
            "p.write_text(json.dumps({'total': 2, 'killed': 2, 'survived': 0, 'timeout': 0, 'no_tests': 0}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        (repo / "config" / "gates.toml").write_text(
            '[harness]\nadapter = "python"\n\n'
            '[[gate]]\nid = "G6"\nname = "돌연변이 점수"\nkind = "mutation"\n'
            f'run = ["python", "fake_mut.py"]\nstats = ["python", "fake_mut.py"]\n'
            'stats_file = "mutants/mutmut-cicd-stats.json"\nmin_score = 0.85\n',
            encoding="utf-8",
            newline="\n",
        )
        if os.name != "nt":
            r13 = subprocess.run(
                [PY, "harness/run_gates.py", "--role", "implementer", "--base", sha, "--only", "G6"],
                cwd=repo,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            m13_ok = r13.returncode == 0 and "변이 설정 기준" not in (r13.stdout + r13.stderr)
            m13_detail = r13.stdout + r13.stderr
        else:
            # Windows 에서는 wrap_mutation 이 WSL 을 부르므로 Mock 으로 main 의 --slice 미지정 분기를 검증
            with patch.object(run_gates, "ROOT", repo), \
                 patch.object(run_gates, "GATES", repo / "config" / "gates.toml"), \
                 patch.object(run_gates, "SLICES", repo / "config" / "slices.toml"), \
                 patch.object(run_gates, "REPORT", repo / "reports" / "gate_report.json"), \
                 patch.object(run_gates, "RUNS", repo / "reports" / "runs"), \
                 patch.object(run_gates, "log_event", lambda *a, **k: None), \
                 patch.object(run_gates.ADAPTER, "run_mutation", return_value={"counts": {"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0}}), \
                 patch.object(sys, "argv", ["run_gates.py", "--role", "implementer", "--base", sha, "--only", "G6"]):
                rc13 = run_gates.main()
            rep13 = json.loads((repo / "reports" / "gate_report.json").read_text(encoding="utf-8"))
            m13_ok = rc13 == 0 and rep13.get("passed") is True
            m13_detail = str(rep13)
        case(
            "M13 전체 게이트(--slice 없음): 슬라이스 자동 도출 설정을 주입하지 않고 프로젝트 전체 설정 그대로 실행",
            m13_ok,
            m13_detail,
        )
    finally:
        shutil.rmtree(base, ignore_errors=True)

    # ── M21: 비-mutmut 사용자 정의 변이 실행기(run = ["python", "fake_mut.py"])는 명시 mutation_config 없이 [tool.mutmut] 를 강제하지 않음 ──
    if callable(resolve_fn):
        cfg21_custom, src21_custom, err21_custom = resolve_fn(
            "WO-21", sl_m01, py_adapter, gate={"id": "G6", "kind": "mutation", "run": ["python", "fake_mut.py", "run"]}
        )
        cfg21_pym, src21_pym, err21_pym = resolve_fn(
            "WO-21",
            sl_m01,
            py_adapter,
            gate={"id": "G6", "kind": "mutation", "run": ["python3", "-W", "ignore", "-m", "mutmut", "run"]},
        )
        cfg21_exp, src21_exp, err21_exp = resolve_fn(
            "WO-21",
            {**sl_m01, "mutation_config": {"also_copy": ["samples/"]}},
            py_adapter,
            gate={"id": "G6", "kind": "mutation", "run": ["python", "wrap_mutmut.py"]},
        )
        case(
            "M21 비-mutmut 실행기 게이트는 명시 mutation_config 없이 [tool.mutmut] 를 강제하지 않으며 python -m mutmut · 명시 mutation_config 는 도출 유지",
            err21_custom is None
            and cfg21_custom is None
            and src21_custom == ""
            and err21_pym is None
            and cfg21_pym == want_m01
            and err21_exp is None
            and cfg21_exp == {**want_m01, "also_copy": ["samples/"]},
            f"custom=({cfg21_custom},{err21_custom}) pym=({cfg21_pym},{err21_pym}) exp=({cfg21_exp},{err21_exp})",
        )

    # ── M14: Core 언어·도구 중립성 및 WO-H199(H09 AST 포함) 회귀 통과 ──
    r14_core = subprocess.run(
        [PY, str(ROOT / "harness" / "selftest" / "check_core_agnostic.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    r14_h199 = subprocess.run(
        [PY, str(ROOT / "harness" / "selftest" / "check_h199_mutation_config_hint_cases.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    case(
        "M14 Core 언어·도구 중립성(check_core_agnostic) 및 WO-H199(H01~H19) 회귀 통과",
        r14_core.returncode == 0 and r14_h199.returncode == 0,
        f"core={r14_core.returncode} h199={r14_h199.returncode} {r14_core.stdout} {r14_h199.stdout[-200:]}",
    )

    passed = sum(1 for _, ok, _ in rows if ok)
    for name, ok, detail in rows:
        mark = "PASS" if ok else "FAIL"
        extra = f" — {detail}" if not ok and detail else ""
        print(f"{mark}  {name}{extra}")
    print(f"\n{passed}/{len(rows)} 통과")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
