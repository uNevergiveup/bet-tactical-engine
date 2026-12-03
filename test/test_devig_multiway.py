"""Pruebas del devig multivía (RESULT_AND_GOALS 6 vías y DOUBLE_CHANCE 3 vías) añadido a
`compute_market_devig_map` en el Paso 1 de `docs/PLAN_CORRECCION_FLUJO.md`. También cubre la
regresión de los grupos existentes (1X2, BTTS, Over/Under) para asegurar que la generalización
de `_register_group` (parámetro `probability_mass`) no altera su comportamiento.
"""

from __future__ import annotations

import unittest

from bet_engine.markets.staking_and_policy import compute_market_devig_map


class TestDevigDoubleChance(unittest.TestCase):
    def test_double_chance_trio_known_probabilities(self) -> None:
        # p(1X)=0.70, p(12)=0.85, p(X2)=0.45 con margen 10% -> odd = 1/(p*1.10)
        odds = {
            "double_chance_1x": round(1.0 / (0.70 * 1.10), 6),
            "double_chance_12": round(1.0 / (0.85 * 1.10), 6),
            "double_chance_x2": round(1.0 / (0.45 * 1.10), 6),
        }
        out = compute_market_devig_map(odds)
        self.assertEqual(set(out), set(odds))
        self.assertAlmostEqual(out["double_chance_1x"]["p_market_fair"], 0.70, places=2)
        self.assertAlmostEqual(out["double_chance_12"]["p_market_fair"], 0.85, places=2)
        self.assertAlmostEqual(out["double_chance_x2"]["p_market_fair"], 0.45, places=2)
        for k in odds:
            self.assertAlmostEqual(out[k]["overround"], 0.10, places=2)
            self.assertEqual(out[k]["market_way"], 3)
            self.assertIsNone(out[k]["opposite_odd"])

    def test_double_chance_incomplete_group_not_registered(self) -> None:
        out = compute_market_devig_map({"double_chance_1x": 1.20, "double_chance_12": 1.10})
        self.assertEqual(out, {})


class TestDevigResultAndGoals(unittest.TestCase):
    def test_result_and_goals_full_group_sums_to_one(self) -> None:
        keys = [
            "result_and_goals_home_win_over_2_5",
            "result_and_goals_home_win_under_2_5",
            "result_and_goals_draw_over_2_5",
            "result_and_goals_draw_under_2_5",
            "result_and_goals_away_win_over_2_5",
            "result_and_goals_away_win_under_2_5",
        ]
        odds = {k: 6.0 for k in keys}  # 6 vías equiprobables -> cada una 1/6
        out = compute_market_devig_map(odds)
        self.assertEqual(set(out), set(keys))
        total_p = sum(out[k]["p_market_fair"] for k in keys)
        self.assertAlmostEqual(total_p, 1.0, places=3)
        for k in keys:
            self.assertAlmostEqual(out[k]["p_market_fair"], 1.0 / 6.0, places=3)
            self.assertEqual(out[k]["market_way"], 6)
            self.assertIsNone(out[k]["opposite_odd"])

    def test_result_and_goals_incomplete_group_not_registered(self) -> None:
        keys = [
            "result_and_goals_home_win_over_2_5",
            "result_and_goals_home_win_under_2_5",
            "result_and_goals_draw_over_2_5",
            "result_and_goals_draw_under_2_5",
            "result_and_goals_away_win_over_2_5",
            # falta result_and_goals_away_win_under_2_5: grupo incompleto
        ]
        out = compute_market_devig_map({k: 6.0 for k in keys})
        self.assertEqual(out, {})

    def test_result_and_goals_two_independent_lines_both_registered(self) -> None:
        def group(line: str) -> dict[str, float]:
            return {
                f"result_and_goals_{res}_{side}_{line}": 6.0
                for res in ("home_win", "draw", "away_win")
                for side in ("over", "under")
            }

        odds = {**group("1_5"), **group("2_5")}
        out = compute_market_devig_map(odds)
        self.assertEqual(set(out), set(odds))


class TestDevigRegressionExistingGroups(unittest.TestCase):
    def test_1x2_btts_and_over_under_unaffected(self) -> None:
        odds = {
            "home_win": 2.00,
            "draw": 3.40,
            "away_win": 3.80,
            "btts_yes": 1.90,
            "btts_no": 1.90,
            "over_2_5_goals": 1.95,
            "under_2_5_goals": 1.85,
            "ah_home_m1_5": 2.05,
            "ah_away_p1_5": 1.75,
        }
        out = compute_market_devig_map(odds)
        for k in odds:
            self.assertIn(k, out)
        self.assertEqual(out["home_win"]["market_way"], 3)
        self.assertEqual(out["btts_yes"]["market_way"], 2)
        self.assertIsNotNone(out["btts_yes"]["opposite_odd"])
        self.assertEqual(out["over_2_5_goals"]["market_way"], 2)
        self.assertEqual(out["ah_home_m1_5"]["market_way"], 2)


if __name__ == "__main__":
    unittest.main()
