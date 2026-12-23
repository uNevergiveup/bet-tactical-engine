"""Local/visitante invertido por API-Football tras el partido (2026-12-23, fixture 1660710)."""

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bet_engine.ledger import llm_pivots, match_orientation as mo, picks_view, store
from bet_engine.ledger.match_facts import FactsLookup
from bet_engine.ledger.paper_settlement import _find_final_score, fetch_final_scores, settle_paper_observations

FID, NASSR, AHLI = 1660710, 2939, 2929
NOW = "2026-12-23T20:00:00+00:00"


class MatchOrientationTests(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.outputs = Path(td.name) / "outputs"
        self.db = self.outputs / "ledger" / "ledger.sqlite"
        self.db.parent.mkdir(parents=True)
        store.init_db(self.db)
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO fixtures (fixture_id, home, home_id, away, away_id) VALUES (?,?,?,?,?)",
                         (FID, "Al-Nassr", NASSR, "Al-Ahli Jeddah", AHLI))

    def _score(self, home_id: int, away_id: int) -> None:
        folder = self.outputs / "ledger" / "final_scores" / str(FID)
        folder.mkdir(parents=True)
        (folder / "liquidacion.json").write_text(json.dumps({
            "fixture_id": FID, "final_score": {"hg": 1, "ag": 3, "status": "FT"},
            "match_summary": {
                "fixture_id": FID, "status": "FT", "fulltime": [1, 3], "halftime": [0, 1],
                "team_ids": {"home": home_id, "away": away_id},
                "team_stats": {"home": {"corners": 2, "yellow": 1, "red": 0},
                               "away": {"corners": 7, "yellow": 3, "red": 0}},
                "goals": [["away", 9, None, False], ["home", 59, None, False],
                          ["away", 72, None, False], ["away", 88, None, False]], "players": None}}))

    def _observations(self) -> None:
        for sid, fam, key in (("x2", "DOUBLE_CHANCE", "double_chance_x2"), ("1x", "DOUBLE_CHANCE", "double_chance_1x"),
                              ("o25", "GOALS_FT", "over_2_5_goals"), ("h15", "GOALS_TEAM", "home_over_1_5_goals")):
            store.upsert_observation(self.db, {"fixture_id": FID, "selection_id": sid, "market_family": fam,
                                               "canonical_key": key, "kickoff_utc": "2026-12-23T16:00:00+00:00"})

    def _settle(self) -> tuple[dict, dict]:
        self._observations()
        res = settle_paper_observations(self.db, now_utc=NOW, outputs_root=self.outputs)
        return res, {r["selection_id"]: r["result"] for r in store.fetch_rows(self.db)}

    def test_equipos_invertidos_se_giran(self) -> None:
        self._score(AHLI, NASSR)
        self.assertEqual(self._settle()[1], {"x2": 0, "1x": 1, "o25": 1, "h15": 1})

    def test_mismo_orden_no_cambia(self) -> None:
        self._score(NASSR, AHLI)
        self.assertEqual(self._settle()[1], {"x2": 1, "1x": 0, "o25": 1, "h15": 0})

    def test_otros_equipos_no_se_liquida_y_avisa(self) -> None:
        self._score(NASSR, 999)
        res, results = self._settle()
        self.assertEqual(set(results.values()), {None})
        self.assertEqual(res["equipos_no_coinciden"], [FID])
        self.assertIsNone(FactsLookup(self.outputs, self.db, [FID])(FID, {"hg": 1, "ag": 3}))

        class NoCalls:
            def get(self, *_a, **_k):
                raise AssertionError("no debe volver a pedirse")
        self.assertEqual(fetch_final_scores(NoCalls(), [FID], outputs_root=self.outputs)["written"], 0)

    def test_sin_ids_se_deja_como_estaba(self) -> None:
        self._score(None, None)
        self.assertEqual(_find_final_score(self.outputs, FID, self.db), {"hg": 1, "ag": 3})

    def test_hechos_marcador_visible_y_pivote(self) -> None:
        self._score(AHLI, NASSR)
        score = _find_final_score(self.outputs, FID, self.db)
        self.assertEqual(score, {"hg": 3, "ag": 1})
        lookup = FactsLookup(self.outputs, self.db, [FID])
        facts = lookup(FID, score)
        self.assertEqual((facts.ht, facts.corners, facts.yellows), ((1, 0), (7, 2), (3, 1)))
        self.assertEqual([g[0] for g in facts.goals], ["home", "away", "home", "home"])
        shown = picks_view.final_scores(self.outputs, {FID})[FID]
        self.assertEqual((shown["ft"], shown["ht"], shown["corners"]), ([3, 1], [1, 0], [7, 2]))
        llm_pivots.ensure_table(self.db)
        with sqlite3.connect(self.db) as conn:
            cols = {"fixture_id": FID, "refresh_id": "R", "selection_id": "x2", "kind": "PIVOT",
                    "market_family": "DOUBLE_CHANCE", "canonical_key": "double_chance_x2", "odd_at_pivot": 1.63,
                    "kickoff_utc": "2026-12-23T16:00:00+00:00", "registered_at_utc": NOW}
            conn.execute(f"INSERT INTO llm_pivots ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                         tuple(cols.values()))
        llm_pivots.settle_pivots(self.db, lambda f: _find_final_score(self.outputs, f, self.db), now_utc=NOW,
                                 facts_lookup=lookup)
        row = llm_pivots.pivots(self.db)[0]
        self.assertEqual((row["result"], row["profit_units"], row["final_hg"], row["final_ag"]), (0, -1.0, 3, 1))

    def test_respuesta_cruda_de_api(self) -> None:
        fx = {"teams": {"home": {"id": AHLI}, "away": {"id": NASSR}}, "goals": {"home": 1, "away": 3},
              "score": {"fulltime": {"home": 1, "away": 3}, "extratime": {"home": None, "away": None}}}
        out = mo.orient_api_fixture(fx, (NASSR, AHLI))
        self.assertEqual((out["teams"]["home"]["id"], out["goals"], out["score"]["fulltime"]),
                         (NASSR, {"home": 3, "away": 1}, {"home": 3, "away": 1}))
        self.assertEqual(fx["goals"], {"home": 1, "away": 3})
        self.assertIsNone(mo.orient_api_fixture(fx, (1, 2)))


if __name__ == "__main__":
    unittest.main()
