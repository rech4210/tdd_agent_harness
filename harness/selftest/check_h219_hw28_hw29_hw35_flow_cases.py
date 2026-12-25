"""WO-H219 셀프테스트: HW-28 (delegate_feedback slice 자동 전달), HW-29 (C6 병렬 재잠금 · C5 예비 사용량 인정), HW-35 (slice_rebase.py).

소비 저장소 호환: 임시 폴더만 사용하며 dev/ · public/ 에 의존하지 않는다.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_h200_close_evidence_cases import msg, rev, usage  # noqa: E402
from check_kpi_cases import PY, events as ledger, make_project  # noqa: E402
from check_step_cases import H3, LOCK, T1, T3, T4, cls, codes, commit, git, put, step, verdict  # noqa: E402

ENV = {**os.environ, "HARNESS_LOCAL_LEDGER": "1"}


def _run(cwd: Path, *args: str, env: dict | None = None) -> tuple[int, str, str]:
    r = subprocess.run([PY, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env or ENV)
    return r.returncode, r.stdout, r.stderr


def _gitp(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def run_cases() -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []

    def case(cid: str, ok: bool, detail: str = "") -> None:
        rows.append((cid, bool(ok), str(detail)[:400]))

    def guarded(cid: str, fn) -> None:
        try:
            fn()
        except Exception as exc:
            case(cid, False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}")

    with tempfile.TemporaryDirectory(prefix="h219-28-29-35-") as tmp:
        base = Path(tmp)

        # ── HW-28: delegate_feedback slice auto-extraction ──
        def t_hw28() -> None:
            p = make_project(base, "r28")
            commit(p, ".gitignore", "reports/\n__pycache__/\n.jobs/\n", "ignore")
            gates_toml = (
                '[harness]\n'
                'adapter = "python"\n'
                'locked = ["tests/**"]\n'
                'feedback_gates = ["G2"]\n\n'
                '[[gate]]\n'
                'id = "G2"\n'
                'name = "unit"\n'
                'cmd = ["python", "-m", "pytest", "-q", "tests"]\n'
            )
            commit(p, "config/gates.toml", gates_toml, "gates")
            slices_toml = (
                '[slice.WO-X]\n'
                'title = "x"\n'
                'files = ["src/x.py"]\n'
                'tests = ["tests/test_x.py"]\n\n'
                '[slice.WO-X.override.G2]\n'
                'cmd = ["python", "-m", "pytest", "-q", "tests/test_x.py"]\n\n'
                '[slice.WO-Y]\n'
                'title = "y"\n'
                'files = ["src/y.py"]\n'
                'tests = ["tests/test_y.py"]\n'
            )
            commit(p, "config/slices.toml", slices_toml, "slices")
            commit(p, "config/roles.toml", '[roles.implementer]\nallow = ["src/**"]\nforbid = ["tests/**"]\n', "roles")
            commit(p, "src/__init__.py", "", "init")
            commit(p, "tests/test_x.py", "from src.x import add\ndef test_x():\n    assert add(1, 2) == 3\n", "tx")
            commit(p, "tests/test_y.py", "from src.y import missing_fn\ndef test_y():\n    assert missing_fn() == 1\n", "ty")
            wo_text = (
                "# WO-X\n\n"
                "```yaml\n"
                "id: WO-X\n"
                "role: implementer\n"
                "slice: WO-X\n"
                "```\n\n"
                "## 2. 읽기\n- `tests/test_x.py`\n\n"
                "## 3. 쓰기\n- `src/x.py`\n"
            )
            commit(p, "work_orders/WO-X.md", wo_text, "wox")
            commit(p, "config/test_lock.json", '{"tests/test_x.py": "a", "tests/test_y.py": "b"}\n', "lock")
            git(p, "tag", "-a", "wox-base", "-m", "base")

            worker_py = base / "worker_x.py"
            worker_py.write_text(
                "from pathlib import Path\n"
                "Path('src/x.py').write_text('def add(a, b): return a + b\\n', encoding='utf-8')\n",
                encoding="utf-8",
            )
            wcmd = f"{shlex.quote(PY)} {shlex.quote(str(worker_py))}" if os.name != "nt" else f'"{PY}" "{worker_py}"'
            job_rec = base / "job_28.json"
            rc, out, err = _run(
                p, "adapters/tools/delegate_feedback.py",
                "--wo", "WO-X", "--base", "wox-base", "--round", "r1",
                "--worker-cmd", wcmd, "--skip-preflight", "--job-record", str(job_rec),
            )
            rec = json.loads(job_rec.read_text(encoding="utf-8")) if job_rec.is_file() else {}
            case("H219-28-01 HW-28 delegate_feedback 지시서 머리말 slice: 자동 전달 → 미구현 WO-Y 옆에서 1회차 PASS",
                 rc == 0 and "FEEDBACK_ITERATIONS=1 RESULT=PASS" in out and rec.get("slice") == "WO-X",
                 f"rc={rc} out={out.strip()} err={err[-200:]} rec_slice={rec.get('slice')}")

            # Explicit --slice override
            job_rec2 = base / "job_28b.json"
            rc2, out2, err2 = _run(
                p, "adapters/tools/delegate_feedback.py",
                "--wo", "WO-X", "--base", "wox-base", "--round", "r2",
                "--slice", "WO-X", "--worker-cmd", wcmd, "--skip-preflight", "--job-record", str(job_rec2),
            )
            case("H219-28-02 HW-28 --slice 명시 인자 동작 유지",
                 rc2 == 0 and "RESULT=PASS" in out2, f"rc={rc2} out={out2.strip()} err={err2[-160:]}")

            # Brief without slice: header (backward compat, uses --write on WO-Z)
            wo_no_slice = "# WO-Z\n\n## 3. 쓰기\n- `src/x.py`\n"
            commit(p, "work_orders/WO-Z.md", wo_no_slice, "woz")
            rc3, out3, err3 = _run(
                p, "adapters/tools/delegate_feedback.py",
                "--wo", "WO-Z", "--base", "wox-base", "--round", "r1",
                "--worker-cmd", wcmd, "--skip-preflight", "--max-iters", "1",
            )
            case("H219-28-03 HW-28 [가드] slice: 없는 지시서도 예외 없이 기존 동작(미구현 WO-Y 로 FAIL)",
                 rc3 == 1 and "RESULT=FAIL" in out3, f"rc={rc3} out={out3.strip()} err={err3[-160:]}")

            # B7: comment-only config/slices.toml + brief slice: WO-01 → must NOT pass --slice WO-01
            p_b7 = make_project(base, "r28b7")
            commit(p_b7, ".gitignore", "reports/\n__pycache__/\n.jobs/\n", "ignore")
            commit(p_b7, "config/gates.toml", gates_toml, "gates")
            commit(p_b7, "config/slices.toml", "# 주석만 있는 기본 slices.toml\n", "empty slices")
            commit(p_b7, "config/roles.toml", '[roles.implementer]\nallow = ["src/**"]\nforbid = ["tests/**"]\n', "roles")
            commit(p_b7, "src/__init__.py", "", "init")
            commit(p_b7, "tests/test_x.py", "from src.x import add\ndef test_x():\n    assert add(1, 2) == 3\n", "tx")
            wo_b7 = (
                "# WO-01\n\n"
                "```yaml\n"
                "id: WO-01\n"
                "role: implementer\n"
                "slice: WO-01\n"
                "```\n\n"
                "## 2. 읽기\n- `tests/test_x.py`\n\n"
                "## 3. 쓰기\n- `src/x.py`\n"
            )
            commit(p_b7, "work_orders/WO-01.md", wo_b7, "wo01")
            commit(p_b7, "config/test_lock.json", '{"tests/test_x.py": "a"}\n', "lock")
            git(p_b7, "tag", "-a", "wo01-base", "-m", "base")
            rc_b7, out_b7, err_b7 = _run(
                p_b7, "adapters/tools/delegate_feedback.py",
                "--wo", "WO-01", "--base", "wo01-base", "--round", "r1",
                "--worker-cmd", wcmd, "--skip-preflight", "--max-iters", "1",
            )
            case("H219-28-04 (r2 B7) 주석만 있는 slices.toml + 머리말 slice: WO-01 → --slice 미전달 · PASS",
                 rc_b7 == 0 and "RESULT=PASS" in out_b7 and "슬라이스 없음" not in err_b7,
                 f"rc={rc_b7} out={out_b7.strip()} err={err_b7[-200:]}")

        guarded("H219-28-01~03", t_hw28)

        # ── HW-29: C6 parallel relock & C5 speculative usage ──
        def t_hw29() -> None:
            p = make_project(base, "r29")
            commit(p, ".gitignore", "reports/runs/\nreports/events.jsonl\n__pycache__/\n", "ignore")
            gates_toml = '[harness]\nadapter = "python"\n\n' + "".join(
                f'[[gate]]\nid = "{g}"\nname = "{g}"\ncmd = ["true"]\n\n' for g in ("G1", "G2", "G6")
            )
            commit(p, "config/gates.toml", gates_toml, "gates")
            slices_toml = (
                '[slice.WO-51]\ntitle = "x"\nfiles = ["src/a.py"]\ntests = ["tests/test_a.py"]\n\n'
                '[slice.WO-52]\ntitle = "y"\nfiles = ["src/b.py"]\ntests = ["tests/test_b.py"]\n'
            )
            commit(p, "config/slices.toml", slices_toml, "slices")
            for rel, txt in (
                ("tests/test_a.py", "def test_a(): assert 1\n"),
                ("tests/test_b.py", "def test_b(): assert 1\n"),
                ("tests/locked_x.py", "def test_l(): assert 1\n"),
                ("src/b.py", "y = 1\n"),
                ("config/test_lock.json", json.dumps({
                    "tests/test_a.py": "ha1",
                    "tests/test_b.py": "hb1",
                    "tests/locked_x.py": "hl1",
                }, indent=2) + "\n"),
            ):
                f = p / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(txt, encoding="utf-8", newline="\n")
            git(p, "add", "-A")
            git(p, "commit", "-qm", "lock")
            impl_sha = commit(p, "src/a.py", "x = 1\n", "impl a")
            base_evs = [cls(), rev(T1, "x"), H3, LOCK, usage(1)]

            # Case 1: WO-52 edits tests/test_b.py and relocks only tests/test_b.py hash
            put(p, base_evs + [verdict(T3, impl_sha)])
            (p / "tests" / "test_b.py").write_text("def test_b(): assert 2\n", encoding="utf-8", newline="\n")
            (p / "config" / "test_lock.json").write_text(json.dumps({
                "tests/test_a.py": "ha1",
                "tests/test_b.py": "hb2",
                "tests/locked_x.py": "hl1",
            }, indent=2) + "\n", encoding="utf-8", newline="\n")
            git(p, "add", "tests/test_b.py", "config/test_lock.json")
            git(p, "commit", "-qm", "relock WO-52")
            rc1, d1, out1 = step(p, "--check", "close")
            ig1 = [str(x) for x in ((d1.get("evidence") or {}).get("c6_ignored") or [])]
            case("H219-29-01 HW-29 C6: 다른 슬라이스 테스트·해당 키만 바뀐 test_lock.json → 통과 · c6_ignored 기록",
                 rc1 == 0 and "C6" not in codes(d1) and any("tests/test_b.py" in x for x in ig1) and any("config/test_lock.json" in x for x in ig1),
                 f"rc={rc1} codes={codes(d1)} msg={msg(d1, 'C6')} ig={ig1}")

            # Case 2 (guard): WO-51 edits its own test & test_lock.json → C6 blocked
            git(p, "reset", "-q", "--hard", impl_sha)
            (p / "tests" / "test_a.py").write_text("def test_a(): assert 9\n", encoding="utf-8", newline="\n")
            (p / "config" / "test_lock.json").write_text(json.dumps({
                "tests/test_a.py": "ha2",
                "tests/test_b.py": "hb1",
                "tests/locked_x.py": "hl1",
            }, indent=2) + "\n", encoding="utf-8", newline="\n")
            git(p, "add", "tests/test_a.py", "config/test_lock.json")
            git(p, "commit", "-qm", "relock WO-51")
            rc2, d2, _ = step(p, "--check", "close")
            case("H219-29-02 HW-29 [가드] C6: 자기 슬라이스 테스트 해시 변경 → C6 차단 유지",
                 rc2 == 1 and "C6" in codes(d2), f"rc={rc2} codes={codes(d2)} msg={msg(d2, 'C6')}")

            # Case 3 (guard): unowned locked file changes & relocks → C6 blocked
            git(p, "reset", "-q", "--hard", impl_sha)
            (p / "tests" / "locked_x.py").write_text("def test_l(): assert 9\n", encoding="utf-8", newline="\n")
            (p / "config" / "test_lock.json").write_text(json.dumps({
                "tests/test_a.py": "ha1",
                "tests/test_b.py": "hb1",
                "tests/locked_x.py": "hl2",
            }, indent=2) + "\n", encoding="utf-8", newline="\n")
            git(p, "add", "tests/locked_x.py", "config/test_lock.json")
            git(p, "commit", "-qm", "relock orphan")
            rc3, d3, _ = step(p, "--check", "close")
            case("H219-29-03 HW-29 [가드] C6: 미소유 잠긴 파일 해시 변경 → C6 차단 유지",
                 rc3 == 1 and "C6" in codes(d3), f"rc={rc3} codes={codes(d3)} msg={msg(d3, 'C6')}")

            # Case B1a (guard): tampered mixed wrapper {"tests/test_a.py": "TAMPERED", "locked": orig}
            git(p, "reset", "-q", "--hard", impl_sha)
            orig_lock = json.loads((p / "config" / "test_lock.json").read_text(encoding="utf-8"))
            tampered_lock = {"tests/test_a.py": "TAMPERED", "locked": orig_lock}
            (p / "config" / "test_lock.json").write_text(
                json.dumps(tampered_lock, indent=2) + "\n", encoding="utf-8", newline="\n"
            )
            git(p, "add", "config/test_lock.json")
            git(p, "commit", "-qm", "tampered mixed lock")
            rc_b1a, d_b1a, _ = step(p, "--check", "close")
            case("H219-29-06 (r2 B1a) C6: 혼합 wrapped test_lock.json → fail-closed C6 차단",
                 rc_b1a == 1 and "C6" in codes(d_b1a),
                 f"rc={rc_b1a} codes={codes(d_b1a)} msg={msg(d_b1a, 'C6')}")

            # Case B1b-1 (guard): empty HEAD:config/test_lock.json wipe → C6 blocked
            git(p, "reset", "-q", "--hard", impl_sha)
            (p / "config" / "test_lock.json").write_text("{}\n", encoding="utf-8", newline="\n")
            git(p, "add", "config/test_lock.json")
            git(p, "commit", "-qm", "empty lock wipe")
            rc_b1b_empty, d_b1b_empty, _ = step(p, "--check", "close")
            case("H219-29-07 (r2 B1b) C6: 빈 HEAD:config/test_lock.json({}) → C6 차단",
                 rc_b1b_empty == 1 and "C6" in codes(d_b1b_empty),
                 f"rc={rc_b1b_empty} codes={codes(d_b1b_empty)} msg={msg(d_b1b_empty, 'C6')}")

            # Case B1b-2 (guard): locked lead-path docs/locked_spec.md edited + dirty working-tree test_lock.json="{}"
            p_b1b = make_project(base, "r29b1b")
            commit(p_b1b, ".gitignore", "reports/runs/\nreports/events.jsonl\n__pycache__/\n", "ignore")
            commit(p_b1b, "config/gates.toml", gates_toml, "gates")
            commit(p_b1b, "config/slices.toml", slices_toml, "slices")
            for rel, txt in (
                ("tests/test_a.py", "def test_a(): assert 1\n"),
                ("tests/test_b.py", "def test_b(): assert 1\n"),
                ("docs/locked_spec.md", "spec v1\n"),
                ("config/test_lock.json", json.dumps({
                    "tests/test_a.py": "ha1",
                    "tests/test_b.py": "hb1",
                    "docs/locked_spec.md": "hs1",
                }, indent=2) + "\n"),
            ):
                f = p_b1b / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(txt, encoding="utf-8", newline="\n")
            git(p_b1b, "add", "-A")
            git(p_b1b, "commit", "-qm", "lock with spec")
            impl_b1b = commit(p_b1b, "src/a.py", "x = 1\n", "impl a")
            put(p_b1b, base_evs + [verdict(T3, impl_b1b)])
            (p_b1b / "docs" / "locked_spec.md").write_text("spec v2 tampered\n", encoding="utf-8", newline="\n")
            git(p_b1b, "add", "docs/locked_spec.md")
            git(p_b1b, "commit", "-qm", "edit locked spec")
            # Dirty working tree lock file to "{}"
            (p_b1b / "config" / "test_lock.json").write_text("{}\n", encoding="utf-8", newline="\n")
            rc_b1b2, d_b1b2, _ = step(p_b1b, "--check", "close")
            case("H219-29-08 (r2 B1b) C6: 잠긴 docs/locked_spec.md 수정 + 작업트리 test_lock.json='{}' → C6 차단",
                 rc_b1b2 == 1 and "C6" in codes(d_b1b2),
                 f"rc={rc_b1b2} codes={codes(d_b1b2)} msg={msg(d_b1b2, 'C6')}")

            # Case 4: C5 speculative usage accepted when final verdict passes
            git(p, "reset", "-q", "--hard", impl_sha)
            spec_evs = [cls(), rev(T1, "x"), H3, LOCK, {**usage(1), "speculative": True}, verdict(T4, impl_sha)]
            put(p, spec_evs)
            rc4, d4, _ = step(p, "--check", "close")
            case("H219-29-04 HW-29 C5: 최종 판정 통과 시 예비(speculative: true) 구현 사용량 인정 → 종료 0",
                 rc4 == 0 and "C5" not in codes(d4), f"rc={rc4} codes={codes(d4)} msg={msg(d4, 'C5')}")

            # Case 5 (guard): speculative usage + failing verdict → still blocked
            put(p, [cls(), rev(T1, "x"), H3, LOCK, {**usage(1), "speculative": True}, verdict(T4, impl_sha, passed=False)])
            rc5, d5, _ = step(p, "--check", "close")
            case("H219-29-05 HW-29 [가드] C5: 예비 사용량 + 실패 판정 → 차단 유지",
                 rc5 == 1 and bool(codes(d5)), f"rc={rc5} codes={codes(d5)}")

        guarded("H219-29-01~05", t_hw29)

        # ── HW-35: harness/slice_rebase.py ──
        def t_hw35() -> None:
            p = make_project(base, "r35")
            commit(p, ".gitignore", "reports/\n__pycache__/\n", "ignore")
            commit(p, "config/gates.toml", '[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\n', "gates")
            l1 = commit(p, "config/test_lock.json", '{"tests/test_x.py": "h1"}\n', "lock1")
            git(p, "tag", "-a", "wo01-base", l1, "-m", "base 1")
            git(p, "checkout", "-qb", "slice-x")
            i1 = commit(p, "src/x.py", "def a(): return 1\n", "impl 1")
            i2 = commit(p, "src/x2.py", "def b(): return 2\n", "impl 2")
            git(p, "checkout", "-q", "main")
            l2 = commit(p, "config/test_lock.json", '{"tests/test_x.py": "h2"}\n', "lock2")
            git(p, "checkout", "-q", "slice-x")

            # dry-run
            rc_d, out_d, err_d = _run(p, "harness/slice_rebase.py", "--wo", "WO-01", "--onto", l2, "--dry-run")
            cur_after_dry = _gitp(p, "rev-parse", "HEAD").stdout.strip()
            tags_after_dry = _gitp(p, "tag", "--list").stdout.split()
            case("H219-35-01 HW-35 slice_rebase --dry-run → 계획 출력 · 상태 불변",
                 rc_d == 0 and cur_after_dry == i2 and "wo01-base-2" not in tags_after_dry and "wo01-base-2" in out_d,
                 f"rc={rc_d} cur={cur_after_dry[:7]} tags={tags_after_dry} out={out_d[:200]} err={err_d[-160:]}")

            # guards: dirty tree, existing tag, missing test_lock.json
            (p / "src" / "x.py").write_text("dirty\n", encoding="utf-8")
            rc_dirty, _, _ = _run(p, "harness/slice_rebase.py", "--wo", "WO-01", "--onto", l2)
            (p / "src" / "x.py").write_text("def a(): return 1\n", encoding="utf-8")
            rc_dup, _, _ = _run(p, "harness/slice_rebase.py", "--wo", "WO-01", "--onto", l2, "--tag", "wo01-base")
            no_lock_sha = _gitp(p, "rev-parse", "HEAD~3").stdout.strip()
            rc_nolock, _, _ = _run(p, "harness/slice_rebase.py", "--wo", "WO-01", "--onto", no_lock_sha)
            case("H219-35-02 HW-35 [가드] dirty 트리 · 중복 태그 · 잠금 없는 onto → 종료 2",
                 rc_dirty == 2 and rc_dup == 2 and rc_nolock == 2,
                 f"dirty={rc_dirty} dup={rc_dup} nolock={rc_nolock}")

            # Real rebase
            rc_r, out_r, err_r = _run(p, "harness/slice_rebase.py", "--wo", "WO-01", "--onto", l2)
            tag_sha = _gitp(p, "rev-parse", "refs/tags/wo01-base-2^{commit}").stdout.strip()
            head_sha = _gitp(p, "rev-parse", "HEAD").stdout.strip()
            anc_ok = _gitp(p, "merge-base", "--is-ancestor", l2, head_sha).returncode == 0
            bt_evs = [e for e in ledger(p) if e.get("kind") == "base_tag" and e.get("wo") == "WO-01" and e.get("tag") == "wo01-base-2"]
            case("H219-35-03 HW-35 slice_rebase 실행 → onto 위 체리픽 · 태그=onto · mark.py base-tag 기록",
                 rc_r == 0 and tag_sha == l2 and head_sha != l2 and anc_ok and (p / "src" / "x2.py").is_file() and bool(bt_evs),
                 f"rc={rc_r} tag={tag_sha[:7]} l2={l2[:7]} head={head_sha[:7]} bt={bt_evs} err={err_r[-200:]}")

            # Conflict rollback
            git(p, "checkout", "-q", "main")
            l3 = commit(p, "src/x.py", "def a(): return 999\n", "conflict on main")
            git(p, "checkout", "-q", "slice-x")
            orig_head = _gitp(p, "rev-parse", "HEAD").stdout.strip()
            rc_c, out_c, err_c = _run(p, "harness/slice_rebase.py", "--wo", "WO-01", "--onto", l3, "--tag", "wo01-base-3")
            after_head = _gitp(p, "rev-parse", "HEAD").stdout.strip()
            has_tag3 = _gitp(p, "rev-parse", "-q", "--verify", "refs/tags/wo01-base-3").returncode == 0
            bt3 = [e for e in ledger(p) if e.get("kind") == "base_tag" and e.get("tag") == "wo01-base-3"]
            case("H219-35-04 HW-35 [가드] 체리픽 충돌 → 원자적 롤백(원래 HEAD · 태그 없음 · 원장 없음 · 종료 1)",
                 rc_c == 1 and after_head == orig_head and not has_tag3 and not bt3,
                 f"rc={rc_c} head_ok={after_head == orig_head} tag3={has_tag3} bt3={bt3} err={err_c[-160:]}")

            # B6: invalid --wo and diverged --from-base → exit 2, HEAD & tags unchanged
            head_before_b6 = _gitp(p, "rev-parse", "HEAD").stdout.strip()
            tags_before_b6 = set(_gitp(p, "tag", "--list").stdout.split())
            rc_badwo, _, err_badwo = _run(p, "harness/slice_rebase.py", "--wo", "BADWO", "--onto", l2, "--tag", "wo01-base-9")
            head_after_badwo = _gitp(p, "rev-parse", "HEAD").stdout.strip()
            tags_after_badwo = set(_gitp(p, "tag", "--list").stdout.split())
            rc_div, _, err_div = _run(p, "harness/slice_rebase.py", "--wo", "WO-01", "--onto", l3, "--from-base", l3, "--tag", "wo01-base-9")
            head_after_div = _gitp(p, "rev-parse", "HEAD").stdout.strip()
            tags_after_div = set(_gitp(p, "tag", "--list").stdout.split())
            case("H219-35-05 (r2 B6) [가드] 잘못된 --wo · 비조상 --from-base → 종료 2 · HEAD/태그 불변",
                 rc_badwo == 2 and rc_div == 2
                 and head_after_badwo == head_before_b6 and tags_after_badwo == tags_before_b6
                 and head_after_div == head_before_b6 and tags_after_div == tags_before_b6,
                 f"badwo={rc_badwo} div={rc_div} err_badwo={err_badwo[-100:]} err_div={err_div[-100:]}")

            # H219-35-06 (U-1): tracked reports/events.jsonl uncommitted lines preserved in ts order without re-sorting existing out-of-order lines
            p_u1 = make_project(base, "r35u1")
            commit(p_u1, ".gitignore", "__pycache__/\n", "ignore")
            commit(p_u1, "config/gates.toml", '[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\n', "gates")
            ev_l1 = (
                '{"ts":"2026-12-22T00:30:00Z","kind":"wo_class","wo":"WO-01","tier":"T2","risk":"low"}\n'
                '{"ts":"2026-12-22T00:25:00Z","kind":"human_note","wo":"WO-01","note":"out-of-order"}\n'
            )
            (p_u1 / "reports").mkdir(exist_ok=True)
            (p_u1 / "reports" / "events.jsonl").write_text(ev_l1, encoding="utf-8", newline="\n")
            (p_u1 / "config" / "test_lock.json").write_text('{"tests/test_x.py": "h1"}\n', encoding="utf-8", newline="\n")
            git(p_u1, "add", "reports/events.jsonl", "config/test_lock.json")
            git(p_u1, "commit", "-qm", "lock1")
            l1_u1 = _gitp(p_u1, "rev-parse", "HEAD").stdout.strip()
            git(p_u1, "tag", "-a", "wo01-base", l1_u1, "-m", "base 1")
            git(p_u1, "checkout", "-qb", "slice-u1")
            commit(p_u1, "src/x.py", "def a(): return 1\n", "impl u1")
            git(p_u1, "checkout", "-q", "main")
            ev_l2_line = '{"ts":"2026-12-22T02:00:00Z","kind":"test_lock","wo":"WO-01","files":1}\n'
            (p_u1 / "reports" / "events.jsonl").write_text(ev_l1 + ev_l2_line, encoding="utf-8", newline="\n")
            (p_u1 / "config" / "test_lock.json").write_text('{"tests/test_x.py": "h2"}\n', encoding="utf-8", newline="\n")
            git(p_u1, "add", "reports/events.jsonl", "config/test_lock.json")
            git(p_u1, "commit", "-qm", "lock2")
            l2_u1 = _gitp(p_u1, "rev-parse", "HEAD").stdout.strip()
            git(p_u1, "checkout", "-q", "slice-u1")
            ev_early = '{"ts":"2026-12-22T00:10:00Z","kind":"human_note","wo":"WO-01","note":"early"}\n'
            ev_review = '{"ts":"2026-12-22T01:00:00Z","kind":"review_run","wo":"WO-01","scope":"tests","contract_defects":0}\n'
            (p_u1 / "reports" / "events.jsonl").write_text(ev_l1 + ev_early + ev_review, encoding="utf-8", newline="\n")
            rc_u1, out_u1, err_u1 = _run(p_u1, "harness/slice_rebase.py", "--wo", "WO-01", "--onto", l2_u1, "--tag", "wo01-base-2")
            evs_u1 = ledger(p_u1)
            def _idx(pred) -> int | None:
                for i, e in enumerate(evs_u1):
                    if pred(e):
                        return i
                return None
            i_0010 = _idx(lambda e: e.get("ts") == "2026-12-22T00:10:00Z" and e.get("note") == "early")
            i_0030 = _idx(lambda e: e.get("ts") == "2026-12-22T00:30:00Z" and e.get("kind") == "wo_class")
            i_0025 = _idx(lambda e: e.get("ts") == "2026-12-22T00:25:00Z" and e.get("note") == "out-of-order")
            i_0100 = _idx(lambda e: e.get("ts") == "2026-12-22T01:00:00Z" and e.get("kind") == "review_run")
            i_0200 = _idx(lambda e: e.get("ts") == "2026-12-22T02:00:00Z" and e.get("kind") == "test_lock")
            last_u1 = evs_u1[-1] if evs_u1 else {}
            i_base_tag = len(evs_u1) - 1 if evs_u1 else None
            ok_u1 = (
                rc_u1 == 0
                and None not in (i_0010, i_0030, i_0025, i_0100, i_0200, i_base_tag)
                and i_0010 < i_0030 < i_0025 < i_0100 < i_0200 < i_base_tag
                and last_u1.get("kind") == "base_tag"
                and last_u1.get("tag") == "wo01-base-2"
            )
            case("H219-35-06 (U-1) 추적된 원장 미커밋 줄 보존 · 시각순 삽입(기존 역순 유지) · base_tag 마지막",
                 ok_u1,
                 f"rc={rc_u1} idxs={(i_0010, i_0030, i_0025, i_0100, i_0200, i_base_tag)} last={last_u1} err={err_u1[-160:]}")

            # H219-35-07 (U-1): conflict rollback restores tracked reports/events.jsonl (with CRLF) byte-for-byte
            p_u1c = make_project(base, "r35u1c")
            commit(p_u1c, ".gitignore", "__pycache__/\n", "ignore")
            commit(p_u1c, "config/gates.toml", '[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\n', "gates")
            ev_c1 = '{"ts":"2026-12-22T00:30:00Z","kind":"wo_class","wo":"WO-01","tier":"T2","risk":"low"}\n'
            (p_u1c / "reports").mkdir(exist_ok=True)
            (p_u1c / "reports" / "events.jsonl").write_text(ev_c1, encoding="utf-8", newline="\n")
            (p_u1c / "config" / "test_lock.json").write_text('{"tests/test_x.py": "h1"}\n', encoding="utf-8", newline="\n")
            (p_u1c / "src").mkdir(exist_ok=True)
            (p_u1c / "src" / "x.py").write_text("def a(): return 0\n", encoding="utf-8", newline="\n")
            git(p_u1c, "add", "reports/events.jsonl", "config/test_lock.json", "src/x.py")
            git(p_u1c, "commit", "-qm", "lock1")
            l1_c = _gitp(p_u1c, "rev-parse", "HEAD").stdout.strip()
            git(p_u1c, "tag", "-a", "wo01-base", l1_c, "-m", "base 1")
            git(p_u1c, "checkout", "-qb", "slice-u1c")
            commit(p_u1c, "src/x.py", "def a(): return 1\n", "impl conflict")
            git(p_u1c, "checkout", "-q", "main")
            (p_u1c / "reports" / "events.jsonl").write_text(
                ev_c1 + '{"ts":"2026-12-22T02:00:00Z","kind":"test_lock","wo":"WO-01","files":1}\n',
                encoding="utf-8", newline="\n",
            )
            (p_u1c / "config" / "test_lock.json").write_text('{"tests/test_x.py": "h2"}\n', encoding="utf-8", newline="\n")
            (p_u1c / "src" / "x.py").write_text("def a(): return 999\n", encoding="utf-8", newline="\n")
            git(p_u1c, "add", "reports/events.jsonl", "config/test_lock.json", "src/x.py")
            git(p_u1c, "commit", "-qm", "main conflict")
            l2_c = _gitp(p_u1c, "rev-parse", "HEAD").stdout.strip()
            git(p_u1c, "checkout", "-q", "slice-u1c")
            ev_uncommitted_bytes = (
                ev_c1.replace("\n", "\r\n")
                + '{"ts":"2026-12-22T01:00:00Z","kind":"human_note","wo":"WO-01","note":"keep-me-1"}\r\n'
                + '{"ts":"2026-12-22T01:05:00Z","kind":"human_note","wo":"WO-01","note":"keep-me-2"}\r\n'
            ).encode("utf-8")
            (p_u1c / "reports" / "events.jsonl").write_bytes(ev_uncommitted_bytes)
            before_bytes = (p_u1c / "reports" / "events.jsonl").read_bytes()
            rc_u1c, out_u1c, err_u1c = _run(p_u1c, "harness/slice_rebase.py", "--wo", "WO-01", "--onto", l2_c, "--tag", "wo01-base-2")
            after_bytes = (p_u1c / "reports" / "events.jsonl").read_bytes()
            case("H219-35-07 (U-1) [가드] 체리픽 충돌 롤백 → 추적된 원장(CRLF 포함) 바이트 단위 원본 복원",
                 rc_u1c == 1 and after_bytes == before_bytes,
                 f"rc={rc_u1c} bytes_eq={after_bytes == before_bytes} before={before_bytes!r} after={after_bytes!r} err={err_u1c[-120:]}")

            # H219-35-08 (r2 Blocking #1): --worktree pointing to a subdirectory inside the repo must still preserve repo-root reports/events.jsonl
            p_sub = make_project(base, "r35u1sub")
            commit(p_sub, ".gitignore", "__pycache__/\n", "ignore")
            commit(p_sub, "config/gates.toml", '[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\n', "gates")
            ev_s1 = '{"ts":"2026-12-22T00:30:00Z","kind":"wo_class","wo":"WO-01","tier":"T2","risk":"low"}\n'
            (p_sub / "reports").mkdir(exist_ok=True)
            (p_sub / "reports" / "events.jsonl").write_text(ev_s1, encoding="utf-8", newline="\n")
            (p_sub / "config" / "test_lock.json").write_text('{"tests/test_x.py": "h1"}\n', encoding="utf-8", newline="\n")
            (p_sub / "src").mkdir(exist_ok=True)
            (p_sub / "src" / "x.py").write_text("def a(): return 0\n", encoding="utf-8", newline="\n")
            git(p_sub, "add", "reports/events.jsonl", "config/test_lock.json", "src/x.py")
            git(p_sub, "commit", "-qm", "lock1")
            l1_s = _gitp(p_sub, "rev-parse", "HEAD").stdout.strip()
            git(p_sub, "tag", "-a", "wo01-base", l1_s, "-m", "base 1")
            git(p_sub, "checkout", "-qb", "slice-u1sub")
            commit(p_sub, "src/x.py", "def a(): return 1\n", "impl sub")
            git(p_sub, "checkout", "-q", "main")
            (p_sub / "reports" / "events.jsonl").write_text(
                ev_s1 + '{"ts":"2026-12-22T02:00:00Z","kind":"test_lock","wo":"WO-01","files":1}\n',
                encoding="utf-8", newline="\n",
            )
            (p_sub / "config" / "test_lock.json").write_text('{"tests/test_x.py": "h2"}\n', encoding="utf-8", newline="\n")
            git(p_sub, "add", "reports/events.jsonl", "config/test_lock.json")
            git(p_sub, "commit", "-qm", "lock2")
            l2_s = _gitp(p_sub, "rev-parse", "HEAD").stdout.strip()
            git(p_sub, "checkout", "-q", "slice-u1sub")
            ev_sub_keep = '{"ts":"2026-12-22T01:00:00Z","kind":"human_note","wo":"WO-01","note":"subdir-keep"}\n'
            (p_sub / "reports" / "events.jsonl").write_text(ev_s1 + ev_sub_keep, encoding="utf-8", newline="\n")
            rc_sub, _, err_sub = _run(
                p_sub, "harness/slice_rebase.py",
                "--wo", "WO-01", "--onto", l2_s, "--tag", "wo01-base-3",
                "--worktree", str(p_sub / "src"),
            )
            evs_sub_txt = (p_sub / "reports" / "events.jsonl").read_text(encoding="utf-8", errors="replace")
            case("H219-35-08 (r2 B1) --worktree 하위 디렉터리 지정 시에도 루트 원장 미커밋 줄 보존",
                 rc_sub == 0 and '"note":"subdir-keep"' in evs_sub_txt,
                 f"rc={rc_sub} evs={evs_sub_txt!r} err={err_sub[-160:]}")

            # H219-35-09 (r2 Blocking #2): post-rebase committed reports/events.jsonl without trailing newline + 0 missing lines
            p_nl = make_project(base, "r35u1nl")
            commit(p_nl, ".gitignore", "__pycache__/\n", "ignore")
            commit(p_nl, "config/gates.toml", '[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\n', "gates")
            ev_nl1 = b'{"ts":"2026-12-22T00:30:00Z","kind":"wo_class","wo":"WO-01"}\n'
            (p_nl / "reports").mkdir(exist_ok=True)
            (p_nl / "reports" / "events.jsonl").write_bytes(ev_nl1)
            (p_nl / "config" / "test_lock.json").write_text('{"tests/test_x.py": "h1"}\n', encoding="utf-8", newline="\n")
            git(p_nl, "add", "reports/events.jsonl", "config/test_lock.json")
            git(p_nl, "commit", "-qm", "lock1")
            l1_nl = _gitp(p_nl, "rev-parse", "HEAD").stdout.strip()
            git(p_nl, "tag", "-a", "wo01-base", l1_nl, "-m", "base 1")
            git(p_nl, "checkout", "-qb", "slice-u1nl")
            commit(p_nl, "src/x.py", "def a(): return 1\n", "impl nl")
            git(p_nl, "checkout", "-q", "main")
            ev_nl2 = b'{"ts":"2026-12-22T00:30:00Z","kind":"wo_class","wo":"WO-01"}\n{"ts":"2026-12-22T02:00:00Z","kind":"test_lock","wo":"WO-01"}'
            (p_nl / "reports" / "events.jsonl").write_bytes(ev_nl2)
            (p_nl / "config" / "test_lock.json").write_text('{"tests/test_x.py": "h2"}\n', encoding="utf-8", newline="\n")
            git(p_nl, "add", "reports/events.jsonl", "config/test_lock.json")
            git(p_nl, "commit", "-qm", "lock2 no trailing nl")
            l2_nl = _gitp(p_nl, "rev-parse", "HEAD").stdout.strip()
            git(p_nl, "checkout", "-q", "slice-u1nl")
            rc_nl, _, err_nl = _run(p_nl, "harness/slice_rebase.py", "--wo", "WO-01", "--onto", l2_nl, "--tag", "wo01-base-2")
            raw_nl_after = (p_nl / "reports" / "events.jsonl").read_text(encoding="utf-8", errors="replace")
            parse_err = ""
            parsed_nl = []
            for ln in raw_nl_after.splitlines():
                if ln.strip():
                    try:
                        parsed_nl.append(json.loads(ln))
                    except Exception as exc:
                        parse_err = f"{type(exc).__name__}: {exc} on {ln!r}"
                        break
            case("H219-35-09 (r2 B2) 개행 없는 원장 + 누락 0줄 → base_tag 연결 시 JSON 줄 분리 유지",
                 rc_nl == 0 and not parse_err and any(e.get("kind") == "base_tag" for e in parsed_nl),
                 f"rc={rc_nl} parse_err={parse_err} raw={raw_nl_after!r} err={err_nl[-120:]}")

            # H219-35-10 (r2 Blocking #3): OSError launching mark.py triggers full rollback (HEAD, tag deleted, ledger byte-exact)
            p_os = make_project(base, "r35u1os")
            commit(p_os, ".gitignore", "__pycache__/\n", "ignore")
            commit(p_os, "config/gates.toml", '[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\n', "gates")
            ev_os1 = '{"ts":"2026-12-22T00:30:00Z","kind":"wo_class","wo":"WO-01"}\n'
            (p_os / "reports").mkdir(exist_ok=True)
            (p_os / "reports" / "events.jsonl").write_text(ev_os1, encoding="utf-8", newline="\n")
            (p_os / "config" / "test_lock.json").write_text('{"tests/test_x.py": "h1"}\n', encoding="utf-8", newline="\n")
            git(p_os, "add", "reports/events.jsonl", "config/test_lock.json")
            git(p_os, "commit", "-qm", "lock1")
            l1_os = _gitp(p_os, "rev-parse", "HEAD").stdout.strip()
            git(p_os, "tag", "-a", "wo01-base", l1_os, "-m", "base 1")
            git(p_os, "checkout", "-qb", "slice-u1os")
            orig_head_os = commit(p_os, "src/x.py", "def a(): return 1\n", "impl os")
            git(p_os, "checkout", "-q", "main")
            (p_os / "reports" / "events.jsonl").write_text(
                ev_os1 + '{"ts":"2026-12-22T02:00:00Z","kind":"test_lock","wo":"WO-01"}\n',
                encoding="utf-8", newline="\n",
            )
            (p_os / "config" / "test_lock.json").write_text('{"tests/test_x.py": "h2"}\n', encoding="utf-8", newline="\n")
            git(p_os, "add", "reports/events.jsonl", "config/test_lock.json")
            git(p_os, "commit", "-qm", "lock2")
            l2_os = _gitp(p_os, "rev-parse", "HEAD").stdout.strip()
            git(p_os, "checkout", "-q", "slice-u1os")
            before_os_bytes = (
                ev_os1 + '{"ts":"2026-12-22T01:00:00Z","kind":"human_note","wo":"WO-01","note":"os-keep"}\r\n'
            ).encode("utf-8")
            (p_os / "reports" / "events.jsonl").write_bytes(before_os_bytes)
            sim_code = (
                "import sys, subprocess\n"
                f"sys.path.insert(0, {str(p_os / 'harness')!r})\n"
                "import slice_rebase as sr\n"
                "real_run = subprocess.run\n"
                "def fake_run(cmd, *a, **kw):\n"
                "    if isinstance(cmd, (list, tuple)) and any('mark.py' in str(x) for x in cmd):\n"
                "        raise OSError('exec fail')\n"
                "    return real_run(cmd, *a, **kw)\n"
                "sr.subprocess.run = fake_run\n"
                f"raise SystemExit(sr.main(['--wo', 'WO-01', '--onto', {l2_os!r}, '--tag', 'wo01-base-2']))\n"
            )
            rc_os, _, err_os = _run(p_os, "-c", sim_code)
            after_head_os = _gitp(p_os, "rev-parse", "HEAD").stdout.strip()
            has_tag_os = _gitp(p_os, "rev-parse", "-q", "--verify", "refs/tags/wo01-base-2").returncode == 0
            after_os_bytes = (p_os / "reports" / "events.jsonl").read_bytes()
            case("H219-35-10 (r2 B3) [가드] mark.py 실행 OSError → HEAD/태그/원장(바이트) 완전 롤백",
                 rc_os == 1 and after_head_os == orig_head_os and not has_tag_os and after_os_bytes == before_os_bytes,
                 f"rc={rc_os} head_ok={after_head_os == orig_head_os} has_tag={has_tag_os} bytes_eq={after_os_bytes == before_os_bytes} err={err_os[-160:]}")

        guarded("H219-35-01~10", t_hw35)

        # ── HW-36: C6 other slice specs & work orders ignored, own/PRODUCT.md/gates.toml/unknown blocked ──
        def t_hw36() -> None:
            p = make_project(base, "r36")
            commit(p, ".gitignore", "reports/runs/\nreports/events.jsonl\n__pycache__/\n", "ignore")
            gates_toml = '[harness]\nadapter = "python"\n\n' + "".join(
                f'[[gate]]\nid = "{g}"\nname = "{g}"\ncmd = ["true"]\n\n' for g in ("G1", "G2", "G6")
            )
            commit(p, "config/gates.toml", gates_toml, "gates")
            slices_toml = (
                '[slice.WO-51]\nwo = "WO-51"\ntitle = "a"\nfiles = ["src/a.py"]\ntests = ["tests/test_a.py"]\n\n'
                '[slice.WO-52]\nwo = "W-B"\ntitle = "b"\nfiles = ["src/b.py"]\ntests = ["tests/test_b.py"]\n'
                'specs = ["specs/custom-b/**"]\nwork_order = "work_orders/custom-b.md"\n\n'
                '[slice.WO-53]\nwo = "WO-51"\ntitle = "collide"\nfiles = ["src/c.py"]\ntests = ["tests/test_c.py"]\n\n'
                '[slice.WO-54]\nwo = ""\ntitle = "empty"\nfiles = ["src/d.py"]\ntests = ["tests/test_d.py"]\n'
            )
            commit(p, "config/slices.toml", slices_toml, "slices")
            init_files = {
                "tests/test_a.py": "def test_a(): assert 1\n",
                "tests/test_b.py": "def test_b(): assert 1\n",
                "specs/WO-51/spec.md": "spec a\n",
                "work_orders/WO-51.md": "wo a\n",
                "specs/WO-52/spec.md": "spec b1\n",
                "specs/W-B/spec.md": "spec b2\n",
                "specs/custom-b/detail.md": "spec b3\n",
                "work_orders/WO-52.md": "wo b1\n",
                "work_orders/W-B.md": "wo b2\n",
                "work_orders/custom-b.md": "wo b3\n",
                "docs/PRODUCT.md": "# product\n",
                "docs/unknown_locked.md": "unk\n",
                "config/test_lock.json": json.dumps({
                    "tests/test_a.py": "ha1",
                    "tests/test_b.py": "hb1",
                    "specs/WO-51/spec.md": "sa1",
                    "specs/WO-52/spec.md": "sb1",
                    "specs/W-B/spec.md": "sb2",
                    "specs/custom-b/detail.md": "sb3",
                    "work_orders/W-B.md": "wb2",
                    "work_orders/custom-b.md": "wb3",
                    "docs/unknown_locked.md": "ul1",
                }, indent=2) + "\n",
            }
            for rel, txt in init_files.items():
                f = p / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(txt, encoding="utf-8", newline="\n")
            git(p, "add", "-A")
            git(p, "commit", "-qm", "init lock")
            impl_sha = commit(p, "src/a.py", "x = 1\n", "impl a")
            base_evs = [cls(), rev(T1, "x"), H3, LOCK, usage(1)]
            put(p, base_evs + [verdict(T3, impl_sha)])

            # 1) Other slice spec & work_order edits + relock keys -> allowed
            for rel in ("specs/WO-52/spec.md", "specs/W-B/spec.md", "specs/custom-b/detail.md",
                        "work_orders/WO-52.md", "work_orders/W-B.md", "work_orders/custom-b.md"):
                (p / rel).write_text("updated\n", encoding="utf-8", newline="\n")
            lk_ok = json.loads((p / "config" / "test_lock.json").read_text(encoding="utf-8"))
            for k in ("specs/WO-52/spec.md", "specs/W-B/spec.md", "specs/custom-b/detail.md",
                      "work_orders/W-B.md", "work_orders/custom-b.md"):
                lk_ok[k] = "new-" + k
            (p / "config" / "test_lock.json").write_text(json.dumps(lk_ok, indent=2) + "\n", encoding="utf-8", newline="\n")
            git(p, "add", "-A")
            git(p, "commit", "-qm", "other slice spec/wo relock")
            rc1, d1, _ = step(p, "--check", "close")
            ig1 = [str(x) for x in ((d1.get("evidence") or {}).get("c6_ignored") or [])]
            case("H219-36-01 HW-36 C6: 다른 슬라이스 명세·지시서(관례+명시) 및 relock 키 → 통과",
                 rc1 == 0 and "C6" not in codes(d1) and "config/test_lock.json" in ig1 and "specs/custom-b/detail.md" in ig1,
                 f"rc={rc1} codes={codes(d1)} msg={msg(d1, 'C6')} ig={ig1}")

            # 2) Own slice spec blocked even when WO-53 collides wo="WO-51"
            git(p, "reset", "-q", "--hard", impl_sha)
            (p / "specs" / "WO-51" / "spec.md").write_text("changed own\n", encoding="utf-8", newline="\n")
            git(p, "add", "specs/WO-51/spec.md")
            git(p, "commit", "-qm", "own spec")
            rc2, d2, _ = step(p, "--check", "close")
            case("H219-36-02 HW-36 [가드] C6: 자기 슬라이스 spec 변경(충돌 wo 있어도) → 차단",
                 rc2 == 1 and "C6" in codes(d2), f"rc={rc2} codes={codes(d2)} msg={msg(d2, 'C6')}")

            # 3) Own slice spec relock key blocked
            git(p, "reset", "-q", "--hard", impl_sha)
            lk_own = json.loads((p / "config" / "test_lock.json").read_text(encoding="utf-8"))
            lk_own["specs/WO-51/spec.md"] = "sa2"
            (p / "config" / "test_lock.json").write_text(json.dumps(lk_own, indent=2) + "\n", encoding="utf-8", newline="\n")
            git(p, "add", "config/test_lock.json")
            git(p, "commit", "-qm", "own spec relock")
            rc3, d3, _ = step(p, "--check", "close")
            case("H219-36-03 HW-36 [가드] C6: 자기 슬라이스 spec relock 키 변경 → 차단",
                 rc3 == 1 and "C6" in codes(d3), f"rc={rc3} codes={codes(d3)} msg={msg(d3, 'C6')}")

            # 4) Own slice work_order blocked
            git(p, "reset", "-q", "--hard", impl_sha)
            (p / "work_orders" / "WO-51.md").write_text("changed wo\n", encoding="utf-8", newline="\n")
            git(p, "add", "work_orders/WO-51.md")
            git(p, "commit", "-qm", "own wo")
            rc4, d4, _ = step(p, "--check", "close")
            case("H219-36-04 HW-36 [가드] C6: 자기 슬라이스 work_order 변경 → 차단",
                 rc4 == 1 and "C6" in codes(d4), f"rc={rc4} codes={codes(d4)} msg={msg(d4, 'C6')}")

            # 5) docs/PRODUCT.md blocked even when unlocked
            git(p, "reset", "-q", "--hard", impl_sha)
            (p / "docs" / "PRODUCT.md").write_text("# changed product\n", encoding="utf-8", newline="\n")
            git(p, "add", "docs/PRODUCT.md")
            git(p, "commit", "-qm", "product md")
            rc5, d5, _ = step(p, "--check", "close")
            case("H219-36-05 HW-36 [가드] C6: docs/PRODUCT.md 변경(미잠금이어도) → 차단",
                 rc5 == 1 and "C6" in codes(d5), f"rc={rc5} codes={codes(d5)} msg={msg(d5, 'C6')}")

            # 6) config/gates.toml & unknown locked target still blocked
            git(p, "reset", "-q", "--hard", impl_sha)
            (p / "docs" / "unknown_locked.md").write_text("tamper\n", encoding="utf-8", newline="\n")
            git(p, "add", "docs/unknown_locked.md")
            git(p, "commit", "-qm", "unknown locked")
            rc6, d6, _ = step(p, "--check", "close")
            git(p, "reset", "-q", "--hard", impl_sha)
            (p / "config" / "gates.toml").write_text(gates_toml + "# edit\n", encoding="utf-8", newline="\n")
            git(p, "add", "config/gates.toml")
            git(p, "commit", "-qm", "gates edit")
            rc7, d7, _ = step(p, "--check", "close")
            case("H219-36-06 HW-36 [가드] C6: 미소유 잠긴 대상 · config/gates.toml 변경 → 차단",
                 rc6 == 1 and "C6" in codes(d6) and rc7 == 1 and "C6" in codes(d7),
                 f"unk=({rc6},{codes(d6)}) gates=({rc7},{codes(d7)})")

        guarded("H219-36-01~06", t_hw36)

    return rows


def main() -> int:
    rows = run_cases()
    bad = 0
    for cid, ok, detail in rows:
        print(f"{'PASS' if ok else 'FAIL'} {cid}" + (f" :: {detail}" if not ok else ""))
        if not ok:
            bad += 1
    print(f"\n합계 {len(rows) - bad}/{len(rows)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
