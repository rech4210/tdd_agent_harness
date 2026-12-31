"""하네스 자기 검사: run_gates 안내 문구와 도구 없음 처리 (WO-H196 · WO-H329 축소)."""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "harness"), str(ROOT)]
import run_gates  # noqa: E402


def call_main(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    saved = sys.argv
    sys.argv = ["run_gates.py", *argv]
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = run_gates.main()
    finally:
        sys.argv = saved
    return rc, out.getvalue(), err.getvalue()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="h196-case-"))
    rows: list[tuple[str, bool, str]] = []
    saved = {k: getattr(run_gates, k) for k in ("GATES", "ARCHITECTURE", "ROOT", "ADAPTER", "check_architecture")}
    env = dict(os.environ)
    try:
        code, out = run_gates.run(["h196-no-such-tool-xyz", "--version"], env)
        rows.append(("FR01 없는 도구 → exit 127 + 실행 불가 · doctor.py 안내",
                     code == 127 and "실행 불가" in out and "doctor.py" in out, f"{code} {out[:90]}"))

        code, out = run_gates.run(["python", "-c", "print('h196-ok')"], env)
        rows.append(("FR02 있는 명령은 그대로 실행 · 출력", code == 0 and "h196-ok" in out, f"{code} {out[:60]}"))

        ok, d = run_gates.coverage_gate({"report": str(tmp / "nope.json"), "min_branch_percent": {"src": 100}})
        rows.append(("FR03 G3 보고서 없음 → --only G2,G3 안내 (판정은 실패 유지)", not ok and "--only G2,G3" in d, d[:110]))

        arch = tmp / "architecture.toml"
        arch.write_text('[architecture]\npackage = "demo"\n', encoding="utf-8")
        (tmp / "src" / "demo" / "core").mkdir(parents=True)
        run_gates.ARCHITECTURE = arch
        run_gates.ROOT = tmp
        run_gates.ADAPTER = types.SimpleNamespace(import_graph=lambda src: [])
        run_gates.check_architecture = lambda cfg, graph, tops: (False, ["[레이어] demo.core → csv (허용 아님)"])
        ok, d = run_gates.architecture_gate({"id": "G1"})
        rows.append(("FR04 G1 위반 → config/architecture.toml 안내 (판정 실패 유지)",
                     not ok and "config/architecture.toml" in d and "csv" in d, d.replace("\n", " | ")[:110]))
        run_gates.check_architecture = lambda cfg, graph, tops: (True, [])
        ok, d = run_gates.architecture_gate({"id": "G1"})
        rows.append(("FR05 G1 통과 → 안내 없음", ok and "architecture.toml" not in d, d[:110]))
        for k in ("ARCHITECTURE", "ROOT", "ADAPTER", "check_architecture"):
            setattr(run_gates, k, saved[k])

        real_run = run_gates.subprocess.run

        def deny(*a, **k):
            raise PermissionError(13, "denied")

        run_gates.subprocess.run = deny
        try:
            code, out = run_gates.run(["python", "-c", "pass"], env)
            rows.append(("FR12 PermissionError → exit 127 (트레이스백 없음)", code == 127, f"{code} {out[:80]}"))
        finally:
            run_gates.subprocess.run = real_run

        bad_gates = tmp / "bad_gates.toml"
        bad_gates.write_text("[harness\n", encoding="utf-8")
        run_gates.GATES = bad_gates
        rc, out, err = call_main(["--role", "implementer", "--base", "HEAD"])
        rows.append(("FR16 깨진 config/gates.toml → 트레이스백 없이 종료 2",
                     rc == 2 and "Traceback" not in err and "config/gates.toml" in err, f"rc={rc} {err[:90]}"))
    finally:
        for k, v in saved.items():
            setattr(run_gates, k, v)
        shutil.rmtree(tmp, ignore_errors=True)

    width = max(len(r[0]) for r in rows)
    for name, ok, info in rows:
        print(f"{'PASS' if ok else 'FAIL'}  {name.ljust(width)}  {info}")
    failed = [r for r in rows if not r[1]]
    print(f"\n{len(rows) - len(failed)}/{len(rows)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
