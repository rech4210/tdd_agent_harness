# 역할 전환과 수동 실행

> WO-H64 공통 구현에 반영된 사용 안내다. 고정119개와 수동 CLI 검사를 통과했다. 소비 프로젝트에는 해당 공통 커밋을 upgrade한 뒤 사용한다.

역할 상태·문서 갱신은 자동화하고, 실제 런타임을 관측할 수 없는 경우에는 리드가 수동으로 확인한다. 수동 확인은 매번 사용자에게 재승인을 요청하는 절차가 아니다. 기존 승인 범위에서 리드가 지정 모델·배정·허용 경로와 실제 변경·검사 결과를 대조하고 근거를 기록한다.

실제 모델이나 적용 권한을 확인할 근거가 없으면 **미확인**으로 남긴다. 지정된 모델 이름은 실제 실행 모델을 관측했다는 증거가 아니다. 파일 검사 통과와 런타임 검증 완료를 구별한다.

## 1. 역할 상태 확인과 lead 인계

```powershell
python -B harness/roles.py --check
python -B harness/roles.py --activate --handover --preset <새-프리셋> --approval-ref '<승인-commit>:<승인-JSON-경로>#<승인-ID>'
```

역할 승인은 기존 `kind=role-transition` 객체를 사용한다. 프리셋과 승인 `models`에 지정된 모델·계열을 기록하고 관리 문서를 함께 갱신한다. 모델명은 특정 목록에 고정하지 않으며, 실제 대화 모델 변경을 자동 감지하는 기능은 아니다.

`--handover`는 진행 중 작업의 담당자·모델·역할·기준 SHA·승인 범위를 보존하고 조율 lead를 교체한다. 새 작업은 새 활성 기본 배정을 사용한다. 기존 작업은 시작 당시 계약으로 검사한다. 기존 작업 자체의 담당 변경은 새 배정·승인을 사용하는 별도 작업이다. lead 교체가 쓰기 권한을 넓히지 않는다.

### 템플릿 문서만 바뀐 경우 (승인 불필요, HD-124)

```powershell
python -B harness/roles.py --refresh-docs --dry-run
python -B harness/roles.py --refresh-docs
```

upgrade 로 `templates/roles/<프리셋>/AGENTS.md` · `CLAUDE.md` 만 바뀌면 upgrade 가 이 갱신을 자동으로 돌린다. 루트 `AGENTS.md` · `CLAUDE.md` 의 `harness:roles` 관리 구간만 다시 쓰고, 템플릿 → 파일 · 구간 대응과 바뀐 줄을 출력하며 `reports/role-refresh.jsonl` 에 전후 해시를 남긴다. 관리 구간 밖은 바꾸지 않는다.

다음은 거부하고 이유를 출력한다: roles · agents · preset.toml 등 승인 대상 변경(`승인 필요한 변경: <항목>` — 위 `--activate` 절차), 템플릿 문서 집합의 추가 · 삭제, 프로젝트가 고친 관리 구간(보존), 진행 중 실행, 남은 전환 journal, 관리 마커 이상.

`--handover` 없이 실행하면 기존 엄격 전환의 충돌 차단을 유지한다. 실패한 전환은 성공 인계가 아니며, 오류를 확인하고 명시적 `--recover`로 복구한다. HANDOFF 상태줄에 옛 lead가 명시된 경우에는 lead가 그 상태줄을 별도로 정리해야 한다. 일반 역할 안내 갱신이 진행 상태줄까지 임의로 수정하지 않는다.

## 2. 수동 작업 등록

작업 시작 전에 깨끗한 격리 Git 사본을 준비한다. 원본과 작업 사본의 기준 SHA가 같아야 하며 서로 포함하는 경로는 허용하지 않는다. 실행 승인은 기존 `kind=execution` 객체에 `runner="manual"`을 명시한다. 작업 역할·배정 agent·선언 모델/계열·허용 paths를 기존 승인 근거와 대조한다.

```powershell
python -B harness/execution.py manual-start --wo <WO> --slice <슬라이스> --role <작업-역할> --base <전체-SHA> --approval-ref '<승인-commit>:<승인-JSON-경로>#<승인-ID>' --workspace '<격리-사본-절대경로>' --note '리드가 지정 모델·배정·승인 범위를 확인함; 실제 런타임 관측은 미확인'
```

이 명령은 작업 계약과 시작 스냅샷을 기록한다. 모델 워커를 자동 실행하지 않는다. 이후 리드가 등록한 격리 사본에서 워커를 운용한다. 등록 이후의 작업 내용은 등록한 격리 사본에서 작성해야 한다. 결과를 먼저 작성하고 나중에 시작 스냅샷으로 등록하지 않는다.

## 3. 완료 확인과 채택

```powershell
python -B harness/execution.py manual-check --run <실행-ID> --completion-note '리드가 작업 결과와 완료 근거를 확인함'
python -B harness/execution.py manual-accept --run <실행-ID> --review-note '리드가 diff·승인 경로·검사 결과를 검토하고 미확인 런타임 한계를 확인한 뒤 채택함'
```

완료 확인과 채택 근거는 빈 문자열일 수 없다. `manual-check`를 성공한 뒤 후보가 바뀌면 채택을 거부한다. 구현자 작업은 해당 실행과 실제 후보에 결합된 품질 게이트 판정도 필요하다. 해당 작업의 요구에 맞춰 `harness/run_gates.py --execution <실행-ID>`를 수행한다. 수동 메모만으로 품질 게이트를 대체하지 않는다.

수동 결과에는 `static_validation=passed`, `runtime_verification=unverified`를 구분해 남긴다. 기존 `start/check/accept`는 엄격 런타임 관측 경로이며, 수동 실행을 이 경로의 관측 성공으로 승격하지 않는다.

계속 차단하는 사항: 역할/계열 분리 위반, 역할·승인 밖 변경, 보호 경로·HANDOFF 상태줄 변경, ignored 파일의 금지 변경, 금지 파일의 속성 변경, 검사 후 후보의 내용·속성 변경, 원본의 동시 수정, 손상된 역할 상태·인계 기록, 무관한 원본 HEAD 변경, 중복 채택. 이 검사는 OS가 모든 금지 파일 쓰기를 즉시 막는다는 보장이 아니다.

## 4. 작업 종류별 종료 검사 진입점

`python -B harness/finish_work.py --root '<등록 원본>' --run '<execution-ID>' --kind code --completion-note '<근거>' --audit-report 'reports/audit.txt' --lead-note '<비교 근거>' --audit-input '<기준 입력>'`를 사용한다. 종류는 code/doc-audit/doc-edit이며 모르면 수동 확인이다. 기존 Core check_manual과 해당 코드의 step close 차단을 유지하고 문서 작업에 구현자 게이트를 요구하지 않는다. 문서 감사는 변경0, 편집은 기존 승인 경로를 따른다.

문서 검사기가 있으면 실제 실행하고 실패는 차단, 없으면 수동 확인한다. KPI/timing·실제 execution ID 사용량·감사 파일/리드 근거 누락도 안내한다. 명시한 감사 입력은 시작 시점 worker_start_snapshot과만 비교하며 관련성·후속 감사 의미를 자동 판정하지 않는다. `checks_passed`나 CLI0은 완료·채택이 아니고, accept는 리드의 별도 동작이다. `manual_confirmation`은 남은 확인 사항을 JSON에 담고 `blocked`는 nonzero다. 범위·상한/usage 한계·마무리 체크포인트는 WO-H71, 감사·실제 적용·최종 판정은 P3 결과(비공개 개발 기록)를 따른다.

## 5. 명시적 수동 채택 직전의 P3 검사

`python -B harness/execution.py manual-accept --run <실행-ID> --review-note '<리드 검토 근거>'`는 성공한 기존 수동 Core 검사를 먼저 요구하고, 파일 반영 전에 기존 P3 후속 검사를 호출한다. 검사한 후보의 스냅샷·검사 필드를 다시 등록하지 않는다. 등록 역할에 맞는 기존 필수 검사 실패는 채택 전에 차단하며 CLI nonzero다. 코드 종료 검사기의 JSON을 확인할 수 없는 경우도 차단한다.

명시적 채택 성공 응답의 `closure`에는 검사 상태·차단·안내·세부 결과가 남는다. 선택적 계측·감사 참조 누락의 `manual_confirmation`은 리드 확인이 남아 있다는 뜻이며, 구현 완료로 판정하지 않는다. `finish_work` 자체는 채택하지 않는다. 이 연결은 기존 `manual-accept`에 한정되며 strict 채택·직접 파일 반영 등 모든 경로의 통제를 주장하지 않는다. WO-H72와 최종 상태 원본(비공개 개발 기록)을 따른다. 커밋 전 P4 검사는 별도 후속이다.

## 6. 독립 작업의 병렬 운용

서로 의존하지 않는 작업은 각각 깨끗한 등록 원본과 격리 워크트리·승인·실행 ID를 준비해 동시에 운용할 수 있다. 각 실행은 승인·등록 계약과 상한을 유지하고, 결과·검사·명시적 채택은 해당 원본에서 수행한다. 공통 원본의 HEAD·역할·신뢰 디렉터리가 바뀌면 다른 실행의 드리프트 검사가 차단할 수 있으므로, 파일이 다르다는 이유만으로 독립 채택이 보장되지는 않는다. 최종 루트 통합은 리드가 맡는다. 선행 결과가 필요 없는 부분은 준비되는 대로 시작하고, 선행 결과가 필요한 부분만 기다린다. 공유 상태·계약 변경이 얽혀 있거나 분할·통합 비용이 더 크면 순차로 처리하며, 파일 수 같은 수치로 병렬화를 강제하지 않는다.

자동 `touches` 스케줄러·새 예산 원장·자동 의미 판정은 이 운용의 선행 조건이 아니다. 먼저 실제 독립 일감에서 중첩·결과·개입·사용량을 확인한다. 병렬 실행 중첩과 시간 합계만으로 순차 실행 대비 속도 향상이나 품질 동등성을 입증했다고 하지 않는다. WO-H74와 실행·판정 원본(비공개 개발 기록)에서 후보·루트 채택·커밋·실운영 설치·소비 적용을 구분한다.

## 7. 맥락 분리 프리셋과 검토 경로 경고 (HW-19 · HW-25)

- **리드 기본 배정과 `[fallback]` (HW-19)**: 맥락 분리 전환 이후 모든 리드 프리셋은 기본적으로 `spec_author` · `test_author` = `lead` 로 정렬된다(`agy-lead` 조합 A 기본 = 명세·테스트 `agy`, 구현 `agy` 별도 세션, 검토 `codex`). `[fallback]` 대체 규칙은 맥락 분리(세션 분리) 조건 아래 다른 모델 계열의 별도 세션을 허용한다.
- **검토 경로 메타 키와 슬라이스당 1회 경고 (HW-25)**: `config/assignments.toml` 의 `[slice.<ID>]` 에 `review_route` 메타 키를 둘 수 있다(`check_assignments.py` `META_KEYS` 포함). `[slice.<ID>]` 또는 원장 마지막 `review_run` 에 `review_route` 가 있고 실제 검토자가 `agents.toml` 에 등록돼 있으면 `advisory_pairs` 를 실제 검토자 계열 기준으로 대조한다. 동일 `(slice, pair, agents, family)` 의 `separation_warning` 이 이미 원장에 기록된 슬라이스는 반복 `warnings` 출력을 억제해 슬라이스당 1회만 알린다.
- **테스트 작성 규칙과 하네스 정책 경계**: Core · Adapter · 하류(`test_author` · 검토) 3층 경계와 구현자 실행 권한 정책은 [SDD 통합 지침](sdd-integration.md) (§13)을 참고한다.
