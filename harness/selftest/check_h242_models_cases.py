"""하네스 자기 검사: 모델 · 세션 설정 (WO-H242, `/harness-models`).

계약
M 설정 도구 adapters/tools/harness_models.py
  - [agents.<이름>] model · effort · fallback("에이전트:모델" 목록) · [sessions] implementer/reviewer(auto|continue|new)
    를 읽고 검사한다. 형식이 틀린 fallback · 세션 값은 오류, 등록 안 된 fallback 에이전트는 오류.
  - set · slots 는 --apply 가 없으면 diff 만 보이고 파일을 바꾸지 않는다. 저장은 해당 키 줄만 고친다(주석 · 다른 표 보존).
    family · 에이전트 목록은 바꾸지 않는다(등록 안 된 에이전트 거부, 승인 대상이 바뀌는 고침 거부).
W 도구 연결: review_run · codex_audit · delegate_feedback 는 --model · --effort(· 세션)를 생략하면 agents.toml 을 쓴다.
  빈 model 이면 모델 인자를 붙이지 않는다(도구 기본 · claude 는 지금 세션 모델).
Q 한도 초과: fallback 순서대로 한 줄 알림 뒤 다시 실행. 빈 fallback → 멈춤(낮추지 않음). 고위험 → 묻고 멈춤(--fallback-ok 로 동의).
  다음 실행은 주 모델부터, 대체 뒤 주 모델로 돌아오면 알림.
R 승인 지문: model · effort · fallback · [sessions] 변경은 config_version · 실행 계약 드리프트가 아니다. family 변경은 그대로 드리프트.
  예전 판(원시 바이트 해시)으로 저장된 상태도 git 이력의 같은 판으로 대조해 재승인 없이 통과.
U 업그레이드: templates/skills/ 를 .claude/skills · .agents/skills 에 추가 · 갱신, 사용자가 고친 스킬은 건너뜀.
  끝에 빠진 설정 자리를 알리고 비대화 실행은 바꾸지 않음, --config-slots yes 면 빈 자리 추가.

사용: python harness/selftest/check_h242_models_cases.py
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
TOOLS = ROOT / "adapters" / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(ROOT / "harness"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True

import harness_models as hm  # noqa: E402

FAKE_TOOL = r'''import os, sys, pathlib
a = sys.argv[1:]
model = a[a.index("-m") + 1] if "-m" in a else ""
log = os.environ.get("FAKE_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(model + "\n")
sys.stderr.write("model: " + (model or "default-x") + "\n")
if os.environ.get("FAKE_TAMPER") and "-C" in a:
    pathlib.Path(a[a.index("-C") + 1], "TAMPERED.txt").write_text("x", encoding="utf-8")
if os.environ.get("FAKE_RC0_NOVERDICT"):
    sys.stderr.write("note: rate limit exceeded earlier, retried\n")
    pathlib.Path(a[a.index("-o") + 1]).write_text("review text without verdict\n", encoding="utf-8")
    sys.exit(0)
if model in os.environ.get("FAKE_QUOTA_MODELS", "").split(","):
    sys.stderr.write("ERROR: You've hit your usage limit. Try again later.\n")
    sys.exit(1)
if "-o" in a:
    pathlib.Path(a[a.index("-o") + 1]).write_text("검토 내용\n판정: PASS\n", encoding="utf-8")
sys.exit(0)
'''

FAKE_WORKER = r'''import os, sys
a = sys.argv[1:]
model = a[a.index("-m") + 1] if "-m" in a else ""
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as fh:
    fh.write((model or "<none>") + "\n")
if model in os.environ.get("FAKE_QUOTA_MODELS", "").split(","):
    sys.stderr.write("Error: rate limit reached for requests (429)\n")
    sys.exit(1)
if model in os.environ.get("FAKE_MISSING_MODELS", "").split(","):
    sys.stderr.write("error: model_not_found\n")
    sys.exit(4)
sys.stderr.write("other failure at line 429\n")
sys.exit(3)
'''

FAKE_CLAUDE = r'''import json, os, sys
a = sys.argv[1:]
model = a[a.index("--model") + 1] if "--model" in a else ""
log = os.environ.get("FAKE_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write((model or "<none>") + "\n")
if model in os.environ.get("FAKE_QUOTA_MODELS", "").split(","):
    msg = os.environ.get("FAKE_CLAUDE_LIMIT_MSG", "You've hit your 5-hour limit · resets 12pm (Asia/Seoul)")
    mode = os.environ.get("FAKE_CLAUDE_LIMIT_MODE", "stream_exit1")
    if mode == "stderr_exit1":
        sys.stderr.write(msg + "\n")
        sys.exit(1)
    print(json.dumps({"type": "system", "model": model or "c-primary", "session_id": "s1"}))
    print(json.dumps({"type": "result", "is_error": True, "result": msg, "session_id": "s1"}))
    sys.exit(0 if mode == "stream_exit0" else 1)
print(json.dumps({"type": "system", "model": model or "c-default", "session_id": "s2"}))
print(json.dumps({"type": "result", "is_error": False, "result": "검토 내용\n판정: PASS\n", "session_id": "s2"}))
sys.exit(0)
'''


def run(cmd: list[str], cwd: Path | None = None, env: dict | None = None, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env={**os.environ, **(env or {}), "PYTHONDONTWRITEBYTECODE": "1", "HARNESS_LIVE_DISABLE": "1"},
                          timeout=timeout, stdin=subprocess.DEVNULL)


def git(cwd: Path, *a: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def init_repo(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)
    for c in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"],
              ["config", "core.autocrlf", "false"]):
        git(p, *c)


AGENTS = """# 머리 주석
[agents.human]
family = "human"

[agents.codex]
family = "openai"
model = "m-primary"
effort = "high"
fallback = ["codex:m-fb"]
# codex 메모

[agents.claude]
family = "anthropic"
model = ""

[sessions]
implementer = "continue"
reviewer = "auto"
"""


def _force_rmtree(path: Path) -> None:
    """읽기 전용 git 개체 파일까지 지운다 (Windows 에서 ignore_errors 는 임시 폴더를 남긴다)."""
    import stat

    def _onerror(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_onerror)


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), str(detail).replace("\n", " | ")[:300]))

    base = Path(tempfile.mkdtemp(prefix="h242-"))
    try:
        cfg_file = base / "agents.toml"
        cfg_file.write_text(AGENTS, encoding="utf-8", newline="\n")
        cfg = hm.load_config(cfg_file)

        # ── M: 설정 도구 ──
        errs, _ = hm.validate(cfg)
        case("M01 정상 설정: 오류 0 · model/effort/fallback/세션 해석",
             not errs and hm.agent_defaults(cfg, "codex") == ("m-primary", "high")
             and hm.fallback_chain(cfg, "codex") == [("codex", "m-fb", "high")]
             and hm.session_mode(cfg, "implementer") == "continue" and hm.agent_defaults(cfg, "claude") == ("", ""),
             f"errs={errs}")
        bad_cfg = base / "bad.toml"
        bad_cfg.write_text(AGENTS.replace('["codex:m-fb"]', '["m-fb", "ghost:x"]').replace('"continue"', '"sometimes"'),
                           encoding="utf-8", newline="\n")
        b_errs, _ = hm.validate(hm.load_config(bad_cfg))
        case("M02 잘못된 fallback 형식 · 등록 안 된 fallback 에이전트 · 잘못된 세션 값 → 각각 오류",
             any("'에이전트:모델'" in e for e in b_errs) and any("ghost" in e for e in b_errs)
             and any("[sessions].implementer" in e for e in b_errs), b_errs)

        tool = [PY, str(TOOLS / "harness_models.py"), "--config", str(cfg_file)]
        before = cfg_file.read_bytes()
        r = run([*tool, "set", "--agent", "codex", "--model", "m-new", "--fallback", "claude:m-c"])
        case("M03 set 미리보기: diff · 한도 설명 출력, 파일 그대로",
             r.returncode == 0 and '+model = "m-new"' in r.stdout and "한도에 걸리면 이렇게 됩니다" in r.stdout
             and cfg_file.read_bytes() == before, r.stdout[-300:] + r.stderr)
        r = run([*tool, "set", "--agent", "codex", "--model", "m-new", "--session-reviewer", "new", "--apply"])
        after = cfg_file.read_text(encoding="utf-8")
        changed = [ln for ln in after.splitlines() if ln not in AGENTS.splitlines()]
        case("M04 set --apply: 해당 줄만 바뀜(주석 · 다른 표 보존)",
             r.returncode == 0 and sorted(changed) == ['model = "m-new"', 'reviewer = "new"']
             and "# codex 메모" in after and "# 머리 주석" in after, f"changed={changed} {r.stderr}")
        r = run([*tool, "set", "--agent", "ghost", "--model", "x", "--apply"])
        case("M05 등록 안 된 에이전트 set → 거부(종료 1), 파일 그대로",
             r.returncode == 1 and cfg_file.read_text(encoding="utf-8") == after, r.stderr)
        case("M06 승인 대상(family)이 바뀌는 고침은 거부",
             hm.verify_rewrite(after, after.replace('family = "openai"', 'family = "x"')) is not None
             and hm.verify_rewrite(after, after.replace('"m-new"', '"m-z"')) is None)
        slots_cfg = base / "slots.toml"
        slots_cfg.write_text('[agents.human]\nfamily = "human"\n\n[agents.codex]\nfamily = "openai"\n',
                             encoding="utf-8", newline="\n")
        st = [PY, str(TOOLS / "harness_models.py"), "--config", str(slots_cfg), "slots"]
        r1 = run(st)
        unchanged = slots_cfg.read_text(encoding="utf-8").count("model") == 0
        r2 = run([*st, "--apply"])
        r3 = run([*st, "--apply"])
        doc = hm.load_config(slots_cfg)
        case("M07 slots: 미리보기는 그대로 · --apply 는 빈 자리만(사람 제외) · 두 번째는 바뀔 것 없음",
             r1.returncode == 0 and unchanged and r2.returncode == 0 and "바뀔 것 없음" in r3.stdout
             and doc["agents"]["codex"]["has"] == {"model": True, "effort": True, "fallback": True}
             and not doc["agents"]["human"]["has"]["model"] and hm.session_mode(doc, "reviewer") == "auto"
             and not hm.missing_slots(doc), r3.stdout)

        # ── W · Q: review_run ──
        cfg_file.write_text(AGENTS, encoding="utf-8", newline="\n")
        fake = base / "fake_tool.py"
        fake.write_text(FAKE_TOOL, encoding="utf-8")
        bundle = base / "bundle"
        bundle.mkdir()
        (bundle / "evidence.md").write_text("근거\n", encoding="utf-8")
        prompt = base / "prompt.md"
        prompt.write_text("변경을 검토하라. 마지막 줄에 판정을 쓴다.\n", encoding="utf-8")
        rr = [PY, str(TOOLS / "review_run.py"), "--prompt-file", str(prompt), "--cwd", str(bundle),
              "--agents-config", str(cfg_file), "--cap-seconds", "120"]
        out_dir = base / "out"
        out_dir.mkdir()

        def plan(*extra: str) -> dict:
            p = run([*rr, *extra, "--print-plan"])
            try:
                return json.loads(p.stdout.strip().splitlines()[-1])
            except Exception:
                return {"err": p.stdout + p.stderr}

        p1 = plan("--agent", "codex", "--out", str(out_dir / "p1.md"))
        c1 = p1.get("cmd", [])
        case("W01 review_run: --model 생략 → agents.toml codex model · effort · fallback 을 계획에",
             "-m" in c1 and c1[c1.index("-m") + 1] == "m-primary" and "model_reasoning_effort=high" in c1
             and p1.get("model_source") == "config" and p1.get("fallback") == ["codex:m-fb"], p1)
        p2 = plan("--agent", "codex", "--out", str(out_dir / "p2.md"), "--model", "m-arg", "--effort", "low")
        c2 = p2.get("cmd", [])
        case("W02 review_run: 명시한 --model · --effort 가 설정보다 앞섬",
             c2[c2.index("-m") + 1] == "m-arg" and "model_reasoning_effort=low" in c2, c2)
        p3 = plan("--agent", "claude", "--out", str(out_dir / "p3.md"), "--bin", "toolbin")
        case("W03 review_run: claude model 이 비면 --model 을 붙이지 않음(지금 세션 모델)",
             p3.get("cmd") and "--model" not in p3["cmd"] and p3.get("model_source") == "session", p3)

        log = base / "calls.log"
        env_q = {"FAKE_QUOTA_MODELS": "m-primary", "FAKE_LOG": str(log)}
        rq = run([*rr, "--agent", "codex", "--out", str(out_dir / "rv-r1.md"), "--bin", str(fake)], env=env_q)
        fb_out = out_dir / "rv-r1fba.md"
        st_primary = json.loads((out_dir / "rv-r1.md.status.json").read_text(encoding="utf-8"))
        st_fb = json.loads(Path(str(fb_out) + ".status.json").read_text(encoding="utf-8")) if fb_out.exists() else {}
        notice = [ln for ln in rq.stderr.splitlines() if ln.startswith("한도 초과")]
        case("Q01 codex 한도 초과 → 설정 대체 codex:m-fb 로 한 번 더 실행, 한 줄 알림, 새 결과 이름 · 종료 0",
             rq.returncode == 0 and len(notice) == 1 and "codex:m-primary → 설정 대체 codex:m-fb" in notice[0]
             and st_primary.get("quota_exhausted") is True and st_primary.get("fallback_next", {}).get("model") == "m-fb"
             and st_fb.get("verdict") == "PASS" and st_fb.get("model") == "m-fb" and st_fb.get("fallback_depth") == 1
             and log.read_text(encoding="utf-8").split() == ["m-primary", "m-fb"],
             f"rc={rq.returncode} notice={notice} err={rq.stderr[-300:]}")
        rback = run([*rr, "--agent", "codex", "--out", str(out_dir / "rv-r2.md"), "--bin", str(fake),
                     "--prev-status", str(fb_out) + ".status.json"], env={"FAKE_LOG": str(log)})
        st_back = json.loads((out_dir / "rv-r2.md.status.json").read_text(encoding="utf-8"))
        case("Q02 다음 실행은 주 모델부터 · 한도가 풀리면 주 모델로 돌아왔다고 알림",
             rback.returncode == 0 and st_back.get("model") == "m-primary" and "주 모델로 돌아왔다" in rback.stderr,
             rback.stderr[-300:])

        empty_cfg = base / "empty_fb.toml"
        empty_cfg.write_text(AGENTS.replace('fallback = ["codex:m-fb"]', "fallback = []"), encoding="utf-8", newline="\n")
        log.unlink()
        re_ = run([*rr[:-4], "--agents-config", str(empty_cfg), "--cap-seconds", "120", "--agent", "codex",
                   "--out", str(out_dir / "ef-r1.md"), "--bin", str(fake)], env=env_q)
        case("Q03 빈 fallback: 한도 초과면 멈추고 알림(종료 1) · 다른 모델로 낮추지 않음",
             re_.returncode == 1 and "자동으로 낮추지 않는다" in re_.stderr and not (out_dir / "ef-r1fba.md").exists()
             and log.read_text(encoding="utf-8").split() == ["m-primary"], re_.stderr[-300:])

        risky = base / "risky.md"
        risky.write_text("로그인 세션과 인증 권한 검사 로직을 바꾼 변경을 검토하라.\n", encoding="utf-8")
        rr_risky = [x if x != str(prompt) else str(risky) for x in rr]
        rh = run([*rr_risky, "--agent", "codex", "--out", str(out_dir / "hr-r1.md"), "--bin", str(fake)], env=env_q)
        rh_ok = run([*rr_risky, "--agent", "codex", "--out", str(out_dir / "hr-r1b.md"), "--bin", str(fake),
                     "--fallback-ok"], env=env_q)
        case("Q04 고위험 변경: 대체로 자동 전환하지 않고 묻는다(종료 1) · --fallback-ok 동의 뒤에는 대체 실행",
             rh.returncode == 1 and "고위험 변경" in rh.stderr and not (out_dir / "hr-r1fba.md").exists()
             and rh_ok.returncode == 0 and (out_dir / "hr-r1bfba.md").exists(), rh.stderr[-200:] + rh_ok.stderr[-200:])

        case("F1a 한도 판단은 오류 문맥만: 줄 번호 429 · 도메인 '한도' · 'quota' 낱말은 아님, 실제 한도 문구는 맞음",
             not any(hm.is_quota_failure(t) for t in ("File src.py, line 429", "x.py:429: assert", "대출 한도 계산 오류",
                                                     "quota field is missing", "0.429 ms",
                                                     "5-hour limit setting", "session limit config", "weekly limit field",
                                                     "hit your limitation", "rate limit configuration", "usage limit docs"))
             and all(hm.is_quota_failure(t) for t in ("ERROR: You've hit your usage limit", "HTTP 429 Too Many Requests",
                                                     "status: 429", "insufficient_quota", "usage_limit_reached",
                                                     "사용 한도를 초과했습니다", "Rate limit exceeded",
                                                     "You've hit your 5-hour limit · resets 12pm (Asia/Seoul)",
                                                     "You've hit your session limit · resets 3pm (UTC)",
                                                     "You've hit your weekly limit · resets Monday 9am",
                                                     "You've hit your daily limit · resets midnight",
                                                     "You've hit your monthly limit · resets 1st",
                                                     "You've hit your rate limit",
                                                     "You've hit your spending limit",
                                                     "5-hour limit reached",
                                                     "session limit exceeded",
                                                     "weekly limit hit",
                                                     "12-hour limit reached",
                                                     "spending limit exceeded")))
        # ── WO-H247: claude 모델은 이 PC 의 사용 기록에서 (실제로 답한 이름만, 최근 순)
        logs = base / "cc" / "projects" / "p"
        logs.mkdir(parents=True)
        def _msg(kind: str, model: str, text: str = "") -> str:
            return json.dumps({"type": kind, "message": {"role": kind, "model": model, "content": [{"type": "text", "text": text}]}})
        (logs / "old.jsonl").write_text(_msg("assistant", "m-old") + "\n", encoding="utf-8")
        (logs / "new.jsonl").write_text("\n".join([
            _msg("assistant", "m-new"), _msg("assistant", "<synthetic>"), _msg("user", "m-user"),
            _msg("assistant", "m-new", 'said "model":"m-quoted"'), "{broken \"assistant\" \"model\""]) + "\n", encoding="utf-8")
        os.utime(logs / "old.jsonl", (1, 1))
        big = base / "cc_big" / "projects"
        big.mkdir(parents=True)
        (big / "a.jsonl").write_text(_msg("assistant", "m-before-image") + "\n" + _msg("user", "m-user", "x" * 300_000) + "\n", encoding="utf-8")
        (big / "b.jsonl").write_text(_msg("assistant", "m-long-answer", "x" * 300_000) + "\n", encoding="utf-8")
        case("L03 큰 첨부나 긴 답이 파일 끝에 있어도 답한 모델을 찾는다",
             set(hm.recent_claude_models(big)) == {"m-before-image", "m-long-answer"}, str(hm.recent_claude_models(big)))
        r_cc = run([*tool, "models", "--agent", "claude"], env={**os.environ, "CLAUDE_CONFIG_DIR": str(base / "cc")})
        r_none = run([*tool, "models", "--agent", "claude"], env={**os.environ, "CLAUDE_CONFIG_DIR": str(base / "none")})
        listed = [ln.strip() for ln in r_cc.stdout.splitlines() if ln.startswith("  ")]
        case("L01 claude 모델 목록 = 사용 기록에서 실제로 답한 모델(최근 순) · 인용 · 합성 · 사용자 줄 제외 · 기록 없으면 확인 방법 안내",
             listed == ["m-new", "m-old"] and "목록 없음" in r_none.stdout and "--probe" in r_none.stdout,
             f"{r_cc.stdout} {r_none.stdout}")
        case("L02 claude 짧은 별칭은 경고, 전체 이름은 경고 없음",
             [bool([w for w in hm.validate({"raw": {"agents": {"claude": {"family": "anthropic", "model": m}}}})[1] if "별칭" in w])
              for m in ("opus", "Opus", "claude-x-1")] == [True, True, False])

        # ── Q: claude 실제 한도 문구 → fallback 끝까지 (review_run) ──
        claude_cfg = base / "claude_fb.toml"
        claude_cfg.write_text(
            '[agents.human]\nfamily = "human"\n\n'
            '[agents.claude]\nfamily = "anthropic"\nmodel = "c-primary"\nfallback = ["claude:c-fb"]\n\n'
            '[sessions]\nimplementer = "auto"\nreviewer = "auto"\n',
            encoding="utf-8",
            newline="\n",
        )
        fake_claude = base / "fake_claude.py"
        fake_claude.write_text(FAKE_CLAUDE, encoding="utf-8", newline="\n")
        rr_claude = [PY, str(TOOLS / "review_run.py"), "--agent", "claude", "--prompt-file", str(prompt),
                     "--cwd", str(bundle), "--agents-config", str(claude_cfg), "--cap-seconds", "120",
                     "--bin", str(fake_claude)]
        claude_limit_cases = [
            ("5h", "You've hit your 5-hour limit · resets 12pm (Asia/Seoul)", "stream_exit1"),
            ("sess", "You've hit your session limit · resets 3pm (UTC)", "stream_exit0"),
            ("wk", "You've hit your weekly limit · resets Monday 9am", "stderr_exit1"),
        ]
        claude_ok = True
        claude_details: list[str] = []
        for tag, msg, mode in claude_limit_cases:
            clog = base / f"claude-{tag}.log"
            cout = out_dir / f"cl-{tag}-r1.md"
            cfbout = out_dir / f"cl-{tag}-r1fba.md"
            rc = run([*rr_claude, "--out", str(cout)],
                     env={"FAKE_LOG": str(clog), "FAKE_QUOTA_MODELS": "c-primary",
                          "FAKE_CLAUDE_LIMIT_MSG": msg, "FAKE_CLAUDE_LIMIT_MODE": mode})
            c_prim = json.loads(Path(str(cout) + ".status.json").read_text(encoding="utf-8")) if Path(str(cout) + ".status.json").is_file() else {}
            c_fb = json.loads(Path(str(cfbout) + ".status.json").read_text(encoding="utf-8")) if Path(str(cfbout) + ".status.json").is_file() else {}
            c_notices = [ln for ln in rc.stderr.splitlines() if ln.startswith("한도 초과")]
            c_calls = clog.read_text(encoding="utf-8").split() if clog.is_file() else []
            one_ok = (rc.returncode == 0 and len(c_notices) == 1
                      and "claude:c-primary → 설정 대체 claude:c-fb" in c_notices[0]
                      and c_prim.get("quota_exhausted") is True
                      and c_prim.get("fallback_next", {}).get("model") == "c-fb"
                      and c_fb.get("verdict") == "PASS" and c_fb.get("model") == "c-fb"
                      and c_fb.get("fallback_depth") == 1
                      and c_calls == ["c-primary", "c-fb"])
            claude_ok &= one_ok
            if not one_ok:
                claude_details.append(f"{tag}:rc={rc.returncode} notices={c_notices} calls={c_calls} prim={c_prim.get('quota_exhausted')} fb={c_fb.get('verdict')} err={rc.stderr[-200:]}")
        case("Q01b claude 실제 한도 문구 3종(5-hour · session · weekly) → fallback 전환 · PASS · 한 줄 알림 · 종료 0",
             claude_ok, " ; ".join(claude_details))
        (bundle / "audit-me.md").write_text("상태: 로그인 권한 정리 끝\n", encoding="utf-8")
        rda = run([PY, str(TOOLS / "review_run.py"), "--agent", "claude", "--doc-audit", "audit-me.md", "--cwd", str(bundle),
                   "--agents-config", str(claude_cfg), "--bin", str(fake_claude), "--out", str(out_dir / "da-r1.md")],
                  env={"FAKE_QUOTA_MODELS": "c-primary"})
        da_fb = Path(str(out_dir / "da-r1fba.md") + ".status.json")
        da_doc = json.loads(da_fb.read_text(encoding="utf-8")) if da_fb.is_file() else {}
        (bundle / "audit-me.md").unlink()
        case("L04 문서 감사 중 한도 → 대체 모델도 같은 문서를 감사하고 메모 안내로 끝남",
             rda.returncode == 0 and da_doc.get("doc_audit") == ["audit-me.md"] and da_doc.get("model") == "c-fb"
             and "mark.py note" in rda.stderr and "mark.py review" not in rda.stderr, rda.stderr[-300:])
        rt = run([*rr, "--agent", "codex", "--out", str(out_dir / "tp-r1.md"), "--bin", str(fake)],
                 env={**env_q, "FAKE_TAMPER": "1"})
        (bundle / "TAMPERED.txt").unlink(missing_ok=True)
        rn = run([*rr, "--agent", "codex", "--out", str(out_dir / "nv-r1.md"), "--bin", str(fake)],
                 env={"FAKE_RC0_NOVERDICT": "1"})
        st_t = json.loads((out_dir / "tp-r1.md.status.json").read_text(encoding="utf-8"))
        case("F1b 작업 폴더 변경 · 판정 줄 없음(도구 종료 0)은 한도 문구가 있어도 대체 실행하지 않음",
             rt.returncode == 1 and "작업 폴더 변경" in rt.stderr and not (out_dir / "tp-r1fba.md").exists()
             and not st_t.get("quota_exhausted") and rn.returncode == 1 and not (out_dir / "nv-r1fba.md").exists(),
             rt.stderr[-200:] + rn.stderr[-200:])
        two_cfg = base / "two_fb.toml"
        two_cfg.write_text(AGENTS.replace('["codex:m-fb"]', '["codex:m-fb", "codex:m-fb2"]'), encoding="utf-8", newline="\n")
        rr_two = [x if x != str(cfg_file) else str(two_cfg) for x in rr]
        r2s = run([*rr_two, "--agent", "codex", "--out", str(out_dir / "two-r1.md"), "--bin", str(fake)],
                  env={"FAKE_QUOTA_MODELS": "m-primary,m-fb"})
        case("F4a 대체 2단계: 결과 이름은 two-r1fba → two-r1fbb (꼬리 중복 없음) · 두 번째 대체로 통과",
             r2s.returncode == 0 and (out_dir / "two-r1fbb.md").is_file() and not list(out_dir.glob("two-r1fbafb*")),
             r2s.stderr[-300:])
        import review_run as rvr  # noqa: E402
        import codex_audit as cda  # noqa: E402
        case("F4b 대체 결과 이름 계산: 이미 붙은 fb<문자> · .fallback<N> 꼬리를 떼고 다시 붙임",
             rvr._fallback_out(Path("rv-r1fba.md"), 2).name == "rv-r1fbb.md"
             and rvr._fallback_out(Path("x.md"), 1).name == "x.fallback1.md"
             and rvr._fallback_out(Path("x.fallback1.md"), 2).name == "x.fallback2.md"
             and cda._fallback_out(Path("audit.fallback1.md"), 2).name == "audit.fallback2.md")
        case("F4c 모델 불일치: 등급이 붙거나 빠진 이름(부분 일치)도 불일치, 제공자 접두 · 날짜 꼬리 · 짧은 별칭은 같음",
             hm.model_mismatch("gpt-x", "gpt-x-mini") and hm.model_mismatch("o9-pro", "o9")
             and not hm.model_mismatch("m-a", "M-A") and not hm.model_mismatch("prov/m-a-20250101", "m-a")
             and not hm.model_mismatch("sonnet", "claude-sonnet-9-20990101")
             and hm.reported_model("codex", "workdir: x\nmodel: m-z\n") == "m-z")

        # ── HW-55: --agent agy 실제 모델 추출 · status['model_actual'] · 불일치 알림 ──
        agy_pos = [
            ("2026-12-28 INFO model=m-kv effort=high\n", "m-kv"),
            ('2026-12-28 INFO model="m-quoted" effort="high"\n', "m-quoted"),
            ("model: m-colon\n", "m-colon"),
            ('2026-12-28 INFO {"type": "init", "model": "m-json"}\n', "m-json"),
            ("2026-12-28 INFO Using model m-phrase.\n", "m-phrase"),
            ('2026-12-28 INFO Selected model "prov/m-sel-20250101"\n', "prov/m-sel-20250101"),
            ("2026-12-28 INFO requested_model=m-req actual_model=m-act\n", "m-act"),
            ("2026-12-28 INFO model_id=m-id-1\n", "m-id-1"),
        ]
        agy_neg = [
            "",
            "start\nCreated conversation 11111111-2222-3333-4444-555555555555\n",
            "ERROR: model_not_found\n",
            "INFO selected model is not available\nmodel: null\n",
            'INFO {"model": ""}\n',
            "INFO args: --model m-flag-only\n",
        ]
        agy_pos_got = [(hm.reported_model("agy", "", "", txt), want) for txt, want in agy_pos]
        agy_neg_got = [hm.reported_model("agy", "", "", txt) for txt in agy_neg]
        agy_stderr_fb = hm.reported_model("agy", "2026-12-28 INFO model=m-from-stderr\n")
        case("HW55-01 reported_model('agy', ...): 다양한 로그 패턴 추출 · log 비면 stderr 폴백 · 없으면 None",
             all(got == want for got, want in agy_pos_got)
             and all(x is None for x in agy_neg_got)
             and agy_stderr_fb == "m-from-stderr",
             f"pos={agy_pos_got} neg={agy_neg_got} fb={agy_stderr_fb!r}")

        fake_agy = base / "fake_agy.py"
        fake_agy.write_text(
            'import os, sys, pathlib\n'
            'a = sys.argv[1:]\n'
            'log = a[a.index("--log-file") + 1] if "--log-file" in a else ""\n'
            'if log:\n'
            '    pathlib.Path(log).write_text(os.environ.get("FAKE_AGY_LOG", "start\\n"), encoding="utf-8")\n'
            'sys.stdout.write("검토 내용\\n판정: PASS\\n")\n'
            'sys.exit(0)\n',
            encoding="utf-8",
            newline="\n",
        )
        rr_agy = [*rr, "--agent", "agy", "--model", "m-agy-req", "--bin", str(fake_agy)]
        r_agy_ok = run([*rr_agy, "--out", str(out_dir / "agy-match.md")],
                       env={"FAKE_AGY_LOG": "Created conversation 11111111-2222-3333-4444-555555555555\n2026-12-28 INFO model=m-agy-req\n"})
        st_agy_ok = json.loads((out_dir / "agy-match.md.status.json").read_text(encoding="utf-8")) if (out_dir / "agy-match.md.status.json").is_file() else {}
        r_agy_mis = run([*rr_agy, "--out", str(out_dir / "agy-mismatch.md")],
                        env={"FAKE_AGY_LOG": '2026-12-28 INFO {"type": "init", "model": "m-agy-other"}\n'})
        st_agy_mis = json.loads((out_dir / "agy-mismatch.md.status.json").read_text(encoding="utf-8")) if (out_dir / "agy-mismatch.md.status.json").is_file() else {}
        r_agy_none = run([*rr_agy, "--out", str(out_dir / "agy-nomodel.md")],
                         env={"FAKE_AGY_LOG": "start\nno model line\n"})
        st_agy_none = json.loads((out_dir / "agy-nomodel.md.status.json").read_text(encoding="utf-8")) if (out_dir / "agy-nomodel.md.status.json").is_file() else {}
        case("HW55-02 review_run --agent agy: status['model_actual'] 기록 및 요청 모델 불일치 비차단 알림",
             r_agy_ok.returncode == 0 and st_agy_ok.get("model_actual") == "m-agy-req"
             and st_agy_ok.get("session_id") == "11111111-2222-3333-4444-555555555555"
             and "다르다" not in r_agy_ok.stderr
             and r_agy_mis.returncode == 0 and st_agy_mis.get("model_actual") == "m-agy-other"
             and "m-agy-req" in r_agy_mis.stderr and "m-agy-other" in r_agy_mis.stderr and "다르다" in r_agy_mis.stderr
             and r_agy_none.returncode == 0 and st_agy_none.get("model_actual") is None
             and "다르다" not in r_agy_none.stderr,
             f"ok=({r_agy_ok.returncode},{st_agy_ok.get('model_actual')}) "
             f"mis=({r_agy_mis.returncode},{st_agy_mis.get('model_actual')},{r_agy_mis.stderr[-200:]!r}) "
             f"none=({r_agy_none.returncode},{st_agy_none.get('model_actual')})")
        decl = base / "decl.md"
        decl.write_text("- 등급: T2 · 위험도 높음\n변경을 검토하라.\n", encoding="utf-8")
        rr_decl = [x if x != str(prompt) else str(decl) for x in rr]
        rdh = run([*rr_decl, "--agent", "codex", "--out", str(out_dir / "dh-r1.md"), "--bin", str(fake)], env=env_q)
        case("F2e review_run: 지시에 '위험도 높음' 이 적혀 있으면 대체 전에 묻는다",
             rdh.returncode == 1 and "고위험" in rdh.stderr and not (out_dir / "dh-r1fba.md").exists(), rdh.stderr[-200:])

        # ── W · Q: codex_audit ──
        ws = base / "ws"
        init_repo(ws)
        (ws / "README.md").write_text("x\n", encoding="utf-8")
        git(ws, "add", "-A")
        git(ws, "commit", "-qm", "init")
        ca = [PY, str(TOOLS / "codex_audit.py"), "--workspace", str(ws), "--prompt-file", str(prompt),
              "--codex-bin", str(fake), "--agents-config", str(cfg_file)]
        pa = run([*ca, "--out", str(out_dir / "a-plan.md"), "--print-plan"])
        try:
            ca_cmd = json.loads(pa.stdout.strip().splitlines()[-1])["cmd"]
        except Exception:
            ca_cmd = []
        case("W04 codex_audit: --model 생략 → agents.toml codex model · effort · stdin('-')",
             "-m" in ca_cmd and ca_cmd[ca_cmd.index("-m") + 1] == "m-primary"
             and "model_reasoning_effort=high" in ca_cmd and ca_cmd[-1] == "-",
             ca_cmd)
        log.unlink(missing_ok=True)
        ra = run([*ca, "--out", str(out_dir / "audit.md")], env=env_q)
        case("Q05 codex_audit 한도 초과 → codex:m-fb 로 <out>.fallback1 에 다시 실행 · 한 줄 알림 · 종료 0",
             ra.returncode == 0 and (out_dir / "audit.fallback1.md").is_file()
             and sum(ln.startswith("한도 초과") for ln in ra.stderr.splitlines()) == 1
             and log.read_text(encoding="utf-8").split() == ["m-primary", "m-fb"], ra.stderr[-300:])
        ra_e = run([*ca[:-2], "--agents-config", str(empty_cfg), "--out", str(out_dir / "audit-e.md")], env=env_q)
        case("Q06 codex_audit 빈 fallback → 종료 1 · 낮추지 않음",
             ra_e.returncode == 1 and "자동으로 낮추지 않는다" in ra_e.stderr
             and not (out_dir / "audit-e.fallback1.md").exists(), ra_e.stderr[-200:])

        # ── 회귀 검사: F1-dup-matrix · F2-audit-high-risk · F3-audit-effort ──
        dup_matrix_p = base / "dup_matrix.md"
        dup_matrix_p.write_text(
            "로그인 세션과 인증 권한 검사 로직 변경을 검토하라.\n\n## 고위험 변경 전수 점검 표\n| 동작 | 조건 |\n",
            encoding="utf-8",
            newline="\n",
        )
        rr_dup = [x if x != str(prompt) else str(dup_matrix_p) for x in rr]
        log.unlink(missing_ok=True)
        r_f1_no = run([*rr_dup, "--agent", "codex", "--out", str(out_dir / "f1-r1.md"), "--bin", str(fake)], env=env_q)
        f1_calls_no = log.read_text(encoding="utf-8").split() if log.is_file() else []
        f1_st = json.loads((out_dir / "f1-r1.md.status.json").read_text(encoding="utf-8")) if (out_dir / "f1-r1.md.status.json").is_file() else {}
        f1_sent = (out_dir / "f1-r1.md.prompt.md").read_text(encoding="utf-8") if (out_dir / "f1-r1.md.prompt.md").is_file() else ""
        r_f1_ok = run([*rr_dup, "--agent", "codex", "--out", str(out_dir / "f1-r1b.md"), "--bin", str(fake),
                       "--fallback-ok"], env=env_q)
        case("F1-dup-matrix 중복 점검 표가 있어도 고위험 trigger 보존 · 동의 없으면 대체 거부(종료 1) · --fallback-ok 는 통과",
             r_f1_no.returncode == 1 and "고위험 변경" in r_f1_no.stderr and f1_calls_no == ["m-primary"]
             and not (out_dir / "f1-r1fba.md").exists() and bool(f1_st.get("matrix_triggers"))
             and f1_sent.count("## 고위험 변경 전수 점검 표") == 1
             and r_f1_ok.returncode == 0 and (out_dir / "f1-r1bfba.md").exists(),
             f"no=({r_f1_no.returncode},{f1_calls_no},{f1_st.get('matrix_triggers')}) ok={r_f1_ok.returncode} err={r_f1_no.stderr[-200:]}")

        ca_risky_decl = base / "audit_risky_decl.md"
        ca_risky_decl.write_text("- 등급: T2 · 위험도 높음\n문서 변경을 점검하라.\n", encoding="utf-8", newline="\n")
        ca_risky_trig = base / "audit_risky_trig.md"
        ca_risky_trig.write_text("로그인 세션과 인증 권한 검사 로직 변경을 점검하라.\n", encoding="utf-8", newline="\n")
        ca_f2_decl = [PY, str(TOOLS / "codex_audit.py"), "--workspace", str(ws), "--prompt-file", str(ca_risky_decl),
                      "--codex-bin", str(fake), "--agents-config", str(cfg_file)]
        ca_f2_trig = [PY, str(TOOLS / "codex_audit.py"), "--workspace", str(ws), "--prompt-file", str(ca_risky_trig),
                      "--codex-bin", str(fake), "--agents-config", str(cfg_file)]
        log.unlink(missing_ok=True)
        r_f2_d_no = run([*ca_f2_decl, "--out", str(out_dir / "f2-d.md")], env=env_q)
        f2_d_calls = log.read_text(encoding="utf-8").split() if log.is_file() else []
        r_f2_d_ok = run([*ca_f2_decl, "--out", str(out_dir / "f2-d-ok.md"), "--fallback-ok"], env=env_q)
        log.unlink(missing_ok=True)
        r_f2_t_no = run([*ca_f2_trig, "--out", str(out_dir / "f2-t.md")], env=env_q)
        f2_t_calls = log.read_text(encoding="utf-8").split() if log.is_file() else []
        r_f2_t_ok = run([*ca_f2_trig, "--out", str(out_dir / "f2-t-ok.md"), "--fallback-ok"], env=env_q)
        case("F2-audit-high-risk codex_audit 고위험(위험도 높음·트리거) 한도 초과: 동의 없으면 종료 1·대체 안 함 · --fallback-ok 는 대체 통과",
             r_f2_d_no.returncode == 1 and "--fallback-ok" in r_f2_d_no.stderr and f2_d_calls == ["m-primary"]
             and not (out_dir / "f2-d.fallback1.md").exists()
             and r_f2_d_ok.returncode == 0 and (out_dir / "f2-d-ok.fallback1.md").is_file()
             and r_f2_t_no.returncode == 1 and "--fallback-ok" in r_f2_t_no.stderr and f2_t_calls == ["m-primary"]
             and not (out_dir / "f2-t.fallback1.md").exists()
             and r_f2_t_ok.returncode == 0 and (out_dir / "f2-t-ok.fallback1.md").is_file(),
             f"decl=({r_f2_d_no.returncode},{f2_d_calls},{r_f2_d_ok.returncode}) trig=({r_f2_t_no.returncode},{f2_t_calls},{r_f2_t_ok.returncode})")

        f3_ok = True
        f3_details: list[str] = []
        for eff_val in ("max", "none", "minimal"):
            eff_cfg = base / f"eff_{eff_val}.toml"
            eff_cfg.write_text(AGENTS.replace('effort = "high"', f'effort = "{eff_val}"'), encoding="utf-8", newline="\n")
            ca_eff = [PY, str(TOOLS / "codex_audit.py"), "--workspace", str(ws), "--prompt-file", str(prompt),
                      "--codex-bin", str(fake), "--agents-config", str(eff_cfg)]
            r_eff_cfg = run([*ca_eff, "--out", str(out_dir / f"f3-{eff_val}.md"), "--print-plan"])
            try:
                eff_cmd = json.loads(r_eff_cfg.stdout.strip().splitlines()[-1])["cmd"]
            except Exception:
                eff_cmd = []
            r_eff_cli = run([*ca_eff, "--out", str(out_dir / f"f3-{eff_val}-cli.md"), "--effort", eff_val, "--print-plan"])
            one_ok = (r_eff_cfg.returncode == 0 and "medium" in r_eff_cfg.stderr
                      and "model_reasoning_effort=medium" in eff_cmd
                      and r_eff_cli.returncode == 2)
            f3_ok &= one_ok
            if not one_ok:
                f3_details.append(f"{eff_val}:cfg=({r_eff_cfg.returncode},{eff_cmd},{r_eff_cfg.stderr!r}) cli={r_eff_cli.returncode}")
        r_hm_warn = run([*tool, "set", "--agent", "codex", "--effort", "max"])
        f3_ok &= (r_hm_warn.returncode == 0 and "codex_audit" in r_hm_warn.stdout and "medium" in r_hm_warn.stdout)
        if not (r_hm_warn.returncode == 0 and "codex_audit" in r_hm_warn.stdout and "medium" in r_hm_warn.stdout):
            f3_details.append(f"hm_set=({r_hm_warn.returncode},{r_hm_warn.stdout[-200:]})")
        case("F3-audit-effort agents.toml effort max/none/minimal → 경고 후 medium 대체(종료 0) · 명시 CLI 는 종료 2 · harness_models 경고",
             f3_ok, " ; ".join(f3_details))

        # ── W · Q: delegate_feedback ──
        import delegate_feedback as df  # noqa: E402
        tmpl = ["wk", "-m", "{model}", "--effort={effort}", "{prompt_file}"]
        a1 = df._substitute_worker_argv(tmpl, prompt_file="p", prompt_text="", work_dir="w", wo_file="", writes=[],
                                        iteration=1, model="m1", effort="high")
        a2 = df._substitute_worker_argv(tmpl, prompt_file="p", prompt_text="", work_dir="w", wo_file="", writes=[],
                                        iteration=1, model="", effort="")
        case("W05 delegate_feedback {model} · {effort}: 값이 있으면 넣고, 비면 자리와 바로 앞 옵션을 뺌",
             a1 == ["wk", "-m", "m1", "--effort=high", "p"] and a2 == ["wk", "p"], f"{a1} {a2}")
        repo = base / "drepo"
        init_repo(repo)
        (repo / "config").mkdir()
        (repo / "config" / "agents.toml").write_text(AGENTS, encoding="utf-8", newline="\n")
        (repo / "src").mkdir()
        (repo / "src" / "m.py").write_text("x = 0\n", encoding="utf-8")
        (repo / ".gitignore").write_text("reports/\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "base")
        base_sha = git(repo, "rev-parse", "HEAD").stdout.strip()
        worker = base / "fake_worker.py"
        worker.write_text(FAKE_WORKER, encoding="utf-8")
        wlog = base / "worker.log"
        job = base / "job.json"
        worker_cmd = f"{Path(PY).as_posix()} {worker.as_posix()} -m {{model}} {{prompt_file}}"
        rd = run([PY, str(TOOLS / "delegate_feedback.py"), "--wo", "WO-Q", "--base", base_sha, "--round", "r1",
                  "--worker-cmd", worker_cmd, "--write", "src/m.py", "--agent", "codex", "--max-iters", "2",
                  "--skip-preflight", "--root", str(repo), "--job-record", str(job)],
                 env={"FAKE_LOG": str(wlog), "FAKE_QUOTA_MODELS": "m-primary"})
        jd = json.loads(job.read_text(encoding="utf-8")) if job.is_file() else {}
        its = jd.get("iterations", [])
        case("Q07 delegate_feedback: 설정 모델로 실행 → 한도 초과 → 같은 회차를 같은 에이전트 대체 m-fb 로(회차 안 씀) → 2회차도 m-fb, 한 줄 알림 · 세션 설정 continue",
             wlog.is_file() and wlog.read_text(encoding="utf-8").split() == ["m-primary", "m-fb", "m-fb"]
             and its and its[0].get("quota") is True and its[0].get("fallback_to") == "codex:m-fb"
             and jd.get("session_mode") == "continue" and jd.get("session_mode_source") == "config:continue"
             and sum(ln.startswith("한도 초과") for ln in rd.stderr.splitlines()) == 1,
             f"rc={rd.returncode} log={wlog.read_text(encoding='utf-8') if wlog.is_file() else None} {rd.stderr[-300:]}")
        (repo / "config" / "agents.toml").write_text(AGENTS.replace('fallback = ["codex:m-fb"]', "fallback = []"),
                                                     encoding="utf-8", newline="\n")
        git(repo, "commit", "-qam", "empty fallback")
        base2 = git(repo, "rev-parse", "HEAD").stdout.strip()
        wlog.unlink()
        rd2 = run([PY, str(TOOLS / "delegate_feedback.py"), "--wo", "WO-Q", "--base", base2, "--round", "r2",
                   "--worker-cmd", worker_cmd, "--write", "src/m.py", "--agent", "codex", "--max-iters", "3",
                   "--skip-preflight", "--root", str(repo), "--job-record", str(job)],
                  env={"FAKE_LOG": str(wlog), "FAKE_QUOTA_MODELS": "m-primary"})
        jd2 = json.loads(job.read_text(encoding="utf-8"))
        case("Q08 delegate_feedback 빈 fallback: 한도 초과면 1회차에서 멈춤(ENV) · 다른 모델로 다시 부르지 않음",
             rd2.returncode == 2 and jd2.get("result") == "ENV" and wlog.read_text(encoding="utf-8").split() == ["m-primary"]
             and "자동으로 낮추지 않는다" in jd2.get("stop_reason", ""), rd2.stderr[-200:])

        a3 = df._substitute_worker_argv(["codex", "exec", "-c", "model_reasoning_effort={effort}", "-m", "{model}", "-"],
                                        prompt_file="p", prompt_text="", work_dir="w", wo_file="", writes=[],
                                        iteration=1, model="", effort="")
        case("F2a 빈 effort 의 '-c model_reasoning_effort={effort}' 는 -c 까지 빠짐 (프롬프트 인자를 삼키지 않음)",
             a3 == ["codex", "exec", "-"], a3)
        (repo / "config" / "agents.toml").write_text(AGENTS, encoding="utf-8", newline="\n")
        git(repo, "commit", "-qam", "fallback back")
        base3 = git(repo, "rev-parse", "HEAD").stdout.strip()
        wlog.unlink()
        rd3 = run([PY, str(TOOLS / "delegate_feedback.py"), "--wo", "WO-Q", "--base", base3, "--round", "r3",
                   "--worker-cmd", worker_cmd, "--write", "src/m.py", "--agent", "codex", "--max-iters", "1",
                   "--skip-preflight", "--root", str(repo), "--job-record", str(job)],
                  env={"FAKE_LOG": str(wlog), "FAKE_QUOTA_MODELS": "m-primary"})
        jd3 = json.loads(job.read_text(encoding="utf-8"))
        case("F2b --max-iters 1 에서도 대체 모델이 실제로 실행되고(회차를 쓰지 않음) 기록 model 은 마지막 실행 모델",
             wlog.read_text(encoding="utf-8").split() == ["m-primary", "m-fb"] and jd3.get("model") == "m-fb"
             and jd3.get("feedback_rounds") == 1, f"rc={rd3.returncode} {wlog.read_text(encoding='utf-8')} {jd3.get('model')}")
        (repo / "config" / "slices.toml").write_text('[slice.S1]\nrisk = "high"\n', encoding="utf-8", newline="\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "risky slice")
        base4 = git(repo, "rev-parse", "HEAD").stdout.strip()
        rlit = run([PY, str(TOOLS / "delegate_feedback.py"), "--wo", "WO-Q", "--base", base3, "--round", "r9",
                    "--worker-cmd", worker_cmd.replace("{model}", "m-typed"), "--write", "src/m.py", "--agent", "codex", "--max-iters", "1",
                    "--skip-preflight", "--root", str(repo), "--job-record", str(job)], cwd=repo)
        jl = json.loads(job.read_text(encoding="utf-8")) if job.is_file() else {}
        case("L05 worker-cmd 에 모델을 직접 적으면 설정 모델이 아니라 실제로 돈 모델이 기록에 남고 다르다고 알림",
             jl.get("model") == "m-typed" and "명령에 적힌 'm-typed' 사용" in rlit.stderr, f"model={jl.get('model')} {rlit.stderr[-300:]}")
        dcmd = [PY, str(TOOLS / "delegate_feedback.py"), "--wo", "WO-Q", "--base", base4, "--worker-cmd", worker_cmd,
                "--write", "src/m.py", "--agent", "codex", "--max-iters", "1", "--skip-preflight", "--root", str(repo),
                "--slice", "S1", "--job-record", str(job)]
        wlog.unlink()
        rd4 = run([*dcmd, "--round", "r4"], env={"FAKE_LOG": str(wlog), "FAKE_QUOTA_MODELS": "m-primary"})
        log4 = wlog.read_text(encoding="utf-8").split()
        wlog.unlink()
        rd5 = run([*dcmd, "--round", "r5", "--fallback-ok"], env={"FAKE_LOG": str(wlog), "FAKE_QUOTA_MODELS": "m-primary"})
        case("F2c slices.toml risk = high: 대체 전에 묻고 멈춤 · --fallback-ok 동의 뒤에는 대체 실행",
             rd4.returncode == 2 and "--fallback-ok" in rd4.stderr and log4 == ["m-primary"]
             and wlog.read_text(encoding="utf-8").split() == ["m-primary", "m-fb"], rd4.stderr[-200:])
        wlog.unlink()
        rd6 = run([*dcmd, "--round", "r6"], env={"FAKE_LOG": str(wlog), "FAKE_MISSING_MODELS": "m-primary"})
        case("F2d 작업자 도구가 모델을 못 찾으면 한 번 알림(자동으로 바꾸지 않음)",
             sum("찾지 못했다" in ln for ln in rd6.stderr.splitlines()) == 1
             and wlog.read_text(encoding="utf-8").split() == ["m-primary"], rd6.stderr[-200:])

        # ── R: 승인 지문 ──
        import execution  # noqa: E402
        import role_state  # noqa: E402
        rs = base / "rs"
        init_repo(rs)
        (rs / "config").mkdir()
        (rs / "templates" / "roles" / "px").mkdir(parents=True)
        (rs / "config" / "roles.toml").write_text("[roles.implementer]\nallow = [\"src/**\"]\n", encoding="utf-8")
        (rs / "templates" / "roles" / "px" / "preset.toml").write_text('lead = "codex"\n', encoding="utf-8")
        (rs / "config" / "gates.toml").write_text("[harness]\n", encoding="utf-8")
        agents_p = rs / "config" / "agents.toml"
        agents_p.write_text(AGENTS, encoding="utf-8", newline="\n")
        git(rs, "add", "-A")
        git(rs, "commit", "-qm", "approved")
        cv0 = role_state.compute_config_version(rs, "px")
        tree0 = execution._hash_tree(rs / "config")
        op = (AGENTS.replace('"m-primary"', '"m-other"').replace('effort = "high"', 'effort = "low"')
              .replace('["codex:m-fb"]', '["claude:m-c"]').replace('"continue"', '"new"') + "\n# 주석만 추가\n")
        agents_p.write_text(op, encoding="utf-8", newline="\n")
        cv_op = role_state.compute_config_version(rs, "px")
        tree_op = execution._hash_tree(rs / "config")
        state = {"preset": "px", "config_version": cv0}
        appr_op, _ = role_state.classify_config_change(rs, state)
        case("R01 model · effort · fallback · [sessions] · 주석만 바꿈 → config_version · 실행 신뢰 지문 그대로, 승인 필요 키 없음",
             cv_op == cv0 and tree_op == tree0 and appr_op == [], f"{appr_op}")
        agents_p.write_text(op.replace('family = "openai"', 'family = "other"'), encoding="utf-8", newline="\n")
        cv_fam = role_state.compute_config_version(rs, "px")
        appr_fam, _ = role_state.classify_config_change(rs, state)
        (rs / "config" / "gates.toml").write_text("[harness]\nx = 1\n", encoding="utf-8")
        tree_gates = execution._hash_tree(rs / "config")
        case("R02 family 변경 → config_version 다르고 승인 필요(agents) · 다른 설정 파일 변경은 여전히 실행 지문에 잡힘",
             cv_fam != cv0 and appr_fam == ["agents"] and tree_gates.get("gates.toml") != tree0.get("gates.toml"),
             f"{appr_fam}")
        (rs / "config" / "gates.toml").write_text("[harness]\n", encoding="utf-8")
        legacy_cv = dict(cv0, agents=hashlib.sha256(AGENTS.encode("utf-8")).hexdigest())
        agents_p.write_text(op, encoding="utf-8", newline="\n")
        ok_legacy = role_state.config_versions_match(rs, role_state.compute_config_version(rs, "px"), legacy_cv)
        agents_p.write_text(op.replace('family = "anthropic"', 'family = "z"'), encoding="utf-8", newline="\n")
        bad_legacy = role_state.config_versions_match(rs, role_state.compute_config_version(rs, "px"), legacy_cv)
        case("R03 예전 판 상태(원시 해시): git 이력의 같은 판과 대조 → model 만 바꾸면 통과, family 바꾸면 불일치",
             ok_legacy and not bad_legacy, f"{ok_legacy} {bad_legacy}")
        case("R04 TOML 로 읽히지 않는 agents.toml 은 원시 바이트 해시(보수적)",
             role_state.agents_approval_digest(b"not = [toml") == hashlib.sha256(b"not = [toml").hexdigest())

        agents_p.write_text(AGENTS, encoding="utf-8", newline="\n")
        legacy_tree = dict(execution._hash_tree(rs / "config"))
        legacy_tree["agents.toml"] = hashlib.sha256(agents_p.read_bytes()).hexdigest()
        same_legacy = execution._trusted_tree_matches(rs, "config", legacy_tree)
        agents_p.write_text(AGENTS.replace('"m-primary"', '"m-moved"'), encoding="utf-8", newline="\n")
        moved_legacy = execution._trusted_tree_matches(rs, "config", legacy_tree)
        moved_v2 = execution._trusted_tree_matches(rs, "config", tree0)
        case("F4d 예전 판 계약(agents.toml 원시 해시)은 같은 바이트면 통과 · 새 계약은 model 변경도 통과",
             same_legacy and not moved_legacy and moved_v2, f"{same_legacy} {moved_legacy} {moved_v2}")
        agents_p.write_text(AGENTS, encoding="utf-8", newline="\n")

        tricky = ('[agents.codex]\nfamily = "openai"\nfallback = ["codex:foo#bar"]\nmodel = "m1"\neffort = "high"\n\n'
                  '[agents."my-agent"]\nfamily = "x"\narr = [\n  [1, 2],\n  [3]\n]\n')
        t1 = hm.apply_updates(tricky, {"codex": {"fallback": []}}, {})
        t2 = hm.apply_updates(tricky, {"my-agent": {"model": "z"}}, {})
        case("F5a 문자열 속 '#' 이 있어도 옆 키를 지우지 않고, 따옴표 표 이름 · 여러 줄 배열을 바르게 찾음",
             'model = "m1"' in t1 and 'effort = "high"' in t1 and "fallback = []" in t1
             and t2.count('[agents."my-agent"]') == 1 and t2.rstrip().endswith('model = "z"')
             and hm.verify_rewrite(tricky, t1, {"codex": {"fallback": []}}, {}) is None
             and hm.verify_rewrite(tricky, t2, {"my-agent": {"model": "z"}}, {}) is None, t1 + "\n---\n" + t2)
        mixed = '[agents.codex]\r\nfamily = "openai"\nmodel = "a"\r\n# 끝\n'
        t3 = hm.apply_updates(mixed, {"codex": {"model": "b"}}, {})
        crlf_all = '[agents.codex]\r\nfamily = "openai"\r\n'
        t4 = hm.apply_updates(crlf_all, {"codex": {"effort": "low"}}, {})
        case("F5b 고치지 않는 줄은 줄 끝까지 그대로 · 새 줄은 전체가 CRLF 일 때만 CRLF",
             t3 == '[agents.codex]\r\nfamily = "openai"\nmodel = "b"\r\n# 끝\n'
             and t4 == '[agents.codex]\r\nfamily = "openai"\r\neffort = "low"\r\n', repr(t3) + repr(t4))
        case("F5c 요청하지 않은 운용 값이 바뀌는 고침은 거부",
             hm.verify_rewrite(tricky, tricky.replace('effort = "high"', 'effort = "low"'), {"codex": {"model": "m1"}}, {})
             is not None)

        # 승인 · 활성화된 역할 상태(합성 fixture, 실제 사용자 승인 아님)에서 CLI 로 바꾼 뒤 roles.py --check
        import check_execution_contract_cases as ecc  # noqa: E402
        act = base / "act"
        act.mkdir()
        ecc.fixture(act)
        ref = ecc.git(act, "rev-parse", "HEAD") + ":reports/role-approvals.json#A1"
        pa_ = run([PY, "-B", "harness/roles.py", "--preset", "codex-lead", "--activate", "--approval-ref", ref], cwd=act)
        ecc.git(act, "add", ".")
        ecc.git(act, "-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-qm", "activated")
        mt = [PY, "adapters/tools/harness_models.py"]
        edits = [run([*mt, "slots", "--apply"], cwd=act).returncode,
                 run([*mt, "set", "--agent", "codex", "--model", "m-x", "--effort", "high", "--fallback", "claude:m-c",
                      "--session-implementer", "new", "--apply"], cwd=act).returncode]
        chk_models = run([PY, "-B", "harness/roles.py", "--check"], cwd=act)
        ag = act / "config" / "agents.toml"
        ag.write_text(ag.read_text(encoding="utf-8").replace('family="google"', 'family="google-x"'), encoding="utf-8",
                      newline="\n")
        chk_family = run([PY, "-B", "harness/roles.py", "--check"], cwd=act)
        case("R05 활성화된 역할 상태: CLI 로 model · effort · fallback · [sessions] 변경 → --check 통과(재승인 0), family 변경 → 실패",
             pa_.returncode == 0 and edits == [0, 0] and chk_models.returncode == 0 and chk_family.returncode == 1
             and "config_version" in chk_family.stdout + chk_family.stderr,
             f"act={pa_.returncode} edits={edits} models={chk_models.returncode} {chk_models.stdout[-200:]} "
             f"family={chk_family.returncode}")

        # ── U: 업그레이드 ──
        from harness_fixture import copy_harness_tree  # noqa: E402
        up = base / "up"
        copy_harness_tree(up)
        init_repo(up)
        git(up, "add", "-A")
        git(up, "commit", "-qm", "upstream")
        proj = base / "proj"
        git(base, "clone", "-q", str(up), str(proj))
        git(proj, "config", "user.email", "t@example.invalid")
        git(proj, "config", "user.name", "t")
        run([PY, "harness/init.py", "--package", "demo"], cwd=proj)
        with (proj / "config" / "agents.toml").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write('\n[agents.codex]\nfamily = "openai"\n')
        git(proj, "add", "-A")
        git(proj, "commit", "-qm", "project init")
        agents_before = (proj / "config" / "agents.toml").read_bytes()
        outside = base / "outside_skills"
        outside.mkdir()
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(proj / ".claude"), str(outside)], capture_output=True)
        else:
            os.symlink(outside, proj / ".claude", target_is_directory=True)
        linked = (proj / ".claude").exists()
        u0 = run([PY, "harness/upgrade.py", "--remote", "origin", "--ref", "main"], cwd=proj)
        case("F3 .claude 가 정션 · 링크로 저장소 밖을 가리키면 그 스킬은 건너뜀 (밖에 쓰지 않음)",
             linked and u0.returncode == 0 and not any(outside.rglob("*")) and "건너뜀\t.claude/skills/harness-models/SKILL.md" in u0.stdout
             and (proj / ".agents" / "skills" / "harness-models" / "SKILL.md").is_file(), u0.stdout[-300:])
        if os.name == "nt":
            os.rmdir(proj / ".claude")
        else:
            (proj / ".claude").unlink()
        shutil.rmtree(proj / ".agents")
        u1 = run([PY, "harness/upgrade.py", "--remote", "origin", "--ref", "main"], cwd=proj)
        sk_c = proj / ".claude" / "skills" / "harness-models" / "SKILL.md"
        sk_a = proj / ".agents" / "skills" / "harness-models" / "SKILL.md"
        src = (up / "templates" / "skills" / "harness-models" / "SKILL.md").read_bytes()
        case("U01 업그레이드가 스킬을 .claude/skills · .agents/skills 에 추가",
             u1.returncode == 0 and sk_c.is_file() and sk_a.is_file() and sk_c.read_bytes() == src == sk_a.read_bytes(),
             u1.stdout[-300:] + u1.stderr[-200:])
        case("U02 끝에 빠진 설정 자리 알림 · 비대화 실행은 config 를 바꾸지 않음",
             "agents.codex.model" in u1.stdout and "비대화 실행이라 추가하지 않았다" in u1.stdout
             and (proj / "config" / "agents.toml").read_bytes() == agents_before, u1.stdout[-300:])
        git(proj, "add", "-A")
        git(proj, "commit", "-qm", "after upgrade 1")
        sk_a.write_text(sk_a.read_text(encoding="utf-8") + "\n사용자 메모\n", encoding="utf-8", newline="\n")
        git(proj, "add", "-A")
        git(proj, "commit", "-qm", "user edits skill")
        with (up / "templates" / "skills" / "harness-models" / "SKILL.md").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write("\n상류 변경\n")
        git(up, "commit", "-qam", "skill change")
        u2 = run([PY, "harness/upgrade.py", "--remote", "origin", "--ref", "main", "--config-slots", "yes"], cwd=proj)
        new_src = (up / "templates" / "skills" / "harness-models" / "SKILL.md").read_bytes()
        slots_after = hm.load_config(proj / "config" / "agents.toml")
        case("U03 고치지 않은 스킬은 상류 판으로 갱신, 사용자가 고친 스킬은 건너뜀",
             u2.returncode == 0 and sk_c.read_bytes() == new_src and "사용자 메모" in sk_a.read_text(encoding="utf-8")
             and "건너뜀\t.agents/skills/harness-models/SKILL.md" in u2.stdout, u2.stdout[-400:])
        case("U04 --config-slots yes: 빈 자리 추가(family 그대로), 알림에 남은 자리 없음",
             not hm.missing_slots(slots_after) and slots_after["agents"]["codex"]["family"] == "openai"
             and slots_after["agents"]["codex"]["model"] == "", u2.stdout[-300:])
    except Exception as e:  # 준비 실패도 결과로 보인다
        import traceback
        rows.append(("실행 실패", False, traceback.format_exc()[-600:] + str(e)))
    finally:
        _force_rmtree(base)

    good_all = True
    for name, good, detail in rows:
        good_all &= good
        print(f"{'OK ' if good else 'BAD'} {name}{('  — ' + detail) if (detail and not good) else ''}")
    print("결과: 모든 사례가 기대와 일치" if good_all else "결과: 기대와 다른 사례가 있다")
    return 0 if good_all else 1


if __name__ == "__main__":
    sys.exit(main())
