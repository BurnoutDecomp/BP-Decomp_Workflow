---
name: import-build-graph
description: >-
  Import function names, globals, vtables and type evidence from a finished
  b5-builds-graph SQLite snapshot into the local byte-match ledger reference.
  Use when refreshing or looking up Build Atlas symbols in this workflow.
---

# Import Build Graph evidence

Use the finished `graph/builds_graph.db` in the sibling `b5-builds-graph` checkout. It
should already contain the address-specific name overlay and refreshed type layers.
The importer reads the snapshot and the associated `mappings/ai_mappings.jsonl`.

1. Run `work graph-names import` to refresh ARTIST functions, globals and type records.
   The command writes one local JSONL file per kind under
   `progress/bytematch/build_graph/<build_id>/`.
2. Use `work graph-names show 0xADDRESS --kind function` or
   `work graph-names show "Namespace::Class::Method"` to see the imported evidence.
   For ARTIST, the lookup includes the local byte-match universe's name, size, category
   and TU when it contains that address. Use `work match show 0xADDRESS` for the
   measured verdict and source receipt.
3. Use `--build <build_id>` to import or query another build. Repeat `--build` on
   import to select several builds. Use `--kind function`, `--kind global` or
   `--kind type` to limit the scope. Add `--layouts` to include type members.
   Vtables appear among the globals. For a database
   outside the sibling checkout, specify `--db <path> --ai-mappings <path>` with
   both paths pointing to the same snapshot's inputs.
4. Run `work graph-names import --reviewed` to refresh the committed AI proposals
   across all builds without copying the complete graph. These files are under the
   local `reviewed/` folder. Add `--reviewed` and the build ID when querying them.

The graph supplies build-local addresses, symbol spellings, original name evidence
and available prototypes. Imported type records carry the target ABI, layout hash
and size. Open the original build evidence before using a layout in code. The graph
can retain a name that differs from a committed proposal. The lookup shows both
with their provenance. A proposal with no selected graph name is still searchable.

Keep the generated reference local. Use the existing byte-match and reconstruction
workflows for source aliases, SDK classifications, layout decisions, and measured
verdicts. An imported name or layout by itself cannot establish any of those results.

## Public byte-match dashboard

After an ARTIST import, run `work graph-names export-dashboard --revision <full-build-graph-commit>`.
Review the names-only `progress/bytematch/artist_graph_names.jsonl` before committing it.
The exporter requires the same address and size as an unnamed ARTIST entry in the workflow
census. It accepts recorded names, committed proposals selected by Build Graph, and other
graph matches at confidence 0.90 or above. It includes the source revision and confidence.

`--review` can point to the Build Graph `mappings/artist_function_review.jsonl` used
for the imported snapshot. Reviewed entries can retain provisional cross-build names
with their original confidence and can document a difference in the two extent
conventions without altering ledger bytes. CRT initializer labels describe verified
stores or tail calls. They are reconstructed labels with inferred provenance. SDK
cleanup bodies already measured in their parents stay out of the function census.

The byte-match publication workflow applies this catalogue after measuring progress.
The graph names appear under **no compiled body** when the ledger has no measured
verdict for them. The original source, SDK and exact match evidence stays in the ledger.

For changes to function boundaries, check `progress/bytematch/artist_inventory.json`.
It records the ARTIST CRT functions shared with Build Graph and the attested exception
data excluded from the census. After changing that evidence, run
`python tools/bytematch/reconcile_artist.py` and review the universe diff. The regular
`work match universe` command reapplies those exclusions after regenerating the census.

## Dashboard source groups

`progress/bytematch/artist_source_groups.jsonl` records Build Graph source evidence
checked against ARTIST addresses and extents. It also records the implementation
includes of measured unity files, pinned to their native source blobs. Refresh it
from a summary built at the same native revision, before applying source groups.
The exporter reads the local ARTIST image to verify the CRT table.

```powershell
python tools/bytematch/export_source_groups.py --graph <build-graph> --tree <b5-x360> --head <native-revision>
```

Publication fills missing areas from current native receipts, checked unity
members, recorded graph files, or established TU and class homes. For a mixed unity file with uncertain member
ownership it uses the measured unity object as the group. Registered CRT
initializers with an evidenced source go in its area. The other verified CRT
bodies go in **CRT/Static initializers**. `source_group_evidence` in the summary
records each assignment. The existing TU keys and native verdicts stay intact.
