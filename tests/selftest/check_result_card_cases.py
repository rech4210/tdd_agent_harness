"""하네스 자기 검사: 4칸 결과 카드(harness/card.py + flow.py close/spot).

RC01  close (검토 지적 수정 + 선택 검사 건너뜀 + 커버리지 미달): reports/card.html + 터미널 카드, 쉬운 이름, 내부 번호 0건
RC02  close (깨끗한 통과, 정할 것 없음): '정할 것 없음', copy 버튼 생략, '못 해 본 것' 비지 않음
RC03  close (--checked / --false-positive 닫기): '정할 것' 섹션과 복사 버튼 표시
RC04  spot --cwd <외부 무설치 저장소> --max-chunks 1: 외부 저장소 무변경, ~/.agent-harness/review/.../card.html 생성 + 아직 안 본 묶음 표시
RC05  close --lang en: 영어 라벨('Nothing to decide', 'Verified', 'Not verified'), 한글 0자
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import git, make_project  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
INTERNAL_CODE_RE = re.compile(r"(?<![A-Za-z0-9_])(?:G(?:[0-7]|[A-Z])|H\d{1,2})(?![A-Za-z0-9_])")

FAKE_REVIEW = r"""
import json, os, sys
a = sys.argv
out = a[a.index("--out") + 1]
mode = os.environ.get("FAKE_REVIEW", "PASS")
rows = ""
if mode == "REVISE":
    rows = "| 1 | 차단 | `bot_defense.py` 방어가 꺼져도 켜짐으로 보인다 | 합치기 전 |\n"
elif mode == "LIMIT":
    rows = "| 1 | 기록 | 동시 요청 시 순서가 바뀔 수 있다 | 여유 있을 때 |\n"
lim = "\n알려진 한계: 실제 운영 DB 부하 시험은 범위 밖이다\n" if mode in ("REVISE", "LIMIT") else ""
open(out, "w", encoding="utf-8").write("| 번호 | 등급 | 내용 | 언제까지 |\n" + rows + lim + "\n판정: " + ("REVISE" if mode == "REVISE" else "PASS") + "\n")
open(out + ".status.json", "w", encoding="utf-8").write(json.dumps({
    "verdict": "REVISE" if mode == "REVISE" else "PASS",
    "session_id": "rc-sess-1",
    "seconds": 42.5,
    "finished_at": "2027-01-02T00:00:00Z",
}))
"""

FAKE_GATES = r"""
import json, os, sys
sys.path.insert(0, "harness")
from events import log_event
a = sys.argv
ids = a[a.index("--only") + 1].split(",")
bad = set(os.environ.get("FAKE_BAD", "").split(",")) - {""}
skip = set(os.environ.get("FAKE_SKIP", "").split(",")) - {""}
gates = {g: (None if g in skip else (g not in bad)) for g in ids}
passed = all(v is True or v is None for k, v in gates.items() if k != "G3")
log_event("gate_run", wo=a[a.index("--wo") + 1], gates=gates, passed=passed, only=ids)
sys.exit(0 if passed else 1)
"""


def _write_junit(repo: Path, tests: list[str]) -> None:
    p = repo / "reports" / "junit.xml"
    p.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f'  <testcase classname="tests.test_app" name="{t}"/>\n' for t in tests)
    p.write_text('<?xml version="1.0" encoding="utf-8"?>\n<testsuite>\n' + body + "</testsuite>\n", encoding="utf-8")


def _extract_card_block(stdout: str, marker: str = "── 결과 카드 ──") -> str:
    idx = stdout.find(marker)
    return stdout[idx:] if idx >= 0 else ""


def _strip_html_tags(text: str) -> str:
    no_script = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    return re.sub(r"<[^>]+>", " ", no_script)


def _setup_harness_repo(base: Path) -> Path:
    repo = make_project(base, "demo_app")
    for d in ("config", "templates", "adapters/tools", "src", "tests"):
        (repo / d).mkdir(parents=True, exist_ok=True)
    (repo / "templates/run-review.md").write_bytes((ROOT / "templates/run-review.md").read_bytes())
    (repo / "adapters/tools/review_run.py").write_text(FAKE_REVIEW, encoding="utf-8")
    (repo / "harness/run_gates.py").write_text(FAKE_GATES, encoding="utf-8")
    (repo / "config/slices.toml").write_text(
        '[slice.WO-01]\ntitle = "결제 영수증 저장하기"\n'
        '[slice.WO-02]\ntitle = "Clean button label fix"\n'
        '[slice.WO-03]\ntitle = "직접 확인 테스트"\n'
        '[slice.WO-04]\ntitle = "Save receipt PDF"\n',
        encoding="utf-8",
    )
    (repo / "config/gates.toml").write_text(
        '[harness]\nflow = "build_first"\n'
        '[[gate]]\nid = "G1"\n'
        '[[gate]]\nid = "G2"\ntest_report = "reports/junit.xml"\n'
        '[[gate]]\nid = "G3"\n'
        '[[gate]]\nid = "G5"\n'
        '[[gate]]\nid = "G7"\n',
        encoding="utf-8",
    )
    (repo / "src/app.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "tests/test_app.py").write_text("def test_fix_ok():\n    assert True\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "setup")
    return repo


def _setup_external_repo(base: Path) -> Path:
    ext = base / "ext_repo"
    ext.mkdir()
    git(ext, "init", "-b", "main")
    git(ext, "config", "user.name", "Tester")
    git(ext, "config", "user.email", "tester@example.invalid")
    (ext / "auth_guard.py").write_text("def check(token):\n    return bool(token)\n", encoding="utf-8")
    (ext / "helper.py").write_text("def fmt(x):\n    return str(x)\n", encoding="utf-8")
    git(ext, "add", "-A")
    git(ext, "commit", "-qm", "init")
    # 2개 파일, 큰 변경으로 묶음 2개 유도 (--max-chunk-lines 15 --max-chunks 1)
    (ext / "auth_guard.py").write_text(
        "def check(token):\n" + "".join(f"    v{i} = token == 'k{i}'\n" for i in range(18)) + "    return v0\n",
        encoding="utf-8",
    )
    (ext / "helper.py").write_text(
        "def fmt(x):\n" + "".join(f"    s{i} = str(x) + '{i}'\n" for i in range(18)) + "    return s0\n",
        encoding="utf-8",
    )
    git(ext, "add", "-A")
    git(ext, "commit", "-qm", "big changes")
    return ext


def main() -> int:
    failed = 0

    def check(name: str, ok: bool, detail: object = "") -> None:
        nonlocal failed
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f" — {str(detail)[-800:]}"))

    with tempfile.TemporaryDirectory(prefix="rc-", ignore_cleanup_errors=True) as td:
        base = Path(td).resolve()
        home = base / "home"
        home.mkdir()
        repo = _setup_harness_repo(base)

        def run(cwd: Path, *args: str, **env_extra: str) -> tuple[int, str]:
            env = {
                **os.environ,
                "HOME": str(home),
                "USERPROFILE": str(home),
                "HARNESS_LIVE_DISABLE": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUTF8": "1",
                **env_extra,
            }
            env.pop("HARNESS_LANG", None)
            p = subprocess.run(
                [sys.executable, "-B", str(repo / "harness/flow.py"), *args],
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=60,
            )
            return p.returncode, p.stdout + p.stderr

        # RC01: 검토 지적 + 선택 검사 건너뜀 + G3 미달
        run(repo, "start", "--slice", "WO-01")
        (repo / "src/app.py").write_text("X = 2\n", encoding="utf-8")
        (repo / "tests/test_app.py").write_text("def test_fix_ok():\n    assert 2 == 2\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "wo01 impl")
        rc_rev, out_rev = run(repo, "review", "--slice", "WO-01", FAKE_REVIEW="REVISE")
        lid = next(ln.split()[1] for ln in out_rev.splitlines() if ln.startswith("- L-"))
        run(repo, "later", "done", lid, "--how", "tests/test_app.py::test_fix_ok")
        _write_junit(repo, ["test_fix_ok"])
        run(repo, "verify", "--slice", "WO-01", FAKE_SKIP="G5", FAKE_BAD="G3")
        rc1, out1 = run(repo, "close", "--slice", "WO-01")
        html1 = (repo / "reports/card.html").read_text(encoding="utf-8") if (repo / "reports/card.html").is_file() else ""
        card1_txt = _extract_card_block(out1)
        vis1 = _strip_html_tags(html1)
        check(
            "RC01 close 카드(지적 수정·건너뛴 검사·커버리지 미달): 쉬운 이름 · 코드 칩 · 내부 번호 0건",
            rc_rev == 10
            and rc1 == 0
            and "결제 영수증 저장하기" in card1_txt
            and "건너뛴 검사: 통합 시험" in vis1
            and "시험이 지나가지 않은 코드가 기준보다 많음" in vis1
            and "실제 운영 DB 부하 시험은 범위 밖이다" in vis1
            and "<code>bot_defense.py</code>" in html1
            and 'class="aurora"' in html1
            and 'class="ticket-cut"' in html1
            and '<span class="num">01</span>' in html1
            and "정할 것 없음" in vis1
            and 'class="copy-btn' not in html1
            and not INTERNAL_CODE_RE.search(card1_txt)
            and not INTERNAL_CODE_RE.search(vis1),
            (card1_txt, vis1[:400]),
        )

        # RC02: 깨끗한 통과 (정할 것 없음, 못 해 본 것 비지 않음)
        run(repo, "start", "--slice", "WO-02")
        (repo / "src/app.py").write_text("X = 3\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "wo02 clean")
        run(repo, "review", "--slice", "WO-02", FAKE_REVIEW="PASS")
        run(repo, "verify", "--slice", "WO-02")
        rc2, out2 = run(repo, "close", "--slice", "WO-02")
        html2 = (repo / "reports/card.html").read_text(encoding="utf-8")
        vis2 = _strip_html_tags(html2)
        card2_txt = _extract_card_block(out2)
        check(
            "RC02 깨끗한 close: 정할 것 없음 · 버튼 생략 · 못 해 본 것 비지 않음",
            rc2 == 0
            and "정할 것 없음" in vis2
            and 'class="copy-btn' not in html2
            and "실제 운영 환경" in vis2
            and "! 못 해 본 것" in card2_txt
            and "? 정할 것" not in card2_txt,
            (card2_txt, vis2[:400]),
        )

        # RC03: --checked / --false-positive 닫기 → 정할 것 + 복사 버튼 표시
        run(repo, "start", "--slice", "WO-03")
        (repo / "src/app.py").write_text("X = 4\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "wo03 checked")
        _, out3_rev = run(repo, "review", "--slice", "WO-03", FAKE_REVIEW="REVISE")
        lid3 = next(ln.split()[1] for ln in out3_rev.splitlines() if ln.startswith("- L-"))
        run(repo, "later", "done", lid3, "--checked", "실제 화면에서 버튼 클릭 후 정상 저장 확인함")
        run(repo, "verify", "--slice", "WO-03")
        rc3, out3 = run(repo, "close", "--slice", "WO-03")
        html3 = (repo / "reports/card.html").read_text(encoding="utf-8")
        vis3 = _strip_html_tags(html3)
        card3_txt = _extract_card_block(out3)
        check(
            "RC03 직접 확인 닫기 close: 정할 것 + 복사 버튼 표시",
            rc3 == 0
            and "정할 것 1개" in vis3
            and "직접 확인 닫기 1건" in vis3
            and 'class="copy-btn btn-primary"' in html3
            and 'class="copy-btn btn-ghost"' in html3
            and 'data-key="1"' in html3
            and 'data-key="2"' in html3
            and "? 정할 것" in card3_txt,
            (card3_txt, vis3[:400]),
        )

        # RC04: spot --cwd 외부 무설치 저장소 --max-chunks 1
        ext = _setup_external_repo(base)
        rc4, out4 = run(
            ext,
            "spot",
            "--cwd", str(ext),
            "--range", "HEAD~1..HEAD",
            "--max-chunk-lines", "15",
            "--max-chunks", "1",
            FAKE_REVIEW="REVISE",
        )
        ext_cards = list((home / ".agent-harness" / "review").rglob("card.html"))
        html4 = ext_cards[0].read_text(encoding="utf-8") if ext_cards else ""
        vis4 = _strip_html_tags(html4)
        card4_txt = _extract_card_block(out4)
        check(
            "RC04 spot 외부 무설치 저장소: 원본 무변경 · 외부 card.html · 지적 + 미검토 묶음 표시",
            rc4 == 10
            and git(ext, "status", "--porcelain") == ""
            and len(ext_cards) == 1
            and "찾은 것" in vis4
            and "아직 안 본 파일 1개" in vis4
            and "<code>bot_defense.py</code>" in html4
            and "정할 것 1개" in vis4
            and 'class="copy-btn btn-primary"' in html4
            and 'data-key="1"' in html4
            and "SPOT · 1/2" in vis4
            and not INTERNAL_CODE_RE.search(card4_txt),
            (ext_cards, git(ext, "status", "--porcelain"), card4_txt),
        )

        # RC05: close --lang en
        run(repo, "start", "--slice", "WO-04")
        (repo / "src/app.py").write_text("X = 5\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "Save receipt PDF")
        run(repo, "review", "--slice", "WO-04", "--lang", "en", FAKE_REVIEW="PASS")
        run(repo, "verify", "--slice", "WO-04", "--lang", "en")
        rc5, out5 = run(repo, "close", "--slice", "WO-04", "--lang", "en")
        html5 = (repo / "reports/card.html").read_text(encoding="utf-8")
        vis5 = _strip_html_tags(html5)
        card5_txt = _extract_card_block(out5, "── Result Card ──")
        check(
            "RC05 close --lang en: 영어 라벨, 한글 0자",
            rc5 == 0
            and "Nothing to decide" in vis5
            and "Verified" in vis5
            and "Not verified" in vis5
            and "Card HTML: reports/card.html" in card5_txt
            and not re.search(r"[\uac00-\ud7a3]", card5_txt)
            and not re.search(r"[\uac00-\ud7a3]", vis5),
            (card5_txt, vis5[:400]),
        )

    print(f"{5 - failed}/5 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
