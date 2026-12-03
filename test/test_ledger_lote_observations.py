"""Ingesta de TODAS las opciones de un `lote.json` como observaciones "paper" (Paso 2 de
docs/PLAN_CORRECCION_FLUJO.md): `bet_engine.ledger.sync.ingest_lote_observations` y
`bet_engine.ledger.store.upsert_lote_observation`.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from bet_engine.ledger import store
from bet_engine.ledger.sync import ingest_lote_observations


def _option(selection_id, *, authorized=False, canonical_key="over_2_5_goals", odd="1.90",
            family="GOALS_FT", p_market_fair=None, blocking=None):
    return {
        "selection_id": selection_id,
        "market_family": family,
        "canonical_key": canonical_key,
        "market_header_literal": "Más/Menos 2.5",
        "selection_literal": "Más de 2.5",
        "odd": odd,
        "captured_at_utc": "2026-12-03T15:00:00Z",
        "quant_policy": {
            "bet_authorized": authorized,
            "evaluation_lane": "QUANT_CALIBRATED",
            "p_model_raw": 0.56,
            "p_model": 0.55,
            "p_market_fair": p_market_fair,
            "ev_model": 0.08 if authorized else -0.02,
            "raw_sample_n": 20,
            "effective_sample_n": 12.0,
            "calibration_level": "ACREDITADA" if authorized else "NO_ACREDITADA",
            "raw_kelly_stake_pct": 1.0 if authorized else 0.0,
            "blocking_reasons": blocking or [],
        },
    }


def _packet(fixture_id=1001, packet_id="p" * 32):
    return {
        "packet_id": packet_id,
        "fixtures": [{
            "fixture_id": fixture_id,
            "bwin_event_id": "E1",
            "kickoff_utc": "2026-12-03T19:00:00Z",
            "league_id": None,  # el lote nunca lo trae en el nivel superior
            "priced_and_linked_options": [
                _option("sel_auth", authorized=True, canonical_key="over_2_5_goals",
                        p_market_fair=0.50),
                _option("sel_blocked", authorized=False, canonical_key="under_2_5_goals",
                        p_market_fair=0.50,
                        blocking=["CALIBRACION_NO_ACREDITADA(NO_ARTIFACT_FOR_FAMILY)"]),
                _option("sel_no_devig", authorized=False, canonical_key="home_multigoal_2_4",
                        family="MULTIGOAL_TEAM", p_market_fair=None,
                        blocking=["DIVERGENCIA_MODELO_MERCADO_NO_VERIFICABLE(sin_p_market_fair)"]),
            ],
        }],
    }


class LoteObservationsIngestTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.db = Path(self._td.name) / "l.sqlite"

    def test_tres_opciones_generan_tres_filas(self) -> None:
        res = ingest_lote_observations(_packet(), self.db)
        self.assertEqual(res["inserted"], 3)
        self.assertEqual(res["updated"], 0)
        rows = {r["selection_id"]: r for r in store.fetch_rows(self.db)}
        self.assertEqual(set(rows), {"sel_auth", "sel_blocked", "sel_no_devig"})
        self.assertEqual(rows["sel_auth"]["tier"], "A")
        self.assertEqual(rows["sel_auth"]["bet_authorized"], 1)
        self.assertEqual(rows["sel_blocked"]["tier"], "C")
        self.assertEqual(rows["sel_blocked"]["bet_authorized"], 0)
        self.assertIn("CALIBRACION_NO_ACREDITADA", rows["sel_blocked"]["blocking_reasons"])
        self.assertIsNone(rows["sel_no_devig"]["p_market_fair_open"])
        self.assertEqual(rows["sel_auth"]["source_stage"], "prepare")
        # league_id no viene en el lote y no hay fila en `fixtures`: queda NULL, no se inventa.
        self.assertIsNone(rows["sel_auth"]["league_id"])

    def test_reingesta_del_mismo_lote_es_idempotente(self) -> None:
        ingest_lote_observations(_packet(), self.db)
        res2 = ingest_lote_observations(_packet(), self.db)
        self.assertEqual(res2["inserted"], 0)
        rows = store.fetch_rows(self.db)
        self.assertEqual(len(rows), 3)

    def test_league_id_se_resuelve_cruzando_tabla_fixtures(self) -> None:
        store.upsert_fixtures_batch(self.db, [{
            "fixture_id": 1001, "run_id": None, "bwin_event_id": "E1", "bwin_url": None,
            "identity_status": None, "home": "A", "home_id": None, "away": "B", "away_id": None,
            "country": None, "league": None, "league_id": 39, "season": None, "round": None,
            "kickoff_madrid": None, "kickoff_utc": "2026-12-03T19:00:00Z", "status": None,
            "filter_status": None, "filter_reason": None, "referee": None, "venue": None,
            "city": None, "gender": None, "category_level": None,
        }])
        ingest_lote_observations(_packet(), self.db)
        rows = store.fetch_rows(self.db)
        self.assertTrue(all(r["league_id"] == 39 for r in rows))

    def test_fila_liquidada_por_cierre_no_se_pisa(self) -> None:
        cierre_row = {
            "fixture_id": 1001, "selection_id": "sel_auth", "bwin_event_id": "E1",
            "league_id": None, "kickoff_utc": "2026-12-03T19:00:00Z",
            "market_family": "GOALS_FT", "canonical_key": "over_2_5_goals",
            "market_header_literal": "Más/Menos 2.5", "selection_literal": "Más de 2.5",
            "odd_open": 1.95, "odd_open_utc": "2026-12-03T18:00:00Z",
            "odd_last": 1.90, "odd_last_utc": "2026-12-03T18:30:00Z",
            "p_model_raw": 0.55, "p_model_eff": 0.55, "p_market_fair_open": 0.52,
            "p_market_fair_last": 0.52, "ev_model": 0.07, "evaluation_lane": "QUANT_CALIBRATED",
            "bet_authorized": 1, "stake_pct": 1.0, "source_cierre_sha256": "abc",
            "source_stage": "cierre", "result": 1, "settlement_status": "SETTLED",
            "settled_utc": "2026-12-04T00:00:00Z", "llm_decision": "PICK", "llm_stake_pct": 1.0,
            "llm_ratifies": 1, "tier": "A", "blocking_reasons": "[]", "raw_sample_n": 20.0,
            "effective_sample_n": 12.0, "calibration_level": "ACREDITADA", "packet_id": "x" * 32,
        }
        self.assertEqual(store.upsert_observation(self.db, cierre_row), "inserted")

        res = ingest_lote_observations(_packet(), self.db)
        self.assertEqual(res["inserted"], 2)  # sel_blocked, sel_no_devig
        self.assertEqual(res["skipped_cierre_protected"], 1)  # sel_auth ya está completo

        rows = {r["selection_id"]: r for r in store.fetch_rows(self.db)}
        sel_auth = rows["sel_auth"]
        self.assertEqual(sel_auth["odd_open"], 1.95)  # NO lo pisó el 1.90 del lote
        self.assertEqual(sel_auth["result"], 1)
        self.assertEqual(sel_auth["llm_decision"], "PICK")
        self.assertEqual(sel_auth["source_stage"], "cierre")

    def test_no_devig_deja_p_market_fair_open_nulo(self) -> None:
        ingest_lote_observations(_packet(), self.db)
        rows = {r["selection_id"]: r for r in store.fetch_rows(self.db)}
        self.assertIsNone(rows["sel_no_devig"]["p_market_fair_open"])
        self.assertEqual(rows["sel_no_devig"]["market_family"], "MULTIGOAL_TEAM")

    def test_plausibility_flag_se_propaga_desde_football_context(self) -> None:
        packet = {
            "packet_id": "q" * 32,
            "fixtures": [{
                "fixture_id": 2002, "kickoff_utc": "2026-12-03T19:00:00Z", "league_id": None,
                "football_context": {"standings": {
                    "home": {"status": "AVAILABLE", "points": 10, "played": 10},
                    "away": {"status": "AVAILABLE", "points": 25, "played": 10},
                }},
                "priced_and_linked_options": [{
                    "selection_id": "home_sel", "market_family": "MATCH_RESULT_1X2",
                    "canonical_key": "home_win", "market_header_literal": "1X2",
                    "selection_literal": "Local", "odd": "1.80",
                    "captured_at_utc": "2026-12-03T15:00:00Z",
                    "quant_policy": {
                        "bet_authorized": False, "evaluation_lane": "QUANT_CALIBRATED",
                        "p_model_raw": 0.60, "p_model": 0.58, "p_market_fair": 0.55,
                        "ev_model": -0.01, "raw_sample_n": 20, "effective_sample_n": 12.0,
                        "calibration_level": "ACREDITADA", "raw_kelly_stake_pct": 0.0,
                        "blocking_reasons": ["EV_CENTRAL_INSUFICIENTE(x)"],
                    },
                }],
            }],
        }
        ingest_lote_observations(packet, self.db)
        row = store.fetch_rows(self.db)[0]
        self.assertEqual(row["plausibility_flag"], "CONTRADICE_TABLA")


if __name__ == "__main__":
    unittest.main()
