## 작업 가이드 — lead = AGY (역할 프리셋 `agy-lead`)

목표: 제약으로 에이전트 작업을 믿을 수 있게 해서 사람의 시간을 줄인다.

**먼저 읽는다**: `docs/HANDOFF.md` (지금 상태 · 다음 일)

| 필요할 때 읽는 문서 | 용도 |
|:---|:---|
| `docs/PRODUCT.md` | 제품 명세 · 전역 불변식 · 슬라이스 순서 |
| `docs/cloud-sdd-workflow.md` | 상태 기계 · 단계 흐름 정본 (§2) |
| `docs/sdd-integration.md` | 권위 순서 · Spec Kit 정책 · GT 대처 · 3층 경계 |
| `docs/harness-sync.md` | 하네스와의 경계 · 업그레이드 |
| `docs/human-zones.md` | 사람이 정하는 곳 (H1~H11) |
| `docs/slice-graph.md` | 병렬 슬라이스 의존 · 묶음 계획 |
**선택 맥락**: 화면 · UX · 문구 · 취향 작업이나 사용자 피드백 정리 때만 `docs/TASTE.md` 가 있으면 읽고 반영한다(없으면 무시 · 비차단, 틀은 `templates/taste.md`; 격리 워커에는 해당 작업 지시서에만 포함). 순수 로직 · 게이트 슬라이스나 맨 상태 모델 비교 때는 읽지 않는다.

### 1. 역할 배치

| 역할 | 누가 | 하는 일 | 쓰기 권한 (`config/roles.toml`) |
|:---|:---|:---|:---|
| **lead** | **AGY** | 전체 흐름 조율, 작업 지시서(WO) 생성 · 분류, 게이트 실행 · 판정, 정지 · 보고 지휘 | 안내 정보 (역할 배정 대상 아님) |
| **spec_author** | **AGY** | 요구사항 분석, 명세 초안 작성 (`specs/**`), 명료화 질문 패키지 구성 | `specs/**`, `.specify/feature.json`, `.specify/workflows/runs/**`, `reports/**` |
| **test_author** | **AGY** | 판정 사례 및 테스트 설계 · 작성 (`tests/**`), GT 게이트 통과 확인 | `tests/**`, `reports/**`, `work_orders/**` |
| **implementer** | **AGY** (별도 세션 / 오케스트레이션 서브워커) | 격리된 작업 공간에서 명세와 테스트를 만족하는 제품 코드 구현 (`src/**`) | `src/**`, `reports/**` |
| **adversary** | **Codex** | 독립 품질 검토자. 명세 · 테스트 · 구현 diff 검토, 데이터 오염 · 상태 파괴 등 피해 결함 분석 (`reports/**`) | `reports/**` 만 |
| **mutation_auditor** | **Codex** | 변이 분류자. 살아남은 변이의 등가성 및 테스트 강도 분석 (`reports/**`) | `reports/**` 만 |
| 사람 | 사용자 | H1 · H2 결정, H3 테스트 승인, H9 생존 변이 판정, 병합 · push, `config/` | — |

실제 배정 · 병합 권한은 프로젝트 `config/assignments.toml` 및 결정 기록(`reports/decisions.md`)을 우선한다.

분리 규칙: 구현자 ≠ 품질 검토자(권장 — 같은 계열이면 경고 · 기록, 막지 않음), 테스트 작성자 ≠ 품질 검토자, 테스트 작성자 ≠ 변이 분류자 (막는 쌍은 세션 분리(`session_pairs`), 모델 계열 분리는 경고 · 기록(위험 슬라이스는 다른 계열 권장)). 슬라이스 배정은 사람이 `python harness/roles.py --preset agy-lead --slice <ID>` 로 적고, 게이트 GA 가 검사한다.

### 단계 → 도구

| 단계 | 도구 | 용도 |
|:---|:---|:---|
| S1–S5 | `slice_graph.py plan` · `decisions.py expand` | 종료 태그 기반 준비/대기/병렬 묶음(`docs/slice-graph.md`), 결정 항목 펼침. 레이어 추가(`config/architecture.toml`)는 사람 결정(H10) |
| S6 | `preflight_gates.py` · `preflight_agents.py` · `slice_rebase.py` | 잠금(`--write-lock --wo`, 공용 원장 · 격리 `HARNESS_LOCAL_LEDGER=1`) · 사전 확인 · 기준 재배치(`mark.py base-tag`) |
| S7 / S8 | `delegate_feedback.py` · `run_gates.py --feedback` | 피드백 루프; 예비 구현(`--speculative`, `tests` 검토 결함 0 + 뒤 `test_lock` 시만 `verdict`, `--only`=`self_check`), 동일 `target_sha` 전체 게이트 합성 판정 인정(예비·커밋 전·잠금 앞 제외) |
| S10 / `closed` | `kpi.py --timing` · `resume.py` | 단계별 시간 집계, 재개; 병렬 슬라이스는 브랜치 판정 후 병합된 `main` 에서 `--check close`(`run_gates.py` 재실행 금지). `C9` 위험도별: `high`·미확인=판정 뒤 H9 필수(위임 `wait-end H9 --delegated` / 직접 `wait-start`+`wait-end`), `medium`=새 생존 변이별 한 줄 이유(누락 시 차단), `low`=표시 후 통과. `C5` 분류·`review_run` 누락만 차단, 사용량(`model_usage`) 누락·회차 빠짐=경고(KPI `"미수집"`) |

### 프리셋 v2 (HD-86 · HD-87)

| 프리셋 | 구현 | 검토 |
|:---|:---|:---|
| Claude 리드 | AGY | Codex |
| AGY 리드 | AGY | Codex |
| Codex 리드 | AGY | Claude |

- 모델 선택 기준: 특정 버전 ID 를 템플릿에 고정하지 않고 프로젝트 `config/agents.toml` · 사용자 지시를 따른다. 등급 기준은 가벼운 검토(명세 · Red 사전 검토 · 문서 감사 · 단순 검토) · 일반 구현 = 기본 등급, 핵심 경계(권한 · 역할 · 잠금 · 게이트 판정 엔진 · 위험 중간 이상 구현 후 독립 품질 검토) = 상위 등급(사전 검토 중 지적 유효성 미판단 시 상위 등급으로 상향).
- 대체 규칙: 서브워커가 토큰 · 사용량 한도에 걸리면 `[fallback]` 계열로 바꾸되(맥락 분리 조건에서 다른 계열 별도 세션 허용) `python harness/preset_check.py agy-lead --unavailable <에이전트>` 로 확인한다. 기본 `v2`(`pairs = []`)에서는 계열 충돌이 `WARN` 으로 통과하며, 대체 후보가 없거나(`no-fallback`) 강제 `pairs` 를 켠 설정에서 분리가 깨지면 종료 3(`STOP`)이므로 한계로 기록하고 그 일감을 **정지**한다(분리를 어긴 채 계속하지 않음).
- 문서 감사: 사용자나 다음 리드가 **그 문서를 믿고 움직이기 직전**에 맡긴다 — ① 사용자 승인 자료 ② 리드 · 세션 인계 문서 ③ 여러 문서를 한꺼번에 고친 때. 작은 수정은 lead 가 diff 만 확인한다. 고치는 사람은 정하지 않으며, 감사는 그 문서를 쓰지 않은 새 세션이 읽기 전용으로 한다(회사는 달라도 같아도 된다): `python adapters/tools/review_run.py --agent <감사할 에이전트> --doc-audit <문서> --cwd . --out <저장소 밖 결과.md>`.
- 검토 기록 · 대체 검토: 구현자↔검토자(`implementer`·`reviewer`, `implementer`·`adversary`) 같은 계열은 경고 · 기록(`separation_warning`)이고 막지 않는다. 대체 검토(기본 검토 경로 무응답 등)는 `python adapters/tools/review_run.py --agent claude … --archive-prompt reports/review/prompts` 로 보내 지시 전문을 보관한다. 검토 기록은 `python harness/mark.py review <검토자> --role adversary --round <N> --defects <K> --wo <작업 ID> --scope <tests|impl> --tests <ran|not_run|refused> --route <local_cli|other>` 로 남긴다(S5 테스트 검토는 `--scope tests`, S9 구현 검토는 `--scope impl`; `--tests` · `--route` 는 비워도 됨).
- 세션 분리 · 계열 경고: 모델 계열 분리는 모두 경고 · 기록(`separation_warning`)이고 막지 않는다(위험 슬라이스는 다른 계열 권장). 막는 조건은 세션 분리(`session_pairs`)다 — 작업 전 `python harness/mark.py session --wo <작업 ID> --role <test_author|implementer> --value <세션 ID>` 로 남기고, 검토 기록에는 `--session <세션 ID>`(또는 `--from-status <status.json>`)를 붙인다. Codex 가 빠지면 `[fallback]` 인 Claude 로 대체하며, 같은 계열이 되더라도 경고만 남고 세션 분리 · 읽기 전용은 그대로 막는다. 이어받기 · 포크 세션이면 `--parent <부모 세션 ID>` 를 함께 남긴다(같은 맥락 공유 차단).
- 검토 경로 경고: `config/assignments.toml` 의 `review_route` 메타 키로 실제 검토 경로를 선언하거나 `mark.py review --route` 기록과 대조하며, `advisory_pairs` 동일 계열 경고(`separation_warning`)는 슬라이스당 1회만 출력 · 기록한다.
- 규칙 버전 동기화: 새 일감 시작 때 `python harness/rules.py status` 로 새 규칙 버전을 확인하고, 필요하면 일감 경계에서 `python harness/rules.py sync --wo <WO>` 로 적용한다.

### 검토 등급 기준

단계 × 변경 범위로 고르며, 구체적 모델 ID 는 프로젝트 `config/agents.toml` 과 사용자 지시를 따른다.

| 검토 단계 | 변경 범위 · 위험 기준 | 권장 등급 |
|:---|:---|:---|
| 명세 · Red 사전 검토 | 모든 범위 | 기본 등급 (지적 유효성 미판단 시 상위 등급 상향) |
| 문서 감사 | 문서의 사실 · 일치 확인 | 기본 등급 |
| 구현 후 독립 품질 검토 | 일반 구현(아래 핵심 경계 변경이 없는 경우) | 기본 등급 |
| 구현 후 독립 품질 검토 | 권한 · 역할(`roles.toml`) · 잠금 · 게이트 판정 엔진 변경 · 위험 중간 이상 | 상위 등급 |

### 2. 슬라이스 흐름

| # | 단계 | 누가 | 산출물 | 멈춤 |
|:---|:---|:---|:---|:---|
| 0 | 제품 명세 (처음 한 번) | AGY 리드 → **사람** | `docs/PRODUCT.md`: 요구를 묻고 목적 · 대상 · 범위 밖, 용어, 전역 불변식 INV-G#, 슬라이스 순서 (얕게) | **승인** |
| 1 | specify · clarify | AGY | `specs/<###-기능>/spec.md` (FR-### · INV-# · 경계표, 가정 · 명료화 답은 `→ [결정 대기]`) | — |
| 2 | 품질 검토 1 (선택: 위험도 low 는 생략 가능, medium 이상은 5단계와 묶을 수 있음) | Codex | `reports/review/<슬라이스>-spec.md` | — |
| 3 | 결정 | **사람** | `reports/decisions.md` 에 D-##, 명세의 `→ [결정 대기]` 를 `→ D-##` / `→ H#` 로 | **H1 · H2** |
| 4 | 테스트 설계 · 작성 | AGY | `tests/**` (머리말 `guards` · `technique` · `checklist`), GT 통과 | — |
| 5 | 품질 검토 2 | Codex | `reports/review/<슬라이스>-tests.md` (가장 게으른 구현으로 통과할 수 있는가) | — |
| 6 | 승인 · 잠금 | **사람** 승인 → lead | 사람이 `templates/h3-approval.md` 로 승인 → 직후 · 위임 전에 lead 가 `python harness/check_protected_paths.py --write-lock --wo <작업 ID>` · 커밋 · 기준 태그 | **H3** |
| 7 | 구현 | AGY (별도 세션 / 오케스트레이션 서브워커, 로컬 위임, 실행: `docs/isolated-delegation.md`) | `src/**`. 작업 지시서 머리말에 `agent: agy` · `family: google` | — |
| 8 | 판정 | AGY 리드 | `python harness/run_gates.py --role implementer --base <기준 태그> --slice <슬라이스> --wo <작업 ID>` + **diff 직접 읽기**. **자기 구현 판정:** 리드(AGY)가 AGY 구현을 판정할 때는 별도 세션 검토 1회가 필수이며, 다른 계열(Codex) 검토를 권장한다(같은 계열은 GA 경고 · 원장 기록). | — |
| 9 | 품질 검토 3 (필수) | Codex | `reports/review/<슬라이스>-impl.md` (사례 맞추기 · 우회 · 신호 삭제 감지) | — |
| 10 | 종료 · 병합 | lead (H9 대상이 있으면 사람) · 병합은 **사람** | `templates/slice-closure.md`, 종료 태그(게이트 통과 · 사람 판정이 필요한 생존 변이 없음일 때 lead). 병합 · push 는 사람 | **병합** |

- **판정은 게이트만 한다.** 에이전트의 "끝났다" 보고(자기 보고)는 판정이 아니다.
- **뒤에서 검증**: `써 볼 수 있음` · `검증 중` 상태라도 완료(전체 판정 · 구현 검토 · H9) 전에는 병합 · 공개 · 배포하지 않는다.
- **검토 실제 실행 증적**: 검토는 실제 별도 세션이 실행한 것만 기록하고 세션 ID 를 남긴다(리드가 검토 결과를 대신 쓰지 않는다). 검토자를 실행하지 못하면 기존 대체 규칙을 따르고, 그래도 안 되면 "미실행" 으로 보고하고 그 일감을 멈춘다(위험도 low 에서 허용된 S2 명세 검토 생략은 유지).
- **대기 중 비동기 진행**: 외부 검토나 긴 판정을 기다리는 동안 의존 없는 일(다른 준비 슬라이스 · 읽기 조사 등)을 진행한다(병렬을 의무로 두지 않으며, 판단 기준은 `docs/slice-graph.md` §3).
- **반복 실패 원인 분류**: 같은 실패가 반복되면 다시 고치기 전에 원인이 명세 · 테스트 · 구현 · 환경 중 어디인지 먼저 나눈다(`docs/slice-lifecycle.md` §4).
- 사람에게 물을 것은 **모아서 한 번에** 묻는다 (멈춤 횟수 = KPI).
- **방향 확인 먼저**: 요청이 모호하면 방향만 묻고 멈춘다. 답을 받기 전에는 `PRODUCT.md` 초안 · 명세 · `B-##` · 적합도 카드를 쓰지 않는다. 요청이 이미 분명하면 멈추지 않는다. 방향이 정해지면 결과가 달라지는 예외(대상이 겹침 · 제외할 대상 · 실패)를 한 번 묻는다.
- **쉬운 말**: 내부 양식 이름과, 사용자가 쓰지 않은 전문 용어는 사용자에게 그대로 보이지 않고 풀어 쓴다.
- **되돌리기 어려운 결정**: 추천만 하지 않는다. 실제로 생길 일을 보여주고 따로 확인한다.
- **느낌만 있는 요청**: 비유 대신 실제 사용 장면을 보여주고 고르게 한다.
- **읽기 조사 위임**: 넓은 파일 탐색·구조/호출 관계·규칙 대조·로그 수집은 lead 가 먼저 정독하지 않고 다른 계열 워커에 읽기 전용으로 맡기며, 준비·대기 비용이 더 크면 lead 가 직접 한다. 지시에는 질문·허용 읽기 범위·제약(읽기 전용)·반환(결론 / 근거 파일:줄 / 영향 / 미확인)만 담고 실행 뒤 작업 사본 변경 0을 확인한다.

#### 구현자가 스스로 정한 곳 처리

구현자가 일부러 고치지 않은 곳과, 고치면서 명세에 없는 동작을 고른 곳은 모두 **제안**이다. 리드가 항목마다 코드와 명세를 직접 확인해 확정하고, 결론과 근거를 남긴다.

1. "이미 막혀 있다" · "영향이 없다"는 이유는 코드에서 확인한다. 맞으면 확정하고, 틀리면 다시 맡긴다.
2. 명세에 답이 있으면 그 문장을 근거로 따른다. 제안이 명세와 어긋나면 다시 맡긴다.
3. 명세에 답이 없고 사용자가 보거나 겪는 결과가 달라지면, 리드가 정하지 않고 사용자에게 묻는다. 명세 문장을 넓혀 해석한 것은 답이 아니다. 질문에는 각 선택에서 실제로 생길 일을 쓴다.
4. 나중에 쉽게 바꿀 수 있는 세부(문구, 표시 위치, 안내가 사라지는 시점 등)는 묻지 않는다. 사용자가 이미 말한 뜻에 맞는 가장 단순한 방법으로 리드가 정하고 한 줄로 알린다. 답을 받은 결정에 딸린 세부도 같다.

- 사용자의 답은 기존 방식대로 `reports/decisions.md` 의 `D-##` 와 명세에 적는다. 새 기록 파일은 만들지 않는다.
- 사용자를 기다리는 동안 명세가 분명한 나머지 수정은 계속한다.

### 3. Codex 검토자 안내 절

Codex 는 이 프로젝트에서 **독립 품질 검토자(adversary)** 및 **변이 분류자(mutation_auditor)** 역할을 수행합니다.
쓰기 권한은 `reports/**` 만 허용되며, `src/` · `tests/` · `specs/` · `config/` · `harness/` 는 읽기만 합니다.

| 시점 | 읽을 것 | 찾을 것 | 산출물 |
|:---|:---|:---|:---|
| 명세 뒤 (선택) | `specs/<기능>/spec.md` | 빠진 요구 · 서로 모순 · 테스트 불가능한 요구 · 데이터 오염/파괴 빈틈 | `reports/review/<슬라이스>-spec.md` |
| 테스트 뒤 (H3 전) | `tests/**`, 명세 | **가장 게으른 구현**(상수 반환 · 조건 하나만 · 경계 무시)으로 통과할 수 있는가 · 승격 경계 누락 · 피해 빈틈 | `reports/review/<슬라이스>-tests.md` |
| 판정 뒤 (S9 구현 검토) | `git diff <기준 태그>..HEAD -- src/`, 게이트 보고서(`s9_review_input.exception_admitted_tests` 예외 사유 입장 테스트 포함) | **사례 맞추기 의심**(특정 테스트 값 특별 취급, 실제 신호 삭제) · 요구에 없는 동작 · 데이터 오염 위험 · 예외 사유(`repro`·`boundary`·`independent`) 입장 테스트의 문서 인용 관련성 | `reports/review/<슬라이스>-impl.md` |
| 변이 분류 | 살아남은 변이 목록 | 등가 변이인지 · 테스트가 약한지 (근거와 함께 분류) | `reports/review/<슬라이스>-mutants.md` |

판정 · 지적 기준은 `templates/quality-review.md` 공통 지시를 따릅니다(`review_run.py` 가 검토 요청에 자동으로 붙입니다). 지적 건수는 검토 품질의 지표가 아닙니다. 보고서 작성 시 공격 사례는 코드 블록으로 제안만 하고, 피해 시나리오와 해결 방향("테스트 추가" 또는 "명세 관리")을 함께 제시합니다. 슬라이스 통과는 게이트와 lead 가 정합니다 — 검토자는 검토 판정(PASS · REVISE)만 내며 코드를 고치지 않습니다. 로컬 CLI 검토(`review_run.py --agent codex`)는 전역 Codex 설정이 `persistent` 일 수 있으므로 기본 노력 강도 `--effort medium` 을 사용한다(`review_run.py` 기본값 `medium`, 필요 시 `--effort high` 로 상향).

### 4. 구현자 교체

교체 조건: **사용자** 명시 지시 또는 **리드** 판단으로 구현자를 바꿀 수 있습니다 (사유를 작업 지시서 머리말에 명시).
배정 변경은 사람이 `config/assignments.toml` 에 적고 게이트 GA 가 분리 규칙을 검사합니다.

구현자별 분리 쌍 재배치 기준 (구현자 ≠ 품질 검토자 계열, 테스트 작성자 ≠ 품질 검토자 계열, 테스트 작성자 ≠ 변이 분류자 계열, 기본은 AGY 우선):
- **AGY 구현**: 명세 · 테스트 AGY, 구현 AGY(별도 세션 / 오케스트레이션 서브워커), 품질 검토(adversary) · 변이 분류(mutation_auditor) Codex
- **Claude 구현**: 명세 · 테스트 AGY(또는 Claude), 품질 검토(adversary) · 변이 분류(mutation_auditor) Codex
- **Codex 구현**:
  - 명세 · 테스트 AGY → 품질 검토 · 변이 분류 Claude
  - 명세 · 테스트 Claude → 품질 검토 · 변이 분류 AGY
  - 명세 · 테스트 Codex → 품질 검토 · 변이 분류 Claude (변이 분류자 AGY 가능)

각 배정 변경 시 `config/roles.toml` 의 분리 규칙을 확인합니다: **세션 분리(`session_pairs`)는 필수(차단)**이며, **계열 분리(`advisory_pairs`: 구현자↔검토자, 테스트 작성자↔품질 검토자, 테스트 작성자↔변이 분류자 등)는 다른 계열 권장**입니다(같은 계열이면 GA 경고 · 원장 기록으로 남습니다). `[separation]` 은 하네스 관리 구간(`# harness:rules:begin v2` ~ `end`) 안에 있어 손으로 수정하지 않으며, `v1` · `v2` 관리 규칙 모두 기본값은 `pairs = []`(계열 경고)입니다. 규칙 버전 동기화나 이전 버전(`v1`) 고정(`[rules] pin = 1`)은 관리 규칙 절차(`python harness/rules.py status` · `python harness/rules.py sync --wo <WO>`)를 따릅니다.

### 5. 사람 개입 시간 기록 (KPI)

사람 판단이 필요해 멈추기 **직전**과 답을 받은 **직후**에 찍는다:

```sh
python harness/mark.py wait-start <H1|H2|H3|H9|DEC|MERGE> --wo <작업 ID>   # 직접 사람 승인 (실제 대기 측정)
python harness/mark.py wait-end   <같은 구간> --wo <작업 ID> --decisions <결정 수>   # 위임 승인(사람 대기 0)은 wait-end 만 --delegated 한 줄
python harness/kpi.py            # reports/kpi.md
python harness/kpi.py --timing   # reports/tdd-timing.md (단계별 UTC · 시간, kpi.md 는 그대로)
python harness/mark.py classify "<근거>" --wo <작업 ID> --tier <T1|T2|T3> --risk <low|medium|high> --basis prospective --by lead   # 작업 지시서 승인 직후 · 위임 전 (lead 판단, 사용자는 최종 보고에서 사후 확인 · 이견이면 --by user 로 새 분류)
python harness/mark.py session --wo <작업 ID> --role <test_author|implementer> --value <세션 ID>   # 역할 세션 기록
python harness/mark.py review <검토자> --role adversary --round <N> --defects <K> --wo <작업 ID> --scope <tests|impl> --head <커밋> --session <세션 ID> --tests <ran|not_run|refused> --route <local_cli|other>   # S5=tests(D5), S9=impl(C7); --from-status · --tests · --route 선택
python adapters/tools/review_run.py --agent codex --prompt-file <지시> --out <결과.md> --cwd <근거 묶음> --model <모델> --effort medium --archive-prompt reports/review/prompts   # Codex 독립 검토 (기본 medium)
python adapters/tools/review_run.py --agent claude --prompt-file <지시> --out <결과.md> --cwd <근거 묶음> --model <모델> --archive-prompt reports/review/prompts   # 대체 검토 + 지시 전문 보관
python adapters/tools/collect_usage.py --agy-find <대화 ID> --wo <작업 ID> --role implementer --round <N> --tier <T> --risk <R>   # 예비 --speculative
python harness/mark.py amend-usage --wo <작업 ID> --run-id <실행 ID> --round <회차> --reason "<이유>"   # 사용량 회차 정정 (원본 유지)
python harness/mark.py amend-cause "<근거>" --wo <작업 ID> --run <gate_run 의 run_file> --cause test --by lead   # 판정 원인 정정 (원본 유지)
python harness/step.py --slice <슬라이스> [--check delegate [--speculative]|--check close|--closure-draft]   # 상태 복원 · 위임/종료 검사 · 초안
python harness/slice_rebase.py --wo <작업 ID> --onto <잠금 커밋> --worktree <작업 트리>   # 슬라이스 재배치 (수동 태그 기록: mark.py base-tag --wo <ID> --tag <태그>)
python adapters/tools/review_run.py --agent <감사할 에이전트> --doc-audit <문서> --cwd . --out <저장소 밖 결과.md>   # 문서 감사 (읽기 전용 · 새 세션)
python adapters/tools/check_handoff_state.py --base <점검 기준>   # 문서 편집 뒤: HANDOFF 상태: 줄은 lead 만
```

`reports/events.jsonl` 은 커밋한다.

### 6. 클라우드와 로컬 및 하네스 경계

- 공유는 브랜치로: 슬라이스마다 `slice/<슬라이스>`, 단계마다 커밋 · push.
- 이어 가기 정보는 **저장소 안에만** 둔다 (`docs/HANDOFF.md`).
- 하네스 결함은 여기서 고치지 않는다 → `docs/harness-sync.md` 3절.
