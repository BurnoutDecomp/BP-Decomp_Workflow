# Burnout Paradise Decompilation Workflow

This repository is the orchestration workspace for reverse-engineering Burnout 5 /
Burnout Paradise. It is not the decompilation source tree itself. It holds the
analysis databases, reference material, work ledger, and automation that let agents
reconstruct the Xbox 360 build as compilable PC C++.

Recovered C++ lives in the [`b5-decomp`](https://github.com/BurnoutDecomp/b5-decomp) submodule. This repo answers:

- which functions exist in the X360 target build;
- which translation unit owns each function;
- what reference evidence is available for each unit;
- which units are todo, in progress, compiled, reviewed, blocked, or done;
- how to claim, reconstruct, verify, review, and coordinate work.

## Bugs and public roadmap

Report game bugs and crashes in [b5-decomp issues](https://github.com/BurnoutDecomp/b5-decomp/issues/new/choose).
Start with its [reporting guide](https://github.com/BurnoutDecomp/b5-decomp/blob/dev/CONTRIBUTING.md)
for build details, reproduction steps and screenshots. Its
[milestones](https://github.com/BurnoutDecomp/b5-decomp/milestones) track public outcomes;
the ledger here continues to track individual TUs and reconstruction claims.

Known workflow CLI, build-script, asset-converter, exporter and CI failures belong in
[this repository's tracker](https://github.com/BurnoutDecomp/BP-Decomp_Workflow/issues/new/choose).
If unsure, start in b5-decomp; maintainers can route the report without duplicate issues.

## Read First

For reconstruction work, read these in order:

1. [`AGENTS.md`](AGENTS.md) - the operating guide for every agent and maintainer.
2. [`STRATEGY.md`](STRATEGY.md) - the technical plan and rules of evidence.
3. [`progress/README.md`](progress/README.md) - the ledger and `work` CLI reference.

`CLAUDE.md` exists only as a redirect for Claude Code (it imports `AGENTS.md`). The canonical
instructions are shared in `AGENTS.md` and the skills under `.agents/skills/` so all agents
follow the same process.

## Why Several Builds Are Used

No single binary contains enough information. The workflow triangulates:

| Build or artifact | Role |
| --- | --- |
| `BURNOUT_X360_ARTIST.XEX` | Target/spine. Its symbols, pseudocode, asm, and xrefs define what is reconstructed. |
| `Burnout_External_PS3.ELF` | Symbol-rich PS3 corroboration for names and behavior. |
| `DecFIGS_Burnout_Internal_PS3.ELF` | DWARF source/file attribution plus declaration, type, enum, global, signature, and local-variable hints. |
| `BurnoutPR.exe` and `TUB_Burnout_PC_External.exe` | Stripped PC references, consulted selectively for platform-specific code paths. |
| `rwtypes_master.obj.i64` | Supplemental x64 RenderWare ABI corroboration; Paradise structure and behavior still come from ARTIST. |
| `references/LegacySrc/` | A real source-code slice used as the highest-fidelity template where it overlaps. |
| `references/Wiki/` | burnout.wiki-derived type tables. Use names/types/semantics, never offsets. |

The canonical identity is a normalized qualified function name, not an address.
Addresses are build-local and must not be treated as stable across binaries.

## Repository Layout

| Path | What it is |
| --- | --- |
| [`AGENTS.md`](AGENTS.md) | Tool-agnostic operating guide, always loaded: resume behavior, coordination setup, the source-of-truth ladder, the rules for every task, "don't" rules, and the routing table that names the skill to load before each kind of work. |
| [`.agents/skills/`](.agents/skills/README.md) | The skills: one procedure per kind of work (the TU loop, review, console evidence, bug triage, harness runs, landing, builds, partfiles, assets, the sweep, campaigns, maintenance). Codex and Antigravity read them natively; Claude Code after `work skills link`. |
| [`STRATEGY.md`](STRATEGY.md) | Design document for the workflow: target, build roles, identity model, TU model, stubs, verification, goals, and phase status. |
| [`BUILD.md`](BUILD.md) | The canonical build recipe: prerequisites, `build.config.toml`, `build doctor`, `build all`, run. |
| [`build.config.example.toml`](build.config.example.toml) | Machine-path template; copy to the gitignored `build.config.toml`. |
| [`IDA Files/`](IDA%20Files/) | IDA Pro databases and RenderWare library/PDB inputs. Some large `.i64` files are intentionally git-ignored and must be supplied locally. |
| [`.ida-exports/`](.ida-exports/) | Generated per-function JSON exports from IDA: names, prototypes, locals, pseudocode, asm, callers, and callees. Git-ignored. |
| [`.ghidra-exports/`](tools/ghidra/README.md) | Optional local X360 export cache for dossier hints when an IDA function export is missing. Git-ignored. |
| [`references/`](references/) | Non-disassembly evidence: LegacySrc source slice, DecFIGS DWARF artifacts, BPR module map, wiki index, and naming conventions. |
| [`tools/`](tools/) | Domain-organized IDA, build, asset, RenderWare, diagnostic, and `tools/work/` ledger/reconstruction tooling. |
| [`progress/`](progress/) | Shared ledger inputs and outputs: identity, TU index, dependencies, status mirror, goals, verification/review configs, and generated review packets. |
| [`b5-decomp/`](https://github.com/BurnoutDecomp/b5-decomp) | Submodule containing recovered C++, vendor libraries, RenderWare headers, and CMake project files. |
| [`build/`](build/) | Local build tree for `b5-decomp`; not source of truth. |
| [`.env.example`](.env.example) | Optional work-server configuration template. Copy to `.env` only if a maintainer gives you a worker id. |

Generated review packets under `progress/reviews/` and vendor Markdown under
`b5-decomp/vendor/` are artifacts/upstream documentation, not primary workflow docs.

## Evidence: how close to the console is it?

Every status in the ledger is something a person declared. Three static audits measure
the reconstruction against the console itself, with no judgement involved; CI runs them
and the dashboard at <https://decomp.adriwin.fr> draws its **Verified vs Console** panel
from their output. They are a ratchet, not byte-matching: a function they cannot fault is
"nothing these tools can name differs", never "identical".

| Tier | Tool | Runs | Compares | Output |
| --- | --- | --- | --- | --- |
| Glue audit | [`tools/re/funcaudit.py`](tools/re/funcaudit.py) | every b5-decomp commit | each reconstructed body vs the console's pseudocode: missing bodies, switch case ids, event posts, named callees, asserts; log strings and uncited data as context | `progress/funcaudit.json` |
| Stub inventory | [`tools/re/stubaudit.py`](tools/re/stubaudit.py) | every b5-decomp commit | every body that is still a stand-in, tiered, with the reconstructed callers that reach it today | `progress/stubs.json` |
| Instruction shape | [`tools/re/asmaudit.py`](tools/re/asmaudit.py) | every published build | each function of the **built exe** vs the console's machine code: named callees, conditional-branch count, integer and float constants; tiers A same shape / B close / C diverges / T trivial; `[FLAG PC ...]` markers counted, never discounted | `progress/asmaudit.json` |

What they cannot see: argument order, field offsets, the arithmetic between two
constants, a `<` that should be `<=`, anything the console does through a vtable.
[`tools/re/asmmatch.py`](tools/re/asmmatch.py) is the exact tier for the functions that
can take it: PowerPC instruction streams diffed decomp.me-style (`--decfigs` against the
PS3 rendering; `--compile` with the Xbox 360 SDK, `$XEDK`).

For agents the same evidence is one command away: `work audit <tu>` (also printed by
`work show <tu>`), `python tools/re/asmaudit.py --func NAME --asm` for one function's
two instruction streams. The rules for acting on it are in [`AGENTS.md`](AGENTS.md),
verification rung 2c.

## Prerequisites

These are the prerequisites for ledger/reconstruction work. **To build the
playable exe and convert the game data, follow [BUILD.md](BUILD.md)** (one
config file, `build doctor`, `build all`).

Required for normal ledger work:

- Python 3
- Git
- PowerShell on Windows
- initialized submodules under `b5-decomp/vendor/`

Required for the compile gate:

- Visual Studio 2022 (any edition) — MSVC is auto-located by
  `tools/build/msvc_env.bat` (default install paths, then `vswhere`); set the
  `VCVARS64` environment variable only if VS lives somewhere non-standard.
  Flags and include dirs come from the canonical `tools/build/msvc_flags.txt` +
  `tools/build/msvc_includes.txt` (the same set the shipping exe build uses).

If no MSVC is found, `work submit` reports a skipped compile gate and continues;
that is useful for bookkeeping but does not catch compiler errors.

Required only for regenerating analysis exports or generating new skeletons from IDA:

- IDA Pro with Hex-Rays (`idat.exe`)
- The relevant `.i64` databases under `IDA Files/`
- Generated `.ida-exports/` for the target databases. If they are missing or stale,
  run the IDA export script before doing reconstruction work:

  ```powershell
  tools/export_db.ps1
  ```

Large or licensed local inputs are intentionally not all committed. At minimum, local
work that regenerates exports may need the git-ignored PS3/PC IDBs and the LegacySrc
source tree documented in the reference READMEs.

## Fresh Clone / Resume

For a new local workspace:

1. Clone this repository without submodules:

   ```powershell
   git clone --no-recurse-submodules https://github.com/BurnoutDecomp/BP-Decomp_Workflow
   cd BP-Decomp_Workflow
   ```

2. Supply the local inputs described in [BUILD.md](BUILD.md) and the reference READMEs.

3. Bootstrap the workspace:

   ```powershell
   work bootstrap
   ```

4. Generate the IDA export cache:

   ```powershell
   tools/export_db.ps1
   ```

5. To produce a playable build (exe + converted game data), continue with
   [BUILD.md](BUILD.md): copy `build.config.example.toml` to `build.config.toml`,
   then `build doctor` and `build all`.

After that, open an AI coding agent such as Codex or Claude Code in the repository and
give it a normal work instruction, for example:

```text
Continue with the next 5 [or any number you want]
```

The agent will read `AGENTS.md`, claim the next ready translation units, reconstruct the
code under `b5-decomp/src/<mirrored path>`, run the compile/parity gates, and record the
review verdicts.

Server coordination is optional. If you want your claims and completed work to be sent
to the shared work server, ask a maintainer for a worker id, then copy `.env.example` to
`.env` and set `WORK_AGENT`. Without that token setup, the workflow still works locally.

## Core Work Loop

```powershell
work status                         # ledger counts and active goal
work next -n 5                      # preview ready work; reserves nothing
work claim [-n N]                   # claim next ready TU(s)
work claim <tu> [<tu> ...]          # claim specific TU(s)
work show <tu> --full [--asm]       # reconstruction dossier
work stubs <tu> --list              # unresolved callees and owning headers
work submit <tu> [--files path ...] # compile gate, parity, reviewer packet
work parity <tu>                    # standalone deterministic parity check
work review <tu> --verdict pass     # mark done after review/self-check
work review <tu> --verdict fail     # return to in_progress with notes
work block <tu> "reason"            # stop it being reclaimed
work reset-tu <tu>                  # delete produced files and return TU/functions to todo locally and server-side
```

The compile gate is per translation unit (`cl /c`, no link). The target is semantic
parity with the X360 build expressed as source-like PC C++, not byte matching.

## Byte Matching Setup (optional second track)

Byte matching compiles b5-decomp's `x360` branch with the Xbox 360 XDK's own PowerPC
compiler and compares it against ARTIST function by function. It needs a one-time setup
on Windows. Agents get the full procedure from the `x360-toolchain` and `byte-match`
skills; this is the short version for people.

1. **Get the XDK setup yourself**: `XDKSetupXenon6534.4.exe` (Xbox 360 SDK 2.0.6534.4).
   It is Microsoft's: never commit it, copy it into either repository or upload it.

2. **Extract it; don't install it.** On a machine without Visual Studio 2008/2010 the
   installer only puts down the tools: no `bin/win32/cl.exe`, no `link.exe`, no
   `include/`, no `lib/`. It also sets a machine-wide `XEDK` variable pointing at that
   incomplete folder. The setup is a self-extractor around one CAB holding the whole
   `XDK/` tree, so extract it with [7-Zip](https://www.7-zip.org/) into a new, empty
   folder outside both repositories:

   ```powershell
   7z x -tcab XDKSetupXenon6534.4.exe -oC:\xdk6534
   ```

   `C:\xdk6534\XDK` then holds `bin/win32/cl.exe`, `link.exe`, `include/xbox` and
   `lib/xbox`.

3. **Point the tools at it** in `build.config.toml` (or set `BRN_XDK`):

   ```toml
   [x360]
   xdk = "C:/xdk6534/XDK"
   ```

   If you ran the installer earlier, this setting takes precedence over its `XEDK`.

4. **Create the native worktree** beside `b5-decomp` (initialise only these three
   submodules, never `--recursive`):

   ```powershell
   git -C b5-decomp fetch origin x360
   git -C b5-decomp worktree add ../b5-x360 x360
   git -C b5-x360 submodule update --init vendor/EABase vendor/EASTL vendor/EAThread
   ```

5. **Check it**: `work match setup` reports the XDK, worktree, ARTIST image and universe,
   and names whatever is still missing.

Then ask your agent to byte-match (it loads the `byte-match` skill), or see
[`progress/bytematch/`](progress/bytematch/) for the current state.

## Tool Inventory

The authoritative inventory of repo tools is [`tools/README.md`](tools/README.md).
At a glance:

| Tool area | Entry points |
| --- | --- |
| Day-to-day ledger work | `work bootstrap`, `work status`, `work next`, `work claim`, `work show`, `work submit`, `work parity`, `work review`, `work block`, `work reset-tu` |
| Goal scoping and traces | `work goal ...`, `work goal import-trace`, `tools/work/trace_import.py` |
| IDA export pipeline | `tools/export_db.ps1`, `tools/ida/export_all.py`, `tools/ida/export_lineinfo.py`, `tools/ida/decompile.py` |
| Derived ledger builders | `tools/work/build_identity.py`, `tools/work/build_tu_index.py`, `tools/work/build_type_deps.py`, `work seed --deps` |
| Reconstruction helpers | `tools/work/dossier.py`, `tools/work/gen_stubs.py`, `tools/work/gen_skeleton.py`, `tools/work/auto_draft.py` |
| Verification/review | `tools/work/verify.py`, `tools/work/parity.py`, `progress/review.config.json` (gate compile paths live in the canonical build config since `983df68`) |
| Reference and maintenance | `tools/work/wiki_index.py`, `tools/work/check_vendor_lib.py`, `tools/work/reconcile_from_files.py`, `tools/work/find_local_redefs.py`, `tools/renderware/generate_headers.py` |
| Optional server coordination | `work sync`, `work server-sync`, `work server-update`, `work resolve-class-homes`, `work server-reset`, `work worker-add`, `work worker-list`, `work worker-revoke` |

## Goals And Execution Traces

By default `work next` ranks the whole program leaf-first. A goal scopes the queue to a
membership set, either hand-authored globs or an execution-derived Xenia trace:

```powershell
work goal
work goal show boot-trace
work goal set boot-trace
work goal clear
work goal import-trace <name> [--trace-dir .trace/funcdata]
```

Goals live in [`progress/goals.json`](progress/goals.json). The full schema and Xenia
trace procedure are documented in [`references/GOAL_SCOPING.md`](references/GOAL_SCOPING.md).

## Optional Coordination Server

The default mode is local: the ledger and git are the only state. If a maintainer gives
you a server URL and worker id, copy `.env.example` to `.env` and set:

```text
WORK_SERVER=https://...
WORK_AGENT=<server-issued-worker-id>
WORK_LEASE_SECONDS=7200
```

With a server configured, `work claim` is atomic across agents and live claims live on
the server. Durable states tied to committed code (`done`, `blocked`) still sync through
`progress/status.json`.

### Resilience to an unreachable server

A configured server that is *down* does not break the work loop — the CLI degrades
gracefully and self-heals on reconnect, so agents never have to manage outages.

- **Connection failure vs. rejection.** A server that *can't be reached* is treated as a
  recoverable outage; a server that *answers with an error* (HTTP) is a real decision.
  Only a genuine **auth rejection** (missing/invalid `WORK_AGENT`) still stops a command —
  that's a config error, not an outage.
- **Degrade locally.** While the server is unreachable, reads (`work next`, `work status`)
  fall back to the local leaf-first ranking and counts; writes (`work claim`,
  `work submit` → compiled, `work review`, `work block`/`unblock`) apply to the local
  ledger and are recorded in an **offline outbox** (a `pending_op` table in the git-ignored
  ledger cache).
- **Self-heal on reconnect.** The outbox **replays automatically** before the next
  server-mode command, or on demand with `work sync`. `work status` shows the queued-op
  count and whether it is reporting the server or the local ledger.
- **Nothing finished is ever lost.** `done`/`blocked` are durable in git
  (`progress/status.json`), so even after a long outage they reconcile into the server via
  `work server-sync`. Only the *ephemeral* claim layer can drift offline (a lease may lapse
  on the server, or an offline claim may collide with another agent). Such conflicts are
  **reported** during sync — never silently dropped, never overwriting local state.

```powershell
work sync                                 # flush queued offline ops (auto-runs otherwise)
```

Maintainer commands:

```powershell
work server-sync [--branch <branch>]      # tell the server to pull + re-import (preserves live claims/events)
work server-update [--reconcile] [--no-push]
                                          # one-shot: refresh class homes (+status), push, re-import on the server
work resolve-class-homes [--apply]        # map class TUs to their real committed home files (progress/class_homes.json)
work reconcile-from-files [--apply] [--allow-demote]
                                          # derive from committed b5-decomp files + vendor coverage;
                                          # --allow-demote makes the current files/index authoritative
work server-reset [--to <ref>]            # local reset + server reseed
work worker-add "Name" [--admin]
work worker-list
work worker-revoke <worker-id>
```

### Automated status reconcile

Because every claim/submit/review is mirrored to the server, the committed
`progress/status.json` is a *derived* view of the server's durable state, not an
independent source. A GitHub Action keeps git in step with the server automatically, so
**the people doing the decompilation only ever push to `b5-decomp` — they need no write
access to this workflow repo and never hand-edit `status.json`.**

It runs **once per b5-decomp commit**. The notifier workflow
[`b5-decomp/.github/workflows/notify-workflow.yml`](b5-decomp/.github/workflows/notify-workflow.yml)
fires on every push to b5-decomp's `dev` branch and sends a `repository_dispatch` (carrying
the new commit SHA) to [`.github/workflows/reconcile-status.yml`](.github/workflows/reconcile-status.yml)
in this repo, which then:

1. regenerates `progress/status.json` from the server's `GET /export/status`. The server
   is the **only full authority**: a files-only reconcile can recover `done` (its file
   exists) but not `blocked` (a blocked TU leaves no file), so the durable set is pulled
   straight from the server;
2. advances the `b5-decomp` submodule pointer to the commit that triggered the run;
3. cross-checks the server's `done` set against the committed b5-decomp files with
   `reconcile_from_files.py` (non-blocking — it only emits a warning if the server marks a
   TU `done` whose committed file is missing or still a trap-stub/partial);
4. commits and pushes the regenerated `status.json` + bumped pointer under a bot identity.

**Setup (one-time):** the notifier needs a `WORKFLOW_DISPATCH_TOKEN` secret on the
b5-decomp repo — a token that can send `repository_dispatch` to
`BurnoutDecomp/BP-Decomp_Workflow`. For a fine-grained PAT, select the
`BurnoutDecomp` organization as its resource owner, grant access to
`BP-Decomp_Workflow`, and grant repository Contents write permission. A classic PAT
needs `repo` scope and any organization authorization required by GitHub. Without the
secret the notifier no-ops (so nothing breaks), but the automatic reconcile won't fire.
The reconcile Action also has a manual `workflow_dispatch` trigger (optionally pin a
specific `b5_sha`) for backfills.

You can refresh the committed mirror manually too:

```powershell
python tools/work/fetch_server_status.py            # rewrite status.json from the server
python tools/work/fetch_server_status.py --check    # report drift, write nothing (exit 1 if stale)
```

If commits reached `b5-decomp` without going through the server's normal claim/submit
flow, update the server so its dashboard reflects the committed state:

```powershell
work server-update                 # refresh class homes, push, re-import on the server
work server-update --reconcile     # also reconcile status.json from committed files (promote-only)
```

This is the supported path. There is **no event-reconstruction command**: the old
`server-reconcile-events` synthesised `review_pass` events from git history with
commit-date timestamps — fabricated activity — and has been removed. Per-contributor
credit on the dashboard is now derived purely from **Git attribution** (surviving-line
authorship of each TU's committed files):

- `class:` TUs carry no source path, so [`tools/work/resolve_class_homes.py`](tools/work/resolve_class_homes.py)
  maps each to its real committed home file and writes [`progress/class_homes.json`](progress/class_homes.json),
  which the server reads on import. `work server-update` refreshes it for you; run it
  standalone with `work resolve-class-homes [--apply]`.
- A class whose home cannot be identified unambiguously is **left unmapped** (shown as
  unattributed) rather than guessed — the map only ever points at a real file that
  contains the class.

Two operational notes:

- **The server is now a durable store for `blocked`.** `done` is always recoverable from
  the committed files, but a blocked TU's state and reason live only on the server — so
  back up its DB (`/var/lib/bp-work-server`). The bot-committed `status.json` doubles as a
  backup of the `done`/`blocked` set.
- **The Action pushes to the default branch.** If it is protected against direct pushes,
  point the Action at a side branch with an auto-PR instead of allowing the bot to push.

## Automated Helpers

These helpers are optional. They do not replace manual reconstruction:

```powershell
work auto --scan              # find fully mechanical TUs
work auto --run [-n N]        # draft/gate safe forwarder/thunk-only TUs
work reconcile-from-files [--apply] [--allow-demote]
                            # promote-only by default; --allow-demote makes the current
                            # files/index authoritative and permits removals
python tools/work/find_local_redefs.py [--summary]
python tools/work/wiki_index.py [--lookup <Type>]
python tools/work/check_vendor_lib.py <tu>
```

Vendor SDK TUs must be checked with `check_vendor_lib.py` before decompiling. `PRESENT`
means original buildable source exists and the TU can be blocked. Otherwise reconstruct
the body from ARTIST, or use a documented platform leaf where appropriate.

## Regeneration Pipeline

Most agents do not need to regenerate exports if `.ida-exports/` is already present
and current. On a fresh machine without that cache, or whenever IDA analysis changes,
run the IDA database export first:

```powershell
tools/export_db.ps1                          # generate .ida-exports/ from IDA Files/*.i64
tools/export_db.ps1 -DbName "BURNOUT_X360_ARTIST.XEX"
```

Then rebuild derived DecFIGS/ledger artifacts as needed:

```powershell
python tools/ida/build_source_tree.py
python tools/work/build_identity.py
python tools/work/build_tu_index.py
work seed --deps --reset
```

Use `tools/README.md` for the full script inventory and command details.
