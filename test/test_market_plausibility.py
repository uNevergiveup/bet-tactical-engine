"""Chequeo de plausibilidad contra la tabla (Paso 6 de docs/PLAN_CORRECCION_FLUJO.md):
`bet_engine.markets.plausibility.plausibility_flag`. Nunca bloquea nada; solo anota.
"""

from __future__ import annotations

import unittest

from bet_engine.markets.plausibility import plausibility_flag


def _standing(points, played, status="AVAILABLE"):
    return {"status": status, "points": points, "played": played}


def _fc(home, away):
    return {"standings": {"home": home, "away": away}}


def _option(market_family, canonical_key, p_model_raw):
    return {"market_family": market_family, "canonical_key": canonical_key,
            "quant_policy": {"p_model_raw": p_model_raw}}


class PlausibilityFlagTests(unittest.TestCase):
    def test_contradice_tabla_cuando_favorecido_es_claramente_peor(self) -> None:
        # home: 10 pts / 10 jugados = 1.0 ppg; away: 25/10 = 2.5 ppg; gap 1.5 >= 0.75
        fc = _fc(_standing(10, 10), _standing(25, 10))
        opt = _option("MATCH_RESULT_1X2", "home_win", 0.60)
        self.assertEqual(plausibility_flag(opt, fc), "CONTRADICE_TABLA")

    def test_sin_contradiccion_si_la_brecha_es_pequena(self) -> None:
        fc = _fc(_standing(20, 10), _standing(22, 10))  # gap 0.2
        opt = _option("MATCH_RESULT_1X2", "home_win", 0.60)
        self.assertIsNone(plausibility_flag(opt, fc))

    def test_modelo_no_favorece_ese_lado_no_marca(self) -> None:
        # p_model_raw <= 0.5: el modelo no favorece realmente a home.
        fc = _fc(_standing(10, 10), _standing(25, 10))
        opt = _option("MATCH_RESULT_1X2", "home_win", 0.45)
        self.assertIsNone(plausibility_flag(opt, fc))

    def test_empate_no_tiene_lado_no_marca(self) -> None:
        fc = _fc(_standing(10, 10), _standing(25, 10))
        opt = _option("MATCH_RESULT_1X2", "draw", 0.60)
        self.assertIsNone(plausibility_flag(opt, fc))

    def test_double_chance_1x_favorece_home(self) -> None:
        fc = _fc(_standing(10, 10), _standing(25, 10))
        opt = _option("DOUBLE_CHANCE", "double_chance_1x", 0.70)
        self.assertEqual(plausibility_flag(opt, fc), "CONTRADICE_TABLA")

    def test_double_chance_12_no_tiene_lado_no_marca(self) -> None:
        fc = _fc(_standing(10, 10), _standing(25, 10))
        opt = _option("DOUBLE_CHANCE", "double_chance_12", 0.70)
        self.assertIsNone(plausibility_flag(opt, fc))

    def test_handicap_sufijo_home(self) -> None:
        fc = _fc(_standing(10, 10), _standing(25, 10))
        opt = _option("EUROPEAN_HANDICAP_1X2", "eh_p1_home", 0.60)
        self.assertEqual(plausibility_flag(opt, fc), "CONTRADICE_TABLA")

    def test_pocos_partidos_jugados_no_marca(self) -> None:
        fc = _fc(_standing(5, 5), _standing(20, 5))  # played < 8
        opt = _option("MATCH_RESULT_1X2", "home_win", 0.60)
        self.assertIsNone(plausibility_flag(opt, fc))

    def test_standings_no_disponibles_no_marca(self) -> None:
        fc = _fc({"status": "NOT_AVAILABLE"}, {"status": "NOT_AVAILABLE"})
        opt = _option("MATCH_RESULT_1X2", "home_win", 0.60)
        self.assertIsNone(plausibility_flag(opt, fc))

    def test_familia_no_cubierta_no_marca(self) -> None:
        fc = _fc(_standing(10, 10), _standing(25, 10))
        opt = _option("BTTS", "btts_yes", 0.90)
        self.assertIsNone(plausibility_flag(opt, fc))

    def test_sin_football_context_no_rompe(self) -> None:
        opt = _option("MATCH_RESULT_1X2", "home_win", 0.60)
        self.assertIsNone(plausibility_flag(opt, None))


if __name__ == "__main__":
    unittest.main()
