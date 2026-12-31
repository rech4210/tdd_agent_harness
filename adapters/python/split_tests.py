"""시험 파일을 몇 묶음으로 나눠 동시에 돌리고 결과를 하나로 합친다 (WO-H330).

config/gates.toml 의 단위 시험 명령 앞에 끼운다. 나머지 인자는 원래 pytest 명령 그대로다.
  cmd = ["python", "adapters/python/split_tests.py", "4", "-q", "tests/unit", "--cov=pkg", "--cov-report=json:reports/coverage.json", "--junit-xml=reports/junit.xml"]

- 파일 단위로만 나눈다. 지난 실행의 시간(reports/.split_times.json)으로 묶음의 무게를 맞추고, 없으면 파일 크기로 잰다.
- 묶음마다 임시 폴더와 커버리지 파일을 따로 쓴다. 시험이 0개인 묶음은 넘어가지만 전체가 0개면 실패다.
- 어느 묶음이든 실패하면 실패한다. 실패한 묶음의 출력만 보여 준다.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TIMES = Path("reports/.split_times.json")


def take(args: list[str], prefix: str) -> tuple[list[str], str]:
    """prefix 로 시작하는 인자를 빼고 그 값을 돌려준다."""
    hit = [a for a in args if a.startswith(prefix)]
    return [a for a in args if not a.startswith(prefix)], hit[-1][len(prefix):] if hit else ""


def _collect_args(args: list[str]) -> list[str]:
    """--collect-only 호출에 방해되는 커버리지·JUnit·출력 축약 옵션을 뺀다."""
    out: list[str] = []
    skip_next = False
    for a in args:
        if skip_next:
            skip_next = False
            continue
        if a in ("--cov", "--cov-report", "--junit-xml", "--junitxml"):
            skip_next = True
            continue
        if a.startswith(("--cov=", "--cov-report=", "--junit-xml=", "--junitxml=")):
            continue
        if a in ("-q", "--quiet", "-v", "--verbose") or re.fullmatch(r"-[qv]+", a):
            continue
        out.append(a)
    return out


def collect(args: list[str]) -> tuple[list[str], list[str], int, str]:
    """(시험 파일, 나머지 인자, 수집 종료 코드, 수집 오류 출력). pytest 설정(python_files 등)을 따른다."""
    files, rest, takes_value = [], [], False
    for a in args:
        p = Path(a)
        if takes_value or a.startswith("-") or not p.exists():
            rest.append(a)
            takes_value = a in ("-m", "-k", "-p", "-c", "-o", "-W")
    p = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "--no-header", "-p", "no:cacheprovider", *_collect_args(args)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    out = (p.stdout + p.stderr).decode("utf-8", "replace")
    if p.returncode not in (0, 5):
        return [], rest, p.returncode, out
    seen: set[str] = set()
    for line in p.stdout.decode("utf-8", "replace").splitlines():
        s = line.strip()
        if "::" in s:
            cand = s.split("::", 1)[0]
        elif m := re.match(r"^(.+?):\s*\d+$", s):
            cand = m.group(1)
        else:
            continue
        if cand and cand not in seen and Path(cand).is_file():
            seen.add(cand)
            files.append(Path(cand).as_posix())
    return files, rest, 0, ""


def share(files: list[str], n: int) -> list[list[str]]:
    try:
        raw = json.loads(TIMES.read_text(encoding="utf-8"))
        known = (
            {
                k: float(v)
                for k, v in raw.items()
                if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
            }
            if isinstance(raw, dict)
            else {}
        )
    except (OSError, ValueError):
        known = {}
    seen = [known[f] for f in files if f in known]
    guess = sum(seen) / len(seen) if seen else 0
    cost = {f: known.get(f, guess) if seen else Path(f).stat().st_size for f in files}
    parts, load = [[] for _ in range(n)], [0.0] * n
    for f in sorted(files, key=lambda f: -cost[f]):
        i = load.index(min(load))
        parts[i].append(f)
        load[i] += cost[f]
    return [p for p in parts if p]


def main() -> int:
    n, args = int(sys.argv[1]), sys.argv[2:]
    args, junit = take(args, "--junit-xml=")
    args, cov_json = take(args, "--cov-report=json:")
    files, rest, collect_rc, collect_err = collect(args)
    if collect_rc:
        print(f"시험 수집 실패 (종료 {collect_rc})\n" + "\n".join(collect_err.strip().splitlines()[-40:]))
        return 1
    if not files:
        print("시험 파일이 없다")
        return 1
    has_cov = any(a == "--cov" or a.startswith("--cov=") for a in rest)
    parts = share(files, n)
    with tempfile.TemporaryDirectory(prefix="split-", ignore_cleanup_errors=True) as td:
        tmp = Path(td).resolve()

        def run(i: int) -> tuple[int, str]:
            env = {**os.environ, "COVERAGE_FILE": str(tmp / f".coverage.{i}")}
            cmd = [sys.executable, "-m", "pytest", *rest, *(["--cov-report="] if cov_json else []), "-p", "no:cacheprovider",
                   f"--basetemp={tmp / f't{i}'}", f"--junit-xml={tmp / f'{i}.xml'}", *parts[i]]
            p = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True)
            return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")

        with ThreadPoolExecutor(len(parts)) as pool:
            done = list(pool.map(run, range(len(parts))))
        suites, times = ET.Element("testsuites"), {}
        bad = [i for i, (code, _) in enumerate(done) if code not in (0, 5)]  # 5: 이 묶음에 고른 시험이 없다
        bad_msgs: dict[int, str] = {}
        for i, (code, _) in enumerate(done):
            if code == 5:
                continue
            xml = tmp / f"{i}.xml"
            if not xml.is_file():
                if i not in bad:
                    bad.append(i)
                bad_msgs[i] = f"JUnit 보고서 없음: {xml.name}"
                continue
            try:
                root = ET.parse(xml).getroot()
            except ET.ParseError as e:
                if i not in bad:
                    bad.append(i)
                bad_msgs[i] = f"JUnit 보고서 손상: {xml.name} ({e})"
                continue
            suites.extend(list(root) if root.tag == "testsuites" else [root])
            for c in root.iter("testcase"):
                name = c.get("classname", "").split(".")
                f = next((f for f in parts[i] if f[:-3].split("/") == name[: f.count("/") + 1]), None)
                if f:
                    times[f] = round(times.get(f, 0) + float(c.get("time") or 0), 2)
        total = sum(1 for _ in suites.iter("testcase"))
        if junit:
            Path(junit).parent.mkdir(parents=True, exist_ok=True)
            ET.ElementTree(suites).write(junit, encoding="utf-8", xml_declaration=True)
        if cov_json and not bad:
            cov_files = sorted(tmp.glob(".coverage.*"))
            if has_cov:
                missing_cov = [i + 1 for i, (code, _) in enumerate(done) if code == 0 and not (tmp / f".coverage.{i}").is_file()]
                if missing_cov:
                    print(f"커버리지 파일 없음: 묶음 {missing_cov}")
                    return 1
            if not cov_files:
                print("커버리지를 합치지 못했다: 생성된 커버리지 파일이 없다")
                return 1
            env = {**os.environ, "COVERAGE_FILE": str(tmp / ".coverage")}
            for step in (["combine", *(str(f) for f in cov_files)], ["json", "-q", "-o", cov_json]):
                p = subprocess.run([sys.executable, "-m", "coverage", *step], env=env, capture_output=True)
                out = (p.stdout + p.stderr).decode("utf-8", "replace")
                if p.returncode or (step[0] == "combine" and ("Couldn't combine data file" in out or "Couldn't use data file" in out or "No data to combine" in out)):
                    print("커버리지를 합치지 못했다: " + out[-600:])
                    return 1
        for i in sorted(bad):
            detail = bad_msgs.get(i) or "\n".join(done[i][1].strip().splitlines()[-40:])
            print(f"── 묶음 {i + 1} (종료 {done[i][0]})\n{detail}")
        if not bad and times:
            TIMES.parent.mkdir(exist_ok=True)
            TIMES.write_text(json.dumps(times, indent=0, sort_keys=True), encoding="utf-8", newline="\n")
        print(f"시험 {total}개 · 묶음 {len(parts)}개 · " + ("모두 통과" if not bad and total else f"실패한 묶음 {len(bad)}개"))
        return 0 if total and not bad else 1


if __name__ == "__main__":
    sys.exit(main())
