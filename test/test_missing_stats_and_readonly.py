"""Estadísticas ausentes no son ceros, y el informe del respaldo funciona con el ledger en solo lectura
(2026-12-23: la exportación pública fallaba con «attempt to write a readonly database»)."""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bet_engine.ledger import llm_pivots, match_facts, match_orientation as mo, store
from tools.public_history_export import read_only_sqlite

TEAMS = {"home": 1, "away": 2}


class MissingStatsTests(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.db = Path(td.name) / "ledger.sqlite"
        store.init_db(self.db)
        llm_pivots.ensure_table(self.db)

    def _rows(self, **values) -> None:
        with sqlite3.connect(self.db) as conn:
            for tid in (1, 2):
                row = {"fixture_id": 7, "team_id": tid, **values}
                conn.execute(f"INSERT INTO api_fixture_stats ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                             tuple(row.values()))

    def test_fila_toda_null_es_sin_datos(self) -> None:
        self._rows()
        self.assertIsNone(match_facts._stats_from_ledger(self.db, 7, TEAMS))

    def test_tarjetas_null_con_otras_estadisticas_son_cero(self) -> None:
        self._rows(corner_kicks=4, fouls=9)
        stats = match_facts._stats_from_ledger(self.db, 7, TEAMS)
        self.assertEqual((stats["home"]["corners"], stats["home"]["yellow"], stats["home"]["red"]), (4, 0, 0))

    def test_respuesta_de_api_con_todo_null(self) -> None:
        def fx(shots):
            return {"teams": {"home": {"id": 1}, "away": {"id": 2}}, "statistics": [
                {"team": {"id": t}, "statistics": [{"type": "Total Shots", "value": shots},
                                                   {"type": "Yellow Cards", "value": None}]} for t in (1, 2)]}
        self.assertIsNone(match_facts.team_stats_from_detail(fx(None)))
        self.assertEqual(match_facts.team_stats_from_detail(fx(8))["home"]["yellow"], 0)

    def test_ceros_guardados_en_todo_son_sin_datos(self) -> None:
        zero = {"corners": 0, "yellow": 0, "red": 0}
        doc = {"final_score": {"hg": 4, "ag": 1}, "match_summary": {
            "fulltime": [4, 1], "team_ids": {"home": 1, "away": 2}, "team_stats": {"home": zero, "away": zero}}}
        self.assertIsNone(mo.orient_final_doc(doc, (1, 2))["match_summary"]["team_stats"])
        doc["match_summary"]["team_stats"] = {"home": zero, "away": {**zero, "corners": 1}}
        self.assertIsNotNone(mo.orient_final_doc(doc, (1, 2))["match_summary"]["team_stats"])

    def test_mitades_todo_cero_son_sin_datos(self) -> None:
        row = {"corner_kicks": 0, "yellow_cards": 0, "red_cards": 0, "corners_ok": 1, "cards_ok": 1}
        rows = {t: {n: dict(row) for n in (1, 2)} for t in (1, 2)}
        self.assertEqual(match_facts.half_from_rows(rows, TEAMS), (None, None))
        rows[1][2]["corner_kicks"] = 3
        self.assertEqual(match_facts.half_from_rows(rows, TEAMS)[0], {1: (0, 0), 2: (3, 0)})

    def test_informe_del_respaldo_en_solo_lectura(self) -> None:
        with read_only_sqlite():
            self.assertEqual(store.fetch_shortlist_candidates(self.db), [])
            self.assertEqual(store.fetch_rows(self.db), [])
            llm_pivots.backup_report(self.db)


if __name__ == "__main__":
    unittest.main()
