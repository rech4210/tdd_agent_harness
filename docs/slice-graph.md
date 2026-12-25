# 일감 그래프 SOT (`config/slices.toml`)

## 1. SOT 의 뜻

`config/slices.toml` 은 프로젝트의 슬라이스 소유 파일 · 선행 의존 · 계약 잠금 · 병렬 가능 여부를 선언하는 **단일 진실 원천(SOT)** 이다.

- **사람 소유 (H10)**: 선언과 계약 잠금(`locked`)은 사람만 갱신한다. `harness/slice_graph.py` 는 작업 트리의 `config/slices.toml` 을 읽기만 하며 쓰지 않는다.
- **하위 호환**: 기존 키(`title` · `files` · `depends` · `override` · `skip` · `mutation_config` · `wo` · `hold`)의 의미는 그대로 유지되며, 새 키가 없거나 `config/slices.toml` (또는 `[slice]`)이 비어 있어도 통과한다.

## 2. 선언 키

| 위치 | 키 | 형식 | 의미 · 제약 |
|:---|:---|:---|:---|
| `[slice.<ID>]` | `files` | `["경로", ...]` | 이 슬라이스가 소유하는 소스 파일 (`/` 구분). 다른 슬라이스가 건드리면 침범(`invasion`)으로 막힌다 |
| `[slice.<ID>]` | `depends` | `["<ID>", ...]` | 선행 완료가 필요한 슬라이스 ID 목록. 정의되지 않은 ID 는 선언 오류(종료 2) |
| `[slice.<ID>]` | `why` | `{ "<ID>" = "사유" }` | 선행 의존 사유(다이어그램 간선 라벨에 표시). 키는 반드시 `depends` 안에 있어야 한다(밖이면 종료 2) |
| `[slice.<ID>]` | `uses` | `["<공급>.<이름>", ...]` | 이 슬라이스가 쓰는 계약 목록. 없는 계약 참조는 선언 오류(종료 2), 잠기지 않은 계약 사용은 막힘(`unlocked`, 종료 1) |
| `[slice.<ID>]` | `shared` | `["경로", ...]` | 공유 쓰기 경로. 선언한 슬라이스가 수정해도 침범은 아니나, 같은 경로를 선언한 슬라이스와는 직렬로 실행한다(소유는 아님) |
| `[slice.<ID>]` | `integration` | `true \| false` | 통합 슬라이스 여부. `true` 이면 다른 모든 슬라이스와 직렬이며 실행 묶음에 혼자 들어간다 |
| `[slice.<ID>.contract.<이름>]` | `files` | `["경로", ...]` | 계약 스텁 · 인터페이스 파일 목록. 비어 있으면 선언 오류(종료 2). 공급 슬라이스의 소유에 포함된다 |
| `[slice.<ID>.contract.<이름>]` | `version` | 정수 또는 문자열 | 계약 버전(예: `1`, `"1.0"`). 다이어그램 노드에 `v<version>` 으로 표시된다 |
| `[slice.<ID>.contract.<이름>]` | `locked` | `"<rev>"` | 계약을 잠근 커밋 해시(16 진 7 ~ 40 자리). `HEAD` · 브랜치 · 태그 · `~` `^` 는 움직이므로 선언 오류(종료 2). 없으면 미잠금, 풀 수 없으면 `lock_missing`, 잠금 커밋에 계약 파일이 없거나 잠근 뒤 작업 트리 · 스테이지에서 바뀌면 `contract_changed` |

## 3. 병렬 · 직렬 규칙

`python harness/slice_graph.py plan [--done ID,...] [--json]` 은 남은 슬라이스의 준비 상태와 실행 묶음(`batches`)을 결정적으로 계산한다.

| 조건 | 판정 | 근거 |
|:---|:---|:---|
| `depends` 모두 완료(`--done`) + `uses` 계약 모두 잠금 + 파일 안 겹침 + 둘 다 `integration` 아님 | **병렬** | 공급 슬라이스가 아직 완료되지 않았더라도 계약(`locked`)이 고정되고 대상 파일이 겹치지 않으면 동시에 구현할 수 있다 |
| `depends` 미완료 (`depends:<ID>`) | **직렬 (대기)** | 선행 슬라이스가 병합되어야 착수할 수 있다 |
| `uses` 계약 미잠금 (`unlocked:<공급>.<이름>`) | **직렬 (대기)** | 인터페이스가 고정되지 않아 소비 슬라이스를 병렬로 돌릴 수 없다 |
| 대상 파일 겹침 (`same_file:<경로>`) | **직렬** | 두 슬라이스의 `files ∪ shared ∪ 계약 files` 교집합이 비어 있지 않으면 같은 묶음에 넣지 않는다 |
| 통합 슬라이스 (`integration:<ID>`) | **직렬 (단독 묶음)** | 공통 명세 · 조립 · 최종 통합은 항상 혼자 실행한다 |

### 대기 중 진행 가능 · 직렬 대기 구분

- **대기 중 진행할 수 있는 일 (비동기)**: 외부 검토나 긴 판정을 기다리는 동안 `plan` 에서 `ready` 로 나온 다른 독립 슬라이스의 명세 · 테스트 준비, 파일이 겹치지 않는 별도 작업 트리 구현, 읽기 전용 조사는 병행할 수 있다. 병렬은 의무가 아니며, 분할 · 통합 비용이 더 큰 작은 작업은 순차로 둔다.
- **기다려야 하는 일 (직렬)**: 같은 기계의 `G6`(변이 검사) 동시 실행, `depends` 미완료 · `uses` 미잠금 · 대상 파일 겹침(`same_file`) · `integration = true`, 공용 상태(`docs/HANDOFF.md` `상태:` 줄 · `config/test_lock.json`) 동시 수정.

## 4. 스텁 · 계약 잠금 절차

1. 공통 명세와 계약 스텁 · 인터페이스 파일(`contract.<이름>.files`)을 작성하고 커밋한다.
2. 사람(H10)이 `config/slices.toml` 의 `[slice.<공급>.contract.<이름>]` 에 `version` 과 `locked = "<커밋 rev>"` 를 적고 커밋한다.
3. 계약이 잠긴 뒤에는 공급 슬라이스와 소비 슬라이스가 서로 다른 파일을 다루는 한 병렬로 진행할 수 있다.
4. 잠긴 계약 파일을 작업 트리에서 수정하면 `check` (게이트 `GS`)가 `contract_changed` 로 차단한다. 계약을 바꿔야 하면 사람이 새 스텁을 확정한 뒤 `version` 과 `locked` 를 함께 갱신한다.

## 5. 슬라이스 모델 작업 흐름 · 자체 검증

### 착수 전 (병렬 근거 · 경계 확인)

```bash
python harness/slice_graph.py plan --done <완료ID,...>
python harness/slice_graph.py diagram
```

- `plan`: `ready` · `waiting` · 쌍별 병렬 여부(`pairs`) · 권장 묶음(`batches`)을 확인한다.
- `diagram`: Mermaid `flowchart LR` 로 의존 · 선행 사유 · 계약 잠금 상태를 확인한다.

### 넘기기 전 (자체 검증)

```bash
python harness/slice_graph.py check --slice <ID> --base <기준>
python harness/slice_graph.py diagram --slice <ID> --base <기준>
```

- **종료 코드**: `0` 막힘 없음 · `1` 막힘(`cycle` · `unlocked` · `lock_missing` · `contract_changed` · `invasion`) · `2` 선언 자체 오류.
- **경고(막지 않음)**: 자기 `.py` 파일이 전이 의존(`depends ∪ uses` 공급자 폐포) 밖의 다른 슬라이스 파일을 `import` 하면 `import` 경고를 출력하고, `diagram --slice --base` 에 점선 간선(`-. 미선언 import .->`)으로 표시한다.
- **게이트 GS**: `harness/run_gates.py` 는 `G0` 다음 `GS` (`harness/slice_graph.py check --base {base} --slice {slice}`)를 자동으로 실행해 선언 이탈을 세션 밖에서 판정한다.
