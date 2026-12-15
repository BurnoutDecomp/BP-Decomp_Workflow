"""Export committed ARTIST ledger snapshots as objdiff v2 JSON. No build required."""
import argparse
from collections import defaultdict
import gzip
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile

import ledger

CATEGORIES = {"game": "Game and middleware", "sdk": "XDK libraries and imports",
              "unnamed": "Unidentified"}
VERSION = "BREAKER_ISLAND_ARTIST"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def snapshot(revision, native, branch):
    """Read one immutable workflow tree and its certified native source tree."""
    commit = git(ledger.REPO, "rev-parse", "--verify", "--end-of-options",
                 revision + "^{commit}").decode().strip()
    root = "progress/bytematch/"
    certified = git(ledger.REPO, "log", "-1", "--format=%H", commit, "--",
                    root + "state.json").decode().strip()
    if not certified or git(ledger.REPO, "diff", "--name-only", certified, commit, "--", root):
        raise ValueError("ledger changed since the last verification")
    state = json.loads(git(ledger.REPO, "show", commit + ":" + root + "state.json"))
    sha = state["verified_commit"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("expected full verified_commit")
    git(native, "merge-base", "--is-ancestor", sha, branch)
    blobs = {}
    for entry in git(native, "ls-tree", "-rz", sha).split(b"\0"):
        if entry:
            info, path = entry.split(b"\t", 1)
            blobs[path.decode()] = info.split()[2].decode()
    data = git(ledger.REPO, "archive", commit, root)
    records = []
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive:
            if member.name.startswith(root + "objects/") and member.name.endswith(".json"):
                record = json.load(archive.extractfile(member))
                if (record["schema"] != ledger.SCHEMA or
                        member.name != root + "objects/" + record["source"] + ".json"):
                    raise ValueError(f"invalid record {member.name}")
                records.append(record)
        universe = json.loads(gzip.decompress(archive.extractfile(root + "universe.json.gz").read()))
    if not records or len(records) != state["sources"]:
        raise ValueError("incomplete verified snapshot")
    return sha, report(universe, records, blobs)


def measures(items, units):
    # Union independently at each scope: overlapping functions retain their real sizes.
    def coverage(rows):
        ranges = ((int(f["metadata"]["virtual_address"]), int(f["size"])) for f in rows)
        return sum(end - start for start, end in ledger.merged_extents(ranges))

    exact = [f for f in items if f["fuzzy_match_percent"] == 100]
    total, matched = coverage(items), coverage(exact)
    return dict(total_code=str(total), matched_code=str(matched),
                matched_code_percent=100 * matched / total if total else 0,
                total_functions=len(items), matched_functions=len(exact),
                matched_functions_percent=100 * len(exact) / len(items) if items else 0,
                total_units=units, complete_units=0, complete_code="0", complete_data="0",
                total_data="0", matched_data="0", fuzzy_match_percent=0,
                matched_data_percent=0, complete_code_percent=0, complete_data_percent=0)


def report(universe, records, blobs):
    functions = {}
    for row in universe["functions"]:
        address, size, name, category, area, tu = row
        if category not in CATEGORIES or size <= 0:
            raise ValueError(f"invalid function {address}")
        prior = functions.setdefault(address, row)
        if prior[1] != size or prior[3] != category:
            raise ValueError(f"conflicting aliases at {address}")
    stale = ledger.staleness(records, blobs)
    current = [r for r in records if r.get("compiled") and stale[r["source"]] == "current"]
    best = ledger.best_verdicts(current, {a: row[1] for a, row in functions.items()})
    groups = {key: defaultdict(list) for key in CATEGORIES}
    sources = defaultdict(set)
    providers = universe.get("meta", {}).get("providers", {})
    for address, size, name, category, area, tu in sorted(functions.values()):
        source = None
        exact = False
        if category == "game":
            measurement, provider, valid = best.get(address, ({}, None, False))
            exact = valid and measurement["status"] == "exact"
            home = tu and "src/" + tu.removeprefix("src/")
            source = home if home in blobs else provider
            unit = tu or source or "Unassigned"
            if source:
                sources[unit].add(source)
        elif category == "sdk":
            unit = providers.get(address, area or "XDK").replace("\\", "/")
        else:
            unit = "Unidentified"
        groups[category][unit].append(dict(
            name=name or f"sub_{address}", size=str(size), fuzzy_match_percent=100 if exact else 0,
            metadata=dict(virtual_address=str(int(address, 16)))))

    units = []
    categories = []
    all_items = []
    for category, label in CATEGORIES.items():
        items = []
        start = len(units)
        for unit, rows in sorted(groups[category].items()):
            metadata = dict(progress_categories=[category], complete=False)
            if category == "game" and len(sources[unit]) == 1:
                metadata["source_path"] = next(iter(sources[unit]))
            units.append(dict(name=category + "/" + unit, metadata=metadata,
                              sections=[], functions=rows, measures=measures(rows, 1)))
            items.extend(rows)
        categories.append(dict(id=category, name=label, measures=measures(items, len(units) - start)))
        all_items.extend(items)
    return dict(version=2, measures=measures(all_items, len(units)), units=units, categories=categories)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=ledger.REPO / "b5-x360")
    parser.add_argument("--branch", default="x360", choices=["x360", "origin/x360"])
    parser.add_argument("--revision", default="HEAD", help="workflow Git revision")
    parser.add_argument("--expect", help="require this native SHA, e.g. GITHUB_SHA")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--history", type=int, default=1, metavar="N",
                        help="include the last N verification snapshots, newest per native SHA")
    args = parser.parse_args()
    if args.history < 1:
        parser.error("--history must be positive")
    revision = git(ledger.REPO, "rev-parse", "--verify", "--end-of-options",
                   args.revision + "^{commit}").decode().strip()
    sha, result = snapshot(revision, args.native, args.branch)
    if args.expect is not None and sha != args.expect:
        parser.error(f"verified {sha}, expected {args.expect}")
    revisions = git(ledger.REPO, "log", "--first-parent", "--format=%H", f"-{args.history}",
                    revision, "--", "progress/bytematch/state.json").decode().splitlines()
    points = {sha: result["measures"]}
    for rev in revisions[1:]:
        measured, old = snapshot(rev, args.native, args.branch)
        points.setdefault(measured, old["measures"])
    history = []
    for measured, totals in reversed(points.items()):
        stamp, message = git(args.native, "show", "-s", "--format=%cI%n%B", measured).decode().split("\n", 1)
        history.append(dict(timestamp=stamp, commit_sha=measured, commit_message=message.strip(),
                            measures=totals))
    manifest = dict(commit=sha, versions={VERSION: dict(report="report.json")})
    args.out.mkdir(parents=True, exist_ok=True)
    for filename, value in [("report.json", result), ("history.json", history), ("reports.json", manifest)]:
        ledger.write_atomic(args.out / filename, json.dumps(value, separators=(",", ":")) + "\n")
    print(sha, result["measures"])


if __name__ == "__main__":
    main()
