"""Regla de monotonía del LLM frente a la asignación cuantitativa (paso 1 del plan)."""

from __future__ import annotations

import json
import unittest

from bet_engine.context.cierre_decision_schema import validate_cierre_llm_markdown

ALLOCS = [
    {"selection_id": "S1", "decision": "BET", "evaluation_lane": "QUANT_CALIBRATED", "stake_pct_bank": 1.0},
    {"selection_id": "S2", "decision": "BET", "evaluation_lane": "TACTICAL_PROP_LLM_GATED", "stake_pct_bank": 0.5},
]


def _md(decision: str, selection_id, stake: float) -> str:
    block = {
        "decision": decision, "selection_id": selection_id, "stake_pct": stake,
        "veto_reasons": [], "ratifies_quant_decision": True,
    }
    return "texto\n```json\n" + json.dumps(block) + "\n```\n"


class CierreDecisionMonotonicTests(unittest.TestCase):
    def test_no_bet_siempre_ok(self) -> None:
        for allocs in (ALLOCS, []):
            v = validate_cierre_llm_markdown(_md("NO_BET", None, 0.0), allocations=allocs)
            self.assertEqual(v["status"], "OK")

    def test_pick_seleccion_no_autorizada(self) -> None:
        v = validate_cierre_llm_markdown(_md("PICK", "S9", 0.5), allocations=ALLOCS)
        self.assertEqual(v["status"], "INVALIDO_FORMATO")
        self.assertIn("LLM_ESCALA_SELECCION_NO_AUTORIZADA", v["reason"])

    def test_pick_stake_mayor(self) -> None:
        v = validate_cierre_llm_markdown(_md("PICK", "S1", 1.5), allocations=ALLOCS)
        self.assertEqual(v["status"], "INVALIDO_FORMATO")
        self.assertIn("LLM_STAKE_SUPERA_CUANTITATIVO", v["reason"])

    def test_pick_stake_igual_o_menor(self) -> None:
        for stake in (1.0, 0.25):
            v = validate_cierre_llm_markdown(_md("PICK", "S1", stake), allocations=ALLOCS)
            self.assertEqual(v["status"], "OK")

    def test_carril_incoherente(self) -> None:
        v = validate_cierre_llm_markdown(_md("PICK", "S2", 0.5), allocations=ALLOCS)
        self.assertEqual(v["reason"], "LLM_DECISION_CARRIL_INCOHERENTE")
        v = validate_cierre_llm_markdown(_md("PICK_TACTICO_PROP", "S1", 0.5), allocations=ALLOCS)
        self.assertEqual(v["reason"], "LLM_DECISION_CARRIL_INCOHERENTE")

    def test_allocations_none_compatible(self) -> None:
        v = validate_cierre_llm_markdown(_md("PICK", "S9", 1.9))
        self.assertEqual(v["status"], "OK")


if __name__ == "__main__":
    unittest.main()
