"""Liquidar en cuanto el partido termina (2026-12-29): `bet_engine.ledger.settlement_timing`, la consulta de
marcadores y `results-settle`. Sin red: API-Football se simula."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from bet_engine.acquisition import deep_api
from bet_engine.ledger import llm_pivots, match_facts, paper_settlement as ps, picks_view, settlement_timing as st, store
from bet_engine.markets.goal_grid_settlement import NOT_SUPPORTED

KO = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
FID = 900


def _stats(tid, corners, yellow):
    return {"team": {"id": tid}, "statistics": [
        {"type": t, "value": v} for t, v in (("Corner Kicks", corners), ("Yellow Cards", yellow), ("Red Cards", 0),
                                              ("Goalkeeper Saves", 1), ("Shots on Goal", 4), ("Offsides", 1),
                                              ("Total Shots", 9), ("Fouls", 10))]}


def _fixture(status="FT", elapsed=90, *, fid=FID, full=True, score=(2, 1)):
    goals = [("home", 10, 1), ("home", 50, 2), ("away", 70, 21)]
    fx = {"fixture": {"id": fid, "status": {"short": status, "elapsed": elapsed}},
          "teams": {"home": {"id": 1}, "away": {"id": 2}}, "goals": {"home": score[0], "away": score[1]},
          "score": {"halftime": {"home": 1, "away": 0},
                    "fulltime": {"home": score[0], "away": score[1]} if status in st.FINISHED else {"home": None, "away": None}},
          "events": [], "statistics": [], "lineups": [], "players": []}
    if full:
        fx["events"] = [{"type": "Goal", "detail": "Normal Goal", "time": {"elapsed": m, "extra": None},
                         "team": {"id": 1 if s == "home" else 2}, "player": {"id": p}} for s, m, p in goals]
        fx["statistics"] = [_stats(1, 6, 0), _stats(2, 5, 0)]
        fx["lineups"] = [{"startXI": [{"player": {"id": b + i, "name": f"P. Jugador{chr(97 + b + i)}"}}
                                      for i in range(11)], "substitutes": []} for b in (1, 12)]
        fx["players"] = [{"team": {"id": t}, "players": [
            {"player": {"id": b + i, "name": "x"}, "statistics": [{"games": {"minutes": 90}, "shots": {"total": 1, "on": 1},
             "goals": {"total": 0, "assists": 0}, "fouls": {"committed": 1}, "tackles": {"total": 1}}]}
            for i in range(11)]} for t, b in ((1, 1), (2, 12))]
    return fx


class _Client:
    def __init__(self, *responses, at=KO + timedelta(hours=1, minutes=55)):
        self.responses, self.calls, self.at, self.new_calls = list(responses), [], at, 0

    def get(self, endpoint, **params):
        self.calls.append(params)
        self.new_calls += 1
        return mock.Mock(response=self.responses.pop(0), params=params, fetched_at_utc=self.at.isoformat())


class SettlementTimingTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.outputs = self.root / "outputs"
        self.db = self.outputs / "ledger" / "ledger.sqlite"
        self.db.parent.mkdir(parents=True)
        store.init_db(self.db)
        self.path = ps.final_scores_dir(self.outputs) / str(FID) / "liquidacion.json"

    def _obs(self, sid, family, key, literal="s", header="h"):
        store.upsert_observation(self.db, {
            "fixture_id": FID, "selection_id": sid, "bwin_event_id": "E", "league_id": 1, "kickoff_utc": KO.isoformat(),
            "market_family": family, "canonical_key": key, "market_header_literal": header, "selection_literal": literal,
            "odd_open": 1.5, "odd_open_utc": "t0", "p_model_raw": 0.5, "p_model_eff": 0.5, "p_market_fair_open": 0.5,
            "ev_model": 0.0, "evaluation_lane": "QUANT_CALIBRATED", "bet_authorized": 0, "stake_pct": 0.0,
            "source_cierre_sha256": None})

    def _settle(self, **after):
        res = ps.settle_paper_observations(self.db, now_utc=(KO + timedelta(**after)).isoformat(), outputs_root=self.outputs)
        return res, {r["selection_id"]: (r["result"], r["settlement_status"]) for r in store.fetch_rows(self.db)}

    def test_no_terminados_no_guardan_marcador_y_se_vuelven_a_pedir(self):
        for status in ("1H", "HT", "2H", "ET", "BT", "P", "INT", "SUSP", "PST", "ABD", "CANC", "AWD", "WO", "NS"):
            fx = _fixture(status, 95)
            fx["score"]["fulltime"] = {"home": 2, "away": 1}  # en la prórroga ya hay marcador a 90'
            res = ps.fetch_final_scores(_Client([fx]), [FID], outputs_root=self.outputs)
            self.assertEqual((res["requested"], res["written"], res["not_finished"]), (1, 0, 1), status)
            self.assertEqual(res["estados"][FID]["estado"], status)
            self.assertFalse(self.path.exists(), status)
        res = ps.fetch_final_scores(_Client([_fixture()]), [FID], outputs_root=self.outputs)
        self.assertEqual(res["written"], 1)

    def test_terminado_a_la_hora_y_55_se_liquida_sin_esperar(self):
        self._obs("over15", "GOALS_FT", "over_1_5_goals")
        self._obs("c", "CORNERS_TOTAL", "over_10_5_corners")
        self.assertEqual(self._settle(hours=1, minutes=50)[1]["over15"], (None, None))
        ps.fetch_final_scores(_Client([_fixture()]), [FID], outputs_root=self.outputs)
        res, rows = self._settle(hours=1, minutes=55)
        self.assertEqual(rows, {"over15": (1, "SETTLED"), "c": (1, "SETTLED")})
        self.assertEqual(res["too_early"], 0)

    def test_prorroga_liquida_a_90_y_no_espera_estadisticas(self):
        self._obs("home", "1X2", "home_win")
        self._obs("c", "CORNERS_TOTAL", "over_10_5_corners")
        ps.fetch_final_scores(_Client([_fixture("AET", 120) | {"goals": {"home": 2, "away": 4}}]), [FID], outputs_root=self.outputs)
        rows = self._settle(hours=3)[1]
        self.assertEqual(rows, {"home": (1, "SETTLED"), "c": (None, "NOT_SUPPORTED")})

    def test_estadisticas_que_llegan_despues_del_marcador(self):
        self._obs("over15", "GOALS_FT", "over_1_5_goals")
        self._obs("c", "CORNERS_TOTAL", "over_10_5_corners")
        ps.fetch_final_scores(_Client([_fixture(full=False)]), [FID], outputs_root=self.outputs)
        res, rows = self._settle(hours=2)
        self.assertEqual(rows, {"over15": (1, "SETTLED"), "c": (None, None)})
        self.assertEqual(res["waiting_data"], 1)
        self.assertTrue(st.needs_recheck(json.loads(self.path.read_text()), KO))
        # Sin `recheck` un marcador guardado no se pide otra vez; con él se completa.
        client = _Client([_fixture()], at=KO + timedelta(hours=5))
        self.assertEqual(ps.fetch_final_scores(client, [FID], outputs_root=self.outputs)["requested"], 0)
        res = ps.fetch_final_scores(client, [], outputs_root=self.outputs, recheck=[FID])
        self.assertEqual((res["requested"], res["rechecked"], res["completed"], res["written"]), (1, 1, 1, 0))
        self.assertEqual(self._settle(hours=5)[1]["c"], (1, "SETTLED"))
        self.assertFalse(st.needs_recheck(json.loads(self.path.read_text()), KO))

    def test_si_los_datos_no_llegan_en_un_dia_queda_a_mano(self):
        self._obs("c", "CORNERS_TOTAL", "over_10_5_corners")
        ps.fetch_final_scores(_Client([_fixture(full=False)]), [FID], outputs_root=self.outputs)
        self.assertEqual(self._settle(hours=25)[1]["c"], (None, "NOT_SUPPORTED"))
        ps.fetch_final_scores(_Client([_fixture(full=False)], at=KO + timedelta(hours=26)), [], outputs_root=self.outputs,
                              recheck=[FID])
        self.assertFalse(st.needs_recheck(json.loads(self.path.read_text()), KO))  # no se pregunta para siempre

    def test_goleador_no_se_pierde_si_faltan_los_goles(self):
        self._obs("g", "PLAYER_SCORER", "player_player_scorer_1_plus_x", literal="P. Jugadorb")
        fx = _fixture()
        fx["events"] = []  # 2-1 sin autores todavía
        ps.fetch_final_scores(_Client([fx]), [FID], outputs_root=self.outputs)
        self.assertEqual(self._settle(hours=2)[1]["g"], (None, None))
        self.assertEqual(self._settle(hours=25)[1]["g"], (None, "NOT_SUPPORTED"))
        ps.fetch_final_scores(_Client([_fixture()]), [], outputs_root=self.outputs, recheck=[FID])
        self.assertEqual(self._settle(hours=26)[1]["g"], (1, "SETTLED"))

    def test_otro_marcador_al_volver_a_pedir_no_cambia_el_guardado(self):
        ps.fetch_final_scores(_Client([_fixture(full=False)]), [FID], outputs_root=self.outputs)
        before = self.path.read_text()
        res = ps.fetch_final_scores(_Client([_fixture(score=(3, 1))]), [], outputs_root=self.outputs, recheck=[FID])
        self.assertEqual(res["marcador_distinto"], [FID])
        self.assertEqual(self.path.read_text(), before)

    def test_archivo_de_partido_en_juego_no_vale_como_final(self):
        self._obs("over15", "GOALS_FT", "over_1_5_goals")
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"fixture_id": FID, "final_score": {"hg": 1, "ag": 0, "status": "2H"}}))
        self.assertEqual(self._settle(hours=3)[1]["over15"], (None, None))
        self.assertEqual(picks_view.final_scores(self.outputs, {FID}), {})
        self.assertEqual(ps.fetch_final_scores(_Client([_fixture()]), [FID], outputs_root=self.outputs)["written"], 1)
        self.assertEqual(self._settle(hours=3)[1]["over15"], (1, "SETTLED"))

    def test_rellenar_no_cambia_lo_que_ya_habia(self):
        saved = match_facts.detail_summary(_fixture())
        saved["team_stats"]["home"]["offsides"] = None
        fresh = copy.deepcopy(match_facts.detail_summary(_fixture()))
        fresh["team_stats"]["home"].update(corners=9, offsides=3)
        out = st.fill_gaps(saved, fresh)
        self.assertEqual((out["team_stats"]["home"]["corners"], out["team_stats"]["home"]["offsides"]), (6, 3))
        self.assertEqual({k: v for k, v in out.items() if k != "team_stats"},
                         {k: v for k, v in saved.items() if k != "team_stats"})

    def test_pivote_espera_y_luego_se_liquida(self):
        with mock.patch.object(llm_pivots, "pivots", wraps=llm_pivots.pivots):
            llm_pivots.ensure_table(self.db)
        import sqlite3
        with sqlite3.connect(self.db) as conn:
            for kind, status in (("RESPALDO", None), ("PIVOT", "WITHDRAWN")):
                conn.execute("INSERT INTO llm_pivots (fixture_id, refresh_id, selection_id, kind, market_family, canonical_key,"
                             " odd_at_pivot, kickoff_utc, registered_at_utc, llm_decision, settlement_status)"
                             " VALUES (?, ?, 'c', ?, 'CORNERS_TOTAL', 'over_10_5_corners', 1.5, ?, 't', 'NO_BET', ?)",
                             (FID, kind, kind, KO.isoformat(), status))
        conn.close()

        def settle(hours):
            facts = match_facts.FactsLookup(self.outputs, self.db, [FID])
            res = llm_pivots.settle_pivots(self.db, lambda f: ps._find_final_score(self.outputs, f, self.db),
                                           now_utc=(KO + timedelta(hours=hours)).isoformat(), facts_lookup=facts)
            return res, {r["kind"]: (r["result"], r["settlement_status"], r["final_hg"]) for r in llm_pivots.pivots(self.db)}

        ps.fetch_final_scores(_Client([_fixture(full=False)]), [FID], outputs_root=self.outputs)
        res, rows = settle(2)
        self.assertEqual((res["waiting_data"], rows), (1, {"RESPALDO": (None, None, None), "PIVOT": (None, "WITHDRAWN", None)}))
        ps.fetch_final_scores(_Client([_fixture()]), [], outputs_root=self.outputs, recheck=[FID])
        self.assertEqual(settle(3)[1], {"RESPALDO": (1, "SETTLED", 2), "PIVOT": (1, "WITHDRAWN", 2)})

    def test_cliente_fresh_no_reutiliza_la_respuesta_en_juego(self):
        import prematch_phase1
        payloads = [_fixture("2H", 80), _fixture()]
        real = prematch_phase1.Phase1ApiClient

        class Offline(real):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **{**kwargs, "key": "k", "min_interval_seconds": 0.0, "transport": lambda *a: (
                    200, {}, {"response": [payloads.pop(0)], "errors": [], "results": 1, "paging": {"current": 1, "total": 1}})})

        with mock.patch.object(prematch_phase1, "Phase1ApiClient", Offline), mock.patch.dict(os.environ):
            for expected in (0, 1):
                with deep_api.api_client(self.root, confirm_external=True, max_calls=2, argv=["t"], fresh=True) as client:
                    res = ps.fetch_final_scores(client, [FID], outputs_root=self.outputs)
                    self.assertEqual((res["written"], client.new_calls), (expected, 1))

    def test_motivos_para_la_consola(self):
        now = KO + timedelta(hours=2)
        pick = {"vigente": True, "selection_id": "s", "liquidacion": None, "es_apuesta": True, "tipo": "RESPALDO"}

        def match(fid, **over):
            return {"fixture_id": fid, "match": f"A{fid} – B", "kickoff_utc": KO.isoformat(), "marcador": None,
                    "picks": [dict(pick)], **over}

        done = {"marcador": {"ft": [2, 1]}}
        matches = [match(1), match(2), match(3), match(4), match(5, **done), match(8), match(9),
                   match(6, marcador={"ft": [1, 0]}, picks=[{**pick, "liquidacion": "SIN_LIQUIDACION"}]),
                   match(7, **done, picks=[{**pick, "liquidacion": "GANADA"}]),
                   match(10, kickoff_utc=(now - timedelta(minutes=30)).isoformat()),
                   match(11, kickoff_utc=(now + timedelta(minutes=30)).isoformat())]
        fetched = {"estados": {1: {"estado": "2H", "minuto": 88}, 2: {"estado": "P", "minuto": 120},
                               3: {"estado": "PST", "minuto": None}, 8: {"estado": "ABD", "minuto": 60}}, "errors": []}
        rows = st.unsettled_matches(matches, now=now, fetched=fetched, mismatched=[9],
                                    summaries={5: match_facts.detail_summary(_fixture(full=False))})
        self.assertEqual({r["fixture_id"]: r["motivo"] for r in rows}, {
            1: "EN_JUEGO", 2: "PRORROGA_O_PENALTIS", 3: "APLAZADO", 4: "SIN_RESPUESTA", 5: "ESPERANDO_DATOS",
            6: "REVISAR_A_MANO", 8: "ABANDONADO", 9: "EQUIPOS_NO_COINCIDEN", 10: "AUN_PRONTO"})
        by_id = {r["fixture_id"]: r for r in rows}
        self.assertEqual(by_id[1]["texto"], "A1 – B: sigue en juego (min. 88).")
        self.assertIn("22:15", by_id[10]["texto"])  # empezó a las 20:30 de Madrid
        self.assertTrue(by_id[5]["faltan"] and by_id[5]["incluye_pick_principal"])
        self.assertEqual({r["motivo"] for r in st.unsettled_matches([match(4)], now=now, fetched=None, summaries={})},
                         {"SIN_CONSULTAR"})

    def test_guard_no_toca_lo_que_no_depende_del_dato(self):
        thin = match_facts.detail_summary(_fixture(full=False))
        now = KO + timedelta(hours=2)
        self.assertIs(st.guard("GOALS_FT", False, thin, KO, now), False)
        self.assertIs(st.guard("PLAYER_SCORER", True, thin, KO, now), True)
        self.assertEqual(st.guard("EXACT_SCORE", NOT_SUPPORTED, thin, KO, now), NOT_SUPPORTED)


if __name__ == "__main__":
    unittest.main()
