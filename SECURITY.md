# 보안 안내 (Security Policy)

## 범위

**tdd-agent-harness**는 코딩 에이전트의 비적대적 지름길(테스트 수정, 사례 맞추기, 검증 없는 자기 보고)을 줄이기 위한 품질 게이트 프레임워크입니다. 악의적인 공격, OS 탈출, 임의 코드 실행을 막는 범용 보안 제품이나 OS 샌드박스가 아닙니다. 통제 범위와 잔여 위험은 [위협 모델](docs/threat-model.md)을 참고하세요.

## 작업 현황판 토큰 한도 조회

- **기본값(안전)**: `python -c "import sys; sys.path.insert(0, 'board'); import board; board.serve('.', open_browser=True)"` 는 자격 증명을 읽거나 외부 네트워크로 요청을 보내지 않습니다. 이 PC에 있는 Codex · Claude · AGY 의 로컬 기록(`~/.codex/sessions/rollout-*.jsonl`, `~/.claude/projects/**/*.jsonl`, `~/.gemini/antigravity-cli/brain/**/transcript.jsonl` 등)을 읽기 전용으로 열어 토큰 수(및 세션 제목·질문)만 집계합니다. 대화 내용 원문은 화면에 표시하지 않습니다.
- **선택형 실시간 조회(`HARNESS_BOARD_QUOTA_LIVE=1`)**: 이 환경변수를 켜고 현황판을 **새로 시작**했을 때만(이미 실행 중인 서버에는 적용되지 않으므로 종료 후 재시작 필요) 다음 두 동작이 추가됩니다.
  - 로컬 Claude OAuth 토큰을 읽어 `https://api.anthropic.com/api/oauth/usage` 로 한도 조회 요청을 보냅니다(리다이렉트 시 인증 헤더 전달을 차단하며 토큰 원문은 응답·로그에 남기지 않습니다).
  - 로컬 `agy usage --json` CLI를 실행해 Gemini (AGY) 한도를 조회합니다.
- **로컬 캐시**: 제공자별 한도 캐시는 `~/.agent-harness/cache/board_quota_*.json` 에 저장되며(POSIX `0600`), 토큰·비밀값은 제외합니다. Claude·AGY 캐시는 `HARNESS_BOARD_QUOTA_LIVE=1` 을 켰을 때만 읽고 씁니다.
- **전체 비활성화**: `HARNESS_BOARD_QUOTA_DISABLE=1` 을 설정하면 모든 한도 조회를 끕니다.

## 작업 현황판 열린 포트 보기

- **온디맨드 읽기 전용 조회**: 현황판 오른쪽 위 `포트` 버튼을 눌렀을 때만 이 PC에서 대기 중인 TCP 포트 목록(`Get-NetTCPConnection` / `ss` / `lsof`)을 읽기 전용으로 조회합니다. 서버 역할과 저장소·브랜치를 추정하기 위해 메모리 안에서만 대기 프로세스의 명령줄과 경로를 읽은 뒤 로컬 `.git` 정보에서 저장소 이름·브랜치만 추출합니다.
- **비밀 누출 차단 및 비활성화**: allowlist 필터로 명령줄(`cmdline`)·실행 파일 경로(`exe`)·작업 폴더 원문(`cwd`)과 토큰은 `/ports.json` 응답에서 완전히 제거하며, 현황판에는 프로세스 종료·실행 기능이 없습니다. `HARNESS_BOARD_PORTS_DISABLE=1` 을 설정하면 포트 조회를 끕니다.

## 신고 대상

다음과 같은 문제가 발견되면 비공개로 신고해 주세요.

- 하네스·어댑터 도구의 명령/인자 주입 또는 의도치 않은 셸 실행
- 격리 작업 공간, 업그레이드, 공개 내보내기 과정의 경로 탈출(심볼릭 링크·정션 포함)
- 로그, 오류 메시지, 공개 내보내기 결과물에서의 비밀 정보(토큰·경로·개인 정보) 누출
- 테스트 잠금, 권한 검사, 판정 증거 검증의 의도치 않은 우회

## 취약점 신고 방법

공개 이슈에 취약점 세부 내용이나 재현 코드를 올리지 마세요. GitHub 저장소의 **Security** 탭에서 **Report a vulnerability** (비공개 취약점 신고) 기능을 사용해 주세요.

신고 시 다음 정보를 함께 남겨 주시면 빠르게 확인할 수 있습니다.

- 영향받는 파일 또는 명령
- 운영체제, Python 버전, Git 버전
- 최소 재현 단계와 기대 결과/실제 결과
