"""Fuerza del rival (bet_engine/modeling/opponent_strength.py, 2026-12-06): los remates contra el
colista no valen lo mismo que contra un buen equipo, y "venir fuerte" contra rivales flojos no es
venir fuerte."""

import hashlib
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bet_engine.context.observation_store import HistoricalTeamMatch, MatchObservationBundle
from bet_engine.modeling.distributions import CoherentMatchModeler
from bet_engine.modeling.opponent_strength import (
    adjust_metrics,
    league_strength_table,
    opponent_profile,
    team_adjusted_form,
)
from bet_engine.modeling.tactical_enhancements import enhance_match_model

ROOT = Path(__file__).resolve().parents[1]
BASE = datetime(2026, 11, 1, 18, 0, tzinfo=timezone.utc)
WEAK, STRONG = 901, 902  # el colista concede 3 por partido; el líder, 0,5


def _standings():
    rows = [{"rank": 1, "team": {"id": STRONG}, "points": 30, "all": {"played": 12, "goals": {"for": 30, "against": 6}}},
            {"rank": 20, "team": {"id": WEAK}, "points": 5, "all": {"played": 12, "goals": {"for": 8, "against": 36}}}]
    rows += [{"rank": 2 + i, "team": {"id": 910 + i}, "points": 17, "all": {"played": 12, "goals": {"for": 16, "against": 16}}}
             for i in range(8)]
    return [{"league": {"id": 140, "season": 2026, "standings": [rows]}}]


TABLE = league_strength_table(_standings(), 140, 2026)


def _match(fid, team, opp, days, shots, venue="HOME"):
    ko = BASE - timedelta(days=days)
    own = {"goals": 1.0, "goals_h1": 0.0, "corners": 5.0, "yellow": 2.0, "red": 0.0, "shots": float(shots),
           "on_target": 5.0, "fouls": 11.0}
    conceded = {"goals": 1.0, "goals_h1": 0.0, "corners": 4.0, "yellow": 2.0, "red": 0.0, "shots": 10.0,
                "on_target": 3.0, "fouls": 12.0}
    return HistoricalTeamMatch(
        fixture_id=fid, team_id=team, opponent_id=opp, kickoff_utc=ko.isoformat(),
        available_at_utc=(ko + timedelta(hours=3)).isoformat(), league_id=140, league_name="LaLiga", season=2026,
        competition_stratum="DOMESTIC_LEAGUE", venue=venue, status="FT", coach_id=None, coach_name=None,
        red_card_distortion=False, own_metrics=own, conceded_metrics=conceded, has_detailed_stats=True, source="test")


def _bundle(home_opps):
    home = tuple(_match(100 + i, 1, opp, i + 3, 20, "HOME" if i % 2 else "AWAY") for i, opp in enumerate(home_opps))
    away = tuple(_match(200 + i, 2, 910 + (i % 8), i + 3, 12, "AWAY" if i % 2 else "HOME") for i in range(10))
    return MatchObservationBundle(
        event_id="e", fixture_id=1, league_id=140, season=2026, kickoff_utc=BASE.isoformat(),
        cutoff_utc=(BASE - timedelta(hours=1)).isoformat(), home_id=1, away_id=2, home_name="Barça", away_name="B",
        home_matches=home, away_matches=away, facts=(), contextual_evidence=(), rejected_records=(),
        windows={}, source_sha256="0" * 64)


class OpponentStrengthTest(unittest.TestCase):
    def test_table_and_profiles(self):
        self.assertEqual(len(TABLE["teams"]), 10)
        weak, strong = opponent_profile(TABLE, WEAK), opponent_profile(TABLE, STRONG)
        self.assertGreater(weak["defense_leniency"], 1.4)   # concede mucho más que la media
        self.assertLess(strong["defense_leniency"], 0.75)
        self.assertIsNone(opponent_profile(TABLE, 12345))  # fuera de la tabla: sin ajuste
        self.assertIsNone(league_strength_table(_standings()[0:0], 140, 2026))

    def test_shots_against_weak_side_count_less(self):
        own, _ = adjust_metrics({"shots": 20.0, "goals": 3.0}, {"shots": 8.0}, opponent_profile(TABLE, WEAK))
        self.assertLess(own["shots"], 17.0)
        self.assertEqual(own["goals"], 3.0)  # goles intactos: su modelo está calibrado

    def test_model_discounts_volume_built_against_weak_teams(self):
        vs_weak, vs_mixed = _bundle([WEAK] * 10), _bundle([910 + (i % 8) for i in range(10)])
        weak_model = enhance_match_model(vs_weak, CoherentMatchModeler.build_model(vs_weak), opponent_strength=TABLE)
        mixed_model = enhance_match_model(vs_mixed, CoherentMatchModeler.build_model(vs_mixed), opponent_strength=TABLE)
        raw_weak = enhance_match_model(vs_weak, CoherentMatchModeler.build_model(vs_weak))
        # Mismos 20 remates por partido: contra el colista valen menos que contra rivales medios.
        self.assertLess(weak_model.families["SHOTS"].lambda_home, mixed_model.families["SHOTS"].lambda_home - 1.0)
        self.assertLess(weak_model.families["SHOTS"].lambda_home, raw_weak.families["SHOTS"].lambda_home - 1.0)
        self.assertTrue(any("OPPONENT_STRENGTH_ADJUSTED" in w for w in weak_model.families["SHOTS"].warnings))
        # Goles y faltas no se tocan.
        self.assertEqual(weak_model.families["GOALS_FT"].lambda_home, raw_weak.families["GOALS_FT"].lambda_home)
        self.assertEqual(weak_model.families["FOULS"].lambda_home, raw_weak.families["FOULS"].lambda_home)

    def test_form_flags_soft_schedule(self):
        def obs(i, opp, shots):
            return {"season": 2026, "opponent_id": opp, "kickoff_utc": (BASE - timedelta(days=i)).isoformat(),
                    "own": {"shots": shots, "goals": 1, "on_target": 4}, "conceded": {"shots": 10, "goals": 1, "on_target": 3}}
        # Últimos 6 contra el colista con 18 remates; antes, 14 contra rivales medios.
        rows = [obs(i, WEAK, 18) for i in range(6)] + [obs(10 + i, 910 + i % 8, 14) for i in range(8)]
        form = team_adjusted_form(rows, TABLE)
        self.assertEqual(form["calendario_reciente"]["lectura"], "RIVALES_FLOJOS")
        shots = form["metrics"]["remates_a_favor"]
        # En crudo parece una mejora (+29 %); ajustado por rival no lo es.
        self.assertEqual(shots["lectura"], "ESTABLE")
        self.assertGreater(shots["recientes_crudo"], 17)
        self.assertEqual(team_adjusted_form(rows[:5], TABLE)["status"], "MUESTRA_CORTA")
        self.assertEqual(team_adjusted_form(rows, None)["status"], "SIN_TABLA_DE_FUERZA")

    def test_goals_calibration_artifact_still_matches_code(self):
        artifact = json.loads((ROOT / "config/calibration/goals_ft_domestic_league.json").read_text(encoding="utf-8"))
        for rel, sha in artifact["code_hashes"].items():
            self.assertEqual(hashlib.sha256((ROOT / rel).read_bytes()).hexdigest(), sha, rel)


if __name__ == "__main__":
    unittest.main()
