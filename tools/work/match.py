"""`work match ...`: forwards to tools/bytematch/bytematch.py (the byte-match ledger).

Two additions live here, outside the measuring code: `work match xex` (tools/bytematch/xex.py)
builds the native XEX at the recorded head, and `work match record --push` runs it after every
recording it pushes, so the newest linked image never lags the ledger (`--no-xex` skips it).
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bytematch"))
import bytematch  # noqa: E402

XEX_FAILED = 4


def main(argv):
    argv = list(argv)
    if argv[:1] == ["xex"]:
        import xex
        return xex.main(argv[1:])
    build_xex = argv[:1] == ["record"] and "--push" in argv and "--no-xex" not in argv
    argv = [a for a in argv if a != "--no-xex"]
    rc = bytematch.main(argv)
    if not rc and argv[:1] == ["universe"]:
        from reconcile_artist import reconcile
        reconcile()
    if build_xex and not rc:
        import xex
        if xex.main([]) != 0:
            print(f"recorded and pushed, but the XEX did not link and verify (exit {XEX_FAILED})")
            return XEX_FAILED
        import link_coverage
        link_coverage.publish()
    return rc
