# progress/ — the shared ledger

Agent-agnostic state for the decomp. This directory is the single source of truth
for *what has been done* and *what the work units are*, readable by any agent
(Claude Code, Codex, Antigravity, API loops). See [`../STRATEGY.md`](../STRATEGY.md)
for the plan and [`../AGENTS.md`](../AGENTS.md) for how to work against it.

## Artifacts

| File | Built by | What it is |
|------|----------|------------|
| `identity.json` | `tools/work/build_identity.py` | Cross-build identity table. One entry per X360 function, keyed by **normalized qualified name**, with its X360 address(es), DecFIGS `primary_file` (if any), and PS3 corroboration. The canonical map between builds. |
| `unidentified.json` | `tools/work/build_unidentified.py` | The counterpart to `identity.json`: every function IDA found in the X360 binary that has **no name**, so no DWARF file and no RTTI class can claim it. Addresses + instruction counts only — no code. Without it these fall out of the denominator entirely (neither done nor todo), and completion is measured against the part of the binary already named. |
| `tu_index.json` | `tools/work/build_tu_index.py` | The work-unit list: every function grouped into a translation unit, `source` = `decfigs` (real file, ~43%) or `class` (fallback, ~57%). Each TU has a `status` (todo/in_progress/done/blocked). |
| `skeletons/` | `tools/work/gen_skeleton.py` | *Generated, git-ignored.* Per-TU reconstruction seeds (signatures + pseudocode + trap stubs). Regenerate on demand. |
| `ledger.sqlite` | `tools/work/work.py seed` | **The ledger** — live store for per-TU/per-function status, owners, blockers, the TU dependency graph, and an event log. *Git-ignored* (local working store): rebuilt from the committed files below. |
| `status.json` | committed, auto-written | The mutable progress (which TUs/funcs are done, owners, blockers) — only non-default rows. Committed so a fresh clone resumes where the last commit left off. |
| `tu_deps.json` | committed, `work seed --deps` | The TU→TU dependency graph (21,548 edges) mirrored from the xref analysis, so leaf-first `next` works after a clone **without** `.ida-exports/` or IDA. |
| `linked_files.json` | `tools/work/build_linked_files.py` (CI, after every exe build) | **What the compiler actually opened for the exe.** `sources` = the repo files on the compile line (the bat's list after its filters), `headers` = every repo file they `#include`, both read back from `compile_exe.py`'s per-TU `/showIncludes` `.d` files. A TU is in the executable when its home file is in either list; counting only the bat misses every TU whose code lives in a header (`CgsArray.h`, `CgsFifoQueue.h`, ...). Paths are repo-relative with forward slashes, so compare them case-insensitively. `summary` gives TU counts under `meta.tu_homes`; the work server should apply its own TU→file mapping to the lists. A compiled file can still lose a function to `/OPT:REF`; that is `asmaudit.json`'s tier X. |
| `SILENT_LINK_INVENTORY.md` + `silent_link_inventory.json` | `tools/re/silent_link_sweep.py` | **The silent-link inventory.** A function the console CALLS, declared in our headers, defined nowhere and referenced by nothing links in *complete silence* — no warning, no linker error, no assert. Three player-visible bugs of that shape landed in one session (#17 `c227a165`, #14 `51cd862d`, `2f0e038a`). Every such declaration, cross-referenced against the ARTIST export and classed **A** (a mounted body of ours is the console's caller ⇒ running wrong now) / **B** (latent) / **C** (no direct caller — *not* proof of absence: virtuals have no `xrefs_to`). `--control` replays the sweep against `c227a165^` and must re-find the seed bugs. |
| `bytematch/` | `tools/bytematch/bytematch.py` (`work match`) | **The byte-match ledger** of the native X360 tree (b5-decomp `x360`). `universe.json.gz`: every ARTIST function with size, name, category (`game` / `sdk`, an XDK library body / `unnamed`), area and TU. `objects/<source>.json`: one record per native source, naming the `x360` commit and source blob it was measured at and each function's verdict (`exact`, `nonmatching` with a fuzzy score, `unpaired`). `state.json`: the commit at which every record was last proven current. Written only by `work match measure|refresh --record`. Procedure: the `byte-match` skill. |
| `bytematch.json` + `BYTEMATCH.md` | `.github/workflows/bytematch.yml` (CI) | **The byte-match summary**: the universe joined with the records and the `x360` head (exact / not matching / missing per function, area and file; stale records flagged; when each function first matched). Rebuilt on every push to `x360` and every push of records, then imported by the work server. Bot-owned: never commit by hand. |
| `bytematch/build_graph/` | `work graph-names import` | Local reference snapshots of Build Graph names, proposals, and type evidence, grouped by build and kind. Find entries with `work graph-names show`. Measured verdicts continue to come from the object receipts. See [import-build-graph](../.agents/skills/import-build-graph/SKILL.md). |
| `bytematch/artist_graph_names.jsonl` | `work graph-names export-dashboard` | Names-only public catalogue from Build Graph for unnamed ARTIST extents. CI applies the names to the dashboard with their provenance and keeps the measured match totals. |
| `sweep/silent_declarations.json` | *frozen snapshot, no generator* | The declaration-first companion to the above (2026-09-07, b5 `465fa81b`). Kept only for the two axes the tool does not produce: `not-in-console` (2,312 declarations ARTIST has no function for — candidate **inventions**) and `dropped_has_call_site` (1,154 bodiless declarations our tree calls, which link only because the calling TU is unmounted). |

## Current state (Phase 0)

- 30,082 functions in the X360 binary: **27,549 named/identified**, **2,533 still unnamed**
  (~6% of the executable's code — real bodies, median 39 instructions, 320 of them over 100).
- 11,357 (43%) have real DecFIGS file attribution; the rest are grouped by class.
- 4,412 translation units (1,655 file-backed, 2,740 class-backed, plus module/vendor).
  The unnamed functions belong to none of them: they live in one synthetic bucket that
  counts toward the *function* totals and never toward the TU totals.

## Regenerate

```powershell
python tools/work/build_identity.py     # -> identity.json
python tools/work/build_unidentified.py --apply  # -> unidentified.json (needs .ida-exports/)
python tools/work/build_tu_index.py      # -> tu_index.json  (reads identity.json)
python tools/work/gen_skeleton.py "<TU key>"   # -> a skeleton on stdout / -o file
python tools/work/build_linked_files.py  # -> linked_files.json (after build_game_exe.bat)
python tools/re/silent_link_sweep.py     # -> SILENT_LINK_INVENTORY.md + silent_link_inventory.json
python tools/re/silent_link_sweep.py --control   # prove the sweep still FINDS a known instance
```

## The `work` CLI (Phase 1 — live)

```powershell
work bootstrap            # fresh clone: submodules + rebuild ledger from committed state
work seed --deps          # build ledger.sqlite from the JSONs + the dep graph
work status               # counts by status, % done
work next -n 5            # next leaf-first ready TUs (fewest unresolved deps first)
work show <tu>            # concise overview: functions, signatures, dependency TUs
work show <tu> --full     # the full reconstruction dossier (pseudocode, locals,
                          #   DecFIGS dwarfdump hints, LegacySrc original source,
                          #   callee sigs; --asm, -o file)
work start <tu>           # claim (todo -> in_progress)
work stubs <tu> [--list]  # trap-stub defs for the TU's not-yet-done callees; --list
                          #   shows what must be declared (the gate is compile-only,
                          #   so the emitted .cpp matters at the future link phase)
work submit <tu>          # compile gate (cl /c); on pass, emit a reviewer packet
work review <tu> --verdict pass|fail [--notes "…"]   # record the reviewer verdict
work block <tu> "reason"  # / work unblock <tu>
```

`work` (the `work.cmd` shim) is what the in-chat agent shells out to — it is not an
agent launcher. The ledger is its durable memory *between* sessions and tools.

## Phase 2 — the dossier (live)

`work show <tu> --full` ([`tools/work/dossier.py`](../tools/work/dossier.py))
assembles the full reconstruction brief for a TU: per-function clean signature,
decompiler locals, full pseudocode, callee signatures (with "already recovered ->
path" status), caller context, matching **DecFIGS dwarfdump declaration/type/local
variable hints** for DecFIGS-backed source paths, the **original LegacySrc source
file** when the TU's `primary_file` exists in the legacy reference (483 TUs touch it), and a
type-header pointer.
`--asm` adds disassembly; `-o <file>` writes it out.

## Phase 3 — verification (live)

`work submit` runs the per-TU **compile gate** (`cl /c`, no link;
[`tools/work/verify.py`](../tools/work/verify.py); flags/includes from the canonical
`tools/build/msvc_flags.txt` + `msvc_includes.txt`, MSVC located by
`tools/build/msvc_env.bat`). On a compile failure it prints the
MSVC diagnostics and returns the TU to `in_progress`. On pass it writes a fresh-eyes
**reviewer packet** to `reviews/<tu>.md` (produced code + dossier, including
DecFIGS dwarfdump hints when the TU has a matching source path). After a reviewer
sub-agent judges it, `work review <tu> --verdict pass|fail` records the verdict —
a pass marks the TU `done`. The reviewer protocol is the `reconstruct-tu` skill's review
policy and the `review-tu` skill (routing: [`../AGENTS.md`](../AGENTS.md)).

Prereq for non-trivial TUs: check out the EA submodules
(`git -C b5-decomp submodule update --init`) so EASTL/EABase headers resolve.

| File | Built by | What it is |
|------|----------|------------|
| `reviews/` | `work submit` | *Generated, git-ignored.* Per-TU reviewer packets. |
