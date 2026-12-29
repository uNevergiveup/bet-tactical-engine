"""Plazo de liquidación: inicio + 1 h 50 min, con el estado de API-Football como única prueba de final."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import prematch_phase1 as phase1
from bet_engine.ledger import llm_pivots, paper_settlement as ps

KO = datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)


def _at(minutes):
    return (KO + timedelta(minutes=minutes)).isoformat()


def _fixture(short="FT", stats=True, fid=1):
    teams = {"home": {"id": 10}, "away": {"id": 20}}
    block = [{"type": "Corner Kicks", "value": 5}, {"type": "Yellow Cards", "value": 1}]
    fx = {"fixture": {"id": fid, "date": KO.isoformat(), "status": {"short": short}}, "teams": teams,
          "score": {"halftime": {"home": 0, "away": 0}, "fulltime": {"home": 0, "away": 0}},
          "events": [], "statistics": [], "players": [], "lineups": []}
    if stats:
        fx["statistics"] = [{"team": t, "statistics": block} for t in teams.values()]
        fx["lineups"] = [{"team": t, "startXI": [{"player": {"id": t["id"] * 100 + n, "name": f"J{n}"}}
                                                 for n in range(11)]} for t in teams.values()]
        fx["players"] = [{"team": t, "players": [{"player": {"id": t["id"], "name": "X"}, "statistics": [
            {"games": {"minutes": 90, "substitute": False}}]}]} for t in teams.values()]
    return fx


class _Client:
    def __init__(self, fx):
        self.fx = fx

    def get(self, endpoint, **params):
        return SimpleNamespace(response=[self.fx], params=params, fetched_at_utc=_at(112))


class SettleTimingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _fetch(self, fx, minutes):
        return ps.fetch_final_scores(_Client(fx), [1], outputs_root=self.root, now_utc=_at(minutes))

    def test_pivots_settle_from_110_minutes(self):
        db = self.root / "ledger.sqlite"
        llm_pivots.record_pivots(db, fixture_id=1, refresh_id="R", kickoff_utc=KO.isoformat(), llm_decision="NO_BET",
                                 vetoed_selection_id=None, pivots=[{
                                     "selection_id": "U", "reason": "r", "market_family": "GOALS_FT",
                                     "canonical_key": "under_2_5_goals", "odd_at_pivot": 1.5,
                                     "captured_at_utc": _at(-60)}])
        score = lambda fid: {"hg": 0, "ag": 0}  # noqa: E731
        self.assertEqual(llm_pivots.settle_pivots(db, score, now_utc=_at(109))["too_early"], 1)
        # Sin marcador (sigue en juego) no se liquida aunque el plazo haya pasado.
        self.assertEqual(llm_pivots.settle_pivots(db, lambda fid: None, now_utc=_at(110))["sin_marcador"], 1)
        self.assertEqual(llm_pivots.settle_pivots(db, score, now_utc=_at(110))["settled"], 1)

    def test_unfinished_match_is_never_written(self):
        for short in ("2H", "HT", "ET", "BT", "P", "SUSP", "INT", "PST", "NS"):
            res = self._fetch(_fixture(short), 125)
            self.assertEqual((res["written"], res["not_finished"]), (0, 1), short)

    def test_finished_with_stats_is_written_at_110(self):
        self.assertEqual(self._fetch(_fixture(), 110)["written"], 1)

    def test_finished_without_stats_waits_until_two_hours(self):
        res = self._fetch(_fixture(stats=False), 112)
        self.assertEqual((res["written"], res["waiting_stats"]), (0, 1))
        self.assertEqual(self._fetch(_fixture(stats=False), 120)["written"], 1)

    def test_unfinished_answer_is_not_reused_for_an_hour(self):
        now = [KO + timedelta(minutes=111)]
        answers = [_fixture("2H"), _fixture("FT")]

        def transport(endpoint, params, headers, timeout):
            return 200, {}, {"errors": [], "paging": {"current": 1, "total": 1}, "response": [answers.pop(0)]}

        client = phase1.Phase1ApiClient(self.root / "cache", offline=False, max_new_calls=5, key="x",
                                        transport=transport, clock=lambda: now[0], sleeper=lambda s: None)

        def ask():
            return client.get("fixtures", ids="1").response[0]["fixture"]["status"]["short"]

        self.assertEqual(ask(), "2H")
        now[0] += timedelta(minutes=5)
        self.assertEqual(ask(), "FT")
        now[0] += timedelta(minutes=30)  # completo: vuelve a valer la caché de una hora
        self.assertEqual(ask(), "FT")
        self.assertEqual(client.new_calls, 2)


if __name__ == "__main__":
    unittest.main()
