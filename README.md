# tdd-agent-harness

먼저 만들고 · 격리 사본(`--probe`) 새 세션 검토(작은 안전 변경 생략 가능, 반려 시 합치기 전 지적을 처리하면 재검토 없이 종료 가능) · 세션 밖 필수 게이트 검사로 검증해 끝내는 품질 하네스입니다.

`core-v0.9` · [MIT](LICENSE) · [English](README.en.md) · [변경 기록](CHANGELOG.md) · [보안](SECURITY.md)

![core-v0.9 build_first 5단계 흐름: 시작, 구현 및 커밋, 새 세션 격리 검토(--probe), 세션 밖 필수 게이트 검사, 종료 및 병합](assets/flow.ko.svg)

---

## 1. 기본 사용법

| 단계 | 명령 | 하는 일 |
|:---|:---|:---|
| 1. 시작 | `python harness/flow.py start --slice <ID>` | `config/slices.toml` 항목 확인 후 시작 |
| 2. 구현 · 커밋 | (AI 에이전트) | 기능·테스트 작성 후 커밋 |
| 3. 격리 검토 | `python harness/flow.py review --slice <ID> --agent codex` | 새 세션 `--probe` 검토 *(작은 안전 변경 생략 가능; 반려 시 합치기 전 지적을 닫으면 재검토 없이 종료 가능)* |
| 4. 전체 검사 | `python harness/flow.py verify --slice <ID>` | 변경 경로에 해당하는 필수 게이트 실행 (`G1`, `G2`, `G4`, `G5`, `G7` 중 정의된 항목; 기본 `G1`, `G2`, `G7`, `G3` 참고 표시; 통과한 동일 코드·시험은 생략) |
| 5. 종료 | `python harness/flow.py close --slice <ID>` | 조건 확인 후 종료 태그 부착 (병합은 사람이 직접) |

> [!TIP]
> 다음 명령이 헷갈릴 때: `python harness/step.py --slice <ID>` 또는 `python harness/resume.py` *(설치 후에는 `.venv` Python 사용 권장)*

<details>
<summary><b>보조 명령 · 게이트 목록 펼치기/접기</b></summary>

```bash
python harness/run_gates.py --role implementer --base HEAD --only G1,G2,G7
python adapters/tools/harness_models.py show                # 모델·세션 설정 확인
python adapters/tools/harness_models.py slots               # 빈 설정 자리 미리보기
python adapters/tools/handoff.py make                       # 인계 글 생성
python adapters/tools/handoff.py check                      # 인계 상태 확인
```

| ID | 이름 | 역할 |
|:---|:---|:---|
| **G1** | 아키텍처 | 레이어 경계·금지 import 차단 |
| **G2** | 단위·계약 테스트 | JUnit XML 0건·건너뜀·실패 차단 |
| **G3** | 커버리지 | 분기·함수 집계 *(참고 표시)* |
| **G4** | 인수·화면 | 선택 활성화 (웹/UI) |
| **G5** | 통합 | 선택 활성화 (실제 DB·동시성) |
| **G7** | 정적 품질 | `xenon` · `mypy --strict` · `bandit` |

*(옛 `GA`, `G0`, `GS`, `GT`, `GC`, `G6` 항목이 남아 있으면 `run_gates.py`가 건너뛰고 안내합니다.)*

</details>

---

## 2. 설치 및 시작

필수: **Git 2.28+** · **Python 3.12+** (Windows `py -3.12`, macOS/Linux `python3`) · *(선택)* **WSL2** (없으면 `--no-wsl`) · **Codex CLI** (`flow.py review`는 항상 `--probe`를 쓰므로 Codex CLI 샌드박스 필요; `--agent claude` 사용 시 Codex CLI + Claude CLI 모두 필요)

```bash
# 1. 상류 도구 저장소 받기
git clone https://github.com/rech4210/tdd_agent_harness.git
cd tdd_agent_harness

# 2. 새 소비 저장소 생성 (첫 커밋 포함)
python harness/new_project.py ../my-project --package my_project --commit

# 3. 환경 준비 (WSL 미사용 시 --no-wsl)
cd ../my-project
python adapters/python/setup_env.py --dry-run
python adapters/python/setup_env.py

# 4. 가상환경(.venv)으로 환경 점검 (이후 하네스 명령도 .venv Python 사용)
.venv\Scripts\python.exe harness/doctor.py   # Windows
.venv/bin/python harness/doctor.py           # macOS / Linux
```

### 업그레이드

```bash
python harness/upgrade.py --remote upstream --ref core-v0.9 --dry-run
python harness/upgrade.py --remote upstream --ref core-v0.9
```

![내 프로젝트 폴더와 상류 하네스 저장소 구조: my-project와 tdd_agent_harness 간 upgrade.py 동기화 및 board/, skills/ 배치](assets/structure.ko.svg)

---

## 3. 유용한 스킬 (5종)

전역 스킬(`skills/global/*`)은 `~/.agents/skills/`에, 프로젝트 스킬(`templates/skills/*`)은 소비 저장소의 `.agents/skills/` 또는 `.claude/skills/`에 복사해 슬래시 명령으로 씁니다.

| 스킬 | 언제 쓰나 | 위치 |
|:---|:---|:---|
| `/harness-install` | PC 환경 점검 · 상류/소비 저장소 판별 · 업그레이드 안내 | [skills/global/harness-install/SKILL.md](skills/global/harness-install/SKILL.md) |
| `/harness-new-repo` | 새 소비 저장소 생성 · 기획서 연결 · 초기 점검 안내 | [skills/global/harness-new-repo/SKILL.md](skills/global/harness-new-repo/SKILL.md) |
| `/handoff` | 세션·모델 전환 시 저장소 상태·대화 맥락 수집 및 인계 | [templates/skills/handoff/SKILL.md](templates/skills/handoff/SKILL.md) |
| `/harness-models` | 에이전트별 모델 · effort · fallback · 세션 방식 조회·변경 | [templates/skills/harness-models/SKILL.md](templates/skills/harness-models/SKILL.md) |
| `/harness-info` | 현재 프로젝트의 게이트·설정·막힌 원인을 읽기 전용으로 설명 | [templates/skills/harness-info/SKILL.md](templates/skills/harness-info/SKILL.md) |

---

## 4. 작업 현황판

상류 저장소에서 실행하면 이 PC의 모든 프로젝트와 세션을 읽기 전용으로 봅니다. *(아래는 가상 데모 `demo-shop` 캡처)*

```bash
python -c "import sys; sys.path.insert(0, 'board'); import board; board.serve('.', open_browser=True)"
```

![일감 탭: 승인 대기 알림, 작업 계획 사이드바, 진행 중·반려 일감 카드](assets/board-items.png)
*일감 탭 — 승인 대기(`H3`), 검토 반려 사유, 실행 상태, 토큰 합계*

![별자리 지도: 중심 별을 둘러싼 6개 일감 별자리와 상태 범례](assets/board-map.png)
*별자리 지도 — 전체 일감 상태와 반복 바퀴*

![별길: 단계별 컬럼과 타임라인 슬라이더, 되돌아간 길](assets/board-flow.png)
*별길 — 단계 이동(`테스트 → 만들기 → 검사 → 검토 → 합치기`)과 타임라인 되감기*

> [!NOTE]
> 기본은 로컬 기록만 읽기 전용 조회합니다. 실시간 Claude · AGY 한도 조회는 `HARNESS_BOARD_QUOTA_LIVE=1` 설정 후 현황판을 새로 시작(이미 실행 중이면 종료 후 재시작)할 때만 동작합니다. 자세한 내용은 [보안 안내](SECURITY.md)를 참고하세요.

---

## 문서

[하네스 지도](HOW-IT-WORKS.md) · [변경 기록](CHANGELOG.md) · [보안 안내](SECURITY.md) · [기여 안내](CONTRIBUTING.md) · [구조](docs/architecture.md) · [동기화](docs/harness-sync.md) · [위협 모델](docs/threat-model.md)
