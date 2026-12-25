"""하네스 자기 검사: 종료 판정(C1)이 이벤트 줄이 아니라 판정 실행 산출물을 확인한다 (WO-H104).

배경: `step.py --check close` 의 C1 은 reports/events.jsonl 의 마지막 판정 실행(gate_run) 줄만 믿었다.
모든 에이전트 역할은 reports/** 를 쓸 수 있고 G0 는 events.jsonl 의 추가 줄을 보지 않으므로, 구현자가 자기 diff 에
`{"kind": "gate_run", "role": "implementer", "purpose": "verdict", "passed": true, "target_sha": <조상>}` 한 줄을
넣으면 게이트를 돌리지 않고 C1 을 통과했다 (2026-11-04 재현, correctless 비교 조사).

계약 (C1 에 더해지는 조건. 하나라도 어기면 C1 막힘, 종료 1. 형식이 깨진 입력도 오류 종료 2 · 추적 없이 C1 로 막는다)
V1 마지막 판정 실행 이벤트의 run_file 은 문자열이고 `reports/runs/<이름>.json` 형식이다. 하위 폴더 · `..` ·
   역슬래시 · 절대 경로는 안 된다.
V2 그 파일이 작업 트리에 일반 파일로 있다 (심볼릭 링크 아님).
V3 그 파일이 git 에 추적되지 않는다 (HEAD · 색인 모두). 산출물은 판정을 돌린 곳에만 생기고 커밋으로 오지 않는다
   (소비 프로젝트 .gitignore 의 reports/runs/). 추적된 산출물은 diff 로 들어온 것일 수 있다.
V4 파일 JSON 의 role == "implementer", wo == 대상 WO, slice == 대상 슬라이스, passed 가 true.
V5 파일 JSON 의 evidence: schema 정수 1, target_sha == 이벤트의 target_sha, scope == {"slice": 대상 슬라이스} 또는
   "full", dirty 가 false, exit_code 정수 0.
기존 C1 조건(통과 · target_sha 있음 · HEAD 의 조상)과 C2 · C3 은 그대로다. 막힘 문자열은 "C1" 로 시작하고,
산출물 때문에 막히면 "판정 실행 산출물" 이라는 말과 이유를 담는다.
사전 검토 1회차로 더한 규칙:
- 타입은 엄격하다. schema · exit_code 는 bool 이 아닌 정수, passed · dirty 는 bool. 1.0 · "1" · True(정수 자리) 거부.
- 필수 필드가 빠지거나, evidence 가 객체가 아니거나, 최상위가 객체가 아니거나, UTF-8 BOM 이 있으면 거부.
- 이유는 원인을 구별한다: 파일이 없으면 "없", 필드가 어긋나면 그 필드 이름, 추적된 사본이면 "추적" 을 담는다.
- 판정만 한다. 거부해도 이벤트 · 사본 · HEAD · 색인 · 태그를 바꾸지 않는다.
- 심볼릭 링크를 만들 수 없는 환경에서는 E28 을 SKIP 으로 남긴다.
구현 1회차 판정에서 고친 계약 (리드 계약 오류, HD-66):
- 관리형 실행(harness/execution.py)은 커밋 전 후보로 게이트를 돌려 사본의 dirty 가 true 다. 대신 사본 evidence 와
  이벤트 양쪽에 execution_id · candidate_digest 를 묶어 둔다. 그래서 dirty true 는 사본 evidence 의 execution_id 와
  candidate_digest 가 비지 않은 문자열이고 이벤트의 같은 필드와 정확히 같을 때만 허용한다. 그 밖의 dirty 는 false 여야 한다.
경계 사례 설계에서 고친 계약 (WO-H104 §9):
- 전체 판정(`--slice` 없음)은 run_gates 가 사본 slice 를 null 로 쓴다. 사본 slice 는 대상 슬라이스와 같거나,
  evidence.scope 가 "full" 일 때에 한해 null 이어도 된다. scope 가 슬라이스 객체인데 slice 가 null 이면 거부.
- V2 · V3 는 이름이 아니라 실제 파일을 본다. reports/runs 나 그 위 경로가 링크이면 거부한다. 대소문자를 구분하지
  않는 파일 시스템에서 철자만 다른 경로로 추적된 파일을 가리켜도 추적으로 본다.
- 추적 여부를 git 에 물었는데 답을 얻지 못하면(색인 읽기 실패 등) 추적 안 됨으로 치지 않고 C1 로 막는다.
- 파일 이름의 대괄호는 거부한다(생성기 이름에는 나오지 않는다).
- 링크를 만들 수 없는 환경, 대소문자를 구분하는 파일 시스템에서는 해당 사례를 SKIP 으로 남긴다.
사전 검토 3회차로 더한 규칙 (R16-R21):
- slice null 허용은 slice 일치 조건 하나의 예외다. 전체 판정 사본에도 나머지 V4 · V5 조건은 그대로 적용한다.
- 링크 경로는 대상 파일의 추적 여부와 상관없이 거부한다. 철자 비교는 파일 이름뿐 아니라 경로 전체가 대상이다.
  대소문자를 구분하는 파일 시스템에서는 철자가 다른 두 파일을 별개로 본다.
- 추적 조회 실패 거부는 색인 · HEAD 양쪽에 적용한다. 새 거부 경로도 링크 · 대상 파일 · 색인 · HEAD 를 바꾸지 않는다.
리드 판정으로 더한 규칙 (WO-H104 §11):
- 추적 비교는 git 이 출력 때 따옴표로 감싸는 이름(따옴표 · 탭 · 줄바꿈 등)도 실제 경로로 비교한다. 이름만 보고
  거부하지 않는다(추적되지 않았으면 통과). 거부해도 색인 등 상태를 바꾸지 않는다. 이런 이름을 만들 수 없는
  환경(Windows)에서는 G10 · E54 · E55 를 SKIP 으로 남긴다.

사용: python harness/selftest/check_h104_close_evidence_cases.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_kpi_cases import make_project  # noqa: E402
from check_step_cases import (  # noqa: E402
    H3,
    LOCK,
    SLICES,
    T1,
    T4,
    USAGE,
    cls,
    codes,
    commit,
    git,
    review,
    step,
    verdict,
)

RUN = "reports/runs/2026-10-19T040000Z_WO-51_implementer.json"


def put_events(p: Path, evs: list[dict]) -> None:
    lines = [json.dumps({"head": "x", "branch": "main", **e}, ensure_ascii=False) for e in evs]
    (p / "reports" / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def artifact(sha: str, **over: object) -> dict:
    """run_gates.py 가 쓰는 실행 사본과 같은 모양 (보고서 본문 + evidence)."""
    ev = {"schema": 1, "target_sha": sha, "base_sha": sha, "dirty": False, "harness_version": "t",
          "scope": {"slice": "WO-51"}, "exit_code": 0, "verdict": "SLICE PASS"}
    ev.update(over.pop("evidence", {}))  # type: ignore[arg-type]
    doc = {"wo": "WO-51", "slice": "WO-51", "role": "implementer", "cause": "implementer", "base": "wo51-base",
           "started": "2026-10-19T04:00:00Z", "passed": True, "gates": [], "evidence": ev}
    doc.update(over)
    return doc


def write_artifact(p: Path, doc: dict | str, rel: str = RUN) -> None:
    f = p / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(doc if isinstance(doc, str) else json.dumps(doc, ensure_ascii=False), encoding="utf-8", newline="\n")


def clear_runs(p: Path) -> None:
    d = p / "reports" / "runs"
    if d.is_symlink() or d.is_file():
        d.unlink()
    elif d.exists():
        shutil.rmtree(d)


def ready(base: Path, name: str) -> tuple[Path, str]:
    """D 조건을 모두 갖추고 구현 커밋까지 한 프로젝트. 반환: (경로, 구현 커밋)."""
    p = make_project(base, name)
    commit(p, ".gitignore", "reports/runs/\nreports/gate_report.json\n", "ignore run artifacts")
    commit(p, "config/slices.toml", SLICES, "slices")
    lock = commit(p, "config/test_lock.json", "{}", "lock")
    git(p, "tag", "-a", "wo51-base", "-m", "base", lock)
    impl = commit(p, "src/a.py", "x = 1\n", "impl")
    return p, impl


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail))

    base = Path(tempfile.mkdtemp(prefix="h104-"))
    try:
        p, impl = ready(base, "close")
        ev = [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, run_file=RUN)]

        def close() -> tuple[int, dict, str]:
            return step(p, "--check", "close")

        def c1(doc: dict) -> bool:
            return "C1" in codes(doc)

        # 정상 통제: 맞는 산출물이 있으면 지금처럼 통과
        put_events(p, ev)
        clear_runs(p)
        write_artifact(p, artifact(impl))
        rc, d, out = close()
        case("G01 이벤트와 맞는 추적되지 않은 산출물 → 종료 0", rc == 0 and not d.get("blockers"), out)
        clear_runs(p)
        write_artifact(p, artifact(impl, evidence={"scope": "full", "verdict": "ALL PASS"}))
        rc, d, out = close()
        case("G02 scope full 산출물 → 종료 0", rc == 0 and not d.get("blockers"), out)

        # 재현된 위조: 이벤트만 있고 산출물 없음
        clear_runs(p)
        rc, d, out = close()
        case("E01 산출물 파일 없음 (이벤트 줄만 위조) → C1", rc == 1 and c1(d), f"{rc} {codes(d)} {out}")
        msg = " ".join(str(b) for b in d.get("blockers", []) if str(b).startswith("C1"))
        case("E02 산출물 때문에 막힐 때 막힘 문자열에 '판정 실행 산출물'", "판정 실행 산출물" in msg, msg[:200])

        # 내용 불일치 (V4 · V5): 하나씩만 어긋나게
        bad = {
            "E03 passed false": artifact(impl, passed=False),
            "E04 role test_author": artifact(impl, role="test_author"),
            "E05 wo 다름": artifact(impl, wo="WO-OTHER"),
            "E06 slice 다름": artifact(impl, slice="OTHER"),
            "E07 target_sha 다름": artifact(impl, evidence={"target_sha": "1" * 40}),
            "E08 scope 다른 슬라이스": artifact(impl, evidence={"scope": {"slice": "OTHER"}}),
            "E09 scope only (자체 점검)": artifact(impl, evidence={"scope": {"only": ["G1"]}}),
            "E10 dirty true": artifact(impl, evidence={"dirty": True}),
            "E11 exit_code 1": artifact(impl, evidence={"exit_code": 1}),
            "E12 exit_code 문자열 '0'": artifact(impl, evidence={"exit_code": "0"}),
            "E13 schema 2": artifact(impl, evidence={"schema": 2}),
            "E14 dirty 문자열 'false'": artifact(impl, evidence={"dirty": "false"}),
        }
        got = {}
        for name, doc in bad.items():
            put_events(p, ev)
            clear_runs(p)
            write_artifact(p, doc)
            rc, d, _ = close()
            got[name] = rc == 1 and c1(d)
        case("E03-E14 산출물 내용이 하나라도 어긋나면 → C1 (12가지)", all(got.values()),
             str({k: v for k, v in got.items() if not v}))

        # evidence 없음 · 깨진 JSON · JSON 배열: 오류 종료 없이 C1
        odd = {"E15 evidence 없음": json.dumps({k: v for k, v in artifact(impl).items() if k != "evidence"}),
               "E16 깨진 JSON": "{not json", "E17 JSON 배열": "[]"}
        got = {}
        for name, text in odd.items():
            put_events(p, ev)
            clear_runs(p)
            write_artifact(p, text)
            rc, d, out = close()
            got[name] = (rc == 1 and c1(d) and "Traceback" not in out, rc)
        case("E15-E17 산출물 형식이 깨져도 추적 없이 종료 1 · C1", all(v[0] for v in got.values()), str(got))

        # V1: run_file 경로 형식
        paths = {"E18 하위 폴더": "reports/runs/sub/x.json", "E19 ..": "reports/runs/../runs/x.json",
                 "E20 runs 밖": "reports/x.json", "E21 역슬래시": "reports\\runs\\x.json",
                 "E22 확장자 다름": "reports/runs/x.txt", "E23 비어 있음": "", "E24 문자열 아님": 7}
        got = {}
        for name, rel in paths.items():
            put_events(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, run_file=rel)])
            clear_runs(p)
            if isinstance(rel, str) and rel and "\\" not in rel:
                write_artifact(p, artifact(impl), rel)  # 경로에 진짜 산출물을 둬도 형식 위반이면 막는다
            rc, d, _ = close()
            got[name] = rc == 1 and c1(d)
        case("E18-E24 run_file 형식 위반 → C1 (산출물이 그 자리에 있어도)", all(got.values()),
             str({k: v for k, v in got.items() if not v}))
        put_events(p, [cls(), review(T1), H3, LOCK, USAGE, {k: v for k, v in verdict(T4, impl).items() if k != "run_file"}])
        clear_runs(p)
        write_artifact(p, artifact(impl))
        rc, d, _ = close()
        case("E25 이벤트에 run_file 없음 → C1", rc == 1 and c1(d), f"{rc} {codes(d)}")

        # V3: git 에 추적된 산출물 (diff 로 들어온 것)
        q, impl_q = ready(base, "tracked")
        ev_q = [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl_q, run_file=RUN)]
        write_artifact(q, artifact(impl_q))
        git(q, "add", "-f", RUN)
        git(q, "commit", "-qm", "implementer: forged run artifact")
        put_events(q, ev_q)
        rc, d, out = step(q, "--check", "close")
        case("E26 커밋된(추적된) 산출물 → C1", rc == 1 and c1(d), f"{rc} {codes(d)} {out}")
        git(q, "rm", "-q", "--cached", RUN)
        git(q, "commit", "-qm", "untrack")
        write_artifact(q, artifact(impl_q))
        git(q, "add", "-f", RUN)  # 색인에만 올림
        rc, d, _ = step(q, "--check", "close")
        case("E27 색인에만 올라간 산출물 → C1", rc == 1 and c1(d), f"{rc} {codes(d)}")

        # V2: 심볼릭 링크 산출물 (만들 수 없는 환경이면 SKIP 으로 남긴다)
        put_events(p, ev)
        clear_runs(p)
        real = p / "reports" / "elsewhere.json"
        real.write_text(json.dumps(artifact(impl)), encoding="utf-8", newline="\n")
        (p / "reports" / "runs").mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(real, p / RUN)
            linked = True
        except OSError:
            linked = False
        if linked:
            rc, d, _ = close()
            case("E28 산출물이 심볼릭 링크 → C1", rc == 1 and c1(d), f"{rc} {codes(d)}")
        else:
            print("SKIP E28 심볼릭 링크를 만들 수 없는 환경")
        real.unlink()

        # 기존 C1 조건 유지: 산출물이 맞아도 target_sha 가 HEAD 조상이 아니면 막힘
        other = "0" * 40
        put_events(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, other, run_file=RUN)])
        clear_runs(p)
        write_artifact(p, artifact(other))
        rc, d, _ = close()
        case("E29 산출물 · 이벤트가 서로 맞아도 HEAD 조상이 아닌 커밋 → C1 (기존 조건 유지)", rc == 1 and c1(d), f"{codes(d)}")

        # 마지막 판정 실행만 본다: 진짜 통과 뒤에 위조 줄이 붙으면 위조 줄의 산출물을 요구
        put_events(p, ev + [verdict("2026-10-19T05:00:00Z", impl, run_file="reports/runs/forged.json")])
        clear_runs(p)
        write_artifact(p, artifact(impl))
        rc, d, _ = close()
        case("E30 진짜 판정 뒤에 산출물 없는 판정 줄이 붙음 → C1 (마지막 판정 기준)", rc == 1 and c1(d), f"{codes(d)}")

        # 사전 검토 1회차 보강
        def rejects(doc: dict | str, evs: list[dict] | None = None) -> bool:
            put_events(p, evs or ev)
            clear_runs(p)
            write_artifact(p, doc)
            rc_, d_, out_ = close()
            return rc_ == 1 and c1(d_) and "Traceback" not in out_

        types = {"schema True": {"evidence": {"schema": True}}, "schema 1.0": {"evidence": {"schema": 1.0}},
                 "schema '1'": {"evidence": {"schema": "1"}}, "exit_code False": {"evidence": {"exit_code": False}},
                 "exit_code 0.0": {"evidence": {"exit_code": 0.0}}, "passed 1": {"passed": 1},
                 "passed 'true'": {"passed": "true"}, "dirty 0": {"evidence": {"dirty": 0}}}
        got = {k: rejects(artifact(impl, **v)) for k, v in types.items()}
        case("E31 타입만 다른 값 8가지 → C1", all(got.values()), str([k for k, v in got.items() if not v]))

        good = artifact(impl)
        missing = {}
        for k in ("role", "wo", "slice", "passed"):
            missing[k] = rejects({x: y for x, y in good.items() if x != k})
        for k in ("schema", "target_sha", "scope", "dirty", "exit_code"):
            missing[f"evidence.{k}"] = rejects({**good, "evidence": {x: y for x, y in good["evidence"].items() if x != k}})
        case("E32 필수 필드 하나씩 빠짐 9가지 → C1", all(missing.values()), str([k for k, v in missing.items() if not v]))

        shapes = {"evidence null": json.dumps({**good, "evidence": None}),
                  "evidence []": json.dumps({**good, "evidence": []}),
                  "evidence 7": json.dumps({**good, "evidence": 7}),
                  "evidence 'x'": json.dumps({**good, "evidence": "x"}),
                  "top null": "null", "top 'x'": '"x"', "top 7": "7",
                  "BOM": "﻿" + json.dumps(good)}
        got = {k: rejects(v) for k, v in shapes.items()}
        case("E33 구조가 다른 사본 8가지 (BOM 포함) → C1 · 추적 없음", all(got.values()),
             str([k for k, v in got.items() if not v]))

        # 금지된 경로 표기가 실제로 있는 파일을 가리켜도 거부
        plain = "reports/runs/x.json"
        notations = {"절대 경로": str((p / plain).resolve()), "역슬래시": plain.replace("/", "\\")}
        got = {}
        for name, rel in notations.items():
            put_events(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, run_file=rel)])
            clear_runs(p)
            write_artifact(p, artifact(impl), plain)
            rc, d, _ = close()
            got[name] = rc == 1 and c1(d)
        case("E34 실제 파일을 가리키는 절대 경로 · 역슬래시 표기 → C1", all(got.values()),
             str([k for k, v in got.items() if not v]))

        # HEAD 에만 추적된 사본 (색인에서는 빠짐)
        h, impl_h = ready(base, "headonly")
        write_artifact(h, artifact(impl_h))
        git(h, "add", "-f", RUN)
        git(h, "commit", "-qm", "track run artifact")
        git(h, "rm", "-q", "--cached", RUN)
        put_events(h, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl_h, run_file=RUN)])
        rc, d, _ = step(h, "--check", "close")
        case("E35 HEAD 에만 추적된 사본 → C1", rc == 1 and c1(d), f"{rc} {codes(d)}")

        # 저장소에 있지만 HEAD 의 조상이 아닌 커밋
        git(p, "checkout", "-q", "-b", "side")
        side = commit(p, "src/side.py", "y = 2\n", "side")
        git(p, "checkout", "-q", "main")
        rc_ok = rejects(artifact(side), [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, side, run_file=RUN)])
        case("E36 존재하지만 조상이 아닌 커밋의 판정 → C1", rc_ok, "")

        # 이벤트는 실패인데 사본은 통과
        case("E37 이벤트 passed false · 사본 통과 → C1",
             rejects(artifact(impl), [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, passed=False, run_file=RUN)]), "")

        # 산출물 자리에 디렉터리
        put_events(p, ev)
        clear_runs(p)
        (p / RUN).mkdir(parents=True)
        rc, d, out = close()
        case("E38 산출물 자리에 디렉터리 → C1 · 추적 없음", rc == 1 and c1(d) and "Traceback" not in out, f"{rc} {codes(d)}")
        clear_runs(p)

        # 정상 통제: 한글 파일 이름
        ko = "reports/runs/판정-실행.json"
        put_events(p, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, run_file=ko)])
        clear_runs(p)
        write_artifact(p, artifact(impl), ko)
        rc, d, out = close()
        case("G03 한글이 든 산출물 이름 → 종료 0", rc == 0 and not d.get("blockers"), out)

        # 정상 통제: 판정 대상이 아닌 실행이 뒤에 붙어도 마지막 대상 판정을 본다
        later = [verdict("2026-10-19T05:00:00Z", impl, only=["G1"], purpose="self_check", run_file="reports/runs/a.json"),
                 verdict("2026-10-19T05:01:00Z", impl, role="test_author", run_file="reports/runs/b.json"),
                 verdict("2026-10-19T05:02:00Z", impl, wo="WO-OTHER", run_file="reports/runs/c.json"),
                 verdict("2026-10-19T05:03:00Z", impl, slice="OTHER", run_file="reports/runs/d.json")]
        put_events(p, ev + later)
        clear_runs(p)
        write_artifact(p, artifact(impl))
        rc, d, out = close()
        case("G04 뒤에 붙은 자체 점검 · 다른 역할 · 다른 WO · 다른 슬라이스 실행 (사본 없음) → 종료 0",
             rc == 0 and not d.get("blockers"), out)

        # 정상 통제: purpose 가 없고 only 가 빈 기존 형식의 판정 기록
        old = {k: v for k, v in verdict(T4, impl, run_file=RUN).items() if k != "purpose"}
        put_events(p, [cls(), review(T1), H3, LOCK, USAGE, old])
        clear_runs(p)
        write_artifact(p, artifact(impl))
        rc, d, out = close()
        case("G05 purpose 없는 기존 판정 기록 + 맞는 사본 → 종료 0", rc == 0 and not d.get("blockers"), out)

        # 막힘 이유가 원인을 구별한다
        def c1_text(doc: dict) -> str:
            return " ".join(str(b) for b in doc.get("blockers", []) if str(b).startswith("C1"))

        put_events(p, ev)
        clear_runs(p)
        why_missing = c1_text(close()[1])
        write_artifact(p, artifact(impl, passed=False))
        why_field = c1_text(close()[1])
        why_tracked = c1_text(step(q, "--check", "close")[1])
        case("E39 막힘 이유: 파일 없음은 '없', 필드 불일치는 필드 이름, 추적은 '추적'",
             "없" in why_missing and "passed" in why_field and "추적" in why_tracked,
             f"{why_missing[:80]} | {why_field[:80]} | {why_tracked[:80]}")

        # 거부할 때 아무것도 바꾸지 않는다
        def state(r: Path) -> tuple:
            runs = sorted((f.relative_to(r).as_posix(), f.read_bytes()) for f in (r / "reports" / "runs").rglob("*")
                          if f.is_file()) if (r / "reports" / "runs").exists() else []
            return ((r / "reports" / "events.jsonl").read_bytes(), tuple(runs), git(r, "rev-parse", "HEAD"),
                    git(r, "status", "--porcelain"), git(r, "tag", "-l"))

        kept = {}
        put_events(p, ev)
        clear_runs(p)
        before = state(p)
        close()
        kept["파일 없음"] = state(p) == before
        write_artifact(p, "{not json")
        before = state(p)
        close()
        kept["깨진 JSON"] = state(p) == before
        before = state(q)
        step(q, "--check", "close")
        kept["추적된 사본"] = state(q) == before
        case("E40 거부해도 이벤트 · 사본 · HEAD · 색인 · 태그 그대로", all(kept.values()),
             str([k for k, v in kept.items() if not v]))

        # 관리형 실행: 묶음이 맞으면 dirty true 허용, 어긋나면 거부
        bind = {"execution_id": "run_1_WO-51_implementer", "candidate_digest": "a" * 64}
        bound_ev = [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, run_file=RUN, **bind)]
        put_events(p, bound_ev)
        clear_runs(p)
        write_artifact(p, artifact(impl, evidence={"dirty": True, **bind}))
        rc, d, out = close()
        case("G06 관리형 실행 사본 (dirty true · execution_id · candidate_digest 가 이벤트와 같음) → 종료 0",
             rc == 0 and not d.get("blockers"), out)
        off = {"execution_id 다름": {"evidence": {"dirty": True, **bind, "execution_id": "run_2"}},
               "candidate_digest 다름": {"evidence": {"dirty": True, **bind, "candidate_digest": "b" * 64}},
               "execution_id 없음": {"evidence": {"dirty": True, "candidate_digest": bind["candidate_digest"]}},
               "candidate_digest 빈 문자열": {"evidence": {"dirty": True, **bind, "candidate_digest": ""}}}
        got = {k: rejects(artifact(impl, **v), bound_ev) for k, v in off.items()}
        case("E41 dirty true 인데 묶음이 어긋남 4가지 → C1", all(got.values()), str([k for k, v in got.items() if not v]))
        unbound = [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, run_file=RUN)]
        case("E42 이벤트에 묶음이 없는데 사본만 dirty true · 묶음 있음 → C1",
             rejects(artifact(impl, evidence={"dirty": True, **bind}), unbound), "")

        # 사전 검토 2회차 보강 (R12-R15)
        same_bad = {}
        for field in ("execution_id", "candidate_digest"):
            for label, val in (("''", ""), ("null", None), ("7", 7), ("[]", [])):
                b2 = {**bind, field: val}
                evs2 = [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, run_file=RUN, **b2)]
                same_bad[f"{field} {label}"] = rejects(artifact(impl, evidence={"dirty": True, **b2}), evs2)
        case("E43 묶음 필드가 양쪽 똑같이 빈 문자열 · null · 숫자 · 배열 (8가지) → C1", all(same_bad.values()),
             str([k for k, v in same_bad.items() if not v]))
        others = {"passed false": {"passed": False},
                  "target_sha 다름": {"evidence": {"dirty": True, **bind, "target_sha": "1" * 40}},
                  "scope 다른 슬라이스": {"evidence": {"dirty": True, **bind, "scope": {"slice": "OTHER"}}},
                  "exit_code 1": {"evidence": {"dirty": True, **bind, "exit_code": 1}}}
        got = {}
        for k, v in others.items():
            doc = artifact(impl, **v)
            if "evidence" not in v:
                doc["evidence"].update({"dirty": True, **bind})
            got[k] = rejects(doc, bound_ev)
        case("E44 묶음이 맞아도 다른 조건이 어긋나면 (4가지) → C1", all(got.values()),
             str([k for k, v in got.items() if not v]))
        put_events(p, bound_ev)
        clear_runs(p)
        write_artifact(p, artifact(impl, evidence={"dirty": True, **bind, "scope": "full", "verdict": "ALL PASS"}))
        rc, d, out = close()
        case("G07 관리형 실행 · scope full · 묶음 일치 → 종료 0", rc == 0 and not d.get("blockers"), out)
        kept = {}
        for name, (doc, evs3) in {"묶음 어긋남": (artifact(impl, evidence={"dirty": True, **bind, "execution_id": "run_2"}), bound_ev),
                                   "이벤트 묶음 없음": (artifact(impl, evidence={"dirty": True, **bind}), unbound)}.items():
            put_events(p, evs3)
            clear_runs(p)
            write_artifact(p, doc)
            before = state(p)
            close()
            kept[name] = state(p) == before
        case("E45 묶음 거부 경로에서도 이벤트 · 사본 · HEAD · 색인 · 태그 그대로", all(kept.values()),
             str([k for k, v in kept.items() if not v]))

        # 경계 사례 설계 보강 (B02): 생성기가 쓰는 전체 판정 모양
        full_ev = [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl, run_file=RUN, slice=None)]
        put_events(p, full_ev)
        clear_runs(p)
        write_artifact(p, artifact(impl, slice=None, evidence={"scope": "full", "verdict": "ALL PASS"}))
        rc, d, out = close()
        case("G08 전체 판정 사본 (slice null · scope full) → 종료 0", rc == 0 and not d.get("blockers"), out)
        case("E49 slice null 인데 scope 가 슬라이스 객체 → C1",
             rejects(artifact(impl, slice=None), full_ev), "")
        full_ok = {"scope": "full", "verdict": "ALL PASS"}
        full_off = {"passed false": artifact(impl, slice=None, passed=False, evidence=full_ok),
                    "wo 다름": artifact(impl, slice=None, wo="WO-99", evidence=full_ok),
                    "target_sha 다름": artifact(impl, slice=None, evidence={**full_ok, "target_sha": "1" * 40}),
                    "exit_code 1": artifact(impl, slice=None, evidence={**full_ok, "exit_code": 1}),
                    "role 다름": artifact(impl, slice=None, role="test_author", evidence=full_ok),
                    "schema 2": artifact(impl, slice=None, evidence={**full_ok, "schema": 2}),
                    "schema True": artifact(impl, slice=None, evidence={**full_ok, "schema": True}),
                    "묶음 없는 dirty true": artifact(impl, slice=None, evidence={**full_ok, "dirty": True})}
        got = {k: rejects(v, full_ev) for k, v in full_off.items()}
        case("E50 전체 판정 사본도 다른 조건이 어긋나면 (8가지) → C1", all(got.values()),
             str([k for k, v in got.items() if not v]))

        # 경계 사례 설계 보강 (B04): reports/runs 가 디렉터리 링크, 그 뒤 실제 파일은 추적됨
        q4, impl4 = ready(base, "dirlink")
        arch = q4 / "reports" / "archive"
        write_artifact(q4, artifact(impl4), "reports/archive/x.json")
        git(q4, "add", "-f", "reports/archive/x.json")
        git(q4, "commit", "-qm", "archive")
        clear_runs(q4)
        try:
            os.symlink(arch, q4 / "reports" / "runs", target_is_directory=True)
            dlinked = True
        except OSError:
            dlinked = False
        if dlinked:
            link_ev = [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl4, run_file="reports/runs/x.json")]
            put_events(q4, link_ev)
            rc, d, _ = step(q4, "--check", "close")
            linked_res = {"runs 링크 · 추적된 대상": rc == 1 and c1(d)}
            write_artifact(q4, artifact(impl4), "reports/archive/y.json")  # 추적되지 않은 대상
            put_events(q4, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl4, run_file="reports/runs/y.json")])
            def link_state(r: Path, target: Path) -> tuple:
                return (target.read_bytes(), git(r, "rev-parse", "HEAD"), (r / ".git" / "index").read_bytes())

            y = q4 / "reports" / "archive" / "y.json"
            before_link = link_state(q4, y)
            rc, d, _ = step(q4, "--check", "close")
            linked_res["runs 링크 · 추적되지 않은 대상"] = rc == 1 and c1(d)
            kept = {"runs 링크": (q4 / "reports" / "runs").is_symlink() and link_state(q4, y) == before_link}
            # reports 자체가 링크 (추적되지 않은 대상)
            q7, impl7 = ready(base, "replink")
            shutil.move(str(q7 / "reports"), str(q7 / "reports_real"))
            os.symlink(q7 / "reports_real", q7 / "reports", target_is_directory=True)
            put_events(q7, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl7, run_file=RUN)])
            clear_runs(q7)
            write_artifact(q7, artifact(impl7))
            before7 = link_state(q7, q7 / RUN)
            rc, d, _ = step(q7, "--check", "close")
            linked_res["reports 링크 · 추적되지 않은 대상"] = rc == 1 and c1(d)
            kept["reports 링크"] = (q7 / "reports").is_symlink() and link_state(q7, q7 / RUN) == before7
            case("E46 reports/runs 또는 reports 가 링크 (추적 · 비추적 대상 3가지) → C1", all(linked_res.values()),
                 str([k for k, v in linked_res.items() if not v]))
            case("E51 링크 거부 경로에서 링크 · 대상 파일 · HEAD · 색인 바이트 그대로 (두 위치)", all(kept.values()),
                 str([k for k, v in kept.items() if not v]))
        else:
            print("SKIP E46 디렉터리 링크를 만들 수 없는 환경")

        # 경계 사례 설계 보강 (B05): 철자만 다른 경로로 추적된 파일을 가리킴 (대소문자 무시 파일 시스템)
        q5, impl5 = ready(base, "casefold")
        probe = q5 / "reports" / "CaseProbe"
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("x", encoding="utf-8")
        insensitive = (q5 / "reports" / "caseprobe").exists()
        probe.unlink()
        if insensitive:
            alias = {}
            for mode in ("색인", "HEAD 만"):
                up = "reports/runs/Proof.json"
                clear_runs(q5)
                write_artifact(q5, artifact(impl5), up)
                git(q5, "add", "-f", up)
                if mode == "HEAD 만":
                    git(q5, "commit", "-qm", "track")
                    git(q5, "rm", "-q", "--cached", up)
                    write_artifact(q5, artifact(impl5), up)
                put_events(q5, [cls(), review(T1), H3, LOCK, USAGE,
                                verdict(T4, impl5, run_file="reports/runs/proof.json")])
                rc, d, _ = step(q5, "--check", "close")
                alias[mode] = rc == 1 and c1(d)
                git(q5, "reset", "-q", "--hard", impl5)
            # 폴더 철자만 다른 추적 항목 (색인 항목을 직접 만든다)
            for mode in ("폴더 색인", "폴더 HEAD 만"):
                clear_runs(q5)
                write_artifact(q5, artifact(impl5), "reports/runs/proof.json")
                blob = git(q5, "hash-object", "-w", "reports/runs/proof.json")
                git(q5, "update-index", "--add", "--cacheinfo", f"100644,{blob},Reports/Runs/proof.json")
                if mode == "폴더 HEAD 만":
                    git(q5, "commit", "-qm", "track upper")
                    git(q5, "rm", "-q", "--cached", "Reports/Runs/proof.json")
                    write_artifact(q5, artifact(impl5), "reports/runs/proof.json")
                put_events(q5, [cls(), review(T1), H3, LOCK, USAGE,
                                verdict(T4, impl5, run_file="reports/runs/proof.json")])
                rc, d, _ = step(q5, "--check", "close")
                alias[mode] = rc == 1 and c1(d)
                git(q5, "reset", "-q", "--hard", impl5)
            case("E47 철자만 다른 경로로 추적된 사본 (파일 · 폴더 × 색인 · HEAD 만) → C1", all(alias.values()),
                 str([k for k, v in alias.items() if not v]))
        else:
            print("SKIP E47 대소문자를 구분하는 파일 시스템")
            # 대소문자를 구분하는 곳에서는 서로 다른 두 파일이다: 추적되지 않은 쪽을 가리키면 통과
            clear_runs(q5)
            write_artifact(q5, artifact(impl5), "reports/runs/Proof.json")
            git(q5, "add", "-f", "reports/runs/Proof.json")
            git(q5, "commit", "-qm", "track upper")
            write_artifact(q5, artifact(impl5), "reports/runs/proof.json")
            put_events(q5, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl5, run_file="reports/runs/proof.json")])
            rc, d, out = step(q5, "--check", "close")
            case("G09 대소문자 구분 파일 시스템: 철자가 다른 별개 비추적 사본 → 종료 0",
                 rc == 0 and not d.get("blockers"), out)

        # 경계 사례 설계 보강 (B06): 추적 여부를 git 에서 읽지 못하면 막는다
        q6, impl6 = ready(base, "badindex")
        put_events(q6, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl6, run_file=RUN)])
        write_artifact(q6, artifact(impl6))
        (q6 / ".git" / "index").write_bytes(b"broken")
        rc, d, out = step(q6, "--check", "close")
        bad_read = {"색인": rc == 1 and c1(d) and "Traceback" not in out}
        case("E52 색인 읽기 실패로 거부해도 색인 바이트 그대로", (q6 / ".git" / "index").read_bytes() == b"broken", "")
        # HEAD 의 트리를 읽지 못함 (커밋은 남고 트리 개체만 없음, 색인은 정상)
        q8, impl8 = ready(base, "badtree")
        put_events(q8, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl8, run_file=RUN)])
        write_artifact(q8, artifact(impl8))
        tree = git(q8, "rev-parse", "HEAD^{tree}")
        tree_obj = q8 / ".git" / "objects" / tree[:2] / tree[2:]
        os.chmod(tree_obj, 0o644)  # git 개체 파일은 읽기 전용
        tree_obj.unlink()
        before8 = ((q8 / RUN).read_bytes(), (q8 / ".git" / "index").read_bytes(),
                   (q8 / ".git" / "refs" / "heads").stat().st_mtime_ns, (q8 / "reports" / "events.jsonl").read_bytes())
        rc, d, out = step(q8, "--check", "close")
        bad_read["HEAD 트리"] = rc == 1 and c1(d) and "Traceback" not in out
        after8 = ((q8 / RUN).read_bytes(), (q8 / ".git" / "index").read_bytes(),
                  (q8 / ".git" / "refs" / "heads").stat().st_mtime_ns, (q8 / "reports" / "events.jsonl").read_bytes())
        case("E53 HEAD 트리 읽기 실패로 거부해도 사본 · 색인 · 브랜치 · 이벤트 그대로", before8 == after8, "")

        # 리드 판정 보강: git 이 따옴표로 감싸 출력하는 이름(따옴표 · 탭)으로 추적된 사본
        q9, impl9 = ready(base, "quoted")
        special = {"따옴표": 'reports/runs/a"b.json', "탭": "reports/runs/a\tb.json", "줄바꿈": "reports/runs/a\nb.json"}
        try:
            for rel in special.values():
                write_artifact(q9, artifact(impl9), rel)
            makeable = True
        except OSError:
            makeable = False
        if makeable:
            # 정상 통제: 같은 특수 이름이라도 추적되지 않은 사본이면 통과
            plain = {}
            for label, rel in special.items():
                clear_runs(q9)
                write_artifact(q9, artifact(impl9), rel)
                put_events(q9, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl9, run_file=rel)])
                rc, d, _ = step(q9, "--check", "close")
                plain[label] = rc == 0 and not d.get("blockers")
            case("G10 따옴표 · 탭 · 줄바꿈이 든 이름의 추적되지 않은 사본 → 종료 0", all(plain.values()),
                 str([k for k, v in plain.items() if not v]))

            def raw_state(r: Path, rel: str) -> tuple:
                return ((r / ".git" / "index").read_bytes(), (r / rel).read_bytes(),
                        (r / "reports" / "events.jsonl").read_bytes(), git(r, "rev-parse", "HEAD"), git(r, "tag", "-l"))

            quoted = {}
            kept_q = {}
            for label, rel in special.items():
                for mode in ("색인", "HEAD 만"):
                    clear_runs(q9)
                    write_artifact(q9, artifact(impl9), rel)
                    git(q9, "add", "-f", "--", rel)
                    if mode == "HEAD 만":
                        git(q9, "commit", "-qm", "track special")
                        git(q9, "rm", "-q", "--cached", "--", rel)
                        write_artifact(q9, artifact(impl9), rel)
                    put_events(q9, [cls(), review(T1), H3, LOCK, USAGE, verdict(T4, impl9, run_file=rel)])
                    before_q = raw_state(q9, rel)
                    rc, d, _ = step(q9, "--check", "close")
                    quoted[f"{label} {mode}"] = rc == 1 and c1(d)
                    kept_q[f"{label} {mode}"] = raw_state(q9, rel) == before_q
                    git(q9, "reset", "-q", "--hard", impl9)
            case("E54 따옴표 · 탭 · 줄바꿈이 든 이름으로 추적된 사본 (색인 · HEAD 만) → C1", all(quoted.values()),
                 str([k for k, v in quoted.items() if not v]))
            case("E55 E54 거부 뒤 색인 · 사본 · 이벤트 · HEAD · 태그 그대로", all(kept_q.values()),
                 str([k for k, v in kept_q.items() if not v]))
        else:
            print("SKIP G10 · E54 · E55 따옴표 · 탭 · 줄바꿈이 든 파일 이름을 만들 수 없는 환경")
        case("E48 추적 여부를 git 에서 읽지 못함 (색인 · HEAD 트리) → C1 · 추적 없음", all(bad_read.values()),
             str([k for k, v in bad_read.items() if not v]))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    failed = [r for r in results if not r[1]]
    for name, good, detail in results:
        print(f"{'OK ' if good else 'BAD'} {name}" + (f"  [{detail}]" if not good and detail else ""))
    print(f"\n{len(results) - len(failed)}/{len(results)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
