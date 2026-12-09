"""Casa activa por corrida (Bwin / YoSports)."""
import json
import tempfile
import unittest
from pathlib import Path

import bookmakers
import yosports_discovery as ysd


class BookmakerTests(unittest.TestCase):
    def test_default_and_bind(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            self.assertEqual(bookmakers.run_bookmaker(run), "bwin")
            self.assertEqual(bookmakers.bind_run_bookmaker(run, None), "bwin")
            self.assertFalse((run / "casa.json").exists())
            self.assertEqual(bookmakers.bind_run_bookmaker(run, "yosports"), "yosports")
            self.assertEqual(bookmakers.run_bookmaker(run), "yosports")
            self.assertEqual(bookmakers.bind_run_bookmaker(run, None), "yosports")

    def test_cannot_switch_with_artifacts(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            (run / "prospective_trial/bwin").mkdir(parents=True)
            (run / "prospective_trial/bwin/bwin_discovery.json").write_text("{}")
            with self.assertRaises(bookmakers.CasaError):
                bookmakers.bind_run_bookmaker(run, "yosports")
            self.assertEqual(bookmakers.bind_run_bookmaker(run, "bwin"), "bwin")

    def test_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(bookmakers.CasaError):
                bookmakers.bind_run_bookmaker(Path(td), "pinnacle")

    def test_yosports_rows_carry_pipeline_aliases(self):
        row = ysd.with_bwin_aliases({"fixture_id": 1, "status": "IDENTITY_VERIFIED_AUTOMATICALLY",
                                     "yosports_event_id": "1029668942",
                                     "yosports_url": "https://www.yosports.es/#/event/1029668942"})
        self.assertEqual(row["bwin_event_id"], "1029668942")
        self.assertTrue(row["bwin_url"].startswith("https://www.yosports.es/"))
        self.assertIn("scanned_at_utc", row)

    def test_reconciliation_accepts_yosports_discovery(self):
        import prematch_steps as steps
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            fx = {"fixture_id": 7, "home": "Elche", "away": "Sevilla", "status": "NS",
                  "kickoff_utc": "2026-12-11T20:00:00+00:00", "kickoff_madrid": "2026-12-11T21:00:00+01:00"}
            disc = run / "prospective_trial/bwin"
            disc.mkdir(parents=True)
            row = ysd.with_bwin_aliases({"fixture_id": 7, "status": "IDENTITY_VERIFIED_AUTOMATICALLY",
                                         "yosports_event_id": "1029000001",
                                         "yosports_url": "https://www.yosports.es/#/event/1029000001"})
            (disc / "bwin_discovery.json").write_text(json.dumps({"matches": [row]}))
            recon = steps._bwin_reconcile_records(run, {"fixtures": [fx]},
                                                  datetime(2026, 12, 10, tzinfo=timezone.utc))
            self.assertEqual(recon["counts"]["verified"], 1)
            self.assertEqual(recon["verified"][0]["bwin_event_id"], "1029000001")


if __name__ == "__main__":
    unittest.main()
