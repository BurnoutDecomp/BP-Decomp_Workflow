"""`work match xex`: build the native XEX at the recorded x360 head, once per head.

The ledger proves functions one object at a time; only a link proves the image holds together (no
unresolved or duplicate symbol, the import thunks in place). `work match record --push` runs this
after every recording it pushes (`--no-xex` skips it); run it by hand for any other head.

It keeps one tool-owned detached worktree of x360, `build/x360/xex-tree/` in the workflow checkout
(never edit it: each run force-checks it out), moves it to the head, brings in the vendor
submodules and the generated includes from `b5-x360/`, and runs that tree's own
`tools/x360/build_xex.py --compile`. That script writes `build/x360/xex/<commit-date>_<head12>/` and
refreshes `build/x360/xex/latest/` for verified images with the ARTIST title database.
Set [inputs].x360_root or BRN_X360_ROOT to the directory containing BURNOUT_X360_ARTIST.XEX.
Builds with no database still provide link evidence in the per-commit directory.
Keep MAP_ARTIST.BIN beside the
XEX in its own game directory for assertion call stacks. A head that already has a
build folder is skipped (`--force` deletes the folder and builds again). Exit codes: 0 linked and
verified (or already built), 1 the link or the check failed (read diagnostics.json), 2 another
build still held the lock after 45 minutes (it waits for a live holder and clears a dead one's lock).

Compiling all sources is nearly all of a build's time. `--reuse-from TREE` links the objects another native
tree already compiled for matching (same compiler, flags and assertion option), when the matcher's own test
proves every one of them for this head; one that is not proved, and everything is compiled as usual.

  work match xex [--head REV] [--jobs N] [--force] [--reuse-from TREE]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "build" / "x360" / "xex"
TREE = REPO / "build" / "x360" / "xex-tree"
LOCK = REPO / "build" / "x360" / "xex-tree.lock"
STATE = REPO / "progress" / "bytematch" / "state.json"
SUBMODULES = ("vendor/EABase", "vendor/EASTL", "vendor/EAThread")


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    if check and res.returncode:
        raise SystemExit(f"git {' '.join(args)}: {res.stderr.strip() or res.stdout.strip()}")
    return res.stdout


def recorded_head() -> str | None:
    """The x360 commit the committed ledger describes."""
    try:
        return json.loads(STATE.read_text(encoding="utf-8")).get("verified_commit")
    except (OSError, ValueError):
        return None


def build_folder(out: Path, head: str) -> Path | None:
    """The existing build folder of `head` (`<commit-date>_<head12>`, clean or `_dirty`), if any."""
    if not out.is_dir():
        return None
    for folder in sorted(out.iterdir()):
        name = folder.name.removesuffix("_dirty")
        if folder.is_dir() and name.endswith("_" + head[:12]):
            return folder
    return None


def summarize(folder: Path) -> tuple[bool, str]:
    """Whether the build in `folder` linked and verified, and a short report of it."""
    result_path = folder / "result.json"
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = {}
    linked = (folder / "default.xex").is_file() and result.get("link_returncode") == 0
    unresolved = result.get("unresolved_symbols", "?")
    duplicate = result.get("duplicate_symbols", "?")
    lines = [f"XEX {folder.name}: {'linked and verified' if linked else 'FAILED'} "
             f"({result.get('compiled_objects', '?')} objects, {unresolved} unresolved, {duplicate} duplicate)"]
    if linked:
        lines.append(f"  {folder / 'default.xex'}")
        check_path = folder / "mapped-image-verification.json"
        check = json.loads(check_path.read_bytes()) if check_path.is_file() else {}
        if check.get("title_resource"):
            lines.append("  Verified title database 45410806 (XDBF)")
        else:
            lines.append("  No verified title database. For Xenia, set BRN_X360_ROOT to the folder containing "
                         "BURNOUT_X360_ARTIST.XEX and rebuild a supported head with --force.")
    else:
        diagnostics = folder / "diagnostics.json"
        lines.append(f"  read {diagnostics if diagnostics.is_file() else result_path}: a link failure is a source "
                     "bug on x360; fix the owning declaration, never a stub")
        try:
            groups = json.loads(diagnostics.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            groups = {}
        for kind in ("unresolved", "duplicate"):
            by_folder = groups.get(kind) or {}
            if isinstance(by_folder, dict):
                for where, symbols in sorted(by_folder.items(), key=lambda kv: -len(kv[1]))[:8]:
                    lines.append(f"  {kind:10} {len(symbols):4}  {where}")
    return linked, "\n".join(lines)


def _prepare_tree(native: Path, head: str) -> None:
    if not (TREE / ".git").exists():
        TREE.parent.mkdir(parents=True, exist_ok=True)
        _git(native, "worktree", "add", "-q", "--detach", str(TREE), head)
    else:
        _git(TREE, "checkout", "-q", "--force", "--detach", head)
    urls = []
    for sub in SUBMODULES:
        urls += ["-c", f"submodule.{sub}.url={(native / sub).as_posix()}"]
    # The URLs go on the command line only: `git config` here would write the shared module config.
    _git(TREE, "-c", "protocol.file.allow=always", *urls, "submodule", "update", "--init", "--force", *SUBMODULES)
    # The generated includes, and the prepared linker (else build_xex prepares its own, which
    # needs the Windows SDK's mt.exe).
    for folder, refresh in (("generated", True), ("tool-host", False)):
        source = native / "build" / "x360" / folder
        if not source.is_dir():
            continue
        target = TREE / "build" / "x360" / folder
        target.mkdir(parents=True, exist_ok=True)
        for item in source.iterdir():
            if item.is_file() and (refresh or not (target / item.name).is_file()):
                shutil.copy2(item, target / item.name)


LOCK_WAIT_SECONDS = 45 * 60


def _pid_alive(pid: int) -> bool:
    """Whether a process with this id still runs (the lock holds the builder's pid)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in out.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def acquire_lock(wait_seconds: int = LOCK_WAIT_SECONDS, poll: int = 15):
    """Take the build lock, waiting while a live build holds it and clearing a dead holder's lock.

    A lane's own `work match xex` can hold the lock when a record links; giving up at once left the
    recorded head unlinked (record 132). Returns the lock's file descriptor, or None after the wait."""
    waited = 0
    LOCK.parent.mkdir(parents=True, exist_ok=True)  # build/x360 may not exist yet (fresh clone, cleaned disk)
    while True:
        try:
            return os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            pass
        try:
            holder = int(LOCK.read_text().strip() or 0)
        except (OSError, ValueError):
            holder = 0
        if holder and not _pid_alive(holder):
            print(f"clearing a stale XEX lock left by process {holder}")
            LOCK.unlink(missing_ok=True)
            continue
        if waited >= wait_seconds:
            return None
        if waited == 0:
            print(f"waiting for the XEX build of process {holder or '?'} to release {LOCK}")
        time.sleep(poll)
        waited += poll


def _match_percentage() -> float | None:
    """Game-code exact byte-match percentage from the local ledger (or published summary)."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import ledger

        if ledger.UNIVERSE.is_file() and ledger.RECORDS.is_dir():
            summary = ledger.build_summary(ledger.load_universe(), ledger.load_records())
            game = summary["totals"]["game"]
        elif ledger.SUMMARY.is_file():
            game = json.loads(ledger.SUMMARY.read_text(encoding="utf-8"))["totals"]["game"]
        else:
            return None
        total = game.get("bytes") or 0
        return (game.get("exact_bytes", 0) * 100.0 / total) if total else None
    except (OSError, ValueError, KeyError, ImportError):
        return None


def latest_stem(head: str, pct: float | None = None) -> str:
    """Collision-free stem for latest/ artifacts: Burnout_X360_<pct>pct_<head8>."""
    if pct is None:
        pct = _match_percentage()
    pct_tag = f"{pct:.2f}pct" if pct is not None else "unknownpct"
    return f"Burnout_X360_{pct_tag}_{head[:8]}"


def promote_latest(folder: Path, latest: Path, head: str, pct: float | None = None) -> str | None:
    """Keep the named sidecars and supply the fixed filename the game's assert reader opens."""
    xex_src = folder / "default.xex"
    if not xex_src.is_file():
        return None
    # Check the pair and build the binary map before replacing the previous package.
    map_path = folder / "native-game.map"
    check = json.loads((folder / "mapped-image-verification.json").read_bytes())
    if (check["status"] != "pass" or hashlib.sha256(xex_src.read_bytes()).hexdigest() != check["xex_sha256"]
            or hashlib.sha256(map_path.read_bytes()).hexdigest() != check["map_sha256"]):
        raise ValueError(f"{folder}: XEX and map do not match the verified build")
    # Keep pre-resource-check heads usable for historical link audits. A new
    # verifier reports null explicitly when it could only produce a static link.
    if "title_resource" in check and not check["title_resource"]:
        print(f"{folder}: static link only, keeping the previous latest/ package")
        return None
    sys.path.insert(0, str(REPO / "tools" / "build"))
    import make_cgsmap

    preferred_base, raw = make_cgsmap.parse_map_with_base(str(map_path))
    if not preferred_base or not raw:
        raise ValueError(f"{map_path}: missing image base or function symbols")
    records = make_cgsmap.build_records(raw)
    stem = latest_stem(head, pct=pct)
    cgsmap_path = folder / f"{stem}.cgsmap"
    make_cgsmap.write_cgsmap(str(cgsmap_path), records, big_endian=True, base_address=preferred_base)

    latest.mkdir(parents=True, exist_ok=True)
    for pattern in ("*.xex", "*.map", "*.cgsmap", "MAP_ARTIST.BIN"):
        for old in latest.glob(pattern):
            old.unlink(missing_ok=True)
    shutil.copyfile(map_path, latest / f"{stem}.map")
    shutil.copyfile(cgsmap_path, latest / f"{stem}.cgsmap")
    # BrnGameModule::Construct registers d:\MAP_ARTIST.BIN regardless of the XEX name.
    shutil.copyfile(cgsmap_path, latest / "MAP_ARTIST.BIN")
    shutil.copyfile(xex_src, latest / f"{stem}.xex")

    for name in ("result.json", "mapped-image-verification.json"):
        src = folder / name
        if src.is_file():
            shutil.copyfile(src, latest / name)

    build_txt = latest / "BUILD.txt"
    if build_txt.is_file():
        lines = [line.replace("default.xex", f"{stem}.xex")
                 for line in build_txt.read_text(encoding="utf-8").splitlines()]
        build_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return stem


KEEP_BUILDS = 2   # per-commit build folders kept after a good link (latest/ holds the promoted copy)
KEEP_LOGS = 4


def prune_old_builds(out: Path, keep: Path) -> None:
    """Delete all but the newest KEEP_BUILDS per-commit build folders and KEEP_LOGS build logs.

    Each record builds a ~100 MB folder named <date>_<head12>; 60 of them had piled up (6 GB). latest/ and
    objects/ are not touched, and neither is the folder just built."""
    import re

    folders = sorted((p for p in out.iterdir() if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}_[0-9a-f]{12}", p.name)),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    for old in [p for p in folders if p != keep][KEEP_BUILDS - 1:]:
        shutil.rmtree(old, ignore_errors=True)
    logs = sorted(out.glob("build-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in logs[KEEP_LOGS:]:
        old.unlink(missing_ok=True)


def reuse_objects(donor: Path, head: str, folder: Path) -> tuple[int, int]:
    """Describe DONOR's matching objects in FOLDER as build_xex.py reads them. (sources, how many are not proved for HEAD);
    FOLDER is written only when every source is proved."""
    import bytematch

    donor = Path(donor).resolve()
    xdk = bytematch.need_xdk(argparse.Namespace(xdk=None))
    index = bytematch.load_index(donor)
    inputs = bytematch.BuildInputs(bytematch.tree_entries(donor, head))
    sources = sorted(s for s in inputs.blobs if s.endswith((".cpp", ".c")) and s.startswith(("src/", "vendor/"))
                     and "pc" not in s.lower().split("/"))
    unproved = list(bytematch.unverified_objects(donor, xdk, head, inputs, index, sources, allow_failed=True))
    if unproved:
        return len(sources), len(unproved)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    # build_xex.py reads the logs only for the sources that a source includes (unity members), by their path inside its
    # own tree. All others share one empty log: thousands of new files take minutes to open while a virus scanner looks.
    empty = folder / "no-members.log"
    empty.write_text("", encoding="utf-8")
    rows = []
    for source in sources:
        entry = index[source]
        members = [path for path in entry["includes"] if path.lower().endswith((".cpp", ".c"))]
        log = folder / (Path(entry["log"]).stem + ".log") if members else empty
        if members:
            log.write_text("".join(f"Note: including file: {TREE / path}\n" for path in members), encoding="utf-8")
        rows.append({"source": source, "passed": bool(entry["passed"]), "object": entry["object"], "log": str(log),
                     "command": entry["command"]})
    (folder / "compile-results.json").write_text(json.dumps({"stage": "reused", "donor": str(donor), "results": rows}), encoding="utf-8")
    (folder / "head.json").write_text(json.dumps({"head": head}), encoding="utf-8")
    return len(sources), 0


def build(head: str, jobs: int = 6, force: bool = False, reuse_from: Path | None = None) -> int:
    import bytematch

    native = bytematch.find_tree(None)
    head = _git(native, "rev-parse", "--verify", head + "^{commit}").strip()
    existing = build_folder(OUT, head)
    if existing and not force:
        linked, report = summarize(existing)
        print(f"already built at {head[:12]}\n{report}")
        return 0 if linked else 1
    fd = acquire_lock()
    if fd is None:
        print(f"another XEX build still holds {LOCK} after {LOCK_WAIT_SECONDS // 60} minutes")
        return 2
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        # Another build may have linked this head while we waited for the lock (a record's link and a
        # manual `work match xex` of the same head): build_xex.py then refuses with "Output already exists".
        existing = build_folder(OUT, head)
        if existing and not force:
            linked, report = summarize(existing)
            print(f"already built at {head[:12]} while waiting for the lock\n{report}")
            return 0 if linked else 1
        if existing:
            shutil.rmtree(existing)
        _prepare_tree(native, head)
        log = OUT / f"build-{head[:12]}.log"
        OUT.mkdir(parents=True, exist_ok=True)
        objects = ["--compile", "--jobs", str(jobs)]
        if reuse_from:
            total, unproved = reuse_objects(reuse_from, head, OUT / "reused")
            if unproved:
                print(f"{unproved} of {total} objects of {reuse_from} are not proved for {head[:12]}: compiling all", flush=True)
            else:
                print(f"linking the {total} objects {reuse_from} compiled for {head[:12]}", flush=True)
                objects = ["--objects", str(OUT / "reused")]
        print(f"building the XEX at {head[:12]} (compiling takes about 7 minutes at --jobs {jobs}); log {log}", flush=True)
        env = dict(os.environ, MSYS_NO_PATHCONV="1")
        with log.open("w", encoding="utf-8") as handle:
            run = subprocess.run([sys.executable, "-B", str(TREE / "tools" / "x360" / "build_xex.py"),
                                  *objects, "--out", str(OUT)],
                                 cwd=TREE, env=env, stdout=handle, stderr=subprocess.STDOUT)
        folder = build_folder(OUT, head)
        if folder is None:
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
            print(f"XEX build at {head[:12]} wrote no build folder (exit {run.returncode}):\n  " + "\n  ".join(tail))
            return 1
        linked, report = summarize(folder)
        if linked and run.returncode == 0:
            promote_latest(folder, OUT / "latest", head)
            prune_old_builds(OUT, keep=folder)
        print(report)
        return 0 if linked and run.returncode == 0 else 1
    finally:
        LOCK.unlink(missing_ok=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="work match xex", description=__doc__.splitlines()[0],
                                 epilog="Never launch the XEX, Xenia or an emulator: the maintainer runs it.")
    ap.add_argument("--head", help="x360 commit to build (default: the recorded head in progress/bytematch/state.json)")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--force", action="store_true", help="delete this head's build folder and build it again")
    ap.add_argument("--reuse-from", type=Path, metavar="TREE",
                    help="link the matching objects of this native tree when all are proved for the head; else compile")
    args = ap.parse_args(argv)
    head = args.head or recorded_head()
    if not head:
        raise SystemExit("no recorded head in progress/bytematch/state.json; pass --head")
    return build(head, jobs=args.jobs, force=args.force, reuse_from=args.reuse_from)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main())
