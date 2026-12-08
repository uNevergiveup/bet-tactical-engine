"""Liquidación "paper" de observaciones pendientes (Paso 3 de docs/PLAN_CORRECCION_FLUJO.md):
`bet_engine.ledger.paper_settlement.settle_paper_observations`. Siempre solo lectura, nunca de
red: el marcador final sale de un `liquidacion.json` ya escrito en disco.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from bet_engine.ledger import store
from bet_engine.ledger.paper_settlement import settle_paper_observations


def _row(selection_id, market_family, canonical_key, *, fixture_id=5001, kickoff="2026-12-01T15:00:00Z"):
    return {
        "fixture_id": fixture_id, "selection_id": selection_id, "bwin_event_id": "E1",
        "league_id": 39, "kickoff_utc": kickoff, "market_family": market_family,
        "canonical_key": canonical_key, "market_header_literal": "h", "selection_literal": "s",
        "odd_open": 1.90, "odd_open_utc": "t0", "p_model_raw": 0.5, "p_model_eff": 0.5,
        "p_market_fair_open": 0.5, "ev_model": 0.05, "evaluation_lane": "QUANT_CALIBRATED",
        "bet_authorized": 0, "stake_pct": 0.0, "source_cierre_sha256": None,
    }


class PaperSettlementTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.db = self.tmp / "l.sqlite"
        self.outputs = self.tmp / "outputs"

    def _write_liquidacion(self, fixture_id, hg, ag):
        folder = self.outputs / "discovery" / "run1" / str(fixture_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "liquidacion.json").write_text(json.dumps({
            "schema_version": "1.1-hour-batch-settlement", "fixture_id": fixture_id,
            "final_score": {"hg": hg, "ag": ag, "status": "FT"}, "selections": [],
        }), encoding="utf-8")

    def test_marcador_2_1_liquida_familias_soportadas(self) -> None:
        for sid, fam, ck in (
            ("over25", "GOALS_FT", "over_2_5_goals"),
            ("btts_yes", "BTTS", "btts_yes"),
            ("rag", "RESULT_AND_GOALS", "result_and_goals_home_win_over_2_5"),
            ("dc_x2", "DOUBLE_CHANCE", "double_chance_x2"),
        ):
            store.upsert_observation(self.db, _row(sid, fam, ck))
        self._write_liquidacion(5001, hg=2, ag=1)

        res = settle_paper_observations(
            self.db, now_utc="2026-12-01T20:00:00Z", min_hours_after_kickoff=3, outputs_root=self.outputs,
        )
        self.assertEqual(res["settled"], 4)
        self.assertEqual(res["sin_marcador"], 0)
        rows = {r["selection_id"]: r for r in store.fetch_rows(self.db)}
        self.assertEqual(rows["over25"]["result"], 1)
        self.assertEqual(rows["btts_yes"]["result"], 1)
        self.assertEqual(rows["rag"]["result"], 1)
        self.assertEqual(rows["dc_x2"]["result"], 0)
        for sid in ("over25", "btts_yes", "rag", "dc_x2"):
            self.assertEqual(rows[sid]["settlement_status"], "SETTLED")

    def test_familia_no_soportada_queda_not_supported(self) -> None:
        store.upsert_observation(self.db, _row("eh", "EUROPEAN_HANDICAP_1X2", "eh_m4_home"))
        self._write_liquidacion(5001, hg=2, ag=1)
        res = settle_paper_observations(
            self.db, now_utc="2026-12-01T20:00:00Z", min_hours_after_kickoff=3, outputs_root=self.outputs,
        )
        self.assertEqual(res["not_supported"], 1)
        row = store.fetch_rows(self.db)[0]
        self.assertIsNone(row["result"])
        self.assertEqual(row["settlement_status"], "NOT_SUPPORTED")

    def test_sin_liquidacion_json_no_toca_la_fila(self) -> None:
        store.upsert_observation(self.db, _row("x", "GOALS_FT", "over_2_5_goals"))
        res = settle_paper_observations(
            self.db, now_utc="2026-12-01T20:00:00Z", min_hours_after_kickoff=3, outputs_root=self.outputs,
        )
        self.assertEqual(res["sin_marcador"], 1)
        row = store.fetch_rows(self.db)[0]
        self.assertIsNone(row["result"])
        self.assertIsNone(row["settlement_status"])

    def test_kickoff_reciente_se_cuenta_como_too_early_y_no_se_toca(self) -> None:
        store.upsert_observation(self.db, _row("x", "GOALS_FT", "over_2_5_goals",
                                                kickoff="2026-12-01T19:00:00Z"))
        self._write_liquidacion(5001, hg=2, ag=1)
        res = settle_paper_observations(
            self.db, now_utc="2026-12-01T20:00:00Z", min_hours_after_kickoff=3, outputs_root=self.outputs,
        )
        self.assertEqual(res["too_early"], 1)
        self.assertEqual(res["settled"] + res["sin_marcador"], 0)

    def test_idempotente_fila_ya_liquidada_no_se_recuenta(self) -> None:
        store.upsert_observation(self.db, _row("x", "GOALS_FT", "over_2_5_goals"))
        self._write_liquidacion(5001, hg=2, ag=1)
        settle_paper_observations(self.db, now_utc="2026-12-01T20:00:00Z", outputs_root=self.outputs)
        res2 = settle_paper_observations(self.db, now_utc="2026-12-01T21:00:00Z", outputs_root=self.outputs)
        self.assertEqual(res2["settled"], 0)
        self.assertEqual(res2["sin_marcador"], 0)
        self.assertEqual(res2["too_early"], 0)
        row = store.fetch_rows(self.db)[0]
        self.assertEqual(row["result"], 1)


if __name__ == "__main__":
    unittest.main()
