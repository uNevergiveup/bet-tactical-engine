"""Hallazgo 5 (auditoría hour_batches 2026-12-02): liquidación de selecciones derivadas de la
grilla de goles contra el marcador final real."""

from __future__ import annotations

import unittest

from bet_engine.markets.goal_grid_settlement import (
    NOT_SUPPORTED,
    PUSH,
    settle_goal_grid_selection,
    settle_selection_record,
)


class TestGoalGridSettlement(unittest.TestCase):
    def test_goals_ft_over_under_total(self) -> None:
        self.assertTrue(settle_goal_grid_selection("GOALS_FT", "over_2_5_goals", hg=2, ag=1))
        self.assertFalse(settle_goal_grid_selection("GOALS_FT", "over_2_5_goals", hg=1, ag=1))
        self.assertTrue(settle_goal_grid_selection("GOALS_FT", "under_2_5_goals", hg=1, ag=1))
        self.assertFalse(settle_goal_grid_selection("GOALS_FT", "under_2_5_goals", hg=2, ag=1))

    def test_goals_team_side_scoped(self) -> None:
        self.assertTrue(settle_goal_grid_selection("GOALS_TEAM", "home_over_1_5_goals", hg=2, ag=0))
        self.assertFalse(settle_goal_grid_selection("GOALS_TEAM", "home_over_1_5_goals", hg=1, ag=3))
        self.assertTrue(settle_goal_grid_selection("GOALS_TEAM", "away_under_0_5_goals", hg=2, ag=0))

    def test_match_result_1x2_accepts_catalog_and_evaluator_names(self) -> None:
        # Corrección de revisión (bug silencioso): bwin_catalog.py emite "1X2" en crudo en
        # comparisons/cierre.json; sin normalizar, esto salía siempre NOT_SUPPORTED en
        # producción aunque "MATCH_RESULT_1X2" (nombre interno del evaluador) sí funcionara.
        for fam in ("1X2", "MATCH_RESULT_1X2", "match_result_1x2"):
            self.assertTrue(settle_goal_grid_selection(fam, "home_win", hg=2, ag=1), fam)
            self.assertTrue(settle_goal_grid_selection(fam, "draw", hg=1, ag=1), fam)
            self.assertTrue(settle_goal_grid_selection(fam, "away_win", hg=0, ag=1), fam)
            self.assertFalse(settle_goal_grid_selection(fam, "home_win", hg=0, ag=1), fam)

    def test_double_chance(self) -> None:
        self.assertTrue(settle_goal_grid_selection("DOUBLE_CHANCE", "double_chance_1x", hg=1, ag=1))
        self.assertFalse(settle_goal_grid_selection("DOUBLE_CHANCE", "double_chance_1x", hg=0, ag=1))
        self.assertTrue(settle_goal_grid_selection("DOUBLE_CHANCE", "double_chance_12", hg=2, ag=1))
        self.assertFalse(settle_goal_grid_selection("DOUBLE_CHANCE", "double_chance_12", hg=1, ag=1))

    def test_btts(self) -> None:
        self.assertTrue(settle_goal_grid_selection("BTTS", "btts_yes", hg=1, ag=1))
        self.assertFalse(settle_goal_grid_selection("BTTS", "btts_yes", hg=1, ag=0))
        self.assertTrue(settle_goal_grid_selection("BTTS", "btts_no", hg=1, ag=0))

    def test_dnb_pushes_on_draw_accepts_catalog_and_evaluator_names(self) -> None:
        for fam in ("DNB", "DRAW_NO_BET"):
            self.assertEqual(settle_goal_grid_selection(fam, "dnb_home", hg=1, ag=1), PUSH, fam)
            self.assertTrue(settle_goal_grid_selection(fam, "dnb_home", hg=2, ag=1), fam)
            self.assertFalse(settle_goal_grid_selection(fam, "dnb_away", hg=2, ag=1), fam)

    def test_multigoal_team_range_and_open(self) -> None:
        self.assertTrue(settle_goal_grid_selection("MULTIGOAL_TEAM", "home_multigoal_1_2", hg=2, ag=0))
        self.assertFalse(settle_goal_grid_selection("MULTIGOAL_TEAM", "home_multigoal_1_2", hg=3, ag=0))
        self.assertTrue(settle_goal_grid_selection("MULTIGOAL_TEAM", "away_multigoal_5_plus", hg=0, ag=5))
        self.assertFalse(settle_goal_grid_selection("MULTIGOAL_TEAM", "away_multigoal_5_plus", hg=0, ag=4))

    def test_result_and_goals(self) -> None:
        self.assertTrue(settle_goal_grid_selection("RESULT_AND_GOALS", "result_and_goals_home_win_over_2_5", hg=3, ag=0))
        # Resultado correcto pero línea de goles no cumplida -> pierde
        self.assertFalse(settle_goal_grid_selection("RESULT_AND_GOALS", "result_and_goals_home_win_over_2_5", hg=1, ag=0))
        # Resultado incorrecto -> pierde sin mirar la línea
        self.assertFalse(settle_goal_grid_selection("RESULT_AND_GOALS", "result_and_goals_home_win_over_2_5", hg=0, ag=1))
        self.assertTrue(settle_goal_grid_selection("RESULT_AND_GOALS", "result_and_goals_draw_under_2_5", hg=1, ag=1))

    def test_unsupported_family_or_key_never_guesses(self) -> None:
        # Desde 2026-12-08 el hándicap europeo ±1..±3 se liquida; una línea fuera de soporte no se adivina.
        self.assertEqual(settle_goal_grid_selection("EUROPEAN_HANDICAP_1X2", "eh_m4_home", hg=1, ag=0), NOT_SUPPORTED)
        self.assertEqual(settle_goal_grid_selection("CORNERS_TOTAL", "over_8_5_corners", hg=1, ag=0), NOT_SUPPORTED)
        self.assertEqual(settle_goal_grid_selection("GOALS_FT", "unparseable_key", hg=1, ag=0), NOT_SUPPORTED)
        self.assertEqual(settle_goal_grid_selection(None, None, hg=1, ag=0), NOT_SUPPORTED)

    def test_settle_selection_record_shape(self) -> None:
        rec = settle_selection_record(
            {"selection_id": "s1", "market_family": "GOALS_FT", "canonical_key": "over_2_5_goals",
             "market_header_literal": "Total de goles", "selection_literal": "Más de 2,5", "odd": "1.85"},
            hg=3, ag=1,
        )
        self.assertEqual(rec["outcome"], True)
        self.assertEqual(rec["status"], "SETTLED")
        self.assertEqual(rec["selection_id"], "s1")

        rec_unsupported = settle_selection_record(
            {"selection_id": "s2", "market_family": "HANDICAP_1_2", "canonical_key": "ah_home_m1_0"},
            hg=1, ag=0,
        )
        self.assertEqual(rec_unsupported["status"], NOT_SUPPORTED)


if __name__ == "__main__":
    unittest.main()
