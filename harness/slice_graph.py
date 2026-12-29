"""일감 그래프 SOT 검증 · 병렬 근거 · 다이어그램 도구 (WO-H205).

작업 트리의 config/slices.toml(사람 소유 H10)을 읽기만 하고 쓰지 않는다.
표준 라이브러리만 사용한다.

사용:
  python harness/slice_graph.py check [--slice ID] [--base REV] [--json]
  python harness/slice_graph.py plan [--done ID,...] [--json]
  python harness/slice_graph.py diagram [--slice ID] [--base REV]
"""

from __future__ import annotations

import argparse
import ast
import json
import posixpath
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

try:
    from arch import file_in_any_layer
    import textio
except ImportError:
    from harness.arch import file_in_any_layer
    from harness import textio

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
SLICES_FILE = ROOT / "config" / "slices.toml"


@dataclass
class Contract:
    provider: str
    name: str
    files: list[str]
    version: int | str | None = None
    locked: str = ""

    @property
    def ref(self) -> str:
        return f"{self.provider}.{self.name}"


@dataclass
class SliceSpec:
    sid: str
    title: str = ""
    wo: str | None = None
    files: list[str] = field(default_factory=list)
    depends: list[str] = field(default_factory=list)
    why: dict[str, str] = field(default_factory=dict)
    uses: list[str] = field(default_factory=list)
    shared: list[str] = field(default_factory=list)
    integration: bool = False
    hold: str | None = None
    contracts: dict[str, Contract] = field(default_factory=dict)

    @property
    def contract_files(self) -> list[str]:
        out: list[str] = []
        for c in self.contracts.values():
            out.extend(c.files)
        return out


LOCK_RE = re.compile(r"[0-9a-fA-F]{7,40}")


def norm_path(path_str: str) -> str:
    s = path_str.strip().replace("\\", "/")
    return posixpath.normpath(s) if s else s


def bad_decl_path(path_str: str) -> bool:
    """선언 경로가 저장소 밖(절대 · ..)이거나 비어 있으면 참 (r1 #5)."""
    s = norm_path(path_str)
    return (not s or s == "." or s.startswith("/") or s == ".." or s.startswith("../")
            or bool(re.match(r"^[A-Za-z]:", s)))


def node_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", raw)


def escape_mermaid(text: str) -> str:
    return text.replace('"', "'").replace("\r", " ").replace("\n", " ").strip()


def run_git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def resolve_commit(rev: str) -> str | None:
    r = run_git("rev-parse", "--verify", f"{rev}^{{commit}}")
    if r.returncode != 0:
        return None
    return r.stdout.strip()


def git_changed_files(base_sha: str) -> list[str]:
    changed: set[str] = set()
    # --no-renames: 이름 바꿈의 원래 경로도 센다 (r1 #1). --cached: 스테이지에만 있는 변경도 센다 (r1 #4②)
    for extra in ((), ("--cached",)):
        r1 = run_git("-c", "core.quotepath=false", "diff", *extra, "--no-renames", "--name-only", "-z", base_sha)
        if r1.returncode == 0:
            for item in r1.stdout.split("\0"):
                if item:
                    changed.add(norm_path(item))
    r2 = run_git("-c", "core.quotepath=false", "ls-files", "--others", "--exclude-standard", "-z")
    if r2.returncode == 0:
        for item in r2.stdout.split("\0"):
            if item:
                changed.add(norm_path(item))
    return sorted(changed)


def contract_file_changed(locked_sha: str, rel_path: str) -> bool:
    in_rev = run_git("cat-file", "-e", f"{locked_sha}:{rel_path}").returncode == 0
    in_wt = (ROOT / rel_path).exists()
    if not in_rev or not in_wt:
        # 잠금 커밋에 계약 파일이 없으면(경로 오타 · 스텁 전 해시) 막는다 (r1 #4①)
        return True
    if run_git("diff", "--quiet", locked_sha, "--", rel_path).returncode != 0:
        return True
    return run_git("diff", "--quiet", "--cached", locked_sha, "--", rel_path).returncode != 0


def load_graph() -> tuple[dict[str, SliceSpec], dict[str, Contract], list[str], bool]:
    """config/slices.toml 을 읽어 (slices, contracts, errors, has_declarations) 를 돌려준다."""
    if not SLICES_FILE.is_file():
        return {}, {}, [], False
    try:
        raw = tomllib.loads(SLICES_FILE.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        return {}, {}, [f"선언 오류: config/slices.toml 파싱 실패 ({e})"], True

    if "slice" not in raw:
        return {}, {}, [], False
    raw_slices = raw["slice"]
    if not isinstance(raw_slices, dict):
        return {}, {}, ["선언 오류: config/slices.toml 의 [slice] 가 테이블이 아닙니다"], True
    if not raw_slices:
        return {}, {}, [], False

    slices: dict[str, SliceSpec] = {}
    contracts: dict[str, Contract] = {}
    errors: list[str] = []

    for sid, sdata in raw_slices.items():
        if not isinstance(sdata, dict):
            errors.append(f"선언 오류: [slice.{sid}] 가 테이블이 아닙니다")
            continue

        title = str(sdata.get("title", "") or "")
        wo_raw = sdata.get("wo")
        wo_val = wo_raw.strip() if isinstance(wo_raw, str) and wo_raw.strip() else None

        files_raw = sdata.get("files", [])
        if not isinstance(files_raw, list) or not all(isinstance(x, str) for x in files_raw):
            errors.append(f"선언 오류: {sid} 의 files 는 문자열 목록이어야 합니다")
            files_list: list[str] = []
        else:
            files_list = [norm_path(x) for x in files_raw]
            for x in files_raw:
                if bad_decl_path(x):
                    errors.append(f"선언 오류: {sid} 의 files 경로 '{x}' 는 저장소 안 상대 경로여야 합니다")

        depends_raw = sdata.get("depends", [])
        if not isinstance(depends_raw, list) or not all(isinstance(x, str) for x in depends_raw):
            errors.append(f"선언 오류: {sid} 의 depends 는 문자열 목록이어야 합니다")
            depends_list: list[str] = []
        else:
            depends_list = list(depends_raw)

        why_raw = sdata.get("why", {})
        if not isinstance(why_raw, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in why_raw.items()
        ):
            errors.append(f"선언 오류: {sid} 의 why 는 문자열 맵이어야 합니다")
            why_map: dict[str, str] = {}
        else:
            why_map = dict(why_raw)

        uses_raw = sdata.get("uses", [])
        if not isinstance(uses_raw, list) or not all(isinstance(x, str) for x in uses_raw):
            errors.append(f"선언 오류: {sid} 의 uses 는 문자열 목록이어야 합니다")
            uses_list: list[str] = []
        else:
            uses_list = list(uses_raw)

        shared_raw = sdata.get("shared", [])
        if not isinstance(shared_raw, list) or not all(isinstance(x, str) for x in shared_raw):
            errors.append(f"선언 오류: {sid} 의 shared 는 문자열 목록이어야 합니다")
            shared_list: list[str] = []
        else:
            shared_list = [norm_path(x) for x in shared_raw]
            for x in shared_raw:
                if bad_decl_path(x):
                    errors.append(f"선언 오류: {sid} 의 shared 경로 '{x}' 는 저장소 안 상대 경로여야 합니다")

        integ_raw = sdata.get("integration", False)
        if not isinstance(integ_raw, bool):
            errors.append(f"선언 오류: {sid} 의 integration 은 불리언이어야 합니다")
            integration = False
        else:
            integration = integ_raw

        hold_raw = sdata.get("hold")
        if hold_raw is not None and not (isinstance(hold_raw, str) and hold_raw.strip()):
            # (r1 H201-08) 빈 hold 는 보류인지 해제인지 알 수 없다 — 줄을 지우거나 이유를 적는다
            errors.append(f"선언 오류: [slice.{sid}].hold 는 비어 있지 않은 문자열이어야 합니다(해제는 줄을 지움)")
            hold_val: str | None = None
        else:
            hold_val = hold_raw.strip() if hold_raw else None

        c_map: dict[str, Contract] = {}
        contracts_raw = sdata.get("contract", {})
        if not isinstance(contracts_raw, dict):
            errors.append(f"선언 오류: {sid} 의 contract 는 테이블이어야 합니다")
        else:
            for cname, cdata in contracts_raw.items():
                ref = f"{sid}.{cname}"
                if not isinstance(cdata, dict):
                    errors.append(f"선언 오류: 계약 '{ref}' 가 테이블이 아닙니다")
                    continue
                cfiles_raw = cdata.get("files")
                if (
                    not isinstance(cfiles_raw, list)
                    or len(cfiles_raw) == 0
                    or not all(isinstance(x, str) and x.strip() for x in cfiles_raw)
                ):
                    errors.append(f"선언 오류: 계약 '{ref}' 의 files 가 비어 있습니다")
                    continue
                cfiles = [norm_path(x) for x in cfiles_raw]
                for x in cfiles_raw:
                    if bad_decl_path(x):
                        errors.append(f"선언 오류: 계약 '{ref}' 의 files 경로 '{x}' 는 저장소 안 상대 경로여야 합니다")

                ver_raw = cdata.get("version")
                if ver_raw is not None and (isinstance(ver_raw, bool) or not isinstance(ver_raw, (int, str))):
                    errors.append(f"선언 오류: 계약 '{ref}' 의 version 은 정수 또는 문자열이어야 합니다")
                    ver: int | str | None = None
                else:
                    ver = ver_raw

                locked_raw = cdata.get("locked", "")
                if locked_raw is None:
                    locked_str = ""
                elif not isinstance(locked_raw, str):
                    errors.append(f"선언 오류: 계약 '{ref}' 의 locked 는 문자열이어야 합니다")
                    locked_str = ""
                else:
                    locked_str = locked_raw.strip()
                    if locked_str and not LOCK_RE.fullmatch(locked_str):
                        # HEAD · 브랜치 · ~ ^ 는 커밋마다 움직여 잠금이 무력해진다 (r1 #3)
                        errors.append(f"선언 오류: 계약 '{ref}' 의 locked '{locked_str}' 는 커밋 해시(16 진 7 ~ 40 자리)여야 합니다"
                                      " — HEAD · 브랜치 · 태그 · ~ ^ 는 움직인다")

                c_obj = Contract(
                    provider=sid,
                    name=cname,
                    files=cfiles,
                    version=ver,
                    locked=locked_str,
                )
                c_map[cname] = c_obj
                contracts[ref] = c_obj

        slices[sid] = SliceSpec(
            sid=sid,
            title=title,
            wo=wo_val,
            files=files_list,
            depends=depends_list,
            why=why_map,
            uses=uses_list,
            shared=shared_list,
            integration=integration,
            hold=hold_val,
            contracts=c_map,
        )

    for sid, spec in slices.items():
        dep_set = set(spec.depends)
        for dep in spec.depends:
            if dep not in slices:
                errors.append(f"선언 오류: {sid} 의 depends '{dep}' 가 slices.toml 에 없습니다")
        for wk in spec.why:
            if wk not in dep_set:
                errors.append(f"선언 오류: {sid} 의 why 키 '{wk}' 가 depends 에 없습니다")
        for ref in spec.uses:
            if ref not in contracts:
                errors.append(f"선언 오류: {sid} 의 uses 계약 '{ref}' 가 정의되지 않았습니다")

    return slices, contracts, errors, True


def dependency_adj(slices: dict[str, SliceSpec], contracts: dict[str, Contract]) -> dict[str, list[str]]:
    adj: dict[str, list[str]] = {}
    for sid, spec in slices.items():
        targets: list[str] = []
        seen: set[str] = set()
        for dep in spec.depends:
            if dep not in seen:
                seen.add(dep)
                targets.append(dep)
        for ref in spec.uses:
            prov = contracts[ref].provider
            if prov not in seen:
                seen.add(prov)
                targets.append(prov)
        adj[sid] = targets
    return adj


def find_cycles(slices: dict[str, SliceSpec], contracts: dict[str, Contract]) -> list[list[str]]:
    adj = dependency_adj(slices, contracts)
    order_idx = {sid: i for i, sid in enumerate(slices)}

    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = index
        lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)

        for w in adj.get(v, []):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])

        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            sccs.append(comp)

    for sid in slices:
        if sid not in indices:
            strongconnect(sid)

    cycles: list[list[str]] = []
    for comp in sccs:
        if len(comp) == 1:
            u = comp[0]
            if u in adj.get(u, []):
                cycles.append([u, u])
            continue
        comp_set = set(comp)
        comp_sorted = sorted(comp, key=lambda x: order_idx[x])
        start = comp_sorted[0]
        walk: list[str] = [start]
        visited = {start}
        cur = start
        while True:
            nxt = next((w for w in adj.get(cur, []) if w in comp_set and w not in visited), None)
            if nxt is None:
                break
            walk.append(nxt)
            visited.add(nxt)
            cur = nxt
        for extra in comp_sorted:
            if extra not in visited:
                walk.append(extra)
        walk.append(start)
        cycles.append(walk)

    cycles.sort(key=lambda c: order_idx[c[0]])
    return cycles


def find_invasions(
    slices: dict[str, SliceSpec],
    slice_id: str,
    base_sha: str,
) -> list[dict]:
    me = slices[slice_id]
    my_allowed = set(me.files) | set(me.shared) | set(me.contract_files)

    other_owned: dict[str, set[str]] = {}
    for oid, ospec in slices.items():
        if oid == slice_id:
            continue
        other_owned[oid] = set(ospec.files) | set(ospec.contract_files)

    changed = git_changed_files(base_sha)
    out: list[dict] = []
    for rel in changed:
        if rel in my_allowed:
            continue
        owners = [oid for oid, owned in other_owned.items() if rel in owned]
        if owners:
            out.append(
                {
                    "kind": "invasion",
                    "slice": slice_id,
                    "file": rel,
                    "owners": owners,
                    "owner": owners[0],
                    "detail": f"파일 침범: '{rel}' 는 {', '.join(owners)} 소유입니다 ({slice_id} 선언에 없음)",
                }
            )
    return out


def transitive_closure(start: str, adj: dict[str, list[str]]) -> set[str]:
    visited: set[str] = set()
    queue = list(adj.get(start, []))
    while queue:
        cur = queue.pop(0)
        if cur in visited:
            continue
        visited.add(cur)
        for nxt in adj.get(cur, []):
            if nxt not in visited:
                queue.append(nxt)
    return visited


def extract_import_candidates(py_path: Path, rel_file: str) -> list[str]:
    try:
        src = py_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel_file)
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return []

    candidates: list[str] = []
    parent_parts = Path(rel_file).parent.parts
    if parent_parts == (".",):
        parent_parts = ()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name:
                    candidates.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module:
                    candidates.append(node.module)
                    for alias in node.names:
                        if alias.name and alias.name != "*":
                            candidates.append(f"{node.module}.{alias.name}")
            else:
                up = node.level - 1
                if up > len(parent_parts):
                    continue
                base_parts = parent_parts[: len(parent_parts) - up] if up else parent_parts
                mod_parts = tuple(node.module.split(".")) if node.module else ()
                full_base = base_parts + mod_parts
                if full_base:
                    base_str = ".".join(full_base)
                    candidates.append(base_str)
                    for alias in node.names:
                        if alias.name and alias.name != "*":
                            candidates.append(f"{base_str}.{alias.name}")
                else:
                    for alias in node.names:
                        if alias.name and alias.name != "*":
                            candidates.append(alias.name)
    return candidates


def match_module_to_file(mod: str, rel_file: str) -> bool:
    mod_path = mod.replace(".", "/")
    for suf in (f"{mod_path}.py", f"{mod_path}/__init__.py"):
        if rel_file == suf or rel_file.endswith("/" + suf):
            return True
    return False


def find_import_warnings(
    slices: dict[str, SliceSpec],
    contracts: dict[str, Contract],
    target_slice_id: str | None,
) -> list[dict]:
    adj = dependency_adj(slices, contracts)
    if target_slice_id:
        targets = [target_slice_id]
    else:
        # 전체 점검에서는 이미 종료된 슬라이스의 현재 HEAD AST 가 이후 슬라이스를 import 해 생기는 거짓 경고를 제외한다
        pat = _closed_tag_pattern()
        targets = [sid for sid, spec in slices.items() if not _is_closed_slice(sid, spec, pat)]
    warnings: list[dict] = []
    seen_warn: set[tuple[str, str, str, str]] = set()

    owner_files: list[tuple[str, list[str]]] = []
    for sid, spec in slices.items():
        all_f = list(dict.fromkeys(spec.files + spec.contract_files))
        owner_files.append((sid, all_f))

    for sid in targets:
        spec = slices[sid]
        allowed_providers = transitive_closure(sid, adj)
        allowed_providers.add(sid)
        for rel_file in spec.files:
            if not rel_file.endswith(".py"):
                continue
            py_path = ROOT / rel_file
            if not py_path.is_file():
                continue
            candidates = extract_import_candidates(py_path, rel_file)
            for mod in candidates:
                owners = [oid for oid, ofiles in owner_files if any(match_module_to_file(mod, of) for of in ofiles)]
                # 여러 슬라이스가 함께 선언한 파일: 주인 중 하나라도 선언된 공급자(또는 자기)면 경고하지 않는다 (리드 보정)
                if any(o in allowed_providers for o in owners):
                    continue
                for other_id in owners:
                    key = (sid, other_id, rel_file, mod)
                    if key in seen_warn:
                        continue
                    seen_warn.add(key)
                    warnings.append(
                        {
                            "kind": "import",
                            "from": sid,
                            "to": other_id,
                            "file": rel_file,
                            "module": mod,
                            "detail": f"미선언 import: {sid} ({rel_file}) -> {other_id} (모듈 {mod})",
                        }
                    )
    return warnings


def _g1_src_dir() -> str:
    gates_file = ROOT / "config" / "gates.toml"
    if not gates_file.is_file():
        return "src"
    try:
        doc = tomllib.loads(gates_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return "src"
    gates = doc.get("gate", [])
    if isinstance(gates, list):
        for g in gates:
            if not isinstance(g, dict):
                continue
            if g.get("kind") == "architecture" or g.get("id") == "G1":
                src_val = g.get("src")
                if isinstance(src_val, str) and src_val.strip():
                    return norm_path(src_val)
    return "src"


def find_layer_warnings(
    slices: dict[str, SliceSpec],
    target_slice_id: str | None,
) -> list[dict]:
    arch_path = ROOT / "config" / "architecture.toml"
    if not arch_path.is_file():
        return []
    try:
        doc = tomllib.loads(arch_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []
    arch_cfg = doc.get("architecture", {})
    if not isinstance(arch_cfg, dict) or not arch_cfg.get("package"):
        return []
    package = str(arch_cfg["package"])
    src_dir = _g1_src_dir()
    src_prefix = "" if src_dir in ("", ".") else src_dir.rstrip("/") + "/"
    targets = [target_slice_id] if target_slice_id else list(slices.keys())
    warnings: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for sid in targets:
        spec = slices[sid]
        for rel in spec.files:
            rel_norm = norm_path(rel)
            key = (sid, rel_norm)
            if key in seen:
                continue
            seen.add(key)
            if src_prefix and rel_norm.startswith(src_prefix):
                rel_under_src = rel_norm[len(src_prefix):]
            else:
                rel_under_src = rel_norm
            if rel_under_src.startswith(package + "/") and not file_in_any_layer(rel_under_src, arch_cfg):
                warnings.append(
                    {
                        "kind": "layer",
                        "slice": sid,
                        "file": rel_norm,
                        "detail": f"[레이어] {rel_norm} — config/architecture.toml 에 레이어가 없습니다 (레이어 추가 = 사람 결정)",
                    }
                )
    return warnings


def emit_error(errors: list[str], as_json: bool) -> int:
    msg = "\n".join(errors)
    if as_json:
        print(json.dumps({"error": msg, "errors": errors}, ensure_ascii=False, indent=2))
    else:
        print(msg, file=sys.stderr)
    return 2


def cmd_check(args: argparse.Namespace) -> int:
    slice_id = (args.slice or "").strip() or None
    base_rev = (args.base or "").strip() or None
    slices, contracts, errors, has_decl = load_graph()

    if not has_decl:
        doc = {"slice": slice_id, "blocked": [], "warnings": []}
        if args.as_json:
            print(json.dumps(doc, ensure_ascii=False, indent=2))
        else:
            print("선언 없음 (config/slices.toml 없음 또는 [slice] 비어 있음) — 통과")
        return 0

    if slice_id is not None and slice_id not in slices:
        errors.append(f"선언 오류: 슬라이스 '{slice_id}' 가 config/slices.toml 에 없습니다")

    if errors:
        return emit_error(errors, args.as_json)

    base_sha: str | None = None
    if slice_id and base_rev:
        base_sha = resolve_commit(base_rev)
        if base_sha is None:
            return emit_error([f"선언 오류: 기준 커밋 '{base_rev}' 를 찾을 수 없습니다"], args.as_json)

    blocked: list[dict] = []

    for cyc in find_cycles(slices, contracts):
        blocked.append(
            {
                "kind": "cycle",
                "slices": cyc[:-1],
                "path": cyc,
                "detail": f"순환 의존: {' → '.join(cyc)}",
            }
        )

    # 슬라이스 판정은 자기 uses 만, 전체 판정(슬라이스 없음)은 모든 uses (r1 #2)
    for sid, spec in ([(slice_id, slices[slice_id])] if slice_id else list(slices.items())):
        for ref in spec.uses:
            c = contracts[ref]
            if not c.locked:
                blocked.append(
                    {
                        "kind": "unlocked",
                        "slice": sid,
                        "contract": ref,
                        "detail": f"{sid} 가 쓰는 계약 '{ref}' 가 잠겨 있지 않습니다 (locked 없음)",
                    }
                )

    for ref, c in contracts.items():
        if not c.locked:
            continue
        locked_sha = resolve_commit(c.locked)
        if locked_sha is not None and not locked_sha.lower().startswith(c.locked.lower()):
            locked_sha = None  # 해시처럼 보이는 다른 이름(태그 · 브랜치)이 가리키는 커밋은 쓰지 않는다
        if locked_sha is None:
            blocked.append(
                {
                    "kind": "lock_missing",
                    "contract": ref,
                    "locked": c.locked,
                    "detail": f"계약 '{ref}' 의 잠금 커밋 '{c.locked}' 를 찾을 수 없습니다",
                }
            )
            continue
        for rel in c.files:
            if contract_file_changed(locked_sha, rel):
                blocked.append(
                    {
                        "kind": "contract_changed",
                        "contract": ref,
                        "file": rel,
                        "locked": c.locked,
                        "detail": (
                            f"잠긴 계약 '{ref}' 의 파일 '{rel}' 가 잠금 커밋({c.locked})과 다릅니다 "
                            "(변경하려면 사람이 version · locked 를 갱신)"
                        ),
                    }
                )

    if slice_id and base_sha:
        blocked.extend(find_invasions(slices, slice_id, base_sha))

    warnings = find_import_warnings(slices, contracts, slice_id) + find_layer_warnings(slices, slice_id)

    doc = {
        "slice": slice_id,
        "blocked": blocked,
        "warnings": warnings,
    }
    if args.as_json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        scope = f"대상: {slice_id}" if slice_id else "전체"
        if blocked:
            print(f"일감 그래프 검사 막힘 ({scope}, {len(blocked)}건):")
            for b in blocked:
                print(f"  - [{b['kind']}] {b['detail']}")
        else:
            print(f"일감 그래프 검사 통과 ({scope})")
        layer_warnings = [w for w in warnings if w.get("kind") == "layer"]
        other_warnings = [w for w in warnings if w.get("kind") != "layer"]
        for w in layer_warnings:
            print(f"경고: {w['detail']}")
        if other_warnings:
            print(f"경고 {len(other_warnings)}건 (막지 않음):")
            for w in other_warnings:
                print(f"  - [{w['kind']}] {w['detail']}")

    return 1 if blocked else 0


_SLICE_ID_RE = re.compile(
    r"(?:WO-(?:[A-Za-z]+-)?[A-Za-z]*\d+[A-Za-z]?|S\d+[A-Za-z]?(?:-[a-z0-9-]+)?)"
)
_FENCE_RE = re.compile(r"^\s*(?:>\s*)*(?:(?:[-*+]|\d+[.)])\s+)?(`{3,}|~{3,})(.*)$")
_TOP_RE = re.compile(r"^ {0,3}(?!\s)")


def _closed_tag_pattern() -> str:
    gates_file = ROOT / "config" / "gates.toml"
    pat = "{compact}-closed"
    if gates_file.is_file():
        try:
            doc = tomllib.loads(gates_file.read_text(encoding="utf-8"))
            h = doc.get("harness", {})
            if isinstance(h, dict) and isinstance(h.get("closed_tag"), str) and h["closed_tag"].strip():
                pat = h["closed_tag"].strip()
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            pass
    return pat


def _has_closed_tag(ident: str, pat: str) -> bool:
    compact = ident.lower().replace("-", "")
    try:
        tname = pat.format(compact=compact, wo=ident)
    except (KeyError, ValueError, IndexError):
        tname = f"{compact}-closed"
    return resolve_commit(f"refs/tags/{tname}") is not None


def _is_closed_slice(sid: str, spec: SliceSpec, pat: str) -> bool:
    return bool((spec.wo and _has_closed_tag(spec.wo, pat)) or _has_closed_tag(sid, pat))


def _unfenced_lines(lines: list[str]) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    fence: str | None = None
    for i, ln in enumerate(lines):
        m = _FENCE_RE.match(ln)
        if fence is None:
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = m.group(1)
                continue
            out.append((i, ln))
        elif m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
            fence = None
    return out


def _split_md_row(line: str) -> list[str]:
    st = line.strip()
    if st.startswith("|"):
        st = st[1:]
    if st.endswith("|") and not st.endswith("\\|"):
        st = st[:-1]
    return [c.strip() for c in st.split("|")]


def _find_undeclared(slices: dict[str, SliceSpec], pat: str) -> list[str]:
    declared = set(slices.keys()) | {spec.wo for spec in slices.values() if spec.wo}
    wo_id_pat = r"WO-(?:[A-Za-z]+-)?[A-Za-z]*\d+[A-Za-z]?"
    s_id_pat = r"S\d+[A-Za-z]?(?:-[a-z0-9-]+)?"
    has_wo_only = (
        bool(declared)
        and not any(re.fullmatch(s_id_pat, d) for d in declared)
        and any(re.fullmatch(wo_id_pat, d) for d in declared)
    )
    candidates: set[str] = set()

    product_file = ROOT / "docs" / "PRODUCT.md"
    if product_file.is_file():
        try:
            lines = product_file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        body = _unfenced_lines(lines)
        k = 0
        while k < len(body):
            i, ln = body[k]
            nxt = body[k + 1] if k + 1 < len(body) else None
            if (
                _TOP_RE.match(ln)
                and ln.lstrip().startswith("|")
                and nxt is not None
                and nxt[0] == i + 1
                and nxt[1].strip()
                and set(nxt[1].replace("|", "").strip()) <= set(":- ")
            ):
                head = [c.strip().strip("*_` ").strip() for c in _split_md_row(ln)]
                if "슬라이스 ID" in head and "상태" in head:
                    si, ti = head.index("슬라이스 ID"), head.index("상태")
                    k += 2
                    while (
                        k < len(body)
                        and body[k][0] == body[k - 1][0] + 1
                        and _TOP_RE.match(body[k][1])
                        and body[k][1].lstrip().startswith("|")
                    ):
                        cells = _split_md_row(body[k][1])
                        if len(cells) > max(si, ti):
                            sid = cells[si].strip("`* ")
                            status = cells[ti].strip("`* ")
                            if (
                                _SLICE_ID_RE.fullmatch(sid)
                                and (not has_wo_only or re.fullmatch(wo_id_pat, sid))
                                and not status.startswith("완료")
                            ):
                                candidates.add(sid)
                        k += 1
                    continue
            k += 1

    wo_dir = ROOT / "work_orders"
    if wo_dir.is_dir():
        for p in wo_dir.glob("*.md"):
            stem = p.stem.strip()
            if p.is_file() and stem and _SLICE_ID_RE.fullmatch(stem):
                candidates.add(stem)

    return sorted(
        cid for cid in candidates if cid not in declared and not _has_closed_tag(cid, pat)
    )


def cmd_plan(args: argparse.Namespace) -> int:
    slices, contracts, errors, has_decl = load_graph()
    pat = _closed_tag_pattern()

    if not has_decl:
        done_list = [x.strip() for x in args.done.split(",") if x.strip()] if args.done is not None else []
        undeclared = _find_undeclared({}, pat)
        doc = {
            "done": done_list,
            "ready": [],
            "waiting": {},
            "pairs": [],
            "batches": [],
            "undeclared": undeclared,
        }
        if args.as_json:
            print(json.dumps(doc, ensure_ascii=False, indent=2))
        else:
            print("선언 없음 (config/slices.toml 없음 또는 [slice] 비어 있음)")
            if undeclared:
                print(f"미선언({len(undeclared)}): {', '.join(undeclared)}")
        return 0

    if errors:
        return emit_error(errors, args.as_json)

    if args.done is not None:
        done_list = [x.strip() for x in args.done.split(",") if x.strip()]
        done_set = set(done_list)
    else:
        done_list = []
        done_set = set()
        for sid, spec in slices.items():
            if _is_closed_slice(sid, spec, pat):
                done_list.append(sid)
                done_set.add(sid)
        for spec in slices.values():
            for dep in spec.depends:
                if dep not in slices and dep not in done_set and _has_closed_tag(dep, pat):
                    done_set.add(dep)

    undeclared = _find_undeclared(slices, pat)

    ready: list[str] = []
    waiting: dict[str, list[str]] = {}

    for sid, spec in slices.items():
        if sid in done_set:
            continue
        reasons: list[str] = []
        if spec.hold:
            reasons.append(f"hold:{spec.hold}")
        for dep in spec.depends:
            if dep not in done_set:
                reasons.append(f"depends:{dep}")
        for ref in spec.uses:
            if not contracts[ref].locked:
                reasons.append(f"unlocked:{ref}")
        if reasons:
            waiting[sid] = reasons
        else:
            ready.append(sid)

    touch: dict[str, set[str]] = {}
    for sid in ready:
        spec = slices[sid]
        touch[sid] = set(spec.files) | set(spec.shared) | set(spec.contract_files)

    pairs: list[dict] = []
    parallel_ok: dict[tuple[str, str], bool] = {}
    for i in range(len(ready)):
        for j in range(i + 1, len(ready)):
            a, b = ready[i], ready[j]
            reasons = [f"same_file:{p}" for p in sorted(touch[a] & touch[b])]
            if slices[a].integration:
                reasons.append(f"integration:{a}")
            if slices[b].integration:
                reasons.append(f"integration:{b}")
            is_par = len(reasons) == 0
            parallel_ok[(a, b)] = is_par
            parallel_ok[(b, a)] = is_par
            pairs.append({"a": a, "b": b, "parallel": is_par, "reasons": reasons})

    batches: list[list[str]] = []
    for sid in ready:
        if slices[sid].integration:
            batches.append([sid])
            continue
        placed = False
        for batch in batches:
            if all(not slices[other].integration and parallel_ok.get((sid, other), False) for other in batch):
                batch.append(sid)
                placed = True
                break
        if not placed:
            batches.append([sid])

    doc = {
        "done": done_list,
        "ready": ready,
        "waiting": waiting,
        "pairs": pairs,
        "batches": batches,
        "undeclared": undeclared,
    }
    if args.as_json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        print(f"완료: {', '.join(done_list) if done_list else '(없음)'}")
        print(f"준비됨({len(ready)}): {', '.join(ready) if ready else '(없음)'}")
        if waiting:
            print("대기:")
            for sid, rlist in waiting.items():
                print(f"  - {sid}: {', '.join(rlist)}")
        if undeclared:
            print(f"미선언({len(undeclared)}): {', '.join(undeclared)}")
        if pairs:
            print("쌍별 병렬 판정:")
            for pr in pairs:
                state = "병렬" if pr["parallel"] else f"직렬 ({', '.join(pr['reasons'])})"
                print(f"  - {pr['a']} / {pr['b']}: {state}")
        if batches:
            print("실행 묶음:")
            for idx, bt in enumerate(batches, 1):
                print(f"  {idx}. {', '.join(bt)}")
    return 0


def cmd_diagram(args: argparse.Namespace) -> int:
    slice_id = (args.slice or "").strip() or None
    base_rev = (args.base or "").strip() or None
    slices, contracts, errors, has_decl = load_graph()

    if not has_decl:
        print("flowchart LR")
        return 0

    if slice_id is not None and slice_id not in slices:
        errors.append(f"선언 오류: 슬라이스 '{slice_id}' 가 config/slices.toml 에 없습니다")

    if errors:
        return emit_error(errors, False)

    base_sha: str | None = None
    if slice_id and base_rev:
        base_sha = resolve_commit(base_rev)
        if base_sha is None:
            return emit_error([f"선언 오류: 기준 커밋 '{base_rev}' 를 찾을 수 없습니다"], False)

    lines: list[str] = ["flowchart LR"]

    for sid, spec in slices.items():
        nid = node_id(sid)
        label = f"{sid}: {spec.title}" if spec.title else sid
        lines.append(f'  {nid}["{escape_mermaid(label)}"]')

    for sid, spec in slices.items():
        pid = node_id(sid)
        for cname, c in spec.contracts.items():
            cid = f"{pid}__{node_id(cname)}"
            ver = f" v{c.version}" if c.version is not None and str(c.version) != "" else ""
            lock_label = "잠금" if c.locked else "미잠금"
            clabel = f"{sid}.{cname}{ver} {lock_label}"
            lines.append(f'  {cid}(["{escape_mermaid(clabel)}"])')
            lines.append(f"  {pid} -.-> {cid}")

    for sid, spec in slices.items():
        dst = node_id(sid)
        for dep in spec.depends:
            src = node_id(dep)
            reason = spec.why.get(dep, "").strip()
            if reason:
                safe_reason = escape_mermaid(reason).replace("|", "/")
                lines.append(f"  {src} -->|{safe_reason}| {dst}")
            else:
                lines.append(f"  {src} --> {dst}")

    for sid, spec in slices.items():
        dst = node_id(sid)
        for ref in spec.uses:
            c = contracts[ref]
            cid = f"{node_id(c.provider)}__{node_id(c.name)}"
            lines.append(f"  {cid} -.-> {dst}")

    if slice_id and base_sha:
        seen_imp: set[tuple[str, str]] = set()
        for w in find_import_warnings(slices, contracts, slice_id):
            edge = (w["from"], w["to"])
            if edge not in seen_imp:
                seen_imp.add(edge)
                lines.append(f"  {node_id(w['from'])} -. 미선언 import .-> {node_id(w['to'])}")

        for inv in find_invasions(slices, slice_id, base_sha):
            safe_file = escape_mermaid(inv["file"]).replace("|", "/")
            for owner in inv["owners"]:
                lines.append(f"  {node_id(slice_id)} -. 침범 {safe_file} .-> {node_id(owner)}")

    print("\n".join(lines))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="일감 그래프 SOT 검증 · 병렬 근거 · 다이어그램")
    sub = ap.add_subparsers(dest="subcmd", required=True)

    p_check = sub.add_parser("check", help="선언 · 순환 · 계약 잠금 · 파일 침범 · import 경고 검사")
    p_check.add_argument("--slice", default="", help="대상 슬라이스 ID (빈 문자열이면 슬라이스 없음)")
    p_check.add_argument("--base", default="", help="기준 커밋 rev")
    p_check.add_argument("--json", action="store_true", dest="as_json", help="JSON 출력")
    p_check.set_defaults(func=cmd_check)

    p_plan = sub.add_parser("plan", help="준비 · 대기 · 쌍별 병렬 판정 · 실행 묶음")
    p_plan.add_argument("--done", default=None, help="완료 · 병합된 슬라이스 ID (쉼표 구분, 생략 시 종료 태그 자동 도출)")
    p_plan.add_argument("--json", action="store_true", dest="as_json", help="JSON 출력")
    p_plan.set_defaults(func=cmd_plan)

    p_diag = sub.add_parser("diagram", help="Mermaid flowchart LR 출력")
    p_diag.add_argument("--slice", default="", help="대상 슬라이스 ID")
    p_diag.add_argument("--base", default="", help="기준 커밋 rev")
    p_diag.set_defaults(func=cmd_diagram)

    return ap


def main() -> int:
    textio.configure_stdio()
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
