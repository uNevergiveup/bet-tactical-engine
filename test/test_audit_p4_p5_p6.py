"""P4–P6 de la auditoría del lote 2026-12-06 16:00.

P4: el refresh posterior a un cierre anticipado trabaja en modo solo-veto.
P5: la calibración se contrasta con el precio de Bwin, no con un pronóstico constante.
P6: hora de generación inventada por el proveedor, xG atípicos en la ficha y paquetes repetidos.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import prematch_hour_batch as hb
from bet_engine.analytics.early_tactical_scout import evaluate_external_reports
from bet_engine.context import match_dossier as md
from bet_engine.ledger import store
from bet_engine.markets import calibration_accreditation as ca
from bet_engine.markets import market_benchmark as mb


def _close_md(decision: str, selection_id: str | None) -> str:
    block = {"decision": decision, "selection_id": selection_id, "stake_pct": 0.0,
             "veto_reasons": ["sin ventaja"], "ratifies_quant_decision": decision == "NO_BET"}
    return "# Cierre\n\nDECISIÓN: " + decision + "\n\n```json\n" + json.dumps(block) + "\n```\n"


class PreviousCloseTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name) / "refresh"
        self.root.mkdir()

    def _refresh(self, name: str, fid: int, text: str | None, entries: list | None = None) -> Path:
        folder = self.root / name
        (folder / str(fid)).mkdir(parents=True)
        if text is not None:
            (folder / str(fid) / "resultado_cierre_llm.md").write_text(text, encoding="utf-8")
        if entries is not None:
            (folder / str(fid) / "catalogo_cierre.json").write_text(json.dumps({"entries": entries}), encoding="utf-8")
        return folder

    def test_no_previous_close_returns_none(self) -> None:
        current = self._refresh("2026-12-06_16-10-00_auto", 7, None)
        self.assertIsNone(hb._previous_close(self.root, current, 7))

    def test_latest_valid_previous_close_with_catalog_odd(self) -> None:
        self._refresh("2026-12-06_14-00-00_sin-xi", 7, _close_md("NO_BET", None))
        self._refresh("2026-12-06_15-00-00_sin-xi", 7, _close_md("NO_BET", "S1"),
                      [{"selection_id": "S1", "odd": 2.05, "market_header_literal": "Total goles",
                        "selection_literal": "Más de 2,5"}])
        self._refresh("2026-12-06_15-30-00_sin-xi", 7, "sin bloque json")  # inválido: se salta
        current = self._refresh("2026-12-06_16-10-00_auto", 7, None)
        prev = hb._previous_close(self.root, current, 7)
        self.assertEqual(prev["refresh_id"], "2026-12-06_15-00-00_sin-xi")
        self.assertEqual((prev["decision"], prev["selection_id"], prev["odd"]), ("NO_BET", "S1", 2.05))
        self.assertIn("Total goles", prev["selection_label"])
        text = "\n".join(hb._previous_close_lines(prev))
        self.assertIn("modo solo-veto", text)
        self.assertIn("`S1`", text)
        self.assertIn("@ 2.05", text)

    def test_other_fixture_is_ignored(self) -> None:
        self._refresh("2026-12-06_15-00-00_sin-xi", 8, _close_md("NO_BET", None))
        current = self._refresh("2026-12-06_16-10-00_auto", 7, None)
        self.assertIsNone(hb._previous_close(self.root, current, 7))


def _obs_db(path: Path, pairs: list[tuple[int, float, float, float, int]], league_id: int = 39) -> None:
    """pairs: (fixture_id, odd_over, odd_under, p_model_over, y_over)."""
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE observations (fixture_id INT, league_id INT, canonical_key TEXT, odd_open REAL, "
                     "p_model_raw REAL, p_model_eff REAL, result INT, kickoff_utc TEXT, market_family TEXT)")
        for fid, odd_o, odd_u, p, y in pairs:
            for key, odd, pm, res in (("over_2_5", odd_o, p, y), ("under_2_5", odd_u, 1 - p, 1 - y)):
                conn.execute("INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?)",
                             (fid, league_id, key, odd, pm, pm, res, f"2026-11-{fid % 28 + 1:02d}T15:00:00Z", "GOALS_FT"))


class MarketBenchmarkTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.db = Path(self._td.name) / "obs.sqlite"
        self.registry = Path(self._td.name) / "registry.json"
        self.registry.write_text(json.dumps({"competitions": [{"league_id": 999, "type": "NATIONAL_CUP"}]}))

    def test_model_worse_than_market_is_sin_ventaja(self) -> None:
        # Mercado 50/50 y modelo seguro y equivocado la mitad de las veces.
        _obs_db(self.db, [(i, 1.9, 1.9, 0.8 if i % 2 else 0.2, 0 if i % 2 else 1) for i in range(40)])
        block = mb.market_comparison(self.db, "GOALS_FT", registry_path=self.registry)
        self.assertEqual((block["n_pairs"], block["n_fixtures"]), (40, 40))
        self.assertAlmostEqual(block["brier_market"], 0.25, places=6)
        self.assertLess(block["gain_eff"], 0)
        self.assertEqual(mb.verdict(block)[0], "SIN_VENTAJA")

    def test_model_better_than_market_is_significant(self) -> None:
        _obs_db(self.db, [(i, 1.9, 1.9, 0.8 if i % 2 else 0.2, 1 if i % 2 else 0) for i in range(40)])
        block = mb.market_comparison(self.db, "GOALS_FT", registry_path=self.registry)
        self.assertEqual(mb.verdict(block)[0], "VENTAJA_SIGNIFICATIVA")
        self.assertGreater(block["gain_eff_ci95"][0], 0)

    def test_cups_are_excluded_and_few_fixtures_has_no_verdict(self) -> None:
        _obs_db(self.db, [(i, 1.9, 1.9, 0.5, 1) for i in range(10)], league_id=999)
        block = mb.market_comparison(self.db, "GOALS_FT", registry_path=self.registry)
        self.assertEqual(block["n_pairs"], 0)
        self.assertEqual(mb.verdict(block)[0], "SIN_CONTRASTE")
        self.assertEqual(mb.verdict(None)[0], "SIN_CONTRASTE")

    def test_accreditation_only_goes_down(self) -> None:
        no_edge = {"market_comparison": {"n_fixtures": 38, "gain_raw": -0.001, "gain_eff": -0.001,
                                         "gain_eff_ci95": [-0.004, 0.002]}}
        level, why, info = ca._apply_market_comparison(no_edge, ca.LEVEL_LIMITED, "x", {})
        self.assertEqual(level, ca.LEVEL_NONE)
        self.assertTrue(why.startswith("SIN_VENTAJA_VS_MERCADO"))
        self.assertEqual(info["market_comparison"], "SIN_VENTAJA")

        not_significant = {"market_comparison": {"n_fixtures": 38, "gain_raw": 0.001, "gain_eff": 0.001,
                                                 "gain_eff_ci95": [-0.002, 0.004], "gain_raw_ci95": [-0.002, 0.004]}}
        level, _, _ = ca._apply_market_comparison(not_significant, ca.LEVEL_ACCREDITED, "x", {})
        self.assertEqual(level, ca.LEVEL_LIMITED)
        level, _, _ = ca._apply_market_comparison(not_significant, ca.LEVEL_LIMITED, "x", {})
        self.assertEqual(level, ca.LEVEL_LIMITED)
        # Sin bloque no cambia nada.
        level, why, _ = ca._apply_market_comparison({}, ca.LEVEL_LIMITED, "x", {})
        self.assertEqual((level, why), (ca.LEVEL_LIMITED, "x"))


class ProviderTimestampTests(unittest.TestCase):
    KICKOFF = datetime(2026, 12, 6, 16, 30, tzinfo=timezone.utc)

    def _report(self, extra_header: str, received: datetime) -> dict:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        path = Path(td.name) / "gemini_7919396_focused.md"
        path.write_text(
            "fixture_id: 1557506\nevent_id: 7919396\nanalysis_cutoff_utc: 2026-12-06T14:49:43Z\n"
            "generated_at_utc: 2026-12-06T14:49:43Z\n\n" + extra_header +
            "# Tottenham vs Arsenal\n\nTottenham y Arsenal llegan al derbi con bajas. "
            "Hecho: Tottenham sin su lateral titular (CONFIRMADO_OFICIAL).\n", encoding="utf-8")
        os.utime(path, (received.timestamp(), received.timestamp()))
        return evaluate_external_reports([{"source": "gemini", "path": str(path), "discovered": True}],
                                         fixture_id=1557506, event_id="7919396", home="Tottenham",
                                         away="Arsenal", kickoff_utc=self.KICKOFF)

    def test_generated_after_receipt_is_receipt_bound(self) -> None:
        received = datetime(2026, 12, 6, 15, 6, 41, tzinfo=timezone.utc)
        out = self._report("fixture\\_id: 1557506\nanalysis\\_cutoff\\_utc: 2026-12-06T16:30:00Z\n"
                           "generated\\_at\\_utc: 2026-12-06T16:05:17Z\n\n", received)
        self.assertEqual(len(out["accepted"]), 1, out["rejected"])
        rep = out["accepted"][0]
        self.assertEqual(rep["timestamp_status"], "RECEIPT_BOUND_PREMATCH")
        self.assertEqual(rep["timestamp_provenance"], "FILE_RECEIPT")
        self.assertTrue(rep["declared_timestamp_invalid_utc"].startswith("2026-12-06T16:05:17"))
        self.assertIn("PROVIDER_TIMESTAMP_AFTER_RECEIPT", rep["warnings"])

    def test_cutoff_at_kickoff_alone_is_fine(self) -> None:
        received = datetime(2026, 12, 6, 15, 6, 41, tzinfo=timezone.utc)
        out = self._report("analysis\\_cutoff\\_utc: 2026-12-06T16:30:00Z\n\n", received)
        self.assertEqual(len(out["accepted"]), 1, out["rejected"])
        rep = out["accepted"][0]
        self.assertNotEqual(rep["timestamp_status"], "RECEIPT_BOUND_PREMATCH")
        self.assertNotIn("PROVIDER_TIMESTAMP_AFTER_RECEIPT", rep["warnings"])


class ExtremeXgTests(unittest.TestCase):
    def _view(self, gf: int, ga: int, xg: float, xg_opp: float) -> dict:
        return {"gf": gf, "ga": ga, "xg": xg, "xg_opp": xg_opp, "result": "W" if gf > ga else "L" if gf < ga else "D",
                "reds": [], "timeline": []}

    def test_extreme_xg_is_tagged_and_left_out_of_averages(self) -> None:
        odd = self._view(0, 2, 6.21, 2.85)
        self.assertIn("XG_ATIPICO", md._script_tags(odd))
        self.assertNotIn("ENCAJA_POR_ENCIMA_DE_XG", md._script_tags(odd))
        agg = md.aggregate([odd, self._view(1, 1, 1.2, 0.8), self._view(2, 0, 1.6, 0.4)])
        self.assertEqual((agg["xg_for"], agg["xg_against"], agg["n_xg"], agg["n_xg_atipico"]), (1.4, 0.6, 2, 1))
        self.assertIn("atípico", md._fmt_agg(agg))
        split = md._split_summary([odd, self._view(1, 1, 1.2, 0.8)])
        self.assertEqual((split["xg"], split["xg_opp"]), (1.2, 0.8))

    def test_normal_xg_keeps_overperformance_tags(self) -> None:
        self.assertIn("SOBRERRENDIMIENTO_GOLEADOR", md._script_tags(self._view(3, 0, 1.2, 0.5)))


class RepeatedPacketTests(unittest.TestCase):
    def test_only_last_packet_is_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "l.sqlite"
            base = {"origin": "PYTHON", "fixture_id": 1, "selection_id": "S1", "bwin_event_id": "E1",
                    "match_name": "A vs B", "role": "prefinalist", "market_family": "GOALS_FT",
                    "created_at_utc": "t0", "updated_at_utc": "t0"}
            store.upsert_shortlist_candidate(db, {**base, "packet_id": "pkt1"})
            store.upsert_shortlist_candidate(db, {**base, "packet_id": "pkt2"})
            _, rows = store.query_readonly(db, "SELECT packet_id, es_ultimo_paquete FROM v_resultados_completos "
                                               "ORDER BY packet_id")
            self.assertEqual([(r["packet_id"], r["es_ultimo_paquete"]) for r in rows], [("pkt1", 0), ("pkt2", 1)])
            with sqlite3.connect(db) as conn:
                conn.execute("INSERT INTO fixtures (fixture_id, home, away) VALUES (1, 'A', 'B')")
            _, summary = store.query_readonly(db, "SELECT python_candidates FROM v_partidos_resumen")
            self.assertEqual(summary[0]["python_candidates"], 1)


if __name__ == "__main__":
    unittest.main()
