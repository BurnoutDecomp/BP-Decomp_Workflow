# Tools

Repository automation is grouped by domain. Run commands from the repository
root unless a section says otherwise.

## Layout

| Path | Purpose |
| --- | --- |
| [`work/`](work/) | Ledger, TU claiming, dossiers, reconstruction helpers, parity, compile verification, review packets, goals, and maintenance. The repo-root `work.cmd` is the normal entry point. Also `work skills` (the agent skills in [`../.agents/skills/`](../.agents/skills/README.md)), `work hooks`, `work mount` and `work trailer` (the exact `Co-Authored-By:` line for the model a session runs). |
| [`bytematch/`](bytematch/) | **Byte matching** of the native X360 tree (b5-decomp `x360`) against ARTIST: PowerPC COFF reader, relocation-aware comparator, XDK-library identification, the `progress/bytematch/` ledger and its CI summary. Driven through `work match`; procedure in the `byte-match` and `x360-toolchain` skills. |
| [`githooks/`](githooks/) | Committed git hooks, switched on per checkout with `work hooks install` (`work bootstrap` does it). `pre-commit` refuses commits that stage the files the reconcile bot owns; with a per-clone public denylist, both hooks also check added lines and messages. The same install points the b5-decomp submodule's repositories at them. |
| [`ida/`](ida/) | IDAPython exporters, the parallel export driver, and DecFIGS source-attribution post-processing. |
| [`ghidra/`](ghidra/README.md) | Optional X360 export fallback for TU dossiers and tools to repair truncated PowerPC function boundaries. |
| [`build/`](build/) | Game, FFmpeg, and standalone-tool build drivers plus linker-map conversion. |
| [`assets/build_game_data.py`](assets/build_game_data.py) | **The game-data stager.** Turns a stock X360 game folder into a launchable PC data folder, driven by [`assets/game_data_manifest.toml`](assets/game_data_manifest.toml). See "Building the game data folder" below. |
| [`assets/converter_ui/`](assets/converter_ui/README.md) | **Browser asset converter.** Launch locally with `convert-assets.cmd`, or host publicly on Ubuntu with `bash deploy-converter.sh your.hostname`. File/folder selection, format inspection, progress/logs, and ZIP downloads in hosted mode. Uses the existing manifest and converters. |
| [`assets/bundles/`](assets/bundles/) | Per-format bundle converters (world, vehicles, engines, textures, GUI banks, AttribSys, lanes, Apt). Driven by the stager; each is also usable standalone. |
| [`assets/shaders/`](assets/shaders/) | `SHADERS.BNDL` X360 -> PC conversion, per-resource shader transcoders, and the Xenos microcode/CTAB disassemblers. **No shader sources** -- every `.fx` lives in [`nushaders/`](nushaders/); see [`assets/shaders/README.md`](assets/shaders/README.md). |
| [`nushaders/`](nushaders/) | Shader-source submodule (github.com/BurnoutDecomp/NuShaders): all `.fx`/`.fxh` for the bundle and the executable-embedded programs. |
| [`assets/memory_map/`](assets/memory_map/) | Extract, export, and generate the X360 memory-map data used by the PC build. |
| [`assets/textures/`](assets/textures/) | Loading-screen texture extraction and conversion experiments. |
| [`assets/fonts/`](assets/fonts/) | X360 font conversion, vector-font carving, and layout inspection. |
| [`renderware/`](renderware/) | RenderWare type-header generation from the offline `rwcore` symbol export. |
| [`diagnostics/`](diagnostics/) | Small inspection utilities that do not belong to a production pipeline. |
| [`debug_menu/`](debug_menu/README.md) | Search debug-menu entry names and see their navigation paths. Launch `debug-menu.cmd` for the browser, or add `--query "tailgate cone"` for terminal results. |
| [`volatility/`](volatility/) | Resource-tooling submodule. |
| [`yap/`](yap/) | Bundle-tooling submodule. |

The root-level `export_db.ps1`, `build_tools.ps1`, `build_game_exe.bat`, and
`build_ffmpeg.bat` files are compatibility entry points. Their implementations
live in the domain folders above.

## IDA and DecFIGS

The scripts under `ida/` are either IDAPython scripts, which run inside IDA, or
normal shell-side drivers and post-processors:

| Tool | What it does |
| --- | --- |
| `ida/export_all.py` | Exports each function to `.ida-exports/<db>/<addr>.json`, including names, prototypes, locals, pseudocode, assembly, callers, and callees. |
| `ida/export_db.ps1` | Runs `export_all.py` headlessly across parallel IDA processes. |
| `ida/export_lineinfo.py` | Extracts DecFIGS DWARF source file/line attribution from the IDB. |
| `ida/build_source_tree.py` | Compacts raw line information into the committed `references/DecFIGS/decfigs_*` artifacts. |
| `ida/decompile.py` | Decompiles one function selected through environment variables. |

Full export:

```powershell
tools/export_db.ps1
tools/export_db.ps1 -DbName "BURNOUT_X360_ARTIST.XEX"
tools/export_db.ps1 -DbName "BURNOUT_X360_ARTIST.XEX" -IdaPath "C:\Program Files\IDA Professional 9.0\idat.exe"
```

DecFIGS source attribution:

```powershell
& "C:\Program Files\IDA Professional 9.3\idat.exe" -A `
    -S"tools/ida/export_lineinfo.py" "IDA Files/DecFIGS_Burnout_Internal_PS3.ELF.i64"

python tools/ida/build_source_tree.py
```

## Ghidra fallback

Use the [Ghidra export and repair guide](ghidra/README.md) to export a local
X360 text image or repair a function cut off at a shared register-save call.
`work show` uses these exports as hints when the corresponding IDA export
is missing. Parity and the console evidence audit keep using the IDA cache.

## Build drivers

The sequenced entry point is the repo-root driver (see [BUILD.md](../BUILD.md)):

```powershell
.\build doctor      # readiness report; machine paths live in build.config.toml
.\build all         # tools -> lua -> ffmpeg -> xaudio2 -> exe -> data
.\build devdata     # refresh build/game's GENERATED assets (schema.vlt/bin + LOADINGSCREEN)
```

Every step also runs standalone:

```powershell
tools/build/build_game_exe.bat
tools/build/build_lua.bat
tools/build/build_ffmpeg.bat        # add --prebuilt to download the CI build
tools/build/fetch_xaudio2_redist.bat # Microsoft.XAudio2.Redist (XAudio 2.9 engine)
pwsh tools/build/build_tools.ps1
```

Build products go under `build/game/` and `build/tools/`; generated FFmpeg and
Lua binaries, and the fetched XAudio2 redistributable, go under `b5-decomp/vendor/`. MSVC is located by
`tools/build/msvc_env.bat`; the canonical compile flags/includes are
`tools/build/msvc_flags.txt` + `msvc_includes.txt` (shared with the per-TU gate).

## Building the game data folder

`assets/build_game_data.py` is the one entry point that converts a **stock Xbox 360
Burnout Paradise folder** into the data layout used by the x64 PC build. It is
manifest-driven: all `source pattern -> action` policy lives in
[`assets/game_data_manifest.toml`](assets/game_data_manifest.toml), so **adding a
converter is a manifest edit, not a code change**.

```powershell
# 0. build the executable first (build_game_data.py never builds anything)
tools\build\build_game_exe.bat

# 1. plan only - writes nothing, prints the UNHANDLED inventory
python tools\assets\build_game_data.py --dry-run          # source: [inputs].x360_root
                                                          # (or pass the folder explicitly)

# 2. convert for real; output defaults to <x360_root>_decomp
python tools\assets\build_game_data.py --jobs 6

# 3. optionally choose an output and borrow known-good files for explicit gaps
python tools\assets\build_game_data.py `
       --out <out-folder> --jobs 6 --borrow-dir build\game --with-exe

# 4. launch  <out-folder>\Burnout_PC.exe   (from its own folder)
```

(`.\build data <flags>` is the same thing with build.config.toml defaults applied.)

The report lands in `<out>\.build_game_data\report.txt` (plus `report.json`).
Re-runs are idempotent: a state sidecar keyed on source size/mtime, rule id and
converter mtime means adding one converter and re-running costs one converter's
work, not 3.7 GB.

Two things worth knowing before you run it:

* **`--out` is fussy on purpose.** It refuses a destination inside `build/game`
  (another agent's live run directory), inside `b5-decomp`, inside `tools/`, or
  inside the source, and refuses C: without `--allow-c-drive`.
* **UNHANDLED is the point.** A source file that needs conversion and has no
  converter is reported, not quietly copied verbatim - the failure mode that left
  eight platform-2 containers sitting inert in `build/game`. Pass
  `--copy-unhandled` or `--borrow-dir` if you want the folder filled anyway; both
  keep the honest classification in the report. `--with-exe` refuses deployment
  while any non-skipped item remains UNHANDLED.
* **APT has no converter yet.** `GUIAPT` and `GUIAPTSD` are classed `UNHANDLED`
  (which blocks `--with-exe`, by design) until the APT campaign lands manifest
  rules; the hand-run repair scripts (`bundles/fix_apt_bundle.py`,
  `bundles/apt8_repair.py`, `bundles/apt_widen_4to8.py`) stay manual until then.
  Supply known-good platform-4 copies via `--borrow-dir` / `[build].borrow_dir`.
  The dry-run report also lists every remaining non-APT resource family that
  still lacks a proven converter.

Every converter runs from a **mirrored worker root** (`tools/assets/**` plus
`build/tools/{yap,volatility}` copied into a scratch tree). Each tool computes its
own `ROOT` from `__file__`, so the several batch modes that hardcode
`ROOT/build/game` as their destination write into the scratch tree instead, and
Volatility's exe-adjacent resource store is per worker rather than shared.

## Asset pipelines

Memory map:

```powershell
python tools/assets/memory_map/extract.py
python tools/assets/memory_map/export_yaml.py
python tools/assets/memory_map/generate_header.py
```

Fonts and textures:

```powershell
python tools/assets/fonts/convert_x360.py <x360_font.dat> <out_ours.dat>   # legacy/standalone; the manifest routes FONTs through bundles/nonapt_transcode.py
python tools/assets/fonts/carve_vectorfont.py
python tools/assets/textures/extract_xex.py
```

`assets/textures/extract_loadscreens.py` is an IDAPython script. The font
`dump_offsets.cpp` utility must be compiled manually with the include paths
listed in its header comment.

## RenderWare

Regenerate the `rw::` vocabulary after refreshing the offline Ghidra export:

```powershell
python tools/renderware/generate_headers.py
```

The generator consumes `.ghidra-exports/rwtypes/` and writes the RenderWare
headers under `b5-decomp/vendor/renderware/include/`.

## Work subsystem

Use `work.cmd` rather than invoking `tools/work/work.py` directly:

```powershell
work status
work claim
work show <tu> --full
work submit <tu>
```

Agent setup and guard rails:

```powershell
work skills link        # make Claude Code see .agents/skills (once per checkout)
work skills check       # validate every skill: links, tool paths, flags, index, hygiene
work skills show <name> # print a skill for a loop that has no skill loader
work hooks install      # switch on tools/githooks, here and in b5-decomp (once per checkout)
work mount <file> --commit --push   # mount a TU: ONLY your lines, on origin/main
```

See [`../progress/README.md`](../progress/README.md), [`../AGENTS.md`](../AGENTS.md) and
the skills in [`../.agents/skills/`](../.agents/skills/README.md) for the complete workflow.
