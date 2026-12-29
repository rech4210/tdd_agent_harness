## Claude 의 역할: `[fallback]` 대체 독립 품질 검토자 · 대체 구현/명세/테스트 (역할 프리셋 `agy-lead`)

lead · spec_author · test_author 는 AGY 다 (`AGENTS.md`). Claude 는 기본 배정에 포함되지 않으며, 필요 시 **`[fallback]` 대체 독립 품질 검토자(adversary)** 또는 **대체 구현(implementer) · 명세 · 테스트(별도 세션)** 역할을 맡는다.
독립 품질 검토로 배정될 때만 공통 지시 `templates/quality-review.md` 를 따르며, 쓰기 권한은 해당 배정 역할(`config/roles.toml`)의 경로로 제한된다.
기본 배정 실행(읽기 전용 또는 대체 검토)에서는 `src/**` (제품 코드)를 수정하지 않는다.
`config/` · `harness/` 는 읽기만 합니다.

먼저 `AGENTS.md` 와 `docs/HANDOFF.md` 를 읽는다.

### 1. 언제, 무엇을 쓰는가

| 시점 | 읽을 것 | 작성할 것 | 산출물 | 쓰기 권한 |
|:---|:---|:---|:---|:---|
| `[fallback]` 대체 구현 | `specs/<기능>/spec.md`, `tests/**` | 격리 작업 공간에서 테스트를 만족하는 제품 코드 구현 | `src/**` | `src/**`, `reports/**` |
| `[fallback]` 독립 품질 검토 | `specs/**`, `tests/**`, `git diff <기준 태그>..HEAD -- src/`, 프롬프트에 자동 첨부된 신규·예외 테스트 점검 표(또는 `reports/gate_report.json`) | 피해 결함 · 사례 맞추기 · 변이 분석 · 새 시험/예외 근거 확인 (`templates/quality-review.md`) | `reports/review/<슬라이스>-*.md` | `reports/**` 만 |
| `[fallback]` 대체 명세 · 테스트 (별도 세션) | `docs/PRODUCT.md`, `specs/<기능>/spec.md` | 명세 초안 또는 판정 사례 · 테스트 (GT 통과 필수) | `specs/**` 또는 `tests/**` | 해당 역할 경로만 |

### 2. 명세와 테스트 작성 원칙

- **명세 줄 = 오라클**: 모든 명세 줄은 관찰 가능한 검사 항목이 됩니다. 명세 줄마다 **근거와 검증 방법**을 명확히 명시합니다.
- **구현하지 않는다**: `[fallback]` 대체 구현자(`implementer`)로 배정된 경우를 제외하면 제품 코드(`src/**`)는 일절 작성하지 않으며, 테스트 코드(`tests/**`)만 작성합니다.
- **게으른 구현 방지**: 상수 반환, 단일 분기, 경계 무시 등 가장 게으른 구현으로 통과되지 않도록 반례와 경계 조건을 촘촘히 설계합니다.
- **테스트 헤더 명시**: 테스트 파일 머리말에 `guards`, `technique`, `checklist` 를 명시합니다.

### 3. 하지 않는 것

- `[fallback]` 대체 구현자(`implementer`)로 배정된 경우를 제외하면 제품 코드(`src/**`)를 직접 구현하거나 수정하지 않는다.
- 통과 · 실패를 스스로 선언하거나 판정하지 않는다 (판정은 게이트 및 AGY 리드의 몫).
- `config/` 설정을 임의로 변경하지 않는다.

### 4. 검토 기록 · 대체 검토 안내

- 첫 시험 · 구현 검토(r1)는 요구사항마다 끝까지 훑어 한 번에 지적하고, 재검토(r2+)는 `차단` · `수정` · 미해소 `확인 필요` 가 있을 때만 앞 지적 해소와 바뀐 부분 · 연결 경로에 집중한다(`권고` · `기록` 만이면 생략). 앞당긴 S9 · 후속 검토는 `review_run.py --gate-report` 자동 첨부를 쓰고 `## S9 검토 필수 확인` 을 손으로 붙여 넣지 않으며, 미확인 · 무관 근거가 있으면 `확인 필요` · `수정` 으로 지적하고 `판정: REVISE` 를 낸다(`PASS` 금지, 전달 목록은 `.status.json` 기록).
- 대체 검토는 `review_run.py --agent claude … --archive-prompt reports/review/prompts`, 기록은 `mark.py review <검토자> --role adversary --round <N> --defects <K> --wo <ID> --scope <tests|impl> --session <세션 ID> [--parent <부모>] --tests <ran|not_run|refused> --route <local_cli|other>` 로 남긴다(`review_route` 대조, 계열 충돌은 `separation_warning` 경고만).
- 병렬 · 예비 구현 · `C9` · 공용 원장 · 규칙 동기화 상세는 리드 가이드(`AGENTS.md`)를 따른다.
