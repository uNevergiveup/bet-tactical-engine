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


if __name__ == "__main__":
    unittest.main()
