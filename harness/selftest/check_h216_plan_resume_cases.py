"""WO-H216 묶음 D Red 사례: HW-22(slice_graph plan 자동 도출/미선언) · HW-23(resume 재발급 태그/S#) · HW-19/20 리드 문서.

사용: python harness/selftest/check_h216_plan_resume_cases.py
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def init_git(repo: Path) -> None:
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@local")


def make_repo(base: Path, name: str) -> Path:
    repo = base / name
    repo.mkdir(parents=True)
    shutil.copytree(ROOT / "harness", repo / "harness", ignore=shutil.ignore_patterns("__pycache__", "UPSTREAM", "selftest"))
    (repo / "config").mkdir()
    (repo / "reports").mkdir()
    init_git(repo)
    return repo


def cases_hw22(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = make_repo(base, "hw22")
    (repo / ".gitignore").write_text("reports/\n__pycache__/\n", encoding="utf-8")
    (repo / "config/gates.toml").write_text('[harness]\nadapter = "python"\nclosed_tag = "{compact}-closed"\n', encoding="utf-8")
    (repo / "config/slices.toml").write_text(
        '[slice.WO-01]\ntitle = "a"\nfiles = ["src/a.py"]\ndepends = []\n\n'
        '[slice.WO-02]\ntitle = "b"\nfiles = ["src/b.py"]\ndepends = ["WO-01"]\n',
        encoding="utf-8", newline="\n",
    )
    (repo / "docs").mkdir()
    (repo / "docs/PRODUCT.md").write_text(
        "# Product\n\n| 슬라이스 ID | 기능 | 기대는 것 | 상태 |\n|:---|:---|:---|:---|\n"
        "| WO-01 | a | 없음 | 완료 |\n"
        "| WO-03 | c | WO-01 | 예정 |\n",
        encoding="utf-8", newline="\n",
    )
    (repo / "work_orders").mkdir()
    (repo / "work_orders/WO-04.md").write_text("# WO-04\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    git(repo, "tag", "-a", "wo01-closed", "-m", "done1")

    r_auto = subprocess.run([PY, "harness/slice_graph.py", "plan", "--json"], cwd=repo, capture_output=True, text=True, encoding="utf-8")
    d_auto = json.loads(r_auto.stdout) if r_auto.returncode == 0 else {}
    r_txt = subprocess.run([PY, "harness/slice_graph.py", "plan"], cwd=repo, capture_output=True, text=True, encoding="utf-8")
    rows.append((
        "D1-01 HW-22 plan --done 미지정 → wo01-closed 자동 도출 · WO-02 준비 · undeclared(WO-03, WO-04)",
        r_auto.returncode == 0
        and "WO-01" in (d_auto.get("done") or [])
        and "WO-02" in (d_auto.get("ready") or [])
        and "WO-01" not in (d_auto.get("ready") or [])
        and set(d_auto.get("undeclared") or []) == {"WO-03", "WO-04"}
        and "미선언(2):" in r_txt.stdout,
        f"d={d_auto} txt={r_txt.stdout}",
    ))

    # --done "" 명시 시 태그 자동 도출을 덮어쓰고 빈 완료 목록 사용
    r_ovr = subprocess.run([PY, "harness/slice_graph.py", "plan", "--done", "", "--json"], cwd=repo, capture_output=True, text=True, encoding="utf-8")
    d_ovr = json.loads(r_ovr.stdout) if r_ovr.returncode == 0 else {}
    rows.append((
        "D1-02 HW-22 plan --done '' 명시 → 빈 완료 목록(WO-01 준비됨)",
        r_ovr.returncode == 0 and (d_ovr.get("done") or []) == [] and "WO-01" in (d_ovr.get("ready") or []),
        f"d={d_ovr}",
    ))
    return rows


def cases_hw23(base: Path) -> list[tuple[str, bool, str]]:
    rows: list[tuple[str, bool, str]] = []
    repo = make_repo(base, "hw23")
    (repo / ".gitignore").write_text("reports/\n__pycache__/\n", encoding="utf-8")
    (repo / "config/gates.toml").write_text('[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\nclosed_tag = "{compact}-closed"\n', encoding="utf-8")
    (repo / "config/slices.toml").write_text(
        '[slice.WO-01]\ntitle = "a"\nfiles = ["src/a.py"]\ndepends = []\n\n'
        '[slice.WO-02]\ntitle = "b"\nfiles = ["src/b.py"]\ndepends = ["WO-01"]\n',
        encoding="utf-8", newline="\n",
    )
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    # wo01-base 가 없고 재발급 태그 wo01-base-2 만 원장에 기록된 상태 → continue(WO-01)
    git(repo, "tag", "-a", "wo01-base-2", "-m", "reissued")
    (repo / "reports/events.jsonl").write_text(
        json.dumps({"ts": "2026-12-21T00:00:00Z", "kind": "base_tag", "wo": "WO-01", "tag": "wo01-base-2", "sha": git(repo, "rev-parse", "HEAD")}) + "\n",
        encoding="utf-8", newline="\n",
    )
    r1 = subprocess.run([PY, "harness/resume.py", "--json"], cwd=repo, capture_output=True, text=True, encoding="utf-8")
    d1 = json.loads(r1.stdout) if r1.stdout.strip() else {}
    rows.append((
        "D2-01 HW-23 resume.py: 재발급 기준 태그(base_tag wo01-base-2) 조회 → continue WO-01",
        r1.returncode == 0 and d1.get("decision") == "resume" and d1.get("kind") == "continue" and d1.get("target") == "WO-01",
        f"rc={r1.returncode} d={d1} err={r1.stderr}",
    ))

    # PRODUCT.md S1 / S2 판독 (S1 완료 + S2 depends S1 → declare S2)
    repo2 = make_repo(base, "hw23_s")
    (repo2 / ".gitignore").write_text("reports/\n__pycache__/\n", encoding="utf-8")
    (repo2 / "config/gates.toml").write_text('[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\nclosed_tag = "{compact}-closed"\n', encoding="utf-8")
    (repo2 / "config/slices.toml").write_text("# empty\n", encoding="utf-8")
    (repo2 / "docs").mkdir()
    (repo2 / "docs/PRODUCT.md").write_text(
        "# Product\n\n| 순서 | 슬라이스 ID | 기능 | 기대는 것 | 상태 |\n|:---|:---|:---|:---|:---|\n"
        "| 0 | Phase 0 | ui | 없음 | 초안 완료 |\n"
        "| 1 | S1 | 도메인 | INV-G1 | 예정 |\n"
        "| 2 | S2 | 저장소 | S1, INV-G4 | 예정 |\n",
        encoding="utf-8", newline="\n",
    )
    git(repo2, "add", ".")
    git(repo2, "commit", "-qm", "init")
    r2 = subprocess.run([PY, "harness/resume.py", "--json"], cwd=repo2, capture_output=True, text=True, encoding="utf-8")
    d2 = json.loads(r2.stdout) if r2.stdout.strip() else {}
    rows.append((
        "D2-02 HW-23 resume.py: PRODUCT.md S1 판독(Phase 0 · INV-G1 무시) → declare S1",
        r2.returncode == 0 and d2.get("target") == "S1" and d2.get("kind") == "declare",
        f"rc={r2.returncode} d={d2} err={r2.stderr}",
    ))
    git(repo2, "tag", "-a", "s1-closed", "-m", "s1")
    r3 = subprocess.run([PY, "harness/resume.py", "--json"], cwd=repo2, capture_output=True, text=True, encoding="utf-8")
    d3 = json.loads(r3.stdout) if r3.stdout.strip() else {}
    rows.append((
        "D2-03 HW-23 resume.py: s1-closed 뒤 S2(기대는 것 S1, INV-G4) → declare S2",
        r3.returncode == 0 and d3.get("target") == "S2" and d3.get("kind") == "declare",
        f"rc={r3.returncode} d={d3} err={r3.stderr}",
    ))

    # F4: 소비 저장소처럼 slices.toml 은 WO-## 만 선언하고 PRODUCT.md 는 S1 · S2 제품 단위 행만 있을 때
    repo3 = make_repo(base, "hw23_f4_wo_only")
    (repo3 / ".gitignore").write_text("reports/\n__pycache__/\n", encoding="utf-8")
    (repo3 / "config/gates.toml").write_text('[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\nclosed_tag = "{compact}-closed"\n', encoding="utf-8")
    (repo3 / "config/slices.toml").write_text(
        '[slice.WO-01]\ntitle = "a"\nfiles = ["src/a.py"]\ndepends = []\n\n'
        '[slice.WO-02]\ntitle = "b"\nfiles = ["src/b.py"]\ndepends = ["WO-01"]\n',
        encoding="utf-8", newline="\n",
    )
    (repo3 / "docs").mkdir()
    (repo3 / "docs/PRODUCT.md").write_text(
        "# Product\n\n| 순서 | 슬라이스 ID | 기능 | 기대는 것 | 상태 |\n|:---|:---|:---|:---|:---|\n"
        "| 1 | S1 | 도메인 | 없음 | 예정 |\n"
        "| 2 | S2 | 저장소 | S1 | 예정 |\n",
        encoding="utf-8", newline="\n",
    )
    git(repo3, "add", ".")
    git(repo3, "commit", "-qm", "init")
    git(repo3, "tag", "-a", "wo01-closed", "-m", "w1")
    git(repo3, "tag", "-a", "wo02-closed", "-m", "w2")
    r_f4_res = subprocess.run([PY, "harness/resume.py", "--json"], cwd=repo3, capture_output=True, text=True, encoding="utf-8")
    d_f4_res = json.loads(r_f4_res.stdout) if r_f4_res.stdout.strip() else {}
    r_f4_pl = subprocess.run([PY, "harness/slice_graph.py", "plan", "--json"], cwd=repo3, capture_output=True, text=True, encoding="utf-8")
    d_f4_pl = json.loads(r_f4_pl.stdout) if r_f4_pl.returncode == 0 else {}
    rows.append((
        "D2-04 (r2 F4) WO-## 전용 slices.toml + PRODUCT.md S1/S2 → resume=done · plan undeclared=[]",
        r_f4_res.returncode == 11
        and d_f4_res.get("decision") == "done"
        and (d_f4_pl.get("undeclared") or []) == [],
        f"resume rc={r_f4_res.returncode} d={d_f4_res} plan={d_f4_pl}",
    ))

    # D2-05 (r3 Rec 6): [slice.A] wo="WO-01" 별칭 + wo01-closed + PRODUCT.md S1 → resume=done · plan undeclared=[]
    repo4 = make_repo(base, "hw23_r3_alias")
    (repo4 / ".gitignore").write_text("reports/\n__pycache__/\n", encoding="utf-8")
    (repo4 / "config/gates.toml").write_text('[harness]\nadapter = "python"\nbase_tag = "{compact}-base"\nclosed_tag = "{compact}-closed"\n', encoding="utf-8")
    (repo4 / "config/slices.toml").write_text(
        '[slice.A]\ntitle = "a"\nwo = "WO-01"\nfiles = ["src/a.py"]\ndepends = []\n',
        encoding="utf-8", newline="\n",
    )
    (repo4 / "docs").mkdir()
    (repo4 / "docs/PRODUCT.md").write_text(
        "# Product\n\n| 순서 | 슬라이스 ID | 기능 | 기대는 것 | 상태 |\n|:---|:---|:---|:---|:---|\n"
        "| 1 | S1 | 도메인 | 없음 | 예정 |\n",
        encoding="utf-8", newline="\n",
    )
    git(repo4, "add", ".")
    git(repo4, "commit", "-qm", "init")
    git(repo4, "tag", "-a", "wo01-closed", "-m", "w1")
    r_al_res = subprocess.run([PY, "harness/resume.py", "--json"], cwd=repo4, capture_output=True, text=True, encoding="utf-8")
    d_al_res = json.loads(r_al_res.stdout) if r_al_res.stdout.strip() else {}
    r_al_pl = subprocess.run([PY, "harness/slice_graph.py", "plan", "--json"], cwd=repo4, capture_output=True, text=True, encoding="utf-8")
    d_al_pl = json.loads(r_al_pl.stdout) if r_al_pl.returncode == 0 else {}
    rows.append((
        "D2-05 (r3 Rec6) [slice.A] wo='WO-01' 별칭 + PRODUCT.md S1 → resume=done · plan undeclared=[]",
        r_al_res.returncode == 11
        and d_al_res.get("decision") == "done"
        and (d_al_pl.get("undeclared") or []) == [],
        f"resume rc={r_al_res.returncode} d={d_al_res} plan={d_al_pl}",
    ))
    return rows


def main() -> int:
    rows: list[tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory(prefix="h216-d-") as td:
        base = Path(td)
        rows += cases_hw22(base)
        rows += cases_hw23(base)
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(f"{'OK ' if ok else 'BAD'} {name}" + ("" if ok else f"  — {detail[:320]}"))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
