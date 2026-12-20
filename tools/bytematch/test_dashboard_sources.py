import copy

from dashboard_sources import ARTIST, CRT_AREA, apply
from export_source_groups import unity_members


def test_source_groups_keep_measurements_and_original_tus():
    unity = "src/GameSource/Unity/GameplayUnity.cpp"
    member = "src/GameSource/World/BrnWorld.cpp"
    other = "src/GameSource/Physics/BrnVehicle.cpp"
    receipt = "src/GameSource/Director/BrnBehaviourManager.cpp"
    summary = {
        "meta": {"universe": {"pack_sha256": "test"}},
        "area_names": ["unassigned", "unnamed", "GameSource/Effects", "XDK/lib"],
        "sources": [receipt, unity],
        "totals": {"all": {"matched": 2}},
        "graph_name_evidence": {"82100005": {}, "82100009": {}},
        "functions": [
            ["82100001", "A", 8, "exact", 100.0, 0, 0, 0, -1],
            ["82100002", "B", 12, "exact", 100.0, 1, 0, 0, -1],
            ["82100003", "C", 16, "nonmatching", 80.0, 1, 0, 0, -1],
            ["82100004", "D", 20, "missing", 0.0, -1, 0, 1, -1],
            ["82100005", "E", 24, "missing", 0.0, -1, 0, 1, -1],
            ["82100006", "F", 28, "nonmatching", 0.0, 0, 1, 0, -1],
            ["82100007", "G", 32, "missing", 0.0, -1, 0, 2, 1],
            ["82100008", "H", 4, "sdk", 100.0, -1, 0, 3, -1],
            ["82100009", "I", 4, "missing", 0.0, -1, 0, 1, -1],
        ],
    }
    meta = {"pack_sha256": "test", "graph_revision": "graph", "native_revision": "native",
            "unity": {unity: {"blob": "measured", "members": [member, other],
                              "direct_members": [member], "complete": True}}}
    evidence = {"source_build_id": ARTIST, "file": member, "evidence_type": "map", "confidence": 1}
    entries = {
        "82100002": {"size": 12, "files": [evidence]},
        "82100003": {"size": 16, "files": [evidence | {"file": other}]},
        "82100004": {"size": 20, "crt_slots": ["0x82CD0010"]},
        "82100005": {"size": 99, "files": [evidence]},
        "82100009": {"size": 4, "files": [evidence]},
    }
    original = copy.deepcopy(summary)
    counts = apply(summary, meta, entries, {unity: "measured"})
    groups = [summary["area_names"][row[7]] for row in summary["functions"]]
    assert groups == ["GameSource/Director", "GameSource/World", "GameSource/Unity/GameplayUnity",
                      CRT_AREA, "unassigned", "unassigned", "GameSource/Effects", "XDK/lib", "GameSource/World"]
    assert counts == {"native_receipt": 1, "unity_member": 1, "unity_object": 1,
                      "graph_file": 1, "crt_registration": 1, "unresolved": 1}
    assert summary["totals"] == original["totals"]
    assert [r[:7] + r[8:] for r in summary["functions"]] == [r[:7] + r[8:] for r in original["functions"]]
    assert sum(area["functions"] for area in summary["areas"]) == 8
    assert sum(area["exact_bytes"] for area in summary["areas"]) == 20
    assert sum(area["nonmatching_bytes"] for area in summary["areas"]) == 44
    stale = copy.deepcopy(original)
    apply(stale, meta | {"pack_sha256": "changed"}, entries, {})
    assert stale["meta"]["artist_source_groups"]["graph_revision"] is None
    assert stale["source_group_evidence"]["82100001"]["evidence_type"] == "native_receipt"
    assert "82100004" not in stale["source_group_evidence"]
    apply(original, meta, entries, {unity: "unreviewed"})
    assert original["source_group_evidence"]["82100002"]["evidence_type"] == "unity_object"


def test_unity_members_verify_implementation_paths_and_track_conditionals(monkeypatch):
    import export_source_groups as exporter

    wrapper = "src/GameSource/Unity/GameplayUnity.cpp"
    world = "src/GameSource/World/BrnWorld.cpp"
    effects = "src/GameSource/Effects/BrnEffects.cpp"
    text = '''
// #include "../Effects/Excluded.cpp"
#include "../World/BrnWorld.cpp"
#ifdef ENABLE_EFFECTS
#include "../Effects/BrnEffects.cpp"
#endif
#include "../Missing.cpp"
'''
    monkeypatch.setattr(exporter, "git", lambda *_: text)
    result = unity_members(None, "pinned", {wrapper: "blob", world: "a", effects: "b"}, [wrapper])
    assert result[wrapper] == {"blob": "blob", "members": [effects, world],
                               "direct_members": [world], "complete": False}
