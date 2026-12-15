import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import objdiff_report as exporter


def record(source, address, *, size=8, status="exact", compiled=True):
    return dict(source=source, blob="current", compiled=compiled, functions=[
        dict(artist=address, artist_size=size, size=size, status=status, score=99.99)])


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
    assert (totals["total_code"], totals["matched_code"]) == ("32", "12")
    assert (totals["total_functions"], totals["matched_functions"]) == (5, 2)
    assert totals["complete_units"] == totals["fuzzy_match_percent"] == 0
    assert totals["total_data"] == "0"
    assert [c["measures"]["matched_code"] for c in result["categories"]] == ["12", "0", "0"]
    unit = result["units"][0]
    assert unit["metadata"]["source_path"] == "src/a.cpp"
    assert [f["fuzzy_match_percent"] for f in unit["functions"]] == [100, 0]
    assert unit["functions"][0]["metadata"]["virtual_address"] == "4096"
    functions.append(["1000", 12, "conflict", "game", "", None])
    with pytest.raises(ValueError, match="conflicting"):
        exporter.report(dict(functions=functions), rows, {})


def test_stale_and_nonmatching_copies_receive_no_credit():
    universe = dict(functions=[["1000", 8, "one", "game", "", None]])
    rows = [record("changed", "1000"), record("deleted", "1000"),
            record("failed", "1000", compiled=False), record("short", "1000", size=4),
            record("other", "1000", status="nonmatching")]
    blobs = dict(changed="old", failed="current", short="current", other="current", ok="current")
    unit = exporter.report(universe, rows, blobs)["units"][0]
    assert unit["metadata"]["source_path"] == "other"
    assert unit["measures"]["matched_code"] == "0"
    rows.append(record("ok", "1000"))
    assert exporter.report(universe, rows, blobs)["measures"]["matched_code"] == "8"
