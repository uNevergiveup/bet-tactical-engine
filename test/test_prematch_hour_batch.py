from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
import argparse
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import prematch_hour_batch as batch
import prematch_steps as steps
from test_prematch_steps import _make_fixture, _make_preselection_match


class HourBatchTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.run = self.root / "run"
        self.folder = self.run / "hour_batches/2026-11-22_1400"
        self.fid, self.eid = 1570455, "7911859"
        self.now = datetime.fromisoformat("2026-11-22T10:00:00+01:00")
        parse_time = steps._now_utc
        clock = patch.object(steps, "_now_utc", side_effect=lambda value=None: parse_time(value) if value else self.now)
        clock.start()
        self.addCleanup(clock.stop)
        # Hallazgo 5: refresh() consulta fixtures?id=. En tests nunca hay red: la respuesta se
        # construye desde fixtures_major.json (mismo estado y kickoff).
        fetch_fixture = patch.object(batch, "_fetch_fixture", side_effect=self._fake_fixture_api)
        fetch_fixture.start()
        self.addCleanup(fetch_fixture.stop)
        # La ficha profunda y los marcadores finales del ledger usan API-Football con
        # --confirm-external: en tests nunca hay red (se cubren en test_match_dossier).
        for name, value in (("_match_dossier", {"status": "NO_DISPONIBLE", "reason": "TEST_SIN_RED"}),
                            ("_fetch_pending_final_scores", None)):
            stub = patch.object(batch, name, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        self.fixtures = [
            self.fixture(self.fid, 14, 0, "Barcelona", "Villarreal", 529, 533),
            self.fixture(202, 14, 35, "Betis", "Getafe", 543, 546),
            self.fixture(303, 15, 0, "Real Madrid", "Osasuna", 541, 727),
            self.fixture(404, 14, 10, "Valencia", "Espanyol", 532, 540),
        ]
        steps._atomic_json(self.run / "fixtures.json", {"window": {
            "start_madrid": "2026-11-22T14:00:00 Europe/Madrid (hora civil)",
            "end_madrid": "2026-11-23T03:00:00 Europe/Madrid (hora civil)",
        }})
        steps._atomic_json(self.run / "fixtures_major.json", {
            "schema_version": steps.fml.VERSION, "fixtures": self.fixtures,
        })
        self.events = {self.fid: self.eid, 202: "7900202", 303: "7900303"}
        steps._atomic_json(self.run / "prospective_trial/bwin/bwin_discovery.json", {"matches": [
            {"fixture_id": fid, "bwin_event_id": eid, "bwin_url": f"https://www.bwin.es/es/sports/eventos/test:{eid}",
             "status": "IDENTITY_VERIFIED_AUTOMATICALLY"}
            for fid, eid in self.events.items()
        ]})
        history_path = self.run / "prospective_trial/enriched/preselection.json"
        self.rank_path = self.run / "prospective_trial/tactical/tactical_signal_engine.json"
        steps._atomic_json(history_path, {
            "generated_at_utc": self.now.isoformat(),
            "matches": [_make_preselection_match(row) for row in self.fixtures],
        })
        steps._atomic_json(self.rank_path, {
            "sources": {"preselection_sha256": steps._sha256_file(history_path)},
            "asof_madrid": self.now.isoformat(),
            "statistical_ranking": [{"fixture_id": self.fid, "position": 54}, {"fixture_id": 202, "position": 1}],
            "fixtures": {str(self.fid): {"signals": [{
                "metric": "goals", "team_side": "home", "status": "SUPPORTED_DESCRIPTIVE_SIGNAL",
                "priority_score": 70, "own": {"mean": 2, "n": 6}, "opponent_conceded": {"mean": 1, "n": 6},
            }]}},
        })

    def _fake_fixture_api(self, fixture_id):
        major = json.loads((self.run / "fixtures_major.json").read_text(encoding="utf-8"))
        row = next(f for f in major["fixtures"] if f["fixture_id"] == fixture_id)
        return {"get": "fixtures", "parameters": {"id": str(fixture_id)}, "errors": [],
                "response": [{"fixture": {"id": fixture_id, "date": row["kickoff_utc"],
                                          "status": {"short": row.get("status") or "NS"}}}]}

    def fixture(self, fid, hour, minute, home, away, home_id, away_id):
        kickoff = self.now.replace(hour=hour, minute=minute)
        return _make_fixture(fid, home=home, away=away, home_id=home_id, away_id=away_id,
                             league="La Liga", league_id=140, country="Spain",
                             kickoff_utc=kickoff.astimezone(steps.timezone.utc).isoformat(),
                             kickoff_madrid=kickoff.isoformat())

    def cli(self, command, *args, expected=0, hour="14:00"):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = steps.main([command, "--root", str(self.root), "--eval-dir", str(self.run),
                               "--hour", hour, *args])
        self.assertEqual(code, expected, out.getvalue())
        return out.getvalue()

    def local_capture(self, target, *, price="2.10", line="2,5", extra="", min_lead=45):
        source = self.root / f"odds_{target['fixture_id']}.txt"
        source.write_text(
            f"Event ID: {target['bwin_event_id']}\nCaptura: {self.now.isoformat()}\n\n"
            f"MERCADO: Total de goles | Tiempo reglamentario\nMás de {line} : {price}\n" + extra,
            encoding="utf-8",
        )
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(steps.main(["odds-capture", "--root", str(self.root), "--eval-dir", str(self.run),
                                         "--fixture-id", str(target["fixture_id"]), "--snapshot-file", str(source),
                                         "--min-lead", str(min_lead)]), 0)
        return steps._resolve_odds_snapshot(self.run, target, self.now, required=True)

    def packet(self):
        path = next(self.folder.glob("packets/*/lote.json"))
        return path.parent, steps._read_json(path)

    def test_interval_prices_stay_out_of_regulation_and_conflicts_are_not_overwritten(self):
        from bet_engine.orchestration.shadow_pipeline import parse_bwin_odds_txt

        path = self.root / "odds_brentford.txt"
        path.write_text(
            "Event ID: 7912808\n"
            "MERCADO: Brentford - Total de goles | Tiempo reglamentario\nMás de 0,5 : 1.22\n"
            "MERCADO: Everton - Total de goles | Tiempo reglamentario\nMás de 0,5 : 1.35\n"
            "MERCADO: Brentford - Total de goles entre el 15:01 y el 30:00\nMás de 0,5 : 4.60\n"
            "MERCADO: Everton - Total de goles entre el 00:00 y el 15:00\nMás de 0,5 : 5.75\n"
            "MERCADO: Brentford - Total de goles | 1ª parte\nMás de 0,5 : 2.05\n"
            "MERCADO: Brentford - Total de córners | 2ª parte\nMás de 4,5 : 4.20\n"
            "MERCADO: Total de goles | Tiempo reglamentario\nMás de 2,5 : 2.03\nMás de 2,5 : 2.07\n",
            encoding="utf-8",
        )
        names = {"home_name": "Brentford", "away_name": "Everton"}
        # P8 fase 2: los tramos tienen su propia clave md_* y nunca pisan la de 90'.
        expected = {"home_over_0_5_goals": 1.22, "away_over_0_5_goals": 1.35, "h1_home_over_0_5_goals": 2.05,
                    "md_win_team_h_15_30_over_0_5": 4.6, "md_win_team_a_0_15_over_0_5": 5.75}
        self.assertEqual(parse_bwin_odds_txt(path, **names), expected)
        catalog = batch.extract_bwin_catalog(path, **names)
        prices, conflicts = batch._verified_catalog_prices(catalog["entries"])
        self.assertEqual(prices, {**expected, "h2_home_over_4_5_corners": 4.2})
        self.assertFalse(conflicts)
        intervals = [row for row in catalog["entries"] if "entre el" in row["market_header_literal"]]
        self.assertEqual(sorted(row["contract_id"] for row in intervals),
                         ["md_win_team_a_0_15_over_0_5", "md_win_team_h_15_30_over_0_5"])

    def test_research_uses_gemini_focused_deep_research_and_preserves_existing_response(self):
        directory, shortlist = self.initial_shortlist()
        research = directory / "events" / str(self.fid) / "research"
        self.assertIn("gemini focused", self.cli("hour-batch-research", "--shortlist", str(shortlist)))
        prompt = research / "requests" / f"encargo_gemini_{self.eid}_focused.md"
        response = research / "responses" / f"gemini_{self.eid}_focused.md"
        prompt_text = prompt.read_text()
        self.assertIn("Gemini Deep Research", prompt_text)
        self.assertIn("hasta 4–6 fuentes", prompt_text)
        body = (f"fixture_id: {self.fid}\nevent_id: {self.eid}\ngenerated_at_utc: {self.now.isoformat()}\n"
                "\nHallazgo documentado del partido.")
        response.write_text(body, encoding="utf-8")
        self.cli("hour-batch-research", "--shortlist", str(shortlist))
        self.assertEqual(response.read_text(), body)
        for bad_args in (("--research-mode", "deep"), ("--research-mode", "update"), ("--provider", "other")):
            with self.assertRaises(SystemExit):
                self.cli("hour-batch-research", "--shortlist", str(shortlist), *bad_args)

    def test_players_join_exact_ft_market_and_export_exploratory_sample(self):
        pre_path = self.run / "prospective_trial/enriched/preselection.json"
        pre = steps._read_json(pre_path)
        match = next(row for row in pre["matches"] if row["fixture_id"] == self.fid)
        response = []
        for row, shots in zip(match["statistical_observations"]["home"], [2, 3, 0, None, 5]):
            row.update(status="FT", team_id=529, opponent_id=900)
            response.append({
                "fixture": {"id": row["fixture_id"], "date": row["kickoff_utc"], "status": {"short": "FT"}},
                "teams": {"home": {"id": 529}, "away": {"id": 900}},
                "league": {"id": 140, "season": 2026},
                "players": [{"team": {"id": 529}, "players": [{
                    "player": {"id": 501, "name": "Álex Ejemplo"},
                    "statistics": [{"games": {"minutes": 40, "substitute": False, "position": "F"},
                                    "shots": {"total": shots, "on": None}, "cards": {"yellow": 1}}],
                }]}],
            })
        cache = self.root / "detail.json"
        steps._atomic_json(cache, {"endpoint": "fixtures", "retrieved_at_utc": self.now.isoformat(), "response": response[:4]})
        future = self.root / "future_detail.json"
        steps._atomic_json(future, {"endpoint": "fixtures", "retrieved_at_utc": self.now.replace(hour=11).isoformat(),
                                    "response": response[4:]})
        pre["api_request_ledger"] = [{"endpoint": "fixtures", "cache_path": str(path), "cache_sha256": steps._sha256_file(path)}
                                     for path in (cache, future)]
        steps._atomic_json(pre_path, pre)
        rank = steps._read_json(self.rank_path)
        rank["sources"]["preselection_sha256"] = steps._sha256_file(pre_path)
        steps._atomic_json(self.rank_path, rank)
        offers = (
            "\nMERCADO: Jugador - Total de tiros (2+)\nAlex Ejemplo : 2.10\nOtro Futbolista : 2.30\n"
            "\nMERCADO: Jugador - Total de tiros a portería (2+)\nAlex Ejemplo : 2.60\n"
            "\nMERCADO: Jugador - Total de tiros (2+) | 1ª parte\nAlex Ejemplo : 2.80\n"
        )
        with patch.object(batch, "_capture", side_effect=lambda _, root, run, target: self.local_capture(target, extra=offers)):
            self.cli("hour-batch-prepare", "--fixture-id", str(self.fid), "--confirm-external", "--export-gemini")
        directory, packet = self.packet()
        match = packet["fixtures"][0]
        # 2026-12-07: `null` dentro de un bloque presente es 0 (API-Football escribe el cero así en
        # parte de los partidos), así que el partido con tiros = None cuenta y a puerta también tiene muestra.
        props = {o["market_family"]: o for o in match["priced_and_linked_options"] if o["target_scope"] == "PLAYER"}
        self.assertEqual(set(props), {"PLAYER_SHOTS", "PLAYER_ON_TARGET"})
        prop = props["PLAYER_SHOTS"]
        evidence = prop["player_evidence"]
        self.assertEqual((evidence["player_id"], evidence["n_valid"], evidence["hits"], evidence["valid_minutes"]), (501, 4, 2, 160))
        self.assertEqual(evidence["n_missing_metric_in_observed_appearances"], 0)
        self.assertEqual(prop["settlement_status"], "SETTLEMENT_UNVERIFIED")
        self.assertIsNone(prop["accredited_p_model"])
        self.assertEqual([source["path"] for source in match["player_history_sources"]], [str(cache)])
        coverage = match["player_prop_coverage"]["by_family"]
        self.assertEqual(coverage["PLAYER_SHOTS"], {"DESCRIPTIVE_XI_PENDING": 1, "PLAYER_ID_NOT_RESOLVED_FROM_HISTORY": 1,
                                                    "PERIOD_NOT_SUPPORTED": 1})
        self.assertEqual(coverage["PLAYER_ON_TARGET"], {"DESCRIPTIVE_XI_PENDING": 1})
        portable = steps._read_json(directory / "mercados_gemini.json")["fixtures"][0]
        self.assertIn(prop, portable["priced_and_linked_options"])
        self.assertNotIn("player_history_sources", portable)

        shortlist = directory / "prefinalistas.json"
        steps._atomic_json(shortlist, {"packet_id": packet["packet_id"], "candidates": [{
            "fixture_id": self.fid, "selection_id": prop["selection_id"], "role": "prefinalist",
            "case_for": "Muestra de tiros al umbral.", "lineup_condition": "Confirmar minutos y rol.",
        }]})
        self.now = self.now.replace(hour=13)
        lineup = {"confirmed_complete_22": True, "refreshed_at_utc": self.now.isoformat(),
                  "lineup_status": "LINEUPS_API_CONFIRMED", "lineup_evaluation": {}, "api_roster": [
                      {"player_id": 999, "name": "Alex Ejemplo", "side": "away", "role": "TITULAR"},
                      {"player_id": 501, "name": "A. Ejemplo", "side": "home", "role": "SUPLENTE"},
                  ]}
        with patch.object(batch, "_refresh_lineup", return_value=lineup), \
                patch.object(batch, "_capture", side_effect=lambda _, root, run, target, **kw: self.local_capture(target, extra=offers)), \
                patch.object(steps, "cmd_model") as model:
            out = self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")
            self.assertIn("LIQUIDACION_PENDIENTE", out)
            model.assert_not_called()
        close = next(payload for path in directory.glob("refresh/*/cierre.json")
                     if (payload := steps._read_json(path))["fixtures"][0]["status"] == "LIQUIDACION_PENDIENTE")
        row = close["fixtures"][0]
        self.assertNotIn("model_decision", row)
        self.assertEqual(row["comparisons"][0]["shadow_evaluation"], {
            "status": "NOT_EVALUATED", "reason": "SETTLEMENT_UNVERIFIED"})
        closing = steps._read_json(next(directory.glob("refresh/*/cierre.json")))["fixtures"][0]
        [comparison] = closing["comparisons"]
        self.assertEqual(comparison["player_lineup_context"], lineup["api_roster"][1])
        # 2026-12-30 (Birmingham–Cardiff 1563359): aunque el único candidato sea un prop y no se llame cmd_model,
        # `numeros_motor.json` debe conservar p_motor y muestra_n en los mercados colectivos del partido.
        numbers_doc = steps._read_json(Path(closing["engine_numbers"]))
        collective_rows = [r for r in numbers_doc["filas"] if not r.get("requiere_titular")]
        self.assertTrue(collective_rows)
        self.assertTrue(any(r.get("p_motor") is not None and r.get("muestra_n") is not None for r in collective_rows))

    def initial_shortlist(self):
        with patch.object(batch, "_capture", side_effect=lambda _, root, run, target: self.local_capture(target)):
            self.cli("hour-batch-prepare", "--confirm-external")
        directory, packet = self.packet()
        row = next(f for f in packet["fixtures"] if f["fixture_id"] == self.fid)
        option = row["priced_and_linked_options"][0]
        dest = directory / "prefinalistas.json"
        steps._atomic_json(dest, {"packet_id": packet["packet_id"], "candidates": [
            {"fixture_id": self.fid, "selection_id": option["selection_id"], "role": "prefinalist",
             "case_for": "La producción local sostiene la hipótesis.", "lineup_condition": "Confirmar delantero",
             "watch_players": ["101"]},
        ]})
        return directory, dest

    def test_prepare_matches_hour_and_reuses_captures_after_one_fixture_failure(self):
        seen = []

        def capture(_, root, run, target):
            fid = target["fixture_id"]
            seen.append(fid)
            if fid == self.fid and seen.count(fid) == 1:
                raise steps.StepError("BWIN_TEST_RETRY")
            return self.local_capture(target)

        rank = self.rank_path.read_bytes()
        with patch.object(batch, "_capture", side_effect=capture):
            self.cli("hour-batch-prepare", "--confirm-external")
            first_path, first = self.packet()
            self.assertEqual({r["fixture_id"]: r["status"] for r in first["fixtures"]},
                             {self.fid: "ERROR_REINTENTABLE", 202: "REVISABLE", 303: "REVISABLE"})
            final_stdout = self.cli("hour-batch-prepare", "--confirm-external")
        self.assertEqual(seen, [self.fid, 202, 303, self.fid])
        self.assertEqual(self.rank_path.read_bytes(), rank)
        second = next(p for p in self.folder.glob("packets/*/lote.json") if p.parent != first_path)
        row = next(r for r in steps._read_json(second)["fixtures"] if r["fixture_id"] == self.fid)
        self.assertEqual(row["statistical_position"], 54)
        price = row["priced_and_linked_options"][0]
        self.assertEqual(price["odd"], "2.1")
        self.assertTrue(price["signals"])
        self.assertIsNone(price["accredited_p_model"])
        prompt = second.parent / "encargo_analista_codex_argon.md"
        instructions = prompt.read_text()
        self.assertIn("mejor explicación", instructions)
        # Lote 2026-12-10 18:00 (Ararat–NEC): "ficha corta" no descarta y los cruces entre ligas leen las dos tablas.
        self.assertIn("\"la ficha es corta\" no es un motivo de descarte", instructions)
        self.assertIn("5b. Cruces entre ligas distintas", instructions)
        self.assertIn("cita las dos tablas y el precio del favorito", instructions)
        for path in (second, row["catalog"], row["snapshot"]["path"],
                     row["statistical_sources"]["preselection"]["path"]):
            self.assertIn(str(path), instructions)
        self.assertIn(f'Lee "{prompt}"', final_stdout)
        self.assertIn(f'guarda el resultado directamente en "{second.parent / "prefinalistas.json"}"', final_stdout)
        instruction_file = prompt.with_name("instruccion_analista_cuotas.txt")
        instruction = instruction_file.read_text().strip()
        self.assertFalse(prompt.with_name("instruccion_agente_local.txt").exists())
        self.assertFalse(prompt.with_name("encargo_codex_argon.md").exists())
        self.assertIn(f"archivo_instruccion_analista_cuotas: {instruction_file}", final_stdout)
        self.assertIn(f"instruccion_analista_cuotas: {instruction}", final_stdout)
        self.assertIn(f"## Instrucción para enviar al agente local\n\n```text\n{instruction}", instructions)

    def test_prepare_into_packet_retries_one_fixture_in_same_packet(self):
        seen = []

        def capture(_, root, run, target):
            fid = target["fixture_id"]
            seen.append(fid)
            if fid == self.fid and seen.count(fid) == 1:
                raise steps.StepError("BWIN_TEST_RETRY")
            return self.local_capture(target)

        with patch.object(batch, "_capture", side_effect=capture):
            self.cli("hour-batch-prepare", "--confirm-external")
            first_path, first = self.packet()
            self.assertEqual({r["fixture_id"]: r["status"] for r in first["fixtures"]}[self.fid], "ERROR_REINTENTABLE")
            self.cli("hour-batch-prepare", "--confirm-external", "--fixture-id", str(self.fid),
                     "--into-packet", first["packet_id"])
        self.assertEqual(seen, [self.fid, 202, 303, self.fid])
        self.assertEqual(len(list(self.folder.glob("packets/*/lote.json"))), 1)
        again = steps._read_json(first_path / "lote.json")
        self.assertEqual(again["packet_id"], first["packet_id"])
        self.assertEqual({r["fixture_id"]: r["status"] for r in again["fixtures"]},
                         {self.fid: "REVISABLE", 202: "REVISABLE", 303: "REVISABLE"})

    def test_prepare_into_packet_adds_fixture_linked_later_and_keeps_the_rest(self):
        """Un partido enlazado después de preparar el lote se suma al mismo paquete (consola, 2026-12-22)."""
        seen = []

        def capture(_, root, run, target):
            seen.append(target["fixture_id"])
            return self.local_capture(target)

        with patch.object(batch, "_capture", side_effect=capture):
            self.cli("hour-batch-prepare", "--confirm-external", "--fixture-id", "202", "--fixture-id", "303")
            path, first = self.packet()
            self.assertEqual({r["fixture_id"] for r in first["fixtures"]}, {202, 303})
            (path / "prefinalistas.json").write_text('{"sin": "tocar"}', encoding="utf-8")
            self.cli("hour-batch-prepare", "--confirm-external", "--fixture-id", str(self.fid),
                     "--into-packet", first["packet_id"])
        self.assertEqual(seen, [202, 303, self.fid])
        self.assertEqual(len(list(self.folder.glob("packets/*/lote.json"))), 1)
        again = steps._read_json(path / "lote.json")
        self.assertEqual({r["fixture_id"]: r["status"] for r in again["fixtures"]},
                         {self.fid: "REVISABLE", 202: "REVISABLE", 303: "REVISABLE"})
        before = {r["fixture_id"]: r for r in first["fixtures"]}
        self.assertEqual([r for r in again["fixtures"] if r["fixture_id"] == 202], [before[202]])
        self.assertEqual((path / "prefinalistas.json").read_text(encoding="utf-8"), '{"sin": "tocar"}')
        self.assertIn(str(self.fid), (path / "encargo_analista_codex_argon.md").read_text(encoding="utf-8"))

    def test_prepare_discards_event_withdrawn_by_bwin_without_retry_status(self):
        def capture(_, root, run, target):
            if target["fixture_id"] == self.fid:
                raise steps.StepError("BWIN_EVENT_UNAVAILABLE:/tmp/scraper")
            return self.local_capture(target)

        with patch.object(batch, "_capture", side_effect=capture):
            self.cli("hour-batch-prepare", "--confirm-external")
        _, packet = self.packet()
        self.assertEqual({r["fixture_id"]: r["status"] for r in packet["fixtures"]},
                         {self.fid: "NO_DISPONIBLE_BWIN", 202: "REVISABLE", 303: "REVISABLE"})

    def test_refresh_waits_for_lineups_then_compares_the_same_selection(self):
        directory, shortlist = self.initial_shortlist()
        self.now = self.now.replace(hour=12, minute=55)
        with patch.object(batch, "_fetch_lineups") as fetch, patch.object(batch, "_capture") as capture:
            out = self.cli("hour-batch-refresh", "--shortlist", str(shortlist))
        self.assertIn("XI_PENDIENTE", out)
        fetch.assert_not_called()
        capture.assert_not_called()

        raw = {"response": [
            {"team": {"id": team}, "formation": "4-3-3", "startXI": [
                {"player": {"id": offset + i, "name": f"Jugador {offset + i}"}} for i in range(1, 12)
            ]}
            for team, offset in ((529, 100), (533, 200))
        ], "_acquired_at_utc": self.now.isoformat()}

        def refresh_capture(_, root, run, target):
            self.assertEqual(target["fixture_id"], self.fid)
            return self.local_capture(target, price="1.95")

        with patch.object(batch, "_fetch_lineups", return_value=raw) as fetch, \
                patch.object(batch, "_capture", side_effect=lambda *a, **kw: refresh_capture(*a)) as capture:
            out = self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")
            self.assertIn("LISTO_REVISION_FINAL", out)
            self.assertIn(f"archivo_instruccion_cierre_llm [{self.fid}]", out)
            self.assertIn(f"{self.fid}/resultado_cierre_llm.md", out)
            self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")
            fetch.assert_called_once_with(self.fid)
            capture.assert_called_once()
        refreshed = [steps._read_json(p)["fixtures"][0] for p in directory.glob("refresh/*/cierre.json")]
        ready = next(r for r in refreshed if r["status"] == "LISTO_REVISION_FINAL")
        self.assertTrue(ready["lineup"]["confirmed_complete_22"])
        self.assertEqual(ready["comparisons"][0]["price"]["odd_delta"], "-0.15")
        self.assertTrue(Path(ready["model_json"]).is_file())
        self.assertEqual(len(refreshed), 3)
        final_path = next(p for p in directory.glob(f"refresh/*/{self.fid}/revision_final_codex_argon.md")
                          if ready["model_json"] in p.read_text())
        estado_doc = steps._read_json(final_path.with_name("estado.json"))
        self.assertNotIn("execution_ticket", estado_doc)
        self.assertNotIn("financial_decision", estado_doc)
        self.assertTrue(all("quant_decision" not in c for c in estado_doc.get("comparisons") or []))
        self.assertIn("execution_ticket", ready)
        final = final_path.read_text()
        self.assertIn("dos carriles", final)
        for path in (directory / "lote.json", ready["catalog"], ready["snapshot"]["path"],
                     ready["lineup"]["artifact_path"]):
            self.assertIn(str(path), final)
        instruction = final_path.with_name(f"instruccion_cierre_llm_{self.fid}.txt").read_text().strip()
        self.assertFalse(final_path.with_name("instruccion_agente_local.txt").exists())
        self.assertIn(instruction, final)
        self.assertIn(str(final_path.with_name("resultado_cierre_llm.md")), instruction)
        self.assertEqual(ready["comparisons"][0]["shadow_evaluation"]["status"], "EVALUATED")
        self.assertNotIn(str(ready["model_classification"]), final)
        self.assertLess(final.index("Evaluación independiente"), final.index(ready["model_json"]))
        kickoff = steps._now_utc(self.fixtures[0]["kickoff_utc"])
        files, recorded = steps._batch_audit_files(self.run, self.fid, self.eid, kickoff)
        self.assertIn(final_path.with_name("resultado_cierre_llm.md"), files.values())
        self.assertIn((shortlist, steps._sha256_file(shortlist)), recorded)

    def test_closing_brief_with_frozen_value_lane_asks_only_for_the_main_pick(self):
        """2026-12-29: con el carril de valor congelado, el encargo no pide ni explica picks de valor."""
        directory, shortlist = self.initial_shortlist()
        self.now = self.now.replace(hour=12, minute=55)
        raw = {"response": [
            {"team": {"id": team}, "formation": "4-3-3", "startXI": [
                {"player": {"id": offset + i, "name": f"Jugador {offset + i}"}} for i in range(1, 12)
            ]}
            for team, offset in ((529, 100), (533, 200))
        ], "_acquired_at_utc": self.now.isoformat()}
        with patch.object(batch, "_fetch_lineups", return_value=raw), \
                patch("bet_engine.ledger.flow_lanes.value_frozen", return_value=True), \
                patch.object(batch, "_capture", side_effect=lambda _, root, run, target, **kw: self.local_capture(target)):
            self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")
        final = next(directory.glob(f"refresh/*/{self.fid}/revision_final_codex_argon.md")).read_text(encoding="utf-8")
        self.assertIn("un solo pick principal", final)
        self.assertIn('"decision": "NO_BET", "selection_id": null', final)
        self.assertIn("pick_respaldo", final)
        self.assertNotIn("dos carriles", final)
        self.assertNotIn("PICK_LLM (pick propio", final)
        self.assertEqual(final.count("PICK_LLM"), 1)  # solo la línea que dice que no se admite

    def test_check_cierre_decision_validates_existing_llm_response(self):
        """Hallazgo 10: comando standalone que valida resultado_cierre_llm.md contra el
        esquema de CLAUDE.md §4, en vez de dejarlo sin auditar como hoy."""
        directory, shortlist = self.initial_shortlist()
        self.now = self.now.replace(hour=12, minute=55)
        raw = {"response": [
            {"team": {"id": team}, "formation": "4-3-3", "startXI": [
                {"player": {"id": offset + i, "name": f"Jugador {offset + i}"}} for i in range(1, 12)
            ]}
            for team, offset in ((529, 100), (533, 200))
        ], "_acquired_at_utc": self.now.isoformat()}

        def refresh_capture(_, root, run, target):
            return self.local_capture(target, price="1.95")

        with patch.object(batch, "_fetch_lineups", return_value=raw), \
                patch.object(batch, "_capture", side_effect=lambda *a, **kw: refresh_capture(*a)):
            self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")
        refreshed = [steps._read_json(p)["fixtures"][0] for p in directory.glob("refresh/*/cierre.json")]
        ready = next(r for r in refreshed if r["status"] == "LISTO_REVISION_FINAL")
        cierre_json = next(directory.glob("refresh/*/cierre.json"))
        response_path = Path(ready["brief_cierre"]).with_name("resultado_cierre_llm.md")
        selection_id = ready["comparisons"][0]["selection_id"]

        ledger = directory / "ledger_test.sqlite"  # nunca el ledger real
        response_path.write_text("## DECISIÓN\nNO BET sin bloque estructurado.\n", encoding="utf-8")
        out = StringIO()
        with redirect_stdout(out):
            code = steps.main(["check-cierre-decision", "--response", str(response_path),
                               "--cierre-json", str(cierre_json), "--fixture-id", str(self.fid),
                               "--db", str(ledger)])
        self.assertEqual(code, 1)
        self.assertIn("INVALIDO_FORMATO", out.getvalue())
        self.assertIn("DECISION_BLOCK_NOT_FOUND_OR_NOT_JSON", out.getvalue())

        valid_block = json.dumps({"decision": "NO_BET", "selection_id": selection_id, "stake_pct": 0.0,
                                   "veto_reasons": ["EV_INSUFICIENTE"], "ratifies_quant_decision": True})
        response_path.write_text(f"## DECISIÓN\nNO BET.\n\n```json\n{valid_block}\n```\n", encoding="utf-8")
        out = StringIO()
        with redirect_stdout(out):
            code = steps.main(["check-cierre-decision", "--response", str(response_path),
                               "--cierre-json", str(cierre_json), "--fixture-id", str(self.fid),
                               "--db", str(ledger)])
        self.assertEqual(code, 0)
        self.assertIn("OK", out.getvalue())
        self.assertIn(selection_id, out.getvalue())
        # La decisión final queda en llm_decisions (2026-12-08); el inválido anterior se sobrescribe.
        import sqlite3
        with sqlite3.connect(ledger) as conn:
            rows = conn.execute("SELECT fixture_id, refresh_id, decision, selection_id, validation_status "
                                "FROM llm_decisions").fetchall()
        self.assertEqual(rows, [(self.fid, cierre_json.parent.name, "NO_BET", selection_id, "OK")])

        fabricated_block = json.dumps({"decision": "NO_BET", "selection_id": "no-existe", "stake_pct": 0.0,
                                        "veto_reasons": [], "ratifies_quant_decision": True})
        response_path.write_text(f"```json\n{fabricated_block}\n```\n", encoding="utf-8")
        out = StringIO()
        with redirect_stdout(out):
            code = steps.main(["check-cierre-decision", "--response", str(response_path),
                               "--cierre-json", str(cierre_json), "--fixture-id", str(self.fid),
                               "--db", str(ledger)])
        self.assertEqual(code, 1)
        self.assertIn("DECISION_BLOCK_SELECTION_ID_NOT_IN_PACKET", out.getvalue())

    def test_settle_liquidates_final_score_and_is_append_only(self):
        """Hallazgo 5: liquida contra el marcador final real las selecciones del último
        cierre.json de un fixture, una sola llamada a fixtures?id=, append-only."""
        directory, shortlist = self.initial_shortlist()
        self.now = self.now.replace(hour=12, minute=55)
        raw = {"response": [
            {"team": {"id": team}, "formation": "4-3-3", "startXI": [
                {"player": {"id": offset + i, "name": f"Jugador {offset + i}"}} for i in range(1, 12)
            ]}
            for team, offset in ((529, 100), (533, 200))
        ], "_acquired_at_utc": self.now.isoformat()}

        def refresh_capture(_, root, run, target):
            return self.local_capture(target, price="1.95")

        with patch.object(batch, "_fetch_lineups", return_value=raw), \
                patch.object(batch, "_capture", side_effect=lambda *a, **kw: refresh_capture(*a)):
            self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")
        refreshed = [steps._read_json(p)["fixtures"][0] for p in directory.glob("refresh/*/cierre.json")]
        ready = next(r for r in refreshed if r["status"] == "LISTO_REVISION_FINAL")
        self.assertEqual(ready["comparisons"][0]["market_family"], "GOALS_FT")
        self.assertEqual(ready["comparisons"][0]["canonical_key"], "over_2_5_goals")

        def fixture_result(fixture_id):
            return {"get": "fixtures", "parameters": {"id": str(fixture_id)}, "errors": [], "response": [
                {"fixture": {"id": fixture_id, "status": {"short": "FT"}}, "goals": {"home": 2, "away": 1},
                 "score": {"fulltime": {"home": 2, "away": 1}}}
            ]}

        with patch.object(batch, "_fetch_fixture", side_effect=fixture_result):
            out = StringIO()
            with redirect_stdout(out):
                code = steps.main(["hour-batch-settle", "--root", str(self.root), "--eval-dir", str(self.run),
                                   "--hour", "14:00", "--fixture-id", str(self.fid), "--confirm-external"])
            self.assertEqual(code, 0)
            self.assertIn("liquidadas=1", out.getvalue())
        cierre_json = next(directory.glob("refresh/*/cierre.json"))
        settlement_path = cierre_json.with_name(str(self.fid)) / "liquidacion.json"
        doc = steps._read_json(settlement_path)
        self.assertEqual(doc["final_score"], {"hg": 2, "ag": 1, "status": "FT"})
        self.assertEqual(doc["selections"][0]["outcome"], True)
        self.assertEqual(doc["selections"][0]["status"], "SETTLED")
        self.assertEqual(doc["cierre_json_sha256"], steps._sha256_file(cierre_json))
        # Corrección de revisión: cuota de CIERRE (1.95, refrescada en el refresh), nunca la
        # cuota inicial de prepare (2.10) que seguía en comparisons[0]["odd"].
        self.assertEqual(ready["comparisons"][0]["odd"], "2.1")
        self.assertEqual(doc["selections"][0]["odd"], 1.95)
        self.assertIn(doc["selections"][0]["execution"]["decision"], ("BET", "NO_BET"))
        self.assertIn("p_model", doc["selections"][0]["execution"])
        self.assertIsNone(doc["llm_decision"])  # no se escribió resultado_cierre_llm.md

        # Append-only: una segunda liquidación no sobrescribe ni vuelve a llamar a la API.
        before = settlement_path.read_bytes()
        with patch.object(batch, "_fetch_fixture") as fetch_again:
            out2 = StringIO()
            with redirect_stdout(out2):
                code2 = steps.main(["hour-batch-settle", "--root", str(self.root), "--eval-dir", str(self.run),
                                    "--hour", "14:00", "--fixture-id", str(self.fid), "--confirm-external"])
            self.assertEqual(code2, 0)
            fetch_again.assert_not_called()
        self.assertEqual(settlement_path.read_bytes(), before)

    def test_settle_embeds_llm_decision_when_response_already_written(self):
        """Corrección de revisión: la liquidación debe cruzar el veredicto estructurado de
        resultado_cierre_llm.md (hallazgo 10), no solo si la línea quedó verde o roja."""
        directory, shortlist = self.initial_shortlist()
        self.now = self.now.replace(hour=12, minute=55)
        raw = {"response": [
            {"team": {"id": team}, "formation": "4-3-3", "startXI": [
                {"player": {"id": offset + i, "name": f"Jugador {offset + i}"}} for i in range(1, 12)
            ]}
            for team, offset in ((529, 100), (533, 200))
        ], "_acquired_at_utc": self.now.isoformat()}

        def refresh_capture(_, root, run, target):
            return self.local_capture(target, price="1.95")

        with patch.object(batch, "_fetch_lineups", return_value=raw), \
                patch.object(batch, "_capture", side_effect=lambda *a, **kw: refresh_capture(*a)):
            self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")
        refreshed = [steps._read_json(p)["fixtures"][0] for p in directory.glob("refresh/*/cierre.json")]
        ready = next(r for r in refreshed if r["status"] == "LISTO_REVISION_FINAL")
        selection_id = ready["comparisons"][0]["selection_id"]
        response_path = Path(ready["brief_cierre"]).with_name("resultado_cierre_llm.md")
        # Regla de monotonía (paso 1): la asignación cuantitativa es NO_BET, así que el LLM solo
        # puede vetar; un PICK sobre esa selección sería INVALIDO_FORMATO.
        valid_block = json.dumps({"decision": "NO_BET", "selection_id": selection_id, "stake_pct": 0.0,
                                   "veto_reasons": [], "ratifies_quant_decision": True})
        response_path.write_text(f"## DECISIÓN\nNO_BET.\n\n```json\n{valid_block}\n```\n", encoding="utf-8")

        def fixture_result(fixture_id):
            return {"response": [
                {"fixture": {"id": fixture_id, "status": {"short": "FT"}}, "score": {"fulltime": {"home": 2, "away": 1}}}
            ]}

        with patch.object(batch, "_fetch_fixture", side_effect=fixture_result):
            self.cli("hour-batch-settle", "--fixture-id", str(self.fid), "--confirm-external")
        cierre_json = next(directory.glob("refresh/*/cierre.json"))
        doc = steps._read_json(cierre_json.with_name(str(self.fid)) / "liquidacion.json")
        self.assertEqual(doc["llm_decision"]["status"], "OK")
        self.assertEqual(doc["llm_decision"]["decision_block"]["decision"], "NO_BET")
        self.assertEqual(doc["llm_decision"]["decision_block"]["selection_id"], selection_id)

    def test_settle_uses_fulltime_score_not_aet_extra_time_goals(self):
        """Corrección de revisión (bug crítico): en AET/PEN, fx["goals"] de API-Football trae
        el marcador tras la prórroga, no el reglamentario que liquida Bwin. Con escritura
        append-only, liquidar con "goals" en vez de "score.fulltime" quedaría mal para siempre."""
        directory, shortlist = self.initial_shortlist()
        self.now = self.now.replace(hour=12, minute=55)
        raw = {"response": [
            {"team": {"id": team}, "formation": "4-3-3", "startXI": [
                {"player": {"id": offset + i, "name": f"Jugador {offset + i}"}} for i in range(1, 12)
            ]}
            for team, offset in ((529, 100), (533, 200))
        ], "_acquired_at_utc": self.now.isoformat()}

        def refresh_capture(_, root, run, target):
            return self.local_capture(target, price="1.95")

        with patch.object(batch, "_fetch_lineups", return_value=raw), \
                patch.object(batch, "_capture", side_effect=lambda *a, **kw: refresh_capture(*a)):
            self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")

        def fixture_result_aet(fixture_id):
            # Reglamentario 1-1 (bajo 2,5 -> Más de 2,5 pierde); tras la prórroga 3-1.
            return {"response": [
                {"fixture": {"id": fixture_id, "status": {"short": "AET"}},
                 "goals": {"home": 3, "away": 1},
                 "score": {"fulltime": {"home": 1, "away": 1}, "extratime": {"home": 2, "away": 0}}}
            ]}

        with patch.object(batch, "_fetch_fixture", side_effect=fixture_result_aet):
            self.cli("hour-batch-settle", "--fixture-id", str(self.fid), "--confirm-external")
        cierre_json = next(directory.glob("refresh/*/cierre.json"))
        doc = steps._read_json(cierre_json.with_name(str(self.fid)) / "liquidacion.json")
        self.assertEqual(doc["final_score"], {"hg": 1, "ag": 1, "status": "AET"})
        self.assertEqual(doc["selections"][0]["outcome"], False)

    def test_settle_requires_confirm_external_and_finished_match(self):
        directory, shortlist = self.initial_shortlist()
        self.now = self.now.replace(hour=12, minute=55)
        raw = {"response": [
            {"team": {"id": team}, "formation": "4-3-3", "startXI": [
                {"player": {"id": offset + i, "name": f"Jugador {offset + i}"}} for i in range(1, 12)
            ]}
            for team, offset in ((529, 100), (533, 200))
        ], "_acquired_at_utc": self.now.isoformat()}

        def refresh_capture(_, root, run, target):
            return self.local_capture(target, price="1.95")

        with patch.object(batch, "_fetch_lineups", return_value=raw), \
                patch.object(batch, "_capture", side_effect=lambda *a, **kw: refresh_capture(*a)):
            self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")

        self.assertIn("SETTLE_REQUIRES_CONFIRM_EXTERNAL",
                      self.cli("hour-batch-settle", "--fixture-id", str(self.fid), expected=2))

        def not_finished(fixture_id):
            return {"response": [{"fixture": {"id": fixture_id, "status": {"short": "NS"}}, "goals": {}}]}

        with patch.object(batch, "_fetch_fixture", side_effect=not_finished):
            self.assertIn("FIXTURE_NOT_FINISHED",
                          self.cli("hour-batch-settle", "--fixture-id", str(self.fid), "--confirm-external", expected=2))

    def test_early_refresh_rechaza_dos_candidatos_del_mismo_partido(self):
        """Un único candidato por partido (el cupo de investigación se gasta por evento). Dos candidatos
        del mismo partido se rechazan al leer prefinalistas.json, antes de gastar research."""
        extra = "\nMERCADO: Total de goles | Tiempo reglamentario\nMenos de 2,5 : 1.75\n"
        with patch.object(batch, "_capture", side_effect=lambda _, root, run, target: self.local_capture(target, extra=extra)):
            self.cli("hour-batch-prepare", "--fixture-id", str(self.fid), "--confirm-external")
        directory, packet = self.packet()
        options = packet["fixtures"][0]["priced_and_linked_options"]
        shortlist = directory / "prefinalistas.json"
        candidates = [
            {"fixture_id": self.fid, "selection_id": option["selection_id"], "role": "prefinalist",
             "case_for": "Tesis inicial", "lineup_condition": "Revisar los escenarios de ataque"}
            for option in options
        ]
        self.assertEqual(len(candidates), 2)
        steps._atomic_json(shortlist, {"packet_id": packet["packet_id"], "candidates": candidates})
        out = self.cli("hour-batch-research", "--shortlist", str(shortlist), "--provider", "gemini",
                       "--research-mode", "focused", "--fixture-id", str(self.fid), expected=2)
        self.assertIn("HOUR_SHORTLIST_MAX_1_PER_FIXTURE", out)

    def test_auto_mode_uses_confirmed_xi_when_available(self):
        directory, shortlist = self.initial_shortlist()
        self.now = self.now.replace(hour=13)
        raw = {"response": [
            {"team": {"id": team}, "formation": "4-3-3", "startXI": [
                {"player": {"id": offset + i, "name": f"Jugador {offset + i}"}} for i in range(1, 12)
            ]}
            for team, offset in ((529, 100), (533, 200))
        ], "_acquired_at_utc": self.now.isoformat()}
        with patch.object(batch, "_fetch_lineups", return_value=raw), \
                patch.object(batch, "_capture", side_effect=lambda _, root, run, target, **kw: self.local_capture(target, price="1.95")):
            out = self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--lineup-mode", "auto",
                           "--confirm-external")
        self.assertIn("modo=xi-confirmado", out)
        closing = steps._read_json(next(directory.glob("refresh/*/cierre.json")))
        self.assertEqual(closing["fixtures"][0]["effective_lineup_mode"], "xi-confirmado")

    def test_auto_mode_falls_back_to_independent_candidates_without_xi(self):
        directory, shortlist = self.initial_shortlist()
        doc = steps._read_json(shortlist)
        doc["candidates"][0]["requires_confirmed_xi"] = False
        steps._atomic_json(shortlist, doc)
        self.now = self.now.replace(hour=13)
        raw = {"response": [], "_acquired_at_utc": self.now.isoformat()}
        with patch.object(batch, "_fetch_lineups", return_value=raw), \
                patch.object(batch, "_capture_final", side_effect=lambda _, root, run, target: self.local_capture(target, price="1.95")):
            out = self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--lineup-mode", "auto",
                           "--confirm-external")
        self.assertIn("modo=sin-xi", out)
        closing = steps._read_json(next(directory.glob("refresh/*/cierre.json")))
        self.assertEqual(closing["fixtures"][0]["effective_lineup_mode"], "sin-xi")

    def test_refresh_marks_removed_line_and_time_close(self):
        directory, shortlist = self.initial_shortlist()
        self.now = self.now.replace(hour=13, minute=0)
        target = self.fixtures[0]
        lineup_path = self.root / f"outputs/matches/{self.eid}/market_phase2/lineup_refresh_{self.eid}.json"
        steps._atomic_json(lineup_path, {
            "eval_dir": str(self.run), "fixture_id": self.fid, "event_id": self.eid,
            "home_id": target["home_id"], "away_id": target["away_id"], "kickoff_utc": target["kickoff_utc"],
            "refreshed_at_utc": self.now.isoformat(), "confirmed_complete_22": True,
            "lineup_status": "LINEUPS_API_CONFIRMED", "lineup_evaluation": {},
        })
        self.now = self.now.replace(minute=5)
        with patch.object(batch, "_capture", side_effect=lambda _, root, run, row, **kw: self.local_capture(row, line="3,5")):
            self.assertIn("CONTRATO_PENDIENTE", self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external"))
        row = steps._read_json(next(directory.glob("refresh/*/cierre.json")))["fixtures"][0]
        price = row["comparisons"][0]["price"]
        self.assertEqual(price["status"], "SELECCION_ORIGINAL_NO_LOCALIZADA")
        self.assertEqual(price["neighboring_lines"][0]["line"], "3.5")
        self.now = self.now.replace(minute=56)
        with patch.object(batch, "_capture") as capture, patch.object(batch, "_fetch_lineups") as fetch:
            self.assertIn("CIERRE_OPERATIVO", self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external"))
            self.assertIn("CIERRE_OPERATIVO", self.cli("hour-batch-refresh", "--shortlist", str(shortlist),
                                                     "--lineup-mode", "auto", "--confirm-external"))
            capture.assert_not_called()
            fetch.assert_not_called()

    def test_wrong_hour_and_unknown_selection_are_rejected(self):
        _, shortlist = self.initial_shortlist()
        self.cli("hour-batch-prepare", expected=2, hour="14:30")
        self.cli("hour-batch-refresh", "--shortlist", str(shortlist), expected=2, hour="15:00")
        self.assertIn("NO_SHORTLIST_CANDIDATES_FOR_REQUESTED_FIXTURE",
                      self.cli("hour-batch-refresh", "--shortlist", str(shortlist),
                               "--fixture-id", "999999", expected=2))
        doc = steps._read_json(shortlist)
        doc["candidates"][0]["selection_id"] = "fabricated"
        steps._atomic_json(shortlist, doc)
        self.assertIn("HOUR_CANDIDATE_OUTSIDE_PACKET", self.cli("hour-batch-refresh", "--shortlist", str(shortlist), expected=2))

    def test_night_hour_uses_next_civil_day(self):
        args = steps.build_parser().parse_args([
            "hour-batch-prepare", "--root", str(self.root), "--eval-dir", str(self.run), "--hour", "01:00",
        ])
        _, _, slot, folder = batch._scope(args, steps, self.now)
        self.assertEqual(slot.isoformat(), "2026-11-23T01:00:00+01:00")
        self.assertEqual(folder.name, "2026-11-23_0100")
        self.assertEqual(batch._batch_end(self.run, steps, slot).isoformat(), "2026-11-23T03:00:00+01:00")

        args_23 = steps.build_parser().parse_args([
            "hour-batch-prepare", "--root", str(self.root), "--eval-dir", str(self.run), "--hour", "23:00",
        ])
        _, _, slot_23, _ = batch._scope(args_23, steps, self.now)
        self.assertEqual(batch._batch_end(self.run, steps, slot_23).isoformat(), "2026-11-23T03:00:00+01:00")

        args_00 = steps.build_parser().parse_args([
            "hour-batch-prepare", "--root", str(self.root), "--eval-dir", str(self.run), "--hour", "00:00",
        ])
        _, _, slot_00, _ = batch._scope(args_00, steps, self.now)
        self.assertEqual(batch._batch_end(self.run, steps, slot_00).isoformat(), "2026-11-23T03:00:00+01:00")

        args_02 = steps.build_parser().parse_args([
            "hour-batch-prepare", "--root", str(self.root), "--eval-dir", str(self.run), "--hour", "02:00",
        ])
        _, _, slot_02, _ = batch._scope(args_02, steps, self.now)
        self.assertEqual(batch._batch_end(self.run, steps, slot_02).isoformat(), "2026-11-23T03:00:00+01:00")

        args_22 = steps.build_parser().parse_args([
            "hour-batch-prepare", "--root", str(self.root), "--eval-dir", str(self.run), "--hour", "22:00",
        ])
        _, _, slot_22, _ = batch._scope(args_22, steps, self.now)
        self.assertEqual(batch._batch_end(self.run, steps, slot_22).isoformat(), "2026-11-23T00:00:00+01:00")

        args_21 = steps.build_parser().parse_args([
            "hour-batch-prepare", "--root", str(self.root), "--eval-dir", str(self.run), "--hour", "21:00",
        ])
        _, _, slot_21, _ = batch._scope(args_21, steps, self.now)
        self.assertEqual(batch._batch_end(self.run, steps, slot_21).isoformat(), "2026-11-22T23:00:00+01:00")

    def test_refresh_todo_renews_only_legacy_captures_and_exports_complete_catalog(self):
        initial, _ = self.initial_shortlist()
        packet = steps._read_json(initial / "lote.json")
        verified = {row["snapshot"]["path"] for row in packet["fixtures"] if row["fixture_id"] == self.fid}

        def view(_, snapshot):
            return {"status": "TODO_ACTIVO_EN_DOM"} if snapshot and snapshot["path"] in verified else {}

        def capture(_, root, run, target):
            fresh = self.local_capture(target, extra="\nMERCADO: Penalti - Sí/No\nSí : 3.00\n")
            verified.add(fresh["path"])
            return fresh

        with patch.object(batch, "_todo_view", side_effect=view), patch.object(batch, "_capture", side_effect=capture) as scrape:
            out = self.cli("hour-batch-prepare", "--confirm-external", "--refresh-todo", "--export-gemini")
        self.assertEqual([call.args[-1]["fixture_id"] for call in scrape.call_args_list], [202, 303])
        portable = next(self.folder.glob("packets/*/mercados_gemini.json"))
        self.assertNotEqual(portable.parent, initial)
        self.assertIn("inventario_gemini", out)
        export = steps._read_json(portable)
        rows = {row["fixture_id"]: row for row in export["fixtures"]}
        self.assertEqual(len(rows), 3)
        family_column = export["quote_columns"].index("market_family")
        self.assertIn("PENALTY_YES_NO", {q[family_column] for q in rows[202]["quotes"]})
        self.assertNotIn("PENALTY_YES_NO", {q["market_family"] for q in rows[202]["priced_and_linked_options"]})
        self.assertIn("Inventaría todas", (portable.parent / "encargo_gemini.md").read_text())
        self.assertIn("HOUR_BATCH_REFRESH_TODO_REQUIRES_CONFIRM_EXTERNAL",
                      self.cli("hour-batch-prepare", "--refresh-todo", expected=2))

    def test_targeted_packets_keep_joint_cards_selectable_only_for_research(self):
        joint = (
            "\nMERCADO: Ambos equipos recibirán X o más tarjetas\n1+ · Sí : 1.32\n1+ · No : 3.10\n"
            "\nMERCADO: Número de tarjetas en total | Tiempo reglamentario\nMás de 3,5 : 1.73\n"
            "\nMERCADO: Recibe una tarjeta\nJugador de prueba : 2.50\n"
        )
        with patch.object(batch, "_capture", side_effect=lambda _, root, run, target: self.local_capture(target, extra=joint)) as capture:
            self.cli("hour-batch-prepare", "--fixture-id", str(self.fid), "--confirm-external")
        self.assertEqual(capture.call_count, 1)
        directory, packet = self.packet()
        self.assertEqual([f["fixture_id"] for f in packet["fixtures"]], [self.fid])
        fixture = packet["fixtures"][0]
        by_family = {}
        for option in fixture["priced_and_linked_options"]:
            by_family.setdefault(option["market_family"], []).append(option)
        self.assertNotIn("PLAYER_CARDS", by_family)
        self.assertIn("PLAYER_CARDS", steps._read_json(Path(fixture["catalog"]))["counts_by_family"])
        self.assertEqual(len(by_family["CARDS_BOTH_TEAMS"]), 2)
        option = next(row for row in by_family["CARDS_BOTH_TEAMS"] if row["direction"] == "yes")
        self.assertEqual(option["line"], "1")
        self.assertIsNone(option["contract_id"])
        for row in [option, by_family["CARDS_TOTAL"][0]]:
            self.assertEqual(row["settlement_status"], "SETTLEMENT_UNVERIFIED")
            self.assertIsNone(row["accredited_p_model"])
            self.assertEqual(row["card_review"]["status"], "EXPLORATORY_SETTLEMENT_UNVERIFIED")
        shortlist = directory / "prefinalistas.json"
        steps._atomic_json(shortlist, {"packet_id": packet["packet_id"], "candidates": [
            {"fixture_id": self.fid, "selection_id": option["selection_id"], "role": "prefinalist",
             "case_for": "Comparar amarillas de ambos.", "lineup_condition": "Liquidación pendiente."},
        ]})
        self.assertIn("XI_PENDIENTE", self.cli("hour-batch-refresh", "--shortlist", str(shortlist)))
        self.now = self.now.replace(hour=13, minute=0)
        lineup = {"confirmed_complete_22": True, "refreshed_at_utc": self.now.isoformat(),
                  "lineup_status": "LINEUPS_API_CONFIRMED", "lineup_evaluation": {}}
        with patch.object(batch, "_refresh_lineup", return_value=lineup), \
                patch.object(batch, "_capture", side_effect=lambda _, root, run, target, **kw: self.local_capture(target, extra=joint)), \
                patch.object(steps, "cmd_model") as model:
            out = self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")
            self.assertIn("LIQUIDACION_PENDIENTE", out)
            model.assert_not_called()

    def test_confirmed_lineups_at_t40_allow_final_capture(self):
        directory, shortlist = self.initial_shortlist()
        self.now = self.now.replace(hour=13, minute=20)
        target = self.fixtures[0]
        lineup_path = self.root / f"outputs/matches/{self.eid}/market_phase2/lineup_refresh_{self.eid}.json"
        steps._atomic_json(lineup_path, {
            "eval_dir": str(self.run), "fixture_id": self.fid, "event_id": self.eid,
            "home_id": target["home_id"], "away_id": target["away_id"], "kickoff_utc": target["kickoff_utc"],
            "refreshed_at_utc": self.now.isoformat(), "confirmed_complete_22": True,
            "lineup_status": "LINEUPS_API_CONFIRMED", "lineup_evaluation": {},
        })
        with patch.object(steps, "cmd_odds_capture", side_effect=steps.StepError("CAPTURE_TEST_SENTINEL")) as capture, \
                patch.object(steps, "cmd_model") as model:
            self.assertIn("CAPTURE_TEST_SENTINEL", self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external"))
            capture.assert_called_once()
            self.assertEqual(capture.call_args.args[0].min_lead, 5)
            model.assert_not_called()
        result = steps._read_json(next(directory.glob("refresh/*/cierre.json")))["fixtures"][0]
        self.assertEqual(result["reason"], "FINAL_ODDS_CAPTURE_FAILED")
        self.assertEqual(result["capture_error"], "CAPTURE_TEST_SENTINEL")
        self.assertEqual(result["price_status"], "SNAPSHOT_ONLY")
        self.assertTrue(Path(result["catalog"]).is_file())
        self.assertTrue(result["comparisons"])
        self.assertNotIn("model_decision", result)

    def test_confirmed_xi_at_t19_reuses_recent_pre_xi_capture(self):
        directory, shortlist = self.initial_shortlist()
        target = steps._bwin_reconcile_records(self.run, steps._read_json(self.run / "fixtures_major.json"), self.now, min_lead_minutes=0)["verified"][0]
        self.now = self.now.replace(hour=13, minute=35)
        captured = self.local_capture(target, price="2.05", min_lead=0)
        lineup_path = self.root / f"outputs/matches/{self.eid}/market_phase2/lineup_refresh_{self.eid}.json"
        self.now = self.now.replace(minute=40)
        steps._atomic_json(lineup_path, {
            "eval_dir": str(self.run), "fixture_id": self.fid, "event_id": self.eid,
            "home_id": target["home_id"], "away_id": target["away_id"], "kickoff_utc": target["kickoff_utc"],
            "refreshed_at_utc": self.now.isoformat(), "confirmed_complete_22": True,
            "lineup_status": "LINEUPS_API_CONFIRMED", "lineup_evaluation": {"status": "LINEUPS_API_CONFIRMED", "confirmed_complete_22": True},
        })
        self.now = self.now.replace(minute=41)
        with patch.object(batch, "_capture") as capture:
            out = self.cli("hour-batch-refresh", "--shortlist", str(shortlist), "--confirm-external")
            capture.assert_not_called()
        self.assertIn("LISTO_REVISION_FINAL", out)
        result = steps._read_json(next(directory.glob("refresh/*/cierre.json")))["fixtures"][0]
        self.assertEqual(result["snapshot"]["sha256"], captured["sha256"])
        self.assertTrue(result["price_captured_before_confirmed_xi"])
        self.assertEqual(result["model_deadline_utc"], "2026-11-22T12:55:00+00:00")

    def test_manual_provider_xi_is_validated_without_api(self):
        target = steps._bwin_reconcile_records(self.run, steps._read_json(self.run / "fixtures_major.json"), self.now, min_lead_minutes=0)["verified"][0]
        self.now = self.now.replace(hour=13, minute=40)
        image = self.root / "confirmed.png"
        image.write_bytes(b"offline screenshot")
        source = self.root / "manual.json"
        steps._atomic_json(source, {
            "fixture_id": self.fid, "event_id": self.eid, "source": "Proveedor de prueba",
            "source_kind": "EXTERNAL_PROVIDER", "confirmed": True,
            "captured_at_utc": self.now.isoformat(),
            "screenshots": [{"path": str(image), "sha256": steps._sha256_file(image)}],
            "teams": {
                side: {"team_id": tid, "team_name": name,
                       "starters": [f"{side} jugador {n}" for n in range(11)]}
                for side, tid, name in (("home", 529, "Barcelona"), ("away", 533, "Villarreal"))
            },
        })
        args = argparse.Namespace(manual_lineups_json=source, confirm_external=False)
        lineup_path = self.root / f"outputs/matches/{self.eid}/market_phase2/lineup_refresh_{self.eid}.json"
        with patch.object(batch, "_fetch_lineups") as fetch:
            result = batch._refresh_lineup(steps, args, self.run, self.root / "output", target, [], self.now, lineup_path)
            fetch.assert_not_called()
        self.assertTrue(result["confirmed_complete_22"])
        self.assertEqual(result["lineup_status"], "LINEUPS_EXTERNAL_CONFIRMED")
        self.assertEqual(len([p for p in result["api_roster"] if p["role"] == "TITULAR"]), 22)
        self.assertEqual(result["source_manual"]["screenshots"][0]["sha256"], steps._sha256_file(image))

    def test_refresh_output_dir_uses_readable_chronological_names(self):
        refresh_root = self.root / "refresh_names"
        t1 = datetime(2026, 11, 25, 19, 23, 2, tzinfo=steps.timezone.utc)
        t2 = datetime(2026, 11, 25, 19, 31, 12, tzinfo=steps.timezone.utc)
        (refresh_root / "2026-11-25_19-00-00_auto").mkdir(parents=True)  # carpeta antigua: cuenta como la 1
        d2 = batch._refresh_output_dir(refresh_root, t1, "xi-confirmado", steps.trial.TZ)
        d3 = batch._refresh_output_dir(refresh_root, t2, "auto", steps.trial.TZ)
        self.assertEqual(d2.name, "2026-11-25_r02_xi-confirmado")
        self.assertEqual(d3.name, "2026-11-25_r03_auto")
        self.assertEqual(sorted(p.name for p in refresh_root.iterdir()),
                         ["2026-11-25_19-00-00_auto", d2.name, d3.name])

    def test_refresh_number_continues_across_packets_and_runs_of_the_batch(self):
        base = self.root / "discovery"
        slot = Path("hour_batches") / "2026-11-25_2100"
        (base / "run_a" / slot / "packets" / "p1" / "refresh" / "2026-11-25_r01_auto").mkdir(parents=True)
        now = datetime(2026, 11, 25, 19, 23, 2, tzinfo=steps.timezone.utc)
        made = batch._refresh_output_dir(base / "run_b" / slot / "packets" / "p2" / "refresh", now, "auto",
                                         steps.trial.TZ)
        self.assertEqual(made.name, "2026-11-25_r02_auto")
