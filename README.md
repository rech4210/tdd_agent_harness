# tdd-agent-harness

코딩 에이전트가 스스로 "다 됐다"고 보고하는 대신, **먼저 만들고 · 격리 사본(`--probe`) 독립 검토(작은 안전 변경은 생략 가능, 반려 시 합치기 전 지적을 처리하면 재검토 없이 종료 가능)와 세션 밖 자동 검사(설정된 필수 게이트)를 거쳐 끝나는** 품질 하네스입니다.

현재 버전: `core-v0.9` · 라이선스: [MIT](LICENSE) · [English](README.en.md) · [변경 기록](CHANGELOG.md)

[![로봇이 로프를 걸며 절벽을 오르는 영상 미리보기. 사람이 할 일을 정하고, 테스트를 잠그고, 검사와 검토를 거쳐 사람이 병합한다](assets/preview.webp)](assets/film.mp4)

▶ [66초 영상 보기](assets/film.mp4) (소리 있음) · [하네스 지도](HOW-IT-WORKS.md) · [3분 시작](#2-3분-시작) · [현황판 미리보기](#3-작업-현황판-미리보기)

---

## 어떻게 작동하나

![사람이 정하고, AI가 테스트를 쓰고, 사람이 승인하면 잠기고, AI가 만들고, 하네스가 검사하고, 새 세션이 검토하고, 사람이 병합하는 흐름](assets/flow.ko.svg)

`core-v0.9`의 기본 흐름은 **`build_first` (`harness/flow.py`)**입니다. 되돌리기 어려운 일은 코드를 쓰는 순간이 아니라 **합쳐서 실제로 쓰는 순간**이므로, 구현 전 마찰은 줄이고 **독립 검토 · 자동 검사 · 사람 확인**으로 종료를 지킵니다.

| 단계 | 실행 명령 | 하는 일 |
|:---|:---|:---|
| 1. 시작 | `python harness/flow.py start --slice <ID>` | 명세와 `config/slices.toml` 항목을 확인하고 바로 작업 시작 |
| 2. 구현 · 커밋 | (AI 에이전트) | 작은 기능(슬라이스) 단위로 구현·시험 작성 후 커밋 |
| 3. 독립 검토 | `python harness/flow.py review --slice <ID> --agent codex` | 만들지 않은 **새 세션**이 버릴 사본(`--probe`)에서 직접 돌려 보며 검토 *(작고 안전한 변경은 생략 가능)* |
| 4. 전체 검사 | `python harness/flow.py verify --slice <ID>` | 세션 밖에서 `config/gates.toml`에 정의된 필수 게이트(`G1`, `G2`, `G4`, `G5`, `G7` 중 설정된 항목; 기본은 `G1`, `G2`, `G7`) 재실행 (`G3` 커버리지는 참고 표시) |
| 5. 종료 | `python harness/flow.py close --slice <ID>` | 조건 충족 여부를 확인하고 종료 태그 부착 |

> [!TIP]
> **지금 다음 단계가 헷갈릴 때**
> `python harness/step.py --slice <ID>` 또는 `python harness/resume.py`를 실행하면 현재 상태와 바로 다음 명령을 알려 줍니다.

---

## 1. 어떤 문제를 막나

- **검증 없는 자기 성공 보고**: 에이전트의 "통과했다"는 말은 근거로 쓰지 않습니다. 코드를 고친 세션 밖에서 `harness/run_gates.py`가 게이트를 다시 실행하고 JUnit XML · 정적 분석 결과로 판정합니다.
- **같은 대화 안 자가 검토**: `adapters/tools/review_run.py`가 항상 **새 세션**으로 읽기 전용/격리 사본(`--probe`) 검토를 띄우고, 실제 세션 ID와 `.status.json` 증거를 남깁니다.
- **조용히 약해지는 시험과 지름길**: `flow.py`가 삭제된 시험, 줄어든 단언, `skip`·`noqa`·`type: ignore` 같은 우회 패턴을 감지해 경고하고 작은 변경의 검토 생략을 막습니다.
- **가벼운 소비 저장소**: `core-v0.9`에서 자기 검사(`tests/`)와 현황판(`board/`)을 분리해 소비 저장소에 복사되는 하네스 엔진 소유 파일(`harness/`, `adapters/`, `templates/`)을 **165개 → 92개**(-64.6% 용량)로 줄였습니다.

---

## 2. 3분 시작

필수 환경:

- **Git 2.28 이상**
- **Python 3.12 이상**: Windows에서 `python`이 3.12 미만이면 `py -3.12`를, macOS/Linux에서는 `python3`를 씁니다.
- **WSL2 + Ubuntu (Windows 선택)**: 변이 검사 등 WSL 환경이 필요할 때만 씁니다. 없으면 `--no-wsl`을 붙입니다.
- **에이전트 CLI (선택)**: `flow.py review`는 항상 `--probe` 격리 사본을 쓰므로 **Codex CLI 샌드박스가 필요**합니다(`--agent claude`를 쓸 때도 Codex CLI + Claude CLI가 모두 필요).

### 새 프로젝트 만들기

```bash
# 1. 도구 원본(상류 저장소) 받기
git clone https://github.com/rech4210/tdd_agent_harness.git
cd tdd_agent_harness

# 2. 옆 폴더에 새 소비 저장소 생성 (첫 커밋 포함)
python harness/new_project.py ../my-project --package my_project --commit

# 3. 환경 준비 및 점검 (WSL 미사용 시 --no-wsl 추가)
cd ../my-project
python adapters/python/setup_env.py --dry-run
python adapters/python/setup_env.py
```

> [!IMPORTANT]
> **두 저장소의 역할 구분**
> - `tdd_agent_harness`는 **도구 원본(상류)**입니다. 내 프로젝트 코드를 여기 쓰지 않습니다.
> - `../my-project`가 `new_project.py`로 만든 **내 프로젝트(별도 Git 저장소)**입니다.
> - `config/*.toml`, `src/`, `tests/`, `docs/PRODUCT.md`는 프로젝트 소유로 업그레이드 시 덮어쓰지 않습니다.

### 이미 쓰고 있다면 (업그레이드)

```bash
# 바뀔·삭제될 파일을 먼저 확인 (--dry-run 도 git fetch 는 수행, 작업 트리 변경·커밋 없음)
python harness/upgrade.py --remote upstream --ref core-v0.9 --dry-run

# 확인 후 적용 (커밋은 직접 확인 뒤 수행)
python harness/upgrade.py --remote upstream --ref core-v0.9
```

`core-v0.8` 이하에서 올리면 분리된 상류 전용 파일(`harness/selftest/*`, `harness/board*`)이 자동 정리됩니다. 자세한 규칙은 [하네스 동기화 안내](docs/harness-sync.md)를 참고하세요.

<details>
<summary><b>자주 쓰는 보조 명령 펼치기/접기</b></summary>

```bash
# 환경 상태만 빠르게 점검 (Windows 설치 후에는 .venv\Scripts\python.exe 사용)
python harness/doctor.py

# 세션 밖에서 원하는 게이트만 직접 실행
python harness/run_gates.py --role implementer --base HEAD --only G1,G2,G7

# 에이전트별 모델 · effort · fallback · 세션 설정 조회 (미리보기 우선)
python adapters/tools/harness_models.py show
python adapters/tools/harness_models.py slots

# 세션·모델 전환 시 작업 맥락 인계 파일 생성/확인
python adapters/tools/handoff.py make
python adapters/tools/handoff.py check

# 내 GitHub 원격 연결 및 푸시 (선택)
git remote add origin <내 저장소 주소>
git push -u origin main
```

</details>

---

## 3. 작업 현황판 미리보기

상류 저장소에서 현황판을 띄우면 **이 PC의 모든 프로젝트와 세션**을 읽기 전용으로 한눈에 볼 수 있습니다. *(아래 캡처는 가상 데모 프로젝트 `demo-shop`으로 촬영했습니다.)*

```bash
python -c "import sys; sys.path.insert(0, 'board'); import board; board.serve('.', open_browser=True)"
```

*(Windows에서는 `python` 대신 `py -3.12`를 쓸 수 있습니다.)*

### 일감 탭 — 지금 확인이 필요한 일과 진행 상태

승인 대기(`H3`), 검토 반려 사유, 실행 중인 작업, 토큰 합계를 한 화면에서 확인합니다.

![작업 현황판 일감 탭 미리보기: 승인 대기 알림, 작업 계획 사이드바, 진행 중·반려 일감 카드](assets/board-items.png)

### 별자리 지도 — 전체 일감의 흐름과 반복 바퀴

완료 · 진행 중 · 대기 · 중단 상태를 별자리로 묶어 보고, 이름을 눌러 특정 일감 구역만 밝힐 수 있습니다.

![작업 현황판 별자리 지도 미리보기: 중심 별을 둘러싼 6개 일감 별자리와 상태 범례](assets/board-map.png)

### 별길 — 단계별 진행과 되돌아간 길

`테스트 → 만들기 → 검사 → 검토 → 합치기` 단계별 이동과 타임라인 되감기(`▶ 다시 보기`)를 지원합니다.

![작업 현황판 별길 탭 미리보기: 단계별 컬럼과 타임라인 슬라이더, 되돌아간 길](assets/board-flow.png)

> [!NOTE]
> **현황판 기본 안전 동작**
> 현황판은 기본으로 자격 증명을 읽거나 외부 네트워크에 접속하지 않고 로컬 기록만 읽습니다. Claude · AGY 실시간 한도 조회는 환경변수 `HARNESS_BOARD_QUOTA_LIVE=1`을 설정하고 **현황판을 새로 시작**(이미 떠 있으면 종료 후 재시작)할 때만 동작합니다. `HARNESS_BOARD_QUOTA_DISABLE=1` / `HARNESS_BOARD_PORTS_DISABLE=1`로 각각 끌 수 있습니다. 자세한 내용은 [보안 안내](SECURITY.md)를 참고하세요.

---

## 4. 품질 게이트 목록

<details>
<summary><b>품질 게이트 전체 목록 펼치기/접기</b></summary>

`config/gates.toml`에 정의된 순서대로 실행됩니다. `build_first` 흐름(`harness/flow.py`)에서는 `G1`, `G2`, `G4`, `G5`, `G7` 중 **실제로 설정된 항목**(기본 템플릿은 `G1`, `G2`, `G7`; `G4`·`G5`는 선택 활성화)이 필수 차단 게이트이고, **`G3`** 커버리지는 숫자를 보여 주는 참고 게이트입니다.

| ID | 이름 | 역할 |
|:---|:---|:---|
| **G1** | 아키텍처 적합성 | 레이어 경계, 금지 import · 호출, 소스 안 테스트 도구 import 차단 |
| **G2** | 단위 · 성질 · 유스케이스 · 계약 | JUnit XML로 0개 실행 · 건너뜀 · 실패 차단 |
| **G3** | 커버리지 | 레이어별 분기 · 함수 커버리지 집계 (`flow.py`에서 참고 표시) |
| **G4** | 인수 / 화면 테스트 | 선택 활성화 (예: 웹/UI 시험) |
| **G5** | 통합 테스트 | 선택 활성화 (실제 DB · 동시성 계약) |
| **G7** | 정적 품질 | 복잡도(`xenon`), 엄격한 타입(`mypy --strict`), 보안 스캔(`bandit`) |

*(이전 절차의 `GA`, `G0`, `GS`, `GT`, `GC`, `G6` 설정이 기존 저장소에 남아 있으면 `run_gates.py`가 안전하게 건너뛰고 안내합니다.)*

</details>

---

## 5. 한계와 하지 않는 약속

> [!WARNING]
> **범용 보안 제품이나 OS 샌드박스가 아닙니다**
> 주 대상은 테스트 수정 · 사례 맞추기 · 자기 보고 같은 비적대적 지름길입니다. 실제 병합 강제는 원격 저장소의 보호 브랜치와 CI 필수 체크 설정이 함께 있어야 합니다. 자세한 내용은 [보안 안내](SECURITY.md)와 [위협 모델](docs/threat-model.md)을 참고하세요.

- **기본 번들 언어 어댑터는 Python 하나입니다**: Core(`harness/`)는 언어 중립적이며 JUnit XML을 공통으로 읽지만, 기본 제공 어댑터는 Python(`pytest`, `coverage.py`, `mypy`, `xenon`, `bandit`)입니다.
- **G1 정적 분석 한계**: `inner` 레이어에서 상수·비상수 `getattr`을 차단하지만, `getattr` 자체의 간접 별칭이나 함수별 동명 별칭 재-import는 추적하지 못합니다.
- **자동 병합 · 자동 push를 하지 않습니다**: 요구 결정, 테스트 승인, 최종 병합은 사람 책임으로 남깁니다.
- **명령 출력과 `docs/` 상세 문서는 한국어입니다.**

---

## 6. 문서 목록

- **시작 · 운영**: [하네스 지도](HOW-IT-WORKS.md) · [변경 기록](CHANGELOG.md) · [보안 안내](SECURITY.md) · [기여 안내](CONTRIBUTING.md) · [라이선스](LICENSE)
- **구조 · 검증**: [구조 한눈에 보기](docs/architecture.md) · [화면 시험 안내](docs/screen-tests.md)
- **보안 · 유지보수**: [위협 모델](docs/threat-model.md) · [하네스 동기화 · 업그레이드](docs/harness-sync.md)
