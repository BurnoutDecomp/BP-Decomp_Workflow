"""Assign ARTIST dashboard areas without changing the byte-match measurements."""

from collections import Counter, defaultdict
import json
from pathlib import Path, PurePosixPath
import posixpath
import re

from bytematch import area_of
import ledger


CATALOGUE = ledger.LEDGER / "artist_source_groups.jsonl"
ARTIST = "2008-01-31_main_x360_artist"
CRT_AREA = "CRT/Static initializers"
PLACEHOLDER_AREAS = {"unassigned", "unnamed", "classes without a home file", "GameSource/Unity"}
SOURCE_ROOTS = {p.lower(): p for p in ("GameSource", "GameShared", "SharedClasses", "SDKs", "vendor")}


def source_path(path):
    """Normalize project-relative file paths for comparison, including exported DecFIGS paths."""
    if not path or ":" in path or path.startswith(("/", "\\")):
        return None
    path = posixpath.normpath(path.replace("\\", "/")).removeprefix("b5-decomp/").removeprefix("src/")
    root, _, rest = path.partition("/")
    if rest and root.lower() in SOURCE_ROOTS:
        return (SOURCE_ROOTS[root.lower()] + "/" + rest)
    return None


def source_area(path):
    if path := source_path(path):
        return area_of(path, {}, {})
    return None


def is_unity(path):
    return bool(path and "unity" in PurePosixPath(path).stem.lower())


def load_catalogue(path):
    with path.open(encoding="utf-8") as file:
        rows = (json.loads(line) for line in file if line.strip())
        meta = next(rows)
        if (meta["schema"], meta["build_id"]) != (1, ARTIST):
            raise ValueError(f"{path}: expected an ARTIST source-group catalogue")
        entries = {}
        for row in rows:
            address, size = row["artist"], row["size"]
            if address in entries or not re.fullmatch(r"[0-9A-F]{8}", address) or size <= 0:
                raise ValueError(f"{path}: invalid or duplicate source-group address {address}")
            for item in row.get("files", ()):
                if not source_path(item["file"]) or not 0 < item["confidence"] <= 1:
                    raise ValueError(f"{path}: invalid file evidence for {address}")
            entries[address] = row
    return meta, entries


def choose_file(files):
    """Choose an unambiguous supported group at the best evidence tier."""
    tiers = {
        "native_identity": 0, "crt_source_and_destination": 0, "unwind_owner": 0,
        "bytematch_exact": 1, "map": 1, "symtab": 1,
        "dwarf_crossmap": 2, "ledger_tu": 3, "ledger_class_home": 4,
    }
    options = defaultdict(list)
    for item in files:
        if not is_unity(item["file"]):
            options[tiers.get(item["evidence_type"], 2)].append(item)
    if options:
        best = options[min(options)]
        areas = {source_area(item["file"]) for item in best}
        if len(areas) == 1:
            return next(iter(areas)), best
    return None, []


def grouped_area(graph, source, unity, blob):
    files = graph.get("files", ())
    if source and not is_unity(source):
        if area := source_area(source):
            return area, {"evidence_type": "native_receipt", "source": source}
    if source and is_unity(source):
        if unity and blob and unity["blob"] == blob:
            members = {source_path(item).casefold() for item in unity["direct_members"]}
            matched = [item for item in files if source_path(item["file"]).casefold() in members]
            area, selected = choose_file(matched)
            if area:
                return area, {"evidence_type": "unity_member", "source": source, "files": selected}
            areas = {source_area(member) for member in unity["members"]}
            if unity["complete"] and len(areas) == 1:
                return next(iter(areas)), {"evidence_type": "unity_single_area", "source": source}
        if group := source_area(source):
            return f"{group}/{PurePosixPath(source).stem}", {"evidence_type": "unity_object", "source": source}
    area, selected = choose_file(files)
    if area:
        return area, {"evidence_type": "graph_file", "files": selected}
    if crt_slots := graph.get("crt_slots"):
        return CRT_AREA, {"evidence_type": "crt_registration", "slots": crt_slots}
    wrappers = {item["file"] for item in files if item["source_build_id"] == ARTIST and is_unity(item["file"])}
    if len(wrappers) == 1:
        wrapper = next(iter(wrappers))
        return f"{source_area(wrapper)}/{PurePosixPath(wrapper).stem}", {"evidence_type": "graph_unity", "file": wrapper}
    return None, {}


def apply(summary, meta, entries, record_blobs):
    """Fill missing display areas. Preserve names, sizes, verdicts, receipts and ledger TUs."""
    if "artist_source_groups" in summary["meta"]:
        raise ValueError("Build a fresh summary before assigning ARTIST source groups")
    compatible = summary["meta"]["universe"].get("pack_sha256") == meta["pack_sha256"]
    if not compatible:
        entries = {}  # receipt placement remains valid when ARTIST graph evidence is stale
    names = summary["area_names"]
    by_spelling = {name.casefold(): name for name in names}
    by_index = {name: i for i, name in enumerate(names)}
    sources = summary["sources"]
    graph_names = summary.get("graph_name_evidence", {})
    adopted = {}
    counts = Counter()
    areas = defaultdict(ledger._bucket)
    for row in summary["functions"]:
        address, _, size, status, score, source_id, stale, area_id, _ = row
        if status in {"sdk", "unnamed"}:
            continue
        area = names[area_id]
        if area in PLACEHOLDER_AREAS:
            graph = entries.get(address, {})
            if graph and graph["size"] != size:
                graph = {}
            source = sources[source_id] if source_id >= 0 and not stale and status in ledger.RANK else None
            assigned, evidence = grouped_area(graph, source, meta["unity"].get(source), record_blobs.get(source))
            if not assigned and area == "unnamed" and address in graph_names:
                assigned = "unassigned"
                evidence = {"evidence_type": "unresolved"}
            if assigned:
                area = by_spelling.setdefault(assigned.casefold(), assigned)
                if area not in by_index:
                    by_index[area] = len(names)
                    names.append(area)
                row[7] = by_index[area]
                adopted[address] = evidence
                counts[evidence["evidence_type"]] += 1
        ledger._add(areas[area], status, size, score)
    summary["areas"] = sorted(({"area": area, **bucket, "fuzzy_bytes": round(bucket["fuzzy_bytes"], 1)}
                               for area, bucket in areas.items()), key=lambda row: (-row["bytes"], row["area"]))
    summary["meta"]["artist_source_groups"] = {
        "graph_revision": meta["graph_revision"] if compatible else None, "native_revision": meta["native_revision"],
        "attributed": sum(n for kind, n in counts.items() if kind != "unresolved"),
        "by_evidence": dict(sorted(counts.items())),
    }
    summary["source_group_evidence"] = adopted
    return counts


def apply_catalogue(summary, path=CATALOGUE):
    if not path.is_file():
        return
    records = {record["source"]: record.get("blob") for record in ledger.load_records()}
    counts = apply(summary, *load_catalogue(path), records)
    print(f"ARTIST dashboard source groups: {dict(sorted(counts.items()))}")
