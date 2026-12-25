"""WO-H203 검토 계속 근거 사례 (astra 추가 C, 사용자 결정 2026-12-14T22:24Z).

계약 (harness/review_continue.py):
  python harness/review_continue.py --wo WO-NN --round N --findings <파일.json> [--budget B] [--json] [--record]
  findings 파일: 목록 또는 {"findings": [...]}. 지적마다
    id(비어 있지 않은 문자열, 중복 없음) · status(open | fixed | rejected).
    rejected 가 아니면 검토자가 남긴 근거 넷이 모두 있어야 한다:
      reach(external | internal | unreachable) + path(도달 경로, 비어 있지 않은 문자열) — 도달 경로
      prior_failure(bool) — 기존 실패(지금 이미 깨지는 동작 · 회귀인가)
      impact(security | loss | spec | format | other) — 영향
      residual(비어 있지 않은 문자열) — 남은 위험
    files(문자열 목록)는 선택 — 다음 회차 범위.
  판정:
    중대 = rejected 아닌 지적 중 (impact 가 security · loss · spec 이고 reach 가 unreachable 아님) 또는 prior_failure 참.
      열린 중대 지적이 남았거나 이번 회차에 중대 지적을 고쳤으면(그 변경을 확인해야 함) 계속.
    계속인데 round >= budget(기본 3) 이면 escalate(사람이 예산 연장 · 종료를 정함).
    그 밖(형식 · 기타만 남음, 도달 불가는 기록만)이면 stop — 형식 보강은 다음 회차 없이 이번 예산 안에서 반영.
  계속이면 next_scope = 중대 지적의 files(없으면 id) — 다음 회차는 변경분과 연결 경로만.
  종료 코드: stop 0 · continue 10 · escalate 11 · 입력 오류 2. 입력 오류는 지적 id 와 빠진 칸을 보인다.
  --record 이면 이벤트 review_continue {wo, round, decision, reason, serious, minor} 를 남긴다(없으면 남기지 않음).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_kpi_cases import PY, events, make_project  # noqa: E402


def f(fid: str, status: str = "open", impact: str = "format", reach: str = "internal", prior: object = False,
      files: list[str] | None = None, **over: object) -> dict:
    d: dict = {"id": fid, "status": status, "reach": reach, "path": "호출 경로", "prior_failure": prior,
               "impact": impact, "residual": "남은 위험 한 줄"}
    if files is not None:
        d["files"] = files
    d.update(over)
    return {k: v for k, v in d.items() if v is not None}


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail))

    base = Path(tempfile.mkdtemp(prefix="h203-"))
    try:
        p = make_project(base, "rc")
        fp = p / "reports" / "findings.json"

        def rc_(items: object, *a: str, rnd: str = "1") -> tuple[int, dict, str]:
            fp.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
            r = subprocess.run([PY, "harness/review_continue.py", "--wo", "WO-51", "--round", rnd, "--findings",
                                str(fp), "--json", *a], cwd=p, capture_output=True, text=True, encoding="utf-8",
                               errors="replace")
            try:
                doc = json.loads(r.stdout) if r.stdout.strip() else {}
            except Exception:
                doc = {}
            return r.returncode, doc, (r.stdout + r.stderr)[-400:]

        # 입력 오류
        r = subprocess.run([PY, "harness/review_continue.py", "--wo", "WO-51", "--round", "1", "--findings",
                            str(p / "nope.json")], cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace")
        case("V01 findings 파일 없음 → 종료 2", r.returncode == 2, r.stdout + r.stderr)
        rc, d, out = rc_([f("F-1", residual=None)])
        case("V02 열린 지적에 남은 위험 없음 → 종료 2, id 와 칸 이름", rc == 2 and "F-1" in out and "residual" in out, out)
        rc, d, out = rc_([f("F-1", impact="critical")])
        case("V03 impact 가 정한 값이 아님 → 종료 2", rc == 2 and "impact" in out, out)
        rc, d, out = rc_([f("F-1"), f("F-1")])
        case("V04 id 중복 → 종료 2", rc == 2 and "F-1" in out, out)
        rc, d, out = rc_([f("F-1")], rnd="0")
        case("V05 round 0 → 종료 2", rc == 2, out)
        rc, d, out = rc_([f("F-1")], "--budget", "0")
        case("V06 budget 0 → 종료 2", rc == 2, out)
        rc, d, out = rc_([f("F-1", prior="yes")])
        case("V07 prior_failure 가 bool 아님 → 종료 2", rc == 2 and "prior_failure" in out, out)
        rc, d, out = rc_([f("F-1", status="fixed", reach=None)])
        case("V08 고친 지적도 근거 넷이 있어야 함(reach 없음) → 종료 2", rc == 2 and "reach" in out, out)
        rc, d, out = rc_([f("F-1", path="  ")])
        case("V09 도달 경로 설명이 빈 문자열 → 종료 2", rc == 2 and "path" in out, out)
        rc, d, out = rc_({"other": []})
        case("V10 findings 목록이 없음 → 종료 2", rc == 2, out)

        # 판정
        rc, d, out = rc_([f("F-1", status="fixed"), f("F-2", status="fixed", impact="other")])
        case("D01 형식 · 기타를 모두 고침 → stop, 종료 0", rc == 0 and d.get("decision") == "stop", out)
        rc, d, out = rc_({"findings": [f("F-1"), f("F-2", impact="other")]})
        case("D02 형식 · 기타만 열림 → stop(이번 예산 안에서 반영), 이유에 형식", rc == 0 and d.get("decision") == "stop"
             and "형식" in str(d.get("reason")) and d.get("minor") == ["F-1", "F-2"], out)
        rc, d, out = rc_([f("F-1"), f("F-2", impact="security", reach="external", files=["src/auth.py"])])
        case("D03 열린 보안 · 외부 도달 → continue 종료 10, 다음 범위 = 그 파일", rc == 10 and d.get("decision") == "continue"
             and d.get("serious") == ["F-2"] and d.get("next_scope") == ["src/auth.py"], out)
        rc, d, out = rc_([f("F-3", impact="loss", reach="unreachable")])
        case("D04 손실이어도 도달 불가 → stop, 이유에 도달 불가 F-3", rc == 0 and "도달 불가" in str(d.get("reason"))
             and "F-3" in str(d.get("reason")), out)
        rc, d, out = rc_([f("F-4", status="fixed", impact="spec", files=["specs/a/spec.md", "src/a.py"])])
        case("D05 명세 지적을 이번에 고침 → continue(변경 확인), 범위 = 고친 파일", rc == 10
             and d.get("next_scope") == ["specs/a/spec.md", "src/a.py"], out)
        rc, d, out = rc_([f("F-5", impact="other", prior=True)])
        case("D06 기존 실패(회귀)는 영향과 상관없이 중대 → continue", rc == 10 and d.get("serious") == ["F-5"], out)
        rc, d, out = rc_([f("F-6", impact="security", reach="external")], "--budget", "2", rnd="2")
        case("D07 중대가 남았는데 round = budget → escalate 종료 11", rc == 11 and d.get("decision") == "escalate", out)
        rc, d, out = rc_([f("F-6", impact="security", reach="internal")], rnd="3")
        case("D08 기본 예산 3: 3 회차 중대 → escalate", rc == 11, out)
        rc, d, out = rc_([f("F-6", impact="security", reach="internal")], rnd="2")
        case("D09 기본 예산 3: 2 회차 중대 → continue", rc == 10, out)
        rc, d, out = rc_([{"id": "F-7", "status": "rejected"}, f("F-8")])
        case("D10 기각 지적은 근거 칸 없이도 됨 · 판정에서 뺌 → stop", rc == 0 and "F-7" not in d.get("minor", []), out)
        rc, d, out = rc_([f("F-9", impact="security", reach="external")])
        case("D11 중대 지적에 files 가 없으면 다음 범위 = id", rc == 10 and d.get("next_scope") == ["F-9"], out)
        case("D12 --json 머리 칸(decision · reason · serious · minor · next_scope · wo · round · budget)",
             {"decision", "reason", "serious", "minor", "next_scope", "wo", "round", "budget"} <= set(d), str(sorted(d)))
        rc, d, out = rc_([])
        case("D13 지적 0 → stop", rc == 0 and d.get("decision") == "stop", out)


        # r1 (AGY REVISE) 반영: F-01 ~ F-04 · 생존 변이 M1 ~ M9
        rc, d, out = rc_(None)
        case("V11 (F-01) findings 내용이 null → 종료 2 (지적 없음으로 읽지 않음)", rc == 2, out)
        rc, d, out = rc_([f("F-3", impact="loss", reach="unreachable"), f("F-4", impact="format", reach="unreachable")])
        case("D14 (F-02) 도달 불가 지적은 minor 에 넣지 않고 unreachable 에만", rc == 0 and d.get("minor") == []
             and d.get("unreachable") == ["F-3", "F-4"] and "형식" not in str(d.get("reason")), out)
        r = subprocess.run([PY, "harness/review_continue.py", "--wo", "  ", "--round", "1", "--findings", str(fp), "--record"],
                           cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace")
        case("V12 (F-04) --wo 가 빈 문자열 → 종료 2", r.returncode == 2, r.stdout + r.stderr)
        rc, d, out = rc_([f("F-10", impact="loss", reach="internal")])
        case("D15 (M1) 도달 가능한 손실 → continue", rc == 10 and d.get("serious") == ["F-10"], out)
        rc, d, out = rc_([f("F-6", impact="security", reach="internal")], rnd="4")
        case("D16 (M2) round > budget → escalate, next_scope 비움", rc == 11 and d.get("next_scope") == [], out)
        rc, d, out = rc_([f("F-1", impact="other", prior=1)])
        case("V13 (M3) prior_failure 가 정수 1 → 종료 2", rc == 2 and "prior_failure" in out, out)
        rc, d, out = rc_([f("F-1", status="closed")])
        case("V14 (M4) status 가 정한 값이 아님 → 종료 2", rc == 2 and "status" in out, out)
        rc, d, out = rc_([f("   ")])
        case("V15 (M5) id 가 공백 → 종료 2", rc == 2 and "id" in out, out)
        rc, d, out = rc_([f("F-1"), f(" F-1 ")])
        case("V16 (M5) 앞뒤 공백만 다른 id 중복 → 종료 2", rc == 2 and "중복" in out, out)
        for bad_files in (["  "], "src/a.py"):
            rc, d, out = rc_([{**f("F-1"), "files": bad_files}])
            case(f"V17 (M6) files {bad_files!r} → 종료 2", rc == 2 and "files" in out, out)
        rc, d, out = rc_([f("F-1", impact="security", files=["a.py"]), f("F-2", status="fixed", impact="loss", files=["a.py", "b.py"])])
        case("D17 (M7) 중대 둘 → serious 둘 · 범위 합집합(중복 없음)", rc == 10 and d.get("serious") == ["F-1", "F-2"]
             and d.get("next_scope") == ["a.py", "b.py"], out)
        rc, d, out = rc_([f("F-7", status="rejected", impact="security", reach="external")])
        case("D18 (M8) 근거가 채워진 기각 중대 지적도 판정에서 뺌 → stop", rc == 0 and d.get("serious") == [], out)
        fp.write_text(json.dumps([f("F-2", impact="security", reach="external")]), encoding="utf-8")
        r = subprocess.run([PY, "harness/review_continue.py", "--wo", "WO-51", "--round", "1", "--findings", str(fp)],
                           cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace")
        case("D19 (M9) --json 없는 출력에 판정 줄", r.returncode == 10 and "판정: continue" in r.stdout, r.stdout)

        # 기록
        n0 = len([e for e in events(p) if e.get("kind") == "review_continue"])
        rc, d, out = rc_([f("F-2", impact="security", reach="external")], "--record", rnd="1")
        evs = [e for e in events(p) if e.get("kind") == "review_continue"]
        last = evs[-1] if evs else {}
        case("E01 --record 이면 review_continue 이벤트 (wo · round · decision · serious)", n0 == 0 and len(evs) == 1
             and last.get("wo") == "WO-51" and last.get("round") == 1 and last.get("decision") == "continue"
             and last.get("serious") == ["F-2"] and bool(last.get("reason")) and last.get("minor") == [], str(last))
        case("E02 --record 없는 판정은 이벤트를 남기지 않음", n0 == 0, str(n0))

        # WO-H210: 진동 회귀(oscillation) 조기 제동 및 정상 수렴 시 조건부 연장(3 -> 5회)
        def rc_wo(wo: str, items: object, *a: str, rnd: str = "1") -> tuple[int, dict, str]:
            fp.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
            r_w = subprocess.run(
                [PY, "harness/review_continue.py", "--wo", wo, "--round", rnd, "--findings", str(fp), "--json", *a],
                cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            try:
                doc_w = json.loads(r_w.stdout) if r_w.stdout.strip() else {}
            except Exception:
                doc_w = {}
            return r_w.returncode, doc_w, (r_w.stdout + r_w.stderr)[-400:]

        # C01: 회귀 없이 중대 지적 수가 감소(3 -> 2 -> 1 -> fixed)하면 budget=3 에서 max_budget=5 까지 자동 연장되고 5회차에서는 escalate
        # + F04: open_serious_count 가 없는 구형(pre-H210) 이벤트(fixed 2건만 serious 에 기록된 상태)에서는 0->1 증가를 감소로 오판해 연장하지 않고 escalate
        rc_wo("WO-C1", [f("F1", impact="spec"), f("F2", impact="spec"), f("F3", impact="loss")], "--record", rnd="1")
        rc_wo("WO-C1", [f("R2-1", impact="spec"), f("R2-2", impact="spec")], "--record", rnd="2")
        rc_c1_r3, d_c1_r3, out_c1_r3 = rc_wo("WO-C1", [f("R3-1", impact="spec")], "--record", rnd="3")
        rc_c1_r4, d_c1_r4, out_c1_r4 = rc_wo("WO-C1", [f("R3-1", status="fixed", impact="spec")], "--record", rnd="4")
        rc_c1_r5, d_c1_r5, out_c1_r5 = rc_wo("WO-C1", [f("R5-1", impact="spec")], "--record", rnd="5")
        ev_file = p / "reports" / "events.jsonl"
        with ev_file.open("a", encoding="utf-8") as efh:
            efh.write(json.dumps({
                "kind": "review_continue", "wo": "WO-OLD", "round": 2, "decision": "continue",
                "reason": "이번 회차에 고친 중대 지적 A, B(변경 확인 필요)", "serious": ["A", "B"], "minor": [],
            }, ensure_ascii=False) + "\n")
        rc_c1_old, d_c1_old, _ = rc_wo("WO-OLD", [f("NEW-OPEN", impact="spec")], rnd="3")
        case(
            "C01 (WO-H210 · F04) 회귀 0·중대 감소 수렴 시 3·4회차 조건부 연장, 5회차 및 open_serious_count 없는 구형 이벤트는 escalate",
            rc_c1_r3 == 10 and d_c1_r3.get("extended") is True
            and rc_c1_r4 == 10 and d_c1_r4.get("extended") is True
            and rc_c1_r5 == 11 and d_c1_r5.get("decision") == "escalate"
            and rc_c1_old == 11 and not d_c1_old.get("extended"),
            f"r3=({rc_c1_r3},{d_c1_r3}) r4=({rc_c1_r4},{d_c1_r4}) r5=({rc_c1_r5},{out_c1_r5}) old=({rc_c1_old},{d_c1_old})",
        )

        # C02: 1차 회귀(regression=True) 발생 시 SOT 재설계 경고가 붙고, 경미(format) 회귀가 섞여 있어도(F02) 3회차 자동 연장 거부(escalate)
        # + R2-F03: 직전 a.py 중대 회귀 뒤 예산 미만(2회차)에 a.py 경미(format) 회귀 + b.py 일반 중대 지적이 있으면 중대 회귀 반복이 아니므로 continue(10, oscillating=false)
        rc_wo("WO-C2", [f("F1", impact="spec", files=["harness/run_gates.py"]), f("F2", impact="spec", files=["harness/a.py"])], "--record", rnd="1")
        rc_c2_r2, d_c2_r2, _ = rc_wo("WO-C2", [f("R2-1", impact="spec", files=["harness/run_gates.py"], regression=True)], "--record", rnd="2")
        rc_wo("WO-C2B", [f("F1", impact="spec"), f("F2", impact="spec")], "--record", rnd="2")
        rc_c2_r3, d_c2_r3, _ = rc_wo("WO-C2B", [f("R3-1", impact="spec"), f("R3-fmt-reg", impact="format", regression=True)], "--record", rnd="3")
        rc_wo("WO-C2M", [f("M1", impact="spec", files=["a.py"], regression=True)], "--record", rnd="1")
        rc_c2_m2, d_c2_m2, _ = rc_wo(
            "WO-C2M",
            [f("M2-fmt", impact="format", files=["a.py"], regression=True), f("M2-spec", impact="spec", files=["b.py"])],
            "--record", rnd="2",
        )
        case(
            "C02 (WO-H210 · F02·R2-F03) 회귀 경고·3회차 연장 불허 및 경미 회귀 단독 반복 시 예산 내 진동 오판 방지(continue)",
            rc_c2_r2 == 10 and d_c2_r2.get("sot_redesign_warning") is True
            and rc_c2_r3 == 11 and d_c2_r3.get("decision") == "escalate" and not d_c2_r3.get("extended")
            and d_c2_r3.get("sot_redesign_warning") is True
            and rc_c2_m2 == 10 and d_c2_m2.get("oscillating") is False,
            f"r2=({rc_c2_r2},{d_c2_r2}) r3=({rc_c2_r3},{d_c2_r3}) m2=({rc_c2_m2},{d_c2_m2})",
        )

        # C03: 같은 파일 또는 파일 미지정 혼합(F03) 2회 연속 regression=True(진동 회귀)면 예산 미만이어도 즉시 escalate, rejected 포함(F07) 잘못된 인자 타입은 종료 2
        rc_wo("WO-C3", [f("R1-reg", impact="spec", files=["harness/run_gates.py"], regression=True)], "--budget", "4", "--record", rnd="1")
        rc_c3_osc, d_c3_osc, _ = rc_wo("WO-C3", [f("R2-reg", impact="spec", files=["harness/run_gates.py"], regression=True)], "--budget", "4", "--record", rnd="2")
        rc_wo("WO-C3M", [f("M1", impact="spec", files=["a.py"], regression=True), f("M2", impact="spec", regression=True)], "--budget", "4", "--record", rnd="1")
        rc_c3_mix, d_c3_mix, _ = rc_wo("WO-C3M", [f("M3", impact="spec", files=["b.py"], regression=True)], "--budget", "4", "--record", rnd="2")
        rc_c3_bad, _, out_c3_bad = rc_wo("WO-C3", [f("B1", impact="spec", regression="yes")], rnd="1")
        rc_c3_rej_bad, _, out_c3_rej = rc_wo("WO-C3", [{"id": "D", "status": "rejected", "regression": "yes"}], rnd="1")
        rc_c3_bad_max, _, _ = rc_wo("WO-C3", [f("B2", impact="spec")], "--budget", "4", "--max-budget", "2", rnd="1")
        case(
            "C03 (WO-H210 · F03·F07) 동일 파일·파일 미지정 혼합 2회 연속 회귀(진동) 즉시 escalate 및 rejected 포함 잘못된 타입 종료 2",
            rc_c3_osc == 11 and d_c3_osc.get("oscillating") is True
            and rc_c3_mix == 11 and d_c3_mix.get("oscillating") is True
            and rc_c3_bad == 2 and "regression" in out_c3_bad
            and rc_c3_rej_bad == 2 and "regression" in out_c3_rej
            and rc_c3_bad_max == 2,
            f"osc=({rc_c3_osc},{d_c3_osc}) mix=({rc_c3_mix},{d_c3_mix}) bad={rc_c3_bad} rej={rc_c3_rej_bad} bad_max={rc_c3_bad_max}",
        )
    finally:
        shutil.rmtree(base, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    for name, good, detail in results:
        print(("PASS " if good else "FAIL ") + name + ("" if good else f"  :: {detail}"))
    print(f"{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
