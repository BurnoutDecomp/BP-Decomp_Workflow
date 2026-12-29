"""Tests for `work match xex` and the XEX build after `work match record --push`."""
from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "work"))

import xex  # noqa: E402
import match  # noqa: E402
import link_coverage  # noqa: E402

HEAD = "a70486d3fb569816c689b91d6e2805037017bcac"


def _build(out: Path, name: str, *, linked: bool, diagnostics=None) -> Path:
    folder = out / name
    folder.mkdir(parents=True)
    (folder / "result.json").write_text(json.dumps({
        "head": HEAD, "compiled_objects": 1826, "link_returncode": 0 if linked else 1,
        "unresolved_symbols": 0 if linked else 3, "duplicate_symbols": 0,
    }), encoding="utf-8")
    if linked:
        (folder / "default.xex").write_bytes(b"XEX2")
    if diagnostics is not None:
        (folder / "diagnostics.json").write_text(json.dumps(diagnostics), encoding="utf-8")
    return folder


def test_acquire_lock_waits_for_a_live_holder_and_clears_a_dead_one(tmp_path, monkeypatch):
    # record 132: a lane's own `work match xex` held the lock and the record's link gave up at once.
    lock = tmp_path / "xex-tree.lock"
    monkeypatch.setattr(xex, "LOCK", lock)
    monkeypatch.setattr(xex.time, "sleep", lambda s: None)

    lock.write_text("999999")                                 # a holder that no longer runs
    monkeypatch.setattr(xex, "_pid_alive", lambda pid: False)
    fd = xex.acquire_lock(wait_seconds=60)
    assert fd is not None
    os.close(fd)
    lock.unlink()

    lock.write_text("1234")                                   # a live holder that finishes after two polls
    polls = {"n": 0}

    def alive(pid):
        polls["n"] += 1
        if polls["n"] >= 2:
            lock.unlink(missing_ok=True)
        return True
    monkeypatch.setattr(xex, "_pid_alive", alive)
    fd = xex.acquire_lock(wait_seconds=60, poll=1)
    assert fd is not None and polls["n"] >= 2
    os.close(fd)
    lock.unlink()

    lock.write_text("1234")                                   # a live holder that outlasts the wait
    monkeypatch.setattr(xex, "_pid_alive", lambda pid: True)
    assert xex.acquire_lock(wait_seconds=3, poll=1) is None


@pytest.mark.parametrize("unproved", [[], ["src/b.cpp"]])
def test_reused_objects_are_described_only_when_all_are_proved(tmp_path, monkeypatch, unproved):
    import bytematch

    donor, folder = tmp_path / "donor", tmp_path / "reused"
    donor.mkdir()
    index = {}
    for name in ("a", "b"):
        index[f"src/{name}.cpp"] = {"passed": name == "a", "object": str(donor / f"{name}-1.obj"),
                                    "log": str(donor / f"{name}-1.log"), "command": ["cl", "/showIncludes"],
                                    "includes": ["src/a.h", "src/b.cpp"] if name == "a" else ["src/a.h"]}
    blobs = dict.fromkeys(["src/a.cpp", "src/b.cpp", "src/pc/host.cpp", "src/a.h", "tools/x.c"], "0")
    monkeypatch.setattr(bytematch, "need_xdk", lambda args: "XDK")
    monkeypatch.setattr(bytematch, "load_index", lambda tree: index)
    monkeypatch.setattr(bytematch, "tree_entries", lambda tree, head: {path: ("blob", oid) for path, oid in blobs.items()})
    monkeypatch.setattr(bytematch, "unverified_objects", lambda *args, **options: iter(unproved))
    assert xex.reuse_objects(donor, HEAD, folder) == (2, len(unproved))
    if unproved:
        assert not folder.exists()
        return
    rows = {row["source"]: row for row in json.loads((folder / "compile-results.json").read_text(encoding="utf-8"))["results"]}
    assert {source: row["passed"] for source, row in rows.items()} == {"src/a.cpp": True, "src/b.cpp": False}
    notes = Path(rows["src/a.cpp"]["log"]).read_text(encoding="utf-8")
    assert notes == f"Note: including file: {xex.TREE / 'src/b.cpp'}\n"
    assert Path(rows["src/b.cpp"]["log"]).read_text(encoding="utf-8") == ""
    assert json.loads((folder / "head.json").read_text(encoding="utf-8")) == {"head": HEAD}


def test_build_folder_finds_a_head_clean_or_dirty(tmp_path):
    assert xex.build_folder(tmp_path / "none", HEAD) is None
    _build(tmp_path, "2026-12-05_8f62d7135ba7", linked=True)
    assert xex.build_folder(tmp_path, HEAD) is None
    dirty = _build(tmp_path, f"2026-12-06_{HEAD[:12]}_dirty", linked=True)
    assert xex.build_folder(tmp_path, HEAD) == dirty


def test_summarize_reports_a_linked_build_and_a_failed_one(tmp_path):
    linked, report = xex.summarize(_build(tmp_path, f"2026-12-06_{HEAD[:12]}", linked=True))
    assert linked and "linked and verified" in report and "default.xex" in report
    failed, report = xex.summarize(_build(
        tmp_path, "2026-12-07_0123456789ab", linked=False,
        diagnostics={"unresolved": {"src/GameSource/Network": ["a", "b"], "src/SDKs": ["c"]}, "duplicate": {}}))
    assert not failed and "FAILED" in report and "3 unresolved" in report
    assert "src/GameSource/Network" in report.splitlines()[2]   # the biggest folder first


def _hook(monkeypatch, record_rc=0, xex_rc=0):
    calls = {"bytematch": [], "xex": [], "published": []}
    monkeypatch.setattr(link_coverage, "publish", lambda: calls["published"].append(True))
    monkeypatch.setattr(match.bytematch, "main", lambda argv: calls["bytematch"].append(argv) or record_rc)
    monkeypatch.setattr(xex, "main", lambda argv: calls["xex"].append(argv) or xex_rc)
    return calls


def test_record_push_builds_the_xex(monkeypatch):
    calls = _hook(monkeypatch)
    assert match.main(["record", "--pull", "--push"]) == 0
    assert calls == {"bytematch": [["record", "--pull", "--push"]], "xex": [[]], "published": [True]}


def test_record_skips_the_xex_without_push_with_no_xex_or_on_failure(monkeypatch):
    calls = _hook(monkeypatch)
    match.main(["record", "--stage"])
    match.main(["record", "--push", "--no-xex"])
    assert calls["xex"] == []
    assert calls["bytematch"][-1] == ["record", "--push"]   # the flag never reaches bytematch
    calls = _hook(monkeypatch, record_rc=3)
    assert match.main(["record", "--push"]) == 3
    assert calls["xex"] == []


def test_a_failed_xex_after_a_record_exits_4(monkeypatch):
    calls = _hook(monkeypatch, xex_rc=1)
    assert match.main(["record", "--push"]) == match.XEX_FAILED
    assert not calls["published"]


def test_work_match_xex_routes_to_the_builder(monkeypatch):
    calls = _hook(monkeypatch)
    match.main(["xex", "--head", "abc", "--force"])
    assert calls == {"bytematch": [], "xex": [["--head", "abc", "--force"]], "published": []}


def _mapped_build(tmp_path):
    folder = _build(tmp_path, f"2026-12-06_{HEAD[:12]}", linked=True)
    (folder / "native-game.map").write_text(
        " Preferred load address is 82000000\n"
        "  Address         Publics by Value              Rva+Base       Lib:Object\n"
        " 0003:00000000       ?Foo@@YAXXZ                821b0000 f   foo.obj\n",
        encoding="utf-8",
    )
    (folder / "mapped-image-verification.json").write_text(json.dumps({
        "status": "pass",
        "xex_sha256": hashlib.sha256((folder / "default.xex").read_bytes()).hexdigest(),
        "map_sha256": hashlib.sha256((folder / "native-game.map").read_bytes()).hexdigest(),
    }), encoding="utf-8")
    return folder


def test_link_only_does_not_replace_playable_package(tmp_path):
    folder = _mapped_build(tmp_path)
    path = folder / "mapped-image-verification.json"
    check = json.loads(path.read_bytes())
    check["title_resource"] = None
    path.write_text(json.dumps(check), encoding="utf-8")
    latest = tmp_path / "latest"
    latest.mkdir()
    (latest / "known.xex").write_bytes(b"working image")
    (latest / "MAP_ARTIST.BIN").write_bytes(b"working symbols")
    linked, report = xex.summarize(folder)
    assert linked and "No verified title database" in report
    assert xex.promote_latest(folder, latest, HEAD, pct=45.27) is None
    assert (latest / "known.xex").read_bytes() == b"working image"
    assert (latest / "MAP_ARTIST.BIN").read_bytes() == b"working symbols"
    check["title_resource"] = {"name": "45410806", "memory": "RO"}
    path.write_text(json.dumps(check), encoding="utf-8")
    assert "Verified title database 45410806" in xex.summarize(folder)[1]
    assert xex.promote_latest(folder, latest, HEAD, pct=45.27)


@pytest.mark.parametrize("filename", ["native-game.map", "default.xex"])
def test_promote_latest_rejects_mismatched_map_pair_before_cleanup(tmp_path, filename):
    folder = _mapped_build(tmp_path)
    latest = tmp_path / "latest"
    latest.mkdir()
    (latest / "MAP_ARTIST.BIN").write_bytes(b"previous")
    (folder / filename).write_bytes(b"another build")
    with pytest.raises(ValueError, match="verified"):
        xex.promote_latest(folder, latest, HEAD, pct=45.27)
    assert (latest / "MAP_ARTIST.BIN").read_bytes() == b"previous"


def test_promote_latest_uses_matching_stem_and_cleans_old_files(tmp_path):
    folder = _mapped_build(tmp_path)
    latest = tmp_path / "latest"
    latest.mkdir()
    (latest / "default.xex").write_bytes(b"OLD")
    (latest / "native-game.map").write_text("OLD", encoding="utf-8")
    (latest / "default.cgsmap").write_bytes(b"OLD")
    (latest / "MAP_ARTIST.BIN").write_bytes(b"OLD")

    stem = xex.promote_latest(folder, latest, HEAD, pct=45.27)
    assert stem == f"Burnout_X360_45.27pct_{HEAD[:8]}"
    assert (latest / f"{stem}.xex").read_bytes() == b"XEX2"
    assert (latest / f"{stem}.map").is_file()
    runtime_map = (latest / "MAP_ARTIST.BIN").read_bytes()
    assert runtime_map == (latest / f"{stem}.cgsmap").read_bytes()
    assert struct.unpack_from(">4I", runtime_map) == (1, 16, 0x82000000, 1)
    assert struct.unpack_from(">I", runtime_map, 16 + 120) == (0x821B0000,)
    assert not (latest / "default.xex").exists()
    assert not (latest / "native-game.map").exists()
    assert not (latest / "default.cgsmap").exists()
