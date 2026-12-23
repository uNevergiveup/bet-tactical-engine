"""Marca de analista en prefinalistas y cierres (2026-12-14): quién analiza, sin lagunas."""
import io
import json
import subprocess
import sys
import tempfile
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest import TestCase, mock

from bet_engine.analytics import analyst_mark as am
from bet_engine.ledger import analyst_report, llm_pivots, store, sync

ROOT = Path(__file__).resolve().parents[1]
NO_ENV: dict = {}
CLAUDE_ENV = {"CLAUDECODE": "1"}


def _cierre(**extra):
    block = {"decision": "NO_BET", "selection_id": None, "stake_pct": 0.0, "veto_reasons": ["x"],
             "ratifies_quant_decision": False, **extra}
    return "# DECISIÓN: NO_BET\n\nLectura.\n\n```json\n" + json.dumps(block) + "\n```\n"


class NormalizeAndResolveTest(TestCase):
    def test_aliases(self):
        for raw, want in (("Gemini Carbon", "gemini_carbon"), ("gemini", "gemini_carbon"),
                          ("DeepSeek API", "deepseek_api"), ("deepseak", "deepseek_api"),
                          ("Claude Code", "claude_code"), ("claude-opus", "claude_code"),
                          ("", am.UNDECLARED), (None, am.UNDECLARED), ("Grok 4", "grok_4")):
            self.assertEqual(am.normalize(raw), want, raw)

    def test_precedence_selector_declared_environment(self):
        self.assertEqual(am.resolve("deepseek", "gemini", env=CLAUDE_ENV), ("deepseek_api", am.ORIGIN_SELECTOR))
        self.assertEqual(am.resolve(None, "gemini", env=CLAUDE_ENV), ("gemini_carbon", am.ORIGIN_DECLARED))
        self.assertEqual(am.resolve(None, None, env=CLAUDE_ENV), ("claude_code", am.ORIGIN_ENVIRONMENT))
        self.assertEqual(am.resolve(None, None, env=NO_ENV), (am.UNDECLARED, am.ORIGIN_UNDECLARED))
        self.assertEqual(am.resolve(None, None, env=CLAUDE_ENV, use_environment=False),
                         (am.UNDECLARED, am.ORIGIN_UNDECLARED))


class StampFilesTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_markdown_declared_in_block_is_stamped_on_top(self):
        path = self.dir / "resultado_cierre_llm.md"
        path.write_text(_cierre(analista="DeepSeek"), encoding="utf-8")
        self.assertEqual(am.stamp_file(path, env=CLAUDE_ENV), ("deepseek_api", am.ORIGIN_DECLARED))
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- analista: deepseek_api · origen: declarado -->\n# DECISIÓN"))
        # Una segunda pasada (p. ej. Claude Code revalida) respeta la marca grabada.
        self.assertEqual(am.stamp_file(path, env=CLAUDE_ENV), ("deepseek_api", am.ORIGIN_DECLARED))
        self.assertEqual(text.count("<!-- analista"), 1)

    def test_markdown_without_mark_and_no_environment_is_left_untouched(self):
        path = self.dir / "resultado_cierre_llm.md"
        path.write_text(_cierre(), encoding="utf-8")
        self.assertEqual(am.stamp_file(path, env=NO_ENV), (am.UNDECLARED, am.ORIGIN_UNDECLARED))
        self.assertEqual(path.read_text(encoding="utf-8"), _cierre())

    def test_selector_overrides_existing_mark(self):
        path = self.dir / "resultado_cierre_llm.md"
        path.write_text(_cierre(analista="gemini"), encoding="utf-8")
        am.stamp_file(path, env=NO_ENV)
        self.assertEqual(am.stamp_file(path, chosen="deepseek_api"), ("deepseek_api", am.ORIGIN_SELECTOR))
        self.assertEqual(am.markdown_file_mark(path), ("deepseek_api", am.ORIGIN_SELECTOR))

    def test_shortlist_root_keys(self):
        path = self.dir / "prefinalistas.json"
        path.write_text(json.dumps({"packet_id": "p", "candidates": [], "analista": "Gemini Carbon",
                                    "analista_modelo": "gemini-x"}), encoding="utf-8")
        self.assertEqual(am.stamp_file(path, env=NO_ENV), ("gemini_carbon", am.ORIGIN_DECLARED))
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(doc) - {"packet_id", "candidates"}, set(am.SHORTLIST_KEYS))
        self.assertEqual(doc["analista_modelo"], "gemini-x")

    def test_hook_marks_claude_code_but_respects_console_selector(self):
        script = ROOT / "tools" / "stamp_analyst.py"
        cierre = self.dir / "resultado_cierre_llm.md"
        other = self.dir / "notas.md"
        cierre.write_text(_cierre(), encoding="utf-8")
        other.write_text("x", encoding="utf-8")

        def hook(path):
            event = json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(path)}})
            return subprocess.run([sys.executable, str(script), "--hook"], input=event, text=True,
                                  capture_output=True, check=False)

        self.assertEqual(hook(cierre).returncode, 0)
        self.assertEqual(am.markdown_file_mark(cierre), ("claude_code", am.ORIGIN_ENVIRONMENT))
        hook(other)
        self.assertEqual(other.read_text(encoding="utf-8"), "x")
        am.stamp_file(cierre, chosen="deepseek_api")
        hook(cierre)  # Claude Code corrige el formato de una respuesta importada: la autoría no cambia
        self.assertEqual(am.markdown_file_mark(cierre), ("deepseek_api", am.ORIGIN_SELECTOR))


class LedgerPropagationTest(TestCase):
    def setUp(self):
        # Fixtures con fechas anteriores a la versión actual: sin corte (`config/ledger_epoch.json`).
        _epoch = mock.patch("bet_engine.ledger.epoch.start", return_value=None)
        _epoch.start()
        self.addCleanup(_epoch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "ledger.sqlite"

    def tearDown(self):
        self.tmp.cleanup()

    def _response(self, analyst=None):
        path = self.dir / "resultado_cierre_llm.md"
        path.write_text(_cierre(), encoding="utf-8")
        if analyst:
            am.stamp_file(path, chosen=analyst)
        return path

    def test_decision_and_pivots_carry_the_analyst(self):
        path = self._response("deepseek_api")
        sync.ingest_llm_decision_file(path, self.db, fixture_id=7, refresh_id="R1")
        llm_pivots.record_pivots(
            self.db, fixture_id=7, refresh_id="R1", kickoff_utc="2026-12-01T15:00:00Z", llm_decision="NO_BET",
            vetoed_selection_id=None, kind="RESPALDO", response_path=str(path),
            pivots=[{"selection_id": "S1", "reason": "r", "odd_at_pivot": 1.5}])
        with closing(store._connect(self.db)) as conn:
            self.assertEqual(tuple(conn.execute("SELECT analyst, analyst_origin FROM llm_decisions").fetchone()),
                             ("deepseek_api", "selector"))
            self.assertEqual(conn.execute("SELECT analyst FROM llm_pivots").fetchone()[0], "deepseek_api")

    def test_unmarked_response_is_a_visible_gap_and_set_analyst_closes_it(self):
        path = self._response()
        sync.ingest_llm_decision_file(path, self.db, fixture_id=8, refresh_id="R1")
        llm_pivots.record_pivots(
            self.db, fixture_id=8, refresh_id="R1", kickoff_utc="2026-12-01T15:00:00Z", llm_decision="NO_BET",
            vetoed_selection_id=None, kind="RESPALDO", response_path=str(path),
            pivots=[{"selection_id": "S1", "reason": "r", "odd_at_pivot": 1.5}])
        gaps = analyst_report.analysts_report(self.db)["lagunas"]
        self.assertEqual(gaps["llm_decisions"]["filas"], 1)
        self.assertEqual(gaps["llm_pivots"]["filas"], 1)
        done = analyst_report.set_analyst(self.db, path, "gemini carbon")
        self.assertEqual(done["filas"], {"shortlist_candidates": 0, "llm_decisions": 1, "llm_pivots": 1})
        gaps = analyst_report.analysts_report(self.db)["lagunas"]
        self.assertEqual((gaps["llm_decisions"]["filas"], gaps["llm_pivots"]["filas"]), (0, 0))
        self.assertEqual(am.markdown_file_mark(path), ("gemini_carbon", am.ORIGIN_SELECTOR))

    def test_backfill_reads_marks_of_old_rows(self):
        path = self._response("claude_code")
        store.init_db(self.db)
        with closing(store._connect(self.db)) as conn:
            conn.execute("INSERT INTO llm_decisions (fixture_id, refresh_id, decision, response_path) "
                         "VALUES (9, 'R0', 'NO_BET', ?)", (str(path),))
            conn.commit()
        self.assertEqual(analyst_report.backfill(self.db)["marcadas"]["llm_decisions"], 1)
        report = analyst_report.analysts_report(self.db)
        self.assertEqual(report["cierre"]["claude_code"]["cierres"], 1)

    def test_report_by_analyst_and_kind(self):
        for analyst, results in (("claude_code", (1, 1, 0)), ("deepseek_api", (0, 0, 1))):
            path = self.dir / f"{analyst}.md"
            path.write_text(_cierre(analista=analyst), encoding="utf-8")
            am.stamp_file(path, env=NO_ENV)
            for i, result in enumerate(results):
                llm_pivots.record_pivots(
                    self.db, fixture_id=100 + i + (10 if analyst == "deepseek_api" else 0), refresh_id="R1",
                    kickoff_utc="2026-12-01T15:00:00Z", llm_decision="NO_BET", vetoed_selection_id=None,
                    kind="RESPALDO", response_path=str(path),
                    pivots=[{"selection_id": "S", "reason": "r", "odd_at_pivot": 1.5}])
                with closing(store._connect(self.db)) as conn:
                    conn.execute("UPDATE llm_pivots SET result = ?, settlement_status = 'SETTLED', profit_units = ? "
                                 "WHERE fixture_id = ?", (result, 0.5 if result else -1.0,
                                                         100 + i + (10 if analyst == "deepseek_api" else 0)))
                    conn.commit()
        picks = analyst_report.analysts_report(self.db)["picks"]
        self.assertEqual(picks["claude_code"]["RESPALDO"]["acierto"], round(2 / 3, 4))
        self.assertEqual(picks["deepseek_api"]["RESPALDO"]["acierto"], round(1 / 3, 4))
        self.assertAlmostEqual(picks["claude_code"]["RESPALDO"]["exigido"], round(1 / 1.5, 4))
        from tools import ledger_cli

        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(ledger_cli.main(["analysts-report", "--db", str(self.db)]), 0)
        self.assertIn("Claude Code", out.getvalue())
        self.assertIn("DeepSeek API", out.getvalue())


class CommandsTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_check_cierre_decision_stamps_and_reports_analyst(self):
        import prematch_steps

        path = self.dir / "resultado_cierre_llm.md"
        path.write_text(_cierre(), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            rc = prematch_steps.main(["check-cierre-decision", "--response", str(path), "--fixture-id", "1",
                                      "--analyst", "deepseek", "--analyst-sin-entorno"])
        self.assertEqual(rc, 0)
        self.assertIn("analista=deepseek_api(selector)", out.getvalue())
        self.assertEqual(am.markdown_file_mark(path), ("deepseek_api", am.ORIGIN_SELECTOR))

    def test_check_cierre_decision_warns_on_gap(self):
        import prematch_steps

        path = self.dir / "resultado_cierre_llm.md"
        path.write_text(_cierre(), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            prematch_steps.main(["check-cierre-decision", "--response", str(path), "--fixture-id", "1",
                                 "--analyst-sin-entorno"])
        self.assertIn("AVISO laguna", out.getvalue())

    def test_shortlist_schema_accepts_only_mark_keys(self):
        from bet_engine.analytics.analyst_mark import SHORTLIST_KEYS

        allowed = {"packet_id", "candidates", *SHORTLIST_KEYS}
        stamped = am.stamp_shortlist({"packet_id": "p", "candidates": []}, "claude_code", am.ORIGIN_ENVIRONMENT)
        self.assertFalse(set(stamped) - allowed)
