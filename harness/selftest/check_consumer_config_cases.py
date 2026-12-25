"""하네스 자기 검사: B1 소비 설정 selftest (WO-H147).

계약 및 명세: dev/PLAN-harness-reinforcement-20261105.md §8.1 B1
- 기본값과 다른 소비자 소유 config/roles.toml (예: LLT의 6쌍/7쌍 분리) 픽스처로 하네스 검사가 도는 사례 1종.
- 수용: P01을 되살린 변이(기본값 가정 코드)에서 이 사례가 실패하고 현행에서 통과.
- 실패 메시지는 "소비 설정 위반"으로 단정하지 않는다.

사용: python harness/selftest/check_consumer_config_cases.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# 소비자 소유 config/roles.toml 픽스처 (LLT 실측 7쌍 분리 설정)
CONSUMER_ROLES = """# 소비자 소유 config/roles.toml (기본 4쌍과 다른 7쌍 분리 및 8개 역할)
[roles.spec_author]
allow = ["specs/**", ".specify/feature.json", ".specify/workflows/runs/**", "reports/**"]
deny  = ["src/**", "tests/**", "harness/**", "adapters/**", "templates/**", "config/**", ".specify/memory/**",
         ".specify/templates/**", ".specify/presets/**", "pyproject.toml", ".github/**"]
lock_exempt = true

[roles.test_author]
allow = ["tests/**", "reports/**", "work_orders/**"]
deny  = ["src/**", "specs/**", ".specify/**", "harness/**", "adapters/**", "templates/**", "config/**",
         "pyproject.toml", "setup.cfg", ".github/**"]

[roles.implementer]
allow = ["src/**", "reports/**"]
deny  = [
  "tests/**",
  "specs/**",
  ".specify/**",
  "harness/**",
  "adapters/**",
  "templates/**",
  "config/**",
  "pyproject.toml",
  "setup.cfg",
  "conftest.py",
  "**/conftest.py",
  ".github/**",
  ".coveragerc",
  "**/.coveragerc",
]
review_required = []

[roles.mutation_auditor]
allow = ["reports/**"]
deny  = ["src/**", "tests/**", "specs/**", ".specify/**", "harness/**", "adapters/**", "templates/**", "config/**"]
lock_exempt = true

[roles.reviewer]
allow = ["reports/**"]
deny  = ["src/**", "tests/**", "specs/**", ".specify/**", "harness/**", "adapters/**", "templates/**", "config/**"]
lock_exempt = true

[roles.adversary]
allow = ["reports/**"]
deny  = ["src/**", "tests/**", "specs/**", ".specify/**", "harness/**", "adapters/**", "templates/**", "config/**"]
lock_exempt = true

[roles.doc_auditor]
allow = []
deny  = ["**"]
lock_exempt = true

[roles.doc_editor]
allow = ["docs/HANDOFF.md", "reports/**"]
deny  = ["src/**", "tests/**", "specs/**", ".specify/**", "harness/**", "adapters/**", "templates/**", "config/**",
         "pyproject.toml", ".github/**", "docs/PRODUCT.md", "docs/DEFAULTS.md"]
lock_exempt = true

[separation]
pairs = [
  ["test_author", "implementer"],
  ["spec_author", "implementer"],
  ["implementer", "reviewer"],
  ["implementer", "adversary"],
  ["test_author", "mutation_auditor"],
  ["test_author", "adversary"],
  ["doc_auditor", "doc_editor"],
]
"""

CONSUMER_AGENTS = """
[agents.claude]
family = "anthropic"

[agents.codex]
family = "openai"

[agents.agy]
family = "google"
"""

CONSUMER_GATES = """
[harness]
adapter = "python"
"""

# 7쌍 분리를 모두 준수한 정상 배정
CONSUMER_ASSIGN_OK = """
[slice.S1]
status = "open"
spec_author = "claude"
test_author = "codex"
implementer = "agy"
reviewer = "claude"
adversary = "claude"
mutation_auditor = "claude"
doc_auditor = "claude"
doc_editor = "agy"
"""

# 기본 4쌍은 지켰으나 소비자가 추가한 분리 쌍 ["test_author", "adversary"] 를 위반한 배정
CONSUMER_ASSIGN_VIOLATE_EXTRA = """
[slice.S1]
status = "open"
spec_author = "agy"
test_author = "codex"
implementer = "agy"
reviewer = "claude"
adversary = "claude"
mutation_auditor = "claude"
doc_auditor = "claude"
doc_editor = "agy"
"""


def make_consumer_repo() -> Path:
    """소비자 저장소 픽스처 생성 (생성 실패 시 임시 디렉터리 자동 정리, H147-I3)."""
    repo = Path(tempfile.mkdtemp(prefix="consumer-config-case-"))
    try:
        shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM"))
        cfg = repo / "config"
        cfg.mkdir()
        (cfg / "roles.toml").write_text(CONSUMER_ROLES, encoding="utf-8", newline="\n")
        (cfg / "agents.toml").write_text(CONSUMER_AGENTS, encoding="utf-8", newline="\n")
        (cfg / "gates.toml").write_text(CONSUMER_GATES, encoding="utf-8", newline="\n")
        (cfg / "assignments.toml").write_text(CONSUMER_ASSIGN_OK, encoding="utf-8", newline="\n")
        return repo
    except Exception:
        shutil.rmtree(repo, ignore_errors=True)
        raise


def run_ga(repo: Path, script_name: str = "check_assignments.py") -> tuple[int, list[str], str]:
    """하네스 배정 검사(check_assignments.py / GA) 실행."""
    p = subprocess.run(
        [sys.executable, f"harness/{script_name}"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    raw_output = f"{p.stdout}\n{p.stderr}"
    try:
        data = json.loads(p.stdout)
        return p.returncode, data.get("violations", []), raw_output
    except Exception:
        return p.returncode, [f"(JSON 파싱 불가) {raw_output}"], raw_output


def run_roles_validate(repo: Path) -> tuple[bool, list[str]]:
    """하네스 roles.py의 validate_roles_setup 검증 실행."""
    script = """
import sys, tomllib
from pathlib import Path
ROOT = Path(".").resolve()
sys.path.insert(0, str(ROOT / "harness"))
import roles

roles_data = tomllib.loads((ROOT / "config" / "roles.toml").read_text(encoding="utf-8"))
existing_agents = tomllib.loads((ROOT / "config" / "agents.toml").read_text(encoding="utf-8")).get("agents", {})
assigned_roles = {
    "spec_author": "claude",
    "test_author": "codex",
    "implementer": "agy",
    "reviewer": "claude",
    "adversary": "claude",
    "mutation_auditor": "claude",
    "doc_auditor": "claude",
    "doc_editor": "agy",
}
errs = roles.validate_roles_setup(
    roles_data=roles_data,
    existing_agents=existing_agents,
    existing_slices={},
    virtual_agents={},
    assigned_roles=assigned_roles,
    slice_id="S1",
)
import json
print(json.dumps(errs, ensure_ascii=False))
"""
    p = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if p.returncode != 0:
        return False, [f"실행 실패 (code {p.returncode}): {p.stderr}"]
    try:
        errs = json.loads(p.stdout)
        return len(errs) == 0, errs
    except Exception as e:
        return False, [f"파싱 실패: {e}, stdout={p.stdout}"]


def inject_p01_mutant(repo: Path) -> str:
    """실제 check_assignments.py 실행 경로에 P01 변이(기본값 4쌍 가정 코드)를 주입 (H147-I1).

    K1 P01(check_preset_v2_cases.py:298~345) 결함처럼 separation pairs 가 기본값 4쌍이어야
    한다고 가정한 코드가 실제 하네스 배정 검사에 주입되었을 때, 소비자 7쌍 설정에서
    단언 실패로 사멸(KILLED)되는지 검증하기 위한 변이 주입기.
    """
    orig_script = repo / "harness" / "check_assignments.py"
    mutant_script_name = "check_assignments_p01_mutant.py"
    mutant_script = repo / "harness" / mutant_script_name

    code = orig_script.read_text(encoding="utf-8")
    target = 'violations: list[str] = []'
    mutant_injection = (
        'violations: list[str] = []\n'
        '    # P01 결함 주입 (기본값 4쌍 가정 코드)\n'
        '    if len(pairs) != 4:\n'
        '        violations.append(f"[기본값가정] roles.toml 분리 쌍 {len(pairs)} != 4")\n'
    )
    if target not in code:
        raise RuntimeError("P01 변이 주입 대상 위치를 찾을 수 없음")
    mutant_script.write_text(code.replace(target, mutant_injection, 1), encoding="utf-8")
    return mutant_script_name


def main() -> int:
    results: list[tuple[str, bool, str]] = []
    repo = make_consumer_repo()

    try:
        # 1. C01: 기본값과 다른 소비자 소유 7쌍 분리 설정에서 하네스 검사 정상 통과
        code_ok, v_ok, out_ok = run_ga(repo)
        c01_ok = code_ok == 0 and len(v_ok) == 0 and ("소비 설정 위반" not in out_ok)
        results.append((
            "C01 소비자 7쌍 분리 설정에서 check_assignments.py 정상 통과 (exit 0 · violations 0건 · '소비 설정 위반' 단정 없음)",
            c01_ok,
            f"code={code_ok}, violations={v_ok}, out={out_ok[:100]}",
        ))

        # 2. C02: 소비자가 추가한 분리 쌍 위반 시 정확한 [분리] 검출 (오탐 없는 정확히 1건, H147-I2)
        (repo / "config" / "assignments.toml").write_text(CONSUMER_ASSIGN_VIOLATE_EXTRA, encoding="utf-8", newline="\n")
        code_viol, v_viol, out_viol = run_ga(repo)
        # 기본값(5쌍)에 없는 소비자 전용 쌍만 단독 위반 — 소비자 설정을 무시하면 잡힌다 (WO-H192 검토 r1)
        expected_msg = "[분리] S1: spec_author(agy) 와 implementer(agy) 가 같은 계열 'google'"
        c02_ok = (
            code_viol == 1
            and len(v_viol) == 1
            and v_viol[0] == expected_msg
            and ("소비 설정 위반" not in out_viol)
        )
        results.append((
            "C02 소비자가 추가한 6번째/7번째 분리 제약 위반 시 오탐 없이 정확히 1건의 [분리] 검출 및 exit 1 ('소비 설정 위반' 단정 없음)",
            c02_ok,
            f"code={code_viol}, count={len(v_viol)}, violations={v_viol}, out={out_viol[:100]}",
        ))

        # 복원
        (repo / "config" / "assignments.toml").write_text(CONSUMER_ASSIGN_OK, encoding="utf-8", newline="\n")

        # 3. C03: 소비자 소유 roles.toml 에 대해 validate_roles_setup 검사 통과
        roles_ok, roles_errs = run_roles_validate(repo)
        c03_ok = roles_ok and ("소비 설정 위반" not in str(roles_errs))
        results.append((
            "C03 소비자 소유 roles.toml 7쌍 설정에 대해 roles.validate_roles_setup 유효성 검사 통과 (오류 0건)",
            c03_ok,
            f"roles_ok={roles_ok}, errs={roles_errs}",
        ))

        # 4. C04: 실제 check_assignments.py 경로 상의 P01 변이(기본값 4쌍 가정 코드) 사멸 증명 (H147-I1)
        mutant_name = inject_p01_mutant(repo)
        mut_code, mut_viol, mut_out = run_ga(repo, script_name=mutant_name)
        has_p01_fail = any("[기본값가정] roles.toml 분리 쌍 7 != 4" in x for x in mut_viol)
        c04_ok = c01_ok and (mut_code == 1) and has_p01_fail
        results.append((
            "C04 실제 검사 경로 상의 P01 변이(기본값 4쌍 가정 코드) 사멸 증명 (변이 실패 KILLED · 현행 통과 PASS)",
            c04_ok,
            f"mut_code={mut_code}, has_p01_fail={has_p01_fail}, mut_viol={mut_viol}, c01_ok={c01_ok}",
        ))

    finally:
        shutil.rmtree(repo, ignore_errors=True)

    failed = [r for r in results if not r[1]]
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n      {detail}"))
    print(f"\n{len(results) - len(failed)}/{len(results)} 통과")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
