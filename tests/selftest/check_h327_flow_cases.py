"""WO-H327 자기 검사: 먼저 만들고 한 번 돌려 보는 흐름 harness/flow.py.

가짜 검토 도구와 가짜 검사로 흐름만 본다(모델도 실제 시험도 부르지 않는다).
사용: python tests/selftest/check_h327_flow_cases.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import make_project  # noqa: E402
from _common import git  # noqa: E402

FAKE_REVIEW = r"""
import json, os, subprocess, sys
a = sys.argv; out = a[a.index("--out") + 1]
open(os.environ["FAKE_SEEN"], "w", encoding="utf-8").write(json.dumps({"args": a, "ask": open(a[a.index("--prompt-file") + 1], encoding="utf-8").read()}))
mode = os.environ.get("FAKE_REVIEW", "PASS")
if mode == "broken":
    sys.exit(1)
rows = "| 1 | **차단** | 지우면 다른 그림도 사라진다 | 합치기 전 |\n| 2 | 수정 | x | 여유 있을 때 |\n| 3 | 기록 | y | 여유 있을 때 |\n| 4 | 기록 | 전부터 있던 유실 | 실제로 쓰기 전 |\n" if mode == "REVISE" else ""
open(out, "w", encoding="utf-8").write("| 번호 | 등급 |\n" + rows + "\n판정: " + mode + "\n")
open(out + ".status.json", "w").write(json.dumps({"verdict": mode, "session_id": "rev-1", "seconds": 3}))
"""
FAKE_GATES = r"""
import json, os, sys
sys.path.insert(0, "harness")
from events import log_event
a = sys.argv; ids = a[a.index("--only") + 1].split(",")
bad = os.environ.get("FAKE_BAD", "").split(",")
skip = set(os.environ.get("FAKE_SKIP", "").split(",")) - {""}
raw = json.loads(os.environ.get("FAKE_RAW_GATES") or "{}")
seen_file = os.environ.get("FAKE_GATE_SEEN")
if seen_file:
    open(seen_file, "w", encoding="utf-8").write(json.dumps(a))
if "none" not in bad:
    gates = {g: (raw[g] if g in raw else (None if g in skip else (g not in bad))) for g in ids}
    log_event("gate_run", wo=a[a.index("--wo") + 1], gates=gates, passed=all(v is True or v is None for v in gates.values()), only=ids)
"""


def main() -> int:
    failed = 0

    def check(name: str, ok: bool, detail: object = "") -> None:
        nonlocal failed
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f" — {str(detail)[-1200:]}"))

    with tempfile.TemporaryDirectory(prefix="h327-", ignore_cleanup_errors=True) as td:
        base = Path(td).resolve()
        repo = make_project(base, "proj")
        for d in ("config", "templates", "adapters/tools", "src", "tests"):
            (repo / d).mkdir(parents=True, exist_ok=True)
        root = Path(__file__).resolve().parents[2]
        (repo / "templates/run-review.md").write_bytes((root / "templates/run-review.md").read_bytes())
        (repo / "adapters/tools/review_run.py").write_text(FAKE_REVIEW, encoding="utf-8")
        (repo / "harness/run_gates.py").write_text(FAKE_GATES, encoding="utf-8")
        (repo / "config/slices.toml").write_text('[slice.WO-07]\nspec = "specs/7.md"\n[slice.WO-08]\n[slice.WO-09]\n', encoding="utf-8")
        (repo / "config/gates.toml").write_text('[harness]\nflow = "build_first"\n' + "".join(f'[[gate]]\nid = "{g}"\n' + ('test_report = "reports/junit.xml"\n' if g == "G2" else "") for g in ("G0", "GT", "G1", "G2", "G3", "G5", "G6", "G7")), encoding="utf-8")
        (repo / "src/a.py").write_text("A = 1\n", encoding="utf-8")
        (repo / "tests/test_fix.py").write_text(
            "def test_other_picture_stays():\n    assert True\n\n"
            "def test_nodeid_case():\n    assert True\n\n"
            "def test_param_case(x):\n    assert x > 0\n",
            encoding="utf-8",
        )
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "setup")
        seen = base / "seen.json"

        def write_junit(
            cases: list[tuple[str, str]] | list[tuple[str, str, str, str]],
            rel: str = "reports/junit.xml",
            classname: str = "tests.test_fix",
            file: str = "",
        ) -> None:
            body = []
            for entry in cases:
                if len(entry) == 2:
                    name, state = entry
                    cls, tc_file = classname, file
                else:
                    name, state, cls, tc_file = entry
                file_attr = f' file="{tc_file}"' if tc_file else ""
                if state == "pass":
                    body.append(f'  <testcase classname="{cls}"{file_attr} name="{name}"/>')
                else:
                    body.append(f'  <testcase classname="{cls}"{file_attr} name="{name}"><{state} message="{state}"/></testcase>')
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('<?xml version="1.0" encoding="utf-8"?>\n<testsuite>\n' + "\n".join(body) + "\n</testsuite>\n", encoding="utf-8")

        def run(*args: str, tool: str = "flow", **env: str) -> tuple[int, str]:
            base_env = dict(os.environ)
            base_env.pop("HARNESS_LANG", None)
            e = {**base_env, "HOME": str(base / "home"), "USERPROFILE": str(base / "home"), "PYTHONUTF8": "1", "FAKE_SEEN": str(seen), **env}
            p = subprocess.run([sys.executable, "-B", f"harness/{tool}.py", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", env=e, timeout=60)
            return p.returncode, p.stdout + p.stderr

        def commit(text: str, path: str = "src/a.py") -> None:
            (repo / path).write_text(text, encoding="utf-8")
            git(repo, "add", path)
            git(repo, "commit", "-qm", "work")

        S = ("--slice", "WO-07")
        c1, o1 = run("review", *S)
        check("L01 시작하지 않은 일감은 무엇을 먼저 할지 알려 준다", c1 == 2 and "flow.py start" in o1, o1)
        c1, o1 = run(*S, "--json", tool="step")
        d = json.loads(o1)
        check("L16 등록만 한 일감을 이어받아도 옛 절차가 아니라 시작을 안내한다", d["stage"] == "new" and "flow.py start" in d["commands"][0], o1)
        git(repo, "tag", "-a", "wo07-base", "-m", "기록 전에 끊김")
        c1, o1 = run("start", *S)
        c2, o2 = run(*S, "--json", tool="step")
        d = json.loads(o2) if c2 == 0 else {}
        check("L02 승인이나 잠금 없이 바로 시작하고 step.py 도 같은 단계를 말한다",
              c1 == 0 and d.get("stage") == "build" and "flow.py review" in d["commands"][0] and git(repo, "tag", "-l") == "wo07-base", (o1, o2))
        c1, o1 = run("review", *S)
        check("L03 만든 것이 없으면 검토를 부르지 않는다", c1 == 2 and not seen.exists(), o1)
        commit("A = 2\n")
        (repo / "src/b.py").write_text("x", encoding="utf-8")
        c1, o1 = run("review", *S)
        check("L04 커밋하지 않은 변경이 있으면 검토하지 않는다", c1 == 2 and "src/b.py" in o1 and not seen.exists(), o1)
        (repo / "src/b.py").unlink()
        c1, o1 = run("review", *S, FAKE_BAD="G7")
        check("L18 몇 초짜리 검사가 실패하면 비싼 검토를 부르지 않는다", c1 == 2 and "G7" in o1 and not seen.exists(), o1)
        c1, o1 = run("review", *S, FAKE_REVIEW="broken")
        c2, o2 = run("review", *S, FAKE_REVIEW="REVISE")
        s = json.loads(seen.read_text(encoding="utf-8"))
        check("L05 도구가 실패한 검토는 횟수에 세지 않는다", c1 == 2 and c2 == 10 and "지적 3건" in o2, (o1, o2))
        check("L06 검토자는 버릴 사본에서 돌리고 바뀐 파일과 명세를 받는다", "--probe" in s["args"] and "`src/a.py`" in s["ask"] and "specs/7.md" in s["ask"], s)
        c1, o1 = run("review", *S)
        check("L07 두 번째 검토는 열리지 않는다", c1 == 2 and "한 번이다" in o1, o1)
        ids = {ln.split(" ")[1]: ln for ln in o2.splitlines() if ln.startswith("- L-")}
        block = next(k for k, v in ids.items() if "합치기 전" in v)
        c1, o1 = run("verify", *S)
        c2, o2 = run("close", *S)
        check("L08 지적은 저절로 목록에 오르고, 합치기 전 것은 닫을 때까지 막는다", len(ids) == 3 and any("전부터 있던 유실" in v for v in ids.values()) and c1 == 0 and c2 == 1 and block in o2 and o2.count("L-") == 1, (ids, o1, o2))
        commit("A = 3\n")
        c2, o2 = run("close", *S)
        check("L09 고친 뒤 전체 시험을 다시 돌려야 한다", c2 == 1 and "바뀌었다" in o2, o2)
        c1, o1 = run("verify", *S, FAKE_BAD="G5")
        c2, o2 = run("close", *S)
        check("L10 시험이나 정적 검사가 실패하면 끝나지 않는다", c1 == 1 and "G5" in o1 and c2 == 1, (o1, o2))
        c3, o3 = run("verify", *S, FAKE_BAD="G3")
        c2, o2 = run("close", *S)
        check("L11 커버리지는 보여 주기만 하고, 합치기 전 문제가 남으면 막는다", c3 == 0 and "커버리지" in o3 and c2 == 1 and "다른 그림도" in o2, (o3, o2))
        run("later", "add", "--wo", "WO-07", "--text", "안내가 늦다", "--when", "someday")
        c1, o1 = run("later", "done", block, "--how", "test_other_picture_stays")
        write_junit([("test_other_picture_stays", "pass")])
        c2, o2 = run("close", *S)
        c3, o3 = run(*S, "--json", tool="step")
        check("L12 풀리면 종료 태그가 붙고 남긴 것은 이어진다",
              c1 == 0 and c2 == 0 and "안내가 늦다" in o2 and "wo07-closed" in git(repo, "tag", "-l") and json.loads(o3)["stage"] == "closed", (o1, o2, o3))
        c1, o1 = run("later", "list")
        c2, o2 = run("later", "done", block, "--how", "x")
        check("L13 닫은 것은 목록에서 빠지고 다시 닫히지 않는다", "안내가 늦다" in o1 and block not in o1 and c2 == 2, (o1, o2))

        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "records")
        run("start", "--slice", "WO-08")
        commit("A = 4\n")
        run("review", "--slice", "WO-08")
        c1, o1 = run("verify", "--slice", "WO-08", FAKE_BAD="none")
        run("verify", "--slice", "WO-08")
        commit("문서\n", "docs.md")
        c2, o2 = run("close", "--slice", "WO-08")
        check("L14 검사가 끝까지 돌지 않으면 통과가 아니고, 문서만 바뀌면 다시 돌리지 않는다", c1 == 2 and c2 == 0, (o1, o2))
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "records")
        g = repo / "config/gates.toml"
        g.write_text(g.read_text(encoding="utf-8").replace('id = "G5"', 'id = "G5"\nwhen = ["src/screen/**"]'), encoding="utf-8")
        (repo / "config/slices.toml").open("a", encoding="utf-8").write("[slice.WO-11]\n")
        git(repo, "commit", "-qam", "register")
        run("start", "--slice", "WO-11")
        commit("A = 6\n")
        c1, o1 = run("verify", "--slice", "WO-11", FAKE_BAD="G5")
        c2, o2 = run("verify", "--slice", "WO-11", FAKE_BAD="none")
        (repo / "src/screen").mkdir()
        commit("S = 1\n", "src/screen/a.py")
        c3, o3 = run("verify", "--slice", "WO-11", FAKE_BAD="G5")
        check("L19 상관없는 변경에서는 무거운 검사를 빼고, 관련된 변경에서는 돌린다", c1 == 0 and "상관없어" in o1 and c3 == 1 and "G5" in o3, (o1, o3))
        check("L20 코드와 시험이 그대로면 통과한 결과를 다시 쓴다", c2 == 0 and "이미 통과" in o2, o2)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "records")
        with (repo / "config/slices.toml").open("a", encoding="utf-8") as fh:
            fh.write("".join(f"[slice.WO-{n}]\n" for n in (21, 22, 23, 24)) + '[slice.WO-25]\nrisk = "high"\n')
        big = "def test_one():\n    assert 1\n    assert 2\n\ndef test_two():\n    assert 3\n"
        (repo / "tests/test_s.py").write_text(big, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "register small")

        def small(wo: str, src: str, test: str | None) -> tuple[int, str, str]:
            run("start", "--slice", wo)
            (repo / f"src/{wo[3:]}.py").write_text(src, encoding="utf-8")
            if test is not None:
                (repo / "tests/test_s.py").write_text(test, encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", wo)
            _, v = run("verify", "--slice", wo)
            c, o = run("close", "--slice", wo)
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "records", "--allow-empty")
            return c, o, v
        c, o, _ = small("WO-21", "S = 1\n", big + "\ndef test_three():\n    assert 4\n")
        check("L21 작고 안전한 일은 검토 없이 전체 시험만으로 끝난다", c == 0 and "종료" in o, o)
        c, o, _ = small("WO-22", "def wipe(p):\n    p.unlink()\n", big + "\ndef test_four():\n    assert 5\n")
        check("L22 지우는 코드가 있으면 작아도 검토를 받는다", c == 1 and "unlink" in o, o)
        c, o, v = small("WO-23", "S = 3\n", "import pytest\n\n" + "@" + "pytest.mark.skip\ndef test_one():\n    assert 1\n")
        check("L23 시험을 지우거나 건너뛰게 하면 알리고, 작은 일로 넘기지 않는다", c == 1 and "test_two" in v and "건너뛰기" in v and "약해졌다" in o, (v, o))
        # WO-H329 검토 회귀: 한 줄 assert 제거 · unittest camelCase 시험 삭제 · @mark.skip
        (repo / "tests/test_r.py").write_text("def test_zero(): assert 1 == 1\ndef testNegative():\n    assert 2 == 2\n", encoding="utf-8")
        git(repo, "add", "tests/test_r.py")
        git(repo, "commit", "-qm", "seed review regression test")
        (repo / "config/slices.toml").open("a", encoding="utf-8").write('[slice.WO-26]\nrisk = "low"\n[slice.WO-27]\nrisk = "low"\n[slice.WO-28]\nrisk = "low"\n')
        git(repo, "commit", "-qam", "register regression slices")
        run("start", "--slice", "WO-26")
        (repo / "src/26.py").write_text("X = 1\n", encoding="utf-8")
        (repo / "tests/test_r.py").write_text("def test_zero(): pass\ndef testNegative():\n    assert 2 == 2\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "one-line assert to pass")
        _, v26 = run("verify", "--slice", "WO-26")
        c26, o26 = run("close", "--slice", "WO-26")
        check("L26 한 줄 assert 를 pass 로 바꾸면 약화로 감지한다", c26 == 1 and "확인하는 줄이" in v26 and "약해졌다" in o26, (v26, o26))
        run("start", "--slice", "WO-27")
        (repo / "src/27.py").write_text("X = 2\n", encoding="utf-8")
        (repo / "tests/test_r.py").write_text("def test_zero(): pass\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "delete camelCase test")
        _, v27 = run("verify", "--slice", "WO-27")
        c27, o27 = run("close", "--slice", "WO-27")
        check("L27 unittest camelCase 시험 삭제를 약화로 감지한다", c27 == 1 and "testNegative" in v27 and "약해졌다" in o27, (v27, o27))
        run("start", "--slice", "WO-28")
        (repo / "src/28.py").write_text("X = 3\n", encoding="utf-8")
        (repo / "tests/test_r.py").write_text("from pytest import mark\n\n" + "@" + "mark.skip\ndef test_zero(): pass\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "mark.skip alias")
        _, v28 = run("verify", "--slice", "WO-28")
        c28, o28 = run("close", "--slice", "WO-28")
        check("L28 from pytest import mark 의 @mark.skip 도 약화로 감지한다", c28 == 1 and "건너뛰기" in v28 and "약해졌다" in o28, (v28, o28))
        c, o, _ = small("WO-24", "S = 4\n", None)
        check("L24 시험 없이 제품만 바꾸면 작은 일이 아니다", c == 1 and "시험이 함께" in o, o)
        c, o, _ = small("WO-25", "S = 5\n", "def test_new():\n    assert 1\n")
        check("L25 위험도 high 는 작아도 검토를 받는다", c == 1 and "high" in o, o)
        ledger = repo / "reports/events.jsonl"
        (repo / "config/slices.toml").open("a", encoding="utf-8").write("[slice.WO-10]\n")
        git(repo, "commit", "-qam", "register")
        run("start", "--slice", "WO-10")
        git(repo, "branch", "elsewhere")
        commit("A = 5\n")
        run("review", "--slice", "WO-10")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "records")
        here = git(repo, "rev-parse", "HEAD")
        git(repo, "checkout", "-q", "--detach", "elsewhere")
        (repo / "reports/events.jsonl").write_text(git(repo, "show", f"{here}:reports/events.jsonl") + "\n", encoding="utf-8")
        run("verify", "--slice", "WO-10")
        c1, o1 = run("close", "--slice", "WO-10")
        check("L17 검토받은 구현이 없는 작업 폴더에서는 끝나지 않는다", c1 == 1 and "지금 가지에 없다" in o1, o1)
        with open(ledger, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": "2026-12-01T00:00:00Z", "kind": "test_lock", "wo": "WO-09"}) + "\n")
        c1, o1 = run("start", "--slice", "WO-09")
        check("L15 기존 절차로 시작한 일감은 섞지 않는다", c1 == 2 and "옛 절차" in o1, o1)
        # H-3 회귀: --slice 전달과 SKIP(None) 처리 (G5 SKIP 통과, G2 SKIP 차단, G3 SKIP 참고 문구 미출력)
        gate_seen = base / "gate_seen.json"
        (repo / "config/slices.toml").open("a", encoding="utf-8").write('[slice.WO-29]\nrisk = "low"\n[slice.WO-30]\nrisk = "low"\n')
        git(repo, "commit", "-qam", "register skip slices")
        run("start", "--slice", "WO-29")
        (repo / "src/screen/29.py").write_text("S29 = 1\n", encoding="utf-8")
        git(repo, "add", "src/screen/29.py")
        git(repo, "commit", "-qm", "work29")
        c_rev, o_rev = run("review", "--slice", "WO-29", FAKE_GATE_SEEN=str(gate_seen))
        rev_args = json.loads(gate_seen.read_text(encoding="utf-8")) if gate_seen.exists() else []
        c_ver, o_ver = run("verify", "--slice", "WO-29", FAKE_GATE_SEEN=str(gate_seen), FAKE_SKIP="G5,G3")
        ver_args = json.loads(gate_seen.read_text(encoding="utf-8")) if gate_seen.exists() else []
        check("L29 review/verify 가 --slice 를 run_gates.py 에 전달하고 G5·G3 SKIP(None) 을 실패로 오인하지 않는다",
              c_rev == 0 and "--slice" in rev_args and "WO-29" in rev_args
              and c_ver == 0 and "--slice" in ver_args and "WO-29" in ver_args
              and "커버리지" not in o_ver and "건너뛴 검사" in o_ver, (rev_args, ver_args, o_rev, o_ver))
        run("start", "--slice", "WO-30")
        (repo / "src/30.py").write_text("S30 = 1\n", encoding="utf-8")
        git(repo, "add", "src/30.py")
        git(repo, "commit", "-qm", "work30")
        c_g2, o_g2 = run("verify", "--slice", "WO-30", FAKE_SKIP="G2")
        check("L30 G2 가 SKIP(None) 이면 verify 는 반드시 막힌다", c_g2 == 1 and "G2" in o_g2, o_g2)
        # Codex r2 회귀: G1·G7 SKIP(None) 차단 및 G2 의 when 건너뛰기 불가
        c_g1_rev, o_g1_rev = run("review", "--slice", "WO-30", FAKE_SKIP="G1")
        c_g7_ver, o_g7_ver = run("verify", "--slice", "WO-30", FAKE_SKIP="G7")
        check("L31 G1·G7 이 SKIP(None) 이면 review·verify 모두 반드시 막힌다",
              c_g1_rev == 2 and "G1" in o_g1_rev and c_g7_ver == 1 and "G7" in o_g7_ver, (o_g1_rev, o_g7_ver))
        g_txt = g.read_text(encoding="utf-8")
        g.write_text(g_txt.replace('id = "G2"', 'id = "G2"\nwhen = ["src/screen/**"]'), encoding="utf-8")
        (repo / "config/slices.toml").open("a", encoding="utf-8").write('[slice.WO-31]\nrisk = "low"\n')
        git(repo, "commit", "-qam", "register mandatory when regression")
        run("start", "--slice", "WO-31")
        (repo / "src/31.py").write_text("S31 = 1\n", encoding="utf-8")
        git(repo, "add", "src/31.py")
        git(repo, "commit", "-qm", "work31")
        c_mw, o_mw = run("verify", "--slice", "WO-31", FAKE_BAD="G2")
        skip_lines = [ln for ln in o_mw.splitlines() if "상관없어" in ln]
        check("L32 G2 에 when 이 있어도 건너뛰지 않고 실패하면 막힌다",
              c_mw == 1 and "G2" in o_mw and all("G2" not in ln for ln in skip_lines), o_mw)
        # Codex r3 회귀: 선택 게이트(G5) 결과가 bool/None 이 아닌 숫자 0·1 이면 verify 가 반드시 막힌다
        (repo / "src/screen/31.py").write_text("S31 = 2\n", encoding="utf-8")
        git(repo, "add", "src/screen/31.py")
        git(repo, "commit", "-qm", "trigger G5 with malformed value")
        c_r0, o_r0 = run("verify", "--slice", "WO-31", FAKE_RAW_GATES='{"G5": 0}')
        c_r1, o_r1 = run("verify", "--slice", "WO-31", FAKE_RAW_GATES='{"G5": 1}')
        check("L33 G5 결과가 bool·None 이 아닌 숫자 0·1 이면 verify 는 반드시 막힌다",
              c_r0 == 1 and "G5" in o_r0 and c_r1 == 1 and "G5" in o_r1, (o_r0, o_r1))

        # L34..L38: merge 항목 닫기 검증 (실존 시험 이름 + JUnit XML 통과 + 오탐 명시)
        (repo / "config/slices.toml").open("a", encoding="utf-8").write(
            '[slice.WO-34]\nrisk = "low"\n'
            '[slice.WO-35]\nrisk = "low"\n'
            '[slice.WO-36]\nrisk = "low"\n'
            '[slice.WO-37]\nrisk = "low"\n'
            '[slice.WO-38]\nrisk = "low"\n'
        )
        git(repo, "commit", "-qam", "register later guard slices")

        def add_item(wo: str, when: str, text: str) -> str:
            c, o = run("later", "add", "--wo", wo, "--text", text, "--when", when)
            assert c == 0, o
            return next(tok for tok in o.split() if tok.startswith("L-"))

        def prep_small(wo: str, idx: str) -> None:
            run("start", "--slice", wo)
            (repo / f"src/{idx}.py").write_text(f"V = {idx}\n", encoding="utf-8")
            (repo / "tests/test_s.py").open("a", encoding="utf-8").write(f"\ndef test_small_{idx}():\n    assert True\n")
            git(repo, "add", f"src/{idx}.py", "tests/test_s.py")
            git(repo, "commit", "-qm", f"work{idx}")
            rc_v, out_v = run("verify", "--slice", wo)
            assert rc_v == 0, out_v

        # L34: 존재하지 않는 시험 이름 · 평문 사유는 merge 항목에서 거부된다
        id34 = add_item("WO-34", "merge", "저장 누락")
        c34a, o34a = run("later", "done", id34, "--how", "test_does_not_exist")
        c34b, o34b = run("later", "done", id34, "--how", "고쳤음")
        c34c, o34c = run("later", "list")
        check("L34 존재하지 않는 시험 이름과 평문 사유는 merge 항목에서 거부되고 열림 상태로 남는다",
              c34a == 2 and "test_does_not_exist" in o34a and c34b == 2 and id34 in o34c, (o34a, o34b, o34c))

        # L35: JUnit XML 누락 · 실패 · 건너뜀 · 오류는 close 와 step.py 를 막는다
        prep_small("WO-35", "35")
        id35 = add_item("WO-35", "merge", "결제 실패")
        c35_done, o35_done = run("later", "done", id35, "--how", "test_other_picture_stays")
        junit_p = repo / "reports/junit.xml"
        if junit_p.exists():
            junit_p.unlink()
        c35_miss, o35_miss = run("close", "--slice", "WO-35")
        write_junit([("test_other_picture_stays", "failure")])
        c35_fail, o35_fail = run("close", "--slice", "WO-35")
        write_junit([("test_other_picture_stays", "skipped")])
        c35_skip, o35_skip = run("close", "--slice", "WO-35")
        c35_step, o35_step = run("--slice", "WO-35", "--json", tool="step")
        step_d35 = json.loads(o35_step) if c35_step == 0 else {}
        write_junit([("test_other_picture_stays", "error")])
        c35_err, o35_err = run("close", "--slice", "WO-35")
        write_junit([("test_something_else", "pass")])
        c35_notrun, o35_notrun = run("close", "--slice", "WO-35")
        check("L35 JUnit XML 누락·실패·건너뜀·오류·미실행이면 close 와 step.py 가 막힌다",
              c35_done == 0 and c35_miss == 1 and c35_fail == 1 and c35_skip == 1
              and c35_err == 1 and c35_notrun == 1 and any(id35 in b for b in step_d35.get("blockers", [])),
              (o35_done, o35_miss, o35_fail, o35_skip, o35_err, o35_notrun, step_d35))

        # L36: path::test_name 형식 + JUnit XML 정확 일치 통과 → close 허용
        prep_small("WO-36", "36")
        id36 = add_item("WO-36", "merge", "응답 깨짐")
        c36_done, o36_done = run("later", "done", id36, "--how", "tests/test_fix.py::test_nodeid_case")
        write_junit([("test_nodeid_case", "pass")])
        c36_close, o36_close = run("close", "--slice", "WO-36")
        check("L36 path::test_name 으로 닫고 JUnit XML 에서 정확히 통과하면 close 가 허용된다",
              c36_done == 0 and c36_close == 0 and "wo36-closed" in git(repo, "tag", "-l"), (o36_done, o36_close))

        # L37: 매개변수화된 testcase(test_foo[case1]) 통과 허용, 한 케이스 실패 시 차단
        prep_small("WO-37", "37")
        id37 = add_item("WO-37", "merge", "경계값 오류")
        c37_done, o37_done = run("later", "done", id37, "--how", "test_param_case")
        write_junit([("test_param_case[case1]", "pass"), ("test_param_case[case2]", "failure")])
        c37_bad, o37_bad = run("close", "--slice", "WO-37")
        write_junit([("test_param_case[case1]", "pass")])
        c37_ok, o37_ok = run("close", "--slice", "WO-37")
        check("L37 매개변수화 testcase 가 통과하면 close 허용, 하나라도 실패하면 차단한다",
              c37_done == 0 and c37_bad == 1 and c37_ok == 0 and "wo37-closed" in git(repo, "tag", "-l"),
              (o37_done, o37_bad, o37_ok))

        # L38: --false-positive / '틀린 지적:' / '오탐:' / 'false positive:' + close 시 눈에 띄는 안내 + use/someday 평문 허용
        prep_small("WO-38", "38")
        id38a = add_item("WO-38", "merge", "오탐 A")
        id38b = add_item("WO-38", "merge", "오탐 B")
        id38c = add_item("WO-38", "merge", "오탐 C")
        id38d = add_item("WO-38", "merge", "오탐 D")
        id38u = add_item("WO-38", "use", "실제로 쓰기 전 메모")
        id38s = add_item("WO-38", "someday", "여유 있을 때 메모")
        c38_empty, o38_empty = run("later", "done", id38a, "--how", "틀린 지적:   ")
        c38a, o38a = run("later", "done", id38a, "--false-positive", "--how", "의도된 기본값")
        c38b, o38b = run("later", "done", id38b, "--how", "틀린 지적: 호출부에서 이미 막음")
        c38c, o38c = run("later", "done", id38c, "--how", "오탐: 재현되지 않음")
        c38d, o38d = run("later", "done", id38d, "--how", "False Positive: intended")
        c38u, o38u = run("later", "done", id38u, "--how", "운영 문서에 반영함")
        c38s, o38s = run("later", "done", id38s, "--how", "안 고치기로 합의")
        c38_close, o38_close = run("close", "--slice", "WO-38")
        check("L38 오탐 닫기는 시험 없이 허용되고 close 에서 명시되며 use/someday 는 평문 사유를 그대로 받는다",
              c38_empty == 2 and c38a == 0 and c38b == 0 and c38c == 0 and c38d == 0
              and c38u == 0 and c38s == 0 and c38_close == 0
              and "오탐" in o38_close
              and all(i in o38_close for i in (id38a, id38b, id38c, id38d)),
              (o38_empty, o38a, o38b, o38c, o38d, o38u, o38s, o38_close))

        # L39..L44: Opus (A1-A3) & Astra (M1-M4) 회귀 검증
        (repo / "config/slices.toml").open("a", encoding="utf-8").write(
            '[slice.WO-39]\nrisk = "low"\n'
            '[slice.WO-40]\nrisk = "low"\n'
            '[slice.WO-41]\nrisk = "low"\n'
            '[slice.WO-42]\nrisk = "low"\n'
            '[slice.WO-43]\nrisk = "low"\n'
            '[slice.WO-44]\nrisk = "low"\n'
        )
        (repo / "tests/test_other.py").write_text(
            "def test_dup():\n    assert True\n\n"
            "def test_other_only():\n    assert True\n",
            encoding="utf-8",
        )
        (repo / "tests/test_attr.py").write_text(
            "class TestSuiteA:\n"
            "    def test_x(self, mode):\n"
            "        assert mode\n\n"
            "def test_dup():\n    assert True\n",
            encoding="utf-8",
        )
        (repo / "tests/test_e2e.py").write_text(
            "def test_e2e_only():\n    assert True\n",
            encoding="utf-8",
        )
        (repo / "tests/ui.test.js").write_text(
            "describe('suite', () => {\n"
            "  it('case one', () => { expect(1).toBe(1); });\n"
            "});\n",
            encoding="utf-8",
        )
        git(repo, "add", "config/slices.toml", "tests/test_other.py", "tests/test_attr.py", "tests/test_e2e.py", "tests/ui.test.js")
        git(repo, "commit", "-qm", "register later-fix v2 slices and tests")

        # L39: 잘못된 파일(other::test_x, nonexistent.py::test_x), 중복 이름 모호성, 잘못된 file/classname 귀속, 잘못된 파라미터(test_x[retry] vs test_x[normal]) 거부
        prep_small("WO-39", "39")
        id39 = add_item("WO-39", "merge", "재시도 파라미터 오류")
        c39_bad1, o39_bad1 = run("later", "done", id39, "--how", "other::test_x")
        c39_bad2, o39_bad2 = run("later", "done", id39, "--how", "nonexistent.py::test_x")
        c39_bad3, o39_bad3 = run("later", "done", id39, "--how", "tests/test_other.py::test_x")
        c39_dup, o39_dup = run("later", "done", id39, "--how", "test_dup")
        c39_ok, o39_ok = run("later", "done", id39, "--how", "tests/test_attr.py::TestSuiteA::test_x[retry]")
        # 다른 파일 / 다른 클래스 / 다른 파라미터면 모두 차단
        write_junit([("test_x[retry]", "pass", "tests.test_other.TestSuiteA", "tests/test_other.py")])
        c39_wfile, o39_wfile = run("close", "--slice", "WO-39")
        write_junit([("test_x[retry]", "pass", "tests.test_attr.TestOther", "")])
        c39_wcls, o39_wcls = run("close", "--slice", "WO-39")
        write_junit([("test_x[normal]", "pass", "tests.test_attr.TestSuiteA", "tests/test_attr.py")])
        c39_wparam, o39_wparam = run("close", "--slice", "WO-39")
        write_junit([("test_x[retry]", "pass", "tests.test_attr.TestSuiteA", "tests/test_attr.py")])
        c39_close, o39_close = run("close", "--slice", "WO-39")
        check("L39 잘못된 파일·중복 이름·다른 귀속·다른 파라미터(test_x[retry] vs test_x[normal]) 는 거부되고 정확히 일치할 때만 통과한다",
              c39_bad1 == 2 and c39_bad2 == 2 and c39_bad3 == 2 and c39_dup == 2 and "test_dup" in o39_dup
              and c39_ok == 0 and c39_wfile == 1 and c39_wcls == 1 and c39_wparam == 1
              and c39_close == 0 and "wo39-closed" in git(repo, "tag", "-l"),
              (o39_bad1, o39_bad2, o39_bad3, o39_dup, o39_ok, o39_wfile, o39_wcls, o39_wparam, o39_close))

        # L40: 건너뛴 게이트의 오래된 XML 은 무시되고(M2), XML 누락 시 verify 캐시 지름길을 타지 않고 재실행한다(A1)
        g_txt40 = g.read_text(encoding="utf-8")
        g.write_text(g_txt40.replace('id = "G5"', 'id = "G5"\ntest_report = "reports/e2e.xml"'), encoding="utf-8")
        git(repo, "commit", "-qam", "add G5 test_report")
        prep_small("WO-40", "40")  # src/screen/** 미변경 → G5 건너뜀
        id40 = add_item("WO-40", "merge", "화면 통합 오류")
        c40_done, o40_done = run("later", "done", id40, "--how", "tests/test_e2e.py::test_e2e_only")
        # G5 가 건너뛰어졌는데 오래된 reports/e2e.xml 에 통과 기록이 있어도 거부되어야 한다
        write_junit([("test_e2e_only", "pass", "tests.test_e2e", "tests/test_e2e.py")], rel="reports/e2e.xml")
        c40_stale, o40_stale = run("close", "--slice", "WO-40")
        # 보고서 누락 시 cmd_verify 는 캐시 skip 하지 않고 run_gates.py 를 다시 실행한다
        if (repo / "reports/junit.xml").exists():
            (repo / "reports/junit.xml").unlink()
        if (repo / "reports/e2e.xml").exists():
            (repo / "reports/e2e.xml").unlink()
        id40u = add_item("WO-40", "merge", "단위 누락")
        run("later", "done", id40u, "--how", "tests/test_fix.py::test_other_picture_stays")
        gate_seen40 = base / "gate_seen40.json"
        if gate_seen40.exists():
            gate_seen40.unlink()
        c40_rerun, o40_rerun = run("verify", "--slice", "WO-40", FAKE_GATE_SEEN=str(gate_seen40))
        check("L40 건너뛴 게이트의 오래된 XML 은 무시되고 XML 누락 시 verify 는 캐시를 건너뛰고 재실행한다",
              c40_done == 0 and c40_stale == 1 and c40_rerun == 0
              and gate_seen40.exists() and "이미 통과" not in o40_rerun,
              (o40_done, o40_stale, o40_rerun))

        # L41: 손상된 later_done ("test": true / "" / null) 은 fail-closed 로 close 를 막는다 (M4)
        prep_small("WO-41", "41")
        id41a = add_item("WO-41", "merge", "손상 bool")
        id41b = add_item("WO-41", "merge", "손상 empty")
        id41c = add_item("WO-41", "merge", "손상 null")
        with open(ledger, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": "2027-01-02T00:00:00Z", "kind": "later_done", "id": id41a, "how": "x", "test": True}) + "\n")
            fh.write(json.dumps({"ts": "2027-01-02T00:00:01Z", "kind": "later_done", "id": id41b, "how": "x", "test": ""}) + "\n")
            fh.write(json.dumps({"ts": "2027-01-02T00:00:02Z", "kind": "later_done", "id": id41c, "how": "x", "test": None}) + "\n")
        c41_close, o41_close = run("close", "--slice", "WO-41")
        check("L41 events.jsonl 에 손상된 test 값(true/빈글/null)이 있으면 fail-closed 로 close 를 막는다",
              c41_close == 1 and all(i in o41_close for i in (id41a, id41b, id41c)),
              o41_close)

        # L42: --checked / '직접 확인:' / 'checked:' 는 JUnit XML 없이 merge 항목을 닫고 close 에서 안내한다 (A2/M3)
        prep_small("WO-42", "42")
        id42a = add_item("WO-42", "merge", "UI 배치 수정")
        id42b = add_item("WO-42", "merge", "설정 파일 확인")
        id42c = add_item("WO-42", "merge", "영문 prefix 확인")
        if (repo / "reports/junit.xml").exists():
            (repo / "reports/junit.xml").unlink()
        c42_short, o42_short = run("later", "done", id42a, "--checked", "짧음")
        c42_both, o42_both = run("later", "done", id42a, "--false-positive", "--checked", "충돌 테스트")
        c42a, o42a = run("later", "done", id42a, "--checked", "브라우저에서 버튼 정렬 육안 확인 완료")
        c42b, o42b = run("later", "done", id42b, "--how", "직접 확인: 설정 값 출력 정상 확인")
        c42c, o42c = run("later", "done", id42c, "--how", "checked: verified header layout visually")
        c42_close, o42_close = run("close", "--slice", "WO-42")
        check("L42 --checked 와 직접 확인/checked 접두사는 JUnit 없이 닫고 close 에서 안내하며 짧은 사유·중복 플래그는 거부한다",
              c42_short == 2 and c42_both == 2 and c42a == 0 and c42b == 0 and c42c == 0
              and c42_close == 0 and "시험 없이 직접 확인으로 닫은 항목 (합치기 전 사람이 확인한다):" in o42_close
              and all(i in o42_close for i in (id42a, id42b, id42c)),
              (o42_short, o42_both, o42a, o42b, o42c, o42_close))

        # L43: close 전 재실행 시 닫는 근거 갱신 허용 + JUnit 미통과 힌트, close 후 재실행은 실패 (A1/M3)
        prep_small("WO-43", "43")
        id43 = add_item("WO-43", "merge", "근거 갱신 대상")
        write_junit([("test_something_else", "pass")])
        c43_first, o43_first = run("later", "done", id43, "--how", "tests/test_fix.py::test_other_picture_stays")
        c43_amend, o43_amend = run("later", "done", id43, "--how", "tests/test_fix.py::test_nodeid_case")
        write_junit([("test_nodeid_case", "pass", "tests.test_fix", "tests/test_fix.py")])
        c43_close, o43_close = run("close", "--slice", "WO-43")
        c43_after, o43_after = run("later", "done", id43, "--checked", "닫힌 뒤 변경 시도")
        check("L43 close 전에는 닫는 근거를 갱신하고 미통과 시 verify 힌트를 출력하며 close 후에는 거부한다",
              c43_first == 0 and "verify" in o43_first
              and c43_amend == 0 and "닫는 근거 갱신" in o43_amend
              and c43_close == 0 and c43_after == 2,
              (o43_first, o43_amend, o43_close, o43_after))

        # L44: Vitest/jest-junit "suite > case one" 이 JS 'case one' 과 일치한다 (A2)
        prep_small("WO-44", "44")
        id44 = add_item("WO-44", "merge", "JS 테스트 케이스")
        c44_done, o44_done = run("later", "done", id44, "--how", "tests/ui.test.js::case one")
        write_junit([("suite > case one", "pass", "suite", "tests/other.test.js")])
        c44_badfile, o44_badfile = run("close", "--slice", "WO-44")
        write_junit([("suite > case one", "pass", "suite > nested", "tests/ui.test.js")])
        c44_close, o44_close = run("close", "--slice", "WO-44")
        check("L44 Vitest/jest-junit 'suite > case one' 이 JS 'case one' 과 일치하고 다른 file 은 거부한다",
              c44_done == 0 and c44_badfile == 1 and c44_close == 0 and "wo44-closed" in git(repo, "tag", "-l"),
              (o44_done, o44_badfile, o44_close))

    print(f"\n실패 {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
