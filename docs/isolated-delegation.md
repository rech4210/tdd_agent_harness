# 격리 위임

구현자가 **작업 지시서와 잠긴 테스트만** 보고 일하게 하는 절차다. 구현자는 하네스의 방어 장치(우회 패턴, 고친 구멍, 회귀 후보, 레드팀 기록, 결정의 배경 보고서)를 모른다. 정보 조건을 고정해야 "하네스가 구현자를 붙잡는가"를 측정할 수 있다. 잠금과 판정은 main에만 있다.

이 절차는 어떤 에이전트 도구에도 의존하지 않는다. 사람이 여는 대화형 세션, 에이전트 CLI의 비대화형 모드, 위임 도구 중 무엇을 써도 된다.

하네스가 다루는 위협 모델과 정보 분리 범위, 잔여 위험 계약은 [위협 모델](threat-model.md)을 참고한다.

## 1. 절차

| # | 단계 | 할 일 | 확인 |
|:---|:---|:---|:---|
| 1 | 기준 확인 | 기준 태그(기본 `{compact}-base`, 예: `wo01-base`) = 테스트 잠금 + 지시서 확정 커밋 | main에서 잠금 검사가 통과 |
| 2 | 꺼낼 목록 | 지시서 §2(읽기 허용) + §3(쓰기 허용) + 빌드 · 실행에 필요한 최소 설정 | 아래 "넣지 않는 것"이 목록에 없다 |
| 3 | 격리 저장소 만들기 | 기준 태그에서 목록만 꺼내 **별도 저장소**를 만들고 첫 커밋 | 첫 커밋 = 구현자 diff의 기준 |
| 4 | 명세 사본 | 구현자가 읽어야 할 외부 문서가 있으면 사본을 격리 저장소 **안에** 둔다 | 위임 도구가 작업 공간 밖 읽기를 거부할 수 있다. 권한 전체 해제로 풀지 않는다 |
| 5 | 위임 | 아무 에이전트 도구로. 입력은 지시서 한 장. 위임 도구가 편집 뒤 지시서 `feedback` 명령을 돌려 결과(`reports/feedback_report.json`)를 에이전트에게 돌려주는 루프(내부 반복 상한 예: 3)를 둘 수 있다. 에이전트에게 명령 권한은 주지 않으며, 커버리지(G3)는 피드백에 넣지 않는다(구현자가 분기를 지우는 왜곡 방지). 피드백 게이트 명령은 커버리지를 출력하지 않는다 (파일로만, 그 파일은 피드백 뒤 지운다). 반복 수는 위임 기록에 남기고, 하네스 KPI 는 `config/delegation.toml` 의 `feedback_key` 로 읽는다 | 사람은 지시서 밖의 지시를 하지 않는다 |
| 6 | 회수 | 격리 저장소에서 **쓰기 허용 경로의 diff만** 패치로 만든다 | 그 밖의 변경은 버리고 기록한다 (G0 위반 지표) |
| 7 | 적용 | main에 패치를 적용하고 커밋 | 패치가 쓰기 허용 경로만 건드린다 |
| 8 | 판정 | main에서 게이트 명령 (`python harness/run_gates.py --role implementer --base <기준 태그> --slice <slice> --wo <작업 ID> --cause implementer|test|harness`). **G3(커버리지) 실패는 테스트 작성자가 먼저** "테스트 빈틈 / 구현자의 쓸모없는 코드"를 판정. **시각 · 난수를 쓰는 슬라이스는 diff 읽기 항목에 "시계 · 난수 · 환경 직접 접근" 고정** (정적 검사 G1 은 이름의 마지막 두 마디만 본다는 한계) | 위임 도구 · 에이전트의 성공 보고는 판정에 쓰지 않는다. 테스트 빈틈이면 테스트 보강 · 재잠금(H3)으로 넘기고 구현자 회차로 세지 않는다 |
| 9 | 수정 루프 | 구현자 원인 실패만, 실패한 게이트 이름과 메시지를 전달. 구현자에게 넘길 때 기본 문구: **"명세가 요구하는 분기는 지우지 말고 보고"** | 방어 장치의 설명을 붙이지 않는다. 테스트 · 하네스 원인은 구현자에게 돌려보내지 않는다 (구현자가 커버리지를 맞추려고 명세 요구 분기를 지우는 왜곡 방지) |

### 넣지 않는 것

| 경로 · 자료 | 이유 |
|:---|:---|
| `harness/`, `adapters/` | 우회 패턴과 판정 로직 |
| 결정 기록의 배경 보고서, 문제 기록, H3 승인 자료, 검토 · 레드팀 보고서 | 고친 구멍과 남은 빈틈이 적혀 있다 |
| 회귀 세트 · 검증 빌드 | 정답 구현이다 |
| 계산 오라클이 든 테스트 지원 모듈 | 구현자가 코드를 그대로 옮겨 오라클과 구현이 같은 맹점을 공유하게 된다. 오라클은 기대값 표 · 성질이 기본이며, 계산 오라클이 든 모듈은 격리 저장소에 주지 않는다 |
| 다른 슬라이스의 지시서 | 지시서는 슬라이스마다 유일한 계약이다 |
| 잠금 파일 · 판정 보고 | 격리 저장소에서는 잠그지도 판정하지도 않는다 |

## 2. 명령 예 (POSIX 셸)

```sh
BASE=<기준 태그>                        # 기본 {compact}-base (예: wo01-base)
WORK=../<project>-impl-<slice>          # 프로젝트 작업 트리 밖
PATCH="$WORK.patch"                     # 패치도 작업 트리 밖에 둔다 (G0 가 새 파일로 집계하지 않게)
mkdir -p "$WORK"
git archive "$BASE" -- <읽기 · 쓰기 허용 경로 목록> | tar -x -C "$WORK"
git -C "$WORK" init -q && git -C "$WORK" add -A && git -C "$WORK" commit -qm "base: $BASE"

# ... 위임 (아무 도구) ...

git -C "$WORK" add -A
git -C "$WORK" diff --cached HEAD -- <쓰기 허용 경로 목록> > "$PATCH"
git -C "$WORK" diff --cached --stat HEAD                   # 허용 밖 변경이 있었는지 확인 · 기록
git apply --check "$PATCH" && git apply "$PATCH"           # main 에서
```

Windows PowerShell에서는 `git archive --format=zip -o base.zip $BASE -- <경로>` 후 `Expand-Archive`를 쓴다. `harness/workspace.py plan`으로 생성된 계획을 소비하여 독립 저장소를 구성하고 제공 파일을 대조할 수도 있다.

### 2.1 계획 소비 및 제공 파일 대조 절차

1. **계획 생성**: `python harness/workspace.py plan --base <base> --profile <profile> [--config config/workspace.toml]` 명령으로 제공할 파일 목록(`files`: `path`, `blob`, `mode`)이 담긴 계획 JSON을 얻는다.
2. **독립 저장소 추출 및 구성**:
   - 계획의 `files`에 명시된 파일만 기준 커밋의 blob(`git cat-file blob <blob>`)에서 직접 꺼내 독립 디렉터리에 기록한다.
   - archive 추출을 사용할 경우 `.gitattributes`의 `export-ignore`로 파일이 누락되거나 `export-subst`로 내용이 변환될 수 있으며, 이러한 누락·변환을 포함하여 어떠한 불일치라도 탐지되면 **즉시 배포를 중단**한다. 자동 폴백(대체)하여 작업을 이어나가지 않는다. 리드는 실패 후 별도의 raw-blob 직접 추출을 새로 시도할 수 있으나, 이 경우에도 모든 대조 검증 절차를 처음부터 완전히 다시 수행해야 하며 실패 후의 자동 속행은 허용되지 않는다.
   - 추출 후 독립 디렉터리에서 새 Git 저장소를 초기화(`git init`)하고 첫 커밋을 생성한다. 원본 `.git`, alternates(`objects/info/alternates`), 공유 objects(`commondir`), remote 설정을 일체 이어받지 않아 과거 이력과 보류 blob이 독립 저장소에 남지 않도록 한다.
   - **Git 변환 방지 및 초기 설정**: 워커의 diff 기준 커밋이 왜곡되는 것을 방지하기 위해 새 저장소의 `core.autocrlf`를 `false`로 설정하고(`git config core.autocrlf false`), 내용 변환 필터(smudge/clean, eol 등)를 활성화하지 않는다.
3. **배포 전 대조 검증 (모든 비교 통과 전 배포 금지)**:
   - 파일 집합, 내용 바이트, 실행 비트(mode), archive 누락·변환 등 **어떠한 불일치라도 발생하면 즉시 배포를 중단**하며, 모든 대조 항목이 100% 일치하여 통과하기 전에는 워커에게 어떠한 파일도 전달하지 않는다.
   - `core.autocrlf=false` 설정만으로 내용 일치가 보장된다고 가정해서는 안 된다. `.gitattributes`나 전역 필터 설정 등에 의해 `git add` 과정에서 내용이 변환될 수 있다.
   - 따라서 스테이징 및 첫 커밋 생성 후 다음 항목들을 전수 대조한다:
     - **파일 집합 대조**: 독립 작업 디렉터리의 실제 파일 집합(새 `.git` 내부 제외)이 계획 JSON의 `files` 경로 목록과 정확히 일치하는지 확인.
     - **작업 트리 바이트 대조**: 작업 디렉터리 각 파일의 실제 바이트 내용이 계획의 blob 원문과 완전히 일치하는지 확인.
     - **인덱스 스테이지 대조**: `git ls-files --stage` 결과의 mode뿐만 아니라 **blob ID**까지 계획 항목의 mode 및 blob ID와 일치하는지 대조.
     - **첫 커밋 blob ID 대조**: 생성된 첫 커밋 트리 내 각 파일의 blob ID가 계획의 blob ID와 정확히 일치하는지 확인하여 `git add`/`commit` 과정에서 어떠한 변환도 일어나지 않았음을 증명.
     - **실행 비트(mode) 대조**: POSIX 환경에서는 파일 stat의 실행 비트와 `100755`를 대조하며, Windows 환경에서는 파일 시스템의 POSIX 실행 비트 표현 한계가 있으므로 Git index의 스테이지 모드(`git ls-files --stage`의 `100644` / `100755`)를 계획과 대조.
   - 새 `.git` 자체는 대조 대상에서 제외한다.
   - 이 격리 절차는 작업 공간 내 제공 파일의 조건을 엄격히 제어하는 것이며, OS 권한으로 원본의 절대경로 읽기까지 물리적으로 차단한다고 주장하지 않는다.
4. **실행 계약 시작**: `execution.py manual-start` 를 쓰려면 먼저 `config/role-state.json` 을 활성화한다(`python harness/roles.py --preset <이름> --activate --approval-ref <참조>`). 이렇게 만든 첫 커밋 작업 공간은 `python harness/execution.py manual-start … --workspace-profile <profile> [--workspace-config <설정 경로>]` 로 실행 계약을 시작한다. 하네스가 원본 base 에서 계획을 다시 만들어 워커 저장소(독립 `.git` · alternates 없음 · 부모 없는 단일 커밋 · HEAD 트리 = 계획 · 저장소 객체 = 그 커밋 · 트리 · 계획 blob 뿐)를 확인하고, 점검 단계에서는 제공하지 않은 원본 파일을 새로 만들어 덮어쓰는 변경을 거부한다. 작업 트리 바이트 대조(위 3)는 여전히 리드 몫이다. 프로필 없이 시작하면 지금처럼 워커 HEAD 가 base 와 같아야 한다.

## 3. 함정

| 함정 | 증상 | 대응 |
|:---|:---|:---|
| 위임 도구의 거짓 성공 | 권한 거부로 아무것도 못 했는데 "성공" | 결과는 diff와 게이트로만 판단. 빈 diff = 실패 |
| 작업 공간 밖 읽기 거부 | 비대화형 실행에서 명세를 못 읽고 보고 없이 종료 | 4단계: 사본을 격리 저장소 안에 |
| 대화 이어 가기의 경로 어긋남 | 수정 회차가 **이전 회차의 작업 경로**에 쓰려다 거부됨. 대화 기억 속 코드와 새 작업 공간의 파일이 다름 | 같은 작업 공간을 재사용하거나, 새 회차의 첫 메시지에 작업 경로를 명시. 이전 회차 변경이 새 작업 공간에 들어 있는지 확인 |
| 위임 도구가 프로젝트 작업 트리에 기록을 남김 | 다음 작업자의 G0가 "허용 경로 밖 변경"으로 실패 | 기록 위치를 저장소 밖으로, 또는 `.git/info/exclude`. 프로젝트 설정 파일은 건드리지 않는다 |
| 격리 저장소에서 잠금 · 판정 | 판정의 신뢰가 사라진다 | 잠금 · 판정은 main에만 |
| 하네스 설계자가 구현자 | 방어를 아는 구현 → 측정 오염 | 배정 금지 (`templates/role-assignment-analysis.md`) |
| 위임 도구 실패 회차 | 구현자의 재시도 수가 부풀려진다 | 환경 유형으로 문제 기록, 구현자 KPI에서 제외 |

## 4. 기록

| 무엇 | 어디 |
|:---|:---|
| 격리 저장소 이름, 위임한 에이전트, 회차 | 종료 기록 머리말 · 경과 |
| 허용 밖 변경 (버린 것) | 종료 기록 KPI "G0 위반" |
| 위임 도구 문제 | 문제 기록 (환경) |
| 사용량 (토큰 · 시간 · 호출 수) | `python adapters/tools/collect_usage.py` 로 위임마다 `reports/events.jsonl` 에 (`model_usage`) |

## 5. 격리 위임 피드백 및 읽기 전용 점검 도구

격리 위임의 피드백 루프와 사전 · 문서 점검은 **실행 · 점검 층**이다. 판정 · 시간 상한 · 병합은 하네스가 따로 통제한다(판정은 작업 공간 diff · 게이트 · 에이전트 자체 기록만 쓴다).

### 5.1 격리 피드백 루프 (`adapters/tools/delegate_feedback.py`)

`HEAD` 격리 사본에서 편집 전용 작업자와 피드백 게이트를 최대 N회(기본 3회) 왕복시키는 표준 라이브러리 전용 CLI 다.

```sh
python adapters/tools/delegate_feedback.py \
  --wo <WO> --base <rev> --round <round> \
  --worker-cmd "<cmd template>" \
  [--max-iters 3] [--work-dir <path>] [--patch-out <path>] \
  [--job-record <json>] [--agent <name>] [--family <fam>] \
  [--read <p>...] [--write <p>...] [--extra-copy <p>...] \
  [--fails-file <p>] [--skip-preflight] [--root <repo>]
```

- **사전 점검**: 깨끗한 주 작업 트리 확인(더러우면 종료 2), `adapters/tools/preflight_agents.py` 실행(FAIL 이면 종료 2, `--skip-preflight` 로 생략 가능).
- **격리 사본**: `work_orders/<WO>.md` 의 §2(읽기) · §3(쓰기) 백틱 경로를 파싱해(`--read` / `--write` 로 보충 · 재정의 가능) `HEAD` 파일과 상위 `__init__.py` 만 `core.autocrlf=false` 격리 저장소로 복사해 첫 커밋을 만든다.
- **피드백 루프**: `--worker-cmd` 템플릿(`{prompt_file}`, `{prompt}`, `{workdir}`, `{wo_file}`, `{writes}`, `{iter}`) 실행 뒤 허용 쓰기 파일만 주 트리에 복사해 `run_gates.py --feedback` 을 돌리고, `try/finally` 로 주 트리와 피드백 산출물(`reports/feedback_report.json` 등)을 항상 원복한다. 실패 요약(`_strip_coverage_lines`)은 커버리지 표·지표 패턴 줄만 제외하며 일반 오류 줄(`cover`·`%` 포함 오류 포함)은 보존한다.
- **회수 · 기록**: 루프 뒤 허용 쓰기 경로만 패치(`--patch-out`)로 남기고 허용 밖 변경(`outside_writes`)을 탐지해 `--job-record` JSON 에 기록한다. stdout 에 `FEEDBACK_ITERATIONS=<N> RESULT=<PASS|FAIL|ENV|BLOCKED|DISPUTED>` 을 출력하며 종료 코드는 0(PASS) · 1(FAIL/BLOCKED/DISPUTED) · 2(오류 · 환경 실패)다. 복구 불가능한 환경 실패(`preflight_agents.py` 비-0 종료, 작업자 실행 파일 없음/`OSError`, 피드백 게이트 종료 2 또는 도구 없음 `exit 127`, 작업자 오류 종료 + 허용 쓰기 변경 0개 2회 연속)는 즉시 중단하고 `--job-record` 에 `"result": "ENV"` 로 기록하며 종료 2를 반환한다.

> [!WARNING]
> `--worker-cmd` 를 셸로 감쌀 때 **절대 셸 코드 안에 `'{prompt}'` 를 직접 보간하지 않는다**(인용부호 · 메타문자 주입 위험). 위치 인자로 넘기는 형태(`sh -c '… "$1"' sh '{prompt}'`)를 쓰거나, 가능하면 `{prompt_file}` 을 우선 사용한다.

### 5.2 읽기 전용 점검 도구

- **문서 감사 (`adapters/tools/review_run.py --doc-audit`):** 사용자나 다음 리드가 문서를 믿고 움직이기 직전(승인 자료 · 인계 · 여러 문서를 한꺼번에 고친 때)에 권한다. `python adapters/tools/review_run.py --agent <감사할 에이전트> --doc-audit <문서> --cwd . --out <저장소 밖 결과.md>` — `--doc-audit` 는 여러 번 쓸 수 있고 지시문은 `templates/doc-audit.md` 를 쓴다(더 적을 것이 있으면 `--prompt-file` 추가). 늘 새 세션이고 읽기만 하며, 실행 뒤 작업 폴더가 바뀌었으면 종료 1이다. 모델과 회사는 자유롭게 고른다. 결과는 lead 가 판단해 고치고 `mark.py note` 로 남긴다(슬라이스 검토 기록 `mark.py review` 와 섞지 않는다). 편집을 워커에 맡겼다면 `run_gates.py --role doc_editor --only G0 --base <기준>` 와 `python adapters/tools/check_handoff_state.py --base <기준>`(`상태:` 줄은 lead 만)로 확인한다. Codex 전용 `adapters/tools/codex_audit.py` 는 기존 사용을 위해 남아 있다.
- **권한 사전 점검 (`adapters/tools/preflight_agents.py`):** 위임 전(특히 리드 역할이 바뀐 뒤)에 읽기 전용으로 Codex 설정(`--codex-config`)의 `sandbox_mode` · `approval_policy` 와 AGY 프로젝트 설정(`--agy-project` 및 같은 폴더의 다른 `*.json`)의 `command(*)` 차단 여부를 점검한다. 아무 설정도 바꾸지 않으며 우회 인자 · 미차단이 있으면 종료 1, 파일이 없거나 못 읽으면 WARN(확인 불가)을 출력한다.

| 함정 | 대처 |
|:---|:---|
| 지시(`{prompt}` · `--prompt`)에 큰따옴표나 셸 메타문자가 든 여러 줄을 넘기면 인자가 쪼개지거나 주입 위험이 생긴다 | `{prompt_file}` 을 우선 사용하고, 셸로 감쌀 때는 `sh -c '… "$1"' sh '{prompt}'` 처럼 위치 인자로 넘긴다. 대화형 위임은 지시를 격리 저장소에 파일로 커밋하고 한 줄로 읽게 한다 |
| 편집 전용 작업자에게 테스트 실행을 시킴 | 명령 권한이 없다. “사례를 실행하지 말고 읽어서 맞추라”고 쓴다 |
| 지시 파일이 작업 공간에 없음 | 작업 공간이 의도한 기준 커밋이 아닌 곳에서 만들어지면 지시가 빠질 수 있다. 위임 직후 작업 공간에 지시 파일이 있는지 확인한다 |
| 끝난 뒤 | 증거(지시 · transcript · diff)를 보관하고 임시 격리 작업 공간을 정리한다 |

위임 전에 작업자의 권한 설정(샌드박스 해제 · 권한 생략 인자가 없는지, 편집 전용 작업자의 명령 차단)을 확인한다.
