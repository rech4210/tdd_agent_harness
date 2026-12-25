## 작업 가이드 (공통)

목표: 제약으로 에이전트 작업을 믿을 수 있게 해서 사람의 시간을 줄인다.

- **리드(lead)**: 지금 사용자와 대화하며 흐름을 지휘하는 세션. 이 가이드와 `docs/HANDOFF.md` 를 따라 명세 · 테스트 · 위임 · 판정을 조율한다.
- **작업자 · 검토자(서브워커)**: 작업 지시서(`work_orders/*.md`)나 검토 · 감사 요청을 받아 실행된 세션은 리드가 아니다. 리드 절차 대신 받은 지시와 배정된 역할의 쓰기 권한(`config/roles.toml`)만 따른다.
- 담당은 특정 모델이나 회사 이름으로 고정하지 않는다. 실제 배정은 `config/assignments.toml`, 사용 모델 · 설정은 `config/agents.toml`, 병합 등 결정은 `reports/decisions.md` 를 본다.

**처음이면 이것부터**
1. `docs/HANDOFF.md` 를 먼저 읽어 지금 상태와 다음 일을 확인한다.
2. 현재 역할 배정(`config/assignments.toml`), 쓰기 권한(`config/roles.toml`), 등록 에이전트(`config/agents.toml`)를 확인한다.
3. 진행 중인 슬라이스가 있으면 `python harness/step.py --slice <슬라이스>` 또는 `python harness/resume.py` 로 단계와 다음 할 일을 복원한다.

| 필요할 때 읽는 문서 | 용도 |
|:---|:---|
| `docs/PRODUCT.md` | 제품 명세 · 전역 불변식 · 슬라이스 순서 |
| `docs/cloud-sdd-workflow.md` | 상태 기계 · 단계 흐름 정본 (§2) |
| `docs/sdd-integration.md` | 권위 순서 · Spec Kit 정책 · GT 대처 · 3층 경계 |
| `docs/harness-sync.md` | 하네스와의 경계 · 업그레이드 |
| `docs/human-zones.md` | 사람이 정하는 곳 (H1~H11) |
| `docs/slice-graph.md` | 병렬 슬라이스 의존 · 묶음 계획 |

**선택 맥락**: 화면 · UX · 문구 · 취향 작업이나 사용자 피드백 정리 때만 `docs/TASTE.md` 가 있으면 읽고 반영한다(없으면 무시 · 비차단, 틀은 `templates/taste.md`; 격리 워커에는 해당 작업 지시서에만 포함). 순수 로직 · 게이트 슬라이스나 맨 상태 모델 비교 때는 읽지 않는다.

### 1. 역할과 분리 규칙

| 역할 | 하는 일 | 쓰기 권한 (`config/roles.toml`) |
|:---|:---|:---|
| **lead** | 전체 흐름 조율, 작업 지시서(WO) · 분류, 게이트 실행 · 판정, 정지 · 보고 지휘 | 단계마다 해당 역할의 경로만 (안내 정보, 배정 대상 아님) |
| **spec_author** | 요구사항 분석, 명세 초안(`specs/**`), 명료화 질문 패키지 | `specs/**`, `.specify/feature.json`, `.specify/workflows/runs/**`, `reports/**` |
| **test_author** | 판정 사례 · 테스트 설계 · 작성(`tests/**`), GT 통과, 게으른 구현 검증 | `tests/**`, `reports/**`, `work_orders/**` |
| **implementer** | 격리 작업 공간에서 명세 · 테스트를 만족하는 제품 코드 구현 | `src/**`, `reports/**` |
| **adversary** | 독립 품질 검토자(`reviewer` 미배정, `templates/quality-review.md`). 명세 · 테스트 · 구현 diff 검토 | `reports/**` 만 |
| **mutation_auditor** | 변이 분류자. 생존 변이의 등가성 · 테스트 강도 분석 | `reports/**` 만 |
| **doc_auditor** / **doc_editor** | 문서 감사(읽기 전용 · 새 세션) / 위임 시 인계 문서 · 보고서 편집 | 감사: 없음 / 편집: `docs/HANDOFF.md`, `reports/**` |
| **사람** | H1 · H2 결정, H3 테스트 승인, H9 생존 변이 판정, 병합 · push, `config/` | — |

- 실제 배정 · 병합 권한은 `config/assignments.toml` 및 `reports/decisions.md` 를 우선한다. 슬라이스 배정은 `python harness/roles.py --preset <이름> --slice <ID>` (또는 `--ask`)로 적고 게이트 GA 가 검사한다.
- **분리 규칙**: 막는 조건은 **세션 분리(`session_pairs`)** 다 — 작업 전 `mark.py session --wo <작업 ID> --role <test_author|implementer> --value <세션 ID>` 로 남기고, 검토 기록에는 `--session <세션 ID>`(또는 `--from-status <status.json>`)를 붙인다. 이어받기 · 포크 세션이면 `--parent <부모 세션 ID>` 를 함께 남긴다(같은 맥락 공유 차단). **계열 분리(`advisory_pairs`: 구현자 ≠ 품질 검토자, 테스트 작성자 ≠ 품질 검토자, 테스트 작성자 ≠ 변이 분류자)** 는 경고 · 기록(`separation_warning`, 슬라이스당 1회)이고 막지 않는다(위험 슬라이스는 다른 계열 권장). 규칙 값은 `config/roles.toml` 의 관리 구간에 있으므로 손으로 고치지 않고 `python harness/rules.py` 로 맞춘다.
- **모델 등급 · 대체 규칙**: 특정 버전 ID 를 고정하지 않고 `config/agents.toml` · 사용자 지시를 따른다. **기본 등급** = 명세 · Red 사전 검토 · 문서 감사 · 단순 검토 · 일반 구현, **상위 등급** = 권한 · 역할(`roles.toml`) · 잠금 · 게이트 판정 엔진 · 위험 중간 이상 구현 후 독립 품질 검토(사전 검토 중 지적 유효성 미판단 시 상향). 서브워커가 한도 · 사용 불가에 걸리면 `config/agents.toml` 의 `fallback` 또는 다른 에이전트로 대체한다(세션 분리 유지; 프리셋 점검: `python harness/preset_check.py <프리셋> --unavailable <에이전트>`, 조합 사용 시 `--combo <조합>`, 종료 3 `STOP` 이면 한계로 기록하고 일감을 **정지**).
- 문서 감사: 사용자나 다음 리드가 **그 문서를 믿고 움직이기 직전**에 맡긴다 — ① 사용자 승인 자료 ② 리드 · 세션 인계 문서 ③ 여러 문서를 한꺼번에 고친 때. 작은 수정은 lead 가 diff 만 확인한다. 고치는 사람은 정하지 않으며, 감사는 그 문서를 쓰지 않은 새 세션이 읽기 전용으로 한다(회사는 달라도 같아도 된다): `python adapters/tools/review_run.py --agent <감사할 에이전트> --doc-audit <문서> --cwd . --out <저장소 밖 결과.md>`.
- **검토 기록 · 경로 대조 · 규칙 동기화**: 대체 검토는 `review_run.py ... --archive-prompt reports/review/prompts` 로 지시 전문을 보관한다. `config/assignments.toml` 의 `review_route` 메타 키로 실제 검토 경로를 선언하고 `mark.py review --route` 기록과 맞는지 본다. 새 일감 시작 때 `python harness/rules.py status` 로 새 규칙 버전을 확인하고 일감 경계에서 `python harness/rules.py sync --wo <WO>` 로 적용한다.

### 2. 단계 → 도구 및 슬라이스 흐름

| 단계 | 도구 | 핵심 규칙 |
|:---|:---|:---|
| S1–S5 | `slice_graph.py plan` · `decisions.py expand` | 종료 태그 기반 준비/대기/병렬 묶음(`docs/slice-graph.md`), 결정 항목 펼침. 레이어 추가(`config/architecture.toml`)는 사람 결정(H10) |
| S6 | `preflight_gates.py` · `preflight_agents.py` · `slice_rebase.py` | 공용 원장(연결 작업 트리 기본, 격리 `HARNESS_LOCAL_LEDGER=1`). 잠금은 `--write-lock --wo <작업 ID>`(다중 작업 트리 · `wo` 기록 원장에서는 필수). 기준 태그 재발급은 `mark.py base-tag --wo <작업 ID> --tag <태그>` |
| S7 / S8 | `delegate_feedback.py` · `run_gates.py --feedback` | 예비 구현(`--speculative`, 결과 · 코드는 테스트 작성자에게 비공개). 같은 WO 의 마지막 `tests` 검토 결함 0 + 뒤 `test_lock` 일 때만 `verdict`(`--only`=`self_check`), 아니면 `speculative`. 동일 `target_sha` 전체 게이트 합성 판정 인정(예비 · 커밋 전 · 잠금 앞 제외) |
| S10 / `closed` | `kpi.py --timing` · `resume.py` | 병렬 슬라이스는 브랜치 판정 후 병합된 `main` 에서 `--check close`(`run_gates.py` 재실행 금지). `C9` 위험도별: `high` · 미확인=판정 뒤 H9 필수(위임 `wait-end H9 --delegated` / 직접 `wait-start`+`wait-end`), `medium`=새 생존 변이별 한 줄 이유(누락 · 목록 없음은 차단/H9), `low`=표시 후 통과. `C5` 분류 · `review_run` 누락만 차단, 사용량(`model_usage`) 누락 · 회차 빠짐=경고(KPI `"미수집"`). `D5` 는 `tests` 검토만, `C7` 은 판정 뒤 `impl` 검토만 확인 |

| # | 단계 | 담당 역할 | 산출물 | 멈춤 |
|:---|:---|:---|:---|:---|
| 0 | 제품 명세 (처음 한 번) | lead → **사람** | `docs/PRODUCT.md` (목적 · 대상 · 범위 밖, 용어, 전역 불변식 INV-G#, 슬라이스 순서) | **승인** |
| 1 | specify · clarify | spec_author | `specs/<###-기능>/spec.md` (FR-### · INV-# · 경계표, 가정 · 답은 `→ [결정 대기]`) | — |
| 2 | 품질 검토 1 (선택: low 생략 · 적합도 카드 표시, medium 이상은 5단계와 묶음 가능) | adversary | `reports/review/<슬라이스>-spec.md` (정본 `docs/cloud-sdd-workflow.md` §2) | — |
| 3 | 결정 | **사람** | `reports/decisions.md` 에 D-##, 명세의 `→ [결정 대기]` 를 `→ D-##` / `→ H#` 로 | **H1 · H2** |
| 4 | 테스트 설계 · 작성 | test_author | `tests/**` (머리말 `guards` · `technique` · `checklist`), GT 통과, 게으른 구현 검증 | — |
| 5 | 품질 검토 2 | adversary | `reports/review/<슬라이스>-tests.md` (`--scope tests`) | — |
| 6 | 승인 · 잠금 | **사람** 승인 → lead | `templates/h3-approval.md` 승인 → 직후 · 위임 전 `check_protected_paths.py --write-lock --wo <작업 ID>` · 커밋 · 기준 태그(annotated, 이동 금지) | **H3** |
| 7 | 구현 | implementer | `src/**` (격리 위임 `docs/isolated-delegation.md`). 지시서 머리말 `agent` · `family`(또는 `job` + `config/delegation.toml`) | — |
| 8 | 판정 | lead | `run_gates.py --role implementer --base <기준 태그> --slice <슬라이스> --wo <작업 ID>` + **diff 직접 읽기**. 같은 계열 구현을 판정할 때도 별도 세션 검토 1회 필수 | — |
| 9 | 품질 검토 3 (필수) | adversary | `reports/review/<슬라이스>-impl.md` (`--scope impl`) | — |
| 10 | 종료 · 병합 | lead (H9는 사람) · 병합은 **사람** | `templates/slice-closure.md`, 종료 태그(게이트 통과 · H9 미결 없음일 때 lead). 병합 · push 는 사람 | **병합** |

- **판정은 게이트만 한다.** 에이전트의 자기 보고("끝났다", "문제 없음")와 위임 도구의 SUCCESS 는 판정이 아니다. 검토자가 짚은 곳은 리드가 직접 읽는다.
- **뒤에서 검증**: `써 볼 수 있음` · `검증 중` 상태라도 완료(전체 판정 · 구현 검토 · H9) 전에는 병합 · 공개 · 배포하지 않는다.
- **검토 실제 실행 증적**: 검토는 실제 별도 세션이 실행한 것만 기록하고 세션 ID 를 남긴다(리드가 검토 결과를 대신 쓰지 않는다). 검토자를 실행하지 못하면 대체 규칙을 따르고, 그래도 안 되면 "미실행" 으로 보고하고 일감을 멈춘다(위험도 low 에서 허용된 S2 명세 검토 생략은 유지).
- **대기 중 비동기 진행**: 외부 검토나 긴 판정을 기다리는 동안 의존 없는 일(다른 준비 슬라이스 · 읽기 조사 등)을 진행한다(병렬을 의무로 두지 않으며 판단 기준은 `docs/slice-graph.md` §3).
- **반복 실패 원인 분류**: 같은 실패가 반복되면 다시 고치기 전에 원인이 명세 · 테스트 · 구현 · 환경 중 어디인지 먼저 나눈다(`docs/slice-lifecycle.md` §4).
- **사람 소통**: 물을 것은 **모아서 한 번에** 묻는다(멈춤 횟수 = KPI). **방향 확인 먼저**: 모호하면 방향만 묻고 멈춘다(답 전 `PRODUCT.md` 초안 · 명세 · `B-##` · 적합도 카드 금지; 분명하면 멈추지 않음; 방향 확정 후 대상 겹침 · 제외 · 실패 예외를 한 번 묻는다). **쉬운 말**: 내부 양식 이름 · 사용자가 쓰지 않은 전문 용어는 풀어 쓴다. **되돌리기 어려운 결정**: 추천만 하지 말고 실제로 생길 일을 보여주고 따로 확인한다. **느낌만 있는 요청**: 비유 대신 실제 사용 장면을 보여주고 고르게 한다.
- **읽기 조사 위임**: 넓은 파일 탐색 · 구조/호출 관계 · 규칙 대조 · 로그 수집은 리드가 먼저 정독하지 않고 읽기 전용 워커에 맡기되, 준비 · 대기 비용이 더 크면 직접 한다. 지시에는 질문 · 허용 읽기 범위 · 제약(읽기 전용) · 반환(결론 / 근거 파일:줄 / 영향 / 미확인)만 담고 실행 뒤 작업 사본 변경 0을 확인한다. 리드는 판단 근거 줄 · diff 만 확인하며 요약은 검토나 판정이 아니다.

#### 구현자가 스스로 정한 곳 처리

구현자가 일부러 고치지 않은 곳과, 고치면서 명세에 없는 동작을 고른 곳은 모두 **제안**이다. 리드가 항목마다 코드와 명세를 직접 확인해 확정하고, 결론과 근거를 남긴다.

1. "이미 막혀 있다" · "영향이 없다"는 이유는 코드에서 확인한다. 맞으면 확정하고, 틀리면 다시 맡긴다.
2. 명세에 답이 있으면 그 문장을 근거로 따른다. 제안이 명세와 어긋나면 다시 맡긴다.
3. 명세에 답이 없고 사용자가 보거나 겪는 결과가 달라지면, 리드가 정하지 않고 사용자에게 묻는다. 명세 문장을 넓혀 해석한 것은 답이 아니다. 질문에는 각 선택에서 실제로 생길 일을 쓴다.
4. 나중에 쉽게 바꿀 수 있는 세부(문구, 표시 위치, 안내가 사라지는 시점 등)는 묻지 않는다. 사용자가 이미 말한 뜻에 맞는 가장 단순한 방법으로 리드가 정하고 한 줄로 알린다. 답을 받은 결정에 딸린 세부도 같다.

- 사용자의 답은 기존 방식대로 `reports/decisions.md` 의 `D-##` 와 명세에 적는다. 새 기록 파일은 만들지 않는다.
- 사용자를 기다리는 동안 명세가 분명한 나머지 수정은 계속한다.

### 3. 독립 품질 검토자 · 변이 분류자 안내

이 절은 `adversary` 또는 `mutation_auditor` 역할을 받은 세션에 적용된다. 쓰기는 `reports/**` 만 허용되며 `src/` · `tests/` · `specs/` · `config/` · `harness/` 는 읽기만 한다. 판정 · 지적 기준은 `templates/quality-review.md` 공통 지시를 따르고(`review_run.py` 가 자동 첨부), 최종 `PASS` 는 새 세션에서만 유효하다.

| 시점 | 읽을 것 | 찾을 것 | 산출물 |
|:---|:---|:---|:---|
| 명세 뒤 (선택) | `specs/<기능>/spec.md` | 빠진 요구 · 모순 · 테스트 불가능 요구 · 추천 답으로 덮인 질문 + 실제 피해 결함 | `reports/review/<슬라이스>-spec.md` |
| 테스트 뒤 (H3 전) | `tests/**`, 명세 | **가장 게으른 구현**(상수 반환 · 조건 하나 · 경계 무시) 통과 여부 · 승격 경계 누락 · `guards` 불일치 · 피해 빈틈 | `reports/review/<슬라이스>-tests.md` |
| 구현 뒤 (판정 뒤) | `git diff <기준 태그>..HEAD -- src/`, `reports/gate_report.json`(`s9_review_input.exception_admitted_tests` 포함) | **사례 맞추기** · 요구에 없는 동작 · 쓰기 범위 밖 변경 · 실패 경로 기록 누락 · 데이터 오염 위험 · 예외 사유(`repro` · `boundary` · `independent`) 입장 테스트의 문서 인용(`INC-#` · `D-##` · `DEF-##` · `spec.md` 경계 표) 관련성 | `reports/review/<슬라이스>-impl.md` |
| 변이 분류 | 살아남은 변이 목록 | 등가 변이인지 · 테스트가 약한지 (근거와 함께) | `reports/review/<슬라이스>-mutants.md` |

- 보고서는 ID · 등급 · 검토 항목 · 실제/예상 · 분류 · 피해 시나리오 · 해결 방향("테스트 추가" 또는 "명세 관리") · 근거(파일:줄)를 담는다. 지적 건수는 검토 품질의 지표가 아니다.
- 공격 사례는 **코드 블록으로 제안만** 한다. 검토 예산(위험도 프로필) 안에서 일하며 승격 규칙에 맞지 않는 코너 케이스는 스스로 기각한다(근거 = 규칙). 명세 · 결정이 정하지 않은 것은 "정책 공백"으로 따로 모은다. 확인하지 못한 것은 "확인 안 함"으로 적는다.
- 코드를 고치지 않으며 통과 여부는 게이트와 리드가 정한다 — 검토자는 검토 판정(`PASS` · `REVISE`)만 낸다.

### 4. 도구별 주의점

- **Claude Code**: 루트 `CLAUDE.md` 의 `@AGENTS.md` 로 이 파일을 자동 불러온다.
- **Codex CLI**: 로컬 CLI 검토(`review_run.py --agent codex`)는 전역 설정이 `persistent` 일 수 있으므로 기본 노력 강도 `--effort medium` 을 사용한다(`review_run.py` 기본값 `medium`, 필요 시 `--effort high` 상향).
- **클라우드 / 로컬**: 클라우드 세션은 로컬 CLI 위임을 직접 실행하지 않으므로 위임 · 하네스 상류 수정은 로컬에서 실행한다. 공유는 `slice/<슬라이스>` 브랜치 · 단계별 커밋으로 한다.

### 5. 핵심 명령어 (KPI · 기록 · 검증)

```sh
python harness/mark.py wait-start <H1|H2|H3|H9|DEC|MERGE> --wo <작업 ID>   # 직접 사람 승인 (실제 대기 측정)
python harness/mark.py wait-end   <같은 구간> --wo <작업 ID> --decisions <결정 수>   # 위임 승인은 wait-end 만 --delegated
python harness/kpi.py            # reports/kpi.md
python harness/kpi.py --timing   # reports/tdd-timing.md (단계별 UTC · 시간)
python harness/mark.py classify "<근거>" --wo <작업 ID> --tier <T1|T2|T3> --risk <low|medium|high> --basis prospective --by lead
python harness/mark.py session --wo <작업 ID> --role <test_author|implementer> --value <세션 ID>   # 역할 세션 기록
python harness/mark.py review <검토자> --role adversary --round <N> --defects <K> --wo <작업 ID> --scope <tests|impl> --head <커밋> --session <세션 ID> --tests <ran|not_run|refused>   # --from-status · --tests 선택
python adapters/tools/review_run.py --agent <에이전트> --prompt-file <지시> --out <결과.md> --cwd <근거 묶음> --model <모델> --archive-prompt reports/review/prompts   # Codex 기본 --effort medium
python adapters/tools/review_run.py --agent <감사할 에이전트> --doc-audit <문서> --cwd . --out <저장소 밖 결과.md>   # 문서 감사
python adapters/tools/collect_usage.py --agy-find <대화 ID> --wo <작업 ID> --role implementer --round <N> --tier <T> --risk <R>   # 예비 --speculative
python harness/mark.py amend-usage --wo <작업 ID> --run-id <실행 ID> --round <회차> --reason "<이유>"   # 사용량 회차 정정
python harness/mark.py amend-cause "<근거>" --wo <작업 ID> --run <gate_run 의 run_file> --cause test --by lead   # 판정 원인 정정
python harness/step.py --slice <슬라이스> [--check delegate [--speculative]|--check close|--closure-draft]
python harness/slice_rebase.py --wo <작업 ID> --onto <잠금 커밋> --worktree <작업 트리>   # 수동 태그: mark.py base-tag
python harness/rules.py status   # 새 규칙 버전 확인 (적용: python harness/rules.py sync --wo <WO>)
python adapters/tools/check_handoff_state.py --base <점검 기준>   # 문서 편집 뒤: HANDOFF 상태: 줄은 lead 만
```

### 6. 하네스와의 경계

- `reports/events.jsonl` 은 커밋한다. 이어 가기 정보는 **저장소 안에만** 둔다(`docs/HANDOFF.md`).
- 하네스 결함은 여기서 고치지 않는다 → `docs/harness-sync.md` 3절.
