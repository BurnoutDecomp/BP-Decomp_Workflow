#!/usr/bin/env python3
"""Mechanical fidelity and scope linter for Xbox 360 byte-matching changes.

Turns the prose rules of the `byte-match` skill and campaign decisions (D1, D10, D12, D13,
D17-D20, R0-R8) into a diff-ratcheted hard gate so smaller models cannot reward-hack their
way to 100% score with directives, invented locals, raw casts, or out-of-scope edits.

Profiles:
  standard  Regular lanes / contributors: blocks hard-banned constructs (inline asm outside
            D13, pragmas, IDA placeholder names, broken asserts, unescaped paths, src/pc,
            DWARF-undeclared locals) and requires an ARTIST/DWARF comment citation for
            inlining directives, volatile, casts, and non-trivial float constants.
  strict    Small-model worker lanes: zero-exemption mode. Forbids ALL inlining directives,
            volatile, casts/goto/friend, FAKEMATCH comments, header edits, new headers,
            and any edit outside the worker's `.lane-scope` allowlist.

From the pre-commit hook (`--hook`), a strict lane is blocked, while a standard lane is warned
until enforcement is switched on (`BP_BYTEMATCH_LINT=enforce` or
`git config bytematch.lintEnforce true`). An evidence comment is the whole comment block above
the line, not only the nearest lines. A line the same change removes elsewhere was moved, not
written, so its content is not re-linted.

Usage:
  work match lint [--staged | --diff [BASE] | --files F...] [--profile standard|strict]
                  [--scope-file PATH] [--dwarf-dir DIR] [--json]
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import fnmatch
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import dwarf  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SOURCE_SUFFIXES = (".cpp", ".c", ".cc", ".cxx", ".h", ".hpp", ".inl", ".inc")
HEADER_SUFFIXES = (".h", ".hpp", ".inl", ".inc")

# Approved D13 exception: the single 5-instruction MSR[SE] job-assert trap macro.
D13_ALLOWED_PATH = "src/GameShared/Jobs/CgsJobAssertBuffer.h"

# Protected repository paths a matching worker may never touch without explicit override.
PROTECTED_PREFIXES = ("src/pc/", "tools/", "progress/")
PROTECTED_EXACT = {"tools/build_x360.py"}

# Regexes over MASKED code (comments and string interiors blanked)
INLINE_ASM_RE = re.compile(r"\b(?:__asm|asm|__emit)\b")
VOLATILE_RE = re.compile(r"\bvolatile\b")
PRAGMA_CODEGEN_RE = re.compile(
    r"#\s*pragma\s+(?:optimize|auto_inline|inline_depth|inline_recursion|pack)\b"
)
INLINE_DIRECTIVE_RE = re.compile(r"\b__forceinline\b|__declspec\s*\(\s*noinline\s*\)")
GOTO_RE = re.compile(r"\bgoto\b")
UNSAFE_CAST_RE = re.compile(r"\b(?:const_cast|reinterpret_cast)\s*<")
OFFSET_HACK_RES = (
    re.compile(r"\*\s*reinterpret_cast\s*<[^>;\n]+>\s*\(\s*[A-Za-z_]\w*\s*\+\s*(?:0[xX][0-9A-Fa-f]+|\d+)"),
    re.compile(r"\*\s*\(\s*[A-Za-z_][\w:\s]*\*\s*\)\s*\(\s*[A-Za-z_]\w*\s*\+\s*(?:0[xX][0-9A-Fa-f]+|\d+)"),
)
FRIEND_CLASS_RE = re.compile(r"\bfriend\s+(?:class|struct)\b")
IDA_PLACEHOLDER_RE = re.compile(
    r"\b(?:sub|off|dword|unk|byte|word|qword|flt|dbl|stru|loc)_[0-9A-Fa-f]{6,8}\b"
)
RETIRED_ASSERT_RE = re.compile(r"\bCGS_ASSERT(?:_STREAM)?_MESSAGE_AT\b")
ASSERT_FILE_MACRO_RE = re.compile(r"\bCGS_(?:ASSERT|FAIL)(?:_STREAM)?_AT\s*\([^;\n]*\b__FILE__\b")
STATIC_ASSERT_FILE_ARR_RE = re.compile(r"\bstatic\s+const\s+char\s+KAC_ARTIST_ASSERT_FILE\s*\[")
HASH_LINE_RE = re.compile(r"^\s*#\s*line\b")
ASSERT_DO_WHILE_RE = re.compile(r"#\s*define\s+CGS_(?:ASSERT|FAIL)\w*[^\n]*\bdo\s*\{")
STATIC_CONST_FLOAT_RE = re.compile(r"\bstatic\s+const\s+(?:f32|f64|float|double)\s+[A-Za-z_]\w*")
DEBUG_PRINT_GUARD_RE = re.compile(r"\bif\s*\(\s*(?:gpDebugPrint\s*(?:!=\s*(?:0|NULL|nullptr))?|(?:0|NULL|nullptr)\s*!=\s*gpDebugPrint)\s*\)")
FLOAT_LITERAL_RE = re.compile(r"(?<![\w.])(-?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?[fF]?)\b")
TRIVIAL_FLOATS = {0.0, 1.0, -1.0, 0.5, -0.5, 2.0, -2.0}

# Regexes over RAW lines (comments & string literals visible)
FAKEMATCH_RE = re.compile(r"\bFAKEMATCH\b")
ARTIST_ADDR_RE = re.compile(r"\b0[xX]8[0-9A-Fa-f]{7}\b")
EVIDENCE_RE = re.compile(r"\b(?:0[xX]8[0-9A-Fa-f]{7}|DWARF|DecFIGS|SDK|XDK|LegacySrc|D1[0-9]|D20|no\s+DWARF)\b", re.I)
# Single unescaped backslash in a Windows path string literal: e.g. "d:\p4\b5_main" or "..\..\..\Game"
STRING_LITERAL_RE = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
PATH_START_RE = re.compile(r'(?:[A-Za-z]:|\.\.)\\(?!["\'])')
ESCAPED_QUOTE_RE = re.compile(r"\\[\"']")
DOUBLE_BACKSLASH_CLEAN_RE = re.compile(r"\\\\")

# Function header and local-variable extraction over masked C++03 code
# Qualifiers are optional: a free or file-static function is checked too (`static void Foo(...) {`).
# No two adjacent quantifiers may both match whitespace: on a long blank run (a masked comment
# block after a call) the backtracking between them is quadratic, and a free-function definition
# makes every call site a candidate. The lookbehind starts a match at a name, not inside one.
FUNC_DEF_RE = re.compile(
    r"(?<![\w~])"
    r"(?P<name>(?:[A-Za-z_~]\w*(?:<[^(){};]+>)?\s*::\s*)*"
    r"(?:operator\s*(?:<<|>>|<=|>=|==|!=|\+=|-=|\*=|/=|%=|&=|\|=|\^=|\+\+|--|->\*|->|\[\]|\(\)|[+\-*/%^&|~!=<>])"
    r"|~?[A-Za-z_]\w*))\s*"
    r"\((?P<params>(?:[^;{}()]|\([^()]*\))*)\)\s*"
    r"(?:const\b\s*)?(?:volatile\b\s*)?(?:override\b\s*)?"
    r"(?::[^{};]*)?\{"
)
LOCAL_DECL_RE = re.compile(
    r"^\s*(?:const\s+|volatile\s+|register\s+|static\s+|unsigned\s+|signed\s+|struct\s+|enum\s+|class\s+)*"
    r"(?P<type>[A-Za-z_][\w:]*(?:\s*<[^;{}<>]+>)?(?:\s*::\s*[A-Za-z_]\w*)*"
    r"(?:\s+(?:const|volatile|int|long|short|char))*)"
    r"(?P<ptr>(?:\s*[*&]+\s*(?:const\s+|volatile\s+)*|\s+))"
    r"(?P<name>[A-Za-z_]\w*)\s*"
    r"(?:\[[^\]]*\])*\s*(?:=|;|\()"
)
FOR_LOCAL_DECL_RE = re.compile(
    r"\bfor\s*\(\s*(?:const\s+|unsigned\s+|signed\s+)*"
    r"(?P<type>[A-Za-z_][\w:]*(?:\s*<[^;{}<>]+>)?)"
    r"(?:\s*[*&]+\s*(?:const\s+)?|\s+)"
    r"(?P<name>[A-Za-z_]\w*)\s*="
)
NON_TYPE_WORDS = {
    "return", "else", "if", "while", "for", "switch", "case", "default", "break", "continue",
    "goto", "delete", "new", "sizeof", "typedef", "using", "namespace", "public", "private",
    "protected", "throw", "try", "catch", "do", "struct", "class", "enum", "union", "friend",
    "CGS_ASSERT", "CGS_ASSERT_AT", "CGS_ASSERT_STREAM", "CGS_ASSERT_STREAM_AT",
    "CGS_FAIL", "CGS_FAIL_AT", "CGS_FAIL_STREAM", "CGS_FAIL_STREAM_AT",
}
REMOVED_CONST_RE = re.compile(r"\b(?:const|static)\b[^;\n]*\b(?P<name>(?:KAC|KAPC|KF|KI|KU|KB|KA)_[A-Z0-9_]+)\b")
# An assert with an explicit line, and that line (its last argument).
ASSERT_AT_LINE_RE = re.compile(r"\bCGS_(?:ASSERT|FAIL)\w*_AT\s*\(.*,\s*(\d+)\s*\)\s*;?\s*(?://.*)?$")
# A name followed by `(`: a call or a construction, over masked code.
CALL_NAME_RE = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
NOT_CALLS = NON_TYPE_WORDS | {"sizeof", "static_cast", "reinterpret_cast", "const_cast", "dynamic_cast",
                              "defined", "__alignof", "operator"}


def _call_names(masked: str) -> set[str]:
    return {m.group(1) for m in CALL_NAME_RE.finditer(masked)} - NOT_CALLS


def _dwarf_call_tail(qualified: str) -> str | None:
    """The plain name DWARF's call entry is called by in source; None for an operator, a
    constructor or a destructor, which source does not spell as a named call."""
    # Strip template arguments innermost first. Stop when nothing changes: `operator<` and
    # `operator<<` leave an unbalanced `<` that no pass removes.
    plain, previous = qualified, None
    while plain != previous:
        previous, plain = plain, re.sub(r"<[^<>]*>", "", plain)
    parts = [p for p in plain.split("::") if p]
    if not parts or "operator" in parts[-1] or parts[-1].startswith("~"):
        return None
    if len(parts) > 1 and parts[-1] == parts[-2]:
        return None
    return parts[-1]


class ArtistEvidence:
    """What the lint asks ARTIST: the value a cited constant address holds, and the source lines
    of a function's assert sites. Every answer is None when the image cannot tell."""

    def __init__(self, art):
        self.art = art
        self._lines: dict[str, set[int] | None] = {}

    def _bytes(self, address: int, length: int) -> bytes | None:
        """The image's bytes, or None when the image cannot answer. x360rd raises SystemExit when no
        image file exists (CI), which `except Exception` does not catch: that took every byte-match
        CI run down from 2026-12-07 21:19 to 2026-12-08 13:40."""
        try:
            return self.art.bytes(address, length)
        except (Exception, SystemExit):
            return None

    @classmethod
    def load(cls):
        """ARTIST from the local image, or None where it is not available (CI has no image)."""
        try:
            import artist as artist_mod
            art = artist_mod.Artist()
            art.bytes(artist_mod.TEXT_START, 4)
            return cls(art)
        except (Exception, SystemExit):
            return None

    def _load_target(self, address: int) -> int | None:
        """A cited code address is a load site: the address its `lfs`/`lfd` reads, from the `lis`
        that sets the base register within the 16 instructions before it."""
        import struct as _struct
        raw = self._bytes(address, 4)
        if raw is None:
            return None
        word, = _struct.unpack(">I", raw)
        if word >> 26 not in (48, 50):
            return None
        base, disp = (word >> 16) & 31, word & 0xFFFF
        disp -= 0x10000 if disp & 0x8000 else 0
        for back in range(1, 17):
            raw = self._bytes(address - 4 * back, 4)
            if raw is None:
                return None
            prev, = _struct.unpack(">I", raw)
            if prev >> 26 == 15 and (prev >> 16) & 31 == 0 and (prev >> 21) & 31 == base:
                return (((prev & 0xFFFF) << 16) + disp) & 0xFFFFFFFF
        return None

    def holds_float(self, address: int, value: float) -> bool | None:
        """True when `address` (or, for a code address, the constant its load reads) holds `value`
        as an f32 or f64 of either sign, anywhere in a 16-byte vector slot."""
        import struct as _struct
        import artist as artist_mod
        if artist_mod.TEXT_START <= address < artist_mod.TEXT_END:
            address = self._load_target(address)
            if address is None:
                return None
        patterns = set()
        for v in (value, -value):
            for fmt in (">f", ">d"):
                try:
                    patterns.add(_struct.pack(fmt, v))
                except (OverflowError, _struct.error):
                    pass
        window = b""
        for length in (16, 8, 4):
            window = self._bytes(address, length) or b""
            if window:
                break
        if not window:
            return None
        return any(window[k:k + len(p)] == p for p in patterns for k in range(0, len(window) - len(p) + 1, 4))

    def assert_lines(self, func_name: str) -> set[int] | None:
        """The source lines ARTIST's function asserts at (its `li r5,<line>` before FireAssert)."""
        if func_name in self._lines:
            return self._lines[func_name]
        import artist as artist_mod
        import coff
        import dossier
        want = artist_mod.normal_name(func_name)
        addresses = list(self.art.by_name.get(want, ()))
        if not addresses:
            suffix = "::" + want
            addresses = [a for name, addrs in self.art.by_name.items() if name.endswith(suffix) for a in addrs]
        lines: set[int] | None = None
        for address in addresses[:4]:
            size, _ = self.art.size(address)
            if not size:
                continue
            try:
                sites = dossier.extract_artist_asserts(coff.be_words(self.art.bytes(address, size)), address, self.art)
            except (Exception, SystemExit):
                continue
            lines = (lines or set()) | {s["line"] for s in sites if s.get("line") is not None}
        self._lines[func_name] = lines
        return lines


class Coverage:
    """How each evidence-backed check ended, so a check that could not run never reads as one that
    passed. `checked`: the evidence answered. `unverifiable`: the evidence is there but cannot
    answer (a citation the image cannot resolve, a function DWARF does not list). `skipped`: the
    evidence is absent (no ARTIST image, as in CI; no DWARF dumps)."""

    LABELS = {"float_citation": "float citations", "assert_removed": "removed asserts",
              "dwarf_function": "DWARF functions"}
    MISSING = {"float_citation": "no ARTIST image", "assert_removed": "no ARTIST image",
               "dwarf_function": "no DWARF dumps"}

    def __init__(self):
        self.counts: dict[tuple[str, str], int] = {}

    def add(self, check: str, outcome: str) -> None:
        self.counts[(check, outcome)] = self.counts.get((check, outcome), 0) + 1

    def to_dict(self) -> dict:
        out: dict[str, dict[str, int]] = {}
        for (check, outcome), n in sorted(self.counts.items()):
            out.setdefault(check, {})[outcome] = n
        return out

    def summary(self) -> str:
        parts = []
        for check, label in self.LABELS.items():
            got = {o: n for (c, o), n in self.counts.items() if c == check}
            if not got:
                continue
            bits = [f"{got[o]} {o}" for o in ("checked", "unverifiable") if got.get(o)]
            if got.get("skipped"):
                bits.append(f"{got['skipped']} skipped ({self.MISSING[check]})")
            parts.append(f"{label} {', '.join(bits)}")
        return "BYTEMATCH LINT evidence: " + ("; ".join(parts) if parts else "no evidence-backed check applied")


def _count(coverage: Coverage | None, check: str, outcome: str) -> None:
    if coverage is not None:
        coverage.add(check, outcome)


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str
    severity: str       # "error" | "warn"
    message: str
    snippet: str = ""

    def to_dict(self) -> dict:
        return {
            "path": self.path, "line": self.line, "rule": self.rule,
            "severity": self.severity, "message": self.message, "snippet": self.snippet,
        }


def mask_code(text: str) -> str:
    """Blank comments and string/char interiors, keeping length and newlines identical."""
    out: list[str] = []
    i, n = 0, len(text)
    state = None
    while i < n:
        c = text[i]
        two = text[i:i + 2]
        if state is None:
            if two == "//":
                out.append("  "); i += 2; state = "line"; continue
            if two == "/*":
                out.append("  "); i += 2; state = "block"; continue
            if c == '"':
                out.append(c); i += 1; state = "str"; continue
            if c == "'":
                out.append(c); i += 1; state = "char"; continue
            out.append(c); i += 1; continue
        if state == "line":
            if c == "\n":
                out.append("\n"); state = None
            else:
                out.append(" ")
            i += 1; continue
        if state == "block":
            if two == "*/":
                out.append("  "); i += 2; state = None
            else:
                out.append("\n" if c == "\n" else " ")
            i += 1; continue
        if c == "\\":
            out.append("  " if i + 1 < n else " "); i += 2; continue
        if (state == "str" and c == '"') or (state == "char" and c == "'"):
            out.append(c); state = None
        elif c == "\n":
            out.append("\n")
        else:
            out.append(" ")
        i += 1
    return "".join(out)


GUARD_CITATION_RE = re.compile(r"\bARTIST\b.*\bguard", re.I)
STATIC_DECL_RE = re.compile(r"^\s*static\b")


def _is_cited_guarded_static(raw_lines: list[str], ln: int) -> bool:
    """A function-local static whose comment block cites ARTIST's init guard (an address and the word
    guard). The X360 build can hold a guarded static the older PS3 DWARF lacks; ARTIST decides what
    exists (gui r33, CalculateBoostShardAlpha's lfFadeScale), so this is not a D20 invention."""
    if not STATIC_DECL_RE.match(raw_lines[ln - 1]):
        return False
    i = ln - 2
    block = []
    while i >= 0 and COMMENT_LINE_RE.match(raw_lines[i]) and len(block) < EVIDENCE_BLOCK_MAX:
        block.append(raw_lines[i])
        i -= 1
    text = " ".join(block)
    return bool(GUARD_CITATION_RE.search(text)) and bool(re.search(r"0x8[0-9A-Fa-f]{7}", text))


def _has_lone_backslash_path(raw_line: str) -> bool:
    # Read each C string literal with its escapes (an escaped quote does not end it), keep the ones
    # that start a path (a drive or `..` followed by a backslash that is not an escaped quote), and
    # flag any backslash left once the doubled ones and the escaped quotes are removed.
    for m in STRING_LITERAL_RE.finditer(raw_line):
        lit = m.group(1)
        if not PATH_START_RE.search(lit):
            continue
        cleaned = ESCAPED_QUOTE_RE.sub("", DOUBLE_BACKSLASH_CLEAN_RE.sub("", lit))
        if "\\" in cleaned:
            return True
    return False


COMMENT_LINE_RE = re.compile(r"^\s*(?://|/\*|\*)")
EVIDENCE_BLOCK_MAX = 60
# Generic structural lines that should never suppress content/scope checks when removed elsewhere.
TRIVIAL_MOVED_LINES = frozenset({"{", "}", "};", ");", "else", "else {", "} else {", "break;", "continue;", "return;"})


def _context_comment(raw_lines: list[str], line_idx_0: int, window: int = 3) -> str:
    """The line, up to `window` contiguous non-blank lines above it, and any contiguous comment
    block those lines continue.

    An evidence comment often runs longer than the window: a directive's citation can open a
    ten-line block whose last lines hold no address. A blank line always ends the block so a
    detached comment above a blank line cannot satisfy a citation below it.
    """
    lo = line_idx_0
    min_win = max(0, line_idx_0 - window)
    while lo > min_win and raw_lines[lo - 1].strip():
        lo -= 1
    k = lo - 1
    if COMMENT_LINE_RE.match(raw_lines[lo]):
        floor = max(0, lo - EVIDENCE_BLOCK_MAX)
        while k >= floor and COMMENT_LINE_RE.match(raw_lines[k]):
            k -= 1
    return "\n".join(raw_lines[k + 1:line_idx_0 + 1])


def normalize_line(line: str) -> str:
    """A line's text with whitespace runs collapsed: the key that recognises a moved line."""
    return " ".join(line.split())


def _find_enclosing_functions(masked_text: str) -> list[tuple[str, int, int, str]]:
    """Return [(qualified_name, start_line_1, end_line_1, body_masked)] for definitions in masked_text."""
    return [d[:4] for d in _find_function_definitions(masked_text)]


def _find_function_definitions(masked_text: str) -> list[tuple[str, int, int, str, str]]:
    """Like _find_enclosing_functions, plus each definition's parameter list text."""
    n = len(masked_text)
    line_starts = [0] + [m.end() for m in re.finditer(r"\n", masked_text)]

    def lineno(off: int) -> int:
        lo, hi = 0, len(line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if line_starts[mid] <= off:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    out = []
    for m in FUNC_DEF_RE.finditer(masked_text):
        name = re.sub(r"\s+", "", m.group("name"))
        tail = name.split("::")[-1].lstrip("~")
        # Control statements (`if (...) {`) and block macros (`FOREACH(...) {`) are not definitions.
        if tail in NON_TYPE_WORDS or (tail.upper() == tail and any(c.isalpha() for c in tail)):
            continue
        open_idx = m.end() - 1
        depth, j = 0, open_idx
        while j < n:
            ch = masked_text[j]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        out.append((name, lineno(m.start()), lineno(j), masked_text[open_idx + 1:j], m.group("params")))
    return out


# The tree's width typedefs, as DWARF spells the types.
_TYPE_ALIASES = {"u8": "uint8_t", "s8": "int8_t", "u16": "uint16_t", "s16": "int16_t", "u32": "uint32_t",
                 "s32": "int32_t", "u64": "uint64_t", "s64": "int64_t", "f32": "float", "f64": "double"}


def _param_type_key(type_text: str) -> tuple[str, int]:
    """A parameter type reduced to its unqualified base name and its pointer/reference depth."""
    text = re.sub(r"\b(?:const|volatile|struct|class|enum|typename)\b", " ", type_text)
    depth = text.count("*") + text.count("&")
    text = re.sub(r"[*&]", " ", text)
    while re.search(r"<[^<>]*>", text):
        text = re.sub(r"<[^<>]*>", "", text)
    words = text.split()
    base = words[-1].split("::")[-1] if words else ""
    return _TYPE_ALIASES.get(base, base), depth


def select_overloads(entries: list, params_text: str | None) -> list:
    """The DWARF entries for the overload our definition is: same parameter count, and among
    several of that count, the ones whose parameter types agree best. An overload DWARF does not
    list matches nothing (its checks are unverifiable), never another overload's names."""
    if params_text is None:
        return list(entries)
    ours = dwarf._split_params(params_text)
    same = [e for e in entries if len(e.params) == len(ours)]
    if len(same) <= 1:
        return same
    keys = [_param_type_key(t) for t, _ in ours]

    def agreement(entry) -> int:
        return sum(_param_type_key(t) == key for (t, _), key in zip(entry.params, keys))

    best = max(agreement(e) for e in same)
    return [e for e in same if agreement(e) == best]


def _calls_of_helpers(helpers: set[str], rel: str, unity_tu: str | None, droot) -> set[str]:
    """The plain names every DWARF entry of each helper calls."""
    held: set[str] = set()
    for helper in sorted(helpers)[:8]:
        for entry in dwarf.lookup_function(helper, source_rel=rel, unity_tu=unity_tu, dwarf_root=droot):
            held |= {tail for call in entry.calls if (tail := _dwarf_call_tail(call))}
    return held


def _extract_added_locals(masked_lines: list[str], added_line_nums: set[int],
                          start_line: int, end_line: int) -> list[tuple[int, str]]:
    """Return [(line_1, var_name)] for local variable declarations introduced on added lines."""
    found: list[tuple[int, str]] = []
    for ln in sorted(added_line_nums):
        if not (start_line < ln < end_line):
            continue
        line = masked_lines[ln - 1]
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "case ", "default:", "return ", "return;")):
            continue
        fm = FOR_LOCAL_DECL_RE.search(line)
        if fm:
            ty = fm.group("type").split("::")[-1]
            if ty not in NON_TYPE_WORDS:
                found.append((ln, fm.group("name")))
            continue
        lm = LOCAL_DECL_RE.match(line)
        if not lm:
            continue
        ty_first = lm.group("type").split()[0].split("::")[-1]
        name = lm.group("name")
        if ty_first in NON_TYPE_WORDS or name in NON_TYPE_WORDS:
            continue
        # Reject function calls like `Foo(x)` or `obj.Method(x)` mistakenly matched as ctor decls:
        # a ctor local decl `Type name(args)` has NO `.` or `->` before name and is followed by `(`
        # only when `type` is clearly a type (not a lowercase call).
        if stripped.endswith(")") or stripped.endswith(");"):
            after_name = line[lm.end("name"):].lstrip()
            if after_name.startswith("(") and ty_first[0].islower() and ty_first not in (
                "int", "float", "double", "char", "bool", "long", "short", "s8", "s16", "s32", "s64",
                "u8", "u16", "u32", "u64", "f32", "f64", "size_t", "uintptr_t", "intptr_t",
            ):
                continue
        found.append((ln, name))
        # Further declarators of the same statement: `int a = 0, b = 1;` declares `b` too.
        found.extend((ln, extra) for extra in _more_declarators(line[lm.end("name"):]))
    return found


def _more_declarators(rest: str) -> list[str]:
    """Names after top-level commas in the rest of a declaration (initializers' commas are nested)."""
    rest = rest.split(";", 1)[0]
    names, depth, start = [], 0, None
    for i, ch in enumerate(rest):
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth -= 1
        elif ch == "," and depth == 0:
            if start is not None:
                names.append(rest[start:i])
            start = i + 1
    if start is not None:
        names.append(rest[start:])
    out = []
    for part in names:
        m = re.match(r"\s*[*&\s]*(?:const\s+)?([A-Za-z_]\w*)\s*(?:\[|=|\(|$)", part)
        if m and m.group(1) not in NON_TYPE_WORDS:
            out.append(m.group(1))
    return out


def _count_bare_scopes_added(masked_lines: list[str], added_line_nums: set[int],
                             start_line: int, end_line: int) -> list[int]:
    """Find added standalone `{` lines (bare lexical blocks, not control-flow/switch/macro)."""
    bare: list[int] = []
    ctrl = re.compile(r"\b(?:if|else|for|while|switch|do|try|catch|namespace|struct|class|enum|union)\b|:\s*$")
    for ln in sorted(added_line_nums):
        if not (start_line < ln < end_line):
            continue
        if masked_lines[ln - 1].strip() != "{":
            continue
        prev = ""
        for k in range(ln - 2, max(start_line - 1, ln - 5), -1):
            s = masked_lines[k].strip()
            if s:
                prev = s
                break
        if prev and (prev.endswith(";") or prev.endswith("{") or prev.endswith("}")):
            if not ctrl.search(prev):
                bare.append(ln)
    return bare


def load_scope_patterns(scope_file: Path | None) -> list[str]:
    if scope_file is None or not scope_file.is_file():
        return []
    out = []
    for raw in scope_file.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if s and not s.startswith("#"):
            out.append(s.replace("\\", "/"))
    return out


def _matches_scope(rel_path: str, patterns: list[str]) -> bool:
    norm = rel_path.replace("\\", "/")
    for pat in patterns:
        if pat.endswith("/") and norm.startswith(pat):
            return True
        if fnmatch.fnmatch(norm, pat) or norm == pat:
            return True
    return False


def lint_file_diff(
    rel_path: str,
    text: str,
    added_lines: set[int],
    removed_lines: list[str] | None = None,
    *,
    is_new_file: bool = False,
    profile: str = "standard",
    scope_patterns: list[str] | None = None,
    dwarf_root: Path | str | None = None,
    allow_build_script: bool = False,
    unity_tu: str | None = None,
    moved_lines: frozenset[str] | set[str] | None = None,
    removed_at: list[tuple[int, str]] | None = None,
    evidence=None,
    coverage: Coverage | None = None,
) -> list[Violation]:
    """Lint one file's added/removed diff lines under `profile` ('standard' or 'strict').

    `moved_lines` holds the normalized text of every line the same change removes, in any file.
    An added line whose text is among them was moved (a body moved into its header, a block
    reordered), not written: the content checks skip it, since it was already in the tree.

    `removed_at` lists this file's removed lines with their position in the new text, so a removal
    can be tied to the function it came from. `evidence` (an ArtistEvidence) lets the checks that
    need ARTIST run: a cited constant's value, a removed assert ARTIST still has. Without it they
    are skipped, and `coverage` (a Coverage) records how every evidence-backed check ended.
    """
    rel = rel_path.replace("\\", "/")
    if moved_lines:
        all_lines = text.splitlines()
        effective_moved = {m for m in moved_lines if m and m not in TRIVIAL_MOVED_LINES}
        added_lines = {ln for ln in added_lines
                       if not (1 <= ln <= len(all_lines) and normalize_line(all_lines[ln - 1]) in effective_moved)}
    strict = profile == "strict"
    violations: list[Violation] = []

    # 1. File-level path and scope constraints
    if rel.startswith("src/pc/") or "/pc/" in rel.lower():
        violations.append(Violation(rel, 1, "pc_path_forbidden", "error",
                                    "PC source paths are never modified or built on x360"))
        return violations

    if (rel in PROTECTED_EXACT or rel.startswith(PROTECTED_PREFIXES)) and not (
        allow_build_script and rel == "tools/build_x360.py"
    ):
        violations.append(Violation(rel, 1, "protected_path", "error",
                                    f"modifying protected path {rel} is forbidden in byte-match lanes"))
        return violations

    if scope_patterns and not _matches_scope(rel, scope_patterns):
        violations.append(Violation(rel, 1, "out_of_scope", "error",
                                    f"{rel} is outside the lane's allowed scope"))

    suffix = Path(rel).suffix.lower()
    if strict:
        if is_new_file and suffix in HEADER_SUFFIXES:
            violations.append(Violation(rel, 1, "new_header_forbidden", "error",
                                        "creating new header files is forbidden in strict mode (prevents invented headers)"))
        elif suffix in HEADER_SUFFIXES:
            violations.append(Violation(rel, 1, "header_edit_forbidden", "error",
                                        "header edits are forbidden in strict/small-model mode; escalate needs_header"))

    if suffix not in SOURCE_SUFFIXES:
        return violations

    raw_lines = text.splitlines()
    masked_text = mask_code(text)
    masked_lines = masked_text.splitlines()

    # 2. Line-level checks over added lines
    for ln in sorted(added_lines):
        if ln < 1 or ln > len(raw_lines):
            continue
        raw = raw_lines[ln - 1]
        masked = masked_lines[ln - 1] if ln <= len(masked_lines) else ""
        ctx = _context_comment(raw_lines, ln - 1, window=3)
        snippet = raw.strip()[:140]

        # Maintainer decision 2026-12-25: assembly is allowed where it is the only way, that is where
        # ARTIST shows the original wrote it. The comment above it must say so and name the address.
        if (INLINE_ASM_RE.search(masked) and rel != D13_ALLOWED_PATH
                and (strict or not re.search(r"ARTIST.*0x8[0-9A-Fa-f]{7}|0x8[0-9A-Fa-f]{7}.*ARTIST", ctx, re.S))):
            violations.append(Violation(rel, ln, "inline_asm", "error",
                                        "inline assembly / __emit needs a comment above it that names the ARTIST address "
                                        "and shows the original wrote assembly there",
                                        snippet))

        if PRAGMA_CODEGEN_RE.search(masked):
            violations.append(Violation(rel, ln, "pragma_codegen", "error",
                                        "codegen #pragma (optimize/auto_inline/inline_depth/pack) is forbidden (D10/D17/D19)",
                                        snippet))

        if VOLATILE_RE.search(masked):
            if strict or not EVIDENCE_RE.search(ctx):
                violations.append(Violation(rel, ln, "volatile_added", "error",
                                            "volatile is forbidden without DWARF/SDK/sibling evidence (and always banned in strict mode)",
                                            snippet))

        if INLINE_DIRECTIVE_RE.search(masked):
            if strict:
                violations.append(Violation(rel, ln, "inline_directive", "error",
                                            "__forceinline / __declspec(noinline) are forbidden in strict/small-model mode",
                                            snippet))
            elif not EVIDENCE_RE.search(ctx):
                violations.append(Violation(rel, ln, "inline_directive_uncited", "error",
                                            "inlining directive requires an adjacent comment citing ARTIST address or DWARF/SDK evidence (D19)",
                                            snippet))

        if GOTO_RE.search(masked) and (strict or not EVIDENCE_RE.search(ctx)):
            violations.append(Violation(rel, ln, "goto_added", "error",
                                        "goto is forbidden without explicit ARTIST/DWARF evidence (banned in strict mode)",
                                        snippet))

        if UNSAFE_CAST_RE.search(masked) and (strict or not EVIDENCE_RE.search(ctx)):
            violations.append(Violation(rel, ln, "unsafe_cast", "error",
                                        "const_cast / reinterpret_cast forbidden in strict mode (needs citation in standard mode)",
                                        snippet))

        for rx in OFFSET_HACK_RES:
            if rx.search(masked):
                violations.append(Violation(rel, ln, "offset_hack", "error",
                                            "raw pointer offset cast `*(T*)(p + N)` is forbidden; recover the struct field",
                                            snippet))
                break

        if FRIEND_CLASS_RE.search(masked) and (strict or not EVIDENCE_RE.search(ctx)):
            violations.append(Violation(rel, ln, "friend_added", "error",
                                        "adding `friend class` requires DWARF evidence (banned in strict mode)",
                                        snippet))

        if FAKEMATCH_RE.search(raw) and strict:
            violations.append(Violation(rel, ln, "fakematch_forbidden", "error",
                                        "FAKEMATCH grants no exception and is forbidden in strict/small-model mode",
                                        snippet))

        ida_m = IDA_PLACEHOLDER_RE.search(masked)
        if ida_m:
            violations.append(Violation(rel, ln, "ida_placeholder", "error",
                                        f"IDA placeholder identifier `{ida_m.group(0)}` is forbidden in code",
                                        snippet))

        if RETIRED_ASSERT_RE.search(masked):
            violations.append(Violation(rel, ln, "retired_assert", "error",
                                        "retired CGS_ASSERT*_MESSAGE_AT wrapper; use CGS_ASSERT_AT / CGS_ASSERT_STREAM_AT",
                                        snippet))

        if ASSERT_FILE_MACRO_RE.search(masked):
            violations.append(Violation(rel, ln, "assert_uses_file_macro", "error",
                                        "CGS_ASSERT*_AT must pass ARTIST's historical path literal, never __FILE__",
                                        snippet))

        if STATIC_ASSERT_FILE_ARR_RE.search(masked):
            violations.append(Violation(rel, ln, "assert_file_array", "error",
                                        "use `#define CGS_ARTIST_FILE \"...\"` literal, not `static const char[]`",
                                        snippet))

        if HASH_LINE_RE.search(masked):
            violations.append(Violation(rel, ln, "hash_line_forbidden", "error",
                                        "never use `#line` for assertion locations",
                                        snippet))

        if ASSERT_DO_WHILE_RE.search(masked):
            violations.append(Violation(rel, ln, "assert_do_while", "error",
                                        "assert macros must use plain `if` / bare block, never `do { } while (0)` (D12)",
                                        snippet))

        if _has_lone_backslash_path(raw):
            violations.append(Violation(rel, ln, "lone_backslash_path", "error",
                                        "unescaped single backslash in Windows path string literal; double backslashes `\\\\`",
                                        snippet))

        if STATIC_CONST_FLOAT_RE.search(masked) and (strict or not EVIDENCE_RE.search(ctx)):
            violations.append(Violation(rel, ln, "invented_static_const_float", "error",
                                        "static const float breaks unity .rdata literal pooling unless DWARF/ARTIST attests it",
                                        snippet))

        if DEBUG_PRINT_GUARD_RE.search(masked):
            violations.append(Violation(rel, ln, "debug_print_null_guard", "error",
                                        "ARTIST does not null-guard gpDebugPrint; write `if ((gxMessageFilterFlags & 1) != 0) *gpDebugPrint << ...`",
                                        snippet))

        # Uncited non-trivial float literals (R8)
        for fm in FLOAT_LITERAL_RE.finditer(masked):
            lit = fm.group(1)
            try:
                val = float(lit.rstrip("fF"))
            except ValueError:
                continue
            if val in TRIVIAL_FLOATS:
                continue
            # A literal's citation is on its own line or in comment lines above it: another code
            # line's trailing comment cites THAT line's constant (world r28: `62500.0f` under
            # `48400.0f; // 0x82F242CC` read as a mismatch).
            ctx_lines = ctx.split("\n")
            own = "\n".join([l for l in ctx_lines[:-1] if COMMENT_LINE_RE.match(l)] + ctx_lines[-1:])
            cited = [int(a, 16) for a in ARTIST_ADDR_RE.findall(own)]
            if not cited:
                violations.append(Violation(rel, ln, "uncited_float_constant", "error",
                                            f"non-trivial float constant `{lit}` must cite its ARTIST 0x82...... address (R8)",
                                            snippet))
                break
            # The citation must be real: a cited data address holds the value; a cited load site
            # reads it. One that cannot be read (a function's own address) proves nothing either way.
            if evidence is None:
                _count(coverage, "float_citation", "skipped")
                continue
            verdicts = [evidence.holds_float(a, val) for a in cited]
            if all(v is False for v in verdicts):
                _count(coverage, "float_citation", "checked")
                violations.append(Violation(rel, ln, "float_citation_mismatch", "error",
                                            f"`{lit}` cites {', '.join('0x%08X' % a for a in cited)}, but ARTIST's image "
                                            "holds no such value there (R8: read the constant from the image)",
                                            snippet))
                break
            _count(coverage, "float_citation", "checked" if any(v is True for v in verdicts) else "unverifiable")

    # 3. DWARF-backed D20 (undeclared locals & nested bare scopes) and R5 (removed DWARF constants),
    #    R1 (a call DWARF lists, removed: a hand expansion) and R6 (an assert ARTIST still has, removed)
    droot = dwarf.find_dwarfdump_root(dwarf_root)
    definitions = _find_function_definitions(masked_text) if (added_lines or removed_at) else []
    funcs = [d[:4] for d in definitions]
    params_of = [d[4] for d in definitions]
    removed_in: dict[int, list[tuple[int, str]]] = {}
    for pos, rtext in removed_at or ():
        inside = [k for k, (_, start_ln, end_ln, _) in enumerate(funcs) if start_ln <= pos <= end_ln]
        if inside:
            removed_in.setdefault(inside[-1], []).append((pos, rtext))

    if removed_in:
        present = {normalize_line(line) for line in raw_lines}
        for k, removed in removed_in.items():
            fn_name, start_ln, end_ln, _body = funcs[k]
            ours = {int(m.group(1)) for line in raw_lines[start_ln - 1:end_ln]
                    for m in [ASSERT_AT_LINE_RE.search(line)] if m}
            for pos, rtext in removed:
                m = ASSERT_AT_LINE_RE.search(rtext)
                if not m or normalize_line(rtext) in present or int(m.group(1)) in ours:
                    continue
                if evidence is None:
                    _count(coverage, "assert_removed", "skipped")
                    continue
                artist_lines = evidence.assert_lines(fn_name)
                _count(coverage, "assert_removed", "unverifiable" if artist_lines is None else "checked")
                if artist_lines and int(m.group(1)) in artist_lines:
                    violations.append(Violation(
                        rel, pos, "assert_removed", "error",
                        f"removes the assert of line {m.group(1)}, which ARTIST's `{fn_name}` still makes (R6): "
                        "keep it, or cite why it goes",
                        rtext.strip()[:140],
                    ))

    if droot is None:
        for k, (_fn, start_ln, end_ln, _body) in enumerate(funcs):
            if k in removed_in or any(start_ln <= ln <= end_ln for ln in added_lines):
                _count(coverage, "dwarf_function", "skipped")
    else:
        for k, (fn_name, start_ln, end_ln, body) in enumerate(funcs):
            touched = {ln for ln in added_lines if start_ln <= ln <= end_ln}
            if not touched and k not in removed_in:
                continue
            # Only the overload our definition is: another overload's locals and calls prove nothing.
            d_entries = select_overloads(
                dwarf.lookup_function(fn_name, source_rel=rel, unity_tu=unity_tu, dwarf_root=droot), params_of[k])
            _count(coverage, "dwarf_function", "checked" if d_entries else "unverifiable")
            if not d_entries:
                continue
            if k in removed_in:
                listed = {tail for de in d_entries for call in de.calls if (tail := _dwarf_call_tail(call))}
                removed_calls = set().union(*(_call_names(mask_code(r)) for _, r in removed_in[k]))
                dropped = (listed & removed_calls) - _call_names(body)
                if dropped:
                    # A call moved into a helper the body now calls is not dropped: the helper's own
                    # DWARF entry lists it (the hand expansion became the call, R1's very fix).
                    new_calls = set().union(*(_call_names(masked_lines[ln - 1]) for ln in touched)) - dropped
                    dropped -= _calls_of_helpers(new_calls, rel, unity_tu, droot)
                for callee in sorted(dropped):
                    violations.append(Violation(
                        rel, removed_in[k][0][0], "dwarf_call_dropped", "error",
                        f"`{fn_name}` no longer calls `{callee}`, which DWARF lists among its calls (R1, D12: "
                        "call the helper, never hand-expand it; ARTIST may inline it)",
                    ))
            if not touched:
                continue
            # Union allowed locals across the entries of this overload (one per unit that compiled it)
            allowed = set()
            max_blocks = 0
            for de in d_entries:
                allowed |= de.allowed_local_names
                max_blocks = max(max_blocks, de.nested_blocks)
            for ln, var_name in _extract_added_locals(masked_lines, touched, start_ln, end_ln):
                if var_name not in allowed and not _is_cited_guarded_static(raw_lines, ln):
                    violations.append(Violation(
                        rel, ln, "dwarf_undeclared_local", "error",
                        f"local `{var_name}` in `{fn_name}` is absent from DecFIGS DWARF ({sorted(allowed)[:12]}) (D20)",
                        raw_lines[ln - 1].strip()[:140],
                    ))
            if max_blocks == 0:
                for ln in _count_bare_scopes_added(masked_lines, touched, start_ln, end_ln):
                    violations.append(Violation(
                        rel, ln, "dwarf_extra_scope", "error",
                        f"bare nested `{{ }}` scope in `{fn_name}` is absent from DecFIGS DWARF (D20)",
                        raw_lines[ln - 1].strip()[:140],
                    ))

        if removed_lines:
            fvars = dwarf.lookup_file_vars(rel, dwarf_root=droot)
            dwarf_const_names = {v.name for v in fvars if v.name.startswith(("KAC_", "KAPC_", "KF_", "KI_", "KU_", "KB_", "KA_"))}
            if dwarf_const_names:
                for rline in removed_lines:
                    cm = REMOVED_CONST_RE.search(rline)
                    if cm and cm.group("name") in dwarf_const_names:
                        if cm.group("name") not in text:
                            violations.append(Violation(
                                rel, 1, "dwarf_removed_constant", "error",
                                f"removed DWARF-declared constant `{cm.group('name')}` (R5)",
                                rline.strip()[:140],
                            ))

    return violations


def parse_unified_diff(diff_text: str, removed_positions: dict | None = None) -> dict[str, tuple[set[int], list[str], bool]]:
    """Parse `git diff -U0` into `{rel_path: (added_line_numbers_1based, removed_lines, is_new_file)}`.

    When `removed_positions` is a dict, it also receives `{rel_path: [(new_line, removed_text)]}`:
    where each removed line sat in the new text (the hunk's new start), to find its function."""
    result: dict[str, tuple[set[int], list[str], bool]] = {}
    cur_path: str | None = None
    cur_line = 0
    is_new = False

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            cur_path = None
            is_new = False
            continue
        if line.startswith("new file mode "):
            is_new = True
            continue
        if line.startswith("+++ b/"):
            cur_path = line[6:].strip()
            result.setdefault(cur_path, (set(), [], is_new))
            continue
        if line.startswith("+++ /dev/null"):
            cur_path = None
            continue
        if cur_path is None:
            continue
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if m:
                cur_line = int(m.group(1))
            continue
        if line.startswith("+") and not line.startswith("+++"):
            result[cur_path][0].add(cur_line)
            cur_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            result[cur_path][1].append(line[1:])
            if removed_positions is not None:
                removed_positions.setdefault(cur_path, []).append((max(cur_line, 1), line[1:]))
        else:
            cur_line += 1
    return result


def _git(tree: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise SystemExit(f"git {' '.join(args)}: {res.stderr.strip()}")
    return res.stdout


CPP_INCLUDE_RE = re.compile(r'^\s*#\s*include\s*"([^"]+\.(?:cpp|c))"')


def _resolve_include(tree: Path, including_rel: str, include: str) -> str | None:
    """The tree path an `#include "x.cpp"` names: relative to the including file, then to src/."""
    for candidate in (Path(including_rel).parent / include, Path("src") / include, Path(include)):
        norm = os.path.normpath(str(candidate)).replace("\\", "/")
        if (tree / norm).is_file():
            return norm.lower()
    return None


def unity_members_twice(tree: Path, rel: str, added: list[tuple[int, str]]) -> list[Violation]:
    """An added `#include "member.cpp"` whose member another linked source already compiles: the
    XEX link then fails on duplicate symbols (record 124 and 125: GameTalk, EffectsArbitrator,
    BaseCollisionGenerator). Sources the XEX link excludes do not count."""
    try:
        exclusions = json.loads((tree / "tools/x360/xex_link_exclusions.json").read_text(encoding="utf-8"))
        excluded = {path.lower() for path, _reason in exclusions.get("exclusions", ())}
    except (OSError, ValueError):
        excluded = set()
    out: list[Violation] = []
    for ln, line in added:
        m = CPP_INCLUDE_RE.match(line)
        target = _resolve_include(tree, rel, m.group(1)) if m else None
        if target is None or rel.lower() in excluded:
            continue
        pattern = r'#\s*include\s*"[^"]*' + re.escape(Path(m.group(1)).name) + '"'
        hits = subprocess.run(["git", "-C", str(tree), "grep", "-n", "-E", pattern, "--", "src"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        for hit in hits.splitlines():
            path, _, rest = hit.partition(":")
            hit_line, _, hit_text = rest.partition(":")
            if path == rel or path.lower() in excluded:
                continue
            other = CPP_INCLUDE_RE.match(hit_text)
            if other and _resolve_include(tree, path, other.group(1)) == target:
                out.append(Violation(
                    rel, ln, "unity_member_twice", "error",
                    f"`{m.group(1)}` is already compiled by {path}:{hit_line}: a member .cpp compiles in "
                    "exactly one linked object, or the XEX link fails on duplicate symbols. Keep it in "
                    "the unit UNITY_MAP.md and ARTIST's link range place it in, and drop the other include",
                    line.strip()[:140],
                ))
    return out


def lint_git_diff(
    tree: Path,
    *,
    staged: bool = False,
    base: str | None = None,
    profile: str = "standard",
    scope_file: Path | None = None,
    dwarf_root: Path | str | None = None,
    allow_build_script: bool = False,
    evidence=None,
    coverage: Coverage | None = None,
) -> list[Violation]:
    """Lint a staged or working diff. `evidence` defaults to ARTIST from the local image (the
    constant and assert checks), when the image is there. `coverage` collects how every
    evidence-backed check ended."""
    if evidence is None:
        evidence = ArtistEvidence.load()
    if scope_file is None and (tree / ".lane-scope").is_file():
        scope_file = tree / ".lane-scope"
    patterns = load_scope_patterns(scope_file)
    if staged:
        diff_text = _git(tree, "diff", "--cached", "-U0", "--no-color")
    else:
        if base is None:
            res = subprocess.run(["git", "-C", str(tree), "merge-base", "HEAD", "origin/x360"],
                                 capture_output=True, text=True)
            base = res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else "HEAD"
        diff_text = _git(tree, "diff", "-U0", "--no-color", base)

    positions: dict = {}
    parsed = parse_unified_diff(diff_text, positions)
    # Every non-trivial line the change removes, in any file: an added line with the same text was moved.
    moved = frozenset(
        norm for _, removed, _ in parsed.values() for line in removed
        if (norm := normalize_line(line)) and norm not in TRIVIAL_MOVED_LINES
    )
    violations: list[Violation] = []
    for rel, (added, removed, is_new) in sorted(parsed.items()):
        if staged:
            blob = subprocess.run(["git", "-C", str(tree), "show", f":{rel}"],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
            if blob.returncode != 0:
                continue
            text = blob.stdout
        else:
            fp = tree / rel
            if not fp.is_file():
                continue
            text = fp.read_text(encoding="utf-8", errors="replace")
        unity = None
        unities = dwarf.find_unity_tu(rel, tree)
        if unities:
            unity = unities[0]
        violations.extend(lint_file_diff(
            rel, text, added, removed,
            is_new_file=is_new, profile=profile, scope_patterns=patterns,
            dwarf_root=dwarf_root, allow_build_script=allow_build_script, unity_tu=unity,
            moved_lines=moved, removed_at=positions.get(rel), evidence=evidence, coverage=coverage,
        ))
        lines = text.splitlines()
        violations.extend(unity_members_twice(
            tree, rel, [(ln, lines[ln - 1]) for ln in sorted(added) if 1 <= ln <= len(lines)]))
    return violations


LINT_ENFORCE_ENV = "BP_BYTEMATCH_LINT"


def hook_blocks(profile: str, tree: Path, environ=None) -> bool:
    """Whether a failing lint refuses the commit when the pre-commit hook runs it.

    A strict lane (`<tree>/.lane-profile` = strict) always blocks. A standard lane only warns until
    the maintainer turns enforcement on: `BP_BYTEMATCH_LINT=enforce` for one shell, or
    `git config bytematch.lintEnforce true` in the native repository for every checkout of it.
    Warning first keeps a false positive from stalling lanes that may not bypass hooks.
    """
    if profile == "strict":
        return True
    environ = os.environ if environ is None else environ
    if environ.get(LINT_ENFORCE_ENV, "").strip().lower() == "enforce":
        return True
    res = subprocess.run(["git", "-C", str(tree), "config", "--bool", "--get", "bytematch.lintEnforce"],
                         capture_output=True, text=True)
    return res.returncode == 0 and res.stdout.strip() == "true"


def format_violations(violations: list[Violation], verdict: str = "FAIL") -> str:
    if not violations:
        return "BYTEMATCH LINT: PASS (0 violations)"
    lines = [f"BYTEMATCH LINT: {verdict} ({len(violations)} violation(s))"]
    for v in violations:
        lines.append(f"  [{v.rule}] {v.path}:{v.line}: {v.message}")
        if v.snippet:
            lines.append(f"      {v.snippet}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="work match lint", description=__doc__.splitlines()[0])
    ap.add_argument("--tree", help="native x360 checkout (default: [x360].tree, BRN_X360_TREE or ./b5-x360)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="lint staged changes (used by pre-commit)")
    mode.add_argument("--diff", nargs="?", const="", metavar="BASE",
                      help="lint working diff vs BASE (default: merge-base HEAD origin/x360)")
    mode.add_argument("--files", nargs="+", help="lint every line of explicit source paths in --tree")
    ap.add_argument("--profile", choices=("standard", "strict"), default=None,
                    help="strict forbids directives/volatile/casts/headers (reads <tree>/.lane-profile if omitted)")
    ap.add_argument("--scope-file", type=Path, help="file of allowed path globs/prefixes (default: <tree>/.lane-scope)")
    ap.add_argument("--dwarf-dir", type=Path, help="override references/DecFIGS/dwarfdump location")
    ap.add_argument("--allow-build-script", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--hook", action="store_true",
                    help="pre-commit mode: violations block only a strict lane or when enforcement is on "
                         f"({LINT_ENFORCE_ENV}=enforce or `git config bytematch.lintEnforce true`), else they warn")
    args = ap.parse_args(argv)

    import bytematch
    tree = bytematch.find_tree(args.tree)
    profile = args.profile
    if profile is None:
        pf = tree / ".lane-profile"
        if pf.is_file() and pf.read_text(encoding="utf-8").strip() in ("standard", "strict"):
            profile = pf.read_text(encoding="utf-8").strip()
        else:
            profile = "standard"

    coverage = Coverage()
    if args.files:
        scope_file = args.scope_file or (tree / ".lane-scope" if (tree / ".lane-scope").is_file() else None)
        patterns = load_scope_patterns(scope_file)
        violations: list[Violation] = []
        evidence = ArtistEvidence.load()
        for f in args.files:
            rel = f.replace("\\", "/")
            fp = Path(f) if Path(f).is_absolute() else tree / rel
            if not fp.is_file():
                continue
            try:
                rel = fp.resolve().relative_to(tree.resolve()).as_posix()
            except ValueError:
                pass
            text = fp.read_text(encoding="utf-8", errors="replace")
            all_lines = set(range(1, len(text.splitlines()) + 1))
            violations.extend(lint_file_diff(
                rel, text, all_lines, profile=profile, scope_patterns=patterns,
                dwarf_root=args.dwarf_dir, allow_build_script=args.allow_build_script,
                evidence=evidence, coverage=coverage,
            ))
    else:
        violations = lint_git_diff(
            tree,
            staged=args.staged,
            base=(args.diff or None) if args.diff is not None else None,
            profile=profile,
            scope_file=args.scope_file,
            dwarf_root=args.dwarf_dir,
            allow_build_script=args.allow_build_script,
            coverage=coverage,
        )

    blocking = bool(violations) and (not args.hook or hook_blocks(profile, tree))
    if args.json:
        print(json.dumps({"passed": not violations, "blocking": blocking, "profile": profile,
                          "violations": [v.to_dict() for v in violations],
                          "coverage": coverage.to_dict()}, indent=1))
    else:
        print(format_violations(violations, "FAIL" if blocking else "WARN"))
        print(coverage.summary())
        if violations and not blocking:
            print("BYTEMATCH LINT: warnings only (standard lane, enforcement off); the commit proceeds. "
                  "Fix them or cite the evidence; enforcement: "
                  f"{LINT_ENFORCE_ENV}=enforce or `git config bytematch.lintEnforce true`.")
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
