"""Group B selftest: Item 5 (run-review.md) + Item 7 (flow.py spot + union unreviewed indicator).

Runs offline with a fake adapters/tools/review_run.py (never invokes external LLMs).
Usage: python tests/selftest/check_adhoc_spot_cases.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import events, git, make_project  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]

FAKE_REVIEW = r"""
import json, os, sys
from pathlib import Path
a = sys.argv
out = a[a.index("--out") + 1]
ask_path = a[a.index("--prompt-file") + 1]
ask = Path(ask_path).read_text(encoding="utf-8")
log_file = os.environ.get("FAKE_SPOT_LOG")
if log_file:
    p = Path(log_file)
    cur = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []
    cur.append({"args": a, "ask": ask, "out": out})
    p.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
fail_chunk = os.environ.get("FAKE_SPOT_FAIL_CHUNK", "")
if fail_chunk and f"-c{fail_chunk}of" in Path(out).name:
    sys.exit(1)
mode = os.environ.get("FAKE_SPOT_VERDICT", "PASS")
if mode == "REVISE":
    body = "| 번호 | 등급 | 내용 | 언제까지 |\n| 1 | 수정 | Korean text replaced with ? | 합치기 전 |\n\n판정: REVISE\n"
elif mode == "REVISE_WITH_NOTE":
    body = (
        "| 번호 | 등급 | 내용 | 언제까지 |\n"
        "| 1 | 수정 | Real defect here | 합치기 전 |\n"
        "| 2 | 기록 | Pre-existing note to check | 실제로 쓰기 전 |\n\n판정: REVISE\n"
    )
else:
    body = "확인 이상 없음\n\n판정: PASS\n"
Path(out).write_text(body, encoding="utf-8")
st = {"verdict": "REVISE" if mode.startswith("REVISE") else mode, "session_id": f"sess-{Path(out).stem}", "seconds": 4.2, "finished_at": "2027-01-01T00:00:00Z"}
if os.environ.get("FAKE_SPOT_HEAD_DRIFT"):
    st["head_sha"] = "0" * 40
elif os.environ.get("FAKE_SPOT_HEAD_DIRTY"):
    st["head_dirty"] = True
Path(out + ".status.json").write_text(json.dumps(st), encoding="utf-8")
"""


def _write(repo: Path, rel: str, text: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    failed = 0

    def check(name: str, ok: bool, detail: object = "") -> None:
        nonlocal failed
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f" — {str(detail)[-1500:]}"))

    # Item 5 check on repository template
    tmpl = (ROOT / "templates" / "run-review.md").read_text(encoding="utf-8")
    check(
        "I5 templates/run-review.md contains deliverable, next-action & optional untested-path bullets",
        "사용자가 받는 결과물(PDF·ZIP·내보내기 파일 등)은 직접 열어서 안의 내용을 확인한다." in tmpl
        and "실패하거나 필요한 것이 없을 때 사용자가 다음에 무엇을 할지 알려 주는지 확인한다." in tmpl
        and "환경이나 시간 제약으로 직접 돌려 보지 못한 중요 경로가 있으면 짧게 적는다." in tmpl
        and "못 해 본 것:" not in tmpl,
        tmpl,
    )

    with tempfile.TemporaryDirectory(prefix="adhoc-spot-", ignore_cleanup_errors=True) as td:
        base = Path(td).resolve()
        live = base / "_live"
        live.mkdir()
        home = base / "home"
        home.mkdir()
        repo = make_project(base, "proj")
        (repo / "templates").mkdir(parents=True, exist_ok=True)
        (repo / "templates/run-review.md").write_bytes((ROOT / "templates/run-review.md").read_bytes())
        (repo / "adapters/tools/review_run.py").write_text(FAKE_REVIEW, encoding="utf-8")
        (repo / "config/gates.toml").write_text('[harness]\nadapter = "python"\nflow = "build_first"\n', encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "setup")
        base_sha = git(repo, "rev-parse", "HEAD")

        # Low-risk alphabetically-first UI files + high-risk file later alphabetically
        _write(repo, "a_ui/page1.html", "".join(f"<div>{i}</div>\n" for i in range(18)))
        _write(repo, "a_ui/page2.js", "".join(f"export const p{i} = {i};\n" for i in range(18)))
        _write(repo, "a_ui/page3.ts", "".join(f"export const q{i}: number = {i};\n" for i in range(18)))
        _write(repo, "a_ui/page4.tsx", "".join(f"export const C{i} = () => null;\n" for i in range(18)))
        _write(repo, "src/bot_defense.py", "".join(f"def check_{i}(origin): return origin == 'ok'\n" for i in range(18)))
        # Test file should go to reference list only
        _write(repo, "tests/unit/test_bot_defense.py", "def test_bot():\n    assert True\n")
        # Excluded harness / agent / data / vendor / lockfile / doc / style / image files
        _write(repo, "harness/extra_tool.py", "x = 1\n")
        _write(repo, "adapters/extra/mod.py", "x = 1\n")
        _write(repo, "templates/extra.md", "# tpl\n")
        _write(repo, "config/extra.toml", "k = 1\n")
        _write(repo, ".agents/skills/demo/SKILL.md", "skill\n")
        _write(repo, ".claude/skills/demo/SKILL.md", "skill\n")
        _write(repo, "AGENTS.md", "agents\n")
        _write(repo, "CLAUDE.md", "claude\n")
        _write(repo, "data/items.json", "{\n" + "".join(f'  "k{i}": {i},\n' for i in range(401)) + '  "end": true\n}\n')
        _write(repo, "data/log.jsonl", '{"a": 1}\n')
        _write(repo, "vendor/lib.js", "export const v = 1;\n")
        _write(repo, "package-lock.json", "{}\n")
        _write(repo, "uv.lock", "version = 1\n")
        _write(repo, "README.md", "# Readme\n")
        _write(repo, "a_ui/style.css", "body { color: red; }\n")
        (repo / "assets").mkdir(parents=True, exist_ok=True)
        (repo / "assets/logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        _write(repo, "docs/guide.md", "guide\n")
        _write(repo, "specs/01.md", "spec\n")
        _write(repo, "reports/note.txt", "ledger\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "feat: add bot defense honeypot and UI pages")
        head_sha = git(repo, "rev-parse", "HEAD")
        spot_log = base / "spot_log.json"

        def run(tool: str, *args: str, lang: str | None = None, cwd: Path | None = None, **extra_env: str) -> tuple[int, str, str]:
            e = dict(os.environ)
            e["HOME"] = str(home)
            e["USERPROFILE"] = str(home)
            e["HARNESS_LIVE_DIR"] = str(live)
            e["HARNESS_LIVE_DISABLE"] = "1"
            e["PYTHONDONTWRITEBYTECODE"] = "1"
            e["PYTHONUTF8"] = "1"
            if lang is None:
                e.pop("HARNESS_LANG", None)
            else:
                e["HARNESS_LANG"] = lang
            e.update(extra_env)
            p = subprocess.run(
                [sys.executable, "-B", str(repo / f"harness/{tool}.py"), *args],
                cwd=cwd or repo, capture_output=True, text=True, encoding="utf-8", env=e, timeout=60,
            )
            return p.returncode, p.stdout, p.stderr

        # S01: Exclusion of harness/adapters/templates/config/.agents/.claude/json/jsonl/vendor/lockfiles + test separation
        rc, out, err = run("flow", "spot", "--range", f"{base_sha}..{head_sha}", "--dry-run", "--max-chunk-lines", "18")
        sel_sec = out.split("참고용 시험 파일")[0]
        check(
            "S01 dry-run excludes harness/agent/large-json/jsonl/vendor/lockfiles and puts bot_defense.py in Chunk 1",
            rc == 0
            and not spot_log.exists()
            and "src/bot_defense.py" in sel_sec
            and "harness/extra_tool.py" not in sel_sec
            and "adapters/extra/mod.py" not in sel_sec
            and "data/items.json" not in sel_sec
            and "data/items.json" in out
            and "400줄 초과" in out
            and "data/log.jsonl" not in sel_sec
            and "vendor/lib.js" not in sel_sec
            and "package-lock.json" not in sel_sec
            and "uv.lock" not in sel_sec
            and "AGENTS.md" not in sel_sec
            and "tests/unit/test_bot_defense.py" not in sel_sec
            and "tests/unit/test_bot_defense.py" in out
            and "묶음 1/5:" in out
            and "src/bot_defense.py" in out.split("묶음 1/5:")[1].splitlines()[0],
            out + err,
        )

        # S02: Default 3-chunk cap + "아직 안 봄" notice
        check(
            "S02 default max-chunks=3 caps at 3 chunks and reports deferred files",
            "검토 묶음 계획 (실행 3 / 전체 5):" in out
            and "아직 안 봄 (한도 초과 2묶음 · 파일 2개" in out
            and "--max-chunks 5 또는 --all-chunks" in out,
            out,
        )

        # S03: --include-harness restores harness/adapters files
        rc_ih, out_ih, err_ih = run("flow", "spot", "--range", f"{base_sha}..{head_sha}", "--dry-run", "--include-harness", "--all-chunks")
        check(
            "S03 --include-harness includes harness/extra_tool.py and --all-chunks disables cap",
            rc_ih == 0 and "harness/extra_tool.py" in out_ih.split("참고용 시험")[0] and "아직 안 봄" not in out_ih,
            out_ih + err_ih,
        )

        # S04: English output & help contains zero Hangul
        rc_en, out_en, err_en = run("flow", "spot", "--since", base_sha, "--dry-run", "--max-chunk-lines", "18", "--lang", "en")
        check(
            "S04 --since --lang en produces English plan with zero Hangul",
            rc_en == 0
            and "Selected product files (risk-first):" in out_en
            and "Reference test files (not chunked):" in out_en
            and "Not yet reviewed" in out_en
            and not re.search(r"[\uac00-\ud7a3]", out_en),
            out_en + err_en,
        )
        rc_help, out_help, err_help = run("flow", "spot", "--lang", "en", "--help")
        check(
            "S05 flow.py spot --lang en --help has zero Hangul",
            rc_help == 0 and not re.search(r"[\uac00-\ud7a3]", out_help) and "Output language" in out_help,
            out_help + err_help,
        )

        # S06: --base / --head invalid cases
        rc_bad, _, err_bad = run("flow", "spot", "--lang", "en")
        check("S06 spot with no range fails with exit 2", rc_bad == 2 and "range is required" in err_bad, err_bad)

        # S07: Normal run calls review_run.py --probe for 3 capped chunks, embeds commit msg + note + ref test, marks partial=True
        rc_run, out_run, err_run = run(
            "flow", "spot", "--base", base_sha, "--head", head_sha,
            "--max-chunk-lines", "18", "--note", "1월 1일 함정 방어 점검",
            FAKE_SPOT_LOG=str(spot_log), FAKE_SPOT_VERDICT="REVISE",
        )
        calls = json.loads(spot_log.read_text(encoding="utf-8"))
        evs = [e for e in events(repo) if e.get("kind") == "review_run" and e.get("scope") == "spot"]
        kept = sorted((repo / "reports/review").glob("spot-*.md"))
        check(
            "S07 partial spot runs 3 chunks, passes commit msg/note/ref test, logs partial=True",
            rc_run == 10
            and len(calls) == 3
            and all("--probe" in c["args"] for c in calls)
            and all("feat: add bot defense honeypot and UI pages" in c["ask"] for c in calls)
            and all("1월 1일 함정 방어 점검" in c["ask"] for c in calls)
            and all("tests/unit/test_bot_defense.py" in c["ask"] for c in calls)
            and len(evs) == 3
            and all(e.get("partial") is True and len(e.get("unreviewed_files") or []) == 2 for e in evs)
            and all(e.get("tests_run") == "probe" for e in evs)
            and all("선행 정적·전체 시험 통과를 가정하지 않는다" in c["ask"] for c in calls)
            and len(kept) == 3
            and "아직 안 봄: 2묶음" in out_run,
            (rc_run, out_run, err_run, evs),
        )

        # S08: Union unreviewed_summary keeps deferred files from partial spot visible AND keeps older uncovered gaps!
        _write(repo, "config/slices.toml", '[slice.WO-01]\nwo = "WO-01"\n')
        _write(repo, "docs/PRODUCT.md", "# Demo\n\n상태: 초안\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "register slice")
        reg_sha = git(repo, "rev-parse", "HEAD")

        # Partial spot left 2 deferred product files -> step.py must report them as unreviewed!
        rc_st_part, out_st_part, _ = run("step", "--slice", "WO-01")
        check(
            "S08a partial spot leaves deferred files counted in unreviewed_summary",
            rc_st_part == 0 and "실행 파일 2개" in out_st_part,
            out_st_part,
        )

        # Now add an unreviewed gap commit, THEN a second commit reviewed by a narrow spot run:
        # The older gap commit MUST remain counted (does not vanish behind the latest spot SHA!).
        _write(repo, "src/gap_feature.py", "a = 1\nb = 2\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "gap commit")
        gap_sha = git(repo, "rev-parse", "HEAD")
        _write(repo, "src/narrow_fix.py", "c = 3\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "narrow fix")
        narrow_sha = git(repo, "rev-parse", "HEAD")

        # Run full spot only over gap_sha..narrow_sha (narrow fix)
        rc_n, _, _ = run("flow", "spot", "--base", gap_sha, "--head", narrow_sha, FAKE_SPOT_LOG=str(spot_log), FAKE_SPOT_VERDICT="PASS")
        rc_st_gap, out_st_gap, _ = run("step", "--slice", "WO-01")
        rc_st_gap_en, out_st_gap_en, _ = run("step", "--slice", "WO-01", "--lang", "en")
        rc_stj, out_stj, err_stj = run("step", "--slice", "WO-01", "--json")
        rc_rsj, out_rsj, err_rsj = run("resume", "--json")
        stj = json.loads(out_stj)
        rsj = json.loads(out_rsj)
        check(
            "S08b union unreviewed_summary still counts older gap commit after narrow spot review",
            rc_n == 0
            and rc_st_gap == 0
            and "실행 파일 3개" in out_st_gap  # 2 deferred files + 1 gap_feature.py (narrow_fix.py is covered!)
            and "3 executable file(s)" in out_st_gap_en
            and set(stj.keys()) == {"slice", "stage", "next", "commands", "stage_tools", "blockers", "evidence"}
            and err_stj == ""
            and "decision" in rsj
            and err_rsj == "",
            (rc_n, out_st_gap, out_st_gap_en, err_stj, err_rsj),
        )

        # S09: No review event baseline -> honest message without crash
        (repo / "reports/events.jsonl").unlink(missing_ok=True)
        rc_nb, out_nb, _ = run("step", "--slice", "WO-01", "--lang", "en")
        check(
            "S09 no prior review event reports honestly without crashing",
            rc_nb == 0 and "no review event recorded" in out_nb,
            out_nb,
        )

        # S10: Chunk 1 succeeds + Chunk 2 fails (exit 1) -> unreviewed_summary STILL counts Chunk 2's files
        _write(repo, "src/s10_auth_first.py", "".join(f"def auth_{i}(): return {i}\n" for i in range(18)))
        _write(repo, "src/s10_other_second.py", "".join(f"def other_{i}(): return {i}\n" for i in range(18)))
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "s10 two chunks")
        s10_head = git(repo, "rev-parse", "HEAD")
        s10_log = base / "s10_log.json"
        rc_s10, out_s10, err_s10 = run(
            "flow", "spot", "--base", narrow_sha, "--head", s10_head,
            "--max-chunk-lines", "18",
            FAKE_SPOT_LOG=str(s10_log), FAKE_SPOT_FAIL_CHUNK="2", FAKE_SPOT_VERDICT="PASS",
        )
        s10_evs = [e for e in events(repo) if e.get("kind") == "review_run" and e.get("scope") == "spot"]
        rc_s10_st, out_s10_st, _ = run("step", "--slice", "WO-01")
        check(
            "S10 interrupted chunk 2 leaves chunk 2 file counted in unreviewed_summary",
            rc_s10 == 2
            and len(s10_evs) == 1
            and s10_evs[0].get("chunk") == 1
            and s10_evs[0].get("chunks") == 2
            and rc_s10_st == 0
            and "실행 파일 1개" in out_s10_st,
            (rc_s10, out_s10, err_s10, s10_evs, out_s10_st),
        )

        # S11: .claude/hooks/x.py and .agents/hooks/x.py (executable .py) are excluded
        _write(repo, ".claude/hooks/x.py", "def hook(): return 1\n")
        _write(repo, ".agents/hooks/x.py", "def hook(): return 2\n")
        _write(repo, "src/s11_keep.py", "x = 1\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "s11 dot hooks")
        s11_head = git(repo, "rev-parse", "HEAD")
        rc_s11, out_s11, err_s11 = run("flow", "spot", "--base", s10_head, "--head", s11_head, "--dry-run")
        s11_sel = out_s11.split("제외된")[0]
        check(
            "S11 .claude/hooks/x.py and .agents/hooks/x.py are excluded while src/s11_keep.py stays",
            rc_s11 == 0
            and "src/s11_keep.py" in s11_sel
            and ".claude/hooks/x.py" not in s11_sel
            and ".agents/hooks/x.py" not in s11_sel
            and ".claude/hooks/x.py" in out_s11
            and ".agents/hooks/x.py" in out_s11,
            out_s11 + err_s11,
        )

        # S12: External --cwd non-harness repo keeps templates/, config/, adapters/, package.json and writes zero files inside it
        ext = base / "ext-app"
        ext.mkdir()
        git(ext, "init", "-q")
        git(ext, "config", "user.email", "t@t")
        git(ext, "config", "user.name", "t")
        _write(ext, "README.md", "# ext\n")
        git(ext, "add", "-A")
        git(ext, "commit", "-qm", "ext init")
        ext_base = git(ext, "rev-parse", "HEAD")
        _write(ext, "templates/index.html", "<h1>hi</h1>\n")
        _write(ext, "config/auth.py", "def check(): return True\n")
        _write(ext, "adapters/pay.py", "def charge(): return 1\n")
        _write(ext, "package.json", '{"name": "ext-app"}\n')
        _write(ext, ".venv/pyvenv.cfg", "home = fake\n")
        _write(ext, ".venv/Scripts/python.exe", "fake")
        git(ext, "add", "-A")
        git(ext, "commit", "-qm", "ext feat")
        ext_head = git(ext, "rev-parse", "HEAD")
        ext_log = base / "ext_log.json"
        rc_s12_dry, out_s12_dry, err_s12_dry = run("flow", "spot", "--cwd", str(ext), "--base", ext_base, "--head", ext_head, "--dry-run")
        rc_s12_run, out_s12_run, err_s12_run = run(
            "flow", "spot", "--cwd", str(ext), "--base", ext_base, "--head", ext_head,
            FAKE_SPOT_LOG=str(ext_log), FAKE_SPOT_VERDICT="PASS",
        )
        ext_calls = json.loads(ext_log.read_text(encoding="utf-8")) if ext_log.is_file() else []
        ext_review_root = home / ".agent-harness" / "review"
        ext_dirs = list(ext_review_root.glob(f"{ext.name}_*"))
        ext_events = (ext_dirs[0] / "events.jsonl").read_text(encoding="utf-8") if ext_dirs and (ext_dirs[0] / "events.jsonl").is_file() else ""
        ext_kept = list((ext_dirs[0] / "reports").glob("spot-*.md")) if ext_dirs else []
        # Also verify HEAD drift aborts without recording
        rc_drift, _, err_drift = run(
            "flow", "spot", "--cwd", str(ext), "--base", ext_base, "--head", ext_head,
            FAKE_SPOT_LOG=str(ext_log), FAKE_SPOT_HEAD_DRIFT="1",
        )
        check(
            "S12 external non-harness repo keeps templates/config/adapters/package.json, writes zero files inside ext, detects .venv, guards HEAD drift",
            rc_s12_dry == 0
            and "templates/index.html" in out_s12_dry
            and "config/auth.py" in out_s12_dry
            and "adapters/pay.py" in out_s12_dry
            and "package.json" in out_s12_dry
            and rc_s12_run == 0
            and not (ext / "reports").exists()
            and git(ext, "status", "--porcelain") == ""
            and len(ext_calls) == 2
            and "python.exe" in ext_calls[0]["ask"]
            and bool(ext_events.strip())
            and len(ext_kept) == 2
            and rc_drift == 2
            and "HEAD" in err_drift,
            (rc_s12_dry, out_s12_dry, err_s12_dry, rc_s12_run, out_s12_run, err_s12_run, ext_dirs, rc_drift, err_drift),
        )

        # S13: Weakened/deleted test appears in prompt AND test-deletion-only commit triggers review
        _write(repo, "tests/unit/test_bot_defense.py", "def test_bot():\n    assert True\n\ndef test_extra():\n    assert 1 == 1\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "s13 add extra test")
        s13_base = git(repo, "rev-parse", "HEAD")
        # Mixed commit: product + deleted test
        _write(repo, "src/s13_prod.py", "v = 42\n")
        _write(repo, "tests/unit/test_bot_defense.py", "def test_bot():\n    assert True\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "s13 mixed weaken")
        s13_mix = git(repo, "rev-parse", "HEAD")
        s13_log = base / "s13_log.json"
        rc_s13_mix, out_s13_mix, err_s13_mix = run(
            "flow", "spot", "--base", s13_base, "--head", s13_mix,
            FAKE_SPOT_LOG=str(s13_log), FAKE_SPOT_VERDICT="PASS",
        )
        s13_mix_calls = json.loads(s13_log.read_text(encoding="utf-8")) if s13_log.is_file() else []
        # Test-deletion-only commit
        _write(repo, "tests/unit/test_bot_defense.py", "# deleted test_bot\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "s13 test only delete")
        s13_only = git(repo, "rev-parse", "HEAD")
        s13_only_log = base / "s13_only_log.json"
        rc_s13_only, out_s13_only, err_s13_only = run(
            "flow", "spot", "--base", s13_mix, "--head", s13_only,
            FAKE_SPOT_LOG=str(s13_only_log), FAKE_SPOT_VERDICT="PASS",
        )
        s13_only_calls = json.loads(s13_only_log.read_text(encoding="utf-8")) if s13_only_log.is_file() else []
        check(
            "S13 weakened test warning reaches prompt and test-deletion-only commit triggers review",
            rc_s13_mix == 0
            and len(s13_mix_calls) == 1
            and "test_extra" in s13_mix_calls[0]["ask"]
            and "tests/unit/test_bot_defense.py" in s13_mix_calls[0]["ask"]
            and rc_s13_only == 0
            and len(s13_only_calls) == 1
            and "test_bot" in s13_only_calls[0]["ask"]
            and "tests/unit/test_bot_defense.py" in s13_only_calls[0]["ask"],
            (rc_s13_mix, out_s13_mix, err_s13_mix, rc_s13_only, out_s13_only, err_s13_only),
        )

        # S14: close(small=True) stays counted in unreviewed_summary AND 기록 finding does not inflate contract_defects
        (repo / "reports/events.jsonl").unlink(missing_ok=True)
        _write(repo, "src/s14_base.py", "a = 1\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "s14 base")
        s14_base = git(repo, "rev-parse", "HEAD")
        _write(repo, "src/s14_small.py", "b = 2\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "s14 small")
        s14_small = git(repo, "rev-parse", "HEAD")
        _write(repo, "reports/events.jsonl", "\n".join([
            json.dumps({"kind": "review_run", "scope": "spot", "round": 1, "chunk": 1, "chunks": 1, "base": s13_only, "head": s14_base, "files": ["src/s14_base.py"], "verdict": "PASS"}),
            json.dumps({"kind": "flow", "step": "start", "wo": "WO-SMALL", "sha": s14_base}),
            json.dumps({"kind": "flow", "step": "close", "wo": "WO-SMALL", "sha": s14_small, "small": True}),
        ]) + "\n")
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(repo / "harness"))
        import importlib
        import flow as mod_flow
        importlib.reload(mod_flow)
        s14_info = mod_flow.unreviewed_summary(repo_root=repo)
        # Check 기록 row does not inflate contract_defects / new_defects
        s14_note_log = base / "s14_note_log.json"
        rc_s14, out_s14, err_s14 = run(
            "flow", "spot", "--base", s14_base, "--head", s14_small,
            FAKE_SPOT_LOG=str(s14_note_log), FAKE_SPOT_VERDICT="REVISE_WITH_NOTE",
        )
        s14_evs = [e for e in events(repo) if e.get("kind") == "review_run" and e.get("head") == s14_small]
        check(
            "S14 close(small=True) remains unreviewed and 기록 row does not inflate contract_defects",
            s14_info["files"] == 1
            and s14_info["commits"] == 1
            and rc_s14 == 10
            and len(s14_evs) == 1
            and s14_evs[0].get("contract_defects") == 1
            and s14_evs[0].get("new_defects") == 1
            and "Pre-existing note to check" in out_s14,
            (s14_info, rc_s14, out_s14, err_s14, s14_evs),
        )

        # S15: Risk regex word boundaries (feedback/banner/bootstrap/public class = 0, bot_defense = high) + chunk re-sort
        sc_feedback = mod_flow.score_spot_risk({"path": "feedback.py"}, {"feedback.py": ([], ["def show_feedback(): return 'ok'"])})
        sc_banner = mod_flow.score_spot_risk({"path": "banner.js"}, {"banner.js": ([], ["const banner = 'hi';"])})
        sc_boot = mod_flow.score_spot_risk({"path": "bootstrap.py"}, {"bootstrap.py": ([], ["public class Widget {}"])})
        sc_bot = mod_flow.score_spot_risk({"path": "src/bot_defense.py"}, {"src/bot_defense.py": ([], ["if origin == 'ok': pass"])})
        resorted = mod_flow.chunk_spot_files([
            {"path": "a/low.py", "added": 20, "deleted": 0, "lines": 20, "binary": False, "risk": 1},
            {"path": "b/mid.py", "added": 20, "deleted": 0, "lines": 20, "binary": False, "risk": 3},
            {"path": "c/high.py", "added": 20, "deleted": 0, "lines": 20, "binary": False, "risk": 7},
        ], max_chunk_lines=20)
        check(
            "S15 risk regex word boundaries reject false positives and chunk_spot_files sorts by (-risk, index)",
            sc_feedback == 0
            and sc_banner == 0
            and sc_boot == 0
            and sc_bot >= 4
            and [ch["files"] for ch in resorted] == [["c/high.py"], ["b/mid.py"], ["a/low.py"]]
            and [ch["index"] for ch in resorted] == [1, 2, 3],
            (sc_feedback, sc_banner, sc_boot, sc_bot, resorted),
        )

    print(f"\n실패 {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
