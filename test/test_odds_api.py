"""Cuotas de referencia (The Odds API) sin red: cliente, presupuesto, casado, comparación y informe."""

from __future__ import annotations

import importlib.util
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

from bet_engine.acquisition import odds_api
from bet_engine.ledger import external_odds, store

_spec = importlib.util.spec_from_file_location("odds_api_cli", Path(__file__).resolve().parents[1] / "tools" / "odds_api_cli.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
KICKOFF = "2026-12-09T15:00:00+00:00"   # 27 h después: entra en la etapa early

EVENT = {
    "id": "ev1", "sport_key": "soccer_epl", "commence_time": "2026-12-09T15:00:00Z",
    "home_team": "Brighton and Hove Albion", "away_team": "Wolverhampton Wanderers",
    "bookmakers": [{"key": "pinnacle", "last_update": "2026-12-08T11:59:00Z", "markets": [
        {"key": "h2h", "outcomes": [{"name": "Brighton and Hove Albion", "price": 1.80},
                                    {"name": "Wolverhampton Wanderers", "price": 4.60},
                                    {"name": "Draw", "price": 3.90}]},
        {"key": "totals", "outcomes": [{"name": "Over", "price": 1.95, "point": 2.5},
                                       {"name": "Under", "price": 1.95, "point": 2.5}]},
    ]}],
}


def fake_fetcher(calls):
    def fetch(url, params):
        calls.append((url, params))
        if url.endswith("/sports"):
            return 200, [{"key": "soccer_epl", "title": "EPL", "active": True}], {}
        return 200, [EVENT], {"x-requests-used": "2", "x-requests-remaining": "498", "x-requests-last": "2"}
    return fetch


class OddsApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.db = Path(self._td.name) / "l.sqlite"
        self.cfg = odds_api.load_config()
        self.cfg["league_to_sport_key"] = {"39": "soccer_epl"}
        store.init_db(self.db)
        with closing(sqlite3.connect(str(self.db))) as conn:
            conn.execute("INSERT INTO fixtures (fixture_id, league_id, league, home, away, kickoff_utc) "
                         "VALUES (7, 39, 'Premier League', 'Brighton', 'Wolves', ?)", (KICKOFF,))
            conn.execute("INSERT INTO bwin_snapshots (fixture_id, captured_at_utc, txt_sha256) "
                         "VALUES (7, '2026-12-08T11:30:00+00:00', 'sha1')")
            for ck, fam, odd in (("home_win", "1X2", 1.95), ("draw", "1X2", 3.60), ("away_win", "1X2", 4.20),
                                 ("over_2_5_goals", "GOALS_FT", 1.85), ("under_2_5_goals", "GOALS_FT", 1.90)):
                conn.execute("INSERT INTO bwin_quotes (snapshot_sha256, fixture_id, selection_id, market_family, "
                             "canonical_key, odd) VALUES ('sha1', 7, ?, ?, ?, ?)", (f"s_{ck}", fam, ck, odd))
            conn.execute("INSERT INTO observations (fixture_id, selection_id, canonical_key, market_family, "
                         "odd_open, odd_last, result) VALUES (7, 's_home_win', 'home_win', '1X2', 1.95, 1.95, 1)")
            conn.commit()

    def _client(self, calls):
        return odds_api.OddsApiClient(api_key="test-key", fetcher=fake_fetcher(calls))

    def test_cost_and_budget(self) -> None:
        self.assertEqual(odds_api.credit_cost(["h2h", "totals"], ["pinnacle", "betfair_ex_eu"]), 2)
        self.assertEqual(odds_api.credit_cost(["h2h"], [f"b{i}" for i in range(11)]), 2)
        status = {"month_spent": 449, "month_cap": 450, "day_spent": 0, "day_cap": 15, "api_remaining": None}
        self.assertFalse(external_odds.can_spend(status, 2)[0])
        self.assertTrue(external_odds.can_spend({**status, "month_spent": 0}, 2)[0])
        self.assertFalse(external_odds.can_spend({**status, "month_spent": 0, "api_remaining": 1}, 2)[0])

    def test_client_without_key_fails_clearly(self) -> None:
        with self.assertRaises(odds_api.OddsApiError):
            odds_api.OddsApiClient(api_key="", fetcher=fake_fetcher([])).sports()

    def test_capture_match_compare_and_report(self) -> None:
        calls = []
        out = cli.run_capture(self.db, self.cfg, self._client(calls), "early", now=NOW)
        self.assertEqual(len(calls), 1)
        params = calls[0][1]
        self.assertEqual(params["markets"], "h2h,totals")
        self.assertEqual(params["bookmakers"], "pinnacle,betfair_ex_eu")
        self.assertNotIn("regions", params)
        self.assertEqual(out["credits"], 2)
        self.assertEqual(out["calls"][0]["matched"], 1)
        self.assertEqual(external_odds.budget_status(self.db, self.cfg, now=NOW)["day_spent"], 2)

        rows = {r["canonical_key"]: r for r in external_odds.compare(self.db, self.cfg)}
        self.assertEqual(set(rows), {"home_win", "draw", "away_win", "over_2_5_goals", "under_2_5_goals"})
        inv = 1 / 1.80 + 1 / 4.60 + 1 / 3.90
        self.assertAlmostEqual(rows["home_win"]["p_fair"], round((1 / 1.80) / inv, 4), places=4)
        self.assertAlmostEqual(rows["over_2_5_goals"]["p_fair"], 0.5, places=4)
        self.assertGreater(rows["home_win"]["ev"], 0.02)       # Bwin 1.95 > justo ≈ 1.87
        self.assertLess(rows["away_win"]["ev"], 0)

        rep = external_odds.value_report(self.db, self.cfg)
        self.assertEqual(rep["candidates"], 1)
        self.assertEqual(rep["settled"], 1)
        self.assertAlmostEqual(rep["roi_flat"], 0.95, places=4)
        self.assertEqual(rep["gate"], "SIN_DATOS")

    def test_reference_attached_to_engine_numbers(self) -> None:
        """El refresh añade a numeros_motor.json la justa de Pinnacle ya capturada (sin red) y el encargo la cita."""
        import prematch_hour_batch as batch
        from bet_engine.context.engine_numbers import candidate_summary_lines

        cli.run_capture(self.db, self.cfg, self._client([]), "early", now=NOW)
        later = datetime(2026, 12, 9, 13, 0, tzinfo=timezone.utc)
        refs = external_odds.latest_reference(self.db, self.cfg, 7, now=later)
        self.assertLessEqual({"home_win", "draw", "away_win", "over_2_5_goals", "under_2_5_goals"}, set(refs))
        self.assertEqual(external_odds.latest_reference(self.db, self.cfg, 7, now=NOW.replace(hour=11)), {})

        numbers = {"filas": [
            {"selection_id": "s1", "candidato": True, "cuota": 1.95, "mercado": "Resultado", "seleccion": "1",
             "p_equilibrio": 0.51, "p_mercado_sin_margen": 0.5, "p_motor": None, "calibracion": "NO_ACREDITADA",
             "ancla": {"p": 0.5, "fuente": "PRECIO"}, "pp_para_pick_llm": 3.0, "puede_tener_stake_motor": False},
            {"selection_id": "s2", "candidato": False, "cuota": 2.0},
        ]}
        cat = [{"selection_id": "s1", "canonical_key": "home_win"}, {"selection_id": "s2", "canonical_key": "btts_yes"}]
        batch._attach_external_reference(numbers, cat, 7, db_path=self.db, cfg=self.cfg, now=later)
        ref = numbers["filas"][0]["referencia_externa"]
        self.assertEqual(ref["casa"], "pinnacle")
        self.assertGreater(ref["ev_bwin_vs_ref"], 0.02)
        self.assertNotIn("referencia_externa", numbers["filas"][1])
        self.assertEqual(numbers["referencias_externas_adjuntas"], 1)
        self.assertIn("referencia pinnacle", candidate_summary_lines(numbers)[0])

        empty = {"filas": [dict(numbers["filas"][1])]}
        batch._attach_external_reference(empty, cat, 99, db_path=self.db, cfg=self.cfg, now=later)
        self.assertNotIn("referencias_externas_adjuntas", empty)

    def test_capture_by_batch_fixture_ids(self) -> None:
        """La consola captura solo los partidos del lote: su liga, su ventana y la etapa según lo que falta."""
        plan = cli.build_plan(self.db, self.cfg, None, now=NOW, fixture_ids=[7, 999])
        self.assertEqual(plan["stage"], "early")              # faltan 27 h
        self.assertEqual([l["league_id"] for l in plan["leagues"]], [39])
        self.assertEqual(plan["leagues"][0]["matches"], ["Brighton – Wolves"])
        self.assertEqual(plan["missing_fixture_ids"], [999])
        mid = cli.build_plan(self.db, self.cfg, None, now=datetime(2026, 12, 9, 5, 0, tzinfo=timezone.utc), fixture_ids=[7])
        self.assertEqual(mid["stage"], "mid")
        calls = []
        out = cli.run_capture(self.db, self.cfg, self._client(calls), None, now=NOW, fixture_ids=[7])
        self.assertEqual(out["stage"], "early")
        self.assertEqual(calls[0][1]["commenceTimeFrom"], "2026-12-09T14:00:00Z")
        self.assertEqual(out["calls"][0]["matched"], 1)

    def test_asian_total_line_to_bwin_lines(self) -> None:
        # 3.0 a 50/50 sin margen: P(≥4) = P(≤2) con goles ~ Poisson(λ)
        lam = external_odds.fit_total_lambda(3.0, 1.95, 1.95)
        pmf = external_odds._poisson_cdf_table(lam)
        self.assertAlmostEqual(sum(pmf[:3]), 1 - sum(pmf[:4]), places=4)
        lines = external_odds.total_lines_from_prices({3.0: {"over": 1.95, "under": 1.95}})
        self.assertEqual(lines["over_2_5_goals"][1], "poisson")
        self.assertGreater(lines["over_2_5_goals"][0], 0.5)
        self.assertAlmostEqual(lines["over_2_5_goals"][0] + lines["under_2_5_goals"][0], 1.0, places=6)
        # una línea x.5 ofrecida manda sobre la derivada
        mixed = external_odds.total_lines_from_prices({2.5: {"over": 2.10, "under": 1.80},
                                                       3.0: {"over": 2.60, "under": 1.50}})
        self.assertEqual(mixed["over_2_5_goals"][1], "directo")
        self.assertEqual(mixed["over_3_5_goals"][1], "poisson")
        # 3.75 = medio stake a 3.5 y medio a 4.0
        self.assertEqual(external_odds._components(3.75), [3.5, 4.0])
        # Colas lejos de la línea cotizada: Poisson no es fiable ahí y no se deriva.
        self.assertNotIn("under_0_5_goals", lines)
        self.assertNotIn("over_5_5_goals", lines)
        self.assertIn("over_3_5_goals", lines)

    def test_budget_blocks_capture(self) -> None:
        self.cfg["daily_credit_cap"] = 1
        calls = []
        out = cli.run_capture(self.db, self.cfg, self._client(calls), "early", now=NOW)
        self.assertEqual(calls, [])
        self.assertTrue(out["calls"][0]["status"].startswith("SALTAR"))

    def test_match_needs_both_teams_and_time(self) -> None:
        fx = [{"fixture_id": 1, "home": "Manchester United", "away": "Chelsea", "kickoff_utc": KICKOFF},
              {"fixture_id": 2, "home": "Manchester City", "away": "Arsenal", "kickoff_utc": KICKOFF}]
        ev = {"commence_time": "2026-12-09T15:00:00Z", "home_team": "Manchester City", "away_team": "Arsenal"}
        self.assertEqual(external_odds.match_fixture(ev, fx, tolerance_hours=3), 2)
        late = {**ev, "commence_time": "2026-12-09T20:00:00Z"}
        self.assertIsNone(external_odds.match_fixture(late, fx, tolerance_hours=3))

    def test_capture_requires_confirm_external(self) -> None:
        with self.assertRaises(SystemExit):
            cli.main(["--db", str(self.db), "capture", "--stage", "early"], client=self._client([]), now=NOW)

    def test_cli_plan_has_no_network(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["--db", str(self.db), "plan", "--stage", "early"], now=NOW)
        self.assertEqual(code, 0)
        self.assertIn("soccer_epl", buf.getvalue())

    def test_json_contract(self) -> None:
        import json as _json
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["--db", str(self.db), "capture", "--stage", "early", "--json"], client=self._client([]), now=NOW)
        obj = _json.loads(buf.getvalue())
        self.assertEqual((code, obj["status"], obj["command"]), (2, "NEEDS_MANUAL", "odds-capture"))
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["--db", str(self.db), "capture", "--stage", "early", "--confirm-external", "--json"],
                            client=self._client([]), now=NOW)
        obj = _json.loads(buf.getvalue())
        self.assertEqual((code, obj["counts"]["credits"], obj["counts"]["matched"]), (0, 2, 1))
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli.main(["--db", str(self.db), "compare", "--min-ev", "0.02", "--json"], now=NOW)
        rows = _json.loads(buf.getvalue())["data"]["rows"]
        self.assertEqual(rows[0]["home"], "Brighton")


if __name__ == "__main__":
    unittest.main()
