"""Método táctico de los encargos LLM (2026-12-08): scouting por equipo en el research y plan de
partido en el cierre, con la exigencia de fuentes según el nivel de la competición."""

from unittest import TestCase

import prematch_hour_batch as hb
from bet_engine.context import tactical_method as tm
from bet_engine.context.backup_pick import INSTRUCTION


class TacticalMethodTest(TestCase):
    def test_competition_tier(self):
        for name in ("UEFA Champions League", "Premier League", "La Liga", "Bundesliga", "Serie A"):
            self.assertEqual(tm.competition_tier(name), tm.TIER_ELITE, name)
        for name in ("Liga 1", "Primera División", "Major League Soccer", "EFL Trophy", None):
            self.assertEqual(tm.competition_tier(name), tm.TIER_MEDIA, name)

    def test_research_scouting_covers_phases_and_cross(self):
        text = "\n".join(tm.research_scouting_lines("Real Madrid", "Arsenal", "UEFA Champions League"))
        for token in ("Salida de balón", "Sin balón", "Transiciones", "Balón parado", "Grietas",
                      "XI probable con rol", "el cruce", "análisis táctico especializado",
                      "Estado anímico", "Choques previos", "Perfil individual", "Árbitro y ambiente"):
            self.assertIn(token, text)
        media = "\n".join(tm.research_scouting_lines("Universitario", "Sport Huancayo", "Liga 1"))
        self.assertIn("INFERIDO", media)
        self.assertNotIn("análisis táctico especializado", media)

    def test_closing_method_and_prompt_wiring(self):
        text = "\n".join(tm.closing_method_lines("Barcelona", "Manchester City", "UEFA Champions League"))
        for token in ("Qué ha cambiado", "Estructura real", "zona por zona", "Claves de cada entrenador",
                      "Guiones", "De la lectura al mercado", "Factor humano", "INFERIDO"):
            self.assertIn(token, text)
        row = {"home": "Barcelona", "away": "Manchester City", "league": "UEFA Champions League"}
        self.assertIn("Competición de élite", "\n".join(hb._closing_method_lines(row)))
        row = {"home": "Napoli", "away": "Club Brugge", "football_context": {"competition": "UEFA Champions League"}}
        self.assertIn("The Athletic", "\n".join(hb._research_scouting_lines(row)))

    def test_knockout_format_is_guidance_in_every_step(self):
        """Kifisia–Kalamata 2026-12-23: el formato se usó contra el over y no contra el respaldo multigol."""
        closing = "\n".join(tm.closing_method_lines("Kifisia", "Kalamata", "Cup"))
        for token in ("orientación, no regla", "penaltis directos", "0-0 (o 1-0) largo", "Multigol 2-5"):
            self.assertIn(token, closing)
        self.assertIn("0-0 o 1-0 largo", INSTRUCTION)
        cup = {"match_dossier": {"context_flags": ["FASE_ELIMINATORIA_HOY: Round of 16. Verifica"]}}
        self.assertIn("Formato de la eliminatoria", "\n".join(hb._research_questions(cup, [])))
        self.assertNotIn("Formato de la eliminatoria", "\n".join(hb._research_questions({}, [])))
