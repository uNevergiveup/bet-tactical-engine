from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import phase1_review as pr


class Phase1ReviewTests(unittest.TestCase):
    def test_explain_time_confirmation_suggests_bind_with_candidate(self):
        rec = {"fixture_id": 7, "identity_reason": "EVENT_FOUND_NEEDS_TIME_CONFIRMATION",
               "bwin_url": "https://www.bwin.es/es/sports/eventos/x-y:1"}
        e = pr.explain_bwin_pending(rec)
        self.assertIn("SÍ tiene", e["cause"])
        self.assertIn('--spec "7=https://www.bwin.es/es/sports/eventos/x-y:1"', e["command"])
        self.assertIn("bwin-verify", e["command"])

    def test_not_found_asks_for_manual_url(self):
        e = pr.explain_bwin_pending({"fixture_id": 9, "identity_reason": "NOT_FOUND_IN_SCANNED_PAGES"})
        self.assertEqual(e["action"], "search")
        self.assertIn("<URL_O_EVENT_ID_BWIN>", e["command"])

    def test_registry_append_keeps_existing_text(self):
        major = {"review": [{"league_id": 106, "country": "Poland", "season": 2026, "league": "Ekstraklasa", "gender": "M"}]}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "reg.json"
            original = '{\n  "schema_version": "x",\n  "competitions": [\n    {\n      "league_id": 1, "country": "A", "season": 2026, "names": ["N"]\n    }\n  ]\n}\n'
            path.write_text(original, encoding="utf-8")
            entry = pr.append_registry_entry(path, major, 106, "1", "primera división")
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.startswith(original[: original.index("\n    }\n  ]")]))
            self.assertEqual(json.loads(text)["competitions"][-1]["league_id"], 106)
            self.assertEqual(entry["national_tier"], 1)
            with self.assertRaises(ValueError):
                pr.append_registry_entry(path, major, 106, "1", "otra vez")
            with self.assertRaises(ValueError):
                pr.append_registry_entry(path, major, 999, "1", "x")


if __name__ == "__main__":
    unittest.main()
