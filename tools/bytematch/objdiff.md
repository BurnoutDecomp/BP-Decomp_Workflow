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
  highest score once per byte. Data and completion fields stay zero.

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
20 minutes for the matching state commit. If recording takes longer, rerun
the original push job after main records that SHA. A manual
dispatch requires the workflow on the repository default branch too. ByteMatch
uses push runs for history. decmp derives identity from the Actions repository
and SHA. Local export and validation never publish.

## History

`--history N` walks N first-parent state updates ending at the chosen revision
(default 1), using each snapshot's own universe and records. Repeated native SHAs
keep the newest snapshot. `history.json` uses the native commit message and
committer timestamp. Import it under `BREAKER_ISLAND_ARTIST` using ByteMatch's
[history upload](https://bytematch.dev/docs/migrating-from-decomp-dev).
This adds measures only. Publish the latest full report first. Historical
denominators can change as the catalogue evolves. Replay stops on incomplete
snapshots, unavailable commits or incompatible schemas. Use smaller windows
with `--revision` to investigate gaps. Never extrapolate from commit subjects.
