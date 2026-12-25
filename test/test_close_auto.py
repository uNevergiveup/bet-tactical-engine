"""CLV de las apuestas con la captura de cierre y tarea automática (decisión del usuario, 2026-12-23)."""

import json
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import close_auto  # noqa: E402
from bet_engine.ledger import llm_pivots, placed_bets, store  # noqa: E402

KICK = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)


def at(minutes):
    return (KICK - timedelta(minutes=minutes)).isoformat()


class Base(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "ledger.sqlite"
        llm_pivots.ensure_table(self.db)
        placed_bets.ensure_table(self.db)

    def pivot(self, fid, sel="S", kind="RESPALDO", status=None, kickoff=None):
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO llm_pivots (fixture_id, refresh_id, selection_id, kind, odd_at_pivot, kickoff_utc, "
                         "registered_at_utc, settlement_status, response_path) VALUES (?,?,?,?,1.4,?,'2026-12-01T10:00:00+00:00',?,?)",
                         (fid, "r", sel, kind, kickoff or KICK.isoformat(), status,
                          "/runs/R/hour_batches/2026-12-23_1900/packets/p/r.md"))

    def snapshot(self, fid, minutes, odd, sel="S", stage="CIERRE_MERCADO"):
        sha = f"{fid}-{minutes}"
        store.upsert_bwin_snapshot(self.db, {"fixture_id": fid, "txt_sha256": sha, "captured_at_utc": at(minutes),
                                             "stage": stage},
                                   [{"snapshot_sha256": sha, "fixture_id": fid, "selection_id": sel, "odd": odd}])

    def bet(self, fid, odd=1.31, sel="S"):
        placed_bets.record_placed_bet(self.db, fixture_id=fid, selection_id=sel, odd=odd, stake_pct=1)


class BetCloseTest(Base):
    def test_usa_la_ultima_captura_de_cierre_dentro_de_la_ventana(self):
        self.pivot(1)
        self.bet(1)
        self.snapshot(1, 50, 1.20)  # fuera de los 30 min
        self.snapshot(1, 25, 1.35)
        self.snapshot(1, 9, 1.29)
        self.snapshot(1, 5, 1.10, stage="refresh")
        self.snapshot(1, -3, 1.01)  # ya empezado
        (row,) = placed_bets.apply_close_odds(self.db, 1)
        self.assertEqual((row["odd_last_seen"], row["clv_pct"]), (1.29, round(1.31 / 1.29 - 1, 4)))
        self.assertEqual(placed_bets.placed_bets(self.db)[0]["clv_pct"], row["clv_pct"])

    def test_sin_cierre_valido_no_escribe(self):
        self.pivot(1)
        self.bet(1)
        self.snapshot(1, 50, 1.20)
        self.assertEqual(placed_bets.apply_close_odds(self.db, 1), [])
        self.assertIsNone(placed_bets.placed_bets(self.db)[0]["clv_pct"])

    def test_estados(self):
        for fid, status in ((1, None), (2, None), (3, "WITHDRAWN")):
            self.pivot(fid, status=status)
            self.bet(fid)
        self.bet(4)  # sin hora de inicio conocida
        self.snapshot(2, 9, 1.29)
        placed_bets.apply_close_odds(self.db, 2)
        rows = placed_bets.placed_bets(self.db)

        def states(minutes):
            now = KICK - timedelta(minutes=minutes)
            return [r["cierre_estado"] for r in placed_bets.with_close_state(self.db, rows, now=now)]

        self.assertEqual(states(60), ["EN_ESPERA", "CAPTURADO", "RETIRADO", None])
        self.assertEqual(states(1), ["NO_CAPTURADO", "CAPTURADO", "RETIRADO", None])


class CloseAutoTest(Base):
    def ids(self, minutes):
        return [x["fixture_id"] for x in close_auto.due(self.db, KICK - timedelta(minutes=minutes))]

    def test_solo_respaldo_o_apuesta_en_ventana_y_sin_capturar(self):
        self.pivot(1)
        self.pivot(2, kind="PIVOT")
        self.pivot(3, kind="PIVOT")
        self.bet(3)
        self.pivot(4, status="WITHDRAWN")
        self.pivot(5)
        self.snapshot(5, 11, 1.3)
        self.pivot(6)
        self.snapshot(6, 25, 1.3)  # captura manual temprana: se repite más cerca del inicio
        self.assertEqual(self.ids(9), [1, 3, 6])
        self.assertEqual(self.ids(13), [])
        self.assertEqual(self.ids(1), [])

    def test_comando_por_lote(self):
        self.pivot(1)
        self.pivot(2)
        ((args, ids),) = close_auto.commands(close_auto.due(self.db, KICK - timedelta(minutes=9)))
        self.assertEqual(ids, [1, 2])
        self.assertEqual(args, ["hour-batch-close-capture", "--eval-dir", "/runs/R", "--hour", "19:00", "--date",
                                "2026-12-23", "--fixture-id", "1", "--fixture-id", "2", "--confirm-external"])

    def test_estado_y_reintento_de_lo_fallido(self):
        self.pivot(1)
        self.pivot(2)
        calls, self.notes = [], []

        def fake(cmd, **_):
            calls.append(cmd)
            if len(calls) == 1:
                self.snapshot(1, 9, 1.3)
            return SimpleNamespace(stdout="  2: captura fallida (TIMEOUT)\n", stderr="", returncode=0)

        state = close_auto.tick(self.root, self.db, KICK - timedelta(minutes=9), run=fake, notify=self.notes.append)
        self.assertEqual(state["capturados"], [1])
        self.assertEqual(state["fallidos"], [{"fixture_id": 2, "motivo": "2: captura fallida (TIMEOUT)"}])
        close_auto.tick(self.root, self.db, KICK - timedelta(minutes=4), run=fake, notify=self.notes.append)
        self.assertEqual([a for a in calls[1] if a in ("1", "2")], ["2"])
        close_auto.tick(self.root, self.db, KICK + timedelta(minutes=5), run=fake, notify=self.notes.append)
        self.assertEqual(len(calls), 2)
        saved = json.loads((self.root / close_auto.STATE).read_text())
        self.assertEqual(saved["ultima_ejecucion_utc"], (KICK + timedelta(minutes=5)).isoformat())
        self.assertEqual(saved["fallidos"][0]["fixture_id"], 2)
        # El partido 2 empezó sin cuota de cierre: se avisa una sola vez y queda en el estado.
        self.assertEqual(saved["sin_captura_24h"], [2])
        close_auto.tick(self.root, self.db, KICK + timedelta(minutes=10), run=fake, notify=self.notes.append)
        self.assertEqual(len(self.notes), 1)
