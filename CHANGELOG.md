# Changelog

`core-v0.6` 이후 사용자에게 의미 있는 변경만 정리했습니다.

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
