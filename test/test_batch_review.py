"""Revisión del lote por un analista (2026-12-19)."""
import json
import tempfile
from pathlib import Path
from unittest import TestCase

from bet_engine.analytics import analyst_mark
from bet_engine.ledger import batch_review as br

ROWS = [{"fixture_id": 1, "partido": "A–B", "top": {"selection_id": "a"}, "posicion_motor": 1},
        {"fixture_id": 2, "partido": "C–D", "top": {"selection_id": "b"}, "posicion_motor": 2}]


def _text(order, **extra):
    block = {"analista": "claude_code_opus", "packet_id": "P", "orden": order, **extra}
    return "evaluación\n```json\n" + json.dumps(block) + "\n```\n"


class ParseTest(TestCase):
    def ok(self, fid, sid, st="ALTA"):
        return {"fixture_id": fid, "selection_id": sid, "estabilidad": st, "rompe_si": "x"}

    def test_valid_order(self):
        block = br.parse_response(_text([self.ok(2, "b"), self.ok(1, "a", "BAJA")]), ROWS, "P")
        self.assertEqual([i["fixture_id"] for i in block["orden"]], [2, 1])

    def test_rejects_missing_foreign_repeated_and_bad_stability(self):
        for order, code in (([self.ok(1, "a")], "FALTAN_PARTIDOS"),
                            ([self.ok(1, "a"), self.ok(9, "z")], "FIXTURE_AJENO"),
                            ([self.ok(1, "a"), self.ok(1, "a")], "FIXTURE_REPETIDO"),
                            ([self.ok(1, "a", "ALTISIMA"), self.ok(2, "b")], "ESTABILIDAD"),
                            ([self.ok(1, "otra"), self.ok(2, "b")], "SELECCION_DISTINTA")):
            with self.assertRaises(ValueError, msg=code) as cm:
                br.parse_response(_text(order), ROWS, "P")
            self.assertIn(code, str(cm.exception))

    def test_other_packet_and_no_block(self):
        with self.assertRaises(ValueError):
            br.parse_response(_text([], packet_id="Q").replace('"P"', '"Q"'), ROWS, "P")
        with self.assertRaises(ValueError):
            br.parse_response("sin bloque", ROWS, "P")


class MarkTest(TestCase):
    def test_claude_models_are_distinct_analysts(self):
        self.assertEqual(analyst_mark.normalize("Claude Code Sonnet"), "claude_code_sonnet")
        self.assertEqual(analyst_mark.normalize("claude_code_haiku"), "claude_code_haiku")
        self.assertEqual(analyst_mark.normalize("claude-opus"), "claude_code")
        self.assertEqual(analyst_mark.label("claude_code_opus"), "Claude Code · Opus")


class ImportTest(TestCase):
    def test_import_replaces_same_analyst_and_reports_coincidence(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "l.sqlite"
            from bet_engine.ledger import store
            store.init_db(db)
            orig = br.batch_matches
            br.batch_matches = lambda *_a, **_k: ROWS
            try:
                f = Path(d) / "r.md"
                f.write_text(_text([{"fixture_id": 1, "selection_id": "a", "estabilidad": "ALTA", "rompe_si": "x"},
                                    {"fixture_id": 2, "selection_id": "b", "estabilidad": "MEDIA", "rompe_si": "y"}]))
                out = br.import_response(db, "P", f)
                self.assertTrue(out["coincide_primero"] and out["orden_identico"])
                self.assertEqual(out["analista"], "claude_code_opus")
                br.import_response(db, "P", f)  # reimportar sustituye
                view = br.comparison_view(db, "P")
                self.assertEqual(len(view["analistas"]), 1)
                self.assertEqual(view["aviso"], "Ranking del LLM = ranking del motor")
            finally:
                br.batch_matches = orig
