# 구조 한눈에 보기

이 문서는 하네스가 어떻게 움직이고 무엇으로 이루어졌는지 설명합니다. 쓰는 방법은 [README](../README.md), 화면 시험 규칙은 [화면 시험](screen-tests.md)에 있습니다.

## 일감 하나가 지나가는 길

```mermaid
flowchart LR
  A["1. 명세<br/>사람 · AI"] --> B["2. 시작 · 구현<br/>AI (핵심 시험 포함)"]
  B --> C["3. 빠른 검사 · 검토 1회<br/>만들지 않은 새 세션"]
  C --> D["4. 수정 · 전체 시험<br/>AI 밖의 자동 검사"]
  D --> E["5. 종료 · 합치기<br/>사람"]
```

구현 전에 시험을 잠그지 않고, 되돌리기 어려운 **합치기 앞**에서 한 번 돌려 보며 검토하고 전체 시험으로 확인합니다. 작고 안전한 일감은 검토 없이 전체 시험만으로 끝냅니다.

## 네 부분

```mermaid
flowchart TB
  U["flow.py · step.py<br/>start · review · verify · later · close"] --> C
  subgraph C["핵심 harness/ (언어를 모름)"]
    S["진행과 안내<br/>flow · step · resume"]
    R["검사와 판정<br/>run_gates · arch"]
    L["기록<br/>events · live_runs"]
  end
  R -- "명령을 실행하고 결과 파일을 읽음" --> P["언어 어댑터<br/>adapters/python/"]
  T["AI 도구 연결<br/>adapters/tools/"] --> C
  F["프로젝트 설정<br/>config/*.toml"] --> C
```

| 폴더 | 하는 일 | 업그레이드할 때 |
|:---|:---|:---|
| `harness/` | 흐름, 판정, 기록. 외부 라이브러리 없이 Python 표준 기능만 씁니다 | 새 판으로 바뀝니다 |
| `adapters/python/` | pytest, 병렬 분할(`split_tests.py`), 커버리지, 타입 검사 같은 실제 도구를 부릅니다 | 새 판으로 바뀝니다 |
| `adapters/tools/` | 새 세션 검토(`review_run.py`), 격리 위임(`delegate_feedback.py`), 인계(`handoff.py`)를 다룹니다 | 새 판으로 바뀝니다 |
| `templates/` | 문서와 설정의 양식 | 새 판으로 바뀝니다 |
| `config/`, `docs/PRODUCT.md`, `src/`, `tests/` | 내 프로젝트의 기준과 코드 | 건드리지 않습니다 |

핵심에 특정 언어나 도구의 이름이 들어가면 자기 점검(`check_core_agnostic.py`)이 실패합니다. 다른 언어를 지원하려면 어댑터를 새로 만듭니다.

## 무엇을 믿고 판정하나

- AI의 보고가 아니라 실제 실행 결과 파일과 git 이력으로 판정합니다.
- 시험이 사라지거나 단언이 줄고 건너뛰기가 늘면 `flow.py` 가 그대로 알리고 작은 일로 넘기지 않습니다.
- 일어난 일은 `reports/events.jsonl`에 한 줄씩 쌓입니다. 다음 세션은 이 기록과 git 태그로 어디까지 했는지 찾습니다.
- 막으려는 것은 "악의 없는 지름길"입니다. 일부러 뚫으려는 사람을 막는 보안 장치는 아닙니다. 범위는 [위협 모델](threat-model.md)에 있습니다.
