"""Métricas del ledger (paso 6 del plan)."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

from bet_engine.ledger import metrics, store

_spec = importlib.util.spec_from_file_location("ledger_cli", Path(__file__).resolve().parents[1] / "tools" / "ledger_cli.py")
ledger_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ledger_cli)


def _rows(n, p_model, p_market, y):
    return [{"p_model_raw": p_model, "p_market_fair_last": p_market, "p_market_fair_open": p_market,
             "result": y, "bet_authorized": 1, "stake_pct": 1.0, "odd_open": 2.0} for _ in range(n)]


class MetricsTests(unittest.TestCase):
    def test_modelo_mejor(self) -> None:
        d = metrics.paired_brier_diff(_rows(50, 0.9, 0.5, 1))
        self.assertTrue(all(x > 0 for x in d))
        lo, hi = metrics.bootstrap_ci(d)
        self.assertGreater(lo, 0)

    def test_modelo_peor(self) -> None:
        d = metrics.paired_brier_diff(_rows(50, 0.2, 0.6, 1))
        self.assertTrue(all(x < 0 for x in d))
        self.assertLess(metrics.bootstrap_ci(d)[1], 0)

    def test_n_pequeno_sin_ic(self) -> None:
        s = metrics.summarize(_rows(5, 0.9, 0.5, 1), min_n=30)
        self.assertEqual(s["ic_paired_brier_diff"], "n_insuficiente")
        self.assertEqual(s["ic_clv"], "n_insuficiente")

    def test_determinista(self) -> None:
        vals = [0.1, -0.2, 0.3, 0.05, -0.1, 0.2]
        self.assertEqual(metrics.bootstrap_ci(vals), metrics.bootstrap_ci(vals))

    def test_clv_y_roi(self) -> None:
        rows = [{"p_market_fair_open": 0.4, "p_market_fair_last": 0.44}]
        self.assertAlmostEqual(metrics.clv_fair(rows)[0], 0.1)
        roi = metrics.roi_flat([
            {"bet_authorized": 1, "result": 1, "stake_pct": 1.0, "odd_open": 2.0},
            {"bet_authorized": 1, "result": 0, "stake_pct": 1.0, "odd_open": 2.0},
            {"bet_authorized": 0, "result": 1, "stake_pct": 1.0, "odd_open": 2.0},
        ])
        self.assertEqual(roi["n"], 2)
        self.assertAlmostEqual(roi["roi"], 0.0)

    def test_sombra_vs_modelo(self) -> None:
        rows = [{"p_model_raw": 0.4, "p_shadow_local_bias": 0.6, "result": 1} for _ in range(40)]
        d = metrics.paired_brier_diff_shadow(rows)
        self.assertTrue(all(x > 0 for x in d))  # la sombra acierta más
        s = metrics.summarize(rows, min_n=30)
        self.assertEqual(s["n_shadow"], 40)
        self.assertGreater(s["ic_shadow_vs_model"][0], 0)

    def test_report_db_vacia(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = ledger_cli.build_report(Path(td) / "l.sqlite")
        self.assertEqual(rep["total"]["n"], 0)
        self.assertEqual(rep["by_market_family"], {})


if __name__ == "__main__":
    unittest.main()
