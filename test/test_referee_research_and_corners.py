"""Extracción de árbitro desde informes de research cuando API-Football trae referee=null, y avisos de tarjetas/córners."""

import unittest

from bet_engine.context import backup_pick, referee_profile


class RefereeFromResearchTest(unittest.TestCase):
    def test_extracts_appointed_referee_from_real_research_phrasings(self):
        sapir = (
            "### d) Árbitro y ambiente\n\n"
            "La árbitra designada es **Sapir Berman** (CONFIRMADO_OFICIAL, IFA), con **Eitan Shmuelevitz en el VAR**."
        )
        reeves = (
            "### d) Árbitro y ambiente\n\n"
            "Cuatro bases especializadas señalan a **Tom Reeves** como colegiado designado (PUBLICADO_PREPARTIDO; "
            "4,8 tarjetas por partido)."
        )
        gillett = (
            "### d) Árbitro y ambiente\n\n"
            "El colegiado designado es el australiano **Jarred Gillett**, con **Peter Bankes en el VAR**."
        )
        self.assertEqual(referee_profile.extract_referee_from_research([sapir]), "Sapir Berman")
        self.assertEqual(referee_profile.extract_referee_from_research([reeves]), "Tom Reeves")
        self.assertEqual(referee_profile.extract_referee_from_research([gillett]), "Jarred Gillett")

    def test_ignores_unverified_missing_referee_or_var_only(self):
        missing = (
            "### d) Árbitro y ambiente\n\n"
            "**Árbitro (NO_VERIFICADO):** Al corte de la investigación, la designación exacta del árbitro principal "
            "no figuraba en los canales accesibles."
        )
        self.assertIsNone(referee_profile.extract_referee_from_research([missing]))

    def test_referee_lines_explain_research_fallback_without_cache_matches(self):
        prof = {"status": "SIN_PARTIDOS_EN_CACHE", "referee": "Tom Reeves", "source": "RESEARCH"}
        txt = "\n".join(referee_profile.referee_lines(prof))
        self.assertIn("Tom Reeves", txt)
        self.assertIn("designación extraída del research", txt)
        self.assertIn("usa las medias documentadas con fuente fiable en el informe", txt)

    def test_board_lines_include_cards_research_referee_and_corners_under_caution(self):
        txt = "\n".join(backup_pick.board_lines([]))
        self.assertIn("no descartes tarjetas solo porque falte en API-Football", txt)
        self.assertIn("sesgo a la baja en líneas cortas: en «Menos de» córners", txt)


if __name__ == "__main__":
    unittest.main()
