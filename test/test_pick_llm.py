import argparse
import io
import json
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase, mock

import prematch_steps
from bet_engine.context.cierre_decision_schema import validate_cierre_llm_markdown
from bet_engine.ledger import llm_pivots
from tools import xi_manual

ALLOCS = []  # el motor no asignó stake a nada
CATALOG = [
    {"selection_id": "BTTSNO", "market_family": "BTTS", "canonical_key": "btts_no", "odd": "1.75",
     "market_header_literal": "Ambos equipos marcan", "selection_literal": "No", "target_scope": "MATCH",
     "settlement_status": "VERIFIED_STANDARD", "captured_at_utc": "2026-12-05T19:40:00+00:00"},
    {"selection_id": "SHOTS", "market_family": "PLAYER_SHOTS_ON_TARGET", "canonical_key": None, "odd": "2.10",
     "market_header_literal": "Tiros a puerta del jugador", "selection_literal": "Ricardo Horta 1+",
     "target_scope": "PLAYER", "target_entity": "Ricardo Horta",
     "settlement_status": "SETTLEMENT_UNVERIFIED", "captured_at_utc": "2026-12-05T19:40:00+00:00"},
]


def _md(block):
    return "# Cierre\n\n```json\n" + json.dumps(block) + "\n```\n"


def _factors(*pps):
    return [{"factor": f"factor {i}", "pp": pp, "evidence": "ficha, fila 3", "en_precio": False}
            for i, pp in enumerate(pps)]


def _pick(selection_id="BTTSNO", pps=(4.0, 3.0), **extra):
    block = {"decision": "PICK_LLM", "selection_id": selection_id, "stake_pct": 0.0,
             "veto_reasons": ["Braga con Carvalho a cero 6/9"], "ratifies_quant_decision": False, **extra}
    if pps is not None:
        block["context_factors"] = _factors(*pps)
    return block


# Anclas del motor (numeros_motor.json): BTTS No sin calibración -> mercado sin margen 0,55.
NUMBERS = {"filas": [
    {"selection_id": "BTTSNO", "ancla": {"p": 0.55, "fuente": "MERCADO_SIN_MARGEN"}},
    {"selection_id": "SHOTS", "ancla": {"p": 0.50, "fuente": "MERCADO_SIN_MARGEN"}},
]}


class PickLlmSchemaTest(TestCase):
    def test_pick_llm_is_allowed_without_engine_allocation(self):
        v = validate_cierre_llm_markdown(_md(_pick()), allocations=ALLOCS)
        self.assertEqual(v["status"], "OK", v)
        self.assertEqual(v["decision_block"]["context_pp_total"], 7.0)
        self.assertNotIn("p_llm", v["decision_block"])

    def test_pick_llm_requires_context_factors_and_zero_stake(self):
        for bad in (_pick(pps=None), _pick(pps=()), _pick(pps=(6.0,)), _pick(pps=(5.0, 5.0, 1.0)),
                    _pick(stake_pct=0.5), _pick(selection_id=None), {**_pick(pps=None), "p_llm": 0.62}):
            v = validate_cierre_llm_markdown(_md(bad), allocations=ALLOCS)
            self.assertEqual(v["status"], "INVALIDO_FORMATO", bad)

    def test_plain_pick_still_needs_engine_allocation(self):
        block = {**_pick(), "decision": "PICK", "stake_pct": 0.5}
        v = validate_cierre_llm_markdown(_md(block), allocations=ALLOCS)
        self.assertEqual(v["status"], "INVALIDO_FORMATO")
        self.assertIn("LLM_ESCALA_SELECCION_NO_AUTORIZADA", v["reason"])


class PickLlmCheckCommandTest(TestCase):
    def setUp(self):
        # Fixtures con fechas anteriores a la versión actual: sin corte (`config/ledger_epoch.json`).
        _epoch = mock.patch("bet_engine.ledger.epoch.start", return_value=None)
        _epoch.start()
        self.addCleanup(_epoch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.refresh = base / "refresh" / "2026-12-05_20-10-00_sin-xi"
        (self.refresh / "1575555").mkdir(parents=True)
        self.catalog = self.refresh / "1575555" / "catalogo_cierre.json"
        self.catalog.write_text(json.dumps({"entries": CATALOG}), encoding="utf-8")
        (self.refresh / "1575555" / "numeros_motor.json").write_text(json.dumps(NUMBERS), encoding="utf-8")
        self.db = base / "ledger.sqlite"
        self.response = self.refresh / "1575555" / "resultado_cierre_llm.md"

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, block, lineup=None):
        row = {"fixture_id": 1575555, "kickoff_utc": "2099-12-05T20:30:00+00:00", "catalog": str(self.catalog),
               "comparisons": [], "execution_ticket": {"allocations": []}, "lineup": lineup}
        cierre = self.refresh / "cierre.json"
        cierre.write_text(json.dumps({"fixtures": [row]}), encoding="utf-8")
        self.response.write_text(_md(block), encoding="utf-8")
        args = argparse.Namespace(response=self.response, cierre_json=cierre, fixture_id=1575555, db=self.db)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = prematch_steps.cmd_check_cierre_decision(args)
        return rc, out.getvalue()

    def test_pick_llm_on_catalog_selection_is_registered_flat(self):
        rc, out = self._run(_pick())
        self.assertEqual(rc, 0, out)
        self.assertIn("PICK_LLM registrado", out)
        rows = llm_pivots.pivots(self.db)
        self.assertEqual((rows[0]["kind"], rows[0]["p_llm"], rows[0]["odd_at_pivot"]), ("PICK_LLM", 0.62, 1.75))
        self.assertEqual((rows[0]["p_anchor"], rows[0]["anchor_source"], rows[0]["context_pp"]),
                         (0.55, "MERCADO_SIN_MARGEN", 7.0))
        self.assertEqual(llm_pivots.pivots_report(self.db, kind="PICK_LLM")["registered"], 1)
        self.assertEqual(llm_pivots.pivots_report(self.db, kind="PIVOT")["registered"], 0)

    def test_pick_llm_without_edge_is_rejected(self):
        rc, out = self._run(_pick(pps=(3.0,)))  # (0,55 + 0,03) × 1,75 = 1,015 < 1,03
        self.assertEqual(rc, 1)
        self.assertIn("PICK_LLM_SIN_VENTAJA", out)
        self.assertEqual(llm_pivots.pivots(self.db), [])

    def test_pick_llm_needs_own_context_even_if_anchor_already_has_edge(self):
        # Revisión del lote 2026-12-06 22:00: el empuje +DATOS deja el ancla con EV >= +3 % por sí sola.
        rich = {"filas": [{"selection_id": "BTTSNO", "ancla": {"p": 0.62, "fuente": "MERCADO_SIN_MARGEN+DATOS"}}]}
        (self.refresh / "1575555" / "numeros_motor.json").write_text(json.dumps(rich), encoding="utf-8")
        priced = [{"factor": "baja ya publicada", "pp": 4.0, "evidence": "rueda de prensa", "en_precio": True}]
        for block in (_pick(pps=(1.0,)), _pick(pps=(0.0,)), _pick(pps=None, context_factors=priced)):
            rc, out = self._run(block)
            self.assertEqual(rc, 1, out)
            self.assertIn("PICK_LLM_SIN_CONTEXTO_PROPIO", out)
        self.assertEqual(llm_pivots.pivots(self.db), [])
        rc, out = self._run(_pick(pps=(2.0,)))
        self.assertEqual(rc, 0, out)

    def test_pick_llm_with_anchor_below_floor_is_rejected(self):
        low = {"filas": [{"selection_id": "BTTSNO", "ancla": {"p": 0.15, "fuente": "MERCADO_SIN_MARGEN"}}]}
        (self.refresh / "1575555" / "numeros_motor.json").write_text(json.dumps(low), encoding="utf-8")
        rc, out = self._run(_pick(pps=(5.0, 5.0)))
        self.assertEqual(rc, 1)
        self.assertIn("PICK_LLM_ANCLA_BAJO_SUELO", out)

    def test_pick_llm_without_engine_anchor_is_rejected(self):
        (self.refresh / "1575555" / "numeros_motor.json").unlink()
        rc, out = self._run(_pick())
        self.assertEqual(rc, 1)
        self.assertIn("PICK_LLM_SIN_ANCLA_DEL_MOTOR", out)

    def test_prop_pick_llm_requires_confirmed_starter(self):
        # 2026-12-13: sin XI publicado pasa (la casa anula el prop si no sale de titular); el T-75 veta.
        rc, out = self._run(_pick("SHOTS", (5.0,)))
        self.assertEqual(rc, 0, out)
        bench = {"confirmed_complete_22": True, "api_roster": [{"name": "Ricardo Horta", "role": "SUPLENTE"}]}
        rc, out = self._run(_pick("SHOTS", (5.0,)), lineup=bench)
        self.assertIn("NO_TITULAR(SUPLENTE)", out)
        starter = {"confirmed_complete_22": True, "api_roster": [{"name": "R. Horta", "role": "TITULAR"}]}
        rc, out = self._run(_pick("SHOTS", (5.0,)), lineup=starter)
        self.assertEqual(rc, 0, out)

    def test_prop_pick_llm_rejects_player_who_does_not_complete_matches(self):
        # 2026-12-13 (caso Prass, cambiado en el 50'): solo un TITULAR_SOLIDO puede ser PICK_LLM de prop.
        starter = {"confirmed_complete_22": True, "api_roster": [{"name": "R. Horta", "role": "TITULAR"}]}
        for clase, ok in (("ROTATIVO", False), ("TITULAR_CON_RELEVOS", False), ("TITULAR_SOLIDO", True)):
            numbers = {"filas": [{"selection_id": "SHOTS", "ancla": {"p": 0.50, "fuente": "MERCADO_SIN_MARGEN"},
                                  "perfil_minutos": {"clase": clase, "fiable": clase == "TITULAR_SOLIDO",
                                                     "titularidades": 4, "apariciones": 6,
                                                     "minutos_medios_titular": 71, "salidas_antes_75": 2}}]}
            (self.refresh / "1575555" / "numeros_motor.json").write_text(json.dumps(numbers), encoding="utf-8")
            rc, out = self._run(_pick("SHOTS", (5.0,)), lineup=starter)
            self.assertEqual(rc, 0 if ok else 1, out)
            if not ok:
                self.assertIn("PICK_LLM_PROP_MINUTOS_NO_FIABLES", out)

    def test_prop_pick_llm_rejects_adverse_or_unstable_role(self):
        # 2026-12-13 (caso Højbjerg): titular y minutos no bastan; el rol de hoy o su inestabilidad veta.
        starter = {"confirmed_complete_22": True, "api_roster": [{"name": "R. Horta", "role": "TITULAR"}]}
        minutes = {"clase": "TITULAR_SOLIDO", "fiable": True, "titularidades": 8, "apariciones": 8,
                   "minutos_medios_titular": 90, "salidas_antes_75": 0}
        cases = (
            ({"efecto": "ADVERSO", "direccion": "MAS_ATRASADO", "hoy": {"clase": "MEDIO_DEFENSIVO", "grid": "3:1"},
              "habitual": {"clase_habitual": "MEDIO_OFENSIVO", "nivel": "ESTABLE"}}, "PICK_LLM_PROP_ROL_ADVERSO"),
            ({"efecto": "SIN_XI", "habitual": {"nivel": "INESTABLE", "nota": "3 de 8 como mediapunta"}},
             "PICK_LLM_PROP_ROL_INESTABLE"),
            ({"efecto": "FAVORABLE", "habitual": {"nivel": "ESTABLE"}}, None),
        )
        for check, token in cases:
            numbers = {"filas": [{"selection_id": "SHOTS", "ancla": {"p": 0.50, "fuente": "MERCADO_SIN_MARGEN"},
                                  "perfil_minutos": minutes, "perfil_rol": check}]}
            (self.refresh / "1575555" / "numeros_motor.json").write_text(json.dumps(numbers), encoding="utf-8")
            rc, out = self._run(_pick("SHOTS", (5.0,)), lineup=starter)
            self.assertEqual(rc, 1 if token else 0, out)
            if token:
                self.assertIn(token, out)


class XiManualHelperTest(TestCase):
    ROW = {"fixture_id": 1575555, "bwin_event_id": "123", "home": "SC Braga", "away": "Arouca",
           "kickoff_utc": "2026-12-05T20:30:00+00:00",
           "priced_and_linked_options": [
               {"target_entity": "Ricardo Horta", "player_evidence": {"player_id": 41103, "side": "home"}},
               {"target_entity": "Victor Gómez", "player_evidence": {"player_id": 153290, "side": "home"}},
               {"target_entity": "Pablo Gozálbez", "player_evidence": {"player_id": 9, "side": "away"}},
           ]}

    def test_parse_and_link_names_to_prop_player_ids(self):
        home = ["Hornicek", "Víctor Gómez", "Niakaté", "Bright", "Lagerbielke", "Zalazar", "Moutinho",
                "Gorby", "Horta", "Roger", "El Ouazzani"]
        away = ["Mantl", "Esgaio", "Popovic", "Sylla", "Tiago", "Pedro Santos", "Pablo Gozálbez", "Dante",
                "Trezza", "Jason", "Mujica"]
        text = "fuente: SofaScore\nurl: https://www.sofascore.com/x\nlocal: " + ", ".join(home) + "\nvisitante:\n" + "\n".join(away)
        parsed = xi_manual.parse_text(text)
        self.assertEqual((len(parsed["home"]), len(parsed["away"]), parsed["source"]), (11, 11, "SofaScore"))
        with tempfile.TemporaryDirectory() as tmp:
            shot = Path(tmp) / "xi.png"
            shot.write_bytes(b"img")
            payload, unmatched = xi_manual.build_payload(lote_row=self.ROW, parsed=parsed, screenshots=[shot],
                                                         captured_at_utc="2026-12-05T19:45:00+00:00")
        ids = {s.get("name"): s.get("id") for side in payload["teams"].values() for s in side["starters"]}
        self.assertEqual((ids["Ricardo Horta"], ids["Victor Gómez"], ids["Pablo Gozálbez"]), (41103, 153290, 9))
        self.assertEqual(len(unmatched), 19)
        self.assertEqual(payload["source_kind"], "EXTERNAL_PROVIDER")

    def test_wrong_count_or_missing_screenshot_fails(self):
        parsed = xi_manual.parse_text("fuente: SofaScore\nlocal: a, b\nvisitante: c")
        with self.assertRaises(ValueError):
            xi_manual.build_payload(lote_row=self.ROW, parsed=parsed, screenshots=[Path(__file__)],
                                    captured_at_utc="2026-12-05T19:45:00+00:00")
        with self.assertRaises(ValueError):
            xi_manual.build_payload(lote_row=self.ROW, parsed={**parsed, "home": ["x"] * 11, "away": ["y"] * 11},
                                    screenshots=[], captured_at_utc="2026-12-05T19:45:00+00:00")


class XiAutoTranscriptionTest(TestCase):
    KNOWN = {
        "home": [{"id": i, "name": n} for i, n in enumerate(
            ["Bernardo Fontes", "G. Lagerbielke", "A. Barišić", "B. Arrey-Mbi", "Gabri Martínez", "João Moutinho",
             "J. Gorby", "M. Dorgeles", "Ricardo Horta", "Pau Victor", "Fran Navarro", "Tiago Sá", "Víctor Gómez"], 1)],
        "away": [{"id": i, "name": n} for i, n in enumerate(
            ["I. de Arruabarrena", "Tiago Esgaio", "José Fontán", "Javi Sánchez", "O. Lebedenko", "E. van Ee",
             "T. Fukui", "A. Trezza", "Mateo Flores", "N. Djouahra", "Barbero", "Pablo Gozálbez"], 100)],
    }

    def test_pasted_text_cuts_bench_and_reads_formations(self):
        text = """Braga 3-4-2-1
31 B. Fontes 6.55
14 G. Lagerbielke
37 A. L. Barišić
26 B. Arrey-Mbi
77 G. Martínez
8 J. Moutinho
29 J. Gorby
20 M. Dorgeles
21 (c) R. Horta
10 P. Víctor
9 F. Navarro
Arouca 4-2-3-1
12 I. de Arruabarrena
28 T. Esgaio
3 J. Fontán
15 J. Sánchez
18 O. Lebedenko
6 E. v. Ee
8 T. Fukui
19 A. Trezza
21 M. Flores
7 N. Djouahra
17 I. Barbero
Sustituciones
12 Tiago Sá
10 Pablo Gozálbez
"""
        items = xi_manual.paste_items(text, "pegado.txt")
        result = xi_manual.transcribe(items, self.KNOWN)
        self.assertEqual((len(result["home"]), len(result["away"])), (11, 11), result)
        self.assertNotIn("Tiago Sá", result["home"])  # suplente, después de «Sustituciones»
        self.assertNotIn("Pablo Gozálbez", result["away"])
        self.assertEqual(result["formation"], {"home": "3-4-2-1", "away": "4-2-3-1"})
        parsed = xi_manual.parse_text(xi_manual.auto_transcription_text(result, "Texto pegado"))
        self.assertEqual((len(parsed["home"]), parsed["formation"]["home"]), (11, "3-4-2-1"))

    def test_split_names_in_screenshot_columns_and_ocr_confusions(self):
        items = [
            {"file": "a.png", "text": "21 (c) R.", "x": 0.35, "y": 0.45, "w": 0.04},
            {"file": "a.png", "text": "6 E. v. Ee", "x": 0.71, "y": 0.45, "w": 0.05},
            {"file": "a.png", "text": "Horta", "x": 0.36, "y": 0.48, "w": 0.03},
            {"file": "a.png", "text": "12 l. de", "x": 0.92, "y": 0.62, "w": 0.04},
            {"file": "a.png", "text": "Arruabarrena", "x": 0.90, "y": 0.64, "w": 0.08},
            {"file": "a.png", "text": "6.89", "x": 0.36, "y": 0.42, "w": 0.02},
        ]
        result = xi_manual.transcribe(items, self.KNOWN)
        self.assertEqual(result["home"], ["Ricardo Horta"])
        self.assertEqual(sorted(result["away"]), ["E. van Ee", "I. de Arruabarrena"])

    def test_formation_goes_into_payload(self):
        parsed = {"source": "SofaScore", "home": ["x%d" % i for i in range(11)], "away": ["y%d" % i for i in range(11)],
                  "formation": {"home": "3-4-2-1", "away": "4-2-3-1"}}
        payload, _ = xi_manual.build_payload(lote_row=XiManualHelperTest.ROW, parsed=parsed, screenshots=[Path(__file__)],
                                             captured_at_utc="2026-12-05T19:45:00+00:00")
        self.assertEqual(payload["teams"]["home"]["formation"], "3-4-2-1")
        from bet_engine.context.lineup_manager import validate_manual_lineup_payload
        v = validate_manual_lineup_payload(payload, expected_fixture_id=1575555, expected_event_id="123",
                                           kickoff_utc="2026-12-05T20:30:00+00:00")
        self.assertEqual(v["api_like_payload"]["response"][0]["formation"], "3-4-2-1")


class EngineNumbersTest(TestCase):
    """numeros_motor.json: calibrada = p con la que decide el motor; sin calibrar = precio sin
    margen movido hacia los datos según la muestra (2026-12-06)."""

    def test_anchor_rule(self):
        from bet_engine.context.engine_numbers import anchor_for

        # Sin muestra, el precio sin margen puro.
        self.assertEqual(anchor_for(0.47, 0.389, "NO_ACREDITADA"), (0.389, "MERCADO_SIN_MARGEN"))
        self.assertEqual(anchor_for(0.47, 0.389, "NO_ACREDITADA", sample_n=8), (0.389, "MERCADO_SIN_MARGEN"))
        # n=16: peso 0,5 x 16/20 = 0,4 -> 0,389 + 0,4 x 0,081 = 0,4214.
        self.assertEqual(anchor_for(0.47, 0.389, "NO_ACREDITADA", sample_n=16), (0.4214, "MERCADO_SIN_MARGEN+DATOS"))
        # El empuje de los datos nunca pasa de ±6 pp.
        self.assertEqual(anchor_for(0.70, 0.40, "NO_ACREDITADA", sample_n=40), (0.46, "MERCADO_SIN_MARGEN+DATOS"))
        # Familias de resultado: sin empuje de datos (revisión del lote 2026-12-06 22:00).
        self.assertEqual(anchor_for(0.35, 0.177, "NO_ACREDITADA", sample_n=20, family="DNB"),
                         (0.177, "MERCADO_SIN_MARGEN"))
        self.assertEqual(anchor_for(0.33, None, "NO_ACREDITADA", price_p=0.25, sample_n=20, family="HT_OR_FT"),
                         (0.25, "PRECIO_SIN_MARGEN_MAX_2VIAS"))
        self.assertEqual(anchor_for(0.70, 0.40, "NO_ACREDITADA", sample_n=40, family="GOALS_FT"),
                         (0.40, "MERCADO_SIN_MARGEN"))  # 2026-12-31: goles a 90' sin empuje
        # Por equipo tampoco (auditoría del 2026-12-14: el motor comprime al favorito).
        self.assertEqual(anchor_for(0.70, 0.40, "NO_ACREDITADA", sample_n=40, family="GOALS_TEAM"),
                         (0.4, "MERCADO_SIN_MARGEN"))
        # Calibrada: la p con la que decide la política (acercada al mercado), no la cruda.
        self.assertEqual(anchor_for(0.587, 0.497, "LIMITADA", p_engine=0.542), (0.542, "MODELO"))
        self.assertEqual(anchor_for(0.47, 0.389, "LIMITADA"), (0.47, "MODELO"))
        # Sin par de dos vías: precio menos el mayor margen, también movido por los datos.
        self.assertEqual(anchor_for(0.47, None, "NO_ACREDITADA"), (None, None))
        self.assertEqual(anchor_for(0.33, None, "NO_ACREDITADA", price_p=0.30, sample_n=20),
                         (0.315, "PRECIO_SIN_MARGEN_MAX_2VIAS+DATOS"))

    def test_calibrated_row_uses_the_policy_probability(self):
        from bet_engine.context.engine_numbers import build_engine_numbers

        entries = [{"selection_id": "O25", "canonical_key": "over_2_5_goals", "odd": "1.85",
                    "market_family": "GOALS_TOTAL", "market_header_literal": "Total de goles",
                    "selection_literal": "Más de 2,5"}]
        numbers = build_engine_numbers(
            fixture_id=1, catalog_entries=entries, verified_odds={"over_2_5_goals": 1.85},
            model_options=[{"selection_key": "over_2_5_goals", "p_model": 0.5872, "raw_sample_n": 16}],
            devig_map={"over_2_5_goals": {"p_market_fair": 0.4973, "overround": 0.08, "market_way": 2}},
            calibration_for=lambda fam: {"level": "LIMITADA"},
            quant_policy_for=lambda *a: {"p_model": 0.5422, "p_model_raw": 0.5872, "status": "NO_BET:X"})
        row = numbers["filas"][0]
        # Antes el ancla era 0,5872 (+8,6 % de EV aparente) aunque el motor decidía con 0,5422 (+0,3 %).
        self.assertEqual(row["ancla"], {"p": 0.5422, "fuente": "MODELO"})
        self.assertEqual(row["pp_hasta_ev_minimo"], 1.5)
        self.assertEqual(row["pp_para_pick_llm"], 2.0)  # nunca menos del contexto mínimo

    def test_build_marks_candidates_and_points_needed(self):
        from bet_engine.context.engine_numbers import build_engine_numbers, candidate_summary_lines

        entries = [{"selection_id": "OV15", "canonical_key": "away_over_1_5_goals", "odd": "2.37",
                    "market_family": "GOALS_TEAM", "market_header_literal": "Columbus - Total de goles",
                    "selection_literal": "Más de 1,5", "target_scope": "AWAY"}]
        numbers = build_engine_numbers(
            fixture_id=1, catalog_entries=entries, verified_odds={"away_over_1_5_goals": 2.37},
            model_options=[{"selection_key": "away_over_1_5_goals", "market_family": "GOALS_TEAM", "p_model": 0.4705,
                            "p_low": 0.362, "p_high": 0.5721, "raw_sample_n": 16}],
            devig_map={"away_over_1_5_goals": {"p_market_fair": 0.3892, "overround": 0.0842}},
            calibration_for=lambda fam: {"level": "NO_ACREDITADA"}, quant_policy_for=lambda *a: None,
            candidate_ids={"OV15"},
            candidate_decisions={"OV15": {"status": "SOLO_EXPLORATORIO_CALIBRACION_NO_ACREDITADA"}})
        row = numbers["filas"][0]
        # Columbus más de 1,5 (por equipo): sin empuje de datos desde el 2026-12-14 (antes 0,4217 +DATOS).
        self.assertEqual(row["ancla"], {"p": 0.3892, "fuente": "MERCADO_SIN_MARGEN"})
        self.assertFalse(row["puede_tener_stake_motor"])
        self.assertEqual(row["pp_hasta_ev_minimo"], 4.5)  # 1,03 / 2,37 = 0,4346 -> +4,5 pp sobre 0,3892
        self.assertEqual(row["pp_para_pick_llm"], 4.5)  # por encima del mínimo de +2 pp de contexto
        self.assertIn("stake del motor posible: NO", candidate_summary_lines(numbers)[0])

    def test_player_prop_gets_conservative_price_anchor_and_engine_reference(self):
        from bet_engine.context.engine_numbers import build_engine_numbers, candidate_summary_lines

        entries = [{"selection_id": "SOT1", "canonical_key": None, "odd": "2.00", "market_family": "PLAYER_ON_TARGET",
                    "market_header_literal": "Jugador - Total de tiros a portería (1+)", "selection_literal": "Zaroury",
                    "target_scope": "PLAYER", "target_entity": "Zaroury"}]
        numbers = build_engine_numbers(
            fixture_id=1, catalog_entries=entries, verified_odds={}, model_options=[],
            devig_map={"btts_yes": {"p_market_fair": 0.5, "overround": 0.06, "market_way": 2},
                       "btts_no": {"p_market_fair": 0.5, "overround": 0.06, "market_way": 2},
                       "home_win": {"p_market_fair": 0.4, "overround": 0.12, "market_way": 3}},
            calibration_for=lambda fam: {"level": "NO_ACREDITADA"}, quant_policy_for=lambda *a: None,
            candidate_ids={"SOT1"},
            prop_estimates={"SOT1": {"p_model": 0.58, "p_low": 0.4, "p_high": 0.7, "starter_sample_n": 9,
                                     "status": "DESCARTADO_PROP:X"}})
        row = numbers["filas"][0]
        # 1/2,00 = 0,50 / (1 + 0,06): solo cuenta el mayor margen de DOS vías, no el 1X2 de tres.
        # n=9 titularidades: por debajo de la muestra mínima, los datos no mueven el ancla.
        self.assertEqual(row["ancla"], {"p": 0.4717, "fuente": "PRECIO_PROP_SIN_MARGEN_MAX_2VIAS"})
        self.assertEqual((row["p_motor"], row["requiere_titular"], row["puede_tener_stake_motor"]), (0.58, True, False))
        self.assertEqual(row["pp_para_pick_llm"], 4.3)  # 1,03 / 2 = 0,515
        self.assertIn("TITULAR confirmado", candidate_summary_lines(numbers)[0])

    def test_long_shot_props_are_not_listed_and_low_anchor_has_no_pick_llm(self):
        from bet_engine.context.engine_numbers import build_engine_numbers

        entries = [{"selection_id": "LONG", "odd": "91.0", "market_family": "PLAYER_SCORER", "target_scope": "PLAYER",
                    "market_header_literal": "Goleadores | Varios goles", "selection_literal": "X"},
                   {"selection_id": "LONGCAND", "odd": "9.5", "market_family": "PLAYER_ASSISTS", "target_scope": "PLAYER",
                    "market_header_literal": "Asistencias", "selection_literal": "Y"}]
        numbers = build_engine_numbers(
            fixture_id=1, catalog_entries=entries, verified_odds={}, model_options=[],
            devig_map={"btts_yes": {"overround": 0.06, "market_way": 2}},
            calibration_for=lambda fam: {}, quant_policy_for=lambda *a: None, candidate_ids={"LONGCAND"})
        self.assertEqual([r["selection_id"] for r in numbers["filas"]], ["LONGCAND"])
        self.assertIsNone(numbers["filas"][0]["pp_para_pick_llm"])
