"""하네스 자기 검사: 업그레이드(harness/upgrade.py)의 소유권 규칙 사례.

상류 = 이 저장소 작업 트리의 사본, 프로젝트 = 그 클론. 상류가 바뀐 뒤 프로젝트에서 upgrade 를 돌려
하네스 소유 경로만 바뀌고, 상류에서 지운 파일만 지워지고, 프로젝트 파일은 그대로인지 본다.

사용: python tests/selftest/check_upgrade_cases.py
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness_fixture import copy_harness_tree


def sh(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, check=check)


def make_upstream(base: Path) -> Path:
    up = base / "up"
    copy_harness_tree(up)
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "config", "user.email", "t@example.invalid"],
                ["git", "config", "user.name", "t"], ["git", "add", "-A"], ["git", "commit", "-qm", "upstream"]):
        sh(up, *cmd)
    return up


def make_project(base: Path, up: Path, name: str) -> Path:
    proj = base / name
    sh(base, "git", "clone", "-q", str(up), str(proj))
    sh(proj, "git", "config", "user.email", "t@example.invalid")
    sh(proj, "git", "config", "user.name", "t")
    sh(proj, PY, "harness/init.py", "--package", "demo")
    (proj / "harness" / "legacy_project_setting.toml").write_text("x = 1\n", encoding="utf-8")  # 상류에 없던 파일
    sh(proj, "git", "add", "-A")
    sh(proj, "git", "commit", "-qm", "project init")
    return proj


def upgrade(proj: Path) -> subprocess.CompletedProcess[str]:
    return sh(proj, PY, "harness/upgrade.py", "--remote", "origin", "--ref", "main", check=False)


def main() -> int:
    results: list[tuple[str, bool, str]] = []
    base = Path(tempfile.mkdtemp(prefix="upgrade-case-"))
    try:
        up = make_upstream(base)

        # U01: 기록(UPSTREAM)이 없는 프로젝트에서 바뀔 것이 없어도 기준 기록을 남긴다
        p1 = make_project(base, up, "p1")
        (p1 / "harness" / "UPSTREAM").unlink()
        sh(p1, "git", "add", "-A")
        sh(p1, "git", "commit", "-qm", "기록 없는 예전 프로젝트 흉내")
        r = upgrade(p1)
        rec = p1 / "harness" / "UPSTREAM"
        head = sh(up, "git", "rev-parse", "HEAD").stdout.strip()
        results.append(("U01 바뀔 것이 없어도 기록이 없으면 기준 기록을 남긴다",
                        rec.exists() and rec.read_text(encoding="utf-8").strip() == head, r.stdout.strip()[-80:]))

        # 상류 변경: 템플릿 하나 지우고 하나 바꾼다
        p2 = make_project(base, up, "p2")
        sh(up, "git", "rm", "-q", "templates/taste.md")
        with (up / "templates" / "issue-log.md").open("a", encoding="utf-8") as f:
            f.write("\n# changed\n")
        sh(up, "git", "commit", "-qam", "upstream change")
        r = upgrade(p2)
        results.append(("U02 상류에서 지운 파일이 지워진다", not (p2 / "templates/taste.md").exists(), ""))
        results.append(("U03 상류 변경이 반영된다",
                        (p2 / "templates/issue-log.md").read_text(encoding="utf-8").rstrip().endswith("# changed"), ""))
        results.append(("U04 상류에 없던 하네스 경로 파일은 그대로", (p2 / "harness/legacy_project_setting.toml").exists(), ""))
        results.append(("U05 config/ 는 그대로", (p2 / "config/gates.toml").exists()
                        and "demo" in (p2 / "config/gates.toml").read_text(encoding="utf-8"), ""))
        results.append(("U06 기록이 새 상류 커밋으로 바뀐다",
                        (p2 / "harness/UPSTREAM").read_text(encoding="utf-8").strip()
                        == sh(up, "git", "rev-parse", "HEAD").stdout.strip(), ""))

        # U07: 하네스 소유 경로에 커밋하지 않은 변경이 있으면 거부
        p3 = make_project(base, up, "p3")
        with (p3 / "harness" / "flow.py").open("a", encoding="utf-8") as f:
            f.write("\n# 프로젝트가 몰래 고침\n")
        r = upgrade(p3)
        results.append(("U07 하네스 소유 경로가 더러우면 거부", r.returncode != 0, r.stdout.strip()[-60:]))

        # H230-E11: 없는 원격 fetch 실패 시 등록/지정 힌트 출력
        p4 = make_project(base, up, "p4")
        r4 = sh(p4, PY, "harness/upgrade.py", "--remote", "nonexistent", "--ref", "main", check=False)
        results.append((
            "H230-E11 없는 원격 fetch 실패 시 git remote add 힌트 출력",
            r4.returncode != 0 and "가져오기 실패" in r4.stdout and "git remote add nonexistent" in r4.stdout,
            (r4.stdout + r4.stderr)[-220:],
        ))

        # H230-F01: fetch 실패·성공 시 원격 URL 인증정보/쿼리/프래그먼트 토큰 노출 차단 (6경로)
        sh(p4, "git", "remote", "add", "badtok", "https://user:SECRET_PASS_1@127.0.0.1:1/nonexistent.git")
        r4t = sh(p4, PY, "harness/upgrade.py", "--remote", "badtok", "--ref", "main", check=False)
        out_t1 = r4t.stdout + r4t.stderr
        sh(p4, "git", "remote", "add", "badqry", "https://127.0.0.1:1/nonexistent.git?token=SECRET_QRY_2")
        r4q = sh(p4, PY, "harness/upgrade.py", "--remote", "badqry", "--ref", "main", check=False)
        out_t2 = r4q.stdout + r4q.stderr
        direct_url = "https://user:SECRET_DIRECT_3@127.0.0.1:1/nonexistent.git?token=SECRET_DIRECT_4"
        r4d = sh(p4, PY, "harness/upgrade.py", "--remote", direct_url, "--ref", "main", check=False)
        out_t3 = r4d.stdout + r4d.stderr
        mal_url = "https:///user:SECRET_MAL_5@host/repo"
        r4m = sh(p4, PY, "harness/upgrade.py", "--remote", mal_url, "--ref", "main", check=False)
        out_t4 = r4m.stdout + r4m.stderr
        scp_url = "user:SECRET_SCP_6@host:repo?token=SECRET_QRY_7#SECRET_FRAG_8"
        r4s = sh(p4, PY, "harness/upgrade.py", "--remote", scp_url, "--ref", "main", check=False)
        out_t5 = r4s.stdout + r4s.stderr
        # 6: 스킴 없는 SCP 성공 경로 (insteadOf 로컬 상류 연결)
        p6 = make_project(base, up, "p6")
        scp_ok = "user:SECRET_OK_9@host:repo"
        up_posix = up.resolve().as_posix()
        sh(p6, "git", "config", f"url.{up_posix}.insteadOf", scp_ok)
        with (up / "templates" / "issue-log.md").open("a", encoding="utf-8") as f:
            f.write("\n# f01-scp-ok\n")
        sh(up, "git", "commit", "-qam", "upstream f01 scp ok")
        r6 = sh(p6, PY, "harness/upgrade.py", "--remote", scp_ok, "--ref", "main", check=False)
        out_t6 = r6.stdout + r6.stderr
        results.append((
            "H230-F01 fetch 실패·성공 시 원격 URL 내 인증정보·쿼리·프래그먼트 토큰 미노출 (6경로)",
            r4t.returncode != 0 and "SECRET_PASS_1" not in out_t1 and "힌트: 원격 'badtok'" in r4t.stdout
            and r4q.returncode != 0 and "SECRET_QRY_2" not in out_t2 and "힌트: 원격 'badqry'" in r4q.stdout
            and r4d.returncode != 0 and "SECRET_DIRECT_3" not in out_t3 and "SECRET_DIRECT_4" not in out_t3
            and "<지정 원격>" in r4d.stdout
            and r4m.returncode != 0 and "SECRET_MAL_5" not in out_t4 and "<지정 원격>" in r4m.stdout
            and r4s.returncode != 0
            and all(tok not in out_t5 for tok in ("SECRET_SCP_6", "SECRET_QRY_7", "SECRET_FRAG_8"))
            and "<지정 원격>" in r4s.stdout
            and r6.returncode == 0 and "SECRET_OK_9" not in out_t6 and "<지정 원격>" in r6.stdout,
            f"t4={out_t4[-120:]!r} t5={out_t5[-120:]!r} t6=rc={r6.returncode}/{out_t6[-140:]!r}",
        ))

        # H230-E19: upgrade.py 가 CRLF 차이뿐이면 자기 교체 재실행(--continue-from)을 트리거하지 않음
        p5 = make_project(base, up, "p5")
        ga = p5 / ".gitattributes"
        ga_txt = ga.read_text(encoding="utf-8") if ga.exists() else ""
        ga.write_text(ga_txt.rstrip("\n") + "\nharness/upgrade.py -text\n", encoding="utf-8", newline="\n")
        up_file = p5 / "harness" / "upgrade.py"
        lf_bytes = up_file.read_bytes().replace(b"\r\n", b"\n")
        up_file.write_bytes(lf_bytes.replace(b"\n", b"\r\n"))
        sh(p5, "git", "add", "-A")
        sh(p5, "git", "commit", "-qm", "crlf upgrade.py fixture")
        with (up / "templates" / "issue-log.md").open("a", encoding="utf-8") as f:
            f.write("\n# e19-change\n")
        sh(up, "git", "commit", "-qam", "upstream e19 change")
        r5_dry = sh(p5, PY, "harness/upgrade.py", "--remote", "origin", "--ref", "main", "--dry-run", check=False)
        spec = importlib.util.spec_from_file_location("upgrade_e19_mod", up_file)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.ROOT = p5
        mod.RECORD = p5 / "harness" / "UPSTREAM"
        real_run = subprocess.run
        reexec_calls: list[list[str]] = []

        def spy_run(cmd, *args, **kwargs):
            if isinstance(cmd, (list, tuple)) and "--continue-from" in [str(x) for x in cmd]:
                reexec_calls.append([str(x) for x in cmd])
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return real_run(cmd, *args, **kwargs)

        with patch.object(mod.subprocess, "run", side_effect=spy_run), \
                patch.object(sys, "argv", ["upgrade.py", "--remote", "origin", "--ref", "main"]):
            rc_e19 = mod.main()
        applied = "# e19-change" in (p5 / "templates" / "issue-log.md").read_text(encoding="utf-8")
        results.append((
            "H230-E19 upgrade.py CRLF 차이만 있으면 dry-run·적용 모두 자기 교체 재실행 안 함",
            r5_dry.returncode == 0 and "자기 교체" not in r5_dry.stdout
            and rc_e19 == 0 and not reexec_calls and applied,
            f"dry={r5_dry.returncode}/self={'자기 교체' in r5_dry.stdout} rc={rc_e19} reexec={reexec_calls} applied={applied}",
        ))

        # UP-CHECK: --check 는 fetch·파일 변경 없이 주석 태그 ^{} · 숫자 버전 정렬 · 브랜치 대체 · 비밀 가림을 지킨다
        p_chk = make_project(base, up, "p_chk")
        up_head = sh(up, "git", "rev-parse", "HEAD").stdout.strip()
        (p_chk / "harness" / "UPSTREAM").write_text(up_head + "\n", encoding="utf-8", newline="\n")
        sh(p_chk, "git", "add", "harness/UPSTREAM")
        sh(p_chk, "git", "commit", "--allow-empty", "-qm", "sync upstream record")
        fetch_head = p_chk / ".git" / "FETCH_HEAD"
        if fetch_head.exists():
            fetch_head.unlink()

        # 1) 태그 없는 원격: --ref main 과 비교
        rc_branch = sh(p_chk, PY, "harness/upgrade.py", "--remote", "origin", "--ref", "main", "--check", check=False)

        # 2) 주석 태그 core-v1.0: ^{} 커밋 OID 로 최신 판정
        sh(up, "git", "tag", "-a", "core-v1.0", "-m", "release v1.0")
        rc_v10 = sh(p_chk, PY, "harness/upgrade.py", "--remote", "origin", "--check", check=False)

        # 3) core-v1.2 와 core-v1.10 추가 + 소비 저장소 OWNED 더러움 상태에서도 읽기 전용으로 core-v1.10 선택
        with (up / "templates" / "issue-log.md").open("a", encoding="utf-8") as f:
            f.write("\n# v1.2\n")
        sh(up, "git", "commit", "-qam", "upstream v1.2")
        sh(up, "git", "tag", "-a", "core-v1.2", "-m", "release v1.2")
        with (up / "templates" / "issue-log.md").open("a", encoding="utf-8") as f:
            f.write("\n# v1.10\n")
        sh(up, "git", "commit", "-qam", "upstream v1.10")
        sh(up, "git", "tag", "-a", "core-v1.10", "-m", "release v1.10")
        with (p_chk / "harness" / "flow.py").open("a", encoding="utf-8") as f:
            f.write("\n# local dirty\n")
        rc_v110 = sh(p_chk, PY, "harness/upgrade.py", "--remote", "origin", "--check", check=False)
        still_old_rec = (p_chk / "harness" / "UPSTREAM").read_text(encoding="utf-8").strip() == up_head
        no_fetch_head = not fetch_head.exists()

        # 4) 인증정보가 포함된 실패 URL 비밀 가림
        bad_chk = "https://user:SECRET_CHK_1@127.0.0.1:1/nonexistent.git?token=SECRET_CHK_2"
        rc_bad = sh(p_chk, PY, "harness/upgrade.py", "--remote", bad_chk, "--check", check=False)
        bad_out = rc_bad.stdout + rc_bad.stderr

        results.append((
            "UP-CHECK --check 읽기 전용 버전 확인(주석 태그 · 숫자 정렬 1.10>1.2 · 브랜치 · 비밀 가림)",
            rc_branch.returncode == 0 and "최신 상태입니다: main" in rc_branch.stdout
            and rc_v10.returncode == 0 and "최신 버전입니다: core-v1.0" in rc_v10.stdout
            and rc_v110.returncode == 0 and "새 버전이 있습니다: core-v1.10" in rc_v110.stdout
            and "--ref core-v1.10 --dry-run" in rc_v110.stdout
            and still_old_rec and no_fetch_head
            and rc_bad.returncode != 0 and "SECRET_CHK_1" not in bad_out and "SECRET_CHK_2" not in bad_out
            and "<지정 원격>" in bad_out,
            f"br={rc_branch.returncode}/{rc_branch.stdout.strip()!r} v10={rc_v10.stdout.strip()!r} "
            f"v110={rc_v110.stdout.strip()!r} old_rec={still_old_rec} no_fh={no_fetch_head} bad={bad_out[-120:]!r}",
        ))
    except subprocess.CalledProcessError as e:
        results.append(("실행 실패", False, f"{e.cmd} {e.stderr[-200:]}"))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    all_good = True
    for name, good, detail in results:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}{('  — ' + detail) if detail else ''}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
