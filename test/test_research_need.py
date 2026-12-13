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
