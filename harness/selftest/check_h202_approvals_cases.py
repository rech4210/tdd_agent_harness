"""WO-H202 승인 항목 · 예외 대조 사례 (사용자 결정 2026-12-14T22:24Z).

계약 (harness/approvals.py, step.py --check close 의 C8):
  python harness/approvals.py --wo WO-NN [--json]  → 종료 0 (막힘 없음) · 1 (막힘) · 2 (설정 오류)
  A 배정 결정: reports/decisions.md 의 결정 행(첫 칸 **D-NN**) 중, 마지막 칸("지키는 테스트")에 WO-NN 낱말이 있거나
    "## 개별 결정 WO-NN" 절 아래 있는 행. 각 행의 마지막 칸은 다음 중 하나가 있어야 한다:
      저장소에 있는 tests/ 경로(`tests/...`, 뒤의 ::이름 허용) · "이월 → WO-NN" · "변경 → D-NN" · "(없음: 이유)".
    없으면 막힘(미지정), tests/ 경로가 없는 파일이면 막힘(없는 경로).
  B 게이트 기준 변경: H3 승인 시점 커밋 · 기준 태그 중 이른 것 이후(기준 태그는 재잠금 때 옮겨질 수 있다) config/slices.toml 의 [slice.WO-NN] 아래 override · mutation_config 값이
    바뀌었으면 키 · 이전 값 · 새 값을 보고(막지 않음).
  C 사후 확인 대기: 배정 결정이 있는 절의 "결정자:" 줄에 "확인 전" 이 있으면 그 결정 ID 를 보고(막지 않음).
  D 만료 조건: docs/approvals.json approvals.* 중 expires_when 문자열이 있는 항목을 보고(막지 않음).
  step.py --check close: A 의 막힘을 C8 로, B · C · D 는 evidence.approvals 에.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_kpi_cases import PY, make_project, write_events  # noqa: E402
from check_step_cases import H3, LOCK, T1, T4, cls, codes, put, review, verdict  # noqa: E402

SLICES = '''[slice.WO-51]
title = "t"
files = ["src/a.py"]

[slice.WO-51.override.G3.min_branch_percent]
"src/a.py" = 80
'''

HEAD = "| ID | 결정 | 고려한 대안 | 이유 | 출처 | 추천과 다름 | 지키는 테스트 |\n|:---|:---|:---|:---|:---|:---|:---|\n"


def row(d: str, last: str) -> str:
    return f"| **{d}** | 결정 | 대안 | 이유 | 사용자 | 아니오 | {last} |\n"


def git(p: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=p, capture_output=True, text=True, check=True).stdout.strip()


def commit(p: Path, rel: str, text: str) -> str:
    f = p / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8", newline="\n")
    git(p, "add", "-A")
    git(p, "commit", "-qm", rel)
    return git(p, "rev-parse", "HEAD")


def ap(p: Path, *a: str) -> tuple[int, dict, str]:
    r = subprocess.run([PY, "harness/approvals.py", "--wo", "WO-51", "--json", *a], cwd=p, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    return r.returncode, doc, (r.stdout + r.stderr)[-400:]


def ids(items: object) -> list[str]:
    return sorted(str(x.get("id")) for x in items if isinstance(x, dict)) if isinstance(items, list) else []


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail))

    base = Path(tempfile.mkdtemp(prefix="h202-"))
    try:
        p = make_project(base, "flow")
        commit(p, ".gitignore", "__pycache__/\nreports/runs/\n")
        commit(p, "config/slices.toml", SLICES)
        commit(p, "tests/unit/test_a.py", "def test_x():\n    pass\n")
        git(p, "tag", "-a", "wo51-base", "-m", "b")

        rc, d, out = ap(p)
        case("A01 decisions.md 없음 → 배정 없음, 종료 0", rc == 0 and d.get("blockers") == [], out)

        dec = "# 결정\n\n## 형식 A\n\n" + HEAD + row("D-01", "WO-51") + row("D-02", "WO-51 (`tests/unit/test_a.py::test_x`)") \
            + row("D-03", "WO-50") + row("D-04", "이월 → WO-60 (WO-51 에서 못 함)") + row("D-05", "WO-51, 변경 → D-09") \
            + row("D-06", "WO-51 (없음: 문서 승인)") + row("D-07", "WO-51 (`tests/unit/test_gone.py`)") \
            + row("D-10", "WO-510 tests/unit/test_a.py") \
            + "\n## 개별 결정 WO-51 (리드 권장, 사용자 위임)\n\n" + HEAD + row("D-08", "pytest") \
            + "\n결정자: 리드(사용자 위임), 2026-12-15. 사용자 확인 전.\n"
        commit(p, "reports/decisions.md", dec)
        rc, d, out = ap(p)
        assigned = ids(d.get("assigned"))
        case("A02 배정 = 마지막 칸 WO-51 낱말 + 개별 결정 WO-51 절 (WO-50 · WO-510 제외)",
             assigned == ["D-01", "D-02", "D-04", "D-05", "D-06", "D-07", "D-08"], str(assigned))
        bl = " ".join(d.get("blockers") or [])
        case("A03 막힘: D-01 미지정 · D-07 없는 경로 · D-08 미지정 (D-02 · 04 · 05 · 06 은 통과), 종료 1",
             rc == 1 and all(x in bl for x in ("D-01", "D-07", "D-08"))
             and not any(x in bl for x in ("D-02", "D-04", "D-05", "D-06")), bl or out)
        case("A04 없는 경로 막힘은 경로를 보여 줌", "tests/unit/test_gone.py" in bl, bl)
        st = {x.get("id"): x.get("status") for x in d.get("assigned") or [] if isinstance(x, dict)}
        case("A05 각 배정 결정의 상태(test · carried · changed · none · missing · bad_path)",
             st.get("D-02") == "test" and st.get("D-04") == "carried" and st.get("D-05") == "changed"
             and st.get("D-06") == "none" and st.get("D-01") == "missing" and st.get("D-07") == "bad_path", str(st))
        case("C01 사후 확인 대기: 개별 결정 WO-51 절의 D-08", d.get("unconfirmed") == ["D-08"], str(d.get("unconfirmed")))

        # B 게이트 기준 변경
        case("B01 기준 태그 뒤 변경 없음 → gate_changes 빈 목록", d.get("gate_changes") == [], str(d.get("gate_changes")))
        commit(p, "config/slices.toml", SLICES.replace("= 80", "= 75") + '\n[slice.WO-51.mutation_config]\npaths_to_mutate = ["src/a.py"]\n')
        rc, d, out = ap(p)
        gc = d.get("gate_changes") or []
        txt = json.dumps(gc, ensure_ascii=False)
        case("B02 기준 태그 뒤 G3 하한 80 → 75 · mutation_config 추가를 키 · 이전 · 새 값으로 보고",
             "min_branch_percent" in txt and "80" in txt and "75" in txt and "mutation_config" in txt, txt)
        case("B03 게이트 변경은 막힘이 아님 (막힘은 A 만)", all("G3" not in b for b in d.get("blockers") or []), str(d.get("blockers")))

        # B04 기준 태그가 옮겨진 경우 (예: H3 승인 뒤 G3 하한 80 → 75, 재잠금 때 wo51-base 를 그 뒤로 옮김)
        q = make_project(base, "moved")
        commit(q, ".gitignore", "__pycache__/\nreports/runs/\n")
        h3c = commit(q, "config/slices.toml", SLICES)
        git(q, "tag", "-a", "wo51-base", "-m", "b")
        write_events(q, [{"ts": T1, "kind": "human_wait_end", "wo": "WO-51", "stage": "H3", "head": h3c[:7]}])
        commit(q, "config/slices.toml", SLICES.replace("= 80", "= 75"))
        commit(q, "tests/unit/test_a.py", "def test_y():\n    pass\n")
        git(q, "tag", "-f", "-a", "wo51-base", "-m", "moved after relock")
        rc, d, out = ap(q)
        txt = json.dumps(d.get("gate_changes") or [], ensure_ascii=False)
        case("B04 기준 태그가 H3 뒤로 옮겨져도 H3 승인 시점과 비교 → G3 하한 80 → 75 보고", "80" in txt and "75" in txt
             and "h3" in txt, txt)
        write_events(q, [])
        rc, d, out = ap(q)
        case("B05 H3 기록이 없으면 기준 태그와 비교(옮겨진 태그 뒤 변경 없음 → 빈 목록)", d.get("gate_changes") == [],
             str(d.get("gate_changes")))

        # D 만료 조건
        commit(p, "docs/approvals.json", json.dumps({"schema": 1, "approvals": {
            "A1": {"by": "user", "scope": "s", "expires_when": "Codex 가 돌아오면 분리 쌍 되살림"},
            "A2": {"by": "user", "scope": "t"}}}, ensure_ascii=False))
        rc, d, out = ap(p)
        ex = d.get("expiring") or []
        case("D01 expires_when 있는 승인만 보고 (A1)", [x.get("id") for x in ex] == ["A1"]
             and "Codex" in str(ex[0].get("expires_when")), str(ex))
        commit(p, "docs/approvals.json", "{broken")
        rc, d, out = ap(p)
        case("D02 approvals.json 깨짐 → 설정 오류 종료 2", rc == 2, out)
        git(p, "rm", "-q", "docs/approvals.json")
        git(p, "commit", "-qm", "rm")

        # step.py C8
        good_dec = "# 결정\n\n" + HEAD + row("D-02", "WO-51 (`tests/unit/test_a.py::test_x`)")
        commit(p, "reports/decisions.md", good_dec)
        impl = commit(p, "src/a.py", "x = 1\n")
        put(p, [cls(), review(T1), H3, LOCK, {"ts": T1, "kind": "model_usage", "wo": "WO-51", "role": "implementer"},
                verdict(T4, impl)])
        r = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--json", "--check", "close"], cwd=p,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        sd = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
        case("S01 배정 결정 모두 지정 → C8 없음 · evidence.approvals 있음", "C8" not in codes(sd)
             and isinstance((sd.get("evidence") or {}).get("approvals"), dict), r.stdout[-300:])
        commit(p, "reports/decisions.md", good_dec + row("D-03", "WO-51"))
        r = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--json", "--check", "close"], cwd=p,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        sd = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
        c8 = " ".join(b for b in sd.get("blockers", []) if b.startswith("C8"))
        case("S02 미지정 배정 결정 → C8, 결정 ID 포함", r.returncode == 1 and "D-03" in c8, c8 or r.stdout[-300:])
        r = subprocess.run([PY, "harness/step.py", "--slice", "WO-51", "--json"], cwd=p, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        case("S03 --check 없으면 C8 로 막지 않음(단계 표시만)", r.returncode == 0, r.stdout[-200:])
        # r1 (AGY REVISE) 반영: F-01 ~ F-08 · 생존 변이 1 ~ 7
        v = make_project(base, "r1")
        commit(v, ".gitignore", "__pycache__/\nreports/runs/\n")
        commit(v, "config/slices.toml", SLICES)
        commit(v, "tests/unit/test_a.py", "def test_x():\n    pass\n")
        commit(v, "tests/__init__.py", "")
        commit(v, "src/a.py", "x = 1\n")

        def dec_is(text: str, wo: str = "WO-51") -> tuple[int, dict, str]:
            commit(v, "reports/decisions.md", "# 결정\n\n" + text)
            r = subprocess.run([PY, "harness/approvals.py", "--wo", wo, "--json"], cwd=v, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            try:
                doc = json.loads(r.stdout)
            except Exception:
                doc = {}
            return r.returncode, doc, (r.stdout + r.stderr)[-400:]

        def st_of(doc: dict) -> dict:
            return {x.get("id"): x.get("status") for x in doc.get("assigned") or [] if isinstance(x, dict)}

        rc, d, out = dec_is(HEAD + row("D-04", "이월 → WO-60 (WO-51 에서 못 함)"), wo="WO-60")
        case("R01 (F-01) 자기 WO 로의 이월(이월 → WO-60 을 WO-60 에서) → 미지정 막힘", rc == 1 and st_of(d).get("D-04") == "missing", out)
        rc, d, out = dec_is(HEAD + row("D-04", "WO-H202, 이월 → WO-H203"), wo="WO-H202")
        case("R02 (F-01 · F-02) 글자 붙은 WO 로 이월 → carried", rc == 0 and st_of(d).get("D-04") == "carried", out)
        rc, d, out = dec_is(HEAD + row("D-05", "WO-51, 변경 → D-05"))
        case("R03 (F-01) 자기 자신으로의 변경 → 미지정 막힘", rc == 1 and st_of(d).get("D-05") == "missing", out)
        rc, d, out = dec_is("## 개별 결정 WO-H202\n\n" + HEAD + row("D-08", "미정") + "\n결정자: 리드(위임). 사용자 확인 전.\n",
                            wo="WO-H202")
        case("R04 (F-02) 개별 결정 WO-H202 절 → 배정 · 막힘 · 확인 대기", rc == 1 and st_of(d).get("D-08") == "missing"
             and d.get("unconfirmed") == ["D-08"], out)
        rc, d, out = dec_is(HEAD + row("D-01", "WO-51에서 작성 예정"))
        case("R05 (F-02) 한글 조사가 붙은 WO-51에서 → 배정(막힘)", rc == 1 and st_of(d).get("D-01") == "missing", out)
        rc, d, out = dec_is(HEAD + row("D-02", "WO-51-1"))
        case("R06 (F-02) WO-51-1 은 WO-51 이 아님 → 배정 없음", rc == 0 and st_of(d) == {}, out)
        for cell, why in (("WO-51 (`tests/../src/a.py`)", ".."), ("WO-51 (`tests/__init__.py`)", "시험 파일 이름")):
            rc, d, out = dec_is(HEAD + row("D-03", cell))
            case(f"R07 (F-03) {cell} → bad_path 막힘({why})", rc == 1 and st_of(d).get("D-03") == "bad_path", out)
        commit(v, "reports/decisions.md", "# 결정\n\n" + HEAD + row("D-03", "WO-51 (`tests/unit/test_tmp.py`)"))
        (v / "tests" / "unit" / "test_tmp.py").write_text("def test_t():\n    pass\n", encoding="utf-8")
        rc, d, out = ap(v)
        case("R08 (F-03) 추적 안 된 시험 파일 → bad_path 막힘(추적)", rc == 1 and "추적" in " ".join(d.get("blockers") or []), out)
        (v / "tests" / "unit" / "test_tmp.py").unlink()
        rc, d, out = dec_is(HEAD + row("D-03", "WO-51 (`tests/unit/test_a.py::test_x[tests/gone.py]`)"))
        case("R09 (F-03) 매개변수 nodeid 안의 경로는 경로로 보지 않음 → test", rc == 0 and st_of(d).get("D-03") == "test", out)
        rc, d, out = dec_is(HEAD + row("D-06", "WO-51 (`tests/unit/test_a.py`, `tests/unit/test_gone.py`)"))
        case("R10 (변이 6) 경로 둘 중 하나가 없음 → bad_path, 없는 경로를 보임", rc == 1 and st_of(d).get("D-06") == "bad_path"
             and "test_gone.py" in " ".join(d.get("blockers") or []), out)
        rc, d, out = dec_is("| ID | 결정 | 지키는 테스트 |\n|:--|:--|:--|\n| **D-01** | x | WO-51 (`a \\| b` 파싱, 미작성) |\n"
                            "| **D-02** | x | `tests/unit/test_a.py` (`a \\| b`, WO-51) |\n")
        case("R11 (F-05) 칸 안 \\| 로 칸이 잘리지 않음 → D-01 missing · D-02 test", st_of(d) == {"D-01": "missing", "D-02": "test"}, out)
        rc, d, out = dec_is("## 개별 결정 WO-51\n\n| ID | 결정 | 이유 | 지키는 테스트 |\n|:--|:--|:--|:--|\n"
                            "| **D-08** | 결정 | 이유 (없음: 기본값) ||\n")
        case("R12 (F-05) 끝 빈 칸(||)을 마지막 칸으로 → missing", rc == 1 and st_of(d).get("D-08") == "missing", out)
        rc, d, out = dec_is(HEAD + row("D-06", "WO-51 (없음: )"))
        case("R13 (F-06) (없음: ) 이유가 비어 있음 → missing", rc == 1 and st_of(d).get("D-06") == "missing", out)
        rc, d, out = dec_is("## 개별 결정 WO-51\n\n" + HEAD + row("D-07", "(없음: 문서)") + "\n결정자: 리드. 사용자 확인 전.\n\n"
                            "### 개별 결정 WO-52\n\n" + HEAD + row("D-99", "미정") + "\n결정자: 사용자 확인 완료.\n")
        case("R14 (F-07 · 변이 7) 하위 제목에서 절이 닫힘 · 절마다 결정자 줄 → D-99 배정 안 됨, D-07 만 확인 대기",
             rc == 0 and st_of(d) == {"D-07": "none"} and d.get("unconfirmed") == ["D-07"], out)
        rc, d, out = dec_is("## 개별 결정 WO-51\n\n" + HEAD + row("D-07", "(없음: 문서)") + "\n결정자: 리드. 사용자 확인 전.\n\n"
                            + HEAD + row("D-09", "(없음: 문서)") + "\n결정자: 사용자 확인 완료.\n")
        case("R15 (F-07) 한 절에 표 둘 → 결정자 줄은 바로 위 표에만", d.get("unconfirmed") == ["D-07"], out)

        # r2 (AGY REVISE) 반영: F-01 ~ F-05 · 생존 변이 1 ~ 6
        rc, d, out = dec_is(HEAD + row("D-04", "이월 → WO-51 → WO-60 (R24)"))
        case("R24 (F-01) 이월 사슬의 마지막 대상 WO-60 → WO-51 에서는 carried", rc == 0 and st_of(d).get("D-04") == "carried", out)
        for cell in ("이월 → WO-51 → WO-60", "이월 → WO-51 (WO-50), 이월 → WO-60 (WO-51)"):
            rc, d, out = dec_is(HEAD + row("D-04", cell), wo="WO-60")
            case(f"R25 (F-01) 최종 도착 WO-60 에서 {cell!r} → 미지정 막힘", rc == 1 and st_of(d).get("D-04") == "missing", out)
        rc, d, out = dec_is(HEAD + row("D-05", "WO-51, 변경 → D-03 → D-05"))
        case("R26 (F-01) 변경 사슬이 자기 자신으로 끝남 → 미지정 막힘", rc == 1 and st_of(d).get("D-05") == "missing", out)
        for cell, want in (("WO-51 (tests/unit/test_gone.py와 tests/unit/test_a.py)", "bad_path"),
                           ("WO-51 (tests/unit/test_a.py에서 검증)", "test"),
                           ("WO-51 (tests/unit/test_a.py::test_x/tests/unit/test_gone.py)", "bad_path"),
                           ("WO-51 (`tests/unit/test_a.py::test_x[a, tests/gone.py]`)", "test")):
            rc, d, out = dec_is(HEAD + row("D-06", cell))
            case(f"R27 (F-02) {cell} → {want}", st_of(d).get("D-06") == want and rc == (0 if want == "test" else 1), out)
        rc, d, out = dec_is("## 개별 결정 WO-51\n\n| ID | 결정 | 대안 | 이유 | 출처 | 추천과 다름 | 지키는 테스트 |\n"
                            "|:--|:--|:--|:--|:--|:--|:--|\n"
                            "| **D-01** | 백틱(`) 금지 | 대안 | 기존 tests/unit/test_a.py 참고 | 사용자 | 아니오 | 미정 |\n")
        case("R28 (F-03①) 앞 칸의 안 닫힌 백틱 → 칸이 합쳐지지 않음 → missing", rc == 1 and st_of(d).get("D-01") == "missing", out)
        rc, d, out = dec_is("## 개별 결정 WO-51\n\n| ID | 결정 | 이유 | 지키는 테스트 |\n|:--|:--|:--|:--|\n"
                            "| **D-08** | 결정 | 구분자 (없음: 기본값) \\\\||\n")
        case("R29 (F-03②) 끝의 \\\\| 는 글자 역슬래시 + 칸 구분 → 빈 마지막 칸 → missing", rc == 1
             and st_of(d).get("D-08") == "missing", out)
        rc, d, out = dec_is("## 개별 결정 WO-51\n\n```toml\n# 예외 설정\nmin_branch_percent = 80\n```\n\n" + HEAD + row("D-08", "미정"))
        case("R30 (F-04①) 절 안 코드 블록의 # 주석은 제목이 아님 → D-08 배정 · 막힘", rc == 1 and st_of(d).get("D-08") == "missing", out)
        commit(v, "reports/decisions.md", "\ufeff## 개별 결정 WO-51\n\n" + HEAD + row("D-08", "미정"))
        rc, d, out = ap(v)
        case("R31 (F-04①) BOM 뒤 첫 줄 절 제목 → 배정", st_of(d).get("D-08") == "missing", out)
        rc, d, out = dec_is("## 개별 결정 WO-51\n\n" + HEAD + row("D-01", "WO-51 (tests/unit/test_a.py)") + "\n"
                            + HEAD + row("D-02", "WO-51 (tests/unit/test_a.py)") + "\n결정자: 리드(위임). 사용자 확인 전.\n")
        case("R32 (F-04②) 결정자 줄 없는 앞 표의 결정은 확인 대기가 아님", d.get("unconfirmed") == ["D-02"], out)
        rc, d, out = dec_is("| ID | 결정 | 지키는 테스트 |\n|:--|:--|:--|\n| **D-01** | x | WO-51 (`a | b` 파싱, 미작성) |\n"
                            "| **D-02** | x | `tests/unit/test_a.py` (``a | ` | b``, WO-51) |\n")
        case("R33 (변이 2) 백틱 안 이스케이프 없는 | → 칸 안 → D-01 missing · D-02 test",
             st_of(d) == {"D-01": "missing", "D-02": "test"}, out)
        rc, d, out = dec_is("## 개별 결정 WO-51\n\n" + HEAD + row("D-07", "(없음: 문서)") + "\n# 부록\n\n" + HEAD + row("D-99", "미정"))
        case("R34 (변이 3) 일반 제목에서 절이 닫힘 → D-99 배정 안 됨", rc == 0 and st_of(d) == {"D-07": "none"}, out)
        rc, d, out = dec_is("## 개별 결정 WO-51-1\n\n" + HEAD + row("D-08", "미정"), wo="WO-51-1")
        case("R35 (변이 4) 개별 결정 WO-51-1 절 → 배정 · 막힘", rc == 1 and st_of(d).get("D-08") == "missing", out)
        rc, d, out = dec_is(HEAD + row("D-04", "WO-51, 이월 → WO-51-1"))
        case("R36 (변이 4) 이월 → WO-51-1 을 WO-51 에서 → carried", rc == 0 and st_of(d).get("D-04") == "carried", out)
        commit(v, "tests/unit/a_test.py", "def test_z():\n    pass\n")
        rc, d, out = dec_is(HEAD + row("D-03", "WO-51 (`tests/unit/a_test.py`)"))
        case("R37 (변이 5) *_test.py 시험 파일 → test", rc == 0 and st_of(d).get("D-03") == "test", out)
        for pth in ("tests//unit/test_a.py", "tests/./unit/test_a.py"):
            rc, d, out = dec_is(HEAD + row("D-03", f"WO-51 (`{pth}`)"))
            case(f"R38 (변이 6) {pth} → bad_path(. · .. · 빈 칸)", rc == 1 and st_of(d).get("D-03") == "bad_path"
                 and "빈 칸" in " ".join(d.get("blockers") or []), out)

        # r3 (AGY REVISE) 반영: F-01 · 생존 변이 1 ~ 8
        h7 = "| ID | 결정 | 대안 | 이유 | 출처 | 추천과 다름 | 지키는 테스트 |\n|:--|:--|:--|:--|:--|:--|:--|\n"
        rc, d, out = dec_is(h7 + "| **D-01** | 경로에 `\\` 금지 | 정규화 허용 | 기존 `tests/unit/test_a.py` 참고 | 사용자 | 아니오 | `WO-51` |\n")
        case("R42 (F-01①) 앞 칸 코드 스팬이 역슬래시로 끝남 → 칸 유지 → missing", rc == 1 and st_of(d).get("D-01") == "missing", out)
        rc, d, out = dec_is("| ID | 결정 | 지키는 테스트 |\n|:--|:--|:--|\n"
                            "| **D-02** | 결정 | `tests/unit/test_a.py` (`\\` 또는 `a | b`, WO-51) |\n")
        case("R43 (F-01②) 마지막 칸의 `\\` 와 파이프 코드 스팬 → test", rc == 0 and st_of(d).get("D-02") == "test", out)
        rc, d, out = dec_is("| ID | 결정 | 이유 | 지키는 테스트 |\n|:--|:--|:--|:--|\n"
                            "| **D-01** | `--json` 출력 | 기존 tests/unit/test_a.py 참고 | `WO-51` |\n")
        case("R44 (변이 1) 앞 칸 · 마지막 칸에 각각 코드 스팬 → 칸 유지 → missing", rc == 1 and st_of(d).get("D-01") == "missing", out)
        rc, d, out = dec_is("| ID | 결정 | 이유 | 지키는 테스트 |\n|:--|:--|:--|:--|\n"
                            "| **D-01** | 백틱 \\` 금지 | 이유 (없음: 기본값) | `WO-51` |\n")
        case("R45 (변이 2) 코드 스팬 밖 \\` 는 글자 → 칸 유지 → missing", rc == 1 and st_of(d).get("D-01") == "missing", out)
        rc, d, out = dec_is("## 개별 결정 WO-51\n\n" + HEAD + row("D-01", "WO-51 (tests/unit/test_a.py)")
                            + "\n위 표는 H1 에서 확정됨.\n결정자: 리드(위임). 사용자 확인 전.\n")
        case("R46 (변이 3) 표 뒤 문단이 오면 결정자 줄은 그 표에 붙지 않음 → 확인 대기 없음", d.get("unconfirmed") == [], out)
        rc, d, out = dec_is(HEAD + row("D-05", "WO-51, 변경 → D-03, 변경 → D-05"))
        case("R47 (변이 4) 변경 반복 표기의 마지막이 자기 자신 → missing", rc == 1 and st_of(d).get("D-05") == "missing", out)
        rc, d, out = dec_is(HEAD + row("D-03", "WO-51 (`tests/unit/test_a.py::TestA::test_x[tests/gone.py]`)"))
        case("R48 (변이 5) 클래스 · 메서드 nodeid → test", rc == 0 and st_of(d).get("D-03") == "test", out)
        rc, d, out = dec_is(HEAD + row("D-03", "WO-51 (./tests/unit/test_a.py, (없음: 우회))"))
        case("R49 (변이 6) 읽지 못한 경로만 → bad_path(읽을 수 없음)", rc == 1 and st_of(d).get("D-03") == "bad_path"
             and "읽을 수 없음" in " ".join(d.get("blockers") or []), out)
        rc, d, out = dec_is(HEAD + row("D-03", "WO-51 (`tests/unit/test_a.py::test_x/test_y`)"))
        case("R50 (변이 7) 같은 파일 두 시험 함수 → test", rc == 0 and st_of(d).get("D-03") == "test", out)
        rc, d, out = dec_is(HEAD + row("D-06", "WO-51 (tests/unit/test_a.py::test_x/tests/unit/test_gone.py) R51"))
        case("R51 (변이 7) 이어 붙은 없는 경로 → 읽을 수 없음으로 막힘", rc == 1
             and "읽을 수 없음" in " ".join(d.get("blockers") or []), out)
        commit(v, "docs/approvals.json", '{"schema": 1}')
        rc, d, out = dec_is(HEAD + row("D-03", "WO-51 (`tests/unit/test_a.py`) R52"))
        case("R52 (변이 8) approvals 키 없는 승인 파일 → 오류 아님 · 만료 없음", rc == 0 and d.get("expiring") == [], out)

        # 게이트 기준 변경
        g = make_project(base, "gate")
        commit(g, ".gitignore", "__pycache__/\nreports/runs/\n")
        sl = SLICES.replace("[slice.WO-51]", '[slice.S51-A]\nwo = "WO-51"').replace("[slice.WO-51.override", "[slice.S51-A.override")
        sl += '\n[slice.WO-51.mutation_config]\npaths_to_mutate = ["src/a.py"]\n'
        c80 = commit(g, "config/slices.toml", sl)
        git(g, "tag", "-a", "wo51-base", "-m", "b")
        c75 = commit(g, "config/slices.toml", sl.replace("= 80", "= 75").replace('paths_to_mutate = ["src/a.py"]\n', ""))
        write_events(g, [{"ts": T1, "kind": "human_wait_end", "wo": "WO-50", "stage": "H3", "head": c75[:7]},
                         {"ts": T1, "kind": "human_wait_end", "wo": "WO-51", "stage": "H1", "head": c75[:7]},
                         {"ts": T1, "kind": "human_wait_end", "wo": "WO-51", "stage": "H3", "head": c75[:7]}])
        rc, d, out = ap(g)
        gc = {x.get("key"): x for x in d.get("gate_changes") or []}
        case("R16 (F-08) wo = WO-51 인 슬라이스 S51-A 의 하한 변경도 보고", any("S51-A" in k and "80" in str(x.get("before"))
             for k, x in gc.items()), str(list(gc)))
        case("R17 (변이 2) 기준 태그가 H3 보다 이르면 기준 태그 기준(since base_tag)", all("base_tag" in str(x.get("since"))
             for x in gc.values()) and bool(gc), str(gc))
        case("R18 (변이 3) mutation_config 키 삭제도 보고(after 없음)", any(k.startswith("mutation_config") and x.get("after") is None
             for k, x in gc.items()), str(list(gc)))
        git(g, "tag", "-d", "wo51-base")
        write_events(g, [{"ts": T1, "kind": "human_wait_end", "wo": "WO-51", "stage": "H3", "head": c80[:7]},
                         {"ts": T1, "kind": "human_wait_end", "wo": "WO-51", "stage": "H3", "head": c75[:7]}])
        rc, d, out = ap(g)
        case("R19 (변이 4 · 5) 첫 H3(80 커밋)이 기준 · 다른 WO · 다른 단계 H3 무시", "80" in json.dumps(d.get("gate_changes"))
             and "h3 " + c80[:10] in json.dumps(d.get("gate_changes")), str(d.get("gate_changes")))
        write_events(g, [{"ts": T1, "kind": "human_wait_end", "wo": "WO-50", "stage": "H3", "head": c75[:7]},
                         {"ts": T1, "kind": "human_wait_end", "wo": "WO-51", "stage": "H1", "head": c75[:7]},
                         {"ts": T1, "kind": "human_wait_end", "wo": "WO-51", "stage": "H3", "head": c80[:7]}])
        rc, d, out = ap(g)
        case("R39 (변이 1) 앞에 다른 WO · H1 대기 끝이 있어도 이 WO 의 H3(80 커밋)이 기준", "h3 " + c80[:10]
             in json.dumps(d.get("gate_changes")), str(d.get("gate_changes")))
        for body in ('[{"id": "A1", "expires_when": "Codex 복귀 시"}]', '{"approvals": [{"id": "A1"}]}'):
            (g / "docs").mkdir(exist_ok=True)
            (g / "docs" / "approvals.json").write_text(body, encoding="utf-8")
            rc, d, out = ap(g)
            case(f"R40 (F-05) approvals.json 모양 틀림 {body[:20]!r} → 종료 2", rc == 2, out)
        (g / "docs" / "approvals.json").unlink()
        cur_sl = (g / "config" / "slices.toml").read_text(encoding="utf-8")
        for body in ("slice = []\n", '[slice]\nS51-A = "bad"\nWO-51 = "bad"\n'):
            (g / "config" / "slices.toml").write_text(body, encoding="utf-8")
            rc, d, out = ap(g)
            case(f"R41 (F-05) 지금 slices.toml 모양 틀림 {body[:14]!r} → 종료 2", rc == 2, out)
        (g / "config" / "slices.toml").write_text(cur_sl, encoding="utf-8")
        (g / "reports" / "events.jsonl").write_text("{broken\n", encoding="utf-8")
        rc, d, out = ap(g)
        case("R20 (F-08) 원장 손상 → 설정 오류 종료 2 (조용히 빈 목록 아님)", rc == 2, out)
        write_events(g, [])
        git(g, "tag", "-a", "wo51-base", "-m", "b", c80)
        (g / "config" / "slices.toml").write_text("[slice\n", encoding="utf-8")
        rc, d, out = ap(g)
        case("R21 (F-08) 지금 slices.toml 깨짐 → 종료 2", rc == 2, out)
        git(g, "checkout", "--", "config/slices.toml")
        commit(g, "config/slices.toml", sl.replace('paths_to_mutate = ["src/a.py"]', 'until = 2026-12-31'))
        r = subprocess.run([PY, "harness/step.py", "--slice", "S51-A", "--json", "--check", "close"], cwd=g, capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        try:
            sd = json.loads(r.stdout)
        except Exception:
            sd = {}
        case("R22 (F-04) 게이트 설정에 TOML 날짜 → step.py --json 이 깨지지 않음(막힘 보임)", bool(sd.get("blockers"))
             and "Traceback" not in r.stderr, r.stderr[-300:])
        commit(g, "docs/approvals.json", "{broken")
        r = subprocess.run([PY, "harness/step.py", "--slice", "S51-A", "--json", "--check", "close"], cwd=g, capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        try:
            sd = json.loads(r.stdout)
        except Exception:
            sd = {}
        case("R23 (변이 1) 승인 대조 실패 → C8 막힘 + 다른 막힘(C4)도 그대로", r.returncode == 1 and "C8" in codes(sd)
             and "C4" in codes(sd), str(sd.get("blockers"))[:300])
    finally:
        shutil.rmtree(base, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    for name, good, detail in results:
        print(("PASS " if good else "FAIL ") + name + ("" if good else f"  :: {detail}"))
    print(f"{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
