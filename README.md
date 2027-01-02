![TDD Agent Harness — 젬쨩이 둥근 안경테를 살짝 잡고 어깨 너머로 돌아봅니다](assets/gem-banner.webp)

<p align="center"><b>한국어</b> · <a href="README.en.md">English</a>　 /　 <a href="#2-설치-및-시작">시작하기</a> · <a href="#3-첫-기능-만들기">말로 시키기</a> · <a href="#4-작업-현황판">현황판</a> · <a href="HOW-IT-WORKS.md">작동 원리</a></p>

# AI가 만든 코드, 합쳐도 될까요?

평소처럼 원하는 기능만 편하게 말하세요. 명령어나 테스트 케이스를 일일이 챙길 필요 없습니다. 사람의 개입은 최소화하면서, AI가 만든 코드가 커져도 테스트와 구조가 무너지지 않게 뒤에서 지켜 줍니다.

코드를 짠 AI의 말만 믿지 않습니다. **하네스가 대화 밖에서 테스트와 품질 검사를 직접 돌려 확인**하고, 위험하거나 규모가 큰 변경은 **다른 새 AI 세션이 격리된 사본에서 실행해 보며 허점을 한 번 더 잡습니다.** 다 통과했다는 표가 올라오면 합칠지만 정하세요.

`core-v1.0` · Python 3.12+ · Git 2.28+ · [MIT](LICENSE)

이름은 하네스지만 흔히 떠올리는 에이전트 실행기나 멀티에이전트 프레임워크와는 결이 다릅니다. 평소 쓰던 코딩 에이전트 옆에 붙어 결과물을 검사하는 **테스트·품질 검증기**입니다.

| 구분 | 대표적인 도구 | 맡는 역할 |
|:---|:---|:---|
| **코딩 에이전트** | Claude Code · Codex · Antigravity · Cursor | 요구사항을 받아 코드를 짜고 파일을 직접 고침 |
| **에이전트 프레임워크** | LangGraph · CrewAI · AutoGen | 여러 AI의 프롬프트·도구 호출·대화 흐름을 코드로 엮음 |
| **모델 벤치마크** | SWE-bench · Inspect AI · Promptfoo | 문제집으로 모델 자체의 성능을 채점함 |
| **`tdd_agent_harness`** | **이 프로젝트** | **쓰던 코딩 에이전트가 만든 코드를 대화 밖 테스트·구조 검사·새 세션 격리 검토로 검증함** |

- **맞는 사람**: 에이전트에게 말로 기능을 시키되, 합치기 전에 **실제로 돌려 본 근거와 아직 못 해 본 한계**를 결과 카드 한 장으로 받고 싶은 사람
- **사실상 필요한 것**: 격리 실행 검토(`--probe`)와 하루치 즉석 검토(`flow.py spot`)가 핵심이므로 **로컬 Codex CLI가 사실상 필요**합니다 *(없어도 `verify`의 자동 테스트·정적 검사는 변경 크기와 관계없이 돌며, 큰/위험 변경의 `close`만 검토 누락으로 막힘)*
- **아직 안 되는 것**: **`new_project.py`로 만든 새 프로젝트만 정식 지원**(기존 프로젝트 폴더 자동 편입·무설치 부착 미지원, 기본 생성은 Python 3.12+ 기준이며 타 언어는 생성 뒤 `generic` 어댑터 수동 설정) · 실제 운영 서버·유료 외부 API·화면 미감은 대신 보장하지 않음

## 1. 어떻게 지키나요?

![젬쨩이 배송비 3,000원이 찍힌 영수증을 내밉니다. “5만 원부터 무료라며?”](assets/gem-shipping.ko.webp)

*"5만 원부터 무료 배송이고 그 밑으로는 3천 원이야."*

대충 이렇게만 시켰는데 AI가 조건식을 `>`로 짰습니다. 49,999원과 50,001원은 멀쩡한데 **딱 50,000원일 때 배송비 3,000원이 더 붙습니다.**

![주문액 49,999원, 50,000원, 50,001원의 배송비를 테스트했습니다. 초과 조건에서는 가운데 주문만 실패하고 이상 조건으로 바꾸면 세 건 모두 통과합니다.](assets/wide-test.ko.webp)

사람이 "49,999원, 50,000원, 50,001원 다 넣어 봐"라고 지시하지 않아도 뒤에서 이렇게 돌아갑니다.

| 순서 | 뒤에서 일어나는 일 |
|---|---|
| **1 · 내 한마디** | 바라는 동작만 평소 말하듯 던집니다. |
| **2 · 코딩 에이전트** | 프로젝트 규칙(`AGENTS.md`)에 따라 핵심 동작과 실패 경계(50,000원 등)를 테스트로 짜고 커밋합니다. |
| **3 · 새 검토 세션** | 고위험이거나 작은 수정 범위를 넘어서는 변경이면 **아예 다른 새 세션**이 별도 사본에서 코드를 직접 돌려 보고 놓친 구멍을 짚습니다. *(작고 안전한 수정은 생략)* |
| **4 · 하네스 검사** | 에이전트 대화 밖에서 테스트와 코드 규칙을 직접 돌립니다. 실패하거나 건너뛰거나 실행된 테스트가 0건이면 완료 처리가 막힙니다. |
| **5 · 내 결정** | 통과 결과와 남은 쟁점만 보고 합칠 시점을 정합니다. *(기본은 현재 브랜치에 태그만 남기므로, 별도 병합 전 검토가 필요하면 작업 브랜치를 먼저 만듭니다.)* |

### 실제로 잡아낸 문제 3가지

1. **백그라운드 작업 누락 종료**: 대체 조회 경로의 날짜 형식 불일치로 실행 중 작업 4개를 놓치던 결함을 격리 실행 검토가 잡아냈습니다.
2. **꺼진 방어 기능이 켜짐으로 표시**: 봇 방어 기본값이 꺼져 있어도 관리자 화면에 켜짐으로 보이고 미차단 요청까지 차단 통계에 잡히던 문제를 `flow.py spot` 첫 묶음(4분)에서 찾아냈습니다.
3. **시험이 통과하던 빈틈 2곳**: 연속 클릭 콤보 점수가 클릭 수로 부풀고, 클릭 직후 새로고침 시 전송이 유실돼도 기존 시험이 모두 통과하던 구멍을 새 세션 검토가 잡아 보강했습니다.

### 작업이 끝나면 나오는 4칸 결과 카드

검토할 제품 파일이 있는 작업 종료(`flow.py close`)나 즉석 검토(`flow.py spot`)가 끝나면 **바뀐 것 · 직접 해 본 것(찾은 것) · 못 해 본 것 · 정할 것** 네 칸 요약이 터미널과 오프라인 단일 HTML(`reports/card.html`)로 함께 나옵니다. 노란 **`못 해 본 것`** 칸은 절대 비워 두지 않습니다. *(제외 대상 문서·설정만 바뀐 `spot`은 새 카드를 만들지 않고 종료합니다.)*

![결과 카드: 바뀐 것, 찾은 것, 못 해 본 것, 정할 것 네 칸 요약](assets/result-card.ko.png)

<details>
<summary>전체 흐름도와 실패했을 때 되돌아가는 경로 보기</summary>

![시작, 구현, 선택 검토, 필수 검사, 종료 순으로 진행합니다. 반려되면 수정 사항을 기록하고 검사에 실패하면 코드를 고친 뒤 필수 검사를 다시 실행합니다.](assets/wide-flow.ko.webp)

</details>

## 2. 설치 및 시작

이 저장소(`tdd_agent_harness`)를 받아 평소 쓰는 코딩 에이전트(Codex · Claude · Antigravity 등)로 열고 한 줄만 시키세요. *(전역 스킬 `/harness-new-repo`를 등록해 두면 어느 폴더에서나 바로 부를 수 있습니다.)*

```text
이 하네스로 옆 폴더 ../my-project에 새 Python 프로젝트(my_project) 만들어 주고 첫 커밋과 환경 준비까지 해 줘.
```

![젬쨩이 양손에 폴더를 하나씩 들고 묻습니다. “어느 거 찾는데?”](assets/gem-folders.ko.webp)

옆에 `my-project` 폴더가 새로 생기고 그 안에 에이전트 행동 규칙(`AGENTS.md` · `CLAUDE.md`)과 검사 도구가 함께 깔립니다. **실제 개발은 `my-project` 폴더를 열어서 하세요.** 원본 `tdd_agent_harness`는 다른 새 프로젝트를 만들거나 현황판을 열 때만 씁니다.

<details>
<summary>터미널에서 직접 명령어로 설치하기</summary>

Git 작성자 이름과 이메일이 설정돼 있어야 하며 Python 3.12 이상이 필요합니다(가상환경 전에는 Windows `py -3.12` · macOS/Linux `python3`).

```bash
git clone https://github.com/rech4210/tdd_agent_harness.git
cd tdd_agent_harness
python harness/new_project.py ../my-project --package my_project --commit
cd ../my-project
```

Windows에서 WSL2를 쓰지 않으면 아래 **두 명령 모두** 끝에 `--no-wsl`을 붙이세요.

```bash
python adapters/python/setup_env.py --dry-run
python adapters/python/setup_env.py
```

설치가 끝나면 환경 점검까지 자동으로 돕니다. 나중에 다시 점검할 때는 `.venv` 안의 Python으로 실행하세요.

**Windows PowerShell**

```powershell
.venv\Scripts\python.exe harness/doctor.py
.venv\Scripts\Activate.ps1
```

**macOS · Linux**

```bash
.venv/bin/python harness/doctor.py
source .venv/bin/activate
```

</details>

> [!IMPORTANT]
> **Codex CLI가 사실상 필요합니다**: 이 프로젝트의 핵심 가치인 새 세션 격리 검토(`--probe`)와 즉석 범위 검토(`flow.py spot`)는 로컬 **Codex CLI** 샌드박스 안에서 돌아갑니다(`--agent claude` 지정 시 검토자는 Claude 한 세션이 맡고 Codex CLI는 실행 격리에 쓰임). Codex CLI가 없어도 로컬 자동 검사(`flow.py verify`)는 변경 크기와 관계없이 실행되지만, 큰 변경·위험 변경은 검토 기록 없이 `flow.py close`를 통과하지 못합니다.
> 새로 만든 프로젝트에서 Python 외 다른 언어(JS/TS·Go·Rust·Java 등)를 쓸 때는 `config/gates.toml`(사람 승인 설정)에서 `adapter = "generic"`을 지정하고 시험 명령·JUnit XML 보고서 경로를 맞추며 Python 전용 `G1`·`G7`·JSON 커버리지 설정을 조정해야 합니다 *(정적 `G1` import 그래프 미지원)*.

## 3. 첫 기능 만들기

`my-project` 폴더를 코딩 에이전트로 열고 평소처럼 말만 건네세요.

```text
주문 5만 원부터 무료 배송이고 그 밑으로는 배송비 3천 원이야. 배송비 계산 기능 만들어 줘.
```

작업 번호나 실행 명령은 몰라도 됩니다. 폴더에 깔린 `AGENTS.md` 규칙을 보고 에이전트가 알아서 작업을 등록하고 코드와 테스트를 커밋한 뒤 필요한 검토와 필수 검사까지 마치고 돌아옵니다. 미리 위임해 둔 범위가 아니면 병합과 푸시 전에는 멈춰서 물어봅니다.

![검사표를 읽는 젬쨩. “다 통과했어. 합칠지는 네가 정해.”](assets/gem-workflow.ko.webp)

검토 세션이 수정 요청을 내더라도 에이전트가 합치기 전 지적만 고쳐 기록하고 바로 필수 검사로 넘어가므로 같은 검토를 되풀이하지 않습니다.

**일감 등록 없이 오늘 한 거만 바로 검토하고 싶다면** 평소 말하듯 한 줄만 시키세요.

```text
오늘 한 거 검토해 줘.
```

`flow.py spot`이 하네스·문서·잠금 파일을 빼고 인증·업로드·저장·삭제·공개 범위·외부 전송에 닿은 위험 파일부터 기본 최대 3묶음(옵션으로 확대·해제 가능)만 골라 돌려 봅니다. 남은 항목은 터미널에 `"아직 안 봄"` 목록(파일명 최대 20개)으로, 결과 카드 **`못 해 본 것`** 칸에는 파일·줄·묶음 수로 남깁니다.

### 쓰다 보면 찾게 되는 스킬 6가지

새 프로젝트(`new_project.py`)를 만들면 프로젝트 스킬(`templates/skills/*`)이 `.agents/skills/`와 `.claude/skills/`에 자동으로 설치됩니다. 전역 스킬(`skills/global/*`)만 `~/.agents/skills/`에 한 번 등록해 두면 어느 폴더에서나 부를 수 있습니다.

| 스킬 | 이럴 때 부릅니다 | 안내 |
|:---|:---|:---|
| `/harness-new-repo` | 새 프로젝트 폴더를 만들고 기획서 연결·초기 세팅까지 한 번에 맡길 때 | [SKILL.md](skills/global/harness-new-repo/SKILL.md) |
| `/harness-install` | 이 PC에 필요한 도구가 다 깔렸는지 확인하거나 하네스를 업데이트할 때 | [SKILL.md](skills/global/harness-install/SKILL.md) |
| `/handoff` | 다른 모델이나 새 세션으로 갈아타면서 지금까지 한 일과 막힌 맥락을 넘길 때 | [SKILL.md](templates/skills/handoff/SKILL.md) |
| `/harness-models` | 역할별 에이전트 모델·강도(effort)·대체 모델을 확인하거나 바꿀 때 | [SKILL.md](templates/skills/harness-models/SKILL.md) |
| `/harness-info` | 아무것도 바꾸지 않고 지금 검사 규칙이나 막힌 이유만 물어볼 때 | [SKILL.md](templates/skills/harness-info/SKILL.md) |
| `/harness-refactor` | **명시 호출 전용** — 구조 진단과 `G1`·`G7` 리팩토링을 직접 요청할 때 *(일상 대화에서는 자동 실행되지 않음)* | [SKILL.md](templates/skills/harness-refactor/SKILL.md) |

<details>
<summary><b>/harness-refactor 실전 적용 사례</b>　Python·JS 프로젝트 2곳 Before / After</summary>

실제 운영 중인 Python·JS 프로젝트 2곳에 `/harness-refactor`를 적용한 실측 결과입니다(기존 단위 시험 통과 유지, 테스트 완화·억제 주석 0건).

| 프로젝트 규모 · 목적 | 핵심 지표 | 적용 전 | 적용 후 | 변화 |
|:---|:---|---:|---:|:---|
| **66모듈 앱** *(게이트 회복)* | `G7 xenon` Rank B 모듈 / 대상 B함수 | 2개 / 23개 | **0개 / 0개** | **게이트 회복 · 최대 CC 10→5 (-50%)** |
| **66모듈 앱** *(게이트 회복)* | `G2` 단위 테스트 / 아키텍처 경계 | 1,026개 / 미닫힘 | **1,026개 / `closed_layers` + 4계층** | **회귀 0건 · 경계 강화** |
| **95모듈 앱** *(예방적 정리)* | `CC = 10` 함수 / 대형 파일 4개 합산 | 16개 / 2,895줄 | **0개 / 1,482줄** | **상한선 -100% · 길이 -48.8%** |
| **95모듈 앱** *(예방적 정리)* | `G2` 단위 테스트 / `never_import` 규칙 | 1,308개 / 3개 | **1,314개 / 27개** | **+6 JS 테스트 · +24 순수 강화** |

</details>

<details>
<summary><b>내부 동작이 궁금하다면</b>　수동 4파일 예제 · 에이전트가 뒤에서 치는 명령 · 게이트 목록</summary>

**① 할 일을 등록합니다.** 기본은 현재 브랜치(`main`)에 태그만 남기므로 별도 병합 전 검토가 필요하면 먼저 작업 브랜치를 만드세요. `specs/shipping/spec.md`에 배송비 규칙을 저장한 뒤 `config/slices.toml` 끝에 작업 한 건(**일감**, `slice`)을 추가합니다.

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

**② 두 파일을 만듭니다.** 첫 코드는 실수를 재현하려고 일부러 `>`를 씁니다.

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

**③ 검사 → 수정 → 커밋합니다.** 첫 실행은 `test_at`에서 실패합니다. `>`를 `>=`로 고치면 `G2 PASS`가 나오고 이후 아래 ④의 `verify`와 `close`를 실행하면 `reports/gate_report.json` 기록과 `wo01-closed` 태그가 남습니다.

```bash
python harness/run_gates.py --role implementer --base HEAD --only G2
git add src/my_project/domain/shipping.py tests/unit/test_shipping.py
git commit -m "Implement shipping fee and test threshold"
```

**④ 뒤에서 AI가 실행하는 진행 명령**

| 상황 | 명령 |
|---|---|
| 진행 중인 일감 · 다음 명령 확인 | `python harness/resume.py` · `python harness/step.py --slice WO-01` |
| 새 세션 검토가 필요할 때 | `python harness/flow.py review --slice WO-01 --agent codex` |
| 일감 없이 커밋 범위 즉석 검토 | `python harness/flow.py spot --since <기준>` |
| 필수 검사를 돌릴 때 | `python harness/flow.py verify --slice WO-01` |
| 통과한 일감을 닫을 때 | `python harness/flow.py close --slice WO-01` |
| 모델·인계 보조 명령 | `python adapters/tools/harness_models.py show` · `python adapters/tools/handoff.py make` |

| ID | 이름 | 역할 |
|:---|:---|:---|
| **G1** | 아키텍처 | 레이어 경계·금지 import 차단 |
| **G2** | 단위·계약 테스트 | JUnit XML 0건·건너뜀·실패 차단 |
| **G3** | 커버리지 | 분기·함수 집계 *(참고 표시)* |
| **G4** | 인수·화면 | 선택 활성화 (웹/UI) |
| **G5** | 통합 | 선택 활성화 (실제 DB·동시성) |
| **G7** | 정적 품질 | `xenon` · `mypy --strict` · `bandit` |

*(옛 `GA` · `G0` · `GS` · `GT` · `GC` · `G6` 항목이 남아 있으면 `run_gates.py`가 건너뛰고 안내합니다.)*

기본 필수 검사는 `G1` · `G2` · `G7`입니다(`G3` 참고용). `config/gates.toml`에서 선택 검사와 적용 경로를 정합니다.

</details>

## 4. 작업 현황판

여러 프로젝트에 에이전트를 동시에 돌릴 때 **어디가 순항 중이고 어디서 내 답을 기다리는지** 한 화면에 모아 보여 줍니다. 아래는 예시 프로젝트 `demo-shop`입니다.

![젬쨩이 손바닥 위의 별자리를 바라봅니다. “별자리 하나가 일감 하나야.”](assets/gem-map.ko.webp)

![별자리 지도: 중심 별을 둘러싼 6개 일감 별자리와 상태 범례](assets/board-map.png)

`tdd_agent_harness` 폴더에서 에이전트에게 *"현황판 열어 줘"* 라고 말하거나 아래 명령으로 띄웁니다.

```bash
python board/board.py
```

<details>
<summary>승인 알림과 되돌아간 타임라인 화면 보기</summary>

![젬쨩이 알림을 가리킵니다. “잠깐, 위에 승인 요청 떴어.”](assets/gem-items.ko.webp)

**일감** 탭에서는 내 결정을 기다리는 질문과 각 작업이 멈춘 단계를 바로 확인합니다.

![일감 탭: 승인 대기 알림, 작업 계획 사이드바, 진행 중·반려 일감 카드](assets/board-items.png)

![젬쨩이 안경을 고쳐 씁니다. “어디서 꼬였지? 좀 돌려 보자.”](assets/gem-timeline.ko.webp)

**별길** 탭에서 시간 막대를 왼쪽으로 감아 보면 어느 단계에서 되돌아왔는지 한눈에 보입니다.

![별길: 단계별 컬럼과 타임라인 슬라이더, 되돌아간 길](assets/board-flow.png)

</details>

> [!NOTE]
> **기본 안전 동작 · 영어 전환**: 현황판은 기본으로 로컬 기록만 읽기 전용 조회합니다. 실시간 Claude · AGY 한도 조회는 `HARNESS_BOARD_QUOTA_LIVE=1` 설정 후 현황판을 새로 시작(이미 실행 중이면 종료 후 재시작)할 때만 켜집니다([보안 안내](SECURITY.md)).
> 기본 화면은 한국어이며 오른쪽 위 `EN` 버튼(또는 `?lang=en`)으로 영어로 바꿀 수 있습니다. 핵심 진행 CLI 4종(`flow.py` · `step.py` · `resume.py` · `doctor.py`)도 `HARNESS_LANG=en` 또는 `--lang en`을 지원합니다.

## 필요할 때 찾아보기

<details>
<summary>이미 만든 프로젝트에 하네스 업데이트 적용하기</summary>

`my-project`에서 에이전트에게 *"상류 최신 main 기준으로 하네스 업그레이드 미리보기 해 줘"* 라고 시켜 변경 목록을 확인한 뒤, 승인하고 적용하세요.

```bash
# 1) 미리보기만 (파일 변경 없음)
python harness/upgrade.py --remote upstream --ref main --dry-run

# 2) 미리보기 확인 후 실제 적용
python harness/upgrade.py --remote upstream --ref main

# 3) main 업그레이드 이후부터 지원되는 읽기 전용 버전 확인
python harness/upgrade.py --remote upstream --check
```

*(특정 릴리즈 태그로 고정하려면 `main` 대신 `core-v1.0`을 넣습니다. `--check`는 `core-v1.0` 태그 이후 추가된 기능입니다.)*

새 릴리즈 알림이 필요하면 GitHub 저장소 오른쪽 위 **Watch → Custom → Releases**를 켜 두면 됩니다.

![내 프로젝트와 하네스 원본 폴더의 구성 및 업데이트 방향](assets/structure.ko.svg)

</details>

## 문서

[하네스 지도](HOW-IT-WORKS.md) · [변경 기록](CHANGELOG.md) · [보안 안내](SECURITY.md) · [기여 안내](CONTRIBUTING.md) · [구조](docs/architecture.md) · [동기화](docs/harness-sync.md) · [위협 모델](docs/threat-model.md)

이 공개 저장소는 내부 개발 저장소에서 62개 자체 검증 스위트(`python tests/selftest_runner.py`)를 통과한 스냅샷을 정제해 올리는 릴리즈 미러입니다.
