---
name: byte-match
description: >-
  Byte-match ARTIST functions on the native Xbox 360 tree (b5-decomp branch `x360`, worktree
  `b5-x360/`): pick one with `work match next`, read the console's assembly, write C++ the XDK
  compiler turns into ARTIST's exact bytes, iterate with `work match diff NAME --compile`, check
  the object with `work match measure`, then push the source on `x360`, record it locally with
  `work match refresh --record` and push the records to main, where CI publishes the dashboard
  (progress/bytematch/). Covers the verdicts (exact, nonmatching, missing, sdk, unnamed, unpaired)
  and what "exact" proves, reading a diff (registers, scheduling, frame, callee, constant, size),
  stale records, the optional server cross-check (wine.py), the CI summary and dashboard. Load it before any byte-matching
  work: "match this function",
  "make X match", "byte-match progress", or touching progress/bytematch/. Not for the PC tree on
  dev (reconstruct-tu) or setting up the XDK and the worktree (x360-toolchain).
---

# Byte matching

Byte matching rebuilds the console executable exactly: C++ that the original toolchain, the
Xbox 360 XDK's PowerPC compiler, turns into the same bytes ARTIST ships. It runs on its own
tree, b5-decomp's `x360` branch, beside the PC reconstruction on `dev`, and its progress lives
in its own ledger. The authority is the same as everywhere: ARTIST's assembly.

Not for:
- reconstructing or fixing the PC tree (`dev`): [`reconstruct-tu`](../reconstruct-tu/SKILL.md),
  [`diagnose-parity-bug`](../diagnose-parity-bug/SKILL.md);
- installing or locating the XDK, creating the worktree, compile or link failures, keeping `x360`
  in step with `dev`: [`x360-toolchain`](../x360-toolchain/SKILL.md);
- deciding what the console does when the evidence disagrees: [`console-evidence`](../console-evidence/SKILL.md).

## The tree and the ledger

- **The native tree** is b5-decomp `x360`, checked out as the worktree `b5-x360/` beside
  `b5-decomp/` (the submodule stays on `dev`). The branch has its own `AGENTS.md`: ARTIST governs
  widths and layouts (32-bit, big-endian; never an x64 or Xbox One layout), `src/pc/` is an unbuilt
  reference, no host adapters or stubs stand in for console code.
- **The ledger** is `progress/bytematch/`:
  - `universe.json.gz` is every ARTIST function with its size, name, category (`game`, `sdk`,
    `unnamed`), area and ledger TU. It is the denominator, rebuilt by `work match universe`.
  - `objects/<source>.json` is one **record** per native source: the `x360` commit and source
    blob it was measured at, the toolchain fingerprint, and every function its object defines
    with its verdict. These are the trace of what is done and what is left.
  - `state.json` is the commit at which every record was last proved current, by
    `work match refresh --record` (or the optional server cross-check).
- **The summary** is `progress/bytematch.json` plus `progress/BYTEMATCH.md`, written by CI
  (`.github/workflows/bytematch.yml`) after every push to `x360` and every push of records (with
  the records it adopted, on a server cross-check run). The work server imports it on the
  same sync as everything else and draws the dashboard's Byte matching panel and X360 treemap.
  Format details: [references/ledger.md](references/ledger.md).

## Who measures

- **You measure, locally, with the XDK (the default).** After your `x360` push,
  `work match refresh --record` recompiles every object whose inputs changed at the pushed head,
  writes their records and advances `state.json`; commit only those ledger paths and push `main`
  (step 8). It refuses a dirty or unpushed tree, so a record always names a commit everyone can
  fetch. It also re-measures every record from cached objects when the measuring code changes
  (`tools/bytematch/`, the ARTIST name pack, `progress/source_aliases.json`), so run it after
  such a change too. One recorder at a time per ledger: in a campaign the conductor records.
- **CI publishes at once.** Every `x360` push makes the Byte-match summary workflow join the
  committed records with the new head and refresh the dashboard within minutes, marking each
  record whose source changed since it was measured as stale; pushing records to `main` publishes
  again (`bytematch-publish.yml`). Neither waits for a compiler.
- **The work server's measurement is an optional cross-check.** It compiles with the XDK's own
  compiler under Wine in a sandboxed container (`tools/bytematch/wine.py`) and its records are the
  ones Windows writes (same flags fingerprint, names decoded by the XDK's own runtime). It runs
  only on the nightly schedule or a manual run (Actions, "Byte-match summary", Run workflow,
  `measure: true`); CI then adopts the records whose result changed, as `bp-reconcile-bot`. An
  older measurement never replaces a record measured at a later commit, and a run refuses to
  publish if main's byte-match inputs changed while it measured.
- **What the server will not do.** It never runs code from the native tree, so it reads
  `build_x360.py`'s `FLAGS`, `INCLUDES` and per-folder `PATH_FLAGS` without importing it and measures nothing while a flag
  falls outside its compile-only allow-list (`SAFE_FLAG` in `wine.py`). An include generated from
  ARTIST under `build/x360/generated/` needs its generator in `wine.py` (`generated_includes`), or
  the server records its sources as failing to compile.

## What a verdict means

| Verdict | Meaning |
|---|---|
| `exact` | Same length; every instruction word identical outside the fields our object's relocations fill in at link time; every call relocation names the function ARTIST calls there (when ARTIST names it); every literal-pool constant (`__real@...`, `__xmm@...`) holds the same value at the address ARTIST loads it from; every pooled (`??_C@...`) or unpooled `/GF-` (`$SG<N>`) string literal (an assert's file and message, a format) holds the same bytes, terminator included, at the address ARTIST loads; every function address the code loads as data (a callback, a job entry) names the function ARTIST loads there (when ARTIST names it and the address is not a recorded linker fold). |
| `nonmatching` | A body compiles and pairs by name, but differs. `score` is the fuzzy instruction match (0-100), address-shaped fields abstracted on both sides. Only `exact` scores 100. |
| `missing` | A named game function no object of the native tree defines. |
| `sdk` | Byte-identical to code the XDK provides: a function of its `lib/xbox` libraries, one of the CRT's register save/restore entry points (`__savegprlr_N`, `__restfpr_N`, ...), or a XEX import stub the linker emits for a kernel, XAM or network import. Linked, never written. |
| `unnamed` | Not yet named in the ledger: nothing can pair with it until it is. |
| `unpaired` | (records only) a function our object defines with no ARTIST function of that name: inlined on the console, a helper of ours, or a name that differs. Not progress either way. |

What `exact` does **not** check: data relocations other than literal pools, function addresses,
pooled `??_C@` strings and unpooled `/GF-` `$SG<N>` strings are masked (a store to the wrong global matches if
the instruction is the same, as does a reference into the middle of a `??_C@` literal), and a
call to an ARTIST function with no name, or a function address loaded where ARTIST's target is
unnamed or a recorded fold, is counted as unverified, not wrong. Read the
`calls_unverified` and `data_unchecked` counts in the record before calling a function finished.

## The loop

1. `work match setup`: XDK, tree, ARTIST image and universe must all say `ok`. Anything
   `MISSING` belongs to [`x360-toolchain`](../x360-toolchain/SKILL.md).
2. Bring the tree up to date: `git -C b5-x360 pull --ff-only`, then `work match refresh`. It
   recompiles only the objects whose inputs changed and shows where the ledger stands.
3. Pick work. `work match next` lists the nonmatching functions closest to exact;
   `work match next --missing` the smallest functions with no body; `--area` narrows either.
   `work match show NAME` prints a function's ledger row and the record that holds it. Finish an
   object at a time where you can: one record, one landing.
4. **Start every function with `work match dossier NAME --compile`** (the maintainer's rule).
   - What you get, in one call of a few seconds:
     - ARTIST's row and the owning unity TU;
     - DWARF's signature, allowed locals and call list;
     - decoded constants and asserts with their addresses;
     - our body and the annotated diff with automated diagnoses.
   - Why first: it replaces most separate reads, is faster and cheaper, and puts the evidence in
     front of you before you edit.
   - Read further only for what it does not answer.
   - **Several functions of one source: one call.** `work match dossier A B C --source S --compile
     --out DIR [--measure] [--cache-dir PRIVATE]` compiles the source once, loads the image once,
     writes `DIR/<address>.md` per function and prints one line each (address, verdict, score,
     name); `--measure` adds the object's exact gains and losses against the committed record.
     A parallel worker passes its own `--cache-dir` so it never touches the shared compile cache.
     Open only the dossiers worth working on: the summary lines keep the rest out of your context.
   Then read the console. The assembly is authoritative: `.ida-exports/BURNOUT_X360_ARTIST.XEX/0x<addr>.json`
   (a local input), or `python tools/re/ppcdis.py <addr>` when the export has a hole. Pseudocode
   is a hint; signatures and calling conventions come from the asm ([`console-evidence`](../console-evidence/SKILL.md)).
5. Find the source. A measured function's record names its file. A missing one goes where its
   ledger TU lives on the branch (`work match show` prints the TU; search `b5-x360/src` for the
   class). Follow the branch's layout; never add a file under `src/pc/`.
6. Iterate: `work match diff NAME --compile` recompiles that one source and prints our
   instructions beside ARTIST's (`~` changed, `-` only ours, `+` only ARTIST, with call targets
   named on both sides). Before adjusting code generation, check the original declaration,
   type widths and signedness, layout, signatures and available helpers. Fix the owning type
   or helper and check its consumers. [references/reading-diffs.md](references/reading-diffs.md)
   describes how to investigate different instruction changes.
7. Check the object: `work match measure <source> --compile` lists every function the object
   defines. No function that was `exact` may regress; a shared header edit can move other objects,
   so compile its dependents too (`refresh` after the push re-measures them all).
8. Land: commit the source on `x360` and push it (`git -C b5-x360 push origin x360`; the
   [`land-change`](../land-change/SKILL.md) rules apply with `x360` in place of `dev`). Batch:
   push a set of verified functions, not one push per function. Then record it:
   1. `work match record --pull --stage`. Its steps:
      - it pulls the tree to the pushed head;
      - it rebuilds the universe when `progress/source_aliases.json` changed;
      - it runs `refresh --record`, which refuses a dirty or unpushed tree;
      - it compares the exact functions with HEAD's records.

      It stops at the first failing step. A function that left `exact` is a regression to fix
      before you publish: the command lists it, exits 3 and stages nothing. Otherwise it stages
      the ledger paths the recording changed, including new and deleted records.
   2. Commit the staged ledger paths in the parent (`git commit -F <msgfile>`, the `work trailer`
      lines last) and push `main`. CI publishes the summary and the dashboard within minutes.
      `work match record --pull --push` does steps 1 and 2 in one command from the recorder's own
      checkout: `--commit` writes the message from the head and the totals, ending it with the
      `work trailer` lines, and `--push` rebases onto `origin/main` and pushes.

   `--allow-loss` records even though exact functions were lost, and lists every one in the
   commit message. It is only for a change to the measuring code that makes a check stricter.
   Never use it to publish a source regression.
   3. The link. Exact objects do not prove the image links: an unresolved or duplicate symbol
      only shows when every object is linked. `work match record --push` therefore builds the XEX
      at the recorded head right after it pushes (`work match xex`, about 7 minutes; `--no-xex`
      skips it), and exits 4 when the image does not link and verify. Read the report it prints
      and `build/x360/xex/<date>_<head12>/diagnostics.json`: a link failure is a source bug on
      `x360` to fix like a regression. `build/x360/xex/latest/` is always the newest verified
      image, the one the maintainer tries. Never launch it.

## Rules

- **The bytes come from C++.** Assembly (`__asm`, `__emit`) is allowed only where it is the only
  way (maintainer, 2026-12-25): ARTIST shows that the original wrote it, by instructions the XDK
  compiler never makes from C++ and has no intrinsic for, or by registers saved by hand around
  them. A function that is only hard to match (registers, scheduling, operand order) is not such a
  case. A comment above the block names the ARTIST address and what shows it. Any function that
  holds an `__asm` block compiles without optimisation; `__emit` keeps it optimised. Never use a
  code array for a function, and never change `tools/bytematch/compare.py` to turn a mismatch
  exact: a comparator fix needs a failing unit test in `tools/bytematch/test_bytematch.py` first.
- **Source fidelity and byte matching are both required.** Recover the supported declaration,
  semantics and abstraction before tuning the generated instructions. Use existing methods, types
  and SDK APIs when the evidence supports them: call the helper already on `x360` (or its `dev`
  counterpart, carried over faithfully) rather than writing a second one, and call the XDK API
  where ARTIST calls it. Code ARTIST links from the XDK is `sdk`: link it, never rewrite it. For a
  shared type change, compile the full include closure with the XDK, check affected
  offsets/size/alignment and compare all previously exact functions in those objects.
- **Justify unusual constructs.** A low-level cast, explicit alignment or padding, compiler
  directive, temporary or control-flow shape needs a brief source comment or commit note naming
  the ARTIST address or other declaration/SDK evidence and the requirement it satisfies. An
  instruction difference alone cannot justify `volatile`, a duplicate helper or a type pun.
  If a supported source form and an existing exact match conflict, record the evidence, attempted
  source and remaining byte difference. Keep the verified baseline until a supported replacement
  passes both checks. A `FAKEMATCH` comment records a conflict and grants no exception.
- **Verify natively, never at runtime.** The proof is an XDK compile plus the byte comparison
  (`work match diff|measure`). Never launch the game, run a harness case or build the PC exe to
  check native work.
- **Keep recorded assertion locations behind the matching option.** Use
  `CGS_ASSERT_AT(condition, message, file, line)` or `CGS_ASSERT_STREAM_AT(...)`, and for an
  always-failing assertion `CGS_FAIL_AT(message, file, line)` / `CGS_FAIL_STREAM_AT(...)` (or
  `CGS_FAIL` / `CGS_FAIL_STREAM`). These expand to the original's plain `if (!(cond)) { ... }` and
  bare `{ ... }` block: never wrap an assertion in `do { } while (0)`, which the XDK inliner treats
  as a loop, and never use the retired `CGS_ASSERT_MESSAGE_AT` / `CGS_ASSERT_STREAM_MESSAGE_AT`
  wrappers. Pass `CGS_ASSERT_LOCATION(file, line)` to a manual `FireAssert` sequence, or use
  `CGS_JOB_ASSERT_LOG` for worker assertions that call `PrintStringed`.
  Define each repeated historical path once in its source file and keep its original spelling,
  including slashes and case. Record the original line at each assertion site. Keep ordinary
  assertions on `CGS_ASSERT` or `CGS_ASSERT_STREAM`, and keep `#line` out of assertion
  locations. `work match` and Wine enable `CGS_MATCH_ASSERT_LOCATIONS=1`. Normal builds
  use the compiler's `__FILE__` and `__LINE__`. When sharing call sites with the PC tree,
  carry the header macros with them and leave the flag disabled. Check linked filename
  strings as well as the instruction comparison when migrating locations.
- **Never invent.** Constants come from the image (`python tools/re/x360rd.py <addr> <n>`), cited
  by address, never tuned until the diff goes quiet. A literal-pool mismatch in the diff means the
  constant is wrong, not the scheduling.
- **One authority.** ARTIST decides native behavior and layout, with declaration evidence from
  `console-evidence`. Report a semantic bug found while matching for `dev` using
  [`diagnose-parity-bug`](../diagnose-parity-bug/SKILL.md).
- **The ledger describes commits.** Records name a pushed `x360` commit; `--record` refuses
  anything else, the server measures nothing else, and nobody works around either.
- **The server compiles whatever tree it is asked to, so its sandbox stays closed.** Never make `wine.py` import or
  run anything from the native tree, and never add to its allow-list a flag that loads code or
  writes files (`/B1`, `/B2`, a response file, an output path).

## Never

- Never commit `progress/bytematch.json` or `progress/BYTEMATCH.md`: CI owns them, and the
  pre-commit hook refuses them.
- Never hand-edit a record, `state.json` or the universe. Records come from
  `work match measure|refresh --record` or the server cross-check; the universe from `work match universe`.
- Never commit XDK files, objects, listings, logs or image bytes; they are local inputs and stay
  under `b5-x360/build/` or outside the repositories.
- Never merge `x360` into `dev` or `main`, and never merge `dev` into `x360`, without the
  maintainer asking for it ([`x360-toolchain`](../x360-toolchain/SKILL.md) explains why).
- Never use the PC build (`build exe`, `tools/build/`) or its compile gate for native code.

## Choosing models for a byte-matching campaign

For an authorized campaign, use [Models and effort](../campaign-conductor/references/launch-and-recovery.md#models-and-effort)
to choose a starting point for each lane.

- **Inventory and triage.** Script repeatable checks. Use a low-cost model for bounded reads.
  Escalate when attribution depends on ambiguous symbols or overloaded names.
- **Routine matching.** Give most independent functions to a coding model that has passed
  similar reviews at moderate effort. Try cheaper settings on single-file candidates using
  the strict loop below. Watch for early stops and extra review corrections.
- **Difficult matches.** After checking declarations and helpers, try more effort for register
  allocation, scheduling or inlining. If attempts stall, give a stronger model the dossier,
  remaining diff and failed hypotheses. Moderate effort may suffice on the stronger model.
- **Shared types, ABI changes and independent review.** Start with a stronger reviewer or
  implementer when a wrong layout could affect many consumers or masked relocations could
  hide an error even in an exact match.

When comparing settings, rotate them across similarly difficult batches with the same gates.
Count newly exact functions and bytes that survive review and integration, counting duplicate
providers only once. Include zero-gain rounds, retries and review time. Track regressions and
fidelity corrections separately. Compare time and quota per accepted result. If estimating
credit cost, include cached input from repeated assembly and tool output. Keep dated results
in the campaign notes so the next round can revisit the choice.

**Starting point as of 2026-12-22** (a proposal to test, not a verdict; recheck it when a model is released):

| Work | Setting |
|---|---|
| Matching lanes | Opus 5.6, half at low and half at medium effort on similar targets |
| Hard work (a cross-unit regression, missing bodies, shared layouts) | Opus 5.6 medium |
| Independent reviewers | Opus 5.6 high |
| Simple, scriptable work (names, reorders, identity checks) | Sonnet 5.6 medium |

- **Why.** On the Artificial Analysis Intelligence Index, Opus 5.6 low scores above Opus 5.5 max at about half
  the cost per task of the Opus 5.5 medium that the 2026-12-20 lanes ran on. Medium scores about the same
  as low for roughly 12% more. Sonnet 5.6 high costs as much as Opus 5.6 low and scores lower.
- **What it leaves open.** That index does not measure byte matching or subscription quota, nor whether a
  low-effort agent finishes a long assignment. On 2026-12-08, Codex at low effort and Haiku quit within
  minutes.
- **Baseline to beat.** Seven Opus 5.5 medium lanes on 2026-12-20: 86 exact functions confirmed by review, about
  39,000 reported lane tokens each (60,000 with the review) and 8.5 per lane-hour.
- **Decision.** Make medium the default if low-effort lanes stop early, need more review corrections or do
  not beat medium per token. Otherwise use low. Then replace this block with the result.

## Guardrails and small-model workflow

Mechanical checks enforce source fidelity before code is committed or pushed, allowing smaller
models to work safely on bounded `.cpp`-only slices:

- **Fidelity lint (`work match lint`)**:
  - **What it flags:** inline asm without a comment above it naming its ARTIST address, codegen `#pragma`s, IDA placeholder
    identifiers, retired or `__FILE__` assert forms, lone backslashes in path strings, uncited
    float constants, and locals or bare scopes that DecFIGS DWARF does not declare (D20), in
    member and free functions alike, every declarator of a statement included. It checks the
    DWARF entry of the overload whose parameters match the definition; an overload DWARF does not
    list is unverifiable, never checked against another overload's names.
    - It flags an added `#include "member.cpp"` whose member another linked source already
      compiles (the XEX link would fail on duplicate symbols; sources in
      `b5-x360/tools/x360/xex_link_exclusions.json` do not count).
    - It flags a removed call to a helper DWARF lists among the function's calls (R1: call it,
      never hand-expand it), unless the body now calls a helper whose own DWARF entry makes it.
    - Where the local ARTIST image is available, it also flags a cited constant address that does
      not hold the literal (a cited load site counts when its `lfs`/`lfd` reads the value).
    - With the image available, it flags a removed assert whose line ARTIST's function still
      asserts at (R6).
    - Its last line, `BYTEMATCH LINT evidence:`, says how each of these evidence-backed checks
      ended: checked, unverifiable (a citation the image cannot resolve, a function DWARF does
      not list) or skipped (no image, no DWARF dumps). A pass with checks skipped proves less
      than it looks.
  - **Strict profile:** with `--profile strict`, or a `<tree>/.lane-profile` file holding
    `strict`, it also bans all inlining directives, `volatile`, casts/`goto`/`friend`,
    `FAKEMATCH`, header edits, new headers, and paths outside `<tree>/.lane-scope`.
  - **Evidence comment:** the whole comment block directly above the line counts, not only its
    nearest lines.
  - **Moved lines:** a line the same change removes elsewhere was moved (a body moved into its
    header, a reordered block), so its content is not re-linted.
  - **From the pre-commit hook** (`tools/githooks/pre-commit`, on staged `x360` commits):
    - It **blocks** a strict lane.
    - It only **warns** a standard lane until the maintainer turns enforcement on, either
      `git -C b5-x360 config bytematch.lintEnforce true` for every checkout of the native
      repository, or `BP_BYTEMATCH_LINT=enforce` for one shell. Every lane worktree runs the main
      checkout's hooks, so enforcement starts only between lane rounds, once the lint is quiet on
      their recent landed work.
    - A warning is a review item: fix it or cite the evidence; do not ignore it.
    - Override for one deliberate maintainer commit: `BP_ALLOW_BYTEMATCH_LINT=1`.
- **Regression and symbol gate (`work match check`)**: compiles changed sources, header
  dependents and owning unity TUs, blocks any exact regression, any vanished `(no longer defined)`
  exact address with no surviving holder, and any new `sdk`-category reimplementation; flags
  unverified/unchecked growth (`--strict-verify` fails on it).
  - **Shared SDK copies are not reimplementations** (maintainer decision 2026-12-17): an exact
    copy of an `sdk` function that at least `SHARED_SDK_MIN_HOLDERS` (10) committed records
    already hold exact is the compiler emitting an SDK header inline out of line (the vector
    constructor iterator, `VecFloat::VecFloat`), so the gate reports it as `SDK SHARED` and
    passes. So does another overload of such a header inline that the measurer pairs to the
    address by name only (its decorated symbol differs from every exact holder's). A rarely held
    `sdk` definition, or a non-exact one with the holders' own symbol, still blocks.
  - **An overload swap is a move, not a regression**: when an object stops defining the decorated
    symbol its record held exact and the measurer pairs another overload of the same name to that
    address, the gate reports `MOVED` (with `other_overload`) if another object still holds the
    address exact. It stays a regression when the old symbol is still defined in the object, when
    no other object holds the address, or when the same symbol merely stopped matching.
- **Single-call dossier (`work match dossier NAME [--compile] [--micro-brief]`)**: assembles
  ARTIST metadata, owning unity TU, current C++ body, DecFIGS DWARF locals/calls/linkage,
  decoded `.rdata`/`.data` constants, decoded `FireAssert` sites, optional PS3 line order, and
  automated diff diagnostics (`work match diff --diagnose`).
- **Bounded small-model loop (`work match next --tier small|assert-only`, `work match try NAME`)**:
  - **Candidates:** non-VMX, high-score, `.cpp`-only functions.
  - **Iteration:** inside a single-file edit radius, with strict lint and hard attempt /
    lint-failure limits.
  - **Auto-revert on exhaustion:** it restores the file **byte for byte** to the session's revert
    point, never simply to HEAD:
    - `try NAME --begin`, run before editing, snapshots the file as it is.
    - Otherwise a file equal to HEAD is its own revert point.
    - A file still holding an earlier exact function's uncommitted edit reverts to that accepted
      snapshot, valid while HEAD has not moved under it.
    - A file with edits of unknown origin is refused, unchanged.
  - **Escalation and export:** structured escalation (`--escalate`) and optional patch export
    (`--save-patch`), so workers never run raw `git push` or `rebase`.
  - **Before merging a batch:** run `work match review-packet` to hand the diffs and DWARF ground
    truth to a strong-model fidelity reviewer.

## Tools

| Tool | Use |
|---|---|
| `work match setup` | XDK, worktree, ARTIST image, universe: what is missing |
| `work match next [-n N] [--missing] [--area A] [--tier small\|assert-only]` | the next functions worth matching (optionally filtered for small models or assert-only fixes) |
| `work match show NAME` | a function's verdict, record, commit and details (`calls_wrong`, `data_wrong`) |
| `work match diff NAME [--source S] [--compile] [--diagnose]` | our instructions beside ARTIST's, optionally with automated pattern diagnostics |
| `work match dossier NAME [--source S] [--compile] [--micro-brief]` | pre-assembled brief: DWARF locals/calls, decoded constants/asserts, unity TU, annotated diff |
| `work match dossier A B ... --source S --compile --out DIR [--measure] [--cache-dir D]` | the same for many functions of one source: one compile, one `.md` each, one summary line each, optional gains/losses against the record, optional private cache |
| `work match lint [--staged \| --diff [BASE] \| --files ...] [--profile standard\|strict]` | mechanical fidelity, DWARF-local (D20), directive, assert and `.lane-scope` linter |
| `work match check [SRC...] [--header H] [--changed] [--lint] [--strict-verify]` | regression, unity/header dependent, global symbol-survival and SDK-reimplementation gate |
| `work match try NAME [--begin] [--max-attempts 5] [--escalate REASON] [--save-patch DIR]` | bounded small-model iteration loop with single-file edit radius, strict lint and byte-exact auto-revert (`--begin` before editing sets the revert point) |
| `work match review-packet [--base REV] [--head REV] [--out FILE]` | pre-merge fidelity review packet pairing diffs with lint results and DWARF locals/calls |
| `work match compile SRC... / --all` | compile into the local object cache (`b5-x360/build/x360/bytematch/`) |
| `work match measure SRC... [--compile] [--record]` | every function of those objects against ARTIST |
| `work match refresh [--record]` | recompile and re-measure whatever changed; with `--record`, write the ledger |
| `work match record [--pull] [--stage \| --commit \| --push] [--allow-loss]` | the recorder's step: `refresh --record` at the pushed head, the exact-count comparison with HEAD (exit 3 on a lost function), the ledger paths staged, committed with the totals and trailer, pushed |
| `work match status` | the summary of the committed records, locally |
| `work match gaps [-n N]` | audit bytes outside catalogued function ranges in the mapped ARTIST text span |
| `work match xex [--head REV] [--force]` | link and verify the native XEX at the recorded head, once per head (`record --push` runs it) |
| `tools/bytematch/` | the implementation: `coff.py`, `artist.py`, `compare.py`, `sdk.py`, `ledger.py`, `dwarf.py`, `lint.py`, `check.py`, `dossier.py`, `worker.py`, `bytematch.py` |
| `tools/bytematch/wine.py` | the server's measurer (in the `tools/bytematch/docker` image); `export-xdk` and `export-image` make its inputs |
| `tools/bytematch/remote.py` | CI's side: ask the server to measure a commit, check and adopt its records |
| `python tools/re/ppcdis.py <addr>` | ARTIST disassembly straight from the image |

## Read next

- [references/reading-diffs.md](references/reading-diffs.md): the difference classes and what moves them.
- [references/ledger.md](references/ledger.md): record and summary formats, staleness, CI, the universe.
- [`x360-toolchain`](../x360-toolchain/SKILL.md), [`land-change`](../land-change/SKILL.md),
  [`console-evidence`](../console-evidence/SKILL.md).
