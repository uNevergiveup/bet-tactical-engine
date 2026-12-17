"""Alta manual de alias Bwin (bwin_discovery.register_manual_alias): round-trip sobre copia temporal del registro."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import bwin_discovery as bd

REGISTRY = Path(bd.__file__).resolve().parent / "config" / "bwin_team_aliases.json"


class ManualAliasTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()) / "aliases.json"
        shutil.copy(REGISTRY, self.tmp)

    def test_registers_variant_with_evidence_and_manual_status(self):
        row = bd.register_manual_alias("Real Madrid", "Real Madrid CF Sub", "prueba manual", path=self.tmp)
        self.assertEqual(row["status"], bd.MANUAL_ALIAS_STATUS)
        self.assertIn("Real Madrid CF Sub", row["variants"])
        doc = json.loads(self.tmp.read_text(encoding="utf-8"))
        self.assertEqual(doc["aliases"][-1]["manual_evidence"][0]["evidence"], "prueba manual")

    def test_second_registration_appends_without_duplicating_variant(self):
        bd.register_manual_alias("Real Madrid", "Real Madrid CF Sub", "a", path=self.tmp)
        row = bd.register_manual_alias("Real Madrid", "Real Madrid CF Sub", "b", path=self.tmp)
        self.assertEqual(row["variants"].count("Real Madrid CF Sub"), 1)
        self.assertEqual(len(row["manual_evidence"]), 2)

    def test_rejects_missing_fields_and_same_name(self):
        with self.assertRaisesRegex(ValueError, "ALIAS_FIELDS_REQUIRED"):
            bd.register_manual_alias("Real Madrid", "", "x", path=self.tmp)
        with self.assertRaisesRegex(ValueError, "ALIAS_SAME_NAME"):
            bd.register_manual_alias("Real Madrid", "real  madrid", "x", path=self.tmp)


if __name__ == "__main__":
    unittest.main()
