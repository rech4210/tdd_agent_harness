# 구조 한눈에 보기

이 문서는 하네스가 어떻게 움직이고 무엇으로 이루어졌는지 설명합니다. 쓰는 방법은 [README](../README.md), 단계별 규칙은 [슬라이스 생명주기](slice-lifecycle.md)에 있습니다.

## 기능 하나가 지나가는 길

```mermaid
flowchart LR
  A["1. 정하기<br/>사람"] --> B["2. 테스트 쓰기<br/>AI"]
  B --> C["3. 승인하고 잠그기<br/>사람"]
  C --> D["4. 만들기<br/>AI, 격리된 사본"]
  D --> E["5. 검사<br/>AI 밖에서"]
  E -- 실패 이유 --> D
  E --> F["6. 검토<br/>만들지 않은 세션"]
  F -- 고칠 것 --> D
  F --> G["7. 병합<br/>사람"]
```

사람은 1, 3, 7에서 멈춥니다. 만든 세션이 자기 결과를 검토하면 검사(GA)가 막습니다.

## 네 부분

```mermaid
flowchart TB
  U["cli.py<br/>start · status · check · upgrade"] --> C
  subgraph C["핵심 harness/ (언어를 모름)"]
    S["진행과 결정<br/>step · resume · approvals"]
    R["검사와 판정<br/>run_gates · check_protected_paths"]
    L["기록<br/>events · mark · kpi"]
  end
  R -- "명령을 실행하고 결과 파일을 읽음" --> P["언어 어댑터<br/>adapters/python/"]
  T["AI 도구 연결<br/>adapters/tools/"] --> C
  F["프로젝트 설정<br/>config/*.toml"] --> C
```

| 폴더 | 하는 일 | 업그레이드할 때 |
|:---|:---|:---|
| `harness/` | 판정, 진행 상태, 기록. 외부 라이브러리 없이 Python 표준 기능만 씁니다 | 새 판으로 바뀝니다 |
| `adapters/python/` | pytest, 커버리지, 변이 도구, 타입 검사 같은 실제 도구를 부릅니다 | 새 판으로 바뀝니다 |
| `adapters/tools/` | AI 도구에 일을 맡기고 검토를 받습니다 | 새 판으로 바뀝니다 |
| `templates/` | 문서와 설정의 양식 | 새 판으로 바뀝니다 |
| `config/`, `docs/PRODUCT.md`, `src/`, `tests/` | 내 프로젝트의 기준과 코드 | 건드리지 않습니다. 새 규칙이 있으면 알려 주고, `rules.py sync`로 직접 맞춥니다 |

핵심에 특정 언어나 도구의 이름이 들어가면 자기 점검(`check_core_agnostic.py`)이 실패합니다. 다른 언어를 지원하려면 어댑터를 새로 만듭니다.

## 무엇을 믿고 판정하나

- AI의 보고가 아니라 결과 파일과 git 이력으로 판정합니다.
- 승인한 테스트는 해시로 잠급니다. 바뀌면 G0이 실패합니다.
- 일어난 일은 `reports/events.jsonl`에 한 줄씩 쌓입니다. 다음 세션은 이 기록과 git 태그로 어디까지 했는지 찾습니다.
- 막으려는 것은 "악의 없는 지름길"입니다. 일부러 뚫으려는 사람을 막는 보안 장치는 아닙니다. 범위는 [위협 모델](threat-model.md)에 있습니다.

## 알고 있는 약점

- 큰 파일 몇 개에 코드가 몰려 있습니다.
- 변이 검사(G6)가 전체 시간의 대부분을 씁니다.
- 내장된 어댑터는 Python뿐입니다.
