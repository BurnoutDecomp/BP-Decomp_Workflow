"""Import read-only Build Graph evidence alongside the workflow's byte-match ledger."""

from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
import gzip
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile


ROOT = Path(__file__).resolve().parents[2]
GRAPH = ROOT.parent / "b5-builds-graph"
DESTINATION = ROOT / "progress" / "bytematch" / "build_graph"
PUBLIC_NAMES = DESTINATION.parent / "artist_graph_names.jsonl"
ARTIST = "2008-01-31_main_x360_artist"
KINDS = ("function", "global", "type")
FORMAT = 1


def build_id(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", value):
        raise argparse.ArgumentTypeError(f"invalid build ID: {value!r}")
    return value


def json_rows(path: Path):
    with path.open(encoding="utf-8") as file:
        for line in file:
            if line.strip():
                yield json.loads(line)


def read_proposals(path: Path, builds: set[str] | None):
    proposals = defaultdict(dict)
    if not path.is_file():
        return proposals
    for row in json_rows(path):
        if (builds is not None and row["target_build_id"] not in builds) or row["evidence_type"] != "ai_inferred":
            continue
        key = (row["target_build_id"], row["kind"])
        address = f"0x{int(row['target_ea'], 16):X}"
        scope = row.get("scope", "cluster")
        confidence = row["confidence"]
        if (address in proposals[key] or not 0.50 <= confidence < 1.0
                or scope not in ("cluster", "target") or (scope == "target" and confidence > 0.95)):
            raise ValueError(f"{path}: invalid or duplicate proposal for {key} {address}")
        proposals[key][address] = {
            "name": row["canonical_name"],
            "evidence_type": row["evidence_type"],
            "confidence": confidence,
            "source_build_id": row["source_build_id"],
            "scope": scope,
            "reasoning": row["reasoning"],
        }
    return proposals


def symbol_rows(db, build, kind, proposals, reviewed):
    if reviewed:
        db.execute("DELETE FROM reviewed_addresses")
        spellings = {text for address in proposals for text in (address, address.upper(), address.lower())}
        db.executemany("INSERT INTO reviewed_addresses VALUES (?)", ((text,) for text in spellings))
    address_join = "JOIN reviewed_addresses a ON a.ea=o.ea" if reviewed else ""
    query = f"""
        SELECT o.ea, o.raw_name, o.prototype, o.size, o.source_file,
               o.confidence AS own_confidence, o.evidence_type AS own_evidence,
               s.canonical_name, e.name AS graph_name,
               x.entity_id, x.method, x.evidence_type, x.confidence,
               EXISTS (SELECT 1 FROM xshapes sh WHERE sh.build_id=o.build_id AND sh.ea=o.ea) AS code_start
        FROM occurrences o
        {address_join}
        JOIN xmap x USING (build_id, symbol_id)
        JOIN xentities e USING (entity_id)
        JOIN symbols s ON s.id=x.symbol_id
        WHERE o.build_id=? AND x.kind=? AND o.ea!='' AND e.named=1
        ORDER BY o.ea, s.canonical_name, o.raw_name
    """
    seen = set()
    found = set()
    for symbol in db.execute(query, (build, kind)):
        address = f"0x{int(symbol['ea'], 16):X}"
        reviewed_name = symbol["method"] == "artist_review"
        recorded = symbol["confidence"] >= 1.0 if reviewed_name else symbol["own_confidence"] >= 1.0
        row = {
            "ea": address,
            "name": (symbol["canonical_name"] if recorded and not reviewed_name
                     else symbol["graph_name"]),
            "confidence": 1.0 if recorded else min(0.95, symbol["confidence"]),
            "evidence_type": symbol["own_evidence"] if recorded and not reviewed_name else symbol["evidence_type"],
            "method": symbol["method"],
            "recorded": recorded,
            "entity_id": symbol["entity_id"],
        }
        # A PS3 descriptor can share a symbol with its code address.
        if kind == "function":
            row["code_start"] = bool(symbol["code_start"])
        for field in ("raw_name", "prototype", "size", "source_file"):
            if symbol[field]:
                row[field] = symbol[field]
        proposal = proposals.get(address)
        if proposal:
            found.add(address)
            row["proposal"] = proposal
            row["proposal_agrees"] = row["name"] == proposal["name"]
        key = (address, row["name"], row.get("raw_name"), row.get("prototype"))
        if key not in seen:
            seen.add(key)
            yield row
    for address in sorted(proposals.keys() - found, key=lambda a: int(a, 16)):
        yield {"ea": address, "recorded": False, "proposal": proposals[address]}


def type_rows(db, build, layouts=False):
    def evidence(row, recorded):
        result = dict(row)
        if members := result.pop("members_json", None):
            result["members"] = json.loads(members)
        result["recorded"] = recorded
        return result

    # Keep the graph's recorded and inferred layouts as distinct evidence when both exist.
    for row in db.execute(
        """SELECT s.canonical_name AS name, l.kind AS layout_kind, 'recorded' AS layout_status,
                  l.size_bytes, l.member_count, l.layout_hash, CASE WHEN ? THEN l.members_json END AS members_json
           FROM type_layouts l JOIN symbols s ON s.id=l.type_symbol_id
           WHERE l.build_id=? ORDER BY s.canonical_name, l.type_symbol_id""", (layouts, build)
    ):
        yield evidence(row, True)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='xtypes'").fetchone():
        return
    for row in db.execute(
        """SELECT s.canonical_name AS name, x.kind AS layout_kind, x.status AS layout_status, x.abi_mode,
                  x.source_build AS source_build_id, x.confidence, x.size_bytes, x.member_count, x.layout_hash,
                  CASE WHEN ? THEN b.members_json END AS members_json
           FROM xtypes x JOIN symbols s ON s.id=x.type_symbol_id
           LEFT JOIN xtype_blobs b ON b.layout_hash=x.layout_hash
           WHERE x.build_id=? ORDER BY s.canonical_name, x.type_symbol_id""", (layouts, build)
    ):
        yield evidence(row, False)


def write_rows(path, header, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    count = 0
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(json.dumps(header, ensure_ascii=False) + "\n")
            for entry in entries:
                file.write(json.dumps(entry, ensure_ascii=False) + "\n")
                count += 1
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return count


def import_names(database, proposals_path, output, builds, kinds, *, layouts=False, reviewed=False):
    proposals = read_proposals(proposals_path, set(builds) if builds else None)
    if reviewed:
        builds = builds or sorted({build for build, _ in proposals})
        if not builds:
            raise ValueError(f"{proposals_path}: no reviewed proposals to import")
        if "type" in kinds:
            raise ValueError("use a regular import to refresh types")
        output = output / "reviewed"
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        versions = {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM xmeta")}
        if not versions.get("generated"):
            raise ValueError("Build Graph has no completed cross-map")
        indexed = {row["build_id"]: row for row in db.execute("SELECT id,build_id,arch,endian FROM builds")}
        if missing := set(builds) - indexed.keys():
            raise ValueError(f"Build Graph has no build(s) {', '.join(sorted(missing))}")
        if reviewed:
            db.execute("CREATE TEMP TABLE reviewed_addresses (ea TEXT PRIMARY KEY) WITHOUT ROWID")
        for build in dict.fromkeys(builds):
            entry = indexed[build]
            for kind in dict.fromkeys(kinds):
                header = {
                    "format": FORMAT,
                    "build_id": build,
                    "kind": kind,
                    "arch": entry["arch"],
                    "endian": entry["endian"],
                    "crossmap_generated": versions["generated"],
                }
                if kind == "type":
                    header["types_generated"] = versions.get("xtypes_generated")
                    entries = type_rows(db, entry["id"], layouts)
                else:
                    entries = symbol_rows(db, entry["id"], kind, proposals[build, kind], reviewed)
                path = output / build / f"{kind}.jsonl"
                count = write_rows(path, header, entries)
                print(f"{build} {kind}: {count:,} rows -> {path}")


@lru_cache(maxsize=1)
def universe_functions():
    path = DESTINATION.parent / "universe.json.gz"
    if path.is_file():
        with gzip.open(path, "rt", encoding="utf-8") as file:
            return {
                int(ea, 16): {"size": size, "name": name, "category": category, "tu": tu}
                for ea, size, name, category, _, tu in json.load(file)["functions"]
            }
    return {}


def load_artist_review(path):
    if not path or not path.is_file():
        return {}
    rows = json_rows(path)
    header = next(rows)
    if header["schema"] != 1 or header["build_id"] != ARTIST:
        raise ValueError(f"{path}: expected an ARTIST function review")
    entries = {}
    for row in rows:
        address = int(row["target_ea"], 16)
        if address in entries:
            raise ValueError(f"{path}: duplicate review address {address:08X}")
        if row["extent"] != "parent_sdk_extent":
            entries[address] = row
    return entries


def export_dashboard_names(output, revision, path, review_path=None):
    snapshot = output / ARTIST / "function.jsonl"
    rows = json_rows(snapshot)
    header = next(rows)
    if (header["format"], header["build_id"], header["kind"]) != (FORMAT, ARTIST, "function"):
        raise ValueError(f"{snapshot}: expected the ARTIST function import")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("provide the full Build Graph commit for the imported snapshot")
    census = universe_functions()
    if not census:
        raise ValueError("the byte-match universe is missing")
    review = load_artist_review(review_path)
    candidates = defaultdict(dict)
    for row in rows:
        address = int(row["ea"], 16)
        local = census.get(address)
        name = row.get("name")
        if not local or local["category"] != "unnamed" or not name:
            continue
        audited = review.get(address)
        if audited and (audited["ledger_size"], audited["atlas_size"], audited["canonical_name"]) != (
                local["size"], row.get("size"), name):
            continue
        if not audited and local["size"] != row.get("size"):
            continue
        if re.match(r"^(?:\[|\?|\$|\.?_Z|\.+|(?:sub|loc|off|unk|nullsub|unknown_libname|def)_)", name):
            continue
        recorded = row["recorded"]
        proposal = row.get("proposal", {})
        reviewed = row["method"] == "ai" and proposal.get("name") == name
        if not audited and not recorded and not reviewed and (row["confidence"] < 0.90 or row["evidence_type"] == "stripped"):
            continue
        entry = {
            "artist": f"{address:08X}", "size": local["size"], "name": name,
            "recorded": recorded, "evidence_type": row["evidence_type"], "confidence": row["confidence"],
        }
        if audited:
            entry.update(recorded=audited["confidence"] == 1, evidence_type=audited["evidence_type"],
                         confidence=audited["confidence"], extent=audited["extent"])
        if name.startswith("ARTISTCRT::"):
            entry["label_kind"] = "reconstructed_initializer"
        candidates[address][name] = entry
    # An address with multiple eligible names needs a separate review before publication.
    entries = [next(iter(options.values())) for _, options in sorted(candidates.items()) if len(options) == 1]
    if not entries:
        raise ValueError("no ARTIST graph names agree with unnamed byte-match extents")
    meta = {"schema": 1, "build_id": ARTIST, "graph_revision": revision,
            "crossmap_generated": header["crossmap_generated"]}
    count = write_rows(path, meta, entries)
    print(f"{count:,} ARTIST display names ({sum(e['recorded'] for e in entries):,} recorded) -> {path}")


def show(output, build, kinds, query, limit):
    exact_address = f"0x{int(query, 16):X}" if re.fullmatch(r"0x[0-9A-Fa-f]+", query, re.I) else None
    total = 0
    available = False
    for kind in kinds:
        path = output / build / f"{kind}.jsonl"
        if not path.is_file():
            continue
        available = True
        rows = json_rows(path)
        header = next(rows)
        if (header["format"], header["build_id"], header["kind"]) != (FORMAT, build, kind):
            raise ValueError(f"{path}: snapshot header does not match the query")
        for row in rows:
            proposal = row.get("proposal", {})
            names = (row.get("name", ""), proposal.get("name", ""))
            matches = row.get("ea") == exact_address if exact_address else any(
                query.casefold() in name.casefold() for name in names
            )
            if matches:
                if total < limit:
                    result = {**header, **row}
                    if build == ARTIST and kind == "function" and row.get("ea"):
                        result["byte_match_universe"] = universe_functions().get(int(row["ea"], 16))
                    print(json.dumps(result, ensure_ascii=False))
                total += 1
    if not available:
        raise ValueError(f"no import for {build}; run work graph-names import --build {build}")
    if not total:
        print(f"No graph evidence found for {query!r} in {build}.")
        return 1
    if total > limit:
        print(f"{total - limit} further matches")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="work graph-names", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    load = commands.add_parser("import", help="refresh the local ledger reference from SQLite")
    load.add_argument("--db", type=Path, default=GRAPH / "graph" / "builds_graph.db")
    load.add_argument("--ai-mappings", type=Path, help="AI ledger from the same Build Graph snapshot")
    load.add_argument("--out", type=Path, default=DESTINATION)
    load.add_argument("--build", action="append", type=build_id)
    load.add_argument("--kind", action="append", choices=KINDS)
    load.add_argument("--layouts", action="store_true", help="include member layouts in type records")
    load.add_argument("--reviewed", action="store_true", help="import only reviewed proposals, across all builds by default")
    lookup = commands.add_parser("show", help="look up an imported address or part of a name")
    lookup.add_argument("query")
    lookup.add_argument("--build", default=ARTIST, type=build_id)
    lookup.add_argument("--kind", action="append", choices=KINDS)
    lookup.add_argument("--out", type=Path, default=DESTINATION)
    lookup.add_argument("--reviewed", action="store_true", help="search the reviewed proposals import")
    lookup.add_argument("--limit", type=int, default=20)
    publish = commands.add_parser("export-dashboard", help="write the names-only ARTIST catalogue for public CI")
    publish.add_argument("--revision", required=True, help="full Build Graph commit for this snapshot")
    publish.add_argument("--out", type=Path, default=DESTINATION, help="directory with the local imported snapshots")
    publish.add_argument("--catalogue", type=Path, default=PUBLIC_NAMES)
    publish.add_argument("--review", type=Path, default=GRAPH / "mappings" / "artist_function_review.jsonl")
    args = parser.parse_args(argv)
    try:
        if args.command == "import":
            proposals = args.ai_mappings or args.db.parent.parent / "mappings" / "ai_mappings.jsonl"
            builds = args.build if args.reviewed else (args.build or [ARTIST])
            kinds = args.kind or (KINDS[:2] if args.reviewed else KINDS)
            import_names(args.db, proposals, args.out, builds, kinds, layouts=args.layouts, reviewed=args.reviewed)
            return 0
        if args.command == "export-dashboard":
            export_dashboard_names(args.out, args.revision, args.catalogue, args.review)
            return 0
        if args.limit < 1:
            parser.error("--limit must be positive")
        output = args.out / "reviewed" if args.reviewed else args.out
        return show(output, args.build, args.kind or KINDS, args.query, args.limit)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"graph-names: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
