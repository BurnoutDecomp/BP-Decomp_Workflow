#!/usr/bin/env python3
"""Byte matching against BURNOUT_X360_ARTIST.XEX: compile, measure, record, publish.

`work match <command>` runs this. The native tree is the b5-decomp `x360` branch,
checked out as a worktree (default `b5-x360/` beside `b5-decomp/`); it is compiled
with the XDK's own PowerPC compiler and every function of every object is compared
with the ARTIST body of the same name (see compare.py for what "exact" means).

  setup                     check the XDK, the worktree and the ARTIST image
  compile [SRC...|--all]    compile native sources into the local object cache
  measure [SRC...|--all]    compare compiled objects with ARTIST; --record writes the ledger
  refresh [--record]        recompile and re-measure every object whose inputs changed
  record [--pull] [--stage] refresh --record, then compare exact counts with HEAD's records (exit 3
                            on a lost exact function) and stage the changed ledger paths
  status                    totals from the committed records
  gaps                      audit mapped ARTIST bytes outside the function catalogue
  next                      functions worth working on next (--tier small|assert-only)
  show NAME                 a function's ledger row and verdict details
  diff NAME                 our instructions beside ARTIST's, for one function (--diagnose)
  dossier NAME              pre-assembled function brief (DWARF, constants, asserts, diff)
  lint                      fidelity, DWARF-local (D20), directive and scope linter
  check                     regression, unity/header dependent, symbol-survival and SDK gate
  try NAME                  bounded small-model iteration loop with strict lint and auto-revert
  review-packet             pre-merge fidelity review packet (diffs + DWARF locals/calls + lint)
  universe                  rebuild progress/bytematch/universe.json.gz (maintainers)
  summary                   build progress/bytematch.json + BYTEMATCH.md (CI)

Local inputs never committed: the XDK, the ARTIST image, the object cache.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import difflib
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ledger  # noqa: E402
import tuhome  # noqa: E402
from tuhome import is_toolchain_path, real_tu  # noqa: E402,F401  (tests reach them here)
from ledger import measure_fingerprint  # noqa: E402
from remote import content  # noqa: E402

REPO = ledger.REPO
DEFAULT_TREE = REPO / "b5-x360"
CACHE = Path("build") / "x360" / "bytematch"
INCLUDE_NOTE = re.compile(r"^Note: including file:\s*(.+?)\s*$")
TOOL_VERSION = 1


def measurement_identity(record):
    return hashlib.sha1(content(record).encode()).hexdigest()


# ---------------------------------------------------------------------------- config
def _config():
    sys.path.insert(0, str(REPO / "tools" / "build"))
    try:
        import build_config  # noqa: E402
        return build_config.load_config()
    except Exception:
        return {}


def _valid_xdk(path):
    return path and (Path(path) / "bin/win32/cl.exe").is_file() and (Path(path) / "include/xbox/xtl.h").is_file()


def find_xdk(explicit=None):
    cfg = _config().get("x360", {})
    for candidate in (explicit, os.environ.get("BRN_XDK"), cfg.get("xdk"), os.environ.get("XEDK")):
        if candidate and _valid_xdk(candidate):
            return Path(candidate).resolve()
    return None


def other_compilers():
    """BRN_XDK_<build> for every [x360].xdk_<build> of build.config.toml: the other compiler releases the tree's
    build_x360.py asks for by version. A tree outside this checkout (the recorder's) finds them only through these."""
    return {"BRN_" + key.upper(): value for key, value in _config().get("x360", {}).items()
            if re.fullmatch(r"xdk_\d+", key) and value}


def find_tree(explicit=None):
    cfg = _config().get("x360", {})
    for candidate in (explicit, os.environ.get("BRN_X360_TREE"), cfg.get("tree")):
        if candidate:
            path = Path(candidate)
            return (path if path.is_absolute() else REPO / path).resolve()
    return DEFAULT_TREE


def git(tree, *args, check=True):
    result = subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if check and result.returncode:
        raise SystemExit(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def need_tree(args):
    tree = find_tree(getattr(args, "tree", None))
    if not (tree / "tools" / "build_x360.py").is_file():
        raise SystemExit(f"No native tree at {tree}. Create it once with:\n"
                         f"  git -C b5-decomp fetch origin {ledger.BRANCH}\n"
                         f"  git -C b5-decomp worktree add ../b5-x360 {ledger.BRANCH}\n"
                         f"  git -C b5-x360 submodule update --init vendor/EABase vendor/EASTL vendor/EAThread\n"
                         "or point [x360].tree in build.config.toml (or BRN_X360_TREE) at another checkout.")
    return tree


def need_xdk(args):
    xdk = find_xdk(getattr(args, "xdk", None))
    if xdk is None:
        raise SystemExit("No usable XDK: need a root holding bin/win32/cl.exe and include/xbox/xtl.h.\n"
                         "Set [x360].xdk in build.config.toml (or BRN_XDK). An installed SDK without\n"
                         "Visual Studio 2008/2010 lacks the compiler; extract the setup's CAB instead\n"
                         "(7z x -tcab XDKSetupXenon6534.4.exe -o<folder>; see the x360-toolchain skill).")
    return xdk


def native_sources(tree):
    names = git(tree, "ls-files", "*.cpp", "*.c").splitlines()
    return [n for n in names if n.startswith(("src/", "vendor/")) and not any(p.lower() == "pc" for p in n.split("/"))]


# ---------------------------------------------------------------------------- compile
def cache_dir(tree):
    return tree / CACHE


def load_index(tree):
    path = cache_dir(tree) / "index.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def save_index(tree, index):
    path = cache_dir(tree) / "index.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Retried rename: a lane's regression check may hold the index open (WinError 5 on Windows).
    ledger.write_atomic(path, json.dumps(index, indent=0, sort_keys=True))


def includes_from_log(log_text, tree):
    root = str(tree).replace("\\", "/").lower().rstrip("/") + "/"
    out = set()
    for line in log_text.splitlines():
        m = INCLUDE_NOTE.match(line.strip())
        if not m:
            continue
        path = m.group(1).replace("\\", "/")
        if path.lower().startswith(root):
            out.add(path[len(root):])
    return sorted(out)


LOADING_TEXTURES = "extract_x360_loading_textures.py"
LOADING_INCLUDE = Path("build/x360/generated/BrnLoadingScreenTextures.generated.inc")


def ensure_generated_includes(tree):
    """Write the includes the tree generates from ARTIST (build/x360/generated/, never in git) when absent.

    BrnLoadingScreenTextures.cpp includes four loading-screen arrays that the tree's own extractor reads
    from the image; a fresh clone or a cleaned build/ has none, and the source then fails to compile.
    """
    script = Path(tree) / "tools" / LOADING_TEXTURES
    include = Path(tree) / LOADING_INCLUDE
    if include.is_file() or not script.is_file():
        return
    run = subprocess.run([sys.executable, "-B", str(script), "--reader", str(REPO / "tools" / "re" / "x360rd.py"),
                          "--out", str(include.parent)], cwd=tree, capture_output=True, text=True)
    if run.returncode != 0 or not include.is_file():
        raise SystemExit(f"{LOADING_TEXTURES} could not write {include}:\n{run.stderr or run.stdout}")


def compile_sources(tree, xdk, sources, jobs=8, batch=150):
    """Compile through the branch's own tools/build_x360.py (it owns the flags)."""
    ensure_generated_includes(tree)
    out = cache_dir(tree) / "objects"
    index = load_index(tree)
    env = dict(other_compilers(), **os.environ)
    env["MSYS_NO_PATHCONV"] = "1"
    build_head = clean_build_head(tree)
    report_path = out / "compile-results.json"
    for start in range(0, len(sources), batch):
        chunk = sources[start:start + batch]
        cmd = [sys.executable, "-B", str(tree / "tools" / "build_x360.py"), "--sdk", str(xdk), "--out", str(out),
               "--quiet", "--jobs", str(jobs), "--timeout", "300", "--compiler-arg", "/showIncludes",
               "--compiler-arg", ledger.MATCH_ASSERT_LOCATIONS_FLAG]
        for source in chunk:
            cmd += ["--source", source]
        prior_report = report_path.stat().st_mtime_ns if report_path.is_file() else None
        run = subprocess.run(cmd, cwd=tree, env=env, capture_output=True, text=True)
        if not report_path.is_file() or report_path.stat().st_mtime_ns == prior_report:
            raise SystemExit(f"The XDK build did not write a fresh compile report.\n{run.stderr or run.stdout}")
        results = json.loads(report_path.read_text(encoding="utf-8"))
        if results["state"] != "complete" or len(results["results"]) != len(set(chunk)):
            raise SystemExit("The XDK build did not report a result for each requested source.\n"
                             f"{(run.stderr or run.stdout).strip()[-2000:]}")
        built_at = build_head if build_head and clean_build_head(tree) == build_head else None
        for row in results["results"]:
            log = Path(row["log"])
            text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
            errors = [l for l in text.splitlines() if ": error " in l or ": fatal error " in l][:5]
            entry = {"object": row["object"], "passed": row["passed"], "log": row["log"],
                     "includes": includes_from_log(text, tree), "errors": errors, "command": row["command"]}
            if built_at:
                entry.update(build_commit=built_at, build_toolchain=toolchain(entry["command"], tree, xdk),
                             build_object=object_stamp(entry) if entry["passed"] else None)
            index[row["source"]] = entry
        save_index(tree, index)
        print(f"compiled {min(start + batch, len(sources))}/{len(sources)}", flush=True)
    return index


def import_sweep(tree, results_path):
    """Adopt a finished native sweep with matching assertion locations and /showIncludes."""
    index = load_index(tree)
    results = json.loads(Path(results_path).read_text(encoding="utf-8"))
    if any(ledger.MATCH_ASSERT_LOCATIONS_FLAG not in row["command"] for row in results["results"]):
        raise SystemExit(f"Import requires --compiler-arg={ledger.MATCH_ASSERT_LOCATIONS_FLAG}.")
    for row in results["results"]:
        log = Path(row["log"])
        text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
        errors = [l for l in text.splitlines() if ": error " in l or ": fatal error " in l][:5]
        index[row["source"]] = {"object": row["object"], "passed": row["passed"], "log": row["log"],
                                "includes": includes_from_log(text, tree), "errors": errors, "command": row["command"]}
    save_index(tree, index)
    return index


def compile_cmd(args):
    tree = need_tree(args)
    if args.import_sweep:
        index = import_sweep(tree, args.import_sweep)
    else:
        sources = native_sources(tree) if args.all else [s.replace("\\", "/") for s in args.sources]
        if not sources:
            raise SystemExit("name sources or --all")
        index = compile_sources(tree, need_xdk(args), sources, jobs=args.jobs)
    failed = sorted(s for s, e in index.items() if not e["passed"])
    print(f"object cache: {len(index)} sources, {len(failed)} failing to compile")
    for source in failed[:20]:
        print(f"  FAIL {source}: {(index[source].get('errors') or ['(no diagnostic)'])[0]}")


_CL_VERSION = {}


def compiler_version(xdk):
    if xdk not in _CL_VERSION:
        banner = subprocess.run([str(Path(xdk) / "bin/win32/cl.exe")], capture_output=True, text=True, errors="replace")
        m = re.search(r"Version (\S+) for PowerPC", banner.stdout + banner.stderr)
        _CL_VERSION[xdk] = m.group(1) if m else "unknown"
    return _CL_VERSION[xdk]


def compiler_root(command, xdk):
    """The XDK root whose cl.exe a command runs. A folder ARTIST built with another release names its own compiler
    (PATH_COMPILERS in the tree's build_x360.py); every other command runs the configured XDK's."""
    m = re.fullmatch(r"([A-Za-z]:[\\/].*?)[\\/]bin[\\/]win32[\\/]cl\.exe", command[0], re.I)
    if m and m.group(1).replace("\\", "/").lower() != str(xdk).replace("\\", "/").rstrip("/").lower():
        return m.group(1)
    return xdk


def toolchain(command, tree, xdk):
    """Compiler version + a fingerprint of the flags, with machine paths taken out."""
    own = compiler_root(command, xdk)      # its headers stay the configured XDK's, so both roots are taken out
    flags = []
    for arg in command[1:-1]:
        if arg.startswith(("/Fo", "/Fa")) or arg == "/showIncludes":
            continue
        if arg.startswith("/I"):
            path = arg[2:].replace("\\", "/")
            for root, label in ((str(tree).replace("\\", "/"), "<tree>"), (str(xdk).replace("\\", "/"), "<xdk>"),
                                (str(own).replace("\\", "/"), "<xdk>")):
                if path.lower().startswith(root.lower()):
                    path = label + path[len(root):]
            arg = "/I" + path
        flags.append(arg)
    digest = hashlib.sha1(json.dumps(flags).encode()).hexdigest()[:12]
    return f"cl {compiler_version(own)} flags {digest}"


# ---------------------------------------------------------------------------- measure
ANONYMOUS_NAMESPACE = re.compile(r"\?A0x[0-9a-f]{8}@")


def portable_symbol(symbol):
    """A decorated name as a record keeps it. MSVC names an anonymous namespace after a hash of
    the source's full path (?A0x<8 hex digits>@), so the same source compiled in two checkouts
    gives two names; records store ?A0x@ instead, and so read the same on every machine."""
    return ANONYMOUS_NAMESPACE.sub("?A0x@", symbol)


def measure_object(path, artist):
    from coff import read_object
    from artist import demangle, normal_name
    from compare import compare

    obj = read_object(path)
    groups = defaultdict(list)
    for fn in obj.functions():
        groups[normal_name(demangle(fn.symbol))].append(fn)
    rows = []
    home = {symbol: address for address, symbol in artist.overload_symbols.items()}
    for name, fns in groups.items():
        candidates = artist.by_name.get(name, [])
        trials = []
        for fn in fns:
            symbol = portable_symbol(fn.symbol)
            for address in candidates:
                if not artist.accepts_object(address, path):
                    continue
                # Overloads with equal bodies: a recorded symbol pairs with its own address only, and the address with it.
                if artist.overload_symbols.get(address, symbol) != symbol or home.get(symbol, address) != address:
                    continue
                size, _ = artist.size(address)
                if size:
                    scope = artist.native_exception_scopes.get(address)
                    # C++ unwind funclets are symbols of their own (`__unwind$3305`, a new number each compile):
                    # the registered whole is the parent with the funclets behind it in its section.
                    body = obj.slice(fn, size) if scope is not None and scope.cxx else fn
                    result = compare(body, obj, artist, address, size)
                    # A C++ symbol (`?strstr@@YAPADPADPBD@Z`, <cstring>'s inline overload) is not the C library
                    # function of the same name: the archive symbol is `strstr`. Where its bytes are not the
                    # library's either, it is a function of its own, not a failed attempt at that one. (Equal
                    # bytes still pair: a folded body, e.g. a bare `blr`, is one function under several names.)
                    if result.status != "exact" and fn.symbol.startswith("?") and address in artist.c_linkage:
                        continue
                    trials.append((result, fn, address))
        trials.sort(key=lambda t: (t[0].status != "exact", -t[0].score, t[2]))
        taken_fn, taken_addr = set(), set()
        for result, fn, address in trials:
            if id(fn) in taken_fn or address in taken_addr:
                continue
            taken_fn.add(id(fn))
            taken_addr.add(address)
            rows.append({"symbol": portable_symbol(fn.symbol), "name": demangle(fn.symbol), "artist": "%08X" % address,
                         **result.row()})
        for fn in fns:
            if id(fn) not in taken_fn:
                rows.append({"symbol": portable_symbol(fn.symbol), "name": demangle(fn.symbol), "status": "unpaired",
                             "size": len(fn.code)})
    rows.sort(key=lambda r: (r.get("artist") or "~", r["symbol"]))
    return rows


_WORKER_ARTIST = None
_PARALLEL_MEASURE_MIN = 1536


def _init_measure_worker(artist):
    global _WORKER_ARTIST
    _WORKER_ARTIST = artist


def _compare_in_worker(path):
    return measure_object(path, _WORKER_ARTIST)


def measure_objects(paths, artist, jobs):
    """Compare in source order using one loaded ARTIST catalogue snapshot."""
    workers = min(jobs, os.cpu_count() or 1, 61)  # ProcessPoolExecutor's Windows limit
    # Windows worker startup and snapshot serialization dominate small batches.
    if workers < 2 or len(paths) < _PARALLEL_MEASURE_MIN:
        for path in paths:
            yield measure_object(path, artist)
        return
    with ProcessPoolExecutor(max_workers=workers, initializer=_init_measure_worker, initargs=(artist,)) as pool:
        yield from pool.map(_compare_in_worker, paths, chunksize=16)


def tree_entries(tree, commit="HEAD"):
    """{path: (type, object id)} for every file and submodule link at a commit."""
    entries = {}
    for line in git(tree, "ls-tree", "-r", "--full-tree", commit).splitlines():
        meta, path = line.split("\t", 1)
        _mode, kind, oid = meta.split()
        entries[path] = (kind, oid)
    return entries


def head_blobs(tree, commit="HEAD"):
    return {path: oid for path, (_kind, oid) in tree_entries(tree, commit).items()}


class BuildInputs:
    """Resolve the XDK's include paths to Git blobs and submodule gitlinks."""

    def __init__(self, entries):
        self.blobs = {path: oid for path, (_kind, oid) in entries.items()}
        self._tracked_paths = {path.casefold(): path for path in entries}
        self._gitlinks = [(path.casefold() + "/", path, oid)
                          for path, (kind, oid) in entries.items() if kind == "commit"]

    def state(self, source, index):
        state = {source: self.blobs.get(source)}
        for include in index.get(source, {}).get("includes", []):
            # /showIncludes can preserve relative segments and the include's casing,
            # including in cached logs from earlier measurements.
            path = posixpath.normpath(include)
            folded = path.casefold()
            gitlink = next(((name, oid) for prefix, name, oid in self._gitlinks
                            if folded.startswith(prefix)), None)
            if gitlink is not None:
                name, oid = gitlink
                state[name] = oid
            else:
                if path not in self.blobs:
                    path = self._tracked_paths.get(folded, path)
                state[path] = self.blobs.get(path)
        return state


def load_deps(tree, *, recorded=False):
    path = cache_dir(tree) / ("measurements.json" if recorded else "deps.json")
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def save_deps(tree, deps, *, recorded=False):
    path = cache_dir(tree) / ("measurements.json" if recorded else "deps.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_atomic(path, json.dumps(deps, sort_keys=True))


def object_stamp(entry):
    path = Path(entry["object"])
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return [str(path), stat.st_size, stat.st_mtime_ns]


def tracked_changes(tree):
    return git(tree, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=none").strip()


def clean_build_head(tree):
    if tracked_changes(tree):
        return None
    return git(tree, "rev-parse", "HEAD").strip()


def entry_toolchain(entry, tree, xdk):
    # Absolute /I options refer to the checkout where cl actually ran.
    return toolchain(entry["command"], entry.get("build_tree", tree), xdk)


def unverified_objects(tree, xdk, head, inputs, index, sources, *, allow_failed=False):
    snapshots = {head: inputs}
    builder_path = "tools/build_x360.py"
    for source in sources:
        entry = index.get(source, {})
        commit = entry.get("build_commit")
        if (not commit or source not in inputs.blobs
                or ledger.MATCH_ASSERT_LOCATIONS_FLAG not in entry.get("command", ())
                or (not entry["passed"] and not allow_failed)):
            yield source
            continue
        if entry["passed"]:
            stamp = object_stamp(entry)
            if stamp is None or stamp != entry.get("build_object"):
                yield source
                continue
        if commit not in snapshots:
            try:
                snapshots[commit] = BuildInputs(tree_entries(tree, commit))
            except SystemExit:
                snapshots[commit] = None
        build = snapshots[commit]
        if (build is None or build.state(source, index) != inputs.state(source, index)
                or build.blobs.get(builder_path) != inputs.blobs.get(builder_path)
                or entry.get("build_toolchain") != entry_toolchain(entry, tree, xdk)):
            yield source


def reuse_verified(tree, donor, xdk, head, inputs, sources):
    """Borrow clean XDK objects by reference. Never import verdicts or change the donor."""
    donor = donor.resolve()
    cached = load_index(donor)
    if not cached:
        raise SystemExit(f"No native object cache in {donor}")
    candidates = {}
    for source in sources:
        entry = cached.get(source)
        if (entry and entry.get("passed") and "build_tree" not in entry
                and "/showIncludes" in entry.get("command", ()) and entry.get("includes")
                and Path(entry["object"]).is_relative_to(cache_dir(donor) / "objects")
                # An ignored/generated input has no blob to compare across checkouts.
                and None not in inputs.state(source, cached).values()):
            candidates[source] = dict(entry, build_tree=str(donor))
    # Resolve historical commits in the recipient repository. The donor's working
    # files are irrelevant. Recording rechecks stamps before and after each compare.
    invalid = set(unverified_objects(tree, xdk, head, inputs, candidates, candidates))
    return {s: e for s, e in candidates.items() if s not in invalid}


def require_landable(tree):
    dirty = tracked_changes(tree)
    if dirty:
        raise SystemExit("The native tree has uncommitted changes. Records describe commits:\n"
                         "commit (and push) first, or measure without --record.\n" + dirty[:800])
    head = git(tree, "rev-parse", "HEAD").strip()
    git(tree, "fetch", "--quiet", "origin", ledger.BRANCH, check=False)
    contains = git(tree, "branch", "-r", "--contains", head, check=False)
    if f"origin/{ledger.BRANCH}" not in contains.split():
        raise SystemExit(f"HEAD {head[:12]} is not on origin/{ledger.BRANCH}. Push it first: a record names a\n"
                         "commit everyone can fetch.")
    return head


def measure(args):
    from artist import Artist

    tree, xdk = need_tree(args), need_xdk(args)
    index = load_index(tree)
    sources = native_sources(tree) if args.all else [s.replace("\\", "/") for s in args.sources]
    if not sources:
        raise SystemExit("name sources or --all")
    head = require_landable(tree) if args.record else git(tree, "rev-parse", "HEAD").strip()
    inputs = BuildInputs(tree_entries(tree, head))
    if args.record:
        untracked = [s for s in sources if s not in inputs.blobs]
        if untracked:
            raise SystemExit(f"Cannot record a source absent from {head[:12]}: {untracked[0]}")
    if args.compile:
        rebuild = sources
    elif args.record and not args.no_compile:
        rebuild = list(unverified_objects(tree, xdk, head, inputs, index, sources))
    elif not args.no_compile:
        rebuild = [s for s in sources if ledger.MATCH_ASSERT_LOCATIONS_FLAG not in index.get(s, {}).get("command", ())]
    else:
        rebuild = []
    if rebuild:
        index = compile_sources(tree, xdk, rebuild, jobs=args.jobs)
    if args.record:
        unverified = list(unverified_objects(tree, xdk, head, inputs, index, sources, allow_failed=True))
        if unverified and not args.no_compile:
            # A busy machine (another process writing the shared object index mid-run) can leave an entry
            # that does not match the head although the source compiles. Recompile those sources once and
            # verify again; a source that still fails the check stops the record as before.
            print(f"{len(unverified)} object(s) not verified at {head[:12]}; recompiling them once: {unverified[0]}")
            index = compile_sources(tree, xdk, unverified, jobs=min(args.jobs, len(unverified)))
            unverified = list(unverified_objects(tree, xdk, head, inputs, index, sources, allow_failed=True))
        if unverified:
            raise SystemExit(f"Cached native build not verified for this commit: {unverified[0]}. Run measure --compile --record.")
        if clean_build_head(tree) != head:
            raise SystemExit("The native checkout changed during measurement. Record again at a clean, pushed commit.")
    deps = load_deps(tree) if args.record else None
    measurements = load_deps(tree, recorded=True) if args.record else None
    measuring = measure_fingerprint() if args.record else None
    artist = Artist().preload() if len(sources) > 20 else Artist()
    objects = [index[source]["object"] for source in sources if source in index and index[source]["passed"]]
    compared = measure_objects(objects, artist, args.jobs)
    stamp = ledger.now_iso()
    totals = defaultdict(int)
    for source in sources:
        entry = index.get(source)
        if entry is None:
            print(f"SKIP {source}: not compiled")
            continue
        record = {"schema": ledger.SCHEMA, "source": source, "commit": head, "blob": inputs.blobs.get(source),
                  "toolchain": entry_toolchain(entry, tree, xdk), "measured": stamp, "tool": TOOL_VERSION,
                  "compiled": bool(entry["passed"]), "functions": []}
        if entry["passed"]:
            rows = next(compared)
            # Functions with no ARTIST counterpart (mostly header inlines every object repeats)
            # are counted, not listed: they are neither done nor left.
            record["functions"] = [r for r in rows if r["status"] != "unpaired"]
            record["unpaired"] = len(rows) - len(record["functions"])
            totals["unpaired"] += record["unpaired"]
        else:
            record["errors"] = entry.get("errors", [])[:3]
        for row in record["functions"]:
            totals[row["status"]] += 1
        if args.record:
            if entry["passed"] and object_stamp(entry) != entry["build_object"]:
                raise SystemExit(f"Native object changed during comparison: {source}")
            ledger.write_record(record)
            deps[source] = inputs.state(source, index)
            measurements[source] = {"measure": measuring, "record": measurement_identity(record),
                                    "object": entry["build_object"]}
        if args.verbose or len(sources) <= 5:
            print(f"== {source}  {'compiled' if record['compiled'] else 'COMPILE FAILED'}")
            for row in record["functions"]:
                tail = f"{row['score']:5.1f}  {row['size']}/{row['artist_size']} B" if "score" in row else f"{row.get('size', 0)} B"
                print(f"   {row['status']:<11} {row.get('artist', '--------')}  {tail}  {row['name']}")
            if record.get("unpaired"):
                print(f"   ({record['unpaired']} functions with no ARTIST counterpart by name)")
            for err in record.get("errors", []):
                print("   " + err)
    compared.close()
    if args.record:
        save_deps(tree, deps)
        save_deps(tree, measurements, recorded=True)
    print("functions: " + ", ".join(f"{k} {v}" for k, v in sorted(totals.items())) +
          (f"; records written under {ledger.RECORDS.relative_to(REPO)}" if args.record else "; nothing recorded (no --record)"))


def refresh(args):
    """Recompile and re-measure what changed; with --record, prove every record current."""
    tree, xdk = need_tree(args), need_xdk(args)
    head = require_landable(tree) if args.record else git(tree, "rev-parse", "HEAD").strip()
    inputs = BuildInputs(tree_entries(tree, head))
    index = load_index(tree)
    deps = load_deps(tree, recorded=args.record)
    sources = native_sources(tree)
    records = {r["source"]: r for r in ledger.load_records()}

    to_compile = list(unverified_objects(tree, xdk, head, inputs, index, sources)) if args.record else []
    if to_compile and getattr(args, "reuse_from", None):
        borrowed = reuse_verified(tree, Path(args.reuse_from), xdk, head, inputs, to_compile)
        index.update(borrowed)
        save_index(tree, index)
        to_compile = [s for s in to_compile if s not in borrowed]
        print(f"reused {len(borrowed)} verified objects from {args.reuse_from}", flush=True)
    unverified = set(to_compile)
    to_measure = []
    measuring = measure_fingerprint() if args.record else None
    for source in sources:
        entry, record, known = index.get(source), records.get(source), deps.get(source)
        if args.record:
            measure_ = (source in unverified or record is None or known is None
                        or known.get("object") != entry["build_object"] or known.get("measure") != measuring
                        or known.get("record") != measurement_identity(record))
        else:
            measure_ = (entry is None or record is None or known != inputs.state(source, index)
                        or ledger.MATCH_ASSERT_LOCATIONS_FLAG not in entry.get("command", ()))
            if measure_:
                to_compile.append(source)
        if measure_:
            to_measure.append(source)
    print(f"{len(to_measure)} of {len(sources)} native sources need measuring at {head[:12]} "
          f"({len(to_compile)} to compile)")
    if to_compile:
        index = compile_sources(tree, xdk, to_compile, jobs=args.jobs)
    if to_measure:
        ns = argparse.Namespace(**{**vars(args), "sources": to_measure, "all": False, "no_compile": True, "compile": False,
                                   "verbose": False})
        measure(ns)
        if not args.record:   # a recorded measure already stored them
            deps = load_deps(tree)
            for source in to_measure:
                deps[source] = inputs.state(source, index)
            save_deps(tree, deps)
    if args.record:
        if clean_build_head(tree) != head:
            raise SystemExit("The native checkout changed during refresh. Verification state was not advanced.")
        gone = [s for s in records if s not in set(sources)]
        for source in gone:
            ledger.record_path(source).unlink()
            print(f"removed record of deleted source {source}")
        state = {"verified_commit": head, "verified_at": ledger.now_iso(), "sources": len(sources),
                 "toolchain": entry_toolchain(next(iter(index.values())), tree, xdk) if index else None}
        ledger.STATE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        print(f"state: every record verified at {head[:12]}")


LEDGER_PATHS = ("progress/bytematch/objects", "progress/bytematch/state.json",
                "progress/bytematch/universe.json.gz", "progress/source_aliases.json")


def _git_paths(*args):
    return [p for p in git(REPO, *args).split("\0") if p]


def ledger_exact_before_after():
    """Exact functions in HEAD's committed records and in the working records. Only the record
    files git reports as changed or new are read twice."""
    root = "progress/bytematch/objects"
    changed = set(_git_paths("diff", "-z", "--name-only", "--", root))
    changed |= set(_git_paths("ls-files", "-z", "--others", "--exclude-standard", "--", root))
    before, after = {}, {}
    for path in set(_git_paths("ls-files", "-z", "--", root)) | changed:
        if path not in changed:
            exact = ledger.exact_functions([json.loads((REPO / path).read_text(encoding="utf-8"))])
            before.update(exact)
            after.update(exact)
            continue
        old = git(REPO, "show", f"HEAD:{path}", check=False)
        if old:
            before.update(ledger.exact_functions([json.loads(old)]))
        if (REPO / path).is_file():
            after.update(ledger.exact_functions([json.loads((REPO / path).read_text(encoding="utf-8"))]))
    return before, after


def folds_changed():
    """Whether progress/source_aliases.json names other folded functions than HEAD's."""
    path = "progress/source_aliases.json"
    now = json.loads((REPO / path).read_text(encoding="utf-8")).get("folded_functions")
    return now != json.loads(git(REPO, "show", f"HEAD:{path}")).get("folded_functions")


def record_cmd(args):
    """Record the ledger at the native tree's pushed head and report what changed.

    Steps, each stopping the command when it fails: pull the native tree (--pull); rebuild the
    universe when progress/source_aliases.json differs from HEAD or --universe is given (reusing the
    saved SDK identification unless the folded functions changed); `refresh --record`; compare the exact functions with HEAD's records.
    A lost exact function exits 3 and stages nothing. --stage then stages the ledger paths the
    recording changed (modified, deleted and new records, state.json, the universe, the aliases).
    --commit (implies --stage) commits them with a message naming the head and the totals, ended by
    the `work trailer` lines; --push (implies --commit) rebases onto origin/main and pushes, for the
    recorder's own checkout. --allow-loss records anyway, listing every lost function in the message:
    only for a measuring-code change that reclassifies functions (a stricter check), never for a
    source regression."""
    if getattr(args, "push", False):
        args.commit = True
    if getattr(args, "commit", False):
        args.stage = True
    tree = need_tree(args)
    if args.pull:
        git(tree, "pull", "-q", "--ff-only")
    if args.universe or git(REPO, "diff", "--name-only", "HEAD", "--", "progress/source_aliases.json").strip():
        providers = cache_dir(tree) / "sdk_providers.json"
        # A new fold can make an XDK body recognisable (its callee has a second name now): identify again then.
        saved = providers.is_file() and not folds_changed()
        print("rebuilding the universe" + (" (saved SDK identification)" if saved else ""), flush=True)
        universe(argparse.Namespace(**{**vars(args), "providers": str(providers) if saved else None}))
        from reconcile_artist import reconcile   # the attested exclusions `work match universe` applies too
        reconcile()
    refresh(argparse.Namespace(**{**vars(args), "record": True}))
    before, after = ledger_exact_before_after()
    gained, lost = ledger.exact_delta(before, after)
    print(f"exact before {len(before)}, after {len(after)}: gained {len(gained)} "
          f"({sum(size for size, _ in gained.values())} B), lost {len(lost)} "
          f"({sum(size for size, _ in lost.values())} B)")
    for address in sorted(lost):
        size, name = lost[address]
        print(f"LOST {address} {size:>6} B  {name}")
    if lost and not getattr(args, "allow_loss", False):
        print("Nothing staged: an exact function was lost.")
        return 3
    if args.stage:
        paths = _git_paths("diff", "-z", "--name-only", "--", *LEDGER_PATHS)
        paths += _git_paths("ls-files", "-z", "--others", "--exclude-standard", "--", LEDGER_PATHS[0])
        if paths:   # on stdin: a full re-measure changes thousands of records, past the command-line limit
            result = subprocess.run(["git", "-C", str(REPO), "-c", "core.safecrlf=false", "add",
                                     "--pathspec-from-file=-", "--pathspec-file-nul"],
                                    input="\0".join(paths), capture_output=True, text=True, encoding="utf-8")
            if result.returncode:
                raise SystemExit(f"git add: {result.stderr.strip()}")
        print(f"staged {len(paths)} ledger paths")
        if args.commit and paths:
            commit_record(git(tree, "rev-parse", "HEAD").strip(), len(after), gained, lost)
            if args.push:
                git(REPO, "fetch", "-q", "origin")
                git(REPO, "rebase", "-q", "--autostash", "origin/main")
                git(REPO, "push", "-q", "origin", "HEAD:main")
                print("pushed " + git(REPO, "log", "--oneline", "-1").strip())
    return 0


def record_message(head, exact, gained, lost):
    """The commit message of a recording: head, totals, every lost function, no trailer."""
    size = lambda rows: sum(s for s, _ in rows.values())
    delta = f"+{len(gained)}, " + (f"-{len(lost)}" if lost else "none lost")
    lines = [f"Record byte-match at x360 {head[:9]}: {exact:,} exact ({delta})", "",
             f"Gained {len(gained)} functions ({size(gained):,} B); "
             + (f"lost {len(lost)} ({size(lost):,} B) to a measuring change:" if lost else "no exact function lost.")]
    lines += [f"- {address} {lost[address][0]} B {lost[address][1]}" for address in sorted(lost)]
    return "\n".join(lines) + "\n"


def commit_record(head, exact, gained, lost):
    """Commit the staged ledger paths with record_message and the `work trailer` lines."""
    trailer = subprocess.run([sys.executable, str(REPO / "tools" / "work" / "trailer.py")], cwd=REPO,
                             capture_output=True, text=True, encoding="utf-8")
    lines = [l for l in trailer.stdout.splitlines() if l.startswith("Co-Authored-By:")]
    if trailer.returncode or not lines:
        raise SystemExit("work trailer gave no Co-Authored-By line; the ledger is staged, commit it by hand: "
                         + trailer.stderr.strip())
    message = record_message(head, exact, gained, lost) + "\n" + "\n".join(lines) + "\n"
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as fh:
        fh.write(message)
    try:
        git(REPO, "commit", "-q", "-F", fh.name)
    finally:
        os.unlink(fh.name)
    print("committed " + git(REPO, "log", "--oneline", "-1").strip())


# ---------------------------------------------------------------------------- reading
def local_summary():
    universe = ledger.load_universe()
    return ledger.build_summary(universe, ledger.load_records(), state=ledger.load_state())


def status(args):
    s = local_summary()
    print(ledger.render_markdown(s).split("## Closest to matching")[0].rstrip())


def gaps(args):
    from artist import TEXT_END, TEXT_START

    if args.n < 0:
        raise SystemExit("-n must be zero or greater")
    sys.path.insert(0, str(REPO / "tools" / "re"))
    import x360rd  # local ARTIST image reader

    ranges = []
    for start, end in x360rd.mapped_ranges():
        start, end = max(start, TEXT_START), min(end, TEXT_END)
        if start < end:
            ranges.append((start, end))
    if not ranges:
        raise SystemExit("No readable mappings in the ARTIST text range")

    mapped = sum(end - start for start, end in ranges)
    outside, nonzero = 0, []
    extents = ((int(address, 16), size) for address, size, *_ in ledger.load_universe()["functions"])
    for start, end in ledger.uncovered_extents(extents, ranges):
        data = x360rd.rd(start, end - start)
        outside += len(data)
        count = len(data) - data.count(0)
        if count:
            nonzero.append((start, end, count))
    print(f"Mapped ARTIST text: {mapped:,} bytes across {len(ranges)} ranges")
    print(f"Inside catalogued function ranges: {mapped - outside:,} bytes")
    print(f"Outside catalogued function ranges: {outside:,} bytes")
    print(f"Outside ranges contain {sum(count for _, _, count in nonzero):,} nonzero bytes in {len(nonzero):,} gaps")
    if nonzero and args.n:
        print("\nLargest gaps containing nonzero bytes (end address excluded)")
        for start, end, count in sorted(nonzero, key=lambda gap: (gap[0] - gap[1], gap[0]))[:args.n]:
            print(f"  {start:08X}..{end:08X}  {end - start:8,} bytes  {count:8,} nonzero")


def find_rows(summary, query):
    q = query.lower().replace(" ", "")
    exact = [r for r in summary["functions"] if r[1].lower().replace(" ", "") == q or r[0].lower() == q.lstrip("0x")]
    return exact or [r for r in summary["functions"] if q in r[1].lower().replace(" ", "")]


def next_cmd(args):
    s = local_summary()
    if getattr(args, "tier", None):
        import worker
        art = None
        if args.tier == "small" and not getattr(args, "no_vmx_filter", False):
            try:
                from artist import Artist
                art = Artist()
                art.bytes(0x821F0000, 4)
            except BaseException:
                art = None
        cands = worker.filter_candidates(
            s, ledger.load_records(),
            tier=args.tier,
            min_score=args.min_score,
            max_size=args.max_size,
            area=args.area,
            prefix=args.prefix,
            log_path=Path(args.log) if args.log else None,
            allow_unverified=args.allow_unverified,
            artist=art,
        )
        for r in cands[: args.n]:
            print(f"{r['artist']}  {r['size']:6d} B  nonmatching {r['score']:5.1f}  {r['name']}  [{r['source']}]")
        print(f"({len(cands)} {args.tier}-tier candidates)")
        return
    rows = s["functions"]
    if args.missing:
        pick = sorted((r for r in rows if r[3] == "missing"), key=lambda r: (r[2], r[1]))
    else:
        pick = sorted((r for r in rows if r[3] == "nonmatching"), key=lambda r: (-r[4], r[2]))
    if args.area:
        area_of = {}
        for row in ledger.load_universe()["functions"]:
            area_of[row[0]] = row[4]
        pick = [r for r in pick if args.area.lower() in area_of.get(r[0], "").lower()]
    if getattr(args, "prefix", None):
        pick = [r for r in pick if r[5] >= 0 and s["sources"][r[5]].startswith(args.prefix)]
    for r in pick[: args.n]:
        source = s["sources"][r[5]] if r[5] >= 0 else "(no compiled body)"
        print(f"{r[0]}  {r[2]:6d} B  {r[3]:<11} {r[4]:5.1f}  {r[1]}  [{source}]")


def show(args):
    s = local_summary()
    rows = find_rows(s, args.name)
    if not rows:
        raise SystemExit(f"{args.name}: no ARTIST function by that name")
    records = {r["source"]: r for r in ledger.load_records()}
    for r in rows[:20]:
        source = s["sources"][r[5]] if r[5] >= 0 else None
        print(f"{r[1]}\n  ARTIST {r[0]}  {r[2]} bytes  status {r[3]}  score {r[4]}")
        if source:
            rec = records[source]
            print(f"  measured in {source} at {rec['commit'][:12]} ({rec['measured']}, {rec['toolchain']})")
            for fn in rec["functions"]:
                if fn.get("artist") == r[0]:
                    print("  " + json.dumps(fn, sort_keys=True))


def disassemble(words, start):
    try:
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_PPC, capstone.CS_MODE_32 | capstone.CS_MODE_BIG_ENDIAN)
    except ImportError:
        md = None
    sys.path.insert(0, str(REPO / "tools" / "re"))
    try:
        from ppcdis import vmx_text
    except Exception:
        vmx_text = None
    out = []
    for i, w in enumerate(words):
        text = None
        if md is not None:
            for insn in md.disasm(w.to_bytes(4, "big"), start + 4 * i):
                text = f"{insn.mnemonic} {insn.op_str}".strip()
        if text is None and vmx_text is not None:
            try:
                text = vmx_text(w)
            except Exception:
                text = None
        out.append(text or f".long 0x{w:08X}")
    return out


def diff(args):
    from artist import Artist, demangle, normal_name
    from coff import be_words, read_object
    from compare import artist_tokens, compare, ours_tokens, _field_masks, symbol_name, REL_REL24, REL_REL14

    tree, xdk = need_tree(args), need_xdk(args)
    artist = Artist()
    want = normal_name(args.name)
    addresses = artist.by_name.get(want) or ([int(args.name, 16)] if re.fullmatch(r"(0x)?[0-9a-fA-F]{8}", args.name) else [])
    if not addresses:
        raise SystemExit(f"{args.name}: no ARTIST function by that name")
    name = artist.name_at(addresses[0]) or args.name
    source = args.source
    if source is None:
        for record in ledger.load_records():
            if any(fn.get("artist") == "%08X" % addresses[0] for fn in record["functions"]):
                source = record["source"]
                break
    if source is None:
        raise SystemExit(f"{name}: no record says which source defines it; pass --source src/...cpp")
    index = load_index(tree)
    if args.compile or ledger.MATCH_ASSERT_LOCATIONS_FLAG not in index.get(source, {}).get("command", ()):
        index = compile_sources(tree, xdk, [source], jobs=1)
    entry = index[source]
    if not entry["passed"]:
        raise SystemExit("compile failed:\n" + "\n".join(entry.get("errors", [])))
    addresses = [a for a in addresses if artist.accepts_object(a, entry["object"])]
    if not addresses:
        raise SystemExit(f"{source} is not the registered owner of {name}")
    obj = read_object(entry["object"])
    fns = [f for f in obj.functions() if normal_name(demangle(f.symbol)) == normal_name(name)]
    if not fns:
        raise SystemExit(f"{source} defines no {name}")
    best = None
    for fn in fns:
        for address in addresses:
            size, _ = artist.size(address)
            result = compare(fn, obj, artist, address, size)
            if best is None or (result.status == "exact", result.score) > (best[0].status == "exact", best[0].score):
                best = (result, fn, address, size)
    result, fn, address, size = best
    ours = be_words(fn.code)
    theirs = be_words(artist.bytes(address, size))
    masks, _ = _field_masks(fn, len(ours))
    a, b = ours_tokens(fn, obj, ours, masks), artist_tokens(theirs, address, size, artist)
    left, right = disassemble(ours, 0), disassemble(theirs, address)
    relocs = {r.offset // 4: symbol_name(obj, r.symbol) for r in fn.relocs if r.type not in (0x00, 0x12)}
    for i, sym in relocs.items():
        left[i] += f"  -> {demangle(sym)}"
    for i, w in enumerate(theirs):
        if w >> 26 == 18:
            from compare import branch_target
            target = branch_target(w, address + 4 * i, 0x03FFFFFC)
            if not address <= target < address + size:
                right[i] += f"  -> {artist.name_at(target) or 'sub_%08X' % target}"
    print(f"{name}\n  ours: {source} ({len(fn.code)} B)   ARTIST {address:08X} ({size} B)   "
          f"{result.status} {result.score}")
    if result.calls_wrong:
        print("  wrong calls: " + json.dumps(result.calls_wrong))
    if result.data_wrong:
        print("  wrong constants: " + json.dumps(result.data_wrong))
    if result.exception_scope_wrong:
        print("  native exception scope metadata differs")
    if getattr(args, "diagnose", False):
        import dossier as dossier_mod
        for h in dossier_mod.diagnose_diff(ours, theirs, left, right, result, ours_tokens=a, theirs_tokens=b):
            loc = f" @ {h['at']}" if h.get("at") else ""
            print(f"  DIAG [{h['kind']}{loc}]: {h['detail']}")
    width = 52
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        for k in range(max(i2 - i1, j2 - j1)):
            l = f"{4 * (i1 + k):04X} {left[i1 + k]}" if i1 + k < i2 else ""
            r = f"{address + 4 * (j1 + k):08X} {right[j1 + k]}" if j1 + k < j2 else ""
            mark = "  " if tag == "equal" else ("~ " if tag == "replace" else ("- " if not l else "+ "))
            print(f"{mark}{l[:width]:<{width}} | {r}")


# ---------------------------------------------------------------------------- maintainers / CI
def universe(args):
    from artist import Artist
    import sdk

    xdk = need_xdk(args)
    artist = Artist().preload()
    artist.include_unlisted_unwind_functions()
    lib_dir = xdk / "lib" / "xbox"
    leaves = sdk.verify_leaf_providers(artist, lib_dir)
    if args.providers:
        cached = {int(a, 16): v for a, v in json.loads(Path(args.providers).read_text(encoding="utf-8")).items()}
        provided = sdk.matching_provider_names(artist, cached)
    else:
        provided = sdk.identify(artist, lib_dir, log=lambda line: print(line, flush=True))
    provided.update(leaves)
    if not args.providers:
        tree = find_tree(getattr(args, "tree", None))
        if tree.is_dir():   # keep it, so the next rebuild can pass --providers
            saved = cache_dir(tree) / "sdk_providers.json"
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_text(json.dumps({"%08X" % a: v for a, v in sorted(provided.items())}, indent=0), encoding="utf-8")
            print(f"SDK identification saved to {saved} (reuse with --providers)", flush=True)
    # These records give boundaries. They do not identify an archive or its data targets.
    artist.include_unlisted_exception_functions()
    artist.include_unlisted_crt_leaves()
    identity = json.loads((REPO / "progress/identity.json").read_text(encoding="utf-8"))
    tu_index = json.loads((REPO / "progress/tu_index.json").read_text(encoding="utf-8"))
    homes = json.loads((REPO / "progress/class_homes.json").read_text(encoding="utf-8"))
    tu_of = {}
    for key, tu in tu_index.items():
        for name in tu.get("functions", []):
            tu_of.setdefault(name, key)
    by_address = {}
    for name, entry in identity.items():
        for text in entry.get("x360_addrs") or []:
            by_address.setdefault(int(text, 16), name)
    # A TU DWARF took from an inlined toolchain header goes to the file that defines the function.
    decfigs = tuhome.decfigs_entries(identity, Path(args.decfigs) if getattr(args, "decfigs", None) else tuhome.DECFIGS_FILES)
    native_of = defaultdict(set)
    for record in ledger.load_records():
        for fn in record.get("functions", []):
            if fn.get("artist"):
                native_of[int(fn["artist"], 16)].add(record["source"])
    rows, sizes_from = [], defaultdict(int)
    for address in sorted(artist.names):
        size, origin = artist.size(address)
        sizes_from[origin] += 1
        name = artist.names[address]
        # Every named function keeps its ledger TU, so the X360 treemap groups it exactly
        # like the PC progress map does; SDK-provided bodies only change category and area.
        tu = None if address in artist.unnamed else tu_of.get(by_address.get(address, name))
        recovered_tu = artist.identified_tus.get(address)
        if tu is None and recovered_tu in tu_index:
            tu = recovered_tu
        if is_toolchain_path(tu):
            canonical = by_address.get(address, name)
            tu = real_tu(tu, decfigs=decfigs.get(canonical), native=native_of.get(address, ()), tu_keys=tu_index)
        if address in provided:
            category, area = "sdk", "XDK/" + provided[address]["lib"]
        elif address in artist.unnamed:
            category, area = "unnamed", "unnamed"
        else:
            category, area = "game", area_of(tu, tu_index.get(tu, {}), homes)
        rows.append(["%08X" % address, size, name, category, area, tu])
    counts = defaultdict(int)
    for row in rows:
        counts[row[3]] += 1
    meta = {"generated_at": ledger.now_iso(), "functions": len(rows), "categories": dict(counts),
            "sizes": dict(sizes_from), "xdk": "6534.4", "compiler": compiler_version(xdk),
            "pack_sha256": hashlib.sha256((REPO / "progress/asmaudit_artist.json.gz").read_bytes()).hexdigest(),
            "providers": {"%08X" % a: f"{p['lib']}:{p['member']}" for a, p in sorted(provided.items())},
            # measure_object pairs a C++ symbol with these only where its bytes are the library's: the archive symbol is C
            "c_linkage": ["%08X" % a for a, p in sorted(provided.items()) if not p["symbol"].startswith("?")]}
    ledger.write_universe({"meta": meta, "functions": rows})
    print(json.dumps({k: v for k, v in meta.items() if k != "providers"}, indent=1))


GROUP3 = {"GameShared/GameClasses", "SDKs/EATech", "SDKs/Packages", "b5-decomp/vendor"}


def area_of(tu_key, tu, homes):
    if tu_key is None:
        return "unassigned"
    source = tu.get("source")
    if source == "vendor" or source == "module":
        return tu_key.replace(":", "/", 1)
    path = tu_key
    if source == "class":
        home = homes.get(tu_key)
        if not home:
            return "classes without a home file"
        path = home.replace("b5-decomp/src/", "")
    path = path.replace("\\", "/")
    m = re.search(r"(?:^|/)(GameShared|GameSource|SDKs|SharedClasses)/", path)
    if m:
        path = path[m.start(1):]
    parts = [p for p in os.path.normpath(path).replace("\\", "/").split("/") if p not in ("", ".")]
    depth = 3 if "/".join(parts[:2]) in GROUP3 else 2
    return "/".join(parts[:depth]) if parts else "unassigned"


def summary(args):
    universe_data = ledger.load_universe()
    records = ledger.load_records()
    state = ledger.load_state()
    head = args.head
    blobs = behind = None
    if args.b5:
        head = head or git(args.b5, "rev-parse", f"origin/{ledger.BRANCH}").strip()
        blobs = head_blobs(args.b5, head)
        verified = state.get("verified_commit")
        if verified:
            ok = subprocess.run(["git", "-C", str(args.b5), "merge-base", "--is-ancestor", verified, head],
                                capture_output=True).returncode == 0
            behind = int(git(args.b5, "rev-list", "--count", f"{verified}..{head}").strip()) if ok else None
    previous = json.loads(ledger.SUMMARY.read_text(encoding="utf-8")) if ledger.SUMMARY.is_file() else None
    s = ledger.build_summary(universe_data, records, head=head, head_blobs=blobs, state=state, behind=behind,
                             previous=previous)
    ledger.write_summary(s)
    g = s["totals"]["game"]
    print(f"bytematch summary at {(head or 'no head')[:12]}: {g['exact']}/{g['functions']} game functions exact, "
          f"{s['totals']['objects']['sources']} records, {s['totals']['objects']['stale']} stale")


def setup(args):
    ok = True
    xdk = find_xdk(getattr(args, "xdk", None))
    if xdk:
        print(f"XDK      ok  {xdk}  (cl {compiler_version(xdk)})")
    else:
        print("XDK      MISSING: no root holding bin/win32/cl.exe and include/xbox/xtl.h.\n"
              "         Installing the XDK is not enough (without VS 2008/2010 it omits the compiler,\n"
              "         and an XEDK it set is ignored). Extract the setup's CAB into an empty folder:\n"
              "           7z x -tcab XDKSetupXenon6534.4.exe -o<folder>\n"
              "         then set xdk = \"<folder>/XDK\" under [x360] in build.config.toml (or BRN_XDK).\n"
              "         Details: the x360-toolchain skill, or README.md \"Byte Matching Setup\".")
    ok &= xdk is not None
    tree = find_tree(getattr(args, "tree", None))
    has_tree = (tree / "tools" / "build_x360.py").is_file()
    print(f"tree     {'ok  ' + str(tree) + '  ' + git(tree, 'rev-parse', '--abbrev-ref', 'HEAD').strip() if has_tree else 'MISSING: ' + str(tree) + '  (git -C b5-decomp fetch origin x360 && git -C b5-decomp worktree add ../b5-x360 x360; then the three vendor submodules, see README)'}")
    ok &= has_tree
    if has_tree and (tree / "tools" / LOADING_TEXTURES).is_file():
        made = (tree / LOADING_INCLUDE).is_file()
        print(f"generated {'ok' if made else 'absent (written by the next compile from the ARTIST image)'}")
    try:
        from artist import Artist
        Artist().bytes(0x821F0000, 4)
        print("ARTIST   ok  image bytes readable")
    except BaseException as exc:  # x360rd exits when the image is absent
        print(f"ARTIST   MISSING: {exc}")
        ok = False
    print(f"universe {'ok' if ledger.UNIVERSE.is_file() else 'MISSING: work match universe'}")
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="work match", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tree", help="native b5-decomp checkout (default: [x360].tree, BRN_X360_TREE or ./b5-x360)")
    ap.add_argument("--xdk", help="extracted XDK root (default: [x360].xdk, BRN_XDK or XEDK)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup").set_defaults(fn=setup)
    c = sub.add_parser("compile")
    c.add_argument("sources", nargs="*")
    c.add_argument("--all", action="store_true")
    c.add_argument("--import-sweep", metavar="COMPILE_RESULTS_JSON",
                   help="adopt a finished native sweep built with /showIncludes and matching assertion locations")
    c.add_argument("--jobs", type=int, default=8)
    c.set_defaults(fn=compile_cmd)
    m = sub.add_parser("measure")
    m.add_argument("sources", nargs="*")
    m.add_argument("--all", action="store_true")
    m.add_argument("--record", action="store_true", help="write progress/bytematch/objects/ records (clean, pushed HEAD only)")
    m.add_argument("--compile", action="store_true", help="recompile first even if an object is cached")
    m.add_argument("--no-compile", action="store_true")
    m.add_argument("--jobs", type=int, default=8, help="parallel jobs for compilation and full comparisons")
    m.add_argument("-v", "--verbose", action="store_true")
    m.set_defaults(fn=measure)
    r = sub.add_parser("refresh")
    r.add_argument("--record", action="store_true")
    r.add_argument("--jobs", type=int, default=8, help="parallel jobs for compilation and full comparisons")
    r.set_defaults(fn=refresh)
    rc = sub.add_parser("record", help="record at the pushed head, compare exact counts with HEAD, stage the ledger")
    rc.add_argument("--reuse-from", metavar="TREE",
                    help="borrow verified XDK objects from another local native checkout before recompiling")
    rc.add_argument("--pull", action="store_true", help="git pull --ff-only the native tree first")
    rc.add_argument("--universe", action="store_true",
                    help="rebuild the universe even when progress/source_aliases.json is unchanged")
    rc.add_argument("--stage", action="store_true", help="stage the changed ledger paths when nothing was lost")
    rc.add_argument("--commit", action="store_true",
                    help="commit the staged ledger with the totals and the `work trailer` lines (implies --stage)")
    rc.add_argument("--push", action="store_true",
                    help="rebase onto origin/main and push the recording commit (implies --commit)")
    rc.add_argument("--allow-loss", action="store_true",
                    help="record even when exact functions are lost, listing them: only after a stricter "
                         "measuring change, never for a source regression")
    rc.add_argument("--jobs", type=int, default=8, help="parallel jobs for compilation and full comparisons")
    rc.set_defaults(fn=record_cmd)
    sub.add_parser("status").set_defaults(fn=status)
    g = sub.add_parser("gaps", help="audit the ARTIST text range against the function catalogue")
    g.add_argument("-n", type=int, default=10, help="maximum number of nonzero gaps to list")
    g.set_defaults(fn=gaps)
    n = sub.add_parser("next")
    n.add_argument("-n", type=int, default=15)
    n.add_argument("--area")
    n.add_argument("--prefix", help="filter by source path prefix (e.g. src/GameSource/Gui/)")
    n.add_argument("--missing", action="store_true", help="smallest functions with no compiled body")
    n.add_argument("--tier", choices=("small", "assert-only"),
                   help="small-model-safe queue (non-VMX, high score, <=max-size, .cpp only) or assert-only string mismatches")
    n.add_argument("--min-score", type=float, default=75.0)
    n.add_argument("--max-size", type=int, default=800)
    n.add_argument("--log", help="skip ARTIST addresses already listed in this lane/worker log")
    n.add_argument("--allow-unverified", action="store_true")
    n.add_argument("--no-vmx-filter", action="store_true")
    n.set_defaults(fn=next_cmd)
    s = sub.add_parser("show")
    s.add_argument("name")
    s.set_defaults(fn=show)
    d = sub.add_parser("diff")
    d.add_argument("name")
    d.add_argument("--source")
    d.add_argument("--compile", action="store_true", help="recompile the source first")
    d.add_argument("--diagnose", action="store_true", help="print automated pattern diagnostics before the diff")
    d.set_defaults(fn=diff)

    def _forward_lint(ns):
        import lint as lint_mod
        argv_ = []
        if ns.tree:
            argv_ += ["--tree", ns.tree]
        if ns.staged:
            argv_.append("--staged")
        elif ns.diff is not None:
            argv_ += ["--diff", ns.diff] if ns.diff else ["--diff"]
        elif ns.files:
            argv_ += ["--files", *ns.files]
        if ns.profile:
            argv_ += ["--profile", ns.profile]
        if ns.scope_file:
            argv_ += ["--scope-file", str(ns.scope_file)]
        if ns.dwarf_dir:
            argv_ += ["--dwarf-dir", str(ns.dwarf_dir)]
        if ns.allow_build_script:
            argv_.append("--allow-build-script")
        if ns.json:
            argv_.append("--json")
        return lint_mod.main(argv_)

    lt = sub.add_parser("lint", help="fidelity, DWARF-local (D20), directive and scope linter")
    lt_mode = lt.add_mutually_exclusive_group()
    lt_mode.add_argument("--staged", action="store_true")
    lt_mode.add_argument("--diff", nargs="?", const="", metavar="BASE")
    lt_mode.add_argument("--files", nargs="+")
    lt.add_argument("--profile", choices=("standard", "strict"), default=None)
    lt.add_argument("--scope-file", type=Path)
    lt.add_argument("--dwarf-dir", type=Path)
    lt.add_argument("--allow-build-script", action="store_true")
    lt.add_argument("--json", action="store_true")
    lt.set_defaults(fn=_forward_lint)

    def _forward_check(ns):
        import check as check_mod
        argv_ = [*ns.sources]
        if ns.tree:
            argv_ += ["--tree", ns.tree]
        if ns.xdk:
            argv_ += ["--xdk", ns.xdk]
        for h in ns.header:
            argv_ += ["--header", h]
        if ns.changed:
            argv_.append("--changed")
        if ns.lint:
            argv_.append("--lint")
        if ns.profile:
            argv_ += ["--profile", ns.profile]
        if ns.scope_file:
            argv_ += ["--scope-file", str(ns.scope_file)]
        if ns.dwarf_dir:
            argv_ += ["--dwarf-dir", str(ns.dwarf_dir)]
        if ns.strict_verify:
            argv_.append("--strict-verify")
        if ns.no_compile:
            argv_.append("--no-compile")
        argv_ += ["--jobs", str(ns.jobs)]
        if ns.quiet:
            argv_.append("-q")
        if ns.json:
            argv_.append("--json")
        return check_mod.main(argv_)

    ck = sub.add_parser("check", help="regression, unity/header dependent, symbol-survival and SDK gate")
    ck.add_argument("sources", nargs="*")
    ck.add_argument("--header", action="append", default=[])
    ck.add_argument("--changed", action="store_true")
    ck.add_argument("--lint", action="store_true")
    ck.add_argument("--profile", choices=("standard", "strict"), default="standard")
    ck.add_argument("--scope-file", type=Path)
    ck.add_argument("--dwarf-dir", type=Path)
    ck.add_argument("--strict-verify", action="store_true")
    ck.add_argument("--no-compile", action="store_true")
    ck.add_argument("--jobs", type=int, default=8)
    ck.add_argument("-q", "--quiet", action="store_true")
    ck.add_argument("--json", action="store_true")
    ck.set_defaults(fn=_forward_check)

    def _forward_dossier(ns):
        import dossier as dossier_mod
        argv_ = list(ns.name)
        if ns.tree:
            argv_ += ["--tree", ns.tree]
        if ns.xdk:
            argv_ += ["--xdk", ns.xdk]
        if ns.source:
            argv_ += ["--source", ns.source]
        if ns.out:
            argv_ += ["--out", str(ns.out)]
        if ns.cache_dir:
            argv_ += ["--cache-dir", str(ns.cache_dir)]
        if ns.measure:
            argv_.append("--measure")
        if ns.compile:
            argv_.append("--compile")
        if ns.ps3_lineinfo:
            argv_ += ["--ps3-lineinfo", str(ns.ps3_lineinfo)]
        if ns.dwarf_dir:
            argv_ += ["--dwarf-dir", str(ns.dwarf_dir)]
        if ns.micro_brief:
            argv_.append("--micro-brief")
        if ns.json:
            argv_.append("--json")
        return dossier_mod.main(argv_)

    ds = sub.add_parser("dossier", help="pre-assembled function brief (DWARF, constants, asserts, diff)")
    ds.add_argument("name", nargs="+", help="one or more ARTIST names or 8-hex addresses of one source")
    ds.add_argument("--source")
    ds.add_argument("--out", type=Path, help="batch: one <address>.md per function, one summary line each")
    ds.add_argument("--cache-dir", type=Path, help="batch: a private compile cache for a parallel worker")
    ds.add_argument("--measure", action="store_true", help="batch: the object's gains and losses vs the record")
    ds.add_argument("--compile", action="store_true")
    ds.add_argument("--ps3-lineinfo", type=Path)
    ds.add_argument("--dwarf-dir", type=Path)
    ds.add_argument("--micro-brief", action="store_true")
    ds.add_argument("--json", action="store_true")
    ds.set_defaults(fn=_forward_dossier)

    def _forward_try(ns):
        import worker
        return worker.try_cmd(ns)

    tr = sub.add_parser("try", help="bounded small-model iteration loop with strict lint and auto-revert")
    tr.add_argument("name")
    tr.add_argument("--source")
    tr.add_argument("--max-attempts", type=int, default=5)
    tr.add_argument("--max-lint-fails", type=int, default=2)
    tr.add_argument("--profile", choices=("standard", "strict"), default="strict")
    tr.add_argument("--scope-file", type=Path)
    tr.add_argument("--dwarf-dir", type=Path)
    tr.add_argument("--with-unity", action="store_true", help="also compile and check the owning unity TU")
    tr.add_argument("--strict-verify", action="store_true")
    tr.add_argument("--save-patch", type=Path, help="export verified exact diff as a patch into this directory")
    tr.add_argument("--escalate", choices=("needs_header", "needs_unity", "needs_alias", "dev_bug", "vmx", "stuck"))
    tr.add_argument("--reason", default="")
    tr.add_argument("--reset", action="store_true")
    tr.add_argument("--begin", action="store_true",
                    help="open the session now, BEFORE editing: the file as it is becomes the revert point")
    tr.add_argument("--json", action="store_true")
    tr.set_defaults(fn=_forward_try)

    def _forward_review_packet(ns):
        import worker
        return worker.review_packet_cmd(ns)

    rp = sub.add_parser("review-packet", help="pre-merge fidelity review packet (diffs + DWARF locals/calls + lint)")
    rp.add_argument("--base", help="base revision (default: merge-base HEAD origin/x360)")
    rp.add_argument("--head", default="HEAD")
    rp.add_argument("--profile", choices=("standard", "strict"), default="standard")
    rp.add_argument("--dwarf-dir", type=Path)
    rp.add_argument("--out", type=Path)
    rp.set_defaults(fn=_forward_review_packet)
    u = sub.add_parser("universe")
    u.add_argument("--providers", help="reuse an SDK identification saved as JSON {ARTIST hex: {lib, member, symbol}}")
    u.add_argument("--decfigs", help="DecFIGS decfigs_func_files.json, to rehome toolchain TUs "
                                     "(default: references/DecFIGS/decfigs_func_files.json)")
    u.set_defaults(fn=universe)
    su = sub.add_parser("summary")
    su.add_argument("--b5", type=Path, help="a b5-decomp clone holding the native branch (CI)")
    su.add_argument("--head", help="native branch commit to describe (default: origin/x360 in --b5)")
    su.set_defaults(fn=summary)
    args = ap.parse_args(argv)
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
