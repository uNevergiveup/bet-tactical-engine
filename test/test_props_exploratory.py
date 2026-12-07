"""Props de jugador: tope 0.75% y modo exploratorio (paso 2 del plan)."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from bet_engine.markets import staking_and_policy
from bet_engine.markets.staking_and_policy import evaluate_player_prop_quant

EVIDENCE = {
    "player_id": 77, "side": "home", "metric": "total_shots", "threshold_at_least": 3,
    "n_valid": 8, "valid_minutes": 680, "hits": 7,
    "sample": [{"minutes": 85, "position": "F", "role": "STARTER", "value": 4} for _ in range(8)],
}


def _eval(**kw):
    return evaluate_player_prop_quant(
        EVIDENCE, odd=1.70, market_family="PLAYER_SHOTS", lineup_role="TITULAR", lineup_confirmed=True, **kw
    )


def setUpModule() -> None:
    # Reglas de stake/compuerta con los priors a mano de siempre; la calibración de
    # `config/player_props.json` se prueba en test_player_secondary_pick.
    from bet_engine.markets import staking_and_policy as _sp

    _sp.PLAYER_PROPS_OVERRIDE = {}


def tearDownModule() -> None:
    from bet_engine.markets import staking_and_policy as _sp

    _sp.PLAYER_PROPS_OVERRIDE = None


class PropsExploratoryTests(unittest.TestCase):
    def test_flag_true_bloquea_prop(self) -> None:
        with patch.object(staking_and_policy, "PROPS_EXPLORATORY_ONLY", True):
            res = _eval()
        self.assertFalse(res["bet_authorized"])
        self.assertIn("PROPS_SOLO_EXPLORATORIO_SIN_VALIDACION_PROSPECTIVA", res["blocking_reasons"])
        self.assertEqual(res["raw_kelly_stake_pct"], 0.0)

    def test_flag_false_tope_075_aun_verificado(self) -> None:
        with patch.object(staking_and_policy, "PROPS_EXPLORATORY_ONLY", False):
            res = _eval(settlement_verified=True)
        self.assertTrue(res["bet_authorized"])
        self.assertLessEqual(res["raw_kelly_stake_pct"], 0.75)


if __name__ == "__main__":
    unittest.main()
