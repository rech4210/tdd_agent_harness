"""하네스 자기 검사: WO-H199 — 변이 설정 불일치 메시지가 '고칠 내용'을 그대로 출력 (인계 C2 ①, 사용자 결정 "나").

근거: 측정 A 에서 슬라이스마다 사람이 pyproject.toml 의 [tool.mutmut] 을 손으로 고쳤다(사람 지점). 사용자 결정
(2026-12-14): 판정 때 자동 주입은 하지 않는다 — 사람 소유 설정과 불일치 대조 구조는 유지하고, 불일치 메시지에
붙여 넣을 수 있는 고칠 내용을 출력한다.

계약
H01  불일치 → 메시지에 다른 키 목록 + '고칠 내용' + 붙여 넣을 [tool.mutmut] 표. 그 표를 tomllib 로 읽으면
     tool.mutmut == {기존 키 중 슬라이스 밖 키} ∪ {슬라이스 값}
H02  슬라이스 밖 기존 키(예: debug)는 표에 그대로 남는다
H03  일치 → 빈 문자열 (회귀 방지)
H04  pyproject.toml 없음 → 예외 없이 메시지('없다') + 표
H05  [tool.mutmut] 표 없음 → 예외 없이 메시지 + 표(슬라이스 값만)
H06  pyproject.toml 을 TOML 로 읽을 수 없음 → 예외 없이 메시지('읽을 수 없다'), 표는 슬라이스 값만 — 판정 실패 유지
H07  따옴표 · 역슬래시 · 비 ASCII · 숫자 · 참거짓 값도 표가 그대로 읽힌다(왕복)
H08  run_gates.mutation_gate: 출처(슬라이스 ID · config/slices.toml)를 메시지에 붙이고 실패 유지, 변이 도구는 돌지 않음
H09  run_gates main 이 슬라이스의 mutation_config 와 함께 출처를 넘긴다(구문 트리 검사)
H10 ~ H14 (AGY 적대 검토 r1): 직렬화 왕복(DEL · 날짜 · 특수 키 · 중첩), 타입 엄격 비교, 비-표 tool, 읽기 실패 문구, 하위 표 주의
H15 ~ H19 (AGY 적대 검토 r2): 길이 다른 목록, tool.mutmut 비-표, DEL 키 · 시각, 하위 표 따옴표 키, nan; H09 는 대입식을 평가해 슬라이스 ID 가 들어가는지 본다

사용: python harness/selftest/check_h199_mutation_config_hint_cases.py
"""

from __future__ import annotations

import ast
import re
import shutil
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "harness"), str(ROOT)]
import run_gates  # noqa: E402

AD = run_gates.ADAPTER
EXPECTED = {"source_paths": ["src/demo/a.py", "src/demo/b.py"],
            "pytest_add_cli_args_test_selection": ["tests/unit/test_a.py"]}


def same(a: object, b: object) -> bool:
    """타입까지 같은 값인지 (0 과 False, 4 와 4.0 을 구분한다)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    return a == b


def block_of(msg: str) -> dict | None:
    """메시지에서 '[tool.mutmut]' 만 있는 줄(표 머리)부터 끝까지를 TOML 로 읽어 tool.mutmut 표를 돌려준다.
    문장 안의 '[tool.mutmut]' 언급은 표가 아니다."""
    m = re.search(r"(?m)^\[tool\.mutmut\]$", msg)
    if not m:
        return None
    i = m.start()
    try:
        return tomllib.loads(msg[i:]).get("tool", {}).get("mutmut")
    except tomllib.TOMLDecodeError:
        return None


def main() -> int:
    rows: list[tuple[str, bool, str]] = []
    tmp = Path(tempfile.mkdtemp(prefix="h199-case-"))
    saved = AD.PYPROJECT
    try:
        py = tmp / "pyproject.toml"
        AD.PYPROJECT = py

        py.write_text('[project]\nname = "demo"\n\n[tool.mutmut]\nsource_paths = ["src/demo/old.py"]\n'
                      'debug = true\n', encoding="utf-8")
        try:
            msg = AD.mutation_config_mismatch(EXPECTED)
        except Exception as e:  # noqa: BLE001
            msg = f"예외 {type(e).__name__}: {e}"
        got = block_of(msg)
        rows.append(("H01 불일치 → 키 목록(줄 단위) + 고칠 내용 + 왕복되는 [tool.mutmut] 표",
                     "  source_paths: pyproject=['src/demo/old.py']" in msg
                     and "  pytest_add_cli_args_test_selection: pyproject=None" in msg  # r1 V1: 목록 자체를 단언
                     and "고칠 내용" in msg and got is not None
                     and all(got.get(k) == v for k, v in EXPECTED.items()), msg.replace("\n", " | ")[:140]))
        rows.append(("H02 슬라이스 밖 기존 키(debug)는 표에 남는다",
                     got is not None and got.get("debug") is True and set(got) == set(EXPECTED) | {"debug"},
                     f"keys={sorted(got) if got else None}"))

        py.write_text('[tool.mutmut]\nsource_paths = ["src/demo/a.py", "src/demo/b.py"]\n'
                      'pytest_add_cli_args_test_selection = ["tests/unit/test_a.py"]\ndebug = true\n', encoding="utf-8")
        rows.append(("H03 일치 → 빈 문자열", AD.mutation_config_mismatch(EXPECTED) == "", ""))

        for cid, setup, word in [("H04 pyproject.toml 없음", None, "없다"),
                                 ("H05 [tool.mutmut] 표 없음", '[project]\nname = "demo"\n', "[tool.mutmut]"),
                                 ("H06 TOML 로 읽을 수 없음", "[tool.mutmut\nsource_paths = [\n", "읽을 수 없다")]:
            if setup is None:
                py.unlink(missing_ok=True)
            else:
                py.write_text(setup, encoding="utf-8")
            try:
                msg = AD.mutation_config_mismatch(EXPECTED)
                got = block_of(msg)
                ok = (bool(msg) and word in msg and "고칠 내용" in msg and got is not None
                      and got == EXPECTED)
                detail = msg.replace("\n", " | ")[:120]
            except Exception as e:  # noqa: BLE001
                ok, detail = False, f"예외 {type(e).__name__}: {e}"[:120]
            rows.append((f"{cid} → 예외 없이 '{word}' 안내 + 슬라이스 값 표", ok, detail))

        tricky = {"source_paths": ['src/데모/"q".py', "src\\win\\p.py"], "max_children": 4, "debug": False,
                  "runner": "python -m pytest -x"}
        py.write_text("[tool.mutmut]\n", encoding="utf-8")
        msg = AD.mutation_config_mismatch(tricky)
        got = block_of(msg)
        rows.append(("H07 따옴표 · 역슬래시 · 비 ASCII · 숫자 · 참거짓 값 왕복(타입까지)", same(got, tricky), f"got={got}"))

        # ---- AGY 적대 검토 r1 대응 ----
        import datetime as dt
        hard = {"source_paths": ["a\x7fb", "tab\there", "nl\nx"], "with space": 1, "a.b": "dot", "키": "한글",
                "nested": {"x y": [1, 2], "f": 1.5, "on": True}, "empty": [], "ratio": 0.25,
                "day": dt.date(2026, 12, 14), "at": dt.datetime(2026, 12, 14, 6, 30, tzinfo=dt.timezone.utc)}
        py.write_text("[tool.mutmut]\n", encoding="utf-8")
        try:
            msg = AD.mutation_config_mismatch(hard)
            got = block_of(msg)
            ok, detail = same(got, hard), f"got={str(got)[:90]}"
        except Exception as e:  # noqa: BLE001
            ok, detail = False, f"예외 {type(e).__name__}: {e}"[:100]
        rows.append(("H10 DEL · 제어 문자 · 공백 · 점 · 비 ASCII 키 · 중첩 표 · 빈 목록 · 실수 · 날짜 · 시각 왕복 (F02 · F03 · V3 · V4)",
                     ok, detail))

        for i, (have, want) in enumerate([("debug = 0", {"debug": False}), ("max_children = true", {"max_children": 1}),
                                          ("ratio = 4.0", {"ratio": 4}), ("p = [1]", {"p": [True]}),
                                          ('n = {a = 1}', {"n": {"a": True}})]):
            py.write_text(f"[tool.mutmut]\n{have}\n", encoding="utf-8")
            msg = AD.mutation_config_mismatch(want)
            rows.append((f"H11-{i} 값은 같아 보여도 타입이 다르면 불일치({have} vs {want}) — 거짓 통과 없음 (F04)",
                         msg != "" and same(block_of(msg), want), msg.replace("\n", " | ")[:80]))

        py.write_text("tool = 1\n", encoding="utf-8")
        try:
            msg = AD.mutation_config_mismatch(EXPECTED)
            ok = "표가 아니다" in msg and same(block_of(msg), EXPECTED)
        except Exception as e:  # noqa: BLE001
            ok, msg = False, f"예외 {type(e).__name__}"
        rows.append(("H12 tool = 1(비-표) → 예외 없이 안내 + 표 (F01)", ok, msg.replace("\n", " | ")[:80]))

        py.write_text("[project\n[tool.mutmut]\ndebug = true\n", encoding="utf-8")
        msg = AD.mutation_config_mismatch(EXPECTED)
        rows.append(("H13 읽기 실패 → '그대로 두었다' 문구 없음, '기존 키는 직접 옮긴다' 안내 (F05)",
                     "그대로 두었다" not in msg and "직접 옮긴다" in msg, msg.replace("\n", " | ")[:90]))

        py.write_text('[tool.mutmut]\nsource_paths = ["x"]\n\n[tool.mutmut.extra]\nflag = true\n', encoding="utf-8")
        msg = AD.mutation_config_mismatch(EXPECTED)
        rows.append(("H14 기존 하위 표가 있으면 '[tool.mutmut.extra] 절은 지운다' 주의 (F06)",
                     "[tool.mutmut.extra]" in msg and "지운다" in msg, msg.replace("\n", " | ")[:90]))

        # ---- AGY 적대 검토 r2 대응 ----
        py.write_text('[tool.mutmut]\nsource_paths = ["src/demo/a.py"]\n', encoding="utf-8")
        msg = AD.mutation_config_mismatch({"source_paths": ["src/demo/a.py", "src/demo/b.py"]})
        py.write_text('[tool.mutmut]\nsource_paths = ["src/demo/a.py", "src/demo/b.py"]\n', encoding="utf-8")
        msg2 = AD.mutation_config_mismatch({"source_paths": ["src/demo/a.py"]})
        rows.append(("H15 앞 원소가 같고 길이만 다른 목록(짧음 · 김 양방향) → 불일치 (r2 V6 · r3 V13)",
                     msg != "" and msg2 != "", repr(msg2)[:60]))

        for i, text in enumerate(["[tool]\nmutmut = 1\n", "[[tool.mutmut]]\nx = 1\n"]):
            py.write_text(text, encoding="utf-8")
            try:
                msg = AD.mutation_config_mismatch(EXPECTED)
                ok = "표가 아니다" in msg and same(block_of(msg), EXPECTED)
            except Exception as e:  # noqa: BLE001
                ok, msg = False, f"예외 {type(e).__name__}"
            rows.append((f"H16-{i} tool.mutmut 비-표({text.splitlines()[-1]}) → 예외 없이 안내 + 표 (r2 V7)",
                         ok, msg.replace("\n", " | ")[:80]))

        edge = {"del\x7fkey": 1, "at_time": dt.time(6, 30, 15), "zero": 0.0}
        py.write_text("[tool.mutmut]\n", encoding="utf-8")
        try:
            got = block_of(AD.mutation_config_mismatch(edge))
            ok, detail = same(got, edge), f"got={got}"
        except Exception as e:  # noqa: BLE001
            ok, detail = False, f"예외 {type(e).__name__}"
        rows.append(("H17 DEL 키 · datetime.time 왕복 (r2 V8 · V9)", ok, detail[:90]))

        py.write_text('[tool.mutmut]\nsource_paths = ["x"]\n\n[tool.mutmut."a.b"]\nflag = true\n', encoding="utf-8")
        msg = AD.mutation_config_mismatch(EXPECTED)
        rows.append(("H18 점 · 공백 하위 표 이름은 따옴표 키로 안내([tool.mutmut.\"a.b\"]) (r2 N02)",
                     '[tool.mutmut."a.b"]' in msg, msg.replace("\n", " | ")[:90]))

        py.write_text("[tool.mutmut]\nx = nan\n", encoding="utf-8")
        nan_vs_num = AD.mutation_config_mismatch({"x": 1.0})
        py.write_text("[tool.mutmut]\nx = 1.5\n", encoding="utf-8")
        same_float = AD.mutation_config_mismatch({"x": 1.5})
        rows.append(("H19b nan vs 1.0 → 불일치, 1.5 vs 1.5 → 일치 (r3 V11 · V12)",
                     nan_vs_num != "" and same_float == "", f"{nan_vs_num[:30]!r} / {same_float!r}"))
        py.write_text("[tool.mutmut]\nx = nan\n", encoding="utf-8")
        rows.append(("H19 양쪽 nan → 일치(빈 문자열) (r2 N03)",
                     AD.mutation_config_mismatch({"x": float("nan")}) == "", ""))

        py.write_text('[tool.mutmut]\nsource_paths = ["src/demo/old.py"]\n', encoding="utf-8")
        calls: list[str] = []
        saved_run = AD.run_mutation
        AD.run_mutation = lambda *a, **k: calls.append("run") or {"counts": {}}
        try:
            ok, detail = run_gates.mutation_gate({"id": "G6", "expected_tool_config": EXPECTED,
                                                  "expected_tool_config_source": "config/slices.toml [slice.WO-07]"})
        finally:
            AD.run_mutation = saved_run
        rows.append(("H08 mutation_gate: 출처(슬라이스 ID · config/slices.toml) 표시, 실패 유지, 변이 도구 미실행",
                     not ok and "WO-07" in detail and "config/slices.toml" in detail and "고칠 내용" in detail
                     and not calls, detail.replace("\n", " | ")[:120]))

        # H09: run_gates 가 슬라이스의 mutation_config 를 넘길 때 출처도 함께 넘긴다 — 구문 트리로 확인
        # (주석 · 문자열 속 글자는 세지 않는다, r1 V5). main 을 끝까지 돌리지 않는 구조 검사라는 한계는 WO 에 적었다
        tree = ast.parse((ROOT / "harness" / "run_gates.py").read_text(encoding="utf-8"))
        found = False
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and "mutation_config" in ast.unparse(node.test):
                for st in node.body:
                    if (isinstance(st, ast.Assign) and len(st.targets) == 1
                            and ast.unparse(st.targets[0]) == "gate['expected_tool_config_source']"
                            and "args.slice" in ast.unparse(st.value)):
                        # 대입식을 실제로 평가한다 — f 접두사 누락 등으로 ID 가 안 들어가면 잡힌다 (r2 V10)
                        from types import SimpleNamespace
                        try:
                            val = eval(compile(ast.Expression(st.value), "<h09>", "eval"),  # noqa: S307
                                       {}, {"args": SimpleNamespace(slice="WO-H09X")})
                        except Exception:  # noqa: BLE001
                            val = ""
                        found = isinstance(val, str) and val == "config/slices.toml [slice.WO-H09X].mutation_config"  # r3 V14: 전체 일치
        rows.append(("H09 run_gates main: mutation_config 분기 안에서 expected_tool_config_source 에 슬라이스 ID 대입(구문 트리)",
                     found, ""))
    finally:
        AD.PYPROJECT = saved
        shutil.rmtree(tmp, ignore_errors=True)

    all_good = True
    for name, good, detail in rows:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}{('  — ' + detail) if detail else ''}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
