"""Remates bloqueados que API-Football no reparte entre jugadores (2026-12-29)."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from bet_engine.context.hour_batch_players import missing_blocked_shots
from bet_engine.markets import player_settlement as ps
from bet_engine.markets import staking_and_policy as sp


def _fixture(total, shots, status="FT"):
    """Partido con `total` remates del equipo 1 y los remates de sus jugadores en `shots`."""
    def side(tid, base):
        return {"team": {"id": tid}, "startXI": [{"player": {"id": base + i, "name": f"N. {"Jugador" if tid == 1 else "Rival"}{chr(97 + i) * 3}"}}
                                                 for i in range(11)]}
    stats = [] if total is None else [{"team": {"id": 1}, "statistics": [{"type": "Total Shots", "value": total}]}]
    return {"fixture": {"status": {"short": status}}, "lineups": [side(1, 10), side(2, 40)], "events": [],
            "statistics": stats,
            "players": [{"team": {"id": 1}, "players": [
                {"player": {"id": 10 + i, "name": "x"},
                 "statistics": [{"games": {"minutes": 90}, "shots": {"total": n, "on": None}}]}
                for i, n in enumerate(shots)]}]}


class MissingShotsTests(unittest.TestCase):
    def test_compares_players_with_team_total(self) -> None:
        self.assertEqual(missing_blocked_shots(_fixture(10, [3, 2, None]), 1), 5)
        self.assertEqual(missing_blocked_shots(_fixture(5, [3, 2, None]), 1), 0)  # este partido ya los incluye
        self.assertIsNone(missing_blocked_shots(_fixture(None, [3, 2]), 1))
        self.assertIsNone(missing_blocked_shots(_fixture(4, [3, 2]), 1))  # incoherente: no se sabe


class SettlementTests(unittest.TestCase):
    def _settle(self, fx, threshold):
        return ps.settle("PLAYER_SHOTS", f"player_player_shots_{threshold}_plus_x", "Nico Jugadoraaa",
                         ps.player_summary(fx))

    def test_reached_line_wins_and_doubt_is_left_for_manual_review(self) -> None:
        fx = _fixture(4, [1, 2])  # falta 1 remate por repartir
        self.assertIs(self._settle(fx, 1), True)
        self.assertEqual(self._settle(fx, 2), ps.NOT_SUPPORTED)  # con el bloqueado llegaría
        self.assertIs(self._settle(fx, 3), False)  # ni con el bloqueado llega

    def test_complete_count_can_lose_and_unknown_cannot(self) -> None:
        self.assertIs(self._settle(_fixture(3, [1, 2]), 2), False)
        self.assertEqual(self._settle(_fixture(None, [1, 2]), 2), ps.NOT_SUPPORTED)

    def test_old_summary_without_the_field_never_loses(self) -> None:
        summary = ps.player_summary(_fixture(3, [1, 2]))
        del summary["shots_missing"]
        self.assertEqual(ps.settle("PLAYER_SHOTS", "player_player_shots_2_plus_x", "Nico Jugadoraaa", summary),
                         ps.NOT_SUPPORTED)


class ValuationTests(unittest.TestCase):
    def test_rate_uses_compensated_value_and_keeps_raw_hits(self) -> None:
        sample = [{"role": "STARTER", "minutes": 90, "value": 1, "position": "M",
                   "kickoff_utc": f"2026-10-{d:02d}T18:00:00+00:00"} for d in range(1, 9)]
        fixed = [{**g, "value_model": 1.36} for g in sample]
        def run(rows):
            return sp.evaluate_player_prop_quant({"sample": rows, "threshold_at_least": 1, "n_valid": 8}, odd=1.8,
                                                 market_family="PLAYER_SHOTS")
        raw, out = run(sample), run(fixed)
        self.assertAlmostEqual(raw["raw_rate_per90"], 1.0)
        self.assertAlmostEqual(out["raw_rate_per90"], 1.36)
        self.assertGreater(out["p_model"], raw["p_model"])
        self.assertEqual(out["recent_windows"]["last_5"]["hits"], raw["recent_windows"]["last_5"]["hits"])
        self.assertIn("REMATES_BLOQUEADOS_ESTIMADOS(8/8 partidos)", out["tactical_warnings"])

    def test_config_has_the_factor(self) -> None:
        with patch.object(sp, "PLAYER_PROPS_OVERRIDE", None):
            factor = sp.player_props_params()["families"]["PLAYER_SHOTS"]["blocked_factor"]
        self.assertTrue(1.2 < factor < 1.5)


if __name__ == "__main__":
    unittest.main()
