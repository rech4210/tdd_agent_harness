"""하네스 자기 검사: 새 프로젝트 생성(harness/new_project.py)과 역할 프리셋 적용(harness/roles.py) 사례 (HD-17).

상류 = 이 저장소 작업 트리의 사본(커밋함). 그 사본에서 new_project 를 실행해 새 프로젝트를 만들고,
만든 프로젝트 · 최소 저장소에서 roles 를 실행한다. 판정은 종료 코드와 파일 내용.

사용: python tests/selftest/check_project_cases.py
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
BEGIN, END = "<!-- harness:roles:begin -->", "<!-- harness:roles:end -->"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness_fixture import block_family_pairs, copy_default_config, copy_harness_tree

UPSTREAM_ONLY = {
    "README.md": "# tdd-agent-harness (upstream README)\n\n하네스 저장소 README — 새 프로젝트에 가면 안 된다.\n",
    "HARNESS_STATUS.md": "# harness status (upstream only)\n",
    "HARNESS_QA.md": "# harness QA (upstream only)\n",
    "dev/NOTE.md": "harness development history (upstream only)\n",
}


def sh(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=check)


def git_identity(repo: Path) -> None:
    sh(repo, "git", "config", "user.email", "t@example.invalid")
    sh(repo, "git", "config", "user.name", "t")


def make_upstream(base: Path) -> Path:
    up = base / "up"
    copy_harness_tree(up)
    # 하네스 저장소에만 있는 것(개발 이력 · 하네스 README)을 고정 내용으로 심는다.
    # 소비 저장소에서 돌려도 N01c · N01d 가 new_project 의 제외 규칙을 실제로 검사하게 한다.
    for rel, text in UPSTREAM_ONLY.items():
        (up / rel).parent.mkdir(parents=True, exist_ok=True)
        (up / rel).write_text(text, encoding="utf-8")
    sh(up, "git", "init", "-q", "-b", "main")
    git_identity(up)
    sh(up, "git", "add", "-A")
    sh(up, "git", "commit", "-qm", "upstream")
    return up


def snapshot(root: Path) -> dict[str, bytes]:
    """config/ 와 루트의 *.md 내용 (변경 없음 확인용)."""
    out: dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and (rel.startswith("config/") or ("/" not in rel and rel.endswith(".md"))):
            out[rel] = p.read_bytes()
    return out


def block(text: str) -> list[str]:
    """표시 구간 안의 내용 목록 (여러 개면 여러 개)."""
    out, rest = [], text
    while BEGIN in rest:
        rest = rest.split(BEGIN, 1)[1]
        if END not in rest:
            out.append("(끝 표시 없음)")
            break
        inner, rest = rest.split(END, 1)
        out.append(inner.strip())
    return out


def new_project(up: Path, target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return sh(up, PY, "harness/new_project.py", str(target), *extra, check=False)


def roles(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return sh(repo, PY, "harness/roles.py", *args, check=False)


def project_cases(base: Path, up: Path, results: list[tuple[str, bool, str]]) -> None:
    head = sh(up, "git", "rev-parse", "HEAD").stdout.strip()

    # 거부 사례 먼저: 아무것도 만들지 않아야 한다
    (up / "harness" / "doctor.py").write_text((up / "harness" / "doctor.py").read_text(encoding="utf-8") + "# x\n",
                                              encoding="utf-8")
    t = base / "dirty1"
    p = new_project(up, t, "--package", "demo_app")
    results.append(("N03 상류 하네스 경로에 커밋 안 된 변경 → 거부, 대상 안 만듦", p.returncode == 1 and not t.exists(),
                    p.stdout + p.stderr))
    results.append(("H230-E18 dirty OWNED_PATHS 오류 메시지에 실제 파일명 포함",
                    p.returncode == 1 and "harness/doctor.py" in p.stderr,
                    p.stdout + p.stderr))
    sh(up, "git", "checkout", "--", "harness/doctor.py")

    (up / "templates" / "stray.md").write_text("x\n", encoding="utf-8")
    t = base / "dirty2"
    p = new_project(up, t, "--package", "demo_app")
    results.append(("N03b 상류 templates/ 에 추적 안 된 파일 → 거부", p.returncode == 1 and not t.exists(),
                    p.stdout + p.stderr))
    (up / "templates" / "stray.md").unlink()

    t = base / "busy"
    t.mkdir()
    (t / "keep.txt").write_text("mine\n", encoding="utf-8")
    p = new_project(up, t, "--package", "demo_app")
    results.append(("N04 비어 있지 않은 대상 → 거부, 기존 파일 그대로",
                    p.returncode == 1 and sorted(x.name for x in t.iterdir()) == ["keep.txt"]
                    and (t / "keep.txt").read_text(encoding="utf-8") == "mine\n", p.stdout + p.stderr))

    t = up / "nested" / "proj"
    p = new_project(up, t, "--package", "demo_app")
    results.append(("N11 상류 저장소 안의 대상 → 거부", p.returncode == 1 and not t.exists(), p.stdout + p.stderr))

    t = base / "badpkg"
    p = new_project(up, t, "--package", "Bad-Name")
    results.append(("N12 패키지 이름이 식별자가 아님 → 거부", p.returncode == 1 and not t.exists(), p.stdout + p.stderr))

    t = base / "nlpkg"
    p = new_project(up, t, "--package", "demo_app\n")
    results.append(("N14 패키지 이름 끝 줄바꿈 → 거부 (전체 일치)", p.returncode == 1 and not t.exists(), p.stdout + p.stderr))

    # 정상 생성 (공통 안내문)
    (up / "harness" / "__pycache__").mkdir(exist_ok=True)
    (up / "harness" / "__pycache__" / "junk.pyc").write_bytes(b"x")
    (up / "templates" / "project" / "junk.pyc").write_bytes(b"x")       # 무시 파일 (.gitignore *.pyc)
    (up / "templates" / "project" / "__pycache__").mkdir(exist_ok=True)
    (up / "templates" / "project" / "__pycache__" / "x.pyc").write_bytes(b"x")

    # 정상 생성 (역할 없이)
    proj = base / "proj"
    p = new_project(up, proj, "--package", "demo_app")
    ok = p.returncode == 0
    results.append(("N01a 생성 → 종료 코드 0", ok, p.stdout + p.stderr))
    if not ok:
        return
    p8 = p.stdout.split("다음 단계:", 1)[-1] if "다음 단계:" in p.stdout else ""
    bare_doctor = re.search(r"(?<![/\\])\bpython3?(?:\.exe)?\s+harness/doctor\.py", p8)
    results.append((
        "H230-E15 new_project P8 다음 단계 명령: && 없음, setup_env.py · doctor.py · --non-interactive 포함, .venv 없는 python doctor.py 없음",
        bool(p8) and "&&" not in p8 and "setup_env.py" in p8 and "doctor.py" in p8
        and "--non-interactive" in p8 and bare_doctor is None,
        p8,
    ))
    must = ["harness/run_gates.py", "harness/flow.py", "harness/new_project.py", "adapters/python",
            "templates/roles/common/AGENTS.md", "config/gates.toml", "docs/screen-tests.md",
            "docs/harness-sync.md", ".gitignore", ".gitattributes", "README.md", "docs/HANDOFF.md"]
    missing = [m for m in must if not (proj / m).exists()]
    results.append(("N01b 하네스 소유 경로 · 설정 · 사용자 문서 · 프로젝트 문서가 있다", not missing, str(missing)))
    # 상류에 심은 무시 파일 자체를 본다. 생성 중 init 실행이 만드는 harness/__pycache__ 는 복사가 아니다 (바이트코드를 쓰는 환경에서 오판)
    present = [m for m in ["dev", "HARNESS_STATUS.md", "HARNESS_QA.md", "harness/__pycache__/junk.pyc", "junk.pyc", "__pycache__",
                           "templates/project/junk.pyc"] if (proj / m).exists()]
    results.append(("N01c 하네스 개발 이력 · 무시 파일은 없다 (N02 · N16: 틀도 커밋된 내용에서)", not present, str(present)))
    readme = (proj / "README.md").read_text(encoding="utf-8")
    up_readme = (up / "README.md").read_text(encoding="utf-8")
    results.append(("N01d README = 프로젝트 틀 (# proj, 하네스 README 아님)",
                    readme.startswith("# proj") and readme != up_readme, readme[:120]))
    same = (proj / "harness" / "run_gates.py").read_bytes() == (up / "harness" / "run_gates.py").read_bytes()
    results.append(("N13 하네스 파일 = 상류 커밋 내용", same, ""))

    is_repo = sh(proj, "git", "rev-parse", "--is-inside-work-tree", check=False).stdout.strip() == "true"
    toplevel = sh(proj, "git", "rev-parse", "--show-toplevel", check=False).stdout.strip()
    no_commit = sh(proj, "git", "rev-parse", "--verify", "HEAD", check=False).returncode != 0
    branch = sh(proj, "git", "symbolic-ref", "--short", "HEAD", check=False).stdout.strip()
    remote = sh(proj, "git", "remote", "get-url", "upstream", check=False).stdout.strip()
    results.append(("N05a 새 git 저장소 (자기 루트, 커밋 없음, 브랜치 main)",
                    is_repo and Path(toplevel).resolve() == proj.resolve() and no_commit and branch == "main",
                    f"{is_repo} {toplevel} {no_commit} {branch}"))
    results.append(("N05b upstream = 상류 경로 (상류에 origin 이 없을 때)",
                    bool(remote) and Path(remote).resolve() == up.resolve(), remote))
    record = (proj / "harness" / "UPSTREAM").read_text(encoding="utf-8").strip() \
        if (proj / "harness" / "UPSTREAM").exists() else ""
    results.append(("N06 harness/UPSTREAM = 상류 HEAD", record == head, record))

    cfg_left = [f.name for f in (proj / "config").glob("*.toml") if "<package>" in f.read_text(encoding="utf-8")]
    made = all((proj / m).exists() for m in ["pyproject.toml", "reports"])
    results.append(("N07 init 실행됨 (패키지 이름 반영 · 골격)", not cfg_left and made, str(cfg_left)))

    rendered = {n: (proj / n).read_text(encoding="utf-8") for n in ["README.md", "docs/HANDOFF.md"]}
    left = [n for n, s in rendered.items() if "{{" in s]
    filled = "demo_app" in rendered["README.md"] and head[:10] in rendered["README.md"] \
        and "proj" in rendered["docs/HANDOFF.md"]
    results.append(("N10 틀 채움 (남은 {{ }} 없음, 이름 · 패키지 · 상류 커밋)", not left and filled, str(left)))
    common_agents = (up / "templates" / "roles" / "common" / "AGENTS.md").read_text(encoding="utf-8").strip()
    common_claude = (up / "templates" / "roles" / "common" / "CLAUDE.md").read_text(encoding="utf-8").strip()
    results.append(("N08a 역할 없이 만들어도 공통 안내 문서 설치",
                    (proj / "AGENTS.md").is_file() and (proj / "CLAUDE.md").is_file()
                    and block((proj / "AGENTS.md").read_text(encoding="utf-8")) == [common_agents]
                    and block((proj / "CLAUDE.md").read_text(encoding="utf-8")) == [common_claude],
                    ""))
    skill_src = proj / "templates" / "skills"
    skill_files = sorted(f for f in skill_src.rglob("*") if f.is_file()) if skill_src.is_dir() else []
    skill_bad = []
    for sf in skill_files:
        rel = sf.relative_to(skill_src)
        for dest_root in (".agents/skills", ".claude/skills"):
            dst = proj / dest_root / rel
            if not dst.is_file() or dst.read_bytes() != sf.read_bytes():
                skill_bad.append(f"{dest_root}/{rel.as_posix()}")
    global_leaks = [
        f"{d}/{g}"
        for d in (".agents/skills", ".claude/skills")
        for g in ("harness-install", "harness-new-repo")
        if (proj / d / g).exists()
    ]
    results.append(("N08c 프로젝트 스킬(.agents/skills · .claude/skills) 자동 설치 · 전역 스킬 제외",
                    bool(skill_files) and not skill_bad and not global_leaks,
                    f"files={len(skill_files)} bad={skill_bad} leaks={global_leaks}"))

    # 충돌 경로 가드: 대상에 디렉터리가 있으면 조용히 넘기지 않고 실패
    col_root = base / "skill_collision"
    (col_root / "templates" / "skills" / "handoff").mkdir(parents=True)
    (col_root / "templates" / "skills" / "handoff" / "SKILL.md").write_text("ok\n", encoding="utf-8")
    (col_root / ".agents" / "skills" / "handoff" / "SKILL.md").mkdir(parents=True)
    sys.path.insert(0, str(ROOT / "harness"))
    import new_project as _np  # noqa: E402
    col_ok = not _np.install_project_skills(col_root)
    results.append(("N08d 스킬 설치 대상 비일반 파일 충돌 → 거부", col_ok, f"returned_false={col_ok}"))

    # Codex r1 회귀: 링크/정션 탈출 차단 및 끊어진 원본 정션 거부
    import os as _os
    outside = base / "outside_skill"
    outside.mkdir()
    outside_file = outside / "SKILL.md"
    outside_file.write_text("ORIGINAL\n", encoding="utf-8")

    def _make_link(link_path: Path, target_dir: Path) -> bool:
        if _os.name == "nt":
            rp = subprocess.run(["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)], capture_output=True, text=True)
            return rp.returncode == 0
        try:
            link_path.symlink_to(target_dir, target_is_directory=True)
            return True
        except OSError:
            return False

    junc_root = base / "skill_junction"
    (junc_root / "templates" / "skills" / "handoff").mkdir(parents=True)
    (junc_root / "templates" / "skills" / "handoff" / "SKILL.md").write_text("NEW\n", encoding="utf-8")
    (junc_root / ".agents" / "skills").mkdir(parents=True)
    link_made = _make_link(junc_root / ".agents" / "skills" / "handoff", outside)
    if link_made:
        junc_refused = not _np.install_project_skills(junc_root)
        outside_untouched = outside_file.read_text(encoding="utf-8") == "ORIGINAL\n"
        results.append(("N08e 설치 대상 링크/정션 → 거부 및 외부 파일 보존", junc_refused and outside_untouched,
                        f"refused={junc_refused} untouched={outside_untouched}"))

    broken_root = base / "skill_broken_src"
    (broken_root / "templates").mkdir(parents=True)
    gone_target = base / "nonexistent_skills_target"
    gone_target.mkdir()
    broken_made = _make_link(broken_root / "templates" / "skills", gone_target)
    if broken_made:
        gone_target.rmdir()
        broken_refused = not _np.install_project_skills(broken_root)
        results.append(("N08f 끊어진 templates/skills 링크/정션 → 거부", broken_refused, f"refused={broken_refused}"))

    # Codex r1 회귀: 전역 core.excludesFile 이 .agents/.claude 를 무시할 때 --commit 은 실패해야 한다
    excl_file = base / "global_excludes"
    excl_file.write_text(".agents/\n.claude/\n", encoding="utf-8")
    excl_proj = base / "proj_excl"
    env_excl = {
        **_os.environ,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.excludesFile",
        "GIT_CONFIG_VALUE_0": str(excl_file),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    p_excl = subprocess.run([PY, "harness/new_project.py", str(excl_proj), "--package", "demo_app", "--commit"],
                            cwd=up, env=env_excl, capture_output=True, text=True, encoding="utf-8")
    results.append(("N08g 전역 gitignore 로 스킬이 첫 커밋에서 빠지면 거부",
                    p_excl.returncode == 1 and "스킬이 첫 커밋에서 빠졌습니다" in p_excl.stderr,
                    p_excl.stdout + p_excl.stderr))

    # 받기: 첫 커밋 뒤 upgrade 가 그대로 돈다 (상류와 이력이 이어지지 않아도)
    git_identity(proj)
    sh(proj, "git", "add", "-A")
    sh(proj, "git", "commit", "-qm", "init")
    p = sh(proj, PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main", "--dry-run", check=False)
    results.append(("N09a 생성 직후 upgrade --dry-run → 바뀔 것 없음 (스킬 추가 없음)",
                    p.returncode == 0 and "바뀔 것 없음" in p.stdout
                    and "A\t.agents/skills" not in p.stdout and "A\t.claude/skills" not in p.stdout,
                    p.stdout + p.stderr))
    shutil.rmtree(up / "harness" / "__pycache__", ignore_errors=True)
    shutil.rmtree(up / "templates" / "project" / "__pycache__", ignore_errors=True)
    (up / "templates" / "project" / "junk.pyc").unlink(missing_ok=True)
    doctor = up / "harness" / "doctor.py"
    doctor.write_text(doctor.read_text(encoding="utf-8") + "# upstream change\n", encoding="utf-8", newline="\n")
    sh(up, "git", "commit", "-qam", "upstream change")
    p = sh(proj, PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main", check=False)
    got = (proj / "harness" / "doctor.py").read_text(encoding="utf-8").endswith("# upstream change\n")
    results.append(("N09b 상류 변경 → upgrade 로 받음", p.returncode == 0 and got, p.stdout + p.stderr))

    # upstream 지정 생성
    proj2 = base / "proj2"
    p = new_project(up, proj2, "--package", "demo_app", "--upstream",
                    "https://example.invalid/agent-harness.git")
    ok = p.returncode == 0 \
        and block((proj2 / "AGENTS.md").read_text(encoding="utf-8")) == [common_agents] \
        and block((proj2 / "CLAUDE.md").read_text(encoding="utf-8")) == [common_claude]
    results.append(("N08b --upstream 지정 생성 → 공통 안내 문서 유지", ok, p.stdout + p.stderr))
    remote = sh(proj2, "git", "remote", "get-url", "upstream", check=False).stdout.strip()
    results.append(("N05c --upstream 지정 → 그 주소", remote == "https://example.invalid/agent-harness.git", remote))


def make_roles_repo(base: Path) -> Path:
    repo = base / "rolerepo"
    repo.mkdir(parents=True)
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM"))
    copy_default_config(repo / "config")
    # WO-H213: 기본값은 계열 쌍을 막지 않는다 — 거부 사례(R08)를 위해 막는 쌍을 켠 프로젝트로 만든다
    block_family_pairs(repo / "config", [("test_author", "adversary")])
    shutil.copytree(ROOT / "templates" / "roles", repo / "templates" / "roles")
    fixtures = {
        "bad-sep": 'about = "x"\n[agents.codex]\nfamily = "openai"\n[assign]\nadversary = "codex"\ntest_author = "codex"\n',  # 막는 쌍 (WO-H212: implementer↔adversary 는 권장 쌍)
        "conflict": 'about = "x"\n[agents.codex]\nfamily = "google"\n',
        "ghost": 'about = "x"\n[agents.codex]\nfamily = "openai"\n[assign]\nimplementer = "nobody"\n',
        "quote": 'about = "x"\n[agents.qq]\nfamily = "open\\"ai"\n',
        "badrole": 'about = "x"\n[agents.codex]\nfamily = "openai"\n[assign]\n"test author" = "codex"\n',
        "dotted": 'about = "x"\n[agents."co.dex"]\nfamily = "openai"\n',
        "nofam": 'about = "x"\n[agents.zed]\nname = "z"\n',
        "unknownrole": 'about = "x"\n[agents.codex]\nfamily = "openai"\n[assign]\npainter = "codex"\n',
    }
    for name, text in fixtures.items():
        d = repo / "templates" / "roles" / name
        d.mkdir(parents=True)
        (d / "preset.toml").write_text(text, encoding="utf-8", newline="\n")
    return repo


def role_cases(base: Path, results: list[tuple[str, bool, str]]) -> None:
    repo = make_roles_repo(base)
    preset_dir = repo / "templates" / "roles" / "codex-lead"
    agents_before = (repo / "config" / "agents.toml").read_text(encoding="utf-8")
    assign_before = (repo / "config" / "assignments.toml").read_bytes()
    claude_original = "# 내 프로젝트\n\n메모\n\n<!-- other-tool:begin -->\nKIT\n<!-- other-tool:end -->\n"
    (repo / "CLAUDE.md").write_text(claude_original, encoding="utf-8", newline="\n")

    p = roles(repo, "--list")
    results.append(("R01 --list → 프리셋 이름 (codex-lead · claude-lead)", p.returncode == 0 and "codex-lead" in p.stdout
                    and "claude-lead" in p.stdout, p.stdout + p.stderr))

    before = snapshot(repo)
    p = roles(repo, "--preset", "nope")
    results.append(("R02 없는 프리셋 → 거부, 변경 없음", p.returncode == 1 and snapshot(repo) == before, p.stdout + p.stderr))

    p = roles(repo, "--preset", "codex-lead", "--slice", "S9", "--dry-run")
    results.append(("R10 --dry-run → 변경 없음", p.returncode == 0 and snapshot(repo) == before, p.stdout + p.stderr))

    p = roles(repo, "--preset", "codex-lead")
    agents_text = (repo / "config" / "agents.toml").read_text(encoding="utf-8")
    agents = tomllib.loads(agents_text).get("agents", {})
    fam = {k: v.get("family") for k, v in agents.items()}
    results.append(("R03a 적용 → 에이전트 등록 (기존 내용 · 주석 보존)",
                    p.returncode == 0 and agents_text.startswith(agents_before)
                    and fam == {"human": "human", "codex": "openai", "agy": "google", "claude": "anthropic"},
                    p.stdout + p.stderr + str(fam)))
    results.append(("R03b --slice 없음 → 배정 파일 그대로", (repo / "config" / "assignments.toml").read_bytes() == assign_before, ""))
    results.append(("R03c roles.py 는 AGENTS.md 를 만들지 않는다 (공통판 유지)",
                    not (repo / "AGENTS.md").exists(), ""))
    claude_md = (repo / "CLAUDE.md").read_text(encoding="utf-8")
    results.append(("R05a 기존 CLAUDE.md (다른 도구 구간 포함) 바이트 그대로 보존",
                    claude_md == claude_original and not block(claude_md), claude_md[:200]))

    after = snapshot(repo)
    p = roles(repo, "--preset", "codex-lead")
    results.append(("R04 다시 적용 → 바이트까지 같음 (멱등)", p.returncode == 0 and snapshot(repo) == after, p.stdout + p.stderr))

    want_c = (preset_dir / "CLAUDE.md").read_text(encoding="utf-8").strip()
    (preset_dir / "CLAUDE.md").write_text(want_c + "\n\n- 새 줄\n", encoding="utf-8", newline="\n")
    p = roles(repo, "--preset", "codex-lead")
    p2 = roles(repo, "--preset", "claude-lead")
    claude_md = (repo / "CLAUDE.md").read_text(encoding="utf-8")
    results.append(("R05b 프리셋 문서 변경 · 다른 프리셋 적용에도 CLAUDE.md · AGENTS.md 미변경",
                    p.returncode == 0 and p2.returncode == 0
                    and claude_md == claude_original and not (repo / "AGENTS.md").exists(),
                    claude_md[-200:]))

    p = roles(repo, "--preset", "codex-lead", "--slice", "001-state")
    slices = tomllib.loads((repo / "config" / "assignments.toml").read_text(encoding="utf-8")).get("slice", {})
    got = slices.get("001-state", {})
    expect = {"status": "open", "spec_author": "codex", "test_author": "codex", "implementer": "agy",
              "adversary": "claude", "mutation_auditor": "claude"}  # HD-23: 품질 검토 = adversary, 프리셋은 reviewer 를 배정하지 않는다
    ok = p.returncode == 0 and {k: v for k, v in got.items() if k != "reason"} == expect \
        and "codex-lead" in str(got.get("reason", ""))
    results.append(("R06a --slice → 배정 추가 (status open, reason 에 프리셋)", ok, p.stdout + p.stderr + str(got)))
    p = sh(repo, PY, "harness/check_assignments.py", check=False)
    results.append(("R06b 추가한 배정이 GA 통과", p.returncode == 0, p.stdout[-300:]))

    before = snapshot(repo)
    for rid, args in [("R07 이미 있는 슬라이스 → 거부, 변경 없음", ["--preset", "codex-lead", "--slice", "001-state"]),
                      ("R08a 분리 위반 프리셋 (--slice) → 거부, 변경 없음", ["--preset", "bad-sep", "--slice", "S2"]),
                      ("R08b 분리 위반 프리셋 (슬라이스 없이도) → 거부", ["--preset", "bad-sep"]),
                      ("R09 등록 계열과 다른 계열 → 거부, 변경 없음", ["--preset", "conflict"]),
                      ("R11 슬라이스 ID 형식 오류 → 거부", ["--preset", "codex-lead", "--slice", "a b]"]),
                      ("R12 배정에 모르는 에이전트 → 거부", ["--preset", "ghost", "--slice", "S3"]),
                      ("R13 슬라이스 ID 끝 줄바꿈 → 거부 (전체 일치)", ["--preset", "codex-lead", "--slice", "S4\n"]),
                      ("R14a 프리셋 이름에 경로 (..) → 거부", ["--preset", "../roles/codex-lead"]),
                      ("R14b 프리셋 이름이 절대 경로 → 거부", ["--preset", str(preset_dir.resolve())]),
                      ("R15a 계열 값에 따옴표 → 거부 (TOML 깨짐 방지)", ["--preset", "quote"]),
                      ("R15b 역할 이름이 식별자가 아님 → 거부", ["--preset", "badrole", "--slice", "S5"]),
                      ("R15c 에이전트 이름이 식별자가 아님 → 거부", ["--preset", "dotted"]),
                      ("R15d 프리셋 에이전트에 family 없음 → 거부", ["--preset", "nofam"]),
                      ("R18 roles.toml 에 없는 역할을 배정 → 거부", ["--preset", "unknownrole", "--slice", "S8"])]:
        p = roles(repo, *args)
        results.append((rid, p.returncode == 1 and "Traceback" not in p.stderr and snapshot(repo) == before,
                        p.stdout + p.stderr))

    r16 = make_roles_repo(base / "r16")   # 앞 사례의 결과에 기대지 않도록 새 저장소
    roles_toml = r16 / "config" / "roles.toml"
    roles_toml.write_text(roles_toml.read_text(encoding="utf-8").split("[separation]")[0], encoding="utf-8",
                          newline="\n")
    before = snapshot(r16)
    p = roles(r16, "--preset", "codex-lead", "--slice", "S6")
    results.append(("R16 roles.toml 에 분리 규칙이 없음 → 거부 (검사가 약해지지 않게)",
                    p.returncode == 1 and "Traceback" not in p.stderr and snapshot(r16) == before, p.stdout + p.stderr))

    clean = make_roles_repo(base / "r17")
    (clean / "config" / "assignments.toml").unlink()
    (clean / "config" / "assignments.toml").mkdir()
    agents_r17 = (clean / "config" / "agents.toml").read_bytes()
    p = roles(clean, "--preset", "codex-lead", "--slice", "S7")
    results.append(("R17 배정 파일을 쓸 수 없음 (같은 이름 폴더) → 종료 코드 1, agents.toml 무변경 (먼저 모두 준비한 뒤 쓴다)",
                    p.returncode == 1 and "Traceback" not in p.stderr
                    and (clean / "config" / "agents.toml").read_bytes() == agents_r17,
                    p.stdout + p.stderr))

    # H231-U07 / U08: --slice 미지정 시 다음 단계 힌트 + 권장 형식 외 slice ID 비차단 경고
    u07 = make_roles_repo(base / "u07")
    p_u08 = roles(u07, "--preset", "codex-lead")
    p_u07 = roles(u07, "--preset", "codex-lead", "--slice", "slice1", "--dry-run")
    results.append((
        "H231-U07-U08 roles.py: --slice 없음 시 다음 단계 힌트, slice1 비차단 종료 0",
        p_u08.returncode == 0
        and "python harness/roles.py --preset codex-lead --slice <ID>" in p_u08.stdout
        and p_u07.returncode == 0,
        f"u08={p_u08.returncode}/{p_u08.stdout[-160:]!r} u07={p_u07.returncode}/{p_u07.stderr[-160:]!r}",
    ))


def main() -> int:
    results: list[tuple[str, bool, str]] = []
    base = Path(tempfile.mkdtemp(prefix="project-case-"))
    try:
        up = make_upstream(base)
        if not (up / "harness" / "new_project.py").exists():
            results.append(("N00 harness/new_project.py 가 있다", False, "없음"))
        project_cases(base, up, results)

        import os
        from unittest.mock import patch
        sys.path[:0] = [str(ROOT / "harness"), str(ROOT)]
        from adapters.python import adapter as py_ad  # noqa: PLC0415

        fake_py = base / "empty_bin" / "python"
        fake_py.parent.mkdir(parents=True, exist_ok=True)
        with patch.dict(os.environ, {}, clear=False), \
                patch.object(py_ad.sys, "executable", str(fake_py)), \
                patch.object(py_ad.shutil, "which", side_effect=lambda name: f"/fake/bin/{name}" if name in ("mypy", "xenon", "bandit") else None):
            os.environ.pop("HARNESS_LANG", None)
            doc_rows = py_ad.doctor()
        tool_map = {r[0]: r for r in doc_rows if r[0].startswith("도구 ")}
        results.append((
            "H229-E01 adapter.doctor() mypy/xenon/bandit PATH 탐색",
            all(tool_map.get(f"도구 {t}", ("", False, ""))[1] is True for t in ("mypy", "xenon", "bandit")),
            f"tool_map={tool_map!r}",
        ))

        # DEP-E14: doctor.py with missing and broken assignments.toml must not traceback
        doc_miss = base / "doc_miss"
        new_project(up, doc_miss, "--package", "demo_doc")
        (doc_miss / "config" / "assignments.toml").unlink()
        env_cp949 = {**os.environ, "PYTHONIOENCODING": "cp949", "PYTHONUTF8": "0"}
        p_dm = subprocess.run([PY, "harness/doctor.py"], cwd=doc_miss, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env_cp949)
        doc_bad = base / "doc_bad"
        new_project(up, doc_bad, "--package", "demo_doc2")
        (doc_bad / "config" / "assignments.toml").write_text("[slice.bad\n", encoding="utf-8")
        p_db = subprocess.run([PY, "harness/doctor.py"], cwd=doc_bad, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env_cp949)
        results.append((
            "H229-E14 doctor.py assignments.toml 누락·문법 오류 시 트레이스백 없음(CP949 포함)",
            p_dm.returncode == 1 and "Traceback" not in p_dm.stderr
            and p_db.returncode == 1 and "Traceback" not in p_db.stderr and "assignments.toml" in p_db.stdout,
            f"dm={p_dm.returncode}/{p_dm.stderr[-120:]} db={p_db.returncode}/{p_db.stderr[-120:]}",
        ))

        # H229-U01: run_gates.py passes PYTHONUTF8=1 to gate commands
        rg_src = (ROOT / "harness" / "run_gates.py").read_text(encoding="utf-8")
        results.append((
            "H229-U01 run_gates.py 하위 게이트 환경에 PYTHONUTF8=1 설정",
            '"PYTHONUTF8": "1"' in rg_src,
            "PYTHONUTF8=1 missing in run_gates.py",
        ))

        # H230-E12 / F02: --commit 사전 git 작성자 검사 (git var 실제 규칙 일치)
        empty_cfg = base / "empty_gitconfig"
        empty_cfg.write_text("", encoding="utf-8")
        user_cfg = base / "user_gitconfig"
        user_cfg.write_text("[user]\nname = User\nemail = user@example.invalid\n", encoding="utf-8")
        ac_cfg = base / "ac_gitconfig"
        ac_cfg.write_text(
            "[author]\nname = Author\nemail = author@example.invalid\n"
            "[committer]\nname = Committer\nemail = committer@example.invalid\n",
            encoding="utf-8",
        )
        empty_home = base / "empty_home"
        empty_home.mkdir(exist_ok=True)
        base_iso_env = {
            k: v for k, v in os.environ.items()
            if k not in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                         "GIT_COMMITTER_EMAIL", "EMAIL", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
                         "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")
        }
        base_iso_env["GIT_CONFIG_NOSYSTEM"] = "1"
        base_iso_env["HOME"] = str(empty_home)
        base_iso_env["USERPROFILE"] = str(empty_home)

        noid_env = {
            **base_iso_env,
            "GIT_CONFIG_GLOBAL": str(empty_cfg),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "user.useConfigOnly",
            "GIT_CONFIG_VALUE_0": "true",
        }
        t_noid = base / "commit_noid"
        p_noid = subprocess.run(
            [PY, "harness/new_project.py", str(t_noid), "--package", "demo_noid", "--commit"],
            cwd=up, capture_output=True, text=True, encoding="utf-8", errors="replace", env=noid_env,
        )

        ws_env = {**base_iso_env, "GIT_CONFIG_GLOBAL": str(user_cfg), "GIT_AUTHOR_NAME": "   "}
        t_ws = base / "commit_ws"
        p_ws = subprocess.run(
            [PY, "harness/new_project.py", str(t_ws), "--package", "demo_ws", "--commit"],
            cwd=up, capture_output=True, text=True, encoding="utf-8", errors="replace", env=ws_env,
        )

        ac_env = {**base_iso_env, "GIT_CONFIG_GLOBAL": str(ac_cfg)}
        t_ac = base / "commit_ac"
        p_ac = subprocess.run(
            [PY, "harness/new_project.py", str(t_ac), "--package", "demo_ac", "--commit"],
            cwd=up, capture_output=True, text=True, encoding="utf-8", errors="replace", env=ac_env,
        )
        n_ac = sh(t_ac, "git", "rev-list", "--count", "HEAD", check=False).stdout.strip() \
            if p_ac.returncode == 0 else "?"

        ok_env = {
            **base_iso_env,
            "GIT_CONFIG_GLOBAL": str(empty_cfg),
            "GIT_AUTHOR_NAME": "Tester",
            "GIT_AUTHOR_EMAIL": "tester@example.invalid",
            "GIT_COMMITTER_NAME": "Tester",
            "GIT_COMMITTER_EMAIL": "tester@example.invalid",
        }
        t_withid = base / "commit_withid"
        p_withid = subprocess.run(
            [PY, "harness/new_project.py", str(t_withid), "--package", "demo_withid", "--commit"],
            cwd=up, capture_output=True, text=True, encoding="utf-8", errors="replace", env=ok_env,
        )
        n_commits = sh(t_withid, "git", "rev-list", "--count", "HEAD", check=False).stdout.strip() \
            if p_withid.returncode == 0 else "?"
        results.append((
            "H230-E12 new_project --commit: 미설정·공백 GIT_AUTHOR_NAME 거부, author/committer·환경변수 허용",
            p_noid.returncode == 1 and not t_noid.exists()
            and "user.name" in p_noid.stderr and "git config --global" in p_noid.stderr
            and p_ws.returncode == 1 and not t_ws.exists()
            and p_ac.returncode == 0 and n_ac == "1"
            and p_withid.returncode == 0 and n_commits == "1",
            f"noid={p_noid.returncode}/exists={t_noid.exists()} "
            f"ws={p_ws.returncode}/exists={t_ws.exists()} "
            f"ac={p_ac.returncode}/n={n_ac}/{p_ac.stderr.strip()[:100]} "
            f"withid={p_withid.returncode}/n={n_commits}/{p_withid.stderr.strip()[:100]}",
        ))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    failed = [r for r in results if not r[1]]
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n      {detail.strip()[:400]}"))
    print(f"\n{len(results) - len(failed)}/{len(results)} 통과")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
