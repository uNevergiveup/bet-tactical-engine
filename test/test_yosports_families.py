"""Familias de los mercados de Yo Sports (decisión del usuario, 2026-12-09): tarjetas (roja = 2),
hándicap 1X2 de córners y tarjetas, "Más tarjetas" por mitad, total asiático, tramos 0–5' / 0–15',
"<Equipo> gana al menos una parte" Sí/No, "Equipo con más tiros a puerta", paradas del partido,
goleador en la 1.ª parte y duelos de jugadores."""

from __future__ import annotations

import unittest

import test_hallazgo8_combined_markets as h8
from test_new_prop_families import _catalog
from bet_engine.context import hour_batch_players as hbp
from bet_engine.markets import goal_derived as gd
from bet_engine.markets import half_stats_markets as hs
from bet_engine.markets import minute_derived as md
from bet_engine.markets import player_settlement as ps
from bet_engine.markets.bwin_evaluator import BwinMarketEvaluator
from bet_engine.markets.staking_and_policy import (
    compute_market_devig_map, evaluate_player_prop_quant, pair_probability,
)
from bet_engine.markets.stats_settlement import NOT_SUPPORTED, PUSH, MatchFacts, settle_any
from prematch_hour_batch import _is_modelable_unverified

HOME, AWAY = h8.HOME, h8.AWAY


def _side_of(text: str) -> str | None:
    return {"getafe": "home", "fc iberia 1999": "away"}.get(text.strip().lower())


class CatalogTests(unittest.TestCase):
    def test_catalog_families_and_keys(self) -> None:
        cat = _catalog([
            ("Total de goles asiático | Tiempo reglamentario", ["Más de 2,25 : 1.9", "Menos de 2,25 : 1.9"]),
            ("Total de goles asiático | 1ª parte", ["Más de 1 : 2.4", "Menos de 1 : 1.55"]),
            (f"{HOME} gana al menos una parte", ["Sí : 1.6", "No : 2.2"]),
            ("Hándicap de córners 1X2 (-2)", [f"{HOME} -2 : 2.1", "Hándicap empate : 8.0", f"{AWAY} 2 : 1.8"]),
            ("Hándicap de tarjetas 1X2 (1)", [f"{HOME} 1 : 1.5", "Hándicap empate : 4.3", f"{AWAY} -1 : 3.9"]),
            ("Más tarjetas | 1ª parte", [f"{HOME} : 2.6", "X : 2.4", f"{AWAY} : 2.9"]),
            ("Total de tarjetas | Tiempo reglamentario", ["Más de 4,5 : 2.0", "Menos de 4,5 : 1.7"]),
            (f"{AWAY} - Total de tarjetas | Tiempo reglamentario", ["Más de 1,5 : 1.5"]),
            ("Equipo con más tiros a puerta", [f"{HOME} : 2.1", "X : 5.8", f"{AWAY} : 2.0"]),
            ("Paradas del portero del partido", ["6+ paradas : 1.8"]),
            ("Total de goles entre el 00:00 y el 05:00", ["Más de 0,5 : 8.0"]),
            ("Goleadores | Marca en la 1ª parte", ["Juan Pérez : 6.5"]),
            ("Duelo de jugadores: Juan Pérez vs Luis Gómez - Más tiros a puerta",
             ["Juan Pérez : 2.6", "Mismo número : 3.1", "Luis Gómez : 3.0"]),
            ("Cualquiera de los dos marca: Juan Pérez / Luis Gómez", ["Sí : 1.9"]),
        ])
        by = {(e["market_header_literal"], e["selection_literal"]): e for e in cat["entries"]}

        def fk(h, s):
            e = by[(h, s)]
            return e["market_family"], e["canonical_key"]

        self.assertEqual(fk("Total de goles asiático | Tiempo reglamentario", "Más de 2,25"),
                         ("ASIAN_TOTAL", "gd_asian_total_ft_over_225"))
        self.assertEqual(fk("Total de goles asiático | 1ª parte", "Menos de 1"),
                         ("ASIAN_TOTAL", "gd_asian_total_h1_under_100"))
        self.assertEqual(fk(f"{HOME} gana al menos una parte", "No"), ("TEAM_WIN_A_HALF", "gd_team_win_half_h_no"))
        self.assertEqual(fk("Hándicap de córners 1X2 (-2)", f"{AWAY} 2"), ("CORNERS_HANDICAP_3W", "hs_c_eh_m2_a"))
        self.assertEqual(fk("Hándicap de tarjetas 1X2 (1)", "Hándicap empate"), ("CARDS_HANDICAP_3W", "hs_k_eh_p1_d"))
        self.assertEqual(fk("Más tarjetas | 1ª parte", "X"), ("CARDS_MOST_H1", "hs_k_most_h1_d"))
        self.assertEqual(fk("Total de tarjetas | Tiempo reglamentario", "Más de 4,5"), ("CARDS_TOTAL", "over_4_5_cards"))
        self.assertEqual(fk(f"{AWAY} - Total de tarjetas | Tiempo reglamentario", "Más de 1,5"),
                         ("CARDS_FT_AWAY", "away_over_1_5_cards"))
        self.assertEqual(fk("Equipo con más tiros a puerta", f"{AWAY}"), ("ON_TARGET_MOST", "ot_most_a"))
        self.assertEqual(fk("Paradas del portero del partido", "6+ paradas"), ("SAVES_TOTAL", "match_saves_6_plus"))
        self.assertEqual(fk("Total de goles entre el 00:00 y el 05:00", "Más de 0,5"),
                         ("GOALS_WINDOW", "md_win_total_0_5_over_0_5"))
        self.assertEqual(fk("Goleadores | Marca en la 1ª parte", "Juan Pérez"),
                         ("PLAYER_SCORER_H1", "player_player_scorer_h1_1_plus_juan_perez"))
        duel = by[("Duelo de jugadores: Juan Pérez vs Luis Gómez - Más tiros a puerta", "Mismo número")]
        self.assertEqual((duel["market_family"], duel["canonical_key"], duel["target_entity"], duel["temporal_scope"]),
                         ("PLAYER_H2H_ON_TARGET", "player_pair_on_target_eq_juan_perez__luis_gomez",
                          "Juan Pérez || Luis Gómez", "FT"))
        either = by[("Cualquiera de los dos marca: Juan Pérez / Luis Gómez", "Sí")]
        self.assertEqual(either["market_family"], "PLAYER_EITHER_SCORES")
        # Las de liquidación sin reconciliar entran en el modelo (también "Más tarjetas" de la 1.ª parte).
        for h, s in (("Más tarjetas | 1ª parte", "X"), ("Hándicap de tarjetas 1X2 (1)", "Hándicap empate"),
                     ("Equipo con más tiros a puerta", f"{AWAY}"), ("Paradas del portero del partido", "6+ paradas")):
            self.assertTrue(_is_modelable_unverified(by[(h, s)]), (h, s))

    def test_devig_groups(self) -> None:
        dv = compute_market_devig_map({"gd_asian_total_ft_over_225": 1.9, "gd_asian_total_ft_under_225": 1.9,
                                       "ot_most_h": 2.1, "ot_most_d": 5.8, "ot_most_a": 2.0,
                                       "hs_k_eh_p1_h": 1.5, "hs_k_eh_p1_d": 4.3, "hs_k_eh_p1_a": 3.9})
        self.assertAlmostEqual(dv["gd_asian_total_ft_over_225"]["p_market_fair"], 0.5)
        self.assertEqual(dv["ot_most_d"]["market_way"], 3)
        self.assertEqual(dv["hs_k_eh_p1_d"]["market_way"], 3)


class ModelAndSettlementTests(unittest.TestCase):
    def test_asian_total_returns_and_settlement(self) -> None:
        self.assertEqual(gd.asian_returns("gd_asian_total_ft_over_225", 2), (0.0, 0.5))   # media perdida
        self.assertEqual(gd.asian_returns("gd_asian_total_ft_over_275", 3), (0.5, 0.5))   # media ganada
        self.assertEqual(gd.asian_returns("gd_asian_total_ft_under_300", 3), (0.0, 1.0))  # devuelve
        self.assertIs(settle_any("ASIAN_TOTAL", "gd_asian_total_ft_over_225", hg=2, ag=1), True)
        self.assertEqual(settle_any("ASIAN_TOTAL", "gd_asian_total_ft_under_300", hg=2, ag=1), PUSH)
        self.assertEqual(settle_any("ASIAN_TOTAL", "gd_asian_total_ft_over_225", hg=1, ag=1), NOT_SUPPORTED)
        facts = MatchFacts(hg=2, ag=1, ht=(1, 0))
        self.assertIs(settle_any("ASIAN_TOTAL", "gd_asian_total_h1_under_150", hg=2, ag=1, facts=facts), True)
        # Probabilidad: con push, la parte devuelta no cuenta como acierto.
        grid = [[0.25, 0.0, 0.0], [0.0, 0.5, 0.0], [0.0, 0.0, 0.25]]  # totales 0, 2, 4
        self.assertEqual(gd.probability("gd_asian_total_ft_over_200", grid, None, None), (0.25, 0.5))

    def test_team_wins_a_half(self) -> None:
        self.assertIs(gd.outcome("gd_team_win_half_h_yes", 1, 1, 1, 0), True)   # gana la 1.ª
        self.assertIs(gd.outcome("gd_team_win_half_a_yes", 1, 1, 1, 0), True)   # 2.ª parte 0-1
        self.assertIs(gd.outcome("gd_team_win_half_a_no", 2, 0, 1, 0), True)
        g = [[0.3, 0.2], [0.3, 0.2]]
        yes = gd.probability("gd_team_win_half_h_yes", g, g, g)[0]
        no = gd.probability("gd_team_win_half_h_no", g, g, g)[0]
        self.assertAlmostEqual(yes + no, 1.0, places=6)
        self.assertEqual(gd.partition_groups(["gd_team_win_half_h_yes", "gd_team_win_half_h_no"]),
                         [("gd_team_win_half_h_no", "gd_team_win_half_h_yes")])

    def test_first_five_minutes_window(self) -> None:
        rates = md.bin_rates(0.6, 0.5, 0.75, 0.6)
        p5 = md.probability("md_win_total_0_5_over_0_5", rates)
        p15 = md.probability("md_win_total_0_15_over_0_5", rates)
        self.assertLess(p5, p15)
        self.assertIs(md.outcome("md_win_total_0_5_over_0_5", [("home", 3, None, False)], 1, 0), True)
        self.assertIs(md.outcome("md_win_total_0_5_over_0_5", [("home", 20, None, False)], 1, 0), False)

    def test_corner_and_card_handicaps_and_half_most_cards(self) -> None:
        inp = hs.HalfInputs((0.1, 0.2, 0.3, 0.2, 0.2), (0.2, 0.3, 0.3, 0.2), 0.45, 0.45)
        ps3 = [hs.probability(f"hs_c_eh_m1_{x}", inp, None)[0] for x in "hda"]
        self.assertAlmostEqual(sum(ps3), 1.0, places=6)
        cards3 = [hs.probability(f"hs_k_most_h1_{x}", None, inp)[0] for x in "hda"]
        self.assertAlmostEqual(sum(cards3), 1.0, places=6)
        # Roja = 2: un rojo del local (con su 2.ª amarilla quizá contada) deja el intervalo [2, 3].
        facts = MatchFacts(hg=1, ag=0, status="FT", corners=(6, 4), yellows=(1, 2), reds=(1, 0),
                           half_cards={1: (0, 0, 1, 0), 2: (1, 1, 1, 0)})
        self.assertIs(settle_any("CORNERS_HANDICAP_3W", "hs_c_eh_m2_d", hg=1, ag=0, facts=facts), True)
        self.assertIs(settle_any("CARDS_HANDICAP_3W", "hs_k_eh_m1_d", hg=1, ag=0, facts=facts), NOT_SUPPORTED)
        self.assertIs(settle_any("CARDS_HANDICAP_3W", "hs_k_eh_p1_h", hg=1, ag=0, facts=facts), True)
        self.assertIs(settle_any("CARDS_MOST_H1", "hs_k_most_h1_a", hg=1, ag=0, facts=facts), True)
        self.assertIs(settle_any("CARDS_MOST_H2", "hs_k_most_h2_h", hg=1, ag=0, facts=facts), True)

    def test_on_target_most_and_match_saves(self) -> None:
        setup = h8.TestMultigoalAndResultGoalsEvaluator()
        setup.setUp()
        odds = {"ot_most_h": 2.1, "ot_most_d": 5.8, "ot_most_a": 2.0, "match_saves_4_plus": 1.3,
                "match_saves_9_plus": 4.0}
        out = {o.selection_key: o for o in BwinMarketEvaluator.evaluate_standard_markets(
            setup.bundle, setup.model, odds_map=odds)}
        if "ON_TARGET" in setup.model.families:
            self.assertAlmostEqual(sum(out[k].p_model for k in ("ot_most_h", "ot_most_d", "ot_most_a")), 1.0, places=2)
            self.assertGreater(out["match_saves_4_plus"].p_model, out["match_saves_9_plus"].p_model)
            self.assertEqual(out["ot_most_d"].market_family, "ON_TARGET_MOST")
        facts = MatchFacts(hg=1, ag=2, status="FT", saves=(4, 2), on_target=(3, 5))
        self.assertIs(settle_any("SAVES_TOTAL", "match_saves_6_plus", hg=1, ag=2, facts=facts), True)
        self.assertIs(settle_any("ON_TARGET_MOST", "ot_most_a", hg=1, ag=2, facts=facts), True)
        self.assertEqual(settle_any("ON_TARGET_MOST", "ot_most_a", hg=1, ag=2,
                                    facts=MatchFacts(hg=1, ag=2, status="FT")), NOT_SUPPORTED)


def _ev(values, position="F"):
    return {"sample": [{"role": "STARTER", "minutes": 90, "value": v, "position": position,
                        "kickoff_utc": f"2026-11-{10 + i:02d}"} for i, v in enumerate(values)],
            "n_valid": len(values), "threshold_at_least": 1, "opponent_factor": 1.0}


class PlayerTests(unittest.TestCase):
    def test_first_half_scorer_rate_and_settlement(self) -> None:
        ev = _ev([1, 0, 1, 0, 0, 1, 0, 1])
        ft = evaluate_player_prop_quant(ev, odd=2.75, market_family="PLAYER_SCORER")
        h1 = evaluate_player_prop_quant(ev, odd=6.0, market_family="PLAYER_SCORER_H1")
        self.assertAlmostEqual(h1["expected_match_rate"], ft["expected_match_rate"] * 0.45, places=2)
        summary = {"starters": [[7, "J. Pérez"]], "subs": [], "goals": [7], "goals_h1": [], "cards": [],
                   "played": [[7, "J. Pérez"]], "stats": {}}
        key = "player_player_scorer_h1_1_plus_juan_perez"
        self.assertIs(ps.settle("PLAYER_SCORER_H1", key, "Juan Pérez", summary), False)
        self.assertIs(ps.settle("PLAYER_SCORER_H1", key, "Juan Pérez", {**summary, "goals_h1": [7]}), True)
        old = {k: v for k, v in summary.items() if k != "goals_h1"}  # resumen anterior al 2026-12-09
        self.assertEqual(ps.settle("PLAYER_SCORER_H1", key, "Juan Pérez", old), NOT_SUPPORTED)

    def test_pair_probabilities_and_quant(self) -> None:
        a, b = _ev([1, 2, 0, 1, 3, 1, 0, 2]), _ev([0, 1, 1, 0, 2, 0, 1, 1], "M")
        ps3 = [pair_probability("PLAYER_H2H_ON_TARGET", k, 1.3, 0.8) for k in ("a", "eq", "b")]
        self.assertAlmostEqual(sum(ps3), 1.0, places=6)
        self.assertGreater(ps3[0], ps3[2])
        self.assertAlmostEqual(pair_probability("PLAYER_EITHER_SCORES", "yes", 0.0, 0.0), 0.0)
        q = evaluate_player_prop_quant({**a, "pair": [a, b], "pair_pick": "a"}, odd=2.6,
                                       market_family="PLAYER_H2H_ON_TARGET")
        self.assertFalse(q["bet_authorized"])
        self.assertLessEqual(q["p_low"], q["p_model"])
        self.assertLessEqual(q["p_model"], q["p_high"])
        self.assertEqual(q["blocking_reasons"], ["DUELO_JUGADORES_SOLO_NUMERO_SIN_STAKE"])

    def test_pair_settlement_needs_both_starters(self) -> None:
        summary = {"starters": [[7, "J. Pérez"], [9, "L. Gómez"]], "subs": ["M. Ruiz"], "goals": [9], "cards": [],
                   "stats": {"7": {"on_target": 2}, "9": {"on_target": 2}}}
        duel = "Duelo de jugadores: Juan Pérez vs Luis Gómez - Más tiros a puerta"
        self.assertIs(ps.settle("PLAYER_H2H_ON_TARGET", "player_pair_on_target_eq_juan_perez__luis_gomez", "Mismo número",
                                summary, header=duel), True)
        self.assertIs(ps.settle("PLAYER_H2H_GOALS", "player_pair_goals_b_juan_perez__luis_gomez", "Luis Gómez",
                                summary, header=duel.replace("tiros a puerta", "goles")), True)
        either = "Cualquiera de los dos marca: Juan Pérez / Miguel Ruiz"
        self.assertEqual(ps.settle("PLAYER_EITHER_SCORES", "player_pair_either_scores_yes_juan_perez__miguel_ruiz",
                                   "Sí", summary, header=either), PUSH)

    def test_link_pair_uses_both_players(self) -> None:
        self.assertEqual(hbp.BASE_FAMILY["PLAYER_H2H_GOALS"], "PLAYER_SCORER")
        self.assertIn("PLAYER_EITHER_SCORES", hbp.PAIR_FAMILIES)


class OffsidesTests(unittest.TestCase):
    def test_offsides_catalog_model_and_settlement(self) -> None:
        cat = _catalog([("Fueras de juego del partido", ["Más de 3,5 : 1.9", "Menos de 3,5 : 1.8"]),
                        (f"{HOME}: Fueras de juego", ["Más de 1,5 : 1.7"])])
        by = {(e["market_header_literal"], e["selection_literal"]): e for e in cat["entries"]}
        tot = by[("Fueras de juego del partido", "Más de 3,5")]
        self.assertEqual((tot["market_family"], tot["canonical_key"]), ("OFFSIDES_COLLECTIVE", "over_3_5_offsides"))
        self.assertEqual(by[(f"{HOME}: Fueras de juego", "Más de 1,5")]["canonical_key"], "home_over_1_5_offsides")
        self.assertTrue(_is_modelable_unverified(tot))
        from dataclasses import replace

        from test_card_model import _bundle
        from bet_engine.modeling.distributions import CoherentMatchModeler
        from bet_engine.modeling.tactical_enhancements import enhance_match_model

        def with_offsides(m, own, conc):
            return replace(m, own_metrics={**m.own_metrics, "offsides": own},
                           conceded_metrics={**m.conceded_metrics, "offsides": conc})

        base = _bundle()
        bundle = replace(base, home_matches=tuple(with_offsides(m, 3.0, 1.0) for m in base.home_matches),
                         away_matches=tuple(with_offsides(m, 1.0, 2.0) for m in base.away_matches))
        model = enhance_match_model(bundle, CoherentMatchModeler.build_model(bundle))
        self.assertIn("OFFSIDES", model.families)
        self.assertNotIn("OFFSIDES", enhance_match_model(base, CoherentMatchModeler.build_model(base)).families)
        out = {o.selection_key: o for o in BwinMarketEvaluator.evaluate_standard_markets(
            bundle, model, odds_map={"over_3_5_offsides": 1.9, "under_3_5_offsides": 1.8,
                                     "home_over_1_5_offsides": 1.7, "away_over_1_5_offsides": 1.7})}
        self.assertEqual(out["over_3_5_offsides"].market_family, "OFFSIDES")
        self.assertAlmostEqual(out["over_3_5_offsides"].p_model + out["under_3_5_offsides"].p_model, 1.0, places=3)
        self.assertGreater(out["home_over_1_5_offsides"].p_model, out["away_over_1_5_offsides"].p_model)
        facts = MatchFacts(hg=1, ag=0, status="FT", offsides=(3, 1))
        self.assertIs(settle_any("OFFSIDES_COLLECTIVE", "over_3_5_offsides", hg=1, ag=0, facts=facts), True)
        self.assertIs(settle_any("OFFSIDES_COLLECTIVE", "home_over_1_5_offsides", hg=1, ag=0, facts=facts), True)
        self.assertIs(settle_any("OFFSIDES_COLLECTIVE", "away_over_1_5_offsides", hg=1, ag=0, facts=facts), False)
        self.assertEqual(settle_any("OFFSIDES_COLLECTIVE", "over_3_5_offsides", hg=1, ag=0,
                                    facts=MatchFacts(hg=1, ag=0, status="AET", offsides=(3, 1))), NOT_SUPPORTED)


if __name__ == "__main__":
    unittest.main()
