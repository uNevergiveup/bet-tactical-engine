"""Ledger SQLite (paso 3 del plan)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from bet_engine.ledger import store


def _row(**kw):
    base = {
        "fixture_id": 1, "selection_id": "S1", "bwin_event_id": "E1", "league_id": 39,
        "kickoff_utc": "2026-12-02T15:00:00Z", "market_family": "GOALS_FT", "odd_open": 2.0,
        "odd_open_utc": "t0", "p_model_raw": 0.55, "p_model_eff": 0.54, "p_market_fair_open": 0.48,
        "p_market_fair_last": 0.48, "ev_model": 0.08, "evaluation_lane": "QUANT_CALIBRATED",
        "bet_authorized": 1, "stake_pct": 1.0, "source_cierre_sha256": "a",
    }
    base.update(kw)
    return base


class LedgerStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.db = Path(self._td.name) / "sub" / "l.sqlite"

    def test_init_idempotente_y_meta(self) -> None:
        store.init_db(self.db)
        store.init_db(self.db)
        with sqlite3.connect(self.db) as c:
            v = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
        self.assertEqual(v, store.SCHEMA_VERSION)

    def test_insert_y_update_conserva_apertura(self) -> None:
        self.assertEqual(store.upsert_observation(self.db, _row()), "inserted")
        r = store.fetch_rows(self.db)[0]
        self.assertEqual(r["odd_last"], 2.0)
        upd = _row(odd_open=9.9, odd_open_utc="otro", p_market_fair_open=0.1, odd_last=1.8,
                   odd_last_utc="t1", p_market_fair_last=0.52, source_cierre_sha256="b")
        self.assertEqual(store.upsert_observation(self.db, upd), "updated")
        rows = store.fetch_rows(self.db)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["odd_open"], 2.0)
        self.assertEqual(r["odd_open_utc"], "t0")
        self.assertEqual(r["p_market_fair_open"], 0.48)
        self.assertEqual(r["odd_last"], 1.8)
        self.assertEqual(r["p_market_fair_last"], 0.52)
        self.assertEqual(r["source_cierre_sha256"], "b")

    def test_migracion_desde_esquema_1_0(self) -> None:
        self.db.parent.mkdir(parents=True)
        with sqlite3.connect(self.db) as c:
            c.executescript("CREATE TABLE observations (id INTEGER PRIMARY KEY AUTOINCREMENT, fixture_id INTEGER NOT NULL,"
                            " selection_id TEXT NOT NULL, UNIQUE(fixture_id, selection_id));"
                            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                            "INSERT INTO meta VALUES ('schema_version', '1.0-ledger');")
        store.init_db(self.db)
        with sqlite3.connect(self.db) as c:
            cols = {r[1] for r in c.execute("PRAGMA table_info(observations)")}
            v = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
        self.assertIn("p_shadow_local_bias", cols)
        self.assertEqual(v, store.SCHEMA_VERSION)

    def test_set_result(self) -> None:
        store.upsert_observation(self.db, _row())
        ok = store.set_result(self.db, 1, "S1", result=1, settlement_status="SETTLED",
                              settled_utc="t2", llm_decision="NO_BET", llm_stake_pct=0.0, llm_ratifies=False)
        self.assertTrue(ok)
        r = store.fetch_rows(self.db, "fixture_id = ?", (1,))[0]
        self.assertEqual((r["result"], r["settlement_status"], r["llm_decision"], r["llm_ratifies"]),
                         (1, "SETTLED", "NO_BET", 0))
        self.assertFalse(store.set_result(self.db, 9, "X", result=None, settlement_status="VOID", settled_utc="t"))

    def test_restriccion_unica(self) -> None:
        store.upsert_observation(self.db, _row())
        with sqlite3.connect(self.db) as c:
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("INSERT INTO observations(fixture_id, selection_id) VALUES (1, 'S1')")

    def test_shortlist_candidates_vista_y_readonly(self) -> None:
        cand = {
            "packet_id": "pkt1", "origin": "PYTHON", "fixture_id": 1, "selection_id": "S1",
            "bwin_event_id": "E1", "kickoff_madrid": "2026-12-02T16:00:00+01:00",
            "competition": "Premier League", "match_name": "Home vs Away",
            "role": "prefinalist", "market_family": "GOALS_FT",
            "market_header_literal": "Total goles", "selection_literal": "Más de 2.5",
            "odd_initial": 2.0, "min_odd": 1.85, "ev_model": 0.08, "p_model": 0.54,
            "requires_confirmed_xi": 0, "case_for": "Tesis", "lineup_condition": "Sin XI",
            "created_at_utc": "t0", "updated_at_utc": "t0",
        }
        self.assertEqual(store.upsert_shortlist_candidate(self.db, cand), "inserted")
        cand_upd = {**cand, "odd_close": 2.1, "cierre_status": "LISTO_REVISION_FINAL", "updated_at_utc": "t1"}
        self.assertEqual(store.upsert_shortlist_candidate(self.db, cand_upd), "updated")
        rows = store.fetch_shortlist_candidates(self.db)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["created_at_utc"], rows[0]["updated_at_utc"], rows[0]["odd_close"]), ("t0", "t1", 2.1))

        store.upsert_observation(self.db, _row())
        store.set_result(self.db, 1, "S1", result=1, settlement_status="SETTLED", settled_utc="t2")
        cols, view_rows = store.query_readonly(self.db, "SELECT match_name, odd_open, result, pnl_1u FROM v_resultados_completos")
        self.assertEqual(cols, ["match_name", "odd_open", "result", "pnl_1u"])
        self.assertEqual(view_rows[0]["pnl_1u"], 1.0)
        with self.assertRaisesRegex(ValueError, "READONLY_SQL_ONLY"):
            store.query_readonly(self.db, "DELETE FROM observations")


if __name__ == "__main__":
    unittest.main()
