"""검사 실행기: config/gates.toml 의 검사를 순서대로 돌리고 결과를 기록한다 (WO-H329 에서 줄임).

  python harness/run_gates.py --role implementer --base <커밋> --wo <일감> --only G1,G2 [--keep-going]
  python harness/run_gates.py --feedback ...      # 맡긴 작업 폴더에서 중간 확인 (adapters/tools/delegate_feedback.py)

아는 종류는 셋이다: 명령(cmd · cmds) · architecture · coverage. 없어진 옛 절차의 검사(역할 배정 · 잠금 · 추적성 · 헌법 · 변이)가
설정에 남아 있으면 건너뛰고 알려 준다. 종료 코드: 0 통과 · 1 실패 · 2 사용법이나 설정 오류.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import textio  # noqa: E402
from adapter_loader import load_adapter  # noqa: E402
from arch import check_architecture  # noqa: E402
from events import ledger_root, log_event  # noqa: E402
from paths import ARCHITECTURE, GATES, ROOT, SLICES  # noqa: E402

try:  # 현황판 기록은 곁일이다. 고장 나거나 없어도 검사 결과가 달라지지 않는다
    import live_runs
except Exception:
    live_runs = None  # type: ignore[assignment]

REPORT = ROOT / "reports" / "gate_report.json"
FEEDBACK_REPORT = ROOT / "reports" / "feedback_report.json"
RETIRED = ("traceability", "mutation")
RETIRED_SCRIPTS = frozenset({
    "harness/approvals.py",
    "harness/check_assignments.py",
    "harness/check_protected_paths.py",
    "harness/cli.py",
    "harness/constitution.py",
    "harness/decisions.py",
    "harness/evidence.py",
    "harness/execution.py",
    "harness/finish_work.py",
    "harness/kpi.py",
    "harness/mark.py",
    "harness/mutation_summary.py",
    "harness/preflight_gates.py",
    "harness/prepush.py",
    "harness/preset_check.py",
    "harness/review_continue.py",
    "harness/role_handover.py",
    "harness/roles.py",
    "harness/slice_graph.py",
    "harness/slice_rebase.py",
    "harness/test_meaning.py",
    "harness/test_priority.py",
    "harness/traceability.py",
    "harness/usage.py",
    "harness/workspace.py",
})
ADAPTER = load_adapter()


def _decode_proc_bytes(raw: bytes | str | None) -> str:
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace").lstrip("\ufeff")
    if b"\x00" in raw and len(raw) >= 4:
        odd_zeros = sum(1 for i in range(1, len(raw), 2) if raw[i] == 0)
        even_zeros = sum(1 for i in range(0, len(raw), 2) if raw[i] == 0)
        if odd_zeros / (len(raw) // 2) >= 0.3 and odd_zeros > even_zeros:
            return raw.decode("utf-16-le", errors="replace").lstrip("\ufeff").replace("\x00", "")
    return raw.decode("utf-8", errors="replace")


def _matches_cov_prefix(name: str, prefix: str) -> bool:
    if os.name == "nt":
        name = name.lower()
        prefix = prefix.lower()
    pref_boundary = prefix.rstrip("/") + "/"
    return name == prefix or name.startswith(pref_boundary)


def coverage_gate(gate: dict) -> tuple[bool, str]:
    path = ROOT / gate["report"]
    if not path.exists():
        return False, f"커버리지 보고서 없음: {gate['report']} (G2 가 먼저 돌아야 한다 — 단독으로 볼 때는 --only G2,G3)"
    try:
        files = ADAPTER.read_coverage(path)  # 정규화: {파일: branches_total · branches_covered · lines_total · lines_covered}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, LookupError, NotImplementedError) as e:
        return False, f"커버리지 보고서를 읽을 수 없다 ({gate['report']}): {e}"
    lines, ok = [], True
    for prefix, minimum in gate["min_branch_percent"].items():
        total = covered = stmts = run_stmts = 0
        matched = False
        for name, data in files.items():
            if _matches_cov_prefix(name, prefix):
                matched = True
                total += data["branches_total"]
                covered += data["branches_covered"]
                stmts += data["lines_total"]
                run_stmts += data["lines_covered"]
        if not matched:
            ok = False
            lines.append(f"{prefix}: 측정 기록 없음 (파일이 없거나 import 되지 않음) → 실패")
            continue
        if total == 0:
            # 분기가 없는 파일(Enum, 예외 정의 등)은 줄 커버리지로 판정한다. 0줄이면 실패
            if stmts == 0:
                ok = False
                lines.append(f"{prefix}: 분기 0개 · 문장 0개 → 실패")
                continue
            pct = 100.0 * run_stmts / stmts
            passed = pct >= minimum
            ok &= passed
            lines.append(f"{prefix}: 분기 없음, 줄 {pct:.1f}% (기준 {minimum}%) {'통과' if passed else '실패'}")
            continue
        pct = 100.0 * covered / total
        passed = pct >= minimum
        ok &= passed
        lines.append(f"{prefix}: {pct:.1f}% (기준 {minimum}%) {'통과' if passed else '실패'}")
    if "min_function_percent" in gate:
        for prefix, minimum in gate["min_function_percent"].items():
            matched = [(n, d) for n, d in files.items() if _matches_cov_prefix(n, prefix)]
            if not matched:
                ok = False
                lines.append(f"{prefix}: 측정 기록 없음 (파일이 없거나 import 되지 않음) → 실패")
                continue
            missing = [n for n, d in matched if "functions_total" not in d]
            if missing:
                ok = False
                lines.append(f"{prefix}: 함수 측정 없음 ({', '.join(missing)}) → 실패")
                continue
            funcs = [d["functions_total"] for _, d in matched]
            if sum(funcs) == 0:
                ok = False
                lines.append(f"{prefix}: 함수 측정 없음 → 실패")
                continue
            f_total = sum(funcs)
            f_cov = sum(d.get("functions_covered", 0) for _, d in matched)
            pct = 100.0 * f_cov / f_total
            passed = pct >= minimum
            ok &= passed
            lines.append(f"{prefix}: 함수 {pct:.1f}% (기준 {minimum}%) {'통과' if passed else '실패'}")
            excluded_fns = []
            for _, d in matched:
                for fn_name in d.get("functions_excluded", []):
                    if fn_name not in excluded_fns:
                        excluded_fns.append(fn_name)
            if excluded_fns:
                lines.append(f"제외로 측정 안 된 함수: {', '.join(excluded_fns)}")
    return ok, "\n".join(lines)


def architecture_gate(gate: dict) -> tuple[bool, str]:
    """K8: 어댑터가 소스에서 사실(import · 사용 이름 · 동적 접근)을 추출하고, Core 가 설정의 레이어 규칙을 적용한다.
    게이트 설정의 키(only_layers, never_import_from, checks 등)는 architecture.toml 의 값을 덮어쓴다 (슬라이스 범위)."""
    import_graph_fn = getattr(ADAPTER, "import_graph", None)
    if not callable(import_graph_fn) or not getattr(ADAPTER, "SUPPORTS_IMPORT_GRAPH", True):
        return False, "현재 어댑터는 아키텍처 검사를 지원하지 않는다 — config/gates.toml 설정을 확인한다 (H10)"
    if not ARCHITECTURE.exists():
        return False, f"아키텍처 설정 없음: {ARCHITECTURE.relative_to(ROOT).as_posix()}"
    cfg = tomllib.loads(ARCHITECTURE.read_text(encoding="utf-8"))["architecture"]
    cfg = {**cfg, **{k: v for k, v in gate.items() if k in {"only_layers", "never_import_from", "checks"}}}
    src = ROOT / gate.get("src", "src")
    pkg = src / cfg["package"]
    if not pkg.is_dir():
        return False, f"소스 패키지 없음: {pkg.relative_to(ROOT).as_posix()} (Red 상태라면 정상)"
    tops = {d.name for d in pkg.iterdir() if d.is_dir() and not d.name.startswith(("_", "."))}
    try:
        graph = import_graph_fn(src)
    except NotImplementedError as e:
        return False, f"현재 어댑터는 아키텍처 검사를 지원하지 않는다: {e}"
    ok, bad = check_architecture(cfg, graph, tops)
    detail = f"위반 {len(bad)}건" + ("\n" + "\n".join(bad[:30]) if bad else "")
    if not ok:
        # WO-H196 F3: 어디를 고치는지 — 레이어 규칙은 사람 소유 설정이다
        detail += "\n안내: 레이어 · 허용 import 규칙은 config/architecture.toml (사람 소유, H10)"
    return ok, detail


def test_report_check(gate: dict) -> tuple[bool, str]:
    """C4: 종료 코드만 믿지 않는다. JUnit XML(언어 간 표준 형식)로 테스트 수 · 실패 · 건너뜀을 확인한다.
    테스트 0개, 건너뛴 테스트, 실패가 있으면 실패다 (도구가 종료 코드 0 을 내도)."""
    path = ROOT / gate["test_report"]
    if not path.exists():
        return False, f"테스트 보고서 없음: {gate['test_report']}"
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError, LookupError, ValueError) as e:
        return False, f"테스트 보고서 XML 파싱 실패 ({gate['test_report']}): {e}"
    # testcase 요소를 직접 센다. 도구마다 testsuite 속성 · 중첩 방식이 달라(도구마다 다름) 속성 합계는 틀릴 수 있다
    cases = list(root.iter("testcase"))
    count = {"tests": len(cases)}
    for tag, key in (("failure", "failures"), ("error", "errors"), ("skipped", "skipped")):
        count[key] = sum(1 for c in cases if c.find(tag) is not None)
    ran = count["tests"] - count["skipped"]
    problems = []
    if count["failures"] or count["errors"]:
        problems.append(f"실패 {count['failures']} · 오류 {count['errors']}")
    if count["skipped"] > gate.get("allow_skipped", 0):
        problems.append(f"건너뛴 테스트 {count['skipped']}개")
    if ran < gate.get("min_tests", 1):
        problems.append(f"실행된 테스트 {ran}개 < 최소 {gate.get('min_tests', 1)}개")
    summary = f"테스트 보고서: 실행 {ran}, 실패 {count['failures']}, 오류 {count['errors']}, 건너뜀 {count['skipped']}"
    return not problems, summary + (" → " + "; ".join(problems) if problems else "")


def count_failed_cases(path: str | Path) -> int | None:
    """JUnit XML 보고서에서 failure 또는 error 자식을 가진 testcase 수를 센다. 파일이 없으면 None."""
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists() or not p.is_file():
        return None
    try:
        root = ET.parse(p).getroot()
        cases = list(root.iter("testcase"))
        return sum(1 for c in cases if c.find("failure") is not None or c.find("error") is not None)
    except Exception:
        return None


def git(*args: str) -> str:
    p = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.stdout.strip() if p.returncode == 0 else ""


def _infer_branch_wo() -> str:
    """--wo · --slice 가 비었을 때 현재 Git 브랜치에서 일감 식별자를 추론한다 (현황판 live 기록 전용)."""
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if not branch or branch == "HEAD":
        return ""
    m = re.match(r"^(?:slice|wo)/(WO-[A-Za-z0-9_-]+)$", branch, re.IGNORECASE)
    if m:
        return m.group(1)
    if branch.startswith("exp/") and len(branch) > 4:
        return branch
    return ""


def run(cmd: list[str], env: dict[str, str]) -> tuple[int, str]:
    core = len(cmd) > 1 and cmd[0] == "python" and cmd[1].replace("\\", "/").startswith("harness/")
    real = [sys.executable, "-B", *cmd[1:]] if core else ADAPTER.resolve_command(cmd)
    try:
        p = subprocess.run(real, cwd=ROOT, capture_output=True, stdin=subprocess.DEVNULL, env=env)
    except OSError as e:
        return 127, f"실행 불가: {real[0]} ({type(e).__name__}: {e}) — 도구 설치 상태는 python harness/doctor.py"
    return p.returncode, "\n".join((_decode_proc_bytes(p.stdout) + "\n" + _decode_proc_bytes(p.stderr)).strip().splitlines()[-30:])


def _is_protected_report(rel: str) -> bool:
    """판정 · 피드백 · 원장 보고서 경로와 겹치는지 확인한다."""
    try:
        target = (ROOT / rel).resolve()
    except OSError:
        return False
    protected = (
        REPORT.resolve(),
        FEEDBACK_REPORT.resolve(),
        (ROOT / "reports" / "events.jsonl").resolve(),
    )
    if target in protected:
        return True
    runs_dir = (ROOT / "reports" / "runs").resolve()
    return target == runs_dir or runs_dir in target.parents


def _gate_cov_reports(gate: dict) -> list[str]:
    cmds = gate.get("cmds") or ([gate["cmd"]] if gate.get("cmd") else [])
    out: list[str] = []
    for cmd in cmds:
        for a in cmd:
            if isinstance(a, str) and a.startswith("--cov-report=json:"):
                val = a.split(":", 1)[1]
                if val:
                    out.append(val)
    return out


def retired(gate: dict) -> bool:
    """옛 절차의 검사인가: 종류가 없어졌거나 삭제가 확인된 하네스 스크립트를 부른다."""
    cmd = gate.get("cmd") or []
    script = str(cmd[1]).replace("\\", "/") if len(cmd) > 1 else ""
    return gate.get("kind") in RETIRED or script in RETIRED_SCRIPTS


def one(gate: dict, args: argparse.Namespace, env: dict[str, str]) -> tuple[bool | None, str]:
    if retired(gate):
        return None, "옛 절차의 검사라 돌리지 않는다"
    missing = [k for k in gate.get("needs_env", ()) if not os.environ.get(k)]
    if missing:
        return None, "환경변수 없음: " + ", ".join(missing)
    if gate.get("kind") == "architecture":
        return architecture_gate(gate)
    if gate.get("kind") == "coverage":
        return coverage_gate(gate)
    if gate.get("kind"):
        return False, f"모르는 검사 종류: {gate['kind']}"
    for rel in (gate.get("test_report"), *(a.split(":", 1)[1] for a in gate.get("cmd", ()) if a.startswith("--cov-report=json:"))):
        if rel:  # 지난 실행의 보고서로 통과하지 않게 먼저 지운다
            (ROOT / rel).unlink(missing_ok=True)
    ok, out = True, []
    for cmd in gate.get("cmds") or [gate["cmd"]]:
        cmd = [c.format(base=args.base, role=args.role, slice=args.slice) for c in cmd]
        code, text = run(cmd, env)
        ok &= code == 0
        out.append(f"$ {' '.join(cmd)}  → exit {code}\n{text}")
    if ok and gate.get("test_report"):
        ok, text = test_report_check(gate)
        out.append(text)
    return ok, "\n".join(out)


def main() -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser(description="config/gates.toml 의 검사를 돌린다")
    ap.add_argument("--role", default="implementer")
    ap.add_argument("--base", default="HEAD")
    ap.add_argument("--wo", default="")
    ap.add_argument("--slice", default="")
    ap.add_argument("--only", default="", help="쉼표로 나눈 검사 이름. 없으면 전부")
    ap.add_argument("--keep-going", action="store_true")
    ap.add_argument("--feedback", action="store_true", help="기록을 남기지 않는 중간 확인")
    ap.add_argument("--no-live", action="store_true", help="현황판 실행 기록(runs.jsonl)을 남기지 않습니다 (HARNESS_LIVE_DISABLE=1)")
    ap.add_argument("--cause", default="", help=argparse.SUPPRESS)
    args = ap.parse_args()
    try:
        cfg = tomllib.loads(GATES.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"config/gates.toml 를 읽을 수 없다: {e}", file=sys.stderr)
        return 2
    gates, only = cfg.get("gate", []), [g.strip() for g in args.only.split(",") if g.strip()]
    if args.slice:
        try:
            loaded = tomllib.loads(SLICES.read_text(encoding="utf-8")).get("slice", {})
        except (OSError, ValueError) as e:
            print(f"오류: config/slices.toml 파싱 실패: {e}", file=sys.stderr)
            return 2
        slices = loaded if isinstance(loaded, dict) else {}
        if args.slice not in slices:
            print(f"슬라이스 없음: {args.slice}. 정의된 슬라이스: {sorted(slices)}", file=sys.stderr)
            return 2
        sl = slices[args.slice]
        if not isinstance(sl, dict):
            print(f"오류: config/slices.toml [slice.{args.slice}] 형식이 테이블(dict)이 아닙니다 ({type(sl).__name__}).", file=sys.stderr)
            return 2
        overrides = sl.get("override", {})
        if isinstance(overrides, dict):
            for gid, ovr in overrides.items():
                if isinstance(ovr, dict) and "id" in ovr and ovr["id"] != gid:
                    print(f"슬라이스 override 가 게이트 ID 를 바꿀 수 없습니다: {gid} -> {ovr['id']}", file=sys.stderr)
                    return 2
            merged_gates = []
            for g in gates:
                gid = g["id"]
                if gid in overrides and isinstance(overrides[gid], dict):
                    merged_gates.append({**g, **overrides[gid]})
                else:
                    merged_gates.append(dict(g))
            gates = merged_gates
    gate_ids = {g["id"] for g in gates}
    kinds_by_id = {g["id"]: g.get("kind", "") for g in gates}
    if not gates:
        print("없는 검사: 하나도 없음. config/gates.toml 을 본다", file=sys.stderr)
        return 2
    if args.feedback:
        fb_gates = cfg.get("harness", {}).get("feedback_gates")
        if fb_gates is not None:
            if not isinstance(fb_gates, list) or not fb_gates:
                print("feedback_gates 설정이 없거나 비어 있습니다.", file=sys.stderr)
                return 2
            fb_list = [str(g) for g in fb_gates]
            for gid in fb_list:
                if gid not in gate_ids:
                    print(f"feedback_gates 의 게이트 '{gid}' 가 gates.toml 에 정의되지 않았습니다.", file=sys.stderr)
                    return 2
                if kinds_by_id[gid] == "coverage":
                    print(f"feedback_gates 에 커버리지 종류 게이트 '{gid}' 를 포함할 수 없습니다.", file=sys.stderr)
                    return 2
            if only:
                outside = sorted(set(only) - set(fb_list))
                if outside:
                    print(f"--only 에 feedback_gates 밖의 게이트가 포함되어 있습니다: {outside}", file=sys.stderr)
                    return 2
            else:
                only = [g for g in fb_list if g]
    unknown = sorted(set(only) - gate_ids)
    if unknown:
        print(f"없는 검사: {', '.join(unknown)}. config/gates.toml 을 본다", file=sys.stderr)
        return 2
    chosen = [g for g in gates if (g["id"] in only if only else not (args.feedback and g.get("kind") in ("coverage", *RETIRED)))]
    if args.feedback:
        chosen = [g for g in chosen if g.get("kind") not in ("coverage", *RETIRED)]
        if not chosen:
            print("피드백으로 실행할 검사가 없습니다.", file=sys.stderr)
            return 2
        for g in chosen:
            for rel in [g.get("test_report"), *_gate_cov_reports(g)]:
                if rel and _is_protected_report(rel):
                    print(f"피드백 게이트의 보고서 경로가 판정 산출물과 겹칩니다: {rel}", file=sys.stderr)
                    return 2
    else:
        for g in gates:
            for rel in ([g["report"]] if g.get("kind") == "coverage" and g.get("report") else []) + ([g["test_report"]] if g.get("test_report") else []):
                (ROOT / rel).unlink(missing_ok=True)
    env = {**os.environ, **{k: str(v) for k, v in cfg.get("env", {}).items()}, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    if args.no_live:
        env["HARNESS_LIVE_DISABLE"] = "1"
    head, started = git("rev-parse", "HEAD"), datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    dirty = [ln for ln in git("status", "--porcelain").splitlines() if not ln[3:].startswith("reports/")]
    live = None
    live_wo = args.wo or args.slice or _infer_branch_wo() or None
    if not args.no_live:
        with contextlib.suppress(Exception):
            live = live_runs.start_run(ROOT, tool="run_gates", role="gate", wo=live_wo, workdir=ROOT,
                                       task=" · ".join(x for x in ("피드백 검사" if args.feedback else "게이트 판정", args.slice, ",".join(sorted(only))) if x),
                                       env=env)
    results, failed = [], []
    try:
        for g in chosen:
            t0 = time.monotonic()
            ok, detail = one(g, args, env)
            results.append({"id": g["id"], "name": g.get("name", g["id"]), "passed": ok, "seconds": round(time.monotonic() - t0, 1), "detail": detail})
            print(f"{g['id']} {'PASS' if ok else 'SKIP' if ok is None else 'FAIL'}  {g.get('name', '')}")
            if ok is False:
                failed.append({"id": g["id"], "name": g.get("name", ""), "cases": count_failed_cases(g["test_report"]) if g.get("test_report") else None})
                print("  " + "\n  ".join(detail.splitlines()[-8:]))
                if not args.keep_going:
                    break
    finally:
        done = len(results) == len(chosen) or bool(failed)
        kind = "FEEDBACK" if args.feedback else "PARTIAL" if args.only else "SLICE" if args.slice else "ALL"
        verdict = "PASS" if (done and not failed) else "FAIL"
        note = f"{kind} {verdict}" if done else "검사를 끝내지 못함"
        if live is not None:
            with contextlib.suppress(Exception):
                live_runs.end_run(live, status="ok" if done and not failed else "fail", failed=failed, note=note,
                                  skipped=[r["id"] for r in results if r["passed"] is None] or None, env=env)
    passed = not failed and len(results) == len(chosen)
    report = {"wo": args.wo, "slice": args.slice, "role": args.role, "base": args.base, "started": started, "passed": passed,
              "target_sha": head, "dirty": bool(dirty), "gates": results}
    path = FEEDBACK_REPORT if args.feedback else REPORT
    path.parent.mkdir(exist_ok=True)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    path.write_text(text, encoding="utf-8", newline="\n")
    table, cases = {r["id"]: r["passed"] for r in results}, [f["cases"] for f in failed if f["cases"] is not None]
    if args.feedback:
        log_event("feedback_run", wo=args.wo, slice=args.slice, role=args.role, passed=passed, gates=table)
    else:
        runs = ledger_root(ROOT) / "reports" / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        copy = runs / f"{started}_{args.wo or 'none'}_{args.role}_{os.getpid()}.json"
        copy.write_text(text, encoding="utf-8", newline="\n")
        log_event("gate_run", wo=args.wo, slice=args.slice, role=args.role, base=args.base, only=only, passed=passed, gates=table,
                  first_failed=failed[0]["id"] if failed else None, failed_cases=sum(cases) if cases else 0, target_sha=head,
                  skipped=[k for k, v in table.items() if v is None], seconds=round(sum(r["seconds"] for r in results), 1),
                  gate_seconds={r["id"]: r["seconds"] for r in results}, run_file=f"reports/runs/{copy.name}")
    print(f"\n보고서: {path.relative_to(ROOT).as_posix()}  →  {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
