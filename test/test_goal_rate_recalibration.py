"""Recalibración de la λ de goles por equipo (2026-12-05).

El baseline 2.0_2.1A comprimía λ hacia la media (favorito que marca poco, débil que marca
mucho). Producción aplica λ' = level·prior + stretch·(λ − prior) solo a la métrica "goals".
"""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import bet_engine.modeling.distributions as D
from bet_engine.context.observation_store import HistoricalTeamMatch, MatchObservationBundle
from bet_engine.markets import calibration_accreditation as ca

ROOT = Path(__file__).resolve().parents[1]


def _match(fid: int, team: int, opp: int, venue: str, gf: int, ga: int, days: int) -> HistoricalTeamMatch:
    ko = (datetime(2026, 11, 30, 18, tzinfo=timezone.utc) - timedelta(days=days)).isoformat()
    return HistoricalTeamMatch(
        fixture_id=fid, team_id=team, opponent_id=opp, kickoff_utc=ko, available_at_utc=ko,
        league_id=140, league_name="La Liga", season=2026, competition_stratum="DOMESTIC_LEAGUE",
        venue=venue, status="FT", coach_id=None, coach_name=None, red_card_distortion=False,
        own_metrics={"goals": float(gf), "goals_h1": float(gf) / 2, "corners": 6.0},
        conceded_metrics={"goals": float(ga), "goals_h1": float(ga) / 2, "corners": 4.0},
        has_detailed_stats=True, source="test",
    )


def _bundle(home_scores: int, away_scores: int) -> MatchObservationBundle:
    """Local que marca `home_scores` y no encaja; visitante que marca `away_scores` y encaja 2."""
    home = tuple(_match(1000 + i, 1, 50 + i, "HOME" if i % 2 else "AWAY", home_scores, 0, 7 * i + 3) for i in range(12))
    away = tuple(_match(2000 + i, 2, 80 + i, "AWAY" if i % 2 else "HOME", away_scores, 2, 7 * i + 4) for i in range(12))
    return MatchObservationBundle(
        event_id="9", fixture_id=9, league_id=140, season=2026, kickoff_utc="2026-12-01T20:00:00+00:00",
        cutoff_utc="2026-12-01T19:00:00+00:00", home_id=1, away_id=2, home_name="Local", away_name="Visitante",
        home_matches=home, away_matches=away, facts=(), contextual_evidence=(), rejected_records=(),
        windows={}, source_sha256="test",
    )


class GoalRateRecalibrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = dict(D.GOAL_RATE_RECALIBRATION)

    def tearDown(self) -> None:
        D.GOAL_RATE_RECALIBRATION.clear()
        D.GOAL_RATE_RECALIBRATION.update(self._saved)

    def _model(self, bundle: MatchObservationBundle, **cfg: float):
        D.GOAL_RATE_RECALIBRATION.update(cfg)
        return D.CoherentMatchModeler.build_model(bundle)

    def test_formula_stretches_around_prior(self) -> None:
        D.GOAL_RATE_RECALIBRATION.update({"stretch": 1.25, "level": 1.04})
        self.assertAlmostEqual(D.recalibrate_goal_rate(1.56, 1.56), 1.04 * 1.56)
        self.assertAlmostEqual(D.recalibrate_goal_rate(2.30, 1.56), 1.04 * 1.56 + 1.25 * 0.74)
        self.assertAlmostEqual(D.recalibrate_goal_rate(0.80, 1.26), 1.04 * 1.26 - 1.25 * 0.46)
        self.assertEqual(D.recalibrate_goal_rate(0.0, 1.56), 0.05)

    def test_neutral_config_reproduces_baseline(self) -> None:
        bundle = _bundle(3, 1)
        neutral = self._model(bundle, stretch=1.0, level=1.0).families["GOALS_FT"]
        raw = D._estimate_team_rate_detailed(
            bundle.home_matches, bundle.away_matches, metric="goals", target_league_id=140, target_season=2026,
            target_stratum="DOMESTIC_LEAGUE", own_venue="HOME", opp_venue="AWAY",
            prior_mean=D._resolve_prior("goals", "DOMESTIC_LEAGUE", "HOME"),
        )
        self.assertAlmostEqual(neutral.lambda_home, raw["lambda"], places=9)

    def test_favourite_gets_more_goals_and_spread_widens(self) -> None:
        bundle = _bundle(3, 1)
        base = self._model(bundle, stretch=1.0, level=1.0).families["GOALS_FT"]
        new = self._model(bundle, stretch=1.25, level=1.04).families["GOALS_FT"]
        self.assertGreater(new.lambda_home, base.lambda_home)
        self.assertGreater(new.lambda_home - new.lambda_away, base.lambda_home - base.lambda_away)

    def test_only_goals_metric_changes(self) -> None:
        bundle = _bundle(3, 1)
        base = self._model(bundle, stretch=1.0, level=1.0)
        new = self._model(bundle, stretch=1.25, level=1.04)
        self.assertAlmostEqual(base.families["CORNERS"].lambda_home, new.families["CORNERS"].lambda_home, places=9)
        self.assertAlmostEqual(base.families["GOALS_H1"].lambda_home, new.families["GOALS_H1"].lambda_home, places=9)
        self.assertNotAlmostEqual(base.families["GOALS_FT"].lambda_home, new.families["GOALS_FT"].lambda_home, places=3)

    def test_model_version_and_configuration(self) -> None:
        self.assertEqual(D.MODEL_VERSION, "CoherentMatchModeler_2.2_goal_rate_recal")
        self.assertEqual(self._saved, {"stretch": 1.25, "level": 1.04})


class GoalRateEvidenceAndAccreditationTests(unittest.TestCase):
    def test_evidence_matches_configuration_and_improves_oos(self) -> None:
        doc = json.loads((ROOT / "audit/iteracion_2_2_goal_rate/RECALIBRACION_LAMBDA.json").read_text(encoding="utf-8"))
        self.assertTrue(doc["configured_matches_fit"])
        self.assertEqual(doc["configured_in_distributions"], {"stretch": D.GOAL_RATE_RECALIBRATION["stretch"],
                                                              "level": D.GOAL_RATE_RECALIBRATION["level"]})
        self.assertLess(doc["split"]["train_end_utc"], doc["split"]["test_start_utc"])
        base, new = doc["test_baseline"], doc["test_recalibrated"]
        self.assertGreater(new["team_goals_poisson_ll_per_team"], base["team_goals_poisson_ll_per_team"])
        self.assertLess(new["over_2_5"]["brier"], base["over_2_5"]["brier"])
        self.assertGreater(doc["paired_bootstrap_test"]["team_ll_gain_ci95"][0], 0.0)

    def test_artifact_accredits_current_code_as_limited(self) -> None:
        res = ca.assess_accreditations(league_id=140, competition_type="DOMESTIC_LEAGUE",
                                       now_utc=datetime.now(timezone.utc))
        art = json.loads((ca.ACCREDITATION_DIR / "goals_ft_domestic_league.json").read_text(encoding="utf-8"))
        # Íntegro y vigente para el código actual (hashes); el nivel final depende además del
        # contraste con el mercado (P5): LIMITADA, o NO_ACREDITADA por SIN_VENTAJA_VS_MERCADO.
        self.assertEqual(ca._level_from_metrics(art, 140)[0], ca.LEVEL_LIMITED)
        self.assertTrue(res["GOALS_FT"]["level"] == ca.LEVEL_LIMITED
                        or res["GOALS_FT"]["reason"].startswith("SIN_VENTAJA_VS_MERCADO"), res["GOALS_FT"])
        self.assertEqual(art["model_version"], D.MODEL_VERSION)


if __name__ == "__main__":
    unittest.main()
