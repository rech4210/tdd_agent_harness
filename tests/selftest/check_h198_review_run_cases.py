"""하네스 자기 검사: WO-H198 — 위임 검토 실행 감싸개 `adapters/tools/review_run.py` (인계 C1).

근거
- 측정 A(2026-12-11 22:33Z ~ 23:14Z): 백그라운드 셸의 `codex exec` 가 "Reading additional input from stdin..." 에서 41 분 정지.
- 측정 B(2026-12-14): `agy -p` 검토 4 회가 종료 0 · 출력 0 바이트. 원인은 --log-file 에만 남음(하위 에이전트 ·
  ReadFile · 셸 거부 → 답 전체 폐기). 빈 결과를 "검토 끝"으로 읽을 위험.

계약 (codex · agy 공용, 가짜 실행 파일로 검사 — 실제 모델을 부르지 않는다)
R01  표준 입력은 항상 닫힌다: stdin 을 EOF 까지 읽는 도구도 끝난다 → 결과 + 판정 줄이면 종료 0
R02  도구가 종료 0 인데 결과가 비면 종료 1 "결과 없음", 상태 파일 stderr_tail = 도구 stderr 마지막 줄
R03  결과는 있는데 판정 줄(판정 · Verdict: PASS|REVISE|FAIL|BLOCK)이 없으면 종료 1 "판정 줄 없음"
R04  상한 초과 → 종료 3, 상태 timed_out=true, 손자 프로세스까지 끝낸다(상한 뒤 표식 파일이 생기지 않음)
R05  agy 계획: -p · --log-file · --print-timeout(상한보다 짧게) 포함, 프롬프트 앞에 고정 문구(하위 에이전트 · 명령 · .git 금지),
     권한 우회 인자 없음
R06  codex 계획: exec · -s read-only(정확히 1 번) · -o <결과> · -C <작업 폴더>, 우회 인자 없음
R07  agy: 표준 출력을 결과 파일로 저장, 로그 경로가 도구에 전달되고 상태 파일에 기록
R08  agy: 출력이 비고 로그에 거부 줄(soft-denying / deny)이 있으면 종료 1, 상태 denial 에 그 줄
R09  도구 종료 코드 ≠ 0 이면 결과가 좋아도 종료 1
R10  결과 파일이 이미 있으면 덮어쓰지 않고 종료 2
R11  실행 중 작업 폴더의 파일이 바뀌면 종료 1 "작업 폴더 변경"
R12  실행 파일 없음 → 종료 2 "실행할 수 없음" (트레이스백 없음)
R13  상태 파일(<결과>.status.json)은 실패 · 성공 모두 남고 verdict 를 담는다(성공 시 PASS 등)

사용: python tests/selftest/check_h198_review_run_cases.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "adapters" / "tools" / "review_run.py"

FAKE = r'''
import os, sys, time, subprocess
mode = os.environ.get("FAKE_MODE", "")
args = sys.argv[1:]
def opt(name):
    return args[args.index(name) + 1] if name in args else None
out = opt("-o")
log = opt("--log-file")
if log:
    open(log, "w", encoding="utf-8").write("start\n" + os.environ.get("FAKE_LOG", ""))
if mode == "read_stdin":
    sys.stdin.read()  # EOF 가 오지 않으면 여기서 멈춘다
text = os.environ.get("FAKE_TEXT", "")
if mode == "sleep":
    marker = os.environ["FAKE_MARKER"]
    subprocess.Popen([sys.executable, "-c", "import time,sys; time.sleep(4); open(sys.argv[1],'w').write('x')", marker])
    time.sleep(30)
if mode == "touch_ws":
    open(os.path.join(os.getcwd(), "evidence.md"), "a", encoding="utf-8").write("changed\n")
if mode == "git_ws":
    open(os.path.join(os.getcwd(), ".git", "HEAD"), "a", encoding="utf-8").write("x\n")
if mode == "git_same":
    head = os.path.join(os.getcwd(), ".git", "HEAD")
    old = open(head, encoding="utf-8").read()
    time.sleep(0.05)
    open(head, "w", encoding="utf-8").write(old.replace("main", "mai2"))  # 같은 크기
if mode == "mkdir_ws":
    os.mkdir(os.path.join(os.getcwd(), "new_empty_dir"))
if mode == "echo_stdin":
    text = "받은 입력:" + sys.stdin.read() + "\n마지막 인자:" + args[-1] + "\n" + text
sys.stderr.write(os.environ.get("FAKE_ERR", ""))
if out:
    open(out, "w", encoding="utf-8").write(text)
else:
    sys.stdout.write(text)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
'''

GOOD = "## 결과\n\n지적 없음\n\n판정: PASS\n"  # 계약: 판정 줄은 마지막 줄 (r1 F01)


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    return {**os.environ, **(extra or {}), "HARNESS_LIVE_DISABLE": "1"}


def run(tmp: Path, agent: str, name: str, env: dict | None = None, cap: int = 60,
        extra: list[str] | None = None, bin_path: str | None = None) -> tuple[int, str, dict, Path]:
    ws = tmp / "ws"
    out = tmp / f"{name}.md"
    cmd = [sys.executable, str(TOOL), "--agent", agent, "--prompt-file", str(tmp / "prompt.md"),
           "--out", str(out), "--cwd", str(ws), "--model", "fake-model", "--cap-seconds", str(cap),
           "--bin", bin_path or str(tmp / "fake.py"), *(extra or [])]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       env=_env(env), stdin=None, timeout=120)
    st = Path(str(out) + ".status.json")
    try:
        status = json.loads(st.read_text(encoding="utf-8")) if st.exists() else {}
    except json.JSONDecodeError:
        status = {}  # 사례가 일부러 남긴 지난 파일 (R25)
    return p.returncode, p.stdout + p.stderr, status, out


def plan(tmp: Path, agent: str, name: str) -> tuple[int, dict]:
    out = tmp / f"{name}.md"
    p = subprocess.run([sys.executable, str(TOOL), "--agent", agent, "--prompt-file", str(tmp / "prompt.md"),
                        "--out", str(out), "--cwd", str(tmp / "ws"), "--model", "fake-model", "--cap-seconds", "600",
                        "--bin", "toolbin", "--print-plan"], capture_output=True, text=True, encoding="utf-8",
                       env=_env())
    try:
        return p.returncode, json.loads(p.stdout)
    except json.JSONDecodeError:
        return p.returncode, {"raw": (p.stdout + p.stderr)[:200]}


def main() -> int:
    rows: list[tuple[str, bool, str]] = []
    tmp = Path(tempfile.mkdtemp(prefix="h198-case-"))
    try:
        (tmp / "ws").mkdir()
        (tmp / "ws" / "evidence.md").write_text("근거 묶음\n", encoding="utf-8")
        (tmp / "prompt.md").write_text("근거 묶음의 diff 를 검토하라. 마지막에 '판정: PASS|REVISE' 줄.\n", encoding="utf-8")
        (tmp / "fake.py").write_text(FAKE, encoding="utf-8")

        if not TOOL.exists():
            rows.append(("R00 adapters/tools/review_run.py 가 있다", False, "없음"))
        else:
            rc, text, st, out = run(tmp, "codex", "r01", {"FAKE_MODE": "read_stdin", "FAKE_TEXT": GOOD}, cap=20)
            rows.append(("R01 stdin 을 EOF 까지 읽는 도구도 끝남 → 종료 0", rc == 0, f"rc={rc} {text.strip()[-80:]}"))

            rc, text, st, out = run(tmp, "agy", "r02", {"FAKE_TEXT": "", "FAKE_ERR": "line1\ncustom 권한 자동 거부\n"})
            rows.append(("R02 종료 0 · 빈 결과 → 종료 1 '결과 없음', stderr_tail = 마지막 줄",
                         rc == 1 and "결과 없음" in text and "custom 권한 자동 거부" in str(st.get("stderr_tail")),
                         f"rc={rc} tail={st.get('stderr_tail')!r}"))

            rc, text, st, out = run(tmp, "codex", "r03", {"FAKE_TEXT": "검토했다. 문제 없어 보임.\n"})
            rows.append(("R03 판정 줄 없음 → 종료 1 '판정 줄 없음'", rc == 1 and "판정 줄 없음" in text, f"rc={rc} {text.strip()[-80:]}"))

            marker = tmp / "grandchild.marker"
            t0 = time.monotonic()
            rc, text, st, out = run(tmp, "codex", "r04", {"FAKE_MODE": "sleep", "FAKE_MARKER": str(marker)}, cap=2)
            took = time.monotonic() - t0
            time.sleep(4)
            rows.append(("R04 상한 초과 → 종료 3 · timed_out · 손자 프로세스 종료",
                         rc == 3 and st.get("timed_out") is True and not marker.exists() and took < 20,
                         f"rc={rc} timed_out={st.get('timed_out')} marker={marker.exists()} took={took:.1f}s"))

            rc, pl = plan(tmp, "agy", "r05")
            cmd = pl.get("cmd", [])
            joined = " ".join(map(str, cmd))
            prompt_arg = cmd[cmd.index("-p") + 1] if "-p" in cmd else ""
            pt = cmd[cmd.index("--print-timeout") + 1] if "--print-timeout" in cmd else ""
            pt_ok = pt.endswith("s") and pt[:-1].isdigit() and 0 < int(pt[:-1]) < 600
            rows.append(("R05 agy 계획: -p · --log-file · --print-timeout(<상한) · 고정 금지 문구 · 우회 인자 없음",
                         rc == 0 and "--log-file" in cmd and pt_ok and "하위 에이전트" in prompt_arg
                         and ".git" in prompt_arg and "명령" in prompt_arg and "근거 묶음의 diff" in prompt_arg
                         and "dangerously" not in joined and "--mode" not in cmd,
                         f"rc={rc} pt={pt!r} cmd0={str(cmd[:3])[:80]}"))

            rc, pl = plan(tmp, "codex", "r06")
            cmd = pl.get("cmd", [])
            joined = " ".join(map(str, cmd))
            ok = (rc == 0 and "exec" in cmd and cmd.count("-s") == 1 and "-s" in cmd
                  and cmd[cmd.index("-s") + 1] == "read-only" and "-o" in cmd and "-C" in cmd
                  and "danger" not in joined and "--full-auto" not in joined)
            rows.append(("R06 codex 계획: exec · -s read-only 1 번 · -o · -C, 우회 인자 없음", ok, f"rc={rc} {str(cmd[:6])[:90]}"))

            # WO-H247 문서 감사
            (tmp / "ws" / "guide.md").write_text("로그인 권한 · async def 설명\n", encoding="utf-8")
            base_cmd = [sys.executable, str(TOOL), "--agent", "codex", "--cwd", str(tmp / "ws"), "--model", "fake-model",
                        "--bin", str(tmp / "fake.py"), "--cap-seconds", "60"]

            def doc_run(name: str, *extra: str, text: str = GOOD) -> tuple[int, str, dict, str]:
                o = tmp / f"{name}.md"
                pr = subprocess.run([*base_cmd, "--out", str(o), *extra], capture_output=True, text=True, encoding="utf-8",
                                    env=_env({"FAKE_TEXT": text}), stdin=subprocess.DEVNULL, timeout=120)
                s_p, p_p = Path(str(o) + ".status.json"), Path(str(o) + ".prompt.md")
                return (pr.returncode, pr.stdout + pr.stderr, json.loads(s_p.read_text(encoding="utf-8")) if s_p.is_file() else {},
                        p_p.read_text(encoding="utf-8") if p_p.is_file() else "")

            (tmp / "extra.md").write_text("로그인 권한 절을 특히 본다\n", encoding="utf-8")
            d1 = doc_run("da1", "--doc-audit", "guide.md", "--prompt-file", str(tmp / "extra.md"))
            rows.append(("DA1 문서 감사: 지시 파일 없이도 대상 문서로 실행 · 추가 지시 포함 · 코드 검토 공통 지시와 전수 표는 붙지 않음",
                         d1[0] == 0 and "`guide.md`" in d1[3] and "로그인 권한 절을 특히 본다" in d1[3] and "quality-review:common:start" not in d1[3]
                         and d1[2].get("matrix_triggers") == [] and "mark.py" not in d1[1],
                         f"rc={d1[0]} {d1[1][-300:]}"))
            (tmp / "ws" / "reports").mkdir(exist_ok=True)
            gate = tmp / "ws" / "reports" / "gate_report.json"
            gate.write_text(json.dumps({"role": "implementer", "s9_review_input": {"exception_admitted_tests": [
                {"test": "tests/test_a.py::test_x", "ids": ["FR-001"], "basis": "boundary", "anchors": ["spec.md"], "basis_detail": "x"}]}}),
                encoding="utf-8")
            d3 = doc_run("da3", "--doc-audit", "guide.md")
            gate.unlink()
            (tmp / "empty.md").write_text("", encoding="utf-8")
            d4 = [doc_run("da4a", "--doc-audit", "guide.md", "--prompt-file", str(tmp / "missing.md")),
                  doc_run("da4b", "--doc-audit", "guide.md", "--prompt-file", str(tmp / "empty.md"))]
            rows.append(("DA3 지시 파일 없이 단독 실행 · 판정 직후(예외 입장 테스트 있음)에도 코드 검토 절이 섞이지 않음 · 적은 지시 파일이 없거나 비면 종료 2",
                         d3[0] == 0 and "tests/test_a.py::test_x" not in d3[3] and [x[0] for x in d4] == [2, 2],
                         f"rc={d3[0]} {[x[0] for x in d4]} {d3[1][-200:]}"))
            d2 = [doc_run("da2a", "--doc-audit", "../prompt.md"), doc_run("da2b", "--doc-audit", "none.md"), doc_run("da2c")]
            rows.append(("DA2 작업 폴더 밖 · 없는 문서 · 지시도 문서도 없음 → 실행 전 종료 2",
                         all(x[0] == 2 and not x[2] for x in d2), str([(x[0], x[1][-80:]) for x in d2])))

            rc, text, st, out = run(tmp, "agy", "r07", {"FAKE_TEXT": GOOD})
            log = st.get("log_file")
            rows.append(("R07 agy 표준 출력 → 결과 파일, 로그 경로 전달 · 상태 기록",
                         rc == 0 and out.exists() and "판정: PASS" in out.read_text(encoding="utf-8")
                         and bool(log) and Path(log).exists(),
                         f"rc={rc} log={log}"))

            rc, text, st, out = run(tmp, "agy", "r08", {"FAKE_TEXT": "",
                                                        "FAKE_LOG": 'x\ntool_confirmation_manager soft-denying "Subagent"\ny\n'})
            rows.append(("R08 agy 빈 출력 + 로그 거부 줄 → 종료 1, denial 에 그 줄",
                         rc == 1 and "Subagent" in str(st.get("denial")), f"rc={rc} denial={st.get('denial')!r}"))

            rc, text, st, out = run(tmp, "codex", "r09", {"FAKE_TEXT": GOOD, "FAKE_EXIT": "5"})
            rows.append(("R09 도구 종료 5 · 결과 좋음 → 종료 1", rc == 1 and st.get("tool_exit") == 5, f"rc={rc} tool_exit={st.get('tool_exit')}"))

            pre = tmp / "r10.md"
            pre.write_text("이전 결과\n", encoding="utf-8")
            rc, text, st, out = run(tmp, "codex", "r10", {"FAKE_TEXT": GOOD})
            rows.append(("R10 결과 파일이 이미 있으면 종료 2, 내용 보존",
                         rc == 2 and pre.read_text(encoding="utf-8") == "이전 결과\n", f"rc={rc}"))

            rc, text, st, out = run(tmp, "agy", "r11", {"FAKE_MODE": "touch_ws", "FAKE_TEXT": GOOD})
            rows.append(("R11 실행 중 작업 폴더 파일 변경 → 종료 1 '작업 폴더 변경'",
                         rc == 1 and "작업 폴더 변경" in text, f"rc={rc} {text.strip()[-80:]}"))
            (tmp / "ws" / "evidence.md").write_text("근거 묶음\n", encoding="utf-8")

            rc, text, st, out = run(tmp, "codex", "r12", {}, bin_path=str(tmp / "no-such-bin-h198.exe"))
            rows.append(("R12 실행 파일 없음 → 종료 2 '실행할 수 없음', 트레이스백 없음",
                         rc == 2 and "실행할 수 없음" in text and "Traceback" not in text, f"rc={rc} {text.strip()[-80:]}"))

            rc, text, st, out = run(tmp, "codex", "r13", {"FAKE_TEXT": "본문\n\n**판정: REVISE**\n"})
            st_fail = json.loads(Path(str(tmp / "r03.md") + ".status.json").read_text(encoding="utf-8")) \
                if Path(str(tmp / "r03.md") + ".status.json").exists() else {}
            rows.append(("R13 상태 파일: 성공 verdict=REVISE · exit 0, 실패(R03)도 상태 파일 exit 1",
                         rc == 0 and st.get("verdict") == "REVISE" and st.get("exit") == 0 and st_fail.get("exit") == 1,
                         f"rc={rc} verdict={st.get('verdict')} fail_exit={st_fail.get('exit')}"))

            # ---- AGY 적대 검토 r1 대응 (F01 ~ F10, 변이 M1 ~ M4) ----
            for i, txt in enumerate(["## 판정 PASS 여부\n- 판정: PASS (조건)\n끊김\n",
                                     "판정: PASS\n\n지적 계속 쓰는 중\n",
                                     "| ID | 판정 |\n| F1 | 판정: PASS |\n",
                                     "> 판정: PASS 또는 REVISE\n"]):
                rc, text, st, out = run(tmp, "agy", f"r14-{i}", {"FAKE_TEXT": txt})
                rows.append((f"R14-{i} 마지막 줄이 판정 줄이 아닌 답(끊김 · 인용 · 표) → 종료 1 '판정 줄 없음' (F01)",
                             rc == 1 and "판정 줄 없음" in text and st.get("verdict") is None, f"rc={rc} txt={txt[:30]!r}"))

            ws = tmp / "ws"
            before = sorted(p.name for p in ws.iterdir())
            p = subprocess.run([sys.executable, str(TOOL), "--agent", "agy", "--prompt-file", str(tmp / "prompt.md"),
                                "--out", str(ws / "inside.md"), "--cwd", str(ws), "--model", "m",
                                "--bin", str(tmp / "fake.py")], capture_output=True, text=True, encoding="utf-8",
                               env=_env({"FAKE_TEXT": GOOD}))
            rows.append(("R15 --out 이 --cwd 안 → 종료 2, 작업 폴더 무변경 (F02)",
                         p.returncode == 2 and sorted(q.name for q in ws.iterdir()) == before, f"rc={p.returncode}"))

            (tmp / "r16.md.agy.log").write_text('soft-denying "Subagent"\n', encoding="utf-8")
            rc, text, st, out = run(tmp, "agy", "r16", {"FAKE_TEXT": GOOD})
            rows.append(("R16 이전 실행의 부속 파일(.agy.log)이 있으면 종료 2, 덮어쓰지 않음 (F03)",
                         rc == 2 and (tmp / "r16.md.agy.log").read_text(encoding="utf-8").startswith("soft-denying"),
                         f"rc={rc}"))

            rc, text, st, out = run(tmp, "agy", "r17", {"FAKE_TEXT": ""})
            rows.append(("R17 빈 결과 실패 뒤 결과 파일은 증거로 남고 같은 --out 재실행은 종료 2 (F03 · M4 계약 변경)",
                         rc == 1 and out.exists() and run(tmp, "agy", "r17", {"FAKE_TEXT": GOOD})[0] == 2, f"rc={rc}"))

            bad_vals = [("--model", "m&echo_INJECT"), ("--model", "x-YOLO"), ("--effort", "high|calc"),
                        ("--model", "Workspace-Write"), ("--bin", "-x")]
            for i, (flag, val) in enumerate(bad_vals):
                argv = [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                        "--out", str(tmp / f"r18-{i}.md"), "--cwd", str(ws), "--model", "m", "--effort", "high",
                        "--bin", str(tmp / "fake.py")]
                argv[argv.index(flag) + 1] = val
                p = subprocess.run(argv + ["--print-plan"], capture_output=True, text=True, encoding="utf-8", env=_env())
                rows.append((f"R18-{i} 허용하지 않는 {flag} {val!r} → 종료 2 (F05 · M3)", p.returncode == 2, f"rc={p.returncode}"))

            rc, text, st, out = run(tmp, "codex", "r19", {"FAKE_MODE": "echo_stdin", "FAKE_TEXT": GOOD})
            body = out.read_text(encoding="utf-8") if out.exists() else ""
            rows.append(("R19 codex: stdin 으로 프롬프트 파일 내용이 들어가고 마지막 인자는 '-' (M1 · M2)",
                         # WO-H204: stdin = 공통 검토 블록(templates/quality-review.md) + 프롬프트 파일 내용
                         rc == 0 and "받은 입력:<!-- quality-review:common:start -->" in body
                         and "<!-- quality-review:common:end -->\n\n근거 묶음의 diff 를 검토하라" in body
                         and "마지막 인자:-\n" in body,
                         f"rc={rc} {body[:60]!r}"))

            rc, text, st, out = run(tmp, "codex", "r20", {"FAKE_TEXT": GOOD, "FAKE_EXIT": "5"})
            rows.append(("R20 도구 실패(종료 5) → 상태 verdict=None · valid=false, raw_verdict 는 참고로 (F08)",
                         rc == 1 and st.get("verdict") is None and st.get("valid") is False and st.get("raw_verdict") == "PASS",
                         f"rc={rc} verdict={st.get('verdict')} raw={st.get('raw_verdict')}"))

            rc, text, st, out = run(tmp, "agy", "r21", {"FAKE_MODE": "mkdir_ws", "FAKE_TEXT": GOOD})
            rows.append(("R21 실행 중 빈 폴더 생성도 작업 폴더 변경 → 종료 1 (F09)",
                         rc == 1 and "작업 폴더 변경" in text, f"rc={rc}"))
            shutil.rmtree(ws / "new_empty_dir", ignore_errors=True)

            (tmp / "bad.md").write_bytes(b"\xff\xfe\x00bad")
            p = subprocess.run([sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "bad.md"),
                                "--out", str(tmp / "r22.md"), "--cwd", str(ws), "--model", "m", "--bin", str(tmp / "fake.py")],
                               capture_output=True, text=True, encoding="utf-8", env=_env())
            rows.append(("R22 UTF-8 이 아닌 프롬프트 → 종료 2, 트레이스백 없음 (F10)",
                         p.returncode == 2 and "Traceback" not in p.stderr, f"rc={p.returncode}"))

            rc, pl = plan(tmp, "codex", "r23")
            cmd = pl.get("cmd", [])
            p = subprocess.run([sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                                "--out", str(tmp / "r23b.md"), "--cwd", str(ws), "--model", "m", "--effort", "high",
                                "--bin", "toolbin", "--print-plan"], capture_output=True, text=True, encoding="utf-8", env=_env())
            cmd_e = json.loads(p.stdout).get("cmd", []) if p.returncode == 0 else []
            rows.append(("R23 codex 계획: 마지막 인자 '-', effort 는 따옴표 없는 model_reasoning_effort=high (F05 c)",
                         cmd[-1:] == ["-"] and "model_reasoning_effort=high" in cmd_e, f"{cmd[-2:]} {cmd_e[-3:]}"))

            # ---- AGY 적대 검토 r2 대응 (N01, 변이 M8 ~ M10) ----
            for i, txt in enumerate(["본문\n판정 PASS 여부 확인\n", "본문\n판정: PASS (조건부)\n", "본문\n판정 PASS\n"]):
                rc, text, st, out = run(tmp, "agy", f"r24-{i}", {"FAKE_TEXT": txt})
                rows.append((f"R24-{i} 마지막 줄이 콜론 없음 · 뒤 글자 있음 → 종료 1 (M8)",
                             rc == 1 and "판정 줄 없음" in text, f"rc={rc} txt={txt!r}"))

            for i, suffix in enumerate([".status.json", ".stderr.txt"]):
                (tmp / f"r25-{i}.md{suffix}").write_text("지난 실행\n", encoding="utf-8")
                rc, text, st, out = run(tmp, "codex", f"r25-{i}", {"FAKE_TEXT": GOOD})
                rows.append((f"R25-{i} 지난 {suffix} 만 남아 있어도 종료 2, 덮어쓰지 않음 (M9)",
                             rc == 2 and (tmp / f"r25-{i}.md{suffix}").read_text(encoding="utf-8") == "지난 실행\n",
                             f"rc={rc}"))

            (ws / ".git").mkdir()
            (ws / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            rc, text, st, out = run(tmp, "agy", "r26", {"FAKE_MODE": "git_ws", "FAKE_TEXT": GOOD})
            rows.append(("R26 실행 중 작업 폴더의 .git 안 파일 변경 → 종료 1 (M10)",
                         rc == 1 and "작업 폴더 변경" in text, f"rc={rc}"))
            shutil.rmtree(ws / ".git", ignore_errors=True)

            p = subprocess.run([sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                                "--out", str(tmp / "r27.md"), "--cwd", str(ws), "--model", "", "--bin", "toolbin",
                                "--print-plan"], capture_output=True, text=True, encoding="utf-8", env=_env())
            rows.append(("R27 빈 --model → 종료 2 (N01)", p.returncode == 2, f"rc={p.returncode}"))

            # ---- AGY 적대 검토 r3 의 남는 변이 (M11, M13, M14) ----
            for i, txt in enumerate(["본문\n> 판정: PASS\n", "본문\n미완 — 조건 충족 시 판정: PASS\n"]):
                rc, text, st, out = run(tmp, "agy", f"r28-{i}", {"FAKE_TEXT": txt})
                rows.append((f"R28-{i} 마지막 줄 앞에 강조 기호 아닌 글자(인용 · 문장) → 종료 1 (M13)",
                             rc == 1 and "판정 줄 없음" in text, f"rc={rc} txt={txt!r}"))

            (ws / ".git").mkdir()
            (ws / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            rc, text, st, out = run(tmp, "agy", "r29", {"FAKE_MODE": "git_same", "FAKE_TEXT": GOOD})
            rows.append(("R29 .git 안 파일을 같은 크기로 바꿔 써도 작업 폴더 변경 → 종료 1 (M14)",
                         rc == 1 and "작업 폴더 변경" in text, f"rc={rc}"))
            shutil.rmtree(ws / ".git", ignore_errors=True)

            # M11: Windows 분기에서 taskkill 이 OSError 면 직접 자식을 끝낸다 — 함수를 직접 불러 확인(모든 OS)
            import importlib.util
            spec = importlib.util.spec_from_file_location("review_run_h198", TOOL)
            rr = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(rr)
            killed: list[str] = []

            class FakeProc:
                pid = 999999

                def kill(self) -> None:
                    killed.append("kill")

                def wait(self, timeout: float | None = None) -> int:
                    return 0

            def no_taskkill(*a, **k):
                raise FileNotFoundError("taskkill")

            saved_name, saved_run = rr.os.name, rr.subprocess.run
            try:
                rr.os.name = "nt"
                rr.subprocess.run = no_taskkill
                rr.kill_tree(FakeProc())
            finally:
                rr.os.name, rr.subprocess.run = saved_name, saved_run
            rows.append(("R30 taskkill 없음(OSError) → 직접 자식 proc.kill() (M11 · N02)", killed == ["kill"], f"{killed}"))

            # ---- WO-H210: --agent claude (JSON 파싱 · session_id · is_error 거부 · 우회 인자 없음) 및 --diff-base 하이브리드 요약 ----
            rc_cp, pl_c = plan(tmp, "claude", "r31_plan")
            c_cmd = pl_c.get("cmd", [])
            c_join = " ".join(map(str, c_cmd))
            claude_json_ok = json.dumps(
                {"type": "result", "is_error": False, "session_id": "sess-claude-210", "result": GOOD},
                ensure_ascii=False,
            )
            claude_json_429 = json.dumps(
                {"type": "result", "is_error": True, "api_error": "usage_limit_reached", "session_id": "sess-429", "result": "판정: PASS"},
                ensure_ascii=False,
            )
            rc_c1, _, st_c1, out_c1 = run(
                tmp, "claude", "r31_ok",
                {"FAKE_MODE": "read_stdin", "FAKE_TEXT": claude_json_ok},
                extra=["--effort", "high", "--deny-read", "dev/review/REVIEW-*-raw.md"],
            )
            rc_c2, _, st_c2, _ = run(tmp, "claude", "r31_429", {"FAKE_TEXT": claude_json_429})
            rc_c3, _, _, _ = run(tmp, "claude", "r31_badjson", {"FAKE_TEXT": "not json\n판정: PASS\n"})
            # F08: 실행 중 작업 폴더가 변경되어 종료 1 로 실패할 때도 claude session_id 증적은 상태 파일에 남아야 함
            rc_c4, _, st_c4, _ = run(tmp, "claude", "r31_dirty", {"FAKE_MODE": "touch_ws", "FAKE_TEXT": claude_json_ok})
            (tmp / "ws" / "evidence.md").write_text("근거 묶음\n", encoding="utf-8")
            rows.append((
                "R31 claude: 우회 인자 없는 읽기 전용 계획 + JSON result·session_id 추출(작업 폴더 변경 실패 포함) + is_error(429)·비JSON 종료 1 거부 (WO-H210 · F08)",
                rc_cp == 0
                and "-p" in c_cmd and "--output-format" in c_cmd and "stream-json" in c_cmd  # WO-H213 탐색량 계측
                and "Bash" not in c_cmd[c_cmd.index("--tools") + 1]  # WO-H213 읽기 전용
                and "--permission-mode" in c_cmd and "dontAsk" in c_cmd
                and "danger" not in c_join.lower() and "bypass" not in c_join.lower()
                and rc_c1 == 0 and st_c1.get("verdict") == "PASS" and st_c1.get("session_id") == "sess-claude-210"
                and out_c1.read_text(encoding="utf-8").strip().endswith("판정: PASS")
                and rc_c2 == 1 and st_c2.get("verdict") is None and st_c2.get("session_id") == "sess-429"
                and rc_c3 == 1
                and rc_c4 == 1 and st_c4.get("session_id") == "sess-claude-210",
                f"plan=({rc_cp},{c_cmd}) ok=({rc_c1},{st_c1}) err429=({rc_c2},{st_c2}) badjson={rc_c3} dirty=({rc_c4},{st_c4})",
            ))

            gws = tmp / "git_ws"
            gws.mkdir()
            # R3-F01: git color.ui=always 환경에서도 ANSI 색상 코드에 영향받지 않고 --deny-read 제외와 심볼 추출이 동작해야 함
            for gcmd in (
                ["init", "-q"],
                ["config", "user.email", "t@example.invalid"],
                ["config", "user.name", "t"],
                ["config", "color.ui", "always"],
            ):
                subprocess.run(["git", *gcmd], cwd=gws, check=True, capture_output=True)
            (gws / "adapters" / "python").mkdir(parents=True)
            (gws / "adapters" / "python" / "adapter.py").write_text(
                "def adapter_hook_fn():\n    return 10\n",
                encoding="utf-8",
            )
            (gws / "core.py").write_text(
                "def old_fn():\n    return 1\n\nclass Contract:\n    def ref(self):\n        return 'v1'\n",
                encoding="utf-8",
            )
            (gws / "caller.py").write_text(
                "import importlib\nfrom core import old_fn\n\nADAPTER = importlib.import_module('adapters.python.adapter')\n\ndef run_all():\n    fn = getattr(ADAPTER, 'adapter_hook_fn', None)\n    return old_fn() + (fn() if fn else 0)\n",
                encoding="utf-8",
            )
            # R4-F01: 모듈 간 별칭 재대입(AD = caller.ADAPTER -> AD.adapter_hook_fn())도 등장 위치 색인에서 누락되지 않아야 함
            (gws / "alias_caller.py").write_text(
                "import caller\nAD = caller.ADAPTER\n\ndef check_alias():\n    return AD.adapter_hook_fn()\n",
                encoding="utf-8",
            )
            # 주석·산문 문자열 안 언급(only_in_comment)은 색인에서 제외되고, 클래스 메서드(Contract.ref)는 최상위 심볼로 오인되지 않아야 함
            (gws / "unrelated.py").write_text(
                "# only_in_comment 언급 주석\n\"\"\"only_in_comment 가 들어간 설명 문자열\"\"\"\ndef f(args):\n    return len(str(args.ref))\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=gws, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=gws, check=True, capture_output=True)
            base_rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=gws, check=True, capture_output=True, text=True).stdout.strip()
            # F05 + R2-F04 + R3-F02 + R4-F01: diff 내 S9 문구 공존, getattr 및 별칭(AD.adapter_hook_fn) 색인, 메서드(Contract.ref) 미오인
            (gws / "adapters" / "python" / "adapter.py").write_text(
                "def adapter_hook_fn():\n    return 20\n",
                encoding="utf-8",
            )
            (gws / "core.py").write_text(
                "def old_fn():\n    # 예외 사유(비변이 근거) 입장 테스트 문구가 diff 에 포함됨\n    return 2\n\nclass Contract:\n    def ref(self):\n        return 'v2'\n\ndef only_in_comment():\n    return 9\n",
                encoding="utf-8",
            )
            # F01 + R2-F01 + R3-F01: --deny-read 대상 파일(정확 일치 및 대소문자 차이 SECRET_BLIND.md)은 color.ui=always 에서도 완전히 제외되어야 함
            (gws / "secret_exact.md").write_text("EXACT_BLIND_SECRET_210\n", encoding="utf-8")
            (gws / "SECRET_BLIND.md").write_text("BLIND_SECRET_TOKEN_210\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=gws, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "change"], cwd=gws, check=True, capture_output=True)
            g_rep_payload = json.dumps({
                "role": "implementer",
                "s9_review_input": {
                    "exception_admitted_tests": [
                        {"test": "tests/test_x.py::test_b", "ids": ["FR-001"], "basis": "boundary", "anchors": ["spec.md#boundary-tables"], "basis_detail": "0경계"}
                    ]
                },
            }, ensure_ascii=False)
            g_rep = tmp / "gate_s9.json"
            g_rep.write_text(g_rep_payload, encoding="utf-8")
            (gws / "reports").mkdir(exist_ok=True)
            (gws / "reports" / "gate_report.json").write_text(g_rep_payload, encoding="utf-8")
            out32 = tmp / "r32.md"
            p32 = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "claude", "--prompt-file", str(tmp / "prompt.md"),
                 "--out", str(out32), "--cwd", str(gws), "--model", "m", "--bin", str(tmp / "fake.py"),
                 "--diff-base", base_rev, "--deny-read", "secret_*.md", "--gate-report", str(g_rep)],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": claude_json_ok}),
            )
            sent32 = Path(str(out32) + ".prompt.md").read_text(encoding="utf-8") if Path(str(out32) + ".prompt.md").is_file() else ""
            # R2-F02: --deny-read reports/gate_report.json 지정 시 작업 폴더의 gate_report.json 자동 첨부도 차단되어야 함
            out32_deny_s9 = tmp / "r32_deny_s9.md"
            p32_deny_s9 = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "claude", "--prompt-file", str(tmp / "prompt.md"),
                 "--out", str(out32_deny_s9), "--cwd", str(gws), "--model", "m", "--bin", str(tmp / "fake.py"),
                 "--deny-read", "reports/gate_report.json"],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": claude_json_ok}),
            )
            sent32_deny_s9 = Path(str(out32_deny_s9) + ".prompt.md").read_text(encoding="utf-8") if Path(str(out32_deny_s9) + ".prompt.md").is_file() else ""
            out32_cdx = tmp / "r32_cdx.md"
            p32_cdx = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                 "--out", str(out32_cdx), "--cwd", str(gws), "--model", "m", "--bin", str(tmp / "fake.py"),
                 "--diff-base", base_rev],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD, "FAKE_ERR": "session id: 01a27-codex-sid\n"}),
            )
            st32 = json.loads(Path(str(out32_cdx) + ".status.json").read_text(encoding="utf-8")) if Path(str(out32_cdx) + ".status.json").is_file() else {}
            p32_bad = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                 "--out", str(tmp / "r32_bad.md"), "--cwd", str(gws), "--model", "m", "--bin", str(tmp / "fake.py"),
                 "--diff-base", "no-such-rev-999"],
                capture_output=True, text=True, encoding="utf-8", env=_env({"FAKE_TEXT": GOOD}),
            )
            exact_deny_ok = "EXACT_BLIND_SECRET_210" not in sent32 and "secret_exact.md" not in sent32 and "\x1b[" not in sent32
            case_insens_ok = ("BLIND_SECRET_TOKEN_210" not in sent32 and "SECRET_BLIND.md" not in sent32) if os.name == "nt" else True
            rows.append((
                "R32 --diff-base: 최상위 심볼 등장 색인(별칭·getattr 포함, 주석·메서드 배제)·color.ui=always 및 대소문자 --deny-read 차단·S9 절 공존·codex session_id·잘못된 기준 종료 2 (WO-H210)",
                p32.returncode == 0
                and p32_deny_s9.returncode == 0
                and p32_cdx.returncode == 0
                and "### 변경 심볼명 등장 위치 색인 (동명 · 문자열 참조 포함 참고용)" in sent32
                and "`adapter_hook_fn` (정의: `adapters/python/adapter.py`) → 외부 등장 2곳(동명 포함): `alias_caller.py:5`, `caller.py:7`" in sent32
                and "`old_fn` (정의: `core.py`) → 외부 등장 2곳(동명 포함): `caller.py:2`, `caller.py:8`" in sent32
                and "`ref` (정의:" not in sent32
                and "`Contract` (정의: `core.py`) → 외부 등장 0곳" in sent32
                and "`only_in_comment` (정의: `core.py`) → 외부 등장 0곳" in sent32
                and exact_deny_ok
                and case_insens_ok
                and "## S9 검토 필수 확인" in sent32 and "tests/test_x.py::test_b" in sent32
                and "## S9 검토 필수 확인" not in sent32_deny_s9 and "tests/test_x.py::test_b" not in sent32_deny_s9
                and st32.get("session_id") == "01a27-codex-sid"
                and p32_bad.returncode == 2,
                f"rc=({p32.returncode},{p32_deny_s9.returncode},{p32_cdx.returncode}) exact_deny={exact_deny_ok} case_ok={case_insens_ok} ref={'`ref` (정의:' in sent32}",
            ))

            # HW-45: finished_at ISO UTC, copy-paste mark.py review --from-status command, missing_prompt_paths warning
            import re as _re
            p_ws = tmp / "hw45_ws"
            (p_ws / "docs").mkdir(parents=True)
            (p_ws / "docs" / "real.md").write_text("ok\n", encoding="utf-8")
            p_prompt = tmp / "hw45_prompt.md"
            p_prompt.write_text(
                "실제 `docs/real.md`, 없는 `specs/WO-99/spec.md`, 없는 글롭 `tests/missing_*.py`,\n"
                "생략 `src/example...` 및 `src/example…`,\n"
                "플레이스홀더 `work_orders/<WO>.md`, 출력 `reports/review/out.md` 확인.\n"
                "```text\n"
                "src/inside_fence.py\n"
                "```\n"
                "마지막 줄 '판정: PASS'.\n",
                encoding="utf-8",
            )
            out45 = tmp / "hw45.md"
            p45 = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(p_prompt),
                 "--out", str(out45), "--cwd", str(p_ws), "--model", "fake-model",
                 "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            st45_path = Path(str(out45) + ".status.json")
            st45 = json.loads(st45_path.read_text(encoding="utf-8")) if st45_path.is_file() else {}
            fin45 = str(st45.get("finished_at") or "")
            miss45 = st45.get("missing_prompt_paths") or []
            rows.append((
                "R33 HW-45 finished_at · 없는 프롬프트 경로 경고(코드블록/플레이스홀더/reports/review 제외, 비차단)",
                p45.returncode == 0
                and bool(_re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", fin45))
                and miss45 == ["specs/WO-99/spec.md", "tests/missing_*.py"]
                and "specs/WO-99/spec.md" in p45.stderr
                and "src/inside_fence.py" not in p45.stderr
                and "src/example..." not in p45.stderr
                and "src/example…" not in p45.stderr
                and "work_orders/<WO>.md" not in p45.stderr
                and "reports/review/out.md" not in p45.stderr,
                f"rc={p45.returncode} fin={fin45!r} miss={miss45} err={p45.stderr[-300:]}",
            ))

            # H231-U16: 없는 --bin 시 PATH/--bin 힌트
            out_miss_bin = tmp / "r_u11_miss.md"
            p_miss_bin = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                 "--out", str(out_miss_bin), "--cwd", str(ws), "--model", "m",
                 "--bin", "__missing_review_bin_h231__"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=_env(),
            )
            rows.append((
                "H231-U16 review_run.py: FileNotFoundError 시 --bin/PATH 힌트",
                p_miss_bin.returncode == 2
                and "--bin" in p_miss_bin.stderr
                and "PATH" in p_miss_bin.stderr,
                f"rc={p_miss_bin.returncode} err={p_miss_bin.stderr[-220:]!r}",
            ))

            # WO-H236: 연속 REVISE 회차 경고(prev_status · revise_streak · advice) 및 비-git 묶음 --skip-git-repo-check
            REVISE_TXT = "## 결과\n\n수정 필요\n\n판정: REVISE\n"
            h236_dir = tmp / "h236"
            h236_dir.mkdir()

            def _run_h236(fname: str, env_extra: dict[str, str], cap_s: int = 20, extra_args: list[str] | None = None, cwd_dir: Path | None = None):
                out_p = h236_dir / f"{fname}.md"
                cmd_l = [
                    sys.executable, str(TOOL), "--agent", "codex",
                    "--prompt-file", str(tmp / "prompt.md"),
                    "--out", str(out_p), "--cwd", str(cwd_dir or ws),
                    "--model", "fake-model", "--cap-seconds", str(cap_s),
                    "--bin", str(tmp / "fake.py"), *(extra_args or []),
                ]
                proc = subprocess.run(cmd_l, capture_output=True, text=True, encoding="utf-8",
                                      env=_env(env_extra), stdin=None, timeout=60)
                st_p = Path(str(out_p) + ".status.json")
                st_d = json.loads(st_p.read_text(encoding="utf-8")) if st_p.exists() else {}
                return proc.returncode, proc.stdout + proc.stderr, st_d, st_p

            # 사례 1: r1, r2 모두 REVISE -> revise_streak 2, advice redesign, 종료 0
            rc1, _, st1, st1_p = _run_h236("wp11-web-r1", {"FAKE_TEXT": REVISE_TXT})
            rc2, _, st2, st2_p = _run_h236("wp11-web-r2", {"FAKE_TEXT": REVISE_TXT})
            rows.append((
                "H236-01 연속 거부 미감지 방지: r1·r2 REVISE → revise_streak 2 · advice redesign · 종료 0",
                rc1 == 0 and st1.get("revise_streak") == 1 and st1.get("advice") is None
                and rc2 == 0 and st2.get("revise_streak") == 2 and st2.get("advice") == "redesign"
                and st2.get("prev_status") == str(st1_p),
                f"r1=({rc1},{st1.get('revise_streak')},{st1.get('advice')}) r2=({rc2},{st2.get('revise_streak')},{st2.get('advice')},{st2.get('prev_status')})",
            ))

            # 사례 2: 직전 4 + 이번 REVISE -> 5, ask_user (+ 없는/빈/비표준NaN/깊은중첩 --prev-status 종료 2)
            prev4_p = h236_dir / "seed4.md.status.json"
            prev4_p.write_text(json.dumps({"verdict": "REVISE", "revise_streak": 4}), encoding="utf-8")
            rc_p5, _, st_p5, _ = _run_h236("wp11-ask-r5", {"FAKE_TEXT": REVISE_TXT}, extra_args=["--prev-status", str(prev4_p)])
            rc_bad_prev, _, _, _ = _run_h236("wp11-badprev-r5", {"FAKE_TEXT": REVISE_TXT}, extra_args=["--prev-status", str(h236_dir / "no_such.status.json")])
            rc_empty_prev, _, _, _ = _run_h236("wp11-emptyprev-r5", {"FAKE_TEXT": REVISE_TXT}, extra_args=["--prev-status="])
            rc_ws_prev, _, _, _ = _run_h236("wp11-wsprev-r5", {"FAKE_TEXT": REVISE_TXT}, extra_args=["--prev-status", "   "])
            nan_p = h236_dir / "nan.status.json"
            nan_p.write_text('{"verdict": "REVISE", "revise_streak": NaN}', encoding="utf-8")
            rc_nan_prev, _, _, _ = _run_h236("wp11-nanprev-r5", {"FAKE_TEXT": REVISE_TXT}, extra_args=["--prev-status", str(nan_p)])
            deep_p = h236_dir / "deep.status.json"
            deep_p.write_text("[" * 2000, encoding="utf-8")
            rc_deep_prev, _, _, _ = _run_h236("wp11-deepprev-r5", {"FAKE_TEXT": REVISE_TXT}, extra_args=["--prev-status", str(deep_p)])
            rows.append((
                "H236-02 5회 연속 거부 사용자 확인 누락 방지: 직전 4 + REVISE → revise_streak 5 · advice ask_user (불량 --prev-status 종료 2)",
                rc_p5 == 0 and st_p5.get("revise_streak") == 5 and st_p5.get("advice") == "ask_user"
                and st_p5.get("prev_status") == str(prev4_p)
                and rc_bad_prev == 2 and rc_empty_prev == 2 and rc_ws_prev == 2
                and rc_nan_prev == 2 and rc_deep_prev == 2,
                f"rc={rc_p5} streak={st_p5.get('revise_streak')} adv={st_p5.get('advice')} bad={(rc_bad_prev, rc_empty_prev, rc_ws_prev, rc_nan_prev, rc_deep_prev)}",
            ))

            # 사례 3: 직전 3 + 이번 PASS -> 0, null
            prev3_p = h236_dir / "seed3.md.status.json"
            prev3_p.write_text(json.dumps({"verdict": "REVISE", "revise_streak": 3}), encoding="utf-8")
            rc_ok, _, st_ok, _ = _run_h236("wp11-pass-r4", {"FAKE_TEXT": GOOD}, extra_args=["--prev-status", str(prev3_p)])
            rows.append((
                "H236-03 통과 후 경고 잔존 방지: 직전 3 + PASS → revise_streak 0 · advice null",
                rc_ok == 0 and st_ok.get("revise_streak") == 0 and st_ok.get("advice") is None,
                f"rc={rc_ok} streak={st_ok.get('revise_streak')} adv={st_ok.get('advice')}",
            ))

            # 사례 4: 실패(상한 초과)가 연속 횟수를 끊지 않음: r1 REVISE(1) -> r2 상한 초과(1 유지) -> r3 REVISE(2, redesign)
            mk_t = h236_dir / "h236_t.marker"
            rc_f1, _, st_f1, _ = _run_h236("fl-r1", {"FAKE_TEXT": REVISE_TXT})
            rc_f2, _, st_f2, st_f2_p = _run_h236("fl-r2", {"FAKE_MODE": "sleep", "FAKE_MARKER": str(mk_t)}, cap_s=2)
            rc_f3, _, st_f3, _ = _run_h236("fl-r3", {"FAKE_TEXT": REVISE_TXT})
            rows.append((
                "H236-04 실패 실행으로 연속 횟수 단절 방지: r1 REVISE → r2 상한 초과(1 유지) → r3 REVISE(2, redesign)",
                rc_f1 == 0 and st_f1.get("revise_streak") == 1
                and rc_f2 == 3 and st_f2.get("verdict") is None and st_f2.get("revise_streak") == 1
                and rc_f3 == 0 and st_f3.get("revise_streak") == 2 and st_f3.get("advice") == "redesign"
                and st_f3.get("prev_status") == str(st_f2_p),
                f"f1=({rc_f1},{st_f1.get('revise_streak')}) f2=({rc_f2},{st_f2.get('revise_streak')}) f3=({rc_f3},{st_f3.get('revise_streak')},{st_f3.get('advice')})",
            ))

            # 사례 5: r3 인데 앞선 기록이 없으면 0 이 아니라 null
            rc_gap, _, st_gap, _ = _run_h236("orphan-r3", {"FAKE_TEXT": REVISE_TXT})
            rows.append((
                "H236-05 앞선 기록 미발견 시 최초 오인 방지: r3 이전 파일 없음 → revise_streak null · advice null",
                rc_gap == 0 and "revise_streak" in st_gap and st_gap.get("revise_streak") is None
                and st_gap.get("advice") is None and st_gap.get("prev_status") is None,
                f"rc={rc_gap} streak={st_gap.get('revise_streak')!r} prev={st_gap.get('prev_status')!r}",
            ))

            # 사례 6: 다른 작업(wp10-r2)의 기록이 wp11-other-r3 에 영향을 주지 않음
            (h236_dir / "wp10-r2.md.status.json").write_text(json.dumps({"verdict": "REVISE", "revise_streak": 4}), encoding="utf-8")
            rc_iso, _, st_iso, _ = _run_h236("wp11-iso-r3", {"FAKE_TEXT": REVISE_TXT})
            rows.append((
                "H236-06 다른 작업 기록 혼입 방지: 같은 폴더 wp10-r2 가 wp11-iso-r3 에 영향 없음",
                rc_iso == 0 and "revise_streak" in st_iso and st_iso.get("revise_streak") is None
                and st_iso.get("prev_status") is None,
                f"rc={rc_iso} streak={st_iso.get('revise_streak')!r} prev={st_iso.get('prev_status')!r}",
            ))

            # 사례 7: git 이 아닌 묶음에서 --skip-git-repo-check 부착, .git 이 있으면 미부착
            git_ws = tmp / "git_ws_h236"
            (git_ws / ".git").mkdir(parents=True)
            (git_ws / "sub").mkdir()
            (git_ws / "sub" / "a.txt").write_text("a\n", encoding="utf-8")
            p_nongit = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                 "--out", str(h236_dir / "plan-nongit.md"), "--cwd", str(ws), "--model", "fake-model",
                 "--bin", "toolbin", "--print-plan"],
                capture_output=True, text=True, encoding="utf-8", env=_env(),
            )
            p_git = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                 "--out", str(h236_dir / "plan-git.md"), "--cwd", str(git_ws / "sub"), "--model", "fake-model",
                 "--bin", "toolbin", "--print-plan"],
                capture_output=True, text=True, encoding="utf-8", env=_env(),
            )
            pl_nongit = json.loads(p_nongit.stdout) if p_nongit.returncode == 0 else {}
            pl_git = json.loads(p_git.stdout) if p_git.returncode == 0 else {}
            rows.append((
                "H236-07 비-git 묶음 Codex 실패 방지(HW-50): .git 없으면 --skip-git-repo-check 부착, 상위 .git 있으면 미부착",
                p_nongit.returncode == 0 and "--skip-git-repo-check" in (pl_nongit.get("cmd") or [])
                and p_git.returncode == 0 and "--skip-git-repo-check" not in (pl_git.get("cmd") or []),
                f"nongit={pl_nongit.get('cmd')} git={pl_git.get('cmd')}",
            ))

            # WO-H241 (Fix #3): 고위험 변경 전수 점검 표 부착/생략 및 중복 방지 동작 검증
            m_backend_diff = (
                "+async def acquire_token(lock, cache):\n"
                "+    async with lock:\n"
                "+        if cache.expired():\n"
                "+            return await refresh_auth_token()\n"
                "+        return cache.value\n"
            )
            m_sec_hi, m_trig_hi = rr.build_exhaustive_matrix_section(
                "Review backend token cache concurrency fix", m_backend_diff
            )
            m_sec_benign, m_trig_benign = rr.build_exhaustive_matrix_section(
                "Fix typo in arithmetic helper docstring",
                "+def add(a, b):\n+    return a + b\n",
            )
            m_sec_dedup, m_trig_dedup = rr.build_exhaustive_matrix_section(
                "Review auth change\n\n## 고위험 변경 전수 점검 표\n| a | b |\n",
                m_backend_diff,
            )
            # 실제 CLI 경로 검증: 비-git 정적 묶음의 *.diff 기반 고위험 부착 vs 무위험 미부착
            m_ws_hi = tmp / "h241_ws_hi"
            m_ws_hi.mkdir()
            (m_ws_hi / "change.diff").write_text(m_backend_diff, encoding="utf-8")
            m_out_hi = tmp / "h241_hi.md"
            p_m_hi = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                 "--out", str(m_out_hi), "--cwd", str(m_ws_hi), "--model", "fake-model",
                 "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            m_st_hi = json.loads(Path(str(m_out_hi) + ".status.json").read_text(encoding="utf-8")) \
                if Path(str(m_out_hi) + ".status.json").is_file() else {}
            m_sent_hi = Path(str(m_out_hi) + ".prompt.md").read_text(encoding="utf-8") \
                if Path(str(m_out_hi) + ".prompt.md").is_file() else ""

            m_ws_lo = tmp / "h241_ws_lo"
            m_ws_lo.mkdir()
            (m_ws_lo / "change.diff").write_text("+def add(a, b):\n+    return a + b\n", encoding="utf-8")
            m_out_lo = tmp / "h241_lo.md"
            p_m_lo = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                 "--out", str(m_out_lo), "--cwd", str(m_ws_lo), "--model", "fake-model",
                 "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            m_st_lo = json.loads(Path(str(m_out_lo) + ".status.json").read_text(encoding="utf-8")) \
                if Path(str(m_out_lo) + ".status.json").is_file() else {}
            m_sent_lo = Path(str(m_out_lo) + ".prompt.md").read_text(encoding="utf-8") \
                if Path(str(m_out_lo) + ".prompt.md").is_file() else ""

            rows.append((
                "H241-03 고위험 변경 전수 점검 표(Fix #3): 비-UI 고위험 diff 부착(필수 절·중복 억제·CLI 전달) 및 무위험 diff 생략",
                bool(m_sec_hi) and "인증/권한" in m_trig_hi and "비동기/동시성" in m_trig_hi
                and "### 미확인 칸" in m_sec_hi and "### 범위 밖 발견" in m_sec_hi
                and m_sec_benign == "" and m_trig_benign == []
                and m_sec_dedup == "" and "인증/권한" in m_trig_dedup and "비동기/동시성" in m_trig_dedup
                and p_m_hi.returncode == 0 and bool(m_st_hi.get("matrix_triggers"))
                and "## 고위험 변경 전수 점검 표" in m_sent_hi
                and p_m_lo.returncode == 0 and m_st_lo.get("matrix_triggers") == []
                and "## 고위험 변경 전수 점검 표" not in m_sent_lo,
                f"hi_trig={m_trig_hi} lo_trig={m_trig_benign} dedup={m_trig_dedup} "
                f"cli_hi=({p_m_hi.returncode},{m_st_hi.get('matrix_triggers')}) "
                f"cli_lo=({p_m_lo.returncode},{m_st_lo.get('matrix_triggers')})",
            ))

            # WO-H322: 전수 점검 표는 앞선 판정이 없을 때만 붙는다. 재검토마다 다시 붙으면 회차마다 새 조합을 찾아 끝나지 않는다
            def _run_matrix_round(fname: str, env_extra: dict[str, str], extra: list[str] | None = None, cap: str = "20") -> tuple[int, dict, bool]:
                out_i = tmp / f"{fname}.md"
                pr = subprocess.run(
                    [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"),
                     "--out", str(out_i), "--cwd", str(m_ws_hi), "--model", "fake-model", "--cap-seconds", cap,
                     "--bin", str(tmp / "fake.py"), *(extra or [])],
                    capture_output=True, text=True, encoding="utf-8", env=_env(env_extra),
                )
                st_i = json.loads(Path(str(out_i) + ".status.json").read_text(encoding="utf-8"))
                sent_i = Path(str(out_i) + ".prompt.md").read_text(encoding="utf-8")
                return pr.returncode, st_i, "## 고위험 변경 전수 점검 표" in sent_i

            mr1 = _run_matrix_round("h322mx-r1", {"FAKE_TEXT": REVISE_TXT})
            mr2 = _run_matrix_round("h322mx-r2", {"FAKE_TEXT": REVISE_TXT})
            mr_exp = _run_matrix_round("h322my-again", {"FAKE_TEXT": GOOD}, ["--prev-status", str(tmp / "h322mx-r1.md.status.json")])
            # 1회차가 판정 없이 끝났거나 앞선 기록이 없으면 아직 전수 점검을 한 적이 없으므로 붙인다
            _run_matrix_round("h322mz-r1", {"FAKE_MODE": "sleep", "FAKE_MARKER": str(tmp / "h322mz.marker")}, cap="2")
            mr_fail = _run_matrix_round("h322mz-r2", {"FAKE_TEXT": GOOD})
            mr_miss = _run_matrix_round("h322mw-r2", {"FAKE_TEXT": GOOD})
            # 구조를 다시 짠 뒤에는 표를 다시 붙이되 연속 거부 횟수는 초기화하지 않는다
            mr_re = _run_matrix_round("h322mx-r3", {"FAKE_TEXT": REVISE_TXT}, ["--redesigned"])
            rows.append((
                "H322-M01 전수 점검 표: 첫 판정에만 부착, 재검토는 생략(위험 영역 기록은 유지), 앞선 판정이 없거나 재설계 뒤면 부착(연속 거부 횟수는 유지)",
                mr1[0] == 0 and mr1[2] and mr2[0] == 0 and not mr2[2] and bool(mr2[1].get("matrix_triggers"))
                and mr_exp[0] == 0 and not mr_exp[2] and mr_fail[2] and mr_miss[2]
                and mr_re[0] == 0 and mr_re[2] and mr_re[1].get("revise_streak") == 3,
                f"r1={mr1[2]} r2={mr2[2]} exp={mr_exp[2]} fail={mr_fail[2]} miss={mr_miss[2]} re={mr_re[2]},{mr_re[1].get('revise_streak')}",
            ))

            # WO-H241: 고위험 영역 전수 점검 표 조건부 첨부 + 새 세션 기본값 + 요약 단정 문구 제거
            h241_simple_p = tmp / "h241_simple_prompt.md"
            h241_simple_p.write_text("문서 오탈자와 단순 문자열 포맷 함수를 검토하라. 마지막 줄 '판정: PASS'.\n", encoding="utf-8")
            h241_risk_p = tmp / "h241_risk_prompt.md"
            h241_risk_p.write_text("로그아웃 후 재로그인 시 403 권한 상실과 Promise.allSettled 경합을 store.clear() 기준으로 검토하라.\n", encoding="utf-8")
            out_s = tmp / "h241-simple-r1.md"
            out_r = tmp / "h241-risk-r1.md"
            p_s = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(h241_simple_p),
                 "--out", str(out_s), "--cwd", str(gws), "--model", "fake-model",
                 "--diff-base", base_rev, "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            p_r = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(h241_risk_p),
                 "--out", str(out_r), "--cwd", str(ws), "--model", "fake-model",
                 "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            sent_s = Path(str(out_s) + ".prompt.md").read_text(encoding="utf-8") if Path(str(out_s) + ".prompt.md").is_file() else ""
            sent_r = Path(str(out_r) + ".prompt.md").read_text(encoding="utf-8") if Path(str(out_r) + ".prompt.md").is_file() else ""
            st_s = json.loads(Path(str(out_s) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_s) + ".status.json").is_file() else {}
            st_r = json.loads(Path(str(out_r) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_r) + ".status.json").is_file() else {}
            # diff 만 고위험인 경우(프롬프트는 단순): diff 에서 감지해 자동 첨부해야 함
            gws_risk = tmp / "git_ws_h241_risk"
            gws_risk.mkdir()
            for gcmd in (["init", "-q"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
                subprocess.run(["git", *gcmd], cwd=gws_risk, check=True, capture_output=True)
            (gws_risk / "svc.py").write_text("def noop():\n    return 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=gws_risk, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=gws_risk, check=True, capture_output=True)
            rb_risk = subprocess.run(["git", "rev-parse", "HEAD"], cwd=gws_risk, check=True, capture_output=True, text=True).stdout.strip()
            (gws_risk / "svc.py").write_text("async def login_flow(token):\n    return 401\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=gws_risk, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "risk"], cwd=gws_risk, check=True, capture_output=True)
            out_dr = tmp / "h241-diffrisk-r1.md"
            p_dr = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(h241_simple_p),
                 "--out", str(out_dr), "--cwd", str(gws_risk), "--model", "fake-model",
                 "--diff-base", rb_risk, "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            sent_dr = Path(str(out_dr) + ".prompt.md").read_text(encoding="utf-8") if Path(str(out_dr) + ".prompt.md").is_file() else ""
            st_dr = json.loads(Path(str(out_dr) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_dr) + ".status.json").is_file() else {}
            pl_codex_h241 = plan(tmp, "codex", "h241-pl-cdx")[1].get("cmd") or []
            pl_claude_h241 = plan(tmp, "claude", "h241-pl-cld")[1].get("cmd") or []
            pl_agy_h241 = plan(tmp, "agy", "h241-pl-agy")[1].get("cmd") or []
            no_resume_flags = all(
                flag not in cmd_list
                for cmd_list in (pl_codex_h241, pl_claude_h241, pl_agy_h241)
                for flag in ("--resume", "--continue", "--fork", "--fork-session")
            ) and "--no-session-persistence" in pl_claude_h241
            rows.append((
                "H241-01 단순 변경은 전수 점검 표 미강제 · 고위험(프롬프트/diff)은 1회차 자동 첨부 · 요약만으로 판정 문구 제거 · 새 세션 기본값",
                p_s.returncode == 0
                and "## 고위험 변경 전수 점검 표" not in sent_s
                and st_s.get("matrix_triggers") == []
                and st_s.get("fresh_session") is True
                and "요약만으로 확인이 끝나면 중복 탐색 없이 바로 판정하라" not in sent_s
                and p_r.returncode == 0
                and "## 고위험 변경 전수 점검 표" in sent_r
                and "### 미확인 칸" in sent_r
                and "### 범위 밖 발견" in sent_r
                and set(st_r.get("matrix_triggers") or []) == {"로그인", "인증/권한", "공유 상태", "비동기/동시성"}
                and st_r.get("fresh_session") is True
                and p_dr.returncode == 0
                and "## 고위험 변경 전수 점검 표" in sent_dr
                and {"로그인", "인증/권한", "비동기/동시성"} <= set(st_dr.get("matrix_triggers") or [])
                and no_resume_flags,
                f"s={st_s.get('matrix_triggers')} r={st_r.get('matrix_triggers')} dr={st_dr.get('matrix_triggers')} no_resume={no_resume_flags}",
            ))

            # H241-02 (rev-h241-r1 Finding 1): 오탐 차단(내장 공통 블록, -인가 어미, 쓰기 권한, 세션 분리, test_author, store.py, hunk 401/403 줄번호·무변경 문맥) 및 미탐 보완(camelCase Auth/Permission, authorize, 20KB 뒤 diff, 정적 묶음 *.diff + --deny-read)
            common_txt = (ROOT / "templates" / "quality-review.md").read_text(encoding="utf-8")
            embedded_common = (
                "<!-- quality-review:common:start -->"
                + common_txt.split("<!-- quality-review:common:start -->", 1)[1].split("<!-- quality-review:common:end -->", 1)[0]
                + "<!-- quality-review:common:end -->"
            )
            p_benign = tmp / "h241_benign_embedded.md"
            p_benign.write_text(
                embedded_common
                + "\n\n단순 오타 수정이 회귀인가? test_author 쓰기 권한과 세션 분리, store.py, data-store.md 확인.\n",
                encoding="utf-8",
            )
            out_b = tmp / "h241-benign-r1.md"
            proc_b = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(p_benign),
                 "--out", str(out_b), "--cwd", str(ws), "--model", "fake-model",
                 "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            st_b = json.loads(Path(str(out_b) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_b) + ".status.json").is_file() else {}
            sent_b = Path(str(out_b) + ".prompt.md").read_text(encoding="utf-8") if Path(str(out_b) + ".prompt.md").is_file() else ""

            # 401/403 줄번호 및 20KB 뒤 고위험 diff + 정적 묶음 *.diff
            gws_fp = tmp / "git_ws_h241_fp"
            gws_fp.mkdir()
            for gcmd in (["init", "-q"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
                subprocess.run(["git", *gcmd], cwd=gws_fp, check=True, capture_output=True)
            lines_405 = [f"x_{i} = {i}" for i in range(1, 410)]
            lines_405[0] = "async def untouched_header(): return 0"
            (gws_fp / "big.py").write_text("\n".join(lines_405) + "\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=gws_fp, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=gws_fp, check=True, capture_output=True)
            rb_fp = subprocess.run(["git", "rev-parse", "HEAD"], cwd=gws_fp, check=True, capture_output=True, text=True).stdout.strip()
            lines_405[402] = "x_403 = 999  # benign edit near line 403"
            (gws_fp / "big.py").write_text("\n".join(lines_405) + "\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=gws_fp, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "benign_403"], cwd=gws_fp, check=True, capture_output=True)
            out_fp = tmp / "h241-fp-r1.md"
            proc_fp = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(h241_simple_p),
                 "--out", str(out_fp), "--cwd", str(gws_fp), "--model", "fake-model",
                 "--diff-base", rb_fp, "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            st_fp = json.loads(Path(str(out_fp) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_fp) + ".status.json").is_file() else {}

            # 20KB 이후의 authorize / camelCase checkAuth 변경도 감지해야 함
            (gws_fp / "pad.txt").write_text("p" * 22000 + "\n", encoding="utf-8")
            (gws_fp / "z_auth.js").write_text("function checkAuth() { return authorize(); }\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=gws_fp, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "late_auth"], cwd=gws_fp, check=True, capture_output=True)
            out_late = tmp / "h241-late-r1.md"
            proc_late = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(h241_simple_p),
                 "--out", str(out_late), "--cwd", str(gws_fp), "--model", "fake-model",
                 "--diff-base", rb_fp, "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            st_late = json.loads(Path(str(out_late) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_late) + ".status.json").is_file() else {}

            # 정적 묶음 *.diff 스캔 + --deny-read 제외 확인
            bundle_d = tmp / "h241_bundle"
            bundle_d.mkdir()
            (bundle_d / "web.diff").write_text("--- a/x.js\n+++ b/x.js\n@@ -1,2 +1,2 @@\n-const a = 1;\n+const a = requireAuth();\n", encoding="utf-8")
            out_bd = tmp / "h241-bundle-r1.md"
            proc_bd = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "claude", "--prompt-file", str(h241_simple_p),
                 "--out", str(out_bd), "--cwd", str(bundle_d), "--model", "fake-model",
                 "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": claude_json_ok}),
            )
            st_bd = json.loads(Path(str(out_bd) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_bd) + ".status.json").is_file() else {}
            out_bd_deny = tmp / "h241-bundle-deny-r1.md"
            proc_bd_deny = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "claude", "--prompt-file", str(h241_simple_p),
                 "--out", str(out_bd_deny), "--cwd", str(bundle_d), "--model", "fake-model",
                 "--deny-read", "web.diff", "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": claude_json_ok}),
            )
            st_bd_deny = json.loads(Path(str(out_bd_deny) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_bd_deny) + ".status.json").is_file() else {}

            # Git 저장소 cwd + --diff-base 미지정 시 reports/old.patch(requireAuth) 를 훑어 오탐하지 않아야 함 (rev-h241-r2 F1)
            (gws_fp / "reports").mkdir(exist_ok=True)
            (gws_fp / "reports" / "old.patch").write_text("--- a/x.js\n+++ b/x.js\n@@ -1 +1 @@\n+requireAuth()\n", encoding="utf-8")
            out_repo_nodiff = tmp / "h241-repo-nodiff-r1.md"
            proc_repo_nodiff = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(h241_simple_p),
                 "--out", str(out_repo_nodiff), "--cwd", str(gws_fp), "--model", "fake-model",
                 "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            st_repo_nodiff = json.loads(Path(str(out_repo_nodiff) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_repo_nodiff) + ".status.json").is_file() else {}

            # 정적 묶음 안 무관 오탐(logInfo/401시간/2026-04-01/401/1000/AuthorProfile) 차단 + 미탐 보완(AuthService/AUTH_TOKEN/status_code=403/httpStatus === 401/비인가/인가를/userLogin) 확인 (rev-h241-r2 F2)
            p_r2_neg = tmp / "h241_r2_neg.md"
            p_r2_neg.write_text(
                "logInfo('ok'); logIndex = 1; dialogInfo = 2; designInfo = 3; assignInput = 4; "
                "AuthorProfile AUTHOR_NAME getAuthor coauthor; 401시간 2026-04-01 401/1000 회귀인가?\n",
                encoding="utf-8",
            )
            out_r2_neg = tmp / "h241-r2-neg-r1.md"
            proc_r2_neg = subprocess.run(
                [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(p_r2_neg),
                 "--out", str(out_r2_neg), "--cwd", str(ws), "--model", "fake-model",
                 "--bin", str(tmp / "fake.py")],
                capture_output=True, text=True, encoding="utf-8",
                env=_env({"FAKE_TEXT": GOOD}),
            )
            st_r2_neg = json.loads(Path(str(out_r2_neg) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_r2_neg) + ".status.json").is_file() else {}

            r2_pos_inputs = [
                ("AuthService", "class AuthService: pass", "인증/권한"),
                ("AUTH_TOKEN", "AUTH_TOKEN = 'x'", "인증/권한"),
                ("status_code=403", "HTTPException(status_code=403)", "인증/권한"),
                ("httpStatus===401", "if (httpStatus === 401) {}", "인증/권한"),
                ("비인가", "비인가 접근 차단", "인증/권한"),
                ("인가를", "인가를 우회하는 경로", "인증/권한"),
                ("userLogin", "userLogin()", "로그인"),
            ]
            r2_pos_bad: list[str] = []
            for label, ptxt, want_cat in r2_pos_inputs:
                pf_i = tmp / f"h241_r2_pos_{label}.md"
                pf_i.write_text(ptxt + "\n", encoding="utf-8")
                out_i = tmp / f"h241-r2-pos-{label}-r1.md"
                pr_i = subprocess.run(
                    [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(pf_i),
                     "--out", str(out_i), "--cwd", str(ws), "--model", "fake-model",
                     "--bin", str(tmp / "fake.py")],
                    capture_output=True, text=True, encoding="utf-8",
                    env=_env({"FAKE_TEXT": GOOD}),
                )
                st_i = json.loads(Path(str(out_i) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_i) + ".status.json").is_file() else {}
                if pr_i.returncode != 0 or want_cat not in (st_i.get("matrix_triggers") or []):
                    r2_pos_bad.append(f"{label}:{st_i.get('matrix_triggers')}")

            rows.append((
                "H241-02 트리거 오탐 차단(내장 공통 블록·-인가·쓰기 권한·세션 분리·test_author·store.py·401/403 줄번호·Git 저장소 reports/*.patch·logInfo·401시간) 및 미탐 보완(camelCase/PascalCase/AUTH_TOKEN·status_code=403·비인가/인가를·20KB 뒤 diff·묶음 *.diff+--deny-read)",
                proc_b.returncode == 0 and st_b.get("matrix_triggers") == [] and "## 고위험 변경 전수 점검 표" not in sent_b
                and proc_fp.returncode == 0 and st_fp.get("matrix_triggers") == []
                and proc_late.returncode == 0 and "인증/권한" in (st_late.get("matrix_triggers") or [])
                and proc_bd.returncode == 0 and "인증/권한" in (st_bd.get("matrix_triggers") or [])
                and proc_bd_deny.returncode == 0 and st_bd_deny.get("matrix_triggers") == []
                and proc_repo_nodiff.returncode == 0 and st_repo_nodiff.get("matrix_triggers") == []
                and proc_r2_neg.returncode == 0 and st_r2_neg.get("matrix_triggers") == []
                and not r2_pos_bad,
                f"b={st_b.get('matrix_triggers')} fp={st_fp.get('matrix_triggers')} late={st_late.get('matrix_triggers')} bd={st_bd.get('matrix_triggers')} bd_deny={st_bd_deny.get('matrix_triggers')} repo_nd={st_repo_nodiff.get('matrix_triggers')} r2_neg={st_r2_neg.get('matrix_triggers')} r2_pos_bad={r2_pos_bad}",
            ))

            # ---- WO-H282 HW-54: 고위험 --fallback-ok 동의 대기 재실행 및 0바이트 한도 실패 프롬프트 미보관 ----
            hw54_dir = tmp / "hw54"
            hw54_dir.mkdir()
            hw54_cfg = hw54_dir / "agents.toml"
            hw54_cfg.write_text(
                '[agents.codex]\nfamily = "openai"\nmodel = "m-primary"\neffort = "medium"\nfallback = ["codex:m-fb"]\n',
                encoding="utf-8",
            )
            hw54_fake = hw54_dir / "fake_quota.py"
            hw54_fake.write_text(
                'import os, sys, pathlib\n'
                'args = sys.argv[1:]\n'
                'model = args[args.index("-m") + 1] if "-m" in args else ""\n'
                'out = args[args.index("-o") + 1] if "-o" in args else ""\n'
                'if model == "m-primary" and os.environ.get("FAKE_QUOTA") == "1":\n'
                '    sys.stderr.write("ERROR: You\'ve hit your usage limit.\\n")\n'
                '    if out and os.environ.get("FAKE_ZERO_OUT") == "1":\n'
                '        pathlib.Path(out).write_text("", encoding="utf-8")\n'
                '    sys.exit(1)\n'
                'if out:\n'
                '    pathlib.Path(out).write_text("## 결과\\n\\n지적 없음\\n\\n판정: PASS\\n", encoding="utf-8")\n'
                'sys.exit(0)\n',
                encoding="utf-8",
            )
            hw54_risky = hw54_dir / "risky.md"
            hw54_risky.write_text("로그인 권한 검사 로직을 검토하라. 마지막 줄 '판정: PASS'.\n", encoding="utf-8")

            def _run_hw54(out_p: Path, extra_args: list[str] | None = None, env_extra: dict[str, str] | None = None):
                p_hw = subprocess.run(
                    [sys.executable, str(TOOL), "--agent", "codex", "--prompt-file", str(hw54_risky),
                     "--out", str(out_p), "--cwd", str(ws), "--agents-config", str(hw54_cfg),
                     "--cap-seconds", "60", "--bin", str(hw54_fake), *(extra_args or [])],
                    capture_output=True, text=True, encoding="utf-8",
                    env=_env(env_extra), stdin=subprocess.DEVNULL, timeout=120,
                )
                st_p = Path(str(out_p) + ".status.json")
                try:
                    st_d = json.loads(st_p.read_text(encoding="utf-8")) if st_p.is_file() else {}
                except json.JSONDecodeError:
                    st_d = {}
                return p_hw.returncode, p_hw.stdout + p_hw.stderr, st_d

            # 0바이트 out 이 생성된 동의 대기 정지 → 미동의 재실행 차단(2) → --fallback-ok 재실행 정리 후 대체 통과, 0바이트 실패는 보관 안 함
            arch_a = hw54_dir / "arch_a"
            out_a = hw54_dir / "case-a-r1.md"
            out_a_fb = hw54_dir / "case-a-r1fba.md"
            rc_a1, err_a1, st_a1 = _run_hw54(out_a, ["--archive-prompt", str(arch_a)], {"FAKE_QUOTA": "1", "FAKE_ZERO_OUT": "1"})
            out_a_fb_existed_1 = out_a_fb.exists()
            arch_a_after_fail = sorted(p.name for p in arch_a.iterdir()) if arch_a.is_dir() else []
            rc_a2, _, _ = _run_hw54(out_a, ["--archive-prompt", str(arch_a)], {"FAKE_QUOTA": "1", "FAKE_ZERO_OUT": "1"})
            rc_a3, err_a3, _ = _run_hw54(out_a, ["--fallback-ok", "--archive-prompt", str(arch_a)], {"FAKE_QUOTA": "1", "FAKE_ZERO_OUT": "1"})
            st_a_fb = json.loads(Path(str(out_a_fb) + ".status.json").read_text(encoding="utf-8")) if Path(str(out_a_fb) + ".status.json").is_file() else {}
            arch_a_after_ok = sorted(p.name for p in arch_a.iterdir()) if arch_a.is_dir() else []

            # out 파일이 아예 없는 동의 대기 정지 → --fallback-ok 재실행 정리 후 대체 통과, 0바이트 실패 미보관
            arch_b = hw54_dir / "arch_b"
            out_b = hw54_dir / "case-b-r1.md"
            out_b_fb = hw54_dir / "case-b-r1fba.md"
            rc_b1, err_b1, st_b1 = _run_hw54(out_b, ["--archive-prompt", str(arch_b)], {"FAKE_QUOTA": "1", "FAKE_ZERO_OUT": "0"})
            out_b_existed_1 = out_b.exists()
            arch_b_after_fail = sorted(p.name for p in arch_b.iterdir()) if arch_b.is_dir() else []
            rc_b2, err_b2, _ = _run_hw54(out_b, ["--fallback-ok", "--archive-prompt", str(arch_b)], {"FAKE_QUOTA": "1", "FAKE_ZERO_OUT": "0"})
            arch_b_after_ok = sorted(p.name for p in arch_b.iterdir()) if arch_b.is_dir() else []

            rows.append((
                "HW54-01 고위험 동의 대기 정지(fallback_consent_pending=True · 0바이트 미보관) → 미동의 재실행 종료 2 → --fallback-ok 재실행 정리 후 대체 통과",
                rc_a1 == 1 and st_a1.get("fallback_consent_pending") is True and st_a1.get("valid") is False
                and st_a1.get("prompt_archive") is None and arch_a_after_fail == [] and not out_a_fb_existed_1
                and rc_a2 == 2
                and rc_a3 == 0 and out_a_fb.is_file() and st_a_fb.get("verdict") == "PASS" and st_a_fb.get("model") == "m-fb"
                and arch_a_after_ok == [out_a_fb.name + ".prompt.md"]
                and rc_b1 == 1 and not out_b_existed_1 and st_b1.get("fallback_consent_pending") is True
                and st_b1.get("valid") is False and st_b1.get("prompt_archive") is None and arch_b_after_fail == []
                and rc_b2 == 0 and out_b_fb.is_file() and arch_b_after_ok == [out_b_fb.name + ".prompt.md"],
                f"a=({rc_a1},{st_a1.get('fallback_consent_pending')},{arch_a_after_fail},{rc_a2},{rc_a3},{arch_a_after_ok}) "
                f"b=({rc_b1},{out_b_existed_1},{arch_b_after_fail},{rc_b2},{arch_b_after_ok}) err={err_a3[-180:]!r}",
            ))

            # 일반 leftovers / 비어있지 않은 out / 일반 실패 / 깨진·비객체 status JSON / valid=True / status 없음은 --fallback-ok 에서도 종료 2 유지
            guard_ok = hw54_dir / "guard-ok.md"
            guard_ok.write_text(GOOD, encoding="utf-8")
            Path(str(guard_ok) + ".status.json").write_text(json.dumps({"valid": True}), encoding="utf-8")
            rc_g_ok, _, _ = _run_hw54(guard_ok, ["--fallback-ok"])

            guard_nonempty = hw54_dir / "guard-nonempty.md"
            guard_nonempty.write_text("일부 출력\n", encoding="utf-8")
            Path(str(guard_nonempty) + ".status.json").write_text(
                json.dumps({"fallback_consent_pending": True, "valid": False}), encoding="utf-8"
            )
            rc_g_nonempty, _, _ = _run_hw54(guard_nonempty, ["--fallback-ok"])

            guard_fail = hw54_dir / "guard-fail.md"
            guard_fail.write_text("", encoding="utf-8")
            Path(str(guard_fail) + ".status.json").write_text(json.dumps({"valid": False}), encoding="utf-8")
            rc_g_fail, _, _ = _run_hw54(guard_fail, ["--fallback-ok"])

            guard_badjson = hw54_dir / "guard-badjson.md"
            guard_badjson.write_text("", encoding="utf-8")
            Path(str(guard_badjson) + ".status.json").write_text("{broken", encoding="utf-8")
            rc_g_badjson, _, _ = _run_hw54(guard_badjson, ["--fallback-ok"])

            guard_arrjson = hw54_dir / "guard-arrjson.md"
            guard_arrjson.write_text("", encoding="utf-8")
            Path(str(guard_arrjson) + ".status.json").write_text("[]", encoding="utf-8")
            rc_g_arrjson, _, _ = _run_hw54(guard_arrjson, ["--fallback-ok"])

            guard_validtrue = hw54_dir / "guard-validtrue.md"
            guard_validtrue.write_text("", encoding="utf-8")
            Path(str(guard_validtrue) + ".status.json").write_text(
                json.dumps({"fallback_consent_pending": True, "valid": True}), encoding="utf-8"
            )
            rc_g_validtrue, _, _ = _run_hw54(guard_validtrue, ["--fallback-ok"])

            guard_nostatus = hw54_dir / "guard-nostatus.md"
            Path(str(guard_nostatus) + ".stderr.txt").write_text("prev err\n", encoding="utf-8")
            rc_g_nostatus, _, _ = _run_hw54(guard_nostatus, ["--fallback-ok"])

            rows.append((
                "HW54-02 일반 완료·비어있지 않은 out·일반 실패·깨진/비객체 status·valid=True·status 없음은 --fallback-ok 에서도 종료 2 차단 및 보존",
                [rc_g_ok, rc_g_nonempty, rc_g_fail, rc_g_badjson, rc_g_arrjson, rc_g_validtrue, rc_g_nostatus] == [2] * 7
                and guard_ok.read_text(encoding="utf-8") == GOOD
                and guard_nonempty.read_text(encoding="utf-8") == "일부 출력\n"
                and Path(str(guard_badjson) + ".status.json").read_text(encoding="utf-8") == "{broken"
                and Path(str(guard_nostatus) + ".stderr.txt").read_text(encoding="utf-8") == "prev err\n",
                f"rcs={[rc_g_ok, rc_g_nonempty, rc_g_fail, rc_g_badjson, rc_g_arrjson, rc_g_validtrue, rc_g_nostatus]}",
            ))

            # ---- WO-H282 H-01: Windows NTFS WSL LXSS reparse point snapshot 처리 및 변조 감지 ----
            import hashlib as _hashlib
            import types as _types
            h01_ws = tmp / "h01_ws"
            (h01_ws / ".venv-wsl" / "bin").mkdir(parents=True)
            h01_norm = h01_ws / "normal.txt"
            h01_py = h01_ws / ".venv-wsl" / "bin" / "python"
            h01_fifo = h01_ws / "pipe.fifo"
            h01_norm.write_text("hello\n", encoding="utf-8", newline="\n")
            h01_py.write_text("lxss-placeholder", encoding="utf-8")
            h01_fifo.write_text("fifo-placeholder", encoding="utf-8")
            key_py = os.path.normcase(os.path.abspath(str(h01_py)))
            key_fifo = os.path.normcase(os.path.abspath(str(h01_fifo)))
            mock_state = {"py_reparse": True, "mtime_bump": 0, "open_blocked": 0}
            orig_lstat = rr.os.lstat
            orig_open = open

            def _h01_lstat(path):
                st_real = orig_lstat(path)
                k = os.path.normcase(os.path.abspath(os.fspath(path)))
                if k == key_py and mock_state["py_reparse"]:
                    return _types.SimpleNamespace(
                        st_mode=st_real.st_mode,
                        st_size=st_real.st_size,
                        st_mtime_ns=st_real.st_mtime_ns + mock_state["mtime_bump"],
                        st_ctime_ns=st_real.st_ctime_ns,
                        st_ino=st_real.st_ino,
                        st_reparse_tag=0xA000001D,
                    )
                if k == key_fifo:
                    return _types.SimpleNamespace(
                        st_mode=st_real.st_mode,
                        st_size=st_real.st_size,
                        st_mtime_ns=st_real.st_mtime_ns,
                        st_ctime_ns=st_real.st_ctime_ns,
                        st_ino=st_real.st_ino,
                        st_reparse_tag=0x80000024,
                    )
                return st_real

            def _h01_open(file, *a, **kw):
                if isinstance(file, (str, bytes, os.PathLike)):
                    k = os.path.normcase(os.path.abspath(os.fspath(file)))
                    if (k == key_py and mock_state["py_reparse"]) or k == key_fifo:
                        mock_state["open_blocked"] += 1
                        raise OSError(22, "Invalid argument", str(file))
                return orig_open(file, *a, **kw)

            rr.os.lstat = _h01_lstat
            rr.open = _h01_open
            try:
                snap_before = rr.snapshot(h01_ws)
                snap_same = rr.snapshot(h01_ws)
                mock_state["mtime_bump"] = 1
                snap_meta_changed = rr.snapshot(h01_ws)
                mock_state["py_reparse"] = False
                h01_py.write_text("replaced-regular-file\n", encoding="utf-8", newline="\n")
                snap_replaced = rr.snapshot(h01_ws)
                h01_py.unlink()
                snap_deleted = rr.snapshot(h01_ws)
            finally:
                rr.os.lstat = orig_lstat
                if "open" in rr.__dict__:
                    del rr.__dict__["open"]
            py_fp1 = snap_before.get(".venv-wsl/bin/python", "")
            fifo_fp1 = snap_before.get("pipe.fifo", "")
            norm_hash = _hashlib.sha256(b"hello\n").hexdigest()
            rep_hash = _hashlib.sha256(b"replaced-regular-file\n").hexdigest()
            rows.append((
                "H01-01 WSL LXSS reparse point(0xA000001D/0x80000024) open() 없이 snapshot() 통과 · 메타 변경/일반 파일 교체/삭제 시 변조 감지",
                mock_state["open_blocked"] == 0
                and py_fp1.startswith("reparse:a000001d:")
                and fifo_fp1.startswith("reparse:80000024:")
                and snap_before.get("normal.txt") == norm_hash
                and snap_same == snap_before
                and snap_meta_changed.get(".venv-wsl/bin/python") != py_fp1
                and snap_replaced.get(".venv-wsl/bin/python") == rep_hash
                and snap_replaced.get(".venv-wsl/bin/python") != py_fp1
                and ".venv-wsl/bin/python" not in snap_deleted,
                f"blocked={mock_state['open_blocked']} py1={py_fp1!r} py_rep={snap_replaced.get('.venv-wsl/bin/python')!r}",
            ))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    all_good = True
    for name, good, detail in rows:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}{('  — ' + detail) if detail else ''}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
