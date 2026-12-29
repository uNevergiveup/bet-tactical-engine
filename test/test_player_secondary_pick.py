"""Goleador y tarjeta de jugador con precio del motor y pick secundario (2026-12-07)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from bet_engine.context.cierre_decision_schema import validate_decision_block
from bet_engine.context.engine_numbers import secondary_pick_board
from bet_engine.markets.bwin_catalog import extract_bwin_catalog
from bet_engine.markets.staking_and_policy import evaluate_player_prop_quant

HOME, AWAY = "Sevilla", "Málaga CF"
TXT = "\n".join([
    "Event ID: 1", "Captura: 2026-12-07T20:00:00+01:00", "",
    "MERCADO: Resultado del partido | Tiempo reglamentario", f"{HOME} : 1.80", "X : 3.50", f"{AWAY} : 4.50", "",
    "MERCADO: Goleadores | Un solo gol (Cualquier momento)", "Isaac Romero : 2.75", "No hay goleador : 9.00", "",
    "MERCADO: Goleadores | Varios goles (2 o más)", "Isaac Romero : 9.50", "",
    "MERCADO: Goleadores | Un solo gol (1er)", "Isaac Romero : 5.50", "",
    "MERCADO: Recibe una tarjeta", "Nemanja Gudelj : 3.20",
])


def _evidence(values, minutes=90, position="F"):
    return {"threshold_at_least": 1, "n_valid": len(values), "n_missing_metric_in_observed_appearances": 0,
            "sample": [{"role": "STARTER", "minutes": minutes, "value": v, "position": position,
                        "kickoff_utc": f"2026-11-{i + 1:02d}"} for i, v in enumerate(values)]}


class CatalogAndPricingTests(unittest.TestCase):
    def test_scorer_and_card_get_keys_and_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "b.txt"
            p.write_text(TXT, encoding="utf-8")
            cat = extract_bwin_catalog(p, event_id="1", home_name=HOME, away_name=AWAY)
        by = {(e["market_header_literal"], e["selection_literal"]): e for e in cat["entries"]}
        anytime = by[("Goleadores | Un solo gol (Cualquier momento)", "Isaac Romero")]
        self.assertEqual((anytime["market_family"], anytime["line"], anytime["direction"]), ("PLAYER_SCORER", "1", "1+"))
        # Lo que sigue a la barra no es la mitad: sin esto quedaba UNKNOWN y sin clave (Sevilla–Málaga, 2026-12-07).
        self.assertEqual((anytime["temporal_scope"], anytime["canonical_key"]),
                         ("FT", "player_player_scorer_1_plus_isaac_romero"))
        self.assertEqual(by[("Goleadores | Varios goles (2 o más)", "Isaac Romero")]["line"], "2")
        self.assertIsNone(by[("Goleadores | Un solo gol (1er)", "Isaac Romero")]["canonical_key"])  # 1.º goleador: sin umbral
        self.assertIsNone(by[("Goleadores | Un solo gol (Cualquier momento)", "No hay goleador")]["canonical_key"])
        card = by[("Recibe una tarjeta", "Nemanja Gudelj")]
        self.assertEqual((card["market_family"], card["line"]), ("PLAYER_CARDS", "1"))

    def test_scorer_and_cards_are_priced(self) -> None:
        scorer = evaluate_player_prop_quant(_evidence([1, 0, 1, 0, 0, 1, 0, 1]), odd=2.75, market_family="PLAYER_SCORER")
        self.assertIsNotNone(scorer["p_model"])
        self.assertGreater(scorer["p_model"], 0.25)
        cards = evaluate_player_prop_quant(_evidence([0, 1, 0, 0, 1, 0, 0, 0], position="M"), odd=3.20,
                                           market_family="PLAYER_CARDS")
        self.assertIsNotNone(cards["p_model"])
        self.assertLess(cards["p_model"], scorer["p_model"])


class SecondaryPickTests(unittest.TestCase):
    def test_board_ranks_by_engine_edge_per_family(self) -> None:
        entries = [{"selection_id": f"S{i}", "target_scope": "PLAYER", "market_family": "PLAYER_SCORER",
                    "market_header_literal": "Goleadores", "selection_literal": f"J{i}", "odd": 3.0} for i in range(5)]
        est = {f"S{i}": {"p_model": 0.20 + 0.05 * i, "p_low": 0.1, "p_high": 0.5} for i in range(5)}
        board = secondary_pick_board(entries, 0.05, {}, est)
        self.assertEqual([r["selection_id"] for r in board], ["S4", "S3", "S2"])
        self.assertAlmostEqual(board[0]["p_precio"], round((1 / 3.0) / 1.05, 4))

    def test_board_adds_forwards_with_low_edge(self) -> None:
        entries = [{"selection_id": f"S{i}", "target_scope": "PLAYER", "market_family": "PLAYER_SCORER",
                    "market_header_literal": "Goleadores", "selection_literal": f"J{i}", "odd": 3.0} for i in range(7)]
        est = {f"S{i}": {"p_model": 0.20 + 0.02 * i, "p_low": 0.1, "p_high": 0.5,
                         "position": "F" if i in (0, 1, 2) else "M"} for i in range(7)}
        board = secondary_pick_board(entries, 0.05, {}, est)
        self.assertEqual([r["selection_id"] for r in board], ["S6", "S5", "S4", "S2", "S1"])
        self.assertEqual([bool(r.get("contexto_delantero")) for r in board], [False, False, False, True, True])

    def test_schema_accepts_secondary_pick_alongside_no_bet(self) -> None:
        base = {"decision": "NO_BET", "selection_id": None, "stake_pct": 0.0, "veto_reasons": ["x"],
                "ratifies_quant_decision": False}
        ok, reason, norm = validate_decision_block({**base, "pick_secundario": [{"selection_id": "S1", "reason": "r"}]})
        self.assertTrue(ok, reason)
        self.assertEqual(norm["pick_secundario"], [{"selection_id": "S1", "reason": "r"}])
        ok, reason, _ = validate_decision_block({**base, "pick_secundario": [{"selection_id": f"S{i}", "reason": "r"}
                                                                             for i in range(3)]})
        self.assertFalse(ok)
        self.assertIn("PICK_SECUNDARIO", reason)


class PlayerSettlementTest(unittest.TestCase):
    """Goleador y tarjeta de jugador con eventos y alineaciones de API-Football (2026-12-07)."""

    FX = {"lineups": [{"startXI": [{"player": {"id": i, "name": n}} for i, n in
                                   enumerate(["N. Raskin", "K. Mbappé", "Vinícius Júnior"] + [f"H{i}" for i in range(8)])]},
                      {"startXI": [{"player": {"id": 100 + i, "name": f"A{i}"}} for i in range(11)],
                       "substitutes": [{"player": {"id": 200, "name": "L. Modrić"}}]}],
          "events": [{"type": "Goal", "detail": "Normal Goal", "time": {"elapsed": 12}, "player": {"id": 1, "name": "Kylian Mbappé Lottin"}},
                     {"type": "Goal", "detail": "Penalty", "time": {"elapsed": 90, "extra": 3},
                      "player": {"id": 1, "name": "Kylian Mbappé Lottin"}},
                     {"type": "Goal", "detail": "Own Goal", "time": {"elapsed": 30}, "player": {"id": 103, "name": "A3"}},
                     {"type": "Goal", "detail": "Missed Penalty", "time": {"elapsed": 40},
                      "player": {"id": 2, "name": "Vinicius Jr"}},
                     {"type": "Goal", "detail": "Normal Goal", "time": {"elapsed": 105},
                      "player": {"id": 2, "name": "Vinicius Jr"}},
                     {"type": "Card", "detail": "Yellow Card", "time": {"elapsed": 55}, "player": {"id": 0, "name": "Nicolas Raskin"}}]}

    def test_scorer_cards_and_void_rule(self) -> None:
        from bet_engine.markets import player_settlement as ps
        from bet_engine.markets.stats_settlement import MatchFacts, settle_any

        facts = MatchFacts(hg=2, ag=1, status="FT", players=ps.player_summary(self.FX))
        def run(fam, key, lit):
            return settle_any(fam, key, hg=2, ag=1, facts=facts, literal=lit)
        self.assertIs(run("PLAYER_SCORER", "player_player_scorer_1_plus_kylian_mbappe", "Kylian Mbappé"), True)
        self.assertIs(run("PLAYER_SCORER", "player_player_scorer_2_plus_kylian_mbappe", "Mbappé, Kylian"), True)
        self.assertIs(run("PLAYER_SCORER", "player_player_scorer_3_plus_kylian_mbappe", "Kylian Mbappé"), False)
        # penalti fallado y gol en la prórroga no cuentan
        self.assertIs(run("PLAYER_SCORER", "player_player_scorer_1_plus_vinicius_junior", "Vinícius Júnior"), False)
        self.assertIs(run("PLAYER_CARDS", "player_player_cards_1_plus_nicolas_raskin", "Raskin, Nicolas"), True)
        self.assertEqual(run("PLAYER_CARDS", "player_player_cards_1_plus_luka_modric", "Luka Modric"), "PUSH")
        self.assertEqual(run("PLAYER_CARDS", "player_player_cards_1_plus_x", "Fulano Inexistente"), "NOT_SUPPORTED")
        # Faltas = solo cometidas (regla 60 de Bwin): 1 cometida + 1 recibida no llega a 2+, sí a 1+.
        # Remates por estadística de jugador (solo partidos a 90').
        fx = {**self.FX, "fixture": {"status": {"short": "FT"}},
              "players": [{"players": [{"player": {"id": 0}, "statistics": [{"games": {"minutes": 90},
                                                                              "fouls": {"committed": 1, "drawn": 1},
                                                                              "shots": {"total": None, "on": None}}]}]}]}
        f2 = MatchFacts(hg=2, ag=1, status="FT", players=ps.player_summary(fx))
        self.assertIs(settle_any("PLAYER_FOULS_COMMITTED", "player_player_fouls_committed_2_plus_n_raskin", hg=2, ag=1,
                                 facts=f2, literal="Nicolas Raskin"), False)
        self.assertIs(settle_any("PLAYER_FOULS_COMMITTED", "player_player_fouls_committed_1_plus_n_raskin", hg=2, ag=1,
                                 facts=f2, literal="Nicolas Raskin"), True)
        # 0 remates sin saber si le falta algún bloqueado: revisión a mano, no perdida (2026-12-29).
        self.assertEqual(settle_any("PLAYER_SHOTS", "player_player_shots_1_plus_n_raskin", hg=2, ag=1,
                                    facts=f2, literal="Nicolas Raskin"), "NOT_SUPPORTED")
        aet = MatchFacts(hg=2, ag=1, status="AET", players=ps.player_summary({**fx, "fixture": {"status": {"short": "AET"}}}))
        self.assertEqual(settle_any("PLAYER_SHOTS", "player_player_shots_1_plus_n_raskin", hg=2, ag=1,
                                    facts=aet, literal="Nicolas Raskin"), "NOT_SUPPORTED")
        self.assertEqual(settle_any("PLAYER_SCORER", "player_player_scorer_1_plus_kylian_mbappe", hg=2, ag=1,
                                    facts=MatchFacts(hg=2, ag=1, status="FT"), literal="Kylian Mbappé"),
                         "NOT_SUPPORTED")  # sin alineaciones


class PropModelFixesTest(unittest.TestCase):
    """2026-12-07: nulos de API-Football = 0, factor rival y parámetros ajustados fuera de muestra."""

    def tearDown(self) -> None:
        from bet_engine.markets import staking_and_policy as sp

        sp.PLAYER_PROPS_OVERRIDE = None

    def test_null_inside_present_block_is_zero(self) -> None:
        from bet_engine.context.hour_batch_players import stat_value

        self.assertEqual(stat_value({"goals": {"total": None}}, "goals", "total"), 0)
        self.assertEqual(stat_value({"goals": {"total": 2}}, "goals", "total"), 2)
        self.assertIsNone(stat_value({}, "shots", "total"))  # bloque ausente: sin dato

    def test_opponent_factor_shrinks_to_league(self) -> None:
        from bet_engine.context.hour_batch_players import opponent_factor_from_rows

        self.assertAlmostEqual(opponent_factor_from_rows([15.0] * 10, [10.0] * 40, 10.0, 1.0), 1.25)
        self.assertAlmostEqual(opponent_factor_from_rows([15.0] * 10, [10.0] * 40, 10.0, 0.5), 1.25 ** 0.5)
        self.assertEqual(opponent_factor_from_rows([], [10.0], 10.0, 1.0), 1.0)
        self.assertEqual(opponent_factor_from_rows([15.0], [10.0], 10.0, 0.0), 1.0)

    def test_params_drive_prior_shrink_scale_and_opponent(self) -> None:
        from bet_engine.markets import staking_and_policy as sp

        ev = _evidence([1, 1, 1, 1, 1, 1])
        sp.PLAYER_PROPS_OVERRIDE = {"families": {"PLAYER_SCORER": {"priors": {"F": 0.3, "DEFAULT": 0.1},
                                                                   "shrink_minutes": 900.0, "rate_scale": 1.0}}}
        strong = evaluate_player_prop_quant(ev, odd=2.0, market_family="PLAYER_SCORER")
        self.assertAlmostEqual(strong["shrunk_rate_per90"], round((6 + 0.3 * 10) / (540 + 900) * 90, 3), places=3)
        tough = evaluate_player_prop_quant({**ev, "opponent_factor": 0.8}, odd=2.0, market_family="PLAYER_SCORER")
        self.assertLess(tough["p_model"], strong["p_model"])
        self.assertEqual(tough["opponent_factor"], 0.8)


if __name__ == "__main__":
    unittest.main()
