"""P8 fase 1: mercados derivados de goles (clasificación, regla, modelo, margen, liquidación, medida)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from bet_engine.markets import goal_derived as gd
from bet_engine.markets.bwin_catalog import extract_bwin_catalog
from bet_engine.markets.bwin_evaluator import BwinMarketEvaluator
from bet_engine.markets.market_benchmark import market_comparison_partition
from bet_engine.markets.staking_and_policy import compute_market_devig_map
from bet_engine.markets.stats_settlement import MatchFacts, settle_any
from bet_engine.modeling.distributions import CoherentMatchModeler, dixon_coles_joint_grid
import test_hallazgo8_combined_markets as h8

HOME, AWAY = h8.HOME, h8.AWAY

SIDES = {"sevilla": "home", "malaga cf": "away"}


def side_of(text: str):
    return SIDES.get(gd._norm(text))


class ClassifyTests(unittest.TestCase):
    CASES = [
        ("Parte con más goles", "2ª parte", "HALF_MOST_GOALS", "gd_half_most_goals_h2"),
        ("Parte con más goles", "Mismo número de goles", "HALF_MOST_GOALS", "gd_half_most_goals_eq"),
        ("Total de goles Par/Impar | 1ª parte", "Impar", "GOALS_ODD_EVEN", "gd_goals_odd_even_h1_odd"),
        ("Goles totales exactos | Tiempo reglamentario", "No hay gol", "EXACT_TOTAL_GOALS", "gd_exact_total_ft_0"),
        ("Goles totales exactos | 1ª parte", "3 o más", "EXACT_TOTAL_GOALS", "gd_exact_total_h1_3_plus"),
        ("Total de goles (0-4+)", "2-3", "MULTIGOAL_MATCH", "gd_multigoal_ft_2_3_yes"),
        ("Multigol 1ª/2ª mitad | 2ª parte", "4+ Sí", "MULTIGOAL_MATCH", "gd_multigoal_h2_4_plus_yes"),
        ("Margen de victoria", "Sevilla gana exactamente por 2 gol", "WINNING_MARGIN", "gd_margin_h_2"),
        ("Margen de victoria", "Málaga CF gana por 4 o más goles", "WINNING_MARGIN", "gd_margin_a_4_plus"),
        ("Margen de victoria", "Empate con goles", "WINNING_MARGIN", "gd_margin_dg"),
        ("Gana el partido exactamente por 1 gol", "Sí", "WIN_BY_EXACTLY", "gd_win_by_exactly_1_yes"),
        ("Descanso/Final del partido", "Empate / Sevilla", "HT_FT", "gd_htft_dh"),
        ("Descanso o final del partido", "X", "HT_OR_FT", "gd_ht_or_ft_d"),
        ("Gana ambas partes", "Ningún equipo gana ambas partes", "WIN_BOTH_HALVES", "gd_win_both_halves_none"),
        ("Gana la 1ª parte o la 2ª parte", "Málaga CF", "WIN_EITHER_HALF", "gd_win_either_half_a"),
        ("Gana al descanso pero no el partido", "Sevilla", "HT_LEAD_NOT_WIN", "gd_ht_lead_not_win_h"),
        ("¿Habrá gol en ambas partes?", "No", "GOALS_BOTH_HALVES", "gd_both_halves_goal_no"),
        ("Sevilla marca en ambas partes", "Sí", "GOALS_BOTH_HALVES", "gd_both_halves_team_h_yes"),
        ("Málaga CF marca", "No", "TEAM_TO_SCORE", "gd_team_scores_a_no"),
        ("Sevilla gana sin recibir goles", "Sí", "WIN_TO_NIL", "gd_win_to_nil_h_yes"),
        ("Sevilla no cuenta", "X", "TEAM_EXCLUDED", "gd_excl_h_d"),
        ("Resultado (1X2) y ambos equipos marcan", "Sevilla gana y Málaga CF no marca", "RESULT_AND_BTTS", "gd_res_btts_h_no"),
        ("Resultado (1X2) y ambos equipos marcan", "Ningún equipo marca", "RESULT_AND_BTTS", "gd_res_btts_d_no"),
        ("Ambos equipos marcan y total de goles 2,5", "No y menos de 2,5 goles", "BTTS_AND_TOTAL", "gd_btts_total_no_under_2_5"),
        ("Doble oportunidad y goles totales 3,5", "X o Málaga CF y más de 3,5 goles", "DOUBLE_CHANCE_AND_TOTAL", "gd_dc_total_x2_over_3_5"),
        ("Doble oportunidad y ambos equipos marcan", "Sevilla o Málaga CF y ambos equipos no marcan", "DOUBLE_CHANCE_AND_BTTS", "gd_dc_btts_12_no"),
        ("Doble oportunidad y multigol", "Sevilla o X + (2-4) Sí", "DOUBLE_CHANCE_AND_MULTIGOAL", "gd_dc_multigoal_1x_2_4_yes"),
        ("Resultado del partido y multigol", "Empate + (1-2) Sí", "RESULT_AND_MULTIGOAL", "gd_res_multigoal_d_1_2_yes"),
        ("Marcador exacto múltiple", "1-0, 2-0 o 3-0", "MULTI_EXACT_SCORE", "gd_multiscore_1-0_2-0_3-0"),
        ("1ª parte - Resultado y total de goles 1,5", "Empate y menos de 1,5 goles", "H1_RESULT_AND_TOTAL", "gd_h1_res_total_d_under_1_5"),
    ]

    def test_contracts(self) -> None:
        for header, sel, family, key in self.CASES:
            with self.subTest(header=header, sel=sel):
                self.assertEqual(gd.classify(header, sel, side_of), (family, key))
                self.assertEqual(gd.family_of(key), family)

    def test_fails_closed(self) -> None:
        for header, sel in [("Sevilla marca", "Quizá"), ("Resultado al min. 30:00", "X"),
                            ("Parte con más córners", "1ª parte"), ("Descanso/Final del partido", "Otro / Empate"),
                            ("Marcador exacto múltiple", "Sevilla gana por cualquier otro resultado"),
                            ("Doble oportunidad y goles totales 2,5", "Sevilla o X y más de 3,5 goles"),
                            ("Desarrollo del partido", "No hay gol")]:
            with self.subTest(header=header, sel=sel):
                self.assertIsNone(gd.classify(header, sel, side_of))


class OutcomeTests(unittest.TestCase):
    def test_rules(self) -> None:
        # 3-5 final, 2-2 al descanso → 2.ª parte 1-3.
        o = lambda k: gd.outcome(k, 3, 5, 2, 2)  # noqa: E731
        self.assertIs(o("gd_half_most_goals_eq"), True)
        self.assertIs(o("gd_htft_da"), True)
        self.assertIs(o("gd_ht_or_ft_d"), True)
        self.assertIs(o("gd_win_either_half_a"), True)
        self.assertIs(o("gd_win_both_halves_none"), True)
        self.assertIs(o("gd_margin_a_2"), True)
        self.assertIs(o("gd_exact_total_h1_3_plus"), True)
        self.assertIs(o("gd_goals_odd_even_ft_even"), True)
        self.assertIs(o("gd_both_halves_two_plus_yes"), True)
        self.assertIs(o("gd_btts_total_yes_over_2_5"), True)
        self.assertIs(o("gd_dc_total_x2_over_3_5"), True)
        self.assertIs(o("gd_res_multigoal_a_7_plus_yes"), True)
        self.assertEqual(gd.outcome("gd_excl_a_d", 0, 1), gd.PUSH)
        self.assertIs(gd.outcome("gd_res_btts_d_no", 0, 0), True)
        self.assertIs(gd.outcome("gd_res_btts_d_no", 1, 1), False)
        # Sin descanso, lo que depende de mitades no se liquida; lo de final sí.
        self.assertEqual(gd.outcome("gd_htft_da", 3, 5), gd.NOT_SUPPORTED)
        self.assertIs(gd.outcome("gd_margin_a_2", 3, 5), True)

    def test_probabilities_of_partitions_sum_to_one(self) -> None:
        ft = dixon_coles_joint_grid(1.5, 1.2, rho=-0.04, max_goals=12)
        h1 = dixon_coles_joint_grid(0.65, 0.5, rho=-0.04, max_goals=8)
        h2 = dixon_coles_joint_grid(0.85, 0.7, rho=0.0, max_goals=8)
        for keys in (["gd_half_most_goals_h1", "gd_half_most_goals_h2", "gd_half_most_goals_eq"],
                     [f"gd_htft_{a}{b}" for a in "hda" for b in "hda"]):
            total = sum(gd.probability(k, ft, h1, h2)[0] for k in keys)
            self.assertAlmostEqual(total, 1.0, delta=0.01)
        win, push = gd.probability("gd_excl_h_d", ft, None, None)
        self.assertGreater(push, 0.3)


class DevigAndEvaluatorTests(unittest.TestCase):
    def test_partition_devig_only_for_exact_partitions(self) -> None:
        odds = {"gd_half_most_goals_h1": 3.1, "gd_half_most_goals_h2": 2.05, "gd_half_most_goals_eq": 3.6,
                "gd_dc_total_1x_over_2_5": 2.2, "gd_dc_total_x2_over_2_5": 3.0}
        dv = compute_market_devig_map(odds)
        self.assertEqual(dv["gd_half_most_goals_h2"]["market_way"], 3)
        self.assertAlmostEqual(sum(dv[k]["p_market_fair"] for k in odds if k.startswith("gd_half")), 1.0, places=3)
        self.assertNotIn("gd_dc_total_1x_over_2_5", dv)

    def test_catalog_to_evaluator(self) -> None:
        body = "\n".join(["Event ID: 7897015", "Captura: 2026-11-25T16:00:00+01:00", "",
                          "MERCADO: Parte con más goles", "1ª parte : 3.10", "2ª parte : 2.05",
                          "Mismo número de goles : 3.60", "",
                          f"MERCADO: {HOME} no cuenta", "X : 2.40", f"{AWAY} : 1.55"])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bwin.txt"
            p.write_text(body, encoding="utf-8")
            cat = extract_bwin_catalog(p, event_id="7897015", home_name=HOME, away_name=AWAY)
        entries = {e["selection_literal"]: e for e in cat["entries"]}
        self.assertEqual(entries["2ª parte"]["canonical_key"], "gd_half_most_goals_h2")
        self.assertEqual(entries["2ª parte"]["commercial_coverage"], "OFFERED_AND_MODELED")
        self.assertEqual(entries["X"]["canonical_key"], "gd_excl_h_d")
        setup = h8.TestMultigoalAndResultGoalsEvaluator()
        setup.setUp()
        odds = {e["canonical_key"]: float(e["odd"]) for e in cat["entries"]}
        out = {o.selection_key: o for o in BwinMarketEvaluator.evaluate_standard_markets(setup.bundle, setup.model,
                                                                                           odds_map=odds)}
        thirds = [out[k].p_model for k in ("gd_half_most_goals_h1", "gd_half_most_goals_h2", "gd_half_most_goals_eq")]
        self.assertAlmostEqual(sum(thirds), 1.0, delta=0.02)
        self.assertEqual(out["gd_half_most_goals_h2"].market_family, "HALF_MOST_GOALS")
        self.assertGreater(out["gd_excl_h_d"].p_push_refund, 0.0)
        self.assertLessEqual(out["gd_half_most_goals_h2"].p_low, out["gd_half_most_goals_h2"].p_model)


class SettlementAndBenchmarkTests(unittest.TestCase):
    def test_settle_any_uses_halftime_from_facts(self) -> None:
        facts = MatchFacts(hg=3, ag=5, ht=(2, 2))
        self.assertIs(settle_any("HALF_MOST_GOALS", "gd_half_most_goals_eq", hg=3, ag=5, facts=facts), True)
        self.assertEqual(settle_any("HALF_MOST_GOALS", "gd_half_most_goals_eq", hg=3, ag=5), "NOT_SUPPORTED")
        self.assertIs(settle_any("WINNING_MARGIN", "gd_margin_a_2", hg=3, ag=5), True)
        # Familia y clave que no casan: no se arriesga.
        self.assertEqual(settle_any("HT_FT", "gd_margin_a_2", hg=3, ag=5), "NOT_SUPPORTED")

    def test_reclassify_tool_reopens_unsupported_rows(self) -> None:
        from bet_engine.ledger import store
        from tools.reclassify_goal_derived import reclassify

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "l.sqlite"
            base = {"fixture_id": 1, "bwin_event_id": "E", "league_id": 39, "kickoff_utc": "2026-12-01T15:00:00Z",
                    "odd_open": 2.0, "odd_open_utc": "t0"}
            store.upsert_observation(db, {**base, "selection_id": "W", "market_family": "1X2",
                                          "canonical_key": "home_win", "selection_literal": "Sevilla"})
            store.upsert_observation(db, {**base, "selection_id": "A", "market_family": "1X2",
                                          "canonical_key": "away_win", "selection_literal": "Málaga CF"})
            store.upsert_observation(db, {**base, "selection_id": "M", "market_family": "UNMAPPED_COMMERCIAL_MARKET",
                                          "market_header_literal": "Margen de victoria",
                                          "selection_literal": "Málaga CF gana exactamente por 2 goles"})
            store.set_result(db, 1, "M", result=None, settlement_status="NOT_SUPPORTED", settled_utc="old")
            out = reclassify(db)
            self.assertEqual((out["reclasificadas"], out["reabiertas"]), (1, 1))
            row = next(r for r in store.fetch_rows(db) if r["selection_id"] == "M")
            self.assertEqual((row["market_family"], row["canonical_key"], row["settlement_status"]),
                             ("WINNING_MARGIN", "gd_margin_a_2", None))

    def test_partition_benchmark(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "o.sqlite"
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE observations (fixture_id INT, market_header_literal TEXT, canonical_key TEXT, "
                             "odd_open REAL, p_model_raw REAL, p_model_eff REAL, result INT, kickoff_utc TEXT, "
                             "market_family TEXT)")
                for fid in range(3):
                    for key, odd, p, y in (("gd_half_most_goals_h1", 3.0, 0.2, 0), ("gd_half_most_goals_h2", 2.0, 0.6, 1),
                                           ("gd_half_most_goals_eq", 3.5, 0.2, 0)):
                        conn.execute("INSERT INTO observations VALUES (?, 'Parte con más goles', ?, ?, ?, ?, ?, 't', "
                                     "'HALF_MOST_GOALS')", (fid, key, odd, p, p, y))
            block = market_comparison_partition(db, "HALF_MOST_GOALS")
        self.assertEqual((block["n_pairs"], block["n_fixtures"]), (3, 3))
        self.assertGreater(block["gain_eff"], 0)


if __name__ == "__main__":
    unittest.main()
