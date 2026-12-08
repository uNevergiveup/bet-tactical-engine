"""Diagnóstico de sesgo local (paso 8 del plan)."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "diagnose_home_bias", Path(__file__).resolve().parents[1] / "tools" / "diagnose_home_bias.py"
)
dhb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dhb)


class GridToProbsTests(unittest.TestCase):
    def test_suma_cae_en_los_tres_resultados(self) -> None:
        grid = [[0.1, 0.1, 0.05], [0.2, 0.1, 0.1], [0.15, 0.1, 0.1]]
        p = dhb.grid_to_probs(grid)
        self.assertAlmostEqual(p["p_home"] + p["p_draw"] + p["p_away"], sum(map(sum, grid)))
        self.assertAlmostEqual(p["p_home"], 0.2 + 0.15 + 0.1)
        self.assertAlmostEqual(p["p_draw"], 0.1 + 0.1 + 0.1)
        self.assertAlmostEqual(p["p_away"], 0.1 + 0.05 + 0.1)
        # celdas con i+j>=3: (1,2), (2,1), (2,2)
        self.assertAlmostEqual(p["p_over_2_5"], 0.3)


if __name__ == "__main__":
    unittest.main()
