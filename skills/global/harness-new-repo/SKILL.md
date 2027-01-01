---
name: harness-new-repo
description: 상류 에이전트 하네스 저장소를 기준으로 새 소비 저장소를 생성하고, 선택적으로 기획서 연결·모델 설정·환경 점검을 안내한다. "새 소비 저장소 만들어줘", "하네스 프로젝트 생성", "하네스 새 저장소", "/harness-new-repo", "create harness repo", "new consumer repo", "scaffold harness project" 같은 요청에 쓴다.
---

# /harness-new-repo — 새 하네스 소비 저장소 생성

이 스킬은 새 소비 저장소를 만들기 위한 입력 수집, 사전 점검, 안전한 생성 실행, 생성 후 선택 절차를 안내한다. 실제 생성은 상류 저장소의 `harness/new_project.py` 가 수행한다.
기본은 한국어로 답하되, 사용자가 영어로 요청하면 영어로 답한다 (Reply in English if the user writes in English).

## 1. 필수 입력 수집

한 번에 하나씩 묻는다. 사용자가 이미 말한 항목은 다시 묻지 않는다.

1. **상류 하네스 저장소 로컬 경로**: `<상류 저장소 경로>/harness/new_project.py` 가 실제로 있는지 확인한다.
2. **대상 폴더 경로**:
   - 존재하지 않거나 비어 있는 폴더만 허용한다.
   - 실제 경로(`realpath`)와 심볼릭 링크 대상을 먼저 확인한다.
   - 상류 저장소 내부 경로는 거부한다.
   - 비어 있지 않으면 대상 폴더를 판별해 분기한다:
     - 기존 소비 저장소(`harness/UPSTREAM` 또는 `harness/upgrade.py` 존재): 생성하지 말고 `harness-install` 스킬의 업그레이드 경로(`harness/upgrade.py`)로 안내한다.
     - 일반 파일이 들어 있는 비-소비 기존 프로젝트 폴더: `new_project.py` 와 `upgrade.py` 모두 실행하지 않고, 빈 새 폴더를 지정하거나 수동 통합할지 사용자에게 묻는다.
3. **Python 패키지 이름**: `^[a-z_][a-z0-9_]*$` 형식(소문자 영문·숫자·밑줄, 숫자로 시작 불가)인지 확인한다.
4. **(선택) 추가 항목**: 기획서/명세 문서 경로, `--upstream <주소>`(인증정보 없는 주소만 사용), 초기 모델 설정 희망 여부.

## 2. 사전 점검

생성 실행 전에 아래 항목을 읽기 전용으로 확인한다.

- **Python 3.12+**: Windows는 `py -3.12 --version`, macOS/Linux는 `python3.12 --version`.
- **상류 소유 경로 청결 상태** (상류 저장소 루트에서 실행):
  ```
  git status --porcelain -- harness adapters templates config docs
  ```
  커밋되지 않은 변경이나 추적되지 않은 파일이 남아 있으면 `new_project.py` 가 생성을 거부하므로 먼저 사용자에게 알리고 임의로 정리·삭제하지 않는다.
- **`upstream` 원격 자동 등록 · 인증정보 점검**:
  `harness/new_project.py` 는 생성 과정에서 새 저장소에 `git remote add upstream <주소>` 를 **자동 실행**한다. `--upstream` 을 생략하면 상류 저장소의 `origin` URL(없으면 상류 로컬 절대 경로)을 그대로 복사한다.
  - 상류 `origin` URL 의 원문은 출력하지 않고, 사용자명·토큰·비밀번호(`user:pass@`, 쿼리 토큰 등) 포함 여부만 점검한다.
  - 인증정보가 포함되어 있거나 원격 URL 복사를 원치 않으면 기본 실행을 중단하고, 사용자 승인 후 인증정보 없는 `--upstream <주소>`(예: 상류 로컬 경로 또는 공개 HTTPS 주소)를 지정해 실행한다.

## 3. 저장소 생성 실행

기본 명령은 커밋 없이 실행한다(상류 저장소 루트에서 실행).

```
python harness/new_project.py "<대상 폴더>" --package <패키지명> [--upstream <인증정보 없는 주소>]
```

- `--commit` 옵션은 사용자가 초기 커밋을 명시적으로 요청한 경우에만 붙인다(사용자 Git `user.name` / `user.email` 설정이 필요하다).
- `upstream` 원격은 위 2절의 점검·안내에 따라 자동 등록됨을 미리 알린다. `origin` 등 추가 원격 등록·푸시·게시는 별도 명시 요청이 있을 때만 수행한다.
- **생성 범위 안내:**
  - 소비자 소유 경로(`harness/`, `adapters/`, `templates/`; 상류 전용 `tests/selftest/` 와 `board/` 는 포함되지 않음)
  - 프로젝트 설정·문서 틀(`config/`, `docs/PRODUCT.md`, `AGENTS.md`, `CLAUDE.md`, `.gitignore`, `.gitattributes`, `harness/UPSTREAM`)
  - 프로젝트 스킬(`templates/skills/*`: `handoff`, `harness-info`, `harness-models`, `harness-refactor`)은 생성 시 `.agents/skills/` 와 `.claude/skills/` 에 자동 설치된다(`--commit` 사용 시 첫 커밋에 함께 포함됨). 전역 스킬(`harness-install`, `harness-new-repo`)은 복사하지 않는다.
- **실패 시 안전 가드:** 생성 도중 실패하여 대상 폴더가 일부만 만들어져도 자동으로 재귀 삭제하지 않는다. 대상 경로와 실패 원인을 보고하고 사용자 지시를 기다린다.
- **관리 세션 격리:** 상류·관리 대화창에서 새 소비 저장소의 점검·게이트 명령(`harness/run_gates.py`, `harness/doctor.py` 등)을 대신 실행할 때는 `HARNESS_LIVE_DISABLE=1`(또는 `run_gates.py --no-live`)을 붙여 관리 세션이 소비 저장소 현황판 세션 목록에 섞이지 않게 한다.

## 4. 생성 후 선택 단계

모두 미리보기와 사용자 명시 승인 우선으로 진행한다.

### A. 기획서 연결 (사용자가 제공한 경우)
- 원본 기획서 파일은 절대 이동·삭제·수정하지 않고 보존한다.
- 대상 저장소의 기존 `docs/PRODUCT.md` 가 이미 사용자 내용으로 채워져 있으면 덮어쓰지 않는다.
- 토큰, API 키, 인증 환경변수, 개인 설정 원문은 어떤 경우에도 기획서나 `docs/PRODUCT.md` 로 복사하지 않는다.

### B. 모델 설정 (사용자가 요청한 경우)
대상 저장소 루트에서 실행한다.

1. 현재 설정 확인:
   ```
   python adapters/tools/harness_models.py show
   ```
2. 변경은 `--apply` 없는 미리보기를 먼저 보여 주고, 사용자가 명시적으로 동의했을 때만 `--apply` 로 저장한다.
3. 승인 경계를 정확히 구분한다 (`harness/role_state.py`):
   - `config/agents.toml` 의 운용 값(`model`, `effort`, `fallback`, `[sessions]` 표): 역할 재승인(H10) 불필요.
   - `config/agents.toml` 의 그 밖의 항목(`family`, 에이전트 추가·삭제 등)과 `config/roles.toml` 의 역할 정의·배정 변경: H10 역할 승인 대상.

### C. Python 환경 준비 · 점검 안내
- **WSL과 Codex CLI는 해당 기능(Windows 변이 시험 / 외부 Codex 검토)을 쓸 때만 필요하다.**
- 미리보기(WSL 미사용 시 `--no-wsl`):
  ```
  python adapters/python/setup_env.py --dry-run
  python adapters/python/setup_env.py --dry-run --no-wsl
  ```
- 사용자 승인 후 실행(끝에서 `harness/doctor.py` 자동 실행)하거나, 단순 점검만 필요하면 `python harness/doctor.py` 를 실행한다.

### D. Git 커밋 · 추가 원격 등록 · 푸시 · 게시
첫 커밋, `origin` 등 추가 원격 등록(`git remote add`), `git push`, 외부 게시 작업은 각각 사용자의 명시적 요청이 있을 때만 수행한다. (`new_project.py` 가 자동 등록한 `upstream` 원격의 주소도 인증정보 포함 여부를 최종 확인한다.)
