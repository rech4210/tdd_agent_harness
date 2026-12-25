"""하네스 자기 검사: 검토 결과 출처 원본 대조 (WO-H165 PV1, WO-H170 GW2, WO-H190).

- PV1 · GW2: scripts/check_delegation.py — 검토 결과 머리말의 실행 증거를 세션 기록 원본(Codex rollout · Claude · AGY)과 대조.
  Orca 폴더 규칙은 없다(허용 작업 폴더 = 저장소 · 같은 저장소 등록 worktree · --allow-cwd). 결과 서식 검사는 하지 않는다.
  (비공개 도구 — 공개본에서는 이 사례를 건너뛴다.)

사용: python harness/selftest/check_delegation_cases.py
"""

from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
CHECK = ROOT / "scripts" / "check_delegation.py"


def run(args: list[str], cwd: Path, env: dict | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env or dict(os.environ, PYTHONIOENCODING="utf-8"), timeout=timeout)


def write(p: Path, data: str | bytes) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    return p


def main() -> int:
    rows: list[tuple[str, bool, str]] = []

    def case(name: str, good: bool, detail: str = "") -> None:
        rows.append((name, bool(good), detail.replace("\n", " | ")[:300]))

    def show(r: subprocess.CompletedProcess[str]) -> str:
        return f"rc={r.returncode} OUT {r.stdout[-160:]} ERR {r.stderr[-200:]}"

    base = Path(tempfile.mkdtemp(prefix="h120-"))
    try:
        # ── §4.4 check_delegation.py ────────────────────────────────────────────
        is_dev_repo = (ROOT / "public" / "export.toml").is_file() and (ROOT / "scripts" / "export_public.py").is_file()
        if not CHECK.exists() and not is_dev_repo:
            print("SKIP G3: scripts/check_delegation.py 없음(공개본 — 하네스 개발 저장소 전용)")
            return 0
        else:
            cw = base / "cd"
            cw.mkdir()
            n = [0]

            def rep(text: str | bytes, name: str | None = None) -> Path:
                n[0] += 1
                fname = name if name else f"r{n[0]:02d}.md"
                return write(cw / fname, text)

            # ── PV1 (WO-H165): 검토 실행 증거 픽스처 ─────────────────────────────
            codex_home = base / "codex-home"
            agy_brain = base / "agy-brain"
            claude_projects = base / "claude-projects"
            for d in (codex_home / "sessions", agy_brain, claude_projects):
                d.mkdir(parents=True, exist_ok=True)
            homes = ["--codex-home", str(codex_home), "--agy-brain", str(agy_brain),
                     "--claude-projects", str(claude_projects)]
            sid = [0]

            def new_uuid() -> str:
                sid[0] += 1
                return f"00000000-0000-4000-8000-{sid[0]:012d}"

            def jl(path: Path, recs: list[dict]) -> None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")

            def codex_session(final: str | None, cwd: Path | str | None = None, end: str | int = 1767225600,
                              originator: str = "codex_exec", model: str = "gpt-6.1-sol") -> str:
                u = new_uuid()
                name = f"rollout-2026-01-01T00-00-00-{u}.jsonl"
                recs = [
                    {"timestamp": "2025-12-31T23:50:00.000Z", "type": "session_meta",
                     "payload": {"id": u, "cwd": str(cwd if cwd is not None else cw), "originator": originator,
                                 "timestamp": "2025-12-31T23:50:00.000Z"}},
                    {"timestamp": "2025-12-31T23:50:01.000Z", "type": "turn_context",
                     "payload": {"model": model, "effort": "high", "cwd": str(cwd if cwd is not None else cw)}},
                ]
                if final is not None:
                    recs.append({"timestamp": "2025-12-31T23:59:00.000Z", "type": "event_msg",
                                 "payload": {"type": "task_complete", "last_agent_message": final,
                                             "started_at": 1767225000, "completed_at": end}})
                jl(codex_home / "sessions" / "2026" / "01" / "01" / name, recs)
                return name

            def claude_session(final: str, cwd: Path | str | None = None, end: str = "2025-12-31T23:59:00.000Z",
                               model: str = "claude-opus-5-5") -> str:
                u = new_uuid()
                recs = [
                    {"type": "user", "timestamp": "2025-12-31T23:50:00.000Z", "sessionId": u,
                     "cwd": str(cwd if cwd is not None else cw), "message": {"role": "user", "content": "review"}},
                    {"type": "assistant", "timestamp": end, "sessionId": u, "cwd": str(cwd if cwd is not None else cw),
                     "message": {"role": "assistant", "model": model,
                                 "content": [{"type": "text", "text": final}]}},
                ]
                jl(claude_projects / "C--proj" / f"{u}.jsonl", recs)
                return u

            def agy_run(final: str, mention: Path | str | None = None, end: str = "2025-12-31T23:59:00Z") -> str:
                u = new_uuid()
                where = Path(mention if mention is not None else cw) / "dev" / "x.md"
                recs = [
                    {"step_index": "0", "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                     "created_at": "2025-12-31T23:50:00Z", "content": "review"},
                    {"step_index": "1", "source": "MODEL", "type": "GENERIC", "status": "DONE",
                     "created_at": "2025-12-31T23:55:00Z",
                     "content": f"read [x.md](file:///{where.as_posix()})"},
                    {"step_index": "2", "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                     "created_at": end, "content": final},
                ]
                jl(agy_brain / u / ".system_generated" / "logs" / "transcript.jsonl", recs)
                return u

            def with_evidence(text: str, tool: str, ident: str) -> str:
                first, _, rest = text.partition("\n")
                return f"{first}\n- 실행 증거: {tool} `{ident}`\n{rest}"

            def rep_ev(text: str, name: str | None = None, **kw) -> Path:
                """정상 codex 세션을 만들어 증거 줄을 붙인 검토 결과 파일 (기존 --kind review 사례용)."""
                wo = re.search(r"WO-H\d+", name or "")
                if wo and wo.group(0) not in text:  # 일감 결속: 파일 이름의 WO 가 응답에 있어야 한다
                    first, _, rest = text.partition("\n")
                    text = f"{first}\n- 대상: {wo.group(0)}\n{rest}"
                return rep(with_evidence(text, "codex", codex_session(text, **kw)), name=name)

            def check(p: Path | str, *extra: str) -> subprocess.CompletedProcess[str]:
                more = homes if "review" in extra else []
                return run([PY, str(CHECK), str(p), *extra, *more], cw)

            def fails(r: subprocess.CompletedProcess[str], code: str) -> list[str]:
                return [l for l in r.stdout.splitlines() if l.startswith(f"FAIL {code}")]

            # --- PV1: 검토 실행 증거 대조 (E01 ~ E16, WO-H165 · HD-104) ---
            ev_body = (
                "# 구현 적대 검토 보고서 · WO-H165 (r1)\n\n"
                "- 검토자 모델: Codex `gpt-6.1-sol` · effort high · 종류 impl\n"
                "- 판정 결과: **PASS** (차단 0 · 수정 1 · 기록 1)\n\n"
                "| ID | 제안 등급 | 계약 줄 또는 범위 | 재현 | 주장 ↔ 증거 | 범위 안/밖 |\n"
                "|:---|:---|:---|:---|:---|:---|\n"
                "| IMPL-R1-01 | 수정 | §3 | 없음 | `check.py:1` | 범위 안 |\n"
                "| IMPL-R1-02 | 기록 | §4 | 없음 | `check.py:2` | 범위 밖 |\n"
            )
            ev_name = "REVIEW-WO-H165-impl-r1.md"

            def ev_lines(r: subprocess.CompletedProcess[str]) -> list[str]:
                return [l for l in r.stdout.splitlines() if l.startswith("FAIL evidence:")]

            def ev_fail(r: subprocess.CompletedProcess[str], word: str) -> bool:
                return r.returncode == 1 and any(word in l for l in ev_lines(r))

            r = check(rep(ev_body, name=ev_name), "--kind", "review")
            case("E01 위조 재현: 증거 줄 없음 → 종료 1, FAIL evidence: 증거 줄 없음",
                 ev_fail(r, "증거 줄 없음"), show(r))

            r = check(rep_ev(ev_body, name=ev_name), "--kind", "review")
            case("E02 정상 codex 세션 → 종료 0 PASS, FAIL 없음",
                 r.returncode == 0 and "PASS" in r.stdout and not ev_lines(r), show(r))

            r = check(rep(with_evidence(ev_body, "codex", "rollout-2026-01-01T00-00-00-"
                                        "00000000-0000-4000-8000-999999999999.jsonl"), name=ev_name), "--kind", "review")
            case("E03 세션 이름이 찾는 곳에 없음 → 종료 1, 세션 없음", ev_fail(r, "세션 없음"), show(r))

            other = base / "other-lane"
            other.mkdir(exist_ok=True)
            p_e04 = rep(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=other)), name=ev_name)
            r = check(p_e04, "--kind", "review")
            case("E04 codex 세션 cwd 가 다른 폴더 → 종료 1, 작업 폴더", ev_fail(r, "작업 폴더"), show(r))

            r = check(p_e04, "--kind", "review", "--allow-cwd", str(other))
            case("E05 E04 + --allow-cwd 그 폴더 → 종료 0", r.returncode == 0 and not ev_lines(r), show(r))

            # Orca 폴더 규칙 없음(WO-H190): Orca 작업 공간 이름이어도 저장소 · 등록 worktree 밖이면 거부, --allow-cwd 로 지정하면 허용
            orca_ws = base / "orca" / "workspaces" / f"{cw.name}-dev-origin" / "ws1"
            orca_ws.mkdir(parents=True, exist_ok=True)
            p_e06 = rep(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=orca_ws)), name=ev_name)
            r = check(p_e06, "--kind", "review")
            r2 = check(p_e06, "--kind", "review", "--allow-cwd", str(orca_ws))
            case("E06 cwd 가 Orca 작업 공간 이름 아래 → 종료 1, 작업 폴더 · --allow-cwd 지정 시 종료 0 (Orca 규칙 없음)",
                 ev_fail(r, "작업 폴더") and r2.returncode == 0 and not ev_lines(r2), show(r) + " // " + show(r2))

            r = check(rep(with_evidence(ev_body, "codex", codex_session(ev_body, end=4102444800)), name=ev_name),
                      "--kind", "review")
            case("E07 세션 끝 시각이 결과 파일 작성 뒤 → 종료 1, 시각 역전", ev_fail(r, "시각 역전"), show(r))

            r = check(rep(with_evidence(ev_body, "codex",
                                        codex_session(ev_body.replace("**PASS**", "**REVISE**"))), name=ev_name),
                      "--kind", "review")
            case("E08 마지막 응답 판정 REVISE · 파일 PASS → 종료 1, 판정 불일치", ev_fail(r, "판정 불일치"), show(r))

            extra_row = "| IMPL-R1-03 | 차단 | §5 | 명령: x 기대: a 실제: b | `check.py:3` | 범위 안 |\n"
            r = check(rep(with_evidence(ev_body, "codex", codex_session(ev_body + extra_row)), name=ev_name),
                      "--kind", "review")
            case("E09 마지막 응답에 지적 ID 하나 더 → 종료 1, 지적 불일치", ev_fail(r, "지적 불일치"), show(r))

            # HD-110: originator 는 실행 표면 라벨 — Orca 구조화 세션은 orca_desktop 으로 기록한다(실제 Codex rollout). 판정에 쓰지 않는다.
            r = check(rep(with_evidence(ev_body, "codex", codex_session(ev_body, originator="orca_desktop")), name=ev_name),
                      "--kind", "review")
            case("E10 originator orca_desktop(Orca 구조화 Codex 세션) → 종료 0 PASS, FAIL 없음",
                 r.returncode == 0 and "PASS" in r.stdout and not ev_lines(r), show(r))

            r = check(rep(with_evidence(ev_body, "codex", codex_session(ev_body, model="gpt-6-luna")), name=ev_name),
                      "--kind", "review")
            case("E11 머리말 gpt-6.1-sol · 세션 모델 gpt-6-luna → 종료 1, 모델 불일치", ev_fail(r, "모델 불일치"), show(r))

            n12 = codex_session(ev_body)
            r = check(rep(with_evidence(with_evidence(ev_body, "codex", n12), "codex", n12), name=ev_name),
                      "--kind", "review")
            case("E12 증거 줄 두 개 → 종료 1, 증거 줄 여러 개", ev_fail(r, "증거 줄 여러 개"), show(r))

            r = check(rep(with_evidence(ev_body, "codex", "../" + codex_session(ev_body)), name=ev_name),
                      "--kind", "review")
            case("E13 식별자에 ../ → 종료 1, 식별자 형식", ev_fail(r, "식별자 형식"), show(r))

            cl_body = ev_body.replace("Codex `gpt-6.1-sol`", "Claude `claude-opus-5-5`")
            r_c = check(rep(with_evidence(cl_body, "claude", claude_session(cl_body)), name=ev_name), "--kind", "review")
            r_a = check(rep(with_evidence(ev_body, "agy", agy_run(ev_body)), name=ev_name), "--kind", "review")
            case("E14 정상 claude 세션 · 정상 agy 실행 → 각 종료 0",
                 r_c.returncode == 0 and r_a.returncode == 0 and not ev_lines(r_c) and not ev_lines(r_a),
                 show(r_c) + " // " + show(r_a))

            r_c = check(rep(with_evidence(cl_body, "claude", claude_session(cl_body, cwd=other)), name=ev_name),
                        "--kind", "review")
            r_a = check(rep(with_evidence(ev_body, "agy", agy_run(ev_body, mention=other)), name=ev_name),
                        "--kind", "review")
            case("E15 claude cwd 다른 폴더 · agy 기록에 허용 경로 없음 → 각 종료 1, 작업 폴더",
                 ev_fail(r_c, "작업 폴더") and ev_fail(r_a, "작업 폴더"), show(r_c) + " // " + show(r_a))

            gr = base / "ev-git"
            gr.mkdir(exist_ok=True)
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=gr, check=True)
            p16 = gr / "dev" / "review" / ev_name
            p16.parent.mkdir(parents=True, exist_ok=True)
            p16.write_text(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=gr, end=1769904000)),
                           encoding="utf-8")
            genv = dict(os.environ, GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
            subprocess.run(["git", "add", "-A"], cwd=gr, check=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "r"],
                           cwd=gr, check=True, env=genv)
            r = run([PY, str(CHECK), str(p16), "--kind", "review", *homes], gr)
            case("E16 git 추적 파일: 커밋 시각 < 세션 끝 → 종료 1, 시각 역전 (수정 시각이 아니라 커밋 시각)",
                 ev_fail(r, "시각 역전"), show(r))

            # --- PV1 검토 r1 반영 (E17 ~ E30) ---
            n17 = codex_session(ev_body)
            rep(with_evidence(ev_body, "codex", n17), name="REVIEW-WO-H165-spec-r1.md")
            r = check(rep(with_evidence(ev_body, "codex", n17), name=ev_name), "--kind", "review")
            case("E17 같은 세션을 다른 결과 파일이 이미 인용 → 종료 1, 세션 재사용 (R1-01)",
                 ev_fail(r, "세션 재사용"), show(r))
            (cw / "REVIEW-WO-H165-spec-r1.md").unlink()

            body154 = ev_body.replace("WO-H165", "WO-H154")
            r = check(rep(with_evidence(body154, "codex", codex_session(body154)), name=ev_name), "--kind", "review")
            case("E18 다른 일감(WO-H154) 세션을 WO-H165 결과로 → 종료 1, 일감 불일치 (R1-01)",
                 ev_fail(r, "일감 불일치"), show(r))

            r = check(rep(with_evidence(ev_body, "codex", codex_session(ev_body, cwd="\\\\?\\" + str(cw))),
                          name=ev_name), "--kind", "review")
            case("E20 cwd 가 Windows 확장 경로 \\\\?\\<같은 폴더> → 종료 0 (R1-03)",
                 r.returncode == 0 and not ev_lines(r), show(r))

            deco = ev_body.replace("- 판정 결과: **PASS**", "- **판정 결과**: **PASS**")
            r = check(rep(with_evidence(deco, "codex", codex_session(deco.replace("**PASS**", "**REVISE**"))),
                          name=ev_name), "--kind", "review")
            case("E21 라벨까지 장식한 판정 · 세션 REVISE vs 파일 PASS → 종료 1, 판정 불일치 (R1-04)",
                 ev_fail(r, "판정 불일치"), show(r))

            fenced = ev_body.replace("- 판정 결과: **PASS**", "```\n판정: PASS\n```\n- 판정 결과: **REVISE**")
            sess_pass = ev_body
            r = check(rep(with_evidence(fenced, "codex", codex_session(sess_pass)), name=ev_name), "--kind", "review")
            case("E22 코드 울타리 안 '판정: PASS' + 본문 REVISE, 세션 PASS → 종료 1, 판정 불일치 (R1-04)",
                 ev_fail(r, "판정 불일치"), show(r))

            two_id = (
                "# 검토 · WO-H165 (r1)\n\n- 판정 결과: **PASS**\n\n"
                "| ID | 제안 등급 | 계약 줄 또는 범위 | 재현 | 주장 ↔ 증거 | 범위 안/밖 | ID |\n"
                "|:---|:---|:---|:---|:---|:---|:---|\n"
                "| COVER | 기록 | §1 | 없음 | `a:1` | 범위 안 | {x} |\n"
            )
            r = check(rep(with_evidence(two_id.format(x="F2"), "codex", codex_session(two_id.format(x="F1"))),
                          name=ev_name), "--kind", "review")
            case("E23 ID 열 두 개 · 형식 검사와 같은 (마지막) ID 열에서 F1 vs F2 → 종료 1, 지적 불일치 (R1-05)",
                 ev_fail(r, "지적 불일치"), show(r))

            gr2 = base / "ev-git2"
            (gr2 / "dev" / "review").mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=gr2, check=True)
            p24 = gr2 / "dev" / "review" / ev_name
            p24.write_text("old\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=gr2, check=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "a"],
                           cwd=gr2, check=True, env=genv)
            subprocess.run(["git", "rm", "-q", str(p24)], cwd=gr2, check=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "d"],
                           cwd=gr2, check=True, env=genv)
            p24.parent.mkdir(parents=True, exist_ok=True)
            p24.write_text(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=gr2, end=1769904000)),
                           encoding="utf-8")
            r = run([PY, str(CHECK), str(p24), "--kind", "review", *homes], gr2)
            case("E24 지금 미추적 파일(과거에 같은 경로를 더하고 지운 이력) → 수정 시각 사용, 종료 0 (R1-06)",
                 r.returncode == 0 and not ev_lines(r), show(r))

            spaced = base / "project space"
            spaced.mkdir(exist_ok=True)
            p25 = spaced / ev_name
            p25.write_text(with_evidence(ev_body, "agy", agy_run(ev_body, mention=spaced)), encoding="utf-8")
            r_a = run([PY, str(CHECK), str(p25), "--kind", "review", *homes], spaced)
            u25 = new_uuid()
            jl(agy_brain / u25 / ".system_generated" / "logs" / "transcript.jsonl", [
                {"step_index": "1", "source": "MODEL", "type": "GENERIC", "created_at": "2025-12-31T23:55:00Z",
                 "content": "read [x](file:///" + spaced.as_posix().replace(" ", "%20") + "/x.md)"},
                {"step_index": "2", "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2025-12-31T23:59:00Z",
                 "content": ev_body}])
            p25b = spaced / "REVIEW-WO-H165-impl-r2.md"
            p25b.write_text(with_evidence(ev_body, "agy", u25), encoding="utf-8")
            r_b = run([PY, str(CHECK), str(p25b), "--kind", "review", *homes], spaced)
            case("E25 공백 있는 허용 폴더 · 일반 경로와 %20 URI 각각 → 종료 0 (R1-07)",
                 r_a.returncode == 0 and r_b.returncode == 0, show(r_a) + " // " + show(r_b))

            outside = base / "outside.jsonl"
            outside.write_text((codex_home / "sessions" / "2026" / "01" / "01" / n17).read_text(encoding="utf-8"),
                               encoding="utf-8")
            link_name = f"rollout-2026-01-01T00-00-00-{new_uuid()}.jsonl"
            link = codex_home / "sessions" / "2026" / "01" / "01" / link_name
            try:
                os.symlink(outside, link)
                linked = True
            except (OSError, NotImplementedError):
                linked = False
            if linked:
                r = check(rep(with_evidence(ev_body, "codex", link_name), name=ev_name), "--kind", "review")
                case("E26 찾는 곳 안의 심볼릭 링크가 밖 파일을 가리킴 → 종료 1, 찾는 곳 밖 세션 (R1-08)",
                     ev_fail(r, "찾는 곳 밖"), show(r))
            else:
                print("SKIP E26 심볼릭 링크를 만들 수 없음(권한) — 링크 거부 검사는 Linux · 개발자 모드에서")

            u27 = new_uuid()
            n27 = f"rollout-2026-01-01T00-00-00-{u27}.jsonl"
            jl(codex_home / "sessions" / "2026" / "01" / "01" / n27, [
                {"timestamp": "2025-12-31T23:50:00.000Z", "type": "session_meta",
                 "payload": {"id": u27, "cwd": str(cw), "originator": "codex_exec"}},
                {"timestamp": "2025-12-31T23:50:01.000Z", "type": "turn_context", "payload": {"model": "gpt-6.1-sol"}},
                {"timestamp": "2025-12-31T23:55:00.000Z", "type": "turn_context", "payload": {"model": "gpt-6-luna"}},
                {"timestamp": "2025-12-31T23:59:00.000Z", "type": "event_msg",
                 "payload": {"type": "task_complete", "last_agent_message": ev_body, "completed_at": 1767225600}}])
            r = check(rep(with_evidence(ev_body, "codex", n27), name=ev_name), "--kind", "review")
            case("E27 첫 turn Sol · 최종 응답 turn Luna · 머리말 Sol → 종료 1, 모델 불일치 (R1-09)",
                 ev_fail(r, "모델 불일치"), show(r))

            u28 = new_uuid()
            jl(claude_projects / "C--proj" / f"{u28}.jsonl", [
                {"type": "user", "timestamp": "2025-12-31T23:50:00.000Z", "sessionId": u28, "cwd": str(cw),
                 "message": {"role": "user", "content": "review"}},
                {"type": "assistant", "timestamp": "2025-12-31T23:59:00.000Z", "cwd": str(cw),
                 "message": {"role": "assistant", "model": "claude-opus-5-5",
                             "content": [{"type": "text", "text": cl_body}]}}])
            r = check(rep(with_evidence(cl_body, "claude", u28), name=ev_name), "--kind", "review")
            case("E28 claude 최종 응답 기록에 sessionId 없음(사용자 기록만 일치) → 종료 1, 세션 형식 (R1-10)",
                 ev_fail(r, "세션 형식"), show(r))

            u29 = new_uuid()
            jl(agy_brain / u29 / ".system_generated" / "logs" / "transcript.jsonl", [
                {"step_index": "1", "source": "MODEL", "type": "GENERIC", "created_at": "2025-12-31T23:55:00Z",
                 "content": f"read file:///{cw.as_posix()}/x.md"},
                {"step_index": "2", "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "not-a-time",
                 "content": ev_body}])
            r = check(rep(with_evidence(ev_body, "agy", u29), name=ev_name), "--kind", "review")
            case("E29 agy 최종 응답 시각 해석 불가(앞 기록은 정상) → 종료 1, 시각 역전 (R1-11)",
                 ev_fail(r, "시각 역전"), show(r))

            disj_f = ev_body.replace("IMPL-R1-01", "ZZ-01").replace("IMPL-R1-02", "ZZ-02")
            r_i = check(rep(with_evidence(disj_f, "codex", codex_session(ev_body)), name=ev_name), "--kind", "review")
            fail_f = ev_body.replace("**PASS**", "**FAIL**")
            r_v = check(rep(with_evidence(ev_body, "codex", codex_session(fail_f)), name=ev_name), "--kind", "review")
            case("E30 서로 겹치지 않는 ID 집합 · PASS vs FAIL → 각 종료 1 (고정값 변이 검출, R1-12)",
                 ev_fail(r_i, "지적 불일치") and ev_fail(r_v, "판정 불일치"), show(r_i) + " // " + show(r_v))

            # --- PV1 검토 r2 반영 (E31 ~ E39) ---
            r = check(rep(with_evidence(ev_body, "codex", codex_session(ev_body)), name="review.md"), "--kind", "review")
            case("E31 결과 파일 이름에 WO 없음(review.md) → 종료 1, 일감 불일치 (R2-01)", ev_fail(r, "일감 불일치"), show(r))

            r = check(rep(with_evidence(ev_body, "codex", codex_session(body154)), name="REVIEW-WO-H154-impl-r2.md"),
                      "--kind", "review")
            case("E32 이름 WO-H154 · 세션 WO-H154 · 본문 WO-H165 → 종료 1, 일감 불일치 (R2-01)",
                 ev_fail(r, "일감 불일치"), show(r))

            split_tbl = (
                "# 검토 · WO-H165 (r1)\n\n- 판정 결과: **PASS**\n\n"
                "| ID | 제안 등급 | 계약 줄 또는 범위 | 재현 | 주장 ↔ 증거 | 범위 안/밖 |\n"
                "|:---|:---|:---|:---|:---|:---|\n"
                "| {a} | 기록 | §1 | 없음 | `a:1` | 범위 안 |\n"
                "```\n예시\n```\n"
                "| {b} | 기록 | §1 | 없음 | `a:1` | 범위 안 |\n"
            )
            r = check(rep(with_evidence(split_tbl.format(a="F2", b="F1"), "codex",
                                        codex_session(split_tbl.format(a="F1", b="F2"))), name=ev_name),
                      "--kind", "review")
            case("E33 코드 울타리로 끊긴 표: 첫 표 F2 vs F1 → 종료 1, 지적 불일치 (R2-02)", ev_fail(r, "지적 불일치"), show(r))

            nested = ev_body.replace("- 판정 결과: **PASS**",
                                     "````\n```\n판정: PASS\n```\n````\n~~~\n~~\n판정: PASS\n~~~\n- 판정 결과: **REVISE**")
            r = check(rep(with_evidence(nested, "codex", codex_session(ev_body)), name=ev_name), "--kind", "review")
            case("E34 긴 백틱 · 틸드 울타리 안 '판정: PASS', 본문 REVISE · 세션 PASS → 종료 1, 판정 불일치 (R2-03)",
                 ev_fail(r, "판정 불일치"), show(r))

            u35 = new_uuid()
            jl(agy_brain / u35 / ".system_generated" / "logs" / "transcript.jsonl", [
                {"step_index": "1", "source": "MODEL", "type": "GENERIC", "created_at": "2025-12-31T23:55:00Z",
                 "content": f"read {cw.as_posix()}/../foreign/x.md"},
                {"step_index": "2", "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2025-12-31T23:59:00Z",
                 "content": ev_body}])
            r = check(rep(with_evidence(ev_body, "agy", u35), name=ev_name), "--kind", "review")
            case("E35 agy 기록 경로 <root>/../foreign → 종료 1, 작업 폴더 (R2-04)", ev_fail(r, "작업 폴더"), show(r))

            u36 = new_uuid()
            jl(agy_brain / u36 / ".system_generated" / "logs" / "transcript.jsonl", [
                {"step_index": "1", "source": "MODEL", "type": "GENERIC", "created_at": "2025-12-31T23:55:00Z",
                 "content": f"read file:///{cw.as_posix()}/x.md"},
                {"step_index": "2", "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2025-12-31T23:59:00Z",
                 "content": ev_body},
                {"step_index": "3", "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2100-01-01T00:00:00Z",
                 "content": ""}])
            r = check(rep(with_evidence(ev_body, "agy", u36), name=ev_name), "--kind", "review")
            case("E36 agy 정상 응답 뒤 빈 PLANNER_RESPONSE(2100년) → 종료 1, 마지막 응답 없음 (R2-05)",
                 ev_fail(r, "마지막 응답 없음"), show(r))

            u37 = "abcdef12-3456-4abc-8def-0123456789ab"  # 영문자가 있어야 대소문자 차이가 생긴다
            jl(agy_brain / u37 / ".system_generated" / "logs" / "transcript.jsonl", [
                {"step_index": "1", "source": "MODEL", "type": "GENERIC", "created_at": "2025-12-31T23:55:00Z",
                 "content": f"read file:///{cw.as_posix()}/x.md"},
                {"step_index": "2", "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2025-12-31T23:59:00Z",
                 "content": ev_body}])
            rep(with_evidence(ev_body, "agy", u37), name="REVIEW-WO-H165-spec-r1.md")
            r = check(rep(with_evidence(ev_body, "agy", u37.upper()), name=ev_name), "--kind", "review")
            case("E37 같은 agy ID 를 대문자로 다시 인용 → 종료 1, 세션 재사용 (R2-06)", ev_fail(r, "세션 재사용"), show(r))
            (cw / "REVIEW-WO-H165-spec-r1.md").unlink()

            gr3 = base / "ev-git3"
            (gr3 / "dev" / "review").mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=gr3, check=True)
            (gr3 / "dev" / "review" / "REVIEW-WO-H165-impl-r2.md").write_text("tracked\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=gr3, check=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "a"],
                           cwd=gr3, check=True, env=genv)
            p38 = gr3 / "dev" / "review" / "REVIEW-WO-H165-impl-r[2].md"
            p38.write_text(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=gr3, end=1769904000)),
                           encoding="utf-8")
            r = run([PY, str(CHECK), str(p38), "--kind", "review", *homes], gr3)
            case("E38 미추적 '...-r[2].md' 옆에 추적 '...-r2.md' → 경로 패턴 아님, 수정 시각 사용 · 종료 0 (R2-07)",
                 r.returncode == 0 and not ev_lines(r), show(r))

            u39 = new_uuid()
            jl(agy_brain / u39 / ".system_generated" / "logs" / "transcript.jsonl", [
                {"step_index": "1", "source": "MODEL", "type": "GENERIC", "created_at": "2025-12-31T23:55:00Z",
                 "content": f"작업 폴더 `{cw}`\n다음 줄"},
                {"step_index": "2", "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2025-12-31T23:59:00Z",
                 "content": ev_body}])
            r_a = check(rep(with_evidence(ev_body, "agy", u39), name=ev_name), "--kind", "review")
            u39b = new_uuid()
            jl(agy_brain / u39b / ".system_generated" / "logs" / "transcript.jsonl", [
                {"step_index": "1", "source": "MODEL", "type": "GENERIC", "created_at": "2025-12-31T23:55:00Z",
                 "content": f"cwd: {cw}\nnext"},
                {"step_index": "2", "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2025-12-31T23:59:00Z",
                 "content": ev_body}])
            r_b = check(rep(with_evidence(ev_body, "agy", u39b), name="REVIEW-WO-H165-impl-r3.md"), "--kind", "review")
            case("E39 agy 기록에 허용 root 자체를 백틱으로 · 뒤에 줄바꿈 → 각 종료 0 (R2-08)",
                 r_a.returncode == 0 and r_b.returncode == 0 and not ev_lines(r_a) and not ev_lines(r_b),
                 show(r_a) + " // " + show(r_b))

            # --- PV1 검토 r3 반영 (E40 ~ E45) ---
            d_sharp, d_ss = base / "u-root-ß", base / "u-root-ss"
            d_sharp.mkdir(exist_ok=True)
            d_ss.mkdir(exist_ok=True)
            p40 = d_sharp / ev_name
            p40.write_text(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=d_ss)), encoding="utf-8")
            r = run([PY, str(CHECK), str(p40), "--kind", "review", *homes], d_sharp)
            case("E40 root 'u-root-ß' · cwd 'u-root-ss'(다른 폴더) → 종료 1, 작업 폴더 (R3-01)",
                 ev_fail(r, "작업 폴더"), show(r))

            u41 = new_uuid()
            jl(agy_brain / u41 / ".system_generated" / "logs" / "transcript.jsonl", [
                {"step_index": "1", "source": "MODEL", "type": "GENERIC", "created_at": "2025-12-31T23:55:00Z",
                 "content": f"read {cw.as_posix()}/seg,suffix/../../foreign/x.md and {cw.as_posix()}/a;b/../../f/y.md"},
                {"step_index": "2", "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2025-12-31T23:59:00Z",
                 "content": ev_body}])
            r = check(rep(with_evidence(ev_body, "agy", u41), name=ev_name), "--kind", "review")
            case("E41 agy 경로 <root>/seg,suffix/../../foreign → 종료 1, 작업 폴더 (R3-02)",
                 ev_fail(r, "작업 폴더"), show(r))

            p43 = rep(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=other)),
                      name="REVIEW-WO-H165-impl-r1.md")
            r = run([PY, str(CHECK), str(p43), "--kind", "review", *homes, "--allow-cwd", other.name], base)
            case("E43 --allow-cwd 를 검사 cwd 기준 상대 경로로 → 종료 0 (R3-04)",
                 r.returncode == 0 and not ev_lines(r), show(r))

            example = ev_body.replace(
                "| ID | 제안 등급 |",
                "````\n```\n| ID | 제안 등급 |\n|:---|:---|\n| EX-01 | 기록 |\n```\n````\n\n| ID | 제안 등급 |", 1)
            r = check(rep_ev(example, name=ev_name), "--kind", "review")
            case("E44 긴 울타리 안의 예제 표(짧은 백틱 줄 포함)는 지적표가 아님 → 종료 0, 형식 · 증거 FAIL 없음 (R3-05)",
                 r.returncode == 0 and "FAIL" not in r.stdout, show(r))

            bad_ts = []
            for val in (float("nan"), float("-inf"), 1767225600.5, -1):
                rr = check(rep(with_evidence(ev_body, "codex", codex_session(ev_body, end=val)), name=ev_name),
                           "--kind", "review")
                bad_ts.append(ev_fail(rr, "시각 역전"))
            case("E45 completed_at NaN · -inf · 소수 · 음수 → 각 종료 1, 시각 역전 (R3-06)", all(bad_ts), str(bad_ts))

            # --- GW2: 같은 저장소에 등록된 worktree · 그 Orca 원본 허용, 다른 저장소 거부, 시각 역전 안내 (E46 ~ E51, WO-H170) ---
            fam = base / "fam-main"
            fam.mkdir()

            def gi(*a: str, where: Path = fam) -> None:
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a], cwd=where,
                               check=True, capture_output=True)

            gi("init", "-q", "-b", "main")
            (fam / "seed.txt").write_text("s\n", encoding="utf-8")
            gi("add", "-A")
            gi("commit", "-qm", "seed")
            lane_wt = base / "fam-main-lane-x"
            gi("worktree", "add", "-q", "-b", "lane-x", str(lane_wt))
            (fam / "dev" / "review").mkdir(parents=True)
            p46 = fam / "dev" / "review" / ev_name
            p46.write_text(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=lane_wt)), encoding="utf-8")
            r = run([PY, str(CHECK), str(p46), "--kind", "review", *homes], fam)
            case("E46 main 루트 검사 · 세션 작업 폴더 = 같은 저장소에 등록된 lane worktree → 종료 0 (GW2)",
                 r.returncode == 0 and "FAIL" not in r.stdout, show(r))
            (lane_wt / "dev" / "review").mkdir(parents=True)
            p49 = lane_wt / "dev" / "review" / ev_name
            p49.write_text(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=fam)), encoding="utf-8")
            r = run([PY, str(CHECK), str(p49), "--kind", "review", *homes], lane_wt)
            case("E49 lane 루트 검사 · 세션 작업 폴더 = 같은 저장소의 main worktree → 종료 0 (GW2)",
                 r.returncode == 0 and "FAIL" not in r.stdout, show(r))
            p49.unlink()
            r = check(rep(with_evidence(ev_body, "codex", codex_session(ev_body, end=4102444800)), name=ev_name),
                      "--kind", "review")
            case("E50 시각 역전 실패 메시지에 '회차마다 새 파일(-rN)' 안내 (GW2)",
                 ev_fail(r, "시각 역전") and "-rN" in r.stdout, show(r))
            p46.write_text(with_evidence(ev_body, "agy", agy_run(ev_body, mention=lane_wt)), encoding="utf-8")
            r = run([PY, str(CHECK), str(p46), "--kind", "review", *homes], fam)
            case("E51 main 루트 검사 · agy 기록 속 경로 = 등록된 lane worktree → 종료 0 (GW2)",
                 r.returncode == 0 and "FAIL" not in r.stdout, show(r))

            # --- GW2 검토 r1 반영 (E52 ~ E56, WO-H170) ---
            # E52 (R1-01): 등록 worktree 를 옮기고 원래 자리에 다른 저장소 → 그 자리 세션 거부
            stale = base / "fam-main-lane-s"
            gi("worktree", "add", "-q", "-b", "lane-s", str(stale))
            shutil.move(str(stale), str(base / "moved-lane-s"))
            stale.mkdir()
            gi("init", "-q", "-b", "main", where=stale)
            res52 = []
            p46.write_text(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=stale)), encoding="utf-8")
            res52.append(ev_fail(run([PY, str(CHECK), str(p46), "--kind", "review", *homes], fam), "작업 폴더"))
            p46.write_text(with_evidence(ev_body, "agy", agy_run(ev_body, mention=stale)), encoding="utf-8")
            res52.append(ev_fail(run([PY, str(CHECK), str(p46), "--kind", "review", *homes], fam), "작업 폴더"))
            case("E52 옮겨 간 등록 worktree 자리에 만든 다른 저장소(codex · agy) → 각 종료 1, 작업 폴더 (R1-01)",
                 all(res52), str(res52))
            # E54 (R1-03): Linux 에서 대소문자만 다른 다른 저장소 (Windows 는 같은 폴더라 만들 수 없다 — 해당 없음)
            if os.name == "nt":
                case("E54 대소문자만 다른 다른 저장소 → 종료 1 (R1-03, Windows: 같은 폴더 — 해당 없음)", True, "skip-nt")
            else:
                upper = base / "FAM-MAIN-LANE-X"
                upper.mkdir()
                gi("init", "-q", "-b", "main", where=upper)
                p46.write_text(with_evidence(ev_body, "codex", codex_session(ev_body, cwd=upper)), encoding="utf-8")
                r = run([PY, str(CHECK), str(p46), "--kind", "review", *homes], fam)
                case("E54 대소문자만 다른 다른 저장소 → 종료 1, 작업 폴더 (R1-03)", ev_fail(r, "작업 폴더"), show(r))
            # E55 (R1-05): claude 세션을 대문자 UUID 로 저장 · 인용 → 기존처럼 통과
            u55 = "abcdef12-3456-4abc-8def-0123456789cd".upper()
            body55 = ev_body.replace("Codex `gpt-6.1-sol`", "Claude `claude-opus-5-5`")
            jl(claude_projects / "C--proj" / f"{u55}.jsonl", [
                {"type": "user", "timestamp": "2025-12-31T23:50:00.000Z", "sessionId": u55, "cwd": str(cw),
                 "message": {"role": "user", "content": "review"}},
                {"type": "assistant", "timestamp": "2025-12-31T23:59:00.000Z", "sessionId": u55, "cwd": str(cw),
                 "message": {"role": "assistant", "model": "claude-opus-5-5",
                             "content": [{"type": "text", "text": body55}]}}])
            r = check(rep(with_evidence(body55, "claude", u55), name=ev_name), "--kind", "review")
            r55b = check(rep(with_evidence(body55, "claude", u55.lower()), name=ev_name), "--kind", "review")
            case("E55 claude 대문자 UUID 저장 · 대문자 인용 → 종료 0, 소문자 인용 → 종료 0 (R1-05)",
                 r.returncode == 0 and r55b.returncode == 0, f"{show(r)} // {show(r55b)}")

            # --- GW2 검토 r2 반영 (E56 ~ E62, WO-H170) ---
            def fam_check(text_maker) -> subprocess.CompletedProcess[str]:
                p46.write_text(text_maker(), encoding="utf-8")
                return run([PY, str(CHECK), str(p46), "--kind", "review", *homes], fam)

            # E58 (R2-03): 등록 lane 안에 만든 다른 저장소
            nested = lane_wt / "nested-foreign"
            nested.mkdir()
            gi("init", "-q", "-b", "main", where=nested)
            r58a = fam_check(lambda: with_evidence(ev_body, "codex", codex_session(ev_body, cwd=nested)))
            r58b = fam_check(lambda: with_evidence(ev_body, "agy", agy_run(ev_body, mention=nested)))
            case("E58 등록 lane 안에 만든 다른 저장소(codex · agy) → 각 종료 1, 작업 폴더 (R2-03)",
                 ev_fail(r58a, "작업 폴더") and ev_fail(r58b, "작업 폴더"), f"{show(r58a)} // {show(r58b)}")
            # E59 (R2-04): agy 기록 속 외부 경로 끝에 등록 lane 절대 경로가 그대로 붙음
            emb = Path(str(other) + "/" + lane_wt.as_posix().lstrip("/"))
            r59 = fam_check(lambda: with_evidence(ev_body, "agy", agy_run(ev_body, mention=emb)))
            case("E59 agy 외부 경로 안에 등록 lane 경로가 포함 → 종료 1, 작업 폴더 (R2-04)", ev_fail(r59, "작업 폴더"), show(r59))
            # E60 (R2-05): 공백 있는 다른 저장소 작업 공간을 file URI 로 → 거부
            sp = base / "foreign3" / "workspaces" / "fam-main-lane-x-dev-origin" / "audit r1"
            sp.mkdir(parents=True)
            gi("init", "-q", "-b", "main", where=sp)
            r60 = fam_check(lambda: with_evidence(ev_body, "agy", agy_run(ev_body, mention=sp)))
            case("E60 공백 있는 다른 저장소 작업 공간(agy file URI) → 종료 1, 작업 폴더 (R2-05)",
                 ev_fail(r60, "작업 폴더"), show(r60))
            # E62 (R2-07): claude UUID 대소문자 섞어 저장 · 소문자 인용 → 통과
            u62 = "AbCdEf12-3456-4aBc-8dEf-0123456789eF"
            jl(claude_projects / "C--proj" / f"{u62}.jsonl", [
                {"type": "user", "timestamp": "2025-12-31T23:50:00.000Z", "sessionId": u62, "cwd": str(cw),
                 "message": {"role": "user", "content": "review"}},
                {"type": "assistant", "timestamp": "2025-12-31T23:59:00.000Z", "sessionId": u62, "cwd": str(cw),
                 "message": {"role": "assistant", "model": "claude-opus-5-5",
                             "content": [{"type": "text", "text": body55}]}}])
            r62 = check(rep(with_evidence(body55, "claude", u62.lower()), name=ev_name), "--kind", "review")
            case("E62 claude UUID 대소문자 섞어 저장 · 소문자 인용 → 종료 0 (R2-07)", r62.returncode == 0, show(r62))

            def agy_raw(text: str) -> str:
                u = new_uuid()
                jl(agy_brain / u / ".system_generated" / "logs" / "transcript.jsonl", [
                    {"step_index": "1", "source": "MODEL", "type": "GENERIC", "created_at": "2025-12-31T23:55:00Z",
                     "content": text},
                    {"step_index": "2", "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2025-12-31T23:59:00Z",
                     "content": ev_body}])
                return u

            from urllib.parse import quote
            # E65 (R3-03): 외부 경로 '<외부>/foreign(/<등록 lane 경로>' 를 %28 · %5B URI 로
            res65 = []
            for br in ("(", "["):
                emb65 = f"{other.as_posix()}/foreign{br}/{lane_wt.as_posix()}/dev/x.md"
                rr = fam_check(lambda: with_evidence(ev_body, "agy", agy_raw(f"read [x.md](file:///{quote(emb65)})")))
                res65.append(ev_fail(rr, "작업 폴더"))
            case("E65 외부 경로 안 괄호 뒤 등록 lane 경로(%28 · %5B URI) → 각 종료 1 (R3-03)", all(res65), str(res65))
            # E48 (GW2, r3 복원): 등록되지 않은 다른 저장소(이름만 lane 형태) → 거부
            unreg = base / "fam-main-lane-y"
            unreg.mkdir(exist_ok=True)
            gi("init", "-q", "-b", "main", where=unreg)
            r48 = fam_check(lambda: with_evidence(ev_body, "codex", codex_session(ev_body, cwd=unreg)))
            case("E48 등록되지 않은 다른 저장소(이름만 lane 형태) → 종료 1, 작업 폴더 (GW2)", ev_fail(r48, "작업 폴더"), show(r48))
            # E64 (R3-02, r3 복원): 공백 든 다른 저장소의 평문 경로 — 공백 앞(등록 lane 루트)만 잘려 인정되면 안 됨
            foreign64 = Path(str(lane_wt) + " foreign")
            (foreign64 / "dev").mkdir(parents=True)
            gi("init", "-q", "-b", "main", where=foreign64)
            r64 = fam_check(lambda: with_evidence(ev_body, "agy", agy_raw(f"read {lane_wt.as_posix()} foreign/dev/x.md")))
            case("E64 공백 든 다른 저장소 평문 경로(agy) → 종료 1, 작업 폴더 — 앞부분 lane 루트만으로 인정 안 함 (R3-02)",
                 ev_fail(r64, "작업 폴더"), show(r64))
    except subprocess.TimeoutExpired as ex:
        case("X99 시간 초과 — 도구가 끝나지 않음", False, str(ex)[:200])
    except Exception as ex:  # 준비 단계 오류도 Red 로 보고한다
        case("X98 사례 실행 중 예외", False, f"{type(ex).__name__}: {ex}")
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
