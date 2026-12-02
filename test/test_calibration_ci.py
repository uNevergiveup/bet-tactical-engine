"""IC bootstrap de la mejora de Brier del artefacto de calibración (paso 7 del plan)."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "generate_calibration_artifact", Path(__file__).resolve().parents[1] / "tools" / "generate_calibration_artifact.py"
)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)


class PairedBootstrapTests(unittest.TestCase):
    def test_valores_iguales_dan_ic_degenerado(self) -> None:
        lo, hi = gen.paired_bootstrap_mean_ci([0.01] * 50)
        self.assertAlmostEqual(lo, 0.01)
        self.assertAlmostEqual(hi, 0.01)

    def test_misma_semilla_repite(self) -> None:
        vals = [0.1, -0.05, 0.02, 0.07, -0.01, 0.03]
        self.assertEqual(gen.paired_bootstrap_mean_ci(vals), gen.paired_bootstrap_mean_ci(vals))
        lo, hi = gen.paired_bootstrap_mean_ci(vals)
        self.assertLessEqual(lo, sum(vals) / len(vals))
        self.assertGreaterEqual(hi, sum(vals) / len(vals))

    def test_mejora_brier_sintetica(self) -> None:
        rows = [{"actual_o25": "1", "p_over_2_5": "0.9"}, {"actual_o25": "0", "p_over_2_5": "0.1"}] * 20
        s = gen.brier_improvement_stats(rows)
        self.assertGreater(s["brier_improvement_ci95_low"], 0)


if __name__ == "__main__":
    unittest.main()
