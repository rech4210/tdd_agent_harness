"""처음 한 번 (S7): 클론한 하네스 저장소를 프로젝트로 만든다. 판정은 하지 않는다.

1. config/*.toml 의 <package> 를 프로젝트 패키지 이름으로 바꾼다 (설정은 프로젝트 소유)
2. 어댑터가 scaffold(root, package) 를 제공하면 언어별 프로젝트 골격을 만든다 (있는 파일은 건드리지 않는다)
3. 다음 단계를 안내한다 (doctor → 결정 기록 → 첫 슬라이스)

사용: python harness/init.py --package <이름>
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from adapter_loader import load_adapter
from paths import CONFIG, ROOT
import textio

PLACEHOLDER = "<package>"


def main() -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser()
    ap.add_argument("--package", required=True, help="프로젝트의 최상위 패키지(모듈) 이름")
    args = ap.parse_args()

    changed = []
    for path in sorted(CONFIG.glob("*.toml")):
        text = path.read_text(encoding="utf-8")
        if PLACEHOLDER in text:
            path.write_text(text.replace(PLACEHOLDER, args.package), encoding="utf-8", newline="\n")
            changed.append(path.relative_to(ROOT).as_posix())
    print(f"설정 {len(changed)}개에 패키지 이름 반영: {', '.join(changed) or '(이미 반영됨)'}")

    adapter = load_adapter()
    if hasattr(adapter, "scaffold"):
        made = adapter.scaffold(ROOT, args.package)
        print(f"골격 {len(made)}개 생성: {', '.join(made) or '(이미 있음)'}")
    (ROOT / "reports").mkdir(exist_ok=True)

    # 업그레이드 기준: 클론한 커밋 = 지금 하네스 소유 경로의 상류 판. upgrade.py 가 상류에서 지운 파일을 가려낼 때 쓴다
    record = ROOT / "harness" / "UPSTREAM"
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if not record.exists() and head.returncode == 0:
        record.write_text(head.stdout.strip() + "\n", encoding="utf-8", newline="\n")
        print(f"업그레이드 기준 기록: harness/UPSTREAM = {head.stdout.strip()[:10]}")

    print(
        "\n다음 단계\n"
        "  1. python adapters/python/setup_env.py --dry-run\n"
        "     python adapters/python/setup_env.py       환경 설치 및 doctor.py 자동 점검 (macOS/Linux는 python3)\n"
        "     (수동 재점검은 설치된 가상환경 Python으로 harness/doctor.py 실행)\n"
        "  2. docs/PRODUCT.md 에 목적을 적고, 첫 명세와 config/slices.toml 의 한 칸을 커밋한다\n"
        "  3. python harness/flow.py start --slice <일감>   (다음은 python harness/step.py --slice <일감>)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
