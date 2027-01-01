"""Lightweight CLI output language selector (Korean default, English opt-in).

Resolution order: explicit arg -> set_lang() -> HARNESS_LANG env var -> "ko".
"""

from __future__ import annotations

import argparse
import os

_CURRENT: str | None = None


def normalize_lang(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    raw = value.strip().lower().replace("-", "_")
    if not raw:
        return None
    head = raw.split("_", 1)[0]
    if head in ("ko", "en"):
        return head
    return None


def get_lang(explicit: str | None = None) -> str:
    chosen = normalize_lang(explicit)
    if chosen is not None:
        return chosen
    if _CURRENT is not None:
        return _CURRENT
    env_lang = normalize_lang(os.environ.get("HARNESS_LANG"))
    return env_lang or "ko"


def set_lang(value: str | None) -> str:
    global _CURRENT
    _CURRENT = normalize_lang(value)
    return get_lang()


def is_en(lang: str | None = None) -> bool:
    return get_lang(lang) == "en"


def t(ko: str, en: str, lang: str | None = None) -> str:
    return en if is_en(lang) else ko


def parse_lang_early(argv: list[str] | None = None) -> str | None:
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--lang", choices=["ko", "en"], default=None)
    known, _ = pre.parse_known_args([] if argv is None else argv)
    return known.lang


def add_lang_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--lang",
        choices=["ko", "en"],
        default=None,
        help=t(
            "출력 언어 (ko|en, 기본값: ko 또는 HARNESS_LANG)",
            "Output language (ko|en, default: ko or HARNESS_LANG)",
        ),
    )
