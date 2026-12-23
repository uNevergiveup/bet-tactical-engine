"""P8 fase 3: córners y tarjetas por mitad (datos, clasificación, liquidación, modelo, prepare)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import test_hallazgo8_combined_markets as h8
from bet_engine.ledger import half_stats
from bet_engine.ledger.match_facts import build_facts
from bet_engine.markets import half_stats_markets as hm
from bet_engine.markets.bwin_catalog import extract_bwin_catalog
from bet_engine.markets.bwin_evaluator import BwinMarketEvaluator
from bet_engine.markets.goal_derived import _norm
from bet_engine.markets.market_benchmark import market_comparison_partition
from bet_engine.markets.staking_and_policy import compute_market_devig_map
from bet_engine.markets.stats_settlement import MatchFacts, settle_any
from bet_engine.modeling.distributions import _pmf_with_disp
from bet_engine.modeling.half_split import half_profile
from tools.fetch_half_stats import history_targets

HOME, AWAY = h8.HOME, h8.AWAY
SIDES = {"sevilla": "home", "malaga cf": "away"}


def side_of(text: str):
    return SIDES.get(_norm(text))


def stats(corners, yellow, red):
    return [{"type": "Corner Kicks", "value": corners}, {"type": "Yellow Cards", "value": yellow},
            {"type": "Red Cards", "value": red}, {"type": "Fouls", "value": 5}]


def response(home=(5, 2, 0, 1, 0, 0), away=(2, 2, 1, 1, 0, 1), ft_y_away=1):
    """(c1, c2, y1, y2, r1, r2) por equipo; `ft_y_away` = amarillas del visitante en el partido."""
    def block(tid, v, ft_y):
        return {"team": {"id": tid}, "statistics": stats(v[0] + v[1], ft_y, v[4] + v[5]),
                "statistics_1h": stats(v[0], v[2], v[4]), "statistics_2h": stats(v[1], v[3], v[5])}
    return [block(1, home, home[2] + home[3]), block(2, away, ft_y_away)]


class DataTests(unittest.TestCase):
    def test_extract_rows_and_flags(self) -> None:
        rows = half_stats.extract_half_rows(9, response())
        self.assertEqual(len(rows), 4)
        away = [r for r in rows if r["team_id"] == 2]
        # 2.ª amarilla de la expulsión: en las mitades cuenta (1 + 1) y en el partido no (1). Se admite.
        self.assertTrue(all(r["corners_ok"] and r["cards_ok"] for r in away))
        bad = response(home=(5, 2, 0, 1, 0, 0))
        bad[0]["statistics"] = stats(9, 1, 0)  # 5 + 2 ≠ 9
        self.assertFalse(any(r["corners_ok"] for r in half_stats.extract_half_rows(9, bad) if r["team_id"] == 1))
        no_halves = [{"team": {"id": 1}, "statistics": stats(3, 1, 0)}, {"team": {"id": 2}, "statistics": stats(4, 1, 0)}]
        self.assertEqual(half_stats.extract_half_rows(9, no_halves), [])

    def test_fetch_with_budget_and_facts(self) -> None:
        class Client:
            new_calls, max_new_calls = 0, 1

            def get(self, endpoint, **params):
                self.new_calls += 1
                return SimpleNamespace(response=response(), cache_path="x", fetched_at_utc="t")

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "l.sqlite"
            out = half_stats.fetch_half_stats(Client(), [9, 10], db)
            self.assertEqual((out["con_mitades"], out["llamadas_nuevas"]), ([9], 1))  # presupuesto: 1
            rows = half_stats.half_rows(db, [9])[9]
        facts = build_facts({"hg": 1, "ag": 0}, {"fulltime": [1, 0], "status": "FT", "team_ids": {"home": 1, "away": 2},
                                                 "team_stats": {"home": {"corners": 7, "yellow": 1, "red": 0},
                                                                "away": {"corners": 4, "yellow": 1, "red": 1}}},
                            half_rows=rows)
        self.assertEqual(facts.half_corners, {1: (5, 2), 2: (2, 2)})
        self.assertIs(settle_any("CORNERS_TOTAL_H1", "h1_over_6_5_corners", hg=1, ag=0, facts=facts), True)
        self.assertIs(settle_any("CORNERS_HALF_MOST", "hs_c_half_most_m_h1", hg=1, ag=0, facts=facts), True)
        # 1.ª parte: una amarilla del visitante y ninguna roja → 1 tarjeta segura.
        self.assertIs(settle_any("CARDS_H1_MATCH", "h1_under_1_5_cards", hg=1, ag=0, facts=facts), True)
        self.assertEqual(settle_any("CARDS_H1_MATCH", "h1_under_1_5_cards", hg=2, ag=0, facts=facts), "NOT_SUPPORTED")

    def test_history_targets(self) -> None:
        fx = {1: {"date": "2026-12-10T20:00:00+00:00", "status": "NS", "home": 10, "away": 20},
              2: {"date": "2026-12-01T20:00:00+00:00", "status": "FT", "home": 10, "away": 30},
              3: {"date": "2026-12-02T20:00:00+00:00", "status": "FT", "home": 40, "away": 20},
              4: {"date": "2026-12-11T20:00:00+00:00", "status": "FT", "home": 10, "away": 20}}
        self.assertEqual(history_targets([1], fx, have={3}), {1: [2]})


class ClassifyAndSettleTests(unittest.TestCase):
    def test_classify(self) -> None:
        cases = [("Parte con más córners", "Mismo número de goles", ("CORNERS_HALF_MOST", "hs_c_half_most_m_eq")),
                 ("Sevilla - Parte con más córners", "2ª parte", ("CORNERS_HALF_MOST", "hs_c_half_most_h_h2")),
                 ("Número de córners - 2ª parte (0-6 o más)", "3-5", ("CORNERS_RANGE_HALF", "hs_c_range_h2_3_5")),
                 ("Número de córners Par/Impar | 1ª parte", "Par", ("CORNERS_ODD_EVEN_HALF", "hs_c_odd_even_h1_even")),
                 ("1ª parte - 1° córner", "Sevilla", None), ("Betis - Parte con más córners", "1ª parte", None)]
        for header, sel, want in cases:
            with self.subTest(header=header):
                self.assertEqual(hm.classify(header, sel, side_of), want)
        self.assertEqual(hm.most_key("CORNERS_MOST_H2", "X", side_of), "hs_c_most_h2_d")
        self.assertEqual(hm.most_key("CARDS_MOST", "Málaga CF", side_of), "hs_k_most_ft_a")
        self.assertEqual(hm.family_of("h2_home_over_2_5_corners"), "CORNERS_TEAM_H2")
        self.assertEqual(hm.family_of("h1_over_1_5_cards"), "CARDS_H1_MATCH")

    def test_outcomes(self) -> None:
        f = hm.HalfFacts(status="FT", corners=(7, 4), half_corners={1: (5, 2), 2: (2, 2)},
                         cards=((1, 1), (2, 3)), half_cards={1: ((0, 0), (0, 0)), 2: ((1, 1), (2, 3))})
        self.assertIs(hm.outcome("hs_c_half_most_a_eq", f), True)
        self.assertIs(hm.outcome("hs_c_range_h1_6_plus", f), True)
        self.assertIs(hm.outcome("hs_c_odd_even_h2_even", f), True)
        self.assertIs(hm.outcome("hs_c_most_ft_h", f), True)
        self.assertIs(hm.outcome("hs_k_most_ft_a", f), True)
        self.assertEqual(hm.outcome("h2_over_3_5_cards", f), "NOT_SUPPORTED")  # 3 o 4 según la roja
        self.assertEqual(hm.outcome("hs_c_most_ft_h", hm.HalfFacts(status="AET", corners=(7, 4))), "NOT_SUPPORTED")


class ModelTests(unittest.TestCase):
    INP = hm.HalfInputs(tuple(_pmf_with_disp(5.4, None, 30)), tuple(_pmf_with_disp(4.4, 12.0, 30)), 0.47, 0.48)

    def test_groups_sum_to_one_and_thinning_keeps_total(self) -> None:
        for group in (["hs_c_half_most_m_h1", "hs_c_half_most_m_h2", "hs_c_half_most_m_eq"],
                      ["hs_c_half_most_a_h1", "hs_c_half_most_a_h2", "hs_c_half_most_a_eq"],
                      ["hs_c_range_h2_0_2", "hs_c_range_h2_3_5", "hs_c_range_h2_6_plus"],
                      ["hs_c_odd_even_h1_odd", "hs_c_odd_even_h1_even"],
                      ["hs_c_most_h2_h", "hs_c_most_h2_d", "hs_c_most_h2_a"],
                      ["h1_home_over_2_5_corners", "h1_home_under_2_5_corners"]):
            with self.subTest(group=group[0]):
                self.assertAlmostEqual(sum(hm.probability(k, self.INP, None)[0] for k in group), 1.0, places=4)
        joint = hm._thin(self.INP.pmf_home, 0.47)
        mean = sum((i + j) * v for i, row in enumerate(joint) for j, v in enumerate(row))
        self.assertAlmostEqual(mean, sum(k * p for k, p in enumerate(self.INP.pmf_home)), places=2)

    def test_team_share_shrinks(self) -> None:
        s, _, n = hm.team_share([], [], league_share=0.47, k=30)
        self.assertEqual((round(s, 3), n), (0.47, 0))
        s, _, _ = hm.team_share([(9, 10)] * 10, [(9, 10)] * 10, league_share=0.47, k=30)
        self.assertTrue(0.47 < s < 0.9)

    def test_profile_uses_team_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "l.sqlite"
            rows = []
            for fid in range(1, 61):  # 60 partidos de liga a 50/50 y los del local, cargados en la 1.ª
                rows += half_stats.extract_half_rows(fid, response(home=(5, 1, 0, 0, 0, 0) if fid <= 5 else (3, 3, 0, 0, 0, 0),
                                                                    away=(3, 3, 0, 0, 0, 0), ft_y_away=0))
            half_stats.upsert_rows(db, rows)
            match = lambda fid: SimpleNamespace(fixture_id=fid, team_id=1, opponent_id=2, kickoff_utc=f"2026-11-{fid:02d}")  # noqa: E731
            bundle = SimpleNamespace(home_matches=tuple(match(f) for f in range(1, 6)), away_matches=())
            prof = half_profile(bundle, db)["corners"]
        self.assertGreater(prof["share_home"], prof["share_away"])
        self.assertEqual(prof["matches_home"], 5)

    def test_profile_skips_empty_blocks(self) -> None:
        # 10 partidos vacíos (todo a 0) más recientes no desplazan a los reales (2026-12-23).
        zero = {"statistics_1h": stats(0, 0, 0), "statistics_2h": stats(0, 0, 0), "statistics": stats(0, 0, 0)}
        empty = [{"team": {"id": t}, **{k: [{**i, "value": 0} for i in v] for k, v in zero.items()}} for t in (1, 2)]
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "l.sqlite"
            for fid in range(1, 21):
                half_stats.upsert_rows(db, half_stats.extract_half_rows(fid, response() if fid <= 10 else empty))
            def match(fid):
                return SimpleNamespace(fixture_id=fid, team_id=1, opponent_id=2, kickoff_utc=f"2026-01-{fid:02d}")
            real = SimpleNamespace(home_matches=[match(f) for f in range(1, 11)], away_matches=[])
            mixed = SimpleNamespace(home_matches=[match(f) for f in range(1, 21)], away_matches=[])
            a, b = half_profile(real, db), half_profile(mixed, db)
        for metric in ("corners", "cards"):
            self.assertEqual(a[metric]["share_home"], b[metric]["share_home"])
            self.assertEqual(b[metric]["matches_home"], 10)


class IntegrationTests(unittest.TestCase):
    def test_catalog_evaluator_devig_and_benchmark(self) -> None:
        blocks = [("Parte con más córners", ["1ª parte : 2.6", "2ª parte : 1.7", "Mismo número de goles : 7.5"]),
                  ("Equipo con más córners | 1ª parte", [f"{HOME} : 2.1", "X : 4.6", f"{AWAY} : 2.6"]),
                  ("Total de córners | 1ª parte", ["Más de 4,5 : 1.95", "Menos de 4,5 : 1.8"])]
        body = "Event ID: 1\nCaptura: 2026-11-25T16:00:00+01:00\n\n" + "\n".join(
            f"MERCADO: {h}\n" + "\n".join(s) + "\n" for h, s in blocks)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "b.txt"
            p.write_text(body, encoding="utf-8")
            cat = extract_bwin_catalog(p, event_id="1", home_name=HOME, away_name=AWAY)
        odds = {e["canonical_key"]: float(e["odd"]) for e in cat["entries"]}
        self.assertIn("hs_c_most_h1_d", odds)
        self.assertTrue(all(e["commercial_coverage"] == "OFFERED_AND_MODELED" for e in cat["entries"]))
        self.assertEqual(compute_market_devig_map(odds)["hs_c_half_most_m_eq"]["market_way"], 3)
        setup = h8.TestMultigoalAndResultGoalsEvaluator()
        setup.setUp()
        out = {o.selection_key: o for o in BwinMarketEvaluator.evaluate_standard_markets(
            setup.bundle, setup.model, odds_map=odds, half_stats_db=None)}
        thirds = [out[k].p_model for k in ("hs_c_half_most_m_h1", "hs_c_half_most_m_h2", "hs_c_half_most_m_eq")]
        self.assertAlmostEqual(sum(thirds), 1.0, delta=0.002)
        self.assertEqual(out["h1_over_4_5_corners"].settlement_rule, "HALF_STATS_DERIVED")
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "o.sqlite"
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE observations (fixture_id INT, market_header_literal TEXT, canonical_key TEXT, "
                             "odd_open REAL, p_model_raw REAL, p_model_eff REAL, result INT, kickoff_utc TEXT, "
                             "market_family TEXT)")
                for fid in range(3):
                    for key, odd, pm, y in (("hs_c_half_most_m_h1", 2.6, 0.37, 0), ("hs_c_half_most_m_h2", 1.7, 0.5, 1),
                                            ("hs_c_half_most_m_eq", 7.5, 0.13, 0)):
                        conn.execute("INSERT INTO observations VALUES (?, 'Parte con más córners', ?, ?, ?, ?, ?, 't', "
                                     "'CORNERS_HALF_MOST')", (fid, key, odd, pm, pm, y))
            self.assertEqual(market_comparison_partition(db, "CORNERS_HALF_MOST")["n_pairs"], 3)


if __name__ == "__main__":
    unittest.main()
