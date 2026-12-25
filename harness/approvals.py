"""승인 항목 · 예외 대조 (WO-H202). 종료 때 승인된 결정이 구현 · 시험 · 이월 중 어디로 갔는지 맞춘다.

사용: python harness/approvals.py --wo WO-NN [--json]   종료 0 막힘 없음 · 1 막힘 · 2 설정 오류

A 배정 결정 (막힘): reports/decisions.md 결정 행(첫 칸 **D-NN**) 중 마지막 칸(지키는 테스트)에 WO-NN 낱말이 있거나
  "개별 결정 WO-NN" 제목 아래 있는 행. 마지막 칸에 tests/ 시험 파일(HEAD 에 추적됨, test_*.py · *_test.py) ·
  "이월 → <다른 WO>" · "변경 → <다른 D-NN>" · "(없음: 이유)" 중 하나가 있어야 한다. "WO-06" 처럼 슬라이스 이름만
  있으면 어떤 시험이 지키는지 알 수 없다(D-07 누락 사례).
B 게이트 기준 변경 (보고): 첫 H3 승인 시점 커밋 · 기준 태그 중 이른 것 이후 config/slices.toml 의 이 WO 슬라이스
  (키가 WO 이거나 wo = WO) override · mutation_config 값 변경.
C 사후 확인 대기 (보고): 배정 결정이 있는 표 바로 뒤 "결정자:" 줄에 "확인 전".
D 만료 조건 (보고): docs/approvals.json approvals.* 의 expires_when.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from harness import textio
except ImportError:  # harness/ 를 sys.path 에 두고 실행할 때
    import textio

ROOT = Path(__file__).resolve().parents[1]
DECISIONS = ROOT / "reports" / "decisions.md"
APPROVALS = ROOT / "docs" / "approvals.json"
SLICES_REL = "config/slices.toml"
GATES = ROOT / "config" / "gates.toml"

ID_CHARS = "A-Za-z0-9_-"
WO_ID = r"WO-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"
ROW_RE = re.compile(r"^\|\s*\*\*(D-\d+)\*\*\s*\|")
HEADING_RE = re.compile(r"^#{1,6}\s")
SECTION_RE = re.compile(rf"^#{{1,6}}\s+개별 결정\s+({WO_ID})(?![{ID_CHARS}])")
# (r2 F-02) 경로 경계는 ASCII — 한글 조사가 붙어도(test_a.py에서) 경로를 놓치지 않는다
TEST_PATH_RE = re.compile(r"(?<![\w/.-])(tests/[\w./-]+?\.py)(?![\w/.-])", re.ASCII)
# (r2 F-02) 읽지 못한 tests/…py 조각(앞에 / · 글자가 붙음 등)은 확인할 수 없는 경로 — 조용히 버리지 않는다
TEST_TOKEN_RE = re.compile(r"[\w./-]*tests/[\w./-]*\.py[\w./-]*", re.ASCII)
# (r2 F-02) 시험 노드 ID 문법: .py 뒤 ::이름(::이름…)[매개변수]
NODE_SUFFIX_RE = re.compile(r"(?<=\.py)::[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*(?:\[[^\]]*\])?", re.ASCII)
# (r2 F-01) 이월 · 변경 사슬(이월 → WO-51 → WO-60)은 마지막 대상이 기준
CARRIED_RE = re.compile(rf"이월((?:\s*(?:→|->)\s*{WO_ID}(?![{ID_CHARS}]))+)")
CHANGED_RE = re.compile(r"변경((?:\s*(?:→|->)\s*D-\d+(?!\d))+)")
WO_IN_RE = re.compile(rf"{WO_ID}(?![{ID_CHARS}])")
D_IN_RE = re.compile(r"D-\d+(?!\d)")
FENCE_RE = re.compile(r"^\s*(?:>\s*)*(`{3,}|~{3,})(.*)$")
NONE_RE = re.compile(r"\(없음:\s*[^\s)][^)]*\)")


def wo_word(wo: str) -> re.Pattern[str]:
    # (r1 F-02) 낱말 경계는 ASCII 식별자 기준 — 한글 조사가 붙어도(WO-51에서) 같은 WO, WO-51-1 은 다른 WO
    return re.compile(rf"(?<![{ID_CHARS}]){re.escape(wo)}(?![{ID_CHARS}])")


def split_row(line: str) -> list[str]:
    """(r1 F-05 · r2 F-03) 표 한 줄을 칸으로. 코드 스팬 = 같은 길이의 닫는 백틱 런이 있는 백틱 런(안 닫힌 백틱 ·
    \\` 는 글자). \\| 는 칸 안 파이프, \\\\ 는 글자 역슬래시(그 뒤 | 는 칸 구분). 앞뒤 파이프는 하나씩만 뗀다."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    # (r3 F-01) 코드 스팬 밖에서만 \\ + 다음 글자를 건너뛴다. 여는 백틱 런을 만나면 같은 길이의 다음 런을
    # (안쪽 역슬래시와 상관없이 — 코드 스팬 안 \\ 는 글자) 찾아 닫는다. 없으면 그 백틱은 글자
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            i += 2
            continue
        if s[i] == "`":
            j = i
            while j < len(s) and s[j] == "`":
                j += 1
            k, close = j, -1
            while k < len(s):
                if s[k] == "`":
                    e = k
                    while e < len(s) and s[e] == "`":
                        e += 1
                    if e - k == j - i:
                        close = e
                        break
                    k = e
                else:
                    k += 1
            if close >= 0:
                spans.append((i, close))
                i = close
            else:
                i = j
            continue
        i += 1
    out: list[str] = []
    cur: list[str] = []
    i = 0
    last_delim = False
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            cur.append("|" if s[i + 1] == "|" else s[i:i + 2])
            i += 2
            last_delim = False
            continue
        if ch == "|" and not any(a <= i < b for a, b in spans):
            out.append("".join(cur).strip())
            cur = []
            last_delim = True
            i += 1
            continue
        cur.append(ch)
        if not ch.isspace():
            last_delim = False
        i += 1
    tail = "".join(cur).strip()
    if not (last_delim and tail == ""):
        out.append(tail)
    return out


def tracked(rel: str) -> bool:
    return git("cat-file", "-e", f"HEAD:{rel}").returncode == 0


def test_paths(cell: str) -> tuple[list[str], list[str]]:
    """(r1 F-03 · r2 F-02) 칸의 tests/ 경로와 읽지 못한 tests/…py 조각. ::시험이름[매개변수] 는 떼고 찾는다."""
    clean = NODE_SUFFIX_RE.sub(" ", cell)
    paths = TEST_PATH_RE.findall(clean)
    odd = [t for t in TEST_TOKEN_RE.findall(clean) if t not in paths]
    return paths, odd


def bad_test_path(rel: str) -> str | None:
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return "경로에 . · .. · 빈 칸"
    name = parts[-1]
    if not (name.startswith("test_") or name.endswith("_test.py")):
        return "시험 파일 이름이 아님(test_*.py · *_test.py)"
    if not tracked(rel):
        return "HEAD 에 추적되지 않음"
    return None


def read_decisions(wo: str) -> tuple[list[dict], list[str]]:
    """배정 결정 목록과 사후 확인 대기 ID."""
    if not DECISIONS.is_file():
        return [], []
    lines = DECISIONS.read_text(encoding="utf-8").lstrip("\ufeff").splitlines()
    word = wo_word(wo)
    assigned: list[dict] = []
    unconfirmed: list[str] = []
    section_wo: str | None = None
    pending_ids: list[str] = []  # (r1 F-07) 다음 "결정자:" 줄이 확인 상태를 정하는 배정 결정
    fence: str | None = None
    in_table = False
    for ln in lines:
        # (r2 F-04) 코드 블록 안(예시 · # 주석)은 보지 않는다
        fm = FENCE_RE.match(ln)
        if fence is None and fm and not (fm.group(1)[0] == "`" and "`" in fm.group(2)):
            fence = fm.group(1)
            continue
        if fence is not None:
            if fm and fm.group(1)[0] == fence[0] and len(fm.group(1)) >= len(fence) and not fm.group(2).strip():
                fence = None
            continue
        # (r2 F-04) 결정자 줄은 바로 위 표에만 — 새 표 · 문단이 오면 앞 표의 대기 목록을 비운다
        is_table = ln.lstrip().startswith("|")
        if is_table and not in_table:
            pending_ids = []
        elif ln.strip() and not is_table and not ln.startswith("결정자:"):
            pending_ids = []
        in_table = is_table
        if HEADING_RE.match(ln):
            m = SECTION_RE.match(ln)
            section_wo = m.group(1) if m else None
            pending_ids = []
            continue
        if ln.startswith("결정자:"):
            if "확인 전" in ln:
                unconfirmed.extend(pending_ids)
            pending_ids = []
            continue
        m = ROW_RE.match(ln)
        if not m:
            continue
        cell = split_row(ln)[-1]
        if not (word.search(cell) or section_wo == wo):
            continue
        did = m.group(1)
        pending_ids.append(did)
        paths, odd = test_paths(cell)
        c_chains = CARRIED_RE.findall(cell)
        c_last = WO_IN_RE.findall(c_chains[-1])[-1] if c_chains else None
        d_chains = CHANGED_RE.findall(cell)
        d_last = D_IN_RE.findall(d_chains[-1])[-1] if d_chains else None
        carried = [c_last] if c_last and c_last != wo else []
        changed = [d_last] if d_last and d_last != did else []
        if paths or odd:
            problems = {p: bad_test_path(p) for p in paths}
            problems.update({t: "시험 경로로 읽을 수 없음" for t in odd})
            missing = [f"{p} ({why})" for p, why in problems.items() if why]
            assigned.append({"id": did, "status": "bad_path" if missing else "test", "cell": cell,
                             "missing_paths": missing})
        elif carried:
            assigned.append({"id": did, "status": "carried", "cell": cell})
        elif changed:
            assigned.append({"id": did, "status": "changed", "cell": cell})
        elif NONE_RE.search(cell):
            assigned.append({"id": did, "status": "none", "cell": cell})
        else:
            assigned.append({"id": did, "status": "missing", "cell": cell})
    return assigned, unconfirmed


def git(*a: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")


def base_tag(wo: str) -> str:
    pat = "{compact}-base"
    try:
        h = tomllib.loads(GATES.read_text(encoding="utf-8")).get("harness", {}) if GATES.is_file() else {}
        if isinstance(h.get("base_tag"), str):
            pat = h["base_tag"]
    except Exception:
        pass
    return pat.format(compact=wo.lower().replace("-", ""), wo=wo)


def flatten(prefix: str, v: object, out: dict[str, object]) -> None:
    if isinstance(v, dict):
        for k, x in v.items():
            flatten(f"{prefix}.{k}" if prefix else str(k), x, out)
    else:
        out[prefix] = v


def gate_config(text: str | None, wo: str, where: str) -> dict[str, object]:
    """이 WO 슬라이스(키가 WO 이거나 wo = WO, r1 F-08)의 override · mutation_config 를 평평하게. 깨졌으면 오류."""
    if text is None:
        return {}
    try:
        table = tomllib.loads(text.lstrip("﻿")).get("slice", {})
    except Exception as err:
        raise ValueError(f"{where} {SLICES_REL} 깨짐: {err}") from err
    out: dict[str, object] = {}
    if not isinstance(table, dict):
        raise ValueError(f"{where} {SLICES_REL} 의 slice 가 표가 아님")  # (r2 F-05)
    for sid, s in table.items():
        if sid == wo and not isinstance(s, dict):
            raise ValueError(f"{where} {SLICES_REL} 의 slice.{sid} 가 표가 아님")
        if not (isinstance(s, dict) and (sid == wo or s.get("wo") == wo)):
            continue
        for key in ("override", "mutation_config"):
            if key in s:
                flatten(f"{sid}.{key}" if sid != wo else key, s[key], out)
    return out


def commit_of(ref: str) -> str | None:
    p = git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None


def gate_baseline(wo: str) -> tuple[str | None, str]:
    """비교 기준 커밋: 이 WO 의 첫 H3 승인 시점 커밋과 기준 태그 중 더 이른 것.

    기준 태그는 재잠금 때 옮겨질 수 있다(예: S9 1회차 뒤 기준 태그 이동). 그러면 그 사이의 게이트 기준
    변경(G3 하한 80 → 75)이 기준 태그 앞에 놓여 보이지 않는다. 사람이 승인한 시점(H3)이 기준이다.
    원장이 깨졌으면 오류(r1 F-08) — 기준 태그로 조용히 넘어가지 않는다.
    """
    from events import current_base_tag, read_events  # noqa: PLC0415
    try:
        evs = read_events()
    except Exception as err:  # noqa: BLE001
        raise ValueError(f"reports/events.jsonl 손상: {err}") from err
    cands: list[tuple[str, str]] = []
    for e in evs:
        if (isinstance(e, dict) and e.get("kind") == "human_wait_end" and e.get("wo") == wo and e.get("stage") == "H3"
                and isinstance(e.get("head"), str) and re.fullmatch(r"[0-9a-fA-F]{7,40}", e["head"].strip())):
            head = e["head"].strip().lower()
            c = commit_of(head)
            if c and c.lower().startswith(head):
                cands.append((c, "h3"))
                break
    tag, _ = current_base_tag(evs, wo, ROOT)
    if git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}").returncode == 0:
        c = commit_of(f"refs/tags/{tag}")
        if c:
            cands.append((c, f"base_tag {tag}"))
    if not cands:
        return None, ""
    best = cands[0]
    for c in cands[1:]:
        if c[0] != best[0] and git("merge-base", "--is-ancestor", c[0], best[0]).returncode == 0:
            best = c
    return best


def gate_changes(wo: str) -> list[dict]:
    ref, src = gate_baseline(wo)
    if ref is None:
        return []
    old_p = git("show", f"{ref}:{SLICES_REL}")
    old = gate_config(old_p.stdout if old_p.returncode == 0 else None, wo, f"기준 {ref[:10]} 의")
    cur_path = ROOT / SLICES_REL
    new = gate_config(cur_path.read_text(encoding="utf-8") if cur_path.is_file() else None, wo, "지금")
    changes = []
    for k in sorted(set(old) | set(new)):
        if old.get(k, None) != new.get(k, None) or (k in old) != (k in new):
            changes.append({"key": k, "before": old.get(k), "after": new.get(k), "since": f"{src} {ref[:10]}"})
    return changes


def expiring() -> list[dict]:
    if not APPROVALS.is_file():
        return []
    doc = json.loads(APPROVALS.read_text(encoding="utf-8"))
    # (r2 F-05) 모양이 틀린 승인 파일은 조용히 빈 것으로 보지 않는다
    if not isinstance(doc, dict):
        raise ValueError("docs/approvals.json 이 객체가 아님")
    apps = doc.get("approvals", {})
    if not isinstance(apps, dict):
        raise ValueError("docs/approvals.json 의 approvals 가 객체가 아님")
    out = []
    if isinstance(apps, dict):
        for aid, a in apps.items():
            if isinstance(a, dict) and isinstance(a.get("expires_when"), str) and a["expires_when"].strip():
                out.append({"id": aid, "expires_when": a["expires_when"].strip(), "scope": a.get("scope")})
    return out


def audit(wo: str) -> dict:
    assigned, unconfirmed = read_decisions(wo)
    blockers = []
    for a in assigned:
        if a["status"] == "missing":
            blockers.append(f"{a['id']}: 지키는 테스트 칸에 tests/ 시험 파일 · '이월 → <다른 WO>' · '변경 → <다른 D-NN>' · "
                            f"'(없음: 이유)' 중 하나가 없음 (지금: {a['cell']})")
        elif a["status"] == "bad_path":
            blockers.append(f"{a['id']}: 지키는 테스트 칸의 경로를 쓸 수 없음: {', '.join(a['missing_paths'])}")
    return {"wo": wo, "assigned": assigned, "blockers": blockers, "unconfirmed": unconfirmed,
            "gate_changes": gate_changes(wo), "expiring": expiring()}


def main() -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser(description="승인 항목 · 예외 대조 (종료 때)")
    ap.add_argument("--wo", required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        d = audit(a.wo)
    except Exception as err:  # noqa: BLE001
        print(f"설정 오류: {err}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(d, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"{a.wo} 배정 결정 {len(d['assigned'])} 건")
        for x in d["assigned"]:
            print(f"  {x['id']}: {x['status']}")
        for b in d["blockers"]:
            print(f"막힘: {b}")
        if d["unconfirmed"]:
            print("사후 확인 대기: " + ", ".join(d["unconfirmed"]))
        for g in d["gate_changes"]:
            print(f"게이트 기준 변경({g['since']} 뒤): {g['key']} {g['before']!r} → {g['after']!r}")
        for e in d["expiring"]:
            print(f"만료 조건 있는 승인 {e['id']}: {e['expires_when']}")
    return 1 if d["blockers"] else 0


if __name__ == "__main__":
    sys.exit(main())
