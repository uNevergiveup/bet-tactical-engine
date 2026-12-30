"""Carril de valor congelado y un solo pick principal (decisión del usuario, 2026-12-29)."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bet_engine.context import engine_numbers
from bet_engine.ledger import flow_lanes, llm_pivots, picks_view, store
import test_pick_llm

FROZEN = {"valor": {"estado": "CONGELADO", "desde_utc": "2026-12-29T15:00:00Z", "motivo": "prueba"}}


class LaneConfig(unittest.TestCase):
    config = FROZEN

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        path = Path(self._dir.name) / "flow_lanes.json"
        if self.config is not None:
            path.write_text(json.dumps(self.config), encoding="utf-8")
        patcher = mock.patch.object(flow_lanes, "CONFIG", path)
        patcher.start()
        self.addCleanup(patcher.stop)


class FrozenTest(LaneConfig):
    def test_only_from_the_freeze_on(self):
        self.assertFalse(flow_lanes.value_frozen("2026-12-29T14:59:59+00:00"))
        self.assertTrue(flow_lanes.value_frozen("2026-12-29T16:00:00+01:00"))
        self.assertFalse(flow_lanes.value_frozen(None))

    def test_verdict_is_hidden_only_in_new_matches(self):
        self.assertEqual(flow_lanes.value_verdict("NO_BET", "2026-12-20T20:00:00+00:00"), "NO_BET")
        self.assertIsNone(flow_lanes.value_verdict("NO_BET", "2026-12-30T20:00:00+00:00"))
        self.assertEqual(flow_lanes.value_verdict("PICK_LLM", "2026-12-30T20:00:00+00:00"), "PICK_LLM")

    def test_labels(self):
        self.assertEqual(picks_view.type_label("RESPALDO"), "Pick principal (1 u)")
        self.assertEqual(picks_view.type_label("PICK_LLM"), "Pick de valor (histórico)")

    def test_picks_list_exposes_lane_and_keeps_internal_keys(self):
        db = Path(self._dir.name) / "ledger.sqlite"
        store.init_db(db)
        llm_pivots.ensure_table(db)
        with sqlite3.connect(db) as conn:
            for fid, day in ((1, "2026-12-20"), (2, "2026-12-30")):
                conn.execute("INSERT INTO llm_decisions (fixture_id, refresh_id, decision, veto_reasons_json, "
                             "validation_status) VALUES (?,?,?,?,?)", (fid, "R", "NO_BET", "[]", "OK"))
                conn.execute("INSERT INTO llm_pivots (fixture_id, refresh_id, selection_id, kind, odd_at_pivot, "
                             "registered_at_utc, kickoff_utc, reason) VALUES (?,?,?,?,?,?,?,?)",
                             (fid, "R#RESPALDO", "O15", "RESPALDO", 1.4, f"{day}T10:00:00+00:00",
                              f"{day}T20:00:00+00:00", "motivo"))
        with mock.patch("bet_engine.ledger.epoch.start", return_value=None):
            doc = picks_view.list_picks(db)
        self.assertEqual(doc["carriles"]["valor"]["estado"], "CONGELADO")
        by_id = {m["fixture_id"]: m for m in doc["matches"]}
        self.assertEqual([by_id[1]["veredicto_valor"], by_id[2]["veredicto_valor"]], ["NO_BET", None])
        self.assertEqual(by_id[2]["decision_final"], "NO_BET")
        self.assertEqual((by_id[2]["pick_jugable"]["tipo"], by_id[2]["pick_jugable"]["tipo_label"]),
                         ("RESPALDO", "Pick principal (1 u)"))

    def test_candidate_lines_drop_the_value_lane(self):
        row = {"candidato": True, "selection_id": "A", "mercado": "M", "seleccion": "S", "cuota": 1.8,
               "p_equilibrio": 0.55, "p_mercado_sin_margen": 0.52, "p_motor": 0.5, "calibracion": "X",
               "ancla": {"p": 0.52, "fuente": "F"}, "puede_tener_stake_motor": False, "pp_para_pick_llm": 4.0}
        self.assertIn("PICK_LLM", engine_numbers.candidate_summary_lines({"filas": [row]})[0])
        line = engine_numbers.candidate_summary_lines({"filas": [row]}, value_lane=False)[0]
        self.assertNotIn("PICK_LLM", line)
        self.assertNotIn("stake", line)
        self.assertIn("ancla 52.0 %", line)

    def test_preselection_switches_to_main_pick_and_diversifies_themes_when_frozen(self):
        import prematch_hour_batch as batch

        opts = [
            {"selection_id": f"G{i}", "market_family": "GOALS_FT", "canonical_key": f"over_{i}_5_goals",
             "market_header_literal": "Total de goles", "selection_literal": f"Más de {i},5", "odd": "1.45",
             "target_scope": "MATCH", "quant_policy": {"p_model_raw": 0.70, "p_market_fair": 0.65},
             "numeros_preseleccion": {"ancla": 0.66, "fuente": "MERCADO_SIN_MARGEN+DATOS", "pp_para_pick_llm": 5.5}}
            for i in range(4)
        ] + [
            {"selection_id": "C1", "market_family": "CORNERS_TOTAL", "canonical_key": "over_8_5_corners",
             "market_header_literal": "Total de córners", "selection_literal": "Más de 8,5", "odd": "1.48",
             "target_scope": "MATCH", "quant_policy": {"p_model": 0.67, "p_market_fair": 0.63},
             "numeros_preseleccion": {"ancla": 0.65, "fuente": "MODELO", "pp_para_pick_llm": 5.8}},
            {"selection_id": "K1", "market_family": "CARDS_TOTAL", "canonical_key": "over_3_5_cards",
             "market_header_literal": "Total de tarjetas", "selection_literal": "Más de 3,5", "odd": "1.50",
             "target_scope": "MATCH", "quant_policy": {"p_model_raw": 0.66, "p_market_fair": 0.62},
             "numeros_preseleccion": {"ancla": 0.64, "fuente": "MODELO", "pp_para_pick_llm": 6.0}},
        ]
        row = {"fixture_id": 999, "home": "Local", "away": "Visitante", "status": "REVISABLE",
               "catalog_by_family": {"GOALS_FT": 4, "CORNERS_TOTAL": 2, "CARDS_TOTAL": 2},
               "priced_and_linked_options": opts}
        txt = "\n".join(batch._preselection_reach_lines([row], value_frozen=True))
        self.assertIn("Pick Principal", txt)
        self.assertIn("córners, tarjetas", txt)
        self.assertIn("`C1` [CORNERS_TOTAL]", txt)
        self.assertIn("`K1` [CARDS_TOTAL]", txt)
        # Máximo 2 filas de goles cuando hay córners y tarjetas aptos.
        self.assertIn("`G0`", txt)
        self.assertIn("`G1`", txt)
        self.assertNotIn("`G2`", txt)
        self.assertIn("Pick Principal", batch._stake_reach_note(value_frozen=True))


class MissingConfigTest(LaneConfig):
    config = None

    def test_without_file_the_lane_is_active(self):
        self.assertEqual(flow_lanes.value_lane()["estado"], "ACTIVO")
        self.assertFalse(flow_lanes.value_frozen("2027-01-01T00:00:00+00:00"))
        self.assertEqual(picks_view.type_label("PICK_LLM"), "Pick de valor")


class CheckCommandTest(LaneConfig):
    """Reutiliza el paquete de `test_pick_llm` con la hora del refresh a cada lado de la congelación."""

    def _check(self, block, evaluated):
        case = test_pick_llm.PickLlmCheckCommandTest("test_pick_llm_on_catalog_selection_is_registered_flat")
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.addCleanup(case.tearDown)
        real = test_pick_llm.prematch_steps._read_json

        def read(path):
            doc = real(path)
            return {**doc, "evaluated_at_utc": evaluated} if Path(path).name == "cierre.json" else doc

        with mock.patch.object(test_pick_llm.prematch_steps, "_read_json", read):
            rc, out = case._run(block)
        return rc, out, case.db

    def test_value_pick_is_rejected_and_nothing_is_saved(self):
        rc, out, db = self._check(test_pick_llm._pick(), "2026-12-29T15:30:00+00:00")
        self.assertEqual(rc, 1)
        self.assertIn("CARRIL_VALOR_CONGELADO(PICK_LLM", out)
        self.assertFalse(db.is_file() and llm_pivots.pivots(db))

    def test_close_prepared_before_the_freeze_is_still_valid(self):
        rc, out, db = self._check(test_pick_llm._pick(), "2026-12-29T14:30:00+00:00")
        self.assertEqual(rc, 0, out)
        self.assertEqual(llm_pivots.pivots(db)[0]["kind"], "PICK_LLM")

    def test_main_pick_is_registered_with_the_fixed_block(self):
        numbers = {"filas": [{**test_pick_llm.NUMBERS["filas"][0], "cuota": 1.75, "familia": "BTTS"}]}
        block = {"decision": "NO_BET", "selection_id": None, "stake_pct": 0.0, "veto_reasons": [],
                 "ratifies_quant_decision": False, "pick_respaldo": {"selection_id": "BTTSNO", "reason": "cerrado"}}
        with mock.patch.object(test_pick_llm, "NUMBERS", numbers):
            rc, out, db = self._check(block, "2026-12-29T15:30:00+00:00")
        self.assertEqual(rc, 0, out)
        self.assertEqual([r["kind"] for r in llm_pivots.pivots(db)], ["RESPALDO"])


if __name__ == "__main__":
    unittest.main()
