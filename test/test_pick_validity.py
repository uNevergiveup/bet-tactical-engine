"""Correcciones de la auditoría del 2026-12-25: plazo, respaldo descartado, freno, saldo real y avisos."""
import argparse
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import prematch_hour_batch as hb  # noqa: E402
import prematch_steps  # noqa: E402
from bet_engine.ledger import daily_pick, llm_pivots, pick_validity, picks_view, placed_bets, store  # noqa: E402
from test_backup_pick import CATALOG, FID, NUMBERS, _block, _md  # noqa: E402

KICK = "2026-12-20T20:00:00+00:00"


def pick(sel="A", odd=1.5):
    return {"selection_id": sel, "reason": "r", "odd_at_pivot": odd, "market_family": "GOALS_FT",
            "market_header_literal": "M", "selection_literal": sel}


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "l.sqlite"
        # Sin la fecha real de la fija del día: estos tests no dependen de la configuración ni del día en que se ejecutan.
        off = mock.patch.object(daily_pick, "CONFIG", Path(self.tmp.name) / "sin_fija.json")
        off.start()
        self.addCleanup(off.stop)
        store.init_db(self.db)
        llm_pivots.ensure_table(self.db)

    def record(self, fid=1, sel="A", odd=1.5, at="2026-12-20T15:00:00+00:00", refresh="R1", kick=KICK):
        return llm_pivots.record_pivots(self.db, fixture_id=fid, refresh_id=f"{refresh}#RESPALDO", kickoff_utc=kick,
                                        llm_decision="NO_BET", vetoed_selection_id=None, pivots=[pick(sel, odd)],
                                        kind="RESPALDO", now_utc=at)

    def settle(self, fid, won, odd=1.5, at=None):
        with closing(sqlite3.connect(self.db)) as c:
            c.execute("UPDATE llm_pivots SET result=?, settlement_status='SETTLED', profit_units=?, settled_utc=? "
                      "WHERE fixture_id=?", (int(won), odd - 1 if won else -1.0, at, fid))
            c.commit()

    def fixture(self, fid, kick=KICK):
        with closing(sqlite3.connect(self.db)) as c:
            cols = {r[1] for r in c.execute("PRAGMA table_info(fixtures)")}
            row = {k: v for k, v in {"fixture_id": fid, "home": "L", "away": "V", "kickoff_utc": kick,
                                     "first_seen_utc": kick, "updated_at_utc": kick}.items() if k in cols}
            c.execute(f"INSERT INTO fixtures ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
            c.commit()


class LateTest(LedgerCase):
    def test_a_minute_before_counts_and_at_kickoff_does_not(self):
        self.record(1, at="2026-12-20T19:59:00+00:00")
        self.record(2, at=KICK)
        self.record(3, at="2026-12-20T20:01:00+00:00")
        report = llm_pivots.backup_report(self.db)
        self.assertEqual((report["registered"], report["late"]), (1, 2))

    def test_late_row_does_not_replace_the_one_in_time(self):
        self.record(1, "A")
        self.assertEqual(self.record(1, "B", at="2026-12-20T21:00:00+00:00", refresh="R2")["late"], 1)
        rows = llm_pivots.pivots(self.db)
        self.assertEqual(pick_validity.current_backups(rows)[1]["selection_id"], "A")

    def test_after_kickoff_nothing_already_recorded_changes(self):
        self.record(1, "A", 1.5)
        self.assertEqual(self.record(1, "A", 1.9, at="2026-12-20T21:00:00+00:00")["frozen"], 1)
        self.record(1, "B", at="2026-12-20T21:00:00+00:00")
        self.assertEqual({r["selection_id"]: r["odd_at_pivot"] for r in llm_pivots.pivots(self.db)}["A"], 1.5)


class DiscardTest(LedgerCase):
    def discard(self, at="2026-12-20T18:00:00+00:00"):
        return llm_pivots.record_backup_discard(self.db, fixture_id=1, refresh_id="R2", kickoff_utc=KICK, reason="baja",
                                                now_utc=at)["estado"]

    def test_discarded_backup_stops_being_playable(self):
        self.fixture(1)
        self.record(1)
        self.assertEqual(self.discard(), "DESCARTADO")
        match = picks_view.list_picks(self.db)["matches"][0]
        self.assertIsNone(match["pick_jugable"])
        self.assertEqual(match["sin_pick_jugable_motivo"], "RESPALDO_DESCARTADO_EN_CIERRE")
        self.assertEqual(llm_pivots.backup_report(self.db)["registered"], 0)
        self.assertEqual(len(llm_pivots.pivots(self.db)), 1)  # la fila se conserva

    def test_a_new_backup_revokes_the_discard(self):
        self.record(1)
        self.discard()
        self.record(1, "B", at="2026-12-20T19:00:00+00:00", refresh="R3")
        self.assertEqual(llm_pivots.discarded_backups(self.db), {})

    def test_after_kickoff_it_cannot_be_discarded(self):
        self.record(1)
        self.assertEqual(self.discard(at="2026-12-20T20:30:00+00:00"), "FUERA_DE_PLAZO")
        self.assertEqual(llm_pivots.discarded_backups(self.db), {})


class DiscardCommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "ledger.sqlite"

    def check(self, block, refresh, catalog=True):
        folder = Path(self.tmp.name) / "refresh" / refresh
        (folder / str(FID)).mkdir(parents=True)
        path = folder / str(FID) / "catalogo_cierre.json"
        row = {"fixture_id": FID, "kickoff_utc": "2099-12-08T20:00:00+00:00", "comparisons": [],
               "execution_ticket": {"allocations": []}}
        if catalog:
            path.write_text(json.dumps({"entries": CATALOG}), encoding="utf-8")
            (folder / str(FID) / "numeros_motor.json").write_text(json.dumps(NUMBERS), encoding="utf-8")
            row.update(catalog=str(path), comparisons=[{"selection_id": "CAND"}])
        (folder / "cierre.json").write_text(json.dumps({"fixtures": [row]}), encoding="utf-8")
        response = folder / str(FID) / "resultado_cierre_llm.md"
        response.write_text(_md(block), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            rc = prematch_steps.cmd_check_cierre_decision(argparse.Namespace(
                response=response, cierre_json=folder / "cierre.json", fixture_id=FID, db=self.db))
        return rc, out.getvalue()

    def current(self):
        return pick_validity.current_backups(llm_pivots.pivots(self.db), llm_pivots.discarded_backups(self.db))

    def test_null_discards_missing_key_and_incomplete_packet_do_not(self):
        chosen = _block({"selection_id": "U45", "reason": "sólido"})
        self.assertEqual(self.check(chosen, "2026-12-08_r01_sin-xi")[0], 0)
        bare = {k: v for k, v in chosen.items() if k != "pick_respaldo"}
        rc, out = self.check(bare, "2026-12-08_r02_sin-xi")
        self.assertEqual(rc, 0, out)
        self.assertIn("sigue vigente", out)
        # Caso Bayern–Werder: `null` en un refresh sin catálogo no es un descarte.
        rc, out = self.check({**bare, "pick_respaldo": None}, "2026-12-08_r03_auto", catalog=False)
        self.assertEqual(rc, 0, out)
        self.assertIn(FID, self.current())
        rc, out = self.check({**bare, "pick_respaldo": None}, "2026-12-08_r04_auto")
        self.assertEqual(rc, 0, out)
        self.assertIn("RESPALDO DESCARTADO", out)
        self.assertEqual(self.current(), {})

    def test_explicit_reason_discards_without_catalog(self):
        chosen = _block({"selection_id": "U45", "reason": "sólido"})
        self.check(chosen, "2026-12-08_r01_sin-xi")
        bare = {k: v for k, v in chosen.items() if k != "pick_respaldo"}
        rc, out = self.check({**bare, "respaldo_descartado": "baja del portero"}, "2026-12-08_r02_auto", catalog=False)
        self.assertEqual(rc, 0, out)
        self.assertIn("baja del portero", out)
        self.assertEqual(self.current(), {})


class LaneTest(LedgerCase):
    def rows(self, results, start=9):
        for i, won in enumerate(results):
            day = f"2026-12-{start + i:02d}"
            self.record(100 + start + i, kick=f"{day}T20:00:00+00:00", at=f"{day}T10:00:00+00:00")
            self.settle(100 + start + i, won, at=f"{day}T23:00:00+00:00")

    def lane(self, now="2026-12-24T12:00:00+00:00"):
        return llm_pivots.backup_report(self.db, now_utc=now)["lane"]

    def test_paper_wins_do_not_lift_the_pause(self):
        self.rows([False] * 6 + [True] * 6)
        lane = self.lane()
        self.assertEqual((lane["state"], lane["playable"]), ("PAUSADO", False))
        self.assertLess(lane["drawdown_units"], 6)
        self.assertTrue(lane["status"].startswith("PAUSADO"))

    def test_only_the_user_resumes_and_the_brake_starts_again(self):
        self.rows([False] * 6)
        with self.assertRaises(ValueError):
            llm_pivots.resume_backup_lane(self.db, "  ")
        lane = llm_pivots.resume_backup_lane(self.db, "revisado", now_utc="2026-12-15T12:00:00+00:00")
        self.assertEqual((lane["state"], lane["drawdown_units"]), ("JUGABLE", 0.0))
        with self.assertRaises(ValueError):
            llm_pivots.resume_backup_lane(self.db, "otra vez", now_utc="2026-12-15T13:00:00+00:00")
        self.rows([False] * 5, start=16)
        self.assertEqual(self.lane()["state"], "JUGABLE")
        self.rows([False], start=21)
        self.assertEqual(self.lane()["state"], "PAUSADO")

    def test_started_and_unsettled_hold_the_lane(self):
        self.rows([False] * 5)
        self.record(1)
        self.assertEqual(self.lane("2026-12-20T19:00:00+00:00")["state"], "JUGABLE")
        held = self.lane("2026-12-20T20:30:00+00:00")
        self.assertEqual((held["state"], held["in_play"]), ("RETENIDO", 1))
        self.assertTrue(held["status"].startswith("PAUSADO"))
        self.settle(1, True)
        self.assertEqual(self.lane("2026-12-20T23:30:00+00:00")["state"], "JUGABLE")

    def test_the_brake_is_one_for_all_houses(self):
        self.rows([False] * 6)
        self.assertEqual(llm_pivots.backup_report(self.db, "yosports")["lane"]["state"], "PAUSADO")

    def test_view_shows_zero_units_and_bet_warns(self):
        self.rows([False] * 6)
        self.fixture(1, "2099-12-20T20:00:00+00:00")
        self.record(1, kick="2099-12-20T20:00:00+00:00")
        match = next(m for m in picks_view.list_picks(self.db)["matches"] if m["fixture_id"] == 1)
        self.assertEqual(match["pick_jugable"]["unidades"], 0.0)
        self.assertTrue(any("CARRIL_EN_PAUSA" in w for w in placed_bets._lane_warnings(self.db, 1, "A")))


class BalanceTest(LedgerCase):
    def test_result_comes_from_the_pick_and_units_from_your_odd(self):
        for fid, won in ((1, True), (2, False), (3, None)):
            self.record(fid)
            if won is not None:
                self.settle(fid, won)
        bets = [{"fixture_id": f, "selection_id": "A", "odd_taken": 1.4, "stake_amount": 10} for f in (1, 2, 3)]
        out = placed_bets.with_results(self.db, bets)
        self.assertEqual([b["resultado"] for b in out], ["GANADA", "PERDIDA", "PENDIENTE"])
        total = placed_bets.balance(out)
        self.assertEqual((total["unidades"], total["pendientes"]), (-0.6, 1))
        self.assertEqual(out[0]["importe_resultado"], 4.0)


class PublicExportTest(unittest.TestCase):
    def test_late_pick_never_reaches_the_web(self):
        import public_history_export as export

        def match(fid, at):
            return {"fixture_id": fid, "kickoff_utc": KICK, "kickoff_madrid": "2026-12-20T21:00:00+01:00",
                    "picks": [{"tipo": "RESPALDO", "vigente": True, "liquidacion": "GANADA", "registrado_utc": at}]}
        self.assertTrue(export._late(match(1, KICK), {"registrado_utc": KICK}))
        doc = export.build([match(1, "2026-12-20T20:10:00+00:00")])
        self.assertEqual((doc["partidos"], doc["excluidos"]["fuera_de_plazo"]), ([], 1))

    def test_label_does_not_claim_the_bet_was_placed_and_margin(self):
        import public_history_export as export

        self.assertNotIn("jugado", " ".join(export.PUBLIC_TYPES["RESPALDO"]).lower())
        self.assertIsNone(export._roi_margin([0.5]))
        self.assertAlmostEqual(export._roi_margin([0.4, -1.0, 0.4, 0.4]), 0.686, places=3)


class PacketTest(unittest.TestCase):
    def test_incomplete_packet_is_announced(self):
        self.assertIn("PAQUETE INCOMPLETO", "\n".join(hb._incomplete_packet_lines({"reason": "MODEL_LEAD_BELOW_30"})))
        with tempfile.NamedTemporaryFile() as f:
            self.assertEqual(hb._incomplete_packet_lines({"catalog": f.name, "engine_numbers": f.name}), [])

    def test_research_note(self):
        row = {"research": {"accepted_reports": [{"source": "gemini", "path": "/x/a.md", "fuentes_enlazadas": 0}]}}
        note = prematch_steps._research_use_note(row, {"informes_usados": ["b.md"]})
        self.assertIn("b.md", note)
        self.assertIn("sin comprobar", note)
        row["research"]["accepted_reports"][0]["fuentes_enlazadas"] = 3
        self.assertEqual(prematch_steps._research_use_note(row, {"informes_usados": ["a.md"]}), "")

    def test_code_fingerprint_changes_with_unsaved_edits(self):
        import subprocess

        from bet_engine.ledger import code_version

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertIsNone(code_version.current(root)["huella"])
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
            (root / "a.py").write_text("1")
            for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
                subprocess.run([*git, *cmd], cwd=root, check=True, capture_output=True)
            clean = code_version.current(root)
            (root / "a.py").write_text("2")
            dirty = code_version.current(root)
            self.assertEqual((clean["cambios_sin_guardar"], dirty["cambios_sin_guardar"]), (0, 1))
            self.assertNotEqual(clean["huella"], dirty["huella"])


class CalibrationExpiryTest(unittest.TestCase):
    def test_notice_and_data_age(self):
        from bet_engine.markets import calibration_accreditation as ca

        now = datetime(2026, 12, 25, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            doc = {"family": "BTTS", "generated_utc": (now - timedelta(days=1)).isoformat(),
                   "oos_window": {"end_utc": (now - timedelta(days=58)).isoformat()}}
            (Path(td) / "b.json").write_text(json.dumps(doc))
            self.assertIn("BTTS", ca.expiry_notice(now, Path(td)))
            doc["oos_window"]["end_utc"] = now.isoformat()
            (Path(td) / "b.json").write_text(json.dumps(doc))
            self.assertIsNone(ca.expiry_notice(now, Path(td)))


class NightStateTest(unittest.TestCase):
    def test_failed_night_is_saved_and_notified(self):
        from unittest.mock import patch

        import nightly_batches as nb

        with tempfile.TemporaryDirectory() as td, patch.object(nb, "_notify_macos") as notify:
            path = Path(td) / "estado.json"
            nb._finish("OK", "bien", day="2026-12-25", state_file=path)
            notify.assert_not_called()
            nb._finish("FASE1_SIN_TERMINAR", "falta el ranking", day="2026-12-25", state_file=path)
            notify.assert_called_once()
            self.assertTrue(json.loads(path.read_text())["requiere_atencion"])


if __name__ == "__main__":
    unittest.main()
