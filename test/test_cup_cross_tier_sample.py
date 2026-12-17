"""Copa entre categorías (2026-12-15, lote de las 20:00: Zaragoza–Barcelona salía con 0 señales,
0 familias y ficha INSUFICIENTE). Un equipo de una liga sin alineaciones ni estadísticas en
API-Football no debe tumbar el partido cuando el rival tiene muestra completa."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

import prematch_tactical_signal_engine as e
from bet_engine.context.match_dossier import sufficiency

CUTOFF = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)
FIXTURE = {"fixture_id": 1, "home": "Zaragoza", "away": "Barcelona", "home_id": 732, "away_id": 529,
           "league_id": 143, "season": 2026}


def _obs(team_id, league_id, i, *, stats):
    own = {"goals": 2.0, **({"corners": 5.0 + i % 3, "shots": 18.0 + i % 4, "fouls": 11.0} if stats else {})}
    con = {"goals": 1.0, **({"corners": 3.0 + i % 2, "shots": 9.0 + i % 3, "fouls": 12.0} if stats else {})}
    return {"fixture_id": team_id * 100 + i, "team_id": team_id, "opponent_id": 900 + i,
            "kickoff_utc": (CUTOFF - timedelta(days=4 * (i + 1))).isoformat(), "league_id": league_id,
            "season": 2026, "venue": "HOME" if i % 2 else "AWAY", "status": "FT",
            "supplement_source": "DOMESTIC_LEAGUE_SUPPLEMENT", "own": own, "conceded": con}


def _observations():
    return {"home": [_obs(732, 436, i, stats=False) for i in range(12)],   # Primera RFEF: solo goles
            "away": [_obs(529, 140, i, stats=True) for i in range(12)]}    # LaLiga: todo


class OneSidedSignalTest(TestCase):
    def test_signal_uses_the_side_with_data_instead_of_zero(self):
        sig = e.build_signal(FIXTURE, "away", "corners", _observations(), [])
        self.assertEqual(sig["one_sided"], "OWN_ONLY")
        self.assertGreater(sig["components"]["sample"], 0)  # 12 × 0,35 (peso del complemento en córners)
        self.assertNotEqual(sig["status"], "INSUFFICIENT_DATA")
        self.assertEqual(sig["confidence_level"], "LIMITED_DESCRIPTIVE")
        self.assertTrue(any(c.startswith("ONE_SIDED_SAMPLE") for c in sig["limitations"]))

        home = e.build_signal(FIXTURE, "home", "shots", _observations(), [])
        self.assertEqual(home["one_sided"], "RIVAL_CONCEDED_ONLY")

    def test_cross_tier_disagreement_is_not_a_contradiction(self):
        sig = e.build_signal(FIXTURE, "away", "goals", _observations(), [])
        self.assertIsNone(sig["one_sided"])
        self.assertTrue(sig["cross_tier"])
        self.assertNotIn("OWN_PRODUCTION_VS_RIVAL_CONCESSION_DISAGREE", sig["contradictions"])
        self.assertIn("CROSS_TIER_OWN_VS_CONCEDED_NOT_COMPARABLE", sig["limitations"])

    def test_same_league_both_sides_keeps_the_classic_cross(self):
        obs = {"home": [_obs(732, 140, i, stats=True) for i in range(12)],
               "away": [_obs(529, 140, i, stats=True) for i in range(12)]}
        sig = e.build_signal(FIXTURE, "away", "corners", obs, [])
        self.assertIsNone(sig["one_sided"])
        self.assertFalse(sig["cross_tier"])

    def test_both_sides_thin_stays_insufficient(self):
        obs = {"home": [_obs(732, 436, i, stats=False) for i in range(12)],
               "away": [_obs(529, 140, i, stats=False) for i in range(12)]}
        sig = e.build_signal(FIXTURE, "away", "corners", obs, [])
        self.assertIsNone(sig["one_sided"])
        self.assertEqual(sig["status"], "INSUFFICIENT_DATA")


def _view(i, *, detail, friendly=False):
    return {"comp_kind": "AMISTOSO" if friendly else "LIGA", "gf": 1, "ga": 0, "ht_gf": 0, "ht_ga": 0,
            "has_events": True, "has_lineup": detail, "has_stats": detail}


class CupResultsOnlySufficiencyTest(TestCase):
    def test_cup_lower_tier_side_with_results_is_limited_not_insufficient(self):
        home = [_view(i, detail=False) for i in range(18)] + [_view(i, detail=False, friendly=True) for i in range(2)]
        away = [_view(i, detail=True) for i in range(20)]
        s = sufficiency(home, away, cup=True)
        self.assertEqual(s["status"], "LIMITADA_SOLO_RESULTADOS")
        self.assertEqual(s["results_only_sides"], ["home"])
        self.assertEqual(s["counts"]["home"]["official_with_results"], 18)

    def test_league_match_keeps_the_old_rule(self):
        home = [_view(i, detail=False) for i in range(18)]
        away = [_view(i, detail=True) for i in range(20)]
        self.assertEqual(sufficiency(home, away)["status"], "INSUFICIENTE")

    def test_cup_with_both_sides_thin_stays_insufficient(self):
        home = [_view(i, detail=False) for i in range(18)]
        away = [_view(i, detail=False) for i in range(18)]
        self.assertEqual(sufficiency(home, away, cup=True)["status"], "INSUFICIENTE")

    def test_cup_side_with_few_results_stays_insufficient(self):
        home = [_view(i, detail=False) for i in range(4)]
        away = [_view(i, detail=True) for i in range(20)]
        self.assertEqual(sufficiency(home, away, cup=True)["status"], "INSUFICIENTE")


class CupStrengthFromDomesticLeagueTest(TestCase):
    """En copa no hay tabla de la competición de hoy: el reparto TOP/MEDIO/BAJO y la forma ajustada
    salen de la tabla de liga de cada equipo."""

    @staticmethod
    def _entry(team, rank, played=10, gf=15, ga=10, points=15):
        return {"team": {"id": team}, "rank": rank, "points": points,
                "all": {"played": played, "goals": {"for": gf, "against": ga}}}

    def test_dossier_buckets_rivals_by_each_teams_league(self):
        from test_match_dossier import _row
        from bet_engine.context import match_dossier as md

        home, away = 10, 20
        # Liga del local (436): rivales 31 (1.º de 6) y 36 (6.º de 6).
        rows = [_row(100 + i, f"2026-11-{i + 1:02d}", home, 31 if i % 2 else 36, (1, 0), league_id=436) for i in range(8)]
        rows += [_row(200 + i, f"2026-11-{i + 1:02d}", away, 41, (3, 0), league_id=140) for i in range(8)]
        by_id = {r["fixture"]["id"]: r for r in rows}
        hist = {"home": [r["fixture"]["id"] for r in rows if r["fixture"]["id"] < 200],
                "away": [r["fixture"]["id"] for r in rows if r["fixture"]["id"] >= 200]}
        dom = {"home": {"league": "Primera RFEF", "league_id": 436, "season": 2026,
                        "groups": [[self._entry(t, r) for r, t in enumerate((31, home, 33, 34, 35, 36), 1)]]},
               "away": {"league": "La Liga", "league_id": 140, "season": 2026,
                        "groups": [[self._entry(t, r) for r, t in enumerate((away, 42, 43, 44, 45, 41), 1)]]}}
        target = {"fixture_id": 1, "home_id": home, "away_id": away, "league_id": 143, "league": "Copa del Rey",
                  "kickoff_utc": "2026-12-15T20:00:00+00:00"}
        d = md.build_dossier(target, by_id, hist, domestic_standings=dom)
        h, a = d["sides"]["home"], d["sides"]["away"]
        self.assertEqual(h["rank_now"], 2)
        self.assertTrue(h["strength_source"].startswith("LIGA_DOMESTICA"))
        self.assertEqual((h["vs_opponent_strength_now"]["TOP"]["n"], h["vs_opponent_strength_now"]["BAJO"]["n"]), (4, 4))
        self.assertEqual(a["vs_opponent_strength_now"]["BAJO"]["n"], 8)
        self.assertIn("Copa: puesto del rival", d["standings_note"])
        self.assertIn("en su liga (La Liga)", md.render_markdown(d))

    def test_adjusted_form_uses_domestic_table_only_without_engine_table(self):
        import prematch_hour_batch as hb

        teams = [self._entry(t, r, gf=10 + r, ga=20 - r) for r, t in enumerate(range(50, 62), 1)]
        dom = {"home": {"league": "Primera RFEF", "league_id": 436, "season": 2026, "groups": [teams]}}
        out = hb._adjusted_form({"opponent_strength": None, "statistical_observations": {"home": [], "away": []}}, dom)
        self.assertEqual(out["home"]["tabla"], "LIGA_DOMESTICA: Primera RFEF")
        self.assertEqual(out["home"]["status"], "MUESTRA_CORTA")
        self.assertEqual(out["away"]["status"], "SIN_TABLA_DE_FUERZA")
