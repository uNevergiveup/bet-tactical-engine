"""Lote 2026-12-08 20:00: derivadas de resultado en cruces entre ligas sin Elo.

El motor daba al Bayern un 47 % de ganar ante el Slavia (mercado 79 %) y "Descanso o final → X" salía
con 49,5 % frente al 31,5 % del precio. El 1X2 ya estaba frenado; sus derivadas no."""

from unittest import TestCase

from bet_engine.context.engine_numbers import (
    MOTOR_WARNING_CROSS_LEAGUE, build_engine_numbers, motor_warning, preselection_numbers,
    price_anchored_despite_leak,
)
from bet_engine.markets.staking_and_policy import evaluate_collective_quant_policy


def _policy(family, cross, odd=2.9, p=0.4945, **kw):
    return evaluate_collective_quant_policy(
        market_family=family, direction=None, temporal_scope="FT", odd=odd, p_model=p, p_low=0.3,
        p_high=0.6, raw_sample_n=15, effective_sample_n=10, is_cross_league=cross, **kw)


class CrossLeagueResultFamiliesTest(TestCase):
    def test_derived_result_families_get_cross_league_guard(self):
        for fam in ("HT_OR_FT", "RESULT_AT_MINUTE", "WINNING_MARGIN", "WIN_TO_NIL", "1X2"):
            qp = _policy(fam, True)
            self.assertTrue(qp["leak_guard_blocked"], fam)
            self.assertIn("FUGA_1X2_INTERLIGA_SIN_AJUSTE_ELO", qp["blocking_reasons"], fam)
            self.assertTrue(price_anchored_despite_leak(fam, qp), fam)
            self.assertEqual(motor_warning(qp["blocking_reasons"]), MOTOR_WARNING_CROSS_LEAGUE)

    def test_same_league_and_non_result_families_unchanged(self):
        qp = _policy("HT_OR_FT", False)
        self.assertNotIn("FUGA_1X2_INTERLIGA_SIN_AJUSTE_ELO", qp["blocking_reasons"])
        self.assertIsNone(motor_warning(qp["blocking_reasons"]))
        goals = _policy("GOALS_TEAM", True, odd=2.65, p=0.42)
        self.assertNotIn("FUGA_1X2_INTERLIGA_SIN_AJUSTE_ELO", goals["blocking_reasons"])
        self.assertFalse(price_anchored_despite_leak("GOALS_TEAM", goals))

    def test_other_leaks_still_exclude_result_family(self):
        # Cola extrema (cuota > 4,20) además del cruce entre ligas: no se rescata.
        qp = _policy("HT_OR_FT", True, odd=6.0, p=0.2)
        self.assertTrue(any(b.startswith("COLA_EXTREMA") for b in qp["blocking_reasons"]))
        self.assertFalse(price_anchored_despite_leak("HT_OR_FT", qp))

    def test_preselection_and_closing_numbers_carry_warning(self):
        qp = _policy("HT_OR_FT", True)
        qp["p_model_raw"] = None
        option = {"selection_id": "s1", "odd": 2.9, "market_family": "HT_OR_FT", "quant_policy": qp}
        two_way = {"selection_id": "s2", "odd": 1.9, "market_family": "GOALS_FT",
                   "quant_policy": {"opposite_odd": 1.9, "market_overround": 0.09, "p_market_fair": 0.5}}
        nums = preselection_numbers([option, two_way])["s1"]
        self.assertEqual(nums["aviso_motor"], MOTOR_WARNING_CROSS_LEAGUE)
        entry = {"selection_id": "s1", "canonical_key": "k1", "odd": 2.9, "market_family": "HT_OR_FT",
                 "market_header_literal": "Descanso o final del partido", "selection_literal": "X"}
        numbers = build_engine_numbers(
            fixture_id=1, catalog_entries=[entry], verified_odds={"k1": 2.9},
            model_options=[{"selection_key": "k1", "p_model": 0.4945, "p_low": 0.3, "p_high": 0.6,
                            "raw_sample_n": 15}],
            devig_map={"other": {"market_way": 2, "overround": 0.09}}, calibration_for=lambda fam: {}, quant_policy_for=lambda e, o, d: qp)
        row = numbers["filas"][0]
        self.assertEqual(row["aviso_motor"], MOTOR_WARNING_CROSS_LEAGUE)
        # El ancla de una familia de resultado sigue siendo el precio, no la p inflada del motor.
        self.assertLess(row["ancla"]["p"], 0.40)
