#!/usr/bin/env python3
"""Regression, dependent, symbol-vanishing and SDK-reimplementation gate (`work match check`).

Promotes the campaign's `bmcheck.py` and `global_check.py` into a first-class gate:
  - resolves every dependent of changed headers AND unity TUs including changed `.cpp`s;
  - optionally runs `lint.py` first (`--lint`) to fail fast before compiling;
  - compiles with the XDK (`CGS_MATCH_ASSERT_LOCATIONS=1`) and measures every object;
  - checks per-object regressions AND global address survival (refusing `(no longer defined)`
    renames/deletions unless another object still holds that ARTIST address exact);
  - blocks newly introduced implementations of `sdk`-category functions, except an exact copy
    of one that at least SHARED_SDK_MIN_HOLDERS committed records already hold exact: that is
    the compiler emitting an SDK header inline out of line (a COMDAT such as the vector
    constructor iterator), not a hand rewrite of an XDK library function;
  - flags newly exact functions whose `calls_unverified` or `data_unchecked` grew.

Usage:
  work match check SRC... | --header H... | --changed [--lint] [--profile standard|strict]
                   [--strict-verify] [--no-compile] [--jobs N] [--json]
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import dwarf  # noqa: E402
import ledger  # noqa: E402
import lint  # noqa: E402

REPO = ledger.REPO

# An XDK library function is linked from one archive member, so committed records never hold it
# exact in many objects. A header inline the compiler emits out of line wherever it is used is
# exact in many. Maintainer decision 2026-12-17: an exact copy of such a shared SDK function is
# not a reimplementation.
SHARED_SDK_MIN_HOLDERS = 10


@dataclass
class CheckReport:
    checked_sources: int = 0
    exact_now: int = 0
    gains: list[dict] = field(default_factory=list)
    regressions: list[dict] = field(default_factory=list)
    moved: list[dict] = field(default_factory=list)
    sdk_reimpls: list[dict] = field(default_factory=list)
    sdk_shared: list[dict] = field(default_factory=list)
    needs_review: list[dict] = field(default_factory=list)
    compile_failures: list[dict] = field(default_factory=list)
    lint_violations: list[dict] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not (self.regressions or self.sdk_reimpls or self.compile_failures or self.lint_violations)

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "checked_sources": self.checked_sources,
            "exact_now": self.exact_now,
            "gains": self.gains,
            "regressions": self.regressions,
            "moved": self.moved,
            "sdk_reimpls": self.sdk_reimpls,
            "sdk_shared": self.sdk_shared,
            "needs_review": self.needs_review,
            "compile_failures": self.compile_failures,
            "lint_violations": self.lint_violations,
        }


def find_dependents(headers: list[str], trees: list[Path], load_index_fn) -> list[str]:
    wanted = {h.replace("\\", "/").lower() for h in headers}
    out = set()
    for tree in trees:
        index = load_index_fn(tree)
        for source, entry in index.items():
            incs = {i.replace("\\", "/").lower() for i in entry.get("includes", ())}
            if incs & wanted or source.lower() in wanted:
                out.add(source)
    return sorted(out)


def evaluate_results(
    measured_by_source: dict[str, list[dict]],
    committed_records: dict[str, dict],
    *,
    universe_categories: dict[str, str] | None = None,
    compile_failures: dict[str, list[str]] | None = None,
    strict_verify: bool = False,
) -> CheckReport:
    """Pure comparison of newly measured object rows against committed ledger records."""
    report = CheckReport(checked_sources=len(measured_by_source) + len(compile_failures or {}))
    cats = universe_categories or {}

    for src, errs in sorted((compile_failures or {}).items()):
        report.compile_failures.append({"source": src, "errors": errs})

    # How many committed records hold each sdk-category address exact (see SHARED_SDK_MIN_HOLDERS),
    # and under which decorated symbols.
    sdk_holders: dict[str, int] = {}
    sdk_symbols: dict[str, set[str]] = {}
    for rec in committed_records.values():
        for row in rec.get("functions", ()):
            addr = row.get("artist")
            if row.get("status") == "exact" and cats.get(addr) == "sdk":
                sdk_holders[addr] = sdk_holders.get(addr, 0) + 1
                if row.get("symbol"):
                    sdk_symbols.setdefault(addr, set()).add(row["symbol"])

    # Global exact addresses across unaffected committed records + newly measured objects
    surviving_exact: dict[str, set[str]] = {}
    for src, rec in committed_records.items():
        if src in measured_by_source or src in (compile_failures or {}):
            continue
        for row in rec.get("functions", ()):
            if row.get("status") == "exact" and row.get("artist"):
                surviving_exact.setdefault(row["artist"], set()).add(src)
    for src, rows in measured_by_source.items():
        for row in rows:
            if row.get("status") == "exact" and row.get("artist"):
                surviving_exact.setdefault(row["artist"], set()).add(src)

    for source in sorted(measured_by_source):
        rows = [r for r in measured_by_source[source] if r.get("status") != "unpaired"]
        new_symbols = {r.get("symbol") for r in measured_by_source[source] if r.get("symbol")}
        old_rows = committed_records.get(source, {}).get("functions", ())
        old_by_key = {(r.get("artist"), r.get("name")): r for r in old_rows if r.get("artist")}
        old_addrs = {r.get("artist") for r in old_rows if r.get("artist")}
        new_by_key = {(r.get("artist"), r.get("name")): r for r in rows if r.get("artist")}

        for (addr, name), row in sorted(new_by_key.items()):
            prev = old_by_key.get((addr, name))
            was_exact = prev is not None and prev.get("status") == "exact"

            # SDK reimplementation guard (ratcheted: only blocks NEW definitions of sdk functions)
            if cats.get(addr) == "sdk" and addr not in old_addrs:
                holders = sdk_holders.get(addr, 0)
                # A different decorated symbol is another overload of the same header inline that
                # the measurer paired to this address by name: not a definition of this function.
                other_overload = bool(row.get("symbol")) and bool(sdk_symbols.get(addr)) \
                    and row["symbol"] not in sdk_symbols[addr]
                if holders >= SHARED_SDK_MIN_HOLDERS and (row.get("status") == "exact" or other_overload):
                    report.sdk_shared.append({
                        "artist": addr, "name": name, "source": source, "holders": holders,
                        **({"other_overload": row["symbol"]} if other_overload else {}),
                    })
                else:
                    report.sdk_reimpls.append({
                        "artist": addr, "name": name, "source": source,
                        "reason": "ARTIST function is provided by an XDK library (`sdk`); link it, never rewrite it",
                    })

            if row.get("status") == "exact":
                report.exact_now += 1
                if not was_exact:
                    report.gains.append({
                        "artist": addr, "size": row.get("size", 0), "name": name, "source": source,
                    })
                    unv = int(row.get("calls_unverified", 0) or 0)
                    unc = int(row.get("data_unchecked", 0) or 0)
                    prev_unv = int(prev.get("calls_unverified", 0) or 0) if prev else 0
                    prev_unc = int(prev.get("data_unchecked", 0) or 0) if prev else 0
                    if unv > 0 or (prev is not None and unc > prev_unc):
                        item = {
                            "artist": addr, "name": name, "source": source,
                            "calls_unverified": unv, "data_unchecked": unc,
                            "reason": "exact match still has unverified call(s) or grew unchecked data refs",
                        }
                        report.needs_review.append(item)
                        if strict_verify:
                            report.regressions.append({
                                "artist": addr, "name": name, "source": source,
                                "score": row.get("score", 100.0),
                                "kind": "strict_verify_unverified",
                                "detail": f"calls_unverified={unv}, data_unchecked={unc}",
                            })
            elif was_exact:
                # The object no longer defines the decorated symbol the record held exact; the measurer
                # paired another overload of the same name to the address instead. That is the
                # "no longer defined" case below in disguise: moved if another object still holds it.
                old_sym = prev.get("symbol")
                replaced = bool(old_sym) and bool(row.get("symbol")) and row["symbol"] != old_sym \
                    and old_sym not in new_symbols
                holders = sorted(surviving_exact.get(addr, ()))
                if replaced and holders:
                    report.moved.append({
                        "artist": addr, "name": name, "source": source, "held_by": holders[:3],
                        "other_overload": row["symbol"],
                    })
                else:
                    report.regressions.append({
                        "artist": addr, "name": name, "source": source,
                        "score": row.get("score", 0.0), "kind": "regressed",
                    })

        for (addr, name), prev in sorted(old_by_key.items()):
            if (addr, name) not in new_by_key and prev.get("status") == "exact":
                holders = sorted(surviving_exact.get(addr, ()))
                if holders:
                    report.moved.append({
                        "artist": addr, "name": name, "source": source, "held_by": holders[:3],
                    })
                else:
                    report.regressions.append({
                        "artist": addr, "name": name, "source": source,
                        "score": 0.0, "kind": "no_longer_defined",
                        "detail": "no other object holds this ARTIST address exact",
                    })

    return report


def format_report(report: CheckReport, *, quiet: bool = False) -> str:
    lines: list[str] = []
    if report.lint_violations:
        lines.append(f"LINT FAILED: {len(report.lint_violations)} violation(s)")
        for v in report.lint_violations[:25]:
            lines.append(f"  [{v['rule']}] {v['path']}:{v['line']}: {v['message']}")
    if not quiet:
        for g in report.gains:
            lines.append(f"GAIN        {g['artist']}  {g['size']:>6} B  {g['name']}  [{g['source']}]")
        for m in report.moved:
            lines.append(f"MOVED       {m['artist']}  (still exact in {m['held_by'][0]})  {m['name']}  [{m['source']}]")
    for r in report.regressions:
        if r.get("kind") == "no_longer_defined":
            lines.append(f"REGRESSION  {r['artist']}  (no longer defined)  {r['name']}  [{r['source']}]")
        elif r.get("kind") == "strict_verify_unverified":
            lines.append(f"UNVERIFIED  {r['artist']}  ({r['detail']})  {r['name']}  [{r['source']}]")
        else:
            lines.append(f"REGRESSION  {r['artist']}  {r['score']:5.1f}  {r['name']}  [{r['source']}]")
    for s in report.sdk_reimpls:
        lines.append(f"SDK REIMPL  {s['artist']}  {s['name']}  [{s['source']}]")
    if not quiet:
        for s in report.sdk_shared:
            lines.append(f"SDK SHARED  {s['artist']}  (exact in {s['holders']} records)  {s['name']}  [{s['source']}]")
    for n in report.needs_review:
        lines.append(f"NEEDS REVIEW {n['artist']}  (calls_unverified={n['calls_unverified']}, data_unchecked={n['data_unchecked']})  {n['name']}  [{n['source']}]")
    for c in report.compile_failures:
        lines.append(f"COMPILE FAIL {c['source']}: {c['errors']}")
    lines.append(
        f"checked {report.checked_sources} objects: {report.exact_now} exact, {len(report.gains)} gained, "
        f"{len(report.regressions)} regressed, {len(report.sdk_reimpls)} sdk_reimpl, "
        f"{len(report.compile_failures)} failed to compile"
        + (f", {len(report.needs_review)} needs_review" if report.needs_review else "")
    )
    return "\n".join(lines)


def _universe_categories() -> dict[str, str]:
    if not ledger.UNIVERSE.is_file():
        return {}
    uni = ledger.load_universe()
    return {row[0]: row[3] for row in uni.get("functions", ())}


def run_check(
    tree: Path,
    *,
    sources: list[str] | None = None,
    headers: list[str] | None = None,
    changed: bool = False,
    run_lint: bool = False,
    profile: str = "standard",
    scope_file: Path | None = None,
    dwarf_dir: Path | None = None,
    strict_verify: bool = False,
    no_compile: bool = False,
    jobs: int = 8,
    xdk: Path | None = None,
) -> CheckReport:
    import bytematch
    from artist import Artist

    if run_lint:
        violations = lint.lint_git_diff(
            tree, staged=False, profile=profile, scope_file=scope_file, dwarf_root=dwarf_dir,
        )
        if violations:
            return CheckReport(lint_violations=[v.to_dict() for v in violations])

    xdk_path = None if no_compile else (xdk or bytematch.need_xdk(argparse.Namespace(xdk=None)))
    trees = [tree]
    for cand in (REPO / "b5-x360", dwarf._main_repo_root(REPO) / "b5-x360"):
        if cand.is_dir() and cand.resolve() not in {t.resolve() for t in trees}:
            trees.append(cand)

    src_list = [s.replace("\\", "/") for s in (sources or ())]
    hdr_list = [h.replace("\\", "/") for h in (headers or ())]
    if changed:
        base_res = subprocess.run(["git", "-C", str(tree), "merge-base", "HEAD", "origin/x360"],
                                  capture_output=True, text=True)
        base = base_res.stdout.strip() if base_res.returncode == 0 and base_res.stdout.strip() else "HEAD"
        diff_files = subprocess.run(["git", "-C", str(tree), "diff", "--name-only", base],
                                    capture_output=True, text=True, check=True).stdout.splitlines()
        for path in diff_files:
            if path.endswith((".cpp", ".c")):
                src_list.append(path)
                hdr_list.append(path)   # unity TUs include member .cpp files
            elif path.endswith((".h", ".hpp", ".inl", ".inc")):
                hdr_list.append(path)

    hdr_list += [s for s in src_list if s.endswith((".cpp", ".c"))]
    if hdr_list:
        deps = find_dependents(hdr_list, trees, bytematch.load_index)
        src_list += deps

    native = set(bytematch.native_sources(tree))
    final_sources = sorted({s for s in src_list if s in native})
    if not final_sources:
        return CheckReport(checked_sources=0)

    if not no_compile:
        bytematch.compile_sources(tree, xdk_path, final_sources, jobs=jobs)

    index = bytematch.load_index(tree)
    artist = Artist().preload() if len(final_sources) > 20 else Artist()
    committed = {r["source"]: r for r in ledger.load_records()}

    measured: dict[str, list[dict]] = {}
    failed: dict[str, list[str]] = {}
    for src in final_sources:
        entry = index.get(src)
        if not entry or not entry.get("passed"):
            failed[src] = (entry or {}).get("errors", ["not compiled"])[:3]
            continue
        measured[src] = bytematch.measure_object(entry["object"], artist)

    return evaluate_results(
        measured, committed,
        universe_categories=_universe_categories(),
        compile_failures=failed,
        strict_verify=strict_verify,
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="work match check", description=__doc__.splitlines()[0])
    ap.add_argument("sources", nargs="*")
    ap.add_argument("--header", action="append", default=[], help="check every object including this header")
    ap.add_argument("--changed", action="store_true", help="check all changed sources, header dependents and unity TUs")
    ap.add_argument("--lint", action="store_true", help="run `work match lint` before compiling")
    ap.add_argument("--profile", choices=("standard", "strict"), default="standard")
    ap.add_argument("--scope-file", type=Path)
    ap.add_argument("--dwarf-dir", type=Path)
    ap.add_argument("--strict-verify", action="store_true",
                    help="fail if a newly exact function has calls_unverified > 0 or grew data_unchecked")
    ap.add_argument("--no-compile", action="store_true")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--tree")
    ap.add_argument("--xdk")
    ap.add_argument("-q", "--quiet", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    import bytematch
    tree = bytematch.need_tree(args)
    xdk = bytematch.find_xdk(args.xdk) if args.xdk else None
    report = run_check(
        tree,
        sources=args.sources,
        headers=args.header,
        changed=args.changed,
        run_lint=args.lint,
        profile=args.profile,
        scope_file=args.scope_file,
        dwarf_dir=args.dwarf_dir,
        strict_verify=args.strict_verify,
        no_compile=args.no_compile,
        jobs=args.jobs,
        xdk=xdk,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=1))
    else:
        print(format_report(report, quiet=args.quiet))
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
