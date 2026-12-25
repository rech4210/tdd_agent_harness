# 테스트 의미 판정

테스트 수나 줄 수가 늘어나는 것과 결함 검출력이 높아지는 것은 다르다. 하네스는 다섯 가지 장치로 테스트의 의미를 기록하고 사람이 근거를 보고 정리 · 입장을 판단할 수 있게 한다.

## 1. 테스트별 변이 검출 집합과 비용 저장

변이 도구는 기본적으로 변이마다 첫 실패 테스트에서 멈추므로, 테스트별 단독 검출 변이를 얻으려면 관련 테스트를 변이마다 따로 돌려야 한다. 전체(릴리스) 게이트나 슬라이스 일상 판정 시간을 늘리지 않기 위해 두 단계로 나누어 측정하고 `reports/test_mutation.json` 에 저장한다:

- **슬라이스 기본(`--slice <ID>` 또는 `--admission-base`)**: `mode: "admission_focus"` 단축 측정을 수행한다. 신규 테스트가 연관되지 않은 변이는 건너뛰고(0회), 기존·신규 테스트가 함께 연관된 변이는 기존 연관 테스트 묶음을 1회 배치(`pytest -x`)로 먼저 확인해 기존 테스트가 잡으면 신규 테스트 재실행을 생략한다. 기존 테스트 묶음을 생존한 변이만 신규 테스트별로 개별 측정해 `novel_mutants` 를 정확히 산출한다.
- **명시적 전수 감사(`--per-test-mutation`)**: `mode: "full"` 전수 행렬 측정을 수행해 모든 테스트의 단독 검출 변이(`solo`) · `zero_solo_candidates` · `removal_loss` 를 계산한다.

```bash
python harness/run_gates.py --role implementer --base <기준> --slice WO-01
python harness/run_gates.py --role implementer --base <기준> --only G6 --per-test-mutation
```

- 등가 규칙(`equivalent_rules`)으로 제외된 변이는 `excluded_mutants` 로 분리되어 단독 검출과 제거 손실 계산에 섞이지 않는다.
- 슬라이스도 `--per-test-mutation` 도 없는 전체 게이트는 빠른 변이 판정만 수행하며 지난 `reports/test_mutation.json` 을 지운다.

## 2. 단독 변이 0 후보와 제거 손실 비교

단독 검출 변이(`solo`)가 0개라고 바로 지우면, 서로 다른 두 테스트가 같은 변이를 함께 잡고 있을 때 둘 다 후보가 되어 모두 지웠을 때 변이를 놓치게 된다. 하네스는 단독 0 테스트를 자동 삭제하거나 게이트 실패로 삼지 않고 **정리 후보로만 보고**한다.

```bash
python harness/test_meaning.py candidates --report reports/test_mutation.json
python harness/test_meaning.py candidates --report reports/test_mutation.json --drop tests/unit/test_a.py::test_dup1,tests/unit/test_a.py::test_dup2
```

- `at_risk_if_all_candidates_dropped` / `drop_all_candidates_lost`: 후보를 모두 지웠을 때 새로 생존하는 공동 검출 변이.
- `safe_drop_subset`: 변이 손실 0개를 유지하면서 지울 수 있는 후보 부분집합.
- `--drop`: 사람이 고른 조합을 뺐을 때 실제로 잃는 변이(`dropped_lost`)와 절감 시간(`saved_seconds`).
- `mode: "admission_focus"` 단축 보고서를 `candidates` 에 넘기면 불완전한 단독 0 후보 오판을 막기 위해 종료 `2` 로 거부하고 `--per-test-mutation` 전체 측정을 안내한다. `admission --report` 역시 단축 보고서의 `focus_new_tests` 범위 밖 신규 테스트가 있으면 종료 `2` 로 거부한다.

## 3. 독립 품질 검토자의 테스트 패치 제안

검토자가 제출한 unified diff 는 작업 트리에 자동 적용하지 않고 **제안 전용(`applied: false`)** 으로만 검사한다.

```bash
python harness/test_meaning.py patch-check --patch review_patch.diff
```

- 양쪽 경로(이름 바꿈 포함)가 모두 테스트 경로 안이어야 하며, 제품 코드 · 명세 · 설정 경로 · 경로 탈출 · 바이너리 패치는 거부(종료 1)한다.
- 기존 테스트 수정(`modified_hunks`)과 새 테스트 추가(`added_tests`)를 함께 집계해 기존 테스트 수정 우선 원칙을 뒷받침한다.

## 4 · 5. 새 테스트 입장 조건 (2단계 게이트 연결: GT + G6, 추적 ID + 실재 문서 근거)

기준 커밋 대비 **새로 추가된 테스트 함수**만 검사한다(기존 미태그 테스트를 고치는 것은 그대로 통과).

```bash
# 1단계 (테스트 작성 · 잠금 전): GT 게이트가 새 테스트 함수의 ID 누락 및 가짜 인용을 즉시 차단
python harness/run_gates.py --role test_author --base <잠금 전 기준> --slice WO-01 --only GT

# 2단계 (구현 뒤): G6 슬라이스 게이트가 잠금 전 기준(명시 --admission-base > 선행 closed 태그 > 잠금 커밋 부모)..HEAD 로 신규 변이 실증 또는 예외 사유를 검사
python harness/run_gates.py --role implementer --base wo01-base --slice WO-01 [--admission-base <잠금 전 기준>]

# 단독 CLI 및 S9 구현 검토 입력 추출
python harness/test_meaning.py admission --base <잠금 전 기준> --report reports/test_mutation.json
python harness/test_meaning.py s9-input --gate-report reports/gate_report.json
```

1. **잠금 전 기준 해석과 일관성**:
   - `G6` 은 `--base`(기준 태그, 이미 테스트가 잠긴 커밋)가 아니라 **잠금 전 기준**(`--admission-base` 또는 `slices.toml` `admission_base` 명시 우선 → 선행 슬라이스 `closed` 태그 → 잠금 커밋 부모)`..HEAD` 로 새 테스트를 계산하며, 사용한 기준 커밋을 게이트 출력 · `gate_report.json` · `reports/events.jsonl` 에 남긴다.
   - 기준을 해석하지 못하거나 `GT` 에서 새 테스트가 있었는데 `G6` 에서 0개로 계산되면 실패한다.
2. **필수 추적 ID**: 함수(직전 `#` 주석 · 데코레이터 · 독스트링 · 본문) 또는 감싸는 클래스에 요구(`FR-###`) · 불변식(`INV-#` · `INV-G#`) · 사고(`INC-#`) ID 중 최소 하나를 적는다. 명세 문서가 있으면 `FR`/`INV` 정의를 대조하며, `INC-#` · `D-##` · `DEF-##` 는 항상 실제 문서 존재 여부를 확인한다(형식만 맞는 인용은 불통과).
3. **입장 근거 4종**:
   - `mutant` (새 변이 검출): 변이 보고서(`--report` / `G6` `test_mutation.json`)에서 기존 테스트가 못 잡는 변이(`novel_mutants > 0`)를 실제로 잡아야만 인정된다. `--report` 없이 `# basis: mutant` 주석만 적거나 신규 검출 변이가 0개면 거부된다.
   - `repro` (기존 실패 재현): 실제 사고/문제 기록 문서(`reports/incidents.md` 등)에 정의된 `INC-#` 인용 필수. 예 `# INC-12 | basis: repro: INC-12 한글 조합 중 Enter 이중 전송 회귀`
   - `boundary` (새 경계): 실제 데이터 행이 존재하는 `spec.md` 의 `Boundary tables`(`경계`) 표 또는 실제 정의된 `D-##` / `DEF-##` 인용 필수. 예 `# FR-001 | basis: boundary: D-01 0 바이트 빈 입력 하한`
   - `independent` (독립 검증): 인용된 `D-##` / `DEF-##` / `INC-#` 의 실제 존재를 확인하며 구체 교차 검증 대상을 명시. 예 `# 입장 근거: 독립 검증 — D-02 도메인 응답과 HTTP 직렬화 계층 교차 확인`
4. **S9 구현 검토 연동 (사람 멈춤 추가 없음)**:
   - 예외 사유(`repro` · `boundary` · `independent`)로 통과한 테스트 목록은 `gate_report.json`(`s9_review_input.exception_admitted_tests`)에 기록되고 `review_run.py`(및 `test_meaning.py s9-input`)를 통해 S9 독립 품질 검토 입력에 자동 포함되어 검토자가 인용의 실질적 관련성을 판단한다.
