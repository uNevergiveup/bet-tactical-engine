"""Goles de 2.ª parte y "1er equipo en marcar" (2026-12-07): contrato, modelo, catálogo y liquidación."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from bet_engine.markets import half_goal_markets as hgm
from bet_engine.markets.bwin_catalog import extract_bwin_catalog
from bet_engine.markets.bwin_evaluator import BwinMarketEvaluator
from bet_engine.markets.stats_settlement import MatchFacts, settle_any
from bet_engine.modeling import distributions
import test_hallazgo8_combined_markets as h8

HOME, AWAY = h8.HOME, h8.AWAY
TXT = "\n".join([
    "Event ID: 7897015", "Captura: 2026-11-25T16:00:00+01:00", "",
    "MERCADO: Total de goles | 2ª parte", "Más de 0,5 : 1.28", "Menos de 0,5 : 3.40", "Más de 1,5 : 2.30", "",
    "MERCADO: Resultado del partido | 2ª parte", f"{HOME} : 2.40", "X : 2.35", f"{AWAY} : 3.90", "",
    "MERCADO: Ambos equipos marcan | 2ª parte", "Sí : 3.75", "No : 1.23", "",
    f"MERCADO: {HOME} - Total de goles | 2ª parte", "Más de 0,5 : 1.70", "",
    "MERCADO: 1er equipo en marcar | 2ª parte", f"{HOME} : 2.10", "No hay gol : 3.40", f"{AWAY} : 3.00", "",
    "MERCADO: 1er equipo en marcar", f"{HOME} : 1.80", "No hay gol : 9.00", f"{AWAY} : 2.60",
])


class ContractTests(unittest.TestCase):
    def test_h2_keys_map_to_catalog_families(self) -> None:
        cases = {"h2_over_1_5_goals": "GOALS_H2", "h2_home_under_0_5_goals": "GOALS_TEAM_H2", "h2_draw": "1X2_H2",
                 "h2_double_chance_x2": "DOUBLE_CHANCE_H2", "h2_dnb_away": "DNB_H2", "h2_btts_no": "BTTS_H2",
                 "fts_h2_none": "FIRST_TO_SCORE_H2", "fts_ft_home": "FIRST_TO_SCORE"}
        for key, fam in cases.items():
            self.assertEqual(hgm.family_of(key), fam, key)
        self.assertIsNone(hgm.family_of("h2_over_4_5_corners"))
        self.assertIsNone(hgm.family_of("h2_over_1_0_goals"))  # solo líneas ,5
        _, win, push, _ = hgm.h2_market("h2_home_under_1_5_goals")
        self.assertTrue(win(1, 3) and not win(2, 0))
        self.assertIsNone(push)
        _, win, push, _ = hgm.h2_market("h2_dnb_home")
        self.assertTrue(win(1, 0) and push(1, 1))

    def test_first_to_score_is_a_partition_and_matches_no_goal(self) -> None:
        lh, la = 0.8, 0.6
        ps = [hgm.first_to_score_probability(p, lh, la) for p in ("home", "none", "away")]
        self.assertAlmostEqual(sum(ps), 1.0, places=9)
        self.assertAlmostEqual(ps[1], math.exp(-1.4), places=9)
        self.assertAlmostEqual(ps[0] / ps[2], lh / la, places=9)


class ModelTests(unittest.TestCase):
    def tearDown(self) -> None:
        distributions.COUNT_LEVEL_OVERRIDE = None

    def test_h2_lambdas_use_share_and_fall_back_to_subtraction(self) -> None:
        distributions.COUNT_LEVEL_OVERRIDE = {"goals_h2": {"home": 0.58, "away": 0.52, "leagues": {}}}
        lh, la, method = distributions.h2_goal_lambdas(1.5, 1.0, 0.6, 0.4)
        self.assertEqual(method, "FT_SHARE")
        self.assertAlmostEqual(lh, 0.87)
        self.assertAlmostEqual(la, 0.52)
        distributions.COUNT_LEVEL_OVERRIDE = {}
        self.assertEqual(distributions.h2_goal_lambdas(1.5, 1.0, 0.6, 0.98), (0.9, 0.05, "FT_MINUS_H1"))

    def test_catalog_to_evaluator(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bwin.txt"
            p.write_text(TXT, encoding="utf-8")
            cat = extract_bwin_catalog(p, event_id="7897015", home_name=HOME, away_name=AWAY)
        by_lit = {(e["market_header_literal"], e["selection_literal"]): e for e in cat["entries"]}
        fts = by_lit[("1er equipo en marcar | 2ª parte", "No hay gol")]
        self.assertEqual((fts["canonical_key"], fts["commercial_coverage"]), ("fts_h2_none", "OFFERED_AND_MODELED"))
        self.assertEqual(by_lit[("1er equipo en marcar", HOME)]["canonical_key"], "fts_ft_home")
        self.assertEqual(by_lit[("Resultado del partido | 2ª parte", "X")]["commercial_coverage"], "OFFERED_AND_MODELED")
        setup = h8.TestMultigoalAndResultGoalsEvaluator()
        setup.setUp()
        odds = {e["canonical_key"]: float(e["odd"]) for e in cat["entries"] if e.get("canonical_key")}
        out = {o.selection_key: o for o in BwinMarketEvaluator.evaluate_standard_markets(setup.bundle, setup.model,
                                                                                           odds_map=odds)}
        self.assertEqual(out["h2_over_1_5_goals"].market_family, "GOALS_H2")
        self.assertAlmostEqual(out["fts_h2_none"].p_model, 1 - out["h2_over_0_5_goals"].p_model, delta=0.002)
        self.assertAlmostEqual(sum(out[k].p_model for k in ("h2_home_win", "h2_draw", "h2_away_win")), 1.0, delta=0.002)
        for k in ("h2_btts_yes", "fts_ft_home", "h2_home_over_0_5_goals"):
            self.assertLessEqual(out[k].p_low, out[k].p_model)
            self.assertGreaterEqual(out[k].p_high, out[k].p_model)


class SettlementTests(unittest.TestCase):
    def test_h2_from_final_minus_halftime(self) -> None:
        facts = MatchFacts(hg=2, ag=1, status="FT", ht=(1, 1))
        self.assertIs(settle_any("GOALS_H2", "h2_over_0_5_goals", hg=2, ag=1, facts=facts), True)
        self.assertIs(settle_any("1X2_H2", "h2_home_win", hg=2, ag=1, facts=facts), True)
        self.assertEqual(settle_any("DNB_H2", "h2_dnb_away", hg=1, ag=1, facts=MatchFacts(hg=1, ag=1, ht=(1, 1))),
                         "PUSH")

    def test_first_to_score_from_timeline(self) -> None:
        goals = (("away", 45, 2), ("home", 50, None), ("home", 88, None))
        facts = MatchFacts(hg=2, ag=1, status="FT", ht=(0, 1), goals=goals)
        self.assertIs(settle_any("FIRST_TO_SCORE", "fts_ft_away", hg=2, ag=1, facts=facts), True)
        self.assertIs(settle_any("FIRST_TO_SCORE_H1", "fts_h1_away", hg=2, ag=1, facts=facts), True)  # 45+2 es 1.ª
        self.assertIs(settle_any("FIRST_TO_SCORE_H2", "fts_h2_home", hg=2, ag=1, facts=facts), True)
        self.assertIs(settle_any("FIRST_TO_SCORE_H2", "fts_h2_none", hg=2, ag=1, facts=facts), False)
        self.assertEqual(settle_any("FIRST_TO_SCORE", "fts_ft_home", hg=2, ag=1,
                                    facts=MatchFacts(hg=2, ag=1, status="FT")), "NOT_SUPPORTED")  # sin cronología


if __name__ == "__main__":
    unittest.main()


class ClassificationFixesTests(unittest.TestCase):
    """2026-12-07: va por delante, gana sin recibir goles por mitad, portería a cero, rangos de córners a 90'."""

    def test_lead_any_time_model_and_settlement(self) -> None:
        p_home = hgm.lead_probability("home", [(0.6, 0.5), (0.8, 0.6)])
        p_away = hgm.lead_probability("away", [(0.6, 0.5), (0.8, 0.6)])
        self.assertAlmostEqual(p_home, 0.5806, places=3)  # simulación de 200.000 partidos: 0,5798
        self.assertGreater(p_home + p_away, 1 - math.exp(-2.5))  # ambos pueden ir por delante
        goals = (("away", 10, None), ("home", 30, None), ("home", 70, None))
        facts = MatchFacts(hg=2, ag=1, status="FT", ht=(1, 1), goals=goals)
        self.assertIs(settle_any("LEADS_AT_ANY_TIME", "lead_any_away_yes", hg=2, ag=1, facts=facts), True)
        self.assertIs(settle_any("LEADS_AT_ANY_TIME", "lead_any_home_no", hg=2, ag=1, facts=facts), False)

    def test_goal_derived_half_win_to_nil_and_clean_sheet(self) -> None:
        from bet_engine.markets import goal_derived as gd

        side = {"sevilla": "home", "malaga cf": "away"}.get
        self.assertEqual(gd.classify("Sevilla gana a cero | 2ª parte", "Sí", lambda t: side(gd._norm(t))),
                         ("WIN_TO_NIL_HALF", "gd_half_win_to_nil_h2_h_yes"))
        self.assertEqual(gd.classify("Málaga CF mantiene la portería a cero", "No", lambda t: side(gd._norm(t))),
                         ("CLEAN_SHEET", "gd_clean_sheet_a_no"))
        self.assertIs(gd.outcome("gd_half_win_to_nil_h2_h_yes", 2, 1, 0, 1), True)
        self.assertEqual(gd.outcome("gd_half_win_to_nil_h1_h_yes", 2, 1), "NOT_SUPPORTED")  # sin descanso
        self.assertIs(gd.outcome("gd_clean_sheet_a_no", 0, 2), False)

    def test_full_time_corner_ranges(self) -> None:
        from bet_engine.markets import half_stats_markets as hs

        side = {"sevilla": "home", "malaga cf": "away"}.get
        self.assertEqual(hs.classify("Número de córners (0-13 o más)", "10-12", side), ("CORNERS_RANGE", "hs_c_range_ft_10_12"))
        self.assertEqual(hs.classify("Málaga CF - Número de córners (0-7 o más)", "7 o más", side),
                         ("CORNERS_RANGE_TEAM", "hs_c_trange_a_7_plus"))
        inp = hs.HalfInputs((0.0,) * 5 + (1.0,), (0.0,) * 4 + (1.0,), 0.5, 0.5)  # 5 y 4 córners
        self.assertEqual(hs.probability("hs_c_range_ft_0_9", inp, None), (1.0, 0.0))
        self.assertEqual(hs.probability("hs_c_odd_even_ft_odd", inp, None), (1.0, 0.0))
        self.assertEqual(hs.probability("hs_c_trange_h_4_6", inp, None), (1.0, 0.0))
        self.assertTrue(hs.is_complete_group(["hs_c_trange_a_0_3", "hs_c_trange_a_4_6", "hs_c_trange_a_7_plus"]))
        facts = MatchFacts(hg=1, ag=0, status="FT", corners=(8, 5))
        self.assertIs(settle_any("CORNERS_RANGE", "hs_c_range_ft_13_plus", hg=1, ag=0, facts=facts), True)
        self.assertIs(settle_any("CORNERS_RANGE_TEAM", "hs_c_trange_h_7_plus", hg=1, ag=0, facts=facts), True)
