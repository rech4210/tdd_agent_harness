"""로컬 열린 포트 읽기 전용 조회 모듈 (WO-H302).

레이어 분리:
  - OS 어댑터 계층: `_probe_windows()`, `_probe_posix()`, `probe_listening_ports()`
  - 순수 도메인 계층: `classify_bind_scope()`, `is_system_noise()`, `infer_role()`,
    `extract_candidate_paths()`, `resolve_repo_for_paths()`, `build_url()`, `sanitize_port_entry()`
  - 공개 API: `read_ports()` (5초 TTL 캐시 · allowlist 출력 · 표준 라이브러리 전용)

보안 원칙:
  - 읽기 전용: 프로세스 종료·실행 기능을 포함하지 않는다.
  - 비밀 누출 차단: 응답에는 `cmdline` · `exe` · `cwd` 원문을 절대 포함하지 않는다.
  - 비활성화 지원: `HARNESS_BOARD_PORTS_DISABLE=1` 설정 시 OS 조회를 건너뛴다.
"""

from __future__ import annotations

import copy
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_TTL_SECONDS = 5.0
_PROBE_TIMEOUT_SECONDS = 10.0
_MAX_REPO_WALK_DEPTH = 8
_BOARD_PRIMARY_PORT = 4747
PROTECTED_BOARD_PORTS = frozenset(range(4747, 4752))

_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")

_SYSTEM_PROCESS_NAMES = frozenset(
    {
        "system",
        "idle",
        "system idle process",
        "memory compression",
        "svchost",
        "svchost.exe",
        "lsass",
        "lsass.exe",
        "services",
        "services.exe",
        "wininit",
        "wininit.exe",
        "spoolsv",
        "spoolsv.exe",
        "smss",
        "smss.exe",
        "csrss",
        "csrss.exe",
        "systemd-resolved",
        "mdnsresponder",
        "rapportd",
        "controlcenter",
    }
)

_DEV_PROCESS_KEYWORDS = (
    "python",
    "node",
    "deno",
    "bun",
    "uvicorn",
    "fastapi",
    "vite",
    "next",
    "flask",
    "django",
    "gunicorn",
    "hypercorn",
    "ruby",
    "rails",
    "java",
    "dotnet",
    "cargo",
    "php",
    "nginx",
    "caddy",
    "postgres",
    "redis",
    "mysqld",
    "mariadb",
    "mongod",
    "docker",
    "http.server",
    "board.py",
    "preview_board.py",
)

_WINDOWS_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|*?,;]+")
_POSIX_PATH_RE = re.compile(r"/(?:[^\s\"'<>|*?,;:]+)")
_ZONE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_URL_IN_CMD_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S+")
_CMD_SECRET_RE = re.compile(
    r"(?i)(?:"
    r"(?:--?(?:token|api[-_]?key|access[-_]?token|secret|password|passwd|auth)(?:=|\s+))(?:\"[^\"]*\"|'[^']*'|\S+)"
    r"|\b(?:bearer|basic)\s+(?:\"[^\"]*\"|'[^']*'|\S+)"
    r"|\b(?:api[_-]?key|access[_-]?token|secret[_-]?key|auth[_-]?token|password|passwd)=(?:\"[^\"]*\"|'[^']*'|\S+)"
    r")"
)
_FIELD_SECRET_RE = re.compile(
    r"(?i)(?:"
    r"://|@|\?|#|="
    r"|(?:^|\s)--?(?:token|api[-_]?key|access[-_]?token|secret|password|passwd|auth)\b"
    r"|\b(?:bearer|basic)\s+\S+"
    r")"
)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_CACHE_LOCK = threading.Lock()
_PROBE_LOCK = threading.Lock()
_CACHE_ENTRY: dict[tuple[bool, int | None, tuple[int, ...]], tuple[float, dict[str, Any]]] = {}


def _iso_utc(now_dt: datetime) -> str:
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    else:
        now_dt = now_dt.astimezone(timezone.utc)
    return now_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _coerce_now(now: datetime | float | int | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        return now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    return datetime.fromtimestamp(float(now), tz=timezone.utc)


def _is_disabled() -> bool:
    raw = os.environ.get("HARNESS_BOARD_PORTS_DISABLE", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _normalize_port(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 1 <= raw <= 65535 else None
    if isinstance(raw, str):
        token = raw.strip()
        if token and token.isdecimal():
            val = int(token)
            return val if 1 <= val <= 65535 else None
    return None


def _protected_ports_from_env() -> frozenset[int]:
    raw = os.environ.get("HARNESS_BOARD_PROTECTED_PORTS", "").strip()
    if not raw:
        return frozenset()
    out: set[int] = set()
    for part in raw.split(","):
        val = _normalize_port(part)
        if val is not None:
            out.add(val)
    return frozenset(out)


def normalize_protected_ports(ports: Any) -> frozenset[int]:
    """문자열·정수·공백 포함 포트 목록을 정규화된 frozenset[int] 로 변환한다."""
    if ports is None:
        return _protected_ports_from_env()
    out: set[int] = set()
    if isinstance(ports, (str, int)) and not isinstance(ports, bool):
        items: Sequence[Any] = ports.split(",") if isinstance(ports, str) else [ports]
    else:
        items = list(ports)
    for item in items:
        val = _normalize_port(item)
        if val is not None:
            out.add(val)
    return frozenset(out)


def is_protected_port(port: Any, protected_ports: Any = None) -> bool:
    """기본 현황판 포트(4747~4751) 또는 추가 보호 포트인지 판별한다."""
    norm_port = _normalize_port(port)
    if norm_port is None:
        return False
    if norm_port in PROTECTED_BOARD_PORTS:
        return True
    return norm_port in normalize_protected_ports(protected_ports)


def _has_secret_marker(text: str) -> bool:
    return bool(_FIELD_SECRET_RE.search(text))


def _sanitize_addr(addr: Any) -> str:
    raw = str(addr or "").strip().strip("[]")
    if not raw or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch in "/?#@\\=" for ch in raw):
        return ""
    if raw == "*" or raw.lower() == "localhost":
        return raw
    base, sep, zone = raw.partition("%")
    if sep and (not zone or not _ZONE_ID_RE.fullmatch(zone)):
        return ""
    try:
        ipaddress.ip_address(base)
    except ValueError:
        return ""
    return raw


def _sanitize_process(process: Any) -> str:
    proc = str(process or "").strip()
    if not proc:
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in proc):
        return ""
    if _has_secret_marker(proc):
        return ""
    return proc


def _scrub_secret_field(value: str | None) -> str | None:
    if value is None:
        return None
    if _has_secret_marker(value):
        return None
    return value


def _scrub_cmdline_for_paths(cmdline: str) -> str:
    cleaned = _URL_IN_CMD_RE.sub(" ", cmdline or "")
    return _CMD_SECRET_RE.sub(" ", cleaned)


def clear_cache() -> None:
    """테스트용 캐시 초기화."""
    with _CACHE_LOCK:
        _CACHE_ENTRY.clear()


# ---------------------------------------------------------------------------
# Pure domain layer
# ---------------------------------------------------------------------------


def classify_bind_scope(addr: str) -> str:
    """바인드 주소를 local / tailscale / lan 으로 분류한다."""
    raw = (addr or "").strip().strip("[]")
    if not raw:
        return "lan"
    low = raw.lower()
    if low == "localhost" or low == "::1":
        return "local"
    try:
        ip = ipaddress.ip_address(low.split("%", 1)[0])
    except ValueError:
        return "lan"
    if ip.is_loopback:
        return "local"
    if isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_NET:
        return "tailscale"
    return "lan"


def is_system_noise(raw: Mapping[str, Any]) -> bool:
    """OS 시스템 데몬 및 주인을 알 수 없는 임시 포트를 숨김 대상으로 판별한다."""
    pid_raw = raw.get("pid")
    pid = int(pid_raw) if isinstance(pid_raw, int) and not isinstance(pid_raw, bool) else -1
    if 0 <= pid <= 4:
        return True
    proc = str(raw.get("process") or "").strip().lower()
    if proc in _SYSTEM_PROCESS_NAMES:
        return True
    port_raw = raw.get("port")
    port = int(port_raw) if isinstance(port_raw, int) and not isinstance(port_raw, bool) else 0
    if port >= 49152 and (not proc or proc in {"unknown", "system"}):
        return True
    return False


def _tokenize_cmdline(cmdline: str) -> list[str]:
    """공백·따옴표를 기준으로 명령줄 토큰 목록을 반환한다 (외부 셸 실행 없음)."""
    tokens: list[str] = []
    for m in re.finditer(r'"([^"]*)"|\'([^\']*)\'|(\S+)', cmdline or ""):
        tok = m.group(1) if m.group(1) is not None else (m.group(2) if m.group(2) is not None else m.group(3))
        if tok:
            tokens.append(tok)
    return tokens


def _token_basename(token: str) -> str:
    cleaned = token.strip().strip("\"'").replace("\\", "/")
    return cleaned.rsplit("/", 1)[-1].lower()


def _has_python_module(tokens_low: list[str], module_name: str) -> bool:
    for i, tok in enumerate(tokens_low):
        if tok == "-m" and i + 1 < len(tokens_low) and tokens_low[i + 1] == module_name:
            return True
    return False


def infer_role(process: str, cmdline: str, port: int) -> tuple[str, bool]:
    """프로세스 이름과 명령줄 토큰을 바탕으로 (역할 설명, HTTP 여부) 를 추정한다."""
    proc = _sanitize_process(process)
    proc_low = proc.lower()
    tokens = _tokenize_cmdline(cmdline)
    tokens_norm = [t.replace("\\", "/").lower() for t in tokens]
    bases = [_token_basename(t) for t in tokens]
    is_web_runtime = any(rt in proc_low for rt in ("python", "node", "deno", "bun"))

    if "preview_board.py" in bases:
        return "현황판 미리보기", True
    if "board.py" in bases or any(
        bases[i] == "cli.py" and i + 1 < len(bases) and bases[i + 1] == "board"
        for i in range(len(bases))
    ):
        return "하네스 현황판", True
    if any(b in {"uvicorn", "uvicorn.exe", "fastapi", "fastapi.exe"} for b in bases) or _has_python_module(tokens_norm, "uvicorn") or _has_python_module(tokens_norm, "fastapi"):
        return "FastAPI 서버", True
    if any(b in {"vite", "vite.js", "vite.mjs", "vite.cmd", "vite.ps1"} for b in bases) or any(
        t.endswith("/vite/bin/vite.js") for t in tokens_norm
    ):
        return "Vite 개발 서버", True
    # Linux ss에는 버전이 붙은 이름이 "next-server (v1"처럼 잘려 나오기도 한다.
    if re.fullmatch(r"next-server(?: \(v[0-9][0-9a-z.+-]*\)?)?", proc_low) or any(
        (b in {"next", "next.js", "next.cmd", "next.ps1"} or tokens_norm[i].endswith("/next/dist/bin/next"))
        and any(sub in {"dev", "start"} for sub in bases[i + 1 : i + 3])
        for i, b in enumerate(bases)
    ):
        return "Next.js 서버", True
    if _has_python_module(tokens_norm, "http.server"):
        return "HTTP 파일 서버", True
    if any(b in {"flask", "flask.exe"} for b in bases) or _has_python_module(tokens_norm, "flask"):
        return "Flask 서버", True
    if ("manage.py" in bases or _has_python_module(tokens_norm, "django")) and "runserver" in bases:
        return "Django 서버", True
    if "postgres" in proc_low or (not is_web_runtime and port == 5432):
        return "PostgreSQL DB", False
    if "redis" in proc_low or (not is_web_runtime and port == 6379):
        return "Redis", False
    if "mysqld" in proc_low or "mariadb" in proc_low or (not is_web_runtime and port == 3306):
        return "MySQL/MariaDB", False
    if "docker" in proc_low:
        return "Docker 서비스", False
    if "node" in proc_low or "deno" in proc_low or "bun" in proc_low:
        return "Node 개발 서버", True
    if "python" in proc_low:
        return "Python 서버", True
    if proc:
        stem = proc[:-4] if proc_low.endswith(".exe") else proc
        return stem or "로컬 프로세스", False
    return "로컬 프로세스", False


def _strip_quotes(token: str) -> str:
    return token.strip().strip("\"'").rstrip(".,;")


def is_dev_port_candidate(raw: Mapping[str, Any], entry: Mapping[str, Any]) -> bool:
    """기본 포트 보기에 표시할 개발/앱 서버인지 판별한다."""
    if entry.get("is_self") or entry.get("protected") or entry.get("repo"):
        return True
    if is_system_noise(raw):
        return False
    proc_low = str(raw.get("process") or "").strip().lower()
    cmd_low = str(raw.get("cmdline") or "").lower()
    if any(kw in proc_low or kw in cmd_low for kw in _DEV_PROCESS_KEYWORDS):
        return True
    return False


def _is_env_internal_path(p: Path) -> bool:
    low_parts = {part.lower() for part in p.parts}
    if any(part.startswith(".") and part not in {".", "..", ".git"} for part in low_parts):
        return True
    return bool(low_parts & {"venv", "site-packages", "dist-packages"})


def extract_candidate_paths(cwd: str, exe: str, cmdline: str) -> list[Path]:
    """cwd, 명령줄 경로 토큰, 실행 파일 경로에서 저장소 탐색 후보 경로를 뽑는다."""
    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(raw_path: str) -> None:
        cleaned = _strip_quotes(raw_path)
        if not cleaned or len(cleaned) < 2:
            return
        try:
            p = Path(cleaned)
        except (OSError, ValueError):
            return
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            candidates.append(p)

    # 1) cwd 가 최우선
    if cwd:
        _add(cwd)

    # 2) cmdline 내 파일/폴더 경로 (URL·비밀 인자 제거 후, 일반 프로젝트 경로를 가상환경 내부 경로보다 먼저)
    cmd_paths: list[str] = []
    if cmdline:
        scrubbed_cmd = _scrub_cmdline_for_paths(cmdline)
        for rx in (_WINDOWS_PATH_RE, _POSIX_PATH_RE):
            for m in rx.finditer(scrubbed_cmd):
                val = _strip_quotes(m.group(0))
                if val.startswith("//") or "://" in val or any(ch in val for ch in ("?", "#", "@")):
                    continue
                cmd_paths.append(val)
    non_env = [cp for cp in cmd_paths if not _is_env_internal_path(Path(cp))]
    env_only = [cp for cp in cmd_paths if _is_env_internal_path(Path(cp))]
    for cp in non_env:
        _add(cp)
    for cp in env_only:
        _add(cp)

    # 3) exe 경로 (가상환경 안이면 바깥으로 탐색)
    if exe:
        _add(exe)

    return candidates


def _read_git_head_branch(git_dir: Path) -> str | None:
    head_file = git_dir / "HEAD"
    if not head_file.is_file():
        return None
    try:
        content = head_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if content.startswith("ref:"):
        ref = content[4:].strip()
        prefix = "refs/heads/"
        return ref[len(prefix) :] if ref.startswith(prefix) else ref
    if len(content) >= 7:
        return content[:7]
    return None


def _resolve_git_dir(dot_git: Path) -> Path | None:
    if dot_git.is_dir():
        return dot_git
    if not dot_git.is_file():
        return None
    try:
        raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not raw.lower().startswith("gitdir:"):
        return None
    target = raw.split(":", 1)[1].strip()
    if not target:
        return None
    target_path = Path(target)
    if not target_path.is_absolute():
        target_path = (dot_git.parent / target_path).resolve()
    return target_path if target_path.is_dir() else None


def resolve_repo_for_paths(paths: Sequence[Path]) -> tuple[str | None, str | None]:
    """후보 경로들을 위로 따라가 `.git` 폴더 또는 worktree 파일을 읽어 (저장소 이름, 브랜치) 를 반환한다."""
    for raw_p in paths:
        try:
            cur = raw_p if raw_p.is_dir() else raw_p.parent
        except OSError:
            continue
        for _ in range(_MAX_REPO_WALK_DEPTH):
            try:
                dot_git = cur / ".git"
                if dot_git.exists():
                    git_dir = _resolve_git_dir(dot_git)
                    branch = _read_git_head_branch(git_dir) if git_dir is not None else None
                    return cur.name or None, branch
            except OSError:
                break
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
    return None, None


def build_url(port: int, addr: str, bind_scope: str, is_http: bool) -> str | None:
    """실제로 듣는 주소 기준의 클릭 가능한 URL 을 생성한다 (와일드카드 주소만 `127.0.0.1` 로 치환)."""
    del bind_scope
    if not is_http or not (1 <= port <= 65535):
        return None
    clean_addr = _sanitize_addr(addr)
    if not clean_addr:
        return None
    host = clean_addr.split("%", 1)[0].strip()
    if host in {"*", "0.0.0.0", "::", "0:0:0:0:0:0:0:0"}:
        host = "127.0.0.1"
    if ":" in host:
        return f"http://[{host}]:{port}/"
    return f"http://{host}:{port}/"


def _is_protected_port(port: int, role: str, protected_ports: frozenset[int]) -> bool:
    del role
    return is_protected_port(port, protected_ports)


def sanitize_port_entry(
    raw: Mapping[str, Any],
    *,
    self_pid: int | None = None,
    protected_ports: Sequence[int | str] | frozenset[int | str] = frozenset(),
) -> dict[str, Any] | None:
    """allowlist 스키마로 정리된 포트 항목을 반환한다. `cmdline`/`exe`/`cwd` 는 절대 포함하지 않는다."""
    port_raw = raw.get("port")
    if not isinstance(port_raw, int) or isinstance(port_raw, bool) or not (1 <= port_raw <= 65535):
        return None
    pid_raw = raw.get("pid")
    pid = int(pid_raw) if isinstance(pid_raw, int) and not isinstance(pid_raw, bool) and pid_raw >= 0 else 0
    raw_addr = raw.get("addr")
    addr = _sanitize_addr(raw_addr) if raw_addr not in (None, "") else "127.0.0.1"
    process = _sanitize_process(raw.get("process"))
    cmdline = str(raw.get("cmdline") or "")
    exe = str(raw.get("exe") or "")
    cwd = str(raw.get("cwd") or "")

    bind_scope = classify_bind_scope(addr)
    role, is_http = infer_role(process, cmdline, port_raw)
    repo, branch = resolve_repo_for_paths(extract_candidate_paths(cwd, exe, cmdline))
    repo = _scrub_secret_field(repo)
    branch = _scrub_secret_field(branch)
    url = build_url(port_raw, addr, bind_scope, is_http)
    is_self = bool(self_pid is not None and pid > 0 and pid == self_pid)
    protected = _is_protected_port(port_raw, role, normalize_protected_ports(protected_ports))

    return {
        "port": port_raw,
        "addr": addr,
        "bind_scope": bind_scope,
        "pid": pid,
        "process": process,
        "role": role,
        "repo": repo,
        "branch": branch,
        "protected": protected,
        "url": url,
        "is_self": is_self,
    }


# ---------------------------------------------------------------------------
# OS adapter layer
# ---------------------------------------------------------------------------


_WIN_PROBE_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$conns = @(Get-NetTCPConnection -State Listen)
$pids = @($conns | Select-Object -ExpandProperty OwningProcess -Unique | Where-Object { $_ -gt 0 })
$procs = @{}
if ($pids.Count -gt 0) {
  $filter = ($pids | ForEach-Object { "ProcessId=$_" }) -join ' OR '
  Get-CimInstance Win32_Process -Filter $filter -Property ProcessId,Name,ExecutablePath,CommandLine | ForEach-Object {
    $procs[[int]$_.ProcessId] = @{
      Name = [string]$_.Name
      Exe  = [string]$_.ExecutablePath
      Cmd  = [string]$_.CommandLine
    }
  }
}
$out = @()
foreach ($c in $conns) {
  $p = [int]$c.OwningProcess
  $info = $procs[$p]
  $name = if ($info) { $info.Name } else { (Get-Process -Id $p).ProcessName }
  $exe  = if ($info) { $info.Exe } else { '' }
  $cmd  = if ($info) { $info.Cmd } else { '' }
  $out += [PSCustomObject]@{
    port    = [int]$c.LocalPort
    addr    = [string]$c.LocalAddress
    pid     = $p
    process = [string]$name
    exe     = [string]$exe
    cmdline = [string]$cmd
    cwd     = ''
  }
}
$out | ConvertTo-Json -Compress -Depth 3
"""


def _probe_windows() -> list[dict[str, Any]]:
    ps_bin = shutil.which("powershell.exe") or shutil.which("powershell") or "powershell"
    try:
        proc = subprocess.run(
            [ps_bin, "-NoProfile", "-NonInteractive", "-Command", _WIN_PROBE_PS],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=_PROBE_TIMEOUT_SECONDS,
            creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    raw = (proc.stdout or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    return []


def _read_proc_posix_info(pid: int) -> tuple[str, str, str]:
    cwd = ""
    exe = ""
    cmdline = ""
    proc_dir = Path(f"/proc/{pid}")
    if proc_dir.is_dir():
        try:
            cwd = os.readlink(proc_dir / "cwd")
        except OSError:
            pass
        try:
            exe = os.readlink(proc_dir / "exe")
        except OSError:
            pass
        try:
            raw_cmd = (proc_dir / "cmdline").read_bytes()
            cmdline = " ".join(p.decode("utf-8", errors="replace") for p in raw_cmd.split(b"\x00") if p)
        except OSError:
            pass
    return cwd, exe, cmdline


def _parse_addr_port(local_str: str) -> tuple[str, int] | None:
    text = local_str.strip()
    if not text:
        return None
    if text.startswith("[") and "]:" in text:
        host, port_s = text[1:].rsplit("]:", 1)
    elif ":" in text:
        host, port_s = text.rsplit(":", 1)
    else:
        return None
    if host == "*":
        host = "0.0.0.0"
    if not port_s.isdigit():
        return None
    port = int(port_s)
    return (host, port) if 1 <= port <= 65535 else None


def _probe_posix_ss() -> list[dict[str, Any]]:
    ss_bin = shutil.which("ss")
    if not ss_bin:
        return []
    try:
        proc = subprocess.run(
            [ss_bin, "-tlnpH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    out: list[dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        parsed_ep = _parse_addr_port(parts[3])
        if parsed_ep is None:
            continue
        addr, port = parsed_ep
        rest = " ".join(parts[4:])
        owners: list[tuple[int, str]] = []
        seen_pids: set[int] = set()
        u_idx = rest.find("users:(")
        if u_idx >= 0:
            users_part = rest[u_idx + len("users:("):]
            for m in re.finditer(r'\("((?:[^"\\]|\\.)*)",\s*pid=(\d+)(?=[,)])', users_part):
                p_name = m.group(1)
                p_id = int(m.group(2))
                if p_id > 0 and p_id not in seen_pids:
                    seen_pids.add(p_id)
                    owners.append((p_id, p_name))
        if not owners:
            owners.append((0, ""))
        for pid, process in owners:
            cwd, exe, cmdline = _read_proc_posix_info(pid) if pid > 0 else ("", "", "")
            out.append(
                {
                    "port": port,
                    "addr": addr,
                    "pid": pid,
                    "process": process,
                    "exe": exe,
                    "cmdline": cmdline,
                    "cwd": cwd,
                }
            )
    return out


def _probe_posix_lsof() -> list[dict[str, Any]]:
    lsof_bin = shutil.which("lsof")
    if not lsof_bin:
        return []
    try:
        proc = subprocess.run(
            [lsof_bin, "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pcn"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode not in (0, 1):
        return []
    out: list[dict[str, Any]] = []
    cur_pid = 0
    cur_cmd = ""
    info_cache: dict[int, tuple[str, str, str]] = {}
    for line in proc.stdout.splitlines():
        if not line:
            continue
        tag, val = line[0], line[1:]
        if tag == "p" and val.isdigit():
            cur_pid = int(val)
            cur_cmd = ""
        elif tag == "c":
            cur_cmd = val.strip()
        elif tag == "n":
            parsed_ep = _parse_addr_port(val)
            if parsed_ep is None:
                continue
            addr, port = parsed_ep
            if cur_pid not in info_cache:
                cwd, exe, cmdline = _read_proc_posix_info(cur_pid) if cur_pid > 0 else ("", "", "")
                if not cmdline and cur_pid > 0 and shutil.which("ps"):
                    try:
                        ps_p = subprocess.run(
                            ["ps", "-o", "args=", "-p", str(cur_pid)],
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=2.0,
                            check=False,
                        )
                        cmdline = ps_p.stdout.strip()
                    except (OSError, subprocess.SubprocessError):
                        pass
                info_cache[cur_pid] = (cwd, exe, cmdline)
            cwd, exe, cmdline = info_cache[cur_pid]
            out.append(
                {
                    "port": port,
                    "addr": addr,
                    "pid": cur_pid,
                    "process": cur_cmd,
                    "exe": exe,
                    "cmdline": cmdline,
                    "cwd": cwd,
                }
            )
    return out


def probe_listening_ports() -> list[dict[str, Any]]:
    """현재 OS 에서 LISTEN 중인 TCP 포트 원시 목록을 수집한다."""
    if os.name == "nt":
        return _probe_windows()
    res = _probe_posix_ss()
    return res if res else _probe_posix_lsof()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def read_ports(
    now: datetime | float | int | None = None,
    use_cache: bool = True,
    probe_fn: Callable[[], list[dict[str, Any]]] | None = None,
    ttl_seconds: float = DEFAULT_TTL_SECONDS,
    include_system: bool = False,
    self_pid: int | None = None,
    protected_ports: Sequence[int | str] | frozenset[int | str] | None = None,
) -> dict[str, Any]:
    """로컬에서 열린 포트 요약을 반환한다 (allowlist · 5초 TTL 캐시 · 읽기 전용)."""
    now_dt = _coerce_now(now)
    now_iso = _iso_utc(now_dt)
    now_ts = now_dt.timestamp()

    if _is_disabled():
        return {"updated_at": now_iso, "disabled": True, "ports": []}

    prot = normalize_protected_ports(protected_ports)
    cache_key = (bool(include_system), self_pid, tuple(sorted(prot)))
    use_ttl = bool(use_cache and probe_fn is None)

    if use_ttl:
        with _CACHE_LOCK:
            hit = _CACHE_ENTRY.get(cache_key)
            if hit is not None and now_ts < hit[0]:
                return copy.deepcopy(hit[1])
        with _PROBE_LOCK:
            with _CACHE_LOCK:
                hit = _CACHE_ENTRY.get(cache_key)
                if hit is not None and now_ts < hit[0]:
                    return copy.deepcopy(hit[1])
            caller = probe_fn if probe_fn is not None else probe_listening_ports
            try:
                raw_items = caller()
            except Exception:
                raw_items = []
            payload = _build_ports_payload(raw_items, now_iso, include_system, self_pid, prot)
            with _CACHE_LOCK:
                _CACHE_ENTRY[cache_key] = (now_ts + max(0.0, float(ttl_seconds)), copy.deepcopy(payload))
            return payload

    caller = probe_fn if probe_fn is not None else probe_listening_ports
    try:
        raw_items = caller()
    except Exception:
        raw_items = []
    return _build_ports_payload(raw_items, now_iso, include_system, self_pid, prot)


def _build_ports_payload(
    raw_items: Sequence[Mapping[str, Any]],
    now_iso: str,
    include_system: bool,
    self_pid: int | None,
    prot: frozenset[int],
) -> dict[str, Any]:
    dedup: dict[tuple[int, int, str], dict[str, Any]] = {}
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            continue
        if not include_system and is_system_noise(raw):
            continue
        entry = sanitize_port_entry(raw, self_pid=self_pid, protected_ports=prot)
        if entry is None:
            continue
        if not include_system and not is_dev_port_candidate(raw, entry):
            continue
        dkey = (entry["port"], entry["pid"], entry["bind_scope"])
        existing = dedup.get(dkey)
        if existing is None:
            dedup[dkey] = entry
        elif ":" in existing["addr"] and ":" not in entry["addr"]:
            # 듀얼 스택(0.0.0.0 / ::)일 때는 IPv4 주소를 우선 표시한다.
            dedup[dkey] = entry

    ordered = sorted(
        dedup.values(),
        key=lambda e: (not e["is_self"], not e["protected"], e["port"], e["addr"]),
    )
    return {"updated_at": now_iso, "disabled": False, "ports": ordered}
