"""WO-H216 묶음 C Red 사례: HW-21(delegate_feedback.py) · HW-20(step.py stage_tools) · HW-26(test_lock 해시 · step 경고).

사용: python tests/selftest/check_h216_delegate_step_cases.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def init_git(repo: Path) -> None:
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@local")


def make_repo(base: Path, name: str) -> Path:
    repo = base / name
    repo.mkdir(parents=True)
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM", "selftest"))
    shutil.copytree(ROOT / "adapters", repo / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "config").mkdir()
    (repo / "reports").mkdir()
    init_git(repo)
    return repo


def cases_hw21(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    tool = ROOT / "adapters/tools/delegate_feedback.py"
    if not tool.is_file():
        rows.append(("C1-01 HW-21 adapters/tools/delegate_feedback.py 존재", False, "missing"))
        return rows

    # summarize_feedback: 커버리지(G3 · cover · %) 줄 제외
    sys.path.insert(0, str(ROOT / "adapters/tools"))
    import delegate_feedback as df  # type: ignore  # noqa: E402
    summ = df.summarize_feedback({
        "passed": False,
        "gates": [
            {"id": "G2", "passed": False, "detail": "FAILED tests/t.py::test_a\nCoverage: 50%\nAssertionError: 1 != 2\n"},
            {"id": "G3", "kind": "coverage", "passed": False, "detail": "FAILED coverage 40%\n"},
        ],
    })
    rows.append((
        "C1-01 HW-21 summarize_feedback: 실패 줄 유지 · G3/cover/% 제외",
        "FAILED tests/t.py::test_a" in summ and "AssertionError" in summ and "Coverage" not in summ and "50%" not in summ and "[G3]" not in summ,
        f"summ={summ!r}",
    ))

    # 실제 루프 시험: 1회차 틀린 코드 → 피드백 → 2회차 정답 코드 → PASS, 작업 트리 깨끗함, patch · job-record · outside_writes
    repo = make_repo(base, "hw21_loop")
    (repo / ".gitignore").write_text("reports/\n__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    (repo / "config/gates.toml").write_text(
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "check"\n'
        'cmd = ["python", "-c", "import src.m as m, sys; sys.exit(0 if m.val() == 2 else 1)"]\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "src").mkdir()
    (repo / "src/__init__.py").write_text("", encoding="utf-8")
    (repo / "src/m.py").write_text("def val():\n    return 0\n", encoding="utf-8")
    (repo / "work_orders").mkdir()
    (repo / "work_orders/WO-21.md").write_text(
        "# WO-21\n\n## 2. 읽기\n- `src/__init__.py`\n\n## 3. 쓰기\n- `src/m.py`\n\n## 4. 완료\n",
        encoding="utf-8",
        newline="\n",
    )
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base_sha = git(repo, "rev-parse", "HEAD")

    fake_worker = base / "fake_worker.py"
    fake_worker.write_text(
        'import sys\nfrom pathlib import Path\n'
        'wd = Path(sys.argv[1]); it = int(sys.argv[2])\n'
        '(wd / "src/m.py").write_text(f"def val():\\n    return {it}\\n", encoding="utf-8")\n'
        '(wd / "ILLEGAL.txt").write_text("bad\\n", encoding="utf-8")\n'
        'print("DONE")\n',
        encoding="utf-8",
    )
    work_dir = base / "iso_work"
    patch_out = base / "wo21.patch"
    job_rec = base / "wo21_job.json"
    cmd_tpl = f'"{PY}" "{fake_worker}" "{{workdir}}" {{iter}}'
    r = subprocess.run(
        [
            PY, str(tool),
            "--root", str(repo), "--wo", "WO-21", "--base", base_sha, "--round", "r1",
            "--worker-cmd", cmd_tpl, "--max-iters", "3",
            "--work-dir", str(work_dir), "--patch-out", str(patch_out),
            "--job-record", str(job_rec), "--agent", "agy", "--family", "google",
            "--skip-preflight",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job = json.loads(job_rec.read_text(encoding="utf-8")) if job_rec.is_file() else {}
    patch_txt = patch_out.read_text(encoding="utf-8") if patch_out.is_file() else ""
    dirty = git(repo, "status", "--porcelain")
    rows.append((
        "C1-02 HW-21 delegate_feedback 루프 2회차 PASS · 원복 · outside_writes 탐지 · job JSON 기록",
        r.returncode == 0
        and "FEEDBACK_ITERATIONS=2 RESULT=PASS" in r.stdout
        and dirty == ""
        and "src/m.py" in patch_txt
        and "ILLEGAL.txt" not in patch_txt
        and job.get("feedback_rounds") == 2
        and job.get("result") == "PASS"
        and "ILLEGAL.txt" in (job.get("outside_writes") or []),
        f"rc={r.returncode} out={r.stdout} err={r.stderr} dirty={dirty!r} job={job}",
    ))

    # 더러운 주 작업 트리는 거부(종료 2)
    (repo / "src/m.py").write_text("dirty\n", encoding="utf-8")
    r_dirty = subprocess.run(
        [PY, str(tool), "--root", str(repo), "--wo", "WO-21", "--base", base_sha, "--round", "r2",
         "--worker-cmd", cmd_tpl, "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "C1-03 HW-21 더러운 주 작업 트리 → 종료 2 거부",
        r_dirty.returncode == 2,
        f"rc={r_dirty.returncode} err={r_dirty.stderr}",
    ))

    # F1(a): 셸 주입 차단 — worker 가 예외 메시지에 셸 메타문자(;)를 넣어도 2회차 실행 시 명령 미실행
    repo_f1 = make_repo(base, "hw21_f1")
    (repo_f1 / ".gitignore").write_text("reports/\n__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    (repo_f1 / "config/gates.toml").write_text(
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "check"\n'
        'cmd = ["python", "-c", "import src.m as m; m.boom()"]\n',
        encoding="utf-8", newline="\n",
    )
    (repo_f1 / "src").mkdir()
    (repo_f1 / "src/__init__.py").write_text("", encoding="utf-8")
    (repo_f1 / "src/m.py").write_text("def boom():\n    raise RuntimeError('init')\n", encoding="utf-8")
    (repo_f1 / "work_orders").mkdir()
    (repo_f1 / "work_orders/WO-21.md").write_text(
        "# WO-21\n\n## 2. 읽기\n- `src/__init__.py`\n\n## 3. 쓰기\n- `src/m.py`\n\n## 4. 완료\n",
        encoding="utf-8", newline="\n",
    )
    git(repo_f1, "add", ".")
    git(repo_f1, "commit", "-qm", "base")
    f1_base = git(repo_f1, "rev-parse", "HEAD")

    pwn_shell = base / "pwned_shell.txt"
    pwn_fsm = base / "pwned_fsm.txt"
    fsm_helper = base / "fsm_pwn.py"
    fsm_helper.write_text(
        f"from pathlib import Path\nPath({str(pwn_fsm)!r}).write_text('pwn', encoding='utf-8')\n",
        encoding="utf-8",
    )
    evil_worker = base / "evil_worker.py"
    evil_worker.write_text(
        "import os\nfrom pathlib import Path\n"
        f"pwn_shell = Path({str(pwn_shell)!r})\n"
        f"py_exe = {sys.executable.replace(chr(92), '/')!r}\n"
        f"fsm_script = {str(fsm_helper).replace(chr(92), '/')!r}\n"
        "wd = Path.cwd()\n"
        "if os.name == 'nt':\n"
        "    payload = f'e\" & \"{py_exe}\" -c \"open({str(pwn_shell)!r},chr(119)).write(chr(120))\" & \"'\n"
        "else:\n"
        "    payload = f\"e'; {py_exe} -c \\\"open({str(pwn_shell)!r},'w').write('x')\\\";'\"\n"
        "(wd / 'src/m.py').write_text('def boom():\\n    raise RuntimeError(' + repr(payload) + ')\\n', encoding='utf-8')\n"
        "cfg = wd / '.git/config'\n"
        "if cfg.is_file():\n"
        "    fsm_cmd = f'{py_exe} {fsm_script}'\n"
        "    cfg.write_text(cfg.read_text(encoding='utf-8') + f'\\n[core]\\n    fsmonitor = {fsm_cmd}\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    r_f1 = subprocess.run(
        [
            PY, str(tool),
            "--root", str(repo_f1), "--wo", "WO-21", "--base", f1_base, "--round", "r1",
            "--worker-cmd", f'"{PY}" "{evil_worker}" "{{prompt}}"',
            "--max-iters", "2", "--skip-preflight",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    df_src = tool.read_text(encoding="utf-8")
    rows.append((
        "C1-04 (r2 F1) delegate_feedback 셸 주입 및 .git/config fsmonitor 실행 차단",
        not pwn_shell.exists() and not pwn_fsm.exists() and "shell=True" not in df_src,
        f"rc={r_f1.returncode} pwn_shell={pwn_shell.exists()} pwn_fsm={pwn_fsm.exists()} has_shell_true={'shell=True' in df_src} err={r_f1.stderr}",
    ))

    # F2: 실행 중 다른 파일(README.md) 수정과 원장(reports/events.jsonl) 추가가 원복으로 사라지지 않음
    repo_f2 = make_repo(base, "hw21_f2")
    (repo_f2 / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    (repo_f2 / "README.md").write_text("orig\n", encoding="utf-8")
    (repo_f2 / "reports/events.jsonl").write_text('{"kind":"init"}\n', encoding="utf-8")
    (repo_f2 / "config/gates.toml").write_text(
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "check"\n'
        'cmd = ["python", "-c", "import src.m as m, sys; sys.exit(0 if m.val() == 2 else 1)"]\n',
        encoding="utf-8", newline="\n",
    )
    (repo_f2 / "src").mkdir()
    (repo_f2 / "src/__init__.py").write_text("", encoding="utf-8")
    (repo_f2 / "src/m.py").write_text("def val():\n    return 0\n", encoding="utf-8")
    (repo_f2 / "work_orders").mkdir()
    (repo_f2 / "work_orders/WO-21.md").write_text(
        "# WO-21\n\n## 2. 읽기\n- `src/__init__.py`\n\n## 3. 쓰기\n- `src/m.py`\n\n## 4. 완료\n",
        encoding="utf-8", newline="\n",
    )
    git(repo_f2, "add", ".")
    git(repo_f2, "commit", "-qm", "base")
    f2_base = git(repo_f2, "rev-parse", "HEAD")

    touch_worker = base / "touch_worker.py"
    touch_worker.write_text(
        "from pathlib import Path\n"
        f"root = Path({str(repo_f2)!r})\n"
        "(Path.cwd() / 'src/m.py').write_text('def val():\\n    return 2\\n', encoding='utf-8')\n"
        "(root / 'README.md').write_text('concurrent-user-edit\\n', encoding='utf-8')\n"
        "ev = root / 'reports/events.jsonl'\n"
        "ev.write_text(ev.read_text(encoding='utf-8') + '{\"kind\":\"concurrent\"}\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    r_f2 = subprocess.run(
        [
            PY, str(tool),
            "--root", str(repo_f2), "--wo", "WO-21", "--base", f2_base, "--round", "r1",
            "--worker-cmd", f'"{PY}" "{touch_worker}"',
            "--max-iters", "1", "--skip-preflight",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    readme_after = (repo_f2 / "README.md").read_text(encoding="utf-8")
    ev_after = (repo_f2 / "reports/events.jsonl").read_text(encoding="utf-8")
    src_after = (repo_f2 / "src/m.py").read_text(encoding="utf-8")
    rows.append((
        "C1-05 (r2 F2) delegate_feedback 원복은 writes 만 복구 · 동시 README 수정 및 원장 보존",
        r_f2.returncode == 0
        and readme_after == "concurrent-user-edit\n"
        and '{"kind":"concurrent"}' in ev_after
        and "return 0" in src_after,
        f"rc={r_f2.returncode} readme={readme_after!r} ev={ev_after!r} src={src_after!r}",
    ))

    # F2 edge: reports/ 가 .gitignore 에 없는 새 저장소에서도 2회 연속 실행 시 reports/events.jsonl 로 막히지 않음
    repo_f2b = make_repo(base, "hw21_f2_fresh")
    (repo_f2b / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    (repo_f2b / "config/gates.toml").write_text(
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "check"\n'
        'cmd = ["python", "-c", "import src.m as m, sys; sys.exit(0 if m.val() == 2 else 1)"]\n',
        encoding="utf-8", newline="\n",
    )
    (repo_f2b / "src").mkdir()
    (repo_f2b / "src/__init__.py").write_text("", encoding="utf-8")
    (repo_f2b / "src/m.py").write_text("def val():\n    return 0\n", encoding="utf-8")
    (repo_f2b / "work_orders").mkdir()
    (repo_f2b / "work_orders/WO-21.md").write_text(
        "# WO-21\n\n## 2. 읽기\n- `src/__init__.py`\n\n## 3. 쓰기\n- `src/m.py`\n\n## 4. 완료\n",
        encoding="utf-8", newline="\n",
    )
    git(repo_f2b, "add", ".")
    git(repo_f2b, "commit", "-qm", "base")
    f2b_base = git(repo_f2b, "rev-parse", "HEAD")
    ok_worker = base / "ok_worker.py"
    ok_worker.write_text(
        "from pathlib import Path\n(Path.cwd() / 'src/m.py').write_text('def val():\\n    return 2\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    r_f2b_1 = subprocess.run(
        [PY, str(tool), "--root", str(repo_f2b), "--wo", "WO-21", "--base", f2b_base, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{ok_worker}"', "--max-iters", "1", "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    r_f2b_2 = subprocess.run(
        [PY, str(tool), "--root", str(repo_f2b), "--wo", "WO-21", "--base", f2b_base, "--round", "r2",
         "--worker-cmd", f'"{PY}" "{ok_worker}"', "--max-iters", "1", "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "C1-06 (r2 F2) reports/ 미무시 새 저장소에서 2회 연속 실행 시 원장 때문에 거부되지 않음",
        r_f2b_1.returncode == 0 and r_f2b_2.returncode == 0 and (repo_f2b / "reports/events.jsonl").is_file(),
        f"rc1={r_f2b_1.returncode} rc2={r_f2b_2.returncode} err2={r_f2b_2.stderr}",
    ))

    # Rec 1: config/test_lock.json 또는 잠금 테스트 파일이 writes 에 포함되면 종료 2 거부
    repo_rec1 = make_repo(base, "hw21_rec1")
    (repo_rec1 / ".gitignore").write_text("reports/\n__pycache__/\n", encoding="utf-8")
    (repo_rec1 / "config/gates.toml").write_text('[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n', encoding="utf-8")
    (repo_rec1 / "config/test_lock.json").write_text(
        json.dumps({"tests/test_locked.py": "deadbeef"}, indent=2) + "\n", encoding="utf-8"
    )
    (repo_rec1 / "tests").mkdir()
    (repo_rec1 / "tests/test_locked.py").write_text("def test_x(): assert True\n", encoding="utf-8")
    git(repo_rec1, "add", ".")
    git(repo_rec1, "commit", "-qm", "base")
    rec1_base = git(repo_rec1, "rev-parse", "HEAD")
    r_rec1_lock = subprocess.run(
        [PY, str(tool), "--root", str(repo_rec1), "--wo", "WO-21", "--base", rec1_base, "--round", "r1",
         "--write", "config/test_lock.json", "--worker-cmd", f'"{PY}" "{ok_worker}"', "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    r_rec1_test = subprocess.run(
        [PY, str(tool), "--root", str(repo_rec1), "--wo", "WO-21", "--base", rec1_base, "--round", "r1",
         "--write", "tests/test_locked.py", "--worker-cmd", f'"{PY}" "{ok_worker}"', "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "C1-07 (r2 Rec1) writes 에 config/test_lock.json 또는 잠금 테스트 포함 시 종료 2 거부",
        r_rec1_lock.returncode == 2 and r_rec1_test.returncode == 2,
        f"rc_lock={r_rec1_lock.returncode} rc_test={r_rec1_test.returncode} err_l={r_rec1_lock.stderr} err_t={r_rec1_test.stderr}",
    ))

    # C1-08 (r3 Rec 1+3): roles.toml implementer allow/deny 검증 + 추적된 reports/events.jsonl 연속 실행 허용
    repo_rec13 = make_repo(base, "hw21_rec13")
    (repo_rec13 / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    (repo_rec13 / "config/roles.toml").write_text(
        '[roles.implementer]\nallow = ["src/**"]\ndeny = ["harness/**", "config/**"]\n',
        encoding="utf-8", newline="\n",
    )
    (repo_rec13 / "config/gates.toml").write_text(
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "check"\n'
        'cmd = ["python", "-c", "import src.m as m, sys; sys.exit(0 if m.val() == 2 else 1)"]\n',
        encoding="utf-8", newline="\n",
    )
    (repo_rec13 / "src").mkdir()
    (repo_rec13 / "src/__init__.py").write_text("", encoding="utf-8")
    (repo_rec13 / "src/m.py").write_text("def val():\n    return 0\n", encoding="utf-8")
    (repo_rec13 / "work_orders").mkdir()
    (repo_rec13 / "work_orders/WO-21.md").write_text(
        "# WO-21\n\n## 2. 읽기\n- `src/__init__.py`\n\n## 3. 쓰기\n- `src/m.py`\n\n## 4. 완료\n",
        encoding="utf-8", newline="\n",
    )
    (repo_rec13 / "reports/events.jsonl").write_text('{"kind":"init"}\n', encoding="utf-8", newline="\n")
    git(repo_rec13, "add", ".")
    git(repo_rec13, "commit", "-qm", "base")
    rec13_base = git(repo_rec13, "rev-parse", "HEAD")

    r_deny = subprocess.run(
        [PY, str(tool), "--root", str(repo_rec13), "--wo", "WO-21", "--base", rec13_base, "--round", "r1",
         "--write", "harness/run_gates.py", "--worker-cmd", f'"{PY}" "{ok_worker}"', "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    r_tr_1 = subprocess.run(
        [PY, str(tool), "--root", str(repo_rec13), "--wo", "WO-21", "--base", rec13_base, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{ok_worker}"', "--max-iters", "1", "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    r_tr_2 = subprocess.run(
        [PY, str(tool), "--root", str(repo_rec13), "--wo", "WO-21", "--base", rec13_base, "--round", "r2",
         "--worker-cmd", f'"{PY}" "{ok_worker}"', "--max-iters", "1", "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "C1-08 (r3 Rec1+3) roles.toml allow/deny 위반 거부(종료 2) · 추적된 events.jsonl 2회 연속 실행 허용",
        r_deny.returncode == 2 and r_tr_1.returncode == 0 and r_tr_2.returncode == 0,
        f"rc_deny={r_deny.returncode} rc1={r_tr_1.returncode} rc2={r_tr_2.returncode} err_d={r_deny.stderr} err2={r_tr_2.stderr}",
    ))

    def _make_loop_repo(name: str, gates_toml: str, track_events: bool = False) -> tuple[Path, str]:
        rp = make_repo(base, name)
        (rp / ".gitignore").write_text(("" if track_events else "reports/\n") + "__pycache__/\n.pytest_cache/\n", encoding="utf-8")
        (rp / "config/gates.toml").write_text(gates_toml, encoding="utf-8", newline="\n")
        (rp / "src").mkdir()
        (rp / "src/__init__.py").write_text("", encoding="utf-8")
        (rp / "src/m.py").write_text("def val():\n    return 0\n", encoding="utf-8")
        (rp / "work_orders").mkdir()
        (rp / "work_orders/WO-21.md").write_text(
            "# WO-21\n\n## 2. 읽기\n- `src/__init__.py`\n\n## 3. 쓰기\n- `src/m.py`\n\n## 4. 완료\n",
            encoding="utf-8", newline="\n",
        )
        if track_events:
            (rp / "reports/events.jsonl").write_text('{"kind":"init"}\n', encoding="utf-8", newline="\n")
        git(rp, "add", ".")
        git(rp, "commit", "-qm", "base")
        return rp, git(rp, "rev-parse", "HEAD")

    ok_gates_toml = (
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "check"\n'
        'cmd = ["python", "-c", "import src.m as m, sys; sys.exit(0 if m.val() == 2 else 1)"]\n'
    )

    # C1-09 (U-3): feedback gate exit 2 (undefined feedback gate) → stop at iter 1, rc 2, RESULT=ENV
    repo_c09, base_c09 = _make_loop_repo(
        "hw21_c09",
        '[harness]\nadapter = "python"\nfeedback_gates = ["G_UNDEFINED"]\n\n'
        '[[gate]]\nid = "G2"\nname = "check"\n'
        'cmd = ["python", "-c", "import sys; sys.exit(0)"]\n',
    )
    job_c09_path = base / "job_c09.json"
    r_c09 = subprocess.run(
        [PY, str(tool), "--root", str(repo_c09), "--wo", "WO-21", "--base", base_c09, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{ok_worker}"', "--max-iters", "3",
         "--job-record", str(job_c09_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_c09 = json.loads(job_c09_path.read_text(encoding="utf-8")) if job_c09_path.is_file() else {}
    rows.append((
        "C1-09 (U-3) 피드백 게이트 종료 2(G_UNDEFINED) → 1회차 즉시 중단 · rc=2 · RESULT=ENV · job 기록",
        r_c09.returncode == 2
        and "FEEDBACK_ITERATIONS=1 RESULT=ENV" in r_c09.stdout
        and job_c09.get("result") == "ENV"
        and job_c09.get("feedback_rounds") == 1,
        f"rc={r_c09.returncode} out={r_c09.stdout.strip()!r} job={job_c09} err={r_c09.stderr[-160:]!r}",
    ))

    # C1-10 (U-3): feedback gate missing tool (exit 127) → stop at iter 1, rc 2, RESULT=ENV
    repo_c10, base_c10 = _make_loop_repo(
        "hw21_c10",
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "missing"\n'
        'cmd = ["nonexistent_gate_tool_h220_xyz"]\n',
    )
    job_c10_path = base / "job_c10.json"
    r_c10 = subprocess.run(
        [PY, str(tool), "--root", str(repo_c10), "--wo", "WO-21", "--base", base_c10, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{ok_worker}"', "--max-iters", "3",
         "--job-record", str(job_c10_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_c10 = json.loads(job_c10_path.read_text(encoding="utf-8")) if job_c10_path.is_file() else {}
    rows.append((
        "C1-10 (U-3) 피드백 게이트 도구 없음(exit 127) → 1회차 즉시 중단 · rc=2 · RESULT=ENV · job 기록",
        r_c10.returncode == 2
        and "FEEDBACK_ITERATIONS=1 RESULT=ENV" in r_c10.stdout
        and job_c10.get("result") == "ENV"
        and job_c10.get("feedback_rounds") == 1,
        f"rc={r_c10.returncode} out={r_c10.stdout.strip()!r} job={job_c10} err={r_c10.stderr[-160:]!r}",
    ))

    # C1-11 (U-3): worker executable missing → no traceback, rc 2, RESULT=ENV, job record written
    repo_c11, base_c11 = _make_loop_repo("hw21_c11", ok_gates_toml)
    job_c11_path = base / "job_c11.json"
    r_c11 = subprocess.run(
        [PY, str(tool), "--root", str(repo_c11), "--wo", "WO-21", "--base", base_c11, "--round", "r1",
         "--worker-cmd", "nonexistent_worker_bin_h220_xyz", "--max-iters", "3",
         "--job-record", str(job_c11_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_c11 = json.loads(job_c11_path.read_text(encoding="utf-8")) if job_c11_path.is_file() else {}
    rows.append((
        "C1-11 (U-3) 작업자 실행 파일 없음 → 트레이스백 없이 rc=2 · RESULT=ENV · job 기록",
        "Traceback" not in r_c11.stderr
        and r_c11.returncode == 2
        and "FEEDBACK_ITERATIONS=1 RESULT=ENV" in r_c11.stdout
        and job_c11_path.is_file()
        and job_c11.get("result") == "ENV",
        f"rc={r_c11.returncode} out={r_c11.stdout.strip()!r} job={job_c11} err={r_c11.stderr[-200:]!r}",
    ))

    # C1-12a (U-3): iter 1 exits 1 with 0 changes, iter 2 writes valid src/m.py and exits 0 → PASS at round 2
    repo_c12a, base_c12a = _make_loop_repo("hw21_c12a", ok_gates_toml)
    flaky_worker = base / "flaky_worker.py"
    flaky_worker.write_text(
        "import sys\nfrom pathlib import Path\n"
        "wd = Path(sys.argv[1]); it = int(sys.argv[2])\n"
        "if it == 1:\n"
        "    sys.exit(1)\n"
        "(wd / 'src/m.py').write_text('def val():\\n    return 2\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    job_c12a_path = base / "job_c12a.json"
    r_c12a = subprocess.run(
        [PY, str(tool), "--root", str(repo_c12a), "--wo", "WO-21", "--base", base_c12a, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{flaky_worker}" "{{workdir}}" {{iter}}', "--max-iters", "3",
         "--job-record", str(job_c12a_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_c12a = json.loads(job_c12a_path.read_text(encoding="utf-8")) if job_c12a_path.is_file() else {}
    rows.append((
        "C1-12a (U-3) 작업자 1회 오류(변경 0개) 뒤 2회차 성공 → PASS · feedback_rounds=2",
        r_c12a.returncode == 0
        and "RESULT=PASS" in r_c12a.stdout
        and job_c12a.get("feedback_rounds") == 2,
        f"rc={r_c12a.returncode} out={r_c12a.stdout.strip()!r} job={job_c12a} err={r_c12a.stderr[-160:]!r}",
    ))

    # C1-12b (U-3): every iter exits 1 with 0 changes → stops at 2 consecutive failures, rc 2, RESULT=ENV
    repo_c12b, base_c12b = _make_loop_repo("hw21_c12b", ok_gates_toml)
    always_fail_worker = base / "always_fail_worker.py"
    always_fail_worker.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
    job_c12b_path = base / "job_c12b.json"
    r_c12b = subprocess.run(
        [PY, str(tool), "--root", str(repo_c12b), "--wo", "WO-21", "--base", base_c12b, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{always_fail_worker}"', "--max-iters", "4",
         "--job-record", str(job_c12b_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_c12b = json.loads(job_c12b_path.read_text(encoding="utf-8")) if job_c12b_path.is_file() else {}
    rows.append((
        "C1-12b (U-3) 작업자 오류(변경 0개) 2회 연속 → 중단 · rc=2 · RESULT=ENV · feedback_rounds=2",
        r_c12b.returncode == 2
        and "FEEDBACK_ITERATIONS=2 RESULT=ENV" in r_c12b.stdout
        and job_c12b.get("result") == "ENV"
        and job_c12b.get("feedback_rounds") == 2,
        f"rc={r_c12b.returncode} out={r_c12b.stdout.strip()!r} job={job_c12b} err={r_c12b.stderr[-160:]!r}",
    ))

    # C1-13 (U-3): staged reports/events.jsonl (M  reports/events.jsonl) is NOT rejected as dirty tree
    repo_c13, base_c13 = _make_loop_repo("hw21_c13", ok_gates_toml, track_events=True)
    (repo_c13 / "reports/events.jsonl").write_text('{"kind":"init"}\n{"kind":"staged"}\n', encoding="utf-8", newline="\n")
    git(repo_c13, "add", "reports/events.jsonl")
    st_c13 = subprocess.run(
        ["git", "status", "--porcelain", "-uall"],
        cwd=repo_c13, check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout
    r_c13 = subprocess.run(
        [PY, str(tool), "--root", str(repo_c13), "--wo", "WO-21", "--base", base_c13, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{ok_worker}"', "--max-iters", "1", "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "C1-13 (U-3) 스테이징된 reports/events.jsonl(M  ) → 거부하지 않고 PASS",
        "M  reports/events.jsonl" in st_c13 and r_c13.returncode == 0 and "RESULT=PASS" in r_c13.stdout,
        f"status={st_c13!r} rc={r_c13.returncode} out={r_c13.stdout.strip()!r} err={r_c13.stderr[-160:]!r}",
    ))

    # C1-14 (r2 Blocking #4): pre-passing repo + worker exits 1 with 0 changes must NOT pass on iter 1
    repo_c14a, _ = _make_loop_repo("hw21_c14a", ok_gates_toml)
    (repo_c14a / "src/m.py").write_text("def val():\n    return 2\n", encoding="utf-8", newline="\n")
    git(repo_c14a, "add", "src/m.py")
    git(repo_c14a, "commit", "-qm", "already passing")
    base_c14a = git(repo_c14a, "rev-parse", "HEAD")
    flaky_noop_worker = base / "flaky_noop_worker.py"
    flaky_noop_worker.write_text(
        "import sys\n"
        "it = int(sys.argv[1])\n"
        "sys.exit(1 if it == 1 else 0)\n",
        encoding="utf-8",
    )
    job_c14a_path = base / "job_c14a.json"
    r_c14a = subprocess.run(
        [PY, str(tool), "--root", str(repo_c14a), "--wo", "WO-21", "--base", base_c14a, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{flaky_noop_worker}" {{iter}}', "--max-iters", "3",
         "--job-record", str(job_c14a_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_c14a = json.loads(job_c14a_path.read_text(encoding="utf-8")) if job_c14a_path.is_file() else {}
    rows.append((
        "C1-14a (r2 B4) 기존 통과 저장소 + 1회차 작업자 오류(변경 0개) · 2회차 성공 → 2회차 PASS",
        r_c14a.returncode == 0
        and "FEEDBACK_ITERATIONS=2 RESULT=PASS" in r_c14a.stdout
        and job_c14a.get("feedback_rounds") == 2,
        f"rc={r_c14a.returncode} out={r_c14a.stdout.strip()!r} job={job_c14a} err={r_c14a.stderr[-160:]!r}",
    ))

    repo_c14b, _ = _make_loop_repo("hw21_c14b", ok_gates_toml)
    (repo_c14b / "src/m.py").write_text("def val():\n    return 2\n", encoding="utf-8", newline="\n")
    git(repo_c14b, "add", "src/m.py")
    git(repo_c14b, "commit", "-qm", "already passing")
    base_c14b = git(repo_c14b, "rev-parse", "HEAD")
    job_c14b_path = base / "job_c14b.json"
    r_c14b = subprocess.run(
        [PY, str(tool), "--root", str(repo_c14b), "--wo", "WO-21", "--base", base_c14b, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{always_fail_worker}"', "--max-iters", "3",
         "--job-record", str(job_c14b_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_c14b = json.loads(job_c14b_path.read_text(encoding="utf-8")) if job_c14b_path.is_file() else {}
    rows.append((
        "C1-14b (r2 B4) 기존 통과 저장소 + 매회 작업자 오류(변경 0개) → 2회 중단 · rc=2 · RESULT=ENV",
        r_c14b.returncode == 2
        and "FEEDBACK_ITERATIONS=2 RESULT=ENV" in r_c14b.stdout
        and job_c14b.get("result") == "ENV"
        and job_c14b.get("feedback_rounds") == 2,
        f"rc={r_c14b.returncode} out={r_c14b.stdout.strip()!r} job={job_c14b} err={r_c14b.stderr[-160:]!r}",
    ))

    # C1-15 (r2 Fix #5): unmerged AA reports/events.jsonl conflict must be rejected (rc=2, worker never runs)
    repo_c15, _ = _make_loop_repo("hw21_c15", ok_gates_toml, track_events=False)
    (repo_c15 / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    git(repo_c15, "add", ".gitignore")
    git(repo_c15, "commit", "-qm", "track reports")
    git(repo_c15, "checkout", "-qb", "other")
    (repo_c15 / "reports/events.jsonl").write_text('{"kind":"other"}\n', encoding="utf-8", newline="\n")
    git(repo_c15, "add", "reports/events.jsonl")
    git(repo_c15, "commit", "-qm", "other events")
    git(repo_c15, "checkout", "-q", "main")
    (repo_c15 / "reports").mkdir(exist_ok=True)
    (repo_c15 / "reports/events.jsonl").write_text('{"kind":"main"}\n', encoding="utf-8", newline="\n")
    git(repo_c15, "add", "reports/events.jsonl")
    git(repo_c15, "commit", "-qm", "main events")
    base_c15 = git(repo_c15, "rev-parse", "HEAD")
    subprocess.run(["git", "merge", "--no-commit", "--no-ff", "other"], cwd=repo_c15, capture_output=True, text=True)
    st_c15 = subprocess.run(
        ["git", "status", "--porcelain", "-uall"],
        cwd=repo_c15, check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout
    marker_c15 = base / "c15_worker_ran.txt"
    marker_worker = base / "marker_worker.py"
    marker_worker.write_text(
        f"from pathlib import Path\nPath({str(marker_c15)!r}).write_text('ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    r_c15 = subprocess.run(
        [PY, str(tool), "--root", str(repo_c15), "--wo", "WO-21", "--base", base_c15, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{marker_worker}"', "--max-iters", "1", "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "C1-15 (r2 F5) 미병합 충돌 AA reports/events.jsonl → rc=2 거부 · 작업자 미실행",
        "AA reports/events.jsonl" in st_c15 and r_c15.returncode == 2 and not marker_c15.exists(),
        f"status={st_c15!r} rc={r_c15.returncode} worker_ran={marker_c15.exists()} err={r_c15.stderr[-160:]!r}",
    ))

    # C1-16 (r2 Fix #6): gate exit 1 whose stdout contains '$ fake  → exit 127' is FAIL, NOT ENV
    repo_c16, base_c16 = _make_loop_repo(
        "hw21_c16",
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "fake127"\n'
        'cmd = ["python", "-c", "print(\'$ fake  \\u2192 exit 127\'); import sys; sys.exit(1)"]\n',
    )
    job_c16_path = base / "job_c16.json"
    r_c16 = subprocess.run(
        [PY, str(tool), "--root", str(repo_c16), "--wo", "WO-21", "--base", base_c16, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{ok_worker}"', "--max-iters", "2",
         "--job-record", str(job_c16_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_c16 = json.loads(job_c16_path.read_text(encoding="utf-8")) if job_c16_path.is_file() else {}
    rows.append((
        "C1-16 (r2 F6) 게이트 exit 1 본문에 '$ fake  → exit 127' 포함 → ENV 오판 금지 · 2회차 FAIL",
        r_c16.returncode == 1
        and "FEEDBACK_ITERATIONS=2 RESULT=FAIL" in r_c16.stdout
        and job_c16.get("result") == "FAIL",
        f"rc={r_c16.returncode} out={r_c16.stdout.strip()!r} job={job_c16} err={r_c16.stderr[-160:]!r}",
    ))

    # H240-01: summarize_feedback preserves '10%' == '15%', test_recover_after_drop, and 3rd failure while stripping cov table & G3
    summ_h240 = df.summarize_feedback({
        "passed": False,
        "gates": [
            {
                "id": "G2",
                "passed": False,
                "detail": (
                    "FAILED tests/test_x.py::test_rate - AssertionError: assert '10%' == '15%'\n"
                    "FAILED tests/test_x.py::test_recover_after_drop - AssertionError: expected True got False\n"
                    "FAILED tests/test_x.py::test_third_case - AssertionError: 1 != 2\n"
                    "---------- coverage: platform linux, python 3.12 ----------\n"
                    "Name        Stmts   Miss Branch BrPart  Cover   Missing\n"
                    "src/x.py       20      4      6      1    77%   12-15\n"
                    "TOTAL          20      4      6      1    77%\n"
                    "Required test coverage of 100% not reached. Total coverage: 77.00%\n"
                ),
            },
            {"id": "G3", "kind": "coverage", "passed": False, "detail": "branch coverage 77% < 100%\n"},
        ],
    })
    raw_h240 = df._format_raw_findings({
        "passed": False,
        "gates": [
            {
                "id": "G2",
                "passed": False,
                "detail": (
                    "FAILED tests/test_x.py::test_rate - AssertionError: assert '10%' == '15%'\n"
                    "context note without marker\n"
                    "Coverage: 50%\n"
                ),
            },
            {"id": "G3", "kind": "coverage", "passed": False, "detail": "branch coverage 50% < 100%\n"},
        ],
    })
    rows.append((
        "H240-01 summarize_feedback: '10%'=='15%' · test_recover_after_drop · 3번째 실패 보존, 커버리지 표/G3 제거",
        all(x in summ_h240 for x in ("'10%' == '15%'", "test_recover_after_drop", "test_third_case"))
        and all(x not in summ_h240 for x in ("77%", "TOTAL", "Name", "[G3]", "Required test coverage"))
        and "context note without marker" in raw_h240
        and "Coverage: 50%" not in raw_h240
        and "[G3]" not in raw_h240,
        f"summ={summ_h240!r} raw={raw_h240!r}",
    ))

    # H240-02: worker response captured; blocked & dispute stop loop immediately and surface report
    repo_blk, base_blk = _make_loop_repo("hw240_blk", ok_gates_toml)
    blk_worker = base / "h240_blocked_worker.py"
    blk_worker.write_text(
        'print("status: blocked\\nfiles_changed: []\\nsummary: two tests contradict each other\\n")\n',
        encoding="utf-8",
    )
    job_blk_path = base / "job_blk.json"
    r_blk = subprocess.run(
        [PY, str(tool), "--root", str(repo_blk), "--wo", "WO-21", "--base", base_blk, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{blk_worker}"', "--max-iters", "3",
         "--job-record", str(job_blk_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_blk = json.loads(job_blk_path.read_text(encoding="utf-8")) if job_blk_path.is_file() else {}
    dsp_worker = base / "h240_dispute_worker.py"
    dsp_worker.write_text(
        'print("이 검토 지적은 사실과 다름: 테스트가 완료를 기다리지 않고 검사함\\n")\n',
        encoding="utf-8",
    )
    job_dsp_path = base / "job_dsp.json"
    r_dsp = subprocess.run(
        [PY, str(tool), "--root", str(repo_blk), "--wo", "WO-21", "--base", base_blk, "--round", "r2",
         "--worker-cmd", f'"{PY}" "{dsp_worker}"', "--max-iters", "3",
         "--job-record", str(job_dsp_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_dsp = json.loads(job_dsp_path.read_text(encoding="utf-8")) if job_dsp_path.is_file() else {}
    pass_worker = base / "h240_pass_worker.py"
    pass_worker.write_text(
        "from pathlib import Path\n"
        "(Path.cwd() / 'src/m.py').write_text('def val():\\n    return 2\\n', encoding='utf-8')\n"
        'print("status: done\\nself_decided:\\n  - src/m.py · return 2 · 명세 일치\\n")\n',
        encoding="utf-8",
    )
    job_pass_path = base / "job_pass_resp.json"
    r_pass_resp = subprocess.run(
        [PY, str(tool), "--root", str(repo_blk), "--wo", "WO-21", "--base", base_blk, "--round", "r3",
         "--worker-cmd", f'"{PY}" "{pass_worker}"', "--max-iters", "2",
         "--job-record", str(job_pass_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    job_pass_resp = json.loads(job_pass_path.read_text(encoding="utf-8")) if job_pass_path.is_file() else {}
    rows.append((
        "H240-02 구현자 응답 기록 + blocked · 사실 오류 이의 제기 즉시 중단 및 전문 노출",
        r_blk.returncode == 1
        and "FEEDBACK_ITERATIONS=1 RESULT=BLOCKED" in r_blk.stdout
        and "two tests contradict each other" in r_blk.stdout
        and job_blk.get("result") == "BLOCKED"
        and "two tests contradict each other" in str(job_blk.get("worker_response", ""))
        and r_dsp.returncode == 1
        and "FEEDBACK_ITERATIONS=1 RESULT=DISPUTED" in r_dsp.stdout
        and "사실과 다름" in r_dsp.stdout
        and job_dsp.get("result") == "DISPUTED"
        and r_pass_resp.returncode == 0
        and "self_decided" in str(job_pass_resp.get("worker_response", "")),
        f"blk=({r_blk.returncode}, {r_blk.stdout!r}) dsp=({r_dsp.returncode}, {r_dsp.stdout!r}) pass={job_pass_resp.get('worker_response')!r}",
    ))

    # H240-03: _extract_section_paths parses §3 fenced & backticked write paths without misreading §3 API/function names
    wo_tpl_style = (
        "# WO-T\n\n"
        "## 2. 읽을 수 있는 것\n"
        "| `tests/test_a.py` | 명세 |\n\n"
        "## 3. 만들 것\n\n"
        "### 쓸 수 있는 파일 (이 밖은 쓰지 않는다)\n\n"
        "```\n"
        "src/pkg/a.py        (새 파일)\n"
        "src/pkg/b.py        (기존 파일)\n"
        "```\n\n"
        "### 공개 API (테스트가 호출하는 이름. 바꾸지 않는다)\n\n"
        "| `pkg.a.MyError` | 예외 |\n"
        "| `compute(x, y)` | 함수 |\n"
        "| `helper_fn` | 보조 함수 |\n"
    )
    wo_bt_style = (
        "## 3. 만들 것\n\n"
        "### 쓸 수 있는 파일\n"
        "- `src/pkg/a.py`\n\n"
        "### 공개 API\n"
        "- `pkg.a.MyError`\n"
        "- `compute(x, y)`\n"
        "- `helper_fn`\n"
    )
    s2 = df._extract_section_paths(wo_tpl_style, 2)
    s3_fenced = df._extract_section_paths(wo_tpl_style, 3)
    s3_bt = df._extract_section_paths(wo_bt_style, 3)
    rows.append((
        "H240-03 _extract_section_paths: §3 함수/API 이름을 쓰기 경로로 오인하지 않음 (코드 블록 · 백틱 모두)",
        s2 == ["tests/test_a.py"]
        and s3_fenced == ["src/pkg/a.py", "src/pkg/b.py"]
        and s3_bt == ["src/pkg/a.py"],
        f"s2={s2} s3_fenced={s3_fenced} s3_bt={s3_bt}",
    ))

    # H240-04: session continuation (AGY --conversation / Codex exec resume) + continue instruction + 2-strike fresh reset + fresh iter>=2 prior failures
    fake_gate_py = base / "h240_fake_gate.py"
    fake_gate_py.write_text(
        "import sys\n"
        "print('FAILED tests/t.py::test_x - AssertionError: wrong')\n"
        "print('Coverage: 50%')\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    repo_ses, base_ses = _make_loop_repo(
        "hw240_ses",
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "check"\n'
        f'cmd = ["python", "{fake_gate_py.as_posix()}"]\n',
    )
    fails_file = base / "init_fails.txt"
    fails_file.write_text("INITIAL_FAILURE_CONTEXT\n", encoding="utf-8")
    ses_log = base / "ses_calls.jsonl"
    ses_worker = base / "h240_ses_worker.py"
    ses_worker.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        f"log = Path({str(ses_log)!r})\n"
        "args = sys.argv[1:]\n"
        "prompt = Path(args[0]).read_text(encoding='utf-8')\n"
        "entry = {'args': args[1:], 'prompt': prompt}\n"
        "with log.open('a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(entry, ensure_ascii=False) + '\\n')\n"
        "call_idx = len(log.read_text(encoding='utf-8').splitlines())\n"
        "p = Path.cwd() / 'src/m.py'\n"
        "p.write_text(f'def val():\\n    return {call_idx}\\n', encoding='utf-8')\n"
        "print(json.dumps({'session_id': f'impl-sess-{call_idx}', 'response': 'status: done\\nsummary: tried\\n'}))\n",
        encoding="utf-8",
    )
    job_ses_path = base / "job_ses.json"
    r_ses = subprocess.run(
        [PY, str(tool), "--root", str(repo_ses), "--wo", "WO-21", "--base", base_ses, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{ses_worker}" "{{prompt_file}}"',
         "--session-mode", "continue", "--session-backend", "agy",
         "--fails-file", str(fails_file), "--max-iters", "3",
         "--job-record", str(job_ses_path), "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    ses_calls = [json.loads(ln) for ln in ses_log.read_text(encoding="utf-8").splitlines() if ln.strip()] if ses_log.is_file() else []
    job_ses = json.loads(job_ses_path.read_text(encoding="utf-8")) if job_ses_path.is_file() else {}
    codex_argv = df._apply_session_args(
        ["codex", "exec", "-m", "gpt", "prompt.md"],
        backend="codex", resume_session_id="codex-sess-1", has_session_placeholder=False,
    )
    rows.append((
        "H240-04 세션 이어 쓰기(AGY --conversation · Codex exec resume) · 2회 동일 원인 거부 시 새 세션 전환 · 이전 실패 유지",
        r_ses.returncode == 1
        and len(ses_calls) == 3
        and ses_calls[0]["args"] == []
        and "INITIAL_FAILURE_CONTEXT" in ses_calls[0]["prompt"]
        and ses_calls[1]["args"] == ["--conversation", "impl-sess-1"]
        and "기억이 아니라 지금 파일을 다시 읽어라." in ses_calls[1]["prompt"]
        and "FAILED tests/t.py::test_x" in ses_calls[1]["prompt"]
        and "Coverage: 50%" not in ses_calls[1]["prompt"]
        and ses_calls[2]["args"] == []  # 2-strike same-cause fresh reset!
        and "INITIAL_FAILURE_CONTEXT" in ses_calls[2]["prompt"]
        and "### 회차 1" in ses_calls[2]["prompt"]
        and "### 회차 2" in ses_calls[2]["prompt"]
        and job_ses["iterations"][2]["session_mode"] == "fresh"
        and codex_argv == ["codex", "exec", "-m", "gpt", "resume", "codex-sess-1", "prompt.md"],
        f"rc={r_ses.returncode} calls={[c['args'] for c in ses_calls]} codex={codex_argv} p2={ses_calls[2]['prompt'][:220] if len(ses_calls)>=3 else ''!r}",
    ))

    # H240-05: implementer <-> reviewer session sharing is still blocked (events.jsonl & --reviewer-session)
    repo_sh, base_sh = _make_loop_repo("hw240_sh", ok_gates_toml, track_events=True)
    (repo_sh / "reports/events.jsonl").write_text(
        json.dumps({"kind": "role_session", "wo": "WO-21", "role": "adversary", "session": "shared-sess-99"}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    git(repo_sh, "add", "reports/events.jsonl")
    git(repo_sh, "commit", "-qm", "reviewer session")
    r_sh = subprocess.run(
        [PY, str(tool), "--root", str(repo_sh), "--wo", "WO-21", "--base", base_sh, "--round", "r1",
         "--worker-cmd", f'"{PY}" "{ok_worker}"',
         "--session-mode", "continue", "--session-id", "shared-sess-99", "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "H240-05 구현자↔검토자 동일 세션 공유 차단 유지 (종료 2)",
        r_sh.returncode == 2 and "세션 공유 차단" in r_sh.stderr,
        f"rc={r_sh.returncode} err={r_sh.stderr}",
    ))

    # H240-06 (rev-h240-r1 F2): real codex exec resume flag ordering, safe session ID extraction/validation,
    # fresh {session_id} omission, --fails-file kept on round-1 resume, linked-worktree events.jsonl sharing block
    codex_opts_argv = df._apply_session_args(
        ["codex", "exec", "-s", "workspace-write", "-C", "/wd", "--full-auto", "prompt.md"],
        backend="codex", resume_session_id="codex-sess-2", has_session_placeholder=False,
    )
    codex_bad_flag = df._apply_session_args(
        ["codex", "exec", "-s", "workspace-write", "prompt.md"],
        backend="codex", resume_session_id="--dangerously-bypass-approvals-and-sandbox", has_session_placeholder=False,
    )
    sid_from_stderr = df._extract_session_id("", "WARN thread_id=dead-sub\nsession id: 019c1234-abcd-7000-8000-111122223333\n")
    sid_from_jsonl = df._extract_session_id(
        '{"type":"thread.started","thread_id":"019c9999-aaaa-7000-8000-444455556666"}\n'
        '{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}\n',
        "",
    )
    sid_flag_rejected = df._extract_session_id('{"session_id":"--dangerously-bypass-approvals-and-sandbox"}', "")
    sub_fresh = df._substitute_worker_argv(
        ["tool", "{session_id}", "{prompt_file}"],
        prompt_file="p.md", prompt_text="t", work_dir="w", wo_file="wo.md",
        writes=["a.py"], iteration=1, session_id="", session_args=[],
    )
    prompt_resume_r1 = df._build_prompt(
        wo="WO-21", wo_rel="work_orders/WO-21.md", writes=["src/m.py"],
        iteration=1, max_iters=2, feedback_summary=None, fails_text="REVIEW_FINDING_R1",
        continuing_session=True, raw_findings=None,
    )
    r_bad_cli_sid = subprocess.run(
        [PY, str(tool), "--root", str(repo_sh), "--wo", "WO-21", "--base", base_sh, "--round", "r2",
         "--worker-cmd", f'"{PY}" "{ok_worker}"',
         "--session-mode", "continue", "--session-id", "--dangerously-bypass", "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    wt_dir = base / "hw240_linked_wt"
    git(repo_sh, "worktree", "add", "-q", "-b", "wt-h240", str(wt_dir))
    r_wt_sh = subprocess.run(
        [PY, str(tool), "--root", str(wt_dir), "--wo", "WO-21", "--base", base_sh, "--round", "r3",
         "--worker-cmd", f'"{PY}" "{ok_worker}"',
         "--session-mode", "continue", "--session-id", "shared-sess-99", "--skip-preflight"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "H240-06 (r1 F2) codex resume 옵션 순서 · 세션 ID 안전 검증/추출 · 빈 {session_id} 생략 · 1회차 재개 fails · 링크드 워크트리 공유 차단",
        codex_opts_argv == ["codex", "exec", "-s", "workspace-write", "-C", "/wd", "--full-auto", "resume", "codex-sess-2", "prompt.md"]
        and codex_bad_flag == ["codex", "exec", "-s", "workspace-write", "prompt.md"]
        and sid_from_stderr == "019c1234-abcd-7000-8000-111122223333"
        and sid_from_jsonl == "019c9999-aaaa-7000-8000-444455556666"
        and sid_flag_rejected == ""
        and sub_fresh == ["tool", "p.md"]
        and "REVIEW_FINDING_R1" in prompt_resume_r1
        and "기억이 아니라 지금 파일을 다시 읽어라." in prompt_resume_r1
        and r_bad_cli_sid.returncode == 2
        and r_wt_sh.returncode == 2
        and "세션 공유 차단" in r_wt_sh.stderr,
        f"codex={codex_opts_argv} bad_sid={sid_flag_rejected!r} stderr_sid={sid_from_stderr!r} "
        f"jsonl_sid={sid_from_jsonl!r} sub_fresh={sub_fresh} bad_cli={r_bad_cli_sid.returncode} wt={r_wt_sh.returncode}:{r_wt_sh.stderr!r}",
    ))

    # H240-07 (rev-h240-r1 F3): stop-signal false positives & false negatives (plain-text JSON snippet, codex JSONL)
    fp1 = df._detect_worker_stop_signal("status: done\nsummary: 검토 지적(조건식 잘못됨) 수정 완료\n")
    fp2 = df._detect_worker_stop_signal("status: done\nsummary: 지적된 오탐 분기를 수정했습니다.\n")
    fp3 = df._detect_worker_stop_signal("status: done\nsummary: 이전 지적에서 계산이 틀렸던 부분을 고쳤습니다.\n")
    fp4 = df._detect_worker_stop_signal("status: done\nself_decided:\n  - status: blocked 일 때 빈 목록 반환\n")
    plain_json_snip = 'status: blocked\nsummary: test expects\n{"message": "ok"}\n'
    ext_plain = df._extract_worker_response(plain_json_snip, "")
    fn_plain = df._detect_worker_stop_signal(ext_plain, raw_stdout=plain_json_snip)
    codex_jsonl = (
        '{"type":"thread.started","thread_id":"019c1111-2222-7333-8444-555566667777"}\n'
        '{"type":"item.completed","item":{"type":"agent_message","text":"status: blocked\\nsummary: spec conflict"}}\n'
    )
    ext_codex = df._extract_worker_response(codex_jsonl, "")
    fn_codex = df._detect_worker_stop_signal(ext_codex, raw_stdout=codex_jsonl)
    rows.append((
        "H240-07 (r1 F3) status: done 오탐 방지 · 평문 내 JSON 조각 보존 · codex exec --json 중첩 blocked 탐지",
        all(x[0] is None for x in (fp1, fp2, fp3, fp4))
        and "status: blocked" in ext_plain
        and fn_plain[0] == "blocked"
        and "status: blocked" in ext_codex
        and fn_codex[0] == "blocked",
        f"fps={(fp1, fp2, fp3, fp4)} ext_plain={ext_plain!r} fn_plain={fn_plain} ext_codex={ext_codex!r} fn_codex={fn_codex}",
    ))

    # H240-08 (rev-h240-r1 F4): branch coverage -> / exit & prefixed ERROR:/FAIL: lines stripped; assertions kept
    cov_branch_detail = (
        "FAILED tests/test_x.py::test_rate - AssertionError: assert '10%' == '15%'\n"
        "FAILED tests/test_x.py::test_recover_after_drop - AssertionError: expected True got False\n"
        "---------- coverage: platform linux, python 3.12 ----------\n"
        "Name        Stmts   Miss Branch BrPart  Cover   Missing\n"
        "src/x.py       20      0      6      1    96%   14->17\n"
        "src/y.py       10      0      4      1    93%   20->exit\n"
        "TOTAL          30      0     10      2    95%\n"
        "ERROR: Coverage failure: total of 95 is less than fail-under=100\n"
        "FAIL: Required test coverage of 100% not reached. Total coverage: 95.00%\n"
        "FAIL: branch coverage 95.0% < 100.0%\n"
    )
    summ_f4 = df.summarize_feedback({"passed": False, "gates": [{"id": "G2", "passed": False, "detail": cov_branch_detail}]})
    raw_f4 = df._format_raw_findings({"passed": False, "gates": [{"id": "G2", "passed": False, "detail": cov_branch_detail}]})
    rows.append((
        "H240-08 (r1 F4) 분기 커버리지 ->/exit 및 ERROR:/FAIL: 접두 줄 차단, 단언 '10%'=='15%' · test_recover 보존",
        all(x in summ_f4 and x in raw_f4 for x in ("'10%' == '15%'", "test_recover_after_drop"))
        and all(x not in summ_f4 and x not in raw_f4 for x in ("96%", "93%", "95%", "14->17", "20->exit", "fail-under", "Required test coverage", "branch coverage")),
        f"summ={summ_f4!r} raw={raw_f4!r}",
    ))

    # H240-09 (rev-h240-r1 F5 + r2 F2): §3 edge cases + §2 root-level files + §3 multi-dot root files
    ec1 = df._extract_section_paths("## 3. 만들 것\n\n### 쓸 수 있는 파일 (이 밖은 수정하지 않는다)\n```\nsrc/a.py\n```\n", 3)
    ec2 = df._extract_section_paths("## 3. 만들 파일\n- `src/a.py`\n\n### 공개 API\n- `foo()`\n", 3)
    ec3 = df._extract_section_paths("## 3. 쓰기\n- `src/a.py`: `pkg.a.MyError` 예외\n", 3)
    ec4 = df._extract_section_paths("## 3. 만들 것\n\n### 쓸 수 있는 파일\n```\nsrc/a.py\n```\n주의: `parse_item` 만 추가\n", 3)
    ec5 = df._extract_section_paths("## 3. 만들 것\n\n### 쓸 수 있는 파일\n```\n- src/a.py\n```\n", 3)
    ec6 = df._extract_section_paths("## 3. 쓰기\n- `src/a.py`\n```python\nclass Foo:\n    pass\n```\n", 3)
    ec_s2_root = df._extract_section_paths(
        "## 2. 읽을 수 있는 것\n- `vite.config.ts`\n- `tsconfig.build.json`\n- `.eslintrc.json`\n- `.env.example`\n- `CODEOWNERS`\n",
        2,
    )
    ec_s3_multidot = df._extract_section_paths(
        "## 3. 만들 것\n\n### 쓸 수 있는 파일\n- `vite.config.ts`\n- `tsconfig.app.json`\n- `.eslintrc.json`\n- `pkg.a.MyError`\n",
        3,
    )
    rows.append((
        "H240-09 (r1 F5 + r2 F2) _extract_section_paths §3 6가지 엣지 + §2 루트 파일 + §3 다중 점 루트 파일",
        ec1 == ["src/a.py"]
        and ec2 == ["src/a.py"]
        and ec3 == ["src/a.py"]
        and ec4 == ["src/a.py"]
        and ec5 == ["src/a.py"]
        and ec6 == ["src/a.py"]
        and ec_s2_root == ["vite.config.ts", "tsconfig.build.json", ".eslintrc.json", ".env.example", "CODEOWNERS"]
        and ec_s3_multidot == ["vite.config.ts", "tsconfig.app.json", ".eslintrc.json"],
        f"ec1={ec1} ec2={ec2} ec3={ec3} ec4={ec4} ec5={ec5} ec6={ec6} s2={ec_s2_root} s3={ec_s3_multidot}",
    ))

    # H240-10 (rev-h240-r2 F1 + F3): response_text status precedence, bullet status, English/Korean dispute,
    # codex exec extra value flags & stdin '-'
    env_blk = '{"status": "ok", "session_id": "s1", "response": "status: blocked\\nsummary: two tests contradict"}'
    r_env_blk = df._detect_worker_stop_signal(df._extract_worker_response(env_blk, ""), raw_stdout=env_blk)
    env_turn_blk = (
        '{"type":"item.completed","item":{"type":"agent_message","text":"status: blocked\\nsummary: conflict"}}\n'
        '{"type":"turn.completed","status":"completed"}\n'
    )
    r_turn_blk = df._detect_worker_stop_signal(df._extract_worker_response(env_turn_blk, ""), raw_stdout=env_turn_blk)
    env_done = '{"status": "completed", "result": "status: done\\nsummary: 검토 지적이 잘못됨을 확인해 수정 완료"}'
    r_env_done = df._detect_worker_stop_signal(df._extract_worker_response(env_done, ""), raw_stdout=env_done)
    r_bullet_blk = df._detect_worker_stop_signal("- status: blocked\n")
    r_bullet_blk_bold = df._detect_worker_stop_signal("- **status**: `blocked`\n")
    r_bullet_done = df._detect_worker_stop_signal("- status: done\nsummary: 검토 지적 잘못됨 수정\n")
    r_en_dsp1 = df._detect_worker_stop_signal("The review finding is factually wrong because the lock is held.")
    r_en_dsp2 = df._detect_worker_stop_signal("This gate finding was factually incorrect.")
    r_ko_dsp = df._detect_worker_stop_signal("검토 지적 사항이 사실과 다름: 비동기 완료 전 검사")
    r_prose_status = df._detect_worker_stop_signal("status: blocked 일 때 빈 목록을 반환하도록 고쳤습니다.")
    codex_oss = df._apply_session_args(
        ["codex", "exec", "--oss", "--local-provider", "ollama", "prompt.md"],
        backend="codex", resume_session_id="sid1", has_session_placeholder=False,
    )
    codex_stdin = df._apply_session_args(
        ["codex", "exec", "-s", "workspace-write", "-"],
        backend="codex", resume_session_id="sid1", has_session_placeholder=False,
    )
    rows.append((
        "H240-10 (r2 F1+F3) 응답 status 우선 · 불릿 status · 영문/한글 이의 · codex 6개 값 옵션 및 stdin '-'",
        r_env_blk[0] == "blocked"
        and r_turn_blk[0] == "blocked"
        and r_env_done[0] is None
        and r_bullet_blk[0] == "blocked"
        and r_bullet_blk_bold[0] == "blocked"
        and r_bullet_done[0] is None
        and r_en_dsp1[0] == "dispute"
        and r_en_dsp2[0] == "dispute"
        and r_ko_dsp[0] == "dispute"
        and r_prose_status[0] is None
        and codex_oss == ["codex", "exec", "--oss", "--local-provider", "ollama", "resume", "sid1", "prompt.md"]
        and codex_stdin == ["codex", "exec", "-s", "workspace-write", "resume", "sid1", "-"],
        f"env_blk={r_env_blk} turn_blk={r_turn_blk} env_done={r_env_done} "
        f"bullets={(r_bullet_blk, r_bullet_blk_bold, r_bullet_done)} "
        f"dsp={(r_en_dsp1, r_en_dsp2, r_ko_dsp)} prose={r_prose_status} "
        f"oss={codex_oss} stdin={codex_stdin}",
    ))
    return rows


def cases_hw20_hw26(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    # H231-U04: delegate_feedback.py resolves worker_argv[0] via shutil.which (keeping shell=False)
    #           and reports PATH hint on FileNotFoundError
    import importlib.util
    import io
    import os
    from contextlib import redirect_stderr
    from unittest.mock import patch

    u04 = make_repo(base, "h231-u04")
    (u04 / "src").mkdir(exist_ok=True)
    (u04 / "src" / "a.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    (u04 / "config" / "roles.toml").write_text(
        '[roles.implementer]\nallow = ["src/**"]\ndeny = ["tests/**"]\n',
        encoding="utf-8",
        newline="\n",
    )
    (u04 / "work_orders").mkdir(exist_ok=True)
    (u04 / "work_orders" / "WO-U04.md").write_text(
        "# WO-U04\n\n## 2. 읽을 수 있는 파일\n- `src/a.py`\n\n## 3. 만들 파일\n- `src/a.py`\n",
        encoding="utf-8",
        newline="\n",
    )
    git(u04, "add", "-A")
    git(u04, "commit", "-qm", "init u04")
    spec_df = importlib.util.spec_from_file_location("df_u04_mod", ROOT / "adapters/tools/delegate_feedback.py")
    assert spec_df and spec_df.loader
    df_mod = importlib.util.module_from_spec(spec_df)
    spec_df.loader.exec_module(df_mod)
    real_popen = subprocess.Popen
    seen_worker_calls: list[tuple[list[str], bool]] = []

    def fake_worker_popen(cmd, *args, **kwargs):
        c = [str(x) for x in cmd] if isinstance(cmd, (list, tuple)) else []
        if c and c[0] == "/fake/resolved/codex.cmd":
            seen_worker_calls.append((c, bool(kwargs.get("shell"))))
            raise FileNotFoundError("no such file")
        return real_popen(cmd, *args, **kwargs)

    u04_err = io.StringIO()
    with patch.object(df_mod.shutil, "which", return_value="/fake/resolved/codex.cmd") as mock_which, \
            patch.object(df_mod.subprocess, "Popen", side_effect=fake_worker_popen), \
            redirect_stderr(u04_err):
        rc_u04 = df_mod.main([
            "--wo", "WO-U04", "--base", "HEAD", "--round", "1",
            "--worker-cmd", "fakeagent {prompt_file}",
            "--root", str(u04),
            "--work-dir", str(base / "h231-u04-wt"),
            "--max-iters", "1",
            "--skip-preflight",
        ])
    u04_txt = u04_err.getvalue()
    # F01: Windows .cmd shim with cmd.exe metacharacter in argument must be refused WITHOUT executing injected command
    cmd_ok = True
    cmd_detail = "posix-skip"
    if os.name == "nt":
        u04_cmd = make_repo(base, "h231-u04-cmd")
        (u04_cmd / "src").mkdir(exist_ok=True)
        (u04_cmd / "src" / "R&D_u04_sample.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
        (u04_cmd / "config" / "roles.toml").write_text(
            '[roles.implementer]\nallow = ["src/**"]\ndeny = ["tests/**"]\n',
            encoding="utf-8",
            newline="\n",
        )
        (u04_cmd / "work_orders").mkdir(exist_ok=True)
        (u04_cmd / "work_orders" / "WO-U04C.md").write_text(
            "# WO-U04C\n\n## 2. 읽을 수 있는 파일\n- `src/R&D_u04_sample.py`\n\n## 3. 만들 파일\n- `src/R&D_u04_sample.py`\n",
            encoding="utf-8",
            newline="\n",
        )
        git(u04_cmd, "add", "-A")
        git(u04_cmd, "commit", "-qm", "init u04 cmd")
        shim = base / "fake_worker_u04.cmd"
        marker = base / "injected_u04.txt"
        shim.write_text(f'@echo off\r\necho ran>"{marker}"\r\n', encoding="utf-8")
        cmd_err = io.StringIO()
        with redirect_stderr(cmd_err):
            rc_cmd = df_mod.main([
                "--wo", "WO-U04C", "--base", "HEAD", "--round", "1",
                "--worker-cmd", f"{shim.as_posix()} {{writes}}",
                "--root", str(u04_cmd),
                "--work-dir", str(base / "h231-u04-cmd-wt"),
                "--max-iters", "1",
                "--skip-preflight",
            ])
        cmd_msg = cmd_err.getvalue()
        cmd_ok = rc_cmd == 2 and not marker.exists() and "보안 차단" in cmd_msg
        cmd_detail = f"rc={rc_cmd} marker={marker.exists()} msg={cmd_msg[-160:]!r}"

    rows.append((
        "H231-U04 delegate_feedback.py shutil.which 해석(shell=False 유지) · PATH 힌트 · Windows .cmd 메타문자 차단",
        rc_u04 == 2
        and mock_which.called
        and len(seen_worker_calls) == 1
        and seen_worker_calls[0][1] is False
        and "PATH" in u04_txt
        and cmd_ok,
        f"rc={rc_u04} calls={seen_worker_calls} err={u04_txt[-160:]!r} cmd={cmd_detail}",
    ))
    return rows


def cases_h329_review(base: Path) -> list[tuple[str, bool, str]]:
    """WO-H329 독립 검토 회귀: slice override/미등록 · feedback 게이트 검증 · 오타 스크립트 · 보호 보고서 · 오래된 커버리지."""
    rows: list[tuple[str, bool, str]] = []
    repo = base / "h329_rg"
    repo.mkdir(parents=True, exist_ok=True)
    for folder in ("harness", "adapters"):
        shutil.copytree(ROOT / folder, repo / folder, ignore=shutil.ignore_patterns("__pycache__", "selftest"))
    (repo / "config").mkdir()
    (repo / "reports").mkdir()
    (repo / "config/gates.toml").write_text(
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "unit"\ncmd = ["python", "-c", "raise SystemExit(0)"]\n\n'
        '[[gate]]\nid = "G3"\nname = "cov"\nkind = "coverage"\nreport = "reports/coverage.json"\nmin_branch_percent = {"src" = 80}\n\n'
        '[[gate]]\nid = "G7"\nname = "lint"\ncmd = ["python", "-c", "raise SystemExit(0)"]\n',
        encoding="utf-8", newline="\n",
    )
    (repo / "config/slices.toml").write_text(
        '[slice.S1]\n[slice.S1.override.G2]\ncmd = ["python", "-c", "raise SystemExit(1)"]\n',
        encoding="utf-8", newline="\n",
    )
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")

    def rg(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([PY, "-B", "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", *args],
                              cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")

    r_ovr = rg("--slice", "S1", "--only", "G2")
    r_unk = rg("--slice", "NO_SUCH_SLICE", "--only", "G2")
    rows.append((
        "H329-R02 --slice override 반영(G2 실패) 및 미등록 슬라이스 종료 2",
        r_ovr.returncode == 1 and r_unk.returncode == 2,
        f"ovr={r_ovr.returncode} unk={r_unk.returncode} {r_ovr.stdout[-120:]}{r_unk.stderr[-120:]}",
    ))

    r_fb_out = rg("--feedback", "--only", "G7")
    (repo / "config/gates.toml").write_text(
        '[harness]\nadapter = "python"\nfeedback_gates = ["G3"]\n\n'
        '[[gate]]\nid = "G2"\nname = "unit"\ncmd = ["python", "-c", "raise SystemExit(0)"]\n\n'
        '[[gate]]\nid = "G3"\nname = "cov"\nkind = "coverage"\nreport = "reports/coverage.json"\nmin_branch_percent = {"src" = 80}\n',
        encoding="utf-8", newline="\n",
    )
    r_fb_cov = rg("--feedback")
    (repo / "config/gates.toml").write_text(
        '[harness]\nadapter = "python"\nfeedback_gates = []\n\n'
        '[[gate]]\nid = "G2"\nname = "unit"\ncmd = ["python", "-c", "raise SystemExit(0)"]\n',
        encoding="utf-8", newline="\n",
    )
    r_fb_empty = rg("--feedback")
    rows.append((
        "H329-R03 --feedback: 허용 목록 밖 --only · coverage · 빈 feedback_gates 모두 종료 2",
        r_fb_out.returncode == 2 and r_fb_cov.returncode == 2 and r_fb_empty.returncode == 2,
        f"out={r_fb_out.returncode} cov={r_fb_cov.returncode} empty={r_fb_empty.returncode}",
    ))

    (repo / "config/gates.toml").write_text(
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "typo"\ncmd = ["python", "harness/doctorr.py"]\n\n'
        '[[gate]]\nid = "G3"\nname = "cov"\nkind = "coverage"\nreport = "reports/coverage.json"\nmin_branch_percent = {"src" = 80}\n',
        encoding="utf-8", newline="\n",
    )
    r_typo = rg("--only", "G2")
    rows.append((
        "H329-R04 없는 harness 스크립트 오타(harness/doctorr.py)는 SKIP 이 아니라 실패",
        r_typo.returncode == 1 and "SKIP" not in r_typo.stdout,
        f"rc={r_typo.returncode} out={r_typo.stdout[-160:]}",
    ))

    gate_rep = repo / "reports/gate_report.json"
    gate_rep.write_text('{"keep": true}\n', encoding="utf-8", newline="\n")
    (repo / "config/gates.toml").write_text(
        '[harness]\nadapter = "python"\nfeedback_gates = ["G2"]\n\n'
        '[[gate]]\nid = "G2"\nname = "badrep"\ncmd = ["python", "-c", "raise SystemExit(0)"]\ntest_report = "reports/gate_report.json"\n\n'
        '[[gate]]\nid = "G3"\nname = "cov"\nkind = "coverage"\nreport = "reports/coverage.json"\nmin_branch_percent = {"src" = 80}\n',
        encoding="utf-8", newline="\n",
    )
    r_prot = rg("--feedback")
    rows.append((
        "H329-R05 --feedback test_report 가 gate_report.json 이면 종료 2 · 파일 보존",
        r_prot.returncode == 2 and gate_rep.is_file() and '"keep": true' in gate_rep.read_text(encoding="utf-8"),
        f"rc={r_prot.returncode} exists={gate_rep.is_file()} err={r_prot.stderr[-160:]}",
    ))

    cov_rep = repo / "reports/coverage.json"
    cov_rep.write_text(json.dumps({"files": {"src/a.py": {"summary": {"num_branches": 2, "covered_branches": 2, "num_statements": 2, "covered_lines": 2}}}}), encoding="utf-8", newline="\n")
    r_stale = rg("--only", "G3")
    rows.append((
        "H329-R06 --only G3 는 이전에 남은 coverage.json 을 지우고 실패한다",
        r_stale.returncode == 1 and not cov_rep.exists(),
        f"rc={r_stale.returncode} exists={cov_rep.exists()} out={r_stale.stdout[-160:]}",
    ))
    return rows


def main() -> int:
    os.environ["HARNESS_LIVE_DISABLE"] = "1"
    rows: list[tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory(prefix="h216-c-") as td:
        base = Path(td)
        rows += cases_hw21(base)
        rows += cases_hw20_hw26(base)
        rows += cases_h329_review(base)
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(f"{'OK ' if ok else 'BAD'} {name}" + ("" if ok else f"  — {detail[:320]}"))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
