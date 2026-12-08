"""Hallazgo 8 (auditoría hour_batches 2026-12-02): mercados combinados derivados de la grilla
conjunta de goles, conectados de extremo a extremo (parser -> evaluador -> política cuantitativa)
con TXT reales capturados en outputs/matches/*/inputs/cuotas_bwin_*.txt como referencia literal.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from bet_engine.context.observation_store import HistoricalTeamMatch, MatchObservationBundle
from bet_engine.markets.bwin_catalog import extract_bwin_catalog
from bet_engine.markets.bwin_evaluator import BwinMarketEvaluator
from bet_engine.markets.staking_and_policy import evaluate_collective_quant_policy
from bet_engine.modeling.distributions import CoherentMatchModeler
from prematch_hour_batch import _verified_catalog_prices

HOME, AWAY = "Getafe", "FC Iberia 1999"


def _hist_match(fid: int, team_id: int, opp_id: int, days_ago: int) -> HistoricalTeamMatch:
    from datetime import datetime, timedelta, timezone

    ko = (datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc) - timedelta(days=days_ago)).isoformat()
    own = {"goals": 1.6, "goals_h1": 0.7, "corners": 5.0, "shots": 13.0, "on_target": 4.0, "fouls": 12.0, "yellow": 2.0}
    con = {"goals": 1.3, "goals_h1": 0.5, "corners": 4.5, "shots": 11.0, "on_target": 4.0, "fouls": 13.0, "yellow": 2.0}
    return HistoricalTeamMatch(
        fixture_id=fid, team_id=team_id, opponent_id=opp_id, kickoff_utc=ko, available_at_utc=ko,
        league_id=140, league_name="La Liga", season=2026, competition_stratum="DOMESTIC_LEAGUE",
        venue="HOME" if days_ago % 2 == 0 else "AWAY", status="FT", coach_id=100 + team_id, coach_name="Coach",
        red_card_distortion=False, own_metrics=own, conceded_metrics=con, has_detailed_stats=True,
        source="API_FOOTBALL",
    )


class TestMultigoalAndResultGoalsParser(unittest.TestCase):
    """Literales tomados de outputs/matches/7897015/inputs/cuotas_bwin_7897015.txt."""

    def _catalog(self, body: str):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bwin.txt"
            p.write_text(body, encoding="utf-8")
            cat = extract_bwin_catalog(p, event_id="7897015", home_name=HOME, away_name=AWAY)
        odds, conflicts = _verified_catalog_prices(cat["entries"])
        self.assertFalse(conflicts)
        return odds, cat

    def test_team_multigoal_range_and_open_line_classified(self) -> None:
        body = "\n".join([
            "Event ID: 7897015", "Captura: 2026-11-25T16:00:00+01:00", "",
            f"MERCADO: {HOME} - Multigol",
            "1-2 Sí : 1.62", "1-3 Sí : 1.29", "5+ Sí : 15.50",
        ])
        odds, cat = self._catalog(body)
        self.assertEqual(odds["home_multigoal_1_2"], 1.62)
        self.assertEqual(odds["home_multigoal_5_plus"], 15.50)
        entries = {e["selection_literal"]: e for e in cat["entries"]}
        self.assertEqual(entries["1-2 Sí"]["market_family"], "MULTIGOAL_TEAM")
        self.assertEqual(entries["1-2 Sí"]["canonical_key"], "home_multigoal_1_2")
        self.assertEqual(entries["1-2 Sí"]["target_scope"], "HOME")
        self.assertEqual(entries["5+ Sí"]["canonical_key"], "home_multigoal_5_plus")
        self.assertEqual(entries["1-2 Sí"]["settlement_status"], "VERIFIED_STANDARD")

    def test_result_and_goals_classified_for_all_three_outcomes(self) -> None:
        body = "\n".join([
            "Event ID: 7897015", "Captura: 2026-11-25T16:00:00+01:00", "",
            "MERCADO: Resultado del partido y total de goles 2,5",
            f"{AWAY} y más de 2,5 goles : 13.00",
            f"{HOME} y más de 2,5 goles : 2.50",
            "Empate y más de 2,5 goles : 17.50",
            f"{AWAY} y menos de 2,5 goles : 10.00",
            f"{HOME} y menos de 2,5 goles : 2.90",
            "Empate y menos de 2,5 goles : 4.50",
        ])
        odds, cat = self._catalog(body)
        self.assertEqual(odds["result_and_goals_away_win_over_2_5"], 13.00)
        self.assertEqual(odds["result_and_goals_home_win_over_2_5"], 2.50)
        self.assertEqual(odds["result_and_goals_draw_over_2_5"], 17.50)
        self.assertEqual(odds["result_and_goals_home_win_under_2_5"], 2.90)
        entries = {e["selection_literal"]: e for e in cat["entries"]}
        self.assertEqual(entries[f"{HOME} y más de 2,5 goles"]["market_family"], "RESULT_AND_GOALS")
        self.assertEqual(entries["Empate y más de 2,5 goles"]["canonical_key"], "result_and_goals_draw_over_2_5")

    def test_unresolved_team_in_multigoal_header_fails_closed(self) -> None:
        body = "\n".join([
            "Event ID: 7897015", "Captura: 2026-11-25T16:00:00+01:00", "",
            "MERCADO: Equipo Desconocido - Multigol",
            "1-2 Sí : 1.62",
        ])
        _, cat = self._catalog(body)
        entry = cat["entries"][0]
        self.assertEqual(entry["market_family"], "MULTIGOAL_TEAM")
        self.assertIsNone(entry["canonical_key"])
        self.assertEqual(entry["settlement_status"], "SETTLEMENT_UNVERIFIED")


class TestMultigoalAndResultGoalsEvaluator(unittest.TestCase):
    def setUp(self) -> None:
        home_matches = tuple(_hist_match(1000 + i, 1, 2, i + 1) for i in range(10))
        away_matches = tuple(_hist_match(2000 + i, 2, 1, i + 1) for i in range(10))
        self.bundle = MatchObservationBundle(
            event_id="7897015", fixture_id=7897015, league_id=140, season=2026,
            kickoff_utc="2026-12-02T20:00:00+00:00", cutoff_utc="2026-12-02T19:00:00+00:00",
            home_id=1, away_id=2, home_name=HOME, away_name=AWAY,
            home_matches=home_matches, away_matches=away_matches, facts=(), contextual_evidence=(),
            rejected_records=(), windows={}, source_sha256="test",
        )
        self.model = CoherentMatchModeler.build_model(self.bundle, history_limit=20)

    def test_multigoal_and_result_goals_get_p_model_from_odds(self) -> None:
        odds = {"home_multigoal_1_2": 1.62, "result_and_goals_home_win_over_2_5": 2.50}
        options = {
            opt.selection_key: opt
            for opt in BwinMarketEvaluator.evaluate_standard_markets(self.bundle, self.model, odds_map=odds)
        }
        self.assertIn("home_multigoal_1_2", options)
        self.assertIn("result_and_goals_home_win_over_2_5", options)
        mg = options["home_multigoal_1_2"]
        self.assertEqual(mg.market_family, "MULTIGOAL_TEAM")
        self.assertIsNotNone(mg.p_model)
        self.assertTrue(0.0 < mg.p_model < 1.0)
        rg = options["result_and_goals_home_win_over_2_5"]
        self.assertEqual(rg.market_family, "RESULT_AND_GOALS")
        self.assertIsNotNone(rg.p_model)

    def test_quant_policy_blocks_without_market_fair_same_as_goals_ft(self) -> None:
        """Sin par devig de 2 vías, estas familias fallan cerrado igual que GOALS_FT sin p_market_fair."""
        odds = {"home_multigoal_1_2": 1.62}
        options = {
            opt.selection_key: opt
            for opt in BwinMarketEvaluator.evaluate_standard_markets(self.bundle, self.model, odds_map=odds)
        }
        mg = options["home_multigoal_1_2"]
        res = evaluate_collective_quant_policy(
            market_family="MULTIGOAL_TEAM", direction="between", temporal_scope="FT",
            odd=1.62, p_model=mg.p_model, p_low=mg.p_low, p_high=mg.p_high,
            raw_sample_n=mg.raw_sample_n, effective_sample_n=mg.effective_sample_n,
            devig_info=None, calibration={"level": "ACREDITADA", "calibration_status": "CALIBRATED_OUT_OF_SAMPLE",
                                           "reason": "TEST"},
        )
        self.assertFalse(res["bet_authorized"])
        self.assertIn("DIVERGENCIA_MODELO_MERCADO_NO_VERIFICABLE(sin_p_market_fair)", res["blocking_reasons"])


if __name__ == "__main__":
    unittest.main()
