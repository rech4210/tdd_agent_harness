"""하네스 자기 검사: 상태 판정기 · 위임/종료 강제 · 자동 승인 기록 (WO-H45, 계획 문서 §3.1 · §3.3 · §3.4).

배경: 상태 기계(docs/cloud-sdd-workflow.md §2)는 문서로만 있었고, 리드가 기억으로 단계를 판단했다. 진실 공급원을
대화가 아니라 git 태그 · reports/events.jsonl · 설정으로 옮기고, 필수 증거가 없는 전이(위임 · 종료)를 막는다.
안내(읽기만)와 강제(--check, 종료 코드)는 분리한다.

계약
S 안내: `python harness/step.py --slice <ID> --json` → 종료 0, stdout 한 개의 JSON 객체
  {"slice", "stage", "next", "blockers": [...], "evidence": {...}}. --json 없으면 사람용 줄(첫 줄 "상태: <stage>",
  "다음: ..." 줄 포함). 슬라이스가 config/slices.toml 에 없으면 종료 2.
  stage 결정 (위에서부터 첫 일치):
    "closed" 종료 태그 있음 → 다음 없음
    "S10"    마지막 판정 실행 통과 (판정 실행 = role implementer, purpose verdict 또는 purpose 없고 only 빈 gate_run)
    "S8"     마지막 판정 실행 실패
    "S7"     기준 태그 있음, 판정 실행 없음
    "S6"     기준 태그 없음, review_run 있음 (H3 · 잠금 · 기준 태그 대기)
    "S1-S5"  그 밖
  태그 이름: gates.toml [harness] base_tag (기본 "{compact}-base") · closed_tag (기본 "{compact}-closed"),
  {compact} = WO 를 소문자로 하고 '-' 를 뺀 것. 같은 입력이면 출력이 같다(대화 · 환경 기억 없음).
D 위임 강제: `--check delegate` → 막힘이 없으면 종료 0, 있으면 종료 1. 막힘은 코드로 시작하는 문자열(JSON blockers ·
  사람용 출력 모두).
    D2 작업 전 분류 없음: 그 WO 의 wo_class 중 basis prospective · confirmed_by 비지 않음이 없음
    D3 S5 검토 기록 없음: review_run 이 없거나 contract_defects 가 없는(None) 기록만 있음
    D4 H3 증거 없음: human_wait_end stage H3 가 없음. 과거 원장의 auto_approval 이벤트는 증거가 아니다(자동 승인 제거, WO-H190)
    D5 잠금 없음: 그 WO 의 마지막 review_run 이후 시각의 test_lock 이벤트가 없음
    D6 기준 태그 없음 또는 기준 태그 커밋에 config/test_lock.json 이 없음
C 종료 강제: `--check close` → 같은 규칙(종료 0/1, 코드).
    C1 마지막 판정 실행이 통과가 아니거나 target_sha 가 없거나 HEAD 의 조상(같음 포함)이 아님
    C2 그 실행의 failed_cases > 0
    C3 그 실행의 g0_violations > 0 또는 review_required 비지 않음
    C4 H3 증거 없음 (D4 와 같은 규칙)
    C5 지표 누락: prospective 분류 · role implementer 의 model_usage · review_run 중 하나라도 없음
    C6 target_sha..HEAD 변경 경로가 reports/** · docs/HANDOFF.md 밖에 있음, 또는 종료 태그가 이미 있음
    C7 분류 위험도가 medium · high 인데 마지막 판정 실행 이후 review_run 이 없거나, 그 마지막 것의 contract_defects > 0
E 자동 승인 제거: `mark.py auto-approve` 는 더 이상 없다(종료 2, 기록 없음).

사용: python harness/selftest/check_step_cases.py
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

SLICES = '[slice.WO-51]\ntitle = "t"\nfiles = ["src/a.py"]\n'
T0, T1, T2, T3, T4, T5 = (f"2026-10-19T0{i}:00:00Z" for i in range(6))


def git(p: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=p, capture_output=True, text=True, check=True).stdout.strip()


def commit(p: Path, rel: str, text: str, msg: str) -> str:
    f = p / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    git(p, "add", "-A")
    git(p, "commit", "-qm", msg)
    return git(p, "rev-parse", "HEAD")


def put(p: Path, evs: list[dict]) -> None:
    lines = [json.dumps({"head": "x", "branch": "main", **e}, ensure_ascii=False) for e in evs]
    (p / "reports" / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    # WO-H104: 종료 판정은 판정 실행 산출물(reports/runs/*.json, 추적 안 됨)을 확인한다. 이 파일의 사례는
    # 이벤트 규칙을 보므로, 판정 실행 이벤트마다 그와 맞는 산출물을 함께 둔다 (위조 사례는 check_h104_*)
    for e in evs:
        rel = e.get("run_file")
        if e.get("kind") != "gate_run" or not isinstance(rel, str) or not rel.startswith("reports/runs/"):
            continue
        scope = {"only": e["only"]} if e.get("only") else {"slice": e.get("slice")}
        doc = {"wo": e.get("wo"), "slice": e.get("slice"), "role": e.get("role"), "passed": e.get("passed"),
               "evidence": {"schema": 1, "target_sha": e.get("target_sha"), "dirty": False, "scope": scope,
                            "exit_code": 0 if e.get("passed") is True else 1}}
        f = p / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8", newline="\n")


def step(p: Path, *a: str) -> tuple[int, dict, str]:
    r = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--json", *a], cwd=p, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    return r.returncode, doc, (r.stdout + r.stderr)[-300:]


def codes(doc: dict) -> set[str]:
    return {str(b)[:2] for b in doc.get("blockers", [])}


def cls(risk: str = "low", basis: str = "prospective", by: str = "user") -> dict:
    return {"ts": T0, "kind": "wo_class", "wo": "WO-51", "tier": "T2", "risk": risk, "reason": "r", "basis": basis,
            "confirmed_by": by}


def review(t: str, defects: int | None = 0) -> dict:
    return {"ts": t, "kind": "review_run", "wo": "WO-51", "reviewer": "codex", "round": 1, "contract_defects": defects}


def auto(**over: object) -> dict:
    """과거 원장의 auto_approval 이벤트(제거된 기능의 흔적)."""
    e = {"ts": T2, "kind": "auto_approval", "wo": "WO-51", "policy": "D-28", "gt": "pass", "lazy_caught": 10,
         "lazy_total": 10, "residual_defects": 0, "base_types": ["unbounded", "reject-preserve"], "by": "lead"}
    e.update(over)
    return e


H3 = {"ts": T2, "kind": "human_wait_end", "wo": "WO-51", "stage": "H3", "decisions": 1}
LOCK = {"ts": T2, "kind": "test_lock", "files": 3}
USAGE = {"ts": T3, "kind": "model_usage", "wo": "WO-51", "role": "implementer", "agent": "agy", "run_id": "r1"}


def verdict(t: str, sha: str, passed: bool = True, **over: object) -> dict:
    e = {"ts": t, "kind": "gate_run", "wo": "WO-51", "slice": "WO-51", "role": "implementer", "cause": "implementer",
         "only": [], "purpose": "verdict", "passed": passed, "failed_cases": 0, "g0_violations": 0,
         "review_required": [], "target_sha": sha, "run_file": f"reports/runs/{t.replace(':', '')}.json"}
    e.update(over)
    return e


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail))

    base = Path(tempfile.mkdtemp(prefix="step-"))
    try:
        p = make_project(base, "flow")
        commit(p, ".gitignore", "reports/runs/\n", "ignore run artifacts")  # 소비 프로젝트처럼 (WO-H104)
        (p / "config" / "slices.toml").write_text(SLICES, encoding="utf-8", newline="\n")
        commit(p, "config/slices.toml", SLICES, "slices")
        # S1-S5 → S6
        put(p, [cls()])
        rc, d, out = step(p)
        case("S01 증거 없음 → stage S1-S5, 종료 0, next 비지 않음", rc == 0 and d.get("stage") == "S1-S5" and bool(d.get("next")), out)
        put(p, [cls(), review(T1)])
        rc, d, out = step(p)
        case("S02 review_run 있음 · 기준 태그 없음 → S6", d.get("stage") == "S6", out)
        # D: 위임 강제
        rc, d, out = step(p, "--check", "delegate")
        case("D01 S6 에서 위임 검사 → 종료 1, 막힘 D4 · D5 · D6", rc == 1 and {"D4", "D5", "D6"} <= codes(d), f"{rc} {codes(d)}")
        put(p, [review(T1)])
        rc, d, out = step(p, "--check", "delegate")
        case("D02 분류 없음 → D2", rc == 1 and "D2" in codes(d), f"{codes(d)}")
        put(p, [cls(basis="retrospective"), review(T1)])
        rc, d, _ = step(p, "--check", "delegate")
        case("D03 소급 분류만 → D2 (작업 전 배정이 아님)", "D2" in codes(d), f"{codes(d)}")
        put(p, [cls(), review(T1, defects=None)])
        rc, d, _ = step(p, "--check", "delegate")
        case("D04 결함 수 없는 review_run 만 → D3 (S5 누락)", "D3" in codes(d), f"{codes(d)}")
        lock_sha = commit(p, "config/test_lock.json", "{}", "lock")
        git(p, "tag", "-a", "wo51-base", "-m", "base", lock_sha)
        put(p, [cls(), review(T1), H3, LOCK])
        rc, d, out = step(p, "--check", "delegate")
        case("D05 분류 · S5 · H3 · 잠금(검토 뒤) · 기준 태그(잠금 파일 포함) → 종료 0, 막힘 없음", rc == 0 and not d.get("blockers"), out)
        put(p, [cls(), {**LOCK, "ts": T0}, review(T1), H3])
        rc, d, _ = step(p, "--check", "delegate")
        case("D06 잠금이 마지막 검토보다 앞 → D5 (검토 반영 뒤 재잠금 없음)", rc == 1 and "D5" in codes(d), f"{codes(d)}")
        put(p, [cls(), review(T1), auto(), LOCK])
        rc, d, _ = step(p, "--check", "delegate")
        case("D07 과거 auto_approval(조건 전부 참이던 것) 은 H3 증거가 아님 → D4", rc == 1 and "D4" in codes(d), f"{rc} {codes(d)}")
        q = make_project(base, "nolock")
        commit(q, "config/slices.toml", SLICES, "slices")
        git(q, "tag", "-a", "wo51-base", "-m", "base")
        put(q, [cls(), review(T1), H3, LOCK])
        rc, d, _ = step(q, "--check", "delegate")
        case("D10 기준 태그 커밋에 config/test_lock.json 없음 → D6", rc == 1 and "D6" in codes(d), f"{codes(d)}")

        # S7 → S8 → S10 + C: 종료 강제
        put(p, [cls(), review(T1), H3, LOCK])
        case("S03 기준 태그 있음 · 판정 없음 → S7", step(p)[1].get("stage") == "S7", "")
        impl = commit(p, "src/a.py", "x = 1\n", "impl")
        put(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, passed=False), verdict(T4, impl, passed=True, only=["G1"], purpose="self_check", run_file="reports/runs/self-check.json")])
        case("S04 마지막 판정 실패 (뒤의 자체 점검 통과는 무시) → S8", step(p)[1].get("stage") == "S8", "")
        good = [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl)]
        put(p, good)
        rc, d, out = step(p)
        case("S05 마지막 판정 통과 → S10", d.get("stage") == "S10", out)
        commit(p, "reports/WO-51-closure.md", "closure\n", "closure")
        commit(p, "docs/HANDOFF.md", "state\n", "handoff")
        rc, d, out = step(p, "--check", "close")
        case("C01 판정 통과 · 판정 뒤 reports · HANDOFF 만 · 증거 완비 (low) → 종료 0", rc == 0 and not d.get("blockers"), out)
        r1, d1, _ = step(p)
        r2, d2, _ = step(p)
        case("S06 같은 입력 두 번 → 같은 JSON (리드 · 세션 무관 복원)", d1 == d2 and bool(d1), "")
        put(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, "0" * 40)])
        case("C02 target_sha 가 HEAD 조상이 아님 (다른 커밋 결과 재사용) → C1", "C1" in codes(step(p, "--check", "close")[1]), "")
        put(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, failed_cases=2)])
        case("C03 failed_cases 2 → C2", "C2" in codes(step(p, "--check", "close")[1]), "")
        put(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, review_required=["src/a.py"])])
        case("C04 review_required 남음 → C3", "C3" in codes(step(p, "--check", "close")[1]), "")
        put(p, [cls(), review(T1), LOCK, USAGE, verdict(T4, impl)])
        case("C05 H3 증거 없음 → C4", "C4" in codes(step(p, "--check", "close")[1]), "")
        put(p, [cls(), review(T1), H3, LOCK, verdict(T4, impl)])
        rc_c06, d_c06, _ = step(p, "--check", "close")
        c06_notes = " ".join(str(n) for n in (d_c06.get("notes") or []))
        case("C06 구현 사용량 기록 없음 → 차단 아님(종료 0), notes 경고(미수집)",
             rc_c06 == 0 and "C5" not in codes(d_c06) and "model_usage" in c06_notes and "미수집" in c06_notes,
             f"rc={rc_c06} codes={codes(d_c06)} notes={c06_notes!r}")
        put(p, [cls(risk="medium"), review(T1), H3, LOCK, USAGE, verdict(T4, impl)])
        rc, d, _ = step(p, "--check", "close")
        case("C07 medium 인데 판정 뒤 검토(S9) 없음 → C7", rc == 1 and "C7" in codes(d), f"{codes(d)}")
        put(p, [cls(risk="medium"), review(T1), H3, LOCK, USAGE, verdict(T4, impl), review(T5, defects=1)])
        case("C08 medium · 판정 뒤 검토 결함 1 → C7", "C7" in codes(step(p, "--check", "close")[1]), "")
        put(p, [cls(risk="medium"), review(T1), H3, LOCK, USAGE, verdict(T4, impl), review(T5, defects=0)])
        case("C09 medium · 판정 뒤 검토 결함 0 → 종료 0", step(p, "--check", "close")[0] == 0, "")
        put(p, good)
        commit(p, "src/a.py", "x = 2\n", "change after verdict")
        rc, d, _ = step(p, "--check", "close")
        case("C10 판정 뒤 src 변경 → C6", rc == 1 and "C6" in codes(d), f"{codes(d)}")
        # C12 (리드 보정): 판정 뒤 소스를 reports/ 로 이름만 바꿔 옮겨도 C6 (이름 바꾸기 감지로 삭제가 숨으면 안 됨)
        r_ = make_project(base, "rename")
        commit(r_, "config/slices.toml", SLICES, "slices")
        impl_r = commit(r_, "src/a.py", "x = 1\n" * 30, "impl")
        (r_ / "reports").mkdir(exist_ok=True)
        git(r_, "mv", "src/a.py", "reports/a.py")
        git(r_, "commit", "-qm", "move")
        put(r_, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl_r)])
        rc, d, _ = step(r_, "--check", "close")
        case("C12 판정 뒤 src 파일을 reports/ 로 이름 바꿔 이동 → C6", rc == 1 and "C6" in codes(d), f"{rc} {codes(d)}")
        put(r_, [cls(), review(T1), H3, {**LOCK, "ts": "bad"}, review(T1)])
        rc, d, out = step(r_, "--check", "delegate")
        case("C13 (리드 보정) 시각이 깨진 이벤트가 있어도 오류 없이 막힘 판정 (D5)", rc == 1 and "D5" in codes(d), out)
        # H193: 막힘 메시지가 항목별 정확한 명령을 준다
        def msg(doc: dict, code: str) -> str:
            return " ".join(str(b) for b in doc.get("blockers", []) if str(b).startswith(code))

        q2 = make_project(base, "h193")
        commit(q2, "config/slices.toml", SLICES, "slices")
        put(q2, [])
        rc, d, _ = step(q2, "--check", "delegate")
        m2 = msg(d, "D2")
        case("H193-01 D2 메시지: --by lead 명령 · --wo WO-51 · slices.toml 의 risk 인용 안내",
             "--by lead" in m2 and "--wo WO-51" in m2 and "--basis prospective" in m2 and "config/slices.toml" in m2, m2)
        case("H193-02 D3 메시지: mark.py review 전체 명령", "python harness/mark.py review <검토자> --wo WO-51 --round <N> --defects <K> --new-defects <M>" in msg(d, "D3"), msg(d, "D3"))
        case("H193-03 D5 메시지: --write-lock 명령 · 검토 뒤 순서", "python harness/check_protected_paths.py --write-lock" in msg(d, "D5"), msg(d, "D5"))
        case("H193-04 D6 메시지: git tag -a wo51-base 명령", "git tag -a wo51-base" in msg(d, "D6"), msg(d, "D6"))
        put(p, [review(T1), H3, LOCK, USAGE, verdict(T4, impl)])
        c5 = msg(step(p, "--check", "close")[1], "C5")
        case("H193-05 C5 분류 누락: 분류 명령(--by lead)만 안내", "--by lead" in c5 and "model_usage" not in c5 and "collect_usage" not in c5, c5)
        put(p, [cls(), review(T1), H3, LOCK, verdict(T4, impl)])
        rc_h193_06, d_h193_06, _ = step(p, "--check", "close")
        c5_notes = " ".join(str(n) for n in (d_h193_06.get("notes") or []))
        case("H193-06 C5 사용량 누락: 차단 아님 · notes 에 model_usage + collect_usage.py 명령",
             "C5" not in codes(d_h193_06) and "model_usage" in c5_notes
             and "adapters/tools/collect_usage.py --wo WO-51 --role implementer --delegation-job" in c5_notes
             and "--by lead" not in c5_notes, f"rc={rc_h193_06} codes={codes(d_h193_06)} notes={c5_notes!r}")
        put(p, [cls(), H3, LOCK, USAGE, verdict(T4, impl)])
        c5 = msg(step(p, "--check", "close")[1], "C5")
        case("H193-07 C5 검토 누락: review_run + mark.py review 명령", "review_run" in c5 and "mark.py review <검토자> --wo WO-51 --round <N>" in c5 and "collect_usage" not in c5, c5)
        put(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, "0" * 40)])
        d = step(p, "--check", "close")[1]
        case("H193-08 C1 메시지: run_gates.py 재실행 명령", "run_gates.py --role implementer --base wo51-base --slice WO-51 --wo WO-51" in msg(d, "C1"), msg(d, "C1"))
        put(p, good)
        commit(p, "src/a.py", "x = 3\n", "after verdict 2")
        d = step(p, "--check", "close")[1]
        case("H193-09 C6 메시지: run_gates.py 재실행 명령", "run_gates.py --role implementer --base wo51-base --slice WO-51 --wo WO-51" in msg(d, "C6"), msg(d, "C6"))
        r = subprocess.run([PY, "harness/mark.py", "classify", "근거", "--wo", "WO-51", "--tier", "T2", "--risk", "low", "--basis", "prospective", "--by", "user"], cwd=p, capture_output=True, text=True, encoding="utf-8")
        q3 = make_project(base, "h193risk")
        commit(q3, "config/slices.toml", SLICES + 'risk = ["medium"]\n', "slices")
        put(q3, [])
        rc, d, out = step(q3, "--check", "delegate")
        case("H193-15 slices.toml 의 risk 가 문자열이 아니어도 예외 없이 D2 차단 (종료 1)", rc == 1 and "D2" in codes(d) and "Traceback" not in out, out)
        q4 = make_project(base, "h193risk2")
        commit(q4, "config/slices.toml", SLICES + 'risk = "high"\n', "slices")
        put(q4, [])
        case("H193-16 등록 risk 가 있으면 D2 명령이 --risk high 로 인용", "--risk high" in msg(step(q4, "--check", "delegate")[1], "D2"), "")
        case("H193-11 --by user 분류도 계속 유효 (종료 0)", r.returncode == 0, r.stdout + r.stderr)
        # R: Codex 레드팀 지적 (리드 재현 뒤 수용)
        put(p, [cls(), review(T1), H3, {**LOCK, "wo": "WO-OTHER"}])
        rc, d, _ = step(p, "--check", "delegate")
        case("R01 다른 WO 의 test_lock 은 잠금 증거가 아님 → D5 (wo 없는 옛 기록은 저장소 전체 잠금으로 인정)",
             rc == 1 and "D5" in codes(d), f"{rc} {codes(d)}")
        put(p, [cls(), review(T1), H3, {**LOCK, "ts": T1}])
        rc, d, _ = step(p, "--check", "delegate")
        case("R02 검토와 같은 초의 잠금이라도 파일 순서상 뒤면 잠금 인정 (오탐 제거)", rc == 0, f"{rc} {codes(d)}")
        put(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, wo="WO-OTHER")])
        rc1 = step(p, "--check", "close")[1]
        put(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, slice="OTHER")])
        rc2 = step(p, "--check", "close")[1]
        case("R03 wo 가 다르거나 slice 가 다른 판정 실행은 대상 판정이 아님 → C1 (둘 다)",
             "C1" in codes(rc1) and "C1" in codes(rc2), f"{codes(rc1)} {codes(rc2)}")
        (p / "reports" / "events.jsonl").write_text("{broken\n", encoding="utf-8")
        r = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--check", "close", "--json"], cwd=p,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        case("R05 events.jsonl 손상 → 종료 2 · 'Traceback' 없음 · 손상 안내 (판정하지 않음)",
             r.returncode == 2 and "Traceback" not in r.stderr and "events.jsonl" in (r.stdout + r.stderr), f"{r.returncode} {r.stderr[-120:]}")
        put(p, good)
        git(p, "tag", "-a", "wo51-closed", "-m", "closed")
        rc, d, _ = step(p)
        case("S07 종료 태그 있음 → closed", d.get("stage") == "closed", "")
        rc, d, _ = step(p, "--check", "close")
        case("C11 종료 태그가 이미 있음 → C6 (태그 이동 금지)", "C6" in codes(d), f"{codes(d)}")
        r = subprocess.run([PY, "harness/step.py", "--slice", "WO-99", "--json"], cwd=p, capture_output=True, text=True)
        case("S08 slices.toml 에 없는 슬라이스 → 종료 2", r.returncode == 2, str(r.returncode))
        r = subprocess.run([PY, "harness/step.py", "--slice", "WO-51"], cwd=p, capture_output=True, text=True, encoding="utf-8")
        case("S09 --json 없음 → 첫 줄 '상태: closed'", r.returncode == 0 and r.stdout.splitlines()[:1] == ["상태: closed"], r.stdout[:80])

        # E: 자동 승인 제거
        e = make_project(base, "auto")
        r = subprocess.run([PY, "harness/mark.py", "auto-approve", "D-28", "--wo", "WO-51", "--by", "lead"], cwd=e,
                           capture_output=True, text=True, encoding="utf-8")
        case("E01 mark.py auto-approve → 종료 2 · auto_approval 기록 없음",
             r.returncode == 2 and not [x for x in events(e) if x.get("kind") == "auto_approval"], f"{r.returncode} {r.stderr[-100:]}")
        # C: 종료 기록 초안 `--closure-draft` (WO-H61 에서 합침, WO-H190): 정상 1 · 거부 1
        d = make_project(base, "closure")
        (d / "templates").mkdir(exist_ok=True)
        shutil.copy(Path(__file__).resolve().parents[2] / "templates" / "slice-closure.md", d / "templates" / "slice-closure.md")
        (d / ".gitignore").write_text("__pycache__/\n*.pyc\n", encoding="utf-8")
        commit(d, "config/slices.toml", SLICES, "slices")
        git(d, "tag", "-a", "wo51-base", "-m", "base")
        impl_sha = commit(d, "src/a.py", "x = 1\n", "impl")
        put(d, [cls(), {"ts": T2, "kind": "gate_run", "wo": "WO-51", "slice": "WO-51", "role": "implementer",
                        "cause": "implementer", "only": [], "purpose": "verdict", "passed": True, "failed_cases": 0,
                        "g0_violations": 0, "review_required": [], "target_sha": impl_sha}])
        git(d, "add", "-A")
        git(d, "commit", "-qm", "events")
        snap0 = (git(d, "status", "--porcelain"), (d / "reports" / "events.jsonl").read_bytes(), git(d, "tag", "-l"))
        r = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--closure-draft"], cwd=d, capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        snap1 = (git(d, "status", "--porcelain"), (d / "reports" / "events.jsonl").read_bytes(), git(d, "tag", "-l"))
        case("CD01 --closure-draft: 종료 0 · '미판정 초안' · 제목 채움 · 통과 판정의 target_sha · 체크포인트 태그 · 파일 · 이벤트 · 태그 그대로",
             r.returncode == 0 and "미판정 초안" in r.stdout and "# WO-51 슬라이스 종료 기록 (t)" in r.stdout
             and impl_sha[:7] in r.stdout and "wo51-closed" in r.stdout and snap0 == snap1, (r.stdout + r.stderr)[-200:])
        for label, evs_ in (("실패 판정", [cls(), {"ts": T2, "kind": "gate_run", "wo": "WO-51", "slice": "WO-51", "role": "implementer",
                                                  "cause": "implementer", "only": [], "purpose": "verdict", "passed": False, "failed_cases": 0,
                                                  "g0_violations": 0, "review_required": [], "target_sha": impl_sha}]),
                            ("판정 없음", [cls()])):
            put(d, evs_)
            rr = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--closure-draft"], cwd=d, capture_output=True, text=True, encoding="utf-8", errors="replace")
            case(f"CD03 --closure-draft: {label} → 'SLICE PASS' 없음", rr.returncode == 0 and "SLICE PASS" not in rr.stdout, rr.stdout[-120:])
        r1 = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--closure-draft", "--json"], cwd=d, capture_output=True, text=True)
        r3 = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--closure-draft", "--check", "close"], cwd=d, capture_output=True, text=True)
        (d / "templates" / "slice-closure.md").unlink()
        r2 = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--closure-draft"], cwd=d, capture_output=True, text=True)
        case("CD02 --closure-draft 거부: --json 과 함께 · --check close 와 함께 · 템플릿 없음 → 종료 2 · 초안 없음",
             r1.returncode == 2 and r3.returncode == 2 and "슬라이스 종료 기록" not in r3.stdout
             and r2.returncode == 2 and "슬라이스 종료 기록" not in r2.stdout, f"{r1.returncode} {r3.returncode} {r2.returncode}")

        # HW-44: preview 상태 (4가지 PR #2 사례 + g6_running.json 생존/종료 PID + close 차단 유지)
        pv = make_project(base, "hw44")
        commit(pv, ".gitignore", "reports/runs/\nreports/events.jsonl\n__pycache__/\n", "ignore")
        pv_gates = (
            '[harness]\nadapter = "python"\n\n'
            '[[gate]]\nid = "G1"\nname = "G1"\ncmd = ["true"]\n\n'
            '[[gate]]\nid = "G2"\nname = "G2"\ncmd = ["true"]\n\n'
            '[[gate]]\nid = "G6"\nname = "G6"\nkind = "mutation"\nrun = ["true"]\n'
        )
        commit(pv, "config/gates.toml", pv_gates, "gates")
        commit(pv, "config/slices.toml", SLICES, "slices")
        commit(pv, "config/assignments.toml",
               '[slice.WO-51]\nstatus = "open"\nimplementer = "codex"\nreviewer = "claude"\n', "assign")
        pv_lock = commit(pv, "config/test_lock.json", '{"tests/test_a.py": "h1"}\n', "lock")
        git(pv, "tag", "-a", "wo51-base", "-m", "base", pv_lock)
        sha_a = commit(pv, "src/a.py", "x = 1\n", "impl a")
        sha_b = commit(pv, "src/a.py", "x = 2\n", "impl b")
        sha_a_doc = commit(pv, "docs/HANDOFF.md", "# doc only\n", "doc only")

        def _pv_run(name: str, tsha: str, gates_map: dict, passed: bool = True, only: list | None = None) -> dict:
            rf = f"reports/runs/{name}.json"
            rp = pv / rf
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(json.dumps({
                "role": "implementer", "wo": "WO-51", "slice": "WO-51", "passed": passed,
                "evidence": {"schema": 1, "target_sha": tsha, "scope": {"only": only or list(gates_map.keys())}, "dirty": False, "exit_code": 0},
            }), encoding="utf-8", newline="\n")
            return {
                "ts": T3, "kind": "gate_run", "wo": "WO-51", "slice": "WO-51", "role": "implementer",
                "only": only or list(gates_map.keys()), "purpose": "partial", "gates": gates_map,
                "passed": passed, "failed_cases": 0 if passed else 1, "g0_violations": 0,
                "review_required": [], "target_sha": tsha, "run_file": rf,
            }

        fast_ev = _pv_run("fast_a", sha_b, {"G1": True, "G2": True})
        # Case 1: fast gates pass, no impl review -> no preview
        put(pv, [cls(), review(T1), H3, LOCK, USAGE, fast_ev])
        _, dp1, _ = step(pv)
        case("HW44-01 빠른 게이트 통과 · impl 검토 없음 → preview 없음", "preview" not in dp1, str(dp1.get("preview")))

        # Case 2: impl review commit code != gate commit code -> no preview
        impl_rev_other = {"ts": T4, "kind": "review_run", "wo": "WO-51", "reviewer": "claude",
                          "round": 1, "contract_defects": 0, "scope": "impl", "head": sha_a}
        put(pv, [cls(), review(T1), H3, LOCK, USAGE, fast_ev, impl_rev_other])
        _, dp2, _ = step(pv)
        case("HW44-02 검토 커밋 코드 ≠ 게이트 커밋 코드 → preview 없음", "preview" not in dp2, str(dp2.get("preview")))

        # Case 3: fast gates on sha_b + impl review on sha_a_doc (doc-only diff) -> preview ready_no_g6 AND close still blocks
        impl_rev_same = {"ts": T4, "kind": "review_run", "wo": "WO-51", "reviewer": "claude",
                         "round": 1, "contract_defects": 0, "scope": "impl", "head": sha_a_doc}
        put(pv, [cls(), review(T1), H3, LOCK, USAGE, fast_ev, impl_rev_same])
        _, dp3, _ = step(pv)
        prev3 = dp3.get("preview") or {}
        rt3 = subprocess.run([PY, "harness/step.py", "--slice", "WO-51"], cwd=pv, capture_output=True, text=True, encoding="utf-8")
        rc_c3, dc3, _ = step(pv, "--check", "close")
        case("HW44-03 둘 다 통과 · G6 없음 → ready_no_g6 미리 보기 표시 + close 차단 유지",
             prev3.get("state") == "ready_no_g6"
             and "미리 보기:" in rt3.stdout
             and rc_c3 == 1 and "C1" in codes(dc3),
             f"prev={prev3} close=({rc_c3},{codes(dc3)}) text={rt3.stdout}")

        # Case 4: G6 failed -> no preview
        g6_fail_ev = _pv_run("g6_fail", sha_b, {"G6": False}, passed=False, only=["G6"])
        put(pv, [cls(), review(T1), H3, LOCK, USAGE, fast_ev, impl_rev_same, g6_fail_ev])
        _, dp4, _ = step(pv)
        case("HW44-04 G6 실패 기록 있음 → preview 없음", "preview" not in dp4, str(dp4.get("preview")))

        # g6_running.json alive PID -> verifying, dead PID -> ready_no_g6
        import os as _os
        sys.path.insert(0, str(pv / "harness"))
        p_common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=pv, capture_output=True, text=True, check=True)
        raw_c = Path(p_common.stdout.strip())
        g6_cache = (raw_c.resolve() if raw_c.is_absolute() else (pv / raw_c).resolve()) / "harness-cache"
        g6_cache.mkdir(parents=True, exist_ok=True)
        put(pv, [cls(), review(T1), H3, LOCK, USAGE, fast_ev, impl_rev_same])
        (g6_cache / "g6_running.json").write_text(json.dumps({
            "wo": "WO-51", "slice": "WO-51", "target_sha": sha_b[:12], "pid": _os.getpid(),
        }), encoding="utf-8", newline="\n")
        _, dp5, _ = step(pv)
        dead_proc = subprocess.Popen([PY, "-c", "pass"])
        dead_proc.wait()
        (g6_cache / "g6_running.json").write_text(json.dumps({
            "wo": "WO-51", "slice": "WO-51", "target_sha": sha_b[:12], "pid": dead_proc.pid,
        }), encoding="utf-8", newline="\n")
        _, dp6, _ = step(pv)
        case("HW44-05 g6_running.json 생존 PID → verifying · 종료 PID → ready_no_g6",
             (dp5.get("preview") or {}).get("state") == "verifying"
             and (dp6.get("preview") or {}).get("state") == "ready_no_g6",
             f"alive={dp5.get('preview')} dead={dp6.get('preview')}")

        # S4 (r1): newer HEAD code change or failed commit must NOT surface an older passing commit's preview
        sha_c = commit(pv, "src/a.py", "x = 3\n", "impl c newer")
        fail_c = _pv_run("fast_c_fail", sha_c, {"G1": True, "G2": False}, passed=False)
        put(pv, [cls(), review(T1), H3, LOCK, USAGE, fast_ev, impl_rev_same, fail_c])
        _, dp7, _ = step(pv)
        put(pv, [cls(), review(T1), H3, LOCK, USAGE, fast_ev, impl_rev_same])
        _, dp8, _ = step(pv)
        case("HW44-06 (r1 S4) 최신 HEAD 코드 변경·실패 뒤 과거 통과 커밋 preview 미표시",
             "preview" not in dp7 and "preview" not in dp8,
             f"with_fail={dp7.get('preview')} head_changed={dp8.get('preview')}")

        # S4 (r2): commit A passes fast gates + impl review (no G6), commit B (HEAD, same code / doc-only diff) fails G6 -> NO preview
        git(pv, "reset", "-q", "--hard", sha_a_doc)
        sha_b_doc = commit(pv, "docs/HANDOFF.md", "# doc only v2\n", "doc only v2")
        g6_fail_b = _pv_run("g6_fail_b", sha_b_doc, {"G6": False}, passed=False, only=["G6"])
        put(pv, [cls(), review(T1), H3, LOCK, USAGE, fast_ev, impl_rev_same, g6_fail_b])
        _, dp9, _ = step(pv)
        case("HW44-07 (r2 S4) 같은 코드 커밋 A 통과 + 커밋 B(HEAD, 문서 차이) G6 실패 → preview 미표시",
             "preview" not in dp9, f"preview={dp9.get('preview')}")

        # HW-46 #3-step: evidence["assigned"] + text summary line
        case("HW46-03 assignments.toml 배정 정보를 evidence.assigned · 텍스트 배정 줄로 표시",
             (dp3.get("evidence") or {}).get("assigned") == {"implementer": "codex", "reviewer": "claude"}
             and "배정: implementer=codex, reviewer=claude" in rt3.stdout,
             f"assigned={(dp3.get('evidence') or {}).get('assigned')} out={rt3.stdout}")

        # HW-46 #1: --speculative hint in stage_tools after 1st tests review before base tag
        sp = make_project(base, "hw46spec")
        commit(sp, "config/slices.toml", SLICES, "slices")
        put(sp, [cls()])
        _, ds0, _ = step(sp)
        put(sp, [cls(), {**review(T1), "scope": "tests"}])
        _, ds1, _ = step(sp)
        tools0 = " ".join(t.get("cmd", "") for t in (ds0.get("stage_tools") or []))
        tools1 = " ".join(t.get("cmd", "") for t in (ds1.get("stage_tools") or []))
        case("HW46-01 기준 태그 전 1차 tests 검토 뒤 stage_tools 에 --check delegate --speculative 안내",
             "--speculative" not in tools0 and "--check delegate --speculative" in tools1,
             f"before={tools0} after={tools1}")

        # H231-U13: D4 / C4 blocker messages split delegated 1-liner vs direct human approval
        put(sp, [cls(), review(T1), LOCK])
        d4_msg = " ".join(str(b) for b in (step(sp, "--check", "delegate")[1].get("blockers") or []) if str(b).startswith("D4:"))
        impl_sp = commit(sp, "src/a.py", "x = 1\n", "impl sp")
        put(sp, [cls(), review(T1), LOCK, USAGE, verdict(T4, impl_sp)])
        c4_msg = " ".join(str(b) for b in (step(sp, "--check", "close")[1].get("blockers") or []) if str(b).startswith("C4:"))
        del_h3_cmd = "python harness/mark.py wait-end H3 --wo WO-51 --decisions <결정 수> --delegated"
        case("H231-U13 D4/C4 막힘 메시지에 위임 승인 한 줄 명령 · 직접 사람 승인(wait-start/wait-end) 두 갈래 안내",
             all(k in d4_msg for k in (del_h3_cmd, "wait-start H3", "wait-end H3"))
             and all(k in c4_msg for k in (del_h3_cmd, "wait-start H3", "wait-end H3")),
             f"d4={d4_msg!r} c4={c4_msg!r}")

        # ── WO-H243: C5 비차단 사용량 경고 + 위험도별 C9 + 위임 한 줄 안내 ──
        def _write_g6_run(repo: Path, ev: dict, survived: int, records: list[dict] | None) -> None:
            rf = repo / ev["run_file"]
            doc = json.loads(rf.read_text(encoding="utf-8"))
            g6_entry: dict = {
                "id": "G6",
                "name": "mutation",
                "passed": True,
                "seconds": 1.0,
                "detail": "ok",
                "mutation": {"total": 10, "killed": 10 - survived, "survived": survived, "timeout": 0, "no_tests": 0, "excluded": 0},
            }
            if records is not None:
                g6_entry["survived_records"] = records
            doc["gates"] = [g6_entry]
            rf.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8", newline="\n")

        def _impl_rev(t: str, sha: str, rnd: int = 2) -> dict:
            return {"ts": t, "kind": "review_run", "wo": "WO-51", "reviewer": "codex", "round": rnd,
                    "contract_defects": 0, "scope": "impl", "head": sha}

        def _make_h243_repo(name: str, slice_toml: str) -> tuple[Path, str]:
            hp = make_project(base, name)
            commit(hp, ".gitignore", "reports/runs/\nreports/events.jsonl\n", "ignore")
            commit(hp, "config/slices.toml", slice_toml, "slices")
            commit(hp, "config/test_lock.json", "{}", "lock")
            git(hp, "tag", "-a", "wo51-base", "-m", "base")
            h_impl = commit(hp, "src/a.py", "x = 1\n", "impl")
            return hp, h_impl

        def _c9_msg(doc: dict) -> str:
            return " ".join(str(b) for b in (doc.get("blockers") or []) if str(b).startswith("C9"))

        def _all_notes(doc: dict) -> str:
            return " ".join(str(n) for n in (doc.get("notes") or []))

        def _write_other_wo_run(
            repo: Path,
            fname: str,
            r_wo: str,
            r_slice: str,
            records: list[dict],
            *,
            role: str = "implementer",
            passed: bool = True,
            g6_passed: bool = True,
            suspicious: int = 0,
        ) -> None:
            runs_dir = repo / "reports" / "runs"
            runs_dir.mkdir(parents=True, exist_ok=True)
            doc = {
                "wo": r_wo,
                "slice": r_slice,
                "role": role,
                "passed": passed,
                "gates": [{
                    "id": "G6",
                    "name": "mutation",
                    "passed": g6_passed,
                    "mutation": {
                        "total": 10,
                        "killed": 10 - len(records),
                        "survived": len(records),
                        "timeout": 0,
                        "no_tests": 0,
                        "excluded": 0,
                        "suspicious": suspicious,
                    },
                    "survived_records": records,
                }],
            }
            (runs_dir / fname).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8", newline="\n")

        # C9 risk=low: pass and display survivor count + newly survived mutants
        hp_low, impl_low = _make_h243_repo("h243_low", '[slice.WO-51]\ntitle = "t"\nfiles = ["src/a.py"]\nrisk = "low"\n')
        ev_low = verdict(T4, impl_low, mutation_survived=2)
        put(hp_low, [cls(risk="low"), review(T1), H3, LOCK, USAGE, ev_low])
        _write_other_wo_run(hp_low, "2026-12-20T000000Z_WO-50.json", "WO-50", "WO-50", [
            {"id": "src.a.x_f__mutmut_2", "file": "src/a.py", "func": "f", "change_sig": "- a\n+ b", "func_body_hash": "hash_old_low"},
        ])
        _write_g6_run(hp_low, ev_low, 2, [
            {"id": "src.a.x_f__mutmut_1", "file": "src/a.py", "func": "f", "status": "new"},
            {"id": "src.a.x_f__mutmut_2", "file": "src/a.py", "func": "f", "change_sig": "- a\n+ b", "func_body_hash": "hash_old_low",
             "status": "seen_before", "prev_run": "WO-50(2026-12-20T00:00:00)"},
        ])
        rc_l, d_l, _ = step(hp_low, "--check", "close")
        notes_l = _all_notes(d_l)
        case("H243-C9-01 risk=low 생존 2(새 1 · 이전 1) → 통과, notes 에 생존 수·새 생존 변이 ID 표시",
             rc_l == 0 and "C9" not in codes(d_l) and "2" in notes_l and "src.a.x_f__mutmut_1" in notes_l,
             f"rc={rc_l} codes={codes(d_l)} notes={notes_l!r}")

        # C9 risk=medium (WO-15 scenario): 1 new survivor, no reason -> MUST block and name the mutant
        hp_med, impl_med = _make_h243_repo("h243_med", '[slice.WO-51]\ntitle = "t"\nfiles = ["src/a.py"]\nrisk = "medium"\n')
        ev_med = verdict(T4, impl_med, mutation_survived=1)
        med_pre = [cls(risk="medium"), review(T1), H3, LOCK, _impl_rev(T3, impl_med), USAGE, ev_med]
        mut_wo15 = "src.jobs.x_poll__mutmut_7"
        put(hp_med, med_pre)
        _write_g6_run(hp_med, ev_med, 1, [{"id": mut_wo15, "file": "src/jobs.py", "func": "poll", "status": "new"}])
        rc_m0, d_m0, _ = step(hp_med, "--check", "close")
        m0_msg = _c9_msg(d_m0)
        case("H243-C9-02 WO-15 유사(medium · 새 생존 1 · 이유 없음) → C9 차단 · 변이 ID 명시",
             rc_m0 == 1 and "C9" in codes(d_m0) and mut_wo15 in m0_msg
             and "wait-end H9 --wo WO-51 --decisions 1 --delegated" in m0_msg,
             f"rc={rc_m0} msg={m0_msg!r}")

        # Placeholder / empty reason / wrong column must still block
        closure_p = hp_med / "reports" / "WO-51-closure.md"
        closure_p.parent.mkdir(parents=True, exist_ok=True)
        closure_p.write_text(
            f"# WO-51 closure\n\n- {mut_wo15}: <한 줄 이유>\n| {mut_wo15} |  | src/jobs.py |\n",
            encoding="utf-8",
            newline="\n",
        )
        rc_mp, d_mp, _ = step(hp_med, "--check", "close")
        case("H243-C9-03 medium 자리표시자·빈 이유 → C9 차단 유지",
             rc_mp == 1 and "C9" in codes(d_mp) and mut_wo15 in _c9_msg(d_mp),
             f"rc={rc_mp} msg={_c9_msg(d_mp)!r}")

        # One-line reason recorded in closure file -> PASS without H9
        closure_p.write_text(
            f"# WO-51 closure\n\n- {mut_wo15}: 방어적 early-return 등가 변이\n",
            encoding="utf-8",
            newline="\n",
        )
        rc_mok, d_mok, _ = step(hp_med, "--check", "close")
        case("H243-C9-04 medium 새 생존 1 모두 종료 기록에 한 줄 이유 → H9 없이 통과",
             rc_mok == 0 and "C9" not in codes(d_mok),
             f"rc={rc_mok} blockers={d_mok.get('blockers')}")

        # Partial reasons (2 new survivors, 1 has reason) -> block naming ONLY the missing one
        mut_2 = "src.jobs.x_poll__mutmut_12"
        _write_g6_run(hp_med, ev_med, 2, [
            {"id": mut_wo15, "file": "src/jobs.py", "func": "poll", "status": "new"},
            {"id": mut_2, "file": "src/jobs.py", "func": "poll", "status": "body_changed"},
        ])
        rc_mpart, d_mpart, _ = step(hp_med, "--check", "close")
        mpart_msg = _c9_msg(d_mpart)
        case("H243-C9-05 medium 새 생존 2 중 1개만 이유 → 누락된 변이만 명시해 C9 차단",
             rc_mpart == 1 and "C9" in codes(d_mpart) and mut_2 in mpart_msg and mut_wo15 not in mpart_msg,
             f"rc={rc_mpart} msg={mpart_msg!r}")

        # 0 new survivors (only seen_before verified in a passing DIFFERENT WO run) on medium -> PASS
        old_rec_med = {
            "id": "src.jobs.x_old__mutmut_1",
            "file": "src/jobs.py",
            "func": "old",
            "change_sig": "- x\n+ y",
            "func_body_hash": "hash_old_med",
        }
        _write_other_wo_run(hp_med, "2026-12-20T000000Z_WO-50.json", "WO-50", "WO-50", [old_rec_med])
        _write_g6_run(hp_med, ev_med, 1, [
            {**old_rec_med, "status": "seen_before", "prev_run": "WO-50(2026-12-20T00:00:00)"},
        ])
        closure_p.unlink()
        rc_mseen, d_mseen, _ = step(hp_med, "--check", "close")
        case("H243-C9-06 medium 이전 다른 WO 통과 실행 생존만(새 생존 0) → 이유 없이 통과",
             rc_mseen == 0 and "C9" not in codes(d_mseen),
             f"rc={rc_mseen} blockers={d_mseen.get('blockers')}")

        # r3 regressions (r2 Finding #1): chronological overwrite, --wo suffix, failed prior WO, malformed prev_run / empty hash
        # (a) Later passing WO-50 run with 0 survivors (-2.json vs .json sort order) clears prior survivor -> MUST block!
        _write_other_wo_run(hp_med, "2026-12-20T000000Z_WO-50-2.json", "WO-50", "WO-50", [])
        rc_mclr, d_mclr, _ = step(hp_med, "--check", "close")
        case("H243-C9-20 medium 이전 WO-50 의 뒤이은 통과 실행(-2.json)이 생존 0이면 새 생존으로 유지(C9 차단)",
             rc_mclr == 1 and "C9" in codes(d_mclr), f"rc={rc_mclr} codes={codes(d_mclr)}")
        (hp_med / "reports" / "runs" / "2026-12-20T000000Z_WO-50-2.json").unlink()
        # (b) Failed prior WO-50 run MUST NOT exempt survivor
        _write_other_wo_run(hp_med, "2026-12-20T000000Z_WO-50.json", "WO-50", "WO-50", [old_rec_med], passed=False)
        rc_mfail, d_mfail, _ = step(hp_med, "--check", "close")
        case("H243-C9-21 medium 이전 WO-50 실패 실행은 seen_before 면제 불가(C9 차단)",
             rc_mfail == 1 and "C9" in codes(d_mfail), f"rc={rc_mfail} codes={codes(d_mfail)}")
        # (c) Same slice with suffixed --wo (WO-51-r1) MUST NOT exempt survivor
        _write_other_wo_run(hp_med, "2026-12-20T000000Z_WO-50.json", "WO-51-r1", "WO-51", [old_rec_med])
        _write_g6_run(hp_med, ev_med, 1, [
            {**old_rec_med, "status": "seen_before", "prev_run": "WO-51-r1(2026-12-20T00:00:00)"},
        ])
        rc_msuf, d_msuf, _ = step(hp_med, "--check", "close")
        case("H243-C9-22 medium 같은 slice 다른 --wo(WO-51-r1) seen_before 우회 차단(C9 차단)",
             rc_msuf == 1 and "C9" in codes(d_msuf), f"rc={rc_msuf} codes={codes(d_msuf)}")
        # (d) Malformed prev_run / empty func_body_hash even with passing WO-50 run MUST block
        _write_other_wo_run(hp_med, "2026-12-20T000000Z_WO-50.json", "WO-50", "WO-50", [old_rec_med])
        _write_g6_run(hp_med, ev_med, 1, [
            {**old_rec_med, "func_body_hash": "", "status": "seen_before", "prev_run": "WO-50("},
        ])
        rc_mmal, d_mmal, _ = step(hp_med, "--check", "close")
        case("H243-C9-23 medium 깨진 prev_run·빈 func_body_hash → seen_before 면제 불가(C9 차단)",
             rc_mmal == 1 and "C9" in codes(d_mmal), f"rc={rc_mmal} codes={codes(d_mmal)}")
        (hp_med / "reports" / "runs" / "2026-12-20T000000Z_WO-50.json").unlink()

        # r2 regressions (Finding #1): empty [], partial < surv, unlabeled {} MUST fail safe on medium
        _write_g6_run(hp_med, ev_med, 1, [])
        rc_mempty, d_mempty, _ = step(hp_med, "--check", "close")
        case("H243-C9-13 medium survived_records=[] (생존 1) → fail-safe C9 차단",
             rc_mempty == 1 and "C9" in codes(d_mempty), f"rc={rc_mempty} codes={codes(d_mempty)}")

        _write_g6_run(hp_med, ev_med, 2, [
            {"id": "src.jobs.x_old__mutmut_1", "file": "src/jobs.py", "func": "old", "status": "seen_before", "prev_run": "WO-50(2026-12-20T00:00:00)"},
        ])
        ev_med2 = verdict(T4, impl_med, mutation_survived=2)
        put(hp_med, [cls(risk="medium"), review(T1), H3, LOCK, _impl_rev(T3, impl_med), USAGE, ev_med2])
        _write_g6_run(hp_med, ev_med2, 2, [
            {"id": "src.jobs.x_old__mutmut_1", "file": "src/jobs.py", "func": "old", "status": "seen_before", "prev_run": "WO-50(2026-12-20T00:00:00)"},
        ])
        rc_mpart2, d_mpart2, _ = step(hp_med, "--check", "close")
        case("H243-C9-14 medium 부분 survived_records(len=1 < surv=2) → fail-safe C9 차단",
             rc_mpart2 == 1 and "C9" in codes(d_mpart2), f"rc={rc_mpart2} codes={codes(d_mpart2)}")

        put(hp_med, med_pre)
        _write_g6_run(hp_med, ev_med, 1, [{}])
        rc_munlab, d_munlab, _ = step(hp_med, "--check", "close")
        case("H243-C9-15 medium 식별자 없는 survived_records=[{}] (생존 1) → fail-safe C9 차단",
             rc_munlab == 1 and "C9" in codes(d_munlab), f"rc={rc_munlab} codes={codes(d_munlab)}")

        # r2 regression (Finding #2): same-WO Round 1 -> Round 2 seen_before MUST still block C9 on medium
        _write_g6_run(hp_med, ev_med, 1, [
            {
                "id": mut_wo15,
                "file": "src/jobs.py",
                "func": "poll",
                "change_sig": "- return 1\n+ return 2",
                "func_body_hash": "same_hash_wo15",
                "status": "seen_before",
                "prev_run": "WO-51(2026-12-24T01:00:00)",
            },
        ])
        rc_msame, d_msame, _ = step(hp_med, "--check", "close")
        case("H243-C9-16 medium 같은 WO 재실행 seen_before → 새 생존으로 유지(C9 차단 · 변이 ID 명시)",
             rc_msame == 1 and "C9" in codes(d_msame) and mut_wo15 in _c9_msg(d_msame),
             f"rc={rc_msame} msg={_c9_msg(d_msame)!r}")

        # r2 regressions (Finding #3): _has_mutant_reason table columns, HTML comments, annotated bullets, finditer
        _write_g6_run(hp_med, ev_med, 1, [{"id": mut_wo15, "file": "src/jobs.py", "func": "poll", "status": "new"}])
        closure_p.parent.mkdir(parents=True, exist_ok=True)
        # (a) HTML comment and wrong-column table (headered with empty/placeholder reason col) MUST block
        closure_p.write_text(
            f"# WO-51\n\n<!-- - {mut_wo15}: 등가 변이 예시 -->\n"
            f"- {mut_wo15}: <!-- <한 줄 이유> -->\n"
            f"| 변이 ID | 파일 | 이유 |\n"
            f"|---|---|---|\n"
            f"| {mut_wo15} | src/jobs.py | <한 줄 이유> |\n",
            encoding="utf-8",
            newline="\n",
        )
        rc_mf3a, d_mf3a, _ = step(hp_med, "--check", "close")
        case("H243-C9-17 medium HTML 주석·이유 열 자리표시자 표(파일 열 오탐 금지) → C9 차단",
             rc_mf3a == 1 and "C9" in codes(d_mf3a) and mut_wo15 in _c9_msg(d_mf3a),
             f"rc={rc_mf3a} msg={_c9_msg(d_mf3a)!r}")
        # (b) Valid 3-column table with '—' in col 2 and reason in col 3 MUST pass
        closure_p.write_text(
            f"# WO-51\n\n| 변이 ID | 결정 | 이유 |\n|---|---|---|\n| {mut_wo15} | — | 방어적 early-return 등가 변이 |\n",
            encoding="utf-8",
            newline="\n",
        )
        rc_mf3b, d_mf3b, _ = step(hp_med, "--check", "close")
        case("H243-C9-18 medium 3열 표(결정 '—' · 이유 열 작성) → 통과",
             rc_mf3b == 0 and "C9" not in codes(d_mf3b), f"rc={rc_mf3b} blockers={d_mf3b.get('blockers')}")
        # (c) Annotated bullet & second occurrence on same line (finditer) MUST pass
        closure_p.write_text(
            f"# WO-51\n\n참고 {mut_wo15} 확인; - `{mut_wo15}` (src/jobs.py) [x = 1 -> None]: 방어적 분기\n",
            encoding="utf-8",
            newline="\n",
        )
        rc_mf3c, d_mf3c, _ = step(hp_med, "--check", "close")
        case("H243-C9-19 medium 파일·미리보기 주석 달린 불릿 및 같은 줄 2번째 출현 → 통과",
             rc_mf3c == 0 and "C9" not in codes(d_mf3c), f"rc={rc_mf3c} blockers={d_mf3c.get('blockers')}")

        # r3 regressions (r2 Finding #2 & #3): 3-tier rightmost header col, multiline comment, H9 kv row, formatted ID cell, dup labels
        closure_p.write_text(
            f"# WO-51\n\n"
            f"- {mut_wo15}: <!--\nTODO\n-->다음 줄 메모\n"
            f"| 변이 ID | 변이 설명 | 등가 이유 |\n|---|---|---|\n| {mut_wo15} | x = 1 -> None | <한 줄 이유> |\n"
            f"| 변이 ID | 판정 | 비고 |\n|---|---|---|\n| {mut_wo15} | 생존 | |\n",
            encoding="utf-8",
            newline="\n",
        )
        rc_mf3d, d_mf3d, _ = step(hp_med, "--check", "close")
        case("H243-C9-24 medium 여러 줄 HTML 주석 줄 합침·설명/판정 열 오탐(등가 이유·비고 열 빈 값) → C9 차단",
             rc_mf3d == 1 and "C9" in codes(d_mf3d) and mut_wo15 in _c9_msg(d_mf3d),
             f"rc={rc_mf3d} msg={_c9_msg(d_mf3d)!r}")

        closure_p.write_text(
            f"# WO-51\n\n| 조건 | 결과 |\n|---|---|\n| 생존 변이 판정 (H9) | {mut_wo15}: 방어적 early-return 등가 변이 |\n",
            encoding="utf-8",
            newline="\n",
        )
        rc_mf3e, d_mf3e, _ = step(hp_med, "--check", "close")
        case("H243-C9-25 medium slice-closure.md H9 행에 적은 '변이ID: 이유' → 통과",
             rc_mf3e == 0 and "C9" not in codes(d_mf3e), f"rc={rc_mf3e} blockers={d_mf3e.get('blockers')}")

        closure_p.write_text(
            f"# WO-51\n\n| 변이 ID | 이유 |\n|---|---|\n| **`{mut_wo15}`** (src/jobs.py) | 방어적 분기 |\n",
            encoding="utf-8",
            newline="\n",
        )
        rc_mf3f, d_mf3f, _ = step(hp_med, "--check", "close")
        case("H243-C9-26 medium 굵게+코드+괄호 주석 변이 ID 셀 → 통과",
             rc_mf3f == 0 and "C9" not in codes(d_mf3f), f"rc={rc_mf3f} blockers={d_mf3f.get('blockers')}")

        # Duplicate unlabeled records & non-string file/func MUST fail safe (has_records=False -> C9)
        put(hp_med, [cls(risk="medium"), review(T1), H3, LOCK, _impl_rev(T3, impl_med), USAGE, ev_med2])
        _write_g6_run(hp_med, ev_med2, 2, [
            {"file": "src/jobs.py", "func": "poll"},
            {"file": "src/jobs.py", "func": "poll"},
        ])
        closure_p.write_text("# WO-51\n\n- src/jobs.py:poll: 한 줄로 둘 덮기 시도\n", encoding="utf-8", newline="\n")
        rc_mdup, d_mdup, _ = step(hp_med, "--check", "close")
        case("H243-C9-27 medium 중복 라벨 survived_records → fail-safe C9 차단",
             rc_mdup == 1 and "C9" in codes(d_mdup), f"rc={rc_mdup} codes={codes(d_mdup)}")

        put(hp_med, med_pre)
        _write_g6_run(hp_med, ev_med, 1, [{"file": True}])
        closure_p.write_text("# WO-51\n\n- True: 비문자열 오탐 시도\n", encoding="utf-8", newline="\n")
        rc_mns, d_mns, _ = step(hp_med, "--check", "close")
        case("H243-C9-28 medium 비문자열 file=True survived_records → fail-safe C9 차단",
             rc_mns == 1 and "C9" in codes(d_mns), f"rc={rc_mns} codes={codes(d_mns)}")
        closure_p.unlink()

        # Legacy missing survived_records on medium -> blocks fail-safe
        _write_g6_run(hp_med, ev_med, 1, None)
        rc_mleg, d_mleg, _ = step(hp_med, "--check", "close")
        case("H243-C9-07 medium survived_records 없음(생존 1) → C9 차단 유지(안전 쪽)",
             rc_mleg == 1 and "C9" in codes(d_mleg),
             f"rc={rc_mleg} codes={codes(d_mleg)}")

        # Higher risk wins: slices.toml=high vs prospective=low -> high (requires H9 even with closure reason)
        hp_hl, impl_hl = _make_h243_repo("h243_hl", '[slice.WO-51]\ntitle = "t"\nfiles = ["src/a.py"]\nrisk = "high"\n')
        ev_hl = verdict(T4, impl_hl, mutation_survived=1)
        put(hp_hl, [cls(risk="low"), review(T1), H3, LOCK, USAGE, ev_hl])
        _write_g6_run(hp_hl, ev_hl, 1, [{"id": mut_wo15, "file": "src/a.py", "func": "f", "status": "new"}])
        (hp_hl / "reports" / "WO-51-closure.md").parent.mkdir(parents=True, exist_ok=True)
        (hp_hl / "reports" / "WO-51-closure.md").write_text(f"- {mut_wo15}: reason\n", encoding="utf-8", newline="\n")
        rc_hl, d_hl, _ = step(hp_hl, "--check", "close")
        case("H243-C9-08 slices.toml=high · prospective=low → 더 높은 high 적용(이유 있어도 H9 없으면 C9 차단)",
             rc_hl == 1 and "C9" in codes(d_hl) and "wait-end H9 --wo WO-51 --decisions 1 --delegated" in _c9_msg(d_hl),
             f"rc={rc_hl} msg={_c9_msg(d_hl)!r}")

        # Higher risk wins: slices.toml=low vs prospective=high -> high
        hp_lh, impl_lh = _make_h243_repo("h243_lh", '[slice.WO-51]\ntitle = "t"\nfiles = ["src/a.py"]\nrisk = "low"\n')
        ev_lh = verdict(T4, impl_lh, mutation_survived=1)
        put(hp_lh, [cls(risk="high"), review(T1), H3, LOCK, _impl_rev(T3, impl_lh), USAGE, ev_lh])
        rc_lh, d_lh, _ = step(hp_lh, "--check", "close")
        case("H243-C9-09 slices.toml=low · prospective=high → 더 높은 high 적용(C9 차단)",
             rc_lh == 1 and "C9" in codes(d_lh), f"rc={rc_lh} codes={codes(d_lh)}")

        # Higher risk wins: slices.toml=medium vs prospective=low -> medium (not low!)
        hp_ml, impl_ml = _make_h243_repo("h243_ml", '[slice.WO-51]\ntitle = "t"\nfiles = ["src/a.py"]\nrisk = "medium"\n')
        ev_ml = verdict(T4, impl_ml, mutation_survived=1)
        put(hp_ml, [cls(risk="low"), review(T1), H3, LOCK, USAGE, ev_ml])
        _write_g6_run(hp_ml, ev_ml, 1, [{"id": mut_wo15, "file": "src/a.py", "func": "f", "status": "new"}])
        rc_ml, d_ml, _ = step(hp_ml, "--check", "close")
        case("H243-C9-10 slices.toml=medium · prospective=low → 더 높은 medium 적용(이유 없으면 C9 차단)",
             rc_ml == 1 and "C9" in codes(d_ml) and mut_wo15 in _c9_msg(d_ml), f"rc={rc_ml} msg={_c9_msg(d_ml)!r}")

        # Unknown/unclassified or invalid slices.toml risk -> treated as high
        hp_unk, impl_unk = _make_h243_repo("h243_unk", '[slice.WO-51]\ntitle = "t"\nfiles = ["src/a.py"]\n')
        ev_unk = verdict(T4, impl_unk, mutation_survived=1)
        put(hp_unk, [review(T1), H3, LOCK, USAGE, ev_unk])
        rc_unk, d_unk, _ = step(hp_unk, "--check", "close")
        case("H243-C9-11 미분류(slices.toml·prospective 없음) → high 취급(C9 차단 · C5 분류 차단 유지)",
             rc_unk == 1 and {"C5", "C9"} <= codes(d_unk), f"rc={rc_unk} codes={codes(d_unk)}")

        hp_inv, impl_inv = _make_h243_repo("h243_inv", '[slice.WO-51]\ntitle = "t"\nfiles = ["src/a.py"]\nrisk = "weird"\n')
        ev_inv = verdict(T4, impl_inv, mutation_survived=1)
        put(hp_inv, [cls(risk="low"), review(T1), H3, LOCK, USAGE, ev_inv])
        rc_inv, d_inv, _ = step(hp_inv, "--check", "close")
        case("H243-C9-12 slices.toml 잘못된 risk + prospective=low → high 취급(C9 차단)",
             rc_inv == 1 and "C9" in codes(d_inv), f"rc={rc_inv} codes={codes(d_inv)}")

        # C5: incomplete usage (missing round) is non-blocking warning; missing review/classification still blocks
        put(hp_low, [cls(risk="low"), review(T1), H3, LOCK, {**USAGE, "round": 3}, verdict(T4, impl_low)])
        rc_inc, d_inc, _ = step(hp_low, "--check", "close")
        case("H243-C5-01 불완전 사용량(3회차만) → 차단 아님(종료 0), notes 경고",
             rc_inc == 0 and "C5" not in codes(d_inc) and "1, 2" in _all_notes(d_inc),
             f"rc={rc_inc} codes={codes(d_inc)} notes={_all_notes(d_inc)!r}")
        put(hp_low, [review(T1), H3, LOCK, verdict(T4, impl_low)])
        rc_nc, d_nc, _ = step(hp_low, "--check", "close")
        case("H243-C5-02 분류 누락(+사용량 누락) → C5 차단 유지",
             rc_nc == 1 and "C5" in codes(d_nc), f"rc={rc_nc} codes={codes(d_nc)}")
        put(hp_low, [cls(risk="low"), H3, LOCK, verdict(T4, impl_low)])
        rc_nr, d_nr, _ = step(hp_low, "--check", "close")
        case("H243-C5-03 검토 누락(+사용량 누락) → C5 차단 유지",
             rc_nr == 1 and "C5" in codes(d_nr), f"rc={rc_nr} codes={codes(d_nr)}")
    finally:
        shutil.rmtree(base, ignore_errors=True)

    all_good = True
    for name, good, detail in results:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}{('  — ' + detail) if detail and not good else ''}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
