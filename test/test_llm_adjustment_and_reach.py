"""P1–P3 de la auditoría del lote 2026-12-06 16:00 (cuatro NO BET).

P1: el ajuste de contexto del LLM se registra también en NO_BET (`AJUSTE_LLM`, sin stake) y
    `adjustment_report` compara el Brier del ancla con el del ancla ajustada.
P2: la preselección calcula la misma ancla y pp que el cierre y avisa de prefinalistas sin salida.
P3: un factor `en_precio: true` cuenta 0 pp; en PICK_LLM la clave es obligatoria.
"""

import argparse
import io
import json
import tempfile
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest import TestCase, mock

import prematch_hour_batch
import prematch_steps
from bet_engine.context import engine_numbers
from bet_engine.context.cierre_decision_schema import validate_cierre_llm_markdown
from bet_engine.ledger import llm_pivots, store

CATALOG = [
    {"selection_id": "U25", "market_family": "GOALS_FT", "canonical_key": "under_2_5_goals", "odd": "2.25",
     "market_header_literal": "Total de goles | Tiempo reglamentario", "selection_literal": "Menos de 2,5",
     "target_scope": "MATCH", "settlement_status": "VERIFIED_STANDARD",
     "captured_at_utc": "2026-12-06T15:10:31+00:00"},
]
NUMBERS = {"filas": [{"selection_id": "U25", "candidato": True, "ancla": {"p": 0.4316, "fuente": "MODELO"},
                      "cuota": 2.25, "pp_para_pick_llm": 2.6}]}


def _md(block):
    return "# Cierre\n\n```json\n" + json.dumps(block) + "\n```\n"


def _no_bet(factors=None):
    block = {"decision": "NO_BET", "selection_id": "U25", "stake_pct": 0.0,
             "veto_reasons": ["contexto neutro"], "ratifies_quant_decision": True}
    if factors is not None:
        block["context_factors"] = factors
    return block


def _factor(pp, en_precio=False, name="hecho"):
    item = {"factor": name, "pp": pp, "evidence": "ficha fila 2"}
    if en_precio is not None:
        item["en_precio"] = en_precio
    return item


class EnPrecioSchemaTest(TestCase):
    def test_priced_factor_counts_zero_and_is_reported(self):
        verdict = validate_cierre_llm_markdown(_md(_no_bet([_factor(2.0), _factor(3.0, True, "Saka fuera")])))
        self.assertEqual(verdict["status"], "OK")
        block = verdict["decision_block"]
        self.assertEqual(block["context_pp_total"], 2.0)
        self.assertEqual(block["context_factors_en_precio_ignorados"], ["Saka fuera"])
        priced = block["context_factors"][1]
        self.assertEqual((priced["pp"], priced["pp_declarado"], priced["en_precio"]), (0.0, 3.0, True))

    def test_missing_en_precio_is_tolerated_in_no_bet_but_flagged(self):
        verdict = validate_cierre_llm_markdown(_md(_no_bet([_factor(1.0, None)])))
        self.assertEqual(verdict["status"], "OK")
        self.assertTrue(verdict["decision_block"]["context_factors_sin_en_precio"])

    def test_pick_llm_requires_en_precio(self):
        block = {**_no_bet([_factor(4.0, None)]), "decision": "PICK_LLM", "ratifies_quant_decision": False}
        verdict = validate_cierre_llm_markdown(_md(block), allocations=[])
        self.assertEqual(verdict["status"], "INVALIDO_FORMATO")
        self.assertIn("en_precio", verdict["reason"])

    def test_non_boolean_en_precio_is_invalid(self):
        verdict = validate_cierre_llm_markdown(_md(_no_bet([{**_factor(1.0), "en_precio": "no"}])))
        self.assertEqual(verdict["status"], "INVALIDO_FORMATO")


class AdjustmentRegistrationTest(TestCase):
    def setUp(self):
        # Fixtures con fechas anteriores a la versión actual: sin corte (`config/ledger_epoch.json`).
        _epoch = mock.patch("bet_engine.ledger.epoch.start", return_value=None)
        _epoch.start()
        self.addCleanup(_epoch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.refresh = base / "refresh" / "2026-12-06_16-10-00_auto"
        (self.refresh / "1553933").mkdir(parents=True)
        self.catalog = self.refresh / "1553933" / "catalogo_cierre.json"
        self.catalog.write_text(json.dumps({"entries": CATALOG}), encoding="utf-8")
        (self.refresh / "1553933" / "numeros_motor.json").write_text(json.dumps(NUMBERS), encoding="utf-8")
        self.db = base / "ledger.sqlite"
        self.response = self.refresh / "1553933" / "resultado_cierre_llm.md"

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, block):
        row = {"fixture_id": 1553933, "kickoff_utc": "2026-12-06T16:00:00+00:00", "catalog": str(self.catalog),
               "comparisons": [{"selection_id": "U25"}], "execution_ticket": {"allocations": []}}
        cierre = self.refresh / "cierre.json"
        cierre.write_text(json.dumps({"fixtures": [row]}), encoding="utf-8")
        self.response.write_text(_md(block), encoding="utf-8")
        args = argparse.Namespace(response=self.response, cierre_json=cierre, fixture_id=1553933, db=self.db)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = prematch_steps.cmd_check_cierre_decision(args)
        return rc, out.getvalue()

    def test_no_bet_with_factors_registers_adjustment_without_stake(self):
        rc, out = self._run(_no_bet([_factor(2.0), _factor(-1.0), _factor(3.0, True)]))
        self.assertEqual(rc, 0, out)
        self.assertIn("AJUSTE_LLM registrado", out)
        self.assertIn("cuentan 0 pp", out)
        rows = llm_pivots.pivots(self.db)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["kind"], row["llm_decision"], row["p_anchor"], row["context_pp"], row["p_llm"]),
                         ("AJUSTE_LLM", "NO_BET", 0.4316, 1.0, 0.4416))
        # Un ajuste no es una apuesta: no entra en los informes de PICK_LLM ni de pivotes.
        self.assertEqual(llm_pivots.pivots_report(self.db)["registered"], 0)
        self.assertEqual(llm_pivots.adjustment_report(self.db)["registered"], 1)

    def test_rerun_updates_adjustment_but_keeps_first_odd(self):
        self._run(_no_bet([_factor(2.0)]))
        self._run(_no_bet([_factor(-2.0)]))
        rows = llm_pivots.pivots(self.db)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["context_pp"], rows[0]["p_llm"], rows[0]["odd_at_pivot"]), (-2.0, 0.4116, 2.25))

    def test_no_bet_without_factors_warns_and_registers_nothing(self):
        rc, out = self._run(_no_bet())
        self.assertEqual(rc, 0, out)
        self.assertIn("sin context_factors", out)
        self.assertEqual(llm_pivots.pivots(self.db), [])


class AdjustmentReportTest(TestCase):
    def test_brier_of_anchor_vs_adjusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite"
            llm_pivots.ensure_table(db)
            rows = [  # (p_anchor, context_pp, result)
                (0.50, 5.0, 1), (0.50, -5.0, 0), (0.40, 0.0, 1), (0.60, 4.0, 0),
            ]
            with closing(store._connect(db)) as conn:
                for i, (anchor, pp, result) in enumerate(rows):
                    conn.execute(
                        "INSERT INTO llm_pivots (fixture_id, refresh_id, selection_id, odd_at_pivot, registered_at_utc, "
                        "kind, p_anchor, context_pp, p_llm, result, settlement_status) VALUES "
                        "(?, 'r', ?, 2.0, 'now', 'AJUSTE_LLM', ?, ?, ?, ?, 'SETTLED')",
                        (i, f"s{i}", anchor, pp, round(anchor + pp / 100, 4), result))
                conn.commit()
            report = llm_pivots.adjustment_report(db)
        self.assertEqual((report["settled"], report["settled_with_pp"]), (4, 3))
        self.assertAlmostEqual(report["direction_hit_rate"], 2 / 3, places=4)
        # Ancla en los 3 movidos: (0.5-1)^2, 0.5^2, 0.6^2 -> 0.28667; ajustada: 0.45^2, 0.45^2, 0.64^2 -> 0.27153
        self.assertAlmostEqual(report["brier_anchor"], 0.28667, places=5)
        self.assertAlmostEqual(report["brier_adjusted"], 0.27153, places=5)
        self.assertTrue(report["gate"].startswith("ACUMULANDO"))


def _option(sid, odd, qp, family="GOALS_FT", **extra):
    return {"selection_id": sid, "odd": str(odd), "market_family": family, "target_scope": "MATCH",
            "market_header_literal": "Total de goles", "selection_literal": sid, "quant_policy": qp, **extra}


class PreselectionNumbersTest(TestCase):
    def setUp(self):
        # Mismos datos que el candidato real de Vojvodina–Novi Pazar y Sturm–Austria en el lote auditado.
        self.calibrated = _option("U25", 2.25, {
            "calibration_level": "LIMITADA", "p_model_raw": 0.4522, "p_model": 0.4316, "p_market_fair": 0.411,
            "market_overround": 0.0814, "opposite_odd": 1.6, "raw_sample_n": 12, "effective_sample_n": 11.55,
            "bet_authorized": False})
        self.uncalibrated = _option("BTTS", 1.63, {
            "calibration_level": "NO_ACREDITADA", "p_model_raw": 0.632, "p_model": 0.632, "p_market_fair": 0.563,
            "market_overround": 0.0898, "opposite_odd": 2.1, "raw_sample_n": 16, "effective_sample_n": 10.8,
            "bet_authorized": False}, family="BTTS")
        # Cuota muy baja sin calibrar: pide más que el tope relativo (6,5 pp como mucho).
        self.short = _option("O05", 1.25, {
            "calibration_level": "NO_ACREDITADA", "p_model_raw": 0.75, "p_model": 0.75, "p_market_fair": 0.75,
            "market_overround": 0.07, "opposite_odd": 3.75, "raw_sample_n": 16, "effective_sample_n": 10.8,
            "bet_authorized": False}, family="BTTS")

    def test_numbers_match_the_close_rule(self):
        numbers = engine_numbers.preselection_numbers([self.calibrated, self.uncalibrated])
        self.assertEqual((numbers["U25"]["ancla"], numbers["U25"]["fuente"], numbers["U25"]["pp_para_pick_llm"]),
                         (0.4316, "MODELO", 2.6))
        self.assertTrue(numbers["U25"]["puede_tener_stake_motor"])
        self.assertEqual(numbers["BTTS"]["fuente"], "MERCADO_SIN_MARGEN+DATOS")
        self.assertEqual(numbers["BTTS"]["ancla"], 0.5816)  # el mismo 58,2 % que vio el cierre
        self.assertEqual(numbers["BTTS"]["pp_para_pick_llm"], 5.0)

    def test_reach(self):
        numbers = engine_numbers.preselection_numbers([self.calibrated, self.uncalibrated, self.short])
        self.assertIsNone(engine_numbers.preselection_reach(numbers["U25"]))
        # Tope ajustado a la cuota (2026-12-08): BTTS @ 1.63 pide 5,0 pp y su tope es el 10 % de 58,2 %.
        self.assertEqual(numbers["BTTS"]["pp_max_preseleccion"], 5.8)
        self.assertIsNone(engine_numbers.preselection_reach(numbers["BTTS"]))
        self.assertEqual(numbers["O05"]["pp_max_preseleccion"], 6.5)
        self.assertTrue(engine_numbers.preselection_reach(numbers["O05"]).startswith("PP_PARA_PICK_LLM_ALTO"))
        self.assertIsNone(engine_numbers.preselection_reach({**numbers["O05"], "stake_motor_autorizado": True}))
        self.assertEqual(engine_numbers.preselection_max_pp(0.30), 4.0)
        self.assertTrue(numbers["BTTS"]["en_franja_preferida"])
        self.assertFalse(numbers["O05"]["en_franja_preferida"])
        # Sin el tope en los números (paquete anterior) se aplica el fijo de 4 pp.
        legacy = {k: v for k, v in numbers["BTTS"].items() if k != "pp_max_preseleccion"}
        self.assertTrue(engine_numbers.preselection_reach(legacy).startswith("PP_PARA_PICK_LLM_ALTO"))
        self.assertEqual(engine_numbers.preselection_reach(None), "SIN_ANCLA_DEL_MOTOR")

    def test_prepare_attaches_numbers_hides_them_from_evidence_and_lists_reach(self):
        row = {"fixture_id": 1, "home": "A", "away": "B", "status": "REVISABLE",
               "priced_and_linked_options": [self.calibrated, self.uncalibrated, self.short]}
        prematch_hour_batch._attach_preselection_numbers(row)
        self.assertIn("numeros_preseleccion", row["priced_and_linked_options"][0])
        evidence = prematch_hour_batch._evidence_only_packet({"fixtures": [row]})
        self.assertNotIn("numeros_preseleccion", evidence["fixtures"][0]["priced_and_linked_options"][0])
        text = "\n".join(prematch_hour_batch._preselection_reach_lines([row]))
        self.assertIn("2 opciones a tiro", text)
        self.assertIn("2 entre 1.40 y 2.30", text)
        # Hueco relativo: BTTS (5,0 / 58 %) y U25 (2,6 / 43 %) a tiro antes que la cuota baja fuera de alcance.
        self.assertLess(text.index("`U25`"), text.index("`O05`"))
        self.assertLess(text.index("`BTTS`"), text.index("`O05`"))
        self.assertIn("pide más de +6.5 pp", text)

    def test_impossible_odds_have_no_pick_llm(self):
        # EV >= +3 % con cuota 1,008 pide p >= 102 %: no es "la más cercana", es imposible.
        self.assertIsNone(engine_numbers._pp_gap(0.952, 1.008))
        self.assertIsNone(engine_numbers._pp_needed(0.952, 1.008))
        self.assertIsNotNone(engine_numbers._pp_gap(0.80, 1.20))

    def test_out_of_reach_prefinalist_is_warned_not_blocked(self):
        row = {"fixture_id": 1, "home": "A", "away": "B", "status": "REVISABLE",
               "priced_and_linked_options": [self.calibrated, self.uncalibrated, self.short]}
        prematch_hour_batch._attach_preselection_numbers(row)
        out = io.StringIO()
        with redirect_stdout(out):
            prematch_hour_batch._warn_out_of_reach(
                [({}, row, row["priced_and_linked_options"][2]), ({}, row, row["priced_and_linked_options"][1]),
                 ({}, row, row["priced_and_linked_options"][0]),
                 ({}, row, _option("OLD", 2.0, {}))])  # paquete antiguo sin números: sin aviso
        self.assertEqual(out.getvalue().count("fuera de alcance"), 1)
        self.assertIn("O05", out.getvalue())
