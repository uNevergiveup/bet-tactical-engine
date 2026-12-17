"""Hándicap europeo 1X2 completo (2026-12-08, decisión del usuario: modelar también el empate de
hándicap y el hándicap de la 1.ª parte): catálogo → contrato → evaluador → devig → liquidación."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import test_hallazgo8_combined_markets as h8
from bet_engine.markets.bwin_catalog import extract_bwin_catalog
from bet_engine.markets.bwin_evaluator import BwinMarketEvaluator
from bet_engine.markets.goal_grid_settlement import NOT_SUPPORTED, settle_goal_grid_selection
from bet_engine.markets.market_equivalence import canonicalize_selection_key
from bet_engine.markets.staking_and_policy import compute_market_devig_map
from bet_engine.markets.stats_settlement import MatchFacts, settle_any

HOME, AWAY = h8.HOME, h8.AWAY


class EuropeanHandicapTests(unittest.TestCase):
    BLOCKS = [
        ("Hándicap 1X2 (-1) - Tiempo reglamentario",
         [f"{HOME} -1 : 3.1", f"Hándicap empate - {HOME} (-1) : 3.6", f"{AWAY} 1 : 2.0"]),
        ("Hándicap 1X2 (2) - Tiempo reglamentario",
         [f"{HOME} 2 : 1.08", f"Hándicap empate - {HOME} (2) : 9.0", f"{AWAY} -2 : 21"]),
        ("Hándicap 1X2 (-1) - 1ª parte",
         [f"{HOME} -1 : 6.5", f"Hándicap empate - {HOME} (-1) : 4.2", f"{AWAY} 1 : 1.3"]),
    ]

    def _catalog(self):
        body = "Event ID: 1\nCaptura: 2026-11-25T16:00:00+01:00\n\n" + "\n".join(
            f"MERCADO: {h}\n" + "\n".join(s) + "\n" for h, s in self.BLOCKS)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "b.txt"
            p.write_text(body, encoding="utf-8")
            return extract_bwin_catalog(p, event_id="1", home_name=HOME, away_name=AWAY)

    def test_catalog_maps_all_three_legs_ft_and_h1(self) -> None:
        cat = self._catalog()
        got = {(e["market_family"], e["canonical_key"], e["commercial_coverage"]) for e in cat["entries"]}
        for key in ("eh_m1_home", "eh_m1_draw", "eh_m1_away", "eh_p2_home", "eh_p2_draw", "eh_p2_away"):
            self.assertIn(("EUROPEAN_HANDICAP_1X2", key, "OFFERED_AND_MODELED"), got)
        for key in ("h1_eh_m1_home", "h1_eh_m1_draw", "h1_eh_m1_away"):
            self.assertIn(("EUROPEAN_HANDICAP_1X2_H1", key, "OFFERED_AND_MODELED"), got)
        self.assertEqual(canonicalize_selection_key("h1_eh_m1_draw").period, "H1")
        self.assertEqual(canonicalize_selection_key("eh_p2_draw").predicate, "H+(2)==A")

    def test_evaluator_partition_and_devig(self) -> None:
        cat = self._catalog()
        odds = {e["canonical_key"]: float(e["odd"]) for e in cat["entries"] if e["canonical_key"]}
        dv = compute_market_devig_map(odds)
        for pref in ("", "h1_"):
            fair = [dv[f"{pref}eh_m1_{s}"]["p_market_fair"] for s in ("home", "draw", "away")]
            self.assertAlmostEqual(sum(fair), 1.0, places=3)
            self.assertEqual(dv[f"{pref}eh_m1_draw"]["market_way"], 3)
        setup = h8.TestMultigoalAndResultGoalsEvaluator()
        setup.setUp()
        out = {o.selection_key: o for o in BwinMarketEvaluator.evaluate_standard_markets(
            setup.bundle, setup.model, odds_map=odds)}
        for pref in ("", "h1_"):
            legs = [out[f"{pref}eh_m1_{s}"].p_model for s in ("home", "draw", "away")]
            self.assertTrue(all(p is not None for p in legs), pref)
            self.assertAlmostEqual(sum(legs), 1.0, delta=0.003)
        # Local -1 gana ⇔ local gana por 2+; empate de hándicap ⇔ local gana por exactamente 1.
        self.assertLess(out["eh_m1_home"].p_model, out["eh_p2_home"].p_model)
        self.assertEqual(out["eh_m1_draw"].settlement_rule, "THREE_WAY_EUROPEAN_HANDICAP")

    def test_power_devig_matches_handicap_1_2(self) -> None:
        # Lokomotiva–Dinamo (YoSports, 2026-12-14): margen del 25 % en el hándicap europeo. El reparto
        # proporcional daba «Dinamo −1» 47,8 % frente al 51,8 % del mismo suceso en el hándicap 1-2 (−1,5).
        dv = compute_market_devig_map({"eh_p1_home": 2.9, "eh_p1_draw": 3.2, "eh_p1_away": 1.66,
                                       "eh_p3_home": 1.28, "eh_p3_draw": 4.2, "eh_p3_away": 4.4})
        self.assertAlmostEqual(dv["eh_p1_away"]["p_market_fair"], 0.521, delta=0.002)
        self.assertAlmostEqual(dv["eh_p3_home"]["p_market_fair"], 0.718, delta=0.002)
        for tag in ("p1", "p3"):
            legs = [dv[f"eh_{tag}_{s}"] for s in ("home", "draw", "away")]
            self.assertAlmostEqual(sum(x["p_market_fair"] for x in legs), 1.0, places=3)
            self.assertEqual({x["devig_method"] for x in legs}, {"power"})
        # El lado corto nunca pasa de su probabilidad con margen; el resto de mercados sigue proporcional.
        self.assertLess(dv["eh_p3_home"]["p_market_fair"], 1 / 1.28)
        one_x_two = compute_market_devig_map({"home_win": 1.24, "draw": 5.1, "away_win": 8.0})
        self.assertEqual(one_x_two["home_win"]["devig_method"], "proportional")

    def test_settlement_ft(self) -> None:
        # Local -1: 2-0 gana local, 1-0 empate de hándicap, 1-1 gana visitante +1.
        self.assertTrue(settle_goal_grid_selection("EUROPEAN_HANDICAP_1X2", "eh_m1_home", hg=2, ag=0))
        self.assertFalse(settle_goal_grid_selection("EUROPEAN_HANDICAP_1X2", "eh_m1_home", hg=1, ag=0))
        self.assertTrue(settle_goal_grid_selection("EUROPEAN_HANDICAP_1X2", "eh_m1_draw", hg=1, ag=0))
        self.assertTrue(settle_goal_grid_selection("EUROPEAN_HANDICAP_1X2", "eh_m1_away", hg=1, ag=1))
        # Local +2: 0-2 empate de hándicap, 0-3 gana visitante -2.
        self.assertTrue(settle_goal_grid_selection("EUROPEAN_HANDICAP_1X2", "eh_p2_draw", hg=0, ag=2))
        self.assertTrue(settle_goal_grid_selection("EUROPEAN_HANDICAP_1X2", "eh_p2_away", hg=0, ag=3))
        self.assertFalse(settle_goal_grid_selection("EUROPEAN_HANDICAP_1X2", "eh_p2_away", hg=0, ag=2))
        self.assertEqual(settle_goal_grid_selection("EUROPEAN_HANDICAP_1X2", "eh_m4_home", hg=5, ag=0), NOT_SUPPORTED)
        # Hándicap 1-2 en semilínea.
        self.assertTrue(settle_goal_grid_selection("HANDICAP_1_2", "ah_home_m0_5", hg=1, ag=0))
        self.assertFalse(settle_goal_grid_selection("HANDICAP_1_2", "ah_home_m1_5", hg=1, ag=0))
        self.assertTrue(settle_goal_grid_selection("HANDICAP_1_2", "ah_away_p0_5", hg=1, ag=1))

    def test_settlement_h1_uses_half_time_score(self) -> None:
        facts = MatchFacts(hg=3, ag=1, status="FT", ht=(1, 0))
        self.assertTrue(settle_any("EUROPEAN_HANDICAP_1X2_H1", "h1_eh_m1_draw", hg=3, ag=1, facts=facts))
        self.assertFalse(settle_any("EUROPEAN_HANDICAP_1X2_H1", "h1_eh_m1_home", hg=3, ag=1, facts=facts))
        self.assertEqual(settle_any("EUROPEAN_HANDICAP_1X2_H1", "h1_eh_m1_home", hg=3, ag=1, facts=None), NOT_SUPPORTED)


if __name__ == "__main__":
    unittest.main()
