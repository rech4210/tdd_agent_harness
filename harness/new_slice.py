"""슬라이스 초안 생성 도구 (WO-H46).

슬라이스마다 리드가 설정 블록 · 배정 · 지시서를 만들 수 있도록 초안을 제공한다.
설정 파일은 사람 소유이므로 config/ 를 직접 수정하지 않는다.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from adapter_loader import harness_settings, load_adapter
from paths import ASSIGNMENTS, ROOT, SLICES
import textio

SLICE_ID_RE = r"([A-Za-z][A-Za-z0-9]*-[A-Za-z]*\d+[a-z]?|(?:S\d+|\d{2,})-[a-z0-9-]+)"


def toml_str(val: str) -> str:
    return json.dumps(val, ensure_ascii=False)


def toml_key(key: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]+", key):
        return key
    return toml_str(key)


def toml_value(val: object) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    elif isinstance(val, str):
        return toml_str(val)
    elif isinstance(val, (int, float)):
        return str(val)
    elif isinstance(val, list):
        return "[" + ", ".join(toml_value(x) for x in val) + "]"
    return toml_str(str(val))


def toml_list(vals: list[str]) -> str:
    return "[" + ", ".join(toml_str(v) for v in vals) + "]"


def format_table_blocks(header_parts: list[str], data: dict) -> list[str]:
    scalars: list[tuple[str, object]] = []
    subtables: list[tuple[str, dict]] = []

    for k, v in data.items():
        if isinstance(v, dict):
            subtables.append((k, v))
        else:
            scalars.append((k, v))

    lines: list[str] = []
    if scalars:
        header = ".".join(toml_key(p) for p in header_parts)
        lines.append(f"\n[{header}]")
        for k, v in scalars:
            lines.append(f"{toml_key(k)} = {toml_value(v)}")

    for k, v in subtables:
        lines.extend(format_table_blocks(header_parts + [k], v))

    return lines


def format_slices_section(
    slice_id: str,
    title: str,
    files: list[str],
    tests: list[str],
    risk: str,
    depends: list[str],
    omit_mutation_config: bool = False,
) -> str:
    adapter = load_adapter()
    draft_fn = getattr(adapter, "mutation_config_draft", None)
    mutation_config = {} if omit_mutation_config or not callable(draft_fn) else draft_fn(files, tests)

    lines = [
        f"[slice.{slice_id}]",
        f"title = {toml_str(title)}",
        f"files = {toml_list(files)}",
        f"risk = {toml_str(risk)}",
        f"depends = {toml_list(depends)}",
    ]
    if mutation_config:
        lines.append(f"\n[slice.{slice_id}.mutation_config]")
        for k, v in mutation_config.items():
            if isinstance(v, list):
                lines.append(f"{k} = {toml_list(v)}")
            elif isinstance(v, str):
                lines.append(f"{k} = {toml_str(v)}")
            elif isinstance(v, bool):
                lines.append(f"{k} = {'true' if v else 'false'}")
            elif isinstance(v, (int, float)):
                lines.append(f"{k} = {v}")

    override_fn = getattr(adapter, "slice_override_draft", None)
    override = override_fn(files, tests) if callable(override_fn) else {}
    if override:
        lines.extend(format_table_blocks(["slice", slice_id, "override"], override))

    return "\n".join(lines) + "\n"



def _clean_role_pairs(data: dict) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    for k, v in data.items():
        if k in ("status", "reason") or not isinstance(v, str):
            continue
        val = v.strip()
        if val:
            cleaned[k] = val
    return cleaned


def format_assignments_section(slice_id: str, last_slice: dict | None) -> tuple[str, str]:
    if not isinstance(last_slice, dict) or not last_slice:
        msg = "# 기존 배정이 없습니다. config/assignments.toml 은 옛 절차용이라 비워 둬도 된다.\n"
        return msg, ""

    role_pairs = _clean_role_pairs(last_slice)
    implementer = str(role_pairs.get("implementer", "")).strip()

    lines = [f"[slice.{slice_id}]", 'status = "open"']
    for k, v in role_pairs.items():
        lines.append(f"{k} = {toml_str(v)}")
    lines.append('reason = "new_slice 초안"')

    return "\n".join(lines) + "\n", implementer


def format_assignments_from_defaults(slice_id: str, defaults: dict) -> tuple[str, str]:
    if not isinstance(defaults, dict) or not defaults:
        msg = "# 기본 배정이 없습니다. config/assignments.toml 은 옛 절차용이라 비워 둬도 된다.\n"
        return msg, ""

    role_pairs = _clean_role_pairs(defaults)
    implementer = str(role_pairs.get("implementer", "")).strip()

    lines = [f"[slice.{slice_id}]", 'status = "open"']
    for k, v in role_pairs.items():
        lines.append(f"{k} = {toml_str(v)}")
    lines.append('reason = "new_slice 초안"')

    return "\n".join(lines) + "\n", implementer


WORK_ORDER_TEMPLATE = ROOT / "templates" / "work-order-implementer.md"
TEMPLATE_COPY_MARKER = "아래부터 복사해서 쓴다."


def _one_line(val: str) -> str:
    return re.sub(r"[\r\n]+", " ", val).strip()


def _replace_required(content: str, old: str, new: str, label: str) -> str:
    if old not in content:
        raise ValueError(f"작업 지시서 템플릿에서 필수 자리표시자를 찾을 수 없습니다: {label}")
    return content.replace(old, new, 1)


def _read_work_order_template() -> str:
    if not WORK_ORDER_TEMPLATE.is_file():
        raise FileNotFoundError(f"구현자 작업 지시서 템플릿이 없습니다: {WORK_ORDER_TEMPLATE}")
    raw = WORK_ORDER_TEMPLATE.read_text(encoding="utf-8")
    if TEMPLATE_COPY_MARKER not in raw:
        raise ValueError(
            f"구현자 작업 지시서 템플릿에 '{TEMPLATE_COPY_MARKER}' 구분선이 없습니다: {WORK_ORDER_TEMPLATE}"
        )
    return raw.split(TEMPLATE_COPY_MARKER, 1)[1].lstrip("\r\n")


def format_work_order(
    slice_id: str,
    title: str,
    files: list[str],
    tests: list[str],
    implementer: str,
    base_tag: str,
    user_quote: str = "",
    decision_reason: str = "",
) -> str:
    tpl = _read_work_order_template()
    agent_val = _one_line(implementer) or "<에이전트>"
    tests_inline = ", ".join(f"`{t}`" for t in tests)
    read_rows = "\n".join(f"| `{t}` | **명세.** 읽기만 한다 |" for t in tests)
    files_block = "\n".join(files)
    user_quote_val = _one_line(user_quote) or '<사용자가 원한 목적 · 취향 원문 또는 "없음">'
    decision_reason_val = _one_line(decision_reason) or "<이 방향을 고른 이유 한 줄 또는 결정 ID>"

    content = tpl
    content = _replace_required(content, "# <슬라이스 ID> <슬라이스 이름> 구현", f"# {slice_id} {title} 구현", "제목")
    content = _replace_required(content, "id: <슬라이스 ID>", f"id: {slice_id}", "id")
    content = _replace_required(content, "agent: <에이전트 이름>", f"agent: {agent_val}", "agent")
    content = _replace_required(
        content,
        "family: <실제 실행 계열>",
        "# family: <실제 실행 계열>",
        "family",
    )
    content = _replace_required(
        content,
        "job: <위임 job 이름>",
        "# job: <위임 job 이름>",
        "job",
    )
    content = _replace_required(content, "base: <기준 태그>", f"base: {base_tag}", "base")
    content = _replace_required(content, "slice: <슬라이스 ID>", f"slice: {slice_id}", "slice")
    content = _replace_required(
        content,
        "feedback: python harness/run_gates.py --feedback --role implementer --base <ID>-base --wo <ID>",
        f"feedback: python harness/run_gates.py --feedback --role implementer --base {base_tag} --slice {slice_id} --wo {slice_id}",
        "feedback",
    )
    content = _replace_required(content, "max_rounds: <N>", "max_rounds: 3", "max_rounds")
    content = _replace_required(
        content,
        "`<테스트 파일 경로>`의 테스트가 전부 통과하는 제품 코드를 쓴다.",
        f"{tests_inline}의 테스트가 전부 통과하는 제품 코드를 쓴다.",
        "목표 테스트 경로",
    )
    content = _replace_required(
        content,
        '- **사용자가 한 말**: <사용자가 원한 목적 · 취향 원문 또는 "없음">',
        f"- **사용자가 한 말**: {user_quote_val}",
        "사용자가 한 말",
    )
    content = _replace_required(
        content,
        "- **결정한 이유 한 줄**: <이 방향을 고른 이유 한 줄 또는 결정 ID>",
        f"- **결정한 이유 한 줄**: {decision_reason_val}",
        "결정한 이유 한 줄",
    )

    old_read_rows = "\n".join([
        "| `<테스트 파일 경로>` | **명세.** 읽기만 한다 |",
        "| `<공통 픽스처 · 다른 테스트>` | 이미 구현된 부분의 명세. 읽기만 한다 |",
        "| `<구조 규칙 테스트>` | 레이어 규칙. 읽기만 한다 |",
        "| `<기존 소스 경로>` | 사용할 수 있다 |",
    ])
    content = _replace_required(content, old_read_rows, read_rows, "읽기 목록 표")

    old_write_block = "\n".join([
        "<새 파일 경로>        (새 파일)",
        "<기존 파일 경로>      (<무엇을 추가하나>. 기존 내용은 바꾸지 않는다)",
    ])
    content = _replace_required(content, old_write_block, files_block, "쓸 수 있는 파일 블록")

    content = _replace_required(
        content,
        "python harness/run_gates.py --role implementer --base <기준 태그> --slice <슬라이스 ID> --cause implementer|test|harness",
        f"python harness/run_gates.py --role implementer --base {base_tag} --slice {slice_id} --wo {slice_id} --cause implementer|test|harness",
        "완료 조건 명령",
    )
    return content.rstrip() + "\n"


def make_config_draft(slices_sec: str, assign_sec: str) -> str:
    commented_assign = "\n".join(
        f"# {line}" if line.strip() and not line.startswith("#") else line
        for line in assign_sec.strip().splitlines()
    )
    return f"{slices_sec.strip()}\n\n# config/assignments.toml\n{commented_assign}\n"


def main() -> int:
    textio.configure_stdio()
    ap = argparse.ArgumentParser(description="슬라이스 초안 생성 도구")
    ap.add_argument("--slice", required=True, help="슬라이스 ID")
    ap.add_argument("--title", required=True, help="일감 이름. 끝나면 사용자가 무엇을 할 수 있는지 25자 안팎의 쉬운 말로 적는다. 뜻이 분명해지거나 검색에 도움이 되는 기술 용어와 제품명은 살린다. 자세한 구현은 작업 지시서에 적는다 (예: 워크트리별로 진행 상황 보기)")
    ap.add_argument("--files", required=True, help="소스 파일 목록 (쉼표 구분)")
    ap.add_argument("--tests", required=True, help="테스트 파일 목록 (쉼표 구분)")
    ap.add_argument("--risk", required=True, help="위험도 (low|medium|high)")
    ap.add_argument("--depends", default="", help="의존 슬라이스 목록 (쉼표 구분)")
    ap.add_argument("--omit-mutation-config", action="store_true", help="변이 설정 절을 생략 (실행기가 files · override.G2 에서 자동 도출)")
    ap.add_argument("--user-quote", default="", help="사용자가 한 말 (목적 · 취향 원문. 우회 사례 · 방어 기록 제외)")
    ap.add_argument("--decision-reason", default="", help="결정한 이유 한 줄 (우회 사례 · 방어 기록 제외)")
    ap.add_argument("--write", action="store_true", help="초안 파일 생성")
    args = ap.parse_args()

    # E01 유효성 검사
    if not re.fullmatch(SLICE_ID_RE, args.slice):
        print(f"오류: 슬라이스 ID 형식이 올바르지 않습니다: {args.slice}", file=sys.stderr)
        return 2

    slices_data: dict = {}
    if SLICES.is_file():
        try:
            slices_data = tomllib.loads(SLICES.read_text(encoding="utf-8")).get("slice", {})
        except Exception as err:
            # 깨진 설정을 빈 설정으로 보면 중복 ID · depends 검사가 사라진다 (리드 보정, E02)
            print(f"오류: config/slices.toml 을 읽을 수 없습니다: {err}", file=sys.stderr)
            return 2

    if args.slice in slices_data:
        print(f"오류: 이미 존재하는 슬라이스 ID 입니다: {args.slice}", file=sys.stderr)
        return 2

    depends_list: list[str] = []
    if args.depends:
        depends_list = [d.strip() for d in args.depends.split(",") if d.strip()]
        for dep in depends_list:
            if dep not in slices_data:
                print(f"오류: 존재하지 않는 depends 슬라이스 입니다: {dep}", file=sys.stderr)
                return 2

    if args.risk not in ("low", "medium", "high"):
        print(f"오류: --risk 는 low, medium, high 중 하나여야 합니다: {args.risk}", file=sys.stderr)
        return 2

    files_list = [f.strip() for f in args.files.split(",") if f.strip()]
    if not files_list:
        print("오류: --files 가 비어 있습니다", file=sys.stderr)
        return 2

    tests_list = [t.strip() for t in args.tests.split(",") if t.strip()]
    if not tests_list:
        print("오류: --tests 가 비어 있습니다", file=sys.stderr)
        return 2

    # --write 시 대상 파일 경로
    wo_path = ROOT / "work_orders" / f"{args.slice}.md"
    cfg_draft_path = ROOT / "reports" / f"{args.slice}-config-draft.toml"

    # 섹션 내용 생성 (implementer 배정 여부를 먼저 확인해야 --write 중복 검사 범위를 정할 수 있다)
    slices_sec = format_slices_section(
        slice_id=args.slice,
        title=args.title,
        files=files_list,
        tests=tests_list,
        risk=args.risk,
        depends=depends_list,
        omit_mutation_config=bool(args.omit_mutation_config),
    )

    state_data: dict | None = None
    state_file = ROOT / "config" / "role-state.json"
    if state_file.is_file():
        try:
            parsed_state = json.loads(state_file.read_text(encoding="utf-8"))
            if not isinstance(parsed_state, dict):
                raise ValueError("role-state.json 최상위 구조가 객체가 아닙니다")
            state_data = parsed_state
        except Exception as err:
            print(f"오류: 역할 상태 파일 읽기 실패: {err}", file=sys.stderr)
            return 2
        import role_state

        chk = role_state.check(ROOT)
        if chk != 0:
            print("오류: 활성 역할 상태 정합성 검사 실패 (config/role-state.json 확인 필요 — 옛 roles.py 는 제거됨)", file=sys.stderr)
            return 2

    asg_data: dict = {}
    if ASSIGNMENTS.is_file():
        try:
            parsed_asg = tomllib.loads(ASSIGNMENTS.read_text(encoding="utf-8")).get("slice", {})
            asg_data = parsed_asg if isinstance(parsed_asg, dict) else {}
        except Exception:
            asg_data = {}

    target_asg = asg_data.get(args.slice)
    if isinstance(target_asg, dict):
        if "implementer" in target_asg:
            raw_impl = target_asg.get("implementer")
            if not isinstance(raw_impl, str) or not raw_impl.strip():
                print(
                    f"오류: config/assignments.toml 의 [slice.{args.slice}] implementer 값이 비어 있습니다 "
                    f"(리드 직접 구현이면 implementer 키를 삭제하고, 위임이면 등록된 에이전트를 지정하세요)",
                    file=sys.stderr,
                )
                return 2
            implementer = raw_impl.strip()
        else:
            implementer = ""
        assign_sec = f"# config/assignments.toml 에 이미 [slice.{args.slice}] 배정이 있습니다.\n"
    elif state_data is not None:
        defaults = state_data.get("default_assignments", {})
        assign_sec, implementer = format_assignments_from_defaults(args.slice, defaults)
    else:
        sys.stderr.write("안내: 활성 역할 상태(config/role-state.json)가 없어 기존 슬라이스 배정을 참고합니다 (옛 roles.py 는 제거됨).\n")
        last_slice = list(asg_data.values())[-1] if asg_data else None
        assign_sec, implementer = format_assignments_section(args.slice, last_slice)

    # 잠금이 없는 흐름에서는 잠긴 시험을 전제로 한 지시서를 만들지 않는다 (AGENTS.md 4절)
    has_impl = bool(implementer.strip()) and harness_settings().get("flow") != "build_first"

    # --write 시 대상 파일 중복 검사 (덮어쓰기 금지)
    if args.write:
        if has_impl:
            if wo_path.exists() or cfg_draft_path.exists():
                print("오류: 대상 파일이 이미 존재합니다 (덮어쓰기 금지)", file=sys.stderr)
                return 2
        else:
            if cfg_draft_path.exists():
                print("오류: 대상 파일이 이미 존재합니다 (덮어쓰기 금지)", file=sys.stderr)
                return 2

    stdout_text = (
        f"### config/slices.toml\n{slices_sec}\n"
        f"### config/assignments.toml\n{assign_sec}\n"
    )

    wo_sec: str | None = None
    if has_impl:
        pattern = harness_settings().get("base_tag", "{compact}-base")
        compact = args.slice.lower().replace("-", "")
        base_tag = pattern.format(compact=compact, wo=args.slice)

        try:
            wo_sec = format_work_order(
                slice_id=args.slice,
                title=args.title,
                files=files_list,
                tests=tests_list,
                implementer=implementer,
                base_tag=base_tag,
                user_quote=args.user_quote,
                decision_reason=args.decision_reason,
            )
        except (FileNotFoundError, ValueError) as err:
            print(f"오류: {err}", file=sys.stderr)
            return 2
        stdout_text += f"### work_orders/{args.slice}.md\n{wo_sec}\n"
    else:
        sys.stderr.write(
            "안내: 다음 — 명세와 이 등록을 커밋하고 " + f"python harness/flow.py start --slice {args.slice}\n"
            if harness_settings().get("flow") == "build_first" else
            f"안내: implementer 배정이 없어 위임용 작업 지시서 초안(work_orders/{args.slice}.md)을 생성하지 않습니다 (리드 직접 구현).\n"
        )

    sys.stdout.write(stdout_text)

    if args.write:
        draft_toml = make_config_draft(slices_sec, assign_sec)

        cfg_draft_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_draft_path.write_text(draft_toml, encoding="utf-8", newline="\n")

        if has_impl and wo_sec is not None:
            wo_path.parent.mkdir(parents=True, exist_ok=True)
            wo_path.write_text(wo_sec.strip() + "\n", encoding="utf-8", newline="\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
