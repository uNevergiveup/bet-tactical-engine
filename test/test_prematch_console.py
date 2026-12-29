#!/usr/bin/env python3
"""Contrato de la consola local: --json, day-run, batch-list, llm-export y llm-import (sin red)."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr
from pathlib import Path
from unittest.mock import patch

import prematch_console as pc
import prematch_steps as ps

ASOF = "2026-11-20T12:00:00+00:00"
WINDOW = {
    "start_madrid": "2026-11-20T15:00:00+01:00 Europe/Madrid (hora civil)",
    "end_madrid": "2026-11-21T03:00:00+01:00 Europe/Madrid (hora civil)",
    "timezone": "Europe/Madrid",
    "inclusive_end": True,
}


def _fixture(fid: int, kickoff_utc: str, home: str = "Local", away: str = "Visitante") -> dict:
    return {
        "fixture_id": fid, "kickoff_utc": kickoff_utc, "kickoff_madrid": None, "status": "NS",
        "country": "England", "league": "Premier League", "league_id": 39, "season": 2026,
        "home": f"{home} {fid}", "away": f"{away} {fid}", "home_id": fid * 10, "away_id": fid * 10 + 1,
    }


def run_json(argv: list[str]) -> tuple[int, dict, str]:
    """Ejecuta `prematch_steps.main(argv + --json)` y devuelve (exit, objeto JSON, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stderr(err):
        code = ps.main([*argv, "--json"], json_out=out)
    lines = [line for line in out.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1, f"stdout debe tener UN objeto JSON, tiene {len(lines)} líneas: {out.getvalue()!r}"
    return code, json.loads(lines[0]), err.getvalue()


class ConsoleTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "config/prematch_windows.json").write_text(json.dumps({
            "schema_version": "1.0-prematch-windows", "timezone": "Europe/Madrid", "default_profile": "normal",
            "profiles": {"normal": {"start": "15:00", "end": "03:00"}},
        }), encoding="utf-8")
        self.run = self.root / "run"
        self.run.mkdir()
        # 21:00 y 21:30 Madrid (lote 20:00/21:00), 00:30 Madrid (lote nocturno 23:00→03:00).
        self.fixtures = [
            _fixture(1001, "2026-11-20T20:00:00+00:00"),
            _fixture(1002, "2026-11-20T20:30:00+00:00"),
            _fixture(1003, "2026-11-20T23:30:00+00:00"),
        ]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_discovery(self) -> None:
        ps._atomic_json(self.run / "fixtures.json", {
            "schema_version": "1.0-discovery", "generated_at_utc": ASOF, "window": WINDOW,
            "fixtures": self.fixtures,
        })

    def write_major(self, review: list[dict] | None = None) -> None:
        ps._atomic_json(self.run / "fixtures_major.json", {
            "schema_version": ps.fml.VERSION, "fixtures": self.fixtures, "review": review or [],
        })

    def write_bwin(self, verified_ids=(1001, 1003)) -> None:
        ps._atomic_json(self.run / "prospective_trial/bwin/bwin_discovery.json", {"matches": [
            {"fixture_id": fid, "status": "IDENTITY_VERIFIED_AUTOMATICALLY", "bwin_event_id": str(700000 + fid),
             "bwin_url": "https://www.bwin.es/es/sports/eventos/demo"} for fid in verified_ids
        ]})


class JsonContractTests(ConsoleTestBase):
    def test_status_json_single_object_logs_to_stderr(self) -> None:
        code, doc, err = run_json(["status", "--root", str(self.root), "--eval-dir", str(self.run),
                                   "--date", "2026-11-20", "--asof", ASOF])
        self.assertEqual(code, 0)
        self.assertEqual(doc["schema_version"], pc.CONTRACT_VERSION)
        self.assertEqual(doc["status"], "COMPLETED")
        self.assertEqual(doc["next_action"]["command"], "discover")
        self.assertEqual(doc["data"]["next_suggested_command"], "discover")
        self.assertEqual(doc["counts"]["review_fixtures"], 0)
        self.assertIn("[status] status=COMPLETED", err)
        for key in ("status", "reason", "counts", "paths", "next_action", "exit_code"):
            self.assertIn(key, doc)

    def test_error_is_exit_1_with_reason_code(self) -> None:
        code, doc, err = run_json(["batch-list", "--root", str(self.root), "--eval-dir", str(self.root / "nada")])
        self.assertEqual(code, 1)
        self.assertEqual(doc["status"], "ERROR")
        self.assertEqual(doc["reason"], "MISSING_REQUIRED_ARTIFACT")
        self.assertFalse(doc["ok"])
        self.assertIn("ERROR [batch-list]", err)

    def test_bad_arguments_are_exit_1(self) -> None:
        code, doc, _ = run_json(["hour-batch-prepare", "--hour", "nope"])
        self.assertEqual(code, 1)
        self.assertEqual(doc["reason"], "ARGUMENTOS_INVALIDOS")

    def test_bwin_list_with_pending_queue_needs_manual(self) -> None:
        self.write_discovery()
        self.write_major()
        self.write_bwin(verified_ids=(1001,))
        code, doc, _ = run_json(["bwin-list", "--root", str(self.root), "--eval-dir", str(self.run),
                                 "--date", "2026-11-20", "--asof", ASOF])
        self.assertEqual(code, 2)
        self.assertEqual(doc["status"], pc.NEEDS_MANUAL)
        self.assertEqual(doc["reason"], "BWIN_QUEUE_PENDING")
        self.assertEqual(doc["counts"]["verified"], 1)
        self.assertEqual(doc["counts"]["pending_manual"], 2)
        self.assertIn("bwin-bind", doc["next_action"]["command"])
        # status ve la cola guardada por bwin-list
        _, status, _ = run_json(["status", "--root", str(self.root), "--eval-dir", str(self.run),
                                 "--date", "2026-11-20", "--asof", ASOF])
        self.assertEqual(status["counts"]["bwin_pending"], 2)

    def test_bwin_list_all_verified_is_ok(self) -> None:
        self.write_discovery()
        self.write_major()
        self.write_bwin(verified_ids=(1001, 1002, 1003))
        code, doc, _ = run_json(["bwin-list", "--root", str(self.root), "--eval-dir", str(self.run),
                                 "--date", "2026-11-20", "--asof", ASOF])
        self.assertEqual((code, doc["status"]), (0, "COMPLETED"))

    def test_text_mode_unchanged_returns_2_on_controlled_error(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(ps.main(["batch-list", "--root", str(self.root), "--eval-dir", str(self.root / "x")]), 2)
        self.assertIn("ERROR [batch-list]", err.getvalue())

    def test_hour_batch_all_historico_pendiente_is_not_prepared(self) -> None:
        text = "\n".join(f"[hour-batch-prepare] {fid} HISTORICO_PENDIENTE" for fid in (1001, 1002))
        doc = pc.build_payload("hour-batch-prepare", 0, None, text, [])
        self.assertEqual((doc["ok"], doc["exit_code"], doc["status"]), (False, 2, "NEEDS_MANUAL"))
        self.assertEqual(doc["reason"], "HISTORICO_PENDIENTE")
        self.assertIn("--confirm-external", doc["next_action"]["command"])
        mixed = "[hour-batch-prepare] 1 HISTORICO_PENDIENTE\n[hour-batch-prepare] 2 REVISABLE"
        self.assertTrue(pc.build_payload("hour-batch-prepare", 0, None, mixed, [])["ok"])

    def test_hour_batch_output_is_parsed(self) -> None:
        text = "\n".join([
            "[hour-batch-prepare] 1001 REVISABLE | ficha OK",
            "[hour-batch-prepare] 1002 PRECIO_PENDIENTE | STALE",
            "  lote_json: /tmp/run/hour_batches/x/packets/p/lote.json",
            "  exploratorios_paper_json: /tmp/e.json (3 candidatos Nivel B)",
            "  prompt_cierre_llm [1001]: /tmp/r/1001/revision_final_codex_argon.md",
            "  [WARN] sesgo direccional",
        ])
        doc = pc.build_payload("hour-batch-prepare", 0, None, text, [])
        self.assertEqual(doc["fixtures"]["1002"]["status"], "PRECIO_PENDIENTE")
        self.assertEqual(doc["counts"]["fixtures_by_status"], {"REVISABLE": 1, "PRECIO_PENDIENTE": 1})
        self.assertEqual(doc["paths"]["lote_json"], "/tmp/run/hour_batches/x/packets/p/lote.json")
        self.assertEqual(doc["paths"]["exploratorios_paper_json"], "/tmp/e.json")
        self.assertIn("prompt_cierre_llm[1001]", doc["paths"])
        self.assertEqual(doc["warnings"], ["[WARN] sesgo direccional"])
        self.assertIn("llm-export", doc["next_action"]["command"])
        failed = pc.build_payload("hour-batch-research", 2, None, "", [])
        self.assertEqual((failed["exit_code"], failed["status"]), (1, "ERROR"))


class DayRunTests(ConsoleTestBase):
    def base(self, *extra: str) -> list[str]:
        return ["day-run", "--root", str(self.root), "--eval-dir", str(self.run), "--date", "2026-11-20",
                "--start", "15:00", "--end", "03:00", "--asof", ASOF, *extra]

    def test_without_confirm_external_stops_before_network(self) -> None:
        with patch.object(ps, "cmd_discover") as discover:
            code, doc, _ = run_json(self.base())
        discover.assert_not_called()
        self.assertEqual(code, 2)
        self.assertEqual(doc["reason"], "CONFIRM_EXTERNAL_REQUIRED:discover")
        self.assertIn("--confirm-external", doc["next_action"]["command"])
        self.assertTrue((self.run / "phase1_run.json").is_file())

    def test_chain_stops_for_manual_work_and_is_idempotent(self) -> None:
        calls: list[str] = []
        pre_path = self.run / "prospective_trial/enriched/preselection.json"
        rank_path = self.run / "prospective_trial/tactical/tactical_signal_engine.json"
        review_row = dict(_fixture(2001, "2026-11-20T20:00:00+00:00"), league_id=999, league="Liga rara",
                          filter_reason="UNKNOWN_COMPETITION")

        def discover(_args):
            calls.append("discover")
            self.write_discovery()
            return 0

        def filter_(_args):
            calls.append("filter")
            self.write_major(review=[review_row])
            return 0

        def scan(_args):
            calls.append("bwin-scan")
            self.write_bwin(verified_ids=(1001, 1003))
            ps._atomic_json(self.run / "prospective_trial/bwin/bwin_scan_reconciliation.json", {"ok": True})
            return 0

        def stats(_args):
            calls.append("stats-fetch")
            ps._atomic_json(pre_path, {"matches": [{"fixture_id": 1001}, {"fixture_id": 1003}]})
            return 0

        def patterns(_args):
            calls.append("patterns")
            ps._atomic_json(rank_path, {"sources": {"preselection_sha256": ps._sha256_file(pre_path)}})
            return 0

        with ExitStack() as stack:
            for name, fn in (("cmd_discover", discover), ("cmd_filter", filter_), ("cmd_bwin_scan", scan),
                             ("cmd_stats_fetch", stats), ("cmd_patterns", patterns)):
                stack.enter_context(patch.object(ps, name, side_effect=fn))
            listing = stack.enter_context(patch.object(ps, "_write_phase1_list",
                                                       return_value=self.run / "ranking_fase1.md"))
            stack.enter_context(patch.object(ps, "_write_review_report", return_value=self.run / "revision_filtro.md"))

            code, doc, _ = run_json(self.base("--confirm-external"))
            self.assertEqual((code, doc["reason"]), (2, "REVIEW_COMPETITIONS_PENDING:filter"))
            self.assertEqual(doc["data"]["review_competitions"][0]["league_id"], 999)
            self.assertEqual(calls, ["discover", "filter"])

            code, doc, _ = run_json(self.base("--confirm-external", "--allow-review"))
            self.assertEqual((code, doc["reason"]), (2, "BWIN_QUEUE_PENDING:bwin-list"))
            self.assertEqual([r["fixture_id"] for r in doc["data"]["bwin_queue"]], [1002])
            self.assertEqual(calls, ["discover", "filter", "bwin-scan"])

            code, doc, _ = run_json(self.base("--confirm-external", "--allow-review", "--allow-bwin-pending"))
            self.assertEqual((code, doc["status"]), (0, "COMPLETED"))
            self.assertEqual(calls, ["discover", "filter", "bwin-scan", "stats-fetch", "patterns"])
            self.assertEqual(listing.call_args.kwargs["filename"], "ranking_fase1.md")
            self.assertIn("batch-list", doc["next_action"]["command"])

            # Segunda vez: nada que hacer, sin red ni recálculos.
            code, doc, _ = run_json(self.base("--allow-review", "--allow-bwin-pending"))
            self.assertEqual(code, 0)
            self.assertEqual(calls, ["discover", "filter", "bwin-scan", "stats-fetch", "patterns"])
            actions = {s["stage"]: s["action"] for s in doc["data"]["stages"]}
            self.assertEqual(actions["discover"], "SKIPPED")
            self.assertEqual(actions["stats-fetch"], "SKIPPED")
            self.assertEqual(actions["patterns"], "SKIPPED")

    def test_missing_history_without_confirm_stops(self) -> None:
        self.write_discovery()
        self.write_major()
        self.write_bwin(verified_ids=(1001, 1002, 1003))
        ps._atomic_json(self.run / "prospective_trial/bwin/bwin_scan_reconciliation.json", {"ok": True})
        with patch.object(ps, "cmd_stats_fetch") as stats:
            code, doc, _ = run_json(self.base())
        stats.assert_not_called()
        self.assertEqual((code, doc["reason"]), (2, "CONFIRM_EXTERNAL_REQUIRED:stats-fetch"))
        self.assertEqual(doc["data"]["missing_history"], [1001, 1002, 1003])


    def test_new_eligible_fixtures_force_a_new_bwin_scan(self) -> None:
        self.write_discovery()
        self.write_major()
        self.write_bwin(verified_ids=(1001, 1002, 1003))
        ps._atomic_json(self.run / "prospective_trial/bwin/bwin_scan_reconciliation.json",
                        {"all": [{"fixture_id": 1001}]})
        with patch.object(ps, "cmd_bwin_scan") as scan:
            code, doc, _ = run_json(self.base())
        scan.assert_not_called()
        self.assertEqual((code, doc["reason"]), (2, "CONFIRM_EXTERNAL_REQUIRED:bwin-scan"))

class BatchAndLlmTests(ConsoleTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.write_discovery()
        self.write_major()
        self.write_bwin(verified_ids=(1001, 1003))
        self.batch = self.run / "hour_batches/2026-11-20_2100"
        self.packet = self.batch / "packets/p1"
        ps._atomic_json(self.packet / "lote.json", {"created_at_utc": ASOF, "fixtures": [{"fixture_id": 1001}]})
        (self.packet / "encargo_analista_codex_argon.md").write_text("# Encargo preselección\n", encoding="utf-8")
        (self.packet / "instruccion_analista_cuotas.txt").write_text("Lee el encargo.\n", encoding="utf-8")
        self.refresh = self.packet / "refresh/2026-11-20_20-15-00_sin-xi"
        event = self.refresh / "1001"
        event.mkdir(parents=True)
        (event / "revision_final_codex_argon.md").write_text("# Revisión final 1001\n", encoding="utf-8")
        (event / "instruccion_cierre_llm_1001.txt").write_text("Cierra 1001.\n", encoding="utf-8")
        ps._atomic_json(self.refresh / "cierre.json", {"fixtures": [{"fixture_id": 1001, "comparisons": []}]})

    def common(self, command: str, *extra: str) -> list[str]:
        return [command, "--root", str(self.root), "--eval-dir", str(self.run), "--asof", ASOF, *extra]

    def test_batch_list_slots_counts_and_states(self) -> None:
        code, doc, _ = run_json(self.common("batch-list"))
        self.assertEqual(code, 0)
        batches = {f"{b['date']} {b['hour']}": b for b in doc["data"]["batches"]}
        self.assertEqual(batches["2026-11-20 20:00"]["fixtures"], 2)  # 21:00 y 21:30 Madrid
        self.assertEqual(batches["2026-11-20 20:00"]["verified"], 1)
        self.assertEqual(batches["2026-11-20 20:00"]["state"], "SIN_PREPARAR")
        self.assertEqual(batches["2026-11-20 21:00"]["state"], "CIERRE")
        self.assertEqual(batches["2026-11-20 21:00"]["cierres_total"], 1)
        self.assertEqual(batches["2026-11-20 21:00"]["cierres_llm"], 0)
        self.assertEqual(batches["2026-11-20 23:00"]["to_madrid"][:16], "2026-11-21T03:00")
        self.assertEqual(batches["2026-11-20 23:00"]["fixture_ids"], [1003])
        self.assertNotIn("2026-11-20 15:00", batches)
        self.assertIn("hour-batch-prepare", doc["next_action"]["command"])

    def test_llm_export_preselection_and_cierre(self) -> None:
        code, doc, _ = run_json(self.common("llm-export", "--hour", "21:00", "--content"))
        self.assertEqual((code, doc["data"]["stage"]), (0, "preseleccion"))
        self.assertTrue(doc["paths"]["response"].endswith("prefinalistas.json"))
        self.assertEqual(doc["data"]["instruction"], "Lee el encargo.")
        self.assertIn("Encargo preselección", doc["data"]["content"])
        code, doc, _ = run_json(self.common("llm-export", "--hour", "21:00", "--fixture-id", "1001"))
        self.assertEqual((code, doc["data"]["stage"]), (0, "cierre"))
        self.assertTrue(doc["paths"]["response"].endswith("1001/resultado_cierre_llm.md"))
        self.assertTrue(doc["paths"]["cierre_json"].endswith("cierre.json"))
        self.assertIsNone(doc["data"]["content"])
        code, doc, _ = run_json(self.common("llm-export", "--hour", "20:00"))
        self.assertEqual((code, doc["reason"]), (1, "BATCH_NOT_PREPARED"))

    def test_llm_import_cierre_valid_and_invalid(self) -> None:
        good = self.root / "respuesta.md"
        block = {"decision": "NO_BET", "selection_id": None, "stake_pct": 0.0,
                 "veto_reasons": ["sin ventaja frente al precio"], "ratifies_quant_decision": True}
        good.write_text("# DECISIÓN: NO BET\n\n```json\n" + json.dumps(block) + "\n```\n", encoding="utf-8")
        dest = self.refresh / "1001/resultado_cierre_llm.md"
        db = self.root / "ledger.sqlite"
        code, doc, _ = run_json(self.common("llm-import", "--hour", "21:00", "--fixture-id", "1001",
                                            "--file", str(good), "--db", str(db)))
        self.assertEqual((code, doc["reason"]), (0, "CIERRE_VALIDADO"))
        self.assertEqual(doc["data"]["decision"], "NO_BET")
        self.assertEqual(dest.read_text(encoding="utf-8"), good.read_text(encoding="utf-8"))

        bad = self.root / "mala.md"
        bad.write_text("# Sin bloque JSON\n", encoding="utf-8")
        code, doc, _ = run_json(self.common("llm-import", "--hour", "21:00", "--fixture-id", "1001",
                                            "--file", str(bad), "--db", str(db)))
        self.assertEqual((code, doc["status"]), (2, pc.NEEDS_MANUAL))
        self.assertEqual(doc["reason"], "INVALIDO_FORMATO")
        self.assertNotIn("backup", doc["paths"])  # sin copias .bak (decisión del usuario, 2026-12-09)
        self.assertEqual(list(dest.parent.glob("*.bak")), [])

    def test_llm_import_prefinalistas(self) -> None:
        bad = self.root / "pref.json"
        bad.write_text("{no es json", encoding="utf-8")
        code, doc, _ = run_json(self.common("llm-import", "--hour", "21:00", "--stage", "preseleccion",
                                            "--file", str(bad)))
        self.assertEqual((code, doc["reason"]), (2, "INVALIDO_FORMATO"))
        self.assertFalse((self.packet / "prefinalistas.json").exists())
        good = self.root / "pref_ok.json"
        good.write_text(json.dumps({"candidates": [{"fixture_id": 1001, "selection_id": "s1"}]}), encoding="utf-8")
        code, doc, _ = run_json(self.common("llm-import", "--hour", "21:00", "--file", str(good)))
        self.assertEqual((code, doc["reason"]), (0, "PREFINALISTAS_IMPORTED"))
        self.assertTrue((self.packet / "prefinalistas.json").is_file())
        self.assertIn("hour-batch-research", doc["next_action"]["command"])

    def test_llm_research_export_and_import(self) -> None:
        requests = self.packet / "events/1003/research/requests"
        requests.mkdir(parents=True)
        (requests / "encargo_gemini_701003_focused.md").write_text("# Investigación\n", encoding="utf-8")
        (requests / "insumos_gemini_701003_focused.json").write_text("{}", encoding="utf-8")
        code, doc, _ = run_json(self.common("llm-export", "--hour", "21:00", "--fixture-id", "1003"))
        self.assertEqual((code, doc["data"]["stage"]), (0, "research"))
        self.assertEqual(len(doc["data"]["attachments"]), 1)
        report = self.root / "gemini.md"
        report.write_text("fixture_id: 1003\nevent_id: 701003\n\ninforme", encoding="utf-8")
        code, doc, _ = run_json(self.common("llm-import", "--hour", "21:00", "--fixture-id", "1003",
                                            "--file", str(report)))
        self.assertEqual((code, doc["reason"]), (0, "RESEARCH_IMPORTED"))
        self.assertTrue((self.packet / "events/1003/research/responses/gemini_701003_focused.md").is_file())

    def test_llm_research_import_strips_images_and_records_source(self) -> None:
        requests = self.packet / "events/1003/research/requests"
        requests.mkdir(parents=True)
        (requests / "encargo_gemini_701003_focused.md").write_text("# Investigación\n", encoding="utf-8")
        responses = self.packet / "events/1003/research/responses"
        responses.mkdir(parents=True)
        dest = responses / "gemini_701003_focused.md"
        header = "fixture_id: 1003\nevent_id: 701003\nprovider: gemini\nresearch_mode: focused"
        dest.write_text(header + "\n\n<!-- PREMATCH: INFORME PENDIENTE -->\n", encoding="utf-8")
        b64 = "A" * 5000
        report = self.root / "informe.md"
        report.write_text(
            "fuente: DeepSeek\n\n# Informe\nTexto útil.\n\n![][image1]\n![grafico](data:image/png;base64," + b64 + ")\n"
            "Más texto.\n\n[image1]: <data:image/png;base64," + b64 + ">\n", encoding="utf-8")
        code, doc, _ = run_json(self.common("llm-import", "--hour", "21:00", "--fixture-id", "1003",
                                            "--file", str(report)))
        self.assertEqual((code, doc["reason"]), (0, "RESEARCH_IMPORTED"))
        text = dest.read_text(encoding="utf-8")
        self.assertNotIn("base64", text)
        self.assertNotIn("![", text)
        self.assertIn("Texto útil.", text)
        self.assertIn("Más texto.", text)
        self.assertEqual(text.count("fixture_id: 1003"), 1)  # se antepuso la cabecera del encargo
        self.assertIn("fuente_real: deepseek", text)         # la declarada en el propio informe
        self.assertEqual(doc["data"]["fuente_real"], "deepseek")
        self.assertGreaterEqual(doc["data"]["imagenes_quitadas"], 2)
        # --source manda sobre lo que declare el informe.
        code, doc, _ = run_json(self.common("llm-import", "--hour", "21:00", "--fixture-id", "1003",
                                            "--file", str(report), "--source", "Perplexity"))
        self.assertEqual(doc["data"]["fuente_real"], "perplexity")
        doc_review = doc["data"]["revision"]  # el color sobrevive a recargar la consola
        self.assertEqual(doc_review["semaforo"], "SIN_COMPROBAR")
        self.assertIn("fuente_real: perplexity", dest.read_text(encoding="utf-8"))
        self.assertEqual(dest.read_text(encoding="utf-8").count("fuente_real:"), 1)
        # El estado del lote expone la fuente real por partido y cuenta el informe como guardado.
        code, doc, _ = run_json(self.common("batch-list"))
        filled = [b for b in doc["data"]["batches"] if b.get("research_sources")]
        self.assertEqual(len(filled), 1)
        self.assertEqual(filled[0]["research_sources"], {"1003": "perplexity"})
        self.assertEqual(filled[0]["research_reviews"], {"1003": doc_review})
        self.assertEqual((filled[0]["research_responses"], filled[0]["research_pending"]), (1, 0))

    def test_llm_research_import_keeps_header(self) -> None:
        requests = self.packet / "events/1003/research/requests"
        requests.mkdir(parents=True)
        (requests / "encargo_gemini_701003_focused.md").write_text("# Investigación\n", encoding="utf-8")
        responses = self.packet / "events/1003/research/responses"
        responses.mkdir(parents=True)
        dest = responses / "gemini_701003_focused.md"
        header = "fixture_id: 1003\nevent_id: 701003\nprovider: gemini\nresearch_mode: focused"
        dest.write_text(header + "\n\n<!-- PREMATCH: INFORME PENDIENTE -->\n", encoding="utf-8")
        report = self.root / "gemini.md"
        report.write_text("# Informe pegado\ntexto", encoding="utf-8")
        args = self.common("llm-import", "--hour", "21:00", "--fixture-id", "1003", "--file", str(report))
        code, doc, _ = run_json(args)
        self.assertEqual((code, doc["reason"]), (0, "RESEARCH_IMPORTED"))
        text = dest.read_text(encoding="utf-8")
        # La cabecera del encargo se conserva y se le añade la fuente real (aquí, no declarada).
        self.assertTrue(text.startswith(header + "\nfuente_real: no_declarada\n\n# Informe pegado"))
        # Un segundo pegado (la cabecera ya está) no la duplica.
        report.write_text("# Otro informe\ncon hallazgos", encoding="utf-8")
        run_json(args)
        text = dest.read_text(encoding="utf-8")
        self.assertEqual(text.count("fixture_id: 1003"), 1)
        self.assertIn("# Otro informe", text)
        # Si el informe ya trae su cabecera, se respeta tal cual.
        report.write_text(header + "\n\n# Con cabecera\ntexto", encoding="utf-8")
        run_json(args)
        self.assertEqual(dest.read_text(encoding="utf-8").count("fixture_id: 1003"), 1)

    def test_llm_research_import_warns_when_text_is_about_another_match(self) -> None:
        requests = self.packet / "events/1003/research/requests"
        requests.mkdir(parents=True)
        (requests / "encargo_gemini_701003_focused.md").write_text("# Investigación\n", encoding="utf-8")
        dest = self.packet / "events/1003/research/responses/gemini_701003_focused.md"
        dest.parent.mkdir(parents=True)
        pending = "fixture_id: 1003\nevent_id: 701003\n\n<!-- PREMATCH: INFORME PENDIENTE -->\n"
        dest.write_text(pending, encoding="utf-8")
        lot_path = self.packet / "lote.json"
        lot = json.loads(lot_path.read_text(encoding="utf-8"))
        lot["fixtures"] = [f for f in lot["fixtures"] if f["fixture_id"] != 1003]
        lot["fixtures"].append({"fixture_id": 1003, "home": "Olympiakos Piraeus", "away": "AEK Athens FC"})
        lot_path.write_text(json.dumps(lot), encoding="utf-8")
        (self.run / "fixtures_major.json").write_text(json.dumps({"fixtures": [
            {"fixture_id": 1003, "home": "Olympiakos Piraeus", "away": "AEK Athens FC"},
            {"fixture_id": 1009, "home": "PAOK", "away": "Larisa"}]}), encoding="utf-8")
        report = self.root / "informe.md"
        args = self.common("llm-import", "--hour", "21:00", "--fixture-id", "1003", "--file", str(report))
        # Sin IDs, como lo devuelve Gemini: la consola antepone los del partido elegido, pero el texto es de otro.
        report.write_text("# PAOK – Larisa\n" + "PAOK presiona alto y Larissa espera atrás; el Olympiacos ya ganó. " * 20,
                          encoding="utf-8")
        _, doc, _ = run_json(args)
        self.assertEqual(doc["reason"], "INFORME_DE_OTRO_PARTIDO")
        aviso = doc["data"]["aviso_partido"]
        self.assertEqual((aviso["esperado"], aviso["parece"]), ("Olympiakos Piraeus – AEK Athens FC", "PAOK – Larisa"))
        self.assertEqual(dest.read_text(encoding="utf-8"), pending)  # no se guarda
        # Confirmado por el usuario: se guarda y queda constancia del aviso.
        _, doc, _ = run_json(args + ["--confirmar-partido"])
        self.assertEqual(doc["reason"], "RESEARCH_IMPORTED")
        self.assertEqual(doc["data"]["aviso_partido"]["parece"], "PAOK – Larisa")
        # El informe bueno, con otra grafía y citando a rivales, entra sin aviso.
        report.write_text("# Olympiacos – AEK\n" + "El Olympiacos recibe al AEK de Atenas; el PAOK empató con Larisa. " * 20,
                          encoding="utf-8")
        _, doc, _ = run_json(args)
        self.assertEqual(doc["reason"], "RESEARCH_IMPORTED")
        self.assertIsNone(doc["data"]["aviso_partido"])

    def test_llm_research_import_validates_identity(self) -> None:
        requests = self.packet / "events/1003/research/requests"
        requests.mkdir(parents=True)
        (requests / "encargo_gemini_701003_focused.md").write_text("# Investigación\n", encoding="utf-8")
        dest = self.packet / "events/1003/research/responses/gemini_701003_focused.md"
        report = self.root / "informe.md"
        args = self.common("llm-import", "--hour", "21:00", "--fixture-id", "1003", "--file", str(report))
        # Informe de otro partido: se avisa al pegar y no se guarda.
        report.write_text("fixture_id: 9999\nevent_id: 709999\n\nTexto del informe.", encoding="utf-8")
        _, doc, _ = run_json(args)
        self.assertEqual(doc["reason"], "INFORME_NO_ACEPTADO")
        self.assertIn("event_id: 701003", doc["next_action"]["hint"])
        self.assertFalse(dest.exists())
        # Cabecera en una sola línea y en negrita (Perplexity/DeepSeek): se acepta y se ordena.
        report.write_text("fixture_id: **1003** event_id: **701003** fuente: Perplexity\n\nTexto **útil**.",
                          encoding="utf-8")
        _, doc, _ = run_json(args)
        self.assertEqual(doc["reason"], "RESEARCH_IMPORTED")
        text = dest.read_text(encoding="utf-8")
        self.assertIn("fixture_id: 1003\nevent_id: 701003\n", text)
        self.assertIn("Texto **útil**.", text)


if __name__ == "__main__":
    unittest.main()
