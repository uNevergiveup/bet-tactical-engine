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
    {"selection_id": "HTX", "market_family": "BTTS", "canonical_key": "btts_no", "odd": "1.55",
     "market_header_literal": "Ambos equipos marcan | Tiempo reglamentario", "selection_literal": "No",
     "target_scope": "MATCH", "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "CAND", "market_family": "RESULT_AT_MINUTE", "canonical_key": "md_res60_home", "odd": "2.25",
     "market_header_literal": "Resultado al min. 60:00", "selection_literal": "FC Barcelona",
     "target_scope": "MATCH", "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-08T14:06:44+00:00"},
    {"selection_id": "PROP", "market_family": "PLAYER_ON_TARGET", "canonical_key": "player_x", "odd": "1.50",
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
    # Total (no reparte fuerza entre equipos): el motor fiable muy por debajo lo contradice.
    _fila("HTX", "BTTS", 1.55, 0.60, p_motor=0.40),
    _fila("CAND", "RESULT_AT_MINUTE", 2.25, 0.416, p_motor=0.49),
    _fila("PROP", "PLAYER_ON_TARGET", 1.50, 0.62, p_motor=0.70, requiere_titular=True),
]}


SOLID = {"clase": "TITULAR_SOLIDO", "fiable": True, "apariciones": 12, "titularidades": 12,
         "minutos_medios_titular": 86, "salidas_antes_75": 0}
STABLE_ROLE = {"efecto": "NEUTRO", "habitual": {"clase_habitual": "DEFENSA", "nivel": "ESTABLE"}}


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
        # Sin techo de cuota (2026-12-13) pero con piso de 1,30 (2026-12-18, Istra–Osijek @ 1,17).
        low = {**rows["U45"], "cuota": 1.17}
        self.assertIn("RESPALDO_CUOTA_BAJA(1.17<1.3)", backup_pick.rejection_reasons(low))
        self.assertEqual(backup_pick.rejection_reasons({**rows["U45"], "cuota": 1.30}), [])
        self.assertEqual(backup_pick.rejection_reasons({**rows["U45"], "cuota": 3.20}), [])
        self.assertEqual(backup_pick.board([low]), [])
        self.assertFalse(any("CUOTA_FUERA" in r for r in backup_pick.rejection_reasons(rows["O25"])))
        self.assertTrue(any("CONTRA_MOTOR" in r for r in backup_pick.rejection_reasons(rows["HTX"])))
        self.assertTrue(any("PROP" in r for r in backup_pick.rejection_reasons(rows["PROP"])))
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
        self.assertIn("Candidatos a pick principal", "\n".join(backup_pick.board_lines(board)))

    def test_schema_shape(self):
        ok = validate_cierre_llm_markdown(_md(_block({"selection_id": "U45", "reason": "partido de 2-3 goles"})),
                                          allocations=[])
        self.assertEqual(ok["status"], "OK", ok)
        self.assertEqual(validate_cierre_llm_markdown(_md(_block(None)), allocations=[])["status"], "OK")
        for bad in ("U45", {"selection_id": "U45"}, {"selection_id": "", "reason": "x"},
                    {"selection_id": "U45", "reason": "x", "context_factors": [{"factor": "f", "pp": 9, "evidence": "e"}]}):
            self.assertEqual(validate_cierre_llm_markdown(_md(_block(bad)), allocations=[])["status"],
                             "INVALIDO_FORMATO", bad)


class StrengthMotorTest(TestCase):
    """Auditoría del lote 2026-12-14: en familias de fuerza relativa el motor comprime al favorito
    (Dinamo motor 47 % frente a 72 % del mercado) y su p no cuenta si se aleja más de 5 pp del precio."""

    def _row(self, sid, fam, odd, anchor, p_motor, fair=None, source="MERCADO_SIN_MARGEN"):
        row = _fila(sid, fam, odd, anchor, p_motor=p_motor, p_mercado_sin_margen=fair)
        row["ancla"]["fuente"] = source
        return row

    def test_favourite_not_rejected_by_compressed_motor(self):
        dinamo = self._row("DIN", "1X2", 1.40, 0.7152, 0.4738, fair=0.7152)
        self.assertEqual(backup_pick.rejection_reasons(dinamo), [])
        p, warning = backup_pick.motor_signal(dinamo)
        self.assertIsNone(p)
        self.assertTrue(warning.startswith("P_MOTOR_NO_FIABLE_FUERZA_RELATIVA"))
        # Hándicap 1-2 del favorito (derivada de resultado): tampoco lo rechaza el motor.
        ah = self._row("AH", "HANDICAP_1_2", 1.73, 0.5181, 0.2609, fair=0.5181)
        self.assertEqual(backup_pick.rejection_reasons(ah), [])

    def test_motor_within_gap_still_counts_in_strength_families(self):
        row = self._row("DC", "DOUBLE_CHANCE", 1.40, 0.68, 0.71, fair=0.68)
        self.assertEqual(backup_pick.motor_signal(row), (0.71, None))
        # Por equipo, contra el precio sin margen y no contra el ancla con datos.
        team = self._row("GT", "GOALS_TEAM", 1.66, 0.5923, 0.62, fair=0.58, source="MERCADO_SIN_MARGEN+DATOS")
        self.assertEqual(backup_pick.motor_signal(team), (0.62, None))
        team_far = self._row("GT2", "GOALS_TEAM", 1.66, 0.5923, 0.7331, fair=0.55, source="MERCADO_SIN_MARGEN+DATOS")
        self.assertIsNone(backup_pick.motor_signal(team_far)[0])

    def test_totals_and_cross_league_warning_unchanged(self):
        total = self._row("C", "CORNERS_TOTAL", 1.58, 0.60, 0.45, fair=0.58)
        self.assertEqual(backup_pick.motor_signal(total), (0.45, None))
        # Goles a 90' (2026-12-31): lejos del mercado el motor ni rechaza ni empuja; cerca sigue contando.
        goals = self._row("U35", "GOALS_FT", 1.58, 0.60, 0.45, fair=0.58)
        self.assertTrue(backup_pick.motor_signal(goals)[1].startswith("P_MOTOR_NO_FIABLE_GOLES_90"))
        self.assertFalse(any("CONTRA_MOTOR" in r for r in backup_pick.rejection_reasons(goals)))
        self.assertEqual(backup_pick.motor_signal(self._row("U", "GOALS_FT", 1.58, 0.60, 0.61, fair=0.58)), (0.61, None))
        self.assertTrue(any("CONTRA_MOTOR" in r for r in backup_pick.rejection_reasons(total)))
        cross = {**self._row("X", "GOALS_FT", 1.58, 0.60, 0.45), "aviso_motor": "P_MOTOR_NO_FIABLE_INTERLIGA_SIN_ELO"}
        self.assertEqual(backup_pick.motor_signal(cross), (None, "P_MOTOR_NO_FIABLE_INTERLIGA_SIN_ELO"))

    def test_team_split_anchor_has_no_data_push(self):
        from bet_engine.context.engine_numbers import anchor_for
        # Por equipo: ancla = precio sin margen aunque haya muestra (antes 59 % con +DATOS en Dinamo U2,5).
        self.assertEqual(anchor_for(0.7331, 0.55, None, sample_n=20, family="GOALS_TEAM"), (0.55, "MERCADO_SIN_MARGEN"))
        self.assertEqual(anchor_for(0.80, 0.55, None, sample_n=20, family="CORNERS_HANDICAP_3W")[1], "MERCADO_SIN_MARGEN")
        # Goles a 90' (2026-12-31) y de 1.ª parte (2026-12-30): precio sin margen. Córners totales conservan el empuje.
        self.assertEqual(anchor_for(0.65, 0.55, None, sample_n=20, family="GOALS_FT"), (0.55, "MERCADO_SIN_MARGEN"))
        p, source = anchor_for(0.65, 0.55, None, sample_n=20, family="CORNERS_TOTAL")
        self.assertTrue(source.endswith("+DATOS") and p > 0.55)
        self.assertEqual(anchor_for(0.72, 0.59, None, sample_n=18, family="GOALS_H1"), (0.59, "MERCADO_SIN_MARGEN"))
        self.assertEqual(anchor_for(0.68, 0.55, None, sample_n=18, family="GOALS_BOTH_HALVES"),
                         (0.55, "MERCADO_SIN_MARGEN"))
        self.assertEqual(anchor_for(0.60, 0.50, None, sample_n=18, family="ASIAN_TOTAL",
                                    canonical_key="gd_asian_total_h1_under_125"), (0.50, "MERCADO_SIN_MARGEN"))

    def test_families_added_on_2026_12_31_have_no_push(self):
        from bet_engine.context.engine_numbers import anchor_for
        for fam in ("TEAM_WIN_A_HALF", "WIN_EITHER_HALF", "ON_TARGET_MOST", "CARDS_MOST", "CARDS_MOST_H1",
                    "CARDS_MOST_H2", "CLEAN_SHEET", "MULTIGOAL_TEAM"):
            self.assertEqual(anchor_for(0.70, 0.55, None, sample_n=20, family=fam), (0.55, "MERCADO_SIN_MARGEN"), fam)
            self.assertIsNone(backup_pick.motor_signal(self._row("X", fam, 1.6, 0.55, 0.70, fair=0.55))[0], fam)

    def test_team_shot_lines_use_price_even_if_calibrated(self):
        from bet_engine.context.engine_numbers import anchor_for
        for fam in ("ON_TARGET_COLLECTIVE", "SHOTS_COLLECTIVE"):
            self.assertEqual(anchor_for(0.70, 0.55, "LIMITADA", p_engine=0.62, sample_n=20, family=fam,
                                        canonical_key="home_over_4_5_on_target"), (0.55, "MERCADO_SIN_MARGEN"))
            # La línea del partido sigue con la p calibrada.
            self.assertEqual(anchor_for(0.70, 0.55, "LIMITADA", p_engine=0.62, sample_n=20, family=fam,
                                        canonical_key="over_8_5_on_target"), (0.62, "MODELO"))
        row = self._row("T", "ON_TARGET_COLLECTIVE", 1.6, 0.55, 0.70, fair=0.55)
        self.assertEqual(backup_pick.motor_signal({**row, "canonical_key": "over_8_5_on_target"}), (0.70, None))
        self.assertIsNone(backup_pick.motor_signal({**row, "canonical_key": "away_over_3_5_on_target"})[0])

    def test_h1_under_1_5_bias_silenced_and_not_catapulted_to_top(self):
        """Auditoría 2026-12-30 (Hapoel PT–Maccabi Haifa): el motor de 1.ª parte inflaba Menos de 1,5 (+9,5 pp)
        y lo subía al top de la tabla de respaldo por delante de totales FT sólidos."""
        h1_u15 = self._row("H1U15", "GOALS_H1", 1.53, 0.5921, 0.6866, fair=0.5921)
        ft_u35 = self._row("FTU35", "GOALS_FT", 1.49, 0.6600, 0.7000, fair=0.6400)
        p_sig, warn = backup_pick.motor_signal(h1_u15)
        self.assertIsNone(p_sig)
        self.assertTrue(warn.startswith("P_MOTOR_NO_FIABLE_SESGO_GOLES_1P"))
        board = backup_pick.board([h1_u15, ft_u35])
        self.assertEqual([b["selection_id"] for b in board], ["FTU35", "H1U15"])
        self.assertIn("sesgo al Menos en 1ª parte", "\n".join(backup_pick.board_lines(board)))

    def test_board_no_longer_ranks_underdog_handicap_first(self):
        rows = [
            self._row("LOK3", "EUROPEAN_HANDICAP_1X2", 1.35, 0.6267, 0.884, fair=0.6267),  # débil +3, motor +26 pp
            self._row("DINU25", "GOALS_TEAM", 1.66, 0.5923, 0.7331, fair=0.55, source="MERCADO_SIN_MARGEN+DATOS"),
            self._row("DIN", "1X2", 1.40, 0.7152, 0.4738, fair=0.7152),
            self._row("U45", "GOALS_FT", 1.35, 0.7578, 0.7903, fair=0.74),  # total, motor +3 pp: cuenta
            self._row("O15", "GOALS_FT", 1.32, 0.82, 0.80, fair=0.82),  # total, motor -2 pp
        ]
        board = backup_pick.board(rows)
        order = [b["selection_id"] for b in board]
        self.assertEqual(order[0], "U45")
        # Silenciadas = neutras (0 pp): detrás del total con motor a favor, delante del que va en contra;
        # entre ellas, por ancla.
        self.assertEqual(order[1:4], ["DIN", "LOK3", "DINU25"])
        self.assertEqual(order[4], "O15")
        by_id = {b["selection_id"]: b for b in board}
        self.assertIsNone(by_id["LOK3"]["p_motor"])
        self.assertIn("comprime al favorito", "\n".join(backup_pick.board_lines(board)))


class BoardThemesTest(TestCase):
    """Decisión del usuario, 2026-12-23: córners y tarjetas llegan a la tabla aunque haya muchos goles."""

    def _row(self, sid, fam, sel, p_motor, odd=1.45, anchor=0.64):
        return {**_fila(sid, fam, odd, anchor, p_motor=p_motor), "seleccion": sel}

    def test_missing_themes_are_added_after_the_first_ten(self):
        goals = [self._row(f"G{i}", "GOALS_FT", "Más de 1,5", 0.689 - i / 1000) for i in range(12)]
        rest = [self._row("GU", "GOALS_FT", "Menos de 4,5", 0.66), self._row("C1", "CORNERS_TOTAL", "Más de 8,5", 0.65),
                self._row("C2", "CORNERS_TOTAL", "Más de 7,5", 0.64), self._row("K1", "CARDS_TOTAL", "Menos de 5,5", 0.63),
                self._row("K2", "CARDS_TOTAL", "Menos de 6,5", 0.62), self._row("KX", "CARDS_TOTAL", "Más de 2,5", 0.40)]
        board = backup_pick.board(goals + rest)
        # 2026-12-29: como mucho 4 de goles entre las primeras; los demás temas ocupan los huecos libres.
        self.assertEqual([b["selection_id"] for b in board[:4]], ["G0", "G1", "G2", "G3"])
        # La mejor de cada tema y lado; KX no cumple las reglas (el motor la contradice) y no se fuerza.
        self.assertEqual([b["selection_id"] for b in board[4:]], ["C1", "C2", "K1", "K2", "GU"])
        text = "\n".join(backup_pick.board_lines(board))
        self.assertEqual(text.count("- **[por tema]** `"), 1)

    def test_combined_goal_markets_count_for_the_goal_cap(self):
        rows = [self._row(f"G{i}", "GOALS_FT" if i % 2 else "RESULT_AND_GOALS", "Más de 1,5", 0.80 - i / 1000)
                for i in range(8)]
        rows += [self._row(f"R{i}", "DOUBLE_CHANCE", "1X", 0.60, anchor=0.60) for i in range(3)]
        board = backup_pick.board(rows)
        ids = [b["selection_id"] for b in board]
        self.assertEqual(sum(sid.startswith("G") for sid in ids), backup_pick.MAX_GOAL_ROWS)
        self.assertEqual([sid for sid in ids if sid.startswith("R")], ["R0", "R1", "R2"])

    def test_status_says_why_a_theme_is_missing(self):
        rows = [self._row("G", "GOALS_FT", "Más de 1,5", 0.80), self._row("K", "CARDS_TOTAL", "Más de 2,5", 0.40)]
        status = backup_pick.theme_status(rows, ["GOALS_FT", "CARDS_TOTAL", "FOULS_COLLECTIVE"])
        self.assertEqual((status["GOLES"], status["TARJETAS"], status["FALTAS"], status["CÓRNERS"]),
                         ("CON_OPCION_APTA", "SIN_OPCION_APTA", "SIN_NUMERO_DEL_MOTOR", "NO_CAPTURADO"))
        text = "\n".join(backup_pick.board_lines(backup_pick.board(rows), status))
        self.assertIn("No están en el catálogo de este cierre", text)
        self.assertNotIn("No están en el catálogo", "\n".join(backup_pick.board_lines([])))

    def test_theme_already_present_is_not_repeated(self):
        rows = [self._row("K0", "CARDS_TOTAL", "Menos de 5,5", 0.90)]
        rows += [self._row(f"G{i}", "GOALS_FT", "Más de 1,5", 0.689 - i / 1000) for i in range(9)]
        rows += [self._row("K1", "CARDS_TOTAL", "Menos de 6,5", 0.65)]
        self.assertEqual([b["selection_id"] for b in backup_pick.board(rows, limit=5)], ["K0", "G0", "G1", "G2", "G3"])


class BackupCheckCommandTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.db = base / "ledger.sqlite"
        self.refreshes = {}

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, block, refresh="2026-12-08_15-06-17_sin-xi", catalog_entries=None, numbers=None, row_extra=None):
        folder = Path(self.tmp.name) / "refresh" / refresh
        (folder / str(FID)).mkdir(parents=True, exist_ok=True)
        catalog = folder / str(FID) / "catalogo_cierre.json"
        catalog.write_text(json.dumps({"entries": catalog_entries or CATALOG}), encoding="utf-8")
        (folder / str(FID) / "numeros_motor.json").write_text(json.dumps(numbers or NUMBERS), encoding="utf-8")
        row = {"fixture_id": FID, "kickoff_utc": "2099-12-08T20:00:00+00:00", "catalog": str(catalog),
               "comparisons": [{"selection_id": "CAND"}], "execution_ticket": {"allocations": []},
               **(row_extra or {})}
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
        for sid, token in (("PROP", "PROP_SIN_PERFIL"), ("HTX", "CONTRA_MOTOR")):
            rc, out = self._run(_block({"selection_id": sid, "reason": "x"}))
            self.assertEqual(rc, 1, (sid, out))
            self.assertIn(token, out)

    def _prop_numbers(self, **extra):
        foul = dict(NUMBERS["filas"][-1], perfil_minutos=SOLID, perfil_rol=STABLE_ROLE, **extra)
        return {"filas": NUMBERS["filas"][:-1] + [foul]}

    def test_reliable_prop_can_be_the_backup(self):
        """2026-12-20: un prop es respaldo como cualquier mercado si es titular sólido, rol estable y probable."""
        rc, out = self._run(_block({"selection_id": "PROP", "reason": "lateral con 11 faltas en 12 titularidades"}),
                            numbers=self._prop_numbers())
        self.assertEqual(rc, 0, out)
        self.assertIn("PICK_RESPALDO registrado", out)
        self.assertEqual([r["selection_id"] for r in llm_pivots.pivots(self.db) if r["kind"] == "RESPALDO"], ["PROP"])

    def test_prop_backup_rejected_without_minutes_role_or_starter(self):
        rc, out = self._run(_block({"selection_id": "PROP", "reason": "x"}))  # fila sin perfiles
        self.assertEqual(rc, 1, out)
        self.assertIn("RESPALDO_PROP_SIN_PERFIL_MINUTOS", out)
        unstable = dict(STABLE_ROLE, habitual={"clase_habitual": "MEDIO", "nivel": "VARIABLE"})
        numbers = self._prop_numbers()
        numbers["filas"][-1]["perfil_rol"] = unstable
        rc, out = self._run(_block({"selection_id": "PROP", "reason": "x"}), numbers=numbers)
        self.assertEqual(rc, 1, out)
        self.assertIn("RESPALDO_PROP_ROL_NO_ESTABLE(VARIABLE)", out)
        # Con XI confirmado, un suplente no vale.
        lineup = {"confirmed_complete_22": True,
                  "api_roster": [{"name": "Enzo Fernández", "role": "SUPLENTE", "side": "home"}]}
        rc, out = self._run(_block({"selection_id": "PROP", "reason": "x"}), numbers=self._prop_numbers(),
                            row_extra={"lineup": lineup})
        self.assertEqual(rc, 1, out)
        self.assertIn("RESPALDO_PROP_JUGADOR_NO_TITULAR(SUPLENTE)", out)
        lineup["api_roster"][0]["role"] = "TITULAR"
        rc, out = self._run(_block({"selection_id": "PROP", "reason": "x"}), numbers=self._prop_numbers(),
                            row_extra={"lineup": lineup})
        self.assertEqual(rc, 0, out)

    def test_shots_fouls_and_tackles_are_paper_only(self):
        """2026-12-29: nunca son el respaldo que se juega, aunque cumplan minutos y rol."""
        for fam in ("PLAYER_SHOTS", "PLAYER_FOULS_COMMITTED", "PLAYER_TACKLES"):
            row = _fila("X", fam, 1.50, 0.62, requiere_titular=True, perfil_minutos=SOLID, perfil_rol=STABLE_ROLE)
            self.assertEqual(backup_pick.rejection_reasons(row), [f"RESPALDO_PROP_SOLO_PAPEL({fam})"])
            self.assertEqual(backup_pick.board([row]), [])

    def test_prop_family_must_be_settleable(self):
        row = _fila("X", "PLAYER_FIRST_SCORER", 3.0, 0.55, requiere_titular=True, perfil_minutos=SOLID,
                    perfil_rol=STABLE_ROLE)
        self.assertIn("RESPALDO_NO_LIQUIDABLE(PLAYER_FIRST_SCORER)", backup_pick.rejection_reasons(row))
        ok = _fila("Y", "PLAYER_GOAL_OR_ASSIST", 1.50, 0.62, requiere_titular=True, perfil_minutos=SOLID,
                   perfil_rol=STABLE_ROLE)
        self.assertEqual(backup_pick.rejection_reasons(ok), [])
        self.assertEqual([b["selection_id"] for b in backup_pick.board([ok])], ["Y"])

    def test_veto_relation_is_measured_never_blocks(self):
        base = {"selection_id": "U45", "reason": "2-3 goles", "en_contra": []}
        rc, out = self._run(_block(base))
        self.assertEqual(rc, 0, out)
        self.assertIn("AVISO el respaldo no declara `relacion_con_veto`", out)
        self.assertEqual(llm_pivots.backup_report(self.db)["veto_relation"], {})
        rc, out = self._run(_block({**base, "relacion_con_veto": "MISMO_SENTIDO"}))
        self.assertEqual(rc, 0, out)
        self.assertNotIn("relacion_con_veto", out)
        self.assertEqual(llm_pivots.backup_report(self.db)["veto_relation"]["MISMO_SENTIDO"]["registered"], 1)
        rc, _ = self._run(_block({**base, "relacion_con_veto": "otra cosa"}))
        self.assertEqual(rc, 0)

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
