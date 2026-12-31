# {{PROJECT}}

agent-harness(TDD 하네스 + Spec Kit SDD)로 만드는 프로젝트. 패키지: `{{PACKAGE}}`. 하네스 기준: `{{HARNESS_REF}}` ({{DATE}} 생성).

| 먼저 읽기 | 내용 |
|:---|:---|
| `docs/HANDOFF.md` | 지금 상태 · 다음 일 (이어 가는 사람 · 에이전트가 먼저 읽는다) |
| `docs/PRODUCT.md` | 제품 명세: 대상 · 범위 · 전역 불변식 · 슬라이스 순서 (슬라이스 전에 한 번, 사람 승인) |
| `AGENTS.md` | 일감 하나의 흐름: 명세 → 구현 → 돌려 보는 검토 한 번 → 전체 시험 → 종료 |
| `docs/harness-sync.md` | 하네스 받기 · 하네스 결함 올려 보내기 |
| `docs/TASTE.md` (선택) | 사용자 취향 · 미감 · 피드백 맥락 (필요할 때만 `templates/taste.md` 로 생성 · 비차단) |

하네스 소유 경로(`harness/` · `adapters/` · `templates/`)는 이 저장소에서 고치지 않는다. 관문과 역할 설정(`config/`)은 사람만 고치고, 일감 등록(`config/slices.toml`)은 리드가 한다.
