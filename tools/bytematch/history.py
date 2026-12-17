"""Replay verified x360 ledger snapshots into ByteMatch's measures-only history format."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlencode

import ledger
import link_coverage
import objdiff_report as exporter

ROOT = "progress/bytematch/"
FIRST_RECORD = "799f82521e8e597e3b153c6b7d2a8a4e4f501805"
RESOURCES_FIX = "fc4aefea63b643d5dc256388d7b42bf3b5bc17a9"


def tree(repo, revision, *paths):
    entries = exporter.git(repo, "ls-tree", "-rz", revision, "--", *paths)
    result = {}
    for entry in entries.split(b"\0"):
        if entry:
            info, path = entry.split(b"\t", 1)
            result[path.decode()] = info.split()[2].decode()
    return result


def blob(reader, oid):
    reader.stdin.write(oid.encode() + b"\n")
    reader.stdin.flush()
    header = reader.stdout.readline().split()
    if len(header) != 3 or header[:2] != [oid.encode(), b"blob"]:
        raise ValueError(f"unreadable Git blob {oid}")
    data = reader.stdout.read(int(header[2]))
    if reader.stdout.read(1) != b"\n":
        raise ValueError(f"truncated Git blob {oid}")
    return data


def load_objects(files, cache, reader):
    """Reuse unchanged JSON blobs across consecutive ledger trees."""
    prefix = ROOT + "objects/"
    records = {}
    for path, oid in files.items():
        if not path.startswith(prefix) or not path.endswith(".json"):
            continue
        source = path[len(prefix):-5]
        if source in cache and cache[source][0] == oid:
            records[source] = cache[source]
            continue
        record = json.loads(blob(reader, oid))
        if record["source"] != source or record["schema"] != ledger.SCHEMA:
            raise ValueError(f"invalid record {path} at {oid}")
        records[source] = (oid, record)
    return records


def revisions(tip):
    # The first recording omitted ignored Resources/ objects. Its direct repair
    # restores those records before any change to the state or catalogue.
    log = exporter.git(ledger.REPO, "log", "--first-parent", "--reverse", "--format=%H",
                       tip, "--", ROOT + "state.json")
    for rev in log.decode().splitlines():
        if rev == FIRST_RECORD and tip != rev:
            exporter.git(ledger.REPO, "merge-base", "--is-ancestor", RESOURCES_FIX, tip)
            rev = RESOURCES_FIX
        yield rev


def replay(native, points, accepted, links, reader):
    history = []
    cache = {}
    for index, rev in enumerate(points, 1):
        files = tree(ledger.REPO, rev, ROOT)
        state = json.loads(blob(reader, files[ROOT + "state.json"]))
        sha = state["verified_commit"]
        if sha not in accepted:
            raise ValueError(f"{rev}: {sha} is outside {branch}")
        cache = load_objects(files, cache, reader)
        records = [row for _, row in cache.values()]
        if not records or len(records) != state["sources"]:
            print(f"SKIP {rev} native {sha}: {len(records)}/{state['sources']} records", flush=True)
            continue
        blobs = tree(native, sha)
        stale = sum(status != "current" for status in ledger.staleness(records, blobs).values())
        if stale:
            print(f"SKIP {rev} native {sha}: {stale} stale sources", flush=True)
            continue
        universe = json.loads(gzip.decompress(blob(reader, files[ROOT + "universe.json.gz"])))
        linked = set()
        if sha in links:
            ledger_tree = exporter.git(ledger.REPO, "rev-parse", rev + ":progress/bytematch").decode().strip()
            if links[sha]["ledger_tree"] == ledger_tree:
                linked = link_coverage.addresses(links[sha])
        if not linked:
            # As the exporter does: keep the last verified link line, the proof committed
            # at or before this ledger revision for this head or an ancestor.
            committed = tree(ledger.REPO, rev, link_coverage.PATH)
            if committed:
                proof = json.loads(blob(reader, committed[link_coverage.PATH]))
                if proof["head"] == sha or exporter.is_ancestor(native, proof["head"], sha):
                    linked = link_coverage.addresses(proof)
        result = exporter.report(universe, records, blobs, linked)
        stamp, message = exporter.git(native, "show", "-s", "--format=%cI%n%B", sha).decode().split("\n", 1)
        history.append((rev, dict(timestamp=stamp, commit_sha=sha, commit_message=message.strip(),
                                  measures=result["measures"]), result["categories"]))
        if index % 20 == 0 or index in (1, len(points)):
            print(f"{index}/{len(points)}: {sha[:12]} {result['measures']['matched_code_percent']:.2f}%", flush=True)
    return history


def replay_chunk(native, points, accepted, links):
    with subprocess.Popen(["git", "cat-file", "--batch"], cwd=ledger.REPO,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as reader:
        rows = replay(native, points, accepted, links, reader)
        reader.stdin.close()
        if reader.wait():
            raise RuntimeError("git cat-file failed")
    return rows


def collect(native, branch, tip, jobs):
    accepted = set(exporter.git(native, "rev-list", branch).decode().splitlines())
    points = list(revisions(tip))
    links = {}
    for rev in exporter.git(ledger.REPO, "log", "--format=%H", tip, "--", link_coverage.PATH).decode().splitlines():
        proof = json.loads(exporter.git(ledger.REPO, "show", rev + ":" + link_coverage.PATH))
        links.setdefault(proof["head"], proof)
    if not points or jobs < 1:
        raise ValueError("need a positive job count and full ledger history")
    width = (len(points) + jobs - 1) // jobs
    latest = {}
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        chunks = [pool.submit(replay_chunk, native, points[i:i + width], accepted, links)
                  for i in range(0, len(points), width)]
        for chunk in chunks:
            for rev, row, categories in chunk.result():
                latest[row["commit_sha"]] = (rev, row, categories)
    if not latest:
        raise ValueError("no complete history available")
    return latest


def upload(path, full):
    """Keep the management token off the command line and out of generated files."""
    token = os.environ.get("BYTEMATCH_TOKEN")
    if not token or "\n" in token or "\r" in token:
        raise ValueError("missing or invalid BYTEMATCH_TOKEN")
    base = "https://bytematch.dev/api/v1/projects/BurnoutDecomp/b5-decomp"

    def post(endpoint, data, **params):
        query = urlencode(dict(version=exporter.VERSION, **params))
        with tempfile.TemporaryDirectory() as directory:
            compressed = Path(directory) / "report.json.gz"
            compressed.write_bytes(gzip.compress(data.read_bytes(), mtime=0))
            response = subprocess.run(
                ["curl", "--silent", "--show-error", "--fail-with-body", "--max-time", "180",
                 "--header", "@-", "--header", "Content-Type: application/json",
                 "--header", "Content-Encoding: gzip",
                 "--data-binary", "@" + str(compressed), f"{base}/{endpoint}?{query}"],
                input=f"Authorization: Bearer {token}\n".encode(), stdout=subprocess.PIPE)
        if response.returncode:
            raise RuntimeError(f"ByteMatch {endpoint} upload failed (curl {response.returncode})")
        return json.loads(response.stdout)

    rows = json.loads(path.read_bytes())
    if not set(full).issubset(row["commit_sha"] for row in rows):
        raise ValueError("requested full report absent from history")
    # History fills gaps independently. A failed full refresh can then be retried.
    result = post("history", path)
    if result["version"] != exporter.VERSION or result["added"] + result["skipped"] != len(rows):
        raise ValueError("unexpected history upload response")
    print(f"Added {result['added']} commits, {result['skipped']} already present")
    for row in rows:
        sha = row["commit_sha"]
        if not re.fullmatch("[0-9a-f]{40}", sha):
            raise ValueError("invalid native SHA")
        report_path = path.parent / f"{sha}.json"
        if sha in full:
            if json.loads(report_path.read_bytes())["measures"] != row["measures"]:
                raise ValueError(f"{sha}: full report disagrees with history")
            result = post("reports", report_path, commit=sha, commit_timestamp=row["timestamp"],
                          commit_message=row["commit_message"])
            if exporter.VERSION not in result["stored"]:
                raise ValueError(f"unexpected report upload response at {sha}")
            print(f"Refreshed full report for {sha}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=ledger.REPO / "b5-x360")
    parser.add_argument("--branch", choices=["x360", "origin/x360"], default="x360")
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--upload", action="store_true", help="upload an already generated history file")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--full", nargs="*", default=[], help="native SHAs to refresh as full reports")
    parser.add_argument("--with-categories", action="store_true",
                        help="include each commit's original category measures for decmp")
    args = parser.parse_args()
    if args.upload:
        upload(args.out, args.full)
        return
    tip = exporter.git(ledger.REPO, "rev-parse", "--verify", "--end-of-options",
                       args.revision + "^{commit}").decode().strip()
    latest = collect(args.native, args.branch, tip, args.jobs)
    rows = []
    for _, row, categories in latest.values():
        if args.with_categories:
            row["categories"] = categories
        rows.append(row)
    rows.sort(key=lambda row: datetime.fromisoformat(row["timestamp"]))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    for sha in args.full:
        if not re.fullmatch("[0-9a-f]{40}", sha) or sha not in latest:
            parser.error(f"no verified recording for {sha}")
        rev, row, _ = latest[sha]
        _, report = exporter.snapshot(rev, args.native, args.branch, expected=sha, history_tip=tip)
        if report["measures"] != row["measures"]:
            raise ValueError(f"{sha}: replay differs from full report")
        ledger.write_atomic(args.out.parent / f"{sha}.json", json.dumps(report, separators=(",", ":")))
    ledger.write_atomic(args.out, json.dumps(rows, separators=(",", ":")) + "\n")
    print(f"{len(rows)} verified native commits -> {args.out}")


if __name__ == "__main__":
    main()
