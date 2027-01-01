# Changelog

`core-v0.6` 이후 사용자에게 의미 있는 변경만 정리했습니다.

## core-v1.0

`core-v0.9` 이후 첫 정식 안정판입니다. 포지셔닝 명확화, 명시 호출 전용 리팩토링 스킬, 스킬 자동 설치, 영문 UX, 현황판·코어 신뢰성 수정 사항을 담았습니다.

### 포지셔닝 · 문서 · 온보딩
- **테스트·품질 검증기 비교표**: `README.md` · `README.en.md` 상단에 코딩 에이전트 · 에이전트 프레임워크 · 모델 벤치마크와 `tdd_agent_harness`의 차이를 4행 표로 정리하고 첫 실행 안내를 쉽게 다듬었습니다.
- **프로젝트 스킬 자동 설치(`harness/new_project.py`)**: 새 프로젝트 생성 시(`--commit` 직전) `templates/skills/*`를 `.agents/skills/`와 `.claude/skills/`에 자동으로 설치합니다(링크/정션/비일반 파일 충돌 차단).
- **명시 호출 전용 `/harness-refactor` 스킬**: 사용자가 `/harness-refactor`를 직접 호출했을 때만 실행되도록 제한해, 일상 대화의 *"구조 바꿔줘"* 같은 말에 무거운 리팩토링이 자동 시작되지 않습니다. 소비 저장소 6곳 실사 교훈을 반영해 호환성 목록 작성, Wave 순서 실행, `변경 없음` 정상 완료, `H10` 보호 설정 승인 경계를 담았습니다. *(상류 버전 감지·업그레이드·은퇴 게이트 정리는 기존 `/harness-install` 담당.)*

### 한국어 기본 · 영문 UX 지원
- **핵심 CLI 4종 영문 출력**: `flow.py` · `step.py` · `resume.py` · `doctor.py`에서 `--lang en` 또는 `HARNESS_LANG=en`을 지원합니다.
- **현황판 다국어 전환**: 오른쪽 위 `EN` 버튼(`?lang=en`)으로 전환하며, 게이트·검토·대기·포트·쿼터 문구 누수를 정리했습니다.
- **스킬 영문 응답**: 전역·프로젝트 스킬 모두 영어로 요청하면 영어로 답하도록 안내를 맞췄습니다.

### 현황판 CLI · 토큰 모니터 개선
- **`board/board.py` CLI 복구**: `--live-quota`, `--no-open`, `--port <N>`(명시 포트 점유 시 임의 포트 대체 없이 종료 코드 `2`), `[root]` 인자를 지원합니다.
- **토큰 모니터 성능·정확도**: Codex 대형 `.jsonl` 로그 프리필터 + `4 MiB → 16 MiB` 테일 확장(토큰 전용 이벤트 뒤 `rate_limits` 복구), AGY CLI Windows 콜드 스타트 타임아웃 `15s` 상향.

### 신뢰성 감사 결함 수정
- **`harness/flow.py`**: `run_gates.py`에 `--slice`를 전달하고, 기본 필수 게이트(`G1`·`G2`·`G7`)가 `when`이나 `SKIP(None)`으로 우회되지 않도록 보호했습니다. 선택 게이트(`G4`·`G5`)도 엄격한 `True`/`None`만 허용해 비정상 숫자(`0`·`1`) 통과를 차단했습니다.
- **`adapters/tools/handoff.py`**: `config/assignments.toml`이 없는 `build_first` 프로젝트에서도 `config/slices.toml` 일감을 수집하고 `*-closed` 태그·종료 이벤트를 제외하며 `HARNESS_LANG=en` 혼용을 막았습니다.
- **자기 검사 환경 격리 · 안전 가드**: `selftest_runner.py` · `export_public.py` · `lane_green.py`에서 상속된 `HARNESS_LANG`을 제거해 결정적 결과를 보장하고, `upgrade.py`의 구 `role_state.py` 누락 가드 및 `board_agy.py` `_disabled()` 선검사·임시 폴더 정리 안전화를 적용했습니다.

## core-v0.9

`core-v0.8` 이후 신뢰성 · 경량화 · 현황판 분리 중심의 변경 사항을 정리했습니다.

### 기본 흐름 단순화 (`build_first`) · 격리 검토
- **`harness/flow.py` 중심 흐름**: `start → review → verify → close`로 단순화하고, 구현 전 마찰은 줄이면서 `config/gates.toml`에 설정된 필수 게이트(`G1`, `G2`, `G4`, `G5`, `G7` 중 정의된 항목; 기본은 `G1`, `G2`, `G7`)와 새 세션 독립 검토(작고 안전한 변경은 생략 가능, 반려 시 합치기 전 지적을 처리하면 재검토 없이 종료 가능)로 종료를 지킵니다(`G3` 커버리지는 참고 표시).
- **버릴 사본 검토(`--probe`)**: `adapters/tools/review_run.py`가 임시 사본에서 직접 실행해 보고 판정과 `.status.json` 증거를 남깁니다.
- **세션 인계(`adapters/tools/handoff.py`)**: 세션·모델 전환 시 저장소 상태와 맥락을 모아 인계 글을 만들고 검증합니다.
- **옛 절차 정리**: `GA`, `G0`, `GS`, `GT`, `GC`, `G6` 등 제거된 옛 절차 게이트가 기존 `config/gates.toml`에 남아 있으면 `run_gates.py`가 안전하게 건너뛰고 안내합니다. `harness/cli.py`는 제거되었으며 각 스크립트를 직접 호출합니다.

### 소비 저장소 경량화 (파일 165 → 92개)
- **`selftest` → `tests/` 분리**: 상류 전용 자기 검사·스코프 엔진 64개 파일을 `tests/`로 이동했습니다(공개 내보내기 검사는 상류 도구로 그대로 수행하며 생략하지 않음).
- **`board` → `board/` 분리**: 현황판 서버와 UI 자산 9개 파일을 `board/`로 이동했습니다(`harness/live_runs.py`는 `harness/` 유지).
- **복사량 축소**: 소비 저장소 복사 대상(`harness/`, `adapters/`, `templates/`)이 **165개(54,438줄 / 2,702.8KB) → 92개(20,337줄 / 956.2KB)**로 파일 44.2%, 줄 62.6%, 용량 64.6% 줄었습니다. `harness/upgrade.py`가 직전 `harness/UPSTREAM` 기준으로 이전 파일을 자동 정리합니다.

### 작업 현황판 도메인 분리 · 안정화 · 속도 개선
- **순수 도메인 계층 분리(`board/board_state.py`)**: 파일·네트워크·시계·프로세스 비의존 도메인 계산을 `board/board.py` I/O 어댑터와 분리하고 어댑터 예외 격리를 보강했습니다.
- **완전성 기반 과거 대기 정리**: 실행 기록 완전성(`is_runs_complete()`, `ended_runs <= started_runs` 포함)을 fail-closed로 판정하고, 실행이 없는 과거 종료 태그 일감만 안전하게 `done`으로 정리합니다.
- **갱신 최적화**: 탭 캐시(`tabCacheKey`/`tabPayload`), 비활성 탭 일시정지(`document.hidden`), DB 인덱스 캐시로 응답 속도를 개선했습니다.
- **자기 검사 기록 격리**: 모든 `selftest` 실행 경로에 `HARNESS_LIVE_DIR` 임시 격리를 적용해 사용자 홈 `~/.agent-harness/live` 오염을 막습니다.

### 공개 문서 개편
- **`README.md` / `README.en.md` 전면 개편**: `core-v0.9` 명령 기준으로 현행화하고, 가상 데모 프로젝트로 캡처한 현황판 스크린샷 3종(`board-items.png`, `board-map.png`, `board-flow.png`)을 추가했습니다.

## core-v0.8

`core-v0.7` 이후 사용자에게 의미 있는 변경(WO-H251~WO-H314)을 정리했습니다.

### 역할 · 규칙 `v3` · 조기 구현 검토
- **규칙 `v3` (`templates/config/rules/v3.toml`)**: `test_author↔implementer` 같은 세션 작업을 허용하고, 검토자 분리 4쌍은 계속 차단 기준으로 유지합니다.
- **리드 직접 구현 · 위임 지시서 생략**: 구현자가 배정되지 않은 경우 리드가 직접 구현할 수 있고, 이때 위임 지시서 작성을 생략합니다.
- **조기 구현 검토 및 합성 판정**: G6 제외 부분 판정 후 `.status.json` 기반으로 S9 전달 대조를 수행하고(자유 마크다운 파싱 제거), 같은 커밋에서 G6을 포함한 합성 판정을 확정합니다.
- **파싱·검증 경계 명확화**: 자유 마크다운 파싱 금지와 구조화 데이터(JSON · TOML · API · 설정) 검증 의무 사이의 경계를 명확히 했습니다.

### 모듈화·시험 위생 지침 · G6 비용 진단·실행 최적화
- **설계·시험 검토 예방 단서와 가드레일**: 설계·시험 검토 단계에 비차단 모듈화·시험 위생 예방 단서와 가드레일을 추가했습니다.
- **G6 비용 진단**: `gate_report.json`에 `cost_diagnostics` 형제 키를 기록하고 `비용 진단:` 콘솔 요약 줄을 출력합니다(판정에는 사용하지 않음).
- **`mutmut_first_killer_plugin` 로딩 최적화**: 수집당 `fk_focus`를 1회만 로드하고 단일 `stat()` 캐시를 적용했습니다.
- **`per_test_raw.json` 선택 회수**: `per_test` 단계 종료 시 `per_test_raw.json`을 선택적으로 회수합니다.

### 실시간 현황판 · 포트 보기 · 작업 폴더 정리 · 시험 우선순위
- **실시간 현황판**: 별길 · 구역 지도 · 일감별 시점 이동 · 선택적 한도 표시를 지원합니다.
- **로컬 포트 보기**: 사용 중인 로컬 포트를 확인하는 읽기 전용 포트 목록을 추가했습니다.
- **안전한 워크트리 정리**: `harness/worktree_clean.py`로 작업 폴더(워크트리)를 점검하고 안전하게 정리합니다.
- **실행 이력 기반 시험 우선순위 정렬**: 이전 실행 이력을 바탕으로 시험 실행 순서를 정렬합니다.
- **행동 검증 중심 자기 검사 보강**: 자기 검사를 행동 검증 중심으로 보강했습니다.

## core-v0.7

### 처음 쓰는 사람
- **명령 하나로 시작**: `python harness/cli.py start`가 프로젝트 만들기, 첫 커밋, 설치, 점검을 이어서 합니다. 설치에서 실패하면 같은 명령으로 이어집니다.
- **쉬운 말 안내**: `cli.py status`는 지금 상태와 다음에 할 일을, `cli.py check`는 실패한 검사의 뜻과 이유를 설명합니다. `status --json`은 다른 화면에서 읽을 수 있습니다.
- **안내문 하나로 통일**: `AGENTS.md`와 `CLAUDE.md`가 역할 프리셋과 상관없이 항상 설치됩니다. 업그레이드하면 옛 프리셋 안내문이 공통판으로 바뀌며, 직접 고친 부분은 그대로 둡니다.

### 여러 환경에서 쓰기
- AI 도구(`codex`, `claude`, `agy`)의 실행 파일을 모든 명령이 같은 순서로 찾고, 못 찾으면 어디를 봤는지 알려 줍니다.
- `delegate_feedback.py --worker-timeout`으로 멈춘 작업자를 끝냅니다(기본 1시간).
- 대소문자를 구분하지 않는 Windows와 macOS에서 `TESTS/`처럼 적어 잠금을 피하던 길을 막았습니다.
- 한글 파일 이름, 한국어 Windows 콘솔, 네트워크 폴더, 커밋 서명을 켠 환경에서 생기던 오류를 고쳤습니다.
- Python 3.12보다 낮은 버전으로 실행하면 알맞은 실행 방법을 먼저 알려 줍니다.

### 역할 · 분리 규칙 · 업그레이드
- **세션 분리 중심 분리 규칙 (`v1` / `v2`)**: 기본 설정에서 모델 계열 분리는 경고·기록(`advisory_pairs`)으로 두고, 같은 맥락 공유를 막는 **세션 분리(`session_pairs`)**와 읽기 전용 검토를 기본 차단 기준으로 전환했습니다.
- **규칙 버전 동기화 (`harness/rules.py`)**: 분리 규칙을 `templates/config/rules/vN.toml` 버전 파일로 관리하고, `config/roles.toml`의 관리 구간만 `rules.py status` / `rules.py sync --wo <WO>`로 동기화합니다.
- **문서 감사 완화 (`v2`)**: 문서 감사는 읽기 전용·새 세션으로 지키는 권장 시점(승인 자료, 인계, 다수 문서 일괄 수정)으로 정리하고 문서 쌍의 계열 경고를 제거했습니다.
- **역할 문서 템플릿 무승인 갱신**: `config/role-state.json` 사용 중 역할 안내 템플릿만 바뀐 경우 재활성화 승인 없이 `harness/roles.py --refresh-docs`(및 업그레이드 자동 호출)로 관리 구간만 갱신합니다.
- **모델·세션 설정 도구**: `adapters/tools/harness_models.py`와 `templates/skills/harness-models/`를 추가해 `config/agents.toml`의 `model`/`effort`/`fallback`/`[sessions]` 설정, 한도 초과 대체, 계열 기준 승인 지문 계산을 지원합니다.
- **공개본 누적 업그레이드 지원**: 공개 미러가 기존 커밋 위에 다음 커밋과 태그를 쌓도록 개선해 소비 프로젝트의 `harness/upgrade.py`가 미수정 문서 갱신, 사용자 수정 보존, 상류 삭제 반영을 정상 수행합니다.

### 게이트 · 판정 · 종료
- **실행 편의와 진단 개선**: `run_gates.py`에서 `--role` 생략 시 기본값(`implementer`)과 알림을 출력하고, 통과한 게이트의 `경고:` 줄을 요약 출력합니다. `config/slices.toml` 오류를 명확한 종료 2 메시지로 안내합니다.
- **GT · 추적성 확장**: 3자리 이상 요구 ID(`FR-\d{3,}`)를 허용하고, 단언 없는 테스트와 변이 도구가 다시 고르기 어려운 테스트 ID를 비차단 경고로 알립니다.
- **G6 돌연변이 정확성·속도 개선**:
  - `suspicious` 작업자 오류를 분모에 포함하고 1건 이상이면 실패로 처리합니다.
  - 증분 변이 캐시, first-killer 재실행 제거, 등가 변이(`raise-message`) 배치 diff, 시간 초과 변이 단독 재확인, 이전 판정에서도 생존한 변이 표시(표시 전용)를 추가했습니다.
  - Windows WSL 환경에서 네이티브 ext4 작업 디렉터리와 재사용 가상환경으로 실행해 속도를 개선했습니다(실패 시 기존 경로 자동 폴백).
  - 기계 단위 G6 파일 잠금을 두고 동시 실행 시 대기 안내를 출력합니다.
- **종료 검사 (`step.py`) · 병렬 슬라이스**:
  - `C9`를 위험도별로 구분했습니다(`low`: 표시 후 통과, `medium`: 새 생존 변이별 한 줄 이유, `high`/미확인: H9 필수).
  - `C5`에서 사용량(`model_usage`) 누락은 경고로 완화하고 분류·검토 기록 누락만 차단합니다.
  - `C6`에서 다른 슬라이스 소유 파일·잠금 키·통과 판정이 확인된 새 슬라이스 변경을 허용해 병렬 종료 마찰을 줄였습니다.
  - `harness/slice_rebase.py`로 슬라이스 기준 재배치를 지원합니다.
- **위임 승인 기록 분리**: `mark.py wait-start`/`wait-end --delegated`로 위임 승인을 사람 대기 시간·결정 수와 분리해 집계합니다.

### 위임 · 검토 · 환경 호환
- **격리 피드백 및 검토 실행 도구**: `adapters/tools/delegate_feedback.py`(환경 오류 조기 중단, Windows `.cmd`/`.bat` 메타문자 차단, 구현자 세션 이어가기)와 `adapters/tools/review_run.py`(새 세션 기본값, 연속 `REVISE` 경고, git 저장소가 아닌 폴더에서도 실행, 고위험 전수 점검 표, 문서 감사 `--doc-audit`)를 추가·강화했습니다.
- **선택적 취향 맥락 양식**: `templates/taste.md`를 추가했습니다(비차단·지연 로딩).
- **폐기 도구 정리**: 더 이상 쓰지 않는 레거시 GUI 오케스트레이터 래퍼 스크립트와 전용 검사를 제거했습니다.
- **순정 PC·크로스플랫폼 보완**: Windows CP949 환경 UTF-8 출력 안전화, `setup_env.py` Python 3.12+ 자동 탐색 및 `--no-wsl`, `doctor.py` 방어 점검, 줄 끝(LF) 정규화 공용 모듈(`harness/textio.py`), `upgrade.py` 원격 URL 토큰 마스킹을 적용했습니다.
- **소비 저장소 업그레이드 후 확인 절차 정리**: 업그레이드마다 `doctor.py`와 전후 게이트 비교를 수행하고, 전체 자기 검사(`selftest_runner.py`)는 이상이 의심될 때만 실행하도록 문서와 안내를 맞췄습니다.
- **설정·CI 정합성**: CI 템플릿의 Python 버전을 `3.12`로 맞추고, `config/workspace.toml` 및 `templates/config/workspace.toml`에서 소비자에게 없는 하네스 개발 전용 프로필·필수 경로를 정리했습니다.

## core-v0.6

- 슬라이스 상태 판정기(`harness/step.py`), 역할 상태 활성화·인계, 업그레이드 소유권/자기 교체, 게이트 증거 결속 및 pre-push 훅, KPI 시간 집계(`kpi.py --timing`)를 도입했습니다.
