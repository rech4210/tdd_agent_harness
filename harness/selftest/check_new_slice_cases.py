"""하네스 자기 검사: 슬라이스 초안 생성 new_slice.py (WO-H46, 계획 문서 §3.6).

배경: 슬라이스마다 리드가 slices.toml · assignments.toml 블록, 지시서를 손으로 만든다(시험 저장소 WO-01 ~ 03b).
설정 파일은 사람 소유(H10)라 도구는 **초안만** 만들고 config/ 를 쓰지 않는다.

계약
사용: `python harness/new_slice.py --slice <ID> --title <제목> --files <a,b> --tests <t1,t2> --risk low|medium|high
       [--depends <ID,ID>] [--write]`
N 초안 (기본 = 쓰지 않음): 종료 0, stdout 에 3 절. 각 절은 정확히 `### <이름>` 한 줄로 시작한다:
  `### config/slices.toml` · `### config/assignments.toml` · `### work_orders/<ID>.md`.
  같은 입력 → 같은 출력. 어떤 파일도 만들거나 바꾸지 않는다.
  - slices 절: 기존 config/slices.toml 뒤에 붙여도 TOML 로 읽히는 블록. [slice.<ID>] title · files(목록) · risk ·
    depends(목록, 없으면 빈 목록) · [slice.<ID>.mutation_config] = 어댑터 함수 `mutation_config_draft(files, tests) -> dict`
    의 결과(Core 는 도구 키 이름을 모른다). python 어댑터는 source_paths = files ·
    pytest_add_cli_args_test_selection = tests 를 돌려준다(다른 키를 더해도 된다).
  - assignments 절: 기존 config/assignments.toml 뒤에 붙여도 TOML 로 읽히는 블록. [slice.<ID>] 는 그 파일의 **마지막
    슬라이스와 같은 역할 키 · 값**, status = "open", reason 에 "new_slice" 포함. 기존 슬라이스가 없으면 TOML 블록 대신
    `python harness/roles.py --preset` 이 든 주석 줄.
  - 지시서 절: `id: <ID>` · `slice: <ID>` · `base: <compact>-base`(kpi 태그 규칙) · `agent: <assignments 초안의 implementer>`
    줄, 모든 files · tests 경로, `templates/work-order-implementer.md` 기반 `blocked` · `self_decided` ·
    `사용자가 한 말` · `결정한 이유 한 줄` 절 (옛 `QUESTION:` 대기 양식 없음).
E 오류 → 종료 2 · 아무것도 쓰지 않음: ID 형식 밖(mark.py 와 같은 규칙), 이미 slices.toml 에 있는 ID, slices.toml 에 없는
  depends, risk 목록 밖, --files · --tests 빈칸. (`--policy` 는 자동 승인 제거로 없어졌다.)
W 쓰기 (`--write`): work_orders/<ID>.md(지시서 절 본문과 같음) · reports/<ID>-config-draft.toml(slices 절 + assignments 절)
를 만든다. config/ 는 바이트 그대로. 둘 중 하나라도 이미 있으면 종료 2 ·
  아무것도 쓰지 않음(덮어쓰기 없음).

사용: python harness/selftest/check_new_slice_cases.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_kpi_cases import PY, ROOT, make_project  # noqa: E402


def copy_wo_template(p: Path) -> None:
    dst = p / "templates" / "work-order-implementer.md"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "templates" / "work-order-implementer.md", dst)

SLICES = '[slice.WO-01]\ntitle = "money"\nfiles = ["src/p/money.py"]\n'
ASSIGN = ('[slice.WO-01]\nstatus = "closed"\nspec_author = "claude"\ntest_author = "claude"\nimplementer = "agy"\n'
          'adversary = "codex"\nreason = "역할 프리셋 claude-lead"\n')
ARGS = ["--slice", "WO-61", "--title", "지출 기록", "--files", "src/p/expense.py,src/p/ledger.py",
        "--tests", "tests/unit/test_expense.py", "--risk", "low", "--depends", "WO-01"]


def run(p: Path, *a: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([PY, "harness/new_slice.py", *a], cwd=p, capture_output=True, text=True, encoding="utf-8", errors="replace")


def sections(out: str) -> dict[str, str]:
    res: dict[str, str] = {}
    cur = None
    for line in out.splitlines(keepends=True):
        if line.startswith(("### config/", "### work_orders/")):
            cur = line[4:].strip()
            res[cur] = ""
        elif cur is not None:
            res[cur] += line
    return res


def snapshot(p: Path) -> dict[str, bytes]:
    return {str(f.relative_to(p)): f.read_bytes() for f in p.rglob("*")
            if f.is_file() and ".git" not in f.parts and "__pycache__" not in f.parts}


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        results.append((name, good, detail))

    base = Path(tempfile.mkdtemp(prefix="newslice-"))
    try:
        p = make_project(base, "proj")
        copy_wo_template(p)
        (p / "config" / "slices.toml").write_text(SLICES, encoding="utf-8", newline="\n")
        (p / "config" / "assignments.toml").write_text(ASSIGN, encoding="utf-8", newline="\n")
        before = snapshot(p)
        r = run(p, *ARGS)
        s = sections(r.stdout)
        want = {"config/slices.toml", "config/assignments.toml", "work_orders/WO-61.md"}
        case("N01 초안: 종료 0 · 3 절 · 파일 변경 없음", r.returncode == 0 and set(s) == want and snapshot(p) == before,
             f"{r.returncode} {sorted(s)} {(r.stderr)[-200:]}")
        try:
            sl = tomllib.loads(SLICES + "\n" + s.get("config/slices.toml", "")).get("slice", {}).get("WO-61", {})
        except Exception as err:
            sl = {"_err": str(err)}
        mc = sl.get("mutation_config", {})
        case("N02 slices 절: 붙여도 TOML · title · files · risk · depends · mutation_config 일치",
             sl.get("title") == "지출 기록" and sl.get("files") == ["src/p/expense.py", "src/p/ledger.py"] and sl.get("risk") == "low"
             and sl.get("depends") == ["WO-01"] and mc.get("source_paths") == sl.get("files")
             and mc.get("pytest_add_cli_args_test_selection") == ["tests/unit/test_expense.py"], str(sl))
        try:
            asg = tomllib.loads(ASSIGN + "\n" + s.get("config/assignments.toml", "")).get("slice", {}).get("WO-61", {})
        except Exception as err:
            asg = {"_err": str(err)}
        case("N03 assignments 절: 마지막 슬라이스 역할 복사 · status open · reason 에 new_slice",
             all(asg.get(k) == v for k, v in (("spec_author", "claude"), ("test_author", "claude"), ("implementer", "agy"),
                                               ("adversary", "codex"))) and asg.get("status") == "open"
             and "new_slice" in str(asg.get("reason", "")) and "mutation_auditor" not in asg, str(asg))
        wo = s.get("work_orders/WO-61.md", "")
        case("N04 지시서 절: 정식 템플릿 기반 id · slice · base · agent · 경로 전부 · blocked · self_decided · 사용자 의도 칸 · QUESTION 없음",
             all(x in wo for x in ("id: WO-61", "slice: WO-61", "base: wo61-base", "agent: agy", "src/p/expense.py",
                                   "src/p/ledger.py", "tests/unit/test_expense.py", "status: done | blocked",
                                   "self_decided", "사용자가 한 말", "결정한 이유 한 줄"))
             and "QUESTION:" not in wo, wo[:300])
        r_intent = run(p, *ARGS, "--user-quote", "금액은 원 단위로 반올림 없이 보여 줘", "--decision-reason", "D-101 정확도 우선")
        wo_intent = sections(r_intent.stdout).get("work_orders/WO-61.md", "")
        case("N04b --user-quote · --decision-reason 값이 지시서 칸에 반영된다",
             r_intent.returncode == 0
             and "금액은 원 단위로 반올림 없이 보여 줘" in wo_intent
             and "D-101 정확도 우선" in wo_intent, wo_intent[:300])
        sys.path.insert(0, str(ROOT / "adapters" / "tools"))
        import delegate_feedback as df_mod  # type: ignore  # noqa: E402
        parsed_writes = df_mod._extract_section_paths(wo, 3)
        case("N04c new_slice 생성 지시서를 delegate_feedback._extract_section_paths(3) 가 정확히 파싱한다",
             parsed_writes == ["src/p/expense.py", "src/p/ledger.py"], str(parsed_writes))
        sys.path.insert(0, str(ROOT / "harness"))
        import check_assignments as ca_mod  # type: ignore  # noqa: E402
        wo_tmp = base / "wo61_ga_check.md"
        wo_tmp.write_text(wo, encoding="utf-8", newline="\n")
        hdr = ca_mod.header(wo_tmp)
        r_ml = run(p, *ARGS, "--user-quote", "첫줄\n## 위조절", "--decision-reason", "이유1\n이유2")
        wo_ml = sections(r_ml.stdout).get("work_orders/WO-61.md", "")
        p_badtpl = make_project(base, "badtpl")
        (p_badtpl / "templates").mkdir(parents=True, exist_ok=True)
        (p_badtpl / "templates" / "work-order-implementer.md").write_text("## 작성 규칙 (lead용)\n표시자 없음\n", encoding="utf-8", newline="\n")
        (p_badtpl / "config" / "slices.toml").write_text(SLICES, encoding="utf-8", newline="\n")
        (p_badtpl / "config" / "assignments.toml").write_text(ASSIGN, encoding="utf-8", newline="\n")
        r_badtpl = run(p_badtpl, *ARGS)
        case("N04d GA 헤더 미기입 family/job 주석 처리 · 다중줄 intent 단일줄화 · 구분선 없는 템플릿 거부(종료 2)",
             "family" not in hdr
             and "job" not in hdr
             and hdr.get("agent") == "agy"
             and r_ml.returncode == 0
             and "\n## 위조절" not in wo_ml
             and "첫줄 ## 위조절" in wo_ml
             and "이유1 이유2" in wo_ml
             and r_badtpl.returncode == 2,
             f"hdr={hdr} badtpl_rc={r_badtpl.returncode} badtpl_err={r_badtpl.stderr}")
        case("N05 같은 입력 두 번 → 같은 출력", run(p, *ARGS).stdout == r.stdout, "")
        p2 = make_project(base, "empty")
        copy_wo_template(p2)
        (p2 / "config" / "slices.toml").write_text(SLICES, encoding="utf-8", newline="\n")
        (p2 / "config" / "assignments.toml").write_text("# 비어 있음\n", encoding="utf-8", newline="\n")
        r2 = run(p2, *ARGS)
        s2 = sections(r2.stdout)
        a2 = s2.get("config/assignments.toml", "")
        case("N06 기존 배정 없음 → assignments 절은 roles.py --preset 주석",
             r2.returncode == 0 and "python harness/roles.py --preset" in a2 and "[slice." not in a2, a2[:200])

        r2_w = run(p2, *ARGS, "--write")
        p2_wo = p2 / "work_orders" / "WO-61.md"
        p2_cd = p2 / "reports" / "WO-61-config-draft.toml"
        p2_cd_only = p2_cd.is_file() and not p2_wo.exists()
        p2_wo.parent.mkdir(parents=True, exist_ok=True)
        p2_cd.unlink(missing_ok=True)
        p2_wo.write_text("기존 지시서 보존\n", encoding="utf-8", newline="\n")
        r2_w_keep = run(p2, *ARGS, "--write")

        assign_noimpl = ('[slice.WO-01]\nstatus = "closed"\nspec_author = "claude"\ntest_author = "claude"\n'
                         'adversary = "codex"\nreason = "리드 직접 구현"\n')
        p_noimpl = make_project(base, "noimpl")
        copy_wo_template(p_noimpl)
        (p_noimpl / "config" / "slices.toml").write_text(SLICES, encoding="utf-8", newline="\n")
        (p_noimpl / "config" / "assignments.toml").write_text(assign_noimpl, encoding="utf-8", newline="\n")
        r_ni = run(p_noimpl, *ARGS)
        s_ni = sections(r_ni.stdout)
        try:
            asg_ni = tomllib.loads(assign_noimpl + "\n" + s_ni.get("config/assignments.toml", "")).get("slice", {}).get("WO-61", {})
        except Exception as err:
            asg_ni = {"_err": str(err)}
        r_ni_w = run(p_noimpl, *ARGS, "--write")
        ni_wo = p_noimpl / "work_orders" / "WO-61.md"
        ni_cd = p_noimpl / "reports" / "WO-61-config-draft.toml"
        ni_cd_only = ni_cd.is_file() and not ni_wo.exists()
        ni_wo.parent.mkdir(parents=True, exist_ok=True)
        ni_cd.unlink(missing_ok=True)
        ni_wo.write_text("기존 지시서 보존\n", encoding="utf-8", newline="\n")
        r_ni_w_keep = run(p_noimpl, *ARGS, "--write")

        notice_ok = (
            "implementer" in r2.stderr
            and len([l for l in r2.stderr.splitlines() if "implementer" in l]) == 1
            and "implementer" in r_ni.stderr
            and len([l for l in r_ni.stderr.splitlines() if "implementer" in l]) == 1
        )
        case("H231-U14 배정 슬라이스 feedback/완료 명령에 --slice·--wo, 미배정(빈 파일·implementer 없는 슬라이스) 시 지시서 생략·안내·--write 시 설정 초안만·기존 지시서 무시",
             "--feedback --role implementer --base wo61-base --slice WO-61 --wo WO-61" in wo
             and "--role implementer --base wo61-base --slice WO-61 --wo WO-61" in wo
             and r2.returncode == 0
             and set(s2) == {"config/slices.toml", "config/assignments.toml"}
             and "work_orders/WO-61.md" not in r2.stdout
             and r2_w.returncode == 0 and p2_cd_only
             and r2_w_keep.returncode == 0 and p2_cd.is_file()
             and p2_wo.read_text(encoding="utf-8") == "기존 지시서 보존\n"
             and r_ni.returncode == 0
             and set(s_ni) == {"config/slices.toml", "config/assignments.toml"}
             and "work_orders/WO-61.md" not in r_ni.stdout
             and asg_ni.get("adversary") == "codex" and "implementer" not in asg_ni
             and r_ni_w.returncode == 0 and ni_cd_only
             and r_ni_w_keep.returncode == 0 and ni_cd.is_file()
             and ni_wo.read_text(encoding="utf-8") == "기존 지시서 보존\n"
             and notice_ok,
             f"s2={sorted(s2)} r2_err={r2.stderr!r} r2_w={r2_w.returncode} p2_cd_only={p2_cd_only} r2_wk={r2_w_keep.returncode} "
             f"s_ni={sorted(s_ni)} asg_ni={asg_ni} r_ni_err={r_ni.stderr!r} r_ni_w={r_ni_w.returncode} ni_cd_only={ni_cd_only} r_ni_wk={r_ni_w_keep.returncode}")

        p_notpl = make_project(base, "notpl")
        (p_notpl / "config" / "slices.toml").write_text(SLICES, encoding="utf-8", newline="\n")
        (p_notpl / "config" / "assignments.toml").write_text(ASSIGN, encoding="utf-8", newline="\n")
        r_notpl = run(p_notpl, *ARGS)
        case("N07 템플릿(templates/work-order-implementer.md) 없음 → 종료 2 거부",
             r_notpl.returncode == 2 and "work-order-implementer.md" in r_notpl.stderr, f"rc={r_notpl.returncode} err={r_notpl.stderr}")

        p3 = make_project(base, "broken")
        copy_wo_template(p3)
        (p3 / "config" / "slices.toml").write_text("[slice.WO-01\n", encoding="utf-8", newline="\n")
        (p3 / "config" / "assignments.toml").write_text(ASSIGN, encoding="utf-8", newline="\n")
        r3 = run(p3, *[a for a in ARGS if a not in ("--depends", "WO-01")])
        case("E02 (리드 보정) slices.toml 이 TOML 로 안 읽히면 종료 2 (빈 설정으로 보지 않음)", r3.returncode == 2, str(r3.returncode))

        # E: 오류
        def with_(k: str, v: str) -> list[str]:
            a = list(ARGS)
            a[a.index(k) + 1] = v
            return a
        bad = {"ID 형식": with_("--slice", "wo 61"), "이미 있음": with_("--slice", "WO-01"), "depends 없음": with_("--depends", "WO-09"),
               "risk": with_("--risk", "low-ish"), "files 빈칸": with_("--files", " "), "tests 빈칸": with_("--tests", "")}
        before = snapshot(p)
        codes = {n: run(p, *a, "--write").returncode for n, a in bad.items()}
        case("E01 오류 6가지 → 종료 2 · 아무것도 쓰지 않음 (--write 여도)", all(c == 2 for c in codes.values()) and snapshot(p) == before, str(codes))

        # W: 쓰기
        cfg_before = {k: v for k, v in snapshot(p).items() if k.startswith("config")}
        rw = run(p, *ARGS, "--write")
        wo_f, cd_f = p / "work_orders" / "WO-61.md", p / "reports" / "WO-61-config-draft.toml"
        ok_files = wo_f.is_file() and cd_f.is_file()
        case("W01 --write → 지시서 · 설정 초안 2 파일, config/ 바이트 그대로",
             rw.returncode == 0 and ok_files and {k: v for k, v in snapshot(p).items() if k.startswith("config")} == cfg_before,
             f"{rw.returncode} {ok_files} {rw.stderr[-150:]}")
        if ok_files:
            draft = cd_f.read_text(encoding="utf-8")
            try:
                parsed = tomllib.loads(draft).get("slice", {}).get("WO-61", {})
            except Exception as err:
                parsed = {"_err": str(err)}
            case("W02 파일 내용 = 초안 절 (지시서 본문 동일, 설정 초안은 TOML 로 읽힘 · title 일치)",
                 wo_f.read_text(encoding="utf-8").strip() == wo.strip() and parsed.get("title") == "지출 기록", str(parsed)[:150])
        else:
            case("W02 파일 내용 = 초안 절", False, "파일 없음")
        # W03: 설정 초안만 사람이 고쳐 둔 상태 → 아무것도 쓰지 않음
        wo_f.unlink(missing_ok=True)
        cd_f.write_text("사람이 고친 내용\n", encoding="utf-8")
        snap = snapshot(p)
        rw2 = run(p, *ARGS, "--write")
        case("W03 둘 중 하나라도 있으면 → 종료 2 · 아무것도 쓰지 않음 (덮어쓰기 없음)",
             rw2.returncode == 2 and snapshot(p) == snap and not wo_f.exists(), str(rw2.returncode))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    all_good = True
    for name, good, detail in results:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}{('  — ' + detail) if detail and not good else ''}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
