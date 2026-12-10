"""Where a ledger TU really lives when DWARF filed it under a toolchain header.

The DecFIGS key of a function is the file of its first line entry. For a few dozen game
functions that entry is an inlined PS3 Cell SDK header on the build machine
(C:/WINDOWS/TEMP/DBSWORK/.../gcm_implementation_sub.h, altivec.h, ppu_intrinsics_gcc.h).
`real_tu` names the file that defines such a function instead. Shared by the PC ledger's
TU index (tools/work/build_tu_index.py) and the byte-match universe (bytematch.py).
"""
from __future__ import annotations

import json
from pathlib import Path
import posixpath
import re

REPO = Path(__file__).resolve().parents[2]
DECFIGS_FILES = REPO / "references" / "DecFIGS" / "decfigs_func_files.json"   # local input
_TOOLCHAIN = re.compile(r"(?:^|/)[A-Za-z]:/|^/|DBSWORK|/usr/local/cell", re.IGNORECASE)
_SDK_INCLUDE = re.compile(r"(?:^|/)SDKs/.+/include/")
_SOURCE_EXT = (".cpp", ".c", ".cc", ".cxx")


def is_toolchain_path(path):
    """A TU path outside the game tree: an absolute path of the PS3 build machine (the Cell SDK's
    gcm, altivec and ppu intrinsics headers under C:/WINDOWS/TEMP/DBSWORK/...). DWARF names one
    when a function's first line entry is an inlined toolchain header."""
    return bool(path) and bool(_TOOLCHAIN.search(path))


def _norm_path(path):
    return posixpath.normpath(path.replace("\\", "/"))


def real_tu(tu, *, decfigs=None, native=(), tu_keys=()):
    """The ledger TU for a function, with a toolchain TU replaced by the file that defines it.

    `tu` is kept unless it is a toolchain path. The replacement, in order: DecFIGS's home file
    (the file of the entry span) when it is a game source file; else the one game source file
    among the DecFIGS spans (the entry span can itself be an inlined SDK math header); else the
    native source that defines the function, unity files aside; else DecFIGS's home file when it
    is a game header. Each is spelled like the ledger's existing TU for the same file, when there
    is one. With no evidence the function is left unassigned (None), never under a toolchain path.
    """
    if not is_toolchain_path(tu):
        return tu
    spelled = {}
    for key in tu_keys:
        if not is_toolchain_path(key) and ":" not in key:
            spelled.setdefault(_norm_path(key), key)

    def ledger_name(path):
        return spelled.get(_norm_path(path), path)

    def game(path):
        return bool(path) and not is_toolchain_path(path) and not _SDK_INCLUDE.search(path)

    decfigs = decfigs or {}
    home = decfigs.get("home_file")
    if game(home) and home.lower().endswith(_SOURCE_EXT):
        return ledger_name(home)
    spans = sorted({f for f in decfigs.get("inlined_files") or [] if game(f) and f.lower().endswith(_SOURCE_EXT)})
    if len(spans) == 1:
        return ledger_name(spans[0])
    files = sorted({s[len("src/"):] if s.startswith("src/") else s for s in native or []})
    own = [f for f in files if "unity" not in posixpath.basename(f).lower()] or files
    if own:
        known = [f for f in own if _norm_path(f) in spelled]
        return ledger_name((known or own)[0])
    if game(home):
        return ledger_name(home)
    return None


def decfigs_entries(identity, path=DECFIGS_FILES):
    """{canonical name: DecFIGS func_files entry}, through identity's PS3 address; {} without the file."""
    if not Path(path).is_file():
        print(f"warning: {path} missing (a local input): toolchain TUs fall back to native sources", flush=True)
        return {}
    files = json.loads(Path(path).read_text(encoding="utf-8"))
    return {name: files[str(e["decfigs_ps3_addr"])] for name, e in identity.items()
            if e.get("decfigs_ps3_addr") is not None and str(e["decfigs_ps3_addr"]) in files}
