"""하네스 자기 검사: WO-H248 단일 CLI · 쉬운 말 사전 · 첫 실행 문구 · 1회차 지적 수정 사례.

검증 범위:
- H01: 빈 프로젝트의 cli.py (인자 없음) 및 status --json (schema 1), 파일 무변경(원장 · __pycache__ 포함)
- H02: 진행 중 프로젝트(S8 실패 · S6 H3 대기 · closed 병합)의 status 및 --json, 파일 무변경
- H03: 손상된 events.jsonl · 누락된 gates.toml → "확인하지 못함" (없는 것을 정상으로 치지 않음)
- H04: cli.py check 실패 설명 및 종료 코드 전달(1, 2), run_gates.py GA 빈 프로젝트 안내
- H05: resume.py 빈 초안 프로젝트 사람용 "아직 시작하지 않음" vs --json "done" 및 종료 코드(10, 11) 유지
- H06: 프로젝트 가상환경 실제 재실행 확인(doctor 내 sys.prefix 검증) + 1회 한정 + Python 3.12 미만 거부
- H07: cli.py start 중간 실패 시 어디까지 됐는지·이어서 하기 명령 안내, 재실행 시 생성/커밋 건너뛰기(가짜 어댑터)
- H08: explain.py 사전 완전성(GA~G7 · P/S0~S10 · H1~H11), upgrade 기본 미리보기/--apply 분기, Core 언어 무관 검사
- H09: 선택 도구 미설치/건너뜀 시 환경 "준비됨" + 쓸 수 없는 검사·켜는 방법 안내, 잘못된 점검 형식 → "확인하지 못함"
- H10: check 무인자 내부 문구 제거, JSON 위반 추출·꼬리표 제거·최대 3건, GA 다른 위반 동반 시 정상 오안내 방지
- H11: check --slice <ID> 시 --wo 자동 전달로 step.py / status 판정 인식
- H12: resume=wait 일 때 status 가 done / "모든 기능(0개)이 끝났습니다"로 오표시하지 않음
- H13: step.py 및 --check close 실패 시 "확인하지 못함" 표시(정상/막힘 없음 오표시 방지)
- H14: start 반만 생성된 폴더 건너뛰기 거부 · --dry-run 시 완료 거짓 보고 방지
- H15: slice_id != wo H3 중복 제거 · 사용자 정의 closed_tag 반영 · git 미설치 OSError 처리
- H16: --feedback 빠른 연속 실패 시에도 쉬운 설명 출력

사용: python harness/selftest/check_h248_cli_cases.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness_fixture import copy_harness_tree  # noqa: E402

sys.path.insert(0, str(ROOT / "harness"))
import cli as cli_mod  # noqa: E402
import explain as explain_mod  # noqa: E402

ALLOWED_STAGE_LABELS = {
    "명세 쓰는 중",
    "테스트 검토 중",
    "승인 기다림",
    "만드는 중",
    "고치는 중",
    "마무리",
    "끝남",
}

FAKE_ADAPTER_PY = '''"""테스트용 가짜 어댑터."""
from __future__ import annotations
import sys

GAMING_PATTERNS: list = []


def resolve_command(cmd: list[str]) -> list[str]:
    if cmd and cmd[0] == "python":
        return [sys.executable, *cmd[1:]]
    return list(cmd)


def stale_artifacts() -> list[str]:
    return []


def import_graph(src_root) -> list[dict]:
    return []


def doctor() -> list[tuple[str, bool, str]]:
    return [("가짜 도구", True, "정상")]
'''

FAKE_SETUP_PY = '''"""테스트용 가짜 설치 스크립트: 첫 실행 실패, sentinel 있으면 성공, --dry-run 은 계획만 출력."""
from __future__ import annotations
import json
import os
import sys
from pathlib import Path

log_file = Path(os.environ["H248_SETUP_LOG"])
sentinel = Path(os.environ["H248_SETUP_OK"])
calls: list[dict] = []
if log_file.is_file():
    calls = json.loads(log_file.read_text(encoding="utf-8"))
calls.append({"argv": sys.argv[1:], "cwd": str(Path.cwd().resolve())})
log_file.write_text(json.dumps(calls, ensure_ascii=False), encoding="utf-8", newline="\\n")

if "--dry-run" in sys.argv[1:]:
    print("doctor 실행 :: python harness/doctor.py")
    sys.exit(0)

if not sentinel.is_file():
    print("가짜 설치 실패 (의도된 테스트 실패)", file=sys.stderr)
    sys.exit(7)

print("fake-setup 실행 :: ok")
sys.exit(0)
'''

GATES_TOML = '''[harness]
adapter = "fake"

[[gate]]
id = "GA"
name = "역할 배정 제약"
why = "기능별 역할 배정과 분리 규칙을 확인한다"
cmd = ["python", "harness/check_assignments.py"]
'''

ROLES_TOML = '''[roles.lead]
allow = ["docs/**"]
deny = []

[roles.test_author]
allow = ["tests/**"]
deny = []

[roles.implementer]
allow = ["src/**"]
deny = []

[separation]
pairs = []
'''

AGENTS_TOML = '''[agents.alpha]
family = "fam_a"

[agents.beta]
family = "fam_b"
'''

EMPTY_PRODUCT_MD = '''# 제품 명세 — demo_app

상태: 초안

## 4. 기능 목록 · 슬라이스 순서

| 순서 | 슬라이스 ID | 기능 (한 줄) | 기대는 것 | 상태 |
|:---|:---|:---|:---|:---|
| 1 | | | | 예정 |
'''


def _run(
    cwd: Path,
    *args: str,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = {**os.environ, "PYTHONUTF8": "1"}
    if env:
        run_env.update(env)
    return subprocess.run(
        list(args),
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=run_env,
    )


def _git(cwd: Path, *args: str) -> str:
    p = _run(cwd, "git", *args)
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 실패: {p.stdout}\n{p.stderr}")
    return p.stdout.strip()


def _git_head(cwd: Path) -> str:
    if not (cwd / ".git").exists():
        return ""
    p = _run(cwd, "git", "rev-parse", "--verify", "HEAD")
    return p.stdout.strip() if p.returncode == 0 else ""


def _git_identity(repo: Path) -> None:
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test User")


def _snapshot(root: Path) -> dict[str, tuple[int, bytes]]:
    """작업 트리 전체 파일(숨김 · __pycache__ 포함, .git 제외)의 (크기, 내용) 스냅샷."""
    snap: dict[str, tuple[int, bytes]] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        if p.is_file():
            data = p.read_bytes()
            snap[rel] = (len(data), data)
    return snap


def _make_fake_project(
    base: Path,
    name: str,
    *,
    gates_toml: str = GATES_TOML,
    roles_toml: str = ROLES_TOML,
    slices_toml: str = "# 빈 슬라이스\n",
    assignments_toml: str = "# 빈 배정\n",
    product_md: str = EMPTY_PRODUCT_MD,
    adapter_py: str = FAKE_ADAPTER_PY,
) -> Path:
    proj = base / name
    shutil.copytree(
        ROOT / "harness",
        proj / "harness",
        ignore=shutil.ignore_patterns("__pycache__", "selftest"),
    )
    fake_dir = proj / "adapters" / "fake"
    fake_dir.mkdir(parents=True, exist_ok=True)
    (proj / "adapters" / "__init__.py").write_text("", encoding="utf-8", newline="\n")
    (fake_dir / "__init__.py").write_text("", encoding="utf-8", newline="\n")
    (fake_dir / "adapter.py").write_text(adapter_py, encoding="utf-8", newline="\n")
    (fake_dir / "setup_env.py").write_text(FAKE_SETUP_PY, encoding="utf-8", newline="\n")

    cfg = proj / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "gates.toml").write_text(gates_toml, encoding="utf-8", newline="\n")
    (cfg / "roles.toml").write_text(roles_toml, encoding="utf-8", newline="\n")
    (cfg / "agents.toml").write_text(AGENTS_TOML, encoding="utf-8", newline="\n")
    (cfg / "slices.toml").write_text(slices_toml, encoding="utf-8", newline="\n")
    (cfg / "assignments.toml").write_text(assignments_toml, encoding="utf-8", newline="\n")
    (cfg / "architecture.toml").write_text(
        '[architecture]\npackage = "demo_app"\n',
        encoding="utf-8",
        newline="\n",
    )

    (proj / "docs").mkdir(parents=True, exist_ok=True)
    (proj / "docs" / "PRODUCT.md").write_text(product_md, encoding="utf-8", newline="\n")
    (proj / "reports").mkdir(parents=True, exist_ok=True)

    _git(proj, "init", "-q", "-b", "main")
    _git_identity(proj)
    _git(proj, "add", "-A")
    _git(proj, "commit", "-qm", "init")
    return proj


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), detail.replace("\n", " | ")[:400]))

    base = Path(tempfile.mkdtemp(prefix="h248-cli-"))
    try:
        # ── H01: 빈 프로젝트 status · status --json · 파일 무변경 ──
        empty_proj = _make_fake_project(base, "empty")
        snap_before = _snapshot(empty_proj)
        r_default = _run(empty_proj, PY, "harness/cli.py")
        r_json = _run(empty_proj, PY, "harness/cli.py", "status", "--json")
        snap_after = _snapshot(empty_proj)

        j01: dict = {}
        try:
            j01 = json.loads(r_json.stdout)
        except ValueError:
            pass
        case(
            "H01a 빈 프로젝트 cli.py (인자 없음) 쉬운 말 출력 및 파일 무변경",
            r_default.returncode == 0
            and "내 프로젝트: demo_app" in r_default.stdout
            and "아직 시작한 기능이 없습니다" in r_default.stdout
            and "내가 결정할 것: 없음" in r_default.stdout
            and "환경: 준비됨" in r_default.stdout
            and snap_before == snap_after,
            f"rc={r_default.returncode} changed={snap_before != snap_after} out={r_default.stdout} err={r_default.stderr}",
        )
        case(
            "H01b 빈 프로젝트 status --json (schema=1, state=empty, ready)",
            r_json.returncode == 0
            and j01.get("schema") == 1
            and j01.get("state") == "empty"
            and j01.get("project") == "demo_app"
            and j01.get("features") == []
            and j01.get("decisions_needed") == []
            and j01.get("environment", {}).get("status") == "ready"
            and j01.get("environment", {}).get("required_ready") is True
            and snap_before == snap_after,
            f"rc={r_json.returncode} json={r_json.stdout} err={r_json.stderr}",
        )

        # ── H02: 기능 진행 중 프로젝트 status · --json · 파일 무변경 ──
        slices_active = (
            '[slice.WO-01]\ntitle = "로그인"\nfiles = ["src/demo_app/auth.py"]\n\n'
            '[slice.WO-02]\ntitle = "할 일 추가"\nfiles = ["src/demo_app/todo.py"]\n\n'
            '[slice.WO-03]\ntitle = "기본 설정"\nfiles = ["src/demo_app/cfg.py"]\n'
        )
        assign_active = (
            '[slice.WO-01]\nstatus = "open"\ntest_author = "alpha"\nimplementer = "beta"\n\n'
            '[slice.WO-02]\nstatus = "open"\ntest_author = "alpha"\nimplementer = "beta"\n\n'
            '[slice.WO-03]\nstatus = "closed"\ntest_author = "alpha"\nimplementer = "beta"\n'
        )
        active_proj = _make_fake_project(
            base,
            "active",
            slices_toml=slices_active,
            assignments_toml=assign_active,
        )
        head_sha = _git(active_proj, "rev-parse", "HEAD")
        _git(active_proj, "tag", "-a", "wo03-closed", "-m", "WO-03 done", head_sha)

        run_dir = active_proj / "reports" / "runs"
        run_dir.mkdir(parents=True, exist_ok=True)
        run_doc = {
            "wo": "WO-01",
            "slice": "WO-01",
            "role": "implementer",
            "passed": False,
            "evidence": {
                "schema": 1,
                "target_sha": head_sha,
                "dirty": False,
                "scope": {"slice": "WO-01"},
                "exit_code": 1,
            },
        }
        (run_dir / "r1.json").write_text(json.dumps(run_doc, ensure_ascii=False), encoding="utf-8", newline="\n")

        ev_rows = [
            {
                "ts": "2026-12-01T00:00:00Z",
                "kind": "gate_run",
                "wo": "WO-01",
                "slice": "WO-01",
                "role": "implementer",
                "purpose": "verdict",
                "only": [],
                "passed": False,
                "first_failed": "G2",
                "target_sha": head_sha,
                "run_file": "reports/runs/r1.json",
                "head": head_sha[:7],
                "branch": "main",
            },
            {
                "ts": "2026-12-01T01:00:00Z",
                "kind": "review_run",
                "wo": "WO-02",
                "reviewer": "beta",
                "round": 1,
                "contract_defects": 0,
                "scope": "tests",
                "head": head_sha[:7],
                "branch": "main",
            },
            {
                "ts": "2026-12-01T01:05:00Z",
                "kind": "human_wait_start",
                "wo": "WO-02",
                "stage": "H3",
                "head": head_sha[:7],
                "branch": "main",
            },
        ]
        (active_proj / "reports" / "events.jsonl").write_text(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in ev_rows) + "\n",
            encoding="utf-8",
            newline="\n",
        )

        snap2_before = _snapshot(active_proj)
        r_act_txt = _run(active_proj, PY, "harness/cli.py", "status")
        r_act_json = _run(active_proj, PY, "harness/cli.py", "status", "--json")
        snap2_after = _snapshot(active_proj)

        j02: dict = {}
        try:
            j02 = json.loads(r_act_json.stdout)
        except ValueError:
            pass
        fmap = {f["id"]: f for f in j02.get("features", []) if isinstance(f, dict)}
        labels_ok = all(
            any(f.get("stage_label", "").startswith(lbl + " (") for lbl in ALLOWED_STAGE_LABELS)
            for f in fmap.values()
        )
        wo01 = fmap.get("WO-01", {})
        wo02 = fmap.get("WO-02", {})
        wo03 = fmap.get("WO-03", {})
        case(
            "H02a 진행 중 프로젝트 status --json 단계 · 막힘 · 마지막 검사 · 결정 대기",
            r_act_json.returncode == 0
            and j02.get("schema") == 1
            and j02.get("state") == "waiting"
            and set(fmap) == {"WO-01", "WO-02", "WO-03"}
            and labels_ok
            and wo01.get("stage_code") == "S8"
            and wo01.get("last_check", {}).get("status") == "fail"
            and wo01.get("last_check", {}).get("failed_gate") == "G2"
            and "G2" in (wo01.get("blocked_reason") or "")
            and wo02.get("stage_code") == "S6"
            and wo03.get("stage_code") == "closed"
            and any(d.get("target") == "WO-02" and d.get("code") == "H3" for d in j02.get("decisions_needed", [])),
            f"json={r_act_json.stdout} err={r_act_json.stderr}",
        )
        case(
            "H02b 진행 중 프로젝트 status 사람용 출력 및 파일 무변경",
            r_act_txt.returncode == 0
            and "WO-01 (로그인)" in r_act_txt.stdout
            and "고치는 중 (S8)" in r_act_txt.stdout
            and "승인 기다림 (S6)" in r_act_txt.stdout
            and "끝남 (closed)" in r_act_txt.stdout
            and "H3" in r_act_txt.stdout
            and snap2_before == snap2_after,
            f"changed={snap2_before != snap2_after} out={r_act_txt.stdout}",
        )

        # ── H03: 읽지 못하는 상태는 '확인하지 못함' 으로 표시 ──
        bad_ev_proj = _make_fake_project(base, "bad_events")
        (bad_ev_proj / "reports" / "events.jsonl").write_text("{not-json\n", encoding="utf-8", newline="\n")
        r_bad_ev = _run(bad_ev_proj, PY, "harness/cli.py", "status", "--json")
        r_bad_ev_txt = _run(bad_ev_proj, PY, "harness/cli.py", "status")
        j_bad_ev = json.loads(r_bad_ev.stdout) if r_bad_ev.returncode == 0 else {}
        case(
            "H03a 손상된 events.jsonl → 확인하지 못함(unknown), 정상 오표시 없음",
            r_bad_ev.returncode == 0
            and j_bad_ev.get("state") == "error"
            and j_bad_ev.get("features_status") == "unknown"
            and j_bad_ev.get("decisions_status") == "unknown"
            and "확인하지 못함" in r_bad_ev_txt.stdout,
            f"json={r_bad_ev.stdout} txt={r_bad_ev_txt.stdout}",
        )

        no_gates_proj = _make_fake_project(base, "no_gates")
        (no_gates_proj / "config" / "gates.toml").unlink()
        r_ng = _run(no_gates_proj, PY, "harness/cli.py", "status", "--json")
        r_ng_txt = _run(no_gates_proj, PY, "harness/cli.py", "status")
        j_ng = json.loads(r_ng.stdout) if r_ng.returncode == 0 else {}
        case(
            "H03b gates.toml 누락 → 환경 확인하지 못함(unknown)",
            r_ng.returncode == 0
            and j_ng.get("environment", {}).get("status") == "unknown"
            and "확인하지 못함" in r_ng_txt.stdout,
            f"json={r_ng.stdout} txt={r_ng_txt.stdout}",
        )

        # ── H04: check 실패 설명 · 종료 코드 전달 · GA 빈 프로젝트 문구 ──
        check_proj = _make_fake_project(base, "check_empty")
        r_chk = _run(check_proj, PY, "harness/cli.py", "check")
        chk_out = r_chk.stdout + r_chk.stderr
        rep_path = check_proj / "reports" / "gate_report.json"
        ga_detail = ""
        if rep_path.is_file():
            rep_doc = json.loads(rep_path.read_text(encoding="utf-8"))
            ga_gate = next((g for g in rep_doc.get("gates", []) if g.get("id") == "GA"), {})
            ga_detail = str(ga_gate.get("detail") or "")
        case(
            "H04a 빈 프로젝트 check → 종료 1, GA 정상 안내 + 쉬운 설명 3요소",
            r_chk.returncode == 1
            and "아직 만들기 시작한 기능이 없어서입니다. 정상입니다" in chk_out
            and "아직 만들기 시작한 기능이 없어서입니다. 정상입니다" in ga_detail
            and "[실패한 검사 쉬운 설명]" in chk_out
            and "무엇을 보는 검사:" in chk_out
            and "왜 실패했나:" in chk_out
            and "다음에 할 일:" in chk_out,
            f"rc={r_chk.returncode} out={chk_out}",
        )
        r_chk_bad = _run(check_proj, PY, "harness/cli.py", "check", "--slice", "NO_SUCH", "--base", "HEAD")
        case(
            "H04b 없는 슬라이스 check → 종료 2 원형 전달, 이전 실패 설명 미출력",
            r_chk_bad.returncode == 2 and "[실패한 검사 쉬운 설명]" not in (r_chk_bad.stdout + r_chk_bad.stderr),
            f"rc={r_chk_bad.returncode} out={r_chk_bad.stdout} err={r_chk_bad.stderr}",
        )

        # ── H05: resume.py 빈 초안 프로젝트 문구 · JSON · 종료 코드 보존 ──
        res_proj = _make_fake_project(base, "resume_empty")
        r_res = _run(res_proj, PY, "harness/resume.py")
        r_res_j = _run(res_proj, PY, "harness/resume.py", "--json")
        res_j = json.loads(r_res_j.stdout) if r_res_j.stdout.strip().startswith("{") else {}
        case(
            "H05a 빈 초안 프로젝트 resume.py → 사람용 '아직 시작하지 않음', 종료 11, JSON 'done' 유지",
            r_res.returncode == 11
            and "판정: 아직 시작하지 않음" in r_res.stdout
            and "판정: done" not in r_res.stdout
            and r_res_j.returncode == 11
            and res_j.get("decision") == "done",
            f"rc={r_res.returncode} out={r_res.stdout} jrc={r_res_j.returncode} j={r_res_j.stdout}",
        )
        (res_proj / "reports" / "events.jsonl").write_text(
            json.dumps({"ts": "2026-12-01T00:00:00Z", "kind": "human_wait_start", "wo": "WO-1", "stage": "H1"}) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        r_res_w = _run(res_proj, PY, "harness/resume.py", "--json")
        res_wj = json.loads(r_res_w.stdout) if r_res_w.stdout.strip().startswith("{") else {}
        case(
            "H05b 열린 사람 대기 resume.py → 종료 10, decision=wait 보존",
            r_res_w.returncode == 10 and res_wj.get("decision") == "wait",
            f"rc={r_res_w.returncode} out={r_res_w.stdout}",
        )

        # ── H06: 가상환경 실제 재실행 검증 + 1회 한정 + Python 3.12 미만 안내 ──
        venv_adapter_py = '''"""가상환경 재실행 검증용 가짜 어댑터."""
from __future__ import annotations
import sys
from pathlib import Path

GAMING_PATTERNS: list = []


def resolve_command(cmd: list[str]) -> list[str]:
    if cmd and cmd[0] == "python":
        return [sys.executable, *cmd[1:]]
    return list(cmd)


def stale_artifacts() -> list[str]:
    return []


def import_graph(src_root) -> list[dict]:
    return []


def doctor() -> list[tuple[str, bool, str]]:
    expected = (Path(__file__).resolve().parents[2] / ".venv").resolve()
    actual = Path(sys.prefix).resolve()
    return [("가상환경 실행 확인", actual == expected, f"actual={actual} expected={expected}")]
'''
        venv_proj = _make_fake_project(base, "venv_proj", adapter_py=venv_adapter_py)
        venv_dir = venv_proj / ".venv"
        venv.create(venv_dir, with_pip=False)
        r_venv = _run(venv_proj, PY, "harness/cli.py", "status", "--json")
        venv_j = json.loads(r_venv.stdout) if r_venv.returncode == 0 else {}
        case(
            "H06a 프로젝트 가상환경 있을 때 실제로 .venv 파이썬으로 재실행",
            r_venv.returncode == 0
            and venv_j.get("schema") == 1
            and venv_j.get("environment", {}).get("status") == "ready",
            f"rc={r_venv.returncode} env={venv_j.get('environment')} err={r_venv.stderr}",
        )

        # 실행 파일이 지금 Python 을 가리키는 링크여도(macOS · Linux 기본) 다른 가상환경이면 다르다고 해야 한다
        with mock.patch.object(Path, "resolve", lambda self, strict=False: Path(sys.executable) if self.name.startswith("python") else Path(os.path.abspath(self))):
            linked_same = cli_mod._is_same_venv(venv_dir, venv_dir / "bin" / "python")
        case("H06c 시스템 Python 을 가리키는 가상환경 링크를 같은 환경으로 보지 않음", linked_same is False, str(linked_same))

        calls_mock: list[tuple[list[str], dict[str, str]]] = []

        def fake_runner(cmd: list[str], env: dict[str, str]) -> SimpleNamespace:
            calls_mock.append((cmd, env))
            return SimpleNamespace(returncode=0)

        rc1 = cli_mod._maybe_reexec(venv_proj, ["status"], env={}, runner=fake_runner)
        rc2 = cli_mod._maybe_reexec(venv_proj, ["status"], env={cli_mod.REEXEC_ENV: "1"}, runner=fake_runner)
        case(
            "H06b _maybe_reexec 1회만 호출 · 재실행 표식 있으면 0회",
            rc1 == 0 and rc2 is None and len(calls_mock) == 1 and calls_mock[0][1].get(cli_mod.REEXEC_ENV) == "1",
            f"rc1={rc1} rc2={rc2} calls={len(calls_mock)}",
        )
        case(
            "H06d Python 3.11 버전 체크 실패(비0)",
            cli_mod._check_python_version((3, 11)) != 0 and cli_mod._check_python_version((3, 12)) == 0,
            "",
        )

        # ── H07: start 중간 실패 → 이어서 하기(가짜 어댑터) ──
        up = base / "upstream_repo"
        copy_harness_tree(up)
        fake_up = up / "adapters" / "fake"
        fake_up.mkdir(parents=True, exist_ok=True)
        (fake_up / "__init__.py").write_text("", encoding="utf-8", newline="\n")
        (fake_up / "adapter.py").write_text(FAKE_ADAPTER_PY, encoding="utf-8", newline="\n")
        (fake_up / "setup_env.py").write_text(FAKE_SETUP_PY, encoding="utf-8", newline="\n")
        (up / "config" / "gates.toml").write_text(GATES_TOML, encoding="utf-8", newline="\n")
        (up / "templates" / "config" / "gates.toml").write_text(GATES_TOML, encoding="utf-8", newline="\n")
        _git(up, "init", "-q", "-b", "main")
        _git_identity(up)
        _git(up, "add", "-A")
        _git(up, "commit", "-qm", "upstream fake")

        target_proj = base / "my_started_app"
        setup_log = base / "setup_calls.json"
        setup_ok = base / "setup_ok.flag"
        start_env = {
            "H248_SETUP_LOG": str(setup_log),
            "H248_SETUP_OK": str(setup_ok),
            "GIT_AUTHOR_NAME": "Test User",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test User",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }

        r_st1 = _run(
            up,
            PY,
            "harness/cli.py",
            "start",
            str(target_proj),
            "--package",
            "my_started_app",
            "--no-wsl",
            env=start_env,
        )
        head_1 = _git_head(target_proj)
        calls_1 = json.loads(setup_log.read_text(encoding="utf-8")) if setup_log.is_file() else []
        case(
            "H07a start 설치 단계 실패 시 멈춤 · 진행 요약 · 이어서 명령 · 옵션 전달",
            r_st1.returncode == 7
            and bool(head_1)
            and "완료: 새 프로젝트 생성" in r_st1.stdout
            and "완료: 첫 커밋" in r_st1.stdout
            and "실패: 환경 설치" in r_st1.stdout
            and "이어서 하려면:" in r_st1.stdout
            and len(calls_1) == 1
            and "--no-wsl" in calls_1[0]["argv"],
            f"rc={r_st1.returncode} h1={head_1} calls={calls_1} out={r_st1.stdout} err={r_st1.stderr}",
        )

        setup_ok.write_text("ok\n", encoding="utf-8", newline="\n")
        r_st2 = _run(
            up,
            PY,
            "harness/cli.py",
            "start",
            str(target_proj),
            "--package",
            "my_started_app",
            "--no-wsl",
            env=start_env,
        )
        head_2 = _git_head(target_proj)
        calls_2 = json.loads(setup_log.read_text(encoding="utf-8")) if setup_log.is_file() else []
        case(
            "H07b start 재실행 시 생성 · 첫 커밋 건너뜀, 설치 · 점검 완료",
            r_st2.returncode == 0
            and bool(head_1)
            and head_2 == head_1
            and "건너뜁니다" in r_st2.stdout
            and "준비됨" in r_st2.stdout
            and "준비가 끝났습니다" in r_st2.stdout
            and len(calls_2) == 2,
            f"rc={r_st2.returncode} h1={head_1} h2={head_2} calls={calls_2} out={r_st2.stdout} err={r_st2.stderr}",
        )

        # 이름 · 이메일이 없으면 폴더를 만들기 전에 멈춘다. 호스트 이름으로 지어낸 작성자는 인정하지 않는다
        empty_cfg = base / "empty_gitconfig"
        empty_cfg.write_text("", encoding="utf-8")
        no_author = {k2: v for k2, v in {**os.environ, **start_env}.items() if not k2.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))}
        no_author.update(GIT_CONFIG_GLOBAL=str(empty_cfg), GIT_CONFIG_NOSYSTEM="1")
        no_author_proj = base / "no_author_app"
        # 하네스 저장소에만 있는 이름은 새 프로젝트로 따라가지 않으므로 있어도 멈춰야 한다
        r_na = subprocess.run([PY, "harness/cli.py", "start", str(no_author_proj), "--package", "app", "--no-wsl"], cwd=up,
                              env=no_author, capture_output=True, text=True, encoding="utf-8", errors="replace")
        case("H07c git 이름 · 이메일 없음 → 만들기 전에 멈추고 설정 방법 안내",
             r_na.returncode == 1 and "git config --global user.name" in r_na.stderr and not no_author_proj.exists(),
             f"rc={r_na.returncode} exists={no_author_proj.exists()} err={r_na.stderr[-300:]}")

        # ── H08: explain 사전 완전성 · upgrade 미리보기/--apply · Core 언어 무관 ──
        expected_gates = {"GA", "G0", "GS", "GT", "GC", "G1", "G2", "G3", "G4", "G5", "G6", "G7"}
        expected_stages = {"P", *(f"S{i}" for i in range(11))}
        expected_humans = {f"H{i}" for i in range(1, 12)}
        all_labels_valid = all(v.get("label") in ALLOWED_STAGE_LABELS for v in explain_mod.STAGES.values())
        case(
            "H08a explain.py 사전 완전성(GA~G7, P/S0~S10, H1~H11) 및 7개 단계 이름",
            expected_gates <= set(explain_mod.GATES)
            and expected_stages <= set(explain_mod.STAGES)
            and expected_humans <= set(explain_mod.HUMAN_DECISIONS)
            and all_labels_valid,
            f"gates={len(explain_mod.GATES)} stages={len(explain_mod.STAGES)} humans={len(explain_mod.HUMAN_DECISIONS)}",
        )
        prev_args, prev_apply = cli_mod._build_upgrade_args([])
        app_args, app_apply = cli_mod._build_upgrade_args(["--apply", "--ref", "main"])
        case(
            "H08b upgrade 기본은 미리보기(--dry-run), --apply 일 때만 적용 인자 생성",
            prev_apply is False
            and "--dry-run" in prev_args
            and app_apply is True
            and "--apply" not in app_args
            and "--dry-run" not in app_args,
            f"prev={prev_args}/{prev_apply} app={app_args}/{app_apply}",
        )
        forbidden = [
            "pytest", "mutmut", "mypy", "xenon", "bandit", "hypothesis", "coverage.py",
            "num_branches", "pyproject", ".venv", "wsl",
        ]
        bad_words: list[str] = []
        for rel in ("harness/cli.py", "harness/explain.py", "harness/resume.py", "harness/run_gates.py"):
            txt = (ROOT / rel).read_text(encoding="utf-8")
            for ln, line in enumerate(txt.splitlines(), 1):
                for w in forbidden:
                    if re.search(re.escape(w), line, re.IGNORECASE):
                        bad_words.append(f"{rel}:{ln}:{w}")
        case(
            "H08c Core 언어 무관 금지어 없음 (cli/explain/resume/run_gates)",
            not bad_words,
            ", ".join(bad_words[:5]),
        )

        # ── H09 (리드 #1): 선택 도구 미설치 시 준비됨 + 안내 · 형식 불명 시 확인하지 못함 ──
        opt_adapter_py = '''"""선택 도구 미설치 가짜 어댑터."""
from __future__ import annotations
import sys

GAMING_PATTERNS: list = []


def resolve_command(cmd: list[str]) -> list[str]:
    if cmd and cmd[0] == "python":
        return [sys.executable, *cmd[1:]]
    return list(cmd)


def stale_artifacts() -> list[str]:
    return []


def import_graph(src_root) -> list[dict]:
    return []


def doctor() -> list[tuple[str, bool, str]]:
    return [
        ("필수 도구", True, "정상"),
        ("WSL 변이 도구 (.venv-wsl/bin/mutmut)", False, "python adapters/fake/setup_env.py 실행"),
    ]
'''
        opt_proj = _make_fake_project(base, "opt_tool", adapter_py=opt_adapter_py)
        r_opt_j = _run(opt_proj, PY, "harness/cli.py", "status", "--json")
        r_opt_t = _run(opt_proj, PY, "harness/cli.py", "status")
        j_opt = json.loads(r_opt_j.stdout) if r_opt_j.returncode == 0 else {}
        env_opt = j_opt.get("environment", {})
        case(
            "H09a 선택(변이) 도구 미설치 → 환경 준비됨 + optional_issues 분리 + 안내 한 줄",
            r_opt_j.returncode == 0
            and env_opt.get("status") == "ready"
            and env_opt.get("required_ready") is True
            and env_opt.get("required_issues") == []
            and len(env_opt.get("optional_issues", [])) == 1
            and "환경: 준비됨" in r_opt_t.stdout
            and "선택 도구 없음" in r_opt_t.stdout
            and "setup_env.py" in r_opt_t.stdout,
            f"env={env_opt} out={r_opt_t.stdout}",
        )

        bad_doc_adapter_py = '''"""형식 불명 doctor() 가짜 어댑터."""
from __future__ import annotations
GAMING_PATTERNS: list = []
def resolve_command(cmd: list[str]) -> list[str]:
    return list(cmd)
def stale_artifacts() -> list[str]:
    return []
def import_graph(src_root) -> list[dict]:
    return []
def doctor():
    return [("broken-shape",)]
'''
        bad_doc_proj = _make_fake_project(base, "bad_doctor", adapter_py=bad_doc_adapter_py)
        r_bd_j = _run(bad_doc_proj, PY, "harness/cli.py", "status", "--json")
        j_bd = json.loads(r_bd_j.stdout) if r_bd_j.returncode == 0 else {}
        case(
            "H09b 판별 불가 doctor() 응답 형식 → 확인하지 못함(unknown)",
            r_bd_j.returncode == 0 and j_bd.get("environment", {}).get("status") == "unknown",
            f"json={r_bd_j.stdout}",
        )

        # ── H10 (리드 #2, #4 + F5): 내부 문구 제거 · JSON 위반 파싱 · GA 다른 위반 동반 ──
        gates_with_gt = GATES_TOML + '''
[[gate]]
id = "GT"
name = "요구 추적성"
why = "명세와 테스트를 연결한다"
kind = "traceability"
'''
        gt_empty_proj = _make_fake_project(base, "check_clean_msg", gates_toml=gates_with_gt)
        r_clean = _run(gt_empty_proj, PY, "harness/cli.py", "check")
        why_lines = [ln for ln in r_clean.stdout.splitlines() if "왜 실패했나:" in ln]
        why_line = why_lines[0] if why_lines else ""
        case(
            "H10a check 무인자 내부 문구 제거 + 왜 실패했나 JSON 조각·꼬리표 없음",
            r_clean.returncode == 1
            and "알림: --role 미지정" not in r_clean.stderr
            and "GT 를 슬라이스 범위 없이" not in r_clean.stderr
            and bool(why_line)
            and "{" not in why_line
            and '"gate"' not in why_line
            and "[설정]" not in why_line
            and "에 슬라이스 배정이 없다" in why_line,
            f"rc={r_clean.returncode} why={why_line} err={r_clean.stderr}",
        )
        multi_json = json.dumps(
            {
                "gate": "GA",
                "violations": ["[설정] v1", "[등록] v2", "[분리] v3", "[세션] v4"],
                "passed": False,
            },
            ensure_ascii=False,
        )
        short_multi = cli_mod._short_failure_reason(f"$ python harness/check_assignments.py → exit 1\n{multi_json}")
        case(
            "H10b JSON 위반 목록 꼬리표 제거 + 최대 3건 표시",
            short_multi == "v1; v2; v3 외 1건",
            f"got={short_multi!r}",
        )

        broken_roles_toml = ROLES_TOML.replace("pairs = []", 'pairs = "bad"')
        f5_proj = _make_fake_project(base, "ga_other_viol", roles_toml=broken_roles_toml)
        r_f5 = _run(f5_proj, PY, "harness/cli.py", "check")
        f5_out = r_f5.stdout + r_f5.stderr
        r_f5_rg = _run(f5_proj, PY, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD")
        f5_rg_out = r_f5_rg.stdout + r_f5_rg.stderr
        case(
            "H10c 빈 배정 외 GA 위반 동반 시 정상 안내 금지 (run_gates · cli.py)",
            r_f5.returncode == 1
            and "정상입니다" not in f5_out
            and "정상 상태입니다" not in f5_out
            and "정상입니다" not in f5_rg_out
            and "pairs" in f5_out,
            f"cli={f5_out} rg={f5_rg_out}",
        )

        # ── H11 (F1): check --slice <ID> 시 --wo 자동 전달 → step.py · status 판정 인식 ──
        s1_slices = '[slice.S1]\ntitle = "첫 기능"\nwo = "WO-01"\nfiles = ["src/demo_app/a.py"]\n'
        s1_assign = '[slice.S1]\nstatus = "open"\ntest_author = "alpha"\nimplementer = "beta"\n'
        f1_proj = _make_fake_project(base, "f1_wo", slices_toml=s1_slices, assignments_toml=s1_assign)
        f1_head = _git(f1_proj, "rev-parse", "HEAD")
        _git(f1_proj, "tag", "-a", "wo01-base", "-m", "base", f1_head)
        (f1_proj / "reports" / "events.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {"ts": "2026-12-01T00:00:00Z", "kind": "review_run", "wo": "WO-01", "reviewer": "beta", "round": 1, "contract_defects": 0, "scope": "tests"},
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {"ts": "2026-12-01T00:01:00Z", "kind": "test_lock", "wo": "WO-01", "files": 1},
                        ensure_ascii=False,
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        r_f1_chk = _run(f1_proj, PY, "harness/cli.py", "check", "--slice", "S1")
        r_f1_step = _run(f1_proj, PY, "harness/step.py", "--slice", "S1", "--json")
        r_f1_stat = _run(f1_proj, PY, "harness/cli.py", "status", "--json")
        f1_step_j = json.loads(r_f1_step.stdout) if r_f1_step.returncode == 0 else {}
        f1_stat_j = json.loads(r_f1_stat.stdout) if r_f1_stat.returncode == 0 else {}
        f1_feat = (f1_stat_j.get("features") or [{}])[0]
        case(
            "H11 check --slice S1 시 --wo WO-01 자동 전달로 step.py · status 판정 인식(S10)",
            r_f1_chk.returncode == 0
            and f1_step_j.get("stage") == "S10"
            and f1_feat.get("stage_code") == "S10"
            and f1_feat.get("last_check", {}).get("status") == "pass",
            f"chk={r_f1_chk.returncode} step={f1_step_j} stat={f1_feat} out={r_f1_chk.stdout} err={r_f1_chk.stderr}",
        )

        # ── H12 (F2): resume=wait 시 done / "모든 기능(0개)이 끝났습니다" 오표시 금지 ──
        wait_product = '''# 제품 명세 — demo_app

상태: 승인됨 (2026-12-01, 사람)

## 4. 기능 목록 · 슬라이스 순서

| 순서 | 슬라이스 ID | 기능 (한 줄) | 기대는 것 | 상태 |
|:---|:---|:---|:---|:---|
| 1 | WO-01 | 첫 기능 | → [결정 대기] | 예정 |
'''
        f2_proj = _make_fake_project(base, "f2_wait", product_md=wait_product)
        r_f2_j = _run(f2_proj, PY, "harness/cli.py", "status", "--json")
        r_f2_t = _run(f2_proj, PY, "harness/cli.py", "status")
        j_f2 = json.loads(r_f2_j.stdout) if r_f2_j.returncode == 0 else {}
        case(
            "H12 승인된 계획의 대기 행(resume=wait) → state=waiting, 0개 완료 문구 없음",
            r_f2_j.returncode == 0
            and j_f2.get("resume", {}).get("decision") == "wait"
            and j_f2.get("state") == "waiting"
            and "모든 기능(0개)이 끝났습니다" not in r_f2_t.stdout,
            f"json={r_f2_j.stdout} txt={r_f2_t.stdout}",
        )

        # ── H13 (F3): step.py · --check close 실패 → 확인하지 못함(unknown) ──
        f3_step_fail = _make_fake_project(
            base,
            "f3_step_fail",
            slices_toml='[slice.WO-01]\ntitle = "a"\nfiles = ["src/a.py"]\n',
            assignments_toml='[slice.WO-01]\nstatus = "open"\ntest_author = "alpha"\nimplementer = "beta"\n',
        )
        (f3_step_fail / "harness" / "step.py").write_text(
            'import sys\nprint("boom", file=sys.stderr)\nsys.exit(2)\n',
            encoding="utf-8",
            newline="\n",
        )
        r_f3a_j = _run(f3_step_fail, PY, "harness/cli.py", "status", "--json")
        r_f3a_t = _run(f3_step_fail, PY, "harness/cli.py", "status")
        j_f3a = json.loads(r_f3a_j.stdout) if r_f3a_j.returncode == 0 else {}
        case(
            "H13a step.py 실패 → features_status=unknown, state=error, 진행 중 오표시 없음",
            r_f3a_j.returncode == 0
            and j_f3a.get("features_status") == "unknown"
            and j_f3a.get("state") == "error"
            and "확인하지 못함" in r_f3a_t.stdout
            and "진행 중 1개" not in r_f3a_t.stdout,
            f"json={r_f3a_j.stdout} txt={r_f3a_t.stdout}",
        )

        f3_chk_fail = _make_fake_project(
            base,
            "f3_chk_fail",
            slices_toml='[slice.WO-01]\ntitle = "a"\nfiles = ["src/a.py"]\n',
            assignments_toml='[slice.WO-01]\nstatus = "open"\ntest_author = "alpha"\nimplementer = "beta"\n',
        )
        (f3_chk_fail / "harness" / "step.py").write_text(
            'import json, sys\n'
            'if "--check" in sys.argv:\n'
            '    print("check boom", file=sys.stderr)\n'
            '    sys.exit(2)\n'
            'print(json.dumps({"slice": "WO-01", "stage": "S10", "next": "close", "blockers": [], "evidence": {}}))\n',
            encoding="utf-8",
            newline="\n",
        )
        r_f3b_j = _run(f3_chk_fail, PY, "harness/cli.py", "status", "--json")
        r_f3b_t = _run(f3_chk_fail, PY, "harness/cli.py", "status")
        j_f3b = json.loads(r_f3b_j.stdout) if r_f3b_j.returncode == 0 else {}
        f3b_feat = (j_f3b.get("features") or [{}])[0]
        case(
            "H13b --check close 실패 → 확인하지 못함(unknown), 막힘 없음/결정 없음 오표시 없음",
            r_f3b_j.returncode == 0
            and j_f3b.get("features_status") == "unknown"
            and j_f3b.get("decisions_status") == "unknown"
            and j_f3b.get("state") == "error"
            and str(f3b_feat.get("blocked_reason") or "").startswith("확인하지 못함")
            and "막힘: 없음" not in r_f3b_t.stdout
            and "내가 결정할 것: 없음" not in r_f3b_t.stdout,
            f"json={r_f3b_j.stdout} txt={r_f3b_t.stdout}",
        )

        # ── H14 (F4): start 반만 생성된 폴더 건너뛰기 거부 + --dry-run 완료 거짓 보고 방지 ──
        partial_dir = base / "partial_app"
        (partial_dir / "harness").mkdir(parents=True, exist_ok=True)
        (partial_dir / "config").mkdir(parents=True, exist_ok=True)
        (partial_dir / "config" / "gates.toml").write_text(GATES_TOML, encoding="utf-8", newline="\n")
        r_part = _run(up, PY, "harness/cli.py", "start", str(partial_dir), "--package", "partial_app", env=start_env)
        part_out = r_part.stdout + r_part.stderr
        case(
            "H14a 반만 생성된 폴더 start → 건너뛰지 않고 오류로 멈춤",
            r_part.returncode != 0
            and "이미 만들어져 있어 건너뜁니다" not in part_out
            and "일부만 만들어진 상태" in part_out,
            f"rc={r_part.returncode} out={part_out}",
        )

        dry_dir = base / "dry_app"
        r_dry = _run(up, PY, "harness/cli.py", "start", str(dry_dir), "--package", "dry_app", "--dry-run", env=start_env)
        case(
            "H14b start --dry-run → 점검 완료 · 준비 완료 거짓 보고 없음",
            r_dry.returncode == 0
            and "준비가 끝났습니다" not in r_dry.stdout
            and "설치 단계에서 확인되었습니다" not in r_dry.stdout
            and "미리보기만 했습니다" in r_dry.stdout,
            f"rc={r_dry.returncode} out={r_dry.stdout} err={r_dry.stderr}",
        )

        # ── H15 (F6): slice_id != wo 중복 제거 · 사용자 closed_tag · git OSError 처리 ──
        f6_gates = GATES_TOML.replace(
            'adapter = "fake"\n',
            'adapter = "fake"\nclosed_tag = "{wo}-done"\n',
        )
        f6_slices = (
            '[slice.S1]\ntitle = "분리"\nwo = "WO-01"\nfiles = ["src/a.py"]\n\n'
            '[slice.S9]\ntitle = "끝"\nwo = "WO-09"\nfiles = ["src/b.py"]\n'
        )
        f6_assign = (
            '[slice.S1]\nstatus = "open"\ntest_author = "alpha"\nimplementer = "beta"\n\n'
            '[slice.S9]\nstatus = "closed"\ntest_author = "alpha"\nimplementer = "beta"\n'
        )
        f6_proj = _make_fake_project(
            base,
            "f6_cases",
            gates_toml=f6_gates,
            slices_toml=f6_slices,
            assignments_toml=f6_assign,
        )
        f6_head = _git(f6_proj, "rev-parse", "HEAD")
        _git(f6_proj, "tag", "-a", "WO-09-done", "-m", "done", f6_head)
        (f6_proj / "reports" / "events.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {"ts": "2026-12-01T00:00:00Z", "kind": "review_run", "wo": "WO-01", "reviewer": "beta", "round": 1, "contract_defects": 0, "scope": "tests"},
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {"ts": "2026-12-01T00:01:00Z", "kind": "human_wait_start", "wo": "WO-01", "stage": "H3"},
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {"ts": "2026-12-01T00:02:00Z", "kind": "human_wait_start", "wo": "WO-09", "stage": "H3"},
                        ensure_ascii=False,
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        r_f6 = _run(f6_proj, PY, "harness/cli.py", "status", "--json")
        j_f6 = json.loads(r_f6.stdout) if r_f6.returncode == 0 else {}
        f6_decs = j_f6.get("decisions_needed", [])
        case(
            "H15a slice_id!=wo 중복 제거 및 사용자 정의 closed_tag 병합 대기 제거",
            r_f6.returncode == 0
            and len([d for d in f6_decs if d.get("code") == "H3"]) == 1
            and not any(d.get("target") == "WO-09" for d in f6_decs),
            f"decisions={f6_decs}",
        )

        orig_git = cli_mod._git
        try:
            def boom_git(*_a, **_kw):
                raise FileNotFoundError("no git")

            cli_mod._git = boom_git
            res_dec, res_err, res_rows = cli_mod._resolve_resume(base)
        finally:
            cli_mod._git = orig_git
        case(
            "H15b _resolve_resume git 미설치(OSError) 시 크래시 없이 오류 반환",
            res_dec is None and res_rows == 0 and isinstance(res_err, str) and "git 실행 불가" in res_err,
            f"dec={res_dec} err={res_err}",
        )

        # ── H16 (F7): --feedback 빠른 연속 실패 시에도 쉬운 설명 출력 ──
        fb_gates = GATES_TOML.replace(
            'adapter = "fake"\n',
            'adapter = "fake"\nfeedback_gates = ["GA"]\n',
        )
        fb_proj = _make_fake_project(base, "f7_feedback", gates_toml=fb_gates)
        r_fb1 = _run(fb_proj, PY, "harness/cli.py", "check", "--feedback")
        r_fb2 = _run(fb_proj, PY, "harness/cli.py", "check", "--feedback")
        case(
            "H16 --feedback 빠른 연속 실패 시 두 번 모두 쉬운 설명 출력",
            r_fb1.returncode == 1
            and r_fb2.returncode == 1
            and "[실패한 검사 쉬운 설명]" in r_fb1.stdout
            and "[실패한 검사 쉬운 설명]" in r_fb2.stdout,
            f"rc1={r_fb1.returncode} rc2={r_fb2.returncode} out2={r_fb2.stdout}",
        )
    finally:
        shutil.rmtree(base, ignore_errors=True)

    ok = all(good for _, good, _ in rows)
    for name, good, detail in rows:
        print(f"{'OK ' if good else 'BAD'} {name}{(' — ' + detail) if detail and not good else ''}")
    print("결과: 모든 사례가 기대와 일치" if ok else "결과: 기대와 다른 사례가 있다")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
