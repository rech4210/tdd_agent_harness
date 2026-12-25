"""하네스 자기 검사: 사람 개입 시간 기록(mark.py)과 KPI 집계(kpi.py) 사례 (HD-16).

사람 시간은 두 가지로 잰다.
- 자동 대기 시간: lead(Claude)가 사람 판단이 필요한 지점에서 멈출 때 `mark.py wait-start`, 답을 받은 직후 `wait-end`
  (시각은 명령이 찍는다). 값은 "답이 오기까지 걸린 시간"이라 사람 시간의 상한이다. 막힌 지점 수 · 결정 수도 함께 센다.
- 사람이 찍는 판단 시간: 기존 `mark.py start/end` (보조, 그대로).

임시 git 저장소에 harness/ 를 복사하고 mark.py · kpi.py 를 실제로 실행한다.
사용: python harness/selftest/check_kpi_cases.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable


def make_project(base: Path, name: str) -> Path:
    proj = base / name
    shutil.copytree(ROOT / "harness", proj / "harness",
                    ignore=shutil.ignore_patterns("__pycache__", "selftest"))
    shutil.copytree(ROOT / "adapters", proj / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    (proj / "config").mkdir(parents=True)
    (proj / "config" / "gates.toml").write_text('[harness]\nadapter = "python"\n', encoding="utf-8", newline="\n")
    (proj / "reports").mkdir(parents=True)
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "config", "user.email", "t@example.invalid"],
                ["git", "config", "user.name", "t"], ["git", "add", "-A"], ["git", "commit", "-qm", "base"]):
        subprocess.run(cmd, cwd=proj, capture_output=True, text=True, check=True)
    return proj


def mark(proj: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([PY, "harness/mark.py", *args], cwd=proj, capture_output=True, text=True)


def events(proj: Path) -> list[dict]:
    p = proj / "reports" / "events.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def write_events(proj: Path, evs: list[dict]) -> None:
    lines = [json.dumps({"head": "abc1234", "branch": "main", **e}, ensure_ascii=False) for e in evs]
    (proj / "reports" / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def kpi_rows(proj: Path) -> dict[str, dict[str, str]]:
    """kpi.py 를 돌리고 reports/kpi.md 의 '작업 지시서별' 표를 {WO: {열: 값}} 으로 읽는다."""
    r = subprocess.run([PY, "harness/kpi.py"], cwd=proj, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"kpi.py 실패: {r.stderr.strip()[-300:]}")
    text = (proj / "reports" / "kpi.md").read_text(encoding="utf-8")
    section = text.split("## 작업 지시서별", 1)[1].split("\n## ", 1)[0]
    rows = [l for l in section.splitlines() if l.startswith("|")]
    if len(rows) < 3:
        return {}
    head = [c.strip() for c in rows[0].strip("|").split("|")]
    out = {}
    for l in rows[2:]:
        cells = [c.strip() for c in l.strip("|").split("|")]
        row = dict(zip(head, cells))
        out[row.get("WO", "")] = row
    return out


def ev(ts: str, kind: str, **f: object) -> dict:
    return {"ts": ts, "kind": kind, **f}


def recent(e: dict) -> bool:
    t = datetime.strptime(e["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return abs((datetime.now(timezone.utc) - t).total_seconds()) < 300


B2_TITLE = "## 사람 대기 자동 기록 (관측분)"
B2_DEC_SUB = "### 결정 확정 시각"
B2_APR_SUB = "### 완료 승인"


def dated_commit(proj: Path, when: str, files: dict[str, str | None], msg: str) -> str:
    """파일을 쓰고(None 이면 지움) committer · author 시각을 고정해 커밋, 전체 해시를 돌려준다 (WO-H150 B2)."""
    for rel, text in files.items():
        p = proj / rel
        if text is None:
            p.unlink(missing_ok=True)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    env = {**__import__("os").environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when}
    subprocess.run(["git", "add", "-A"], cwd=proj, capture_output=True, text=True, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--allow-empty", "-qm", msg],
                   cwd=proj, capture_output=True, text=True, check=True, env=env)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=proj, capture_output=True, text=True, check=True).stdout.strip()


def b2_report(proj: Path, *args: str) -> tuple[int, str, str]:
    """kpi.py 실행 → (종료 코드, 보고서 파일 본문, stderr)."""
    r = subprocess.run([PY, "harness/kpi.py", *args], cwd=proj, capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = proj / "reports" / "kpi.md"
    return r.returncode, (out.read_text(encoding="utf-8") if out.exists() else ""), r.stderr


def b2_section(text: str) -> str:
    if B2_TITLE not in text:
        return ""
    return text.split(B2_TITLE, 1)[1].split("\n## ", 1)[0]


def b2_strip(text: str) -> str:
    """보고서에서 B2 절만 뺀 나머지."""
    if B2_TITLE not in text:
        return text
    head, rest = text.split(B2_TITLE, 1)
    tail = rest.split("\n## ", 1)
    return head + ("## " + tail[1] if len(tail) > 1 else "")


def b2_table(chunk: str) -> list[dict[str, str]]:
    rows = [l for l in chunk.splitlines() if l.startswith("|")]
    if len(rows) < 2:
        return []
    head = [c.strip() for c in rows[0].strip("|").split("|")]
    return [dict(zip(head, [c.strip() for c in l.strip("|").split("|")])) for l in rows[2:]]


def b2_parts(sec: str) -> tuple[dict[str, dict[str, str]], str, str]:
    """B2 절 → (요약 {종류: 행}, 결정 상세 덩어리, 완료 승인 상세 덩어리)."""
    first = sec.split("\n### ", 1)[0]
    summary = {r.get("종류", ""): r for r in b2_table(first)}
    dec = sec.split(B2_DEC_SUB, 1)[1].split("\n### ", 1)[0] if B2_DEC_SUB in sec else ""
    apr = sec.split(B2_APR_SUB, 1)[1].split("\n### ", 1)[0] if B2_APR_SUB in sec else ""
    return summary, dec, apr


def b2_first_para(sec: str) -> str:
    return sec.strip().split("\n\n", 1)[0]


B2_A_EVENTS = [
    ev("2026-11-05T00:00:00Z", "human_wait_start", stage="DEC", wo="WO-H110"),
    ev("2026-11-05T00:10:00Z", "human_wait_end", stage="DEC", wo="WO-H110", decisions=1),
    ev("2026-11-05T01:00:00Z", "human_wait_start", stage="MERGE", wo="WO-H110"),
    ev("2026-11-05T01:05:00Z", "human_wait_end", stage="MERGE", wo="WO-H110", decisions=1),
    ev("2026-11-05T02:00:00Z", "human_wait_start", stage="H3", wo="WO-H111"),
    ev("2026-11-05T02:03:00Z", "human_wait_end", stage="H3", wo="WO-H111", decisions=1),
    ev("2026-11-05T02:04:00Z", "test_lock", head="aaaaaaa", files=1),
    ev("2026-11-05T03:00:00Z", "test_lock", head="bbbbbbb", files=1),
]

B2_CLAIMS_HEAD = "# 선점\n\n| 일감 | lane · 리드 | WO | 브랜치 | 집은 시각 | 상태 | 사용 턴 |\n|:---|:---|:---|:---|:---|:---|:---|\n"


def b2_claim_row(wo: str, status: str) -> str:
    n = wo.removeprefix("WO-H")
    return f"| 일{n} | agy1 · AGY | {wo} | lane-agy1/h{n}-a | 2026-10-20 09:09 | {status} | |\n"


def b2_build_a(p: Path, claims: bool = True) -> None:
    """고정값 A (SPEC-h150 §5.1). claims=False 면 LANE-CLAIMS 커밋을 빼서 고정값 B."""
    D, C = "dev/DECISIONS.md", "dev/LANE-CLAIMS.md"
    d = ("# 결정\n\n| 번호 | 결정 | 근거 | 위치 | 상태 |\n|:---|:---|:---|:---|:---|\n"
         "| HD-01 | 표 결정 | - | - | 확정 |\n\n### HD-02 (첫 결정)\n\n상태: 확정.\n")
    dated_commit(p, "2026-11-01T00:00:00Z", {D: d}, "a1")
    c = B2_CLAIMS_HEAD + b2_claim_row("WO-H110", "병합 abc1234")
    if claims:
        dated_commit(p, "2026-11-03T00:00:00Z", {C: c}, "a2")
    d += "\n### HD-03 (H110 ~ H112 완료 승인)\n\n- 완료 승인: WO-H110 · H111 · 가 H112. H1 · H2 는 계획 일감 이름.\n"
    dated_commit(p, "2026-11-03T02:30:00Z", {D: d}, "a3")
    c += b2_claim_row("WO-H111", "병합 bbb2222") + b2_claim_row("WO-H113", "병합 ccc3333")
    if claims:
        dated_commit(p, "2026-11-03T05:00:00Z", {C: c}, "a4")
    d += "\n### HD-04 (재승인)\n\n- 완료 승인: WO-H110 재승인 · WO-H113\n"
    dated_commit(p, "2026-11-04T00:00:00Z", {D: d}, "a5")
    d += "\n### HD-05 (묶음)\n\n상태: 확정.\n"
    dated_commit(p, "2026-11-05T00:00:00Z", {D: d}, "a6")
    c += b2_claim_row("WO-H114", "병합 ddd4444")
    if claims:
        dated_commit(p, "2026-11-05T00:30:00Z", {C: c}, "a7")
    d += "- 완료 승인: WO-H114\n"
    dated_commit(p, "2026-11-05T01:00:00Z", {D: d}, "a8")
    c += b2_claim_row("WO-H115", "병합 eee5555")
    d += "- 완료 승인: WO-H115\n"
    dated_commit(p, "2026-11-05T02:00:00Z", {D: d, **({C: c} if claims else {})}, "a9")
    d6 = d + "\n### HD-06 (되살림)\n\n상태: 확정.\n"
    dated_commit(p, "2026-11-06T00:00:00Z", {D: d6}, "a10")
    dated_commit(p, "2026-11-06T01:00:00Z", {D: d}, "a11")
    d6 += "\n### HD-02 후속 (같은 번호)\n\n- 메모.\n"
    dated_commit(p, "2026-11-06T02:00:00Z", {D: d6}, "a12")


B2_A_APPROVALS = {
    ("HD-03", "WO-H110"): ("abc1234", "2026-11-03T00:00:00Z", "2026-11-03T02:30:00Z", "150.0"),
    ("HD-03", "WO-H111"): ("없음", "시작 미관측", "2026-11-03T02:30:00Z", "시작 미관측"),
    ("HD-03", "WO-H112"): ("없음", "시작 미관측", "2026-11-03T02:30:00Z", "시작 미관측"),
    ("HD-04", "WO-H110"): ("없음", "시작 미관측", "2026-11-04T00:00:00Z", "시작 미관측"),
    ("HD-04", "WO-H113"): ("ccc3333", "2026-11-03T05:00:00Z", "2026-11-04T00:00:00Z", "1140.0"),
    ("HD-05", "WO-H114"): ("ddd4444", "2026-11-05T00:30:00Z", "2026-11-05T01:00:00Z", "30.0"),
    ("HD-05", "WO-H115"): ("eee5555", "2026-11-05T02:00:00Z", "2026-11-05T02:00:00Z", "0.0"),
}
B2_APR_COLS = ("병합 행", "병합 행 기록 시각", "승인 기록 시각", "자동 분")
B2_A, B2_S, B2_U, B2_MP, B2_MS = "자동 건수", "자동 분 합(시작 관측분)", "시작 미관측", "수동 기록(쌍)", "수동 분 합"


def b2_row(summary: dict[str, dict[str, str]], kind: str) -> list[str | None]:
    r = summary.get(kind, {})
    return [r.get(k) for k in (B2_A, B2_S, B2_U, B2_MP, B2_MS)]


def b2_cases(base: Path, case) -> None:
    """B2 사람 대기 자동 기록 (관측분) 사례 B2-01 · 02 · 05 · 06 (WO-H190 축소, SPEC-h150 v1.1 §5.1)."""
    # ---- 고정값 A
    p = make_project(base, "b2")
    b2_build_a(p)
    write_events(p, B2_A_EVENTS)
    rc, text, err = b2_report(p)
    sec = b2_section(text)
    summ, dec, apr = b2_parts(sec)
    dec_rows = b2_table(dec)
    dec_map = {r.get("결정"): r.get("확정 기록 시각") for r in dec_rows}
    case("B2-01 결정 확정: 6 · 기록 없음 · 6, 상세 첫 행 HD-06 되살린 시각, 표 행 HD-01, 같은 번호 한 번, 머리말 '커밋 기록 시각'",
         rc == 0 and b2_row(summ, "결정 확정")[:3] == ["6", "기록 없음", "6"]
         and bool(dec_rows) and dec_rows[0].get("결정") == "HD-06" and dec_rows[0].get("확정 기록 시각") == "2026-11-06T02:00:00Z"
         and dec_map.get("HD-01") == "2026-11-01T00:00:00Z" and [r.get("결정") for r in dec_rows].count("HD-02") == 1
         and len(dec_rows) == 6 and "커밋 기록 시각" in b2_first_para(sec),
         f"rc={rc} {b2_row(summ, '결정 확정')} {dec_rows} {err[-200:]}")

    apr_rows = b2_table(apr)
    got = {(r.get("승인 결정"), r.get("WO")): tuple(r.get(k) for k in B2_APR_COLS) for r in apr_rows}
    case("B2-02 완료 승인: 7 · 1320.0 · 3, 상세 7행 (승인 결정, WO) → 병합 행 · 시각 · 자동 분 전부 일치, H1 · H2 없음",
         b2_row(summ, "완료 승인")[:3] == ["7", "1320.0", "3"] and len(apr_rows) == 7 and got == B2_A_APPROVALS
         and not any(r.get("WO") in ("WO-H1", "WO-H2") for r in apr_rows),
         f"{b2_row(summ, '완료 승인')} {got}")

    # ---- 빈 프로젝트
    e = make_project(base, "b2-empty")
    rc2, t2, _ = b2_report(e)
    s2 = b2_section(t2)
    sm2, dec2, apr2 = b2_parts(s2)
    cells = [v for row in sm2.values() for k, v in row.items() if k != "종류"]
    case("B2-05 기록 없음 ≠ 0: 출처가 모두 없으면 세 행 모든 칸 '기록 없음', 0 · 0.0 · 0건 없음, 두 상세 '기록 없음'",
         rc2 == 0 and len(sm2) == 3 and len(cells) == 15 and all(c == "기록 없음" for c in cells)
         and dec2.strip() == "기록 없음" and apr2.strip() == "기록 없음" and "0건" not in s2,
         f"rc={rc2} {sm2} dec={dec2.strip()[:40]!r} apr={apr2.strip()[:40]!r}")

    # ---- 기존 보존: 같은 원장, B2 커밋 없음
    q = make_project(base, "b2-plain")
    write_events(q, B2_A_EVENTS)
    rcq, tq, _ = b2_report(q)
    tp_t = subprocess.run([PY, "harness/kpi.py", "--timing"], cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace")
    tq_t = subprocess.run([PY, "harness/kpi.py", "--timing"], cwd=q, capture_output=True, text=True, encoding="utf-8", errors="replace")
    i_h3, i_b2, i_lane = text.find("## 테스트 승인 대기 (H3, 자동)"), text.find(B2_TITLE), text.find("## lane 사건(자기 신고)")
    case("B2-06 기존 보존: 새 절을 뺀 기본 보고서 · --timing 출력이 B2 커밋 없는 같은 원장과 글자 그대로 같음, 절 순서 H3 → 새 절 → lane 사건",
         rcq == 0 and B2_TITLE in text and b2_strip(text) == b2_strip(tq) and tp_t.returncode == 0
         and tp_t.stdout == tq_t.stdout and B2_TITLE not in tp_t.stdout and 0 <= i_h3 < i_b2 < i_lane,
         f"strip_eq={b2_strip(text) == b2_strip(tq)} timing_eq={tp_t.stdout == tq_t.stdout} order={(i_h3, i_b2, i_lane)}")


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail))

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        b2_cases(base, case)

        # ---- mark.py: 자동 대기 기록
        p = make_project(base, "m1")
        r = mark(p, "wait-start", "DEC", "--wo", "WO-AK01")
        e = events(p)[-1] if events(p) else {}
        case("K01 wait-start DEC: human_wait_start 이벤트, 구간 · 작업 ID · 지금 시각",
             r.returncode == 0 and e.get("kind") == "human_wait_start" and e.get("stage") == "DEC"
             and e.get("wo") == "WO-AK01" and bool(e) and recent(e),
             f"exit={r.returncode} event={e} {r.stdout.strip()[-120:]} {r.stderr.strip()[-120:]}")
        r = mark(p, "wait-end", "DEC", "--wo", "WO-AK01", "--decisions", "4")
        e = events(p)[-1] if events(p) else {}
        case("K02 wait-end DEC --decisions 4: human_wait_end 이벤트에 decisions=4",
             r.returncode == 0 and e.get("kind") == "human_wait_end" and e.get("stage") == "DEC"
             and e.get("decisions") == 4 and e.get("wo") == "WO-AK01",
             f"exit={r.returncode} event={e} {r.stderr.strip()[-120:]}")

        p = make_project(base, "m2")
        r = mark(p, "wait-end", "DEC", "--wo", "WO-09", "--decisions", "1")
        case("K03 열린 wait-start 없이 wait-end → 거부(종료 코드 2), 기록 안 함",
             r.returncode == 2 and not events(p), f"exit={r.returncode} events={len(events(p))}")

        p = make_project(base, "m4")
        good_ids = ["WO-02", "WO-01b", "JS-01", "WO-AK01", "WO-H11"]
        bad_ids = ["WO_1", "abc", "WO-", "WO-AK"]
        ok_g = [mark(p, "note", "x", "--wo", w).returncode for w in good_ids]
        ok_b = [mark(p, "note", "x", "--wo", w).returncode for w in bad_ids]
        case("K05 작업 ID: WO-02 · WO-01b · JS-01 · WO-AK01 · WO-H11 받음, WO_1 · abc · WO- · WO-AK 거부",
             all(c == 0 for c in ok_g) and all(c == 2 for c in ok_b), f"good={ok_g} bad={ok_b}")

        p = make_project(base, "m6")
        r = mark(p, "wait-start", "H99", "--wo", "WO-09")
        case("K07 모르는 구간 H99 → 거부(종료 코드 2)", r.returncode == 2 and not events(p), f"exit={r.returncode}")

        # ---- kpi.py: 집계
        p = make_project(base, "k1")
        write_events(p, [
            ev("2026-10-10T10:00:00Z", "human_wait_start", stage="DEC", wo="WO-09", note=None),
            ev("2026-10-10T10:02:00Z", "human_start", stage="DEC", wo="WO-09", note=None),
            ev("2026-10-10T10:08:00Z", "human_end", stage="DEC", wo="WO-09", note=None),
            ev("2026-10-10T10:12:00Z", "human_wait_end", stage="DEC", wo="WO-09", decisions=4, note=None),
            ev("2026-10-10T11:00:00Z", "human_wait_start", stage="MERGE", wo="WO-09", note=None),
            ev("2026-10-10T11:03:00Z", "human_wait_end", stage="MERGE", wo="WO-09", decisions=1, note=None),
            ev("2026-10-10T12:00:00Z", "human_wait_start", stage="DEC", wo="WO-10", note=None),
            ev("2026-10-10T12:30:00Z", "human_wait_end", stage="DEC", wo="WO-10", decisions=2, note=None),
            ev("2026-10-10T13:00:00Z", "human_wait_start", stage="H3", wo="WO-10", note=None),
            ev("2026-10-10T09:00:00Z", "human_note", stage=None, note="memo", wo="WO-11"),
        ])
        try:
            rows = kpi_rows(p)
            err = ""
        except RuntimeError as x:
            rows, err = {}, str(x)
        w9, w10, w11 = rows.get("WO-09", {}), rows.get("WO-10", {}), rows.get("WO-11", {})
        cols = ["사람 대기(분, 자동)", "막힌 지점 수", "결정 수", "사람 시간(분, 보조)"]
        case("K08 WO-09: 대기 12 + 3 = 15분, 막힌 지점 2, 결정 5, 사람 시간(mark) 6분",
             [w9.get(c) for c in cols] == ["15.0", "2", "5", "6.0"],
             err or f"{[w9.get(c) for c in cols]}")
        case("K09 WO-10: 닫힌 대기 30분 + 열린 대기 1개는 '진행 중'으로 표시, 막힌 지점 2, 결정 2",
             (w10.get("사람 대기(분, 자동)") or "").startswith("30.0") and "진행 중" in (w10.get("사람 대기(분, 자동)") or "")
             and w10.get("막힌 지점 수") == "2" and w10.get("결정 수") == "2",
             err or f"{[w10.get(c) for c in cols]}")
        case("K10 대기 기록이 없는 작업(WO-11): 대기 '기록 없음', 막힌 지점 0, 결정 0, 사람 시간 '기록 없음'",
             [w11.get(c) for c in cols] == ["기록 없음", "0", "0", "기록 없음"],
             err or f"{[w11.get(c) for c in cols]}")

        # H-04: 원인은 역할과 별개. 전체 판정마다 --cause로 기록한다.
        p = make_project(base, "causes")
        (p / "config/gates.toml").write_text('[harness]\nadapter = "python"\n[[gate]]\nid = "G2"\nname = "minimal"\ncmd = ["python", "-c", "raise SystemExit(1)"]\n', encoding="utf-8")
        runs = []
        for cause in ("implementer", "test", "harness", "implementer"):
            r = subprocess.run([PY, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--wo", "WO-14", "--cause", cause], cwd=p, capture_output=True, text=True)
            runs.append(r)
        recorded = [e for e in events(p) if e.get("kind") == "gate_run"]
        report_path = p / "reports/gate_report.json"
        last_report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
        case("H04-01 판정 이벤트 · 보고서에 cause 기록 (실패 판정도 기록)",
             [e.get("cause") for e in recorded] == ["implementer", "test", "harness", "implementer"] and last_report.get("cause") == "implementer" and all(r.returncode == 1 for r in runs),
             f"exits={[r.returncode for r in runs]} events={recorded} stderr={runs[0].stderr.strip()}")
        # CLI 지원 여부와 별개로 KPI를 독립적으로 재현한다.
        write_events(p, [ev(f"2026-10-10T10:0{i}:00Z", "gate_run", wo="WO-14", role="implementer", cause=cause, passed=False, only=[], first_failed="G2", g0_violations=0, review_required=[], seconds=1) for i, cause in enumerate(("implementer", "test", "harness", "implementer"))])
        row = kpi_rows(p).get("WO-14", {})
        cause_cols = ["구현자 원인 회차", "테스트 · 재잠금 원인 회차", "하네스 원인 회차"]
        case("H04-02 KPI 원인별 열: 역할이 모두 implementer여도 2 / 1 / 1", [row.get(c) for c in cause_cols] == ["2", "1", "1"], str(row))
        budget = row.get("max_rounds 산정 회차")
        case("H04-03 max_rounds=2: 구현자 2회만 산정, 전체 4회로 초과시키지 않음", budget == "2" and int(budget) <= 2, str(row))
        r = subprocess.run([PY, "harness/run_gates.py", "--role", "implementer", "--base", "HEAD", "--wo", "WO-14", "--cause", "unknown"], cwd=p, capture_output=True, text=True)
        case("H04-R01 알 수 없는 원인 거부 · 이벤트 추가 없음", r.returncode == 2 and len(events(p)) == 4, f"exit={r.returncode}")

        # H-07: 기존 작업 ID와 함께 슬라이스 ID를 받는다.
        p = make_project(base, "slice-id")
        r = mark(p, "wait-start", "DEC", "--wo", "S01-app-state")
        r2 = mark(p, "wait-end", "DEC", "--wo", "S01-app-state", "--decisions", "1")
        case("H07-01 --wo 슬라이스 ID를 실제 대기 이벤트에 보존", r.returncode == 0 and r2.returncode == 0 and [e.get("wo") for e in events(p)] == ["S01-app-state", "S01-app-state"], f"exits={[r.returncode, r2.returncode]} {r.stdout.strip()}")

        # L7 (WO-H136): mark.py incident 기록 및 kpi.py 사건 절 검증
        p = make_project(base, "l7-incident")
        # L7-01: 정상 incident 기록
        r_inc = mark(p, "incident", "도구 버그 발생", "--wo", "WO-H136", "--category", "tool_defect", "--turns", "2", "--minutes", "5")
        evs = events(p)
        e_inc = evs[-1] if evs else {}
        case("L7-01 mark.py incident: lane_incident 이벤트 생성, category · turns · minutes · note 보존",
             r_inc.returncode == 0 and e_inc.get("kind") == "lane_incident" and e_inc.get("category") == "tool_defect"
             and e_inc.get("turns") == 2 and e_inc.get("minutes") == 5 and e_inc.get("note") == "도구 버그 발생"
             and e_inc.get("wo") == "WO-H136",
             f"exit={r_inc.returncode} event={e_inc} stderr={r_inc.stderr.strip()}")

        # L7-02: 인자 검증 및 배타성 제약
        r_bad_cat = mark(p, "incident", "메모", "--wo", "WO-H136", "--category", "invalid_cat")
        r_neg_turns = mark(p, "incident", "메모", "--wo", "WO-H136", "--category", "other", "--turns", "-1")
        r_neg_min = mark(p, "incident", "메모", "--wo", "WO-H136", "--category", "other", "--minutes", "-5")
        r_empty_note = mark(p, "incident", "   ", "--wo", "WO-H136", "--category", "other")
        r_no_wo = mark(p, "incident", "메모", "--category", "other")
        r_excl = mark(p, "wait-start", "DEC", "--wo", "WO-H136", "--category", "other")
        case("L7-02 mark.py incident 제약: 잘못된 카테고리 · 음수 · 빈 메모 · WO 누락 · 타 액션 옵션 사용 모두 종료 2",
             r_bad_cat.returncode == 2 and r_neg_turns.returncode == 2 and r_neg_min.returncode == 2
             and r_empty_note.returncode == 2 and r_no_wo.returncode == 2 and r_excl.returncode == 2,
             f"bad_cat={r_bad_cat.returncode} neg_turns={r_neg_turns.returncode} neg_min={r_neg_min.returncode} empty_note={r_empty_note.returncode} no_wo={r_no_wo.returncode} excl={r_excl.returncode}")

        # L7-03: kpi.py 의 ## lane 사건(자기 신고) 절 출력 및 핵심 지표 격리 (H136-S01)
        r_kpi = subprocess.run([PY, "harness/kpi.py"], cwd=p, capture_output=True, text=True)
        kpi_text = (p / "reports/kpi.md").read_text(encoding="utf-8") if (p / "reports/kpi.md").exists() else ""
        case("L7-03 kpi.py: ## lane 사건(자기 신고) 섹션 생성 및 카테고리 집계 반영",
             r_kpi.returncode == 0 and "## lane 사건(자기 신고)" in kpi_text
             and "tool_defect" in kpi_text and "| 1 | 2 | 5 |" in kpi_text,
             f"exit={r_kpi.returncode} text={kpi_text[-300:]}")

        # L7-05: kpi.py --timing 실행 시 lane_incident 사건 격리 검증 (H136-I03)
        r_timing = subprocess.run([PY, "harness/kpi.py", "--timing"], cwd=p, capture_output=True, text=True)
        case("L7-05 kpi.py --timing: lane_incident 가 WO별 요약에 추가되지 않고 격리됨 (H136-I03)",
             r_timing.returncode == 0 and "WO-H136" not in r_timing.stdout,
             f"exit={r_timing.returncode} stdout={r_timing.stdout[-200:]}")
        # G01 (WO-H111 에서 합침): 소비 제품 WO — 구현 실행 수가 미관측이 아니다
        p = make_project(base, "g01")
        write_events(p, [
            ev("2026-10-10T10:30:00Z", "gate_run", wo="WO-X1", role="implementer", passed=True, only=[], cause="implementer",
               first_failed=None, g0_violations=0, review_required=[], seconds=5.0),
            ev("2026-10-10T10:31:00Z", "human_note", stage=None, note="기준", wo="WO-X1"),
        ])
        try:
            row = kpi_rows(p).get("WO-X1", {})
            err = ""
        except RuntimeError as x:
            row, err = {}, str(x)
        case("G01 소비 제품 WO: 구현 실행 수 = '1' · 자체 점검 실행 수 ≠ '미관측'",
             row.get("구현 실행 수") == "1" and row.get("자체 점검 실행 수") != "미관측", err or f"{row}")

        # T (WO-H61 에서 합침): --timing 정상 1 · 손상 거부 1
        p = make_project(base, "timing")
        write_events(p, [
            ev("2026-10-20T10:00:00Z", "human_wait_start", stage="H3", wo="WO-A"),
            ev("2026-10-20T10:05:00Z", "human_wait_end", stage="H3", wo="WO-A", decisions=1),
        ])
        (p / "reports" / "kpi.md").write_text("KEEP\n", encoding="utf-8")
        before_ev = (p / "reports" / "events.jsonl").read_bytes()
        r_t = subprocess.run([PY, "harness/kpi.py", "--timing"], cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace")
        rep_t = (p / "reports" / "tdd-timing.md").read_text(encoding="utf-8") if (p / "reports" / "tdd-timing.md").exists() else ""
        case("T01 --timing: 종료 0 · 두 절 · 대기 300.0초 · stdout = tdd-timing.md · kpi.md · events 그대로",
             r_t.returncode == 0 and "## 단계별 시각" in rep_t and "## WO별 요약" in rep_t and "300.0" in rep_t
             and r_t.stdout.strip() == rep_t.strip() and (p / "reports" / "kpi.md").read_text(encoding="utf-8") == "KEEP\n"
             and (p / "reports" / "events.jsonl").read_bytes() == before_ev, f"{r_t.returncode} {r_t.stderr[-120:]}")
        bad_p = make_project(base, "corrupt")
        (bad_p / "reports" / "kpi.md").write_text("REAL\n", encoding="utf-8")
        (bad_p / "reports" / "tdd-timing.md").write_text("REAL\n", encoding="utf-8")
        (bad_p / "reports" / "events.jsonl").write_text('{"ts": "2026-10-20T10:00:00Z", "kind": "x"}\n{broken\n', encoding="utf-8")
        rd = subprocess.run([PY, "harness/kpi.py"], cwd=bad_p, capture_output=True, text=True)
        rt = subprocess.run([PY, "harness/kpi.py", "--timing"], cwd=bad_p, capture_output=True, text=True)
        case("T02 손상된 events → 두 모드 모두 종료 0 아님 · 기존 보고서 그대로",
             rd.returncode != 0 and rt.returncode != 0
             and (bad_p / "reports" / "kpi.md").read_text(encoding="utf-8") == "REAL\n"
             and (bad_p / "reports" / "tdd-timing.md").read_text(encoding="utf-8") == "REAL\n", f"{rd.returncode} {rt.returncode}")

        # H232-D01: 재잠금(re-lock) 슬라이스 리드타임 음수 및 이전 SHA 오집계 방지 (F04)
        import os as _os
        p_rl = make_project(base, "h232-relock")
        (p_rl / "f1.txt").write_text("1\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=p_rl, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "base1"], cwd=p_rl, check=True, capture_output=True)
        sha1 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=p_rl, check=True, capture_output=True, text=True).stdout.strip()
        e1 = dict(_os.environ, GIT_COMMITTER_DATE="2026-10-20T06:24:03Z", GIT_AUTHOR_DATE="2026-10-20T06:24:03Z")
        subprocess.run(["git", "tag", "-a", "wo01-base", "-m", "b1"], cwd=p_rl, check=True, capture_output=True, env=e1)
        (p_rl / "f2.txt").write_text("2\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=p_rl, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "base2"], cwd=p_rl, check=True, capture_output=True)
        sha2 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=p_rl, check=True, capture_output=True, text=True).stdout.strip()
        e2 = dict(_os.environ, GIT_COMMITTER_DATE="2026-10-20T10:26:44Z", GIT_AUTHOR_DATE="2026-10-20T10:26:44Z")
        subprocess.run(["git", "tag", "-a", "wo01-base-2", "-m", "b2"], cwd=p_rl, check=True, capture_output=True, env=e2)

        def _lead_col(md: str) -> str:
            lines = md.splitlines()
            hdr = next((ln for ln in lines if ln.startswith("| WO |") and "리드타임" in ln), "")
            row = next((ln for ln in lines if ln.startswith("| WO-01 |")), "")
            if not hdr or not row:
                return ""
            hc = [c.strip() for c in hdr.split("|")]
            rc = [c.strip() for c in row.split("|")]
            idx = next((i for i, c in enumerate(hc) if "리드타임" in c), -1)
            return rc[idx] if 0 <= idx < len(rc) else ""

        # 실제 run_gates.py 와 동일하게 SHA 로 기록된 원장: 이전 SHA 통과(10:27:44)는 무시, 현재 SHA 통과(10:30:03)만 3.3분
        write_events(p_rl, [
            ev("2026-10-20T06:51:35Z", "gate_run", wo="WO-01", role="implementer", base=sha1, passed=True, purpose="verdict"),
            ev("2026-10-20T10:26:44Z", "base_tag", wo="WO-01", tag="wo01-base-2", sha=sha2),
            ev("2026-10-20T10:27:44Z", "gate_run", wo="WO-01", role="implementer", base=sha1, passed=True, purpose="verdict"),
            ev("2026-10-20T10:30:03Z", "gate_run", wo="WO-01", role="implementer", base=sha2, passed=True, purpose="verdict"),
        ])
        r_rl = subprocess.run([PY, "harness/kpi.py"], cwd=p_rl, capture_output=True, text=True, encoding="utf-8", errors="replace")
        rep_rl = (p_rl / "reports" / "kpi.md").read_text(encoding="utf-8") if (p_rl / "reports" / "kpi.md").exists() else ""
        # 재잠금 뒤 이전 SHA 통과만 있는 상태: 음수/1.0 대신 —
        write_events(p_rl, [
            ev("2026-10-20T06:51:35Z", "gate_run", wo="WO-01", role="implementer", base=sha1, passed=True, purpose="verdict"),
            ev("2026-10-20T10:26:44Z", "base_tag", wo="WO-01", tag="wo01-base-2", sha=sha2),
            ev("2026-10-20T10:27:44Z", "gate_run", wo="WO-01", role="implementer", base=sha1, passed=True, purpose="verdict"),
        ])
        r_rl2 = subprocess.run([PY, "harness/kpi.py"], cwd=p_rl, capture_output=True, text=True, encoding="utf-8", errors="replace")
        rep_rl2 = (p_rl / "reports" / "kpi.md").read_text(encoding="utf-8") if (p_rl / "reports" / "kpi.md").exists() else ""
        lt1 = _lead_col(rep_rl)
        lt2 = _lead_col(rep_rl2)
        case(
            "H232-D01 재잠금 슬라이스 리드타임: 이전 SHA 통과(10:27) 제외 · 현재 SHA 통과(10:30) 3.3분 · 미통과 시 —",
            r_rl.returncode == 0 and lt1 == "3.3" and r_rl2.returncode == 0 and lt2 == "—",
            f"lt1={lt1!r} lt2={lt2!r} rc={r_rl.returncode},{r_rl2.returncode}",
        )

        # H239-A01: --timing 판정 커밋의 harness/UPSTREAM 앞 7자리 표시 · 없음/미존재 시 '미확인' · 한 WO 안 변경 시 모두 표시
        p_rev = make_project(base, "h239-rev")
        def _commit_up(val: str | None, msg: str) -> str:
            up = p_rev / "harness" / "UPSTREAM"
            if val is None:
                if up.exists():
                    up.unlink()
            else:
                up.parent.mkdir(parents=True, exist_ok=True)
                up.write_text(val + "\n", encoding="utf-8", newline="\n")
            subprocess.run(["git", "add", "-A"], cwd=p_rev, check=True, capture_output=True)
            subprocess.run(["git", "commit", "--allow-empty", "-qm", msg], cwd=p_rev, check=True, capture_output=True)
            return subprocess.run(["git", "rev-parse", "HEAD"], cwd=p_rev, check=True, capture_output=True, text=True).stdout.strip()

        c_none = _commit_up(None, "no upstream")
        c_a = _commit_up("a6e9c74" + "0" * 33, "rev a")
        c_b = _commit_up("e2a3b9a" + "0" * 33, "rev b")
        _commit_up("5fc5e2b" + "0" * 33, "current rev")
        write_events(p_rev, [
            ev("2026-12-24T01:00:00Z", "gate_run", wo="WO-08", role="implementer", passed=True, purpose="verdict", target_sha=c_a, seconds=10.0),
            ev("2026-12-24T02:00:00Z", "gate_run", wo="WO-09", role="implementer", passed=True, purpose="verdict", target_sha=c_none, seconds=10.0),
            ev("2026-12-24T03:00:00Z", "gate_run", wo="WO-10", role="implementer", passed=True, purpose="verdict", target_sha="dead" * 10, seconds=10.0),
            ev("2026-12-24T04:00:00Z", "gate_run", wo="WO-11", role="implementer", passed=True, purpose="verdict", target_sha=c_a, seconds=10.0),
            ev("2026-12-24T05:00:00Z", "gate_run", wo="WO-11", role="implementer", passed=True, purpose="verdict", target_sha=c_b, seconds=10.0),
        ])
        r_rev = subprocess.run([PY, "harness/kpi.py", "--timing"], cwd=p_rev, capture_output=True, text=True, encoding="utf-8", errors="replace")
        md_rev = r_rev.stdout
        def _tsum_col(md: str, wo_id: str, col: str) -> str:
            sec = md.split("## WO별 요약", 1)[1] if "## WO별 요약" in md else ""
            lines = [ln for ln in sec.splitlines() if ln.startswith("|")]
            if len(lines) < 3:
                return ""
            hc = [c.strip() for c in lines[0].strip("|").split("|")]
            for ln in lines[2:]:
                rc = [c.strip() for c in ln.strip("|").split("|")]
                if rc and rc[0] == wo_id and col in hc:
                    return rc[hc.index(col)]
            return ""
        got_revs = {w: _tsum_col(md_rev, w, "하네스 판") for w in ("WO-08", "WO-09", "WO-10", "WO-11")}
        case(
            "H239-A01 --timing 하네스 판: target_sha 기준 앞 7자리 · 누락/미존재는 미확인 · 변경 시 모두 표시",
            r_rev.returncode == 0
            and got_revs == {"WO-08": "a6e9c74", "WO-09": "미확인", "WO-10": "미확인", "WO-11": "a6e9c74 → e2a3b9a"}
            and "5fc5e2b" not in md_rev,
            f"rc={r_rev.returncode} got={got_revs} err={r_rev.stderr[-200:]}",
        )

        # H239-D01: Python -W error 로 kpi.py 임포트 시 SyntaxWarning 없음
        r_warn = subprocess.run(
            [PY, "-W", "error", "-c", "import sys; sys.path.insert(0, 'harness'); import kpi"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        case(
            "H239-D01 python -W error import kpi 경고 0건",
            r_warn.returncode == 0,
            f"rc={r_warn.returncode} err={r_warn.stderr[-240:]}",
        )

        # H243-K01: missing model_usage renders as "미수집" (not 0) in per_wo and usage section
        p_mu = make_project(base, "h243-missing-usage")
        write_events(p_mu, [
            {"ts": "2026-12-25T00:00:00Z", "kind": "gate_run", "wo": "WO-99", "role": "implementer",
             "passed": True, "seconds": 2.0, "g0_violations": 0, "review_required": [], "failed_cases": 0},
        ])
        r_mu = subprocess.run([PY, "harness/kpi.py"], cwd=p_mu, capture_output=True, text=True, encoding="utf-8", errors="replace")
        mu_rows = kpi_rows(p_mu) if r_mu.returncode == 0 else {}
        mu_wo = mu_rows.get("WO-99", {})
        mu_md = (p_mu / "reports" / "kpi.md").read_text(encoding="utf-8") if (p_mu / "reports" / "kpi.md").is_file() else ""
        mu_sec = mu_md.split("## 사용량 (역할 × 에이전트)", 1)[1].split("\n## ", 1)[0].strip() if "## 사용량 (역할 × 에이전트)" in mu_md else ""
        case(
            "H243-K01 사용량 미기록 WO → 작업 지시서별 '사용량' 과 사용량 절이 '미수집' (0 아님)",
            r_mu.returncode == 0 and mu_wo.get("사용량") == "미수집" and mu_sec == "미수집",
            f"rc={r_mu.returncode} wo={mu_wo.get('사용량')!r} sec={mu_sec!r}",
        )
    all_good = True
    for name, good, detail in results:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}{('  — ' + detail) if (detail and not good) else ''}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
