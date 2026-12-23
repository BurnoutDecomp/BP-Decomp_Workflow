# Ghidra export fallback for X360

`work show <tu> --full --asm` prefers the IDA export for each function. If
that file is missing, it can read a Ghidra export from
`.ghidra-exports/BURNOUT_X360_ARTIST.XEX/`. Set `BP_GHIDRA_EXPORTS` to try
an alternate export directory.

The dossier labels Ghidra signatures, local variables and decompiler output
as hints. Stub discovery can list Ghidra call references, while signatures
for generated declarations and bodies still come from IDA. Skeleton
generation, automatic drafting, dependency graph regeneration, parity and
the console evidence audit still use the IDA cache.

## Export from a local project

Use an already analyzed Ghidra project and its matching raw executable text
image. The scripts were tested with Ghidra 12.1.3 and JDK 21. Set
`GHIDRA_HOME` to the Ghidra installation directory or pass `-GhidraHome`.

The default inputs are the `Ghidra/Burnout-X360-Test.gpr` project, its
`Burnout_X360_text_FIXED` program mapped at `0x821F0000`,
`Burnout_X360_text.bin` and `Burnout_X360_ida_symbols.tsv`. The TSV has a
hex address and a symbol name on each line. For another setup, pass
`-ProjectDir`, `-ProjectName`, `-ProgramName`, `-RawImage`, `-SymbolsTsv`
or `-MappingBase` as needed.

Run a targeted export first using an output directory of your choice.

```powershell
$addresses = Join-Path $env:TEMP 'bp-x360-ghidra-addresses.txt'
'0x821F0158' | Set-Content -LiteralPath $addresses -Encoding ascii
./tools/ghidra/export_x360.ps1 -AddressFile $addresses -OutputDir "$env:TEMP/bp-x360-ghidra-sample"
```

Omit `-AddressFile` to export every analyzed function. To continue a run with
the same image and analysis, use `-Resume`. Use `-Force` to regenerate the
selected function files. The exporter opens the Ghidra project read-only
and checks each exported instruction against the raw text image. It writes
the image hash, mapped range and export counts to `manifest.json`.

The JSON schema is `bp-ghidra-x360-function-v1`. Its decompiler output lives
in `ghidra_decompiler.output` and `pseudocode` is null. A TSV symbol is used
only when its entry address matches. Every record identifies its source.

## Repair truncated function boundaries

Ghidra can mark a shared PowerPC register-save helper as non-returning. This
can cut a caller down to its `mfspr; bl` prologue or stop decompilation at a
later save helper. The dossier hides signature and decompiler hints for
the two-instruction case while retaining its exported instructions.

Both repair scripts require an existing export directory. They copy and
hash-check the local `.gpr` and `.rep` before editing the project. They clear
the incorrect no-return flags and stale call overrides, bound disassembly by
the next symbol-backed function entry, check instruction bytes, and
re-export the selected callers. Keep the backup and headless log if you
need to restore or inspect a repair.

| Script | Automatic selection |
|---|---|
| `repair_x360_savegpr.ps1` | Two-instruction callers with an explicit `savegprlr` call. |
| `repair_x360_shared_saves.ps1` | Callers with a terminal shared-save warning and a direct reference to a GPR, FPR or VMX save helper. |

Pass `-AddressFile` to repair a reviewed sample, or omit it to select from
the existing exports. Use separate, unused paths for the two backups.
`-NoDecompilerValidation` skips the per-caller decompiler check for batches
that have already been sampled.

```powershell
./tools/ghidra/repair_x360_savegpr.ps1 -AddressFile $addresses
./tools/ghidra/repair_x360_shared_saves.ps1 -AddressFile $addresses
```

Each command modifies its target project. When comparing the two repairs,
start from separate copies of the original project and export set.
Byte validation covers the supplied text image. Some VMX128 instructions
still produce Ghidra decode errors, so a repaired return edge can coexist
with incomplete assembly or decompiler output later in the function.

## Check the fallback

```powershell
python tools/ghidra/test_fallback.py
```

The tests cover IDA precedence, Ghidra-only lookup, stub and parity
isolation, and suppression of the truncated-prologue hints.
