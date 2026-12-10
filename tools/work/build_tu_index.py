#!/usr/bin/env python3
"""
Phase 0 - translation-unit index (the work-unit list).

Consumes progress/identity.json and groups every X360 function into a translation
unit, from one of three sources:
  - `decfigs`: the real original `primary_file` (ground truth, ~43% of functions)
  - `vendor` : a function that would otherwise fall to <global> but is a known
               third-party/runtime symbol -- routed to its `vendor:<lib>` TU per
               references/vendor_classification.json (Pass B; these TUs are blocked)
  - `class`  : the `Namespace::Class` path from the demangled name (fallback)

Output: progress/tu_index.json  -- the list of work units the ledger is seeded from.

    python tools/work/build_tu_index.py
"""
import json, os, re
from collections import defaultdict
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bytematch"))
import tuhome  # noqa: E402  (shared with the byte-match universe)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
IDENTITY = os.path.join(ROOT, "progress", "identity.json")
OUT = os.path.join(ROOT, "progress", "tu_index.json")
# Frozen {func_name -> "<ns>:<id>"} reclassification maps for functions that would
# otherwise fall to <global>. Each is optional (absent file = no routing); the target
# id's namespace prefix ("vendor" / "module") becomes the TU source label.
#   Pass B: vendor_classification.json -> vendor:<lib>  (third-party/runtime)
#   Pass C: apt_classification.json    -> module:apt/<obj>  (Apt UI runtime)
RECLASS_MAPS = [
    os.path.join(ROOT, "references", "vendor_classification.json"),
    os.path.join(ROOT, "references", "apt_classification.json"),
]

# Special trailing components that are NOT the real method name for class-grouping.
SPECIAL = ("vector deleting destructor", "scalar deleting destructor")


def class_path(canonical: str) -> str:
    """Namespace::Class from a demangled qualified name. Drops the final method
    component; leaves free functions under a synthetic <global> unit.

    TEMPLATE-AWARE: the enclosing scope ends at the LAST '::' that occurs at
    angle-bracket depth 0, so a class's own template args (e.g. <512,16>) and
    templated method/operator names (operator<<<T>) are never split.
    """
    name = canonical.strip()
    # MSVC-mangled leftovers (?..) have no usable path -> global bucket. After the
    # build_identity demangle pass this should essentially never fire.
    if name.startswith("?"):
        return "<global>"
    depth = 0
    last = -1                       # index of the last depth-0 "::"
    i, n = 0, len(name)
    while i < n:
        c = name[i]
        if c == "<":
            depth += 1
        elif c == ">":
            if depth > 0:
                depth -= 1
        elif c == ":" and depth == 0 and i + 1 < n and name[i + 1] == ":":
            last = i
            i += 2
            continue
        i += 1
    if last < 0:                    # no depth-0 "::" -> free function / free template
        return "<global>"
    return name[:last]


def native_sources():
    """{x360 address: [native source]} from the committed byte-match records: the file of the
    native tree that defines each function, the fallback evidence for a toolchain TU."""
    import ledger
    native = defaultdict(set)
    for record in ledger.load_records():
        for fn in record.get("functions", []):
            if fn.get("artist"):
                native[int(fn["artist"], 16)].add(record["source"])
    return native


def build_index(identity, reclass, decfigs=None, native=None):
    """{TU key: unit} for every function of `identity`.

    A DecFIGS primary_file outside the game tree (an inlined PS3 Cell SDK header, see
    tools/bytematch/tuhome.py) is replaced by the file that defines the function, spelled like
    the TU that file already has; with no evidence the function falls back to its class TU.
    `decfigs` is {PS3 address: decfigs_func_files entry}, `native` {x360 address: [source]}.
    """
    decfigs = decfigs or {}
    native = native or {}
    tu_keys = sorted({e["primary_file"] for e in identity.values()
                      if e.get("primary_file") and not tuhome.is_toolchain_path(e["primary_file"])})
    tus = defaultdict(lambda: {"source": None, "functions": [], "n_decfigs": 0})
    for canonical, e in identity.items():
        pf = e.get("primary_file")
        if tuhome.is_toolchain_path(pf):
            sources = set()
            for text in e.get("x360_addrs") or []:
                sources.update(native.get(int(text, 16), ()))
            pf = tuhome.real_tu(pf, decfigs=decfigs.get(str(e.get("decfigs_ps3_addr"))),
                                native=sorted(sources), tu_keys=tu_keys)
        if pf:
            key, source = pf, "decfigs"
        else:
            cp = class_path(canonical)
            # A function that would otherwise be <global> and is in a reclassification
            # map goes to its target TU; the id prefix (vendor:/module:) is the source.
            # File/class TUs are never touched.
            if cp == "<global>" and canonical in reclass:
                key = reclass[canonical]
                source = key.split(":", 1)[0]
            else:
                key, source = "class:" + cp, "class"
        tu = tus[key]
        # a file-sourced unit always wins its source label
        if tu["source"] is None or source == "decfigs":
            tu["source"] = source
        tu["functions"].append(canonical)
        if pf:
            tu["n_decfigs"] += 1

    return _finalize(tus)


def _finalize(tus):
    # finalize: counts, status, deterministic order
    index = {}
    for key in sorted(tus):
        tu = tus[key]
        index[key] = {
            "source": tu["source"],
            "status": "todo",            # todo | in_progress | done | blocked
            "n_funcs": len(tu["functions"]),
            "n_decfigs": tu["n_decfigs"],
            "functions": sorted(tu["functions"]),
        }
    return index


def main():
    if not os.path.exists(IDENTITY):
        raise SystemExit("run build_identity.py first (progress/identity.json missing)")
    identity = json.load(open(IDENTITY, encoding="utf-8"))
    reclass = {}
    for path in RECLASS_MAPS:
        if os.path.exists(path):
            reclass.update(json.load(open(path, encoding="utf-8")))
    decfigs = {}
    if os.path.exists(tuhome.DECFIGS_FILES):
        decfigs = json.load(open(tuhome.DECFIGS_FILES, encoding="utf-8"))
    else:
        print(f"warning: {tuhome.DECFIGS_FILES} missing (a local input): toolchain TUs fall back to native sources")
    index = build_index(identity, reclass, decfigs=decfigs, native=native_sources())

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(index, open(OUT, "w", encoding="utf-8"), indent=1)

    n_tu = len(index)
    by_decfigs = sum(1 for t in index.values() if t["source"] == "decfigs")
    by_vendor = sum(1 for t in index.values() if t["source"] == "vendor")
    by_module = sum(1 for t in index.values() if t["source"] == "module")
    by_class = n_tu - by_decfigs - by_vendor - by_module
    sizes = sorted((t["n_funcs"] for t in index.values()), reverse=True)
    print("=== TU index report ===")
    print(f"translation units      : {n_tu}")
    print(f"  from DecFIGS file     : {by_decfigs}")
    print(f"  from class fallback   : {by_class}")
    print(f"functions covered      : {sum(sizes)}")
    print(f"TU size  median/largest: {sizes[len(sizes)//2]} / {sizes[0]}")
    print(f"singletons (1 func)    : {sum(1 for s in sizes if s == 1)}")
    print("\nlargest 8 units:")
    for key, t in sorted(index.items(), key=lambda kv: -kv[1]["n_funcs"])[:8]:
        print(f"  {t['n_funcs']:4d}  [{t['source']:7s}]  {key[:64]}")
    print(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
