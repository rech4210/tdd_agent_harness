"""pytest 플러그인: mutmut 3 변이 실행 중 첫 검출(first killer) 테스트를 기록하고 순서를 조정한다 (WO-H224 HW-39).

동작 규칙:
- HARNESS_FK_OUT 환경변수가 없거나 비어 있으면 완전히 아무 일도 하지 않는다(no-op).
- HARNESS_FK_FOCUS 환경변수에 지정된 JSON({"new_tests": [...]})을 읽어 _canon_base_nodeid 로 정규화한다.
- MUTANT_UNDER_TEST 에 "__mutmut_" 이 포함되고 HARNESS_FK_ORDER == "1" 이면,
  pytest_collection_modifyitems(trylast=True) 에서 기존 테스트를 신규 테스트보다 앞으로 안정 정렬한다.
- pytest_runtest_logreport(report.failed: setup/call/teardown) 와 pytest_collectreport(report.failed: collect) 에서
  변이당 딱 한 번 os.open(..., O_WRONLY | O_CREAT | O_APPEND) 로 JSONL 한 줄을 기록한다.
- collect 실패에서 nodeid 가 파일 경로뿐이고 '::' 가 없으면, 해당 파일에 기존 테스트가 있거나 모호할 때
  보수적으로 is_new = False 로 기록한다.
"""
from __future__ import annotations

import json
import os
import posixpath
import stat
from pathlib import Path
from typing import Any

try:
    import pytest

    _hookimpl = pytest.hookimpl
except ImportError:  # pragma: no cover - pytest 없는 단위 테스트용 폴백
    def _hookimpl(**_kwargs: Any):  # type: ignore[misc]
        def _dec(fn):
            return fn
        return _dec

_RECORDED: set[tuple[str, str]] = set()
_FOCUS_CACHE_KEY: tuple[str, int | None, int | None] | None = None
_FOCUS_NEW: set[str] = set()
_OLD_TEST_FILES: set[str] | None = None
_NEW_ONLY_FILES: set[str] = set()


def _canon_base_nodeid(nid: str) -> str:
    """매개변수화 접미사([...])와 경로 구분자를 정규화한 기준 테스트 함수 nodeid 를 돌려준다."""
    s = nid.strip().replace("\\", "/")
    if not s:
        return ""
    file_part, sep, rest = s.partition("::")
    if sep:
        if file_part.startswith("./"):
            file_part = file_part[2:]
        norm_file = posixpath.normpath(file_part) if file_part else ""
        base_rest = rest.split("[", 1)[0]
        return f"{norm_file}::{base_rest}"
    base_only = file_part.split("[", 1)[0]
    if base_only.startswith("./"):
        base_only = base_only[2:]
    return posixpath.normpath(base_only) if base_only else ""


def _canon_file(path_str: str) -> str:
    s = path_str.strip().replace("\\", "/")
    if not s:
        return ""
    file_part = s.partition("::")[0]
    if file_part.startswith("./"):
        file_part = file_part[2:]
    return posixpath.normpath(file_part) if file_part else ""


def _load_focus() -> tuple[set[str], set[str] | None, set[str]]:
    global _FOCUS_CACHE_KEY, _FOCUS_NEW, _OLD_TEST_FILES, _NEW_ONLY_FILES
    raw_env = os.environ.get("HARNESS_FK_FOCUS", "").strip()
    if not raw_env:
        _FOCUS_CACHE_KEY = ("", None, None)
        _FOCUS_NEW = set()
        _OLD_TEST_FILES = None
        _NEW_ONLY_FILES = set()
        return _FOCUS_NEW, _OLD_TEST_FILES, _NEW_ONLY_FILES

    mtime_ns: int | None = None
    file_size: int | None = None
    is_file = False
    p = Path(raw_env)
    try:
        if not raw_env.lstrip().startswith("{"):
            st = p.stat()
            if stat.S_ISREG(st.st_mode):
                is_file = True
                mtime_ns = st.st_mtime_ns
                file_size = st.st_size
    except OSError:
        is_file = False
        mtime_ns = None
        file_size = None

    cache_key = (raw_env, mtime_ns, file_size)
    if _FOCUS_CACHE_KEY == cache_key:
        return _FOCUS_NEW, _OLD_TEST_FILES, _NEW_ONLY_FILES

    new_tests: set[str] = set()
    old_files: set[str] | None = None
    new_only_files: set[str] = set()
    try:
        if is_file:
            text = p.read_text(encoding="utf-8")
        elif raw_env.lstrip().startswith("{"):
            text = raw_env
        else:
            text = ""
        if text:
            doc = json.loads(text)
            if isinstance(doc, dict):
                raw_list = doc.get("new_tests")
                if isinstance(raw_list, list):
                    for item in raw_list:
                        if isinstance(item, str):
                            c = _canon_base_nodeid(item)
                            if c:
                                new_tests.add(c)
                raw_old_files = doc.get("old_test_files")
                if isinstance(raw_old_files, list):
                    old_files = {_canon_file(str(x)) for x in raw_old_files if isinstance(x, str) and x.strip()}
                    old_files.discard("")
                raw_new_only = doc.get("new_only_files")
                if isinstance(raw_new_only, list):
                    new_only_files = {_canon_file(str(x)) for x in raw_new_only if isinstance(x, str) and x.strip()}
                    new_only_files.discard("")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        new_tests = set()
        old_files = None
        new_only_files = set()

    _FOCUS_CACHE_KEY = cache_key
    _FOCUS_NEW = new_tests
    _OLD_TEST_FILES = old_files
    _NEW_ONLY_FILES = new_only_files
    return _FOCUS_NEW, _OLD_TEST_FILES, _NEW_ONLY_FILES


def _is_new_with_focus(
    nodeid: str,
    when: str,
    focus_new: set[str],
    old_files: set[str] | None,
    new_only_files: set[str],
) -> bool:
    if when == "collect" and "::" not in nodeid:
        norm_f = _canon_file(nodeid)
        if not norm_f:
            return False
        if old_files is None:
            return False
        if norm_f in old_files:
            return False
        return norm_f in new_only_files
    base_nid = _canon_base_nodeid(nodeid)
    if not base_nid:
        return False
    return base_nid in focus_new


def _is_new_nodeid(nodeid: str, when: str = "call") -> bool:
    focus_new, old_files, new_only_files = _load_focus()
    return _is_new_with_focus(nodeid, when, focus_new, old_files, new_only_files)


def _record_first_killer(nodeid: str, when: str) -> None:
    out_path = os.environ.get("HARNESS_FK_OUT", "").strip()
    if not out_path:
        return
    mutant = os.environ.get("MUTANT_UNDER_TEST", "")
    if "__mutmut_" not in mutant:
        return
    key = (out_path, mutant)
    if key in _RECORDED:
        return
    _RECORDED.add(key)

    nid = str(nodeid or "")
    base_nid = _canon_base_nodeid(nid)
    is_new = _is_new_nodeid(nid, when=when)
    payload = {
        "mutant": mutant,
        "nodeid": nid,
        "base_nodeid": base_nid,
        "is_new": is_new,
        "when": when,
    }
    line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    except OSError:
        return
    try:
        os.write(fd, line)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _reset_state() -> None:
    """단위 테스트용 내부 캐시 초기화."""
    global _FOCUS_CACHE_KEY, _FOCUS_NEW, _OLD_TEST_FILES, _NEW_ONLY_FILES
    _RECORDED.clear()
    _FOCUS_CACHE_KEY = None
    _FOCUS_NEW = set()
    _OLD_TEST_FILES = None
    _NEW_ONLY_FILES = set()


@_hookimpl(trylast=True)
def pytest_collection_modifyitems(items: list[Any]) -> None:
    if not os.environ.get("HARNESS_FK_OUT", "").strip():
        return
    if "__mutmut_" not in os.environ.get("MUTANT_UNDER_TEST", ""):
        return
    if os.environ.get("HARNESS_FK_ORDER") != "1":
        return
    if not items:
        return
    focus_new, old_files, new_only_files = _load_focus()
    if not focus_new:
        return
    items.sort(
        key=lambda i: _is_new_with_focus(
            getattr(i, "nodeid", ""),
            "call",
            focus_new,
            old_files,
            new_only_files,
        )
    )


def pytest_runtest_logreport(report: Any) -> None:
    if not os.environ.get("HARNESS_FK_OUT", "").strip():
        return
    if getattr(report, "failed", False):
        _record_first_killer(getattr(report, "nodeid", ""), str(getattr(report, "when", "call")))


def pytest_collectreport(report: Any) -> None:
    if not os.environ.get("HARNESS_FK_OUT", "").strip():
        return
    if getattr(report, "failed", False):
        _record_first_killer(getattr(report, "nodeid", ""), "collect")
