"""Complemento de temporada anterior en las estadísticas por partido (2026-12-06).

Con la temporada avanzada, los 20 partidos más recientes de un equipo grande son todos de esta
campaña (liga + copas): la misma liga no llena el cupo de estadísticas detalladas y remates,
faltas o córners se quedaban con 5-8 partidos por sede. Se completa con la misma liga de la
temporada anterior, sin tocar el histórico básico (goles) ni las copas, y solo si el régimen
sigue: mismo entrenador y >= 60 % de los titulares habituales de hoy ya fijos el año pasado.
"""

import unittest
from datetime import datetime, timedelta, timezone

import preselect_matches as p

NOW = datetime(2026, 12, 1, 20, tzinfo=timezone.utc)
LEAGUE, CUP = 39, 45


def _row(fid, days, league, season, home=2, away=3):
    return {"fixture": {"id": fid, "date": (NOW - timedelta(days=days)).isoformat(), "status": {"short": "FT"}},
            "teams": {"home": {"id": home}, "away": {"id": away}},
            "league": {"id": league, "season": season, "type": "League" if league == LEAGUE else "Cup",
                       "name": "Premier League" if league == LEAGUE else "FA Cup"},
            "goals": {"home": 1, "away": 0}}


def _season_rows(season):
    if season == 2026:  # 12 de liga + 8 de copa: llenan los 20 recientes.
        return ([_row(1000 + i, 3 + 7 * i, LEAGUE, 2026) for i in range(12)]
                + [_row(2000 + i, 5 + 7 * i, CUP, 2026) for i in range(8)])
    if season == 2025:  # temporada anterior, más antigua que todo lo de 2026.
        return [_row(3000 + i, 200 + 7 * i, LEAGUE, 2025) for i in range(15)]
    return []


def _fixture(league=LEAGUE, name="Premier League", category="DOMESTIC_LEAGUE"):
    return {"fixture_id": 99, "league_id": league, "season": 2026, "status": "NS", "home_id": 2, "away_id": 3,
            "kickoff_utc": (NOW + timedelta(hours=5)).isoformat(), "kickoff_madrid": (NOW + timedelta(hours=5)).isoformat(),
            "home": "Home", "away": "Away", "country": "England", "league": name, "gender": "M",
            "region": "EUROPE", "region_priority": 1, "competition_category": category}


ALL_ROWS = {r["fixture"]["id"]: r for season in (2026, 2025) for r in _season_rows(season)}
SQUAD_NOW = list(range(1, 12))


def _lineups(fid, coach_prior, squad_prior):
    prior = fid >= 3000
    coach = coach_prior if prior else 77
    squad = squad_prior if prior else SQUAD_NOW
    return [{"team": {"id": 2}, "coach": {"id": coach}, "formation": "4-3-3",
             "startXI": [{"player": {"id": pid}} for pid in squad]},
            {"team": {"id": 3}, "coach": {"id": 88}, "formation": "4-4-2",
             "startXI": [{"player": {"id": 100 + pid}} for pid in range(11)]}]


class FakeClient:
    """`coach_prior`/`squad_prior`: entrenador y titulares del local (id 2) en la temporada anterior;
    hoy dirige el 77 con SQUAD_NOW. `lineups=False` simula detalles sin alineación."""

    def __init__(self, coach_prior=77, squad_prior=SQUAD_NOW, lineups=True):
        self.calls = []
        self.coach_prior, self.squad_prior, self.lineups = coach_prior, squad_prior, lineups

    def get(self, route, params):
        self.calls.append((route, dict(params)))
        if route == "leagues":
            return [{"league": {"id": params["id"], "type": "League"}, "seasons": [{"year": 2026, "coverage": {
                "fixtures": {"statistics_fixtures": True}, "standings": True}}]}]
        if route == "standings":
            return []
        if "team" in params:
            return _season_rows(params["season"])
        if "ids" in params:
            out = []
            for x in params["ids"].split("-"):
                row = dict(ALL_ROWS[int(x)])
                if self.lineups:
                    row["lineups"] = _lineups(int(x), self.coach_prior, self.squad_prior)
                out.append(row)
            return out
        raise AssertionError((route, params))


class PriorSeasonDetailSupplementTest(unittest.TestCase):
    def test_select_detail_games_fills_cap_with_same_league_prior_season(self):
        recent = p.prepare_history(_season_rows(2026), 2, NOW, 20)
        prior = p.prepare_history(_season_rows(2025), 2, NOW, 200)
        selected, meta = p.select_detail_games(recent, LEAGUE, 2026, NOW, 20, prior_season_games=prior)
        self.assertEqual(meta["same_competition_selected_n"], 12)
        self.assertEqual(meta["prior_season_supplement_n"], 8)
        self.assertEqual(meta["policy"], "SAME_LEAGUE_WITH_PRIOR_SEASON_SUPPLEMENT")
        # Los más recientes de la temporada anterior primero.
        self.assertEqual(meta["prior_season_supplement_fixture_ids"][:2], [3000, 3001])
        # Nunca en copas: ahí manda el complemento de liga doméstica.
        _, cup_meta = p.select_detail_games(recent, LEAGUE, 2026, NOW, 20, allow_domestic_supplement=True,
                                            prior_season_games=prior)
        self.assertEqual(cup_meta["prior_season_supplement_n"], 0)

    def test_run_evaluator_requests_prior_season_details_without_touching_goal_history(self):
        client = FakeClient()
        report = p.run_evaluator({"schema_version": "1.0-major-leagues", "fixtures": [_fixture()]}, client, NOW,
                                 history_limit=20, detail_limit=20)
        match = report["matches"][0]
        sel = match["detail_selection"]["home"]
        # Mismo entrenador y mismo bloque: la temporada anterior entra.
        self.assertEqual((sel["same_competition_selected_n"], sel["prior_season_supplement_n"]), (12, 8))
        self.assertEqual(sel["prior_season_filter"]["decision"], "ACEPTADO_MISMO_REGIMEN")
        self.assertEqual(sel["prior_season_filter"]["squad_continuity"], 1.0)
        # Una sola consulta extra por temporada y equipo; los detalles de 2025 se piden con el resto.
        self.assertEqual(sum(1 for r, prm in client.calls if r == "fixtures" and prm.get("season") == 2025), 2)
        requested = {int(x) for r, prm in client.calls if "ids" in prm for x in prm["ids"].split("-")}
        self.assertTrue({3000, 3007} <= requested)
        # Observaciones: 20 recientes + 8 de la temporada anterior; el histórico básico sigue en 20.
        obs = match["statistical_observations"]["home"]
        self.assertEqual(len(obs), 28)
        self.assertEqual(match["home_evidence"]["history"]["completed_total"], 20)
        self.assertEqual(min(o["kickoff_utc"] for o in obs if o["season"] == 2026) >
                         max(o["kickoff_utc"] for o in obs if o["season"] == 2025), True)

    def _home_selection(self, client):
        report = p.run_evaluator({"schema_version": "1.0-major-leagues", "fixtures": [_fixture()]}, client, NOW,
                                 history_limit=20, detail_limit=20)
        match = report["matches"][0]
        return match["detail_selection"]["home"], match["statistical_observations"]["home"]

    def test_coach_change_drops_prior_season(self):
        sel, obs = self._home_selection(FakeClient(coach_prior=55))
        self.assertEqual(sel["prior_season_supplement_n"], 0)
        self.assertEqual(sel["prior_season_filter"]["decision"], "DESCARTADO_CAMBIO_DE_ENTRENADOR")
        self.assertEqual(sel["policy"], "SAME_LEAGUE_SEASON_FT_BEFORE_CUTOFF")
        self.assertEqual(len(obs), 20)

    def test_renewed_squad_drops_prior_season_even_with_same_coach(self):
        # Solo 5 de los 11 titulares de hoy ya eran fijos el año pasado: 45 % < 60 %.
        sel, obs = self._home_selection(FakeClient(squad_prior=list(range(1, 6)) + list(range(50, 56))))
        self.assertEqual(sel["prior_season_filter"]["decision"], "DESCARTADO_PLANTILLA_RENOVADA")
        self.assertEqual(sel["prior_season_filter"]["squad_continuity"], 0.455)
        self.assertEqual(len(obs), 20)

    def test_unverifiable_regime_drops_prior_season(self):
        sel, _ = self._home_selection(FakeClient(lineups=False))
        self.assertEqual(sel["prior_season_filter"]["decision"], "DESCARTADO_ENTRENADOR_ACTUAL_DESCONOCIDO")
        self.assertEqual(sel["prior_season_supplement_n"], 0)

    def test_cup_fixture_gets_no_prior_season_query(self):
        client = FakeClient()
        p.run_evaluator({"schema_version": "1.0-major-leagues",
                         "fixtures": [_fixture(CUP, "FA Cup", "DOMESTIC_CUP")]}, client, NOW,
                        history_limit=20, detail_limit=20)
        self.assertFalse(any(r == "fixtures" and prm.get("season") == 2025 for r, prm in client.calls))


if __name__ == "__main__":
    unittest.main()
