"""Artefactos de calibración de GOALS_TEAM, BTTS y familias de conteo; nivel por sede y liga (2026-12-07)."""

from datetime import datetime, timezone
from unittest import TestCase

from bet_engine.markets.calibration_accreditation import REPO_ROOT, _level_from_metrics, _validate_artifact
from tools import generate_family_calibration as gfc


class FamilyCalibrationTest(TestCase):
    def test_team_goals_probabilities_follow_poisson(self):
        self.assertAlmostEqual(gfc._poisson_over(1.0, 0), 1 - 0.36787944, places=6)
        rows = gfc.predictions("GOALS_TEAM", [{"fixture_id": "1", "kickoff_utc": "x", "lh": 1.5, "la": 1.0,
                                               "hg": 2.0, "ag": 0.0}])
        self.assertEqual(len(rows), 6)  # 2 equipos x 3 líneas
        self.assertEqual([r[3] for r in rows], [1, 1, 0, 0, 0, 0])

    def test_oos_n_counts_fixtures_not_selections(self):
        rows = [(str(f), f"S{k}", 0.5, (f + k) % 2) for f in range(40) for k in range(3)]
        m = gfc.metrics(rows)
        self.assertEqual((m["oos_n"], m["oos_selections"]), (40, 120))

    def test_generated_artifacts_are_valid_and_respect_thresholds(self):
        now = datetime.now(timezone.utc)
        for family in ("BTTS", *gfc.COUNT_FAMILIES):
            doc = gfc.build_artifact(family, now=now)
            self.assertIsNone(_validate_artifact(doc, now, REPO_ROOT), family)
            level, _, _ = _level_from_metrics(doc, None)
            # < 500 partidos -> sin acreditar; no se cuenta cada línea como una prueba.
            expected = "NO_ACREDITADA" if doc["aggregate"]["oos_n"] < 500 else level
            self.assertEqual(level, expected)


class LeagueSeasonTargetsTest(TestCase):
    def test_lists_finished_fixtures_without_halves_in_date_order(self):
        from types import SimpleNamespace

        from tools import fetch_half_stats as fhs

        def fx(fid, date, status):
            return {"fixture": {"id": fid, "date": date, "status": {"short": status}}}

        class Client:
            def get(self, endpoint, **params):
                if params["league"] == 99:
                    raise RuntimeError("CACHE_MISS_OFFLINE")
                return SimpleNamespace(response=[fx(3, "2026-03-01", "FT"), fx(1, "2026-01-01", "FT"),
                                                 fx(2, "2026-02-01", "NS"), fx(4, "2026-04-01", "AET")])

        plan = fhs.league_season_targets(Client(), [(71, 2026), (99, 2026)], have={3})
        self.assertEqual(plan["por_liga"], {"71:2026": [1, 4]})
        self.assertEqual(plan["sin_lista"], ["99:2026"])
        self.assertEqual(fhs.parse_league_season("71:2026"), (71, 2026))


class CountLevelTest(TestCase):
    def tearDown(self):
        from bet_engine.modeling import distributions

        distributions.COUNT_LEVEL_OVERRIDE = None

    def test_factors_combine_venue_and_league(self):
        from bet_engine.modeling import distributions

        distributions.COUNT_LEVEL_OVERRIDE = {"corners": {"home": 1.1, "away": 0.9, "leagues": {71: 1.05}}}
        fh, fa = distributions.count_level_factors("corners", 71)
        self.assertAlmostEqual(fh, 1.155)
        self.assertAlmostEqual(fa, 0.945)
        self.assertEqual(distributions.count_level_factors("corners", 999), (1.1, 0.9))
        self.assertEqual(distributions.count_level_factors("cards", 71), (1.0, 1.0))  # sin bloque: sin cambio

    def test_fit_venue_ratios_and_shrunk_league_factor(self):
        from tools import evaluate_count_level as ev

        train = [{"league_id": 7, "lambda_home": 5.0, "lambda_away": 5.0, "actual_home": 6.0,
                  "actual_away": 4.0, "actual_total": 11.0}] * 50
        out = ev.fit(train)
        self.assertEqual((out["home"], out["away"]), (1.2, 0.8))
        self.assertEqual(out["leagues"]["7"]["factor"], 1.05)  # 1 + 50/(50+50) x (11/10 - 1)
        self.assertEqual(ev.fit(train[:10])["leagues"], {})  # menos de MIN_LEAGUE_N partidos: sin factor
