# BP-Decomp_Workflow

This is the **orchestration repository for the Burnout Paradise decompilation**. It brings the tools, evidence and shared [skills](.agents/skills/README.md) for **automated agentic reconstruction** into one workspace.

**The standing goal is a 100% byte match for the catalogued code in Artist Breaker**, the Xbox 360 development build of Burnout Paradise (`BURNOUT_X360_ARTIST.XEX`). AI coding agents reconstruct C++ on [`b5-decomp/x360`](https://github.com/BurnoutDecomp/b5-decomp/tree/x360). This workflow compiles it with the Xbox 360 XDK and compares the resulting PowerPC instructions with the original.

The campaign is open-ended. A maintainer can give an agent that goal once and let it work through successive rounds. The agent chooses what to tackle next, tests changes, records verified gains and returns to unresolved functions as new evidence emerges. The ledger carries that work across sessions.

**[Explore live progress on the project website](https://decomp.adriwin.fr/#bytematch)** · [Browse individual functions](https://decomp.adriwin.fr/#bytematchExplorer) · [View ByteMatch history](https://bytematch.dev/BurnoutDecomp/b5-decomp)

## How the campaign keeps moving

At the start of each round, the coordinating agent reviews the remaining mismatches and looks for shared causes. A cluster of functions with the same discrepancy can point to one header, a missing inline helper or a compiler setting. Fixing the shared cause can resolve an entire group.

In an authorized parallel campaign, the coordinator assigns disjoint files to workers, checks their combined changes and gives available workers new targets while earlier batches go through verification. Each worker follows the same loop.

| Step | What the agent does | What the workflow automates |
| --- | --- | --- |
| Select | Choose a function or group of related mismatches. | `work match next` ranks candidates from the [native ledger](progress/bytematch/) and identifies compiled copies. |
| Investigate | Trace callers and check the proposed declaration against Xbox 360 assembly. | [`work match dossier`](tools/bytematch/dossier.py) gathers the owning translation unit, PS3 debug information, constants, assertions, current C++ and annotated diff. |
| Reconstruct | Edit the owning implementation or shared header using the recovered types and helpers. | `work match diff NAME --compile` invokes the [native compiler](https://github.com/BurnoutDecomp/b5-decomp/blob/x360/tools/build_x360.py) and compares the emitted instructions with ARTIST. |
| Iterate | Use the first difference to test a specific explanation, then revise the source. | The [comparator](tools/bytematch/compare.py) distinguishes instruction differences from incorrect call targets and literal values. |
| Verify | Check source fidelity and explain unusual constructs to a reviewer. | [`work match check`](tools/bytematch/check.py) rebuilds affected objects, including shared-header consumers and unity builds, and checks for lost matches. |

After integration, the coordinator uses the updated results to choose the next round. A function that resisted several attempts may become tractable once another worker recovers a shared type or identifies the compiler that built its library.

### When human review is needed

Agents choose targets, revise code and verify matches independently. They ask a maintainer to decide when the evidence or existing rules leave a question open.

- **Toolchain changes.** Should the project adopt a different compiler or change build flags for a library? The maintainer reviews the evidence for the change, its effect on existing matches and whether the tools come from a trusted source.
- **Exceptions to source fidelity.** The binary may prove that a constant existed without revealing which code referenced it. Using a documented placeholder to reproduce the layout requires explicit approval, even if the resulting bytes match. [One list](progress/BYTEMATCH_EXCEPTIONS.md) names every exception, workaround and special compiler setting on the branch.

The agent presents what it tried, what remains uncertain and which option it recommends. While the decision is pending, it can continue working on unrelated functions.

### Retry limits and review

The optional [`work match try`](tools/bytematch/worker.py) command limits attempts on a **single-file change**. If the worker exhausts that budget, the tool restores the saved file byte for byte. The worker can escalate its findings and move on. The campaign continues toward the same goal.

An exact edit from this loop stays uncommitted for review. Before a batch lands, `work match review-packet` gathers the diff, source checks and DWARF evidence so a reviewer can judge whether the C++ reflects the original design. The [recorder and CI](#recording-and-publication) publish measurements against the integrated revision.

## How agents use skills

[`AGENTS.md`](AGENTS.md) is the common entry point. It defines repository-wide rules and maps each task to a [skill](.agents/skills/README.md). Each skill is a versioned `SKILL.md` procedure with the commands, evidence requirements, failure cases and supporting references for that task. An agent loads the relevant procedures before it starts work.

| Task | Skill | What it governs |
| --- | --- | --- |
| Recover a function | [`byte-match`](.agents/skills/byte-match/SKILL.md) | Build the dossier, interpret the diff, preserve existing matches and record the result. |
| Resolve conflicting evidence | [`console-evidence`](.agents/skills/console-evidence/SKILL.md) | Decide which build can establish a signature, layout, constant or behavior. |
| Compile or link | [`x360-toolchain`](.agents/skills/x360-toolchain/SKILL.md) | Configure the XDK, build native objects and verify the Xbox 360 executable. |
| Coordinate parallel work | [`campaign-conductor`](.agents/skills/campaign-conductor/SKILL.md) and [`campaign-lane`](.agents/skills/campaign-lane/SKILL.md) | Divide an authorized campaign into distinct file assignments and verify the combined changes. |
| Submit changes | [`land-change`](.agents/skills/land-change/SKILL.md) and [`commit-trailer`](.agents/skills/commit-trailer/SKILL.md) | Keep unrelated edits out of commits and credit the models that wrote the changes. |

Codex and Antigravity read `.agents/skills/` directly. Claude Code uses the same files through `work skills link`. Other clients can load a complete procedure with `work skills show byte-match --references`. The shared ledger and Git history let another contributor pick up the work without access to an agent's chat history.

## Where the pieces live

| Path | Responsibility |
| --- | --- |
| [`tools/work/`](tools/work/) | The `work` CLI, task routing and reconstruction utilities. |
| [`tools/ida/`](tools/ida/) and [`tools/re/`](tools/re/) | Disassembly exports, image readers and analysis tools. Large databases and licensed inputs stay local. |
| [`tools/bytematch/`](tools/bytematch/) | Function boundaries, compiler orchestration, COFF parsing, comparisons, regression checks and report export. |
| [`progress/bytematch/`](progress/bytematch/) | The target catalogue, per-source measurements and the native revision verified by the recorder. |
| [`b5-x360/`](https://github.com/BurnoutDecomp/b5-decomp/tree/x360) | Local worktree of the active native branch. Changes to game and middleware source belong here. |
| [`b5-decomp/`](https://github.com/BurnoutDecomp/b5-decomp/tree/dev) | Submodule preserving the archived PC port. Its older translation-unit ledger and semantic review process are separate from native byte matching. |

## Cross-build reconstruction

Functions are joined across builds by normalized qualified name. Addresses are local to a build. Overloads can share a normalized name, so verify candidates against their callers and signatures.

1. **Xbox 360 ARTIST** determines behavior, register usage, field offsets and widths. Read constants from the [mapped image](tools/re/x360rd.py).
2. **PS3 DecFIGS** supplies DWARF information about source files, declarations, virtual methods, fields and locals. Confirm each declaration exists in ARTIST before using it.
3. **Other builds and earlier source fragments** can clarify names, platform-specific implementations and inlining. A later x64 layout cannot establish an Xbox 360 offset.

## Native setup

For native work, read [STRATEGY.md](STRATEGY.md) alongside the [Xbox 360 branch rules](https://github.com/BurnoutDecomp/b5-decomp/blob/x360/AGENTS.md). Use the [byte-match procedure](.agents/skills/byte-match/SKILL.md) for the full iteration loop.

<details>
<summary>Configure a Windows checkout and the Xbox 360 XDK</summary>

On Windows, use Git, PowerShell and Python 3.11 or newer. From a fresh checkout, keep the default submodule and native worktree separate. The submodule URL uses SSH. Initialize only the three EA dependencies below because their test submodules can recurse.

```powershell
git clone --no-recurse-submodules https://github.com/BurnoutDecomp/BP-Decomp_Workflow.git
cd BP-Decomp_Workflow
git submodule update --init b5-decomp
git -C b5-decomp fetch origin x360
git -C b5-decomp worktree add ../b5-x360 x360
git -C b5-x360 submodule update --init vendor/EABase vendor/EASTL vendor/EAThread
```

**Compiler target** · Microsoft PowerPC `cl 14.00.6502` from Xbox 360 XDK 2.0.6534.4, C++03-era source, 32-bit pointers, big-endian data. Supply the extracted SDK outside the checkout. The MassiveAd library uses `cl 14.00.2909` from XDK 2.0.2920. A missing secondary compiler causes a warning and fallback to the primary compiler, which can change the emitted code.

Set `BRN_XDK` and `BRN_XDK_2909` or add these roots to your local [build configuration](build.config.example.toml).

```toml
[x360]
xdk = "C:/SDKs/6534.4/XDK"
xdk_2909 = "C:/SDKs/2920/XDK"
```

The [image reader](tools/re/x360rd.py) needs local ARTIST bytes. Set `BRN_ARTIST_RAW` for the unpacked ARTIST IDA database or `BRN_IMAGE_BIN` for a flat mapped image. Full dossiers also use local IDA exports and DecFIGS DWARF. The [XEX build guide](.agents/skills/x360-toolchain/references/build-xex.md) covers the extra inputs for linking. Keep SDKs, reference binaries, objects and generated images out of Git.

Run `work match setup` from the workflow root to check the primary XDK, native tree, ARTIST image and function catalogue.

The [driver](https://github.com/BurnoutDecomp/b5-decomp/blob/x360/tools/build_x360.py) applies `FLAGS`, path-specific `PATH_FLAGS` and compiler selection through `PATH_COMPILERS`. The baseline includes `/O2 /Oi /Ob2 /GR- /GS- /EHs-c- /Gy /FAc`. Matching adds `/showIncludes` for dependency tracking and `/DCGS_MATCH_ASSERT_LOCATIONS=1` for original assertion file and line values. Check the actual compiler in the object record. [Toolchain details](.agents/skills/x360-toolchain/SKILL.md) cover extraction, generated inputs and linker setup.

</details>

## Object comparison

The [COFF reader](tools/bytematch/coff.py) extracts code and relocations. The [comparator](tools/bytematch/compare.py) requires equal lengths, rejects unknown relocation types and compares big-endian instruction words at corresponding offsets. For each word, the positional test is equivalent to

```text
((object_word XOR artist_word) AND NOT relocation_mask) == 0
```

The mask comes from the object's relocation records. Fields outside the mask must agree bit for bit. The comparator separately checks the meaning of supported relocated fields.

| Relocation or reference | Test |
| --- | --- |
| `REL24` / `REL14` branch | Decode the original destination and compare the named target with the object's symbol. Unnamed targets increase `calls_unverified`. |
| Numeric and vector pools | Reconstruct the loaded address and compare literal bytes with ARTIST. |
| Pooled and unpooled strings | Compare supported `??_C@` and `$SG` references through the terminator. An interior pointer into a pooled string can remain unchecked. |
| Function pointer | Check the target when the loaded address identifies a named function. |
| Other data references | Inspect `data_unchecked`. An instruction storing to the wrong global can pass the masked comparison. |

A recorded native exception scope adds a scope comparison and requires clear unverified-call and unchecked-data counts. For other functions, inspect these counters even on `exact` rows. `first_diff` is a byte offset within the function. For a positional mismatch, add it to the ARTIST start address to locate the instruction.

### Regression gates

Recover original types, layouts, helpers and APIs before changing control flow. Cite the evidence for exceptional casts, padding, compiler directives or handwritten assembly. Never paste instruction arrays or suppress differences in the comparator.

The [regression check](tools/bytematch/check.py) follows header dependencies and unity includes, recompiles consumers, detects lost exact functions and checks for SDK reimplementations. A source change must preserve previous matches. If the evidence and generated instructions still disagree, retain the verified baseline and document the outstanding diff. See the [matching procedure](.agents/skills/byte-match/SKILL.md).

A comparator change starts with a failing [regression test](tools/bytematch/test_bytematch.py). CI runs the [comparison and guardrail suites](.github/workflows/bytematch.yml) before publishing a summary.

## Metric definitions

[`ledger.build_summary`](tools/bytematch/ledger.py) joins the [ARTIST catalogue](progress/bytematch/universe.json.gz) to [per-source records](progress/bytematch/objects). For each target address, it prefers the current target length, then an exact copy, then the best remaining score. A duplicate inline or template instantiation cannot earn additional credit.

| Metric in [`bytematch.json`](progress/bytematch.json) | Numerator | Denominator |
| --- | --- | --- |
| Catalogued code | `totals.all.matched_bytes` · union of `exact` and `sdk` ranges | `totals.all.bytes` · union of all target ranges |
| Functions | `totals.all.matched` · exact source entries plus verified SDK entries | `totals.all.functions` · all catalogue entries, including unnamed ones |
| Game and middleware | `totals.game.exact_bytes` or `totals.game.exact` | `totals.game.bytes` or `totals.game.functions` within the game category |
| Compilation | `totals.objects.compiled` · successful sources plus documented unity-only members | `totals.objects.sources` · measured native source records |
| Source similarity | `totals.game.fuzzy_bytes` · sum of each size weighted by normalized instruction similarity | `totals.game.bytes` |

- [Function boundaries](tools/bytematch/artist.py) use unwind and disassembly evidence. The byte total excludes alignment outside functions, [verified exception metadata](tools/bytematch/reconcile_artist.py), assets, container overhead and uncatalogued gaps. Use `work match gaps` to audit mapped text outside the catalogue.
- [SDK attribution](tools/bytematch/sdk.py) covers verified library bodies, runtime helpers and import stubs. The source category excludes SDK and unnamed entries. The sweep selects tracked C and C++ under `src/` and `vendor/` outside `pc` directories.
- `nonmatching` and `missing` earn zero exact bytes. `unpaired` object symbols have no catalogue entry. Fuzzy similarity never increases the exact total.
- The [dashboard naming pass](tools/bytematch/dashboard_names.py) can move an unidentified entry to `missing` after measurement. The [objdiff export](tools/bytematch/objdiff_report.py) uses the underlying catalogue. Source denominators can therefore differ while the whole-catalogue totals agree.

## Link verification

The [XEX builder](https://github.com/BurnoutDecomp/b5-decomp/blob/x360/tools/x360/build_xex.py) selects unity owners, applies [documented link exclusions](https://github.com/BurnoutDecomp/b5-decomp/blob/x360/tools/x360/xex_link_exclusions.json), runs the XDK linker and [verifies the mapped image](https://github.com/BurnoutDecomp/b5-decomp/blob/x360/tools/x360/verify_native_title_xex.py). It checks the rebuilt PE against its XEX container. An excluded object can still supply an exact comparison in the ledger.

The [link audit](tools/bytematch/link_coverage.py) resolves a native function against the selected object and decorated map symbol. An archive provider must agree on library member and symbol. Imports require the module and ordinal. A linked function can still be `nonmatching`. An objdiff unit is complete only when all its functions resolve.

The exporter can carry forward an ancestor's link evidence while a new build is pending. For a build-specific claim, the native SHA and ledger tree in [`bytematch-link.json`](progress/bytematch-link.json) must correspond to the measured revision. The map and XEX hashes identify the artifacts used. Static verification does not establish runtime parity.

## Recording and publication

1. **Measure locally.** [`work match`](tools/bytematch/bytematch.py) tracks source blobs, compiler settings and included files. Refresh recompiles affected objects. The recorder requires a clean, published native revision and checks for lost exact functions.
2. **Record the evidence.** [Object records](progress/bytematch/objects) can predate the latest measurement when their inputs stay unchanged. [`state.json`](progress/bytematch/state.json) identifies the native commit at which the full set was verified. One recorder updates a shared ledger at a time.
3. **Publish the reports.** [CI](.github/workflows/bytematch.yml) joins the committed records to the branch head and flags changed or deleted sources. Stale results can remain visible until remeasurement. The optional [Wine cross-check](tools/bytematch/wine.py) uses the XDK compiler. The [native reporting workflow](https://github.com/BurnoutDecomp/b5-decomp/blob/x360/.github/workflows/publish-objdiff.yml) exports the verified revision for ByteMatch under `BREAKER_ISLAND_ARTIST`. See the [report format and history guide](tools/bytematch/objdiff.md).

For automated comparisons, join the [dashboard API](https://decomp.adriwin.fr/api/bytematch/summary) and [ByteMatch JSON](https://bytematch.dev/BurnoutDecomp/b5-decomp.json) on `meta.verified_commit` and `commit.sha`. Check the dashboard's `meta.b5_commit` and `totals.objects.stale` before treating a report as current. Report [tooling issues](https://github.com/BurnoutDecomp/BP-Decomp_Workflow/issues) with both repository revisions, the source path and the failing command.
