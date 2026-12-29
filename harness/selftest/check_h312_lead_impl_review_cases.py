"""WO-H312 행동 기반 자기 검사: 리드 직접 구현 + 앞당긴 구현 검토.

dev/WO-H312-lead-implementer-and-review.md "끝났다고 볼 조건" 1~5 의 동작만 검증한다.
문서 문구 대조는 넣지 않고, 임시 git 저장소와 실제 하위 프로세스로만 확인한다.
소비 저장소 복사본 안에서도 그대로 돌도록 harness_fixture.copy_harness_tree 만 쓴다.

조건 1: v3 기본 프로젝트에서 implementer 배정 · 지시서 없이 한 세션이 test_author + implementer 를 기록해도
        low · medium 각각 step.py --check delegate 와 --check close 가 모두 종료 0 으로 통과.
조건 2: 같은 v3 프로젝트에서 시험 작성 세션 · 구현 세션 · 부모/2단계 조상 세션의 자기 검토(reviewer · adversary)가
        mark.py 와 원장 변조 시 check_assignments.py([세션]) 모두 막히고, 새 세션은 session_check == "distinct".
        delegate_feedback._find_reviewer_session_conflict 도 v3 에서 test_author==implementer 는 허용, 검토자 겹침은 차단.
조건 3: G6 을 뺀 정식 부분 판정 -> 다른 세션 impl 검토 PASS -> 같은 커밋 G6 단독 실행 -> 합성 판정 close PASS.
        검토 뒤 제품 코드 변경(C2) 또는 시험 재잠금 시 close 차단.
조건 4: 문서 근거(D-01 + FR-001)만 있는 새 시험을 잠근 뒤 부분 판정(--admission-base P0) -> s9_review_input.mode == "pre_g6",
        review_run.py 프롬프트에 `## S9 검토 필수 확인` · 시험 이름 · FR-001 · boundary · D-01 포함 및 .status.json 전달 메타 기록,
        G6 뒤 s9-input --check-review <검토상태.status.json> 으로 스키마/신뢰도/커밋 일치/합집합/수동 제목/정규화를 모두 검증.
조건 5: v2 고정([rules] pin = 2 + rules.py sync) 저장소는 test_author==implementer 겸임을 전처럼 차단.
        v3 에서 implementer 를 다른 에이전트로 배정한 위임 방식은 new_slice --write · GA · delegate · close 모두 정상 동작.

사용: python harness/selftest/check_h312_lead_impl_review_cases.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness_fixture import copy_harness_tree  # noqa: E402

AGENTS_TOML = """[agents.claude]
family = "anthropic"

[agents.codex]
family = "openai"

[agents.agy]
family = "google"

[agents.human]
family = "human"
"""

SPEC_BASIC = """# 기능 명세

## Requirements

- **FR-001**: 양수 금액을 받는다

## Boundary tables

| 입력 | 정의역 | 단위 | 근거 |
|:---|:---|:---|:---|
| amount | 0 이상 정수 | 원 | D-01 |
"""

DECISIONS_BASIC = """# 결정 기록

## D-01 0원 하한 경계 결정

- 상태: 승인
"""

FAKE_MUT_PY = """import json
import pathlib
import sys

mode = sys.argv[1]
pathlib.Path("mutants").mkdir(exist_ok=True)
if mode == "stats":
    pathlib.Path("mutants/mutmut-cicd-stats.json").write_text(
        json.dumps({"total": 2, "killed": 2, "survived": 0, "timeout": 0, "no_tests": 0}),
        encoding="utf-8",
    )
elif mode == "per_test":
    out = sys.argv[2]
    test_id = "tests/unit/test_demo.py::test_doc_basis"
    old_id = "tests/unit/test_demo.py::test_old"
    raw = {
        "tests": {
            old_id: {"detected": ["m1", "m2"], "seconds": 0.01, "runs": 1},
            test_id: {"detected": ["m1"], "seconds": 0.01, "runs": 1},
        },
        "mutants": {
            "m1": {"status": "detected", "killed_by": [old_id]},
            "m2": {"status": "detected", "killed_by": [old_id]},
        },
    }
    pathlib.Path(out).write_text(json.dumps(raw), encoding="utf-8")
"""

FAKE_REVIEWER_PY = """import sys

_ = sys.stdin.read()
args = sys.argv[1:]
log_path = args[args.index("--log-file") + 1] if "--log-file" in args else None
if log_path:
    open(log_path, "w", encoding="utf-8").write("ok\\n")
sys.stdout.write("검토 완료\\n\\n판정: PASS\\n")
"""

SIMPLE_GATES_TOML = """[harness]
adapter = "python"
locked = ["tests/**", "specs/**"]
feedback_gates = ["G2"]

[[gate]]
id = "GA"
name = "역할 배정 제약"
cmd = ["{py}", "harness/check_assignments.py"]

[[gate]]
id = "G0"
name = "보호 경로"
cmd = ["{py}", "harness/check_protected_paths.py", "--base", "{{base}}", "--role", "{{role}}"]

[[gate]]
id = "GT"
name = "요구 추적성"
kind = "traceability"
requirements = ["specs/*/spec.md"]
decisions = ["reports/decisions.md"]
modules = ["tests/**/test_*.py"]

[[gate]]
id = "G2"
name = "단위"
cmd = ["{py}", "-c", "import sys; sys.exit(0)"]

[[gate]]
id = "G6"
name = "변이"
kind = "mutation"
run = ["{py}", "fake_mut.py", "run"]
stats = ["{py}", "fake_mut.py", "stats"]
per_test = ["{py}", "fake_mut.py", "per_test", "{{out}}"]
stats_file = "mutants/mutmut-cicd-stats.json"
min_score = 0.5
""".format(py=PY.replace("\\", "/"))

# G6 은 per_test 를 사용해 변이 입장을 검증하므로 모든 조건에서 SIMPLE_GATES_TOML 을 쓴다.
BASIC_GATES_TOML = SIMPLE_GATES_TOML

GITIGNORE = "reports/\nmutants/\n__pycache__/\n.pytest_cache/\n"


def _sub_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")
    }
    env["HARNESS_LOCAL_LEDGER"] = "1"
    env["HARNESS_LIVE_DISABLE"] = "1"
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


def run_py(cwd: Path, script: str, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PY, "-B", script, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_sub_env(env),
        timeout=120,
    )


def run_gates_sub(cwd: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    if os.name == "nt":
        # Windows 에서는 adapter.wrap_mutation 이 변이 명령을 WSL(.venv-wsl)로 감싸므로,
        # 임시 저장소의 가짜 변이 스크립트를 로컬 Python 으로 돌리도록 하위 프로세스 안에서만 우회한다.
        bootstrap = (
            "import sys; sys.path.insert(0, 'harness'); sys.path.insert(0, '.'); "
            "from adapters.python import adapter as _a; "
            "_a.wrap_mutation = lambda cmd, env, workdir=None: cmd; "
            "import run_gates; "
            "sys.argv = ['harness/run_gates.py', *sys.argv[1:]]; "
            "raise SystemExit(run_gates.main())"
        )
        return subprocess.run(
            [PY, "-B", "-c", bootstrap, *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_sub_env(env),
            timeout=120,
        )
    return run_py(cwd, "harness/run_gates.py", *args, env=env)


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_sub_env(),
        check=check,
    )


def write_text(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


def commit_all(repo: Path, msg: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def events(repo: Path, kind: str | None = None) -> list[dict]:
    f = repo / "reports" / "events.jsonl"
    if not f.is_file():
        return []
    rows = [json.loads(ln) for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [e for e in rows if kind is None or e.get("kind") == kind]


def append_event(repo: Path, ev: dict) -> None:
    f = repo / "reports" / "events.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(ev, ensure_ascii=False) + "\n")


def init_v3_repo(
    base: Path,
    name: str,
    *,
    gates_toml: str,
    slices_toml: str,
    assignments_toml: str,
    tests_content: str | None = None,
    src_content: str = "def value() -> int:\n    return 1\n",
) -> tuple[Path, str]:
    repo = base / name
    repo.mkdir(parents=True, exist_ok=True)
    copy_harness_tree(repo, ROOT)
    write_text(repo, ".gitignore", GITIGNORE)
    write_text(repo, "config/agents.toml", AGENTS_TOML)
    write_text(repo, "config/gates.toml", gates_toml)
    write_text(repo, "config/slices.toml", slices_toml)
    write_text(repo, "config/assignments.toml", assignments_toml)
    write_text(repo, "fake_mut.py", FAKE_MUT_PY)
    write_text(repo, "specs/001-demo/spec.md", SPEC_BASIC)
    write_text(repo, "reports/decisions.md", DECISIONS_BASIC)
    write_text(repo, "src/demo/__init__.py", "")
    write_text(repo, "src/demo/a.py", src_content)
    if tests_content is None:
        tests_content = (
            '"""모듈 머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
            "def test_old():\n    assert 1 == 1\n"
        )
    write_text(repo, "tests/unit/test_demo.py", tests_content)
    (repo / "reports").mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Selftest")
    git(repo, "config", "user.email", "selftest@example.invalid")
    p0 = commit_all(repo, "init")
    # 결정 기록은 gitignore 대상이지만 test_meaning 이 읽을 수 있도록 유지한다
    write_text(repo, "reports/decisions.md", DECISIONS_BASIC)
    return repo, p0


def check_step_json(repo: Path, slice_id: str, mode: str) -> tuple[int, dict, str]:
    r = run_py(repo, "harness/step.py", "--slice", slice_id, "--check", mode, "--json")
    try:
        doc = json.loads(r.stdout)
    except json.JSONDecodeError:
        doc = {}
    return r.returncode, doc, r.stdout + r.stderr


def check_ga(repo: Path) -> tuple[int, dict, str]:
    r = run_py(repo, "harness/check_assignments.py")
    try:
        doc = json.loads(r.stdout)
    except json.JSONDecodeError:
        doc = {}
    return r.returncode, doc, r.stdout + r.stderr


def setup_locked_slice(
    repo: Path,
    wo: str,
    tag: str,
    *,
    risk: str,
    test_author_session: str,
    impl_session: str,
    tests_review_session: str,
    tests_head: str,
) -> None:
    r = run_py(
        repo, "harness/mark.py", "classify", "h312 test",
        "--wo", wo, "--tier", "T2", "--risk", risk, "--basis", "prospective", "--by", "lead",
    )
    assert r.returncode == 0, f"classify failed: {r.stdout} {r.stderr}"
    r = run_py(repo, "harness/mark.py", "session", "--wo", wo, "--role", "test_author", "--value", test_author_session)
    assert r.returncode == 0, f"session test_author failed: {r.stdout} {r.stderr}"
    r = run_py(repo, "harness/mark.py", "session", "--wo", wo, "--role", "implementer", "--value", impl_session)
    assert r.returncode == 0, f"session implementer failed: {r.stdout} {r.stderr}"
    r = run_py(
        repo, "harness/mark.py", "review", "codex", "--wo", wo, "--round", "1",
        "--defects", "0", "--role", "adversary", "--scope", "tests",
        "--head", tests_head, "--session", tests_review_session,
    )
    assert r.returncode == 0, f"tests review failed: {r.stdout} {r.stderr}"
    r = run_py(repo, "harness/mark.py", "wait-start", "H3", "--wo", wo)
    assert r.returncode == 0, f"H3 start failed: {r.stdout} {r.stderr}"
    r = run_py(repo, "harness/mark.py", "wait-end", "H3", "--wo", wo, "--decisions", "1")
    assert r.returncode == 0, f"H3 failed: {r.stdout} {r.stderr}"
    r = run_py(repo, "harness/check_protected_paths.py", "--write-lock", "--wo", wo)
    assert r.returncode == 0, f"write-lock failed: {r.stdout} {r.stderr}"
    if git(repo, "status", "--porcelain", "--", "config/test_lock.json", "tests/", "specs/", "config/slices.toml", "config/assignments.toml").stdout.strip():
        commit_all(repo, f"lock-{wo}")
    git(repo, "tag", "-a", tag, "-m", f"base for {wo}")


# --------------------------------------------------------------------------- 조건 1
def cond1_lead_low_and_medium(case, base: Path) -> None:
    for risk, wo in (("low", "WO-11"), ("medium", "WO-12")):
        tag = f"{wo.lower().replace('-', '')}-base"
        slices_toml = (
            f'[slice.{wo}]\n'
            f'title = "리드 겸임 {risk}"\n'
            'files = ["src/demo/a.py"]\n'
            'tests = ["tests/unit/test_demo.py"]\n'
        )
        # implementer 키가 없는 배정 + work_orders/<ID>.md 없음
        assignments_toml = (
            f'[slice.{wo}]\n'
            'status = "open"\n'
            'test_author = "codex"\n'
            'adversary = "claude"\n'
        )
        repo, p0 = init_v3_repo(
            base, f"cond1_{risk}",
            gates_toml=BASIC_GATES_TOML,
            slices_toml=slices_toml,
            assignments_toml=assignments_toml,
        )
        roles_txt = (repo / "config" / "roles.toml").read_text(encoding="utf-8")
        wo_file = repo / "work_orders" / f"{wo}.md"
        setup_locked_slice(
            repo, wo, tag, risk=risk,
            test_author_session="sess-lead-001",
            impl_session="sess-lead-001",
            tests_review_session="sess-rev-001",
            tests_head=p0,
        )
        ga_rc, ga_doc, ga_raw = check_ga(repo)
        del_rc, del_doc, del_raw = check_step_json(repo, wo, "delegate")

        write_text(repo, "src/demo/a.py", "def value() -> int:\n    return 2\n")
        c1 = commit_all(repo, "impl")
        rg_r = run_gates_sub(repo, "--role", "implementer", "--base", tag, "--slice", wo, "--wo", wo)
        rg_detail = ""
        rp_f = repo / "reports" / "gate_report.json"
        if rp_f.is_file():
            rd = json.loads(rp_f.read_text(encoding="utf-8"))
            rg_detail = str([f"{g.get('id')}:{g.get('passed')}:{str(g.get('detail',''))[:200]}" for g in (rd.get("gates") or []) if not g.get("passed")])
        rv_r = run_py(
            repo, "harness/mark.py", "review", "claude", "--wo", wo, "--round", "2",
            "--defects", "0", "--role", "adversary", "--scope", "impl",
            "--head", c1, "--session", "sess-rev-001",
        )
        rv_ok = rv_r.returncode == 0
        rv_evs = events(repo, "review_run")
        rv_distinct = (
            bool(rv_evs)
            and rv_evs[-1].get("scope") == "impl"
            and rv_evs[-1].get("session_check") == "distinct"
        )
        cl_rc, cl_doc, cl_raw = check_step_json(repo, wo, "close")

        case(
            f"C1-{risk} v3 기본(implementer 미배정 · 지시서 없음) 같은 세션 test_author+implementer -> delegate/close 통과",
            "# harness:rules:begin v3" in roles_txt
            and not wo_file.exists()
            and ga_rc == 0
            and del_rc == 0
            and rg_r.returncode == 0
            and rv_ok
            and rv_distinct
            and cl_rc == 0,
            f"ga={ga_rc} {ga_doc} del={del_rc} {del_doc.get('blockers')} rg={rg_r.returncode} "
            f"{rg_r.stdout[-300:]} {rg_detail} {rg_r.stderr[-200:]} rv_ok={rv_ok} rv_distinct={rv_distinct} cl={cl_rc} {cl_doc.get('blockers')}",
        )

    # medium 에서 S9 검토 재사용 (C7: --scope impl --head <verdict_sha>) 확인
    wo_m = "WO-13"
    tag_m = "wo13-base"
    repo_m, p0_m = init_v3_repo(
        base, "cond1_med_reuse",
        gates_toml=BASIC_GATES_TOML,
        slices_toml=(
            f'[slice.{wo_m}]\ntitle = "재사용"\nfiles = ["src/demo/a.py"]\ntests = ["tests/unit/test_demo.py"]\n'
        ),
        assignments_toml=(
            f'[slice.{wo_m}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n'
        ),
    )
    setup_locked_slice(
        repo_m, wo_m, tag_m, risk="medium",
        test_author_session="sess-lead-001",
        impl_session="sess-lead-001",
        tests_review_session="sess-rev-001",
        tests_head=p0_m,
    )
    write_text(repo_m, "src/demo/a.py", "def value() -> int:\n    return 3\n")
    verdict_sha = commit_all(repo_m, "impl-mr")
    rv_mr = run_py(
        repo_m, "harness/mark.py", "review", "claude", "--wo", wo_m, "--round", "2",
        "--defects", "0", "--role", "adversary", "--scope", "impl",
        "--head", verdict_sha, "--session", "sess-rev-001",
    )
    rg_mr = run_gates_sub(repo_m, "--role", "implementer", "--base", tag_m, "--slice", wo_m, "--wo", wo_m)
    cl_rc, cl_doc, _ = check_step_json(repo_m, wo_m, "close")
    case(
        "C1-medium-reuse S9 검토(--scope impl --head <verdict_sha>) 뒤 같은 커밋 판정 -> C7 재사용으로 close 통과",
        rv_mr.returncode == 0
        and events(repo_m, "review_run")[-1].get("session_check") == "distinct"
        and rg_mr.returncode == 0
        and cl_rc == 0,
        f"rv={rv_mr.returncode} rg={rg_mr.returncode} cl={cl_rc} {cl_doc.get('blockers')}",
    )


# --------------------------------------------------------------------------- 조건 2
def cond2_self_review_blocked(case, base: Path) -> None:
    wo = "WO-2"
    repo, p0 = init_v3_repo(
        base, "cond2_selfrev",
        gates_toml=BASIC_GATES_TOML,
        slices_toml=f'[slice.{wo}]\ntitle = "자기검토 차단"\nfiles = ["src/demo/a.py"]\ntests = ["tests/unit/test_demo.py"]\n',
        assignments_toml=f'[slice.{wo}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n',
    )
    r_ta = run_py(repo, "harness/mark.py", "session", "--wo", wo, "--role", "test_author", "--value", "sess-ta-002")
    r_im = run_py(repo, "harness/mark.py", "session", "--wo", wo, "--role", "implementer", "--value", "sess-impl-002")
    # 2단계 조상 시험을 위한 중간 세션: sess-impl-002 -> sess-mid-002
    r_mid = run_py(
        repo, "harness/mark.py", "session", "--wo", wo, "--role", "implementer",
        "--value", "sess-mid-002", "--parent", "sess-impl-002",
    )
    # 중간 세션(test_author 쪽): sess-ta-002 -> sess-mid-ta-002
    r_mid_ta = run_py(
        repo, "harness/mark.py", "session", "--wo", wo, "--role", "test_author",
        "--value", "sess-mid-ta-002", "--parent", "sess-ta-002",
    )
    blocked_cases = [
        ("same-ta", "sess-ta-002", None),
        ("same-impl", "sess-impl-002", None),
        ("child-ta", "sess-child-ta", "sess-ta-002"),
        ("child-impl", "sess-child-impl", "sess-impl-002"),
        ("2hop-impl", "sess-grand-impl", "sess-mid-002"),
        ("2hop-ta", "sess-grand-ta", "sess-mid-ta-002"),
    ]
    bad_results: list[str] = []
    for label, sid, parent in blocked_cases:
        for role in ("reviewer", "adversary"):
            args = [
                "review", "claude", "--wo", wo, "--round", "1", "--defects", "0",
                "--role", role, "--scope", "impl", "--head", p0, "--session", sid,
            ]
            if parent:
                args += ["--parent", parent]
            rr = run_py(repo, "harness/mark.py", *args)
            if rr.returncode != 1:
                bad_results.append(f"{label}/{role}:rc={rr.returncode}")

    r_ok = run_py(
        repo, "harness/mark.py", "review", "claude", "--wo", wo, "--round", "1", "--defects", "0",
        "--role", "adversary", "--scope", "impl", "--head", p0, "--session", "sess-rev-002",
    )
    rvs = events(repo, "review_run")
    last_check = rvs[-1].get("session_check") if rvs else None
    case(
        "C2-mark test_author · implementer · 자식 · 2단계 조상 세션의 자기 검토(reviewer/adversary) 모두 차단, 새 세션만 distinct",
        r_ta.returncode == 0
        and r_im.returncode == 0
        and r_mid.returncode == 0
        and r_mid_ta.returncode == 0
        and not bad_results
        and r_ok.returncode == 0
        and len(rvs) == 1
        and last_check == "distinct"
        and last_check != "unverified",
        f"bad={bad_results} r_ok={r_ok.returncode} rvs={rvs}",
    )

    # 원장 직접 변조 시 check_assignments.py 가 [세션] 으로 차단하는지 확인 (같은 세션 & 부모 세션)
    for tag_name, rev_sid, rev_parent in (
        ("tamper_same", "sess-impl-002", None),
        ("tamper_parent", "sess-child-tamper", "sess-ta-002"),
    ):
        rp, sha = init_v3_repo(
            base, f"cond2_{tag_name}",
            gates_toml=BASIC_GATES_TOML,
            slices_toml=f'[slice.{wo}]\ntitle = "변조"\nfiles = ["src/demo/a.py"]\ntests = ["tests/unit/test_demo.py"]\n',
            assignments_toml=f'[slice.{wo}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n',
        )
        append_event(rp, {"ts": "2026-12-28T00:00:00Z", "kind": "role_session", "wo": wo, "role": "test_author", "session": "sess-ta-002"})
        append_event(rp, {"ts": "2026-12-28T00:01:00Z", "kind": "role_session", "wo": wo, "role": "implementer", "session": "sess-impl-002"})
        tampered = {
            "ts": "2026-12-28T00:02:00Z",
            "kind": "review_run",
            "wo": wo,
            "reviewer": "claude",
            "reviewer_role": "adversary",
            "round": 1,
            "contract_defects": 0,
            "head": sha,
            "reviewer_session": rev_sid,
            "session_check": "distinct",
        }
        if rev_parent:
            tampered["reviewer_parent"] = rev_parent
        append_event(rp, tampered)
        ga_rc, ga_doc, _ = check_ga(rp)
        viols = ga_doc.get("violations") or []
        case(
            f"C2-{tag_name} 원장 직접 변조 시 check_assignments.py 가 [세션] 위반으로 종료 1",
            ga_rc == 1 and any("[세션]" in v for v in viols),
            f"ga_rc={ga_rc} viols={viols}",
        )

    # delegate_feedback._find_reviewer_session_conflict under v3
    df_dir = str(ROOT / "adapters" / "tools")
    if df_dir not in sys.path:
        sys.path.insert(0, df_dir)
    import delegate_feedback as df  # type: ignore  # noqa: E402

    df_repo, _ = init_v3_repo(
        base, "cond2_df",
        gates_toml=BASIC_GATES_TOML,
        slices_toml=f'[slice.{wo}]\ntitle = "df"\nfiles = ["src/demo/a.py"]\ntests = ["tests/unit/test_demo.py"]\n',
        assignments_toml=f'[slice.{wo}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n',
    )
    append_event(df_repo, {"ts": "2026-12-28T00:00:00Z", "kind": "role_session", "wo": wo, "role": "test_author", "session": "sess-lead-df"})
    append_event(df_repo, {"ts": "2026-12-28T00:01:00Z", "kind": "role_session", "wo": wo, "role": "reviewer", "session": "sess-rev-df"})
    append_event(df_repo, {"ts": "2026-12-28T00:02:00Z", "kind": "role_session", "wo": wo, "role": "adversary", "session": "sess-adv-df"})
    c_ta_ok = df._find_reviewer_session_conflict(df_repo, wo, "sess-lead-df")
    c_rev_blk = df._find_reviewer_session_conflict(df_repo, wo, "sess-rev-df")
    c_adv_blk = df._find_reviewer_session_conflict(df_repo, wo, "sess-adv-df")
    case(
        "C2-delegate-feedback v3 에서 test_author==implementer 는 허용하고 reviewer/adversary 겹침은 차단",
        c_ta_ok is None and bool(c_rev_blk) and bool(c_adv_blk),
        f"ta={c_ta_ok!r} rev={c_rev_blk!r} adv={c_adv_blk!r}",
    )


# --------------------------------------------------------------------------- 조건 3
def cond3_early_review_composite_and_mutations(case, base: Path) -> None:
    wo = "WO-3"
    tag = "wo3-base"
    slices_toml = f'[slice.{wo}]\ntitle = "앞당긴 검토"\nfiles = ["src/demo/a.py"]\ntests = ["tests/unit/test_demo.py"]\n'
    assignments_toml = f'[slice.{wo}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n'
    repo, p0 = init_v3_repo(
        base, "cond3_main",
        gates_toml=BASIC_GATES_TOML,
        slices_toml=slices_toml,
        assignments_toml=assignments_toml,
    )
    setup_locked_slice(
        repo, wo, tag, risk="medium",
        test_author_session="sess-lead-003",
        impl_session="sess-lead-003",
        tests_review_session="sess-rev-t003",
        tests_head=p0,
    )
    write_text(repo, "src/demo/a.py", "def value() -> int:\n    return 10\n")
    c1 = commit_all(repo, "C1")

    r_part = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "G0,GA,GT,G2",
    )
    r_rev = run_py(
        repo, "harness/mark.py", "review", "claude", "--wo", wo, "--round", "2",
        "--defects", "0", "--role", "adversary", "--scope", "impl",
        "--head", c1, "--session", "sess-rev-003",
    )
    last_rv = events(repo, "review_run")[-1] if events(repo, "review_run") else {}
    r_g6 = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "G6",
    )
    cl_rc, cl_doc, _ = check_step_json(repo, wo, "close")
    case(
        "C3-pass 부분 판정(G0,GA,GT,G2) -> 다른 세션 impl 검토 PASS -> 같은 커밋 G6 단독 -> 합성 판정 close PASS",
        r_part.returncode == 0
        and r_rev.returncode == 0
        and last_rv.get("session_check") == "distinct"
        and r_g6.returncode == 0
        and cl_rc == 0,
        f"part={r_part.returncode} {r_part.stderr[-150:]} rev={r_rev.returncode} check={last_rv.get('session_check')} "
        f"g6={r_g6.returncode} {r_g6.stderr[-150:]} cl={cl_rc} {cl_doc.get('blockers')}",
    )

    # Negative 3a: 검토 뒤 제품 코드 수정(C2) -> G6 단독 · 전체 게이트 모두 재검토 없이는 close 차단
    write_text(repo, "src/demo/a.py", "def value() -> int:\n    return 11\n")
    commit_all(repo, "C2")
    r_g6_c2 = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "G6",
    )
    cl_c2a_rc, cl_c2a_doc, _ = check_step_json(repo, wo, "close")
    r_full_c2 = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo,
    )
    cl_c2b_rc, cl_c2b_doc, _ = check_step_json(repo, wo, "close")
    c2_c7_blockers = [
        b for b in (cl_c2b_doc.get("blockers") or [])
        if "C7" in b and "검토 뒤 바뀐 경로" in b and "src/demo/a.py" in b
    ]
    case(
        "C3-neg-code 검토 뒤 제품 코드 변경(C2) 시 G6 단독 통과 · 전체 게이트 후 재검토 없이 close 차단(C7)",
        r_g6_c2.returncode == 0
        and r_full_c2.returncode == 0
        and cl_c2a_rc == 1
        and cl_c2b_rc == 1
        and bool(c2_c7_blockers),
        f"g6_c2={r_g6_c2.returncode} cl_c2a={cl_c2a_rc} {cl_c2a_doc.get('blockers')} "
        f"full_c2={r_full_c2.returncode} cl_c2b={cl_c2b_rc} {cl_c2b_doc.get('blockers')}",
    )

    # Negative 3b: 별도 저장소에서 검토 뒤 시험 재잠금 -> G6 -> close 차단
    wo_b = "WO-32"
    tag_b = "wo32-base"
    repo_b, p0_b = init_v3_repo(
        base, "cond3_relock",
        gates_toml=BASIC_GATES_TOML,
        slices_toml=f'[slice.{wo_b}]\ntitle = "재잠금 차단"\nfiles = ["src/demo/a.py"]\ntests = ["tests/unit/test_demo.py"]\n',
        assignments_toml=f'[slice.{wo_b}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n',
    )
    setup_locked_slice(
        repo_b, wo_b, tag_b, risk="medium",
        test_author_session="sess-lead-003b",
        impl_session="sess-lead-003b",
        tests_review_session="sess-rev-t003b",
        tests_head=p0_b,
    )
    write_text(repo_b, "src/demo/a.py", "def value() -> int:\n    return 20\n")
    c1_b = commit_all(repo_b, "C1-b")
    r_part_b = run_gates_sub(
        repo_b, "--role", "implementer", "--base", tag_b,
        "--slice", wo_b, "--wo", wo_b, "--only", "G0,GA,GT,G2",
    )
    r_rev_b = run_py(
        repo_b, "harness/mark.py", "review", "claude", "--wo", wo_b, "--round", "2",
        "--defects", "0", "--role", "adversary", "--scope", "impl",
        "--head", c1_b, "--session", "sess-rev-003b",
    )
    r_relock = run_py(repo_b, "harness/check_protected_paths.py", "--write-lock", "--wo", wo_b)
    r_g6_b = run_gates_sub(
        repo_b, "--role", "implementer", "--base", tag_b,
        "--slice", wo_b, "--wo", wo_b, "--only", "G6",
    )
    cl_b_rc, cl_b_doc, _ = check_step_json(repo_b, wo_b, "close")
    case(
        "C3-neg-relock 검토 뒤 시험 재잠금 후 G6 실행 시 close 차단(C7)",
        r_part_b.returncode == 0
        and r_rev_b.returncode == 0
        and r_relock.returncode == 0
        and r_g6_b.returncode == 0
        and cl_b_rc == 1
        and any("C7" in b for b in (cl_b_doc.get("blockers") or [])),
        f"part={r_part_b.returncode} rev={r_rev_b.returncode} relock={r_relock.returncode} "
        f"g6={r_g6_b.returncode} cl={cl_b_rc} {cl_b_doc.get('blockers')}",
    )


# --------------------------------------------------------------------------- 조건 4
def cond4_doc_basis_early_review_and_omission(case, base: Path) -> None:
    wo = "WO-4"
    tag = "wo4-base"
    slices_toml = (
        f'[slice.{wo}]\n'
        'title = "문서 근거 시험"\n'
        'files = ["src/demo/a.py"]\n'
        'tests = ["tests/unit/test_demo.py"]\n'
    )
    assignments_toml = (
        f'[slice.{wo}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n'
    )
    # P0: test_old 만 있는 잠금 전 커밋 (reports/decisions.md 는 추적되도록 .gitignore 조정)
    repo, _ = init_v3_repo(
        base, "cond4_basis",
        gates_toml=SIMPLE_GATES_TOML,
        slices_toml=slices_toml,
        assignments_toml=assignments_toml,
    )
    write_text(repo, ".gitignore", "reports/runs/\nreports/events.jsonl\nreports/gate_report.json\nmutants/\n__pycache__/\n")
    write_text(repo, "reports/decisions.md", DECISIONS_BASIC)
    p0 = commit_all(repo, "P0-pre-lock")

    # P1: 문서 근거만 있는 신규 시험 test_doc_basis 추가 + 잠금 + wo4-base 태그
    write_text(
        repo,
        "tests/unit/test_demo.py",
        '"""모듈 머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
        "def test_old():\n    assert 1 == 1\n\n"
        "def test_doc_basis():\n"
        '    """FR-001 | basis: boundary: D-01 0원 하한 경계 검증."""\n'
        "    assert 0 == 0\n",
    )
    setup_locked_slice(
        repo, wo, tag, risk="medium",
        test_author_session="sess-lead-004",
        impl_session="sess-lead-004",
        tests_review_session="sess-rev-t004",
        tests_head=p0,
    )

    # P2: 구현 커밋
    write_text(repo, "src/demo/a.py", "def value() -> int:\n    return 42\n")
    commit_all(repo, "P2-impl")

    # G6 제외 정식 부분 판정(--admission-base P0)
    r_part = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "G0,GA,GT,G2", "--admission-base", p0,
    )
    rep_path = repo / "reports" / "gate_report.json"
    pre_g6_rep = base / "cond4_pre_g6_report.json"
    if rep_path.is_file():
        pre_g6_rep.write_text(rep_path.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    rep_doc = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    s9_in = rep_doc.get("s9_review_input") or {}
    pre_tests = s9_in.get("new_tests") or []
    t_item = next((t for t in pre_tests if "test_doc_basis" in str(t.get("test") or "")), {})

    # 가짜 읽기 전용 검토 도구로 review_run.py 실행 -> 프롬프트(.prompt.md)에 표 · 근거 포함 확인
    fake_rev = base / "fake_h312_rev.py"
    fake_rev.write_text(FAKE_REVIEWER_PY, encoding="utf-8", newline="\n")
    prompt_in = base / "cond4_prompt_in.md"
    prompt_in.write_text("S9 구현 검토 요청입니다.\n", encoding="utf-8", newline="\n")
    rev_out = base / "cond4_rev_out.md"
    r_rv = run_py(
        repo,
        "adapters/tools/review_run.py",
        "--agent", "agy",
        "--model", "fake-model",
        "--bin", str(fake_rev),
        "--cwd", str(repo),
        "--prompt-file", str(prompt_in),
        "--out", str(rev_out),
        "--cap-seconds", "30",
    )
    sent_prompt_path = Path(str(rev_out) + ".prompt.md")
    sent_prompt = sent_prompt_path.read_text(encoding="utf-8") if sent_prompt_path.is_file() else ""
    rev_status_path = Path(str(rev_out) + ".status.json")
    rev_status = json.loads(rev_status_path.read_text(encoding="utf-8")) if rev_status_path.is_file() else {}
    pre_target_sha = str((rep_doc.get("evidence") or {}).get("target_sha") or "")
    prompt_has_all = all(
        tok in sent_prompt
        for tok in ("## S9 검토 필수 확인", "test_doc_basis", "FR-001", "boundary", "D-01")
    )
    status_meta_ok = (
        bool(pre_target_sha)
        and rev_status.get("head_sha") == pre_target_sha
        and rev_status.get("head_dirty") is False
        and rev_status.get("s9_delivered_mode") == "pre_g6"
        and rev_status.get("s9_gate_target_sha") == pre_target_sha
        and rev_status.get("s9_gate_dirty") is False
        and isinstance(rev_status.get("s9_delivered_tests"), list)
        and any("test_doc_basis" in t for t in rev_status["s9_delivered_tests"])
    )
    case(
        "C4-pre-g6 잠금 전 기준 부분 판정 -> s9_review_input.mode==pre_g6 및 review_run 프롬프트·status 전달 메타 기록",
        r_part.returncode == 0
        and s9_in.get("mode") == "pre_g6"
        and "FR-001" in (t_item.get("ids") or [])
        and t_item.get("basis") == "boundary"
        and "D-01" in (t_item.get("anchors") or [])
        and r_rv.returncode == 0
        and prompt_has_all
        and status_meta_ok,
        f"part={r_part.returncode} {r_part.stderr[-150:]} s9_in={s9_in} r_rv={r_rv.returncode} {r_rv.stderr[-150:]} "
        f"prompt_len={len(sent_prompt)} has_all={prompt_has_all} status_meta_ok={status_meta_ok} "
        f"rev_status={{head_sha:{rev_status.get('head_sha')!r},head_dirty:{rev_status.get('head_dirty')!r},"
        f"mode:{rev_status.get('s9_delivered_mode')!r},gate_sha:{rev_status.get('s9_gate_target_sha')!r},"
        f"gate_dirty:{rev_status.get('s9_gate_dirty')!r},"
        f"tests:{rev_status.get('s9_delivered_tests')!r}}}",
    )

    # G6 실행 (신규 변이 0개, boundary 예외 입장으로 통과)
    r_g6 = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "G6", "--admission-base", p0,
    )
    g6_doc = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    g6_detail = [f"{g.get('id')}:{g.get('passed')}:{str(g.get('detail',''))[:160]}" for g in (g6_doc.get("gates") or [])]
    g6_exc = (g6_doc.get("s9_review_input") or {}).get("exception_admitted_tests") or []
    full_nodeid = next((str(x.get("test") or "") for x in g6_exc if "test_doc_basis" in str(x.get("test") or "")), "")
    g6_target_sha = str((g6_doc.get("evidence") or {}).get("target_sha") or "")

    def _write_json(name: str, obj: object) -> Path:
        p = base / name
        p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        return p

    def _base_status(**overrides) -> dict:
        st: dict = {
            "valid": True,
            "verdict": "PASS",
            "fresh_session": True,
            "changed": [],
            "doc_audit": None,
            "scope": "impl",
            "head_sha": g6_target_sha,
            "head_dirty": False,
            "s9_delivered_mode": "post_g6",
            "s9_delivered_tests": [full_nodeid],
            "s9_gate_target_sha": g6_target_sha,
            "s9_gate_dirty": False,
        }
        st.update(overrides)
        return st

    st_omitted = _write_json(
        "cond4_omitted.status.json",
        _base_status(s9_delivered_mode=None, s9_delivered_tests=[], s9_gate_target_sha=None),
    )
    r_chk_ok = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rep_path), "--check-review", str(rev_status_path))
    r_chk_omit = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rep_path), "--check-review", str(st_omitted))
    case(
        "C4-post-g6 예외 입장 대조: 실제 rev_out.status.json -> 종료 0, 전달 누락 상태 -> 종료 1 + 시험명 · S9 표 출력",
        r_g6.returncode == 0
        and bool(full_nodeid)
        and r_chk_ok.returncode == 0
        and r_chk_omit.returncode == 1
        and "test_doc_basis" in r_chk_omit.stdout
        and "## S9 검토 필수 확인" in r_chk_omit.stdout,
        f"g6={r_g6.returncode} {g6_detail} {r_g6.stderr[-150:]} nodeid={full_nodeid!r} "
        f"ok=({r_chk_ok.returncode},{r_chk_ok.stdout[:180]!r},{r_chk_ok.stderr[:180]!r}) "
        f"omit=({r_chk_omit.returncode},{r_chk_omit.stdout[:180]!r})",
    )

    # Regression #1: non-post-G6 / dirty / missing-target-SHA reports (--check-review must exit 2)
    empty_rep = base / "cond4_empty_report.json"
    empty_rep.write_text("{}\n", encoding="utf-8", newline="\n")
    failed_g6_rep = _write_json(
        "cond4_failed_g6_report.json",
        {
            "evidence": {"target_sha": g6_target_sha, "dirty": False},
            "gates": [
                {
                    "id": "G6",
                    "passed": False,
                    "admission": {"stage": "G6", "exception_admitted": [], "passed": False},
                }
            ],
        },
    )
    dirty_g6_rep = _write_json(
        "cond4_dirty_g6_report.json",
        {
            "evidence": {"target_sha": g6_target_sha, "dirty": True},
            "s9_review_input": {"exception_admitted_tests": list(g6_exc)},
        },
    )
    nosha_g6_rep = _write_json(
        "cond4_nosha_g6_report.json",
        {
            "evidence": {"dirty": False},
            "s9_review_input": {"exception_admitted_tests": list(g6_exc)},
        },
    )
    r_reg1_pre = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(pre_g6_rep), "--check-review", str(rev_status_path))
    r_reg1_empty = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(empty_rep), "--check-review", str(rev_status_path))
    r_reg1_fail_g6 = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(failed_g6_rep), "--check-review", str(rev_status_path))
    r_reg1_dirty_g6 = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(dirty_g6_rep), "--check-review", str(rev_status_path))
    r_reg1_nosha_g6 = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(nosha_g6_rep), "--check-review", str(rev_status_path))
    case(
        "C4-reg1 비-G6/실패/dirty/SHA누락 보고서에 --check-review 실행 시 종료 2",
        pre_g6_rep.is_file()
        and r_reg1_pre.returncode == 2
        and r_reg1_empty.returncode == 2
        and r_reg1_fail_g6.returncode == 2
        and r_reg1_dirty_g6.returncode == 2
        and r_reg1_nosha_g6.returncode == 2,
        f"pre={r_reg1_pre.returncode} empty={r_reg1_empty.returncode} fail_g6={r_reg1_fail_g6.returncode} "
        f"dirty={r_reg1_dirty_g6.returncode} nosha={r_reg1_nosha_g6.returncode}",
    )

    def _write_rv(name: str, body: str) -> Path:
        p = base / name
        p.write_text(body, encoding="utf-8", newline="\n")
        return p

    # Option B: Schema / file-kind validation (exit 2)
    md_file = _write_rv("optb_wrong.md", "판정: PASS\n")
    bad_json = _write_rv("optb_bad.status.json", "{not-json\n")
    nondict_json = _write_rv("optb_nondict.status.json", "[]\n")
    bad_list_type = _write_json("optb_badtype.status.json", _base_status(s9_delivered_tests="not-a-list"))
    bad_list_elem = _write_json("optb_badelem.status.json", _base_status(s9_delivered_tests=[123]))
    r_sch_md = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rep_path), "--check-review", str(md_file))
    r_sch_badj = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rep_path), "--check-review", str(bad_json))
    r_sch_nd = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rep_path), "--check-review", str(nondict_json))
    r_sch_bt = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rep_path), "--check-review", str(bad_list_type))
    r_sch_be = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rep_path), "--check-review", str(bad_list_elem))
    case(
        "C4-optb-schema .md(힌트 포함) · 깨진 JSON · 비객체 JSON · s9_delivered_tests 타입 오류 -> 종료 2",
        r_sch_md.returncode == 2
        and ".status.json" in (r_sch_md.stderr + r_sch_md.stdout)
        and r_sch_badj.returncode == 2
        and r_sch_nd.returncode == 2
        and r_sch_bt.returncode == 2
        and r_sch_be.returncode == 2,
        f"md=({r_sch_md.returncode},{r_sch_md.stderr!r}) badj={r_sch_badj.returncode} nd={r_sch_nd.returncode} "
        f"bt={r_sch_bt.returncode} be={r_sch_be.returncode}",
    )

    # Option B: Trust checks (exit 1) + 0-exception / skipped: true reports
    other_sha = "1" * 40 if g6_target_sha != "1" * 40 else "2" * 40
    fb_out_path = str(base / "optb_fallback_r1fba.md")
    st_missing_key = _base_status()
    del st_missing_key["s9_delivered_tests"]
    trust_cases = [
        ("invalid-with-fb", _base_status(valid=False, fallback_next={"out": fb_out_path}), fb_out_path + ".status.json"),
        ("verdict-revise", _base_status(verdict="REVISE"), ""),
        ("not-fresh", _base_status(fresh_session=False), ""),
        ("changed-files", _base_status(changed=["a.py"]), ""),
        ("doc-audit", _base_status(doc_audit="plan"), ""),
        ("scope-tests", _base_status(scope="tests"), ""),
        ("head-dirty", _base_status(head_dirty=True), ""),
        ("wrong-head-sha", _base_status(head_sha=other_sha), ""),
        ("short-head-sha", _base_status(head_sha=g6_target_sha[:10]), ""),
        ("null-head-sha", _base_status(head_sha=None), ""),
        ("missing-delivered", st_missing_key, ""),
        ("stale-gate-sha", _base_status(s9_gate_target_sha=other_sha), ""),
        ("dirty-gate-report", _base_status(s9_gate_dirty=True), ""),
        ("missing-gate-dirty", _base_status(s9_gate_dirty=None), ""),
    ]
    trust_bad: list[str] = []
    for label, st_obj, want_hint in trust_cases:
        sp = _write_json(f"optb_trust_{label}.status.json", st_obj)
        rr = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rep_path), "--check-review", str(sp))
        if rr.returncode != 1 or (want_hint and want_hint not in rr.stdout):
            trust_bad.append(f"{label}:rc={rr.returncode},out={rr.stdout[:180]!r}")

    zero_exc_rep = _write_json(
        "optb_zero_exc.json",
        {
            "evidence": {"target_sha": g6_target_sha, "dirty": False},
            "s9_review_input": {"exception_admitted_tests": []},
        },
    )
    skipped_rep = _write_json(
        "optb_skipped.json",
        {
            "evidence": {"target_sha": g6_target_sha, "dirty": False},
            "gates": [{"id": "G6", "passed": True, "admission": {"skipped": True}}],
        },
    )
    st_valid_empty = _write_json(
        "optb_valid_empty.status.json",
        _base_status(s9_delivered_mode=None, s9_delivered_tests=[], s9_gate_target_sha=None),
    )
    st_revise_empty = _write_json(
        "optb_revise_empty.status.json",
        _base_status(verdict="REVISE", s9_delivered_mode=None, s9_delivered_tests=[], s9_gate_target_sha=None),
    )
    st_wrongsha_empty = _write_json(
        "optb_wrongsha_empty.status.json",
        _base_status(head_sha=other_sha, s9_delivered_mode=None, s9_delivered_tests=[], s9_gate_target_sha=None),
    )
    for rname, rpath in (("zero-exc", zero_exc_rep), ("skipped", skipped_rep)):
        rr_ok = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rpath), "--check-review", str(st_valid_empty))
        rr_rev = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rpath), "--check-review", str(st_revise_empty))
        rr_sha = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rpath), "--check-review", str(st_wrongsha_empty))
        if rr_ok.returncode != 0 or rr_rev.returncode != 1 or rr_sha.returncode != 1:
            trust_bad.append(f"{rname}:ok={rr_ok.returncode},rev={rr_rev.returncode},sha={rr_sha.returncode}")
    case(
        "C4-optb-trust 비신뢰 상태(valid/verdict/fresh/changed/doc_audit/scope/dirty/head_sha/누락필드/stale gate SHA) 및 예외 0건·skipped 대조",
        bool(full_nodeid) and not trust_bad,
        f"nodeid={full_nodeid!r} bad={trust_bad}",
    )

    # Option B F1 end-to-end repro: dirty GT report (D-02) on commit A, restored & reviewed cleanly on A -> exit 1
    orig_test_file = repo / "tests" / "unit" / "test_demo.py"
    orig_test_text = orig_test_file.read_text(encoding="utf-8")
    write_text(repo, "tests/unit/test_demo.py", orig_test_text.replace("D-01", "D-02"))
    dirty_pre_rep = _write_json(
        "optb_f1_dirty_pre_g6.json",
        {
            "role": "implementer",
            "evidence": {"target_sha": g6_target_sha, "dirty": True},
            "s9_review_input": {
                "mode": "pre_g6",
                "admission_base": p0,
                "new_tests": [
                    {
                        "test": full_nodeid,
                        "ids": ["FR-001"],
                        "basis": "boundary",
                        "anchors": ["D-02"],
                        "basis_detail": "임시 변경 근거 D-02",
                    }
                ],
            },
        },
    )
    write_text(repo, "tests/unit/test_demo.py", orig_test_text)
    f1_in = _write_rv("optb_f1_in.md", "S9 구현 검토 요청입니다.\n")
    f1_out = base / "optb_f1_out.md"
    r_f1_rv = run_py(
        repo,
        "adapters/tools/review_run.py",
        "--agent", "agy",
        "--model", "fake-model",
        "--bin", str(fake_rev),
        "--cwd", str(repo),
        "--scope", "impl",
        "--gate-report", str(dirty_pre_rep),
        "--prompt-file", str(f1_in),
        "--out", str(f1_out),
        "--cap-seconds", "30",
    )
    f1_prompt_path = Path(str(f1_out) + ".prompt.md")
    f1_prompt = f1_prompt_path.read_text(encoding="utf-8") if f1_prompt_path.is_file() else ""
    f1_st_path = Path(str(f1_out) + ".status.json")
    f1_st = json.loads(f1_st_path.read_text(encoding="utf-8")) if f1_st_path.is_file() else {}
    r_f1_chk = run_py(
        repo, "harness/test_meaning.py", "s9-input",
        "--gate-report", str(rep_path),
        "--check-review", str(f1_st_path),
    )
    case(
        "C4-optb-f1 dirty GT 보고서(D-02)를 같은 커밋 깨끗한 트리에서 검토(head_dirty=false) -> s9_gate_dirty=true 및 --check-review 종료 1",
        r_f1_rv.returncode == 0
        and "D-02" in f1_prompt
        and f1_st.get("head_sha") == g6_target_sha
        and f1_st.get("head_dirty") is False
        and f1_st.get("s9_gate_dirty") is True
        and r_f1_chk.returncode == 1
        and "dirty" in r_f1_chk.stdout,
        f"rv={r_f1_rv.returncode} has_d02={'D-02' in f1_prompt} head_dirty={f1_st.get('head_dirty')!r} "
        f"gate_dirty={f1_st.get('s9_gate_dirty')!r} chk=({r_f1_chk.returncode},{r_f1_chk.stdout[:200]!r})",
    )

    # Option B: multi-file union, --s9-only-test (F3), manual heading skip, nodeid normalization
    extra_test = "tests/unit/test_demo.py::test_followup_extra"
    two_exc_rep = _write_json(
        "optb_two_exc.json",
        {
            "evidence": {"target_sha": g6_target_sha, "dirty": False},
            "s9_review_input": {
                "exception_admitted_tests": [
                    {"test": full_nodeid, "ids": ["FR-001"], "basis": "boundary", "anchors": ["D-01"]},
                    {"test": extra_test, "ids": ["FR-001"], "basis": "repro", "anchors": ["D-01"]},
                ]
            },
        },
    )
    fu_in = _write_rv("optb_fu_in.md", "S9 누락 테스트 후속 구현 검토 요청입니다.\n")
    fu_out = base / "optb_fu_out.md"
    r_fu = run_py(
        repo,
        "adapters/tools/review_run.py",
        "--agent", "agy",
        "--model", "fake-model",
        "--bin", str(fake_rev),
        "--cwd", str(repo),
        "--scope", "impl",
        "--gate-report", str(two_exc_rep),
        "--s9-only-test", extra_test,
        "--prompt-file", str(fu_in),
        "--out", str(fu_out),
        "--cap-seconds", "30",
    )
    fu_prompt_path = Path(str(fu_out) + ".prompt.md")
    fu_prompt = fu_prompt_path.read_text(encoding="utf-8") if fu_prompt_path.is_file() else ""
    fu_status_path = Path(str(fu_out) + ".status.json")
    fu_status = json.loads(fu_status_path.read_text(encoding="utf-8")) if fu_status_path.is_file() else {}
    r_fu_alone = run_py(
        repo, "harness/test_meaning.py", "s9-input",
        "--gate-report", str(two_exc_rep),
        "--check-review", str(fu_status_path),
    )
    r_union_miss = run_py(
        repo, "harness/test_meaning.py", "s9-input",
        "--gate-report", str(two_exc_rep),
        "--check-review", str(rev_status_path),
    )
    r_union_ok = run_py(
        repo, "harness/test_meaning.py", "s9-input",
        "--gate-report", str(two_exc_rep),
        "--check-review", str(rev_status_path),
        "--check-review", str(fu_status_path),
    )
    unk_out = base / "optb_fu_unknown_out.md"
    r_only_unk = run_py(
        repo,
        "adapters/tools/review_run.py",
        "--agent", "agy",
        "--model", "fake-model",
        "--bin", str(fake_rev),
        "--cwd", str(repo),
        "--scope", "impl",
        "--gate-report", str(two_exc_rep),
        "--s9-only-test", "tests/no_such.py::test_x",
        "--prompt-file", str(fu_in),
        "--out", str(unk_out),
        "--cap-seconds", "30",
    )
    only_tests_scope_out = base / "optb_fu_tests_scope_out.md"
    r_only_tests_scope = run_py(
        repo,
        "adapters/tools/review_run.py",
        "--agent", "agy",
        "--model", "fake-model",
        "--bin", str(fake_rev),
        "--cwd", str(repo),
        "--scope", "tests",
        "--gate-report", str(two_exc_rep),
        "--s9-only-test", extra_test,
        "--prompt-file", str(fu_in),
        "--out", str(only_tests_scope_out),
        "--cap-seconds", "30",
    )
    manual_in = _write_rv("optb_manual_in.md", "## S9 검토 필수 확인\n\n수동으로 복사한 절입니다.\n")
    only_manual_out = base / "optb_only_manual_out.md"
    r_only_manual = run_py(
        repo,
        "adapters/tools/review_run.py",
        "--agent", "agy",
        "--model", "fake-model",
        "--bin", str(fake_rev),
        "--cwd", str(repo),
        "--scope", "impl",
        "--gate-report", str(two_exc_rep),
        "--s9-only-test", extra_test,
        "--prompt-file", str(manual_in),
        "--out", str(only_manual_out),
        "--cap-seconds", "30",
    )
    manual_out = base / "optb_manual_out.md"
    r_manual = run_py(
        repo,
        "adapters/tools/review_run.py",
        "--agent", "agy",
        "--model", "fake-model",
        "--bin", str(fake_rev),
        "--cwd", str(repo),
        "--scope", "impl",
        "--gate-report", str(rep_path),
        "--prompt-file", str(manual_in),
        "--out", str(manual_out),
        "--cap-seconds", "30",
    )
    manual_st_path = Path(str(manual_out) + ".status.json")
    manual_st = json.loads(manual_st_path.read_text(encoding="utf-8")) if manual_st_path.is_file() else {}
    r_manual_chk = run_py(
        repo, "harness/test_meaning.py", "s9-input",
        "--gate-report", str(rep_path),
        "--check-review", str(manual_st_path),
    )
    norm_bad: list[str] = []
    for label, delivered_item, want_rc in (
        ("backslash-param", full_nodeid.replace("/", "\\") + "[a]", 0),
        ("underscore-suffix", full_nodeid + "_other", 1),
        ("korean-suffix", full_nodeid + "추가", 1),
    ):
        np = _write_json(f"optb_norm_{label}.status.json", _base_status(s9_delivered_tests=[delivered_item]))
        rr = run_py(repo, "harness/test_meaning.py", "s9-input", "--gate-report", str(rep_path), "--check-review", str(np))
        if rr.returncode != want_rc:
            norm_bad.append(f"{label}:want={want_rc},got={rr.returncode}")
    case(
        "C4-optb-union-and-manual --s9-only-test 누락 시험 단독 첨부 · 합집합 -> 0 · 단독 -> 1 · 미존재 -> 2 · 수동 S9 제목 미첨부 -> 1 · nodeid 정규화 경계",
        r_fu.returncode == 0
        and extra_test in fu_prompt
        and full_nodeid not in fu_prompt
        and fu_status.get("s9_delivered_tests") == [extra_test]
        and fu_status.get("s9_gate_dirty") is False
        and r_fu_alone.returncode == 1
        and "test_doc_basis" in r_fu_alone.stdout
        and r_union_miss.returncode == 1
        and "test_followup_extra" in r_union_miss.stdout
        and "--s9-only-test" in r_union_miss.stdout
        and r_union_ok.returncode == 0
        and r_only_unk.returncode == 2
        and r_only_tests_scope.returncode == 2
        and r_only_manual.returncode == 2
        and r_manual.returncode == 0
        and manual_st.get("s9_delivered_tests") == []
        and manual_st.get("s9_delivered_mode") is None
        and r_manual_chk.returncode == 1
        and not norm_bad,
        f"fu=({r_fu.returncode},has_b={extra_test in fu_prompt},has_a={full_nodeid in fu_prompt},"
        f"delivered={fu_status.get('s9_delivered_tests')!r},gate_dirty={fu_status.get('s9_gate_dirty')!r}) "
        f"fu_alone=({r_fu_alone.returncode},{r_fu_alone.stdout[:120]!r}) "
        f"miss=({r_union_miss.returncode},{r_union_miss.stdout[:180]!r}) ok={r_union_ok.returncode} "
        f"unk={r_only_unk.returncode} tests_scope={r_only_tests_scope.returncode} "
        f"manual=({r_manual.returncode},{manual_st.get('s9_delivered_tests')!r},{manual_st.get('s9_delivered_mode')!r},"
        f"chk={r_manual_chk.returncode}) norm_bad={norm_bad}",
    )

    # Regression #5: review_run.py --scope tests, official WO-01-tests.md, & S5 heading suppress S9 section and record scope=tests (F2)
    reg5_specs = [
        ("untitled-scope-tests-implicit", "r5_untitled_scope_tests_implicit_out.md", "검토 요청입니다.\n", ["--scope", "tests"], False),
        ("untitled-scope-tests-explicit", "r5_untitled_scope_tests_explicit_out.md", "검토 요청입니다.\n", ["--scope", "tests", "--gate-report", str(rep_path)], False),
        ("s5-titled-explicit-no-scope", "r5_s5_titled_explicit_no_scope_out.md", "## S5 테스트 검토\n\n테스트를 검토해 주세요.\n", ["--gate-report", str(rep_path)], True),
        ("official-wo01-tests-md", "WO-01-tests.md", "테스트를 검토해 주세요.\n", ["--gate-report", str(rep_path)], True),
    ]
    reg5_bad: list[str] = []
    for label, out_name, ptxt, extra, check_zero_skip in reg5_specs:
        pin = _write_rv(f"r5_{label}_in.md", ptxt)
        pout = base / out_name
        rr = run_py(
            repo,
            "adapters/tools/review_run.py",
            "--agent", "agy",
            "--model", "fake-model",
            "--bin", str(fake_rev),
            "--cwd", str(repo),
            "--prompt-file", str(pin),
            "--out", str(pout),
            "--cap-seconds", "30",
            *extra,
        )
        sp_path = Path(str(pout) + ".prompt.md")
        sp_text = sp_path.read_text(encoding="utf-8") if sp_path.is_file() else ""
        st_path = Path(str(pout) + ".status.json")
        st_doc = json.loads(st_path.read_text(encoding="utf-8")) if st_path.is_file() else {}
        if (
            rr.returncode != 0
            or not sp_path.is_file()
            or "## S9 검토 필수 확인" in sp_text
            or st_doc.get("scope") != "tests"
            or st_doc.get("s9_delivered_tests") != []
            or st_doc.get("s9_delivered_mode") is not None
        ):
            reg5_bad.append(
                f"{label}:rc={rr.returncode},exists={sp_path.is_file()},has_s9={'## S9 검토 필수 확인' in sp_text},"
                f"scope={st_doc.get('scope')!r},tests={st_doc.get('s9_delivered_tests')!r},mode={st_doc.get('s9_delivered_mode')!r}"
            )
        elif check_zero_skip:
            for rname, rpath in (("zero-exc", zero_exc_rep), ("skipped", skipped_rep)):
                rc_zs = run_py(
                    repo, "harness/test_meaning.py", "s9-input",
                    "--gate-report", str(rpath), "--check-review", str(st_path),
                )
                if rc_zs.returncode != 1:
                    reg5_bad.append(f"{label}/{rname}:want=1,got={rc_zs.returncode}")
    # R2-01: official templates/s5-test-review.md combined with impl scope / WO-01-impl.md / --s9-only-test must exit 2
    s5_tpl_path = ROOT / "templates" / "s5-test-review.md"
    r2_01_bad: list[str] = []
    if not s5_tpl_path.is_file():
        r2_01_bad.append("missing-templates-s5-test-review")
    else:
        s5_tpl_in = _write_rv("r2_01_s5_tpl_in.md", s5_tpl_path.read_text(encoding="utf-8"))
        for label, out_name, extra in (
            ("s5-impl-file-only-test", "WO-01-impl.md", ["--gate-report", str(two_exc_rep), "--s9-only-test", extra_test]),
            ("s5-scope-impl-gate-report", "r2_01_s5_scope_impl.md", ["--scope", "impl", "--gate-report", str(rep_path)]),
            ("s5-tests-file-only-test", "r2_01_WO-01-tests.md", ["--gate-report", str(two_exc_rep), "--s9-only-test", extra_test]),
        ):
            rr = run_py(
                repo,
                "adapters/tools/review_run.py",
                "--agent", "agy",
                "--model", "fake-model",
                "--bin", str(fake_rev),
                "--cwd", str(repo),
                "--prompt-file", str(s5_tpl_in),
                "--out", str(base / out_name),
                "--cap-seconds", "30",
                *extra,
            )
            if rr.returncode != 2:
                r2_01_bad.append(f"{label}:want=2,got={rr.returncode}")
        # Direct helper guard: even scope="impl" refuses to attach S9 when prompt has S5 heading
        helper_chk = run_py(
            repo,
            "-c",
            (
                "import sys; from pathlib import Path; "
                f"sys.path.insert(0, {str(repo / 'adapters' / 'tools')!r}); "
                "import review_run as rr; "
                f"txt = Path({str(s5_tpl_in)!r}).read_text(encoding='utf-8'); "
                f"sec, err = rr.load_s9_exception_section(Path({str(repo)!r}), {str(rep_path)!r}, prompt_text=txt, scope='impl'); "
                "assert sec == '' and err is None, (sec[:80], err)"
            ),
        )
        if helper_chk.returncode != 0:
            r2_01_bad.append(f"helper-scope-impl-s5:rc={helper_chk.returncode},err={helper_chk.stderr[-120:]!r}")
    reg5_bad.extend(r2_01_bad)
    case(
        "C4-reg5 review_run.py: --scope tests · 공식 WO-01-tests.md · S5 제목 -> scope=tests/미첨부/종료 1, impl 충돌(R2-01) -> 종료 2",
        not reg5_bad,
        f"bad={reg5_bad}",
    )


# --------------------------------------------------------------------------- 조건 5
def cond5_v2_compat_and_v3_delegated(case, base: Path) -> None:
    # 5a: v2 고정([rules] pin = 2) + rules.py sync -> 같은 세션 test_author + implementer 차단 유지
    wo_v2 = "WO-V2"
    repo_v2, _ = init_v3_repo(
        base, "cond5_v2",
        gates_toml=BASIC_GATES_TOML,
        slices_toml=f'[slice.{wo_v2}]\ntitle = "v2 호환"\nfiles = ["src/demo/a.py"]\ntests = ["tests/unit/test_demo.py"]\n',
        assignments_toml=f'[slice.{wo_v2}]\nstatus = "open"\ntest_author = "codex"\nimplementer = "agy"\nadversary = "claude"\n',
    )
    roles_p = repo_v2 / "config" / "roles.toml"
    roles_p.write_text(
        roles_p.read_text(encoding="utf-8") + "\n[rules]\npin = 2\n",
        encoding="utf-8",
        newline="\n",
    )
    r_sync = run_py(repo_v2, "harness/rules.py", "sync", "--wo", wo_v2)
    r_ta = run_py(repo_v2, "harness/mark.py", "session", "--wo", wo_v2, "--role", "test_author", "--value", "sess-v2-same")
    r_im = run_py(repo_v2, "harness/mark.py", "session", "--wo", wo_v2, "--role", "implementer", "--value", "sess-v2-same")
    append_event(repo_v2, {"ts": "2026-12-28T01:00:00Z", "kind": "role_session", "wo": wo_v2, "role": "implementer", "session": "sess-v2-same"})
    ga_rc, ga_doc, _ = check_ga(repo_v2)
    viols = ga_doc.get("violations") or []
    case(
        "C5-v2 [rules] pin = 2 동기화 저장소는 같은 세션 test_author+implementer 를 mark.py 와 GA([세션]) 모두 차단",
        r_sync.returncode == 0
        and r_ta.returncode == 0
        and r_im.returncode == 1
        and ga_rc == 1
        and any("[세션]" in v for v in viols),
        f"sync={r_sync.returncode} {r_sync.stderr[-150:]} ta={r_ta.returncode} im={r_im.returncode} ga={ga_rc} viols={viols}",
    )

    # 5b: v3 에서 implementer 를 다른 에이전트로 배정 -> new_slice --write · GA · delegate · close 통과
    wo_d = "WO-51"
    tag_d = "wo51-base"
    repo_d, p0_d = init_v3_repo(
        base, "cond5_v3_delegated",
        gates_toml=BASIC_GATES_TOML,
        slices_toml='[slice.WO-0]\ntitle = "기존"\nfiles = ["src/demo/x.py"]\ntests = ["tests/unit/test_x.py"]\n',
        assignments_toml=(
            f'[slice.{wo_d}]\nstatus = "open"\ntest_author = "codex"\nimplementer = "agy"\nadversary = "claude"\n'
        ),
    )
    r_ns = run_py(
        repo_d, "harness/new_slice.py",
        "--slice", wo_d,
        "--title", "위임 구현 호환",
        "--files", "src/demo/a.py",
        "--tests", "tests/unit/test_demo.py",
        "--risk", "medium",
        "--write",
    )
    wo_md = repo_d / "work_orders" / f"{wo_d}.md"
    cfg_draft = repo_d / "reports" / f"{wo_d}-config-draft.toml"
    draft_slices_txt = ""
    draft_ok = False
    if cfg_draft.is_file() and wo_md.is_file():
        raw_draft = cfg_draft.read_text(encoding="utf-8")
        if "\n# config/assignments.toml\n" in raw_draft:
            draft_slices_txt, commented_asg = raw_draft.split("\n# config/assignments.toml\n", 1)
            draft_slices_txt = draft_slices_txt.strip() + "\n"
            ds_tbl = tomllib.loads(draft_slices_txt).get("slice", {}).get(wo_d, {})
            asg_already_note = f"# config/assignments.toml 에 이미 [slice.{wo_d}] 배정이 있습니다." in commented_asg
            wo_txt = wo_md.read_text(encoding="utf-8")
            draft_ok = (
                ds_tbl.get("files") == ["src/demo/a.py"]
                and ds_tbl.get("risk") == "medium"
                and (ds_tbl.get("mutation_config") or {}).get("pytest_add_cli_args_test_selection") == ["tests/unit/test_demo.py"]
                and asg_already_note
                and "agent: agy" in wo_txt
                and wo_d in wo_txt
            )
    # new_slice 가 생성한 초안의 slice 절을 그대로 반영하되, 임시 저장소에는 pytest/mutmut 이 없으므로
    # draft_ok 검증 뒤에 G2 cmd 만 가짜 통과 명령으로 바꾸고 mutation_config 주입 구간은 뺀다.
    if draft_slices_txt:
        dummy_g2 = f'cmd = ["{PY.replace(chr(92), "/")}", "-c", "import sys; sys.exit(0)"]'
        patched_lines: list[str] = []
        skip_mc = False
        for ln in draft_slices_txt.splitlines():
            if ln.strip() == f"[slice.{wo_d}.mutation_config]":
                skip_mc = True
                continue
            if skip_mc:
                if ln.startswith("["):
                    skip_mc = False
                else:
                    continue
            if ln.startswith("cmd = "):
                patched_lines.append(dummy_g2)
            else:
                patched_lines.append(ln)
        write_text(repo_d, "config/slices.toml", "\n".join(patched_lines) + "\n")
    commit_all(repo_d, "add-slice")
    setup_locked_slice(
        repo_d, wo_d, tag_d, risk="medium",
        test_author_session="sess-ta-5d",
        impl_session="sess-impl-5d",
        tests_review_session="sess-rev-t5d",
        tests_head=p0_d,
    )
    ga_d_rc, ga_d_doc, _ = check_ga(repo_d)
    del_d_rc, del_d_doc, _ = check_step_json(repo_d, wo_d, "delegate")
    write_text(repo_d, "src/demo/a.py", "def value() -> int:\n    return 55\n")
    c_d = commit_all(repo_d, "impl-5d")
    rg_d = run_gates_sub(repo_d, "--role", "implementer", "--base", tag_d, "--slice", wo_d, "--wo", wo_d)
    rv_d = run_py(
        repo_d, "harness/mark.py", "review", "claude", "--wo", wo_d, "--round", "2",
        "--defects", "0", "--role", "adversary", "--scope", "impl",
        "--head", c_d, "--session", "sess-rev-i5d",
    )
    cl_d_rc, cl_d_doc, _ = check_step_json(repo_d, wo_d, "close")
    case(
        "C5-v3-delegated implementer 배정 시 new_slice --write 초안·지시서 생성 및 반영 후 GA·delegate·close 통과",
        r_ns.returncode == 0
        and wo_md.is_file()
        and cfg_draft.is_file()
        and draft_ok
        and ga_d_rc == 0
        and del_d_rc == 0
        and rg_d.returncode == 0
        and rv_d.returncode == 0
        and cl_d_rc == 0,
        f"ns={r_ns.returncode} {r_ns.stderr[-150:]} wo={wo_md.is_file()} draft={cfg_draft.is_file()} draft_ok={draft_ok} "
        f"ga={ga_d_rc} {ga_d_doc} del={del_d_rc} {del_d_doc.get('blockers')} rg={rg_d.returncode} "
        f"rv={rv_d.returncode} cl={cl_d_rc} {cl_d_doc.get('blockers')}",
    )

    # Regression #4: new_slice.py target-slice assignment priority & whitespace implementer
    def _parse_draft_assign(draft_file: Path, slice_id: str) -> dict:
        raw = draft_file.read_text(encoding="utf-8")
        _, commented_asg = raw.split("\n# config/assignments.toml\n", 1)
        uncommented = "\n".join(
            ln[2:] if ln.startswith("# ") else ("" if ln == "#" else ln)
            for ln in commented_asg.splitlines()
        ).strip() + "\n"
        return tomllib.loads(uncommented).get("slice", {}).get(slice_id, {})

    # 4a: target WO-51 has test_author only, last WO-52 has implementer = "agy" -> omits work order
    repo_r4a, _ = init_v3_repo(
        base, "cond5_reg4a",
        gates_toml=BASIC_GATES_TOML,
        slices_toml='[slice.WO-0]\ntitle = "기존"\nfiles = ["src/demo/x.py"]\ntests = ["tests/unit/test_x.py"]\n',
        assignments_toml=(
            '[slice.WO-51]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n\n'
            '[slice.WO-52]\nstatus = "open"\ntest_author = "codex"\nimplementer = "agy"\nadversary = "claude"\n'
        ),
    )
    ns_4a = run_py(
        repo_r4a, "harness/new_slice.py",
        "--slice", "WO-51", "--title", "대상 미배정 우선", "--files", "src/demo/a.py",
        "--tests", "tests/unit/test_demo.py", "--risk", "medium", "--write",
    )
    wo_4a = repo_r4a / "work_orders" / "WO-51.md"
    draft_4a = repo_r4a / "reports" / "WO-51-config-draft.toml"
    raw_4a = draft_4a.read_text(encoding="utf-8") if draft_4a.is_file() else ""
    case(
        "C5-reg4a 대상 WO-51 미배정 · 마지막 WO-52 implementer 배정 시 지시서 생략 · 기존 배정 안내",
        ns_4a.returncode == 0
        and draft_4a.is_file()
        and not wo_4a.exists()
        and "# config/assignments.toml 에 이미 [slice.WO-51] 배정이 있습니다." in raw_4a
        and 'implementer = "agy"' not in raw_4a,
        f"rc={ns_4a.returncode} wo_exists={wo_4a.exists()} raw={raw_4a[-200:]!r}",
    )

    # 4b: target WO-51 has implementer = "agy", last WO-52 has test_author only -> generates work order with agent: agy
    repo_r4b, _ = init_v3_repo(
        base, "cond5_reg4b",
        gates_toml=BASIC_GATES_TOML,
        slices_toml='[slice.WO-0]\ntitle = "기존"\nfiles = ["src/demo/x.py"]\ntests = ["tests/unit/test_x.py"]\n',
        assignments_toml=(
            '[slice.WO-51]\nstatus = "open"\ntest_author = "codex"\nimplementer = "agy"\nadversary = "claude"\n\n'
            '[slice.WO-52]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n'
        ),
    )
    ns_4b = run_py(
        repo_r4b, "harness/new_slice.py",
        "--slice", "WO-51", "--title", "대상 배정 우선", "--files", "src/demo/a.py",
        "--tests", "tests/unit/test_demo.py", "--risk", "medium", "--write",
    )
    wo_4b = repo_r4b / "work_orders" / "WO-51.md"
    wo_4b_txt = wo_4b.read_text(encoding="utf-8") if wo_4b.is_file() else ""
    case(
        "C5-reg4b 대상 WO-51 implementer 배정 · 마지막 WO-52 미배정 시 agent: agy 지시서 생성",
        ns_4b.returncode == 0 and wo_4b.is_file() and "agent: agy" in wo_4b_txt,
        f"rc={ns_4b.returncode} wo_exists={wo_4b.is_file()} has_agent={'agent: agy' in wo_4b_txt}",
    )

    # 4c (F2): existing whitespace implementer -> exit 2 (aligned with GA); new slice draft omits key & passes GA
    repo_r4c, _ = init_v3_repo(
        base, "cond5_reg4c",
        gates_toml=BASIC_GATES_TOML,
        slices_toml='[slice.WO-0]\ntitle = "기존"\nfiles = ["src/demo/x.py"]\ntests = ["tests/unit/test_x.py"]\n',
        assignments_toml=(
            '[slice.WO-51]\nstatus = "open"\ntest_author = "codex"\nimplementer = "   "\nadversary = "claude"\n'
        ),
    )
    ns_4c = run_py(
        repo_r4c, "harness/new_slice.py",
        "--slice", "WO-51", "--title", "공백 구현자 거부", "--files", "src/demo/a.py",
        "--tests", "tests/unit/test_demo.py", "--risk", "medium", "--write",
    )
    wo_4c = repo_r4c / "work_orders" / "WO-51.md"
    draft_4c = repo_r4c / "reports" / "WO-51-config-draft.toml"
    ns_4c_new = run_py(
        repo_r4c, "harness/new_slice.py",
        "--slice", "WO-53", "--title", "공백 구현자 초안 제외", "--files", "src/demo/a.py",
        "--tests", "tests/unit/test_demo.py", "--risk", "medium", "--write",
    )
    wo_4c_new = repo_r4c / "work_orders" / "WO-53.md"
    draft_4c_new = repo_r4c / "reports" / "WO-53-config-draft.toml"
    asg_4c_new = _parse_draft_assign(draft_4c_new, "WO-53") if draft_4c_new.is_file() else {}
    ga_4c_rc = -1
    ga_4c_viols: list[str] = []
    if draft_4c_new.is_file():
        raw_new = draft_4c_new.read_text(encoding="utf-8")
        if "\n# config/assignments.toml\n" in raw_new:
            _, commented = raw_new.split("\n# config/assignments.toml\n", 1)
            uncommented = "\n".join(
                ln[2:] if ln.startswith("# ") else (ln[1:] if ln.startswith("#") else ln)
                for ln in commented.splitlines()
            ).strip() + "\n"
            write_text(repo_r4c, "config/assignments.toml", uncommented)
            ga_4c_rc, ga_4c_doc, _ = check_ga(repo_r4c)
            ga_4c_viols = ga_4c_doc.get("violations") or []
    case(
        "C5-reg4c 기존 공백 implementer 는 종료 2 거부(무파일), 새 슬라이스 초안은 키 제외·지시서 생략 후 GA 통과",
        ns_4c.returncode == 2
        and "implementer" in ns_4c.stderr
        and not wo_4c.exists()
        and not draft_4c.exists()
        and ns_4c_new.returncode == 0
        and draft_4c_new.is_file()
        and not wo_4c_new.exists()
        and "implementer" not in asg_4c_new
        and ga_4c_rc == 0,
        f"rc={ns_4c.returncode} err={ns_4c.stderr!r} wo={wo_4c.exists()} draft={draft_4c.exists()} "
        f"new_rc={ns_4c_new.returncode} new_wo={wo_4c_new.exists()} new_asg={asg_4c_new} "
        f"ga={ga_4c_rc} viols={ga_4c_viols}",
    )

    # 4d (F3): corrupted role-state.json must fail new_slice (exit 2) even when target slice already exists
    repo_r4d, _ = init_v3_repo(
        base, "cond5_reg4d",
        gates_toml=BASIC_GATES_TOML,
        slices_toml='[slice.WO-0]\ntitle = "기존"\nfiles = ["src/demo/x.py"]\ntests = ["tests/unit/test_x.py"]\n',
        assignments_toml=(
            '[slice.WO-51]\nstatus = "open"\ntest_author = "codex"\nimplementer = "agy"\nadversary = "claude"\n'
        ),
    )
    write_text(repo_r4d, "config/role-state.json", "{broken json\n")
    ns_4d_existing = run_py(
        repo_r4d, "harness/new_slice.py",
        "--slice", "WO-51", "--title", "손상 상태 기존 배정 차단", "--files", "src/demo/a.py",
        "--tests", "tests/unit/test_demo.py", "--risk", "medium", "--write",
    )
    ns_4d_new = run_py(
        repo_r4d, "harness/new_slice.py",
        "--slice", "WO-53", "--title", "손상 상태 신규 배정 차단", "--files", "src/demo/a.py",
        "--tests", "tests/unit/test_demo.py", "--risk", "medium", "--write",
    )
    write_text(repo_r4d, "config/role-state.json", "[]\n")
    ns_4d_list_existing = run_py(
        repo_r4d, "harness/new_slice.py",
        "--slice", "WO-51", "--title", "배열 상태 기존 배정 차단", "--files", "src/demo/a.py",
        "--tests", "tests/unit/test_demo.py", "--risk", "medium", "--write",
    )
    ns_4d_list_new = run_py(
        repo_r4d, "harness/new_slice.py",
        "--slice", "WO-53", "--title", "배열 상태 신규 배정 차단", "--files", "src/demo/a.py",
        "--tests", "tests/unit/test_demo.py", "--risk", "medium", "--write",
    )
    case(
        "C5-reg4d role-state.json 손상(파싱 오류 · 최상위 배열) 시 기존(WO-51)과 신규(WO-53) 모두 종료 2 거부(무파일 · 예외 없음)",
        ns_4d_existing.returncode == 2
        and ns_4d_new.returncode == 2
        and ns_4d_list_existing.returncode == 2
        and ns_4d_list_new.returncode == 2
        and "AttributeError" not in ns_4d_list_existing.stderr
        and "AttributeError" not in ns_4d_list_new.stderr
        and not (repo_r4d / "work_orders" / "WO-51.md").exists()
        and not (repo_r4d / "reports" / "WO-51-config-draft.toml").exists()
        and not (repo_r4d / "work_orders" / "WO-53.md").exists()
        and not (repo_r4d / "reports" / "WO-53-config-draft.toml").exists(),
        f"existing={ns_4d_existing.returncode} {ns_4d_existing.stderr[-150:]!r} "
        f"new={ns_4d_new.returncode} {ns_4d_new.stderr[-150:]!r} "
        f"list_existing={ns_4d_list_existing.returncode} {ns_4d_list_existing.stderr[-150:]!r} "
        f"list_new={ns_4d_list_new.returncode} {ns_4d_list_new.stderr[-150:]!r}",
    )


def polish_regressions(case, base: Path) -> None:
    # C4-polish-gt-auto: implementer + --slice + --only GT without --admission-base or slices.toml admission_base
    wo = "WO-01"
    tag = "wo01-base"
    repo, _ = init_v3_repo(
        base, "polish_gt_auto",
        gates_toml=SIMPLE_GATES_TOML,
        slices_toml=(
            f'[slice.{wo}]\n'
            'title = "GT 자동 잠금 전 해석"\n'
            'files = ["src/demo/a.py"]\n'
            'tests = ["tests/unit/test_demo.py"]\n'
        ),
        assignments_toml=(
            f'[slice.{wo}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n'
        ),
    )
    write_text(repo, ".gitignore", "reports/runs/\nreports/events.jsonl\nreports/gate_report.json\nmutants/\n__pycache__/\n")
    write_text(repo, "reports/decisions.md", DECISIONS_BASIC)
    p0 = commit_all(repo, "P0-pre-lock")

    write_text(
        repo,
        "tests/unit/test_demo.py",
        '"""모듈 머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
        "def test_old():\n    assert 1 == 1\n\n"
        "def test_doc_basis():\n"
        '    """FR-001 | basis: boundary: D-01 0원 하한 경계 검증."""\n'
        "    assert 0 == 0\n",
    )
    setup_locked_slice(
        repo, wo, tag, risk="medium",
        test_author_session="sess-lead-p1",
        impl_session="sess-lead-p1",
        tests_review_session="sess-rev-p1",
        tests_head=p0,
    )
    write_text(repo, "src/demo/a.py", "def value() -> int:\n    return 99\n")
    c_impl = commit_all(repo, "P2-impl")

    r_gt = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "GT",
    )
    rep_path = repo / "reports" / "gate_report.json"
    rep_doc = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    s9_in = rep_doc.get("s9_review_input") or {}
    new_tests = s9_in.get("new_tests") or []
    # Also confirm test_author role (S4) stays on args.base unchanged
    r_gt_ta = run_gates_sub(
        repo, "--role", "test_author", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "GT",
    )
    ta_doc = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    ta_gt_detail = next((str(g.get("detail") or "") for g in (ta_doc.get("gates") or []) if g.get("id") == "GT"), "")
    case(
        "C4-polish-gt-auto implementer + --slice + --only GT (--admission-base 생략) -> 잠금 전 부모 자동 해석 · mode=pre_g6 · test_author 는 args.base 유지",
        r_gt.returncode == 0
        and s9_in.get("mode") == "pre_g6"
        and s9_in.get("admission_base") == p0
        and any("test_doc_basis" in str(t.get("test") or "") for t in new_tests)
        and r_gt_ta.returncode == 0
        and "(args.base)" in ta_gt_detail
        and "s9_review_input" not in ta_doc,
        f"gt=({r_gt.returncode},{r_gt.stderr[-150:]!r}) s9_in={s9_in} p0={p0} "
        f"ta=({r_gt_ta.returncode},{ta_gt_detail!r},has_s9={'s9_review_input' in ta_doc})",
    )

    # C4-polish-gt-auto fail-closed: 1-commit locked root (no parent) -> GT fails closed
    r_gt_root = init_v3_repo(
        base, "polish_gt_root_lock",
        gates_toml=SIMPLE_GATES_TOML,
        slices_toml=(
            f'[slice.{wo}]\ntitle = "단일 잠금 커밋"\nfiles = ["src/demo/a.py"]\ntests = ["tests/unit/test_demo.py"]\n'
        ),
        assignments_toml=(
            f'[slice.{wo}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n'
        ),
    )[0]
    write_text(r_gt_root, "config/test_lock.json", '{"version": 1, "hashes": {}}\n')
    git(r_gt_root, "commit", "-q", "--amend", "--no-edit", "--allow-empty")
    git(r_gt_root, "add", "config/test_lock.json")
    git(r_gt_root, "commit", "-q", "--amend", "--no-edit")
    git(r_gt_root, "tag", "-a", tag, "-m", "root-locked")
    root_sha = git(r_gt_root, "rev-parse", "HEAD").stdout.strip()
    r_root_res = run_gates_sub(
        r_gt_root, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "GT",
    )
    root_rep = json.loads((r_gt_root / "reports" / "gate_report.json").read_text(encoding="utf-8"))
    root_gt_detail = next((str(g.get("detail") or "") for g in (root_rep.get("gates") or []) if g.get("id") == "GT"), "")
    case(
        "C4-polish-gt-auto-fail-closed 부모 없는 단일 잠금 커밋에서 GT 기준 해석 실패 시 차단",
        r_root_res.returncode == 1 and "기준 해석 실패" in root_gt_detail and bool(root_sha),
        f"rc={r_root_res.returncode} detail={root_gt_detail!r}",
    )

    # C4-polish-from-status-head: mark.py review --from-status copies clean head_sha, skips dirty/legacy, respects explicit --head
    # Use p0 (different from current HEAD c_impl) for status head_sha so copying is unambiguous vs events.py's default short HEAD.
    def _mk_status(name: str, obj: dict) -> Path:
        p = base / name
        p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        return p

    st_clean = _mk_status("polish_clean.status.json", {"session_id": "sess-st-clean", "head_sha": p0, "head_dirty": False})
    st_dirty = _mk_status("polish_dirty.status.json", {"session_id": "sess-st-dirty", "head_sha": p0, "head_dirty": True})
    st_legacy = _mk_status("polish_legacy.status.json", {"session_id": "sess-st-legacy"})
    st_nonbool = _mk_status("polish_nonbool.status.json", {"session_id": "sess-st-nb", "head_sha": p0, "head_dirty": 0})
    st_badsha = _mk_status("polish_badsha.status.json", {"session_id": "sess-st-bs", "head_sha": "a" * 40, "head_dirty": False})

    r_clean = run_py(
        repo, "harness/mark.py", "review", "claude", "--wo", wo, "--round", "2",
        "--defects", "0", "--role", "adversary", "--scope", "impl", "--from-status", str(st_clean),
    )
    r_dirty = run_py(
        repo, "harness/mark.py", "review", "claude", "--wo", wo, "--round", "3",
        "--defects", "0", "--role", "adversary", "--scope", "impl", "--from-status", str(st_dirty),
    )
    r_legacy = run_py(
        repo, "harness/mark.py", "review", "claude", "--wo", wo, "--round", "4",
        "--defects", "0", "--role", "adversary", "--scope", "impl", "--from-status", str(st_legacy),
    )
    r_nonbool = run_py(
        repo, "harness/mark.py", "review", "claude", "--wo", wo, "--round", "5",
        "--defects", "0", "--role", "adversary", "--scope", "impl", "--from-status", str(st_nonbool),
    )
    r_badsha = run_py(
        repo, "harness/mark.py", "review", "claude", "--wo", wo, "--round", "6",
        "--defects", "0", "--role", "adversary", "--scope", "impl", "--from-status", str(st_badsha),
    )
    r_explicit = run_py(
        repo, "harness/mark.py", "review", "claude", "--wo", wo, "--round", "7",
        "--defects", "0", "--role", "adversary", "--scope", "impl", "--head", c_impl, "--from-status", str(st_clean),
    )
    rv_by_round = {int(e.get("round") or 0): e for e in events(repo, "review_run")}
    short_head = git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
    case(
        "C4-polish-from-status-head --from-status 는 깨끗한 head_sha 만 복사, dirty/누락/비-bool/미존재 SHA 미복사(기본 short HEAD), --head 우선",
        r_clean.returncode == 0 and rv_by_round.get(2, {}).get("head") == p0
        and r_dirty.returncode == 0 and rv_by_round.get(3, {}).get("head") == short_head
        and r_legacy.returncode == 0 and rv_by_round.get(4, {}).get("head") == short_head
        and r_nonbool.returncode == 0 and rv_by_round.get(5, {}).get("head") == short_head
        and r_badsha.returncode == 0 and rv_by_round.get(6, {}).get("head") == short_head
        and r_explicit.returncode == 0 and rv_by_round.get(7, {}).get("head") == c_impl,
        f"rcs={(r_clean.returncode, r_dirty.returncode, r_legacy.returncode, r_nonbool.returncode, r_badsha.returncode, r_explicit.returncode)} "
        f"got={{2: {rv_by_round.get(2, {}).get('head')!r}, 3: {rv_by_round.get(3, {}).get('head')!r}, "
        f"4: {rv_by_round.get(4, {}).get('head')!r}, 5: {rv_by_round.get(5, {}).get('head')!r}, "
        f"6: {rv_by_round.get(6, {}).get('head')!r}, 7: {rv_by_round.get(7, {}).get('head')!r}}} "
        f"short_head={short_head!r} c_impl={c_impl!r} p0={p0!r}",
    )

def r4_regressions(case, base: Path) -> None:
    # C4-r4-f1-4commit: official 4-commit H3 sequence A -> B -> C -> D
    wo = "WO-01"
    tag = "wo01-base"
    repo, _ = init_v3_repo(
        base, "r4_f1_4commit",
        gates_toml=SIMPLE_GATES_TOML,
        slices_toml=(
            f'[slice.{wo}]\n'
            'title = "공식 4커밋 GT 보호"\n'
            'files = ["src/demo/a.py"]\n'
            'tests = ["tests/unit/test_demo.py"]\n'
        ),
        assignments_toml=(
            f'[slice.{wo}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n'
        ),
    )
    write_text(repo, ".gitignore", "reports/runs/\nreports/events.jsonl\nreports/gate_report.json\nmutants/\n__pycache__/\n")
    write_text(repo, "reports/decisions.md", DECISIONS_BASIC)
    commit_a = commit_all(repo, "A-before-tests")

    # B: new test committed separately (before lock commit C)
    write_text(
        repo,
        "tests/unit/test_demo.py",
        '"""모듈 머리말.\n\nguards: FR-001\ntechnique: 01\nchecklist: B-1\n"""\n\n'
        "def test_old():\n    assert 1 == 1\n\n"
        "def test_doc_basis():\n"
        '    """FR-001 | basis: boundary: D-01 0원 하한 경계 검증."""\n'
        "    assert 0 == 0\n",
    )
    commit_b = commit_all(repo, "B-new-test")

    # C: config/test_lock.json committed separately + wo01-base tag
    setup_locked_slice(
        repo, wo, tag, risk="medium",
        test_author_session="sess-lead-r4",
        impl_session="sess-lead-r4",
        tests_review_session="sess-rev-r4",
        tests_head=commit_b,
    )
    commit_c = git(repo, "rev-parse", f"{tag}^{{commit}}").stdout.strip()
    parent_of_c = git(repo, "rev-parse", f"{tag}^1^{{commit}}").stdout.strip()
    assert parent_of_c == commit_b and commit_c != commit_b

    # D: implementation committed
    write_text(repo, "src/demo/a.py", "def value() -> int:\n    return 123\n")
    commit_all(repo, "D-impl")

    rep_path = repo / "reports" / "gate_report.json"

    def _gt_detail(rep: dict) -> str:
        return next((str(g.get("detail") or "") for g in (rep.get("gates") or []) if g.get("id") == "GT"), "")

    # (a) WITHOUT S4 events.jsonl and WITHOUT --admission-base: fail closed (already contains tests at lock_parent B)
    r_a = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "GT",
    )
    rep_a = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    det_a = _gt_detail(rep_a)
    ok_a = (
        r_a.returncode == 1
        and "범위 안 테스트 파일이 이미 모두 있습니다" in det_a
        and "s9_review_input" not in rep_a
    )

    # (b) WITH S4 test_author GT at A in events.jsonl and WITHOUT --admission-base: fail closed with prior-GT mismatch
    r_s4 = run_gates_sub(
        repo, "--role", "test_author", "--base", commit_a,
        "--slice", wo, "--wo", wo, "--only", "GT",
    )
    r_b = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "GT",
    )
    rep_b = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    det_b = _gt_detail(rep_b)
    ok_b = (
        r_s4.returncode == 0
        and r_b.returncode == 1
        and "불일치" in det_b
        and "앞선 GT" in det_b
        and "s9_review_input" not in rep_b
    )

    # (c) WITH explicit --admission-base wo01-base^1 (B): fail closed on BOTH GT and G6
    r_c = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "GT", "--admission-base", f"{tag}^1",
    )
    rep_c = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    det_c = _gt_detail(rep_c)
    r_c_g6 = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "G6", "--admission-base", f"{tag}^1",
    )
    rep_c_g6 = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    det_c_g6 = next((str(g.get("detail") or "") for g in (rep_c_g6.get("gates") or []) if g.get("id") == "G6"), "")
    ok_c = (
        r_c.returncode == 1
        and "범위 안 테스트 파일이 이미 모두 있습니다" in det_c
        and "s9_review_input" not in rep_c
        and r_c_g6.returncode == 1
        and "범위 안 테스트 파일이 이미 모두 있습니다" in det_c_g6
    )

    # (d) WITH explicit --admission-base <A>: GT passes and emits s9_review_input(pre_g6), AND G6 passes
    r_d_gt = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "GT", "--admission-base", commit_a,
    )
    rep_d_gt = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    s9_d = rep_d_gt.get("s9_review_input") or {}
    d_tests = s9_d.get("new_tests") or []
    d_item = next((t for t in d_tests if "test_doc_basis" in str(t.get("test") or "")), {})
    r_d_g6 = run_gates_sub(
        repo, "--role", "implementer", "--base", tag,
        "--slice", wo, "--wo", wo, "--only", "G6", "--admission-base", commit_a,
    )
    ok_d = (
        r_d_gt.returncode == 0
        and s9_d.get("mode") == "pre_g6"
        and s9_d.get("admission_base") == commit_a
        and "FR-001" in (d_item.get("ids") or [])
        and d_item.get("basis") == "boundary"
        and "D-01" in (d_item.get("anchors") or [])
        and r_d_g6.returncode == 0
    )

    # (e) Maintenance slice control: depends = ["WO-0"], wo0-closed at A, 0 new tests in WO-1
    wo_m = "WO-1"
    tag_m = "wo1-base"
    repo_e, _ = init_v3_repo(
        base, "r4_f1_maintenance",
        gates_toml=SIMPLE_GATES_TOML,
        slices_toml=(
            '[slice.WO-0]\ntitle = "선행"\nfiles = ["src/demo/a.py"]\ntests = ["tests/unit/test_demo.py"]\n\n'
            f'[slice.{wo_m}]\ntitle = "유지보수"\ndepends = ["WO-0"]\nfiles = ["src/demo/a.py"]\ntests = ["tests/unit/test_demo.py"]\n'
        ),
        assignments_toml=(
            f'[slice.{wo_m}]\nstatus = "open"\ntest_author = "codex"\nadversary = "claude"\n'
        ),
    )
    write_text(repo_e, ".gitignore", "reports/runs/\nreports/events.jsonl\nreports/gate_report.json\nmutants/\n__pycache__/\n")
    write_text(repo_e, "reports/decisions.md", DECISIONS_BASIC)
    maint_a = commit_all(repo_e, "A-wo0-closed")
    git(repo_e, "tag", "-a", "wo0-closed", "-m", "WO-0 closed")
    setup_locked_slice(
        repo_e, wo_m, tag_m, risk="medium",
        test_author_session="sess-lead-r4e",
        impl_session="sess-lead-r4e",
        tests_review_session="sess-rev-r4e",
        tests_head=maint_a,
    )
    write_text(repo_e, "src/demo/a.py", "def value() -> int:\n    return 456\n")
    commit_all(repo_e, "D-maint-impl")
    # (e1) auto-resolved GT PASS and auto-resolved G6 PASS
    r_e = run_gates_sub(
        repo_e, "--role", "implementer", "--base", tag_m,
        "--slice", wo_m, "--wo", wo_m, "--only", "GT",
    )
    rep_e = json.loads((repo_e / "reports" / "gate_report.json").read_text(encoding="utf-8")) if (repo_e / "reports" / "gate_report.json").is_file() else {}
    det_e = _gt_detail(rep_e)
    r_e_g6 = run_gates_sub(
        repo_e, "--role", "implementer", "--base", tag_m,
        "--slice", wo_m, "--wo", wo_m, "--only", "G6",
    )
    rep_e_g6 = json.loads((repo_e / "reports" / "gate_report.json").read_text(encoding="utf-8")) if (repo_e / "reports" / "gate_report.json").is_file() else {}
    det_e_g6 = next((str(g.get("detail") or "") for g in (rep_e_g6.get("gates") or []) if g.get("id") == "G6"), "")
    # (e2) explicit --admission-base wo0-closed GT PASS and G6 PASS (optb-r5 F1-1 regression)
    r_e_exp_gt = run_gates_sub(
        repo_e, "--role", "implementer", "--base", tag_m,
        "--slice", wo_m, "--wo", wo_m, "--only", "GT", "--admission-base", "wo0-closed",
    )
    rep_e_exp_gt = json.loads((repo_e / "reports" / "gate_report.json").read_text(encoding="utf-8")) if (repo_e / "reports" / "gate_report.json").is_file() else {}
    det_e_exp_gt = _gt_detail(rep_e_exp_gt)
    r_e_exp_g6 = run_gates_sub(
        repo_e, "--role", "implementer", "--base", tag_m,
        "--slice", wo_m, "--wo", wo_m, "--only", "G6", "--admission-base", "wo0-closed",
    )
    rep_e_exp_g6 = json.loads((repo_e / "reports" / "gate_report.json").read_text(encoding="utf-8")) if (repo_e / "reports" / "gate_report.json").is_file() else {}
    det_e_exp_g6 = next((str(g.get("detail") or "") for g in (rep_e_exp_g6.get("gates") or []) if g.get("id") == "G6"), "")
    ok_e = (
        r_e.returncode == 0
        and "dep_closed_tag:wo0-closed" in det_e
        and r_e_g6.returncode == 0
        and "dep_closed_tag:wo0-closed" in det_e_g6
        and r_e_exp_gt.returncode == 0
        and "explicit:wo0-closed" in det_e_exp_gt
        and r_e_exp_g6.returncode == 0
        and "explicit:wo0-closed" in det_e_exp_g6
    )

    case(
        "C4-r4-f1-4commit 공식 4커밋(A→B→C→D): (a)무S4 차단 · (b)S4불일치 차단 · (c)wo01-base^1 GT/G6 차단 · (d)<A> GT/G6 통과 · (e)유지보수 자동/명시(wo0-closed) GT/G6 통과",
        ok_a and ok_b and ok_c and ok_d and ok_e,
        f"a=({r_a.returncode},{det_a[:160]!r},has_s9={'s9_review_input' in rep_a}) "
        f"b=(s4={r_s4.returncode},rc={r_b.returncode},{det_b[:160]!r}) "
        f"c=(gt={r_c.returncode},{det_c[:120]!r},g6={r_c_g6.returncode},{det_c_g6[:120]!r}) "
        f"d=(gt={r_d_gt.returncode},g6={r_d_g6.returncode},s9={s9_d}) "
        f"e=(auto_gt={r_e.returncode}:{det_e[:80]!r},auto_g6={r_e_g6.returncode}:{det_e_g6[:80]!r},"
        f"exp_gt={r_e_exp_gt.returncode}:{det_e_exp_gt[:80]!r},exp_g6={r_e_exp_g6.returncode}:{det_e_exp_g6[:80]!r})",
    )

    # C4-r4-f2-nongit-s9: review_run.py rejects formal S9 on non-Git --cwd upfront (exit 2, no .status.json)
    nongit_dir = base / "r4_f2_nongit_bundle"
    nongit_dir.mkdir(parents=True, exist_ok=True)
    write_text(nongit_dir, "src/demo/a.py", "def value() -> int:\n    return 1\n")
    fake_rev = base / "r4_f2_fake_rev.py"
    fake_rev.write_text(FAKE_REVIEWER_PY, encoding="utf-8", newline="\n")
    prompt_in = base / "r4_f2_prompt.md"
    prompt_in.write_text("검토 요청입니다.\n", encoding="utf-8", newline="\n")
    review_run_py = ROOT / "adapters" / "tools" / "review_run.py"

    def _run_nongit(out_name: str, extra: list[str]) -> tuple[subprocess.CompletedProcess[str], Path]:
        out_p = base / out_name
        rr = subprocess.run(
            [
                PY, "-B", str(review_run_py),
                "--agent", "agy",
                "--model", "fake-model",
                "--bin", str(fake_rev),
                "--cwd", str(nongit_dir),
                "--prompt-file", str(prompt_in),
                "--out", str(out_p),
                "--cap-seconds", "30",
                *extra,
            ],
            cwd=nongit_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_sub_env(),
            timeout=60,
        )
        return rr, Path(str(out_p) + ".status.json")

    r_f2a, st_f2a = _run_nongit("r4_f2_scope_impl.md", ["--scope", "impl"])
    r_f2b, st_f2b = _run_nongit("r4_f2_WO-01-impl.md", [])
    r_f2c, st_f2c = _run_nongit("r4_f2_only_test.md", ["--s9-only-test", "tests/unit/test_demo.py::test_doc_basis"])
    r_f2d, st_f2d = _run_nongit("r4_f2_scope_tests.md", ["--scope", "tests"])
    st_f2d_doc = json.loads(st_f2d.read_text(encoding="utf-8")) if st_f2d.is_file() else {}
    case(
        "C4-r4-f2-nongit-s9 비Git --cwd: --scope impl / -impl.md / --s9-only-test 종료 2(무상태파일), --scope tests 정상 통과",
        r_f2a.returncode == 2 and not st_f2a.exists() and "Git 저장소" in r_f2a.stderr
        and r_f2b.returncode == 2 and not st_f2b.exists() and "Git 저장소" in r_f2b.stderr
        and r_f2c.returncode == 2 and not st_f2c.exists() and "Git 저장소" in r_f2c.stderr
        and r_f2d.returncode == 0 and st_f2d.is_file() and st_f2d_doc.get("scope") == "tests",
        f"a=({r_f2a.returncode},{st_f2a.exists()},{r_f2a.stderr[:120]!r}) "
        f"b=({r_f2b.returncode},{st_f2b.exists()},{r_f2b.stderr[:120]!r}) "
        f"c=({r_f2c.returncode},{st_f2c.exists()},{r_f2c.stderr[:120]!r}) "
        f"d=({r_f2d.returncode},{st_f2d.exists()},{st_f2d_doc.get('scope')!r},{r_f2d.stderr[:120]!r})",
    )


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail))

    tmp = Path(tempfile.mkdtemp(prefix="h312-cases-"))
    try:
        for fn in (
            cond1_lead_low_and_medium,
            cond2_self_review_blocked,
            cond3_early_review_composite_and_mutations,
            cond4_doc_basis_early_review_and_omission,
            cond5_v2_compat_and_v3_delegated,
            polish_regressions,
            r4_regressions,
        ):
            try:
                fn(case, tmp)
            except Exception as exc:
                case(f"{fn.__name__} 예외", False, f"{exc}\n{traceback.format_exc()[-600:]}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = 0
    for name, ok, detail in rows:
        tag = "PASS" if ok else "FAIL"
        print(f"{tag} {name}")
        if not ok:
            failed += 1
            if detail:
                print(f"  {detail}")
    print(f"\n결과: {len(rows) - failed}/{len(rows)} 통과")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
