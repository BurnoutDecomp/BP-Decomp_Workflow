#!/usr/bin/env python3
"""List byte-matched functions whose source names a local that the DecFIGS DWARF does not list.

usage: python tools/re/unlisted_locals.py [--tree b5-x360] [--extra] [--json FILE] [PATH_PREFIX ...]

A local's name leaves no trace in the bytes, so an exact function can carry other names, or more locals, than the original.
For every function definition with a DWARF entry this prints our names that DWARF lacks and the DWARF names we do not use:
as many unused names as unknown ones means the names differ; fewer means at least one local is ours alone (--extra shows
only those). DWARF's dump is a list of hints from the PS3 build: X360-only code and inlined helpers can explain a difference.
"""
import argparse
import collections
import json
import re
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools" / "bytematch"))
import dwarf  # noqa: E402
import lint  # noqa: E402


def tail(name):
    return "::".join(name.split("(")[0].split("::")[-2:])


def check(rel, tree, droot):
    raw = (Path(tree) / rel).read_text(encoding="utf-8", errors="replace")
    masked = lint.mask_code(raw)
    lines, raw_lines, rows = masked.split("\n"), raw.split("\n"), []
    for name, first, last, body, params in lint._find_function_definitions(masked):
        entries = lint.select_overloads(dwarf.lookup_function(name, source_rel=rel, dwarf_root=droot), params)
        if not entries:
            continue
        allowed = set().union(*(e.allowed_local_names for e in entries))
        listed = {local.name for e in entries for local in e.locals}
        found = lint._extract_added_locals(lines, set(range(first, last + 1)), first, last)
        ours = sorted({v for ln, v in found if v not in allowed and not lint._is_cited_guarded_static(raw_lines, ln)})
        if ours:
            words = set(re.findall(r"\w+", body))
            rows.append((rel, first, name, ours, sorted(listed - words)))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prefix", nargs="*", default=["src/"])
    ap.add_argument("--tree", default=str(REPO / "b5-x360"))
    ap.add_argument("--extra", action="store_true", help="only functions with at least one local that is ours alone")
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    droot = dwarf.find_dwarfdump_root()
    if droot is None:
        sys.exit("references/DecFIGS/dwarfdump is not available (a local input)")
    files = subprocess.run(["git", "-C", args.tree, "ls-files", "--", *args.prefix], capture_output=True, text=True,
                           check=True).stdout.split("\n")
    files = [f for f in files if f.endswith((".cpp", ".h", ".hpp", ".inl")) and "/pc/" not in f]
    exact = set()
    for path in (REPO / "progress/bytematch/objects").rglob("*.json"):
        for row in json.loads(path.read_bytes())["functions"]:
            if row.get("status") == "exact":
                exact.add(tail(row.get("name") or ""))
    with ProcessPoolExecutor() as pool:
        rows = [r for part in pool.map(partial(check, tree=args.tree, droot=droot), files, chunksize=8) for r in part]
    rows = [r for r in rows if tail(r[2]) in exact]
    extra = [r for r in rows if len(r[3]) > len(r[4])]
    for rel, line, name, ours, unused in extra if args.extra else rows:
        print("%s:%d %s | ours: %s | unused DWARF names: %s" % (rel, line, name, ", ".join(ours), ", ".join(unused) or "none"))
    area = collections.Counter("/".join(r[0].split("/")[1:3]) for r in rows)
    print("%d exact functions: %d differ in names only, %d have at least one local of ours alone"
          % (len(rows), len(rows) - len(extra), len(extra)))
    print("by area:", ", ".join("%s %d" % x for x in area.most_common(8)))
    if args.json:
        args.json.write_text(json.dumps(rows, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
