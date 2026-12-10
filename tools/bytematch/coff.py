"""Read the PowerPC big-endian COFF objects and archives the Xbox 360 XDK produces.

The XDK compiler (`cl` 14.00.6502 for PowerPC) writes ordinary Microsoft COFF: the
headers, symbol table and relocation records are little-endian, the section data is
big-endian PowerPC code. `/Gy` puts every function in its own COMDAT `.text`
section, which is what lets a single object be compared function by function.

Pure Python, no dependencies, so the tests and CI can import it on Linux.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import struct

MACHINE_PPCBE = 0x01F2

# IMAGE_REL_PPC_* (winnt.h). PAIR carries the REFHI displacement, not a symbol.
REL_ABSOLUTE, REL_ADDR64, REL_ADDR32, REL_ADDR24, REL_ADDR16, REL_ADDR14 = 0x00, 0x01, 0x02, 0x03, 0x04, 0x05
REL_REL24, REL_REL14, REL_TOCREL16, REL_TOCREL14, REL_ADDR32NB = 0x06, 0x07, 0x08, 0x09, 0x0A
REL_SECREL, REL_SECTION, REL_IFGLUE, REL_IMGLUE, REL_SECREL16 = 0x0B, 0x0C, 0x0D, 0x0E, 0x0F
REL_REFHI, REL_REFLO, REL_PAIR, REL_SECRELLO, REL_SECRELHI, REL_GPREL, REL_TOKEN = 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16

# The bits of the 32-bit instruction word a relocation of each type rewrites.
RELOC_FIELD = {
    REL_ADDR32: 0xFFFFFFFF, REL_ADDR32NB: 0xFFFFFFFF, REL_SECREL: 0xFFFFFFFF, REL_TOKEN: 0xFFFFFFFF,
    REL_ADDR24: 0x03FFFFFC, REL_REL24: 0x03FFFFFC,
    REL_ADDR14: 0x0000FFFC, REL_REL14: 0x0000FFFC, REL_TOCREL14: 0x0000FFFC,
    REL_ADDR16: 0x0000FFFF, REL_TOCREL16: 0x0000FFFF, REL_SECREL16: 0x0000FFFF, REL_SECTION: 0x0000FFFF,
    REL_REFHI: 0x0000FFFF, REL_REFLO: 0x0000FFFF, REL_SECRELLO: 0x0000FFFF, REL_SECRELHI: 0x0000FFFF,
    REL_GPREL: 0x0000FFFF,
}
NOT_A_FIELD = {REL_ABSOLUTE, REL_PAIR}

SCN_CNT_CODE = 0x00000020
SCN_LNK_COMDAT = 0x00001000
SCN_LNK_NRELOC_OVFL = 0x01000000
DTYPE_FUNCTION = 0x20
CLASS_EXTERNAL, CLASS_STATIC = 2, 3
CLASS_WEAK_EXTERNAL = 105


class CoffError(ValueError):
    pass


@dataclass
class Reloc:
    offset: int          # from the start of its section
    symbol: int          # symbol-table index (PAIR: the REFHI displacement)
    type: int


@dataclass
class Section:
    index: int           # 1-based, as symbols number them
    name: str
    data: bytes
    flags: int
    relocs: list = field(default_factory=list)

    @property
    def is_code(self):
        return bool(self.flags & SCN_CNT_CODE)


@dataclass
class Symbol:
    index: int
    name: str
    value: int
    section: int         # 1-based section number; 0 undefined, negative special
    type: int
    storage: int
    weak_default: int | None = None   # a weak external's default symbol (its auxiliary tag index)


@dataclass
class Function:
    """One function body: its decorated name, code bytes and the relocations inside it."""
    symbol: str
    code: bytes
    relocs: list         # Reloc with offset relative to the function start, PAIR kept
    section: int
    offset: int
    static: bool

    def target(self, obj, reloc):
        return obj.symbols[reloc.symbol].name if reloc.symbol in obj.symbols else "?"


def resolve_symbol(symbols, index):
    """The symbol a relocation against `index` binds to: a weak external's default, else itself."""
    seen = set()
    symbol = symbols.get(index)
    while symbol is not None and getattr(symbol, "weak_default", None) is not None and symbol.index not in seen:
        seen.add(symbol.index)
        symbol = symbols.get(symbol.weak_default, symbol)
    return symbol


class ObjectFile:
    def __init__(self, data: bytes, name: str = "<object>"):
        self.name = name
        if len(data) < 20:
            raise CoffError(f"{name}: too short for a COFF header")
        if data[:4] == b"\0\0\xff\xff":
            raise CoffError(f"{name}: /bigobj objects are not supported")
        (self.machine, nsec, _stamp, symptr, nsym, optsize, _chars) = struct.unpack_from("<HHIIIHH", data, 0)
        if self.machine != MACHINE_PPCBE:
            raise CoffError(f"{name}: machine {self.machine:#06x}, expected PowerPC big-endian {MACHINE_PPCBE:#06x}")
        self.data = data
        strtab = symptr + nsym * 18

        def string_at(offset):
            end = data.index(b"\0", strtab + offset)
            return data[strtab + offset:end].decode("latin-1")

        def short_name(raw):
            if raw[:4] == b"\0\0\0\0":
                return string_at(struct.unpack_from("<I", raw, 4)[0])
            return raw.rstrip(b"\0").decode("latin-1")

        self.sections = {}
        for i in range(nsec):
            o = 20 + optsize + i * 40
            raw = data[o:o + 8]
            name_ = raw.rstrip(b"\0").decode("latin-1")
            if name_.startswith("/") and name_[1:].isdigit():
                name_ = string_at(int(name_[1:]))
            (_vsize, _va, rsize, rptr, relptr, _lnptr, nrel, _nln, flags) = struct.unpack_from("<IIIIIIHHI", data, o + 8)
            body = data[rptr:rptr + rsize] if rptr else b"\0" * rsize
            relocs = []
            first = 0
            if flags & SCN_LNK_NRELOC_OVFL and nrel == 0xFFFF:
                nrel = struct.unpack_from("<I", data, relptr)[0]
                first = 1
            for k in range(first, nrel):
                va, sym, typ = struct.unpack_from("<IIH", data, relptr + k * 10)
                relocs.append(Reloc(va, sym, typ))
            self.sections[i + 1] = Section(i + 1, name_, body, flags, relocs)

        self.symbols = {}
        i = 0
        while i < nsym:
            o = symptr + i * 18
            raw = data[o:o + 8]
            value, secnum, typ, storage, naux = struct.unpack_from("<IhHBB", data, o + 8)
            symbol = Symbol(i, short_name(raw), value, secnum, typ, storage)
            if storage == CLASS_WEAK_EXTERNAL and naux:
                # IMAGE_AUX_SYMBOL_WEAK_EXTERN: the symbol the linker binds the weak name to when
                # nothing defines it strongly. The XDK emits a class's vector deleting destructor
                # (??_E) this way, with the scalar deleting destructor (??_G) as its default.
                symbol.weak_default = struct.unpack_from("<I", data, o + 18)[0]
            self.symbols[i] = symbol
            i += 1 + naux

    def functions(self):
        """Every defined function, sized by its COMDAT section or the next function."""
        by_section = {}
        for sym in self.symbols.values():
            if sym.type & 0xF0 != DTYPE_FUNCTION or sym.section <= 0:
                continue
            if sym.storage not in (CLASS_EXTERNAL, CLASS_STATIC):
                continue
            section = self.sections.get(sym.section)
            if section is None or not section.is_code:
                continue
            by_section.setdefault(sym.section, []).append(sym)
        out = []
        for secnum, syms in by_section.items():
            section = self.sections[secnum]
            syms.sort(key=lambda s: s.value)
            for n, sym in enumerate(syms):
                end = syms[n + 1].value if n + 1 < len(syms) else len(section.data)
                start = sym.value
                relocs = [Reloc(r.offset - start, r.symbol, r.type) for r in section.relocs if start <= r.offset < end]
                out.append(Function(sym.name, section.data[start:end], relocs, secnum, start, sym.storage == CLASS_STATIC))
        return out


    def slice(self, fn, length):
        """`fn` cut to its first `length` bytes, read from its section (an entry point's own code
        stops at the next label, so a longer span needs the section), with the relocations inside."""
        section = self.sections[fn.section]
        start = fn.offset
        relocs = [Reloc(r.offset - start, r.symbol, r.type) for r in section.relocs
                  if start <= r.offset < start + length]
        return Function(fn.symbol, section.data[start:start + length], relocs, fn.section, start, fn.static)

    def labels(self, section):
        """[(byte offset, name)] of a code section's named symbols, in offset order: the places a
        library routine can end or be entered. Assembler labels (`.bf`, `$LN12`) are not named symbols."""
        cache = self.__dict__.setdefault("_labels", {})
        if section not in cache:
            cache[section] = sorted(
                (sym.value, sym.name) for sym in self.symbols.values()
                if sym.section == section and sym.storage in (CLASS_EXTERNAL, CLASS_STATIC)
                and not sym.name.startswith((".", "$")))
        return cache[section]

    def entry_points(self):
        """External code symbols without the function type: entry points into hand-written
        assembly (the CRT's __savegprlr_N / __restgprlr_N / __savevmx_N ... helpers). Each
        runs from its symbol to the next symbol of its section."""
        by_section = {}
        for sym in self.symbols.values():
            if sym.section <= 0 or sym.storage not in (CLASS_EXTERNAL, CLASS_STATIC):
                continue
            section = self.sections.get(sym.section)
            if section is None or not section.is_code or sym.name.startswith((".", "$")):
                continue
            by_section.setdefault(sym.section, []).append(sym)
        out = []
        for secnum, syms in by_section.items():
            section = self.sections[secnum]
            starts = sorted({s.value for s in syms})
            for sym in syms:
                if sym.type & 0xF0 == DTYPE_FUNCTION or sym.storage != CLASS_EXTERNAL:
                    continue
                later = [v for v in starts if v > sym.value]
                end = later[0] if later else len(section.data)
                relocs = [Reloc(r.offset - sym.value, r.symbol, r.type) for r in section.relocs
                          if sym.value <= r.offset < end]
                if end > sym.value:
                    out.append(Function(sym.name, section.data[sym.value:end], relocs, secnum, sym.value, False))
        return out


def function_unwind_records(fn, obj):
    """Relocated packed .pdata flags indexed by their function-relative offsets."""
    recorded = {}
    for section in obj.sections.values():
        if not section.name.startswith(".pdata"):
            continue
        for rel in section.relocs:
            symbol = obj.symbols.get(rel.symbol)
            if (rel.type not in (REL_ADDR32, REL_ADDR32NB) or symbol is None or symbol.section != fn.section
                    or rel.offset % 8 or rel.offset + 8 > len(section.data)):
                continue
            addend, flags = struct.unpack_from(">II", section.data, rel.offset)
            offset = symbol.value + addend - fn.offset
            if 0 <= offset < len(fn.code):
                if offset in recorded:
                    return None
                recorded[offset] = flags
    return recorded


def read_object(path):
    with open(path, "rb") as fh:
        return ObjectFile(fh.read(), str(path))


def archive_members(data: bytes, name: str = "<archive>", *, include_imports=False):
    """Yield (member name, bytes) for each COFF object in a `.lib` archive.

    Skips the linker members. Short import objects are optional.
    """
    if data[:8] != b"!<arch>\n":
        raise CoffError(f"{name}: not an archive")
    pos = 8
    longnames = b""
    while pos + 60 <= len(data):
        header = data[pos:pos + 60]
        member = header[:16].decode("latin-1").rstrip()
        size = int(header[48:58].decode("latin-1").strip() or 0)
        body = data[pos + 60:pos + 60 + size]
        pos += 60 + size + (size & 1)
        if member == "/" or member == "/SYM64/":
            continue
        if member == "//":
            longnames = body
            continue
        if member.startswith("/") and member[1:].isdigit():
            start = int(member[1:])
            end = longnames.find(b"\0", start)
            for stop in (b"/\n", b"\n"):
                cut = longnames.find(stop, start)
                if cut != -1 and (end == -1 or cut < end):
                    end = cut
            member = longnames[start:end if end != -1 else None].decode("latin-1")
        member = member.rstrip("/")
        if not include_imports and body[:4] == b"\0\0\xff\xff":
            continue
        yield member, body


def ordinal_code_import(data):
    """Return (symbol, module, ordinal) for a PowerPC ordinal code import object."""
    if len(data) < 20:
        return None
    sig1, sig2, version, machine, _, size, ordinal, flags = struct.unpack_from("<HHHHIIHH", data)
    if (sig1, sig2, version, machine, flags) != (0, 0xFFFF, 0, MACHINE_PPCBE, 0) or size != len(data) - 20:
        return None
    names = data[20:].split(b"\0")
    if len(names) != 3 or not names[0] or not names[1] or names[2]:
        return None
    return names[0].decode("latin-1"), names[1].decode("latin-1"), ordinal


def be_words(code: bytes):
    """The big-endian instruction words of a code blob."""
    return list(struct.unpack(">%dI" % (len(code) // 4), code[: len(code) - len(code) % 4]))
