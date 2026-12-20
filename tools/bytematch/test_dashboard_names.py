import copy

import dashboard_names
import ledger


def test_dashboard_names_change_only_unmeasured_unnamed_extents():
    universe = {"functions": [
        ["82100000", 12, "sub_82100000", "unnamed", "unassigned", None],
        ["82100010", 16, "sub_82100010", "unnamed", "unassigned", None],
        ["82100020", 20, "sub_82100020", "unnamed", "unassigned", None],
        ["82100040", 12, "Game::Known", "game", "GameSource", None],
        ["82100050", 8, "SDK::Known", "sdk", "SDKs", None],
    ]}
    names = {address: {
        "artist": address, "size": size, "name": label,
        "confidence": 0.9, "recorded": False, "evidence_type": "ai_inferred",
    } for address, size, label in [
        ("82100000", 12, "Game::Recovered"),
        ("82100010", 20, "Game::WrongExtent"),
        ("82100020", 20, "Game::MeasuredElsewhere"),
        ("82100040", 12, "Game::DifferentKnownName"),
        ("82100050", 8, "Game::DifferentSdkName"),
    ]}
    records = [{
        "source": "src/A.cpp",
        "functions": [{"artist": "82100040", "status": "exact", "artist_size": 12, "size": 12, "score": 100}],
    }]
    summary = ledger.build_summary(universe, records)
    original = copy.deepcopy(summary)
    assert dashboard_names.apply(summary, {"build_id": dashboard_names.ARTIST}, names, {"82100020"}) == 1
    assert summary["functions"][0][1:5] == ["Game::Recovered", 12, "missing", 0.0]
    assert summary["functions"][1:] == original["functions"][1:]
    assert summary["totals"]["all"] == original["totals"]["all"]
    assert summary["totals"]["sdk"] == original["totals"]["sdk"]
    assert summary["totals"]["objects"] == original["totals"]["objects"]
    assert summary["totals"]["game"]["exact_bytes"] == original["totals"]["game"]["exact_bytes"]
    assert summary["totals"]["game"]["missing_bytes"] == original["totals"]["game"]["missing_bytes"] + 12
    assert summary["totals"]["unnamed"]["bytes"] == original["totals"]["unnamed"]["bytes"] - 12
    assert summary["first_exact"] == original["first_exact"]
    assert summary["graph_name_evidence"]["82100000"]["confidence"] == 0.9
