"""Pick retirado por la casa en la captura de cierre (2026-12-21; Al Riyadh–Al Hilal: «Hándicap 1X2 (1)»)."""

import sqlite3
import tempfile
from pathlib import Path
from unittest import TestCase

from bet_engine.ledger import llm_pivots, picks_view, store


def _insert(db, **row):
    base = {"refresh_id": "r", "kind": "RESPALDO", "market_family": "EUROPEAN_HANDICAP_1X2",
            "selection_literal": "Al Hilal -1", "odd_at_pivot": 1.36, "registered_at_utc": "2026-12-21T13:57:00+00:00",
            "captured_at_utc": "2026-12-21T13:31:00+00:00", "kickoff_utc": "2026-12-21T14:45:00+00:00",
            "fixture_id": 1}
    base.update(row)
    with sqlite3.connect(db) as conn:
        conn.execute(f"INSERT INTO llm_pivots ({', '.join(base)}) VALUES ({', '.join('?' for _ in base)})",
                     tuple(base.values()))


def _catalog(ids, n=60):
    entries = [{"selection_id": f"x{i}", "odd": "2.0"} for i in range(n)]
    entries += [{"selection_id": sid, "odd": "1.5"} for sid in ids]
    return {"entries": entries}


class WithdrawnPickTest(TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "l.sqlite"
        llm_pivots.ensure_table(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def test_missing_selection_is_withdrawn_and_not_counted(self):
        _insert(self.db, selection_id="gone")
        _insert(self.db, selection_id="here", refresh_id="r2", kind="PIVOT")
        out = llm_pivots.reconcile_close_catalog(self.db, 1, _catalog(["here"]), "2026-12-21T14:28:00+00:00")
        self.assertEqual([r["selection_id"] for r in out["retirados"]], ["gone"])
        rows = {r["selection_id"]: r for r in llm_pivots.pivots(self.db)}
        self.assertEqual(rows["gone"]["settlement_status"], "WITHDRAWN")
        self.assertIsNone(rows["here"]["settlement_status"])
        self.assertIn("RETIRADA_POR_LA_CASA", rows["gone"]["settlement_note"])
        report = llm_pivots.backup_report(self.db)
        self.assertEqual((report["withdrawn"], report["settled"], report["void"]), (1, 0, 0))

    def test_incomplete_capture_marks_nothing(self):
        _insert(self.db, selection_id="gone")
        out = llm_pivots.reconcile_close_catalog(self.db, 1, _catalog([], n=5))
        self.assertTrue(out["captura_incompleta"])
        self.assertIsNone(llm_pivots.pivots(self.db)[0]["settlement_status"])

    def test_returns_when_offered_again(self):
        _insert(self.db, selection_id="gone")
        llm_pivots.reconcile_close_catalog(self.db, 1, _catalog([]))
        out = llm_pivots.reconcile_close_catalog(self.db, 1, _catalog(["gone"]))
        self.assertEqual(len(out["restaurados"]), 1)
        self.assertIsNone(llm_pivots.pivots(self.db)[0]["settlement_status"])

    def test_adjustments_are_never_withdrawn(self):
        _insert(self.db, selection_id="gone", kind="AJUSTE_LLM")
        self.assertEqual(llm_pivots.reconcile_close_catalog(self.db, 1, _catalog([]))["retirados"], [])

    def test_reasoning_scored_without_money_and_manual_settle_allowed(self):
        _insert(self.db, selection_id="gone", canonical_key="eh_p1_away",
                market_header_literal="Hándicap 1X2 (1) - Tiempo reglamentario")
        llm_pivots.reconcile_close_catalog(self.db, 1, _catalog([]))
        llm_pivots.settle_pivots(self.db, lambda fid: {"hg": 0, "ag": 3}, now_utc="2026-12-22T00:00:00+00:00")
        row = llm_pivots.pivots(self.db)[0]
        self.assertEqual((row["settlement_status"], row["result"], row["profit_units"]), ("WITHDRAWN", 1, None))
        report = llm_pivots.backup_report(self.db)
        self.assertEqual((report["settled"], report["withdrawn_scored"], report["withdrawn_hit_rate"]), (0, 1, 1.0))
        done = llm_pivots.settle_manual(self.db, row["id"], "ganada", note="jugado antes")
        self.assertEqual(done["settlement_status"], "SETTLED")
        self.assertIn("antes: RETIRADA_POR_LA_CASA", done["settlement_note"])

    def test_view_links_replacement_and_no_playable_without_one(self):
        _insert(self.db, selection_id="gone")
        llm_pivots.reconcile_close_catalog(self.db, 1, _catalog([]))
        items = {1: [picks_view._pick("RESPALDO", selection_id="gone", seleccion="a", estado="RETIRADA",
                                      retirado_por_la_casa=True, registrado_utc="1", vigente=True, es_apuesta=True)]}
        out = picks_view._playable(items[1], {})
        self.assertEqual(out["sin_pick_jugable_motivo"], "RESPALDO_RETIRADO_POR_LA_CASA")
        old = picks_view._pick("RESPALDO", selection_id="gone", seleccion="a", estado="RETIRADA",
                               retirado_por_la_casa=True, registrado_utc="1", vigente=False)
        new = picks_view._pick("RESPALDO", selection_id="new", seleccion="b", registrado_utc="2")
        picks_view._link_replacements({1: [old, new]})
        self.assertEqual(old["sustituido_por"]["selection_id"], "new")
        self.assertEqual(new["sustituye_a"]["selection_id"], "gone")
