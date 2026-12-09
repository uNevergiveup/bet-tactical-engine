"""P7: liquidación de córners, tarjetas y mitades (auditoría 2026-12-06)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from bet_engine.ledger import llm_pivots, match_facts, paper_settlement, store
from bet_engine.markets import market_benchmark as mb
from bet_engine.markets.goal_grid_settlement import NOT_SUPPORTED, PUSH
from bet_engine.markets.stats_settlement import MatchFacts, settle_any, settle_stats_selection

NAMES = {"home": "Molde FK", "away": "Viking FK"}


def _facts(**kw) -> MatchFacts:
    base = dict(hg=3, ag=5, status="FT", ht=(2, 2), corners=(7, 4), yellows=(2, 3), reds=(0, 0), team_names=NAMES)
    base.update(kw)
    return MatchFacts(**base)


def _s(family, key=None, literal=None, **kw):
    return settle_stats_selection(family, key, facts=_facts(**kw), literal=literal)


class StatsSettlementTests(unittest.TestCase):
    def test_corners(self) -> None:
        self.assertIs(_s("CORNERS_TOTAL", "over_10_5_corners"), True)
        self.assertIs(_s("CORNERS_TOTAL", "under_10_5_corners"), False)
        self.assertIs(_s("CORNERS_TEAM", "away_over_3_5_corners"), True)
        self.assertIs(_s("CORNERS_TEAM", "home_under_6_5_corners"), False)
        self.assertIs(_s("CORNERS_BOTH_TEAMS", literal="4+ · Sí"), True)
        self.assertIs(_s("CORNERS_BOTH_TEAMS", literal="5+ · Sí"), False)
        self.assertIs(_s("CORNERS_BOTH_TEAMS", literal="5+ · No"), True)
        self.assertIs(_s("CORNERS_MOST", literal="Molde FK"), True)
        self.assertIs(_s("CORNERS_MOST", literal="X"), False)
        self.assertEqual(_s("CORNERS_MOST", literal="Otro equipo"), NOT_SUPPORTED)
        # Clave de total en familia de equipo (o al revés): no se adivina.
        self.assertEqual(_s("CORNERS_TEAM", "over_10_5_corners"), NOT_SUPPORTED)
        self.assertEqual(_s("CORNERS_TOTAL", "home_over_3_5_corners"), NOT_SUPPORTED)

    def test_extra_time_or_missing_stats_is_not_settled(self) -> None:
        self.assertEqual(_s("CORNERS_TOTAL", "over_10_5_corners", status="AET"), NOT_SUPPORTED)
        self.assertEqual(_s("CARDS_TOTAL", "over_3_5_cards", status="AET"), NOT_SUPPORTED)
        self.assertEqual(_s("CORNERS_TOTAL", "over_10_5_corners", corners=None), NOT_SUPPORTED)
        self.assertEqual(_s("CARDS_TOTAL", "over_3_5_cards", yellows=None), NOT_SUPPORTED)
        # Las mitades solo necesitan el descanso: con prórroga el marcador de 90' sigue valiendo.
        self.assertIs(_s("GOALS_H1", "h1_over_3_5_goals", status="AET"), True)

    def test_cards_count_red_as_two_and_refuse_ambiguity(self) -> None:
        self.assertIs(_s("CARDS_TOTAL", "over_4_5_cards"), True)        # 5 amarillas
        self.assertIs(_s("CARDS_FT_HOME", "home_under_2_5_cards"), True)
        self.assertIs(_s("CARDS_FT_AWAY", "away_over_2_5_cards"), True)
        self.assertEqual(_s("CARDS_FT_AWAY", "home_over_2_5_cards"), NOT_SUPPORTED)
        # Una roja: 2 + 2 = 4 o, si API cuenta la 2.ª amarilla aparte, 3 + 2 − 1 = 4 → [3, 4] sumado al visitante.
        reds = dict(yellows=(2, 2), reds=(0, 1))
        self.assertIs(_s("CARDS_TOTAL", "over_3_5_cards", **reds), True)   # [5, 6]... 2 + [3, 4]
        self.assertIs(_s("CARDS_TOTAL", "over_6_5_cards", **reds), False)
        self.assertEqual(_s("CARDS_TOTAL", "over_5_5_cards", **reds), NOT_SUPPORTED)  # 5 o 6: ambiguo
        self.assertIs(_s("CARDS_BOTH_TEAMS", literal="2+ · Sí", **reds), True)

    def test_cards_most_draw_checks_every_value(self) -> None:
        # Local 6 fijo; visitante con 2 rojas en [5, 7]: en los extremos no hay empate, en el 6 sí.
        # Mirar solo las esquinas daría "False" sin serlo: tiene que salir ambiguo.
        self.assertEqual(_s("CARDS_MOST", literal="X", yellows=(6, 3), reds=(0, 2)), NOT_SUPPORTED)
        self.assertIs(_s("CARDS_MOST", literal="Viking FK", yellows=(1, 2), reds=(0, 1)), True)

    def test_halves(self) -> None:
        # 3-5 final con 2-2 al descanso → 2.ª parte 1-3.
        self.assertIs(_s("GOALS_H1", "h1_over_3_5_goals"), True)
        self.assertIs(_s("GOALS_H2", "h2_under_3_5_goals"), False)
        self.assertIs(_s("GOALS_TEAM_H2", "h2_away_over_2_5_goals"), True)
        self.assertIs(_s("1X2_H1", "h1_draw"), True)
        self.assertIs(_s("1X2_H2", "h2_away_win"), True)
        self.assertIs(_s("BTTS_H2", "h2_btts_yes"), True)
        self.assertIs(_s("DOUBLE_CHANCE_H1", "h1_double_chance_12"), False)
        self.assertEqual(_s("DNB_H1", "h1_dnb_home"), PUSH)
        self.assertEqual(_s("GOALS_H1", "h2_over_0_5_goals"), NOT_SUPPORTED)   # clave de la otra mitad
        self.assertEqual(_s("GOALS_H1", "h1_over_0_5_goals", ht=None), NOT_SUPPORTED)
        self.assertEqual(_s("GOALS_H2", "h2_over_0_5_goals", ht=(4, 0)), NOT_SUPPORTED)  # descanso imposible

    def test_settle_any_keeps_full_time_grid(self) -> None:
        self.assertIs(settle_any("GOALS_FT", "over_2_5_goals", hg=3, ag=5), True)
        self.assertEqual(settle_any("CORNERS_TOTAL", "over_10_5_corners", hg=3, ag=5), NOT_SUPPORTED)
        self.assertIs(settle_any("CORNERS_TOTAL", "over_10_5_corners", hg=3, ag=5, facts=_facts()), True)


def _detail(fid=10, ft=(3, 5), ht=(2, 2), status="FT", corners=(7, 4), yellows=(2, None), with_stats=True):
    def stats(c, y):
        return [{"type": "Corner Kicks", "value": c}, {"type": "Yellow Cards", "value": y},
                {"type": "Red Cards", "value": None}]
    return {"fixture": {"id": fid, "status": {"short": status}},
            "teams": {"home": {"id": 1, "name": "Molde"}, "away": {"id": 2, "name": "Viking"}},
            "score": {"fulltime": {"home": ft[0], "away": ft[1]}, "halftime": {"home": ht[0], "away": ht[1]}},
            "statistics": [{"team": {"id": 1}, "statistics": stats(corners[0], yellows[0])},
                           {"team": {"id": 2}, "statistics": stats(corners[1], yellows[1])}] if with_stats else []}


class MatchFactsTests(unittest.TestCase):
    def test_summary_and_null_as_zero(self) -> None:
        summary = match_facts.detail_summary(_detail())
        self.assertEqual(summary["halftime"], [2, 2])
        self.assertEqual(summary["team_stats"]["away"], {"corners": 4, "yellow": 0, "red": 0, "saves": None,
                                                              "on_target": None, "offsides": None,
                                                              "shots": None, "fouls": None})
        self.assertIsNone(match_facts.detail_summary(_detail(status="NS")))

    def test_conflicting_score_gives_no_facts(self) -> None:
        summary = match_facts.detail_summary(_detail())
        self.assertIsNone(match_facts.build_facts({"hg": 3, "ag": 4}, summary))
        facts = match_facts.build_facts({"hg": 3, "ag": 5}, summary, team_names=NAMES)
        self.assertEqual((facts.corners, facts.yellows, facts.reds, facts.ht), ((7, 4), (2, 0), (0, 0), (2, 2)))

    def test_cache_scan_prefers_response_with_stats(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / match_facts.CACHE_SUBDIR
            folder.mkdir(parents=True)
            (folder / "a.json").write_text(json.dumps({"fetched_at_utc": "2026-12-07T00:00:00Z",
                                                       "response": [_detail(with_stats=False)]}))
            (folder / "b.json").write_text(json.dumps({"fetched_at_utc": "2026-12-06T00:00:00Z",
                                                       "response": [_detail(), _detail(fid=11)]}))
            found = match_facts.scan_cache(Path(td), [10])
        self.assertEqual(set(found), {10})
        self.assertIsNotNone(found[10]["team_stats"])

    def test_bwin_names_from_observations(self) -> None:
        rows = [{"canonical_key": "home_win", "selection_literal": "Molde FK"},
                {"canonical_key": "away_over_1_5_corners", "market_header_literal": "Viking FK - Total de córners | Tiempo reglamentario"}]
        self.assertEqual(match_facts.bwin_team_names(rows), NAMES)


def _obs(sel, family, key, header, literal, **kw):
    row = {"fixture_id": 10, "selection_id": sel, "bwin_event_id": "E", "league_id": 39,
           "kickoff_utc": "2026-12-01T15:00:00Z", "market_family": family, "canonical_key": key,
           "market_header_literal": header, "selection_literal": literal, "odd_open": 1.9,
           "odd_open_utc": "t0", "p_model_eff": 0.5}
    row.update(kw)
    return row


class PaperSettlementP7Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name) / "outputs"
        self.db = self.root / "ledger" / "l.sqlite"
        folder = paper_settlement.final_scores_dir(self.root) / "10"
        folder.mkdir(parents=True)
        (folder / "liquidacion.json").write_text(json.dumps({
            "fixture_id": 10, "final_score": {"hg": 3, "ag": 5, "status": "FT"},
            "match_summary": match_facts.detail_summary(_detail())}))

    def test_new_and_previously_unsupported_rows_are_settled(self) -> None:
        store.upsert_observation(self.db, _obs("W1", "1X2", "home_win", "Resultado", "Molde FK"))
        store.upsert_observation(self.db, _obs("C1", "CORNERS_TOTAL", "over_10_5_corners", "Total de córners", "Más de 10,5"))
        store.upsert_observation(self.db, _obs("M1", "CORNERS_MOST", None, "Equipo con más córners", "Molde FK"))
        store.upsert_observation(self.db, _obs("H1", "GOALS_H1", "h1_under_3_5_goals", "Total de goles | 1ª parte", "Menos de 3,5"))
        store.upsert_observation(self.db, _obs("X1", "EXACT_SCORE", None, "Resultado exacto", "3-5"))
        # Histórico marcado NOT_SUPPORTED antes de P7.
        store.set_result(self.db, 10, "H1", result=None, settlement_status="NOT_SUPPORTED", settled_utc="old")
        out = paper_settlement.settle_paper_observations(self.db, now_utc="2026-12-02T00:00:00Z", outputs_root=self.root)
        self.assertEqual(out["resettled"], 1)
        rows = {r["selection_id"]: (r["result"], r["settlement_status"]) for r in store.fetch_rows(self.db)}
        self.assertEqual(rows["C1"], (1, "SETTLED"))
        self.assertEqual(rows["M1"], (1, "SETTLED"))
        self.assertEqual(rows["H1"], (0, "SETTLED"))
        self.assertEqual(rows["X1"], (None, "NOT_SUPPORTED"))
        # Idempotente: lo que sigue sin soporte no se reescribe.
        again = paper_settlement.settle_paper_observations(self.db, now_utc="2026-12-02T00:00:00Z", outputs_root=self.root)
        self.assertEqual((again["settled"], again["resettled"]), (0, 0))

    def test_pivot_on_corners_is_settled_with_facts(self) -> None:
        pivot = {"selection_id": "C1", "market_family": "CORNERS_TOTAL", "canonical_key": "over_10_5_corners",
                 "market_header_literal": "Total de córners", "selection_literal": "Más de 10,5", "odd_at_pivot": 2.0,
                 "reason": "r", "captured_at_utc": "2026-12-01T12:00:00Z"}
        llm_pivots.record_pivots(self.db, fixture_id=10, refresh_id="R1", kickoff_utc="2026-12-01T15:00:00Z",
                                 llm_decision="NO_BET", vetoed_selection_id=None, pivots=[pivot])
        no_facts = llm_pivots.settle_pivots(self.db, lambda fid: {"hg": 3, "ag": 5}, now_utc="2026-12-02T00:00:00Z")
        self.assertEqual(no_facts["not_supported"], 1)
        lookup = match_facts.FactsLookup(self.root, self.db, [10])
        done = llm_pivots.settle_pivots(self.db, lambda fid: {"hg": 3, "ag": 5}, now_utc="2026-12-02T00:00:00Z",
                                        facts_lookup=lookup)
        self.assertEqual(done["settled"], 1)
        row = llm_pivots.pivots(self.db)[0]
        self.assertEqual((row["result"], row["settlement_status"], row["profit_units"]), (1, "SETTLED", 1.0))


class BenchmarkTwoWayTests(unittest.TestCase):
    def test_result_and_goals_is_not_a_pair(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "o.sqlite"
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE observations (fixture_id INT, league_id INT, canonical_key TEXT, odd_open REAL, "
                             "p_model_raw REAL, p_model_eff REAL, result INT, kickoff_utc TEXT, market_family TEXT)")
                for key in ("result_and_goals_home_win_over_2_5", "result_and_goals_home_win_under_2_5"):
                    conn.execute("INSERT INTO observations VALUES (1, 39, ?, 4.0, 0.2, 0.2, 0, 't', 'RESULT_AND_GOALS')", (key,))
            self.assertEqual(mb.market_comparison(db, "RESULT_AND_GOALS")["n_pairs"], 0)


if __name__ == "__main__":
    unittest.main()
