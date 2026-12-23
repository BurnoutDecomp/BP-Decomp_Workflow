"""Regression tests for the X360 export selection used by the work CLI."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "work"))
import gen_skeleton
import gen_stubs
import parity


class GhidraFallbackTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ida = root / "ida"
        self.ghidra = root / "ghidra"
        self.ida.mkdir()
        self.ghidra.mkdir()
        self.enterContext(patch.multiple(gen_skeleton, X360_EXPORTS=self.ida, GHIDRA_EXPORTS=self.ghidra))

    def save_record(self, directory, address, record):
        (directory / f"{address}.json").write_text(json.dumps(record), encoding="utf-8")

    def test_only_opted_in_consumers_read_ghidra(self):
        address = "0x821F0100"
        record = {"schema": "bp-ghidra-x360-function-v1", "prototype": "int Example()",
                  "pseudocode": None}
        self.save_record(self.ghidra, address, record)
        self.assertIsNone(gen_skeleton.load_export(address))
        self.assertEqual(gen_skeleton.load_export(address, allow_ghidra=True), record)
        self.assertIsNone(gen_skeleton.load_export("0x821F0180", allow_ghidra=True))

    def test_ida_has_priority(self):
        address = "0x821F0100"
        ida = {"pseudocode": "int Example() { return 1; }"}
        self.save_record(self.ida, address, ida)
        self.save_record(self.ghidra, address, {"provenance": {"producer": "Ghidra"}})
        self.assertEqual(gen_skeleton.load_export(address, allow_ghidra=True), ida)
        self.assertEqual(parity.gather_pseudocode([{"x360_addr": address}]), ida["pseudocode"])

    def test_ghidra_references_do_not_supply_stub_signatures_or_parity_input(self):
        caller, callee = "0x821F0100", "0x821F0200"
        self.save_record(self.ghidra, caller, {
            "schema": "bp-ghidra-x360-function-v1",
            "pseudocode": None,
            "xrefs_from": [{"address": callee, "name": "Callee"}],
        })
        callee_record = {"schema": "bp-ghidra-x360-function-v1",
                         "pseudocode": "int Callee() { return 1; }"}
        self.save_record(self.ida, callee, callee_record)
        self.assertIsNone(gen_stubs.safe_stub_signature(callee_record))
        self.assertEqual(parity.gather_pseudocode([{"x360_addr": callee}]), "")
        identity = {"Caller": {"x360_addrs": [caller]}}
        index = {"example": {"functions": ["Caller"]}}
        self.assertEqual(gen_stubs.collect("example", identity, index, None),
                         [("Callee", callee, None)])

    def test_truncated_prologue_in_old_and_current_exports(self):
        old = {"provenance": {"producer": "Ghidra"},
               "instructions": [{"mnemonic": "mfspr"}, {"mnemonic": "bl"}],
               "references": [{"type": "UNCONDITIONAL_CALL", "target_function": "_savegprlr_25"}]}
        self.assertTrue(gen_skeleton.ghidra_prologue_only(old))
        marked = {"schema": "bp-ghidra-x360-function-v1",
                  "analysis_status": "incomplete_shared_savegpr_prologue"}
        self.assertTrue(gen_skeleton.ghidra_prologue_only(marked))
        repaired = dict(old, instructions=[*old["instructions"], {"mnemonic": "addi"}])
        self.assertFalse(gen_skeleton.ghidra_prologue_only(repaired))


if __name__ == "__main__":
    unittest.main()
