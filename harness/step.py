"""이 일감의 지금 단계와 다음 할 일 (WO-H329 에서 줄임). 흐름과 규칙은 flow.py 에 있다.

  python harness/step.py --slice <일감> [--json] [--check close] [--lang ko|en]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import flow  # noqa: E402
import i18n  # noqa: E402
import textio  # noqa: E402
from events import read_events  # noqa: E402


def main() -> int:
    textio.configure_stdio()
    raw_argv = list(sys.argv[1:])
    i18n.set_lang(i18n.parse_lang_early(raw_argv))
    ap = argparse.ArgumentParser(description=i18n.t("일감의 단계와 다음 할 일", "Slice stage and next step"))
    ap.add_argument("--slice", required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", choices=["close"], default=None)
    i18n.add_lang_arg(ap)
    args = ap.parse_args(raw_argv)
    i18n.set_lang(args.lang)
    try:
        try:
            events = read_events()
        except (ValueError, OSError) as e:
            raise flow.Stop(i18n.t(
                f"원장(reports/events.jsonl)을 읽을 수 없다: {e}",
                f"Cannot read event ledger (reports/events.jsonl): {e}",
            )) from e
        rc = flow.step_view(args.slice, flow.wo_of(args.slice), events, args.json, args.check)
        if not args.json:
            try:
                print(flow.format_unreviewed_line(flow.unreviewed_summary(events)))
            except Exception:  # noqa: BLE001
                pass
        return rc
    except flow.Stop as e:
        print(f"{i18n.t('멈춤', 'Stopped')}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
