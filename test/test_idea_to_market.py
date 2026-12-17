"""De la idea al mercado (decisión del usuario, 2026-12-10; Getafe–Escaldes: tarjeta de Pochettino
elegida con un árbitro que pita mucho y amonesta poco)."""

from unittest import TestCase

import prematch_steps
from bet_engine.context.referee_profile import referee_lines, referee_market_reading
from bet_engine.context.tactical_method import closing_method_lines

KARLSEN = {"status": "OK", "referee": "Jacob Karlsen", "n": 7, "leagues": ["Superliga"],
           "means": {"fouls": 25.4, "yellow": 3.29, "red": 0.29}, "vs_cache_mean": {"fouls": 1.07, "yellow": 0.82}}
CARD = {"selection_id": "C1", "market_family": "PLAYER_CARDS", "selection_literal": "Maurizio Pochettino"}


class IdeaToMarketTest(TestCase):
    def test_closing_method_asks_to_map_ideas_to_markets(self):
        text = "\n".join(closing_method_lines("Getafe", "Inter Club d'Escaldes", "UEFA Europa Conference League"))
        self.assertIn("De la idea al mercado", text)
        self.assertIn("no se ofrecen", text)
        self.assertIn("Inferencia, no solo datos", text)

    def test_closing_method_maps_dominance_thesis_to_favourite_handicap(self):
        text = "\n".join(closing_method_lines("Málaga", "FC Barcelona", "LaLiga"))
        self.assertIn("Tesis de dominio", text)
        self.assertIn("hándicap 1X2 y el hándicap 1-2 del favorito", text)
        self.assertIn("paper_pivots", text)

    def test_referee_reading_translates_profile_to_markets(self):
        self.assertIn("faltas", referee_market_reading(KARLSEN))
        self.assertIn("Lectura para el mercado", "\n".join(referee_lines(KARLSEN)))
        strict = {**KARLSEN, "vs_cache_mean": {"fouls": 1.0, "yellow": 1.25}}
        self.assertIn("amonesta por encima", referee_market_reading(strict))
        self.assertIsNone(referee_market_reading({**KARLSEN, "n": 3}))  # muestra demasiado corta

    def test_card_pick_with_lenient_referee_warns_but_is_not_rejected(self):
        warning = prematch_steps._referee_card_warning({"referee_profile": KARLSEN}, [CARD])
        self.assertIn("AVISO tarjeta de jugador (Maurizio Pochettino)", warning)
        strict = {**KARLSEN, "vs_cache_mean": {"fouls": 1.0, "yellow": 1.2}}
        self.assertEqual(prematch_steps._referee_card_warning({"referee_profile": strict}, [CARD]), "")
        fouls = {**CARD, "market_family": "PLAYER_FOULS_COMMITTED"}
        self.assertEqual(prematch_steps._referee_card_warning({"referee_profile": KARLSEN}, [fouls]), "")


class RecommendationsLanesTest(TestCase):
    """Recomendaciones del 2026-12-10: respaldo jugable con freno, carril Pinnacle y avisos de ventana."""

    def test_backup_lane_pauses_after_stop_loss(self):
        from bet_engine.ledger.llm_pivots import BACKUP_STOP_LOSS_UNITS, backup_lane_status

        wins = [{"kickoff_utc": f"2026-12-0{i}", "id": i, "profit_units": 0.45} for i in range(1, 3)]
        self.assertTrue(backup_lane_status(wins)["status"].startswith("JUGABLE"))
        losses = [{"kickoff_utc": f"2026-12-1{i}", "id": 10 + i, "profit_units": -1.0}
                  for i in range(int(BACKUP_STOP_LOSS_UNITS))]
        lane = backup_lane_status(wins + losses)
        self.assertTrue(lane["status"].startswith("PAUSADO"))
        self.assertEqual(lane["drawdown_units"], BACKUP_STOP_LOSS_UNITS)

    def test_lead_time_notice(self):
        from datetime import datetime, timedelta, timezone

        from prematch_hour_batch import lead_time_notice

        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        self.assertIn("AVISO ventana", lead_time_notice([now + timedelta(hours=5)], now, "prepare"))
        self.assertIsNone(lead_time_notice([now + timedelta(hours=20)], now, "prepare"))
        self.assertIn("sin-xi", lead_time_notice([now + timedelta(hours=6)], now, "research"))
        self.assertIsNone(lead_time_notice([], now, "research"))

    def test_external_value_lines_list_only_value_rows(self):
        from prematch_hour_batch import _external_value_lines

        doc = {"filas": [
            {"selection_id": "A", "mercado": "1X2", "seleccion": "X", "cuota": 3.8,
             "referencia_externa": {"ev_bwin_vs_ref": 0.023, "cuota_justa": 3.715, "casa": "pinnacle"}},
            {"selection_id": "B", "mercado": "1X2", "seleccion": "1", "cuota": 1.9,
             "referencia_externa": {"ev_bwin_vs_ref": -0.04, "cuota_justa": 1.83, "casa": "pinnacle"}}]}
        text = "\n".join(_external_value_lines(doc))
        self.assertIn("VALOR_PINNACLE", text)
        self.assertIn("`A`", text)
        self.assertNotIn("`B`", text)
        self.assertEqual(_external_value_lines({"filas": []}), [])


class FigureDisciplineTest(TestCase):
    def test_closing_method_demands_matches_rivals_and_coherence(self):
        text = "\n".join(closing_method_lines("Napoli", "Milan", "Serie A"))
        for token in ("Disciplina de cifras", "Partidos, no goles", "ANTERIOR_AL_ENTRENADOR_ACTUAL", "sin respaldo del motor",
                      "Coherencia"):
            self.assertIn(token, text)
