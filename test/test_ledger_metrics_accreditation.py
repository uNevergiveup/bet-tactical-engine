"""Progreso hacia acreditación y aporte del LLM (Paso 7 de docs/PLAN_CORRECCION_FLUJO.md):
`bet_engine.ledger.metrics.accreditation_progress` y `llm_value_added`.
"""

from __future__ import annotations

import unittest

from bet_engine.ledger import metrics
from bet_engine.markets.calibration_accreditation import (
    ACCREDITED_MIN_LEAGUE_OOS_N,
    LIMITED_MIN_AGGREGATE_OOS_N,
)


def _row(**over):
    row = {
        "market_family": "GOALS_FT", "league_id": 39, "result": 1,
        "bet_authorized": 0, "stake_pct": None, "odd_open": None,
        "llm_decision": None, "llm_ratifies": None,
    }
    row.update(over)
    return row


class AccreditationProgressTests(unittest.TestCase):
    def test_lee_umbrales_del_modulo_de_acreditacion(self) -> None:
        out = metrics.accreditation_progress([])
        self.assertEqual(out["family_threshold"], LIMITED_MIN_AGGREGATE_OOS_N)
        self.assertEqual(out["league_threshold"], ACCREDITED_MIN_LEAGUE_OOS_N)

    def test_cuenta_solo_filas_liquidadas_por_familia_y_liga(self) -> None:
        rows = [_row(), _row(result=None), _row(market_family="BTTS", league_id=140)]
        out = metrics.accreditation_progress(rows)
        self.assertEqual(out["by_market_family"]["GOALS_FT"]["n"], 1)
        self.assertEqual(out["by_market_family"]["BTTS"]["n"], 1)
        self.assertEqual(out["by_league"]["39"]["n"], 1)
        self.assertEqual(out["by_league"]["140"]["n"], 1)

    def test_acreditable_cuando_n_alcanza_el_umbral(self) -> None:
        rows = [_row() for _ in range(LIMITED_MIN_AGGREGATE_OOS_N)]
        out = metrics.accreditation_progress(rows)
        self.assertTrue(out["by_market_family"]["GOALS_FT"]["acreditable"])
        self.assertEqual(out["by_market_family"]["GOALS_FT"]["faltan"], 0)

    def test_league_id_nulo_cuenta_como_desconocida(self) -> None:
        out = metrics.accreditation_progress([_row(league_id=None)])
        self.assertEqual(out["by_league"]["DESCONOCIDA"]["n"], 1)


class LlmValueAddedTests(unittest.TestCase):
    def test_sin_decisiones_llm_reporta_cero(self) -> None:
        out = metrics.llm_value_added([_row()])
        self.assertEqual(out["n_con_decision_llm"], 0)
        self.assertEqual(out["ratificadas"]["n"], 0)
        self.assertEqual(out["vetadas"]["n"], 0)

    def test_n_bajo_min_n_reporta_insuficiente(self) -> None:
        rows = [_row(llm_decision="PICK", llm_ratifies=1) for _ in range(5)]
        out = metrics.llm_value_added(rows, min_n=30)
        self.assertEqual(out["ratificadas"]["n"], 5)
        self.assertEqual(out["ratificadas"]["roi"], "INSUFICIENTE")

    def test_n_suficiente_reporta_roi_numerico(self) -> None:
        rows = [
            _row(llm_decision="PICK", llm_ratifies=1, bet_authorized=1, stake_pct=1.0,
                 odd_open=2.0, result=1)
            for _ in range(30)
        ]
        out = metrics.llm_value_added(rows, min_n=30)
        self.assertEqual(out["ratificadas"]["n"], 30)
        self.assertIsInstance(out["ratificadas"]["roi"], dict)
        self.assertEqual(out["ratificadas"]["roi"]["n"], 30)

    def test_veto_llm_excluye_filas_de_motor_mas_veto(self) -> None:
        autorizadas = [
            _row(bet_authorized=1, stake_pct=1.0, odd_open=2.0, result=1,
                 llm_decision="NO_BET", llm_ratifies=0)
            for _ in range(30)
        ]
        out = metrics.llm_value_added(autorizadas, min_n=30)
        self.assertIsInstance(out["roi_solo_motor"], dict)
        self.assertEqual(out["roi_solo_motor"]["n"], 30)
        self.assertEqual(out["roi_motor_mas_veto_llm"], "INSUFICIENTE")  # el veto las excluye


if __name__ == "__main__":
    unittest.main()
