"""종료 뒤 다음 일 판정기. 리드와 독립 — 같은 저장소 상태면 누가 불러도 같은 답.

사용:
  python harness/resume.py [--json] [--main main]          # 판정만
  python harness/resume.py --claim <실행ID> [--json]        # resume 이면 (대상, main 커밋) 선점
  python harness/resume.py --release <실행ID> [--json]      # 선점 해제 (주인만)
  python harness/resume.py --hook claude                    # Claude Code Stop 훅 (stdin JSON)

판정 순서 (첫 일치): 열린 사람 대기 → wait · 종료 태그가 main 밖 → wait(병합 대기) ·
  진행 중(기준 태그 있고 종료 태그 없음) → resume(continue) · 의존이 모두 종료+병합된 다음 슬라이스 → resume(start) ·
  승인된 계획(docs/PRODUCT.md)의 예정 행 → resume(declare) · 남았지만 의존 미충족 → wait · 남은 것 없음 → done.
설정 · 계획(config/slices.toml · config/gates.toml · docs/PRODUCT.md)은 --main 커밋의 것을 읽는다(작업 트리 초안 무시).
종료 코드: resume 0 · wait 10 · done 11 · 설정 오류 2. 판정마다 resume_decision 이벤트를 남긴다.
CLI · 훅은 이 판정을 부르기만 한다. 금지 작업 · 예산은 판정하지 않는다(리드 규칙 · 사람 몫).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from events import current_base_tag_record, log_event, read_events  # noqa: E402
from explain import explain_resume_decision  # noqa: E402
import i18n  # noqa: E402
import textio  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SLICES_REL = "config/slices.toml"
GATES_REL = "config/gates.toml"
PRODUCT_REL = "docs/PRODUCT.md"
# (r2 H201-13④) WO-03 · WO-H201 · WO-03a · WO-UI-01 · (HW-23) S1 · S2 · S01-foo
WO_ID = r"WO-(?:[A-Za-z]+-)?[A-Za-z]*\d+[A-Za-z]?"
S_ID = r"S\d+[A-Za-z]?(?:-[a-z0-9-]+)?"
SLICE_ID = rf"(?:{WO_ID}|{S_ID})"
WO_RE = re.compile(rf"(?<![\w-]){WO_ID}(?![\w-])")
S_RE = re.compile(rf"(?<![\w-]){S_ID}(?![\w-])")
RANGE_RE = re.compile(r"(?<![\w-])WO-((?:[A-Za-z]+-)?[A-Za-z]*)(\d+)\s*[~～–—-]\s*(?:WO-)?((?:[A-Za-z]+-)?[A-Za-z]*)(\d+)(?![\w-])")
S_RANGE_RE = re.compile(r"(?<![\w-])S(\d+)\s*[~～–—-]\s*S?(\d+)(?![\w-])")
CLAIM_NAME = "harness-resume-claim.json"
CLAIM_TTL = 4 * 3600
LOCK_WAIT = 15
CODES = {"resume": 0, "wait": 10, "done": 11}
PENDING = ("결정 대기", "[결정")  # 미결 표기 (PRODUCT 템플릿)


def git(*a: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")


def show(sha: str, rel: str) -> str | None:
    """--main 커밋의 파일 내용. 없으면 None."""
    p = git("show", f"{sha}:{rel}")
    return p.stdout if p.returncode == 0 else None


def tag_names(sha: str) -> tuple[str, str]:
    text = show(sha, GATES_REL)
    h: object = {}
    if text is not None:
        try:
            h = tomllib.loads(text).get("harness", {})
        except Exception as err:  # (r1 H201-08) 깨진 게이트 설정은 기본 태그 패턴으로 넘기지 않는다
            raise ValueError(i18n.t(f"{GATES_REL} 깨짐: {err}", f"Invalid {GATES_REL}: {err}")) from err
    if not isinstance(h, dict):
        raise ValueError(i18n.t(f"{GATES_REL} [harness] 가 표가 아닙니다", f"{GATES_REL} [harness] must be a table"))
    b = h.get("base_tag", "{compact}-base")
    c = h.get("closed_tag", "{compact}-closed")
    if not (isinstance(b, str) and b.strip() and isinstance(c, str) and c.strip()):
        raise ValueError(i18n.t(
            f"{GATES_REL} base_tag · closed_tag 는 비어 있지 않은 문자열이어야 합니다",
            f"{GATES_REL} base_tag and closed_tag must be non-empty strings",
        ))
    return b, c


def load_slices(sha: str) -> list[dict]:
    text = show(sha, SLICES_REL)
    if text is None:
        raise ValueError(i18n.t(
            f"슬라이스 설정이 없습니다: {SLICES_REL} ({sha[:10]})",
            f"Slice config missing: {SLICES_REL} ({sha[:10]})",
        ))
    doc = tomllib.loads(text)
    table = doc.get("slice", {})
    if not isinstance(table, dict):
        raise ValueError(i18n.t("[slice] 표가 아닙니다", "[slice] must be a table"))
    out = []
    for sid, cfg in table.items():
        if not isinstance(cfg, dict):
            raise ValueError(i18n.t(f"[slice.{sid}] 표가 아닙니다", f"[slice.{sid}] must be a table"))
        deps = cfg.get("depends", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ValueError(i18n.t(f"[slice.{sid}].depends 는 문자열 목록이어야 합니다", f"[slice.{sid}].depends must be a list of strings"))
        hold = cfg.get("hold")
        if hold is not None and not (isinstance(hold, str) and hold.strip()):
            # (r1 H201-08) 빈 hold 는 보류인지 해제인지 알 수 없다 — 줄을 지우거나 이유를 적는다
            raise ValueError(i18n.t(
                f"[slice.{sid}].hold 는 비어 있지 않은 문자열이어야 합니다(해제는 줄을 지움)",
                f"[slice.{sid}].hold must be a non-empty string (remove the line to clear)",
            ))
        wo = cfg.get("wo", sid)
        if not (isinstance(wo, str) and wo.strip()):
            raise ValueError(i18n.t(f"[slice.{sid}].wo 는 비어 있지 않은 문자열이어야 합니다", f"[slice.{sid}].wo must be a non-empty string"))
        out.append({"id": sid, "wo": wo.strip(), "depends": deps, "hold": hold.strip() if hold else None})
    return out


def split_row(line: str) -> list[str]:
    """마크다운 표 한 줄을 칸으로. 역슬래시 파이프 · 코드 스팬 안 파이프는 칸을 나누지 않는다. 앞뒤 파이프는 하나씩만 뗀다.

    (r2 H201-13①) 코드 스팬은 같은 길이의 백틱 줄로만 닫힌다(CommonMark). 닫히지 않은 백틱은 글자로 본다.
    """
    st = line.strip()
    if st.startswith("|"):
        st = st[1:]
    if st.endswith("|") and not st.endswith("\\|"):
        st = st[:-1]
    # 닫히는 코드 스팬의 범위를 먼저 찾는다
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(st):
        if st[i] == "\\" and i + 1 < len(st):
            i += 2
            continue
        if st[i] == "`":
            j = i
            while j < len(st) and st[j] == "`":
                j += 1
            run = j - i
            k = j
            close = -1
            while k < len(st):
                if st[k] == "`":
                    m = k
                    while m < len(st) and st[m] == "`":
                        m += 1
                    if m - k == run:
                        close = m
                        break
                    k = m
                else:
                    k += 1
            if close >= 0:
                spans.append((i, close))
                i = close
                continue
            i = j
            continue
        i += 1

    def in_span(pos: int) -> bool:
        return any(a <= pos < b for a, b in spans)

    out, cur, i = [], [], 0
    while i < len(st):
        ch = st[i]
        if ch == "\\" and i + 1 < len(st) and st[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "|" and not in_span(i):
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    out.append("".join(cur).strip())
    return out


def head_name(cell: str) -> str:
    return cell.strip().strip("*_` ").strip()


def range_ok(pre: str, a: str, pre2: str, b: str) -> bool:
    return not (pre2 and pre2 != pre) and int(a) <= int(b) and int(b) - int(a) <= 200


def dep_ids(cell: str) -> list[str]:
    ids: list[str] = []
    for pre, a, pre2, b in RANGE_RE.findall(cell):
        if not range_ok(pre, a, pre2, b):
            continue
        lo, hi = int(a), int(b)
        ids += [f"WO-{pre}{n:0{len(a)}d}" for n in range(lo, hi + 1)]
    ids += WO_RE.findall(cell)
    for a, b in S_RANGE_RE.findall(cell):
        if int(a) <= int(b) and int(b) - int(a) <= 200:
            lo, hi = int(a), int(b)
            ids += [f"S{n:0{len(a)}d}" for n in range(lo, hi + 1)]
    ids += S_RE.findall(cell)
    seen: list[str] = []
    for x in ids:
        if x not in seen:
            seen.append(x)
    return seen


# (r3 H201-16) 인용(>) · 목록 표시 · 들여쓰기 안의 펜스도 펜스다
def unread_wo(cell: str) -> bool:
    """(r4 H201-20) 읽은 범위 · ID 를 지운 나머지에 홀로 선 WO 낱말이 남았나(WO-TBD, WO-01~WO-x 의 WO-x).
    worktree · network · Workers 같은 낱말 안의 wo 는 아니다."""
    # (r5 H201-23) dep_ids 가 실제로 펼친 범위만 지운다 — 역순 · 접두 다름 · 200 초과 범위는 남겨 미결로 본다
    if any(not range_ok(*g) for g in RANGE_RE.findall(cell)):
        return True
    rest = WO_RE.sub(" ", RANGE_RE.sub(" ", cell))
    return re.search(r"(?<![A-Za-z])WO(?![A-Za-z])", rest, re.IGNORECASE) is not None


FENCE_RE = re.compile(r"^\s*(?:>\s*)*(?:(?:[-*+]|\d+[.)])\s+)?(`{3,}|~{3,})(.*)$")
# (r3 H201-16) 표 · 초안 줄은 0 ~ 3 칸 들여쓰기만 (4 칸 이상 · 탭은 코드 블록이거나 목록 안)
TOP_RE = re.compile(r"^ {0,3}(?!\s)")


def fence_pos(ln: str) -> tuple[int, int, bool]:
    """펜스 줄의 자리: (인용 > 깊이, 펜스 글자의 열(목록 표시 포함 · 탭 = 4 칸), 목록 표시 있음)."""
    m = re.match(r"^((?:\s*>)*)([ \t]*)((?:[-*+]|\d+[.)])[ \t]+)?", ln)
    col = len(m.group(2).replace("\t", "    ")) + len((m.group(3) or "").replace("\t", "    "))
    return m.group(1).count(">"), col, bool(m.group(3))


def closes(opener: tuple[int, int, bool], ln: str) -> bool:
    """(r5 H201-24) CommonMark 처럼 닫는 펜스는 목록 표시 없이, 여는 펜스 열 + 3 칸 안쪽까지만.
    더 깊게 들여쓴 펜스는 바깥 블록 안의 예시다. 인용 깊이가 얕아지면 블록이 끝난 것으로 본다."""
    depth, col, marker = fence_pos(ln)
    if marker or depth > opener[0]:
        return False
    return depth < opener[0] or col <= opener[1] + 3


def ends_container(opener: tuple[int, int, bool], ln: str) -> bool:
    """(리드 수정) 안 닫힌 펜스가 든 인용 · 목록 항목이 끝났나 — CommonMark 에서는 그 블록과 함께 펜스도 끝난다.
    인용이 얕아지거나, 목록 항목 펜스(목록 표시 줄)의 내용 열보다 덜 들여쓴 줄, 들여쓴 펜스(열 4+)의
    열 - 3 보다 덜 들여쓴 줄. 빈 줄 · 최상위 펜스는 끝내지 않는다."""
    if not ln.strip():
        return False
    m = re.match(r"^((?:\s*>)*)([ \t]*)", ln)
    depth = m.group(1).count(">")
    if depth != opener[0]:
        return depth < opener[0]
    indent = len(m.group(2).replace("\t", "    "))
    if opener[2]:
        return indent < opener[1]
    return opener[1] > 3 and indent < opener[1] - 3


def unfenced(lines: list[str]) -> list[tuple[int, str]]:
    """(r2 H201-13②) 코드 블록 밖 줄. 여는 펜스와 같은 글자 · 같거나 긴 길이 · 뒤에 공백뿐인 줄만 닫는다.
    백틱 펜스의 정보 문자열에 백틱이 있으면 펜스가 아니다(줄 안 코드)."""
    out: list[tuple[int, str]] = []
    fence: str | None = None
    where: tuple[int, int, bool] = (0, 0, False)
    for i, ln in enumerate(lines):
        m = FENCE_RE.match(ln)
        if fence is not None and ends_container(where, ln):
            fence = None  # 블록이 끝났다 — 이 줄은 블록 밖 줄로 다시 본다
        if fence is None:
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = m.group(1)
                where = fence_pos(ln)
                continue
            out.append((i, ln))
        elif (m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip()
              and closes(where, ln)):
            # (r4 H201-21) 닫는 펜스는 여는 펜스와 같은 자리(인용 깊이 · 최상위 여부)여야 한다 —
            # 최상위 블록 안의 들여쓴 · 인용된 예시 펜스가 바깥 블록을 닫지 않게
            fence = None
    return out


def load_plan(sha: str, *, allow_s_ids: bool = True) -> dict:
    """docs/PRODUCT.md 의 슬라이스 순서 표들(머리에 "슬라이스 ID" · "상태"). 코드 블록 안 표는 건너뛴다.

    반환: {"draft": bool, "rows": [{"id", "status", "depends" | None, "pending"}]}. 없으면 빈 행.
    depends 가 None 이면 의존 열이 없어 판정할 수 없는 행(선언하지 않는다).
    같은 ID 가 여러 행이면 하나로 합친다 — 보류가 하나라도 있으면 보류, 상태 · 의존이 다르면 미결(r2 H201-12③).
    """
    text = show(sha, PRODUCT_REL)
    if text is None:
        return {"draft": False, "rows": []}
    lines = text.splitlines()
    body = unfenced(lines)
    # (r2 H201-13⑤) 인용 · 강조 · 코드 표시를 벗기고 본다. 코드 블록 안 예시는 보지 않는다
    draft = any(TOP_RE.match(ln) and re.match(r"^\s*(?:>\s*)*[-*]?\s*\**상태\**\s*[:：]\s*[`*_\s]*초안", ln)
                for _, ln in body[:40])
    rows: list[dict] = []
    k = 0
    while k < len(body):
        i, ln = body[k]
        nxt = body[k + 1] if k + 1 < len(body) else None
        if (TOP_RE.match(ln) and ln.lstrip().startswith("|") and nxt is not None and nxt[0] == i + 1 and nxt[1].strip()
                and set(nxt[1].replace("|", "").strip()) <= set(":- ")):
            head = [head_name(c) for c in split_row(ln)]
            if "슬라이스 ID" in head and "상태" in head:
                si, ti = head.index("슬라이스 ID"), head.index("상태")
                di = next((n for n, h in enumerate(head) if h.startswith(("기대는 것", "선행", "의존"))), None)
                k += 2
                while (k < len(body) and body[k][0] == body[k - 1][0] + 1 and TOP_RE.match(body[k][1])
                       and body[k][1].lstrip().startswith("|")):
                    c = split_row(body[k][1])
                    if len(c) > max(si, ti):
                        sid = c[si].strip("`* ")
                        id_pat = SLICE_ID if allow_s_ids else WO_ID
                        if re.fullmatch(id_pat, sid):
                            dcell = c[di] if di is not None and di < len(c) else None
                            deps = None if dcell is None else [d for d in dep_ids(dcell) if d != sid]
                            status = c[ti].strip("`* ")
                            # (r2 H201-13③) 미결 표기는 어느 칸에 있어도 미결
                            pending = any(m in cell for cell in c for m in PENDING)
                            # (r3 H201-15) 의존 칸에 WO 가 적혔는데 ID 를 하나도 못 읽으면 미결(모르는 표기를 의존 0 으로 보지 않음)
                            if dcell is not None and unread_wo(dcell):
                                pending = True
                            rows.append({"id": sid, "status": status, "depends": deps, "pending": pending})
                    k += 1
                continue
        k += 1
    merged: dict[str, dict] = {}
    order: list[str] = []
    for r in rows:
        if r["id"] not in merged:
            merged[r["id"]] = dict(r)
            order.append(r["id"])
            continue
        m = merged[r["id"]]
        differ = r["status"] != m["status"] or r["depends"] != m["depends"]
        # (r3 H201-18) 상태 우선순위: 보류 > 예정 > 그 밖 — 예정이 하나라도 있으면 미결 예정 행으로 남아 wait 로 보인다
        rank = lambda x: 2 if x.startswith("보류") else 1 if x.startswith("예정") else 0  # noqa: E731
        if rank(r["status"]) > rank(m["status"]):
            m["status"] = r["status"]
        if differ:
            m["pending"] = True
        m["pending"] = m["pending"] or r["pending"]
    return {"draft": draft, "rows": [merged[x] for x in order]}


def tag_commit(name: str) -> str | None:
    p = git("rev-parse", "--verify", "--quiet", f"refs/tags/{name}^{{commit}}")
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None


def is_ancestor(a: str, b: str) -> bool:
    return git("merge-base", "--is-ancestor", a, b).returncode == 0


def open_waits(events: list[dict], finished) -> list[str]:
    """(r1 H201-06) human_wait_* 와 human_* 는 따로 짝짓는다. 종료+병합된 WO 의 남은 대기는 막지 않는다."""
    count: dict[tuple[str, str, str], int] = {}
    for e in events:
        if not isinstance(e, dict):
            continue
        k = e.get("kind")
        if k not in ("human_wait_start", "human_wait_end", "human_start", "human_end"):
            continue
        pair = "wait" if k.startswith("human_wait") else "work"
        key = (pair, str(e.get("wo") or ""), str(e.get("stage") or ""))
        if k.endswith("_start"):
            count[key] = count.get(key, 0) + 1
        else:
            count[key] = max(0, count.get(key, 0) - 1)
    return [f"{wo or '-'} {stage}" + (i18n.t(" (사람 작업)", " (human task)") if pair == "work" else "")
            for (pair, wo, stage), n in count.items() if n > 0 and not finished(wo)]


def decide(main_ref: str) -> dict:
    p_main = git("rev-parse", "--verify", "--quiet", main_ref + "^{commit}")
    if p_main.returncode != 0:
        raise ValueError(i18n.t(f"가지를 찾을 수 없습니다: {main_ref}", f"Branch not found: {main_ref}"))
    main_sha = p_main.stdout.strip()
    slices = load_slices(main_sha)
    base_pat, closed_pat = tag_names(main_sha)
    try:
        events = read_events()
    except Exception as err:
        raise ValueError(i18n.t(f"reports/events.jsonl 손상: {err}", f"Corrupted reports/events.jsonl: {err}")) from err

    def res(decision: str, target: str | None, reason: str, kind: str | None = None) -> dict:
        nxt = f"python harness/step.py --slice {target}" if target else None
        return {"decision": decision, "kind": kind, "target": target, "reason": reason, "next": nxt,
                "main": main_ref, "main_sha": main_sha}

    def tag_state(wo: str) -> dict:
        compact = wo.lower().replace("-", "")
        base_rec = current_base_tag_record(events, wo)
        bt = None
        if base_rec is not None:
            rtag = base_rec.get("tag")
            if isinstance(rtag, str) and rtag.strip():
                bt = tag_commit(rtag.strip())
        if bt is None:
            bt = tag_commit(base_pat.format(compact=compact, wo=wo))
        ct = tag_commit(closed_pat.format(compact=compact, wo=wo))
        return {"base": bt, "closed": ct, "merged": bool(ct) and is_ancestor(ct, main_sha)}

    # (r1 H201-07) 슬라이스 ID 와 wo 둘 다로 찾는다 (slices.toml 의 wo = "WO-01" 분리)
    state: dict[str, dict] = {}
    for s in slices:
        st = tag_state(s["wo"])
        state[s["id"]] = st
        state[s["wo"]] = st
    declared = {s["id"] for s in slices} | {s["wo"] for s in slices}
    has_wo_only = (
        bool(declared)
        and not any(re.fullmatch(S_ID, d) for d in declared)
        and any(re.fullmatch(WO_ID, d) for d in declared)
    )
    plan = load_plan(main_sha, allow_s_ids=not has_wo_only)
    all_rows = plan["rows"]
    rows = [] if plan["draft"] else all_rows
    for r in all_rows:
        if r["id"] not in declared:
            state[r["id"]] = tag_state(r["id"])

    def ok(d: str) -> bool:
        # (r3 H201-17) slices · 계획에 없는 WO(정리된 과거 WO)도 태그로 본다
        if not d:
            return False
        if d not in state:
            state[d] = tag_state(d)
        return state[d]["merged"]

    waits = open_waits(events, ok)
    if waits:
        wlist = ", ".join(waits)
        return res("wait", None, i18n.t(f"열린 사람 대기: {wlist}", f"Open human wait(s): {wlist}"))
    # (r1 H201-03) 계획 행의 미병합 종료 태그도 병합 대기
    unmerged = [s["id"] for s in slices if state[s["id"]]["closed"] and not state[s["id"]]["merged"]]
    # (r2 H201-12②) 초안 계획이어도 미병합 종료 태그는 병합 대기
    unmerged += [r["id"] for r in all_rows if r["id"] not in declared and state[r["id"]]["closed"]
                 and not state[r["id"]]["merged"]]
    if unmerged:
        ulist = ", ".join(unmerged)
        return res("wait", None, i18n.t(
            f"종료 태그가 {main_ref} 에 병합되지 않음: {ulist}",
            f"Closed tag(s) not merged into {main_ref}: {ulist}",
        ))

    def plan_status(s: dict) -> str | None:
        for r in rows:
            if r["id"] in (s["id"], s["wo"]):
                return r["status"]
        return None

    for s in slices:
        ps = plan_status(s)
        if not s["hold"] and ps is not None and ps.startswith("보류"):
            s["hold"] = ps
    for s in slices:
        st = state[s["id"]]
        if st["base"] and not st["closed"] and not s["hold"]:
            return res("resume", s["id"], i18n.t(
                f"{s['id']} 진행 중(기준 태그 있음 · 종료 태그 없음) — 이어서 진행",
                f"{s['id']} in progress (base tag exists, no closed tag) — continue",
            ), "continue")
    for r in rows:
        st = state[r["id"]]
        # (r2 H201-12①) 승인된(예정 · 미결 아님) 행만 이어간다
        if (r["id"] not in declared and st["base"] and not st["closed"] and r["status"].startswith("예정")
                and not r["pending"]):
            # (r1 H201-03) 다른 가지에서 이미 시작된 계획 행 — 새로 선언하지 않고 이어간다
            return res("resume", r["id"], i18n.t(
                f"{r['id']} 진행 중(기준 태그 있음 · {main_ref} 의 slices.toml 에는 아직 없음) — 이어서 진행",
                f"{r['id']} in progress (base tag exists, not yet in slices.toml on {main_ref}) — continue",
            ), "continue")
    remaining = [s for s in slices if not state[s["id"]]["closed"] and not s["hold"]]
    for s in remaining:
        if all(ok(d) for d in s["depends"]):
            return res("resume", s["id"], i18n.t(
                f"{s['id']} 시작 가능(의존 충족) — 다음 일",
                f"{s['id']} ready to start (dependencies met)",
            ), "start")
    # (r1 H201-05) 선언은 상태가 "예정" 인 행만 · 미결 표기 · 의존 열 없음은 선언하지 않는다
    undecl = [r for r in rows if r["id"] not in declared and not state[r["id"]]["closed"]]
    planned = [r for r in undecl if r["status"].startswith("예정")]
    blocked: list[str] = []
    for r in planned:
        if r["pending"]:
            blocked.append(i18n.t(f"{r['id']} ← 결정 대기", f"{r['id']} ← awaiting decision"))
            continue
        if r["depends"] is None:
            blocked.append(i18n.t(f"{r['id']} ← 의존 열(기대는 것) 없음", f"{r['id']} ← missing depends column"))
            continue
        if all(ok(d) for d in r["depends"]):
            d_ = res("resume", r["id"], i18n.t(
                f"{r['id']} 승인된 계획(docs/PRODUCT.md)의 다음 행 · 의존 충족 — 명세(S1)부터",
                f"{r['id']} next approved row in docs/PRODUCT.md (dependencies met) — start with spec",
            ), "declare")
            d_["next"] = i18n.t(
                f"S1: {r['id']} 명세 · 시험 작성, config/slices.toml 에 [slice.{r['id']}] 선언",
                f"S1: write spec and tests for {r['id']}, declare [slice.{r['id']}] in config/slices.toml",
            )
            return d_
        blocked.append(f"{r['id']} ← " + ", ".join(d for d in r["depends"] if not ok(d)))
    why = [f"{s['id']} ← " + ", ".join(d for d in s["depends"] if not ok(d)) for s in remaining] + blocked
    if why:
        wlist = "; ".join(why)
        return res("wait", None, i18n.t(
            f"남은 슬라이스를 시작할 수 없음: {wlist}",
            f"Remaining slices cannot start yet: {wlist}",
        ))
    holds = [f"{s['id']}({s['hold']})" for s in slices if s["hold"] and not state[s["id"]]["closed"]]
    holds += [f"{r['id']}({r['status']})" for r in undecl if not r["status"].startswith(("예정", "완료"))]
    note = i18n.t(
        " — 계획 문서가 초안이라 계획 행은 보지 않음",
        " — plan document is still a draft; plan rows skipped",
    ) if plan["draft"] else ""
    hlist = ", ".join(holds)
    reason_done = i18n.t(
        "남은 슬라이스 없음" + (f" — 보류 · 미결: {hlist}" if holds else "") + note,
        "No remaining slices" + (f" — held/pending: {hlist}" if holds else "") + note,
    )
    return res("done", None, reason_done)


def claim_path() -> Path:
    p = git("rev-parse", "--git-common-dir")
    d = Path(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip() else Path(".git")
    return (d if d.is_absolute() else ROOT / d) / CLAIM_NAME


def read_claim(path: Path) -> tuple[bool, dict | None]:
    """(있음, 내용). 내용이 깨졌으면 (True, None)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, None
    except OSError:
        return True, None
    try:
        doc = json.loads(text)
    except Exception:
        return True, None
    return True, (doc if isinstance(doc, dict) else None)


class Mutex:
    """(r2 H201-11) 선점 파일 읽기 · 쓰기를 한 실행씩 — OS 파일 잠금(프로세스가 끝나면 커널이 푼다).

    잠금 파일(harness-resume-claim.json.lock)은 지우지 않는다. 오래된 잠금을 걷어내는 경합이 없다.
    """

    def __init__(self, target: Path) -> None:
        self.path = target.with_name(target.name + ".lock")
        self.f = None

    def __enter__(self) -> "Mutex":
        self.f = open(self.path, "a+b")
        deadline = time.time() + LOCK_WAIT
        while True:
            try:
                if os.name == "nt":
                    import msvcrt  # noqa: PLC0415
                    self.f.seek(0)
                    msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl  # noqa: PLC0415
                    fcntl.flock(self.f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.time() > deadline:
                    self.f.close()
                    raise TimeoutError(i18n.t("선점 잠금을 얻지 못했습니다", "Could not acquire claim lock"))
                time.sleep(0.05)

    def __exit__(self, *exc: object) -> None:
        try:
            if os.name == "nt":
                import msvcrt  # noqa: PLC0415
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl  # noqa: PLC0415
                fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self.f.close()


def write_atomic(path: Path, doc: dict) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def try_claim(run_id: str, d: dict) -> tuple[bool, str]:
    path = claim_path()
    key = f"{d['target']}@{d['main_sha']}"
    with Mutex(path):
        now = time.time()
        _, cur = read_claim(path)
        if cur is not None:
            ts = cur.get("ts")
            # (r1 H201-09) 미래 시각은 신선하지 않다 (시계 역행으로 영구 잠김 방지)
            fresh = isinstance(ts, (int, float)) and not isinstance(ts, bool) and 0 <= now - ts < CLAIM_TTL
            if cur.get("key") == key and fresh:
                if cur.get("run") == run_id:
                    return True, i18n.t("같은 실행", "same run")
                return False, i18n.t(
                    f"다른 실행 {cur.get('run')} 이 {d['target']} 을(를) 선점함",
                    f"Claimed by another run {cur.get('run')} for {d['target']}",
                )
        write_atomic(path, {"key": key, "run": run_id, "target": d["target"], "ts": now})
        return True, i18n.t("새로 선점", "claimed")


def release(run_id: str) -> tuple[int, str]:
    path = claim_path()
    with Mutex(path):
        exists, cur = read_claim(path)
        if not exists:
            return 0, i18n.t("선점이 없습니다.", "No active claim.")
        if cur is None:
            return 2, i18n.t(
                f"선점 파일이 깨져 주인을 알 수 없습니다 — 확인 뒤 직접 지우세요: {path}",
                f"Claim file is corrupted and owner is unknown — inspect and remove manually: {path}",
            )
        if cur.get("run") != run_id:
            return 2, i18n.t(
                f"주인이 아닙니다: 선점 실행 {cur.get('run')}",
                f"Not the owner: claimed by run {cur.get('run')}",
            )
        path.unlink()
        return 0, i18n.t("선점을 해제했습니다.", "Claim released.")


def out(text: str, err: bool = False) -> None:
    """(r1 H201-02) 콘솔 인코딩과 상관없이 UTF-8 로 쓴다."""
    stream = sys.stderr if err else sys.stdout
    stream.buffer.write((text + "\n").encode("utf-8"))
    stream.flush()


def is_unstarted_project(d: dict) -> bool:
    """계획 문서가 초안이고 선언된 일감이 하나도 없는 첫 실행 상태인지 확인한다."""
    if d.get("decision") != "done":
        return False
    main_sha = d.get("main_sha")
    if not isinstance(main_sha, str) or not main_sha.strip():
        return False
    try:
        return not load_slices(main_sha) and bool(load_plan(main_sha).get("draft"))
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    textio.configure_stdio()
    raw_argv = list(sys.argv[1:])
    i18n.set_lang(i18n.parse_lang_early(raw_argv))
    ap = argparse.ArgumentParser(
        description=i18n.t("종료 뒤 다음 일 판정 (resume · wait · done)", "Next-work decision after a run (resume · wait · done)")
    )
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--main", default="main")
    i18n.add_lang_arg(ap)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--claim", metavar="RUN_ID")
    g.add_argument("--release", metavar="RUN_ID")
    ap.add_argument("--hook", choices=["claude"])
    a = ap.parse_args(raw_argv)
    i18n.set_lang(a.lang)
    if a.hook and a.release:
        ap.error(i18n.t("--hook 과 --release 는 함께 쓸 수 없습니다", "--hook and --release cannot be used together"))

    if a.release:
        try:
            rc, msg = release(a.release)
        except Exception as err:  # noqa: BLE001
            rc, msg = 2, i18n.t(f"해제 실패: {err}", f"Release failed: {err}")
        if a.json:
            out(json.dumps({"released": rc == 0, "message": msg}, ensure_ascii=False))
        else:
            out(msg, err=rc != 0)
        return rc

    if a.hook:
        # (r1 H201-02) 바이트로 읽어 UTF-8 로 푼다. 터미널이면 읽지 않는다. 못 읽으면 막지 않는다(무한 반복보다 안전)
        try:
            raw = b"" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.buffer.read()
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return 0
        if not isinstance(payload, dict) or payload.get("stop_hook_active", False) is not False:
            return 0  # stop_hook_active 가 참(또는 알 수 없는 값)이면 막지 않는다

    try:
        d = decide(a.main)
    except Exception as err:  # noqa: BLE001
        if a.hook:
            return 0
        out(f"{i18n.t('설정 오류', 'Config error')}: {err}", err=True)
        return 2

    if a.claim:
        if d["decision"] == "resume":
            try:
                ok, why = try_claim(a.claim, d)
            except Exception as err:  # noqa: BLE001
                ok, why = False, i18n.t(f"선점 실패: {err}", f"Claim failed: {err}")
            d["claimed"] = ok
            if not ok:
                d.update(decision="wait", reason=why, kind=None)
        else:
            d["claimed"] = False

    try:
        log_event("resume_decision", decision=d["decision"], target=d["target"], reason=d["reason"],
                  wo=d["target"] or "", via=("hook" if a.hook else "cli"), run=a.claim)
    except Exception as err:  # noqa: BLE001
        if not a.hook:
            out(f"{i18n.t('경고', 'Warning')}: resume_decision {i18n.t('기록 실패', 'log failed')}: {err}", err=True)

    if a.hook:
        if d["decision"] == "resume":
            reason_msg = i18n.t(
                f"하네스 판정 resume: {d['reason']}. 다음 명령: {d['next']}",
                f"Harness decision resume: {d['reason']}. Next: {d['next']}",
            )
            out(json.dumps({"decision": "block", "reason": reason_msg}, ensure_ascii=False))
        return 0
    if a.json:
        out(json.dumps(d, ensure_ascii=False, indent=2))
    elif is_unstarted_project(d):
        lbl = explain_resume_decision(d["decision"], empty_draft=True) if not i18n.is_en() else "ready to start (new project)"
        out(f"{i18n.t('판정', 'Decision')}: {lbl}")
        out(i18n.t(
            "이유: 아직 시작한 기능이 없고 계획 문서(docs/PRODUCT.md)가 초안 상태입니다.",
            "Reason: No feature has started yet and docs/PRODUCT.md is still a draft.",
        ))
        out(i18n.t(
            '다음: 만들고 싶은 기능을 AI에게 말로 설명하세요. 예) "할 일을 추가하는 기능을 만들고 싶어. 하네스 절차대로 진행해 줘"',
            'Next: Describe the feature you want to build to your AI agent. Example: "Add a todo item feature following the harness workflow."',
        ))
    else:
        out(f"{i18n.t('판정', 'Decision')}: {d['decision']}" + (f" ({d['kind']})" if d.get("kind") else ""))
        out(f"{i18n.t('이유', 'Reason')}: {d['reason']}")
        if d.get("next"):
            out(f"{i18n.t('다음', 'Next')}: {d['next']}")
    if not a.json:
        try:
            import flow as _flow  # noqa: PLC0415
            out(_flow.format_unreviewed_line(_flow.unreviewed_summary(read_events(), ROOT)))
        except Exception:  # noqa: BLE001
            pass
    return CODES[d["decision"]]


if __name__ == "__main__":
    sys.exit(main())
