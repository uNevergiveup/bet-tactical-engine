"""Liquidación de «Jugador marca o asiste» (2026-12-21): eventos + estadística de jugador."""
import unittest

from bet_engine.markets import player_settlement as ps
from bet_engine.markets.stats_settlement import MatchFacts, settle_any

NAMES = ["Ana Alfa", "Beto Bravo", "Caro Charlie", "Dani Delta", "Eva Echo", "Fede Foxtrot", "Gema Golf",
         "Hugo Hotel", "Ines India", "Juli Juliet", "Kike Kilo", "Lola Lima", "Mario Mike", "Nora November",
         "Oscar Oscar", "Paco Papa", "Quim Quebec", "Rosa Romeo", "Sara Sierra", "Tito Tango", "Ulises Uniform",
         "Vera Victor"]


def _fx(events, stats, status="FT"):
    starters = [{"player": {"id": i, "name": n}} for i, n in enumerate(NAMES, start=1)]
    rows = [{"player": {"id": pid}, "statistics": [{"games": {"minutes": 90},
                                                     "goals": {"total": g, "assists": a}}]}
            for pid, (g, a) in stats.items()]
    return {"fixture": {"status": {"short": status}},
            "lineups": [{"startXI": starters[:11], "substitutes": [{"player": {"id": 50, "name": "Juan Suplente"}}]},
                        {"startXI": starters[11:], "substitutes": []}],
            "players": [{"players": rows}], "events": events}


def _goal(scorer, assist=None, minute=30, detail="Normal Goal"):
    return {"type": "Goal", "detail": detail, "time": {"elapsed": minute},
            "player": {"id": scorer}, "assist": {"id": assist, "name": None}}


def _run(fx, literal, hg=2, ag=0):
    facts = MatchFacts(hg=hg, ag=ag, status=fx["fixture"]["status"]["short"], players=ps.player_summary(fx))
    return settle_any("PLAYER_GOAL_OR_ASSIST", None, hg=hg, ag=ag, facts=facts, literal=literal)


class GoalOrAssistTest(unittest.TestCase):
    def setUp(self):
        # Ana (1) asiste a Beto (2); Caro (3) marca de penalti sin asistencia.
        self.events = [_goal(2, assist=1), _goal(3, minute=70, detail="Penalty")]
        self.stats = {i: (0, 0) for i in range(1, 23)}
        self.stats[2] = (1, 0)
        self.stats[1] = (0, 1)
        self.stats[3] = (1, 0)

    def test_scorer_assister_and_neither(self):
        fx = _fx(self.events, self.stats)
        self.assertIs(_run(fx, "Beto Bravo"), True)     # marca
        self.assertIs(_run(fx, "Ana Alfa"), True)       # asiste
        self.assertIs(_run(fx, "Caro Charlie"), True)   # penalti marcado
        self.assertIs(_run(fx, "Dani Delta"), False)    # ni marca ni asiste

    def test_scoring_and_assisting_is_still_yes(self):
        events = [_goal(2, assist=1), _goal(1, assist=2, minute=60)]
        stats = {**self.stats, 1: (1, 1), 2: (1, 1)}
        fx = _fx(events, stats)
        self.assertIs(_run(fx, "Ana Alfa"), True)

    def test_own_goal_and_missed_penalty_do_not_count(self):
        events = [_goal(4, minute=20, detail="Own Goal"), _goal(5, minute=40, detail="Missed Penalty")]
        stats = {i: (0, 0) for i in range(1, 23)}
        fx = _fx(events, stats)
        self.assertIs(_run(fx, "Dani Delta"), False)
        self.assertIs(_run(fx, "Eva Echo"), False)

    def test_not_starter_is_void_and_unknown_is_unsupported(self):
        fx = _fx(self.events, self.stats)
        self.assertEqual(_run(fx, "Juan Suplente"), "PUSH")
        self.assertEqual(_run(fx, "Fulano Inexistente"), "NOT_SUPPORTED")

    def test_events_and_stats_disagree_goes_to_manual(self):
        # La estadística da una asistencia que el evento no recoge (y no hay gol): no se arriesga un "No".
        stats = {**self.stats, 4: (0, 1)}
        fx = _fx(self.events, stats)
        self.assertEqual(_run(fx, "Dani Delta"), "NOT_SUPPORTED")

    def test_extra_time_only_confirms_yes(self):
        fx = _fx(self.events, self.stats, status="AET")
        self.assertIs(_run(fx, "Beto Bravo"), True)
        self.assertEqual(_run(fx, "Dani Delta"), "NOT_SUPPORTED")

    def test_goal_after_90_does_not_count(self):
        fx = _fx([_goal(6, assist=7, minute=105)], {i: (0, 0) for i in range(1, 23)})
        self.assertIs(_run(fx, "Fede Foxtrot"), False)

    def test_old_summary_without_assist_events_is_unsupported(self):
        summary = ps.player_summary(_fx(self.events, self.stats))
        summary.pop("assist_events")
        self.assertEqual(ps.settle("PLAYER_GOAL_OR_ASSIST", None, "Beto Bravo", summary), "NOT_SUPPORTED")


if __name__ == "__main__":
    unittest.main()
