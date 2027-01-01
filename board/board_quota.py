"""작업 현황판 모델 토큰 한도 조회 모듈 (WO-H290).

표준 라이브러리 전용. Claude, Gemini (AGY), Codex 3개 제공자의 사용량과
남은 한도를 안전하게 수집해 캐시한다. 인증 토큰이나 자격 증명 원문은
응답·로그·예외 어디에도 노출하지 않는다.
"""

from __future__ import annotations

import concurrent.futures
import copy
import json
import math
import os
import shutil
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROVIDERS: tuple[tuple[str, str], ...] = (
    ("claude", "Claude"),
    ("agy", "Gemini (AGY)"),
    ("codex", "Codex"),
)

DEFAULT_TTL_SECONDS = 90.0
BACKOFF_SCHEDULE_SECONDS: tuple[float, ...] = (120.0, 240.0, 600.0)

_CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
_CLAUDE_BETA_HEADER = "oauth-2025-04-20"
_CLAUDE_HTTP_TIMEOUT = 4.0
_KEYCHAIN_TIMEOUT = 2.0
_AGY_CLI_TIMEOUT = 15.0

_CLAUDE_MAX_FILES = 10
_CLAUDE_TAIL_BYTES = 2 * 1024 * 1024
_AGY_MAX_FILES = 10
_AGY_MAX_CONVERSATION_DIRS = 40
_AGY_TAIL_BYTES = 2 * 1024 * 1024
_CODEX_MAX_FILES = 5
_CODEX_TAIL_BYTES = 4 * 1024 * 1024
_CODEX_TAIL_EXPAND_BYTES = 16 * 1024 * 1024
_FIND_MAX_DIRS = 200

_WINDOW_5H = timedelta(hours=5)
_SKIP_MOUNT_USERS = frozenset({"default", "default user", "public", "all users"})

_CACHE_LOCK = threading.Lock()
_PROVIDER_CACHE: dict[str, dict[str, Any]] = {}
_PROVIDER_LOCKS: dict[str, threading.Lock] = {}


def _provider_lock(provider_id: str) -> threading.Lock:
    with _CACHE_LOCK:
        lock = _PROVIDER_LOCKS.get(provider_id)
        if lock is None:
            lock = threading.Lock()
            _PROVIDER_LOCKS[provider_id] = lock
        return lock


def clear_cache() -> None:
    """내부 캐시와 백오프 상태를 초기화한다."""
    with _CACHE_LOCK:
        _PROVIDER_CACHE.clear()


def _is_disabled() -> bool:
    raw = os.environ.get("HARNESS_BOARD_QUOTA_DISABLE", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _is_live_enabled() -> bool:
    raw = os.environ.get("HARNESS_BOARD_QUOTA_LIVE", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _coerce_now(now: datetime | float | int | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc)
    if isinstance(now, (int, float)) and not isinstance(now, bool):
        return datetime.fromtimestamp(float(now), timezone.utc)
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_dt(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value), timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _normalize_iso(value: Any) -> str | None:
    dt = _parse_iso_dt(value)
    return _iso_utc(dt) if dt is not None else None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clamp_pct(value: float) -> float:
    return round(max(0.0, min(100.0, float(value))), 1)


def _make_entry(
    provider_id: str,
    label: str,
    *,
    available: bool = False,
    source: str = "unavailable",
    used_pct: float | None = None,
    remaining_pct: float | None = None,
    window_label: str | None = None,
    resets_at: str | None = None,
    secondary: dict[str, Any] | None = None,
    local_tokens: int | None = None,
    note: str | None = None,
    checked_at: str = "",
    expired: bool = False,
) -> dict[str, Any]:
    return {
        "id": provider_id,
        "label": label,
        "available": available,
        "source": source,
        "used_pct": used_pct,
        "remaining_pct": remaining_pct,
        "window_label": window_label,
        "resets_at": resets_at,
        "secondary": secondary,
        "local_tokens": local_tokens,
        "note": note,
        "checked_at": checked_at,
        "expired": bool(expired),
    }


_SAFE_ENTRY_KEYS = (
    "id",
    "label",
    "available",
    "source",
    "used_pct",
    "remaining_pct",
    "window_label",
    "resets_at",
    "secondary",
    "local_tokens",
    "note",
    "checked_at",
    "expired",
)
_SAFE_SECONDARY_KEYS = ("used_pct", "remaining_pct", "window_label", "resets_at")


def _disk_cache_path() -> Path | None:
    raw = os.environ.get("HARNESS_BOARD_QUOTA_CACHE_FILE")
    if raw is not None:
        val = raw.strip()
        if val.lower() in {"", "none", "off", "0", "false"}:
            return None
        return Path(val).expanduser()
    return Path.home() / ".agent-harness" / "cache" / "board_quota.json"


def _sanitize_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for k in _SAFE_ENTRY_KEYS:
        if k not in entry:
            continue
        v = entry[k]
        if k == "secondary":
            if isinstance(v, Mapping):
                clean[k] = {sk: v[sk] for sk in _SAFE_SECONDARY_KEYS if sk in v}
            else:
                clean[k] = None
        else:
            clean[k] = v
    clean.setdefault("expired", False)
    return clean


def _safe_finite_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    return num if math.isfinite(num) else default


def _safe_nonneg_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        if isinstance(value, float) and not math.isfinite(value):
            return default
        num = int(value)
    except (ValueError, TypeError, OverflowError):
        return default
    return num if num >= 0 else default


def _disk_slot_path(provider_id: str, cache_path: Path | None) -> Path | None:
    if cache_path is None:
        return None
    pid = "".join(ch for ch in provider_id if ch.isalnum() or ch in ("-", "_")) or "unknown"
    if cache_path.is_dir():
        return cache_path / f"board_quota_{pid}.json"
    suffix = cache_path.suffix or ".json"
    return cache_path.with_name(f"{cache_path.stem}_{pid}{suffix}")


def _read_disk_slot(provider_id: str, cache_path: Path | None) -> dict[str, Any] | None:
    slot_path = _disk_slot_path(provider_id, cache_path)
    if slot_path is None:
        return None
    try:
        raw = json.loads(slot_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(raw, Mapping):
        return None
    slot = raw.get("slot")
    if not isinstance(slot, Mapping):
        return None
    entry = slot.get("entry")
    if not isinstance(entry, Mapping):
        return None
    return {
        "entry": _sanitize_entry(entry),
        "expires_at": _safe_finite_float(slot.get("expires_at"), 0.0),
        "backoff_until": _safe_finite_float(slot.get("backoff_until"), 0.0),
        "error_streak": _safe_nonneg_int(slot.get("error_streak"), 0),
    }


def _write_disk_slot(provider_id: str, slot: Mapping[str, Any], cache_path: Path | None) -> None:
    slot_path = _disk_slot_path(provider_id, cache_path)
    if slot_path is None:
        return
    try:
        entry = slot.get("entry")
        if not isinstance(entry, Mapping):
            return
        data: dict[str, Any] = {
            "version": 1,
            "slot": {
                "entry": _sanitize_entry(entry),
                "expires_at": _safe_finite_float(slot.get("expires_at"), 0.0),
                "backoff_until": _safe_finite_float(slot.get("backoff_until"), 0.0),
                "error_streak": _safe_nonneg_int(slot.get("error_streak"), 0),
            },
        }
        slot_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = slot_path.parent / f"{slot_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        tmp_path.write_text(payload, encoding="utf-8")
        if os.name == "posix":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        os.replace(tmp_path, slot_path)
    except OSError:
        return


def _window_still_valid(resets_at: Any, now_dt: datetime) -> bool:
    dt = _parse_iso_dt(resets_at)
    return dt is None or dt > now_dt


def _prune_cached_entry(entry: Mapping[str, Any], now_dt: datetime) -> dict[str, Any]:
    out = copy.deepcopy(dict(entry))
    sec = out.get("secondary")
    sec_has_num = isinstance(sec, Mapping) and _is_number(sec.get("used_pct"))
    is_codex = out.get("id") == "codex"
    if is_codex:
        if out.get("available") and not _window_still_valid(out.get("resets_at"), now_dt):
            out["used_pct"] = 0.0
            out["remaining_pct"] = 100.0
            out["note"] = "초기화 시각 경과 · 다음 실행 시 갱신"
        if sec_has_num and not _window_still_valid(sec.get("resets_at"), now_dt):
            out["secondary"] = {**dict(sec), "used_pct": 0.0, "remaining_pct": 100.0}
        return out
    sec_valid = sec_has_num and _window_still_valid(sec.get("resets_at"), now_dt)
    if not sec_valid:
        out["secondary"] = None
    if out.get("available") and not _window_still_valid(out.get("resets_at"), now_dt):
        out["available"] = False
        out["used_pct"] = None
        out["remaining_pct"] = None
        out["window_label"] = None
        out["resets_at"] = None
        if sec_valid:
            out["note"] = "주간 이전 값 유지 · 기본 한도 초기화됨"
        elif out.get("expired"):
            out["note"] = "토큰 만료 · Claude Code 실행 시 갱신"
        else:
            out["note"] = "한도 초기화됨 · 갱신 대기"
    return out


def _preserve_stale_entry(
    prev_entry: Mapping[str, Any],
    fresh_entry: Mapping[str, Any],
    now_dt: datetime,
) -> dict[str, Any] | None:
    has_prev_primary = bool(prev_entry.get("available"))
    sec = prev_entry.get("secondary")
    sec_valid = (
        isinstance(sec, Mapping)
        and _is_number(sec.get("used_pct"))
        and _window_still_valid(sec.get("resets_at"), now_dt)
    )
    if not has_prev_primary and not sec_valid:
        return None
    primary_valid = has_prev_primary and _window_still_valid(prev_entry.get("resets_at"), now_dt)
    base_note = str(fresh_entry.get("note") or ("토큰 만료" if fresh_entry.get("expired") else "잠시 후 재시도"))
    if primary_valid:
        stale = copy.deepcopy(dict(prev_entry))
        if not sec_valid:
            stale["secondary"] = None
        stale["note"] = f"이전 값 · {base_note}"
        stale["expired"] = bool(fresh_entry.get("expired"))
        if fresh_entry.get("local_tokens") is not None:
            stale["local_tokens"] = fresh_entry["local_tokens"]
        return stale
    if sec_valid:
        # 5시간 창은 이미 초기화됐으므로 막대는 비우고(! 만료 / –), 아직 유효한 주간 창만 설명 창에 남긴다.
        merged = copy.deepcopy(dict(fresh_entry))
        merged["available"] = False
        merged["used_pct"] = None
        merged["remaining_pct"] = None
        merged["window_label"] = None
        merged["resets_at"] = None
        merged["secondary"] = copy.deepcopy(dict(sec))
        merged["note"] = f"주간 이전 값 유지 · {base_note}"
        return merged
    return None


def _posix_mounted_user_dirs() -> list[Path]:
    if os.name != "posix":
        return []
    base = Path("/mnt/c/Users")
    if not base.is_dir():
        return []
    result: list[Path] = []
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        if entry.name.lower() in _SKIP_MOUNT_USERS:
            continue
        try:
            if entry.is_dir():
                result.append(entry)
        except OSError:
            continue
    return result


def _resolve_dir_with_fallback(env_var: str, relative_parts: tuple[str, ...]) -> Path:
    env_val = os.environ.get(env_var, "").strip()
    if env_val:
        return Path(env_val).expanduser()
    home_candidate = Path.home().joinpath(*relative_parts)
    try:
        if home_candidate.is_dir():
            return home_candidate
    except OSError:
        pass
    for user_dir in _posix_mounted_user_dirs():
        mounted = user_dir.joinpath(*relative_parts)
        try:
            if mounted.is_dir():
                return mounted
        except OSError:
            continue
    return home_candidate


def _resolve_claude_dir() -> Path:
    return _resolve_dir_with_fallback("CLAUDE_CONFIG_DIR", (".claude",))


def _resolve_codex_dir() -> Path:
    return _resolve_dir_with_fallback("CODEX_HOME", (".codex",))


def _resolve_agy_brain_dir() -> Path:
    home_candidate = Path.home() / ".gemini" / "antigravity-cli" / "brain"
    try:
        if home_candidate.is_dir():
            return home_candidate
    except OSError:
        pass
    for user_dir in _posix_mounted_user_dirs():
        mounted = user_dir / ".gemini" / "antigravity-cli" / "brain"
        try:
            if mounted.is_dir():
                return mounted
        except OSError:
            continue
    return home_candidate


def _find_newest_files(
    root: Path,
    predicate: Callable[[str], bool],
    limit: int,
    max_depth: int = 6,
    max_dirs: int = _FIND_MAX_DIRS,
) -> list[tuple[float, Path]]:
    try:
        if not root.is_dir():
            return []
    except OSError:
        return []
    if limit <= 0 or max_dirs <= 0:
        return []

    found: list[tuple[float, Path]] = []
    stack: list[tuple[Path, int]] = [(root, 0)]
    dirs_visited = 0

    while stack and dirs_visited < max_dirs:
        current, depth = stack.pop()
        dirs_visited += 1
        subdirs: list[tuple[int, Path]] = []
        can_descend = depth < max_depth
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_dir:
                        if can_descend:
                            try:
                                d_mtime = entry.stat(follow_symlinks=False).st_mtime_ns
                            except OSError:
                                d_mtime = 0
                            subdirs.append((d_mtime, Path(entry.path)))
                        continue
                    if not predicate(entry.name):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(st.st_mode):
                            st = entry.stat(follow_symlinks=True)
                    except OSError:
                        continue
                    if not stat.S_ISREG(st.st_mode):
                        continue
                    found.append((st.st_mtime, Path(entry.path)))
        except OSError:
            continue

        if subdirs:
            remaining = max_dirs - dirs_visited
            if remaining > 0:
                subdirs.sort(key=lambda item: item[0], reverse=True)
                for _d_mtime, child_dir in reversed(subdirs[:remaining]):
                    stack.append((child_dir, depth + 1))

    found.sort(key=lambda item: item[0], reverse=True)
    return found[:limit]


def _tail_read_lines(path: Path, max_bytes: int) -> list[str]:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            truncated = size > max_bytes
            if truncated:
                fh.seek(size - max_bytes)
            raw = fh.read(max_bytes)
    except OSError:
        return []
    if truncated:
        nl = raw.find(b"\n")
        if nl < 0:
            return []
        raw = raw[nl + 1 :]
    return raw.decode("utf-8", errors="replace").splitlines()


def _extract_usage_tokens(usage: Any) -> int:
    if not isinstance(usage, Mapping):
        return 0
    for total_key in ("total_tokens", "totalTokenCount", "total"):
        val = usage.get(total_key)
        if _is_number(val) and float(val) > 0:
            return int(val)
    part_keys = (
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "promptTokenCount",
        "candidatesTokenCount",
        "thoughtsTokenCount",
        "cachedContentTokenCount",
        "input",
        "output",
    )
    total = 0
    for key in part_keys:
        val = usage.get(key)
        if _is_number(val) and float(val) > 0:
            total += int(val)
    return total


# ---------------------------------------------------------------------------
# Claude
# ---------------------------------------------------------------------------


def _parse_expires_at(raw: Any) -> datetime | None:
    if _is_number(raw):
        val = float(raw)
        if val <= 0:
            return None
        if val >= 1e11:
            val /= 1000.0
        try:
            return datetime.fromtimestamp(val, timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    return _parse_iso_dt(raw)


def _extract_claude_cred_info(raw_text: str) -> tuple[str | None, datetime | None]:
    try:
        data = json.loads(raw_text)
    except (ValueError, TypeError):
        return None, None
    if not isinstance(data, Mapping):
        return None, None
    oauth = data.get("claudeAiOauth")
    if not isinstance(oauth, Mapping):
        return None, None
    token = oauth.get("accessToken")
    tok_str = token.strip() if isinstance(token, str) and token.strip() else None
    exp_dt = _parse_expires_at(oauth.get("expiresAt"))
    return tok_str, exp_dt


def _extract_claude_token_from_json(raw_text: str) -> str | None:
    tok, _exp = _extract_claude_cred_info(raw_text)
    return tok


def _read_macos_claude_keychain() -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=_KEYCHAIN_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    raw = (proc.stdout or "").strip()
    if not raw:
        return None
    if raw.startswith("{"):
        return _extract_claude_token_from_json(raw)
    return raw


def _read_claude_token_state(claude_dir: Path, now_dt: datetime) -> tuple[str | None, bool]:
    cred_path = claude_dir / ".credentials.json"
    try:
        if cred_path.is_file():
            raw_text = cred_path.read_text(encoding="utf-8", errors="replace")
            token, exp_dt = _extract_claude_cred_info(raw_text)
            if token:
                if exp_dt is not None and exp_dt <= now_dt:
                    return None, True
                return token, False
    except OSError:
        pass
    if sys.platform == "darwin" and not os.environ.get("CLAUDE_CONFIG_DIR", "").strip():
        kc = _read_macos_claude_keychain()
        return kc, False
    return None, False


def _read_claude_token(claude_dir: Path) -> str | None:
    tok, _expired = _read_claude_token_state(claude_dir, datetime.min.replace(tzinfo=timezone.utc))
    return tok


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """리다이렉트 시 Authorization 헤더가 다른 주소로 전달되는 것을 차단한다."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _http_get_claude_usage(token: str) -> tuple[int, dict[str, Any] | None]:
    req = urllib.request.Request(
        _CLAUDE_USAGE_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": _CLAUDE_BETA_HEADER,
            "Accept": "application/json",
            "User-Agent": "agent-harness-board/1.0",
        },
        method="GET",
    )
    try:
        with _NO_REDIRECT_OPENER.open(req, timeout=_CLAUDE_HTTP_TIMEOUT) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read(256 * 1024)
    except urllib.error.HTTPError as exc:
        return int(exc.code), None
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, None
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return status, None
    return (int(status), parsed) if isinstance(parsed, dict) else (int(status), None)


def _parse_claude_usage_payload(payload: Mapping[str, Any], checked_at: str) -> dict[str, Any] | None:
    five = payload.get("five_hour")
    seven = payload.get("seven_day")

    primary_obj: Mapping[str, Any] | None = None
    primary_label = "5시간"
    secondary_obj: Mapping[str, Any] | None = None

    if isinstance(five, Mapping) and _is_number(five.get("utilization")):
        primary_obj = five
        primary_label = "5시간"
        if isinstance(seven, Mapping) and _is_number(seven.get("utilization")):
            secondary_obj = seven
    elif isinstance(seven, Mapping) and _is_number(seven.get("utilization")):
        primary_obj = seven
        primary_label = "주간"

    if primary_obj is None:
        return None

    used_pct = _clamp_pct(float(primary_obj["utilization"]))
    remaining_pct = round(100.0 - used_pct, 1)
    resets_at = _normalize_iso(primary_obj.get("resets_at"))

    secondary: dict[str, Any] | None = None
    if secondary_obj is not None:
        sec_used = _clamp_pct(float(secondary_obj["utilization"]))
        secondary = {
            "used_pct": sec_used,
            "remaining_pct": round(100.0 - sec_used, 1),
            "window_label": "주간",
            "resets_at": _normalize_iso(secondary_obj.get("resets_at")),
        }

    return _make_entry(
        "claude",
        "Claude",
        available=True,
        source="live",
        used_pct=used_pct,
        remaining_pct=remaining_pct,
        window_label=primary_label,
        resets_at=resets_at,
        secondary=secondary,
        local_tokens=None,
        note=None,
        checked_at=checked_at,
    )


def _scan_claude_local_tokens(claude_dir: Path, now_dt: datetime) -> int | None:
    projects_dir = claude_dir / "projects"
    files = _find_newest_files(
        projects_dir,
        lambda name: name.endswith(".jsonl"),
        _CLAUDE_MAX_FILES,
        max_depth=6,
    )
    if not files:
        return None
    cutoff = now_dt - _WINDOW_5H
    future_limit = now_dt + timedelta(minutes=10)
    cutoff_ts = cutoff.timestamp()

    by_msg_id: dict[str, int] = {}
    anon_total = 0

    for mtime, fpath in files:
        lines = _tail_read_lines(fpath, _CLAUDE_TAIL_BYTES)
        for line in lines:
            text = line.strip()
            if not text or not text.startswith("{"):
                continue
            try:
                record = json.loads(text)
            except ValueError:
                continue
            if not isinstance(record, Mapping):
                continue
            ts = _parse_iso_dt(record.get("timestamp"))
            if ts is not None:
                if ts < cutoff or ts > future_limit:
                    continue
            elif mtime < cutoff_ts:
                continue

            msg = record.get("message")
            usage = msg.get("usage") if isinstance(msg, Mapping) else None
            if not isinstance(usage, Mapping):
                usage = record.get("usage")
            tokens = _extract_usage_tokens(usage)
            if tokens <= 0:
                continue

            msg_id = msg.get("id") if isinstance(msg, Mapping) else None
            if isinstance(msg_id, str) and msg_id:
                prev = by_msg_id.get(msg_id, 0)
                if tokens > prev:
                    by_msg_id[msg_id] = tokens
            else:
                anon_total += tokens

    total = anon_total + sum(by_msg_id.values())
    return total if total > 0 else None


def _fetch_claude(
    now_dt: datetime,
    live_fn: Callable[[str], tuple[int, dict[str, Any] | None]] | None = None,
) -> tuple[dict[str, Any], bool]:
    checked_at = _iso_utc(now_dt)
    claude_dir = _resolve_claude_dir()
    if live_fn is None and not _is_live_enabled():
        local_tokens = _scan_claude_local_tokens(claude_dir, now_dt)
        return (
            _make_entry(
                "claude",
                "Claude",
                available=False,
                source="local_logs" if local_tokens is not None else "unavailable",
                local_tokens=local_tokens,
                note="실시간 조회 꺼짐 (--live-quota 또는 HARNESS_BOARD_QUOTA_LIVE=1)",
                checked_at=checked_at,
            ),
            False,
        )
    token, is_expired = _read_claude_token_state(claude_dir, now_dt)
    if is_expired:
        local_tokens = _scan_claude_local_tokens(claude_dir, now_dt)
        return (
            _make_entry(
                "claude",
                "Claude",
                available=False,
                source="local_logs" if local_tokens is not None else "unavailable",
                local_tokens=local_tokens,
                note="토큰 만료 · 로컬 기록" if local_tokens is not None else "토큰 만료 · Claude Code 실행 시 갱신",
                checked_at=checked_at,
                expired=True,
            ),
            False,
        )
    if not token:
        local_tokens = _scan_claude_local_tokens(claude_dir, now_dt)
        if local_tokens is not None:
            return (
                _make_entry(
                    "claude",
                    "Claude",
                    available=False,
                    source="local_logs",
                    local_tokens=local_tokens,
                    note="로그인 필요 · 로컬 기록",
                    checked_at=checked_at,
                ),
                False,
            )
        return (
            _make_entry(
                "claude",
                "Claude",
                available=False,
                source="unavailable",
                note="로그인 필요",
                checked_at=checked_at,
            ),
            False,
        )

    caller = live_fn if live_fn is not None else _http_get_claude_usage
    status, payload = caller(token)
    if status == 200 and isinstance(payload, Mapping):
        parsed = _parse_claude_usage_payload(payload, checked_at)
        if parsed is not None:
            return parsed, False

    local_tokens = _scan_claude_local_tokens(claude_dir, now_dt)
    expired = False
    if status in (401, 403):
        note = "토큰 만료 · 로컬 기록" if local_tokens is not None else "토큰 만료 · Claude Code 실행 시 갱신"
        expired = True
        backoff = False
    elif status == 429:
        note = "요청 한도 초과(429) · 로컬 기록" if local_tokens is not None else "요청 한도 초과 · 잠시 후 재시도"
        backoff = True
    else:
        note = "실시간 한도 조회 불가 · 로컬 기록" if local_tokens is not None else "실시간 한도 조회 불가"
        backoff = True

    return (
        _make_entry(
            "claude",
            "Claude",
            available=False,
            source="local_logs" if local_tokens is not None else "unavailable",
            local_tokens=local_tokens,
            note=note,
            checked_at=checked_at,
            expired=expired,
        ),
        backoff,
    )


# ---------------------------------------------------------------------------
# Gemini (AGY) — AGY ONLY
# ---------------------------------------------------------------------------


def _find_agy_binary() -> str | None:
    for name in ("agy", "agy.exe"):
        found = shutil.which(name)
        if found:
            return found

    home = Path.home()
    candidates: list[Path] = [
        home / ".gemini" / "antigravity" / "bin" / "agy.exe",
        home / ".gemini" / "antigravity" / "bin" / "agy",
        home / ".local" / "bin" / "agy",
        home / ".local" / "bin" / "agy.exe",
    ]
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "antigravity" / "agy.exe")

    for user_dir in _posix_mounted_user_dirs():
        candidates.append(user_dir / ".gemini" / "antigravity" / "bin" / "agy.exe")
        candidates.append(user_dir / "AppData" / "Local" / "Programs" / "antigravity" / "agy.exe")

    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


def _run_agy_usage(agy_bin: str) -> tuple[int, dict[str, Any] | None]:
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "stdin": subprocess.DEVNULL,
        "timeout": _AGY_CLI_TIMEOUT,
        "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run([agy_bin, "usage", "--json"], **kwargs)
    except (OSError, subprocess.SubprocessError):
        return -1, None
    if proc.returncode != 0:
        return int(proc.returncode), None
    raw = (proc.stdout or "").strip()
    if not raw:
        return -1, None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return -1, None
    return (0, parsed) if isinstance(parsed, dict) else (-1, None)


def _extract_agy_groups(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    command = payload.get("command")
    if isinstance(command, Mapping):
        data = command.get("data")
        if isinstance(data, Mapping) and isinstance(data.get("groups"), list):
            return [g for g in data["groups"] if isinstance(g, Mapping)]
    data = payload.get("data")
    if isinstance(data, Mapping) and isinstance(data.get("groups"), list):
        return [g for g in data["groups"] if isinstance(g, Mapping)]
    if isinstance(payload.get("groups"), list):
        return [g for g in payload["groups"] if isinstance(g, Mapping)]
    return []


def _parse_agy_usage_payload(payload: Mapping[str, Any], checked_at: str) -> dict[str, Any] | None:
    groups = _extract_agy_groups(payload)
    gemini_group: Mapping[str, Any] | None = None
    for group in groups:
        name = group.get("name")
        if isinstance(name, str) and "gemini" in name.lower():
            gemini_group = group
            break
    if gemini_group is None:
        return None

    raw_buckets = gemini_group.get("buckets")
    if not isinstance(raw_buckets, list):
        return None
    buckets = [b for b in raw_buckets if isinstance(b, Mapping)]
    if not buckets:
        return None

    primary_bucket: Mapping[str, Any] | None = None
    secondary_bucket: Mapping[str, Any] | None = None

    for bucket in buckets:
        b_win = str(bucket.get("window") or "").strip().lower()
        b_id = str(bucket.get("id") or "").strip().lower()
        if primary_bucket is None and (b_win == "5h" or b_id == "gemini-5h"):
            primary_bucket = bucket
        elif secondary_bucket is None and (b_win == "weekly" or b_id == "gemini-weekly"):
            secondary_bucket = bucket

    if primary_bucket is None:
        primary_bucket = buckets[0]

    rf = primary_bucket.get("remaining_fraction")
    if not _is_number(rf):
        return None
    remaining_pct = round(max(0.0, min(1.0, float(rf))) * 100.0, 1)
    used_pct = round(100.0 - remaining_pct, 1)
    p_win = str(primary_bucket.get("window") or "").strip().lower()
    window_label = "5시간" if p_win in ("5h", "") else ("주간" if p_win == "weekly" else str(primary_bucket.get("window")))
    resets_at = _normalize_iso(primary_bucket.get("reset_time"))

    secondary: dict[str, Any] | None = None
    if secondary_bucket is not None and secondary_bucket is not primary_bucket:
        s_rf = secondary_bucket.get("remaining_fraction")
        if _is_number(s_rf):
            s_rem = round(max(0.0, min(1.0, float(s_rf))) * 100.0, 1)
            s_used = round(100.0 - s_rem, 1)
            s_win = str(secondary_bucket.get("window") or "").strip().lower()
            secondary = {
                "used_pct": s_used,
                "remaining_pct": s_rem,
                "window_label": "주간" if s_win in ("weekly", "") else str(secondary_bucket.get("window")),
                "resets_at": _normalize_iso(secondary_bucket.get("reset_time")),
            }

    return _make_entry(
        "agy",
        "Gemini (AGY)",
        available=True,
        source="live",
        used_pct=used_pct,
        remaining_pct=remaining_pct,
        window_label=window_label,
        resets_at=resets_at,
        secondary=secondary,
        local_tokens=None,
        note=None,
        checked_at=checked_at,
    )


def _scan_agy_local_tokens(brain_dir: Path, now_dt: datetime) -> int | None:
    child_dirs: list[tuple[int, Path]] = []
    try:
        with os.scandir(brain_dir) as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    mtime_ns = entry.stat(follow_symlinks=False).st_mtime_ns
                except OSError:
                    continue
                child_dirs.append((mtime_ns, Path(entry.path)))
    except OSError:
        return None
    if not child_dirs:
        return None

    child_dirs.sort(key=lambda item: item[0], reverse=True)
    candidates: list[tuple[float, Path]] = []
    for _mtime_ns, conv_dir in child_dirs[:_AGY_MAX_CONVERSATION_DIRS]:
        transcript = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            st = transcript.stat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        candidates.append((st.st_mtime, transcript))
    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    files = candidates[:_AGY_MAX_FILES]
    cutoff = now_dt - _WINDOW_5H
    future_limit = now_dt + timedelta(minutes=10)
    cutoff_ts = cutoff.timestamp()
    total = 0

    for mtime, fpath in files:
        if mtime < cutoff_ts:
            continue
        lines = _tail_read_lines(fpath, _AGY_TAIL_BYTES)
        for line in lines:
            text = line.strip()
            if not text or not text.startswith("{"):
                continue
            try:
                record = json.loads(text)
            except ValueError:
                continue
            if not isinstance(record, Mapping):
                continue
            ts = _parse_iso_dt(record.get("timestamp") or record.get("created_at") or record.get("time"))
            if ts is not None and (ts < cutoff or ts > future_limit):
                continue
            usage = (
                record.get("usage")
                or record.get("usageMetadata")
                or record.get("token_usage")
                or record.get("tokens")
            )
            if not isinstance(usage, Mapping):
                meta = record.get("metadata")
                if isinstance(meta, Mapping):
                    usage = meta.get("usage") or meta.get("usageMetadata")
            if not isinstance(usage, Mapping):
                msg = record.get("message")
                if isinstance(msg, Mapping):
                    usage = msg.get("usage")
            tokens = _extract_usage_tokens(usage)
            if tokens > 0:
                total += tokens

    return total if total > 0 else None


def _fetch_agy(
    now_dt: datetime,
    live_fn: Callable[[str], tuple[int, dict[str, Any] | None]] | None = None,
) -> tuple[dict[str, Any], bool]:
    checked_at = _iso_utc(now_dt)
    brain_dir = _resolve_agy_brain_dir()
    if live_fn is None and not _is_live_enabled():
        local_tokens = _scan_agy_local_tokens(brain_dir, now_dt)
        return (
            _make_entry(
                "agy",
                "Gemini (AGY)",
                available=False,
                source="local_logs" if local_tokens is not None else "unavailable",
                local_tokens=local_tokens,
                note="실시간 조회 꺼짐 (--live-quota 또는 HARNESS_BOARD_QUOTA_LIVE=1)",
                checked_at=checked_at,
            ),
            False,
        )
    agy_bin = _find_agy_binary()

    if not agy_bin and live_fn is None:
        local_tokens = _scan_agy_local_tokens(brain_dir, now_dt)
        if local_tokens is not None:
            return (
                _make_entry(
                    "agy",
                    "Gemini (AGY)",
                    available=False,
                    source="local_logs",
                    local_tokens=local_tokens,
                    note="AGY CLI 미발견 · 로컬 기록",
                    checked_at=checked_at,
                ),
                False,
            )
        return (
            _make_entry(
                "agy",
                "Gemini (AGY)",
                available=False,
                source="unavailable",
                note="AGY CLI 미설치",
                checked_at=checked_at,
            ),
            False,
        )

    caller = live_fn if live_fn is not None else _run_agy_usage
    rc, payload = caller(agy_bin or "agy")
    if rc == 0 and isinstance(payload, Mapping):
        parsed = _parse_agy_usage_payload(payload, checked_at)
        if parsed is not None:
            return parsed, False

    local_tokens = _scan_agy_local_tokens(brain_dir, now_dt)
    if local_tokens is not None:
        return (
            _make_entry(
                "agy",
                "Gemini (AGY)",
                available=False,
                source="local_logs",
                local_tokens=local_tokens,
                note="실시간 한도 조회 불가 · 로컬 기록",
                checked_at=checked_at,
            ),
            True,
        )
    return (
        _make_entry(
            "agy",
            "Gemini (AGY)",
            available=False,
            source="unavailable",
            note="실시간 한도 조회 불가",
            checked_at=checked_at,
        ),
        True,
    )


# ---------------------------------------------------------------------------
# Codex (100% local, zero network)
# ---------------------------------------------------------------------------


def _format_window_minutes(minutes: Any) -> str | None:
    if not _is_number(minutes):
        return None
    m = int(round(float(minutes)))
    if m <= 0:
        return None
    if m == 300:
        return "5시간"
    if m == 10080:
        return "주간"
    return f"{max(1, round(m / 60))}시간"


def _parse_codex_window(
    window: Mapping[str, Any],
    now_dt: datetime,
) -> tuple[float, float, str | None, str | None, bool] | None:
    raw_used = window.get("used_percent")
    if not _is_number(raw_used):
        return None
    window_label = _format_window_minutes(window.get("window_minutes"))
    resets_dt = _parse_iso_dt(window.get("resets_at"))
    resets_at = _iso_utc(resets_dt) if resets_dt is not None else None
    expired = resets_dt is not None and now_dt > resets_dt
    if expired:
        return 0.0, 100.0, window_label, resets_at, True
    used_pct = _clamp_pct(float(raw_used))
    remaining_pct = round(100.0 - used_pct, 1)
    return used_pct, remaining_pct, window_label, resets_at, False


def _fetch_codex(now_dt: datetime) -> tuple[dict[str, Any], bool]:
    checked_at = _iso_utc(now_dt)
    codex_dir = _resolve_codex_dir()
    sessions_dir = codex_dir / "sessions"
    files = _find_newest_files(
        sessions_dir,
        lambda name: name.startswith("rollout-") and name.endswith(".jsonl"),
        _CODEX_MAX_FILES,
        max_depth=6,
    )
    if not files:
        return (
            _make_entry(
                "codex",
                "Codex",
                available=False,
                source="unavailable",
                note="로컬 실행 기록 없음",
                checked_at=checked_at,
            ),
            False,
        )

    cutoff = now_dt - _WINDOW_5H
    cutoff_ts = cutoff.timestamp()
    matched_limits: Mapping[str, Any] | None = None
    matched_limits_ts: float = float("-inf")
    matched_tokens_fallback: int | None = None
    recent_5h_tokens = 0

    def _scan_codex_tail(lines: list[str]) -> tuple[int | None, bool, int, Mapping[str, Any] | None, float, int | None]:
        nonlocal matched_limits, matched_limits_ts, matched_tokens_fallback, recent_5h_tokens
        file_latest_tokens: int | None = None
        file_has_limits = False
        added_tokens = 0
        for line in reversed(lines):
            text = line.strip()
            if not text or not text.startswith("{") or '"token_count"' not in text:
                continue
            try:
                record = json.loads(text)
            except ValueError:
                continue
            if not isinstance(record, Mapping) or record.get("type") != "event_msg":
                continue
            payload = record.get("payload")
            if not isinstance(payload, Mapping) or payload.get("type") != "token_count":
                continue

            ev_dt = _parse_iso_dt(record.get("timestamp"))
            if file_latest_tokens is None:
                info = payload.get("info")
                if isinstance(info, Mapping):
                    tok_count = _extract_usage_tokens(info.get("total_token_usage"))
                    if tok_count > 0:
                        file_latest_tokens = tok_count
                        if ev_dt is not None:
                            if ev_dt >= cutoff:
                                added_tokens += tok_count
                        elif mtime >= cutoff_ts:
                            added_tokens += tok_count

            if not file_has_limits:
                rl = payload.get("rate_limits")
                if isinstance(rl, Mapping) and isinstance(rl.get("primary"), Mapping):
                    if _is_number(rl["primary"].get("used_percent")):
                        file_has_limits = True
                        ev_ts = ev_dt.timestamp() if ev_dt is not None else mtime
                        if matched_limits is None or ev_ts > matched_limits_ts:
                            matched_limits = rl
                            matched_limits_ts = ev_ts
                            if file_latest_tokens is not None:
                                matched_tokens_fallback = file_latest_tokens
            if file_has_limits and file_latest_tokens is not None:
                break
        return file_latest_tokens, file_has_limits, added_tokens, matched_limits, matched_limits_ts, matched_tokens_fallback

    for mtime, fpath in files:
        lines = _tail_read_lines(fpath, _CODEX_TAIL_BYTES)
        file_latest_tokens, file_has_limits, added_tokens, matched_limits, matched_limits_ts, matched_tokens_fallback = _scan_codex_tail(lines)
        if not file_has_limits or file_latest_tokens is None:
            try:
                fsize = fpath.stat().st_size
            except OSError:
                fsize = 0
            if fsize > _CODEX_TAIL_BYTES:
                lines = _tail_read_lines(fpath, _CODEX_TAIL_EXPAND_BYTES)
                file_latest_tokens, file_has_limits, added_tokens, matched_limits, matched_limits_ts, matched_tokens_fallback = _scan_codex_tail(lines)
        recent_5h_tokens += added_tokens

    local_tokens: int | None = recent_5h_tokens if recent_5h_tokens > 0 else matched_tokens_fallback

    if matched_limits is None:
        if local_tokens is not None:
            return (
                _make_entry(
                    "codex",
                    "Codex",
                    available=False,
                    source="local_logs",
                    local_tokens=local_tokens,
                    note="한도 정보 없음 · 로컬 기록",
                    checked_at=checked_at,
                ),
                False,
            )
        return (
            _make_entry(
                "codex",
                "Codex",
                available=False,
                source="unavailable",
                note="로컬 실행 기록 없음",
                checked_at=checked_at,
            ),
            False,
        )

    primary_parsed = _parse_codex_window(matched_limits["primary"], now_dt)
    if primary_parsed is None:
        return (
            _make_entry(
                "codex",
                "Codex",
                available=False,
                source="unavailable",
                local_tokens=local_tokens,
                note="한도 정보 해석 불가",
                checked_at=checked_at,
            ),
            False,
        )

    used_pct, remaining_pct, window_label, resets_at, expired = primary_parsed
    note = "초기화 시각 경과 · 다음 실행 시 갱신" if expired else None

    secondary: dict[str, Any] | None = None
    sec_raw = matched_limits.get("secondary")
    if isinstance(sec_raw, Mapping):
        sec_parsed = _parse_codex_window(sec_raw, now_dt)
        if sec_parsed is not None:
            s_used, s_rem, s_label, s_reset, _s_exp = sec_parsed
            secondary = {
                "used_pct": s_used,
                "remaining_pct": s_rem,
                "window_label": s_label,
                "resets_at": s_reset,
            }

    return (
        _make_entry(
            "codex",
            "Codex",
            available=True,
            source="local_logs",
            used_pct=used_pct,
            remaining_pct=remaining_pct,
            window_label=window_label,
            resets_at=resets_at,
            secondary=secondary,
            local_tokens=local_tokens,
            note=note,
            checked_at=checked_at,
        ),
        False,
    )


# ---------------------------------------------------------------------------
# Public API with TTL cache and per-provider backoff
# ---------------------------------------------------------------------------


def _run_provider_fetch(
    provider_id: str,
    label: str,
    now_dt: datetime,
    fetchers: Mapping[str, Callable[..., Any]] | None,
) -> tuple[dict[str, Any], bool]:
    checked_at = _iso_utc(now_dt)
    try:
        if fetchers is not None and provider_id in fetchers:
            custom = fetchers[provider_id]
            result = custom(now_dt)
            if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], Mapping):
                entry = dict(result[0])
                entry.setdefault("id", provider_id)
                entry.setdefault("label", label)
                entry.setdefault("checked_at", checked_at)
                return entry, bool(result[1])
            if isinstance(result, Mapping):
                entry = dict(result)
                entry.setdefault("id", provider_id)
                entry.setdefault("label", label)
                entry.setdefault("checked_at", checked_at)
                return entry, False

        if provider_id == "claude":
            live_fn = fetchers.get("claude_live") if fetchers is not None else None
            return _fetch_claude(now_dt, live_fn=live_fn)
        if provider_id == "agy":
            live_fn = fetchers.get("agy_live") if fetchers is not None else None
            return _fetch_agy(now_dt, live_fn=live_fn)
        if provider_id == "codex":
            return _fetch_codex(now_dt)
    except Exception:
        return (
            _make_entry(
                provider_id,
                label,
                available=False,
                source="unavailable",
                note="조회 오류",
                checked_at=checked_at,
            ),
            True,
        )

    return (
        _make_entry(
            provider_id,
            label,
            available=False,
            source="unavailable",
            note="지원하지 않는 제공자",
            checked_at=checked_at,
        ),
        False,
    )


def _is_provider_live_allowed(
    provider_id: str,
    fetchers: Mapping[str, Callable[..., Any]] | None,
) -> bool:
    if provider_id == "codex":
        return True
    if _is_live_enabled():
        return True
    if fetchers is not None and (provider_id in fetchers or f"{provider_id}_live" in fetchers):
        return True
    return False


def _refresh_one(
    provider_id: str,
    label: str,
    now_dt: datetime,
    now_ts: float,
    ttl_seconds: float,
    fetchers: Mapping[str, Callable[..., Any]] | None,
    use_cache: bool = True,
) -> dict[str, Any]:
    lock = _provider_lock(provider_id)
    use_disk = (
        _is_provider_live_allowed(provider_id, fetchers)
        and (fetchers is None or bool(os.environ.get("HARNESS_BOARD_QUOTA_CACHE_FILE", "").strip()))
    )
    cache_path = _disk_cache_path() if use_disk else None
    with lock:
        if use_cache:
            with _CACHE_LOCK:
                slot = _PROVIDER_CACHE.get(provider_id)
                if slot is not None and now_ts < _safe_finite_float(slot.get("expires_at"), 0.0):
                    return _prune_cached_entry(slot["entry"], now_dt)
            disk_slot = _read_disk_slot(provider_id, cache_path)
            if disk_slot is not None and now_ts < _safe_finite_float(disk_slot.get("expires_at"), 0.0):
                with _CACHE_LOCK:
                    _PROVIDER_CACHE[provider_id] = copy.deepcopy(disk_slot)
                return _prune_cached_entry(disk_slot["entry"], now_dt)
        else:
            disk_slot = _read_disk_slot(provider_id, cache_path)
        entry, should_backoff = _run_provider_fetch(provider_id, label, now_dt, fetchers)
        with _CACHE_LOCK:
            prev = _PROVIDER_CACHE.get(provider_id) or disk_slot or {}
            prev_entry = prev.get("entry")
            if should_backoff:
                streak = _safe_nonneg_int(prev.get("error_streak"), 0) + 1
                delay = BACKOFF_SCHEDULE_SECONDS[min(streak - 1, len(BACKOFF_SCHEDULE_SECONDS) - 1)]
                expires_at = now_ts + delay
                backoff_until = expires_at
                if not entry.get("available") and isinstance(prev_entry, Mapping):
                    preserved = _preserve_stale_entry(prev_entry, entry, now_dt)
                    if preserved is not None:
                        entry = preserved
            else:
                streak = 0
                expires_at = now_ts + ttl_seconds
                backoff_until = 0.0
                if entry.get("expired") and not entry.get("available") and isinstance(prev_entry, Mapping):
                    preserved = _preserve_stale_entry(prev_entry, entry, now_dt)
                    if preserved is not None:
                        entry = preserved
            new_slot = {
                "entry": copy.deepcopy(entry),
                "expires_at": expires_at,
                "backoff_until": backoff_until,
                "error_streak": streak,
            }
            _PROVIDER_CACHE[provider_id] = new_slot
        _write_disk_slot(provider_id, new_slot, cache_path)
        return entry


def read_quota(
    now: datetime | float | int | None = None,
    use_cache: bool = True,
    fetchers: Mapping[str, Callable[..., Any]] | None = None,
    ttl_seconds: float = DEFAULT_TTL_SECONDS,
) -> dict[str, Any]:
    """3개 제공자(Claude, Gemini (AGY), Codex)의 현재 한도 요약을 반환한다."""
    now_dt = _coerce_now(now)
    now_iso = _iso_utc(now_dt)
    now_ts = now_dt.timestamp()

    if _is_disabled():
        return {
            "updated_at": now_iso,
            "providers": [
                _make_entry(
                    pid,
                    label,
                    available=False,
                    source="unavailable",
                    note="한도 조회 비활성화",
                    checked_at=now_iso,
                )
                for pid, label in PROVIDERS
            ],
        }

    results: dict[str, dict[str, Any]] = {}
    to_fetch: list[tuple[str, str]] = []

    if use_cache:
        with _CACHE_LOCK:
            for pid, label in PROVIDERS:
                slot = _PROVIDER_CACHE.get(pid)
                if slot is not None and now_ts < _safe_finite_float(slot.get("expires_at"), 0.0):
                    results[pid] = _prune_cached_entry(slot["entry"], now_dt)
                else:
                    to_fetch.append((pid, label))
    else:
        to_fetch = list(PROVIDERS)

    if len(to_fetch) == 1 or fetchers is not None:
        for pid, label in to_fetch:
            results[pid] = _refresh_one(pid, label, now_dt, now_ts, ttl_seconds, fetchers, use_cache=use_cache)
    elif len(to_fetch) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(to_fetch)) as pool:
            future_map = {
                pool.submit(_refresh_one, pid, label, now_dt, now_ts, ttl_seconds, fetchers, use_cache): pid
                for pid, label in to_fetch
            }
            for fut, pid in future_map.items():
                results[pid] = fut.result()

    ordered = [results[pid] for pid, _label in PROVIDERS]
    return {
        "updated_at": now_iso,
        "providers": ordered,
    }
