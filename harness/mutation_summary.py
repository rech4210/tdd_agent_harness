"""생존 변이 유형별 요약 (Core, 언어 · 도구 비의존).

어댑터가 반환한 정규화 생존 변이 레코드(file, func, change_sig)를
결정적 규칙으로 6개 유형으로 분류하고 간결한 요약 딕셔너리 · 출력 줄을 만든다.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter

CAT_COMPARISON = "비교·경계"
CAT_LOGICAL = "논리·조건"
CAT_ARITHMETIC = "산술·연산"
CAT_LITERAL = "상수·리터럴"
CAT_CONTROL = "반환·제어"
CAT_OTHER = "기타"

CATEGORIES = (
    CAT_COMPARISON,
    CAT_LOGICAL,
    CAT_ARITHMETIC,
    CAT_LITERAL,
    CAT_CONTROL,
    CAT_OTHER,
)

_CONTROL_TOKENS = frozenset({"return", "break", "continue", "raise", "throw"})
_COMPARISON_TOKENS = frozenset({"<", "<=", ">", ">=", "==", "!=", "===", "!=="})
_LOGICAL_TOKENS = frozenset({"and", "or", "not", "True", "False", "true", "false", "&&", "||", "!"})
_ARITHMETIC_TOKENS = frozenset({"+", "-", "*", "/", "%", "//", "**", "+=", "-=", "*=", "/=", "%="})
_NULL_LITERALS = frozenset({"None", "null", "nil", "undefined"})

_TOKEN_RE = re.compile(
    r'"(?:\\.|[^"\\])*"'
    r"|'(?:\\.|[^'\\])*'"
    r"|===|!==|<=|>=|==|!=|&&|\|\||//|\*\*|<<|>>|\+=|-=|\*=|/=|%=|->|=>"
    r"|\d+(?:\.\d+)?"
    r"|[^\W\d]\w*"
    r"|[<>+\-*/%!&|^~=]"
    r"|[()\[\]{},:;]"
)

_NUMBER_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_SIGN_PREFIX_TOKENS = frozenset({
    "=", "+=", "-=", "*=", "/=", "%=",
    "(", "[", "{", ",", ":", ";",
    "return", "raise", "throw", "yield",
    "and", "or", "not", "&&", "||", "!",
    "<", "<=", ">", ">=", "==", "!=", "===", "!==",
    "+", "-", "*", "/", "%", "//", "**",
})


def _tokenize_line(line: str) -> list[str]:
    """한 줄의 코드를 문자열 · 연산자 · 숫자 · 식별자 토큰으로 분해한다."""
    raw = _TOKEN_RE.findall(line)
    tokens: list[str] = []
    i = 0
    while i < len(raw):
        tok = raw[i]
        # 단항 부호가 붙은 숫자 리터럴(-1, +1)은 부호 포함 숫자 토큰으로 합친다.
        if (
            tok in ("+", "-")
            and i + 1 < len(raw)
            and _NUMBER_RE.match(raw[i + 1])
            and (not tokens or tokens[-1] in _SIGN_PREFIX_TOKENS)
        ):
            tokens.append(tok + raw[i + 1])
            i += 2
            continue
        tokens.append(tok)
        i += 1
    return tokens


def _split_diff_lines(change_sig: str) -> tuple[list[str], list[str]]:
    """정규화 change_sig 에서 삭제(-) 줄과 추가(+) 줄을 분리한다."""
    removed: list[str] = []
    added: list[str] = []
    for line in change_sig.splitlines():
        if line.startswith("@@"):
            continue
        if line.startswith("-") and not line.startswith("---"):
            removed.append(line[1:])
        elif line.startswith("+") and not line.startswith("+++"):
            added.append(line[1:])
    return removed, added


def _changed_tokens(removed: list[str], added: list[str]) -> list[str]:
    """삭제 · 추가 줄 사이에서 실제로 바뀐 토큰만 추출한다."""
    if not removed and not added:
        return []
    rem_tokens: list[str] = []
    for ln in removed:
        rem_tokens.extend(_tokenize_line(ln))
    add_tokens: list[str] = []
    for ln in added:
        add_tokens.extend(_tokenize_line(ln))
    if not removed:
        return add_tokens
    if not added:
        return rem_tokens
    matcher = difflib.SequenceMatcher(None, rem_tokens, add_tokens, autojunk=False)
    changed: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        changed.extend(rem_tokens[i1:i2])
        changed.extend(add_tokens[j1:j2])
    return changed


def _is_literal_token(tok: str) -> bool:
    if tok in _NULL_LITERALS:
        return True
    if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
        return True
    return bool(_NUMBER_RE.match(tok))


def classify_change_sig(change_sig: str) -> str:
    """정규화된 change_sig 를 6개 한국어 유형 중 하나로 결정적 분류한다."""
    if not isinstance(change_sig, str) or not change_sig.strip():
        return CAT_OTHER
    removed, added = _split_diff_lines(change_sig)
    changed = _changed_tokens(removed, added)
    if not changed:
        return CAT_OTHER
    if any(t in _CONTROL_TOKENS for t in changed):
        return CAT_CONTROL
    if any(t in _COMPARISON_TOKENS for t in changed):
        return CAT_COMPARISON
    if any(t in _LOGICAL_TOKENS for t in changed):
        return CAT_LOGICAL
    if any(t in _ARITHMETIC_TOKENS for t in changed):
        return CAT_ARITHMETIC
    if any(_is_literal_token(t) for t in changed):
        return CAT_LITERAL
    return CAT_OTHER


def _sorted_counts(counter: Counter[str]) -> dict[str, int]:
    return dict(sorted(((k, v) for k, v in counter.items() if v > 0), key=lambda kv: (-kv[1], kv[0])))


def summarize_survived_mutants(
    records: list[dict],
    *,
    max_files: int = 5,
    max_samples: int = 3,
) -> dict:
    """생존 변이 레코드 목록을 유형별 · 파일별로 간결하게 요약한다."""
    if not isinstance(records, (list, tuple)):
        return {"total": 0, "by_category": {}, "by_file": [], "lines": []}

    limit_files = max(0, int(max_files))
    limit_samples = max(0, int(max_samples))

    by_category_counter: Counter[str] = Counter()
    file_counts: Counter[str] = Counter()
    file_cats: dict[str, Counter[str]] = {}
    file_funcs: dict[str, Counter[str]] = {}
    total = 0

    for rec in records:
        if not isinstance(rec, dict):
            continue
        total += 1
        raw_file = rec.get("file")
        file_name = raw_file.strip().replace("\\", "/") if isinstance(raw_file, str) and raw_file.strip() else "<unknown>"
        raw_sig = rec.get("change_sig")
        sig = raw_sig if isinstance(raw_sig, str) else ""
        cat = classify_change_sig(sig)

        by_category_counter[cat] += 1
        file_counts[file_name] += 1
        file_cats.setdefault(file_name, Counter())[cat] += 1

        raw_func = rec.get("func")
        func_name = raw_func.strip() if isinstance(raw_func, str) and raw_func.strip() else ""
        if not func_name:
            raw_id = rec.get("id")
            if isinstance(raw_id, str) and raw_id.strip():
                func_name = raw_id.strip()
        if func_name:
            file_funcs.setdefault(file_name, Counter())[func_name] += 1

    if total == 0:
        return {"total": 0, "by_category": {}, "by_file": [], "lines": []}

    by_category = _sorted_counts(by_category_counter)
    by_file: list[dict] = []
    for fname, cnt in sorted(file_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        funcs_counter = file_funcs.get(fname, Counter())
        samples = [
            fn for fn, _ in sorted(funcs_counter.items(), key=lambda kv: (-kv[1], kv[0]))[:limit_samples]
        ]
        by_file.append(
            {
                "file": fname,
                "count": cnt,
                "categories": _sorted_counts(file_cats.get(fname, Counter())),
                "samples": samples,
            }
        )

    cat_parts = " · ".join(f"{cat} {cnt}건" for cat, cnt in by_category.items())
    lines = [f"생존 변이 유형 요약 (총 {total}건): {cat_parts}"]
    shown_files = by_file[:limit_files]
    for item in shown_files:
        if item["samples"]:
            lines.append(f"  - {item['file']} ({item['count']}건): {', '.join(item['samples'])}")
        else:
            lines.append(f"  - {item['file']} ({item['count']}건)")
    remaining = len(by_file) - len(shown_files)
    if remaining > 0:
        lines.append(f"  - ... 외 {remaining}개 파일")

    return {
        "total": total,
        "by_category": by_category,
        "by_file": by_file,
        "lines": lines,
    }
