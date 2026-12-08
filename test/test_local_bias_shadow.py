from __future__ import annotations

import unittest

from bet_engine.modeling.distributions import dixon_coles_joint_grid
from bet_engine.modeling.local_bias_shadow import shadow_goal_probs, shadow_prob_for_key


class ShadowTests(unittest.TestCase):
    def test_suma_uno_y_sube_local_y_over(self) -> None:
        s = shadow_goal_probs(1.5, 1.3)
        self.assertAlmostEqual(s["p_home"] + s["p_draw"] + s["p_away"], 1.0, places=6)
        base = dixon_coles_joint_grid(1.5, 1.3, rho=-0.04, max_goals=12)
        base_home = sum(p for i, r in enumerate(base) for j, p in enumerate(r) if i > j)
        self.assertGreater(s["p_home"], base_home)

    def test_helper_del_pipeline(self) -> None:
        import prematch_hour_batch as hb
        report = {"historical_depth_comparison": {"window_comparison_l6_l10_l20": {"L20": {"lambda_home": 1.5, "lambda_away": 1.3}}}}
        self.assertIsNotNone(hb._shadow_local_bias_prob(report, "home_win"))
        self.assertIsNone(hb._shadow_local_bias_prob({}, "home_win"))

    def test_prob_por_clave(self) -> None:
        o = shadow_prob_for_key(1.5, 1.3, "over_2_5_goals")
        u = shadow_prob_for_key(1.5, 1.3, "under_2_5_goals")
        self.assertAlmostEqual(o + u, 1.0)
        self.assertIsNone(shadow_prob_for_key(1.5, 1.3, "btts_yes"))
        self.assertIsNone(shadow_prob_for_key(None, 1.3, "home_win"))


if __name__ == "__main__":
    unittest.main()
