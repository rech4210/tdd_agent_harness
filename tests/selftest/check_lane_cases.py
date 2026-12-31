"""하네스 자기 검사: lane 관리 스크립트 동작 스모크 (WO-H119 K4 · WO-H190 축소).

계약: scripts/lane.py (비공개 도구 — 공개본에는 없으므로 SKIP). 정본: dev/SPEC-h119-k4-lane-helper.md.
사례: start 정상 · 거부, list 읽기 전용, check-name, next 정상 · 거부. 규칙 ack 는 HD-120 으로 폐지.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
TOOL = ROOT / "scripts" / "lane.py"
CLAIMS = "dev/LANE-CLAIMS.md"

CLAIMS_HEAD = """# lane 일감 선점 기록

HD-85 · HD-88.

| 일감 | lane · 리드 | WO | 브랜치 | 집은 시각 | 상태 |
|:---|:---|:---|:---|:---|:---|
| F3 | A · AGY | WO-H116 | lane-a/h116-f3 | 2026-11-06 | 진행 |
| K5 | agy2 · AGY | WO-H117 | lane-agy2/h117-k5 | 2026-11-06 | 병합 ef7e42d |
"""


def sh(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return sh(cwd, "git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args)


def tool(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return sh(cwd, PY, str(TOOL), "--root", str(cwd), *args)


def hash_dir(dir_path: Path) -> dict[str, str]:
    table: dict[str, str] = {}
    for root, dirs, files in os.walk(dir_path):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            p = Path(root) / f
            rel = p.relative_to(dir_path).as_posix()
            try:
                table[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
            except Exception:
                pass
    return table


def make_repo(base: Path, name: str) -> Path:
    r = base / name
    r.mkdir(parents=True, exist_ok=True)
    git(r, "init", "-q", "-b", "main")
    (r / "README.md").write_text("test repo\n", encoding="utf-8")
    dev_dir = r / "dev"
    dev_dir.mkdir(parents=True, exist_ok=True)
    for n in ("RULES.md", "START-HERE.md", "DECISIONS.md"):
        (dev_dir / n).write_text("# x\n", encoding="utf-8")
    (r / CLAIMS).write_text(CLAIMS_HEAD, encoding="utf-8", newline="\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "init")
    return r


def main() -> int:
    if not TOOL.is_file():
        print("SKIP scripts/lane.py 없음(하네스 개발 저장소 전용)")
        return 0

    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, bool(good), detail.replace("\n", " | ")[:300]))

    def out(p: subprocess.CompletedProcess[str]) -> str:
        return f"rc={p.returncode} stdout={p.stdout.strip()} stderr={p.stderr.strip()}"

    base = Path(tempfile.mkdtemp(prefix="lane-test-"))
    try:
        r = make_repo(base, "r_main")
        wt = r.parent / "agent-harness-lane-agy9"

        # L01: start 정상 — worktree · 브랜치 · 초안 행 · 읽을 목록 (ack 파일은 만들지 않는다)
        p = tool(r, "start", "agy9", "WO-H200", "test-k4")
        branch = git(wt, "branch", "--show-current").stdout.strip()
        case("L01 start 정상: worktree · 브랜치 · 초안 행 · 읽을 목록",
             p.returncode == 0 and wt.is_dir() and branch == "lane-agy9/h200-test-k4"
             and "| test-k4 | agy9 · AGY | WO-H200 | lane-agy9/h200-test-k4 |" in p.stdout
             and "dev/RULES.md" in p.stdout, out(p))

        # L02: start 형식 · 중복 거부 (lane-id · WO · worktree · 브랜치 · 원장 브랜치)
        (r.parent / "agent-harness-lane-codex3").mkdir(exist_ok=True)
        git(r, "branch", "lane-claude2/h203-dup-branch")
        bad = [
            tool(r, "start", "agy0", "WO-H201", "bad-id"),
            tool(r, "start", "codex2", "H201", "bad-wo"),
            tool(r, "start", "codex3", "WO-H202", "dup-wt"),
            tool(r, "start", "claude2", "WO-H203", "dup-branch"),
            tool(r, "start", "agy2", "WO-H117", "k5"),
        ]
        case("L02 start 형식 오류 · worktree/브랜치/원장 중복 거부", all(x.returncode != 0 for x in bad), " // ".join(out(x) for x in bad))

        # L03: list 읽기 전용 + 앞/뒤 · 병합 · 원장 상태 + 작업 큐 요약 자리
        git(wt, "commit", "--allow-empty", "-m", "unmerged work")
        before = hash_dir(r)
        pl = tool(r, "list")
        case("L03 list 읽기 전용, 앞/뒤 · 병합 표기, 작업 큐 요약",
             pl.returncode == 0 and before == hash_dir(r) and "+1/-0 | 미병합" in pl.stdout
             and "+0/-0 | 병합" in pl.stdout and "## 작업 큐 요약" in pl.stdout, out(pl))

        # L04: check-name 통과 · 거부 · 중복
        ok = [tool(r, "check-name", n) for n in ("lane-agy1/h117-k5", "agent-harness-lane-agy1", "agy1")]
        no = [tool(r, "check-name", n) for n in ("lane-a/h117-k5", "invalid_name!!", "lane-claude2/h203-dup-branch")]
        case("L04 check-name 규격 통과 · 잘못된 이름과 기존 브랜치 거부",
             all(x.returncode == 0 for x in ok) and all(x.returncode != 0 for x in no), " // ".join(out(x) for x in ok + no))

        # L05: next — 인자 오류 · lane 불일치 · dirty · 진행 선점 잔존 거부, 정상 전환
        r2 = make_repo(base, "repo_next")
        tool(r2, "start", "agy1", "WO-H101", "init-task")
        wt2 = base / "agent-harness-lane-agy1"
        def nx(lane: str, wo: str, kw: str) -> subprocess.CompletedProcess[str]:
            return sh(wt2, PY, str(TOOL), "next", lane, wo, kw)
        rej = [nx("bad_lane", "WO-H102", "t"), nx("agy1", "H102", "t"), nx("agy1", "WO-H102", "BAD_KW"), nx("agy2", "WO-H102", "t")]
        (wt2 / "dirty.txt").write_text("x\n", encoding="utf-8")
        rej.append(nx("agy1", "WO-H102", "t"))
        (wt2 / "dirty.txt").unlink()
        claims2 = r2 / CLAIMS
        orig = claims2.read_text(encoding="utf-8")
        claims2.write_text(orig + "| t | agy1 · AGY | WO-H101 | lane-agy1/h101-init-task | 2026-11-07 | 진행 |\n", encoding="utf-8")
        git(r2, "add", "-A"); git(r2, "commit", "-qm", "active claim")
        rej.append(nx("agy1", "WO-H102", "t"))
        claims2.write_text(orig + "| t | agy1 · AGY | WO-H101 | lane-agy1/h101-init-task | 2026-11-07 | 병합 1234567 |\n", encoding="utf-8")
        git(r2, "add", "-A"); git(r2, "commit", "-qm", "closed claim")
        pn = nx("agy1", "WO-H102", "next-task")
        cur = git(wt2, "branch", "--show-current").stdout.strip()
        case("L05 next 거부(인자 · lane 불일치 · dirty · 진행 선점) 후 정상 전환",
             all(x.returncode != 0 for x in rej) and pn.returncode == 0 and cur == "lane-agy1/h102-next-task"
             and "선점 초안 행" in pn.stdout, " // ".join(out(x) for x in rej) + out(pn))

        # L06: list 작업 큐 요약 — 표와 진행 선점 일치
        (r2 / "dev" / "PLAN-harness-reinforcement-20261105.md").write_text(
            "# Current Plan\n\n## 8. 작업 큐\n\n"
            "| ID | 상태 | 의존 | 쓰는 파일 | 적합 계열 | 명세 앵커 |\n"
            "|:---|:---|:---|:---|:---|:---|\n"
            "| Q1 | pickable | — | `scripts/a.py` | codex, agy | 앵커 Q1 |\n"
            "| Q2 | blocked | Q1 | `scripts/b.py` | claude | 앵커 Q2 |\n", encoding="utf-8")
        claims2.write_text(orig + "| Q1 | agy1 · AGY | WO-H106 | lane-agy1/h106-q1 | 2026-11-11 | 진행 |\n", encoding="utf-8")
        pq = tool(r2, "list")
        case("L06 list 작업 큐 요약(상태 집계 · pickable · 진행 선점)",
             pq.returncode == 0 and "pickable 1 · blocked 1" in pq.stdout and "Q1 (codex, agy)" in pq.stdout
             and "Q1 (agy1 · AGY)" in pq.stdout, out(pq))

        # --- WO-H279: scripts/lane.py run ---
        fake_home = base / "fake_home"
        fake_home.mkdir(parents=True, exist_ok=True)
        sys.path.insert(0, str(ROOT / "harness"))
        sys.path.insert(0, str(ROOT / "board"))
        import board as _board

        _STRIP_ENV = (
            "HARNESS_PARENT_RUN", "HARNESS_LIVE_ROOT", "HARNESS_LIVE_SCOPE",
            "HARNESS_LIVE_DIR", "HARNESS_LIVE_DISABLE",
            "HARNESS_LOCAL_LEDGER", "HARNESS_BOARD_NAMES", "HARNESS_BOARD_CLOSURES",
            "CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID",
            "AGY_CONVERSATION_ID", "ANTIGRAVITY_ROOT_CONVERSATION_ID",
            "ANTIGRAVITY_CONVERSATION_ID", "AGY_SESSION_ID",
        )

        def clean_env(home_dir: Path = fake_home, **extra: str) -> dict[str, str]:
            env = {k: v for k, v in os.environ.items() if k not in _STRIP_ENV}
            env["HOME"] = env["USERPROFILE"] = str(home_dir)
            env.update(extra)
            return env

        def run_lane(cwd: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [PY, "-B", str(TOOL), *args], cwd=cwd, env=clean_env() if env is None else env,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )

        def live_file(repo: Path, home_dir: Path = fake_home) -> Path:
            fp = hashlib.sha256(os.path.normcase(str(repo.resolve())).encode("utf-8", "replace")).hexdigest()[:16]
            return home_dir / ".agent-harness" / "live" / fp / "runs.jsonl"

        def read_live(path: Path) -> list[dict]:
            return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()] if path.is_file() else []

        def norm_path(p: Path | str) -> str:
            return os.path.normcase(str(Path(p).resolve()))

        def read_board(repo: Path, **kw):
            keys = ("HOME", "USERPROFILE", "HARNESS_LIVE_DIR", "HARNESS_LIVE_DISABLE",
                    "HARNESS_LOCAL_LEDGER", "HARNESS_BOARD_NAMES", "HARNESS_BOARD_CLOSURES")
            saved = {k: os.environ.get(k) for k in keys}
            os.environ["HOME"] = os.environ["USERPROFILE"] = str(fake_home)
            for k in keys[2:]:
                os.environ.pop(k, None)
            try:
                return _board.read_state(repo, **kw)
            finally:
                for k, v in saved.items():
                    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

        worker_py = base / "virtual_worker.py"
        worker_py.write_text(
            "import json, os, pathlib, sys\n"
            "info = {'cwd': os.getcwd(), 'argv': sys.argv[1:], 'parent': os.environ.get('HARNESS_PARENT_RUN'),\n"
            "        'live_root': os.environ.get('HARNESS_LIVE_ROOT'), 'live_scope': os.environ.get('HARNESS_LIVE_SCOPE'),\n"
            "        'codex_id': os.environ.get('CODEX_THREAD_ID')}\n"
            "if os.environ.get('VW_INFO'):\n"
            "    p = pathlib.Path(os.environ['VW_INFO']); tmp = p.with_suffix('.tmp')\n"
            "    tmp.write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8'); os.replace(tmp, p)\n"
            "if os.environ.get('VW_TICK'):\n"
            "    with open(os.environ['VW_TICK'], 'a', encoding='utf-8') as f: f.write('1\\n')\n"
            "if os.environ.get('VW_WAIT_STDIN') == '1': sys.stdin.read()\n"
            "if os.environ.get('VW_STDOUT'): print(os.environ['VW_STDOUT'], flush=True)\n"
            "if os.environ.get('VW_STDERR'): print(os.environ['VW_STDERR'], file=sys.stderr, flush=True)\n"
            "sys.exit(int(os.environ.get('VW_RC', '0')))\n",
            encoding="utf-8",
        )

        # L07: worktree 실행 — 주 저장소 기록 · 진행 중 · 성공 · 자식 환경 · 원 인자(빈 인자/--root/이중 --) · 비밀 배제 · 원장 불변
        r_run = make_repo(base, "r_run")
        wt_run = base / "agent-harness-lane-agy8"
        git(r_run, "worktree", "add", str(wt_run), "-b", "lane-agy8/h279-live")
        sid_codex = "11111111-2222-4333-8444-555555555555"
        sid_claude = "22222222-3333-4444-8555-666666666666"
        lf_run = live_file(r_run)
        info_wt = base / "wt_info.json"
        child_pass_args = ["--wo", "CHILD-WO", "--root", "/ignored", "--help", "", "--", "sk-arg-secret-111"]
        proc = subprocess.Popen(
            [PY, "-B", str(TOOL), "run", "--root", str(wt_run), "--wo", "WO-H279", "--title", "작업 폴더 표시",
             "--agent", "agy", "--model", "gemini-4-neon-xhigh", "--effort", "xhigh",
             "--", PY, "-B", str(worker_py), *child_pass_args],
            cwd=r_run, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            env=clean_env(CODEX_THREAD_ID=sid_codex, VW_INFO=str(info_wt), VW_WAIT_STDIN="1",
                          VW_STDOUT="WORKER_OUT_OK sk-out-secret-222", VW_STDERR="WORKER_ERR_MSG sk-err-secret-333"),
        )
        mid_rows: list[dict] = []
        mid_state: dict = {}
        try:
            deadline = time.monotonic() + 15.0
            while not info_wt.is_file() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            if info_wt.is_file() and proc.poll() is None:
                mid_rows = read_live(lf_run)
                mid_state = read_board(r_run)
            out_s, err_s = proc.communicate(input="", timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        rows7 = read_live(lf_run)
        raw7 = lf_run.read_text(encoding="utf-8") if lf_run.is_file() else ""
        info7 = json.loads(info_wt.read_text(encoding="utf-8")) if info_wt.is_file() else {}
        proj_note = lf_run.parent / "project.json"
        proj_root = json.loads(proj_note.read_text(encoding="utf-8")).get("root", "") if proj_note.is_file() else ""
        mid_item = next((x for x in mid_state.get("items", []) if x["wo"] == "WO-H279"), {})
        done_item = next((x for x in read_board(r_run).get("items", []) if x["wo"] == "WO-H279"), {})
        l07_ok = (
            proc.returncode == 0 and "WORKER_OUT_OK" in out_s
            and len(mid_rows) == 1 and mid_rows[0].get("ev") == "start"
            and {x["run"]: x["state"] for x in mid_state.get("runs", [])}.get(mid_rows[0]["run"]) == "running"
            and mid_item.get("state") == "running" and mid_item.get("title") == "작업 폴더 표시"
            and len(rows7) == 2
            and all(rows7[0].get(k) == v for k, v in (
                ("tool", "lane_worker"), ("role", "implementer"), ("wo", "WO-H279"), ("task", "작업 폴더 표시"),
                ("agent", "agy"), ("model", "gemini-4-neon-xhigh"), ("effort", "xhigh"),
                ("lead", {"tool": "codex", "id": sid_codex}),
            ))
            and (rows7[1].get("ev"), rows7[1].get("run"), rows7[1].get("status"), rows7[1].get("note"))
            == ("end", rows7[0].get("run"), "ok", None)
            and norm_path(info7.get("cwd", "")) == norm_path(wt_run)
            and info7.get("parent") == rows7[0].get("run")
            and norm_path(info7.get("live_root", "")) == norm_path(r_run)
            and norm_path(info7.get("live_scope", "")) == norm_path(wt_run)
            and info7.get("codex_id") == sid_codex and info7.get("argv") == child_pass_args
            and norm_path(proj_root) == norm_path(r_run) and not live_file(wt_run).exists()
            and done_item.get("state") == "idle"
            and not (r_run / "reports").exists() and not (wt_run / "reports").exists()
            and all(s not in raw7 for s in ("sk-arg-secret-111", "sk-out-secret-222", "sk-err-secret-333", "CHILD-WO", "WORKER_OUT_OK", "WORKER_ERR_MSG"))
        )
        case("L07 run worktree: 주 저장소 기록 · 진행 중 · 성공 · 자식 환경 · 원 인자 · 비밀 배제",
             l07_ok, f"rc={proc.returncode} mid={len(mid_rows)} rows={len(rows7)} err={err_s.strip()}")

        # L08: 기본 현재 폴더 · 선행 --root · 여러 모델 계열 · 정상/누락 이름 · 세션 분리/누락
        p_claude = run_lane(r_run, "run", "--wo", "WO-H280", "--title", "클로드 작업", "--agent", "claude",
                            "--model", "claude-opus-4-7", "--", PY, "-B", str(worker_py),
                            env=clean_env(CLAUDE_CODE_SESSION_ID=sid_claude))
        p_codex = run_lane(base, "--root", str(r_run), "run", "--wo", "WO-H281", "--agent", "codex",
                           "--model", "gpt-5.4", "--", PY, "-B", str(worker_py))
        starts8 = [x for x in read_live(lf_run) if x.get("ev") == "start"]
        l08_ok = (
            p_claude.returncode == 0 and p_codex.returncode == 0 and len(starts8) == 3
            and (starts8[1].get("lead"), starts8[1].get("agent"), starts8[1].get("model"), starts8[1].get("effort"))
            == ({"tool": "claude", "id": sid_claude}, "claude", "claude-opus-4-7", None)
            and (starts8[2].get("lead"), starts8[2].get("agent"), starts8[2].get("task")) == (None, "codex", None)
            and {i["wo"]: i["title"] for i in read_board(r_run)["items"]} == {"WO-H279": "작업 폴더 표시", "WO-H280": "클로드 작업", "WO-H281": None}
            and {i["wo"]: i["title"] for i in read_board(r_run, session=sid_codex)["items"]} == {"WO-H279": "작업 폴더 표시"}
            and {i["wo"]: i["title"] for i in read_board(r_run, session=sid_claude)["items"]} == {"WO-H280": "클로드 작업"}
        )
        case("L08 run 기본 현재 폴더 · 선행 --root · 여러 모델 계열 · 정상/누락 이름 · 세션 분리/누락",
             l08_ok, out(p_claude) + " // " + out(p_codex))

        # L09: 상대 경로 작업 폴더 기준 해석 · .cmd/.bat/연결 차단 · 사전 오류 · 명령/실행 실패 · 차단된 셸
        rel_parent, rel_work = base / "rel_parent", base / "rel_work"
        rel_parent.mkdir(); rel_work.mkdir()
        batch_marker = base / "batch_ran.txt"
        batch_body = "@echo bad > \"%EVIL_MARKER%\"\r\n@exit /b 0\r\n"
        if os.name == "nt":
            sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
            src_work = shutil.which("hostname.exe") or str(sys32 / "hostname.exe")
            src_parent = shutil.which("whoami.exe") or str(sys32 / "whoami.exe")
            shutil.copyfile(src_parent, rel_parent / "same_tool.exe")
            shutil.copyfile(src_work, rel_work / "same_tool.exe")
            shutil.copyfile(src_work, rel_parent / "only_parent.exe")
            shutil.copyfile(src_work, rel_parent / "rel_batch.exe")
            (rel_work / "rel_batch.cmd").write_text(batch_body, encoding="utf-8")
            want_work = sh(base, src_work).stdout.strip()
            want_parent = sh(base, src_parent).stdout.strip()
            rel_same, rel_miss = "./same_tool.exe", "./only_parent.exe"
        else:
            for path, code in (
                (rel_parent / "same_tool", f"#!{PY}\nimport sys; print('FROM_PARENT'); sys.exit(9)\n"),
                (rel_work / "same_tool", f"#!{PY}\nimport sys; print('FROM_WORK'); sys.exit(0)\n"),
                (rel_parent / "only_parent", f"#!{PY}\nimport sys; print('FROM_PARENT'); sys.exit(0)\n"),
            ):
                path.write_text(code, encoding="utf-8"); os.chmod(path, 0o755)
            want_work, want_parent = "FROM_WORK", "FROM_PARENT"
            rel_same, rel_miss = "./same_tool", "./only_parent"

        p_rel_same = run_lane(rel_parent, "run", "--root", str(rel_work), "--wo", "WO-H279", "--agent", "agy", "--", rel_same)
        p_rel_miss = run_lane(rel_parent, "run", "--root", str(rel_work), "--wo", "WO-H279", "--agent", "agy", "--", rel_miss,
                              env=clean_env(PATH=f"{rel_parent}{os.pathsep}{os.environ.get('PATH', '')}"))
        rel_rows = read_live(live_file(rel_work))
        rel_batch_ok = True
        if os.name == "nt":
            p_rb = run_lane(rel_parent, "run", "--root", str(rel_work), "--agent", "agy", "--", "./rel_batch",
                            env=clean_env(EVIL_MARKER=str(batch_marker)))
            rel_batch_ok = p_rb.returncode != 0 and len(read_live(live_file(rel_work))) == len(rel_rows)

        before9 = len(read_live(lf_run))
        evil_cmd, evil_bat = base / "evil.cmd", base / "evil.bat"
        for bp in (evil_cmd, evil_bat):
            bp.write_text(batch_body, encoding="utf-8")
            if os.name != "nt":
                os.chmod(bp, 0o755)
        b_env = clean_env(EVIL_MARKER=str(batch_marker))
        batch_checks = [
            run_lane(r_run, "run", "--root", str(r_run), "--agent", "agy", "--", str(evil_cmd), env=b_env),
            run_lane(r_run, "run", "--root", str(r_run), "--agent", "agy", "--", str(evil_bat), env=b_env),
        ]
        if os.name == "nt":
            bin_dir = base / "batch_bin"; bin_dir.mkdir(exist_ok=True)
            (bin_dir / "fakebatch.cmd").write_text(batch_body, encoding="utf-8")
            batch_checks.append(run_lane(
                r_run, "run", "--root", str(r_run), "--agent", "agy", "--", "fakebatch",
                env=clean_env(EVIL_MARKER=str(batch_marker), PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                              PATHEXT=os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")),
            ))
        link_exe = base / ("link_tool.exe" if os.name == "nt" else "link_tool")
        try:
            os.symlink(evil_cmd, link_exe)
        except OSError:
            link_exe = None
        if link_exe is not None:
            batch_checks.append(run_lane(r_run, "run", "--root", str(r_run), "--agent", "agy", "--", str(link_exe), env=b_env))

        pre_errs = [
            run_lane(r_run, "run", "--root", str(r_run), "--wo", "WO-H279", "--", PY, "-B", str(worker_py)),
            run_lane(r_run, "run", "--root", str(r_run), "--agent", "   ", "--", PY, "-B", str(worker_py)),
            run_lane(r_run, "run", "--root", str(r_run), "--agent", "agy"),
            run_lane(r_run, "run", "--root", str(r_run), "--agent", "agy", PY, "-B", str(worker_py)),
            run_lane(r_run, "run", "--root", str(r_run), "--agent", "agy", "--"),
            run_lane(r_run, "run", "--root", str(r_run), "--agent", "agy", "--", ""),
            run_lane(r_run, "run", "--root", str(base / "missing_root"), "--agent", "agy", "--", PY, "-B", str(worker_py)),
        ]
        no_fake = len(read_live(lf_run)) == before9

        p_cmd_fail = run_lane(r_run, "run", "--root", str(r_run), "--wo", "WO-H279", "--agent", "agy", "--", PY, "-B", str(worker_py),
                              env=clean_env(VW_RC="7", VW_STDERR="SECRET-FAIL-999"))
        p_exec_fail = run_lane(r_run, "run", "--root", str(r_run), "--wo", "WO-H279", "--agent", "agy", "--",
                               "nonexistent-native-bin-h279", "sk-launch-secret-777")
        p_noshell = run_lane(r_run, "run", "--root", str(r_run), "--wo", "WO-H279", "--agent", "agy", "--", PY, "-B", str(worker_py),
                             env=clean_env(COMSPEC=str(base / "no_shell"), SHELL=str(base / "no_shell")))
        rows9 = read_live(lf_run)[before9:]
        raw9 = lf_run.read_text(encoding="utf-8")
        l09_ok = (
            want_work != want_parent
            and p_rel_same.returncode == 0 and p_rel_same.stdout.strip() == want_work
            and p_rel_miss.returncode == 127 and len(rel_rows) == 4
            and (rel_rows[1].get("status"), rel_rows[3].get("status"), rel_rows[3].get("note")) == ("ok", "fail", "FileNotFoundError")
            and rel_batch_ok and all(x.returncode != 0 for x in batch_checks + pre_errs)
            and not batch_marker.exists() and no_fake
            and p_cmd_fail.returncode == 7 and p_exec_fail.returncode == 127 and p_noshell.returncode == 0
            and len(rows9) == 6
            and (rows9[1].get("status"), rows9[1].get("note")) == ("fail", "exit 7")
            and (rows9[3].get("status"), rows9[3].get("note")) == ("fail", "FileNotFoundError")
            and (rows9[5].get("status"), rows9[5].get("note")) == ("ok", None)
            and all(s not in raw9 for s in ("SECRET-FAIL-999", "sk-launch-secret-777"))
            and "sk-launch-secret-777" not in p_exec_fail.stderr
        )
        case("L09 run 상대 경로 기준 · .cmd/.bat/연결 차단 · 사전 오류 · 명령/실행 실패 · 차단된 셸",
             l09_ok, " // ".join(out(x) for x in [p_rel_same, p_rel_miss, p_cmd_fail, p_exec_fail, p_noshell]))

        # L10: 중첩 부모 연결 · 기록 실패 시 워커 1회 실행 · 작업 폴더 가짜 live_runs.py 무시
        before10 = len(read_live(lf_run))
        p_nest = run_lane(
            r_run, "run", "--root", str(wt_run), "--wo", "WO-H279", "--title", "바깥 실행", "--agent", "agy", "--",
            PY, "-B", str(TOOL), "run", "--root", str(wt_run), "--wo", "WO-H279", "--agent", "codex", "--",
            PY, "-B", str(worker_py), env=clean_env(CODEX_THREAD_ID=sid_codex),
        )
        nest_rows = read_live(lf_run)[before10:]

        bad_home = base / "bad_home"
        (bad_home / ".agent-harness").mkdir(parents=True, exist_ok=True)
        (bad_home / ".agent-harness" / "live").write_text("file, not dir", encoding="utf-8")
        tick_file = base / "log_fail_ticks.txt"
        p_log_ok = run_lane(r_run, "run", "--root", str(r_run), "--wo", "WO-H279", "--agent", "agy", "--", PY, "-B", str(worker_py),
                            env=clean_env(home_dir=bad_home, VW_RC="0", VW_STDOUT="STILL_RAN", VW_TICK=str(tick_file)))
        p_log_fail = run_lane(r_run, "run", "--root", str(r_run), "--wo", "WO-H279", "--agent", "agy", "--", PY, "-B", str(worker_py),
                              env=clean_env(home_dir=bad_home, VW_RC="5", VW_TICK=str(tick_file)))
        ticks = tick_file.read_text(encoding="utf-8").splitlines() if tick_file.is_file() else []

        decoy_dir = base / "decoy_work"
        (decoy_dir / "harness").mkdir(parents=True, exist_ok=True)
        decoy_marker = base / "decoy_loaded.txt"
        decoy_code = f"import pathlib; pathlib.Path({str(decoy_marker)!r}).write_text('x', encoding='utf-8')\n"
        (decoy_dir / "live_runs.py").write_text(decoy_code, encoding="utf-8")
        (decoy_dir / "harness" / "live_runs.py").write_text(decoy_code, encoding="utf-8")
        p_trust = run_lane(decoy_dir, "run", "--root", str(decoy_dir), "--wo", "WO-H282", "--title", "신뢰 모듈",
                           "--agent", "agy", "--", PY, "-B", str(worker_py))
        trust_rows = read_live(live_file(decoy_dir))
        l10_ok = (
            p_nest.returncode == 0 and len(nest_rows) == 4
            and nest_rows[1].get("parent") == nest_rows[0].get("run")
            and (nest_rows[2].get("status"), nest_rows[3].get("status")) == ("ok", "ok")
            and p_log_ok.returncode == 0 and "STILL_RAN" in p_log_ok.stdout and "Traceback" not in p_log_ok.stderr
            and p_log_fail.returncode == 5 and "Traceback" not in p_log_fail.stderr and len(ticks) == 2
            and p_trust.returncode == 0 and not decoy_marker.exists()
            and len(trust_rows) == 2 and (trust_rows[0].get("task"), trust_rows[1].get("status")) == ("신뢰 모듈", "ok")
        )
        case("L10 run 중첩 부모 연결 · 기록 실패 시 1회 실행 · 신뢰하는 live_runs 로드",
             l10_ok, " // ".join(out(x) for x in [p_nest, p_log_ok, p_log_fail, p_trust]))

    finally:
        shutil.rmtree(base, ignore_errors=True)

    failed = [name for name, good, detail in results if not good]
    for name, good, detail in results:
        status = "OK" if good else "FAIL"
        print(f"[{status}] {name}")
        if not good and detail:
            print(f"       {detail}")

    total = len(results)
    pass_cnt = total - len(failed)
    print(f"\n결과: {pass_cnt}/{total} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
