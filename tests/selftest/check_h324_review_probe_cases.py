"""WO-H324 자기 검사: review_run.py --probe — 검토자가 버릴 사본에서만 시험을 돌리고 고쳐 본다.

가짜 검토 도구로 검사한다(실제 모델을 부르지 않는다). 쓰기 자체를 막는 것은 Codex 샌드박스이고,
여기서는 감싸개가 사본을 갈라 주는지 · 원본 변경을 잡는지 · 근거를 남기고 치우는지를 본다.

사용: python tests/selftest/check_h324_review_probe_cases.py
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "adapters" / "tools" / "review_run.py"

FAKE = r"""
import json, os, subprocess, sys, time
args = sys.argv[1:]
cwd = os.getcwd()
def git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True).stdout.strip()
mode = os.environ.get("FAKE_MODE", "")
if args[0] == "sandbox":
    mode = ""
seen = {} if args[0] == "sandbox" else {"args": args, "cwd": cwd, "tmp": os.environ.get("TEMP"),
        "py_no_bytecode": os.environ.get("PYTHONDONTWRITEBYTECODE"),
        "prompt": sys.stdin.buffer.read().decode("utf-8"),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"), "head": git("rev-parse", "HEAD"), "remote": git("remote")}
if seen:
    open(os.environ["FAKE_SEEN"], "w", encoding="utf-8").write(json.dumps(seen))
if mode in ("edit", "sleep", "filter"):
    open("core.py", "w", encoding="utf-8").write("VALUE = 'wrong'\n")
    open("새 시험.py", "w", encoding="utf-8").write("assert True\n")
if mode == "filter":
    marker = os.environ["FAKE_MARKER"].replace(os.sep, "/")
    git("config", "filter.x.clean", f"touch '{marker}'; cat")
    open(".gitattributes", "w").write("*.py filter=x\n")
if args[0] == "sandbox":  # codex sandbox 흉내: 감싼 명령을 그대로 돌린다
    open(os.environ["FAKE_BOXED"], "a", encoding="utf-8").write(json.dumps(args) + "\n")
    sys.exit(subprocess.run(args[args.index("--") + 1:]).returncode)
if mode == "claude":
    p = subprocess.run([sys.executable, "../run.py", "PROBE_X=7", "python", "-c", "import os; print('X=' + os.environ['PROBE_X'], os.getcwd())"], capture_output=True, text=True)
    open("core.py", "w", encoding="utf-8").write("VALUE = 'wrong'\n")
    print(json.dumps({"type": "result", "result": p.stdout + "\n판정: PASS\n", "session_id": "c-1"}))
    sys.exit(0)
if mode == "agy":
    os.mkdir(".probe-run")
    open(".probe-run/1.cmd", "w", encoding="utf-8").write("PROBE_X=8 python -c 'import sys, os, core; print(\"X=\" + os.environ[\"PROBE_X\"], \"NO_PYC=\" + str(sys.dont_write_bytecode))'\n")
    for _ in range(200):
        if os.path.exists(".probe-run/1.out"):
            break
        time.sleep(0.1)
    print(open(".probe-run/1.out", encoding="utf-8").read() + "\n판정: PASS")
    sys.exit(0)
if mode == "nested":
    open("core.py", "w", encoding="utf-8").write("VALUE = 'wrong'\n")
    git("init", "-q", "scratch")
if mode == "ignored_nested":
    open("core.py", "w", encoding="utf-8").write("VALUE = 'wrong'\n")
    os.makedirs("reports", exist_ok=True)
    git("init", "-q", "reports")
    os.makedirs("__pycache__", exist_ok=True)
    git("init", "-q", "__pycache__")
if mode == "origin":
    open(os.path.join(os.environ["FAKE_ORIGIN"], "core.py"), "a").write("# touched\n")
if mode == "commit":  # 검토가 도는 동안 원본이 다음 커밋으로 넘어간다
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "next"],
                   cwd=os.environ["FAKE_ORIGIN"], check=True)
if mode == "quota":
    sys.stderr.write("ERROR: You've hit your usage limit. quota exceeded\n")
    sys.exit(1)
if mode == "sleep":
    time.sleep(30)
open(args[args.index("-o") + 1], "w", encoding="utf-8").write("## 결과\n\n판정: PASS\n")
"""


def main() -> int:
    failed = 0

    def check(name: str, ok: bool, detail: object = "") -> None:
        nonlocal failed
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f" — {str(detail)[-900:]}"))

    with tempfile.TemporaryDirectory(prefix="h324-", ignore_cleanup_errors=True) as td:
        tmp = Path(td).resolve()
        ws, temp = tmp / "ws", tmp / "temp"
        ws.mkdir()
        temp.mkdir()
        fake, prompt, cfg = tmp / "fake.py", tmp / "prompt.md", tmp / "agents.toml"
        fake.write_text(FAKE, encoding="utf-8")
        prompt.write_text("시험을 검토한다\n", encoding="utf-8")
        cfg.write_text("", encoding="utf-8")

        def git(*argv: str) -> str:
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv], cwd=ws,
                                  check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()

        git("init", "-q", "-b", "main")
        (ws / "core.py").write_text("VALUE = 'right'\n", encoding="utf-8", newline="\n")
        git("add", "core.py")
        git("commit", "-qm", "base")
        sha = git("rev-parse", "HEAD")

        def run(name: str, mode: str = "", *extra: str, agent: str = "codex", cap: int = 60, probe: bool = True,
                config: Path = cfg) -> tuple[int, str, dict, dict, Path]:
            out, seen = tmp / f"{name}.md", tmp / f"{name}.seen.json"
            env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
            env.update({"HARNESS_LIVE_DISABLE": "1", "FAKE_SEEN": str(seen), "FAKE_MODE": mode,
                   "FAKE_ORIGIN": str(ws), "FAKE_MARKER": str(tmp / "ran-filter"), "FAKE_BOXED": str(tmp / "boxed.jsonl"), "PYTHONUTF8": "1",
                   "TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp)})
            p = subprocess.run([sys.executable, str(TOOL), "--agent", agent, "--prompt-file", str(prompt), "--out", str(out),
                                "--cwd", str(ws), "--model", "fake-model", "--bin", str(fake), "--cap-seconds", str(cap),
                                "--agents-config", str(config), *(["--probe", "--sandbox-bin", str(fake)] if probe else []), *extra],
                               capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
            st = Path(str(out) + ".status.json")
            return (p.returncode, p.stdout + p.stderr, json.loads(st.read_text(encoding="utf-8")) if st.exists() else {},
                    json.loads(seen.read_text(encoding="utf-8")) if seen.exists() else {}, Path(str(out) + ".probe.patch"))

        code, log, st, seen, patch = run("edit-tests-r1", "edit")
        where = Path(seen["cwd"]).resolve()
        check("P01 검토자는 검토할 커밋의 사본에서, 원격 없는 probe 브랜치로 돈다",
              code == 0 and where != ws and ws not in where.parents and seen["head"] == sha
              and seen["branch"].startswith("probe/") and seen["remote"] == "", (log, seen.get("cwd"), seen.get("branch")))
        i = seen["args"].index("-s")
        check("P02 쓰기는 사본으로 한정하고 네트워크 · 추가 쓰기 폴더를 끈다",
              seen["args"][i + 1] == "workspace-write" and seen["args"].count("-s") == 1
              and Path(seen["args"][seen["args"].index("-C") + 1]).resolve() == where
              and "sandbox_workspace_write.network_access=false" in seen["args"]
              and "sandbox_workspace_write.writable_roots=[]" in seen["args"]
              and seen.get("py_no_bytecode") == "1"
              and Path(seen["tmp"]).resolve().parent == where.parent, seen)
        check("P03 사본에서 고쳐도 원본은 그대로이고 판정은 원래 커밋에 대한 것이다",
              (ws / "core.py").read_text(encoding="utf-8") == "VALUE = 'right'\n" and git("status", "--porcelain") == ""
              and git("branch", "--list", "probe/*") == "" and st["verdict"] == "PASS" and st["head_sha"] == sha, st)
        text = patch.read_text(encoding="utf-8") if patch.exists() else ""
        check("P04 바꾼 내용이 근거로 남는다(새 파일 포함)",
              "VALUE = 'wrong'" in text and "assert True" in text
              and sorted(st["probe"]["changed"]) == ["core.py", "새 시험.py"], st.get("probe"))
        check("P05 끝나면 사본을 지운다", not where.exists() and not list(temp.glob("harness-probe-*")), list(temp.iterdir()))

        code, log, st, _, patch = run("clean-tests-r1")
        check("P06 바꾼 것이 없으면 빈 근거 파일을 만들지 않는다", code == 0 and st["probe"]["changed"] == [] and not patch.exists(), log)

        code, log, st, _, _ = run("filter-tests-r1", "filter")
        check("P07 검토자가 바꾼 git 설정의 명령을 감싸개가 실행하지 않는다", code == 0 and not (tmp / "ran-filter").exists(), log)

        code, log, st, _, patch = run("nested-tests-r1", "nested")
        check("P15 시험이 사본 안에 Git 저장소를 만들어도 바꾼 내용이 근거로 남는다",
              code == 0 and st["probe"]["changed"] == ["core.py"] and "scratch" in (st["probe"]["left_out"] or []) and patch.exists(), (log, st.get("probe")))

        # P18: .gitignore 된 경로(__pycache__, reports)가 _probe_left_out 에 잡혀도 git add -A 가 실패하지 않는다
        (ws / ".gitignore").write_text("__pycache__/\nreports/\n", encoding="utf-8", newline="\n")
        (ws / "reports").mkdir(exist_ok=True)
        (ws / "reports" / ".gitkeep").write_text("", encoding="utf-8", newline="\n")
        git("add", "-f", ".gitignore", "reports/.gitkeep")
        git("commit", "-qm", "ignore reports and pycache with tracked gitkeep")
        code, log, st, _, patch = run("ignored-nested-tests-r1", "ignored_nested")
        check("P18 .gitignore 된 제외 후보(추적 파일 포함 reports · __pycache__)가 있어도 근거 저장이 성공한다",
              code == 0 and st["valid"] is True and st["verdict"] == "PASS" and st["probe"]["error"] is None
              and st["probe"]["changed"] == ["core.py"] and not (st["probe"]["left_out"] or []) and patch.exists(),
              (log, st.get("probe")))
        git("reset", "--hard", sha)
        git("clean", "-fdx", "-e", "core.py")

        code, log, st, _, _ = run("slow-tests-r1", "sleep", cap=4)
        check("P08 상한을 넘겨도 근거를 남기고 사본을 지운다",
              code == 3 and "core.py" in (st["probe"]["changed"] or []) and not list(temp.glob("harness-probe-*")), log)

        code, log, _, seen, _ = run("plain-tests-r1", probe=False)
        check("P09 --probe 가 없으면 전처럼 원본에서 읽기 전용이다",
              code == 0 and Path(seen["cwd"]).resolve() == ws and seen["args"][seen["args"].index("-s") + 1] == "read-only"
              and "버릴 사본" not in seen["prompt"], (log, seen.get("args")))

        chain = tmp / "chain.toml"
        chain.write_text('[agents.codex]\nmodel = "fake-model"\nfallback = ["codex:other-model"]\n', encoding="utf-8")
        code, log, _, _, _ = run("quota-tests-r1", "quota", config=chain)
        sub = Path(str(tmp / "quota-tests-r1fba.md") + ".status.json")
        doc = json.loads(sub.read_text(encoding="utf-8")) if sub.exists() else {}
        check("P10 한도로 다른 Codex 모델이 이어받아도 사본에서 돌고 모두 지운다",
              bool(doc.get("probe")) and not list(temp.glob("harness-probe-*")), log)
        # 다른 도구로 넘어가는 길은 명령만 본다. 실제로 띄우면 설치된 CLI 를 부른다
        chain.write_text('[agents.codex]\nfallback = ["claude:other-model"]\n', encoding="utf-8")
        sys.path.insert(0, str(TOOL.parent))
        import review_run as rr
        hm = rr._load_models_lib()
        args = argparse.Namespace(agent="codex", model="m", bin="", out=str(tmp / "x-r1.md"), cwd=ws, cap_seconds=60, deny_read=[],
                                  fallback_ok=True, fallback_depth=0, sandbox_bin="", doc_audit=[], prompt_file=str(prompt), gate_report="",
                                  diff_base="", archive_prompt="", prev_status=None, agents_config="", scope="", probe=True)
        with mock.patch.object(rr.subprocess, "run", return_value=mock.Mock(returncode=0)) as sent:
            rr._quota_fallback({"hm": hm, "args": args, "cfg": hm.load_config(chain), "config_agent": "codex", "sandbox_bin": "box"}, 1)
        child = sent.call_args.args[0]
        check("P11 다른 도구가 이어받아도 사본에서 돌려 보고, 가두는 도구를 넘겨준다",
              child[child.index("--agent") + 1] == "claude" and "--probe" in child and child[child.index("--sandbox-bin") + 1] == "box", child)

        code, log, st, seen, patch = run("claude-tests-r1", "claude", agent="claude")
        a = seen["args"]
        said = (tmp / "claude-tests-r1.md").read_text(encoding="utf-8") if code == 0 else ""
        check("P12 Claude 는 사본 안 고치기와 실행기 하나만 허용되고, 명령은 샌드박스를 거친다",
              code == 0 and a[a.index("--allowedTools") + 1].endswith("Edit(./**),Write(./**),Bash(python ../run.py *)")
              and "X=7" in said and str(Path(seen["cwd"])) in said and "network_access=false" in (tmp / "boxed.jsonl").read_text(encoding="utf-8")
              and st["probe"]["changed"] == ["core.py"] and (ws / "core.py").read_text(encoding="utf-8") == "VALUE = 'right'\n", (log, a, said))
        boxed = len((tmp / "boxed.jsonl").read_text(encoding="utf-8").splitlines())
        code, log, st, seen, patch = run("agy-tests-r1", "agy", agent="agy")
        said = (tmp / "agy-tests-r1.md").read_text(encoding="utf-8") if code == 0 else ""
        kept = tmp / "agy-tests-r1.md.probe.log"
        check("P17 AGY 는 파일로 적은 명령의 결과를 받고, 명령 기록은 코드 변경과 따로 남는다",
              code == 0 and "X=8" in said and "NO_PYC=True" in said and "[exit 0]" in said
              and len((tmp / "boxed.jsonl").read_text(encoding="utf-8").splitlines()) == boxed + 1
              and st["probe"]["changed"] == [] and "PROBE_X=8" in kept.read_text(encoding="utf-8"), (log, said, st.get("probe")))

        code, log, st, _, _ = run("commit-tests-r1", "commit")
        check("P16 도중에 원본 커밋이 넘어가면 판정을 쓰지 않는다", code == 1 and st["verdict"] is None and st["head_sha"] == sha, log)

        code, log, st, _, _ = run("origin-tests-r1", "origin")
        check("P13 사본을 쓰더라도 원본이 바뀌면 판정을 쓰지 않는다", code == 1 and st["verdict"] is None and st["changed"] == ["core.py"], log)
        code, log, _, seen, _ = run("dirty-tests-r1")
        check("P14 커밋하지 않은 변경이 있으면 시작하지 않는다", code == 2 and not seen and not list(temp.glob("harness-probe-*")), log)

        for p in tmp.rglob("*"):  # Windows 의 읽기 전용 git 객체
            if p.is_file() and not p.is_symlink():
                p.chmod(p.stat().st_mode | stat.S_IWRITE)
    print(f"\n실패 {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
