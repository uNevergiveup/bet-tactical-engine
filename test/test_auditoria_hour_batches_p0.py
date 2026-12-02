"""Regresiones de la auditoría hour_batches 2026-12-02 (hallazgos P0/P1)."""

from __future__ import annotations

import unittest

from bet_engine.markets.staking_and_policy import (
    MAX_MODEL_MARKET_DIVERGENCE,
    evaluate_collective_quant_policy,
)


def _goals_ft(**overrides):
    kwargs = dict(
        market_family="GOALS_FT",
        direction="OVER",
        temporal_scope="FT",
        odd=1.75,
        p_model=0.65,
        p_low=0.54,
        p_high=0.75,
        raw_sample_n=16,
        effective_sample_n=13.5,
        devig_info={"p_market_fair": 0.545, "overround": 0.052},
    )
    kwargs.update(overrides)
    return evaluate_collective_quant_policy(**kwargs)


class TestExtremeModelMarketDivergence(unittest.TestCase):
    def test_reference_case_still_authorized(self) -> None:
        self.assertTrue(_goals_ft()["bet_authorized"])

    def test_real_case_0807_vs_043_at_215_is_blocked(self) -> None:
        # Caso real: p_model_raw 0.8068 vs p_mercado_limpia 0.43 con cuota 2.15 (antes autorizado).
        res = _goals_ft(odd=2.15, p_model=0.8068, p_low=0.70, p_high=0.88,
                        devig_info={"p_market_fair": 0.43, "overround": 0.05})
        self.assertFalse(res["bet_authorized"])
        self.assertEqual(res["status"], "REVISION_DIVERGENCIA_EXTREMA")
        self.assertTrue(res["model_market_divergence_review"])
        self.assertEqual(res["raw_kelly_stake_pct"], 0.0)
        self.assertTrue(res["blocking_reasons"][0].startswith("DIVERGENCIA_EXTREMA_MODELO_MERCADO"))

    def test_block_is_independent_of_odd_and_sign(self) -> None:
        for odd in (1.30, 2.15, 2.90):
            res = _goals_ft(odd=odd, p_model=0.80, p_low=0.70, p_high=0.88,
                            devig_info={"p_market_fair": 0.80 - MAX_MODEL_MARKET_DIVERGENCE - 0.01})
            self.assertFalse(res["bet_authorized"], odd)
            self.assertEqual(res["status"], "REVISION_DIVERGENCIA_EXTREMA", odd)
        low = _goals_ft(p_model=0.30, devig_info={"p_market_fair": 0.55})
        self.assertFalse(low["bet_authorized"])
        self.assertEqual(low["status"], "REVISION_DIVERGENCIA_EXTREMA")

    def test_missing_market_fair_fails_closed(self) -> None:
        res = _goals_ft(devig_info=None)
        self.assertFalse(res["bet_authorized"])
        self.assertIn("DIVERGENCIA_MODELO_MERCADO_NO_VERIFICABLE(sin_p_market_fair)", res["blocking_reasons"])


class TestSampleGateUsesEffectiveN(unittest.TestCase):
    def test_real_case_n_raw_14_n_eff_725_is_blocked(self) -> None:
        res = _goals_ft(raw_sample_n=14, effective_sample_n=7.25)
        self.assertFalse(res["bet_authorized"])
        self.assertTrue(any(b.startswith("MUESTRA_GOLES_INSUFICIENTE(n_gate=7.25<10")
                            for b in res["blocking_reasons"]), res["blocking_reasons"])

    def test_gate_passes_when_both_above_minimum(self) -> None:
        self.assertTrue(_goals_ft(raw_sample_n=14, effective_sample_n=10.0)["bet_authorized"])

    def test_n_eff_above_raw_does_not_inflate_gate(self) -> None:
        res = _goals_ft(raw_sample_n=9, effective_sample_n=15.0)
        self.assertFalse(res["bet_authorized"])
        self.assertTrue(any(b.startswith("MUESTRA_GOLES_INSUFICIENTE(n_gate=9.00<10")
                            for b in res["blocking_reasons"]))

    def test_cross_league_minimum_uses_effective_n(self) -> None:
        res = _goals_ft(raw_sample_n=16, effective_sample_n=11.0, is_cross_league=True)
        self.assertTrue(any(b.startswith("MUESTRA_GOLES_INSUFICIENTE(n_gate=11.00<12")
                            for b in res["blocking_reasons"]))

    def test_missing_effective_n_fails_closed(self) -> None:
        res = _goals_ft(effective_sample_n=None)
        self.assertFalse(res["bet_authorized"])
        self.assertIn("MUESTRA_EFECTIVA_NO_DISPONIBLE", res["blocking_reasons"])


if __name__ == "__main__":
    unittest.main()
