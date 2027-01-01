![TDD Agent Harness — 젬쨩이 둥근 안경테를 살짝 잡고 어깨 너머로 돌아봅니다](assets/gem-banner.webp)

<p align="center"><b>한국어</b> · <a href="README.en.md">English</a>　 /　 <a href="#2-설치-및-시작">빠른 시작</a> · <a href="#3-첫-기능-만들기">실습</a> · <a href="#4-작업-현황판">현황판</a> · <a href="HOW-IT-WORKS.md">작동 원리</a></p>

# AI가 만든 코드, 합쳐도 될까요?

**TDD Agent Harness**는 코딩 에이전트와 함께 만든 Python 코드를 Git 저장소에서 검증하는 도구입니다. 한 번에 기능 하나를 맡기면, 하네스가 다음에 할 일을 알려 주고 테스트와 코드 검사를 실행합니다. **어떤 검사를 통과했는지 보고 병합은 직접 결정합니다.**

`core-v0.9` · Python 3.12+ · Git 2.28+ · [MIT](LICENSE)

## 1. 기본 사용법

![젬쨩이 배송비 3,000원이 찍힌 영수증을 내밉니다. “5만 원부터 무료라며?”](assets/gem-shipping.ko.webp)

무료 배송 조건은 **5만 원 이상**인데 AI가 계산식에 `>`를 썼다고 해 볼게요. 49,999원과 50,001원 주문은 맞게 처리해도, **정확히 50,000원일 때 3,000원을 잘못 받습니다.** 아래는 세 주문을 실제로 테스트한 결과입니다. 위쪽 숫자는 주문액, 체크 옆 숫자는 배송비예요.

![주문액 49,999원, 50,000원, 50,001원의 배송비를 테스트했습니다. 초과 조건에서는 가운데 주문만 실패하고 이상 조건으로 바꾸면 세 건 모두 통과합니다.](assets/wide-test.ko.webp)

이 실수를 잡은 건 **5만 원짜리 주문을 넣은 테스트**입니다. 하네스는 그 테스트를 에이전트 대화 밖에서 실행하고 결과를 읽습니다. 기본 설정에서는 테스트가 실패하거나, 건너뛰거나, 한 건도 실행되지 않으면 작업을 완료로 표시할 수 없습니다.

### 누가 무엇을 하나요?

| 순서 | 하는 일 |
|---|---|
| **1 · 나** | 원하는 동작과 잘못되면 곤란한 상황을 짧게 적습니다. 이 작업 한 건을 **일감**(`slice`)이라고 부릅니다. |
| **2 · 코딩 에이전트** | 기능과 테스트를 만들고 Git에 커밋합니다. 코드를 먼저 작성해도 됩니다. |
| **3 · 새 검토 세션** | 검토가 필요할 때만 별도 사본에서 코드를 직접 실행합니다. 발견한 문제를 고치고 처리 내역을 남깁니다. |
| **4 · 하네스** | 프로젝트가 정한 필수 검사(**게이트**)를 실행합니다. 결과는 `reports/gate_report.json`에 남습니다. |
| **5 · 나** | 검사와 지적 사항을 확인한 뒤 일을 닫습니다. 종료 태그가 생기고, 병합 시점은 내가 정합니다. |

<details>
<summary>다섯 단계와 실패했을 때 돌아가는 경로 보기</summary>

![시작, 구현, 선택 검토, 필수 검사, 종료 순으로 진행합니다. 반려되면 수정 사항을 기록하고, 검사에 실패하면 코드를 고친 뒤 필수 검사를 다시 실행합니다.](assets/wide-flow.ko.webp)

</details>

## 2. 설치 및 시작

**새 Python 프로젝트**로 시작합니다. Git에 커밋할 이름과 이메일이 설정돼 있어야 합니다. 아래 `python`은 Python 3.12 이상입니다. 가상환경을 만들기 전까지 Windows에서는 `py -3.12`, macOS와 Linux에서는 `python3`로 바꿔도 됩니다.

### 도구를 받고 내 프로젝트 만들기

```bash
git clone https://github.com/rech4210/tdd_agent_harness.git
cd tdd_agent_harness
python harness/new_project.py ../my-project --package my_project --commit
cd ../my-project
```

![젬쨩이 양손에 폴더를 하나씩 들고 묻습니다. “어느 거 찾는데?”](assets/gem-folders.ko.webp)

이제 옆에 두 폴더가 있습니다. **`my-project`에서 작업하세요.** `tdd_agent_harness`는 새 프로젝트를 만들거나 현황판을 열 때 씁니다. `--commit`은 새 저장소에 첫 커밋을 만듭니다.

### 개발 환경 준비하기

먼저 설치 계획을 보고, 이어서 실제 설치를 실행합니다. Windows에서 WSL2를 쓰지 않으면 **두 명령 모두** 끝에 `--no-wsl`을 붙이세요.

```bash
python adapters/python/setup_env.py --dry-run
python adapters/python/setup_env.py
```

설치가 끝나면 자동으로 환경을 점검합니다. 다음부터는 `.venv`의 Python을 사용하세요.

<details>
<summary>Windows PowerShell과 macOS·Linux에서 환경 점검 다시 하기</summary>

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe harness/doctor.py
.\.venv\Scripts\Activate.ps1
```

**macOS · Linux**

```bash
.venv/bin/python harness/doctor.py
source .venv/bin/activate
```

가상환경을 활성화하지 않았다면 아래 예제의 `python` 자리에 해당 실행 파일 경로를 넣으세요.

</details>

> [!NOTE]
> **별도 AI 검토를 실행할 때**는 격리 실행(`--probe`)을 지원하는 Codex CLI가 필요합니다. `--agent claude`를 선택하면 Claude CLI도 필요합니다. 아래의 작은 배송비 예제는 검토를 생략할 수 있습니다.

## 3. 첫 기능 만들기

`my-project`에서 코딩 에이전트에게 아래 문장을 그대로 건네 보세요. 직접 따라 할 수 있는 예제도 아래에 있습니다.

```text
주문 금액이 5만 원 이상이면 배송비는 0원, 그보다 적으면 3천 원이야.
WO-01로 명세와 일감 설정을 먼저 커밋하고 하네스에서 시작해 줘.
49,999원, 50,000원, 50,001원을 각각 테스트해 줘.
구현을 커밋한 뒤 step.py 안내를 따르고, 검사 결과와 남은 문제를 보여 줘.
병합과 푸시는 내가 할게.
```

<details>
<summary><b>직접 해보기</b>　파일 4개로 배송비 오류 재현하고 고치기</summary>

**① 할 일을 등록합니다.** `specs/shipping/spec.md`를 만들어 위 첫 문장을 저장하고, `config/slices.toml` 끝에 다음을 추가합니다. `WO-01`은 이번 작업에 붙인 이름입니다.

```toml
[slice.WO-01]
title = "배송비 계산"
files = ["src/my_project/domain/shipping.py"]
risk = "medium"
depends = []
```

```bash
git add specs/shipping/spec.md config/slices.toml
git commit -m "Define shipping rules"
python harness/flow.py start --slice WO-01
```

**② 다음 두 파일을 만듭니다.** 첫 번째 코드는 앞에서 본 실수를 재현하기 위해 일부러 `>`를 사용합니다.

`src/my_project/domain/shipping.py`

```python
def shipping_fee(total: int) -> int:
    return 0 if total > 50_000 else 3_000
```

`tests/unit/test_shipping.py`

```python
from my_project.domain.shipping import shipping_fee

def test_below() -> None:
    assert shipping_fee(49_999) == 3_000

def test_at() -> None:
    assert shipping_fee(50_000) == 0

def test_above() -> None:
    assert shipping_fee(50_001) == 0
```

**③ 결과를 확인합니다.** `G2`는 단위 테스트 검사입니다. 첫 실행은 `test_at`에서 `3000 == 0`이 거짓이어서 실패합니다.

```bash
python harness/run_gates.py --role implementer --base HEAD --only G2
```

**④ `>`를 `>=`로 고칩니다.** 같은 검사를 다시 실행해 `G2 PASS`를 확인한 뒤 커밋합니다.

```bash
python harness/run_gates.py --role implementer --base HEAD --only G2
git add src/my_project/domain/shipping.py tests/unit/test_shipping.py
git commit -m "Implement shipping fee and test threshold"
```

</details>

### 어디까지 했는지 헷갈릴 때

```bash
python harness/resume.py
python harness/step.py --slice WO-01
```

`resume.py`는 진행 중인 일감을 찾고, `step.py`는 **지금 실행할 다음 명령**을 알려 줍니다. 위 예제에서는 기능과 테스트를 함께 커밋한 뒤 다음 안내가 나왔습니다.

```text
단계: fix
다음: 작은 일이라 검토 없이 전체 시험만 돌린다
  $ python harness/flow.py verify --slice WO-01
```

아래 명령 중 **안내받은 단계만** 실행하세요.

| 상황 | 명령 |
|---|---|
| 새 세션 검토가 필요할 때 | `python harness/flow.py review --slice WO-01 --agent codex` |
| 필수 검사를 돌릴 때 | `python harness/flow.py verify --slice WO-01` |
| 통과한 일감을 닫을 때 | `python harness/flow.py close --slice WO-01` |

![검사표를 읽는 젬쨩. “다 통과했어. 합칠지는 네가 정해.”](assets/gem-workflow.ko.webp)

예제의 마지막에 `wo01-closed` 태그가 생기면 완료입니다. 검토에서 수정 요청(`REVISE`)을 받았다면 병합 전 지적을 처리하고 기록한 뒤 검사로 넘어갑니다. 같은 검토를 반복할 필요는 없습니다.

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

기본 필수 검사는 G1, G2, G7입니다. G3는 참고용입니다. 프로젝트의 `config/gates.toml`에서 선택 검사와 적용 경로를 정합니다. 같은 코드와 테스트로 이미 통과했다면 검사를 재사용할 수 있습니다.

</details>

## 4. 작업 현황판

**여러 프로젝트를 오갈 때**는 별자리 지도의 중심 별 주변에서 진행 상황을 훑고, 일감 탭에서 멈춘 이유를 확인하세요. 아래 화면은 예시 프로젝트 `demo-shop`입니다.

![젬쨩이 손바닥 위의 별자리를 바라봅니다. “별자리 하나가 일감 하나야.”](assets/gem-map.ko.webp)

![별자리 지도: 중심 별을 둘러싼 6개 일감 별자리와 상태 범례](assets/board-map.png)

처음에 복제한 **`tdd_agent_harness` 폴더**에서 실행하면 이 PC의 작업 기록을 읽어 브라우저에 표시합니다.

```bash
python -c "import sys; sys.path.insert(0, 'board'); import board; board.serve('.', open_browser=True)"
```

<details>
<summary>일감별 검토 결과와 단계별 타임라인 보기</summary>

![젬쨩이 알림을 가리킵니다. “잠깐, 위에 승인 요청 떴어.”](assets/gem-items.ko.webp)

**일감** 탭에서 승인 요청과 해당 일감의 현재 단계를 함께 확인하세요.

![일감 탭: 승인 대기 알림, 작업 계획 사이드바, 진행 중·반려 일감 카드](assets/board-items.png)

![젬쨩이 안경을 고쳐 씁니다. “어디서 꼬였지? 좀 돌려 보자.”](assets/gem-timeline.ko.webp)

**별길** 탭에서 시간 슬라이더를 왼쪽으로 옮기면 일감이 어느 단계로 돌아갔는지 볼 수 있어요.

![별길: 단계별 컬럼과 타임라인 슬라이더, 되돌아간 길](assets/board-flow.png)

</details>

> [!NOTE]
> 기본은 로컬 기록만 읽기 전용 조회합니다. 실시간 Claude · AGY 한도 조회는 `HARNESS_BOARD_QUOTA_LIVE=1` 설정 후 현황판을 새로 시작(이미 실행 중이면 종료 후 재시작)할 때만 동작합니다. 자세한 내용은 [보안 안내](SECURITY.md)를 참고하세요.

## 필요할 때 찾아보기

<details>
<summary>에이전트 스킬 5개 · 설치, 새 프로젝트, 인계, 모델, 도움말</summary>

전역 스킬(`skills/global/*`)은 `~/.agents/skills/`에, 프로젝트 스킬(`templates/skills/*`)은 소비 저장소의 `.agents/skills/` 또는 `.claude/skills/`에 복사해 슬래시 명령으로 씁니다.

| 스킬 | 언제 쓰나 | 위치 |
|:---|:---|:---|
| `/harness-install` | PC 환경 점검 · 상류/소비 저장소 판별 · 업그레이드 안내 | [설명](skills/global/harness-install/SKILL.md) |
| `/harness-new-repo` | 새 소비 저장소 생성 · 기획서 연결 · 초기 점검 안내 | [설명](skills/global/harness-new-repo/SKILL.md) |
| `/handoff` | 세션·모델 전환 시 저장소 상태·대화 맥락 수집 및 인계 | [설명](templates/skills/handoff/SKILL.md) |
| `/harness-models` | 에이전트별 모델 · effort · fallback · 세션 방식 조회·변경 | [설명](templates/skills/harness-models/SKILL.md) |
| `/harness-info` | 현재 프로젝트의 게이트·설정·막힌 원인을 읽기 전용으로 설명 | [설명](templates/skills/harness-info/SKILL.md) |

</details>

<details>
<summary>이미 만든 프로젝트에 하네스 업데이트 적용하기</summary>

`my-project`에서 먼저 변경 예정 목록을 확인하고, 적용할 버전이 맞을 때 두 번째 명령을 실행하세요. `core-v0.9`는 버전 태그 예시입니다.

```bash
python harness/upgrade.py --remote upstream --ref core-v0.9 --dry-run
python harness/upgrade.py --remote upstream --ref core-v0.9
```

![내 프로젝트와 하네스 원본 폴더의 구성 및 업데이트 방향](assets/structure.ko.svg)

</details>

## 문서

[하네스 지도](HOW-IT-WORKS.md) · [변경 기록](CHANGELOG.md) · [보안 안내](SECURITY.md) · [기여 안내](CONTRIBUTING.md) · [구조](docs/architecture.md) · [동기화](docs/harness-sync.md) · [위협 모델](docs/threat-model.md)
