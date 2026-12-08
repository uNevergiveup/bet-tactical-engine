"""Apuestas ya colocadas: el cierre las mantiene, mide CLV y solo aconseja sobre dinero nuevo."""

from __future__ import annotations

import io
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _extra in (_ROOT, _ROOT / "tools"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

import ledger_cli  # noqa: E402
import prematch_hour_batch as batch  # noqa: E402
from bet_engine.ledger import placed_bets, store  # noqa: E402


def _seed_quote(db: Path) -> None:
    store.init_db(db)
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO bwin_snapshots (fixture_id, captured_at_utc, txt_sha256) VALUES (7, '2026-12-04T10:00:00+00:00', 'h1')")
        conn.execute("""INSERT INTO bwin_quotes (snapshot_sha256, fixture_id, selection_id, market_header_literal,
                        selection_literal, odd) VALUES ('h1', 7, 'sel-over', 'Total de goles', 'Más de 2,5', 2.10)""")


def _portfolio(decision="NO_BET", odd=1.80, stake=0.0):
    return {"allocations": [{"selection_id": "sel-over", "market_header_literal": "Total de goles",
                             "selection_literal": "Más de 2,5", "odd": odd, "decision": decision,
                             "stake_pct_bank": stake}]}


class PlacedBetsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "ledger.sqlite"
        _seed_quote(self.db)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_registro_con_literales_y_validacion(self) -> None:
        row = placed_bets.record_placed_bet(self.db, fixture_id=7, selection_id="sel-over", odd=2.10, stake_pct=1.0)
        self.assertEqual((row["market_header_literal"], row["selection_literal"]), ("Total de goles", "Más de 2,5"))
        self.assertEqual(row["warnings"], [])
        with self.assertRaises(ValueError):
            placed_bets.record_placed_bet(self.db, fixture_id=7, selection_id="sel-over", odd=1.0, stake_pct=1.0)
        with self.assertRaises(ValueError):
            placed_bets.record_placed_bet(self.db, fixture_id=7, selection_id="sel-over", odd=2.0, stake_pct=5.0)
        unknown = placed_bets.record_placed_bet(self.db, fixture_id=7, selection_id="otra", odd=2.0, stake_pct=0.5)
        self.assertTrue(unknown["warnings"][0].startswith("SELECCION_NO_ENCONTRADA"))

    def test_cuota_baja_y_motor_sin_valor_mantener_y_no_anadir(self) -> None:
        placed_bets.record_placed_bet(self.db, fixture_id=7, selection_id="sel-over", odd=2.10, stake_pct=1.0)
        portfolio = _portfolio()
        reviews = batch._attach_placed_bets(portfolio, 7, db_path=self.db)
        (review,) = reviews
        self.assertTrue(review["keep"])
        self.assertEqual((review["movement"], review["advice"]), ("CUOTA_BAJO", "NO_AÑADIR"))
        self.assertAlmostEqual(review["clv_pct"], 2.10 / 1.80 - 1, places=3)
        self.assertEqual(portfolio["allocations"][0]["decision"], "NO_BET")  # el ticket no se toca
        self.assertIs(portfolio["allocations"][0]["already_placed"], review)
        (stored,) = placed_bets.placed_bets(self.db)
        self.assertEqual(stored["odd_last_seen"], 1.80)
        self.assertAlmostEqual(stored["clv_pct"], review["clv_pct"])

    def test_motor_autoriza_completar_hasta_su_stake(self) -> None:
        placed_bets.record_placed_bet(self.db, fixture_id=7, selection_id="sel-over", odd=2.10, stake_pct=0.5)
        (review,) = batch._attach_placed_bets(_portfolio("BET", 2.10, 1.2), 7, db_path=self.db)
        self.assertEqual((review["advice"], review["stake_pct_remaining"], review["movement"]),
                         ("PUEDES_COMPLETAR", 0.7, "SIN_CAMBIO"))
        placed_bets.record_placed_bet(self.db, fixture_id=7, selection_id="sel-over", odd=2.10, stake_pct=0.7)
        (review,) = batch._attach_placed_bets(_portfolio("BET", 2.10, 1.2), 7, db_path=self.db)
        self.assertEqual((review["advice"], review["stake_pct_remaining"]), ("YA_COMPLETA", 0.0))

    def test_sin_ledger_o_sin_apuestas_no_hace_nada(self) -> None:
        self.assertEqual(batch._attach_placed_bets(_portfolio(), 7, db_path=Path(self._tmp.name) / "no.sqlite"), [])
        self.assertEqual(batch._attach_placed_bets(_portfolio(), 7, db_path=self.db), [])

    def test_cli_place_bet_y_listado(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = ledger_cli.main(["place-bet", "--fixture-id", "7", "--selection-id", "sel-over", "--odd", "2.10",
                                    "--stake-pct", "1", "--db", str(self.db)])
            ledger_cli.main(["placed-bets", "--db", str(self.db)])
        self.assertEqual(code, 0)
        self.assertIn("✓ Apuesta #1 registrada", out.getvalue())
        self.assertIn("Total de goles", out.getvalue())


if __name__ == "__main__":
    unittest.main()
