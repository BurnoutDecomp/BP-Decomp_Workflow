#!/usr/bin/env python3
"""Bounded small-model worker runner, tier filtering, and pre-merge fidelity review packets.

Constrains weaker/cheaper models to a safe, bounded loop without raw git push/rebase access:
  - `filter_candidates`: selects small-model-safe functions (`--tier small`, `--tier assert-only`)
  - `work match try NAME`: enforces single-file edit radius, strict lint, compile + regression
    check, hard attempt / lint-failure caps with a byte-exact revert to the session's revert
    point (`--begin` before editing, else HEAD when the file is clean, else the accepted snapshot
    of an earlier exact function still uncommitted in the file; edits of unknown origin are
    refused, never overwritten), structured escalation tickets (`--escalate`), and optional patch
    export (`--save-patch`)
  - `work match review-packet`: assembles a compact diff + DWARF locals/calls + lint packet
    for a strong-model fidelity reviewer BEFORE pushing a batch to `x360`
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import artist as artist_mod  # noqa: E402
import check as check_mod  # noqa: E402
import coff  # noqa: E402
import compare as compare_mod  # noqa: E402
import dossier as dossier_mod  # noqa: E402
import dwarf  # noqa: E402
import ledger  # noqa: E402
import lint  # noqa: E402

ESCALATION_REASONS = ("needs_header", "needs_unity", "needs_alias", "dev_bug", "vmx", "stuck")


def _worker_dir(tree: Path) -> Path:
    d = tree / "build" / "x360" / "bytematch"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _state_path(tree: Path) -> Path:
    return _worker_dir(tree) / "worker_state.json"


def _log_path(tree: Path) -> Path:
    return _worker_dir(tree) / "worker_log.jsonl"


def _escalations_path(tree: Path) -> Path:
    return _worker_dir(tree) / "escalations.jsonl"


def _load_state(tree: Path) -> dict:
    p = _state_path(tree)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _save_state(tree: Path, state: dict) -> None:
    ledger.write_atomic(_state_path(tree), json.dumps(state, indent=1, sort_keys=True) + "\n")


def _append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")


def _is_assert_only_row(fn_row: dict) -> bool:
    """True when a nonmatching record row differs ONLY in `??_C@` string literal(s)."""
    if fn_row.get("status") != "nonmatching":
        return False
    if fn_row.get("size") != fn_row.get("artist_size"):
        return False
    if fn_row.get("calls_wrong") or fn_row.get("unknown_relocs") or fn_row.get("exception_scope_wrong"):
        return False
    dw = fn_row.get("data_wrong") or []
    if not dw:
        return False
    if not all("ours" in item and str(item.get("symbol", "")).startswith("??_C@") for item in dw):
        return False
    return fn_row.get("first_diff") == dw[0].get("at")


def filter_candidates(
    summary: dict,
    records: list[dict],
    *,
    tier: str = "small",
    min_score: float = 75.0,
    max_size: int = 800,
    area: str | None = None,
    prefix: str | None = None,
    log_path: Path | None = None,
    allow_unverified: bool = False,
    artist: artist_mod.Artist | None = None,
) -> list[dict]:
    """Select functions suitable for `tier` ('small' or 'assert-only') from the ledger."""
    seen: set[str] = set()
    if log_path and log_path.is_file():
        seen = {m.upper() for m in re.findall(r"\b(8[0-9A-Fa-f]{7})\b", log_path.read_text(encoding="utf-8", errors="replace"))}

    # Index detailed record rows by (source, artist_addr)
    detail: dict[tuple[str, str], dict] = {}
    for rec in records:
        src = rec["source"]
        for fn in rec.get("functions", ()):
            if fn.get("artist"):
                detail[(src, fn["artist"])] = fn

    area_names = summary.get("area_names", ())
    sources = summary.get("sources", ())
    out: list[dict] = []

    for row in summary.get("functions", ()):
        # columns: ["artist", "name", "size", "status", "score", "source", "stale", "area", "tu"]
        addr, name, size, status, score, src_idx, _stale, area_idx, _tu = row
        if status != "nonmatching" or addr in seen or src_idx < 0:
            continue
        source = sources[src_idx]
        if not source.endswith((".cpp", ".c")) or "/pc/" in source.lower() or source.startswith("src/pc/"):
            continue
        area_name = area_names[area_idx] if 0 <= area_idx < len(area_names) else ""
        if area and area.lower() not in area_name.lower():
            continue
        if prefix and not source.startswith(prefix):
            continue

        fn_detail = detail.get((source, addr), {})
        if tier == "assert-only":
            if not _is_assert_only_row(fn_detail):
                continue
        else:
            if not (min_score <= float(score) < 100.0):
                continue
            if size <= 0 or size > max_size:
                continue
            if not allow_unverified and fn_detail.get("calls_unverified", 0):
                continue
            if artist is not None:
                try:
                    words = coff.be_words(artist.bytes(int(addr, 16), size))
                    if dossier_mod.has_vmx128(words):
                        continue
                except KeyError:
                    pass

        out.append({
            "artist": addr,
            "name": name,
            "size": size,
            "score": float(score),
            "source": source,
            "area": area_name,
            "tier": tier,
            "data_wrong": fn_detail.get("data_wrong", []),
        })

    out.sort(key=lambda r: (-r["score"], r["size"], r["artist"]))
    return out


def _compute_line_diff(old_text: str, new_text: str) -> tuple[set[int], list[str], str]:
    """Compute (added_1based_lines, removed_lines, unified_diff) between two file versions."""
    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    udiff = "".join(difflib.unified_diff(old_lines, new_lines, fromfile="a/file", tofile="b/file", n=0))
    added: set[int] = set()
    removed: list[str] = []
    cur = 0
    for line in udiff.splitlines():
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            if m:
                cur = int(m.group(1))
        elif line.startswith("+") and not line.startswith("+++"):
            added.add(cur)
            cur += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed.append(line[1:])
    full_udiff = "".join(difflib.unified_diff(old_lines, new_lines, fromfile="a/file", tofile="b/file", n=3))
    return added, removed, full_udiff


def _dirty_tracked_files(tree: Path) -> list[str]:
    """Every changed path, new untracked files included: a worker that creates a header or a
    .cpp leaves its edit radius as surely as one that edits a second file (ignored paths, such
    as build/, are not listed)."""
    res = subprocess.run(
        ["git", "-C", str(tree), "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"],
        capture_output=True, text=True, check=True,
    )
    out = []
    for line in res.stdout.splitlines():
        if len(line) >= 4:
            path = line[3:].strip()
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            out.append(path.replace("\\", "/"))
    return out


def evaluate_try_step(
    *,
    source: str,
    baseline_text: str,
    current_text: str,
    dirty_files: list[str],
    state: dict,
    max_attempts: int = 5,
    max_lint_fails: int = 2,
    profile: str = "strict",
    scope_patterns: list[str] | None = None,
    dwarf_root: Path | str | None = None,
    unity_tu: str | None = None,
) -> tuple[str, dict, list[lint.Violation]]:
    """Pure pre-compile guardrails for one `try` step: edit-radius, lint, and budget accounting.

    Returns (action, updated_state, violations) where action is one of:
      'proceed' | 'edit_radius' | 'lint_fail' | 'auto_revert_lint'
    """
    state = dict(state)
    other_dirty = [f for f in dirty_files if f.lower() != source.lower()]
    if other_dirty:
        return "edit_radius", state, [lint.Violation(
            other_dirty[0], 1, "edit_radius_violation", "error",
            f"small-model worker may only modify `{source}`; found dirty: {', '.join(other_dirty[:5])}",
        )]

    added, removed, _ = _compute_line_diff(baseline_text, current_text)
    violations = lint.lint_file_diff(
        source, current_text, added, removed,
        profile=profile, scope_patterns=scope_patterns, dwarf_root=dwarf_root, unity_tu=unity_tu,
    )
    if violations:
        state["attempts"] = int(state.get("attempts", 0)) + 1
        state["consecutive_lint_fails"] = int(state.get("consecutive_lint_fails", 0)) + 1
        if state["consecutive_lint_fails"] >= max_lint_fails or state["attempts"] >= max_attempts:
            return "auto_revert_lint", state, violations
        return "lint_fail", state, violations

    state["attempts"] = int(state.get("attempts", 0)) + 1
    state["consecutive_lint_fails"] = 0
    return "proceed", state, []


def _revert_source(tree: Path, source: str, baseline: bytes) -> None:
    """Put the source back to the session's revert point, byte for byte (encoding, line endings
    and every byte that is not UTF-8 included)."""
    (tree / source).write_bytes(baseline)


def _safe_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")[:64] or "fn"


def _stable_name(text: str) -> str:
    """A file name for `text` that two long paths with the same prefix cannot share."""
    return f"{_safe_filename(text)[:48]}-{hashlib.sha1(text.encode('utf-8')).hexdigest()[:12]}"


def _baseline_path(tree: Path, key: str) -> Path:
    return _worker_dir(tree) / "baselines" / f"{_stable_name(key)}.bin"


def _accepted_paths(tree: Path, source: str) -> tuple[Path, Path]:
    stem = _worker_dir(tree) / "accepted" / _stable_name(source)
    return stem.with_suffix(".bin"), stem.with_suffix(".json")


def _head_bytes(tree: Path, source: str) -> bytes | None:
    res = subprocess.run(["git", "-C", str(tree), "show", f"HEAD:{source}"], capture_output=True)
    return res.stdout if res.returncode == 0 else None


def _head_commit(tree: Path) -> str:
    res = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else ""


def save_accepted(tree: Path, source: str, data: bytes, head_commit: str) -> None:
    """Remember the file as it stood when a function in it went exact (still uncommitted: workers
    do not commit), so the next session in the same file reverts to it and not to HEAD."""
    blob, meta = _accepted_paths(tree, source)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(data)
    meta.write_text(json.dumps({"source": source, "head": head_commit,
                                "sha256": hashlib.sha256(data).hexdigest()}) + "\n", encoding="utf-8")


def load_accepted(tree: Path, source: str, head_commit: str, head: bytes | None) -> bytes | None:
    """The accepted snapshot of `source`, while it still describes this checkout: saved at the
    current HEAD, or already committed as it is. A snapshot from before a rebase is not used."""
    blob, meta = _accepted_paths(tree, source)
    if not (blob.is_file() and meta.is_file()):
        return None
    data = blob.read_bytes()
    info = json.loads(meta.read_text(encoding="utf-8"))
    if info.get("sha256") != hashlib.sha256(data).hexdigest():
        return None
    if info.get("head") == head_commit or data == head:
        return data
    return None


def session_baseline(current: bytes, head: bytes | None, accepted: bytes | None, *,
                     begin: bool) -> tuple[bytes | None, str]:
    """The bytes a new `try` session reverts to, and where they came from.

    `--begin` snapshots the file as it is (run it before editing). Otherwise a file equal to HEAD,
    or a file with no HEAD version, is its own revert point; a file that differs from HEAD reverts
    to the accepted snapshot of an earlier exact function in it. Anything else holds edits of
    unknown origin, and there is no safe revert point: None (the caller refuses to start).
    """
    if begin:
        return current, "begin"
    if head is None:
        return current, "new_file"
    if current == head:
        return head, "head"
    if accepted is not None:
        return accepted, "accepted"
    return None, "unknown"


def _read_baseline(tree: Path, key: str, st: dict) -> bytes:
    path = _baseline_path(tree, key)
    data = path.read_bytes() if path.is_file() else None
    if data is None or hashlib.sha256(data).hexdigest() != st.get("baseline_sha256"):
        raise SystemExit(f"{key}: the session's revert point is missing or damaged ({path}); "
                         "nothing was reverted. Check the file by hand, then `--reset`.")
    return data


def _drop_session(tree: Path, all_state: dict, key: str) -> None:
    all_state.pop(key, None)
    _baseline_path(tree, key).unlink(missing_ok=True)


def _check_compiled(index: dict, sources: list[str], committed: dict, artist, strict_verify: bool,
                    *, measure=None, categories=None):
    """The regression check over `sources`: each one that compiled is measured, and each one that
    did not is a compile failure, so a dependent that breaks can never pass silently."""
    if measure is None:
        import bytematch
        measure = bytematch.measure_object
    measured, failed = {}, {}
    for src in sources:
        entry = index.get(src) or {}
        if entry.get("passed"):
            measured[src] = measure(entry["object"], artist)
        else:
            failed[src] = entry.get("errors") or ["not compiled"]
    return check_mod.evaluate_results(
        measured, committed,
        universe_categories=check_mod._universe_categories() if categories is None else categories,
        compile_failures=failed,
        strict_verify=strict_verify,
    )


def try_cmd(args) -> int:
    import bytematch

    tree = bytematch.need_tree(args)
    artist = artist_mod.Artist()
    want = artist_mod.normal_name(args.name)
    addresses = artist.by_name.get(want) or (
        [int(args.name, 16)] if re.fullmatch(r"(0x)?[0-9a-fA-F]{8}", args.name) else []
    )
    if not addresses:
        raise SystemExit(f"{args.name}: no ARTIST function by that name")
    addresses = artist.for_source(addresses, args.source)
    if not addresses:
        raise SystemExit(f"{args.source} is not the registered owner of {args.name}")
    address = addresses[0]
    addr_hex = f"{address:08X}"
    name = artist.name_at(address) or args.name

    source = args.source
    if source is None:
        for rec in ledger.load_records():
            if any(fn.get("artist") == addr_hex for fn in rec.get("functions", ())):
                source = rec["source"]
                break
    if source is None:
        raise SystemExit(f"{name}: no record names its source; pass --source src/...cpp")
    source = source.replace("\\", "/")
    src_path = tree / source
    if not src_path.is_file():
        raise SystemExit(f"{src_path}: source file does not exist")

    all_state = _load_state(tree)
    key = f"{addr_hex}:{source}"

    if args.reset:
        _drop_session(tree, all_state, key)
        _save_state(tree, all_state)
        print(f"reset worker state for {addr_hex} {name} [{source}]")
        return 0

    current = src_path.read_bytes()
    if key not in all_state:
        # The revert point is the file before this function's edits, never simply HEAD: an
        # earlier exact function in the same file may still be uncommitted.
        head = _head_bytes(tree, source)
        accepted = load_accepted(tree, source, _head_commit(tree), head)
        baseline, origin = session_baseline(current, head, accepted, begin=getattr(args, "begin", False))
        if baseline is None:
            print(f"REFUSED {addr_hex} {name}: {source} differs from HEAD by edits no recorded session "
                  "made, so there is no safe revert point. Run `work match try NAME --begin` BEFORE "
                  "editing (it snapshots the file), or commit / save the earlier work first. "
                  "Nothing was changed.")
            return 2
        bpath = _baseline_path(tree, key)
        bpath.parent.mkdir(parents=True, exist_ok=True)
        bpath.write_bytes(baseline)
        all_state[key] = {
            "artist": addr_hex,
            "name": name,
            "source": source,
            "attempts": 0,
            "consecutive_lint_fails": 0,
            "best_score": 0.0,
            "baseline_origin": origin,
            "baseline_sha256": hashlib.sha256(baseline).hexdigest(),
        }
        _save_state(tree, all_state)
        if getattr(args, "begin", False):
            print(f"session opened for {addr_hex} {name} [{source}]: revert point = the file as it is now")
            return 0
    elif getattr(args, "begin", False):
        raise SystemExit(f"a session is already open for {addr_hex} {name} [{source}]: finish it or `--reset` first")

    st = all_state[key]
    baseline = _read_baseline(tree, key, st)
    baseline_text = baseline.decode("utf-8", errors="replace")

    if args.escalate:
        _revert_source(tree, source, baseline)
        ticket = {
            "event": "ESCALATE",
            "artist": addr_hex,
            "name": name,
            "source": source,
            "category": args.escalate,
            "reason": args.reason or "",
            "attempts": st["attempts"],
            "best_score": st["best_score"],
            "at": ledger.now_iso(),
        }
        _append_jsonl(_escalations_path(tree), ticket)
        _append_jsonl(_log_path(tree), ticket)
        _drop_session(tree, all_state, key)
        _save_state(tree, all_state)
        print(json.dumps(ticket, indent=1) if args.json else
              f"ESCALATED {addr_hex} {name} ({args.escalate}): reverted {source}. {args.reason or ''}")
        return 0

    current_text = current.decode("utf-8", errors="replace")
    scope_file = args.scope_file or (tree / ".lane-scope" if (tree / ".lane-scope").is_file() else None)
    scope_patterns = lint.load_scope_patterns(scope_file)
    unity_tus = dwarf.find_unity_tu(source, tree)
    action, st, violations = evaluate_try_step(
        source=source,
        baseline_text=baseline_text,
        current_text=current_text,
        dirty_files=_dirty_tracked_files(tree),
        state=st,
        max_attempts=args.max_attempts,
        max_lint_fails=args.max_lint_fails,
        profile=args.profile,
        scope_patterns=scope_patterns,
        dwarf_root=args.dwarf_dir,
        unity_tu=(unity_tus[0] if unity_tus else None),
    )

    if action == "edit_radius":
        print(lint.format_violations(violations))
        return 2

    if action == "auto_revert_lint":
        _revert_source(tree, source, baseline)
        row = {
            "event": "STUCK", "cause": "lint_limit", "artist": addr_hex, "name": name,
            "source": source, "attempts": st["attempts"], "best_score": st["best_score"],
            "violations": [v.to_dict() for v in violations], "at": ledger.now_iso(),
        }
        _append_jsonl(_log_path(tree), row)
        _drop_session(tree, all_state, key)
        _save_state(tree, all_state)
        print(lint.format_violations(violations))
        print(f"AUTO-REVERTED {source}: exceeded lint/attempt limit ({st['attempts']}/{args.max_attempts}). Move on.")
        return 4

    if action == "lint_fail":
        all_state[key] = st
        _save_state(tree, all_state)
        print(lint.format_violations(violations))
        print(f"attempt {st['attempts']}/{args.max_attempts} (lint fail {st['consecutive_lint_fails']}/{args.max_lint_fails}): fix lint violations before retrying.")
        return 2

    # Compile and check the target, with its unity TU(s) on every attempt under --with-unity.
    # An EXACT is accepted only once the unity TUs have compiled and checked too (below).
    xdk = bytematch.need_xdk(args)
    unity_list = [u for u in unity_tus if u != source]
    compile_list = [source] + (unity_list if args.with_unity else [])
    index = bytematch.compile_sources(tree, xdk, compile_list, jobs=min(4, len(compile_list)))
    entry = index.get(source)
    if not entry or not entry.get("passed"):
        all_state[key] = st
        _save_state(tree, all_state)
        errs = (entry or {}).get("errors", ["compile failed"])
        if st["attempts"] >= args.max_attempts:
            _revert_source(tree, source, baseline)
            _append_jsonl(_log_path(tree), {
                "event": "STUCK", "cause": "compile_fail_limit", "artist": addr_hex, "name": name,
                "source": source, "attempts": st["attempts"], "errors": errs, "at": ledger.now_iso(),
            })
            _drop_session(tree, all_state, key)
            _save_state(tree, all_state)
            print("COMPILE FAIL:\n  " + "\n  ".join(errs))
            print(f"AUTO-REVERTED {source}: reached attempt limit ({st['attempts']}/{args.max_attempts}).")
            return 4
        print("COMPILE FAIL:\n  " + "\n  ".join(errs))
        print(f"attempt {st['attempts']}/{args.max_attempts}")
        return 1

    # Measure compiled objects & check regressions
    committed = {r["source"]: r for r in ledger.load_records()}
    chk = _check_compiled(index, compile_list, committed, artist, args.strict_verify)

    # Locate target function result
    addresses = [a for a in addresses if artist.accepts_object(a, entry["object"])]
    if not addresses:
        raise SystemExit(f"{source} did not build the registered object for {name}")
    obj = coff.read_object(entry["object"])
    fns = [f for f in obj.functions() if artist_mod.normal_name(artist_mod.demangle(f.symbol)) == artist_mod.normal_name(name)]
    if not fns:
        print(f"ERROR: {source} no longer defines {name}!")
        if st["attempts"] >= args.max_attempts:
            _revert_source(tree, source, baseline)
            _drop_session(tree, all_state, key)
            _save_state(tree, all_state)
            return 4
        all_state[key] = st
        _save_state(tree, all_state)
        return 1

    best = None
    for fn in fns:
        for addr_c in addresses:
            sz_c, _ = artist.size(addr_c)
            if sz_c:
                res = compare_mod.compare(fn, obj, artist, addr_c, sz_c)
                if best is None or (res.status == "exact", res.score) > (best[0].status == "exact", best[0].score):
                    best = (res, fn, addr_c, sz_c)
    res, fn, address, size = best
    # The ARTIST function the comparison matched, which for an ambiguous name need not be the
    # address the session started from (`addr_hex`, which keys the session state).
    matched_hex = f"{address:08X}"
    st["best_score"] = max(float(st.get("best_score", 0.0)), float(res.score))

    pending_unity = [u for u in unity_list if u not in compile_list]
    if res.status == "exact" and chk.passed and pending_unity:
        # ARTIST links the unity build, so its objects decide: a unity that fails to compile, or
        # loses an exact function, rejects the EXACT.
        index = bytematch.compile_sources(tree, xdk, pending_unity, jobs=min(4, len(pending_unity)))
        compile_list = compile_list + pending_unity
        chk = _check_compiled(index, compile_list, committed, artist, args.strict_verify)

    if res.status == "exact" and chk.passed:
        patch_file = None
        if args.save_patch:
            args.save_patch.mkdir(parents=True, exist_ok=True)
            _, _, udiff = _compute_line_diff(baseline_text, current_text)
            udiff = udiff.replace("a/file", f"a/{source}").replace("b/file", f"b/{source}")
            patch_file = args.save_patch / f"{matched_hex}_{_safe_filename(name)}.patch"
            patch_file.write_text(udiff, encoding="utf-8", newline="\n")
        row = {
            "event": "EXACT", "artist": matched_hex, "name": artist.name_at(address) or name, "size": size,
            "source": source, "attempts": st["attempts"],
            "calls_unverified": res.calls_unverified, "data_unchecked": res.data_unchecked,
            "patch": str(patch_file) if patch_file else None, "at": ledger.now_iso(),
        }
        _append_jsonl(_log_path(tree), row)
        # The exact edit stays uncommitted: the next session in this file reverts to it.
        save_accepted(tree, source, current, _head_commit(tree))
        _drop_session(tree, all_state, key)
        _save_state(tree, all_state)
        if args.json:
            print(json.dumps(row, indent=1))
        else:
            print(f"EXACT {matched_hex} ({size} B) {row['name']} [{source}] in {st['attempts']} attempt(s)!")
            if chk.needs_review:
                print(check_mod.format_report(chk, quiet=True))
            if patch_file:
                print(f"saved patch: {patch_file}")
        return 0

    # Build diagnostics for feedback
    ours_words = coff.be_words(fn.code)
    theirs_words = coff.be_words(artist.bytes(address, size))
    masks, _ = compare_mod._field_masks(fn, len(ours_words))
    a_tok = compare_mod.ours_tokens(fn, obj, ours_words, masks)
    b_tok = compare_mod.artist_tokens(theirs_words, address, size, artist)
    left = bytematch.disassemble(ours_words, 0)
    right = bytematch.disassemble(theirs_words, address)
    relocs = {r.offset // 4: compare_mod.symbol_name(obj, r.symbol) for r in fn.relocs if r.type not in (0x00, 0x12)}
    for idx_w, sym in relocs.items():
        left[idx_w] += f"  -> {artist_mod.demangle(sym)}"
    for idx_w, w in enumerate(theirs_words):
        if w >> 26 == 18:
            target = compare_mod.branch_target(w, address + 4 * idx_w, 0x03FFFFFC)
            if not address <= target < address + size:
                right[idx_w] += f"  -> {artist.name_at(target) or 'sub_%08X' % target}"
    diags = dossier_mod.diagnose_diff(ours_words, theirs_words, left, right, res, ours_tokens=a_tok, theirs_tokens=b_tok)

    if st["attempts"] >= args.max_attempts:
        _revert_source(tree, source, baseline)
        row = {
            "event": "STUCK", "cause": "attempt_limit", "artist": matched_hex, "name": artist.name_at(address) or name,
            "source": source, "attempts": st["attempts"], "score": res.score,
            "best_score": st["best_score"], "diagnostics": diags,
            "regressions": chk.regressions, "at": ledger.now_iso(),
        }
        _append_jsonl(_log_path(tree), row)
        _drop_session(tree, all_state, key)
        _save_state(tree, all_state)
        print(f"STUCK {matched_hex} {row['name']}: score {res.score} (best {st['best_score']}).")
        for h in diags:
            print(f"  [{h['kind']}] {h['detail']}")
        if not chk.passed:
            print(check_mod.format_report(chk, quiet=True))
        print(f"AUTO-REVERTED {source}: reached attempt limit ({st['attempts']}/{args.max_attempts}). Move on.")
        return 4

    all_state[key] = st
    _save_state(tree, all_state)
    print(f"{name}  ARTIST {matched_hex} ({len(fn.code)}/{size} B)  {res.status} {res.score}  [attempt {st['attempts']}/{args.max_attempts}]")
    if not chk.passed:
        print(check_mod.format_report(chk, quiet=True))
    for h in diags:
        loc = f" @ {h['at']}" if h.get("at") else ""
        print(f"  DIAG [{h['kind']}{loc}]: {h['detail']}")
    sm = difflib.SequenceMatcher(None, a_tok, b_tok, autojunk=False)
    shown = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        for k in range(max(i2 - i1, j2 - j1)):
            if shown >= 120:
                print("  ... (diff truncated at 120 lines)")
                return 1
            l = f"{4 * (i1 + k):04X} {left[i1 + k]}" if i1 + k < i2 else ""
            r = f"{address + 4 * (j1 + k):08X} {right[j1 + k]}" if j1 + k < j2 else ""
            mark = "  " if tag == "equal" else ("~ " if tag == "replace" else ("- " if not l else "+ "))
            print(f"{mark}{l[:52]:<52} | {r}")
            shown += 1
    return 1


def build_review_packet(
    tree: Path,
    *,
    base: str | None = None,
    head: str = "HEAD",
    profile: str = "standard",
    dwarf_dir: Path | None = None,
    max_diff_lines_per_file: int = 160,
) -> str:
    """Assemble a compact pre-merge fidelity review packet pairing diffs with lint & DWARF ground truth."""
    if base is None:
        res = subprocess.run(["git", "-C", str(tree), "merge-base", head, "origin/x360"],
                             capture_output=True, text=True)
        base = res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else f"{head}~1"

    commits = subprocess.run(
        ["git", "-C", str(tree), "log", "--oneline", f"{base}..{head}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout.splitlines()

    diff_u0 = subprocess.run(
        ["git", "-C", str(tree), "diff", "-U0", "--no-color", base, head],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    ).stdout
    parsed = lint.parse_unified_diff(diff_u0)
    droot = dwarf.find_dwarfdump_root(dwarf_dir)

    lines = [
        f"# Pre-merge byte-match fidelity review packet (`{base[:12]}..{head}`)",
        "",
        "## Reviewer checklist (R0-R8)",
        "- **R1 (no hand expansion):** no helper body written out in a caller to imitate inlining.",
        "- **R2 (D20 locals & scopes):** every added local or `{ }` block in DWARF-covered functions appears in the DWARF Allowed Locals below.",
        "- **R3 (no fabricated stores):** no dead/duplicate statements ARTIST does not emit.",
        "- **R4 (no invented files/headers):** all types/methods live in their DWARF/SDK homes.",
        "- **R5 (DWARF constants kept):** no DWARF-named `KAC_`/`KF_`/`KI_` constants deleted to steer codegen.",
        "- **R6 (no undocumented behaviour/assert edits):** every logic or assert change matches ARTIST.",
        "- **R7/R8 (D18/constants):** float constants cite ARTIST `0x82......`; no unexplained commutative flips.",
        "",
        f"## Commits ({len(commits)})",
    ]
    for c in commits[:30]:
        lines.append(f"- `{c}`")
    lines.append("")

    total_violations = 0
    for rel, (added, removed, is_new) in sorted(parsed.items()):
        blob = subprocess.run(
            ["git", "-C", str(tree), "show", f"{head}:{rel}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if blob.returncode != 0:
            lines.append(f"## `{rel}` *(deleted)*\n")
            continue
        text = blob.stdout
        unities = dwarf.find_unity_tu(rel, tree)
        viols = lint.lint_file_diff(
            rel, text, added, removed,
            is_new_file=is_new, profile=profile, dwarf_root=droot,
            unity_tu=(unities[0] if unities else None),
        )
        total_violations += len(viols)
        lines.append(f"## `{rel}` (+{len(added)} / -{len(removed)} lines) — lint: {'PASS' if not viols else f'FAIL ({len(viols)})'}")
        for v in viols:
            lines.append(f"- **LINT [{v.rule}]** line {v.line}: {v.message}")

        # List DWARF ground truth for each touched function
        if droot is not None and Path(rel).suffix.lower() in lint.SOURCE_SUFFIXES:
            masked = lint.mask_code(text)
            for fn_name, s_ln, e_ln, _ in lint._find_enclosing_functions(masked):
                if not any(s_ln <= ln <= e_ln for ln in added):
                    continue
                d_entries = dwarf.lookup_function(
                    fn_name, source_rel=rel, unity_tu=(unities[0] if unities else None), dwarf_root=droot,
                )
                if d_entries:
                    allowed = sorted(set().union(*(d.allowed_local_names for d in d_entries)))
                    calls = d_entries[0].calls[:15]
                    lines.append(f"- **Touched `{fn_name}`** — DWARF locals: `{allowed}`; calls: `{calls}`")
                else:
                    lines.append(f"- **Touched `{fn_name}`** — *(no DecFIGS DWARF entry)*")

        fdiff = subprocess.run(
            ["git", "-C", str(tree), "diff", "-U3", "--no-color", base, head, "--", rel],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        ).stdout.splitlines()
        lines.append("```diff")
        lines.extend(fdiff[:max_diff_lines_per_file])
        if len(fdiff) > max_diff_lines_per_file:
            lines.append(f"... ({len(fdiff) - max_diff_lines_per_file} more lines omitted)")
        lines.append("```")
        lines.append("")

    lines.insert(2, f"- **Files changed:** {len(parsed)} | **Static lint violations:** {total_violations}")
    return "\n".join(lines) + "\n"


def review_packet_cmd(args) -> int:
    import bytematch

    tree = bytematch.need_tree(args)
    packet = build_review_packet(
        tree, base=args.base, head=args.head, profile=args.profile, dwarf_dir=args.dwarf_dir,
    )
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(packet, encoding="utf-8", newline="\n")
        print(f"wrote review packet: {args.out}")
    else:
        print(packet)
    return 0
