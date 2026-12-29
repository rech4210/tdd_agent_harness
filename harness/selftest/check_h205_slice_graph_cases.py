"""WO-H205 일감 그래프 SOT 사례.

계약 (harness/slice_graph.py):
  python harness/slice_graph.py check [--slice ID] [--base REV] [--json]  → 0 통과 · 1 막힘 · 2 선언 자체 오류
  python harness/slice_graph.py plan [--done ID,...] [--json]             → 0
  python harness/slice_graph.py diagram [--slice ID] [--base REV]         → 0, Mermaid 를 표준 출력
  config/slices.toml 의 [slice.<ID>] 에 선택 키: why · uses · shared · integration · [slice.<ID>.contract.<이름>]
  막힘은 세 종류만: 파일 침범(invasion) · 순환(cycle) · 계약(unlocked · lock_missing · contract_changed). import 차이는 경고.
  게이트 GS: gates.toml 의 cmd 에 "{slice}" 자리표시, run_gates 가 --slice 값으로 채운다(없으면 빈 문자열 = 슬라이스 없음).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_kpi_cases import PY, ROOT, make_project  # noqa: E402

BASIC = '''[slice.WO-1]
title = "경로"
files = ["src/pkg/domain/paths.py"]
depends = []

[slice.WO-2]
title = "세션"
files = ["src/pkg/domain/sessions.py"]
depends = ["WO-1"]
'''


def git(p: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=p, capture_output=True, text=True, check=True).stdout.strip()


def put(p: Path, rel: str, text: str) -> None:
    f = p / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8", newline="\n")


def commit(p: Path, files: dict[str, str], msg: str = "c") -> str:
    for rel, text in files.items():
        put(p, rel, text)
    git(p, "add", "-A")
    git(p, "commit", "-qm", msg)
    return git(p, "rev-parse", "HEAD")


def sg(p: Path, *a: str) -> tuple[int, dict, str]:
    use_json = a and a[0] in ("check", "plan")
    args = [PY, "harness/slice_graph.py", *a] + (["--json"] if use_json else [])
    r = subprocess.run(args, cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace")
    doc: dict = {}
    if use_json:
        try:
            doc = json.loads(r.stdout)
        except Exception:
            doc = {}
    return r.returncode, doc, (r.stdout + r.stderr)


def kinds(doc: dict) -> list[str]:
    return sorted(str(b.get("kind")) for b in doc.get("blocked", []) if isinstance(b, dict))


def blob(doc: dict) -> str:
    return json.dumps(doc, ensure_ascii=False)


def fresh(base: Path, name: str, slices: str | None, extra: dict[str, str] | None = None) -> tuple[Path, str]:
    p = make_project(base, name)
    files = {".gitignore": "__pycache__/\nreports/\n"}
    if slices is not None:
        files["config/slices.toml"] = slices
    files.update(extra or {})
    return p, commit(p, files, "setup")


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail[-500:]))

    base = Path(tempfile.mkdtemp(prefix="h205-"))
    try:
        # S01 선언 파일이 없으면 통과 (선언 없음)
        p, _ = fresh(base, "s01", None)
        (p / "config" / "slices.toml").unlink(missing_ok=True)
        code, doc, out = sg(p, "check")
        case("S01 slices.toml 없음 → 0", code == 0 and kinds(doc) == [], out)

        # S02 기존 선언(files · depends 만)은 새 키 없이 통과 — 하위 호환
        p, b = fresh(base, "s02", BASIC, {"src/pkg/domain/paths.py": "X = 1\n"})
        code, doc, out = sg(p, "check")
        case("S02 기존 형식(files · depends) → 0, 막힘 없음", code == 0 and kinds(doc) == [], out)
        code, doc, out = sg(p, "check", "--slice", "", "--base", b)
        case("S17 --slice 빈 문자열 = 슬라이스 없음 → 0", code == 0 and kinds(doc) == [], out)

        # S03 순환 (depends)
        cyc = BASIC.replace('files = ["src/pkg/domain/paths.py"]\ndepends = []',
                            'files = ["src/pkg/domain/paths.py"]\ndepends = ["WO-2"]')
        p, _ = fresh(base, "s03", cyc)
        code, doc, out = sg(p, "check")
        case("S03 depends 순환 → 1, cycle 이 두 슬라이스를 모두 이름", code == 1 and kinds(doc) == ["cycle"]
             and "WO-1" in blob(doc) and "WO-2" in blob(doc), out)

        # S04 순환 (uses 로 생긴 간선 포함)
        c4 = '''[slice.WO-A]
title = "a"
files = ["src/a.py"]
depends = ["WO-B"]

[slice.WO-B]
title = "b"
files = ["src/b.py"]
uses = ["WO-A.api"]

[slice.WO-A.contract.api]
files = ["src/a_api.py"]
version = 1
'''
        p, h = fresh(base, "s04", c4, {"src/a_api.py": "def f(): ...\n"})
        code, doc, out = sg(p, "check")
        case("S04 uses 간선을 포함한 순환 → 1, cycle", code == 1 and "cycle" in kinds(doc), out)

        # S05 · S06 · S19 선언 자체 오류 → 2
        p, _ = fresh(base, "s05", BASIC.replace('depends = ["WO-1"]', 'depends = ["WO-9"]'))
        code, _, out = sg(p, "check")
        case("S05 없는 depends 슬라이스 → 2, 출력에 WO-9", code == 2 and "WO-9" in out and "Errno" not in out, out)
        p, _ = fresh(base, "s06", BASIC.replace('depends = ["WO-1"]', 'depends = ["WO-1"]\nwhy = { "WO-3" = "x" }'))
        code, _, out = sg(p, "check")
        case("S06 why 의 키가 depends 에 없음 → 2, 출력에 WO-3", code == 2 and "WO-3" in out and "Errno" not in out, out)
        p, _ = fresh(base, "s19", BASIC + '\n[slice.WO-1.contract.api]\nfiles = []\nversion = 1\n')
        code, _, out = sg(p, "check")
        case("S19 계약 files 가 비어 있음 → 2, 출력에 WO-1.api", code == 2 and "WO-1.api" in out and "Errno" not in out, out)
        p, _ = fresh(base, "s20", BASIC.replace('depends = ["WO-1"]', 'depends = ["WO-1"]\nuses = ["WO-1.nope"]'))
        code, _, out = sg(p, "check")
        case("S20 없는 계약 참조(uses) → 2, 출력에 WO-1.nope", code == 2 and "WO-1.nope" in out and "Errno" not in out, out)

        # S07 미잠금 계약을 쓰면 막힘, 잠그면 통과
        c7 = '''[slice.WO-6]
title = "서비스"
files = ["src/svc.py"]

[slice.WO-6.contract.api]
files = ["src/svc_api.py"]
version = 1

[slice.WO-8]
title = "웹"
files = ["web/app.js"]
uses = ["WO-6.api"]
'''
        p, h = fresh(base, "s07", c7, {"src/svc_api.py": "def handle(req): ...\n"})
        code, doc, out = sg(p, "check")
        case("S07a 미잠금 계약 사용 → 1, unlocked 가 WO-6.api 를 이름", code == 1 and kinds(doc) == ["unlocked"]
             and "WO-6.api" in blob(doc), out)
        locked = c7.replace('version = 1\n', f'version = 1\nlocked = "{h}"\n', 1)
        commit(p, {"config/slices.toml": locked}, "lock")
        code, doc, out = sg(p, "check")
        case("S07b 잠근 계약 사용 → 0", code == 0 and kinds(doc) == [], out)

        # S09 잠근 뒤 스텁이 바뀌면 막힘 (작업 트리 기준)
        put(p, "src/svc_api.py", "def handle(req, extra): ...\n")
        code, doc, out = sg(p, "check")
        case("S09a 잠긴 계약 파일 변경(미커밋) → 1, contract_changed 가 파일을 이름", code == 1
             and kinds(doc) == ["contract_changed"] and "src/svc_api.py" in blob(doc), out)
        git(p, "checkout", "--", "src/svc_api.py")
        code, doc, out = sg(p, "check")
        case("S09b 되돌리면 → 0", code == 0, out)

        # S08 잠금 커밋을 찾을 수 없음
        p, _ = fresh(base, "s08", c7.replace('version = 1\n', 'version = 1\nlocked = "deadbeef00"\n', 1),
                     {"src/svc_api.py": "def handle(req): ...\n"})
        code, doc, out = sg(p, "check")
        case("S08 잠금 커밋 없음 → 1, lock_missing", code == 1 and kinds(doc) == ["lock_missing"], out)

        # S10 · S11 · S13 파일 침범 (--slice · --base)
        c10 = BASIC.replace('depends = ["WO-1"]', 'depends = ["WO-1"]\nshared = ["docs/PRODUCT.md"]') + '''
[slice.WO-1.contract.api]
files = ["src/pkg/domain/paths_api.py"]
version = 1
'''
        p, b = fresh(base, "s10", c10, {"src/pkg/domain/paths.py": "X = 1\n", "src/pkg/domain/paths_api.py": "Y = 1\n",
                                         "docs/PRODUCT.md": "# p\n"})
        put(p, "src/pkg/domain/sessions.py", "S = 1\n")
        put(p, "tests/unit/test_sessions.py", "def test_s():\n    pass\n")
        put(p, "docs/PRODUCT.md", "# p\n진행\n")
        code, doc, out = sg(p, "check", "--slice", "WO-2", "--base", b)
        case("S10a 자기 파일 · 선언 밖 시험 · 자기 shared 변경 → 0", code == 0 and kinds(doc) == [], out)
        put(p, "src/pkg/domain/paths.py", "X = 2\n")
        code, doc, out = sg(p, "check", "--slice", "WO-2", "--base", b)
        case("S10b 다른 슬라이스 파일 변경 → 1, invasion 이 파일 · 주인을 이름", code == 1 and kinds(doc) == ["invasion"]
             and "src/pkg/domain/paths.py" in blob(doc) and "WO-1" in blob(doc), out)
        code, doc, out = sg(p, "check", "--slice", "WO-1", "--base", b)
        inv1 = json.dumps([x for x in doc.get("blocked", []) if isinstance(x, dict) and x.get("kind") == "invasion"],
                          ensure_ascii=False)
        case("S10c 주인 슬라이스(WO-1)로 판정 → paths.py 는 침범 아님, WO-2 의 sessions.py 는 침범",
             "src/pkg/domain/paths.py" not in inv1 and "src/pkg/domain/sessions.py" in inv1, out)
        git(p, "checkout", "--", "src/pkg/domain/paths.py")
        put(p, "src/pkg/domain/paths_api.py", "Y = 2\n")
        code, doc, out = sg(p, "check", "--slice", "WO-2", "--base", b)
        case("S11 다른 슬라이스의 계약 파일 변경 → 1, invasion", code == 1 and "invasion" in kinds(doc), out)
        git(p, "checkout", "--", "src/pkg/domain/paths_api.py")
        (p / "src/pkg/domain/paths.py").unlink()
        commit(p, {}, "drop paths")  # 이제 paths.py 는 기준에 있고 HEAD 에 없다
        put(p, "src/pkg/domain/paths.py", "NEW = 1\n")
        git(p, "rm", "-q", "--cached", "--ignore-unmatch", "src/pkg/domain/paths.py")
        code, doc, out = sg(p, "check", "--slice", "WO-2", "--base", git(p, "rev-parse", "HEAD"))
        case("S13 추적 안 된 새 파일도 변경으로 센다 → 1, invasion", code == 1 and "invasion" in kinds(doc), out)

        # S12 import 차이는 경고만
        c12 = '''[slice.WO-1]
title = "경로"
files = ["src/pkg/domain/paths.py"]

[slice.WO-2]
title = "세션"
files = ["src/pkg/domain/sessions.py"]

[slice.WO-3]
title = "작업"
files = ["src/pkg/domain/jobs.py"]
depends = ["WO-2"]
'''
        p, b = fresh(base, "s12", c12, {"src/pkg/__init__.py": "", "src/pkg/domain/__init__.py": "",
                                         "src/pkg/domain/paths.py": "X = 1\n", "src/pkg/domain/sessions.py": "S = 1\n"})
        put(p, "src/pkg/domain/jobs.py", "from pkg.domain import sessions\nimport pkg.domain.paths as p\n")
        code, doc, out = sg(p, "check", "--slice", "WO-3", "--base", b)
        warn = [w for w in doc.get("warnings", []) if isinstance(w, dict) and w.get("kind") == "import"]
        tos = sorted(str(w.get("to")) for w in warn)
        case("S12a 미선언 import(WO-1) → 0, 경고 1 건(to=WO-1), 선언된 WO-2 는 경고 없음", code == 0
             and kinds(doc) == [] and tos == ["WO-1"], out)
        commit(p, {"config/slices.toml": c12.replace('title = "세션"\n', 'title = "세션"\ndepends = ["WO-1"]\n')}, "dep")
        code, doc, out = sg(p, "check", "--slice", "WO-3", "--base", b)
        warn = [w for w in doc.get("warnings", []) if isinstance(w, dict) and w.get("kind") == "import"]
        case("S12b 전이 의존(WO-3→WO-2→WO-1) 이면 경고 없음", code == 0 and warn == [], out)
        # S12c 여러 슬라이스가 함께 선언한 파일: 주인 중 하나라도 선언된 공급자면 경고 없음 (실측 오탐 사례)
        c12c = c12 + '\n[slice.WO-4]\ntitle = "나중 수정"\nfiles = ["src/pkg/domain/sessions.py"]\ndepends = ["WO-3"]\n'
        commit(p, {"config/slices.toml": c12c.replace('title = "세션"\n', 'title = "세션"\ndepends = ["WO-1"]\n')}, "co")
        code, doc, out = sg(p, "check", "--slice", "WO-3", "--base", b)
        warn = [w for w in doc.get("warnings", []) if isinstance(w, dict) and w.get("kind") == "import"]
        case("S12c 공동 소유 파일(WO-2 · WO-4), 선언된 WO-2 경유 → 나중 슬라이스 WO-4 로 경고 안 함", code == 0 and warn == [], out)

        # S14 병렬 판정 (plan)
        c14 = '''[slice.WO-6]
title = "서비스"
files = ["src/svc.py"]

[slice.WO-6.contract.api]
files = ["src/svc_api.py"]
version = 1
locked = "__LOCK__"

[slice.WO-7]
title = "어댑터"
files = ["src/adapters.py"]
depends = ["WO-6"]
uses = ["WO-6.api"]

[slice.WO-8]
title = "웹"
files = ["web/app.js"]
uses = ["WO-6.api"]

[slice.WO-9]
title = "알림"
files = ["web/app.js", "web/sw.js"]
uses = ["WO-6.api"]

[slice.WO-X]
title = "최종 통합"
files = ["src/main.py"]
integration = true

[slice.WO-U]
title = "미잠금 사용"
files = ["src/u.py"]
uses = ["WO-U2.api"]

[slice.WO-U2]
title = "공급"
files = ["src/u2.py"]
depends = ["WO-6"]

[slice.WO-U2.contract.api]
files = ["src/u2_api.py"]
version = 1
'''
        p, h14 = fresh(base, "s14", c14, {"src/svc_api.py": "def handle(req): ...\n", "src/u2_api.py": "Z = 1\n"})
        c14 = c14.replace("__LOCK__", h14)
        commit(p, {"config/slices.toml": c14}, "lock14")
        code, doc, out = sg(p, "check", "--slice", "WO-6", "--base", h14)
        case("S22a (r1 #2) --slice WO-6: 다른 슬라이스(WO-U)의 미잠금 계약으로 막지 않음", code == 0 and kinds(doc) == [], out)
        code, doc, out = sg(p, "check", "--slice", "WO-U", "--base", h14)
        case("S22b --slice WO-U: 자기 uses 의 미잠금 계약은 막음", code == 1 and kinds(doc) == ["unlocked"], out)
        code, doc, out = sg(p, "check")
        case("S22c 슬라이스 없음(전체): 모든 미잠금 계약을 막음", code == 1 and "unlocked" in kinds(doc), out)
        code, doc, out = sg(p, "plan")
        ready = set(doc.get("ready", []))
        waiting = doc.get("waiting", {}) if isinstance(doc.get("waiting"), dict) else {}
        case("S14a 준비: 의존 없음 · 잠긴 계약만 쓰는 슬라이스(WO-6 · WO-8 · WO-9 · WO-X)", code == 0
             and ready == {"WO-6", "WO-8", "WO-9", "WO-X"}, out)
        case("S14b 대기 이유: WO-7 depends:WO-6 · WO-U unlocked:WO-U2.api", any("WO-6" in str(r) for r in waiting.get("WO-7", []))
             and any("WO-U2.api" in str(r) for r in waiting.get("WO-U", [])), blob(doc))

        def pair(a: str, b2: str) -> dict:
            for x in doc.get("pairs", []):
                if isinstance(x, dict) and {x.get("a"), x.get("b")} == {a, b2}:
                    return x
            return {}
        pr68, pr89, pr6x = pair("WO-6", "WO-8"), pair("WO-8", "WO-9"), pair("WO-6", "WO-X")
        case("S14c 계약 잠금 + 파일 안 겹침(WO-6 · WO-8) → 병렬", pr68.get("parallel") is True, blob(pr68))
        case("S14d 같은 파일(WO-8 · WO-9, web/app.js) → 직렬, 이유에 파일", pr89.get("parallel") is False
             and "web/app.js" in blob(pr89), blob(pr89))
        case("S14e 통합 슬라이스(WO-X) → 직렬, 이유 integration", pr6x.get("parallel") is False
             and "integration" in blob(pr6x), blob(pr6x))
        batches = doc.get("batches", [])
        together = any(isinstance(bt, list) and {"WO-8", "WO-9"} <= set(bt) for bt in batches)
        alone_x = any(bt == ["WO-X"] for bt in batches)
        case("S14f 묶음: WO-8 · WO-9 는 같은 묶음에 없고 WO-X 는 혼자", not together and alone_x, blob(batches))
        code, doc, out = sg(p, "plan", "--done", "WO-6")
        case("S14g --done WO-6 → WO-7 준비", "WO-7" in set(doc.get("ready", [])) and "WO-6" not in set(doc.get("ready", [])), out)

        # S21 (r1 #1) 이름 바꿈으로 다른 슬라이스 파일을 옮겨도 원래 경로를 침범으로 센다
        p, b = fresh(base, "s21", BASIC, {"src/pkg/domain/paths.py": "A = 1\nB = 2\nC = 3\nD = 4\n"})
        (p / "tests" / "unit").mkdir(parents=True, exist_ok=True)
        git(p, "mv", "src/pkg/domain/paths.py", "tests/unit/moved_paths.py")
        code, doc, out = sg(p, "check", "--slice", "WO-2", "--base", b)
        case("S21 git mv 로 다른 슬라이스 파일 이동 → 1, invasion 이 원래 경로를 이름", code == 1
             and "invasion" in kinds(doc) and "src/pkg/domain/paths.py" in blob(doc), out)

        # S25 (r1 #4②) 스테이지에만 올리고 작업 트리는 되돌린 변경도 센다
        p, b = fresh(base, "s25", BASIC, {"src/pkg/domain/paths.py": "X = 1\n"})
        put(p, "src/pkg/domain/paths.py", "X = 2\n")
        git(p, "add", "src/pkg/domain/paths.py")
        put(p, "src/pkg/domain/paths.py", "X = 1\n")
        code, doc, out = sg(p, "check", "--slice", "WO-2", "--base", b)
        case("S25 스테이지 전용 침범 → 1, invasion", code == 1 and "invasion" in kinds(doc), out)

        # S23 (r1 #3) 움직이는 ref(HEAD · 브랜치 · ~ ^)로 잠그면 선언 오류
        c23 = c7.replace('version = 1\n', 'version = 1\nlocked = "HEAD"\n', 1)
        p, _ = fresh(base, "s23", c23, {"src/svc_api.py": "def handle(req): ...\n"})
        code, _, out = sg(p, "check")
        case("S23a locked = HEAD → 2, 출력에 WO-6.api", code == 2 and "WO-6.api" in out and "Errno" not in out, out)
        commit(p, {"config/slices.toml": c23.replace('locked = "HEAD"', 'locked = "main"')}, "branch")
        code, _, out = sg(p, "check")
        case("S23b locked = 브랜치 이름 → 2", code == 2 and "WO-6.api" in out, out)
        h = git(p, "rev-parse", "HEAD")
        commit(p, {"config/slices.toml": c23.replace('locked = "HEAD"', f'locked = "{h[:10]}"')}, "short")
        code, doc, out = sg(p, "check")
        case("S23c locked = 커밋 해시 앞 10 자리 → 0", code == 0 and kinds(doc) == [], out)

        # S24 (r1 #4①) 잠금 커밋에 계약 파일이 없으면 막는다 (오타 · 스텁 전 해시)
        p, h0 = fresh(base, "s24", c7, {"src/other.py": "O = 1\n"})
        commit(p, {"config/slices.toml": c7.replace('version = 1\n', f'version = 1\nlocked = "{h0}"\n', 1)}, "lock")
        code, doc, out = sg(p, "check")
        case("S24 잠금 커밋 · 작업 트리 모두에 계약 파일 없음 → 1, contract_changed", code == 1
             and kinds(doc) == ["contract_changed"], out)

        # S26 (r1 #5) 경로 정규화: ./ · // 는 같은 경로, .. · 절대 경로는 선언 오류
        c26 = BASIC.replace('files = ["src/pkg/domain/paths.py"]', 'files = ["src/./pkg//domain/paths.py"]')
        p, b = fresh(base, "s26", c26, {"src/pkg/domain/paths.py": "X = 1\n"})
        put(p, "src/pkg/domain/paths.py", "X = 2\n")
        code, doc, out = sg(p, "check", "--slice", "WO-2", "--base", b)
        case("S26a 선언 경로 src/./pkg//domain/paths.py 도 침범 판정에 쓴다 → 1", code == 1 and "invasion" in kinds(doc), out)
        for bad in ("../outside.py", "/abs/a.py"):
            p, _ = fresh(base, "s26" + str(len(bad)), BASIC.replace('files = ["src/pkg/domain/sessions.py"]', f'files = ["{bad}"]'))
            code, _, out = sg(p, "check")
            case(f"S26b 선언 경로 {bad} → 2, 출력에 경로", code == 2 and bad in out, out)

        # S15 다이어그램 (Mermaid, 자동 생성)
        c15 = BASIC.replace('depends = ["WO-1"]', 'depends = ["WO-1"]\nwhy = { "WO-1" = "경로 정책 사용" }\nuses = ["WO-1.api"]')
        c15 += '\n[slice.WO-1.contract.api]\nfiles = ["src/pkg/domain/paths_api.py"]\nversion = 2\n'
        p, b = fresh(base, "s15", c15, {"src/pkg/__init__.py": "", "src/pkg/domain/__init__.py": "",
                                         "src/pkg/domain/paths.py": "X = 1\n", "src/pkg/domain/paths_api.py": "Y = 1\n"})
        code, _, out = sg(p, "diagram")
        case("S15a flowchart · 의존 간선에 선행 사유 · 계약 노드(v2 미잠금)", code == 0 and out.lstrip().startswith("flowchart")
             and "WO_1 -->|경로 정책 사용| WO_2" in out and "WO_1__api" in out and "v2" in out and "미잠금" in out, out)
        c15b = c15.replace("depends = [\"WO-1\"]\nwhy = { \"WO-1\" = \"경로 정책 사용\" }\nuses = [\"WO-1.api\"]", "depends = []")
        commit(p, {"config/slices.toml": c15b}, "nodep")
        put(p, "src/pkg/domain/sessions.py", "from pkg.domain import paths\n")
        code, _, out = sg(p, "diagram", "--slice", "WO-2", "--base", b)
        case("S15b --slice · --base: 미선언 import 를 점선 간선으로 표시", code == 0 and "WO_2 -." in out and "미선언" in out, out)

        # S16 게이트 GS 연결 (run_gates · gates.toml 템플릿)
        tpl = tomllib.loads((ROOT / "templates" / "config" / "gates.toml").read_text(encoding="utf-8"))
        gs = [g for g in tpl.get("gate", []) if g.get("id") == "GS"]
        ok_tpl = len(gs) == 1 and "{slice}" in gs[0].get("cmd", []) and "harness/slice_graph.py" in gs[0].get("cmd", [])
        is_dev_repo = (ROOT / "public" / "export.toml").is_file() and (ROOT / "scripts" / "export_public.py").is_file()
        same = (not is_dev_repo) or (
            (ROOT / "config" / "gates.toml").read_bytes()
            == (ROOT / "templates" / "config" / "gates.toml").read_bytes()
        )
        case("S16a 템플릿 gates.toml 에 GS 한 개, cmd 에 slice_graph.py · {slice}; 개발 저장소면 config 사본과 동일", ok_tpl and same, str(gs))
        if ok_tpl:
            cmd = ", ".join(json.dumps(c, ensure_ascii=False) for c in gs[0]["cmd"])
            gtoml = f'[harness]\nadapter = "python"\n\n[[gate]]\nid = "GS"\nname = "일감 그래프 선언"\ncmd = [{cmd}]\n'
            p, b = fresh(base, "s16", BASIC, {"config/gates.toml": gtoml, "src/pkg/domain/paths.py": "X = 1\n"})
            put(p, "src/pkg/domain/sessions.py", "S = 1\n")

            def rg() -> tuple[int, str]:
                r = subprocess.run([PY, "harness/run_gates.py", "--role", "implementer", "--base", b, "--only", "GS",
                                    "--slice", "WO-2", "--wo", "WO-2"], cwd=p, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace")
                return r.returncode, r.stdout + r.stderr
            c1, o1 = rg()
            put(p, "src/pkg/domain/paths.py", "X = 2\n")
            c2, o2 = rg()
            case("S16b run_gates --only GS --slice: 깨끗하면 GS PASS, 침범이면 GS FAIL", c1 == 0 and "GS PASS" in o1
                 and c2 != 0 and "GS FAIL" in o2, o1[-250:] + " || " + o2[-250:])
        else:
            case("S16b run_gates --only GS --slice (템플릿 GS 없음)", False, "")

        # S27 (WO-H241) [slice.<ID>].hold 는 ready · pairs · batches 에서 제외되고 waiting 으로 가며, 빈/공백/비문자열 hold 는 종료 2
        c27 = '''[slice.WO-1]
title = "active"
files = ["src/a.py"]
depends = []

[slice.WO-2]
title = "held"
files = ["src/b.py"]
depends = []
hold = "보류 이유"
'''
        p, _ = fresh(base, "s27", c27)
        code, doc, out = sg(p, "plan")
        case("S27a hold 슬라이스는 plan ready·pairs·batches 에서 제외되고 waiting(hold:)에 표시",
             code == 0 and doc.get("ready") == ["WO-1"]
             and doc.get("pairs") == []
             and doc.get("batches") == [["WO-1"]]
             and any("hold:" in str(r) and "보류 이유" in str(r) for r in doc.get("waiting", {}).get("WO-2", [])),
             out)
        code_d, doc_d, out_d = sg(p, "plan", "--done", "WO-2")
        case("S27b 이미 done 에 있는 hold 슬라이스는 done 에 남고 waiting 에 없음",
             code_d == 0 and "WO-2" in doc_d.get("done", []) and "WO-2" not in doc_d.get("waiting", {}),
             out_d)
        for idx, bad_hold in enumerate(('""', '"   "', "true"), start=1):
            p_bh, _ = fresh(base, f"s27bad{idx}", c27.replace('hold = "보류 이유"', f"hold = {bad_hold}"))
            rc_pl, _, out_pl = sg(p_bh, "plan")
            rc_ck, _, out_ck = sg(p_bh, "check")
            case(f"S27c-{idx} 잘못된 hold({bad_hold}) → plan/check 모두 종료 2",
                 rc_pl == 2 and rc_ck == 2 and "hold" in out_pl and "hold" in out_ck,
                 f"pl={rc_pl}:{out_pl[-120:]} ck={rc_ck}:{out_ck[-120:]}")

        # S28 (WO-H283) 전체 점검(target_slice_id=None)에서는 종료 태그가 있는 완료 슬라이스발 거짓 import 경고를 제외하고,
        # 활성 슬라이스와 --slice <완료슬라이스> 명시 점검은 기존대로 검사한다
        c28 = '''[slice.WO-1]
title = "과거 완료"
files = ["src/pkg/domain/paths.py"]
depends = []

[slice.S02]
title = "wo 기반 완료"
wo = "WO-2"
files = ["src/pkg/domain/sessions.py"]
depends = ["WO-1"]

[slice.WO-3]
title = "나중 추가"
files = ["src/pkg/domain/later.py"]
depends = ["S02"]

[slice.WO-4]
title = "활성 미선언"
files = ["src/pkg/domain/jobs.py"]
depends = []
'''
        p, _ = fresh(base, "s28", c28, {
            "src/pkg/__init__.py": "",
            "src/pkg/domain/__init__.py": "",
            "src/pkg/domain/paths.py": "from pkg.domain import later\nX = 1\n",
            "src/pkg/domain/sessions.py": "from pkg.domain import later\nS = 1\n",
            "src/pkg/domain/later.py": "L = 1\n",
            "src/pkg/domain/jobs.py": "from pkg.domain import paths\nJ = 1\n",
        })
        git(p, "tag", "wo1-closed")
        git(p, "tag", "wo2-closed")
        code, doc, out = sg(p, "check")
        imp_all = [
            (w.get("from"), w.get("to"))
            for w in doc.get("warnings", [])
            if isinstance(w, dict) and w.get("kind") == "import"
        ]
        case("S28a 전체 점검: 완료 슬라이스(WO-1 · S02) 거짓 import 경고 0건, 활성 슬라이스(WO-4) 미선언 import 유지",
             code == 0 and kinds(doc) == [] and imp_all == [("WO-4", "WO-1")], out)
        code, doc, out = sg(p, "check", "--slice", "WO-1")
        imp_w1 = [
            (w.get("from"), w.get("to"))
            for w in doc.get("warnings", [])
            if isinstance(w, dict) and w.get("kind") == "import"
        ]
        case("S28b --slice WO-1(완료 슬라이스 명시): 기존대로 검사되어 미래 모듈(WO-3) 미선언 import 경고 발생",
             code == 0 and kinds(doc) == [] and imp_w1 == [("WO-1", "WO-3")], out)
        code, doc, out = sg(p, "check", "--slice", "S02")
        imp_s2 = [
            (w.get("from"), w.get("to"))
            for w in doc.get("warnings", [])
            if isinstance(w, dict) and w.get("kind") == "import"
        ]
        case("S28c --slice S02(wo 태그 완료 슬라이스 명시): 기존대로 검사되어 미래 모듈(WO-3) 미선언 import 경고 발생",
             code == 0 and kinds(doc) == [] and imp_s2 == [("S02", "WO-3")], out)
    finally:
        shutil.rmtree(base, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    for name, good, detail in results:
        print(("PASS " if good else "FAIL ") + name + ("" if good else f"  :: {detail}"))
    print(f"{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
