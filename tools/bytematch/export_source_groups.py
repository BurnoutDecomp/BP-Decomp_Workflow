"""Export address-checked Build Graph placements and native unity membership for the dashboard."""

from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import posixpath
import re
import sqlite3
import struct
import sys

from artist import Artist, CRT_INITIALIZERS_END, CRT_INITIALIZERS_START
from bytematch import git, head_blobs, REPO
from dashboard_names import CATALOGUE as NAME_CATALOGUE, load_catalogue as load_names
from dashboard_sources import ARTIST, CATALOGUE, PLACEHOLDER_AREAS, is_unity, source_path
import ledger

sys.path.insert(0, str(REPO / "tools" / "work"))
from build_graph_names import json_rows, write_rows  # noqa: E402


DECFIGS = "2007-12-13_b5-figs_ps3_internal"
DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*(include|if|ifdef|ifndef|endif)\b(.*)$", re.MULTILINE)
QUOTED_INCLUDE = re.compile(r'^[ \t]*"([^"\r\n]+)"')
CODE_FILE = (".c", ".cc", ".cpp", ".cxx")
CRT_SOURCE = re.compile(r"same destination and initializer in (/[^:\r\n]+):\d+\.")
CRT_DEST = re.compile(r"(?:->|pointing to) 0x([A-F0-9]{8})")


def unity_members(tree, head, blobs, sources):
    """The directly included implementation files in each measured unity wrapper."""
    by_path = {path.casefold(): path for path in blobs}
    result = {}
    for source in sorted(set(sources)):
        if source not in blobs or not source_path(source) or not is_unity(source):
            continue
        content = git(tree, "show", f"{head}:{source}")
        content = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
        resolved = set()
        direct = set()
        complete = True
        conditional = 0
        for directive, operand in DIRECTIVE.findall(content):
            if directive != "include":
                conditional += -1 if directive == "endif" else 1
                continue
            match = QUOTED_INCLUDE.match(operand)
            if not match:
                if not operand.lstrip().startswith("<") or any(ext in operand for ext in CODE_FILE):
                    complete = False
                continue
            relative = posixpath.normpath(posixpath.join(posixpath.dirname(source), match[1].replace("\\", "/")))
            if not relative.lower().endswith(CODE_FILE):
                continue
            path = by_path.get(relative.casefold())
            if not path or not source_path(path):
                complete = False
                continue
            resolved.add(path)
            if conditional == 0:
                direct.add(path)
        result[source] = {"blob": blobs[source], "members": sorted(resolved),
                          "direct_members": sorted(direct), "complete": complete}
    return result


def graph_files(conn, targets, extents):
    """The ARTIST occurrence and a corroborated, recorded DecFIGS source home."""
    found = defaultdict(list)
    conn.row_factory = sqlite3.Row
    query = """
        SELECT o.ea,o.size,x.entity_id,x.confidence,x.method,o.confidence AS own_confidence,
               o.evidence_type,o.source_file
        FROM occurrences o JOIN xmap x USING (build_id,symbol_id)
        JOIN builds b ON b.id=o.build_id
        WHERE b.build_id=? AND x.kind='function' AND o.ea<>''
    """
    matched = defaultdict(set)
    for row in conn.execute(query, (ARTIST,)):
        address = row["ea"][2:].upper()
        if address not in targets or row["size"] not in extents[address]:
            continue
        if path := source_path(row["source_file"]):
            if row["own_confidence"] >= 1.0 or row["evidence_type"] in {"map", "bytematch_exact"}:
                found[address].append({"file": path, "source_build_id": ARTIST,
                                       "evidence_type": row["evidence_type"], "confidence": 1.0})
        if row["confidence"] >= 0.85 and row["method"] != "artist_review":
            matched[row["entity_id"]].add((address, min(0.95, row["confidence"])))
    for row in conn.execute(query + " AND o.evidence_type='dwarf' AND o.confidence=1.0 AND o.source_file<>''", (DECFIGS,)):
        if row["entity_id"] in matched and (path := source_path(row["source_file"])):
            for address, confidence in sorted(matched[row["entity_id"]]):
                found[address].append({"file": path, "source_build_id": DECFIGS,
                                       "evidence_type": "dwarf_crossmap", "confidence": confidence})
    return found


def file_evidence(path, kind, confidence):
    return {"file": source_path(path), "source_build_id": ARTIST,
            "evidence_type": kind, "confidence": confidence}


def recorded_homes(summary, targets):
    """Use recorded ledger TUs and class homes, with exact spelling and guarded display names."""
    registry = REPO / "progress"
    tus = json.loads((registry / "tu_index.json").read_text(encoding="utf-8"))
    homes = json.loads((registry / "class_homes.json").read_text(encoding="utf-8"))
    indexed = defaultdict(set)
    for key, entry in tus.items():
        path = source_path(homes.get(key, key))
        if path:
            for name in entry.get("functions", ()):
                indexed[name].add(path)
    addresses = defaultdict(set)
    identity = json.loads((registry / "identity.json").read_text(encoding="utf-8"))
    for name, entry in identity.items():
        for ea in entry.get("x360_addrs") or ():
            addresses[f"{int(ea, 16):08X}"].update(indexed.get(name, ()))
    evidence = summary.get("graph_name_evidence", {})
    recovered = load_names(NAME_CATALOGUE)[1] if NAME_CATALOGUE.is_file() else {}
    result = defaultdict(list)
    for address, name, size, status, *_ in summary["functions"]:
        if address not in targets:
            continue
        label = evidence.get(address)
        if status == "unnamed" and (known := recovered.get(address)) and known["size"] == size:
            name, label = known["name"], known
        verified_name = label is None or label["confidence"] >= 0.90
        exact = addresses.get(address, set()) | (indexed.get(name, set()) if verified_name else set())
        for path in sorted(exact):
            result[address].append(file_evidence(path, "ledger_tu", 0.90))
        owner, sep, _ = name.rpartition("::")
        if verified_name and sep and (home := source_path(homes.get(f"class:{owner}"))):
            result[address].append(file_evidence(home, "ledger_class_home", 0.80))
    aliases = json.loads((registry / "source_aliases.json").read_text(encoding="utf-8"))
    for key in ("identified_functions", "native_leaf_functions"):
        for ea, entry in aliases.get(key, {}).items():
            address = f"{int(ea, 16):08X}"
            if address not in targets or targets[address] != entry.get("size"):
                continue
            path = next((p for p in (entry.get("tu"), entry.get("file"), entry.get("source")) if source_path(p)), None)
            if path:
                result[address].append(file_evidence(path, "native_identity", 0.95))
    return result


def crt_registrations(read, manifest, targets):
    """Check every CRT table slot against the previously verified 2,410 registrations."""
    start, stop = CRT_INITIALIZERS_START, CRT_INITIALIZERS_END
    table = read(start, stop - start)
    if len(table) != stop - start:
        raise ValueError("could not read the ARTIST initializer table")
    slots = defaultdict(list)
    for offset, (address,) in enumerate(struct.iter_unpack(">I", table)):
        if address:
            slots[f"{address:08X}"].append(f"0x{start + offset * 4:08X}")
    for ea, _, witnesses, *_ in manifest["functions"]:
        if set(witnesses) != set(slots[ea[2:]]):
            raise ValueError(f"CRT table does not match the reviewed ARTIST image at {ea}")
    return {address: refs for address, refs in slots.items() if address in targets}


def crt_files(tree, head, blobs, graph, crt):
    """Accept a source constant only if the pinned comment still ties the initializer and its destination."""
    cache = {}
    result = {}
    for row in json_rows(graph / "mappings/ai_mappings.jsonl"):
        if row["target_build_id"] != ARTIST or row["kind"] != "function":
            continue
        address = row["target_ea"][2:]
        if address not in crt:
            continue
        reason = row["reasoning"]
        location = CRT_SOURCE.search(reason)
        if not location:
            continue
        path = "src" + location[1]
        if path not in blobs:
            continue
        if path not in cache:
            cache[path] = git(tree, "show", f"{head}:{path}").upper().splitlines()
        destinations = CRT_DEST.findall(reason)
        if any(address in text and any(target in text for target in destinations) for text in cache[path]):
            result[address] = file_evidence(path, "crt_source_and_destination", 0.93)
    return result


def export(graph, tree, head, summary, output):
    if "artist_source_groups" in summary["meta"]:
        raise ValueError("Build the summary before applying source groups")
    targets = {row[0]: row[2] for row in summary["functions"] if row[3] != "sdk"
               and summary["area_names"][row[7]] in PLACEHOLDER_AREAS}
    manifest = json.loads((graph / "mappings/artist_crt_functions.json").read_text(encoding="utf-8"))
    if manifest["build_id"] != ARTIST:
        raise ValueError("Build Graph CRT catalogue is for a different build")
    crt = crt_registrations(Artist().read, manifest, targets)
    extents = {address: {size} for address, size in targets.items()}
    review = json_rows(graph / "mappings/artist_function_review.jsonl")
    review_meta = next(review)
    if (review_meta["build_id"], review_meta["input_sha256"]) != (ARTIST, manifest["input_sha256"]):
        raise ValueError("Build Graph reviews and CRT catalogue refer to different images")
    outlined = {}
    for entry in review:
        address = entry["target_ea"][2:]
        if ("ARTIST C++ unwind state table" in entry["reasoning"]
                and (owner := re.search(r"owner at 0x([A-F0-9]{8})", entry["reasoning"]))):
            outlined[address] = owner[1]
        if address in targets and targets[address] == entry["ledger_size"]:
            extents[address].add(entry["atlas_size"])
    blobs = head_blobs(tree, head)
    unity = unity_members(tree, head, blobs, summary["sources"])
    with closing(sqlite3.connect((graph / "graph/builds_graph.db").resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        files = graph_files(conn, targets, extents)
    for address, paths in recorded_homes(summary, targets).items():
        files[address].extend(paths)
    for address, item in crt_files(tree, head, blobs, graph, crt).items():
        files[address].append(item)
    for row in summary["functions"]:
        if row[0] not in outlined.values() or row[5] < 0 or row[6] or row[3] not in ledger.RANK:
            continue
        owner = summary["sources"][row[5]]
        if source_path(owner) and not is_unity(owner):
            for address in outlined.keys() & targets.keys():
                if outlined[address] == row[0]:
                    files[address].append(file_evidence(owner, "unwind_owner", 0.94))
    meta = {"schema": 1, "build_id": ARTIST, "graph_revision": git(graph, "rev-parse", "HEAD").strip(),
            "native_revision": head, "pack_sha256": summary["meta"]["universe"]["pack_sha256"], "unity": unity}
    entries = []
    for address in sorted(targets.keys() & (files.keys() | crt.keys())):
        row = {"artist": address, "size": targets[address]}
        if address in files:
            unique = {tuple(sorted(entry.items())): entry for entry in files[address]}
            row["files"] = [unique[key] for key in sorted(unique)]
        if address in crt:
            row["crt_slots"] = crt[address]
        entries.append(row)
    count = write_rows(output, meta, entries)
    print(f"Exported {count:,} ARTIST source entries, including {len(crt):,} registered CRT initializers")
    print(f"Checked {len(unity):,} unity wrappers and {sum(len(row['members']) for row in unity.values()):,} includes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", type=Path, default=REPO.parent / "b5-builds-graph")
    parser.add_argument("--tree", type=Path, required=True)
    parser.add_argument("--head", default="origin/x360")
    parser.add_argument("--output", type=Path, default=CATALOGUE)
    args = parser.parse_args()
    summary = json.loads(ledger.SUMMARY.read_text(encoding="utf-8"))
    head = git(args.tree, "rev-parse", args.head).strip()
    if summary["meta"]["b5_commit"] != head:
        parser.error("generate the summary at the same native revision first")
    export(args.graph, args.tree, head, summary, args.output)


if __name__ == "__main__":
    main()
