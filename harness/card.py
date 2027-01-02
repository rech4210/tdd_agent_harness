"""4칸 결과 카드 생성기 (터미널 요약 + 자체 완결 단일 card.html).

flow.py close / flow.py spot 이 끝날 때 실제 기록만으로 채운다.
외부 CDN · 프레임워크 · 추가 설치 없이 오프라인에서 바로 열 수 있는 단일 HTML 을 만든다.
내부 검사 번호(G1~G7, H1~H11 등)는 쉬운 말로 바꾸고, '못 해 본 것' 칸은 절대 비우지 않는다.
"""

from __future__ import annotations

import html
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
import i18n  # noqa: E402

_GATE_LABELS_KO = {
    "GA": "역할 배정 규칙",
    "G0": "보호 경로 규칙",
    "GS": "기능 의존 규칙",
    "GT": "요구 연결 규칙",
    "GC": "문서 일치 규칙",
    "G1": "구조 규칙",
    "G2": "단위·동작 시험",
    "G3": "시험 실행 범위",
    "G4": "화면·시나리오 시험",
    "G5": "통합 시험",
    "G6": "결함 검출 시험",
    "G7": "코드 품질·타입·보안 검사",
}

_GATE_LABELS_EN = {
    "GA": "role assignment check",
    "G0": "protected path check",
    "GS": "slice dependency check",
    "GT": "requirement link check",
    "GC": "doc consistency check",
    "G1": "architecture rules",
    "G2": "unit tests",
    "G3": "code coverage",
    "G4": "scenario tests",
    "G5": "integration tests",
    "G6": "mutation check",
    "G7": "quality, type & security checks",
}

_GATE_CODE_RE = re.compile(r"(?<![A-Za-z0-9_])G(?:[0-7]|[A-Z])(?![A-Za-z0-9_])")
_HUMAN_CODE_RE = re.compile(r"(?<![A-Za-z0-9_])H\d{1,2}(?![A-Za-z0-9_])")
_LEADING_WO_RE = re.compile(r"^\s*WO-\d+[:\s\-]*", re.IGNORECASE)
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")
_KNOWN_LIMIT_RE = re.compile(r"^\s*알려진\s*한계\s*:\s*(.+)$")


@dataclass
class CardDecision:
    question: str
    primary_label: str
    primary_reply: str
    secondary_label: str
    secondary_reply: str


@dataclass
class ResultCard:
    meta: str
    title: str
    verified_heading: str
    verified_icon: str
    verified_summary: str
    verified_items: list[str] = field(default_factory=list)
    verified_note: str = ""
    unverified_primary: list[str] = field(default_factory=list)
    unverified_secondary: list[str] = field(default_factory=list)
    decision: CardDecision | None = None
    footer_meta: str = ""
    decision_count: int = 0
    scope_badge: str = ""


def _gate_name(code: str) -> str:
    table = _GATE_LABELS_EN if i18n.get_lang() == "en" else _GATE_LABELS_KO
    return table.get(code, i18n.t("자동 검사", "automated check"))


def _clean_text(text: str) -> str:
    """내부 검사 번호(G0~G7/GA~GT)와 사람 결정 번호(H1~H11)를 쉬운 말로 바꾼다."""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return ""

    def repl_gate(m: re.Match[str]) -> str:
        tok = m.group(0)
        ko = _GATE_LABELS_KO.get(tok)
        if ko is None:
            return tok
        return _GATE_LABELS_EN[tok] if i18n.get_lang() == "en" else ko

    s = _GATE_CODE_RE.sub(repl_gate, s)
    human_word = i18n.t("사람 확인", "human check")
    s = _HUMAN_CODE_RE.sub(human_word, s)
    return re.sub(r"\s+", " ", s).strip()


def _truncate(text: str, limit: int = 160) -> str:
    s = _clean_text(text)
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 1)].rstrip() + "…"


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        s = _clean_text(raw)
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def _extract_known_limits(report_texts: list[str]) -> list[str]:
    found: list[str] = []
    for txt in report_texts:
        for ln in txt.splitlines():
            m = _KNOWN_LIMIT_RE.match(ln)
            if m:
                found.append(_truncate(m.group(1), 140))
    return _dedupe(found)


def _format_inline_code_html(text: str) -> str:
    """HTML 이스케이프 후 인라인 백틱 구간만 <code> 칩으로 바꾼다."""
    cleaned = _clean_text(text)
    parts: list[str] = []
    pos = 0
    for m in _BACKTICK_RE.finditer(cleaned):
        if m.start() > pos:
            parts.append(html.escape(cleaned[pos:m.start()]))
        parts.append(f"<code>{html.escape(m.group(1))}</code>")
        pos = m.end()
    if pos < len(cleaned):
        parts.append(html.escape(cleaned[pos:]))
    return "".join(parts)


def _strip_backticks(text: str) -> str:
    return _BACKTICK_RE.sub(lambda m: m.group(1), _clean_text(text))


def _format_seconds(secs: object) -> str:
    try:
        val = float(secs)
    except (TypeError, ValueError):
        return ""
    if val >= 60:
        mins = int(val // 60)
        rem = int(round(val - mins * 60))
        if rem == 60:
            mins += 1
            rem = 0
        return i18n.t(f"{mins}분 {rem}초", f"{mins}m {rem}s")
    return i18n.t(f"{val:.1f}초", f"{val:.1f}s")


def _join_names(codes: list[str]) -> str:
    return " · ".join(_dedupe([_gate_name(c) for c in codes]))


def build_close_card(
    *,
    project_name: str,
    slice_id: str,
    slice_title: str,
    commit_subject: str,
    small: bool,
    review_event: dict | None,
    review_run_event: dict | None,
    verify_event: dict | None,
    closed_later: list[tuple[dict, dict]],
    invalid_closed: list[tuple[dict, dict]],
    checked_closed: list[tuple[dict, dict]],
    open_later_items: list[dict],
    weakened_items: list[str],
    report_texts: list[str] | None = None,
) -> ResultCard:
    raw_title = (slice_title or "").strip() or _LEADING_WO_RE.sub("", (commit_subject or "").strip()).strip()
    title = _truncate(raw_title or slice_id, 90)

    secs_txt = _format_seconds((review_run_event or {}).get("review_seconds"))
    if small:
        meta = i18n.t(f"{project_name} · 작은 변경(검토 생략)", f"{project_name} · small change (review skipped)")
    elif secs_txt:
        meta = i18n.t(f"{project_name} · 자동 검토 {secs_txt}", f"{project_name} · auto review {secs_txt}")
    else:
        meta = i18n.t(f"{project_name} · 작업 종료", f"{project_name} · closed")

    gates = (verify_event or {}).get("gates") or {}
    passed_codes = [g for g, ok in gates.items() if ok is True]
    skipped_codes = sorted({
        *(str(x) for x in ((verify_event or {}).get("skipped") or []) if x),
        *(str(g) for g, ok in gates.items() if ok is None),
    })

    verified_items: list[str] = []
    if small:
        verified_summary = i18n.t(
            "작고 안전한 변경이라 독립 실행 검토는 생략하고 자동 검사를 통과했어요.",
            "Small, low-risk change: skipped isolated review and passed automated checks.",
        )
    else:
        defects_count = int((review_event or {}).get("findings") or 0)
        if defects_count > 0:
            verified_summary = i18n.t(
                f"다른 AI가 직접 돌려 보고 문제 {defects_count}건을 찾아 처리했어요.",
                f"Independent review probed the change and flagged {defects_count} item(s).",
            )
            for opened, done in closed_later[:4]:
                how = _clean_text(done.get("how") or "")
                mode = done.get("mode")
                if done.get("invalid") is True:
                    note = i18n.t("오탐으로 닫음", "closed as false positive")
                elif mode == "checked":
                    note = i18n.t("직접 확인으로 닫음", "closed via direct check")
                elif done.get("test") or how:
                    note = i18n.t("시험으로 확인", "verified by test")
                else:
                    note = i18n.t("처리 완료", "resolved")
                verified_items.append(f"{_truncate(opened.get('text') or '', 95)} ({note})")
        else:
            verified_summary = i18n.t(
                "다른 AI가 직접 돌려 봤고 막아야 할 결함을 찾지 못했어요.",
                "Independent review probed the change and found no blocking issues.",
            )

    verified_note = ""
    if passed_codes:
        joined = _join_names(passed_codes)
        verified_note = i18n.t(
            f"통과한 검사: {joined}",
            f"Passed checks: {joined}",
        )

    unverified_primary: list[str] = []
    unverified_secondary: list[str] = []

    if skipped_codes:
        unverified_primary.append(i18n.t(
            f"건너뛴 검사: {_join_names(skipped_codes)}",
            f"Skipped checks: {_join_names(skipped_codes)}",
        ))

    for lim in _extract_known_limits(report_texts or [])[:2]:
        unverified_primary.append(lim)

    use_open = [e for e in open_later_items if e.get("when") == "use"]
    someday_open = [e for e in open_later_items if e.get("when") == "someday"]
    for e in use_open[:3]:
        unverified_primary.append(_truncate(e.get("text") or "", 95))
    if len(use_open) > 3:
        unverified_primary.append(i18n.t(
            f"실제 사용 전 확인 항목 {len(use_open) - 3}건 더 있음",
            f"{len(use_open) - 3} more pre-use item(s)",
        ))

    if small:
        unverified_secondary.append(i18n.t("다른 AI 독립 실행 검토 생략", "independent review skipped"))
    elif closed_later:
        unverified_secondary.append(i18n.t("고친 뒤 다른 AI 재검토 생략", "no re-review after fixes"))

    if gates.get("G3") is False:
        unverified_secondary.append(i18n.t(
            "시험이 지나가지 않은 코드가 기준보다 많음",
            "code coverage is below target (advisory)",
        ))

    if someday_open:
        unverified_secondary.append(i18n.t(
            f"여유 있을 때 볼 항목 {len(someday_open)}건 남음",
            f"{len(someday_open)} deferred low-priority item(s)",
        ))

    if weakened_items:
        unverified_secondary.append(i18n.t(
            f"약해진 시험 알림 {len(weakened_items)}건",
            f"{len(weakened_items)} weakened-test notice(s)",
        ))

    unverified_primary = _dedupe(unverified_primary)
    unverified_secondary = _dedupe(unverified_secondary)
    if not unverified_primary:
        unverified_primary.append(i18n.t(
            "실제 운영 환경·외부 연동은 로컬 자동 검사에서 직접 돌리지 않음",
            "production environment and live external services were not exercised locally",
        ))

    need_reasons: list[str] = []
    if invalid_closed:
        need_reasons.append(i18n.t(f"오탐 닫기 {len(invalid_closed)}건", f"{len(invalid_closed)} false-positive close(s)"))
    if checked_closed:
        need_reasons.append(i18n.t(f"직접 확인 닫기 {len(checked_closed)}건", f"{len(checked_closed)} direct-check close(s)"))
    if weakened_items:
        need_reasons.append(i18n.t(f"약해진 시험 {len(weakened_items)}건", f"{len(weakened_items)} weakened-test notice(s)"))
    if use_open:
        need_reasons.append(i18n.t(f"사용 전 확인 {len(use_open)}건", f"{len(use_open)} pre-use item(s)"))

    decision: CardDecision | None = None
    decision_count = len(need_reasons)
    if need_reasons:
        summary = " · ".join(need_reasons)
        decision = CardDecision(
            question=i18n.t(
                f"합치기 전 {summary} 내용을 지금 확인할까요?",
                f"Review {summary} before merging?",
            ),
            primary_label=i18n.t("확인 항목 보기 복사", "Copy review request"),
            primary_reply=i18n.t(
                f"종료된 '{title}' 작업에서 확인이 필요한 항목({summary})을 쉽게 정리해서 보여 줘",
                f"Show a plain summary of the items needing review ({summary}) for '{title}'",
            ),
            secondary_label=i18n.t("나중에 확인하기", "Check later"),
            secondary_reply=i18n.t(
                f"'{title}' 의 확인 항목({summary})은 기록만 두고 다음 작업으로 넘어가자",
                f"Leave the items ({summary}) for '{title}' logged for later and move on",
            ),
        )

    footer_meta = i18n.t(
        f"자동 검토 {secs_txt} · 종료 기록" if secs_txt else "종료 기록",
        f"Auto review {secs_txt} · closed" if secs_txt else "Closed record",
    )
    return ResultCard(
        meta=meta,
        title=title,
        verified_heading=i18n.t("직접 해 본 것", "Verified"),
        verified_icon="check",
        verified_summary=verified_summary,
        verified_items=verified_items,
        verified_note=verified_note,
        unverified_primary=unverified_primary,
        unverified_secondary=unverified_secondary,
        decision=decision,
        footer_meta=footer_meta,
        decision_count=decision_count,
        scope_badge="CLOSED",
    )


def build_spot_card(
    *,
    project_name: str,
    base_short: str,
    head_short: str,
    product_count: int,
    excluded_count: int,
    deferred_json_count: int,
    run_chunks: int,
    total_chunks: int,
    skipped_files: list[str],
    skipped_lines: int,
    priority_files: list[str],
    defects: list[tuple[str, str]],
    notes: list[tuple[str, str]],
    total_seconds: float,
    report_texts: list[str] | None = None,
) -> ResultCard:
    secs_txt = _format_seconds(total_seconds)
    meta = i18n.t(
        f"{project_name} · 변경분 검토 {base_short}..{head_short} · {secs_txt}",
        f"{project_name} · spot review {base_short}..{head_short} · {secs_txt}",
    )
    if defects:
        title = i18n.t(
            f"제품 파일 {product_count}개 중 문제 {len(defects)}건을 찾았어요",
            f"Found {len(defects)} issue(s) across {product_count} product file(s)",
        )
    else:
        title = i18n.t(
            f"제품 파일 {product_count}개를 봤고 막아야 할 문제는 없었어요",
            f"Reviewed {product_count} product file(s) with no blocking issues",
        )

    top_files = ", ".join(f"`{p}`" for p in priority_files[:3])
    if top_files:
        verified_summary = i18n.t(
            f"위험 우선 파일 {top_files} 중심으로 {run_chunks}/{total_chunks}묶음을 돌려 봤어요.",
            f"Probed {run_chunks}/{total_chunks} chunk(s), prioritizing {top_files}.",
        )
    else:
        verified_summary = i18n.t(
            f"{run_chunks}/{total_chunks}묶음을 격리된 사본에서 돌려 봤어요.",
            f"Probed {run_chunks}/{total_chunks} chunk(s) in an isolated copy.",
        )

    verified_items = [_truncate(body, 110) for _, body in defects[:4]]
    if len(defects) > 4:
        verified_items.append(i18n.t(
            f"추가 지적 {len(defects) - 4}건은 보고서에 남겨 뒀어요.",
            f"{len(defects) - 4} more finding(s) recorded in the report.",
        ))
    if not verified_items and notes:
        verified_items = [_truncate(body, 110) for _, body in notes[:2]]

    verified_note = i18n.t(
        f"하네스·문서·자료 {excluded_count}개 제외",
        f"Excluded {excluded_count} harness/docs/data file(s)",
    ) if excluded_count else ""

    unverified_primary: list[str] = []
    unverified_secondary: list[str] = []
    if skipped_files:
        unverified_primary.append(i18n.t(
            f"아직 안 본 파일 {len(skipped_files)}개 ({skipped_lines}줄 · {total_chunks - run_chunks}묶음)",
            f"{len(skipped_files)} file(s) not yet reviewed ({skipped_lines} lines · {total_chunks - run_chunks} chunk(s))",
        ))
    for lim in _extract_known_limits(report_texts or [])[:2]:
        unverified_primary.append(lim)
    if deferred_json_count:
        unverified_secondary.append(i18n.t(
            f"대용량 JSON 자료 {deferred_json_count}개 제외",
            f"Deferred {deferred_json_count} large JSON file(s)",
        ))
    unverified_secondary.append(i18n.t(
        "전체 시험과 실제 화면은 이 즉석 검토에서 따로 돌리지 않음",
        "full test suite and live UI were not run in this spot check",
    ))

    unverified_primary = _dedupe(unverified_primary)
    unverified_secondary = _dedupe(unverified_secondary)
    if not unverified_primary:
        unverified_primary.append(i18n.t(
            "동시 실행·외부 장애·실제 운영 환경 동작",
            "concurrency, external outages, and live production behavior",
        ))

    decision: CardDecision | None = None
    decision_count = 0
    if defects:
        decision_count = 1
        decision = CardDecision(
            question=i18n.t(
                f"사용 전에 찾은 문제 {len(defects)}건을 고치도록 넘길까요?",
                f"Fix the {len(defects)} issue(s) before using this change?",
            ),
            primary_label=i18n.t("수정 요청 복사", "Copy fix request"),
            primary_reply=i18n.t(
                f"방금 찾은 {base_short}..{head_short} 문제 {len(defects)}건을 고치도록 정리해 줘",
                f"Organize fixes for the {len(defects)} issue(s) found in {base_short}..{head_short}",
            ),
            secondary_label=i18n.t("기록만 남기기", "Log only"),
            secondary_reply=i18n.t(
                f"찾은 문제 {len(defects)}건은 기록만 두고 다음 작업으로 넘어가자",
                f"Leave the {len(defects)} issue(s) logged and move on",
            ),
        )
    elif skipped_files:
        decision_count = 1
        decision = CardDecision(
            question=i18n.t(
                f"아직 안 본 나머지 {total_chunks - run_chunks}묶음도 이어서 볼까요?",
                f"Review the remaining {total_chunks - run_chunks} chunk(s)?",
            ),
            primary_label=i18n.t("이어서 검토 복사", "Copy continue request"),
            primary_reply=i18n.t(
                f"{base_short}..{head_short} 나머지 {total_chunks - run_chunks}묶음도 이어서 검토해 줘",
                f"Continue reviewing the remaining {total_chunks - run_chunks} chunk(s) of {base_short}..{head_short}",
            ),
            secondary_label=i18n.t("여기서 멈추기", "Stop here"),
            secondary_reply=i18n.t(
                "이번 범위 검토는 여기서 멈추자",
                "Stop the spot review here",
            ),
        )

    scope_badge = f"SPOT · {run_chunks}/{total_chunks}"
    footer_meta = i18n.t(
        f"{run_chunks}/{total_chunks}묶음 · {secs_txt} · 실제 실행",
        f"{run_chunks}/{total_chunks} chunk(s) · {secs_txt} · live probe",
    )
    return ResultCard(
        meta=meta,
        title=title,
        verified_heading=i18n.t("찾은 것", "Found"),
        verified_icon="search",
        verified_summary=verified_summary,
        verified_items=verified_items,
        verified_note=verified_note,
        unverified_primary=unverified_primary,
        unverified_secondary=unverified_secondary,
        decision=decision,
        footer_meta=footer_meta,
        decision_count=decision_count,
        scope_badge=scope_badge,
    )


def render_terminal_card(card: ResultCard, card_path: str) -> str:
    """터미널 · 마크다운 어디서나 한 화면에 읽히는 4칸 요약."""
    badge = (
        i18n.t(f"정할 것 {card.decision_count}개", f"{card.decision_count} to decide")
        if card.decision is not None
        else i18n.t("정할 것 없음", "Nothing to decide")
    )
    lines = [
        i18n.t("── 결과 카드 ──", "── Result Card ──"),
        f"{_clean_text(card.meta)} · {badge}",
        _clean_text(card.title),
        "",
        f"✓ {_clean_text(card.verified_heading)}",
        f"  {_strip_backticks(card.verified_summary)}",
    ]
    for item in card.verified_items:
        lines.append(f"  · {_strip_backticks(item)}")
    if card.verified_note:
        lines.append(f"  {_strip_backticks(card.verified_note)}")
    lines.append("")
    lines.append(i18n.t("! 못 해 본 것", "! Not verified"))
    for item in card.unverified_primary:
        lines.append(f"  · {_strip_backticks(item)}")
    for item in card.unverified_secondary:
        lines.append(f"  · {_strip_backticks(item)}")
    if card.decision is not None:
        lines.append("")
        lines.append(i18n.t("? 정할 것", "? Decision needed"))
        lines.append(f"  {_clean_text(card.decision.question)}")
        lines.append(f"  1. {_clean_text(card.decision.primary_label)}")
        lines.append(f"  2. {_clean_text(card.decision.secondary_label)}")
    lines.append("")
    lines.append(i18n.t(f"카드 HTML: {card_path}", f"Card HTML: {card_path}"))
    return "\n".join(lines)


_HTML_STYLE = """
:root {
  color-scheme: dark;
  --background: #141417;
  --content: #1a1a1f;
  --card: #1f1f24;
  --card-border: #32323a;
  --border: #3a3a44;
  --foreground: #f2f2f5;
  --muted-foreground: #a0a0ab;
  --code-foreground: #9bd4ff;
  --primary: #5b9cf6;
  --primary-foreground: #0d1522;
  --success: #46c98c;
  --warning: #eab308;
}
@media (prefers-color-scheme: light) {
  :root {
    color-scheme: light;
    --background: #f6f7f9;
    --content: #eef0f4;
    --card: #ffffff;
    --card-border: #e1e4ea;
    --border: #d0d5dd;
    --foreground: #14161a;
    --muted-foreground: #5c6370;
    --code-foreground: #1d4ed8;
    --primary: #2563eb;
    --primary-foreground: #ffffff;
    --success: #15803d;
    --warning: #b45309;
  }
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: var(--background); color: var(--foreground); }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Pretendard", "Noto Sans KR", "Malgun Gothic", sans-serif;
  padding: 20px 16px;
  display: flex;
  justify-content: center;
}
.wrap { width: 100%; max-width: 640px; }
.card {
  background: var(--card);
  border: 1px solid var(--card-border);
  border-radius: 16px;
  overflow: hidden;
}
.aurora {
  height: 4px;
  background: linear-gradient(90deg, var(--primary), var(--success), var(--warning));
}
.ticket-head {
  background: var(--content);
  padding: 14px 18px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.meta-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.meta-left { display: flex; align-items: center; gap: 8px; min-width: 0; font-size: 12px; color: var(--muted-foreground); }
.stamp {
  flex-shrink: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  font-weight: 700;
  color: var(--foreground);
}
.meta { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.badge {
  flex-shrink: 0;
  font-size: 12px;
  font-weight: 600;
  padding: 2px 10px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--card);
  color: var(--muted-foreground);
}
.badge-primary {
  border-color: color-mix(in srgb, var(--primary) 38%, transparent);
  background: color-mix(in srgb, var(--primary) 14%, transparent);
  color: var(--primary);
}
h1 { margin: 0; font-size: 17px; line-height: 1.38; font-weight: 650; letter-spacing: -0.01em; }
.ticket-cut { border-top: 1px dashed var(--border); }
.ticket-body {
  padding: 14px 18px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.section { display: flex; flex-direction: column; gap: 6px; }
.sec-title { display: flex; align-items: center; gap: 6px; font-size: 12px; font-weight: 650; color: var(--foreground); }
.sec-title svg { width: 14px; height: 14px; flex-shrink: 0; }
.icon-ok { color: var(--success); }
.icon-search { color: var(--primary); }
.summary { margin: 0; font-size: 13.5px; line-height: 1.5; }
.list { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 6px; }
.list li { display: flex; align-items: flex-start; gap: 9px; font-size: 13px; line-height: 1.48; }
.num {
  flex-shrink: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--content);
  border: 1px solid var(--border);
  color: var(--primary);
}
.item-txt { padding-top: 1px; }
.note { margin: 0; font-size: 12px; line-height: 1.45; color: var(--muted-foreground); }
code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--content);
  color: var(--code-foreground);
}
.callout {
  border-radius: 12px;
  border: 1px dashed color-mix(in srgb, var(--warning) 46%, transparent);
  background: color-mix(in srgb, var(--warning) 8%, transparent);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.callout-title { display: flex; align-items: center; gap: 6px; font-size: 12px; font-weight: 650; color: var(--warning); }
.callout-title svg { width: 14px; height: 14px; flex-shrink: 0; }
.callout-main { margin: 0; font-size: 13px; line-height: 1.45; color: var(--foreground); }
.callout-sub { margin: 0; font-size: 12px; line-height: 1.4; color: var(--muted-foreground); }
.decision {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 2px;
}
.decision-q { font-size: 13px; line-height: 1.45; display: flex; flex-wrap: wrap; gap: 6px; align-items: baseline; }
.decision-q strong { font-size: 12px; font-weight: 650; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; }
button {
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  border-radius: 8px;
  padding: 6px 11px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  transition: opacity 0.12s ease, background 0.12s ease;
}
kbd {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  font-weight: 700;
  padding: 0 5px;
  border-radius: 4px;
  line-height: 1.45;
}
.kbd-p { background: color-mix(in srgb, var(--primary-foreground) 22%, transparent); color: var(--primary-foreground); }
.kbd-g { background: var(--content); border: 1px solid var(--border); color: var(--foreground); }
.btn-primary {
  border: 1px solid transparent;
  background: var(--primary);
  color: var(--primary-foreground);
}
.btn-primary:hover { opacity: 0.9; }
.btn-ghost {
  border: 1px solid var(--border);
  background: transparent;
  color: var(--muted-foreground);
}
.btn-ghost:hover { background: var(--content); color: var(--foreground); }
.footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 8px;
  padding: 0 4px;
  font-size: 12px;
  color: var(--muted-foreground);
}
"""


def render_html_card(card: ResultCard) -> str:
    """외부 리소스 없이 바로 열리는 자체 완결 단일 HTML 카드를 만든다."""
    lang = "en" if i18n.get_lang() == "en" else "ko"
    badge_cls = "badge badge-primary" if card.decision is not None else "badge"
    badge_txt = (
        i18n.t(f"정할 것 {card.decision_count}개", f"{card.decision_count} to decide")
        if card.decision is not None
        else i18n.t("정할 것 없음", "Nothing to decide")
    )
    if card.verified_icon == "search":
        icon_svg = (
            '<svg class="icon-search" viewBox="0 0 16 16" fill="none" aria-hidden="true">'
            '<circle cx="7" cy="7" r="4.5" stroke="currentColor" stroke-width="1.5"/>'
            '<path d="m10.5 10.5 3 3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>'
            "</svg>"
        )
    else:
        icon_svg = (
            '<svg class="icon-ok" viewBox="0 0 16 16" fill="none" aria-hidden="true">'
            '<circle cx="8" cy="8" r="6.5" stroke="currentColor" stroke-width="1.4"/>'
            '<path d="M5.2 8.2 7.1 10.1 10.9 6.2" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>'
            "</svg>"
        )
    warn_svg = (
        '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true">'
        '<path d="M8 2.2 14.1 13H1.9L8 2.2Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/>'
        '<path d="M8 6.2v3.3M8 11.2v.4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>'
        "</svg>"
    )

    items_html = ""
    if card.verified_items:
        rows = "".join(
            f'<li><span class="num">{idx:02d}</span><span class="item-txt">{_format_inline_code_html(it)}</span></li>'
            for idx, it in enumerate(card.verified_items, 1)
        )
        items_html = f'<ul class="list">{rows}</ul>'
    note_html = f'<p class="note">{_format_inline_code_html(card.verified_note)}</p>' if card.verified_note else ""

    unv_main = " · ".join(_format_inline_code_html(x) for x in card.unverified_primary)
    unv_sub_html = (
        f'<p class="callout-sub">{" · ".join(_format_inline_code_html(x) for x in card.unverified_secondary)}</p>'
        if card.unverified_secondary
        else ""
    )

    decision_html = ""
    default_status = i18n.t("정할 것이 없어요. 읽고 바로 넘어가시면 됩니다.", "Nothing to decide.")
    script_html = ""
    if card.decision is not None:
        d = card.decision
        default_status = i18n.t(
            "버튼 클릭 또는 키보드 1 · 2 로 답변 문구를 복사합니다.",
            "Click a button or press 1 / 2 to copy the reply text.",
        )
        copied_label = i18n.t("답변 복사됨 ✓", "Copied ✓")
        copied_status = i18n.t("답변을 복사했어요 ✓", "Reply copied ✓")
        decision_html = (
            '<div class="decision">'
            f'<div class="decision-q"><strong>{html.escape(i18n.t("정할 것", "Decision"))}</strong>'
            f"<span>{_format_inline_code_html(d.question)}</span></div>"
            '<div class="actions">'
            f'<button type="button" class="copy-btn btn-primary" data-key="1" data-copy="{html.escape(d.primary_reply, quote=True)}"><kbd class="kbd-p">1</kbd><span>{html.escape(_clean_text(d.primary_label))}</span></button>'
            f'<button type="button" class="copy-btn btn-ghost" data-key="2" data-copy="{html.escape(d.secondary_reply, quote=True)}"><kbd class="kbd-g">2</kbd><span>{html.escape(_clean_text(d.secondary_label))}</span></button>'
            "</div></div>"
        )
        script_html = (
            "<script>(function(){"
            "var st=document.getElementById('copy-status'),tm=null;"
            "var btns=document.querySelectorAll('.copy-btn');"
            "function fire(b){"
            "var txt=b.dataset.copy||'';"
            "btns.forEach(function(x){x.innerHTML=x.dataset.origHtml;});"
            "if(tm)clearTimeout(tm);"
            "function ok(){b.textContent=" + repr(copied_label) + ";st.textContent=" + repr(copied_status) + ";}"
            "function fb(){st.textContent=txt;}"
            "if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(txt).then(ok).catch(fb);}else{fb();}"
            "tm=setTimeout(function(){b.innerHTML=b.dataset.origHtml;st.textContent=" + repr(default_status) + ";},1800);"
            "}"
            "btns.forEach(function(b){b.dataset.origHtml=b.innerHTML;b.addEventListener('click',function(){fire(b);});});"
            "window.addEventListener('keydown',function(e){"
            "if(e.ctrlKey||e.metaKey||e.altKey)return;"
            "if(e.key!=='1'&&e.key!=='2')return;"
            "var hit=document.querySelector('.copy-btn[data-key=\"'+e.key+'\"]');"
            "if(hit)fire(hit);"
            "});})();</script>"
        )

    page_title = html.escape(_clean_text(card.title))
    unv_heading = html.escape(i18n.t("못 해 본 것", "Not verified"))
    stamp_txt = html.escape(_clean_text(card.scope_badge or ("SPOT" if card.verified_icon == "search" else "CLOSED")))
    return (
        f'<!DOCTYPE html>\n<html lang="{lang}">\n<head>\n'
        '<meta charset="UTF-8"/>\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1.0"/>\n'
        f"<title>{page_title}</title>\n"
        f"<style>{_HTML_STYLE}</style>\n</head>\n<body>\n"
        '<main class="wrap">\n'
        '<section class="card">\n'
        '<div class="aurora"></div>\n'
        '<header class="ticket-head">'
        f'<div class="meta-row"><div class="meta-left"><span class="stamp">{stamp_txt}</span><span>·</span><span class="meta">{html.escape(_clean_text(card.meta))}</span></div>'
        f'<span class="{badge_cls}">{html.escape(badge_txt)}</span></div>'
        f"<h1>{page_title}</h1></header>\n"
        '<div class="ticket-cut"></div>\n'
        '<div class="ticket-body">\n'
        '<div class="section">'
        f'<div class="sec-title">{icon_svg}<span>{html.escape(_clean_text(card.verified_heading))}</span></div>'
        f'<p class="summary">{_format_inline_code_html(card.verified_summary)}</p>'
        f"{items_html}{note_html}</div>\n"
        '<div class="callout">'
        f'<div class="callout-title">{warn_svg}<span>{unv_heading}</span></div>'
        f'<p class="callout-main">{unv_main}</p>{unv_sub_html}</div>\n'
        f"{decision_html}\n"
        "</div>\n"
        "</section>\n"
        f'<footer class="footer"><span id="copy-status">{html.escape(default_status)}</span>'
        f"<span>{html.escape(_clean_text(card.footer_meta))}</span></footer>\n"
        f"</main>\n{script_html}\n</body>\n</html>\n"
    )


def write_card_html(path: Path, card: ResultCard) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html_card(card), encoding="utf-8", newline="\n")
    return path
