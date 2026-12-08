"""Familias nuevas del 2026-12-08: entradas y fuera de juego de jugador, paradas del portero por equipo,
"<Equipo> gana y ambos equipos marcan" y alias de Bwin tomados del 1X2."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import test_hallazgo8_combined_markets as h8
from bet_engine.context.hour_batch_players import stat_value
from bet_engine.markets import goal_derived as gd
from bet_engine.markets import player_settlement as ps
from bet_engine.markets.bwin_catalog import extract_bwin_catalog
from bet_engine.markets.bwin_evaluator import BwinMarketEvaluator
from bet_engine.markets.stats_settlement import NOT_SUPPORTED, MatchFacts, settle_any

HOME, AWAY = h8.HOME, h8.AWAY


def _catalog(blocks, home=HOME, away=AWAY):
    body = "Event ID: 1\nCaptura: 2026-11-25T16:00:00+01:00\n\n" + "\n".join(
        f"MERCADO: {h}\n" + "\n".join(s) + "\n" for h, s in blocks)
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "b.txt"
        p.write_text(body, encoding="utf-8")
        return extract_bwin_catalog(p, event_id="1", home_name=home, away_name=away)


class NewFamiliesTests(unittest.TestCase):
    def test_catalog_props_saves_and_win_btts(self) -> None:
        cat = _catalog([
            ("Jugador - Total de entradas (2+)", ["Vetle Auklend : 1.11"]),
            ("Jugador - Fuera de juego (1+)", ["Peter Christiansen : 1.90"]),
            (f"{HOME}: Paradas del portero", ["3+ paradas : 1.42", "4+ paradas : 2.00"]),
            (f"{AWAY} gana y ambos equipos marcan", ["Sí : 6.5", "No : 1.08"]),
        ])
        by = {(e["market_header_literal"], e["selection_literal"]): e for e in cat["entries"]}
        self.assertEqual(by[("Jugador - Total de entradas (2+)", "Vetle Auklend")]["market_family"], "PLAYER_TACKLES")
        self.assertTrue(by[("Jugador - Total de entradas (2+)", "Vetle Auklend")]["canonical_key"]
                        .startswith("player_player_tackles_2_plus_"))
        self.assertEqual(by[("Jugador - Fuera de juego (1+)", "Peter Christiansen")]["market_family"], "PLAYER_OFFSIDES")
        sv = by[(f"{HOME}: Paradas del portero", "4+ paradas")]
        self.assertEqual((sv["market_family"], sv["canonical_key"]), ("SAVES_TEAM", "home_saves_4_plus"))
        wb = by[(f"{AWAY} gana y ambos equipos marcan", "No")]
        self.assertEqual((wb["market_family"], wb["canonical_key"]), ("WIN_AND_BTTS", "gd_win_btts_a_no"))

    def test_win_and_btts_partition_and_outcome(self) -> None:
        self.assertEqual(gd.partition_groups(["gd_win_btts_h_yes", "gd_win_btts_h_no"]),
                         [("gd_win_btts_h_no", "gd_win_btts_h_yes")])
        self.assertTrue(gd.outcome("gd_win_btts_h_yes", 2, 1))
        self.assertFalse(gd.outcome("gd_win_btts_h_yes", 1, 0))
        self.assertTrue(gd.outcome("gd_win_btts_h_no", 1, 1))

    def test_team_alias_from_bwin_1x2(self) -> None:
        cat = _catalog([
            ("Resultado del partido | Tiempo reglamentario", ["Ceramica Cleopatra : 1.98", "X : 2.95",
                                                               "Al Mokawloon Al Arab : 3.6"]),
            ("Al Mokawloon Al Arab no cuenta", ["Ceramica Cleopatra : 1.4", "X : 2.8"]),
        ], home="Ceramica Cleopatra", away="El Mokawloon")
        keys = {e["selection_literal"]: e["canonical_key"] for e in cat["entries"]
                if e["market_header_literal"].startswith("Resultado")}
        self.assertEqual(keys["Al Mokawloon Al Arab"], "away_win")
        excl = [e["canonical_key"] for e in cat["entries"] if e["market_header_literal"].endswith("no cuenta")]
        self.assertEqual(sorted(excl), ["gd_excl_a_d", "gd_excl_a_h"])

    def test_saves_model_and_settlement(self) -> None:
        setup = h8.TestMultigoalAndResultGoalsEvaluator()
        setup.setUp()
        odds = {"home_saves_3_plus": 1.42, "home_saves_6_plus": 5.0}
        out = {o.selection_key: o for o in BwinMarketEvaluator.evaluate_standard_markets(
            setup.bundle, setup.model, odds_map=odds)}
        if "ON_TARGET" in setup.model.families:
            self.assertGreater(out["home_saves_3_plus"].p_model, out["home_saves_6_plus"].p_model)
        facts = MatchFacts(hg=1, ag=2, status="FT", saves=(4, 2))
        self.assertTrue(settle_any("SAVES_TEAM", "home_saves_4_plus", hg=1, ag=2, facts=facts))
        self.assertFalse(settle_any("SAVES_TEAM", "away_saves_3_plus", hg=1, ag=2, facts=facts))
        self.assertEqual(settle_any("SAVES_TEAM", "home_saves_4_plus", hg=1, ag=2,
                                    facts=MatchFacts(hg=1, ag=2, status="AET", saves=(4, 2))), NOT_SUPPORTED)

    def test_offsides_loose_field_and_player_settlement(self) -> None:
        self.assertEqual(stat_value({"offsides": None}, "offsides", None), 0)
        self.assertEqual(stat_value({"offsides": 2}, "offsides", None), 2)
        self.assertIsNone(stat_value({}, "offsides", None))
        summary = {"starters": [[10, "P. Christiansen"]], "subs": [], "goals": [], "cards": [],
                   "stats": {"10": {"offsides": 1, "tackles": 3}}}  # tackles = entradas + intercepciones
        self.assertTrue(ps.settle("PLAYER_OFFSIDES", "player_player_offsides_1_plus_peter_christiansen",
                                  "Peter Christiansen", summary))
        self.assertFalse(ps.settle("PLAYER_TACKLES", "player_player_tackles_4_plus_peter_christiansen",
                                   "Peter Christiansen", summary))


if __name__ == "__main__":
    unittest.main()
