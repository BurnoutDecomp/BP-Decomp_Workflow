import gzip
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import history


def test_replay_reuses_only_unchanged_objects():
    record = dict(schema=1, source="src/a.cpp")
    data = json.dumps(record).encode()
    oid = "a" * 40
    reader = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(
        f"{oid} blob {len(data)}\n".encode() + data + b"\n"))
    files = {history.ROOT + "objects/src/a.cpp.json": oid}
    cache = history.load_objects(files, {}, reader)
    assert history.load_objects(files, cache, reader) == {"src/a.cpp": (oid, record)}
    assert history.load_objects({}, cache, reader) == {}
    assert reader.stdin.getvalue() == (oid + "\n").encode()


def test_import_only_refreshes_requested_full_reports(tmp_path, monkeypatch):
    monkeypatch.setenv("BYTEMATCH_TOKEN", "test-token")
    path = tmp_path / "history.json"
    rows = [dict(commit_sha=c * 40, timestamp="2026-12-01T10:00:00+01:00",
                 commit_message="A & B", measures={"matched_functions": 1}) for c in "ab"]
    path.write_text(json.dumps(rows))
    for row in rows:
        (tmp_path / (row["commit_sha"] + ".json")).write_text(json.dumps(row))
    requests = []

    def send(command, input, stdout):
        assert "test-token" not in " ".join(command)
        assert input == b"Authorization: Bearer test-token\n"
        assert "Content-Encoding: gzip" in command
        data = Path(command[command.index("--data-binary") + 1][1:])
        assert json.loads(gzip.decompress(data.read_bytes())) == (rows if not requests else rows[1])
        requests.append(command[-1])
        result = (dict(stored=[history.exporter.VERSION]) if "/reports?" in command[-1]
                  else dict(version=history.exporter.VERSION, added=1, skipped=1))
        return SimpleNamespace(returncode=0, stdout=json.dumps(result).encode())

    monkeypatch.setattr(history.subprocess, "run", send)
    history.upload(path, ["b" * 40])
    assert len(requests) == 2
    assert "commit=" + "b" * 40 in requests[1]
    assert "A+%26+B" in requests[1] and "%2B01%3A00" in requests[1]
    assert requests[0].endswith("/history?version=BREAKER_ISLAND_ARTIST")
    with pytest.raises(ValueError, match="absent"):
        history.upload(path, ["c" * 40])
