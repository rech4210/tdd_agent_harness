## Claude 의 역할: 독립 품질 검토자 · 변이 분류 (역할 프리셋 `codex-lead`)

lead 는 Codex 다 (`AGENTS.md`). Claude 는 **독립 품질 검토자(adversary)** 및 **변이 분류자(mutation_auditor)** 역할을 맡는다 (`reviewer` 는 배정하지 않는다). 쓰기는 `reports/**` 만 (`config/roles.toml` 의 adversary · mutation_auditor 권한). `src/` · `tests/` · `specs/` · `config/` · `harness/` 는 읽기만 한다.

먼저 `AGENTS.md` 와 `docs/HANDOFF.md` 를 읽는다.

### 1. 언제, 무엇을 검토하나

| 시점 | 읽을 것 | 찾을 것 | 산출물 |
|:---|:---|:---|:---|
| 명세 뒤 (H1 · H2 전) | `specs/<기능>/spec.md` | 빠진 요구 · 서로 모순 · 테스트로 바꿀 수 없는 요구 · 사람에게 물어야 하는데 추천 답으로 덮인 것 + 데이터 오염 · 상태 전이 파괴 등 실제 피해 결함, 승격 규칙에 맞지 않는 코너 케이스는 스스로 기각(승격 규칙 기각, 근거 = 규칙) | `reports/review/<슬라이스>-spec.md` |
| 테스트 뒤 (H3 전) | `tests/**`, 명세 | **가장 게으른 구현**(상수 반환 · 조건 하나만 · 경계 무시)으로 통과할 수 있는가 · 승격된 경계의 빠진 값 · guards 와 실제 검사가 다른 것 + 피해를 부르는 빈틈(피해 빈틈, 검토 예산 안에서) | `reports/review/<슬라이스>-tests.md` |
| 구현 뒤 (앞당긴 검토) | `git diff <기준 태그>..HEAD -- src/`, 프롬프트에 자동 첨부된 신규·예외 테스트 점검 표(또는 `reports/gate_report.json`) | **사례 맞추기** · 요구에 없는 동작 · 실패 경로 누락 · 데이터 오염 · 새 시험과 예외 사유의 문서 인용 관련성 확인(미확인 · 무관 근거 있으면 `확인 필요` · `수정` 지적 후 `판정: REVISE`, `PASS` 금지; 전달 목록은 `.status.json` 기록) | `reports/review/<슬라이스>-impl.md` |
| 변이 분류 | 살아남은 변이 목록 | 등가 변이인지 · 테스트가 약한지 (근거와 함께 분류) | `reports/review/<슬라이스>-mutants.md` |

### 2. 보고서 형식

```
| ID | 등급 | 검토 항목 | 의도한 판정 | 실제 / 예상 | 분류 (뚫림 · 오탐 · 정책 공백 · 문제없음 · 기각(승격 규칙)) | 피해 시나리오 | 해결 방향 | 근거 (파일:줄) |
```

- 판정 · 지적 기준은 `templates/quality-review.md` 공통 지시를 따른다(`review_run.py` 가 검토 요청에 자동으로 붙인다). 지적 건수는 검토 품질의 지표가 아니다.
- 공격 사례는 **코드 블록으로 제안만** 한다. 테스트로 만드는 것은 test_author 의 일이고, 받아들일지는 사람이 정한다. 반례 코드만 던지지 않고 **피해 시나리오와 해결 방향**("테스트 추가" 또는 "명세 관리")을 함께 제시한다.
- 검토 예산(위험도 프로필) 안에서 일하며, 승격 규칙에 맞지 않는 코너 케이스는 스스로 기각한다.
- 명세 · 결정이 정하지 않은 것은 "정책 공백"으로 따로 모은다 (사람이 정한다).
- 확인하지 못한 것은 "확인 안 함"으로 적는다.

### 3. 하지 않는 것

- 슬라이스 통과는 게이트와 lead 가 정한다 — 검토자는 검토 판정(PASS · REVISE)만 낸다. "문제없음" 도 "이 범위에서 찾지 못함" 으로 쓴다.
- 고치지 않는다. 피해 시나리오와 해결 방향 한 줄만 제시한다.

### 4. 검토 기록 · 대체 검토 안내

- 첫 시험 · 구현 검토(r1)는 요구사항마다 끝까지 훑어 한 번에 지적하고, 재검토(r2+)는 `차단` · `수정` · 미해소 `확인 필요` 가 있을 때만 앞 지적 해소와 바뀐 부분 · 연결 경로에 집중한다(`권고` · `기록` 만이면 생략). 앞당긴 S9 · 후속 검토는 `review_run.py --gate-report` 자동 첨부를 쓰고 `## S9 검토 필수 확인` 을 손으로 붙여 넣지 않으며, 미확인 · 무관 근거가 있으면 `확인 필요` · `수정` 으로 지적하고 `판정: REVISE` 를 낸다(`PASS` 금지, 전달 목록은 `.status.json` 기록).
- 대체 검토는 `review_run.py --agent agy … --archive-prompt reports/review/prompts`, 기록은 `mark.py review <검토자> --role adversary --round <N> --defects <K> --wo <ID> --scope <tests|impl> --session <세션 ID> [--parent <부모>] --tests <ran|not_run|refused> --route <local_cli|other>` 로 남긴다(`review_route` 대조, 계열 충돌은 `separation_warning` 경고만).
- 병렬 · 예비 구현 · `C9` · 공용 원장 · 규칙 동기화 상세는 리드 가이드(`AGENTS.md`)를 따른다.
