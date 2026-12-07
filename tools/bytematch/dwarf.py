"""DecFIGS DWARF dump and PS3 lineinfo helpers for byte matching.

Pure Python, optional local inputs: when `references/DecFIGS/` is absent (CI or a fresh clone),
every lookup degrades cleanly to empty/None rather than raising. Worktrees automatically fall
back to the main git checkout's `references/DecFIGS/` through `git rev-parse --git-common-dir`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import json
from pathlib import Path
import re
import subprocess

REPO = Path(__file__).resolve().parents[2]

# Matches a function definition header in DecFIGS dwarfdump output:
#   `void BrnGui::OnlineNews::ShowText() {`
#   `int32_t Foo::Bar(const Baz *  lpBaz, int32_t  liN) {`
_DWARF_FUNC_RE = re.compile(
    r"^(?P<ret>[^/\s{};][^{};]*?\s+)?(?P<name>(?:[A-Za-z_~]\w*(?:<[^(){};]+>)?::)*"
    r"(?:operator\s*(?:<<|>>|<=|>=|==|!=|\+=|-=|\*=|/=|%=|&=|\|=|\^=|\+\+|--|->\*|->|\[\]|\(\)|"
    r"new\[\]|delete\[\]|new|delete|[+\-*/%^&|~!=<>])|~?[A-Za-z_]\w*(?:<[^(){};]+>)?))"
    r"\s*\((?P<params>[^;{}]*)\)\s*(?:const\s*)?\{\s*$"
)
_DWARF_CALL_RE = re.compile(r"^\s*([A-Za-z_~][\w:<>,\s*&+-]+?)\s*\(\s*/\*\s*parameters\s*\*/\s*\)\s*;\s*$")
_DWARF_LOC_COMMENT_RE = re.compile(r"^\s*//\s*([^:\s][^:]*):(\d+)\s*$")
_DWARF_VAR_TAIL_RE = re.compile(r"^(?P<rest>.+?)(?P<sep>[\s*&]+)(?P<name>[A-Za-z_]\w*)\s*(?:\[[^\]]*\])*\s*$")
_NON_VAR_HEADS = {"return", "typedef", "using", "friend", "namespace", "class", "struct", "enum", "case", "goto"}


def _parse_dwarf_var_line(line: str) -> tuple[bool, str, str, str | None] | None:
    """Parse a DecFIGS dwarfdump variable declaration -> (is_extern, type_str, name, init) or None.

    Handles arbitrarily nested C++03 templates with spaces/commas (`Foo<Bar<Baz> >::Sub * p;`).
    """
    s = line.strip()
    if not s or not s.endswith(";") or s.startswith("//") or "/* parameters */" in s:
        return None
    s = s[:-1].strip()
    is_extern = False
    if s.startswith("extern "):
        is_extern = True
        s = s[len("extern "):].strip()
    # Split optional initializer `= ...` outside angle brackets
    init = None
    angle = 0
    for idx, ch in enumerate(s):
        if ch == "<":
            angle += 1
        elif ch == ">":
            angle = max(0, angle - 1)
        elif ch == "=" and angle == 0:
            init = s[idx + 1:].strip()
            s = s[:idx].strip()
            break
    if "(" in s or ")" in s or "{" in s or "}" in s:
        return None
    m = _DWARF_VAR_TAIL_RE.match(s)
    if not m:
        return None
    rest = (m.group("rest") + m.group("sep")).strip()
    name = m.group("name")
    if not rest or name in _NON_VAR_HEADS:
        return None
    head = rest.split()[0]
    if head in _NON_VAR_HEADS:
        return None
    return is_extern, re.sub(r"\s+", " ", rest), name, init


_PARAM_NAME_RE = re.compile(r"(?P<name>[A-Za-z_]\w*)\s*(?:\[[^\]]*\])*\s*$")


@dataclass(frozen=True)
class DwarfLocal:
    name: str
    type_str: str
    file: str | None = None
    line: int | None = None
    depth: int = 0


@dataclass(frozen=True)
class DwarfVar:
    name: str
    type_str: str
    extern: bool
    file: str | None = None
    line: int | None = None
    init: str | None = None


@dataclass
class DwarfFunction:
    name: str
    signature: str
    dump_file: str
    params: list[tuple[str, str]] = field(default_factory=list)
    locals: list[DwarfLocal] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    decl_file: str | None = None
    decl_line: int | None = None
    max_block_depth: int = 0
    nested_blocks: int = 0

    @property
    def allowed_local_names(self) -> set[str]:
        return {loc.name for loc in self.locals} | {p for _, p in self.params if p}


def normalize_name(name: str) -> str:
    return re.sub(r"\s+", "", name or "")


def _main_repo_root(repo: Path = REPO) -> Path:
    """Resolve the main checkout root when running from a git worktree."""
    try:
        res = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            common = Path(res.stdout.strip())
            if common.name == ".git":
                return common.parent
    except OSError:
        pass
    return repo


def find_decfigs_root(explicit: Path | str | None = None, repo: Path = REPO) -> Path | None:
    if explicit is not None:
        p = Path(explicit)
        return p if p.is_dir() else None
    for base in (repo, _main_repo_root(repo)):
        cand = base / "references" / "DecFIGS"
        if cand.is_dir():
            return cand
    return None


def find_dwarfdump_root(explicit: Path | str | None = None, repo: Path = REPO) -> Path | None:
    if explicit is not None:
        p = Path(explicit)
        if (p / "dwarfdump").is_dir():
            return p / "dwarfdump"
        return p if p.is_dir() else None
    root = find_decfigs_root(None, repo=repo)
    if root and (root / "dwarfdump").is_dir():
        return root / "dwarfdump"
    return None


def _split_params(params_text: str) -> list[tuple[str, str]]:
    text = params_text.strip()
    if not text or text == "void":
        return []
    parts, buf, angle, paren = [], [], 0, 0
    for ch in text:
        if ch == "<":
            angle += 1
        elif ch == ">":
            angle = max(0, angle - 1)
        elif ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "," and angle == 0 and paren == 0:
            parts.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    if buf:
        parts.append("".join(buf).strip())
    out = []
    for part in parts:
        if not part or part in ("...", "None", "void"):
            continue
        m = _PARAM_NAME_RE.search(part)
        if m and m.group("name") not in ("int", "float", "double", "char", "void", "bool", "long", "short", "const"):
            name = m.group("name")
            ty = part[: m.start("name")].strip()
            if ty:
                out.append((ty, name))
                continue
        out.append((part, ""))
    return out


def parse_dwarfdump_text(text: str, dump_file: str = "<memory>") -> tuple[list[DwarfFunction], list[DwarfVar]]:
    """Parse DecFIGS dwarfdump C++ text into (functions, file_scope_vars)."""
    lines = text.splitlines()
    functions: list[DwarfFunction] = []
    file_vars: list[DwarfVar] = []

    i, n = 0, len(lines)
    pending_loc: tuple[str | None, int | None] = (None, None)
    ns_depth = 0
    in_type_depth = 0

    while i < n:
        raw = lines[i]
        stripped = raw.strip()

        loc_m = _DWARF_LOC_COMMENT_RE.match(raw)
        if loc_m:
            pending_loc = (loc_m.group(1), int(loc_m.group(2)))
            i += 1
            continue

        if not stripped or stripped.startswith("//"):
            i += 1
            continue

        if stripped.startswith("namespace ") and stripped.endswith("{"):
            ns_depth += 1
            pending_loc = (None, None)
            i += 1
            continue

        if re.match(r"^(?:struct|class|enum|union)\b.*\{\s*$", stripped) and in_type_depth == 0:
            in_type_depth = 1
            i += 1
            while i < n and in_type_depth > 0:
                in_type_depth += lines[i].count("{") - lines[i].count("}")
                i += 1
            pending_loc = (None, None)
            continue

        if stripped == "}" and ns_depth > 0:
            ns_depth -= 1
            i += 1
            continue

        fm = _DWARF_FUNC_RE.match(stripped)
        if fm and fm.group("name") not in ("if", "for", "while", "switch", "else", "do", "catch"):
            fn = DwarfFunction(
                name=normalize_name(fm.group("name")),
                signature=stripped[:-1].strip(),
                dump_file=dump_file,
                params=_split_params(fm.group("params")),
                decl_file=pending_loc[0],
                decl_line=pending_loc[1],
            )
            pending_loc = (None, None)
            depth = 1
            body_loc: tuple[str | None, int | None] = (None, None)
            i += 1
            while i < n and depth > 0:
                bline = lines[i]
                bstripped = bline.strip()
                bloc_m = _DWARF_LOC_COMMENT_RE.match(bline)
                if bloc_m:
                    body_loc = (bloc_m.group(1), int(bloc_m.group(2)))
                    i += 1
                    continue
                if bstripped == "{":
                    depth += 1
                    fn.nested_blocks += 1
                    fn.max_block_depth = max(fn.max_block_depth, depth - 1)
                    i += 1
                    continue
                if bstripped == "}":
                    depth -= 1
                    i += 1
                    continue
                if not bstripped or bstripped.startswith("//"):
                    i += 1
                    continue
                cm = _DWARF_CALL_RE.match(bline)
                if cm:
                    callee = normalize_name(cm.group(1))
                    if callee not in fn.calls:
                        fn.calls.append(callee)
                    body_loc = (None, None)
                    i += 1
                    continue
                parsed_var = _parse_dwarf_var_line(bline)
                if parsed_var is not None:
                    _ext, ty_str, vname, _init = parsed_var
                    fn.locals.append(DwarfLocal(
                        name=vname,
                        type_str=ty_str,
                        file=body_loc[0],
                        line=body_loc[1],
                        depth=max(0, depth - 1),
                    ))
                    body_loc = (None, None)
                    i += 1
                    continue
                depth += bline.count("{") - bline.count("}")
                i += 1
            functions.append(fn)
            continue

        # File-scope variable or constant declaration
        parsed_var = _parse_dwarf_var_line(raw)
        if parsed_var is not None:
            is_ext, ty_str, vname, init = parsed_var
            file_vars.append(DwarfVar(
                name=vname,
                type_str=ty_str,
                extern=is_ext,
                file=pending_loc[0],
                line=pending_loc[1],
                init=init,
            ))
        pending_loc = (None, None)
        i += 1

    return functions, file_vars


def _rel_dump_candidates(source_rel: str, dwarf_root: Path) -> list[Path]:
    """Candidate per-file dwarfdump paths matching a native source path like `src/GameSource/Gui/Foo.cpp`."""
    norm = source_rel.replace("\\", "/")
    stripped = norm[4:] if norm.startswith("src/") else norm
    cands = []
    for rel in (stripped, norm):
        p = dwarf_root / rel
        if p.is_file() and p not in cands:
            cands.append(p)
        hdr = p.with_suffix(".h")
        if hdr.is_file() and hdr not in cands:
            cands.append(hdr)
    return cands


@lru_cache(maxsize=64)
def _parse_cached(path_str: str) -> tuple[tuple[DwarfFunction, ...], tuple[DwarfVar, ...]]:
    p = Path(path_str)
    text = p.read_text(encoding="utf-8", errors="replace")
    fns, fvars = parse_dwarfdump_text(text, str(p))
    return tuple(fns), tuple(fvars)


def _search_compile_units(name_norm: str, short_tail: str, dwarf_root: Path,
                          unity_hint: str | None = None) -> list[DwarfFunction]:
    compile_dir = dwarf_root / "_compile"
    if not compile_dir.is_dir():
        return []
    files = sorted(compile_dir.glob("*.cpp"))
    if unity_hint:
        hint_stem = Path(unity_hint).stem.lower()
        files.sort(key=lambda p: (0 if p.stem.lower() == hint_stem else 1, p.name))
    needle = short_tail + "("
    matches: list[DwarfFunction] = []
    for path in files:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if needle not in raw:
            continue
        fns, _ = _parse_cached(str(path))
        for fn in fns:
            if _name_matches(fn.name, name_norm):
                matches.append(fn)
        if matches and unity_hint and path.stem.lower() == Path(unity_hint).stem.lower():
            break
    return matches


def _name_matches(dwarf_name: str, query_norm: str) -> bool:
    if dwarf_name == query_norm:
        return True
    # Match when query omits outer namespace or dwarf omits it (e.g. BrnGui::Foo::Bar vs Foo::Bar)
    if dwarf_name.endswith("::" + query_norm) or query_norm.endswith("::" + dwarf_name):
        return True
    return False


def lookup_function(func_name: str, *, source_rel: str | None = None, unity_tu: str | None = None,
                    dwarf_root: Path | str | None = None, repo: Path = REPO) -> list[DwarfFunction]:
    """Find DWARF entries for `func_name`, checking per-file dumps first then `_compile/` unity dumps."""
    root = find_dwarfdump_root(dwarf_root, repo=repo)
    if root is None:
        return []
    qnorm = normalize_name(func_name)
    short_tail = qnorm.split("::")[-1]
    found: list[DwarfFunction] = []
    seen: set[tuple[str, str]] = set()

    if source_rel:
        for path in _rel_dump_candidates(source_rel, root):
            fns, _ = _parse_cached(str(path))
            for fn in fns:
                if _name_matches(fn.name, qnorm):
                    key = (fn.dump_file, fn.signature)
                    if key not in seen:
                        seen.add(key)
                        found.append(fn)

    if not found:
        for fn in _search_compile_units(qnorm, short_tail, root, unity_hint=unity_tu):
            key = (fn.dump_file, fn.signature)
            if key not in seen:
                seen.add(key)
                found.append(fn)

    # Prefer entries with locals/calls over empty parameterless forward stubs (`None, None`)
    found.sort(key=lambda f: (0 if "None" not in f.signature else 1, -(len(f.locals) + len(f.calls))))
    return found


def lookup_file_vars(source_rel: str, *, dwarf_root: Path | str | None = None, repo: Path = REPO) -> list[DwarfVar]:
    """Return file-scope variables/constants DWARF declares for `source_rel`."""
    root = find_dwarfdump_root(dwarf_root, repo=repo)
    if root is None:
        return []
    out: list[DwarfVar] = []
    for path in _rel_dump_candidates(source_rel, root):
        _, fvars = _parse_cached(str(path))
        out.extend(fvars)
    return out


def find_unity_tu(source_rel: str, tree: Path, index: dict | None = None) -> list[str]:
    """Return unity TU path(s) in `tree` that `#include` `source_rel`."""
    norm = source_rel.replace("\\", "/").lower()
    out: list[str] = []
    if index:
        for src, entry in index.items():
            if src.lower() == norm:
                continue
            incs = {i.replace("\\", "/").lower() for i in entry.get("includes", ())}
            if norm in incs:
                out.append(src)
    if out:
        return sorted(set(out))
    # Fallback scan of *Unity*.cpp and BB_runtime*.cpp in tree when cache is cold
    stem = Path(source_rel).name
    for pattern in ("src/**/*Unity*.cpp", "src/**/BB_runtime*.cpp", "vendor/**/BB_runtime*.cpp"):
        for cand in tree.glob(pattern):
            rel = cand.relative_to(tree).as_posix()
            if rel.lower() == norm:
                continue
            try:
                text = cand.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if stem in text:
                for line in text.splitlines():
                    m = re.match(r'\s*#\s*include\s*"([^"]+)"', line)
                    if m and m.group(1).replace("\\", "/").lower().endswith(stem.lower()):
                        out.append(rel)
                        break
    return sorted(set(out))


def load_ps3_lineinfo_extract(extract_path: Path | str, func_substr: str, max_lines: int = 80) -> list[str]:
    """Format a compact PS3 source-line trace from an extracted lineinfo JSON."""
    p = Path(extract_path)
    if not p.is_file():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    out: list[str] = []
    want = func_substr.lower()
    for ea, entry in data.items():
        name = entry.get("name", "")
        if want not in name.lower():
            continue
        out.append(f"### PS3 {ea} {name}")
        prev = None
        count = 0
        for row in entry.get("rows", ()):
            if len(row) >= 3 and row[2] is not None:
                loc = f"{row[1]}:{row[2]}"
                if loc != prev:
                    out.append(f"  {row[0]}  {loc}")
                    prev = loc
                    count += 1
                    if count >= max_lines:
                        out.append("  ... (truncated)")
                        break
    return out
