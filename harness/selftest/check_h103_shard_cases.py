"""하네스 자기 검사: selftest 러너의 기계 간 분할 --shard K/N (WO-H103).

계약은 dev/WO-H103.md §3. 여러 CI 러너(상시 켜 둔 PC)가 같은 커밋에서 각자 K/N 을 돌려 합치면 전체가 된다.
임시 root 에 가짜 harness/selftest/check_*.py 와 harness/selftest_weights.json 을 만들어 러너를 돌린다.
- S01 모든 K 의 합집합 = 전체 파일, 서로 겹치지 않는다 (N = 2, 3)
- S02 분할은 root 의 harness/selftest_weights.json 만으로 정해진다 — log-dir 의 직전 시간 기록이 달라도 같은 분할
- S03 LPT 균형: 무게 [10,9,2,2,1,1] / N=2 → 각 분할 합 12.5 근처(차 ≤ 1), 가장 무거운 둘은 서로 다른 분할
- S04 무게를 모르는 파일은 가장 무거운 것으로 친다(결정적, 이름순 동률 처리)
- S05 --only 와 함께 쓰면 --only 로 좁힌 뒤 나눈다
- S06 인자 오류 → 2: 0/2, 3/2, 2/0, a/b, 1/33, "1", 빈 분할(파일 2개에 N=3 의 3/3)
- S07 분할 실행의 DONE 분모는 그 분할의 파일 수, 첫 줄에 "shard K/N" 과 파일 수를 알린다
- S08 --wo 계측 이벤트에 "shard": "K/N" 이 들어가고 planned 는 분할의 파일 수
사용: python harness/selftest/check_h103_shard_cases.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "harness" / "selftest_runner.py"
PY = sys.executable

# 시작하면 ORDER_FILE 에 자기 이름을 한 줄 붙인다 (Windows 다중 워커 동시 쓰기 경합 대비 원자적 파일 잠금 및 지수 백오프)
BODY = (
    'import os, sys, time\n'
    'p = os.environ["ORDER_FILE"]\n'
    'lock = p + ".lock"\n'
    'line = os.path.basename(__file__)[:-3] + "\\n"\n'
    'written = False\n'
    'for attempt in range(100):\n'
    '    try:\n'
    '        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)\n'
    '        try:\n'
    '            with open(p, "a", encoding="utf-8") as f:\n'
    '                f.write(line)\n'
    '                f.flush()\n'
    '        finally:\n'
    '            os.close(fd)\n'
    '            try:\n'
    '                os.unlink(lock)\n'
    '            except OSError:\n'
    '                pass\n'
    '        written = True\n'
    '        break\n'
    '    except OSError:\n'
    '        time.sleep(min(0.2, 0.005 * (1.3 ** attempt)))\n'
    'if not written:\n'
    '    sys.stderr.write("ORDER_FILE 쓰기 재시도 실패\\n")\n'
    '    sys.exit(1)\n'
    'print("1/1 통과")\n'
)


def make(td: Path, names: list[str], weights: dict[str, float] | None, git: bool = False) -> tuple[Path, Path, Path]:
    root = td / "root"
    (root / "harness" / "selftest").mkdir(parents=True)
    for n in names:
        (root / "harness" / "selftest" / f"{n}.py").write_bytes(BODY.encode("utf-8"))
    if weights is not None:
        (root / "harness" / "selftest_weights.json").write_bytes(json.dumps(weights).encode("utf-8"))
    if git:
        g = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false"]
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run([*g, "add", "-A"], cwd=root, check=True)
        subprocess.run([*g, "commit", "-qm", "i"], cwd=root, check=True)
    return root, td / "logs", td / "order.txt"


def run(root: Path, logs: Path, order: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, ORDER_FILE=str(order))
    return subprocess.run([PY, str(RUNNER), "--root", str(root), "--log-dir", str(logs), "--python", PY, *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=300)


def ran(order: Path) -> list[str]:
    return order.read_text(encoding="utf-8").split() if order.exists() else []


def shard_sets(td: Path, names: list[str], weights: dict[str, float] | None, n: int, *extra: str,
               times: dict[str, float] | None = None) -> tuple[list[set[str]], list[subprocess.CompletedProcess]]:
    out: list[set[str]] = []
    procs: list[subprocess.CompletedProcess] = []
    root, _, _ = make(td, names, weights)
    for k in range(1, n + 1):
        logs, order = td / f"logs{k}", td / f"order{k}.txt"
        if times is not None:
            logs.mkdir(parents=True, exist_ok=True)
            doc = {"files": [{"name": nm, "seconds": s} for nm, s in times.items()]}
            (logs / "selftest-times.json").write_bytes(json.dumps(doc).encode("utf-8"))
        p = run(root, logs, order, "--shard", f"{k}/{n}", *extra)
        procs.append(p)
        out.append(set(ran(order)))
    return out, procs


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail))

    def td() -> Path:
        return Path(tempfile.mkdtemp(prefix="h103-"))

    names6 = ["check_a", "check_b", "check_c", "check_d", "check_e", "check_f"]
    w6 = {"check_a": 10, "check_b": 9, "check_c": 2, "check_d": 2, "check_e": 1, "check_f": 1}
    expected_w6_0 = {"check_a", "check_d", "check_f"}
    expected_w6_1 = {"check_b", "check_c", "check_e"}
    expected_w6_n3 = [{"check_a"}, {"check_b"}, {"check_c", "check_d", "check_e", "check_f"}]

    # S01 합집합 = 전체, 겹침 없음 및 기대 버킷 일치 검증
    for n in (2, 3):
        sets, procs = shard_sets(td(), names6, w6, n)
        union = set().union(*sets)
        overlap = sum(len(s) for s in sets) - len(union)
        bucket_ok = True
        if n == 2:
            bucket_ok = (sets[0] == expected_w6_0 and sets[1] == expected_w6_1)
        elif n == 3:
            bucket_ok = (sets == expected_w6_n3)
        case(f"S01 N={n} 합집합=전체·겹침 0", union == set(names6) and overlap == 0 and bucket_ok and all(p.returncode == 0 for p in procs),
             f"sets={[sorted(s) for s in sets]} rc={[p.returncode for p in procs]}")

    # S02 log-dir 직전 기록이 달라도 분할은 같다 (뒤집힌 시간 기록)
    base, _ = shard_sets(td(), names6, w6, 2)
    flipped, _ = shard_sets(td(), names6, w6, 2, times={"check_a": 0.1, "check_f": 500, "check_e": 400})
    case("S02 분할은 root 의 무게 파일로만 정해짐",
         base == flipped and base[0] == expected_w6_0 and base[1] == expected_w6_1,
         f"base={[sorted(s) for s in base]} flipped={[sorted(s) for s in flipped]}")

    # S03 LPT 균형 (가중치 정확 일치 및 무거운 둘 분리)
    sets, _ = shard_sets(td(), names6, w6, 2)
    loads = [sum(w6[x] for x in s) for s in sets]
    apart = ("check_a" in sets[0]) != ("check_b" in sets[0])
    case("S03 LPT 균형(차 ≤ 1, 무거운 둘은 갈라짐)",
         len(loads) == 2 and abs(loads[0] - loads[1]) <= 1 and apart and
         sets[0] == expected_w6_0 and sets[1] == expected_w6_1,
         f"loads={loads} sets={[sorted(s) for s in sets]}")

    # S03b 비대칭 가중치 LPT 정확 검증 (가중치 무시 변이 시 2:2 로 실패)
    s_lpt, _ = shard_sets(td(), ["check_big", "check_s1", "check_s2", "check_s3"],
                          {"check_big": 100, "check_s1": 1, "check_s2": 1, "check_s3": 1}, 2)
    case("S03b 비대칭 LPT 정확 버킷 배정 (1:3)",
         s_lpt[0] == {"check_big"} and s_lpt[1] == {"check_s1", "check_s2", "check_s3"},
         f"s_lpt={[sorted(s) for s in s_lpt]}")

    # S03c 순차 실행 시 샤드 내부 파일명 오름차순 순서 보존 검증
    d_seq = td()
    root_seq, logs_seq, order_seq = make(d_seq, names6, w6)
    p_seq = run(root_seq, logs_seq, order_seq, "--shard", "1/2", "--sequential")
    seq_ran = ran(order_seq)
    case("S03c 순차 실행 시 샤드 내부 오름차순 정렬 실행",
         p_seq.returncode == 0 and seq_ran == sorted(expected_w6_0),
         f"seq_ran={seq_ran} expected={sorted(expected_w6_0)}")

    # S04 무게 모르는 파일 = 가장 무거움, 결정적
    names = ["check_new", "check_x", "check_y"]
    w = {"check_x": 5, "check_y": 4}
    s1, _ = shard_sets(td(), names, w, 2)
    s2, _ = shard_sets(td(), names, w, 2)
    # 모르는 파일 = 알려진 최대 무게(5) → 무게 동률이면 이름순: new(5)→1, x(5)→2, y(4)→ 동률 5/5 → 번호 작은 1
    case("S04 모르는 파일은 알려진 최대 무게로·결정적", s1 == s2 and s1[0] == {"check_new", "check_y"} and s1[1] == {"check_x"},
         f"s1={[sorted(s) for s in s1]} s2={[sorted(s) for s in s2]}")

    # S04b 무게 파일이 없으면 모두 1 → 이름순으로 번갈아 3/3
    s3, p3 = shard_sets(td(), names6, None, 2)
    s4, _ = shard_sets(td(), names6, None, 2)
    case("S04b 무게 파일 없음 → 결정적·3/3 균형", s3 == s4 and set().union(*s3) == set(names6) and [len(s) for s in s3] == [3, 3]
         and all(p.returncode == 0 for p in p3), f"{[sorted(s) for s in s3]}")

    # S05 --only 로 좁힌 뒤 나눈다 (좁힌 목록 c(2), d(2), e(1) 기준 LPT N=2 -> {c, e} vs {d})
    sets, procs = shard_sets(td(), names6, w6, 2, "--only", "check_c", "check_d", "check_e")
    union = set().union(*sets)
    expected_only_buckets = [{"check_c", "check_e"}, {"check_d"}]
    case("S05 --only 뒤에 분할", union == {"check_c", "check_d", "check_e"} and sum(len(s) for s in sets) == 3 and sets == expected_only_buckets,
         f"{[sorted(s) for s in sets]} rc={[p.returncode for p in procs]}")

    # S06 인자 오류 → 2
    d = td()
    root, logs, order = make(d, names6, w6)
    for bad in ("0/2", "3/2", "2/0", "a/b", "1/33", "1", "1/" + "9" * 5000):
        p = run(root, logs, order, "--shard", bad)
        case(f"S06 --shard {bad[:10]} → 2", p.returncode == 2, f"rc={p.returncode} {p.stderr[-200:]}")
    d2 = td()
    root2, logs2, order2 = make(d2, ["check_a", "check_b"], {"check_a": 1, "check_b": 1})
    p = run(root2, logs2, order2, "--shard", "3/3")
    case("S06 빈 분할 → 2 · 아무것도 돌지 않음", p.returncode == 2 and ran(order2) == [], f"rc={p.returncode} ran={ran(order2)}")

    # S07 DONE 분모 = 분할 파일 수, 첫 줄 알림
    d = td()
    root, logs, order = make(d, names6, w6)
    p = run(root, logs, order, "--shard", "1/2")
    mine = ran(order)
    first = p.stdout.splitlines()[0] if p.stdout else ""
    done = re.search(r"DONE (\d+)/(\d+)", p.stdout)
    case("S07 첫 줄 shard 알림 · DONE k/분할수", "shard 1/2" in first and str(len(mine)) in first
         and done is not None and done.group(1) == done.group(2) == str(len(mine)) and p.returncode == 0,
         f"first={first!r} done={done.group(0) if done else None} mine={mine}")

    # S08 --wo 계측
    d = td()
    root, logs, order = make(d, names6, w6, git=True)
    p = run(root, logs, order, "--shard", "2/2", "--wo", "WO-H103")
    events = root / "reports" / "events.jsonl"
    ev = None
    if events.exists():
        rows = [json.loads(x) for x in events.read_text(encoding="utf-8").splitlines() if x.strip()]
        ev = next((r for r in reversed(rows) if r.get("kind") == "selftest_run"), None)
    mine = ran(order)
    case("S08 계측에 shard·planned=분할 파일 수", ev is not None and ev.get("shard") == "2/2" and ev.get("planned") == len(mine)
         and ev.get("executed") == len(mine), f"rc={p.returncode} ev={ {k: ev.get(k) for k in ('shard', 'planned', 'executed')} if ev else None} mine={mine} {p.stderr[-300:]}")

    # S09 계측 검증기: shard 는 선택 필드, 있으면 "K/N"(1 ≤ K ≤ N ≤ 32) 문자열
    sys.path.insert(0, str(ROOT / "harness"))
    import selftest_telemetry as tel

    good = {"schema": 1, "kind": "selftest_run", "wo": "WO-H103", "run_id": "a" * 32, "head": "b" * 40,
            "started_at": "2026-11-02T00:00:00+00:00", "ended_at": "2026-11-02T00:00:01+00:00", "seconds": 1.0,
            "planned": 1, "executed": 1, "completed": True, "stopped": False, "exit_code": 0,
            "files": [{"name": "check_a", "seconds": 1.0, "rc": 0, "status": "OK", "summary": None}]}

    def accepts(ev: dict) -> bool:
        try:
            tel.validate_event(ev)
            return True
        except ValueError:
            return False

    case("S09 shard 없음 허용(기존 이벤트 호환)", accepts(good))
    case("S09 shard 1/2 허용", accepts(dict(good, shard="1/2")))
    for bad in ("0/2", "3/2", "1/33", "1", "1/" + "9" * 5000, 2, None):
        lbl = bad if isinstance(bad, (int, type(None))) else bad[:10]
        case(f"S09 shard {lbl!r} 거부", not accepts(dict(good, shard=bad)))

    ok = sum(1 for _, g, _ in results if g)
    for name, good, detail in results:
        print(f"{'OK  ' if good else 'FAIL'} {name}" + ("" if good else f"  — {detail}"))
    print(f"{ok}/{len(results)} 통과")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
