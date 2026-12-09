"""Mercados raros rescatables, liquidación de remates/faltas y liquidación manual (2026-12-09)."""
import tempfile
import unittest
from pathlib import Path

from bet_engine.context import rare_markets as rm
from bet_engine.ledger import llm_pivots
from bet_engine.markets.stats_settlement import MatchFacts, settle_any


def entry(sid, header, sel, odd, family="UNMAPPED_COMMERCIAL_MARKET", key=None, scope="MATCH"):
    return {"selection_id": sid, "market_header_literal": header, "selection_literal": sel, "odd": odd,
            "market_family": family, "canonical_key": key, "target_scope": scope}


class RareMarketsBoardTest(unittest.TestCase):
    def test_unpriced_markets_listed_with_fair_price_and_settlement(self):
        catalog = [
            entry("a1", "Marca desde fuera del área (YoSports)", "Nico Paz Sí 1", 3.8),
            entry("b1", "Tarjeta Roja en el Partido (YoSports)", "Sí", 6.0),
            entry("b2", "Tarjeta Roja en el Partido (YoSports)", "No", 1.10),
            entry("c1", "Tiros del partido", "Menos de 24,5", 1.9, "SHOTS_COLLECTIVE", "under_24_5_shots"),
            entry("c2", "Tiros del partido", "Más de 24,5", 1.9, "SHOTS_COLLECTIVE", "over_24_5_shots"),
            entry("d1", "Total de goles | Tiempo reglamentario", "Más de 2,5", 1.8, "GOALS_FT", "over_2_5"),
        ]
        numbers = {"margen_max_2vias_partido": 0.08,
                   "filas": [{"selection_id": "d1", "p_motor": 0.55, "familia": "GOALS_FT", "mercado": "x"}]}
        doc = rm.board(catalog, numbers)
        by_header = {r["mercado"]: r for r in doc["sin_numero"]}
        self.assertNotIn("Total de goles | Tiempo reglamentario", by_header)
        outside = by_header["Marca desde fuera del área (YoSports)"]
        self.assertEqual(outside["liquidacion"], "MANUAL")
        self.assertIn("disparo lejano", outside["datos_para_razonar"])
        self.assertAlmostEqual(outside["selecciones"][0]["p_sin_margen"], round((1 / 3.8) / 1.08, 4))
        red = {s["selection_id"]: s["p_sin_margen"] for s in by_header["Tarjeta Roja en el Partido (YoSports)"]["selecciones"]}
        self.assertAlmostEqual(red["b1"] + red["b2"], 1.0, places=3)
        shots = by_header["Tiros del partido"]
        self.assertEqual(shots["liquidacion"], "AUTO")
        self.assertAlmostEqual(shots["selecciones"][0]["p_sin_margen"], 0.5, places=3)
        text = "\n".join(rm.board_lines(doc))
        self.assertIn("Mercados raros rescatables", text)
        self.assertIn("`a1`", text)

    def test_niche_modeled_rows_ranked_by_gap(self):
        numbers = {"filas": [
            {"selection_id": "s1", "mercado": "Tiros del partido", "seleccion": "Menos de 24,5", "familia": "SHOTS_COLLECTIVE",
             "cuota": 2.0, "p_motor": 0.58, "p_mercado_sin_margen": 0.48},
            {"selection_id": "s2", "mercado": "Tiros del partido", "seleccion": "Más de 24,5", "familia": "SHOTS_COLLECTIVE",
             "cuota": 1.8, "p_motor": 0.42, "p_mercado_sin_margen": 0.52},
            {"selection_id": "g1", "mercado": "Total de goles", "seleccion": "Más de 2,5", "familia": "GOALS_FT",
             "cuota": 1.8, "p_motor": 0.9, "p_mercado_sin_margen": 0.5},
        ]}
        doc = rm.board([], numbers)
        self.assertEqual([r["selection_id"] for r in doc["raros_con_numero"]], ["s1"])
        self.assertEqual(doc["raros_con_numero"][0]["ventaja_pp"], 10.0)


class CountSettlementTest(unittest.TestCase):
    def test_shots_on_target_and_fouls_settle_at_90(self):
        facts = MatchFacts(hg=1, ag=2, status="FT", shots=(10, 9), on_target=(3, 5), fouls=(12, 14))
        self.assertIs(settle_any("SHOTS_COLLECTIVE", "under_20_5_shots", hg=1, ag=2, facts=facts), True)
        self.assertIs(settle_any("SHOTS_COLLECTIVE", "home_over_12_5_shots", hg=1, ag=2, facts=facts), False)
        self.assertIs(settle_any("ON_TARGET_COLLECTIVE", "away_over_4_5_on_target", hg=1, ag=2, facts=facts), True)
        self.assertIs(settle_any("FOULS_COLLECTIVE", "over_25_5_fouls", hg=1, ag=2, facts=facts), True)

    def test_extra_time_or_missing_stats_not_settled(self):
        aet = MatchFacts(hg=1, ag=2, status="AET", shots=(10, 9))
        self.assertEqual(settle_any("SHOTS_COLLECTIVE", "under_20_5_shots", hg=1, ag=2, facts=aet), "NOT_SUPPORTED")
        none = MatchFacts(hg=1, ag=2, status="FT")
        self.assertEqual(settle_any("SHOTS_COLLECTIVE", "under_20_5_shots", hg=1, ag=2, facts=none), "NOT_SUPPORTED")


class ManualSettlementTest(unittest.TestCase):
    def test_manual_settlement_of_rare_market(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite"
            pivots = [{"selection_id": "a1", "reason": "Nico Paz dispara de lejos ante bloque bajo",
                       "market_family": "UNMAPPED_COMMERCIAL_MARKET", "canonical_key": None,
                       "market_header_literal": "Marca desde fuera del área (YoSports)",
                       "selection_literal": "Nico Paz Sí 1", "odd_at_pivot": 3.8,
                       "captured_at_utc": "2026-12-09T17:12:00+00:00"}]
            llm_pivots.record_pivots(db, fixture_id=1635637, refresh_id="r1", kickoff_utc="2026-12-09T17:45:00+00:00",
                                     llm_decision="NO_BET", vetoed_selection_id=None, pivots=pivots,
                                     kind="PICK_SECUNDARIO")
            pending = llm_pivots.pending_manual(db, now_utc="2026-12-09T23:00:00+00:00")
            self.assertEqual(len(pending), 1)
            self.assertEqual(llm_pivots.pending_manual(db, now_utc="2026-12-09T18:00:00+00:00"), [])
            row = llm_pivots.settle_manual(db, pending[0]["id"], "ganada", note="acta",
                                           now_utc="2026-12-09T23:00:00+00:00")
            self.assertEqual(row["profit_units"], 2.8)
            stored = llm_pivots.pivots(db, "id = ?", (pending[0]["id"],))[0]
            self.assertEqual((stored["settlement_status"], stored["settlement_source"]), ("SETTLED", "MANUAL"))
            with self.assertRaises(ValueError):
                llm_pivots.settle_manual(db, pending[0]["id"], "perdida")
            with self.assertRaises(ValueError):
                llm_pivots.settle_manual(db, pending[0]["id"], "quizá")


if __name__ == "__main__":
    unittest.main()
