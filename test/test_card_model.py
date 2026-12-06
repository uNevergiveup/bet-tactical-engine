"""Familia CARDS (bet_engine/modeling/card_model.py): tarjetas como las liquida Bwin, amarilla 1 +
roja 2, sin descartar los partidos con roja, y enganchada al modelo y al evaluador de mercados."""

import hashlib
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bet_engine.context.observation_store import HistoricalTeamMatch, MatchObservationBundle
from bet_engine.markets.bwin_evaluator import BwinMarketEvaluator
from bet_engine.modeling.card_model import build_cards_family, card_count
from bet_engine.modeling.distributions import CoherentMatchModeler
from bet_engine.modeling.tactical_enhancements import enhance_match_model

ROOT = Path(__file__).resolve().parents[1]
BASE = datetime(2026, 11, 1, 18, 0, tzinfo=timezone.utc)


def _match(fid, team, venue, yellow, red, days, opp_yellow=2.0, opp_red=0.0):
    ko = BASE - timedelta(days=days)
    own = {"goals": 1.0, "goals_h1": 0.0, "corners": 5.0, "yellow": float(yellow), "red": float(red)}
    conceded = {"goals": 1.0, "goals_h1": 0.0, "corners": 4.0, "yellow": opp_yellow, "red": opp_red}
    return HistoricalTeamMatch(
        fixture_id=fid, team_id=team, opponent_id=999, kickoff_utc=ko.isoformat(),
        available_at_utc=(ko + timedelta(hours=3)).isoformat(), league_id=100, league_name="Primera A",
        season=2026, competition_stratum="DOMESTIC_LEAGUE", venue=venue, status="FT", coach_id=None,
        coach_name=None, red_card_distortion=red > 0 or opp_red > 0, own_metrics=own,
        conceded_metrics=conceded, has_detailed_stats=True, source="test")


def _bundle(home_reds=0.0):
    home = tuple(_match(100 + i, 1, "HOME" if i % 2 else "AWAY", 3, home_reds if i < 4 else 0, i + 3) for i in range(10))
    away = tuple(_match(200 + i, 2, "AWAY" if i % 2 else "HOME", 2, 0, i + 3) for i in range(10))
    return MatchObservationBundle(
        event_id="e", fixture_id=1, league_id=100, season=2026, kickoff_utc=BASE.isoformat(),
        cutoff_utc=(BASE - timedelta(hours=1)).isoformat(), home_id=1, away_id=2, home_name="H", away_name="A",
        home_matches=home, away_matches=away, facts=(), contextual_evidence=(), rejected_records=(),
        windows={}, source_sha256="0" * 64)


class CardModelTest(unittest.TestCase):
    def test_card_count_follows_bwin_rule(self):
        self.assertEqual(card_count({"yellow": 3, "red": 1}), 5.0)
        self.assertEqual(card_count({"yellow": 2, "red": None}), 2.0)
        self.assertIsNone(card_count({"yellow": None, "red": 1}))

    def test_red_card_matches_are_kept_and_raise_the_rate(self):
        clean = build_cards_family(_bundle(0.0))
        with_reds = build_cards_family(_bundle(1.0))
        # Los 4 partidos con roja siguen en la muestra (n=10) y suben la tasa del local.
        self.assertEqual(with_reds.home_sample_n, 10)
        self.assertGreater(with_reds.lambda_home, clean.lambda_home + 0.3)

    def test_enhanced_model_prices_bwin_card_lines_with_cards_family(self):
        bundle = _bundle(1.0)
        model = enhance_match_model(bundle, CoherentMatchModeler.build_model(bundle))
        self.assertIn("CARDS", model.families)
        self.assertGreater(model.families["CARDS"].lambda_total, model.families["YELLOW_CARDS"].lambda_total)
        opts = {o.selection_key: o for o in BwinMarketEvaluator.evaluate_standard_markets(
            bundle, model, odds_map={"over_5_5_cards": 1.49, "under_5_5_cards": 2.35, "home_over_2_5_cards": 1.80})}
        self.assertEqual(opts["over_5_5_cards"].market_family, "CARDS")
        self.assertIsNotNone(opts["over_5_5_cards"].p_model)
        self.assertAlmostEqual(opts["over_5_5_cards"].p_model + opts["under_5_5_cards"].p_model, 1.0, places=3)
        self.assertIsNotNone(opts["home_over_2_5_cards"].p_model)

    def test_goals_calibration_artifact_still_matches_code(self):
        # El modelo de tarjetas vive fuera de distributions.py para no invalidar la calibración de goles.
        artifact = json.loads((ROOT / "config/calibration/goals_ft_domestic_league.json").read_text(encoding="utf-8"))
        for rel, sha in artifact["code_hashes"].items():
            self.assertEqual(hashlib.sha256((ROOT / rel).read_bytes()).hexdigest(), sha, rel)


if __name__ == "__main__":
    unittest.main()
