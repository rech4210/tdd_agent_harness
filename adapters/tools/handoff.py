"""세션 · 모델을 바꿀 때 쓰는 인계 도구 (WO-H325).

사실은 저장소에서, 사용자의 말은 대화 기록에서 모은다. 앞 리드는 스크립트가 알 수 없는 네 칸만 채운다.

  python adapters/tools/handoff.py make [--session <ID>] [--words 12]   # 넘길 때: 인계 글과 붙여 넣을 말을 만든다
  python adapters/tools/handoff.py check [인계 글]                       # 받을 때: 그 뒤 바뀐 것과 인계 글을 보여 준다(생략하면 최근 것)

결과는 저장소 밖 `~/.agent-harness/handoff/<저장소>/` 에 둔다. 사용자의 말이 원문 그대로 들어가 GitHub 에 올라가면 안 되고,
저장소 안에 쓰면 돌고 있는 검토가 작업 폴더가 바뀌었다고 보고 판정을 버리기 때문이다.
샌드박스가 저장소 밖 쓰기를 막으면 Git 에서 뺀 `reports/handoff/` 에 쓰고 알린다.
읽기만 한다: 원장 · 설정 · 다른 작업 폴더 · 대화 기록을 고치지 않고 게이트도 돌리지 않는다.
앞 세션이 한도로 멈췄어도 터미널에서 make 를 돌리면 빈 네 칸을 뺀 나머지를 얻는다.
종료 코드: 0 만들었음 · 바뀐 것 없음 · 10 바뀐 것 있음(check) · 2 사용법 · 읽기 실패.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

sys.dont_write_bytecode = True  # 불러오며 생기는 캐시도 돌고 있는 검토에는 작업 폴더 변경이다
# Codex 샌드박스는 다른 Windows 사용자로 돌아 git 이 소유자가 다르다며 거부한다. 이 과정과 여기서 부르는 git 에만 적용된다
_n = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
os.environ.update({"GIT_CONFIG_COUNT": str(_n + 1), f"GIT_CONFIG_KEY_{_n}": "safe.directory", f"GIT_CONFIG_VALUE_{_n}": "*"})
os.environ["GIT_OPTIONAL_LOCKS"] = "0"  # git status 가 색인을 고쳐 쓰지 않게 (step.py 가 부르는 git 에도 이어진다)
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "harness"))
import flow  # noqa: E402
import i18n  # noqa: E402
import live_runs  # noqa: E402
import resume  # noqa: E402
from events import ledger_root, read_events_at  # noqa: E402

RECENT = timedelta(days=3)
PAUSED = timedelta(days=2)  # 이만큼 기록이 없으면 진행 중이 아니라 멈춘 일감으로 본다
MAX_TREES = 10
WORD_CHARS = 500
BLANKS = (
    ("왜 이렇게 하고 있나", "지금 방향의 까닭과, 다른 방법을 버린 까닭"),
    ("해 봤지만 안 된 것", "다시 시도하지 않게. 없으면 '없음'"),
    ("쓰면 안 되는 것", "완성돼 보이지만 뒤집힌 결과물 · 가지 · 문서. 없으면 '없음'"),
    ("바로 다음 한 걸음", "파일이나 명령까지. 사용자 답이 필요하면 그 질문"),
)
BLANK = "<앞 리드가 채운다: "
SECRET = re.compile(
    r"(?i)\b(?:sk-|ghp_|gho_|github_pat_|xox[abprs]-|AKIA|AIza)[A-Za-z0-9_-]{8,}"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]+"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|(?P<name>(?:password|passwd|secret|token|api[_-]?key|비밀번호|암호)\s*(?:[:=]|은|는)\s*)\S+", re.S)
NOISE = re.compile(r"<(system-reminder|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|environment_context)>.*?</\1>", re.S)
PASTED = re.compile(r"(<pasted_content[^>]*>)(.*?)(</pasted_content[^>]*>)", re.S)
NOT_USER = ("<", "# AGENTS.md", "This session is being continued", "[SYSTEM NOTIFICATION", "[고정 조건")


def git(cwd: Path, *args: str) -> str | None:
    p = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=cwd, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.stdout.rstrip("\n") if p.returncode == 0 else None


class NoRepo(Exception):
    pass


def require_repo(root: Path) -> None:
    """git 이 안 되면 멈춘다. 그냥 두면 거의 빈 인계 글이 멀쩡한 것처럼 만들어진다."""
    p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise NoRepo((p.stderr.strip().splitlines() or ["알 수 없는 오류"])[0])


def same_or_under(child: str, parents: list[Path]) -> bool:
    if not os.path.isabs(child):
        return False
    c = os.path.normcase(os.path.abspath(child))
    return any(c == p or c.startswith(p + os.sep) for p in (os.path.normcase(str(x)) for x in parents))


# ── 저장소의 사실 ────────────────────────────────────────────────

def list_trees(root: Path) -> list[dict]:
    trees: list[dict] = []
    for block in (git(root, "worktree", "list", "--porcelain") or "").split("\n\n"):
        kv = dict(ln.partition(" ")[::2] for ln in block.splitlines())
        if kv.get("worktree") and Path(kv["worktree"]).is_dir():
            trees.append({"path": str(Path(kv["worktree"]).resolve()),
                          "branch": kv.get("branch", "").removeprefix("refs/heads/") or "(가지 없음)"})
    return trees


def fill_tree(tree: dict, main_sha: str) -> dict:
    p = Path(tree["path"])
    head, when, subject = ((git(p, "log", "-1", "--format=%H%x1f%cI%x1f%s") or "\x1f\x1f").split("\x1f") + ["", ""])[:3]
    dirty = (git(p, "status", "--porcelain") or "").splitlines()
    ahead = git(p, "rev-list", "--count", f"{main_sha}..HEAD")
    up = git(p, "rev-list", "--count", "@{upstream}..HEAD")
    return {**tree, "head": head[:9], "when": when, "subject": subject, "dirty": sorted(d[3:].strip('"') for d in dirty),
            "ahead": int(ahead or 0), "unpushed": int(up) if up is not None else None}


def stage_of(tree: dict, wo: str) -> dict | None:
    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        env = dict(os.environ)
        env.pop("HARNESS_LANG", None)
        p = subprocess.run([sys.executable, "-B", "harness/step.py", "--slice", wo, "--json", "--lang", "ko"], cwd=tree["path"],
                           env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=30)
        d = json.loads(p.stdout)
        if d.get("stage") != "closed":
            return {"wo": (d.get("evidence") or {}).get("wo") or wo, "slice": wo, "stage": d.get("stage"), "next": d.get("next"), "blockers": d.get("blockers") or [],
                    "commands": d.get("commands") or [], "roles": (d.get("evidence") or {}).get("assigned") or {}, "path": tree["path"]}
    return None


def own_branch(branch: str, wo: str) -> bool:
    """그 일감 전용 가지인가: slice/WO-07 · slice/wo07-cover · scratch/WO-07_2."""
    key = r"-?".join(re.escape(x) for x in wo.lower().split("-"))
    return re.search(rf"(?:^|/){key}(?:$|[-_/])", branch.lower()) is not None


def _compact_wo(wo: str) -> str:
    return wo.lower().replace("-", "")


def assigned_slices(tree: Path, closed_tags: set[str] | None = None, closed_events: set[str] | None = None) -> tuple[dict[str, str], set[str]]:
    """(닫히지 않은 일감 → 제목, 닫힌 일감). slices.toml 과 assignments.toml 을 함께 읽는다(WO-H329 build_first 호환)."""
    import tomllib
    out: dict[str, str] = {}
    closed: set[str] = set()
    tags_lc = closed_tags or set()
    events_lc = {x.lower() for x in (closed_events or set())}
    slices: dict = {}
    with contextlib.suppress(OSError, ValueError):
        data = tomllib.loads((tree / "config/slices.toml").read_text(encoding="utf-8")).get("slice", {})
        if isinstance(data, dict):
            slices = data
    assignments: dict = {}
    with contextlib.suppress(OSError, ValueError):
        data = tomllib.loads((tree / "config/assignments.toml").read_text(encoding="utf-8")).get("slice", {})
        if isinstance(data, dict):
            assignments = data
    for wo, row in assignments.items():
        if isinstance(row, dict) and row.get("status") == "closed":
            closed.add(wo)
        elif isinstance(row, dict):
            out[wo] = str((slices.get(wo) or {}).get("title") or "")
    for wo, row in slices.items():
        if not isinstance(row, dict):
            continue
        is_closed = (
            wo in closed
            or row.get("status") == "closed"
            or f"{_compact_wo(wo)}-closed" in tags_lc
            or wo.lower() in events_lc
        )
        if is_closed:
            closed.add(wo)
            out.pop(wo, None)
        elif wo not in out:
            out[wo] = str(row.get("title") or "")
    return out, closed


def worked(tree: dict, wo: str) -> str:
    """그 일감 전용 작업 폴더에서 마지막으로 일한 때(UTC). 저장 안 된 변경이 있으면 지금. 함께 쓰는 가지면 빈 값."""
    if not own_branch(tree["branch"], wo):
        return ""
    if tree["dirty"]:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if tree["ahead"]:
        with contextlib.suppress(ValueError):
            return datetime.fromisoformat(tree["when"]).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return ""


def running(root: Path) -> list[str]:
    runs: dict[str, dict] = {}
    with contextlib.suppress(OSError):
        for line in live_runs.live_runs_path(root).read_text(encoding="utf-8", errors="replace").splitlines():
            with contextlib.suppress(ValueError, AttributeError):
                r = json.loads(line)
                if r.get("ev") == "start":
                    runs[r["run"]] = r
                elif r.get("ev") == "end":
                    runs.pop(r.get("run"), None)
    out = []
    for r in runs.values():
        started = r.get("pid_started")
        if started and live_runs.process_started(int(r.get("pid") or 0)) == started:
            out.append(" · ".join(str(x) for x in (r.get("wo"), r.get("task") or r.get("tool"), r.get("agent"), r.get("model")) if x))
    return sorted(out)


def main_branch(root: Path) -> str:
    ref = git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    for name in ((ref or "").removeprefix("origin/"), "main", "master"):
        if name and git(root, "rev-parse", "--verify", "--quiet", name + "^{commit}"):
            return name
    return "HEAD"


def collect(root: Path) -> dict:
    require_repo(root)
    i18n.set_lang("ko")  # handoff 문서는 한국어 서식을 유지한다 (HARNESS_LANG=en 혼용 방지)
    root = ledger_root(root.resolve())
    main = main_branch(root)
    main_sha = git(root, "rev-parse", main) or "HEAD"
    tags = set((git(root, "tag", "--list") or "").lower().split())
    events, note = [], None
    try:
        events = read_events_at(root, skip_corrupt=True)
    except Exception as e:  # 원장이 없거나 깨져도 나머지는 넘긴다
        note = f"원장을 읽지 못했다: {type(e).__name__}"
    closed_events: set[str] = set()
    for e in events:
        if e.get("kind") == "flow" and e.get("wo"):
            wo = str(e["wo"])
            if e.get("step") == "close":
                closed_events.add(wo)
            elif e.get("step") == "start":
                closed_events.discard(wo)
    with ThreadPoolExecutor(8) as ex:
        trees = list(ex.map(lambda t: fill_tree(t, main_sha), list_trees(root)))
        jobs: dict[str, dict] = {}
        titles: dict[str, str] = {}
        closed: set[str] = set()
        for t in trees:
            opened, done = assigned_slices(Path(t["path"]), closed_tags=tags, closed_events=closed_events)
            closed |= done
            for wo, title in opened.items():
                titles.setdefault(wo, title)
                # 전용 가지의 작업 폴더가 그 일감의 자리다(여럿이면 최근 것). 없으면 먼저 나온 폴더(주 폴더)
                if wo not in jobs or (own_branch(t["branch"], wo) and not (own_branch(jobs[wo]["branch"], wo) and jobs[wo]["when"] >= t["when"])):
                    jobs[wo] = t
        for wo in closed:
            jobs.pop(wo, None)
        stages = [s for s in ex.map(lambda kv: stage_of(kv[1], kv[0]), jobs.items()) if s]
    for s in stages:
        s["title"] = titles.get(s["slice"], "")
    last, seen = {}, {}
    for e in events:
        if e.get("wo"):
            seen[e["wo"]] = max(seen.get(e["wo"], ""), str(e.get("ts") or ""))
        if e.get("kind") in ("review_run", "gate_run") and e.get("wo"):
            last[(e["wo"], e["kind"])] = e
    for s in stages:
        rv, gt = last.get((s["wo"], "review_run")), last.get((s["wo"], "gate_run"))
        s["seen"] = max(seen.get(s["wo"], ""), worked(jobs[s["slice"]], s["slice"]))
        s["review"] = None if rv is None else {"scope": rv.get("scope"), "round": rv.get("round"), "defects": rv.get("contract_defects"),
                                               "by": rv.get("reviewer"), "ts": rv.get("ts")}
        s["gate"] = None if gt is None else {"passed": gt.get("passed"), "only": gt.get("only") or [], "failed": gt.get("first_failed"),
                                             "head": gt.get("head"), "ts": gt.get("ts")}
    alive = {s["wo"] for s in stages}
    waits = resume.open_waits(events, lambda wo: wo not in alive and (wo in closed or wo.lower().replace("-", "") + "-closed" in tags))
    docs = [d for d in ("AGENTS.md", "docs/HANDOFF.md", "dev/HANDOFF.md", "docs/handoff-context.md") if (root / d).is_file()]
    return {"root": str(root), "main": main, "main_sha": main_sha[:9], "trees": trees, "slices": stages, "waits": sorted(waits),
            "running": running(root), "later": [flow.later_line(e) for e in flow.open_later(events)], "docs": docs, "note": note}


# ── 사용자의 말 ─────────────────────────────────────────────────

def clean(text: str) -> str:
    m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", text, re.S)
    text = NOISE.sub("", m.group(1) if m else text).strip()
    if text.startswith(NOT_USER) and not text.startswith("<pasted_content"):
        return ""
    m = re.match(r"# Files mentioned by the user:(.*?)\n## My request[^\n]*:\n?(.*)", text, re.S)
    if m:  # Codex 앱이 첨부 파일 앞에 붙이는 머리말
        text = re.sub(r"<image\b.*?</image>", "", m[2], flags=re.S).strip() + "\n[첨부] " + ", ".join(re.findall(r"^## (.+)$", m[1], re.M))
    text = PASTED.sub(lambda p: p[1] + (p[2] if len(p[2]) <= 200 else p[2][:200] + f" …(붙여 넣은 글 {len(p[2])}자)") + p[3], text)
    return SECRET.sub(lambda s: (s["name"] or "") + "[가림]", text)


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(x.get("text") or "") for x in content if isinstance(x, dict) and x.get("type") in ("text", "input_text"))
    return ""


def _lines(path: Path, need: tuple[str, ...]):
    with contextlib.suppress(OSError), open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if any(n in line for n in need):
                with contextlib.suppress(ValueError):
                    d = json.loads(line)
                    if isinstance(d, dict):
                        yield d


def _newest(paths, since: datetime) -> list[Path]:
    found = []
    for p in paths:
        with contextlib.suppress(OSError):
            m = p.stat().st_mtime
            if m >= since.timestamp():
                found.append((m, p))
    return [p for _, p in sorted(found, reverse=True)]


def claude_sessions(home: Path, trees: list[Path], since: datetime):
    base = home / ".claude" / "projects"
    names = {re.sub(r"[^A-Za-z0-9]", "-", str(t)).lower() for t in trees}
    dirs = [d for d in base.iterdir() if d.name.lower() in names] if base.is_dir() else []
    for p in _newest((f for d in dirs for f in d.glob("*.jsonl")), since):
        words = []
        for d in _lines(p, ('"type":"user"', '"type": "user"')):
            if d.get("entrypoint") == "sdk-cli":  # claude -p 로 부른 검토 · 위임
                words = []
                break
            if d.get("isMeta") or d.get("isSidechain") or d.get("toolUseResult") is not None or d.get("type") != "user":
                continue
            # 앱 안에서 도구로 부른 claude -p 는 entrypoint 가 앱과 같고 turnOrigin 만 다르다
            if (d.get("origin") or {}).get("kind", "human") != "human" or (d.get("turnOrigin") or "human") != "human":
                continue
            words.append((str(d.get("timestamp") or ""), _text((d.get("message") or {}).get("content"))))
        yield "claude", p.stem, p, words


def codex_sessions(home: Path, trees: list[Path], since: datetime):
    for p in _newest((home / ".codex" / "sessions").glob("*/*/*/*.jsonl"), since):
        meta = next(_lines(p, ('"session_meta"',)), {}).get("payload") or {}
        # exec = 도구로 부른 검토, 사전(dict) = 하위 에이전트
        if meta.get("source") == "exec" or not isinstance(meta.get("source"), str) or not same_or_under(str(meta.get("cwd") or ""), trees):
            continue
        words = [(str(d.get("timestamp") or ""), _text((d.get("payload") or {}).get("content")))
                 for d in _lines(p, ('"role":"user"', '"role": "user"')) if (d.get("payload") or {}).get("role") == "user"]
        yield "codex", str(meta.get("id") or p.stem), p, words


def agy_sessions(home: Path, trees: list[Path], since: datetime):
    base = home / ".gemini" / "antigravity"
    db = base / "conversation_summaries.db"
    if not db.is_file():
        return
    rows = []
    for how in ("?mode=ro", "?mode=ro&immutable=1"):  # 폴더에 쓸 수 없는 샌드박스에서는 앞의 것이 열리지 않는다
        with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect(db.as_uri() + how, uri=True)) as con:
            rows = con.execute("select conversation_id, workspace_uris, source, nesting_depth from conversation_summaries "
                               "where last_modified_time >= ? order by last_modified_time desc",
                               (since.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),)).fetchall()
            break
    for cid, uris, source, depth in rows:
        if depth or "CLI" in str(source or ""):  # 하위 에이전트 · agy -p
            continue
        paths = []
        with contextlib.suppress(ValueError, TypeError):
            paths = [unquote(urlparse(u).path) for u in json.loads(uris or "[]")]
        paths = [p[1:] if re.match(r"/[A-Za-z]:", p) else p for p in paths]
        if not any(same_or_under(p, trees) for p in paths if p):
            continue
        p = base / "brain" / str(cid) / ".system_generated" / "logs" / "transcript.jsonl"
        words = [(str(d.get("created_at") or ""), str(d.get("content") or "")) for d in _lines(p, ("USER_INPUT",)) if d.get("type") == "USER_INPUT"]
        yield "agy", str(cid), p, words


def sessions(trees: list[Path], since: datetime, home: Path | None = None) -> list[dict]:
    """이 저장소에서 사용자가 직접 대화한 세션. 마지막으로 말한 때가 가까운 순."""
    home = home or Path.home()
    out = []
    for reader in (claude_sessions, codex_sessions, agy_sessions):
        with contextlib.suppress(OSError):
            for agent, sid, path, raw in reader(home, trees, since):
                words = [(ts, w) for ts, t in raw if (w := clean(t))]
                if words:
                    out.append({"agent": agent, "id": sid, "path": str(path), "words": words, "last": words[-1][0]})
    return sorted(out, key=lambda s: s["last"], reverse=True)


# ── 글 만들기 ───────────────────────────────────────────────────

def local(ts: str) -> str:
    with contextlib.suppress(ValueError):
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().strftime("%m-%d %H:%M")
    return ts[:16]


def is_active(t: dict, now: datetime) -> bool:
    with contextlib.suppress(ValueError):
        return bool(t["dirty"]) or (t["ahead"] > 0 and now - datetime.fromisoformat(t["when"]) < RECENT)
    return bool(t["dirty"])


def tree_line(t: dict) -> str:
    bits = [f"main 보다 {t['ahead']}개 앞" if t["ahead"] else "main 과 같거나 뒤"]
    if t["dirty"]:
        bits.append(f"**저장 안 된 변경 {len(t['dirty'])}개**: " + ", ".join(f"`{d}`" for d in t["dirty"][:4]) + (" …" if len(t["dirty"]) > 4 else ""))
    if t["unpushed"]:
        bits.append(f"올리지 않은 커밋 {t['unpushed']}개")
    return f"- `{t['path']}` · `{t['branch']}` · `{t['head']}` {t['subject'][:70]} ({local(t['when'])})\n  - " + " · ".join(bits)


def slice_line(s: dict) -> str:
    out = [f"- **{s['title'] or s['wo']}** (`{s['wo']}`) · 단계 {s['stage']}" + (f" · 다음: {s['next']}" if s["next"] else "")]
    if s["review"]:
        r = s["review"]
        out.append(f"  - 마지막 검토: {'시험' if r['scope'] == 'tests' else '구현' if r['scope'] == 'impl' else r['scope']} {r['round']}회차 · {r['by']} · 남은 결함 {r['defects']} ({local(r['ts'] or '')})")
    if s["gate"]:
        g = s["gate"]
        kind = "일부 검사 " + ",".join(g["only"]) if g["only"] else "전체 판정"
        result = "통과" if g["passed"] else "실패" + (f" ({g['failed']})" if g["failed"] else "")
        out.append(f"  - 마지막 {kind}: {result} · `{g['head']}` ({local(g['ts'] or '')})")
    out += [f"  - 막힌 것: {b}" for b in s["blockers"][:3]]
    out += [f"  - `{c}`" for c in s["commands"][:2]]
    return "\n".join(out)


def render(facts: dict, sess: dict | None, others: list[dict], n_words: int, words_file: str, now: datetime) -> str:
    active = sorted((t for t in facts["trees"] if is_active(t, now)), key=lambda t: t["when"], reverse=True)
    shown = active[:MAX_TREES]
    rest = [t for t in facts["trees"] if t not in shown]
    out = [f"# 인계: {Path(facts['root']).name} ({now.astimezone().strftime('%Y-%m-%d %H:%M')})", "",
           "사실은 스크립트가 모았다. 이 글과 실제가 다르면 실제가 맞다. 사용자의 말이 들어 있으니 GitHub 에 올리지 않는다.", ""]
    for title, hint in BLANKS:
        out += [f"## {title}", "", f"{BLANK}{hint}>", ""]
    edge = (now - PAUSED).strftime("%Y-%m-%dT%H:%M:%SZ")
    going = [s for s in facts["slices"] if not s["seen"] or s["seen"] >= edge]  # 기록이 없으면 막 시작한 것이다
    paused = [s for s in facts["slices"] if s["seen"] and s["seen"] < edge]
    out += ["## 진행 중인 일감", ""] + ([slice_line(s) for s in going] or ["없음"]) + [""]
    if paused:
        out += ["닫히지 않은 채 이틀 넘게 멈춘 일감. 사용자가 말하지 않으면 이어서 하지 않는다: "
                + ", ".join(f"{s['title'] or s['wo']} (`{s['wo']}`, 단계 {s['stage']}, 마지막 기록 {local(s['seen'])})" for s in paused), ""]
    out += ["## 역할은 다시 정한다", "", (f"앞 리드는 {sess['agent']} 였다. " if sess else "") +
            "아래 배정은 앞 리드 기준이라 그대로 따르지 않는다. 받는 리드가 자기와 다른 회사 모델의 새 세션을 검토자로 추천하고 사용자에게 한 번 묻는다. 끝난 검토 결과는 그대로 둔다.", ""]
    out += [f"- 지난 배정 `{s['wo']}`: " + ", ".join(f"{k}={v}" for k, v in s["roles"].items()) for s in going if s["roles"]] + [""]
    if facts["waits"]:
        out += ["## 사용자 답을 기다리는 것", "", *(f"- {w}" for w in facts["waits"]), ""]
    if facts["later"]:
        out += ["## 나중에 고치기로 한 것", "", *(f"- {x}" for x in facts["later"][:10])]
        out += [f"- 그 밖 {len(facts['later']) - 10}개: `python harness/flow.py later list`"] if len(facts["later"]) > 10 else []
        out += [""]
    if facts["running"]:
        out += ["## 지금 돌고 있는 것", "", *(f"- {r}" for r in facts["running"]), ""]
    out += ["## 작업 폴더", "", f"기준: `{facts['root']}` · `{facts['main']}` `{facts['main_sha']}`", "", *(tree_line(t) for t in shown)]
    if rest:
        out.append(f"- 그 밖 {len(rest)}개(저장 안 된 변경이 없고 오래됐거나 합쳐짐, 또는 표시 한도 밖): " + ", ".join(f"`{t['branch']}`" + ("*" if t["dirty"] else "") for t in rest))
    out += [""]
    if facts["note"]:
        out += [f"주의: {facts['note']}", ""]
    out += ["## 사용자가 한 말 (원문, 최근 것이 아래)", ""]
    if sess is None:
        out += ["대화 기록을 찾지 못했다. 앞 리드가 아는 사용자 결정을 위 칸에 적는다.", ""]
    else:
        ws = sess["words"]
        if len(ws) > n_words:
            out += [f"전체 {len(ws)}개 중 최근 {n_words}개다. 앞의 말은 `{words_file}` 에 있다.", ""]
        for ts, w in ws[-n_words:]:
            body = w if len(w) <= WORD_CHARS else w[:WORD_CHARS] + f" …(전체 {len(w)}자는 `{words_file}`)"
            out += [f"**{local(ts)}**", "", *("> " + ln for ln in body.splitlines()), ""]
        out += [f"출처: {sess['agent']} 세션 `{sess['id']}`", ""]
    if others:
        out += ["같은 저장소에서 최근 하루 안에 대화한 다른 세션: " + ", ".join(f"{o['agent']} `{o['id']}` ({local(o['last'])})" for o in others[:5]), ""]
    if facts["docs"]:
        out += ["## 더 볼 것", "", "목적과 큰 결정: " + ", ".join(f"`{d}`" for d in facts["docs"]), ""]
    return "\n".join(out)


def write_new(path: Path, text: str) -> None:
    with open(path, "x", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def note_dirs(repo: str, here: Path) -> tuple[Path, Path]:
    key = hashlib.sha256(os.path.normcase(repo).encode("utf-8")).hexdigest()[:8]
    return Path.home() / ".agent-harness" / "handoff" / f"{Path(repo).name}-{key}", here / "reports" / "handoff"


def newest_note(here: Path) -> Path | None:
    """이 저장소의 가장 최근 인계 글. 이름이 만든 때다. 사실 파일(.json)까지 다 쓴 것만 본다."""
    root = ledger_root(here.resolve())
    # 샌드박스에서 넘긴 글은 그 작업 폴더 안에 있다
    bases = [here, root, *(Path(t["path"]) for t in list_trees(root))]
    found = {p for base in bases for d in note_dirs(str(root), base) if d.is_dir() for p in d.glob("*.json") if p.with_suffix(".md").is_file()}
    return max(found, key=lambda p: (p.stem[:15], p.stat().st_mtime_ns)).with_suffix(".md") if found else None


def new_file(repo: str, here: Path, stem: str) -> Path | None:
    """겹치지 않는 새 인계 글 자리. 저장소 밖을 먼저 쓴다."""
    home, inside = note_dirs(repo, here)
    for d in (home, inside):
        with contextlib.suppress(OSError):
            d.mkdir(parents=True, exist_ok=True)
            if d is inside:
                (d / ".gitignore").write_text("*\n", encoding="utf-8", newline="\n")
                print("알림: 저장소 밖에 쓸 수 없어 이 작업 폴더의 reports/handoff 에 쓴다 (Git 에서는 뺀다). "
                      "이 폴더에서 돌고 있는 검토가 있으면 무효가 될 수 있다", file=sys.stderr)
            for n in range(1, 100):
                p = d / (stem + (f"-{n}" if n > 1 else "") + ".md")
                with contextlib.suppress(FileExistsError):
                    p.touch(exist_ok=False)
                    return p
    return None


def cmd_make(args: argparse.Namespace) -> int:
    now = datetime.now(timezone.utc)
    facts = collect(Path(args.root))
    found = sessions([Path(t["path"]) for t in facts["trees"]], now - timedelta(days=args.days))
    sess = found[0] if found else None
    if args.session:
        want = args.session.partition(":")[2] or args.session  # 아래 안내의 '도구:ID' 도 받는다
        sess = next((s for s in found if s["id"].startswith(want)), None)
        if sess is None:
            print(f"그 세션을 찾지 못했다: {args.session}. 있는 것: " + (", ".join(f"{s['agent']}:{s['id']}" for s in found[:8]) or "없음"), file=sys.stderr)
            return 2
    day = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    others = [s for s in found if s is not sess and s["last"] >= day]
    path = new_file(facts["root"], Path(args.root).resolve(), now.astimezone().strftime("%Y%m%d-%H%M%S"))
    if path is None:
        print("인계 글을 쓸 수 있는 폴더가 없다", file=sys.stderr)
        return 2
    stem, out_dir = path.stem, path.parent
    words = out_dir / f"{stem}-words.md"
    path.write_text(render(facts, sess, others, args.words, words.name, now), encoding="utf-8", newline="\n")
    if sess:
        write_new(words, "# 사용자가 한 말 전체\n\n" + "\n\n".join(f"## {local(ts)}\n\n{w}" for ts, w in sess["words"]) + "\n")
    write_new(out_dir / f"{stem}.json", json.dumps({"made": now.isoformat(), "facts": facts}, ensure_ascii=False, indent=1))
    print(f"인계 글: {path}")
    if sess:
        print(f"사용자의 말: {sess['agent']} 세션 {sess['id']} 에서 {len(sess['words'])}개 (마지막 {local(sess['last'])})")
    for o in others[:5]:
        print(f"  다른 세션: {o['agent']} {o['id']} (마지막 {local(o['last'])}) — 이쪽을 넘기는 것이면 --session {o['id'][:13]}")
    print("\n남은 일: 인계 글 위쪽 네 칸을 채운다.\n\n새 세션에서는 같은 폴더에서 /handoff 라고만 해도 된다. 스킬이 안 뜨는 도구에는 이 말을 붙인다:\n")
    print(f"""{Path(facts['root']).name} 작업을 이어받아 줘. 작업 폴더는 {facts['root']} 이다.
먼저 `python adapters/tools/handoff.py check "{path}"` 를 실행해. 그사이 바뀐 것과 인계 글이 나오니 끝까지 읽어. 다르면 실제가 맞다.
앞 리드의 역할 배정은 따르지 말고, 네 모델이 무엇인지 밝힌 뒤 검토자를 너와 다른 회사 모델의 새 세션으로 추천해 줘.
지금 상태, 추천 역할, 바로 다음 한 걸음을 쉬운 말로 짧게 알려 주고 내 답을 받은 뒤 시작해.""")
    return 0


def diff_facts(old: dict, new: dict) -> list[str]:
    out = []
    if old["main_sha"] != new["main_sha"]:
        out.append(f"{new['main']} 이 옮겨졌다: {old['main_sha']} → {new['main_sha']}")
    a, b = ({t["path"]: t for t in x["trees"]} for x in (old, new))
    out += [f"작업 폴더가 없어졌다: {p}" for p in a if p not in b]
    out += [f"작업 폴더가 생겼다: {p} ({b[p]['branch']})" for p in b if p not in a]
    for p in b:
        if p not in a:
            continue
        o, n = a[p], b[p]
        if o["branch"] != n["branch"]:
            out.append(f"{p}: 가지가 바뀌었다 {o['branch']} → {n['branch']}")
        if not (n["head"].startswith(o["head"]) or o["head"].startswith(n["head"])):  # 옛 글은 줄인 길이가 다를 수 있다
            out.append(f"{p}: 새 커밋 {o['head']} → {n['head']} {n['subject'][:70]}")
        if o["dirty"] != n["dirty"]:
            out.append(f"{p}: 저장 안 된 변경 {len(o['dirty'])}개 → {len(n['dirty'])}개")
    a, b = ({s["wo"]: s for s in x["slices"]} for x in (old, new))
    out += [f"{w}: 끝났거나 목록에서 빠졌다 (넘길 때 {a[w]['stage']})" for w in a if w not in b]
    out += [f"{w}: 새로 시작했다 ({b[w]['stage']})" for w in b if w not in a]
    for w in b:
        if w in a:
            if a[w]["stage"] != b[w]["stage"]:
                out.append(f"{w}: 단계 {a[w]['stage']} → {b[w]['stage']}")
            for key, label in (("review", "검토"), ("gate", "검사")):
                if a[w][key] != b[w][key]:
                    out.append(f"{w}: 새 {label} 기록이 있다")
    for key, label in (("waits", "사용자 답을 기다리는 것"), ("running", "돌고 있는 것")):
        if old[key] != new[key]:
            out.append(f"{label}: {', '.join(old[key]) or '없음'} → {', '.join(new[key]) or '없음'}")
    return out


def cmd_check(args: argparse.Namespace) -> int:
    path = Path(args.file) if args.file else newest_note(Path(args.root).resolve())
    if path is None:
        print("이 저장소의 인계 글이 없다. 앞 세션의 기록에서 만들려면: python adapters/tools/handoff.py make", file=sys.stderr)
        return 2
    try:
        text = path.read_text(encoding="utf-8")
        old = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        facts = old["facts"]
        now = collect(Path(facts["root"]))
        changed = diff_facts(facts, now)
        made = datetime.fromisoformat(old["made"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"인계 글을 읽지 못했다: {path} ({type(e).__name__}: {e})", file=sys.stderr)
        return 2
    print(f"인계 글: {path}\n인계한 때: {local(old['made'])}")
    edge = made.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    later = [(s, [w for ts, w in s["words"] if ts[:19] > edge]) for s in sessions([Path(t["path"]) for t in now["trees"]], made)]
    if any(ws for _, ws in later):
        print("인계 뒤에 사용자가 한 말 (지금 이 대화의 말은 빼고 읽는다. 앞 세션이 그 뒤로도 일했으면 make 로 새로 만든다):")
        for s, ws in later:
            for w in ws[-5:]:
                print(f"- {s['agent']} {s['id'][:13]}: " + " ".join(w.split())[:300])
    left = text.count(BLANK)
    if left:
        print(f"앞 리드가 비워 둔 칸이 {left}개 있다. 추측해 채우지 말고 사용자의 말과 커밋에서 확인하거나 묻는다.")
    print("그 뒤 바뀐 것:" if changed else "그 뒤 바뀐 것 없음.")
    for c in changed:
        print(f"- {c}")
    print("\n" + "─" * 40 + "\n\n" + text)
    return 10 if changed else 0


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="세션 · 모델을 바꿀 때 쓰는 인계 도구")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make", help="인계 글을 만든다")
    m.add_argument("--root", default=str(ROOT))
    m.add_argument("--session", default="", help="넘길 세션 ID(앞부분). 생략하면 사용자가 가장 최근에 말한 세션")
    m.add_argument("--words", type=int, default=12, help="인계 글에 넣을 최근 사용자 말 개수 (전체는 따로 저장)")
    m.add_argument("--days", type=int, default=7, help="며칠 안에 쓴 대화 기록까지 찾나")
    m.set_defaults(fn=cmd_make)
    c = sub.add_parser("check", help="인계 뒤 바뀐 것과 인계 글을 본다")
    c.add_argument("file", nargs="?", default="", help="생략하면 이 저장소의 가장 최근 인계 글")
    c.add_argument("--root", default=str(ROOT))
    c.set_defaults(fn=cmd_check)
    args = ap.parse_args()
    try:
        return args.fn(args)
    except (NoRepo, NotADirectoryError, FileNotFoundError) as e:
        print(f"저장소를 읽지 못해 멈춘다: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
