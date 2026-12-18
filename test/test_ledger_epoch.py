import json
import tempfile
from datetime import date
from pathlib import Path
from unittest import TestCase

from bet_engine.ledger import epoch


class LedgerEpochTest(TestCase):
    def _config(self, value):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "ledger_epoch.json"
        path.write_text(json.dumps({"desde_madrid": value}), encoding="utf-8")
        return path

    def test_cut_is_by_madrid_day_of_kickoff(self):
        cfg = self._config("2026-12-08")
        # 23:30 UTC del 7 = 00:30 del 8 en Madrid: ya cuenta.
        self.assertTrue(epoch.is_current("2026-12-07T23:30:00+00:00", cfg))
        self.assertFalse(epoch.is_current("2026-12-07T20:00:00Z", cfg))
        self.assertTrue(epoch.is_current(None, cfg))
        rows = [{"kickoff_utc": "2026-12-05T18:00:00Z"}, {"kickoff_utc": "2026-12-12T18:00:00Z"}]
        self.assertEqual(epoch.current_rows(rows, config=cfg), rows[1:])

    def test_clamp_and_disable(self):
        cfg = self._config("2026-12-08")
        self.assertEqual(epoch.clamp_from(None, cfg), date(2026, 12, 8))
        self.assertEqual(epoch.clamp_from(date(2026, 12, 1), cfg), date(2026, 12, 8))
        self.assertEqual(epoch.clamp_from(date(2026, 12, 10), cfg), date(2026, 12, 10))
        off = self._config(None)
        self.assertIsNone(epoch.clamp_from(None, off))
        self.assertTrue(epoch.is_current("2026-11-01T18:00:00Z", off))
