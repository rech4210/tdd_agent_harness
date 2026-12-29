# 클라우드 세션에서 SDD 슬라이스 진행하기

클라우드 세션(예: Claude Code 클라우드)에서 이 하네스로 만든 프로젝트를 SDD(명세 → 테스트 → 구현 → 판정)로 진행하는 방법. 슬라이스 생명주기는 **유한 상태 기계**다: 상태마다 누가 · 어디서 · 무엇을 만들고, 어떤 조건에서 다음 상태로 넘어가는지 정해져 있다. 흐름의 근거는 `docs/slice-lifecycle.md` · `docs/sdd-integration.md`, 사람 구간은 `docs/human-zones.md`.

## 1. 전제

| 항목 | 내용 |
|:---|:---|
| 공유 | 장소(클라우드 · 로컬 · 다른 에이전트)는 **GitHub 브랜치로만** 이어진다. 슬라이스마다 `slice/<ID>`, 상태가 바뀔 때마다 커밋 · push |
| 이어 가기 | 세션은 매번 처음부터 시작한다. 첫 일은 `docs/HANDOFF.md` 읽기 + `git log` 로 지금 상태 확인. 세션 메모 · 대화 기억은 장소 사이에 공유되지 않는다 |
| 역할 | `config/assignments.toml` 의 슬라이스 배정이 정본 (최초 설정: `python harness/roles.py --preset <이름> --slice <ID>` 또는 `--ask`. `config/role-state.json` 활성화 뒤에는 `--activate --approval-ref <참조>`, 템플릿만 바뀐 경우 `--refresh-docs` 사용). 세션의 에이전트는 **자기 역할의 쓰기 경로만** 바꾼다 (G0 가 검사) |
| 판정 | 게이트(`python harness/run_gates.py`)만. 에이전트 보고는 판정이 아니다 |
| KPI | 사람에게 넘길 때 `python harness/mark.py wait-start <구간> --wo <ID>`, 답을 받은 직후 `wait-end ... --decisions N`. `reports/events.jsonl` 은 커밋 |

## 2. 상태 기계

```mermaid
stateDiagram-v2
    [*] --> P
    P: P 제품 명세 (한 번)
    P --> S0: 사람 승인
    S10 --> S0: 다음 슬라이스 (PRODUCT.md 순서)
    S3 --> P: 전역 규칙이 바뀜
    S0: S0 준비
    S1: S1 명세
    S2: S2 명세 검토
    S3: S3 결정 대기 (H1·H2)
    S4: S4 테스트
    S5: S5 테스트 검토
    S6: S6 잠금 대기 (H3)
    S7: S7 구현 (직접·위임)
    S8: S8 판정
    S9: S9 구현 검토
    S10: S10 병합 대기
    S0 --> S1: 배정 GA 통과
    S1 --> S2: 명세 커밋
    S2 --> S1: 빠진 요구·모순
    S2 --> S3: 질문 목록 완성
    S3 --> S4: 결정 기록 D-## 반영
    S4 --> S5: GT 통과
    S5 --> S4: 게으른 구현으로 통과 가능
    S5 --> S6: 공격 반영 끝
    S6 --> S7: 잠금·기준 태그
    S6 --> S4: 사람이 테스트 반려
    S7 --> S8: 구현 커밋
    S8 --> S7: 부분 판정 실패 (max_rounds 안)
    S8 --> S3: 명세·테스트 문제 (사람 판단)
    S8 --> S9: G6 제외 부분 판정 통과
    S9 --> S7: 사례 맞추기·우회 발견
    S9 --> S8: 통과한 같은 커밋 G6 + s9-input 대조
    S9 --> S10: 검토·G6 합성 판정 끝
    S10 --> [*]: 병합·종료 태그
```

| 상태 | 누가 (codex-lead 기준) | 장소 | 산출물 · 커밋 | 다음으로 넘어가는 조건 |
|:---|:---|:---|:---|:---|
| P 제품 명세 | lead 초안 → **사람** 승인 | 클라우드 | `docs/PRODUCT.md` (목적 · 대상 · 범위 밖, 용어 · 도메인 모델, 전역 불변식 INV-G#, 기능 목록 · 슬라이스 순서). 얕게 — 자세한 것은 슬라이스에서 | 사람이 `상태: 승인됨` 으로 바꿈 (`wait-start DEC`) |
| S0 준비 | 사람 | 어디든 | `slice/<ID>` 브랜치, 배정 (`roles.py`), 범위 = `PRODUCT.md` 4절의 다음 슬라이스. **위험도 프로필**(사람이 낮음 · 보통 · 높음 중 선택, 손잡이 3개: S5 검토 예산(회차), 승격 엄격도, 변이 분류 · 종료 C9(low=표시, medium=새 변이별 한 줄 이유, high·미확인=H9). 핵심 유스케이스는 마이크로 테스트, 세부 경계는 슬라이스 끝에 묶어 추가) | `python harness/check_assignments.py` 통과 |
| S1 명세 | lead (spec_author) | 클라우드 | `specs/<###-기능>/spec.md`, 가정 · 명료화 답은 `→ [결정 대기]`. 사람이 실제 원문 · 거친 예시 1 ~ 2개를 `specs/<기능>/samples/original-*` 로 준다. lead 는 이를 바탕으로 파생 표본 3 ~ 5개(`derived-*`)를 만들어 사람 확인을 받는다. **승격 근거 ① 은 원문만** (파생은 테스트에만) | 명세 커밋 · push |
| S2 명세 검토 (위험도별 선택) | 독립 품질 검토자 (adversary) | 클라우드 | **선택 단계**: 위험도 low 는 생략할 수 있고 적합도 카드에 생략을 적는다, medium 이상은 S5 와 한 회차로 묶어 할 수 있다(생략 · 묶음이면 S1 → S3). `reports/review/<ID>-spec.md`. 데이터 오염 · 상태 전이 파괴 등 실제 피해를 내는 결함 판단, 승격 규칙에 맞지 않는 코너 케이스는 스스로 기각(근거 = 규칙), 검토 예산(위험도 프로필) 안에서 피해 시나리오와 해결 방향("테스트 추가" 또는 "명세 관리")을 함께 제시 (`reviewer` 는 배정하지 않는다) | S1 clarify 질문과 S2 검토 질문을 묶은 통합 질문 목록 모임 (빠진 요구는 S1 로) |
| S3 결정 대기 | **사람** | — | `reports/decisions.md` D-##, 명세의 `→ [결정 대기]` 를 `→ D-##` / `→ H#`. S3 질문 묶음과 함께 **적합도 카드**(`templates/sdd/spec-fitness-card.md`)를 사람에게 제공: 착수 판단 요약, 핵심 흐름 목록, 계약 안 경계와 승격 근거, 계약 밖 목록 (GT 참고의 개수), 예상 테스트 수, 위험도 프로필 및 모델 기본값. 새 멈춤을 만들지 않는다. **옵트아웃**: 위험도 low · medium 슬라이스는 질문을 추천 · 근거 1줄 · 대안 1줄 패키지(`templates/sdd/clarify-package.md`)로 보여 사람이 "OK" 로 일괄 승인할 수 있다 — `harness/decisions.py expand` 가 질문마다 D-## 로 원문 전개, GT `batch_integrity` 가 확인. H# 로 가는 질문은 하나씩 | S1 clarify 질문과 S2 질문을 묶어 한 번에 답함 (`wait-end`) |
| S4 테스트 | lead (test_author) | 클라우드 | `tests/**` (머리말 `guards` · `technique` · `checklist`). `implementer` 를 배정한 일감만 `work_orders/<ID>.md` 작성(미배정으로 리드가 직접 구현하면 위임용 지시서를 쓰지 않음) | GT 통과 (`run_gates.py` 의 GT) |
| S5 테스트 검토 | 독립 품질 검토자 (adversary) | 클라우드 | `reports/review/<ID>-tests.md`, 공통 지시 `templates/quality-review.md`(승인 · 승인·알려진 한계 · 거부). 첫 회차(r1)는 한 건을 찾았다고 멈추지 말고 요구사항마다 훑어 모두 적는다. `차단` · `수정` · 미해소 `확인 필요` 가 남았을 때만 재검토(`권고` · `기록` 만이면 생략). 예산 안에서 피해 시나리오와 해결 방향 동봉 | 받아들인 공격이 테스트에 반영됨 |
| S6 잠금 대기 | **사람** → lead | 어디든 | 사람 H3 승인 → lead 잠금(`check_protected_paths.py --write-lock --wo <ID>`) · 커밋 · 기준 태그(기본 `{compact}-base`, 예: `wo01-base`; 위임 전, 기존 태그 이동 · 삭제 금지). `implementer` 를 배정한 일감이면 지시서 확정(`work_orders/<ID>.md`). 리드가 직접 구현해도 사전 분류 · S5 검토 · H3 · 잠금 · 기준 태그 · 시험 잠금 유지(시험 오류 시 재승인 · 재잠금)는 그대로 | 잠금(+ 배정 시 지시서 확정) 커밋 = 기준 태그 |
| S7 구현 | implementer 또는 lead 직접 구현 | 로컬(위임 시) · 어디든(직접) | `implementer` 배정이 없으면 리드가 `src/**` 를 직접 구현하며 위임용 지시서를 쓰지 않는다(규칙 v3 에서 `test_author↔implementer` 같은 세션 허용, 검토자 분리 4쌍은 계속 차단; 위험도 `high` 는 다른 세션 분리 권장). 배정한 경우 격리 작업 공간 → `src/**` diff(피드백 루프는 `reports/feedback_report.json`, 커버리지 G3 제외, 내부 반복 상한 3, `config/delegation.toml` `feedback_key`) | 구현 커밋 · push |
| S8 판정 (부분 → G6) | lead | 클라우드 · 로컬 | 먼저 G6 을 뺀 필수 관문의 정식 부분 판정(`run_gates.py --role implementer --base <기준 태그> --slice <ID> --wo <ID> --only <G6 제외, GT 포함> --admission-base <시험 작성 전 커밋(예: 선행 closed 태그 · S4 GT 기준 커밋)>`, `--feedback` 아님; H3 순서상 `tests` 커밋 B → 잠금 커밋 C=`base_tag` 이므로 `<기준 태그>^1` 은 시험이 이미 든 B 여서 금지, 명시 기준이 테스트를 이미 포함(선행 `closed` 태그와 같은 유지보수 기준 제외)하거나 앞선 S4 GT 와 불일치하면 GT · G6 모두 차단(이전 S4 GT 기록이 없는 단독 G6 의 자동 `lock_parent` 는 경고만 출력하므로 S4 GT 실행과 `--admission-base` 명시를 함께 쓴다)) + diff 읽기. S9 통과 뒤(G6 이 몇 분이면 병행 가능하나, 같은 작업 폴더에서 병행하면 G6 이 `reports/` 를 갱신해 `review_run.py` 의 쓰기 금지 지문 검사에 걸리고 `reports/gate_report.json` 도 덮어쓰므로 검토용 별도 체크아웃/워크트리에서 `--gate-report` 를 호출자 CWD 기준 사본 또는 `reports/runs/<pre-g6>.json` 경로로 지정; 그렇지 않으면 순차 실행) 같은 커밋에서 G6 단독 실행 + `test_meaning.py s9-input --check-review <검토.status.json>` 대조(후속 검토는 `--check-review` 반복 지정) → 합성 판정. **조기 S9 와 G6 사이에는 `docs/HANDOFF.md` 를 수정·커밋하지 않음**(커밋 SHA 변경으로 합성 판정·`s9-input --check-review` 실패; 기준 태그 전 S6 또는 합성 판정 뒤 S10 종료 커밋에서만 갱신) | 부분 판정 통과 → S9 → 같은 커밋 G6 통과 |
| S9 구현 검토 | 독립 품질 검토자 (adversary) | 클라우드 | `reports/review/<ID>-impl.md`, 공통 지시 `templates/quality-review.md`(승인 · 승인·알려진 한계 · 거부). `review_run.py --gate-report` 가 새 시험 전부와 인용 근거(`s9_review_input.new_tests`)를 자동 첨부하고 전달 목록(`s9_delivered_tests`) · 대상 커밋(`s9_gate_target_sha`)을 상태 파일(`.status.json`)에 기록한다. 검토자는 미확인 · 무관 근거가 하나라도 있으면 `확인 필요` · `수정` 으로 지적하고 `판정: PASS` 를 내지 않는다(`판정: REVISE`). 첫 회차는 요구사항마다 전수 지적, 재검토는 `차단` · `수정` · 미해소 `확인 필요` 만 | 뚫림 없음(있으면 S7) + G6 뒤 빠진 시험만 후속 새 독립 세션(`## S9 검토 필수 확인` 수동 붙여넣기 금지, `--gate-report` 자동 첨부) |
| S10 병합 대기 | **사람** (lead) | 어디든 | `templates/slice-closure.md`. 종료 확인(`step.py --check close`)은 합성 판정 실행 사본(`reports/runs/`, 커밋되지 않음)을 보므로, 판정을 돌린 체크아웃에서 하거나 거기서 다시 실행한다. 종료 태그는 H9 대상(`high`·미확인 등)이 없으면 lead, 병합 · push 는 사람 | 종료 태그(기본 `{compact}-closed`), 병합 · push |

- 사람 상태(P · S3 · S6 · S10)에서만 멈춘다.
- 슬라이스 명세는 관련된 전역 불변식(INV-G#)을 그대로 인용한다. 경계 표에서 `INV-G#` 를 승격 근거로 쓰려면 `config/gates.toml` 의 `product_invariants = ["docs/PRODUCT.md"]` 주석을 해제해야 하며, 테스트 머리말 `guards:` 에는 슬라이스의 `FR-###` · `INV-#` · `D-##` 를 적는다. 슬라이스 결정(S3)이 전역 규칙을 바꾸면 P 로 돌아가 `PRODUCT.md` 를 고치고 영향받는 슬라이스를 적는다. S1 의 clarify 질문은 S2 질문과 **묶어 한 번에** 사람에게 묻는다(S3) (명세 단계 사람 멈춤 5 → 1 = KPI).
- 되돌아가는 전이는 이유를 `reports/spec_issues.md` 에 한 줄 남긴다.
- 착수 판단은 기존 적합도 카드의 요약을 재사용한다: 사용자 목적·범위, 외부 관측의 출처·시점, 가정·미확인, 승인된 결정, 실패 처리·완료 기준을 연결하고 다음 행동을 조사 / S3 결정 / S4 테스트 준비로 구별한다. 역할·환경 검사의 `ready`를 기능 명세 준비 완료로 읽지 않는다. 구현을 좌우하는 사실이 미확인이면 먼저 조사하고, 이미 승인된 결정은 다시 묻지 않는다. 별도 상태 머신·새 필수 게이트·추가 승인 정지를 만드는 규칙은 아니며, 조사에 구현의 GT·H3 조건을 요구하지 않는다.
- 진행 상태 문서(`docs/HANDOFF.md` 의 `상태:`)는 **lead 만, 판정 구간 밖에서**(기준 태그 전 또는 판정 뒤) 갱신한다. 다른 역할은 자기 산출물 커밋까지만 하고 상태를 바꾸지 않는다 (역할 판정 구간 안의 lead 커밋은 그 역할의 G0 위반으로 집계되기 때문이다).
- 단계 사이 전달: 단계 간 전달은 ① 알림 (완료 커밋 · 다음 역할을 사람에게) → ② 준비 (작업 공간 · 커밋 · 승인 확인까지, 실행 직전 멈춤) 순서로 한다. 자동 실행은 하지 않는다. 신호에는 자유 문장이 아니라 작업 ID · 커밋만 담는다.

### S6 위임 전 체크리스트 · S8~S10 종료 순서

- 위임 전(S6) 순서: ① lead 가 위험도를 분류한다 `python harness/mark.py classify "<근거>" --wo <ID> --tier <T1|T2|T3> --risk <low|medium|high> --basis prospective --by lead` (`config/slices.toml` 사전 등록 `risk` 가 있으면 그 값을 인용; 사용자는 최종 보고의 분류 목록을 사후 확인하고 이견이면 `--by user` 로 새 분류를 기록) → ② S5 검토 기록 `python harness/mark.py review <검토자> --wo <ID> --role adversary --round <N> --defects <K> --new-defects <M> --scope tests --from-status <검토.status.json>` (상태 파일 없이 기록 시 `--session <세션 ID>`) → ③ 마지막 검토 뒤 잠금 `python harness/check_protected_paths.py --write-lock --wo <ID>` → ④ 커밋 후 기준 태그 `git tag -a <기준 태그>`(정확한 이름은 `step.py` 의 D6 메시지가 알려 준다) → `python harness/step.py --slice <ID> --check delegate`.
- 종료 순서(S8~S10): 구현 반영 → **커밋 → G6 을 뺀 정식 부분 판정**(`--only <G6 제외, GT 포함>`, `--admission-base <시험 작성 전 커밋(예: 선행 closed 태그 · S4 GT 기준 커밋)>`, `--feedback` 아님; 공식 H3 순서 `tests` 커밋 B → 잠금 커밋 C=`base_tag` 에서 `<기준 태그>^1`(B)이나 시험 작성 도중의 중간 커밋은 금지한다 — 비명시 자동 해석은 0개 계산 시 앞선 S4 GT 와 불일치하면 GT · G6 모두 차단하고(이전 S4 GT 기록 없는 단독 G6 의 `lock_parent` 는 경고), 명시 `--admission-base` 는 S4 GT 대조를 생략하고 우선 적용되어 신규 시험 0개이면서 범위 안 테스트가 이미 모두 있을 때만 차단하므로(선행 `closed` 태그와 같은 유지보수 기준 제외) 반드시 **최초 시험 작성 전 커밋(A) 또는 선행 `closed` 태그**를 지정한다) → **S9 독립 구현 검토**(`review_run.py --scope impl --cwd <대상 Git 저장소 또는 별도 워크트리> --gate-report <사전 부분 판정 보고서 경로>` — 정식 S9 `--scope impl` 은 비Git 정적 근거 묶음이 아닌 깨끗한 Git 저장소/워크트리 `--cwd` 필수 — 로 새 시험 · 인용 근거 자동 첨부 및 `.status.json` 의 `s9_delivered_tests` · `s9_gate_target_sha` 기록; 미확인 · 무관 근거가 있으면 `확인 필요` · `수정` + `판정: REVISE`, `PASS` 금지) → **통과한 같은 커밋에서 G6 단독 실행 + `test_meaning.py s9-input --check-review <검토.status.json>` 대조**(반복 지정 가능; `valid` · `verdict == PASS` · `fresh_session` · `head_sha` · `head_dirty == false` · `s9_delivered_tests` · `s9_gate_target_sha` · `s9_gate_dirty == false` 검증; G6 이 몇 분이면 병행 가능하나 같은 작업 폴더에서 병행하면 G6 이 `reports/` 를 갱신해 `review_run.py` 의 쓰기 금지 지문 검사에 걸리고 `reports/gate_report.json` 도 덮어쓰므로 검토용 별도 체크아웃/워크트리에서 `--gate-report` 를 호출자 CWD 기준 사본 또는 `reports/runs/<pre-g6>.json` 경로로 지정, 그렇지 않으면 순차 실행; 오래 걸리면 검토 뒤; 커밋이 바뀌면 G6 버림; 빠진 시험만 후속 새 독립 세션이며 프롬프트에 `## S9 검토 필수 확인` 제목을 손으로 복사하지 말고 `adapters/tools/review_run.py --scope impl --gate-report reports/gate_report.json --s9-only-test <누락 nodeid>` 반복 지정 사용(G6 보고서 기준); **조기 S9 와 G6 사이에는 `docs/HANDOFF.md` 를 수정·커밋하지 않음** — 커밋 SHA 변경으로 합성 판정·`s9-input --check-review` 가 실패하므로 기준 태그 전 S6 또는 합성 판정 뒤 S10 종료 커밋에서만 갱신) → 종료 기록 커밋 → `python harness/step.py --slice <ID> --check close` → 종료 태그. 판정 뒤 커밋에서 C6 은 다른 슬라이스 소유 파일·잠금 키·도구 설정·통과 판정이 있는 새 슬라이스도 허용하지만, **C7 검토 재사용** 조건은 `reports/**` 와 `docs/HANDOFF.md` 뿐이다. 판정을 커밋 전에 돌렸다면(evidence dirty · 판정 뒤 변경) C1 · C6 이 걸리므로 커밋 뒤 판정을 다시 돌린다. 자세한 항목별 명령은 `docs/slice-lifecycle.md` 의 체크리스트.

## 3. 클라우드 세션 시작 절차

1. 저장소를 연결하고 `slice/<ID>` 브랜치에서 시작 (없으면 사람이 S0).
2. `docs/HANDOFF.md` 의 `상태:` 와 `AGENTS.md` / `CLAUDE.md` 의 역할 구간을 읽는다.
3. 도구: `python adapters/python/setup_env.py --dry-run` 으로 계획 확인 뒤 실제 실행(선택 `--speckit <연동>`), 단계 순서와 “재생성” 표시 확인. Spec Kit 이 필요하면 **최소 버전 v1.1.3**(`uv tool install "specify-cli>=1.1.3"` 계열)을 설치한다(네트워크 허용 시). 비대화형 명령은 `specify init --here --force --non-interactive --integration <에이전트> --ignore-agent-tools` 를 사용하며, 확실하지 않은 인자는 버전 문서를 확인한다. S1 의 clarify 질문은 개별 질의하지 않고 S2 질문과 **묶어 한 번에** 사람에게 묻는다(S3).
4. 자기 역할의 상태 일만 하고 커밋 · push. 진행 상태 문서(`docs/HANDOFF.md` 의 `상태:`)는 **lead 만, 판정 구간 밖에서**(기준 태그 전 또는 판정 뒤) 갱신한다 (다른 역할은 상태를 바꾸지 않는다. 이유: 역할 판정 구간 안의 lead 커밋은 그 역할의 G0 위반으로 집계된다).

## 4. lead 가 Codex 이고 세션이 Claude 클라우드일 때

| 고려할 것 | 이유 · 방법 |
|:---|:---|
| **세션의 주인 = 그 에이전트** | Claude 클라우드 세션에서 돌아가는 것은 Claude 다. Codex 를 lead 로 쓰려면 Codex 는 자기 환경(Codex 클라우드 · CLI)에서 돌고, Claude 세션은 **독립 품질 검토자(adversary: S2 · S5 · S9)만** 맡는다. 둘은 브랜치로만 만난다 |
| Claude 세션이 lead 일을 대신하지 않기 | 명세 · 테스트를 Claude 가 쓰면 test_author = adversary 가 같은 세션/계열이 되어 분리 규칙이 깨진다 (GA 기본 차단은 세션 분리 `session_pairs`, 지시서 `agent`/`family`/`job`, 관리 구간 무결성이며 모델 계열 분리는 경고·기록이므로 커밋 작성자와 세션 기록도 함께 확인한다). 필요하면 S0 에서 `claude-lead` 프리셋으로 **배정 자체를 바꾼다** (슬라이스 경계에서만) |
| 차례 표시 | 두 에이전트가 같은 브랜치를 동시에 쓰지 않게, HANDOFF `상태:` 가 차례다. 진행 상태 문서(`docs/HANDOFF.md` 의 `상태:`)는 **lead 만, 판정 구간 밖에서** 갱신한다. 다른 역할은 자기 산출물 커밋까지만 하고 상태를 바꾸지 않는다 (역할 판정 구간 안의 lead 커밋은 그 역할의 G0 위반으로 집계된다). 자기 상태가 아니면 읽기만. 다른 역할(예: `doc_editor`)이 HANDOFF 를 고친 뒤에는 `python adapters/tools/check_handoff_state.py --base <편집 전 커밋>` 으로 `상태:` 줄이 그대로인지 확인한다 |
| 위임 구현(AGY)은 로컬 | AGY 는 로컬 CLI 위임만 로컬 전용. 클라우드에서 위임 구현이 필요하면 S7 을 사람/로컬 세션에 넘긴다. 규칙 v3 에서 `implementer` 미배정 시 리드 직접 구현은 클라우드에서도 가능하다 |
| 계열 기록 | 위임 결과의 실제 계열을 지시서 `family` 로 (또는 `config/delegation.toml` + `job`). 로컬 위임 기록(`.jobs/`)은 커밋하지 않으므로 클라우드 판정에서는 `family` 를 적는 쪽이 안전 |
| 비밀 · 네트워크 | 클라우드 세션에 API 키를 두지 않는다. 네트워크가 막히면 설치 단계(S0 · 도구)를 로컬에서 |

## 5. 하네스와의 경계

하네스 결함은 프로젝트에서 고치지 않는다 → `docs/harness-sync.md` 3절.
