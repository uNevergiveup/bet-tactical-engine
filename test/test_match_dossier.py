"""Ficha profunda del partido (bet_engine/context/match_dossier.py) y liquidación paper con
marcadores pedidos a API-Football (bet_engine/ledger/paper_settlement.py)."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from bet_engine.context import match_dossier as md
from bet_engine.ledger import paper_settlement as ps

HOME, AWAY = 10, 20


def _row(fid, date, home, away, ft, ht=(0, 0), events=(), city="Lima", coach_home=(1, "Coach A"),
         coach_away=(2, "Coach B"), stats=True, formation=("4-4-2", "4-3-3"), league_id=281, status="FT"):
    row = {
        "fixture": {"id": fid, "date": f"{date}T20:00:00+00:00", "status": {"short": status},
                    "venue": {"city": city}},
        "league": {"id": league_id, "name": "Liga", "round": "R1"},
        "teams": {"home": {"id": home, "name": f"T{home}"}, "away": {"id": away, "name": f"T{away}"}},
        "goals": {"home": ft[0], "away": ft[1]},
        "score": {"fulltime": {"home": ft[0], "away": ft[1]}, "halftime": {"home": ht[0], "away": ht[1]}},
        "events": [
            {"type": t, "detail": d, "time": {"elapsed": m, "extra": None}, "team": {"id": team}}
            for (t, d, m, team) in events
        ],
        "lineups": [
            {"team": {"id": home}, "formation": formation[0], "coach": {"id": coach_home[0], "name": coach_home[1]},
             "startXI": []},
            {"team": {"id": away}, "formation": formation[1], "coach": {"id": coach_away[0], "name": coach_away[1]},
             "startXI": []},
        ],
        "players": [],
        "statistics": [
            {"team": {"id": home}, "statistics": [{"type": "Total Shots", "value": 20}, {"type": "Ball Possession", "value": "60%"},
                                                  {"type": "Shots on Goal", "value": 6}, {"type": "expected_goals", "value": "1.9"},
                                                  {"type": "Corner Kicks", "value": 7}]},
            {"team": {"id": away}, "statistics": [{"type": "Total Shots", "value": 5}, {"type": "Ball Possession", "value": "40%"},
                                                  {"type": "Shots on Goal", "value": 1}, {"type": "expected_goals", "value": "0.4"},
                                                  {"type": "Corner Kicks", "value": 2}]},
        ] if stats else [],
    }
    return row


class MatchViewTest(TestCase):
    def test_match_view_timeline_reds_and_own_goal_convention(self):
        # 1-1: gol local 10', autogol de un jugador local en el 70' (cuenta para el visitante), roja visitante 30'.
        row = _row(1, "2026-11-01", HOME, AWAY, (1, 1), ht=(1, 0), events=[
            ("Goal", "Normal Goal", 10, HOME), ("Card", "Red Card", 30, AWAY), ("Goal", "Own Goal", 70, HOME)])
        view = md.match_view(row, HOME)
        assert view["timeline_status"] == "OK"
        assert [s for _, s in view["timeline"]] == ["own", "opp"]
        assert view["reds"] == [(30.0, "opp")]
        assert view["score_60"] == [1, 0]
        assert "ROJA_TEMPRANA_RIVAL" in view["tags"]
        assert "DEJA_ESCAPAR_VENTAJA" in view["tags"]
        assert "DOMINIO_SIN_PREMIO" in view["tags"]  # 20 tiros contra 5 y no ganó


    def test_match_view_skips_unfinished_and_extra_time_goals(self):
        assert md.match_view(_row(2, "2026-11-01", HOME, AWAY, (0, 0), status="NS"), HOME) is None
        row = _row(3, "2026-11-01", HOME, AWAY, (1, 1), events=[
            ("Goal", "Normal Goal", 20, HOME), ("Goal", "Normal Goal", 80, AWAY), ("Goal", "Normal Goal", 105, HOME)],
            status="AET")
        view = md.match_view(row, HOME)
        assert len(view["timeline"]) == 2 and view["timeline_status"] == "OK"


    def test_phantom_goal_after_var_cancel_is_dropped(self):
        # Barcelona–Celta 2026-12-05 (4-1, 1-0 al descanso): penalti anulado por el VAR en el 4' y un
        # "gol" sin jugador en el 5'. Antes la ficha daba 5 goles locales y 3-0 al 60'.
        row = _row(4, "2026-12-05", HOME, AWAY, (4, 1), ht=(1, 0))
        named = lambda m, team, who: {"type": "Goal", "detail": "Normal Goal", "time": {"elapsed": m, "extra": None},
                                      "team": {"id": team}, "player": {"name": who}}  # noqa: E731
        row["events"] = [
            {"type": "Var", "detail": "Penalty cancelled", "time": {"elapsed": 4, "extra": None},
             "team": {"id": HOME}, "player": {"name": "Adeyemi"}},
            {"type": "Goal", "detail": "Normal Goal", "time": {"elapsed": 5, "extra": None},
             "team": {"id": HOME}, "player": {"name": None}},
            named(42, HOME, "Gavi"), named(57, HOME, "Gordon"), named(68, HOME, "Raphinha"),
            named(81, HOME, "Raphinha"), named(89, AWAY, "Swedberg")]
        view = md.match_view(row, HOME)
        assert view["timeline_status"] == "OK_GOL_ANULADO_DESCARTADO"
        assert len(view["timeline"]) == 5
        assert view["score_60"] == [2, 0]

    def test_timeline_that_does_not_match_score_is_not_used(self):
        row = _row(5, "2026-11-01", HOME, AWAY, (2, 0), events=[("Goal", "Normal Goal", 20, HOME)])
        view = md.match_view(row, HOME)
        assert view["timeline_status"] == "NO_CUADRA_CON_MARCADOR"
        assert view["timeline"] is None and view["score_60"] is None

    def test_altitude_lookup_is_accent_insensitive(self):
        assert md.city_altitude("Huancayo") == 3259
        assert md.city_altitude("Bogotá") == 2640
        assert md.city_altitude("Lima") is None


def _history(team, n, start_day=1, **kw):
    rows = []
    for i in range(n):
        opp = 100 + i
        home, away = (team, opp) if i % 2 == 0 else (opp, team)
        rows.append(_row(1000 * team + i, f"2026-10-{start_day + i:02d}", home, away, (1, 0),
                         events=[("Goal", "Normal Goal", 15, home)], **kw))
    return rows


class DossierBuildTest(TestCase):
    def test_build_dossier_flags_altitude_coach_change_and_sufficiency(self):
        home_rows = _history(HOME, 12, city="Huancayo")
        away_rows = _history(AWAY, 12)
        # Cambio de técnico en el equipo visitante: los 4 más antiguos con otro entrenador.
        for i, r in enumerate(away_rows):
            for block in r["lineups"]:
                if block["team"]["id"] == AWAY:
                    block["coach"] = {"id": 99, "name": "Old Coach"} if i < 4 else {"id": 2, "name": "Coach B"}
        rows = {r["fixture"]["id"]: r for r in home_rows + away_rows}
        hist = {"home": [r["fixture"]["id"] for r in reversed(home_rows)],
                "away": [r["fixture"]["id"] for r in reversed(away_rows)]}
        target = {"fixture_id": 1, "home": "Local", "away": "Visita", "home_id": HOME, "away_id": AWAY,
                  "kickoff_utc": "2026-12-05T01:30:00+00:00", "league_id": 281}
        standings = [[{"team": {"id": 100 + i}, "rank": i + 1} for i in range(18)]]
        injuries = [{"team": {"id": HOME}, "player": {"id": 5, "name": "X", "type": "Missing Fixture", "reason": "Injury"}}]
        d = md.build_dossier(target, rows, hist, standings=standings, injuries=injuries,
                             target_row={"fixture": {"venue": {"city": "Lima"}}}, now_utc="2026-12-04T00:00:00+00:00")
        assert d["sufficiency"]["status"] == "SUFICIENTE"
        flags = " ".join(d["context_flags"])
        assert "HOME_JUEGA_EN_CASA_EN_ALTITUD_3259M_PERO_HOY_NO" in flags
        assert "AWAY_CAMBIO_DE_ENTRENADOR" in flags
        assert d["sides"]["away"]["coach_regime"]["matches"] == 8
        assert d["sides"]["away"]["current_coach_only"]["n"] == 8
        assert d["sides"]["home"]["vs_opponent_strength_now"]["TOP"]["n"] >= 1
        assert d["absences"]["home"][0]["is_regular"] is False
        text = md.render_markdown(d)
        assert "Suficiencia de datos: SUFICIENTE" in text and "| Fecha |" in text

    def test_friendlies_shown_apart_and_cups_count_as_official(self):
        # Decisión del usuario (2026-12-08): copas y continentales cuentan; los amistosos no se tiran,
        # salen aparte y fuera de las medias.
        home_rows = _history(HOME, 10)
        home_rows[-1]["league"] = {"id": 667, "name": "Friendlies Clubs", "type": "Friendly"}
        home_rows[-1]["goals"] = {"home": 0, "away": 7}  # aquí el local de hoy juega fuera
        home_rows[-1]["score"]["fulltime"] = {"home": 0, "away": 7}
        home_rows[-2]["league"] = {"id": 20, "name": "CAF Confederation Cup", "type": "Cup"}
        away_rows = _history(AWAY, 10)
        rows = {r["fixture"]["id"]: r for r in home_rows + away_rows}
        hist = {"home": [r["fixture"]["id"] for r in reversed(home_rows)],
                "away": [r["fixture"]["id"] for r in reversed(away_rows)]}
        target = {"fixture_id": 1, "home": "Local", "away": "Visita", "home_id": HOME, "away_id": AWAY,
                  "kickoff_utc": "2026-12-05T01:30:00+00:00", "league_id": 281}
        d = md.build_dossier(target, rows, hist, now_utc="2026-12-04T00:00:00+00:00")
        home = d["sides"]["home"]
        assert home["by_competition_kind"] == {"LIGA": 8, "CONTINENTAL": 1, "AMISTOSO": 1}
        assert home["friendlies"]["n"] == 1 and home["friendlies"]["gf"] == 7
        assert home["cups_and_continental"]["n"] == 1
        assert home["windows"]["last_10"]["n"] == 9 and home["windows"]["last_10"]["gf"] < 2
        assert len(home["matches"]) == 10  # siguen en la tabla
        assert "HOME_AMISTOSOS_EN_MUESTRA_1" in " ".join(d["context_flags"])
        text = md.render_markdown(d)
        assert "(AMISTOSO)" in text and "- Amistosos (aparte" in text

    def test_same_coach_under_two_api_ids_is_not_a_coach_change(self):
        assert md.same_coach("Fabian Bustos", "F. Bustos")
        assert not md.same_coach("Fabian Bustos", "Hector Cuper")
        assert not md.same_coach("J. Perez", "M. Perez")
        home_rows = _history(HOME, 12)
        away_rows = _history(AWAY, 12)
        for i, r in enumerate(away_rows):
            for block in r["lineups"]:
                if block["team"]["id"] == AWAY:  # API-Football duplica al técnico con otro id y nombre abreviado
                    block["coach"] = {"id": 77, "name": "R. Pellejero"} if i % 3 else {"id": 78, "name": "Richard Pellejero"}
        rows = {r["fixture"]["id"]: r for r in home_rows + away_rows}
        hist = {"home": [r["fixture"]["id"] for r in reversed(home_rows)],
                "away": [r["fixture"]["id"] for r in reversed(away_rows)]}
        target = {"fixture_id": 1, "home": "Local", "away": "Visita", "home_id": HOME, "away_id": AWAY,
                  "kickoff_utc": "2026-12-05T01:30:00+00:00", "league_id": 281}
        target_row = {"fixture": {"venue": {"city": "Lima"}}, "league": {"round": "Semi-finals"}}
        d = md.build_dossier(target, rows, hist, target_row=target_row, now_utc="2026-12-04T00:00:00+00:00")
        flags = " ".join(d["context_flags"])
        assert "AWAY_CAMBIO_DE_ENTRENADOR" not in flags
        regime = d["sides"]["away"]["coach_regime"]
        assert regime["current"] == "Richard Pellejero" and regime["matches"] == 12
        assert "FASE_ELIMINATORIA_HOY: Semi-finals" in flags
        assert "dirige toda la muestra" in md.render_markdown(d)

    def test_reversed_name_and_single_outlier_are_not_a_coach_change(self):
        assert md.same_coach("Luis Filipe", "Filipe Luís")
        assert not md.same_coach("Luis Filipe", "Luis Enrique")
        views = [{"date": f"2026-11-{30 - i:02d}", "coach": "Marcel Koller"} for i in range(10)]
        views[4] = {"date": views[4]["date"], "coach": "Olaf Janssen"}
        regime = md._coach_regime(views)
        assert regime["status"] == "ESTABLE_EN_MUESTRA" and regime["matches"] == 10
        assert regime["anomalous_coach_entries"] == [{"date": views[4]["date"], "coach": "Olaf Janssen"}]
        # Un cambio real (dos o más partidos del anterior) sigue detectándose.
        views[5] = {"date": views[5]["date"], "coach": "Olaf Janssen"}
        views[6] = {"date": views[6]["date"], "coach": "Olaf Janssen"}
        views[7:] = [{"date": v["date"], "coach": "Olaf Janssen"} for v in views[7:]]
        regime = md._coach_regime(views)
        assert regime["status"] == "CAMBIO_EN_MUESTRA" and regime["matches"] == 4
        assert regime["previous"] == "Olaf Janssen"
        # Un técnico nuevo con un solo partido, el más reciente, no se toma por anomalía.
        debut = [{"date": "2026-12-01", "coach": "Nuevo Tecnico"}] + [
            {"date": f"2026-11-{20 - i:02d}", "coach": "Marcel Koller"} for i in range(5)]
        regime = md._coach_regime(debut)
        assert regime["current"] == "Nuevo Tecnico" and regime["matches"] == 1


    def test_absence_certainty_and_with_without_splits(self):
        assert md.absence_certainty("Missing Fixture", "Red Card") == "CASI_SEGURA"
        assert md.absence_certainty("Missing Fixture", "Loan Agreement") == "CASI_SEGURA"
        assert md.absence_certainty("Missing Fixture", "Hamstring Injury") == "PROBABLE"
        assert md.absence_certainty("Questionable", "Ankle Injury") == "DUDA"
        star, mate = 10, 20
        views = []
        for i in range(8):
            starters = [(mate, "Mate", "F")] + ([(star, "Star", "F")] if i >= 3 else [])
            views.append({"fixture_id": 100 + i, "result": "W", "gf": 1 if i < 3 else 3, "ga": 1, "xg": 1.0,
                          "xg_opp": 1.0, "shots": 10, "corners": 5, "corners_opp": 4, "starters": starters})
        absent = [{"player": "Star", "player_id": star, "certainty": "PROBABLE"}]
        team = md.absence_team_splits(views, absent)[0]
        assert (team["with"]["n"], team["without"]["n"], team["status"]) == (5, 3, "SUFICIENTE")
        assert (team["with"]["gf"], team["without"]["gf"], team["usual_position"]) == (3.0, 1.0, "F")
        option = {"target_entity": "Mate", "player_evidence": {
            "player_id": mate, "side": "home", "metric": "total_shots", "threshold_at_least": 2,
            "sample": [{"fixture_id": 100 + i, "role": "STARTER", "value": 4 if i < 3 else 1} for i in range(8)]}}
        props = md.absence_prop_splits(views, absent, [option, option], "home")
        assert len(props) == 1  # una fila por (jugador, métrico, ausente)
        assert (props[0]["with"]["mean"], props[0]["without"]["mean"], props[0]["status"]) == (1.0, 4.0, "SUFICIENTE")
        assert md.absence_prop_splits(views, absent, [option], "away") == []
        lines = md._render_absence_splits({"absence_splits": [team], "absence_prop_splits": props})
        assert any("Sin Star (PROBABLE, suele jugar F)" in x for x in lines)
        assert any("Prop Mate total_shots: con Star 1.0/partido (n=5) | sin él 4.0/partido (n=3)" in x for x in lines)

    def test_recent_red_card_flags_possible_suspension(self):
        row = {"events": [{"type": "Card", "detail": "Red Card", "team": {"id": 7}, "player": {"id": 55, "name": "D. Travassos"},
                           "time": {"elapsed": 69}}]}
        assert md._own_red_players(row, 7) == [(69, 55, "D. Travassos")]
        assert md._own_red_players(row, 8) == []

    def test_sufficiency_insufficient_without_events_or_lineups(self):
        rows = _history(HOME, 12) + _history(AWAY, 3)
        for r in rows:
            r["lineups"] = []
        by_id = {r["fixture"]["id"]: r for r in rows}
        hist = {"home": [r["fixture"]["id"] for r in rows if HOME in (r["teams"]["home"]["id"], r["teams"]["away"]["id"])],
                "away": [r["fixture"]["id"] for r in rows if AWAY in (r["teams"]["home"]["id"], r["teams"]["away"]["id"])]}
        d = md.build_dossier({"fixture_id": 1, "home_id": HOME, "away_id": AWAY, "kickoff_utc": "2026-12-05T00:00:00+00:00"},
                             by_id, hist)
        assert d["sufficiency"]["status"] == "INSUFICIENTE"
        assert d["sufficiency"]["reasons"]


    def test_analysis_interest_rewards_sufficiency_signals_and_low_margin(self):
        import prematch_hour_batch as hb

        row = {"match_dossier": {"sufficiency": "SUFICIENTE", "context_flags": ["HOME_CAMBIO_DE_ENTRENADOR: a -> b"]},
               "priced_and_linked_options": [
                   {"market_family": "GOALS_FT", "canonical_key": "over_2_5_goals", "odd": "1.95"},
                   {"market_family": "GOALS_FT", "canonical_key": "under_2_5_goals", "odd": "1.90"}]}
        poor = {"match_dossier": {"sufficiency": "LIMITADA", "context_flags": []}, "priced_and_linked_options": []}
        assert hb._analysis_interest(row)["score"] > hb._analysis_interest(poor)["score"]
        assert hb._main_goals_overround(row) == round(1 / 1.95 + 1 / 1.90 - 1, 4)


class _FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, endpoint, **params):
        self.calls.append((endpoint, params))
        return SimpleNamespace(response=self.response, params=params, fetched_at_utc="2026-12-05T10:00:00+00:00")


class PaperScoresTest(TestCase):
    def test_fetch_final_scores_writes_fulltime_not_extra_time(self):
        response = [
            {"fixture": {"id": 1, "status": {"short": "AET"}}, "goals": {"home": 2, "away": 1},
             "score": {"fulltime": {"home": 1, "away": 1}}},
            {"fixture": {"id": 2, "status": {"short": "NS"}}, "score": {"fulltime": {"home": None, "away": None}}},
        ]
        client = _FakeClient(response)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        res = ps.fetch_final_scores(client, [1, 2, 3], outputs_root=tmp_path)
        assert res["written"] == 1 and res["not_finished"] == 1 and res["missing"] == 1
        doc = json.loads((tmp_path / "ledger" / "final_scores" / "1" / "liquidacion.json").read_text())
        assert doc["final_score"] == {"hg": 1, "ag": 1, "status": "AET"}
        assert ps._find_final_score(tmp_path, 1) == {"hg": 1, "ag": 1}
        assert client.calls == [("fixtures", {"ids": "1-2-3"})]
        # Append-only: una segunda pasada no reescribe.
        assert ps.fetch_final_scores(client, [1], outputs_root=tmp_path)["written"] == 0


class PrepareDossierHookTest(TestCase):
    def _run(self, request_statuses):
        from datetime import datetime, timezone
        from unittest.mock import patch

        import prematch_hour_batch as hb

        rows = _history(HOME, 3) + _history(AWAY, 3)
        for r in rows:
            r["lineups"] = []
        by_id = {r["fixture"]["id"]: r for r in rows}
        hist = {"home": [r["fixture"]["id"] for r in rows[:3]], "away": [r["fixture"]["id"] for r in rows[3:]]}
        fake_inputs = {"rows_by_id": by_id, "history_ids": hist, "standings": None, "injuries": None,
                       "h2h_rows": None, "target_row": None, "collector_status": "X",
                       "request_statuses": request_statuses, "pending_historical_detail": 0}
        steps = SimpleNamespace()
        args = SimpleNamespace(_dossier_client=SimpleNamespace(offline=True), dossier_history=20)
        target = {"fixture_id": 7, "home": "A", "away": "B", "bwin_event_id": "1"}
        pre = {"home_id": HOME, "away_id": AWAY, "league_id": 281, "season": 2026}
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(hb, "_kickoff", return_value=datetime(2026, 12, 5, tzinfo=timezone.utc)), \
                patch("bet_engine.context.match_dossier.collect_inputs", return_value=fake_inputs):
            return hb._match_dossier(steps, args, Path(tmp.name), target, pre, datetime(2026, 12, 4, tzinfo=timezone.utc))

    def test_thin_data_with_complete_collection_is_insufficient(self):
        res = self._run({"AVAILABLE": 6})
        self.assertEqual(res["sufficiency"], "INSUFICIENTE")
        self.assertTrue(Path(res["path_md"]).is_file())

    def test_thin_data_from_failed_collection_is_not_discarded(self):
        res = self._run({"AVAILABLE": 1, "BUDGET_EXHAUSTED": 3})
        self.assertEqual(res["sufficiency"], "RECOLECCION_INCOMPLETA")


class LateDossierTest(TestCase):
    def test_regenerated_ficha_is_found_for_the_closing_prompt(self):
        import json
        import tempfile
        from pathlib import Path

        import prematch_hour_batch as hb

        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp)
            assert hb._late_dossier(event) == {}
            (event / "ficha_partido.md").write_text("# ficha", encoding="utf-8")
            (event / "ficha_partido.json").write_text(json.dumps(
                {"sufficiency": {"status": "SUFICIENTE"}, "context_flags": ["HOME_CAMBIO_DE_ENTRENADOR: a -> b"]}),
                encoding="utf-8")
            late = hb._late_dossier(event)
            assert late["sufficiency"] == "SUFICIENTE" and late["late"] is True
            assert late["context_flags"] == ["HOME_CAMBIO_DE_ENTRENADOR: a -> b"]


class CompetitionTodayTests(TestCase):
    """Ronda, global de la ida, tabla con zonas y puesto en la liga propia (2026-12-08)."""

    @staticmethod
    def _table(entries):
        return [[{"rank": r, "team": {"id": t}, "points": p, "description": z, "group": "UEFA Champions League",
                  "all": {"played": 5}, "form": "WWDLW"} for r, t, p, z in entries]]

    def test_table_position_and_zones(self):
        table = self._table([(1, 1, 15, "Top 8"), (8, 2, 10, "Top 8"), (9, HOME, 9, "Play-off"),
                             (24, 3, 6, "Play-off"), (25, AWAY, 5, None)])
        pos = md.table_position(table, HOME)
        assert (pos["rank"], pos["zone"], pos["leader_gap"]) == (9, "Play-off", 6)
        assert pos["zone_above"] == {"zone": "Top 8", "rank": 8, "points_behind": 1}
        assert pos["zone_below"] == {"zone": "sin premio", "rank": 25, "points_ahead": 4}
        text = md._fmt_position(pos)
        assert "a 1 pt de 'Top 8'" in text and "(UEFA" not in text
        assert md.table_position(table, 999) is None

    def test_first_leg_aggregate_and_domestic_rotation_context(self):
        league = {"id": 2, "name": "UEFA Champions League", "season": 2026, "round": "Round of 16"}
        ida = _row(500, "2026-11-25", AWAY, HOME, (2, 1))
        ida["league"] = dict(league)
        target = {"fixture_id": 1, "home": "Local", "away": "Visita", "home_id": HOME, "away_id": AWAY,
                  "kickoff_utc": "2026-12-03T20:00:00+00:00", "league_id": 2, "season": 2026}
        target_row = {"fixture": {"venue": {"city": "Lima"}}, "league": league}
        domestic = {"home": {"league": "Liga", "league_id": 281, "season": 2026,
                             "groups": self._table([(1, 7, 30, "Champions"), (3, HOME, 26, "Champions"),
                                                    (5, 8, 22, None)])}}
        c = md.competition_today(target, target_row, None, [ida], {}, domestic)
        assert c["knockout"] and c["kind"] == "CONTINENTAL"
        assert (c["first_leg"]["gf"], c["first_leg"]["ga"], c["first_leg"]["venue_for_today_home"]) == (1, 2, "A")
        assert "necesita remontar 1 gol" in c["first_leg"]["needs"]
        assert c["domestic"]["home"]["rank"] == 3 and "away" not in c["domestic"]
        text = "\n".join(md.render_competition_today({"competition_today": c, "home": "Local", "away": "Visita"}))
        assert "Ida: 2026-11-25 · Local 1-2 Visita (en casa del visitante de hoy)" in text
        assert "En su liga (Liga): 3.º de 3" in text
        # La fase de liga no es eliminatoria: sin línea de ida.
        target_row["league"] = {**league, "round": "League Stage - 6"}
        c2 = md.competition_today(target, target_row, None, [ida], {}, None)
        assert not c2["knockout"] and c2["first_leg"] is None


class ConfiguredZonesTest(TestCase):
    """Bolivia (2026-12-11, Aurora–Blooming): API-Football no publica zonas y la ficha decía «sin premio»
    a un 7.º con plaza de Sudamericana asegurada."""

    @staticmethod
    def _table():
        rows = [(1, 67), (2, 67), (3, 55), (4, 49), (5, 43), (6, 43), (7, 43), (8, 40), (9, 35), (10, 34)]
        return [[{"rank": r, "team": {"id": r}, "points": p, "description": None, "group": "Primera División",
                  "all": {"played": 29}} for r, p in rows]]

    def test_zones_from_config_and_clinch(self):
        self.assertEqual(md.league_zones(344)["jornadas"], 30)
        aurora = md.table_position(self._table(), 7, 344)
        self.assertEqual((aurora["zone"], aurora["zones_source"]), ("Copa Sudamericana", "CONFIG"))
        self.assertEqual(aurora["zone_math"]["status"], "ASEGURADA")  # el 9.º llega como mucho a 38
        self.assertEqual(aurora["zone_math"]["above"]["status"], "INALCANZABLE")
        self.assertIn("Copa Sudamericana ASEGURADA", md._fmt_position(aurora))
        blooming = md.table_position(self._table(), 10, 344)
        self.assertIsNone(blooming["zone"])
        self.assertIn("'Copa Sudamericana' ya inalcanzable", md._fmt_position(blooming))

    def test_without_config_says_no_data_instead_of_no_prize(self):
        pos = md.table_position(self._table(), 7, 999999)
        self.assertEqual(pos["zones_source"], "SIN_ZONAS")
        text = md._fmt_position(pos)
        self.assertIn("API-Football no publica las zonas", text)
        self.assertNotIn("sin premio", text)


class FirstHalfProfileTest(TestCase):
    """2026-12-13 (Napoli–Milan): «14 goles de 1.ª parte» eran goles, no partidos con gol."""

    def test_counts_matches_with_goal_not_goals(self):
        views = [{"ht_gf": 3, "ht_ga": 0}, {"ht_gf": 0, "ht_ga": 0}, {"ht_gf": 0, "ht_ga": 1},
                 {"ht_gf": 0, "ht_ga": 0}, {"ht_gf": None, "ht_ga": None}]
        fh = md.first_half_profile(views)
        self.assertEqual((fh["n"], fh["any_goal"], fh["scored"], fh["conceded"], fh["goalless"]), (4, 2, 1, 1, 2))
        self.assertEqual((fh["goals_for"], fh["goals_against"]), (3, 1))
        self.assertIn("2/4 partidos con gol", md.fmt_first_half(fh))
        self.assertEqual(md.first_half_profile([]), {"n": 0})

    def test_h2h_flags_neutral_venue_and_other_coach(self):
        d = {"venue_city_today": "Naples",
             "sides": {"home": {"coach_regime": {"since": "2026-08-22"}},
                       "away": {"coach_regime": {"since": "2026-08-23"}}}}
        flags = md.h2h_flags(d, {"date": "2025-12-18", "venue": "H", "city": "Riyadh", "competition": "Super Cup"})
        self.assertIn("SEDE_NEUTRAL", flags)
        self.assertIn("ANTERIOR_AL_ENTRENADOR_ACTUAL_LOCAL", flags)
        self.assertIn("ANTERIOR_AL_ENTRENADOR_ACTUAL_VISITANTE", flags)
        self.assertEqual(md.h2h_flags(d, {"date": "2026-12-01", "venue": "H", "city": "Napoli", "competition": "Serie A"}), "")


class CupNameWithoutTypeTest(TestCase):
    """Las filas de `fixtures` no traen `type`: KNVB Beker y Taça de Portugal salían LIGA (2026-12-16)."""

    def test_cups_with_non_english_names_are_cups(self):
        for league_id, name in ((90, "KNVB Beker"), (96, "Taça de Portugal"), (143, "Copa del Rey")):
            assert md.competition_kind({"id": league_id, "name": name}) == "COPA", name

    def test_leagues_stay_leagues(self):
        for league_id, name in ((88, "Eredivisie"), (94, "Primeira Liga")):
            assert md.competition_kind({"id": league_id, "name": name}) == "LIGA", name

    def test_championship_is_not_champions_league(self):
        """«Championship» contiene «champions»: la ficha lo trataba como continental (2027-01-01)."""
        for league_id, name in ((40, "Championship"), (180, "Championship"), (255, "USL Championship")):
            assert md.competition_kind({"id": league_id, "name": name}) == "LIGA", name
        for league_id, name in ((2, "UEFA Champions League"), (12, "CAF Champions League"), (None, "Champions League")):
            assert md.competition_kind({"id": league_id, "name": name}) == "CONTINENTAL", name


class ExternalAuditFlagsTest(TestCase):
    """P1.2 de la auditoría externa (2026-12-31): puntería, estadio compartido y ligas distintas."""

    def _build(self, home_rows, away_rows, league):
        rows = {r["fixture"]["id"]: r for r in home_rows + away_rows}
        hist = {"home": [r["fixture"]["id"] for r in home_rows], "away": [r["fixture"]["id"] for r in away_rows]}
        target = {"fixture_id": 1, "home": "Local", "away": "Visita", "home_id": HOME, "away_id": AWAY,
                  "kickoff_utc": "2026-12-05T01:30:00+00:00", "league_id": league["id"], "league": league["name"]}
        d = md.build_dossier(target, rows, hist, target_row={"league": league}, now_utc="2026-12-04T00:00:00+00:00")
        return " ".join(d["context_flags"])

    def test_shared_ground_and_different_leagues(self):
        home, away = _history(HOME, 12), _history(AWAY, 12, league_id=282)
        for r in home + away:
            r["fixture"]["venue"]["id"] = 7
        for r in away:
            r["league"]["name"] = "Segunda"
        flags = self._build(home, away, {"id": 206, "name": "Türkiye Kupası"})
        self.assertIn("SEDE_COMPARTIDA_SIN_VENTAJA_DE_CAMPO", flags)
        self.assertIn("el local viene de Liga y el visitante de Segunda", flags)
        for r in away:
            r["fixture"]["venue"]["id"] = 8
        flags = self._build(home, away, {"id": 281, "name": "Liga"})
        self.assertNotIn("SEDE_COMPARTIDA", flags)
        self.assertNotIn("MUESTRAS_DE_LIGAS_DISTINTAS", flags)

    def test_xg_gap_needs_sample_and_distance(self):
        views = [{"gf": 0, "xg": 1.0, "ga": 1, "xg_opp": 1.0}] * 8
        self.assertEqual(md.xg_gap(views), {"n": 8, "goals": 0, "xg": 8.0})
        self.assertIsNone(md.xg_gap(views, "ga", "xg_opp"))
        self.assertIsNone(md.xg_gap(views[:7]))
        # 1 gol por partido de local con 1,9 de xG y 0 de visitante con 0,4: marca menos de lo que genera.
        flags = self._build(_history(HOME, 12), _history(AWAY, 12), {"id": 281, "name": "Liga"})
        self.assertIn("HOME_MARCA_MENOS_DE_LO_QUE_DICE_EL_XG", flags)

    def test_turkish_cup_is_a_cup(self):
        self.assertEqual(md.competition_kind({"id": 206, "name": "Türkiye Kupası"}), "COPA")


class AbsenceRecencyTest(TestCase):
    """2027-01-01: la ficha dice desde cuándo falta cada baja, separa las dudas y avisa cuando no hay datos."""

    TARGET = {"fixture_id": 1, "home": "Local", "away": "Visita", "home_id": HOME, "away_id": AWAY,
              "kickoff_utc": "2026-10-20T18:00:00+00:00", "league_id": 281}

    def _build(self, injuries, minutes=None, extra_home=(), edit=None):
        """12 partidos por equipo (1 al 12 de octubre); `minutes` = {jugador: [minutos, del más reciente al más antiguo]}."""
        home, away = _history(HOME, 12), _history(AWAY, 12)
        for i, row in enumerate(reversed(home)):
            row["players"] = [{"team": {"id": HOME}, "players": [
                {"player": {"id": pid, "name": f"J{pid}"}, "statistics": [{"games": {"minutes": mins[i]}}]}
                for pid, mins in {99: [90] * 12, **(minutes or {})}.items() if mins[i] is not None]}]
        if edit:
            edit(home)
        home += list(extra_home)
        hist = {"home": [r["fixture"]["id"] for r in reversed(home)], "away": [r["fixture"]["id"] for r in reversed(away)]}
        return md.build_dossier(self.TARGET, {r["fixture"]["id"]: r for r in home + away}, hist, injuries=injuries,
                                now_utc="2026-10-20T00:00:00+00:00")

    @staticmethod
    def _injury(pid, kind="Missing Fixture"):
        return {"team": {"id": HOME}, "player": {"id": pid, "name": f"J{pid}", "type": kind, "reason": "Injury"}}

    def test_new_and_old_absences_are_told_apart(self):
        d = self._build([self._injury(5), self._injury(6), self._injury(7)],
                        {5: [90] * 12, 6: [0, None] + [90] * 10, 7: [None] * 12})
        rec = {a["player_id"]: a["recency"] for a in d["absences"]["home"]}
        assert rec[5]["status"] == "NUEVA" and rec[5]["missed"] == 0
        assert (rec[6]["status"], rec[6]["missed"], rec[6]["on_bench"]) == ("ANTIGUA", 2, 1)
        assert rec[6]["last_played"] == "2026-10-10"
        assert rec[7]["status"] == "NO_HA_JUGADO_EN_LA_MUESTRA"
        text = md.render_markdown(d)
        assert "ANTIGUA: 2 partidos sin jugar" in text and "Una baja ANTIGUA no es novedad" in text

    def test_last_match_without_player_data_is_not_called_new(self):
        d = self._build([self._injury(5)], {5: [90] * 12}, edit=lambda rows: rows[-1].update(players=[]))
        assert d["absences"]["home"][0]["recency"]["status"] == "SIN_CONFIRMAR"

    def test_doubt_is_not_listed_as_absence(self):
        d = self._build([self._injury(5, "Questionable")], {5: [90] * 12})
        flags = " ".join(d["context_flags"])
        assert "HOME_HABITUALES_EN_DUDA: J5" in flags and "BAJAS_DE_HABITUALES" not in flags
        text = md.render_markdown(d)
        assert "En duda (no son bajas" in text
        assert "J5" not in next(line for line in text.splitlines() if line.startswith("- Bajas informadas para hoy"))

    def test_no_injury_data_is_declared_and_missing_regular_is_listed(self):
        d = self._build([], {5: [0, 0] + [90] * 10})
        assert d["absences_status"] == {"home": "SIN_DATOS", "away": "SIN_DATOS"}
        assert any(f.startswith("SIN_DATOS_DE_BAJAS") for f in d["context_flags"])
        assert [u["player_id"] for u in d["sides"]["home"]["regulars_not_playing"]] == [5]
        assert "que la API no da de baja" in md.render_markdown(d)
        assert self._build(None)["absences_status"]["home"] == "NO_CONSULTADAS"
        assert self._build([self._injury(5)])["absences_status"] == {"home": "CON_DATOS", "away": "NINGUNA_INFORMADA"}

    def test_abandoned_match_counts_for_rest_but_not_for_averages(self):
        row = _row(9999, "2026-10-18", HOME, 500, (1, 5), status="ABD")
        d = self._build([], extra_home=[row])
        side = d["sides"]["home"]
        assert any(f.startswith("HOME_PARTIDO_SIN_TERMINAR: 2026-10-18") and "1-5" in f for f in d["context_flags"])
        assert side["rest"]["days_since_last"] < 4 and side["windows"]["last_20"]["n"] == 12

    def test_red_card_in_another_competition_is_not_a_suspension(self):
        def red(rows, league):
            rows[-1]["league"]["id"] = league
            rows[-1]["events"] = [*rows[-1]["events"], {"type": "Card", "detail": "Red Card", "time": {"elapsed": 50},
                                                        "team": {"id": HOME}, "player": {"id": 5, "name": "J5"}}]
        same = " ".join(self._build([], edit=lambda rows: red(rows, 281))["context_flags"])
        other = " ".join(self._build([], edit=lambda rows: red(rows, 999))["context_flags"])
        assert "HOME_POSIBLE_SANCION: J5 expulsado el" in same
        assert "HOME_ROJA_EN_OTRA_COMPETICION: J5" in other and "POSIBLE_SANCION" not in other
