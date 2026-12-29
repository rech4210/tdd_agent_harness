"""WO-H320 핵심 보안 · 입장 판정 · KPI 분류 회귀 방지 상시 검사 (G01~G05, G10~G14).

선별 대상:
  - board_ports.py / portctl.py: 보호 포트(4747~4751) · 정규화 · 동일 PID 공유 차단 · 비밀 누출 차단
  - test_meaning.py (WO-H307 6건): 제외 변이 · 미정의 사건 인용 거부
  - kpi.py (WO-H311 누락 2건): 실행<->미기록 · 다른 세션<->기타 뒤바뀜 검출
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SELFTEST_DIR = Path(__file__).resolve().parent
_HARNESS_DIR = _SELFTEST_DIR.parent
_REPO_ROOT = _HARNESS_DIR.parent
for _p in (str(_HARNESS_DIR), str(_SELFTEST_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import board_ports  # noqa: E402
from check_h206_test_meaning_cases import make_admission_repo, put  # noqa: E402
from events import LEGACY_REVIEW_ROUTE, is_harness_dev_repo  # noqa: E402
from kpi import review_depth_rows  # noqa: E402
import test_meaning  # noqa: E402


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


def _load_private_module(rel_path: str, mod_name: str):
    target = _REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(mod_name, target)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class H320CoreGuardsTests(unittest.TestCase):
    def setUp(self) -> None:
        board_ports.clear_cache()

    def tearDown(self) -> None:
        board_ports.clear_cache()

    # ------------------------------------------------------------------
    # 1. board_ports.py / portctl.py security & protected-port guards
    # ------------------------------------------------------------------

    def test_g01_board_ports_range_4747_to_4751_always_protected(self) -> None:
        raw = [
            {"port": p, "addr": "127.0.0.1", "pid": 1000 + p, "process": "python.exe", "cmdline": "python app.py"}
            for p in (*range(4747, 4752), 4795)
        ]
        with _temp_env({"HARNESS_BOARD_PORTS_DISABLE": None, "HARNESS_BOARD_PROTECTED_PORTS": None}):
            data = board_ports.read_ports(use_cache=False, probe_fn=lambda: raw, protected_ports=())
        by_port = {item["port"]: item for item in data["ports"]}
        for p in range(4747, 4752):
            with self.subTest(port=p):
                self.assertTrue(by_port[p]["protected"])
                self.assertTrue(board_ports.is_protected_port(p, ()))
                self.assertTrue(board_ports.is_protected_port(f" {p} ", ()))
        self.assertFalse(by_port[4795]["protected"])

    def test_g02_protected_ports_normalize_str_int_whitespace_and_reject_invalid(self) -> None:
        raw = [
            {"port": 5173, "addr": "127.0.0.1", "pid": 10, "process": "node.exe", "cmdline": "vite"},
            {"port": 5174, "addr": "127.0.0.1", "pid": 11, "process": "node.exe", "cmdline": "vite"},
            {"port": 8080, "addr": "127.0.0.1", "pid": 12, "process": "python.exe", "cmdline": "uvicorn app:app"},
        ]
        with _temp_env({"HARNESS_BOARD_PORTS_DISABLE": None, "HARNESS_BOARD_PROTECTED_PORTS": None}):
            mixed = board_ports.read_ports(
                use_cache=False,
                probe_fn=lambda: raw,
                protected_ports=[" 5173 ", 5174, "bad", True, False, 0, 70000],
            )
        by_port = {item["port"]: item for item in mixed["ports"]}
        self.assertTrue(by_port[5173]["protected"])
        self.assertTrue(by_port[5174]["protected"])
        self.assertFalse(by_port[8080]["protected"])
        self.assertFalse(board_ports.is_protected_port(True, [True]))
        self.assertFalse(board_ports.is_protected_port("abc", ["abc"]))
        self.assertTrue(board_ports.is_protected_port(" 5173 ", " 5173 , 5174 "))
        with _temp_env({"HARNESS_BOARD_PROTECTED_PORTS": " 6123 , bad , 70000 "}):
            self.assertEqual(board_ports.normalize_protected_ports(None), frozenset({6123}))

    def test_g03_portctl_refuses_4747_to_4751_and_env_protected_all_paths(self) -> None:
        if not is_harness_dev_repo(_REPO_ROOT) or not (_REPO_ROOT / "dev" / "tools" / "portctl.py").is_file():
            self.skipTest("상류 개발 저장소 전용 포트 관리 도구")
        portctl = _load_private_module("dev/tools/portctl.py", "h320_portctl")
        fake_ports = {
            "ports": [
                {
                    "port": p,
                    "addr": "127.0.0.1",
                    "bind_scope": "local",
                    "pid": 2000 + p,
                    "process": "python.exe",
                    "role": "현황판 미리보기",
                    "repo": None,
                    "branch": None,
                    "protected": False,
                    "url": f"http://127.0.0.1:{p}/",
                    "is_self": False,
                }
                for p in (4747, 4748, 4751, 4794, 4797, 6222)
            ]
        }
        with (
            _temp_env({"HARNESS_BOARD_PROTECTED_PORTS": " 6222 , 4797 "}),
            mock.patch.object(board_ports, "read_ports", return_value=fake_ports) as read_mock,
            mock.patch.object(portctl, "_terminate_pid", return_value=(True, "ok")) as kill_mock,
        ):
            for arg in ("4747", " 4748 ", "4751", " 4797 ", " 6222 "):
                with self.subTest(cli_port=arg):
                    self.assertEqual(portctl.main(["stop", arg]), 2)
            # 직접 호출(문자열/공백) 경로도 차단
            for raw_port in (" 4747 ", "4749\n", 4750, " 4797 ", " 6222 "):
                with self.subTest(direct_port=raw_port):
                    self.assertEqual(portctl._cmd_stop(SimpleNamespace(port=raw_port, force=False)), 2)
            read_mock.assert_not_called()
            kill_mock.assert_not_called()

            # fallback: clean 도 protected=False 로 위조된 4747~4751 / env 보호 포트(4797, 6222)를 건드리지 않고 4794 만 종료
            self.assertEqual(portctl.main(["clean", "--apply"]), 0)
            kill_mock.assert_called_once_with(2000 + 4794, force=False)

    def test_g04_board_ports_zero_secret_leakage_across_all_fields(self) -> None:
        secrets = (
            "TOK_VAL_111",
            "BEAR_VAL_222",
            "APIKEY_VAL_333",
            "URLPASS_VAL_444",
            "QUERYTOK_VAL_555",
            "FRAGSEC_VAL_666",
            "ADDRTOK_VAL_777",
            "PROCTOK_VAL_888",
        )
        raw_items = [
            {
                "port": 8081,
                "addr": f"127.0.0.1/?token={secrets[6]}",
                "pid": 3001,
                "process": "python.exe",
                "cmdline": (
                    f"uvicorn app:app --token={secrets[0]} --header 'Bearer {secrets[1]}' "
                    f"API_KEY={secrets[2]} --url https://user:{secrets[3]}@example.invalid/api"
                    f"?token={secrets[4]}#{secrets[5]}"
                ),
            },
            {
                "port": 8082,
                "addr": f"https://user:{secrets[3]}@127.0.0.1#{secrets[5]}",
                "pid": 3002,
                "process": f"custom --token={secrets[7]}",
                "cmdline": f"custom Bearer {secrets[1]}",
            },
        ]
        with _temp_env({"HARNESS_BOARD_PORTS_DISABLE": None}):
            res = board_ports.read_ports(use_cache=False, include_system=True, probe_fn=lambda: raw_items)
        dumped = json.dumps(res, ensure_ascii=False)
        for sec in secrets:
            self.assertNotIn(sec, dumped, f"비밀 누출 감지: {sec}")
        by_port = {item["port"]: item for item in res["ports"]}
        self.assertEqual(by_port[8081]["addr"], "")
        self.assertIsNone(by_port[8081]["url"])
        self.assertEqual(by_port[8082]["process"], "")
        self.assertEqual(by_port[8082]["role"], "로컬 프로세스")
        self.assertIsNone(by_port[8082]["url"])
        # 정상 URL 과 정상 역할은 유지
        ok_entry = board_ports.sanitize_port_entry(
            {"port": 8083, "addr": "127.0.0.1", "pid": 3003, "process": "python.exe", "cmdline": "uvicorn app:app"}
        )
        assert ok_entry is not None
        self.assertEqual(ok_entry["url"], "http://127.0.0.1:8083/")
        self.assertEqual(ok_entry["role"], "FastAPI 서버")

    def test_g05_extract_candidate_paths_ignores_urls_and_secret_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "sample-app"
            (repo / ".git").mkdir(parents=True)
            (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            script = repo / "server.py"
            script.write_text("# ok\n", encoding="utf-8")
            cmd = (
                f'python "{script}" --token=/secret_dir/tok '
                "--url https://user:PASS_SECRET@example.invalid/secret_repo?token=TOK_SECRET#FRAG_SECRET"
            )
            cands = board_ports.extract_candidate_paths("", "", cmd)
            joined = " | ".join(str(p) for p in cands)
            for forbidden in ("PASS_SECRET", "TOK_SECRET", "FRAG_SECRET", "secret_repo", "secret_dir"):
                self.assertNotIn(forbidden, joined)
            self.assertEqual(board_ports.resolve_repo_for_paths(cands), ("sample-app", "main"))

    # ------------------------------------------------------------------
    # 2. WO-H307 admission false-pass guards (6 scenarios)
    # ------------------------------------------------------------------

    def test_g10_h307_admission_six_guard_scenarios(self) -> None:
        with tempfile.TemporaryDirectory(prefix="h320-admission-") as temp:
            repo, rev = make_admission_repo(Path(temp), "fixture")
            path = "tests/unit/test_admission_guard.py"
            node_id = path + "::test_added"
            report = repo / "reports" / "test_mutation.json"
            report.parent.mkdir(exist_ok=True)
            put(repo, "reports/incidents.md", "## INC-1 실제로 정의한 항목\n")
            cases = (
                ("새 변이 검출", "FR-001\nbasis: mutant", [], []),
                ("제외한 변이만 검출", "FR-001\nbasis: mutant", ["m1"], ["mutant_not_proven"]),
                ("정의한 사건과 변이 검출", "FR-001 INC-1\nbasis: mutant", [], []),
                ("미정의 사건과 변이 검출", "FR-001 INC-99\nbasis: mutant", [], ["undefined_id"]),
                ("정의한 사건과 별도 계산", "FR-001 INC-1\nbasis: independent: 경계의 다른 계산", None, []),
                ("미정의 사건과 별도 계산", "FR-001 INC-99\nbasis: independent: 경계의 다른 계산", None, ["undefined_id"]),
            )
            for label, note, excluded, expected in cases:
                with self.subTest(case=label):
                    put(repo, path, 'def test_added():\n    """' + note + '"""\n    assert True\n')
                    data = {"tests": {node_id: {"detected": ["m1"]}}, "excluded_mutants": excluded or []}
                    report.write_text(json.dumps(data), encoding="utf-8")
                    rc, doc, _ = test_meaning.check_admission(repo, rev, report if excluded is not None else None)
                    actual = [entry["kind"] for entry in doc["violations"]]
                    self.assertEqual((rc, actual, doc["ok"]), (int(bool(expected)), expected, not expected))

    # ------------------------------------------------------------------
    # 3. WO-H311 review_depth_rows exact-label swap guards
    # ------------------------------------------------------------------

    @staticmethod
    def _depth_map(rows: list[dict]) -> dict[tuple[str, str], int]:
        return {(r["검토 경로"], r["테스트 실행"]): int(r["회"]) for r in rows}

    def test_g11_h311_review_depth_exact_matrix_catches_swaps(self) -> None:
        route_expected = (
            ("remote", "다른 세션"),
            (LEGACY_REVIEW_ROUTE, "다른 세션"),
            ("local_cli", "로컬 CLI"),
            ("other", "기타"),
            (None, "미기록"),
        )
        outcome_expected = (
            ("ran", "실행"),
            ("not_run", "미실행"),
            ("refused", "거부됨"),
            (None, "미기록"),
        )
        # 서로 다른 횟수를 부여해 어떤 행·열 맞바뀜도 합계만으로 통과할 수 없게 한다.
        events: list[dict] = []
        expected: dict[tuple[str, str], int] = {}
        weight = 1
        for r_raw, r_lbl in route_expected:
            for t_raw, t_lbl in outcome_expected:
                cnt = weight
                weight += 1
                expected[(r_lbl, t_lbl)] = expected.get((r_lbl, t_lbl), 0) + cnt
                for _ in range(cnt):
                    ev: dict = {"kind": "review_run", "reviewer": "r", "round": 1}
                    if r_raw is not None:
                        ev["review_route"] = r_raw
                    if t_raw is not None:
                        ev["tests_run"] = t_raw
                    events.append(ev)

        actual = self._depth_map(review_depth_rows(events))
        self.assertEqual(actual, expected)

        # 핵심 뒤바뀜 2건(실행<->미기록, 외부/다른 세션<->기타)이 실제로 불일치로 잡히는지 확인
        swapped_ran_unknown = dict(actual)
        swapped_ran_unknown[("다른 세션", "실행")], swapped_ran_unknown[("다른 세션", "미기록")] = (
            actual[("다른 세션", "미기록")],
            actual[("다른 세션", "실행")],
        )
        self.assertNotEqual(swapped_ran_unknown, expected)

        swapped_remote_other = dict(actual)
        swapped_remote_other[("다른 세션", "실행")], swapped_remote_other[("기타", "실행")] = (
            actual[("기타", "실행")],
            actual[("다른 세션", "실행")],
        )
        self.assertNotEqual(swapped_remote_other, expected)

    # ------------------------------------------------------------------
    # 4. Shared-PID protected-port guard (portctl.py)
    # ------------------------------------------------------------------

    def test_g12_f01_portctl_blocks_shared_pid_holding_protected_port(self) -> None:
        if not is_harness_dev_repo(_REPO_ROOT) or not (_REPO_ROOT / "dev" / "tools" / "portctl.py").is_file():
            self.skipTest("상류 개발 저장소 전용 포트 관리 도구")
        portctl = _load_private_module("dev/tools/portctl.py", "h320_portctl_f01")

        def _entry(port: int, pid: int, role: str = "현황판 미리보기") -> dict:
            return {
                "port": port,
                "addr": "127.0.0.1",
                "bind_scope": "local",
                "pid": pid,
                "process": "python.exe",
                "role": role,
                "repo": None,
                "branch": None,
                "protected": False,
                "url": f"http://127.0.0.1:{port}/",
                "is_self": False,
            }

        shared_ports = {
            "ports": [
                _entry(4747, 30000),
                _entry(4794, 30000),
                _entry(6222, 30001),
                _entry(4795, 30001),
                _entry(4796, 30002),
            ]
        }
        with (
            _temp_env({"HARNESS_BOARD_PROTECTED_PORTS": "6222"}),
            mock.patch.object(board_ports, "read_ports", return_value=shared_ports),
            mock.patch.object(portctl, "_terminate_pid", return_value=(True, "ok")) as kill_mock,
        ):
            self.assertEqual(portctl.main(["stop", "4794"]), 2)
            self.assertEqual(portctl.main(["stop", "4795"]), 2)
            kill_mock.assert_not_called()
            self.assertEqual(portctl.main(["clean", "--apply"]), 0)
            kill_mock.assert_called_once_with(30002, force=False)

    def test_g13_f01_probe_posix_ss_collects_all_owning_pids(self) -> None:
        ss_out = (
            'LISTEN 0 128 127.0.0.1:4747 0.0.0.0:* users:(("python",pid=222,fd=3),("python",pid=111,fd=3))\n'
            'LISTEN 0 128 127.0.0.1:4794 0.0.0.0:* users:(("python",pid=111,fd=4))\n'
        )
        fake_proc = subprocess.CompletedProcess(["ss", "-tlnpH"], 0, ss_out, "")

        def fake_proc_info(pid: int) -> tuple[str, str, str]:
            if pid == 111:
                return "", "/usr/bin/python3", "python3 dev/tools/preview_board.py . 4794"
            return "", "/usr/bin/python3", "python3 harness/cli.py board"

        with (
            _temp_env({"HARNESS_BOARD_PORTS_DISABLE": None, "HARNESS_BOARD_PROTECTED_PORTS": None}),
            mock.patch.object(board_ports.shutil, "which", return_value="/usr/bin/ss"),
            mock.patch.object(board_ports.subprocess, "run", return_value=fake_proc),
            mock.patch.object(board_ports, "_read_proc_posix_info", side_effect=fake_proc_info),
        ):
            raw_items = board_ports._probe_posix_ss()
            pids_4747 = {item["pid"] for item in raw_items if item["port"] == 4747}
            self.assertEqual(pids_4747, {111, 222})

            if not is_harness_dev_repo(_REPO_ROOT) or not (_REPO_ROOT / "dev" / "tools" / "portctl.py").is_file():
                self.skipTest("상류 개발 저장소 전용 포트 관리 도구")
            portctl = _load_private_module("dev/tools/portctl.py", "h320_portctl_g13")
            with (
                mock.patch.object(board_ports, "probe_listening_ports", return_value=raw_items),
                mock.patch.object(portctl, "_terminate_pid", return_value=(True, "ok")) as kill_mock,
            ):
                self.assertEqual(portctl.main(["stop", "4794"]), 2)
                self.assertEqual(portctl.main(["clean", "--apply"]), 0)
                kill_mock.assert_not_called()

            # F03: quoted process name containing "pid=644" must NEVER be treated as owning PID 644
            f03_ss_out = 'LISTEN 0 128 127.0.0.1:4794 0.0.0.0:* users:(("worker-pid=644",pid=641,fd=3))\n'
            f03_proc = subprocess.CompletedProcess(["ss", "-tlnpH"], 0, f03_ss_out, "")
            with (
                mock.patch.object(board_ports.subprocess, "run", return_value=f03_proc),
                mock.patch.object(
                    board_ports,
                    "_read_proc_posix_info",
                    side_effect=lambda pid: ("", "/usr/bin/python3", f"python3 app.py {pid}"),
                ),
            ):
                f03_items = board_ports._probe_posix_ss()
                self.assertEqual([(item["port"], item["pid"]) for item in f03_items], [(4794, 641)])
                with (
                    mock.patch.object(board_ports, "probe_listening_ports", return_value=f03_items),
                    mock.patch.object(portctl, "_terminate_pid", return_value=(True, "ok")) as f03_kill,
                ):
                    self.assertEqual(portctl.main(["stop", "4794"]), 0)
                    f03_kill.assert_called_once_with(641, force=False)

    def test_g14_f02_fullwidth_unicode_decimal_port_normalization(self) -> None:
        self.assertIsNone(board_ports._normalize_port("²"))
        self.assertEqual(board_ports._normalize_port("４７９４"), 4794)
        with _temp_env({"HARNESS_BOARD_PORTS_DISABLE": None, "HARNESS_BOARD_PROTECTED_PORTS": "４７９４"}):
            self.assertEqual(board_ports.normalize_protected_ports(None), frozenset({4794}))
            self.assertTrue(board_ports.is_protected_port(4794))
            self.assertTrue(board_ports.is_protected_port("４７９４"))
            if not is_harness_dev_repo(_REPO_ROOT) or not (_REPO_ROOT / "dev" / "tools" / "portctl.py").is_file():
                self.skipTest("상류 개발 저장소 전용 포트 관리 도구")
            portctl = _load_private_module("dev/tools/portctl.py", "h320_portctl_g14")
            fake_ports = {
                "ports": [
                    {
                        "port": 4794,
                        "addr": "127.0.0.1",
                        "bind_scope": "local",
                        "pid": 47940,
                        "process": "python.exe",
                        "role": "현황판 미리보기",
                        "repo": None,
                        "branch": None,
                        "protected": False,
                        "url": "http://127.0.0.1:4794/",
                        "is_self": False,
                    }
                ]
            }
            with (
                mock.patch.object(board_ports, "read_ports", return_value=fake_ports),
                mock.patch.object(portctl, "_terminate_pid", return_value=(True, "ok")) as kill_mock,
            ):
                self.assertEqual(portctl.main(["stop", "4794"]), 2)
                self.assertEqual(portctl.main(["clean", "--apply"]), 0)
                kill_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
