"""위임 전 권한 사전 점검 공통 도구 (읽기 전용, HD-40 §3a · HD-09 · WO-H63).

리드가 위임하기 전에, 특히 리드 역할이 바뀐 뒤에 실행한다. 아무 설정도 바꾸지 않는다.
  1 Codex 사용자 설정(config.toml) 의 sandbox_mode · approval_policy
  2 AGY 기본 CLI 프로젝트의 deny 목록 — 편집 전용이면 command(*) 가 막혀 있어야 한다
  2b AGY 다른 프로젝트 — 같은 폴더의 다른 *.json 의 command(*) 차단 확인

사용: python adapters/tools/preflight_agents.py [--codex-config P] [--agy-project P]
종료: FAIL(샌드박스 · 권한 우회)이 있으면 1, 아니면 0. 파일이 없거나 못 읽으면 WARN(확인 불가).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

sys.dont_write_bytecode = True

AGY_REQUIRED_DENY = "command(*)"

Row = tuple[str, str, str]  # (항목, 결과, 내용)


def default_paths() -> dict[str, Path]:
    home = Path.home()
    codex_home = Path(os.environ["CODEX_HOME"]) if os.environ.get("CODEX_HOME") else home / ".codex"
    return {
        "codex": codex_home / "config.toml",
        "agy": home / ".gemini" / "config" / "projects" / "default-cli-project.json",
    }


def walk_tables(table: dict, prefix: str = ""):
    yield prefix, table
    for key, value in table.items():
        if isinstance(value, dict):
            yield from walk_tables(value, f"{prefix}.{key}" if prefix else key)


def check_codex(path: Path) -> list[Row]:
    item = "Codex 설정"
    if not path.is_file():
        return [(item, "WARN", f"확인 불가: 파일 없음 ({path})")]
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        return [(item, "WARN", f"확인 불가: 읽기 실패 ({e})")]
    rows: list[Row] = []
    for prefix, table in walk_tables(data):
        where = f"{prefix}." if prefix else ""
        sandbox, approval = table.get("sandbox_mode"), table.get("approval_policy")
        if sandbox is not None:
            result = "FAIL" if sandbox == "danger-full-access" else "PASS"
            rows.append((f"{item}: {where}sandbox_mode", result, str(sandbox)))
        if approval is not None:
            result = "WARN" if approval == "never" else "PASS"
            rows.append((f"{item}: {where}approval_policy", result, str(approval)))
    for key in ("sandbox_mode", "approval_policy"):
        if key not in data:
            rows.insert(0, (f"{item}: {key}", "WARN", "최상위 값 없음 (Codex 기본값 · 실행 인자에 따름)"))
    return rows


def check_agy(path: Path) -> list[Row]:
    item = "AGY deny"
    if not path.is_file():
        return [(item, "WARN", f"확인 불가: 파일 없음 ({path})")]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        grants = data["permissionGrants"]["permissionGrants"]
        deny = grants.get("deny") or []
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, AttributeError) as e:
        return [(item, "WARN", f"확인 불가: 읽기 실패 ({type(e).__name__}: {e})")]
    if AGY_REQUIRED_DENY in deny:
        return [(item, "PASS", f"{AGY_REQUIRED_DENY} 차단 (편집 전용) — deny: {', '.join(deny)}")]
    return [(item, "FAIL", f"{AGY_REQUIRED_DENY} 가 deny 에 없음 → 명령 실행 가능 (HD-09 위반) — deny: {', '.join(deny) or '없음'}")]


def check_agy_others(path: Path) -> list[Row]:
    item = "AGY 다른 프로젝트"
    folder = path.parent
    if not folder.is_dir():
        return []
    try:
        candidates = sorted(folder.glob("*.json"))
    except OSError:
        return []

    try:
        target_resolved = path.resolve()
    except Exception:
        target_resolved = None

    other_files: list[Path] = []
    for p in candidates:
        if not p.is_file():
            continue
        try:
            if target_resolved is not None and p.resolve() == target_resolved:
                continue
        except Exception:
            pass
        if p.name.lower() == path.name.lower():
            continue
        other_files.append(p)

    if not other_files:
        return []

    bad: list[str] = []
    for p in other_files:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            grants = data["permissionGrants"]["permissionGrants"]
            deny = grants.get("deny") or []
            if not isinstance(deny, (list, tuple, set)) or AGY_REQUIRED_DENY not in deny:
                bad.append(p.stem)
        except Exception:
            bad.append(p.stem)

    if bad:
        return [(item, "WARN", f"{AGY_REQUIRED_DENY} 미차단 또는 읽기 실패: {', '.join(bad)}")]
    return [(item, "PASS", f"모두 {AGY_REQUIRED_DENY} 차단")]


def cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
    defaults = default_paths()
    parser = argparse.ArgumentParser(description="위임 전 권한 사전 점검 (읽기 전용)")
    parser.add_argument("--codex-config", type=Path, default=defaults["codex"])
    parser.add_argument("--agy-project", type=Path, default=defaults["agy"])
    ns = parser.parse_args(argv)

    rows = (
        check_codex(ns.codex_config)
        + check_agy(ns.agy_project)
        + check_agy_others(ns.agy_project)
    )
    print("| 항목 | 결과 | 내용 |")
    print("|:---|:---|:---|")
    for item, result, detail in rows:
        print(f"| {cell(item)} | {result} | {cell(detail)} |")
    counts = {k: sum(1 for r in rows if r[1] == k) for k in ("PASS", "WARN", "FAIL")}
    summary = " · ".join(f"{k} {v}" for k, v in counts.items())
    if counts["FAIL"]:
        print(f"판정: FAIL ({summary}) — 샌드박스 · 권한 우회가 있다. 위임 전에 사람이 설정을 확인한다.")
        return 1
    print(f"판정: {'WARN' if counts['WARN'] else 'PASS'} ({summary})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
