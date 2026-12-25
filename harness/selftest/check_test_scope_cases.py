"""하네스 자기 검사: 테스트 범위 정의 및 자동 선택 (WO-H116, F3).

계약: dev/SPEC-h116-f3.md v1.1.
- harness/test_scope.py: 라이브러리 및 선택/검증 알고리즘
- scripts/selftest_scope.py: CLI 인터페이스 (select, check-wo, check-merge)
- 항상 포함 5개, C3 매핑/이름 검색 기반 선택, 미매핑 fallback, WO 머리말 검증, 병합 직전 전체 selftest 증거 검증.
- 40개 테스트 케이스 (TS01 ~ TS40) 전수 검증.

사용: python harness/selftest/check_test_scope_cases.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Core agnostic check & import resolution
ROOT = Path(__file__).resolve().parents[2]
HARNESS_DIR = ROOT / "harness"
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import test_scope  # Red phase: will fail if harness/test_scope.py is absent!

PY = sys.executable
CLI_TOOL = ROOT / "scripts" / "selftest_scope.py"


def sh(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return sh(cwd, "git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args)


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def make_r0(base: Path) -> Path:
    """기본 가짜 root R0 생성 (SPEC §4 정의, 9개 stem)."""
    r = base / "r0"
    st = r / "harness" / "selftest"
    st.mkdir(parents=True, exist_ok=True)

    for s in test_scope.ALWAYS:
        write(r, f"harness/selftest/{s}.py", f"# {s}\n")

    write(r, "harness/selftest/check_a_cases.py", "# widget usage\nimport widget\n# calls tool_x.py\n")
    write(r, "harness/selftest/check_b_cases.py", "# mywidget and widgets_x only\n")
    write(r, "harness/selftest/check_c_cases.py", "")
    write(r, "harness/selftest/check_test_scope_cases.py", "# test_scope self\n")
    return r


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, cond: bool, detail: str = "") -> None:
        results.append((name, bool(cond), str(detail)))

    temp_dir = Path(tempfile.mkdtemp(prefix="scope_test_"))
    try:
        r0 = make_r0(temp_dir)
        always_tuple = tuple(sorted(test_scope.ALWAYS))

        # TS01: R0, 변경 [] -> stems == ALWAYS, full False, reasons에 always
        s01 = test_scope.select(r0, [])
        case(
            "TS01 R0 변경 없음 -> stems == ALWAYS, full False",
            s01.stems == always_tuple and not s01.full and all("always" in s01.reasons.get(stem, ()) for stem in always_tuple),
            f"stems={s01.stems} full={s01.full} reasons={s01.reasons}",
        )

        # TS02: check_export_cases.py 없는 공개본 형태 root, 변경 []
        r_pub = temp_dir / "r_pub"
        shutil.copytree(r0, r_pub)
        (r_pub / "harness" / "selftest" / "check_export_cases.py").unlink()
        s02 = test_scope.select(r_pub, [])
        case(
            "TS02 공개본 형태(check_export_cases 없음) -> ALWAYS 에서 그것만 빠짐, ALWAYS_MISSING 경고",
            set(s02.stems) == set(test_scope.ALWAYS) - {"check_export_cases"} and any("ALWAYS_MISSING" in w and "check_export_cases" in w for w in s02.warnings),
            f"stems={s02.stems} warnings={s02.warnings}",
        )

        # TS03: 변경 harness/selftest/check_c_cases.py
        s03 = test_scope.select(r0, ["harness/selftest/check_c_cases.py"])
        case(
            "TS03 selftest 자체 변경 -> ALWAYS ∪ {check_c_cases}, self 태그",
            s03.stems == tuple(sorted(set(test_scope.ALWAYS) | {"check_c_cases"})) and "self" in s03.reasons.get("check_c_cases", ()),
            f"stems={s03.stems} reasons={s03.reasons}",
        )

        # TS04: 변경 harness/selftest/check_gone_cases.py (파일 없음)
        s04 = test_scope.select(r0, ["harness/selftest/check_gone_cases.py"])
        case(
            "TS04 삭제된 selftest 변경 -> 제외, full False, SELF_MISSING 경고",
            "check_gone_cases" not in s04.stems and not s04.full and any("SELF_MISSING" in w for w in s04.warnings),
            f"stems={s04.stems} warnings={s04.warnings}",
        )

        # TS05: 변경 harness/widget.py -> check_a_cases 포함, check_b_cases 미포함
        cl05 = test_scope.classify("harness/widget.py", r0)
        s05 = test_scope.select(r0, ["harness/widget.py"])
        case(
            "TS05 harness/widget.py -> classify 및 check_a_cases 매치, check_b_cases 제외(경계 검사)",
            cl05.kind == "name" and "check_a_cases" in cl05.stems and "check_a_cases" in s05.stems and "check_b_cases" not in s05.stems and "name:harness/widget.py" in s05.reasons.get("check_a_cases", ()),
            f"cl05={cl05} stems={s05.stems} reasons={s05.reasons}",
        )

        # TS06: 변경 scripts/tool_x.py -> check_a_cases 포함 (tool_x.py 표기도 매치)
        s06 = test_scope.select(r0, ["scripts/tool_x.py"])
        case(
            "TS06 scripts/tool_x.py -> check_a_cases 매치",
            "check_a_cases" in s06.stems,
            f"stems={s06.stems}",
        )

        # TS07: 변경 harness/nobody.py (어느 본문에도 없음) -> full True, 9개 전부, unmapped
        s07 = test_scope.select(r0, ["harness/nobody.py"])
        all_9 = test_scope.all_stems(r0)
        case(
            "TS07 본문에 없는 소스 파일 -> full True, 9개 전체, unmapped 기록",
            s07.full and s07.stems == all_9 and s07.unmapped == ("harness/nobody.py",),
            f"full={s07.full} stems={s07.stems} unmapped={s07.unmapped}",
        )

        # TS08: 변경 templates/x.toml -> full True, unmapped
        s08 = test_scope.select(r0, ["templates/x.toml"])
        case(
            "TS08 templates/x.toml -> full True, unmapped 기록",
            s08.full and "templates/x.toml" in s08.unmapped,
            f"full={s08.full} unmapped={s08.unmapped}",
        )

        # TS09: 변경 harness/selftest_runner.py -> full True
        s09 = test_scope.select(r0, ["harness/selftest_runner.py"])
        case(
            "TS09 harness/selftest_runner.py -> FULL_TRIGGERS 발동 (full True)",
            s09.full,
            f"full={s09.full}",
        )

        # TS10: 변경 harness/selftest/harness_fixture.py -> full True
        s10 = test_scope.select(r0, ["harness/selftest/harness_fixture.py"])
        case(
            "TS10 harness_fixture.py -> FULL_TRIGGERS 발동 (full True)",
            s10.full,
            f"full={s10.full}",
        )

        # TS11: 변경 dev/WO-X.md, reports/x.json, scratch/a.py, README.md
        s11 = test_scope.select(r0, ["dev/WO-X.md", "reports/x.json", "scratch/a.py", "README.md"])
        case(
            "TS11 미관측 경로들 -> stems == ALWAYS, full False, unobserved 4개",
            s11.stems == always_tuple and not s11.full and len(s11.unobserved) == 4,
            f"stems={s11.stems} full={s11.full} unobserved={s11.unobserved}",
        )

        # TS12: 변경 harness/test_scope.py (특수 결합)
        s12 = test_scope.select(r0, ["harness/test_scope.py"])
        case(
            "TS12 harness/test_scope.py -> check_test_scope_cases 포함, special 태그",
            "check_test_scope_cases" in s12.stems and "special:harness/test_scope.py" in s12.reasons.get("check_test_scope_cases", ()),
            f"stems={s12.stems} reasons={s12.reasons}",
        )

        # TS13: TS12 root에서 check_test_scope_cases.py를 지움 -> 그 stem 미포함, full False
        r_no_self = temp_dir / "r_no_self"
        shutil.copytree(r0, r_no_self)
        (r_no_self / "harness" / "selftest" / "check_test_scope_cases.py").unlink()
        s13 = test_scope.select(r_no_self, ["harness/test_scope.py"])
        case(
            "TS13 특수 결합 대상 selftest 파일 부재 시 미포함, full False",
            "check_test_scope_cases" not in s13.stems and not s13.full,
            f"stems={s13.stems} full={s13.full}",
        )

        # TS14: 변경 harness\\widget.py, ./harness/widget.py, harness/widget.py -> TS05와 동일, name 태그 1개
        s14 = test_scope.select(r0, ["harness\\widget.py", "./harness/widget.py", "harness/widget.py"])
        name_tags = [r for r in s14.reasons.get("check_a_cases", ()) if r.startswith("name:")]
        case(
            "TS14 경로 정규화 및 중복 제거 -> TS05와 동일, name 태그 1개",
            s14.stems == s05.stems and len(name_tags) == 1,
            f"stems={s14.stems} name_tags={name_tags}",
        )

        # TS15: 변경 harness/sub/x.py (최상위가 아닌 하위 디렉터리) -> full True
        s15 = test_scope.select(r0, ["harness/sub/x.py"])
        case(
            "TS15 하위 디렉터리 harness/sub/x.py -> 미매핑 full True",
            s15.full,
            f"full={s15.full}",
        )

        # TS16: 변경 C:/abs/harness/widget.py 또는 ../out.py -> full True, unmapped에 원래 문자열
        s16 = test_scope.select(r0, ["C:/abs/harness/widget.py", "../out.py"])
        case(
            "TS16 절대 경로 또는 상위 경로 -> 미매핑 full True",
            s16.full and "C:/abs/harness/widget.py" in s16.unmapped and "../out.py" in s16.unmapped,
            f"full={s16.full} unmapped={s16.unmapped}",
        )

        # TS17: TS05~TS11 변경 묶음을 정순과 역순으로 넣기 -> 두 Selection 동일 (==)
        set_items = ["harness/widget.py", "scripts/tool_x.py", "harness/nobody.py", "templates/x.toml", "dev/WO-X.md"]
        s17_a = test_scope.select(r0, set_items)
        s17_b = test_scope.select(r0, list(reversed(set_items)))
        case(
            "TS17 입력 순서 불변성 -> 정순과 역순 결과 동일",
            s17_a == s17_b,
            f"a={s17_a} b={s17_b}",
        )

        # TS18: render 포맷 검증 (full=False)
        sel_18 = test_scope.Selection(
            stems=("check_a_cases", "check_b_cases"),
            full=False,
            always=("check_docs_fresh_cases",),
            reasons={"check_a_cases": ("name:harness/a.py",)},
            unmapped=(),
            unobserved=(),
            warnings=(),
        )
        r_names = test_scope.render(sel_18, "names")
        r_lines = test_scope.render(sel_18, "lines")
        r_flags = test_scope.render(sel_18, "flags")
        j_doc = json.loads(test_scope.render(sel_18, "json"))
        expected_keys = {"stems", "full", "always", "reasons", "unmapped", "unobserved", "warnings"}
        case(
            "TS18 render (full=False) -> names, lines, flags, json 키 7개 검증",
            r_names == "check_a_cases check_b_cases" and r_lines == "check_a_cases\ncheck_b_cases" and r_flags == "--only check_a_cases check_b_cases" and set(j_doc.keys()) == expected_keys and not j_doc["full"],
            f"names={r_names} lines={r_lines} flags={r_flags} json={j_doc}",
        )

        # TS19: render 포맷 검증 (full=True)
        sel_19 = test_scope.Selection(
            stems=("check_a", "check_b", "check_c"),
            full=True,
            always=(),
            reasons={},
            unmapped=("templates/x.toml",),
            unobserved=(),
            warnings=(),
        )
        r19_flags = test_scope.render(sel_19, "flags")
        j19_doc = json.loads(test_scope.render(sel_19, "json"))
        r19_names = test_scope.render(sel_19, "names")
        case(
            "TS19 render (full=True) -> flags 빈 줄, json full True, names 전체 출력",
            r19_flags == "" and j19_doc["full"] is True and r19_names == "check_a check_b check_c",
            f"flags={repr(r19_flags)} full={j19_doc.get('full')} names={r19_names}",
        )

        # TS20: 임시 git 저장소 기반 changed_files 감지
        git_repo = temp_dir / "git_repo"
        git_repo.mkdir(parents=True, exist_ok=True)
        git(git_repo, "init", "-q", "-b", "main")
        write(git_repo, "harness/widget.py", "# v1\n")
        write(git_repo, "harness/old.py", "# old\n")
        git(git_repo, "add", "-A")
        git(git_repo, "commit", "-qm", "base commit")
        git(git_repo, "checkout", "-qb", "feature")
        # 1. 수정
        write(git_repo, "harness/widget.py", "# v2\n")
        # 2. 삭제
        (git_repo / "harness" / "old.py").unlink()
        git(git_repo, "add", "-A")
        git(git_repo, "commit", "-qm", "modify widget and rm old")
        # 3. 스테이지된 신규 파일
        write(git_repo, "scripts/s.py", "# s\n")
        git(git_repo, "add", "scripts/s.py")
        # 4. 미추적 신규 파일
        write(git_repo, "dev/n.md", "# new doc\n")

        ch_files = test_scope.changed_files(git_repo, "main")
        case(
            "TS20 changed_files -> 수정, 삭제, 스테이지, 미추적 4개 경로 전수 감지",
            set(ch_files) == {"harness/widget.py", "harness/old.py", "scripts/s.py", "dev/n.md"},
            f"ch_files={ch_files}",
        )

        # TS21: 잘못된 base ref -> 예외 발생 (ValueError 또는 RuntimeError)
        raised_21 = False
        try:
            test_scope.changed_files(git_repo, "no/such/ref")
        except (ValueError, RuntimeError):
            raised_21 = True
        case("TS21 changed_files 잘못된 base -> 예외 발생", raised_21, f"raised={raised_21}")

        # TS22: 머리말에 범위 칸 없음 -> parse_scope None, check_wo SCOPE_MISSING
        text_22 = "# WO-T\n\n- 번호: WO-T\n## 1. 개요\n"
        parsed_22 = test_scope.parse_scope(text_22)
        ok_22, codes_22, _ = test_scope.check_wo(r0, text_22, ["harness/widget.py"])
        case(
            "TS22 WO 범위 칸 없음 -> parse_scope None, check_wo SCOPE_MISSING",
            parsed_22 is None and not ok_22 and codes_22 == ["SCOPE_MISSING"],
            f"parsed={parsed_22} codes={codes_22}",
        )

        # TS23: - 테스트 범위: (값 없음) 또는 자리표시자 -> parse_scope () 및 SCOPE_EMPTY
        text_23a = "# WO-T\n\n- 테스트 범위:\n## 1. 개요\n"
        text_23b = "# WO-T\n\n- 테스트 범위: <사례 stem>\n## 1. 개요\n"
        p23a = test_scope.parse_scope(text_23a)
        p23b = test_scope.parse_scope(text_23b)
        ok_23, codes_23, _ = test_scope.check_wo(r0, text_23a, ["harness/widget.py"])
        case(
            "TS23 빈 범위 또는 자리표시자 -> () 및 SCOPE_EMPTY",
            p23a == () and p23b == () and not ok_23 and codes_23 == ["SCOPE_EMPTY"],
            f"p23a={p23a} p23b={p23b} codes={codes_23}",
        )

        # TS24: 중첩 목록 형태 및 한 줄 형태 파싱
        text_24a = "# WO-T\n\n- 테스트 범위:\n  - `check_a_cases.py`\n  - check_c_cases\n- 쓰는 파일:\n  - check_z_cases\n## 1. 개요\n"
        text_24b = "# WO-T\n\n- **테스트 범위**: `check_a_cases`, `check_c_cases`\n## 1. 개요\n"
        p24a = test_scope.parse_scope(text_24a)
        p24b = test_scope.parse_scope(text_24b)
        case(
            "TS24 중첩 목록 및 한 줄 범위 파싱 -> 정렬된 stem tuple, .py 제거, 다음 섹션 토큰 무시",
            p24a == ("check_a_cases", "check_c_cases") and p24b == ("check_a_cases", "check_c_cases"),
            f"p24a={p24a} p24b={p24b}",
        )

        # TS25: 첫 ## 뒤에만 범위 칸이 있는 경우 -> 머리말 밖 무시 (SCOPE_MISSING)
        text_25 = "# WO-T\n\n## 1. 개요\n- 테스트 범위: check_a_cases\n"
        p25 = test_scope.parse_scope(text_25)
        ok_25, codes_25, _ = test_scope.check_wo(r0, text_25, [])
        case(
            "TS25 머리말 뒤에 위치한 범위 칸 -> parse_scope None, SCOPE_MISSING",
            p25 is None and codes_25 == ["SCOPE_MISSING"],
            f"p25={p25} codes={codes_25}",
        )

        # TS26: R0, 변경 harness/widget.py, WO 범위 = ALWAYS + check_a_cases -> ok True
        text_26 = f"# WO-T\n\n- 테스트 범위:\n" + "\n".join(f"  - {s}" for s in sorted(set(test_scope.ALWAYS) | {"check_a_cases"})) + "\n## 1. 개요\n"
        ok_26, codes_26, _ = test_scope.check_wo(r0, text_26, ["harness/widget.py"])
        case("TS26 적절한 범위 명시 -> check_wo 통과 (ok True)", ok_26 and codes_26 == [], f"codes={codes_26}")

        # TS27: 같은 조건에서 check_docs_fresh_cases 누락 -> SCOPE_INSUFFICIENT
        text_27 = f"# WO-T\n\n- 테스트 범위:\n" + "\n".join(f"  - {s}" for s in sorted(set(test_scope.ALWAYS) | {"check_a_cases"}) if s != "check_docs_fresh_cases") + "\n## 1. 개요\n"
        ok_27, codes_27, lines_27 = test_scope.check_wo(r0, text_27, ["harness/widget.py"])
        case(
            "TS27 항상 포함 항목(check_docs_fresh_cases) 누락 -> SCOPE_INSUFFICIENT",
            not ok_27 and codes_27 == ["SCOPE_INSUFFICIENT"] and any("check_docs_fresh_cases" in ln for ln in lines_27),
            f"codes={codes_27} lines={lines_27}",
        )

        # TS28: 존재하지 않는 stem (check_zz_cases) 포함 -> SCOPE_UNKNOWN_STEM
        text_28 = text_26.replace("- 테스트 범위:\n", "- 테스트 범위:\n  - check_zz_cases\n")
        ok_28, codes_28, lines_28 = test_scope.check_wo(r0, text_28, ["harness/widget.py"])
        case(
            "TS28 존재하지 않는 stem 포함 -> SCOPE_UNKNOWN_STEM",
            not ok_28 and "SCOPE_UNKNOWN_STEM" in codes_28 and any("check_zz_cases" in ln for ln in lines_28),
            f"codes={codes_28} lines={lines_28}",
        )

        # TS29: 변경 harness/nobody.py, 범위에 9개 나열 -> SCOPE_NEEDS_FULL
        text_29 = f"# WO-T\n\n- 테스트 범위:\n" + "\n".join(f"  - {s}" for s in all_9) + "\n## 1. 개요\n"
        ok_29, codes_29, _ = test_scope.check_wo(r0, text_29, ["harness/nobody.py"])
        case(
            "TS29 full 트리거 시 나열로 대신 불가 -> SCOPE_NEEDS_FULL",
            not ok_29 and codes_29 == ["SCOPE_NEEDS_FULL"],
            f"codes={codes_29}",
        )

        # TS30: 범위 값 '전체' -> 통과, 문장형 '병합 직전 전체 selftest' -> SCOPE_EMPTY
        text_30a = "# WO-T\n\n- 테스트 범위: `전체`\n## 1. 개요\n"
        text_30b = "# WO-T\n\n- 테스트 범위: 병합 직전 전체 selftest 필수\n## 1. 개요\n"
        ok_30a, codes_30a, _ = test_scope.check_wo(r0, text_30a, ["harness/nobody.py"])
        p30b = test_scope.parse_scope(text_30b)
        case(
            "TS30 '전체' 키워드 vs 설명 문장 구분 -> 전자는 통과, 후자는 SCOPE_EMPTY",
            ok_30a and codes_30a == [] and p30b == (),
            f"ok_30a={ok_30a} p30b={p30b}",
        )

        # TS31 ~ TS40 준비 (이벤트 기반 check_merge 검증)
        m_repo = temp_dir / "merge_repo"
        m_repo.mkdir(parents=True, exist_ok=True)
        git(m_repo, "init", "-q", "-b", "main")
        m_st = m_repo / "harness" / "selftest"
        m_st.mkdir(parents=True, exist_ok=True)
        write(m_repo, "harness/selftest/check_p.py", "# p\n")
        write(m_repo, "harness/selftest/check_q.py", "# q\n")
        write(m_repo, "harness/selftest/check_r.py", "# r\n")
        git(m_repo, "add", "-A")
        git(m_repo, "commit", "-qm", "initial commit with 3 checks")
        p_head = git(m_repo, "rev-parse", "HEAD").stdout.strip()

        events_file = m_repo / "reports" / "events.jsonl"
        events_file.parent.mkdir(parents=True, exist_ok=True)

        def write_event(ev_dict: dict) -> None:
            with open(events_file, "a", encoding="utf-8") as fp:
                fp.write(json.dumps(ev_dict, ensure_ascii=False) + "\n")

        def make_base_ev(wo="WO-T1", head=p_head, **overrides) -> dict:
            base_ev = {
                "schema": 1,
                "kind": "selftest_run",
                "wo": wo,
                "run_id": "test_run_01",
                "head": head,
                "started_at": "2026-11-06T00:00:00Z",
                "ended_at": "2026-11-06T00:01:00Z",
                "seconds": 60.0,
                "planned": 3,
                "executed": 3,
                "files": [
                    {"name": "check_p", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
                    {"name": "check_q", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
                    {"name": "check_r", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
                ],
                "completed": True,
                "stopped": False,
                "exit_code": 0,
            }
            base_ev.update(overrides)
            return base_ev

        # TS31: events.jsonl 없음 또는 다른 WO만 있음 -> NO_RUN
        ok_31a, codes_31a, _, _ = test_scope.check_merge(m_repo, "WO-T1")
        write_event(make_base_ev(wo="WO-T2"))
        ok_31b, codes_31b, _, _ = test_scope.check_merge(m_repo, "WO-T1")
        case(
            "TS31 events 부재 또는 타 WO 이벤트만 존재 -> NO_RUN",
            not ok_31a and codes_31a == ["NO_RUN"] and not ok_31b and codes_31b == ["NO_RUN"],
            f"codes_31a={codes_31a} codes_31b={codes_31b}",
        )

        # TS32: 기본 유효 이벤트 1개 -> ok True, PASS check-merge WO-T1 head=
        write_event(make_base_ev(wo="WO-T1"))
        ok_32, codes_32, lines_32, _ = test_scope.check_merge(m_repo, "WO-T1")
        case(
            "TS32 기본 정상 이벤트 -> ok True, PASS 출력",
            ok_32 and codes_32 == [] and lines_32[0].startswith(f"PASS check-merge WO-T1 head={p_head[:12]}"),
            f"ok_32={ok_32} codes_32={codes_32} lines={lines_32}",
        )

        # TS33: HEAD 불일치 이벤트만 존재 -> HEAD_MISMATCH
        events_file.unlink()
        write_event(make_base_ev(wo="WO-T1", head="0" * 40))
        ok_33, codes_33, _, _ = test_scope.check_merge(m_repo, "WO-T1")
        case(
            "TS33 HEAD SHA 불일치 -> HEAD_MISMATCH",
            not ok_33 and codes_33 == ["HEAD_MISMATCH"],
            f"codes_33={codes_33}",
        )

        # TS34: CLI 도구 격리 실행 검증
        if not CLI_TOOL.exists():
            print("SKIP TS34 CLI 없음(공개본) — 건너뜁니다")
            case("TS34 CLI 도구 실행 검증 (공개본 SKIP)", True, "CLI 없음 SKIP")
        else:
            # select --files
            p_sel = sh(r0, PY, str(CLI_TOOL), "select", "--files", "harness/widget.py", "--format", "names", "--root", str(r0))
            # check-wo PASS & FAIL
            wo_pass = r0 / "dev" / "WO-PASS.md"
            write(r0, "dev/WO-PASS.md", text_26)
            p_wo_ok = sh(r0, PY, str(CLI_TOOL), "check-wo", str(wo_pass), "--files", "harness/widget.py", "--root", str(r0))
            wo_fail = r0 / "dev" / "WO-FAIL.md"
            write(r0, "dev/WO-FAIL.md", text_27)
            p_wo_bad = sh(r0, PY, str(CLI_TOOL), "check-wo", str(wo_fail), "--files", "harness/widget.py", "--root", str(r0))
            p_wo_missing = sh(r0, PY, str(CLI_TOOL), "check-wo", str(r0 / "no_file.md"), "--root", str(r0))
            # check-merge
            # TS32 상황 재현
            events_file.unlink()
            write_event(make_base_ev(wo="WO-T1"))
            p_merge_ok = sh(m_repo, PY, str(CLI_TOOL), "check-merge", "WO-T1", "--root", str(m_repo))
            # TS33 상황 재현
            events_file.unlink()
            write_event(make_base_ev(wo="WO-T1", head="0" * 40))
            p_merge_bad = sh(m_repo, PY, str(CLI_TOOL), "check-merge", "WO-T1", "--root", str(m_repo))
            p_merge_id = sh(m_repo, PY, str(CLI_TOOL), "check-merge", "bad id", "--root", str(m_repo))

            cli_ok = (
                p_sel.returncode == 0
                and "check_a_cases" in p_sel.stdout
                and p_wo_ok.returncode == 0
                and p_wo_ok.stdout.startswith("PASS")
                and p_wo_bad.returncode == 1
                and p_wo_bad.stdout.startswith("FAIL SCOPE_INSUFFICIENT")
                and p_wo_missing.returncode == 2
                and p_merge_ok.returncode == 0
                and p_merge_ok.stdout.startswith("PASS")
                and p_merge_bad.returncode == 1
                and p_merge_bad.stdout.startswith("FAIL HEAD_MISMATCH")
                and p_merge_id.returncode == 2
            )
            case(
                "TS34 CLI 도구 격리 실행 (종료 코드 및 stdout/stderr 분리 검증)",
                cli_ok,
                f"sel={p_sel.returncode} wo_ok={p_wo_ok.returncode} wo_bad={p_wo_bad.returncode} merge_ok={p_merge_ok.returncode} merge_bad={p_merge_bad.returncode} merge_id={p_merge_id.returncode}",
            )

        # TS35: planned == executed == 2 (부분 실행) -> PARTIAL_RUN
        events_file.unlink()
        write_event(make_base_ev(wo="WO-T1", planned=2, executed=2, files=[
            {"name": "check_p", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
            {"name": "check_q", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
        ]))
        ok_35, codes_35, _, _ = test_scope.check_merge(m_repo, "WO-T1")
        case("TS35 planned == 2, executed == 2 (부분 실행) -> PARTIAL_RUN", not ok_35 and "PARTIAL_RUN" in codes_35, f"codes={codes_35}")

        # TS36: stopped True, completed False, exit_code 1 -> NOT_COMPLETED, STOPPED, NONZERO_EXIT
        events_file.unlink()
        write_event(make_base_ev(wo="WO-T1", planned=3, executed=2, completed=False, stopped=True, exit_code=1, files=[
            {"name": "check_p", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
            {"name": "check_q", "seconds": 1.0, "rc": 1, "status": "FAIL", "summary": "FAIL"},
        ]))
        ok_36, codes_36, _, _ = test_scope.check_merge(m_repo, "WO-T1")
        case(
            "TS36 중단 및 미완료 실행 -> NOT_COMPLETED, STOPPED, NONZERO_EXIT",
            not ok_36 and {"NOT_COMPLETED", "STOPPED", "NONZERO_EXIT"}.issubset(set(codes_36)),
            f"codes={codes_36}",
        )

        # TS37: 개별 파일 실패(status="FAIL", rc=1, exit_code=1) -> NONZERO_EXIT
        events_file.unlink()
        write_event(make_base_ev(wo="WO-T1", exit_code=1, files=[
            {"name": "check_p", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
            {"name": "check_q", "seconds": 1.0, "rc": 1, "status": "FAIL", "summary": "FAIL"},
            {"name": "check_r", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
        ]))
        ok_37, codes_37, _, _ = test_scope.check_merge(m_repo, "WO-T1")
        case("TS37 개별 파일 실패 -> NONZERO_EXIT", not ok_37 and "NONZERO_EXIT" in codes_37, f"codes={codes_37}")

        # TS38: 같은 HEAD에서 이벤트 순서 -> 마지막 이벤트 기준 판정
        events_file.unlink()
        # 통과 -> 실패 순서
        write_event(make_base_ev(wo="WO-T1", run_id="r1", exit_code=0))
        write_event(make_base_ev(wo="WO-T1", run_id="r2", exit_code=1, files=[
            {"name": "check_p", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
            {"name": "check_q", "seconds": 1.0, "rc": 1, "status": "FAIL", "summary": "FAIL"},
            {"name": "check_r", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
        ]))
        ok_38a, _, _, _ = test_scope.check_merge(m_repo, "WO-T1")
        # 실패 -> 통과 순서
        write_event(make_base_ev(wo="WO-T1", run_id="r3", exit_code=0))
        ok_38b, _, _, _ = test_scope.check_merge(m_repo, "WO-T1")
        case("TS38 복수 실행 시 파일 마지막 실행 기준 판정", (not ok_38a) and ok_38b, f"38a={ok_38a} 38b={ok_38b}")

        # TS39: 깨진 JSON, 비객체 JSON(배열·문자열 등) 및 비정상 스키마 이벤트 건너뜀
        events_file.unlink()
        with open(events_file, "a", encoding="utf-8") as fp:
            fp.write("{broken json line\n")
            fp.write("[]\n")  # 비객체 JSON (list)
            fp.write('"string_only"\n')  # 비객체 JSON (str)
            fp.write("null\n")  # 비객체 JSON (None)
            fp.write("123\n")  # 비객체 JSON (int)
            fp.write(json.dumps(make_base_ev(wo="WO-T1", exit_code=0, stopped=True)) + "\n")  # validate_event fails (stopped True with exit_code 0)
            fp.write(json.dumps(make_base_ev(wo="WO-T1", exit_code=0)) + "\n")  # valid pass
        ok_39, codes_39, _, warns_39 = test_scope.check_merge(m_repo, "WO-T1")
        case(
            "TS39 깨진 JSON 및 무효 이벤트 건너뜀 -> 유효 통과 이벤트 판정 및 경고",
            ok_39 and codes_39 == [] and any("BAD_LINE" in w for w in warns_39) and any("BAD_EVENT" in w for w in warns_39),
            f"ok_39={ok_39} codes={codes_39} warns={warns_39}",
        )

        # TS40: 실행된 파일 목록 불일치 -> FILESET_MISMATCH
        events_file.unlink()
        write_event(make_base_ev(wo="WO-T1", files=[
            {"name": "check_p", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
            {"name": "check_q", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
            {"name": "check_x", "seconds": 1.0, "rc": 0, "status": "OK", "summary": "OK"},
        ]))
        ok_40, codes_40, _, _ = test_scope.check_merge(m_repo, "WO-T1")
        case("TS40 실행 파일 집합 불일치 -> FILESET_MISMATCH", not ok_40 and "FILESET_MISMATCH" in codes_40, f"codes={codes_40}")

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    for name, ok, detail in results:
        print(f"{'OK ' if ok else 'BAD'} {name}" + (f"  — {detail}" if detail and not ok else ""))
    print(f"\n{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
