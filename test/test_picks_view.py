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
        self.assertEqual(current, [("FINALISTA", "CAND"), ("RESPALDO", "O25"), ("SECUNDARIO", "GORDON"),
                                   ("PIVOTE", "PIV_NEW"), ("AUTO_MOTOR", "AUTO")])
        # Prefinalista y ajuste de contexto repiten la selección de la decisión final: una sola fila.
        self.assertEqual(match["picks"][0]["tambien_como"], ["Prefinalista", "Ajuste de contexto"])
        self.assertEqual(match["picks"][0]["tambien_como_tipos"], ["PREFINALISTA", "AJUSTE_LLM"])
        history = [(p["tipo"], p["selection_id"], p["refresh_id"]) for p in match["picks"] if not p["vigente"]]
        self.assertEqual(sorted(history), [("FINALISTA", "CAND", R1), ("PIVOTE", "PIV_OLD", R1)])
        by_sid = {(p["tipo"], p["selection_id"]): p for p in match["picks"] if p["vigente"]}
        self.assertEqual(by_sid[("FINALISTA", "CAND")]["estado"], "SIN_APUESTA")
        self.assertEqual(by_sid[("FINALISTA", "CAND")]["mercado"], "Resultado al min. 60:00")
        self.assertEqual(by_sid[("PIVOTE", "PIV_NEW")]["estado"], "GANADA")
        self.assertEqual(by_sid[("RESPALDO", "O25")]["refresh_id"], R2)
        self.assertNotIn("PREFINALISTA", doc["counts"])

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
        by_sid = {(p["tipo"], p["selection_id"]): p for p in match["picks"] if p["vigente"]}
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
        self.assertIn("Respaldo", err.getvalue())


if __name__ == "__main__":
    unittest.main()
