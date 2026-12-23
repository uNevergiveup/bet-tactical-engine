"""Marca `research_need` por candidato: etiqueta para gestionar el límite de Gemini, sin cupo ni bloqueo."""

from __future__ import annotations

from unittest import TestCase

import prematch_hour_batch as batch


class ResearchNeedTests(TestCase):
    def test_need_del_partido_es_la_mas_exigente(self) -> None:
        candidates = [({"research_need": "OPCIONAL"}, {}), ({"research_need": "OBLIGATORIA"}, {})]
        self.assertEqual(batch._research_need_of(candidates), "OBLIGATORIA")
        self.assertEqual(batch._research_need_of([]), "NO_NECESARIA")

    def test_need_por_defecto_es_opcional(self) -> None:
        self.assertEqual(batch._research_need_of([({}, {})]), "OPCIONAL")

    def test_no_hay_cupo_diario(self) -> None:
        self.assertFalse(hasattr(batch, "DEEP_RESEARCH_DAILY_CAP"))
        self.assertFalse(hasattr(batch, "_research_budget"))

    def test_research_needs_json_se_escribe_en_research(self) -> None:
        import inspect
        src = inspect.getsource(batch.research)
        self.assertIn("research_needs.json", src)
        self.assertIn("NECESIDAD_GEMINI", src)


class ResearchReasonTests(TestCase):
    def test_motivo_opcional_y_validado(self) -> None:
        self.assertTrue(batch._valid_research_reason(None))
        self.assertTrue(batch._valid_research_reason("¿Quién sustituye al lateral?"))
        self.assertFalse(batch._valid_research_reason("   "))
        self.assertFalse(batch._valid_research_reason(5))
        self.assertFalse(batch._valid_research_reason("x" * (batch.RESEARCH_REASON_MAX_CHARS + 1)))

    def test_motivo_del_partido_sigue_al_candidato_mas_exigente(self) -> None:
        cands = [({"research_need": "OPCIONAL", "research_reason": "a"}, {}),
                 ({"research_need": "OBLIGATORIA", "research_reason": "b"}, {})]
        self.assertEqual(batch._research_reason_of(cands), "b")
        self.assertIsNone(batch._research_reason_of([({"research_need": "OPCIONAL"}, {})]))
        self.assertIsNone(batch._research_reason_of([]))

    def test_cada_etiqueta_tiene_regla_de_herramienta(self) -> None:
        self.assertEqual(set(batch.RESEARCH_NEED_RULES), set(batch.RESEARCH_NEED_VALUES))
        self.assertIn("Gemini", batch.RESEARCH_NEED_RULES["OBLIGATORIA"])


class ResearchNeedLedgerTests(TestCase):
    def test_columnas_nuevas_y_migracion_aditiva(self) -> None:
        import sqlite3
        import tempfile
        from pathlib import Path

        from bet_engine.ledger import store

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "l.db"
            store.init_db(db)
            # Simula una base antigua sin las columnas y comprueba que init_db las añade sin tocar filas.
            conn = sqlite3.connect(db)
            conn.execute("ALTER TABLE shortlist_candidates DROP COLUMN research_need")
            conn.execute("ALTER TABLE shortlist_candidates DROP COLUMN research_reason")
            conn.commit()
            conn.close()
            store.init_db(db)
            row = {"packet_id": "p", "origin": "LLM", "fixture_id": 1, "selection_id": "s",
                   "research_need": "OBLIGATORIA", "research_reason": "¿Quién juega de lateral?"}
            self.assertEqual(store.upsert_shortlist_candidate(db, row), "inserted")
            row["research_need"] = "OPCIONAL"
            self.assertEqual(store.upsert_shortlist_candidate(db, row), "updated")
            got = store.fetch_shortlist_candidates(db)[0]
            self.assertEqual((got["research_need"], got["research_reason"]), ("OPCIONAL", "¿Quién juega de lateral?"))

    def test_informe_etiqueta_por_fuente(self) -> None:
        import tempfile
        from pathlib import Path

        from bet_engine.ledger import research_source_report as rsr, store

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "l.db"
            store.init_db(db)
            store.upsert_shortlist_candidate(db, {"packet_id": "p", "origin": "LLM", "fixture_id": 7, "selection_id": "s",
                                                   "research_need": "OBLIGATORIA", "research_reason": "motivo"})
            store.upsert_shortlist_candidate(db, {"packet_id": "p", "origin": "LLM", "fixture_id": 8, "selection_id": "t"})
            rep = rsr.research_need_by_source(db)
            by = {(c["etiqueta"], c["fuente_real"]): c for c in rep["celdas"]}
            self.assertEqual(by[("OBLIGATORIA", "sin_informe")]["con_motivo"], 1)
            self.assertIn(("sin_etiqueta", "sin_informe"), by)
            self.assertEqual(rep["sin_etiqueta"], 1)
            self.assertTrue(rep["veredicto"].startswith("SIN_VEREDICTO"))
