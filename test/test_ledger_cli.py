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
        self.assertEqual(rows["C"]["p_model_raw"], 0.5)  # cae a p_model si no hay p_model_raw


if __name__ == "__main__":
    unittest.main()
