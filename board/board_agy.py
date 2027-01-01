"""현황판용 AGY 앱 대화 계층 · 딸린 작업 묶음 · exp/* 병합 읽기 전용 어댑터 (WO-H331).

표준 라이브러리 전용. 원본 DB·저장소·Git 상태를 쓰지 않고 외부 네트워크나 git 명령도 부르지 않는다.
SQLite 는 활성 WAL 이 없으면 `mode=ro&immutable=1`, 있으면 임시 사본으로 읽어 원본 폴더에 보조 파일을 만들지 않는다.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_REFLOG_TZ_RE = re.compile(r"^[+-]\d{4}$")
_EXP_MERGE_RE = re.compile(
    r"^(?:merge\s+(exp/[^\s:]+):|commit\s+\(merge\):\s*Merge\s+(?:branch\s+')?(exp/[^\s':]+)'?(?::\s*(.*))?)",
    re.IGNORECASE,
)
_SKIP_AGENT_NAMES = frozenset({"", "self", "monitor", "research", "browser"})
_RUNNING_STALE_MINUTES = 30
_FUTURE_SKEW_SECONDS = 60
_REFLOG_LIMIT = 4 * 1024 * 1024
_FIRST_LINE_LIMIT = 64 * 1024
_WIN_DRIVE_RE = re.compile(r"^/[a-zA-Z]:/")

_SnapKey = tuple[tuple[int, int], tuple[int, int], bytes, bytes]
_APP_CACHE: dict[Path, tuple[_SnapKey, dict[str, dict[str, Any]], dict[str, str]]] = {}
_CLI_TITLE_CACHE: dict[Path, tuple[_SnapKey, dict[str, str]]] = {}
_CREATED_CACHE: dict[tuple[Path, str], str] = {}
_REFLOG_EXP_CACHE: dict[Path, tuple[tuple[int, int], list[dict[str, Any]]]] = {}


def _disabled() -> bool:
    raw = os.environ.get("HARNESS_BOARD_AGY_DISABLE", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def app_db_path() -> Path:
    raw = os.environ.get("HARNESS_AGY_DB", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".gemini" / "antigravity" / "conversation_summaries.db"


def cli_db_path() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli" / "conversation_summaries.db"


def _clean_title(text: object) -> str | None:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return None
    return cleaned if len(cleaned) <= 60 else cleaned[:59] + "…"


def _parse_ts(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text.startswith("0001-01-01"):
        return None
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    text = text.replace(" ", "T", 1) if len(text) > 10 and text[10] == " " else text
    # Trim fractional seconds beyond 6 digits for Python <3.12 compatibility
    m = re.match(r"^([^.]+\.\d{6})\d+(.*)$", text)
    if m:
        text = m.group(1) + m.group(2)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _file_sig(path: Path) -> tuple[int, int]:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


def _read_prefix(path: Path, n: int) -> bytes:
    try:
        with path.open("rb") as fh:
            return fh.read(n)
    except OSError:
        return b""


def _sqlite_headers(db: Path, wal: Path) -> tuple[tuple[int, int], tuple[int, int], bytes, bytes]:
    return (_file_sig(db), _file_sig(wal), _read_prefix(db, 100), _read_prefix(wal, 32))


@contextlib.contextmanager
def _sqlite_ro_connection(db: Path):
    """원본 DB 폴더에 어떠한 보조 파일(-wal/-shm)도 만들지 않고 일관된 읽기 전용 연결을 연다.

    - 활성 `-wal`(크기 > 0)이 없으면 `mode=ro&immutable=1` 로 직접 연다(복사 없음, 쓰기 없음).
    - 활성 `-wal` 이 있으면 복사 전후의 파일 서명과 DB·WAL 헤더를 대조해 체크포인트·재사용 경합 시
      최대 3회 재시도한다.
    """
    wal = db.with_name(db.name + "-wal")
    for _ in range(3):
        before = _sqlite_headers(db, wal)
        if before[1][1] <= 0:
            conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro&immutable=1", uri=True, timeout=0.5)
            try:
                yield conn, before
            finally:
                with contextlib.suppress(Exception):
                    conn.close()
            return

        with tempfile.TemporaryDirectory(prefix="harness-agy-ro-", ignore_cleanup_errors=True) as snap_dir:
            snap_root = Path(snap_dir)
            snap_db = snap_root / db.name
            snap_wal = snap_root / wal.name
            shutil.copyfile(db, snap_db)
            try:
                shutil.copyfile(wal, snap_wal)
            except FileNotFoundError:
                # 복사 도중 작성자가 종료·체크포인트하며 -wal 을 지웠으면 다음 회차에서 immutable 로 읽는다.
                continue
            after = _sqlite_headers(db, wal)
            if before != after:
                # 복사 도중 체크포인트·WAL 재사용·쓰기가 끼어들었으면 찢어진 사본을 버리고 다시 복사한다.
                continue
            conn = sqlite3.connect(snap_db, timeout=0.5)
            try:
                yield conn, before
            finally:
                with contextlib.suppress(Exception):
                    conn.close()
            return
    raise OSError("sqlite snapshot changed during copy")


def _load_app_index() -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """앱 DB 에서 (대화 요약 dict, conversation_id -> parent_id) 를 읽기 전용으로 읽는다."""
    if _disabled():
        return {}, {}
    db = app_db_path()
    try:
        st = db.lstat()
    except OSError:
        return {}, {}
    if not stat.S_ISREG(st.st_mode):
        return {}, {}
    wal = db.with_name(db.name + "-wal")
    key = _sqlite_headers(db, wal)
    cached = _APP_CACHE.get(db)
    if cached is not None and cached[0] == key:
        return cached[1], cached[2]

    rows: dict[str, dict[str, Any]] = {}
    parents: dict[str, str] = {}
    snap_key: _SnapKey | None = None
    try:
        with _sqlite_ro_connection(db) as (conn, snap_key):
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "conversation_summaries" in tables:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(conversation_summaries)")}
                want = (
                    "conversation_id", "title", "step_count", "last_modified_time",
                    "workspace_uris", "status", "agent_name", "parent_conversation_id", "nesting_depth",
                )
                sel = [c if c in cols else f"'' AS {c}" for c in want]
                for raw in conn.execute(f"SELECT {', '.join(sel)} FROM conversation_summaries"):
                    rec = dict(zip(want, raw))
                    cid = str(rec.get("conversation_id") or "").strip().lower()
                    if not _UUID_RE.fullmatch(cid):
                        continue
                    rec["conversation_id"] = cid
                    pid = str(rec.get("parent_conversation_id") or "").strip().lower()
                    rec["parent_conversation_id"] = pid if _UUID_RE.fullmatch(pid) else ""
                    try:
                        rec["step_count"] = int(rec.get("step_count") or 0)
                    except (TypeError, ValueError):
                        rec["step_count"] = 0
                    rows[cid] = rec
                    if rec["parent_conversation_id"]:
                        parents[cid] = rec["parent_conversation_id"]
            if "conversation_parents" in tables:
                for cid_raw, pid_raw in conn.execute("SELECT conversation_id, parent_id FROM conversation_parents"):
                    cid = str(cid_raw or "").strip().lower()
                    pid = str(pid_raw or "").strip().lower()
                    if _UUID_RE.fullmatch(cid) and _UUID_RE.fullmatch(pid):
                        parents.setdefault(cid, pid)
    except Exception:
        if cached is not None:
            return cached[1], cached[2]
        return {}, {}
    if snap_key is not None:
        _APP_CACHE[db] = (snap_key, rows, parents)
    return rows, parents


def _resolve_root_from(sid: str, parents: dict[str, str]) -> str:
    """이미 읽은 parents 맵에서 최상위 루트 대화 ID 를 찾는다 (최대 10단계, 순환 안전)."""
    low = str(sid or "").strip().lower()
    if not _UUID_RE.fullmatch(low):
        return low
    cur = low
    seen = {cur}
    for _ in range(10):
        nxt = parents.get(cur)
        if not nxt or nxt in seen:
            break
        seen.add(nxt)
        cur = nxt
    return cur


def resolve_root(sid: str) -> str:
    """AGY 대화 ID 의 최상위 루트 대화 ID 를 돌려준다 (최대 10단계, 순환 안전)."""
    low = str(sid or "").strip().lower()
    if not _UUID_RE.fullmatch(low) or _disabled():
        return low
    _, parents = _load_app_index()
    return _resolve_root_from(low, parents)


def is_foreign_session(root: Path, sid: str) -> bool:
    """AGY 세션(또는 그 루트 대화)이 다른 작업공간(workspace_uris) 소속인지 읽기 전용으로 판정한다.

    DB 에 없거나 workspace_uris 가 비어 있거나 해석 불가하면 안전하게 False 를 돌려준다.
    """
    if _disabled():
        return False
    low = str(sid or "").strip().lower()
    if not _UUID_RE.fullmatch(low):
        return False
    rows, parents = _load_app_index()
    root_sid = _resolve_root_from(low, parents)
    rec = rows.get(root_sid) or rows.get(low)
    if not rec:
        return False
    raw_uris = rec.get("workspace_uris")
    if not isinstance(raw_uris, str) or not raw_uris.strip():
        return False
    try:
        items = json.loads(raw_uris)
    except ValueError:
        return False
    if not isinstance(items, list) or not any(isinstance(u, str) and u.strip() for u in items):
        return False
    return not _workspace_matches(raw_uris, _norm_uri_path(str(root.resolve())))


def _query_cli_title(sid: str) -> str | None:
    db = cli_db_path()
    try:
        st = db.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    wal = db.with_name(db.name + "-wal")
    key = _sqlite_headers(db, wal)
    cached = _CLI_TITLE_CACHE.get(db)
    if cached is not None and cached[0] == key:
        return cached[1].get(sid)
    titles: dict[str, str] = {}
    snap_key: _SnapKey | None = None
    try:
        with _sqlite_ro_connection(db) as (conn, snap_key):
            for cid_raw, title_raw in conn.execute(
                "SELECT conversation_id, title FROM conversation_summaries"
            ):
                if isinstance(cid_raw, str) and isinstance(title_raw, str):
                    cleaned = _clean_title(title_raw)
                    if cleaned:
                        titles[cid_raw.strip().lower()] = cleaned
    except Exception:
        return None
    if snap_key is not None:
        _CLI_TITLE_CACHE[db] = (snap_key, titles)
    return titles.get(sid)


def find_title(sid: str) -> str | None:
    """CLI DB 를 먼저 찾고, 없으면 앱 DB(자기 자신 → 루트 대화 순)에서 제목을 읽는다."""
    low = str(sid or "").strip().lower()
    if not low or _disabled():
        return None
    cli_title = _query_cli_title(low)
    if cli_title:
        return cli_title
    rows, parents = _load_app_index()
    rec = rows.get(low)
    if rec:
        got = _clean_title(rec.get("title"))
        if got:
            return got
    root = _resolve_root_from(low, parents)
    if root != low and root in rows:
        return _clean_title(rows[root].get("title"))
    return None


def _norm_uri_path(raw: str) -> str:
    text = str(raw or "").strip()
    if text.lower().startswith("file://"):
        parsed = urllib.parse.urlsplit(text)
        text = urllib.parse.unquote(parsed.path)
        if _WIN_DRIVE_RE.match(text):
            text = text[1:]
    text = text.replace("\\", "/").rstrip("/")
    return os.path.normcase(text).replace("\\", "/")


def _workspace_matches(workspace_uris_raw: object, norm_root: str) -> bool:
    if not isinstance(workspace_uris_raw, str) or not workspace_uris_raw.strip():
        return False
    try:
        items = json.loads(workspace_uris_raw)
    except ValueError:
        return False
    if not isinstance(items, list):
        return False
    return any(_norm_uri_path(str(u)) == norm_root for u in items if isinstance(u, str))


def _created_at(sid: str, fallback_iso: str) -> str:
    brain_root = app_db_path().parent / "brain"
    key = (brain_root, sid)
    if key in _CREATED_CACHE:
        return _CREATED_CACHE[key]
    tpath = brain_root / sid / ".system_generated" / "logs" / "transcript.jsonl"
    got = fallback_iso
    try:
        st = tpath.lstat()
        if stat.S_ISREG(st.st_mode) and st.st_size > 0:
            with tpath.open("rb") as fh:
                first = fh.read(_FIRST_LINE_LIMIT).split(b"\n", 1)[0]
            obj = json.loads(first.decode("utf-8", errors="replace"))
            dt = _parse_ts(obj.get("created_at")) if isinstance(obj, dict) else None
            if dt is not None:
                got = _iso_utc(dt)
    except Exception:
        got = fallback_iso
    _CREATED_CACHE[key] = got
    return got


def _read_exp_merges(root: Path, since: datetime) -> list[dict[str, Any]]:
    """주 브랜치 reflog(.git/logs/refs/heads/main)에서 최근 exp/* 병합을 읽기 전용으로 읽는다."""
    log_path = root / ".git" / "logs" / "refs" / "heads" / "main"
    try:
        st = log_path.lstat()
    except OSError:
        return []
    if not stat.S_ISREG(st.st_mode) or st.st_size > _REFLOG_LIMIT:
        return []
    try:
        resolved = log_path.resolve()
        if not resolved.is_relative_to((root / ".git").resolve()):
            return []
    except (OSError, ValueError, RuntimeError):
        return []
    sig = (st.st_mtime_ns, st.st_size)
    cached = _REFLOG_EXP_CACHE.get(resolved)
    if cached is not None and cached[0] == sig:
        all_entries = cached[1]
    else:
        try:
            body = resolved.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            return []
        latest: dict[str, dict[str, Any]] = {}
        for line in body.splitlines():
            header, sep, msg = line.partition("\t")
            if not sep or not msg:
                continue
            m = _EXP_MERGE_RE.match(msg.strip())
            if m is None:
                continue
            branch = (m.group(1) or m.group(2) or "").strip()
            title = (m.group(3) or "").strip()
            parts = header.rsplit(" ", 2)
            if len(parts) != 3:
                continue
            _, ts_raw, tz_raw = parts
            if not (ts_raw.isascii() and ts_raw.isdigit() and _REFLOG_TZ_RE.fullmatch(tz_raw)):
                continue
            try:
                dt = datetime.fromtimestamp(int(ts_raw), timezone.utc)
            except (OSError, OverflowError, ValueError):
                continue
            slug = branch.split("/", 1)[1] if "/" in branch else branch
            latest[branch] = {
                "branch": branch,
                "slug": slug,
                "dt": dt,
                "ts": _iso_utc(dt),
                "title": _clean_title(title) or slug,
            }
        all_entries = sorted(latest.values(), key=lambda e: e["dt"])
        _REFLOG_EXP_CACHE[resolved] = (sig, all_entries)
    return [e for e in all_entries if e["dt"] >= since]


def _is_actively_running(
    status: str,
    mod_dt: datetime | None,
    now_utc: datetime,
    cutoff: datetime,
) -> bool:
    """최근에 갱신된 RUNNING 상태만 살아 있는 실행으로 본다 (정확히 30분·미래 시각은 제외)."""
    if status != "CASCADE_RUN_STATUS_RUNNING" or mod_dt is None or mod_dt < cutoff:
        return False
    delta = now_utc - mod_dt
    return timedelta(seconds=-_FUTURE_SKEW_SECONDS) <= delta < timedelta(minutes=_RUNNING_STALE_MINUTES)


def collapse_leads(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """사이드바 요약용: AGY 서브에이전트 lead ID 를 루트 대화 ID 로 접는다 (원본 dict 미수정)."""
    if _disabled() or not runs:
        return runs
    _, parents = _load_app_index()
    if not parents:
        return runs
    out = runs
    copied = False
    for idx, rec in enumerate(runs):
        if not isinstance(rec, dict) or rec.get("ev") != "start":
            continue
        lead = rec.get("lead")
        if not isinstance(lead, dict) or lead.get("tool") != "agy":
            continue
        sid = str(lead.get("id") or "")
        root_sid = _resolve_root_from(sid, parents)
        if root_sid and root_sid != sid.lower():
            if not copied:
                out = list(runs)
                copied = True
            cp = dict(rec)
            cp["lead"] = {"tool": "agy", "id": root_sid}
            out[idx] = cp
    return out


def augment_project(
    root: Path,
    raw_runs: list[dict[str, Any]],
    now: datetime,
    *,
    limit_days: int = 7,
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, datetime], dict[str, int]]:
    """프로젝트별 AGY 서브에이전트 접기 · 확정 소속 집계 · 미소속 묶음 · exp/* 병합 재구성 (읽기 전용)."""
    if _disabled():
        return raw_runs, {}, {}, {}

    now_utc = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    cutoff = now_utc - timedelta(days=limit_days)
    rows, parents = _load_app_index()
    norm_root = _norm_uri_path(str(root.resolve()))

    # 1) 루트 대화 매칭 + 최근 exp/* 병합 확인
    matched_roots: list[str] = []
    for cid, rec in rows.items():
        if not rec["parent_conversation_id"] and cid not in parents:
            if _workspace_matches(rec.get("workspace_uris"), norm_root):
                matched_roots.append(cid)
    matched_root_set = set(matched_roots)
    exp_merges = _read_exp_merges(root, cutoff)

    # 2) 기존 runs.jsonl 의 AGY lead 를 루트로 접고, 확정된 child -> WO 단일 소속만 모은다
    out_runs: list[dict[str, Any]] = raw_runs
    changed_list = False
    child_wos: dict[str, set[str]] = {}
    for idx, rec in enumerate(raw_runs):
        if not isinstance(rec, dict) or rec.get("ev") != "start":
            continue
        lead = rec.get("lead")
        orig_sid = ""
        if isinstance(lead, dict) and lead.get("tool") == "agy":
            orig_sid = str(lead.get("id") or "").strip().lower()
            root_sid = _resolve_root_from(orig_sid, parents)
            if root_sid and root_sid != orig_sid:
                if not changed_list:
                    out_runs = list(raw_runs)
                    changed_list = True
                cp = dict(rec)
                cp["lead"] = {"tool": "agy", "id": root_sid}
                out_runs[idx] = cp
        if matched_root_set:
            wo = str(rec.get("wo") or "").strip()
            if wo:
                sub_raw = str(rec.get("sub_session") or "").strip().lower()
                child_sid = sub_raw if _UUID_RE.fullmatch(sub_raw) else orig_sid
                if (
                    child_sid
                    and _UUID_RE.fullmatch(child_sid)
                    and child_sid not in matched_root_set
                    and _resolve_root_from(child_sid, parents) in matched_root_set
                ):
                    child_wos.setdefault(child_sid, set()).add(wo)

    if not matched_root_set and not exp_merges:
        return out_runs, {}, {}, {}

    child_owner = {cid: next(iter(wos)) for cid, wos in child_wos.items() if len(wos) == 1}

    # 3) 매칭된 루트 아래 최근 자식 대화를 확정 소속(개수만) / 미소속(대화별 1줄) 으로 분류
    extra_titles: dict[str, str] = {}
    extra_closed: dict[str, datetime] = {}
    extra_workers: dict[str, int] = {}
    unowned_by_root: dict[str, list[dict[str, Any]]] = {}

    children = [
        (rec, root_id)
        for cid, rec in rows.items()
        if cid not in matched_root_set and (root_id := _resolve_root_from(cid, parents)) in matched_root_set
    ]
    children.sort(key=lambda pair: str(pair[0].get("last_modified_time") or ""))

    for rec, root_id in children:
        cid = rec["conversation_id"]
        status = str(rec.get("status") or "").strip()
        mod_dt = _parse_ts(rec.get("last_modified_time"))
        if mod_dt is None:
            if status != "CASCADE_RUN_STATUS_RUNNING":
                continue
            root_mod = _parse_ts((rows.get(root_id) or {}).get("last_modified_time"))
            if root_mod is None or root_mod < cutoff:
                continue
        elif mod_dt < cutoff:
            continue
        agent_name = str(rec.get("agent_name") or "").strip()
        if agent_name.lower() in _SKIP_AGENT_NAMES:
            continue
        owner_wo = child_owner.get(cid)
        if owner_wo is not None:
            extra_workers[owner_wo] = extra_workers.get(owner_wo, 0) + 1
        else:
            unowned_by_root.setdefault(root_id, []).append(rec)

    # 4) 미소속 자식 대화는 루트 대화당 "딸린 작업 N개" 한 줄로 묶는다
    prefix_counts: dict[str, int] = {}
    for root_id in unowned_by_root:
        pref = root_id[:8]
        prefix_counts[pref] = prefix_counts.get(pref, 0) + 1

    synthetic: list[dict[str, Any]] = []
    for root_id, group in unowned_by_root.items():
        n = len(group)
        digest = hashlib.sha256(root_id.encode("utf-8")).hexdigest()[:12]
        wo = f"agy/{root_id[:8]}" if prefix_counts[root_id[:8]] == 1 else f"agy/{root_id[:8]}-{digest[:4]}"
        root_title = _clean_title((rows.get(root_id) or {}).get("title"))
        extra_titles[wo] = f"딸린 작업 {n}개 · {root_title}" if root_title else f"딸린 작업 {n}개"
        extra_workers[wo] = n
        active_cnt = sum(
            1
            for r in group
            if _is_actively_running(
                str(r.get("status") or "").strip(),
                _parse_ts(r.get("last_modified_time")),
                now_utc,
                cutoff,
            )
        )
        running_now = active_cnt > 0
        mod_dts = [d for r in group if (d := _parse_ts(r.get("last_modified_time"))) is not None]
        root_mod = _parse_ts((rows.get(root_id) or {}).get("last_modified_time"))
        latest_mod_dt = max(mod_dts) if mod_dts else (root_mod or now_utc)
        latest_mod_iso = _iso_utc(latest_mod_dt)
        start_isos = [
            _created_at(r["conversation_id"], _iso_utc(_parse_ts(r.get("last_modified_time")) or latest_mod_dt))
            for r in group
        ]
        earliest_start = min(start_isos)
        run_id = f"agy-group-{digest}"
        task = f"딸린 작업 {n}개 (실행 중 {active_cnt}개)" if running_now else f"딸린 작업 {n}개"
        synthetic.append({
            "v": 1,
            "ev": "start",
            "run": run_id,
            "parent": None,
            "ts": earliest_start,
            "tool": "agy_swarm",
            "role": "worker",
            "agent": "agy",
            "model": None,
            "effort": None,
            "wo": wo,
            "round": None,
            "task": task,
            "scope": None,
            "workdir": None,
            "lead": {"tool": "agy", "id": root_id},
            "pid": -1,
            "pid_started": "agy_running" if running_now else "agy_done",
        })
        if not running_now:
            synthetic.append({
                "v": 1,
                "ev": "end",
                "run": run_id,
                "ts": latest_mod_iso,
                "status": "ended_unknown",
                "tokens": None,
                "note": "끝남(결과 모름)",
                "prelim": False,
                "failed": [],
                "streak": None,
                "advice": None,
                "reason": None,
            })

    # 5) 병합된 exp/* 는 모두 완료 시각·제목을 붙이고, 연결된 실행이 없으면 최소 완료 항목을 만든다
    existing_run_wos = {
        str(r["wo"])
        for r in out_runs
        if isinstance(r, dict) and r.get("ev") == "start" and r.get("wo")
    }

    for entry in exp_merges:
        branch = entry["branch"]
        extra_closed[branch] = entry["dt"]
        extra_titles[branch] = entry["title"]
        if branch in existing_run_wos:
            continue
        digest = hashlib.sha256(branch.encode("utf-8")).hexdigest()[:12]
        run_id = f"exp-{digest}"
        synthetic.append({
            "v": 1,
            "ev": "start",
            "run": run_id,
            "parent": None,
            "ts": entry["ts"],
            "tool": "agy_swarm",
            "role": "merge",
            "agent": "agy",
            "model": None,
            "effort": None,
            "wo": branch,
            "round": None,
            "task": entry["title"],
            "scope": None,
            "workdir": None,
            "lead": None,
            "pid": -1,
            "pid_started": "agy_done",
        })
        synthetic.append({
            "v": 1,
            "ev": "end",
            "run": run_id,
            "ts": entry["ts"],
            "status": "ok",
            "tokens": None,
            "note": "병합 완료",
            "prelim": False,
            "failed": [],
            "streak": None,
            "advice": None,
            "reason": None,
        })

    if synthetic:
        if not changed_list:
            out_runs = list(raw_runs)
        out_runs.extend(synthetic)
    return out_runs, extra_titles, extra_closed, extra_workers
