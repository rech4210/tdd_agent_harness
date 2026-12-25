#!/usr/bin/env bash
# G6(돌연변이)용 WSL 가상환경. mutmut 은 Windows 를 지원하지 않는다 .
# 사용 (Windows, 저장소 루트에서): wsl -e bash -lc "cd '/mnt/c/<경로>/<저장소>' && bash adapters/python/setup_wsl.sh"
set -euo pipefail
PY_BIN="$(command -v python3.12 || command -v python3 || true)"
if [[ -z "$PY_BIN" ]]; then
  echo "오류: WSL 에서 Python 3.12+ 를 찾을 수 없습니다 (예: sudo apt install python3 python3-venv)" >&2
  exit 1
fi
"$PY_BIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' || {
  echo "오류: Python 3.12+ 가 필요합니다 (발견: $("$PY_BIN" --version 2>&1))" >&2
  exit 1
}
"$PY_BIN" -m venv --copies .venv-wsl
.venv-wsl/bin/python -m pip install --upgrade pip
.venv-wsl/bin/python -m pip install -e ".[test]"
.venv-wsl/bin/mutmut --version
