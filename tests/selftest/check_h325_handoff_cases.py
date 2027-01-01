"""WO-H325 자기 검사: 인계 도구 adapters/tools/handoff.py — 사실과 사용자의 말을 모으고, 받은 뒤 바뀐 것을 알린다.

사용: python tests/selftest/check_h325_handoff_cases.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "adapters" / "tools"))
from _common import make_project  # noqa: E402
from _common import git  # noqa: E402

TOOL = ROOT / "adapters" / "tools" / "handoff.py"
NOW = datetime.now(timezone.utc)


def at(minutes_ago: int) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def claude_row(ts: str, text: object, **extra: object) -> dict:
    return {"type": "user", "timestamp": ts, "entrypoint": "claude-desktop", "message": {"role": "user", "content": text}, **extra}


def codex_rows(cwd: Path, sid: str, source: object, said: list[tuple[str, str]]) -> list[dict]:
    return [{"type": "session_meta", "payload": {"id": sid, "cwd": str(cwd), "source": source}},
            *({"timestamp": ts, "type": "response_item", "payload": {"role": "user", "content": [{"type": "input_text", "text": t}]}} for ts, t in said)]


def main() -> int:
    failed = 0

    def check(name: str, ok: bool, detail: object = "") -> None:
        nonlocal failed
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f" — {str(detail)[-1500:]}"))

    with tempfile.TemporaryDirectory(prefix="h325-", ignore_cleanup_errors=True) as td:
        base = Path(td).resolve()
        home = base / "home"
        home.mkdir()
        repo = make_project(base, "proj")
        (repo / "config").mkdir(exist_ok=True)
        (repo / "config" / "slices.toml").write_text('[slice.WO-07]\ntitle = "표지 저장"\nfiles = ["src/a.py"]\ntests = ["tests/test_a.py"]\nrisk = "low"\n'
                                                  '[slice.WO-03]\ntitle = "옛 화면"\nfiles = ["src/b.py"]\ntests = ["tests/test_b.py"]\nrisk = "low"\n', encoding="utf-8")
        (repo / "config" / "assignments.toml").write_text('[slice.WO-07]\nstatus = "open"\nadversary = "codex"\n[slice.WO-03]\nstatus = "open"\n', encoding="utf-8")
        ledger = repo / "reports" / "events.jsonl"
        jsonl(ledger, [{"ts": at(60 * 24 * 5), "kind": "review_run", "wo": "WO-03", "scope": "impl", "round": 3, "contract_defects": 8, "reviewer": "codex"},
                       {"ts": at(50), "kind": "review_run", "wo": "WO-07", "scope": "tests", "round": 2, "contract_defects": 1, "reviewer": "codex"},
                       {"ts": at(40), "kind": "human_wait_start", "wo": "WO-07", "stage": "DEC"}])
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "setup")
        git(repo, "branch", "-M", "main")
        side = base / "proj-side"
        git(repo, "worktree", "add", "-q", "-b", "slice/WO-07", str(side))
        (side / "한글 파일.txt").write_text("x", encoding="utf-8")
        # 원장 기록이 아직 없는 새 일감(설명이 붙은 가지, 제목은 그 작업 폴더에만), 닫힌 옛 일감과 아직 등록 전인 일감의 대기
        for name, extra in (("slices", '[slice.WO-08]\ntitle = "새 기능"\nfiles = ["src/c.py"]\ntests = ["tests/test_c.py"]\nrisk = "low"\n'), ("assignments", '[slice.WO-08]\n[slice.WO-01]\nstatus = "closed"\n')):
            f = side / "config" / f"{name}.toml"
            f.write_text(f.read_text(encoding="utf-8") + extra, encoding="utf-8")
        git(side, "add", "config")
        git(side, "commit", "-qm", "새 일감 등록")
        with open(ledger, "a", encoding="utf-8") as fh:
            for wo in ("WO-01", "WO-43"):
                fh.write(json.dumps({"ts": at(9000), "kind": "human_wait_start", "wo": wo, "stage": "DEC"}) + "\n")
        ledger_before = ledger.read_bytes()
        import review_run
        looked = review_run.snapshot(repo), review_run.snapshot(side)

        def run(*args: str, root: Path = repo) -> tuple[int, str]:
            env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONUTF8": "1", "HARNESS_LIVE_DIR": str(base / "live")}
            extra = [] if "--root" in args else ["--root", str(root)]
            p = subprocess.run([sys.executable, "-B", str(TOOL), args[0], *extra, *args[1:]], capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
            return p.returncode, p.stdout + p.stderr

        def newest() -> Path:
            return max((p for p in (home / ".agent-harness" / "handoff").glob("proj-*/*.md") if not p.stem.endswith("-words")), key=lambda p: p.stat().st_mtime_ns)

        code, log = run("make")
        doc = newest().read_text(encoding="utf-8") if code == 0 else ""
        check("H01 대화 기록이 없어도 저장소의 사실로 인계 글을 만든다", code == 0 and doc.count("<앞 리드가 채운다: ") == 4 and "대화 기록을 찾지 못했다" in doc, log)
        check("H02 진행 중인 일감의 단계 · 마지막 검토 · 사용자 대기를 담는다",
              "표지 저장" in doc and "시험 2회차 · codex · 남은 결함 1" in doc and "- WO-07 DEC" in doc, doc)
        check("H20 역할 배정은 지시가 아니라 지난 기록으로 적는다", "역할은 다시 정한다" in doc, doc)
        going, _, paused = doc.partition("이틀 넘게 멈춘 일감")
        check("H14 오래 멈춘 일감은 진행 중과 나누고 다음 명령을 권하지 않는다", "옛 화면" not in going and "옛 화면" in paused and "--wo WO-03" not in doc, doc)
        check("H03 다른 작업 폴더의 저장 안 된 변경을 보여 준다", "`slice/WO-07`" in doc and "`한글 파일.txt`" in doc, doc)
        check("H04 작업 폴더를 하나도 바꾸지 않는다(돌고 있는 검토의 지문이 그대로다)",
              ledger.read_bytes() == ledger_before and (review_run.snapshot(repo), review_run.snapshot(side)) == looked, log)
        check("H15 기록이 없는 새 일감을 멈춘 일감으로 적지 않는다", "새 기능" in going, doc)
        check("H16 닫힌 일감의 옛 대기는 빼고, 등록 전인 일감의 대기는 남긴다", "WO-01 DEC" not in doc and "- WO-43 DEC" in doc, doc)
        code, log = run("check", str(newest()))
        check("H05 바뀐 것이 없으면 없다고 하고, 비워 둔 칸은 알린다", code == 0 and "바뀐 것 없음" in log and "4개" in log and "표지 저장" in log, log)
        codes = [run("make")[0] for _ in range(2)]
        check("H17 잇달아 만들어도 앞의 글을 덮거나 죽지 않는다", codes == [0, 0] and len(list((home / ".agent-harness" / "handoff").glob("proj-*/*.json"))) == 3, codes)

        slug = "".join(c if c.isascii() and c.isalnum() else "-" for c in str(repo))
        cdir = home / ".claude" / "projects" / slug
        jsonl(cdir / "main-session.jsonl", [
            claude_row(at(30), "디자인은 고서 느낌을 빼자"),
            claude_row(at(29), [{"type": "tool_result", "content": "도구 결과"}], toolUseResult={"x": 1}),
            claude_row(at(28), "하위 에이전트 지시", isSidechain=True),
            claude_row(at(27), "자동 알림", origin={"kind": "task-notification"}),
            claude_row(at(26), "This session is being continued from a previous conversation"),
            claude_row(at(20), "비밀번호는 hunter2-xyz 이고 키는 " + "sk-" + "abcdefghijklmnop1234 야. <pasted_content id=\"a\">" + "가" * 900 + "</pasted_content> 이걸 봐<system-reminder>숨은 글</system-reminder>"),
        ])
        jsonl(cdir / "review.jsonl", [claude_row(at(1), "검토해라", entrypoint="sdk-cli")])
        jsonl(cdir / "app-print.jsonl", [claude_row(at(1), "앱에서 도구로 부른 검토", turnOrigin="sdk", promptSource="sdk")])
        day = home / ".codex" / "sessions" / "2026" / "12" / "30"
        jsonl(day / "a.jsonl", codex_rows(repo, "codex-lead", "vscode", [(at(60), "<environment_context>x</environment_context>"), (at(59), "추천 기능은 나중에")]))
        jsonl(day / "b.jsonl", codex_rows(repo, "codex-review", "exec", [(at(2), "독립 검토")]))
        jsonl(day / "c.jsonl", codex_rows(repo, "codex-sub", {"subagent": {}}, [(at(2), "하위 작업")]))
        jsonl(day / "d.jsonl", codex_rows(base / "proj-other", "codex-elsewhere", "vscode", [(at(2), "다른 프로젝트")]))
        code, log = run("make")
        doc = newest().read_text(encoding="utf-8")
        words = newest().with_name(newest().stem + "-words.md").read_text(encoding="utf-8")
        check("H06 사용자가 직접 한 말만 담는다", "> 디자인은 고서 느낌을 빼자" in doc and "claude 세션 main-session 에서 2개" in log
              and not any(x in doc + words for x in ("도구 결과", "하위 에이전트", "자동 알림", "being continued", "숨은 글")), log + doc)
        check("H07 비밀 값을 가리고 붙여 넣은 긴 글은 줄인다", "hunter2" not in doc + words and "sk-abc" not in doc + words and "가" * 300 not in words and "이걸 봐" in words, words)
        check("H08 자동으로 부른 검토와 다른 프로젝트의 세션은 세지 않는다",
              "codex-lead" in log and not any(x in log for x in ("codex-review", "codex-sub", "codex-elsewhere", "review 에서", "app-print")), log)
        code, log = run("make", "--session", "codex:codex-lead", root=side)
        check("H09 넘길 세션을 고를 수 있고, 어느 작업 폴더에서 불러도 주 폴더에 모인다",
              code == 0 and "> 추천 기능은 나중에" in newest().read_text(encoding="utf-8"), log)
        code, log = run("make", "--session", "없는세션")
        check("H10 없는 세션이면 만들지 않고 있는 것을 알려 준다", code == 2 and "codex-lead" in log, log)

        agy = home / ".gemini" / "antigravity"
        agy.mkdir(parents=True)
        con = sqlite3.connect(agy / "conversation_summaries.db")
        con.execute("create table conversation_summaries (conversation_id text, workspace_uris text, source text, nesting_depth integer, last_modified_time text)")
        stamp = NOW.strftime("%Y-%m-%d %H:%M:%S.0+00:00")
        for cid, src, depth in (("agy-lead", "", 0), ("agy-print", "CORTEX_TRAJECTORY_SOURCE_CLI", 0), ("agy-sub", "", 1)):
            con.execute("insert into conversation_summaries values (?,?,?,?,?)", (cid, json.dumps([side.as_uri()]), src, depth, stamp))
            jsonl(agy / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl",
                  [{"type": "USER_INPUT", "created_at": at(1), "content": f"<USER_REQUEST>\n{cid} 의 말\n</USER_REQUEST>\n<ADDITIONAL_METADATA>시각</ADDITIONAL_METADATA>"}])
        con.commit()
        con.close()
        code, log = run("make")
        doc = newest().read_text(encoding="utf-8")
        check("H11 AGY 에서도 사용자와 대화한 세션만 고른다", "> agy-lead 의 말" in doc and "ADDITIONAL" not in doc and "agy-print" not in log and "agy-sub" not in log, log + doc)

        made = newest()
        (side / "한글 파일.txt").unlink()
        (side / "new.txt").write_text("y", encoding="utf-8")
        git(side, "add", "-A")
        git(side, "commit", "-qm", "다음 걸음")
        code, log = run("check", str(made))
        check("H12 받은 뒤 생긴 커밋과 정리된 변경을 알려 준다", code == 10 and "다음 걸음" in log and "1개 → 0개" in log, log)
        jsonl(cdir / "main-session.jsonl", [claude_row(at(30), "예전 말"), claude_row(at(-5), "역시 표지는 파란색으로")])
        code, log = run("check")
        check("H18 인계 글을 말하지 않아도 이 저장소의 최근 것을 찾고, 그 뒤 사용자가 한 말을 보여 준다",
              code == 10 and str(made) in log and "역시 표지는 파란색으로" in log and "예전 말" not in log.split("─" * 40)[0], log)
        other = make_project(base, "empty")
        code, log = run("check", "--root", str(other))
        check("H19 다른 저장소의 인계 글을 가져오지 않는다", code == 2 and "인계 글이 없다" in log, log)
        old = json.loads(made.with_suffix(".json").read_text(encoding="utf-8"))
        for t in old["facts"]["trees"]:
            t["head"] = git(Path(t["path"]), "rev-parse", "HEAD")[:7]
        old["facts"]["main_sha"] = git(repo, "rev-parse", "main")[:9]
        short = made.with_name("20200101-000000.md")
        short.write_text("글", encoding="utf-8")
        short.with_suffix(".json").write_text(json.dumps(old), encoding="utf-8")
        code, log = run("check", str(short))
        check("H21 같은 커밋을 줄인 길이만 다르다고 새 커밋으로 알리지 않는다", "새 커밋" not in log, log)
        blocked = home / ".agent-harness" / "handoff"
        blocked.rename(blocked.with_name("away"))
        blocked.write_text("쓸 수 없는 자리", encoding="utf-8")
        code, log = run("make", root=side)
        inside = list((side / "reports" / "handoff").glob("*.md"))
        code2, log2 = run("check")
        check("H22 저장소 밖에 못 쓰면 작업 폴더에 쓰고, 다른 작업 폴더에서도 찾는다",
              code == 0 and len(inside) == 2 and git(side, "status", "--porcelain") == "" and str(side) in log2.splitlines()[0], log + log2)
        plain = base / "plain"
        plain.mkdir()
        code, log = run("make", root=plain)
        check("H23 git 으로 읽지 못하면 빈 인계 글을 만들지 않고 까닭을 말한다", code == 2 and "저장소를 읽지 못해" in log and not (plain / "reports").exists(), log)
        code, log = run("check", str(base / "none.md"))
        check("H13 인계 글이 없으면 알기 쉽게 끝난다", code == 2 and "Traceback" not in log, log)

        # H-2 회귀: assignments.toml 없는 build_first 저장소 + HARNESS_LANG=en 혼용 방지
        bf = make_project(base, "bfproj")
        (bf / "config").mkdir(exist_ok=True)
        (bf / "config" / "gates.toml").write_text('[harness]\nflow = "build_first"\nadapter = "python"\n', encoding="utf-8")
        (bf / "config" / "slices.toml").write_text(
            '[slice.WO-10]\ntitle = "진행 중인 새 일감"\nfiles = ["src/a.py"]\nrisk = "low"\n'
            '[slice.WO-11]\ntitle = "끝난 일감"\nfiles = ["src/b.py"]\nrisk = "low"\n',
            encoding="utf-8",
        )
        (bf / "reports").mkdir(exist_ok=True)
        git(bf, "add", "-A")
        git(bf, "commit", "-qm", "bf init")
        git(bf, "branch", "-M", "main")
        bf_sha = git(bf, "rev-parse", "HEAD")
        jsonl(bf / "reports" / "events.jsonl", [{"ts": at(10), "kind": "flow", "step": "start", "wo": "WO-10", "slice": "WO-10", "sha": bf_sha}])
        git(bf, "add", "reports/events.jsonl")
        git(bf, "commit", "-qm", "bf start")
        git(bf, "tag", "-a", "wo11-closed", "-m", "done")
        env_en = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONUTF8": "1", "HARNESS_LIVE_DIR": str(base / "live"), "HARNESS_LANG": "en"}
        p_bf = subprocess.run([sys.executable, "-B", str(TOOL), "make", "--root", str(bf)], capture_output=True, text=True, encoding="utf-8", env=env_en, timeout=120)
        bf_path = next((Path(ln.split(": ", 1)[1].strip()) for ln in p_bf.stdout.splitlines() if ln.startswith("인계 글: ")), None)
        bf_doc = bf_path.read_text(encoding="utf-8") if (p_bf.returncode == 0 and bf_path and bf_path.is_file()) else ""
        check("H24 assignments.toml 없는 build_first 일감을 모으고 닫힌 태그와 영문 혼용을 막는다",
              p_bf.returncode == 0 and "진행 중인 새 일감" in bf_doc and "끝난 일감" not in bf_doc
              and "Commit implementation and key tests" not in bf_doc and "Ready to close" not in bf_doc, p_bf.stdout + p_bf.stderr + bf_doc)

    print(f"\n실패 {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
