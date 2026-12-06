"""Logs amigables: consola resumida, log completo, estado y qué hacer, fila en command_runs."""

from __future__ import annotations

import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bet_engine.ops import run_log  # noqa: E402

NOISY_PREPARE = [
    "$ /x/.venv/bin/python -B scraper_bwin.py --event 123",
    "DEBUG scroll 1/40 ok",
    "selector .market-row encontrado 312 veces",
    "[hour-batch-prepare] 1001 REVISABLE",
    "[hour-batch-prepare] 1002 PRECIO_PENDIENTE | SNAPSHOT_STALE",
    "  [WARN] lineup_risk no calculado para 1002: sin descanso",
    "  [WARN] lineup_risk no calculado para 1002: sin descanso",
    "[ledger-db] prepare outputs/ledger/ledger.sqlite | fixtures=2",
    "  lote_json: /runs/p/lote.json",
    "  prompt_analista_cuotas: /runs/p/prompt.md",
]


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class RunSummaryTests(unittest.TestCase):
    def test_filtra_ruido_y_traduce_estados(self) -> None:
        summary = run_log.RunSummary("hour-batch-prepare")
        shown = [s for s in (summary.feed(line) for line in NOISY_PREPARE) if s is not None]
        self.assertEqual(shown, ["▸ scraper_bwin.py", "  ✓ partido 1001: REVISABLE",
                                 "  … partido 1002: PRECIO_PENDIENTE (SNAPSHOT_STALE)",
                                 "  ⚠ lineup_risk no calculado para 1002: sin descanso"])
        result = summary.as_dict(0)
        self.assertEqual(result["overall"], "CON_PENDIENTES")
        self.assertEqual(result["status_counts"], {"REVISABLE": 1, "PRECIO_PENDIENTE": 1})
        self.assertEqual(result["artifacts"]["lote_json"], "/runs/p/lote.json")
        text = run_log.render_summary(result, label="hour-batch-prepare", seconds=75, log_path=Path("/l.log"))
        self.assertIn("🟡 Terminó con partidos pendientes · 1m 15s", text)
        self.assertIn("→ Qué hacer: Recaptura", text)
        self.assertIn("→ Partidos: 1002", text)
        self.assertNotIn("prompt_analista_cuotas", text)
        self.assertIn("Log completo: /l.log", text)

    def test_error_conocido_con_pista(self) -> None:
        summary = run_log.RunSummary("hour-batch-prepare")
        summary.feed("ERROR [hour-batch-prepare]: NO_VERIFIED_FIXTURES_IN_HOUR")
        result = summary.as_dict(2)
        self.assertEqual(result["overall"], "FALLÓ")
        text = run_log.render_summary(result, label="x", seconds=1, log_path=None)
        self.assertIn("rejilla de 2 h", text)

    def test_error_de_un_partido_no_tumba_el_lote(self) -> None:
        # 2026-12-05: el scraper de un partido escribió "ERROR: Locator.wait_for: Timeout" y el lote
        # (exit 0, 12 partidos REVISABLE) se resumía como FALLÓ.
        summary = run_log.RunSummary("hour-batch-prepare")
        for line in ("[hour-batch-prepare] 1001 REVISABLE", "ERROR: Locator.wait_for: Timeout 45000ms exceeded.",
                     "[hour-batch-prepare] 1002 NO_DISPONIBLE_BWIN | BWIN_EVENT_UNAVAILABLE:/x/scraper"):
            summary.feed(line)
        result = summary.as_dict(0)
        self.assertEqual(result["overall"], "CON_ERRORES_PARCIALES")
        text = run_log.render_summary(result, label="x", seconds=1, log_path=None)
        self.assertIn("Bwin retiró el evento", text)

    def test_modo(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=False):
            self.assertEqual(run_log.resolve_mode(["hour-batch-prepare", "--verbose"], _FakeTTY())[0], "raw")
            self.assertEqual(run_log.resolve_mode(["hour-batch-prepare"], _FakeTTY())[0], "friendly")
            self.assertEqual(run_log.resolve_mode(["hour-batch-prepare"], io.StringIO())[0], "raw")
            self.assertEqual(run_log.resolve_mode(["phase1-list"], _FakeTTY())[0], "raw")
        with mock.patch.dict("os.environ", {"BET_LOG_MODE": "raw"}):
            self.assertEqual(run_log.resolve_mode(["hour-batch-prepare"], _FakeTTY())[0], "raw")


class LoggedRunTests(unittest.TestCase):
    def test_consola_resumida_log_completo_y_ledger(self) -> None:
        console = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "ledger.sqlite"
            with mock.patch.object(sys, "stdout", console):
                with run_log.logged_run("hour-batch-prepare", ["hour-batch-prepare"], mode="friendly",
                                        log_root=Path(td) / "logs", db_path=db) as ctx:
                    for line in NOISY_PREPARE:
                        print(line)
                    ctx["exit_code"] = 0
            out = console.getvalue()
            self.assertNotIn("DEBUG scroll", out)
            self.assertIn("partido 1002: PRECIO_PENDIENTE", out)
            log_text = Path(ctx["log_path"]).read_text(encoding="utf-8")
            self.assertIn("DEBUG scroll", log_text)
            with sqlite3.connect(db) as conn:
                overall, counts = conn.execute("SELECT overall, status_counts FROM command_runs").fetchone()
            self.assertEqual(overall, "CON_PENDIENTES")
            self.assertEqual(json.loads(counts)["REVISABLE"], 1)
            self.assertEqual(run_log.recent_runs(db)[0]["command"], "hour-batch-prepare")

    def test_raw_pasa_todo(self) -> None:
        console = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(sys, "stdout", console):
                with run_log.logged_run("phase1-list", [], mode="raw", log_root=Path(td), db_path=None) as ctx:
                    print("/ruta/de/la/corrida")
                    ctx["exit_code"] = 0
        self.assertEqual(console.getvalue(), "/ruta/de/la/corrida\n")


if __name__ == "__main__":
    unittest.main()
