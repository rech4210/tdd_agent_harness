"""WO-H286 자기 검사: 연결된 git 작업 폴더(worktree) 점검 · 정리 사례 W01..W21.

모든 변형 테스트는 tempfile.TemporaryDirectory 안에서만 수행해 실제 저장소를 건드리지 않는다.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
HARNESS_DIR = ROOT / "harness"
WORKTREE_SCRIPT = HARNESS_DIR / "worktree_clean.py"
CLI_SCRIPT = HARNESS_DIR / "cli.py"

EXPECTED_TOP_KEYS = {
    "mode",
    "apply",
    "delete_branch",
    "primary",
    "base",
    "counts",
    "worktrees",
    "removed",
    "skipped",
    "errors",
}
EXPECTED_BASE_KEYS = {"ref", "sha", "branch"}
EXPECTED_COUNT_KEYS = {"total", "main", "safe", "keep", "prunable"}
EXPECTED_WT_KEYS = {"path", "branch", "head", "classification", "safe", "reasons"}


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass


def _norm(p: Path | str) -> Path:
    path = Path(p)
    try:
        resolved = path.resolve()
    except OSError:
        resolved = Path(os.path.abspath(str(path)))
    if os.name == "nt":
        return Path(os.path.normcase(os.path.abspath(str(resolved))))
    return resolved


def _force_remove_tree(path: Path) -> None:
    def _on_err(func: Callable[[str], Any], target: str, _exc: BaseException) -> None:
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        func(target)

    shutil.rmtree(path, onexc=_on_err)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _git_ok(cwd: Path, *args: str) -> str:
    proc = _git(cwd, *args)
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} 실패 (rc={proc.returncode}): {proc.stderr or proc.stdout}")
    return proc.stdout.strip()


def _init_repo(tmp_dir: Path) -> Path:
    repo = tmp_dir / "repo"
    repo.mkdir()
    _git_ok(repo, "init")
    _git_ok(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git_ok(repo, "config", "user.name", "Selftest User")
    _git_ok(repo, "config", "user.email", "selftest@example.com")
    _git_ok(repo, "config", "core.autocrlf", "false")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    _git_ok(repo, "add", "README.md")
    _git_ok(repo, "commit", "-m", "init")
    return repo


def _child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    if extra:
        env.update(extra)
    return env


def _run_wt(
    cwd: Path,
    *args: str,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(WORKTREE_SCRIPT), *args],
        cwd=cwd,
        env=_child_env(extra_env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _run_cli(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(CLI_SCRIPT), *args],
        cwd=cwd,
        env=_child_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _find_wt(doc: dict[str, Any], target: Path) -> dict[str, Any]:
    want = _norm(target)
    for wt in doc["worktrees"]:
        if _norm(wt["path"]) == want:
            return wt
    raise AssertionError(f"작업 폴더를 찾지 못함: {target} (목록: {[w['path'] for w in doc['worktrees']]})")


def _assert_schema(doc: dict[str, Any]) -> None:
    assert set(doc.keys()) == EXPECTED_TOP_KEYS, f"상위 키 불일치: {set(doc.keys())}"
    assert set(doc["base"].keys()) == EXPECTED_BASE_KEYS, f"base 키 불일치: {set(doc['base'].keys())}"
    assert set(doc["counts"].keys()) == EXPECTED_COUNT_KEYS, f"counts 키 불일치: {set(doc['counts'].keys())}"
    for wt in doc["worktrees"]:
        assert set(wt.keys()) == EXPECTED_WT_KEYS, f"worktree 키 불일치: {set(wt.keys())}"


def _branch_exists(repo: Path, branch: str) -> bool:
    return _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0


def _add_merged_worktree(repo: Path, wt_path: Path, branch: str, filename: str) -> None:
    _git_ok(repo, "worktree", "add", "-b", branch, str(wt_path), "main")
    (wt_path / filename).write_text(f"content for {branch}\n", encoding="utf-8")
    _git_ok(wt_path, "add", filename)
    _git_ok(wt_path, "commit", "-m", f"feat: {branch}")
    _git_ok(repo, "merge", "--no-ff", branch, "-m", f"merge: {branch}")


def case_w01() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_safe = tmp / "wt_safe"
        _add_merged_worktree(repo, wt_safe, "feat/safe", "safe.txt")

        p_status = _run_wt(repo, "status", "--json")
        assert p_status.returncode == 0, p_status.stderr
        doc = json.loads(p_status.stdout)
        _assert_schema(doc)
        assert doc["mode"] == "status"
        assert doc["apply"] is False
        assert doc["delete_branch"] is False
        assert doc["base"]["branch"] == "main"
        assert doc["counts"] == {"total": 2, "main": 1, "safe": 1, "keep": 0, "prunable": 0}
        entry = _find_wt(doc, wt_safe)
        assert entry["classification"] == "safe" and entry["safe"] is True and entry["reasons"] == []

        p_preview_txt = _run_wt(repo, "clean")
        assert p_preview_txt.returncode == 0, p_preview_txt.stderr
        assert "안내: 미리보기만 실행했습니다. 실제로 정리하려면 같은 명령에 --apply 를 붙이세요." in p_preview_txt.stdout
        assert wt_safe.is_dir() and _branch_exists(repo, "feat/safe")

        p_preview_json = _run_wt(repo, "clean", "--json")
        assert p_preview_json.returncode == 0, p_preview_json.stderr
        cdoc = json.loads(p_preview_json.stdout)
        _assert_schema(cdoc)
        assert cdoc["mode"] == "clean" and cdoc["apply"] is False and cdoc["removed"] == []
        assert wt_safe.is_dir() and _branch_exists(repo, "feat/safe")


def case_w02() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_merged = tmp / "wt_merged"
        _add_merged_worktree(repo, wt_merged, "feat/merged", "m.txt")

        wt_detached = tmp / "wt_detached"
        _git_ok(repo, "worktree", "add", "--detach", str(wt_detached), "main")

        wt_unmerged = tmp / "wt_unmerged"
        _git_ok(repo, "worktree", "add", "-b", "feat/keep", str(wt_unmerged), "main")
        (wt_unmerged / "u.txt").write_text("unmerged\n", encoding="utf-8")
        _git_ok(wt_unmerged, "add", "u.txt")
        _git_ok(wt_unmerged, "commit", "-m", "wip")

        p = _run_wt(repo, "clean", "--apply", "--json")
        assert p.returncode == 0, p.stderr
        doc = json.loads(p.stdout)
        _assert_schema(doc)
        assert doc["apply"] is True and doc["delete_branch"] is False
        assert len(doc["removed"]) == 2
        assert all(item["branch_deleted"] is False for item in doc["removed"])
        assert not wt_merged.exists()
        assert not wt_detached.exists()
        assert wt_unmerged.is_dir()
        assert _branch_exists(repo, "feat/merged")
        assert _branch_exists(repo, "feat/keep")


def case_w03() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_del = tmp / "wt_del"
        _add_merged_worktree(repo, wt_del, "feat/delme", "del.txt")

        p = _run_wt(repo, "clean", "--delete-branch", "--apply", "--json")
        assert p.returncode == 0, p.stderr
        doc = json.loads(p.stdout)
        assert len(doc["removed"]) == 1
        assert doc["removed"][0]["branch"] == "feat/delme"
        assert doc["removed"][0]["branch_deleted"] is True
        assert not wt_del.exists()
        assert not _branch_exists(repo, "feat/delme")
        assert _branch_exists(repo, "main")

        # 주 저장소가 detached 여도 기준 브랜치(main)는 절대 삭제하지 않는다
        _git_ok(repo, "checkout", "--detach", "HEAD")
        wt_main = tmp / "wt_main"
        _git_ok(repo, "worktree", "add", str(wt_main), "main")
        p2 = _run_wt(repo, "clean", "--base", "main", "--delete-branch", "--apply", "--json")
        assert p2.returncode == 0, p2.stderr
        doc2 = json.loads(p2.stdout)
        assert len(doc2["removed"]) == 1
        assert doc2["removed"][0]["branch_deleted"] is False
        assert _branch_exists(repo, "main")


def case_w04() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_ahead = tmp / "wt_ahead"
        _git_ok(repo, "worktree", "add", "-b", "feat/ahead", str(wt_ahead), "main")
        for idx in (1, 2):
            (wt_ahead / f"c{idx}.txt").write_text(f"commit {idx}\n", encoding="utf-8")
            _git_ok(wt_ahead, "add", f"c{idx}.txt")
            _git_ok(wt_ahead, "commit", "-m", f"ahead {idx}")

        p_st = _run_wt(repo, "status", "--json")
        assert p_st.returncode == 0, p_st.stderr
        entry = _find_wt(json.loads(p_st.stdout), wt_ahead)
        assert entry["classification"] == "keep" and entry["safe"] is False
        assert "미병합 커밋 2개" in entry["reasons"]

        p_cl = _run_wt(repo, "clean", "--apply", "--json")
        assert p_cl.returncode == 0, p_cl.stderr
        assert json.loads(p_cl.stdout)["removed"] == []
        assert wt_ahead.is_dir() and _branch_exists(repo, "feat/ahead")


def case_w05() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        for name in ("a.txt", "b.txt", "old_name.txt"):
            (repo / name).write_text(f"{name}\n", encoding="utf-8")
        _git_ok(repo, "add", "a.txt", "b.txt", "old_name.txt")
        _git_ok(repo, "commit", "-m", "add tracked files")

        wt_staged = tmp / "wt_staged"
        wt_unstaged = tmp / "wt_unstaged"
        wt_renamed = tmp / "wt_renamed"
        _git_ok(repo, "worktree", "add", "-b", "feat/staged", str(wt_staged), "main")
        _git_ok(repo, "worktree", "add", "-b", "feat/unstaged", str(wt_unstaged), "main")
        _git_ok(repo, "worktree", "add", "-b", "feat/renamed", str(wt_renamed), "main")

        (wt_staged / "a.txt").write_text("staged change\n", encoding="utf-8")
        _git_ok(wt_staged, "add", "a.txt")

        (wt_unstaged / "b.txt").write_text("unstaged change\n", encoding="utf-8")

        _git_ok(wt_renamed, "mv", "old_name.txt", "new_name.txt")

        p_st = _run_wt(repo, "status", "--json")
        assert p_st.returncode == 0, p_st.stderr
        doc = json.loads(p_st.stdout)
        for target in (wt_staged, wt_unstaged, wt_renamed):
            entry = _find_wt(doc, target)
            assert entry["classification"] == "keep" and entry["safe"] is False
            assert "미커밋 변경 1건" in entry["reasons"], f"{target.name} reasons={entry['reasons']}"

        p_cl = _run_wt(repo, "clean", "--apply", "--json")
        assert p_cl.returncode == 0, p_cl.stderr
        assert json.loads(p_cl.stdout)["removed"] == []
        assert wt_staged.is_dir() and wt_unstaged.is_dir() and wt_renamed.is_dir()


def case_w06() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_untracked = tmp / "wt_untracked"
        _add_merged_worktree(repo, wt_untracked, "feat/untracked", "tracked.txt")
        note = wt_untracked / "draft.txt"
        note.write_text("keep this draft", encoding="utf-8")

        p_st = _run_wt(repo, "status", "--json")
        assert p_st.returncode == 0, p_st.stderr
        entry = _find_wt(json.loads(p_st.stdout), wt_untracked)
        assert entry["classification"] == "keep" and entry["safe"] is False
        assert "추적 안 된 파일 1건" in entry["reasons"]

        p_cl = _run_wt(repo, "clean", "--apply", "--json")
        assert p_cl.returncode == 0, p_cl.stderr
        assert json.loads(p_cl.stdout)["removed"] == []
        assert wt_untracked.is_dir()
        assert note.read_text(encoding="utf-8") == "keep this draft"


def case_w07() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_locked = tmp / "wt_locked"
        _add_merged_worktree(repo, wt_locked, "feat/locked", "l.txt")
        _git_ok(repo, "worktree", "lock", "--reason", "실험 보관", str(wt_locked))

        p_st = _run_wt(repo, "status", "--json")
        assert p_st.returncode == 0, p_st.stderr
        entry = _find_wt(json.loads(p_st.stdout), wt_locked)
        assert entry["classification"] == "keep" and entry["safe"] is False
        assert any("잠긴 작업 폴더" in r and "실험 보관" in r for r in entry["reasons"]), entry["reasons"]

        p_cl = _run_wt(repo, "clean", "--apply", "--json")
        assert p_cl.returncode == 0, p_cl.stderr
        assert json.loads(p_cl.stdout)["removed"] == []
        assert wt_locked.is_dir()


def case_w08() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_cwd = tmp / "wt_cwd"
        _add_merged_worktree(repo, wt_cwd, "feat/cwd", "c.txt")
        sub = wt_cwd / "nested"
        sub.mkdir()

        p_st = _run_wt(sub, "status", "--json")
        assert p_st.returncode == 0, p_st.stderr
        doc = json.loads(p_st.stdout)
        assert _find_wt(doc, repo)["classification"] == "main"
        entry = _find_wt(doc, wt_cwd)
        assert entry["classification"] == "keep" and entry["safe"] is False
        assert "현재 작업 폴더" in entry["reasons"]

        p_cl = _run_wt(wt_cwd, "clean", "--apply", "--json")
        assert p_cl.returncode == 0, p_cl.stderr
        assert json.loads(p_cl.stdout)["removed"] == []
        assert wt_cwd.is_dir()


def case_w09() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_gone = tmp / "wt_gone"
        _add_merged_worktree(repo, wt_gone, "feat/gone", "g.txt")
        _force_remove_tree(wt_gone)
        assert not wt_gone.exists()

        p_st = _run_wt(repo, "status", "--json")
        assert p_st.returncode == 0, p_st.stderr
        doc = json.loads(p_st.stdout)
        assert doc["counts"]["prunable"] == 1
        entry = _find_wt(doc, wt_gone)
        assert entry["classification"] == "prunable" and entry["safe"] is False

        p_cl = _run_wt(repo, "clean", "--apply", "--json")
        assert p_cl.returncode == 0, p_cl.stderr
        cdoc = json.loads(p_cl.stdout)
        assert cdoc["removed"] == [] and cdoc["errors"] == []
        porcelain = _git_ok(repo, "worktree", "list", "--porcelain")
        assert "wt_gone" in porcelain


def case_w10() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_merge = tmp / "wt_merge"
        _add_merged_worktree(repo, wt_merge, "feat/merge", "mg.txt")
        dot_git_text = (wt_merge / ".git").read_text(encoding="utf-8").strip()
        assert dot_git_text.lower().startswith("gitdir:")
        raw_gitdir = dot_git_text[len("gitdir:") :].strip()
        gitdir = Path(raw_gitdir)
        if not gitdir.is_absolute():
            gitdir = (wt_merge / gitdir).resolve()
        head_sha = _git_ok(repo, "rev-parse", "HEAD")
        (gitdir / "MERGE_HEAD").write_text(head_sha + "\n", encoding="utf-8")

        p_st = _run_wt(repo, "status", "--json")
        assert p_st.returncode == 0, p_st.stderr
        entry = _find_wt(json.loads(p_st.stdout), wt_merge)
        assert entry["classification"] == "keep" and entry["safe"] is False
        assert any("진행 중인 git 작업" in r for r in entry["reasons"]), entry["reasons"]

        p_cl = _run_wt(repo, "clean", "--apply", "--json")
        assert p_cl.returncode == 0, p_cl.stderr
        assert json.loads(p_cl.stdout)["removed"] == []
        assert wt_merge.is_dir()


def case_w11() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_safe = tmp / "wt_safe"
        _add_merged_worktree(repo, wt_safe, "feat/basecheck", "b.txt")

        p_st = _run_wt(repo, "status", "--base", "nonexistent")
        assert p_st.returncode == 2, f"기대 rc=2, 실제={p_st.returncode}"
        assert p_st.stderr.strip() and "Traceback" not in p_st.stderr

        p_cl = _run_wt(repo, "clean", "--base", "nonexistent", "--apply")
        assert p_cl.returncode == 2, f"기대 rc=2, 실제={p_cl.returncode}"
        assert p_cl.stderr.strip() and "Traceback" not in p_cl.stderr
        assert wt_safe.is_dir() and _branch_exists(repo, "feat/basecheck")


def case_w12() -> None:
    # 1) cli.py worktree 및 wt 라우팅 (읽기 전용 --json / --help)
    for sub in ("worktree", "wt"):
        p_json = _run_cli(ROOT, sub, "--json")
        assert p_json.returncode == 0, f"cli.py {sub} --json 실패: {p_json.stderr}"
        doc = json.loads(p_json.stdout)
        _assert_schema(doc)
        assert doc["mode"] == "status"

        p_help = _run_cli(ROOT, sub, "--help")
        assert p_help.returncode == 0, f"cli.py {sub} --help 실패: {p_help.stderr}"
        assert "worktree_clean.py" in p_help.stdout

    # 2) TOCTOU 방어: 스캔 후 제거 직전 상태가 바뀐 작업 폴더는 건너뛴다
    h_str = str(HARNESS_DIR)
    if h_str not in sys.path:
        sys.path.insert(0, h_str)
    import worktree_clean

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt_race = tmp / "wt_race"
        _add_merged_worktree(repo, wt_race, "feat/race", "r.txt")

        def _turn_dirty(wt: dict[str, Any]) -> None:
            (Path(wt["path"]) / "late_file.txt").write_text("created just in time\n", encoding="utf-8")

        res = worktree_clean.clean_worktrees(
            repo,
            delete_branch=True,
            apply=True,
            cwd=repo,
            before_remove_hook=_turn_dirty,
        )
        _assert_schema(res)
        assert res["removed"] == []
        assert res["errors"] == []
        assert len(res["skipped"]) == 1
        assert res["skipped"][0]["reason"] == "실행 직전 상태 변경"
        assert any("추적 안 된 파일" in r for r in res["skipped"][0]["reasons"]), res["skipped"][0]["reasons"]
        assert wt_race.is_dir()
        assert (wt_race / "late_file.txt").is_file()
        assert _branch_exists(repo, "feat/race")


def _read_worktree_gitdir(wt_path: Path) -> Path:
    dot_git_text = (wt_path / ".git").read_text(encoding="utf-8").strip()
    assert dot_git_text.lower().startswith("gitdir:")
    raw_gitdir = dot_git_text[len("gitdir:") :].strip()
    gitdir = Path(raw_gitdir)
    if not gitdir.is_absolute():
        gitdir = (wt_path / gitdir).resolve()
    return gitdir


def _spawn_live_run_sleeper(
    harness_dir: Path,
    repo_root: Path,
    *,
    workdir: Path | None,
    scope: str | None,
    env: dict[str, str],
    cwd: Path,
) -> subprocess.Popen[str]:
    code = (
        "import sys, time\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import live_runs\n"
        "wd = sys.argv[3] or None\n"
        "sc = sys.argv[4] or None\n"
        "live_runs.start_run(sys.argv[2], tool='selftest', role='implementer', scope=sc, workdir=wd)\n"
        "print('READY', flush=True)\n"
        "time.sleep(60)\n"
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            "-c",
            code,
            str(harness_dir),
            str(repo_root),
            "" if workdir is None else str(workdir),
            "" if scope is None else scope,
        ],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    ready = proc.stdout.readline().strip()
    if ready != "READY":
        err = proc.stderr.read() if proc.stderr is not None else ""
        proc.terminate()
        proc.wait(timeout=5)
        raise AssertionError(f"live_runs 보조 프로세스 준비 실패: ready={ready!r}, stderr={err!r}")
    return proc


def _stop_proc(proc: subprocess.Popen[str] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def case_w13() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        fake_home = tmp / "fake_home"
        fake_home.mkdir()
        home_env = {
            "HOME": str(fake_home),
            "USERPROFILE": str(fake_home),
            "HARNESS_PARENT_RUN": "",
            "HARNESS_LIVE_DIR": "",
            "HARNESS_LIVE_ROOT": "",
            "HARNESS_LIVE_SCOPE": "",
        }
        repo = _init_repo(tmp)
        wt_active = tmp / "wt_active"
        wt_other = tmp / "wt_other"
        _add_merged_worktree(repo, wt_active, "feat/active", "active.txt")
        _add_merged_worktree(repo, wt_other, "feat/other", "other.txt")

        # 1) workdir=wt_active 인 실행 중인 작업은 wt_active 를 keep 으로 보호한다
        sleeper1: subprocess.Popen[str] | None = None
        try:
            sleeper1 = _spawn_live_run_sleeper(
                HARNESS_DIR,
                wt_active,
                workdir=wt_active,
                scope=None,
                env=_child_env(home_env),
                cwd=tmp,
            )
            assert any((fake_home / ".agent-harness" / "live").rglob("runs.jsonl")), "격리된 runs.jsonl 이 생성되지 않음"

            p_st = _run_wt(repo, "status", "--json", extra_env=home_env)
            assert p_st.returncode == 0, p_st.stderr
            doc = json.loads(p_st.stdout)
            _assert_schema(doc)
            e_active = _find_wt(doc, wt_active)
            assert e_active["classification"] == "keep" and e_active["safe"] is False
            assert "실행 중인 작업 있음" in e_active["reasons"], e_active["reasons"]

            e_other = _find_wt(doc, wt_other)
            assert e_other["classification"] == "safe" and e_other["safe"] is True

            p_cl = _run_wt(repo, "clean", "--apply", "--json", extra_env=home_env)
            assert p_cl.returncode == 0, p_cl.stderr
            cdoc = json.loads(p_cl.stdout)
            assert len(cdoc["removed"]) == 1 and _norm(cdoc["removed"][0]["path"]) == _norm(wt_other)
            assert wt_active.is_dir()
            assert not wt_other.exists()
        finally:
            _stop_proc(sleeper1)

        # 2) workdir=None (레거시 형식 · 비경로 scope='impl') 인 실행 중 작업은 fail-closed 로 보호한다
        sleeper2: subprocess.Popen[str] | None = None
        try:
            sleeper2 = _spawn_live_run_sleeper(
                HARNESS_DIR,
                repo,
                workdir=None,
                scope="impl",
                env=_child_env(home_env),
                cwd=tmp,
            )
            p_st2 = _run_wt(repo, "status", "--json", extra_env=home_env)
            assert p_st2.returncode == 0, p_st2.stderr
            doc2 = json.loads(p_st2.stdout)
            e_legacy = _find_wt(doc2, wt_active)
            assert e_legacy["classification"] == "keep" and e_legacy["safe"] is False
            assert "실행 중인 작업 위치 확인 불가" in e_legacy["reasons"], e_legacy["reasons"]

            p_cl2 = _run_wt(repo, "clean", "--apply", "--json", extra_env=home_env)
            assert p_cl2.returncode == 0, p_cl2.stderr
            assert json.loads(p_cl2.stdout)["removed"] == []
            assert wt_active.is_dir()
        finally:
            _stop_proc(sleeper2)


def case_w14() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        (repo / ".gitignore").write_text(".env\n.local-tools.json\n__pycache__/\n*.pyc\n", encoding="utf-8")
        _git_ok(repo, "add", ".gitignore")
        _git_ok(repo, "commit", "-m", "add gitignore")

        wt_env = tmp / "wt_env"
        wt_local = tmp / "wt_local"
        wt_cache = tmp / "wt_cache"
        _add_merged_worktree(repo, wt_env, "feat/env", "env.txt")
        _add_merged_worktree(repo, wt_local, "feat/local", "local.txt")
        _add_merged_worktree(repo, wt_cache, "feat/cache", "cache.txt")

        (wt_env / ".env").write_text("SECRET=keep\n", encoding="utf-8")
        (wt_local / ".local-tools.json").write_text('{"tool": "local"}\n', encoding="utf-8")
        cache_dir = wt_cache / "__pycache__"
        cache_dir.mkdir()
        (cache_dir / "a.pyc").write_bytes(b"\x00\x01\x02")

        p_st = _run_wt(repo, "status", "--json")
        assert p_st.returncode == 0, p_st.stderr
        doc = json.loads(p_st.stdout)
        _assert_schema(doc)

        e_env = _find_wt(doc, wt_env)
        assert e_env["classification"] == "keep" and e_env["safe"] is False
        assert any("무시된 파일" in r and ".env" in r for r in e_env["reasons"]), e_env["reasons"]

        e_local = _find_wt(doc, wt_local)
        assert e_local["classification"] == "keep" and e_local["safe"] is False
        assert any("무시된 파일" in r and ".local-tools.json" in r for r in e_local["reasons"]), e_local["reasons"]

        e_cache = _find_wt(doc, wt_cache)
        assert e_cache["classification"] == "safe" and e_cache["safe"] is True and e_cache["reasons"] == []

        p_cl = _run_wt(repo, "clean", "--apply", "--json")
        assert p_cl.returncode == 0, p_cl.stderr
        cdoc = json.loads(p_cl.stdout)
        assert len(cdoc["removed"]) == 1 and _norm(cdoc["removed"][0]["path"]) == _norm(wt_cache)
        assert not wt_cache.exists()
        assert wt_env.is_dir() and (wt_env / ".env").read_text(encoding="utf-8") == "SECRET=keep\n"
        assert wt_local.is_dir() and (wt_local / ".local-tools.json").read_text(encoding="utf-8") == '{"tool": "local"}\n'


def case_w15() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        (repo / ".gitignore").write_text(".wt/\n", encoding="utf-8")
        _git_ok(repo, "add", ".gitignore")
        _git_ok(repo, "commit", "-m", "ignore nested worktree dir")

        wt_a = tmp / "wt_a"
        _add_merged_worktree(repo, wt_a, "feat/outer", "outer.txt")

        (wt_a / ".wt").mkdir()
        wt_b = wt_a / ".wt" / "wt_b"
        _git_ok(repo, "worktree", "add", "-b", "feat/inner", str(wt_b), "main")
        (wt_b / "inner.txt").write_text("inner commit\n", encoding="utf-8")
        _git_ok(wt_b, "add", "inner.txt")
        _git_ok(wt_b, "commit", "-m", "wip inner")
        (wt_b / "draft.txt").write_text("inner draft\n", encoding="utf-8")

        p_st = _run_wt(repo, "status", "--json")
        assert p_st.returncode == 0, p_st.stderr
        doc = json.loads(p_st.stdout)
        _assert_schema(doc)

        e_a = _find_wt(doc, wt_a)
        assert e_a["classification"] == "keep" and e_a["safe"] is False
        assert "내부에 다른 작업 폴더 포함" in e_a["reasons"], e_a["reasons"]

        e_b = _find_wt(doc, wt_b)
        assert e_b["classification"] == "keep" and e_b["safe"] is False

        p_cl = _run_wt(repo, "clean", "--apply", "--json")
        assert p_cl.returncode == 0, p_cl.stderr
        cdoc = json.loads(p_cl.stdout)
        assert cdoc["removed"] == [] and cdoc["errors"] == []
        assert wt_a.is_dir() and wt_b.is_dir()
        assert (wt_b / "inner.txt").read_text(encoding="utf-8") == "inner commit\n"
        assert (wt_b / "draft.txt").read_text(encoding="utf-8") == "inner draft\n"


def case_w16() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        _git_ok(repo, "checkout", "-b", "dev")
        (repo / "dev.txt").write_text("dev work\n", encoding="utf-8")
        _git_ok(repo, "add", "dev.txt")
        _git_ok(repo, "commit", "-m", "dev commit")

        # 1) 주 저장소가 dev 에 있어도 보호 브랜치(main)는 --delete-branch 로 삭제하지 않는다
        wt_main = tmp / "wt_main"
        _git_ok(repo, "worktree", "add", str(wt_main), "main")

        p_prev = _run_wt(repo, "clean", "--delete-branch")
        assert p_prev.returncode == 0, p_prev.stderr
        assert "삭제 예정" not in p_prev.stdout, p_prev.stdout

        p_cl = _run_wt(repo, "clean", "--delete-branch", "--apply", "--json")
        assert p_cl.returncode == 0, p_cl.stderr
        doc = json.loads(p_cl.stdout)
        _assert_schema(doc)
        assert len(doc["removed"]) == 1
        assert doc["removed"][0]["branch"] == "main"
        assert doc["removed"][0]["branch_deleted"] is False
        assert not wt_main.exists()
        assert _branch_exists(repo, "main")

        # 2) REVERT_HEAD 및 sequencer 디렉터리가 있으면 keep 유지
        wt_rev = tmp / "wt_rev"
        wt_seq = tmp / "wt_seq"
        _git_ok(repo, "worktree", "add", "-b", "feat/revert", str(wt_rev), "dev")
        _git_ok(repo, "worktree", "add", "-b", "feat/seq", str(wt_seq), "dev")
        head_sha = _git_ok(repo, "rev-parse", "HEAD")

        gitdir_rev = _read_worktree_gitdir(wt_rev)
        (gitdir_rev / "REVERT_HEAD").write_text(head_sha + "\n", encoding="utf-8")

        gitdir_seq = _read_worktree_gitdir(wt_seq)
        (gitdir_seq / "sequencer").mkdir()
        (gitdir_seq / "sequencer" / "todo").write_text(f"pick {head_sha}\n", encoding="utf-8")

        p_st2 = _run_wt(repo, "status", "--json")
        assert p_st2.returncode == 0, p_st2.stderr
        doc2 = json.loads(p_st2.stdout)
        for target in (wt_rev, wt_seq):
            entry = _find_wt(doc2, target)
            assert entry["classification"] == "keep" and entry["safe"] is False
            assert any("진행 중인 git 작업" in r for r in entry["reasons"]), entry["reasons"]

        # 3) 다른 저장소를 가리키는 GIT_DIR/GIT_WORK_TREE 환경변수에 탈취되지 않는다
        other_repo = tmp / "other_repo"
        other_repo.mkdir()
        _git_ok(other_repo, "init")
        _git_ok(other_repo, "symbolic-ref", "HEAD", "refs/heads/main")
        _git_ok(other_repo, "config", "user.name", "Other User")
        _git_ok(other_repo, "config", "user.email", "other@example.com")
        (other_repo / "OTHER.md").write_text("other\n", encoding="utf-8")
        _git_ok(other_repo, "add", "OTHER.md")
        _git_ok(other_repo, "commit", "-m", "other init")

        wt_hijack = tmp / "wt_hijack"
        _git_ok(repo, "worktree", "add", "-b", "feat/hijack", str(wt_hijack), "dev")
        hijack_env = {
            "GIT_DIR": str(other_repo / ".git"),
            "GIT_WORK_TREE": str(other_repo),
        }

        p_hst = _run_wt(repo, "status", "--json", extra_env=hijack_env)
        assert p_hst.returncode == 0, p_hst.stderr
        hdoc = json.loads(p_hst.stdout)
        assert _norm(hdoc["primary"]) == _norm(repo)
        e_hijack = _find_wt(hdoc, wt_hijack)
        assert e_hijack["classification"] == "safe" and e_hijack["safe"] is True

        p_hcl = _run_wt(repo, "clean", "--apply", "--json", extra_env=hijack_env)
        assert p_hcl.returncode == 0, p_hcl.stderr
        hcl_doc = json.loads(p_hcl.stdout)
        assert _norm(hcl_doc["primary"]) == _norm(repo)
        assert len(hcl_doc["removed"]) == 1 and _norm(hcl_doc["removed"][0]["path"]) == _norm(wt_hijack)
        assert not wt_hijack.exists()
        assert wt_rev.is_dir() and wt_seq.is_dir()
        assert other_repo.is_dir()

        # 도움말에 skip-worktree 및 OS 분리 안내 포함 확인
        p_help = _run_wt(repo, "--help")
        assert p_help.returncode == 0 and "skip-worktree" in p_help.stdout
        assert "프로세스 공간" in p_help.stdout


def case_w17() -> None:
    """타 저장소 실행 기록의 workdir 이 내 작업 폴더를 가리키면 보호한다."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        live_dir = tmp / "live"
        repo = _init_repo(tmp)
        foreign_repo = tmp / "foreign_repo"
        foreign_repo.mkdir()
        _git_ok(foreign_repo, "init")
        wt_target = tmp / "wt_cross"
        _add_merged_worktree(repo, wt_target, "feat/cross", "c.txt")

        env = {**os.environ, "HARNESS_LIVE_DIR": str(live_dir)}
        proc = _spawn_live_run_sleeper(
            HARNESS_DIR,
            foreign_repo,
            workdir=wt_target,
            scope=None,
            env=env,
            cwd=wt_target,
        )
        try:
            p_st = _run_wt(repo, "status", "--json", extra_env={"HARNESS_LIVE_DIR": str(live_dir)})
            assert p_st.returncode == 0, p_st.stderr
            doc = json.loads(p_st.stdout)
            e = _find_wt(doc, wt_target)
            assert e["classification"] == "keep" and e["safe"] is False
            assert any("실행 중인 작업 있음" in r for r in e["reasons"]), e["reasons"]
        finally:
            _stop_proc(proc)


def case_w18() -> None:
    """타 저장소 레거시 workdir=None 실행은 내 저장소의 안전한 작업 폴더 정리를 막지 않는다."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        live_dir = tmp / "live"
        repo = _init_repo(tmp)
        foreign_repo = tmp / "foreign_repo"
        foreign_repo.mkdir()
        _git_ok(foreign_repo, "init")
        wt_clean = tmp / "wt_clean"
        _add_merged_worktree(repo, wt_clean, "feat/clean", "cl.txt")

        env = {**os.environ, "HARNESS_LIVE_DIR": str(live_dir)}
        proc = _spawn_live_run_sleeper(
            HARNESS_DIR,
            foreign_repo,
            workdir=None,
            scope="S1",
            env=env,
            cwd=foreign_repo,
        )
        try:
            p_st = _run_wt(repo, "status", "--json", extra_env={"HARNESS_LIVE_DIR": str(live_dir)})
            assert p_st.returncode == 0, p_st.stderr
            doc = json.loads(p_st.stdout)
            e = _find_wt(doc, wt_clean)
            assert e["classification"] == "safe" and e["safe"] is True, e
        finally:
            _stop_proc(proc)


def _assert_read_failure(entry: dict[str, Any], path: Path | None) -> None:
    reasons = entry["reasons"]
    assert any(reason.strip() for reason in reasons), entry
    if path is not None:
        assert any(str(path) in reason for reason in reasons), entry


def case_w19() -> None:
    """타 저장소 runs.jsonl 을 읽을 수 없으면 실패 경로를 보류 사유에 덧붙이고 fail-closed 로 안전 정리를 차단한다."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        live_dir = tmp / "live"
        bad_dir = live_dir / "deadbeefdeadbeef" / "runs.jsonl"
        bad_dir.mkdir(parents=True)  # 파일 자리에 디렉터리를 두어 OSError(읽기 실패)를 유도
        repo = _init_repo(tmp)
        wt_safe = tmp / "wt_safe"
        _add_merged_worktree(repo, wt_safe, "feat/failclosed", "fc.txt")

        p_st = _run_wt(repo, "status", "--json", extra_env={"HARNESS_LIVE_DIR": str(live_dir)})
        assert p_st.returncode == 0, p_st.stderr
        doc = json.loads(p_st.stdout)
        e = _find_wt(doc, wt_safe)
        assert e["classification"] == "keep" and e["safe"] is False
        _assert_read_failure(e, bad_dir)

        result = _run_wt(repo, "clean", "--apply", "--json", extra_env={"HARNESS_LIVE_DIR": str(live_dir)})
        assert result.returncode == 0, result.stderr
        applied = json.loads(result.stdout)
        assert applied["removed"] == [] and wt_safe.is_dir()
        _assert_read_failure(_find_wt(applied, wt_safe), bad_dir)


def case_w20() -> None:
    """자기 기록 · 목록 조회에 실패하면 정리를 거부하고, 아는 경로만 표시한다."""
    sys.path.insert(0, str(HARNESS_DIR))
    import live_runs
    import worktree_clean

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo = _init_repo(tmp)
        wt = tmp / "wt_safe"
        _add_merged_worktree(repo, wt, "feat/failpath", "fp.txt")

        def check(path: Path | None) -> None:
            doc = worktree_clean.clean_worktrees(repo, apply=True, cwd=repo)
            entry = _find_wt(doc, wt)
            assert not doc["removed"] and wt.is_dir()
            assert entry["classification"] == "keep" and not entry["safe"]
            _assert_read_failure(entry, path)

        with mock.patch.dict(os.environ, {"HARNESS_LIVE_DIR": str(tmp / "own")}):
            own = live_runs.live_runs_path(repo)
            own.mkdir(parents=True)
            check(own)
        blocked = tmp / "file"
        blocked.write_text("not a directory", encoding="utf-8")
        with mock.patch.dict(os.environ, {"HARNESS_LIVE_DIR": str(blocked)}):
            check(blocked)
        with mock.patch.object(live_runs, "live_runs_path", side_effect=OSError):
            check(None)


def case_w21() -> None:
    """자기·타 저장소 실행 기록 한 줄이 깨지면 제거 직전이라도 작업 폴더를 보존한다."""
    sys.path.insert(0, str(HARNESS_DIR))
    import live_runs
    import worktree_clean

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        repo, wt, live = _init_repo(tmp), tmp / "wt", tmp / "live"
        _add_merged_worktree(repo, wt, "feat/corrupt", "t.txt")
        with mock.patch.dict(os.environ, {"HARNESS_LIVE_DIR": str(live)}):
            own = live_runs.live_runs_path(repo)
            foreign = live / "deadbeefdeadbeef" / "runs.jsonl"
            good = '{"ev":"end","run":"done","note":"하나\u2028둘"}\r\n\n'.encode()
            # 자기 PID의 온전한 시작 행은 무시된다. 경로의 한 바이트만 깨뜨린다.
            record = {
                "ev": "start", "run": "active", "pid": os.getpid(),
                "pid_started": live_runs.process_started(os.getpid()), "workdir": str(wt / "probe"),
            }
            start = json.dumps(record).encode()
            cut = start[:-1]
            invalid = start.replace(b'probe"', b'prob\xff"') + b"\n"
            for path in (own, foreign):
                path.parent.mkdir(parents=True, exist_ok=True)
                for data in (good + cut, cut + b"\n" + good, invalid + good):
                    path.write_bytes(data)
                    entry = _find_wt(worktree_clean.inspect_worktrees(repo, cwd=repo), wt)
                    assert entry["classification"] == "keep" and not entry["safe"], entry
                    _assert_read_failure(entry, path)
                    doc = worktree_clean.clean_worktrees(repo, apply=True, cwd=repo)
                    assert not doc["removed"] and not doc["errors"] and wt.is_dir(), doc
                    _assert_read_failure(_find_wt(doc, wt), path)

                # JSON 자체는 유효해도 실행을 식별할 수 없는 행을 건너뛰면 안 된다.
                for item in ([], {}, dict(record, ev="starr"), dict(record, pid=True),
                             dict(record, pid_started=None), dict(record, workdir=17)):
                    path.write_text(json.dumps(item), encoding="utf-8")
                    state = worktree_clean._load_active_runs(repo)
                    assert state.read_failed and state.failed_path == path, (item, state)

                path.write_bytes(good + start)
                doc = worktree_clean.clean_worktrees(
                    repo, apply=True, cwd=repo, before_remove_hook=lambda _: path.write_bytes(cut)
                )
                assert not doc["removed"] and not doc["errors"] and wt.is_dir(), doc
                assert len(doc["skipped"]) == 1, doc
                _assert_read_failure(doc["skipped"][0], path)
                path.write_bytes(good)

            entry = _find_wt(worktree_clean.inspect_worktrees(repo, cwd=repo), wt)
            assert entry["classification"] == "safe" and entry["safe"], entry


CASES: list[tuple[str, Callable[[], None]]] = [
    ("W01: status/clean 기본 읽기 전용 · 미리보기 안내 · JSON 스키마", case_w01),
    ("W02: clean --apply 안전 항목(detached 포함)만 제거 및 브랜치 유지", case_w02),
    ("W03: clean --delete-branch --apply 병합 브랜치 삭제 및 기준 브랜치 보호", case_w03),
    ("W04: 미병합 커밋(ahead > 0) keep 유지", case_w04),
    ("W05: tracked 변경(staged/unstaged/renamed -z 파싱) keep 유지", case_w05),
    ("W06: 추적 안 된 파일만 있는 병합 작업 폴더 keep 유지 및 내용 보존", case_w06),
    ("W07: 잠긴 작업 폴더(lock --reason) keep 유지", case_w07),
    ("W08: 현재 작업 폴더(cwd 내부) keep 유지", case_w08),
    ("W09: 폴더 없는 prunable 작업 폴더 안전 분류 및 미삭제", case_w09),
    ("W10: 진행 중인 git 작업(MERGE_HEAD) keep 유지", case_w10),
    ("W11: 잘못된 --base 지정 시 종료 코드 2 및 변경 없음", case_w11),
    ("W12: cli.py worktree/wt 라우팅 및 TOCTOU 제거 직전 상태 변경 방어", case_w12),
    ("W13: 실행 중인 live_runs workdir 보호 및 레거시 workdir=None fail-closed", case_w13),
    ("W14: gitignore 무시 파일(.env/.local-tools.json) keep 보호 및 __pycache__/*.pyc 안전 유지", case_w14),
    ("W15: 무시된 하위 폴더 안 중첩 작업 폴더(A/.wt/B) 바깥쪽 keep 보호", case_w15),
    ("W16: 보호 브랜치(main) 삭제 차단 · REVERT_HEAD/sequencer 보호 · GIT_DIR/GIT_WORK_TREE 격리", case_w16),
    ("W17: 타 저장소 실행 기록의 workdir 이 내 작업 폴더를 가리키면 보호", case_w17),
    ("W18: 타 저장소 레거시 workdir=None 실행은 내 작업 폴더 정리를 막지 않음", case_w18),
    ("W19: 타 저장소 runs.jsonl 읽기 실패 시 경로 노출 및 fail-closed 보호", case_w19),
    ("W20: 자기 runs.jsonl · live 폴더 목록 확인 실패 시 아는 경로를 알리고 정리 보류", case_w20),
    ("W21: 실행 기록 손상 시 정리 보류, 직전 재검사와 복구", case_w21),
]


def main() -> int:
    _configure_stdio()
    failed = 0
    for label, fn in CASES:
        try:
            fn()
            print(f"OK   {label}")
        except Exception as err:  # noqa: BLE001
            failed += 1
            print(f"BAD  {label} :: {type(err).__name__}: {err}")
    if failed == 0:
        print("결과: 모든 사례가 기대와 일치")
        return 0
    print(f"결과: 실패 {failed}건")
    return 1


if __name__ == "__main__":
    sys.exit(main())
