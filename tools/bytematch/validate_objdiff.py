"""Strict ProtoJSON validation against encounter/objdiff's pinned Report definition."""
import hashlib
from pathlib import Path
import sys
import tempfile
from urllib.request import urlopen

from google.protobuf.json_format import Parse
from grpc_tools import protoc

REV = "9aeec9cbab1a056ade7dc1f1625aacc41b0f8511"
URL = f"https://raw.githubusercontent.com/encounter/objdiff/{REV}/objdiff-core/protos/report.proto"
DIGEST = "4d7054364f87dd2495439606baa427f45d21ce1c0bc8e2b95827a11d571790ab"


def validate(path):
    with urlopen(URL, timeout=30) as response:
        schema = response.read()
    if hashlib.sha256(schema).hexdigest() != DIGEST:
        raise ValueError("unexpected objdiff schema digest")
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "report.proto"
        source.write_bytes(schema)
        if protoc.main(["protoc", "-I" + folder, "--python_out=" + folder, str(source)]):
            raise ValueError("could not compile report.proto")
        sys.path.insert(0, folder)
        from report_pb2 import Report
        sys.path.pop(0)
        parsed = Parse(path.read_text(encoding="utf-8"), Report())
    if parsed.version != 2 or not parsed.units or not parsed.HasField("measures"):
        raise ValueError("expected an objdiff v2 report with units and measures")
    print(f"Validated {len(parsed.units)} units against objdiff {REV}")


if __name__ == "__main__":
    validate(Path(sys.argv[1]))
