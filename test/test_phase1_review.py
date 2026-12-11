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

    def test_registry_amistoso_and_descartar_entries(self):
        major = {"review": [
            {"league_id": 901, "country": "Aruba", "season": 2026, "league": "Division Di Honor", "gender": "M"},
            {"league_id": 902, "country": "Chipre", "season": 2026, "league": "Friendly Cup", "gender": "M"},
        ]}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "reg.json"
            path.write_text('{\n  "schema_version": "x",\n  "competitions": [\n    {\n      "league_id": 1, "country": "A", "season": 2026, "names": ["N"]\n    }\n  ]\n}\n', encoding="utf-8")
            amis = pr.append_registry_entry(path, major, 902, "amistoso", "amistoso de pretemporada")
            disc = pr.append_registry_entry(path, major, 901, "descartar", "competición de Aruba, no la quiero")
            self.assertEqual(amis["type"], "FRIENDLY")
            self.assertEqual(amis["season"], 2026)
            self.assertEqual(disc["type"], "DISCARDED")
            self.assertIsNone(disc["season"])
            with self.assertRaises(ValueError):
                pr.append_registry_entry(path, major, 901, "descartar", "otra vez")
            with self.assertRaises(ValueError):
                pr.append_registry_entry(path, major, 901, "quinta", "x")

    def test_amistoso_competition_is_admitted_as_separate_kind(self):
        from unittest import mock
        import competition_registry as reg
        from filter_major_leagues import classify, classify_competition_category
        registry = [{"provider": "API_FOOTBALL", "league_id": 902, "country": "Chipre", "names": ["Friendly Cup"],
                     "gender": "M", "season": 2026, "type": "FRIENDLY", "national_tier": None, "level": "SENIOR",
                     "evidence": "x"}]
        row = {"fixture_id": 2, "status": "NS", "league_id": 902, "country": "Chipre", "season": 2026,
               "league": "Friendly Cup", "home": "A", "away": "B", "league_type": "League"}
        with mock.patch.object(reg, "entries", return_value=registry):
            self.assertEqual(classify(row, policy="top-tier-and-senior-cups"), ("ELIGIBLE", "FRIENDLY_COMPETITION"))
            self.assertEqual(classify(row, policy="domestic-top-tier")[0], "EXCLUDED")
            self.assertEqual(classify_competition_category(row), "AMISTOSO")

    def test_discarded_competition_is_excluded_in_any_season(self):
        from unittest import mock
        import competition_registry as reg
        from filter_major_leagues import classify
        registry = [{"provider": "API_FOOTBALL", "league_id": 901, "country": "Aruba", "names": ["Division Di Honor"],
                     "gender": "M", "season": None, "type": "DISCARDED", "national_tier": None, "level": None,
                     "evidence": "x"}]
        row = {"fixture_id": 1, "status": "NS", "league_id": 901, "country": "Aruba", "season": 2027,
               "league": "Division Di Honor", "home": "A", "away": "B"}
        with mock.patch.object(reg, "entries", return_value=registry):
            self.assertEqual(classify(row, policy="top-tier-and-senior-cups"), ("EXCLUDED", "USER_DISCARDED"))
            self.assertEqual(classify(row, policy="adult-open"), ("EXCLUDED", "USER_DISCARDED"))
            self.assertEqual(reg.category(row), {})


if __name__ == "__main__":
    unittest.main()
