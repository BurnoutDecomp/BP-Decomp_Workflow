"""Compare one compiled function with its ARTIST body.

EXACT means all of these hold:
  * the two bodies have the same length;
  * every instruction word is identical outside the fields our object's relocations
    rewrite at link time (a `bl` displacement, an `@ha`/`@l` half, ...);
  * every call relocation names the function ARTIST calls at that instruction, when
    ARTIST's target is a named function (an unnamed target is counted as unverified);
  * every literal-pool constant we reference (`__real@...`, `__xmm@...`) holds the same
    value at the address ARTIST loads it from;
  * every pooled (`??_C@...`) or unpooled `/GF-` (`$SG<N>`) string literal we reference
    (an assert's file and message, a format, a name) holds the same bytes, terminator
    included, at the address ARTIST loads;
  * every function address we load as data (a callback, a function-pointer argument)
    names the function ARTIST loads there, when ARTIST names it.
Data relocations to other symbols are masked, not checked (counted as unchecked).

The SCORE is a fuzzy instruction match for everything that is not exact: both bodies
become token streams with address-shaped fields abstracted, and the score is difflib's
ratio over them (2*matches / total), 0-100. Only an exact match scores 100.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import difflib
import re
import struct

from coff import (Function, ObjectFile, resolve_symbol, RELOC_FIELD, NOT_A_FIELD, REL_REL24, REL_REL14,
                  REL_REFHI, REL_REFLO, REL_ADDR32, be_words, function_unwind_records)
from artist import Artist, TEXT_END, TEXT_START, demangle, normal_name

LITERAL = re.compile(r"^__(?:real|xmm|vec|m128)@([0-9a-fA-F]{8}|[0-9a-fA-F]{16}|[0-9a-fA-F]{32})$")
# A string literal pooled by /GF: `??_C@_0` narrow, `??_C@_1` wide (UTF-16), in its own COMDAT.
STRING_LITERAL = re.compile(r"^\?\?_C@_([01])")
# An unpooled string literal emitted under /GF- (e.g. DirtySDK, VP6): `$SG<digits>` in .rdata.
UNPOOLED_STRING = re.compile(r"^\$SG\d+$")
# ARTIST data lives here; a `lis` loading a high half in this range is an address.
ADDRESS_HI = range(0x8200, 0x8300)
DFORM_ADDRESS_USERS = {14, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47,
                       48, 49, 50, 51, 52, 53, 54, 55}


def branch_target(word, address, mask):
    displacement = word & mask
    sign_bit = (mask + 4) >> 1
    if displacement & sign_bit:
        displacement -= sign_bit * 2
    return (displacement + (0 if word & 2 else address)) & 0xFFFFFFFF


@dataclass
class Result:
    status: str                   # "exact" | "nonmatching"
    score: float
    size: int
    artist_size: int
    first_diff: int | None = None
    calls_checked: int = 0
    calls_unverified: int = 0
    calls_wrong: list = field(default_factory=list)
    data_checked: int = 0
    strings_checked: int = 0      # the part of data_checked that is string literals
    code_refs_checked: int = 0    # the part of data_checked that is a function address loaded as data
    data_unchecked: int = 0
    data_wrong: list = field(default_factory=list)
    unknown_relocs: int = 0
    exception_scope_wrong: bool = False

    def row(self):
        out = {"status": self.status, "score": self.score, "size": self.size, "artist_size": self.artist_size}
        if self.first_diff is not None:
            out["first_diff"] = self.first_diff
        for key in ("calls_unverified", "data_unchecked", "unknown_relocs"):
            if getattr(self, key):
                out[key] = getattr(self, key)
        if self.calls_wrong:
            out["calls_wrong"] = self.calls_wrong[:8]
        if self.data_wrong:
            out["data_wrong"] = self.data_wrong[:8]
        if self.exception_scope_wrong:
            out["exception_scope_wrong"] = True
        return out


def _field_masks(fn: Function, count: int):
    masks = [0] * count
    unknown = 0
    for reloc in fn.relocs:
        if reloc.type in NOT_A_FIELD or not 0 <= reloc.offset < count * 4:
            continue
        bits = RELOC_FIELD.get(reloc.type)
        if bits is None:
            bits = 0xFFFFFFFF
            unknown += 1
        masks[reloc.offset // 4] |= bits
    return masks, unknown


def refhi_lo_address(high_word, low_word):
    low = low_word & 0xFFFF
    signed_low = low - 0x10000 if low & 0x8000 else low
    return (((high_word & 0xFFFF) << 16) + signed_low) & 0xFFFFFFFF


def symbol_name(obj: ObjectFile, index: int) -> str:
    sym = obj.symbols.get(index)
    return sym.name if sym else "?"


def _is_wide_string_symbol(symbol: str) -> bool:
    kind = STRING_LITERAL.match(symbol)
    return bool(kind and kind.group(1) == "1")


def string_literal_bytes(obj: ObjectFile, index: int, addend: int = 0) -> bytes | None:
    """The bytes of the string literal symbol `index` defines, terminator included, or None when
    the symbol is not a pooled (`??_C@...`) or unpooled `/GF-` (`$SG<N>`) string literal in this
    object."""
    sym = obj.symbols.get(index)
    if sym is None or sym.section <= 0:
        return None
    kind = STRING_LITERAL.match(sym.name)
    unpooled = UNPOOLED_STRING.match(sym.name) if kind is None else None
    if kind is None and unpooled is None:
        return None
    section = obj.sections.get(sym.section)
    if section is None or section.is_code:
        return None
    if kind is not None:
        # A pooled string is read from its start only; a non-zero addend stays unchecked.
        if addend != 0:
            return None
        data = section.data[sym.value:]
        if kind.group(1) == "0":
            end = data.find(b"\0")
            return data[:end + 1] if end >= 0 else None
        for k in range(0, len(data) - 1, 2):
            if data[k:k + 2] == b"\0\0":
                return data[:k + 2]
        return None
    # Unpooled `/GF-` `$SG<N>` string in pure initialized data (may use signed addend off anchor).
    if section.relocs:
        return None
    signed = addend - 0x10000 if addend & 0x8000 else addend
    start = sym.value + signed
    if not (0 <= start < len(section.data)):
        return None
    end = section.data.find(b"\0", start)
    return section.data[start:end + 1] if end >= start else None


def _artist_string(artist: Artist, address: int, symbol: str, limit: int = 512) -> bytes:
    """ARTIST's string at `address`, up to its terminator (for the report, not the verdict)."""
    wide = _is_wide_string_symbol(symbol)
    out = b""
    while len(out) < limit:
        try:
            chunk = artist.bytes(address + len(out), 4)
        except KeyError:
            break
        out += chunk
        units = [out[k:k + 2] for k in range(0, len(out) - 1, 2)] if wide else list(out)
        if (b"\0\0" in units) if wide else (0 in units):
            break
    return out


def _string_text(data: bytes, symbol: str) -> str:
    """The text for a report: up to the terminator, control characters written as \\xNN (a record
    row holds no newline)."""
    wide = _is_wide_string_symbol(symbol)
    if wide:
        units = [data[k:k + 2] for k in range(0, len(data) - 1, 2)]
        end = units.index(b"\0\0") if b"\0\0" in units else len(units)
        text = b"".join(units[:end]).decode("utf-16-be", "replace")
    else:
        text = data.split(b"\0")[0].decode("latin-1")
    return "".join(c if " " <= c != "\x7f" else f"\\x{ord(c):02x}" for c in text)


def call_names(obj: ObjectFile, index: int) -> list:
    """The names a call through symbol `index` can be checked under. A weak external with nothing
    defining it strongly is bound by the linker to its default symbol, so the one body it reaches
    carries both names (the default first): ARTIST's name pack may label it by either."""
    names = [symbol_name(obj, index)]
    bound = resolve_symbol(obj.symbols, index)
    if bound is not None and bound.name != names[0]:
        names.insert(0, bound.name)
    return [normal_name(demangle(name)) for name in names]


def ours_tokens(fn: Function, obj: ObjectFile, words, masks):
    by_word = {}
    for reloc in fn.relocs:
        if reloc.type not in NOT_A_FIELD:
            by_word.setdefault(reloc.offset // 4, reloc)
    tokens = []
    for i, word in enumerate(words):
        reloc = by_word.get(i)
        if reloc is None:
            tokens.append(("w", word))
        elif reloc.type in (REL_REL24, REL_REL14):
            tokens.append(("call", word & ~masks[i] & 0xFFFFFFFF, normal_name(demangle(symbol_name(obj, reloc.symbol)))))
        else:
            tokens.append(("reloc", word & ~masks[i] & 0xFFFFFFFF))
    return tokens


def artist_tokens(words, address, size, artist: Artist):
    """Tokens for ARTIST's body, abstracting what a relocation would have produced."""
    tokens = []
    base_regs = set()
    for i, word in enumerate(words):
        opcode = word >> 26
        here = address + 4 * i
        if opcode == 18:
            target = branch_target(word, here, 0x03FFFFFC)
            if address <= target < address + size:
                tokens.append(("w", word))
            else:
                name = artist.name_at(target)
                tokens.append(("call", word & ~0x03FFFFFC & 0xFFFFFFFF,
                               normal_name(name) if name else "#%08X" % target))
            continue
        rd, ra = (word >> 21) & 31, (word >> 16) & 31
        if opcode == 15 and ra == 0 and (word & 0xFFFF) in ADDRESS_HI:
            tokens.append(("reloc", word & 0xFFFF0000))
            base_regs.add(rd)
            continue
        if opcode in DFORM_ADDRESS_USERS and ra in base_regs:
            tokens.append(("reloc", word & 0xFFFF0000))
            if opcode == 14 and rd != ra:
                base_regs.discard(rd)
            continue
        if opcode in (14, 15, 24, 25, 28, 29, 32, 33, 34, 35, 40, 41, 42, 43, 31):
            base_regs.discard(rd)
        tokens.append(("w", word))
    return tokens


def _cxx_function_info(fn, obj, table):
    """Our FuncInfo in the form Artist._read_cxx_function_info gives; None when it is not that plain."""
    def word(place, offset):
        section, start = place
        data = obj.sections[section].data
        if not 0 <= start + offset <= len(data) - 4:
            raise ValueError
        return struct.unpack_from(">I", data, start + offset)[0]

    def pointer(place, offset):
        section, start = place
        rels = [rel for rel in obj.sections[section].relocs if rel.offset == start + offset]
        if not rels and not word(place, offset):
            return None
        symbol = obj.symbols.get(rels[0].symbol) if len(rels) == 1 and rels[0].type == REL_ADDR32 else None
        if symbol is None or symbol.section not in obj.sections:
            raise ValueError
        return symbol.section, symbol.value + word(place, offset)

    def code(place, offset):
        target = pointer(place, offset)
        if target is None:
            return 0
        if target[0] != fn.section:
            raise ValueError
        return target[1] - fn.offset

    try:
        magic, states, tries, ips, types, flags = (word(table, at) for at in (0, 4, 12, 20, 28, 32))
        unwinds, points = pointer(table, 8), pointer(table, 24)
        if tries or types or unwinds is None or points is None:
            return None
        return ((magic, states, ips, flags),
                tuple((word(unwinds, 8 * i), code(unwinds, 8 * i + 4)) for i in range(states)),
                tuple((code(points, 8 * i), word(points, 8 * i + 4)) for i in range(ips)))
    except ValueError:
        return None


def _matches_exception_scope(fn, obj, address, scope):
    """Bind native COFF handler, unwind flags and each scope word to the original."""
    if (fn.symbol != scope.native_symbol or fn.offset < 8
            or function_unwind_records(fn, obj) != scope.unwind):
        return False
    text = obj.sections[fn.section]
    start = fn.offset - 8
    prefix = sorted((rel for rel in text.relocs if start <= rel.offset < fn.offset), key=lambda rel: rel.offset)
    if ([(rel.offset, rel.type) for rel in prefix] != [(start, REL_ADDR32), (start + 4, REL_ADDR32)]
            or symbol_name(obj, prefix[0].symbol) != ("__CxxFrameHandler" if scope.cxx else "__C_specific_handler")):
        return False
    handler_addend, table_addend = struct.unpack_from(">II", text.data, start)
    symbol = obj.symbols.get(prefix[1].symbol)
    section = obj.sections.get(symbol.section) if symbol else None
    if scope.cxx:
        return (not handler_addend and section is not None
                and _cxx_function_info(fn, obj, (symbol.section, symbol.value + table_addend)) == scope.table)
    if handler_addend or section is None or not section.name.startswith(".xdata"):
        return False
    begin = symbol.value + table_addend
    end = begin + 4 + len(scope.table) * 16
    if begin % 4 or end > len(section.data):
        return False
    count, *words = be_words(section.data[begin:end])
    if count != len(scope.table):
        return False
    relocations = {}
    for reloc in section.relocs:
        if not begin <= reloc.offset < end:
            continue
        target = obj.symbols.get(reloc.symbol)
        offset = reloc.offset - begin - 4
        if (reloc.type != REL_ADDR32 or offset < 0 or offset % 4 or offset in relocations
                or target is None or target.section != fn.section):
            return False
        relocations[offset] = target.value
    for i, expected in enumerate(word for scope_record in scope.table for word in scope_record):
        addend = relocations.get(i * 4)
        if expected in (0, 1):
            if addend is not None or words[i] != expected:
                return False
        elif addend is None or address + addend + words[i] - fn.offset != expected:
            return False
    return True


def compare(fn: Function, obj: ObjectFile, artist: Artist, address: int, artist_size: int,
            fuzzy: bool = True) -> Result:
    """Exact or not, and (unless fuzzy=False, for callers that only need the verdict) a score."""
    ours = be_words(fn.code)
    theirs = be_words(artist.bytes(address, artist_size)) if artist_size else []
    masks, unknown = _field_masks(fn, len(ours))
    result = Result("nonmatching", 0.0, len(fn.code), artist_size, unknown_relocs=unknown)

    # Positional comparison outside relocated fields.
    first = None
    for i in range(max(len(ours), len(theirs))):
        if i >= len(ours) or i >= len(theirs):
            first = i * 4
            break
        keep = ~masks[i] & 0xFFFFFFFF
        if ours[i] & keep != theirs[i] & keep:
            first = i * 4
            break

    # Symbolic checks: call targets and literal-pool values. They read ARTIST's word at
    # the relocation's own offset, so they only mean something once the bodies line up.
    aligned = first is None and len(ours) == len(theirs)
    refhi = {}
    for reloc in sorted(fn.relocs, key=lambda r: r.offset) if aligned else ():
        i = reloc.offset // 4
        if reloc.type == REL_REFHI and i < len(theirs):
            refhi.setdefault(reloc.symbol, []).append(i)
        if i >= len(theirs):
            continue
        if reloc.type in (REL_REL24, REL_REL14):
            mask = 0x03FFFFFC if reloc.type == REL_REL24 else 0x0000FFFC
            target = branch_target(theirs[i], address + 4 * i, mask)
            ours_names = call_names(obj, reloc.symbol)
            ours_name = ours_names[0]
            name = artist.name_at(target)
            if name is None:
                result.calls_unverified += 1
            elif any(artist.matches_name(target, candidate) for candidate in ours_names):
                result.calls_checked += 1
            else:
                result.calls_wrong.append({"at": reloc.offset, "ours": ours_name, "artist": name})
        elif reloc.type == REL_REFLO:
            symbol = symbol_name(obj, reloc.symbol)
            literal = LITERAL.match(symbol)
            # Pooled `??_C@` strings require a zero addend; unpooled `/GF-` `$SG<N>` strings allow
            # a signed 16-bit addend off their anchor within the same pure data section.
            text = None if literal else string_literal_bytes(obj, reloc.symbol, ours[i] & 0xFFFF)
            highs = [h for h in refhi.get(reloc.symbol, []) if h <= i]
            if not literal and text is None:
                # A function's address loaded as data (a callback, a function-pointer argument or
                # table entry): the words match whatever function the relocation names, so the
                # name is checked as a call target is. Other data stays masked (unchecked).
                target = refhi_lo_address(theirs[highs[-1]], theirs[i]) if highs else None
                name = artist.name_at(target) if target is not None and not ours[i] & 0xFFFF \
                    and TEXT_START <= target < TEXT_END else None
                if name is None:
                    result.data_unchecked += 1
                elif any(artist.matches_name(target, candidate) for candidate in call_names(obj, reloc.symbol)):
                    result.data_checked += 1
                    result.code_refs_checked += 1
                elif artist.folded_names.get(target):
                    # A linker-folded body: its exported name is one of several identical functions,
                    # and the registry's alias list may not name ours yet. Unverified, not wrong.
                    result.data_unchecked += 1
                else:
                    result.data_wrong.append({"at": reloc.offset, "symbol": symbol,
                                              "ours": call_names(obj, reloc.symbol)[0], "artist": name})
                continue
            if not highs:
                result.data_unchecked += 1
                continue
            target = refhi_lo_address(theirs[highs[-1]], theirs[i])
            want = bytes.fromhex(literal.group(1)) if literal else text
            try:
                got = artist.bytes(target, len(want))
            except KeyError:
                got = b""
            if got == want:
                result.data_checked += 1
                result.strings_checked += 0 if literal else 1
            elif literal:
                result.data_wrong.append({"at": reloc.offset, "symbol": symbol, "artist": got.hex()})
            else:
                result.data_wrong.append({"at": reloc.offset, "symbol": symbol,
                                          "ours": _string_text(text, symbol),
                                          "artist": _string_text(_artist_string(artist, target, symbol), symbol)})

    exact = aligned and not result.calls_wrong and not result.data_wrong and not unknown
    scope = artist.native_exception_scopes.get(address)
    if exact and scope is not None:
        result.exception_scope_wrong = not _matches_exception_scope(fn, obj, address, scope)
        # A C++ body keeps the ordinary rule for globals: they are masked and counted, not refused.
        exact = not (result.exception_scope_wrong or result.calls_unverified or (result.data_unchecked and not scope.cxx))
    result.first_diff = None if exact else (first if first is not None else
                                            (result.calls_wrong[0]["at"] if result.calls_wrong else
                                             result.data_wrong[0]["at"] if result.data_wrong else 0))
    if exact:
        result.status, result.score = "exact", 100.0
        return result
    if not fuzzy:
        return result
    a = ours_tokens(fn, obj, ours, masks)
    b = artist_tokens(theirs, address, artist_size, artist)
    score = round(100.0 * difflib.SequenceMatcher(None, a, b, autojunk=False).ratio(), 1)
    result.score = min(score, 99.9)
    return result
