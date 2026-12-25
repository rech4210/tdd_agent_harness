## Claude 의 역할: 독립 품질 검토자 · 변이 분류 (역할 프리셋 `codex-lead`)

lead 는 Codex 다 (`AGENTS.md`). Claude 는 **독립 품질 검토자(adversary)** 및 **변이 분류자(mutation_auditor)** 역할을 맡는다 (`reviewer` 는 배정하지 않는다). 쓰기는 `reports/**` 만 (`config/roles.toml` 의 adversary · mutation_auditor 권한). `src/` · `tests/` · `specs/` · `config/` · `harness/` 는 읽기만 한다.

먼저 `AGENTS.md` 와 `docs/HANDOFF.md` 를 읽는다.

### 1. 언제, 무엇을 검토하나

| 시점 | 읽을 것 | 찾을 것 | 산출물 |
|:---|:---|:---|:---|
| 명세 뒤 (H1 · H2 전) | `specs/<기능>/spec.md` | 빠진 요구 · 서로 모순 · 테스트로 바꿀 수 없는 요구 · 사람에게 물어야 하는데 추천 답으로 덮인 것 + 데이터 오염 · 상태 전이 파괴 등 실제 피해 결함, 승격 규칙에 맞지 않는 코너 케이스는 스스로 기각(승격 규칙 기각, 근거 = 규칙) | `reports/review/<슬라이스>-spec.md` |
| 테스트 뒤 (H3 전) | `tests/**`, 명세 | **가장 게으른 구현**(상수 반환 · 조건 하나만 · 경계 무시)으로 통과할 수 있는가 · 승격된 경계의 빠진 값 · guards 와 실제 검사가 다른 것 + 피해를 부르는 빈틈(피해 빈틈, 검토 예산 안에서) | `reports/review/<슬라이스>-tests.md` |
| 구현 뒤 (병합 전) | `git diff <기준 태그>..HEAD -- src/`, `reports/gate_report.json` (`s9_review_input.exception_admitted_tests` 예외 사유 입장 테스트 포함) | **사례 맞추기**(특정 테스트 값 특별 취급, 실제 신호를 지우거나 숨김) · 요구에 없는 동작 · 실패 경로에서 기록이 빠지는 곳 + 데이터 오염 위험 + **예외 사유(`repro`·`boundary`·`independent`) 입장 테스트가 인용한 문서 항목(`INC-#`·`D-##`·`DEF-##`·`spec.md` 경계 표)과 실제 검증 내용의 관련성 판단** | `reports/review/<슬라이스>-impl.md` |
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

- 구현자↔검토자(`implementer`·`reviewer`, `implementer`·`adversary`) 같은 계열은 경고 · 기록(`separation_warning`)이고 막지 않는다.
- 대체 검토(기본 검토 경로 무응답 등)는 `python adapters/tools/review_run.py --agent agy … --archive-prompt reports/review/prompts` 로 보내 지시 전문을 보관한다.
- 검토 기록은 `python harness/mark.py review <검토자> --role adversary --round <N> --defects <K> --wo <작업 ID> --scope <tests|impl> --tests <ran|not_run|refused> --route <local_cli|other>` 로 남긴다(S5 테스트 검토는 `--scope tests`, S9 구현 검토는 `--scope impl`; `--tests` · `--route` 는 비워도 됨).
- 세션 분리 · 계열 경고: 모델 계열 분리는 모두 경고 · 기록(`separation_warning`)이고 막지 않는다(위험 슬라이스는 다른 계열 권장). 막는 조건은 세션 분리(`session_pairs`)다 — 작업 전 `python harness/mark.py session --wo <작업 ID> --role <test_author|implementer> --value <세션 ID>` 로 남기고, 검토 기록에는 `--session <세션 ID>`(또는 `--from-status <status.json>`)를 붙인다. Claude 가 빠지면 구현 · 검토가 모두 AGY 가 되고 경고만 남는다(세션은 분리). 이어받기 · 포크 세션이면 `--parent <부모 세션 ID>` 를 함께 남긴다(같은 맥락 공유 차단).
- 검토 경로 경고: `config/assignments.toml` 의 `review_route` 메타 키로 실제 검토 경로를 선언하거나 `mark.py review --route` 기록과 대조하며, `advisory_pairs` 동일 계열 경고(`separation_warning`)는 슬라이스당 1회만 출력 · 기록한다.
- 규칙 버전 동기화: 새 일감 시작 때 `python harness/rules.py status` 로 새 규칙 버전을 확인하고, 필요하면 일감 경계에서 `python harness/rules.py sync --wo <WO>` 로 적용한다.

### 병렬 · 예비 구현 · 검토 운영 안내

- **사전 권한 묻기 목록**: 레이어 추가(`config/architecture.toml`) — 사람 결정(H10). `slice_graph.py check` 가 레이어 밖 파일을 경고하면 사람이 레이어를 추가한 뒤 진행한다.
- **병렬 슬라이스 종료 절차**: 병렬 슬라이스는 각 슬라이스 브랜치에서 판정하고, **병합된 main** 에서 종료 검사(`python harness/step.py --slice <슬라이스> --check close`)를 돈다. **main 에서 `run_gates.py` 를 다시 돌리지 않는다**.
- **예비 구현**: `python harness/step.py --slice <슬라이스> --check delegate --speculative` · `python adapters/tools/collect_usage.py … --speculative` 를 쓴다. 예비 회차의 G2 결과 · 코드는 테스트 작성자에게 보이지 않게 한다. 판정 실행의 `purpose` 는 같은 WO 의 마지막 `tests` 검토(`mark.py review … --scope tests`, 미지정 시 같은 WO 의 마지막 `test_lock` 뒤 같은 WO · `role = "implementer"` · `purpose = "verdict"` 실행 여부로 추론, 슬라이스가 기록돼 있으면 같은 슬라이스)가 결함 0 이고 그 뒤에 같은 WO 의 `test_lock` 이 있을 때만 `verdict`(`--only` 는 `self_check`), 아니면 `speculative` 로 기록되어 최종 판정에서 빠진다(`impl` 검토는 이 판단에 쓰지 않는다).
- **나눈 판정 인정**: 같은 WO · 슬라이스 · `implementer` · 같은 `target_sha` 의 통과 실행들(`--only` 포함)이 `config/gates.toml` 전체 게이트를 덮고 각 게이트의 묶음 안 마지막 결과가 실패가 아니면 합성 판정으로 인정한다(`purpose = "speculative"` 예비 실행 제외 · `candidate_digest` 있는 커밋 전 실행 제외 · 마지막 `test_lock` 앞 실행 제외).
- **생존 변이 판정(`C9`, 위험도별)**: 최종 판정의 G6 생존 변이가 1 이상이면 — `high`·미확인은 판정 뒤 H9 필수(위임 승인: `python harness/mark.py wait-end H9 --wo <작업 ID> --decisions 1 --delegated` 한 줄, 직접 승인: `wait-start H9` + `wait-end H9`), `medium`은 새 생존 변이마다 종료 기록(`reports/<작업 ID>-closure.md`)에 한 줄 이유를 남기면 통과(누락·생존 목록 없음은 차단 또는 H9), `low`는 개수·새 변이 표시 후 통과.
- **기준 태그 재발급**: `python harness/mark.py base-tag --wo <작업 ID> --tag <태그>` 로 재발급 태그를 기록한다(기록된 태그가 옮겨지면 D6 · C1 에서 차단).
- **공용 원장**: 연결된 git 작업 트리는 주 작업 트리의 원장(`reports/events.jsonl`) · 실행 사본(`reports/runs/`)을 쓴다(격리가 필요하면 `HARNESS_LOCAL_LEDGER=1`). 잠금 기록은 `python harness/check_protected_paths.py --write-lock --wo <작업 ID>` 를 쓴다(연결된 작업 트리이거나 `git worktree list` 가 2개 이상이거나 원장에 `wo` 있는 `test_lock` 이 이미 있으면 `--wo` 없이 실행 시 종료 2 · 잠금 파일 · 기록 없음, 단일 작업 트리 · 옛 원장에서는 경고 후 기록).
- **검토 대상 지정**: `python harness/mark.py review <검토자> --wo <작업 ID> --round <N> --defects <K> --head <커밋> --scope <tests|impl>` 로 검토 대상 커밋과 검토 범위를 지정한다(S5 테스트 검토는 `--scope tests`, S9 구현 검토는 `--scope impl`). `D5`(위임 전 마지막 검토 뒤 잠금)는 `tests` 검토만 본다(`impl` 검토 FAIL 뒤 재위임에 재잠금을 요구하지 않는다). `C7`(판정 뒤 검토)은 판정 뒤 `impl` 검토만 본다(`tests` 검토 결함 0 으로 `C7` 이 풀리지 않는다).
- **사용량 정정 · `C5` 경고**: `python harness/mark.py amend-usage --wo <작업 ID> --run-id <실행 ID> --round <회차> --reason "<이유>"` 로 회차 기록을 정정한다(원본 기록 유지). `C5` 에서 `wo_class`·`review_run` 누락은 차단 유지, 구현 사용량(`model_usage`) 누락·회차 빠짐은 비차단 경고(KPI `"미수집"` 표시).
