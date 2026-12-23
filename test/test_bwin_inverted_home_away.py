"""Sede neutral: Bwin pone local/visitante al revés que API-Football. Es un aviso, no un pendiente."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bet_engine.markets.bwin_catalog import extract_bwin_catalog  # noqa: E402
from bwin_manual_links import evaluate_observed_manual_identity  # noqa: E402

FIXTURE = {"fixture_id": 1, "home": "Al-Nassr", "away": "Al-Ahli Jeddah", "league": "Super Cup",
           "country": "Saudi-Arabia", "gender": "M"}


class InvertedHomeAwayTests(unittest.TestCase):
    def test_inverted_order_verifies(self) -> None:
        obs = {"status": "OPENED", "event_id_from_url": "7000001", "page_title": "Al Ahli Jeddah - Al Nassr | bwin",
               "title_teams_match": True, "identity_status": "NAME_AND_ABSOLUTE_TIME_MATCH",
               "event_start_machine_readable": "2026-12-22T16:00:00+00:00", "kickoff_difference_minutes": 0,
               "competition_match_score": 1.0, "page_category_compatibility": "COMPATIBLE_OR_UNKNOWN"}
        status, conflicts, pending, checks = evaluate_observed_manual_identity(
            FIXTURE, "7000001", {"status": "IDENTITY_VERIFIED_AUTOMATICALLY"}, obs)
        self.assertEqual((status, conflicts, pending), ("BWIN_MANUAL_LINK_VERIFIED", [], []))
        self.assertTrue(checks["observed_team_order"].endswith("_CONFLICT"))

    def test_inverted_1x2_does_not_cross_odds(self) -> None:
        # Bwin lista primero al visitante de la API y con un nombre que no casa: no debe quedarse de local.
        body = ("Event ID: 1\nCaptura: 2026-12-22T14:00:00+01:00\n\n"
                "MERCADO: Resultado del partido | Tiempo reglamentario\n"
                "Equipo Rarisimo : 3.5\nX : 3.4\nAl Nassr : 1.9\n")
        with tempfile.TemporaryDirectory() as td:
            txt = Path(td) / "b.txt"
            txt.write_text(body, encoding="utf-8")
            cat = extract_bwin_catalog(txt, event_id="1", home_name="Al-Nassr", away_name="Al-Ahli Jeddah")
        got = {e["canonical_key"]: float(e["odd"]) for e in cat["entries"]}
        self.assertEqual(got, {"away_win": 3.5, "draw": 3.4, "home_win": 1.9})


if __name__ == "__main__":
    unittest.main()
