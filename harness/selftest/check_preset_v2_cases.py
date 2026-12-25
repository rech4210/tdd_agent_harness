"""하네스 자기 검사: K1 역할 프리셋 v2 및 분리 규칙 (WO-H118).

계약: dev/SPEC-h118-k1-preset-v2.md (오라클 P01 ~ P16).
사용: python harness/selftest/check_preset_v2_cases.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness_fixture import block_family_pairs, copy_default_config  # noqa: E402

# WO-H213: 기본 roles.toml 은 계열 쌍을 막지 않는다(pairs = [], 모두 advisory — check_h213 F01).
WANT_PAIRS: set = set()
# 재배정 · STOP 기구는 막는 쌍이 있어야 동작한다 — 사례 저장소는 옛 막는 3 쌍을 켠 프로젝트로 만든다
FIXTURE_BLOCK_PAIRS = [("test_author", "mutation_auditor"), ("test_author", "adversary"), ("doc_auditor", "doc_editor")]

WANT_ASSIGN = {
    "claude-lead": {
        "spec_author": "claude",
        "test_author": "claude",
        "implementer": "agy",
        "adversary": "codex",
        "mutation_auditor": "codex",
    },
    "agy-lead": {
        "spec_author": "agy",
        "test_author": "agy",
        "implementer": "agy",
        "adversary": "codex",
        "mutation_auditor": "codex",
    },
    "codex-lead": {
        "spec_author": "codex",
        "test_author": "codex",
        "implementer": "agy",
        "adversary": "claude",
        "mutation_auditor": "claude",
    },
}

WANT_DOCS = {
    "claude-lead": {"doc_auditor": "agy"},
    "agy-lead": {"doc_auditor": "codex"},
    "codex-lead": {"doc_auditor": "agy"},
}

WANT_COMBOS = {
    "claude-lead": {},
    "agy-lead": {},
    "codex-lead": {},
}

WANT_FALLBACK = {
    "claude-lead": {
        "spec_author": ["agy", "codex"],
        "test_author": ["agy", "codex"],
        "implementer": ["claude", "codex"],
        "adversary": ["claude"],
        "mutation_auditor": ["agy"],
        "doc_auditor": ["codex"],
    },
    "agy-lead": {
        "spec_author": ["claude", "codex"],
        "test_author": ["claude", "codex"],
        "implementer": ["claude", "codex"],
        "adversary": ["claude"],
        "mutation_auditor": ["claude"],
        "doc_auditor": ["claude"],
    },
    "codex-lead": {
        "spec_author": ["claude", "agy"],
        "test_author": ["claude", "agy"],
        "implementer": ["codex", "claude"],
        "adversary": ["codex"],
        "mutation_auditor": ["agy"],
        "doc_auditor": ["claude"],
    },
}

WANT_DOC_TABLE_ROWS = [
    ("Claude 리드", "AGY", "Codex"),
    ("AGY 리드", "AGY", "Codex"),
    ("Codex 리드", "AGY", "Claude"),
]


def make_repo(base: Path, name: str = "rolerepo") -> Path:
    repo = base / name
    repo.mkdir(parents=True)
    shutil.copytree(
        ROOT / "harness",
        repo / "harness",
        ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM"),
    )
    copy_default_config(repo / "config")
    block_family_pairs(repo / "config", FIXTURE_BLOCK_PAIRS)
    shutil.copytree(ROOT / "templates" / "roles", repo / "templates" / "roles")
    return repo


def snapshot_repo(repo: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for p in sorted(repo.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            out[p.relative_to(repo).as_posix()] = p.read_bytes()
    return out


def run_preset_check(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PY, "-B", "harness/preset_check.py", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def run_roles(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PY, "-B", "harness/roles.py", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def run_check_assignments(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PY, "-B", "harness/check_assignments.py"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def load_toml(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def is_harness_dev_repo(root: Path) -> bool:
    return (root / "public" / "export.toml").is_file() and (root / "scripts" / "export_public.py").is_file()


def parse_pairs_set(path: Path) -> set[frozenset[str]] | None:
    doc = load_toml(path)
    pairs = doc.get("separation", {}).get("pairs")
    if not isinstance(pairs, list):
        return None
    out: set[frozenset[str]] = set()
    for item in pairs:
        if not isinstance(item, list) or len(item) != 2 or not all(isinstance(x, str) for x in item):
            return None
        out.add(frozenset(item))
    if len(out) != len(pairs):
        return None
    return out


def check_doc_file(path: Path, preset_name: str) -> tuple[bool, str]:
    if not path.is_file():
        return False, f"파일 없음: {path}"
    text = path.read_text(encoding="utf-8")
    sep_lines = [ln for ln in text.splitlines() if ln.strip().startswith("분리 규칙:")]
    if len(sep_lines) != 1:
        return False, f"분리 규칙 줄 수 != 1: {len(sep_lines)}"
    sep_line = sep_lines[0]
    for banned in ("명세 · 테스트 작성자 ≠ 구현자", "명세 작성자 ≠ 구현자", "테스트 작성자 ≠ 구현자"):
        if banned in sep_line:
            return False, f"분리 규칙 줄에 금지 문구 남아 있음: {banned}"
    for req in ("구현자 ≠ 품질 검토자", "테스트 작성자 ≠ 변이 분류자", "테스트 작성자 ≠ 품질 검토자"):
        if req not in sep_line:
            return False, f"분리 규칙 줄에 필수 문구 누락: {req}"

    heading = "### 프리셋 v2 (HD-86 · HD-87)"
    if heading not in text:
        return False, f"{heading} 절 없음"
    after = text.split(heading, 1)[1]
    sec_block = after.split("\n### ", 1)[0]

    data_rows: list[tuple[str, ...]] = []
    for ln in sec_block.splitlines():
        s = ln.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if not cells or cells[0] == "프리셋" or all(c.replace(":", "").replace("-", "") == "" for c in cells):
            continue
        data_rows.append(tuple(cells))

    if data_rows != WANT_DOC_TABLE_ROWS:
        return False, f"표 행 불일치: {data_rows}"

    sec_lines = [ln.strip() for ln in sec_block.splitlines() if ln.strip().startswith("-")]
    has_model_line = any(
        "모델 선택 기준:" in ln
        and "config/agents.toml" in ln
        and "기본 등급" in ln
        and "상위 등급" in ln
        for ln in sec_lines
    )
    if not has_model_line:
        return False, "모델 선택 기준(등급 + config/agents.toml) 줄 누락 또는 불일치"

    has_fb_line = any(
        "[fallback]" in ln
        and f"python harness/preset_check.py {preset_name} --unavailable" in ln
        and "종료 3" in ln
        and "STOP" in ln
        and "정지" in ln
        for ln in sec_lines
    )
    if not has_fb_line:
        return False, "대체 규칙 조건/정지 동작 줄 누락 또는 불일치"

    # 구버전 고정 모델 ID 및 폐기된 조합 B 문구 미잔존 검사 (WO-H223)
    for banned in ("claude-sonnet-5-5", "claude-opus-5-5", "gpt-6.1-sol", "gpt-6-luna", "조합 B"):
        if banned in text:
            return False, f"구버전 고정 문구 잔존: {banned}"

    if preset_name == "agy-lead":
        if "### 4. 구현자 교체" not in text:
            return False, "agy-lead '### 4. 구현자 교체' 절 누락"
        rep_sec = text.split("### 4. 구현자 교체", 1)[1].split("\n### ", 1)[0]
        rep_lines = [ln.strip() for ln in rep_sec.splitlines() if ln.strip()]
        has_crit_line = any(
            "재배치 기준" in ln and "구현자 ≠ 품질 검토자 계열, 테스트 작성자 ≠ 품질 검토자 계열, 테스트 작성자 ≠ 변이 분류자 계열" in ln
            for ln in rep_lines
        )
        has_claude_impl = any("Claude 구현" in ln for ln in rep_lines)
        if not has_crit_line:
            return False, "agy-lead 구현자 교체 절의 재배치 기준 줄에 새 분리 기준 누락"
        if not has_claude_impl:
            return False, "agy-lead 구현자 교체 절의 Claude 구현 줄 누락"
        if "명세 · 테스트 작성자 ≠ 구현자" in rep_sec:
            return False, "agy-lead 구현자 교체 절에 옛 분리 문구 잔존"
    return True, "OK"


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, bool(good), detail.replace("\n", " | ")[:260]))

    base = Path(tempfile.mkdtemp(prefix="preset-v2-"))
    try:
        # P01: config/roles.toml and templates/config/roles.toml separation pairs == 4 + exact [roles] preserved
        p_tpl = parse_pairs_set(ROOT / "templates" / "config" / "roles.toml")
        roles_tpl = load_toml(ROOT / "templates" / "config" / "roles.toml").get("roles")
        ro_deny = ["src/**", "tests/**", "specs/**", ".specify/**", "harness/**", "adapters/**", "templates/**", "config/**"]
        want_roles = {
            "spec_author": {
                "allow": ["specs/**", ".specify/feature.json", ".specify/workflows/runs/**", "reports/**"],
                "deny": [
                    "src/**", "tests/**", "harness/**", "adapters/**", "templates/**", "config/**",
                    ".specify/memory/**", ".specify/templates/**", ".specify/presets/**", "pyproject.toml", ".github/**",
                ],
                "lock_exempt": True,
            },
            "test_author": {
                "allow": ["tests/**", "reports/**", "work_orders/**"],
                "deny": [
                    "src/**", "specs/**", ".specify/**", "harness/**", "adapters/**", "templates/**", "config/**",
                    "pyproject.toml", "setup.cfg", ".github/**",
                ],
            },
            "implementer": {
                "allow": ["src/**", "reports/**"],
                "deny": [
                    "tests/**", "specs/**", ".specify/**", "harness/**", "adapters/**", "templates/**", "config/**",
                    "pyproject.toml", "setup.cfg", "conftest.py", "**/conftest.py", ".github/**", ".coveragerc", "**/.coveragerc",
                ],
                "review_required": [],
            },
            "mutation_auditor": {"allow": ["reports/**"], "deny": ro_deny, "lock_exempt": True},
            "reviewer": {"allow": ["reports/**"], "deny": ro_deny, "lock_exempt": True},
            "adversary": {"allow": ["reports/**"], "deny": ro_deny, "lock_exempt": True},
            "doc_auditor": {"allow": [], "deny": ["**"], "lock_exempt": True},
            "doc_editor": {
                "allow": ["docs/HANDOFF.md", "reports/**"],
                "deny": [
                    "src/**", "tests/**", "specs/**", ".specify/**", "harness/**", "adapters/**", "templates/**", "config/**",
                    "pyproject.toml", ".github/**", "docs/PRODUCT.md", "docs/DEFAULTS.md",
                ],
                "lock_exempt": True,
            },
        }
        tpl_ok = p_tpl == WANT_PAIRS and roles_tpl == want_roles
        p_cfg = None
        roles_cfg = None
        cfg_ok = False
        try:
            root_roles_path = ROOT / "config" / "roles.toml"
            if root_roles_path.is_file():
                p_cfg = parse_pairs_set(root_roles_path)
                roles_cfg = load_toml(root_roles_path).get("roles")
                cfg_ok = p_cfg == WANT_PAIRS and roles_cfg == want_roles
        except Exception:
            p_cfg = None
            roles_cfg = None
            cfg_ok = False

        if is_harness_dev_repo(ROOT) or cfg_ok:
            good = tpl_ok and cfg_ok
        else:
            good = tpl_ok
            print("SKIP P01-cfg 소비자 소유 config/roles.toml 이 하네스 기본값과 다름 — 정본 검사는 templates/config/roles.toml 만")

        p01_roles_ok = roles_cfg == want_roles and roles_tpl == want_roles
        case(
            "P01 두 roles.toml 의 [separation].pairs = [] (계열 쌍은 모두 advisory, WO-H213 · check_h213 F01) · [roles] 8개 역할 allow/deny/lock_exempt 기준값 보존",
            good,
            f"cfg={p_cfg} tpl={p_tpl} roles_ok={p01_roles_ok}",
        )

        # P02: [assign] preserved in all 3 presets, no reviewer key
        p02_ok = True
        p02_det: list[str] = []
        for pname, want_a in WANT_ASSIGN.items():
            doc = load_toml(ROOT / "templates" / "roles" / pname / "preset.toml")
            got_a = doc.get("assign")
            if got_a != want_a or (isinstance(got_a, dict) and "reviewer" in got_a):
                p02_ok = False
                p02_det.append(f"{pname}:{got_a}")
        case("P02 세 프리셋 [assign] 기존 값 정확히 보존 · reviewer 없음", p02_ok, ", ".join(p02_det))

        # P03: [docs], [combos], [fallback] match table; [models] removed (WO-H223)
        p03_ok = True
        p03_det: list[str] = []
        for pname in ("claude-lead", "agy-lead", "codex-lead"):
            doc = load_toml(ROOT / "templates" / "roles" / pname / "preset.toml")
            got_docs = doc.get("docs")
            got_combos = doc.get("combos", {})
            got_fb = doc.get("fallback")
            got_models = doc.get("models")
            got_family = {k: v.get("family") for k, v in doc.get("agents", {}).items() if k in ("agy", "claude", "codex")}
            if (
                got_family != {"agy": "google", "claude": "anthropic", "codex": "openai"}
                or got_docs != WANT_DOCS[pname]
                or got_combos != WANT_COMBOS[pname]
                or got_fb != WANT_FALLBACK[pname]
                or got_models not in (None, {})
            ):
                p03_ok = False
                p03_det.append(
                    f"{pname}: family={got_family} docs={got_docs} combos={got_combos} fb={got_fb} models={got_models}"
                )
        case("P03 세 프리셋 [agents.*].family · [docs] · [combos] · [fallback] 정본 일치 · [models] 미고정", p03_ok, "; ".join(p03_det))

        # Build main fixture for P04 ~ P13
        repo = make_repo(base, "mainrepo")

        # Prepare extra preset fixtures inside repo BEFORE snapshot so P14 checks read-only across P04~P13
        presets_dir = repo / "templates" / "roles"

        # bad-impl: claude-lead with adversary = "agy"
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "bad-impl")
        p_bad_impl = presets_dir / "bad-impl" / "preset.toml"
        p_bad_impl.write_text(
            p_bad_impl.read_text(encoding="utf-8").replace('adversary = "codex"', 'adversary = "agy"'),
            encoding="utf-8",
        )

        # bad-family: claude-lead with [agents.gemini2] family = "google" and adversary = "gemini2"
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "bad-family")
        p_bad_fam = presets_dir / "bad-family" / "preset.toml"
        fam_txt = p_bad_fam.read_text(encoding="utf-8").replace(
            '[agents.codex]\nfamily = "openai"\n',
            '[agents.codex]\nfamily = "openai"\n\n[agents.gemini2]\nfamily = "google"\n',
        ).replace('adversary = "codex"', 'adversary = "gemini2"')
        p_bad_fam.write_text(fam_txt, encoding="utf-8")

        # combo-b: agy-lead with [combos.B] implementer = "claude" (WO-H223: generic combo behavior fixture)
        shutil.copytree(presets_dir / "agy-lead", presets_dir / "combo-b")
        p_combo_b = presets_dir / "combo-b" / "preset.toml"
        p_combo_b.write_text(
            p_combo_b.read_text(encoding="utf-8") + '\n[combos.B]\nimplementer = "claude"\n',
            encoding="utf-8",
        )

        # bad-combo: claude-lead + [combos.X] implementer = "codex"
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "bad-combo")
        p_bad_combo = presets_dir / "bad-combo" / "preset.toml"
        p_bad_combo.write_text(
            p_bad_combo.read_text(encoding="utf-8") + '\n[combos.X]\nimplementer = "codex"\n',
            encoding="utf-8",
        )

        # spec-eq-impl: claude-lead with implementer = "claude"
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "spec-eq-impl")
        p_spec_eq = presets_dir / "spec-eq-impl" / "preset.toml"
        p_spec_eq.write_text(
            p_spec_eq.read_text(encoding="utf-8").replace('implementer = "agy"', 'implementer = "claude"'),
            encoding="utf-8",
        )

        # no-fb: claude-lead without [fallback]
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "no-fb")
        p_no_fb = presets_dir / "no-fb" / "preset.toml"
        raw_no_fb = p_no_fb.read_text(encoding="utf-8")
        if "[fallback]" in raw_no_fb:
            before_fb, after_fb = raw_no_fb.split("[fallback]", 1)
            rest_sec = "\n[" + after_fb.split("\n[", 1)[1] if "\n[" in after_fb else ""
            raw_no_fb = before_fb + rest_sec
        p_no_fb.write_text(raw_no_fb, encoding="utf-8")

        # one-fam: claude-lead 인데 모든 대체 후보가 claude 뿐 → agy,codex 모두 불가면 한 계열만 남는다 (WO-H194)
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "one-fam")
        p_one_fam = presets_dir / "one-fam" / "preset.toml"
        raw_one_fam = p_one_fam.read_text(encoding="utf-8")
        before_one, after_one = raw_one_fam.split("[fallback]", 1)
        rest_one = "\n[" + after_one.split("\n[", 1)[1] if "\n[" in after_one else ""
        p_one_fam.write_text(
            before_one
            + '[fallback]\nimplementer = ["claude"]\nadversary = ["claude"]\n'
            + 'mutation_auditor = ["claude"]\ndoc_auditor = ["claude"]\n'
            + rest_one,
            encoding="utf-8",
        )

        # bad-fb: claude-lead with string fallback value
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "bad-fb")
        p_bad_fb = presets_dir / "bad-fb" / "preset.toml"
        raw_bad_fb = p_bad_fb.read_text(encoding="utf-8")
        if "[fallback]" in raw_bad_fb:
            raw_bad_fb = raw_bad_fb.replace(
                'implementer = ["claude", "codex"]', 'implementer = "claude"'
            )
        else:
            raw_bad_fb += '\n[fallback]\nimplementer = "claude"\n'
        p_bad_fb.write_text(raw_bad_fb, encoding="utf-8")

        # bad-assign: non-string in [assign]
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "bad-assign")
        p_bad_assign = presets_dir / "bad-assign" / "preset.toml"
        p_bad_assign.write_text(
            p_bad_assign.read_text(encoding="utf-8").replace('implementer = "agy"', "implementer = 123"),
            encoding="utf-8",
        )

        # bad-combo-name: reserved combo A
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "bad-combo-name")
        p_bad_cn = presets_dir / "bad-combo-name" / "preset.toml"
        p_bad_cn.write_text(
            p_bad_cn.read_text(encoding="utf-8") + '\n[combos.A]\nimplementer = "claude"\n',
            encoding="utf-8",
        )

        # bad-docs: non-string in [docs]
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "bad-docs")
        p_bad_docs = presets_dir / "bad-docs" / "preset.toml"
        p_bad_docs.write_text(
            p_bad_docs.read_text(encoding="utf-8").replace('doc_auditor = "agy"', "doc_auditor = 123"),
            encoding="utf-8",
        )

        # bad-agents: non-string family in [agents]
        shutil.copytree(presets_dir / "claude-lead", presets_dir / "bad-agents")
        p_bad_agents = presets_dir / "bad-agents" / "preset.toml"
        p_bad_agents.write_text(
            p_bad_agents.read_text(encoding="utf-8").replace('family = "anthropic"', "family = 123"),
            encoding="utf-8",
        )

        # pref-order: agy-lead with [agents.local] family = "local" and implementer = ["claude", "local"]
        shutil.copytree(presets_dir / "agy-lead", presets_dir / "pref-order")
        p_pref = presets_dir / "pref-order" / "preset.toml"
        pref_txt = p_pref.read_text(encoding="utf-8").replace(
            '[agents.codex]\nfamily = "openai"\n',
            '[agents.codex]\nfamily = "openai"\n\n[agents.local]\nfamily = "local"\n',
        ).replace(
            'implementer = ["claude", "codex"]',
            'implementer = ["claude", "local"]',
        )
        p_pref.write_text(pref_txt, encoding="utf-8")

        snap_before = snapshot_repo(repo)

        # P04: preset_check.py on the 3 standard presets
        r_cl = run_preset_check(repo, "claude-lead")
        r_ag = run_preset_check(repo, "agy-lead")
        r_cx = run_preset_check(repo, "codex-lead")
        cl_lines = [ln.strip() for ln in r_cl.stdout.splitlines() if ln.strip()]
        ag_lines = [ln.strip() for ln in r_ag.stdout.splitlines() if ln.strip()]
        cx_lines = [ln.strip() for ln in r_cx.stdout.splitlines() if ln.strip()]
        p04_ok = (
            r_cl.returncode == 0
            and cl_lines == ["PASS claude-lead A"]
            and r_ag.returncode == 0
            and ag_lines == ["PASS agy-lead A"]
            and r_cx.returncode == 0
            and cx_lines == ["PASS codex-lead A"]
        )
        case(
            "P04 세 프리셋 preset_check.py 종료 0 · 조합별 PASS 줄 정확히 출력",
            p04_ok,
            f"cl={cl_lines}({r_cl.returncode}) ag={ag_lines}({r_ag.returncode}) cx={cx_lines}({r_cx.returncode})",
        )

        # P05: bad-impl & bad-family — WO-H212: 구현자↔독립 품질 검토자 같은 계열은 막지 않고 WARN 만
        # (roles.py 는 설정을 쓰므로 main fixture 스냅샷(P14)을 지키려고 별도 저장소에서 돌린다)
        r_bi = run_preset_check(repo, "bad-impl")
        r_bf = run_preset_check(repo, "bad-family")
        repo_p05 = make_repo(base, "repo_p05")
        shutil.copytree(presets_dir / "bad-impl", repo_p05 / "templates" / "roles" / "bad-impl")
        r_roles_bi = run_roles(repo_p05, "--preset", "bad-impl", "--slice", "S1")
        p05_ok = (
            r_bi.returncode == 0
            and [ln.strip() for ln in r_bi.stdout.splitlines() if ln.strip()]
            == ["WARN separation-advisory bad-impl A implementer(agy) adversary(agy) google", "PASS bad-impl A"]
            and r_bf.returncode == 0
            and [ln.strip() for ln in r_bf.stdout.splitlines() if ln.strip()]
            == ["WARN separation-advisory bad-family A implementer(agy) adversary(gemini2) google", "PASS bad-family A"]
            and r_roles_bi.returncode == 0
        )
        case(
            "P05 구현=검토 계열(동일 이름 bad-impl · 상이 이름 동일 계열 bad-family) WARN · 종료 0, roles.py 적용 허용 (WO-H212)",
            p05_ok,
            f"bi={r_bi.stdout} bf={r_bf.stdout} roles={r_roles_bi.returncode}:{r_roles_bi.stderr[-200:]}",
        )

        # P06: bad-combo
        r_bc_all = run_preset_check(repo, "bad-combo")
        r_bc_a = run_preset_check(repo, "bad-combo", "--combo", "A")
        p06_ok = (
            r_bc_all.returncode == 0
            and [ln.strip() for ln in r_bc_all.stdout.splitlines() if ln.strip()]
            == ["PASS bad-combo A", "WARN separation-advisory bad-combo X implementer(codex) adversary(codex) openai",
                "PASS bad-combo X"]
            and r_bc_a.returncode == 0
            and [ln.strip() for ln in r_bc_a.stdout.splitlines() if ln.strip()] == ["PASS bad-combo A"]
        )
        case(
            "P06 bad-combo 전체 실행 종료 0(A PASS + X WARN · PASS, WO-H212) · --combo A 단독 종료 0",
            p06_ok,
            f"all={r_bc_all.stdout} a={r_bc_a.stdout}",
        )

        # P07: spec-eq-impl (preset_check in main repo, roles.py in separate repo to keep mainrepo snapshot pure)
        r_sei = run_preset_check(repo, "spec-eq-impl")
        repo_p07 = make_repo(base, "repo_p07")
        shutil.copytree(presets_dir / "spec-eq-impl", repo_p07 / "templates" / "roles" / "spec-eq-impl")
        r_roles_sei = run_roles(repo_p07, "--preset", "spec-eq-impl", "--slice", "S1")
        case(
            "P07 명세·테스트 = 구현 계열(spec-eq-impl) preset_check 및 roles.py 종료 0",
            r_sei.returncode == 0 and r_roles_sei.returncode == 0,
            f"pc={r_sei.returncode}:{r_sei.stdout} roles={r_roles_sei.returncode}:{r_roles_sei.stderr}",
        )

        # P08: claude-lead --unavailable agy (and duplicate agy,agy)
        r_p08 = run_preset_check(repo, "claude-lead", "--unavailable", "agy")
        r_p08_dup = run_preset_check(repo, "claude-lead", "--unavailable", "agy,agy")
        want_p08 = [
            "SUBSTITUTE implementer agy claude",
            "SUBSTITUTE doc_auditor agy codex",
            "PASS claude-lead A substituted",
        ]
        got_p08 = [ln.strip() for ln in r_p08.stdout.splitlines() if ln.strip()]
        got_p08_dup = [ln.strip() for ln in r_p08_dup.stdout.splitlines() if ln.strip()]
        case(
            "P08 claude-lead --unavailable agy 대체 성공 및 중복 토큰 동일 동작",
            r_p08.returncode == 0 and got_p08 == want_p08 and r_p08_dup.returncode == 0 and got_p08_dup == want_p08,
            f"got={got_p08} dup={got_p08_dup}",
        )

        # P09: synthetic combo-b --combo B --unavailable codex -> HW-19: test_author=agy, mutation_auditor fallback=claude (WO-H223)
        r_p09 = run_preset_check(repo, "combo-b", "--combo", "B", "--unavailable", "codex")
        got_p09 = [ln.strip() for ln in r_p09.stdout.splitlines() if ln.strip()]
        want_p09 = [
            "SUBSTITUTE adversary codex claude",
            "SUBSTITUTE mutation_auditor codex claude",
            "SUBSTITUTE doc_auditor codex claude",
            "WARN separation-advisory combo-b B implementer(claude) adversary(claude) anthropic",
            "PASS combo-b B substituted",
        ]
        case(
            "P09 combo-b --combo B --unavailable codex 단순 대체 통과 · substituted (implementer↔adversary WARN)",
            r_p09.returncode == 0 and got_p09 == want_p09,
            f"rc={r_p09.returncode} out={got_p09}",
        )

        # P10: agy-lead --unavailable agy & pref-order --unavailable agy -> prefers claude first
        r_p10 = run_preset_check(repo, "agy-lead", "--unavailable", "agy")
        r_p10_pref = run_preset_check(repo, "pref-order", "--unavailable", "agy")
        got_p10 = [ln.strip() for ln in r_p10.stdout.splitlines() if ln.strip()]
        got_p10_pref = [ln.strip() for ln in r_p10_pref.stdout.splitlines() if ln.strip()]
        want_p10 = [
            "SUBSTITUTE spec_author agy claude",
            "SUBSTITUTE test_author agy claude",
            "SUBSTITUTE implementer agy claude",
            "PASS agy-lead A substituted",
        ]
        want_p10_pref = [
            "SUBSTITUTE spec_author agy claude",
            "SUBSTITUTE test_author agy claude",
            "SUBSTITUTE implementer agy claude",
            "PASS pref-order A substituted",
        ]
        case(
            "P10 agy-lead 및 pref-order --unavailable agy 선호 순(claude 우선) 대체",
            r_p10.returncode == 0
            and got_p10 == want_p10
            and r_p10_pref.returncode == 0
            and got_p10_pref == want_p10_pref,
            f"rc={r_p10.returncode} out={got_p10} pref={got_p10_pref}",
        )

        # P11: codex-lead --unavailable claude
        r_p11 = run_preset_check(repo, "codex-lead", "--unavailable", "claude")
        got_p11 = [ln.strip() for ln in r_p11.stdout.splitlines() if ln.strip()]
        # HD-127 + WO-H194: 단순 대체(adversary=codex)는 테스트 작성자(codex)와 겹쳐 깨진다.
        # WO-H212: 구현자↔검토자는 권장 쌍이라 implementer 를 옮기지 않는다 — claude 가 맡던 두 역할만 바뀌는 최소 재배정 + WARN
        want_p11 = [
            "SUBSTITUTE adversary claude agy",
            "SUBSTITUTE mutation_auditor claude agy",
            "WARN separation-advisory codex-lead A implementer(agy) adversary(agy) google",
            "PASS codex-lead A reassigned",
        ]
        case(
            "P11 codex-lead --unavailable claude → 재배정(빠진 역할만 이동, implementer 유지 + WARN) 통과 · reassigned",
            r_p11.returncode == 0 and got_p11 == want_p11,
            f"rc={r_p11.returncode} out={got_p11}",
        )

        # P17 (WO-H194 · HW-19): agy-lead --unavailable codex (A), 한 계열 뿐 → STOP separation, 결정성
        r_p17a = run_preset_check(repo, "agy-lead", "--unavailable", "codex")
        r_p17c = run_preset_check(repo, "one-fam", "--unavailable", "agy,codex")
        r_p17d = run_preset_check(repo, "one-fam", "--unavailable", "agy,codex")
        got_p17a = [ln.strip() for ln in r_p17a.stdout.splitlines() if ln.strip()]
        got_p17c = [ln.strip() for ln in r_p17c.stdout.splitlines() if ln.strip()]
        want_p17a = [
            "SUBSTITUTE adversary codex claude",
            "SUBSTITUTE mutation_auditor codex claude",
            "SUBSTITUTE doc_auditor codex claude",
            "PASS agy-lead A substituted",
        ]
        r_p11_again = run_preset_check(repo, "codex-lead", "--unavailable", "claude")
        r_p17a_again = run_preset_check(repo, "agy-lead", "--unavailable", "codex")
        case(
            "P17 agy-lead --unavailable codex (A) 대체 통과 · 한 계열뿐이면 STOP separation · 반복 실행 동일",
            r_p17a.returncode == 0
            and got_p17a == want_p17a
            and r_p17c.returncode == 3
            and got_p17c == ["STOP separation one-fam A"]
            and r_p17d.stdout == r_p17c.stdout
            and r_p11_again.stdout == r_p11.stdout
            and r_p17a_again.stdout == r_p17a.stdout,
            f"a={got_p17a} c={r_p17c.returncode}:{got_p17c}",
        )

        # P18 (WO-H194 리뷰 r1): 계열 미상 에이전트는 새 후보로 끌어오지 않고, 프로젝트 agents.toml 에만 등록된 원래 배정 · fallback 후보는 유지
        repo_p18 = make_repo(base, "repo_p18")
        (repo_p18 / "config" / "agents.toml").write_text(
            '[agents.external]\nfamily = "H"\n', encoding="utf-8"
        )
        def write_p18_preset(name: str, extra_agent: str, who: str) -> None:
            d = repo_p18 / "templates" / "roles" / name
            d.mkdir(parents=True)
            (d / "preset.toml").write_text(
                '[agents.a]\nfamily = "F"\n\n[agents.down]\nfamily = "G"\n\n' + extra_agent
                + f'[assign]\ntest_author = "{who}"\nimplementer = "{who}"\nadversary = "down"\n\n'
                + f'[fallback]\nadversary = ["{who}"]\n',
                encoding="utf-8",
            )
        write_p18_preset("mystery", '[agents.mystery]\nnote = "no family"\n\n', "a")
        write_p18_preset("ext-only", "", "external")
        r_p18a = run_preset_check(repo_p18, "mystery", "--unavailable", "down")
        r_p18b = run_preset_check(repo_p18, "ext-only", "--unavailable", "down")
        got_p18a = [ln.strip() for ln in r_p18a.stdout.splitlines() if ln.strip()]
        got_p18b = [ln.strip() for ln in r_p18b.stdout.splitlines() if ln.strip()]
        case(
            "P18 계열 미상 에이전트로 재배정하지 않음 · agents.toml 전용 원래 배정(external)은 재배정에서 유지",
            r_p18a.returncode == 3
            and got_p18a == ["STOP separation mystery A"]
            and r_p18b.returncode == 0
            and got_p18b == ["SUBSTITUTE adversary down a", "PASS ext-only A reassigned"],
            f"a={r_p18a.returncode}:{got_p18a} b={r_p18b.returncode}:{got_p18b}",
        )

        # P12: no-fb --unavailable codex & claude-lead --unavailable agy,codex
        r_p12a = run_preset_check(repo, "no-fb", "--unavailable", "codex")
        r_p12b = run_preset_check(repo, "claude-lead", "--unavailable", "agy,codex")
        got_p12a = [ln.strip() for ln in r_p12a.stdout.splitlines() if ln.strip()]
        got_p12b = [ln.strip() for ln in r_p12b.stdout.splitlines() if ln.strip()]
        want_p12a = [
            "STOP no-fallback adversary codex",
            "STOP no-fallback mutation_auditor codex",
        ]
        want_p12b = [
            "STOP no-fallback mutation_auditor codex",
            "STOP no-fallback doc_auditor agy",
        ]
        case(
            "P12 대체 후보 없음 → 종료 3 · STOP no-fallback (STOP separation 없음)",
            r_p12a.returncode == 3
            and got_p12a == want_p12a
            and r_p12b.returncode == 3
            and got_p12b == want_p12b,
            f"12a={r_p12a.returncode}:{got_p12a} 12b={r_p12b.returncode}:{got_p12b}",
        )

        # P13: invalid inputs / schema errors -> exit 2, no PASS/FAIL/STOP in stdout
        repo_bad_pairs = make_repo(base, "repo_bad_pairs")
        p_bp_roles = repo_bad_pairs / "config" / "roles.toml"
        p_bp_roles.write_text(
            p_bp_roles.read_text(encoding="utf-8").replace(
                '["implementer", "reviewer"]', '"bad-pair"'
            ),
            encoding="utf-8",
        )
        err_calls = [
            (repo, ("nope",)),
            (repo, ("claude-lead", "--combo", "Z")),
            (repo, ("claude-lead", "--unavailable", "gpt")),
            (repo, ("claude-lead", "--unavailable", "agy,,codex")),
            (repo, ("bad-fb",)),
            (repo, ("bad-assign",)),
            (repo, ("bad-docs",)),
            (repo, ("bad-agents",)),
            (repo, ("bad-combo-name",)),
            (repo_bad_pairs, ("claude-lead",)),
        ]
        p13_ok = True
        p13_det: list[str] = []
        for target_repo, args in err_calls:
            res = run_preset_check(target_repo, *args)
            has_verdict = any(tok in res.stdout for tok in ("PASS", "FAIL", "STOP"))
            if res.returncode != 2 or has_verdict or not res.stderr.strip():
                p13_ok = False
                p13_det.append(f"{args}->rc={res.returncode},out={res.stdout!r},err={res.stderr!r}")
        case("P13 잘못된 인자 · 스키마 오류 10종 모두 종료 2 · stdout 판정 줄 없음", p13_ok, "; ".join(p13_det))

        # P14: repo snapshot identical after P04 ~ P13
        snap_after = snapshot_repo(repo)
        case(
            "P14 P04 ~ P13 실행 전후 fixture 모든 파일 경로·바이트 불변",
            snap_before == snap_after,
            f"before={len(snap_before)} after={len(snap_after)}",
        )

        # P15: roles.py --preset <p> --slice S<n> followed by check_assignments.py on isolated fixtures
        p15_ok = True
        p15_det: list[str] = []
        for idx, pname in enumerate(("claude-lead", "agy-lead", "codex-lead"), start=1):
            repo_p15 = make_repo(base, f"repo_p15_{pname}")
            r_apply = run_roles(repo_p15, "--preset", pname, "--slice", f"S{idx}")
            snap_ga_before = snapshot_repo(repo_p15)
            r_ga = run_check_assignments(repo_p15)
            snap_ga_after = snapshot_repo(repo_p15)
            if pname == "agy-lead":
                # WO-H190: agy-lead 전용 사례(A03)를 합침 — 적용 뒤 기록된 배정이 프리셋 [assign] 그대로
                import tomllib as _tl
                _want = {"spec_author": "agy", "test_author": "agy", "implementer": "agy", "adversary": "codex", "mutation_auditor": "codex"}
                try:
                    _got = _tl.loads((repo_p15 / "config" / "assignments.toml").read_text(encoding="utf-8")).get("slice", {}).get(f"S{idx}", {})
                    if any(_got.get(k) != v for k, v in _want.items()) or (set(_got) - {"status", "reason"}) != set(_want):
                        p15_ok = False
                        p15_det.append(f"agy-lead 배정 불일치: {_got}")
                except Exception as _ex:
                    p15_ok = False
                    p15_det.append(f"agy-lead 배정 읽기 실패: {_ex}")
            if r_apply.returncode != 0 or r_ga.returncode != 0 or snap_ga_before != snap_ga_after:
                p15_ok = False
                p15_det.append(f"{pname}: apply={r_apply.returncode}, ga={r_ga.returncode}({r_ga.stdout}{r_ga.stderr})")
        case("P15 세 프리셋 독립 fixture 별 roles.py 적용 후 check_assignments.py 모두 종료 0 · 무변경", p15_ok, "; ".join(p15_det))

        # P16: preset docs verification
        doc_targets = [
            ("claude-lead", ROOT / "templates" / "roles" / "claude-lead" / "CLAUDE.md"),
            ("agy-lead", ROOT / "templates" / "roles" / "agy-lead" / "AGENTS.md"),
            ("codex-lead", ROOT / "templates" / "roles" / "codex-lead" / "AGENTS.md"),
        ]
        p16_ok = True
        p16_det: list[str] = []
        for pname, dpath in doc_targets:
            ok, msg = check_doc_file(dpath, pname)
            if not ok:
                p16_ok = False
                p16_det.append(f"{pname}: {msg}")
        case("P16 세 프리셋 문서 분리 규칙 · 프리셋 v2 절 표 3행 · 등급 기준 · 구버전 문구 미잔존 검증", p16_ok, "; ".join(p16_det))

    finally:
        shutil.rmtree(base, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    for name, ok, detail in results:
        print(f"{'OK ' if ok else 'BAD'} {name}" + (f"  — {detail}" if detail and not ok else ""))
    print(f"\n{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
