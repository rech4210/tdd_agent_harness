"""하네스 자기 검사: selftest 병렬 러너 (WO-H95).

계약은 dev/WO-H95.md §3 · §4. 임시 root 에 가짜 tests/selftest/check_*.py 를 만들어 러너를 돌린다(실제 suite 는 돌리지 않는다).
- P01 통과만 → 0 · P02 실패 하나 → 1 · 끝까지 실행(뒤 파일도 돈다)
- P03 --fail-fast 는 첫 실패 뒤 새 파일을 시작하지 않는다
- P04 타임아웃 → TIMEOUT · 1 · 손자 프로세스가 남지 않는다 · P05 fail-fast 정리도 손자까지
- P06 진행 줄이 파일 끝날 때마다(전체 끝나기 전) 나온다
- P07 LPT: 직전 시간 기록 내림차순 · 모르는 파일 먼저 · P08 --sequential 이름순
- P09 결과 JSON 필드 · summary(`k/n 통과` · unittest) · P10 인자 오류 2 · P11 저장소 변경 경고(P11b ~ P11d __pycache__ 제외 범위)
WO-H168 (BD2) 계약 — dev/WO-H168.md §계약. 아래 사례는 구현 전에는 Red 다.
- L01~L07 LG1: 기본 로그 경로는 정규화된 root 별(같은 root 는 재사용) · 명시 --log-dir 보존 ·
  실행마다 mkdtemp 폴더를 자식 TEMP/TMP/TMPDIR 로 전달 · 정상/실패/타임아웃/KILLED 뒤 그 폴더만 정리 · 동시 실행은 서로 다른 폴더
- V01~V13 VF1(WO-H238 개정): 표시 없이 최초 FAIL/TIMEOUT 난 파일은 다른 파일 종료 뒤 단독 1회 재실행(동시 실패 5개 이하, --fail-fast 제외).
  성공 → ENV(종료 0, DONE 아래 이름·첫 실패 요약 출력) · 재실패 → FAIL · 6개 실패 → 재실행 없음 · --fail-fast → 재실행 없음 · 최초 출력 보존 · 텔레메트리 ENV
사용: python tests/selftest/check_h95_parallel_runner_cases.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "tests" / "selftest_runner.py"
PY = sys.executable

# 시작하면 ORDER_FILE 에 자기 이름을 한 줄 붙인다
HEAD = 'import os, sys, time, subprocess\nopen(os.environ["ORDER_FILE"], "a").write(os.path.basename(__file__)[:-3] + "\\n")\n'
PASS = HEAD + 'print("3/3 통과")\n'
UNIT = HEAD + 'print("Ran 4 tests in 0.1s\\n\\nOK (skipped=1)")\n'
FAIL = HEAD + 'print("BAD x")\nsys.exit(2)\n'
SLOW = HEAD + 'time.sleep(3)\nprint("1/1 통과")\n'
# 잠자는 손자를 띄우고 pid 를 남긴 뒤 자신도 잔다
HANG = HEAD + ('p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])\n'
               'open(os.environ["PID_FILE"], "w").write(str(p.pid))\ntime.sleep(120)\n')
DIRTY = HEAD + 'open("stray.txt", "w").write("x")\n'
# 파이썬 바이트코드 캐시만 남긴다 — 사례가 저장소에 쓴 것이 아니다 (A3, 2026-12-12)
NEAR = HEAD + 'os.makedirs("my__pycache__", exist_ok=True)\nopen("my__pycache__/x.txt", "w").write("x")\n'
PYC = HEAD + 'c = os.path.join(os.path.dirname(os.path.abspath(__file__)), "__pycache__")\nos.makedirs(c, exist_ok=True)\nopen(os.path.join(c, "m.cpython-312.pyc"), "wb").write(b"x")\n'

# --- WO-H168 · WO-H238 (표시 없는 단독 재실행) ---
SEEN = 'm = os.environ["ORDER_FILE"] + "." + os.path.basename(__file__)[:-3] + ".seen"\nif not os.path.exists(m):\n    open(m, "w").write("x")\n'
# 첫 실행만 실패(표시 파일이 이미 있으면 통과) — 최초 출력 문구를 남긴다
FIRST_FAIL = SEEN + '    print("FIRST-FAIL-OUTPUT")\n    sys.exit(2)\nprint("3/3 통과")\n'
FIRST_HANG = SEEN + '    print("FIRST-HANG-OUTPUT", flush=True)\n    time.sleep(120)\nprint("3/3 통과")\n'
FLAKY = HEAD + FIRST_FAIL
FLAKY_HANG = HEAD + FIRST_HANG
ALWAYS = HEAD + 'print("ALWAYS-FAIL-OUTPUT")\nsys.exit(2)\n'
SLOW_END = HEAD + 'time.sleep(2)\nopen(os.environ["ORDER_FILE"], "a").write("check_b_slow_end\\n")\nprint("1/1 통과")\n'
MARK_HANG = HEAD + 'time.sleep(120)\n'
# 자식이 본 TEMP/TMP/TMPDIR 를 REC_FILE 에 한 줄(JSON)로 남기고 그 폴더에 파일을 만든다.
# OTHER_REC 가 있으면 그 파일이 생길 때까지 최대 20초 기다려 두 실행이 겹치게 한다(대기 시간은 단언하지 않는다).
REC = HEAD + (
    'import json, tempfile\n'
    'rec = {"TEMP": os.environ.get("TEMP"), "TMP": os.environ.get("TMP"), "TMPDIR": os.environ.get("TMPDIR"),\n'
    '       "tempdir": tempfile.gettempdir(), "existed": os.path.isdir(os.environ.get("TMP") or "")}\n'
    'open(os.environ["REC_FILE"], "a").write(json.dumps(rec) + "\\n")\n'
    'open(os.path.join(os.environ["TMP"], "child.txt"), "w").write("x")\n'
    'o = os.environ.get("OTHER_REC")\n'
    'lim = time.time() + 20\n'
    'while o and not os.path.exists(o) and time.time() < lim: time.sleep(0.05)\n')
REC_PASS = REC + 'print("1/1 통과")\n'
REC_FAIL = REC + 'print("BAD rec")\nsys.exit(2)\n'
REC_HANG = REC + 'time.sleep(120)\n'
REC_SLOW_FAIL = REC + 'time.sleep(1.5)\nsys.exit(3)\n'


def alive(pid: int) -> bool:
    if os.name == "nt":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, errors="replace")
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def make(td: Path, files: dict[str, str], git: bool = False) -> tuple[Path, Path, Path]:
    root = td / "root"
    (root / "tests" / "selftest").mkdir(parents=True)
    for name, body in files.items():
        (root / "tests" / "selftest" / f"{name}.py").write_bytes(body.encode("utf-8"))
    if git:
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], cwd=root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i"], cwd=root, check=True)
    return root, td / "logs", td / "order.txt"


def run(root: Path, logs: Path, order: Path, *args: str, pid_file: Path | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ, ORDER_FILE=str(order), PID_FILE=str(pid_file or (root.parent / "pid.txt")))
    return subprocess.run([PY, str(RUNNER), "--root", str(root), "--log-dir", str(logs), "--python", PY, *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=300)


def runx(root: Path, logs: Path | None, base: Path, *args: str, extra: dict | None = None,
         timeout: float = 300) -> subprocess.CompletedProcess:
    """러너를 TEMP/TMP/TMPDIR = base 로 돌린다(기본 임시 위치를 통제). logs=None 이면 --log-dir 을 주지 않는다."""
    env = dict(os.environ, TEMP=str(base), TMP=str(base), TMPDIR=str(base), ORDER_FILE=str(root.parent / "order.txt"),
               PID_FILE=str(root.parent / "pid.txt"), REC_FILE=str(root.parent / "rec.jsonl"), **(extra or {}))
    cmd = [PY, str(RUNNER), "--root", str(root), "--python", PY, *args]
    if logs is not None:
        cmd += ["--log-dir", str(logs)]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=timeout)


def new_base(td: Path) -> Path:
    """통제된 TEMP 위치. 사용자 TEMP 에 이미 있던 누적분을 흉내 내는 표시 폴더 하나를 둔다."""
    base = td / "tmpbase"
    (base / "old-user-temp").mkdir(parents=True)
    (base / "old-user-temp" / "keep.txt").write_text("keep", encoding="utf-8")
    return base


def entries(base: Path) -> set[str]:
    return set(os.listdir(base))


def log_dirs(base: Path) -> list[str]:
    return sorted(n for n in entries(base) if n.startswith("agent-harness-selftest") and (base / n / "selftest-times.json").exists())


def recs(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def times_by_name(logs: Path) -> dict:
    try:
        return {f["name"]: f for f in json.loads((logs / "selftest-times.json").read_text(encoding="utf-8")).get("files", [])}
    except (OSError, ValueError):
        return {}


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def order_of(order: Path) -> list[str]:
    return order.read_text(encoding="utf-8").split() if order.exists() else []


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail))

    def td() -> Path:
        return Path(tempfile.mkdtemp(prefix="h95-"))

    r_, l_, o_ = make(td(), {"check_a": PASS, "check_b": UNIT})
    p = run(r_, l_, o_, "--workers", "2")
    case("P01 통과만 → 종료 0 · DONE 2/2", p.returncode == 0 and "DONE 2/2" in p.stdout, p.stdout + p.stderr)

    r_, l_, o_ = make(td(), {"check_a": FAIL, "check_b": PASS, "check_c": PASS})
    p = run(r_, l_, o_, "--sequential")
    case("P02 실패 하나 → 종료 1 · 끝까지(b · c 도 실행) · 단독 1회 재실행 · 실패 꼬리 요약",
         p.returncode == 1 and order_of(o_) == ["check_a", "check_b", "check_c", "check_a"] and "FAIL(2)" in p.stdout
         and "BAD x" in p.stdout, p.stdout + str(order_of(o_)))

    r_, l_, o_ = make(td(), {"check_a": FAIL, "check_b": PASS, "check_c": PASS})
    p = run(r_, l_, o_, "--sequential", "--fail-fast")
    case("P03 --fail-fast 는 첫 실패 뒤 새 파일을 시작하지 않음 · 종료 1",
         p.returncode == 1 and order_of(o_) == ["check_a"], p.stdout + str(order_of(o_)))

    t = td()
    r_, l_, o_ = make(t, {"check_hang": HANG})
    pid_file = t / "pid.txt"
    p = run(r_, l_, o_, "--timeout", "3", pid_file=pid_file)
    gpid = int(pid_file.read_text()) if pid_file.exists() else 0
    time.sleep(0.5)
    case("P04 타임아웃 → TIMEOUT · 종료 1 · 손자 정리",
         p.returncode == 1 and "TIMEOUT" in p.stdout and gpid > 0 and not alive(gpid),
         f"gpid={gpid} alive={gpid and alive(gpid)}\n{p.stdout}")

    t = td()
    r_, l_, o_ = make(t, {"check_a_hang": HANG, "check_b_fail": HEAD + 'time.sleep(1.5)\nsys.exit(3)\n'})
    pid_file = t / "pid.txt"
    p = run(r_, l_, o_, "--workers", "2", "--fail-fast", pid_file=pid_file)
    gpid = int(pid_file.read_text()) if pid_file.exists() else 0
    time.sleep(0.5)
    case("P05 fail-fast 정리 → 돌던 파일 KILLED · 손자 정리 · 빠르게 종료",
         p.returncode == 1 and "KILLED" in p.stdout and gpid > 0 and not alive(gpid),
         f"gpid={gpid}\n{p.stdout}")

    r_, l_, o_ = make(td(), {"check_fast": PASS, "check_slow": SLOW})
    env = dict(os.environ, ORDER_FILE=str(o_), PID_FILE=str(r_.parent / "pid.txt"))
    proc = subprocess.Popen([PY, str(RUNNER), "--root", str(r_), "--log-dir", str(l_), "--python", PY, "--workers", "2"],
                            stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env)
    first = proc.stdout.readline()
    still = proc.poll() is None
    rest = proc.communicate(timeout=60)[0]
    case("P06 진행 줄이 파일 끝날 때마다(전체 끝나기 전)", "check_fast ... OK" in first and still, first + rest)

    t = td()
    r_, l_, o_ = make(t, {"check_a": PASS, "check_b": PASS, "check_c": PASS, "check_new": PASS})
    l_.mkdir()
    (l_ / "selftest-times.json").write_text(json.dumps({"files": [
        {"name": "check_a", "seconds": 1.0}, {"name": "check_b", "seconds": 9.0}, {"name": "check_c", "seconds": 5.0}]}),
        encoding="utf-8")
    p = run(r_, l_, o_, "--workers", "1")
    case("P07 LPT — 모르는 파일 먼저, 그다음 직전 시간 내림차순",
         order_of(o_) == ["check_new", "check_b", "check_c", "check_a"], str(order_of(o_)))

    r_, l_, o_ = make(td(), {"check_c": PASS, "check_a": PASS, "check_b": PASS})
    p = run(r_, l_, o_, "--sequential")
    case("P08 --sequential 이름순", order_of(o_) == ["check_a", "check_b", "check_c"], str(order_of(o_)))

    r_, l_, o_ = make(td(), {"check_a": PASS, "check_b": UNIT, "check_c": FAIL})
    p = run(r_, l_, o_)
    doc = json.loads((l_ / "selftest-times.json").read_text(encoding="utf-8")) if (l_ / "selftest-times.json").exists() else {}
    by = {f["name"]: f for f in doc.get("files", [])}
    fields_ok = all(set(f) >= {"name", "seconds", "rc", "status", "summary"} for f in by.values())
    case("P09 결과 JSON 필드 · summary 추출",
         {"workers", "total_seconds", "started_at"} <= set(doc) and fields_ok
         and by.get("check_a", {}).get("summary") == "3/3 통과"
         and by.get("check_b", {}).get("summary") == "Ran 4 tests · OK (skipped=1)"
         and by.get("check_c", {}).get("status") == "FAIL" and by.get("check_c", {}).get("rc") == 2,
         json.dumps(doc, ensure_ascii=False)[:600])

    r_, l_, o_ = make(td(), {"check_a": PASS})
    bad = [run(r_, l_, o_, *x).returncode for x in (["--workers", "0"], ["--workers", "x"], ["--only", "check_zz"])]
    case("P10 인자 오류 → 종료 2", bad == [2, 2, 2], str(bad))

    r_, l_, o_ = make(td(), {"check_a": DIRTY}, git=True)
    p = run(r_, l_, o_)
    r2, l2, o2 = make(td(), {"check_a": PASS}, git=True)
    p2 = run(r2, l2, o2)
    case("P11 저장소 변경 경고(종료 코드는 그대로) · 변경 없으면 경고 없음",
         p.returncode == 0 and "경고: 실행 전후" in p.stdout and p2.returncode == 0 and "경고" not in p2.stdout,
         p.stdout + p2.stdout)
    r3, l3, o3 = make(td(), {"check_a": PYC}, git=True)
    p3 = run(r3, l3, o3)
    r4, l4, o4 = make(td(), {"check_a": PYC, "check_b": DIRTY}, git=True)
    p4 = run(r4, l4, o4)
    case("P11b __pycache__ 만 생기면 경고 없음 · 다른 파일과 함께면 경고 유지",
         p3.returncode == 0 and "경고" not in p3.stdout and "경고: 실행 전후" in p4.stdout,
         p3.stdout + p4.stdout)
    r5, l5, o5 = make(td(), {"check_a": NEAR}, git=True)
    p5 = run(r5, l5, o5)
    case("P11c 이름에 __pycache__ 가 들어간 일반 폴더(my__pycache__)에 쓰면 경고 유지", "경고: 실행 전후" in p5.stdout,
         p5.stdout)
    sys.path.insert(0, str(ROOT / "tests"))
    import selftest_runner as sr
    lines = {
        "!! harness/__pycache__/": True, "?? pkg/__pycache__/": True,
        " M fixtures/my__pycache__/data.txt": False,
        'R  tracked.txt -> "fixtures/my__pycache__/two words.txt"': False,
        " M pkg/__pycache__/m.pyc": False, "?? my__pycache__/": False, "!! build/": False,
        "?? __pycache__": False, "?? a/__pycache__": False, "?? pkg/__pycache__/m.pyc": True,
    }
    got = {k: sr._is_bytecode_cache(k + "\n") for k in lines}
    case("P11d 캐시 판별: 무시 · 미추적의 __pycache__ 구성 요소만 (추적 변경 · 이름 변경 · 비슷한 이름은 아님)",
         got == lines, str({k: v for k, v in got.items() if lines[k] != v}))

    # ===================== WO-H168 LG1 =====================
    t = td()
    base = new_base(t)
    r1, _, _ = make(t, {"check_a": PASS})
    t2 = td()
    r2, _, _ = make(t2, {"check_a": PASS})
    runx(r1, None, base)
    after1 = log_dirs(base)
    runx(r2, None, base)
    after2 = log_dirs(base)
    runx(r1, None, base)
    runx(t / "root" / ".." / "root", None, base)  # 같은 root 의 다른 표기
    after3 = log_dirs(base)
    case("L01 기본 로그 경로: root 가 다르면 다른 폴더 · 같은 root(다른 표기 포함)는 같은 폴더 재사용 · 접두 agent-harness-selftest",
         len(after1) == 1 and len(after2) == 2 and after3 == after2, f"{after1} {after2} {after3}")

    if os.name == "nt":
        t = td()
        base = new_base(t)
        r1, _, _ = make(t, {"check_a": PASS})
        r2x, _, _ = make(td(), {"check_a": PASS})
        runx(r1, None, base)
        runx(Path(str(r1).upper()), None, base)
        one_dir = log_dirs(base)
        runx(r2x, None, base)  # 다른 root 는 다른 폴더여야 한다(고정 이름이면 이 단언이 깨진다)
        case("L02 (Windows) 대소문자만 다른 root 표기도 같은 기본 로그 폴더 · 다른 root 는 다른 폴더",
             len(one_dir) == 1 and len(log_dirs(base)) == 2, f"{one_dir} {log_dirs(base)}")

    t = td()
    base = new_base(t)
    r_, l_, o_ = make(t, {"check_a": PASS})
    p = runx(r_, l_, base)
    case("L03 명시 --log-dir 보존: 그 경로에 기록 · 기본 로그 폴더를 만들지 않음 · 로그는 실행 뒤에도 남음",
         p.returncode == 0 and (l_ / "selftest-times.json").exists() and (l_ / "check_a.out").exists()
         and not [n for n in entries(base) if n.startswith("agent-harness-selftest")], p.stdout + p.stderr + str(entries(base)))

    t = td()
    base = new_base(t)
    r_, l_, o_ = make(t, {"check_a": REC_PASS, "check_b": REC_PASS})
    p = runx(r_, l_, base, "--workers", "2")
    rr = recs(t / "rec.jsonl")
    temps = {x["TEMP"] for x in rr}
    one = next(iter(temps)) if len(temps) == 1 else ""
    vals = rr[0] if rr else {}
    good = (p.returncode == 0 and len(rr) == 2 and len(temps) == 1 and one != ""
            and vals.get("TEMP") == vals.get("TMP") == vals.get("TMPDIR") == vals.get("tempdir") and vals.get("existed") is True
            and Path(one).parent.resolve() == base.resolve() and Path(one).resolve() != base.resolve())
    case("L04 자식 TEMP/TMP/TMPDIR = 이번 실행 전용 폴더(base 아래 새 폴더) · 한 실행의 파일들은 같은 폴더 · 자식이 그 안에 파일 생성",
         good, p.stdout + p.stderr + str(rr))
    case("L05 정상 종료 뒤 이번 실행 폴더만 삭제 · 기존 사용자 TEMP 누적분(old-user-temp)과 그 안 파일은 그대로",
         bool(one) and not Path(one).exists() and entries(base) == {"old-user-temp"}
         and read_text(base / "old-user-temp" / "keep.txt") == "keep", f"{one} {entries(base)}")

    def cleanup_case(name: str, files: dict[str, str], *args: str) -> None:
        t_ = td()
        b_ = new_base(t_)
        r_x, l_x, _ = make(t_, files)
        p_ = runx(r_x, l_x, b_, *args)
        ts_ = {x["TEMP"] for x in recs(t_ / "rec.jsonl")}
        gone = bool(ts_) and all(not Path(x).exists() for x in ts_)
        case(name, p_.returncode == 1 and len(ts_) == 1 and gone and entries(b_) == {"old-user-temp"},
             f"rc={p_.returncode} temps={ts_} entries={entries(b_)}\n{p_.stdout[-300:]}")

    cleanup_case("L06a 실패 종료(FAIL)에도 이번 실행 폴더만 정리", {"check_a": REC_FAIL}, "--sequential")
    cleanup_case("L06b TIMEOUT 종료에도 이번 실행 폴더만 정리", {"check_a": REC_HANG}, "--timeout", "3")
    cleanup_case("L06c fail-fast KILLED 종료에도 이번 실행 폴더만 정리",
                 {"check_a_hang": REC_HANG, "check_b_fail": REC_SLOW_FAIL}, "--workers", "2", "--fail-fast")

    t = td()
    base = new_base(t)
    ra, _, _ = make(t, {"check_a": REC_PASS})
    t2 = td()
    rb, _, _ = make(t2, {"check_a": REC_PASS})
    pa_rec, pb_rec = t / "rec.jsonl", t2 / "rec.jsonl"

    def spawn(root_: Path, tdir: Path, mine: Path, other: Path) -> subprocess.Popen:
        env_ = dict(os.environ, TEMP=str(base), TMP=str(base), TMPDIR=str(base), ORDER_FILE=str(tdir / "order.txt"),
                    REC_FILE=str(mine), OTHER_REC=str(other))
        return subprocess.Popen([PY, str(RUNNER), "--root", str(root_), "--log-dir", str(tdir / "logs"), "--python", PY],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace", env=env_)

    pa, pb = spawn(ra, t, pa_rec, pb_rec), spawn(rb, t2, pb_rec, pa_rec)
    oa = pa.communicate(timeout=120)[0]
    ob = pb.communicate(timeout=120)[0]
    ta = {x["TEMP"] for x in recs(pa_rec)}
    tb = {x["TEMP"] for x in recs(pb_rec)}
    case("L07 동시 실행(서로의 자식이 겹쳐 돌 때) 임시 폴더가 서로 다르고 둘 다 정리됨",
         pa.returncode == 0 and pb.returncode == 0 and len(ta) == 1 and len(tb) == 1 and ta != tb
         and all(not Path(x).exists() for x in ta | tb) and entries(base) == {"old-user-temp"},
         f"{ta} {tb} {entries(base)}\n{oa}\n{ob}")

    # ===================== WO-H168 VF1 · WO-H238 개정(표시 없이 5개 이하 단독 재실행) =====================
    def v_run(files: dict[str, str], *args: str, git: bool = False):
        t_ = td()
        r_x, l_x, o_x = make(t_, files, git=git)
        return run(r_x, l_x, o_x, *args), r_x, l_x, o_x

    def after_done(stdout: str) -> str:
        idx = stdout.find("DONE ")
        return stdout[idx:] if idx >= 0 else ""

    p, r_, l_, o_ = v_run({"check_flaky": FLAKY, "check_ok": PASS}, "--sequential")
    fl = times_by_name(l_).get("check_flaky", {})
    first = fl.get("first") if isinstance(fl.get("first"), dict) else {}
    out1, out2 = read_text(l_ / "check_flaky.out"), read_text(l_ / "check_flaky.retry.out")
    done_tail = after_done(p.stdout)
    case("V01 표시 없는 파일이 최초 FAIL 뒤 단독 재실행에서 성공 → 상태 ENV · rc 0 · 종료 0 · 파일은 정확히 2회 실행 · 진행 줄에 최초 FAIL(2) 표기 · DONE 아래 이름/첫 실패 요약 출력",
         p.returncode == 0 and order_of(o_).count("check_flaky") == 2 and fl.get("status") == "ENV" and fl.get("rc") == 0
         and "ENV" in p.stdout and "FAIL(2)" in p.stdout
         and "check_flaky" in done_tail and "FIRST-FAIL-OUTPUT" in done_tail,
         p.stdout + p.stderr + json.dumps(fl, ensure_ascii=False))
    case("V02 최초 결과 보존: JSON first={status FAIL, rc 2, seconds, summary} · 최초 출력은 <이름>.out · 재실행 출력은 <이름>.retry.out",
         first.get("status") == "FAIL" and first.get("rc") == 2 and isinstance(first.get("seconds"), (int, float))
         and "summary" in first and "FIRST-FAIL-OUTPUT" in out1 and "3/3 통과" in out2 and "3/3 통과" not in out1,
         f"first={first}\nout1={out1[:120]}\nout2={out2[:120]}")
    case("V03 ENV 는 DONE 줄에 따로 센다: `DONE 2/2 (FAIL 0, TIMEOUT 0, ENV 1)`",
         "DONE 2/2 (FAIL 0, TIMEOUT 0, ENV 1)" in p.stdout, p.stdout)

    p, r_, l_, o_ = v_run({"check_always": ALWAYS}, "--sequential")
    al = times_by_name(l_).get("check_always", {})
    case("V04 표시 없는 파일이 재실행에서도 실패 → 종료 1 · 상태 FAIL · 정확히 2회(재실행은 1회뿐) · 최초 결과 first 와 두 출력 모두 보존",
         p.returncode == 1 and order_of(o_).count("check_always") == 2 and al.get("status") == "FAIL"
         and isinstance(al.get("first"), dict) and al["first"].get("status") == "FAIL"
         and "ALWAYS-FAIL-OUTPUT" in read_text(l_ / "check_always.out")
         and "ALWAYS-FAIL-OUTPUT" in read_text(l_ / "check_always.retry.out") and "DONE 0/1 (FAIL 1, TIMEOUT 0, ENV 0)" in p.stdout,
         p.stdout + json.dumps(al, ensure_ascii=False))

    six_fails = {f"check_f{i}": FLAKY for i in range(1, 7)}
    p, r_, l_, o_ = v_run(six_fails, "--sequential")
    by6, oo6 = times_by_name(l_), order_of(o_)
    cnt6 = {n: oo6.count(n) for n in six_fails}
    case("V05 6개 실패 → 재실행 없음: 각 1회만 실행 · 종료 1 · ENV 0 · FAIL 6 · first 없음",
         p.returncode == 1 and all(v == 1 for v in cnt6.values())
         and "DONE 0/6 (FAIL 6, TIMEOUT 0, ENV 0)" in p.stdout
         and all(by6.get(n, {}).get("status") == "FAIL" and "first" not in by6.get(n, {}) for n in six_fails),
         f"{cnt6}\n{p.stdout}")

    five_fails = {f"check_f{i}": FLAKY for i in range(1, 6)}
    p, r_, l_, o_ = v_run(five_fails, "--sequential")
    by5, oo5 = times_by_name(l_), order_of(o_)
    cnt5 = {n: oo5.count(n) for n in five_fails}
    done_tail5 = after_done(p.stdout)
    case("V06 5개 실패 경계 → 단독 재실행: 각 2회 실행 · 종료 0 · ENV 5 · DONE 아래 5개 이름 모두 출력",
         p.returncode == 0 and all(v == 2 for v in cnt5.values())
         and "DONE 5/5 (FAIL 0, TIMEOUT 0, ENV 5)" in p.stdout
         and all(by5.get(n, {}).get("status") == "ENV" and n in done_tail5 for n in five_fails),
         f"{cnt5}\n{p.stdout}")

    p, r_, l_, o_ = v_run({"check_a_flaky": FLAKY, "check_b_slow": SLOW_END}, "--workers", "3")
    oo = order_of(o_)
    idx = [i for i, x in enumerate(oo) if x == "check_a_flaky"]
    case("V07 재실행은 단독: 다른 파일이 돌고 있는 동안에는 시작하지 않음(느린 파일이 끝난 뒤에 두 번째 flaky 시작)",
         p.returncode == 0 and len(idx) == 2 and "check_b_slow_end" in oo and idx[1] > oo.index("check_b_slow_end"),
         str(oo) + p.stdout)

    p, r_, l_, o_ = v_run({"check_hang": FLAKY_HANG}, "--timeout", "3")
    fh = times_by_name(l_).get("check_hang", {})
    done_tail_h = after_done(p.stdout)
    case("V08 표시 없는 파일의 최초 TIMEOUT 도 단독 1회 재실행 → 성공이면 ENV · 종료 0 · first.status TIMEOUT · 최초 출력 보존 · DONE 아래 이름 출력",
         p.returncode == 0 and order_of(o_).count("check_hang") == 2 and fh.get("status") == "ENV"
         and isinstance(fh.get("first"), dict) and fh["first"].get("status") == "TIMEOUT"
         and "FIRST-HANG-OUTPUT" in read_text(l_ / "check_hang.out")
         and "check_hang" in done_tail_h, p.stdout + json.dumps(fh, ensure_ascii=False))

    p, r_, l_, o_ = v_run({"check_a_flaky": FLAKY, "check_b": PASS, "check_c": PASS}, "--sequential", "--fail-fast")
    fl = times_by_name(l_).get("check_a_flaky", {})
    case("V09 --fail-fast + 최초 실패: 재실행 없음 · 새 파일 미시작 · 종료 1 · FAIL · first 없음",
         p.returncode == 1 and order_of(o_) == ["check_a_flaky"] and fl.get("status") == "FAIL"
         and "first" not in fl, p.stdout + str(order_of(o_)))

    p, r_, l_, o_ = v_run({"check_a_always": ALWAYS, "check_b": PASS}, "--sequential", "--fail-fast")
    case("V10 --fail-fast + 항상 실패: 정확히 1회 · 뒤 파일 미시작 · 종료 1 · FAIL",
         p.returncode == 1 and order_of(o_) == ["check_a_always"]
         and times_by_name(l_).get("check_a_always", {}).get("status") == "FAIL", p.stdout + str(order_of(o_)))

    p, r_, l_, o_ = v_run({"check_a_hang": MARK_HANG, "check_b_fail": HEAD + 'time.sleep(1.5)\nsys.exit(3)\n'},
                          "--workers", "2", "--fail-fast")
    case("V11 fail-fast 로 KILLED 된 파일은 재실행하지 않음(KILLED 는 재실행 대상 아님) — 1회만 실행",
         p.returncode == 1 and "KILLED" in p.stdout and order_of(o_).count("check_a_hang") == 1,
         p.stdout + str(order_of(o_)))

    t = td()
    r_, l_, o_ = make(t, {"check_a_flaky": FLAKY, "check_b": PASS}, git=True)
    p = run(r_, l_, o_, "--workers", "1", "--wo", "WO-H999")
    ev_path = r_ / "reports" / "events.jsonl"
    evs = [json.loads(x) for x in read_text(ev_path).splitlines() if x.strip()]
    own_events = [e for e in evs if e.get("kind") == "selftest_run"]
    ev = own_events[0] if len(own_events) == 1 else {}
    fe = {f.get("name"): f for f in ev.get("files", [])}
    fx = fe.get("check_a_flaky", {})
    case("V12 텔레메트리: ENV 사건이 기록됨(검증 통과) · files[].status ENV rc 0 first 보존 · completed true · exit_code 0 · 러너 종료 0 · 기록 실패 없음",
         p.returncode == 0 and "계측 기록 실패" not in p.stderr and ev.get("kind") == "selftest_run"
         and ev.get("completed") is True and ev.get("exit_code") == 0 and fx.get("status") == "ENV" and fx.get("rc") == 0
         and isinstance(fx.get("first"), dict) and fx["first"].get("status") == "FAIL"
         and ev.get("executed") == 2 and ev.get("planned") == 2, p.stdout + p.stderr + json.dumps(ev, ensure_ascii=False)[:600])

    p, r_, l_, o_ = v_run({"check_flaky": FLAKY}, "--sequential", "--fail-fast", "--wo", "WO-H999", git=True)
    own = [e for e in (json.loads(x) for x in read_text(r_ / "reports/events.jsonl").splitlines() if x.strip())
           if e.get("kind") == "selftest_run"]
    event = own[0] if len(own) == 1 else {}
    case("V13 fail-fast 단일 실패는 재실행 없이 FAIL 로 중단 상태를 정확히 기록(계측 스키마 오류 없음)",
         p.returncode == 1 and event.get("stopped") is False and event.get("completed") is True
         and event.get("executed") == 1 and event.get("files", [{}])[0].get("status") == "FAIL"
         and "계측 기록 실패" not in p.stderr, p.stdout + p.stderr + json.dumps(event, ensure_ascii=False))

    # V14: HARNESS_LIVE_DIR 강제 격리 (호출자 값 덮어쓰기, 보드 시험은 비활성화하지 않음)
    sys.path.insert(0, str(ROOT / "tests"))
    import selftest_runner as _sr  # noqa: E402
    caller_env = {"HARNESS_LIVE_DIR": "/caller/should-not-win"}
    forced_plain = td() / "live-plain"
    forced_board = td() / "live-board"
    env_plain = _sr._child_env(caller_env, "check_some_plain_cases", live_dir=forced_plain)
    env_board = _sr._child_env(caller_env, "check_h251_live_board_cases", live_dir=forced_board)
    case("V14 _child_env 가 모든 시험에 HARNESS_LIVE_DIR 을 강제 덮어쓰고 비보드 시험만 비활성화한다",
         env_plain.get("HARNESS_LIVE_DIR") == str(forced_plain)
         and env_plain.get("HARNESS_LIVE_DISABLE") == "1"
         and env_board.get("HARNESS_LIVE_DIR") == str(forced_board)
         and "HARNESS_LIVE_DISABLE" not in env_board,
         f"plain={env_plain!r} board={env_board!r}")

    # V15: 우선순위 정렬 및 기록 시 selftest_rel 전달/기본값 처리 (NameError 회귀 방지)
    t15 = td()
    r15, l15, _ = make(t15, {"check_a": PASS})
    captured_runs: list[dict] = []

    class _StubTP:
        @staticmethod
        def validate_history_data(_raw):
            return []

        @staticmethod
        def load_history(_p):
            return {"version": 1, "tests": {}}

        @staticmethod
        def compute_priority_plan(_p, changed_files=()):
            return {"tier1_ids": ["tests/selftest/check_a.py"], "tier2_ids": []}

        @staticmethod
        def _prepare_changed_tokens(items):
            return list(items)

        @staticmethod
        def _matches_changed_files(_rel, _tokens):
            return False

        @staticmethod
        def record_run(_p, *, commit_sha, dirty_fp, tests):
            captured_runs.append({"commit_sha": commit_sha, "dirty_fp": dirty_fp, "tests": dict(tests)})

    hist15 = t15 / "hist.json"
    hist15.write_text('{"version": 1, "tests": {}}\n', encoding="utf-8")
    f15 = r15 / "tests" / "selftest" / "check_a.py"
    q15, n1_15, n2_15, n3_15, writable15 = _sr._order_by_priority(
        [f15], {}, hist15, [], _StubTP, selftest_rel="tests/selftest"
    )
    res15 = [{"name": "check_a", "status": "OK", "seconds": 0.25}]
    _sr._record_priority_results(
        hist15, res15, root=r15, head_sha="a" * 40, tp=_StubTP, writable=True,
        log_dir=l15, state_key=("a" * 40, "clean"), selftest_rel="tests/selftest",
    )
    _sr._record_priority_results(
        hist15, res15, root=r15, head_sha="a" * 40, tp=_StubTP, writable=True,
        log_dir=l15, state_key=("a" * 40, "clean"),
    )
    case("V15 _order_by_priority/_record_priority_results 가 selftest_rel 명시 및 기본값 모두에서 정상 기록한다",
         q15 == [f15] and (n1_15, n2_15, n3_15) == (1, 0, 0) and writable15 is True
         and len(captured_runs) == 2
         and all("tests/selftest/check_a.py" in c["tests"] for c in captured_runs),
         f"q={q15} counts={(n1_15, n2_15, n3_15)} writable={writable15} runs={captured_runs!r}")

    bad = [x for x in results if not x[1]]
    for name, ok, detail in results:
        print(f"{'OK ' if ok else 'BAD'} {name}{('  — ' + detail) if detail and not ok else ''}")
    print(f"\n{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
