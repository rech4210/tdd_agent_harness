"""WO-H201 종료 뒤 자동 재개 판정기 사례 (astra 후보 2, 사용자 결정 2026-12-14T22:24Z).

계약 (harness/resume.py, 리드와 독립):
  python harness/resume.py [--json] [--main <가지>] [--claim <실행ID> | --release <실행ID>] [--hook claude]
  판정 = resume · wait · done 과 이유 하나, 다음 대상 슬라이스.
  종료 코드: resume 0 · wait 10 · done 11 · 설정 오류 2.
  순서 (위에서부터 첫 일치):
    W1 열린 사람 대기(human_wait_start 가 같은 wo · stage 의 end 보다 많음) → wait
    W2 종료 태그가 있지만 --main 가지(기본 main)의 조상이 아님 → wait (병합 대기)
    R1 기준 태그가 있고 종료 태그가 없는 슬라이스(hold 아님, 선언 순서 첫째) → resume (진행 중 이어가기)
    R2 hold 아님 · 종료 안 됨 · depends 가 모두 종료+병합된 첫 슬라이스 → resume (시작)
    W3 남은 슬라이스가 있지만 모두 의존 미충족 → wait
    D  남은 것이 없음(모두 종료 또는 hold) → done (hold 목록을 이유에)
  hold: slices.toml [slice.X] hold = "이유" — 사람 · 리드가 보류한 슬라이스는 건너뜀.
  승인된 계획: docs/PRODUCT.md 의 "슬라이스 ID" · "상태" 열이 있는 표(템플릿 §4). 상태가 완료 · 보류가 아니고
    slices.toml 에 아직 없는 행 → R3 resume(kind declare, S1 부터). 기대는 것 열의 WO-NN 이 모두 종료+병합이어야 함.
    상태가 보류(로 시작)인 행은 hold 와 같다. 표 순서를 따른다. R1 · R2 가 먼저.
  선점: --claim 은 판정이 resume 일 때만, (대상 슬라이스, --main 커밋) 열쇠로 git 공용 디렉터리의
    harness-resume-claim.json 을 원자적으로 만든다. 같은 열쇠를 다른 실행이 4 시간 안에 잡았으면 wait.
    같은 실행 재호출은 그대로 resume. 열쇠가 다르거나 4 시간이 지난 선점은 새로 잡는다. --release 는 주인만 지움.
  --hook claude: Claude Code Stop 훅. stdin JSON 의 stop_hook_active 가 참이면 아무것도 막지 않음(무한 반복 방지).
    판정이 resume 이면 {"decision":"block","reason":...} 를 출력, 아니면 출력 없음. 종료 코드는 0.
  판정마다 이벤트 resume_decision {decision, target, reason} 을 남긴다(--hook · --json 모두).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import PY, events, make_project, write_events  # noqa: E402

SLICES = """[slice.WO-01]
title = "a"
files = ["src/a.py"]
depends = []

[slice.WO-02]
title = "b"
files = ["src/b.py"]
depends = ["WO-01"]

[slice.WO-03]
title = "c"
files = ["src/c.py"]
depends = ["WO-01"]
"""


def git(p: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=p, capture_output=True, text=True, check=True).stdout.strip()


def commit(p: Path, rel: str, text: str) -> str:
    f = p / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    git(p, "add", "-A")
    git(p, "commit", "-qm", rel)
    return git(p, "rev-parse", "HEAD")


def tag(p: Path, name: str, ref: str = "HEAD") -> None:
    git(p, "tag", "-f", "-a", name, "-m", name, ref)


def run(p: Path, *a: str, stdin: str | None = None) -> tuple[int, dict, str]:
    env = dict(os.environ)
    env.pop("HARNESS_LANG", None)
    r = subprocess.run([PY, "harness/resume.py", *a], cwd=p, env=env, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", input=stdin)
    doc: dict = {}
    if "--json" in a or "--hook" in a:
        try:
            doc = json.loads(r.stdout) if r.stdout.strip() else {}
        except Exception:
            doc = {}
    return r.returncode, doc, (r.stdout + r.stderr)[-400:]


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail))

    base = Path(tempfile.mkdtemp(prefix="h201-"))
    try:
        p = make_project(base, "flow")
        commit(p, ".gitignore", "__pycache__/\nreports/runs/\nreports/events.jsonl\n")
        commit(p, "config/slices.toml", SLICES)

        rc, d, out = run(p, "--json")
        case("R01 아무것도 시작 안 함 → resume WO-01 (시작), 종료 0", rc == 0 and d.get("decision") == "resume"
             and d.get("target") == "WO-01" and bool(d.get("reason")), out)
        tag(p, "wo01-base")
        rc, d, out = run(p, "--json")
        case("R02 WO-01 기준 태그만 → resume WO-01 (진행 중)", rc == 0 and d.get("target") == "WO-01"
             and d.get("kind") == "continue", out)
        commit(p, "src/a.py", "a\n")
        tag(p, "wo01-closed")
        rc, d, out = run(p, "--json")
        case("R03 WO-01 종료 · main 에 있음 → resume WO-02 (시작, 선언 순서)", rc == 0 and d.get("target") == "WO-02"
             and d.get("kind") == "start", out)

        # W1 사람 대기
        write_events(p, [{"ts": "2026-12-15T00:00:00Z", "kind": "human_wait_start", "wo": "WO-02", "stage": "H3"}])
        rc, d, out = run(p, "--json")
        case("W01 열린 사람 대기 H3 → wait, 종료 10, 이유에 H3", rc == 10 and d.get("decision") == "wait"
             and "H3" in str(d.get("reason")), out)
        write_events(p, [{"ts": "2026-12-15T00:00:00Z", "kind": "human_wait_start", "wo": "WO-02", "stage": "H3"},
                         {"ts": "2026-12-15T00:01:00Z", "kind": "human_wait_end", "wo": "WO-02", "stage": "H3"}])
        rc, d, out = run(p, "--json")
        case("W02 닫힌 사람 대기 → resume", rc == 0 and d.get("decision") == "resume", out)
        write_events(p, [])

        # W2 병합 대기: 종료 태그가 main 밖
        git(p, "checkout", "-q", "-b", "wo-02")
        tag(p, "wo02-base")
        commit(p, "src/b.py", "b\n")
        tag(p, "wo02-closed")
        git(p, "checkout", "-q", "main")
        rc, d, out = run(p, "--json")
        case("W03 WO-02 종료 태그가 main 조상이 아님 → wait (병합 대기), 이유에 WO-02", rc == 10
             and "WO-02" in str(d.get("reason")), out)
        rc, d, out = run(p, "--json", "--main", "wo-02")
        case("W04 --main wo-02 이면 병합됨 → resume WO-03", rc == 0 and d.get("target") == "WO-03", out)
        git(p, "merge", "-q", "--ff-only", "wo-02")
        rc, d, out = run(p, "--json")
        case("R04 병합 뒤 → resume WO-03", rc == 0 and d.get("target") == "WO-03", out)

        # hold · done
        commit(p, "config/slices.toml", SLICES.replace('title = "c"', 'title = "c"\nhold = "astra high 먼저"'))
        rc, d, out = run(p, "--json")
        case("D01 남은 WO-03 이 hold → done, 종료 11, 이유에 hold 이유", rc == 11 and d.get("decision") == "done"
             and "astra high 먼저" in str(d.get("reason")), out)
        commit(p, "config/slices.toml", SLICES + '\n[slice.WO-04]\ntitle = "d"\nfiles = ["src/d.py"]\ndepends = ["WO-09"]\n')
        rc, d, out = run(p, "--json")
        case("R05 hold 풀림 → resume WO-03 (WO-04 는 의존 미충족이라 뒤)", rc == 0 and d.get("target") == "WO-03", out)
        tag(p, "wo03-base")
        commit(p, "src/c.py", "c\n")
        tag(p, "wo03-closed")
        rc, d, out = run(p, "--json")
        case("W05 남은 WO-04 의존(WO-09) 미충족 → wait, 이유에 WO-09", rc == 10 and "WO-09" in str(d.get("reason")), out)
        tag(p, "wo04-base")
        rc, d, out = run(p, "--json")
        case("R06 의존 미충족이어도 이미 기준 태그가 있으면 이어가기 → resume WO-04", rc == 0
             and d.get("target") == "WO-04" and d.get("kind") == "continue", out)
        commit(p, "src/d.py", "d\n")
        tag(p, "wo04-closed")
        rc, d, out = run(p, "--json")
        case("D02 모두 종료 → done", rc == 11 and d.get("decision") == "done", out)

        # 승인된 계획 (PRODUCT 표)
        prod = """# P\n\n## 4. 기능 목록 · 슬라이스 순서\n\n| 순서 | 슬라이스 ID | 기능 (한 줄) | 기대는 것 | 상태 |\n|:---|:---|:---|:---|:---|\n| 1 | WO-01 | a | INV-G1 | 완료 |\n| 2 | WO-05 | e | WO-04 | 예정 |\n| 3 | WO-06 | f | WO-05 | 예정 |\n| 4 | WO-07 | g | WO-04 | 보류 (나중) |\n"""
        commit(p, "docs/PRODUCT.md", prod)
        rc, d, out = run(p, "--json")
        case("P01 slices 모두 종료 · PRODUCT 에 예정 WO-05 (의존 WO-04 종료) → resume WO-05 declare", rc == 0
             and d.get("target") == "WO-05" and d.get("kind") == "declare" and "S1" in str(d.get("next")), out)
        commit(p, "docs/PRODUCT.md", prod.replace("| 2 | WO-05 | e | WO-04 | 예정 |", "| 2 | WO-05 | e | WO-08 | 예정 |"))
        rc, d, out = run(p, "--json")
        case("P02 예정 행의 의존(WO-08) 미충족 → 다음 예정 행도 WO-05 에 기대므로 wait", rc == 10 and "WO-08" in str(d.get("reason")), out)
        commit(p, "docs/PRODUCT.md", prod.replace("| 예정 |", "| 완료 |"))
        rc, d, out = run(p, "--json")
        case("P03 예정 없음 · 보류 행만 → done, 이유에 WO-07 보류", rc == 11 and "WO-07" in str(d.get("reason")), out)
        commit(p, "docs/PRODUCT.md", prod)
        commit(p, "config/slices.toml", SLICES + '\n[slice.WO-09]\ntitle = "z"\nfiles = ["src/z.py"]\ndepends = []\n')
        rc, d, out = run(p, "--json")
        case("P04 slices 에 선언된 시작 가능 슬라이스가 PRODUCT 예정 행보다 먼저", rc == 0 and d.get("target") == "WO-09"
             and d.get("kind") == "start", out)
        commit(p, "config/slices.toml", SLICES)
        commit(p, "docs/PRODUCT.md", "# P\n\n| a | b |\n|:--|:--|\n| 1 | 2 |\n")
        rc, d, out = run(p, "--json")
        case("P05 PRODUCT 에 슬라이스 표가 없으면 slices 만으로 판정(오류 없음)", rc == 11, out)
        commit(p, "docs/PRODUCT.md", prod)

        # 이벤트 기록
        evs = [e for e in events(p) if e.get("kind") == "resume_decision"]
        case("E01 판정마다 resume_decision 이벤트 (decision · target · reason) — 마지막 원장 초기화 뒤 판정 13 번", len(evs) == 13
             and all({"decision", "target", "reason"} <= set(e) for e in evs), str(len(evs)))

        # 선점
        q = make_project(base, "claim")
        commit(q, ".gitignore", "__pycache__/\nreports/events.jsonl\n")
        commit(q, "config/slices.toml", SLICES)
        rc, d, out = run(q, "--json", "--claim", "run-a")
        case("C01 resume 판정 · 첫 선점 → resume, claimed 참", rc == 0 and d.get("claimed") is True, out)
        common = Path(git(q, "rev-parse", "--git-common-dir"))
        common = common if common.is_absolute() else q / common
        cf = common / "harness-resume-claim.json"
        case("C02 선점 파일은 git 공용 디렉터리(작업 트리 밖 · 추적 안 됨)", cf.is_file()
             and not git(q, "status", "--porcelain"), str(cf))
        rc, d, out = run(q, "--json", "--claim", "run-b")
        case("C03 다른 실행이 같은 열쇠 → wait, 이유에 run-a", rc == 10 and "run-a" in str(d.get("reason")), out)
        rc, d, out = run(q, "--json", "--claim", "run-a")
        case("C04 같은 실행 재호출 → resume", rc == 0, out)
        rc, d, out = run(q, "--json", "--release", "run-b")
        case("C05 주인이 아닌 해제는 거부(파일 유지), 종료 2", rc == 2 and cf.is_file(), out)
        try:
            doc = json.loads(cf.read_text(encoding="utf-8"))
        except Exception:
            doc = {}
        doc["ts"] = time.time() - 5 * 3600
        cf.write_text(json.dumps(doc), encoding="utf-8")
        rc, d, out = run(q, "--json", "--claim", "run-b")
        case("C06 4 시간 지난 선점 → 새 실행이 잡음", rc == 0 and d.get("claimed") is True, out)
        commit(q, "notes.txt", "x\n")
        rc, d, out = run(q, "--json", "--claim", "run-c")
        case("C07 main 커밋이 바뀌면 열쇠가 다름 → 새 실행이 잡음", rc == 0 and d.get("claimed") is True, out)
        rc, d, out = run(q, "--json", "--release", "run-c")
        case("C08 주인 해제 → 종료 0, 파일 없음", rc == 0 and not cf.exists(), out)
        cf.write_text("{broken", encoding="utf-8")
        rc, d, out = run(q, "--json", "--claim", "run-d")
        case("C09 깨진 선점 파일 → 새로 잡음(오류 없이)", rc == 0 and d.get("claimed") is True, out)
        write_events(q, [{"ts": "2026-12-15T00:00:00Z", "kind": "human_wait_start", "wo": "WO-01", "stage": "DEC"}])
        if cf.exists():
            os.remove(cf)
        rc, d, out = run(q, "--json", "--claim", "run-e")
        case("C10 wait 판정에서는 선점하지 않음", rc == 10 and not cf.exists(), out)
        write_events(q, [])

        # 훅
        rc, d, out = run(q, "--hook", "claude", stdin=json.dumps({"stop_hook_active": False}))
        case("K01 훅 · resume → decision block + 이유에 대상 · 다음 명령, 종료 0", rc == 0 and d.get("decision") == "block"
             and "WO-01" in str(d.get("reason")) and "step.py" in str(d.get("reason")), out)
        rc, d, out = run(q, "--hook", "claude", stdin=json.dumps({"stop_hook_active": True}))
        case("K02 훅 · stop_hook_active 참 → 출력 없음(막지 않음), 종료 0", rc == 0 and d == {} and "block" not in out, out)
        write_events(q, [{"ts": "2026-12-15T00:00:00Z", "kind": "human_wait_start", "wo": "WO-01", "stage": "H3"}])
        rc, d, out = run(q, "--hook", "claude", stdin="{}")
        case("K03 훅 · wait → 출력 없음, 종료 0", rc == 0 and d == {}, out)
        rc, d, out = run(q, "--hook", "claude", stdin="not json")
        case("K04 훅 · stdin 이 JSON 아님 → 오류 없이 종료 0", rc == 0, out)

        # 설정 오류
        r_ = make_project(base, "noslices")
        rc, d, out = run(r_, "--json")
        case("X01 slices.toml 없음 → 종료 2", rc == 2, out)
        commit(r_, "config/slices.toml", "[slice.WO-01\n")
        rc, d, out = run(r_, "--json")
        case("X02 slices.toml 깨짐 → 종료 2", rc == 2, out)
        commit(r_, "config/slices.toml", SLICES.replace('depends = ["WO-01"]', 'depends = "WO-01"', 1))
        rc, d, out = run(r_, "--json")
        case("X03 depends 가 목록이 아님 → 종료 2", rc == 2, out)
        # ── r1 (AGY 적대 검토 REVISE) 반영: H201-01 ~ 09 · 생존 변이 M1 ~ M8 ──
        def fresh(name: str, slices: str = SLICES, ignore_events: bool = True) -> Path:
            pr = make_project(base, name)
            commit(pr, ".gitignore", "__pycache__/\nreports/runs/\n" + ("reports/events.jsonl\n" if ignore_events else ""))
            commit(pr, "config/slices.toml", slices)
            return pr

        def run_b(pr: Path, *a: str, stdin: bytes = b"", enc: str = "cp949") -> tuple[int, bytes]:
            env = {**os.environ, "PYTHONIOENCODING": enc, "PYTHONUTF8": "0"}
            env.pop("HARNESS_LANG", None)
            r = subprocess.run([PY, "harness/resume.py", *a], cwd=pr, capture_output=True, input=stdin, env=env)
            return r.returncode, r.stdout

        def close_all(pr: Path, *wos: str) -> None:
            for w in wos:
                tag(pr, f"{w}-base")
                tag(pr, f"{w}-closed")

        # H201-01 선점 상호배제: 동시에 여러 실행이 잡아도 하나만
        cq = fresh("race")
        clean_env = dict(os.environ)
        clean_env.pop("HARNESS_LANG", None)
        procs = [subprocess.Popen([PY, "harness/resume.py", "--json", "--claim", f"run-{i}"], cwd=cq, env=clean_env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(6)]
        got = []
        for pr_ in procs:
            o, _ = pr_.communicate(timeout=120)
            try:
                got.append(json.loads(o.decode("utf-8")).get("claimed"))
            except Exception:
                got.append("err")
        case("N01 (H201-01 · M5) 동시 선점 6 실행 → 정확히 하나만 claimed", got.count(True) == 1 and "err" not in got, str(got))
        ccf = Path(git(cq, "rev-parse", "--git-common-dir"))
        ccf = (ccf if ccf.is_absolute() else cq / ccf) / "harness-resume-claim.json"
        ccf.write_text("{broken", encoding="utf-8")
        rc, d, out = run(cq, "--json", "--release", "run-0")
        case("N02 (H201-01③) 깨진 선점 파일 --json --release → JSON · 종료 2 · 파일 유지", rc == 2 and "released" in d
             and ccf.is_file(), out)
        ccf.unlink()
        rc, d, out = run(cq, "--json", "--claim", "run-a")
        doc = json.loads(ccf.read_text(encoding="utf-8"))
        doc["ts"] = time.time() + 86400
        ccf.write_text(json.dumps(doc), encoding="utf-8")
        rc, d, out = run(cq, "--json", "--claim", "run-b")
        case("N03 (H201-09②) 미래 시각 선점은 신선하지 않음 → 새 실행이 잡음", rc == 0 and d.get("claimed") is True, out)

        # H201-02 훅 인코딩
        rc, o = run_b(cq, "--hook", "claude", stdin=json.dumps({"stop_hook_active": True, "msg": "종료했습니다"},
                                                                  ensure_ascii=False).encode("utf-8"))
        case("N04 (H201-02①) 한글 UTF-8 훅 입력 · stop_hook_active 참 · cp949 콘솔 → 막지 않음", rc == 0 and o.strip() == b"", repr(o[:200]))
        rc, o = run_b(cq, "--hook", "claude", stdin=b'{"stop_hook_active": false}', enc="cp1252")
        try:
            hk = json.loads(o.decode("utf-8"))
        except Exception:
            hk = {}
        case("N05 (H201-02②) cp1252 콘솔에서도 훅 출력은 UTF-8 JSON (block)", rc == 0 and hk.get("decision") == "block", repr(o[:200]))
        rc, d, out = run(cq, "--hook", "claude", "--release", "x")
        case("N06 (H201-02③) --hook 과 --release 함께 → 거부(종료 2)", rc == 2, out)

        # H201-03 계획 행의 병합 대기 · 다른 가지에서 진행 중
        pl = fresh("plan")
        close_all(pl, "wo01", "wo02", "wo03")
        prod2 = ("# P\n\n| 순서 | 슬라이스 ID | 기능 | 기대는 것 | 상태 |\n|:--|:--|:--|:--|:--|\n"
                 "| 1 | WO-05 | e | WO-03 | 예정 |\n| 2 | WO-06 | f | WO-03 | 예정 |\n")
        commit(pl, "docs/PRODUCT.md", prod2)
        git(pl, "checkout", "-q", "-b", "wo-05")
        commit(pl, "src/e.py", "e\n")
        tag(pl, "wo05-closed")
        git(pl, "checkout", "-q", "main")
        rc, d, out = run(pl, "--json")
        case("N07 (H201-03①) 계획 행 WO-05 의 종료 태그가 main 밖 → wait(병합 대기)", rc == 10 and "WO-05" in str(d.get("reason")), out)
        git(pl, "tag", "-d", "wo05-closed")
        tag(pl, "wo05-base", "wo-05")
        rc, d, out = run(pl, "--json")
        case("N08 (H201-03②) 계획 행 WO-05 가 다른 가지에서 진행 중(기준 태그) → declare 아님, continue",
             rc == 0 and d.get("target") == "WO-05" and d.get("kind") == "continue", out)
        git(pl, "tag", "-d", "wo05-base")

        # H201-04 --main 커밋의 설정만 읽음
        (pl / "config" / "slices.toml").write_text(SLICES + '\n[slice.WO-99]\ntitle = "z"\nfiles = ["z"]\ndepends = []\n',
                                                    encoding="utf-8")
        (pl / "docs" / "PRODUCT.md").write_text("# P\n", encoding="utf-8")
        rc, d, out = run(pl, "--json")
        case("N09 (H201-04) 작업 트리의 커밋 안 된 WO-99 초안 · 계획 삭제는 보지 않음 → declare WO-05",
             rc == 0 and d.get("target") == "WO-05", out)
        git(pl, "checkout", "--", "config/slices.toml", "docs/PRODUCT.md")

        # H201-05 계획 표 읽기
        def plan_is(text: str) -> tuple[int, dict, str]:
            commit(pl, "docs/PRODUCT.md", text)
            return run(pl, "--json")

        hdr = "| 순서 | 슬라이스 ID | 기능 | 기대는 것 | 상태 |\n|:--|:--|:--|:--|:--|\n"
        rc, d, out = plan_is("# P\n\n" + hdr + "| 1 | WO-05 | `a | b` 처리 \\| c | WO-09 | 예정 |\n")
        case("N10 (H201-05①) 칸 안 파이프(백틱 · 역슬래시)로 열이 밀리지 않음 → WO-09 대기", rc == 10
             and "WO-09" in str(d.get("reason")), out)
        rc, d, out = plan_is("# P\n\n- 상태: 초안\n\n" + hdr + "| 1 | WO-05 | e | WO-03 | 예정 |\n")
        case("N11 (H201-05②) 계획 문서 상태 초안 → 선언하지 않음(done)", rc == 11, out)
        rc, d, out = plan_is("# P\n\n" + hdr + "| 1 | WO-05 | e | WO-03 → [결정 대기] | 예정 |\n")
        case("N12 (H201-05②) 기대는 것에 [결정 대기] → 선언하지 않음(wait, 이유 결정 대기)", rc == 10
             and "결정 대기" in str(d.get("reason")), out)
        for st in ("[결정 대기]", "취소", "`보류`"):
            rc, d, out = plan_is("# P\n\n" + hdr + f"| 1 | WO-05 | e | WO-03 | {st} |\n")
            case(f"N13 (H201-05②) 상태 {st!r} (예정 아님) → 선언하지 않음", rc == 11, out)
        rc, d, out = plan_is("# P\n\n| 순서 | **슬라이스 ID** | 기능 | **기대는 것** | 상태 |\n|:--|:--|:--|:--|:--|\n"
                             "| 1 | WO-05 | e | WO-03 | 예정 |\n")
        case("N14 (H201-05③) 굵은 머리 칸도 읽음 → declare WO-05", rc == 0 and d.get("target") == "WO-05", out)
        rc, d, out = plan_is("# P\n\n" + hdr + "| 1 | WO-05 | e | WO-01 ~ WO-04 | 예정 |\n")
        case("N15 (H201-05③) 범위 WO-01 ~ WO-04 → WO-04 미종료로 wait", rc == 10 and "WO-04" in str(d.get("reason")), out)
        rc, d, out = plan_is("# P\n\n| 순서 | 슬라이스 ID | 기능 | 선행 슬라이스 | 상태 |\n|:--|:--|:--|:--|:--|\n"
                             "| 1 | WO-05 | e | WO-04 | 예정 |\n")
        case("N16 (H201-05③) 의존 열 제목 '선행 슬라이스' 도 의존으로 → WO-04 대기", rc == 10 and "WO-04" in str(d.get("reason")), out)
        rc, d, out = plan_is("# P\n\n| 순서 | 슬라이스 ID | 기능 | 상태 |\n|:--|:--|:--|:--|\n| 1 | WO-05 | e | 예정 |\n")
        case("N17 (H201-05③) 의존 열 없음 → 선언하지 않음(wait)", rc == 10 and "의존 열" in str(d.get("reason")), out)
        rc, d, out = plan_is("# P\n\n" + hdr + "| 1 | WO-H201 | e | WO-03 | 예정 |\n")
        case("N18 (H201-05③) 글자 붙은 ID WO-H201 행도 읽음 → declare", rc == 0 and d.get("target") == "WO-H201", out)
        rc, d, out = plan_is("# P\n\n```\n" + hdr + "| 1 | WO-05 | e | WO-03 | 완료 |\n```\n\n## 1단계\n\n" + hdr
                             + "| 1 | WO-04 | d | WO-03 | 완료 |\n\n## 2단계\n\n" + hdr + "| 2 | WO-05 | e | WO-03 | 예정 ||\n")
        case("N19 (H201-05④) 코드 블록 예시 표 건너뜀 · 둘째 표도 읽음 · 끝 빈 칸 → declare WO-05", rc == 0
             and d.get("target") == "WO-05", out)
        hdr_sp = "| 순서 | 슬라이스 ID | 기능 | 기대는 것 | 상태 |\n| :--- | :--- | :--- | :--- | :--- |\n"
        rc, d, out = plan_is("# P\n\n" + hdr_sp + "| 1 | WO-05 | e | WO-03 | 예정 |\n")
        case("H234-C01 구분 줄 띄어쓰기(| :--- | :--- |) 계획 표에서 다음 일감 누락 방지 → declare WO-05",
             rc == 0 and d.get("target") == "WO-05" and d.get("kind") == "declare", out)

        # H201-06 사람 대기 짝
        hw = fresh("waits")
        e0 = "2026-12-15T00:00:00Z"
        write_events(hw, [{"ts": e0, "kind": "human_wait_start", "wo": "WO-01", "stage": "H3"},
                          {"ts": e0, "kind": "human_end", "wo": "WO-01", "stage": "H3"}])
        rc, d, out = run(hw, "--json")
        case("N20 (H201-06①) human_wait_start 를 human_end 로 닫을 수 없음 → wait", rc == 10, out)
        write_events(hw, [{"ts": e0, "kind": "human_start", "wo": "WO-01", "stage": "H3"}])
        rc, d, out = run(hw, "--json")
        case("N21 (M3) 열린 human_start(사람 작업 중) → wait", rc == 10 and "H3" in str(d.get("reason")), out)
        write_events(hw, [{"ts": e0, "kind": "human_wait_start", "wo": "WO-01", "stage": "H3"}] * 2
                     + [{"ts": e0, "kind": "human_wait_end", "wo": "WO-01", "stage": "H3"}])
        rc, d, out = run(hw, "--json")
        case("N22 (M8) 대기 시작 2 · 끝 1 → wait", rc == 10, out)
        close_all(hw, "wo01")
        write_events(hw, [{"ts": e0, "kind": "human_wait_start", "wo": "WO-01", "stage": "H9"}])
        rc, d, out = run(hw, "--json")
        case("N23 (H201-06③) 종료+병합된 WO-01 의 남은 대기는 막지 않음 → resume WO-02", rc == 0 and d.get("target") == "WO-02", out)
        (hw / "reports" / "events.jsonl").write_text("{broken\n", encoding="utf-8")
        rc, d, out = run(hw, "--json")
        case("N24 (M7) events.jsonl 손상 → 종료 2", rc == 2, out)
        write_events(hw, [])

        # H201-07 slices.toml 의 wo 분리
        wo_sl = ('[slice.s01]\ntitle = "a"\nwo = "WO-01"\nfiles = ["a"]\ndepends = []\n\n'
                 '[slice.s02]\ntitle = "b"\nwo = "WO-02"\nfiles = ["b"]\ndepends = ["s01"]\n')
        ws = fresh("wosplit", wo_sl)
        commit(ws, "docs/PRODUCT.md", "# P\n\n" + hdr + "| 1 | WO-01 | a | - | 보류 (나중) |\n| 2 | WO-02 | b | WO-01 | 예정 |\n")
        rc, d, out = run(ws, "--json")
        case("N25 (H201-07 · M4) PRODUCT 보류 WO-01 이 slices 의 s01(wo WO-01)에 반영 → s01 시작 안 함", rc != 0
             and d.get("target") not in ("s01", "WO-01"), out)
        commit(ws, "docs/PRODUCT.md", "# P\n")
        tag(ws, "wo01-base")
        rc, d, out = run(ws, "--json")
        case("N26 (H201-07) 기준 태그 wo01-base → s01 진행 중(continue)", rc == 0 and d.get("target") == "s01"
             and d.get("kind") == "continue", out)
        tag(ws, "wo01-closed")
        rc, d, out = run(ws, "--json")
        case("N27 (H201-07) s01 종료 → s02 시작(의존 s01 충족)", rc == 0 and d.get("target") == "s02", out)

        # H201-08 설정 손상 · 빈 hold, M6 사용자 태그 패턴
        gx = fresh("gates")
        commit(gx, "config/gates.toml", "[harness\n")
        rc, d, out = run(gx, "--json")
        case("N28 (H201-08①) gates.toml 깨짐 → 종료 2", rc == 2, out)
        commit(gx, "config/gates.toml", '[harness]\nadapter = "python"\nbase_tag = "{wo}-start"\nclosed_tag = "{wo}-done"\n')
        tag(gx, "WO-01-start")
        tag(gx, "WO-01-done")
        rc, d, out = run(gx, "--json")
        case("N29 (M6) 사용자 태그 패턴 {wo}-done → WO-01 종료로 봄 → resume WO-02", rc == 0 and d.get("target") == "WO-02", out)
        commit(gx, "config/slices.toml", SLICES.replace('title = "c"', 'title = "c"\nhold = " "'))
        rc, d, out = run(gx, "--json")
        case("N30 (H201-08②) hold 가 빈 문자열 → 설정 오류 종료 2", rc == 2, out)

        # M1 진행 중 슬라이스의 hold · M2 다중 의존
        mh = fresh("hold-inprogress", SLICES.replace('title = "a"', 'title = "a"\nhold = "멈춤"'))
        tag(mh, "wo01-base")
        rc, d, out = run(mh, "--json")
        case("N31 (M1) 진행 중(기준 태그) WO-01 에 hold → 이어가지 않음", d.get("target") != "WO-01" and rc != 0, out)
        md = fresh("multidep", SLICES + '\n[slice.WO-04]\ntitle = "d"\nfiles = ["d"]\ndepends = ["WO-01", "WO-09"]\n')
        close_all(md, "wo01", "wo02", "wo03")
        rc, d, out = run(md, "--json")
        case("N32 (M2) 의존 둘 중 WO-09 미충족 → 시작 안 함(wait)", rc == 10 and "WO-09" in str(d.get("reason")), out)
        # ── r2 (AGY REVISE) 반영: H201-11 ~ 14 · 생존 변이 SM1 ~ SM9 ──
        p2 = fresh("plan-r2")
        close_all(p2, "wo01", "wo02", "wo03")

        def plan2(text: str) -> tuple[int, dict, str]:
            commit(p2, "docs/PRODUCT.md", text)
            return run(p2, "--json")

        # H201-11 선점 잠금: 남은 잠금 파일이 있어도 OS 잠금이라 상호배제 · 파일은 지우지 않음
        lockf = Path(str(ccf) + ".lock")
        lockf.write_text("", encoding="utf-8")
        if ccf.exists():
            ccf.unlink()
        procs = [subprocess.Popen([PY, "harness/resume.py", "--json", "--claim", f"run-r{i}"], cwd=cq, env=clean_env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(6)]
        got = []
        for pr_ in procs:
            o, _ = pr_.communicate(timeout=120)
            try:
                got.append(json.loads(o.decode("utf-8")).get("claimed"))
            except Exception:
                got.append("err")
        case("N33 (H201-11) 앞 실행이 남긴 잠금 파일이 있어도 동시 선점은 하나만 · 잠금 파일 유지",
             got.count(True) == 1 and "err" not in got and lockf.exists(), str(got))

        # H201-12 ① 미선언 행 이어가기는 승인된 행만
        git(p2, "branch", "wo-05")
        tag(p2, "wo05-base", "wo-05")
        for st, dep in (("취소", "WO-03"), ("[결정 대기]", "WO-03"), ("예정", "WO-03 → [결정 대기]"), ("완료", "WO-03"),
                        ("보류 (대기)", "WO-03")):
            rc, d, out = plan2("# P\n\n" + hdr + f"| 1 | WO-05 | e | {dep} | {st} |\n")
            case(f"N34 (H201-12① · SM5) 기준 태그 있는 미선언 행 상태 {st!r} · 의존 {dep!r} → 이어가지 않음",
                 not (rc == 0 and d.get("target") == "WO-05"), out)
        git(p2, "tag", "-d", "wo05-base")
        # ② 초안 계획 + 미병합 종료 태그
        tag(p2, "wo05-closed", "wo-05")
        commit(p2, "src/zz.py", "z\n")
        git(p2, "checkout", "-q", "wo-05")
        commit(p2, "src/e5.py", "e\n")
        tag(p2, "wo05-closed")
        git(p2, "checkout", "-q", "main")
        rc, d, out = plan2("# P\n\n- 상태: 초안\n\n" + hdr + "| 1 | WO-05 | e | WO-03 | 예정 |\n")
        case("N35 (H201-12②) 초안 계획의 행이라도 종료 태그가 main 밖이면 병합 대기", rc == 10 and "WO-05" in str(d.get("reason")), out)
        git(p2, "tag", "-d", "wo05-closed")
        # ③ 같은 ID 가 두 표에
        rc, d, out = plan2("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-03 | 예정 |\n\n## 변경\n\n" + hdr + "| 1 | WO-06 | f | WO-09 | 보류 |\n")
        case("N36 (H201-12③) 같은 ID 가 예정 · 보류 두 행 → 선언하지 않음", not (rc == 0 and d.get("target") == "WO-06"), out)

        # H201-13 ① 코드 스팬
        rc, d, out = plan2("# P\n\n" + hdr + "| 1 | WO-06 | ``a | x | 예정`` | WO-09 | 보류 |\n")
        case("N37 (H201-13①) 이중 백틱 코드 스팬 안 파이프 → 열 밀림 없음 → 보류(선언 안 함)", rc == 11, out)
        rc, d, out = plan2("# P\n\n" + hdr + "| 1 | WO-06 | 홀수 ` 백틱 | WO-03 | 예정 |\n")
        case("N38 (H201-13①) 닫히지 않은 백틱은 글자 → 행이 살아 있음 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)
        # ② 펜스
        rc, d, out = plan2("# P\n\n````markdown\n```\n" + hdr + "| 1 | WO-99 | 예시 | - | 예정 |\n```\n````\n")
        case("N39 (H201-13②) 네 백틱 블록 안의 세 백틱 예시 표 → 무시(done)", rc == 11, out)
        rc, d, out = plan2("# P\n\n~~~\n" + hdr + "| 1 | WO-99 | 예시 | - | 예정 |\n~~~\n")
        case("N40 (SM6) 물결 펜스 안 예시 표 → 무시(done)", rc == 11, out)
        rc, d, out = plan2("# P\n\n```\n~~~\n```\n\n```code``` 설명 줄\n\n" + hdr + "| 1 | WO-06 | f | WO-03 | 예정 |\n")
        case("N41 (H201-13②) 백틱 블록 안 ~~~ · 줄 안 ```코드``` → 펜스로 뒤집히지 않음 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        # ③ 기능 칸 미결 · 상태 칸 미결
        rc, d, out = plan2("# P\n\n" + hdr + "| 1 | WO-06 | 알림 채널 → [결정 대기] | WO-03 | 예정 |\n")
        case("N42 (H201-13③) 기능 칸에 [결정 대기] → 선언 안 함(wait)", rc == 10 and "결정 대기" in str(d.get("reason")), out)
        rc, d, out = plan2("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-03 | 예정 → [결정 대기] |\n")
        case("N43 (SM7) 상태 칸 '예정 → [결정 대기]' → wait", rc == 10 and "결정 대기" in str(d.get("reason")), out)
        # ④ 글자 범위 · 파생 ID
        tag(p2, "woh201-closed")
        rc, d, out = plan2("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-H201 ~ H204 | 예정 |\n")
        case("N44 (H201-13④) WO-H201 ~ H204 → H202 ~ H204 미종료로 wait", rc == 10 and "WO-H204" in str(d.get("reason")), out)
        rc, d, out = plan2("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-03a, WO-UI-01 | 예정 |\n")
        case("N45 (H201-13④) 의존 WO-03a · WO-UI-01(미종료) → wait", rc == 10 and "WO-03a" in str(d.get("reason"))
             and "WO-UI-01" in str(d.get("reason")), out)
        # ⑤ 초안 표기
        for dr in ("> 상태: 초안", "상태: `초안`"):
            rc, d, out = plan2(f"# P\n\n{dr}\n\n" + hdr + "| 1 | WO-06 | f | WO-03 | 예정 |\n")
            case(f"N46 (H201-13⑤) {dr!r} 도 초안 → 선언 안 함(done)", rc == 11, out)
        rc, d, out = plan2("# P\n\n```\n상태: 초안\n```\n\n" + hdr + "| 1 | WO-06 | f | WO-03 | 예정 |\n")
        case("N47 (H201-13⑤) 코드 블록 안의 '상태: 초안' 예시는 초안 표시가 아님 → declare", rc == 0 and d.get("target") == "WO-06", out)

        # SM1 · SM2 slices 의 wo 분리
        ws2 = fresh("wosplit2", wo_sl.replace('wo = "WO-01"', 'wo = "WO-01"\nhold = "보류"'))
        commit(ws2, "docs/PRODUCT.md", "# P\n\n" + hdr + "| 1 | WO-01 | a | - | 예정 |\n")
        rc, d, out = run(ws2, "--json")
        case("N48 (SM1) slices 의 s01(wo WO-01, hold) 와 같은 계획 행 WO-01 → 선언 안 함", d.get("target") not in ("WO-01", "s01")
             and rc != 0, out)
        ws3 = fresh("wosplit3", wo_sl.replace('depends = ["s01"]', 'depends = ["WO-01"]'))
        close_all(ws3, "wo01")
        rc, d, out = run(ws3, "--json")
        case("N49 (SM2) depends = [\"WO-01\"] 이 s01(wo WO-01) 종료를 봄 → resume s02", rc == 0 and d.get("target") == "s02", out)
        # SM3 human_start 를 human_end 로 닫음
        write_events(hw, [{"ts": e0, "kind": "human_start", "wo": "WO-02", "stage": "H3"},
                          {"ts": e0, "kind": "human_end", "wo": "WO-02", "stage": "H3"}])
        rc, d, out = run(hw, "--json")
        case("N50 (SM3) human_start 뒤 human_end → 대기 아님(resume)", rc == 0, out)
        write_events(hw, [])
        # SM4 gates.toml 도 --main 커밋의 것
        commit(p2, "docs/PRODUCT.md", "# P\n\n" + hdr + "| 1 | WO-06 | f | WO-03 | 예정 |\n")
        (p2 / "config" / "gates.toml").write_text('[harness]\nclosed_tag = "{wo}-unclosed"\n', encoding="utf-8")
        rc, d, out = run(p2, "--json")
        git(p2, "checkout", "--", "config/gates.toml")
        case("N51 (SM4) 작업 트리의 커밋 안 된 gates.toml 은 보지 않음 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)
        # SM8 빈 태그 패턴
        commit(gx, "config/slices.toml", SLICES)
        commit(gx, "config/gates.toml", '[harness]\nclosed_tag = " "\n')
        rc, d, out = run(gx, "--json")
        case("N52 (SM8) closed_tag 가 공백 → 설정 오류 종료 2", rc == 2, out)
        # SM9 resume 상태에서 깨진 훅 입력
        rc, d, out = run(cq, "--hook", "claude", stdin="not json")
        case("N53 (SM9) resume 상태 · 훅 입력이 JSON 아님 → 막지 않음(출력 없음)", rc == 0 and "block" not in out, out)

        # ── r3 (AGY REVISE) 반영: H201-15 ~ 19 ──
        p3 = fresh("plan-r3")
        close_all(p3, "wo01", "wo02", "wo03", "wo10", "wo13")

        def plan3(text: str) -> tuple[int, dict, str]:
            commit(p3, "docs/PRODUCT.md", text)
            return run(p3, "--json")

        for dep in ("WO-10-WO-13", "WO-10 - 13", "WO-10 — WO-13", "WO-10 - WO-13", "WO-10 – WO-13", "WO-10 ～ 13"):
            rc, d, out = plan3("# P\n\n" + hdr + f"| 1 | WO-06 | f | {dep} | 예정 |\n")
            case(f"N54 (H201-15) 하이픈 범위 {dep!r} · 가운데 WO-11 미종료 → wait", rc == 10 and "WO-11" in str(d.get("reason")), out)
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-1~WO-x | 예정 |\n")
        case("N55 (H201-15) 의존 칸에 WO 가 있는데 ID 를 못 읽음 → 미결(wait)", rc == 10
             and "결정 대기" in str(d.get("reason")), out)
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-10 ~ WO-13 | 예정 |\n")
        case("N56 (H201-19 변이1) 범위 양끝 종료 · 가운데 WO-11 미종료 → wait", rc == 10 and "WO-11" in str(d.get("reason")), out)
        ex = hdr + "| 1 | WO-99 | 예시 | - | 예정 |\n"
        real = "\n" + hdr + "| 1 | WO-06 | f | WO-01 | 예정 |\n"
        rc, d, out = plan3("# P\n\n1. 작성 예시:\n\n    ```markdown\n" + "".join("    " + x + "\n" for x in ex.splitlines())
                           + "    ```\n")
        case("N57 (H201-16①) 목록 안 들여쓴 펜스 예시 표 → 무시(done)", rc == 11, out)
        rc, d, out = plan3("# P\n\n" + "".join("    " + x + "\n" for x in ex.splitlines()))
        case("N58 (H201-16①) 4 칸 들여쓰기 코드 블록 예시 표 → 무시(done)", rc == 11, out)
        rc, d, out = plan3("# P\n\n> ```\n> 상태: 초안\n> ```\n\n    상태: 초안\n" + real)
        case("N59 (H201-16②) 인용 펜스 · 들여쓰기 안 '상태: 초안' 예시 → 초안 아님 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n- ```\n  예시\n  ```\n" + real)
        case("N60 (H201-16③) 목록 첫 줄 펜스 → 실제 표를 삼키지 않음 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-H201 | 예정 |\n")
        case("N61 (H201-17①) 행 · slices 에 없는 WO-H201 은 아직 미종료 → wait", rc == 10 and "WO-H201" in str(d.get("reason")), out)
        tag(p3, "woh201-closed")
        rc, d, out = run(p3, "--json")
        case("N62 (H201-17①) 행 · slices 에 없는 완료 WO-H201 의존 → 충족 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        write_events(p3, [{"ts": e0, "kind": "human_wait_start", "wo": "WO-00", "stage": "H3"}])
        tag(p3, "wo00-closed")
        rc, d, out = run(p3, "--json")
        case("N63 (H201-17②) 정리된 완료 WO-00 의 남은 대기 → 막지 않음", rc == 0, out)
        write_events(p3, [])
        for a, b in (("완료", "예정"), ("취소", "예정"), ("예정", "완료")):
            rc, d, out = plan3("# P\n\n" + hdr + f"| 1 | WO-06 | f | WO-03 | {a} |\n\n## 변경\n\n" + hdr
                               + f"| 1 | WO-06 | f | WO-03 | {b} |\n")
            case(f"N64 (H201-18) 같은 ID {a} · {b} 두 행 → 미결 wait", rc == 10 and "결정 대기" in str(d.get("reason")), out)
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-03 | 예정 |\n\n## 변경\n\n" + hdr
                           + "| 1 | WO-06 | f | WO-09 | 예정 |\n")
        case("N65 (H201-19 변이2) 같은 ID 예정 두 행 · 의존 다름 → 미결 wait", rc == 10 and "결정 대기" in str(d.get("reason")), out)
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-03 | 예정 |\n\n## 변경\n\n" + hdr
                           + "| 1 | WO-06 | f | WO-03 | 보류 |\n")
        case("N66 (H201-19 변이3) 같은 ID 예정 · 보류 → 보류(done)", rc == 11, out)
        ws4 = fresh("hold-dup", SLICES)
        commit(ws4, "docs/PRODUCT.md", "# P\n\n" + hdr + "| 1 | WO-01 | a | - | 예정 |\n\n## 변경\n\n" + hdr
               + "| 1 | WO-01 | a | - | 보류 |\n")
        rc, d, out = run(ws4, "--json")
        case("N67 (H201-19 변이3) 선언된 WO-01 이 뒤 표에서 보류 → 시작하지 않음", d.get("target") != "WO-01", out)
        rc, d, out = plan3("# P\n\n```markdown\n```text\n" + ex + "```\n")
        case("N68 (H201-19 변이4) 펜스 안 '```text' 는 닫는 펜스 아님 → 예시 표 무시(done)", rc == 11, out)
        rc, d, out = plan3("# P\n\n**상태**: **초안**\n" + real)
        case("N69 (H201-19 변이5) '**상태**: **초안**' → 초안(done)", rc == 11, out)
        commit(gx, "config/gates.toml", '[harness]\nbase_tag = " "\n')
        rc, d, out = run(gx, "--json")
        case("N70 (H201-19 변이6) base_tag 공백 → 종료 2", rc == 2, out)
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-06 | \\` 기호 | WO-03 | 예정 `메모 |\n")
        case("N71 (H201-19 변이7) 이스케이프 백틱 · 안 닫힌 백틱 → 행 유지 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        tag(p3, "woa01-closed")
        tag(p3, "wob03-closed")
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-A01 ~ WO-B03 | 예정 |\n")
        case("N72 (H201-19 변이8 · r5 H201-23) 접두 다른 범위는 펼치지 않음 → 읽지 못한 범위 → 미결 wait", rc == 10
             and "결정 대기" in str(d.get("reason")), out)

        # ── r4 (AGY REVISE) 반영: H201-20 ~ 22 ──
        for dep in ("git worktree", "INV-NETWORK", "Cloudflare Workers", "framework"):
            rc, d, out = plan3("# P\n\n" + hdr + f"| 1 | WO-06 | 격리 실행 | {dep} | 예정 |\n")
            case(f"N73 (H201-20①) 의존 칸 {dep!r}(낱말 안 wo) → 미결 아님 → declare WO-06", rc == 0
                 and d.get("target") == "WO-06", out)
        for dep in ("WO-01~WO-x", "WO-01, WO-TBD", "WO-01, WO_04", "WO-01, WO 04", "WO-TBD"):
            rc, d, out = plan3("# P\n\n" + hdr + f"| 1 | WO-06 | f | {dep} | 예정 |\n")
            case(f"N74 (H201-20② · 변이2) 의존 {dep!r} 일부를 못 읽음 → 미결 wait", rc == 10
                 and "결정 대기" in str(d.get("reason")), out)
        rc, d, out = plan3("# P\n\n```markdown\n1. 출력 예시:\n\n    ```json\n    {\"decision\": \"resume\"}\n    ```\n```\n" + real)
        case("N75 (H201-21) 바깥 블록 안 들여쓴 예시 펜스가 바깥을 닫지 않음 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n```markdown\n> ```\n> 상태: 초안\n> ```\n```\n" + real)
        case("N76 (H201-21) 바깥 블록 안 인용 펜스 · 초안 예시 → 초안 아님 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n1. ```\n   예시\n   ```\n" + real)
        case("N77 (변이8) 번호 목록 첫 줄 펜스 → 실제 표를 삼키지 않음 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n" + "".join("\t" + x + "\n" for x in ex.splitlines()))
        case("N78 (변이4) 탭 들여쓰기 예시 표 → 무시(done)", rc == 11, out)
        rc, d, out = plan3("# P\n\n\t상태: 초안\n" + real)
        case("N79 (변이4) 탭 들여쓴 '상태: 초안' → 초안 아님 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n  - 상태: 초안\n" + real)
        case("N80 (변이5) 2 칸 들여쓴 '- 상태: 초안' → 초안(done)", rc == 11, out)
        rc, d, out = plan3("# P\n\n" + "".join("  " + x + "\n" for x in real.strip("\n").splitlines()))
        case("N81 (변이5) 2 칸 들여쓴 표 → 표 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-01 | a | - | 완료 |\n    | 2 | WO-99 | 예시 | - | 예정 |\n")
        case("N82 (변이6) 4 칸 들여쓴 줄에서 표가 끝남 → WO-99 무시(done)", rc == 11, out)
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-03 | 예정 |\n\n## 변경\n\n" + hdr
                           + "| 1 | WO-06 | f [결정 대기] | WO-03 | 예정 |\n")
        case("N83 (변이3) 같은 ID 뒤 행만 미결 → 미결 wait", rc == 10 and "결정 대기" in str(d.get("reason")), out)
        git(p3, "checkout", "-q", "-b", "side-h301")
        commit(p3, "src/h301.py", "h\n")
        tag(p3, "woh301-closed")
        git(p3, "checkout", "-q", "main")
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-06 | f | WO-H301 | 예정 |\n")
        case("N84 (변이1) 지연 조회 WO-H301 종료 태그가 main 밖 → 의존 미충족 wait", rc == 10
             and "WO-H301" in str(d.get("reason")), out)
        write_events(p3, [{"ts": e0, "kind": "human_wait_start", "wo": "WO-H301", "stage": "H3"}])
        rc, d, out = run(p3, "--json")
        case("N85 (변이1) 지연 조회 WO-H301 미병합 · 열린 대기 → wait", rc == 10, out)
        write_events(p3, [])

        # ── r5 (AGY REVISE) 반영: H201-23 ~ 25 ──
        for dep in ("WO-04-WO-02", "WO-A01-WO-B03", "WO-001-WO-300", "WO-03 ~ 02", "WO-01 ~ 300", "wo-04", "WO-01, wo-04"):
            rc, d, out = plan3("# P\n\n" + hdr + f"| 1 | WO-06 | f | {dep} | 예정 |\n")
            case(f"N86 (H201-23 · 변이7) 펼치지 않은 범위 · 소문자 {dep!r} → 미결 wait", rc == 10
                 and "결정 대기" in str(d.get("reason")), out)
        rc, d, out = plan3("# P\n\n" + hdr + "| 1 | WO-06 | f | two-step 확인 | 예정 |\n")
        case("N87 (변이8) 'two' 안의 wo → 미결 아님 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)
        nested = ("1. 작성 예시:\n\n    ```markdown\n    1. 출력 예시:\n\n        ```json\n        {\"d\": 1}\n        ```\n    ```\n")
        rc, d, out = plan3("# P\n\n" + nested + real)
        case("N88 (H201-24) 목록 안 블록 안 더 들여쓴 예시 펜스 → 바깥을 닫지 않음 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n- ```markdown\n  1. 출력 예시:\n\n      ```json\n      {\"d\": 1}\n      ```\n  ```\n" + real)
        case("N89 (H201-24) 글머리 첫 줄 블록 안 더 들여쓴 예시 펜스 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n10. ```\n    예시\n    ```\n" + real)
        case("N90 (변이②) 두 자리 번호 목록 펜스가 4 칸 닫는 펜스로 닫힘 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n```\n\t```\n```\n" + real)
        case("N91 (변이③) 블록 안 탭 들여쓴 펜스는 닫지 않음 → 뒤 ``` 가 닫음 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n```\n   ```\n" + real)
        case("N92 (변이④) 3 칸 들여쓴 닫는 펜스 → 닫힘 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n> ```markdown\n>     ```\n>     ex\n> ```\n" + real)
        case("N93 (변이④) 인용 안 블록의 들여쓴 예시 펜스 → 인용 블록이 닫힘 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n> ```\n> > ```\n> ```\n" + real)
        case("N94 (변이⑤) 인용 안 블록의 더 깊은 인용 펜스는 닫지 않음 → declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n```\n- ```\n```\n" + real)
        case("N95 (변이⑥) 블록 안 '- ```' 는 닫지 않음 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)

        # ── 리드 직접 수정(AGY 회차 종료 뒤): 안 닫힌 펜스는 그것을 담은 인용 · 목록 항목과 함께 끝난다 ──
        rc, d, out = plan3("# P\n\n> ```\n> 예시\n\n" + real)
        case("N96 인용 안 안 닫힌 펜스 → 인용이 끝나면 펜스도 끝 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n- ```\n  예시\n" + real)
        case("N97 목록 항목 안 안 닫힌 펜스 → 덜 들여쓴 표에서 끝 → declare WO-06", rc == 0 and d.get("target") == "WO-06", out)
        rc, d, out = plan3("# P\n\n- ```\n" + "".join("  " + x + "\n" for x in ex.splitlines()) + "\n  ```\n")
        case("N98 목록 항목 펜스 안 같은 열의 예시 표 → 펜스 안(done)", rc == 11, out)
        rc, d, out = plan3("# P\n\n```\n" + ex + "\n```\n")
        case("N99 최상위 펜스 안 0 칸 예시 표 · 빈 줄 → 펜스 안(done)", rc == 11, out)
        rc, d, out = plan3("# P\n\n1. 예시:\n\n    ```markdown\n   " + ex.splitlines()[0] + "\n    ```\n" + real)
        case("N100 들여쓴 펜스(열 4) 안 3 칸 줄은 블록을 끝내지 않음 → 닫힌 뒤 실제 표 declare WO-06", rc == 0
             and d.get("target") == "WO-06", out)
    finally:
        shutil.rmtree(base, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    for name, good, detail in results:
        print(("PASS " if good else "FAIL ") + name + ("" if good else f"  :: {detail}"))
    print(f"{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
