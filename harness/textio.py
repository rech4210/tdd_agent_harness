"""줄바꿈 공용 함수 (WO-H191).

하네스가 쓰는 텍스트는 항상 LF 로 쓰고, 비교 · 해시는 CRLF 를 LF 로 맞춘 뒤 계산한다.
정규화는 CRLF 쌍만 LF 로 바꾼다 — 단독 CR 은 그대로 둔다(다른 내용을 같은 판으로 보지 않기 위해, 마일스톤 검토 A03).
소비 프로젝트 파일은 이 함수로 통째로 다시 쓰지 않는다. 관리 구간만 바이트 단위로 고친다(role_state · upgrade).
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path


def norm_eol(data: bytes) -> bytes:
    """CRLF 쌍만 LF 로 바꾼다."""
    return data.replace(b"\r\n", b"\n")


def hash_lf(data: bytes) -> str:
    """줄바꿈을 맞춘 바이트의 sha256."""
    return hashlib.sha256(norm_eol(data)).hexdigest()


def read_lf_text(path: Path) -> str:
    """엄격한 UTF-8 로 읽고 CRLF 만 LF 로 바꾼다. 잘못된 UTF-8 은 UnicodeDecodeError."""
    return norm_eol(Path(path).read_bytes()).decode("utf-8")


def write_text_lf(path: Path, text: str, encoding: str = "utf-8") -> None:
    """운영체제와 무관하게 LF 로 쓴다 (Windows 의 \\n → \\r\\n 변환 방지)."""
    with open(path, "w", encoding=encoding, newline="\n") as fh:
        fh.write(text)


def configure_stdio(*, newline: str | None = None) -> None:
    """표준 출력 · 오류를 UTF-8(errors='replace')로 맞춰 cp949 · cp1252 콘솔과 파이프에서 죽지 않게 한다."""
    kwargs: dict[str, object] = {"encoding": "utf-8", "errors": "replace"}
    if newline is not None:
        kwargs["newline"] = newline
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(**kwargs)
            except (AttributeError, ValueError, OSError):
                pass
