---
name: harness-install
description: 에이전트 하네스의 실행 환경(Python 3.12+, Git, 선택적 에이전트 CLI·WSL)을 점검하고, 상류 저장소·기존 소비 저장소·빈 폴더를 구분해 설치·업그레이드·환경 준비를 안내한다. "하네스 설치", "하네스 환경 점검", "하네스 업그레이드", "하네스 초기 세팅", "/harness-install", "install harness", "check harness environment", "upgrade harness" 같은 요청에 쓴다.
---

# /harness-install — 하네스 환경 점검 · 설치 · 업그레이드 안내

이 스킬은 환경 점검과 경로 분기, 안전한 실행 절차 안내를 담당한다. 실제 점검·설치·업그레이드 판정은 저장소 안의 공식 스크립트가 수행한다.
기본은 한국어로 답하되, 사용자가 영어로 요청하면 영어로 답한다 (Reply in English if the user writes in English).

## 1. 환경 사전 점검 (읽기 전용)

먼저 현재 PC의 기본 도구를 확인한다.

- Python 3.12+: Windows는 `py --list`, macOS/Linux는 `python3.12 --version`
- Git: `git --version`
- (선택) 에이전트 CLI: `codex --version`, `claude --version`, `agy --version` 등 사용하려는 도구만 확인
- (선택) WSL (Windows 전용): `wsl --status`

**중요:** **WSL과 Codex CLI는 해당 기능(Windows 변이 시험 / 외부 Codex 검토)을 쓸 때만 필요하다.** 기본 설치·점검을 막는 필수 조건으로 취급하지 않는다.

## 2. 대상 저장소 판별 및 경로 분기

항상 대상 경로의 실제 경로(`realpath`)와 심볼릭 링크 대상을 먼저 확인한 뒤 아래 넷 중 하나로 분기한다.

### A. 상류 저장소 자체인 경우
`harness/new_project.py` 와 함께 `tests/selftest_runner.py` 또는 `board/board.py` 가 있고 `harness/UPSTREAM` 이 없으면 상류 저장소다.

- 상류 자신에 `harness/upgrade.py` 나 `harness/new_project.py` 를 실행하지 않는다.
- 상류 내부 경로를 새 프로젝트 대상 폴더로 삼지 않는다.
- 점검만 원하면: `python harness/doctor.py` (Windows는 `py -3.12 harness/doctor.py`)
- 전역 현황판 실행이 필요하면 (`board/board.py` 는 `__main__` 진입점이 없으므로 `serve()` 를 직접 호출한다):
  ```
  python -c "import sys; sys.path.insert(0, 'board'); import board; board.serve('.', open_browser=False)"
  ```
  (Windows는 `py -3.12`, 브라우저를 함께 열려면 `open_browser=True` 로 바꾼다.)
- 새 소비 저장소를 만들려면: `harness-new-repo` 스킬로 안내한다.

### B. 기존 소비 저장소인 경우
`harness/UPSTREAM` 또는 `harness/upgrade.py` 가 있으면 기존 소비 저장소다.

- `harness/new_project.py` 를 다시 실행하지 않는다. 반드시 업그레이드 경로를 사용한다.
- **최신 버전 확인(읽기 전용):** 네트워크를 한 번만 조회해 `fetch`·파일 변경 없이 최신 `core-v*` 태그와 `harness/UPSTREAM` 을 비교한다:
  ```
  python harness/upgrade.py --remote <원격> --check
  ```
- **업그레이드 미리보기 우선:** 먼저 아래 명령으로 바뀔·삭제될 파일을 확인하고 사용자에게 쉬운 말로 설명한다.
  ```
  python harness/upgrade.py --remote <원격> --ref main --dry-run
  ```
  참고: `--dry-run` 도 내부적으로 `git fetch` 를 수행해 Git 원격 참조 메타데이터(`FETCH_HEAD` 등)를 갱신할 수 있으나, 작업 트리 파일 변경과 커밋은 하지 않는다.
- **본 실행은 명시 승인 후에만:** 사용자가 확인하고 동의했을 때만 실행한다.
  ```
  python harness/upgrade.py --remote <원격> --ref main
  ```
  (끝에서 빈 설정 자리 안내가 나오면 먼저 `python adapters/tools/harness_models.py slots` 로 미리보기를 보여 주고, 사용자 확인 후에만 `--config-slots yes` 또는 `python adapters/tools/harness_models.py slots --apply` 를 사용한다.)
- **소유 경계 안내:**
  - 하네스 소유(`harness/`, `adapters/`, `templates/` — 상류 3개 경로 기준 93개 파일, 소비 저장소의 `harness/UPSTREAM` 포함 시 94개): 상류 기준으로 추가·갱신되며, 직전 `harness/UPSTREAM` 에만 있던 상류 삭제 파일은 자동 정리된다.
  - 프로젝트 소유(`config/`, `src/`, `tests/`, `reports/`, 사용자가 작성·수정한 `docs/PRODUCT.md` 및 상류 문서 복사본): 덮어쓰지 않고 보존한다.
  - 업그레이드는 커밋하지 않는다. 변경 내용을 사용자가 확인한 뒤 커밋한다.

### C. 기존 소비 저장소의 Python 환경 준비 · 점검
- 환경 준비 미리보기(WSL 미사용 시 `--no-wsl`):
  ```
  python adapters/python/setup_env.py --dry-run
  python adapters/python/setup_env.py --dry-run --no-wsl
  ```
- 사용자 확인 후 본 실행(끝에서 `harness/doctor.py` 를 자동 실행한다):
  ```
  python adapters/python/setup_env.py
  python adapters/python/setup_env.py --no-wsl
  ```
- 단순 상태 점검만 원하면:
  ```
  python harness/doctor.py
  ```

### D. 빈 폴더 또는 아직 없는 새 프로젝트 경로인 경우
새 소비 저장소 생성 절차인 `harness-new-repo` 스킬로 안내한다. (일반 파일이 들어 있는 비-소비 기존 폴더는 업그레이드 대상이 아니므로 덮어쓰지 않고 사용자에게 안내한다.)

## 3. 모델 설정 안내 (선택)

에이전트별 모델 · effort · fallback · 세션 방식은 공식 명령으로 조회하고 바꾼다.

1. 현재 설정 조회:
   ```
   python adapters/tools/harness_models.py show
   ```
2. 변경은 `--apply` 없는 미리보기를 먼저 보여 주고, 사용자가 명시적으로 동의했을 때만 `--apply` 를 붙인다.
3. 승인 경계를 정확히 구분한다 (`harness/role_state.py`):
   - `config/agents.toml` 의 운용 값(`model`, `effort`, `fallback`, `[sessions]` 표): 사용자가 직접 변경 가능하며 역할 재승인(H10)이 필요 없다.
   - `config/agents.toml` 의 그 밖의 항목(`family`, 에이전트 추가·삭제 등)과 `config/roles.toml` 의 역할 정의·배정 변경: 역할 승인(H10) 대상이므로 이 스킬에서 임의로 바꾸지 않는다.

## 4. 필수 안전 가드

- **경로 검증:** 항상 실제 경로(`realpath`)와 심볼릭 링크를 확인하고, 상류 저장소 내부 경로는 설치·생성 대상으로 거부한다.
- **부분 생성물 보호:** 설치·생성 중 실패해도 부분 생성된 폴더를 자동으로 재귀 삭제하지 않는다. 경로와 실패 원인을 알리고 사용자 지시를 기다린다.
- **기존 파일 보호:** 기존 `docs/PRODUCT.md` 및 `config/*.toml` 을 임의로 덮어쓰지 않는다.
- **비밀 정보 보호:** 토큰, API 키, 인증 환경변수, 개인 설정 원문을 출력하거나 문서에 복사하지 않는다. `harness/new_project.py` 는 상류 `origin` 주소를 새 저장소의 `upstream` 원격으로 자동 등록할 수 있으므로, 인증정보가 포함된 원격 URL 이 복사되지 않도록 생성 전에 점검한다.
- **관리 세션 격리:** 상류·관리 대화창에서 소비 저장소의 점검·게이트 명령(`harness/run_gates.py`, `harness/doctor.py` 등)을 대신 실행할 때는 `HARNESS_LIVE_DISABLE=1`(또는 `run_gates.py --no-live`)을 붙여 관리 세션이 소비 저장소 현황판 세션 목록에 섞여 등록되지 않게 한다.
- **Git 변경 승인:** 커밋(`--commit`), `origin` 등 추가 원격 등록(`git remote add`), `push`, 게시 작업은 각각 사용자의 명시적 요청이 있을 때만 수행한다.
- **스킬 배치 안내:** `harness/new_project.py` 는 `OWNED_PATHS`(`harness`, `adapters`, `templates`, `config`, `docs`)와 `.gitignore` · `.gitattributes` 만 복사하며 `.agents/skills` · `.claude/skills` 는 자동 복사하지 않는다. 저장소 스킬은 `harness/upgrade.py` 가 `templates/skills/` 에서 동기화하고, 전역 스킬(`harness-install`, `harness-new-repo`)은 사용자 전역 `~/.agents/skills/` 에서 관리한다.
