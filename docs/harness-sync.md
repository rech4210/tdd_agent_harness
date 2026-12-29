# 하네스 ↔ 프로젝트 작업 방법

이 프로젝트는 `agent-harness` 에서 만들었다 (`harness/new_project.py`, 이전 방식은 clone). 하네스(판정 엔진 · 템플릿)와 프로젝트(도메인 코드 · 설정)는 **소유가 다르고, 고치는 곳도 다르다.**

## 0. 새 프로젝트 만들기 (agent-harness 에서)

```sh
python harness/new_project.py <대상 폴더> --package <이름> [--roles <프리셋>] [--upstream <하네스 주소>] [--commit]
```

- 하네스 저장소의 **커밋된 내용**에서 `harness/` · `adapters/` · `templates/` · `config/` · `docs/` 만 복사하고, `README.md` · `docs/HANDOFF.md` 는 `templates/project/` 틀로 만든다. 하네스 개발 이력(`dev/` · `HARNESS_*` · git 이력)은 들어가지 않는다.
- `--commit`(선택, 없으면 커밋 안 함, git 작성자 설정이 없으면 실패하고 이유 출력). push · 병합은 사람.
- 새 저장소: `git init` (기본은 커밋 없음, 사람이 첫 커밋 또는 `--commit` 선택), 원격 `upstream` = 하네스, `harness/UPSTREAM` = 기준 커밋 → 2절 받기가 그대로 돈다.
- 생성 뒤 환경 준비: `python adapters/python/setup_env.py --dry-run` 으로 계획 확인 뒤 실제 실행(선택 `--speckit <연동>`), 단계 순서와 “재생성” 표시 확인.
- 역할: `new_project.py` 는 `--roles` 를 주지 않아도 공통 안내 문서(`AGENTS.md` · `CLAUDE.md`, 정본 `templates/roles/common/`)를 항상 설치한다. `python harness/roles.py --preset <이름> [--slice <ID>]` (사람이 실행)는 에이전트 등록 · 배정을 `config/` 에 덧붙이며, 공통 안내 문서와 위임 도구의 구간은 바꾸지 않는다.
- 작업 지시서 머리말에 `family: <실제 실행 계열>` 을 적으면 GA 가 `config/agents.toml` 과 대조한다 (위임 도구의 프로필이 다른 계열 모델을 돌리는 경우를 잡는다).

## 1. 소유 경계

| 경로 | 소유 | 누가 고치나 | 업그레이드 때 |
|:---|:---|:---|:---|
| `harness/` · `adapters/` · `templates/` | **하네스** | agent-harness 저장소에서만 | 상류 내용으로 바뀐다 |
| 상류 `docs/` | **하네스 소유 문서** | 필요 시 고친다 | 프로젝트가 안 고친 것은 갱신 · 없는 것은 추가 · 고친 것은 “건너뜀” |
| 루트 `CLAUDE.md` · `AGENTS.md` 역할 구간 | **하네스** | 고치지 않는다 | 없으면 `templates/roles/common/` 에서 생성, 고치지 않은 옛 프리셋 · 공통 구간은 새 공통판으로 전환(구간 밖 보존 · 중복 글 알림), 고친 것 · `config/role-state.json` 저장소는 건너뜀 + 알림 |
| `config/roles.toml` 관리 구간 (`# harness:rules:begin vN` ~ `# harness:rules:end`) | **하네스** | 고치지 않는다 (기준 `templates/config/rules/vN.toml`, `python harness/rules.py sync` 로 갱신) | `upgrade.py` 는 건드리지 않고 안내만 출력, 일감 경계에서 `rules.py sync` 로 갱신 |
| `config/roles.toml` 구간 밖 (역할 권한 · `[rules] pin`) · 그 밖의 `config/*.toml` | 프로젝트 | 사람만 (게이트 · 역할 · 배정 = 규칙) | 그대로 |
| `src/` · `tests/` · `specs/` · `reports/`, 상류에 없는 `docs/` | 프로젝트 | 역할 규칙(`config/roles.toml`)대로 | 그대로 |

원칙: **프로젝트 안의 `harness/` 를 직접 고치지 않는다.** 업그레이드 때 덮어쓰이고, 에이전트 역할은 `harness/**` 를 금지당한다(G0).

## 2. 하네스 → 프로젝트 (받기)

**하네스 업그레이드(`upgrade.py`)는 진행 중인 일감 도중에 하지 않고 일감 사이에만 한다.** 일감 도중에 올리면 실행 중이던 변이 검사(G6)나 부분 판정을 버리고 처음부터 다시 돌려야 한다.

```sh
git status                                                   # 하네스 소유 경로에 커밋 안 된 변경이 있으면 upgrade 가 멈춘다
python harness/run_gates.py --role implementer --base HEAD --only <게이트 목록 (G0 빼고), 예: GS,GT,GC,G1,G2,G3,G6,G7>   # 업그레이드 전 결과
python harness/upgrade.py --remote upstream --ref <태그 또는 main> --dry-run   # 바뀔 파일 보기
python harness/upgrade.py --remote upstream --ref <태그 또는 main>
python harness/doctor.py
python harness/run_gates.py --role implementer --base HEAD --only <같은 게이트>   # 업그레이드 뒤 결과 — 전과 같아야 한다
git commit -m "Upgrade harness from agent-harness <ref> (<무엇이 바뀌었나>)"
```

### 업그레이드 뒤 확인 절차

| 구분 | 할 일 |
|:---|:---|
| 항상 | `python harness/doctor.py` |
| 항상 | 업그레이드 전과 같은 게이트를 돌려 결과가 같은지 비교 |
| 의심될 때만 | `python harness/selftest_runner.py --workers 8` (진행 출력·로그는 기본 임시 폴더) |

하네스 자기 검사(`selftest_runner.py`)는 업그레이드 때마다 돌리지 않는다. 아래 중 하나라도 해당하면 자기 검사를 돌린다.

1. `doctor.py`가 실패한다.
2. 게이트 결과가 업그레이드 전과 다르고, 프로젝트 코드로 설명되지 않는다.
3. 하네스 명령이 오류로 멈추거나 같은 입력에 다른 판정을 낸다.
4. 소비 저장소의 `harness/`나 `adapters/`가 기록된 상류 커밋(`harness/UPSTREAM`)과 다르다.
5. 운영체제, Python, `git`의 큰 버전이 바뀌었거나 그 컴퓨터에서 처음 쓴다.
6. 상류에서 전체 통과가 확인되지 않은 커밋을 받았다.

- 1~3번처럼 의심되는 부분이 분명하면 `--only`로 관련 파일부터 돌린다.
- 이 완화는 소비 저장소에만 적용한다. **상류 저장소의 전체 selftest 규칙은 그대로다.** 게이트 비교와 `doctor.py`는 생략할 수 없다.

- 받을 때: 태그(`core-v0.x`) 를 기본으로. `main` 은 필요한 수정이 아직 태그에 없을 때만.
- upgrade 가 상류 `docs/` 중 프로젝트가 안 고친 것은 갱신 · 없는 것은 추가 · 고친 것은 “건너뜀”으로 알린다. “안 고침”은 프로젝트 사본이 **상류 이력의 어느 판과든** 같다는 뜻이다(프로젝트를 만든 판과 지난 업그레이드 판이 달라도 된다).
- 루트 `CLAUDE.md` · `AGENTS.md`의 역할 구간(`harness:roles`)은 없으면 `templates/roles/common/` 에서 생성하고, 파일에 관리 구간이 없으면 기존 글을 보존한 채 끝에 추가한다. 관리 구간 안이 상류 이력의 어느 프리셋 · 공통판과든 같으면 새 공통판으로 전환하며, 구간 밖의 글은 바이트 그대로 두고 역할 · 리드 · 검토자 관련 글이 있으면 자동 삭제하지 않고 파일:줄을 알린다. 구간 안을 직접 고친 경우와 `config/role-state.json` 이 있는 저장소는 자동으로 바꾸지 않고 건너뜀과 안내만 출력한다.
- `harness/upgrade.py` 자신이 바뀌는 업그레이드는 새 코드로 한 번 이어 실행해 문서 · 역할 구간까지 처리한다(`--dry-run` 은 “자기 교체”만 알림). **이 기능이 없는 예전 판(2026-10-19 이전)에서 올라올 때는 upgrade 를 두 번 실행한다** — 첫 실행은 하네스 코드만 바꾸고, 두 번째 실행이 문서 · 역할 구간을 갱신한다.
- 바뀐 것이 없어도 `harness/UPSTREAM`에 대상 커밋을 기록한다.
- 커밋 전 업그레이드 diff 는 하네스 소유 경로(`harness/` · `adapters/` · `templates/` · 문서)라서 구현자 역할의 G0 가 늘 막는다. 그래서 판정이 그대로인지는 G0 를 뺀 게이트를 `--only` 로 업그레이드 전후에 돌려 비교한다. run_gates 는 앞 게이트가 실패하면 멈추므로, 구현이 병합 전이라 원래 실패하던 게이트(예: G1 · G2)가 있으면 그 게이트를 빼고 다시 돌리거나 게이트별로 나눠 돌려 전후가 같은지 본다. 업그레이드로 설정 형식이 바뀐 게이트(아래 "기존 소비 저장소 설정 추가")는 설정을 반영한 뒤 돌린다.
- 판정이 바뀌면(통과하던 게 실패 등) 커밋하지 말고 3절의 문제 기록으로.
- **규칙 버전(`templates/config/rules/vN.toml`)과 `rules.py sync`**: `upgrade.py` 는 `config/` 를 건드리지 않고 새 규칙 버전 안내만 출력한다. 일감 시작 경계에서 `python harness/rules.py status` → `python harness/rules.py sync --wo <WO>` 로 `config/roles.toml` 의 관리 구간만 갱신하며, 관리 구간은 하네스 소유(손 수정 금지, 덮어쓰기 층 없음)다. 관리 구간만 바뀌는 `sync` 는 역할 상태 해시에서 제외되어 재활성화 승인이 필요 없다(구간 밖 변경은 승인 필요).
- **비상 고정(`[rules] pin`)**: 특정 규칙 버전에 고정해야 할 때는 관리 구간 밖 `config/roles.toml` 에 `[rules]` 와 `pin = <버전>` 을 적고 `python harness/rules.py sync --wo <WO>` 를 실행한다(고정 시 GA 의 새 규칙 경고 없음).
- **기존 소비 저장소 이관 절차**: 관리 구간이 없는 옛 `config/roles.toml` 은 GA 가 `[규칙]` 이관 경고만 띄우고 옛 규칙대로 동작한다. 이관은 **사람이** 먼저 `python harness/rules.py sync --wo <WO> --dry-run` 으로 변경 계획을 확인(파일 · 원장 불변)한 뒤 일감 경계에서 `python harness/rules.py sync --wo <WO>` 를 실행한다(여기서 이관 실행은 하지 않는다).
- 그 밖의 `config/*.toml` 형식 변경은 기존처럼 사람이 상류 템플릿과 대조해 맞춘다.

### 기존 소비 저장소 설정 추가 (C1 · C4)

`config/gates.toml` · `.gitignore` · `pyproject.toml` 은 프로젝트(사람) 소유이므로 `upgrade.py` 가 자동으로 바꾸지 않는다. 기존 소비 저장소에서 종료 검사 C1 · C4 보완을 받으려면 사람이 아래 항목을 직접 반영한다.

1. `.gitignore` (C1 — 기존 `.venv-wsl/` 은 유지하고 끝 슬래시 없는 항목을 추가):

```gitignore
/.venv-wsl
.venv-wsl/
```

2. `pyproject.toml` `[tool.pytest.ini_options]` (C1 — `.venv-wsl` · `mutants` 를 수집에서 제외):

```toml
[tool.pytest.ini_options]
norecursedirs = [".*", "build", "dist", "CVS", "_darcs", "{arch}", "*.egg", "venv", ".venv", ".venv-wsl", "mutants", "node_modules"]
```

3. `config/gates.toml` G7 `cmds` (C4 — bandit 이 `pyproject.toml` 설정을 읽도록 `-c pyproject.toml` 추가):

```toml
["bandit", "-q", "-c", "pyproject.toml", "-r", "src/<package>"]
```

4. `pyproject.toml` `[project.optional-dependencies]` 및 `[tool.bandit]` (C4 — `bandit` → `bandit[toml]` 로 바꾸고 `[tool.bandit]` 표 추가):

```toml
# [project.optional-dependencies] test 목록에서 "bandit" -> "bandit[toml]>=1.7.5"

[tool.bandit]
# [tool.bandit] 의 exclude_dirs · tests 로 G7 검사 범위를 줄이지 않는다. skips 는 사람 결정 ID(D-##)를 주석에 적을 때만 추가한다(예: B105 오탐).
# 오탐 제외는 사람 결정(H10) — 항목을 추가할 때는 결정 ID(D-##)를 주석에 함께 적는다
skips = []
```

5. 이관 · 신뢰 경계:

- 잠금의 일감 ID: 옛 원장의 `wo` 없는 `test_lock` 은 원장의 첫 `--wo` 잠금 앞에 있는 것만 모든 WO 의 것으로 센다. 첫 `--write-lock --wo <WO>` 부터 새 규칙(작업 트리가 여럿이거나 원장에 일감 ID 가 있는 잠금이 있으면 `--wo` 필수)이 적용된다. 지운 작업 트리가 남아 있으면 `git worktree prune` 으로 정리한다.
- 변이 재사용 캐시(`<git 공용 폴더>/harness-cache`)는 저장소 쓰기 권한이 있으면 바꿀 수 있다. 재사용 대조는 변이 ID · 잡힌 변이 집합만 보고 어느 테스트가 잡았는지(`killed_by`)는 검증하지 않는다 — 구현자에게 명령 실행 권한을 주지 않는 것이 전제다. 본 변이 실행 요약을 읽지 못하면(변이 도구 산출물이 없음 등) 대조 없이 재사용한다.
- 종료 검사 C6: 판정 뒤 바뀐 경로 중 다른 슬라이스 · lead · 사람 소유는 막지 않는다. 루트의 도구 설정 파일(어댑터 `tool_config_files`)도 lead 소유로 통과한다. 판정 뒤 새로 선언된 슬라이스의 새 파일은 그 슬라이스 자신의 통과 판정이 같은 내용으로 포함할 때만 통과한다. 그 판정에도 C1 산출물 · C2 · C3 검사를 같게 적용하고, 일감 ID 는 판정 시점과 지금 slices.toml 이 같아야 하며, 막히면 원인(판정 없음 · 잠금 없음 · 합성 미완성 · 판정 실패 · 검사 실패 · 판정 커밋 없음 · 선언 없음 · 일감 ID 다름 · 범위 밖 · 내용 바뀜)을 파일 옆에 적는다.
- 남는 위험(고른 구조의 한계): 새 슬라이스의 판정이 실제로 통과했으면, 그 슬라이스의 파일이 다른 슬라이스의 판정된 모듈을 **가려도**(같은 import 이름의 패키지 · 모듈 · 캐시 파일) C6 은 통과한다. 병렬 종료는 병합된 조합을 main 에서 다시 판정하지 않으므로, 이 위험은 lead 가 slices.toml 의 새 슬라이스 범위(`files` · `tests`)를 다른 슬라이스의 import 경로와 겹치지 않게 선언하는 데 기댄다.

## 3. 프로젝트 → 하네스 (고치기)

프로젝트에서 하네스 결함 · 빠진 기능을 찾았을 때:

| 단계 | 어디서 | 하는 일 |
|:---|:---|:---|
| 1 | 프로젝트 | `reports/spec_issues.md` (없으면 `templates/issue-log.md` 로 만든다) 에 **유형 = 하네스** 로 적는다: 재현 방법 · 기대 · 실제 · 영향 |
| 2 | 프로젝트 | 막히면 임시 우회는 **설정(`config/`)으로만**, 이유를 결정 기록에. `harness/` 패치는 하지 않는다 |
| 3 | agent-harness | 하네스 개발 방식으로 고친다: Red 판정 사례(`harness/selftest/check_*.py`) → 작업 지시서 → 구현 위임 → 세션 밖 판정 + diff 읽기 → 레드팀 → 사람 병합 → 태그 |
| 4 | 프로젝트 | 2절로 받는다. 문제 기록에 "하네스 `<태그>` 에서 고침" |

- 프로젝트 이름 · 도메인 단어는 하네스 Core 에 넣지 않는다 (`harness/selftest/check_core_agnostic.py` 가 검사).
- 하네스 쪽 판정 사례에는 프로젝트 코드를 복사하지 말고, 같은 상황을 만드는 **최소 사례**를 새로 쓴다.

## 4. 문서

상류 `docs/` 중 프로젝트가 안 고친 것은 `upgrade.py` 가 상류 내용으로 갱신하고, 없는 것은 추가하며, 프로젝트가 고친 문서는 건너뜀으로 보호한다. 상류에 없는 프로젝트 고유 문서는 건드리지 않는다.
