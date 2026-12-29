"""경로 규약 (소유권 규칙, 가이드 §11 V7).

- 하네스 소유: harness/ (Core 코드), adapters/, templates/  — 프로젝트가 고치지 않는다. 업그레이드 때 통째로 바뀐다
- 프로젝트 소유: config/ (게이트 · 역할 · 슬라이스 · 배정 · 에이전트 설정, 잠금 파일), src/, tests/, reports/ …

config/ 가 없으면 예전 배치(harness/ 안의 *.toml)를 읽는다. 기존 프로젝트와의 호환용이다.
"""

from __future__ import annotations

import os
import posixpath
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" if (ROOT / "config" / "gates.toml").is_file() else ROOT / "harness"
REPORTS = ROOT / "reports"

GATES = CONFIG / "gates.toml"
SLICES = CONFIG / "slices.toml"
ROLES = CONFIG / "roles.toml"
AGENTS = CONFIG / "agents.toml"
ASSIGNMENTS = CONFIG / "assignments.toml"
LOCK = CONFIG / "test_lock.json"
ARCHITECTURE = CONFIG / "architecture.toml"

CACHE_EXCLUDED_DOC_PATHS = frozenset({
    "config/test_lock.json",
    "docs/HANDOFF.md",
    "docs/DECISIONS.md",
})
CACHE_EXCLUDED_DOC_PREFIXES = ("work_orders/", "specs/")


def is_cache_excluded_doc(rel: str) -> bool:
    """변이 캐시 키(증분 · 입장용 pt_raw)에서 제외하는 비실행 운영 문서 여부."""
    norm = posixpath.normpath(rel.replace("\\", "/"))
    if norm.startswith("./"):
        norm = norm[2:]
    if norm in CACHE_EXCLUDED_DOC_PATHS:
        return True
    return norm.endswith(".md") and any(norm.startswith(p) for p in CACHE_EXCLUDED_DOC_PREFIXES)


def cache_root(root: Path | None = None) -> Path:
    """작업 트리 밖의 하네스 캐시 루트를 반환한다 (WO-H214 R2-2).

    git 저장소(연결된 작업 트리 포함)면 `<git-common-dir>/harness-cache`,
    git 저장소가 아니거나 조회할 수 없으면 `<root>/.harness-cache`.
    """
    base = (root if root is not None else ROOT).resolve()
    if base.is_dir():
        try:
            p = subprocess.run(
                ["git", "rev-parse", "--git-common-dir"],
                cwd=base,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if p.returncode == 0:
                raw = p.stdout.strip()
                if raw:
                    cp = Path(raw)
                    common = cp.resolve() if cp.is_absolute() else (base / cp).resolve()
                    return common / "harness-cache"
        except OSError:
            pass
    return base / ".harness-cache"


def is_case_insensitive_fs(base: Path | None = None) -> bool:
    """파일 시스템이 대소문자를 구분하지 않는지 실제 파일로 확인한다 (Windows · macOS 기본 APFS)."""
    target = base if base is not None else ROOT
    try:
        for lower_name, upper_name in ((".git", ".GIT"), ("reports", "REPORTS")):
            p_low = target / lower_name
            if p_low.exists():
                p_up = target / upper_name
                return p_up.exists() and os.path.samefile(p_low, p_up)
        if target.is_dir():
            for entry in target.iterdir():
                swapped = entry.name.swapcase()
                if swapped == entry.name:
                    continue
                cand = target / swapped
                return cand.exists() and os.path.samefile(entry, cand)
    except OSError:
        pass
    return sys.platform == "win32"
