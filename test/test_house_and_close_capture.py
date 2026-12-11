"""Todo en la casa activa y captura de cierre para el CLV (decisiones del usuario, 2026-12-11)."""

import argparse
import io
import json
import sqlite3
import tempfile
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase, mock

import bookmakers
import prematch_hour_batch as hb
import prematch_steps
from bet_engine.ledger import llm_pivots, store


class HouseTextTest(TestCase):
    def test_casa_for_path_and_localized_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            prompt = run / "hour_batches" / "2026-12-11_1800" / "packets" / "p" / "encargo.md"
            prompt.parent.mkdir(parents=True)
            self.assertEqual(bookmakers.casa_for_path(prompt), "bwin")  # corrida antigua sin casa.json
            bookmakers.bind_run_bookmaker(run, "yosports")
            self.assertEqual(bookmakers.casa_for_path(prompt), "yosports")
            self.assertIsNone(bookmakers.casa_for_path(Path(tmp) / "suelto.md"))
            hb._write_markdown(prompt, ["# Encargo", "", "Cuota literal de Bwin y política Bwin/Opta.",
                                        "Clave `bwin_event_id` y BwinMarketEvaluator.", "fin"])
            text = prompt.read_text(encoding="utf-8")
        self.assertIn("Casa activa: YoSports", text)
        self.assertIn("Cuota literal de YoSports y política YoSports/Opta.", text)
        self.assertIn("`bwin_event_id`", text)
        self.assertIn("BwinMarketEvaluator", text)
        self.assertEqual(bookmakers.localize_text("cuota Bwin", "bwin"), "cuota Bwin")


def _insert(db, **row):
    base = {"refresh_id": "r", "kind": "RESPALDO", "market_family": "GOALS_FT", "selection_literal": "Más de 1,5",
            "odd_at_pivot": 1.40, "registered_at_utc": "x", "captured_at_utc": "2026-12-11T16:00:00+00:00",
            "kickoff_utc": "2026-12-11T18:00:00+00:00"}
    base.update(row)
    with sqlite3.connect(db) as conn:
        conn.execute(f"INSERT INTO llm_pivots ({', '.join(base)}) VALUES ({', '.join('?' for _ in base)})",
                     tuple(base.values()))


class LedgerByHouseTest(TestCase):
    def test_reports_split_by_house_and_provisional_clv(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            db = base / "ledger.sqlite"
            llm_pivots.ensure_table(db)
            yo, bw = base / "yo", base / "bw"
            for run in (yo, bw):
                (run / "hour_batches").mkdir(parents=True)
            bookmakers.bind_run_bookmaker(yo, "yosports")
            _insert(db, fixture_id=1, selection_id="a", result=1, settlement_status="SETTLED", profit_units=0.4,
                    response_path=str(yo / "hour_batches" / "r.md"))
            _insert(db, fixture_id=2, selection_id="b", result=0, settlement_status="SETTLED", profit_units=-1.0,
                    response_path=str(bw / "hour_batches" / "r.md"))
            _insert(db, fixture_id=3, selection_id="SEL", response_path=str(yo / "hour_batches" / "r.md"))
            report = llm_pivots.backup_report(db)
            self.assertEqual(set(report["by_house"]), {"yosports", "bwin"})
            self.assertEqual(llm_pivots.backup_report(db, casa="yosports")["settled"], 1)
            store.upsert_bwin_snapshot(db, {"fixture_id": 3, "txt_sha256": "h", "captured_at_utc":
                                            "2026-12-11T17:50:00+00:00", "stage": hb.CLOSE_CAPTURE_STAGE},
                                       [{"snapshot_sha256": "h", "fixture_id": 3, "selection_id": "SEL", "odd": 1.30}])
            rows = llm_pivots.apply_close_odds(db, 3)
        self.assertEqual((rows[0]["odd_close"], rows[0]["clv_pct"]), (1.30, round(1.40 / 1.30 - 1, 4)))


class CloseCaptureTest(TestCase):
    def test_captures_only_fixtures_with_pending_picks_near_kickoff(self):
        now = datetime(2026, 12, 11, 17, 40, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            folder = base / "hour_batches" / "2026-12-11_1800"
            refresh = folder / "packets" / "p" / "refresh" / "2026-12-11_16-00-00_auto"
            refresh.mkdir(parents=True)
            fixtures = [{"fixture_id": fid, "bwin_event_id": f"e{fid}", "home": "A", "away": "B",
                         "kickoff_utc": (now + timedelta(minutes=lead)).isoformat()}
                        for fid, lead in ((1, 15), (2, 15), (3, 120))]
            (refresh / "cierre.json").write_text(json.dumps({"fixtures": fixtures}), encoding="utf-8")
            db = base / "ledger.sqlite"
            llm_pivots.ensure_table(db)
            for fid in (1, 3):
                _insert(db, fixture_id=fid, selection_id="SEL", kickoff_utc=fixtures[fid - 1]["kickoff_utc"])
            captured = []

            def fake_capture(steps, root, run, target, *, min_lead):
                captured.append(target["fixture_id"])
                return {"sha256": f"h{target['fixture_id']}", "captured_at_utc": now.isoformat(), "path": "x"}

            def fake_catalog(target, snapshot):
                return {"captured_at_utc": snapshot["captured_at_utc"],
                        "entries": [{"selection_id": "SEL", "odd": "1.35"}]}

            args = argparse.Namespace(root=base, eval_dir=base, hour=None, date=None, fixture_id=[], max_lead=None,
                                      db=db, confirm_external=True)
            with mock.patch.object(hb, "_scope", return_value=(base, base, now, folder)), \
                    mock.patch.object(hb, "_capture", fake_capture), mock.patch.object(hb, "_catalog", fake_catalog), \
                    mock.patch.object(prematch_steps, "_now_utc",
                                      side_effect=lambda v=None: now if v is None else datetime.fromisoformat(str(v))):
                out = io.StringIO()
                with redirect_stdout(out):
                    hb.close_capture(args, prematch_steps)
            row = [r for r in llm_pivots.pivots(db) if r["fixture_id"] == 1][0]
        self.assertEqual(captured, [1])  # el 2 no tiene picks; el 3 empieza en 2 h
        self.assertIn("SIN_PICKS_PENDIENTES", out.getvalue())
        self.assertIn("FALTAN_120_MIN", out.getvalue())
        self.assertEqual((row["odd_close"], row["clv_pct"]), (1.35, round(1.40 / 1.35 - 1, 4)))
