"""자체 시험이 함께 쓰는 임시 프로젝트 도우미."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def make_project(base: Path, name: str) -> Path:
    proj = base / name
    shutil.copytree(ROOT / "harness", proj / "harness",
                    ignore=shutil.ignore_patterns("__pycache__", "selftest"))
    shutil.copytree(ROOT / "adapters", proj / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    (proj / "config").mkdir(parents=True)
    (proj / "config" / "gates.toml").write_text('[harness]\nadapter = "python"\n', encoding="utf-8", newline="\n")
    (proj / "reports").mkdir(parents=True)
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "config", "user.email", "t@example.invalid"],
                ["git", "config", "user.name", "t"], ["git", "add", "-A"], ["git", "commit", "-qm", "base"]):
        subprocess.run(cmd, cwd=proj, capture_output=True, text=True, check=True)
    return proj


def git(p: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=p, capture_output=True, text=True, check=True).stdout.strip()


PY = sys.executable


def events(proj: Path) -> list[dict]:
    p = proj / "reports" / "events.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def write_events(proj: Path, evs: list[dict]) -> None:
    lines = [json.dumps({"head": "abc1234", "branch": "main", **e}, ensure_ascii=False) for e in evs]
    (proj / "reports" / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def kpi_rows(proj: Path) -> dict[str, dict[str, str]]:
    """kpi.py 를 돌리고 reports/kpi.md 의 '작업 지시서별' 표를 {WO: {열: 값}} 으로 읽는다."""
    r = subprocess.run([PY, "harness/kpi.py"], cwd=proj, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"kpi.py 실패: {r.stderr.strip()[-300:]}")
    text = (proj / "reports" / "kpi.md").read_text(encoding="utf-8")
    section = text.split("## 작업 지시서별", 1)[1].split("\n## ", 1)[0]
    rows = [l for l in section.splitlines() if l.startswith("|")]
    if len(rows) < 3:
        return {}
    head = [c.strip() for c in rows[0].strip("|").split("|")]
    out = {}
    for l in rows[2:]:
        cells = [c.strip() for c in l.strip("|").split("|")]
        row = dict(zip(head, cells))
        out[row.get("WO", "")] = row
    return out


def ev(ts: str, kind: str, **f: object) -> dict:
    return {"ts": ts, "kind": kind, **f}


def recent(e: dict) -> bool:
    t = datetime.strptime(e["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return abs((datetime.now(timezone.utc) - t).total_seconds()) < 300


B2_TITLE = "## 사람 대기 자동 기록 (관측분)"
B2_DEC_SUB = "### 결정 확정 시각"
B2_APR_SUB = "### 완료 승인"


def dated_commit(proj: Path, when: str, files: dict[str, str | None], msg: str) -> str:
    """파일을 쓰고(None 이면 지움) committer · author 시각을 고정해 커밋, 전체 해시를 돌려준다 (WO-H150 B2)."""
    for rel, text in files.items():
        p = proj / rel
        if text is None:
            p.unlink(missing_ok=True)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    env = {**__import__("os").environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when}
    subprocess.run(["git", "add", "-A"], cwd=proj, capture_output=True, text=True, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--allow-empty", "-qm", msg],
                   cwd=proj, capture_output=True, text=True, check=True, env=env)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=proj, capture_output=True, text=True, check=True).stdout.strip()
