"""WO-H195 준비 대기 · 배정 status 불일치 (kpi.py 파생 지표, 새 수동 기록 없음).

준비(ready) = 그 WO 의 마지막 H3 human_wait_end. 착수 = 준비 이후 첫 implementer model_usage 또는 implementer gate_run.
동시 준비 최대 = 준비~착수(미착수는 끝까지) 구간이 가장 많이 겹친 수.
status 불일치 = assignments status "open" 인데 종료 태그(<compact>-closed, gates.toml [harness] closed_tag)가 있음.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "harness"))

import kpi  # noqa: E402

FAILS: list[str] = []
PASSES = 0


def case(name: str, good: bool, detail: str = "") -> None:
    global PASSES
    if good:
        PASSES += 1
    else:
        FAILS.append(f"{name}: {detail}")


def ev(t: str, kind: str, **f: object) -> dict:
    return {"ts": f"2026-12-01T{t}:00Z", "kind": kind, "head": "abc", **f}


def h3_end(t: str, wo: str) -> dict:
    return ev(t, "human_wait_end", stage="H3", wo=wo)


def main() -> int:
    if not hasattr(kpi, "ready_wait_rows") or not hasattr(kpi, "status_drift"):
        print("RW00 kpi.ready_wait_rows · kpi.status_drift 없음")
        print("0/1 통과")
        return 1

    # RW01 기본: H3 끝 10:00 → implementer model_usage 10:30 = 30분
    rows, peak = kpi.ready_wait_rows([
        h3_end("10:00", "WO-A"),
        ev("10:30", "model_usage", role="implementer", wo="WO-A"),
    ])
    r = {x["WO"]: x for x in rows}
    case("RW01 준비→착수 30분", r.get("WO-A", {}).get("준비→착수(분)") == "30.0", str(rows))

    # RW02 착수는 implementer gate_run 도 인정, 먼저 온 것
    rows, _ = kpi.ready_wait_rows([
        h3_end("10:00", "WO-A"),
        ev("10:10", "gate_run", role="implementer", wo="WO-A"),
        ev("10:40", "model_usage", role="implementer", wo="WO-A"),
    ])
    case("RW02 먼저 온 착수 근거", rows and rows[0]["준비→착수(분)"] == "10.0", str(rows))

    # RW03 다른 역할 · 다른 WO 사건은 착수가 아님 → 미착수
    rows, _ = kpi.ready_wait_rows([
        h3_end("10:00", "WO-A"),
        ev("10:05", "gate_run", role="test_author", wo="WO-A"),
        ev("10:06", "model_usage", role="implementer", wo="WO-B"),
    ])
    case("RW03 미착수", rows and rows[0]["준비→착수(분)"] == "미착수", str(rows))

    # RW04 H3 를 다시 받으면 마지막 H3 끝이 준비 시각 (재승인 뒤 착수)
    rows, _ = kpi.ready_wait_rows([
        h3_end("09:00", "WO-A"),
        h3_end("10:00", "WO-A"),
        ev("10:20", "model_usage", role="implementer", wo="WO-A"),
    ])
    case("RW04 마지막 H3 기준", rows and rows[0]["준비→착수(분)"] == "20.0", str(rows))

    # RW05 H3 기록이 없는 WO 는 행이 없다(0 아님)
    rows, peak = kpi.ready_wait_rows([ev("10:20", "model_usage", role="implementer", wo="WO-A")])
    case("RW05 H3 없으면 행 없음", rows == [] and peak[0] == 0, f"{rows} {peak}")

    # RW06 동시 준비 최대: A 10:00~10:30, B 10:10~10:50, C 10:20~미착수 → 10:20 에 3
    rows, peak = kpi.ready_wait_rows([
        h3_end("10:00", "WO-A"), h3_end("10:10", "WO-B"), h3_end("10:20", "WO-C"),
        ev("10:30", "model_usage", role="implementer", wo="WO-A"),
        ev("10:50", "gate_run", role="implementer", wo="WO-B"),
    ])
    case("RW06 동시 준비 최대 3", peak[0] == 3 and "10:20" in str(peak[1]), str(peak))

    # RW07 직렬이면 최대 1 (착수 시각 = 다음 준비 시각이어도 겹치지 않음)
    _, peak = kpi.ready_wait_rows([
        h3_end("10:00", "WO-A"), ev("10:30", "model_usage", role="implementer", wo="WO-A"),
        h3_end("10:30", "WO-B"), ev("10:40", "model_usage", role="implementer", wo="WO-B"),
    ])
    case("RW07 직렬 최대 1", peak[0] == 1, str(peak))

    # RW08 손상 행 · wo 없는 H3 · 잘못된 ts 는 건너뛴다(예외 없음)
    try:
        rows, _ = kpi.ready_wait_rows([
            "x", {"kind": "human_wait_end", "stage": "H3"}, {"kind": "human_wait_end", "stage": "H3", "wo": "W", "ts": "bad"},
            h3_end("10:00", "WO-A"),
        ])
        case("RW08 손상 무시", [x["WO"] for x in rows] == ["WO-A"], str(rows))
    except Exception as err:  # noqa: BLE001
        case("RW08 손상 무시", False, repr(err))

    settings = {"closed_tag": "{compact}-closed"}
    slices = {"S1": {"wo": "WO-LT03"}, "S2": {"wo": "WO-LT04"}, "S3": {}}
    assign = {"S1": {"status": "open"}, "S2": {"status": "open"}, "S3": {"status": "closed"}}
    tags = {"wolt03-closed", "s3-closed", "wolt04-base"}

    # RW09 open + 종료 태그 → 불일치 1건(S1). S2 는 태그 없음, S3 은 이미 closed
    drift = kpi.status_drift(assign, slices, tags, settings)
    case("RW09 불일치 S1 만", [d["슬라이스"] for d in drift] == ["S1"], str(drift))
    case("RW10 종료 태그 이름 표시", drift and drift[0].get("종료 태그") == "wolt03-closed", str(drift))

    # RW11 slices 에 wo 가 없으면 슬라이스 ID 로 태그 이름을 만든다
    drift = kpi.status_drift({"S3": {"status": "open"}}, {"S3": {}}, {"s3-closed"}, settings)
    case("RW11 wo 없으면 슬라이스 ID", [d["슬라이스"] for d in drift] == ["S3"], str(drift))

    # RW12 closed_tag 패턴 설정을 따른다
    drift = kpi.status_drift({"S1": {"status": "open"}}, {"S1": {"wo": "WO-X"}}, {"done-wox"},
                             {"closed_tag": "done-{compact}"})
    case("RW12 패턴 설정", len(drift) == 1, str(drift))

    # RW13 status 없는 배정은 open 으로 보지 않는다(판단 근거 없음)
    drift = kpi.status_drift({"S1": {}}, {"S1": {"wo": "WO-LT03"}}, {"wolt03-closed"}, settings)
    case("RW13 status 없음 제외", drift == [], str(drift))

    # RW14 보고서에 두 절이 나온다
    body = kpi.report_body([h3_end("10:00", "WO-A")], "T", ledger_present=False)
    case("RW14 보고서 절", "## 준비 대기 (H3 끝 → 구현 착수, 자동)" in body and "## 배정 status 불일치" in body, body[-600:])

    # --- Codex r1 차단 대응 ---
    # RW15 원장 행 순서가 뒤섞여도 시각 순 (마지막 H3 10:00, 가장 이른 착수 10:20, 최대 1)
    rows, peak = kpi.ready_wait_rows([
        h3_end("09:20", "WO-B"), h3_end("10:00", "WO-A"),
        ev("09:40", "model_usage", role="implementer", wo="WO-B"),
        ev("09:30", "model_usage", role="implementer", wo="WO-A"),
        h3_end("09:00", "WO-A"),
        ev("10:40", "gate_run", role="implementer", wo="WO-A"),
        ev("10:20", "model_usage", role="implementer", wo="WO-A"),
    ])
    r = {x["WO"]: x for x in rows}
    case("RW15 행 순서 무관", r.get("WO-A", {}).get("준비→착수(분)") == "20.0" and peak[0] == 1, f"{rows} {peak}")
    # RW16 여러 행 보존 · 준비 시각 순
    case("RW16 다중 행", [x["WO"] for x in rows] == ["WO-B", "WO-A"]
         and r.get("WO-B", {}).get("준비→착수(분)") == "20.0", str(rows))
    # RW17 날짜만 · 시간대 없는 시각은 버린다
    rows, _ = kpi.ready_wait_rows([
        {"kind": "human_wait_end", "stage": "H3", "wo": "WO-A", "ts": "2026-12-10T23:00:00Z"},
        {"kind": "model_usage", "role": "implementer", "wo": "WO-A", "ts": "2026-12-11"},
        {"kind": "model_usage", "role": "implementer", "wo": "WO-A", "ts": "2026-12-11T00:10:00"},
        {"kind": "model_usage", "role": "implementer", "wo": "WO-A", "ts": "2026-12-11T09:20:00+09:00"},
    ])
    case("RW17 엄격한 시각 · 시간대 환산", rows and rows[0]["준비→착수(분)"] == "80.0", str(rows))
    # RW18 잘못된 패턴 · 형식은 DriftConfigError (없음으로 숨기지 않음)
    bad = 0
    for args in (({"S1": {"status": "open"}}, {"S1": {}}, set(), {"closed_tag": "{wo.missing}-closed"}),
                 ({"S1": {"status": "open"}}, {"S1": {}}, set(), {"closed_tag": "{bogus}-closed"}),
                 ({"S1": {"status": "open"}}, ["S1"], set(), {}),
                 ({"S1": {"status": "open"}}, {}, set(), {"closed_tag": 3})):
        try:
            kpi.status_drift(*args)
        except kpi.DriftConfigError:
            bad += 1
        except Exception as err:  # noqa: BLE001
            case("RW18 예외 종류", False, repr(err))
    case("RW18 설정 오류 4종", bad == 4, f"{bad}/4")
    # RW19 다중 불일치 보존
    drift = kpi.status_drift({"A": {"status": "open"}, "B": {"status": "open"}}, {"A": {"wo": "W-1"}, "B": {"wo": "W-2"}},
                             {"w1-closed", "w2-closed"}, {})
    case("RW19 다중 불일치", [d["슬라이스"] for d in drift] == ["A", "B"], str(drift))
    # RW20 보고서 본문에 실제 행 내용(WO · 분)이 들어간다
    body = kpi.report_body([h3_end("10:00", "WO-Q"), ev("10:15", "model_usage", role="implementer", wo="WO-Q")],
                           "T", ledger_present=False)
    sec = body.split("## 준비 대기 (H3 끝 → 구현 착수, 자동)", 1)[-1].split("\n## ", 1)[0]
    case("RW20 보고서 행 내용", "WO-Q" in sec and "15.0" in sec and "동시 준비 최대: 1" in sec, sec)

    # --- Codex r2 대응 ---
    # RW21 같은 초: 원장에서 재승인보다 먼저 적힌 착수는 버리고, 재승인 뒤 착수를 쓴다
    rows, peak = kpi.ready_wait_rows([
        h3_end("09:00", "WO-A"),
        ev("10:00", "model_usage", role="implementer", wo="WO-A"),
        h3_end("10:00", "WO-A"),
        ev("10:20", "model_usage", role="implementer", wo="WO-A"),
    ])
    case("RW21 같은 초 재승인", rows and rows[0]["준비→착수(분)"] == "20.0" and peak[0] == 1, f"{rows} {peak}")
    # RW22 환산 넘침 행은 건너뛴다
    try:
        rows, _ = kpi.ready_wait_rows([{"kind": "human_wait_end", "stage": "H3", "wo": "WO-Z", "ts": "0001-01-01T00:00:00+01:00"},
                                       h3_end("10:00", "WO-A")])
        case("RW22 넘침 무시", [x["WO"] for x in rows] == ["WO-A"], str(rows))
    except Exception as err:  # noqa: BLE001
        case("RW22 넘침 무시", False, repr(err))
    # RW23 인덱스 패턴: 실제 WO 에 맞으면 동작, 안 맞으면 설정 오류(예외로 중단하지 않음)
    drift = kpi.status_drift({"S1": {"status": "open"}}, {"S1": {"wo": "WO-XXc"}}, {"core-v0.6"}, {"closed_tag": "{wo[5]}ore-v0.6"})
    case("RW23a 인덱스 패턴 동작", len(drift) == 1, str(drift))
    try:
        kpi.status_drift({"S1": {"status": "open"}}, {"S1": {"wo": "WO-X"}}, set(), {"closed_tag": "{wo[4]}-closed"})
        case("RW23b 인덱스 범위 밖", False, "예외 없음")
    except kpi.DriftConfigError:
        case("RW23b 인덱스 범위 밖", True)
    except Exception as err:  # noqa: BLE001
        case("RW23b 인덱스 범위 밖", False, repr(err))

    total = PASSES + len(FAILS)
    for f in FAILS:
        print("FAIL", f)
    print(f"{PASSES}/{total} 통과")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
