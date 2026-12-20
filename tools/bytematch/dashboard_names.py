"""Use reviewed ARTIST names in the public summary after computing byte-match verdicts."""

import json
import re

import ledger
from dashboard_sources import apply_catalogue
from reconcile_artist import verify_summary


ARTIST = "2008-01-31_main_x360_artist"
CATALOGUE = ledger.LEDGER / "artist_graph_names.jsonl"


def load_catalogue(path):
    with path.open(encoding="utf-8") as file:
        rows = (json.loads(line) for line in file if line.strip())
        meta = next(rows)
        if (meta["schema"], meta["build_id"]) != (1, ARTIST):
            raise ValueError(f"{path}: expected an ARTIST name catalogue")
        names = {}
        for row in rows:
            address = row["artist"]
            if address in names or not re.fullmatch(r"[A-F0-9]{8}", address):
                raise ValueError(f"{path}: invalid or duplicate address {address}")
            name, confidence = row["name"], row["confidence"]
            if not name.strip() or row["size"] < 1 or not 0 <= confidence <= 1:
                raise ValueError(f"{path}: invalid name evidence for ARTIST {address}")
            if row["recorded"] != (confidence == 1) or not row["evidence_type"]:
                raise ValueError(f"{path}: inconsistent provenance for ARTIST {address}")
            names[address] = row
    return meta, names


def apply(summary, meta, names, measured=()):
    # Work on the already measured rows. A name never gets an exact or SDK verdict from this import.
    if "build_graph_names" in summary["meta"]:
        raise ValueError("Generate a fresh byte-match summary before applying Build Graph names")
    totals = summary["totals"]
    areas = {row["area"]: row for row in summary["areas"]}
    adopted = {}
    byte_count = recorded = 0
    for row in summary["functions"]:
        address, _, size, status, _, _, _, area_index, _ = row
        evidence = names.get(address)
        if status != "unnamed" or address in measured or not evidence or evidence["size"] != size:
            continue
        row[1] = evidence["name"]
        row[3] = "missing"
        totals["unnamed"]["functions"] -= 1
        totals["unnamed"]["bytes"] -= size
        ledger._add(totals["game"], "missing", size, 0)
        area = summary["area_names"][area_index]
        if area not in areas:
            areas[area] = {"area": area, **ledger._bucket()}
        ledger._add(areas[area], "missing", size, 0)
        adopted[address] = {field: evidence[field] for field in
                            ("evidence_type", "confidence", "recorded", "extent", "label_kind") if field in evidence}
        byte_count += size
        recorded += evidence["recorded"]
    summary["areas"] = sorted(areas.values(), key=lambda row: (-row["bytes"], row["area"]))
    summary["meta"]["build_graph_names"] = {
        **meta,
        "added_functions": len(adopted),
        "added_bytes": byte_count,
        "recorded": recorded,
        "inferred": len(adopted) - recorded,
    }
    summary["graph_name_evidence"] = adopted
    return len(adopted)


def main():
    summary = json.loads(ledger.SUMMARY.read_text(encoding="utf-8"))
    verify_summary(summary)
    if CATALOGUE.is_file():
        measured = {row["artist"] for record in ledger.load_records() for row in record["functions"]
                    if row.get("artist") and row["status"] in ledger.RANK}
        count = apply(summary, *load_catalogue(CATALOGUE), measured=measured)
        print(f"Published {count:,} ARTIST names from Build Graph")
    apply_catalogue(summary)
    ledger.write_summary(summary)


if __name__ == "__main__":
    main()
