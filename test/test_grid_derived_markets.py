"""Hallazgo 8 (auditoría hour_batches 2026-12-02): mercados Bwin derivables por suma pura
de la matriz conjunta de goles, sin estimación nueva."""

from __future__ import annotations

import unittest

from bet_engine.markets import grid_derived_markets as gdm
from bet_engine.modeling.distributions import dixon_coles_joint_grid


def _synthetic_grid():
    # Grilla 3x3 manual (no normalizada a propósito) para verificar sumas exactas.
    raw = [
        [0.30, 0.10, 0.05],  # i=0 (local 0 goles): j=0,1,2
        [0.20, 0.15, 0.05],  # i=1
        [0.10, 0.04, 0.01],  # i=2
    ]
    total = sum(sum(row) for row in raw)
    return [[v / total for v in row] for row in raw]


class TestGridDerivedMarkets(unittest.TestCase):
    def setUp(self) -> None:
        self.grid = _synthetic_grid()

    def test_goal_range_matches_manual_sum(self) -> None:
        # Total=0: (0,0)=0.30/total. Total<=1: (0,0)+(0,1)+(1,0) = (0.30+0.10+0.20)/total
        total = sum(sum(row) for row in [[0.30, 0.10, 0.05], [0.20, 0.15, 0.05], [0.10, 0.04, 0.01]])
        self.assertAlmostEqual(gdm.prob_goal_range(self.grid, 0, 0), round(0.30 / total, 4))
        self.assertAlmostEqual(gdm.prob_goal_range(self.grid, 0, 1), round((0.30 + 0.10 + 0.20) / total, 4))

    def test_goal_range_open_ended_equals_one_minus_below(self) -> None:
        below = gdm.prob_goal_range(self.grid, 0, 2)
        at_or_above = gdm.prob_goal_range(self.grid, 3, None)
        self.assertAlmostEqual(below + at_or_above, 1.0, places=4)

    def test_home_away_scope_partition_total(self) -> None:
        home_only = sum(gdm.prob_goal_range(self.grid, k, k, scope="home") for k in range(3))
        self.assertAlmostEqual(home_only, 1.0, places=4)

    def test_double_chance_and_goals_partitions_sum_to_double_chance(self) -> None:
        dc_1x = gdm.prob_double_chance_and_goals(self.grid, "1X", 0, None)
        under = gdm.prob_double_chance_and_goals(self.grid, "1X", 0, 1)
        over = gdm.prob_double_chance_and_goals(self.grid, "1X", 2, None)
        self.assertAlmostEqual(under + over, dc_1x, places=4)

    def test_double_chance_invalid_raises(self) -> None:
        with self.assertRaises(ValueError):
            gdm.prob_double_chance_and_goals(self.grid, "XX", 0, None)

    def test_result_and_total_partitions_sum_to_full_grid(self) -> None:
        parts = [
            gdm.prob_result_and_total(self.grid, result, 0, None)
            for result in ("home_win", "draw", "away_win")
        ]
        self.assertAlmostEqual(sum(parts), 1.0, places=4)

    def test_win_margin_exact_matches_difference_cells(self) -> None:
        total = sum(sum(row) for row in [[0.30, 0.10, 0.05], [0.20, 0.15, 0.05], [0.10, 0.04, 0.01]])
        # home gana por 1: (1,0) y (2,1) -> 0.20 + 0.04
        self.assertAlmostEqual(gdm.prob_win_margin_exact(self.grid, "home", 1), round((0.20 + 0.04) / total, 4))
        # away gana por 2: (0,2) -> 0.05
        self.assertAlmostEqual(gdm.prob_win_margin_exact(self.grid, "away", 2), round(0.05 / total, 4))

    def test_win_margin_rejects_nonpositive(self) -> None:
        with self.assertRaises(ValueError):
            gdm.prob_win_margin_exact(self.grid, "home", 0)

    def test_win_margin_at_least_sums_exact_margins_from_threshold_up(self) -> None:
        at_least_1 = gdm.prob_win_margin_at_least(self.grid, "home", 1)
        exact_sum = sum(gdm.prob_win_margin_exact(self.grid, "home", m) for m in range(1, 3))
        self.assertAlmostEqual(at_least_1, exact_sum, places=4)

    def test_result_and_btts_partition_sums_to_result(self) -> None:
        home_win = gdm.prob_result_and_total(self.grid, "home_win", 0, None)
        parts = gdm.prob_result_and_btts(self.grid, "home_win", "yes") + gdm.prob_result_and_btts(self.grid, "home_win", "no")
        self.assertAlmostEqual(parts, home_win, places=4)

    def test_double_chance_and_btts_partition_sums_to_double_chance(self) -> None:
        dc_12 = gdm.prob_double_chance_and_goals(self.grid, "12", 0, None)
        parts = gdm.prob_double_chance_and_btts(self.grid, "12", "yes") + gdm.prob_double_chance_and_btts(self.grid, "12", "no")
        self.assertAlmostEqual(parts, dc_12, places=4)

    def test_exact_total_goals_matches_range(self) -> None:
        self.assertEqual(gdm.prob_exact_total_goals(self.grid, 2), gdm.prob_goal_range(self.grid, 2, 2))

    def test_win_and_btts_excludes_clean_sheets(self) -> None:
        total = sum(sum(row) for row in [[0.30, 0.10, 0.05], [0.20, 0.15, 0.05], [0.10, 0.04, 0.01]])
        # home gana y ambos marcan: i>j, i>0, j>0 -> solo (2,1)=0.04
        self.assertAlmostEqual(gdm.prob_win_and_btts(self.grid, "home"), round(0.04 / total, 4))

    def test_odd_even_total_partition_sums_to_one(self) -> None:
        self.assertAlmostEqual(
            gdm.prob_odd_even_total(self.grid, "odd") + gdm.prob_odd_even_total(self.grid, "even"),
            1.0, places=4,
        )

    def test_against_real_dixon_coles_grid_invariants(self) -> None:
        grid = dixon_coles_joint_grid(1.6, 1.3, rho=-0.05, max_goals=12)
        # P(Over 2.5) + P(Under/Equal 2.5) == 1 usando la misma grilla que ya usa bwin_evaluator.
        under_or_eq = gdm.prob_goal_range(grid, 0, 2)
        over = gdm.prob_goal_range(grid, 3, None)
        self.assertAlmostEqual(under_or_eq + over, 1.0, places=3)
        # Resultado 1X2 debe sumar 1 sobre la misma grilla.
        total_1x2 = sum(gdm.prob_result_and_total(grid, r, 0, None) for r in ("home_win", "draw", "away_win"))
        self.assertAlmostEqual(total_1x2, 1.0, places=3)
        # Margen de victoria exacto nunca puede superar la probabilidad total de victoria de ese lado.
        home_win = gdm.prob_result_and_total(grid, "home_win", 0, None)
        margins = sum(gdm.prob_win_margin_exact(grid, "home", m) for m in range(1, 13))
        self.assertAlmostEqual(margins, home_win, places=3)


if __name__ == "__main__":
    unittest.main()
