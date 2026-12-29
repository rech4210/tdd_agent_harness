"""하네스 자기 검사: WO-H213 — 분리 규칙 개정 (계열은 경고 · 기록, 막는 것은 세션 분리 · 읽기 전용, 탐색량 계측).

A. 계열: pairs = [] 허용 · 모든 계열 쌍은 advisory(경고 · 원장). pairs 키가 없으면 지금처럼 [설정] 위반.
S. 세션: mark.py session / review --session · --from-status 로 세션을 남기고 session_pairs 두 역할이 같은 세션이면 막는다.
   기록이 없으면 경고만. GA 도 원장으로 같은 검사를 한다.
D. 탐색량: review_run status.depth (claude stream-json 도구 호출) → mark.py review 원장 칸 · 얕음 경고 · kpi 집계.
R. 읽기 전용: claude 검토자에게 Bash 를 주지 않는다.
L. WO-H212 낮음 2건: 역할 활성화 경로의 같은 계열 경고 기록 · 작업 폴더 안 지시문 보관.
F. 기본 설정 · 문서.

사용: python harness/selftest/check_h213_separation_revision_cases.py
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
PY = sys.executable
TOOL = ROOT / "adapters" / "tools" / "review_run.py"
sys.path.insert(0, str(Path(__file__).resolve().parent))

AGENTS = """
[agents.claude]
family = "anthropic"

[agents.codex]
family = "openai"

[agents.agy]
family = "google"

[agents.agy2]
family = "google"
"""
ROLES = """
[roles.test_author]
allow = ["tests/**"]

[roles.implementer]
allow = ["src/**"]

[roles.reviewer]
allow = ["reports/**"]

[roles.adversary]
allow = ["reports/**"]

[roles.mutation_auditor]
allow = ["reports/**"]

[separation]
pairs = []
advisory_pairs = [["implementer", "reviewer"], ["implementer", "adversary"], ["test_author", "adversary"],
                  ["test_author", "mutation_auditor"]]
session_pairs = [["implementer", "reviewer"], ["implementer", "adversary"], ["test_author", "implementer"],
                 ["test_author", "reviewer"], ["test_author", "adversary"]]
"""
ASSIGN_TA_ADV_SAME = """
[slice.S1]
status = "open"
test_author = "agy"
implementer = "codex"
adversary = "agy2"
"""


def git_init(repo: Path) -> None:
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "config", "user.email", "t@example.invalid"],
                ["git", "config", "user.name", "t"], ["git", "add", "-A"], ["git", "commit", "-qm", "base"]):
        subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=True)


def make_repo(base: Path, name: str, roles: str = ROLES, assign: str = ASSIGN_TA_ADV_SAME) -> Path:
    repo = base / name
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM", "selftest"))
    cfg = repo / "config"
    cfg.mkdir(parents=True)
    for fname, text in {"gates.toml": '[harness]\nadapter = "python"\n', "agents.toml": AGENTS,
                        "roles.toml": roles, "assignments.toml": assign}.items():
        (cfg / fname).write_text(text, encoding="utf-8", newline="\n")
    (repo / "reports").mkdir()
    git_init(repo)
    return repo


def ga(repo: Path) -> tuple[int, dict, str]:
    p = subprocess.run([PY, "-B", "harness/check_assignments.py"], cwd=repo, capture_output=True, text=True,
                       encoding="utf-8")
    try:
        return p.returncode, json.loads(p.stdout), p.stderr
    except json.JSONDecodeError:
        return p.returncode, {"raw": p.stdout[:300]}, p.stderr


def mark(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([PY, "-B", "harness/mark.py", *args], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8")


def events(repo: Path, kind: str | None = None) -> list[dict]:
    f = repo / "reports" / "events.jsonl"
    if not f.is_file():
        return []
    rows = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [e for e in rows if kind is None or e.get("kind") == kind]


def append_event(repo: Path, ev: dict) -> None:
    with open(repo / "reports" / "events.jsonl", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"ts": "2026-12-20T00:00:00Z", **ev}, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- A. 계열은 경고만
def cases_family(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = make_repo(base, "fam")
    code, out, _ = ga(repo)
    warns = out.get("warnings") or []
    rows.append(("A01 pairs = [] 는 [설정] 위반이 아니다 · test_author↔adversary 같은 계열 → 종료 0 · 경고 1 건",
                 code == 0 and out.get("violations") == [] and len([w for w in warns if "test_author" in w
                                                                    and "adversary" in w]) == 1,
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))
    sep = events(repo, "separation_warning")
    rows.append(("A02 원장 separation_warning: pair [test_author, adversary] · family google",
                 len(sep) == 1 and sep[0].get("pair") == ["test_author", "adversary"] and sep[0].get("family") == "google",
                 f"events={sep}"))

    repo = make_repo(base, "nopairs", roles=ROLES.replace("pairs = []\n", ""))
    code, out, _ = ga(repo)
    rows.append(("A03 pairs 키 자체가 없으면 지금처럼 [설정] 위반 (옛 설정 보호)",
                 code == 1 and any("[설정]" in v and "pairs" in v for v in out.get("violations") or []),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo = make_repo(base, "badsess", roles=ROLES.replace('["test_author", "adversary"]]', '"test_author"]'))
    code, out, _ = ga(repo)
    rows.append(("A04 session_pairs 항목이 문자열 두 개짜리 목록이 아니면 [설정] 위반",
                 code == 1 and any("[설정]" in v and "session_pairs" in v for v in out.get("violations") or []),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo = make_repo(base, "hardkept", roles=ROLES.replace("pairs = []", 'pairs = [["test_author", "adversary"]]')
                     .replace('["test_author", "adversary"],\n', ""))
    code, out, _ = ga(repo)
    rows.append(("A05 프로젝트가 pairs 에 둔 쌍은 지금처럼 막는다 ([분리] 위반 · 종료 1)",
                 code == 1 and any("[분리]" in v for v in out.get("violations") or []),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))
    return rows


# ---------------------------------------------------------------- S. 세션 차단
def cases_session(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = make_repo(base, "sess")
    r = mark(repo, "session", "--wo", "WO-1", "--role", "implementer", "--value", "sess-A")
    rs = events(repo, "role_session")
    rows.append(("S01 mark.py session → 종료 0 · 원장 role_session {wo, role, session}",
                 r.returncode == 0 and len(rs) == 1 and rs[0].get("wo") == "WO-1" and rs[0].get("role") == "implementer"
                 and rs[0].get("session") == "sess-A", f"code={r.returncode} out={(r.stdout + r.stderr)[-200:]} ev={rs}"))

    r = mark(repo, "session", "--wo", "WO-1", "--role", "test_author", "--value", "sess-A")
    rows.append(("S02 테스트 작성 세션 = 구현 세션 → 종료 1 · 기록 안 함",
                 r.returncode == 1 and len(events(repo, "role_session")) == 1,
                 f"code={r.returncode} out={(r.stdout + r.stderr)[-200:]}"))

    r = mark(repo, "review", "claude-remote", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", "sess-A")
    rows.append(("S03 검토 세션 = 구현 세션 → 종료 1 · review_run 기록 안 함",
                 r.returncode == 1 and events(repo, "review_run") == [],
                 f"code={r.returncode} out={(r.stdout + r.stderr)[-200:]}"))

    r = mark(repo, "review", "claude-remote", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", "sess-B")
    rv = events(repo, "review_run")
    rows.append(("S04 다른 세션 → 종료 0 · reviewer_session · reviewer_role=reviewer · session_check=distinct",
                 r.returncode == 0 and len(rv) == 1 and rv[0].get("reviewer_session") == "sess-B"
                 and rv[0].get("reviewer_role") == "reviewer" and rv[0].get("session_check") == "distinct",
                 f"code={r.returncode} ev={rv}"))

    r = mark(repo, "review", "claude-remote", "--round", "2", "--defects", "0", "--wo", "WO-1")
    rv = events(repo, "review_run")
    rows.append(("S05 검토 세션 없음 → 종료 0 · stderr 경고 · session_check=unverified (병목 없음)",
                 r.returncode == 0 and len(rv) == 2 and rv[-1].get("session_check") == "unverified"
                 and "경고" in r.stdout + r.stderr, f"code={r.returncode} ev={rv[-1:]} out={(r.stdout + r.stderr)[-200:]}"))

    r = mark(repo, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-2", "--session", "sess-A")
    rv = events(repo, "review_run")
    rows.append(("S06 그 WO 에 구현 세션 기록이 없으면 → 종료 0 · session_check=unverified",
                 r.returncode == 0 and rv[-1].get("wo") == "WO-2" and rv[-1].get("session_check") == "unverified",
                 f"code={r.returncode} ev={rv[-1:]}"))

    r = mark(repo, "review", "adv", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", "sess-A",
             "--role", "adversary")
    rows.append(("S07 --role adversary 도 구현 세션과 같으면 종료 1",
                 r.returncode == 1 and len(events(repo, "review_run")) == 3, f"code={r.returncode} out={(r.stdout + r.stderr)[-200:]}"))

    r = mark(repo, "session", "--wo", "WO-1", "--role", "reviewer", "--value", "sess-Z")
    r2 = mark(repo, "session", "--wo", "WO-1", "--role", "implementer", "--value", " ")
    rows.append(("S08 mark.py session: 허용 밖 역할 · 빈 세션 → 종료 2",
                 r.returncode == 2 and r2.returncode == 2, f"codes={r.returncode},{r2.returncode}"))

    st = base / "sess-status.json"
    st.write_text(json.dumps({"session_id": "sess-A", "seconds": 12.0,
                              "depth": {"read_calls": 9, "opened_files": ["a.py"], "outside_files": 1,
                                        "index_used": True, "seconds": 12.0}}), encoding="utf-8")
    r = mark(repo, "review", "local", "--round", "3", "--defects", "0", "--wo", "WO-1", "--from-status", str(st))
    rows.append(("S09 --from-status 의 session_id 가 구현 세션과 같으면 종료 1",
                 r.returncode == 1 and len(events(repo, "review_run")) == 3, f"code={r.returncode} out={(r.stdout + r.stderr)[-200:]}"))

    code, out, _ = ga(repo)
    rows.append(("S10 정상 원장 → GA 세션 위반 없음", code == 0, f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))
    append_event(repo, {"kind": "review_run", "reviewer": "hand", "round": 9, "contract_defects": 0, "new_defects": None,
                        "wo": "WO-1", "reviewer_session": "sess-A", "reviewer_role": "reviewer"})
    code, out, _ = ga(repo)
    rows.append(("S11 손으로 쓴 원장(검토 세션 = 구현 세션)도 GA 가 [세션] 위반으로 잡는다",
                 code == 1 and any("[세션]" in v and "WO-1" in v for v in out.get("violations") or []),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo2 = make_repo(base, "nosesscfg", roles=ROLES.split("session_pairs")[0])
    mark(repo2, "session", "--wo", "WO-1", "--role", "implementer", "--value", "sess-A")
    r = mark(repo2, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", "sess-A")
    rv = events(repo2, "review_run")
    rows.append(("S12 session_pairs 가 없으면 막지 않는다 · session_check=not_configured",
                 r.returncode == 0 and len(rv) == 1 and rv[0].get("session_check") == "not_configured",
                 f"code={r.returncode} ev={rv}"))
    return rows


# ---------------------------------------------------------------- K. 맥락 계보 · P. 패스트트랙 예외 (r2, 사용자 결정 2026-12-20)
def cases_lineage(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = make_repo(base, "lin")
    r = mark(repo, "session", "--wo", "WO-1", "--role", "implementer", "--value", "N")
    r2 = mark(repo, "session", "--wo", "WO-1", "--role", "implementer", "--value", "N-cont", "--parent", "N")
    rs = events(repo, "role_session")
    rows.append(("K01 mark.py session --parent → 원장 role_session.parent",
                 r.returncode == 0 and r2.returncode == 0 and rs[-1].get("parent") == "N", f"ev={rs}"))

    r = mark(repo, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", "R1", "--parent", "N")
    rows.append(("K02 검토 세션이 구현 세션에서 이어짐(--parent N) → 종료 1 · 기록 안 함",
                 r.returncode == 1 and events(repo, "review_run") == [],
                 f"code={r.returncode} out={(r.stdout + r.stderr)[-200:]}"))

    r = mark(repo, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", "N-sub", "--parent", "N-cont")
    rows.append(("K03 계보를 두 단계 거슬러(N-sub → N-cont → N) 이어져도 종료 1",
                 r.returncode == 1 and events(repo, "review_run") == [], f"code={r.returncode}"))

    mark(repo, "session", "--wo", "WO-1", "--role", "test_author", "--value", "L")
    r = mark(repo, "session", "--wo", "WO-1", "--role", "implementer", "--value", "L-fork", "--parent", "L")
    rows.append(("K04 테스트 작성 세션에서 포크한 세션이 구현 → 종료 1",
                 r.returncode == 1 and not any(e.get("session") == "L-fork" for e in events(repo, "role_session")),
                 f"code={r.returncode} out={(r.stdout + r.stderr)[-200:]}"))

    r = mark(repo, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", "D")
    rv = events(repo, "review_run")
    rows.append(("K05 계보가 이어지지 않은 새 세션 → 종료 0 · session_check=distinct",
                 r.returncode == 0 and len(rv) == 1 and rv[0].get("session_check") == "distinct", f"code={r.returncode} ev={rv}"))

    append_event(repo, {"kind": "review_run", "reviewer": "hand", "round": 9, "contract_defects": 0, "new_defects": None,
                        "wo": "WO-1", "reviewer_session": "Z", "reviewer_role": "reviewer", "reviewer_parent": "N-cont"})
    code, out, _ = ga(repo)
    rows.append(("K06 GA: 손으로 쓴 원장의 계보 공유(Z → N-cont → N)도 [세션] 위반",
                 code == 1 and any("[세션]" in v and "WO-1" in v for v in out.get("violations") or []),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo2 = make_repo(base, "cyc")
    append_event(repo2, {"kind": "role_session", "wo": "WO-1", "role": "implementer", "session": "A", "parent": "B"})
    append_event(repo2, {"kind": "role_session", "wo": "WO-1", "role": "implementer", "session": "B", "parent": "A"})
    try:
        r = subprocess.run([PY, "-B", "harness/mark.py", "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-1",
                            "--session", "C"], cwd=repo2, capture_output=True, text=True, encoding="utf-8", timeout=30)
        ok = r.returncode == 0
    except subprocess.TimeoutExpired:
        ok = False
    rows.append(("K07 계보 순환(A↔B)이 있어도 멈추지 않는다 (무관한 세션 C → 종료 0)", ok, ""))
    return rows


FAST_ROLES = ROLES.replace("session_pairs =", "fasttrack_advisory = true\nsession_pairs =")


def cases_fasttrack(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = make_repo(base, "fast", roles=FAST_ROLES)
    mark(repo, "classify", "근거", "--wo", "WO-31", "--tier", "T3", "--risk", "medium", "--basis", "prospective", "--by", "lead")
    mark(repo, "session", "--wo", "WO-31", "--role", "test_author", "--value", "L")
    r = mark(repo, "session", "--wo", "WO-31", "--role", "implementer", "--value", "L")
    rs = [e for e in events(repo, "role_session") if e.get("role") == "implementer"]
    rows.append(("P01 패스트트랙(T3) WO: 테스트 작성 = 구현 맥락 → 종료 0 · stderr 경고 · context_check=fasttrack_shared",
                 r.returncode == 0 and len(rs) == 1 and rs[0].get("context_check") == "fasttrack_shared"
                 and "경고" in r.stdout + r.stderr, f"code={r.returncode} ev={rs} out={(r.stdout + r.stderr)[-200:]}"))
    code, out, _ = ga(repo)
    rows.append(("P02 GA: 패스트트랙 WO 의 테스트 작성↔구현 공유는 위반이 아니라 경고",
                 code == 0 and any("WO-31" in w for w in out.get("warnings") or []),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))
    r = mark(repo, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-31", "--session", "L")
    rows.append(("P03 패스트트랙이어도 구현↔검토 공유는 막는다 (종료 1)", r.returncode == 1, f"code={r.returncode}"))

    mark(repo, "classify", "근거", "--wo", "WO-32", "--tier", "T2", "--risk", "medium", "--basis", "prospective", "--by", "lead")
    mark(repo, "session", "--wo", "WO-32", "--role", "test_author", "--value", "L2")
    r = mark(repo, "session", "--wo", "WO-32", "--role", "implementer", "--value", "L2")
    mark(repo, "session", "--wo", "WO-33", "--role", "test_author", "--value", "L3")
    mark(repo, "classify", "근거", "--wo", "WO-33", "--tier", "T2", "--risk", "low", "--basis", "prospective", "--by", "lead")
    r2 = mark(repo, "session", "--wo", "WO-33", "--role", "implementer", "--value", "L3")
    mark(repo, "session", "--wo", "WO-34", "--role", "test_author", "--value", "L4")
    r3 = mark(repo, "session", "--wo", "WO-34", "--role", "implementer", "--value", "L4")
    rows.append(("P04 T2·중간 → 막음 · T2·낮음 → 경고로 통과 · 분류 없음 → 막음",
                 r.returncode == 1 and r2.returncode == 0 and r3.returncode == 1,
                 f"codes={r.returncode},{r2.returncode},{r3.returncode}"))
    mark(repo, "classify", "재분류", "--wo", "WO-33", "--tier", "T2", "--risk", "high", "--basis", "prospective", "--by", "user")
    code, out, _ = ga(repo)
    rows.append(("P05 마지막 분류가 패스트트랙 밖(T2·높음)으로 바뀌면 GA 가 [세션] 위반으로 잡는다",
                 code == 1 and any("[세션]" in v and "WO-33" in v for v in out.get("violations") or []),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo2 = make_repo(base, "nofast")
    mark(repo2, "classify", "근거", "--wo", "WO-31", "--tier", "T3", "--risk", "low", "--basis", "prospective", "--by", "lead")
    mark(repo2, "session", "--wo", "WO-31", "--role", "test_author", "--value", "L")
    r = mark(repo2, "session", "--wo", "WO-31", "--role", "implementer", "--value", "L")
    rows.append(("P06 fasttrack_advisory 키가 없으면(소비 저장소 기본) T3 여도 막는다", r.returncode == 1, f"code={r.returncode}"))

    mark(repo, "classify", "근거", "--wo", "WO-35", "--tier", "T3", "--risk", "low", "--basis", "prospective", "--by", "lead")
    mark(repo, "session", "--wo", "WO-35", "--role", "test_author", "--value", "L5")
    mark(repo, "session", "--wo", "WO-35", "--role", "implementer", "--value", "I5")
    r = mark(repo, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-35", "--session", "L5")
    r2 = mark(repo, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-35", "--role", "adversary", "--session", "L5")
    rows.append(("P07 패스트트랙 예외는 테스트 작성↔구현 쌍에만: T3 여도 테스트 작성 세션이 검토 · 독립 검토 → 종료 1",
                 r.returncode == 1 and r2.returncode == 1, f"codes={r.returncode},{r2.returncode}"))
    return rows


# ---------------------------------------------------------------- T. r3 (외부 검토 r1 지적, 사용자 결정 2026-12-20)
def cases_r3(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = make_repo(base, "r3ta")
    mark(repo, "session", "--wo", "WO-1", "--role", "test_author", "--value", "T")
    mark(repo, "session", "--wo", "WO-1", "--role", "implementer", "--value", "I")
    r = mark(repo, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", "T")
    r2 = mark(repo, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-1", "--role", "adversary",
              "--session", "T-cont", "--parent", "T")
    rows.append(("T01 테스트 작성 세션(또는 그 계보)이 검토 · 독립 검토 → 종료 1 (HD-127 세션 기준 유지)",
                 r.returncode == 1 and r2.returncode == 1 and events(repo, "review_run") == [],
                 f"codes={r.returncode},{r2.returncode}"))
    append_event(repo, {"kind": "review_run", "reviewer": "hand", "round": 9, "contract_defects": 0, "new_defects": None,
                        "wo": "WO-1", "reviewer_session": "T", "reviewer_role": "reviewer"})
    code, out, _ = ga(repo)
    rows.append(("T02 GA: 손으로 쓴 원장의 테스트 작성 = 검토 세션도 [세션] 위반",
                 code == 1 and any("[세션]" in v and "test_author" in v and "reviewer" in v for v in out.get("violations") or []),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo2 = make_repo(base, "r3pre")
    full = "0f3a9c2e-7b41-4d2a-9e55-1c2d3e4f5a6b"
    mark(repo2, "session", "--wo", "WO-1", "--role", "implementer", "--value", full)
    r = mark(repo2, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", "0f3a9c2e")
    r2 = mark(repo2, "session", "--wo", "WO-1", "--role", "test_author", "--value", "0F3A9C2E-7B41")
    r3 = mark(repo2, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", "0f3a")
    rows.append(("T03 세션 ID 짧은 표기(앞 8자리 이상 · 대소문자 무관)와 전체 표기가 섞여도 같은 세션 → 종료 1 · 8자리 미만 접두는 같은 세션 아님",
                 r.returncode == 1 and r2.returncode == 1 and r3.returncode == 0,
                 f"codes={r.returncode},{r2.returncode},{r3.returncode}"))
    append_event(repo2, {"kind": "review_run", "reviewer": "hand", "round": 9, "contract_defects": 0, "new_defects": None,
                         "wo": "WO-1", "reviewer_session": "0F3A9C2E", "reviewer_role": "reviewer"})
    code, out, _ = ga(repo2)
    rows.append(("T04 GA: 원장의 짧은 표기 · 전체 표기 혼용도 [세션] 위반",
                 code == 1 and any("[세션]" in v for v in out.get("violations") or []),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo3 = make_repo(base, "r3kpi")
    for i, chk in enumerate(("distinct", "unverified", "unverified", "not_configured")):
        append_event(repo3, {"kind": "review_run", "reviewer": "hand", "round": i + 1, "contract_defects": 0,
                             "new_defects": None, "wo": "WO-1", "session_check": chk})
    k = subprocess.run([PY, "-B", "harness/kpi.py"], cwd=repo3, capture_output=True, text=True, encoding="utf-8")
    text = (repo3 / "reports" / "kpi.md").read_text(encoding="utf-8") if (repo3 / "reports" / "kpi.md").exists() else ""
    title = "## 검토 탐색량 (기록분)"
    sec = text.split(title, 1)[1].split("\n## ", 1)[0] if title in text else ""
    cells = {}
    for l in sec.splitlines():
        if l.startswith("|"):
            c = [x.strip() for x in l.strip().strip("|").split("|")]
            if len(c) >= 2:
                cells[c[0]] = c[1]
    rows.append(("T05 kpi: 같은 표에 '세션 미확인' 행 — session_check=unverified 검토 수(2)",
                 k.returncode == 0 and cells.get("세션 미확인") == "2", f"code={k.returncode} cells={cells} err={k.stderr[-300:]}"))

    # 외부 검토 r2 지적 3: 앞부분이 길게 같은 비 UUID 세션 ID (예: session_01AgSUd...) 를 같은 세션으로 보지 않는다
    repo4 = make_repo(base, "r5pre")
    a, b = "session_01AgSUd24rTMGg9aLoraZDfF", "session_01AgSUd2RGXoncZEP3hJv6Cq"
    mark(repo4, "session", "--wo", "WO-1", "--role", "implementer", "--value", a)
    r = mark(repo4, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-1", "--session", b)
    r2 = mark(repo4, "review", "x", "--round", "2", "--defects", "0", "--wo", "WO-1", "--session", "session_01AgSUd2")
    r3 = mark(repo4, "review", "x", "--round", "3", "--defects", "0", "--wo", "WO-1", "--session", "SESSION_01AgSUd24rTMGg9aLoraZDfF")
    rows.append(("T06 비 UUID 세션 ID: 앞부분만 같은 다른 세션 · 짧은 머리 표기는 같은 세션 아님(종료 0) · 전체 같음(대소문자 무관)은 막음(종료 1)",
                 r.returncode == 0 and r2.returncode == 0 and r3.returncode == 1,
                 f"codes={r.returncode},{r2.returncode},{r3.returncode}"))
    return rows


def cases_r5_fast(base: Path) -> list[tuple[str, bool, str]]:
    """외부 검토 r2 지적 4: 패스트트랙 예외의 쌍 한정을 GA · session 경로에서 지킨다."""
    rows: list[tuple[str, bool, str]] = []
    repo = make_repo(base, "r5fast", roles=FAST_ROLES)
    mark(repo, "classify", "근거", "--wo", "WO-36", "--tier", "T3", "--risk", "low", "--basis", "prospective", "--by", "lead")
    append_event(repo, {"kind": "role_session", "wo": "WO-36", "role": "implementer", "session": "I6"})
    append_event(repo, {"kind": "review_run", "reviewer": "hand", "round": 1, "contract_defects": 0, "new_defects": None,
                        "wo": "WO-36", "reviewer_session": "I6", "reviewer_role": "reviewer"})
    code, out, _ = ga(repo)
    rows.append(("P08 패스트트랙(T3) WO 라도 원장의 구현 = 검토 세션은 GA [세션] 위반 (경고로 내리지 않음)",
                 code == 1 and any("[세션]" in v and "WO-36" in v for v in out.get("violations") or []),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))
    mark(repo, "classify", "근거", "--wo", "WO-37", "--tier", "T3", "--risk", "low", "--basis", "prospective", "--by", "lead")
    mark(repo, "review", "x", "--round", "1", "--defects", "0", "--wo", "WO-37", "--session", "R7")
    r = mark(repo, "session", "--wo", "WO-37", "--role", "implementer", "--value", "R7")
    rows.append(("P09 패스트트랙(T3) WO 라도 검토 세션과 같은 세션을 구현으로 기록 → 종료 1", r.returncode == 1,
                 f"code={r.returncode} out={(r.stdout + r.stderr)[-200:]}"))
    return rows


# ---------------------------------------------------------------- D. 탐색량
FAKE_CLAUDE = r'''
import json, os, sys
sys.stdin.read()
reads = json.loads(os.environ.get("FAKE_READS", "[]"))
greps = int(os.environ.get("FAKE_GREPS", "0"))
if os.environ.get("FAKE_LEGACY"):
    print(json.dumps({"type": "result", "is_error": False, "session_id": "sess-legacy", "result": "검토\n판정: PASS"}))
    sys.exit(0)
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-depth"}))
for i, p in enumerate(reads):
    print(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": f"r{i}", "name": "Read", "input": {"file_path": p}}]}}))
for i in range(greps):
    print(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": f"g{i}", "name": "Grep", "input": {"pattern": "x"}},
        {"type": "text", "text": "..."}]}}))
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "끝"}]}}))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "sess-depth",
                  "result": "검토\n판정: PASS"}))
'''
FAKE_CODEX = r'''
import sys
args = sys.argv[1:]
text = "검토\n판정: PASS\n"
sys.stdin.read()
if "-o" in args:
    open(args[args.index("-o") + 1], "w", encoding="utf-8").write(text)
'''


def make_git_ws(base: Path) -> tuple[Path, str]:
    ws = base / "gws"
    ws.mkdir()
    (ws / "core.py").write_text("def old_fn():\n    return 1\n", encoding="utf-8")
    (ws / "caller.py").write_text("from core import old_fn\n\ndef run_all():\n    return old_fn()\n", encoding="utf-8")
    (ws / "unrelated.py").write_text("def f():\n    return 0\n", encoding="utf-8")
    (ws / "notes.md").write_text("노트\n", encoding="utf-8")
    git_init(ws)
    base_rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws, capture_output=True, text=True,
                              check=True).stdout.strip()
    (ws / "core.py").write_text("def old_fn():\n    return 2\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-qam", "change"], cwd=ws, capture_output=True, check=True)
    return ws, base_rev


def rr(base: Path, name: str, agent: str, cwd: Path, extra: list[str], env: dict | None = None
       ) -> tuple[int, str, dict, Path]:
    out = base / "outs" / f"{name}.md"
    fake = base / ("fake_claude.py" if agent == "claude" else "fake_codex.py")
    cmd = [PY, "-B", str(TOOL), "--agent", agent, "--prompt-file", str(base / "prompt.md"), "--out", str(out),
           "--cwd", str(cwd), "--model", "fake-model", "--cap-seconds", "60", "--bin", str(fake), *extra]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=120,
                       env={**os.environ, **(env or {})})
    st = Path(str(out) + ".status.json")
    return p.returncode, p.stdout + p.stderr, (json.loads(st.read_text(encoding="utf-8")) if st.exists() else {}), out


def plan(base: Path, *extra: str) -> list[str]:
    p = subprocess.run([PY, "-B", str(TOOL), "--agent", "claude", "--prompt-file", str(base / "prompt.md"), "--out",
                        str(base / "outs" / "plan.md"), "--cwd", str(base / "plainws"), "--model", "m", "--bin",
                        "claudebin", "--print-plan", *extra], capture_output=True, text=True, encoding="utf-8")
    try:
        return json.loads(p.stdout).get("cmd", [])
    except json.JSONDecodeError:
        return [f"(plan 실패 {p.returncode}: {(p.stdout + p.stderr)[-200:]})"]


def arg_after(cmd: list[str], flag: str) -> str:
    return cmd[cmd.index(flag) + 1] if flag in cmd and cmd.index(flag) + 1 < len(cmd) else ""


def cases_depth_and_readonly(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    base = base / "rr"
    (base / "outs").mkdir(parents=True)
    (base / "plainws").mkdir()
    (base / "plainws" / "evidence.md").write_text("근거\n", encoding="utf-8")
    (base / "prompt.md").write_text("검토하라. 마지막 줄 '판정: PASS|REVISE'.\n", encoding="utf-8")
    (base / "fake_claude.py").write_text(FAKE_CLAUDE, encoding="utf-8")
    (base / "fake_codex.py").write_text(FAKE_CODEX, encoding="utf-8")

    cmd = plan(base, "--deny-read", "secret/*.md")
    tools, allowed, denied = arg_after(cmd, "--tools"), arg_after(cmd, "--allowedTools"), arg_after(cmd, "--disallowedTools")
    rows.append(("R01 claude 검토자 계획: --tools · --allowedTools 에 Bash 없음 · --disallowedTools 에 Bash · Edit · Write · Read(제외 패턴)",
                 "Bash" not in tools and "Bash" not in allowed and tools != "" and allowed != ""
                 and all(k in denied.split(",") for k in ("Bash", "Edit", "Write", "NotebookEdit", "Read(secret/*.md)")),
                 f"tools={tools!r} allowed={allowed!r} denied={denied!r}"))
    rows.append(("D01 claude 계획: --output-format stream-json · --verbose",
                 arg_after(cmd, "--output-format") == "stream-json" and "--verbose" in cmd, f"cmd={cmd}"))

    ws, base_rev = make_git_ws(base)
    reads = [str(ws / "core.py"), str(ws / "caller.py"), "notes.md", "notes.md"]
    code, log, st, out = rr(base, "d2", "claude", ws, ["--diff-base", base_rev],
                            {"FAKE_READS": json.dumps(reads), "FAKE_GREPS": "3"})
    d = st.get("depth") or {}
    rows.append(("D02 stream-json: 판정 · session_id 추출 + depth {read_calls 7, opened 3 (중복 제거, 상대 경로), outside 2, index_used true, seconds}",
                 code == 0 and st.get("verdict") == "PASS" and st.get("session_id") == "sess-depth"
                 and d.get("read_calls") == 7 and sorted(d.get("opened_files") or []) == ["caller.py", "core.py", "notes.md"]
                 and d.get("outside_files") == 2 and d.get("index_used") is True and isinstance(d.get("seconds"), (int, float)),
                 f"code={code} depth={d} st_keys={sorted(st)} log={log[-200:]}"))

    code, log, st, out = rr(base, "d3", "claude", ws, ["--diff-base", base_rev],
                            {"FAKE_READS": json.dumps([str(ws / "unrelated.py")])})
    d = st.get("depth") or {}
    rows.append(("D03 참고 색인 파일을 하나도 안 열면 index_used false · read_calls 1",
                 code == 0 and d.get("index_used") is False and d.get("read_calls") == 1 and d.get("outside_files") == 1,
                 f"code={code} depth={d} log={log[-200:]}"))

    code, log, st, out = rr(base, "d4", "claude", ws, [], {"FAKE_READS": json.dumps(["notes.md"])})
    d = st.get("depth") or {}
    rows.append(("D04 --diff-base 없으면 outside_files · index_used = null, read_calls 는 센다",
                 code == 0 and "outside_files" in d and d["outside_files"] is None and "index_used" in d
                 and d["index_used"] is None and d.get("read_calls") == 1, f"code={code} depth={d}"))

    code, log, st, out = rr(base, "d5", "claude", ws, [], {"FAKE_LEGACY": "1"})
    d = st.get("depth") or {}
    rows.append(("D05 한 덩어리 JSON 결과도 받는다(판정 PASS) · 계측값 read_calls = null",
                 code == 0 and st.get("verdict") == "PASS" and st.get("session_id") == "sess-legacy"
                 and "read_calls" in d and d["read_calls"] is None, f"code={code} depth={d} log={log[-200:]}"))

    code, log, st, out = rr(base, "d6", "codex", base / "plainws", [])
    d = st.get("depth") or {}
    rows.append(("D06 codex: depth.seconds 만, read_calls · outside_files · index_used = null",
                 code == 0 and isinstance(d.get("seconds"), (int, float)) and d.get("read_calls") is None
                 and d.get("outside_files") is None and d.get("index_used") is None and "read_calls" in d,
                 f"code={code} depth={d} log={log[-200:]}"))

    # L02: 작업 폴더 안 보관 (H212 낮음 2)
    arch = base / "plainws" / "reports" / "review" / "prompts"
    code, log, st, out = rr(base, "l2", "codex", base / "plainws", ["--archive-prompt", str(arch)])
    saved = arch / (out.name + ".prompt.md")
    sent = Path(str(out) + ".prompt.md")
    pa = st.get("prompt_archive") or {}
    rows.append(("L02 보관 폴더가 작업 폴더 안이어도 저장 (검토 뒤 대조가 끝난 다음) · 종료 0 · 작업 폴더 변경으로 잡히지 않음",
                 code == 0 and saved.is_file() and sent.is_file() and saved.read_bytes() == sent.read_bytes()
                 and pa.get("saved") is True and not st.get("changed"),
                 f"code={code} pa={pa} changed={st.get('changed')} log={log[-200:]}"))
    return rows


def cases_mark_depth(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = make_repo(base, "depth")
    st = base / "depth-status.json"
    st.write_text(json.dumps({"session_id": "sess-R", "seconds": 40.5,
                              "depth": {"read_calls": 12, "opened_files": ["a.py", "b.py"], "outside_files": 2,
                                        "index_used": True, "seconds": 40.5}}), encoding="utf-8")
    r = mark(repo, "review", "local", "--round", "1", "--defects", "0", "--wo", "WO-1", "--from-status", str(st))
    rv = events(repo, "review_run")
    e = rv[-1] if rv else {}
    rows.append(("D07 --from-status: outside_files · read_calls · review_seconds · index_used · reviewer_session 을 원장에 옮긴다 · 얕음 아님",
                 r.returncode == 0 and e.get("outside_files") == 2 and e.get("read_calls") == 12
                 and e.get("review_seconds") == 40.5 and e.get("index_used") is True and e.get("reviewer_session") == "sess-R"
                 and not e.get("shallow") and "얕은" not in r.stdout + r.stderr,
                 f"code={r.returncode} ev={e} out={(r.stdout + r.stderr)[-200:]}"))

    r = mark(repo, "review", "remote-rev", "--round", "2", "--defects", "0", "--wo", "WO-1", "--outside-files", "0",
             "--read-calls", "2", "--seconds", "30", "--index-used", "no")
    e = (events(repo, "review_run") or [{}])[-1]
    rows.append(("D08 손 기록 탐색량 기준 미달(바깥 0 · 읽기 2) → 종료 0 · stderr '경고: 얕은 검토' · shallow true",
                 r.returncode == 0 and e.get("shallow") is True and e.get("outside_files") == 0 and e.get("read_calls") == 2
                 and e.get("index_used") is False and "얕은 검토" in r.stdout + r.stderr,
                 f"code={r.returncode} ev={e} out={(r.stdout + r.stderr)[-200:]}"))

    r = mark(repo, "review", "remote-rev", "--round", "3", "--defects", "0", "--wo", "WO-1", "--read-calls", "-1")
    r2 = mark(repo, "review", "remote-rev", "--round", "3", "--defects", "0", "--wo", "WO-1", "--index-used", "maybe")
    rows.append(("D09 탐색량 인자 형식 오류(음수 · yes/no 밖) → 종료 2", r.returncode == 2 and r2.returncode == 2,
                 f"codes={r.returncode},{r2.returncode}"))

    k = subprocess.run([PY, "-B", "harness/kpi.py"], cwd=repo, capture_output=True, text=True, encoding="utf-8")
    text = (repo / "reports" / "kpi.md").read_text(encoding="utf-8") if (repo / "reports" / "kpi.md").exists() else ""
    title = "## 검토 탐색량 (기록분)"
    sec = text.split(title, 1)[1].split("\n## ", 1)[0] if title in text else ""
    cells = {}
    for l in sec.splitlines():
        if l.startswith("|"):
            c = [x.strip() for x in l.strip().strip("|").split("|")]
            if len(c) >= 2:
                cells[c[0]] = c[1]
    rows.append(("D10 kpi: '검토 탐색량 (기록분)' 표 — 탐색량 기록 2 · 얕음 표시 1",
                 k.returncode == 0 and cells.get("탐색량 기록") == "2" and cells.get("얕음 표시") == "1",
                 f"code={k.returncode} cells={cells} err={k.stderr[-200:]}"))
    return rows


# ---------------------------------------------------------------- C. 헌법 · L01 활성화 경고
def cases_constitution(base: Path) -> list[tuple[str, bool, str]]:
    repo = make_repo(base, "const")
    outf = base / "constitution.md"
    p = subprocess.run([PY, "-B", "harness/constitution.py", "--write", "--out", str(outf)], cwd=repo,
                       capture_output=True, text=True, encoding="utf-8")
    text = outf.read_text(encoding="utf-8") if outf.is_file() else ""
    sess = [l for l in text.splitlines() if "다른 세션" in l]
    ok = (p.returncode == 0 and len(sess) == 5 and all("막" in l for l in sess)
          and any("test_author" in l and "implementer" in l for l in sess))
    rows = [("C01 헌법: session_pairs 5 쌍을 '다른 세션 (같으면 막음)' 줄로 적는다", ok,
             f"code={p.returncode} sess={sess} err={p.stderr[-200:]}")]

    default_roles = (ROOT / "templates" / "config" / "roles.toml").read_text(encoding="utf-8")
    repo_v3 = make_repo(base, "const-v3", roles=default_roles)
    outf_v3 = base / "constitution-v3.md"
    p3 = subprocess.run([PY, "-B", "harness/constitution.py", "--write", "--out", str(outf_v3)], cwd=repo_v3,
                        capture_output=True, text=True, encoding="utf-8")
    text3 = outf_v3.read_text(encoding="utf-8") if outf_v3.is_file() else ""
    sess3 = [l for l in text3.splitlines() if "다른 세션" in l]
    ok3 = (p3.returncode == 0 and len(sess3) == 4 and all("막" in l for l in sess3)
           and "test_author ≠ implementer" not in text3)
    rows.append(("C02 헌법(기본 v3): session_pairs 4 쌍만 '다른 세션 (같으면 막음)' 줄로 적고 test_author ≠ implementer 없음",
                 ok3, f"code={p3.returncode} sess={sess3} err={p3.stderr[-200:]}"))
    return rows


def cases_v3_defaults(base: Path) -> list[tuple[str, bool, str]]:
    """실제 기본 templates/config/roles.toml (v3) 로 같은 세션 구현 허용 · 같은 세션 검토 차단을 실행 확인."""
    rows: list[tuple[str, bool, str]] = []
    default_roles = (ROOT / "templates" / "config" / "roles.toml").read_text(encoding="utf-8")
    repo = make_repo(base, "v3-default", roles=default_roles)
    shutil.copytree(ROOT / "templates" / "config" / "rules", repo / "templates" / "config" / "rules")
    subprocess.run(["git", "add", "templates"], cwd=repo, capture_output=True, check=True)
    subprocess.run(["git", "commit", "-qm", "add rules"], cwd=repo, capture_output=True, check=True)

    r_ta = mark(repo, "session", "--wo", "WO-V3", "--role", "test_author", "--value", "sess-L")
    r_im = mark(repo, "session", "--wo", "WO-V3", "--role", "implementer", "--value", "sess-L")
    code_ok, out_ok, _ = ga(repo)
    rows.append(("F05 기본 v3: 같은 세션(sess-L) test_author + implementer → mark.py session 통과(0) · GA 통과(0)",
                 r_ta.returncode == 0 and r_im.returncode == 0 and code_ok == 0 and out_ok.get("violations") == [],
                 f"ta={r_ta.returncode} im={r_im.returncode} ga={code_ok} out={json.dumps(out_ok, ensure_ascii=False)[:300]}"))

    # 같은 세션 및 --parent 자손 세션의 검토(reviewer / adversary)는 여전히 막힌다
    mark_fails = {
        "rev-direct": mark(repo, "review", "r1", "--round", "1", "--defects", "0", "--wo", "WO-V3",
                           "--role", "reviewer", "--session", "sess-L"),
        "adv-direct": mark(repo, "review", "r2", "--round", "1", "--defects", "0", "--wo", "WO-V3",
                           "--role", "adversary", "--session", "sess-L"),
        "rev-child": mark(repo, "review", "r3", "--round", "1", "--defects", "0", "--wo", "WO-V3",
                          "--role", "reviewer", "--session", "sess-L-child", "--parent", "sess-L"),
        "adv-child": mark(repo, "review", "r4", "--round", "1", "--defects", "0", "--wo", "WO-V3",
                          "--role", "adversary", "--session", "sess-L-adv", "--parent", "sess-L"),
    }
    rows.append(("F06 기본 v3: 같은 세션 · --parent 자손 세션의 reviewer/adversary → mark.py review 모두 차단(1) · 기록 없음",
                 all(p.returncode == 1 for p in mark_fails.values()) and events(repo, "review_run") == [],
                 f"codes={{k: v.returncode for k, v in mark_fails.items()}} -> "
                 f"{ {k: v.returncode for k, v in mark_fails.items()} }"))

    # 별도 WO 에서 시험만/구현만 기록해도 원장 손 기록 검토 겹침(직접 · --parent 자손)을 GA 가 [세션] 위반으로 막는다
    ga_cases = [
        ("ta-rev", "WO-10", "test_author", "reviewer", "sess-T", "sess-T", None),
        ("ta-adv-child", "WO-11", "test_author", "adversary", "sess-TA", "sess-TA-sub", "sess-TA"),
        ("im-rev", "WO-12", "implementer", "reviewer", "sess-I", "sess-I", None),
        ("im-adv-child", "WO-13", "implementer", "adversary", "sess-IA", "sess-IA-sub", "sess-IA"),
    ]
    ga_results: dict[str, int] = {}
    for label, wo, writer_role, rev_role, wsess, rsess, rparent in ga_cases:
        sub = make_repo(base, f"v3-ga-{label}", roles=default_roles)
        shutil.copytree(ROOT / "templates" / "config" / "rules", sub / "templates" / "config" / "rules")
        subprocess.run(["git", "add", "templates"], cwd=sub, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-qm", "add rules"], cwd=sub, capture_output=True, check=True)
        mr = mark(sub, "session", "--wo", wo, "--role", writer_role, "--value", wsess)
        assert mr.returncode == 0, f"mark failed for {label}: {mr.stderr}"
        ev = {"kind": "review_run", "reviewer": "hand", "round": 1, "contract_defects": 0, "new_defects": None,
              "wo": wo, "reviewer_session": rsess, "reviewer_role": rev_role}
        if rparent is not None:
            ev["reviewer_parent"] = rparent
        append_event(sub, ev)
        c, out, _ = ga(sub)
        ga_results[label] = c if any("[세션]" in v and wo in v for v in out.get("violations") or []) else -1
    rows.append(("F07 기본 v3: 원장 손 기록(test_author/implementer ↔ reviewer/adversary, 직접·--parent 자손) → GA 모두 [세션] 위반(1)",
                 all(v == 1 for v in ga_results.values()), f"results={ga_results}"))
    return rows


def cases_activation(base: Path) -> list[tuple[str, bool, str]]:
    from check_execution_contract_cases import fixture, git  # noqa: E402
    root = base / "act"
    root.mkdir()
    fixture(root)
    p = root / "templates" / "roles" / "codex-lead" / "preset.toml"
    p.write_text(p.read_text(encoding="utf-8").replace('adversary = "claude"', 'adversary = "agy"', 1), encoding="utf-8")
    git(root, "add", ".")
    git(root, "-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-qm", "same family adv")
    ref = git(root, "rev-parse", "HEAD") + ":reports/role-approvals.json#A1"
    r = subprocess.run([PY, "-B", "harness/roles.py", "--preset", "codex-lead", "--activate", "--approval-ref", ref],
                       cwd=root, capture_output=True, text=True, encoding="utf-8")
    sep = [e for e in events(root, "separation_warning") if e.get("pair") == ["implementer", "adversary"]]
    return [("L01 역할 활성화: advisory 쌍 같은 계열 → 활성화 진행(종료 0) · stderr WARN · 원장 separation_warning (slice preset:codex-lead)",
             r.returncode == 0 and "WARN" in r.stderr and len(sep) == 1 and sep[0].get("slice") == "preset:codex-lead"
             and sep[0].get("family") == "google" and sep[0].get("agents") == ["agy", "agy"],
             f"code={r.returncode} err={r.stderr[-300:]} sep={sep}")]


# ---------------------------------------------------------------- F. 기본 설정 · 문서
def cases_defaults() -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    want_adv = {frozenset(p) for p in (("implementer", "reviewer"), ("implementer", "adversary"),
                                       ("test_author", "mutation_auditor"), ("test_author", "adversary"))}
    want_sess = {frozenset(p) for p in (("implementer", "reviewer"), ("implementer", "adversary"),
                                        ("test_author", "reviewer"), ("test_author", "adversary"))}
    for rel in ("config/roles.toml", "templates/config/roles.toml"):
        f = ROOT / rel
        if not f.is_file():
            rows.append((f"F01 {rel}: 있다", rel == "config/roles.toml", "없음"))
            continue
        sep = tomllib.loads(f.read_text(encoding="utf-8")).get("separation", {})
        adv = {frozenset(p) for p in sep.get("advisory_pairs", [])}
        sess = {frozenset(p) for p in sep.get("session_pairs", [])}
        rows.append((f"F01 {rel}: pairs = [] · advisory_pairs = 계열 4 쌍(문서 쌍 제외, WO-H247) · session_pairs = 세션 4 쌍(WO-H312, test_author↔implementer 제거)",
                     sep.get("pairs") == [] and adv == want_adv and sess == want_sess,
                     f"pairs={sep.get('pairs')} adv={sorted(map(sorted, adv))} sess={sorted(map(sorted, sess))}"))
    tpl = tomllib.loads((ROOT / "templates" / "config" / "roles.toml").read_text(encoding="utf-8")).get("separation", {})
    own = ROOT / "config" / "roles.toml"
    own_sep = tomllib.loads(own.read_text(encoding="utf-8")).get("separation", {}) if own.is_file() else {}
    rows.append(("F04 패스트트랙 예외는 하네스 개발 저장소에서만 (r4): config · 템플릿 모두 fasttrack_advisory = \"harness_dev\" (반출돼도 소비 저장소에선 꺼짐)",
                 tpl.get("fasttrack_advisory") == "harness_dev"
                 and (not own.is_file() or own_sep.get("fasttrack_advisory") == "harness_dev"),
                 f"tpl={tpl.get('fasttrack_advisory')} own={own_sep.get('fasttrack_advisory')}"))
    return rows


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="h213-case-"))
    rows: list[tuple[str, bool, str]] = []
    try:
        for fn in (cases_family, cases_session, cases_lineage, cases_fasttrack, cases_r3, cases_r5_fast, cases_depth_and_readonly, cases_mark_depth, cases_constitution,
                   cases_activation, cases_v3_defaults):
            try:
                rows.extend(fn(base))
            except Exception as e:  # 한 묶음의 예외가 나머지 사례를 가리지 않게
                rows.append((f"{fn.__name__} 실행 오류", False, f"{e.__class__.__name__}: {e}"))
        rows.extend(cases_defaults())
    finally:
        shutil.rmtree(base, ignore_errors=True)
    bad = 0
    for name, ok, detail in rows:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n      {detail}"))
        bad += 0 if ok else 1
    print(f"\n{len(rows) - bad}/{len(rows)} 통과")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    sys.exit(main())
