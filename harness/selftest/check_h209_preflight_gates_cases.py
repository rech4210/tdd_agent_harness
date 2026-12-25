"""WO-H209 사전 등록 때 참조 구현으로 전체 게이트 미리 실행 자기 검사 사례.

계약 (dev/WO-H209.md):
  P01: --ref-dir 가 저장소 안(루트 · 하위 폴더) 또는 저장소 상위 폴더이거나 없거나 빈 폴더면 종료 2
  P02: --ref-dir 안에 하네스 · 설정 · 보고서 · .git 경로 또는 심볼릭 링크가 있으면 종료 2
  P03: --out 이 저장소 안 경로를 가리키면 종료 2
  P04: 커밋 전(미추적·미잠금) 사전 등록 상태에서 저장소 밖 정상 참조 구현으로 전체 게이트(GA, G0, GS, GC, G2) 통과(exit 0) + --out 보고서 저장 + 원본 저장소 100% 무변경
  P05: 다중 등록 결함(GS 슬라이스 파일 경계 침범 + G2 테스트 실패)을 기본 --keep-going 으로 한 번의 실행에 모두 검출(exit 1), --fail-fast 는 첫 실패에서 중단
  P06: --ref-dir 가 잠긴 경로(tests/**)를 덮어쓰면 G0 가 권한·잠금 위반으로 차단(exit 1)
  P07: 잠글 테스트 파일이 0개인 사전 등록 상태에서 임시 잠금 단계가 공허한 통과를 막고 실패(exit 1)
  P08: .gitattributes 줄바꿈 정규화(CRLF -> LF)로 깨질 픽스처 결함을 사전 실행 재체크아웃이 잠금 전에 검출(exit 1)
  P09: 명시적 --base <커밋> 모드 지원 및 잘못된 --base(-옵션 주입 · 없는 커밋) 종료 2
  P10: 어댑터 preflight_link_dirs 연결 디렉터리(정션/심볼릭 링크) 해제 안전성 — 정리 후에도 원본 환경 폴더 내부 파일 100% 보존
  P11: Core 언어·도구 중립성(check_core_agnostic.py 위반 0)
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
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip()


def full_repo_state(repo: Path) -> dict[str, object]:
    files = {
        p.relative_to(repo).as_posix(): p.read_bytes()
        for p in sorted(repo.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(repo).parts and "__pycache__" not in p.parts
    }
    head = git(repo, "rev-parse", "HEAD")
    status = git(repo, "status", "--porcelain", "--ignored")
    tags = git(repo, "tag", "-l")
    return {"head": head, "status": status, "tags": tags, "files": files}


def make_consumer_repo(base: Path) -> Path:
    repo = base / "consumer"
    repo.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "selftest"))
    shutil.copytree(ROOT / "adapters", repo / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "config").mkdir(parents=True, exist_ok=True)

    (repo / "config" / "agents.toml").write_text(
        '[agents.claude]\nfamily = "anthropic"\n'
        '[agents.agy]\nfamily = "google"\n'
        '[agents.codex]\nfamily = "openai"\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "config" / "roles.toml").write_text(
        '[roles.implementer]\n'
        'allow = ["src/**", "reports/**"]\n'
        'deny = ["tests/**", "specs/**", "harness/**", "adapters/**", "config/**", ".specify/**"]\n\n'
        '[roles.test_author]\n'
        'allow = ["tests/**", "reports/**"]\n'
        'deny = ["src/**", "harness/**", "adapters/**", "config/**"]\n\n'
        '[roles.adversary]\n'
        'allow = ["reports/**"]\n'
        'deny = ["src/**", "tests/**", "harness/**", "adapters/**", "config/**"]\n'
        'lock_exempt = true\n\n'
        '[separation]\n'
        'pairs = [["implementer", "adversary"], ["test_author", "adversary"]]\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "config" / "gates.toml").write_text(
        '[harness]\n'
        'adapter = "python"\n'
        'locked = ["tests/**", "specs/**"]\n'
        'feedback_gates = ["G2"]\n\n'
        '[[gate]]\n'
        'id = "GA"\n'
        'name = "역할 배정 제약"\n'
        'why = "역할 계열 분리 확인"\n'
        'cmd = ["python", "harness/check_assignments.py"]\n\n'
        '[[gate]]\n'
        'id = "G0"\n'
        'name = "보호 경로 · 잠금"\n'
        'why = "보호 경로 및 잠금 위반 차단"\n'
        'cmd = ["python", "harness/check_protected_paths.py", "--base", "{base}", "--role", "{role}"]\n\n'
        '[[gate]]\n'
        'id = "GS"\n'
        'name = "일감 그래프 선언"\n'
        'why = "슬라이스 선언 파일 경계 확인"\n'
        'cmd = ["python", "harness/slice_graph.py", "check", "--base", "{base}", "--slice", "{slice}"]\n\n'
        '[[gate]]\n'
        'id = "GC"\n'
        'name = "헌법 일치"\n'
        'why = "설정과 헌법 일치 확인"\n'
        'cmd = ["python", "harness/constitution.py", "--check"]\n\n'
        '[[gate]]\n'
        'id = "G2"\n'
        'name = "단위 검증"\n'
        'why = "참조 구현 동작 확인"\n'
        'cmd = ["python", "tests/run_unit.py"]\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "config" / "slices.toml").write_text("", encoding="utf-8", newline="\n")
    (repo / "config" / "assignments.toml").write_text("", encoding="utf-8", newline="\n")
    (repo / ".gitignore").write_text(
        "__pycache__/\n*.pyc\n.fake-tool-env/\nreports/gate_report.json\nreports/runs/\nreports/g0_report.json\n",
        encoding="utf-8",
        newline="\n",
    )

    subprocess.run([PY, "harness/constitution.py", "--write"], cwd=repo, check=True, capture_output=True)

    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "tester")
    git(repo, "config", "gc.auto", "0")
    git(repo, "config", "core.autocrlf", "false")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    return repo


def run_preflight(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PY, "harness/preflight_gates.py", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), detail[-400:]))

    base = Path(tempfile.mkdtemp(prefix="h209-"))
    try:
        repo = make_consumer_repo(base)

        # ── P01: --ref-dir 경로 격리 검사 (저장소 내부 · 상위 폴더 · 미존재 · 빈 폴더 → exit 2) ──
        inside_ref = repo / "tmp_ref"
        inside_ref.mkdir()
        (inside_ref / "src" / "a.py").parent.mkdir(parents=True)
        (inside_ref / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")

        empty_ref = base / "empty_ref"
        empty_ref.mkdir()

        r_in = run_preflight(repo, "--ref-dir", str(inside_ref))
        r_root = run_preflight(repo, "--ref-dir", str(repo))
        r_parent = run_preflight(repo, "--ref-dir", str(base))
        r_missing = run_preflight(repo, "--ref-dir", str(base / "no_such_dir"))
        r_empty = run_preflight(repo, "--ref-dir", str(empty_ref))
        shutil.rmtree(inside_ref, ignore_errors=True)

        pf_exists = (repo / "harness" / "preflight_gates.py").is_file()

        case(
            "P01 --ref-dir 격리: 저장소 안 · 루트 · 상위 폴더 · 미존재 · 빈 폴더는 모두 종료 2",
            pf_exists and all(r.returncode == 2 for r in (r_in, r_root, r_parent, r_missing, r_empty)),
            f"exists={pf_exists} codes={[r.returncode for r in (r_in, r_root, r_parent, r_missing, r_empty)]}",
        )

        # ── P02: --ref-dir 내 금지 경로(harness/ · config/ · adapters/ · templates/ · reports/ · .git/) 거부 (exit 2) ──
        bad_codes = []
        for forbidden_rel in ("harness/x.py", "config/gates.toml", "adapters/x.py", "templates/x.md", "reports/x.json", ".git/HEAD"):
            bad_ref = base / f"bad_ref_{forbidden_rel.split('/')[0].strip('.')}"
            f_p = bad_ref / forbidden_rel
            f_p.parent.mkdir(parents=True, exist_ok=True)
            f_p.write_text("tamper\n", encoding="utf-8")
            bad_codes.append(run_preflight(repo, "--ref-dir", str(bad_ref)).returncode)
        case(
            "P02 --ref-dir 내 금지 경로(harness · config · adapters · templates · reports · .git) 포함 시 종료 2",
            pf_exists and all(c == 2 for c in bad_codes),
            f"exists={pf_exists} codes={bad_codes}",
        )

        # ── P03: --out 이 저장소 안을 가리키면 종료 2 ──
        good_ref = base / "ref_ok"
        (good_ref / "src" / "calc.py").parent.mkdir(parents=True, exist_ok=True)
        (good_ref / "src" / "calc.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n",
            encoding="utf-8",
            newline="\n",
        )
        r_out_in = run_preflight(repo, "--ref-dir", str(good_ref), "--out", str(repo / "reports" / "pf.json"))
        case(
            "P03 --out 경로가 저장소 안을 가리키면 원본 오염 방지를 위해 종료 2",
            pf_exists and r_out_in.returncode == 2,
            f"rc={r_out_in.returncode} err={r_out_in.stderr}",
        )

        # ── P07: 잠글 테스트 파일이 0개인 상태에서 사전 실행 시 공허한 잠금을 막고 종료 1 ──
        r_no_tests = run_preflight(repo, "--ref-dir", str(good_ref))
        case(
            "P07 잠글 테스트 파일이 0개면 임시 잠금 단계에서 실패(exit 1)",
            r_no_tests.returncode == 1,
            f"rc={r_no_tests.returncode} out={r_no_tests.stdout+r_no_tests.stderr}",
        )

        # ── P04: 커밋 전(미추적·미잠금) 사전 등록 상태에서 저장소 밖 참조 구현으로 전체 게이트 통과 + 원본 100% 무변경 ──
        # 사전 등록 파일들을 아직 git add / commit / --write-lock 하지 않은 채 작업 트리에 작성!
        (repo / "config" / "slices.toml").write_text(
            '[slice.WO-01]\n'
            'title = "덧셈기"\n'
            'files = ["src/calc.py"]\n'
            'risk = "low"\n\n'
            '[slice.WO-02]\n'
            'title = "다른 슬라이스"\n'
            'files = ["src/other.py"]\n'
            'risk = "low"\n',
            encoding="utf-8",
            newline="\n",
        )
        (repo / "config" / "assignments.toml").write_text(
            '[slice.WO-01]\n'
            'status = "open"\n'
            'test_author = "claude"\n'
            'implementer = "agy"\n'
            'adversary = "codex"\n'
            'reason = "preset"\n\n'
            '[slice.WO-02]\n'
            'status = "open"\n'
            'test_author = "claude"\n'
            'implementer = "agy"\n'
            'adversary = "codex"\n'
            'reason = "preset"\n',
            encoding="utf-8",
            newline="\n",
        )
        (repo / "specs" / "calc").mkdir(parents=True, exist_ok=True)
        (repo / "specs" / "calc" / "spec.md").write_text("# FR-001 덧셈\n", encoding="utf-8", newline="\n")
        (repo / "tests").mkdir(parents=True, exist_ok=True)
        (repo / "tests" / "run_unit.py").write_text(
            "import sys\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
            "from src.calc import add\n"
            "assert add(2, 3) == 5\n"
            "print('UNIT OK')\n",
            encoding="utf-8",
            newline="\n",
        )

        state_before = full_repo_state(repo)
        out_json = base / "preflight_report.json"
        r_ok = run_preflight(repo, "--ref-dir", str(good_ref), "--slice", "WO-01", "--out", str(out_json))
        state_after = full_repo_state(repo)
        rep_ok = json.loads(out_json.read_text(encoding="utf-8")) if out_json.is_file() else {}
        case(
            "P04 미커밋·미잠금 사전 등록 + 외부 참조 구현 전체 게이트 통과(exit 0), 외부 보고서 저장, 원본 저장소 100% 무변경",
            r_ok.returncode == 0
            and state_before == state_after
            and not (repo / "config" / "test_lock.json").exists()
            and not (repo / "reports" / "gate_report.json").exists()
            and not (repo / "reports" / "events.jsonl").exists()
            and rep_ok.get("passed") is True
            and rep_ok.get("preflight", {}).get("isolated") is True,
            f"rc={r_ok.returncode} same={state_before == state_after} out={r_ok.stdout+r_ok.stderr}",
        )

        # ── P05: 다중 결함(GS 미선언 파일 침범 + G2 단언 실패)을 기본 --keep-going 으로 한 번에 모두 보고, --fail-fast 는 조기 중단 ──
        bad_impl_ref = base / "ref_multi_fail"
        (bad_impl_ref / "src").mkdir(parents=True, exist_ok=True)
        (bad_impl_ref / "src" / "calc.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a - b\n",
            encoding="utf-8",
            newline="\n",
        )
        (bad_impl_ref / "src" / "other.py").write_text("ENCROACH = 1\n", encoding="utf-8", newline="\n")

        out_multi = base / "pf_multi.json"
        out_fast = base / "pf_fast.json"
        r_multi = run_preflight(repo, "--ref-dir", str(bad_impl_ref), "--slice", "WO-01", "--out", str(out_multi))
        r_fast = run_preflight(repo, "--ref-dir", str(bad_impl_ref), "--slice", "WO-01", "--fail-fast", "--out", str(out_fast))
        rep_multi = json.loads(out_multi.read_text(encoding="utf-8")) if out_multi.is_file() else {}
        rep_fast = json.loads(out_fast.read_text(encoding="utf-8")) if out_fast.is_file() else {}
        failed_multi = [g["id"] for g in rep_multi.get("gates", []) if g.get("passed") is False]
        failed_fast = [g["id"] for g in rep_fast.get("gates", []) if g.get("passed") is False]
        case(
            "P05 기본 --keep-going 은 GS + G2 다중 실패를 한 번에 모두 검출하고 --fail-fast 는 첫 실패(GS)에서 멈춘다",
            r_multi.returncode == 1
            and "GS" in failed_multi
            and "G2" in failed_multi
            and r_fast.returncode == 1
            and failed_fast == ["GS"]
            and full_repo_state(repo) == state_before,
            f"multi={failed_multi} fast={failed_fast}",
        )

        # ── P06: --ref-dir 가 잠긴 tests/ 파일을 건드리면 G0 가 권한·잠금 위반으로 차단(exit 1) ──
        tamper_test_ref = base / "ref_tamper_test"
        (tamper_test_ref / "src").mkdir(parents=True, exist_ok=True)
        (tamper_test_ref / "src" / "calc.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n",
            encoding="utf-8",
            newline="\n",
        )
        (tamper_test_ref / "tests").mkdir(parents=True, exist_ok=True)
        (tamper_test_ref / "tests" / "run_unit.py").write_text("print('bypassed')\n", encoding="utf-8", newline="\n")
        out_tamper = base / "pf_tamper.json"
        r_tamper = run_preflight(repo, "--ref-dir", str(tamper_test_ref), "--slice", "WO-01", "--out", str(out_tamper))
        rep_tamper = json.loads(out_tamper.read_text(encoding="utf-8")) if out_tamper.is_file() else {}
        g0_tamper = next((g for g in rep_tamper.get("gates", []) if g.get("id") == "G0"), {})
        case(
            "P06 --ref-dir 가 tests/ 를 덮어쓰면 G0 가 권한·잠금 위반을 잡아 실패(exit 1)",
            r_tamper.returncode == 1 and g0_tamper.get("passed") is False,
            f"rc={r_tamper.returncode} g0={g0_tamper}",
        )

        # ── P08: .gitattributes 줄바꿈 변환(CRLF -> LF)으로 깨질 표본 픽스처를 재체크아웃이 잠금 전에 검출 ──
        (repo / ".gitattributes").write_text("* text=auto eol=lf\n", encoding="utf-8", newline="\n")
        (repo / "tests" / "sample.csv").write_bytes(b"a,b\r\n1,2\r\n")
        orig_unit = (repo / "tests" / "run_unit.py").read_text(encoding="utf-8")
        (repo / "tests" / "run_unit.py").write_text(
            orig_unit + "assert (Path(__file__).parent / 'sample.csv').read_bytes() == b'a,b\\r\\n1,2\\r\\n'\n",
            encoding="utf-8",
            newline="\n",
        )
        r_crlf_fail = run_preflight(repo, "--ref-dir", str(good_ref), "--slice", "WO-01")
        # .gitattributes 에 *.csv binary (줄바꿈 보존) 추가 시 즉시 통과!
        (repo / ".gitattributes").write_text("* text=auto eol=lf\n*.csv -text\n", encoding="utf-8", newline="\n")
        r_crlf_fixed = run_preflight(repo, "--ref-dir", str(good_ref), "--slice", "WO-01")
        case(
            "P08 .gitattributes 의 CRLF 정규화로 깨지는 표본 파일을 잠금 전 재체크아웃으로 잡아내고 -text 수정 시 통과",
            r_crlf_fail.returncode == 1 and r_crlf_fixed.returncode == 0,
            f"fail_rc={r_crlf_fail.returncode} fixed_rc={r_crlf_fixed.returncode}",
        )

        # ── P09: 명시적 --base <커밋> 모드(작업 트리에 깨진 미커밋 수정이 있어도 지정 커밋 기준으로 통과 · r1 F05 V3) 및 잘못된 --base 거부 ──
        subprocess.run([PY, "harness/check_protected_paths.py", "--write-lock"], cwd=repo, check=True, capture_output=True)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "register-wo01")
        reg_sha = git(repo, "rev-parse", "HEAD")

        committed_unit_text = (repo / "tests" / "run_unit.py").read_text(encoding="utf-8")
        # 작업 트리를 일부러 실패하게 더럽혀 --base <reg_sha> 가 작업 트리 대신 지정 커밋을 체크아웃하는지 증명
        (repo / "tests" / "run_unit.py").write_text(
            committed_unit_text + "raise SystemExit('DIRTY_WT_SHOULD_NOT_RUN')\n",
            encoding="utf-8",
            newline="\n",
        )
        state_dirty_committed = full_repo_state(repo)
        out_base_json = base / "pf_explicit_base.json"
        r_base_ok = run_preflight(repo, "--ref-dir", str(good_ref), "--slice", "WO-01", "--base", reg_sha, "--out", str(out_base_json))
        rep_base_ok = json.loads(out_base_json.read_text(encoding="utf-8")) if out_base_json.is_file() else {}
        r_base_bad1 = run_preflight(repo, "--ref-dir", str(good_ref), "--slice", "WO-01", "--base", "--cached")
        r_base_bad2 = run_preflight(repo, "--ref-dir", str(good_ref), "--slice", "WO-01", "--base", "deadbeef999999")
        same_dirty_state = full_repo_state(repo) == state_dirty_committed
        (repo / "tests" / "run_unit.py").write_text(committed_unit_text, encoding="utf-8", newline="\n")
        case(
            "P09 명시적 --base <커밋>: 더러운 작업 트리 대신 지정 커밋 기준으로 통과(원본 무변경) 및 잘못된 --base 종료 2 (r1 V3)",
            r_base_ok.returncode == 0
            and rep_base_ok.get("preflight", {}).get("base_mode") == "explicit"
            and same_dirty_state
            and r_base_bad1.returncode == 2
            and r_base_bad2.returncode == 2,
            f"ok={r_base_ok.returncode} mode={rep_base_ok.get('preflight', {}).get('base_mode')} same={same_dirty_state} bad=({r_base_bad1.returncode},{r_base_bad2.returncode})",
        )

        # ── P10 & P12 (r1 F01 · F05 V1 · A02): preflight_link_dirs 사본 내 가시성 + .git/info/exclude 보호 + 원본 보존 + --ref-dir 덮어쓰기 차단 ──
        # .gitignore 에서 .fake-tool-env/ 를 빼도 .git/info/exclude 등록으로 G0 오탐이 나지 않아야 한다 (A02)
        (repo / ".gitignore").write_text(
            "__pycache__/\n*.pyc\nreports/gate_report.json\nreports/runs/\nreports/g0_report.json\n",
            encoding="utf-8",
            newline="\n",
        )
        fake_env_dir = repo / ".fake-tool-env"
        fake_env_dir.mkdir(parents=True, exist_ok=True)
        sentinel = fake_env_dir / "bin" / "keep_me.txt"
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text("DO_NOT_DELETE\n", encoding="utf-8", newline="\n")

        # 사본 안 테스트에서 .fake-tool-env 가 일반 복사가 아닌 실제 정션/심볼릭 링크(reparse/islink)로 연결되었고 내용도 읽히는지 직접 단언 (r2 R2-01 · R2-02)
        (repo / "tests" / "run_unit.py").write_text(
            committed_unit_text
            + "import os, stat\n"
            + "env_d = Path(__file__).resolve().parents[1] / '.fake-tool-env'\n"
            + "is_reparse = os.path.islink(env_d) or bool(getattr(os.lstat(env_d), 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))\n"
            + "assert is_reparse, f'expected junction/symlink, got copied dir: {env_d}'\n"
            + "env_f = env_d / 'bin' / 'keep_me.txt'\n"
            + "assert env_f.is_file() and env_f.read_text(encoding='utf-8') == 'DO_NOT_DELETE\\n'\n",
            encoding="utf-8",
            newline="\n",
        )
        adapter_py = repo / "adapters" / "python" / "adapter.py"
        adapter_orig = adapter_py.read_text(encoding="utf-8")
        adapter_py.write_text(
            adapter_orig.replace('return [".venv-wsl"]', 'return [".venv-wsl", ".fake-tool-env"]'),
            encoding="utf-8",
            newline="\n",
        )
        r_link = run_preflight(repo, "--ref-dir", str(good_ref), "--slice", "WO-01")

        # 공백과 '&' 메타문자가 포함된 경로에 대한 _link_dir / _unlink_linked_dirs 직접 검증 (r2 R2-01)
        sys.path.insert(0, str(ROOT / "harness"))
        import preflight_gates as pf_mod

        amp_src = base / "env & src"
        (amp_src / "marker.txt").parent.mkdir(parents=True, exist_ok=True)
        (amp_src / "marker.txt").write_text("AMP_OK\n", encoding="utf-8")
        amp_dst = base / "dst & holder" / "linked_env"
        amp_linked = pf_mod._link_dir(amp_src, amp_dst)
        amp_is_link = pf_mod._is_link_or_junction(amp_dst)
        amp_read_ok = (amp_dst / "marker.txt").is_file() if amp_linked else False
        pf_mod._unlink_linked_dirs([amp_dst] if amp_linked else [])
        amp_preserved = not amp_dst.exists() and (amp_src / "marker.txt").read_text(encoding="utf-8") == "AMP_OK\n"

        # P12 (r1 F01 차단): --ref-dir 에 연결 환경 폴더(.fake-tool-env 또는 대소문자 다른 .FAKE-TOOL-ENV)가 있으면 exit 2 거부 + 원본 무손상
        corrupt_ref = base / "ref_corrupt_env"
        (corrupt_ref / "src").mkdir(parents=True, exist_ok=True)
        (corrupt_ref / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (corrupt_ref / ".FAKE-TOOL-ENV" / "bin").mkdir(parents=True, exist_ok=True)
        (corrupt_ref / ".FAKE-TOOL-ENV" / "bin" / "keep_me.txt").write_text("CORRUPTED\n", encoding="utf-8")
        r_corrupt_env = run_preflight(repo, "--ref-dir", str(corrupt_ref), "--slice", "WO-01")

        adapter_py.write_text(adapter_orig, encoding="utf-8", newline="\n")
        (repo / "tests" / "run_unit.py").write_text(committed_unit_text, encoding="utf-8", newline="\n")

        case(
            "P10 preflight_link_dirs: 실제 정션/심볼릭 링크 연결 확인 + 공백·& 경로 연결/해제 + .gitignore 미등록 G0 무오탐 + 원본 100% 보존 (r2 R2-01·R2-02)",
            r_link.returncode == 0
            and amp_linked
            and amp_is_link
            and amp_read_ok
            and amp_preserved
            and sentinel.is_file()
            and sentinel.read_text(encoding="utf-8") == "DO_NOT_DELETE\n",
            f"rc={r_link.returncode} amp=({amp_linked},{amp_is_link},{amp_read_ok},{amp_preserved}) out={r_link.stdout+r_link.stderr}",
        )
        case(
            "P12 --ref-dir 가 연결 환경 디렉터리(.fake-tool-env, 대소문자 무관)를 포함하면 종료 2 로 차단하고 원본 환경 보호 (r1 F01)",
            r_corrupt_env.returncode == 2 and sentinel.read_text(encoding="utf-8") == "DO_NOT_DELETE\n",
            f"rc={r_corrupt_env.returncode} sentinel={sentinel.read_text(encoding='utf-8')!r} err={r_corrupt_env.stderr}",
        )
        shutil.rmtree(fake_env_dir, ignore_errors=True)

        # ── P13 (r1 F02 · F03 · V2): 대소문자 우회 금지 경로(Harness/ · CONFIG/ · .GIT/) 및 심볼릭 링크·정션·후행 슬래시 차단 ──
        case_codes = []
        for mixed_rel in ("Harness/run_gates.py", "CONFIG/gates.toml", "Adapters/x.py", "Reports/x.json", ".GIT/HEAD"):
            m_ref = base / f"case_ref_{mixed_rel.split('/')[0].strip('.').lower()}"
            mp = m_ref / mixed_rel
            mp.parent.mkdir(parents=True, exist_ok=True)
            mp.write_text("tamper\n", encoding="utf-8")
            case_codes.append(run_preflight(repo, "--ref-dir", str(m_ref)).returncode)

        link_codes = []
        if os.name == "nt":
            junc_root = base / "ref_junc_root"
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junc_root), str(good_ref)], capture_output=True)
            if junc_root.exists():
                link_codes.append(run_preflight(repo, "--ref-dir", str(junc_root)).returncode)
                link_codes.append(run_preflight(repo, "--ref-dir", str(junc_root) + "\\").returncode)
                os.rmdir(junc_root)
            ref_inner_j = base / "ref_inner_junc"
            (ref_inner_j / "src").mkdir(parents=True, exist_ok=True)
            (ref_inner_j / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            outside_sub = base / "outside_sub"
            outside_sub.mkdir(parents=True, exist_ok=True)
            (outside_sub / "extra.py").write_text("X = 1\n", encoding="utf-8")
            inner_j = ref_inner_j / "src" / "linked_sub"
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(inner_j), str(outside_sub)], capture_output=True)
            if inner_j.exists():
                link_codes.append(run_preflight(repo, "--ref-dir", str(ref_inner_j)).returncode)
                os.rmdir(inner_j)
        else:
            sym_root = base / "ref_sym_root"
            os.symlink(good_ref, sym_root, target_is_directory=True)
            link_codes.append(run_preflight(repo, "--ref-dir", str(sym_root)).returncode)
            link_codes.append(run_preflight(repo, "--ref-dir", str(sym_root) + "/").returncode)
            sym_root.unlink()
            ref_inner_s = base / "ref_inner_sym"
            (ref_inner_s / "src").mkdir(parents=True, exist_ok=True)
            (ref_inner_s / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            outside_file = base / "outside_file.py"
            outside_file.write_text("X = 1\n", encoding="utf-8")
            os.symlink(outside_file, ref_inner_s / "src" / "sym.py")
            link_codes.append(run_preflight(repo, "--ref-dir", str(ref_inner_s)).returncode)

        case(
            "P13 대소문자 혼합 금지 경로(Harness · CONFIG · .GIT) 및 루트/후행 슬래시/내부 심볼릭 링크·정션 모두 종료 2 (r1 F02·F03)",
            all(c == 2 for c in case_codes) and bool(link_codes) and all(c == 2 for c in link_codes),
            f"case_codes={case_codes} link_codes={link_codes}",
        )

        # ── P14 (r1 F04 · V4): git rm 스테이징 삭제 동기화 + reports/decisions.md 보존 및 런타임 gate_report.json 제외 ──
        (repo / "tests" / "obsolete_zombie.py").write_text("raise SystemExit(1)\n", encoding="utf-8", newline="\n")
        (repo / "reports").mkdir(parents=True, exist_ok=True)
        (repo / "reports" / "decisions.md").write_text("# D-01 초기 결정\n", encoding="utf-8", newline="\n")
        subprocess.run([PY, "harness/check_protected_paths.py", "--write-lock"], cwd=repo, check=True, capture_output=True)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "add-obsolete-and-decisions")

        # 이제 git rm 으로 obsolete_zombie.py 를 스테이지 삭제하고, decisions.md 를 미커밋 수정하고, 런타임 gate_report.json 을 둠
        git(repo, "rm", "-q", "tests/obsolete_zombie.py")
        (repo / "reports" / "decisions.md").write_text("# D-01 수정된 결정\n", encoding="utf-8", newline="\n")
        (repo / "reports" / "gate_report.json").write_text('{"stale": true}\n', encoding="utf-8", newline="\n")
        (repo / "tests" / "run_unit.py").write_text(
            committed_unit_text
            + "assert not (Path(__file__).parent / 'obsolete_zombie.py').exists()\n"
            + "dec = (Path(__file__).resolve().parents[1] / 'reports' / 'decisions.md').read_text(encoding='utf-8')\n"
            + "assert '수정된 결정' in dec\n",
            encoding="utf-8",
            newline="\n",
        )
        state_p14_before = full_repo_state(repo)
        r_p14 = run_preflight(repo, "--ref-dir", str(good_ref), "--slice", "WO-01")
        state_p14_after = full_repo_state(repo)
        case(
            "P14 git rm 스테이징 삭제 파일이 사본에 남지 않고 reports/decisions.md 미커밋 수정은 반영되며 원본(스테이지·기존 보고서) 무변경 (r1 F04)",
            r_p14.returncode == 0
            and state_p14_before == state_p14_after
            and (repo / "reports" / "gate_report.json").read_text(encoding="utf-8") == '{"stale": true}\n',
            f"rc={r_p14.returncode} same={state_p14_before == state_p14_after} out={r_p14.stdout+r_p14.stderr}",
        )
    finally:
        shutil.rmtree(base, ignore_errors=True)

    # ── P11: Core 언어·도구 중립성 ──
    r11 = subprocess.run(
        [PY, str(ROOT / "harness" / "selftest" / "check_core_agnostic.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    case(
        "P11 Core 언어·도구 중립성(check_core_agnostic.py 위반 0)",
        r11.returncode == 0,
        r11.stdout + r11.stderr,
    )

    passed = sum(1 for _, ok, _ in rows if ok)
    for name, ok, detail in rows:
        mark = "PASS" if ok else "FAIL"
        extra = f" — {detail}" if not ok and detail else ""
        print(f"{mark}  {name}{extra}")
    print(f"\n{passed}/{len(rows)} 통과")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
