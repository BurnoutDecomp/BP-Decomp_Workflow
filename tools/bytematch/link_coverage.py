"""Join a verified XEX map to the native ledger by selected provider and decorated name."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import struct
import subprocess
import sys

import bytematch
import ledger
import xex

PATH = "progress/bytematch-link.json"
MAP_FUNCTION = re.compile(
    r"^\s*[\da-fA-F]{4}:[\da-fA-F]{8}\s+(\S+)\s+([\da-fA-F]{8})\s+f\s+(?:i\s+)?(\S+)\s*$"
)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verified_inputs(folder, head):
    result = json.loads((folder / "result.json").read_bytes())
    inputs = json.loads((folder / "inputs.json").read_bytes())
    check = json.loads((folder / "mapped-image-verification.json").read_bytes())
    if (folder.name.endswith("_dirty") or result["head"] != head or inputs["head"] != head
            or result["link_returncode"] != 0 or result["unresolved_symbols"]
            or result["duplicate_symbols"] or check["status"] != "pass"
            or check["different_bytes"]["outside_import_ranges"] != 0):
        raise ValueError(f"{folder}: expected a clean, verified XEX at {head}")
    for path, output, key in [("default.xex", "native-game.exe", "xex_sha256"),
                              ("native-game.pe", "native-game.pe", "pe_sha256"),
                              ("native-game.map", "native-game.map", "map_sha256")]:
        if not sha256(folder / path) == result["outputs"][output]["sha256"] == check[key]:
            raise ValueError(f"{path}: artifact hash mismatch")
    rsp = folder / "link.rsp"
    if inputs["tool_sha256"][str(rsp)] != sha256(rsp):
        raise ValueError("unverified linker response file")
    arguments = set(rsp.read_text(encoding="utf-8").splitlines())
    objects = {}
    for entry in inputs["objects"]:
        name = PureWindowsPath(entry["object"]).name.casefold()
        # tools/build_x360.py adds a source-path digest to distinguish equal basenames.
        source = entry["source"]
        suffix = hashlib.sha256(source.lower().encode()).hexdigest()[:8]
        if name != f"{Path(source).stem}-{suffix}.obj".casefold():
            raise ValueError(f"{name} does not identify source {source}")
        if name in objects or '"' + entry["object"] + '"' not in arguments:
            raise ValueError(f"ambiguous or missing link input {name}")
        objects[name] = source
    if not objects or len(objects) != result["compiled_objects"]:
        raise ValueError("link input count mismatch")
    return objects, check


def map_symbols(lines):
    # Both public and static symbols matter. Folded functions may share a VA.
    symbols = defaultdict(set)
    for line in lines:
        match = MAP_FUNCTION.fullmatch(line)
        if match:
            name, va, obj = match.groups()
            symbols[bytematch.portable_symbol(name), obj.casefold()].add(va.upper())
    return symbols


def import_markers(folder, check, symbols):
    """Read the verified BASIC image's module and ordinal at each mapped thunk."""
    data = (folder / "default.xex").read_bytes()
    offset = int.from_bytes(data[8:12], "big")
    image = bytearray()
    for block in check["basic_blocks"]:
        image.extend(data[offset:offset + block["data"]])
        image.extend(bytes(block["zero_fill"]))
        offset += block["data"]
    markers = {}
    for (symbol, obj), targets in symbols.items():
        if len(targets) != 1 or not (".xex@" in obj or ".exe@" in obj):
            continue
        rva = int(next(iter(targets)), 16) - int(check["image_base"], 16)
        if rva < 0 or rva + 16 > len(image):
            raise ValueError(f"import outside image: {symbol}")
        # verify_native_title_xex.py validates both words against the import slot.
        first, second = struct.unpack_from(">II", image, rva)
        if first >> 24 == 1 and second == first + (1 << 24):
            markers[symbol, obj] = f"module {(first >> 16) & 255} ordinal {first & 65535}"
    return markers


def resolve(universe, records, objects, symbols, sdk, markers):
    """Return ARTIST address -> (linked VA, selected object, decorated symbol)."""
    functions = {a: (size, category) for a, size, _, category, *_ in universe["functions"]}
    selected = {source: obj for obj, source in objects.items()}
    candidates = defaultdict(set)
    for record in records:
        obj = selected.get(record["source"])
        if not obj or not record.get("compiled"):
            continue
        # A unity's own ledger row must identify the symbol in the linked unity
        # object. A separately compiled member or another COMDAT copy cannot.
        for row in record["functions"]:
            address = row.get("artist")
            size, category = functions.get(address, (None, None))
            if (category in ("game", "sdk") and row["status"] in ledger.RANK
                    and row.get("size", 0) > 0 and size == row.get("artist_size")
                    and (row["status"] != "exact" or row["size"] == size)):
                candidates[row["symbol"], obj].add(address)

    imports = defaultdict(set)
    for (symbol, obj), marker in markers.items():
        imports[symbol, marker].add(obj)
    providers = universe.get("meta", {}).get("providers", {})
    for address, entry in sdk.items():
        library, member = entry["lib"], entry["member"]
        if (functions.get(address, (0, None))[1] != "sdk"
                or providers.get(address) != library + ":" + member):
            continue
        symbol = bytematch.portable_symbol(entry["symbol"])
        if library == "import stub":
            if entry.get("ordinal", -1) < 0 or len(imports[symbol, member]) != 1:
                continue
            obj = next(iter(imports[symbol, member]))
        else:
            obj = (PureWindowsPath(library).stem + ":" + PureWindowsPath(member).name).casefold()
        candidates[symbol, obj].add(address)

    linked = {}
    for (symbol, obj), addresses in sorted(candidates.items()):
        targets = symbols.get((symbol, obj), ())
        if len(addresses) == 1 and len(targets) == 1:
            linked.setdefault(next(iter(addresses)), (next(iter(targets)), obj, symbol))
    return linked


def create(native, folder, head):
    if ledger.load_state().get("verified_commit") != head:
        raise ValueError("XEX and recorded native commit differ")
    git = bytematch.git
    if git(ledger.REPO, "status", "--porcelain", "--", "progress/bytematch").strip():
        raise ValueError("commit the verified ledger before producing link evidence")
    tree = git(ledger.REPO, "rev-parse", "HEAD:progress/bytematch").strip()
    objects, check = verified_inputs(folder, head)
    universe = ledger.load_universe()
    records = ledger.load_records()
    if len(records) != ledger.load_state()["sources"]:
        raise ValueError("incomplete verified ledger")
    blobs = {path: info.split()[2] for line in git(native, "ls-tree", "-r", head).splitlines()
             for info, path in [line.split("\t", 1)]}
    if set(ledger.staleness(records, blobs).values()) != {"current"}:
        raise ValueError("stale native records")
    sdk_path = bytematch.cache_dir(native) / "sdk_providers.json"
    sdk = json.loads(sdk_path.read_bytes())
    with (folder / "native-game.map").open(encoding="latin-1") as stream:
        symbols = map_symbols(stream)
    linked = resolve(universe, records, objects, symbols, sdk, import_markers(folder, check, symbols))
    if not linked:
        raise ValueError("no ARTIST functions resolved from map")
    audit = folder / "linked-functions.json"
    details = {}
    for address, size, name, category, _, tu in universe["functions"]:
        va, obj, symbol = linked.get(address, (None, None, None))
        details[address] = dict(name=name, category=category, artist_size=size, tu=tu,
                                linked_va=va, object=obj, source=objects.get(obj), symbol=symbol)
    stats = {}
    for kind in ("all", "game", "sdk", "unnamed"):
        entries = [(int(addr, 16), row["artist_size"]) for addr, row in details.items()
                   if kind == "all" or row["category"] == kind]
        found = [(addr, size) for addr, size in entries if f"{addr:08X}" in linked]
        total = sum(end - start for start, end in ledger.merged_extents(entries))
        covered = sum(end - start for start, end in ledger.merged_extents(found))
        stats[kind] = dict(functions=len(entries), resolved=len(found), bytes=total, resolved_bytes=covered)
        print(f"{kind}: {len(found)}/{len(entries)} functions, {covered}/{total} target bytes resolved")
    audit_data = dict(head=head, map_sha256=check["map_sha256"], coverage=stats, functions=details)
    ledger.write_atomic(audit, json.dumps(audit_data, sort_keys=True, indent=1) + "\n")
    evidence = dict(schema=1, head=head, ledger_tree=tree, objects=len(objects),
                    map_sha256=check["map_sha256"], xex_sha256=check["xex_sha256"],
                    inputs_sha256=sha256(folder / "inputs.json"), audit_sha256=sha256(audit),
                    linked=sorted(linked))
    addresses(evidence)
    if (tree != git(ledger.REPO, "rev-parse", "HEAD:progress/bytematch").strip()
            or git(ledger.REPO, "status", "--porcelain", "--", "progress/bytematch").strip()):
        raise ValueError("ledger changed during link analysis")
    ledger.write_atomic(ledger.REPO / PATH, json.dumps(evidence, indent=1) + "\n")
    print(f"{len(linked)} map-backed ARTIST functions, {len(objects)} input objects. Audit: {audit}")


def addresses(proof):
    if proof["schema"] != 1 or proof["objects"] <= 0:
        raise ValueError("invalid link evidence")
    for key in ("map_sha256", "xex_sha256", "inputs_sha256", "audit_sha256"):
        if not re.fullmatch("[0-9a-f]{64}", proof[key]):
            raise ValueError(f"invalid {key}")
    linked = proof["linked"]
    if (not linked or linked != sorted(set(linked))
            or not all(re.fullmatch("[0-9A-F]{8}", addr) for addr in linked)):
        raise ValueError("invalid linked addresses")
    return set(linked)


def main():
    head = ledger.load_state()["verified_commit"]
    folder = xex.build_folder(xex.OUT, head)
    if not folder:
        raise SystemExit(f"Run work match xex --head {head} first")
    create(bytematch.find_tree(None), folder, head)


def publish():
    """Follow a successful recorder push with only the verified link evidence."""
    repo = ledger.REPO
    git = bytematch.git
    if git(repo, "status", "--porcelain", "--", PATH).strip():
        raise SystemExit(f"uncommitted {PATH}, refusing to overwrite link evidence")
    head = ledger.load_state()["verified_commit"]
    git(repo, "fetch", "-q", "origin", "main")
    if (git(repo, "rev-list", "origin/main..HEAD").strip()
            or git(repo, "diff", "--name-only", "origin/main", "HEAD", "--", "progress/bytematch").strip()):
        raise SystemExit("recorder diverged during XEX build, refusing to publish link evidence")
    git(repo, "merge", "--ff-only", "origin/main")
    main()
    if not git(repo, "status", "--porcelain", "--", PATH).strip():
        return
    git(repo, "add", "--", PATH)
    trailer = subprocess.check_output([sys.executable, str(repo / "tools/work/trailer.py")],
                                      cwd=repo, text=True)
    lines = [line for line in trailer.splitlines() if line.startswith("Co-Authored-By: ")]
    if not lines:
        raise SystemExit(f"missing work trailer, commit {PATH} manually")
    git(repo, "commit", "--only", "-m", f"Record verified XEX link coverage at {head[:12]}",
        "-m", "\n".join(lines), "--", PATH)
    git(repo, "push", "origin", "HEAD:main")


if __name__ == "__main__":
    main()
