"""Pausa adaptativa y detección de partidos sin cuotas del orquestador nocturno (2026-12-22)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import nightly_batches as nb  # noqa: E402


class AdaptivePauseTest(unittest.TestCase):
    def test_pause_by_batch_size(self):
        self.assertEqual([nb._adaptive_pause_minutes(n, 60) for n in (0, 1, 4, 5, 9, 10, 20)],
                         [5, 15, 15, 30, 30, 60, 60])

    def test_cap_and_zero(self):
        self.assertEqual(nb._adaptive_pause_minutes(12, 20), 20)
        self.assertEqual(nb._adaptive_pause_minutes(3, 10), 10)
        self.assertEqual(nb._adaptive_pause_minutes(3, 0), 0)


class PacketIssuesTest(unittest.TestCase):
    def test_lists_retryable_and_unavailable_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            packet = Path(tmp) / "p1"
            packet.mkdir()
            (packet / "lote.json").write_text(json.dumps({"packet_id": "p1", "fixtures": [
                {"fixture_id": 1, "status": "REVISABLE"},
                {"fixture_id": 2, "home": "A", "away": "B", "status": "ERROR_REINTENTABLE",
                 "reason": "BWIN_SCRAPER_FAILED:1:/x/y"},
                {"fixture_id": 3, "status": "NO_DISPONIBLE_BWIN", "reason": "BWIN_EVENT_UNAVAILABLE:/x"},
                {"fixture_id": 4, "status": "DATOS_INSUFICIENTES"},
            ]}))
            got = nb._packet_fixture_issues(packet)
            self.assertEqual([(g["fixture_id"], g["status"]) for g in got],
                             [(2, "ERROR_REINTENTABLE"), (3, "NO_DISPONIBLE_BWIN")])
            self.assertEqual(got[0]["packet_id"], "p1")

    def test_missing_packet(self):
        self.assertEqual(nb._packet_fixture_issues(None), [])
        self.assertEqual(nb._packet_fixture_issues(Path("/no/existe")), [])


class UnlinkedSkippedTest(unittest.TestCase):
    def test_skipped_in_console_are_not_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            q = run / "prospective_trial" / "bwin"
            q.mkdir(parents=True)
            row = lambda fid: {"fixture_id": fid, "kickoff_madrid": "2999-01-01T20:00:00+01:00", "home": "H", "away": "A"}
            (q / "pending_manual_bwin_queue.json").write_text(json.dumps({"pending_manual": [row(1), row(2)]}))
            self.assertEqual([r["fixture_id"] for r in nb._unlinked_upcoming(run)], [1, 2])
            (run / "saltados_consola.json").write_text(json.dumps({"league": [], "fixture": [2]}))
            self.assertEqual([r["fixture_id"] for r in nb._unlinked_upcoming(run)], [1])


if __name__ == "__main__":
    unittest.main()
