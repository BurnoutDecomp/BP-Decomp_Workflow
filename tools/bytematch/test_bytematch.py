"""Unit tests for the byte-match ledger: synthetic COFF objects, a fake ARTIST image.

Runs anywhere (CI is Linux): no XDK, no image, no dbghelp.
    python -m pytest tools/bytematch/test_bytematch.py -q
"""
from __future__ import annotations

import gzip
import json
import runpy
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import artist  # noqa: E402
import coff  # noqa: E402
import ledger  # noqa: E402
import sdk  # noqa: E402
import bytematch  # noqa: E402
from artist import Artist, PDATA_START, load_pack, packed_extents  # noqa: E402
from bytematch import BuildInputs, includes_from_log  # noqa: E402
from compare import compare  # noqa: E402

BLR = 0x4E800020
BL = 0x48000001          # bl with a zero displacement, as the compiler leaves it


def test_native_demangler_memoizes_only_successful_dbghelp_answers(monkeypatch):
    calls = []

    def decode(symbol, buffer, size, flags):
        calls.append(symbol)
        assert size == 8192 and flags == 0x1000
        if symbol == b"?retry@@" and calls.count(symbol) == 1:
            return 0
        buffer.value = b"Native::caf\xe9"
        return len(buffer.value)

    monkeypatch.setattr(artist, "_UNDNAME", None)
    monkeypatch.setattr(artist, "_DBGHELP", None, raising=False)
    monkeypatch.setattr(artist, "_DBGHELP_NAMES", {}, raising=False)
    monkeypatch.setattr(artist.ctypes, "WinDLL", lambda _: SimpleNamespace(UnDecorateSymbolName=decode), raising=False)
    assert artist.demangle("C_Function") == "C_Function"
    assert artist.demangle("?native@@") == artist.demangle("?native@@") == "Native::caf\xe9"
    assert artist.demangle("?retry@@") == "?retry@@"
    assert artist.demangle("?retry@@") == artist.demangle("?retry@@") == "Native::caf\xe9"
    assert calls == [b"?native@@", b"?retry@@", b"?retry@@"]

    names = {b"?native@@": b"Wine::First"}

    def overridden(symbol, buffer, size, flags):
        buffer.value = names[symbol]
        return len(buffer.value)

    monkeypatch.setattr(artist, "_UNDNAME", overridden)
    assert artist.demangle("?native@@") == "Wine::First"
    names[b"?native@@"] = b"Wine::Second"
    assert artist.demangle("?native@@") == "Wine::Second"
    monkeypatch.setattr(artist, "_UNDNAME", False)
    assert artist.demangle("?native@@") == "?native@@"


def test_input_state_resolves_xdk_header_paths():
    source = "src/User.cpp"
    header = "src/Engine/Config.h"
    submodule = "vendor/EAThread"
    compiler_log = "\n".join((
        r"Note: including file: D:\native\src\engine\Xbox\..\Config.h",
        r"Note: including file: D:\native\VENDOR\eathread\include\Thread.h",
        r"Note: including file: D:\XDK\include\xbox\xtl.h",
    ))
    index = {source: {"includes": includes_from_log(compiler_log, r"D:\native")}}
    entries = {source: ("blob", "source-blob"), header: ("blob", "old-header"),
               submodule: ("commit", "old-gitlink")}
    before = BuildInputs(entries).state(source, index)
    assert before == {source: "source-blob", header: "old-header", submodule: "old-gitlink"}

    updated = {**entries, header: ("blob", "new-header"), submodule: ("commit", "new-gitlink")}
    assert BuildInputs(updated).state(source, index) == {**before, header: "new-header", submodule: "new-gitlink"}


@pytest.mark.parametrize(("base", "stride"), [(None, 1), (2, 4)])
def test_image_reader_keeps_segment_precedence_across_slices(tmp_path, monkeypatch, base, stride):
    flat = tmp_path / "image.bin"
    flat.write_bytes(bytes(range(32)))
    monkeypatch.setenv("BRN_IMAGE_BIN", str(flat))
    rd = runpy.run_path(str(HERE.parent / "re" / "x360rd.py"))["rd"]
    data = flat.read_bytes()
    rd.__globals__.update(_m=data, _base=base, _segs=[(4, 6, 0), (2, 7, 2)])

    assert rd(2, 5) == bytes(data[(base or 0) + stride * i] for i in (2, 3, 0, 1, 6))
    with pytest.raises(KeyError, match="EA 00000007 not mapped"):
        rd(2, 6)
    rd.__globals__["_m"] = data[:(base or 0) + stride * 6]
    with pytest.raises(IndexError):
        rd(2, 5)


def make_object(functions, extra_symbols=(), weak=None, data=None):
    """A minimal PowerPC COFF: one COMDAT .text per function.

    functions: [(name, [words], [(offset, symbol_name, type)])]; relocation targets that
    are not functions become undefined externals. weak: {name: default name}, weak externals
    (storage class 105, one auxiliary record naming the default) placed after every other symbol.
    data: {name: bytes}, one COMDAT .rdata section per entry, its symbol defined at offset 0
    (the form the XDK gives a pooled string literal, `??_C@...`).
    """
    weak = dict(weak or {})
    data = dict(data or {})
    names = [f[0] for f in functions]
    data_names = list(data)
    externals = []
    for _, _, relocs in functions:
        for _, target, _ in relocs:
            if target not in names and target not in data and target not in externals and target not in weak:
                externals.append(target)
    externals += [s for s in extra_symbols if s not in externals]
    symbols = names + data_names + externals
    index = {name: i for i, name in enumerate(symbols)}
    for k, name in enumerate(weak):
        index[name] = len(symbols) + 2 * k
    nfun = len(functions)
    nsec = nfun + len(data)
    header_size, section_size = 20, 40
    pos = header_size + nsec * section_size
    sections, blobs = [], []
    for name, words, relocs in functions:
        code = struct.pack(">%dI" % len(words), *words)
        reloc_blob = b"".join(struct.pack("<IIH", off, index[target], typ) for off, target, typ in relocs)
        sections.append((pos, len(code), pos + len(code) if relocs else 0, len(relocs)))
        blobs.append(code + reloc_blob)
        pos += len(code) + len(reloc_blob)
    for blob in data.values():
        sections.append((pos, len(blob), 0, 0))
        blobs.append(blob)
        pos += len(blob)
    symptr = pos
    strtab = b""
    symtab = b""
    for i, name in enumerate(symbols):
        raw = name.encode()
        if len(raw) <= 8:
            field = raw.ljust(8, b"\0")
        else:
            field = struct.pack("<II", 0, 4 + len(strtab))
            strtab += raw + b"\0"
        if i < nfun:
            symtab += field + struct.pack("<IhHBB", 0, i + 1, 0x20, coff.CLASS_EXTERNAL, 0)
        elif i < nsec:
            symtab += field + struct.pack("<IhHBB", 0, i + 1, 0, coff.CLASS_EXTERNAL, 0)
        else:
            symtab += field + struct.pack("<IhHBB", 0, 0, 0x20, coff.CLASS_EXTERNAL, 0)
    for name, default in weak.items():
        raw = name.encode()
        if len(raw) <= 8:
            field = raw.ljust(8, b"\0")
        else:
            field = struct.pack("<II", 0, 4 + len(strtab))
            strtab += raw + b"\0"
        symtab += field + struct.pack("<IhHBB", 0, 0, 0x20, coff.CLASS_WEAK_EXTERNAL, 1)
        # IMAGE_AUX_SYMBOL_WEAK_EXTERN: TagIndex, Characteristics (3 = SEARCH_ALIAS), padding.
        symtab += struct.pack("<II10x", index[default], 3)
    nsym = len(symbols) + 2 * len(weak)
    head = struct.pack("<HHIIIHH", coff.MACHINE_PPCBE, nsec, 0, symptr, nsym, 0, 0)
    sect = b""
    for k, (rptr, rsize, relptr, nrel) in enumerate(sections):
        if k < nfun:
            sect += b".text\0\0\0" + struct.pack("<IIIIIIHHI", 0, 0, rsize, rptr, relptr, 0, nrel, 0,
                                                   coff.SCN_CNT_CODE | coff.SCN_LNK_COMDAT | 0x60000000)
        else:
            # IMAGE_SCN_CNT_INITIALIZED_DATA | IMAGE_SCN_MEM_READ
            sect += b".rdata\0\0" + struct.pack("<IIIIIIHHI", 0, 0, rsize, rptr, relptr, 0, nrel, 0,
                                                  0x40 | coff.SCN_LNK_COMDAT | 0x40000000)
    return head + sect + b"".join(blobs) + symtab + struct.pack("<I", 4 + len(strtab)) + strtab


class FakeArtist(Artist):
    """ARTIST with a handful of functions and a sparse image."""

    def __init__(self, functions, data=None):
        pack, self.memory = {}, dict(data or {})
        for address, name, words in functions:
            pack["0x%08X" % address] = {"name": name, "n": len(words), "unnamed": 1 if name.startswith("sub_") else 0}
            for i, w in enumerate(words):
                self.memory[address + 4 * i] = struct.pack(">I", w)
        super().__init__(pack=pack, read=self._read_memory)
        self._extents = {}
        self._exception_extents = {}

    def _read_memory(self, address, length):
        out = b""
        for a in range(address, address + length, 4):
            if a not in self.memory:
                raise KeyError("EA %08X not mapped" % a)
            out += self.memory[a]
        return out[:length]


def bl_to(source, target):
    return 0x48000001 | ((target - source) & 0x03FFFFFC)


def test_object_functions_and_relocations():
    obj = coff.ObjectFile(make_object([("Leaf", [0x38600001, BLR], []),
                                       ("Caller", [0x7C0802A6, BL, BLR], [(4, "Leaf", coff.REL_REL24)])]))
    fns = {f.symbol: f for f in obj.functions()}
    assert set(fns) == {"Leaf", "Caller"}
    assert fns["Leaf"].code == struct.pack(">II", 0x38600001, BLR)
    (reloc,) = fns["Caller"].relocs
    assert (reloc.offset, reloc.type, obj.symbols[reloc.symbol].name) == (4, coff.REL_REL24, "Leaf")


def test_long_symbol_names_come_from_the_string_table():
    long_name = "AVeryLongFunctionNameThatOverflowsEightBytes"
    obj = coff.ObjectFile(make_object([(long_name, [BLR], [])]))
    assert [f.symbol for f in obj.functions()] == [long_name]


def test_exact_delta_reports_gained_and_lost_exact_functions():
    def record(*rows):
        return {"functions": [{"artist": a, "artist_size": n, "name": f"F{a}", "status": s} for a, n, s in rows]}

    before = ledger.exact_functions([record(("82100000", 8, "exact"), ("82100010", 16, "exact"),
                                            ("82100020", 4, "nonmatching"))])
    # A function counts as exact when any record holds it exact (best copy across objects).
    after = ledger.exact_functions([record(("82100000", 8, "nonmatching"), ("82100020", 4, "exact")),
                                    record(("82100000", 8, "exact"))])
    gained, lost = ledger.exact_delta(before, after)
    assert gained == {"82100020": (4, "F82100020")}
    assert lost == {"82100010": (16, "F82100010")}


def test_record_message_names_the_head_totals_and_every_lost_function():
    gained = {"82100020": (4, "F82100020"), "82100030": (1200, "G")}
    message = bytematch.record_message("90e8d709920a", 17864, gained, {})
    assert message.splitlines()[0] == "Record byte-match at x360 90e8d7099: 17,864 exact (+2, none lost)"
    assert "Gained 2 functions (1,204 B); no exact function lost." in message
    lost = {"82100010": (16, "F82100010")}
    message = bytematch.record_message("90e8d709920a", 17000, gained, lost)
    assert message.splitlines()[0].endswith("17,000 exact (+2, -1)")
    assert "lost 1 (16 B) to a measuring change:" in message
    assert "- 82100010 16 B F82100010" in message


def test_write_atomic_retries_a_rename_another_process_holds(tmp_path, monkeypatch):
    # On Windows a reader holding the target open makes the rename fail (WinError 5) for a moment.
    real, calls = ledger.os.replace, []

    def flaky(src, dst):
        calls.append(dst)
        if len(calls) == 1:
            raise PermissionError(13, "Access is denied")
        return real(src, dst)

    monkeypatch.setattr(ledger.os, "replace", flaky)
    monkeypatch.setattr(ledger.time, "sleep", lambda seconds: None)
    target = tmp_path / "index.json"
    ledger.write_atomic(target, "{}")
    assert target.read_text(encoding="utf-8") == "{}" and len(calls) == 2


def test_rejects_other_machines():
    data = bytearray(make_object([("F", [BLR], [])]))
    data[0:2] = struct.pack("<H", 0x8664)
    try:
        coff.ObjectFile(bytes(data))
    except coff.CoffError:
        return
    raise AssertionError("an x64 object was accepted")


def test_exact_when_only_the_relocated_field_differs():
    caller, callee = 0x82100000, 0x82200000
    art = FakeArtist([(caller, "Caller", [0x7C0802A6, bl_to(caller + 4, callee), BLR]),
                      (callee, "Leaf", [0x38600001, BLR])])
    obj = coff.ObjectFile(make_object([("Caller", [0x7C0802A6, BL, BLR], [(4, "Leaf", coff.REL_REL24)])]))
    fn = obj.functions()[0]
    result = compare(fn, obj, art, caller, 12)
    assert result.status == "exact" and result.score == 100.0
    assert result.calls_checked == 1 and not result.calls_wrong


def test_wrong_callee_is_not_exact():
    caller, callee = 0x82100000, 0x82200000
    art = FakeArtist([(caller, "Caller", [0x7C0802A6, bl_to(caller + 4, callee), BLR]),
                      (callee, "Other", [0x38600001, BLR])])
    obj = coff.ObjectFile(make_object([("Caller", [0x7C0802A6, BL, BLR], [(4, "Leaf", coff.REL_REL24)])]))
    result = compare(obj.functions()[0], obj, art, caller, 12)
    assert result.status == "nonmatching"
    assert result.calls_wrong == [{"at": 4, "ours": "Leaf", "artist": "Other"}]


def test_call_to_a_weak_external_is_checked_against_its_default_symbol():
    # The XDK defines a class's vector deleting destructor (??_E) as a weak external whose default
    # is its scalar deleting destructor (??_G), and a secondary vtable's adjustor thunk branches to
    # the weak name: the linker binds that branch to the ??_G body, so the call is checked as ??_G.
    thunk, body = 0x82100000, 0x82200000
    art = FakeArtist([(thunk, "Thunk", [0x3863FFFC, 0x48000000 | ((body - thunk - 4) & 0x03FFFFFC)]),
                      (body, "ScalarDD", [0x38600001, BLR])])
    obj = coff.ObjectFile(make_object([("Thunk", [0x3863FFFC, 0x48000000], [(4, "VectorDD", coff.REL_REL24)]),
                                       ("ScalarDD", [0x38600001, BLR], [])],
                                      weak={"VectorDD": "ScalarDD"}))
    fn = next(f for f in obj.functions() if f.symbol == "Thunk")
    assert [f.symbol for f in obj.functions()] == ["Thunk", "ScalarDD"]
    result = compare(fn, obj, art, thunk, 8)
    assert result.status == "exact" and result.calls_checked == 1 and not result.calls_wrong
    # The bound body carries both names: ARTIST may label it by the weak name (an SDK thunk whose
    # target the name pack calls the vector deleting destructor) and the call still checks.
    art = FakeArtist([(thunk, "Thunk", [0x3863FFFC, 0x48000000 | ((body - thunk - 4) & 0x03FFFFFC)]),
                      (body, "VectorDD", [0x38600001, BLR])])
    result = compare(fn, obj, art, thunk, 8)
    assert result.status == "exact" and result.calls_checked == 1 and not result.calls_wrong
    # Any other name at the target is still a wrong callee.
    art = FakeArtist([(thunk, "Thunk", [0x3863FFFC, 0x48000000 | ((body - thunk - 4) & 0x03FFFFFC)]),
                      (body, "OtherDD", [0x38600001, BLR])])
    result = compare(fn, obj, art, thunk, 8)
    assert result.status == "nonmatching" and result.calls_wrong == [{"at": 4, "ours": "ScalarDD", "artist": "OtherDD"}]


def test_adjustor_thunk_export_pairs_under_its_method_name():
    # IDA names some adjustor thunks `Method`adjustor{N}' ' (a trailing space); the XDK's name-only
    # demangling of our thunk symbol (??_EX@@W3AAPAXI@Z, ?Free@X@@W3AAXPAX@Z) has no suffix, so the
    # thunk is indexed and its callers checked under the method's own name as well.
    thunk, body, caller = 0x82100000, 0x82100008, 0x82200000
    art = FakeArtist([(thunk, "X::Free`adjustor{4}' ", [0x3863FFFC, 0x48000004]),
                      (body, "X::Free", [0x38600001, BLR]),
                      (caller, "Caller", [0x7C0802A6, bl_to(caller + 4, thunk), BLR])])
    assert sorted(art.by_name["X::Free"]) == [thunk, body]
    assert art.matches_name(thunk, "X::Free")
    obj = coff.ObjectFile(make_object([("Caller", [0x7C0802A6, BL, BLR], [(4, "X::Free", coff.REL_REL24)])]))
    result = compare(obj.functions()[0], obj, art, caller, 12)
    assert result.status == "exact" and result.calls_checked == 1


def test_native_alias_requires_opt_in_and_the_exported_name_and_address(tmp_path):
    pack_path = tmp_path / "artist.json.gz"
    aliases_path = tmp_path / "source_aliases.json"
    pack = {
        "0x82200000": {"name": "Example::GetRes", "n": 1},
        "0x82200004": {"name": "Example::GetRes", "n": 1},
        "0x82200008": {"name": "Example::Release", "n": 1},
        "0x8220000C": {"name": "Other::GetRes", "n": 1},
        "0x82200010": {"name": "__restgprlr", "n": 1},
        "0x82200014": {"name": "__restgprlr", "n": 1},
    }
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": pack}).encode("utf-8")))
    aliases_path.write_text(json.dumps({"functions": {
        "Example::GetRes": {"x360_address": "0x82200000", "symbol": "Example::GetResource", "byte_match": True},
        "Example::GetSomething": {"x360_address": "0x82200008", "symbol": "Example::GetOther", "byte_match": True},
        "Other::GetRes": {"x360_address": "0x8220000C", "symbol": "Other::GetResource"},
    }, "xdk_functions": {
        "__restgprlr": {"x360_address": "0x82200010", "symbol": "__restgprlr_14", "byte_match": True},
    }}), encoding="utf-8")

    art = Artist(pack=load_pack(pack_path, aliases_path=aliases_path))

    assert art.name_at(0x82200000) == "Example::GetResource"
    assert art.by_name["Example::GetResource"] == [0x82200000]
    assert art.name_at(0x82200004) == "Example::GetRes"
    assert art.name_at(0x82200008) == "Example::Release"
    assert art.name_at(0x8220000C) == "Other::GetRes"
    assert art.name_at(0x82200010) == "__restgprlr_14"
    assert art.name_at(0x82200014) == "__restgprlr"


def test_name_evidence_alias_renames_a_truncated_export_without_a_byte_proof(tmp_path):
    pack_path = tmp_path / "artist.json.gz"
    aliases_path = tmp_path / "source_aliases.json"
    pack = {
        "0x82200000": {"name": "Pool<Vector4,8>::AllocateObj", "n": 1},
        "0x82200004": {"name": "Pool<Vector4,8>::Releas", "n": 1},
        "0x82200008": {"name": "__savegprlr", "n": 1},
    }
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": pack}).encode("utf-8")))
    aliases_path.write_text(json.dumps({"functions": {
        "Pool<Vector4,8>::AllocateObj": {"x360_address": "0x82200000", "symbol": "Pool<Vector4,8>::AllocateObject",
                                         "byte_match": False, "name_evidence": True},
        "Pool<Vector4,8>::Releas": {"x360_address": "0x82200004", "symbol": "Pool<Vector4,8>::Release"},
    }, "xdk_functions": {
        "__savegprlr": {"x360_address": "0x82200008", "symbol": "__savegprlr_14", "name_evidence": True},
    }}), encoding="utf-8")

    art = Artist(pack=load_pack(pack_path, aliases_path=aliases_path))

    assert art.name_at(0x82200000) == "Pool<Vector4,8>::AllocateObject"
    assert art.name_at(0x82200004) == "Pool<Vector4,8>::Releas"
    assert art.name_at(0x82200008) == "__savegprlr"


def test_unnamed_callee_is_unverified_not_wrong():
    caller, callee = 0x82100000, 0x82200000
    art = FakeArtist([(caller, "Caller", [0x7C0802A6, bl_to(caller + 4, callee), BLR]),
                      (callee, "sub_82200000", [0x38600001, BLR])])
    obj = coff.ObjectFile(make_object([("Caller", [0x7C0802A6, BL, BLR], [(4, "Leaf", coff.REL_REL24)])]))
    result = compare(obj.functions()[0], obj, art, caller, 12)
    assert result.status == "exact" and result.calls_unverified == 1


def test_named_xdk_alias_requires_archive_proof_at_its_exported_address(monkeypatch, tmp_path):
    address, unrelated = 0x821F1000, 0x821F1020
    image = FakeArtist([(address, "Truncated", [0x38600001, BLR]), (unrelated, "Other", [BLR])])
    pack_path = tmp_path / "artist.json.gz"
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": image.pack}).encode("utf-8")))
    aliases_path = tmp_path / "source_aliases.json"
    provider = {"lib": "sdk.lib", "member": "full.obj", "archive_symbol": "Full"}
    aliases_path.write_text(json.dumps({"xdk_functions": {
        "Truncated": {"x360_address": f"0x{address:08X}", "symbol": "Full", "byte_match": True,
                      "sdk_provider": provider},
        "WrongExport": {"x360_address": f"0x{unrelated:08X}", "symbol": "Unrelated", "byte_match": True,
                        "sdk_provider": provider},
    }}), encoding="utf-8")

    art = Artist(pack=load_pack(pack_path, aliases_path=aliases_path), read=image.read)
    art._extents = {}
    assert art.name_at(unrelated) == "Other"
    assert art.sdk_leaves == {address: provider}
    obj = coff.ObjectFile(make_object([("Full", [0x38600001, BLR], [])]))
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [("sdk.lib", "full.obj", obj, obj.functions()[0], False)])
    assert sdk.verify_leaf_providers(art, tmp_path)[address]["symbol"] == "Full"

    image.memory[address] = struct.pack(">I", 0x38600002)
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)


def test_folded_callee_identity_matches_only_its_attested_address(tmp_path):
    caller, other_caller = 0x82100000, 0x82100010
    folded, unrelated = 0x82200000, 0x82200010
    image = FakeArtist([(caller, "Caller", [bl_to(caller, folded), BLR]),
                        (other_caller, "OtherCaller", [bl_to(other_caller, unrelated), BLR]),
                        (folded, "Canonical", [BLR]), (unrelated, "Canonical", [BLR])])
    pack_path = tmp_path / "artist.json.gz"
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": image.pack}).encode("utf-8")))
    aliases_path = tmp_path / "source_aliases.json"
    aliases_path.write_text(json.dumps({"folded_functions": {
        "0x82200000": {"exported_name": "Canonical", "aliases": {"Alternate": "sdk.lib:leaf.obj"}},
        "0x82200010": {"exported_name": "Different", "aliases": {"Alternate": "sdk.lib:leaf.obj"}},
    }}), encoding="utf-8")
    art = Artist(pack=load_pack(pack_path, aliases_path=aliases_path), read=image.read)
    art._extents = {}
    obj = coff.ObjectFile(make_object([("Caller", [BL, BLR], [(0, "Alternate", coff.REL_REL24)])]))
    fn = obj.functions()[0]

    assert compare(fn, obj, art, caller, 8).status == "exact"
    assert compare(fn, obj, art, other_caller, 8).status == "nonmatching"
    assert art.name_at(folded) == "Canonical"


def test_folded_alias_applies_to_a_native_leaf_in_an_export_hole(tmp_path):
    # The fold's address has no export row: a native_leaf proof names it. Its aliases must still
    # verify a caller that calls the shared body under another name (0x82836DC8, 2026-12-03).
    caller, leaf = 0x821F1000, 0x821F1020
    image = FakeArtist([(caller, "Caller", [bl_to(caller, leaf), BLR]), (leaf, "Leaf", [0x38600007, BLR])])
    pack_path = tmp_path / "artist.json.gz"
    pack = {key: row for key, row in image.pack.items() if int(key, 16) != leaf}
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": pack}).encode()))
    aliases = tmp_path / "source_aliases.json"
    aliases.write_text(json.dumps({
        "native_leaf_functions": {
            f"0x{leaf:08X}": {"symbol": "Leaf", "size": 8, "caller": f"{caller:X}", "call_site": f"{caller:X}"}},
        "folded_functions": {f"0x{leaf:08X}": {"exported_name": "Leaf", "aliases": {"Alternate": "a.cpp"}}},
    }), encoding="utf-8")
    art = Artist(pack=load_pack(pack_path, aliases_path=aliases),
                 read=lambda address, size: b"" if address == PDATA_START else image.bytes(address, size))
    art._extents = {}
    assert art.matches_name(leaf, "Leaf") and art.matches_name(leaf, "Alternate")
    assert not art.matches_name(leaf, "Unrelated")
    obj = coff.ObjectFile(make_object([("Caller", [BL, BLR], [(0, "Alternate", coff.REL_REL24)])]))
    assert compare(obj.functions()[0], obj, art, caller, 8).status == "exact"


def test_decorated_export_name_pairs_under_its_demangled_name(monkeypatch):
    # IDA keeps some template instances under their MSVC decorated name (327 game functions,
    # 2026-12-03). Our symbols pair by demangled name, so a decorated export must be indexed
    # and matched under its demangled form too, while its raw name stays the registry key.
    decorated = "??$_Push_heap@PAHHH@std@@YAXPAHHHH@Z"
    plain = "std::_Push_heap<int *,int,int>"
    real = artist.demangle
    monkeypatch.setattr(artist, "demangle", lambda symbol: plain if symbol == decorated else real(symbol))
    caller, callee = 0x821F1000, 0x821F1020
    art = FakeArtist([(caller, "Caller", [bl_to(caller, callee), BLR]), (callee, decorated, [0x38600007, BLR])])
    assert art.names[callee] == decorated
    assert art.by_name[artist.normal_name(plain)] == [callee]
    assert art.matches_name(callee, plain) and art.matches_name(callee, decorated)
    obj = coff.ObjectFile(make_object([("Caller", [BL, BLR], [(0, plain, coff.REL_REL24)])]))
    assert compare(obj.functions()[0], obj, art, caller, 8).status == "exact"
    # A decorated string the demangler cannot decode (a truncated IDA name) is left alone.
    broken = "??$_Sort@PAUContactT"
    art = FakeArtist([(callee, broken, [0x38600007, BLR])])
    assert art.by_name == {artist.normal_name(broken): [callee]}


def test_register_difference_scores_below_100():
    address = 0x82100000
    art = FakeArtist([(address, "F", [0x7C691B78, 0x38600000, 0x38800000, BLR])])
    obj = coff.ObjectFile(make_object([("F", [0x7C8B2378, 0x38600000, 0x38800000, BLR], [])]))
    result = compare(obj.functions()[0], obj, art, address, 16)
    assert result.status == "nonmatching" and result.first_diff == 0
    assert 0 < result.score < 100


def test_literal_pool_constant_is_checked_by_value():
    address, pool = 0x82100000, 0x82001230
    hi, lo = (pool + 0x8000) >> 16, pool & 0xFFFF
    words = [0x3D600000 | hi, 0xC02B0000 | lo, BLR]              # lis r11,@ha ; lfs f1,@l(r11)
    ours = [0x3D600000, 0xC02B0000, BLR]
    relocs = [(0, "__real@3f800000", coff.REL_REFHI), (0, "__real@3f800000", coff.REL_PAIR),
              (4, "__real@3f800000", coff.REL_REFLO)]
    good = FakeArtist([(address, "F", words)], {pool: struct.pack(">f", 1.0)})
    obj = coff.ObjectFile(make_object([("F", ours, relocs)]))
    assert compare(obj.functions()[0], obj, good, address, 12).status == "exact"
    bad = FakeArtist([(address, "F", words)], {pool: struct.pack(">f", 2.0)})
    result = compare(obj.functions()[0], obj, bad, address, 12)
    assert result.status == "nonmatching" and result.data_wrong


def _image_string(at, text):
    padded = text + b"\0" * (-len(text) % 4)
    return {at + k: padded[k:k + 4] for k in range(0, len(padded), 4)}


def _string_load(text_at, name):
    hi, lo = (text_at + 0x8000) >> 16, text_at & 0xFFFF
    artist_words = [0x3D600000 | hi, 0x386B0000 | lo, BLR]   # lis r11,@ha ; addi r3,r11,@l ; blr
    ours = [0x3D600000, 0x386B0000, BLR]
    relocs = [(0, name, coff.REL_REFHI), (0, name, coff.REL_PAIR), (4, name, coff.REL_REFLO)]
    return artist_words, ours, relocs


def test_string_literal_is_checked_by_content():
    # An assert that passes our __FILE__ where ARTIST loads its own path compiles to the same
    # words: only the string the relocation names tells them apart.
    address, text_at = 0x82100000, 0x82004560
    name = "??_C@_0M@ABCDEFGH@d?3?2Foo?4cpp?$AA@"
    words, ours, relocs = _string_load(text_at, name)
    obj = coff.ObjectFile(make_object([("F", ours, relocs)], data={name: b"d:\\Foo.cpp\0"}))
    good = FakeArtist([(address, "F", words)], _image_string(text_at, b"d:\\Foo.cpp\0"))
    result = compare(obj.functions()[0], obj, good, address, 12)
    assert result.status == "exact" and result.data_checked == 1 and not result.data_unchecked
    bad = FakeArtist([(address, "F", words)], _image_string(text_at, b"D:\\Bar.cpp is longer\n\0"))
    result = compare(obj.functions()[0], obj, bad, address, 12)
    assert result.status == "nonmatching" and result.data_wrong[0]["symbol"] == name
    # The report shows both texts whole, ARTIST's read to its own terminator, control characters
    # escaped (a record row holds no newline: remote.check_record refuses one).
    assert result.data_wrong[0]["ours"] == "d:\\Foo.cpp"
    assert result.data_wrong[0]["artist"] == "D:\\Bar.cpp is longer\\x0a"


def test_string_literal_prefix_of_a_longer_artist_string_is_wrong():
    # The terminator is part of the comparison: "Foo" is not "Foo.cpp".
    address, text_at = 0x82100000, 0x82004560
    name = "??_C@_03ABCDEFGH@Foo?$AA@"
    words, ours, relocs = _string_load(text_at, name)
    obj = coff.ObjectFile(make_object([("F", ours, relocs)], data={name: b"Foo\0"}))
    art = FakeArtist([(address, "F", words)], _image_string(text_at, b"Foo.cpp\0"))
    assert compare(obj.functions()[0], obj, art, address, 12).status == "nonmatching"


def test_wide_string_literal_is_checked_up_to_its_wide_terminator():
    address, text_at = 0x82100000, 0x82004560
    name = "??_C@_1M@ABCDEFGH@?$AAa?$AAb?$AA?$AA@"
    text = "ab".encode("utf-16-be") + b"\0\0"
    words, ours, relocs = _string_load(text_at, name)
    obj = coff.ObjectFile(make_object([("F", ours, relocs)], data={name: text}))
    good = FakeArtist([(address, "F", words)], _image_string(text_at, text))
    assert compare(obj.functions()[0], obj, good, address, 12).status == "exact"
    bad = FakeArtist([(address, "F", words)], _image_string(text_at, "ac".encode("utf-16-be") + b"\0\0"))
    assert compare(obj.functions()[0], obj, bad, address, 12).status == "nonmatching"


def test_reference_into_a_string_literal_is_left_unchecked():
    # `addi r3,r11,sym+4@l`: the field carries an addend; the check reads strings from their start only.
    address, text_at = 0x82100000, 0x82004560
    name = "??_C@_07ABCDEFGH@Foo?4cpp?$AA@"
    words, ours, relocs = _string_load(text_at + 4, name)
    ours[1] |= 4
    obj = coff.ObjectFile(make_object([("F", ours, relocs)], data={name: b"Foo.cpp\0"}))
    art = FakeArtist([(address, "F", words)], _image_string(text_at, b"Foo.cpp\0"))
    result = compare(obj.functions()[0], obj, art, address, 12)
    assert result.status == "exact" and result.data_unchecked == 1


def test_unpooled_sg_string_literal_is_checked_by_content():
    # DirtySDK / VP6 compile with /GF-, emitting unpooled `$SG<N>` string symbols in .rdata.
    address, text_at = 0x82100000, 0x82004560
    name = "$SG12345"
    words, ours, relocs = _string_load(text_at, name)
    obj = coff.ObjectFile(make_object([("F", ours, relocs)], data={name: b"LobbyRankData: %d\0"}))
    good = FakeArtist([(address, "F", words)], _image_string(text_at, b"LobbyRankData: %d\0"))
    result = compare(obj.functions()[0], obj, good, address, 12)
    assert result.status == "exact" and result.data_checked == 1 and result.strings_checked == 1 and not result.data_unchecked
    bad = FakeArtist([(address, "F", words)], _image_string(text_at, b"LobbyRankData: %s\0"))
    result = compare(obj.functions()[0], obj, bad, address, 12)
    assert result.status == "nonmatching" and result.data_wrong[0]["symbol"] == name
    assert result.data_wrong[0]["ours"] == "LobbyRankData: %d"
    assert result.data_wrong[0]["artist"] == "LobbyRankData: %s"


def test_unpooled_sg_string_with_addend_offset_is_checked():
    # Under /GF-, the XDK addresses sibling strings from one $SG anchor using a signed addend.
    address, text_at = 0x82100000, 0x82004568
    name = "$SG67890"
    blob = b"first\0\0\0second\0\0"
    words, ours, relocs = _string_load(text_at, name)
    ours[1] |= 8   # points to "second\0" at offset +8 inside the section
    obj = coff.ObjectFile(make_object([("F", ours, relocs)], data={name: blob}))
    good = FakeArtist([(address, "F", words)], _image_string(text_at, b"second\0"))
    result = compare(obj.functions()[0], obj, good, address, 12)
    assert result.status == "exact" and result.strings_checked == 1 and not result.data_unchecked
    bad = FakeArtist([(address, "F", words)], _image_string(text_at, b"wrong!\0"))
    result = compare(obj.functions()[0], obj, bad, address, 12)
    assert result.status == "nonmatching" and result.data_wrong[0]["ours"] == "second"
    assert result.data_wrong[0]["artist"] == "wrong!"


def test_size_difference_is_not_exact():
    address = 0x82100000
    art = FakeArtist([(address, "F", [0x38600000, BLR, 0x60000000])])
    obj = coff.ObjectFile(make_object([("F", [0x38600000, BLR], [])]))
    result = compare(obj.functions()[0], obj, art, address, 12)
    assert result.status == "nonmatching" and result.first_diff == 8


def test_packed_extents_reads_pdata_lengths():
    entries = [(0x821F0000, (1 << 30) | (5 << 8)), (0x821F0014, (1 << 30) | (2 << 8)), (0x821F0100, 0)]
    pdata = b"".join(struct.pack(">II", a, f) for a, f in entries)
    assert packed_extents(pdata) == {0x821F0000: 20, 0x821F0014: 8}


def test_unwind_extents_cover_video_code_past_primary_text():
    entries = [(0x82C77600, 5), (0x82CCFE70, 3), (0x82CCFE7C, 1)]
    pdata = b"".join(struct.pack(">II", a, 0x40000000 | n << 8) for a, n in entries)
    assert packed_extents(pdata) == {0x82C77600: 20, 0x82CCFE70: 12}


def test_catalogue_adds_only_disjoint_unlisted_unwind_functions():
    base = 0x821F0000
    art = FakeArtist([(base, "Named", [BLR] * 5), (base + 0x24, "Next", [BLR])])
    art._extents = {base + 0x08: 4, base + 0x14: 4, base + 0x20: 8, base + 0x28: 4}

    art.include_unlisted_unwind_functions()
    art.include_unlisted_unwind_functions()

    assert art.names == {base: "Named", base + 0x24: "Next",
                         base + 0x14: "sub_821F0014", base + 0x28: "sub_821F0028"}
    assert art.unnamed == {base + 0x14, base + 0x28}
    assert art.name_at(base + 0x14) is None
    assert art.size(base + 0x28) == (4, "pdata")


def test_exception_unwind_adds_only_disjoint_primary_bodies(monkeypatch):
    base = artist.TEXT_START
    pdata = struct.pack(">6I", base, 0xC0000200, base + 0x10, 0xC0000300, base + 0x20, 0xC0000400)
    data = {PDATA_START + offset: pdata[offset:offset + 4] for offset in range(0, len(pdata), 4)}
    monkeypatch.setattr(artist, "PDATA_END", PDATA_START + len(pdata))
    art = FakeArtist([(base, "WholeArchiveBody", [BLR] * 4), (base + 0x28, "ExistingFragment", [BLR])], data)

    art.include_unlisted_exception_functions()

    assert art.size(base) == (16, "ida")
    assert art.size(base + 0x10) == (12, "exception_pdata")
    assert art.size(base + 0x20) == (0, "none")
    assert art.unnamed == {base + 0x10}
    assert not art.sdk_leaves


def test_catalogue_counts_only_disjoint_straight_line_crt_leaves(monkeypatch):
    base = artist.TEXT_START
    table = artist.CRT_INITIALIZERS_START
    entries = [base, base, 0, base + 0x14, base + 0x20, base + 0x30, base + 0x40, 0xFFFFFFFF]
    monkeypatch.setattr(artist, "CRT_INITIALIZERS_END", table + 4 * len(entries))
    monkeypatch.setattr(artist, "PRIMARY_TEXT_END", base + 0x48)
    art = FakeArtist([(base + 0x10, "Existing", [BLR] * 4)])
    art._extents = {base + 0x10: 16}
    art.memory.update({table + i * 4: struct.pack(">I", entry) for i, entry in enumerate(entries)})
    for offset, words in [
        (0, [0x3D600001, 0xC00B0000, BLR, 0]),
        (0x20, [0x3D600001, BL, BLR, 0]),
        (0x30, [0x3D600001, BLR, 0x38600001, 0]),
        (0x40, [BLR, 0]),
    ]:
        art.memory.update({base + offset + i * 4: struct.pack(">I", word) for i, word in enumerate(words)})

    art.include_unlisted_crt_leaves()

    assert art.unnamed == {base, base + 0x40}
    assert art.leaf_extents == {base: (12, "crt_leaf"), base + 0x40: (4, "crt_leaf")}
    assert art.names[base + 0x10] == "Existing"
    assert not art.sdk_leaves


def test_crt_catalogue_recovers_local_retry_and_known_tail_branches(monkeypatch):
    base = artist.TEXT_START
    table = artist.CRT_INITIALIZERS_START
    monkeypatch.setattr(artist, "CRT_INITIALIZERS_END", table + 16)
    monkeypatch.setattr(artist, "PRIMARY_TEXT_END", base + 0x34)
    art = FakeArtist([(base + 0x30, "KnownTarget", [BLR])])
    for index, offset in enumerate((0, 8, 0x18, 0x20)):
        art.memory[table + index * 4] = struct.pack(">I", base + offset)
    for offset, words in [
        (0, [0x38600000, bl_to(base + 4, base + 0x30) & ~1]),
        (8, [0x7D205828, 0x7D40592D, 0x4082FFF8, BLR]),
        (0x18, [0x38600000, bl_to(base + 0x1C, base + 0x48) & ~1]),
        (0x20, [0x7D205828, 0x4082000C, BLR, 0]),
    ]:
        for index, word in enumerate(words):
            art.memory[base + offset + index * 4] = struct.pack(">I", word)

    art.include_unlisted_crt_leaves()

    assert art.leaf_extents == {base: (8, "crt_leaf"), base + 8: (16, "crt_leaf")}


def test_local_crt_initializer_does_not_pair_in_another_object(monkeypatch, tmp_path):
    # Header statics have identical decorated initializer names across TUs. Even
    # the complete instruction sequence can be identical outside relocations.
    import hashlib
    leaf, slot = artist.TEXT_START, artist.CRT_INITIALIZERS_START
    monkeypatch.setattr(artist, "CRT_INITIALIZERS_END", slot + 8)
    monkeypatch.setattr(artist, "PRIMARY_TEXT_END", leaf + 16)
    pointers = struct.pack(">II", leaf, leaf + 8)
    code = struct.pack(">4I", 0x38600000, BLR, 0x38600000, BLR)

    def read(address, size):
        if address == PDATA_START:
            return b""
        base, data = (slot, pointers) if address >= slot else (leaf, code)
        return data[address-base:address-base+size]

    pack = {}
    paths = []
    for i, source in enumerate(("src/a/Unity.cpp", "src/b/Unity.cpp", "src/c/Unity.cpp")):
        suffix = hashlib.sha256(source.lower().encode()).hexdigest()[:8]
        path = tmp_path / f"Unity-{suffix}.obj"
        path.write_bytes(make_object([("InitializeValue", [0x38600000, BLR], [])]))
        paths.append(path)
        if i < 2:
            proof = dict(symbol="InitializeValue", size=8, crt_slot=hex(slot + 4*i),
                         tu=source, object_local=True)
            pack[f"0x{leaf + 8*i:08X}"] = {"unlisted": True, "native_leaf": proof}
    art = Artist(pack=pack, read=read)
    candidates = art.by_name["InitializeValue"]
    assert art.for_source(candidates, "src/b/Unity.cpp") == [leaf + 8]
    assert art.for_source(candidates, "src/c/Unity.cpp") == []
    for i in range(2):
        row, = bytematch.measure_object(paths[i], art)
        assert row["status"] == "exact" and row["artist"] == f"{leaf + 8*i:08X}"
    row, = bytematch.measure_object(paths[2], art)
    assert row["status"] == "unpaired"
    paths[1].write_bytes(make_object([("InitializeValue", [0x38600001, BLR], [])]))
    row, = bytematch.measure_object(paths[1], art)
    assert row["status"] == "nonmatching" and row["artist"] == f"{leaf + 8:08X}"
    del proof["tu"]
    with pytest.raises(ValueError, match="object_local"):
        Artist(pack=pack, read=read)


def test_identified_crt_copy_is_bound_to_registration_and_source(tmp_path):
    import hashlib

    start, slot = artist.TEXT_START, artist.CRT_INITIALIZERS_START
    address = f"0x{start:08X}"
    source = "src/a/Unity.cpp"
    export = f"sub_{start:08X}"
    pack_path = tmp_path / "artist.json.gz"
    pack = {address: {"name": export, "n": 2}}
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": pack}).encode()))
    aliases = tmp_path / "aliases.json"
    proof = dict(symbol="InitializeValue", size=8, exported_name=export,
                 tu=source, crt_slot=hex(slot), object_local=True)

    def read(addr, size):
        if addr == PDATA_START:
            return b""
        if addr == slot:
            return struct.pack(">I", start)
        return struct.pack(">II", 0x38600000, BLR)[:size]

    def load(**changes):
        aliases.write_text(json.dumps({"identified_functions": {address: proof | changes}}))
        return Artist(pack=load_pack(pack_path, aliases_path=aliases), read=read)

    art = load()
    assert art.name_at(start) == "InitializeValue"
    assert art.size(start)[0] == 8
    assert art.identified_tus[start] == source
    for path, status in [(source, "exact"), ("src/b/Unity.cpp", "unpaired")]:
        suffix = hashlib.sha256(path.lower().encode()).hexdigest()[:8]
        obj = tmp_path / f"Unity-{suffix}.obj"
        obj.write_bytes(make_object([("InitializeValue", [0x38600000, BLR], [])]))
        row, = bytematch.measure_object(obj, art)
        assert row["status"] == status
    assert not load(size=4).local_objects
    assert not load(exported_name="Other").local_objects
    for invalid in (dict(crt_slot=hex(slot + 4)), dict(tu="src/../Unity.cpp"),
                    dict(tu=None), dict(sdk_provider={"lib": "example.lib"})):
        with pytest.raises(ValueError, match="object_local"):
            load(**invalid)


@pytest.mark.parametrize("exported", [True, False])
def test_local_crt_callback_requires_r3_and_atexit_in_same_owner(tmp_path, exported):
    init = artist.TEXT_START
    callback, atexit = init + 0x20, init + 0x40
    slot = artist.CRT_INITIALIZERS_START
    source = "src/a/Unity.cpp"
    pack = {hex(init): {"name": "sub_init", "n": 4}, hex(atexit): {"name": "atexit", "n": 1}}
    if exported:
        pack[hex(callback)] = {"name": "sub_callback", "n": 1}
    path = tmp_path / "artist.json.gz"
    path.write_bytes(gzip.compress(json.dumps({"functions": pack}).encode()))
    init_proof = dict(exported_name="sub_init", symbol="Init", size=16, tu=source,
                      object_local=True, crt_slot=hex(slot))
    proof = dict(symbol="Destroy", size=4, tu=source, object_local=True, caller=hex(init),
                 refhi_site=hex(init), reflo_site=hex(init + 4), atexit_site=hex(init + 12))
    if exported:
        proof["exported_name"] = "sub_callback"
    aliases = tmp_path / "aliases.json"
    words = [0x3D200000 | ((callback + 0x8000) >> 16), 0x38690000 | (callback & 0xFFFF),
             0x914B0000, 0x48000000 | (atexit - init - 12)]

    def read(addr, size):
        if addr == PDATA_START:
            return b""
        if addr == slot:
            return struct.pack(">I", init)
        if init <= addr < init + 16:
            return struct.pack(">4I", *words)[addr-init:addr-init+size]
        return struct.pack(">I", BLR) * (size // 4)

    def load(**changes):
        claims = {"identified_functions": {hex(init): init_proof}, "native_leaf_functions": {}}
        claims["identified_functions" if exported else "native_leaf_functions"][hex(callback)] = proof | changes
        aliases.write_text(json.dumps(claims))
        return Artist(pack=load_pack(path, aliases_path=aliases), read=read)

    art = load()
    assert art.name_at(callback) == "Destroy"
    assert art.local_objects[callback] == art.local_objects[init]
    assert not art.accepts_object(callback, "other.obj")
    for bad in (dict(tu="src/b/Unity.cpp"), dict(atexit_site=hex(init + 8)),
                dict(atexit_site=hex(init + 16)), dict(reflo_site=hex(init + 8))):
        with pytest.raises(ValueError):
            load(**bad)
    for index, replacement in [(1, words[1] ^ 0x00200000), (2, 0x38600000), (3, 0x48000000)]:
        old, words[index] = words[index], replacement
        with pytest.raises(ValueError):
            load()
        words[index] = old


def test_native_crt_identity_requires_its_registration_and_complete_body(monkeypatch):
    leaf, slot = artist.TEXT_START, artist.CRT_INITIALIZERS_START
    monkeypatch.setattr(artist, "CRT_INITIALIZERS_END", slot + 8)
    monkeypatch.setattr(artist, "PRIMARY_TEXT_END", leaf + 16)
    pointers = struct.pack(">II", leaf + 8, leaf)
    code = struct.pack(">4I", 0x38600000, BLR, BLR, 0)

    def read(address, size):
        if address == PDATA_START:
            return b""
        base, data = (slot, pointers) if address >= slot else (leaf, code)
        offset = address - base
        return data[offset:offset + size]

    proof = {"symbol": "InitializeValue", "size": 8, "crt_slot": f"0x{slot + 4:08X}"}
    pack = {f"0x{leaf:08X}": {"unlisted": True, "native_leaf": proof}}
    art = Artist(pack=pack, read=read)

    assert art.by_name["InitializeValue"] == [leaf]
    assert art.size(leaf) == (8, "crt_leaf")
    obj = coff.ObjectFile(make_object([("InitializeValue", [0x38600000, BLR], [])]))
    monkeypatch.setattr(sdk, "library_functions",
                        lambda _: iter([("sdk.lib", "initializer.obj", obj, obj.functions()[0], False)]))
    assert sdk.identify(art, None, log=lambda _: None) == {}
    proof["size"] = 12
    with pytest.raises(ValueError, match="no matching registration and extent"):
        Artist(pack=pack, read=read)
    proof["size"] = 8
    proof["crt_slot"] = f"0x{slot:08X}"
    with pytest.raises(ValueError, match="no matching registration and extent"):
        Artist(pack=pack, read=read)


def test_attested_identities_need_the_original_export_or_disjoint_unwind_entry(tmp_path):
    base = 0x821F1000
    exported, unlisted = base, base + 0x20
    named, overlap = base + 0x40, base + 0x44
    wrong_size, wrong_export = base + 0x60, base + 0x80
    pack = {
        f"0x{exported:08X}": {"name": f"sub_{exported:08X}", "n": 3},
        f"0x{named:08X}": {"name": "Named", "n": 3},
        f"0x{wrong_export:08X}": {"name": f"sub_{wrong_export:08X}", "n": 3},
    }
    pack_path = tmp_path / "artist.json.gz"
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": pack}).encode("utf-8")))
    aliases_path = tmp_path / "source_aliases.json"
    claims = [
        (exported, f"sub_{exported:08X}", "Exported", 12),
        (unlisted, None, "Recovered", 8),
        (named, "Named", "Wrong", 12),
        (overlap, None, "Overlap", 4),
        (wrong_size, None, "WrongSize", 4),
        (wrong_export, "sub_821FFFFF", "WrongExport", 12),
    ]
    identities = {
        f"0x{addr:08X}": {"exported_name": raw, "symbol": name, "size": size, "tu": "vendor:lua"}
        for addr, raw, name, size in claims
    }
    provider = {"lib": "sdk.lib", "member": "entry.obj", "archive_symbol": "Exported"}
    for addr in (exported, wrong_size, wrong_export):
        identities[f"0x{addr:08X}"]["sdk_provider"] = provider
    aliases_path.write_text(json.dumps({"identified_functions": identities}), encoding="utf-8")
    pdata = b"".join(struct.pack(">II", addr, 0x40000000 | size // 4 << 8)
                     for addr, size in ((unlisted, 8), (overlap, 4), (wrong_size, 12)))

    def read(addr, size):
        return pdata if addr == PDATA_START else struct.pack(">I", BLR) * (size // 4)

    art = Artist(pack=load_pack(pack_path, aliases_path=aliases_path), read=read, unidentified={exported, wrong_export})
    assert art.name_at(exported) == "Exported"
    assert art.name_at(unlisted) == "Recovered"
    assert art.by_name["Recovered"] == [unlisted]
    assert art.identified_tus == {exported: "vendor:lua", unlisted: "vendor:lua"}
    assert art.sdk_leaves == {exported: provider}
    assert art.name_at(named) == "Named"
    assert overlap not in art.names
    assert art.name_at(wrong_size) is None
    assert art.name_at(wrong_export) is None


def test_sdk_leaf_requires_a_disjoint_extent_and_archive_match(monkeypatch, tmp_path):
    import sdk

    caller, leaf, unwind = 0x821F1000, 0x821F1010, 0x821F1020
    body = [0x38600007, BLR]
    image = FakeArtist([(caller, "Caller", [bl_to(caller, leaf), BLR]), (leaf, "Leaf", body)])
    pdata = struct.pack(">II", unwind, 0x40000100)

    def read(address, size):
        return pdata if address == PDATA_START else image.bytes(address, size)

    pack_path = tmp_path / "artist.json.gz"
    pack = {key: value for key, value in image.pack.items() if int(key, 16) != leaf}
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": pack}).encode()))
    proof = {"symbol": "Leaf", "size": 8, "caller": f"{caller:X}", "call_site": f"{caller:X}",
             "lib": "sdk.lib", "member": "leaf.obj", "archive_symbol": "Leaf"}
    aliases = tmp_path / "source_aliases.json"
    aliases.write_text(json.dumps({"sdk_leaf_functions": {f"0x{leaf:08X}": proof}}), encoding="utf-8")
    art = Artist(pack=load_pack(pack_path, aliases_path=aliases), read=read)
    assert art.size(leaf) == (8, "sdk_leaf")
    assert art.by_name["Leaf"] == [leaf]

    obj = coff.ObjectFile(make_object([("Leaf", body, [])]))
    monkeypatch.setattr(sdk, "library_functions", lambda _, **opts: [
        ("sdk.lib", "leaf.obj", obj, obj.functions()[0], False),
    ])
    assert sdk.verify_leaf_providers(art, tmp_path)[leaf]["symbol"] == "Leaf"
    monkeypatch.setattr(sdk, "library_functions", lambda _, **opts: [
        ("sdk.lib", "leaf.obj", obj, obj.functions()[0], True),
    ])
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)
    art.sdk_leaves[leaf]["archive_entry"] = True
    assert sdk.verify_leaf_providers(art, tmp_path)[leaf]["symbol"] == "Leaf"
    image.memory[leaf] = struct.pack(">I", 0x38600008)
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)

    for address, claim, error in (
        (unwind, proof, "overlapping SDK leaf"),
        (leaf, {**proof, "call_site": f"{caller + 4:X}"}, "no matching branch"),
    ):
        with pytest.raises(ValueError, match=error):
            Artist(pack={**pack, f"0x{address:08X}": {"unlisted": True, "sdk_leaf": claim}}, read=read)


@pytest.mark.parametrize("low_word", [0x388C0000, 0x808C0000, 0x908C0000], ids=["addi", "lwz", "stw"])
def test_sdk_address_taken_leaf_requires_matching_pointer_and_archive_data(monkeypatch, tmp_path, low_word):
    caller, leaf, constant, mutable = 0x821F1000, 0x821F2000, 0x832BB854, 0x83227400
    payload = struct.pack(">4I", 1, 2, 3, 4)
    data = {constant + offset: payload[offset:offset + 4] for offset in range(0, 16, 4)}
    image = FakeArtist([(caller, "Setup", [0x3D60821F, 0x386B2000, BLR]),
                        (leaf, "VectorLeaf", [0x3D60832C, 0x386BB854, 0x3D808322, low_word | 0x7400, BLR])], data)

    def read(address, size):
        return b"" if address == PDATA_START else image.read(address, size)

    proof = {"symbol": "VectorLeaf", "size": 20, "lib": "sdk.lib", "member": "vector.obj",
             "archive_symbol": "VectorLeaf", "caller": f"0x{caller:08X}",
             "refhi_site": f"0x{caller:08X}", "reflo_site": f"0x{caller + 4:08X}",
             "archive_literals": {"VectorConstant": {"address": f"0x{constant:08X}", "size": 16}},
             "archive_data_targets": {"MutableTable": f"0x{mutable:08X}"}}
    pack = {f"0x{caller:08X}": {"name": "Setup", "n": 3},
            f"0x{leaf:08X}": {"unlisted": True, "sdk_leaf": proof}}
    art = Artist(pack=pack, read=read)
    obj = coff.ObjectFile(make_object([("VectorLeaf", [0x3D600000, 0x386B0000, 0x3D800000, low_word, BLR],
                                       [(0, "VectorConstant", coff.REL_REFHI), (4, "VectorConstant", coff.REL_REFLO),
                                        (8, "MutableTable", coff.REL_REFHI), (12, "MutableTable", coff.REL_REFLO)])]))
    next(sym for sym in obj.symbols.values() if sym.name == "VectorConstant").section = 2
    obj.sections[2] = coff.Section(2, ".rdata", payload, 0)
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [("sdk.lib", "vector.obj", obj, obj.functions()[0], False)])

    assert sdk.verify_leaf_providers(art, tmp_path)[leaf]["symbol"] == "VectorLeaf"
    proof["archive_data_targets"]["MutableTable"] = f"0x{mutable + 4:08X}"
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)
    proof["archive_data_targets"]["MutableTable"] = f"0x{mutable:08X}"
    obj.sections[2].data = bytes(16)
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)
    image.memory[caller + 4] = struct.pack(">I", 0x386B2004)
    with pytest.raises(ValueError, match="no matching address witness"):
        Artist(pack=pack, read=read)


def test_sdk_leaf_archive_string_literal_counts_once_when_the_comparator_checks_it(monkeypatch, tmp_path):
    # The comparator checks a `??_C@` string by content (data_checked, not data_unchecked); the
    # archive proof that also names it must still account for every data reference exactly once.
    caller, leaf, text_at = 0x821F1000, 0x821F2000, 0x832BB854
    name = "??_C@_03ABCDEFGH@abc?$AA@"
    image = FakeArtist([(caller, "Setup", [0x3D60821F, 0x386B2000, BLR]),
                        (leaf, "StringLeaf", [0x3D60832C, 0x386BB854, BLR])], _image_string(text_at, b"abc\0"))

    def read(address, size):
        return b"" if address == PDATA_START else image.read(address, size)

    proof = {"symbol": "StringLeaf", "size": 12, "lib": "sdk.lib", "member": "text.obj",
             "archive_symbol": "StringLeaf", "caller": f"0x{caller:08X}",
             "refhi_site": f"0x{caller:08X}", "reflo_site": f"0x{caller + 4:08X}",
             "archive_literals": {name: {"address": f"0x{text_at:08X}", "size": 4}}}
    pack = {f"0x{caller:08X}": {"name": "Setup", "n": 3},
            f"0x{leaf:08X}": {"unlisted": True, "sdk_leaf": proof}}
    art = Artist(pack=pack, read=read)
    obj = coff.ObjectFile(make_object([("StringLeaf", [0x3D600000, 0x386B0000, BLR],
                                       [(0, name, coff.REL_REFHI), (4, name, coff.REL_REFLO)])],
                                      data={name: b"abc\0"}))
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [("sdk.lib", "text.obj", obj, obj.functions()[0], False)])
    assert sdk.verify_leaf_providers(art, tmp_path)[leaf]["symbol"] == "StringLeaf"


def test_sdk_initializer_requires_archive_registration_and_linked_data_target(monkeypatch, tmp_path):
    address, slot = 0x821F1000, artist.CRT_INITIALIZERS_START
    art = FakeArtist([(address, "Initialize", [0x3D60832C, 0x386BB854, BLR])],
                     {slot: struct.pack(">I", address)})
    obj = coff.ObjectFile(make_object([("Initialize", [0x3D600000, 0x386B0000, BLR],
                                       [(0, "Global", coff.REL_REFHI), (4, "Global", coff.REL_REFLO)])]))
    fn, = obj.functions()
    initializer = next(sym.index for sym in obj.symbols.values() if sym.name == fn.symbol)
    section = coff.Section(2, ".CRT$XCU", b"\0" * 4, 0, [coff.Reloc(0, initializer, coff.REL_ADDR32)])
    obj.sections[2] = section
    proof = {"lib": "sdk.lib", "member": "init.obj", "archive_symbol": fn.symbol,
             "crt_slot": f"0x{slot:08X}", "crt_data_targets": {"Global": "0x832BB854"}}
    art.sdk_leaves[address] = proof
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [("sdk.lib", "init.obj", obj, fn, False)])

    assert sdk.verify_leaf_providers(art, tmp_path)[address]["symbol"] == fn.symbol
    proof["crt_data_targets"]["Global"] = "0x832BB880"
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)
    proof["crt_data_targets"]["Global"] = "0x832BB854"
    section.relocs.clear()
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)


def test_an_overload_with_a_recorded_symbol_pairs_with_its_own_address_when_both_bodies_are_equal(monkeypatch, tmp_path):
    """Two overloads of one name with the same bytes: only the callee's overload tells them apart, so the registry names the symbol."""
    from bytematch import measure_object

    # The decoder is a Windows library; CI runs these tests on Linux.
    monkeypatch.setattr("artist.demangle", lambda symbol: "Stream::Put" if symbol.startswith("?Put@Stream@@") else symbol)
    unsigned, signed = 0x821F1000, 0x828E0518
    body = [0x38600007, BLR]
    image = FakeArtist([(unsigned, "Stream::Put", body), (signed, "Stream::Put", body)])
    image.pack[f"0x{signed:08X}"]["overload_symbol"] = "?Put@Stream@@QAAX_J@Z"
    art = Artist(pack=image.pack, read=lambda ea, n: b"" if ea == PDATA_START else image.bytes(ea, n))
    path = tmp_path / "overloads.obj"

    def rows(*symbols):
        path.write_bytes(make_object([(symbol, body, []) for symbol in symbols]))
        return {row["symbol"]: row.get("artist") for row in measure_object(path, art)}

    assert rows("?Put@Stream@@QAAX_J@Z") == {"?Put@Stream@@QAAX_J@Z": f"{signed:08X}"}
    assert rows("?Put@Stream@@QAAX_K@Z") == {"?Put@Stream@@QAAX_K@Z": f"{unsigned:08X}"}
    assert rows("?Put@Stream@@QAAX_K@Z", "?Put@Stream@@QAAX_J@Z") == {
        "?Put@Stream@@QAAX_K@Z": f"{unsigned:08X}", "?Put@Stream@@QAAX_J@Z": f"{signed:08X}"}


def test_sdk_leaf_may_carry_the_name_of_a_native_function_the_linker_folded_into_it():
    caller, address, unwind = 0x821F1000, 0x821F1010, 0x821F1020
    body = [0x80630004, BLR]
    image = FakeArtist([(caller, "Caller", [bl_to(caller, address), BLR]), (address, "XAUDIO::GetRefCount", body)])
    pdata = struct.pack(">II", unwind, 0x40000100)

    def read(ea, size):
        return pdata if ea == PDATA_START else image.bytes(ea, size)

    proof = {"symbol": "XAUDIO::GetRefCount", "size": 8, "caller": f"{caller:X}", "call_site": f"{caller:X}", "lib": "xact.lib",
             "member": "x.obj", "archive_symbol": "GetRefCount",
             "native_aliases": {"Nicotine::DMixIO::GetDMixID": "src/DMixIO.cpp"}}
    pack = {**{key: value for key, value in image.pack.items() if int(key, 16) != address},
            f"0x{address:08X}": {"unlisted": True, "sdk_leaf": proof}}
    art = Artist(pack=pack, read=read)
    assert art.folded_names[address] == {"Nicotine::DMixIO::GetDMixID"}
    assert art.names[address] == "XAUDIO::GetRefCount"


def test_sdk_folded_alias_needs_an_independent_archive_match(monkeypatch, tmp_path):
    import sdk

    address = 0x821F1000
    words = [0x38600007, BLR]
    artist = FakeArtist([(address, "Canonical", words)])
    artist.folded_names[address] = {"Alias"}
    artist.sdk_leaves[address] = {"lib": "sdk.lib", "member": "leaf.obj", "archive_symbol": "Canonical",
                                  "archive_aliases": ["Alias"]}

    def set_alias(value):
        obj = coff.ObjectFile(make_object([("Canonical", words, []), ("Alias", [value, BLR], [])]))
        monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [
            ("sdk.lib", "leaf.obj", obj, f, False) for f in obj.functions()
        ])

    set_alias(0x38600008)
    with pytest.raises(ValueError, match="archive alias comparison failed"):
        sdk.verify_leaf_providers(artist, tmp_path)
    set_alias(words[0])
    assert sdk.verify_leaf_providers(artist, tmp_path)[address]["symbol"] == "Canonical"


def test_linker_import_requires_matching_archive_ordinals_and_image_module(tmp_path):
    import sdk

    caller, anchor, address = 0x821F1000, 0x821F1010, 0x821F1020
    module_name = "kernel.exe"

    def archive_import(symbol, ordinal, flags=0):
        strings = f"{symbol}\0{module_name}\0".encode()
        data = struct.pack("<HHHHIIHH", 0, 0xFFFF, 0, coff.MACHINE_PPCBE, 0, len(strings), ordinal, flags) + strings
        header = f"{module_name + '/':<16}{0:<12}{0:<6}{0:<6}{0:<8}{len(data):<10}`\n".encode()
        return header + data + b"\n" * (len(data) % 2)

    library = tmp_path / "kernel.lib"

    def image_with_module(module):
        known = [0x38600001, 0x38800152, sdk.MTCTR_R11, sdk.BCTR]
        stub = [0x38600000 | module, 0x38800155, sdk.MTCTR_R11, sdk.BCTR]
        image = FakeArtist([(caller, "Caller", [bl_to(caller, address), BLR]), (anchor, "Known", known),
                            (address, "Target", stub)])
        pack = {**image.pack, f"0x{address:08X}": {"unlisted": True, "sdk_leaf": {
            "symbol": "Target", "archive_symbol": "Target", "lib": library.name, "member": module_name,
            "size": 16, "caller": f"{caller:X}", "call_site": f"{caller:X}", "import_anchor": f"{anchor:X}",
        }}}
        return Artist(pack=pack, read=lambda at, size: b"" if at == PDATA_START else image.bytes(at, size))

    base = b"!<arch>\n" + archive_import("Known", 338)
    library.write_bytes(base + archive_import("Target", 341))
    assert sdk.verify_leaf_providers(image_with_module(1), tmp_path)[address]["ordinal"] == 341
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(image_with_module(2), tmp_path)
    for bad_import in (archive_import("Target", 340), archive_import("Target", 341, flags=4)):
        library.write_bytes(base + bad_import)
        with pytest.raises(ValueError, match="archive comparison failed"):
            sdk.verify_leaf_providers(image_with_module(1), tmp_path)


def test_sdk_entry_group_requires_disjoint_contiguous_archive_entries(monkeypatch, tmp_path):
    from dataclasses import replace

    import sdk

    address = 0x821F1000
    body = [0x38600007, BLR]
    image = FakeArtist([(address, "Save0", body)])
    entry_names = ["Save0", "Save1"]
    image.pack[f"0x{address:08X}"]["sdk_entry_group"] = {
        "lib": "sdk.lib", "member": "save.obj", "entry_size": 4, "entries": entry_names,
    }

    def read(at, size):
        return b"" if at == PDATA_START else image.bytes(at, size)

    art = Artist(pack=image.pack, read=read)
    assert art.by_name == {"Save0": [address], "Save1": [address + 4]}
    assert [art.size(at) for at in art.by_name["Save0"] + art.by_name["Save1"]] == [(4, "sdk_entry")] * 2

    obj = coff.ObjectFile(make_object([(name, [word], []) for name, word in zip(entry_names, body)]))
    first, second = obj.functions()
    second = replace(second, section=first.section, offset=first.offset + 4)
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [
        ("sdk.lib", "save.obj", obj, first, True), ("sdk.lib", "save.obj", obj, second, True),
    ])
    assert sorted(sdk.verify_leaf_providers(art, tmp_path)) == [address, address + 4]
    second = replace(second, offset=first.offset + 8)
    with pytest.raises(ValueError, match="not contiguous"):
        sdk.verify_leaf_providers(art, tmp_path)

    overlap = FakeArtist([(address + 4, "Overlap", [BLR])]).pack
    with pytest.raises(ValueError, match="overlaps another function"):
        Artist(pack=image.pack | overlap, read=read)


def test_sdk_archive_split_checks_independent_members_and_padding(monkeypatch, tmp_path):
    import sdk

    caller, address = 0x821F1000, 0x821F1020
    second = address + 8
    image = FakeArtist([(caller, "Caller", [bl_to(caller, second), BLR]),
                        (address, "Setup", [BLR, 0, 0x38600007, BLR])])
    key = f"0x{address:08X}"
    image.pack[key]["sdk_archive_split"] = {
        "exported_name": "Setup", "previous_size": 16,
        "parts": [
            {"offset": 0, "size": 4, "symbol": "Setup", "archive_symbol": "Setup",
             "lib": "sdk.lib", "member": "setup.obj"},
            {"offset": 8, "size": 8, "symbol": "Work", "archive_symbol": "Work",
             "lib": "sdk.lib", "member": "work.obj", "caller": f"{caller:X}", "call_site": f"{caller:X}"},
        ],
    }

    def read(at, size):
        return b"" if at == PDATA_START else image.bytes(at, size)

    art = Artist(pack=image.pack, read=read)
    assert art.size(address) == (4, "sdk_split")
    assert art.size(second) == (8, "sdk_split")
    assert art.name_at(address + 4) is None
    setup = coff.ObjectFile(make_object([("Setup", [BLR], [])]))
    work = coff.ObjectFile(make_object([("Work", [0x38600007, BLR], [])]))
    first, next_body = setup.functions()[0], work.functions()[0]
    members = [("sdk.lib", "setup.obj", setup, first, False), ("sdk.lib", "work.obj", work, next_body, False)]
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: members)
    assert sorted(sdk.verify_leaf_providers(art, tmp_path)) == [address, second]
    members.pop()
    members.append(("sdk.lib", "setup.obj", work, next_body, False))
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)

    image.memory[caller] = struct.pack(">I", bl_to(caller, address))
    with pytest.raises(ValueError, match="no matching branch"):
        Artist(pack=image.pack, read=read)
    image.memory[caller] = struct.pack(">I", bl_to(caller, second))
    image.memory[address + 4] = struct.pack(">I", BLR)
    with pytest.raises(ValueError, match="invalid function or gap"):
        Artist(pack=image.pack, read=read)
    overlap = FakeArtist([(second, "Existing", [BLR])]).pack
    with pytest.raises(ValueError, match="overlaps another function"):
        Artist(pack=image.pack | overlap, read=read)


def test_sdk_archive_body_requires_verified_fragment_offsets_and_internal_branches(monkeypatch, tmp_path):
    import sdk

    caller, address = 0x821F1000, 0x821F1020
    fragment = address + 4
    body = [bl_to(address, fragment), 0x38600007, BLR]
    image = FakeArtist([(caller, "Caller", [bl_to(caller, address), BLR]), (address, "Whole", body)])
    fragment_key = f"0x{fragment:08X}"
    pack = {**image.pack, f"0x{address:08X}": {"unlisted": True, "sdk_leaf": {
        "symbol": "Whole", "size": 12, "caller": f"{caller:X}", "call_site": f"{caller:X}",
        "lib": "sdk.lib", "member": "whole.obj", "archive_symbol": "Whole",
        "fragments": [{"address": fragment_key, "size": 8, "archive_symbol": "$LN1"}],
    }}, fragment_key: {"name": f"sub_{fragment:08X}", "n": 2}}

    def read(addr, size):
        return b"" if addr == PDATA_START else image.bytes(addr, size)

    art = Artist(pack=pack, read=read)
    assert art.size(address) == (12, "sdk_leaf") and fragment not in art.names

    obj = coff.ObjectFile(make_object([("Whole", [0x48000001, *body[1:]], [])]))
    fn = obj.functions()[0]
    label = max(obj.symbols) + 1
    obj.symbols[label] = coff.Symbol(label, "$LN1", fn.offset + 4, fn.section, 0, 6)
    fn.relocs.append(coff.Reloc(0, label, coff.REL_REL24))
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [
        ("sdk.lib", "whole.obj", obj, fn, False),
    ])
    assert sdk.verify_leaf_providers(art, tmp_path)[address]["symbol"] == "Whole"

    image.memory[address] = struct.pack(">I", bl_to(address, address + 8))
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)
    with pytest.raises(ValueError, match="does not match an unnamed contained extent"):
        Artist(pack=pack | {fragment_key: {"name": "Named", "n": 2}}, read=read)


def test_sdk_leaf_chain_requires_a_witness_from_an_existing_extent():
    caller, target, wrapper = 0x821F1000, 0x821F1010, 0x821F1020
    image = FakeArtist([(caller, "Caller", [bl_to(caller, wrapper), BLR]),
                        (wrapper, "Wrapper", [bl_to(wrapper, target)]), (target, "Target", [BLR])])

    def proof(symbol, site):
        return {"unlisted": True, "sdk_leaf": {"symbol": symbol, "size": 4, "caller": f"{site:X}",
                                               "call_site": f"{site:X}"}}

    def read(address, size):
        return b"" if address == PDATA_START else image.bytes(address, size)

    first, second = f"0x{target:08X}", f"0x{wrapper:08X}"
    pack = {**image.pack, first: proof("Target", wrapper), second: proof("Wrapper", caller)}
    art = Artist(pack=pack, read=read)
    assert art.name_at(target) == "Target" and art.name_at(wrapper) == "Wrapper"
    with pytest.raises(ValueError, match="no independently witnessed caller extent"):
        Artist(pack={**pack, second: proof("Wrapper", target)}, read=read)


def test_native_leaf_verdict_comes_from_its_object(tmp_path):
    from bytematch import measure_object

    caller, leaf = 0x821F1000, 0x821F1020
    body = [0x38600007, BLR]
    image = FakeArtist([(caller, "Caller", [bl_to(caller, leaf), BLR]), (leaf, "Leaf", body)])
    pack_path = tmp_path / "artist.json.gz"
    pack = {key: row for key, row in image.pack.items() if int(key, 16) != leaf}
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": pack}).encode()))
    aliases = tmp_path / "source_aliases.json"
    aliases.write_text(json.dumps({"native_leaf_functions": {
        f"0x{leaf:08X}": {"symbol": "Leaf", "size": 8, "caller": f"{caller:X}", "call_site": f"{caller:X}"},
    }}), encoding="utf-8")
    art = Artist(pack=load_pack(pack_path, aliases_path=aliases),
                 read=lambda address, size: b"" if address == PDATA_START else image.bytes(address, size))
    assert art.size(leaf) == (8, "native_leaf")
    assert not art.sdk_leaves
    assert not sdk.matching_provider_names(art, {leaf: {"symbol": "Unrelated"}})
    assert sdk.matching_provider_names(art, {leaf: {"symbol": "Leaf"}}) == {leaf: {"symbol": "Leaf"}}

    obj_path = tmp_path / "leaf.obj"
    for instruction, expected in ((body[0], "exact"), (0x38600008, "nonmatching")):
        obj_path.write_bytes(make_object([("Leaf", [instruction, BLR], [])]))
        row, = measure_object(obj_path, art)
        assert row["artist"] == f"{leaf:08X}"
        assert row["status"] == expected


@pytest.mark.parametrize(("kind", "slot_field", "table_kind"), [
    ("native_leaf", "vtable_slots", "vtable"),
    ("sdk_leaf", "vtable_slots", "vtable"),
    ("sdk_leaf", "function_table_slots", "function table"),
])
def test_table_leaf_requires_a_matching_function_pointer(kind, slot_field, table_kind):
    leaf, slot = 0x821F1000, 0x820AE20C
    address = f"0x{leaf:08X}"
    proof = {"symbol": "Sound::State::Detach", "size": 8, slot_field: [f"0x{slot:08X}"]}
    pack = {address: {"unlisted": True, kind: proof}}

    def art_with_slot(pointer):
        def read(address, size):
            assert address in (PDATA_START, slot)
            return b"" if address == PDATA_START else struct.pack(">I", pointer)
        return Artist(pack=pack, read=read)

    matching = art_with_slot(leaf)
    assert matching.size(leaf) == (8, kind)
    assert matching.by_name["Sound::State::Detach"] == [leaf]
    with pytest.raises(ValueError, match=f"no matching {table_kind} witness"):
        art_with_slot(leaf + 4)
    proof[slot_field] = [f"0x{leaf:08X}"]
    with pytest.raises(ValueError, match=f"no matching {table_kind} witness"):
        art_with_slot(leaf)


def test_native_data_table_leaf_requires_a_data_slot_and_matching_pointer():
    leaf, table = 0x821F1000, 0x82F705B8
    image = FakeArtist([(leaf, "Leaf", [BLR])], {table + 4: struct.pack(">I", leaf)})
    proof = {"symbol": "Leaf", "size": 4, "data_table_slot": {"address": f"{table:X}", "offset": 4}}
    pack = {f"0x{leaf:08X}": {"unlisted": True, "native_leaf": proof}}

    def load_claim():
        return Artist(pack=pack, read=lambda at, size: b"" if at == PDATA_START else image.bytes(at, size))

    art = load_claim()
    assert art.size(leaf) == (4, "native_leaf")
    assert not art.sdk_leaves
    image.memory[table + 4] = struct.pack(">I", leaf + 4)
    with pytest.raises(ValueError, match="no matching data table witness"):
        load_claim()

    code_slot = 0x821F1020
    proof["data_table_slot"] = {"address": f"{code_slot:X}", "offset": 0}
    image.memory[code_slot] = struct.pack(">I", leaf)
    with pytest.raises(ValueError, match="table slot in a code or header range"):
        load_claim()


def test_native_exported_leaf_requires_its_own_ordinal_in_a_valid_export_table():
    leaf, table = 0x821F1000, artist.EXPORT_TABLE
    words = [*artist.EXPORT_TABLE_MAGIC, 0, 0, 0, 0, 0, 0x8200, 2, 1, leaf + 4 - 0x82000000, leaf - 0x82000000]
    image = FakeArtist([(leaf, "Leaf", [BLR])],
                       {table + 4 * i: struct.pack(">I", word) for i, word in enumerate(words)})
    proof = {"symbol": "Leaf", "size": 4, "export_ordinal": 2}
    pack = {f"0x{leaf:08X}": {"unlisted": True, "native_leaf": proof}}

    def load_claim():
        return Artist(pack=pack, read=lambda at, size: b"" if at == PDATA_START else image.bytes(at, size))

    art = load_claim()
    assert art.size(leaf) == (4, "native_leaf") and art.names[leaf] == "Leaf"
    for wrong in (1, 0, 3, "2"):                      # another function's ordinal, below, above, not a number
        proof["export_ordinal"] = wrong
        with pytest.raises(ValueError, match="no matching export table witness"):
            load_claim()
    proof["export_ordinal"] = 2
    image.memory[table] = struct.pack(">I", 0)
    with pytest.raises(ValueError, match="no matching export table witness"):
        load_claim()


def native_split_fixture(witness="call"):
    """A 20-byte export row `Setup` that hides a second frameless function behind a zero word.

    Setup is 8 bytes, one zero word follows, and `Work` (8 bytes) ends exactly at the row's end,
    as Snd9::Aems::SetSamplePlayerFactory (0x82B6FCD0) hides Snd9::PlayerSetInput (0x82B6FCE0).
    """
    caller, address, table = 0x821F1000, 0x821F1020, 0x82F705B8
    second = address + 12
    calls = {"call": [bl_to(caller, second), BLR],
             "address": [0x3D60821F, 0x386B0000 | second & 0xFFFF, BLR],
             "table": [BLR, BLR]}[witness]
    image = FakeArtist([(caller, "Caller", calls),
                        (address, "Setup", [0x38600001, BLR, 0, 0x38600007, BLR])],
                       {table + 4: struct.pack(">I", second)})
    proof_of = {"call": {"caller": f"0x{caller:08X}", "call_site": f"0x{caller:08X}"},
                "address": {"caller": f"0x{caller:08X}", "refhi_site": f"0x{caller:08X}",
                            "reflo_site": f"0x{caller + 4:08X}"},
                "table": {"data_table_slot": {"address": f"{table:X}", "offset": 4}}}[witness]
    proof = {"exported_name": "Setup", "previous_size": 20, "parts": [
        {"offset": 0, "size": 8, "symbol": "Setup", "tu": "src/Setup.cpp"},
        {"offset": 12, "size": 8, "symbol": "Work", "tu": "src/Work.cpp", **proof_of}]}
    image.pack[f"0x{address:08X}"]["native_leaf_split"] = proof

    def read(at, size):
        return b"" if at == PDATA_START else image.bytes(at, size)

    return SimpleNamespace(image=image, proof=proof, read=read, caller=caller, address=address,
                           second=second, table=table, load=lambda: Artist(pack=image.pack, read=read))


def test_native_leaf_split_separates_a_merged_row_into_native_leaves(tmp_path):
    from bytematch import measure_object

    fx = native_split_fixture()
    art = fx.load()
    assert art.size(fx.address) == (8, "native_leaf") and art.size(fx.second) == (8, "native_leaf")
    assert art.name_at(fx.address) == "Setup" and art.name_at(fx.second) == "Work"
    assert art.by_name["Work"] == [fx.second]
    assert art.name_at(fx.address + 8) is None  # the zero word between the parts is nobody's
    assert art.identified_tus == {fx.address: "src/Setup.cpp", fx.second: "src/Work.cpp"}
    assert {fx.address, fx.second} <= art.identified_addresses and not art.sdk_leaves

    obj_path = tmp_path / "split.obj"
    for work, expected in ((0x38600007, "exact"), (0x38600008, "nonmatching")):
        obj_path.write_bytes(make_object([("Setup", [0x38600001, BLR], []), ("Work", [work, BLR], [])]))
        rows = measure_object(obj_path, art)
        assert [(row["artist"], row["status"]) for row in rows] == [
            (f"{fx.address:08X}", "exact"), (f"{fx.second:08X}", expected)]


@pytest.mark.parametrize("witness", ["call", "address", "table"])
def test_native_leaf_split_part_is_witnessed_by_a_call_an_address_or_a_data_slot(witness):
    fx = native_split_fixture(witness)
    assert fx.load().size(fx.second) == (8, "native_leaf")
    errors = {"call": "no matching branch", "address": "no matching address witness",
              "table": "no matching data table witness"}
    if witness == "call":
        fx.image.memory[fx.caller] = struct.pack(">I", bl_to(fx.caller, fx.address))
    elif witness == "address":
        fx.image.memory[fx.caller + 4] = struct.pack(">I", 0x386B0000 | (fx.second + 4) & 0xFFFF)
    else:
        fx.image.memory[fx.table + 4] = struct.pack(">I", fx.second + 4)
    with pytest.raises(ValueError, match=errors[witness]):
        fx.load()


def test_native_leaf_split_refuses_a_gap_with_code_in_it():
    fx = native_split_fixture()
    fx.image.memory[fx.address + 8] = struct.pack(">I", BLR)
    with pytest.raises(ValueError, match="invalid function or gap"):
        fx.load()


def test_native_leaf_split_parts_must_end_at_the_row_end():
    for field, value in (("size", 4), ("size", 12), ("offset", 16)):
        fx = native_split_fixture()
        fx.proof["parts"][1][field] = value
        with pytest.raises(ValueError, match="invalid function or gap|does not cover the end"):
            fx.load()
    fx = native_split_fixture()
    fx.proof["parts"][1]["size"] = 4
    with pytest.raises(ValueError, match="does not cover the end of the export"):
        fx.load()
    # Parts that overlap or run out of order are refused as well.
    fx = native_split_fixture()
    fx.proof["parts"][1]["offset"] = 4
    with pytest.raises(ValueError, match="invalid function or gap"):
        fx.load()
    fx = native_split_fixture()
    fx.proof["parts"].reverse()
    with pytest.raises(ValueError, match="does not match its exported extent"):
        fx.load()


def test_native_leaf_split_part_needs_a_witness_of_its_own():
    witnesses = ("caller", "call_site", "refhi_site", "reflo_site", "data_table_slot")
    fx = native_split_fixture()
    fx.proof["parts"][1] = {key: value for key, value in fx.proof["parts"][1].items() if key not in witnesses}
    with pytest.raises(ValueError, match="has no witness"):
        fx.load()
    # A caller alone, or a witness kind the split does not take, is no witness either.
    for extra in ({"caller": f"0x{fx.caller:08X}"}, {"vtable_slots": [f"0x{fx.table:08X}"]},
                  {"crt_slot": f"0x{artist.CRT_INITIALIZERS_START:08X}"}, {"fallthrough": True}):
        fx = native_split_fixture()
        part = fx.proof["parts"][1]
        for key in witnesses:
            part.pop(key, None)
        part.update(extra)
        with pytest.raises(ValueError, match="has no witness"):
            fx.load()
    # A witness of two kinds is ambiguous: the loader checks exactly one.
    fx = native_split_fixture()
    fx.proof["parts"][1]["data_table_slot"] = {"address": f"{fx.table:X}", "offset": 4}
    with pytest.raises(ValueError, match="has no witness"):
        fx.load()


def test_native_leaf_split_follows_the_export_it_was_written_for(tmp_path):
    for field, value in (("previous_size", 24), ("previous_size", 16), ("exported_name", "Other")):
        fx = native_split_fixture()
        fx.proof[field] = value
        with pytest.raises(ValueError, match="does not match its exported extent"):
            fx.load()
    fx = native_split_fixture()
    fx.proof["parts"][0]["symbol"] = "Renamed"
    with pytest.raises(ValueError, match="does not match its exported extent"):
        fx.load()
    # Another function inside the row means the export is no longer one merged span.
    fx = native_split_fixture()
    other = FakeArtist([(fx.second, "Existing", [BLR])]).pack
    with pytest.raises(ValueError, match="overlaps another function"):
        Artist(pack=fx.image.pack | other, read=fx.read)
    # A row whose own extent is already known (a leaf, a .pdata record) is not an IDA span to split.
    fx = native_split_fixture()
    fx.image.pack[f"0x{fx.address:08X}"]["native_leaf"] = {
        "symbol": "Setup", "size": 8, "previous_size": 20, "caller": f"0x{fx.caller:08X}",
        "call_site": f"0x{fx.caller:08X}"}
    with pytest.raises(ValueError):
        fx.load()

    # Through the registry: the export's name is checked when the pack is read.
    pack_path, aliases = tmp_path / "artist.json.gz", tmp_path / "source_aliases.json"
    fx = native_split_fixture()
    split = fx.image.pack[f"0x{fx.address:08X}"].pop("native_leaf_split")
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": fx.image.pack}).encode()))
    aliases.write_text(json.dumps({"native_leaf_splits": {f"0x{fx.address:08X}": split}}), encoding="utf-8")
    art = Artist(pack=load_pack(pack_path, aliases_path=aliases), read=fx.read)
    assert art.size(fx.second) == (8, "native_leaf") and art.name_at(fx.second) == "Work"
    aliases.write_text(json.dumps({"native_leaf_splits": {
        f"0x{fx.address:08X}": {**split, "exported_name": "Other"}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="no longer agrees with the export"):
        load_pack(pack_path, aliases_path=aliases)


def test_writable_table_leaf_requires_a_same_member_relocation_anchor(monkeypatch, tmp_path):
    leaf, caller, table = 0x821F1000, 0x821F1010, 0x82F705B8
    image = FakeArtist([(leaf, "Leaf", [BLR]), (caller, "Caller", [0x3D6082F7, 0x396B05C0, BLR])],
                       {table + 4: struct.pack(">I", leaf)})
    pack = dict(image.pack)
    proof = {
        "symbol": "Leaf", "size": 4, "lib": "sdk.lib", "member": "member.obj", "archive_symbol": "Leaf",
        "data_table_slot": {"symbol": "Table", "address": f"0x{table:X}", "offset": 4, "anchor_symbol": "Data",
                            "anchor_caller": f"0x{caller:X}", "anchor_caller_symbol": "Caller",
                            "anchor_reflo_site": f"0x{caller + 4:X}"},
    }
    pack[f"0x{leaf:08X}"] = {"unlisted": True, "sdk_leaf": proof}
    art = Artist(pack=pack, read=lambda at, size: b"" if at == PDATA_START else image.bytes(at, size))
    obj = coff.ObjectFile(make_object([
        ("Leaf", [BLR], []),
        ("Caller", [0x3D600000, 0x396B0000, BLR], [(0, "Data", coff.REL_REFHI), (4, "Data", coff.REL_REFLO)]),
    ]))
    obj.symbols[2] = coff.Symbol(2, "Data", 8, 3, 0, coff.CLASS_STATIC)
    obj.symbols[3] = coff.Symbol(3, "Table", 0, 3, 0, coff.CLASS_STATIC)
    obj.sections[3] = coff.Section(3, ".data", bytes(12), 0, [coff.Reloc(4, 0, coff.REL_ADDR32)])
    fn = next(fn for fn in obj.functions() if fn.symbol == "Leaf")
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [("sdk.lib", "member.obj", obj, fn, False)])
    assert sdk.verify_leaf_providers(art, tmp_path)[leaf]["symbol"] == "Leaf"
    image.memory[caller + 4] = struct.pack(">I", 0x396B05C4)
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)
    image.memory[caller + 4] = struct.pack(">I", 0x396B05C0)
    obj.sections[3].relocs[0].symbol = 1
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)


def test_writable_table_leaf_can_use_anchored_slots_in_another_member(monkeypatch, tmp_path):
    leaf, first, second = 0x821F1000, 0x821F1010, 0x821F1020
    table = 0x82F705B8
    image = FakeArtist([(leaf, "Leaf", [BLR]), (first, "First", [BLR]), (second, "Second", [BLR])],
                       {table: struct.pack(">I", first), table + 4: struct.pack(">I", leaf),
                        table + 8: struct.pack(">I", second), table + 12: struct.pack(">I", 7)})
    proof = {
        "symbol": "Leaf", "size": 4, "lib": "sdk.lib", "member": "leaf.obj", "archive_symbol": "Leaf",
        "data_table_slot": {"symbol": "Table", "address": f"0x{table:X}", "offset": 4, "size": 16,
                            "table_member": "table.obj", "anchor_offsets": [0, 8]},
    }
    pack = dict(image.pack)
    pack[f"0x{leaf:08X}"] = {"unlisted": True, "sdk_leaf": proof}
    art = Artist(pack=pack, read=lambda at, size: b"" if at == PDATA_START else image.bytes(at, size))
    body = coff.ObjectFile(make_object([("Leaf", [BLR], [])]))
    data = coff.ObjectFile(make_object([
        ("Table", [0, 0, 0, 7],
         [(0, "First", coff.REL_ADDR32), (4, "Leaf", coff.REL_ADDR32), (8, "Second", coff.REL_ADDR32)]),
    ]))
    data.sections[1].name = ".data"
    fn, = body.functions()
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [("sdk.lib", "leaf.obj", body, fn, False)])
    monkeypatch.setattr(sdk, "library_objects", lambda *_, **__: [("sdk.lib", "table.obj", data)], raising=False)
    assert sdk.verify_leaf_providers(art, tmp_path)[leaf]["symbol"] == "Leaf"

    for offset, wrong in ((0, second), (4, first), (12, 8)):
        original = image.memory[table + offset]
        image.memory[table + offset] = struct.pack(">I", wrong)
        with pytest.raises(ValueError):
            sdk.verify_leaf_providers(art, tmp_path)
        image.memory[table + offset] = original


def test_extended_sdk_leaf_checks_absolute_local_relocations(monkeypatch, tmp_path):
    leaf = 0x821F1000
    art = FakeArtist([(leaf, "Leaf", [0x38600001, leaf + 8, BLR])])
    art.sdk_leaves[leaf] = {"symbol": "Leaf", "size": 12, "previous_size": 8, "lib": "sdk.lib",
                            "member": "member.obj", "archive_symbol": "Leaf"}
    obj = coff.ObjectFile(make_object([("Leaf", [0x38600001, 0, BLR], [(4, "Case", coff.REL_ADDR32)])]))
    obj.symbols[1] = coff.Symbol(1, "Case", 8, 1, 0, coff.CLASS_STATIC)
    fn, = obj.functions()
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [("sdk.lib", "member.obj", obj, fn, False)])
    assert sdk.verify_leaf_providers(art, tmp_path)[leaf]["symbol"] == "Leaf"
    art.memory[leaf + 4] = struct.pack(">I", leaf)
    with pytest.raises(ValueError, match="archive comparison failed"):
        sdk.verify_leaf_providers(art, tmp_path)


def test_sdk_extended_body_checks_archive_unwind_relocations(monkeypatch, tmp_path):
    leaf = 0x821F1000
    words = [0x38600001, BLR, BLR]
    art = FakeArtist([(leaf, "Leaf", words)])
    art.sdk_leaves[leaf] = {
        "symbol": "Leaf", "size": 12, "previous_size": 8, "lib": "sdk.lib",
        "member": "member.obj", "archive_symbol": "Leaf",
        "archive_unwind_records": [{"offset": 0, "flags": "0xC0000200"},
                                   {"offset": 8, "flags": "0x40000100"}],
    }
    obj = coff.ObjectFile(make_object([("Leaf", words, [])]))
    pdata = struct.pack(">IIII", 0, 0xC0000200, 8, 0x40000100)
    obj.sections[2] = coff.Section(2, ".pdata", pdata, 0, [
        coff.Reloc(0, 0, coff.REL_ADDR32NB), coff.Reloc(8, 0, coff.REL_ADDR32),
    ])
    fn, = obj.functions()
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [("sdk.lib", "member.obj", obj, fn, False)])
    assert sdk.verify_leaf_providers(art, tmp_path)[leaf]["symbol"] == "Leaf"

    for corrupt in (struct.pack(">IIII", 0, 0xC0000200, 4, 0x40000100),
                    struct.pack(">IIII", 0, 0xC0000200, 8, 0x40000104)):
        obj.sections[2].data = corrupt
        with pytest.raises(ValueError, match="archive comparison failed"):
            sdk.verify_leaf_providers(art, tmp_path)


@pytest.mark.parametrize(("kind", "exported_name"), [
    ("native_leaf", "Leaf"), ("native_leaf", "sub_821F1020"), ("sdk_leaf", "Leaf"),
])
def test_exported_leaf_can_recover_a_witnessed_tail(tmp_path, kind, exported_name):
    from bytematch import measure_object

    leaf = 0x821F1020
    body = [bl_to(leaf, leaf + 8) & ~1, 0x38600007, BLR]
    image = FakeArtist([(leaf, "Leaf", body), (leaf + 12, "Next", [BLR])])
    addr = f"0x{leaf:08X}"
    pack = {**image.pack, addr: {"name": exported_name, "n": 2}}
    pack_path = tmp_path / "artist.json.gz"
    pack_path.write_bytes(gzip.compress(json.dumps({"functions": pack}).encode()))
    aliases = tmp_path / "source_aliases.json"
    witness = {
        "symbol": "Leaf", "previous_size": 8, "size": 12, "caller": addr, "call_site": addr,
    }
    if exported_name != "Leaf":
        witness["exported_name"] = exported_name
    aliases.write_text(json.dumps({f"{kind}_functions": {addr: witness}}), encoding="utf-8")
    resolved = load_pack(pack_path, aliases_path=aliases)
    art = Artist(pack=resolved, read=lambda address, size: b"" if address == PDATA_START else image.bytes(address, size))
    assert art.size(leaf) == (12, kind)
    assert art.name_at(leaf) == "Leaf"
    obj_path = tmp_path / "leaf.obj"
    obj_path.write_bytes(make_object([("Leaf", body, [])]))
    row, = measure_object(obj_path, art)
    assert row["status"] == "exact"

    pdata = struct.pack(">II", leaf, 0x40000200)
    with pytest.raises(ValueError, match="no longer agrees with the export"):
        Artist(pack=resolved, read=lambda address, size: pdata if address == PDATA_START else image.bytes(address, size))


def test_recovered_identity_filters_conflicting_cached_provider_names():
    address, neighboring = 0x82C00758, 0x82C00790
    art = FakeArtist([(address, "expr", [BLR]), (neighboring, "subexpr", [BLR])])
    art.identified_addresses.add(address)
    guesses = {address: {"symbol": "_aligned_malloc_base"}, neighboring: {"symbol": "Unreviewed"}}

    assert sdk.matching_provider_names(art, guesses) == {neighboring: guesses[neighboring]}
    guesses[address]["symbol"] = "expr"
    assert sdk.matching_provider_names(art, guesses) == guesses


def test_exported_native_leaf_can_recover_a_switch_tail():
    leaf = 0x821FE000
    table, tail = leaf + 32, leaf + 48
    # Guarded two-entry table, with a signed low half in its address load.
    body = [0x2B0A0001, 0x4D990020, 0x3D808220, 0x398CE020,
            0x5540103A, 0x7C0C002E, 0x7C0903A6, 0x4E800420,
            leaf + 40, leaf + 44, BLR, 0x38600007, BLR]
    end = leaf + 4 * len(body)
    addr = f"0x{leaf:08X}"
    proof = {"symbol": "Leaf", "previous_size": tail - leaf, "size": end - leaf,
             "caller": addr, "call_site": f"{leaf + 28:X}", "table_entry": f"{table + 4:X}"}

    def recover(words, witness):
        image = FakeArtist([(leaf, "Leaf", words), (end, "Next", [BLR])])
        pack = {**image.pack, addr: {**image.pack[addr], "n": 12, "native_leaf": witness}}
        return Artist(pack=pack, read=lambda address, size: b"" if address == PDATA_START else image.bytes(address, size))

    art = recover(body, proof)
    assert art.size(leaf) == (52, "native_leaf")
    assert art.size(end) == (4, "ida")
    for bad_entry in (table, table + 1, table + 8):
        with pytest.raises(ValueError, match="no matching switch table"):
            recover(body, {**proof, "table_entry": f"{bad_entry:X}"})
    for index, replacement in ((1, BLR), (4, 0x5560103A), (9, end), (11, BLR)):
        words = body.copy()
        words[index] = replacement
        with pytest.raises(ValueError, match="no matching switch table"):
            recover(words, proof)


def test_exported_native_leaf_can_recover_a_fallthrough_tail():
    leaf = 0x821FE000
    # A virtual tail call IDA cut after its argument load: lwz r11,0(r3); lfs f1,0x8C(r3) |
    # lwz r11,0xC4(r11); mtctr r11; bctr, then alignment padding.
    body = [0x81630000, 0xC023008C, 0x816B00C4, 0x7D6903A6, 0x4E800420]
    tail, end = leaf + 8, leaf + 4 * len(body)
    addr = f"0x{leaf:08X}"
    proof = {"symbol": "Leaf", "previous_size": tail - leaf, "size": end - leaf, "fallthrough": True}

    def recover(words, witness, after=(0,)):
        image = FakeArtist([(leaf, "Leaf", list(words) + list(after)), (end + 4 * len(after), "Next", [BLR])])
        pack = {**image.pack, addr: {**image.pack[addr], "n": (tail - leaf) // 4, "native_leaf": witness}}
        return Artist(pack=pack, read=lambda address, size: b"" if address == PDATA_START else image.bytes(address, size))

    art = recover(body, proof)
    assert art.size(leaf) == (20, "native_leaf")
    bad = {
        "kept a return": [0x81630000, BLR] + body[2:],
        "zero in tail": body[:3] + [0, 0x4E800420],
        "open tail": body[:4] + [0x38600000],
    }
    for words in bad.values():
        with pytest.raises(ValueError, match="does not fall through"):
            recover(words, proof)
    with pytest.raises(ValueError, match="does not fall through"):
        recover(body, proof, after=(0x38600000,))

    # Code after a return inside the tail belongs to the function only when a branch reaches it.
    reached = [0x419A000C, 0xC023008C, BLR, 0x38600000, BLR]   # beq cr6,+12 -> the li
    unreached = [0x60000000, 0xC023008C, BLR, 0x38600000, BLR]  # nop: nothing branches to the li
    assert recover(reached, proof).size(leaf) == (20, "native_leaf")
    with pytest.raises(ValueError, match="does not fall through"):
        recover(unreached, proof)

    # A kept body that ends with a return still owns a tail its own forward branch enters
    # (a switch's bounds check reaching the default arm IDA left out) ...
    branched = [0x41990008, BLR, 0x3860FFFF, BLR]                 # bgt cr6,+8 -> the li; blr | li r3,-1; blr
    assert recover(branched, {**proof, "size": 16}).size(leaf) == (16, "native_leaf")
    # ... but not a block only a later backward branch reaches (a neighbour's own loop).
    looped = [0x60000000, BLR, 0x3860FFFF, 0x4BFFFFFC, BLR]       # nop; blr | li; b -4 (back to li); blr
    with pytest.raises(ValueError, match="does not fall through"):
        recover(looped, {**proof, "size": 20})

    # ... except the XDK's dead epilogue blr right after a closing bctr.
    epilogue = body + [BLR]
    assert recover(epilogue, {**proof, "size": 4 * len(epilogue)}).size(leaf) == (24, "native_leaf")
    # A direct tail call to the following known function can leave the same blr.
    direct_tail = body[:4] + [0x48000008, BLR]  # b from +16 to known Next at +24
    direct_proof = {**proof, "size": 24}
    assert recover(direct_tail, direct_proof).size(leaf) == (24, "native_leaf")
    with pytest.raises(ValueError, match="does not fall through"):
        recover(body[:4] + [0x4800000C, BLR], direct_proof)

    after_blr = body[:4] + [BLR, BLR]
    with pytest.raises(ValueError, match="does not fall through"):
        recover(after_blr, {**proof, "size": 4 * len(after_blr)})

    # The export can also stop right after the tail call, so that only the dead blr is left out
    # (0x82AECE40: lwz; beqlr; b to a known function | blr). The early return is what shows it is the
    # function's own epilogue ...
    early = [0x4D9A0020, 0x48000014, BLR]       # beqlr cr6; b from +4 to known Next at +24 | blr
    early_proof = {**proof, "size": 12}
    assert recover(early, early_proof).size(leaf) == (12, "native_leaf")
    # ... without one, the blr may be an empty neighbour; so may one behind a branch to no known function.
    with pytest.raises(ValueError, match="does not fall through"):
        recover([0x60000000] + early[1:], early_proof)
    with pytest.raises(ValueError, match="does not fall through"):
        recover([early[0], 0x4800000C, BLR], early_proof)
    with pytest.raises(ValueError, match="does not fall through"):
        recover([early[0], 0x4E800420, BLR], early_proof)


def test_a_command_of_another_xdk_carries_that_compilers_fingerprint(monkeypatch):
    import bytematch
    monkeypatch.setattr(bytematch, "_CL_VERSION", {r"D:\XDK": "14.00.6502", r"D:\Old\XDK": "14.00.2909"})

    def command(root):
        return [root + r"\bin\win32\cl.exe", "/O2", r"/ID:\tree\src", "/I" + root + r"\include\xbox", r"/FoD:\o.obj", "a.cpp"]

    main = bytematch.toolchain(command(r"D:\XDK"), r"D:\tree", r"D:\XDK")
    other = bytematch.toolchain(command(r"D:\Old\XDK"), r"D:\tree", r"D:\XDK")
    assert main.startswith("cl 14.00.6502 flags ") and other.startswith("cl 14.00.2909 flags ")
    # The flags are the same once each compiler's own root is taken out, wherever the XDK lies.
    assert main.split()[-1] == other.split()[-1]
    # The other compiler with the configured XDK's headers names no folder of this machine either.
    mixed = bytematch.toolchain(command(r"D:\Old\XDK")[:3] + command(r"D:\XDK")[3:], r"D:\tree", r"D:\XDK")
    assert mixed == other
    # The configured XDK spelled another way stays the configured one, and a path that is no Windows XDK is left to it.
    assert bytematch.compiler_root(["d:/xdk/bin/win32/cl.exe"], r"D:\XDK") == r"D:\XDK"
    assert bytematch.compiler_root(["/work/xdk/bin/win32/cl.exe"], r"D:\XDK") == r"D:\XDK"


def test_the_config_names_the_other_compilers(monkeypatch):
    import bytematch
    monkeypatch.setattr(bytematch, "_config", lambda: {"x360": {"xdk": "D:/XDK", "xdk_2909": "D:/Old/XDK", "xdk_6251": "", "tree": "b5-x360"}})
    assert bytematch.other_compilers() == {"BRN_XDK_2909": "D:/Old/XDK"}


def _universe():
    return {"meta": {"functions": 5},
            "functions": [["82100000", 40, "A::f", "game", "GameSource/World", "tuA"],
                          ["82100040", 80, "A::g", "game", "GameSource/World", "tuA"],
                          ["82100100", 20, "B::h", "game", "GameSource/Gui", "tuB"],
                          ["82200000", 64, "memcpy", "sdk", "XDK/libcMT.lib", None],
                          ["82300000", 12, "sub_82300000", "unnamed", "unnamed", None]]}


def _record(source, commit, blob, functions):
    return {"schema": 1, "source": source, "commit": commit, "blob": blob, "toolchain": "cl 14.00.6502 flags x",
            "measured": "2026-11-19T00:00:00Z", "compiled": True, "functions": functions}


def test_summary_counts_and_best_copy_wins():
    records = [
        _record("src/a.cpp", "c1", "blobA", [
            {"artist": "82100000", "status": "exact", "score": 100.0, "size": 40, "artist_size": 40},
            {"artist": "82100040", "status": "nonmatching", "score": 50.0, "size": 72, "artist_size": 80},
        ]),
        _record("src/b.cpp", "c1", "blobB", [
            {"artist": "82100040", "status": "nonmatching", "score": 75.0, "size": 76, "artist_size": 80},
        ]),
    ]
    records[0]["unpaired"] = 1
    s = ledger.build_summary(_universe(), records, head="c2", head_blobs={"src/a.cpp": "blobA", "src/b.cpp": "CHANGED"},
                             generated_at="2026-11-19T01:00:00Z")
    game = s["totals"]["game"]
    assert (game["functions"], game["exact"], game["nonmatching"], game["missing"]) == (3, 1, 1, 1)
    assert game["exact_bytes"] == 40 and game["bytes"] == 140
    assert game["fuzzy_bytes"] == 40 + 80 * 0.75
    assert s["totals"]["sdk"] == {"functions": 1, "bytes": 64}
    assert s["totals"]["unnamed"] == {"functions": 1, "bytes": 12}
    assert s["totals"]["all"] == {"functions": 5, "bytes": 216, "matched": 2, "matched_bytes": 104}
    rows = {r[0]: r for r in s["functions"]}
    assert rows["82100040"][4] == 75.0 and s["sources"][rows["82100040"][5]] == "src/b.cpp"
    assert rows["82100040"][6] == 1            # its best copy's source changed since it was measured
    assert {f["source"]: f["stale"] for f in s["files"]} == {"src/a.cpp": "current", "src/b.cpp": "changed"}
    assert s["totals"]["objects"]["unpaired"] == 1
    assert s["first_exact"] == {"82100000": ["c2", "2026-11-19T01:00:00Z"]}
    assert [a["area"] for a in s["areas"]] == ["GameSource/World", "GameSource/Gui"]
    assert s["area_names"][rows["82100100"][7]] == "GameSource/Gui"
    assert s["tu_names"][rows["82100100"][8]] == "tuB" and rows["82200000"][8] == -1
    assert "Byte matching" in ledger.render_markdown(s)


def test_unity_only_member_is_not_a_compile_failure():
    member = "src/GameSource/Physics/PropManager/BrnPropDebugComponent.cpp"
    assert member in ledger.UNITY_ONLY_SOURCES
    failed_member = dict(_record(member, "c1", "blobM", []), compiled=False, errors=["C2065"])
    failed_other = dict(_record("src/other.cpp", "c1", "blobO", []), compiled=False, errors=["C2065"])
    unity = _record("src/unity.cpp", "c1", "blobU", [
        {"artist": "82100000", "status": "exact", "score": 100.0, "size": 40, "artist_size": 40}])
    s = ledger.build_summary(_universe(), [failed_member, unity], head="c1", generated_at="2026-11-19T01:00:00Z")
    objects = s["totals"]["objects"]
    assert (objects["sources"], objects["compiled"], objects["unity_only"]) == (2, 2, 1)
    text = ledger.render_markdown(s)
    assert "0 failed to compile" in text and "1 compiled only inside their unity" in text
    # An unlisted source that fails is still a compile failure.
    s = ledger.build_summary(_universe(), [failed_other, unity], head="c1", generated_at="2026-11-19T01:00:00Z")
    objects = s["totals"]["objects"]
    assert (objects["compiled"], objects["unity_only"]) == (1, 0)
    assert "1 failed to compile" in ledger.render_markdown(s)
    # A listed member that compiles on its own is counted once, normally.
    s = ledger.build_summary(_universe(), [_record(member, "c1", "blobM", []), unity], head="c1",
                             generated_at="2026-11-19T01:00:00Z")
    assert (s["totals"]["objects"]["compiled"], s["totals"]["objects"]["unity_only"]) == (2, 0)


def test_first_exact_survives_and_regressions_drop_out():
    row = {"artist": "82100000", "status": "exact", "score": 100.0, "size": 40, "artist_size": 40}
    exact = [_record("src/a.cpp", "c1", "blobA", [row])]
    first = ledger.build_summary(_universe(), exact, head="c1", generated_at="2026-11-18T00:00:00Z")
    again = ledger.build_summary(_universe(), exact, head="c2", previous=first, generated_at="2026-11-19T00:00:00Z")
    assert again["first_exact"]["82100000"] == ["c1", "2026-11-18T00:00:00Z"]
    broken = [_record("src/a.cpp", "c3", "blobA", [dict(row, status="nonmatching", score=90.0)])]
    after = ledger.build_summary(_universe(), broken, head="c3", previous=again)
    assert "82100000" not in after["first_exact"] and not after["recent"]


def test_summary_counts_overlapping_code_bytes_once():
    universe = {"functions": [
        ["82100000", 40, "A::f", "game", "World", "tuA"],
        ["82100010", 80, "A::g", "game", "World", "tuA"],
        ["82100020", 4, "B::h", "game", "World", "tuB"],
        ["82100050", 64, "memcpy", "sdk", "XDK/libcMT.lib", None],
        ["82100100", 12, "sub_82100100", "unnamed", "unnamed", None],
    ]}
    exact = [{"artist": address, "status": "exact", "score": 100.0, "size": size, "artist_size": size}
             for address, size in (("82100000", 40), ("82100010", 80))]
    summary = ledger.build_summary(universe, [_record("src/a.cpp", "c1", "blobA", exact)])
    assert summary["totals"]["all"] == {
        "functions": 5, "bytes": 156, "matched": 3, "matched_bytes": 144,
    }


def test_summary_requires_measurement_of_current_extent():
    address = "82100000"
    old = {"artist": address, "status": "exact", "score": 100.0, "size": 32, "artist_size": 32}
    current = dict(old, status="nonmatching", score=80.0, artist_size=40)
    outdated = _record("src/a.cpp", "c1", "blobA", [old])
    first = ledger.build_summary(_universe(), [outdated])
    row = first["functions"][0]
    assert row[3:7] == ["nonmatching", 0.0, 0, 1]
    assert first["totals"]["all"]["matched_bytes"] == 64  # the SDK body only
    assert address not in first["first_exact"]

    fresh = _record("src/b.cpp", "c2", "blobB", [current])
    measured = ledger.build_summary(_universe(), [outdated, fresh])
    assert measured["functions"][0][3:7] == ["nonmatching", 80.0, 1, 0]
    assert measured["totals"]["all"]["matched_bytes"] == 64

    exact = _record("src/b.cpp", "c2", "blobB", [dict(old, size=40, artist_size=40)])
    measured = ledger.build_summary(_universe(), [outdated, exact])
    assert measured["functions"][0][3:7] == ["exact", 100.0, 1, 0]
    assert measured["totals"]["all"]["matched_bytes"] == 104


def test_uncovered_extents_merge_overlaps_and_stay_inside_mapped_ranges():
    extents = [(0x10, 16), (0x14, 4), (0x1C, 12), (0x2A, 0), (0x32, 4), (0x3A, 12)]
    assert list(ledger.uncovered_extents(extents, [(0x12, 0x30), (0x34, 0x3F)])) == [
        (0x28, 0x30), (0x36, 0x3A),
    ]


def test_record_refresh_remeasures_after_comparison_inputs_change(monkeypatch, tmp_path):
    source, head = "src/a.cpp", "a" * 40
    obj = tmp_path / "a.obj"
    obj.write_bytes(b"cached object")
    index = {source: {"object": str(obj), "passed": True, "command": ["cl"], "includes": []}}
    record = _record(source, head, "same-blob", [])
    trace = []

    monkeypatch.setattr(bytematch, "need_tree", lambda _: tmp_path)
    monkeypatch.setattr(bytematch, "need_xdk", lambda _: tmp_path)
    monkeypatch.setattr(bytematch, "require_landable", lambda _: head)
    monkeypatch.setattr(bytematch, "clean_build_head", lambda _: head)
    monkeypatch.setattr(bytematch, "tree_entries", lambda *_: {source: ("blob", "same-blob")})
    monkeypatch.setattr(bytematch, "native_sources", lambda _: [source])
    monkeypatch.setattr(bytematch, "load_index", lambda _: index)
    monkeypatch.setattr(bytematch, "toolchain", lambda *_: record["toolchain"])
    monkeypatch.setattr(bytematch, "measure", lambda args: trace.append(("measure", args.sources)))
    monkeypatch.setattr(bytematch, "compile_sources", lambda _, __, sources, **kwargs: trace.append(("compile", sources)))
    monkeypatch.setattr(ledger, "load_records", lambda: [record])
    monkeypatch.setattr(ledger, "STATE", tmp_path / "state.json")

    inputs = {source: "same-blob"}
    bytematch.save_deps(tmp_path, {source: inputs})
    # A current preview alone does not prove the on-disk record current.
    bytematch.refresh(SimpleNamespace(record=True, jobs=1))
    assert trace == [("compile", [source]), ("measure", [source])]

    stamp = bytematch.object_stamp(index[source])
    index[source].update(build_commit=head, build_object=stamp, build_toolchain=record["toolchain"],
                         command=["cl", ledger.MATCH_ASSERT_LOCATIONS_FLAG])
    measurement = {"measure": "before", "record": bytematch.measurement_identity(record), "object": stamp}
    bytematch.save_deps(tmp_path, {source: measurement}, recorded=True)
    monkeypatch.setattr(bytematch, "measure_fingerprint", lambda: "after")
    trace.clear()
    bytematch.refresh(SimpleNamespace(record=True, jobs=1))
    assert trace == [("measure", [source])]

    bytematch.save_deps(tmp_path, {source: dict(measurement, measure="after")}, recorded=True)
    trace.clear()
    bytematch.refresh(SimpleNamespace(record=True, jobs=1))
    assert trace == []

    replacement = dict(record, functions=[{"artist": "82100000", "status": "exact"}])
    monkeypatch.setattr(ledger, "load_records", lambda: [replacement])
    bytematch.refresh(SimpleNamespace(record=True, jobs=1))
    assert trace == [("measure", [source])]

    obj.write_bytes(b"preview object of different size")
    trace.clear()
    bytematch.refresh(SimpleNamespace(record=True, jobs=1))
    assert trace == [("compile", [source]), ("measure", [source])]


def test_measure_cannot_record_an_object_from_changed_inputs(monkeypatch, tmp_path):
    import artist

    source, header = "src/a.cpp", "src/a.h"
    previous, head = "b" * 40, "a" * 40
    obj = tmp_path / "a.obj"
    obj.write_bytes(b"cached object")
    entry = {"object": str(obj), "passed": True, "command": ["cl", ledger.MATCH_ASSERT_LOCATIONS_FLAG],
             "includes": [header],
             "build_commit": previous, "build_toolchain": "xdk"}
    entry["build_object"] = bytematch.object_stamp(entry)
    monkeypatch.setattr(bytematch, "need_tree", lambda _: tmp_path)
    monkeypatch.setattr(bytematch, "need_xdk", lambda _: tmp_path)
    monkeypatch.setattr(bytematch, "require_landable", lambda _: head)
    monkeypatch.setattr(bytematch, "load_index", lambda _: {source: entry})
    monkeypatch.setattr(bytematch, "toolchain", lambda *_: "xdk")
    monkeypatch.setattr(bytematch, "tree_entries", lambda _, commit="HEAD": {
        source: ("blob", "unchanged-source"), header: ("blob", "older" if commit == previous else "newer"),
    })
    monkeypatch.setattr(artist, "Artist", lambda: object())
    monkeypatch.setattr(bytematch, "measure_object", lambda *_: [])
    written = []
    monkeypatch.setattr(ledger, "write_record", written.append)
    args = SimpleNamespace(record=True, all=False, sources=[source], compile=False, no_compile=True, jobs=1, verbose=False)
    with pytest.raises(SystemExit, match="not verified for this commit"):
        bytematch.measure(args)
    assert written == []

    monkeypatch.setattr(bytematch, "clean_build_head", lambda _: head)
    monkeypatch.setattr(bytematch, "tree_entries", lambda *_: {
        source: ("blob", "unchanged-source"), header: ("blob", "same-header"),
    })
    command = entry["command"]
    entry["command"] = ["cl"]
    with pytest.raises(SystemExit, match="not verified for this commit"):
        bytematch.measure(args)
    assert written == []
    entry["command"] = command
    bytematch.measure(args)
    assert len(written) == 1 and written[0]["commit"] == head


def test_reuse_verified_cache_across_worktrees(tmp_path, monkeypatch):
    source, header = "src/input.cpp", "src/input.h"
    local, donor, xdk = (tmp_path / d for d in ("local", "donor", "sdk"))
    head, prior = "a" * 40, "b" * 40
    inputs = {source: ("blob", "source"), header: ("blob", "header"),
              "tools/build_x360.py": ("blob", "builder")}
    current = BuildInputs(inputs)
    old = dict(inputs)
    monkeypatch.setattr(bytematch, "tree_entries", lambda tree, rev: old if rev == prior else inputs)
    monkeypatch.setattr(bytematch, "compiler_version", lambda xdk: "test")
    obj = bytematch.cache_dir(donor) / "objects" / "input.obj"
    obj.parent.mkdir(parents=True)
    obj.write_bytes(b"compiled")
    cmd = ["cl", "/I" + str(donor / "src"), "/showIncludes", ledger.MATCH_ASSERT_LOCATIONS_FLAG, source]
    entry = dict(object=str(obj), passed=True, command=cmd, includes=[header], build_commit=prior,
                 build_toolchain=bytematch.toolchain(cmd, donor, xdk))
    entry["build_object"] = bytematch.object_stamp(entry)
    bytematch.save_index(donor, {source: entry})
    def reuse():
        return bytematch.reuse_verified(local, donor, xdk, head, current, [source])

    reused = reuse()
    assert reused[source]["command"] == cmd
    assert bytematch.entry_toolchain(reused[source], local, xdk) == entry["build_toolchain"]
    assert not list(bytematch.unverified_objects(local, xdk, head, current, reused, [source]))
    assert bytematch.load_index(donor) == {source: entry}
    old[header] = ("blob", "earlier")
    assert not reuse()
    old.update(inputs)
    old["tools/build_x360.py"] = ("blob", "changed")
    assert not reuse()
    old.update(inputs)
    entry["includes"].append("build/generated.inc")
    bytematch.save_index(donor, {source: entry})
    assert not reuse()
    entry["includes"].pop()
    bytematch.save_index(donor, {source: entry})
    obj.write_bytes(b"now dirty")
    assert not reuse()
    assert list(bytematch.unverified_objects(local, xdk, head, current, reused, [source])) == [source]
    del entry["build_commit"]
    entry["build_object"] = bytematch.object_stamp(entry)
    bytematch.save_index(donor, {source: entry})
    assert not reuse()


def test_record_round_trip_and_path_check(tmp_path):
    record = _record("src/Game/X.cpp", "c1", "b1", [{"symbol": "s", "name": "X::f", "artist": "82100000", "status": "exact", "score": 100.0}])
    path = ledger.write_record(record, tmp_path)
    assert path == tmp_path / "src/Game/X.cpp.json"
    text = path.read_text(encoding="utf-8")
    assert text.count("\n") == 12 and json.loads(text) == record     # 7 fields, 1 function, 4 frame lines
    assert ledger.load_records(tmp_path) == [record]
    moved = tmp_path / "src/Other.cpp.json"
    moved.write_text(text, encoding="utf-8")
    try:
        ledger.load_records(tmp_path)
    except ValueError as exc:
        assert "its path says" in str(exc)
    else:
        raise AssertionError("a record filed under the wrong path was accepted")


def test_remeasuring_an_unchanged_object_keeps_its_record(tmp_path):
    row = {"symbol": "s", "name": "X::f", "artist": "82100000", "status": "nonmatching", "score": 90.0}
    first = dict(_record("src/Game/X.cpp", "c1", "b1", [row]), measured="2026-11-19T20:00:00Z")
    path = ledger.write_record(first, tmp_path)
    ledger.write_record(dict(first, commit="c2", measured="2026-11-19T21:00:00Z"), tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == first
    changed_blob = dict(first, commit="c3", blob="b2", measured="2026-11-19T22:00:00Z")
    ledger.write_record(changed_blob, tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == changed_blob
    ledger.write_record(dict(changed_blob, measured="2026-11-19T23:00:00Z",
                             functions=[dict(row, status="exact", score=100.0)]), tmp_path)
    after = json.loads(path.read_text(encoding="utf-8"))
    assert after["measured"] == "2026-11-19T23:00:00Z" and after["functions"][0]["status"] == "exact"


def test_universe_round_trip(tmp_path):
    path = tmp_path / "u.json.gz"
    ledger.write_universe(_universe(), path)
    assert ledger.load_universe(path) == _universe()
    first = path.read_bytes()
    ledger.write_universe(_universe(), path)
    assert path.read_bytes() == first          # deterministic: no gzip timestamp churn


GCM = "C:/WINDOWS/TEMP/DBSWORK/a/C:/usr/local/cell//target/ppu/include/cell/gcm/gcm_implementation_sub.h"
ALTIVEC = "C:/WINDOWS/TEMP/DBSWORK/a/c:/usr/local/cell/host-win32/ppu/bin/../lib/gcc/ppu-lv2/4.0.2/include/altivec.h"
INTRINSICS = "C:/WINDOWS/TEMP/DBSWORK/a/C:/usr/local/cell//target/ppu/include/ppu_intrinsics_gcc.h"
TU_KEYS = ["GameSource/Network/Utilities/BrnNetworkRounder.cpp",
           "GameSource/Unity/../Graphics/PostFx/BrnPostFxBloom.cpp",
           "GameSource/Unity/../World/AI/BrnAIUtils.cpp",
           "class:BrnTrigger::BoxRegion", GCM, ALTIVEC, INTRINSICS]


def test_toolchain_paths_are_not_game_files():
    for path in (GCM, ALTIVEC, INTRINSICS, "/usr/local/cell/target/ppu/include/altivec.h", "c:/sdk/x.h"):
        assert bytematch.is_toolchain_path(path), path
    for path in ("GameSource/Unity/../Graphics/PostFx/BrnPostFxBloom.cpp", "class:BrnAI::AIModule",
                 "vendor:zlib", "module:apt/aptcore", "SDKs/EATech/include/rw/math/fpu/scalar.h", None):
        assert not bytematch.is_toolchain_path(path), path


def test_real_tu_keeps_a_game_tu():
    # Only a toolchain TU is replaced: game, class and vendor TUs are the ledger's own.
    for tu in ("GameSource/Network/Utilities/BrnNetworkRounder.cpp", "class:BrnTrigger::BoxRegion", None):
        assert bytematch.real_tu(tu, decfigs={"home_file": "Elsewhere.cpp"}, native=["src/Other.cpp"],
                                 tu_keys=TU_KEYS) == tu


def test_real_tu_takes_the_decfigs_home_file():
    # BrnNetwork::NetworkRounder::RoundFloatToAccuracy @0x8258B090: its first line entry is an
    # inlined ppu_intrinsics_gcc.h fsel idiom; DecFIGS's home file is its real source.
    decfigs = {"home_file": "GameSource/Network/Utilities/BrnNetworkRounder.cpp",
               "inlined_files": [INTRINSICS, "SDKs/EATech/include/rw/math/fpu/scalar.h"]}
    assert bytematch.real_tu(INTRINSICS, decfigs=decfigs, native=[], tu_keys=TU_KEYS) == \
        "GameSource/Network/Utilities/BrnNetworkRounder.cpp"


def test_real_tu_skips_an_inlined_sdk_header_for_the_game_file_it_inlines_into():
    # BrnAI::FindUnsignedAngleBetween2DVectors @0x82766B20: DecFIGS's entry file is itself an
    # inlined EATech math header; the one game .cpp among its spans is the definition.
    decfigs = {"home_file": "SDKs/EATech/include/rw/math/vpu/detail/vector2_operation_inline.h",
               "inlined_files": [ALTIVEC, "GameSource/Unity/../World/AI/BrnAIUtils.cpp",
                                 "SDKs/EATech/include/rw/math/vpu/detail/vec_float_type_inline.h"]}
    assert bytematch.real_tu(ALTIVEC, decfigs=decfigs, native=["src/GameSource/Unity/BrnWorldAIUnity.cpp"],
                             tu_keys=TU_KEYS) == "GameSource/Unity/../World/AI/BrnAIUtils.cpp"


def test_real_tu_falls_back_to_the_native_source_in_the_ledger_spelling():
    # DecFIGS names only a header and no game .cpp: the native source that defines the function
    # decides, unity files aside, spelled like the ledger's existing TU for that file.
    decfigs = {"home_file": "GameSource/Graphics/PostFx/BrnPostFxBloom.h", "inlined_files": [GCM]}
    native = ["src/GameSource/Unity/BrnGraphicsUnity.cpp", "src/GameSource/Graphics/PostFx/BrnPostFxBloom.cpp"]
    assert bytematch.real_tu(GCM, decfigs=decfigs, native=native, tu_keys=TU_KEYS) == \
        "GameSource/Unity/../Graphics/PostFx/BrnPostFxBloom.cpp"
    # a native file the ledger has no TU for keeps its own path, without the tree's src/ prefix
    assert bytematch.real_tu(GCM, decfigs=None, native=["src/SharedClasses/Trigger/BrnRegion.cpp"],
                             tu_keys=TU_KEYS) == "SharedClasses/Trigger/BrnRegion.cpp"


def test_real_tu_keeps_a_game_header_when_nothing_else_names_the_function():
    decfigs = {"home_file": "SharedClasses/Trigger/BrnRegion.h", "inlined_files": [ALTIVEC]}
    assert bytematch.real_tu(ALTIVEC, decfigs=decfigs, native=[], tu_keys=TU_KEYS) == "SharedClasses/Trigger/BrnRegion.h"
    # and no evidence at all leaves the function unassigned, never under a toolchain path
    assert bytematch.real_tu(ALTIVEC, decfigs=None, native=[], tu_keys=TU_KEYS) is None


def test_untyped_entry_points_run_to_the_next_symbol():
    # one code section holding two assembly entry points (type 0), like libcMT's crtgpr.obj
    words = [0xF9C1FF68, 0xF9E1FF70, 0x4E800020]
    code = struct.pack(">3I", *words)
    syms = [("__sv_14", 0), ("__sv_15", 4)]   # short names: they live inline in the 8-byte field
    head = struct.pack("<HHIIIHH", coff.MACHINE_PPCBE, 1, 0, 20 + 40 + len(code), len(syms), 0, 0)
    sect = b".text\0\0\0" + struct.pack("<IIIIIIHHI", 0, 0, len(code), 60, 0, 0, 0, 0, coff.SCN_CNT_CODE | 0x60000000)
    symtab = b"".join(n.encode().ljust(8, b"\0") + struct.pack("<IhHBB", v, 1, 0, coff.CLASS_EXTERNAL, 0) for n, v in syms)
    obj = coff.ObjectFile(head + sect + code + symtab + struct.pack("<I", 4))
    assert obj.functions() == []
    entries = {f.symbol: f.code for f in obj.entry_points()}
    assert entries == {"__sv_14": code[:4], "__sv_15": code[4:]}


def test_import_stub_shapes():
    import sdk
    # li r3,<module index>; li r4,<ordinal>: ARTIST's XGetLaunchData is module 0, ordinal 424
    assert sdk.import_stub([0x38600000, 0x388001A8, 0x7D6903A6, 0x4E800420]) == (424, 0)
    assert sdk.import_stub([0x38600001, 0x388000A4, 0x7D6903A6, 0x4E800420]) == (0xA4, 1)
    assert sdk.import_stub([0x3D608200, 0x816B1234, 0x7D6903A6, 0x4E800420]) == (-1, -1)
    assert sdk.import_stub([0x38600000, 0x38800000, 0x7D6903A6, BLR]) is None


def test_sdk_provider_accepts_only_attested_folded_names(monkeypatch, tmp_path):
    import sdk

    target, unrelated = 0x82100100, 0x82100200
    art = FakeArtist([(target, "Canonical", [BLR]), (unrelated, "Unrelated", [BLR])])
    art.folded_names[target] = {"Alias"}
    obj = coff.ObjectFile(make_object([("Alias", [BLR], []), ("Canonical", [BLR], [])]))
    alias, canonical = obj.functions()

    monkeypatch.setattr(sdk, "library_functions", lambda _: [("a.lib", "alias.obj", obj, alias, False)])
    providers = sdk.identify(art, tmp_path, log=lambda _: None)
    assert set(providers) == {target}
    assert providers[target]["symbol"] == "Alias"

    monkeypatch.setattr(sdk, "library_functions", lambda _: [
        ("a.lib", "alias.obj", obj, alias, False), ("b.lib", "canonical.obj", obj, canonical, False),
    ])
    providers = sdk.identify(art, tmp_path, log=lambda _: None)
    assert set(providers) == {target}
    assert providers[target]["symbol"] == "Canonical"


def test_ida_sizes_drop_trailing_padding():
    address = 0x82100000
    art = FakeArtist([(address, "F", [0x38600000, BLR, 0x00000000])])
    assert art.size(address) == (8, "ida")
    pdata_sized = FakeArtist([(address, "G", [0x38600000, BLR, 0x00000000])])
    pdata_sized._extents = {address: 12}
    assert pdata_sized.size(address) == (12, "pdata")


def test_attested_native_exception_scope_requires_matching_metadata(monkeypatch):
    begin, funclet, handler = 0x821F1008, 0x821F1010, 0x821F1100
    table = artist.RDATA_START
    flags = 0xC0000206, 0x40000100
    pdata = struct.pack(">4I", begin, flags[0], funclet, flags[1])
    monkeypatch.setattr(artist, "PDATA_END", PDATA_START + len(pdata))
    predecessor = begin - 20
    proof = {"symbol": "Scoped", "native_symbol": "Scoped", "primary_size": 8,
             "funclets": {f"0x{funclet:08X}": 4},
             "preceding_leaf": {"address": f"0x{predecessor:08X}", "symbol": "GetPriority", "size": 8}}
    code = struct.pack(">3I", 0x38600001, BLR, BLR)
    image = {
        PDATA_START: pdata,
        begin - 8: struct.pack(">II", handler, table),
        predecessor: struct.pack(">3I", 0x38600000, BLR, 0),
        begin: code,
        table: struct.pack(">I", 1),
        table + 4: struct.pack(">4I", begin, begin + 4, funclet, begin + 4),
    }
    pack = {f"0x{begin:08X}": {"name": "Scoped", "n": 2, "native_exception": proof},
            f"0x{handler:08X}": {"name": "__C_specific_handler", "n": 1},
            f"0x{predecessor:08X}": {"name": "GetPriority", "n": 5}}
    art = Artist(pack=pack, read=lambda addr, size: image[addr][:size])
    art.include_unlisted_unwind_functions()
    assert art.size(begin) == (12, "native_exception") and funclet not in art.names
    assert art.size(predecessor) == (8, "native_leaf")
    before = image[predecessor]
    broken = dict(image)
    broken[predecessor] = before[:-4] + struct.pack(">I", 0x38600001)
    with pytest.raises(ValueError, match="invalid preceding leaf tail"):
        Artist(pack=pack, read=lambda addr, size: broken[addr][:size])
    broken[predecessor] = struct.pack(">I", 0x4800000C) + before[4:]
    with pytest.raises(ValueError, match="branch into its prefix"):
        Artist(pack=pack, read=lambda addr, size: broken[addr][:size])

    handler_symbol, table_symbol, owner = 1, 2, 3
    obj = SimpleNamespace(sections={}, symbols={
        handler_symbol: coff.Symbol(handler_symbol, "__C_specific_handler", 0, 0, 0, coff.CLASS_EXTERNAL),
        table_symbol: coff.Symbol(table_symbol, ".xdata", 0, 3, 0, coff.CLASS_STATIC),
        owner: coff.Symbol(owner, "Scoped", 8, 1, 0x20, coff.CLASS_EXTERNAL),
    })
    fn = coff.Function("Scoped", code, [], 1, 8, False)
    obj.sections[1] = coff.Section(1, ".text", bytes(8) + code, 0, [
        coff.Reloc(0, handler_symbol, coff.REL_ADDR32), coff.Reloc(4, table_symbol, coff.REL_ADDR32)])
    obj.sections[2] = coff.Section(2, ".pdata", struct.pack(">4I", 0, flags[0], 8, flags[1]), 0, [
        coff.Reloc(0, owner, coff.REL_ADDR32), coff.Reloc(8, owner, coff.REL_ADDR32)])
    xdata = struct.pack(">5I", 1, 0, 4, 8, 4)
    obj.sections[3] = coff.Section(3, ".xdata", xdata, 0, [
        coff.Reloc(offset, owner, coff.REL_ADDR32) for offset in range(4, 20, 4)])
    assert compare(fn, obj, art, begin, 12).status == "exact"
    obj.sections[3].data = xdata[:16] + bytes(4)
    result = compare(fn, obj, art, begin, 12)
    assert result.status == "nonmatching" and result.row()["exception_scope_wrong"]
    obj.sections[3].data = xdata
    obj.sections[2].relocs.pop()
    assert compare(fn, obj, art, begin, 12).status == "nonmatching"


def test_function_copy_pairs_only_with_the_unit_that_emitted_it(monkeypatch):
    # An inline virtual linked twice: the GUI unit's copy stands first, so without the row every object pairs
    # with it and the library's own copy stays unpaired.
    gui, library, slot = 0x82100000, 0x82200000, artist.RDATA_START + 8
    source = "src/Gui/GuiUnity.cpp"
    proof = {"symbol": "DeleteThis", "tu": source, "vtable_slots": [f"0x{slot:08X}"]}
    image = {gui: struct.pack(">I", BLR), library: struct.pack(">I", BLR), slot: struct.pack(">I", gui)}

    def build(**extra):
        pack = {f"0x{gui:08X}": {"name": "DeleteThis", "n": 1, **extra},
                f"0x{library:08X}": {"name": "DeleteThis", "n": 1}}
        art = Artist(pack=pack, read=lambda addr, size: image[addr][:size])
        art._extents = art._exception_extents = {}
        return art

    obj = coff.ObjectFile(make_object([("DeleteThis", [BLR], [])]))
    monkeypatch.setattr(coff, "read_object", lambda path: obj)
    paired = lambda art, path: bytematch.measure_object(path, art)[0]["artist"]
    assert paired(build(), "apt-00000000.obj") == f"{gui:08X}"
    art = build(copy=proof)
    assert paired(art, "apt-00000000.obj") == f"{library:08X}"
    assert paired(art, art.local_objects[gui]) == f"{gui:08X}"
    image[slot] = struct.pack(">I", library)
    with pytest.raises(ValueError, match="no matching vtable witness"):
        build(copy=proof)


def test_attested_cxx_funclets_count_with_their_parent(monkeypatch, tmp_path):
    # `new ("name") T()` leaves a funclet that calls the matching operator delete. The compiler names it
    # `__unwind$3305`, another number in every compile, so only the parent's FuncInfo can identify it.
    begin, funclet, handler = 0x821F1008, 0x821F1010, 0x821F1100
    info, unwind_map, ip_map = (artist.RDATA_START + at for at in (0, 0x40, 0x60))
    flags = 0xC0000206, 0x40000100
    pdata = struct.pack(">4I", begin, flags[0], funclet, flags[1])
    monkeypatch.setattr(artist, "PDATA_END", PDATA_START + len(pdata))
    proof = {"symbol": "Scoped", "native_symbol": "Scoped", "handler": "__CxxFrameHandler", "primary_size": 8,
             "funclets": {f"0x{funclet:08X}": 4}}
    code = struct.pack(">3I", 0x38600001, BLR, BLR)
    image = {PDATA_START: pdata, begin - 8: struct.pack(">II", handler, info), begin: code,
             info: struct.pack(">9I", 0x19930522, 1, unwind_map, 0, 0, 1, ip_map, 0, 1),
             unwind_map: struct.pack(">2I", 0xFFFFFFFF, funclet), ip_map: struct.pack(">2I", begin + 4, 0)}
    pack = {f"0x{begin:08X}": {"name": "Scoped", "n": 2, "native_exception": proof},
            f"0x{handler:08X}": {"name": "__CxxFrameHandler", "n": 1}}
    art = Artist(pack=pack, read=lambda addr, size: image[addr][:size])
    assert art.size(begin) == (12, "native_exception") and funclet not in art.names
    broken = image | {unwind_map: struct.pack(">2I", 0xFFFFFFFF, begin + 4)}
    with pytest.raises(ValueError, match="incompatible C\\+\\+ unwind targets"):
        Artist(pack=pack, read=lambda addr, size: broken[addr][:size])

    ext, static = coff.CLASS_EXTERNAL, coff.CLASS_STATIC
    obj = coff.ObjectFile.__new__(coff.ObjectFile)
    obj.symbols = {1: coff.Symbol(1, "__CxxFrameHandler", 0, 0, 0, ext), 2: coff.Symbol(2, "$T1", 0, 3, 0, static),
                   3: coff.Symbol(3, "Scoped", 8, 1, 0x20, ext), 4: coff.Symbol(4, "__unwind$3305", 16, 1, 0x20, static)}
    addr32 = coff.REL_ADDR32
    xdata = (struct.pack(">9I", 0x19930522, 1, 36, 0, 0, 1, 44, 0, 1) + struct.pack(">4I", 0xFFFFFFFF, 0, 4, 0))
    obj.sections = {
        1: coff.Section(1, ".text", bytes(8) + code, 0x20, [coff.Reloc(0, 1, addr32), coff.Reloc(4, 2, addr32)]),
        2: coff.Section(2, ".pdata", struct.pack(">4I", 0, flags[0], 0, flags[1]), 0,
                        [coff.Reloc(0, 3, addr32), coff.Reloc(8, 4, addr32)]),
        3: coff.Section(3, ".rdata", xdata, 0, [coff.Reloc(8, 2, addr32), coff.Reloc(24, 2, addr32),
                                                coff.Reloc(40, 4, addr32), coff.Reloc(44, 3, addr32)])}
    monkeypatch.setattr(coff, "read_object", lambda path: obj)
    row = next(r for r in bytematch.measure_object("x.obj", art) if r["name"] == "Scoped")
    assert row["status"] == "exact" and row["size"] == 12
    obj.sections[3].data = xdata[:-4] + struct.pack(">I", 1)        # another state at the same address
    row = next(r for r in bytematch.measure_object("x.obj", art) if r["name"] == "Scoped")
    assert row["status"] == "nonmatching"


def test_sdk_body_with_funclets_binds_to_its_whole_unwind_chain(monkeypatch):
    # IDA's export can stop inside the primary body (`_callthreadstartex`: 56 of 84 bytes); the unwind records
    # decide where it ends. An entry point has no caller (`mainCRTStartup`): its own C scope table names the funclet.
    begin, funclet, caller, handler = 0x821F1008, 0x821F1014, 0x821F1100, 0x821F1200
    table, flags = artist.RDATA_START, (0xC0000300, 0x40000100)
    proof = {"symbol": "Whole", "exported_name": "Whole", "previous_size": 8, "size": 16, "lib": "sdk.lib",
             "member": "whole.obj", "archive_symbol": "Whole",
             "fragments": [{"address": f"0x{funclet:08X}", "size": 4, "archive_symbol": "$LN1"}],
             "archive_unwind_records": [{"offset": 0, "flags": f"0x{flags[0]:08X}"},
                                        {"offset": 12, "flags": f"0x{flags[1]:08X}"}]}
    called = {"caller": f"0x{caller:08X}", "call_site": f"0x{caller:08X}"}
    words = {begin - 8: [handler, table, 0x38600001, 0x38600002, BLR, BLR], caller: [bl_to(caller, begin), BLR],
             handler: [BLR], table: [1, begin, begin + 4, funclet, 0]}
    pdata = [begin, flags[0], funclet, flags[1]]
    monkeypatch.setattr(artist, "PDATA_END", PDATA_START + 4 * len(pdata))

    def build(witness, records=pdata, **changed):
        memory = {at + 4 * i: word for at, row in {**words, PDATA_START: records}.items() for i, word in enumerate(row)}
        memory.update({int(at, 16): word for at, word in changed.items()})
        pack = {f"0x{begin:08X}": {"name": "Whole", "n": 2, "sdk_leaf": {**proof, **witness}},
                f"0x{funclet:08X}": {"name": f"sub_{funclet:08X}", "n": 1},
                f"0x{caller:08X}": {"name": "Caller", "n": 2}, f"0x{handler:08X}": {"name": "__C_specific_handler", "n": 1}}
        return Artist(pack=pack, read=lambda at, size: b"".join(struct.pack(">I", memory.get(a, 0))
                                                                for a in range(at, at + size, 4)))

    for witness in (called, {"scope_table": True}):
        art = build(witness)
        assert art.size(begin) == (16, "sdk_leaf") and funclet not in art.names
        for records in ([begin, flags[0], funclet, 0x40000104], [begin, 0xC0000200, funclet, flags[1]],
                        [begin, flags[0], begin + 8, flags[1]]):
            with pytest.raises(ValueError, match="no matching archive unwind tail|Invalid or overlapping"):
                build(witness, records)
    with pytest.raises(ValueError, match="incompatible C scope targets"):
        build({"scope_table": True}, **{f"{table + 12:X}": begin + 8})
    with pytest.raises(ValueError, match="no matching branch"):
        build(called, **{f"{caller:X}": bl_to(caller, begin + 4)})
    shorter = [{"offset": 0, "flags": "0xC0000100"}, {"offset": 4, "flags": "0x40000300"}]
    with pytest.raises(ValueError, match="no matching archive unwind tail|Invalid or overlapping"):  # a primary that ends before the export does
        build({**called, "archive_unwind_records": shorter}, [begin, 0xC0000100, begin + 4, 0x40000300])


def test_changed_folds_ask_for_a_new_sdk_identification(monkeypatch, tmp_path):
    aliases = tmp_path / "progress/source_aliases.json"
    aliases.parent.mkdir()
    head = {"folded_functions": {"0x821F1000": {"aliases": ["A"]}}, "functions": {}}
    monkeypatch.setattr(bytematch, "REPO", tmp_path)
    monkeypatch.setattr(bytematch, "git", lambda *_: json.dumps(head))
    aliases.write_text(json.dumps({**head, "functions": {"Renamed": {}}}), encoding="utf-8")
    assert not bytematch.folds_changed()
    aliases.write_text(json.dumps({**head, "folded_functions": {"0x821F1000": {"aliases": ["A", "B"]}}}), encoding="utf-8")
    assert bytematch.folds_changed()


def _code_address_load(target, name):
    hi, lo = (target + 0x8000) >> 16, target & 0xFFFF
    artist_words = [0x3D600000 | hi, 0x388B0000 | lo, BLR]   # lis r11,@ha ; addi r4,r11,@l ; blr
    ours = [0x3D600000, 0x388B0000, BLR]
    relocs = [(0, name, coff.REL_REFHI), (0, name, coff.REL_PAIR), (4, name, coff.REL_REFLO)]
    return artist_words, ours, relocs


def test_function_address_loaded_as_data_is_checked_by_name():
    # A callback or a function-pointer argument: `lis/addi` of a code address. The words match
    # whatever function the relocation names, so the name must be checked like a call target.
    address, callee = 0x82200000, 0x82200100
    words, ours, relocs = _code_address_load(callee, "Callback")
    obj = coff.ObjectFile(make_object([("F", ours, relocs)]))
    good = FakeArtist([(address, "F", words), (callee, "Callback", [BLR])])
    result = compare(obj.functions()[0], obj, good, address, 12)
    assert result.status == "exact" and result.data_checked == 1 and result.code_refs_checked == 1
    assert not result.data_unchecked
    bad = FakeArtist([(address, "F", words), (callee, "OtherCallback", [BLR])])
    result = compare(obj.functions()[0], obj, bad, address, 12)
    assert result.status == "nonmatching"
    assert result.data_wrong == [{"at": 4, "symbol": "Callback", "ours": "Callback", "artist": "OtherCallback"}]


def test_unnamed_function_address_loaded_as_data_stays_unchecked():
    address, callee = 0x82200000, 0x82200100
    words, ours, relocs = _code_address_load(callee, "Callback")
    obj = coff.ObjectFile(make_object([("F", ours, relocs)]))
    art = FakeArtist([(address, "F", words), (callee, "sub_82200100", [BLR])])
    result = compare(obj.functions()[0], obj, art, address, 12)
    assert result.status == "exact" and result.data_unchecked == 1 and not result.code_refs_checked


def test_data_address_outside_code_stays_unchecked():
    # A global in .data: not a function, so the name check does not apply (still masked).
    address, slot = 0x82200000, 0x82F00010
    words, ours, relocs = _code_address_load(slot, "?gpGlobal@@3PAHA")
    obj = coff.ObjectFile(make_object([("F", ours, relocs)]))
    art = FakeArtist([(address, "F", words)])
    result = compare(obj.functions()[0], obj, art, address, 12)
    assert result.status == "exact" and result.data_unchecked == 1 and not result.code_refs_checked


# ---- crt lane, round 1: XDK library functions the scan did not recognise (2026-12-10) ----------------

def test_ida_size_drops_the_exception_header_of_the_next_function():
    # ARTIST's CRT leaves (toupper, clearerr, _unlock, ...) are followed by a function with a scope
    # table. The XDK puts that function's two-word header (handler, table) right before it, and the
    # export's extent swallows it, so the library body (without the header) never matched in size.
    leaf, following, handler = 0x82100000, 0x82100014, 0x82100100

    def build(handler_name="__C_specific_handler", last=BLR, framed=True):
        art = FakeArtist([(leaf, "Leaf", [0x38600000, last, 0, handler, artist.RDATA_START]),
                          (following, "Framed", [0x7D8802A6, BLR]),
                          (handler, handler_name, [BLR])])
        art._exception_extents = {following: 8} if framed else {}
        return art

    assert build().size(leaf) == (8, "ida")
    assert build(last=0x48000010).size(leaf) == (8, "ida")           # a tail branch ends a body too
    assert build("__CxxFrameHandler").size(leaf) == (8, "ida")
    assert build("SomethingElse").size(leaf) == (20, "ida")           # the first word is not a handler
    assert build(framed=False).size(leaf) == (20, "ida")              # the next function has no handler record
    assert build(last=0x38600001).size(leaf) == (20, "ida")           # the body does not end where the header begins


def _labeled_object(words, symbols, unwind=()):
    """One code section holding `words`, with symbols [(name, byte offset, is_function)] and, when
    `unwind` ([(symbol name, addend, flags)]) is given, a .pdata section relocated against them."""
    code = struct.pack(">%dI" % len(words), *words)
    names = [name for name, _, _ in symbols]
    strtab, symtab = b"", b""
    for name, offset, is_function in symbols:
        raw = name.encode()
        if len(raw) <= 8:
            field = raw.ljust(8, b"\0")
        else:
            field = struct.pack("<II", 0, 4 + len(strtab))
            strtab += raw + b"\0"
        symtab += field + struct.pack("<IhHBB", offset, 1, 0x20 if is_function else 0, coff.CLASS_EXTERNAL, 0)
    pdata = b"".join(struct.pack(">II", addend, flags) for _, addend, flags in unwind)
    relocs = b"".join(struct.pack("<IIH", 8 * i, names.index(name), coff.REL_ADDR32)
                      for i, (name, _, _) in enumerate(unwind))
    nsec = 2 if unwind else 1
    code_at = 20 + 40 * nsec
    pdata_at = code_at + len(code)
    reloc_at = pdata_at + len(pdata)
    sections = b".text\0\0\0" + struct.pack("<IIIIIIHHI", 0, 0, len(code), code_at, 0, 0, 0, 0,
                                           coff.SCN_CNT_CODE | 0x60000000)
    if unwind:
        sections += b".pdata\0\0" + struct.pack("<IIIIIIHHI", 0, 0, len(pdata), pdata_at, reloc_at, 0,
                                               len(unwind), 0, 0x40000040)
    symptr = reloc_at + len(relocs)
    head = struct.pack("<HHIIIHH", coff.MACHINE_PPCBE, nsec, 0, symptr, len(symbols), 0, 0)
    return head + sections + code + pdata + relocs + symtab + struct.pack("<I", 4 + len(strtab)) + strtab


def _scan(monkeypatch, tmp_path, art, obj, members):
    monkeypatch.setattr(sdk, "library_functions", lambda *_, **__: [
        ("a.lib", "m.obj", obj, fn, entry) for fn, entry in members])
    return sdk.identify(art, tmp_path, log=lambda _: None)


def test_identify_cuts_a_library_function_at_its_primary_unwind_record(monkeypatch, tmp_path):
    # mainCRTStartup: the archive function runs on into its 36-byte funclet (a second unwind record),
    # while ARTIST exports the primary body alone. The library's own record gives the length.
    address = 0x82100000
    primary = [0x38600001, 0x38800002, 0x38A00003, BLR]
    funclet = [0x38600009, BLR]
    flags = (3 << 30) | (len(primary) << 8)
    obj = coff.ObjectFile(_labeled_object(primary + funclet, [("Main", 0, True)], unwind=[("Main", 0, flags)]))
    fn, = obj.functions()
    assert len(fn.code) == 4 * len(primary + funclet)
    providers = _scan(monkeypatch, tmp_path, FakeArtist([(address, "Main", primary)]), obj, [(fn, False)])
    assert providers[address]["symbol"] == "Main"
    # the names must still agree, and the bytes must still be the library's
    assert not _scan(monkeypatch, tmp_path, FakeArtist([(address, "Other", primary)]), obj, [(fn, False)])
    changed = [primary[0] + 1, *primary[1:]]
    assert not _scan(monkeypatch, tmp_path, FakeArtist([(address, "Main", changed)]), obj, [(fn, False)])
    # no unwind record: the whole function is the only extent
    plain = coff.ObjectFile(_labeled_object(primary + funclet, [("Main", 0, True)]))
    assert not _scan(monkeypatch, tmp_path, FakeArtist([(address, "Main", primary)]), plain,
                     [(plain.functions()[0], False)])


def test_identify_cuts_a_library_function_at_a_label_artist_names(monkeypatch, tmp_path):
    # _NLG_Notify ends where the entry label __NLG_Dispatch begins; ARTIST exports both. The cut counts
    # only where ARTIST names the function that follows it like the label (so a stray body match cannot cut).
    address = 0x82100000
    words = [0x38600001, 0x38800002, BLR]
    obj = coff.ObjectFile(_labeled_object(words, [("Notify", 0, True), ("Dispatch", 8, False)]))
    notify, = obj.functions()
    dispatch, = obj.entry_points()
    assert len(notify.code) == 12 and len(dispatch.code) == 4
    members = [(notify, False), (dispatch, True)]
    both = FakeArtist([(address, "Notify", words[:2]), (address + 8, "Dispatch", words[2:])])
    providers = _scan(monkeypatch, tmp_path, both, obj, members)
    assert set(providers) == {address, address + 8}
    other = FakeArtist([(address, "Notify", words[:2]), (address + 8, "Other", words[2:])])
    assert address not in _scan(monkeypatch, tmp_path, other, obj, members)
    unnamed = FakeArtist([(address, "Notify", words[:2]), (address + 8, "sub_82100008", words[2:])])
    assert address not in _scan(monkeypatch, tmp_path, unnamed, obj, members)


def test_identify_cuts_an_entry_point_at_a_later_label(monkeypatch, tmp_path):
    # __restvmx_14 spans the restores of v14..v31 before the label __restvmx_64; an entry point runs
    # to the next label in the archive, so its own extent is shorter than ARTIST's row.
    address = 0x82100000
    words = [0x38600001, 0x38800002, 0x38A00003, 0x38C00004, BLR]
    obj = coff.ObjectFile(_labeled_object(words, [("Rest_14", 0, False), ("Rest_15", 4, False),
                                                  ("Rest_64", 12, False)]))
    entries = {fn.symbol: fn for fn in obj.entry_points()}
    art = FakeArtist([(address, "Rest_14", words[:3]), (address + 12, "Rest_64", words[3:])])
    providers = _scan(monkeypatch, tmp_path, art, obj, [(fn, True) for fn in entries.values()])
    assert providers[address]["symbol"] == "Rest_14"
    assert providers[address + 12]["symbol"] == "Rest_64"


def test_measure_does_not_pair_a_cpp_overload_with_a_c_library_function(monkeypatch, tmp_path):
    # <cstring>'s `char *strstr(char *, const char *)` is a 4-byte inline overload that branches to the C
    # library's strstr. Its decorated name differs from the archive symbol `strstr`, so it is not that
    # function; pairing them by the demangled name scored the overload 0.0 against the library body.
    from bytematch import measure_object

    address = 0x82100000
    body = [0x38600001, 0x38800002, BLR]
    monkeypatch.setattr(artist, "demangle", lambda symbol: "strstr" if symbol.lstrip("?").startswith("strstr") else symbol)
    art = FakeArtist([(address, "strstr", body)])
    art._c_linkage = frozenset({address})
    path = tmp_path / "overload.obj"
    path.write_bytes(make_object([("?strstr@@YAPADPADPBD@Z", [0x48000000], [(0, "strstr", coff.REL_REL24)])]))
    row, = measure_object(path, art)
    assert row["status"] == "unpaired"
    path.write_bytes(make_object([("strstr", body, [])]))      # the C function itself (extern "C") still pairs
    row, = measure_object(path, art)
    assert row["status"] == "exact" and row["artist"] == f"{address:08X}"
    path.write_bytes(make_object([("?strstr@@YAPADPADPBD@Z", body, [])]))   # equal bytes (a folded body) still pair
    row, = measure_object(path, art)
    assert row["status"] == "exact" and row["artist"] == f"{address:08X}"
    art._c_linkage = frozenset()                              # not a C library function: pairs as before
    path.write_bytes(make_object([("?strstr@@YAPADPADPBD@Z", [0x48000000], [(0, "strstr", coff.REL_REL24)])]))
    row, = measure_object(path, art)
    assert row["status"] == "nonmatching" and row["artist"] == f"{address:08X}"


def test_compile_writes_the_generated_include_when_absent(tmp_path):
    # A cleaned build/ (2026-12-14) left BrnLoadingScreenTextures.cpp without its generated include, and
    # every compile recorded it as failing until someone ran the tree's extractor by hand.
    tree = tmp_path / "tree"
    bytematch.ensure_generated_includes(tree)                 # no extractor in the tree: nothing to do
    assert not (tree / bytematch.LOADING_INCLUDE).exists()
    script = tree / "tools" / bytematch.LOADING_TEXTURES
    script.parent.mkdir(parents=True)
    script.write_text("import sys, pathlib\n"
                      "out = pathlib.Path(sys.argv[sys.argv.index('--out') + 1])\n"
                      "out.mkdir(parents=True, exist_ok=True)\n"
                      "(out / 'BrnLoadingScreenTextures.generated.inc').write_text('first')\n", encoding="utf-8")
    bytematch.ensure_generated_includes(tree)
    include = tree / bytematch.LOADING_INCLUDE
    assert include.read_text() == "first"
    include.write_text("kept")
    bytematch.ensure_generated_includes(tree)                 # present: the extractor does not run again
    assert include.read_text() == "kept"


def test_xex_build_reuses_a_head_linked_while_waiting_for_the_lock(monkeypatch, tmp_path):
    # Record 178 (2026-12-14): a manual `work match xex` waited on the lock while the record linked the same
    # head; it then ran build_xex.py anyway, which refused ("Output already exists"), and exited 1.
    import os

    import xex

    folder = tmp_path / "2026-12-14_269cca3b383b"
    seen = []
    monkeypatch.setattr(xex, "OUT", tmp_path)
    monkeypatch.setattr(xex, "LOCK", tmp_path / "xex-tree.lock")
    monkeypatch.setattr(xex, "_git", lambda *a: "269cca3b383b" + "0" * 28)
    monkeypatch.setattr(xex, "build_folder", lambda out, head: folder if seen else None)
    monkeypatch.setattr(xex, "acquire_lock", lambda: (seen.append(1), os.open(tmp_path / "xex-tree.lock", os.O_CREAT | os.O_WRONLY))[1])
    monkeypatch.setattr(xex, "summarize", lambda f: (True, "linked"))
    monkeypatch.setattr(xex, "_prepare_tree", lambda *a: pytest.fail("rebuilt a head another build had linked"))
    import bytematch
    monkeypatch.setattr(bytematch, "find_tree", lambda _: tmp_path)
    assert xex.build("269cca3b383b") == 0
    assert not (tmp_path / "xex-tree.lock").exists()
