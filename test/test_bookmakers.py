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


    def test_yosports_manual_bind_registers_verified_link(self):
        import sys
        import types
        from unittest import mock
        import argparse
        import filter_major_leagues as fml
        import prematch_steps as steps
        from datetime import datetime, timezone
        fx = {"fixture_id": 7, "home": "Azam", "away": "Mashujaa", "status": "NS", "country": "Tanzania",
              "league": "Ligi kuu Bara", "gender": "M",
              "kickoff_utc": "2026-12-11T16:00:00+00:00", "kickoff_madrid": "2026-12-11T17:00:00+01:00"}
        event = {"event_id": "1030108380", "event_url": "https://www.yosports.es/#/event/1030108380",
                 "home": "Azam FC", "away": "Mashujaa FC", "name": "Azam FC - Mashujaa FC",
                 "english_name": "Azam FC - Mashujaa FC", "start_utc": "2026-12-11T16:00:00+00:00",
                 "start_madrid": "2026-12-11T17:00:00+01:00", "state": "NOT_STARTED",
                 "competition": "Premier League", "country": "Tanzania",
                 "path_term_keys": ["football", "tanzania", "premier_league"], "text": "Azam FC - Mashujaa FC"}
        fake_pw = types.ModuleType("playwright.sync_api")

        class _P:
            chromium = mock.MagicMock()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        fake_pw.sync_playwright = lambda: _P()
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            (run / "fixtures_major.json").write_text(json.dumps({"schema_version": fml.VERSION, "fixtures": [fx]}))
            bookmakers.bind_run_bookmaker(run, "yosports")
            args = argparse.Namespace(asof="2026-12-10T10:00:00+00:00", eval_dir=str(run), fixture_id=7,
                                      url=event["event_url"], event_id=None, spec=[], file=None,
                                      confirm_external=True, headless=True, timeout=1000)
            with mock.patch.dict(sys.modules, {"playwright.sync_api": fake_pw}), \
                    mock.patch.object(ysd, "fetch_event", return_value=event), \
                    mock.patch.object(steps, "_resolve_eval_dir", return_value=(None, run, None, None)), \
                    mock.patch.object(steps, "require_external_confirmation"):
                code = steps.cmd_bwin_bind(args)
            self.assertEqual(code, 0)
            recon = steps._bwin_reconcile_records(run, {"fixtures": [fx]},
                                                  datetime(2026, 12, 10, tzinfo=timezone.utc))
            self.assertEqual(recon["counts"]["verified"], 1)
            self.assertEqual(recon["verified"][0]["bwin_event_id"], "1030108380")

            # Mismo enlace para un partido de otro día: se rechaza con motivo legible y NEEDS_MANUAL.
            import prematch_console
            other = {**event, "start_utc": "2026-12-13T16:00:00+00:00", "start_madrid": "2026-12-13T17:00:00+01:00"}
            with mock.patch.dict(sys.modules, {"playwright.sync_api": fake_pw}), \
                    mock.patch.object(ysd, "fetch_event", return_value=other), \
                    mock.patch.object(steps, "_resolve_eval_dir", return_value=(None, run, None, None)), \
                    mock.patch.object(steps, "require_external_confirmation"):
                import io
                out = io.StringIO()
                code = prematch_console.run_json(["bwin-bind"], lambda argv: steps.cmd_bwin_bind(args), out=out)
            payload = json.loads(out.getvalue())
            self.assertEqual(code, 2)
            self.assertEqual(payload["status"], "NEEDS_MANUAL")
            detail = payload["data"]["rejected"][0]["detail"]
            self.assertIn("13/12 a las 17:00", detail)
            self.assertIn("otro partido", detail)

if __name__ == "__main__":
    unittest.main()
