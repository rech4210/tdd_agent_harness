"""이 일감의 지금 단계와 다음 할 일 (WO-H329 에서 줄임). 흐름과 규칙은 flow.py 에 있다.

  python harness/step.py --slice <일감> [--json] [--check close]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import flow  # noqa: E402
import textio  # noqa: E402
from events import read_events  # noqa: E402


def main() -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser(description="일감의 단계와 다음 할 일")
    ap.add_argument("--slice", required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", choices=["close"], default=None)
    args = ap.parse_args()
    try:
        return flow.step_view(args.slice, flow.wo_of(args.slice), read_events(), args.json, args.check)
    except flow.Stop as e:
        print(f"멈춤: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
