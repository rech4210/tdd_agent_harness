"""WO-H290 현황판 모델 토큰 한도(board_quota) 자가 점검 테스트.

외부 네트워크나 실제 CLI 호출 없이 모의 데이터와 임시 디렉터리로
Q01~Q08 계약을 검증한다.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

_HARNESS_DIR = str(Path(__file__).resolve().parents[2] / "harness")
_BOARD_DIR = str(Path(__file__).resolve().parents[2] / "board")
for _p in (_BOARD_DIR, _HARNESS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import board  # noqa: E402
import board_quota  # noqa: E402


class _QuotaMarkup(HTMLParser):
    """Read the actual mount, script references and rendered items, ignoring comments."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.header_ids: list[str] = []
        self.scripts: list[str] = []
        self.shapes: list[tuple] = []
        self.classes: list[set[str]] = []
        self.text: list[str] = []
        self.in_header = self.in_svg = False
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        if tag == "header":
            self.in_header = True
        if self.in_header and (elem_id := attr.get("id")):
            self.header_ids.append(elem_id)
        if tag == "script" and (src := attr.get("src")):
            if (attr.get("type") or "").strip().lower() in ("", "text/javascript", "application/javascript", "module"):
                self.scripts.append(src.strip())
        if tag == "svg":
            self.in_svg = True
        elif self.in_svg and tag in {"path", "circle", "rect", "polygon", "polyline", "ellipse", "line"}:
            self.shapes.append((tag, frozenset(attrs)))
        if classes := attr.get("class"):
            self.classes.append(set(classes.split()))

    def handle_endtag(self, tag: str) -> None:
        if tag == "header":
            self.in_header = False
        if tag == "svg":
            self.in_svg = False

    def handle_data(self, data: str) -> None:
        self.text.append(data)


class _TempEnv:
    def __init__(self, updates: dict[str, str | None]) -> None:
        self._updates = updates
        self._saved: dict[str, str | None] = {}

    def __enter__(self) -> None:
        for k, v in self._updates.items():
            self._saved[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def __exit__(self, *args: object) -> None:
        for k, old in self._saved.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old


@contextlib.contextmanager
def _isolated_home(
    td: str | Path,
    env: dict[str, str | None] | None = None,
) -> Iterator[Path]:
    home = Path(td)
    merged: dict[str, str | None] = {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "LOCALAPPDATA": str(home / "localappdata"),
        "HARNESS_BOARD_QUOTA_CACHE_FILE": "none",
    }
    if env:
        merged.update(env)
    with contextlib.ExitStack() as stack:
        stack.enter_context(_TempEnv(merged))
        stack.enter_context(mock.patch.object(Path, "home", return_value=home))
        stack.enter_context(mock.patch.object(board_quota, "_posix_mounted_user_dirs", return_value=[]))
        yield home


class BoardQuotaCases(unittest.TestCase):
    def setUp(self) -> None:
        board_quota.clear_cache()

    def tearDown(self) -> None:
        board_quota.clear_cache()

    def test_q01_agy_json_parsing(self) -> None:
        """Q01: AGY verified schema -> gemini-5h 12% used / 88% remaining, gemini-weekly 26% used / 74% remaining."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        sample_agy = {
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Claude",
                            "buckets": [
                                {
                                    "id": "claude-5h",
                                    "name": "5h",
                                    "window": "5h",
                                    "remaining_fraction": 0.5,
                                    "reset_time": "2026-12-28T08:00:00Z",
                                }
                            ],
                        },
                        {
                            "name": "Gemini",
                            "buckets": [
                                {
                                    "id": "gemini-5h",
                                    "name": "5h",
                                    "window": "5h",
                                    "remaining_fraction": 0.88,
                                    "reset_time": "2026-12-28T07:30:00Z",
                                },
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.74,
                                    "reset_time": "2027-01-03T00:00:00Z",
                                },
                            ],
                        },
                    ]
                },
            }
        }

        with tempfile.TemporaryDirectory() as td:
            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "CLAUDE_CONFIG_DIR": str(Path(td) / "claude"),
                "CODEX_HOME": str(Path(td) / "codex"),
            }
            with _isolated_home(td, env):
                res = board_quota.read_quota(
                    now=now,
                    use_cache=False,
                    fetchers={"agy_live": lambda _bin: (0, sample_agy)},
                )

        self.assertEqual([p["id"] for p in res["providers"]], ["claude", "agy", "codex"])
        agy = res["providers"][1]
        self.assertEqual(agy["label"], "Gemini (AGY)")
        self.assertTrue(agy["available"])
        self.assertEqual(agy["source"], "live")
        self.assertEqual(agy["used_pct"], 12.0)
        self.assertEqual(agy["remaining_pct"], 88.0)
        self.assertEqual(agy["window_label"], "5시간")
        self.assertEqual(agy["resets_at"], "2026-12-28T07:30:00Z")
        self.assertIsNotNone(agy["secondary"])
        self.assertEqual(agy["secondary"]["used_pct"], 26.0)
        self.assertEqual(agy["secondary"]["remaining_pct"], 74.0)
        self.assertEqual(agy["secondary"]["window_label"], "주간")
        self.assertEqual(agy["secondary"]["resets_at"], "2027-01-03T00:00:00Z")

    def test_q02_codex_rollout_tail_parsing(self) -> None:
        """Q02: Codex rollout JSONL tail parsing (primary 98.0%, window 10080 -> 주간, epoch -> ISO)."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        reset_dt = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
        reset_epoch = int(reset_dt.timestamp())

        with tempfile.TemporaryDirectory() as td:
            codex_home = Path(td) / "codex"
            sess_dir = codex_home / "sessions" / "2026" / "12" / "28"
            sess_dir.mkdir(parents=True)
            rollout = sess_dir / "rollout-2026-12-28T03-30-00.jsonl"
            lines = [
                json.dumps(
                    {
                        "type": "event_msg",
                        "timestamp": "2026-12-28T03:00:00Z",
                        "payload": {
                            "type": "token_count",
                            "info": {"total_token_usage": {"total_tokens": 12000}},
                            "rate_limits": {
                                "primary": {
                                    "used_percent": 50.0,
                                    "window_minutes": 10080,
                                    "resets_at": reset_epoch,
                                },
                                "secondary": None,
                                "plan_type": "plus",
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "event_msg",
                        "timestamp": "2026-12-28T03:45:00Z",
                        "payload": {
                            "type": "token_count",
                            "info": {"total_token_usage": {"total_tokens": 45600}},
                            "rate_limits": {
                                "primary": {
                                    "used_percent": 98.0,
                                    "window_minutes": 10080,
                                    "resets_at": reset_epoch,
                                },
                                "secondary": None,
                                "plan_type": "plus",
                            },
                        },
                    }
                ),
            ]
            rollout.write_text("\n".join(lines) + "\n", encoding="utf-8")

            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "CLAUDE_CONFIG_DIR": str(Path(td) / "claude"),
                "CODEX_HOME": str(codex_home),
            }
            with _isolated_home(td, env):
                res = board_quota.read_quota(
                    now=now,
                    use_cache=False,
                    fetchers={"agy_live": lambda _bin: (-1, None)},
                )

        codex = res["providers"][2]
        self.assertEqual(codex["id"], "codex")
        self.assertEqual(codex["label"], "Codex")
        self.assertTrue(codex["available"])
        self.assertEqual(codex["source"], "local_logs")
        self.assertEqual(codex["used_pct"], 98.0)
        self.assertEqual(codex["remaining_pct"], 2.0)
        self.assertEqual(codex["window_label"], "주간")
        self.assertEqual(codex["resets_at"], "2026-12-31T12:00:00Z")
        self.assertIsNone(codex["secondary"])
        self.assertEqual(codex["local_tokens"], 45600)
        self.assertIsNone(codex["note"])

    def test_q03_codex_past_resets_at(self) -> None:
        """Q03: Codex past resets_at -> used_pct=0.0, remaining_pct=100.0, reset note."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        past_epoch = int((now - timedelta(hours=2)).timestamp())

        with tempfile.TemporaryDirectory() as td:
            codex_home = Path(td) / "codex"
            sess_dir = codex_home / "sessions"
            sess_dir.mkdir(parents=True)
            rollout = sess_dir / "rollout-2026-12-27T20-00-00.jsonl"
            rollout.write_text(
                json.dumps(
                    {
                        "type": "event_msg",
                        "timestamp": "2026-12-27T23:50:00Z",
                        "payload": {
                            "type": "token_count",
                            "rate_limits": {
                                "primary": {
                                    "used_percent": 87.5,
                                    "window_minutes": 300,
                                    "resets_at": past_epoch,
                                },
                                "secondary": None,
                                "plan_type": "plus",
                            },
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "CLAUDE_CONFIG_DIR": str(Path(td) / "claude"),
                "CODEX_HOME": str(codex_home),
            }
            with _isolated_home(td, env):
                res = board_quota.read_quota(
                    now=now,
                    use_cache=False,
                    fetchers={"agy_live": lambda _bin: (-1, None)},
                )

        codex = res["providers"][2]
        self.assertTrue(codex["available"])
        self.assertEqual(codex["used_pct"], 0.0)
        self.assertEqual(codex["remaining_pct"], 100.0)
        self.assertEqual(codex["window_label"], "5시간")
        self.assertEqual(codex["note"], "초기화 시각 경과 · 다음 실행 시 갱신")

    def test_q04_claude_oauth_and_429_backoff_fallback(self) -> None:
        """Q04: Claude OAuth JSON parsing (five_hour & seven_day) + 429 triggers backoff and local JSONL fallback."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        claude_payload = {
            "five_hour": {"utilization": 42.5, "resets_at": "2026-12-28T07:00:00Z"},
            "seven_day": {"utilization": 19.0, "resets_at": "2027-01-02T00:00:00Z"},
        }

        with tempfile.TemporaryDirectory() as td:
            claude_dir = Path(td) / "claude"
            (claude_dir / "projects" / "proj-a").mkdir(parents=True)
            (claude_dir / ".credentials.json").write_text(
                json.dumps({"claudeAiOauth": {"accessToken": "dummy-claude-token"}}),
                encoding="utf-8",
            )
            log_path = claude_dir / "projects" / "proj-a" / "sess1.jsonl"
            log_lines = [
                json.dumps(
                    {
                        "timestamp": "2026-12-28T02:00:00Z",
                        "message": {
                            "id": "msg_1",
                            "usage": {"input_tokens": 1000, "output_tokens": 500},
                        },
                    }
                ),
                json.dumps(
                    {
                        "timestamp": "2026-12-28T03:30:00Z",
                        "message": {
                            "id": "msg_2",
                            "usage": {
                                "input_tokens": 2000,
                                "output_tokens": 700,
                                "cache_read_input_tokens": 300,
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "timestamp": "2026-12-27T10:00:00Z",
                        "message": {
                            "id": "msg_old",
                            "usage": {"input_tokens": 99999, "output_tokens": 1},
                        },
                    }
                ),
            ]
            log_path.write_text("\n".join(log_lines) + "\n", encoding="utf-8")

            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "CODEX_HOME": str(Path(td) / "codex"),
            }
            with _isolated_home(td, env):
                # 1) Live 200 parsing
                res_ok = board_quota.read_quota(
                    now=now,
                    use_cache=False,
                    fetchers={
                        "claude_live": lambda _tok: (200, claude_payload),
                        "agy_live": lambda _bin: (-1, None),
                    },
                )
                claude_ok = res_ok["providers"][0]
                self.assertTrue(claude_ok["available"])
                self.assertEqual(claude_ok["source"], "live")
                self.assertEqual(claude_ok["used_pct"], 42.5)
                self.assertEqual(claude_ok["remaining_pct"], 57.5)
                self.assertEqual(claude_ok["window_label"], "5시간")
                self.assertEqual(claude_ok["resets_at"], "2026-12-28T07:00:00Z")
                self.assertIsNotNone(claude_ok["secondary"])
                self.assertEqual(claude_ok["secondary"]["used_pct"], 19.0)
                self.assertEqual(claude_ok["secondary"]["remaining_pct"], 81.0)
                self.assertEqual(claude_ok["secondary"]["window_label"], "주간")

                # 2) 429 triggers backoff (120s -> 240s) + local JSONL fallback
                board_quota.clear_cache()
                calls = 0

                def fake_429(_tok: str) -> tuple[int, dict | None]:
                    nonlocal calls
                    calls += 1
                    return 429, None

                res_429 = board_quota.read_quota(
                    now=now,
                    use_cache=True,
                    fetchers={"claude_live": fake_429, "agy_live": lambda _bin: (-1, None)},
                )
                self.assertEqual(calls, 1)
                c1 = res_429["providers"][0]
                self.assertFalse(c1["available"])
                self.assertEqual(c1["source"], "local_logs")
                self.assertEqual(c1["local_tokens"], 4500)
                self.assertIn("429", c1["note"] or "")

                # At +100s (> 90s TTL, < 120s backoff): must NOT call live fetcher again
                board_quota.read_quota(
                    now=now + timedelta(seconds=100),
                    use_cache=True,
                    fetchers={"claude_live": fake_429, "agy_live": lambda _bin: (-1, None)},
                )
                self.assertEqual(calls, 1)

                # At +125s (> 120s backoff): retries and enters 240s backoff
                board_quota.read_quota(
                    now=now + timedelta(seconds=125),
                    use_cache=True,
                    fetchers={"claude_live": fake_429, "agy_live": lambda _bin: (-1, None)},
                )
                self.assertEqual(calls, 2)

                # At +125s + 200s (< 240s second backoff): still backed off
                board_quota.read_quota(
                    now=now + timedelta(seconds=325),
                    use_cache=True,
                    fetchers={"claude_live": fake_429, "agy_live": lambda _bin: (-1, None)},
                )
                self.assertEqual(calls, 2)

                # At +125s + 245s (> 240s second backoff): retries again
                board_quota.read_quota(
                    now=now + timedelta(seconds=370),
                    use_cache=True,
                    fetchers={"claude_live": fake_429, "agy_live": lambda _bin: (-1, None)},
                )
                self.assertEqual(calls, 3)

    def test_q05_zero_secret_leakage(self) -> None:
        """Q05: accessToken/refreshToken must never appear in read_quota() JSON dump or stderr."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        secret_access = "dummy-secret-access-token-do-not-leak-777"
        secret_refresh = "dummy-secret-refresh-token-do-not-leak-888"

        with tempfile.TemporaryDirectory() as td:
            claude_dir = Path(td) / "claude"
            claude_dir.mkdir(parents=True)
            (claude_dir / ".credentials.json").write_text(
                json.dumps(
                    {
                        "claudeAiOauth": {
                            "accessToken": secret_access,
                            "refreshToken": secret_refresh,
                        }
                    }
                ),
                encoding="utf-8",
            )

            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "CODEX_HOME": str(Path(td) / "codex"),
            }
            err_buf = io.StringIO()
            with _isolated_home(td, env), contextlib.redirect_stderr(err_buf):
                for status, payload in (
                    (200, {"five_hour": {"utilization": 10.0, "resets_at": "2026-12-28T08:00:00Z"}}),
                    (401, None),
                    (429, None),
                    (0, None),
                ):
                    res = board_quota.read_quota(
                        now=now,
                        use_cache=False,
                        fetchers={
                            "claude_live": lambda _tok, s=status, p=payload: (s, p),
                            "agy_live": lambda _bin: (-1, None),
                        },
                    )
                    dumped = json.dumps(res, ensure_ascii=False)
                    self.assertNotIn(secret_access, dumped)
                    self.assertNotIn(secret_refresh, dumped)
                    self.assertNotIn("claudeAiOauth", dumped)
                    self.assertNotIn("Bearer", dumped)

            stderr_text = err_buf.getvalue()
            self.assertNotIn(secret_access, stderr_text)
            self.assertNotIn(secret_refresh, stderr_text)

    def test_q06_cross_os_env_precedence_and_disable_stub(self) -> None:
        """Q06: CODEX_HOME / CLAUDE_CONFIG_DIR precedence and HARNESS_BOARD_QUOTA_DISABLE=1 stub."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            custom_claude = Path(td) / "custom_claude"
            custom_codex = Path(td) / "custom_codex"
            custom_claude.mkdir()
            custom_codex.mkdir()

            with _isolated_home(
                td,
                {
                    "CLAUDE_CONFIG_DIR": str(custom_claude),
                    "CODEX_HOME": str(custom_codex),
                    "HARNESS_BOARD_QUOTA_DISABLE": None,
                },
            ):
                self.assertEqual(board_quota._resolve_claude_dir(), custom_claude)
                self.assertEqual(board_quota._resolve_codex_dir(), custom_codex)

            called = False

            def should_not_run(_now: datetime) -> dict:
                nonlocal called
                called = True
                return {}

            with _isolated_home(td, {"HARNESS_BOARD_QUOTA_DISABLE": "1"}):
                stub = board_quota.read_quota(
                    now=now,
                    use_cache=False,
                    fetchers={"claude": should_not_run, "agy": should_not_run, "codex": should_not_run},
                )

            self.assertFalse(called)
            self.assertEqual([p["id"] for p in stub["providers"]], ["claude", "agy", "codex"])
            self.assertEqual([p["label"] for p in stub["providers"]], ["Claude", "Gemini (AGY)", "Codex"])
            for p in stub["providers"]:
                self.assertFalse(p["available"])
                self.assertEqual(p["source"], "unavailable")
                self.assertIsNone(p["used_pct"])

    def test_q07_board_http_server_quota_route(self) -> None:
        """Q07: BoardHTTPServer GET /quota.json returns 200 application/json with Cache-Control: no-store."""
        with tempfile.TemporaryDirectory() as td:
            srv = board.make_server(Path(td), host="127.0.0.1", port=0)
            port = srv.server_address[1]
            worker = threading.Thread(target=srv.serve_forever, daemon=True)
            worker.start()
            try:
                with _isolated_home(td, {"HARNESS_BOARD_QUOTA_DISABLE": "1"}):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("GET", "/quota.json", headers={"Host": f"127.0.0.1:{port}"})
                        resp = conn.getresponse()
                        body = resp.read()
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.getheader("Content-Type"), "application/json; charset=utf-8")
                        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
                        data = json.loads(body.decode("utf-8"))
                        self.assertIn("updated_at", data)
                        self.assertEqual([p["id"] for p in data["providers"]], ["claude", "agy", "codex"])
                    finally:
                        conn.close()

                # Also verify fail-safe when board_quota.read_quota raises
                with mock.patch.object(board.board_quota, "read_quota", side_effect=RuntimeError("boom")):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("GET", "/quota.json", headers={"Host": f"127.0.0.1:{port}"})
                        resp = conn.getresponse()
                        body = resp.read()
                        self.assertEqual(resp.status, 200)
                        data = json.loads(body.decode("utf-8"))
                        self.assertEqual(data["providers"], [])
                    finally:
                        conn.close()
            finally:
                srv.shutdown()
                srv.server_close()

    def test_q08_board_html_quota_bar_structure(self) -> None:
        """Q08: the quota bar is mounted once between the project name and clock."""
        markup = _QuotaMarkup((Path(_BOARD_DIR) / "board.html").read_text(encoding="utf-8"))
        slots = ["pj-s", "quota-bar", "clk"]
        self.assertEqual([key for key in markup.header_ids if key in slots], slots)

    def test_q09_claude_no_redirect_strips_auth_leak(self) -> None:
        """Q09: _NoRedirectHandler must reject redirects instead of forwarding Authorization."""
        handler = board_quota._NoRedirectHandler()
        self.assertIsNone(
            handler.redirect_request(
                object(),
                io.BytesIO(),
                302,
                "Found",
                {},
                "https://evil.example/collect",
            )
        )

    def test_q10_stale_value_preserved_and_single_flight(self) -> None:
        """Q10: transient 429 preserves last known good value and concurrent calls coalesce."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            claude_dir = Path(td) / "claude"
            claude_dir.mkdir(parents=True)
            (claude_dir / ".credentials.json").write_text(
                json.dumps({"claudeAiOauth": {"accessToken": "dummy-token"}}),
                encoding="utf-8",
            )
            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "CODEX_HOME": str(Path(td) / "codex"),
            }
            calls = 0
            lock = threading.Lock()

            def _slow_ok(_tok: str) -> tuple[int, dict]:
                nonlocal calls
                with lock:
                    calls += 1
                time.sleep(0.08)
                return 200, {"five_hour": {"utilization": 42.0, "resets_at": "2026-12-28T08:00:00Z"}}

            def _fail_429(_tok: str) -> tuple[int, None]:
                nonlocal calls
                with lock:
                    calls += 1
                return 429, None

            with _isolated_home(td, env):
                # 1) Concurrent calls coalesce into 1 upstream fetch
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                    futs = [
                        pool.submit(
                            board_quota.read_quota,
                            now=now,
                            use_cache=True,
                            fetchers={"claude_live": _slow_ok, "agy_live": lambda _bin: (-1, None)},
                        )
                        for _ in range(6)
                    ]
                    outs = [f.result() for f in futs]
                self.assertEqual(calls, 1)
                for out in outs:
                    c = {p["id"]: p for p in out["providers"]}["claude"]
                    self.assertTrue(c["available"])
                    self.assertEqual(c["used_pct"], 42.0)

                # 2) After TTL, transient 429 preserves 42.0% with "이전 값" note
                after_ttl = board_quota.read_quota(
                    now=now + timedelta(seconds=95),
                    use_cache=True,
                    fetchers={"claude_live": _fail_429, "agy_live": lambda _bin: (-1, None)},
                )
                c2 = {p["id"]: p for p in after_ttl["providers"]}["claude"]
                self.assertEqual(calls, 2)
                self.assertTrue(c2["available"])
                self.assertEqual(c2["used_pct"], 42.0)
                self.assertIn("이전 값", c2["note"] or "")

    def test_q11_codex_picks_newest_event_timestamp_not_mtime(self) -> None:
        """Q11: Codex selects rate_limits by event timestamp even if an older event file has newer mtime."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            codex_dir = Path(td) / "codex"
            sess_dir = codex_dir / "sessions" / "2026" / "12" / "28"
            sess_dir.mkdir(parents=True)
            f_old_ev = sess_dir / "rollout-old-event.jsonl"
            f_new_ev = sess_dir / "rollout-new-event.jsonl"

            reset_ts = int((now + timedelta(hours=3)).timestamp())
            f_new_ev.write_text(
                json.dumps({
                    "type": "event_msg",
                    "timestamp": "2026-12-28T03:55:00Z",
                    "payload": {
                        "type": "token_count",
                        "info": {"total_token_usage": {"input_tokens": 200, "output_tokens": 50}},
                        "rate_limits": {"primary": {"used_percent": 55.0, "window_minutes": 300, "resets_at": reset_ts}},
                    },
                }) + "\n",
                encoding="utf-8",
            )
            f_old_ev.write_text(
                json.dumps({
                    "type": "event_msg",
                    "timestamp": "2026-12-28T01:10:00Z",
                    "payload": {
                        "type": "token_count",
                        "info": {"total_token_usage": {"input_tokens": 100, "output_tokens": 20}},
                        "rate_limits": {"primary": {"used_percent": 99.0, "window_minutes": 300, "resets_at": reset_ts}},
                    },
                }) + "\n",
                encoding="utf-8",
            )
            # Make older event file have newer mtime
            ts_new = now.timestamp()
            os.utime(f_new_ev, (ts_new - 300, ts_new - 300))
            os.utime(f_old_ev, (ts_new - 10, ts_new - 10))

            with _isolated_home(td, {"HARNESS_BOARD_QUOTA_DISABLE": None, "CODEX_HOME": str(codex_dir)}):
                res = board_quota.read_quota(now=now, use_cache=False, fetchers={"claude_live": lambda _t: (0, None), "agy_live": lambda _b: (-1, None)})
            cx = {p["id"]: p for p in res["providers"]}["codex"]
            self.assertTrue(cx["available"])
            self.assertEqual(cx["used_pct"], 55.0)

    def test_q12_quota_bar_remaining_battery_semantics(self) -> None:
        """Q12/Q13: remaining battery gauge + low-battery container border + dual-layer weekly overlay."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        quota_js = (Path(_BOARD_DIR) / "board_quota.js").read_text(encoding="utf-8")
        driver = r"""
const nodes = new Map();
function makeEl() {
  const attrs = {};
  const qbar = { className: 'q-bar' };
  const fill = { style: {}, className: '' };
  const wk = { style: {}, className: '', hidden: true };
  const num = { textContent: '', className: 'q-num' };
  const tip = { style: {}, innerHTML: '', _h: '', getBoundingClientRect: () => ({ left: 100, right: 260, width: 160 }) };
  return {
    attrs, qbar, fill, wk, num, tip,
    dataset: {},
    style: {},
    setAttribute(k, v) { attrs[k] = v; },
    getAttribute(k) { return attrs[k]; },
    addEventListener() {},
    querySelector(sel) {
      if (sel === '.q-bar') return qbar;
      if (sel === '.q-fill') return fill;
      if (sel === '.q-fill-wk') return wk;
      if (sel === '.q-num') return num;
      if (sel === '.q-tip') return tip;
      return null;
    },
  };
}
const bar = { appendChild(el) { nodes.set(el.dataset.provider, el); } };
const $ = id => id === 'quota-bar' ? bar : null;
const E = s => String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
const document = { createElement: makeEl, documentElement: { clientWidth: 1200 } };
const innerWidth = 1200;
const cases = [
  { id: 'c1', label: 'Claude', available: true, source: 'live', used_pct: 0, remaining_pct: 100, window_label: '5시간', secondary: { used_pct: 30, remaining_pct: 70, window_label: '주간' } },
  { id: 'c2', label: 'AGY', available: true, source: 'live', used_pct: 75, remaining_pct: 25, window_label: '5시간', secondary: { used_pct: 30, remaining_pct: 70, window_label: '주간' } },
  { id: 'c3', label: 'Claude', available: true, source: 'live', used_pct: 3, remaining_pct: 97, window_label: '5시간', secondary: { used_pct: 100, remaining_pct: 0, window_label: '주간' } },
  { id: 'c4', label: 'AGY', available: true, source: 'live', used_pct: 98, remaining_pct: 2, window_label: '5시간', secondary: { used_pct: 50, remaining_pct: 50, window_label: '주간' } },
  { id: 'c5', label: 'Codex', available: true, source: 'local_logs', used_pct: 98, remaining_pct: 2, window_label: '주간' },
  { id: 'c6', label: 'Claude', available: false, source: 'unavailable' },
  { id: 'c7', label: 'Claude', available: false, source: 'unavailable', expired: true, note: '토큰 만료 · Claude Code 실행 시 갱신' },
  { id: 'c8', label: 'Claude', available: true, source: 'live', expired: true, used_pct: 57, remaining_pct: 43, window_label: '5시간', secondary: { used_pct: 19, remaining_pct: 81, window_label: '주간' }, note: '이전 값 · 토큰 만료' },
];
const calls = [], timers = [];
async function fetch(url, opts) {
  calls.push([url, opts.cache]);
  return { ok: true, json: async () => ({ providers: cases }) };
}
function setTimeout(fn, ms) { timers.push(ms); }
""" + quota_js + r"""
setImmediate(() => {
  const assert = require('assert');
  assert.deepStrictEqual([...nodes.keys()].slice(0,3), ['claude','agy','codex']);
  assert.deepStrictEqual(calls, [['/quota.json', 'no-store']]);
  assert.deepStrictEqual(timers, [60000]);
  const icons = ['claude','agy','codex'].map(id => nodes.get(id).innerHTML);
  const out = {};
  for (const c of cases) {
    const el = nodes.get(c.id);
    out[c.id] = {
      barCls: el.qbar.className,
      width: el.fill.style.width,
      cls: el.fill.className,
      wkHidden: el.wk.hidden,
      wkWidth: el.wk.style.width,
      wkCls: el.wk.className,
      num: el.num.textContent,
      numCls: el.num.className,
      aria: el.getAttribute('aria-label'),
      tip: el.tip.innerHTML,
    };
  }
  console.log(JSON.stringify({ out, icons }));
});
"""
        proc = subprocess.run([node, "-"], input=driver, capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(proc.returncode, 0, f"node failed: {proc.stderr}\n{proc.stdout}")
        payload = json.loads(proc.stdout)
        icons = [tuple(_QuotaMarkup(item).shapes) for item in payload["icons"]]
        self.assertTrue(all(icons))
        self.assertEqual(len(set(icons)), 3)

        res = payload["out"]
        states = {"q-hot", "q-warn", "q-muted", "q-exp", "q-exp-txt",
                  "q-wk-dim", "q-wk-top", "q-wk-warn", "q-wk-hot"}

        def check_classes(raw: str, expected: str) -> None:
            names, want = set(raw.split()), set(expected.split())
            self.assertLessEqual(want, names)
            self.assertEqual(names & states, want & states)

        def percent(value: str) -> float:
            self.assertTrue(value.strip().endswith("%"), value)
            return float(value.strip()[:-1])

        # The lower of both windows drives the warning. Only the primary drives its own width.
        for key, remaining, weekly, bar, fill, overlay in (
            ("c1", 100, 70, "q-bar", "q-fill", "q-fill-wk q-wk-top"),
            ("c2", 25, 70, "q-bar q-warn", "q-fill q-warn", "q-fill-wk q-wk-dim"),
            ("c3", 97, 0, "q-bar q-hot", "q-fill q-muted", "q-fill-wk q-wk-hot q-wk-top"),
            ("c4", 2, 50, "q-bar q-hot", "q-fill q-hot", "q-fill-wk q-wk-dim"),
            ("c5", 2, None, "q-bar q-hot", "q-fill q-hot", None),
        ):
            with self.subTest(provider=key):
                item = res[key]
                check_classes(item["barCls"], bar)
                check_classes(item["cls"], fill)
                self.assertEqual(percent(item["width"]), remaining)
                self.assertEqual(percent(item["num"]), remaining)
                self.assertEqual(item["wkHidden"], weekly is None)
                if weekly is not None:
                    self.assertEqual(percent(item["wkWidth"]), weekly)
                    check_classes(item["wkCls"], overlay)

        # Keep labels paired with their values so swapped percentages cannot pass.
        tip = " ".join(_QuotaMarkup(res["c1"]["tip"]).text)
        self.assertRegex(tip, r"남음\D*100(?:\.0+)?\s*%")
        self.assertRegex(tip, r"사용\D*0(?:\.0+)?\s*%")
        self.assertRegex(res["c1"]["aria"], r"주간\D*70(?:\.0+)?\s*%")
        missing, expired, cached = res["c6"], res["c7"], res["c8"]
        check_classes(missing["barCls"], "q-bar")
        self.assertTrue(missing["wkHidden"])
        self.assertTrue(missing["num"].strip())
        self.assertNotIn("%", missing["num"])
        for item in (expired, cached):
            check_classes(item["barCls"], "q-bar q-exp")
            check_classes(item["numCls"], "q-num q-exp-txt")
            self.assertIn("만료", item["aria"])
            tooltip = _QuotaMarkup(item["tip"])
            self.assertIn("만료", " ".join(tooltip.text))
            self.assertTrue(any({"q-chip", "exp"} <= names for names in tooltip.classes))
        self.assertTrue(expired["wkHidden"])
        self.assertNotIn("%", expired["num"])
        self.assertIn("만료", expired["num"])
        self.assertFalse(cached["wkHidden"])
        self.assertEqual(percent(cached["wkWidth"]), 81)
        self.assertEqual(percent(cached["width"]), 43)
        self.assertRegex(cached["num"], r"(?<![\d.])43(?:\.0+)?\s*%")
        self.assertTrue("!" in cached["num"] or "만료" in cached["num"])

    def test_q13_live_quota_opt_in_default_and_cli_flag(self) -> None:
        """Q13: without HARNESS_BOARD_QUOTA_LIVE=1, Claude skips creds/HTTP and AGY skips CLI; Codex local still works."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            claude_dir = Path(td) / "claude"
            claude_dir.mkdir()
            (claude_dir / ".credentials.json").write_text(
                json.dumps({"claudeAiOauth": {"accessToken": "dummy-never-read"}}),
                encoding="utf-8",
            )
            codex_dir = Path(td) / "codex"
            sess_dir = codex_dir / "sessions" / "2026" / "12" / "28"
            sess_dir.mkdir(parents=True)
            reset_ts = int((now + timedelta(hours=3)).timestamp())
            (sess_dir / "rollout-local.jsonl").write_text(
                json.dumps({
                    "type": "event_msg",
                    "timestamp": "2026-12-28T03:50:00Z",
                    "payload": {
                        "type": "token_count",
                        "rate_limits": {"primary": {"used_percent": 30.0, "window_minutes": 300, "resets_at": reset_ts}},
                    },
                }) + "\n",
                encoding="utf-8",
            )
            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "HARNESS_BOARD_QUOTA_LIVE": None,
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "CODEX_HOME": str(codex_dir),
            }
            with (
                _isolated_home(td, env),
                mock.patch.object(board_quota, "_read_claude_token_state", side_effect=AssertionError("must not read creds")),
                mock.patch.object(board_quota, "_read_claude_token", side_effect=AssertionError("must not read creds")),
                mock.patch.object(board_quota, "_http_get_claude_usage", side_effect=AssertionError("must not call HTTP")),
                mock.patch.object(board_quota, "_run_agy_usage", side_effect=AssertionError("must not spawn agy")),
            ):
                res = board_quota.read_quota(now=now, use_cache=False)

            by_id = {p["id"]: p for p in res["providers"]}
            self.assertFalse(by_id["claude"]["available"])
            self.assertIn("--live-quota", by_id["claude"]["note"] or "")
            self.assertFalse(by_id["agy"]["available"])
            self.assertIn("--live-quota", by_id["agy"]["note"] or "")
            self.assertTrue(by_id["codex"]["available"])
            self.assertEqual(by_id["codex"]["source"], "local_logs")
            self.assertEqual(by_id["codex"]["used_pct"], 30.0)

        # Already-running board warns when --live-quota is requested
        buf = io.StringIO()
        with (
            mock.patch.object(board, "_open_or_join", return_value=(None, 4747)),
            contextlib.redirect_stdout(buf),
        ):
            rc = board.serve(Path(_HARNESS_DIR).parent, open_browser=False, requested_live_quota=True)
        self.assertEqual(rc, 0)
        self.assertIn("적용되지 않습니다", buf.getvalue())

    def test_q15_claude_expired_precheck_skips_http(self) -> None:
        """Q15: expired expiresAt in .credentials.json must NOT call HTTP and sets expired=True."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        past_ms = int((now - timedelta(hours=2)).timestamp() * 1000)
        secret_tok = "dummy-expired-token-never-send"
        with tempfile.TemporaryDirectory() as td:
            claude_dir = Path(td) / "claude"
            claude_dir.mkdir()
            (claude_dir / ".credentials.json").write_text(
                json.dumps({"claudeAiOauth": {"accessToken": secret_tok, "expiresAt": past_ms}}),
                encoding="utf-8",
            )
            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "HARNESS_BOARD_QUOTA_LIVE": "1",
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "CODEX_HOME": str(Path(td) / "codex"),
            }
            with (
                _isolated_home(td, env),
                mock.patch.object(board_quota, "_http_get_claude_usage", side_effect=AssertionError("must not call HTTP")),
            ):
                res = board_quota.read_quota(now=now, use_cache=False, fetchers={"agy_live": lambda _b: (-1, None)})
            claude = {p["id"]: p for p in res["providers"]}["claude"]
            self.assertFalse(claude["available"])
            self.assertTrue(claude["expired"])
            self.assertIn("토큰 만료", claude["note"] or "")
            self.assertNotIn(secret_tok, json.dumps(res, ensure_ascii=False))

    def test_q16_shared_disk_cache_coalesces_and_preserves_stale_on_expiry(self) -> None:
        """Q16: disk cache shares entries across restarts, never leaks secrets, and keeps stale values on expiry."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        secret_tok = "dummy-secret-token-for-disk-cache"
        with tempfile.TemporaryDirectory() as td:
            claude_dir = Path(td) / "claude"
            claude_dir.mkdir()
            cache_file = Path(td) / "shared_quota_cache.json"
            future_ms = int((now + timedelta(hours=3)).timestamp() * 1000)
            (claude_dir / ".credentials.json").write_text(
                json.dumps({"claudeAiOauth": {"accessToken": secret_tok, "expiresAt": future_ms}}),
                encoding="utf-8",
            )
            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "CODEX_HOME": str(Path(td) / "codex"),
                "HARNESS_BOARD_QUOTA_CACHE_FILE": str(cache_file),
            }
            calls = 0

            def ok_fetch(_tok: str) -> tuple[int, dict]:
                nonlocal calls
                calls += 1
                return 200, {
                    "five_hour": {"utilization": 42.5, "resets_at": "2026-12-28T07:00:00Z"},
                    "seven_day": {"utilization": 19.0, "resets_at": "2027-01-02T00:00:00Z"},
                }

            with _isolated_home(td, env):
                r1 = board_quota.read_quota(now=now, use_cache=True, fetchers={"claude_live": ok_fetch, "agy_live": lambda _b: (-1, None)})
                self.assertEqual(calls, 1)
                claude_cache = cache_file.with_name(f"{cache_file.stem}_claude{cache_file.suffix}")
                self.assertTrue(claude_cache.is_file())
                if os.name == "posix":
                    self.assertEqual(os.stat(claude_cache).st_mode & 0o777, 0o600)
                raw_cache = claude_cache.read_text(encoding="utf-8")
                self.assertNotIn(secret_tok, raw_cache)
                self.assertNotIn("accessToken", raw_cache)

                # Verify sanitizer strips extra secret keys from disk writes
                board_quota._write_disk_slot(
                    "claude",
                    {
                        "entry": {
                            **{p["id"]: p for p in r1["providers"]}["claude"],
                            "accessToken": secret_tok,
                            "refreshToken": "leak-refresh",
                        },
                        "expires_at": now.timestamp() + 90.0,
                        "backoff_until": 0.0,
                        "error_streak": 0,
                    },
                    cache_file,
                )
                raw_sanitized = claude_cache.read_text(encoding="utf-8")
                self.assertNotIn(secret_tok, raw_sanitized)
                self.assertNotIn("refreshToken", raw_sanitized)

                # Simulate second server process: wipe memory cache and call within TTL
                board_quota.clear_cache()
                r2 = board_quota.read_quota(now=now + timedelta(seconds=30), use_cache=True, fetchers={"claude_live": ok_fetch, "agy_live": lambda _b: (-1, None)})
                self.assertEqual(calls, 1)
                c2 = {p["id"]: p for p in r2["providers"]}["claude"]
                self.assertEqual(c2["remaining_pct"], 57.5)
                self.assertEqual(c2["secondary"]["remaining_pct"], 81.0)

                # Simulate expired token after TTL + restart while 5h window still valid -> preserves stale values with expired=True
                board_quota.clear_cache()
                past_ms = int((now + timedelta(minutes=1)).timestamp() * 1000)
                (claude_dir / ".credentials.json").write_text(
                    json.dumps({"claudeAiOauth": {"accessToken": secret_tok, "expiresAt": past_ms}}),
                    encoding="utf-8",
                )
                r3 = board_quota.read_quota(now=now + timedelta(seconds=200), use_cache=True, fetchers={"claude_live": ok_fetch, "agy_live": lambda _b: (-1, None)})
                self.assertEqual(calls, 1)
                c3 = {p["id"]: p for p in r3["providers"]}["claude"]
                self.assertTrue(c3["available"])
                self.assertTrue(c3["expired"])
                self.assertEqual(c3["remaining_pct"], 57.5)
                self.assertEqual(c3["secondary"]["remaining_pct"], 81.0)
                self.assertIn("이전 값", c3["note"] or "")
                self.assertIn("토큰 만료", c3["note"] or "")

    def test_q17_stale_reset_window_pruned_and_resilience(self) -> None:
        """Q17: elapsed reset windows dropped on expiry/429, 401 sets expired, corrupt numbers safe, per-provider writes race-free."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            claude_dir = Path(td) / "claude"
            claude_dir.mkdir()
            cache_file = Path(td) / "quota.json"
            future_ms = int((now + timedelta(hours=3)).timestamp() * 1000)
            (claude_dir / ".credentials.json").write_text(
                json.dumps({"claudeAiOauth": {"accessToken": "tok-q17", "expiresAt": future_ms}}),
                encoding="utf-8",
            )
            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "CODEX_HOME": str(Path(td) / "codex"),
                "HARNESS_BOARD_QUOTA_CACHE_FILE": str(cache_file),
            }

            def ok_fetch(_tok: str) -> tuple[int, dict]:
                return 200, {
                    "five_hour": {"utilization": 95.0, "resets_at": "2026-12-28T04:40:00Z"},
                    "seven_day": {"utilization": 19.0, "resets_at": "2027-01-02T00:00:00Z"},
                }

            with _isolated_home(td, env):
                board_quota.read_quota(now=now, use_cache=True, fetchers={"claude_live": ok_fetch, "agy_live": lambda _b: (-1, None)})

                # Scenario A: 10h later, token expired -> 5h reset elapsed (must NOT show 5%!), weekly still valid
                board_quota.clear_cache()
                r_a = board_quota.read_quota(
                    now=now + timedelta(hours=10),
                    use_cache=True,
                    fetchers={"claude_live": ok_fetch, "agy_live": lambda _b: (-1, None)},
                )
                c_a = {p["id"]: p for p in r_a["providers"]}["claude"]
                self.assertFalse(c_a["available"])
                self.assertTrue(c_a["expired"])
                self.assertIsNone(c_a["used_pct"])
                self.assertIsNone(c_a["remaining_pct"])
                self.assertEqual(c_a["secondary"]["remaining_pct"], 81.0)

                # Scenario B: 9 days later, fresh process -> both 5h and weekly elapsed
                board_quota.clear_cache()
                r_b = board_quota.read_quota(
                    now=now + timedelta(days=9),
                    use_cache=True,
                    fetchers={"claude_live": ok_fetch, "agy_live": lambda _b: (-1, None)},
                )
                c_b = {p["id"]: p for p in r_b["providers"]}["claude"]
                self.assertFalse(c_b["available"])
                self.assertTrue(c_b["expired"])
                self.assertIsNone(c_b["secondary"])

                # Scenario C: 429 backoff after 5h reset elapsed -> drops stale 5h value
                board_quota.clear_cache()
                (claude_dir / ".credentials.json").write_text(
                    json.dumps({"claudeAiOauth": {"accessToken": "tok-q17", "expiresAt": int((now + timedelta(days=2)).timestamp() * 1000)}}),
                    encoding="utf-8",
                )
                board_quota.read_quota(now=now, use_cache=False, fetchers={"claude_live": ok_fetch, "agy_live": lambda _b: (-1, None)})
                r_c = board_quota.read_quota(
                    now=now + timedelta(hours=2),
                    use_cache=True,
                    fetchers={"claude_live": lambda _t: (429, None), "agy_live": lambda _b: (-1, None)},
                )
                c_c = {p["id"]: p for p in r_c["providers"]}["claude"]
                self.assertFalse(c_c["available"])
                self.assertIsNone(c_c["remaining_pct"])
                self.assertEqual(c_c["secondary"]["remaining_pct"], 81.0)

                # Scenario D: HTTP 401 sets expired=True
                board_quota.clear_cache()
                r_d = board_quota.read_quota(
                    now=now + timedelta(hours=3),
                    use_cache=False,
                    fetchers={"claude_live": lambda _t: (401, None), "agy_live": lambda _b: (-1, None)},
                )
                c_d = {p["id"]: p for p in r_d["providers"]}["claude"]
                self.assertFalse(c_d["available"])
                self.assertTrue(c_d["expired"])

                # Scenario E: corrupt disk cache numbers (string expires_at, Infinity error_streak) never crash
                claude_cache = cache_file.with_name(f"{cache_file.stem}_claude{cache_file.suffix}")
                claude_cache.write_text(
                    '{"version":1,"slot":{"entry":{"id":"claude","label":"Claude","available":true,"used_pct":10,"remaining_pct":90},"expires_at":"bad","backoff_until":"NaN","error_streak":Infinity}}',
                    encoding="utf-8",
                )
                board_quota.clear_cache()
                r_e = board_quota.read_quota(
                    now=now + timedelta(hours=4),
                    use_cache=True,
                    fetchers={"claude_live": lambda _t: (401, None), "agy_live": lambda _b: (-1, None)},
                )
                self.assertEqual([p["id"] for p in r_e["providers"]], ["claude", "agy", "codex"])

                # Scenario F: concurrent 3-provider writes to empty cache keep all 3 slot files intact
                for pid in ("claude", "agy", "codex"):
                    p = cache_file.with_name(f"{cache_file.stem}_{pid}{cache_file.suffix}")
                    if p.exists():
                        p.unlink()

                def _write_one(pid: str) -> None:
                    board_quota._write_disk_slot(
                        pid,
                        {"entry": {"id": pid, "label": pid, "available": False}, "expires_at": now.timestamp() + 60, "backoff_until": 0.0, "error_streak": 0},
                        cache_file,
                    )

                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                    list(pool.map(_write_one, ("claude", "agy", "codex")))
                for pid in ("claude", "agy", "codex"):
                    p = cache_file.with_name(f"{cache_file.stem}_{pid}{cache_file.suffix}")
                    self.assertTrue(p.is_file(), f"missing per-provider cache file for {pid}")
                    self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["slot"]["entry"]["id"], pid)

    def test_q18_codex_cache_no_oscillation_and_mid_ttl_prune(self) -> None:
        """Q18: Codex stays 100% across repeated cached reads; Claude prunes mid-TTL and keeps valid weekly across TTLs."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            codex_dir = Path(td) / "codex"
            sess_dir = codex_dir / "sessions"
            sess_dir.mkdir(parents=True)
            past_epoch = int((now - timedelta(hours=1)).timestamp())
            (sess_dir / "rollout-2026-12-28T00-00-00.jsonl").write_text(
                json.dumps({
                    "type": "event_msg",
                    "timestamp": "2026-12-28T02:00:00Z",
                    "payload": {
                        "type": "token_count",
                        "rate_limits": {
                            "primary": {"used_percent": 72.0, "window_minutes": 300, "resets_at": past_epoch},
                            "secondary": {"used_percent": 15.0, "window_minutes": 10080, "resets_at": int((now + timedelta(days=3)).timestamp())},
                        },
                    },
                }) + "\n",
                encoding="utf-8",
            )
            claude_dir = Path(td) / "claude"
            claude_dir.mkdir()
            cache_file = Path(td) / "quota.json"
            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "CODEX_HOME": str(codex_dir),
                "HARNESS_BOARD_QUOTA_CACHE_FILE": str(cache_file),
            }

            with _isolated_home(td, env):
                # 1) Codex repeated reads at 0, 60, 120, 180, 240s with 90s TTL -> never oscillates to None
                for offset in (0, 60, 120, 180, 240):
                    r = board_quota.read_quota(
                        now=now + timedelta(seconds=offset),
                        use_cache=True,
                        ttl_seconds=90.0,
                        fetchers={"claude_live": lambda _t: (0, None), "agy_live": lambda _b: (-1, None)},
                    )
                    cx = {p["id"]: p for p in r["providers"]}["codex"]
                    self.assertTrue(cx["available"], f"codex dropped at offset={offset}s: {cx}")
                    self.assertEqual(cx["used_pct"], 0.0, f"offset={offset}s")
                    self.assertEqual(cx["remaining_pct"], 100.0, f"offset={offset}s")
                    self.assertEqual(cx["secondary"]["remaining_pct"], 85.0, f"offset={offset}s")

                # 2) Claude mid-TTL reset crossing (resets_at = now + 30s, ttl = 90s)
                board_quota.clear_cache()
                claude_slot = cache_file.with_name(f"{cache_file.stem}_claude{cache_file.suffix}")
                if claude_slot.exists():
                    claude_slot.unlink()
                (claude_dir / ".credentials.json").write_text(
                    json.dumps({"claudeAiOauth": {"accessToken": "tok-q18", "expiresAt": int((now + timedelta(hours=3)).timestamp() * 1000)}}),
                    encoding="utf-8",
                )
                calls = 0

                def _short_window(_tok: str) -> tuple[int, dict]:
                    nonlocal calls
                    calls += 1
                    return 200, {
                        "five_hour": {"utilization": 88.0, "resets_at": "2026-12-28T04:00:30Z"},
                        "seven_day": {"utilization": 19.0, "resets_at": "2027-01-02T00:00:00Z"},
                    }

                r0 = board_quota.read_quota(now=now, use_cache=True, ttl_seconds=90.0, fetchers={"claude_live": _short_window, "agy_live": lambda _b: (-1, None)})
                self.assertEqual(calls, 1)
                self.assertEqual({p["id"]: p for p in r0["providers"]}["claude"]["remaining_pct"], 12.0)

                r60 = board_quota.read_quota(now=now + timedelta(seconds=60), use_cache=True, ttl_seconds=90.0, fetchers={"claude_live": _short_window, "agy_live": lambda _b: (-1, None)})
                self.assertEqual(calls, 1, "must still hit cache inside TTL")
                c60 = {p["id"]: p for p in r60["providers"]}["claude"]
                self.assertFalse(c60["available"])
                self.assertIsNone(c60["remaining_pct"])
                self.assertEqual(c60["secondary"]["remaining_pct"], 81.0)

                # 3) Claude valid weekly secondary persists across multiple TTL cycles after token expiry
                (claude_dir / ".credentials.json").write_text(
                    json.dumps({"claudeAiOauth": {"accessToken": "tok-q18", "expiresAt": int((now + timedelta(hours=1)).timestamp() * 1000)}}),
                    encoding="utf-8",
                )
                for hrs, mins in ((10, 0), (10, 3), (10, 6)):
                    rr = board_quota.read_quota(
                        now=now + timedelta(hours=hrs, minutes=mins),
                        use_cache=True,
                        ttl_seconds=90.0,
                        fetchers={"claude_live": _short_window, "agy_live": lambda _b: (-1, None)},
                    )
                    cc = {p["id"]: p for p in rr["providers"]}["claude"]
                    self.assertFalse(cc["available"], f"at {hrs}h{mins}m")
                    self.assertTrue(cc["expired"], f"at {hrs}h{mins}m")
                    self.assertEqual(cc["secondary"]["remaining_pct"], 81.0, f"weekly lost at {hrs}h{mins}m")

    def test_q19_off_mode_disk_cache_isolation_and_claude_local_logs_prune(self) -> None:
        """Q19: off-mode neither reads nor overwrites Claude/AGY live disk cache; expired Claude local_logs drops elapsed weekly."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            claude_dir = Path(td) / "claude"
            claude_dir.mkdir()
            codex_dir = Path(td) / "codex"
            codex_dir.mkdir()
            cache_file = Path(td) / "quota.json"

            live_expires = now.timestamp() + 120.0
            for pid, rem in (("claude", 64.0), ("agy", 78.0)):
                board_quota._write_disk_slot(
                    pid,
                    {
                        "entry": board_quota._make_entry(
                            pid,
                            "Claude" if pid == "claude" else "Gemini (AGY)",
                            available=True,
                            source="live",
                            used_pct=100.0 - rem,
                            remaining_pct=rem,
                            window_label="5시간",
                            resets_at="2026-12-28T09:00:00Z",
                            checked_at="2026-12-28T04:00:00Z",
                        ),
                        "expires_at": live_expires,
                        "backoff_until": 0.0,
                        "error_streak": 0,
                    },
                    cache_file,
                )

            env = {
                "HARNESS_BOARD_QUOTA_DISABLE": None,
                "HARNESS_BOARD_QUOTA_LIVE": None,
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "CODEX_HOME": str(codex_dir),
                "HARNESS_BOARD_QUOTA_CACHE_FILE": str(cache_file),
            }
            with _isolated_home(td, env):
                # Inside TTL and after TTL: off-mode must neither expose nor overwrite live cache
                for offset in (10, 300):
                    board_quota.clear_cache()
                    res = board_quota.read_quota(now=now + timedelta(seconds=offset), use_cache=True)
                    by_id = {p["id"]: p for p in res["providers"]}
                    for pid, expected_rem in (("claude", 64.0), ("agy", 78.0)):
                        self.assertFalse(by_id[pid]["available"], f"{pid} leaked live cache at {offset}s")
                        self.assertIn("--live-quota", by_id[pid]["note"] or "")
                        slot = board_quota._read_disk_slot(pid, cache_file)
                        self.assertIsNotNone(slot)
                        self.assertTrue(slot["entry"]["available"], f"{pid} live cache clobbered at {offset}s")
                        self.assertEqual(slot["entry"]["remaining_pct"], expected_rem)
                        self.assertEqual(slot["expires_at"], live_expires)

        # Expired Claude entry with source="local_logs" must NOT be treated as Codex when weekly resets mid-TTL
        claude_local = board_quota._make_entry(
            "claude",
            "Claude",
            available=False,
            source="local_logs",
            expired=True,
            secondary={
                "used_pct": 40.0,
                "remaining_pct": 60.0,
                "window_label": "주간",
                "resets_at": "2026-12-28T03:00:00Z",
            },
            note="주간 이전 값 유지 · 토큰 만료",
            checked_at="2026-12-28T02:00:00Z",
        )
        pruned = board_quota._prune_cached_entry(claude_local, now)
        self.assertIsNone(pruned["secondary"])

    def test_q20_board_quota_js_route_and_wiring(self) -> None:
        """Q20: the page loads the served quota script and unrelated paths stay closed."""
        with tempfile.TemporaryDirectory() as td:
            srv = board.make_server(Path(td), host="127.0.0.1", port=0)
            port = srv.server_address[1]
            worker = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
            worker.start()

            def request(path: str, method: str = "GET", host: str | None = None):
                with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    conn.request(method, path, headers={"Host": host or f"127.0.0.1:{port}"})
                    resp = conn.getresponse()
                    return resp.status, resp.headers, resp.read()

            try:
                status, headers, page = request("/")
                self.assertEqual(status, 200)
                directives = {}
                for part in headers["Content-Security-Policy"].lower().split(";"):
                    if tokens := part.split():
                        directives.setdefault(tokens[0], set(tokens[1:]))
                sources = directives.get("script-src-elem", directives.get("script-src", directives.get("default-src", set())))
                self.assertIn("'self'", sources)
                self.assertLessEqual(sources, {"'self'", "'unsafe-inline'"})
                base = f"http://127.0.0.1:{port}/"
                doc = _QuotaMarkup(page.decode("utf-8"))
                targets = [urllib.parse.urlsplit(urllib.parse.urljoin(base, src)) for src in doc.scripts]
                quota = [url for url in targets if url.path == "/board_quota.js"]
                self.assertEqual(len(quota), 1, doc.scripts)
                url = quota[0]
                self.assertEqual((url.scheme, url.netloc), ("http", f"127.0.0.1:{port}"))
                code, headers, content = request(url.path + ("?" + url.query if url.query else ""))
                self.assertEqual(code, 200)
                self.assertIn(headers.get_content_type(), ("application/javascript", "text/javascript"))
                self.assertEqual(headers.get_content_charset(), "utf-8")
                self.assertIn("no-store", {token.strip().lower() for token in headers["Cache-Control"].split(",")})
                self.assertEqual(headers["X-Content-Type-Options"].strip().lower(), "nosniff")
                self.assertEqual(content, (Path(_BOARD_DIR) / "board_quota.js").read_bytes())
                for path in ("/board_quota.py", "/board_quota.js/extra", "/../board_quota.js"):
                    self.assertEqual(request(path)[0], 404, path)
                self.assertEqual(request("/board_quota.js", "POST")[0], 405)
                self.assertEqual(request("/board_quota.js", host="evil.example")[0], 403)
            finally:
                srv.shutdown()
                srv.server_close()
                worker.join()


    def test_q21_agy_timeout_and_codex_tail_expansion(self) -> None:
        """Q21: AGY CLI timeout covers Windows cold start, and Codex expands tail 4 MiB -> 16 MiB with pre-filter."""
        self.assertGreaterEqual(board_quota._AGY_CLI_TIMEOUT, 15.0)
        self.assertEqual(board_quota._CODEX_TAIL_BYTES, 4 * 1024 * 1024)
        self.assertEqual(board_quota._CODEX_TAIL_EXPAND_BYTES, 16 * 1024 * 1024)
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        reset_ts = int((now + timedelta(hours=3)).timestamp())
        with tempfile.TemporaryDirectory() as td:
            codex_dir = Path(td) / ".codex"
            sess = codex_dir / "sessions" / "2026" / "12" / "28"
            sess.mkdir(parents=True)
            log_file = sess / "rollout-big.jsonl"
            tok_line = json.dumps({
                "type": "event_msg",
                "timestamp": "2026-12-28T03:50:00Z",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": {"input_tokens": 1200, "output_tokens": 300}},
                    "rate_limits": {"primary": {"used_percent": 42.0, "window_minutes": 300, "resets_at": reset_ts}},
                },
            }) + "\n"
            # Place token_count >4 MiB before EOF behind non-token_count noise (including invalid JSON)
            junk_line = '{"type":"assistant","note":"' + ("x" * 1000) + '"}\n'
            malformed_line = "{not json without marker\n"
            with log_file.open("wb") as fh:
                fh.write(b'{"type":"early","pad":"' + b"z" * 2048 + b'"}\n')
                fh.write(tok_line.encode("utf-8"))
                fh.write(malformed_line.encode("utf-8"))
                # ~5 MiB of trailing non-token_count JSON lines
                fh.write((junk_line * 5000).encode("utf-8"))

            with _isolated_home(td, {"HARNESS_BOARD_QUOTA_DISABLE": None, "CODEX_HOME": str(codex_dir)}):
                res = board_quota.read_quota(
                    now=now,
                    use_cache=False,
                    fetchers={"claude_live": lambda _t: (0, None), "agy_live": lambda _b: (-1, None)},
                )
            cx = {p["id"]: p for p in res["providers"]}["codex"]
            self.assertTrue(cx["available"])
            self.assertEqual(cx["used_pct"], 42.0)
            self.assertEqual(cx["local_tokens"], 1500)

    def test_q19_codex_tail_expand_recovers_rate_limits_behind_token_only_event(self) -> None:
        """L-4: >4 MiB file with rate_limits at -5 MiB and a newer token-only event near EOF still recovers rate_limits."""
        now = datetime(2026, 12, 28, 4, 0, 0, tzinfo=timezone.utc)
        reset_ts = int((now + timedelta(hours=3)).timestamp())
        with tempfile.TemporaryDirectory() as td:
            codex_dir = Path(td) / "codex"
            sess = codex_dir / "sessions" / "2026" / "12" / "28"
            sess.mkdir(parents=True)
            log_file = sess / "rollout-expand.jsonl"
            rl_line = json.dumps({
                "type": "event_msg",
                "timestamp": "2026-12-28T03:40:00Z",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": {"input_tokens": 1000, "output_tokens": 200}},
                    "rate_limits": {"primary": {"used_percent": 55.0, "window_minutes": 300, "resets_at": reset_ts}},
                },
            }) + "\n"
            tok_only_line = json.dumps({
                "type": "event_msg",
                "timestamp": "2026-12-28T03:55:00Z",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": {"input_tokens": 2000, "output_tokens": 500}},
                },
            }) + "\n"
            junk_line = '{"type":"assistant","note":"' + ("x" * 1000) + '"}\n'
            with log_file.open("wb") as fh:
                fh.write(rl_line.encode("utf-8"))
                fh.write((junk_line * 5000).encode("utf-8"))
                fh.write(tok_only_line.encode("utf-8"))

            with _isolated_home(td, {"HARNESS_BOARD_QUOTA_DISABLE": None, "CODEX_HOME": str(codex_dir)}):
                res = board_quota.read_quota(
                    now=now,
                    use_cache=False,
                    fetchers={"claude_live": lambda _t: (0, None), "agy_live": lambda _b: (-1, None)},
                )
            cx = {p["id"]: p for p in res["providers"]}["codex"]
            self.assertTrue(cx["available"])
            self.assertEqual(cx["used_pct"], 55.0)
            self.assertEqual(cx["local_tokens"], 2500)

    def test_q20_board_cli_live_quota_flag(self) -> None:
        """H-5: board/board.py accepts --live-quota and forwards requested_live_quota=True to serve()."""
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(board, "serve", return_value=0) as m_serve,
        ):
            os.environ.pop("HARNESS_BOARD_QUOTA_LIVE", None)
            rc = board.main([".", "--live-quota", "--no-open", "--port", "4799"])
            self.assertEqual(rc, 0)
            self.assertEqual(os.environ.get("HARNESS_BOARD_QUOTA_LIVE"), "1")
            m_serve.assert_called_once_with(".", open_browser=False, ports=(4799,), requested_live_quota=True, allow_port_fallback=False)
        # Occupied explicit port returns exit 2 instead of silently jumping to a random port
        with mock.patch.object(board, "_find_open", return_value=None), mock.patch.object(board, "make_server", side_effect=OSError("in use")):
            rc2 = board.serve(".", open_browser=False, ports=(4799,), allow_port_fallback=False)
            self.assertEqual(rc2, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
