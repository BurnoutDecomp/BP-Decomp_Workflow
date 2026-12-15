import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import objdiff_report as exporter


def record(source, address, *, size=8, status="exact", compiled=True):
    return dict(source=source, blob="current", compiled=compiled, functions=[
        dict(artist=address, artist_size=size, size=size, status=status,
             score=100 if status == "exact" else 75)])


def test_coverage_aliases_and_exclusions():
    functions = [
        ["1000", 8, "one", "game", "", "a.cpp"],
        ["1000", 8, "alias", "game", "", "a.cpp"],
        ["1004", 8, "two", "game", "", "b.cpp"],
        ["1008", 8, "lib", "sdk", "", None],
        ["1010", 8, "sub_1010", "unnamed", "", None],
        ["1018", 8, "missing", "game", "", "a.cpp"],
    ]
    rows = [record("src/a.cpp", address) for address in ("1000", "1004", "1008", "1010")]
    result = exporter.report(dict(functions=functions), rows, {"src/a.cpp": "current"})
    totals = result["measures"]
    assert (totals["total_code"], totals["matched_code"]) == ("32", "16")
    assert (totals["total_functions"], totals["matched_functions"]) == (5, 3)
    assert totals["complete_units"] == 0
    assert totals["fuzzy_match_percent"] == 60
    assert totals["total_data"] == "0"
    assert [c["measures"]["matched_code"] for c in result["categories"]] == ["12", "8", "0"]
    unit = result["units"][0]
    assert unit["metadata"]["source_path"] == "src/a.cpp"
    assert [f["fuzzy_match_percent"] for f in unit["functions"]] == [100, 0]
    assert unit["functions"][0]["metadata"]["virtual_address"] == "4096"
    functions.append(["1000", 12, "conflict", "game", "", None])
    with pytest.raises(ValueError, match="conflicting"):
        exporter.report(dict(functions=functions), rows, {})


def test_current_nonmatch_gets_only_measured_similarity():
    universe = dict(functions=[["1000", 8, "one", "game", "", None]])
    rows = [record("changed", "1000"), record("deleted", "1000"),
            record("failed", "1000", compiled=False), record("short", "1000", size=4),
            record("other", "1000", status="nonmatching")]
    blobs = dict(changed="old", failed="current", short="current", other="current", ok="current")
    unit = exporter.report(universe, rows, blobs)["units"][0]
    assert unit["metadata"]["source_path"] == "other"
    assert unit["measures"]["matched_code"] == "0"
    assert unit["measures"]["fuzzy_match_percent"] == 75
    assert exporter.report(universe, rows[:-1], blobs)["measures"]["fuzzy_match_percent"] == 0
    rows.append(record("ok", "1000"))
    assert exporter.report(universe, rows, blobs)["measures"]["matched_code"] == "8"


def test_dashboard_scopes_and_provider_credit():
    universe = dict(functions=[
        ["1000", 8, "one", "game", "", "a.cpp"],
        ["1008", 24, "two", "game", "", "a.cpp"],
        ["1020", 16, "library", "sdk", "", None],
        ["1030", 16, "unknown", "unnamed", "", None],
    ])
    row = record("src/a.cpp", "1000")
    row["functions"].append(dict(artist="1008", artist_size=24, size=24,
                                 status="nonmatching", score=50))
    result = exporter.report(universe, [row], {"src/a.cpp": "current"})
    assert result["measures"]["matched_code_percent"] == 37.5
    assert result["measures"]["matched_functions_percent"] == 50
    assert result["measures"]["fuzzy_match_percent"] == 62.5
    game, sdk, unknown = [c["measures"] for c in result["categories"]]
    assert game["matched_code_percent"] == 25
    assert game["fuzzy_match_percent"] == 62.5
    assert sdk["matched_code_percent"] == 100
    assert unknown["matched_code_percent"] == 0
