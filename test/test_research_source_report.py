import sqlite3
import tempfile
import unittest
from pathlib import Path

from bet_engine.ledger import llm_pivots, research_source_report, store


def _report(db, fid, source, sha, citas=5):
    store.upsert_research_report(db, {
        "fixture_id": fid, "bwin_event_id": str(fid), "source": source, "audit_status": "ACCEPTED",
        "identity_binding": "EXACT_ID", "timestamp_status": "VERIFIED_PREMATCH", "citation_count": citas,
        "has_source_registry": 1, "file_path": f"/x/{fid}.md", "sha256": sha, "excerpt": None})


def _backup(db, fid, odd, result):
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO llm_pivots (fixture_id, refresh_id, selection_id, kind, odd_at_pivot, registered_at_utc, result) "
            "VALUES (?, 'r', 's', 'RESPALDO', ?, '2026-12-18T00:00:00+00:00', ?)", (fid, odd, result))


class ResearchSourceReportTests(unittest.TestCase):
    def test_separa_por_fuente_dedupe_y_solapes(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "l.db"
            store.init_db(db)
            llm_pivots.ensure_table(db)
            _report(db, 1, "gemini", "a", citas=20)
            _report(db, 2, "deepseek", "b", citas=2)
            _report(db, 3, "gemini", "c")
            _report(db, 3, "perplexity", "d")
            _backup(db, 1, 1.5, 1)
            _backup(db, 2, 1.5, 0)
            rep = research_source_report.research_sources_report(db)
            self.assertEqual(rep["fuentes"]["gemini"]["informes"], 2)
            self.assertEqual(rep["fuentes"]["gemini"]["partidos_compartidos"], 1)
            self.assertEqual(rep["fuentes"]["gemini"]["respaldo_liquidados"], 1)
            self.assertEqual(rep["fuentes"]["gemini"]["respaldo_acierto"], 1.0)
            self.assertEqual(rep["fuentes"]["deepseek"]["respaldo_acierto"], 0.0)
            self.assertEqual(rep["fuentes"]["deepseek"]["citas_medias"], 2.0)
            self.assertEqual(rep["solapes"], [{"fixture_id": 3, "fuentes": ["gemini", "perplexity"]}])
            self.assertTrue(rep["veredicto"].startswith("SIN_VEREDICTO"))
            self.assertTrue(research_source_report.lines(rep))

    def test_base_vacia_no_falla(self):
        with tempfile.TemporaryDirectory() as td:
            rep = research_source_report.research_sources_report(Path(td) / "v.db")
            self.assertEqual(rep["fuentes"], {})


if __name__ == "__main__":
    unittest.main()
