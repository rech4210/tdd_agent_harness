"""하네스 자기 검사: upgrade 가 하네스 소유 문서 · 역할 구간도 갱신 (WO-H40).

계약 (harness/upgrade.py, 기존 harness · adapters · templates 규칙에 더해)
- 하네스 소유 문서 = 대상 상류 커밋의 docs/ 에 있는 파일. 프로젝트의 그 파일이
    · 없으면 추가한다.
    · 지난 상류 커밋(harness/UPSTREAM)의 내용과 같으면(프로젝트가 안 고침) 대상 내용으로 바꾼다.
    · 다르면(프로젝트가 고침, 또는 지난 기록이 없음) 바꾸지 않고 “건너뜀” 줄에 경로를 적는다.
  상류 docs/ 에 없는 프로젝트 문서(HANDOFF · PRODUCT 등)는 건드리지 않는다.
- 역할 구간 = 루트 CLAUDE.md · AGENTS.md 의 <!-- harness:roles:begin --> … <!-- harness:roles:end --> 사이.
  지난 상류 커밋의 templates/roles/<프리셋>/<같은 파일 이름> 내용(앞뒤 공백 제거)과 구간 안이 정확히 같은 프리셋이 있으면
  그 프리셋의 대상 커밋 템플릿으로 구간 안만 바꾼다(구간 밖은 그대로). 맞는 프리셋이 없으면(프로젝트가 고침) 바꾸지 않고
  “건너뜀” 줄에 파일 이름을 적는다.
- 바뀐 문서 · 구간은 git 인덱스에 올린다(커밋은 하지 않는다). --dry-run 은 같은 판단을 출력만 하고 아무 파일도 바꾸지 않는다.
- 하네스 소유 경로 · 문서 · 구간 모두 바뀐 것이 없어도 harness/UPSTREAM 은 대상 커밋으로 기록한다.

사용: python tests/selftest/check_upgrade_docs_cases.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
BEGIN, END = "<!-- harness:roles:begin -->", "<!-- harness:roles:end -->"
sys.path.insert(0, str(Path(__file__).resolve().parent))


def git(repo: Path, *a: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")


def block(text: str) -> str:
    return text.split(BEGIN, 1)[1].split(END, 1)[0].strip() if BEGIN in text and END in text else "<없음>"


def append(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(text)


def files(root: Path) -> dict[str, bytes]:
    out = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and not rel.startswith(".git/") and "__pycache__" not in rel:
            out[rel] = p.read_bytes()
    return out


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), detail.replace("\n", " | ")[:220]))

    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.invalid"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.invalid")):
        os.environ.setdefault(k, v)
    base = Path(tempfile.mkdtemp(prefix="upgrade-docs-"))
    try:
        from check_project_cases import make_upstream, new_project
        up = make_upstream(base)
        # 옛 프리셋 안내문 이력을 합성 상류 커밋에 심어 U12/U14/U15 전환을 그대로 검증한다
        for rel, body in (
            ("templates/roles/codex-lead/AGENTS.md", "# legacy codex lead\n"),
            ("templates/roles/agy-lead/CLAUDE.md", "# legacy agy lead\n"),
        ):
            p_leg = up / rel
            p_leg.parent.mkdir(parents=True, exist_ok=True)
            p_leg.write_text(body, encoding="utf-8", newline="\n")
        git(up, "add", "templates/roles/codex-lead/AGENTS.md", "templates/roles/agy-lead/CLAUDE.md")
        git(up, "commit", "-qm", "seed legacy presets")
        proj = base / "proj"
        r = new_project(up, proj, "--package", "demo_app", "--upstream", str(up), "--commit")
        if r.returncode != 0:
            case("U00 준비: new_project", False, r.stdout + r.stderr)
            raise SystemExit
        # 프로젝트 쪽 수정: 역할 구간 밖 메모, AGENTS.md 구간 안 수정, threat-model 수정
        append(proj / "CLAUDE.md", "\n## 프로젝트 메모\n- 구간 밖은 그대로\n")
        a = (proj / "AGENTS.md").read_text(encoding="utf-8")
        (proj / "AGENTS.md").write_text(a.replace(END, "- 프로젝트가 구간 안에 쓴 줄\n" + END), encoding="utf-8", newline="\n")
        append(proj / "docs" / "threat-model.md", "\n<!-- 프로젝트 수정 -->\n")
        git(proj, "add", "-A")
        git(proj, "commit", "-qm", "project edits")
        handoff_before = (proj / "docs" / "HANDOFF.md").read_bytes() if (proj / "docs" / "HANDOFF.md").exists() else None
        # 상류 변경
        append(up / "docs" / "harness-sync.md", "\n<!-- U01 상류 변경 -->\n")
        append(up / "docs" / "threat-model.md", "\n<!-- U02 상류 변경 -->\n")
        append(up / "templates" / "roles" / "common" / "CLAUDE.md", "\n- U03 새 템플릿 줄\n")
        append(up / "templates" / "roles" / "common" / "AGENTS.md", "\n- U04 새 템플릿 줄\n")
        append(up / "docs" / "new-guide.md", "# 새 안내\n")
        git(up, "add", "-A")
        git(up, "commit", "-qm", "docs and role templates")
        target = git(up, "rev-parse", "HEAD").stdout.strip()

        before = files(proj)
        d = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main", "--dry-run"], cwd=proj,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        case("U07 --dry-run: 문서 · 역할 구간 판단을 출력하고 파일은 그대로",
             d.returncode == 0 and files(proj) == before and "docs/harness-sync.md" in d.stdout and "CLAUDE.md" in d.stdout,
             d.stdout + d.stderr)

        u = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main"], cwd=proj,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        out = u.stdout + u.stderr
        case("U01 고치지 않은 하네스 문서 → 상류 내용으로",
             u.returncode == 0 and (proj / "docs" / "harness-sync.md").read_bytes() == (up / "docs" / "harness-sync.md").read_bytes(), out)
        tm = (proj / "docs" / "threat-model.md").read_text(encoding="utf-8")
        skip_lines = [l for l in out.splitlines() if "건너뜀" in l]
        case("U02 프로젝트가 고친 하네스 문서 → 그대로, “건너뜀” 줄에 경로",
             "프로젝트 수정" in tm and "U02 상류 변경" not in tm and any("docs/threat-model.md" in l for l in skip_lines), out)
        c = (proj / "CLAUDE.md").read_text(encoding="utf-8")
        new_tpl = (up / "templates" / "roles" / "common" / "CLAUDE.md").read_text(encoding="utf-8").strip()
        case("U03 고치지 않은 역할 구간 → 새 공통 템플릿, 구간 밖 메모는 그대로",
             block(c) == new_tpl and "구간 밖은 그대로" in c and c.count(BEGIN) == 1, c[-200:])
        ag = (proj / "AGENTS.md").read_text(encoding="utf-8")
        case("U04 프로젝트가 고친 역할 구간 → 그대로, “건너뜀” 줄에 AGENTS.md",
             "프로젝트가 구간 안에 쓴 줄" in ag and "U04 새 템플릿 줄" not in ag
             and any("AGENTS.md" in l for l in skip_lines), out)
        case("U05 상류 docs/ 에 없는 프로젝트 문서는 그대로",
             handoff_before is None or (proj / "docs" / "HANDOFF.md").read_bytes() == handoff_before, "")
        case("U08 상류에 새로 생긴 문서 → 추가, 인덱스에 올라감",
             (proj / "docs" / "new-guide.md").exists()
             and "docs/new-guide.md" in git(proj, "diff", "--cached", "--name-only").stdout, out)
        staged = git(proj, "diff", "--cached", "--name-only").stdout
        case("U09 바뀐 문서 · 구간은 인덱스에 올리고 커밋하지 않음",
             "docs/harness-sync.md" in staged and "CLAUDE.md" in staged
             and git(proj, "rev-list", "--count", "HEAD").stdout.strip() == "2", staged)

        git(proj, "commit", "-qm", "upgrade")
        append(up / "dev" / "note-u06.md", "x\n")
        git(up, "add", "-A")
        git(up, "commit", "-qm", "non-owned change")
        target2 = git(up, "rev-parse", "HEAD").stdout.strip()
        u2 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main"], cwd=proj,
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        rec = (proj / "harness" / "UPSTREAM").read_text(encoding="utf-8").strip()
        case("U06 바뀐 것이 없어도 UPSTREAM 은 대상 커밋으로",
             u2.returncode == 0 and rec == target2 and rec != target, f"rec={rec[:10]} target2={target2[:10]} {u2.stdout[-120:]}")

        # U10 (HW-46 #2): resolved HW-*/WO-H* IDs in previous..target commit subjects warned read-only in dry-run & real upgrade
        append(proj / "docs" / "HANDOFF.md", "\n- 남은 항목: HW-901은 확인 필요\n")
        append(proj / "CLAUDE.md", "\n- 메모: WO-H902를 완료 대기\n")
        append(proj / "AGENTS.md", "\n- 메모: HW-901 과 HW-9010 구분\n")
        git(proj, "add", "docs/HANDOFF.md", "CLAUDE.md", "AGENTS.md")
        git(proj, "commit", "-qm", "stale refs note")
        handoff_u10 = (proj / "docs" / "HANDOFF.md").read_bytes()
        claude_u10 = (proj / "CLAUDE.md").read_bytes()
        agents_u10 = (proj / "AGENTS.md").read_bytes()
        append(up / "harness" / "upgrade.py", "\n# self-replace marker\n")
        git(up, "add", "harness/upgrade.py")
        git(up, "commit", "-qm", "feat(WO-H902): resolve HW-901")
        d10 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main", "--dry-run"], cwd=proj,
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        u10 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main"], cwd=proj,
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        hdr = "[알림] 이번 업그레이드에서 해결된 요청 참조가 남아 있습니다 (자동 수정 안 함):"
        dry_ok = (d10.returncode == 0 and hdr in d10.stdout
                  and "docs/HANDOFF.md" in d10.stdout and "HW-901" in d10.stdout
                  and "CLAUDE.md" in d10.stdout and "WO-H902" in d10.stdout
                  and "AGENTS.md" in d10.stdout and "HW-9010" in d10.stdout)
        real_ok = (u10.returncode == 0 and hdr in u10.stdout
                   and "docs/HANDOFF.md" in u10.stdout and "CLAUDE.md" in u10.stdout
                   and (proj / "docs" / "HANDOFF.md").read_bytes() == handoff_u10
                   and (proj / "CLAUDE.md").read_bytes() == claude_u10
                   and (proj / "AGENTS.md").read_bytes() == agents_u10)
        case("U10 HW-46 #2 dry-run · 실제 업그레이드(자기 교체 포함): 해결된 ID 참조 알림(자동 수정 안 함)",
             dry_ok and real_ok, f"dry={d10.stdout[-260:]} | real={u10.stdout[-260:]}")

        # U11 (WO-H245): 안내문이 없는 저장소를 업그레이드하면 templates/roles/common/ 에서 두 파일 모두 생성
        p11 = base / "proj_missing"
        r11 = new_project(up, p11, "--package", "demo_miss", "--upstream", str(up), "--commit")
        if r11.returncode != 0:
            case("U11 준비: new_project", False, r11.stdout + r11.stderr)
        else:
            (p11 / "AGENTS.md").unlink()
            (p11 / "CLAUDE.md").unlink()
            git(p11, "add", "-A")
            git(p11, "commit", "-qm", "remove guides")
            c11_before = git(p11, "rev-list", "--count", "HEAD").stdout.strip()
            u11 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main"], cwd=p11,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
            staged11 = git(p11, "diff", "--cached", "--name-only").stdout
            want_a11 = (up / "templates" / "roles" / "common" / "AGENTS.md").read_text(encoding="utf-8").strip()
            want_c11 = (up / "templates" / "roles" / "common" / "CLAUDE.md").read_text(encoding="utf-8").strip()
            case("U11 안내문 없는 저장소 → upgrade 가 AGENTS.md · CLAUDE.md 공통판 생성 · 스테이징 · 커밋 없음",
                 u11.returncode == 0
                 and (p11 / "AGENTS.md").is_file() and (p11 / "CLAUDE.md").is_file()
                 and block((p11 / "AGENTS.md").read_text(encoding="utf-8")) == want_a11
                 and block((p11 / "CLAUDE.md").read_text(encoding="utf-8")) == want_c11
                 and "AGENTS.md" in staged11 and "CLAUDE.md" in staged11
                 and git(p11, "rev-list", "--count", "HEAD").stdout.strip() == c11_before,
                 u11.stdout[-240:] + u11.stderr[-120:])

        # U12 (WO-H245): 옛 프리셋(codex-lead / agy-lead) 구간 + 구간 밖 중복 역할 글 → 공통판 전환 + 구간 밖 보존 + 알림
        p12 = base / "proj_legacy"
        r12 = new_project(up, p12, "--package", "demo_leg", "--upstream", str(up), "--commit")
        if r12.returncode != 0:
            case("U12 준비: new_project", False, r12.stdout + r12.stderr)
        else:
            leg_a = (up / "templates" / "roles" / "codex-lead" / "AGENTS.md").read_text(encoding="utf-8").strip()
            leg_c = (up / "templates" / "roles" / "agy-lead" / "CLAUDE.md").read_text(encoding="utf-8").strip()
            outside_a = "\n\n## 프로젝트 추가 메모\n리드 AGY, 검토 Carbon\n"
            outside_c = "\n\n## 로컬 메모\n검토자는 Carbon 사용\n"
            (p12 / "AGENTS.md").write_text(f"{BEGIN}\n{leg_a}\n{END}{outside_a}", encoding="utf-8", newline="\n")
            (p12 / "CLAUDE.md").write_text(f"{BEGIN}\n{leg_c}\n{END}{outside_c}", encoding="utf-8", newline="\n")
            git(p12, "add", "-A")
            git(p12, "commit", "-qm", "legacy preset with outside notes")
            want_a12 = (up / "templates" / "roles" / "common" / "AGENTS.md").read_text(encoding="utf-8").strip()
            want_c12 = (up / "templates" / "roles" / "common" / "CLAUDE.md").read_text(encoding="utf-8").strip()
            expected_lineno_a = len(f"{BEGIN}\n{want_a12}\n{END}\n\n## 프로젝트 추가 메모\n".splitlines()) + 1
            d12 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main", "--dry-run"], cwd=p12,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
            u12 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main"], cwd=p12,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
            got_a12 = (p12 / "AGENTS.md").read_text(encoding="utf-8")
            got_c12 = (p12 / "CLAUDE.md").read_text(encoding="utf-8")
            hdr12 = "관리 구간 밖에 역할 · 리드 · 검토자 관련 글이 남아 있습니다"
            case("U12 옛 프리셋 + 구간 밖 역할 글 → 공통판 전환 · 구간 밖 보존 · 파일:줄 알림(dry-run · 적용)",
                 d12.returncode == 0 and hdr12 in d12.stdout and f"AGENTS.md:{expected_lineno_a}:" in d12.stdout
                 and u12.returncode == 0 and hdr12 in u12.stdout and f"AGENTS.md:{expected_lineno_a}:" in u12.stdout
                 and "CLAUDE.md:" in u12.stdout and "Carbon" in u12.stdout
                 and block(got_a12) == want_a12 and got_a12.endswith(outside_a)
                 and block(got_c12) == want_c12 and got_c12.endswith(outside_c),
                 f"line={expected_lineno_a} dry={d12.stdout[-240:]} | real={u12.stdout[-240:]}")

        # U13 (WO-H245): 마커 없는 기존 AGENTS.md → 기존 글 보존 + 끝에 공통판 관리 구간 추가
        p13 = base / "proj_nomarker"
        r13 = new_project(up, p13, "--package", "demo_nm", "--upstream", str(up), "--commit")
        if r13.returncode != 0:
            case("U13 준비: new_project", False, r13.stdout + r13.stderr)
        else:
            hand_note = "# 수동 안내문\n\n리드 메모: 그대로 보존되어야 한다.\n"
            (p13 / "AGENTS.md").write_text(hand_note, encoding="utf-8", newline="\n")
            git(p13, "add", "AGENTS.md")
            git(p13, "commit", "-qm", "markerless AGENTS.md")
            u13 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main"], cwd=p13,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
            got13 = (p13 / "AGENTS.md").read_text(encoding="utf-8")
            want_a13 = (up / "templates" / "roles" / "common" / "AGENTS.md").read_text(encoding="utf-8").strip()
            case("U13 마커 없는 AGENTS.md → 기존 글 보존 + 공통판 관리 구간 추가",
                 u13.returncode == 0 and got13.startswith(hand_note) and block(got13) == want_a13
                 and "AGENTS.md:3:" in u13.stdout,
                 u13.stdout[-240:] + u13.stderr[-120:])

        # U14 (WO-H245, R01): config/role-state.json 저장소 → 실제 옛 프리셋 안내문도 미변경 · 미생성 · 건너뜀 알림
        p14 = base / "proj_rolestate"
        r14 = new_project(up, p14, "--package", "demo_rs", "--upstream", str(up), "--commit")
        if r14.returncode != 0:
            case("U14 준비: new_project", False, r14.stdout + r14.stderr)
        else:
            rs_leg_a = (up / "templates" / "roles" / "codex-lead" / "AGENTS.md").read_text(encoding="utf-8").strip()
            rs_agents = f"{BEGIN}\n{rs_leg_a}\n{END}\n"
            (p14 / "AGENTS.md").write_text(rs_agents, encoding="utf-8", newline="\n")
            (p14 / "CLAUDE.md").unlink()
            (p14 / "config" / "role-state.json").write_text('{"schema": 1, "phase": "ready"}\n', encoding="utf-8", newline="\n")
            git(p14, "add", "-A")
            git(p14, "commit", "-qm", "role-state fixture")
            u14 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main"], cwd=p14,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
            skip14 = [l for l in (u14.stdout + u14.stderr).splitlines() if "건너뜀" in l]
            case("U14 config/role-state.json 저장소 → 옛 프리셋 미변경 · 미생성 · 건너뜀 알림",
                 u14.returncode == 0
                 and (p14 / "AGENTS.md").read_text(encoding="utf-8") == rs_agents
                 and not (p14 / "CLAUDE.md").exists()
                 and any("AGENTS.md" in l and "role-state.json" in l for l in skip14)
                 and any("CLAUDE.md" in l and "role-state.json" in l for l in skip14),
                 u14.stdout[-260:] + u14.stderr[-120:])

        # U15 (WO-H245, F01): CP949 콘솔에서 구간 밖에 CP949 외 유니코드가 있는 역할 글 → 중단 없이 완료 · 바이트 보존
        p15 = base / "proj_cp949"
        r15 = new_project(up, p15, "--package", "demo_cp", "--upstream", str(up), "--commit")
        if r15.returncode != 0:
            case("U15 준비: new_project", False, r15.stdout + r15.stderr)
        else:
            leg_a15 = (up / "templates" / "roles" / "codex-lead" / "AGENTS.md").read_text(encoding="utf-8").strip()
            outside_a15 = "\n\n## 메모\n- ✅ 리드 AGY – 검토 Carbon ⚠️\n"
            (p15 / "AGENTS.md").write_text(f"{BEGIN}\n{leg_a15}\n{END}{outside_a15}", encoding="utf-8", newline="\n")
            git(p15, "add", "AGENTS.md")
            git(p15, "commit", "-qm", "legacy AGENTS with non-cp949 outside note")
            append(up / "docs" / "harness-sync.md", "\n<!-- U15 상류 변경 -->\n")
            git(up, "add", "docs/harness-sync.md")
            git(up, "commit", "-qm", "upstream change for U15")
            up_head15 = git(up, "rev-parse", "HEAD").stdout.strip()
            env_cp949 = {**os.environ, "PYTHONIOENCODING": "cp949", "PYTHONUTF8": "0"}
            d15 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main", "--dry-run"],
                                 cwd=p15, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_cp949)
            u15 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main"],
                                 cwd=p15, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_cp949)
            out_d15 = d15.stdout + d15.stderr
            out_u15 = u15.stdout + u15.stderr
            want_a15 = (up / "templates" / "roles" / "common" / "AGENTS.md").read_text(encoding="utf-8").strip()
            got_a15 = (p15 / "AGENTS.md").read_text(encoding="utf-8")
            rec15 = (p15 / "harness" / "UPSTREAM").read_text(encoding="utf-8").strip()
            staged15 = git(p15, "diff", "--cached", "--name-only").stdout
            hdr15 = "관리 구간 밖에 역할 · 리드 · 검토자 관련 글이 남아 있습니다"
            case("U15 CP949 콘솔 + 구간 밖 비-CP949 역할 글 → dry-run · 실제 업그레이드 성공 · 원문 바이트 보존 · UPSTREAM 갱신",
                 d15.returncode == 0 and u15.returncode == 0
                 and "Traceback" not in out_d15 and "UnicodeEncodeError" not in out_d15
                 and "Traceback" not in out_u15 and "UnicodeEncodeError" not in out_u15
                 and hdr15 in d15.stdout and "AGENTS.md:" in d15.stdout
                 and hdr15 in u15.stdout and "AGENTS.md:" in u15.stdout
                 and block(got_a15) == want_a15 and got_a15.endswith(outside_a15)
                 and "AGENTS.md" in staged15 and rec15 == up_head15,
                 f"d={d15.returncode}/{out_d15[-140:]} u={u15.returncode}/{out_u15[-140:]}")

        # U16 (WO-H245, F02): 마커 없는 비-UTF-8(UTF-16LE / CP949) 안내문 → 바이트 무변경 · 건너뜀(UTF-8 아님)
        p16 = base / "proj_nonutf8"
        r16 = new_project(up, p16, "--package", "demo_nu", "--upstream", str(up), "--commit")
        if r16.returncode != 0:
            case("U16 준비: new_project", False, r16.stdout + r16.stderr)
        else:
            raw_a16 = "# 수동 메모\r\n리드 메모\r\n".encode("utf-16")
            raw_c16 = "# 수동 메모\r\n검토 메모\r\n".encode("cp949")
            (p16 / "AGENTS.md").write_bytes(raw_a16)
            (p16 / "CLAUDE.md").write_bytes(raw_c16)
            git(p16, "add", "AGENTS.md", "CLAUDE.md")
            git(p16, "commit", "-qm", "non-utf8 markerless guides")
            d16 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main", "--dry-run"],
                                 cwd=p16, capture_output=True, text=True, encoding="utf-8", errors="replace")
            u16 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main"],
                                 cwd=p16, capture_output=True, text=True, encoding="utf-8", errors="replace")
            skip16 = [l for l in (u16.stdout + u16.stderr).splitlines() if "건너뜀" in l]
            staged16 = git(p16, "diff", "--cached", "--name-only").stdout
            case("U16 마커 없는 UTF-16LE / CP949 안내문 → 바이트 무변경 · UTF-8 아님 건너뜀 · 미스테이징",
                 d16.returncode == 0 and u16.returncode == 0
                 and "Traceback" not in d16.stderr and "Traceback" not in u16.stderr
                 and (p16 / "AGENTS.md").read_bytes() == raw_a16
                 and (p16 / "CLAUDE.md").read_bytes() == raw_c16
                 and any("AGENTS.md" in l and "UTF-8 아님" in l for l in skip16)
                 and any("CLAUDE.md" in l and "UTF-8 아님" in l for l in skip16)
                 and "AGENTS.md" not in staged16 and "CLAUDE.md" not in staged16,
                 f"d={d16.returncode}/{d16.stderr[-120:]} u={u16.returncode}/{u16.stdout[-200:]}")

        # U17: 상류가 한글 · 공백 이름의 파일을 더해도 같은 이름과 내용으로 들어온다 (git 기본 core.quotepath)
        p17 = base / "proj_kr_path"
        r17 = new_project(up, p17, "--package", "demo_kr", "--upstream", str(up), "--commit")
        names17 = ("docs/한글 안내.md", "templates/새 양식.md")
        for n17 in names17:
            (up / n17).write_text("# 한글 이름 파일\n", encoding="utf-8", newline="\n")
        git(up, "add", "-A")
        git(up, "commit", "-qm", "korean file names")
        git(p17, "config", "core.quotepath", "true")
        u17 = subprocess.run([PY, "harness/upgrade.py", "--remote", "upstream", "--ref", "main"],
                             cwd=p17, capture_output=True, text=True, encoding="utf-8", errors="replace")
        case("U17 한글 · 공백 파일 이름이 있는 상류 업그레이드 → 이름 · 내용 그대로",
             r17.returncode == 0 and u17.returncode == 0
             and all((p17 / n17).is_file() and (p17 / n17).read_text(encoding="utf-8") == "# 한글 이름 파일\n" for n17 in names17),
             f"u={u17.returncode} {[(p17 / n17).is_file() for n17 in names17]} {(u17.stdout + u17.stderr)[-240:]}")
    except SystemExit:
        pass
    finally:
        shutil.rmtree(base, ignore_errors=True)

    all_good = bool(rows)
    for name, good, detail in rows:
        all_good &= good
        print(f"{'OK ' if good else 'BAD'} {name}  — {detail}")
    print("결과: 모든 사례가 기대와 일치" if all_good else "결과: 기대와 다른 사례가 있다")
    return 0 if all_good else 1


if __name__ == "__main__":
    sys.exit(main())
