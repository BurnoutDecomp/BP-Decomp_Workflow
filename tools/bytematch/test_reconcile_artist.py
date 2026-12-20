import pytest

import ledger
from reconcile_artist import apply


def test_exclude_artists_exception_header_once_and_preserve_verdicts():
    source = {"graph_revision": "a" * 40, "crt_functions": 1, "crt_bytes": 4}
    universe = {
        "meta": {"functions": 3, "categories": {"game": 1, "unnamed": 2}, "sizes": {"ida": 2, "crt_leaf": 1}},
        "functions": [
            ["82200000", 8, "sub_82200000", "unnamed", "unnamed", None],
            ["82200008", 12, "Game::Verified", "game", "GameSource", None],
            ["82200014", 4, "sub_82200014", "unnamed", "unnamed", None],
        ],
    }
    exclusion = {"82200000": 8}
    with pytest.raises(ValueError, match="disagrees"):
        apply(universe, source, exclusion, {"82200000"})
    assert apply(universe, source, exclusion, set()) == (1, True)
    assert apply(universe, source, exclusion, set()) == (0, False)
    assert universe["meta"]["sizes"] == {"ida": 1, "crt_leaf": 1}
    summary = ledger.build_summary(universe, [{"source": "src/A.cpp", "functions": [
        {"artist": "82200008", "status": "exact", "artist_size": 12, "size": 12, "score": 100},
    ]}])
    assert summary["totals"]["all"] == {"functions": 2, "bytes": 16, "matched": 1, "matched_bytes": 12}
