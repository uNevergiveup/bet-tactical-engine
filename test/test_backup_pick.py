"""Pick de respaldo (decisión del usuario, 2026-12-08): la selección más sólida del partido en franja
probable, sin stake, registrada aparte (kind = RESPALDO) para medir si acierta más que la cuota."""

import argparse
import io
import json
import sqlite3
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase

import prematch_steps
from bet_engine.context import backup_pick
from bet_engine.context.cierre_decision_schema import validate_cierre_llm_markdown
from bet_engine.ledger import llm_pivots

FID = 1635626
CATALOG = [
    {"selection_id": "U45", "market_family": "GOALS_FT", "canonical_key": "under_4_5_goals", "odd": "1.40",
     "market_header_literal": "Total de goles | Tiempo reglamentario", "selection_literal": "Menos de 4,5",
     "target_scope": "MATCH", "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "O25", "market_family": "GOALS_FT", "canonical_key": "over_2_5_goals", "odd": "2.10",
     "market_header_literal": "Total de goles | Tiempo reglamentario", "selection_literal": "Más de 2,5",
     "target_scope": "MATCH", "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "HTX", "market_family": "HT_OR_FT", "canonical_key": "gd_htorft_draw", "odd": "1.55",
     "market_header_literal": "Descanso o final del partido", "selection_literal": "X",
     "target_scope": "MATCH", "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "CAND", "market_family": "RESULT_AT_MINUTE", "canonical_key": "md_res60_home", "odd": "2.25",
     "market_header_literal": "Resultado al min. 60:00", "selection_literal": "FC Barcelona",
     "target_scope": "MATCH", "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "FOUL", "market_family": "PLAYER_FOULS_COMMITTED", "canonical_key": "player_x", "odd": "1.50",
     "market_header_literal": "Jugador - Total de faltas (2+)", "selection_literal": "Enzo Fernández",
     "target_scope": "PLAYER", "target_entity": "Enzo Fernández", "settlement_status": "SETTLEMENT_UNVERIFIED",
     "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "GOL", "market_family": "PLAYER_SCORER", "canonical_key": "player_scorer_y", "odd": "2.10",
     "market_header_literal": "Goleador", "selection_literal": "Borja Mayoral", "target_scope": "PLAYER",
     "target_entity": "Borja Mayoral", "settlement_status": "SETTLEMENT_UNVERIFIED",
     "captured_at_utc": "2026-12-08T14:06:44+00:00"},
]


def _fila(sid, fam, odd, anchor, p_motor=None, ref=None, **extra):
    row = {"selection_id": sid, "familia": fam, "cuota": odd, "ancla": {"p": anchor, "fuente": "MERCADO_SIN_MARGEN"},
           "p_motor": p_motor, "mercado": "m", "seleccion": "s", "muestra_n": 17, **extra}
    if ref is not None:
        row["referencia_externa"] = {"p_justa": ref}
    return row


NUMBERS = {"filas": [
    _fila("U45", "GOALS_FT", 1.40, 0.663, p_motor=0.69, ref=0.688),
    _fila("O25", "GOALS_FT", 2.10, 0.45, p_motor=0.47),
    _fila("HTX", "HT_OR_FT", 1.55, 0.60, p_motor=0.40),  # motor fiable muy por debajo: lo contradice
    _fila("CAND", "RESULT_AT_MINUTE", 2.25, 0.416, p_motor=0.49),
    _fila("FOUL", "PLAYER_FOULS_COMMITTED", 1.50, 0.62, p_motor=0.70, requiere_titular=True),
]}


def _md(block):
    return "# Cierre\n\n```json\n" + json.dumps(block) + "\n```\n"


def _block(backup, **extra):
    block = {"decision": "NO_BET", "selection_id": "CAND", "stake_pct": 0.0, "veto_reasons": ["sin contexto"],
             "ratifies_quant_decision": True,
             "context_factors": [{"factor": "f", "pp": 0.5, "evidence": "ficha", "en_precio": False}], **extra}
    if backup is not ...:
        block["pick_respaldo"] = backup
    return block


class BackupRulesTest(TestCase):
    def test_rules_on_engine_rows(self):
        rows = {r["selection_id"]: r for r in NUMBERS["filas"]}
        self.assertEqual(backup_pick.rejection_reasons(rows["U45"]), [])
        self.assertTrue(any("CUOTA_FUERA" in r for r in backup_pick.rejection_reasons(rows["O25"])))
        self.assertTrue(any("CONTRA_MOTOR" in r for r in backup_pick.rejection_reasons(rows["HTX"])))
        self.assertTrue(any("PROP" in r for r in backup_pick.rejection_reasons(rows["FOUL"])))
        self.assertTrue(any("CONTEXTO_EN_CONTRA" in r
                            for r in backup_pick.rejection_reasons(rows["U45"], context_pp=-1.0)))
        # La p del motor entre ligas sin Elo no cuenta: con aviso, el motor ya no lo contradice.
        self.assertEqual(backup_pick.rejection_reasons({**rows["HTX"], "aviso_motor": "x"}), [])
        # Pinnacle claramente por debajo del ancla: el mercado afilado ve ese lado más débil.
        self.assertTrue(any("CONTRA_PINNACLE" in r
                            for r in backup_pick.rejection_reasons({**rows["U45"], "referencia_externa": {"p_justa": 0.60}})))

    def test_board_lists_only_valid_rows_with_pinnacle_first(self):
        board = backup_pick.board(NUMBERS["filas"])
        self.assertEqual([b["selection_id"] for b in board], ["U45"])
        self.assertIn("Candidatos a pick de respaldo", "\n".join(backup_pick.board_lines(board)))

    def test_schema_shape(self):
        ok = validate_cierre_llm_markdown(_md(_block({"selection_id": "U45", "reason": "partido de 2-3 goles"})),
                                          allocations=[])
        self.assertEqual(ok["status"], "OK", ok)
        self.assertEqual(validate_cierre_llm_markdown(_md(_block(None)), allocations=[])["status"], "OK")
        for bad in ("U45", {"selection_id": "U45"}, {"selection_id": "", "reason": "x"},
                    {"selection_id": "U45", "reason": "x", "context_factors": [{"factor": "f", "pp": 9, "evidence": "e"}]}):
            self.assertEqual(validate_cierre_llm_markdown(_md(_block(bad)), allocations=[])["status"],
                             "INVALIDO_FORMATO", bad)


class BackupCheckCommandTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.db = base / "ledger.sqlite"
        self.refreshes = {}

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, block, refresh="2026-12-08_15-06-17_sin-xi", catalog_entries=None, numbers=None):
        folder = Path(self.tmp.name) / "refresh" / refresh
        (folder / str(FID)).mkdir(parents=True, exist_ok=True)
        catalog = folder / str(FID) / "catalogo_cierre.json"
        catalog.write_text(json.dumps({"entries": catalog_entries or CATALOG}), encoding="utf-8")
        (folder / str(FID) / "numeros_motor.json").write_text(json.dumps(numbers or NUMBERS), encoding="utf-8")
        row = {"fixture_id": FID, "kickoff_utc": "2026-12-08T20:00:00+00:00", "catalog": str(catalog),
               "comparisons": [{"selection_id": "CAND"}], "execution_ticket": {"allocations": []}}
        cierre = folder / "cierre.json"
        cierre.write_text(json.dumps({"fixtures": [row]}), encoding="utf-8")
        response = folder / str(FID) / "resultado_cierre_llm.md"
        response.write_text(_md(block), encoding="utf-8")
        args = argparse.Namespace(response=response, cierre_json=cierre, fixture_id=FID, db=self.db)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = prematch_steps.cmd_check_cierre_decision(args)
        return rc, out.getvalue()

    def test_backup_registered_alongside_no_bet_adjustment(self):
        rc, out = self._run(_block({"selection_id": "U45", "reason": "ambas defensas conceden pero no 5+",
                                    "context_factors": [{"factor": "f", "pp": 1.0, "evidence": "e", "en_precio": False}]}))
        self.assertEqual(rc, 0, out)
        self.assertIn("PICK_RESPALDO registrado", out)
        rows = {r["kind"]: r for r in llm_pivots.pivots(self.db)}
        self.assertIn("AJUSTE_LLM", rows)
        backup = rows["RESPALDO"]
        self.assertEqual((backup["selection_id"], backup["odd_at_pivot"], backup["p_anchor"], backup["p_llm"]),
                         ("U45", 1.40, 0.663, 0.673))
        self.assertTrue(backup["refresh_id"].endswith("#RESPALDO"))

    def test_backup_can_be_the_same_selection_as_candidate_when_in_band(self):
        catalog = [dict(e, odd="1.70") if e["selection_id"] == "CAND" else e for e in CATALOG]
        numbers = {"filas": [_fila("CAND", "RESULT_AT_MINUTE", 1.70, 0.55, p_motor=0.56)
                             if r["selection_id"] == "CAND" else r for r in NUMBERS["filas"]]}
        rc, out = self._run(_block({"selection_id": "CAND", "reason": "lo más sólido"}),
                            catalog_entries=catalog, numbers=numbers)
        self.assertEqual(rc, 0, out)
        kinds = sorted(r["kind"] for r in llm_pivots.pivots(self.db))
        self.assertEqual(kinds, ["AJUSTE_LLM", "RESPALDO"])

    def test_rules_reject_out_of_band_prop_and_contradicted(self):
        for sid, token in (("O25", "CUOTA_FUERA"), ("FOUL", "PROP"), ("HTX", "CONTRA_MOTOR")):
            rc, out = self._run(_block({"selection_id": sid, "reason": "x"}))
            self.assertEqual(rc, 1, (sid, out))
            self.assertIn(token, out)

    def test_missing_backup_only_warns(self):
        rc, out = self._run(_block(...))
        self.assertEqual(rc, 0, out)
        self.assertIn("AVISO sin pick_respaldo", out)

    def test_late_refresh_cut_by_time_validates_against_early_close(self):
        """Lote 2026-12-10 18:00 (Getafe–Escaldes): el refresh de T-18 sale CIERRE_OPERATIVO sin
        candidatos ni catálogo, pero escribe el encargo de solo-veto. Su respuesta debe validarse contra
        el cierre anticipado y registrar respaldo y secundarios con el refresh_id nuevo."""
        rc, out = self._run(_block(...), refresh="2026-12-10_17-56-02_auto")
        self.assertEqual(rc, 0, out)
        late = Path(self.tmp.name) / "refresh" / "2026-12-10_18-27-09_auto"
        (late / str(FID)).mkdir(parents=True)
        cierre = late / "cierre.json"
        cierre.write_text(json.dumps({"fixtures": [{"fixture_id": FID, "status": "CIERRE_OPERATIVO",
                                                    "reason": "MODEL_LEAD_BELOW_30",
                                                    "execution_ticket": {"allocations": []}}]}), encoding="utf-8")
        response = late / str(FID) / "resultado_cierre_llm.md"
        response.write_text(_md(_block({"selection_id": "U45", "reason": "XI refuerza el partido corto"},
                                       pick_secundario=[{"selection_id": "GOL", "reason": "tira los penaltis"}])),
                            encoding="utf-8")
        args = argparse.Namespace(response=response, cierre_json=cierre, fixture_id=FID, db=self.db)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = prematch_steps.cmd_check_cierre_decision(args)
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertIn("se valida contra el cierre anticipado 2026-12-10_17-56-02_auto", buf.getvalue())
        late_rows = [r for r in llm_pivots.pivots(self.db) if r["refresh_id"].startswith("2026-12-10_18-27-09_auto")]
        self.assertEqual(sorted(r["kind"] for r in late_rows), ["AJUSTE_LLM", "PICK_SECUNDARIO", "RESPALDO"])
        with sqlite3.connect(self.db) as conn:
            status = conn.execute("select validation_status from llm_decisions where refresh_id = ?",
                                  ("2026-12-10_18-27-09_auto",)).fetchone()
        self.assertEqual(status, ("OK",))

    def test_report_counts_one_per_fixture_and_compares_with_odds(self):
        self._run(_block({"selection_id": "U45", "reason": "sin-xi"}))
        self._run(_block({"selection_id": "U45", "reason": "T-75"}), refresh="2026-12-08_18-45-00_xi")
        self.assertEqual(len([r for r in llm_pivots.pivots(self.db) if r["kind"] == "RESPALDO"]), 2)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE llm_pivots SET settlement_status='SETTLED', result=1, profit_units=0.4 "
                         "WHERE kind='RESPALDO'")
        report = llm_pivots.backup_report(self.db)
        self.assertEqual((report["registered"], report["settled"], report["hit_rate"]), (1, 1, 1.0))
        self.assertAlmostEqual(report["implied_by_odds"], round(1 / 1.40, 4))
        self.assertTrue(report["gate"].startswith("ACUMULANDO"))
