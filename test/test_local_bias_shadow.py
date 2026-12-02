from __future__ import annotations

import unittest

from bet_engine.modeling.distributions import dixon_coles_joint_grid
from bet_engine.modeling.local_bias_shadow import shadow_goal_probs


class ShadowTests(unittest.TestCase):
    def test_suma_uno_y_sube_local_y_over(self) -> None:
        s = shadow_goal_probs(1.5, 1.3)
        self.assertAlmostEqual(s["p_home"] + s["p_draw"] + s["p_away"], 1.0, places=6)
        base = dixon_coles_joint_grid(1.5, 1.3, rho=-0.04, max_goals=12)
        base_home = sum(p for i, r in enumerate(base) for j, p in enumerate(r) if i > j)
        self.assertGreater(s["p_home"], base_home)


if __name__ == "__main__":
    unittest.main()
