"""Informe por tramo de cuota (`ledger_cli.py odds-bands`)."""

from __future__ import annotations

import importlib.util
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path

from bet_engine.ledger import odds_bands, store

_spec = importlib.util.spec_from_file_location("ledger_cli", Path(__file__).resolve().parents[1] / "tools" / "ledger_cli.py")
ledger_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ledger_cli)


class OddsBandsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.db = Path(self._td.name) / "l.sqlite"
        # (fixture, sel, cuota, p_motor, resultado)
        rows = [
            (1, "a", 1.40, 0.75, 1),   # 1.40-1.49, motor con valor (0.75*1.40 = 1.05)
            (1, "b", 1.45, 0.60, 0),   # 1.40-1.49, motor sin valor
            (2, "c", 1.42, None, 1),   # 1.40-1.49, sin número del motor
            (2, "d", 3.50, 0.20, 0),   # 3.00+
            (3, "e", 2.00, 0.50, None),  # sin liquidar: fuera
        ]
        for fid, sid, odd, p, _ in rows:
            store.upsert_observation(self.db, {"fixture_id": fid, "selection_id": sid, "odd_open": odd,
                                               "p_model_eff": p, "market_family": "GOALS_FT",
                                               "kickoff_utc": f"2026-12-0{fid}T18:00:00+00:00"})
        with closing(sqlite3.connect(str(self.db))) as conn:
            for fid, sid, _, _, res in rows:
                conn.execute("UPDATE observations SET result = ? WHERE fixture_id = ? AND selection_id = ?",
                             (res, fid, sid))
            conn.commit()

    def test_band_of_limits(self) -> None:
        self.assertEqual(odds_bands.band_of(1.19), "1.01-1.19")
        self.assertEqual(odds_bands.band_of(1.20), "1.20-1.29")
        self.assertEqual(odds_bands.band_of(2.99), "2.20-2.99")
        self.assertEqual(odds_bands.band_of(15.0), "3.00+")

    def test_report_by_band(self) -> None:
        rep = odds_bands.odds_band_report(self.db)
        self.assertEqual(rep["status"], "OK")
        self.assertEqual(rep["total"]["n"], 4)
        bands = {b["band"]: b for b in rep["bands"]}
        self.assertEqual(set(bands), {"1.40-1.49", "3.00+"})
        mid = bands["1.40-1.49"]
        self.assertEqual((mid["n"], mid["fixtures"]), (3, 2))
        self.assertAlmostEqual(mid["hit_rate"], 2 / 3, places=4)
        self.assertAlmostEqual(mid["roi_flat"], (0.40 - 1 + 0.42) / 3, places=4)
        self.assertNotIn("by_model", mid)

    def test_split_model_and_min_p(self) -> None:
        rep = odds_bands.odds_band_report(self.db, split_model=True)
        mid = next(b for b in rep["bands"] if b["band"] == "1.40-1.49")
        self.assertEqual({k: v["n"] for k, v in mid["by_model"].items()},
                         {odds_bands.MODEL_VALUE: 1, odds_bands.MODEL_NO_VALUE: 1, odds_bands.MODEL_MISSING: 1})
        only_high = odds_bands.odds_band_report(self.db, min_p_model=0.70)
        self.assertEqual(only_high["total"]["n"], 1)
        self.assertEqual(odds_bands.odds_band_report(self.db, since="2026-12-05")["status"], "SIN_DATOS")

    def test_cli_table(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = ledger_cli.main(["odds-bands", "--split-model", "--db", str(self.db)])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("1.40-1.49", out)
        self.assertIn("con valor", out)
        self.assertIn("Total: 4 selecciones de 2 partidos", out)


if __name__ == "__main__":
    unittest.main()
