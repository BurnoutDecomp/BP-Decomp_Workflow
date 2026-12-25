# The byte-match ledger

Everything here is produced and read by `tools/bytematch/` (`ledger.py` is the CI-safe core;
`bytematch.py` the CLI behind `work match`).

## Files

| Path | Who writes it | What it is |
|---|---|---|
| `progress/bytematch/universe.json.gz` | a maintainer: `work match universe` | Every ARTIST function: `[address, size, name, category, area, tu]`. Sizes come from the image's `.pdata` (packed unwind records) and, for frameless leaves without one, the export's instruction count minus the trailing zero words (alignment padding, which IDA counts into the function). `category` is `sdk` for bodies the XDK provides (a library function, a CRT save/restore entry point confirmed by name, or a XEX import stub), `unnamed` for functions the ledger has not named, `game` otherwise. `meta.providers` maps each SDK body to its `lib:member` (`import stub`, `module N` for a stub). |
| `progress/bytematch/objects/<source>.json` | `work match refresh --record` (or `work match measure ... --record`) by a contributor; or the optional server cross-check, committed by CI | One record per native source, one function per line. |
| `progress/bytematch/state.json` | the same | `verified_commit`: every record was current at this `x360` commit. |
| `progress/bytematch.json`, `progress/BYTEMATCH.md` | CI only | The summary: universe x records x the branch head. |

## A record

```
schema      1
source      the source path in the native tree (also the record's own path)
commit      the pushed x360 commit it was measured at
blob        the source file's blob id at that commit
toolchain   "cl <version> flags <fingerprint>": compiler banner + the flags with machine paths removed
measured    when (UTC); a re-measure that changes nothing else keeps the file and this time
compiled    false when the XDK compile failed; `errors` then holds the first diagnostics
functions   one per function the object defines:
            symbol (decorated; an anonymous namespace's ?A0x<hash>@ is stored as ?A0x@, since
            MSVC hashes the checkout's path into it), name (undecorated), artist (address) or none,
            status, score, size, artist_size, and when present first_diff, calls_unverified,
            calls_wrong, data_unchecked, data_wrong, unknown_relocs
```

A function that appears in several objects (an inline or a template) is measured in each; the
summary keeps the best copy measured against the current ARTIST length.

## Staleness

- A record is **changed** in the summary when its source's blob at the branch head differs from
  the blob it recorded, and **deleted** when the source is gone. Its verdicts are still shown,
  flagged, until someone re-measures.
- If the catalogue changes a function's length, a measurement of the old extent cannot establish
  its verdict for the new one. When no current extent is measured, the summary keeps the source
  association, flags the function as stale, and assigns zero matching bytes and zero fuzzy credit.
- Headers are not visible to CI: a heavy native object includes around two thousand repository
  files. The work server's measurer and `work match refresh` both handle them: each keeps every
  object's include list (`/showIncludes`) and the blob of every input in its own object cache,
  recompiles exactly the objects whose inputs changed, and advances `state.json` once every record
  is current. The summary shows how many commits the head is past `verified_commit`.
- A changed toolchain fingerprint (new flags in the branch's `build_x360.py`, another compiler)
  re-measures every object. The server and local `work match refresh --record` also re-measure
  when the comparison modules or ARTIST name inputs change (`MEASURE_INPUTS` in
  `tools/bytematch/ledger.py`). An unchanged native object can be reused when its recorded
  build inputs and cache stamp agree. Local preview builds do not certify committed records.
  A local object records the commit of a clean XDK build. `measure --record` checks those source,
  header, submodule and builder inputs at the commit being recorded, and rebuilds when it cannot
  prove they agree. `--no-compile` reports that failure without writing a verdict. Cached builds
  with no provenance, including older imported objects, still work for previews.

## The summary and CI

`.github/workflows/bytematch.yml` runs on b5-decomp's `b5-x360-push` dispatch (every push to
`x360`, from that branch's `notify-workflow.yml`), nightly, and by hand.
`.github/workflows/bytematch-publish.yml` calls it with `publish_only` whenever records or ledger
inputs reach `main`. A push of either kind publishes at once from the committed records; the work
server measures only on the nightly schedule or a manual run with `measure: true` (an independent
cross-check of the contributors' records). Measuring and publishing runs use separate concurrency
groups; each lets the current run finish and keeps the newest pending run. A run:

1. tests the ledger and clones the native branch without file contents;
2. (server cross-check runs only) asks the work server to measure the commit and waits for it
   (`python tools/bytematch/remote.py measure --sha <sha> --b5 <clone>`). The server keeps the
   commit's status for admins at `/admin/bytematch/measure/<sha>`; a commit that stopped being the
   tip before its turn comes is `superseded`, not measured. `remote.py` checks every record field
   by field and writes the ones whose result changed, unless `main` holds one measured at a
   later commit. It only adopts a bundle with the same comparison-input fingerprint as the
   publishing checkout, so a push of byte-match inputs to `main` during a measurement makes that
   run publish the committed records instead;
3. resolves the `x360` tip again, builds the summary there with
   `python tools/bytematch/bytematch.py summary --b5 <clone> --head <tip>`, and publishes records,
   deletions, `state.json` and the summary in one commit through
   `tools/work/publish_snapshot.py --kind bytematch --files-from ... --delete-from ...` (only while
   that commit is still the tip). Records whose source changed since they were measured show as
   stale until someone records them;
4. asks the work server to sync. The server keeps one history point per distinct summary.

The server side (the root runner, its container, the XDK subset and ARTIST bytes it mounts, the
security model) is documented in BP-work-server's `deploy/bytematch/README.md`: maintainer business.

`progress/bytematch.json` holds `meta` (head, verified commit, how far behind), `totals` (`game`,
`sdk`, `unnamed`, `objects`), `areas`, `files`, `functions` (one row per ARTIST function, columns
named in `columns`), `first_exact` (when each exact function first matched; carried from the
previous summary, dropped on a regression) and `recent`.

## Maintenance

- `work match gaps` audits the mapped ARTIST text span against the committed function catalogue.
  It counts the bytes outside function extents and lists the largest gaps containing nonzero
  bytes. These gaps may include data, padding and uncatalogued instructions. Use other evidence
  to classify a range before adding it to the catalogue. The audit leaves the ledger unchanged.
- `work match universe` counts unnamed initializer leaves registered in the ARTIST
  CRT table at `0x82CD0010`–`0x82CD3D34`, read by `_cinit` at `0x829346BC` and `0x829346C0`.
  A `crt_leaf` fits before the next known function or table entry. It ends in `blr` or a direct
  tail branch to a known function start. Conditional branches must stay inside the leaf and preserve
  the link register. Trailing zero words are excluded as padding. Registration
  establishes the extent. Credit still requires the initializer's identity and verification
  of its code and data targets against the supplying object.
- The XDK's kind-3 unwind records describe a primary exception-handling body. The archive may
  put that body and its funclets under a single COFF symbol. The census adds disjoint primary
  bodies as `exception_pdata`. Established extents take precedence so an archive body that
  already covers its funclets retains the full measured size.
- An SDK leaf absent from both the export and `.pdata` can enter the catalogue through
  `sdk_leaf_functions` in `progress/source_aliases.json`. Record its complete archive symbol and
  extent together with an ARTIST branch whose caller's relocation identifies that symbol. The
  catalogue checks that the extent fits a gap and that the branch reaches its start. An archive
  comparison is required even when rebuilding with `--providers`. For a shared CRT assembly
  helper, set `archive_entry` when the witness calls a named entry within the archive section.
  Record only the instructions up to the next entry to keep the catalogue ranges disjoint.
  For a function pointer loaded by a verified caller, give `refhi_site` and `reflo_site` for
  the caller's matching archive relocations. For nonstandard literal symbols, `archive_literals`
  records the linked address and byte width. The verifier checks the load target and compares the
  full value against the archive's read-only section.
  An independently witnessed mutable global address can use `archive_data_targets`. Record a
  separate matching reader that confirms the symbol's linked address.
  A virtual SDK leaf can use `vtable_slots`. Confirm the table owner and surrounding slots
  against the archive before using the pointer to identify a body.
  For a named SDK dispatch table, use `function_table_slots`. Check the relocations at those
  offsets in the owning archive and confirm the table placement with existing exact entries.
  For a writable dispatch table, use `data_table_slot`. Supply the archive table and byte offset
  plus an exact function in the same archive member with a relocation to a symbol in the same
  data section. The verifier checks the table slot and the anchor's linked address.
  A writable table in another member of the same archive can use `table_member`, the complete
  table `size`, and `anchor_offsets` for at least two distinct named functions already in the
  census. The verifier checks those anchors, the new slot's relocation, and every initialized
  byte outside the table relocations.
  For an undersized named SDK export, record `previous_size` and the branch inside the existing
  extent that reaches the omitted bytes. An inline absolute switch can supply `table_entry`
  and a bounded `archive_switch_case` witness. The entire extended body, including local address
  relocations, must agree with the archive and fit without overlapping another extent.
  A newly attested wrapper can witness another leaf when its own caller is already established.
  If an SDK body wholly contains unnamed compiler fragments, list their address, prior size and
  archive label in `fragments`. The verifier checks their label offsets and each internal branch.
  An exception body can use `archive_unwind_records` to identify attached funclets. Record each
  offset and unwind word from the primary body through the final funclet, together with an
  independent call or address-load witness to the parent entry. The relocated archive records
  and ARTIST's unwind records must agree before the unnamed child extents are consolidated.
  An SDK initializer can use a `crt_slot` witness. Its archive must register the matching
  symbol in `.CRT$XCU`. Supply independently verified `crt_data_targets` for its global references.
  The verifier checks those addresses and requires every call target to be identified.
  Use `archive_aliases` for additional symbols that fold onto the same SDK leaf. Every alias must
  match the same extent with all its relocations verified by the archive comparison.
  When one export spans several adjoining SDK archive entries, `sdk_entry_groups` can partition
  that extent. The export length must equal the complete partition, and each entry must compare
  exact at the corresponding offset in one archive section.
- Use `sdk_archive_splits` when an IDA export merges independent SDK archive bodies. Record
  the exported name and old byte length, then each body's offset, size and archive definition.
  Supply a verified direct caller for each interior start. The parts must cover the old span
  through its final byte and avoid other known extents. Zero alignment bytes between parts
  are excluded. Each archive body must match with all calls and relocated data verified.
- A linker-generated ordinal import can use `import_anchor` in `sdk_leaf_functions`. The
  named 16-byte anchor and the uncatalogued stub must use the same image module. Both symbols
  and their ordinals must agree with ordinal code import objects for the same module in the
  specified XDK library.
- An existing unnamed extent can declare `sdk_provider` in its `identified_functions` proof.
  The original export and extent still have to agree, and the SDK verifier compares the named
  archive member before counting it as SDK code.
- A `functions` alias renames an export IDA truncated. With `"byte_match": true` its evidence is the
  compiled body equal to ARTIST's. With `"name_evidence": true` (and `"byte_match": false`) the
  name stands on other proof at that exact address, as an `identified_functions` entry does for an
  unnamed body: the assert texts or lines that name it, a named caller's call that lands there, a
  vtable slot. The export is then compared under its full name and reads as nonmatching until the
  body matches, and its callers' calls to it can verify. Never for `xdk_functions`.
- An opted-in `xdk_functions` alias can also declare `sdk_provider` for its existing named extent.
  The verifier checks the original export and address, then compares the archive body and its
  attested relocations even when the universe rebuild reuses a provider cache.
- For a leaf supplied by the native tree, `native_leaf_functions` records a disjoint extent,
  an ARTIST branch with a matching native caller relocation, and the source of the compared
  body. The catalogue records its size and name. The regular object comparison determines
  whether the native implementation matches outside its relocation fields. For an exported leaf
  with an omitted tail, include `previous_size` and give a branch inside the exported extent that
  reaches the tail. An XDK absolute switch table can also witness a tail. Use the dispatch's
  `bctr` as `call_site` and supply the address of the `table_entry` whose case reaches the tail.
  The omitted range must fit a gap and the complete body must compare exact. Check the native
  jump table's relocations against the ARTIST case offsets before recording a switch extent.
  For an unnamed export, include its `exported_name` so the identity and tail stay tied to the
  same prefix. Cached SDK guesses that conflict with a recovered identity are discarded.
  A virtual leaf can use `vtable_slots` instead of a caller and branch. Establish the ARTIST table
  owner and slot, check the pointer and native vtable relocation, and record that evidence with
  the symbol. The catalogue requires each listed slot to contain the leaf address in `.rdata`.
  A leaf of the Apt library that nothing calls can use `export_ordinal`, its ordinal in ARTIST's export
  table (0x82C76DFC, 490 entries in the order of the decorated names).
  A named CRT initializer uses `crt_slot` to bind a native leaf to its registration and exact
  extent. Check that the compiled `.CRT$XCU` slot registers the same object symbol, then verify
  its literals and data relocations against ARTIST. Record how independent readers confirm the
  destinations before giving the initializer a name.
  An initializer whose global **nothing in ARTIST reads** (most per-unit copies of a shared header's
  constants) has no reader to find. Name it by position (maintainer decision 2026-12-20) when all of
  these hold, and say in the evidence that the proof is positional:
  - the `_cinit` slot registers the address, and our linked object's `.CRT$XCU` registers the symbol;
  - the body is exact, every literal it loads included;
  - no ARTIST function or initializer was found reading the destination;
  - it lies between two initializers already proven, with the same number of entries between them
    on both sides and the same place in that run. The object's first or last entry can stand in
    for one neighbour when ARTIST's adjacent slot is a proven initializer of the next linked object;
  - DecFIGS declares the constant, and its declaration order agrees with the slots.
  Where ARTIST does read the global, position is not enough: our source must use the constant there.
- Rebuild the universe when identity changes (new names, new TUs), when the export pack
  `progress/asmaudit_artist.json.gz` is repacked, or when the SDK identification should be
  redone: `work match universe` (needs the XDK's `lib/xbox` and the ARTIST image; tens of minutes,
  most of it the SDK library scan; `--providers <json>` reuses a saved identification). Commit the
  new `universe.json.gz` alone, with a message saying why.
- Records come from two writers, the bot and contributors, and only conflict when both measured
  the same source. If a push of records is rejected, pull (the bot may already hold the same
  records), run `work match refresh --record` again at the new head, and commit what it writes,
  which is often nothing.
- To start the ledger over (a new branch base, a new toolchain), delete `progress/bytematch/objects/`
  and `state.json` in one commit, then run `work match refresh --record` on a clean pushed head,
  which records every source (a manual server cross-check run does the same remotely).
