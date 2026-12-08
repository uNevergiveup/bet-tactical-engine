"""Ciclo de vida de cuotas Bwin en el ledger (Paso 2 de docs/PLAN_FLUJO_ANTICIPADO.md):
`bet_engine.ledger.lifecycle`, `ledger_cli lifecycle-report` y la columna aditiva
`observations.hours_to_kickoff_open`.
"""

from __future__ import annotations

import io
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _extra in (_ROOT, _ROOT / "tools"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

import ledger_cli  # noqa: E402
from bet_engine.ledger import lifecycle, store  # noqa: E402
from bet_engine.ledger.sync import hours_between, ingest_lote_observations  # noqa: E402

KICKOFF = "2026-12-05T20:00:00+00:00"
T1, T2, T3 = "2026-12-04T10:00:00+00:00", "2026-12-05T08:00:00+00:00", "2026-12-05T17:00:00+00:00"


def _seed(db: Path, quotes: list[tuple[int, str, str, str, float]], *, kickoff: str = KICKOFF) -> None:
    """quotes: (fixture_id, snapshot_sha, captured_at, selection_id, odd)."""
    store.init_db(db)
    with closing(sqlite3.connect(db)) as conn:
        for fid in {q[0] for q in quotes}:
            conn.execute("INSERT OR IGNORE INTO fixtures(fixture_id, kickoff_utc) VALUES (?, ?)", (fid, kickoff))
        for fid, sha, cap in {(q[0], q[1], q[2]) for q in quotes}:
            conn.execute("INSERT INTO bwin_snapshots(fixture_id, txt_sha256, captured_at_utc, stage) VALUES (?,?,?,?)",
                         (fid, sha, cap, "prepare"))
        for fid, sha, _cap, sid, odd in quotes:
            conn.execute("INSERT INTO bwin_quotes(snapshot_sha256, fixture_id, selection_id, market_family, odd) "
                         "VALUES (?,?,?,?,?)", (sha, fid, sid, "GOALS_FT", odd))
        conn.commit()


class LifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.db = Path(self._td.name) / "l.sqlite"

    def _lifecycles(self):
        return {lc["selection_id"]: lc for lc in lifecycle.selection_lifecycles(lifecycle.load_quote_rows(self.db))}

    def test_baja_sube_desaparece_y_fixture_con_una_captura(self) -> None:
        _seed(self.db, [
            (1, "a", T1, "baja", 2.00), (1, "b", T2, "baja", 1.80), (1, "c", T3, "baja", 1.70),
            (1, "a", T1, "sube", 1.50), (1, "b", T2, "sube", 1.65), (1, "c", T3, "sube", 1.65),
            (1, "a", T1, "desaparece", 3.00), (1, "b", T2, "desaparece", 3.10),
            (2, "z", T1, "sola", 2.20),
        ])
        lcs = self._lifecycles()
        self.assertAlmostEqual(lcs["baja"]["move_rel"], -0.15)
        self.assertAlmostEqual(lcs["sube"]["move_rel"], 0.10)
        self.assertTrue(lcs["desaparece"]["disappeared"])
        self.assertAlmostEqual(lcs["desaparece"]["hours_to_kickoff_disappeared"], 3.0)
        self.assertFalse(lcs["baja"]["disappeared"])
        self.assertIsNone(lcs["sola"]["move_rel"])
        self.assertAlmostEqual(lcs["baja"]["hours_to_kickoff_first"], 34.0)

        report = lifecycle.lifecycle_report(list(lcs.values()))
        self.assertEqual(report["fixtures_with_2plus_captures"], 1)
        (group,) = report["groups"]
        self.assertEqual((group["market_family"], group["bucket"], group["selections"]), ("GOALS_FT", "24-36h", 3))
        self.assertEqual((group["down_pct"], group["up_pct"]), (33.3, 66.7))
        self.assertEqual(group["disappeared_pct"], 33.3)

    def test_insuficiente_con_una_sola_captura(self) -> None:
        _seed(self.db, [(2, "z", T1, "sola", 2.20)])
        report = lifecycle.lifecycle_report(lifecycle.selection_lifecycles(lifecycle.load_quote_rows(self.db)))
        self.assertEqual(report["status"], lifecycle.INSUFFICIENT_MESSAGE)
        out = io.StringIO()
        with redirect_stdout(out):
            ledger_cli.main(["lifecycle-report", "--db", str(self.db)])
        self.assertIn("INSUFICIENTE", out.getvalue())

    def test_tramos(self) -> None:
        self.assertEqual(lifecycle.hour_bucket(40), ">36h")
        self.assertEqual(lifecycle.hour_bucket(36), ">36h")
        self.assertEqual(lifecycle.hour_bucket(5.9), "<6h")
        self.assertEqual(lifecycle.hour_bucket(None), "SIN_KICKOFF")


class HoursToKickoffOpenTests(unittest.TestCase):
    def test_columna_aditiva_y_rellenada_al_ingerir(self) -> None:
        self.assertAlmostEqual(hours_between(T1, KICKOFF), 34.0)
        self.assertIsNone(hours_between(None, KICKOFF))
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "l.sqlite"
            packet = {"packet_id": "p", "fixtures": [{"fixture_id": 9, "kickoff_utc": KICKOFF, "priced_and_linked_options": [
                {"selection_id": "s1", "market_family": "GOALS_FT", "odd": "1.9", "captured_at_utc": T1,
                 "quant_policy": {"bet_authorized": False}}]}]}
            ingest_lote_observations(packet, db)
            store.init_db(db)  # migración idempotente
            (row,) = store.fetch_rows(db)
        self.assertAlmostEqual(row["hours_to_kickoff_open"], 34.0)


if __name__ == "__main__":
    unittest.main()
