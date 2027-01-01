"""하네스 자기 검사: 환경 준비 스크립트 · 첫 커밋 옵션 (WO-H39 / WO-H229).

계약
준비 스크립트 adapters/python/setup_env.py (Python 어댑터 전용, Core 밖). 프로젝트 루트(작업 폴더)에서 실행한다.
  사용: python adapters/python/setup_env.py [--dry-run] [--no-wsl] [--speckit <연동 이름>]
  단계(이 순서), 키 · 하는 일:
    venv          .venv 를 Python 3.12+ 로 만든다 (현재 파이썬이 3.12+ 면 sys.executable, 미만이면 Windows: py -3.12, POSIX: python3.12).
                  .venv 의 파이썬(Windows .venv/Scripts/python.exe, 그 밖 .venv/bin/python)과 .venv/pyvenv.cfg 가 있으면 건너뜀.
    pip           <.venv 파이썬> -m pip install -e ".[test]" — 출력을 숨기지 않는다(-q 없음). 항상 실행.
    wsl-venv      (Windows 전용, --no-wsl 이면 건너뜀) WSL 변이 도구 환경 .venv-wsl (--copies, 3.12+ 자동 탐색).
                  macOS/Linux 는 건너뜀(Windows 전용).
    wsl-pip       (Windows 전용, --no-wsl 또는 wsl-venv 건너뜀이면 건너뜀)
                  .venv-wsl/bin/python -m pip install --upgrade pip 와 -e ".[test]" (-q 없음).
    speckit-init  --speckit <연동> 일 때만: specify init --here --force --non-interactive --integration <연동> --ignore-agent-tools
    speckit-preset --speckit 일 때만: specify preset add --dev templates/sdd/preset --priority 1
    doctor        <.venv 파이썬> harness/doctor.py
  출력: 단계마다 한 줄 “<키> <실행|건너뜀|재생성> :: <명령>”. --dry-run 은 계획만 출력하고 파일 · 폴더를 만들지 않는다(종료 0).
  실제 실행은 shell=False 로 순서대로, 첫 실패에서 멈추고 종료 1. --speckit 값은 [a-z0-9-]+ 만(아니면 종료 2).
첫 커밋: harness/new_project.py --commit 이면 생성(역할 프리셋 적용 포함) 끝에 모든 파일을 첫 커밋(작업 트리 깨끗).
  --commit 이 없으면 기존처럼 커밋하지 않는다.

사용: python tests/selftest/check_setup_env_cases.py
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
TOOL = ROOT / "adapters" / "python" / "setup_env.py"
LINE = re.compile(r"^(venv|pip|wsl-venv|wsl-pip|speckit-init|speckit-preset|doctor) (실행|건너뜀|재생성) :: (.*)$")
sys.path.insert(0, str(Path(__file__).resolve().parent))


def load_setup_env():
    spec = importlib.util.spec_from_file_location("wo_h229_setup_env", TOOL)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def plan(proj: Path, *args: str) -> tuple[int, list[tuple[str, str, str]], str]:
    r = subprocess.run([PY, str(TOOL), "--dry-run", *args], cwd=proj, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    steps = [m.groups() for m in (LINE.match(l.strip()) for l in r.stdout.splitlines()) if m]
    return r.returncode, steps, r.stdout + r.stderr


def project(base: Path, name: str) -> Path:
    p = base / name
    p.mkdir()
    (p / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "0"\n', encoding="utf-8")
    return p


def touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), detail.replace("\n", " | ")[:240]))

    base = Path(tempfile.mkdtemp(prefix="setup-env-"))
    has = TOOL.exists()
    win = os.name == "nt"
    se = load_setup_env() if has else None
    try:
        p = project(base, "e01")
        code, steps, out = plan(p) if has else (None, [], "도구 없음")
        keys = [k for k, _, _ in steps]
        st = {k: s for k, s, _ in steps}
        cmd = {k: c for k, _, c in steps}
        if win:
            e01_ok = all(s == "실행" for _, s, _ in steps)
        else:
            e01_ok = (
                st.get("venv") == "실행"
                and st.get("pip") == "실행"
                and st.get("wsl-venv") == "건너뜀"
                and st.get("wsl-pip") == "건너뜀"
                and st.get("doctor") == "실행"
            )
        case("E01 새 프로젝트 계획: OS 에 맞게 단계 결정 (POSIX 는 wsl 건너뜀), 종료 0, 아무것도 안 만듦",
             has and code == 0 and keys == ["venv", "pip", "wsl-venv", "wsl-pip", "doctor"]
             and e01_ok and sorted(x.name for x in p.iterdir()) == ["pyproject.toml"], out)

        win_steps = se.build_plan(p, None, is_win=True, py_version=(3, 11), py_exe="python3.11") if se else []
        win_cmd = {k: c for k, _, c in win_steps}
        case("E02 pip · wsl-pip: 편집 설치 .[test], 출력 숨김(-q) 없음",
             has and "-m pip install -e" in win_cmd.get("pip", "") and ".[test]" in win_cmd.get("pip", "")
             and ".[test]" in win_cmd.get("wsl-pip", "") and "--upgrade pip" in win_cmd.get("wsl-pip", "")
             and " -q" not in win_cmd.get("pip", "") + win_cmd.get("wsl-pip", ""), str(win_cmd))

        drive = str(p.resolve())[0].lower()
        case("E03 Python 3.12+ 폴백 · WSL --copies · 경로 변환(/mnt/<드라이브>/...)",
             has and "3.12" in win_cmd.get("venv", "")
             and "--copies .venv-wsl" in win_cmd.get("wsl-venv", "")
             and f"/mnt/{drive}/" in win_cmd.get("wsl-venv", "")
             and win_cmd.get("wsl-venv", "").startswith("wsl "), str(win_cmd))

        # Python 3.13+ 실행 시 sys.executable 그대로 사용 + POSIX 는 WSL 건너뜀
        p313_win = dict((k, c) for k, _, c in se.build_plan(p, None, is_win=True, py_version=(3, 13), py_exe="/opt/py313/bin/python")) if se else {}
        p313_pos = se.build_plan(p, None, is_win=False, py_version=(3, 13), py_exe="/opt/py313/bin/python") if se else []
        pos_st = {k: s for k, s, _ in p313_pos}
        case("E03a WO-H229 Python 3.13+ 는 sys.executable 사용, POSIX 는 wsl-venv/wsl-pip 건너뜀",
             has and "/opt/py313/bin/python -m venv .venv" == p313_win.get("venv")
             and pos_st.get("wsl-venv") == "건너뜀" and pos_st.get("wsl-pip") == "건너뜀",
             f"win={p313_win.get('venv')!r} pos={pos_st}")

        # 공백 및 작은따옴표 경로 인용 확인 (Windows wrap_wsl)
        p_sp = project(base, "e03 space's")
        sp_items = se.build_plan_items(p_sp, None, is_win=True) if se else []
        sp_wsl = next((it for it in sp_items if it[0] == "wsl-venv"), None)
        mnt_sp = se._to_wsl_mnt(p_sp) if se else ""
        sq_sp = se._shell_sq(mnt_sp) if se else ""
        case("E03b 공백 · 작은따옴표 경로: WSL cd 경로를 _shell_sq 로 감싸고 argv 리스트 사용",
             has and sp_wsl is not None
             and f"cd {sq_sp}" in sp_wsl[2]
             and sp_wsl[3][:3] == ["wsl", "-e", "bash"]
             and f"cd {sq_sp}" in sp_wsl[3][4]
             and sp_wsl[4] is True, str(sp_wsl))

        # --no-wsl (Windows): plan + actual doctor/adapter.doctor behavior (Codex r1 F01)
        nw_steps = se.build_plan(p, None, is_win=True, no_wsl=True) if se else []
        nw_st = {k: s for k, s, _ in nw_steps}
        nw_cmd = {k: c for k, _, c in nw_steps}
        # Verify setup_env.main() passes HARNESS_DOCTOR_SKIP_WSL=1 only to doctor step when --no-wsl on Windows,
        # and adapter.doctor() skips only .venv-wsl/bin/mutmut when HARNESS_DOCTOR_SKIP_WSL=1 (normal doctor stays BAD).
        from types import SimpleNamespace
        from unittest.mock import patch
        sys.path[:0] = [str(ROOT)]
        from adapters.python import adapter as py_ad  # noqa: PLC0415
        fake_nt = SimpleNamespace(name="nt", environ={"HARNESS_DOCTOR_SKIP_WSL": "1"})
        fake_nt_norm = SimpleNamespace(name="nt", environ={})
        with patch.object(py_ad, "ROOT", p), patch.object(py_ad, "os", fake_nt):
            doc_skip_rows = py_ad.doctor()
        with patch.object(py_ad, "ROOT", p), patch.object(py_ad, "os", fake_nt_norm):
            doc_norm_rows = py_ad.doctor()
        mm_skip = next((r for r in doc_skip_rows if r[0].startswith("WSL 변이 도구")), None)
        mm_norm = next((r for r in doc_norm_rows if r[0].startswith("WSL 변이 도구")), None)
        other_skip = [r for r in doc_skip_rows if not r[0].startswith("WSL 변이 도구")]
        other_norm = [r for r in doc_norm_rows if not r[0].startswith("WSL 변이 도구")]
        seen_envs: list[tuple[str, dict | None]] = []

        def _fake_run(argv, cwd, *, is_wsl=False, extra_env=None):
            seen_envs.append((argv[-1] if argv else "", extra_env))
            return 0

        if se:
            with patch.object(se, "os", fake_nt_norm), \
                    patch.object(se.Path, "cwd", return_value=p), \
                    patch.object(se, "run_command", side_effect=_fake_run), \
                    patch.object(sys, "argv", ["setup_env.py", "--no-wsl"]):
                nw_main_rc = se.main()
        else:
            nw_main_rc = 1
        doc_env_seen = next((e for a, e in seen_envs if a == "harness/doctor.py"), None)
        case("E03c WO-H229 --no-wsl: 계획 건너뜀 · doctor 에 HARNESS_DOCTOR_SKIP_WSL=1 전달 · doctor 결과 일관",
             has and nw_st.get("wsl-venv") == "건너뜀" and nw_st.get("wsl-pip") == "건너뜀"
             and nw_st.get("pip") == "실행" and nw_st.get("doctor") == "실행"
             and "HARNESS_DOCTOR_SKIP_WSL=1" in nw_cmd.get("doctor", "")
             and nw_main_rc == 0 and doc_env_seen == {"HARNESS_DOCTOR_SKIP_WSL": "1"}
             and other_skip == other_norm,
             f"rc={nw_main_rc} env={doc_env_seen} skip={mm_skip} norm={mm_norm}")

        p = project(base, "e04")
        touch(p / ".venv" / ("Scripts/python.exe" if win else "bin/python"))
        touch(p / ".venv" / "pyvenv.cfg")
        code, steps, out = plan(p) if has else (None, [], "")
        st = {k: s for k, s, _ in steps}
        case("E04 정상 .venv → venv 건너뜀, pip 는 실행", has and st.get("venv") == "건너뜀" and st.get("pip") == "실행", out)

        p = project(base, "e05a")
        touch(p / ".venv-wsl" / "bin" / "mutmut")
        (p / ".venv-wsl" / "lib" / "python3.12" / "site-packages" / "~ip").mkdir(parents=True)
        sa = se.build_plan(p, None, is_win=True) if se else []
        p = project(base, "e05b")
        touch(p / ".venv-wsl" / "pyvenv.cfg")
        sb = se.build_plan(p, None, is_win=True) if se else []
        da, db = {k: (s, c) for k, s, c in sa}, {k: (s, c) for k, s, c in sb}
        case("E05 손상(~ 항목) · mutmut 없음 → wsl-venv 재생성(rm -rf .venv-wsl · --copies 포함), wsl-pip 실행",
             has and da.get("wsl-venv", ("", ""))[0] == "재생성" and "rm -rf .venv-wsl" in da.get("wsl-venv", ("", ""))[1]
             and "--copies .venv-wsl" in da.get("wsl-venv", ("", ""))[1]
             and db.get("wsl-venv", ("", ""))[0] == "재생성" and da.get("wsl-pip", ("",))[0] == "실행", str(da) + str(db))

        p = project(base, "e06")
        touch(p / ".venv-wsl" / "bin" / "mutmut")
        (p / ".venv-wsl" / "lib" / "python3.12" / "site-packages" / "pip").mkdir(parents=True)
        st = {k: s for k, s, _ in (se.build_plan(p, None, is_win=True) if se else [])}
        case("E06 정상 .venv-wsl → wsl-venv · wsl-pip 건너뜀", has and st.get("wsl-venv") == "건너뜀"
             and st.get("wsl-pip") == "건너뜀", str(st))

        p = project(base, "e07")
        code, steps, out = plan(p, "--speckit", "claude") if has else (None, [], "")
        keys = [k for k, _, _ in steps]
        cmd = {k: c for k, _, c in steps}
        bad_code, _, _ = plan(p, "--speckit", "a;b") if has else (None, [], "")
        case("E07 --speckit claude → specify init · 하네스 preset 이 doctor 앞, 이상한 연동 이름은 종료 2",
             has and code == 0 and keys[-3:] == ["speckit-init", "speckit-preset", "doctor"]
             and "specify init --here --force --non-interactive --integration claude --ignore-agent-tools" in cmd.get("speckit-init", "")
             and "specify preset add --dev templates/sdd/preset --priority 1" in cmd.get("speckit-preset", "")
             and bad_code == 2, out)

        # pyproject.toml 없는 잘못된 cwd 실행 차단 (WO-H229)
        empty_dir = base / "no_pyproject"
        empty_dir.mkdir()
        r_wrong = subprocess.run([PY, str(TOOL)], cwd=empty_dir, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace")
        case("E07b WO-H229 pyproject.toml 없는 폴더에서 실행 시 .venv 생성 없이 종료 1",
             r_wrong.returncode == 1 and not (empty_dir / ".venv").exists() and "pyproject.toml" in r_wrong.stderr,
             f"rc={r_wrong.returncode} err={r_wrong.stderr.strip()}")

        # 첫 커밋 옵션
        from check_project_cases import make_upstream, new_project
        up = make_upstream(base)
        for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.invalid"),
                     ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.invalid")):
            os.environ.setdefault(k, v)
        r1 = new_project(up, base / "c1", "--package", "demo_app", "--commit")
        r2 = new_project(up, base / "c2", "--package", "demo_app")

        def git(repo: Path, *a: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
        n1 = git(base / "c1", "rev-list", "--count", "HEAD").stdout.strip() if r1.returncode == 0 else "?"
        s1 = git(base / "c1", "status", "--porcelain").stdout.strip() if r1.returncode == 0 else "?"
        tracked_c1 = set(git(base / "c1", "ls-tree", "-r", "--name-only", "HEAD").stdout.splitlines()) if r1.returncode == 0 else set()
        want_skills = {
            ".agents/skills/handoff/SKILL.md",
            ".claude/skills/handoff/SKILL.md",
            ".agents/skills/harness-refactor/SKILL.md",
            ".claude/skills/harness-refactor/SKILL.md",
        }
        missing_skills = sorted(want_skills - tracked_c1)
        h2 = git(base / "c2", "rev-parse", "--verify", "-q", "HEAD").returncode if r2.returncode == 0 else -1
        case("E08 new_project --commit → 커밋 1개 · 작업 트리 깨끗 · 스킬 추적, 옵션 없으면 커밋 없음",
             r1.returncode == 0 and n1 == "1" and s1 == "" and not missing_skills and r2.returncode == 0 and h2 != 0,
             f"r1={r1.returncode} n={n1} status={s1[:80]} missing_skills={missing_skills} r2={r2.returncode} h2={h2} {(r1.stdout + r1.stderr)[-120:]}")
        case("E09 준비 스크립트는 Core 밖 (harness/ 에 setup_env 가 없다)",
             has and not list((ROOT / "harness").glob("setup_env*.py")))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    all_good = True
    for name, good, detail in rows:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}  — {detail}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
