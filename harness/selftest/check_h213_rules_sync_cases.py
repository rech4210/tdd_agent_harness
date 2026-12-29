"""하네스 자기 검사: WO-H213 r4 — 상류 규칙 버전 + 하류는 받기만 (사용자 결정 2026-12-20).

규칙(무엇을 막고 무엇을 경고할지)은 하네스 소유 `templates/config/rules/vN.toml` 에 버전으로 둔다.
프로젝트 `config/roles.toml` 에는 하네스 관리 구간(`# harness:rules:begin vN` ~ `# harness:rules:end`)만 두고,
`python harness/rules.py sync --wo <새 WO>` 가 일감 경계에서 그 구간을 바꾼다(당기기). 덮어쓰기 층은 없다.
되돌리기는 구간 밖 `[rules] pin = N` 한 줄. 패스트트랙은 `fasttrack_advisory = "harness_dev"` 로 하네스 개발 저장소에서만 켜진다.

V. 규칙 파일 · 관리 구간 · GA · sync · 고정 · 이관 · 역할 상태 해시 · 패스트트랙 범위 · 상류 확인 · 문서

사용: python harness/selftest/check_h213_rules_sync_cases.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
BEGIN = "# harness:rules:begin"
END = "# harness:rules:end"

AGENTS = '[agents.claude]\nfamily = "anthropic"\n\n[agents.agy]\nfamily = "google"\n'
ASSIGN = '[slice.S1]\nstatus = "open"\ntest_author = "claude"\nimplementer = "agy"\n'
ROLES_HEAD = """[roles.test_author]
allow = ["tests/**"]

[roles.implementer]
allow = ["src/**", "scripts/**"]

[roles.reviewer]
allow = ["reports/**"]
"""
SEP_V1 = """[separation]
pairs = []
advisory_pairs = [["implementer", "reviewer"]]
session_pairs = [["implementer", "reviewer"], ["test_author", "implementer"]]
fasttrack_advisory = "harness_dev"
"""
SEP_V2 = """[separation]
pairs = []
advisory_pairs = []
session_pairs = [["implementer", "reviewer"]]
fasttrack_advisory = "harness_dev"
"""
META_V1 = '[meta]\nversion = 1\nsummary = "첫 규칙 버전"\nloosened = []\ntightened = ["세션 분리"]\n\n'
META_V2 = ('[meta]\nversion = 2\nsummary = "테스트 작성 세션 검사 해제"\n'
           'loosened = ["test_author↔implementer 세션 검사 해제"]\ntightened = []\n\n')
LEGACY_SEP = '[separation]\npairs = [["implementer", "reviewer"]]\n'


def region(version: int, sep: str) -> str:
    return f"{BEGIN} v{version}\n# 하네스 소유 구간 — 손으로 고치지 않는다 (python harness/rules.py sync)\n{sep}{END}\n"


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8")


def make_repo(base: Path, name: str, roles: str, versions: dict[int, str] | None = None, dev: bool = False) -> Path:
    repo = base / name
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM", "selftest"))
    rd = repo / "templates" / "config" / "rules"
    rd.mkdir(parents=True)
    for v, text in (versions if versions is not None else {1: META_V1 + SEP_V1}).items():
        (rd / f"v{v}.toml").write_text(text, encoding="utf-8", newline="\n")
    cfg = repo / "config"
    cfg.mkdir()
    for fname, text in {"gates.toml": '[harness]\nadapter = "python"\n', "agents.toml": AGENTS,
                        "roles.toml": roles, "assignments.toml": ASSIGN}.items():
        (cfg / fname).write_text(text, encoding="utf-8", newline="\n")
    (repo / "reports").mkdir()
    if dev:
        (repo / "public").mkdir()
        (repo / "public" / "export.toml").write_text("[export]\n", encoding="utf-8")
        (repo / "scripts").mkdir()
        (repo / "scripts" / "export_public.py").write_text("", encoding="utf-8")
    for cmd in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "base"]):
        git(repo, *cmd)
    return repo


def run(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([PY, "-B", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8")


def ga(repo: Path) -> tuple[int, dict]:
    p = run(repo, "harness/check_assignments.py")
    try:
        return p.returncode, json.loads(p.stdout)
    except json.JSONDecodeError:
        return p.returncode, {"raw": p.stdout[:300], "err": p.stderr[-300:]}


def events(repo: Path, kind: str) -> list[dict]:
    f = repo / "reports" / "events.jsonl"
    if not f.is_file():
        return []
    return [e for e in (json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip())
            if e.get("kind") == kind]


def has(items: list[str] | None, *needles: str) -> bool:
    return any(all(n in x for n in needles) for x in items or [])


def sep_of(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8")).get("separation", {})


def cases_files() -> list[tuple[str, bool, str]]:
    rows = []
    rd = ROOT / "templates" / "config" / "rules"
    vers = sorted((int(p.stem[1:]), p) for p in rd.glob("v*.toml") if p.stem[1:].isdigit()) if rd.is_dir() else []
    ok = bool(vers)
    detail = f"versions={[v for v, _ in vers]}"
    latest = {}
    if vers:
        by_ver = dict(vers)
        want_v12_sess = {frozenset(p) for p in (("implementer", "reviewer"), ("implementer", "adversary"),
                                                ("test_author", "implementer"), ("test_author", "reviewer"),
                                                ("test_author", "adversary"))}
        want_v3_sess = {frozenset(p) for p in (("implementer", "reviewer"), ("implementer", "adversary"),
                                               ("test_author", "reviewer"), ("test_author", "adversary"))}
        v12_ok = True
        for old_v in (1, 2):
            if old_v not in by_ver:
                v12_ok = False
                continue
            old_sep = tomllib.loads(by_ver[old_v].read_text(encoding="utf-8")).get("separation", {})
            old_sess = {frozenset(p) for p in old_sep.get("session_pairs", [])}
            if len(old_sep.get("session_pairs", [])) != 5 or old_sess != want_v12_sess:
                v12_ok = False
        v, p = vers[-1]
        doc = tomllib.loads(p.read_text(encoding="utf-8"))
        meta, latest = doc.get("meta", {}), doc.get("separation", {})
        latest_sess = {frozenset(x) for x in latest.get("session_pairs", [])}
        ok = (v12_ok and v == 3 and meta.get("version") == v and isinstance(meta.get("summary"), str)
              and isinstance(meta.get("loosened"), list) and isinstance(meta.get("tightened"), list)
              and latest.get("pairs") == [] and len(latest.get("session_pairs", [])) == 4
              and latest_sess == want_v3_sess and frozenset(("test_author", "implementer")) not in latest_sess
              and latest.get("fasttrack_advisory") == "harness_dev")
        detail += f" v12_ok={v12_ok} meta={meta} sep={latest}"
    rows.append(("V01 templates/config/rules/vN.toml: v1·v2(session_pairs 5) 보존, 최신 v3 [meta]·[separation] "
                 "(session_pairs 4, test_author↔implementer 제거 · fasttrack_advisory = \"harness_dev\")", ok, detail))
    for rel in ("config/roles.toml", "templates/config/roles.toml"):
        f = ROOT / rel
        if not f.is_file():
            rows.append((f"V02 {rel}: 있다", rel == "config/roles.toml", "없음"))
            continue
        text = f.read_text(encoding="utf-8")
        want = f"{BEGIN} v{vers[-1][0]}" if vers else BEGIN
        rows.append((f"V02 {rel}: 관리 구간 '{want}' ~ '{END}' 이 있고 [separation] = 최신 규칙 파일",
                     want in text and END in text and sep_of(f) == latest, f"sep={sep_of(f)}"))
    return rows


def cases_ga(base: Path) -> list[tuple[str, bool, str]]:
    rows = []
    repo = make_repo(base, "ok", ROLES_HEAD + "\n" + region(1, SEP_V1))
    code, out = ga(repo)
    rows.append(("V03 GA: 관리 구간 = 규칙 v1 → [규칙] 위반 · 경고 없음",
                 code == 0 and not has(out.get("violations"), "[규칙]") and not has(out.get("warnings"), "[규칙]"),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    bad = ROLES_HEAD + "\n" + region(1, SEP_V1.replace('session_pairs = [["implementer", "reviewer"], ', 'session_pairs = ['))
    repo = make_repo(base, "edited", bad)
    code, out = ga(repo)
    rows.append(("V04 GA: 관리 구간을 손으로 고침(쌍 삭제) → [규칙] 위반 (덮어쓰기 층 없음)",
                 code == 1 and has(out.get("violations"), "[규칙]"), f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo = make_repo(base, "legacy", ROLES_HEAD + "\n" + LEGACY_SEP)
    code, out = ga(repo)
    rows.append(("V05 GA: 관리 구간 없는 옛 설정 → [규칙] 경고 '이관' · 종료 코드는 옛 규칙 그대로(막지 않음)",
                 has(out.get("warnings"), "[규칙]", "이관") and not has(out.get("violations"), "[규칙]"),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo = make_repo(base, "newer", ROLES_HEAD + "\n" + region(1, SEP_V1), {1: META_V1 + SEP_V1, 2: META_V2 + SEP_V2})
    code, out = ga(repo)
    rows.append(("V06 GA: 하네스에 새 규칙 v2 · 구간은 v1 → 종료 0 · 경고 '새 규칙 v2' (일감 경계까지 v1 유지)",
                 code == 0 and has(out.get("warnings"), "[규칙]", "v2"), f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))
    return rows


def cases_sync(base: Path) -> list[tuple[str, bool, str]]:
    rows = []
    two = {1: META_V1 + SEP_V1, 2: META_V2 + SEP_V2}
    roles_v1 = ROLES_HEAD + "\n" + region(1, SEP_V1)
    repo = make_repo(base, "sync", roles_v1, two)
    r = run(repo, "harness/rules.py", "sync", "--wo", "WO-05")
    rf = repo / "config" / "roles.toml"
    text = rf.read_text(encoding="utf-8")
    ev = events(repo, "rules_applied")
    rows.append(("V07 sync --wo WO-05: 구간 v1 → v2 · 원장 rules_applied {wo, version 2, from 1} · 출력에 v2 요약 · '느슨해짐' 표시",
                 r.returncode == 0 and f"{BEGIN} v2" in text and sep_of(rf) == tomllib.loads(SEP_V2)["separation"]
                 and len(ev) == 1 and ev[0].get("wo") == "WO-05" and ev[0].get("version") == 2 and ev[0].get("from") == 1
                 and "테스트 작성 세션 검사 해제" in r.stdout and "느슨해짐" in r.stdout,
                 f"code={r.returncode} ev={ev} out={(r.stdout + r.stderr)[-300:]}"))
    rows.append(("V08 sync 는 구간 밖(역할 권한)을 바꾸지 않는다",
                 tomllib.loads(text).get("roles") == tomllib.loads(roles_v1).get("roles"), ""))
    code, out = ga(repo)
    rows.append(("V09 sync 뒤 GA: [규칙] 위반 · '새 규칙' 경고 없음", code == 0 and not has(out.get("violations"), "[규칙]")
                 and not has(out.get("warnings"), "새 규칙"), f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    repo = make_repo(base, "midwo", roles_v1, two)
    (repo / "reports" / "events.jsonl").write_text(json.dumps(
        {"ts": "2026-12-20T00:00:00Z", "kind": "role_session", "wo": "WO-06", "role": "implementer", "session": "S"}) + "\n",
        encoding="utf-8")
    r = run(repo, "harness/rules.py", "sync", "--wo", "WO-06")
    rows.append(("V10 이미 시작된 WO(원장에 세션 기록)로 sync → 종료 1 · 구간 그대로 (일감 경계에서만 적용)",
                 r.returncode == 1 and f"{BEGIN} v1" in (repo / "config" / "roles.toml").read_text(encoding="utf-8")
                 and events(repo, "rules_applied") == [], f"code={r.returncode} out={(r.stdout + r.stderr)[-200:]}"))

    repo = make_repo(base, "pin", ROLES_HEAD + "\n[rules]\npin = 1\n\n" + region(2, SEP_V2), two)
    r = run(repo, "harness/rules.py", "sync", "--wo", "WO-07")
    rf = repo / "config" / "roles.toml"
    code, out = ga(repo)
    rows.append(("V11 [rules] pin = 1 (비상 고정) → sync 가 구간을 v1 로 되돌림 · 원장 version 1 · GA '새 규칙' 경고 없음 · 위반 없음",
                 r.returncode == 0 and f"{BEGIN} v1" in rf.read_text(encoding="utf-8")
                 and sep_of(rf) == tomllib.loads(SEP_V1)["separation"]
                 and [e.get("version") for e in events(repo, "rules_applied")] == [1]
                 and code == 0 and not has(out.get("warnings"), "새 규칙") and not has(out.get("violations"), "[규칙]"),
                 f"code={r.returncode}/{code} out={(r.stdout + r.stderr)[-200:]} ga={json.dumps(out, ensure_ascii=False)[:200]}"))

    legacy = ROLES_HEAD + "\n" + LEGACY_SEP
    repo = make_repo(base, "migrate", legacy)
    rf = repo / "config" / "roles.toml"
    r = run(repo, "harness/rules.py", "sync", "--wo", "WO-08", "--dry-run")
    same = rf.read_text(encoding="utf-8") == legacy
    r2 = run(repo, "harness/rules.py", "sync", "--wo", "WO-08")
    text = rf.read_text(encoding="utf-8")
    rows.append(("V12 이관: --dry-run 은 파일 · 원장 불변, 실제 sync 는 옛 [separation] 을 관리 구간 v1 으로 바꾸고 [roles] 보존 · [separation] 하나",
                 r.returncode == 0 and same and r2.returncode == 0 and f"{BEGIN} v1" in text and text.count("[separation]") == 1
                 and sep_of(rf) == tomllib.loads(SEP_V1)["separation"]
                 and tomllib.loads(text).get("roles") == tomllib.loads(legacy).get("roles")
                 and [e.get("version") for e in events(repo, "rules_applied")] == [1],
                 f"codes={r.returncode},{r2.returncode} same={same} text={text[-300:]!r}"))

    r = run(repo, "harness/rules.py", "status")
    rows.append(("V13 status: 구간 버전 · 하네스 최신 · 고정 · 마지막 적용을 보여 준다 · 종료 0",
                 r.returncode == 0 and "v1" in r.stdout and "WO-08" in r.stdout, f"out={r.stdout[-300:]}"))

    up = make_repo(base, "upstatus", roles_v1)
    (up / "templates" / "config" / "rules" / "v2.toml").write_text(META_V2 + SEP_V2, encoding="utf-8", newline="\n")
    git(up, "checkout", "-q", "-b", "up")
    git(up, "add", "-A")
    git(up, "commit", "-qm", "v2")
    git(up, "checkout", "-q", "main")
    r = run(up, "harness/rules.py", "status", "--ref", "up")
    rows.append(("V14 status --ref <상류>: 상류의 최신 규칙 v2 를 알려 준다 (당기기 확인) · 종료 0",
                 r.returncode == 0 and "v2" in r.stdout and not (up / "templates" / "config" / "rules" / "v2.toml").exists(),
                 f"code={r.returncode} out={(r.stdout + r.stderr)[-300:]}"))
    return rows


def cases_state_and_fasttrack(base: Path) -> list[tuple[str, bool, str]]:
    rows = []
    two = {1: META_V1 + SEP_V1, 2: META_V2 + SEP_V2}
    repo = make_repo(base, "hash", ROLES_HEAD + "\n" + region(1, SEP_V1), two)
    probe = ("import sys, json; sys.path.insert(0, 'harness'); import role_state; from pathlib import Path; "
             "print(json.dumps(role_state.compute_config_version(Path('.'), 'x')))")
    h1 = run(repo, "-c", probe)
    run(repo, "harness/rules.py", "sync", "--wo", "WO-09")
    h2 = run(repo, "-c", probe)
    try:
        r1, r2 = json.loads(h1.stdout).get("roles"), json.loads(h2.stdout).get("roles")
    except json.JSONDecodeError:
        r1 = r2 = None
    rows.append(("V15 역할 상태 해시: 관리 구간만 바뀌면 roles 해시 불변 (상류 PASS = 하류 적용, 재활성화 승인 불필요)",
                 r1 is not None and r1 == r2 and events(repo, "rules_applied") != [],
                 f"h1={h1.stdout[-120:]} h2={h2.stdout[-120:]} err={h1.stderr[-200:]}"))
    repo = make_repo(base, "hash2", ROLES_HEAD + "\n" + region(1, SEP_V1))
    h1 = run(repo, "-c", probe)
    rf = repo / "config" / "roles.toml"
    rf.write_text(rf.read_text(encoding="utf-8").replace('"scripts/**"', '"scripts/**", "web/**"'), encoding="utf-8")
    h2 = run(repo, "-c", probe)
    rows.append(("V16 역할 상태 해시: 구간 밖(권한)이 바뀌면 roles 해시가 바뀐다 (승인 경로 유지)",
                 h1.stdout.strip() != "" and h1.stdout != h2.stdout, ""))

    def fast(name: str, dev: bool, value: str) -> tuple[int, int]:
        sep = SEP_V1.replace('fasttrack_advisory = "harness_dev"', f"fasttrack_advisory = {value}")
        rp = make_repo(base, name, ROLES_HEAD + "\n" + region(1, sep), {1: META_V1 + sep}, dev=dev)
        run(rp, "harness/mark.py", "classify", "근거", "--wo", "WO-41", "--tier", "T3", "--risk", "low",
            "--basis", "prospective", "--by", "lead")
        run(rp, "harness/mark.py", "session", "--wo", "WO-41", "--role", "test_author", "--value", "L")
        r = run(rp, "harness/mark.py", "session", "--wo", "WO-41", "--role", "implementer", "--value", "L")
        return r.returncode, ga(rp)[0]
    c_cons, c_dev, c_all = fast("ft-cons", False, '"harness_dev"'), fast("ft-dev", True, '"harness_dev"'), fast("ft-all", False, '"all"')
    rows.append(("V17 fasttrack_advisory = \"harness_dev\": 소비 저장소(개발 표식 없음) → 막음 · 개발 저장소 → 경고로 통과 · \"all\" → 통과",
                 c_cons[0] == 1 and c_dev == (0, 0) and c_all == (0, 0), f"cons={c_cons} dev={c_dev} all={c_all}"))
    sep = SEP_V1.replace('fasttrack_advisory = "harness_dev"', 'fasttrack_advisory = "maybe"')
    rp = make_repo(base, "ft-bad", ROLES_HEAD + "\n" + region(1, sep), {1: META_V1 + sep})
    code, out = ga(rp)
    rows.append(("V18 fasttrack_advisory 값이 true/false/\"off\"/\"harness_dev\"/\"all\" 밖 → GA [설정] 위반",
                 code == 1 and has(out.get("violations"), "[설정]", "fasttrack_advisory"), f"out={json.dumps(out, ensure_ascii=False)[:300]}"))
    return rows


META_V3 = ('[meta]\nversion = 3\nsummary = "셋째 버전"\nloosened = ["v3 에서 푼 항목"]\n'
           'tightened = ["v3 에서 조인 항목"]\n\n')
META_V2T = ('[meta]\nversion = 2\nsummary = "둘째 버전"\nloosened = ["v2 에서 푼 항목"]\n'
            'tightened = ["v2 에서 조인 항목"]\n\n')


def cases_r5(base: Path) -> list[tuple[str, bool, str]]:
    """외부 검토 r2 지적 (d7ed7b5 FAIL): 손 되돌림 · pin 되돌림 방향 · 사이 버전 여럿 · 표식 중복."""
    rows = []
    two = {1: META_V1 + SEP_V1, 2: META_V2 + SEP_V2}
    applied = json.dumps({"ts": "2026-12-20T00:00:00Z", "kind": "rules_applied", "wo": "WO-01", "version": 2, "from": 1})

    repo = make_repo(base, "handback", ROLES_HEAD + "\n" + region(1, SEP_V1), two)
    (repo / "reports" / "events.jsonl").write_text(applied + "\n", encoding="utf-8")
    code, out = ga(repo)
    rows.append(("V22 원장에 v2 적용 기록이 있는데 구간을 손으로 v1 로 되돌림(고정 없음) → GA [규칙] 위반 '되돌림' (승인 없는 되돌리기 금지)",
                 code == 1 and has(out.get("violations"), "[규칙]", "되돌림"), f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))
    repo = make_repo(base, "pinback", ROLES_HEAD + "\n[rules]\npin = 1\n\n" + region(1, SEP_V1), two)
    (repo / "reports" / "events.jsonl").write_text(applied + "\n", encoding="utf-8")
    code, out = ga(repo)
    rows.append(("V23 같은 상태라도 [rules] pin = 1 이면(승인 경로) [규칙] 위반 없음",
                 not has(out.get("violations"), "[규칙]"), f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))

    three = {1: META_V1 + SEP_V1, 2: META_V2T + SEP_V2, 3: META_V3 + SEP_V2}
    repo = make_repo(base, "multi", ROLES_HEAD + "\n" + region(1, SEP_V1), three)
    r = run(repo, "harness/rules.py", "sync", "--wo", "WO-11")
    lines = r.stdout.splitlines()
    rows.append(("V24 v1 → v3 올림: 사이 버전 v2 · v3 의 느슨해짐을 모두 '느슨해짐' 줄로 출력",
                 r.returncode == 0 and any("느슨해짐" in l and "v2 에서 푼 항목" in l for l in lines)
                 and any("느슨해짐" in l and "v3 에서 푼 항목" in l for l in lines), f"out={r.stdout[-400:]}"))

    repo = make_repo(base, "multiback", ROLES_HEAD + "\n[rules]\npin = 1\n\n" + region(3, SEP_V2), three)
    r = run(repo, "harness/rules.py", "sync", "--wo", "WO-12")
    lines = r.stdout.splitlines()
    rows.append(("V25 pin 으로 v3 → v1 되돌림: 풀리는 것 = v2 · v3 의 tightened 가 '느슨해짐' 줄, 다시 조이는 것 = v2 · v3 의 loosened 가 "
                 "'느슨해짐' 줄에 없음",
                 r.returncode == 0 and any("느슨해짐" in l and "v2 에서 조인 항목" in l for l in lines)
                 and any("느슨해짐" in l and "v3 에서 조인 항목" in l for l in lines)
                 and not any("느슨해짐" in l and ("에서 푼 항목" in l) for l in lines),
                 f"out={r.stdout[-400:]}"))

    dup = ROLES_HEAD + "\n" + region(1, SEP_V1) + f"{BEGIN} v1\n{END}\n"
    repo = make_repo(base, "dupmark", dup)
    code, out = ga(repo)
    rows.append(("V26 관리 구간 표식 중복 → GA [규칙] 위반", code == 1 and has(out.get("violations"), "[규칙]"),
                 f"code={code} out={json.dumps(out, ensure_ascii=False)[:300]}"))
    return rows


def main() -> int:
    rows = cases_files()
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        for fn in (cases_ga, cases_sync, cases_state_and_fasttrack, cases_r5):
            try:
                rows += fn(base)
            except Exception as e:  # 한 묶음의 예외가 나머지를 가리지 않게
                rows.append((f"{fn.__name__} 예외", False, repr(e)))
    passed = 0
    for name, ok, detail in rows:
        print(("PASS  " if ok else "FAIL  ") + name)
        if not ok and detail:
            print("      " + detail)
        passed += ok
    print(f"{passed}/{len(rows)} 통과")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
