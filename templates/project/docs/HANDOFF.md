# HANDOFF — {{PROJECT}}

새로 쓸 때 앞 내용을 덧붙이지 않고 바꿔 쓴다. 끝난 일은 종료 기록, 결정은 `reports/decisions.md`, 진행 단계는 `step.py` 출력에 맡긴다.

상태: S0
> **진행 상태 문서 갱신 규칙**: `docs/HANDOFF.md` 의 `상태:` 는 **lead 만, 판정 구간 밖에서**(기준 태그 전 또는 판정 뒤) 갱신한다. 다른 역할은 자기 산출물 커밋까지만 하고 상태를 바꾸지 않는다 (역할 판정 구간 안의 lead 커밋은 그 역할의 G0 위반으로 집계되기 때문이다).

## 지금 상태 ({{DATE}})

| 항목 | 상태 |
|:---|:---|
| 하네스 | `python harness/new_project.py` 생성 (기준 `{{HARNESS_REF}}`), 원격 `upstream` = 하네스 |
| init | 패키지 `{{PACKAGE}}`, 골격 · 헌법(`.specify/memory/constitution.md`) 생성 |
| 역할 | `python harness/roles.py --list` 로 프리셋 확인 → 적용 여부 기록 |
| 커밋 | `--commit` 사용 시 첫 커밋 생성됨 (미사용 시 사람 확인 후 첫 커밋) |

## 하던 일 / 다음 일

0. (lead → 사람) 제품 명세 `docs/PRODUCT.md` (상태 P, `docs/cloud-sdd-workflow.md`): 요구를 묻고 슬라이스 순서 제안 · 승인.
1. (사람) 첫 커밋(`--commit` 미사용 시) · `origin` 원격 추가 및 push.
2. (사람) 환경 설치 · 점검: `python adapters/python/setup_env.py --dry-run` → `python adapters/python/setup_env.py` (`.venv` Python으로 `doctor.py`까지 자동 실행; Windows에서 WSL 없이 시작하려면 `--no-wsl`, macOS/Linux는 `python3`). 수동 재점검은 `.venv\Scripts\python.exe harness/doctor.py` (Windows, `--no-wsl` 사용 시 `HARNESS_DOCTOR_SKIP_WSL=1`) 또는 `.venv/bin/python harness/doctor.py` (macOS/Linux).
3. (사람) Spec Kit: `specify init --here --force --non-interactive --integration <연동> --ignore-agent-tools` → `specify preset add --dev templates/sdd/preset --priority 1`.
4. (사람) 역할 프리셋 적용: `python harness/roles.py --preset <이름>` → 첫 슬라이스 배정 `--slice <ID>` (`config/role-state.json` 활성화 저장소는 `--activate --approval-ref <참조>` 사용).
5. (lead) 안내 문서(`AGENTS.md` / `CLAUDE.md`) 흐름 1단계부터 진행.

## 재개 명령

```sh
python harness/step.py --slice <슬라이스>   # 현재 단계 · 다음 일 복원
python harness/resume.py                    # 다음 슬라이스 판정 · 재개
```
