"""Ventana de p_model_raw autorizable por cuota (Paso 8 de docs/PLAN_CORRECCION_FLUJO.md):
`tools.limitada_window`. Solo lee las constantes reales, nunca las reimplementa con valores
propios.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tools"))

from bet_engine.markets.calibration_accreditation import (
    LIMITED_MARKET_SHRINK_MODEL_WEIGHT,
    LIMITED_MAX_MODEL_MARKET_DIVERGENCE,
)
from bet_engine.markets.staking_and_policy import MAX_MODEL_MARKET_DIVERGENCE
from limitada_window import authorized_window, build_table


class AuthorizedWindowTests(unittest.TestCase):
    def test_acreditada_sin_encogimiento_usa_divergencia_amplia(self) -> None:
        out = authorized_window(2.0, calibration_level="ACREDITADA", min_ev=0.05)
        p_mkt = 0.5
        self.assertAlmostEqual(out["p_market_fair"], p_mkt)
        self.assertAlmostEqual(out["p_model_raw_max"], p_mkt + MAX_MODEL_MARKET_DIVERGENCE)

    def test_limitada_usa_divergencia_mas_angosta(self) -> None:
        out = authorized_window(2.0, calibration_level="LIMITADA", min_ev=0.05)
        p_mkt = 0.5
        self.assertAlmostEqual(out["p_model_raw_max"], p_mkt + LIMITED_MAX_MODEL_MARKET_DIVERGENCE)

    def test_limitada_siempre_mas_estrecha_o_igual_que_acreditada(self) -> None:
        for odd in (1.5, 2.0, 2.5, 3.3, 4.2):
            acreditada = authorized_window(odd, calibration_level="ACREDITADA", min_ev=0.05)
            limitada = authorized_window(odd, calibration_level="LIMITADA", min_ev=0.05)
            self.assertLessEqual(limitada["width_pp"], acreditada["width_pp"])

    def test_ev_minimo_mas_alto_angosta_la_ventana(self) -> None:
        bajo = authorized_window(3.0, calibration_level="LIMITADA", min_ev=0.05)
        alto = authorized_window(3.0, calibration_level="LIMITADA", min_ev=0.06)
        self.assertLessEqual(alto["width_pp"], bajo["width_pp"])

    def test_ancho_nunca_negativo(self) -> None:
        for odd in (1.5, 2.2, 3.0, 4.2):
            for nivel in ("ACREDITADA", "LIMITADA"):
                out = authorized_window(odd, calibration_level=nivel, min_ev=0.06)
                self.assertGreaterEqual(out["width_pp"], 0.0)

    def test_odd_invalida_rechazada(self) -> None:
        with self.assertRaises(ValueError):
            authorized_window(1.0, calibration_level="ACREDITADA", min_ev=0.05)

    def test_build_table_cubre_niveles_y_familias(self) -> None:
        rows = build_table([2.0])
        combos = {(r["calibration_level"], r["familia"]) for r in rows}
        self.assertEqual(
            combos,
            {("ACREDITADA", "GOALS_FT"), ("ACREDITADA", "OTRAS"),
             ("LIMITADA", "GOALS_FT"), ("LIMITADA", "OTRAS")},
        )

    def test_encogimiento_coherente_con_la_constante_real(self) -> None:
        # Si w=1.0 (ACREDITADA, sin encogimiento) el límite por EV coincide con (1+min_ev)/odd.
        out = authorized_window(2.5, calibration_level="ACREDITADA", min_ev=0.05)
        esperado_ev_lo = (1.0 + 0.05) / 2.5
        self.assertGreaterEqual(out["p_model_raw_min"], round(esperado_ev_lo, 4) - 1e-9)
        self.assertEqual(LIMITED_MARKET_SHRINK_MODEL_WEIGHT, 0.50)  # supuesto documentado vigente


if __name__ == "__main__":
    unittest.main()
