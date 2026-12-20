import json
import sqlite3

from build_graph_names import ARTIST, import_names, json_rows, show


def test_import_preserves_graph_provenance_by_build(tmp_path, capsys):
    database = tmp_path / "graph.db"
    other = "2018-03-20_remastered_xboxone_external"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE builds(id, build_id, arch, endian);
            CREATE TABLE xmeta(key, value);
            CREATE TABLE symbols(id, canonical_name);
            CREATE TABLE occurrences(build_id, symbol_id, ea, raw_name, prototype, size,
                                     source_file, confidence, evidence_type);
            CREATE TABLE xmap(build_id, symbol_id, kind, entity_id, method, evidence_type, confidence);
            CREATE TABLE xentities(entity_id, name, named);
            CREATE TABLE xshapes(build_id, ea);
            CREATE TABLE type_layouts(build_id, type_symbol_id, kind, size_bytes, member_count,
                                      layout_hash, members_json);
            CREATE TABLE xtypes(build_id, type_symbol_id, kind, status, abi_mode, source_build,
                                confidence, size_bytes, member_count, layout_hash);
            CREATE TABLE xtype_blobs(layout_hash, members_json);
            INSERT INTO xmeta VALUES ('generated', '"2026-01-02 12:00:00"');
            INSERT INTO symbols VALUES (10,'Game::Move'),(20,'sub_82001'),(30,'Game::State');
            INSERT INTO occurrences VALUES
                (1,10,'0x82001','?Move@Game@test','void Game::Move()',64,'src/A.cpp',1.0,'bytematch_exact'),
                (2,20,'0x82001','sub_82001',NULL,72,NULL,0.0,'stripped');
            INSERT INTO xmap VALUES (1,10,'function',10,'name','symtab',1.0),
                                    (2,20,'function',20,'ai','ai_inferred',0.90);
            INSERT INTO xentities VALUES (10,'Game::Move',1),(20,'Game::Advance',1);
            INSERT INTO xshapes VALUES (1,'0x82001');
            INSERT INTO type_layouts VALUES (1,30,'struct',12,3,'original','[{"offset":4}]');
            INSERT INTO xtypes VALUES (2,30,'struct','verified','resized','reference',0.91,24,3,'modern');
            INSERT INTO xtype_blobs VALUES ('modern','[{"offset":8}]');
        """)
        db.executemany("INSERT INTO builds VALUES (?,?,?,?)", [
            (1, ARTIST, "ppc32", "big"), (2, other, "x64", "little"),
        ])
    before = database.read_bytes()
    proposals = tmp_path / "ai.jsonl"
    proposals.write_text(json.dumps({
        "target_build_id": ARTIST, "target_ea": "0x82001", "kind": "function",
        "canonical_name": "Game::MoveGuess", "confidence": 0.96, "evidence_type": "ai_inferred",
        "source_build_id": other, "reasoning": "A cluster proposal from an older graph.",
    }) + "\n", encoding="utf-8")
    output = tmp_path / "ledger"
    import_names(database, proposals, output, [ARTIST, other], ["function", "type"], layouts=True)

    _, local = list(json_rows(output / ARTIST / "function.jsonl"))
    assert local["recorded"] and local["name"] == "Game::Move"
    assert local["evidence_type"] == "bytematch_exact"
    assert local["proposal"]["name"] == "Game::MoveGuess" and not local["proposal_agrees"]
    _, modern = list(json_rows(output / other / "function.jsonl"))
    assert modern["name"] == "Game::Advance" and not modern["recorded"]
    assert "proposal" not in modern
    _, original_type = list(json_rows(output / ARTIST / "type.jsonl"))
    meta, modern_type = list(json_rows(output / other / "type.jsonl"))
    assert original_type["size_bytes"] == 12 and original_type["recorded"]
    assert original_type["members"] == [{"offset": 4}]
    assert modern_type["size_bytes"] == 24 and not modern_type["recorded"] and meta["endian"] == "little"
    assert modern_type["members"] == [{"offset": 8}]
    assert database.read_bytes() == before

    capsys.readouterr()
    assert show(output, ARTIST, ["function"], "MoveGuess", 1) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "Game::Move"
    assert show(output, other, ["function"], "0x82001", 1) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "Game::Advance"

    import_names(database, proposals, output, None, ["function"], reviewed=True)
    _, checked = list(json_rows(output / "reviewed" / ARTIST / "function.jsonl"))
    assert checked == local
    assert not (output / "reviewed" / other).exists()


def test_reviewed_dashboard_export_preserves_audited_ledger_size(tmp_path, monkeypatch):
    import build_graph_names as names

    folder = tmp_path / ARTIST
    folder.mkdir()
    entry = {"ea": "0x821F0010", "name": "Game::Move", "size": 12, "recorded": True,
             "evidence_type": "map", "confidence": 1, "method": "artist_review"}
    names.write_rows(folder / "function.jsonl", {"format": 1, "build_id": ARTIST, "kind": "function",
                     "crossmap_generated": "test"}, [entry])
    review = tmp_path / "review.jsonl"
    names.write_rows(review, {"schema": 1, "build_id": ARTIST}, [
        {"target_ea": entry["ea"], "canonical_name": entry["name"], "atlas_size": 12,
         "ledger_size": 8, "extent": "trailing_alignment", "evidence_type": "map", "confidence": 1},
    ])
    monkeypatch.setattr(names, "universe_functions", lambda: {int(entry["ea"], 16): {
        "category": "unnamed", "size": 8,
    }})
    output = tmp_path / "dashboard.jsonl"
    names.export_dashboard_names(tmp_path, "a" * 40, output, review)
    _, row = list(names.json_rows(output))
    assert row["size"] == 8 and row["recorded"] and row["extent"] == "trailing_alignment"
