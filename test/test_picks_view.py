"""Vista unificada de picks para la consola (`picks-list`, 2026-12-08)."""
from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path

import prematch_steps as ps
from bet_engine.ledger import llm_pivots, picks_view, store

FID, OTHER = 1635626, 1700001
R1, R2 = "2026-12-08_15-06-17_sin-xi", "2026-12-08_18-34-37_auto"


def _shortlist(conn, packet, origin, fid, sid, role="prefinalist", updated="2026-12-08T12:00:00+00:00", **extra):
    row = {"packet_id": packet, "origin": origin, "fixture_id": fid, "selection_id": sid, "role": role,
           "match_name": "Barcelona vs Manchester City", "kickoff_madrid": "2026-12-08T21:00:00+01:00",
           "competition": "UEFA Champions League", "market_header_literal": "Resultado al min. 60:00",
           "selection_literal": "FC Barcelona", "odd_initial": 2.25, "created_at_utc": updated,
           "updated_at_utc": updated, **extra}
    conn.execute(f"INSERT INTO shortlist_candidates ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                 tuple(row.values()))


def _decision(conn, fid, refresh, decision="NO_BET", sid="CAND", status="OK"):
    conn.execute("INSERT INTO llm_decisions (fixture_id, refresh_id, decision, selection_id, stake_pct, "
                 "veto_reasons_json, validation_status) VALUES (?,?,?,?,?,?,?)",
                 (fid, refresh, decision, sid, 0.0, json.dumps(["sin contexto"]), status))


def _pivot(conn, fid, refresh, kind, sid, odd, registered, settlement=None, result=None):
    conn.execute("INSERT INTO llm_pivots (fixture_id, refresh_id, selection_id, kind, odd_at_pivot, "
                 "market_header_literal, selection_literal, registered_at_utc, kickoff_utc, settlement_status, "
                 "result, llm_decision, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (fid, refresh, sid, kind, odd, "Mercado", sid, registered, "2026-12-08T20:00:00+00:00",
                  settlement, result, "NO_BET", "motivo"))


class PicksViewTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "ledger.sqlite"
        store.init_db(self.db)
        llm_pivots.ensure_table(self.db)
        with sqlite3.connect(self.db) as conn:
            # El mismo candidato en dos paquetes (preselección rehecha): debe salir una vez.
            _shortlist(conn, "P_OLD", "LLM", FID, "CAND", updated="2026-12-08T10:00:00+00:00")
            _shortlist(conn, "P_NEW", "LLM", FID, "CAND", updated="2026-12-08T12:00:00+00:00")
            _shortlist(conn, "P_NEW", "PYTHON", FID, "AUTO", market_header_literal="Faltas 2+")
            _shortlist(conn, "P_X", "LLM", OTHER, "OTRO", kickoff_madrid="2026-12-09T21:00:00+01:00",
                       match_name="A vs B")
            _decision(conn, FID, R1)
            _decision(conn, FID, R2)
            _pivot(conn, FID, R1, "PIVOT", "PIV_OLD", 1.9, "2026-12-08T14:10:00+00:00")
            _pivot(conn, FID, R2, "PIVOT", "PIV_NEW", 1.9, "2026-12-08T17:40:00+00:00",
                   settlement="SETTLED", result=1)
            _pivot(conn, FID, R2 + "#RESPALDO", "RESPALDO", "O25", 1.32, "2026-12-08T17:40:00+00:00")
            _pivot(conn, FID, R2, "PICK_SECUNDARIO", "GORDON", 3.5, "2026-12-08T17:40:00+00:00")
            _pivot(conn, FID, R2, "AJUSTE_LLM", "CAND", 2.25, "2026-12-08T17:40:00+00:00")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _match(self, doc, fid=FID):
        return next(m for m in doc["matches"] if m["fixture_id"] == fid)

    def test_types_current_refresh_and_states(self) -> None:
        doc = picks_view.list_picks(self.db, date_from=date(2026, 12, 8), date_to=date(2026, 12, 8))
        self.assertEqual([m["fixture_id"] for m in doc["matches"]], [FID])  # el del día 9 queda fuera
        match = self._match(doc)
        self.assertEqual(match["match"], "Barcelona – Manchester City")
        self.assertEqual(match["decision_final"], "NO_BET")
        self.assertEqual(match["refresh_vigente"], R2)
        current = [(p["tipo"], p["selection_id"]) for p in match["picks"] if p["vigente"]]
        self.assertEqual(current, [("RESPALDO", "O25"), ("SECUNDARIO", "GORDON"), ("PIVOTE", "PIV_NEW")])
        # 2026-12-14: el candidato vetado (NO BET sobre CAND) y el del motor no elegido salen de la pantalla.
        gone = {(p["tipo"], p["selection_id"]): p for p in match["descartados_cierre"]}
        self.assertEqual(set(gone), {("FINALISTA", "CAND"), ("AUTO_MOTOR", "AUTO")})
        self.assertEqual(gone[("FINALISTA", "CAND")]["motivo_descarte"], "VETADO_EN_CIERRE")
        self.assertEqual(gone[("AUTO_MOTOR", "AUTO")]["motivo_descarte"], "NO_ELEGIDO_EN_CIERRE")
        self.assertTrue(all(p["estado"] == "DESCARTADO_EN_CIERRE" for p in gone.values()))
        self.assertEqual(match["veto_cierre"]["selection_id"], "CAND")
        # Resultado hipotético de solo lectura: sin liquidar aquí, ni acierto ni error de veto.
        self.assertTrue(all("resultado_hipotetico" in p and p["veto_acierto"] is None for p in gone.values()))
        self.assertEqual(match["descartados_resumen"]["total"], 2)
        # Prefinalista y ajuste de contexto repiten la selección de la decisión final: una sola fila.
        self.assertEqual(gone[("FINALISTA", "CAND")]["tambien_como"], ["Prefinalista", "Ajuste de contexto"])
        self.assertEqual(gone[("FINALISTA", "CAND")]["tambien_como_tipos"], ["PREFINALISTA", "AJUSTE_LLM"])
        history = [(p["tipo"], p["selection_id"], p["refresh_id"]) for p in match["picks"] if not p["vigente"]]
        self.assertEqual(sorted(history), [("FINALISTA", "CAND", R1), ("PIVOTE", "PIV_OLD", R1)])
        by_sid = {(p["tipo"], p["selection_id"]): p for p in match["picks"] if p["vigente"]}
        self.assertEqual(gone[("FINALISTA", "CAND")]["estado_original"], "SIN_APUESTA")
        self.assertEqual(gone[("FINALISTA", "CAND")]["mercado"], "Resultado al min. 60:00")
        self.assertEqual(by_sid[("PIVOTE", "PIV_NEW")]["estado"], "GANADA")
        self.assertEqual(by_sid[("RESPALDO", "O25")]["refresh_id"], R2)
        self.assertNotIn("PREFINALISTA", doc["counts"])
        # 2026-12-13: ranking por partido (top + trazabilidad) y entre partidos.
        self.assertIn("ranking_dia", doc)
        ranked = [p for p in match["picks"] if p.get("ranking")]
        self.assertEqual(sum(1 for p in ranked if p["ranking"]["es_top"]), 1)
        self.assertEqual(match["top_pick"]["selection_id"], next(p["selection_id"] for p in ranked if p["ranking"]["es_top"]))
        self.assertEqual(sorted(match["otros_picks"]), sorted(p["selection_id"] for p in ranked if not p["ranking"]["es_top"]))
        self.assertTrue(all(p["ranking"]["seccion"] == "TRAZABILIDAD" for p in ranked if not p["ranking"]["es_top"]))

    def test_veto_outcome(self) -> None:
        self.assertEqual(picks_view._veto_outcome("PERDIDA"), {"resultado_hipotetico": "PERDIDA", "veto_acierto": True})
        self.assertEqual(picks_view._veto_outcome("GANADA")["veto_acierto"], False)
        self.assertIsNone(picks_view._veto_outcome("NULA")["veto_acierto"])
        self.assertEqual(picks_view._veto_outcome(None)["resultado_hipotetico"], "PENDIENTE")
        res = picks_view.veto_summary([{"descartados_cierre": [{"veto_acierto": True}, {"veto_acierto": True},
                                                                {"veto_acierto": False}, {"veto_acierto": None}]}])
        self.assertEqual((res["vetos_correctos"], res["vetos_erroneos"], res["sin_resultado"]), (2, 1, 1))
        self.assertAlmostEqual(res["acierto_veto"], 0.6667, places=4)

    def test_discarded_only_with_valid_close(self) -> None:
        # Sin cierre, el candidato sigue en pantalla.
        other = self._match(picks_view.list_picks(self.db), OTHER)
        self.assertEqual([p["selection_id"] for p in other["picks"]], ["OTRO"])
        self.assertEqual(other["descartados_cierre"], [])
        self.assertIsNone(other["veto_cierre"])
        # Cierre con formato inválido: no descarta nada.
        with sqlite3.connect(self.db) as conn:
            _decision(conn, OTHER, R2, decision="INVALIDO_FORMATO", sid=None, status="INVALIDO_FORMATO")
        other = self._match(picks_view.list_picks(self.db), OTHER)
        self.assertIn("OTRO", [p["selection_id"] for p in other["picks"]])
        self.assertEqual(other["descartados_cierre"], [])
        # NO BET global (sin selección): el candidato y la fila de la decisión salen de la pantalla.
        with sqlite3.connect(self.db) as conn:
            _decision(conn, OTHER, "2026-12-09_20-00-00_auto", decision="NO_BET", sid=None)
        other = self._match(picks_view.list_picks(self.db), OTHER)
        self.assertEqual([p for p in other["picks"] if p["vigente"]], [])
        self.assertEqual({p["motivo_descarte"] for p in other["descartados_cierre"]}, {"VETO_GLOBAL_DEL_CIERRE"})
        self.assertEqual(other["decision_final"], "NO_BET")

    def test_invalid_later_decision_does_not_replace_valid_one(self) -> None:
        with sqlite3.connect(self.db) as conn:
            _decision(conn, FID, "2026-12-08_19-00-00_xi", decision="INVALIDO_FORMATO", sid=None,
                      status="INVALIDO_FORMATO")
        match = self._match(picks_view.list_picks(self.db))
        self.assertEqual(match["refresh_vigente"], R2)

    def test_filters_and_window(self) -> None:
        self.assertEqual(picks_view.date_window("2026-12-09", 2), (date(2026, 12, 8), date(2026, 12, 9)))
        doc = picks_view.list_picks(self.db, packet_id="P_X")
        self.assertEqual([m["fixture_id"] for m in doc["matches"]], [OTHER])
        self.assertEqual(picks_view.list_picks(Path(self.tmp.name) / "no.sqlite")["matches"], [])

    def test_scores_and_settlement(self) -> None:
        outputs = Path(self.tmp.name) / "outputs"
        folder = outputs / "ledger" / "final_scores" / str(FID)
        folder.mkdir(parents=True)
        (folder / "liquidacion.json").write_text(json.dumps({
            "fixture_id": FID, "final_score": {"hg": 1, "ag": 1, "status": "FT"},
            "match_summary": {"halftime": [0, 1], "team_stats": {"home": {"corners": 7, "yellow": 2, "red": 0},
                                                                  "away": {"corners": 3, "yellow": 4, "red": 1}}}}))
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO observations (fixture_id, selection_id, market_family, result, settlement_status) "
                         "VALUES (?,?,?,?,?)", (FID, "CAND", "RESULT_AT_MINUTE", 0, "SETTLED"))
            conn.execute("INSERT INTO observations (fixture_id, selection_id, market_family, settlement_status) "
                         "VALUES (?,?,?,?)", (FID, "AUTO", "PLAYER_FOULS_COMMITTED", "NOT_SUPPORTED"))
        match = self._match(picks_view.list_picks(self.db, outputs_root=outputs))
        self.assertEqual(match["marcador"], {"ft": [1, 1], "ht": [0, 1], "status": "FT", "corners": [7, 3],
                                             "amarillas": [2, 4], "rojas": [0, 1]})
        by_sid = {(p["tipo"], p["selection_id"]): p for p in [*match["picks"], *match["descartados_cierre"]]
                  if p["vigente"]}
        self.assertEqual(by_sid[("FINALISTA", "CAND")]["liquidacion"], "PERDIDA")
        self.assertEqual(by_sid[("FINALISTA", "CAND")]["familia"], "RESULT_AT_MINUTE")
        self.assertEqual(by_sid[("AUTO_MOTOR", "AUTO")]["liquidacion"], "SIN_LIQUIDACION")
        self.assertEqual(by_sid[("PIVOTE", "PIV_NEW")]["liquidacion"], "GANADA")
        self.assertIsNone(by_sid[("RESPALDO", "O25")]["liquidacion"])
        # Sin marcador guardado no se inventa nada.
        self.assertIsNone(self._match(picks_view.list_picks(self.db, outputs_root=Path(self.tmp.name)))["marcador"])

    def test_results_settle_local_only(self) -> None:
        db = Path(self.tmp.name) / "vacio.sqlite"
        store.init_db(db)
        llm_pivots.ensure_table(db)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = ps.main(["results-settle", "--db", str(db), "--json"], json_out=out)
        doc = json.loads(out.getvalue().strip())
        self.assertEqual((code, doc["status"], doc["reason"]), (0, "COMPLETED", "SETTLED_LOCAL_ONLY"))
        self.assertEqual(doc["counts"]["scores_requested"], 0)
        self.assertEqual(doc["next_action"]["command"], "results-settle --confirm-external")

    def test_console_command_json_contract(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = ps.main(["picks-list", "--db", str(self.db), "--date", "2026-12-09", "--days", "2", "--json"],
                           json_out=out)
        doc = json.loads(out.getvalue().strip())
        self.assertEqual((code, doc["status"], doc["reason"]), (0, "COMPLETED", "PICKS_LISTED"))
        self.assertEqual(doc["counts"]["matches"], 2)
        self.assertEqual(doc["data"]["date_from"], "2026-12-08")
        self.assertIn("Pick principal", err.getvalue())


if __name__ == "__main__":
    unittest.main()
