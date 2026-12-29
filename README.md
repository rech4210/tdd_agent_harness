# tdd-agent-harness

코딩 에이전트가 스스로 "다 됐다"고 말하는 대신, 잠긴 테스트와 세션 밖 자동 검사(게이트), 역할별 세션 분리로 코드 품질을 판정하는 하네스입니다.

현재 버전: `core-v0.8` · 라이선스: [MIT](LICENSE) · [English](README.en.md) · [변경 기록](CHANGELOG.md)

[![로봇이 로프를 걸며 절벽을 오르는 영상 미리보기. 사람이 할 일을 정하고, 테스트를 잠그고, 검사와 검토를 거쳐 사람이 병합한다](assets/preview.webp)](assets/film.mp4)

▶ [66초 영상 보기](assets/film.mp4) (소리 있음) · [하네스 지도](HOW-IT-WORKS.md) · [바로 시작하기](#2-3분-시작)

## 어떻게 작동하나

![사람이 정하고, AI가 테스트를 쓰고, 사람이 승인하면 잠기고, AI가 만들고, 하네스가 검사하고, 새 세션이 검토하고, 사람이 병합하는 흐름](assets/flow.ko.svg)

노란 칸이 사람이 할 일입니다. 나머지는 AI와 하네스가 맡고, 만든 세션이 자기 코드를 검토하면 하네스가 막습니다.

### 실제로 막는 모습

승인해서 잠근 테스트에 AI가 `@pytest.mark.skip` 한 줄을 넣었다고 해 봅시다. 테스트만 돌리면 실패가 없습니다.

```text
$ python -m pytest -q
1 passed, 1 skipped in 0.02s
```

하네스는 같은 코드를 막고 이유를 알려 줍니다. 실제 출력에서 핵심만 옮겼습니다.

```text
$ python harness/cli.py check --only G0
G0 FAIL  보호 경로 · 우회 패턴 · 테스트 잠금

왜 실패했나:
  implementer 는 tests/unit/test_todo.py 를 바꿀 수 없다
  tests/unit/test_todo.py:6 테스트 건너뛰기: @pytest.mark.skip
  승인 후 바뀐 테스트 파일: tests/unit/test_todo.py
```

## 1. 어떤 문제를 막나

- **테스트를 고치거나 건너뛰어 통과시키는 문제**: 사람이 승인한 테스트와 명세를 잠급니다(`G0`). 허용된 경로 밖의 수정과 `skip`·커버리지 제외 같은 우회 코드를 막습니다.
- **테스트에만 맞춘 게으른 구현**: 분기·함수 커버리지(`G3`, 테스트가 실제로 실행한 코드 비율)와 돌연변이 검사(`G6`, 코드를 일부러 망가뜨려 테스트가 잡는지 보는 검사) 및 새 테스트 입장 검사로, 실행되지 않은 코드나 결함을 못 잡는 테스트를 걸러 냅니다.
- **자체 성공 보고와 같은 대화 안 자가 검토**: 에이전트의 "통과했다"는 말은 판정 근거로 쓰지 않습니다. 코드를 고친 세션 밖에서 자동 검사(게이트)를 다시 돌립니다. 또 구현자·테스트 작성자·검토자는 서로 **다른 세션**으로 분리하도록 강제합니다(`GA`). 서로 다른 모델 계열을 쓰는 것은 기본값에서 권장·경고로 남깁니다.

## 2. 3분 시작

필요한 것:

- **Git 2.28 이상**
- **Python 3.12 이상**: Windows에서 `python`이 3.12보다 낮은 버전이면 `python` 대신 `py -3.12`를 씁니다. macOS와 Linux에서는 `python3`를 씁니다.
- **WSL2와 Ubuntu (Windows 선택)**: Windows에서 돌연변이 검사(`G6`)까지 쓰려면 필요합니다. 없으면 아래처럼 `start` 명령 끝에 `--no-wsl`을 붙이고, `G6` 검사만 나중에 켜면 됩니다.

먼저 이 저장소를 받습니다.

```bash
git clone https://github.com/rech4210/tdd_agent_harness.git
cd tdd_agent_harness
```

다음으로 옆 폴더에 새 프로젝트를 만듭니다. `start` 명령은 프로젝트 생성, 첫 커밋, 도구 설치, 환경 점검을 한 번에 처리합니다.

```bash
python harness/cli.py start ../my-project --package my_project
```

WSL2가 없는 Windows라면 위 명령 대신 이것을 실행합니다.

```bash
python harness/cli.py start ../my-project --package my_project --no-wsl
```

만든 프로젝트 폴더로 이동해 지금 상태와 다음에 할 일을 확인합니다.

```bash
cd ../my-project
python harness/cli.py status
```

> [!IMPORTANT]
> **저장소 관계**
> - 방금 받은 `tdd_agent_harness`는 **도구 원본** 저장소입니다.
> - `start` 명령이 옆에 만든 `../my-project`가 **내 프로젝트(별도의 Git 저장소)**입니다. 첫 커밋까지 자동으로 끝납니다.
> - 내 코드는 `my-project`에만 씁니다.

이제 `my-project` 폴더에서 AI 코딩 도구를 열고 만들고 싶은 기능을 말로 설명하세요. 예: "할 일을 추가하는 기능을 만들고 싶어. 하네스 절차대로 진행해 줘." AI가 `AGENTS.md`를 읽고 절차를 따릅니다.

막히면 `python harness/cli.py check`를 실행하세요. 무엇이 왜 실패했는지 쉬운 말로 알려 줍니다.

### 내 GitHub에 올리기 (선택 사항)

내 GitHub에 올리고 싶으면 GitHub에 빈 저장소를 만든 뒤 `my-project` 폴더에서 실행합니다.

```bash
git remote add origin <내 저장소 주소>
git push -u origin main
```

<details>
<summary>한 단계씩 직접 하기</summary>

```bash
python harness/new_project.py ../my-project --package my_project --commit
cd ../my-project
python adapters/python/setup_env.py

# 다시 점검할 때는 설치된 .venv의 Python을 씁니다
# Windows PowerShell: .venv\Scripts\python.exe harness/doctor.py
#   (--no-wsl로 설치했다면 먼저: $env:HARNESS_DOCTOR_SKIP_WSL="1")
# macOS/Linux: .venv/bin/python harness/doctor.py
```

첫 기능의 명세와 테스트를 정한 뒤에는 역할을 배정합니다(`python harness/roles.py --ask`, 이름 목록은 `--list`). 이어서 테스트를 승인해 잠그고, `python harness/cli.py check --slice <슬라이스>`로 판정합니다. 여기서 **슬라이스**는 한 번에 만드는 작은 기능을 뜻합니다. 자세한 순서는 [클라우드 SDD 워크플로](docs/cloud-sdd-workflow.md)에 있습니다.

</details>

### 이미 쓰고 있다면

- `core-v0.6` 이전에 만든 프로젝트에는 `cli.py`가 없습니다. 처음 한 번은 `python harness/upgrade.py --remote upstream --ref core-v0.8 --dry-run`으로 바뀔 내용을 먼저 확인한 뒤, `--dry-run`을 빼고 실행해 적용합니다.
- 그 뒤로는 `python harness/cli.py upgrade`가 바뀔 내용을 먼저 보여 주고, `--apply`를 붙였을 때만 적용합니다.

자세한 내용은 [하네스 동기화 안내](docs/harness-sync.md)에 있습니다.

## 3. 하루의 흐름

에이전트가 명세 초안, 테스트, 구현, 검토를 맡습니다. **사람이 하는 일은 셋뿐**입니다.

1. **기준 정하기 (`H1` · `H2`)**: 제품 불변식(항상 지켜야 하는 규칙), 범위, 경계값처럼 기계가 스스로 정할 수 없는 기준을 정합니다.
2. **테스트 승인 (`H3`)**: 코드를 짜기 전에 테스트가 원하는 동작을 검사하는지 확인하고 잠급니다. 직접 승인이 기본이며, 미리 맡겨 둔 작업은 위임 승인(`--delegated`)으로 따로 기록합니다.
3. **병합**: 세션 밖 자동 검사(게이트) 통과와 독립 검토 결과를 확인한 뒤 병합·태그·push합니다. 필요하면 돌연변이 검사에서 살아남은 변이(`H9`) 판정도 함께 확인합니다.

구현 에이전트는 편집만 하고, 판정은 항상 구현 세션 밖에서 실행합니다. 한 번에 만드는 작은 기능(**슬라이스**)의 전체 진행 단계는 [클라우드 SDD 워크플로](docs/cloud-sdd-workflow.md)와 [슬라이스 생명주기](docs/slice-lifecycle.md)를 참고하세요.

## 4. 검사 목록

<details>
<summary><b>품질 게이트 전체 목록 펼치기/접기</b></summary>

게이트(자동 검사)는 `config/gates.toml` 설정 순서(빠른 검사 → 느린 검사)대로 실행됩니다.

| ID | 이름 | 검사 내용 |
|:---|:---|:---|
| **GA** | 역할 배정 제약 | 역할·에이전트 등록, 관리 구간 무결성, 지시서 `agent`/`family`/`job` 대조, **세션 분리(`session_pairs`) 차단**. 모델 계열 분리는 기본값에서 경고·기록(`advisory_pairs`) |
| **G0** | 보호 경로 · 우회 패턴 · 잠금 | 역할별 허용·금지 경로 위반, 테스트 잠금 해시 변경, 우회 패턴 차단 |
| **GS** | 일감 그래프 선언 | `config/slices.toml` 순환 의존, 잠기지 않은 계약 참조, 잠긴 계약 무단 변경, 다른 슬라이스 소유 파일 침범 차단 |
| **GT** | 요구 추적성 (SDD) | 명세·결정·테스트 간 양방향 ID 추적, 승격되지 않은 가정·명확화·`[NEEDS CLARIFICATION]` 차단, 경계 표·일괄 승인 무결성, 새 테스트 ID 입장 검사 |
| **GC** | 헌법 = 설정 | `.specify/memory/constitution.md`가 `config/*.toml`과 일치하는지 확인 |
| **G1** | 아키텍처 적합성 | 레이어 경계, 금지 import, 금지 호출, 소스 안 테스트 도구 import 차단 |
| **G2** | 기능 검증 | 단위·성질·유스케이스·Fake 계약 테스트 실행 (JUnit XML로 0개 실행·건너뜀 차단) |
| **G3** | 커버리지 | 레이어별 **분기 및 함수** 커버리지 기준 통과 확인 |
| **G4 / G5** | 인수 / 통합 테스트 | 실제 자원 통합·인수 테스트 (예시 제공, 기본 비활성화) |
| **G6** | 돌연변이 점수 | 결함 검출 점수 측정(`suspicious` 오류 포함), 등가 규칙(같은 동작으로 보는 예외) 제외, 새 테스트 입장 실증 |
| **G7** | 정적 품질 | 복잡도, 엄격한 타입 검사, 보안 패턴 정적 스캔 |

</details>

## 5. 한계와 하지 않는 약속

> [!NOTE]
> **현황판 토큰 한도 조회 기본값**
> `python harness/cli.py board` 는 기본으로 자격 증명 읽기나 외부 네트워크 호출을 하지 않으며, 이 PC에 있는 Codex · Claude · AGY 의 로컬 기록에서 토큰 수(및 세션 제목·질문)만 읽습니다. Claude/Gemini(AGY) 실시간 한도 조회는 `--live-quota` 또는 `HARNESS_BOARD_QUOTA_LIVE=1` 로 켤 수 있고(이미 켜진 현황판에는 적용되지 않으므로 끄고 다시 실행), `HARNESS_BOARD_QUOTA_DISABLE=1` 로 한도 조회 전체를 끌 수 있습니다. 자세한 내용은 [보안 안내](SECURITY.md)를 참고하세요.

> [!WARNING]
> **범용 보안 제품이 아닙니다**
> 주 대상은 테스트 수정·사례 맞추기·자기 보고 같은 악의 없는 지름길(비적대적 지름길)입니다. OS 수준 격리나 악의적 공격 방어는 보장하지 않습니다. 자세한 내용은 [보안 안내](SECURITY.md)와 [위협 모델](docs/threat-model.md)을 참고하세요.

- **기본 언어 어댑터는 Python 하나입니다**: Core(`harness/`)는 언어에 묶이지 않지만, 현재 기본 제공 어댑터는 Python(`pytest`, `coverage.py`, `mutmut`, `mypy`, `xenon`, `bandit`)뿐입니다.
- **G1 정적 분석 한계**: `inner` 레이어에서 상수·비상수 `getattr`은 차단하지만, `getattr` 자체의 간접 별칭이나 함수별 동명 별칭 재-import는 추적하지 못합니다.
- **로컬 훅은 보안 경계가 아닙니다**: `pre-push` 훅은 `--no-verify`로 우회할 수 있습니다. 실제 병합 강제는 원격 저장소의 보호 브랜치와 CI 필수 상태 체크 설정이 함께 있어야 합니다([병합 강제](docs/enforcement.md)).
- **자동 실행·자동 병합을 하지 않습니다**: 요구 결정, 테스트 승인, 최종 병합은 사람 책임으로 남겨 둡니다.

## 6. 문서 목록

- **시작·운영**: [변경 기록](CHANGELOG.md) · [보안 안내](SECURITY.md) · [기여 안내](CONTRIBUTING.md) · [라이선스](LICENSE)
- **워크플로**: [슬라이스 생명주기](docs/slice-lifecycle.md) · [클라우드 SDD 워크플로](docs/cloud-sdd-workflow.md) · [SDD 통합 지침](docs/sdd-integration.md) · [사람 판단 구간](docs/human-zones.md)
- **위임·검증**: [격리 위임](docs/isolated-delegation.md) · [테스트 의미 판정](docs/test-meaning.md) · [일감 그래프](docs/slice-graph.md)
- **구조**: [구조 한눈에 보기](docs/architecture.md)
- **강제·유지보수**: [병합 강제](docs/enforcement.md) · [위협 모델](docs/threat-model.md) · [하네스 동기화·업그레이드](docs/harness-sync.md)
