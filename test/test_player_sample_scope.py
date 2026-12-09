"""Muestra de jugador entre competiciones y casado de nombres Kambi/API-Football (2026-12-09)."""
import unittest
from collections import defaultdict

from bet_engine.context import hour_batch_players as hbp


def games(n_same, n_other):
    return ([{"same_competition": True, "minutes": 90}] * n_same
            + [{"same_competition": False, "minutes": 90}] * n_other)


class SampleScopeTests(unittest.TestCase):
    def test_league_with_enough_games_keeps_same_competition(self):
        sample, scope = hbp.choose_sample_scope(games(8, 3))
        self.assertEqual((len(sample), scope), (8, hbp.SCOPE_SAME))

    def test_champions_matchday_uses_official_season(self):
        sample, scope = hbp.choose_sample_scope(games(5, 13))
        self.assertEqual((len(sample), scope), (18, hbp.SCOPE_SEASON))

    def test_only_same_competition_available(self):
        self.assertEqual(hbp.choose_sample_scope(games(4, 0))[1], hbp.SCOPE_SAME)

    def test_friendlies_are_excluded(self):
        self.assertTrue(hbp._is_friendly({"league_id": 667, "league_name": "Friendlies Clubs"}))
        self.assertTrue(hbp._is_friendly({"league_id": 1, "league_name": "Club Friendlies 3"}))
        self.assertFalse(hbp._is_friendly({"league_id": 2, "league_name": "UEFA Champions League"}))


class NameResolutionTests(unittest.TestCase):
    def setUp(self):
        self.names = defaultdict(set)
        for side, pid, name in (("home", 1, "Antony"), ("home", 2, "A. Ezzalzouli"), ("home", 3, "Isco"),
                                ("away", 4, "Nico Paz"), ("away", 5, "A. Douvikas"), ("home", 6, "Marc Bartra"),
                                ("away", 7, "Marc Kempf")):
            self.names[hbp._norm_name(name)].add((side, pid))

    def test_exact(self):
        self.assertEqual(hbp.resolve_player("Nico Paz", self.names), ({("away", 4)}, hbp.NAME_EXACT))

    def test_long_kambi_name_single_token_api(self):
        self.assertEqual(hbp.resolve_player("Antony Matheus dos Santos", self.names)[0], {("home", 1)})

    def test_initial_plus_surname(self):
        self.assertEqual(hbp.resolve_player("Abde Ezzalzouli", self.names), ({("home", 2)}, hbp.NAME_TOKENS))

    def test_last_name_fallback_when_initial_differs(self):
        self.assertEqual(hbp.resolve_player("Tasos Douvikas", self.names), ({("away", 5)}, hbp.NAME_LAST))

    def test_unknown_stays_unresolved(self):
        self.assertEqual(hbp.resolve_player("Assane Diao", self.names), (set(), None))

    def test_ambiguous_first_name_not_matched_by_first_token(self):
        # "Marc" no basta: solo casa por apellido completo.
        self.assertEqual(hbp.resolve_player("Marc-Oliver Kempf", self.names)[0], {("away", 7)})


if __name__ == "__main__":
    unittest.main()
