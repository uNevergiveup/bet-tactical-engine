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
