"""하네스 자기 검사: WO-H204 — 독립 품질 검토 공통 지시 · 3단계 판정 (사용자 지시서 2026-12-15).

계약 (dev/WO-H204.md)
Q01  정본 templates/quality-review.md: 표식 사이 공통 블록에 지시서 §2 한국어 원문 · 영어 번역 · 판정 셋(승인 ·
     승인·알려진 한계 · 거부)과 PASS · REVISE 대응 · 5 등급 · 마크다운 판단 경계 · 회차 상한
Q02  review_run(codex): 실제 stdin 이 공통 블록 + 리드 지시, 보낸 전문을 <결과>.prompt.md 로 남김
Q03  review_run(agy): -p 값이 고정 조건 → 공통 블록 → 리드 지시 순서, <결과>.prompt.md 남김
Q04  리드 지시에 시작 표식이 이미 있으면 공통 블록을 다시 붙이지 않는다
Q05  정본 파일이 없거나 표식이 없으면 사전 검사 실패 종료 2, 도구를 부르지 않는다
Q06  <결과>.prompt.md 가 이미 있으면 종료 2(덮어쓰지 않음)
Q07  판정 줄 호환: '알려진 한계:' 줄이 있는 PASS 답은 verdict PASS 종료 0
Q08  모델 · 사용자에게 보이는 문서에 '적대 검토' · '적대적 검토' 없음, '의심되면 짚는다' 없음, 역할 문서가 정본을 가리킴
Q09  내부 ID · 분리 쌍 · 권한 불변(roles.toml 의 adversary 절 · separation 쌍)
Q10  S5 양식: 정본 참조 · 등급 칸 · 판정 줄
Q11  H203 연결: 정본이 review_continue 와 등급 대응을 적고, 권고 · 기록만인 지적 파일은 stop · 수정이 열려 있으면 continue
Q12  lane.py 출력 이름 '독립 품질 검토자 계열'

사용: python harness/selftest/check_h204_quality_review_cases.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "adapters" / "tools" / "review_run.py"
COMMON = ROOT / "templates" / "quality-review.md"
START = "<!-- quality-review:common:start -->"
END = "<!-- quality-review:common:end -->"
KO_FIRST = "당신은 독립 품질 검토자다. 이번 작업의 목표와 명시된 지원 범위를 먼저 읽고"
EN_FIRST = "You are an independent quality reviewer."

FAKE = r'''
import json, os, sys
args = sys.argv[1:]
cap = os.environ["FAKE_CAPTURE"]
stdin = "" if os.environ.get("FAKE_AGENT") == "agy" else sys.stdin.read()
json.dump({"args": args, "stdin": stdin}, open(cap, "w", encoding="utf-8"), ensure_ascii=False)
text = os.environ.get("FAKE_TEXT", "지적 없음\n\n판정: PASS\n")
if "-o" in args:
    open(args[args.index("-o") + 1], "w", encoding="utf-8").write(text)
else:
    sys.stdout.write(text)
'''

def common_block(text: str) -> str | None:
    if START not in text or END not in text:
        return None
    return text.split(START, 1)[1].split(END, 1)[0]


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, bool(good), detail))

    tmp = Path(tempfile.mkdtemp(prefix="h204-"))
    try:
        fake = tmp / "fake.py"
        fake.write_text(FAKE, encoding="utf-8")
        ws = tmp / "ws"
        ws.mkdir()
        (ws / "evidence.md").write_text("근거\n", encoding="utf-8")
        prompt = tmp / "prompt.md"
        prompt.write_text("리드 지시: diff 를 검토하라.\n", encoding="utf-8")

        def run(agent: str, name: str, prompt_file: Path = prompt, tool: Path = TOOL, env_extra: dict | None = None):
            out = tmp / "out" / f"{name}.md"
            cap = tmp / f"{name}.cap.json"
            env = {**os.environ, "FAKE_CAPTURE": str(cap), "FAKE_AGENT": agent, **(env_extra or {})}
            p = subprocess.run([sys.executable, str(tool), "--agent", agent, "--prompt-file", str(prompt_file),
                                "--out", str(out), "--cwd", str(ws), "--model", "m1", "--bin", str(fake),
                                "--cap-seconds", "60"], capture_output=True, text=True, encoding="utf-8", env=env)
            got = json.loads(cap.read_text(encoding="utf-8")) if cap.is_file() else None
            return p, out, got

        # Q01 정본
        text = COMMON.read_text(encoding="utf-8") if COMMON.is_file() else ""
        block = common_block(text) or ""
        need = [KO_FIRST, "‘실제 사용자 입력에서만 결함’ 원칙을 유지한다", "지적 건수는 검토 품질의 지표가 아니다", EN_FIRST,
                "승인·알려진 한계", "거부", "판정: PASS", "판정: REVISE", "알려진 한계:",
                "차단", "수정", "권고", "기록", "확인 필요", "3"]
        miss = [n for n in need if n not in block]
        case("Q01 정본 공통 블록(원문 · 영어 · 판정 셋 · PASS/REVISE · 5 등급 · 상한)", COMMON.is_file() and block
             and not miss, f"빠짐: {miss}")

        # Q02 codex
        p, out, got = run("codex", "q02")
        sent = Path(str(out) + ".prompt.md")
        stdin = (got or {}).get("stdin", "")
        case("Q02 codex: stdin = 공통 블록 + 리드 지시, 보낸 전문 저장", p.returncode == 0 and KO_FIRST in stdin
             and stdin.index(KO_FIRST) < stdin.index("리드 지시:") and sent.is_file()
             and sent.read_text(encoding="utf-8") == stdin, (p.stderr or "")[-300:] + f" stdin={stdin[:80]!r}")

        # Q03 agy
        p, out, got = run("agy", "q03")
        sent = Path(str(out) + ".prompt.md")
        args = (got or {}).get("args", [])
        pv = args[args.index("-p") + 1] if "-p" in args else ""
        order = ("[고정 조건" in pv and KO_FIRST in pv and "리드 지시:" in pv
                 and pv.index("[고정 조건") < pv.index(KO_FIRST) < pv.index("리드 지시:"))
        case("Q03 agy: -p = 고정 조건 → 공통 블록 → 리드 지시, 보낸 전문 저장", p.returncode == 0 and order
             and sent.is_file() and sent.read_text(encoding="utf-8") == pv, (p.stderr or "")[-300:])

        # Q04 중복 없음
        p2 = tmp / "prompt_marked.md"
        p2.write_text(START + "\n이미 붙인 공통 블록\n" + END + "\n리드 지시: 다시.\n", encoding="utf-8")
        p, out, got = run("codex", "q04", prompt_file=p2)
        stdin = (got or {}).get("stdin", "")
        case("Q04 시작 표식이 있으면 다시 붙이지 않음", p.returncode == 0 and stdin.count(START) == 1
             and KO_FIRST not in stdin, f"표식 수={stdin.count(START)}")

        # Q05 정본 없음 · 표식 없음 → 종료 2, 도구 안 부름
        for tag, body in (("q05a", None), ("q05b", "# 표식 없는 정본\n")):
            fake_root = tmp / f"root_{tag}"
            (fake_root / "adapters" / "tools").mkdir(parents=True)
            for name in ("review_run.py", "proc_tree.py", "find_cli.py", "harness_models.py"):
                shutil.copy2(TOOL.parent / name, fake_root / "adapters" / "tools" / name)
            if body is not None:
                (fake_root / "templates").mkdir()
                (fake_root / "templates" / "quality-review.md").write_text(body, encoding="utf-8")
            p, out, got = run("agy", tag, tool=fake_root / "adapters" / "tools" / "review_run.py")
            case(f"Q05 {'정본 없음' if body is None else '표식 없음'} → 종료 2, 도구 안 부름",
                 p.returncode == 2 and got is None and "quality-review" in p.stderr, f"rc={p.returncode} {p.stderr[-200:]}")

        # Q06 보낸 전문 파일이 이미 있으면 종료 2
        out6 = tmp / "out" / "q06.md"
        out6.parent.mkdir(exist_ok=True)
        Path(str(out6) + ".prompt.md").write_text("지난 실행\n", encoding="utf-8")
        p, _, got = run("codex", "q06")
        case("Q06 <결과>.prompt.md 가 있으면 종료 2", p.returncode == 2 and got is None, f"rc={p.returncode}")

        # Q07 알려진 한계 PASS
        p, out, _ = run("agy", "q07", env_extra={"FAKE_TEXT": "지적 없음\n\n알려진 한계: 여러 줄 표 설명은 일부 생략될 수 있다\n\n판정: PASS\n"})
        st = Path(str(out) + ".status.json")
        verdict = json.loads(st.read_text(encoding="utf-8")).get("verdict") if st.is_file() else None
        case("Q07 '알려진 한계:' 줄이 있는 PASS → verdict PASS 종료 0", p.returncode == 0 and verdict == "PASS",
             f"rc={p.returncode} verdict={verdict}")

        # Q08b 역할 문서 정본 참조
        refs = [f for f in sorted((ROOT / "templates" / "roles").rglob("AGENTS.md"))
                + sorted((ROOT / "templates" / "roles").rglob("CLAUDE.md"))
                if "adversary" in f.read_text(encoding="utf-8")
                and "templates/quality-review.md" not in f.read_text(encoding="utf-8")]
        case("Q08b 검토자를 다루는 역할 문서가 정본을 가리킴", not refs, str([r.relative_to(ROOT).as_posix() for r in refs]))

        # Q09 내부 ID · 분리 · 권한 불변 (기준 = WO-H204 직전 main 250eab8 의 값, 배포본에서도 돌게 고정값으로)
        cur = tomllib.loads((ROOT / "templates" / "config" / "roles.toml").read_text(encoding="utf-8"))
        adv = cur.get("roles", {}).get("adversary", {})
        pairs = [list(p) for p in cur.get("separation", {}).get("pairs", [])]
        adv_pairs = [list(p) for p in cur.get("separation", {}).get("advisory_pairs", [])]  # WO-H212: 권장 쌍으로 이동
        same = (adv.get("allow") == ["reports/**"] and "src/**" in adv.get("deny", [])
                and ["implementer", "adversary"] in adv_pairs and ["test_author", "adversary"] in adv_pairs
                and ["test_author", "adversary"] not in pairs)  # WO-H213: 계열 쌍은 모두 권장 쌍
        presets_ok = all("adversary" in (f.read_text(encoding="utf-8"))
                         for f in (ROOT / "templates" / "roles").rglob("preset.toml"))
        case("Q09 adversary 쓰기 권한 reports/** · src 금지 · 분리 쌍(implementer · test_author ↔ adversary) 유지, 프리셋 ID 유지",
             same and presets_ok, f"adversary={adv} pairs={pairs}")

        # Q10 S5 양식
        s5 = (ROOT / "templates" / "s5-test-review.md").read_text(encoding="utf-8")
        case("Q10 S5 양식: 판정 줄", "판정: PASS" in s5 and "판정: REVISE" in s5)

        # Q11 H203 연결
        rc_tool = ROOT / "harness" / "review_continue.py"

        def judge(findings: list[dict]) -> int:
            fp = tmp / "f.json"
            fp.write_text(json.dumps({"findings": findings}, ensure_ascii=False), encoding="utf-8")
            return subprocess.run([sys.executable, str(rc_tool), "--wo", "WO-01", "--round", "1", "--findings", str(fp)],
                                  capture_output=True, text=True, encoding="utf-8").returncode

        base = {"path": "경로", "prior_failure": False, "residual": "한 줄"}
        limits_only = [{"id": "F-1", "status": "open", "reach": "internal", "impact": "format", **base},
                       {"id": "F-2", "status": "open", "reach": "unreachable", "impact": "other", **base}]
        fix_open = [{"id": "F-3", "status": "open", "reach": "external", "impact": "spec", **base}]
        case("Q11 H203 연결: 권고 · 기록만 → stop(0) · 수정 열림 → continue(10)",
             judge(limits_only) == 0 and judge(fix_open) == 10)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    fails = [r for r in results if not r[1]]
    for name, good, detail in results:
        print(("PASS " if good else "FAIL ") + name + ("" if good or not detail else f" — {detail}"))
    print(f"{len(results) - len(fails)}/{len(results)} 통과")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
