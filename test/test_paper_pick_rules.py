"""Menos picks en papel (decisión del usuario, 2026-12-11): sin «Menos de» de goles ni cuotas > 2,30
en pivotes y secundario, secundario de jugador solo goleador, un pick por guion y semáforo por familia."""

import sqlite3
import tempfile
from pathlib import Path
from unittest import TestCase

from bet_engine.context import paper_pick_rules as rules
from bet_engine.ledger import llm_pivots
from test_backup_pick import CATALOG, NUMBERS, BackupCheckCommandTest, _block, _fila

EXTRA = [
    {"selection_id": "CM", "market_family": "CORNERS_MOST", "canonical_key": "corners_most_home", "odd": "1.90",
     "market_header_literal": "Equipo con más córners | Tiempo reglamentario", "selection_literal": "Local",
     "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "CT", "market_family": "CORNERS_TEAM", "canonical_key": "corners_team_away_u", "odd": "1.45",
     "market_header_literal": "Visitante - Total de córners", "selection_literal": "Menos de 6,5",
     "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "SCO", "market_family": "PLAYER_SCORER", "canonical_key": "player_scorer_1", "odd": "2.20",
     "market_header_literal": "Goleador", "selection_literal": "Lewandowski",
     "settlement_status": "SETTLEMENT_UNVERIFIED", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "U25", "market_family": "GOALS_FT", "canonical_key": "under_2_5_goals", "odd": "1.80",
     "market_header_literal": "Total de goles | Tiempo reglamentario", "selection_literal": "Menos de 2,5",
     "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "X1", "market_family": "1X2", "canonical_key": "1x2_home", "odd": "2.00",
     "market_header_literal": "Resultado del partido", "selection_literal": "Local",
     "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
]
NUMBERS_EXTRA = {"filas": NUMBERS["filas"] + [_fila("CT", "CORNERS_TEAM", 1.45, 0.64, p_motor=0.66)]}


def _pick(sid, fam, lit, odd, reason="x"):
    return {"selection_id": sid, "market_family": fam, "selection_literal": lit, "odd_at_pivot": odd, "reason": reason}


class RulesTest(TestCase):
    def test_no_odds_or_under_restriction_but_props_still_limited(self):
        # 2026-12-13: sin bloqueo de «Menos de» de goles ni tope de cuota en papel.
        self.assertEqual(rules.rejection_reasons("PIVOT", _pick("a", "GOALS_TEAM", "Menos de 1,5", 1.9)), [])
        self.assertEqual(rules.rejection_reasons("PICK_SECUNDARIO", _pick("b", "1X2", "Local", 2.6)), [])
        self.assertEqual(rules.rejection_reasons("PICK_SECUNDARIO", _pick("b2", "GOALS_FT", "Menos de 0,5", 3.4)), [])
        self.assertTrue(any("NO_GOLEADOR" in r for r in
                            rules.rejection_reasons("PICK_SECUNDARIO", _pick("c", "PLAYER_FOULS_COMMITTED", "X", 1.7))))
        self.assertEqual(rules.rejection_reasons("PICK_SECUNDARIO", _pick("d", "PLAYER_SCORER", "X", 2.2)), [])
        self.assertEqual(rules.rejection_reasons("PIVOT", _pick("e", "GOALS_FT", "Más de 2,5", 1.9)), [])
        # El respaldo tiene sus propias reglas; el carril Pinnacle mide precio y queda fuera.
        self.assertEqual(rules.rejection_reasons("RESPALDO", _pick("f", "GOALS_FT", "Menos de 3,5", 1.4)), [])
        self.assertEqual(rules.rejection_reasons("PIVOT", _pick("g", "1X2", "X", 4.5, "VALOR_PINNACLE: +3 %")), [])

    def test_one_pick_per_script(self):
        lustenau = [("RESPALDO", _pick("r", "CORNERS_TEAM", "Menos de 6,5", 1.46)),
                    ("PIVOT", _pick("p1", "CORNERS_TEAM", "Más de 4,5", 1.87)),
                    ("PICK_SECUNDARIO", _pick("s", "CORNERS_MOST", "Lustenau", 2.28))]
        self.assertEqual(len(rules.script_conflicts(lustenau)), 2)
        mixed = [("RESPALDO", _pick("r", "BTTS", "Sí", 1.6)), ("PIVOT", _pick("p", "CORNERS_MOST", "L", 1.9)),
                 ("PICK_SECUNDARIO", _pick("s", "PLAYER_SCORER", "A", 2.2)),
                 ("PICK_SECUNDARIO", _pick("t", "PLAYER_SCORER", "B", 2.1))]
        self.assertEqual(rules.script_conflicts(mixed), [])
        # Un combinado de resultado y goles choca con ambos guiones.
        self.assertTrue(rules.script_conflicts([("RESPALDO", _pick("r", "GOALS_FT", "Más de 1,5", 1.3)),
                                                ("PIVOT", _pick("p", "RESULT_AND_BTTS", "Local y Sí", 2.2))]))

    def test_track_record_and_lights(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite"
            llm_pivots.ensure_table(db)
            with sqlite3.connect(db) as conn:
                rows = [(1, "PIVOT", "GOALS_FT", "Menos de 2,5", 2.0, 0, -1.0)] * 6 + \
                       [(2, "PIVOT", "CORNERS_MOST", "Local", 1.8, 1, 0.8)] * 5 + \
                       [(3, "AJUSTE_LLM", "CORNERS_MOST", "Local", 1.8, 0, -1.0)] * 3
                for i, (fid, kind, fam, lit, odd, res, pnl) in enumerate(rows):
                    conn.execute("INSERT INTO llm_pivots (fixture_id, refresh_id, selection_id, kind, market_family, "
                                 "selection_literal, odd_at_pivot, result, profit_units, registered_at_utc) "
                                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'x')", (fid, str(i), f"s{i}", kind, fam, lit, odd,
                                                                            res, pnl))
            record = rules.family_track_record(db)
        self.assertEqual(record["CORNERS_MOST"]["n"], 5)  # el AJUSTE_LLM no es un pick
        self.assertEqual(rules.light(record["CORNERS_MOST"]), "🟢")
        self.assertEqual(rules.light(record["GOALS_UNDER"]), "🔴")
        self.assertTrue(rules.light_label(_pick("x", "GOALS_FT", "Menos de 1,5", 2.0), record).startswith("🔴 GOALS_UNDER"))
        self.assertIn("🟢 CORNERS_MOST: 5/5", "\n".join(rules.instruction_lines(record)))
        info = rules.light_info(_pick("x", "CORNERS_MOST", "Local", 1.8), record)
        self.assertEqual((info["color"], info["n"], info["aciertos"]), ("verde", 5, 5))
        self.assertEqual(rules.light_info(_pick("y", "SAVES_TOTAL", "Más", 1.8), record)["color"], "amarillo")


class CheckCommandTest(BackupCheckCommandTest):
    def _go(self, block):
        return self._run(block, catalog_entries=CATALOG + EXTRA, numbers=NUMBERS_EXTRA)

    def test_rejects_same_script_but_not_paper_under(self):
        rc, out = self._go(_block({"selection_id": "U45", "reason": "r"},
                                  paper_pivots=[{"selection_id": "U25", "reason": "cerrado"}]))
        self.assertEqual(rc, 1, out)
        self.assertNotIn("PAPEL_UNDER_GOLES", out)
        self.assertIn("PAPEL_MISMO_GUION", out)
        rc, out = self._go(_block({"selection_id": "CT", "reason": "r"},
                                  pick_secundario=[{"selection_id": "CM", "reason": "domina"}]))
        self.assertEqual(rc, 1, out)
        self.assertIn("PAPEL_MISMO_GUION", out)
        self.assertEqual([r for r in llm_pivots.pivots(self.db) if r["kind"] != "AJUSTE_LLM"], [])

    def test_accepts_distinct_scripts_and_shows_lights(self):
        rc, out = self._go(_block({"selection_id": "U45", "reason": "r"},
                                  paper_pivots=[{"selection_id": "CM", "reason": "domina las bandas"}],
                                  pick_secundario=[{"selection_id": "SCO", "reason": "penaltis"}]))
        self.assertEqual(rc, 0, out)
        self.assertIn("SEMÁFORO", out)
        self.assertNotIn("AVISO respaldo en «Menos de» de goles", out)
        kinds = sorted(r["kind"] for r in llm_pivots.pivots(self.db))
        self.assertEqual(kinds, ["AJUSTE_LLM", "PICK_SECUNDARIO", "PIVOT", "RESPALDO"])

    def test_paper_pivot_records_engine_anchor(self):
        # 2026-12-14: los PIVOT se registraban con p_anchor nulo aunque numeros_motor.json tuviera ancla.
        numbers = {"filas": NUMBERS_EXTRA["filas"] + [_fila("CM", "CORNERS_MOST", 1.90, 0.47, p_motor=0.55)]}
        rc, out = self._run(_block({"selection_id": "U45", "reason": "r"},
                                   paper_pivots=[{"selection_id": "CM", "reason": "domina las bandas"}]),
                            catalog_entries=CATALOG + EXTRA, numbers=numbers)
        self.assertEqual(rc, 0, out)
        pivot = next(r for r in llm_pivots.pivots(self.db) if r["kind"] == "PIVOT")
        self.assertEqual((pivot["p_anchor"], pivot["anchor_source"]), (0.47, "MERCADO_SIN_MARGEN"))
        self.assertIsNone(pivot["p_llm"])


del BackupCheckCommandTest  # que no se ejecute dos veces
