"""`work match xex`: build the native XEX at the recorded x360 head, once per head.

The ledger proves functions one object at a time; only a link proves the image holds together (no
unresolved or duplicate symbol, the import thunks in place). `work match record --push` runs this
after every recording it pushes (`--no-xex` skips it); run it by hand for any other head.

It keeps one tool-owned detached worktree of x360, `build/x360/xex-tree/` in the workflow checkout
(never edit it: each run force-checks it out), moves it to the head, brings in the vendor
submodules and the generated includes from `b5-x360/`, and runs that tree's own
`tools/x360/build_xex.py --compile`. That script writes `build/x360/xex/<commit-date>_<head12>/` and
refreshes `build/x360/xex/latest/` when the image links and verifies. A head that already has a
build folder is skipped (`--force` deletes the folder and builds again). Exit codes: 0 linked and
verified (or already built), 1 the link or the check failed (read diagnostics.json), 2 another
build still held the lock after 45 minutes (it waits for a live holder and clears a dead one's lock).

  work match xex [--head REV] [--jobs N] [--force]
"""
from __future__ import annotations

import argparse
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


def build(head: str, jobs: int = 6, force: bool = False) -> int:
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
        if existing:
            shutil.rmtree(existing)
        _prepare_tree(native, head)
        log = OUT / f"build-{head[:12]}.log"
        OUT.mkdir(parents=True, exist_ok=True)
        print(f"building the XEX at {head[:12]} (about 7 minutes at --jobs {jobs}); log {log}", flush=True)
        env = dict(os.environ, MSYS_NO_PATHCONV="1")
        with log.open("w", encoding="utf-8") as handle:
            run = subprocess.run([sys.executable, "-B", str(TREE / "tools" / "x360" / "build_xex.py"),
                                  "--compile", "--jobs", str(jobs), "--out", str(OUT)],
                                 cwd=TREE, env=env, stdout=handle, stderr=subprocess.STDOUT)
        folder = build_folder(OUT, head)
        if folder is None:
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
            print(f"XEX build at {head[:12]} wrote no build folder (exit {run.returncode}):\n  " + "\n  ".join(tail))
            return 1
        linked, report = summarize(folder)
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
    args = ap.parse_args(argv)
    head = args.head or recorded_head()
    if not head:
        raise SystemExit("no recorded head in progress/bytematch/state.json; pass --head")
    return build(head, jobs=args.jobs, force=args.force)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main())
