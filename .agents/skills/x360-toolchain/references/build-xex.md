# Building a runnable XEX

`b5-x360/tools/x360/build_xex.py` on the `x360` branch compiles every native source, links the image
strictly and checks it statically. It is the only supported way to produce a XEX; the older
pipelines under `b5-x360/tools/x360/archive/` are history, not instructions. Its docstring lists every
option.

## From a clean checkout

1. A worktree of `x360` at the commit you want, detached, beside the others (seconds):

   ```powershell
   git -C b5-x360 fetch origin x360
   git -C b5-x360 worktree add --detach <W> origin/x360
   ```

   Do not build in `b5-x360/` itself while a ledger recording may run there: the recorder
   fast-forwards it and compiles into its object cache.
2. The vendor submodules `vendor/EABase`, `vendor/EASTL`, `vendor/EAThread` (about a minute). With
   no network, clone them from `b5-x360`'s own checkouts, passing each URL with `-c` on the command
   line only:

   ```powershell
   git -C <W> -c protocol.file.allow=always -c submodule.vendor/EASTL.url=<b5-x360>/vendor/EASTL -c submodule.vendor/EABase.url=<b5-x360>/vendor/EABase -c submodule.vendor/EAThread.url=<b5-x360>/vendor/EAThread submodule update --init vendor/EABase vendor/EASTL vendor/EAThread
   ```

   Never `git config` inside the worktree: it writes the shared `.git/modules/b5-decomp/config`
   that every checkout of b5-decomp uses.
3. The generated include (seconds): copy `b5-x360/build/x360/generated/BrnLoadingScreenTextures.generated.inc`
   to `<W>/build/x360/generated/`, or regenerate it with `b5-x360/tools/extract_x360_loading_textures.py`.
4. Build (about 7 minutes at `--jobs 6`; the link takes about 30 s, the check a few seconds):

   ```powershell
   python -B <W>/tools/x360/build_xex.py --compile --jobs 6
   ```

   With objects already compiled at the same head, `--objects DIR` replaces `--compile`.
   `--allow-dirty` links a tree with tracked changes; the result is then not a build of any pushed
   commit, so never hand such a XEX on as one.

## What it does

- Compiles with `b5-x360/tools/build_x360.py` (the branch's flags, including the per-library
  `PATH_FLAGS`) plus `/showIncludes` and `/DCGS_MATCH_ASSERT_LOCATIONS=1`, into `<out>/objects/`.
- Links every tracked `src/` and `vendor/` `.c`/`.cpp` outside `pc/`, minus the permanent
  exclusions in `b5-x360/tools/x360/xex_link_exclusions.json` (each with its reason), minus every source
  another linked source `#include`s (the unity TUs' members, read from `/showIncludes`). Object
  order is the sorted source list.
- Linker: `/MACHINE:PPCBE /SUBSYSTEM:XBOX /ENTRY:mainCRTStartup /INCREMENTAL:NO /XEXCONFIG:<xml>`
  with the XDK libraries the script names. The linker runs `imagexex` itself, so `native-game.exe`
  is the XEX container; the script copies it to `default.xex`.
- XEX config: the title-id-only `<raw/><unencrypted/>` file
  `b5-x360/tools/x360/archive/artifacts/wave20/r161-execution-id-preflight/execution-id-raw.xml`
  (`--xex-config` to change it). The result is an unsigned, unencrypted basic XEX for an emulator
  or a dev kit; a retail console will not run it.
- Prepares `build/x360/tool-host/link.exe` when missing (`prepare_x360_linker.py`).
- Runs `b5-x360/tools/x360/verify_native_title_xex.py`: title id `0x45410806`, the 297 import thunks, and
  no differing byte outside the import ranges. A static check of the mapped image only; nothing
  is executed.

Inputs: the XDK from `[x360].xdk` in `build.config.toml` (or `--sdk`, `BRN_XDK`, `XEDK`), Python
3.11 or newer with `pefile`.

## Reading the result

`build/x360/xex/<commit-date>_<head12>/result.json` holds the head, the object count, the link return code and the
diagnostic counts; `diagnostics.json` lists every unresolved and duplicate symbol grouped by
source folder. A failed link writes no `default.xex`.

| Link failure | Usual cause | Fix |
|---|---|---|
| unresolved symbol with a `PBV` where the definition has `PBU` (or the reverse) | a forward declaration says `class` where the type is a `struct` (or the reverse) | declare it as DWARF does, in every header that forward-declares it |
| unresolved member with no body anywhere | a header-inline or template caller reaches a member the tree only declares | give it its evidenced body (DWARF lines, the DecFIGS build's inlined copy); never a stub or a trap |
| duplicate symbols from unity members | `/showIncludes` missing, so unity members were linked as well | rebuild with `--compile` (the script adds the flag) |
| a different object count from the last build | new unity TUs absorb their members | expected; not a failure |

## Traps

- `MSYS_NO_PATHCONV=1` when the command runs from Git Bash.
- The script refuses to overwrite an existing build folder; delete it or build another head.
- Builds go to the workflow checkout's `build/x360/xex/` (beside `build/game/`), with `latest/`
  holding the newest verified clean build; objects compile into `build/x360/xex/objects/`, which
  each `--compile` run rewrites for its own head.
- The image does not yet follow ARTIST's CRT/object order (`ARTIST_CRT_ORDER.json` in the archive).
  That is open work, not a reason to reorder by hand.
- Agents never launch the XEX, Xenia or any emulator. The maintainer tries it: a copy of the retail
  game folder with this `default.xex` in place of the original.
