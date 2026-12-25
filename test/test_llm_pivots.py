import json
import tempfile
from contextlib import closing
from pathlib import Path
from unittest import TestCase, mock

from bet_engine.context.cierre_decision_schema import validate_cierre_llm_markdown
from bet_engine.ledger import llm_pivots, store

ALLOCS = [{"selection_id": "OVER35", "decision": "BET", "stake_pct_bank": 0.61, "evaluation_lane": "QUANT_CALIBRATED"}]
CATALOG = [
    {"selection_id": "UNDER25", "market_family": "GOALS_FT", "canonical_key": "under_2_5_goals", "odd": "1.9",
     "market_header_literal": "Total de goles | Tiempo reglamentario", "selection_literal": "Menos de 2,5",
     "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-04T23:15:16+00:00"},
    {"selection_id": "BTTSNO", "market_family": "BTTS", "canonical_key": "btts_no", "odd": "1.78",
     "market_header_literal": "Ambos equipos marcan | Tiempo reglamentario", "selection_literal": "No",
     "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-04T23:15:16+00:00"},
]


def _md(block):
    return "# Cierre\n\n```json\n" + json.dumps(block) + "\n```\n"


def _block(**extra):
    return {"decision": "NO_BET", "selection_id": "OVER35", "stake_pct": 0.0, "veto_reasons": ["x"],
            "ratifies_quant_decision": False, **extra}


class PaperPivotSchemaTest(TestCase):
    def test_block_without_pivots_is_unchanged(self):
        v = validate_cierre_llm_markdown(_md(_block()), allocations=ALLOCS)
        self.assertEqual(v["status"], "OK")
        self.assertNotIn("paper_pivots", v["decision_block"])

    def test_pivots_never_affect_monotony_or_stake(self):
        pivots = [{"selection_id": "UNDER25", "reason": "vuelta cerrada"}]
        v = validate_cierre_llm_markdown(_md(_block(paper_pivots=pivots)), allocations=ALLOCS)
        self.assertEqual(v["status"], "OK")
        self.assertEqual(v["decision_block"]["paper_pivots"], pivots)
        self.assertEqual(v["decision_block"]["stake_pct"], 0.0)

    def test_invalid_pivots_are_rejected(self):
        for bad in ([{"selection_id": "OVER35", "reason": "mismo"}],
                    [{"selection_id": "UNDER25", "reason": "a"}, {"selection_id": "UNDER25", "reason": "b"}],
                    [{"selection_id": "UNDER25", "reason": ""}],
                    [{"selection_id": f"S{i}", "reason": "r"} for i in range(4)],
                    "UNDER25"):
            v = validate_cierre_llm_markdown(_md(_block(paper_pivots=bad)), allocations=ALLOCS)
            self.assertEqual(v["status"], "INVALIDO_FORMATO", bad)
            self.assertIn("PAPER_PIVOTS", v["reason"])


class PaperPivotLedgerTest(TestCase):
    def setUp(self):
        # Fixtures con fechas anteriores a la versión actual: sin corte (`config/ledger_epoch.json`).
        _epoch = mock.patch("bet_engine.ledger.epoch.start", return_value=None)
        _epoch.start()
        self.addCleanup(_epoch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "ledger.sqlite"

    def tearDown(self):
        self.tmp.cleanup()

    def test_resolve_rejects_selection_outside_catalog(self):
        resolved, errors = llm_pivots.resolve_pivots([{"selection_id": "NOPE", "reason": "r"}], CATALOG)
        self.assertEqual(resolved, [])
        self.assertEqual(errors, ["PIVOT_NOT_IN_CATALOG(NOPE)"])

    def test_rerecord_refreshes_odd_and_drops_stale_unsettled(self):
        def piv(sel, odd):
            return {"selection_id": sel, "reason": "r", "odd_at_pivot": odd, "market_header_literal": "M",
                    "selection_literal": sel}
        base = dict(fixture_id=2, refresh_id="R1", kickoff_utc="2099-12-05T01:30:00+00:00",
                    llm_decision="NO_BET", vetoed_selection_id=None, kind="PICK_SECUNDARIO")
        llm_pivots.record_pivots(self.db, pivots=[piv("A", 2.0), piv("B", 3.0)], **base)
        counts = llm_pivots.record_pivots(self.db, pivots=[piv("A", 1.8)], **base)
        self.assertEqual(counts, {"inserted": 0, "updated": 1, "removed": 1})
        rows = {r["selection_id"]: r for r in llm_pivots.pivots(self.db, "fixture_id = 2")}
        self.assertEqual(set(rows), {"A"})
        self.assertEqual(rows["A"]["odd_at_pivot"], 1.8)

    def test_record_settle_clv_and_report(self):
        model = [{"selection_key": "under_2_5_goals", "p_model": 0.35, "fair_odd": 2.86}]
        resolved, errors = llm_pivots.resolve_pivots(
            [{"selection_id": "UNDER25", "reason": "vuelta"}, {"selection_id": "BTTSNO", "reason": "fricción"}],
            CATALOG, model)
        self.assertEqual(errors, [])
        self.assertEqual(resolved[0]["p_model"], 0.35)
        kwargs = dict(fixture_id=1, refresh_id="R1", kickoff_utc="2026-12-05T01:30:00+00:00",
                      llm_decision="NO_BET", vetoed_selection_id="OVER35", pivots=resolved,
                      now_utc="2026-12-04T20:00:00+00:00")
        self.assertEqual(llm_pivots.record_pivots(self.db, **kwargs), {"inserted": 2, "updated": 0})
        self.assertEqual(llm_pivots.record_pivots(self.db, **kwargs), {"inserted": 0, "updated": 2})
        # Captura posterior (cuota de cierre) del under: bajó de 1.90 a 1.75 -> CLV positivo.
        with closing(store._connect(self.db)) as conn:
            conn.execute("INSERT INTO bwin_snapshots (fixture_id, captured_at_utc, txt_sha256) VALUES (1, ?, 'S2')",
                         ("2026-12-05T00:40:00+00:00",))
            conn.execute("INSERT INTO bwin_quotes (snapshot_sha256, fixture_id, selection_id, odd) VALUES ('S2', 1, 'UNDER25', 1.75)")
            conn.commit()
        early = llm_pivots.settle_pivots(self.db, lambda fid: {"hg": 1, "ag": 0}, now_utc="2026-12-05T02:00:00+00:00")
        self.assertEqual(early["too_early"], 2)
        done = llm_pivots.settle_pivots(self.db, lambda fid: {"hg": 1, "ag": 0}, now_utc="2026-12-05T06:00:00+00:00")
        self.assertEqual(done["settled"], 2)
        rows = {r["selection_id"]: r for r in llm_pivots.pivots(self.db)}
        self.assertEqual((rows["UNDER25"]["result"], rows["UNDER25"]["profit_units"]), (1, 0.9))
        self.assertAlmostEqual(rows["UNDER25"]["clv_pct"], round(1.9 / 1.75 - 1, 4))
        self.assertIsNone(rows["BTTSNO"]["clv_pct"])  # sin captura posterior
        self.assertEqual(rows["BTTSNO"]["result"], 1)
        report = llm_pivots.pivots_report(self.db)
        self.assertEqual((report["settled"], report["hit_rate"]), (2, 1.0))
        self.assertTrue(report["gate"].startswith("ACUMULANDO"))

    def test_report_on_empty_ledger_does_not_create_table(self):
        self.assertEqual(llm_pivots.pivots_report(self.db)["registered"], 0)
        self.assertFalse(self.db.exists())


class RefreshScheduleTest(TestCase):
    def test_schedule_uses_t30_without_xi_and_t75_window_with_xi(self):
        import prematch_hour_batch as hb

        free = hb.refresh_schedule("2026-12-05T00:00:00+00:00", False)  # 01:00 en Madrid
        # P4: el cierre sin XI va justo tras el research ("ya"), con el mismo límite duro T-30.
        self.assertEqual((free["mode"], free["hard_limit"], free["target"]), ("sin-xi", "00:30", "ya"))
        self.assertIn("solo revisa el XI para vetar", free["text"])
        xi = hb.refresh_schedule("2026-12-05T00:00:00+00:00", True)
        self.assertEqual((xi["mode"], xi["opens"], xi["hard_limit"]), ("xi-confirmado", "23:45", "00:40"))
