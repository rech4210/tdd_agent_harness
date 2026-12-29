# 슬라이스 생명주기

슬라이스 = 한 번에 구현 · 판정 · 병합하는 수직 한 조각. 슬라이스 통과는 **병합 가능**을 뜻하고, 릴리스는 전체 게이트 통과가 기준이다. 슬라이스 판정은 **그 슬라이스를 닫은 시점의 커밋에서만** 의미가 있다: 닫힌 슬라이스의 테스트 선택을 이후 코드에 다시 적용해 커버리지 · 변이가 떨어지는 것은 결함이 아니다 (공유 파일이 이후 슬라이스에서 커지므로).

> 처음 만들기, 지금 상태, 검사, 업그레이드는 `python harness/cli.py`(`start` · `status` · `check` · `upgrade`)로 한다. 잠금과 기록은 각 명령(`python harness/check_protected_paths.py --write-lock --wo <WO>`, `python harness/mark.py`)으로 실행한다.

## 1. 흐름 · 2. 단계 (정본 참조)

슬라이스 상태 기계(P · S0 ~ S10)와 전체 단계 표의 **정본**은 [클라우드 SDD 워크플로 §2](cloud-sdd-workflow.md#2-상태-기계)다. 이 문서는 슬라이스 등록 · 위임/종료 절차 · 워크트리 정리 · 게이트 목록(§3) · 실패 귀속(§4) · 생존 변이 분류(§5) · git 체크포인트(§6)를 다룬다.

### 슬라이스 등록 순서 (사람 소유, H10)

슬라이스 범위 판정(`run_gates --slice <ID>`, `step.py --slice <ID>`)은 등록이 끝나야 쓸 수 있다. 등록 전에 `--slice` 없이 돌리면 **전체(릴리스) 게이트**다 — GT 가 과거 슬라이스 요구까지 보고 `deferred` 를 허용하지 않는다.

1. `python harness/new_slice.py --slice <ID> ...` — slices · 배정 블록을 출력한다(`implementer` 를 배정했을 때만 지시서 초안을 함께 출력하며, 미배정이면 리드 직접 구현 안내와 함께 지시서 초안을 생략한다; `--omit-mutation-config` 지정 시 중복 `mutation_config` 절 생략 가능)
2. `config/slices.toml` 에 `[slice.<ID>]`(파일 · 위험도 · 게이트 `override.*` · `skip`; 변이 대상은 `files` 와 `tests` 또는 `override.G2` 에서 자동 도출되며 `also_copy` 등 추가 키가 필요할 때만 `mutation_config` 에 적는다. 붙여 넣을 도구 설정은 `python harness/run_gates.py --print-mutation-config --slice <ID>` 로 확인)
3. `config/assignments.toml` 에 `[slice.<ID>]`(역할별 에이전트 · status. `implementer` 를 비우면 리드가 직접 구현하며 규칙 v3 에서 `test_author↔implementer` 같은 세션이 허용된다; 위험도 `high` 는 구현자 · 시험 작성자 세션 분리를 권한다. **기존 소비 저장소는 `upgrade.py` 단독으로 `config/roles.toml` 이 바뀌지 않으므로 첫 세션·검토 기록 전 `python harness/rules.py sync --wo <WO>` 로 v3 전환**)
4. G1 이 허용되지 않은 import 로 실패하면 `config/architecture.toml` 허용 목록(이미 허용된 접두 아래의 import 는 고칠 필요 없음)
5. 잠금 · 기준 태그 전 사전 점검: 저장소 밖에 둔 버리는 참조 구현으로 `python harness/preflight_gates.py --ref-dir <저장소 밖 폴더> --slice <ID>` 를 실행해 슬라이스 범위 · 레이어 제외 · 변이 설정 · `.gitattributes` 줄바꿈 · 추적성 누락을 원본 무변경 상태로 한 번에 확인한다

등록 전 임시 작업은 `--only` 로 슬라이스와 무관한 게이트(예: `GC,G1,G2`)만 돌린다. GA 는 `work_orders/` 의 지시서 머리말이 가리키는 배정을 보므로, 초안 지시서를 저장했다면 배정 등록 전에는 실패할 수 있다.

### 모듈화 · 단위 테스트 위생 (조사 단서)

- 함께 바뀌는 이유가 같은 코드는 모아 둔다. 서로 독립적으로 바뀌는 책임이 한 파일에 쌓이거나, 핵심 판단을 시험할 때마다 실제 시간·네트워크·프로세스가 필요하면 경계 분리를 검토한다.
- **기능 변경과 독립적으로 진행할 수 있는 구조 개편**은 동작을 보존하는 별도 슬라이스로 분리한다. 파일 크기만으로 나누지 않으며, 분리로 호출 관계와 변경 지점만 늘어나면 유지한다.
- 기존 공용(`shared`) 파일을 수정할 때는 계속 덧붙이는 이유와 분리했을 때 줄어드는 변경·변이 범위를 비교한다.
- **줄 수와 비용 순위는 조사 단서다.** 독립적인 변경 이유와 분리 효과가 없으면 유지한다.
- **실제 연결·종료·시간 경계를 지키는 시험은 유지한다.** 비용만으로 반려하거나 검증 범위를 줄이지 않는다.
- **비용 진단은 판정에 사용하지 않는다.** 변이 대상·분모·기존 시험 우선 순서·입장 증명·생존 판정은 그대로 유지한다(`docs/sdd-integration.md` §13 · `docs/test-meaning.md`).

### 위임 전 체크리스트 · 종료 순서

`step.py --check delegate` 의 D2 · D3 · D5 · D6 을 한 번에 통과하는 순서다. 위에서부터 차례로 하면 막히지 않는다.

위임 전 체크리스트 (lead):

1. **분류** — lead 가 위험도를 판단해 기록한다: `python harness/mark.py classify "<근거>" --wo <WO> --tier <T1|T2|T3> --risk <low|medium|high> --basis prospective --by lead`. 슬라이스에 `config/slices.toml` 사전 등록 `risk` 가 있으면 그 값을 근거에 인용한다. 사용자는 최종 보고의 분류 목록을 사후 확인하고, 이견이면 새 분류를 `--by user` 로 기록한다(둘 다 유효, 마지막 기록이 현행).
2. **S5 테스트 검토 기록** — `python harness/mark.py review <검토자> --wo <WO> --role adversary --round <N> --defects <K> --new-defects <M> --scope tests --from-status <검토.status.json>` (D3; 상태 파일 없이 기록 시 `--session <세션 ID>`).
3. **잠금** — 마지막 검토 기록 *뒤에* `python harness/check_protected_paths.py --write-lock --wo <WO>` (D5). 검토를 더 기록하면 다시 잠근다.
4. **커밋과 기준 태그** — 잠금 파일(배정된 일감이면 지시서 포함)을 커밋하고 `git tag -a <기준 태그> -m "<잠금 확정>"` (D6). 기존 태그는 옮기지 않는다.
5. `python harness/step.py --slice <ID> --check delegate` 가 0 이면 구현을 시작한다(`implementer` 미배정이면 리드가 직접 구현하며 위임용 지시서를 쓰지 않는다. **겸임 시 `mark.py session` 을 `--role test_author` · `--role implementer` 둘 다 같은 세션 ID 로 기록**하고, 구현 중에는 리드도 `src/**` · `reports/**` 외(`docs/HANDOFF.md` · `tests/**` · `specs/**`) 수정 금지 — 위반 시 G0 실패. 시험 오류를 발견해도 몰래 고치지 않고 재승인 · 재잠금).

종료 순서 (lead): 구현 반영 → **커밋 → G6 을 뺀 정식 부분 판정**(`python harness/run_gates.py --role implementer --base <기준 태그> --slice <ID> --wo <WO> --only <G6 제외, GT 포함> --admission-base <시험 작성 전 커밋(예: 선행 closed 태그 · S4 GT 기준 커밋)>`, `--feedback` 아님; 공식 H3 순서 `tests` 커밋 B → 잠금 커밋 C=`base_tag` 에서 `<기준 태그>^1`(B)이나 시험 작성 도중의 중간 커밋은 금지한다 — 비명시 자동 해석은 0개 계산 시 앞선 S4 GT 와 불일치하면 GT · G6 모두 차단하고(이전 S4 GT 기록 없는 단독 G6 의 `lock_parent` 는 경고), 명시 `--admission-base` 는 S4 GT 대조를 생략하고 우선 적용되어 신규 시험 0개이면서 범위 안 테스트가 이미 모두 있을 때만 차단하므로(선행 `closed` 태그와 같은 유지보수 기준 제외) 반드시 **최초 시험 작성 전 커밋(A) 또는 선행 `closed` 태그**를 지정한다; 커밋 전에 돌린 판정은 evidence dirty · target_sha 이후 변경으로 C1 · C6 에 걸린다) → **S9 독립 구현 검토**(`review_run.py --scope impl --cwd <대상 Git 저장소 또는 별도 워크트리> --gate-report <사전 부분 판정 보고서 경로>` — 정식 S9 `--scope impl` 은 비Git 정적 근거 묶음이 아닌 깨끗한 Git 저장소/워크트리 `--cwd` 필수 — 로 새 시험 · 인용 근거 자동 첨부 및 `.status.json` 에 `s9_delivered_tests` · `s9_gate_target_sha` 기록; 첫 회차는 요구사항마다 전수 지적; 미확인 · 무관 근거가 하나라도 있으면 `확인 필요` · `수정` 지적 후 `판정: REVISE`, `PASS` 금지) → **통과한 같은 커밋에서 G6 단독 실행 + `python harness/test_meaning.py s9-input --gate-report reports/gate_report.json --check-review <검토.status.json>` 대조**(후속 검토 시 `--check-review` 반복 지정; `valid` · `verdict == PASS` · `fresh_session` · `head_sha` · `head_dirty == false` · `s9_delivered_tests` · `s9_gate_target_sha` · `s9_gate_dirty == false` 검사; G6 이 몇 분이면 병행 가능하나 같은 작업 폴더에서 병행하면 G6 이 `reports/` 를 갱신해 `review_run.py` 의 쓰기 금지 지문 검사에 걸리고 `reports/gate_report.json` 도 덮어쓰므로 검토용 별도 체크아웃/워크트리에서 `--gate-report` 를 호출자 CWD 기준 사본 또는 `reports/runs/<pre-g6>.json` 경로로 지정, 그렇지 않으면 순차 실행; 오래 걸리면 검토 뒤 실행; 커밋이 바뀌면 G6 버림; 빠진 시험만 후속 새 독립 세션이며 프롬프트에 `## S9 검토 필수 확인` 제목을 손으로 복사하지 말고 `adapters/tools/review_run.py --scope impl --gate-report reports/gate_report.json --s9-only-test <누락 nodeid>` 반복 지정 사용(G6 보고서 기준); **조기 S9 와 G6 사이에는 `docs/HANDOFF.md` 를 수정·커밋하지 않음** — 커밋 SHA 변경으로 합성 판정·`s9-input --check-review` 실패, 기준 태그 전 S6 또는 합성 판정 뒤 S10 종료 커밋에서만 갱신) → 종료 기록(`reports/**` · `docs/HANDOFF.md` 만; C6 은 다른 슬라이스 소유·도구 설정·통과 판정이 있는 새 슬라이스도 허용하지만, C7 검토 재사용은 `reports/**` · `docs/HANDOFF.md` 만 허용한다) 커밋 → `python harness/step.py --slice <ID> --check close` → 종료 태그. C5 는 작업 분류(`wo_class`, prospective) · `review_run` 누락만 차단하며, 구현 사용량(`model_usage`, `python adapters/tools/collect_usage.py`) 누락 · 회차 빠짐은 비차단 경고다(KPI `"미수집"` 표시).

### 병합 후 워크트리 정리 절차

1. 브랜치가 `main` 에 병합됐는지 확인한다 (`git branch --merged main`).
2. 미커밋 변경 · 미추적 파일이 없는지 확인한다 (`git status`).
3. 그 작업 트리 원장에만 있는 줄이 있으면 주 작업 트리의 `reports/events.jsonl` 에 모두 들어 있는지 확인한다. 연결된 작업 트리는 기본으로 주 원장을 쓰므로 `HARNESS_LOCAL_LEDGER=1` 을 썼거나 작업 트리의 `events.jsonl` 이 따로 바뀐 경우가 대상이다.
4. `git worktree remove <경로>` 로 정리한다. 거부되면 이유를 먼저 확인하고, `--force` 는 1~3을 모두 확인한 뒤에만 쓴다.

- 브랜치와 종료 태그는 지우지 않는다.
- `git worktree prune` 은 **이미 사라진 폴더의 기록만** 정리한다.

## 3. 게이트 (순서가 의미를 가진다: 싸고 빠른 검사 → 비싸고 느린 검사)

| ID | 게이트 | 왜 | 값의 소유 |
|:---|:---|:---|:---|
| GA | 역할 배정 제약 | 기본 차단 = 세션 분리(`session_pairs`) · 지시서(`agent`/`family`/`job`) · 관리 구간 무결성. 모델 계열 분리는 기본값에서 권장·경고(`advisory_pairs`) | 배정 = 프로젝트 |
| G0 | 보호 경로 · 우회 패턴 · 테스트 잠금 | 구현자가 테스트나 게이트를 고쳐 통과하는 경로를 먼저 막는다 | 우회 패턴 = 어댑터, 보호 경로 = 프로젝트 |
| GS | 일감 그래프 선언 | `config/slices.toml` 순환 의존 · 미잠금 계약 참조 · 잠긴 계약 무단 변경 · 타 슬라이스 소유 파일 침범 차단 | 선언 = 프로젝트 |
| GT | 요구 추적성 (SDD) | 명세의 요구마다 지키는 테스트가 있고, 테스트가 인용한 ID 가 명세 · 결정에 있으며, 명세의 추측(가정 · 명확화 · NEEDS CLARIFICATION)이 사람 결정 없이 테스트로 내려가지 않았는지 | 명세 · 결정 = 프로젝트 |
| GC | 헌법 = 설정 | 에이전트가 읽는 헌법(.specify/memory/constitution.md)이 판정 설정(config/*.toml)과 다르면, 에이전트는 자기를 판정하는 규칙을 모른 채 일한다 | 설정 = 프로젝트 |
| G1 | 구조 규칙 (레이어 · 금지 호출 · 테스트 도구 import 금지) | 구조가 무너지면 Fake 기반 테스트의 전제가 무너진다 | 레이어 규칙 = 프로젝트 |
| G2 | 단위 · 성질 · 유스케이스 · 계약(Fake) | 불변식 대부분을 빠르게 검사 | — |
| G3 | 분기 · 함수 커버리지 | "실행되지 않은 코드 · 한 번도 호출되지 않은 함수"를 찾는 용도로만 | 임계값 · 대상 = 프로젝트 |
| G4 | 인수 시나리오 | 단위 테스트가 놓친 조립 오류 | — |
| G5 | 통합 (실제 자원 계약 · 동시성) | Fake와 실제가 같은지, 구조적 보증이 있는지 | 필요한 환경 = 프로젝트 |
| G6 | 변이 점수 | 테스트가 결함을 실제로 잡는지 | 임계값 · 등가 규칙 켜기 = 프로젝트 |
| G7 | 정적 품질 (복잡도 · 타입 · 보안 스캔) | 다음 작업자의 비용을 지킨다 | 상한 · 대상 = 프로젝트 |

공통 장치(하네스): 이전 산출물 삭제, 게이트 하위 프로세스의 환경 변수 강제(서비스 환경과 **다른** 값), 게이트 단위 시간 제한, 슬라이스 범위 밖 게이트의 명시적 SKIP.

## 4. 판정 실패의 귀속

| 원인 | 판단 근거 | 처리 | 구현자 KPI |
|:---|:---|:---|:---|
| 구현자 | 잠긴 테스트 · 지시서대로면 통과 가능했다 | 실패한 게이트 이름과 메시지만 구현자에게 전달 (`max_rounds` 안에서) | 포함 |
| 테스트 누락 | 명세를 지키는 다른 구현과 구별하지 못하거나, 막아야 할 구현을 통과시킴 | 테스트 보강 → H3 재승인 → 재잠금 → 재판정. **구현자에게 돌려보내지 않는다** | 제외 |
| 하네스 | 게이트 · 실행기 · 측정 범위 결함 | 문제 기록 → 사람 결정(H10) → 수정 → 재판정 | 제외 |
| 환경 | OS · 도구 · 위임 도구 | 문제 기록 → 우회 · 수정 | 제외 |

## 5. 생존 변이 분류 (mutation triage)

| 유형 | 판단 | 처리 |
|:---|:---|:---|
| 테스트 누락 | 변이가 명세상 다른 동작인데 테스트가 구별하지 못함 | 테스트 보강(예: 07 속성 보존, 03 맞닿는 경계) → H3 재승인 · 재잠금 |
| 등가 의심 | 두 프로그램의 동작이 같아 보임 | 변이 분류자(테스트 작성자와 다른 계열)가 분류 → 사람이 판정(H9) |
| 반복되는 등가 유형 | 같은 유형을 사람이 매번 같은 답으로 판정 | 결정(D-xx)으로 **등가 규칙**을 정하고 하네스가 기계로 적용. 제외한 변이는 보고서에 하나씩 적는다. 보수적으로(확실한 형태만) |
| 실행 환경 의존 | 실행 기계의 환경이 서비스 환경과 같아서 결과가 같았음 | 게이트 환경을 서비스와 다른 값으로 고정 (H10) |
| 동작으로 구별 불가 | 다른 결정 때문에 결과가 달라지는 입력이 정의역에 없음 | "잡지 않는 것"으로 기록. 원칙 위반이면 검토자 · 레드팀의 영역 |

## 6. git 체크포인트

| 태그 | 시점 | 메시지 (한 줄, "무엇이 증명되었나") |
|:---|:---|:---|
| `{compact}-base` (예: `wo01-base`) | 테스트 잠금 + 지시서 확정 커밋 | 예: "테스트 <N>건 잠금, 지시서 확정" |
| `{compact}-closed` (예: `wo01-closed`) | 종료 기록 커밋 | 예: "첫 실행 통과, 하네스 수정 없음" |

기본 태그 패턴은 `config/gates.toml` `[harness]` 의 `base_tag` / `closed_tag` (`{compact}` = 작업 ID 를 소문자로 바꾸고 `-` 제거, 예: `WO-01` → `wo01-base` / `wo01-closed`).

| 규칙 | 내용 |
|:---|:---|
| annotated | `git tag -a`. 경량 태그를 쓰지 않는다 |
| 누가 | 커밋 · 로컬 태그는 lead. 기준 태그는 사람의 H3 승인 직후 · 위임 전에만 단다. **기존 태그를 옮기거나 지우지 않는다**(기준 태그는 G0 판정의 기준점). push · 병합은 사람 지시로만 |
| 기준 태그 = 판정 기준 | 게이트의 `--base`와 리드타임 시작점이 기준 태그다. 지시서 확정 뒤 하네스 · 보고서 커밋이 쌓여도 기준은 움직이지 않는다 |
| 재잠금 시 | 테스트를 고쳐 재잠금하면 새 기준 커밋에서 판정한다. 기준 태그를 옮기지 말고 경과를 종료 기록에 적는다 |
| 실패 · 되돌림 | 태그를 달지 않는다. 문제 기록에 남긴다 |
| 단계 중 판정 변화 | 같은 입력의 판정이 단계 중에 바뀌면 그 단계를 닫지 않는다 |
| 이름 규칙 | 태그 패턴은 프로젝트 설정(KPI 집계가 읽는다) |
| 슬라이스 초안 | `python harness/new_slice.py --slice <ID> --title <제목> --files <a,b> --tests <t> --risk <low|medium|high> [--depends <ID>]` 는 slices · 배정 블록 · 지시서 초안을 출력만 한다(`--write` 면 `work_orders/` · `reports/` 에 파일, 덮어쓰기 없음). 설정 반영은 사람(H10). 게이트 덮어쓰기(`override.*`)는 직접 채운다 |
| 문서 감사 | 시점 = 사용자 승인 자료 · 리드나 세션 인계 · 여러 문서를 한꺼번에 고친 때(권장, 막지 않음). 감사 = 그 문서를 쓰지 않은 새 세션이 읽기 전용으로 `adapters/tools/review_run.py --doc-audit`. 편집 = 담당을 정하지 않음(lead 가 고쳐도 된다), 검증 = lead diff. 작은 수정은 diff 확인으로 끝낸다. 절차: `docs/isolated-delegation.md` §5 |
| 다음 일 판정 | 종료(S10) 뒤 리드는 묻지 않고 `python harness/resume.py` 를 부른다(리드와 독립). resume = 이어가기 · 시작 · 계획의 다음 행 명세(S1), wait = 사람 대기 · 병합 대기 · 의존 미충족, done = 남은 것 없음(보류 제외). 보류는 `slices.toml` `hold = "이유"` 또는 PRODUCT 상태 "보류". 무인 실행은 `--claim <실행ID>` 로 한 실행만 선점, Claude Code 는 Stop 훅 `--hook claude` 로 부를 수 있다(설치는 프로젝트별 결정) |
| 검토 계속 | 검토자는 첫 회차에 요구사항마다 훑어 찾은 문제를 모두 적고, 지적마다 도달 경로 · 기존 실패 · 영향 · 남은 위험을 남긴다(`templates/s5-test-review.md`). 재검토는 `차단` · `수정` · 해소되지 않은 `확인 필요` 가 남았을 때만 열며 앞 지적의 해소와 바뀐 부분 · 연결 경로에 집중한다(`권고` · `기록` 만이면 재검토 안 함). 다음 회차는 `python harness/review_continue.py --wo <ID> --round <N> --findings <파일.json> --record` 로 정한다: 보안 · 손실 · 명세(도달 가능) · 기존 실패가 남거나 이번에 고쳤으면 continue, 형식만 남으면 stop, 기본 예산(3)에 닿으면 수렴 · 회귀 0 일 때 최대 5회까지 자동 연장하고 같은 파일 연속 회귀(진동) 시에는 즉시 escalate(사람) |
| 증거 검사 | 위임 전 `python harness/step.py --slice <ID> --check delegate`, 종료 태그 전 `--check close`. 종료 1 이면 막힘 코드(D2 ~ D6 · C1 ~ C9)를 해소한 뒤 진행한다. C5 는 작업 분류(`wo_class`, prospective) · `review_run` 누락만 차단하고, 구현 사용량(`model_usage`) 누락 · 빠진 회차(`1..최대`) · 잘못된/혼재된 round 는 비차단 경고로 안내한다(KPI `"미수집"` 표시). C7(medium · high)은 판정 뒤 검토가 없으면 판정 앞 마지막 검토(결함 0)를 참조하되, 검토 시점 커밋과 판정 대상의 차이가 reports/** · docs/HANDOFF.md 뿐일 때만이다(코드 · 시험 잠금 · 게이트 설정이 바뀌면 재검토). C8 은 reports/decisions.md 에서 이 WO 에 배정된 결정의 지키는 테스트 칸(tests/ 경로 · 이월 → WO-NN · 변경 → D-NN · (없음: 이유))을 본다(`python harness/approvals.py --wo <WO>`, 게이트 기준 변경 · 사후 확인 대기 · 만료 조건은 evidence.approvals 보고). C9 는 G6 생존 변이 ≥ 1 일 때 위험도별로 처리한다: `high` · 미확인 = 판정 뒤 H9 사람 판정 필수(위임 승인 `wait-end H9 --wo <WO> --decisions <N> --delegated` 한 줄, 직접 승인 `wait-start` + `wait-end`), `medium` = 새 생존 변이마다 종료 기록(`reports/<WO>-closure.md`)에 한 줄 이유를 남기면 통과(누락 · 생존 목록 없음이면 차단 또는 H9), `low` = 개수 · 새 변이 표시 후 통과. 현재 단계 · 다음 일은 `--check` 없이 실행. H3 · H9 기록은 직접 사람 승인(`wait-start` + `wait-end`)과 위임 승인(`wait-end <구간> --wo <WO> --decisions <N> --delegated` 한 줄, 사람 대기 0) 두 갈래를 지원한다. 종료 기록 초안은 `python harness/step.py --slice <ID> --closure-draft`(stdout 만 · 미판정, 서술 칸은 비움 · H9 칸은 위험도별 상태 반영 · 파일 · 태그를 쓰지 않음). 단계별 시각은 `python harness/kpi.py --timing` → `reports/tdd-timing.md`(kpi.md 는 그대로) |
| 병렬 착수 전 | 여러 슬라이스를 동시에 진행하기 전에 `config/slices.toml` 에 선행 의존 · 계약을 선언하고 스텁 커밋을 `locked` 로 잠근 뒤 `python harness/slice_graph.py plan [--done ID,...]` · `diagram` 으로 병렬 묶음을 확인한다. 슬라이스 모델은 넘기기 전 `check --slice <ID> --base <기준>` 으로 자체 검증하고, 세션 밖 판정은 게이트 `GS` 가 막는다 (`docs/slice-graph.md`) |
| 테스트 의미 판정 | 슬라이스 판정(`--slice`)은 `reports/test_mutation.json` 에 신규 테스트 입장 단축 측정(`mode: "admission_focus"`)을 남기고, `--per-test-mutation` 실행은 전수 측정(`mode: "full"`)으로 테스트별 검출 변이 · 단독 변이 · 비용을 남긴다. 단독 변이 0 테스트는 전수 보고서에 대해 `python harness/test_meaning.py candidates --report reports/test_mutation.json` 으로 제거 손실을 비교한 뒤 사람이 정하고, 검토자 패치는 `patch-check` 로 제안만 받으며, 새 테스트 함수는 요구 · 불변식 · 사고 ID 와 입장 근거 4종(새 변이 · 기존 실패 재현 · 새 경계 · 독립 검증)을 `admission --base <기준>` 으로 확인한다 (`docs/test-meaning.md`) |
