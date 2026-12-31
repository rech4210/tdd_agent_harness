# 하네스 ↔ 프로젝트 작업 방법

이 프로젝트는 `agent-harness` 에서 만들었다 (`harness/new_project.py`). 하네스(흐름 · 검사 도구 · 템플릿)와 프로젝트(도메인 코드 · 설정)는 **소유가 다르고, 고치는 곳도 다르다.**

## 0. 새 프로젝트 만들기 (agent-harness 에서)

```sh
python harness/new_project.py <대상 폴더> --package <이름> [--upstream <하네스 주소>] [--commit]
```

- 하네스 저장소의 **커밋된 내용**에서 `harness/` · `adapters/` · `templates/` · `config/` · `docs/` 만 복사하고, `README.md` · `docs/HANDOFF.md` 는 `templates/project/` 틀로 만든다. 하네스 개발 이력(`dev/` · git 이력)은 들어가지 않는다.
- `--commit`(선택, 없으면 커밋 안 함, git 작성자 설정이 없으면 실패하고 이유 출력). push · 병합은 사람.
- 새 저장소: `git init`, 원격 `upstream` = 하네스, `harness/UPSTREAM` = 기준 커밋 → 2절 받기가 그대로 돈다.
- 공통 안내 문서(`AGENTS.md` · `CLAUDE.md`, 정본 `templates/roles/common/`)를 항상 설치한다.
- 생성 뒤 환경 준비: `python adapters/python/setup_env.py --dry-run` 으로 계획 확인 뒤 실제 실행(선택 `--speckit <연동>`).

## 1. 소유 경계

| 경로 | 소유 | 누가 고치나 | 업그레이드 때 |
|:---|:---|:---|:---|
| `harness/` · `adapters/` · `templates/` | **하네스** | agent-harness 저장소에서만 | 상류 내용으로 바뀐다 |
| 상류 `docs/` | **하네스 소유 문서** | 필요 시 고친다 | 프로젝트가 안 고친 것은 갱신 · 없는 것은 추가 · 고친 것은 “건너뜀” |
| 루트 `CLAUDE.md` · `AGENTS.md` 관리 구간 | **하네스** | 고치지 않는다 | 없으면 `templates/roles/common/` 에서 생성, 고치지 않은 옛 구간은 새 공통판으로 전환(구간 밖 보존), 고친 것은 건너뜀 + 알림 |
| `.claude/skills/` · `.agents/skills/` | **하네스** | 고치지 않는다 | `templates/skills/` 와 같으면 갱신, 없으면 추가, 고쳤으면 건너뜀 |
| `config/*.toml` | 프로젝트 | 사람만 | 건드리지 않는다 |
| `src/` · `tests/` · `specs/` · `reports/`, 상류에 없는 `docs/` | 프로젝트 | 프로젝트 규칙대로 | 그대로 |

원칙: **프로젝트 안의 `harness/` 를 직접 고치지 않는다.** 업그레이드 때 덮어쓰인다.

## 2. 하네스 → 프로젝트 (받기)

**하네스 업그레이드(`upgrade.py`)는 진행 중인 일감 도중에 하지 않고 일감 사이에만 한다.**

```sh
git status                                                   # 하네스 소유 경로에 커밋 안 된 변경이 있으면 upgrade 가 멈춘다
python harness/run_gates.py --role implementer --base HEAD --only G1,G2,G3,G7   # 업그레이드 전 결과
python harness/upgrade.py --remote upstream --ref <태그 또는 main> --dry-run     # 바뀔 파일 보기
python harness/upgrade.py --remote upstream --ref <태그 또는 main>
python harness/doctor.py
python harness/run_gates.py --role implementer --base HEAD --only G1,G2,G3,G7   # 업그레이드 뒤 결과 — 전과 같아야 한다
git commit -m "Upgrade harness from agent-harness <ref> (<무엇이 바뀌었나>)"
```

### 업그레이드 뒤 확인 절차

| 구분 | 할 일 |
|:---|:---|
| 항상 | `python harness/doctor.py` |
| 항상 | 업그레이드 전과 같은 검사(`G1,G2,G3,G7` 등)를 돌려 결과가 같은지 비교 |
| 의심될 때만 (상류 저장소) | `python tests/selftest_runner.py --workers 8` (소비 저장소에는 복사되지 않으며, 상류 `agent-harness` 에서 실행) |

- 하네스 자기 검사(`tests/selftest_runner.py`)는 상류 저장소(`agent-harness`)에 두고 소비 저장소에는 복사하지 않는다. 소비 저장소는 `harness/doctor.py` 와 전후 게이트(`harness/run_gates.py`) 비교로 확인하고, 하네스 자체 결함이 의심되면 상류에서 자기 검사를 돌린다.
- 이 완화는 소비 저장소에만 적용한다. **상류 저장소의 전체 selftest 규칙은 그대로다.**
- 판정이 바뀌면 커밋하지 말고 3절의 문제 기록으로 남긴다.
- 줄인 하네스에서는 옛 검사(`GA` · `G0` · `GS` · `GT` · `GC` · `G6`)가 `config/gates.toml` 에 남아 있어도 건너뛰고 알려 준다. 필요하면 프로젝트 `config/gates.toml` 에서 정리한다.
- 단위 시험이 느린 프로젝트는 `config/gates.toml` `G2` 명령의 `"-m", "pytest"` 자리에 `"adapters/python/split_tests.py", "4"` 를 넣어 4묶음으로 나눠 돌릴 수 있다. 이 경우 `reports/.split_times.json` 은 `.gitignore` 에 추가한다.

## 3. 프로젝트 → 하네스 (고치기)

하네스 자체의 결함이나 개선은 소비 프로젝트 안에서 직접 고치지 않고 상류에 알린다.

| 단계 | 누가 | 할 일 |
|:---|:---|:---|
| 1 | 프로젝트 | `reports/spec_issues.md` (없으면 `templates/issue-log.md` 로 만든다) 에 **유형 = 하네스** 로 적는다: 재현 방법 · 기대 · 실제 · 영향 |
| 2 | 상류 | `agent-harness` 저장소에서 고치고 자기 검사로 확인한 뒤 합친다 |
| 3 | 프로젝트 | 2절 절차로 새 판을 받는다 |
