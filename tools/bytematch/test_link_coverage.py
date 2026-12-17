"""Static XEX evidence and unit completion are independent of byte matching."""
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import link_coverage as links
import objdiff_report as exporter


def function(address, symbol, size=8):
    return dict(artist=address, artist_size=size, symbol=symbol, status="nonmatching",
                score=50, size=12)


def record(source, *functions):
    return dict(source=source, functions=list(functions), compiled=True, blob="abc")


def test_only_selected_objects_and_unambiguous_decorations_count():
    universe = dict(functions=[[a, 8, a, "game", "", "member.cpp"]
                               for a in ("1000", "1008", "1010", "1018", "1020", "1028")])
    symbols = links.map_symbols([
        " 0003:00000000 ?One@@YAXXZ 821b0000 f i Unity-01.obj",
        " 0003:00000000 ?Two@?A0xdeadbeef@@ 821b0000 f Unity-01.obj",
        " 0003:00000008 ?Discarded@@ 821b0008 f other.obj",
        " 0001:00000200 ?Data@@ 82000200   Unity-01.obj",
        " 0003:00000010 ?Static@@ 821b0010 f Unity-01.obj",
        " 0003:00000020 ?Static@@ 821b0020 f Unity-01.obj",
        " 0003:00000024 ?Stale@@ 821b0024 f Unity-01.obj",
    ])
    records = [
        record("unity.cpp", function("1000", "?One@@YAXXZ"), function("1008", "?Two@?A0x@@"),
               function("1010", "?Discarded@@"), function("1018", "?Data@@"),
               function("1020", "?Static@@"), function("1028", "?Stale@@", 4)),
        record("member.cpp", function("1010", "?Discarded@@")),
    ]
    linked = links.resolve(universe, records, {"unity-01.obj": "unity.cpp"}, symbols, {}, {})
    assert linked.keys() == {"1000", "1008"}
    assert linked["1000"][0] == linked["1008"][0] == "821B0000"
    records[0]["functions"].append(function("1020", "?One@@YAXXZ"))
    assert "1000" not in links.resolve(universe, records, {"unity-01.obj": "unity.cpp"}, symbols, {}, {})


def test_archive_and_verified_import(tmp_path):
    sdk = {"1000": dict(lib="Foo.lib", member=r"obj\xbox\a.obj", symbol="foo"),
           "1008": dict(lib="import stub", member="module 1 ordinal 42", ordinal=42, symbol="bar")}
    providers = {a: entry["lib"] + ":" + entry["member"] for a, entry in sdk.items()}
    universe = dict(functions=[[a, 8, a, "sdk", "", None] for a in sdk], meta=dict(providers=providers))
    symbols = links.map_symbols([" 0003:00000000 foo 82000000 f foo:a.obj",
                                 " 0003:00000010 bar 82000010 f kernel:kernel.exe@1234"])
    data = bytes(8) + struct.pack(">I", 12) + bytes(8) + struct.pack(">II", 0x101002a, 0x201002a) + bytes(8)
    (tmp_path / "default.xex").write_bytes(data)
    blocks = [dict(data=8, zero_fill=8), dict(data=16, zero_fill=0)]
    markers = links.import_markers(tmp_path, dict(image_base="0x82000000", basic_blocks=blocks), symbols)
    assert links.resolve(universe, [], {}, symbols, sdk, markers).keys() == sdk.keys()
    markers["bar", "kernel:kernel.exe@1234"] = "module 0 ordinal 42"
    sdk["1000"]["member"] = "unrelated.obj"
    assert not links.resolve(universe, [], {}, symbols, sdk, markers)


def test_unit_requires_every_function_and_complete_ranges_are_unioned():
    universe = dict(functions=[
        ["1000", 8, "one", "game", "", "one.cpp"],
        ["1004", 8, "two", "game", "", "two.cpp"],
        ["1010", 8, "three", "game", "", "three.cpp"],
        ["1018", 8, "four", "game", "", "three.cpp"],
        ["1020", 8, "unknown", "unnamed", "", None],
    ])
    records = [record("unity.cpp", *(function(a, a) for a in ("1000", "1004", "1010", "1018")))]
    blobs = {"unity.cpp": "abc"}
    report = exporter.report(universe, records, blobs, {"1000", "1004", "1010", "1020"})
    assert [u["metadata"]["complete"] for u in report["units"]] == [True, False, True, False]
    assert report["measures"]["complete_units"] == 2
    assert report["measures"]["complete_code"] == "12"
    assert report["measures"]["complete_code_percent"] == pytest.approx(100 * 12 / 36)
    assert report["measures"]["matched_code"] == "0"
    assert report["measures"]["complete_data"] == "0"
    assert report["categories"][0]["measures"]["complete_code"] == "12"
    assert report["units"][0]["measures"]["complete_code_percent"] == 100
    assert exporter.report(universe, records, blobs)["measures"]["complete_units"] == 0
    assert exporter.report(universe, records, {}, {"1000"})["measures"]["complete_units"] == 0


def test_reject_stale_or_tampered_build(tmp_path):
    head = "b" * 40
    rsp = tmp_path / "link.rsp"
    obj = "one-" + hashlib.sha256(b"one.cpp").hexdigest()[:8] + ".obj"
    rsp.write_text(f'"{obj}"\n')
    inputs = dict(head=head, objects=[dict(source="one.cpp", object=obj)],
                  tool_sha256={str(rsp): links.sha256(rsp)})
    (tmp_path / "inputs.json").write_text(json.dumps(inputs))
    check = dict(status="pass", different_bytes=dict(outside_import_ranges=0))
    outputs = {}
    for filename, name, key in [("default.xex", "native-game.exe", "xex_sha256"),
                                ("native-game.pe", "native-game.pe", "pe_sha256"),
                                ("native-game.map", "native-game.map", "map_sha256")]:
        path = tmp_path / filename
        path.write_bytes(filename.encode())
        check[key] = links.sha256(path)
        outputs[name] = dict(sha256=check[key])
    result = dict(head=head, compiled_objects=1, link_returncode=0, unresolved_symbols=0,
                  duplicate_symbols=0, outputs=outputs)
    (tmp_path / "result.json").write_text(json.dumps(result))
    (tmp_path / "mapped-image-verification.json").write_text(json.dumps(check))
    assert links.verified_inputs(tmp_path, head)[0] == {obj: "one.cpp"}
    with pytest.raises(ValueError, match="verified XEX"):
        links.verified_inputs(tmp_path, "a" * 40)
    (tmp_path / "native-game.map").write_bytes(b"edited")
    with pytest.raises(ValueError, match="artifact hash"):
        links.verified_inputs(tmp_path, head)


def test_link_proof_is_bound_to_commit_and_ledger_tree(monkeypatch):
    head, tree = "a" * 40, "b" * 40
    proof = dict(schema=1, head=head, ledger_tree=tree, objects=1, linked=["821F0000"],
                 map_sha256="1" * 64, xex_sha256="2" * 64,
                 inputs_sha256="3" * 64, audit_sha256="4" * 64)

    def git(repo, command, *args):
        if command == "rev-parse":
            return tree.encode()
        if command == "ls-tree":
            return links.PATH.encode()
        assert command == "show"
        return json.dumps(proof).encode()

    monkeypatch.setattr(exporter, "git", git)
    assert exporter.link_addresses("HEAD", head) == {"821F0000"}
    assert not exporter.link_addresses("HEAD", "c" * 40)
    proof["ledger_tree"] = "d" * 40
    assert not exporter.link_addresses("HEAD", head)
    proof["ledger_tree"] = tree
    proof["map_sha256"] = ""
    with pytest.raises(ValueError, match="map_sha256"):
        exporter.link_addresses("HEAD", head)


def test_history_recovers_post_record_proof_without_using_a_newer_build(monkeypatch):
    head, tree = "a" * 40, "b" * 40
    proof = dict(schema=1, head=head, ledger_tree=tree, objects=1, linked=["821F0000"],
                 map_sha256="1" * 64, xex_sha256="2" * 64,
                 inputs_sha256="3" * 64, audit_sha256="4" * 64)

    def git(repo, command, *args):
        if command == "rev-parse":
            return tree.encode()
        if command == "log":
            assert "record..tip" in args and "-S" + tree in args
            return b"next\nlinked\n"
        if command == "ls-tree":
            return b"" if args[0] == "record" else links.PATH.encode()
        assert command == "show"
        if args[0].startswith("next:"):
            return json.dumps(dict(proof, head="c" * 40)).encode()
        return json.dumps(proof).encode()

    monkeypatch.setattr(exporter, "git", git)
    assert not exporter.link_addresses("record", head)
    assert exporter.link_addresses("record", head, history_tip="tip") == {"821F0000"}


def test_export_carries_the_last_verified_link_forward(monkeypatch):
    old, new, tree = "a" * 40, "c" * 40, "b" * 40
    proof = dict(schema=1, head=old, ledger_tree="d" * 40, objects=1, linked=["821F0000"],
                 map_sha256="1" * 64, xex_sha256="2" * 64,
                 inputs_sha256="3" * 64, audit_sha256="4" * 64)
    ancestors = {(old, new)}

    def git(repo, command, *args):
        if command == "rev-parse":
            return tree.encode()
        if command == "ls-tree":
            return links.PATH.encode()
        if command == "merge-base":
            assert repo == "native" and args[0] == "--is-ancestor"
            if tuple(args[1:]) not in ancestors:
                raise subprocess.CalledProcessError(1, "git")
            return b""
        assert command == "show"
        return json.dumps(proof).encode()

    monkeypatch.setattr(exporter, "git", git)
    # Without the native tree the lookup stays strict.
    assert not exporter.link_addresses("HEAD", new)
    # A newer head keeps the last verified link until its own proof lands.
    assert exporter.link_addresses("HEAD", new, native="native") == {"821F0000"}
    # Evidence for a head that is not an ancestor is never carried.
    ancestors.clear()
    assert not exporter.link_addresses("HEAD", new, native="native")


def test_waiting_export_stops_once_the_recorder_moved_on(monkeypatch):
    old, new, tree = "a" * 40, "c" * 40, "b" * 40
    proof = dict(schema=1, head=old, ledger_tree="d" * 40, objects=1, linked=["821F0000"],
                 map_sha256="1" * 64, xex_sha256="2" * 64,
                 inputs_sha256="3" * 64, audit_sha256="4" * 64)
    fetched = []

    def git(repo, command, *args):
        if command == "rev-parse":
            return tree.encode()
        if command == "fetch":
            fetched.append(args)
            return b""
        if command == "log":
            return b""
        if command == "ls-tree":
            return links.PATH.encode()
        if command == "merge-base":
            return b""
        assert command == "show"
        if args[0] == "origin/main:progress/bytematch/state.json":
            return json.dumps(dict(verified_commit="e" * 40)).encode()
        return json.dumps(proof).encode()

    monkeypatch.setattr(exporter, "git", git)
    monkeypatch.setattr(exporter.time, "sleep", lambda seconds: pytest.fail("waited"))
    assert exporter.link_addresses("record", new, wait=True, native="native") == {"821F0000"}
    assert len(fetched) == 1
