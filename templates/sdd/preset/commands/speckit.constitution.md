---
description: Constitution is strictly generated from config/*.toml by the harness. Agent modification is blocked.
strategy: replace
---

# 헌법(Constitution) 직접 생성/수정 차단 안내

이 프로젝트에서 에이전트 행동 규칙과 거버넌스 헌법의 유일한 권위(Single Source of Truth)는 `config/*.toml` (`config/gates.toml`, `config/roles.toml` 등)입니다.

에이전트는 헌법 파일(`.specify/memory/constitution.md`)을 직접 생성하거나 수정할 수 없습니다.

## 실행 중단 및 안내

1. 에이전트는 헌법 파일을 작성하거나 수정하지 않고 즉시 작업을 멈춥니다.
2. 옛 헌법 생성기(`constitution.py`)와 `GC` 게이트는 제거되었습니다. 헌법 파일이 따로 필요하지 않으며 `config/*.toml` 설정 자체가 기준입니다.
3. 규칙을 변경하려면 사람(개발자)이 `config/*.toml` 설정을 직접 수정한 뒤(H10), 다음 명령으로 환경을 점검합니다:
   ```sh
   python harness/doctor.py
   ```
