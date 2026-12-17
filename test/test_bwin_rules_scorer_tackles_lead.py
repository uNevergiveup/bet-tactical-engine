"""Reglamento de fútbol de Bwin (2026-12-08): goleador suplente que entra (17c/49), entradas sin
intercepciones (56) y "va por delante" sin goles en propia meta (30)."""
import unittest
import unittest.mock

from bet_engine.markets import half_goal_markets as hg
from bet_engine.markets import player_settlement as ps


def _fx():
    names = ["Ana Alfa", "Beto Bravo", "Caro Charlie", "Dani Delta", "Eva Echo", "Fede Foxtrot", "Gema Golf",
             "Hugo Hotel", "Ines India", "Juli Juliet", "Kike Kilo", "Lola Lima", "Mario Mike", "Nora November",
             "Oscar Oscar", "Paco Papa", "Quim Quebec", "Rosa Romeo", "Sara Sierra", "Tito Tango", "Ulises Uniform",
             "Vera Victor"]
    starters = [{"player": {"id": i, "name": n}} for i, n in enumerate(names, start=1)]
    return {
        "fixture": {"status": {"short": "FT"}},
        "lineups": [{"startXI": starters[:11], "substitutes": [{"player": {"id": 50, "name": "Juan Suplente"}},
                                                              {"player": {"id": 51, "name": "Pedro Banquillo"}}]},
                    {"startXI": starters[11:], "substitutes": []}],
        "players": [{"players": [
            {"player": {"id": 1, "name": "Ana Alfa"},
             "statistics": [{"games": {"minutes": 90}, "tackles": {"total": 2, "interceptions": 3}}]},
            {"player": {"id": 50, "name": "Juan Suplente"},
             "statistics": [{"games": {"minutes": 20}, "tackles": {"total": 0, "interceptions": 0}}]},
        ]}],
        "events": [{"type": "Goal", "detail": "Normal Goal", "time": {"elapsed": 80}, "player": {"id": 50}}],
    }


class ScorerSubstituteTest(unittest.TestCase):
    def test_sub_who_plays_and_scores_wins(self):
        s = ps.player_summary(_fx())
        with unittest.mock.patch.object(ps, "SUBSTITUTE_SCORER_COUNTS", True):  # regla de Bwin
            self.assertIs(ps.settle("PLAYER_SCORER", "player_player_scorer_1_plus_juan_suplente", "Juan Suplente", s), True)

    def test_yosports_sub_who_plays_and_scores_is_void(self):
        s = ps.player_summary(_fx())
        self.assertEqual(ps.settle("PLAYER_SCORER", "player_player_scorer_1_plus_juan_suplente", "Juan Suplente", s),
                         ps.PUSH)

    def test_sub_who_does_not_play_is_void(self):
        s = ps.player_summary(_fx())
        self.assertEqual(ps.settle("PLAYER_SCORER", "player_player_scorer_1_plus_pedro_banquillo", "Pedro Banquillo", s),
                         ps.PUSH)

    def test_card_prop_still_void_for_sub(self):
        s = ps.player_summary(_fx())
        self.assertEqual(ps.settle("PLAYER_CARDS", "player_player_cards_1_plus_juan_suplente", "Juan Suplente", s), ps.PUSH)


class TacklesTest(unittest.TestCase):
    def test_interceptions_do_not_count(self):
        s = ps.player_summary(_fx())
        self.assertIs(ps.settle("PLAYER_TACKLES", "player_player_tackles_2_plus_ana_alfa", "Ana Alfa", s), True)
        self.assertIs(ps.settle("PLAYER_TACKLES", "player_player_tackles_3_plus_ana_alfa", "Ana Alfa", s), False)


class LeadOwnGoalTest(unittest.TestCase):
    def test_own_goal_lead_does_not_count(self):
        key = "lead_any_home_yes"
        goals = [["home", 10, None, True], ["away", 60, None, False]]
        self.assertIs(hg.settle_lead(key, goals), False)
        self.assertIs(hg.settle_lead(key, [["home", 10, None, False]]), True)


if __name__ == "__main__":
    unittest.main()
