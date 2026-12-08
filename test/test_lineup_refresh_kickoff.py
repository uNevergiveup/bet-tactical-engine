"""El XI guardado por el lote usa el kickoff efectivo; el lector debe aceptarlo (1653635, 2026-12-06)."""

import json
import tempfile
import unittest
from pathlib import Path

from prematch_steps import StepError, _load_current_lineup_refresh, _now_utc

ORIGINAL = "2026-12-06T00:15:00+00:00"
ADVANCED = "2026-12-06T00:00:00+00:00"
DELAYED = "2026-12-06T00:45:00+00:00"


class LineupRefreshKickoffTests(unittest.TestCase):
    def load(self, recorded, refreshed_at, target_extra=None, now="2026-12-05T23:30:00+00:00"):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "lineup_refresh_7923445.json"
            path.write_text(json.dumps({
                "eval_dir": folder, "fixture_id": 1653635, "event_id": "7923445",
                "kickoff_utc": recorded, "refreshed_at_utc": refreshed_at,
            }), encoding="utf-8")
            target = {"fixture_id": 1653635, "bwin_event_id": "7923445", "kickoff_utc": ORIGINAL,
                      **(target_extra or {})}
            return _load_current_lineup_refresh(path, Path(folder), target, _now_utc(now))

    def test_same_kickoff_still_loads(self):
        self.assertIsNotNone(self.load(ORIGINAL, "2026-12-05T22:57:06+00:00"))

    def test_advanced_kickoff_accepted_with_or_without_effective_in_target(self):
        self.assertIsNotNone(self.load(ADVANCED, "2026-12-05T22:57:06+00:00"))
        self.assertIsNotNone(self.load(ADVANCED, "2026-12-05T22:57:06+00:00",
                                       {"kickoff_effective_utc": ADVANCED}))

    def test_advanced_kickoff_narrows_the_window(self):
        # Capturado entre el kickoff adelantado y el original: ya no es prepartido.
        self.assertIsNone(self.load(ADVANCED, "2026-12-06T00:05:00+00:00", now="2026-12-06T00:10:00+00:00"))

    def test_delay_requires_matching_effective_kickoff(self):
        with self.assertRaisesRegex(StepError, "LINEUP_REFRESH_TEMPORAL_MISMATCH"):
            self.load(DELAYED, "2026-12-05T23:00:00+00:00")
        self.assertIsNotNone(self.load(DELAYED, "2026-12-05T23:00:00+00:00",
                                       {"kickoff_effective_utc": DELAYED}))

    def test_missing_kickoff_still_rejected(self):
        with self.assertRaisesRegex(StepError, "LINEUP_REFRESH_TEMPORAL_MISMATCH"):
            self.load(None, "2026-12-05T22:57:06+00:00")


if __name__ == "__main__":
    unittest.main()
