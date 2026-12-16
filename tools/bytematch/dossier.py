#!/usr/bin/env python3
"""Pre-assembled byte-match function dossier and automated diff diagnostics.

Gives a contributor or small-model worker everything needed for one function in a single
call, replacing manual hunting across `.ida-exports/`, DWARF `_compile/` dumps, `x360rd.py`,
`assert_kind.py`, and PS3 lineinfo:

  - ARTIST address, size, status, score, owning source and owning unity TU
  - current C++ body in the native tree (with line numbers)
  - DecFIGS DWARF signature, home file:line, exhaustive allowed locals, call list, linkage
  - pre-decoded ARTIST `.rdata` / `.data` constants (with addresses for R8 / D18)
  - pre-decoded ARTIST `FireAssert` sites (plain/stream, line number, exact strings)
  - optional PS3 DecFIGS source-line statement order (`--ps3-lineinfo`)
  - side-by-side diff with automated pattern diagnostics (`diagnose_diff`)
  - optional compact ~30-line micro-brief (`--micro-brief`) for small-model workers

Usage:
  work match dossier NAME [--source SRC] [--compile] [--ps3-lineinfo JSON]
                          [--micro-brief] [--json]
"""
from __future__ import annotations

import argparse
import difflib
import json
from pathlib import Path
import re
import struct
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import artist as artist_mod  # noqa: E402
import coff  # noqa: E402
import compare as compare_mod  # noqa: E402
import dwarf  # noqa: E402
import ledger  # noqa: E402
import lint  # noqa: E402

SMALL_MODEL_MICRO_BRIEF = """## Small-model byte-match worker rules (strict mode)
1. **Only edit the single target `.cpp` file and the target function.** Never touch headers, other `.cpp` files, `tools/`, `progress/`, or `src/pc/`.
2. **Every local variable must come from the DWARF Allowed Locals list below** (when DWARF covers the function). Do not invent locals or bare `{ }` scopes for register allocation (D20).
3. **Never add** `__forceinline`, `__declspec(noinline)`, `volatile`, `#pragma`, `__asm`, `__emit`, `goto`, `const_cast`, `reinterpret_cast`, raw `*(T*)(p + N)` casts, `friend`, `FAKEMATCH`, `#line`, or `sub_XXXXXXXX` identifiers.
4. **Constants come only from the Decoded ARTIST Constants table below** and must carry a `// 0x82......` comment.
5. **Asserts use `CGS_ASSERT_AT` / `CGS_ASSERT_STREAM_AT` / `CGS_FAIL_AT`** with exact escaped `\\\\` path literals from the Decoded ARTIST Asserts table — never `__FILE__`, never `do { } while (0)`.
6. **Before editing, run `work match try <NAME> --begin` to snapshot the revert point, then iterate ONLY via `work match try <NAME>`** (max 5 attempts; auto-reverts to that snapshot on failure). Change one thing per round, top of diff down.
7. **If the fix requires a header edit, unity TU membership, an alias, or a VMX/layout change, STOP immediately** and call `work match try <NAME> --escalate needs_header|needs_unity|needs_alias|stuck --reason "..."`.
"""

_COMMUTATIVE_OPS = {"fadds", "fmuls", "fadd", "fmul", "add", "and", "or", "xor"}
_SAVE_REG_RE = re.compile(r"__(?:save|rest)(?:gprlr|fpr|vmx)_(\d+)")
_STWU_FRAME_RE = re.compile(r"\bstwu\s+r1,\s*(-?(?:0x[0-9a-fA-F]+|\d+))\(r1\)")
_CR0_CMP_RE = re.compile(r"^(?:cmpwi|cmplwi|cmpw|cmplw)\s+r\d+,")
_CRN_CMP_RE = re.compile(r"^(?:cmpwi|cmplwi|cmpw|cmplw)\s+cr[1-7],\s*r\d+,")


def _signed16(v: int) -> int:
    v &= 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


def _escape_c_string(raw: bytes) -> str:
    text = raw.split(b"\0", 1)[0].decode("latin-1")
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif " " <= ch < "\x7f":
            out.append(ch)
        else:
            out.append(f"\\x{ord(ch):02x}")
    return '"' + "".join(out) + '"'


def has_vmx128(words: list[int]) -> bool:
    """True when PPC instruction words contain Altivec/VMX128 opcodes or vector loads/stores."""
    for w in words:
        op = w >> 26
        if op in (4, 5, 6):
            return True
        if op == 31:
            xo = (w >> 1) & 0x3FF
            # lvx/stvx/lvxl/stvxl/lvewx/stvewx/lvsl/lvsr/lvx128/stvx128
            if xo in (7, 39, 71, 103, 135, 167, 199, 231, 359, 487, 519, 647, 775, 903):
                return True
    return False


def _section_for_ea(ea: int) -> str:
    if artist_mod.RDATA_START <= ea < artist_mod.RDATA_END:
        return ".rdata"
    if artist_mod.TEXT_START <= ea < artist_mod.TEXT_END:
        return ".text"
    if ea >= 0x82CD0000:
        return ".data/.bss"
    return "other"


def extract_artist_constants(words: list[int], address: int, artist: artist_mod.Artist) -> list[dict]:
    """Decode lis + D-form loads/adds in ARTIST code to concrete addresses, sections, and values."""
    lis_regs: dict[int, int] = {}
    seen: set[tuple[int, str]] = set()
    out: list[dict] = []

    for i, w in enumerate(words):
        op = w >> 26
        rd = (w >> 21) & 31
        ra = (w >> 16) & 31
        if op == 15 and ra == 0:
            hi = w & 0xFFFF
            if hi in compare_mod.ADDRESS_HI or 0x8200 <= hi <= 0x83FF:
                lis_regs[rd] = hi
            else:
                lis_regs.pop(rd, None)
            continue
        if op in compare_mod.DFORM_ADDRESS_USERS and ra in lis_regs:
            ea = (((lis_regs[ra] << 16) + _signed16(w)) & 0xFFFFFFFF)
            kind = {48: "f32", 50: "f64", 32: "u32", 14: "addr/str", 34: "u8", 40: "u16", 42: "s16"}.get(op, "mem")
            if (ea, kind) not in seen:
                seen.add((ea, kind))
                sec = _section_for_ea(ea)
                entry: dict = {"at": f"0x{address + 4 * i:08X}", "ea": f"0x{ea:08X}", "section": sec, "kind": kind}
                try:
                    if kind == "f32":
                        raw = artist.bytes(ea, 4)
                        val = struct.unpack(">f", raw)[0]
                        entry["hex"] = raw.hex()
                        entry["value"] = f"{val!r}f"
                    elif kind == "f64":
                        raw = artist.bytes(ea, 8)
                        val = struct.unpack(">d", raw)[0]
                        entry["hex"] = raw.hex()
                        entry["value"] = repr(val)
                    elif kind == "u32":
                        raw = artist.bytes(ea, 4)
                        uval = struct.unpack(">I", raw)[0]
                        entry["hex"] = raw.hex()
                        entry["value"] = f"0x{uval:08X} ({uval})"
                    elif kind == "addr/str":
                        # Try reading a printable C string up to 160 bytes
                        buf = b""
                        for off in range(0, 160, 4):
                            try:
                                buf += artist.bytes(ea + off, 4)
                            except KeyError:
                                break
                            if b"\0" in buf:
                                break
                        head = buf.split(b"\0", 1)[0]
                        if head and b"\0" in buf and all(32 <= b < 127 or b in (9, 10, 13) for b in head):
                            entry["string"] = _escape_c_string(head + b"\0")
                        elif len(buf) >= 4:
                            entry["hex"] = buf[:8].hex()
                    else:
                        entry["hex"] = artist.bytes(ea, 4).hex()
                except KeyError:
                    entry["unmapped"] = True
                if sec == ".data/.bss" and kind in ("f32", "f64", "u32"):
                    entry["note"] = "in .data/.bss (D18: const initialized from expression/cast or non-const global)"
                out.append(entry)
            if op == 14 and rd != ra:
                lis_regs.pop(rd, None)
            continue
        if op in (14, 15, 24, 25, 28, 29, 32, 33, 34, 35, 40, 41, 42, 43, 31):
            lis_regs.pop(rd, None)
    return out


def extract_artist_asserts(words: list[int], address: int, artist: artist_mod.Artist) -> list[dict]:
    """Classify each BeginAssert..FireAssert site in ARTIST: kind, line number, strings and stream ops."""
    lis_regs: dict[int, int] = {}
    cur: dict | None = None
    out: list[dict] = []

    for i, w in enumerate(words):
        op = w >> 26
        ea_here = address + 4 * i
        if op == 18:
            target = compare_mod.branch_target(w, ea_here, 0x03FFFFFC)
            cname = artist.name_at(target) or f"sub_{target:08X}"
            if "BeginAssert" in cname:
                cur = {"at": f"0x{ea_here:08X}", "kind": "plain", "line": None, "strings": [], "stream_calls": []}
            elif cur is not None and ("StrStream" in cname or "BasePriorityQueue::Clear" in cname):
                cur["kind"] = "stream"
                if "operator<<" in cname:
                    cur["stream_calls"].append(cname)
            elif cur is not None and "FireAssert" in cname:
                cur["fire_at"] = f"0x{ea_here:08X}"
                out.append(cur)
                cur = None
            elif cur is not None and "EndAssert" not in cname:
                cur["stream_calls"].append(cname)
            continue

        rd = (w >> 21) & 31
        ra = (w >> 16) & 31
        if op == 15 and ra == 0:
            lis_regs[rd] = w & 0xFFFF
            continue
        if op == 14 and ra == 0 and rd == 5 and cur is not None:
            # `li r5, <line>`
            cur["line"] = _signed16(w)
            continue
        if op == 14 and ra in lis_regs:
            ea = (((lis_regs[ra] << 16) + _signed16(w)) & 0xFFFFFFFF)
            if cur is not None:
                buf = b""
                for off in range(0, 200, 4):
                    try:
                        buf += artist.bytes(ea + off, 4)
                    except KeyError:
                        break
                    if b"\0" in buf:
                        break
                head = buf.split(b"\0", 1)[0]
                if head and b"\0" in buf and all(32 <= b < 127 or b in (9, 10, 13) for b in head):
                    cur["strings"].append({"ea": f"0x{ea:08X}", "literal": _escape_c_string(head + b"\0")})
            if rd != ra:
                lis_regs.pop(rd, None)
            continue
        if op in (14, 15, 24, 25, 28, 29, 32, 33, 34, 35, 40, 41, 42, 43, 31):
            lis_regs.pop(rd, None)
    return out


def _insn_op_and_args(text: str) -> tuple[str, list[str]]:
    clean = text.split("->", 1)[0].strip()
    parts = clean.split(None, 1)
    if not parts:
        return "", []
    op = parts[0].lower()
    args = [a.strip() for a in parts[1].split(",")] if len(parts) > 1 else []
    return op, args


def diagnose_diff(
    ours_words: list[int],
    theirs_words: list[int],
    ours_disasm: list[str],
    theirs_disasm: list[str],
    result: compare_mod.Result,
    *,
    ours_tokens: list | None = None,
    theirs_tokens: list | None = None,
) -> list[dict]:
    """Produce structured, actionable diagnostic hints explaining why our object differs from ARTIST."""
    hints: list[dict] = []

    if result.status == "exact":
        if result.calls_unverified or result.data_unchecked:
            hints.append({
                "kind": "EXACT_WITH_UNVERIFIED",
                "detail": f"exact bytes, but calls_unverified={result.calls_unverified}, data_unchecked={result.data_unchecked}",
            })
        return hints

    # 1. Wrong calls & wrong constants/strings
    for c in result.calls_wrong:
        hints.append({
            "kind": "WRONG_CALL",
            "at": f"0x{c['at']:04X}",
            "detail": f"calls `{c['ours']}`, ARTIST calls `{c['artist']}` (check overload/arg types or callee name)",
        })
    for d in result.data_wrong:
        if "ours" in d:
            hints.append({
                "kind": "WRONG_STRING",
                "at": f"0x{d['at']:04X}",
                "detail": f"string `{d['ours']}` != ARTIST `{d['artist']}` (fix literal / assert file path & line)",
            })
        else:
            val_hint = ""
            hx = d.get("artist", "")
            if len(hx) == 8:
                try:
                    val_hint = f" (~{struct.unpack('>f', bytes.fromhex(hx))[0]!r}f)"
                except Exception:
                    pass
            hints.append({
                "kind": "WRONG_CONSTANT",
                "at": f"0x{d['at']:04X}",
                "detail": f"literal `{d['symbol']}` != ARTIST hex `{hx}`{val_hint}",
            })

    # 2. Frame size & callee-saved register deltas
    ours_frame = next((int(m.group(1), 0) for s in ours_disasm[:12] if (m := _STWU_FRAME_RE.search(s))), None)
    theirs_frame = next((int(m.group(1), 0) for s in theirs_disasm[:12] if (m := _STWU_FRAME_RE.search(s))), None)
    if ours_frame != theirs_frame and (ours_frame is not None or theirs_frame is not None):
        hints.append({
            "kind": "FRAME_DELTA",
            "detail": f"stack frame ours={ours_frame} vs ARTIST={theirs_frame} (extra/missing local, by-value struct, or spill)",
        })

    ours_save = next((int(m.group(1)) for s in ours_disasm[:10] if (m := _SAVE_REG_RE.search(s))), None)
    theirs_save = next((int(m.group(1)) for s in theirs_disasm[:10] if (m := _SAVE_REG_RE.search(s))), None)
    if ours_save != theirs_save and (ours_save is not None or theirs_save is not None):
        hints.append({
            "kind": "SAVE_REG_DELTA",
            "detail": f"callee-saved registers ours=r{ours_save}..r31 vs ARTIST=r{theirs_save}..r31 (value live across call differs)",
        })

    # 3. /Os cr0 compare signature
    theirs_cr0 = any(_CR0_CMP_RE.match(s.strip()) for s in theirs_disasm)
    ours_cr0 = any(_CR0_CMP_RE.match(s.strip()) for s in ours_disasm)
    ours_crn = any(_CRN_CMP_RE.match(s.strip()) for s in ours_disasm)
    if theirs_cr0 and not ours_cr0 and ours_crn:
        hints.append({
            "kind": "SIZE_OPT_CR0",
            "detail": "ARTIST uses cr0 compares (/Os library build via PATH_FLAGS), ours uses cr6/cr7 (/O2); do NOT add #pragma optimize",
        })

    # 4. Instruction-level aligned diff heuristics
    if ours_tokens is not None and theirs_tokens is not None:
        sm = difflib.SequenceMatcher(None, ours_tokens, theirs_tokens, autojunk=False)
        opcodes = sm.get_opcodes()
    else:
        sm = difflib.SequenceMatcher(None, ours_disasm, theirs_disasm, autojunk=False)
        opcodes = sm.get_opcodes()

    saw_yoda = saw_sign = saw_bool = False
    only_comm_swaps = len(ours_words) == len(theirs_words) and not result.calls_wrong and not result.data_wrong
    comm_swap_count = 0
    inlining_ours_calls: list[str] = []
    inlining_theirs_calls: list[str] = []

    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            continue
        left_slice = ours_disasm[i1:i2]
        right_slice = theirs_disasm[j1:j2]

        # Yoda compare: `addi rT, rX, 0` immediately before `cntlzw` on ARTIST side
        if not saw_yoda:
            for j in range(j1, j2):
                s = theirs_disasm[j]
                if "addi " in s and s.split("->")[0].strip().endswith(", 0"):
                    if j + 1 < len(theirs_disasm) and theirs_disasm[j + 1].startswith("cntlzw"):
                        saw_yoda = True
                        hints.append({
                            "kind": "YODA_COMPARE",
                            "at": f"0x{i1 * 4:04X}",
                            "detail": "ARTIST emits `addi rT,rX,0` before `cntlzw`: write `0 == x` (constant on left)",
                        })
                        break

        # Bool return narrowing `clrlwi r3, r3, 24` after bl
        if not saw_bool:
            if any("clrlwi r3, r3, 24" in s for s in right_slice) and not any("clrlwi r3, r3, 24" in s for s in left_slice):
                saw_bool = True
                hints.append({
                    "kind": "BOOL_RETURN_NARROW",
                    "at": f"0x{i1 * 4:04X}",
                    "detail": "ARTIST narrows return with `clrlwi r3, r3, 24`: callee/function returns `bool`",
                })

        # Out-of-line vs inlined calls
        for s in left_slice:
            if "->" in s and (s.startswith("bl ") or s.startswith("b ")):
                callee = s.split("->", 1)[1].strip()
                if not any(callee in r for r in right_slice) and callee not in inlining_ours_calls:
                    inlining_ours_calls.append(callee)
        for s in right_slice:
            if "->" in s and (s.startswith("bl ") or s.startswith("b ")):
                callee = s.split("->", 1)[1].strip()
                if not any(callee in l for l in left_slice) and callee not in inlining_theirs_calls:
                    inlining_theirs_calls.append(callee)

        # Pairwise checks for signedness & commutative operand swaps
        if tag == "replace" and (i2 - i1) == (j2 - j1):
            for k in range(i2 - i1):
                lo, la = _insn_op_and_args(left_slice[k])
                ro, ra = _insn_op_and_args(right_slice[k])
                if not saw_sign and ({lo, ro} in ({"cmplw", "cmpw"}, {"cmplwi", "cmpwi"}) or
                                     lo in ("extsb", "extsh", "clrlwi") != (ro in ("extsb", "extsh", "clrlwi"))):
                    saw_sign = True
                    hints.append({
                        "kind": "SIGNEDNESS_MISMATCH",
                        "at": f"0x{(i1 + k) * 4:04X}",
                        "detail": f"`{lo}` vs ARTIST `{ro}` (check signedness/width of field, enum, or typedef)",
                    })
                if lo == ro and lo in _COMMUTATIVE_OPS and len(la) == 3 and len(ra) == 3 and la[0] == ra[0] and la[1] == ra[2] and la[2] == ra[1]:
                    comm_swap_count += 1
                else:
                    only_comm_swaps = False
        else:
            only_comm_swaps = False

    if only_comm_swaps and comm_swap_count > 0:
        hints.append({
            "kind": "COMMUTATIVE_SWAP_D18",
            "detail": f"ONLY difference is {comm_swap_count} swapped commutative operand(s) (D18): do NOT respell or add temporaries/volatile; check .data constant initializers & DWARF locals",
        })

    for callee in inlining_ours_calls[:4]:
        hints.append({
            "kind": "INLINING_MISMATCH",
            "detail": f"ours calls `{callee}` out-of-line where ARTIST inlines it (check header-inline DWARF home or unity TU; never hand-expand)",
        })
    for callee in inlining_theirs_calls[:4]:
        hints.append({
            "kind": "INLINING_MISMATCH",
            "detail": f"ARTIST calls `{callee}` out-of-line where ours inlines or omits it",
        })

    if has_vmx128(theirs_words):
        hints.append({
            "kind": "VMX128_PRESENT",
            "detail": "ARTIST body uses VMX128 vector instructions (use rwmath/ppcintrinsics; small-model workers should escalate if non-trivial)",
        })

    return hints


def extract_source_function(source_path: Path, func_name: str) -> tuple[int, int, str] | None:
    """Locate the current definition of `func_name` in `source_path` -> (start_line, end_line, text)."""
    if not source_path.is_file():
        return None
    text = source_path.read_text(encoding="utf-8", errors="replace")
    masked = lint.mask_code(text)
    raw_lines = text.splitlines()
    qnorm = dwarf.normalize_name(func_name)
    tail = qnorm.split("::")[-1]
    best = None
    for name, s_ln, e_ln, _body in lint._find_enclosing_functions(masked):
        n_norm = dwarf.normalize_name(name)
        if n_norm == qnorm or qnorm.endswith("::" + n_norm) or n_norm.endswith("::" + qnorm):
            best = (s_ln, e_ln)
            break
        if n_norm.split("::")[-1] == tail and best is None:
            best = (s_ln, e_ln)
    if best is None:
        return None
    s_ln, e_ln = best
    numbered = "\n".join(f"{ln:5d} | {raw_lines[ln - 1]}" for ln in range(s_ln, min(e_ln, len(raw_lines)) + 1))
    return s_ln, e_ln, numbered


def build_dossier(
    name_query: str,
    tree: Path,
    *,
    source: str | None = None,
    compile_first: bool = False,
    xdk: Path | None = None,
    dwarf_dir: Path | None = None,
    ps3_lineinfo: Path | None = None,
    include_micro_brief: bool = False,
    artist: "artist_mod.Artist | None" = None,
    index: dict | None = None,
    objects: dict | None = None,
) -> dict:
    """Assemble the complete structured dossier dictionary for one ARTIST function.

    ``artist``, ``index`` and ``objects`` let a batch (``build_dossiers``) load the image,
    compile the source and read its object once for many functions: ``index`` is a compile
    index already holding ``source``, and ``objects`` maps object paths to read objects.
    """
    import bytematch

    artist = artist if artist is not None else artist_mod.Artist()
    want = artist_mod.normal_name(name_query)
    addresses = artist.by_name.get(want) or (
        [int(name_query, 16)] if re.fullmatch(r"(0x)?[0-9a-fA-F]{8}", name_query) else []
    )
    if not addresses:
        raise SystemExit(f"{name_query}: no ARTIST function by that name")

    addresses = artist.for_source(addresses, source)
    if not addresses:
        raise SystemExit(f"{source} is not the registered owner of {name_query}")
    address = addresses[0]
    name = artist.name_at(address) or name_query
    size, size_origin = artist.size(address)

    if source is None:
        for record in ledger.load_records():
            if any(fn.get("artist") == "%08X" % address for fn in record.get("functions", ())):
                source = record["source"]
                break

    preset_index = index is not None
    if index is None:
        index = bytematch.load_index(tree)
    unity_tus = dwarf.find_unity_tu(source, tree, index=index) if source else []
    dwarf_entries = dwarf.lookup_function(
        name, source_rel=source, unity_tu=(unity_tus[0] if unity_tus else None), dwarf_root=dwarf_dir
    )
    file_vars = dwarf.lookup_file_vars(source, dwarf_root=dwarf_dir) if source else []

    theirs_words = coff.be_words(artist.bytes(address, size)) if size else []
    theirs_disasm = bytematch.disassemble(theirs_words, address) if theirs_words else []
    for i, w in enumerate(theirs_words):
        if w >> 26 == 18:
            target = compare_mod.branch_target(w, address + 4 * i, 0x03FFFFFC)
            if not address <= target < address + size:
                theirs_disasm[i] += f"  -> {artist.name_at(target) or 'sub_%08X' % target}"

    constants = extract_artist_constants(theirs_words, address, artist)
    asserts = extract_artist_asserts(theirs_words, address, artist)

    diff_lines: list[str] = []
    diagnostics: list[dict] = []
    verdict: dict = {"status": "missing", "score": 0.0, "size": 0, "artist_size": size}

    if source:
        compile_target = source
        if compile_first and not preset_index:
            xdk_path = xdk or bytematch.need_xdk(argparse.Namespace(xdk=None))
            index = bytematch.compile_sources(tree, xdk_path, [compile_target], jobs=1)
        entry = index.get(compile_target)
        if entry and entry.get("passed") and Path(entry["object"]).is_file():
            if objects is None:
                obj = coff.read_object(entry["object"])
            else:
                obj = objects.get(entry["object"])
                if obj is None:
                    obj = objects[entry["object"]] = coff.read_object(entry["object"])
            fns = [f for f in obj.functions() if artist_mod.normal_name(artist_mod.demangle(f.symbol)) == artist_mod.normal_name(name)]
            if fns:
                best = None
                for fn in fns:
                    for addr_cand in addresses:
                        if not artist.accepts_object(addr_cand, entry["object"]):
                            continue
                        sz_c, _ = artist.size(addr_cand)
                        if not sz_c:
                            continue
                        res = compare_mod.compare(fn, obj, artist, addr_cand, sz_c)
                        if best is None or (res.status == "exact", res.score) > (best[0].status == "exact", best[0].score):
                            best = (res, fn, addr_cand, sz_c)
                if best is not None:
                    res, fn, address, size = best
                    verdict = res.row()
                    ours_words = coff.be_words(fn.code)
                    theirs_words = coff.be_words(artist.bytes(address, size))
                    masks, _ = compare_mod._field_masks(fn, len(ours_words))
                    a_tok = compare_mod.ours_tokens(fn, obj, ours_words, masks)
                    b_tok = compare_mod.artist_tokens(theirs_words, address, size, artist)
                    left = bytematch.disassemble(ours_words, 0)
                    right = bytematch.disassemble(theirs_words, address)
                    relocs = {r.offset // 4: compare_mod.symbol_name(obj, r.symbol)
                              for r in fn.relocs if r.type not in (0x00, 0x12)}
                    for idx_w, sym in relocs.items():
                        left[idx_w] += f"  -> {artist_mod.demangle(sym)}"
                    for idx_w, w in enumerate(theirs_words):
                        if w >> 26 == 18:
                            target = compare_mod.branch_target(w, address + 4 * idx_w, 0x03FFFFFC)
                            if not address <= target < address + size:
                                right[idx_w] += f"  -> {artist.name_at(target) or 'sub_%08X' % target}"
                    diagnostics = diagnose_diff(ours_words, theirs_words, left, right, res,
                                                ours_tokens=a_tok, theirs_tokens=b_tok)
                    width = 52
                    sm = difflib.SequenceMatcher(None, a_tok, b_tok, autojunk=False)
                    for tag, i1, i2, j1, j2 in sm.get_opcodes():
                        for k in range(max(i2 - i1, j2 - j1)):
                            l = f"{4 * (i1 + k):04X} {left[i1 + k]}" if i1 + k < i2 else ""
                            r = f"{address + 4 * (j1 + k):08X} {right[j1 + k]}" if j1 + k < j2 else ""
                            mark = "  " if tag == "equal" else ("~ " if tag == "replace" else ("- " if not l else "+ "))
                            diff_lines.append(f"{mark}{l[:width]:<{width}} | {r}")

    src_excerpt = extract_source_function(tree / source, name) if source else None
    ps3_lines = dwarf.load_ps3_lineinfo_extract(ps3_lineinfo, name.split("::")[-1]) if ps3_lineinfo else []

    return {
        "name": name,
        "artist": f"0x{address:08X}",
        "artist_size": size,
        "size_origin": size_origin,
        "source": source,
        "unity_tus": unity_tus,
        "verdict": verdict,
        "diagnostics": diagnostics,
        "vmx128": has_vmx128(theirs_words),
        "dwarf": [
            {
                "signature": d.signature,
                "dump_file": d.dump_file,
                "decl_file": d.decl_file,
                "decl_line": d.decl_line,
                "params": d.params,
                "allowed_locals": sorted(d.allowed_local_names),
                "locals": [{"name": loc.name, "type": loc.type_str, "file": loc.file, "line": loc.line, "depth": loc.depth}
                           for loc in d.locals],
                "calls": d.calls,
                "nested_blocks": d.nested_blocks,
            }
            for d in dwarf_entries
        ],
        "file_vars": [
            {"name": v.name, "type": v.type_str, "linkage": "extern" if v.extern else "static",
             "line": v.line, "init": v.init}
            for v in file_vars[:30]
        ],
        "constants": constants,
        "asserts": asserts,
        "source_excerpt": {"start_line": src_excerpt[0], "end_line": src_excerpt[1], "text": src_excerpt[2]} if src_excerpt else None,
        "ps3_lineinfo": ps3_lines,
        "diff": diff_lines,
        "micro_brief": SMALL_MODEL_MICRO_BRIEF if include_micro_brief else None,
    }


def build_dossiers(names: list[str], tree: Path, *, source: str, compile_first: bool = False,
                   xdk: Path | None = None, cache: Path | None = None, **kwargs):
    """Yield (name, dossier) for many functions of one source, compiling it at most once.

    The image is loaded once, the source compiled once (into ``cache`` when given, so parallel
    workers never share a compile cache) and its object read once. Returns the compile index
    entry first, as ``(None, entry)``, so a caller can measure the same object.
    """
    import bytematch

    if cache is not None:
        bytematch.CACHE = Path(cache).resolve()
    artist = artist_mod.Artist().preload()
    if compile_first:
        xdk_path = xdk or bytematch.need_xdk(argparse.Namespace(xdk=None))
        index = bytematch.compile_sources(tree, xdk_path, [source], jobs=1)
    else:
        index = bytematch.load_index(tree)
    entry = index.get(source)
    if not entry or not entry.get("passed"):
        raise SystemExit(f"{source}: no passing compile in {bytematch.cache_dir(tree)}"
                         + (f"\n{entry.get('errors')}" if entry else ""))
    yield None, entry
    objects: dict = {}
    for name in names:
        yield name, build_dossier(name, tree, source=source, artist=artist, index=index,
                                  objects=objects, **kwargs)


def measure_against_record(source: str, object_path: str) -> tuple[list[str], list[str]]:
    """Exact ARTIST addresses this object gains and loses against the committed record."""
    import bytematch

    rows = bytematch.measure_object(object_path, artist_mod.Artist().preload())
    record = json.loads(ledger.record_path(source).read_bytes()) if ledger.record_path(source).is_file() else {}
    before = {r["artist"] for r in record.get("functions", ()) if r.get("status") == "exact"}
    after = {r["artist"] for r in rows if r.get("status") == "exact"}
    return sorted(after - before), sorted(before - after)


def render_dossier_markdown(data: dict) -> str:
    lines: list[str] = [f"# Byte-match dossier: `{data['name']}`", ""]
    if data.get("micro_brief"):
        lines.append(data["micro_brief"].rstrip())
        lines.append("")

    v = data["verdict"]
    lines += [
        "## Target",
        f"- **ARTIST:** `{data['artist']}` ({data['artist_size']} B, origin `{data['size_origin']}`)",
        f"- **Status:** `{v.get('status')}` (score `{v.get('score', 0.0)}`, size `{v.get('size', 0)}/{data['artist_size']} B`)",
        f"- **Source:** `{data['source'] or '(not yet defined)'}`",
    ]
    if data["unity_tus"]:
        lines.append(f"- **Owning Unity TU(s):** {', '.join(f'`{u}`' for u in data['unity_tus'])}")
    if data["vmx128"]:
        lines.append("- **Warning:** ARTIST body uses VMX128 instructions.")
    lines.append("")

    if data["diagnostics"]:
        lines.append("## Automated Diagnostics")
        for h in data["diagnostics"]:
            loc = f" @ {h['at']}" if h.get("at") else ""
            lines.append(f"- **[{h['kind']}{loc}]** {h['detail']}")
        lines.append("")

    lines.append("## DecFIGS DWARF Ground Truth")
    if not data["dwarf"]:
        lines.append("- *(No DecFIGS DWARF entry found for this function — cite ARTIST addresses for any local.)*")
    else:
        for d in data["dwarf"][:3]:
            lines.append(f"- **Signature:** `{d['signature']}`")
            if d.get("decl_file"):
                lines.append(f"- **Home:** `{d['decl_file']}:{d['decl_line']}` (dump: `{Path(d['dump_file']).name}`)")
            lines.append(f"- **Allowed Locals (D20 — ONLY these locals may exist):** "
                         + (", ".join(f"`{x}`" for x in d["allowed_locals"]) if d["allowed_locals"] else "*(none)*"))
            if d["locals"]:
                for loc in d["locals"]:
                    at = f" ({loc['file']}:{loc['line']})" if loc.get("file") else ""
                    lines.append(f"  - `{loc['type']} {loc['name']}`{at} [depth {loc['depth']}]")
            if d["calls"]:
                lines.append("- **DWARF Calls:** " + ", ".join(f"`{c}`" for c in d["calls"]))
    if data["file_vars"]:
        lines.append("- **DWARF File-Scope Vars / Linkage:** " + ", ".join(
            f"`{fv['linkage']} {fv['name']}`" for fv in data["file_vars"][:15]
        ))
    lines.append("")

    if data["constants"]:
        lines.append("## Decoded ARTIST Constants / Data Reads (cite address in comments)")
        for c in data["constants"][:30]:
            val = c.get("string") or c.get("value") or c.get("hex") or "(unmapped)"
            note = f" — {c['note']}" if c.get("note") else ""
            lines.append(f"- `{c['ea']}` ({c['section']}, `{c['kind']}` @ {c['at']}): `{val}`{note}")
        lines.append("")

    if data["asserts"]:
        lines.append("## Decoded ARTIST Assert Sites")
        for a in data["asserts"]:
            strs = ", ".join(f"`{s['literal']}` ({s['ea']})" for s in a["strings"])
            calls = f"; stream ops: {', '.join(a['stream_calls'])}" if a["stream_calls"] else ""
            lines.append(f"- `{a['at']}` **{a['kind']}** line `{a['line']}`: {strs}{calls}")
        lines.append("")

    if data["ps3_lineinfo"]:
        lines.append("## PS3 DecFIGS Statement Order")
        lines.append("```text")
        lines.extend(data["ps3_lineinfo"][:80])
        lines.append("```")
        lines.append("")

    if data["source_excerpt"]:
        ex = data["source_excerpt"]
        lines.append(f"## Current Source (`{data['source']}`:{ex['start_line']}-{ex['end_line']})")
        lines.append("```cpp")
        lines.append(ex["text"])
        lines.append("```")
        lines.append("")

    if data["diff"]:
        lines.append("## Instruction Diff (ours | ARTIST)")
        lines.append("```text")
        lines.extend(data["diff"][:220])
        if len(data["diff"]) > 220:
            lines.append(f"... ({len(data['diff']) - 220} more lines)")
        lines.append("```")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="work match dossier", description=__doc__.splitlines()[0])
    ap.add_argument("name", nargs="+", help="ARTIST function names or 8-hex addresses (several need --source and --out)")
    ap.add_argument("--source", help="native source file (default: from committed record)")
    ap.add_argument("--out", type=Path,
                    help="write one <address>.md per function here and print one summary line each")
    ap.add_argument("--cache-dir", type=Path,
                    help="private compile cache (a parallel worker's own), instead of the tree's shared one")
    ap.add_argument("--measure", action="store_true",
                    help="with --out: also print the object's exact gains and losses against the committed record")
    ap.add_argument("--compile", action="store_true", help="recompile the source first")
    ap.add_argument("--ps3-lineinfo", type=Path, help="optional extracted PS3 lineinfo JSON")
    ap.add_argument("--dwarf-dir", type=Path)
    ap.add_argument("--micro-brief", action="store_true", help="prepend the 30-line strict small-model rules")
    ap.add_argument("--tree")
    ap.add_argument("--xdk")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    import bytematch
    tree = bytematch.need_tree(args)
    xdk = bytematch.find_xdk(args.xdk) if args.xdk else None
    if args.out or len(args.name) > 1 or args.cache_dir or args.measure:
        if not (args.out and args.source):
            ap.error("several functions, --cache-dir or --measure need --source and --out")
        if args.cache_dir and not args.compile:
            ap.error("--cache-dir starts empty: add --compile")
        args.out.mkdir(parents=True, exist_ok=True)
        batch = build_dossiers(
            args.name, tree, source=args.source, compile_first=args.compile, xdk=xdk, cache=args.cache_dir,
            dwarf_dir=args.dwarf_dir, ps3_lineinfo=args.ps3_lineinfo, include_micro_brief=args.micro_brief,
        )
        _, entry = next(batch)
        if args.measure:
            gained, lost = measure_against_record(args.source, entry["object"])
            print(f"{args.source}: gained {len(gained)} {gained}, lost {len(lost)} {lost}", flush=True)
        for _, data in batch:
            stem = data["artist"][2:]
            (args.out / f"{stem}.md").write_text(render_dossier_markdown(data), encoding="utf-8")
            if args.json:
                (args.out / f"{stem}.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
            v = data["verdict"]
            print(f"{stem} {v['status']} {v['score']} {data['name']}", flush=True)
        return 0
    data = build_dossier(
        args.name[0], tree,
        source=args.source, compile_first=args.compile, xdk=xdk,
        dwarf_dir=args.dwarf_dir, ps3_lineinfo=args.ps3_lineinfo,
        include_micro_brief=args.micro_brief,
    )
    if args.json:
        print(json.dumps(data, indent=1))
    else:
        print(render_dossier_markdown(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
