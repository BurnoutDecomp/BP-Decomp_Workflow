"""Reconcile ARTIST's byte-match census with verified exception data boundaries."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import tempfile

import ledger


INVENTORY = ledger.LEDGER / "artist_inventory.json"
ARTIST = "2008-01-31_main_x360_artist"


def load_inventory(path: Path):
    source = json.loads(path.read_text(encoding="utf-8"))
    if source["schema"] != 1 or source["build_id"] != ARTIST:
        raise ValueError(f"{path}: expected an ARTIST inventory")
    exclusions = {}
    for row in source["exception_data"]:
        address = row["artist"]
        if (address in exclusions or row["size"] != 8
                or int(row["function_ea"], 16) != int(address, 16) + 8
                or int(row["pdata_flags"], 16) >> 30 != 3):
            raise ValueError(f"{path}: invalid exception header at {address}")
        exclusions[address] = row["size"]
    return source, exclusions


def apply(universe, source, exclusions, measured):
    """Keep measured or named entries protected and remove only attested data rows."""
    retained = []
    removed = 0
    for row in universe["functions"]:
        address, size, name, category, *_ = row
        if address not in exclusions:
            retained.append(row)
            continue
        if size != exclusions[address] or category != "unnamed" or name.lower() != f"sub_{address.lower()}" or address in measured:
            raise ValueError(f"ARTIST {address}: exception header disagrees with the current ledger")
        removed += 1
    meta = universe["meta"]
    stamp = {"graph_revision": source["graph_revision"], "crt_functions": source["crt_functions"],
             "crt_bytes": source["crt_bytes"], "exception_data_entries": len(exclusions),
             "exception_data_bytes": sum(exclusions.values())}
    old_stamp = meta.get("build_graph_inventory")
    if removed:
        universe["functions"] = retained
        meta["functions"] = len(retained)
        meta["categories"] = dict(Counter(row[3] for row in retained))
        if "ida" in meta.get("sizes", {}):
            meta["sizes"]["ida"] -= removed
    meta["build_graph_inventory"] = stamp
    return removed, removed != 0 or old_stamp != stamp


def reconcile(path=ledger.UNIVERSE, inventory=INVENTORY):
    if not inventory.is_file():
        return 0
    source, exclusions = load_inventory(inventory)
    if not exclusions:
        return 0
    measured = {f["artist"] for record in ledger.load_records() for f in record["functions"]
                if f.get("artist") and f["status"] in ledger.RANK}
    universe = ledger.load_universe(path)
    removed, changed = apply(universe, source, exclusions, measured)
    if changed:
        with tempfile.TemporaryDirectory(dir=path.parent) as temporary:
            scratch = Path(temporary) / path.name
            ledger.write_universe(universe, scratch)
            os.replace(scratch, path)
    print(f"ARTIST inventory: {removed} exception-data entries removed from the function census")
    return removed


def verify_summary(summary, inventory=INVENTORY):
    if not inventory.is_file():
        return
    source, exclusions = load_inventory(inventory)
    meta = summary["meta"]["universe"].get("build_graph_inventory") or {}
    if meta.get("graph_revision") != source["graph_revision"] or any(
        row[0] in exclusions for row in summary["functions"]
    ):
        raise ValueError("Reconcile the ARTIST universe before publishing the byte-match summary")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--universe", type=Path, default=ledger.UNIVERSE)
    parser.add_argument("--inventory", type=Path, default=INVENTORY)
    args = parser.parse_args(argv)
    reconcile(args.universe, args.inventory)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
