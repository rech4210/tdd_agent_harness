"""사용자 단일 CLI 진입점: 기존 스크립트를 부르는 얇은 층.

사용:
  python harness/cli.py [status] [--json]
  python harness/cli.py start <폴더> --package <이름> [--roles <프리셋>] [--upstream <주소>] [설치 옵션...]
  python harness/cli.py check [--slice <ID>] [나머지 인자...]
  python harness/cli.py doctor [인자...]
  python harness/cli.py upgrade [--apply] [인자...]
  python harness/cli.py models [인자...]
  python harness/cli.py report [인자...]
  python harness/cli.py board [--no-open]
  python harness/cli.py worktree [status|clean] [--base <기준>] [--delete-branch] [--apply] [--json]

기존 스크립트와 그 인자 · 종료 코드는 바꾸지 않는다.
status 는 원장(reports/events.jsonl)을 포함해 어떤 파일도 쓰지 않는다.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

# 바이트코드 파일 생성으로 작업 트리가 더러워지지 않게 로컬 import 전에 끈다.
sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
HARNESS_DIR = Path(__file__).resolve().parent
# macOS · Linux 에는 python 이라는 이름이 없는 경우가 많다
PY_CMD = "python" if os.name == "nt" else "python3"
REEXEC_ENV = "HARNESS_CLI_REEXEC"

USAGE = """사용법: python harness/cli.py <명령> [옵션]

명령:
  status [--json]                     지금 상태를 쉬운 말로 보여 줍니다 (파일 변경 없음)
  start <폴더> --package <이름>       새 프로젝트 생성 · 첫 커밋 · 환경 설치 · 점검을 한 번에
  check [--slice <ID>] [인자...]      품질 검사를 실행하고 실패한 항목을 쉬운 말로 설명
  doctor [인자...]                    환경과 설정 파일 점검
  upgrade [--apply] [인자...]         하네스 업그레이드 (기본은 미리보기, --apply 시 적용)
  models [인자...]                    AI 모델 · 세션 설정 확인 및 변경 (기본: show)
  report [인자...]                    KPI 및 진행 시간 보고서 생성
  board [--no-open]                   작업 현황판을 로컬 브라우저로 엽니다 (보기 전용)
  worktree [status|clean] [--base <기준>] [--delete-branch] [--apply] [--json]
                                      연결된 git 작업 폴더 상태 확인 · 정리 (별칭: wt)
"""

_MODELS_SUBCOMMANDS = frozenset({"show", "check", "models", "set", "slots"})


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass


def _find_venv_python(root: Path) -> tuple[Path, Path] | None:
    """루트 바로 아래 가상환경(pyvenv.cfg 기준)의 파이썬 실행 파일을 찾는다."""
    try:
        children = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return None
    # 짧고 표준적인 환경 폴더 이름이 먼저 선택되도록 정렬한다.
    children.sort(key=lambda p: (len(p.name), p.name))
    for child in children:
        if not (child / "pyvenv.cfg").is_file():
            continue
        if os.name == "nt":
            py_path = child / "Scripts" / "python.exe"
            if py_path.is_file():
                return child, py_path
        else:
            for name in ("python", "python3"):
                py_path = child / "bin" / name
                if py_path.is_file() and os.access(py_path, os.X_OK):
                    return child, py_path
    return None


def _is_same_venv(venv_dir: Path, venv_py: Path) -> bool:
    """지금 이 가상환경 안에서 돌고 있는가.

    실행 파일의 링크를 끝까지 풀어 비교하지 않는다. macOS · Linux 의 가상환경 실행 파일은 시스템 것을 가리키는
    링크라서, 풀면 바깥에서 실행한 것도 같다고 나온다.
    """
    try:
        if Path(sys.prefix).resolve() == venv_dir.resolve():
            return True
        return Path(os.path.abspath(sys.executable)).parent.resolve() == venv_py.parent.resolve()
    except OSError:
        return False


def _maybe_reexec(
    root: Path,
    argv: list[str],
    *,
    env: dict[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
) -> int | None:
    """프로젝트 가상환경이 따로 있으면 한 번만 그 파이썬으로 다시 실행한다."""
    cur_env = os.environ if env is None else env
    if cur_env.get(REEXEC_ENV) == "1":
        return None
    found = _find_venv_python(root)
    if found is None:
        return None
    venv_dir, venv_py = found
    if _is_same_venv(venv_dir, venv_py):
        return None
    child_env = {
        **cur_env,
        REEXEC_ENV: "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
    }
    cmd = [str(venv_py), "-B", str(Path(__file__).resolve()), *argv]
    run_fn = subprocess.run if runner is None else runner
    try:
        proc = run_fn(cmd, env=child_env)
    except OSError as err:
        print(
            f"오류: 프로젝트 가상환경 파이썬({venv_py})을 실행하지 못했습니다: {err}",
            file=sys.stderr,
        )
        return 1
    return int(proc.returncode)


def _check_python_version(version_info: tuple[int, ...] | None = None) -> int:
    ver = sys.version_info[:2] if version_info is None else version_info[:2]
    if ver < (3, 12):
        shown = f"{ver[0]}.{ver[1]}"
        print(
            f"오류: Python 3.12 이상이 필요합니다 (현재 {shown}).\n"
            "Python 3.12 이상으로 다시 실행하세요 (Windows: py -3.12, macOS/Linux: python3.12).",
            file=sys.stderr,
        )
        return 1
    return 0


def _ensure_harness_path() -> None:
    h_str = str(HARNESS_DIR)
    if h_str not in sys.path:
        sys.path.insert(0, h_str)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    if extra:
        env.update(extra)
    return env


def _load_toml(path: Path) -> tuple[dict | None, str | None]:
    import tomllib

    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return (data if isinstance(data, dict) else {}), None
    except FileNotFoundError:
        return None, f"{path.name} 파일이 없습니다"
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        return None, f"{path.name} 읽기 실패: {err}"


def _config_dir(root: Path) -> Path:
    cfg = root / "config"
    return cfg if (cfg / "gates.toml").is_file() else (root / "harness")


def _read_project_name(root: Path, cfg_dir: Path) -> str:
    arch_path = cfg_dir / "architecture.toml"
    if arch_path.is_file():
        data, err = _load_toml(arch_path)
        if err is None and isinstance(data, dict):
            pkg = data.get("architecture", {}).get("package") if isinstance(data.get("architecture"), dict) else None
            if isinstance(pkg, str) and pkg.strip() and pkg.strip() != "<package>":
                return pkg.strip()
    return root.name


def _mutation_gate_label(gates_doc: dict | None) -> str:
    _ensure_harness_path()
    from explain import explain_gate

    gid = "G6"
    if isinstance(gates_doc, dict) and isinstance(gates_doc.get("gate"), list):
        for g in gates_doc["gate"]:
            if isinstance(g, dict) and g.get("kind") == "mutation" and isinstance(g.get("id"), str) and g["id"].strip():
                gid = g["id"].strip()
                break
    return f"{gid} ({explain_gate(gid)['name']})"


def _classify_doctor_entry(
    entry: object,
    gates_doc: dict | None,
    adapter_name: str,
    optional_names: set[str],
) -> tuple[str, dict | None]:
    """어댑터 doctor() 항목을 ok / required / optional / invalid 로 분류한다."""
    meta: dict = {}
    explicit_optional: bool | None = None
    if isinstance(entry, dict):
        name = entry.get("name")
        good = entry.get("ok") if "ok" in entry else entry.get("passed")
        detail = entry.get("detail", "")
        meta = entry
        if isinstance(entry.get("optional"), bool):
            explicit_optional = entry["optional"]
        elif isinstance(entry.get("required"), bool):
            explicit_optional = not entry["required"]
    elif isinstance(entry, (tuple, list)) and len(entry) in (3, 4):
        name, good, detail = entry[0], entry[1], entry[2]
        if len(entry) == 4:
            fourth = entry[3]
            if isinstance(fourth, bool):
                explicit_optional = fourth
            elif isinstance(fourth, dict):
                meta = fourth
                if isinstance(fourth.get("optional"), bool):
                    explicit_optional = fourth["optional"]
                elif isinstance(fourth.get("required"), bool):
                    explicit_optional = not fourth["required"]
            else:
                return "invalid", {"name": "어댑터 점검", "detail": f"알 수 없는 점검 항목 메타: {entry!r}"}
    else:
        return "invalid", {"name": "어댑터 점검", "detail": f"알 수 없는 점검 항목 형식: {entry!r}"}

    if not isinstance(name, str) or not isinstance(good, bool):
        return "invalid", {"name": "어댑터 점검", "detail": f"알 수 없는 점검 항목 형식: {entry!r}"}
    detail_str = "" if detail is None else str(detail)
    name_low = name.lower()
    detail_low = detail_str.lower()

    is_skipped = good and ("건너뜀" in detail_str)
    if explicit_optional is not None:
        is_optional = explicit_optional
    else:
        is_optional = (
            name in optional_names
            or "선택" in name
            or "optional" in name_low
            or "optional" in detail_low
            or "변이" in name
            or is_skipped
        )

    if good and not is_skipped:
        return "ok", None

    if is_optional:
        gate_val = meta.get("gate")
        if isinstance(gate_val, str) and gate_val.strip():
            unavailable_gate = gate_val.strip()
        elif "변이" in name:
            unavailable_gate = _mutation_gate_label(gates_doc)
        else:
            unavailable_gate = ""

        enable_val = meta.get("enable") or meta.get("enable_hint")
        setup_cmd = f"python adapters/{adapter_name}/setup_env.py 실행"
        if isinstance(enable_val, str) and enable_val.strip():
            enable_hint = enable_val.strip()
        elif "setup_env.py" in detail_str:
            enable_hint = detail_str
        elif "건너뜀" in detail_str:
            # 어댑터가 이 환경에서는 쓸 수 없다고 이미 판단했다. 설치해도 달라지지 않는다
            enable_hint = detail_str
        elif detail_str:
            enable_hint = f"{detail_str} (또는 {setup_cmd})"
        else:
            enable_hint = setup_cmd
        return "optional", {
            "name": name,
            "detail": detail_str,
            "unavailable_gate": unavailable_gate,
            "enable_hint": enable_hint,
        }

    return "required", {"name": name, "detail": detail_str}


def _check_environment(root: Path, cfg_dir: Path) -> dict:
    _ensure_harness_path()
    from adapter_loader import load_adapter
    from check_assignments import check as check_assignments

    required_issues: list[dict[str, str]] = []
    optional_issues: list[dict[str, str]] = []
    fatal_reason: str | None = None

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
    if sys.version_info < (3, 12):
        required_issues.append({"name": "Python 버전", "detail": f"{py_ver} (3.12+ 필요)"})

    try:
        inside = _git(root, "rev-parse", "--is-inside-work-tree")
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            required_issues.append({"name": "git 저장소", "detail": "git 저장소가 아닙니다"})
    except OSError as err:
        required_issues.append({"name": "git 저장소", "detail": f"git 실행 불가: {err}"})

    gates_ok = False
    gates_doc: dict | None = None
    assign_doc: dict | None = None
    for name in ("gates.toml", "roles.toml", "slices.toml", "assignments.toml"):
        path = cfg_dir / name
        if not path.is_file():
            required_issues.append({"name": f"설정 {name}", "detail": "파일이 없습니다"})
            if name == "gates.toml":
                fatal_reason = f"{name} 파일이 없습니다"
            continue
        doc, err = _load_toml(path)
        if err is not None:
            required_issues.append({"name": f"설정 {name}", "detail": err})
            if name == "gates.toml":
                fatal_reason = err
            continue
        if name == "gates.toml":
            gates_ok = True
            gates_doc = doc
        elif name == "assignments.toml":
            assign_doc = doc

    if gates_ok:
        adapter_name = "python"
        if isinstance(gates_doc, dict) and isinstance(gates_doc.get("harness"), dict):
            raw_adapter = gates_doc["harness"].get("adapter")
            if isinstance(raw_adapter, str) and raw_adapter.strip():
                adapter_name = raw_adapter.strip()
        try:
            adapter = load_adapter()
            if hasattr(adapter, "doctor"):
                opt_names: set[str] = set()
                for attr in ("optional_doctor_items", "doctor_optional_names"):
                    hook = getattr(adapter, attr, None)
                    raw_opt = hook() if callable(hook) else hook
                    if isinstance(raw_opt, (list, tuple, set, frozenset)):
                        opt_names.update(str(x) for x in raw_opt if isinstance(x, str))
                raw_items = adapter.doctor()
                if isinstance(raw_items, (str, bytes)) or not hasattr(raw_items, "__iter__"):
                    fatal_reason = "어댑터 doctor() 응답 형식을 해석할 수 없습니다"
                    required_issues.append({"name": "어댑터", "detail": fatal_reason})
                else:
                    for entry in raw_items:
                        kind, payload = _classify_doctor_entry(entry, gates_doc, adapter_name, opt_names)
                        if kind == "invalid" and payload is not None:
                            fatal_reason = payload["detail"]
                            required_issues.append(payload)
                        elif kind == "required" and payload is not None:
                            required_issues.append(payload)
                        elif kind == "optional" and payload is not None:
                            optional_issues.append(payload)
        except Exception as err:  # noqa: BLE001
            fatal_reason = f"어댑터 로드 실패: {type(err).__name__}: {err}"
            required_issues.append({"name": "어댑터", "detail": fatal_reason})

    if isinstance(assign_doc, dict) and assign_doc.get("slice"):
        try:
            violations = check_assignments(cfg_dir / "assignments.toml")
            if violations:
                required_issues.append({"name": "역할 배정 제약 (GA)", "detail": "; ".join(violations[:3])})
        except Exception as err:  # noqa: BLE001
            required_issues.append({"name": "역할 배정 제약 (GA)", "detail": f"확인 실패: {err}"})

    if fatal_reason:
        return {
            "status": "unknown",
            "label": f"확인하지 못함 ({fatal_reason})",
            "required_ready": False,
            "required_issues": required_issues,
            "optional_issues": optional_issues,
            "issues": required_issues,
        }
    if required_issues:
        first = required_issues[0]["name"]
        return {
            "status": "not_ready",
            "label": f"점검 필요 ({len(required_issues)}건: {first})",
            "required_ready": False,
            "required_issues": required_issues,
            "optional_issues": optional_issues,
            "issues": required_issues,
        }
    return {
        "status": "ready",
        "label": "준비됨",
        "required_ready": True,
        "required_issues": [],
        "optional_issues": optional_issues,
        "issues": [],
    }


def _run_step_json(root: Path, slice_id: str, check: str | None = None) -> tuple[dict | None, str | None]:
    cmd = [sys.executable, "-B", str(root / "harness" / "step.py"), "--slice", slice_id, "--json"]
    if check:
        cmd.extend(["--check", check])
    try:
        proc = subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_child_env(),
        )
    except OSError as err:
        return None, f"step.py 실행 실패: {err}"
    allowed = (0,) if check is None else (0, 1)
    if proc.returncode not in allowed:
        err = (proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}").splitlines()[0]
        return None, err
    try:
        doc = json.loads(proc.stdout)
    except ValueError as err:
        return None, f"step.py 출력 해석 실패: {err}"
    if not isinstance(doc, dict):
        return None, "step.py 출력이 객체가 아닙니다"
    return doc, None


def _last_check_for_slice(
    sid: str,
    wo: str,
    events: list[dict],
    step_evidence: dict,
) -> dict:
    from explain import explain_gate

    matching = [
        e
        for e in events
        if isinstance(e, dict)
        and e.get("kind") == "gate_run"
        and (e.get("slice") == sid or e.get("wo") == wo)
    ]
    verdict_ev = step_evidence.get("last_verdict")
    latest_ev = matching[-1] if matching else None

    if isinstance(verdict_ev, dict):
        passed = verdict_ev.get("passed")
        target_sha = verdict_ev.get("target_sha")
        matched_full = next(
            (e for e in reversed(matching) if target_sha and e.get("target_sha") == target_sha and e.get("passed") == passed),
            latest_ev,
        )
        failed_gate = matched_full.get("first_failed") if isinstance(matched_full, dict) else None
        if passed is True:
            return {"status": "pass", "label": "통과", "failed_gate": None}
        if passed is False:
            if isinstance(failed_gate, str) and failed_gate:
                ginfo = explain_gate(failed_gate)
                return {"status": "fail", "label": f"실패 ({failed_gate} {ginfo['name']})", "failed_gate": failed_gate}
            return {"status": "fail", "label": "실패", "failed_gate": None}

    if isinstance(latest_ev, dict):
        only = latest_ev.get("only")
        is_partial = isinstance(only, list) and len(only) > 0
        passed = latest_ev.get("passed")
        failed_gate = latest_ev.get("first_failed")
        if passed is True:
            return {"status": "partial_pass" if is_partial else "pass", "label": "부분 통과" if is_partial else "통과", "failed_gate": None}
        if passed is False:
            if isinstance(failed_gate, str) and failed_gate:
                ginfo = explain_gate(failed_gate)
                prefix = "부분 실패" if is_partial else "실패"
                return {"status": "partial_fail" if is_partial else "fail", "label": f"{prefix} ({failed_gate} {ginfo['name']})", "failed_gate": failed_gate}
            return {"status": "partial_fail" if is_partial else "fail", "label": "부분 실패" if is_partial else "실패", "failed_gate": None}

    return {"status": "none", "label": "아직 없음", "failed_gate": None}


def _parse_wait_label(raw_wait: str) -> tuple[str, str]:
    """open_waits 문자열('<wo> <stage>[ (사람 작업)]')에서 (wo, stage) 를 뽑는다."""
    cleaned = raw_wait.replace(" (사람 작업)", "").strip()
    parts = cleaned.split(None, 1)
    if len(parts) == 2:
        return parts[0], parts[1]
    return "-", cleaned


def _resolve_resume(root: Path) -> tuple[dict | None, str | None, int]:
    """resume.decide 를 읽기 전용으로 호출한다 (events.jsonl 미기록)."""
    _ensure_harness_path()
    import resume

    try:
        p_main = _git(root, "rev-parse", "--verify", "--quiet", "main^{commit}")
        if p_main.returncode == 0:
            ref = "main"
        else:
            p_head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
            if p_head.returncode != 0:
                return None, "아직 첫 커밋이 없습니다", 0
            ref = "HEAD"
    except OSError as err:
        return None, f"git 실행 불가: {err}", 0

    try:
        dec = resume.decide(ref)
    except Exception as err:  # noqa: BLE001
        return None, f"다음 일 판정 실패: {err}", 0

    planned_rows = 0
    try:
        plan = resume.load_plan(dec["main_sha"])
        planned_rows = len(plan.get("rows") or [])
    except Exception:  # noqa: BLE001
        planned_rows = 0
    return dec, None, planned_rows


def collect_status(root: Path = ROOT) -> dict:
    """프로젝트 현재 상태를 읽기 전용으로 모아 안정된 schema=1 dict 로 반환한다."""
    _ensure_harness_path()
    import events as events_mod
    import explain
    import resume as resume_mod

    cfg_dir = _config_dir(root)
    project = _read_project_name(root, cfg_dir)
    environment = _check_environment(root, cfg_dir)

    slices_path = cfg_dir / "slices.toml"
    slices_doc, slices_err = _load_toml(slices_path)
    slices_map: dict = {}
    if slices_err is None and isinstance(slices_doc, dict):
        raw_slices = slices_doc.get("slice", {})
        if isinstance(raw_slices, dict):
            slices_map = raw_slices
        else:
            slices_err = "slices.toml 의 [slice] 형식이 올바르지 않습니다"

    evs: list[dict] | None = None
    evs_err: str | None = None
    try:
        evs = events_mod.read_events()
    except Exception as err:  # noqa: BLE001
        evs_err = f"reports/events.jsonl 읽기 실패: {err}"

    resume_doc, resume_err, planned_rows = _resolve_resume(root)

    features: list[dict] = []
    features_status = "ok"
    features_error: str | None = None
    decisions_needed: list[dict] = []
    decisions_status = "ok"
    decisions_error: str | None = None

    if slices_err or evs_err:
        reason = slices_err or evs_err or "알 수 없는 오류"
        features_status = "unknown"
        features_error = reason
        decisions_status = "unknown"
        decisions_error = reason
    else:
        assert evs is not None
        closed_unmerged: list[str] = []
        seen_decisions: set[tuple[str, str]] = set()
        main_sha = resume_doc.get("main_sha") if isinstance(resume_doc, dict) else None
        closed_pat = "{compact}-closed"
        if main_sha:
            try:
                _, closed_pat = resume_mod.tag_names(main_sha)
            except Exception:  # noqa: BLE001
                closed_pat = "{compact}-closed"

        for sid, raw_cfg in slices_map.items():
            cfg = raw_cfg if isinstance(raw_cfg, dict) else {}
            wo = str(cfg.get("wo") or sid).strip()
            title = str(cfg.get("title") or "").strip()
            hold = str(cfg.get("hold") or "").strip() or None

            step_doc, step_err = _run_step_json(root, sid)
            if step_err or step_doc is None:
                err_text = step_err or "응답 없음"
                features_status = "unknown"
                features_error = features_error or f"{sid}: {err_text}"
                decisions_status = "unknown"
                decisions_error = decisions_error or f"{sid}: {err_text}"
                features.append(
                    {
                        "id": sid,
                        "wo": wo,
                        "title": title,
                        "stage_code": None,
                        "stage_label": f"확인하지 못함 ({err_text})",
                        "blocked_reason": f"확인하지 못함 ({err_text})",
                        "last_check": {
                            "status": "unknown",
                            "label": f"확인하지 못함 ({err_text})",
                            "failed_gate": None,
                        },
                        "next": None,
                    }
                )
                continue

            stage_code = str(step_doc.get("stage") or "unknown")
            stage_label = explain.format_stage(stage_code)
            step_ev = step_doc.get("evidence") if isinstance(step_doc.get("evidence"), dict) else {}
            last_check = _last_check_for_slice(sid, wo, evs, step_ev)

            blockers: list[str] = []
            check_err_reason: str | None = None
            if stage_code in ("S6", "S10"):
                check_mode = "delegate" if stage_code == "S6" else "close"
                chk_doc, chk_err = _run_step_json(root, sid, check=check_mode)
                if chk_err or chk_doc is None:
                    check_err_reason = chk_err or "응답 없음"
                    features_status = "unknown"
                    features_error = features_error or f"{sid} 막힘 확인 실패: {check_err_reason}"
                    decisions_status = "unknown"
                    decisions_error = decisions_error or f"{sid} 결정 대기 확인 실패: {check_err_reason}"
                elif isinstance(chk_doc.get("blockers"), list):
                    blockers = [str(b) for b in chk_doc["blockers"]]

            is_unmerged = False
            if stage_code == "closed" and main_sha:
                ct_name = str(step_ev.get("closed_tag") or "").strip()
                if ct_name:
                    try:
                        ct_sha = resume_mod.tag_commit(ct_name)
                        if ct_sha and not resume_mod.is_ancestor(ct_sha, main_sha):
                            is_unmerged = True
                            closed_unmerged.append(sid)
                    except OSError:
                        pass

            blocked_reason: str | None = None
            if check_err_reason:
                blocked_reason = f"확인하지 못함 ({check_err_reason})"
            elif hold:
                blocked_reason = f"보류됨 ({hold})"
            elif blockers:
                blocked_reason = explain.explain_blocker(blockers[0])
            elif stage_code == "S8":
                fg = last_check.get("failed_gate")
                if isinstance(fg, str) and fg:
                    ginfo = explain.explain_gate(fg)
                    blocked_reason = f"마지막 검사에서 실패했습니다 ({fg} {ginfo['name']})"
                else:
                    blocked_reason = "마지막 검사에서 실패했습니다"
            elif is_unmerged:
                blocked_reason = "main 브랜치 병합 대기 중"

            features.append(
                {
                    "id": sid,
                    "wo": wo,
                    "title": title,
                    "stage_code": stage_code,
                    "stage_label": stage_label,
                    "blocked_reason": blocked_reason,
                    "last_check": last_check,
                    "next": step_doc.get("next"),
                }
            )

            if stage_code == "S6" and not step_ev.get("has_h3"):
                h3 = explain.explain_human("H3")
                decisions_needed.append(
                    {
                        "kind": "human_decision",
                        "target": sid,
                        "code": "H3",
                        "label": f"{sid}: {h3['name']} (H3)",
                        "next": h3["next"],
                    }
                )
                seen_decisions.add((sid, "H3"))
                seen_decisions.add((wo, "H3"))
            elif stage_code == "S10" and not check_err_reason and any(b.startswith("C9") or "H9" in b for b in blockers):
                h9 = explain.explain_human("H9")
                decisions_needed.append(
                    {
                        "kind": "human_decision",
                        "target": sid,
                        "code": "H9",
                        "label": f"{sid}: {h9['name']} (H9)",
                        "next": h9["next"],
                    }
                )
                seen_decisions.add((sid, "H9"))
                seen_decisions.add((wo, "H9"))

        # 열린 사람 대기 이벤트 집계 (slice_id · wo 양쪽 키로 중복 제거)
        def _finished(wo_id: str) -> bool:
            if not main_sha or not wo_id:
                return False
            compact = wo_id.lower().replace("-", "")
            try:
                ct_sha = resume_mod.tag_commit(closed_pat.format(compact=compact, wo=wo_id))
                return bool(ct_sha) and resume_mod.is_ancestor(ct_sha, main_sha)
            except OSError:
                return False

        for raw_wait in resume_mod.open_waits(evs, _finished):
            w_wo, w_stage = _parse_wait_label(raw_wait)
            key = (w_wo, w_stage)
            if key in seen_decisions:
                continue
            seen_decisions.add(key)
            h_info = explain.explain_human(w_stage)
            decisions_needed.append(
                {
                    "kind": "open_wait",
                    "target": w_wo,
                    "code": w_stage,
                    "label": f"{w_wo}: {h_info['name']} ({w_stage})",
                    "next": h_info["next"],
                }
            )

        for sid in closed_unmerged:
            decisions_needed.append(
                {
                    "kind": "merge_wait",
                    "target": sid,
                    "code": "S10",
                    "label": f"{sid}: main 브랜치 병합 대기 (S10)",
                    "next": "결과를 확인한 뒤 main 브랜치에 병합하세요.",
                }
            )

        if main_sha and planned_rows > 0:
            try:
                if resume_mod.load_plan(main_sha).get("draft"):
                    p_info = explain.explain_stage("P")
                    decisions_needed.append(
                        {
                            "kind": "product_draft",
                            "target": "docs/PRODUCT.md",
                            "code": "P",
                            "label": f"docs/PRODUCT.md: {p_info['name']} 승인 (P)",
                            "next": p_info["next"],
                        }
                    )
            except Exception:  # noqa: BLE001
                pass

    # 전체 상태 · 요약 · 다음 할 일 계산
    resume_decision = resume_doc.get("decision") if isinstance(resume_doc, dict) else None
    resume_reason = str(resume_doc.get("reason") or "") if isinstance(resume_doc, dict) else ""

    if features_status == "unknown" or decisions_status == "unknown" or resume_err:
        err_msg = features_error or decisions_error or resume_err or "상태를 읽지 못했습니다"
        state = "error"
        summary = f"확인하지 못함 ({err_msg})"
        next_step = f"'{PY_CMD} harness/cli.py doctor' 로 환경과 설정 파일 오류를 먼저 확인하세요."
    elif not features and planned_rows == 0 and not decisions_needed:
        state = "empty"
        summary = "아직 시작한 기능이 없습니다"
        next_step = (
            '만들고 싶은 기능을 AI에게 말로 설명하세요. '
            '예) "할 일을 추가하는 기능을 만들고 싶어. 하네스 절차대로 진행해 줘"'
        )
    else:
        unknown_cnt = sum(1 for f in features if f["stage_code"] is None)
        closed_cnt = sum(1 for f in features if f["stage_code"] == "closed")
        active_cnt = len(features) - closed_cnt - unknown_cnt
        if decisions_needed:
            state = "waiting"
            summary = f"기능 {len(features)}개 중 진행 중 {active_cnt}개, 끝남 {closed_cnt}개 (결정 대기 {len(decisions_needed)}건)"
            next_step = decisions_needed[0]["next"]
        elif active_cnt > 0:
            state = "active"
            summary = f"기능 {len(features)}개 중 진행 중 {active_cnt}개, 끝남 {closed_cnt}개"
            first_active = next(f for f in features if f["stage_code"] not in (None, "closed"))
            stage_info = explain.explain_stage(first_active["stage_code"] or "")
            next_step = f"{first_active['id']}: {stage_info['next']}"
        elif resume_decision == "wait":
            reason = resume_reason or "다음 기능을 시작할 수 없습니다"
            state = "waiting"
            summary = f"대기 중: {reason}"
            next_step = f"먼저 막힌 조건을 해소하세요: {reason}"
        elif resume_decision == "resume":
            state = "active"
            target = resume_doc.get("target") or "" if isinstance(resume_doc, dict) else ""
            summary = f"다음 기능을 시작할 수 있습니다 ({target})"
            next_step = (resume_doc.get("next") if isinstance(resume_doc, dict) else None) or f"{target} 작업을 시작하세요."
        elif len(features) == 0:
            if "보류" in resume_reason:
                state = "waiting"
                summary = f"보류된 계획만 있습니다 ({resume_reason})"
                next_step = "보류 중인 기능을 진행하려면 docs/PRODUCT.md 상태를 확인하세요."
            else:
                state = "empty"
                summary = "아직 시작한 기능이 없습니다"
                next_step = (
                    '만들고 싶은 기능을 AI에게 말로 설명하세요. '
                    '예) "할 일을 추가하는 기능을 만들고 싶어. 하네스 절차대로 진행해 줘"'
                )
        else:
            state = "done"
            summary = f"모든 기능({len(features)}개)이 끝났습니다"
            next_step = "새 기능을 만들고 싶다면 AI에게 말로 설명하거나 다음 작업 지시를 시작하세요."

    return {
        "schema": 1,
        "project": project,
        "state": state,
        "summary": summary,
        "next_step": next_step,
        "features": features,
        "features_status": features_status,
        "features_error": features_error,
        "decisions_needed": decisions_needed,
        "decisions_status": decisions_status,
        "decisions_error": decisions_error,
        "environment": environment,
        "resume": {
            "decision": resume_decision,
            "kind": resume_doc.get("kind") if isinstance(resume_doc, dict) else None,
            "target": resume_doc.get("target") if isinstance(resume_doc, dict) else None,
            "reason": resume_doc.get("reason") if isinstance(resume_doc, dict) else None,
            "error": resume_err,
        },
    }


def render_status(doc: dict) -> str:
    lines = [
        f"내 프로젝트: {doc['project']}",
        f"지금: {doc['summary']}",
    ]
    features = doc.get("features") or []
    if features:
        lines.append("기능:")
        for f in features:
            title_part = f" ({f['title']})" if f.get("title") else ""
            blocked = f.get("blocked_reason") or "없음"
            last_label = f.get("last_check", {}).get("label") or "확인하지 못함"
            lines.append(f"  - {f['id']}{title_part} | {f['stage_label']} | 막힘: {blocked} | 마지막 검사: {last_label}")
    lines.append(f"다음에 할 일: {doc['next_step']}")

    if doc.get("decisions_status") == "unknown":
        lines.append(f"내가 결정할 것: 확인하지 못함 ({doc.get('decisions_error') or '원인 알 수 없음'})")
    else:
        decisions = doc.get("decisions_needed") or []
        if not decisions:
            lines.append("내가 결정할 것: 없음")
        elif len(decisions) == 1:
            lines.append(f"내가 결정할 것: {decisions[0]['label']}")
        else:
            lines.append(f"내가 결정할 것: {len(decisions)}건")
            for item in decisions:
                lines.append(f"  - {item['label']}")

    env = doc.get("environment") or {}
    lines.append(f"환경: {env.get('label') or '확인하지 못함'}")
    if env.get("status") == "ready":
        for opt in env.get("optional_issues") or []:
            gate_part = opt.get("unavailable_gate") or ""
            enable_hint = opt.get("enable_hint") or ""
            if gate_part:
                lines.append(f"  참고(선택 도구 없음): {gate_part} 검사를 아직 쓸 수 없습니다 — 켜는 방법: {enable_hint}")
            else:
                lines.append(f"  참고(선택 도구 없음): {opt.get('name', '선택 도구')} 없음 — 켜는 방법: {enable_hint}")
    return "\n".join(lines)


def cmd_status(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="cli.py status", add_help=True)
    ap.add_argument("--json", action="store_true", help="JSON 형식으로 출력")
    args = ap.parse_args(argv)
    doc = collect_status(ROOT)
    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        print(render_status(doc))
    return 0


def _quote_arg(arg: str) -> str:
    if any(ch.isspace() for ch in arg):
        return f'"{arg}"'
    return arg


def _print_start_progress(
    completed: list[str],
    skipped: list[str],
    failed_step: str | None,
    resume_cmd: str,
) -> None:
    print("\n진행 요약:")
    for name in completed:
        print(f"  완료: {name}")
    for name in skipped:
        print(f"  건너뜀: {name}")
    if failed_step:
        print(f"  실패: {failed_step}")
    print(f"이어서 하려면: {resume_cmd}")


def _read_adapter_name(target: Path) -> str:
    gates_path = target / "config" / "gates.toml"
    if not gates_path.is_file():
        return "python"
    doc, err = _load_toml(gates_path)
    if err is not None or not isinstance(doc, dict):
        return "python"
    harness_cfg = doc.get("harness")
    if isinstance(harness_cfg, dict) and isinstance(harness_cfg.get("adapter"), str) and harness_cfg["adapter"].strip():
        return harness_cfg["adapter"].strip()
    return "python"


def _start_creation_state(target: Path) -> tuple[str, list[str]]:
    """new_project.py 완료 표식을 확인해 complete / partial / none 을 반환한다."""
    missing: list[str] = []
    if not (target / "harness").is_dir():
        missing.append("harness/")
    if not (target / "config" / "gates.toml").is_file():
        missing.append("config/gates.toml")
    if not (target / ".git").exists():
        missing.append(".git")
    if not (target / "harness" / "UPSTREAM").is_file():
        missing.append("harness/UPSTREAM")
    for guide in ("AGENTS.md", "CLAUDE.md"):
        if not (target / guide).is_file():
            missing.append(guide)
    if not (target / ".specify" / "memory" / "constitution.md").is_file():
        missing.append(".specify/memory/constitution.md")
    arch_path = target / "config" / "architecture.toml"
    if arch_path.is_file():
        try:
            if "<package>" in arch_path.read_text(encoding="utf-8"):
                missing.append("config/architecture.toml (<package> 미치환)")
        except OSError:
            missing.append("config/architecture.toml")

    if not missing:
        return "complete", []

    if (
        target.exists()
        and target.is_dir()
        and any(target.iterdir())
        and ((target / "harness").exists() or (target / "config").exists() or (target / ".git").exists())
    ):
        return "partial", missing
    return "none", missing


def _git_author_missing(where: Path) -> bool:
    """커밋할 이름과 이메일이 정해져 있지 않으면 안내하고 True. 컴퓨터 이름으로 지어낸 값은 인정하지 않는다."""
    for ident in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        if _git(where, "-c", "user.useConfigOnly=true", "var", ident).returncode != 0:
            print(
                "오류: git 에 이름과 이메일이 설정되어 있지 않아 시작하지 않았습니다. 먼저 실행하세요:\n"
                '  git config --global user.name "이름"\n'
                '  git config --global user.email "이메일"',
                file=sys.stderr,
            )
            return True
    return False


def cmd_start(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        prog="cli.py start",
        description="새 프로젝트 생성 → 첫 커밋 → 환경 설치 → 점검을 한 번에 실행합니다.",
    )
    ap.add_argument("target", help="만들 프로젝트 폴더")
    ap.add_argument("--package", required=True, help="패키지 이름 (예: my_app)")
    ap.add_argument("--roles", default=None, help="역할 프리셋 이름")
    ap.add_argument("--upstream", default=None, help="상류 저장소 주소")
    args, setup_extra = ap.parse_known_args(argv)

    target = Path(args.target).resolve()
    resume_cmd = f"{PY_CMD} harness/cli.py start " + " ".join(_quote_arg(a) for a in argv)
    is_dry_run = _has_flag(setup_extra, "--dry-run")

    completed: list[str] = []
    skipped: list[str] = []

    # 폴더를 만들기 전에 커밋할 수 있는지부터 본다
    try:
        needs_commit = not target.is_dir() or _git(target, "rev-parse", "--verify", "HEAD").returncode != 0
        if needs_commit:
            # 새 폴더에는 이 저장소만의 설정이 따라가지 않으므로 바깥 임시 폴더에서 본다
            with tempfile.TemporaryDirectory() as outside:
                if _git_author_missing(target if (target / ".git").exists() else Path(outside)):
                    return 1
    except OSError as err:
        print(f"오류: git 을 실행할 수 없습니다: {err}", file=sys.stderr)
        return 1

    # 1단계: 새 프로젝트 생성 (완료 표식 전체를 확인하고 미완료 폴더는 건너뛰지 않는다)
    creation_state, missing_markers = _start_creation_state(target)
    if creation_state == "complete":
        print("[1/4] 새 프로젝트 생성 — 이미 만들어져 있어 건너뜁니다.")
        skipped.append("새 프로젝트 생성")
    elif creation_state == "partial":
        print(
            f"오류: 대상 폴더 '{target}' 가 일부만 만들어진 상태입니다 "
            f"(누락: {', '.join(missing_markers)}).\n"
            "폴더를 지운 뒤 다시 실행하세요.",
            file=sys.stderr,
        )
        _print_start_progress(completed, skipped, "새 프로젝트 생성", resume_cmd)
        return 1
    else:
        print("[1/4] 새 프로젝트 생성 중...", flush=True)
        cmd = [sys.executable, "-B", str(ROOT / "harness" / "new_project.py"), str(target), "--package", args.package]
        if args.roles:
            cmd.extend(["--roles", args.roles])
        if args.upstream:
            cmd.extend(["--upstream", args.upstream])
        # 직접 하는 사람을 위한 긴 안내는 실패했을 때만 보여 준다. 나머지 단계는 이 명령이 이어서 한다
        proc = subprocess.run(cmd, cwd=ROOT, env=_child_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            print((proc.stdout + proc.stderr).strip(), file=sys.stderr)
            _print_start_progress(completed, skipped, "새 프로젝트 생성", resume_cmd)
            return proc.returncode or 1
        completed.append("새 프로젝트 생성")

    # 2단계: 첫 커밋
    has_commit = False
    try:
        p_head = _git(target, "rev-parse", "--verify", "HEAD")
        has_commit = p_head.returncode == 0
    except OSError as err:
        print(f"오류: git 을 실행할 수 없습니다: {err}", file=sys.stderr)
        _print_start_progress(completed, skipped, "첫 커밋", resume_cmd)
        return 1

    if has_commit:
        print("[2/4] 첫 커밋 — 이미 커밋이 있어 건너뜁니다.")
        skipped.append("첫 커밋")
    else:
        print("[2/4] 첫 커밋 생성 중...", flush=True)
        p_add = _git(target, "add", "-A")
        if p_add.returncode != 0:
            print(f"오류: git add 실패: {p_add.stderr.strip()}", file=sys.stderr)
            _print_start_progress(completed, skipped, "첫 커밋", resume_cmd)
            return 1
        p_commit = _git(target, "commit", "-m", "init: project from agent-harness")
        if p_commit.returncode != 0:
            print(f"오류: git commit 실패: {p_commit.stderr.strip() or p_commit.stdout.strip()}", file=sys.stderr)
            _print_start_progress(completed, skipped, "첫 커밋", resume_cmd)
            return 1
        completed.append("첫 커밋")

    # 3단계: 환경 설치 (어댑터 이름으로 설치 스크립트를 찾는다)
    adapter_name = _read_adapter_name(target)
    setup_script = target / "adapters" / adapter_name / "setup_env.py"
    doctor_ran_in_setup = False
    if not setup_script.is_file():
        print(f"[3/4] 환경 설치 — 어댑터 '{adapter_name}' 설치 스크립트가 없어 건너뜁니다.")
        skipped.append("환경 설치")
    else:
        print(f"[3/4] 환경 설치 중 (어댑터: {adapter_name})...", flush=True)
        cmd = [sys.executable, "-B", str(setup_script), *setup_extra]
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=target,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_child_env(),
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                if not is_dry_run and line.strip().startswith("doctor 실행 ::"):
                    doctor_ran_in_setup = True
            rc = proc.wait()
        except OSError as err:
            print(f"오류: 환경 설치 스크립트 실행 실패: {err}", file=sys.stderr)
            _print_start_progress(completed, skipped, "환경 설치", resume_cmd)
            return 1
        if rc != 0:
            _print_start_progress(completed, skipped, "환경 설치", resume_cmd)
            return rc
        if is_dry_run:
            skipped.append("환경 설치 (미리보기)")
        else:
            completed.append("환경 설치")

    if is_dry_run:
        print("[4/4] 환경 점검 — --dry-run 미리보기이므로 건너뜁니다.")
        apply_cmd = f"{PY_CMD} harness/cli.py start " + " ".join(_quote_arg(a) for a in argv if a != "--dry-run")
        print("\n프로젝트는 만들었고, 환경 설치는 미리보기만 했습니다 (설치와 점검은 아직 실행되지 않았습니다).")
        print(f"실제로 설치하려면 실행하세요: {apply_cmd}")
        return 0

    # 4단계: 환경 점검
    if doctor_ran_in_setup:
        print("[4/4] 환경 점검 — 설치 단계에서 확인되었습니다.")
        completed.append("환경 점검")
    else:
        print("[4/4] 환경 점검 중...", flush=True)
        venv_found = _find_venv_python(target)
        doc_py = str(venv_found[1]) if venv_found is not None else sys.executable
        doc_script = target / "harness" / "doctor.py"
        if not doc_script.is_file():
            print(f"오류: 점검 스크립트를 찾을 수 없습니다: {doc_script}", file=sys.stderr)
            _print_start_progress(completed, skipped, "환경 점검", resume_cmd)
            return 1
        try:
            doc_proc = subprocess.run([doc_py, "-B", str(doc_script)], cwd=target, env=_child_env())
        except OSError as err:
            print(f"오류: 점검 스크립트 실행 실패: {err}", file=sys.stderr)
            _print_start_progress(completed, skipped, "환경 점검", resume_cmd)
            return 1
        if doc_proc.returncode != 0:
            _print_start_progress(completed, skipped, "환경 점검", resume_cmd)
            return doc_proc.returncode
        completed.append("환경 점검")

    print("\n준비가 끝났습니다.")
    print(f'다음에 할 일: cd "{target}"')
    print(f"  {PY_CMD} harness/cli.py status")
    return 0


def _extract_opt_value(args: list[str], opt: str) -> str | None:
    prefix = f"{opt}="
    for idx, tok in enumerate(args):
        if tok == opt and idx + 1 < len(args):
            return args[idx + 1]
        if tok.startswith(prefix):
            return tok[len(prefix) :]
    return None


def _has_flag(args: list[str], *flags: str) -> bool:
    for tok in args:
        if tok in flags:
            return True
        if any(tok.startswith(f"{f}=") for f in flags if f.startswith("--")):
            return True
    return False


def _resolve_slice_wo(root: Path, slice_id: str) -> str:
    cfg_dir = _config_dir(root)
    doc, err = _load_toml(cfg_dir / "slices.toml")
    if err is None and isinstance(doc, dict):
        slices = doc.get("slice")
        sl_cfg = slices.get(slice_id) if isinstance(slices, dict) else None
        if isinstance(sl_cfg, dict) and isinstance(sl_cfg.get("wo"), str) and sl_cfg["wo"].strip():
            return sl_cfg["wo"].strip()
    return slice_id


def _has_any_slices(root: Path) -> bool:
    cfg_dir = _config_dir(root)
    doc, err = _load_toml(cfg_dir / "slices.toml")
    if err is not None or not isinstance(doc, dict):
        return False
    slices = doc.get("slice")
    return isinstance(slices, dict) and bool(slices)


def _default_base_for_slice(root: Path, slice_id: str | None) -> str:
    if not slice_id:
        return "HEAD"
    _ensure_harness_path()
    import events as events_mod

    wo = _resolve_slice_wo(root, slice_id)
    try:
        evs = events_mod.read_events(skip_corrupt=True)
        base_tag, _ = events_mod.current_base_tag(evs, wo, root)
        p_tag = _git(root, "rev-parse", "--verify", "--quiet", f"refs/tags/{base_tag}^{{commit}}")
        if p_tag.returncode == 0:
            return base_tag
    except Exception:  # noqa: BLE001
        pass
    return "HEAD"


def _file_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def _extract_json_payload(detail: str) -> dict | None:
    decoder = json.JSONDecoder()
    idx = detail.find("{")
    while idx != -1:
        try:
            obj, _ = decoder.raw_decode(detail, idx)
        except ValueError:
            idx = detail.find("{", idx + 1)
            continue
        if isinstance(obj, dict):
            return obj
        idx = detail.find("{", idx + 1)
    return None


def _strip_tag_prefix(text: str) -> str:
    return re.sub(r"^\[[^\]]+\]\s*", "", text.strip()).strip()


def _is_ga_empty_only_detail(detail: str) -> bool:
    if "아직 만들기 시작한 기능이 없어서입니다. 정상입니다" not in detail:
        return False
    payload = _extract_json_payload(detail)
    if not isinstance(payload, dict) or payload.get("gate") != "GA":
        return False
    viols = payload.get("violations")
    return (
        isinstance(viols, list)
        and len(viols) == 1
        and isinstance(viols[0], str)
        and "에 슬라이스 배정이 없다" in viols[0]
    )


def _short_failure_reason(detail: str) -> str:
    if not detail:
        return "자세한 실패 내용이 보고서에 기록되지 않았습니다."

    payload = _extract_json_payload(detail)
    if isinstance(payload, dict):
        for key in ("violations", "errors", "failures"):
            items = payload.get(key)
            if isinstance(items, list) and items:
                cleaned = [
                    _strip_tag_prefix(str(item.get("message") or item.get("detail") or item))
                    if isinstance(item, dict)
                    else _strip_tag_prefix(str(item))
                    for item in items
                ]
                cleaned = [c for c in cleaned if c]
                if cleaned:
                    shown = "; ".join(cleaned[:3])
                    if len(cleaned) > 3:
                        shown += f" 외 {len(cleaned) - 3}건"
                    if len(shown) > 300:
                        shown = shown[:297] + "..."
                    return shown

    raw_lines = [ln.strip() for ln in detail.splitlines() if ln.strip()]
    meaningful = []
    for ln in raw_lines:
        if ln.startswith("$ ") or ln.startswith("안내:") or ln in ("{", "}", "[", "]"):
            continue
        if re.match(r'^"[^"]+"\s*:', ln):
            continue
        cleaned_ln = _strip_tag_prefix(ln)
        if cleaned_ln:
            meaningful.append(cleaned_ln)
    chosen = meaningful if meaningful else [_strip_tag_prefix(ln) for ln in raw_lines if ln.strip()]
    head = " / ".join(chosen[:3])
    if len(head) > 300:
        head = head[:297] + "..."
    return head or "자세한 실패 내용이 보고서에 기록되지 않았습니다."


def _print_check_explanations(report_path: Path) -> None:
    _ensure_harness_path()
    from explain import explain_gate

    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    gates = data.get("gates") if isinstance(data, dict) else None
    if not isinstance(gates, list):
        return
    failed = [g for g in gates if isinstance(g, dict) and g.get("passed") is False]
    if not failed:
        return

    print("\n[실패한 검사 쉬운 설명]")
    for g in failed:
        gid = str(g.get("id") or "?")
        detail = str(g.get("detail") or "")
        info = explain_gate(gid)
        print(f"- {gid} ({info['name']})")
        print(f"  무엇을 보는 검사: {info['what']}")
        print(f"  왜 실패했나: {_short_failure_reason(detail)}")
        if gid == "GA" and _is_ga_empty_only_detail(detail):
            print(
                "  다음에 할 일: 아직 시작한 기능이 없어 나온 정상 상태입니다. "
                "만들고 싶은 기능을 AI에게 말로 설명해 첫 기능을 시작하세요."
            )
        else:
            print(f"  다음에 할 일: {info['next']}")


def cmd_check(argv: list[str]) -> int:
    forward = list(argv)
    is_help = _has_flag(forward, "-h", "--help")
    has_exec = _has_flag(forward, "--execution")
    has_pmc = _has_flag(forward, "--print-mutation-config")
    auto_fill = not is_help and not has_exec and not has_pmc
    slice_id = _extract_opt_value(forward, "--slice")

    if auto_fill and not _has_flag(forward, "--role"):
        forward.extend(["--role", "implementer"])
    if auto_fill and slice_id and not _has_flag(forward, "--wo"):
        forward.extend(["--wo", _resolve_slice_wo(ROOT, slice_id)])
    if auto_fill and not _has_flag(forward, "--base"):
        forward.extend(["--base", _default_base_for_slice(ROOT, slice_id)])

    any_slices = _has_any_slices(ROOT)
    is_feedback = _has_flag(forward, "--feedback")
    report_path = ROOT / "reports" / ("feedback_report.json" if is_feedback else "gate_report.json")
    before_sig = _file_sig(report_path)
    before_bytes: bytes | None = None
    if report_path.is_file():
        try:
            before_bytes = report_path.read_bytes()
        except OSError:
            before_bytes = None
    start_sec_ns = (time.time_ns() // 1_000_000_000) * 1_000_000_000

    cmd = [sys.executable, "-B", str(ROOT / "harness" / "run_gates.py"), *forward]
    saw_traceback = False
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=ROOT,
            env=_child_env(),
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.stderr is not None
        for line in proc.stderr:
            if "Traceback (most recent call last):" in line:
                saw_traceback = True
            if "GT 를 슬라이스 범위 없이" in line:
                if any_slices:
                    sys.stderr.write(
                        "안내: 기능을 지정하지 않아 프로젝트 전체 기준으로 검사합니다. "
                        "특정 기능만 검사하려면 '--slice <기능ID>' 를 붙이세요.\n"
                    )
                    sys.stderr.flush()
                continue
            if "알림: --role 미지정" in line:
                continue
            sys.stderr.write(line)
            sys.stderr.flush()
        rc = proc.wait()
    except OSError as err:
        print(f"오류: run_gates.py 실행 실패: {err}", file=sys.stderr)
        return 1

    if rc == 1 and report_path.is_file() and not saw_traceback:
        after_sig = _file_sig(report_path)
        after_bytes: bytes | None = None
        try:
            after_bytes = report_path.read_bytes()
        except OSError:
            after_bytes = None
        report_fresh = (
            before_sig is None
            or after_sig != before_sig
            or after_bytes != before_bytes
            or (after_sig is not None and after_sig[0] >= start_sec_ns)
        )
        if report_fresh:
            _print_check_explanations(report_path)
    return rc


def _build_upgrade_args(extra: list[str]) -> tuple[list[str], bool]:
    """upgrade 인자를 조립한다. 기본은 미리보기(--dry-run), --apply 가 있을 때만 적용한다."""
    if _has_flag(extra, "-h", "--help"):
        return list(extra), False
    if "--apply" in extra:
        return [a for a in extra if a != "--apply"], True
    out = list(extra)
    if "--dry-run" not in out:
        out.insert(0, "--dry-run")
    return out, False


def _run_script(script_rel: str, argv: list[str]) -> int:
    script = ROOT / script_rel
    if not script.is_file():
        print(f"오류: 스크립트를 찾을 수 없습니다: {script}", file=sys.stderr)
        return 1
    try:
        proc = subprocess.run([sys.executable, "-B", str(script), *argv], cwd=ROOT, env=_child_env())
        return proc.returncode
    except OSError as err:
        print(f"오류: {script_rel} 실행 실패: {err}", file=sys.stderr)
        return 1


def cmd_doctor(argv: list[str]) -> int:
    return _run_script("harness/doctor.py", argv)


def cmd_upgrade(argv: list[str]) -> int:
    fwd, is_apply = _build_upgrade_args(argv)
    rc = _run_script("harness/upgrade.py", fwd)
    if not is_apply and rc == 0 and not _has_flag(argv, "-h", "--help"):
        print("\n안내: 미리보기만 실행했습니다. 실제로 적용하려면 같은 명령에 --apply 를 붙이세요.")
    return rc


def cmd_models(argv: list[str]) -> int:
    fwd = list(argv)
    if not _has_flag(fwd, "-h", "--help") and not any(tok in _MODELS_SUBCOMMANDS for tok in fwd):
        fwd.append("show")
    return _run_script("adapters/tools/harness_models.py", fwd)


def cmd_report(argv: list[str]) -> int:
    return _run_script("harness/kpi.py", argv)


def cmd_board(argv: list[str]) -> int:
    no_open = False
    live_quota = False
    for arg in argv:
        if arg in ("-h", "--help"):
            print("사용법: python harness/cli.py board [--no-open] [--live-quota]")
            print("  --no-open     브라우저를 자동으로 열지 않습니다")
            print("  --live-quota  Claude/Gemini(AGY) 실시간 한도 조회를 켭니다 (기본은 자격 증명·외부 요청 없음, 로컬 기록만 집계)")
            return 0
        if arg == "--no-open":
            no_open = True
        elif arg == "--live-quota":
            live_quota = True
        else:
            print(f"오류: 알 수 없는 옵션입니다: {arg}", file=sys.stderr)
            print("사용법: python harness/cli.py board [--no-open] [--live-quota]", file=sys.stderr)
            return 2
    if live_quota:
        os.environ["HARNESS_BOARD_QUOTA_LIVE"] = "1"
    _ensure_harness_path()
    import board

    return board.serve(ROOT, open_browser=not no_open, requested_live_quota=live_quota)


def cmd_worktree(argv: list[str]) -> int:
    return _run_script("harness/worktree_clean.py", argv)


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = sys.argv[1:] if argv is None else list(argv)

    reexec_rc = _maybe_reexec(ROOT, args)
    if reexec_rc is not None:
        return reexec_rc

    ver_rc = _check_python_version()
    if ver_rc != 0:
        return ver_rc

    if not args:
        return cmd_status([])
    if args == ["--json"]:
        return cmd_status(["--json"])
    if args[0] in ("-h", "--help"):
        print(USAGE, end="")
        return 0

    sub, rest = args[0], args[1:]
    handlers = {
        "status": cmd_status,
        "start": cmd_start,
        "check": cmd_check,
        "doctor": cmd_doctor,
        "upgrade": cmd_upgrade,
        "models": cmd_models,
        "report": cmd_report,
        "board": cmd_board,
        "worktree": cmd_worktree,
        "wt": cmd_worktree,
    }
    handler = handlers.get(sub)
    if handler is None:
        print(f"오류: 알 수 없는 명령입니다: {sub}\n", file=sys.stderr)
        print(USAGE, end="", file=sys.stderr)
        return 2
    return handler(rest)


if __name__ == "__main__":
    sys.exit(main())
