"""하네스 자기 검사: 단위 시험 병렬 분할 도구(adapters/python/split_tests.py, WO-H330)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "adapters" / "python" / "split_tests.py"
PY = sys.executable


def _run_split(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PY, "-B", str(TOOL), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        timeout=60,
    )


def _write_pkg_and_tests(root: Path, *, fail_second: bool = False) -> None:
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8", newline="\n")
    (root / "pkg" / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n",
        encoding="utf-8",
        newline="\n",
    )
    tdir = root / "tests" / "unit"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "test_add.py").write_text(
        "from pkg.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
        newline="\n",
    )
    sub_assert = "assert sub(5, 2) == 999" if fail_second else "assert sub(5, 2) == 3"
    (tdir / "test_sub.py").write_text(
        f"from pkg.calc import sub\n\ndef test_sub():\n    {sub_assert}\n",
        encoding="utf-8",
        newline="\n",
    )


def main() -> int:
    if importlib.util.find_spec("pytest") is None:
        print("SKIP pytest 없음")
        return 0

    rows: list[tuple[str, bool, str]] = []
    has_cov = importlib.util.find_spec("pytest_cov") is not None and importlib.util.find_spec("coverage") is not None
    base = Path(tempfile.mkdtemp(prefix="split-tests-case-"))
    try:
        # S01: 0개 시험 파일 → 종료 1
        empty = base / "empty"
        (empty / "tests" / "unit").mkdir(parents=True)
        r0 = _run_split(empty, "2", "-q", "tests/unit")
        rows.append(("S01 시험 파일 0개 → 종료 1", r0.returncode == 1 and "시험 파일이 없다" in r0.stdout, r0.stdout + r0.stderr))

        # S02: 정상 병렬 분할 + JUnit 병합 + 시간 기록 (+ 가능 시 커버리지 JSON 병합)
        ok_repo = base / "ok_repo"
        _write_pkg_and_tests(ok_repo)
        args = ["2", "-q", "tests/unit", "--junit-xml=reports/junit.xml"]
        if has_cov:
            args += ["--cov=pkg", "--cov-report=json:reports/coverage.json"]
        r1 = _run_split(ok_repo, *args)
        junit = ok_repo / "reports" / "junit.xml"
        n_cases = sum(1 for _ in ET.parse(junit).getroot().iter("testcase")) if junit.is_file() else -1
        times_file = ok_repo / "reports" / ".split_times.json"
        times_data = json.loads(times_file.read_text(encoding="utf-8")) if times_file.is_file() else {}
        cov_ok = True
        if has_cov:
            cov_file = ok_repo / "reports" / "coverage.json"
            cov_data = json.loads(cov_file.read_text(encoding="utf-8")) if cov_file.is_file() else {}
            cov_ok = any(k.replace("\\", "/").endswith("pkg/calc.py") for k in cov_data.get("files", {}))
        rows.append((
            "S02 병렬 분할 · JUnit 병합(2개) · 시간 기록" + (" · 커버리지 병합" if has_cov else ""),
            r1.returncode == 0 and n_cases == 2 and bool(times_data) and cov_ok,
            f"rc={r1.returncode} n={n_cases} times={times_data} cov_ok={cov_ok} out={r1.stdout[-180:]}{r1.stderr[-180:]}",
        ))

        # S03: 한 묶음 실패 → 종료 1 · 실패한 묶음 출력 표시
        bad_repo = base / "bad_repo"
        _write_pkg_and_tests(bad_repo, fail_second=True)
        r2 = _run_split(bad_repo, "2", "-q", "tests/unit", "--junit-xml=reports/junit.xml")
        rows.append((
            "S03 한 묶음 실패 → 종료 1 · 실패 출력 표시",
            r2.returncode == 1 and "묶음" in r2.stdout and "test_sub" in r2.stdout,
            f"rc={r2.returncode} out={r2.stdout[-240:]}{r2.stderr[-120:]}",
        ))

        # S04 (WO-H330 검토 회귀): pytest python_files 설정을 따라 check_price.py 수집 · 실패 감지
        cfg_repo = base / "cfg_repo"
        _write_pkg_and_tests(cfg_repo)
        (cfg_repo / "pyproject.toml").write_text(
            '[tool.pytest.ini_options]\npython_files = ["test_*.py", "check_*.py"]\n',
            encoding="utf-8",
            newline="\n",
        )
        (cfg_repo / "tests" / "unit" / "check_price.py").write_text(
            "def test_price():\n    assert 1 == 2\n",
            encoding="utf-8",
            newline="\n",
        )
        r3 = _run_split(cfg_repo, "2", "-q", "tests/unit", "--junit-xml=reports/junit.xml")
        rows.append((
            "S04 python_files=check_*.py 설정의 실패 시험도 수집해 종료 1",
            r3.returncode == 1 and "check_price" in r3.stdout,
            f"rc={r3.returncode} out={r3.stdout[-240:]}{r3.stderr[-120:]}",
        ))

        # S05 (WO-H330 검토 회귀): .split_times.json 의 null/문자열 값에서 TypeError 없이 복구
        bad_times = ok_repo / "reports" / ".split_times.json"
        bad_times.parent.mkdir(parents=True, exist_ok=True)
        bad_times.write_text('{"tests/unit/test_add.py": null, "tests/unit/test_sub.py": "oops"}', encoding="utf-8", newline="\n")
        r4 = _run_split(ok_repo, "2", "-q", "tests/unit", "--junit-xml=reports/junit.xml")
        rows.append((
            "S05 .split_times.json 비정상 값(null/문자열) 무시 · 정상 통과",
            r4.returncode == 0,
            f"rc={r4.returncode} out={r4.stdout[-200:]}{r4.stderr[-120:]}",
        ))

        # S06 (WO-H330 검토 회귀): 종료 0 이어도 JUnit XML 누락 · 손상 커버리지 파일은 실패
        miss_xml = base / "miss_xml"
        _write_pkg_and_tests(miss_xml)
        probe_code = (
            "import subprocess, sys, pathlib\n"
            f"sys.path.insert(0, {str(TOOL.parent)!r})\n"
            "import split_tests\n"
            "real_run = subprocess.run\n"
            "def fake_run(cmd, *a, **kw):\n"
            "    if '--collect-only' in cmd: return real_run(cmd, *a, **kw)\n"
            "    return subprocess.CompletedProcess(cmd, 0, b'', b'')\n"
            "subprocess.run = fake_run\n"
            "sys.argv = ['split_tests.py', '2', '-q', 'tests/unit', '--junit-xml=reports/junit.xml']\n"
            "raise SystemExit(split_tests.main())\n"
        )
        r5 = subprocess.run([PY, "-B", "-c", probe_code], cwd=miss_xml, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        cov_bad_ok = True
        cov_bad_detail = ""
        if has_cov:
            bad_cov = base / "bad_cov"
            _write_pkg_and_tests(bad_cov)
            cov_probe = (
                "import subprocess, sys, pathlib\n"
                f"sys.path.insert(0, {str(TOOL.parent)!r})\n"
                "import split_tests\n"
                "real_run = subprocess.run\n"
                "calls = 0\n"
                "def fake_run(cmd, *a, **kw):\n"
                "    global calls\n"
                "    if '--collect-only' in cmd or (len(cmd) > 2 and cmd[2] == 'coverage'): return real_run(cmd, *a, **kw)\n"
                "    r = real_run(cmd, *a, **kw)\n"
                "    calls += 1\n"
                "    if calls == 2:\n"
                "        pathlib.Path(kw['env']['COVERAGE_FILE']).write_text('not a sqlite db', encoding='utf-8')\n"
                "    return r\n"
                "subprocess.run = fake_run\n"
                "sys.argv = ['split_tests.py', '2', '-q', 'tests/unit', '--cov=pkg', '--cov-report=json:reports/coverage.json', '--junit-xml=reports/junit.xml']\n"
                "raise SystemExit(split_tests.main())\n"
            )
            r6 = subprocess.run([PY, "-B", "-c", cov_probe], cwd=bad_cov, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            cov_bad_ok = r6.returncode == 1 and "커버리지" in r6.stdout
            cov_bad_detail = f"cov_rc={r6.returncode} cov_out={r6.stdout[-180:]}"
        rows.append((
            "S06 JUnit XML 누락 · 손상 커버리지 파일 → 종료 1 (거짓 PASS 차단)",
            r5.returncode == 1 and "JUnit 보고서 없음" in r5.stdout and cov_bad_ok,
            f"xml_rc={r5.returncode} xml_out={r5.stdout[-180:]} {cov_bad_detail}",
        ))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    for name, ok, detail in rows:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f" — {detail}"))
    failed = [r for r in rows if not r[1]]
    print(f"{len(rows) - len(failed)}/{len(rows)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
