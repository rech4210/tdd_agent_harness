# tdd-agent-harness

코딩 에이전트의 자기 보고 대신 잠긴 테스트, 세션 밖 품질 게이트, 역할 세션 분리로 코드 품질을 판정하는 하네스입니다.

현재 버전: `core-v0.7` · 라이선스: [MIT](LICENSE) · [English](README.en.md) · [변경 기록](CHANGELOG.md)

## 1. 어떤 문제를 막나

- **테스트를 고치거나 건너뛰어 통과시키는 문제**: 사람이 승인한 테스트와 명세를 잠그고(G0), 허용 경로 밖 수정과 우회 패턴(`skip`, 커버리지 제외 등)을 차단합니다.
- **테스트에만 맞춘 게으른 구현**: 분기·함수 커버리지(G3)와 돌연변이 점수·새 테스트 입장 검사(G6)로 실행되지 않은 코드나 결함을 못 잡는 테스트를 걸러 냅니다.
- **자체 성공 보고와 같은 맥락 자가 검토**: 에이전트의 "통과했다"는 말은 판정 근거로 쓰지 않습니다. 구현 세션 밖에서 게이트를 다시 돌리고, 구현자·테스트 작성자·검토자 간 **세션 맥락 분리**(`GA`)를 강제합니다. 모델 계열 분리는 기본값에서 권장·경고로 남깁니다.

## 2. 3분 시작

필요한 것: Git 2.28 이상, Python 3.12 이상(macOS·Linux는 `python3`). Windows에서 "일부러 망가뜨려 보기" 검사(`G6`)까지 쓰려면 WSL2와 Ubuntu가 있어야 합니다. 없으면 `--no-wsl`을 붙이고, 그 검사만 나중에 켜면 됩니다.

```bash
# 1. 이 저장소에서: 프로젝트를 만들고, 첫 커밋을 하고, 도구를 설치하고, 환경을 점검합니다
python harness/cli.py start ../my-project --package my_project

# 2. 만든 프로젝트로 이동해서: 지금 상태와 다음에 할 일을 봅니다
cd ../my-project
python harness/cli.py status
```

이제 AI 코딩 도구를 이 폴더에서 열고 만들고 싶은 기능을 말로 설명하세요. 예: "할 일을 추가하는 기능을 만들고 싶어. 하네스 절차대로 진행해 줘." AI가 `AGENTS.md`를 읽고 절차를 따릅니다.

막히면 `python harness/cli.py check`가 무엇이 왜 실패했는지 쉬운 말로 알려 줍니다.

<details>
<summary>한 단계씩 직접 하기</summary>

```bash
python harness/new_project.py ../my-project --package my_project --commit
cd ../my-project
python adapters/python/setup_env.py

# 다시 점검할 때는 설치된 .venv 의 Python 을 씁니다
# Windows PowerShell: .venv\Scripts\python.exe harness/doctor.py
#   (--no-wsl 로 설치했다면 먼저: $env:HARNESS_DOCTOR_SKIP_WSL="1")
# macOS/Linux: .venv/bin/python harness/doctor.py
```

첫 기능의 명세와 테스트를 정한 뒤에는 역할을 배정하고(`python harness/roles.py --ask`, 이름 목록은 `--list`), 테스트를 승인해 잠근 다음 `python harness/cli.py check --slice <슬라이스>`로 판정합니다. 순서는 [클라우드 SDD 워크플로](docs/cloud-sdd-workflow.md)에 있습니다.

</details>

### 이미 쓰고 있다면

- `core-v0.6` 이전에 만든 프로젝트에는 `cli.py`가 없습니다. 처음 한 번은 `python harness/upgrade.py --remote upstream --ref core-v0.7 --dry-run`으로 바뀔 내용을 보고, `--dry-run`을 빼서 적용합니다.
- 그 뒤로는 `python harness/cli.py upgrade`가 바뀔 내용을 먼저 보여 주고, `--apply`를 붙였을 때만 적용합니다.

 자세한 내용은 [하네스 동기화 안내](docs/harness-sync.md)에 있습니다.

## 3. 하루의 흐름

에이전트가 명세 초안·테스트·구현·검토를 진행하지만, **사람이 하는 일은 셋뿐**입니다.

1. **정하기 (H1 · H2)**: 제품 불변식, 범위, 경계값처럼 기계가 유도할 수 없는 기준을 정합니다.
2. **테스트 승인 (H3)**: 구현 전 테스트가 원하는 동작을 검사하는지 확인하고 잠급니다. 직접 승인이 기본이며, 사전 위임한 작업은 위임 승인(`--delegated`)으로 따로 기록합니다.
3. **병합**: 세션 밖 게이트 통과와 독립 검토 결과(필요 시 생존 변이 H9 판정 포함)를 확인한 뒤 병합·태그·push합니다.

구현 에이전트는 편집만 수행하고, 판정은 항상 구현 세션 밖에서 실행합니다. 자세한 상태 기계는 [클라우드 SDD 워크플로](docs/cloud-sdd-workflow.md)와 [슬라이스 생명주기](docs/slice-lifecycle.md)를 참고하세요.

## 4. 검사 목록

<details>
<summary><b>품질 게이트 전체 목록 펼치기/접기</b></summary>

게이트는 `config/gates.toml` 설정 순서(빠른 검사 → 느린 검사)로 실행됩니다.

| ID | 이름 | 검사 내용 |
|:---|:---|:---|
| **GA** | 역할 배정 제약 | 역할·에이전트 등록, 관리 구간 무결성, 지시서 `agent`/`family`/`job` 대조, **세션 분리(`session_pairs`) 차단**. 모델 계열 분리는 기본값에서 경고·기록(`advisory_pairs`) |
| **G0** | 보호 경로 · 우회 패턴 · 잠금 | 역할별 허용/금지 경로 위반, 테스트 잠금 해시 변경, 우회 패턴 차단 |
| **GS** | 일감 그래프 선언 | `config/slices.toml` 순환 의존, 미잠금 계약 참조, 잠긴 계약 무단 변경, 타 슬라이스 소유 파일 침범 차단 |
| **GT** | 요구 추적성 (SDD) | 명세·결정·테스트 간 양방향 ID 추적, 가정·명확화·`[NEEDS CLARIFICATION]` 미승격 차단, 경계 표·일괄 승인 무결성, 새 테스트 ID 입장 검사 |
| **GC** | 헌법 = 설정 | `.specify/memory/constitution.md` 가 `config/*.toml` 과 일치하는지 확인 |
| **G1** | 아키텍처 적합성 | 레이어 경계, 금지 import, 금지 호출, 소스 내 테스트 도구 import 차단 |
| **G2** | 기능 검증 | 단위·성질·유스케이스·Fake 계약 테스트 실행 (JUnit XML 로 0개 실행·건너뜀 차단) |
| **G3** | 커버리지 | 레이어별 **분기 및 함수** 커버리지 임계값 확인 |
| **G4 / G5** | 인수 / 통합 테스트 | 실제 자원 통합·인수 테스트 (예시 제공, 기본 비활성화) |
| **G6** | 돌연변이 점수 | 결함 검출 점수 측정(`suspicious` 오류 포함), 등가 규칙 제외, 새 테스트 입장 실증 |
| **G7** | 정적 품질 | 복잡도, 엄격한 타입 검사, 보안 패턴 정적 스캔 |

</details>

## 5. 한계와 하지 않는 약속

- **범용 보안 제품이 아닙니다**: 주 대상은 테스트 수정·사례 맞추기·자기 보고 같은 비적대적 지름길입니다. OS 수준 격리나 악의적 공격 방어를 보장하지 않습니다. 자세한 내용은 [보안 안내](SECURITY.md)와 [위협 모델](docs/threat-model.md)을 참고하세요.
- **기본 언어 어댑터는 Python 하나입니다**: Core(`harness/`)는 언어 독립이지만 현재 기본 제공 어댑터는 Python(`pytest`, `coverage.py`, `mutmut`, `mypy`, `xenon`, `bandit`)뿐입니다.
- **G1 정적 분석 한계**: `inner` 레이어에서 상수·비상수 `getattr`은 차단하지만, `getattr` 자체의 간접 별칭이나 함수별 동명 별칭 재-import는 추적하지 못합니다.
- **로컬 훅은 보안 경계가 아닙니다**: `pre-push` 훅은 `--no-verify`로 우회할 수 있습니다. 실제 병합 강제는 원격 저장소의 보호 브랜치와 CI 필수 상태 체크 설정이 함께 있어야 합니다([병합 강제](docs/enforcement.md)).
- **자동 실행·자동 병합을 하지 않습니다**: 요구 결정, 테스트 승인, 최종 병합은 사람 책임으로 남겨 둡니다.

## 6. 문서 목록

- **시작·운영**: [변경 기록](CHANGELOG.md) · [보안 안내](SECURITY.md) · [기여 안내](CONTRIBUTING.md) · [라이선스](LICENSE)
- **워크플로**: [슬라이스 생명주기](docs/slice-lifecycle.md) · [클라우드 SDD 워크플로](docs/cloud-sdd-workflow.md) · [SDD 통합 지침](docs/sdd-integration.md) · [사람 판단 구간](docs/human-zones.md)
- **위임·검증**: [격리 위임](docs/isolated-delegation.md) · [테스트 의미 판정](docs/test-meaning.md) · [일감 그래프](docs/slice-graph.md)
- **구조**: [구조 한눈에 보기](docs/architecture.md)
- **강제·유지보수**: [병합 강제](docs/enforcement.md) · [위협 모델](docs/threat-model.md) · [하네스 동기화·업그레이드](docs/harness-sync.md)
