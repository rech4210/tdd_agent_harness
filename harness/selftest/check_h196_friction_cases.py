"""하네스 자기 검사: WO-H196 소비 쪽 마찰 — run_gates 안내 문구와 도구 없음 처리.

FR01 · FR02  run(): 없는 도구는 트레이스백이 아니라 exit 127 + 안내, 있는 명령은 그대로
FR03         G3 보고서 없음 → `--only G2,G3` 안내
FR04 · FR05  G1 위반이 있을 때만 config/architecture.toml 안내
FR06         없는 슬라이스 ID → 사람 소유 파일 등록 순서 안내(종료 코드 2 유지)
FR07 ~ FR11  슬라이스 없이 GT 를 돌릴 때만 릴리스 기준 알림 1회(stderr) (--only · 피드백에 GT 가 없으면 없음)
FR12         실행 단계의 다른 OSError 도 127
FR13 ~ FR15  변이 게이트: 127 이면 남은 통계로 통과하지 않음

게이트를 실제로 돌리지 않는다 — main() 은 없는 슬라이스 · 없는 기준 커밋으로 판정 전에 끝나는 경로만 쓴다.

사용: python harness/selftest/check_h196_friction_cases.py
"""

from __future__ import annotations

import contextlib
import io
import shutil
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "harness"), str(ROOT)]
import run_gates  # noqa: E402  (모듈을 불러오기만 한다)

NOTICE = "슬라이스 범위 없이 돌립니다(릴리스 기준)"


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
    saved = {k: getattr(run_gates, k) for k in ("SLICES", "ARCHITECTURE", "ROOT", "ADAPTER", "check_architecture")}
    try:
        # FR01 · FR02 — 도구 없음
        try:
            code, out = run_gates.run(["h196-no-such-tool-xyz", "--version"])
            ok = code == 127 and "도구 없음" in out and "h196-no-such-tool-xyz" in out and "doctor" in out
            rows.append(("FR01 없는 도구 → exit 127 + 도구 없음 · doctor 안내 (트레이스백 없음)", ok, f"{code} {out[:90]}"))
        except Exception as e:  # noqa: BLE001 — Red 에서는 예외가 곧 실패 사유
            rows.append(("FR01 없는 도구 → exit 127 + 도구 없음 · doctor 안내 (트레이스백 없음)", False, f"예외 {type(e).__name__}: {e}"[:110]))
        code, out = run_gates.run(["python", "-c", "print('h196-ok')"])
        rows.append(("FR02 있는 명령은 그대로 실행 · 출력", code == 0 and "h196-ok" in out, f"{code} {out[:60]}"))

        # FR03 — G3 단독
        ok, d = run_gates.coverage_gate({"report": str(tmp / "nope.json"), "min_branch_percent": {"src": 100}})
        rows.append(("FR03 G3 보고서 없음 → --only G2,G3 안내 (판정은 실패 유지)", not ok and "--only G2,G3" in d, d[:110]))

        # FR04 · FR05 — G1 안내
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

        # FR06 ~ FR08 — main() 의 슬라이스 안내
        slices = tmp / "slices.toml"
        slices.write_text('[slice.A]\ntitle = "a"\nfiles = ["src/a.py"]\n', encoding="utf-8")
        run_gates.SLICES = slices
        rc, out, err = call_main(["--role", "implementer", "--base", "HEAD", "--slice", "NOPE"])
        text = out + err
        order = [text.find(s) for s in ("new_slice.py", "config/slices.toml", "config/assignments.toml", "config/architecture.toml")]
        ok = rc == 2 and all(i >= 0 for i in order) and order == sorted(order) and "NOPE" in text
        rows.append(("FR06 없는 슬라이스 → 종료 2 + 등록 순서(new_slice → slices → assignments → architecture)", ok,
                     f"rc={rc} {order} {text.replace(chr(10), ' | ')[:80]}"))
        # 없는 기준 커밋으로 판정 직전(기준 커밋 풀기)에서 끝낸다 — 알림은 그보다 앞에서 정해진다
        bad = "h196-no-such-ref"
        rc, out, err = call_main(["--role", "implementer", "--base", bad])
        ok = rc == 2 and err.count(NOTICE) == 1 and "--slice" in err and NOTICE not in out
        rows.append(("FR07 슬라이스 없음 · GT 포함 → stderr 알림 정확히 1회 (stdout 불변)", ok, f"rc={rc} {err.replace(chr(10), ' | ')[:90]}"))
        rc, out, err = call_main(["--role", "implementer", "--base", bad, "--slice", "A"])
        rows.append(("FR08 슬라이스 지정 → 알림 없음", rc == 2 and NOTICE not in out + err, f"rc={rc} {err[:80]}"))
        rc, out, err = call_main(["--role", "implementer", "--base", bad, "--only", "G2"])
        rows.append(("FR09 슬라이스 없음 · --only 에 GT 없음 → 알림 없음", rc == 2 and NOTICE not in out + err, f"rc={rc} {err[:80]}"))
        rc, out, err = call_main(["--role", "implementer", "--base", bad, "--only", "G2,GT"])
        rows.append(("FR10 슬라이스 없음 · --only 에 GT 포함 → 알림 1회", rc == 2 and err.count(NOTICE) == 1 and NOTICE not in out, f"rc={rc} {err[:80]}"))
        rc, out, err = call_main(["--role", "implementer", "--base", bad, "--feedback"])
        rows.append(("FR11 피드백(feedback_gates 에 GT 없음) → 알림 없음", rc == 2 and NOTICE not in out + err, f"rc={rc} {err[:80]}"))

        # FR12 — 실행 단계의 다른 OSError(권한)도 트레이스백 없이 127
        real_run = run_gates.subprocess.run

        def deny(*a, **k):
            raise PermissionError(13, "denied")
        run_gates.subprocess.run = deny
        try:
            code, out = run_gates.run(["python", "-c", "pass"])
            rows.append(("FR12 PermissionError → exit 127 (트레이스백 없음)", code == 127, f"{code} {out[:80]}"))
        except Exception as e:  # noqa: BLE001
            rows.append(("FR12 PermissionError → exit 127 (트레이스백 없음)", False, f"예외 {type(e).__name__}"))
        finally:
            run_gates.subprocess.run = real_run

        # FR13 · FR14 — 변이 게이트: 도구를 못 돌리면(127) 남은 통계로 통과하지 않는다
        from adapters.python import adapter as py_adapter
        orig_py_root = py_adapter.ROOT
        py_adapter.ROOT = tmp
        try:
            stats = tmp / "mutmut-stats.json"
            stats.write_text('{"total": 1, "killed": 1}', encoding="utf-8")
            g6 = {"run": ["mutmut", "run"], "stats": ["mutmut", "export-cicd-stats"], "stats_file": "mutmut-stats.json"}
            # 실행만 127, 통계 명령은 성공 — 실행 쪽 검사가 없으면 지난 통계로 통과한다 (r2 N1)
            res = py_adapter.run_mutation(g6, lambda cmd: (0, "") if "export-cicd-stats" in " ".join(cmd) else (127, "도구 없음: mutmut"), {})
            rows.append(("FR13 변이 실행 127 + 지난 통계 남음 → error (지난 통계로 통과 안 함)", "error" in res and "counts" not in res, str(res)[:90]))
            res = py_adapter.run_mutation(g6, lambda cmd: (127, "없음") if "export-cicd-stats" in " ".join(cmd) else (0, ""), {})
            rows.append(("FR14 통계 명령 127 → error", "error" in res and "counts" not in res, str(res)[:90]))

            def _fr15_run(cmd):
                if "export-cicd-stats" in " ".join(cmd):
                    stats.write_text('{"total": 1, "killed": 1}', encoding="utf-8")
                    return 0, ""
                return 1, "survived"

            res = py_adapter.run_mutation(g6, _fr15_run, {})
            rows.append(("FR15 변이 실행 1(생존 변이) → 지금처럼 통계로 판정", res.get("counts", {}).get("killed") == 1, str(res)[:90]))
        finally:
            py_adapter.ROOT = orig_py_root

        # H231-U15: config/slices.toml 누락 · 문법 오류 시 트레이스백 없이 종료 2 + 오류 안내
        slices_path = run_gates.SLICES
        orig_slices_txt = slices_path.read_text(encoding="utf-8") if slices_path.is_file() else None
        try:
            slices_path.unlink(missing_ok=True)
            rc_ms, out_ms, err_ms = call_main(["--role", "implementer", "--base", "HEAD", "--slice", "WO-99"])
            txt_ms = out_ms + err_ms
            slices_path.write_text("[slice.bad\n", encoding="utf-8", newline="\n")
            rc_bd, out_bd, err_bd = call_main(["--role", "implementer", "--base", "HEAD", "--slice", "WO-99"])
            txt_bd = out_bd + err_bd
            slices_path.write_text("[[slice.WO-99]]\ntitle = \"list-not-dict\"\n", encoding="utf-8", newline="\n")
            rc_ls, out_ls, err_ls = call_main(["--role", "implementer", "--base", "HEAD", "--slice", "WO-99"])
            txt_ls = out_ls + err_ls
        finally:
            if orig_slices_txt is not None:
                slices_path.write_text(orig_slices_txt, encoding="utf-8", newline="\n")
            else:
                slices_path.unlink(missing_ok=True)
        rows.append((
            "H231-U15 slices.toml 누락·문법 오류·비-dict([[slice.WO-99]]) 시 --slice 실행 → 트레이스백 없이 종료 2 + 안내",
            rc_ms == 2 and "Traceback" not in txt_ms and "config/slices.toml" in txt_ms
            and rc_bd == 2 and "Traceback" not in txt_bd and "config/slices.toml" in txt_bd
            and rc_ls == 2 and "Traceback" not in txt_ls and "dict" in txt_ls,
            f"miss={rc_ms}/{txt_ms[:80]!r} bad={rc_bd}/{txt_bd[:80]!r} list={rc_ls}/{txt_ls[:100]!r}",
        ))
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
