---
name: harness-models
description: 하네스의 에이전트별 모델 · effort · 한도 초과 때 대체 모델(fallback) · 구현자/검토자 세션 방식(config/agents.toml)을 사용자와 함께 확인하고 바꾼다. "모델 바꿔줘", "검토 모델 설정", "한도 걸리면 다른 모델로", "세션 이어서/새로", "/harness-models", "switch model", "configure agent models", "set fallback model" 같은 요청에 쓴다.
---

# /harness-models — 모델 · 세션 설정

이 스킬은 묻고 안내만 한다. 읽기 · 검사 · 저장은 모두 하네스 명령 하나가 한다:
`python adapters/tools/harness_models.py` (저장소 루트에서 실행). 이 스킬이 `config/agents.toml` 을 직접 편집하지 않는다.
기본은 한국어로 답하되, 사용자가 영어로 요청하면 영어로 답한다 (Reply in English if the user writes in English).

## 1. 지금 설정 보여 주기

```
python adapters/tools/harness_models.py show
```

출력의 에이전트별 model · effort · fallback, 세션 방식, 검사 오류 · 경고, "한도에 걸리면 이렇게 됩니다" 절을
사용자에게 쉬운 말로 요약한다. 빈 model 은 "Claude 는 지금 세션 모델, 그 밖의 도구는 도구 기본 모델" 이라는 뜻이다.
"빠진 설정 자리" 가 있으면 먼저 `slots` 로 빈 자리를 만들지 묻는다(4절).

## 2. 무엇을 바꿀지 묻기

한 번에 하나씩 묻는다. 사용자가 이미 말한 것은 다시 묻지 않는다.

1. 어느 에이전트인가 (`show` 에 나온 이름 중에서. 새 에이전트 등록은 이 스킬 범위가 아니다 — 계열(family)이 필요해 역할 승인 절차를 탄다)
2. 모델: 쓸 수 있는 모델을 먼저 확인해 보여 준다
   ```
   python adapters/tools/harness_models.py models --agent <에이전트>
   ```
   Claude 는 목록 명령이 없어 **이 PC 에서 최근 실제로 답한 모델**을 보여 준다. 목록에 없는 새 모델을 사용자가 말하면 "없다"고 하지 말고
   한 번 불러 확인한다: `... models --agent claude --probe <전체 이름>` (소량의 사용량이 든다고 미리 말한다).
   같은 회사 모델도 부르는 도구마다 목록이 다르다. `agy` 목록에 없는 Claude 모델이 `claude` 로는 될 수 있으니 두 곳을 나눠 보여 준다.
   짧은 별칭 대신 전체 이름을 저장한다. 모델 이름은 사용자가 고른 것을 그대로 쓴다 — 이 스킬이 이름을 지어내거나 추천 목록을 외워 두지 않는다.
   모델은 에이전트마다 하나다. 구현과 검토에 같은 에이전트의 다른 모델을 쓰면, 저장하는 모델이 `--model` 을 생략한 검토에도 쓰인다고 알려 준다.
3. effort (비우면 도구 기본값)
4. 한도에 걸렸을 때 대체 순서 `에이전트:모델` (비우면 멈추고 알린다 — 자동으로 낮추지 않는다)
5. 세션: 구현자 / 검토자 각각 `auto` · `continue` · `new`. 검토자는 지금 도구에서 어느 값이든 매번 새 세션이라 고를 필요가 없다. 최종 PASS 검토는 설정과 상관없이 늘 새 세션이라고 알려 준다

## 3. 미리보기 → 확인 → 저장

먼저 `--apply` 없이 실행해 diff 와 "한도에 걸리면 이렇게 됩니다" 를 그대로 보여 준다:

```
python adapters/tools/harness_models.py set --agent <에이전트> --model <모델> [--effort <값>] \
    [--fallback <에이전트:모델> ...] [--clear-fallback] \
    [--session-implementer auto|continue|new] [--session-reviewer auto|continue|new]
```

사용자가 "저장" 을 분명히 말했을 때만 같은 명령에 `--apply` 를 붙여 다시 실행한다. 대답이 모호하면 저장하지 않는다.
저장 뒤에는 `show` 를 한 번 더 보여 주고, 커밋은 사용자가 확인한 뒤 한다고 알린다.

## 4. 빈 설정 자리 만들기

```
python adapters/tools/harness_models.py slots          # 미리보기
python adapters/tools/harness_models.py slots --apply  # 사용자가 동의했을 때만
```

빈 자리(`model = ""`, `effort = ""`, `fallback = []`, `[sessions]` 의 `"auto"`)만 만든다. 값은 사용자가 채운다.

## 지키는 것

- family(계열) · 에이전트 추가 · 삭제는 바꾸지 않는다. 명령도 거부한다. 이것은 역할 승인(H10) 대상이다
- model · effort · fallback · 세션은 바꿔도 역할 재승인이 필요 없다 (사용자가 이 스킬 · 명령으로 바꾸는 것이 H10 의 명시적 예외)
- 모델이 사라졌거나 도구가 다른 모델을 썼다고 알려 오면 알리기만 한다. 사용자에게 묻지 않고 다른 모델로 바꾸지 않는다
- 이 스킬은 하네스가 관리한다(`templates/skills/harness-models/`). 고치고 싶으면 복사본을 고쳐도 되며, 고친 파일은 업그레이드가 덮어쓰지 않는다
