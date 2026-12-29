"""WO-H216 묶음 B Red 사례: HW-19(프리셋 맥락 분리 · A-sonnet 제거 · fallback · HG-4) · HW-25(review_route 슬라이스당 1회 경고).

사용: python harness/selftest/check_h216_preset_route_cases.py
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness_fixture import copy_default_config  # noqa: E402


def load_toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def init_git(repo: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@local"], cwd=repo, check=True)


def cases_hw19(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    agy = load_toml(ROOT / "templates/roles/agy-lead/preset.toml")
    cl = load_toml(ROOT / "templates/roles/claude-lead/preset.toml")
    cx = load_toml(ROOT / "templates/roles/codex-lead/preset.toml")

    rows.append((
        "B1-01 HW-19/H223 agy-lead spec_author·test_author=agy, A-sonnet · B 제거",
        agy.get("assign", {}).get("spec_author") == "agy"
        and agy.get("assign", {}).get("test_author") == "agy"
        and "A-sonnet" not in (agy.get("combos") or {})
        and "B" not in (agy.get("combos") or {}),
        f"assign={agy.get('assign')} combos={agy.get('combos')}",
    ))
    rows.append((
        "B1-02 HW-19 3개 프리셋 모두 배정한 역할([assign] · [docs])마다 [fallback] 이 있음",
        all(
            bool(doc.get("fallback", {}).get(k))
            for doc in (agy, cl, cx)
            for k in {**doc.get("assign", {}), **doc.get("docs", {})}
        ),
        f"agy={agy.get('fallback')} cl={cl.get('fallback')} cx={cx.get('fallback')}",
    ))

    repo = base / "pc"
    repo.mkdir()
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM", "selftest"))
    copy_default_config(repo / "config")
    shutil.copytree(ROOT / "templates/roles", repo / "templates/roles")

    # agy-lead --unavailable claude → STOP 없이 PASS
    r1 = subprocess.run(
        [PY, "harness/preset_check.py", "agy-lead", "--unavailable", "claude"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "B1-03 HW-19 agy-lead --unavailable claude → 종료 0 · PASS (STOP 아님)",
        r1.returncode == 0 and "PASS agy-lead A" in r1.stdout and "STOP" not in r1.stdout,
        f"rc={r1.returncode} out={r1.stdout} err={r1.stderr}",
    ))

    # HG-4: --unavailable 반복 인자 허용
    r2 = subprocess.run(
        [PY, "harness/preset_check.py", "claude-lead", "--unavailable", "agy", "--unavailable", "codex"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    r3 = subprocess.run(
        [PY, "harness/preset_check.py", "claude-lead", "--unavailable", "agy,codex"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "B1-04 HG-4 --unavailable 반복 지정 == 쉼표 구분 결과 동일",
        r2.returncode == r3.returncode == 3 and r2.stdout == r3.stdout,
        f"rc2={r2.returncode} rc3={r3.returncode} o2={r2.stdout!r} o3={r3.stdout!r} e2={r2.stderr!r}",
    ))

    # claude-lead --unavailable claude → fallback(agy/codex)으로 PASS
    r4 = subprocess.run(
        [PY, "harness/preset_check.py", "claude-lead", "--unavailable", "claude"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    rows.append((
        "B1-05 HW-19 claude-lead --unavailable claude → fallback 으로 종료 0 · PASS",
        r4.returncode == 0 and "PASS claude-lead A" in r4.stdout,
        f"rc={r4.returncode} out={r4.stdout} err={r4.stderr}",
    ))
    return rows


def cases_hw25(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = base / "hw25"
    repo.mkdir()
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM", "selftest"))
    (repo / "config").mkdir()
    (repo / "reports").mkdir()
    (repo / "config/roles.toml").write_text(
        '[roles.test_author]\nallow=["tests/**"]\ndeny=[]\n'
        '[roles.implementer]\nallow=["src/**"]\ndeny=[]\n'
        '[roles.adversary]\nallow=["reports/**"]\ndeny=[]\n'
        '[separation]\npairs=[]\n'
        'advisory_pairs=[["test_author","adversary"],["implementer","adversary"]]\n'
        'session_pairs=[]\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "config/agents.toml").write_text(
        '[agents.claude]\nfamily="anthropic"\n'
        '[agents.codex]\nfamily="openai"\n'
        '[agents.agy]\nfamily="google"\n',
        encoding="utf-8",
        newline="\n",
    )
    # 배정표는 adversary=codex 이지만 실제 review_route="remote"
    (repo / "config/assignments.toml").write_text(
        '[slice.WO-25]\nstatus="open"\nreview_route="remote"\n'
        'test_author="claude"\nimplementer="agy"\nadversary="codex"\n',
        encoding="utf-8",
        newline="\n",
    )
    init_git(repo)
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)

    ev_path = repo / "reports/events.jsonl"
    # 1차: review_route 메타 키 허용 + 실제 review_run(claude, route=remote) → 1회 경고 · 원장 기록
    rm1 = subprocess.run(
        [PY, "harness/mark.py", "review", "claude", "--wo", "WO-25", "--round", "1", "--defects", "0", "--role", "adversary", "--route", "remote"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    evs1 = [json.loads(l) for l in ev_path.read_text(encoding="utf-8").splitlines() if l.strip()] if ev_path.is_file() else []
    sep1 = [e for e in evs1 if e.get("kind") == "separation_warning" and e.get("wo") == "WO-25"]
    rows.append((
        "B2-01 HW-25 mark.py review --route remote (실제 claude == test_author claude) → 최초 1회 경고 · separation_warning 기록",
        rm1.returncode == 0 and len(sep1) == 1 and sep1[0].get("review_route") == "remote" and bool(rm1.stderr.strip()),
        f"rc={rm1.returncode} sep={sep1} err={rm1.stderr}",
    ))

    # 2차: 같은 WO · 같은 검토자 2회차 → 중복 경고 출력 없음, 원장도 1건 유지
    rm2 = subprocess.run(
        [PY, "harness/mark.py", "review", "claude", "--wo", "WO-25", "--round", "2", "--defects", "0", "--role", "adversary", "--route", "remote"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    evs2 = [json.loads(l) for l in ev_path.read_text(encoding="utf-8").splitlines() if l.strip()] if ev_path.is_file() else []
    sep2 = [e for e in evs2 if e.get("kind") == "separation_warning" and e.get("wo") == "WO-25"]
    rows.append((
        "B2-02 HW-25 2회차 review --route remote → 중복 경고 억제 · 원장 1건 유지",
        rm2.returncode == 0 and len(sep2) == 1 and sep2 == sep1 and rm1.stderr.strip() not in rm2.stderr,
        f"rc={rm2.returncode} sep={sep2} err={rm2.stderr}",
    ))

    # check_assignments.py: review_route META_KEY 허용 + 이미 원장 기록된 경고 억제
    rg1 = subprocess.run(
        [PY, "harness/check_assignments.py"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    out1 = json.loads(rg1.stdout) if rg1.stdout.strip() else {}
    rows.append((
        "B2-03 HW-25 check_assignments.py: review_route 메타 키 허용 · 원장 기록된 경고 재출력 억제",
        rg1.returncode == 0 and out1.get("violations") == [] and out1.get("warnings") == [],
        f"rc={rg1.returncode} out={out1} err={rg1.stderr}",
    ))

    # 구형 검토 경로가 있는 원장과 배정표를 읽어도 새 경고는 현재 이름으로 한 번만 남긴다.
    sys.path.insert(0, str(ROOT / "harness"))
    from events import LEGACY_REVIEW_ROUTE

    config = repo / "config/assignments.toml"
    config.write_text(config.read_text(encoding="utf-8").replace('"remote"', f'"{LEGACY_REVIEW_ROUTE}"'),
                      encoding="utf-8", newline="\n")
    original = {"ts": "2026-12-21T00:00:00Z", "kind": "review_run", "wo": "WO-25", "reviewer": "claude",
                "reviewer_role": "adversary", "review_route": LEGACY_REVIEW_ROUTE}
    ev_path.write_text(json.dumps(original) + "\n", encoding="utf-8", newline="\n")
    rg2 = subprocess.run([PY, "harness/check_assignments.py"], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
    rg3 = subprocess.run([PY, "harness/check_assignments.py"], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
    o2 = json.loads(rg2.stdout) if rg2.stdout.strip() else {}
    o3 = json.loads(rg3.stdout) if rg3.stdout.strip() else {}
    events = [json.loads(line) for line in ev_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    reviews = [e for e in events if e.get("kind") == "review_run" and e.get("wo") == "WO-25"]
    routes = [e.get("review_route") for e in events if e.get("kind") == "separation_warning" and e.get("slice") == "WO-25"]
    rows.append((
        "B2-04 HW-25 check_assignments.py: review_route 슬라이스 최초 1회 경고 → 다음 실행 억제",
        rg2.returncode == 0 and len(o2.get("warnings") or []) == 1 and rg3.returncode == 0 and (o3.get("warnings") or []) == []
        and reviews == [original] and routes == ["remote"],
        f"routes={routes} o2={o2} o3={o3} err2={rg2.stderr} err3={rg3.stderr}",
    ))
    return rows


def main() -> int:
    rows: list[tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory(prefix="h216-b-") as td:
        base = Path(td)
        rows += cases_hw19(base)
        rows += cases_hw25(base)
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(f"{'OK ' if ok else 'BAD'} {name}" + ("" if ok else f"  — {detail[:320]}"))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
