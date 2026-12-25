"""WO-H200 종료 증거 정밀화 사례 (사용자 결정 2026-12-14T22:24Z).

C5 회차 누락: 구현 사용량(model_usage role implementer)이 하나라도 있으면 통과하던 것을, 기록된 회차
  1..최대 중 빠진 회차를 번호로 보여 막는다 (예: 3 회차만 기록, 1 · 2 누락).
C7 원검토 참조: 판정 재실행 뒤 같은 검토를 다시 적던 것을, 검토 시점 커밋과 판정 대상 커밋의 차이가
  reports/** · docs/HANDOFF.md 뿐이면(시험 잠금 · 게이트 설정 · 코드 모두 같음) 원검토를 참조해 통과시킨다.
  차이가 그 밖에 있거나 검토 시점 커밋을 확인할 수 없으면 지금처럼 막는다 (예: 재판정 뒤 재기록 사례).
G 경합: 사례 저장소는 git 자동 정리를 끈다(저장소 로컬 설정만) — copytree 중 maintenance.lock 이 사라지는 경합.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import shutil
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_kpi_cases import make_project  # noqa: E402
from check_step_cases import (  # noqa: E402
    H3, LOCK, SLICES, T1, T2, T3, T4, T5, cls, codes, commit, git, put, step, verdict,
)


def usage(rnd: object, t: str = T3) -> dict:
    e = {"ts": t, "kind": "model_usage", "wo": "WO-51", "role": "implementer", "agent": "agy", "run_id": f"r{rnd}"}
    if rnd is not None:
        e["round"] = rnd
    return e


def rev(t: str, head: str, defects: object = 0, rnd: int = 1) -> dict:
    return {"ts": t, "kind": "review_run", "wo": "WO-51", "reviewer": "agy", "round": rnd,
            "contract_defects": defects, "head": head}


def msg(doc: dict, code: str) -> str:
    return " ".join(str(b) for b in doc.get("blockers", []) if str(b).startswith(code))


def note_msg(doc: dict, code: str) -> str:
    return " ".join(str(n) for n in doc.get("notes", []) if code in str(n))


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail))

    base = Path(tempfile.mkdtemp(prefix="h200-"))
    try:
        p = make_project(base, "flow")
        commit(p, ".gitignore", "reports/runs/\n__pycache__/\n", "ignore run artifacts")  # 실제 프로젝트처럼 (리눅스 pyc 가 커밋되지 않게)
        commit(p, "config/slices.toml", SLICES, "slices")
        impl = commit(p, "src/a.py", "x = 1\n", "impl")
        pre = [cls(), rev(T1, "x"), H3, LOCK]

        # C5 회차 누락 (WO-H243: 사용량 누락·불완전은 차단 아님 → notes 경고로 표시)
        put(p, pre + [usage(3), verdict(T4, impl)])
        rc, d, out = step(p, "--check", "close")
        c5n = note_msg(d, "C5")
        case("H200-01 구현 사용량이 3 회차만 → 차단 아님(종료 0), notes 경고에 빠진 회차 1 · 2 번호",
             rc == 0 and "C5" not in codes(d) and "1, 2" in c5n
             and "collect_usage.py --wo WO-51 --role implementer" in c5n, c5n or out)
        put(p, pre + [usage(1), usage(2), usage(3), verdict(T4, impl)])
        rc, d, out = step(p, "--check", "close")
        case("H200-02 1 · 2 · 3 회차 모두 → C5 없음, 종료 0", rc == 0 and "C5" not in codes(d), out)
        put(p, pre + [usage(1), usage(1), usage(2), verdict(T4, impl)])
        rc, d, out = step(p, "--check", "close")
        case("H200-03 같은 회차 두 번(재실행) · 빠진 회차 없음 → 통과", rc == 0, out)
        put(p, pre + [usage(None), verdict(T4, impl)])
        rc, d, out = step(p, "--check", "close")
        case("H200-04 회차 없는 옛 사용량 기록 하나 → 지금처럼 통과(회차 검사 대상 아님)", rc == 0, out)
        put(p, pre + [usage(2), usage(None), verdict(T4, impl)])
        d_05 = step(p, "--check", "close")[1]
        c5n = note_msg(d_05, "C5")
        case("H200-05 회차 없는 기록이 섞여도 회차 있는 기록의 빈 1 회차는 notes 경고로 표시(차단 아님)",
             "C5" not in codes(d_05) and "C5" in c5n and "1" in c5n, c5n)
        put(p, pre + [usage(True), verdict(T4, impl)])
        rc, d, out = step(p, "--check", "close")
        case("H200-06 회차가 정수가 아님(True) → 차단 아님, notes 회차 형식 경고",
             rc == 0 and "C5" not in codes(d) and "round" in note_msg(d, "C5"), out)
        put(p, pre + [usage(0), verdict(T4, impl)])
        rc, d, out = step(p, "--check", "close")
        case("H200-07 회차 0 → 차단 아님, notes 회차 형식 경고",
             rc == 0 and "C5" not in codes(d) and "round" in note_msg(d, "C5"), out)

        # C7 원검토 참조
        mid = [cls(risk="medium"), rev(T1, "x"), H3, LOCK, usage(1)]
        put(p, mid + [rev(T3, impl, 0, 2), verdict(T4, impl)])
        rc, d, out = step(p, "--check", "close")
        case("H200-08 medium · 같은 커밋 검토(결함 0) 뒤 판정 재실행 → 원검토 참조로 C7 없음", rc == 0 and "C7" not in codes(d), out)
        reuse = (d.get("evidence") or {}).get("c7_review")
        case("H200-09 증거에 참조한 원검토(head · round)를 남김", isinstance(reuse, dict) and reuse.get("head") == impl
             and reuse.get("round") == 2 and reuse.get("reused") is True, str(reuse))
        rep = commit(p, "reports/WO-51-note.md", "n\n", "records")
        put(p, mid + [rev(T3, impl, 0, 2), verdict(T4, rep)])
        rc, d, out = step(p, "--check", "close")
        case("H200-10 검토 뒤 reports 만 바뀐 커밋에서 판정 → 원검토 참조", rc == 0, str(d.get("blockers")))
        put(p, mid + [rev(T3, impl, 1, 2), verdict(T4, rep)])
        case("H200-11 참조할 원검토에 결함 1 → C7", "C7" in codes(step(p, "--check", "close")[1]), "")
        cfg = commit(p, "config/gates.toml", "# changed\n", "gate config")
        put(p, mid + [rev(T3, impl, 0, 2), verdict(T4, cfg)])
        c7 = msg(step(p, "--check", "close")[1], "C7")
        case("H200-12 검토 뒤 게이트 설정이 바뀜 → C7, 바뀐 경로를 보여 줌", "config/gates.toml" in c7, c7)
        lk = commit(p, "config/test_lock.json", '{"x": 1}\n', "relock")
        put(p, mid + [rev(T3, cfg, 0, 2), verdict(T4, lk)])
        case("H200-13 검토 뒤 시험 잠금이 바뀜 → C7", "C7" in codes(step(p, "--check", "close")[1]), "")
        src = commit(p, "src/a.py", "x = 2\n", "code change")
        put(p, mid + [rev(T3, lk, 0, 2), verdict(T4, src)])
        case("H200-14 검토 뒤 코드가 바뀜 → C7", "C7" in codes(step(p, "--check", "close")[1]), "")
        put(p, mid + [rev(T3, "0" * 40, 0, 2), verdict(T4, src)])
        case("H200-15 검토 시점 커밋을 찾을 수 없음 → C7", "C7" in codes(step(p, "--check", "close")[1]), "")
        put(p, mid + [{**rev(T3, src, 0, 2), "head": None}, verdict(T4, src)])
        case("H200-16 검토 기록에 head 없음 → C7", "C7" in codes(step(p, "--check", "close")[1]), "")
        put(p, mid + [verdict(T4, src)])
        case("H200-17 판정 앞에 S5 검토(head x)만 → C7 (참조 불가)", "C7" in codes(step(p, "--check", "close")[1]), "")
        put(p, mid + [rev(T3, src, 0, 2), verdict(T4, src, passed=False), verdict(T5, src)])
        rc, d, out = step(p, "--check", "close")
        case("H200-18 실패 판정 뒤 같은 커밋 재판정 → 그 앞 검토 참조", rc == 0, out)
        put(p, mid + [rev(T3, src, 0, 2), verdict(T4, src), rev(T5, src, 1, 3)])
        case("H200-19 판정 뒤 검토에 결함 1 이면 예전 결함 0 검토가 있어도 C7 (최신 검토 우선)",
             "C7" in codes(step(p, "--check", "close")[1]), "")
        put(p, mid + [rev(T2, src, 0, 2), rev(T3, src, 2, 3), verdict(T4, src)])
        case("H200-20 판정 앞 마지막 검토에 결함 2 → 그 앞 결함 0 검토로 넘어가지 않음 → C7",
             "C7" in codes(step(p, "--check", "close")[1]), "")

        # r1 (AGY 적대 검토 REVISE) 반영 — F-01 ~ F-07 · 생존 변이 M1 ~ M9
        def c7(evs: list[dict], risk: str = "medium") -> tuple[int, dict]:
            put(p, [cls(risk=risk), rev(T1, s5, 0, 1), H3, LOCK, usage(1)] + evs)
            rc_, d_, _ = step(p, "--check", "close")
            return rc_, d_

        s5 = src  # S5 검토도 실제 커밋 해시를 적는다 (원장 그대로)
        rc, d = c7([verdict(T4, src)])
        case("H200-25 (F-01) S5 검토만 있고 S9 검토 0 회 → 시험 잠금 앞 검토는 참조하지 않음 → C7",
             rc == 1 and "C7" in codes(d), str(d.get("blockers")))
        put(p, [cls(risk="medium"), H3, LOCK, rev(T1, src, 0, 1), {**LOCK, "ts": T2}, usage(1), verdict(T4, src)])
        case("H200-26 (F-01) 검토 뒤 재잠금 → 그 앞 검토는 참조 불가 → C7", "C7" in codes(step(p, "--check", "close")[1]), "")
        for sym in ("HEAD", "main", "@"):
            rc, d = c7([rev(T3, sym, 0, 2), verdict(T4, src)])
            case(f"H200-27 (F-02) 검토 head 가 기호 참조 {sym!r} → 참조 불가 → C7", rc == 1 and "C7" in codes(d), str(d.get("blockers")))
        rc, d = c7([rev(T3, src[:10], 0, 2), verdict(T4, src)])
        case("H200-28 (F-02) 짧은 커밋 해시 head 는 참조 가능, 증거에는 전체 해시", rc == 0
             and (d.get("evidence") or {}).get("c7_review", {}).get("head") == src, str(d.get("evidence", {}).get("c7_review")))
        rc, d = c7([rev(T3, src, 0, 2), verdict(T4, src, execution_id="e1", candidate_digest="sha256:dirty")])
        case("H200-29 (F-03) 마지막 판정이 커밋 전 작업 트리(candidate_digest) → 참조 불가 → C7", rc == 1 and "C7" in codes(d),
             str(d.get("blockers")))
        (p / "src" / "a.py").write_text("x = 99\n", encoding="utf-8")
        try:
            rc, d = c7([rev(T3, src, 0, 2), verdict(T4, src)])
            case("H200-30 (F-03) 작업 트리에 커밋 안 된 코드 변경 → 참조 불가 → C7, 경로를 보임",
                 rc == 1 and "src/a.py" in msg(d, "C7"), msg(d, "C7"))
        finally:
            git(p, "checkout", "--", "src/a.py")
        for bad_d in (0.0, -1, -0.5, float("nan"), False):
            rc, d = c7([rev(T3, src, bad_d, 2), verdict(T4, src)])
            ok1 = rc == 1 and "C7" in codes(d)
            rc, d = c7([verdict(T4, src), rev(T5, src, bad_d, 2)])
            case(f"H200-31 (F-04 · M7) 결함 수 {bad_d!r} 는 0 이 아님 → 원검토 참조 · 판정 뒤 검토 모두 C7",
                 ok1 and rc == 1 and "C7" in codes(d), str(d.get("blockers")))
        cur = git(p, "rev-parse", "HEAD")  # C5 사례는 지금 HEAD 에서 판정 (C6 가 섞이지 않게)
        put(p, pre + [usage(1), usage(None), verdict(T4, cur)])
        rc, d, out = step(p, "--check", "close")
        case("H200-32 (F-05) 1 회차 뒤 round 없는 기록 → 차단 아님, notes 섞임 경고",
             rc == 0 and "C5" not in codes(d) and "섞여" in note_msg(d, "C5"), note_msg(d, "C5") or out)
        put(p, pre + [{**usage(0), "run_id": "r1"}, {**usage(1), "run_id": "r1"}, verdict(T4, cur)])
        rc, d, out = step(p, "--check", "close")
        case("H200-33 (F-05) 같은 run_id 로 round 정정 → 뒤 기록이 앞 기록을 고침 → 통과", rc == 0, out)
        put(p, pre + [usage(-1), verdict(T4, cur)])
        rc, d, out = step(p, "--check", "close")
        case("H200-34 (M1) 회차 -1 → 차단 아님, notes 형식 경고",
             rc == 0 and "C5" not in codes(d) and "round" in note_msg(d, "C5"), note_msg(d, "C5") or out)
        for bad_r in ("1", 1.5):
            put(p, pre + [usage(bad_r), verdict(T4, cur)])
            rc, d, out = step(p, "--check", "close")
            case(f"H200-35 (M2) 회차 {bad_r!r} → 차단 아님, notes 형식 경고, 추적 출력 없음",
                 rc == 0 and "C5" not in codes(d) and "Traceback" not in out and "round" in note_msg(d, "C5"), out)
        put(p, pre + [usage(1), usage(0), verdict(T4, cur)])
        rc, d, out = step(p, "--check", "close")
        case("H200-36 (M3) 1 회차 정상 + 다른 기록 회차 0 → 차단 아님, notes 형식 경고",
             rc == 0 and "C5" not in codes(d) and "round" in note_msg(d, "C5"), out)
        put(p, pre + [usage(2), {**usage(1), "role": "reviewer"}, {**usage(1), "wo": "WO-OTHER"}, verdict(T4, cur)])
        rc, d, out = step(p, "--check", "close")
        c5n = note_msg(d, "C5")
        case("H200-37 (M4) 검토자 · 다른 WO 의 1 회차는 구현 1 회차를 채우지 않음 → notes 경고(1 누락, 차단 아님)",
             rc == 0 and "C5" not in codes(d) and "1" in c5n, c5n or out)
        rc, d = c7([{**rev(T3, src, 0, 2), "wo": "WO-OTHER"}, verdict(T4, src)])
        case("H200-38 (M8) 다른 WO 의 결함 0 검토는 참조하지 않음 → C7", rc == 1 and "C7" in codes(d), "")
        rc, d = c7([verdict(T4, src), rev(T5, src, 0, 2)], risk="high")
        case("H200-39 (M9) high · 판정 뒤 검토 → 증거 c7_review {head, round, reused: false}",
             rc == 0 and (d.get("evidence") or {}).get("c7_review") == {"head": src, "round": 2, "reused": False},
             str((d.get("evidence") or {}).get("c7_review")))
        rc, d = c7([verdict(T3, src), rev(T4, src, 0, 2), verdict(T5, src)])
        case("H200-40 (F-07) 재판정 모양 [판정, 검토, 판정] → 원검토 참조", rc == 0
             and (d.get("evidence") or {}).get("c7_review", {}).get("reused") is True, str(d.get("blockers")))
        ko = commit(p, "reports/WO-51-종료기록.md", "n\n", "ko report")
        rc, d = c7([rev(T3, src, 0, 2), verdict(T4, ko)])
        case("H200-41 (F-06) 검토 뒤 한글 이름 reports 파일만 바뀜 → 원검토 참조", rc == 0, str(d.get("blockers")))
        ho = commit(p, "docs/HANDOFF.md", "h\n", "handoff")
        rc, d = c7([rev(T3, ko, 0, 2), verdict(T4, ho)])
        case("H200-42 (M6) 검토 뒤 docs/HANDOFF.md 만 바뀜 → 원검토 참조", rc == 0, str(d.get("blockers")))
        for rel in ("docs/spec.md", "reports_x.py"):
            c_ = commit(p, rel, "s\n", f"change {rel}")
            rc, d = c7([rev(T3, ho, 0, 2), verdict(T4, c_)])
            case(f"H200-43 (M6) 검토 뒤 {rel} 바뀜 → C7", rc == 1 and rel in msg(d, "C7"), msg(d, "C7"))
            ho = c_
        ex1 = commit(p, "src/extra.py", "".join(f"v{i} = {i}\n" for i in range(30)), "extra")
        git(p, "mv", "src/extra.py", "reports/extra.py")
        git(p, "commit", "-qm", "move extra to reports")
        ex2 = git(p, "rev-parse", "HEAD")
        git(p, "config", "diff.renames", "true")
        rc, d = c7([rev(T3, ex1, 0, 2), verdict(T4, ex2)])
        case("H200-44 (M5) 검토 뒤 src → reports 이동(이름 바꾸기 감지 켠 저장소) → C7, 지운 원본을 보임",
             rc == 1 and "src/extra.py" in msg(d, "C7"), msg(d, "C7"))

        # r2 (AGY REVISE) 반영 — F2-01 ~ F2-03 · 생존 변이 SM-1 ~ SM-8
        def c7raw(evs: list[dict]) -> tuple[int, dict]:
            put(p, evs)
            rc_, d_, _ = step(p, "--check", "close")
            return rc_, d_

        M = cls(risk="medium")
        rc, d = c7raw([M, rev(T1, src, 0, 1), usage(1), verdict(T4, src), H3])
        case("H200-45 (F2-01①) 잠금 없음 · H3 가 판정 뒤 → S5 검토를 참조하지 않음 → C7", "C7" in codes(d), str(d.get("blockers")))
        rc, d = c7raw([M, H3, {**LOCK, "wo": "WO-OTHER"}, rev(T1, src, 0, 1), usage(1), verdict(T4, src)])
        case("H200-46 (F2-01②) 이 WO 의 잠금 없음(다른 WO 잠금만) → C7", "C7" in codes(d), str(d.get("blockers")))
        rc, d = c7raw([M, LOCK, rev(T1, src, 0, 1), usage(1), verdict(T4, src), H3])
        case("H200-47 (F2-01②) 잠금만 판정 앞 · H3 는 판정 뒤 → C7", "C7" in codes(d), str(d.get("blockers")))
        rc, d = c7raw([LOCK, M, H3, rev(T1, src, 0, 1), usage(1), verdict(T4, src)])
        case("H200-48 (F2-01③) 이 WO 첫 기록 앞의 wo 없는 잠금(앞 WO 것)은 이 WO 잠금이 아님 → C7", "C7" in codes(d),
             str(d.get("blockers")))
        rc, d = c7raw([M, LOCK, rev(T1, src, 0, 1), H3, usage(1), verdict(T4, src)])
        case("H200-49 (SM-8) 잠금 → S5 검토 → H3 순서 → H3 앞 검토는 참조 안 함 → C7", "C7" in codes(d), str(d.get("blockers")))
        h0 = git(p, "rev-parse", "HEAD")
        rc, d = c7([verdict(T3, h0), rev(T4, h0, 0, 2), {**LOCK, "wo": "WO-OTHER"}, verdict(T5, h0)])
        case("H200-50 (SM-7) 검토 뒤 다른 WO 의 잠금은 경계를 옮기지 않음 → 참조", rc == 0
             and (d.get("evidence") or {}).get("c7_review", {}).get("reused") is True, str(d.get("blockers")))
        cur = git(p, "rev-parse", "HEAD")
        put(p, pre + [{**usage(3), "run_id": "r3"}, {**usage(None), "run_id": "r3"}, verdict(T4, cur)])
        rc, d, out = step(p, "--check", "close")
        c5n = note_msg(d, "C5")
        case("H200-51 (F2-02①) round 없는 뒤 기록이 3 회차 기록을 지우지 못함 → notes 경고에 빠진 1 · 2 (차단 아님)",
             rc == 0 and "C5" not in codes(d) and "1, 2" in c5n, c5n or out)
        put(p, pre + [{**usage(0), "run_id": "r1"}, {**usage(None), "run_id": "r1"}, verdict(T4, cur)])
        rc, d, out = step(p, "--check", "close")
        case("H200-52 (F2-02②) round 없는 뒤 기록이 잘못된 회차를 지우지 못함 → notes 형식 경고(차단 아님)",
             rc == 0 and "C5" not in codes(d) and "round" in note_msg(d, "C5"), out)
        pre_sp = git(p, "rev-parse", "HEAD")
        sp = commit(p, "reports/WO-51 종료기록.md", "v1\n", "space report")
        (p / "reports" / "WO-51 종료기록.md").write_text("v2\n", encoding="utf-8")
        try:
            rc, d = c7([rev(T3, pre_sp, 0, 2), verdict(T4, sp)])
            case("H200-53 (F2-03① · SM-3) 공백 · 한글 이름 reports 파일의 커밋 안 된 수정 → 참조(막지 않음)", rc == 0,
                 str(d.get("blockers")))
        finally:
            git(p, "checkout", "--", "reports/WO-51 종료기록.md")
        put(p, [M, rev(T1, src, 0, 1), H3, LOCK, usage(1), verdict(T4, sp)])
        commit(p, "reports/WO-51-종료기록2.md", "n\n", "ko after verdict")
        rc, d, out = step(p, "--check", "close")
        case("H200-54 (SM-1) 판정 뒤 한글 이름 reports 커밋 → C6 아님", "C6" not in codes(d), str(d.get("blockers")))
        if os.name != "nt":
            tw = commit(p, "docs/HANDOFF.md ", "t\n", "trailing space path")
            rc, d = c7([rev(T3, sp, 0, 2), verdict(T4, tw)])
            case("H200-55 (F2-03②) 'docs/HANDOFF.md ' (끝 공백) 은 허용 경로가 아님 → C7", rc == 1 and "C7" in codes(d),
                 str(d.get("blockers")))
            git(p, "rm", "-q", "--cached", "docs/HANDOFF.md ")
            (p / "docs" / "HANDOFF.md ").unlink()
            git(p, "commit", "-qm", "rm trailing")
        base_c = git(p, "rev-parse", "HEAD")
        r1c = commit(p, "reports/extra.md", "v\n" * 30, "rep extra")
        git(p, "mv", "reports/extra.md", "src/extra2.py")
        try:
            rc, d = c7([rev(T3, r1c, 0, 2), verdict(T4, r1c)])
            case("H200-56 (SM-2) 커밋 안 된 git mv reports → src → 참조 안 함, 새 경로를 보임", rc == 1
                 and "src/extra2.py" in msg(d, "C7"), msg(d, "C7"))
        finally:
            git(p, "reset", "-q", "--hard", "HEAD")
        hc = git(p, "rev-parse", "HEAD")
        tag_name = "deadbeef" if not hc.startswith("deadbeef") else "cafe1234"
        git(p, "tag", tag_name, base_c)
        try:
            rc, d = c7([rev(T3, tag_name, 0, 2), verdict(T4, hc)])
            case("H200-57 (SM-4) 16 진 글자만인 태그 이름 head → 커밋 해시 접두가 아님 → C7", rc == 1 and "C7" in codes(d),
                 str(d.get("blockers")))
        finally:
            git(p, "tag", "-d", tag_name)
        rc, d = c7([rev(T3, hc[:6], 0, 2), verdict(T4, hc)])
        case("H200-58 (SM-5) 6 자리 head → C7", rc == 1 and "C7" in codes(d), "")
        rc, d = c7([rev(T3, hc[:10].upper(), 0, 2), verdict(T4, hc)])
        case("H200-59 (SM-6) 대문자 해시 head → 참조, 증거는 소문자 전체 해시", rc == 0
             and (d.get("evidence") or {}).get("c7_review", {}).get("head") == hc, str(d.get("blockers")))

        # r3 (AGY REVISE) 반영 — F3-01 · F3-02 · 생존 변이 SM3-1 ~ SM3-8
        cur = git(p, "rev-parse", "HEAD")
        put(p, pre + [usage(1), {**usage(None), "run_id": "r2"}, {**usage(2), "run_id": "r2"}, verdict(T4, cur)])
        rc, d, out = step(p, "--check", "close")
        case("H200-60 (F3-01) round 빠진 기록을 같은 run_id 로 round 붙여 다시 기록 → C5 풀림", "C5" not in codes(d),
             msg(d, "C5") or out)
        put(p, pre + [{**usage(None), "run_id": "r1"}, {**usage(1), "run_id": "r1"}, verdict(T4, cur)])
        rc, d, out = step(p, "--check", "close")
        case("H200-61 (F3-01) 단일 회차 None → 1 정정 → C5 아님", "C5" not in codes(d), msg(d, "C5") or out)
        rc, d = c7([rev(T3, hc, 0, 2), {**verdict(T4, hc), "target_sha": "--output=reports/pwn.txt"}])
        case("H200-62 (F3-02①) target_sha 옵션 주입 → C1 · C7, 파일 안 생김, c7_review 없음", rc == 1
             and "C1" in codes(d) and "C7" in codes(d) and not (p / "reports" / "pwn.txt").exists()
             and not (d.get("evidence") or {}).get("c7_review"), str(d.get("blockers")))
        orig_b = git(p, "rev-parse", "--abbrev-ref", "HEAD")
        git(p, "checkout", "-q", "-f", "-b", "side-r3", base_c)
        side = commit(p, "src/side.py", "s = 1\n", "unreviewed side")
        try:
            rc, d = c7([rev(T3, hc, 0, 2), verdict(T4, hc)])
            case("H200-63 (F3-02②) 판정 대상이 HEAD 조상 아님 → C7 · c7_review 없음", rc == 1 and "C7" in codes(d)
                 and not (d.get("evidence") or {}).get("c7_review"), str(d.get("blockers")))
        finally:
            git(p, "checkout", "-q", "-f", orig_b)
            git(p, "branch", "-q", "-D", "side-r3")
        assert side
        rn = commit(p, "reports/ren1.md", "".join(f"line {i}\n" for i in range(30)), "ren1")
        git(p, "mv", "reports/ren1.md", "reports/ren2.md")
        try:
            rc, d = c7([rev(T3, rn, 0, 2), verdict(T4, rn)])
            case("H200-64 (SM3-1) 커밋 안 된 reports 안 이름 바꾸기 → 참조(막지 않음)", rc == 0, str(d.get("blockers")))
        finally:
            git(p, "reset", "-q", "--hard", "HEAD")
        vr = commit(p, "v1/reports/evil.py", "".join(f"e{i} = {i}\n" for i in range(30)), "v1 evil")
        git(p, "mv", "v1/reports/evil.py", "reports/evil.py")
        try:
            rc, d = c7([rev(T3, vr, 0, 2), verdict(T4, vr)])
            case("H200-65 (SM3-1) 커밋 안 된 v1/reports/evil.py → reports/ 이동 → C7, 원래 경로를 보임", rc == 1
                 and "v1/reports/evil.py" in msg(d, "C7"), msg(d, "C7"))
        finally:
            git(p, "reset", "-q", "--hard", "HEAD")
        hc = git(p, "rev-parse", "HEAD")
        rc, d = c7raw([{**M, "wo": "WO-OTHER"}, LOCK, M, H3, rev(T1, hc, 0, 1), usage(1), verdict(T4, hc)])
        case("H200-66 (SM3-2) 앞 WO 기록 뒤 · 이 WO 첫 기록 앞의 wo 없는 잠금은 이 WO 잠금 아님 → C7", rc == 1
             and "C7" in codes(d), str(d.get("blockers")))
        rc, d = c7raw([M, H3, {**LOCK, "wo": "WO-51"}, rev(T3, hc, 0, 2), usage(1), verdict(T4, hc)])
        case("H200-67 (SM3-3) wo 가 적힌 이 WO 잠금 → 경계로 인정 → 참조", rc == 0, str(d.get("blockers")))
        rc, d = c7([rev(T3, hc, 0, 2), {**LOCK, "wo": "WO-51"}, verdict(T4, hc)])
        case("H200-67b (SM3-3) 검토 뒤 wo 적힌 재잠금 → 그 앞 검토 참조 불가 → C7", rc == 1 and "C7" in codes(d),
             str(d.get("blockers")))
        rc, d = c7([verdict(T3, hc), rev(T4, hc, 0, 2), {**H3, "wo": "WO-OTHER"}, verdict(T5, hc)])
        case("H200-68 (SM3-4) 검토 뒤 다른 WO 의 H3 는 경계를 옮기지 않음 → 참조", rc == 0
             and (d.get("evidence") or {}).get("c7_review", {}).get("reused") is True, str(d.get("blockers")))
        rc, d = c7([verdict(T3, hc), rev(T4, hc, 0, 2), {**H3, "stage": "H9"}, verdict(T5, hc)])
        case("H200-69 (SM3-5) 검토 뒤 H9 대기 끝은 H3 경계가 아님 → 참조", rc == 0
             and (d.get("evidence") or {}).get("c7_review", {}).get("reused") is True, str(d.get("blockers")))
        rc, d = c7([rev(T3, hc[:7], 0, 2), verdict(T4, hc)])
        case("H200-70 (SM3-6) 7 자리 head → 참조, 증거는 전체 해시", rc == 0
             and (d.get("evidence") or {}).get("c7_review", {}).get("head") == hc, str(d.get("blockers")))
        ls_ = commit(p, " reports/evil.py", "x = 1\n", "leading space")
        try:
            put(p, [M, rev(T1, src, 0, 1), H3, LOCK, usage(1), rev(T3, hc, 0, 2), verdict(T4, hc)])
            rc, d, out = step(p, "--check", "close")
            case("H200-71 (SM3-7) 판정 뒤 ' reports/evil.py'(앞 공백) 커밋 → C6", rc == 1 and "C6" in codes(d),
                 str(d.get("blockers")))
            (p / " reports" / "evil.py").write_text("x = 2\n", encoding="utf-8")
            rc, d = c7([rev(T3, ls_, 0, 2), verdict(T4, ls_)])
            case("H200-72 (SM3-8) 커밋 안 된 ' reports/evil.py' 수정 → C7", rc == 1 and "C7" in codes(d),
                 str(d.get("blockers")))
        finally:
            git(p, "reset", "-q", "--hard", "HEAD~1")

        # G 경합: 사례 저장소 로컬 git 설정
        import check_doc_sweep_cases as ds  # noqa: E402
        t = ds.SweepCases("test_01_ok_moves_and_indexes") if hasattr(ds.SweepCases, "test_01_ok_moves_and_indexes") else None
        if t is None:
            names = [n for n in dir(ds.SweepCases) if n.startswith("test_")]
            t = ds.SweepCases(names[0])
        if hasattr(ds.SweepCases, "_fixture_root"):
            delattr(ds.SweepCases, "_fixture_root")
        t.setUp()
        try:
            def cfg_get(key: str) -> str:
                r = subprocess.run(["git", "config", "--local", "--get", key], cwd=t.root, capture_output=True, text=True)
                return r.stdout.strip()
            case("H200-21 doc_sweep 사례 저장소: gc.auto=0 (로컬)", cfg_get("gc.auto") == "0", cfg_get("gc.auto"))
            case("H200-22 doc_sweep 사례 저장소: maintenance.auto=false (로컬)", cfg_get("maintenance.auto") == "false",
                 cfg_get("maintenance.auto"))
            fx = ds.SweepCases._fixture_root
            r = subprocess.run(["git", "config", "--local", "--get", "gc.auto"], cwd=fx, capture_output=True, text=True)
            case("H200-23 복사 원본 fixture 도 같은 로컬 설정", r.stdout.strip() == "0", r.stdout)
            (fx / ".git" / "objects" / "maintenance.lock").write_text("", encoding="utf-8")
            t2 = ds.SweepCases(t._testMethodName)
            try:
                t2.setUp()
                ok = not (t2.root / ".git" / "objects" / "maintenance.lock").exists()
                detail = "copied"
            except Exception as exc:  # noqa: BLE001
                ok, detail = False, repr(exc)[:200]
            finally:
                # (r1 F-07) unittest 수명주기를 직접 돌렸으므로 정리도 직접 — 임시 폴더 · fixture 를 남기지 않는다
                t2.doCleanups()
            case("H200-24 fixture 의 *.lock 은 복사하지 않음 (사라지는 잠금 파일 경합 방지)", ok, detail)
        finally:
            t.doCleanups()
            ds.SweepCases.doClassCleanups()
            if hasattr(ds.SweepCases, "_fixture_root"):
                delattr(ds.SweepCases, "_fixture_root")
    finally:
        shutil.rmtree(base, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    for name, good, detail in results:
        print(("PASS " if good else "FAIL ") + name + ("" if good else f"  :: {detail}"))
    print(f"{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
