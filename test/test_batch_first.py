"""Primero de cada lote guardado antes de empezar (2026-12-24)."""
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase

from bet_engine.ledger import batch_first as bf
from bet_engine.ledger import llm_pivots, picks_view, store

T0 = datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc)
BEFORE = T0 - timedelta(hours=3)


class BatchFirstTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "ledger.sqlite"
        store.init_db(self.db)
        llm_pivots.ensure_table(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, fid, sid, odd, p, kickoff=T0, packet="P", refresh="R1"):
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO shortlist_candidates (packet_id, origin, fixture_id, selection_id, role, match_name,"
                         " kickoff_madrid, hour_madrid, created_at_utc, updated_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?) "
                         "ON CONFLICT DO NOTHING",
                         (packet, "LLM", fid, f"c{fid}", "prefinalist", f"M{fid} vs X", kickoff.isoformat(), "19:00",
                          BEFORE.isoformat(), BEFORE.isoformat()))
            conn.execute("INSERT INTO llm_pivots (fixture_id, refresh_id, selection_id, kind, odd_at_pivot, p_anchor, p_llm,"
                         " market_header_literal, selection_literal, registered_at_utc, kickoff_utc, reason)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (fid, f"{refresh}#RESPALDO", sid, "RESPALDO", odd, p, p, "Mercado", sid, BEFORE.isoformat(),
                          kickoff.isoformat(), "motivo"))

    def settle(self, sid, result, status="SETTLED"):
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE llm_pivots SET settlement_status = ?, result = ? WHERE selection_id = ?", (status, result, sid))

    def test_updates_until_first_kickoff_then_never_changes(self):
        self.add(1, "a", 1.4, 0.65)
        self.assertEqual(bf.capture(self.db, BEFORE)["guardados"], ["P"])
        self.assertEqual(bf.view(self.db, BEFORE)["P"]["fixture_id"], 1)
        # Un cierre posterior con más puntuación releva al primero mientras el lote no ha empezado.
        self.add(2, "b", 1.35, 0.75, kickoff=T0 + timedelta(hours=1))
        bf.capture(self.db, BEFORE)
        v = bf.view(self.db, BEFORE)["P"]
        self.assertEqual((v["fixture_id"], v["candidatos"], v["bloqueado"]), (2, 2, False))
        # Empezado el primer partido, ni un cierre tardío mejor lo cambia, aunque su partido no haya empezado.
        self.add(3, "c", 1.31, 0.90, kickoff=T0 + timedelta(hours=2))
        self.assertEqual(bf.capture(self.db, T0), {"guardados": [], "bloqueados": ["P"]})
        v = bf.view(self.db, T0)["P"]
        self.assertEqual((v["fixture_id"], v["candidatos"], v["bloqueado"]), (2, 2, True))

    def test_batch_already_started_is_never_saved(self):
        self.add(1, "a", 1.4, 0.65)
        self.assertEqual(bf.capture(self.db, T0 + timedelta(minutes=1))["guardados"], [])
        self.assertEqual(bf.view(self.db), {})

    def test_withdrawn_backup_leaves_the_batch_before_it_starts(self):
        self.add(1, "a", 1.4, 0.65)
        bf.capture(self.db, BEFORE)
        self.settle("a", None, "WITHDRAWN")
        bf.capture(self.db, BEFORE)
        self.assertEqual(bf.view(self.db, BEFORE), {})

    def test_batch_prepared_again_counts_once(self):
        self.add(1, "a", 1.4, 0.65)
        bf.capture(self.db, BEFORE)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE shortlist_candidates SET packet_id = 'P2'")
        bf.capture(self.db, BEFORE)
        self.assertEqual(list(bf.view(self.db, BEFORE)), ["P2"])

    def test_result_follows_the_saved_selection_and_report_compares_with_chance(self):
        self.add(1, "a", 1.4, 0.75)
        self.add(2, "b", 1.5, 0.62)
        bf.capture(self.db, BEFORE)
        later = T0 + timedelta(hours=5)
        self.settle("a", 0)
        # Falta liquidar uno: el primero cuenta, pero el lote aún no se compara con el azar.
        self.assertEqual(bf.report(self.db, later)["comparables"]["lotes"], 0)
        self.settle("b", 1)
        r = bf.report(self.db, later)
        self.assertEqual((r["liquidados"], r["aciertos"], r["unidades"]), (1, 0, -1))
        self.assertEqual(r["comparables"], {"lotes": 1, "aciertos_primero": 0, "aciertos_esperados_al_azar": 0.5, "p_azar": 1.0})
        self.assertEqual(r["veredicto"], "SIN_DATOS_SUFICIENTES")

    def test_picks_view_exposes_it_and_works_without_the_table(self):
        self.add(1, "a", 1.4, 0.65)
        self.assertIsNone(picks_view.list_picks(self.db)["lotes"][0]["primero_guardado"])
        bf.capture(self.db, BEFORE)
        doc = picks_view.list_picks(self.db)
        self.assertEqual(doc["lotes"][0]["primero_guardado"]["seleccion"], "a")
        self.assertEqual(doc["primeros_de_lote"]["veredicto"], "SIN_DATOS_SUFICIENTES")

    def test_chance(self):
        self.assertAlmostEqual(bf._chance_at_least(1, [0.5, 0.5]), 0.75)
        self.assertAlmostEqual(bf._chance_at_least(2, [0.5, 0.5]), 0.25)

    def test_failure_never_breaks_the_close(self):
        self.assertIn("AVISO", bf.capture_note(Path(self.tmp.name)))

    def test_paper_rules_only_count_new_batches(self):
        def row(lock, *cands):
            return {"lock_utc": lock, "fixture_id": 1, "candidates": [
                {"fixture_id": i + 1, "cuota": o, "resultado": res, "p": {"p_anchor": a, "p_llm": l, "p_price": a}}
                for i, (o, res, a, l) in enumerate(cands)]}
        new = row("2027-01-02T18:00:00+00:00", (1.32, "PERDIDA", 0.70, 0.72), (1.50, "GANADA", 0.64, 0.64))
        old = row("2026-12-30T18:00:00+00:00", (1.32, "GANADA", 0.70, 0.72), (1.50, "GANADA", 0.64, 0.64))
        out = bf.rules_report([new, old])
        self.assertEqual(out["cuota"]["hasta_1.35"]["liquidados"], 1)
        self.assertEqual(out["contexto"]["a_favor"]["unidades"], -1.0)
        self.assertEqual((out["orden"]["actual"]["aciertos"], out["orden"]["ev_prudente"]["aciertos"]), (0, 1))
        self.assertEqual(out["orden"]["estado"], "SIN_DATOS_SUFICIENTES")
        pending = row("2027-01-02T18:00:00+00:00", (1.32, None, 0.70, 0.72), (1.50, "GANADA", 0.64, 0.64))
        self.assertEqual(bf.rules_report([pending])["orden"]["actual"]["liquidados"], 0)
