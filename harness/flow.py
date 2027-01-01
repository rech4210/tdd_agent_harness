"""먼저 만들고 한 번 돌려 보는 흐름 (WO-H327).

  python harness/flow.py start  --slice <ID>                 # 명세가 있으면 바로 시작한다
  python harness/flow.py review --slice <ID> [--agent codex] # 구현을 커밋한 뒤 한 번. 새 세션이 버릴 사본에서 돌려 본다
  python harness/flow.py verify --slice <ID>                 # 고친 뒤 전체 시험을 돌린다
  python harness/flow.py later  add|list|done ...            # 이번에 고치지 않는 문제를 남기고, 꺼내고, 닫는다
  python harness/flow.py close  --slice <ID>                 # 끝났는지 보고 종료 태그를 붙인다

되돌릴 수 없는 것은 코드를 쓰는 일이 아니라 합쳐서 실제로 쓰는 일이다. 그래서 구현 전에는 막지 않고 종료에서 막는다.
구현 전 시험 검토 · 승인 · 잠금 · 변이 검사 · 새 시험 서류 검사는 이 흐름에 없다. 커버리지는 숫자만 보여 준다.
기존 절차로 이미 시험을 잠근 일감은 이 도구가 건드리지 않는다.
config/gates.toml [harness] 의 flow = "build_first" 가 있으면 step.py · resume.py 도 새 일감을 이 흐름으로 안내한다.
종료 코드: 0 됨 · 1 아직 안 됨 · 2 사용법이나 실행 실패 · 10 검토에서 고칠 것이 나왔다.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tomllib
import uuid
from pathlib import Path

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parent
ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
import textio  # noqa: E402
import i18n  # noqa: E402
from adapter_loader import load_adapter  # noqa: E402
from events import log_event, read_events  # noqa: E402

REQUIRED = ("G1", "G2", "G4", "G5", "G7")  # 가져오기 규칙 · 단위 · 화면(인수) · 통합 시험 · 타입과 정적 검사
MANDATORY = frozenset({"G1", "G2", "G7"})  # 기본 필수 검사: when 조건이나 SKIP(None) 으로 건너뛸 수 없다
QUICK = ("G1", "G7")  # 몇 초면 끝나므로 검토를 부르기 전에 먼저 본다
SHOWN = ("G3",)  # 커버리지: 막지 않고 보여 준다
WHEN = {"merge": "합치기 전", "use": "실제로 쓰기 전", "someday": "여유 있을 때"}
WHEN_EN = {"merge": "before merge", "use": "before use", "someday": "someday"}
# 작은 일: 이 안에 들고 아래 말이 바뀐 줄에 없으면 검토 없이 전체 시험만으로 끝낸다.
# 지난 일감 103건에 대 보니 4건이 들었고, 검토 기록이 있는 3건은 모두 지적이 없었다 (WO-H329).
SMALL_FILES, SMALL_LINES = 2, 150
RISKY = re.compile(r"delet|remove|unlink|rmtree|drop |truncate|password|token|secret|auth|permission|payment|https?:|urlopen|requests\.|fetch\("
                   r"|send|upload|migrat|subprocess|replace\(|rename|insert|update|commit\(", re.IGNORECASE)
NOT_PRODUCT = (":(exclude)reports", ":(exclude)docs", ":(exclude)specs", ":(exclude)*.md")


class Stop(Exception):
    """사용자에게 그대로 보여 줄 까닭."""


def git(*args: str, check: bool = True) -> str:
    p = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=ROOT, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        detail = p.stderr.strip()[-200:]
        raise Stop(i18n.t(f"git {args[0]} 실패: {detail}", f"git {args[0]} failed: {detail}"))
    return p.stdout.strip("\n") if p.returncode == 0 else ""  # 앞 빈칸은 status 의 뜻이 있는 글자다


def load_toml(rel: str) -> dict:
    try:
        return tomllib.loads((ROOT / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Stop(i18n.t(f"{rel} 를 읽을 수 없다: {e}", f"Cannot read {rel}: {e}")) from e


def wo_of(slice_id: str) -> str:
    row = load_toml("config/slices.toml").get("slice", {}).get(slice_id)
    if not isinstance(row, dict):
        raise Stop(i18n.t(
            f"config/slices.toml 에 [slice.{slice_id}] 가 없다",
            f"[slice.{slice_id}] is missing in config/slices.toml",
        ))
    return str(row.get("wo") or slice_id)


def tag_name(kind: str, wo: str) -> str:
    pattern = load_toml("config/gates.toml").get("harness", {}).get(f"{kind}_tag") or "{compact}-" + kind
    return pattern.format(compact=wo.lower().replace("-", ""), wo=wo)


def steps(events: list[dict], wo: str) -> dict[str, dict]:
    """이 일감의 단계별 마지막 기록. 시작 기록이 없으면 빈 표."""
    out: dict[str, dict] = {}
    for e in events:
        if e.get("kind") == "flow" and e.get("wo") == wo:
            if e.get("step") == "start":
                out = {}
            out[str(e.get("step"))] = e
    return out if "start" in out else {}


def uses_flow(events: list[dict], wo: str) -> bool:
    return bool(steps(events, wo))


def enabled() -> bool:
    try:
        return load_toml("config/gates.toml").get("harness", {}).get("flow") == "build_first"
    except Stop:
        return False


def gated(events: list[dict], wo: str) -> bool:
    """기존 절차로 시험을 잠근 일감."""
    return any(e.get("wo") == wo and e.get("kind") == "test_lock" for e in events)


def handles(events: list[dict], wo: str) -> bool:
    """step.py 가 이 일감을 새 흐름으로 안내할까. 기존 절차로 잠갔거나 끝난 일감은 그대로 둔다."""
    return uses_flow(events, wo) or (enabled() and not gated(events, wo) and not git("tag", "--list", tag_name("closed", wo)))


# ── 나중에 고칠 것 ───────────────────────────────────────────────

def open_later(events: list[dict]) -> list[dict]:
    items: dict[str, dict] = {}
    for e in events:
        if e.get("kind") == "later":
            items[str(e.get("id"))] = e
        elif e.get("kind") == "later_done":
            items.pop(str(e.get("id")), None)
    order = list(WHEN)
    return sorted(items.values(), key=lambda e: (order.index(e["when"]) if e.get("when") in order else 0, str(e.get("ts"))))


def add_later(wo: str, text: str, when: str, repro: str = "") -> dict:
    # 번호를 차례로 매기면 두 세션이 같은 번호를 쓰고 하나가 사라진다
    return log_event("later", id="L-" + uuid.uuid4().hex[:5], wo=wo, text=text, when=when, repro=repro or None)


def later_line(e: dict) -> str:
    key = e.get("when")
    lbl = i18n.t(WHEN.get(key, "?"), WHEN_EN.get(key, "?"))
    return f"{e['id']} [{lbl}] {e.get('text')} (`{e.get('wo')}`)"


def cmd_later(args: argparse.Namespace) -> int:
    events = read_events()
    if args.what == "list":
        for e in open_later(events):
            print("- " + later_line(e))
            if e.get("repro"):
                print(f"  {i18n.t('재현', 'Repro')}: {e['repro']}")
        return 0
    if args.what == "add":
        if not (args.wo and args.text and args.when):
            raise Stop(i18n.t(
                "later add 에는 --wo · --text · --when 이 필요하다",
                "later add requires --wo, --text, and --when",
            ))
        print(f"{i18n.t('남김', 'Added')}: " + later_line(add_later(args.wo, args.text, args.when, args.repro)))
        return 0
    if args.id not in {e["id"] for e in open_later(events)}:
        raise Stop(i18n.t(f"열려 있는 항목이 아니다: {args.id}", f"Not an open item: {args.id}"))
    if not args.how:
        raise Stop(i18n.t(
            "later done 에는 --how 가 필요하다: 고친 재현 시험 이름, 또는 고치지 않기로 한 까닭",
            "later done requires --how: regression test name or reason not to fix",
        ))
    log_event("later_done", id=args.id, how=args.how)
    print(f"{i18n.t('닫음', 'Closed')}: {args.id}")
    return 0


# ── 단계 ─────────────────────────────────────────────────────────

def dirty() -> list[str]:
    return [ln[3:] for ln in git("status", "--porcelain").splitlines() if not ln[3:].strip('"').startswith("reports/")]


def require_clean() -> None:
    d = dirty()
    if d:
        joined = ", ".join(d[:5])
        raise Stop(i18n.t(f"커밋하지 않은 변경이 있다: {joined}", f"Uncommitted changes found: {joined}"))


def put_tag(tag: str, text: str) -> str:
    """지금 커밋에 태그를 붙인다. 기록하기 전에 끊겨 태그만 남은 경우 같은 커밋이면 이어 간다."""
    head, there = git("rev-parse", "HEAD"), git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}", check=False)
    if there and there != head:
        raise Stop(i18n.t(
            f"태그 {tag} 가 다른 커밋 {there[:9]} 에 이미 있다. 태그는 옮기지 않는다",
            f"Tag {tag} already points to {there[:9]}. Tags are not moved",
        ))
    if not there:
        git("tag", "-a", tag, "-m", text)
    return head


def contains(sha: str, head: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", sha, head], cwd=ROOT, capture_output=True).returncode == 0


def product_changed(a: str, b: str) -> list[str]:
    return git("diff", "--name-only", a, b, "--", ".", *NOT_PRODUCT).splitlines()


def changed_lines(a: str, b: str) -> dict[str, tuple[list[str], list[str]]]:
    """파일 → (지운 줄, 더한 줄). 문서 · 기록은 뺀다."""
    out: dict[str, tuple[list[str], list[str]]] = {}
    old = cur = ""
    for ln in git("diff", "--no-ext-diff", "--no-color", "--no-renames", "-U0", a, b, "--", ".", *NOT_PRODUCT).splitlines():
        if ln.startswith("diff --git "):
            cur = ""
        elif not cur and ln.startswith("--- "):
            old = ln[6:].rstrip("\t")
        elif not cur and ln.startswith("+++ "):
            cur = old if ln.startswith("+++ /dev/null") else ln[6:].rstrip("\t")
            out[cur] = ([], [])
        elif cur and ln[:1] in "-+":
            out[cur][ln[0] == "+"].append(ln[1:])
    return out


def is_test(path: str) -> bool:
    fn = getattr(load_adapter(), "is_test_path", None)
    return bool(fn and fn(path)) or bool(re.search(r"\.(test|spec)\.\w+$", path))


def why_not_small(slice_id: str, a: str, b: str) -> str:
    """검토를 건너뛸 수 없는 까닭. 빈 글이면 작은 일이다. 모르겠으면 검토받는다."""
    if load_toml("config/slices.toml").get("slice", {}).get(slice_id, {}).get("risk") == "high":
        return i18n.t("위험도가 high 다", "risk is high")
    files = product_changed(a, b)
    src = [f for f in files if not is_test(f)]
    if not src:
        return i18n.t("바뀐 제품 코드가 없다", "no product source files changed")
    if len(src) == len(files):
        return i18n.t("시험이 함께 바뀌지 않았다", "no tests changed alongside source")
    if len(src) > SMALL_FILES:
        return i18n.t(f"제품 파일이 {len(src)}개 바뀌었다", f"{len(src)} source files changed")
    lines = changed_lines(a, b)
    if any(f not in lines for f in src):
        return i18n.t("읽을 수 없는 파일이 바뀌었다", "unreadable/binary file changed")
    body = [ln for f in src for side in lines[f] for ln in side]
    if len(body) > SMALL_LINES:
        return i18n.t(f"제품 코드가 {len(body)}줄 바뀌었다", f"{len(body)} source lines changed")
    hit = next((m.group(0) for ln in body if (m := RISKY.search(ln))), "")
    if hit:
        tok = hit.strip()
        return i18n.t(
            f"되돌리기 어려운 일일 수 있다 (바뀐 줄에 {tok})",
            f"potentially irreversible change (matched '{tok}')",
        )
    return i18n.t("시험이 약해졌다", "tests appear weakened") if weakened(a, b) else ""


_GAMING_EN = {
    "테스트 건너뛰기": "test skip/xfail marker",
    "커버리지 제외": "coverage exclusion",
    "돌연변이 제외": "mutation exclusion",
    "타입 검사 무시": "type-ignore comment",
    "린트 무시": "lint-ignore (noqa) comment",
    "테스트 실행 중인지 감지 (테스트 때만 다르게 동작)": "test-environment detection",
    "테스트 실행 중인지 감지": "test-environment detection",
    "변이 실행 중인지 감지 (변이 때만 다르게 동작)": "mutation-environment detection",
    "예외 삼키기": "swallowed exception",
    "성질 테스트 예시 수를 한 자리로 축소": "single-digit property-test examples",
}


def weakened(a: str, b: str) -> list[str]:
    """시험이 사라지거나 느슨해진 자리. 막지 않고 알린다: 까닭이 있는 변경인지는 사용자가 정한다."""
    ad = load_adapter()
    name = re.compile(getattr(ad, "TEST_NAME_PATTERN", None) or r"(?!)")
    claim = re.compile(getattr(ad, "ASSERT_PATTERN", None) or r"(?!)")
    lines, out = changed_lines(a, b), []

    def names(side: int, only: str = "") -> set[str]:
        return {next(g for g in m.groups() if g) for f, v in lines.items() if is_test(f) and only in ("", f) for ln in v[side] if (m := name.search(ln))}

    kept = names(1)
    for f, (minus, plus) in lines.items():
        if is_test(f):
            gone = sorted(names(0, f) - kept)
            if gone:
                more_ko = " 등" if len(gone) > 4 else ""
                more_en = " etc." if len(gone) > 4 else ""
                joined = ", ".join(gone[:4])
                out.append(i18n.t(
                    f"`{f}` 에서 시험 {len(gone)}개가 사라졌다: {joined}{more_ko}",
                    f"`{f}` removed {len(gone)} test(s): {joined}{more_en}",
                ))
            less = sum(bool(claim.search(ln)) for ln in minus) - sum(bool(claim.search(ln)) for ln in plus)
            if less > 0 and not gone:
                out.append(i18n.t(
                    f"`{f}` 에서 확인하는 줄이 {less}개 줄었다",
                    f"`{f}` has {less} fewer assertion line(s)",
                ))
        for pat, why, *scope in getattr(ad, "GAMING_PATTERNS", ()):
            if is_test(f) and (scope[:1] == ["non_test"] or why in getattr(ad, "QUIET_IN_TESTS", ())):
                continue
            n = sum(bool(re.search(pat, ln)) for ln in plus) - sum(bool(re.search(pat, ln)) for ln in minus)
            if n > 0:
                why_en = _GAMING_EN.get(why, why)
                out.append(i18n.t(
                    f"`{f}` 에 {why} {n}곳이 늘었다",
                    f"`{f}` added {n} instance(s) of {why_en}",
                ))
    return out


def show_weakened(a: str, b: str) -> list[str]:
    found = weakened(a, b)
    if found:
        head = i18n.t(
            "시험이나 검사가 약해진 자리다. 까닭과 함께 사용자에게 그대로 알린다:",
            "Tests or checks appear weakened. Report these with reasons to the user:",
        )
        print(head + "\n" + "\n".join("- " + w for w in found))
    return found


def started(args: argparse.Namespace) -> tuple[str, dict[str, dict]]:
    wo = wo_of(args.slice)
    st = steps(read_events(), wo)
    if not st:
        raise Stop(i18n.t(
            f"시작하지 않은 일감이다: python harness/flow.py start --slice {args.slice}",
            f"Slice has not started yet: python harness/flow.py start --slice {args.slice}",
        ))
    return wo, st


def cmd_start(args: argparse.Namespace) -> int:
    wo = wo_of(args.slice)
    events = read_events()
    if uses_flow(events, wo):
        raise Stop(i18n.t(f"{wo} 는 이미 시작했다", f"{wo} has already started"))
    if gated(events, wo):
        raise Stop(i18n.t(
            f"{wo} 는 옛 절차로 시험을 잠근 일감이라 새 흐름으로 시작할 수 없다",
            f"{wo} has locked tests from the legacy flow and cannot start in build_first",
        ))
    require_clean()
    tag = tag_name("base", wo)
    sha = put_tag(tag, f"{wo} 시작")
    log_event("base_tag", wo=wo, tag=tag, sha=sha)
    log_event("flow", step="start", wo=wo, slice=args.slice, sha=sha)
    print(i18n.t(
        f"시작: {wo} ({sha[:9]})\n명세대로 바로 구현하고 핵심 동작과 가장 위험한 실패 경로를 시험으로 쓴다. 커밋한 뒤 다음 할 일: python harness/step.py --slice {args.slice}",
        f"Started: {wo} ({sha[:9]})\nImplement per spec with tests for core behavior and key failure paths. After committing, run: python harness/step.py --slice {args.slice}",
    ))
    left = [e for e in open_later(events) if e.get("when") != "someday"]
    if left:
        print(i18n.t("먼저 볼 만한 남은 문제:", "Open items worth checking first:") + "\n" + "\n".join("- " + later_line(e) for e in left[:5]))
    return 0


def findings(text: str) -> list[tuple[str, str]]:
    """지적 표의 차단 · 수정 · 확인 필요 줄 → (언제까지, 내용). 기한이 없거나 못 읽으면 차단은 합치기 전, 나머지는 쓰기 전.

    기록은 막지 않지만, 검토자가 쓰기 전에 고치라고 한 것은 함께 올린다(전부터 있던 데이터 손실 같은 것).
    """
    out = []
    for ln in text.splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")] if ln.lstrip().startswith("|") else []
        grade = next((i for i, c in enumerate(cells) if re.fullmatch(r"차단|수정|확인 필요|기록", c.strip("*` "))), None)
        if grade is None:
            continue
        when = next((k for k, v in WHEN.items() if v in cells[-1]), None)
        if "기록" in cells[grade]:
            if when not in ("merge", "use"):
                continue
            when = "use"
        body = " · ".join(c for c in (cells[grade + 1:-1] if when else cells[grade + 1:]) if c)
        out.append((when or ("merge" if "차단" in cells[grade] else "use"), re.sub(r"\s+", " ", body)[:400] or "검토 보고서를 본다"))
    return out


def cmd_review(args: argparse.Namespace) -> int:
    wo, st = started(args)
    require_clean()
    if "review" in st and not args.again:
        raise Stop(i18n.t(
            "검토는 일감마다 한 번이다. 고친 것은 재현 시험으로 확인하고, 남은 것은 flow.py later 로 남긴다. "
            "사용자가 한 번 더 보자고 했을 때만 --again \"<까닭>\"",
            "Review runs once per slice. Verify fixes with regression tests and track remaining issues with flow.py later. "
            "Use --again \"<reason>\" only when the user asks for another review.",
        ))
    base, head = st["start"]["sha"], git("rev-parse", "HEAD")
    files = product_changed(base, head)
    if not files:
        raise Stop(i18n.t("시작한 뒤 바뀐 제품 코드나 시험이 없다", "No source or test files changed since start"))
    quick_results = run_checks(wo, st, QUICK, args.slice)
    quick = [g for g, ok in quick_results.items() if ok is not True]
    if quick:
        qlist = ", ".join(quick)
        raise Stop(i18n.t(
            f"빠른 검사 {qlist} 를 먼저 고친다 (위 출력과 reports/gate_report.json)",
            f"Fix quick gate(s) first: {qlist} (see output above and reports/gate_report.json)",
        ))
    n = 1 + sum(1 for e in read_events() if e.get("kind") == "review_run" and e.get("wo") == wo and e.get("scope") == "impl")
    work = Path.home() / ".agent-harness" / "review" / ROOT.name
    work.mkdir(parents=True, exist_ok=True)
    out = work / f"{wo}-{uuid.uuid4().hex[:6]}-impl-r{n}.md"  # 실패해 다시 부르거나 두 세션이 함께 불러도 섞이지 않게
    spec = load_toml("config/slices.toml")["slice"][args.slice].get("spec")
    ask = work / f"{out.stem}.ask.md"
    ask.write_text((ROOT / "templates/run-review.md").read_text(encoding="utf-8").format(
        wo=wo, spec=f"`{spec}`" if spec else "`specs/` 에서 이 일감의 명세", base=base[:9], head=head[:9],
        files="\n".join(f"- `{f}`" for f in files),
        extra="\n- ".join([args.note or "없음", *(w + " — 까닭이 맞는지 본다" for w in weakened(base, head))])), encoding="utf-8", newline="\n")
    cmd = [sys.executable, "-B", "adapters/tools/review_run.py", "--agent", args.agent, "--scope", "impl", "--prompt-file", str(ask),
           "--out", str(out), "--cwd", str(ROOT), "--cap-seconds", str(args.cap_seconds)]
    if args.model:
        cmd += ["--model", args.model]
    cmd.append("--probe")
    rc = subprocess.run(cmd, cwd=ROOT, stdin=subprocess.DEVNULL).returncode
    status_file = Path(str(out) + ".status.json")
    if rc != 0 or not status_file.is_file():
        raise Stop(i18n.t(
            f"검토를 끝내지 못했다 (종료 {rc}). 횟수에 세지 않는다. 결과: {out}",
            f"Review did not complete (exit {rc}). Not counted. Output: {out}",
        ))
    status, text = json.loads(status_file.read_text(encoding="utf-8")), out.read_text(encoding="utf-8")
    kept = ROOT / "reports" / "review" / f"{wo}-impl-r{n}.md"
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(out, kept)
    todo = [] if status["verdict"] == "PASS" else findings(text) or [("merge", "검토가 반려했지만 지적 표를 읽지 못했다. 보고서를 본다")]
    found = len(todo)
    log_event("review_run", wo=wo, reviewer=args.agent, reviewer_role="adversary", scope="impl", round=n, contract_defects=found,
              new_defects=found, reviewer_session=status.get("session_id"), review_seconds=status.get("seconds"),
              review_finished_at=status.get("finished_at"), head=head, tests_run="yes")
    log_event("flow", step="review", wo=wo, sha=head, verdict=status["verdict"], findings=found, agent=args.agent, again=args.again or None)
    rel_kept = kept.relative_to(ROOT).as_posix()
    print(i18n.t(
        f"검토 {status['verdict']} · 지적 {found}건 · {rel_kept}",
        f"Review {status['verdict']} · {found} finding(s) · {rel_kept}",
    ))
    if found:
        for when, body in todo:  # 지적마다 목록에 올려 하나도 조용히 사라지지 않게 한다
            print("- " + later_line(add_later(wo, body, when, f"reports/review/{kept.name}")))
        print(i18n.t(
            "지적마다 재현해 보고, 맞으면 고치며 재현 시험을 더한다. 고쳤거나 틀린 지적이면 닫는다: "
            "python harness/flow.py later done <번호> --how \"<재현 시험 이름이나 틀린 까닭>\"\n"
            f"닫지 않은 것은 남은 문제로 이어진다. 그다음: python harness/flow.py verify --slice {args.slice}",
            "Reproduce each finding, fix valid ones with a regression test, and close fixed or invalid items with: "
            "python harness/flow.py later done <ID> --how \"<test name or reason>\"\n"
            f"Unclosed items remain tracked. Next: python harness/flow.py verify --slice {args.slice}",
        ))
        return 10
    print(f"{i18n.t('다음', 'Next')}: python harness/flow.py verify --slice {args.slice}")
    return 0


def run_checks(wo: str, st: dict[str, dict], wanted: tuple[str, ...], slice_id: str | None = None) -> dict[str, object]:
    """프로젝트에 있는 검사만 골라 지금 커밋에서 돌리고 결과를 돌려준다."""
    ids = {str(g.get("id")) for g in load_toml("config/gates.toml").get("gate", [])}
    chosen = [g for g in wanted if g in ids]
    if not chosen:
        return {}
    head = git("rev-parse", "HEAD")
    before = len(read_events())
    cmd = [sys.executable, "-B", "harness/run_gates.py", "--role", "implementer", "--base", st["start"]["sha"], "--wo", wo,
           "--only", ",".join(chosen), "--keep-going"]
    if slice_id:
        cmd += ["--slice", slice_id]
    rc = subprocess.run(cmd, cwd=ROOT, stdin=subprocess.DEVNULL).returncode
    runs = [e for e in read_events()[before:] if e.get("kind") == "gate_run" and e.get("wo") == wo and head.startswith(str(e.get("head") or "?"))]
    if rc not in (0, 1) or not runs:
        raise Stop(i18n.t(f"검사를 끝내지 못했다 (종료 {rc})", f"Gate checks did not finish (exit {rc})"))
    return runs[-1].get("gates") or {}


def untouched(st: dict[str, dict], gate_ids: list[str], head: str) -> list[str]:
    """이번 변경과 상관없어 돌리지 않을 검사. gates.toml 의 그 검사에 when = [경로 glob] 이 있을 때만 고른다."""
    rows = {str(g.get("id")): g.get("when") for g in load_toml("config/gates.toml").get("gate", [])}
    out = []
    for gid in gate_ids:
        when = rows.get(gid)
        if isinstance(when, list) and when and not git("diff", "--name-only", st["start"]["sha"], head, "--", *(f":(glob){w}" for w in when)):
            out.append(gid)
    return out


def cmd_verify(args: argparse.Namespace) -> int:
    wo, st = started(args)
    require_clean()
    ids = {str(g.get("id")) for g in load_toml("config/gates.toml").get("gate", [])}
    need, show = [g for g in REQUIRED if g in ids], [g for g in SHOWN if g in ids]
    if "G2" not in need:
        raise Stop(i18n.t("config/gates.toml 에 단위 시험(G2)이 없다", "Unit test gate (G2) is missing in config/gates.toml"))
    head = git("rev-parse", "HEAD")
    old = st.get("verify") or {}
    if old.get("passed") is True and contains(old["sha"], head) and not product_changed(old["sha"], head):
        print(i18n.t(
            f"{old['sha'][:9]} 에서 이미 통과했고 그 뒤 코드와 시험이 그대로다. 다시 돌리지 않는다. 다음: python harness/flow.py close --slice {args.slice}",
            f"Already passed at {old['sha'][:9]} with unchanged code/tests; skipping re-run. Next: python harness/flow.py close --slice {args.slice}",
        ))
        return 0
    skip = untouched(st, [g for g in need if g not in MANDATORY], head)
    if skip:
        slist = ", ".join(skip)
        print(i18n.t(
            f"이번 변경과 상관없어 돌리지 않는다: {slist} (config/gates.toml 의 when)",
            f"Skipping unrelated gate(s): {slist} (per when in config/gates.toml)",
        ))
        need = [g for g in need if g not in skip]
    gates = run_checks(wo, st, (*need, *show), args.slice)
    bad = [
        g for g in need
        if (gates.get(g) is not True if g in MANDATORY else not (g in gates and (gates.get(g) is True or gates.get(g) is None)))
    ]
    skipped_need = [g for g in need if g not in MANDATORY and g in gates and gates.get(g) is None]
    log_event("flow", step="verify", wo=wo, sha=head, passed=not bad, gates=gates, skipped=sorted({*skip, *skipped_need}) or None)
    if skipped_need:
        slist = ", ".join(skipped_need)
        print(i18n.t(
            f"건너뛴 검사(조건 미충족 등): {slist}",
            f"Skipped gate(s) (condition unmet / optional): {slist}",
        ))
    for g in show:
        if g in gates and gates.get(g) is not True and gates.get(g) is not None:
            print(i18n.t(
                f"참고: {g}(커버리지)가 기준에 못 미친다. 막지 않는다",
                f"Advisory: {g} (coverage) is below target; not blocking",
            ))
    soft = show_weakened(st["start"]["sha"], head)
    if soft:
        log_event("weakened", wo=wo, sha=head, items=soft)
    if bad:
        blist = ", ".join(bad)
        print(i18n.t(f"아직: {blist} 가 통과하지 못했다", f"Not yet: {blist} did not pass"))
        return 1
    print(i18n.t(
        f"통과. 다음: python harness/flow.py close --slice {args.slice}",
        f"Passed. Next: python harness/flow.py close --slice {args.slice}",
    ))
    return 0


def blockers(wo: str, st: dict[str, dict], events: list[dict], slice_id: str) -> list[str]:
    out = []
    head = git("rev-parse", "HEAD")
    if dirty():
        out.append(i18n.t("커밋하지 않은 변경이 있다", "Uncommitted changes exist"))
    review, verify = st.get("review"), st.get("verify")
    if review is None:
        big = why_not_small(slice_id, st["start"]["sha"], head)
        if big:
            out.append(i18n.t(
                f"돌려 보는 검토를 아직 받지 않았다 (작은 일로 건너뛸 수 없다: {big})",
                f"Isolated review has not been run yet (cannot skip as small: {big})",
            ))
    elif not contains(review["sha"], head):
        out.append(i18n.t(
            f"검토받은 커밋 {review['sha'][:9]} 이 지금 가지에 없다. 작업 폴더를 확인한다",
            f"Reviewed commit {review['sha'][:9]} is not in the current branch. Check your workspace",
        ))
    if verify is None or verify.get("passed") is not True:
        out.append(i18n.t("전체 시험을 아직 통과하지 않았다", "Full verify has not passed yet"))
    elif not contains(verify["sha"], head):
        out.append(i18n.t(
            f"전체 시험을 통과한 커밋 {verify['sha'][:9]} 이 지금 가지에 없다",
            f"Verified commit {verify['sha'][:9]} is not in the current branch",
        ))
    elif product_changed(verify["sha"], head):
        out.append(i18n.t("전체 시험을 통과한 뒤 코드나 시험이 바뀌었다", "Code or tests changed after full verify passed"))
    out += [
        i18n.t(
            f"합치기 전에 고칠 문제가 남았다: {later_line(e)}",
            f"Open item must be resolved before merge: {later_line(e)}",
        )
        for e in open_later(events) if e.get("wo") == wo and e.get("when") == "merge"
    ]
    return out


def stage(slice_id: str, wo: str, st: dict[str, dict], events: list[dict]) -> tuple[str, str, list[str], list[str]]:
    """(단계, 다음 할 일, 명령, 막는 것)."""
    run = "python harness/flow.py {} --slice " + slice_id
    if not st:
        return "new", i18n.t("명세와 일감 등록을 커밋하고 바로 시작한다", "Commit spec and slice registration, then start"), [run.format("start")], []
    if "close" in st:
        return "closed", i18n.t("끝났다", "Closed"), [], []
    if "review" not in st and why_not_small(slice_id, st["start"]["sha"], git("rev-parse", "HEAD")):
        return "build", i18n.t("구현과 핵심 시험을 커밋하고 검토를 한 번 받는다", "Commit implementation and key tests, then run review once"), [run.format("review")], []
    why = blockers(wo, st, events, slice_id)
    if why:
        msg = (
            i18n.t("검토가 짚은 것을 고치거나 남기고 전체 시험을 돌린다", "Address or track review findings, then run full verify")
            if "review" in st
            else i18n.t("작은 일이라 검토 없이 전체 시험만 돌린다", "Small change: run full verify without review")
        )
        return "fix", msg, [run.format("verify")], why
    return "ready", i18n.t("종료한다", "Ready to close"), [run.format("close")], []


def cmd_close(args: argparse.Namespace) -> int:
    wo, st = started(args)
    if "close" in st:
        raise Stop(i18n.t(f"{wo} 는 이미 끝났다", f"{wo} is already closed"))
    events = read_events()
    why = blockers(wo, st, events, args.slice)
    if why:
        print(i18n.t("아직 끝낼 수 없다:", "Cannot close yet:") + "\n" + "\n".join("- " + w for w in why))
        return 1
    tag = tag_name("closed", wo)
    head = put_tag(tag, f"{wo} 종료")
    log_event("flow", step="close", wo=wo, sha=head, tag=tag, small="review" not in st or None)
    show_weakened(st["start"]["sha"], head)
    print(i18n.t(
        f"종료: {tag} ({head[:9]}). 합치기는 프로젝트의 승인 규칙대로 한다",
        f"Closed: {tag} ({head[:9]}). Merge according to your project approval rules",
    ))
    left = [e for e in open_later(events) if e.get("wo") == wo]
    if left:
        print(i18n.t("남긴 문제:", "Remaining open items:") + "\n" + "\n".join("- " + later_line(e) for e in left))
    return 0


def step_view(slice_id: str, wo: str, events: list[dict], as_json: bool, check: str | None) -> int:
    """step.py 가 이 흐름의 일감을 넘겨주는 자리. /handoff · 현황판이 읽는 모양을 지킨다."""
    st = steps(events, wo)
    name, nxt, cmds, why = stage(slice_id, wo, st, events)
    if as_json:
        print(json.dumps({"slice": slice_id, "stage": name, "next": nxt, "commands": cmds, "stage_tools": [], "blockers": why,
                          "evidence": {"wo": wo, "flow": True, "base_tag": tag_name("base", wo), "closed_tag": tag_name("closed", wo)}},
                         ensure_ascii=False, indent=2))
    else:
        print(f"{i18n.t('단계', 'Stage')}: {name}\n{i18n.t('다음', 'Next')}: {nxt}" + "".join(f"\n  $ {c}" for c in cmds) + "".join(f"\n- {w}" for w in why))
    return 1 if check == "close" and name not in ("ready", "closed") else 0


def main(argv: list[str] | None = None) -> int:
    textio.configure_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    i18n.set_lang(i18n.parse_lang_early(raw_argv))
    ap = argparse.ArgumentParser(description=i18n.t("먼저 만들고 한 번 돌려 보는 흐름", "Build-first workflow"))
    i18n.add_lang_arg(ap)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn, text in (
        ("start", cmd_start, i18n.t("바로 시작한다", "Start a slice")),
        ("review", cmd_review, i18n.t("돌려 보는 검토 1회", "Run an isolated review")),
        ("verify", cmd_verify, i18n.t("전체 시험", "Run full verification")),
        ("close", cmd_close, i18n.t("종료", "Close a slice")),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("--slice", required=True)
        p.add_argument("--lang", choices=["ko", "en"], default=argparse.SUPPRESS, help=i18n.t("출력 언어 (ko|en)", "Output language (ko|en)"))
        p.set_defaults(fn=fn)
        if name == "review":
            p.add_argument("--agent", default="codex", choices=["codex", "claude", "agy"])
            p.add_argument("--model", default="")
            p.add_argument("--note", default="", help=i18n.t("검토자가 알아야 할 것 한두 줄 (시험 실행 파일 경로 등)", "1-2 lines of reviewer context (e.g. test file path)"))
            p.add_argument("--again", default="", help=i18n.t("사용자가 한 번 더 보자고 한 까닭", "Reason for requesting another review round"))
            p.add_argument("--cap-seconds", type=int, default=1200)
    p = sub.add_parser("later", help=i18n.t("나중에 고칠 것", "Track deferred issues"))
    p.add_argument("what", choices=["add", "list", "done"])
    p.add_argument("id", nargs="?", default="")
    p.add_argument("--wo", default="")
    p.add_argument("--text", default="", help=i18n.t("사용자에게 어떤 일이 생기는지 한 문장", "One-sentence user-facing impact"))
    p.add_argument("--repro", default="", help=i18n.t("재현 순서", "Reproduction steps"))
    p.add_argument("--when", choices=list(WHEN), default=None, help=i18n.t("merge 합치기 전 · use 실제로 쓰기 전 · someday 여유 있을 때", "merge: before merge · use: before real use · someday: later"))
    p.add_argument("--how", default="", help=i18n.t("닫는 근거", "Evidence/reason for closing"))
    p.add_argument("--lang", choices=["ko", "en"], default=argparse.SUPPRESS, help=i18n.t("출력 언어 (ko|en)", "Output language (ko|en)"))
    p.set_defaults(fn=cmd_later)
    args = ap.parse_args(raw_argv)
    i18n.set_lang(getattr(args, "lang", None))
    try:
        return args.fn(args)
    except Stop as e:
        print(f"{i18n.t('멈춤', 'Stopped')}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
