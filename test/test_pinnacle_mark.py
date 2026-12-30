"""Marca informativa de Pinnacle en el pick principal (decisión del usuario, 2026-12-29)."""

import json
import sqlite3
from pathlib import Path
from unittest import TestCase

import prematch_hour_batch
import test_backup_pick as helpers
from bet_engine.ledger import llm_pivots, picks_view, pinnacle_mark

AT = "2026-12-08T14:06:44+00:00"


def ref(p, casa="pinnacle", at="2026-12-08T13:30:00+00:00"):
    return {"casa": casa, "p_justa": p, "capturada_utc": at}


def status(row, rows=(), odd=1.42, at=AT):
    return pinnacle_mark.evaluate(row, rows or [row], odd=odd, captured_at_utc=at)["pinnacle_status"]


class EvaluateTest(TestCase):
    def test_threshold_uses_same_limits_as_the_paper_lane(self):
        cfg = json.loads((Path(prematch_hour_batch.__file__).parent / "config" / "odds_api.json").read_text())
        self.assertEqual(pinnacle_mark.MIN_EV, prematch_hour_batch.EXTERNAL_VALUE_MIN_EV)
        self.assertEqual(pinnacle_mark.MAX_GAP_HOURS, cfg["max_pair_gap_hours"])
        braga = {"familia": "1X2", "referencia_externa": ref(0.686)}
        self.assertEqual([status(braga, odd=o) for o in (1.42, 1.48, 1.49)], ["SIN_VALOR", "SIN_VALOR", "CON_VALOR"])
        exact = {"familia": "1X2", "referencia_externa": ref(0.68)}
        self.assertEqual(status(exact, odd=1.5), "CON_VALOR")  # +2 % justo

    def test_missing_data_is_not_an_opinion_against(self):
        priced = {"familia": "GOALS_FT", "referencia_externa": ref(0.7)}
        far = {"familia": "GOALS_FT"}
        self.assertEqual(status({"familia": "CORNERS_TOTAL"}, [priced]), "MERCADO_NO_COMPARABLE")
        self.assertEqual(status(far, [far, priced]), "MERCADO_NO_COMPARABLE")
        self.assertEqual(status(far), "SIN_CAPTURA")
        self.assertEqual(status({"familia": "1X2"}, [priced]), "SIN_CAPTURA")
        betfair = {"familia": "1X2", "referencia_externa": ref(0.7, casa="betfair_ex_eu")}
        old = {**priced, "referencia_externa": ref(0.7, at="2026-12-08T11:00:00+00:00")}
        self.assertEqual([status(betfair), status(old), status(priced, at=None)], ["SIN_CAPTURA"] * 3)
        out = pinnacle_mark.evaluate(far, [far], odd=1.4, captured_at_utc=AT)
        self.assertEqual([out["pinnacle_ev"], out["pinnacle_p_fair"]], [None, None])

    def test_bands_and_report(self):
        self.assertEqual([pinnacle_mark.band(x) for x in (0.001, 0.0, -0.03, -0.031, -0.05, -0.051)],
                         ["MAS_DE_0", "DE_0_A_MENOS_3", "DE_0_A_MENOS_3", "DE_MENOS_3_A_MENOS_5",
                          "DE_MENOS_3_A_MENOS_5", "PEOR_QUE_MENOS_5"])
        won = {"pinnacle_status": "CON_VALOR", "pinnacle_ev": 0.03, "settlement_status": "SETTLED", "result": 1,
               "odd_at_pivot": 1.5, "profit_units": 0.5}
        lost = {**won, "pinnacle_status": "SIN_VALOR", "pinnacle_ev": -0.04, "result": 0, "profit_units": -1.0}
        out = pinnacle_mark.report([won, lost, {"settlement_status": "SETTLED", "result": 1}])
        states = out["por_estado"]
        self.assertEqual(out["sin_registrar"], 1)
        self.assertEqual((states["CON_VALOR"]["hit_rate"], states["SIN_VALOR"]["hit_rate"]), (1, 0))
        self.assertEqual(out["por_tramo"]["DE_MENOS_3_A_MENOS_5"]["settled"], 1)
        self.assertTrue(states["CON_VALOR"]["gate"].startswith("ACUMULANDO"))


class RegisterTest(TestCase):
    setUp = helpers.BackupCheckCommandTest.setUp
    tearDown = helpers.BackupCheckCommandTest.tearDown
    _run = helpers.BackupCheckCommandTest._run

    def _saved(self):
        return next(r for r in llm_pivots.pivots(self.db) if r["kind"] == "RESPALDO")

    def _register(self, p):
        numbers = {"filas": [{**r, "referencia_externa": ref(p)} if r["selection_id"] == "U45" else r
                             for r in helpers.NUMBERS["filas"]]}
        rc, out = self._run(helpers._block({"selection_id": "U45", "reason": "x"}), numbers=numbers)
        self.assertEqual(rc, 0, out)
        return self._saved()

    def _view(self):
        return next(m for m in picks_view.list_picks(self.db)["matches"] if m["fixture_id"] == helpers.FID)

    def test_saved_with_the_pick_and_exposed_only_there(self):
        saved = self._register(0.688)
        self.assertEqual((saved["pinnacle_status"], saved["pinnacle_ev"]), ("SIN_VALOR", -0.0368))
        match = self._view()
        self.assertEqual(match["pick_jugable"]["pinnacle"],
                         {"estado": "SIN_VALOR", "marca": False, "ventaja_pct": -3.68, "cuota_justa": 1.45,
                          "p_justa": 0.688, "capturada_utc": "2026-12-08T13:30:00+00:00"})
        self.assertTrue(all(p["pinnacle"] is None for p in match["picks"] if p["tipo"] != "RESPALDO"))
        report = llm_pivots.backup_report(self.db)["pinnacle"]
        self.assertEqual(report["por_estado"]["SIN_VALOR"]["registered"], 1)

    def test_repeating_the_check_updates_the_mark_and_nothing_else(self):
        self._register(0.688)
        before = self._view()["pick_jugable"]
        self.assertEqual(self._register(0.75)["pinnacle_status"], "CON_VALOR")
        after = self._view()["pick_jugable"]
        self.assertTrue(after["pinnacle"]["marca"])
        for key in set(before) - {"pinnacle"}:
            self.assertEqual(before[key], after[key], key)

    def test_frozen_after_kickoff_and_null_in_old_picks(self):
        self._register(0.688)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE llm_pivots SET pinnacle_status = NULL WHERE kind = 'RESPALDO'")
        self.assertIsNone(self._view()["pick_jugable"]["pinnacle"])
        row = self._saved()
        counts = llm_pivots.record_pivots(
            self.db, fixture_id=helpers.FID, refresh_id=row["refresh_id"], kickoff_utc=row["kickoff_utc"],
            llm_decision="NO_BET", vetoed_selection_id=None, kind="RESPALDO", now_utc="2099-12-08T20:00:00+00:00",
            pivots=[{**row, "pinnacle_status": "CON_VALOR", "pinnacle_ev": 0.5}])
        self.assertEqual(counts["frozen"], 1)
        self.assertIsNone(self._saved()["pinnacle_status"])
