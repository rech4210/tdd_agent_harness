"""로컬 열린 포트 읽기 전용 뷰어 및 라우트 단위 시험 (WO-H302, P01~P13)."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

_HARNESS_DIR = str(Path(__file__).resolve().parents[2] / "harness")
_BOARD_DIR = str(Path(__file__).resolve().parents[2] / "board")
for _p in (_BOARD_DIR, _HARNESS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import board  # noqa: E402
import board_ports  # noqa: E402
from events import is_harness_dev_repo  # noqa: E402


@contextmanager
def _temp_env(overrides: dict[str, str | None]):
    saved = {k: os.environ.get(k) for k in overrides}
    try:
        for k, v in overrides.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class BoardPortsCases(unittest.TestCase):
    def setUp(self) -> None:
        board_ports.clear_cache()

    def tearDown(self) -> None:
        board_ports.clear_cache()

    def test_p01_classify_bind_scope(self) -> None:
        self.assertEqual(board_ports.classify_bind_scope("127.0.0.1"), "local")
        self.assertEqual(board_ports.classify_bind_scope("::1"), "local")
        self.assertEqual(board_ports.classify_bind_scope("localhost"), "local")
        self.assertEqual(board_ports.classify_bind_scope("100.121.9.83"), "tailscale")
        self.assertEqual(board_ports.classify_bind_scope("0.0.0.0"), "lan")
        self.assertEqual(board_ports.classify_bind_scope("::"), "lan")
        self.assertEqual(board_ports.classify_bind_scope("192.168.1.5"), "lan")

    def test_p02_is_system_noise(self) -> None:
        self.assertTrue(board_ports.is_system_noise({"pid": 4, "process": "System", "port": 445}))
        self.assertTrue(board_ports.is_system_noise({"pid": 880, "process": "svchost.exe", "port": 135}))
        self.assertTrue(board_ports.is_system_noise({"pid": 1234, "process": "", "port": 55123}))
        self.assertFalse(board_ports.is_system_noise({"pid": 4321, "process": "python.exe", "port": 4791}))
        self.assertFalse(board_ports.is_system_noise({"pid": 9001, "process": "node.exe", "port": 5173}))

    def test_p03_infer_role_and_build_url(self) -> None:
        self.assertEqual(board_ports.infer_role("python.exe", "python dev/tools/preview_board.py . 4791", 4791), ("현황판 미리보기", True))
        self.assertEqual(board_ports.infer_role("python.exe", "python harness/cli.py board", 4747), ("하네스 현황판", True))
        self.assertEqual(board_ports.infer_role("python.exe", "uvicorn app:app --port 8000", 8000), ("FastAPI 서버", True))
        self.assertEqual(board_ports.infer_role("node.exe", "node node_modules/vite/bin/vite.js", 5173), ("Vite 개발 서버", True))
        self.assertEqual(board_ports.infer_role("python.exe", "python -m http.server 4799", 4799), ("HTTP 파일 서버", True))
        self.assertEqual(board_ports.infer_role("postgres.exe", "postgres -D data", 5432), ("PostgreSQL DB", False))
        # False-positive regression checks (외부 검토 r1 권고 #4)
        self.assertEqual(board_ports.infer_role("python.exe", r"python D:\dev\next-gen\server.py", 8080), ("Python 서버", True))
        self.assertEqual(board_ports.infer_role("node.exe", "node invite.js", 3000), ("Node 개발 서버", True))
        self.assertEqual(board_ports.infer_role("python.exe", "python app.py --db postgres://user:pass@127.0.0.1/db", 5000), ("Python 서버", True))
        self.assertEqual(board_ports.infer_role("node.exe", "node node_modules/next/dist/bin/next dev", 3000), ("Next.js 서버", True))

        self.assertEqual(board_ports.build_url(5173, "::1", "local", True), "http://[::1]:5173/")
        self.assertEqual(board_ports.build_url(18103, "10.1.0.34", "lan", True), "http://10.1.0.34:18103/")
        self.assertEqual(board_ports.build_url(4791, "0.0.0.0", "lan", True), "http://127.0.0.1:4791/")
        self.assertEqual(board_ports.build_url(8000, "::", "lan", True), "http://127.0.0.1:8000/")
        self.assertEqual(board_ports.build_url(4799, "100.121.9.83", "tailscale", True), "http://100.121.9.83:4799/")
        self.assertIsNone(board_ports.build_url(5432, "127.0.0.1", "local", False))

    def test_p03b_next_server_read_ports_links_and_guards(self) -> None:
        """Linux ss는 Next.js 실행 이름을 15바이트에서 자르기도 한다."""
        raw = [
            (3000, "0.0.0.0", "next-server (v1", "next-server (v16.5.3)"),
            (3001, "::", "next-server (v16.5.3)", ""),
            (3002, "::1", "next-server", ""),
            (3003, "127.0.0.1", "node.exe", "node node_modules/next/dist/bin/next dev"),
            (3004, "100.121.9.83", "node", "node node_modules/next/dist/bin/next start"),
            (3101, "127.0.0.1", "next-serverless", "next-serverless --flag cmdline-only"),
            (3102, "127.0.0.1", "python.exe", "python script.py --name next-server"),
            (3103, "127.0.0.1", "postgres", 'postgres --name "next-server (v16.5.3)"'),
        ]
        probe = [dict(port=p, addr=a, process=name, cmdline=cmd, pid=p + 100) for p, a, name, cmd in raw]
        with _temp_env({"HARNESS_BOARD_PORTS_DISABLE": None}):
            data = board_ports.read_ports(use_cache=False, probe_fn=lambda: probe)
        rows = {r["port"]: r for r in data["ports"]}
        for port, host in enumerate(("127.0.0.1", "127.0.0.1", "[::1]", "127.0.0.1", "100.121.9.83"), 3000):
            with self.subTest(port=port):
                self.assertEqual(rows[port]["role"], "Next.js 서버")
                self.assertEqual(rows[port]["url"], f"http://{host}:{port}/")
        self.assertEqual(rows[3101]["role"], "next-serverless")
        self.assertIsNone(rows[3101]["url"])
        self.assertEqual(rows[3102]["role"], "Python 서버")
        self.assertEqual(rows[3102]["url"], "http://127.0.0.1:3102/")
        self.assertEqual(rows[3103]["role"], "PostgreSQL DB")
        self.assertIsNone(rows[3103]["url"])
        self.assertNotIn("cmdline", json.dumps(data))
        self.assertNotIn("v16.5.3", json.dumps([rows[3000], rows[3103]]))

    def test_p04_resolve_repo_for_regular_and_worktree_git(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Regular repo
            main_repo = root / "sample-app"
            (main_repo / ".git").mkdir(parents=True)
            (main_repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            nested = main_repo / "src" / "server"
            nested.mkdir(parents=True)
            self.assertEqual(board_ports.resolve_repo_for_paths([nested]), ("sample-app", "main"))

            # Worktree repo (.git is a file pointing to gitdir)
            wt_gitdir = main_repo / ".git" / "worktrees" / "wt-feat"
            wt_gitdir.mkdir(parents=True)
            (wt_gitdir / "HEAD").write_text("ref: refs/heads/feat/demo\n", encoding="utf-8")
            wt_repo = root / "wt-feat"
            wt_repo.mkdir()
            (wt_repo / ".git").write_text(f"gitdir: {wt_gitdir}\n", encoding="utf-8")
            self.assertEqual(board_ports.resolve_repo_for_paths([wt_repo]), ("wt-feat", "feat/demo"))

    def test_p05_zero_secret_leakage_allowlist(self) -> None:
        secret1 = "sk-super-secret-12345"
        secret2 = "BearerXYZ"
        fake_prefix = "private_dir_token_marker"
        fake_raw = [
            {
                "port": 8080,
                "addr": "127.0.0.1",
                "pid": 5555,
                "process": "python.exe",
                "exe": f"/{fake_prefix}/bin/python",
                "cmdline": f"uvicorn app:app --api-key {secret1} --token {secret2}",
                "cwd": f"/{fake_prefix}/workspace",
            }
        ]
        res = board_ports.read_ports(use_cache=False, probe_fn=lambda: fake_raw)
        dumped = json.dumps(res, ensure_ascii=False)
        self.assertNotIn(secret1, dumped)
        self.assertNotIn(secret2, dumped)
        self.assertNotIn("cmdline", dumped)
        self.assertNotIn(fake_prefix, dumped)
        self.assertEqual(len(res["ports"]), 1)
        self.assertNotIn(secret1, res["ports"][0]["role"])
        expected_keys = {"port", "addr", "bind_scope", "pid", "process", "role", "repo", "branch", "protected", "url", "is_self"}
        self.assertEqual(set(res["ports"][0].keys()), expected_keys)
        js_src = (Path(_BOARD_DIR) / "board_ports.js").read_text(encoding="utf-8")
        self.assertIn(".replace(/</g, '&lt;')", js_src)
        self.assertIn(".replace(/>/g, '&gt;')", js_src)

    def test_p06_disable_env_skips_probe(self) -> None:
        with _temp_env({"HARNESS_BOARD_PORTS_DISABLE": "1"}):
            res = board_ports.read_ports(
                use_cache=False,
                probe_fn=lambda: (_ for _ in ()).throw(AssertionError("probe must not run")),
            )
        self.assertTrue(res["disabled"])
        self.assertEqual(res["ports"], [])

    def test_p07_ttl_cache_dedup_protection_and_sorting(self) -> None:
        calls = 0

        def fake_probe() -> list[dict]:
            nonlocal calls
            calls += 1
            return [
                {"port": 8000, "addr": "::", "pid": 300, "process": "python.exe", "cmdline": "uvicorn app:app"},
                {"port": 8000, "addr": "0.0.0.0", "pid": 300, "process": "python.exe", "cmdline": "uvicorn app:app"},
                {"port": 4747, "addr": "127.0.0.1", "pid": 100, "process": "python.exe", "cmdline": "python harness/cli.py board"},
                {"port": 4791, "addr": "127.0.0.1", "pid": 200, "process": "python.exe", "cmdline": "python dev/tools/preview_board.py . 4791"},
                {"port": 5173, "addr": "127.0.0.1", "pid": 400, "process": "node.exe", "cmdline": "vite"},
            ]

        now = datetime(2026, 12, 28, 6, 0, 0, tzinfo=timezone.utc)
        with mock.patch.object(board_ports, "probe_listening_ports", side_effect=fake_probe):
            r1 = board_ports.read_ports(now=now, use_cache=True, ttl_seconds=5.0, self_pid=200, protected_ports={5173})
            r2 = board_ports.read_ports(now=now + timedelta(seconds=2), use_cache=True, ttl_seconds=5.0, self_pid=200, protected_ports={5173})
            self.assertEqual(calls, 1)
            self.assertEqual(r1["ports"], r2["ports"])
            ports = r1["ports"]
            self.assertEqual([p["port"] for p in ports], [4791, 4747, 5173, 8000])
            self.assertTrue(ports[0]["is_self"])
            self.assertTrue(ports[1]["protected"])
            self.assertTrue(ports[2]["protected"])
            self.assertEqual(ports[3]["addr"], "0.0.0.0")

    def test_p08_board_http_server_ports_routes_and_csp(self) -> None:
        fake_data = {"updated_at": "2026-12-28T06:00:00Z", "disabled": False, "ports": [{"port": 4791, "role": "현황판 미리보기"}]}
        with tempfile.TemporaryDirectory() as td:
            srv = board.make_server(Path(td), host="127.0.0.1", port=0)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                # 1) GET / CSP allows same-origin script
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
                    resp = conn.getresponse()
                    html = resp.read().decode("utf-8")
                    self.assertEqual(resp.status, 200)
                    csp = resp.getheader("Content-Security-Policy") or ""
                    self.assertIn("script-src 'self'", csp)
                    self.assertIn('id="ports-slot"', html)
                    self.assertIn('src="/board_ports.js"', html)
                finally:
                    conn.close()

                # 2) GET /board_ports.js
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("GET", "/board_ports.js", headers={"Host": f"127.0.0.1:{port}"})
                    resp = conn.getresponse()
                    body = resp.read().decode("utf-8")
                    self.assertEqual(resp.status, 200)
                    self.assertIn("javascript", resp.getheader("Content-Type") or "")
                    self.assertIn("initBoardPorts", body)
                finally:
                    conn.close()

                # 3) GET /ports.json
                with mock.patch.object(board.board_ports, "read_ports", return_value=fake_data):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("GET", "/ports.json", headers={"Host": f"127.0.0.1:{port}"})
                        resp = conn.getresponse()
                        data = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
                        self.assertEqual(data["ports"][0]["port"], 4791)
                    finally:
                        conn.close()

                # 4) GET /ports.json fail-safe when read_ports raises
                with mock.patch.object(board.board_ports, "read_ports", side_effect=RuntimeError("boom")):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("GET", "/ports.json", headers={"Host": f"127.0.0.1:{port}"})
                        resp = conn.getresponse()
                        data = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(data["ports"], [])
                    finally:
                        conn.close()

                # 5) POST /ports.json rejected with 405
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("POST", "/ports.json", headers={"Host": f"127.0.0.1:{port}"})
                    resp = conn.getresponse()
                    resp.read()
                    self.assertEqual(resp.status, 405)
                finally:
                    conn.close()
            finally:
                srv.shutdown()
                srv.server_close()

    def test_p09_board_ports_js_lazy_load_and_render(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        js_src = (Path(_BOARD_DIR) / "board_ports.js").read_text(encoding="utf-8")
        driver = r"""
const assert = require('assert');
let fetches = 0;
const listeners = {};
function makeEl(tag) {
  const attrs = {};
  const handlers = {};
  const el = {
    tagName: tag.toUpperCase(),
    id: '', className: '', textContent: '', innerHTML: '', hidden: false,
    style: {}, dataset: {}, children: [],
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
    appendChild(c) { this.children.push(c); return c; },
    addEventListener(ev, fn) { (handlers[ev] ||= []).push(fn); },
    dispatch(ev, e = {}) { for (const fn of (handlers[ev] || [])) fn(e); },
    contains(n) { return n === this || this.children.some(c => c.contains && c.contains(n)); },
    getBoundingClientRect() { return { bottom: 44, right: 980 }; },
    focus() {},
    querySelector() { return null; },
  };
  return el;
}
const slot = makeEl('div');
slot.id = 'ports-slot';
const head = makeEl('head');
const byId = { 'ports-slot': slot };
const document = {
  head,
  documentElement: { clientWidth: 1200 },
  getElementById(id) { return byId[id] || null; },
  createElement(tag) { return makeEl(tag); },
  addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
};
const addEventListener = (ev, fn) => { (listeners[ev] ||= []).push(fn); };
const innerWidth = 1200;
const navigator = { clipboard: { writeText: async () => {} } };
const fetch = async (url) => {
  fetches++;
  assert.strictEqual(url, '/ports.json');
  return {
    ok: true,
    async json() {
      return {
        disabled: false,
        ports: [
          { port: 4747, addr: '127.0.0.1', bind_scope: 'local', pid: 10, process: 'python.exe', role: '하네스 현황판', repo: 'demo', branch: 'main', protected: true, url: 'http://127.0.0.1:4747/', is_self: false },
        ],
      };
    },
  };
};
class Element {}
class Node {}
""" + js_src + r"""
(async () => {
  // Lazy load: ZERO fetches before click!
  assert.strictEqual(fetches, 0);
  const btn = slot.children[0];
  const pop = slot.children[1];
  assert.strictEqual(pop.hidden, true);
  btn.dispatch('click');
  await new Promise(r => setTimeout(r, 20));
  assert.strictEqual(fetches, 1);
  assert.strictEqual(pop.hidden, false);
  assert.ok(pop.innerHTML.includes(':4747'));
  assert.ok(pop.innerHTML.includes('보호됨'));
  assert.ok(pop.innerHTML.includes('열기 ↗'));
  assert.ok(pop.innerHTML.includes('복사'));
  // Escape closes popover
  for (const fn of (listeners.keydown || [])) fn({ key: 'Escape', preventDefault() {} });
  assert.strictEqual(pop.hidden, true);
})();
"""
        proc = subprocess.run([node, "-e", driver], capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_p10_vendor_background_hidden_by_default(self) -> None:
        raw = [
            {"port": 4791, "addr": "127.0.0.1", "pid": 100, "process": "python.exe", "cmdline": "python dev/tools/preview_board.py . 4791"},
            {"port": 5173, "addr": "127.0.0.1", "pid": 200, "process": "node.exe", "cmdline": "vite"},
            {"port": 9012, "addr": "127.0.0.1", "pid": 300, "process": "ArmourySocketServer.exe", "cmdline": "ArmourySocketServer"},
            {"port": 5354, "addr": "127.0.0.1", "pid": 400, "process": "mDNSResponder.exe", "cmdline": "mDNSResponder"},
            {"port": 11434, "addr": "127.0.0.1", "pid": 500, "process": "wslrelay.exe", "cmdline": "wslrelay"},
            {"port": 9222, "addr": "127.0.0.1", "pid": 600, "process": "chrome.exe", "cmdline": "chrome --remote-debugging-port=9222"},
        ]
        default_res = board_ports.read_ports(use_cache=False, probe_fn=lambda: raw)
        self.assertEqual([p["port"] for p in default_res["ports"]], [4791, 5173])
        all_res = board_ports.read_ports(use_cache=False, include_system=True, probe_fn=lambda: raw)
        self.assertEqual(len(all_res["ports"]), 6)

    def test_p11_single_flight_probe_coalescing(self) -> None:
        import time

        calls = 0
        calls_lock = threading.Lock()

        def slow_probe() -> list[dict]:
            nonlocal calls
            with calls_lock:
                calls += 1
            time.sleep(0.08)
            return [{"port": 4791, "addr": "127.0.0.1", "pid": 100, "process": "python.exe", "cmdline": "python dev/tools/preview_board.py . 4791"}]

        now = datetime(2026, 12, 28, 6, 0, 0, tzinfo=timezone.utc)
        barrier = threading.Barrier(6)
        results: list[dict] = []
        res_lock = threading.Lock()

        def worker() -> None:
            barrier.wait()
            got = board_ports.read_ports(now=now, use_cache=True, ttl_seconds=5.0)
            with res_lock:
                results.append(got)

        with mock.patch.object(board_ports, "probe_listening_ports", side_effect=slow_probe):
            threads = [threading.Thread(target=worker) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
        self.assertEqual(calls, 1)
        self.assertEqual(len(results), 6)
        self.assertTrue(all(r["ports"][0]["port"] == 4791 for r in results))

    @staticmethod
    def _preview_ports() -> dict:
        raw = [
            {"port": 4747, "addr": "127.0.0.1", "pid": 111, "process": "node.exe", "cmdline": "node custom.js"},
            {"port": 4795, "addr": "127.0.0.1", "pid": 222, "process": "python.exe", "cmdline": "python -m http.server 4795"},
            {"port": 4796, "addr": "127.0.0.1", "pid": 333, "process": "python.exe", "cmdline": "python dev/tools/preview_board.py . 4796"},
        ]
        with _temp_env({"HARNESS_BOARD_PORTS_DISABLE": None}):
            return board_ports.read_ports(use_cache=False, probe_fn=lambda: raw, protected_ports=())

    def test_p12_port_4747_always_protected(self) -> None:
        by_port = {p["port"]: p for p in self._preview_ports()["ports"]}
        self.assertTrue(by_port[4747]["protected"])
        self.assertFalse(by_port[4795]["protected"])
        self.assertFalse(by_port[4796]["protected"])

    def test_p12b_private_portctl_stop_and_clean(self) -> None:
        root = Path(_HARNESS_DIR).parent
        if not is_harness_dev_repo(root):
            self.skipTest("상류 개발 저장소 전용 포트 관리 도구")
        tool = root / "dev" / "tools" / "portctl.py"
        self.assertTrue(tool.is_file(), "개발 저장소에 portctl.py 누락")

        with mock.patch.object(sys, "path", [str(tool.parent), *sys.path]):
            import portctl

        with (
            mock.patch.object(board_ports, "read_ports", return_value=self._preview_ports()) as read_ports,
            mock.patch.object(portctl, "_terminate_pid", return_value=(True, "ok")) as terminate,
        ):
            self.assertEqual(portctl.main(["stop", "4747"]), 2)
            read_ports.assert_not_called()
            terminate.assert_not_called()
            self.assertEqual(portctl.main(["clean", "--apply"]), 0)
            terminate.assert_called_once_with(333, force=False)

    def test_p13_short_landscape_cap_focus_and_click_isolation(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        js_src = (Path(_BOARD_DIR) / "board_ports.js").read_text(encoding="utf-8")
        driver = r"""
const assert = require('assert');
const listeners = {};
let refreshFocused = false;
function makeEl(tag) {
  const attrs = {};
  const handlers = {};
  const el = {
    tagName: tag.toUpperCase(),
    id: '', className: '', textContent: '', innerHTML: '', hidden: false,
    style: {}, dataset: {}, children: [],
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
    appendChild(c) { this.children.push(c); return c; },
    addEventListener(ev, fn) { (handlers[ev] ||= []).push(fn); },
    dispatch(ev, e = {}) { for (const fn of (handlers[ev] || [])) fn(e); },
    contains(n) { return n === this || this.children.some(c => c.contains && c.contains(n)); },
    getBoundingClientRect() { return { bottom: 160, right: 720 }; },
    focus() {},
    querySelector(sel) {
      if (sel === '[data-ports-refresh]') return { focus() { refreshFocused = true; } };
      return null;
    },
  };
  return el;
}
const slot = makeEl('div');
slot.id = 'ports-slot';
const head = makeEl('head');
const byId = { 'ports-slot': slot };
const document = {
  head,
  documentElement: { clientWidth: 740 },
  getElementById(id) { return byId[id] || null; },
  createElement(tag) { return makeEl(tag); },
  addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
};
let escCapture = false;
const addEventListener = (ev, fn, cap) => { if (ev === 'keydown' && cap) escCapture = true; (listeners[ev] ||= []).push(fn); };
const innerWidth = 740;
const innerHeight = 360;
const navigator = { clipboard: { writeText: async () => {} } };
const fetch = async () => ({
  ok: true,
  async json() {
    return { disabled: false, ports: [{ port: 4791, addr: '127.0.0.1', bind_scope: 'local', pid: 1, process: 'python.exe', role: '현황판 미리보기', repo: 'demo', branch: 'main', protected: false, url: 'http://127.0.0.1:4791/', is_self: true }] };
  },
});
class Element {}
class Node {}
""" + js_src + r"""
(async () => {
  const btn = slot.children[0];
  const pop = slot.children[1];
  let stopped = false;
  slot.dispatch('click', { stopPropagation() { stopped = true; } });
  assert.strictEqual(stopped, true);
  assert.strictEqual(escCapture, true);
  btn.dispatch('click');
  await new Promise(r => setTimeout(r, 20));
  assert.strictEqual(pop.style.top, '168px');
  assert.strictEqual(pop.style.maxHeight, '180px');
  const fakeRefresh = { closest(sel) { return sel === '[data-ports-refresh]' ? this : null; } };
  Object.setPrototypeOf(fakeRefresh, Element.prototype);
  pop.dispatch('click', { target: fakeRefresh });
  await new Promise(r => setTimeout(r, 20));
  assert.strictEqual(refreshFocused, true);
  let immStopped = false;
  for (const fn of (listeners.keydown || [])) fn({ key: 'Escape', preventDefault() {}, stopImmediatePropagation() { immStopped = true; } });
  assert.strictEqual(immStopped, true);
  assert.strictEqual(pop.hidden, true);
})();
"""
        proc = subprocess.run([node, "-e", driver], capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
