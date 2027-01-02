# {{PROJECT}}

## 무엇인가

<이 프로젝트가 하는 일을 한두 문장으로 적는다.> 패키지: `{{PACKAGE}}`. 하네스 기준: `{{HARNESS_REF}}` ({{DATE}} 생성).

## 설치 (Python 3.12+)

```sh
python adapters/python/setup_env.py --dry-run
python adapters/python/setup_env.py
```

Windows에서 WSL2를 쓰지 않으면 두 명령 모두 끝에 `--no-wsl`을 붙인다 (macOS/Linux는 `python3`).

## 켜기

<실행 명령 또는 개발 서버 시작 방법을 적는다.>

## 막힐 때

- 환경 점검: `.venv\Scripts\python.exe harness/doctor.py` (Windows) · `.venv/bin/python harness/doctor.py` (macOS/Linux)
- 진행 상태 확인: `python harness/resume.py` · `python harness/step.py --slice <ID>`
- 최근 상태 · 다음 일: `docs/HANDOFF.md`

---

## 하네스 문서 안내

| 먼저 읽기 | 내용 |
|:---|:---|
| `docs/HANDOFF.md` | 지금 상태 · 다음 일 (이어 가는 사람 · 에이전트가 먼저 읽는다) |
| `docs/PRODUCT.md` | 제품 명세: 대상 · 범위 · 전역 불변식 · 슬라이스 순서 (슬라이스 전에 한 번, 사람 승인) |
| `AGENTS.md` | 일감 하나의 흐름: 명세 → 구현 → 돌려 보는 검토 한 번 → 전체 시험 → 종료 |
| `docs/harness-sync.md` | 하네스 받기 · 하네스 결함 올려 보내기 |
| `docs/TASTE.md` (선택) | 사용자 취향 · 미감 · 피드백 맥락 (필요할 때만 `templates/taste.md` 로 생성 · 비차단) |

하네스 소유 경로(`harness/` · `adapters/` · `templates/`)는 이 저장소에서 고치지 않는다. 관문과 역할 설정(`config/`)은 사람만 고치고, 일감 등록(`config/slices.toml`)은 리드가 한다.
