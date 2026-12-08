"""P8 fase 2: mercados por minutos y desarrollo (clasificación, liquidación con la línea de goles,
modelo por tramos, margen, catálogo, evaluador y medida)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from math import exp
from pathlib import Path

import test_hallazgo8_combined_markets as h8
from bet_engine.ledger.match_facts import goal_timeline
from bet_engine.markets import goal_derived as gd
from bet_engine.markets import minute_derived as md
from bet_engine.markets.bwin_catalog import extract_bwin_catalog
from bet_engine.markets.bwin_evaluator import BwinMarketEvaluator
from bet_engine.markets.market_benchmark import market_comparison_partition
from bet_engine.markets.staking_and_policy import compute_market_devig_map
from bet_engine.markets.stats_settlement import MatchFacts, settle_any

HOME, AWAY = h8.HOME, h8.AWAY
SIDES = {"sevilla": "home", "malaga cf": "away"}


def side_of(text: str):
    return SIDES.get(gd._norm(text))


class ClassifyTests(unittest.TestCase):
    CASES = [
        ("Total de goles entre el 00:00 y el 15:00", "Más de 0,5", "GOALS_WINDOW", "md_win_total_0_15_over_0_5"),
        ("Total de goles entre el 30:01 y el descanso", "Menos de 1,5", "GOALS_WINDOW", "md_win_total_30_ht_under_1_5"),
        ("Sevilla - Total de goles entre el 15:01 y el 30:00", "Más de 0,5", "GOALS_WINDOW_TEAM",
         "md_win_team_h_15_30_over_0_5"),
        ("Equipo que marca más goles entre el min. 00:00 y el 15:00", "X", "WINDOW_MOST_GOALS", "md_win_most_0_15_d"),
        ("Más goles - Entre el 30:01 y el descanso", "Mismo número de goles", "WINDOW_MOST_GOALS", "md_win_most_30_ht_d"),
        ("Más goles - Entre el 15:01 y el 30:00", "Málaga CF", "WINDOW_MOST_GOALS", "md_win_most_15_30_a"),
        ("Resultado al min. 75:00", "Sevilla", "RESULT_AT_MINUTE", "md_res_at_75_h"),
        ("Desarrollo del partido", "Va ganando y empata el partido", "MATCH_FLOW", "md_flow_draw"),
        ("Empieza perdiendo y gana", "Ninguno", "COMEBACK_WIN", "md_comeback_none"),
        ("Empieza perdiendo y gana", "Málaga CF", "COMEBACK_WIN", "md_comeback_a"),
        ("Cualquier equipo gana tras haber ido perdiendo", "Sí", "ANY_COMEBACK", "md_any_comeback_yes"),
    ]

    def test_contracts(self) -> None:
        for header, sel, family, key in self.CASES:
            with self.subTest(header=header, sel=sel):
                self.assertEqual(md.classify(header, sel, side_of), (family, key))

    def test_fails_closed(self) -> None:
        for header, sel in [("Total de córners entre el 00:00 y el 15:00", "Más de 1,5"),
                            ("Resultado al min. 22:00", "X"), ("Total de goles entre el 00:30 y el 15:00", "Más de 0,5"),
                            ("Betis - Total de goles entre el 00:00 y el 15:00", "Más de 0,5"),
                            ("Empieza perdiendo y gana", "X"), ("Desarrollo del partido", "Otro")]:
            with self.subTest(header=header, sel=sel):
                self.assertIsNone(md.classify(header, sel, side_of))

    def test_two_plus_goals_in_half_is_goal_derived(self) -> None:
        self.assertEqual(gd.classify("2 o más goles se marcan en la 2ª parte", "No", side_of),
                         ("MULTIGOAL_MATCH", "gd_multigoal_h2_2_plus_no"))


class OutcomeTests(unittest.TestCase):
    def test_windows_and_boundaries(self) -> None:
        self.assertIs(md.outcome("md_win_total_0_15_over_0_5", [("home", 15, None)], 1, 0), True)
        # Minuto 16 = reloj 15:00–15:59: puede ser el 15:00 (dentro) o después (fuera).
        self.assertEqual(md.outcome("md_win_total_0_15_over_0_5", [("home", 16, None)], 1, 0), md.NOT_SUPPORTED)
        self.assertIs(md.outcome("md_win_total_0_15_over_0_5", [("home", 17, None)], 1, 0), False)
        # El descuento de la 1.ª parte cuenta hasta el descanso y antes del 60:00.
        self.assertIs(md.outcome("md_win_team_a_30_ht_over_0_5", [("away", 45, 3)], 0, 1), True)
        self.assertIs(md.outcome("md_res_at_60_a", [("away", 45, 3), ("home", 70, None)], 1, 1), True)
        self.assertIs(md.outcome("md_res_at_15_d", [("away", 45, 3)], 0, 1), True)
        self.assertIs(md.outcome("md_win_most_15_30_d", [("home", 20, None), ("away", 29, None)], 1, 1), True)

    def test_flow_and_comebacks(self) -> None:
        g = [("home", 21, None), ("away", 35, None), ("away", 45, None), ("home", 54, None), ("home", 60, None)]
        self.assertIs(md.outcome("md_flow_win", g, 3, 2), True)
        self.assertIs(md.outcome("md_any_comeback_yes", g, 3, 2), True)
        # Marcó primero, fue por detrás y ganó: las dos lecturas de "empieza perdiendo" difieren.
        self.assertEqual(md.outcome("md_comeback_h", g, 3, 2), md.NOT_SUPPORTED)
        g2 = [("away", 10, None), ("home", 50, None), ("home", 80, None)]
        self.assertIs(md.outcome("md_comeback_h", g2, 2, 1), True)
        self.assertIs(md.outcome("md_comeback_none", g2, 2, 1), False)
        self.assertIs(md.outcome("md_flow_lose", g2, 2, 1), True)
        self.assertIs(md.outcome("md_flow_none", [], 0, 0), True)
        # Dos goles de equipos distintos en el mismo minuto: no se sabe quién marcó primero.
        self.assertEqual(md.outcome("md_flow_win", [("home", 30, None), ("away", 30, None), ("home", 70, None)], 2, 1),
                         md.NOT_SUPPORTED)

    def test_fails_closed_on_bad_data(self) -> None:
        self.assertEqual(md.outcome("md_flow_win", [("home", 10, None)], 2, 0), md.NOT_SUPPORTED)
        self.assertEqual(md.outcome("md_flow_win", [("home", 10, None)], 1, 0, status="AET"), md.NOT_SUPPORTED)
        self.assertEqual(md.outcome("md_flow_win", None, 1, 0), md.NOT_SUPPORTED)

    def test_settle_any_with_facts(self) -> None:
        facts = MatchFacts(hg=1, ag=0, status="FT", ht=(0, 0), goals=(("home", 70, None),))
        self.assertIs(settle_any("RESULT_AT_MINUTE", "md_res_at_60_d", hg=1, ag=0, facts=facts), True)
        self.assertEqual(settle_any("RESULT_AT_MINUTE", "md_res_at_60_d", hg=1, ag=0), md.NOT_SUPPORTED)
        self.assertEqual(settle_any("MATCH_FLOW", "md_res_at_60_d", hg=1, ag=0, facts=facts), md.NOT_SUPPORTED)

    def test_goal_timeline_from_api(self) -> None:
        fx = {"teams": {"home": {"id": 1}, "away": {"id": 2}}, "score": {"fulltime": {"home": 1, "away": 1}},
              "events": [{"type": "Goal", "detail": "Normal Goal", "team": {"id": 1}, "time": {"elapsed": 12}},
                         {"type": "Goal", "detail": "Missed Penalty", "team": {"id": 2}, "time": {"elapsed": 30}},
                         {"type": "Goal", "detail": "Own Goal", "team": {"id": 2}, "time": {"elapsed": 90, "extra": 4}},
                         {"type": "Goal", "detail": "Normal Goal", "team": {"id": 2}, "time": {"elapsed": 105}}]}
        self.assertEqual(goal_timeline(fx), [["home", 12, None, False], ["away", 90, 4, True]])
        fx["score"]["fulltime"] = {"home": 2, "away": 1}
        self.assertIsNone(goal_timeline(fx))


class ModelTests(unittest.TestCase):
    RATES = md.bin_rates(0.6, 0.5, 0.8, 0.65)

    def test_groups_sum_to_one(self) -> None:
        for group in (["md_flow_none", "md_flow_win", "md_flow_draw", "md_flow_lose"],
                      ["md_comeback_h", "md_comeback_a", "md_comeback_none"],
                      ["md_any_comeback_yes", "md_any_comeback_no"],
                      ["md_res_at_75_h", "md_res_at_75_d", "md_res_at_75_a"],
                      ["md_win_most_30_ht_h", "md_win_most_30_ht_d", "md_win_most_30_ht_a"],
                      ["md_win_total_15_30_over_1_5", "md_win_total_15_30_under_1_5"]):
            with self.subTest(group=group[0]):
                self.assertAlmostEqual(sum(md.probability(k, self.RATES) for k in group), 1.0, places=4)

    def test_closed_forms(self) -> None:
        self.assertAlmostEqual(md.probability("md_flow_none", self.RATES), exp(-2.55), places=4)
        self.assertAlmostEqual(md.probability("md_win_total_0_15_over_0_5", self.RATES),
                               1 - exp(-1.1 * md.SHARES_H1[0]), places=6)
        # Quien marca primero gana en torno a 2 de cada 3 partidos con gol.
        ratio = md.probability("md_flow_win", self.RATES) / (1 - md.probability("md_flow_none", self.RATES))
        self.assertTrue(0.6 < ratio < 0.75)


class IntegrationTests(unittest.TestCase):
    BLOCKS = [("Desarrollo del partido", ["No hay gol : 11", "Va ganando y gana el partido : 1.5",
                                          "Va ganando y empata el partido : 5", "Va ganando y pierde el partido : 9"]),
              ("Resultado al min. 60:00", [f"{HOME} : 2.9", "X : 2.1", f"{AWAY} : 3.9"]),
              (f"{HOME} - Total de goles entre el 15:01 y el 30:00", ["Más de 0,5 : 2.6", "Menos de 0,5 : 1.45"]),
              ("Total de córners entre el 00:00 y el 15:00", ["Más de 1,5 : 2.0"])]

    def test_catalog_devig_and_evaluator(self) -> None:
        body = "Event ID: 1\nCaptura: 2026-11-25T16:00:00+01:00\n\n" + "\n".join(
            f"MERCADO: {h}\n" + "\n".join(s) + "\n" for h, s in self.BLOCKS)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "b.txt"
            p.write_text(body, encoding="utf-8")
            cat = extract_bwin_catalog(p, event_id="1", home_name=HOME, away_name=AWAY)
        by = {(e["market_header_literal"], e["selection_literal"]): e for e in cat["entries"]}
        e = by[(f"{HOME} - Total de goles entre el 15:01 y el 30:00", "Más de 0,5")]
        self.assertEqual((e["canonical_key"], e["commercial_coverage"], e["temporal_scope"]),
                         ("md_win_team_h_15_30_over_0_5", "OFFERED_AND_MODELED", "FT"))
        self.assertIsNone(by[("Total de córners entre el 00:00 y el 15:00", "Más de 1,5")]["canonical_key"])
        odds = {e["canonical_key"]: float(e["odd"]) for e in cat["entries"] if e["canonical_key"]}
        dv = compute_market_devig_map(odds)
        self.assertEqual(dv["md_flow_win"]["market_way"], 4)
        self.assertAlmostEqual(sum(dv[k]["p_market_fair"] for k in odds if k.startswith("md_res_at")), 1.0, places=3)
        setup = h8.TestMultigoalAndResultGoalsEvaluator()
        setup.setUp()
        out = {o.selection_key: o for o in BwinMarketEvaluator.evaluate_standard_markets(setup.bundle, setup.model,
                                                                                           odds_map=odds)}
        flow = [out[k].p_model for k in ("md_flow_none", "md_flow_win", "md_flow_draw", "md_flow_lose")]
        self.assertAlmostEqual(sum(flow), 1.0, delta=0.002)
        self.assertEqual(out["md_res_at_60_d"].settlement_rule, "GOAL_TIMELINE_DERIVED")
        self.assertLessEqual(out["md_res_at_60_h"].p_low, out["md_res_at_60_h"].p_model)

    def test_partition_benchmark_for_minute_family(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "o.sqlite"
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE observations (fixture_id INT, market_header_literal TEXT, canonical_key TEXT, "
                             "odd_open REAL, p_model_raw REAL, p_model_eff REAL, result INT, kickoff_utc TEXT, "
                             "market_family TEXT)")
                for fid in range(3):
                    for key, odd, p, y in (("md_res_at_60_h", 2.9, 0.3, 0), ("md_res_at_60_d", 2.1, 0.5, 1),
                                           ("md_res_at_60_a", 3.9, 0.2, 0)):
                        conn.execute("INSERT INTO observations VALUES (?, 'Resultado al min. 60:00', ?, ?, ?, ?, ?, 't', "
                                     "'RESULT_AT_MINUTE')", (fid, key, odd, p, p, y))
            block = market_comparison_partition(db, "RESULT_AT_MINUTE")
        self.assertEqual(block["n_pairs"], 3)
        self.assertGreater(block["gain_eff"], 0)


if __name__ == "__main__":
    unittest.main()
