"""하네스 자기 검사: 검증 정책 표 · 판정 함수 (AR2, HD-113).

계약: dev/verification-policy.toml · scripts/verification_policy.py 머리말 (비공개 — 공개본에는 없으므로 SKIP).
사례: V01 ~ V15. 표의 행이 늘면 V03 기대 표에 한 줄을 더한다(사례 파일을 늘리지 않음).
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MOD = ROOT / "scripts" / "verification_policy.py"
TABLE = ROOT / "dev" / "verification-policy.toml"


def main() -> int:
    if not MOD.is_file() or not TABLE.is_file():
        print("SKIP: verification_policy 없음 (공개본)")
        return 0
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("verification_policy_t", MOD)
    v = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[spec.name] = v  # dataclass 가 모듈을 찾을 수 있게
    spec.loader.exec_module(v)  # type: ignore[union-attr]
    t = v.load(TABLE)
    passed = total = 0

    def case(name, cond, detail=""):
        nonlocal passed, total
        total += 1
        passed += bool(cond)
        print(f"[{'OK' if cond else 'FAIL'}] {name}" + ("" if cond else f"\n    {str(detail)[-500:]}"))

    _rel, titles = v.decision_titles(ROOT)
    bases = {b for r in t["row"] for b in r["basis"]} | set(t["common"]["basis"]) \
        | {b for rv in t["reviewer"].values() for b in rv["basis"]}
    case("V01 모든 행 · 공통 · 검토자 근거가 비어 있지 않음",
         all(r["basis"] for r in t["row"]) and t["common"]["basis"] and all(rv["basis"] for rv in t["reviewer"].values()))
    case("V02 모든 근거 HD 가 DECISIONS 에 실제로 있음(외래 키)", bases <= set(titles), sorted(bases - set(titles)))

    # 모델 이름은 표가 정본이다 — 사례는 표에서 읽어 "어느 칸을 고르는가"(등급 · 위험도 · 변경 종류에 따른 상향)만 본다 (WO-H242)
    rv_codex = t["reviewer"]["codex_lane"]   # codex lane 의 검토자 칸
    rv_other = t["reviewer"]["other_lane"]   # agy · claude lane 의 검토자 칸
    effort_rank = {"-": 0, "low": 1, "medium": 2, "high": 3, "xhigh": 4}
    expect = [  # (tier, risk, lane, fasttrack, effort, 기대 검토자 칸(None=검토 없음), max_rounds)
        ("T3", "중간", "agy", True, "-", None, 0),
        ("T2", "낮음", "codex", True, "-", None, 0),
        ("T2", "중간", "agy", False, "medium", rv_other["impl"], 3),
        ("T2", "중간", "codex", False, "medium", rv_codex["impl"], 3),
        ("T2", "높음", "claude", False, "high", rv_other["impl"], 3),
        ("T1", "중간", "agy", False, "high", rv_other["impl"], 3),   # HD-113 ①: T1 이거나 위험 높음 → high
        ("T1", "낮음", "codex", False, "high", rv_codex["impl"], 3),
    ]
    bad = []
    for tier, risk, lane, ft, eff, model, mr in expect:
        d = v.decide(tier, risk, lane, table=t)
        if d.fasttrack != ft or d.effort != eff or d.max_rounds != mr or (model and d.reviewer_model != model):
            bad.append((tier, risk, lane, d))
    case("V03 등급 · 위험도 · lane 계열별 판정이 기대 표와 같음 (검토자는 lane 계열의 표 칸)", not bad, bad)
    esc_bad = []
    for lane in ("agy", "codex", "claude"):
        ranks = [effort_rank[v.decide(tr, rk, lane, table=t).effort] for tr, rk in
                 (("T2", "낮음"), ("T2", "중간"), ("T2", "높음"), ("T1", "낮음"))]
        if not (ranks[0] <= ranks[1] < ranks[2] and ranks[1] < ranks[3]):
            esc_bad.append((lane, ranks))
    case("V03b 위험도 · 등급이 오르면 effort 가 내려가지 않고 올라간다 (T2 낮음 ≤ 중간 < 높음, 중간 < T1)",
         not esc_bad, esc_bad)

    d = v.decide("T1", "높음", "codex", table=t)
    case("V04 Codex lane 구현 검토: 기본은 표의 impl 칸, 권한 · 게이트 · 검증기 변경이면 더 높은 impl_engine 칸으로 상향",
         d.reviewer_model == rv_codex["impl"] and d.reviewer_model_engine == rv_codex["impl_engine"]
         and rv_codex["impl_engine"] != rv_codex["impl"] and bool(rv_codex["engine_when"]), d)
    d = v.decide("T2", "중간", "agy", kind="doc", table=t)
    case("V05 문서 감사(목록 대조) = 표의 doc 칸 · effort medium",
         d.reviewer_model == rv_other["doc"] and d.effort == "medium", d)

    try:
        v.decide("T4", "중간", "agy", table=t)
        ok6 = False
    except v.PolicyError as ex:
        ok6 = "통합 담당" in str(ex)
    case("V06 표에 없는 등급 → 오류(통합 담당에게) — lane 이 해석하지 않음", ok6)

    case("V07 앵커에서 등급 읽기: '[일반 · T2/중간]' → (T2, 중간), 등급 없음 → None",
         v.tier_risk_from_anchor("PLAN §8.1 FX3 [일반 · T2/중간]") == ("T2", "중간")
         and v.tier_risk_from_anchor("PLAN §8.1 AB1") is None)

    d8 = v.decide("T2", "중간", "agy", table=t)
    line = v.one_line(d8)
    case("V08 답 한 줄: 한 줄 · 검토자 · effort · 근거 번호(행 근거만) 포함, 표 전체 아님",
         "\n" not in line and d8.reviewer_model in line and "effort medium" in line and "HD-106" in line
         and "HD-104" not in line, line)

    p = subprocess.run([sys.executable, str(MOD), "explain", "T2", "중간"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    case("V09 explain: 그 행의 근거마다 DECISIONS 제목 · 줄 위치", p.returncode == 0
         and "dev/DECISIONS.md:" in p.stdout and titles["HD-106"][1][:6] in p.stdout, p.stdout + p.stderr)

    # r1 지적 회귀 (WO-H177)
    case("V11 앵커: 설명 속 옛 등급 무시 · 대괄호 분류만, 지원 밖 등급(T4)은 그대로 넘겨 판정 거부",
         v.tier_risk_from_anchor("설명: T2/중간 → T1 [일반 · T1/높음]") == ("T1", "높음")
         and v.tier_risk_from_anchor("X [일반 · T4/높음] (이전 T2/중간)") == ("T4", "높음"))
    d = v.decide("T2", "중간", "agy", kind="spec", table=t)
    case("V12 검토 종류별 이름: spec → '명세 · Red 사전 검토', 표의 spec 칸 + 판단 검토면 spec_judgment 칸으로 상향(HD-99)",
         d.review.startswith("명세") and rv_other["spec_judgment"] in v.one_line(d)
         and d.reviewer_model == rv_other["spec"] and rv_other["spec_judgment"] != rv_other["spec"],
         v.one_line(d))
    d = v.decide("T1", "높음", "codex", table=t)
    case("V13 T1/높음 codex lane 판정 구조(비패스트트랙 · effort high · 상한 · 엔진 모델 분기)",
         d.tier == "T1" and d.risk == "높음" and d.lane_family == "codex" and d.kind == "impl"
         and d.fasttrack is False and d.effort == "high" and d.max_rounds == 3
         and d.reviewer_family == "claude" and d.reviewer_model_engine != d.reviewer_model
         and bool(d.engine_when), d)
    line = v.one_line(v.decide("T3", "높음", "agy", table=t))
    case("V14 T3 패스트트랙 제외 안내: 위험 높음은 T2/높음 행(effort high)", "T2/높음" in line, line)

    import shutil
    import tempfile
    base = Path(tempfile.mkdtemp(prefix="vpol_"))
    try:
        g = lambda *a: subprocess.run(["git", *a], cwd=base, capture_output=True, text=True)  # noqa: E731
        g("init", "-q", "-b", "main")
        g("config", "user.name", "t")
        g("config", "user.email", "t@example.invalid")
        (base / "dev").mkdir()
        plan = ("# PLAN x\n\n- 상태: 현행\n\n## 8. 할 일\n\n| ID | 상태 | 의존 | 쓰는 파일 | 적합 계열 | 명세 앵커 |\n"
                "|:---|:---|:---|:---|:---|:---|\n| Q1 | pickable | — | a | agy | PLAN Q1 [일반 · T1/높음] |\n")
        (base / "dev" / "PLAN-x.md").write_text(plan, encoding="utf-8")
        shutil.copy(TABLE, base / "dev" / "verification-policy.toml")
        g("add", "-A")
        g("commit", "-q", "-m", "seed")
        (base / "dev" / "PLAN-x.md").write_text(plan.replace("T1/높음", "T2/낮음"), encoding="utf-8")
        at_head = v.line_for(base, "Q1", "agy4", "HEAD")
        at_tree = v.line_for(base, "Q1", "agy4", None)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    case("V15 finish 적용 행은 커밋 기준 — 작업 트리만 바꾼 PLAN(T2/낮음)을 쓰지 않음",
         "effort high" in at_head and "패스트트랙" in at_tree, f"head={at_head}\ntree={at_tree}")

    names = sorted(x.name for x in (ROOT / "dev").glob("*policy*.toml"))
    case("V10 정책 파일은 하나(HD-113 — 새 정책은 행으로)", names == ["verification-policy.toml"], names)

    print(f"\n결과: {passed}/{total} 통과")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
