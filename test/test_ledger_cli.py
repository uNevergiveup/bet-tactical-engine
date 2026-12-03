"""CLI del ledger (pasos 4 y 5 del plan)."""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from bet_engine.ledger import store

_spec = importlib.util.spec_from_file_location("ledger_cli", Path(__file__).resolve().parents[1] / "tools" / "ledger_cli.py")
ledger_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ledger_cli)


def _cmp(sid, odd="2.35", **qd):
    c = {"market_family": "GOALS_FT", "canonical_key": "k", "market_header_literal": "h",
         "selection_literal": "s", "odd": odd,
         "quant_decision": {"bet_authorized": True, "evaluation_lane": "QUANT_CALIBRATED", "p_model": 0.5,
                            "p_model_raw": 0.52, "p_market_fair": 0.45, "ev_model": 0.1, **qd}}
    if qd.get("p_model_raw", 1) is None:
        c["quant_decision"].pop("p_model_raw")  # esquema sin p_model_raw
    if sid:
        c["selection_id"] = sid
    return c


def _cierre(odd_a="2.35"):
    return {"evaluated_at_utc": "2026-12-02T10:00:00+00:00", "fixtures": [
        {"fixture_id": 1, "bwin_event_id": "E1", "league_id": 39, "kickoff_utc": "k1",
         "comparisons": [_cmp("A", odd_a), _cmp("B", "no-num"), _cmp(None)],
         "execution_ticket": {"allocations": [{"selection_id": "A", "decision": "BET", "stake_pct_bank": 1.0}]}},
        {"fixture_id": 2, "bwin_event_id": "E2", "league_id": 40, "kickoff_utc": "k2",
         "comparisons": [_cmp("C", p_model_raw=None)], "execution_ticket": {}},
    ]}


class IngestCierreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.db = self.tmp / "l.sqlite"

    def _write(self, name, doc):
        p = self.tmp / name
        p.write_text(json.dumps(doc), encoding="utf-8")
        return p

    def test_ingesta_doble_conserva_apertura(self) -> None:
        first = ledger_cli.ingest_cierre(self._write("c1.json", _cierre()), self.db)
        self.assertEqual(first, {"inserted": 2, "updated": 0, "skipped_no_selection_id": 1, "skipped_bad_odd": 1})
        second = ledger_cli.ingest_cierre(self._write("c2.json", _cierre("1.80")), self.db)
        self.assertEqual(second, {"inserted": 0, "updated": 2, "skipped_no_selection_id": 1, "skipped_bad_odd": 1})
        rows = {r["selection_id"]: r for r in store.fetch_rows(self.db)}
        self.assertEqual(rows["A"]["odd_open"], 2.35)
        self.assertEqual(rows["A"]["odd_last"], 1.80)
        self.assertEqual(rows["A"]["stake_pct"], 1.0)
        self.assertEqual(rows["A"]["bet_authorized"], 1)
        self.assertEqual(rows["C"]["stake_pct"], 0.0)
        self.assertEqual(rows["C"]["p_model_raw"], 0.5)
        self.assertIsNone(rows["A"]["p_shadow_local_bias"])  # cae a p_model si no hay p_model_raw


class IngestShadowTests(unittest.TestCase):
    def test_guarda_prob_sombra(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            doc = _cierre()
            doc["fixtures"][0]["comparisons"][0]["p_shadow_local_bias"] = 0.61
            (tmp / "c.json").write_text(json.dumps(doc), encoding="utf-8")
            ledger_cli.ingest_cierre(tmp / "c.json", tmp / "l.sqlite")
            rows = {r["selection_id"]: r for r in store.fetch_rows(tmp / "l.sqlite", "fixture_id = ?", (1,))}
            self.assertEqual(rows["A"]["p_shadow_local_bias"], 0.61)


class IngestSettlementTests(unittest.TestCase):
    def test_mapeo_y_llm_en_fila_correcta(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = tmp / "l.sqlite"
            cierre = tmp / "c.json"
            doc = _cierre()
            doc["fixtures"][0]["comparisons"] = [_cmp(s) for s in ("A", "B", "C", "D")]
            cierre.write_text(json.dumps(doc), encoding="utf-8")
            ledger_cli.ingest_cierre(cierre, db)
            liq = {
                "schema_version": "1.1-hour-batch-settlement", "fixture_id": 1,
                "settled_at_utc": "2026-12-02T23:00:00+00:00",
                "llm_decision": {"status": "OK", "reason": None, "decision_block": {
                    "decision": "PICK", "selection_id": "A", "stake_pct": 0.5,
                    "veto_reasons": [], "ratifies_quant_decision": False}},
                "selections": [
                    {"selection_id": "A", "status": "SETTLED", "outcome": True},
                    {"selection_id": "B", "status": "SETTLED", "outcome": False},
                    {"selection_id": "C", "status": "SETTLED", "outcome": "PUSH"},
                    {"selection_id": "D", "status": "NOT_SUPPORTED", "outcome": "NOT_SUPPORTED"},
                    {"selection_id": "Z", "status": "SETTLED", "outcome": True},
                    {"status": "SETTLED", "outcome": True},
                ],
            }
            lp = tmp / "liquidacion.json"
            lp.write_text(json.dumps(liq), encoding="utf-8")
            counters = ledger_cli.ingest_settlement(lp, db)
            self.assertEqual(counters, {"settled": 4, "missing_in_ledger": 1, "skipped_no_selection_id": 1})
            rows = {r["selection_id"]: r for r in store.fetch_rows(db, "fixture_id = ?", (1,))}
            self.assertEqual((rows["A"]["result"], rows["A"]["settlement_status"]), (1, "SETTLED"))
            self.assertEqual((rows["B"]["result"], rows["B"]["settlement_status"]), (0, "SETTLED"))
            self.assertEqual((rows["C"]["result"], rows["C"]["settlement_status"]), (None, "VOID"))
            self.assertEqual((rows["D"]["result"], rows["D"]["settlement_status"]), (None, "NOT_SUPPORTED"))
            self.assertEqual((rows["A"]["llm_decision"], rows["A"]["llm_stake_pct"], rows["A"]["llm_ratifies"]),
                             ("PICK", 0.5, 0))
            self.assertIsNone(rows["B"]["llm_decision"])


class IngestRunAndQueryTests(unittest.TestCase):
    def test_ingest_run_y_query(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = tmp / "ledger.sqlite"
            pkt_dir = tmp / "run1/hour_batches/2026-12-02_1400/packets/p1"
            ref_dir = pkt_dir / "refresh/2026-12-02_13-00_sin-xi"
            fx_dir = ref_dir / "1"
            fx_dir.mkdir(parents=True)
            (pkt_dir / "lote.json").write_text(json.dumps({
                "packet_id": "p1",
                "eval_dir": str(tmp / "run1"),
                "hour_madrid": "2026-12-02T14:00:00+01:00",
                "fixtures": [{
                    "fixture_id": 1, "bwin_event_id": "E1", "home": "Local", "away": "Visita",
                    "kickoff_madrid": "2026-12-02T14:00:00+01:00",
                    "football_context": {"competition": "Liga"},
                    "priced_and_linked_options": [{
                        "selection_id": "A", "market_family": "GOALS_FT",
                        "market_header_literal": "Total goles", "selection_literal": "Más de 2.5",
                        "odd": 2.35, "quant_policy": {"p_model": 0.5, "ev_model": 0.1},
                    }],
                }],
            }), encoding="utf-8")
            (pkt_dir / "prefinalistas.json").write_text(json.dumps({
                "packet_id": "p1",
                "candidates": [{"fixture_id": 1, "selection_id": "A", "role": "prefinalist",
                                "case_for": "Tesis", "lineup_condition": "Sin XI"}],
            }), encoding="utf-8")
            (ref_dir / "cierre.json").write_text(json.dumps(_cierre()), encoding="utf-8")
            (fx_dir / "liquidacion.json").write_text(json.dumps({
                "schema_version": "1.1-hour-batch-settlement", "fixture_id": 1,
                "settled_at_utc": "2026-12-02T16:00:00+00:00",
                "selections": [{"selection_id": "A", "status": "SETTLED", "outcome": True}],
            }), encoding="utf-8")

            res = ledger_cli.ingest_run(tmp / "run1", db)
            self.assertEqual(res["shortlists_files"], 1)
            self.assertEqual(res["candidates_inserted"], 1)
            # "A" (único en lote.json) ya queda registrado como observación "paper" por
            # ingest_lote_observations (Paso 2, docs/PLAN_CORRECCION_FLUJO.md) antes de que el
            # cierre la encuentre y la actualice; solo "C" (ajena al lote) llega como inserción
            # nueva desde ingest_cierre_doc.
            self.assertEqual(res["lote_obs_inserted"], 1)
            self.assertEqual(res["obs_inserted"], 1)
            self.assertEqual(res["obs_updated"], 1)
            self.assertEqual(res["settled"], 1)
            _, view_rows = store.query_readonly(db, "SELECT origin, match_name, pnl_1u FROM v_resultados_completos")
            self.assertEqual(len(view_rows), 1)
            self.assertEqual((view_rows[0]["origin"], view_rows[0]["match_name"], view_rows[0]["pnl_1u"]),
                             ("LLM", "Local vs Visita", 1.35))

    def test_capa1_tablas_dedicadas_completas(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = tmp / "ledger.sqlite"
            run_dir = tmp / "outputs/discovery/2026-12-02_1500_0300_fase1"
            pkt_dir = run_dir / "hour_batches/2026-12-02_1800/packets/p1"
            ev_dir = pkt_dir / "events/101"
            ref_dir = pkt_dir / "refresh/2026-12-02_17-30-00_xi-confirmado"
            fx_dir = ref_dir / "101"
            matches_dir = tmp / "outputs/matches/7999001/market_phase2"
            for d in (run_dir / "prospective_trial/bwin", ev_dir, fx_dir, matches_dir):
                d.mkdir(parents=True, exist_ok=True)

            (run_dir / "fixtures_major.json").write_text(json.dumps({
                "generated_at_utc": "2026-12-02T10:00:00+00:00",
                "source_window": {"start_madrid": "2026-12-02T15:00:00", "end_madrid": "2026-12-03T03:00:00"},
                "policy": {"competition_tier": "TOP_TIER_AND_SENIOR_CUPS"},
                "counts": {"input": 1, "eligible": 1, "review": 0, "excluded": 0},
                "fixtures": [{"fixture_id": 101, "home": "Equipo A", "away": "Equipo B", "league": "La Liga",
                              "country": "Spain", "kickoff_madrid": "2026-12-02T18:30:00+01:00",
                              "filter_status": "ELIGIBLE", "referee": "Árbitro X"}],
            }), encoding="utf-8")
            (run_dir / "prospective_trial/bwin/bwin_discovery.json").write_text(json.dumps({
                "matches": [{"fixture_id": 101, "bwin_event_id": "7999001", "bwin_url": "https://bwin/7999001",
                             "identity_status": "VERIFIED"}],
            }), encoding="utf-8")
            cat_path = ev_dir / "catalogo.json"
            cat_path.write_text(json.dumps({
                "event_id": "7999001", "fixture_id": 101, "captured_at_utc": "2026-12-02T14:00:00+00:00",
                "source_txt_sha256": "sha_txt_1", "total_selections": 1,
                "entries": [{"selection_id": "A", "market_family": "GOALS_FT", "canonical_key": "over_2_5",
                             "market_header_literal": "Total de goles", "selection_literal": "Más de 2,5",
                             "direction": "over", "line": "2.5", "odd": 2.10,
                             "commercial_coverage": "VERIFIED_STANDARD", "settlement_status": "VERIFIED"}],
            }), encoding="utf-8")
            (pkt_dir / "lote.json").write_text(json.dumps({
                "packet_id": "p1", "eval_dir": str(run_dir), "hour_madrid": "2026-12-02T18:00:00+01:00",
                "fixtures": [{
                    "fixture_id": 101, "bwin_event_id": "7999001", "home": "Equipo A", "away": "Equipo B",
                    "kickoff_madrid": "2026-12-02T18:30:00+01:00", "all_markets_view_status": "VERIFIED",
                    "price_status": "LIVE_SNAPSHOT", "catalog": str(cat_path),
                    "snapshot": {"path": "/tmp/cap.txt", "sha256": "sha_txt_1", "captured_at_utc": "2026-12-02T14:00:00+00:00"},
                    "football_context": {"competition": "La Liga"},
                    "priced_and_linked_options": [{"selection_id": "A", "market_family": "GOALS_FT",
                                                   "market_header_literal": "Total de goles", "selection_literal": "Más de 2,5",
                                                   "odd": 2.10, "quant_policy": {"p_model": 0.55, "ev_model": 0.12}}],
                }],
            }), encoding="utf-8")
            (pkt_dir / "prefinalistas_quant_auto.json").write_text(json.dumps({
                "packet_id": "p1",
                "candidates": [{"fixture_id": 101, "selection_id": "A", "role": "prefinalist",
                                "case_for": "[AUTO-QUANT] Over", "lineup_condition": "Sin XI"}],
            }), encoding="utf-8")
            rep_md = ev_dir / "gemini_7999001_focused.md"
            rep_md.write_text("fixture_id: 101\nevent_id: 7999001\nHallazgo clave.\n", encoding="utf-8")
            aud_path = fx_dir / "auditoria_informes.json"
            aud_path.write_text(json.dumps({
                "accepted": [{"source": "gemini", "path": str(rep_md), "sha256": "sha_gem_1",
                              "identity_binding": "EXACT_ID", "timestamp_status": "VERIFIED_PREMATCH",
                              "citation_urls": ["https://a.example/1"], "has_source_registry": True}],
                "rejected": [], "ignored": [],
            }), encoding="utf-8")
            lineup_doc = {
                "fixture_id": 101, "event_id": "7999001", "refreshed_at_utc": "2026-12-02T17:30:00+00:00",
                "lineup_status": "LINEUPS_API_CONFIRMED", "confirmed_complete_22": True,
                "formations": {"home": "4-3-3", "away": "4-4-2"},
                "coaches": {"home": {"name": "Coach A"}, "away": {"name": "Coach B"}},
                "api_roster": [
                    {"role": "TITULAR", "player_id": 11, "name": "Jugador Local", "side": "home", "pos": "F", "grid": "4:1", "number": 9},
                    {"role": "SUPLENTE", "player_id": 22, "name": "Jugador Visita", "side": "away", "pos": "M", "grid": None, "number": 8},
                ],
            }
            (matches_dir / "lineup_refresh_7999001.json").write_text(json.dumps(lineup_doc), encoding="utf-8")
            (ref_dir / "cierre.json").write_text(json.dumps({
                "packet_id": "p1", "eval_dir": str(run_dir), "evaluated_at_utc": "2026-12-02T17:31:00+00:00",
                "fixtures": [{
                    "fixture_id": 101, "bwin_event_id": "7999001", "league_id": 140,
                    "kickoff_utc": "2026-12-02T17:30:00+00:00", "lineup": lineup_doc,
                    "research": {"audit_path": str(aud_path)},
                    "comparisons": [_cmp("A", "2.10")],
                    "execution_ticket": {"allocations": [{"selection_id": "A", "decision": "BET", "stake_pct_bank": 1.0}]},
                }],
            }), encoding="utf-8")
            (fx_dir / "resultado_cierre_llm.md").write_text(
                "DECISIÓN: PICK\n\n```json\n"
                '{"decision": "PICK", "selection_id": "A", "stake_pct": 1.0, "veto_reasons": [], "ratifies_quant_decision": true}\n'
                "```\n", encoding="utf-8"
            )
            (fx_dir / "liquidacion.json").write_text(json.dumps({
                "schema_version": "1.1-hour-batch-settlement", "fixture_id": 101,
                "cierre_json_path": str(ref_dir / "cierre.json"),
                "final_score": {"hg": 2, "ag": 1, "status": "FT"},
                "settled_at_utc": "2026-12-02T20:30:00+00:00",
                "llm_decision": {"status": "OK", "decision_block": {
                    "decision": "PICK", "selection_id": "A", "stake_pct": 1.0,
                    "veto_reasons": [], "ratifies_quant_decision": True}},
                "selections": [{"selection_id": "A", "status": "SETTLED", "outcome": True}],
            }), encoding="utf-8")

            res = ledger_cli.ingest_run(tmp / "outputs/discovery", db, matches_root=tmp / "outputs/matches")
            self.assertEqual(res["runs_upserted"], 1)
            self.assertEqual(res["fixtures_inserted"], 1)
            self.assertEqual(res["bwin_quotes_inserted"], 1)
            self.assertGreaterEqual(res["lineups_upserted"], 1)
            self.assertEqual(res["research_reports_upserted"], 1)
            self.assertEqual(res["llm_decisions_upserted"], 1)

            _, summary = store.query_readonly(db, "SELECT * FROM v_partidos_resumen")
            self.assertEqual(len(summary), 1)
            row = summary[0]
            self.assertEqual(row["match_name"], "Equipo A vs Equipo B")
            self.assertEqual(row["bwin_event_id"], "7999001")
            self.assertEqual((row["home_coach"], row["away_coach"]), ("Coach A", "Coach B"))
            self.assertEqual(row["gemini_reports_accepted"], 1)
            self.assertEqual(row["latest_llm_decision"], "PICK")
            self.assertEqual((row["final_hg"], row["final_ag"]), (2, 1))
            _, players = store.query_readonly(db, "SELECT player_name, role FROM lineup_players ORDER BY side")
            self.assertEqual([(p["player_name"], p["role"]) for p in players],
                             [("Jugador Visita", "SUPLENTE"), ("Jugador Local", "TITULAR")])


if __name__ == "__main__":
    unittest.main()
