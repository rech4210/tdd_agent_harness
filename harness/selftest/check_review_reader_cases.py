"""하네스 자기 검사: 검토 결과 읽기 — 출처 대조(PV1 · GW1)가 쓰는 부분만 (WO-H185, WO-H190 축소).

scripts/review_reader.py 의 _verdict · _finding_ids · has_header_evidence 를 순수 호출한다.
결과 파일의 표 서식 · 열 요건 검사는 하지 않는다(정책 + 묶음 끝 외부 검토). 파일·프로세스·외부 CLI 없음.

사용: python harness/selftest/check_review_reader_cases.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

if not (ROOT / "scripts" / "review_reader.py").is_file():  # noqa: E402
    print("SKIP check_review_reader_cases: scripts/review_reader.py absent (private-only test)")
    sys.exit(0)

import review_reader as rr  # noqa: E402

HEAD = "# REVIEW\n\n- 검토자 모델: claude-sonnet-5-5\n- 실행 증거: codex rollout-x.jsonl\n- 판정 결과: **PASS**\n\n"
OLD_COLS = "| ID | 제안 등급 | 계약 줄 또는 범위 | 재현 | 주장 ↔ 증거 | 범위 안/밖 |\n|:---|:---|:---|:---|:---|:---|\n"
ROWS = "| R2-01 | 차단 | SPEC §1 | 명령 | `a.py:1` | 범위 안 |\n| R2-02 | 수정 | SPEC §2 | 없음 | `a.py:2` | 범위 안 |\n"
PRIOR = (
    "## 직전 라운드 처리표\n\n"
    "| 지적 ID | 직전 제안 | 직전 최종 | 조치 | 근거(반증 등) | 재검토 확인 내용 |\n"
    "|:---|:---|:---|:---|:---|:---|\n"
    "| R1-01 | 차단 | 수정 | 고침 | `check.py:1` | 해결 확인 |\n\n"
)

passed = 0
failed = 0


def case(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        print(f"FAIL {name}\n     {detail}")


def main() -> int:
    ids = rr._finding_ids(HEAD + OLD_COLS + ROWS)
    case("R1 지적표의 지적 ID 읽기", ids == {"R2-01", "R2-02"}, str(ids))
    ids = rr._finding_ids(HEAD + PRIOR + OLD_COLS + ROWS)
    case("R2 직전 라운드 처리표가 앞에 있어도 현 지적표의 ID 만 읽는다", ids == {"R2-01", "R2-02"}, str(ids))
    ids = rr._finding_ids(HEAD + "지적 없음.\n\n```\n" + OLD_COLS + ROWS + "```\n")
    case("R3 코드 울타리 안 예제 표는 지적표로 읽지 않는다", ids == set(), str(ids))
    case("V1 판정 읽기 — 장식 · 라벨 무관", rr._verdict(HEAD) == "PASS", str(rr._verdict(HEAD)))
    case("V2 코드 울타리 안 '판정:' 은 무시", rr._verdict("# R\n\n```\n판정: PASS\n```\n") is None,
         str(rr._verdict("# R\n\n```\n판정: PASS\n```\n")))
    case("E1 머리말의 실행 증거 줄 인식", rr.has_header_evidence(HEAD))
    case("E2 증거 줄이 없거나 본문 울타리 안 예시뿐이면 없음", not rr.has_header_evidence(
        "# R\n\n- 판정 결과: **PASS**\n\n본문\n\n```\n- 실행 증거: 예제\n```\n"))
    case("E3 BOM 이 있어도 증거 줄 인식", rr.has_header_evidence("﻿" + HEAD))

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
