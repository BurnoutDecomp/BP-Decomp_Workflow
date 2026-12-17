"""Export committed ARTIST ledger snapshots as objdiff v2 JSON. No build required."""
import argparse
from collections import defaultdict
import gzip
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import time

import ledger
import link_coverage

CATEGORIES = {"game": "Game and middleware", "sdk": "XDK libraries and imports",
              "unnamed": "Unidentified"}
VERSION = "BREAKER_ISLAND_ARTIST"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def link_proof(revision):
    """The link evidence committed in one workflow revision, if any."""
    if not git(ledger.REPO, "ls-tree", revision, "--", link_coverage.PATH):
        return None
    return json.loads(git(ledger.REPO, "show", revision + ":" + link_coverage.PATH))


def is_ancestor(native, older, newer):
    try:
        git(native, "merge-base", "--is-ancestor", older, newer)
    except subprocess.CalledProcessError:
        return False
    return True


def recorder_moved_on(sha):
    """Link evidence is produced only while the ledger certifies its head."""
    state = json.loads(git(ledger.REPO, "show", "origin/main:progress/bytematch/state.json"))
    return state["verified_commit"] != sha


def carried_link(commit, sha, native):
    """Keep the last verified link line until a newer link proof replaces it.

    The carried proof is the one committed at or before this ledger revision,
    for this native head or one of its ancestors."""
    proof = link_proof(commit)
    if proof is None or (proof["head"] != sha and not is_ancestor(native, proof["head"], sha)):
        print(f"No verified link coverage for {sha[:12]}. Exporting matching only.")
        return set()
    linked = link_coverage.addresses(proof)
    print(f"No verified link coverage for {sha[:12]}. Carrying forward the link verified at "
          f"{proof['head'][:12]}.")
    return linked


def link_addresses(commit, sha, *, wait=False, history_tip=None, native=None):
    """Accept the linker's evidence for this exact native and ledger tree.

    Given the native tree, a head without its own evidence carries forward the
    last verified link instead of exporting matching only."""
    tree = git(ledger.REPO, "rev-parse", commit + ":progress/bytematch").decode().strip()
    deadline = time.monotonic() + (45 * 60 if wait else 0)
    revision = history_tip or commit
    while True:
        # A link normally lands after the state commit. Restrict historical
        # searches to evidence visible at the requested workflow revision.
        candidates = [revision]
        if revision != commit:
            candidates = git(ledger.REPO, "log", "--first-parent", "--format=%H",
                             "-S" + tree, commit + ".." + revision, "--",
                             link_coverage.PATH).decode().splitlines() + [commit]
        for candidate in candidates:
            proof = link_proof(candidate)
            if proof is not None and proof["head"] == sha and proof["ledger_tree"] == tree:
                return link_coverage.addresses(proof)
        # Once the recorder certifies a later head, no proof for this one can follow.
        if (time.monotonic() >= deadline
                or (revision == "origin/main" and recorder_moved_on(sha))):
            if native is not None:
                return carried_link(commit, sha, native)
            print(f"No verified link coverage for {sha[:12]}. Exporting matching only.")
            return set()
        if revision != commit:
            time.sleep(30)
        git(ledger.REPO, "fetch", "--quiet", "origin", "main")
        revision = "origin/main"


def snapshot(revision, native, branch, *, expected=None, history_tip=None):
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
    if expected is not None and sha != expected:
        raise ValueError(f"verified {sha}, expected {expected}")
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
    wait = bool(expected and os.environ.get("GITHUB_REPOSITORY") == "BurnoutDecomp/b5-decomp"
                and os.environ.get("GITHUB_SHA") == expected)
    linked = link_addresses(commit, sha, wait=wait, history_tip=history_tip, native=native)
    return sha, report(universe, records, blobs, linked)


def similarity(items):
    """Weight by bytes, counting each overlapping byte at its best score once."""
    events = []
    for item in items:
        start = int(item["metadata"]["virtual_address"])
        events.append((start, 1, item["fuzzy_match_percent"]))
        events.append((start + int(item["size"]), -1, item["fuzzy_match_percent"]))
    active = defaultdict(int)
    weighted = previous = 0
    for address, delta, score in sorted(events):
        if active:
            weighted += (address - previous) * max(active)
        active[score] += delta
        if not active[score]:
            del active[score]
        previous = address
    return weighted


def measures(total, matched, functions, exact, units, fuzzy):
    """Map dashboard counts to objdiff v2, whose byte counts are uint64 strings."""
    return dict(total_code=str(total), matched_code=str(matched),
                matched_code_percent=100 * matched / total if total else 0,
                total_functions=functions, matched_functions=exact,
                matched_functions_percent=100 * exact / functions if functions else 0,
                total_units=units, complete_units=0, complete_code="0", complete_data="0",
                total_data="0", matched_data="0", fuzzy_match_percent=fuzzy,
                matched_data_percent=0, complete_code_percent=0, complete_data_percent=0)


def coverage(rows):
    ranges = ((int(f["metadata"]["virtual_address"]), int(f["size"])) for f in rows)
    return sum(end - start for start, end in ledger.merged_extents(ranges))


def group_measures(items, units):
    exact = [f for f in items if f["fuzzy_match_percent"] == 100]
    total, matched = coverage(items), coverage(exact)
    return measures(total, matched, len(items), len(exact), units,
                    similarity(items) / total if total else 0)


def set_completion(totals, units):
    complete = [unit for unit in units if unit["metadata"]["complete"]]
    size = coverage(f for unit in complete for f in unit["functions"])
    total = int(totals["total_code"])
    totals.update(complete_units=len(complete), complete_code=str(size),
                  complete_code_percent=100 * size / total if total else 0)


def report(universe, records, blobs, linked=frozenset()):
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
    summary = ledger.build_summary(dict(universe, functions=list(functions.values())), current,
                                   head_blobs=blobs)
    groups = {key: defaultdict(list) for key in CATEGORIES}
    sources = defaultdict(set)
    incomplete = set()
    providers = universe.get("meta", {}).get("providers", {})
    for address, name, size, status, score, source_index, stale_extent, *_ in sorted(summary["functions"]):
        category, area, tu = functions[address][3:]
        # The console's SDK providers count as matches in the whole-image ring.
        if status in ("exact", "sdk"):
            score = 100
        elif stale_extent or status != "nonmatching" or not 0 <= score < 100:
            score = 0
        if category == "game":
            provider = summary["sources"][source_index] if source_index >= 0 else None
            home = tu and "src/" + tu.removeprefix("src/")
            source = home if home in blobs else provider
            unit = tu or source or "Unassigned"
            if source:
                sources[unit].add(source)
        elif category == "sdk":
            unit = providers.get(address, area or "XDK").replace("\\", "/")
        else:
            unit = "Unidentified"
        if address not in linked or stale_extent or status in ("missing", "unnamed"):
            incomplete.add((category, unit))
        groups[category][unit].append(dict(
            name=name or f"sub_{address}", size=str(size), fuzzy_match_percent=score,
            metadata=dict(virtual_address=str(int(address, 16)))))

    units = []
    categories = []
    totals = summary["totals"]
    for category, label in CATEGORIES.items():
        items = []
        start = len(units)
        for unit, rows in sorted(groups[category].items()):
            metadata = dict(progress_categories=[category], complete=(category, unit) not in incomplete)
            if category == "game" and len(sources[unit]) == 1:
                metadata["source_path"] = next(iter(sources[unit]))
            units.append(dict(name=category + "/" + unit, metadata=metadata,
                              sections=[], functions=rows, measures=group_measures(rows, 1)))
            set_completion(units[-1]["measures"], [units[-1]])
            items.extend(rows)
        group = group_measures(items, len(units) - start)
        set_completion(group, units[start:])
        bucket = totals[category]
        if group["total_functions"] != bucket["functions"]:
            raise ValueError(f"{category} function count disagrees with the dashboard")
        # The ledger sums game extents. Only overlapping catalogues need the
        # interval-weighted fallback used for objdiff's additional groupings.
        if category == "game" and bucket["bytes"] and int(group["total_code"]) == bucket["bytes"]:
            group["fuzzy_match_percent"] = 100 * bucket["fuzzy_bytes"] / bucket["bytes"]
        categories.append(dict(id=category, name=label, measures=group))
    whole = totals["all"]
    if sum(u["measures"]["matched_functions"] for u in units) != whole["matched"]:
        raise ValueError("matched function count disagrees with the dashboard")
    # The dashboard's similarity meter always describes our source alone.
    game = next(c["measures"] for c in categories if c["id"] == "game")
    overall = measures(whole["bytes"], whole["matched_bytes"], whole["functions"],
                       whole["matched"], len(units), game["fuzzy_match_percent"])
    set_completion(overall, units)
    return dict(version=2, measures=overall, units=units, categories=categories)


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
    # Native push jobs start before the recorder has finished its post-push XEX.
    sha, result = snapshot(revision, args.native, args.branch, expected=args.expect)
    revisions = git(ledger.REPO, "log", "--first-parent", "--format=%H", f"-{args.history}",
                    revision, "--", "progress/bytematch/state.json").decode().splitlines()
    points = {sha: result["measures"]}
    for rev in revisions[1:]:
        measured, old = snapshot(rev, args.native, args.branch, history_tip=revision)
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
