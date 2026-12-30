"""Respaldo en papel por prensa contradictoria, rumores que no suman y señales medidas (decisión del 2026-12-25)."""
import argparse
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "test"))

import prematch_hour_batch as hb  # noqa: E402
import prematch_steps  # noqa: E402
from bet_engine.context.cierre_decision_schema import validate_cierre_llm_markdown  # noqa: E402
from bet_engine.context.engine_numbers import validate_context_factors  # noqa: E402
from bet_engine.ledger import batch_first, llm_pivots, pick_validity, picks_view, placed_bets  # noqa: E402
from test_backup_pick import CATALOG, FID, NUMBERS, _block, _md  # noqa: E402

DISPUTE = {"jugador": "Serdar Altıntaş", "fuentes": ["Medio A: baja", "Medio B: juega"], "efecto": "marca los goles"}
WAIT = {"prensa_contradictoria": [DISPUTE], "senales": ["COPA_ROTACION"]}
CLEAR = {"prensa_contradictoria": [], "senales": []}


def backup(once=..., sid="U45", **extra):
    out = {"selection_id": sid, "reason": "pocos goles", **extra}
    return out if once is ... else {**out, "once": once}


class FactorTest(unittest.TestCase):
    def test_rumor_never_adds_but_can_subtract(self):
        rows, reason = validate_context_factors(
            [{"factor": "a", "pp": 2, "evidence": "e", "rumor": True}, {"factor": "b", "pp": -2, "evidence": "e", "rumor": True}],
            required=False)
        self.assertIsNone(reason)
        self.assertEqual([f["pp"] for f in rows], [0.0, -2.0])
        self.assertEqual(rows[0]["pp_declarado"], 2.0)
        self.assertIn("rumor", validate_context_factors([{"factor": "a", "pp": 1, "evidence": "e", "rumor": "si"}],
                                                        required=False)[1])

    def test_unmarked_factor_naming_disputed_player_counts_zero(self):
        factors = [{"factor": "Descanso de ALTINTAS y Maglica de baja", "pp": 2.5, "evidence": "prensa"},
                   {"factor": "Viento", "pp": 1, "evidence": "parte"},
                   {"factor": "Altıntaş puede jugar", "pp": -1, "evidence": "prensa"}]
        out = validate_cierre_llm_markdown(_md(_block(backup(WAIT, context_factors=factors))), allocations=[])
        block = out["decision_block"]
        self.assertEqual([f["pp"] for f in block["pick_respaldo"]["context_factors"]], [0.0, 1.0, -1.0])
        self.assertEqual(block["pick_respaldo"]["context_pp_total"], 0.0)
        self.assertEqual(len(block["context_factors_rumor_ignorados"]), 1)
        self.assertNotIn("context_factors_en_precio_ignorados", block)

    def test_candidate_factors_follow_the_same_rule(self):
        block = _block(backup(WAIT))
        block["context_factors"] = [{"factor": "Sin Altıntaş", "pp": 2, "evidence": "e", "en_precio": False}]
        self.assertEqual(validate_cierre_llm_markdown(_md(block), allocations=[])["decision_block"]["context_pp_total"], 0.0)


class SchemaTest(unittest.TestCase):
    def status(self, block):
        return validate_cierre_llm_markdown(_md(block), allocations=[])["status"]

    def test_shape(self):
        for good in (..., CLEAR, WAIT, {"prensa_contradictoria": []}):
            self.assertEqual(self.status(_block(backup(good))), "OK", good)
        for bad in ("x", {}, {"prensa_contradictoria": ["Ayé"]}, {"prensa_contradictoria": [{**DISPUTE, "fuentes": ["una"]}]},
                    {"prensa_contradictoria": [{**DISPUTE, "efecto": ""}]}, {"prensa_contradictoria": [], "senales": ["OTRA"]}):
            self.assertEqual(self.status(_block(backup(bad))), "INVALIDO_FORMATO", bad)

    def test_ratify_is_exclusive(self):
        self.assertEqual(self.status(_block(..., respaldo_ratificado="aguanta")), "OK")
        self.assertEqual(self.status(_block(..., respaldo_ratificado=" ")), "INVALIDO_FORMATO")
        self.assertEqual(self.status(_block(backup(), respaldo_ratificado="x")), "INVALIDO_FORMATO")
        self.assertEqual(self.status(_block(..., respaldo_ratificado="x", respaldo_descartado="y")), "INVALIDO_FORMATO")


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "ledger.sqlite"
        self.kick = datetime.now(timezone.utc) + timedelta(hours=3)

    def check(self, block, refresh, xi=False, catalog=True):
        folder = self.root / "refresh" / refresh
        event = folder / str(FID)
        event.mkdir(parents=True)
        row = {"fixture_id": FID, "kickoff_utc": self.kick.isoformat(), "comparisons": [],
               "execution_ticket": {"allocations": []}, "lineup": {"confirmed_complete_22": xi}}
        if catalog:
            (event / "catalogo_cierre.json").write_text(json.dumps({"entries": CATALOG}), encoding="utf-8")
            (event / "numeros_motor.json").write_text(json.dumps(NUMBERS), encoding="utf-8")
            row.update(catalog=str(event / "catalogo_cierre.json"), comparisons=[{"selection_id": "CAND"}])
        (event / "estado.json").write_text(json.dumps(row), encoding="utf-8")
        (folder / "cierre.json").write_text(json.dumps({"fixtures": [row]}), encoding="utf-8")
        response = event / "resultado_cierre_llm.md"
        response.write_text(_md(block), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            rc = prematch_steps.cmd_check_cierre_decision(argparse.Namespace(
                response=response, cierre_json=folder / "cierre.json", fixture_id=FID, db=self.db))
        self.assertEqual(rc, 0, out.getvalue())
        return out.getvalue()

    def match(self):
        return picks_view.list_picks(self.db)["matches"][0]

    def previous(self):
        return hb._previous_backup(self.root / "refresh", self.root / "refresh" / "actual", FID)

    def test_clear_backup_is_playable_early(self):
        out = self.check(_block(backup(CLEAR)), "r01")
        self.assertNotIn("ESPERA", out)
        self.assertEqual(self.match()["pick_jugable"]["selection_id"], "U45")

    def test_dispute_goes_to_paper_everywhere(self):
        self.assertIn("ESPERA EL ONCE", self.check(_block(backup(WAIT)), "r01"))
        m = self.match()
        self.assertIsNone(m["pick_jugable"])
        self.assertEqual(m["sin_pick_jugable_motivo"], "RESPALDO_ESPERA_ONCE")
        pick = next(p for p in m["picks"] if p["tipo"] == "RESPALDO_PAPEL")
        self.assertEqual((pick["es_apuesta"], pick["espera_once"]), (False, True))
        self.assertEqual(pick["once"]["prensa_contradictoria"][0]["jugador"], "Serdar Altıntaş")
        report = llm_pivots.backup_report(self.db)
        self.assertEqual((report["registered"], report["waiting_lineup"]["registered"]), (0, 1))
        self.assertEqual(report["lineup_signals"]["COPA_ROTACION"]["registered"], 1)
        self.assertEqual(batch_first.capture(self.db)["guardados"], [])
        self.assertTrue(any("ESPERA_ONCE" in w for w in placed_bets._lane_warnings(self.db, FID, "U45")))

    def test_same_pick_without_lineup_stays_in_paper_even_if_undeclared(self):
        self.check(_block(backup(WAIT)), "r01")
        self.assertIn("ESPERA EL ONCE", self.check(_block(backup(CLEAR)), "r02"))
        self.assertIsNone(self.match()["pick_jugable"])
        self.assertEqual(self.previous()["disputed"], "Serdar Altıntaş")

    def test_reviewed_with_lineup_becomes_playable(self):
        self.check(_block(backup(WAIT)), "r01")
        self.assertIn("ya es jugable", self.check(_block(backup(CLEAR)), "r02", xi=True))
        self.assertEqual(self.match()["pick_jugable"]["selection_id"], "U45")
        self.assertEqual(self.previous()["disputed"], "")

    def test_ratify_without_catalog(self):
        self.check(_block(backup(WAIT)), "r01")
        self.assertIn("no cambia nada", self.check(_block(..., respaldo_ratificado="aguanta"), "r02", catalog=False))
        self.assertIsNone(self.match()["pick_jugable"])
        self.assertIn("ya es jugable", self.check(_block(..., respaldo_ratificado="aguanta"), "r03", xi=True, catalog=False))
        self.assertEqual(self.match()["pick_jugable"]["selection_id"], "U45")
        self.assertEqual(self.previous()["disputed"], "")

    def test_lineup_alone_or_too_late_does_not_release(self):
        self.check(_block(backup(WAIT)), "r01")
        self.check(_block(...), "r02", xi=True)  # salió el once, pero el análisis no revisó el respaldo
        self.assertIsNone(self.match()["pick_jugable"])
        late = (self.kick - timedelta(minutes=4)).isoformat()
        self.assertEqual(llm_pivots.confirm_backup_lineup(self.db, fixture_id=FID, now_utc=late)["estado"], "FUERA_DE_PLAZO")
        limit = (self.kick - timedelta(minutes=5)).isoformat()
        self.assertEqual(llm_pivots.confirm_backup_lineup(self.db, fixture_id=FID, now_utc=limit)["estado"], "CONFIRMADO")

    def test_correcting_the_same_answer_replaces_the_declaration(self):
        self.check(_block(backup(WAIT)), "r01")
        row = llm_pivots.pivots(self.db, "kind = 'RESPALDO'")[0]
        pick = {**{k: row[k] for k in ("selection_id", "reason", "odd_at_pivot")}, "lineup_wait": 0, "lineup_json": "{}"}
        llm_pivots.record_pivots(self.db, fixture_id=FID, refresh_id=row["refresh_id"], kickoff_utc=row["kickoff_utc"],
                                 llm_decision="NO_BET", vetoed_selection_id=None, pivots=[pick], kind="RESPALDO")
        self.assertFalse(pick_validity.waits_lineup(llm_pivots.pivots(self.db, "kind = 'RESPALDO'")[0]))

    def test_undeclared_only_warns(self):
        self.assertIn("no declara `once`", self.check(_block(backup()), "r01"))
        self.assertIsNotNone(self.match()["pick_jugable"])

    def test_veto_prompt_names_the_backup_and_the_player(self):
        self.check(_block(backup(WAIT)), "r01")
        text = "\n".join(hb._previous_backup_lines(self.previous()))
        for part in ("U45", "ESPERA EL ONCE", "Serdar Altıntaş", "respaldo_ratificado"):
            self.assertIn(part, text)
        self.check(_block(..., respaldo_descartado="juega"), "r02", xi=True)
        self.assertIsNone(self.previous())

    def test_key_player_alert_on_xi_and_close_capture_withdrawal(self):
        """Auditoría 2026-12-30 (Newport–Shrewsbury): Kion Etete sostenía el mecanismo del respaldo, no salió en el XI
        y la casa retiró su cuota de goleador en close_capture."""
        from bet_engine.context import lineup_dependency

        once_kp = {"prensa_contradictoria": [], "senales": ["VETO_POR_XI"], "jugadores_clave": ["Kion Etete"]}
        self.check(_block(backup(once_kp, reason="Juego directo a Kion Etete contra tres centrales")), "r01")
        prev = self.previous()
        lineup = {"confirmed_complete_22": True, "api_roster": [
            {"name": "Harrison Biggins", "role": "TITULAR"},
            {"name": "Shaquille Gwengwe", "role": "TITULAR"},
            {"name": "Kion Etete", "role": "SUPLENTE"},
        ]}
        txt = "\n".join(hb._previous_backup_lines(prev, lineup=lineup))
        self.assertIn("ALERTA VETO XI EN PICK PRINCIPAL", txt)
        self.assertIn("Kion Etete (SUPLENTE)", txt)

        b_row = llm_pivots.pivots(self.db, "kind = 'RESPALDO'")[0]
        withdrawn_rows = [{"kind": "PICK_SECUNDARIO", "market_family": "PLAYER_SCORER",
                           "market_header_literal": "Goleadores", "selection_literal": "Kion Etete"}]
        alerts = lineup_dependency.withdrawn_key_players(b_row, withdrawn_rows)
        self.assertEqual(len(alerts), 1)
        self.assertEqual((alerts[0]["jugador"], alerts[0]["motivo"]), ("Kion Etete", "PROP_RETIRADO_POR_LA_CASA"))


class OldRowsTest(unittest.TestCase):
    def test_rows_before_the_rule_keep_working(self):
        self.assertFalse(pick_validity.waits_lineup({"lineup_wait": None}))
        self.assertFalse(pick_validity.waits_lineup({}))
        self.assertEqual(llm_pivots.lineup_signals_report([{"id": 1}]), {})


if __name__ == "__main__":
    unittest.main()
