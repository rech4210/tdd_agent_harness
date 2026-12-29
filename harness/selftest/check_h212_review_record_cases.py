"""하네스 자기 검사: WO-H212 — 하류 프로젝트 실측을 반영한 검토 기록 규칙 (계열 분리 경고화 · 검토 깊이 칸 · 대체 검토 지시문 보관).

A. 계열 분리 경고화: roles.toml [separation] advisory_pairs 의 두 역할이 같은 계열이면 GA 는 막지 않고
   warnings 와 원장 기록(separation_warning, 같은 내용은 한 번)만 남긴다. pairs 는 지금처럼 막는다.
B. preset_check: advisory 쌍은 WARN 줄만, 종료 코드와 대체 · 재배정 판단에 쓰지 않는다.
C. constitution: advisory 쌍을 '권장(같으면 경고)'으로 적는다.
D. mark.py review --tests / --route → review_run 원장 칸 tests_run · review_route (선택). kpi 보고서 '검토 깊이' 집계.
E. review_run.py --archive-prompt <폴더>: 보낸 지시 전문을 그 폴더에 남긴다. 실패는 경고만, 진행 · 종료 코드 불변.
F. 기본 설정 · 템플릿 · 리드 문서.

사용: python harness/selftest/check_h212_review_record_cases.py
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

[separation]
pairs = [["test_author", "implementer"]]
advisory_pairs = [["implementer", "reviewer"], ["implementer", "adversary"]]
"""
ASSIGN_SAME_ADVISORY = """
[slice.S1]
status = "open"
test_author = "codex"
implementer = "agy"
reviewer = "agy2"
adversary = "claude"
"""
ASSIGN_SAME_HARD = """
[slice.S1]
status = "open"
test_author = "agy"
implementer = "agy2"
reviewer = "claude"
"""


def git_init(repo: Path) -> None:
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "config", "user.email", "t@example.invalid"],
                ["git", "config", "user.name", "t"], ["git", "add", "-A"], ["git", "commit", "-qm", "base"]):
        subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=True)


def make_ga_repo(base: Path, name: str, roles: str = ROLES, assign: str = ASSIGN_SAME_ADVISORY) -> Path:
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


def events(repo: Path) -> list[dict]:
    f = repo / "reports" / "events.jsonl"
    if not f.is_file():
        return []
    return [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]


def cases_ga(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []

    repo = make_ga_repo(base, "ga-adv")
    code, out, err = ga(repo)
    warns = out.get("warnings") or []
    rows.append(("A01 advisory 쌍 같은 계열 → 종료 0 · violations 비어 있음",
                 code == 0 and out.get("violations") == [] and out.get("passed") is True,
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))
    hit = [w for w in warns if "implementer" in w and "reviewer" in w and "google" in w]
    rows.append(("A02 warnings 에 implementer · reviewer · 계열 이름이 든 경고 1 건 (adversary 는 다른 계열이라 경고 없음)",
                 len(warns) == 1 and len(hit) == 1, f"warnings={warns}"))
    sep = [e for e in events(repo) if e.get("kind") == "separation_warning"]
    ok = (len(sep) == 1 and sep[0].get("slice") == "S1" and sep[0].get("pair") == ["implementer", "reviewer"]
          and sep[0].get("agents") == ["agy", "agy2"] and sep[0].get("family") == "google")
    rows.append(("A03 원장에 separation_warning (slice · pair · agents · family) 1 건", ok, f"events={sep}"))
    ga(repo)
    sep2 = [e for e in events(repo) if e.get("kind") == "separation_warning"]
    rows.append(("A04 같은 경고를 다시 검사해도 원장 기록은 1 건 (중복 없음)", len(sep2) == 1, f"n={len(sep2)}"))
    # 배정이 바뀌면 새 경고는 새로 기록된다
    (repo / "config" / "assignments.toml").write_text(
        ASSIGN_SAME_ADVISORY.replace('adversary = "claude"', 'adversary = "agy"'), encoding="utf-8", newline="\n")
    code3, out3, _ = ga(repo)
    sep3 = [e for e in events(repo) if e.get("kind") == "separation_warning"]
    rows.append(("A05 다른 쌍의 새 경고는 새로 기록 (2 건) · 여전히 종료 0",
                 code3 == 0 and len(sep3) == 2 and len(out3.get("warnings") or []) == 2,
                 f"code={code3} n={len(sep3)} warnings={out3.get('warnings')}"))

    repo = make_ga_repo(base, "ga-hard", assign=ASSIGN_SAME_HARD)
    code, out, _ = ga(repo)
    v = out.get("violations") or []
    rows.append(("A06 pairs(막는 쌍) 같은 계열은 지금처럼 위반 · 종료 1",
                 code == 1 and any("[분리]" in x and "test_author" in x for x in v), f"code={code} v={v}"))

    bad = ROLES.replace('advisory_pairs = [["implementer", "reviewer"], ["implementer", "adversary"]]',
                        'advisory_pairs = [["implementer"]]')
    repo = make_ga_repo(base, "ga-badadv", roles=bad)
    code, out, _ = ga(repo)
    rows.append(("A07 advisory_pairs 항목 형식 오류 → [설정] 위반 · 종료 1",
                 code == 1 and any("[설정]" in x and "advisory_pairs" in x for x in (out.get("violations") or [])),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    dup = ROLES.replace('pairs = [["test_author", "implementer"]]',
                        'pairs = [["test_author", "implementer"], ["reviewer", "implementer"]]')
    repo = make_ga_repo(base, "ga-dup", roles=dup)
    code, out, _ = ga(repo)
    rows.append(("A08 같은 쌍(순서 무관)이 pairs 와 advisory_pairs 에 모두 → [설정] 위반 · 종료 1",
                 code == 1 and any("[설정]" in x for x in (out.get("violations") or [])),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo = make_ga_repo(base, "ga-noledger")
    shutil.rmtree(repo / "reports")
    (repo / "reports").write_text("파일이라 원장을 쓸 수 없다\n", encoding="utf-8")
    code, out, err = ga(repo)
    rows.append(("A09 원장 기록 실패는 경고만 (종료 0 · warnings 유지 · stderr 에 경고)",
                 code == 0 and len(out.get("warnings") or []) == 1 and "경고" in err,
                 f"code={code} err={err[-200:]}"))

    badhard = ROLES.replace('pairs = [["test_author", "implementer"]]',
                            'pairs = [["test_author", "implementer"], ["implementer"]]')
    repo = make_ga_repo(base, "ga-badhard", roles=badhard)
    code, out, _ = ga(repo)
    rows.append(("A11 pairs 항목 형식 오류는 조용히 버리지 않고 [설정] 위반 · 종료 1",
                 code == 1 and any("[설정]" in x and "pairs" in x for x in (out.get("violations") or [])),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo = make_ga_repo(base, "ga-corrupt")
    (repo / "reports" / "events.jsonl").write_text('{"kind": "x"}\n{깨진 줄\n', encoding="utf-8")
    code, out, err = ga(repo)
    rows.append(("A12 원장이 깨져 읽을 수 없어도 경고만 (종료 0 · warnings 유지 · stderr 경고 · 원장 내용 불변)",
                 code == 0 and len(out.get("warnings") or []) == 1 and "경고" in err
                 and (repo / "reports" / "events.jsonl").read_text(encoding="utf-8") == '{"kind": "x"}\n{깨진 줄\n',
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:200]} err={err[-200:]}"))

    legacy = ROLES.replace('pairs = [["test_author", "implementer"]]',
                           'pairs = [["test_author", "implementer"], ["implementer", "reviewer"]]').replace(
        'advisory_pairs = [["implementer", "reviewer"], ["implementer", "adversary"]]\n', "")
    repo = make_ga_repo(base, "ga-legacy", roles=legacy)
    code, out, _ = ga(repo)
    rows.append(("A10 advisory_pairs 가 없는 옛 설정은 지금처럼 (implementer ≠ reviewer 를 막는다)",
                 code == 1 and any("[분리]" in x and "reviewer" in x for x in (out.get("violations") or [])),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))
    return rows


def make_preset_repo(base: Path, name: str) -> Path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from harness_fixture import copy_default_config  # noqa: E402
    repo = base / name
    repo.mkdir(parents=True)
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM", "selftest"))
    copy_default_config(repo / "config")
    shutil.copytree(ROOT / "templates" / "roles", repo / "templates" / "roles")
    return repo


def preset(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([PY, "-B", "harness/preset_check.py", *args], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8")


def cases_preset(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = make_preset_repo(base, "preset")
    pdir = repo / "templates" / "roles"
    shutil.copytree(pdir / "claude-lead", pdir / "same-impl-adv")
    p = pdir / "same-impl-adv" / "preset.toml"
    p.write_text(p.read_text(encoding="utf-8").replace('adversary = "codex"', 'adversary = "agy"'), encoding="utf-8")
    r = preset(repo, "same-impl-adv", "--combo", "A")
    out = r.stdout + r.stderr
    rows.append(("B01 preset_check: implementer · adversary 같은 계열 → 종료 0 · WARN 줄 · FAIL 없음",
                 r.returncode == 0 and "WARN" in out and "adversary" in out and "FAIL separation" not in out,
                 f"code={r.returncode} out={out[-300:]}"))

    shutil.copytree(pdir / "claude-lead", pdir / "same-ta-ma")
    p = pdir / "same-ta-ma" / "preset.toml"
    p.write_text(p.read_text(encoding="utf-8").replace('mutation_auditor = "codex"', 'mutation_auditor = "claude"'),
                 encoding="utf-8")
    from harness_fixture import block_family_pairs  # noqa: E402
    block_family_pairs(repo / "config", [("test_author", "mutation_auditor")])  # WO-H213: 기본값은 막지 않는다
    r = preset(repo, "same-ta-ma", "--combo", "A")
    rows.append(("B02 preset_check: 막는 쌍(test_author · mutation_auditor) 같은 계열은 지금처럼 FAIL · 종료 1",
                 r.returncode == 1 and "FAIL separation" in r.stdout, f"code={r.returncode} out={r.stdout[-300:]}"))

    # codex 가 빠지면 adversary 대체 후보는 claude 뿐. 예전에는 implementer 재배정이 필요했지만
    # 이제 adversary 쌍은 경고라 단순 대체로 통과하고 WARN 을 남긴다 (흐름이 멈추지 않는다)
    shutil.copytree(pdir / "claude-lead", pdir / "adv-claude-impl-claude")
    p = pdir / "adv-claude-impl-claude" / "preset.toml"
    p.write_text(p.read_text(encoding="utf-8").replace('implementer = "agy"', 'implementer = "claude"', 1)
                 .replace('spec_author = "claude"', 'spec_author = "agy"').replace('test_author = "claude"', 'test_author = "agy"')
                 .replace('mutation_auditor = "codex"', 'mutation_auditor = "claude"'), encoding="utf-8")
    r = preset(repo, "adv-claude-impl-claude", "--unavailable", "codex")
    out = r.stdout + r.stderr
    rows.append(("B03 --unavailable 대체 뒤 advisory 쌍만 같은 계열 → PASS(종료 0) · WARN, STOP 아님",
                 r.returncode == 0 and "substituted" in out and "WARN" in out and "STOP" not in out
                 and "SUBSTITUTE adversary codex claude" in out and "SUBSTITUTE implementer" not in out,
                 f"code={r.returncode} out={out[-400:]}"))
    return rows


def cases_constitution(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = make_ga_repo(base, "const")
    outf = base / "constitution.md"
    p = subprocess.run([PY, "-B", "harness/constitution.py", "--write", "--out", str(outf)], cwd=repo,
                       capture_output=True, text=True, encoding="utf-8")
    text = outf.read_text(encoding="utf-8") if outf.is_file() else ""
    adv = [l for l in text.splitlines() if "implementer" in l and "reviewer" in l]
    hard = [l for l in text.splitlines() if "test_author" in l and "implementer" in l and "≠" in l]
    rows.append(("C01 헌법: advisory 쌍은 '권장'(같으면 경고) 줄, 막는 쌍은 '다른 모델 계열' 줄",
                 p.returncode == 0 and len(adv) == 1 and "권장" in adv[0] and "경고" in adv[0]
                 and len(hard) == 1 and "다른 모델 계열" in hard[0] and "권장" not in hard[0],
                 f"code={p.returncode} adv={adv} hard={hard} err={p.stderr[-200:]}"))
    return rows


def make_kpi_repo(base: Path, name: str) -> Path:
    proj = base / name
    shutil.copytree(ROOT / "harness", proj / "harness", ignore=shutil.ignore_patterns("__pycache__", "selftest"))
    (proj / "config").mkdir(parents=True)
    (proj / "config" / "gates.toml").write_text('[harness]\nadapter = "python"\n', encoding="utf-8", newline="\n")
    (proj / "reports").mkdir(parents=True)
    git_init(proj)
    return proj


def mark(proj: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([PY, "-B", "harness/mark.py", *args], cwd=proj, capture_output=True, text=True, encoding="utf-8")


def cases_mark(base: Path) -> list[tuple[str, bool, str]]:
    harness_dir = str(ROOT / "harness")
    if harness_dir not in sys.path:
        sys.path.insert(0, harness_dir)
    from events import LEGACY_REVIEW_ROUTE  # noqa: E402
    from kpi import review_depth_rows, table  # noqa: E402

    rows: list[tuple[str, bool, str]] = []
    proj = make_kpi_repo(base, "mark")
    r_help = mark(proj, "--help")
    r1 = mark(proj, "review", "claude-remote", "--round", "1", "--defects", "0", "--wo", "WO-1",
              "--tests", "ran", "--route", "remote")
    r1_alias = mark(proj, "review", "claude-remote", "--round", "2", "--defects", "0", "--wo", "WO-1",
                    "--tests", "ran", "--route", LEGACY_REVIEW_ROUTE)
    r2 = mark(proj, "review", "claude", "--round", "1", "--defects", "1", "--wo", "WO-2",
              "--tests", "refused", "--route", "local_cli")
    r3 = mark(proj, "review", "claude", "--round", "2", "--defects", "0", "--wo", "WO-2")
    evs = [e for e in events(proj) if e.get("kind") == "review_run"]
    ok = (r_help.returncode == 0 and "remote" in (r_help.stdout + r_help.stderr)
          and LEGACY_REVIEW_ROUTE.lower() not in (r_help.stdout + r_help.stderr).lower()
          and r1.returncode == 0 and r1_alias.returncode == 0 and r2.returncode == 0 and len(evs) == 4
          and evs[0].get("tests_run") == "ran" and evs[0].get("review_route") == "remote"
          and evs[1].get("tests_run") == "ran" and evs[1].get("review_route") == "remote"
          and evs[2].get("tests_run") == "refused" and evs[2].get("review_route") == "local_cli")
    rows.append(("D01 mark review --tests · --route (remote 및 구형 별칭 통일) → review_run 칸 tests_run · review_route",
                 ok, f"codes={r_help.returncode},{r1.returncode},{r1_alias.returncode},{r2.returncode} evs={evs}"))
    rows.append(("D02 두 칸을 비워도 기록은 통과 (칸 없음 또는 null)",
                 r3.returncode == 0 and len(evs) == 4 and evs[3].get("tests_run") is None
                 and evs[3].get("review_route") is None and evs[3].get("reviewer") == "claude",
                 f"code={r3.returncode} ev={evs[3] if len(evs) == 4 else None}"))
    before = len(events(proj))
    r = mark(proj, "review", "claude", "--round", "1", "--defects", "0", "--wo", "WO-3", "--tests", "maybe")
    r_b = mark(proj, "review", "claude", "--round", "1", "--defects", "0", "--wo", "WO-3", "--route", "slack")
    rows.append(("D03 정해진 값 밖(--tests maybe · --route slack) → 종료 2 · 기록 없음 · 도움말 중립어",
                 r.returncode == 2 and r_b.returncode == 2 and len(events(proj)) == before
                 and "remote" in (r_b.stdout + r_b.stderr)
                 and LEGACY_REVIEW_ROUTE.lower() not in (r_b.stdout + r_b.stderr).lower(),
                 f"codes={r.returncode},{r_b.returncode} out={r_b.stdout!r}"))
    r = mark(proj, "note", "x", "--wo", "WO-3", "--tests", "ran")
    r_b = mark(proj, "note", "x", "--wo", "WO-3", "--route", "remote")
    r_c = mark(proj, "note", "x", "--wo", "WO-3", "--route", LEGACY_REVIEW_ROUTE)
    rows.append(("D04 review 밖에서 --tests · --route → 종료 2 · 기록 없음",
                 r.returncode == 2 and r_b.returncode == 2 and r_c.returncode == 2 and len(events(proj)) == before,
                 f"codes={r.returncode},{r_b.returncode},{r_c.returncode}"))
    # 기존 원장에 구형 검토 경로 키가 남아 있어도 rewrite 없이 신구 합산 + 기존 값 단독 인식
    ledger_path = proj / "reports" / "events.jsonl"
    legacy_rows = [
        {"ts": "2026-12-01T00:00:00Z", "kind": "review_run", "reviewer": "claude-remote", "round": 1,
         "contract_defects": 0, "new_defects": 0, "wo": "WO-0", "tests_run": "ran",
         "review_route": LEGACY_REVIEW_ROUTE},
        {"ts": "2026-12-01T00:01:00Z", "kind": "review_run", "reviewer": "claude-remote", "round": 2,
         "contract_defects": 0, "new_defects": 0, "wo": "WO-0", "tests_run": "not_run",
         "review_route": LEGACY_REVIEW_ROUTE},
    ]
    with ledger_path.open("a", encoding="utf-8", newline="\n") as fh:
        for rec in legacy_rows:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    ledger_before = ledger_path.read_bytes()
    got = review_depth_rows(events(proj))
    current = review_depth_rows(evs + [dict(e, review_route="remote") for e in legacy_rows])
    # 같은 실행 결과끼리도 외부 검토가 로컬·기타·미기록과 섞이면 안 된다.
    controls = [dict(legacy_rows[0], review_route=route) for route in ("remote", "local_cli", "other", None)]

    # 횟수만 맞고 분류가 뒤바뀌는 오류를 구별한다. 거부된 한 건만 로컬 검토다.
    def count(*, route: str = "", outcome: str = "") -> int:
        return sum(int(row["회"]) for row in got
                   if route in row["검토 경로"] and outcome in row["테스트 실행"])

    report = subprocess.run([PY, "-B", "harness/kpi.py"], cwd=proj, capture_output=True, text=True, encoding="utf-8")
    path = proj / "reports" / "kpi.md"
    kpi_md = path.read_text(encoding="utf-8") if path.is_file() else ""
    rows.append(("D05 KPI 신구 경로 합산 + 구형 값 단독 인식 + 원장 무변경",
                 got == current and len(review_depth_rows(controls)) == 4
                 and len({r["테스트 실행"] for r in got}) == 4
                 and count(outcome="미실행") == 1
                 and count(route="로컬") == count(route="로컬", outcome="거부") == 1
                 and sorted(int(row["회"]) for row in got) == [1, 1, 1, 3]
                 and report.returncode == 0 and table(got).strip() in kpi_md
                 and LEGACY_REVIEW_ROUTE.lower() not in kpi_md.lower()
                 and ledger_path.read_bytes() == ledger_before,
                 f"code={report.returncode} got={got} current={current} err={report.stderr[-300:]}"))

    # HW-45: mark.py review --from-status saves finished_at as review_finished_at while keeping ts as record time
    st_ok = base / "status_fin_ok.json"
    st_ok.write_text(json.dumps({
        "finished_at": "2026-01-02T03:04:05Z",
        "seconds": 12.5,
    }), encoding="utf-8", newline="\n")
    st_bad = base / "status_fin_bad.json"
    st_bad.write_text(json.dumps({
        "finished_at": "not-a-timestamp",
        "seconds": 5.0,
    }), encoding="utf-8", newline="\n")
    r_fin1 = mark(proj, "review", "codex", "--round", "1", "--defects", "0", "--wo", "WO-4", "--from-status", str(st_ok))
    r_fin2 = mark(proj, "review", "codex", "--round", "2", "--defects", "0", "--wo", "WO-4", "--from-status", str(st_bad))
    evs_fin = [e for e in events(proj) if e.get("kind") == "review_run" and e.get("wo") == "WO-4"]
    rows.append(("D06 HW-45 mark review --from-status: finished_at → review_finished_at 저장(ts 는 기록 시각 유지 · 무효 값 무시)",
                 r_fin1.returncode == 0 and r_fin2.returncode == 0 and len(evs_fin) == 2
                 and evs_fin[0].get("review_finished_at") == "2026-01-02T03:04:05Z"
                 and evs_fin[0].get("ts") != "2026-01-02T03:04:05Z"
                 and "review_finished_at" not in evs_fin[1],
                 f"codes={r_fin1.returncode},{r_fin2.returncode} evs={evs_fin}"))
    return rows


FAKE = r'''
import sys
args = sys.argv[1:]
out = args[args.index("-o") + 1] if "-o" in args else None
text = "## 결과\n\n지적 없음\n\n판정: PASS\n"
if out:
    open(out, "w", encoding="utf-8").write(text)
else:
    sys.stdin.read()
    sys.stdout.write(text)
'''


def rr(tmp: Path, name: str, extra: list[str]) -> tuple[int, str, dict, Path]:
    out = tmp / "outs" / f"{name}.md"
    cmd = [PY, "-B", str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"), "--out", str(out),
           "--cwd", str(tmp / "ws"), "--model", "fake-model", "--cap-seconds", "60", "--bin", str(tmp / "fake.py"),
           *extra]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=120)
    st = Path(str(out) + ".status.json")
    status = json.loads(st.read_text(encoding="utf-8")) if st.exists() else {}
    return p.returncode, p.stdout + p.stderr, status, out


def cases_review_run(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    tmp = base / "rr"
    (tmp / "ws").mkdir(parents=True)
    (tmp / "outs").mkdir()
    (tmp / "ws" / "evidence.md").write_text("근거\n", encoding="utf-8")
    (tmp / "prompt.md").write_text("근거 묶음을 검토하라. 마지막 줄 '판정: PASS|REVISE'.\n", encoding="utf-8")
    (tmp / "fake.py").write_text(FAKE, encoding="utf-8")

    arch = tmp / "repo" / "reports" / "review" / "prompts"
    code, log, st, out = rr(tmp, "e1", ["--archive-prompt", str(arch)])
    saved = arch / (out.name + ".prompt.md")
    sent = Path(str(out) + ".prompt.md")
    pa = st.get("prompt_archive") or {}
    rows.append(("E01 --archive-prompt: 보낸 지시 전문을 <폴더>/<결과 이름>.prompt.md 로 바이트 그대로 남긴다 (폴더 없으면 만든다)",
                 code == 0 and saved.is_file() and sent.is_file() and saved.read_bytes() == sent.read_bytes()
                 and pa.get("saved") is True and Path(pa.get("path", "")).resolve() == saved.resolve(),
                 f"code={code} saved={saved.is_file()} pa={pa} log={log[-200:]}"))

    pre = arch / "e2.md.prompt.md"
    arch.mkdir(parents=True, exist_ok=True)
    pre.write_text("이전 지시\n", encoding="utf-8")
    code, log, st, out = rr(tmp, "e2", ["--archive-prompt", str(arch)])
    pa = st.get("prompt_archive") or {}
    rows.append(("E02 보관 파일이 이미 있으면 덮지 않고 경고만 (종료 0 · 판정 유지 · saved false)",
                 code == 0 and pre.read_text(encoding="utf-8") == "이전 지시\n" and "경고" in log
                 and pa.get("saved") is False and st.get("verdict") == "PASS",
                 f"code={code} pa={pa} verdict={st.get('verdict')} log={log[-200:]}"))

    blocker = tmp / "blocker"
    blocker.write_text("파일\n", encoding="utf-8")
    code, log, st, out = rr(tmp, "e3", ["--archive-prompt", str(blocker / "sub")])
    pa = st.get("prompt_archive") or {}
    rows.append(("E03 보관 폴더를 만들 수 없으면 경고만 (종료 0 · 판정 유지 · saved false · error 기록)",
                 code == 0 and "경고" in log and pa.get("saved") is False and pa.get("error")
                 and st.get("verdict") == "PASS",
                 f"code={code} pa={pa} log={log[-200:]}"))

    # WO-H213 계약 12: 작업 폴더 안 보관도 저장한다(검토 뒤 대조가 끝난 다음) — 옛 E04 '저장하지 않음' 대체
    code, log, st, out = rr(tmp, "e4", ["--archive-prompt", str(tmp / "ws" / "prompts")])
    pa = st.get("prompt_archive") or {}
    rows.append(("E04 보관 폴더가 작업 폴더(근거 묶음) 안이어도 저장 · 작업 폴더 변경으로 잡히지 않음 · 종료 0 (WO-H213)",
                 code == 0 and (tmp / "ws" / "prompts" / (out.name + ".prompt.md")).is_file()
                 and pa.get("saved") is True and not st.get("changed"),
                 f"code={code} pa={pa} exists={(tmp / 'ws' / 'prompts').exists()} log={log[-200:]}"))

    code, log, st, out = rr(tmp, "e5", [])
    rows.append(("E05 --archive-prompt 없으면 status.prompt_archive = null · stderr 에 --archive-prompt 안내",
                 code == 0 and "prompt_archive" in st and st["prompt_archive"] is None and "--archive-prompt" in log,
                 f"code={code} pa={st.get('prompt_archive', '(키 없음)')} log={log[-200:]}"))

    out = tmp / "outs" / "e6.md"
    p = subprocess.run([PY, "-B", str(TOOL), "--agent", "codex", "--prompt-file", str(tmp / "prompt.md"), "--out",
                        str(out), "--cwd", str(tmp / "ws"), "--model", "fake-model", "--bin", "toolbin",
                        "--archive-prompt", str(tmp / "plan-arch"), "--print-plan"],
                       capture_output=True, text=True, encoding="utf-8")
    rows.append(("E06 --print-plan 은 보관 폴더를 만들지 않는다", p.returncode == 0 and not (tmp / "plan-arch").exists(),
                 f"code={p.returncode} out={(p.stdout + p.stderr)[-200:]}"))
    return rows


def cases_defaults() -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    want_hard = {frozenset(p) for p in (("test_author", "mutation_auditor"), ("test_author", "adversary"))}
    want_adv = {frozenset(p) for p in (("implementer", "reviewer"), ("implementer", "adversary"))}
    for rel in ("config/roles.toml", "templates/config/roles.toml"):
        f = ROOT / rel
        if not f.is_file():
            rows.append((f"F01 {rel}: 있다", rel == "config/roles.toml", "없음 (소비 저장소는 템플릿만 본다)"))
            continue
        sep = tomllib.loads(f.read_text(encoding="utf-8")).get("separation", {})
        # WO-H213: 막는 계열 쌍은 기본값에서 모두 advisory 로 옮겼다 — 정확한 기본값은 check_h213 F01 이 본다
        hard = {frozenset(p) for p in sep.get("pairs", [])}
        adv = {frozenset(p) for p in sep.get("advisory_pairs", [])}
        rows.append((f"F01 {rel}: 구현자↔검토자 2 쌍과 옛 막는 2 쌍이 모두 advisory_pairs 에 있다 · pairs 와 겹치지 않음 (WO-H213)",
                     (want_adv | want_hard) <= adv and not (hard & adv),
                     f"pairs={sorted(map(sorted, hard))} adv={sorted(map(sorted, adv))}"))
    docs = sorted((ROOT / "templates" / "roles").glob("*-lead/*.md"))
    miss = [d.relative_to(ROOT).as_posix() for d in docs
            if not all(k in d.read_text(encoding="utf-8") for k in ("--archive-prompt", "--route", "--tests"))]
    rows.append(("F02 리드 문서(templates/roles/*-lead/*.md): 대체 검토 지시문 보관(--archive-prompt) · 검토 기록 칸(--tests · --route) 안내",
                 bool(docs) and not miss, f"빠짐={miss}"))
    return rows


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="h212-case-"))
    rows: list[tuple[str, bool, str]] = []
    try:
        for fn in (cases_ga, cases_preset, cases_constitution, cases_mark, cases_review_run):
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
