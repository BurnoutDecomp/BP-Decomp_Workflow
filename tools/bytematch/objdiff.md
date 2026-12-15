# Verified Breaker Island ARTIST exports

From BP-Decomp_Workflow with full Git history in both checkouts, run

```sh
python tools/bytematch/objdiff_report.py --out build/artist-report --history 5
python -m pip install grpcio-tools
python tools/bytematch/validate_objdiff.py build/artist-report/report.json
```

Export needs only Python 3.10+ and Git. Validation downloads the digest-pinned
[official Report proto](https://github.com/encounter/objdiff/blob/9aeec9cbab1a056ade7dc1f1625aacc41b0f8511/objdiff-core/protos/report.proto)
and parses the entire file as strict ProtoJSON. Use a fresh output directory per run
and consume outputs only on success.

`--revision` selects a workflow commit (default HEAD). The exporter reads committed
ledger files, requires the tree to agree with the last state update, checks the
source count and verifies ancestry against `x360` in `--native` (default b5-x360).
Use `--branch origin/x360` for a detached checkout. `--expect FULL_SHA` rejects a
different native commit. The recorder's state certifies header and toolchain
freshness. Individual unchanged object records can predate that state.

## Reading the numbers

* The whole report counts exact source matches and XDK-supplied code, as the
  dashboard does. The game category measures reconstruction. Unidentified code
  contributes to the denominator only.
* Source blobs must agree at the measured SHA. Failed objects, changed or deleted
  sources, obsolete lengths, unpaired rows and missing functions earn zero.
  The best current copy wins. Same-start aliases count once. Conflicting
  extents or categories abort export. Distinct starts keep their full sizes.
  Each scope unions its own ranges, so adding units can double-count overlaps.
* Units use catalogue TU homes, with provider fallback and synthetic groups for
  unresolved homes, libraries and unknowns. A unique source path is included
  where available. Unit totals count report groups. Virtual addresses are in
  item metadata. Section offsets are unknown.
* The dashboard's similarity meter and the report's overall fuzzy percentage
  both cover game and middleware only. Current nonmatches contribute their
  measured instruction similarity weighted by bytes. Shared ranges use the
  highest score once per byte. Data measures stay zero.

## Link coverage

`work match record --push` runs the existing XEX build after recording. A
successful build now publishes `progress/bytematch-link.json` in a follow-up
commit. It contains the native SHA, the exact Git tree ID of the ledger, artifact
hashes and the resolved ARTIST addresses. The XDK, XEX, raw map and local paths
stay local. The exporter requires both IDs to match.

For a manual build at an already committed ledger head, run `work match xex`,
then `python tools/bytematch/link_coverage.py` from the workflow root. Review
and commit the evidence file before exporting. Use the resulting workflow
revision for `--revision`. The build folder under `build/x360/xex/` contains
`native-game.map` and `linked-functions.json`. The latter lists each ARTIST
address, target size, original TU, linked VA, decorated symbol and selected
object. An unresolved row has a null linked VA. Each covered target byte
counts once, including where two map symbols share a native VA.

* Native definitions require a current measurement in the selected object
  and a matching decorated function symbol in that object's public or static
  map rows. Unity objects supply their own measurements. Ambiguous symbols
  and discarded copies receive no credit.
* Archive definitions require the catalogue's provider, library member and
  decorated symbol. The local recorder uses the SDK provider cache generated
  by the universe scan. Imported thunks also require the verified image's
  module and ordinal. Unidentified functions remain unresolved.
* The local audit counts individual functions. Objdiff marks an entire unit
  complete only when all its functions resolve, including nonmatching bodies.
  Partial units earn zero complete bytes. This is static code coverage.

## Publishing

Configure [ByteMatch](https://bytematch.dev/docs/getting-started) for
BurnoutDecomp/b5-decomp, display name Burnout Paradise, default branch x360,
version `BREAKER_ISLAND_ARTIST`, category splitting disabled. Use a distinct
version ID per build to keep each build's history together. When multiple
versions exist, label this one “Breaker Island ARTIST” under Versions.
For progress-branch ingestion, place `reports.json` and `report.json`
together at the progress branch root. The manifest identifies the native SHA.

For Actions ingestion, [publish-objdiff.yml](publish-objdiff.yml) is an opt-in
workflow for b5-decomp on x360. It expects read access to the workflow repository.
Its push run produces `BREAKER_ISLAND_ARTIST_report` and passes the same JSON to
the [pinned decmp script](https://github.com/decmp/upload-action#or-as-a-script-without-the-action)
with OIDC isolated to the upload job. Check that job separately because ByteMatch
requires a successful run even when decmp is unavailable. A push usually
precedes ledger recording. The job waits up to
20 minutes for the matching state commit. The native Actions exporter waits
up to another 45 minutes for the link evidence. Without matching evidence
it reports zero completed units. If recording takes longer, rerun
the original push job after main records that SHA. A manual
dispatch requires the workflow on the repository default branch too. ByteMatch
uses push runs for history. decmp derives identity from the Actions repository
and SHA. Local export and validation never publish.

## History

Run **Backfill Breaker Island ARTIST history** from the workflow repository's
Actions page on main. The default run saves a downloadable history artifact.
Enable **Upload verified history to ByteMatch** to add missing points with the
repository secret `BYTEMATCH_TOKEN`. To correct existing full reports, specify
only the full native SHAs requiring replacement, separated by spaces. The job
checks those reports against the replay and validates each against objdiff's
schema before uploading. The bulk history endpoint only adds absent commits.

For a local replay with full history in both repositories, run

```sh
python tools/bytematch/history.py --out build/backfill/history.json
```

For decmp, add `--with-categories` to include the game, SDK and unidentified
measures at each historical SHA. The maintenance workflow on b5-decomp's
`x360-decmp-history` branch uses that export with GitHub OIDC. It sends
historical report summaries with their original native timestamps and keeps
unit uploads in the regular x360 push workflow. The ByteMatch upload token
is specific to ByteMatch.

The replay walks first-parent changes to the Xbox 360 verification state. It
uses the native commit timestamp, checks source blobs and record counts,
and retains the newest valid measurement per SHA. It skips stale or incomplete
snapshots and reports their IDs. The first ledger commit uses the immediate
Resources folder repair at the same native SHA. The dashboard can show multiple
imports per commit and interim snapshots generated ahead of verification.
ByteMatch stores one point per verified commit. Each point uses the catalogue
and link evidence for that measurement.

`--history N` walks N first-parent state updates ending at the chosen revision
(default 1), using each snapshot's own universe and records. Repeated native SHAs
keep the newest snapshot. `history.json` uses the native commit message and
committer timestamp. Import it under `BREAKER_ISLAND_ARTIST` using ByteMatch's
[history upload](https://bytematch.dev/docs/migrating-from-decomp-dev).
This adds measures only. Publish the latest full report first. Historical
denominators can change as the catalogue evolves. Replay stops on incomplete
snapshots, unavailable commits or incompatible schemas. Use smaller windows
with `--revision` to investigate gaps. Never extrapolate from commit subjects.
