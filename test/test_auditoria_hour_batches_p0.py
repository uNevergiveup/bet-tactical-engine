"""Regresiones de la auditoría hour_batches 2026-12-02 (hallazgos P0/P1)."""

from __future__ import annotations

import hashlib
import json
import argparse
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

import prematch_hour_batch as hb
from bet_engine.context import cierre_decision_schema as cds
from bet_engine.context.closing_brief import _extract_unique_team_signals, build_closing_brief
from bet_engine.markets import bias_monitor as bm
from bet_engine.markets import calibration_accreditation as ca
from bet_engine.markets import staking_and_policy as _sp
from bet_engine.markets.staking_and_policy import (
    MAX_MODEL_MARKET_DIVERGENCE,
    evaluate_collective_quant_policy,
)


ACCREDITED = {"level": "ACREDITADA", "calibration_status": "CALIBRATED_OUT_OF_SAMPLE", "reason": "TEST"}
LIMITED = {"level": "LIMITADA",
           "calibration_status": "OUT_OF_SAMPLE_EVALUATED_LIMITED_SAMPLE_NOT_DECLARED_CALIBRATED", "reason": "TEST"}


def _goals_ft(**overrides):
    kwargs = dict(
        market_family="GOALS_FT",
        direction="OVER",
        temporal_scope="FT",
        odd=1.75,
        p_model=0.65,
        p_low=0.54,
        p_high=0.75,
        raw_sample_n=16,
        effective_sample_n=13.5,
        devig_info={"p_market_fair": 0.545, "overround": 0.052},
        calibration=ACCREDITED,
    )
    kwargs.update(overrides)
    return evaluate_collective_quant_policy(**kwargs)


def setUpModule() -> None:
    # Reglas de stake/compuerta con los priors a mano de siempre; la calibración de
    # `config/player_props.json` se prueba en test_player_secondary_pick.
    from bet_engine.markets import staking_and_policy as _sp

    _sp.PLAYER_PROPS_OVERRIDE = {}


def tearDownModule() -> None:
    from bet_engine.markets import staking_and_policy as _sp

    _sp.PLAYER_PROPS_OVERRIDE = None


class TestExtremeModelMarketDivergence(unittest.TestCase):
    def test_reference_case_still_authorized(self) -> None:
        self.assertTrue(_goals_ft()["bet_authorized"])

    def test_real_case_0807_vs_043_at_215_is_blocked(self) -> None:
        # Caso real: p_model_raw 0.8068 vs p_mercado_limpia 0.43 con cuota 2.15 (antes autorizado).
        res = _goals_ft(odd=2.15, p_model=0.8068, p_low=0.70, p_high=0.88,
                        devig_info={"p_market_fair": 0.43, "overround": 0.05})
        self.assertFalse(res["bet_authorized"])
        self.assertEqual(res["status"], "REVISION_DIVERGENCIA_EXTREMA")
        self.assertTrue(res["model_market_divergence_review"])
        self.assertEqual(res["raw_kelly_stake_pct"], 0.0)
        self.assertTrue(res["blocking_reasons"][0].startswith("DIVERGENCIA_EXTREMA_MODELO_MERCADO"))

    def test_block_is_independent_of_odd_and_sign(self) -> None:
        for odd in (1.30, 2.15, 2.90):
            res = _goals_ft(odd=odd, p_model=0.80, p_low=0.70, p_high=0.88,
                            devig_info={"p_market_fair": 0.80 - MAX_MODEL_MARKET_DIVERGENCE - 0.01})
            self.assertFalse(res["bet_authorized"], odd)
            self.assertEqual(res["status"], "REVISION_DIVERGENCIA_EXTREMA", odd)
        low = _goals_ft(p_model=0.30, devig_info={"p_market_fair": 0.55})
        self.assertFalse(low["bet_authorized"])
        self.assertEqual(low["status"], "REVISION_DIVERGENCIA_EXTREMA")

    def test_missing_market_fair_fails_closed(self) -> None:
        res = _goals_ft(devig_info=None)
        self.assertFalse(res["bet_authorized"])
        self.assertIn("DIVERGENCIA_MODELO_MERCADO_NO_VERIFICABLE(sin_p_market_fair)", res["blocking_reasons"])


class TestSampleGateUsesEffectiveN(unittest.TestCase):
    def test_real_case_n_raw_14_n_eff_725_is_blocked(self) -> None:
        res = _goals_ft(raw_sample_n=14, effective_sample_n=7.25)
        self.assertFalse(res["bet_authorized"])
        self.assertTrue(any(b.startswith("MUESTRA_GOLES_INSUFICIENTE(n_gate=7.25<10")
                            for b in res["blocking_reasons"]), res["blocking_reasons"])

    def test_gate_passes_when_both_above_minimum(self) -> None:
        self.assertTrue(_goals_ft(raw_sample_n=14, effective_sample_n=10.0)["bet_authorized"])

    def test_n_eff_above_raw_does_not_inflate_gate(self) -> None:
        res = _goals_ft(raw_sample_n=9, effective_sample_n=15.0)
        self.assertFalse(res["bet_authorized"])
        self.assertTrue(any(b.startswith("MUESTRA_GOLES_INSUFICIENTE(n_gate=9.00<10")
                            for b in res["blocking_reasons"]))

    def test_cross_league_minimum_uses_effective_n(self) -> None:
        res = _goals_ft(raw_sample_n=16, effective_sample_n=11.0, is_cross_league=True)
        self.assertTrue(any(b.startswith("MUESTRA_GOLES_INSUFICIENTE(n_gate=11.00<12")
                            for b in res["blocking_reasons"]))

    def test_missing_effective_n_fails_closed(self) -> None:
        res = _goals_ft(effective_sample_n=None)
        self.assertFalse(res["bet_authorized"])
        self.assertIn("MUESTRA_EFECTIVA_NO_DISPONIBLE", res["blocking_reasons"])


class TestOtherLeakGuardsUseEffectiveN(unittest.TestCase):
    """Hallazgo 3 (ampliación): las puertas de CORNER, 1X2/DC/DNB/HANDICAP, CARD/YELLOW/SHOT/FOUL
    y periodo parcial (H1/H2) también deben usar min(n_raw, n_eff), igual que GOALS_FT."""

    def test_corner_under_blocks_on_low_effective_n(self) -> None:
        blocked = evaluate_collective_quant_policy(
            market_family="CORNERS", direction="UNDER", temporal_scope="FT",
            odd=1.80, p_model=0.65, p_low=0.60, p_high=0.72,
            raw_sample_n=14, effective_sample_n=7.0,
        )
        self.assertTrue(any(b.startswith("FUGA_CORNERS_UNDER_COLA_DERECHA(n_gate=7.00<14")
                             for b in blocked["blocking_reasons"]), blocked["blocking_reasons"])
        passing = evaluate_collective_quant_policy(
            market_family="CORNERS", direction="UNDER", temporal_scope="FT",
            odd=1.80, p_model=0.65, p_low=0.60, p_high=0.72,
            raw_sample_n=14, effective_sample_n=14.0,
        )
        self.assertFalse(any(b.startswith("FUGA_CORNERS_UNDER_COLA_DERECHA")
                              for b in passing["blocking_reasons"]), passing["blocking_reasons"])

    def test_corner_over_blocks_on_low_effective_n(self) -> None:
        blocked = evaluate_collective_quant_policy(
            market_family="CORNERS", direction="OVER", temporal_scope="FT",
            odd=1.80, p_model=0.65, p_low=0.60, p_high=0.72,
            raw_sample_n=10, effective_sample_n=5.0,
        )
        self.assertTrue(any(b.startswith("MUESTRA_DETALLADA_CORTA_CORNERS(n_gate=5.00<10")
                             for b in blocked["blocking_reasons"]), blocked["blocking_reasons"])
        passing = evaluate_collective_quant_policy(
            market_family="CORNERS", direction="OVER", temporal_scope="FT",
            odd=1.80, p_model=0.65, p_low=0.60, p_high=0.72,
            raw_sample_n=10, effective_sample_n=10.0,
        )
        self.assertFalse(any(b.startswith("MUESTRA_DETALLADA_CORTA_CORNERS")
                              for b in passing["blocking_reasons"]), passing["blocking_reasons"])

    def test_1x2_blocks_on_low_effective_n(self) -> None:
        blocked = evaluate_collective_quant_policy(
            market_family="MATCH_RESULT_1X2", direction=None, temporal_scope="FT",
            odd=1.90, p_model=0.60, p_low=0.56, p_high=0.66,
            raw_sample_n=14, effective_sample_n=7.0,
        )
        self.assertTrue(any(b.startswith("FUGA_1X2_MERCADO_EFICIENTE_SIN_MARGEN_CONSERVADOR(n_gate=7.00")
                             for b in blocked["blocking_reasons"]), blocked["blocking_reasons"])
        passing = evaluate_collective_quant_policy(
            market_family="MATCH_RESULT_1X2", direction=None, temporal_scope="FT",
            odd=1.90, p_model=0.60, p_low=0.56, p_high=0.66,
            raw_sample_n=14, effective_sample_n=14.0,
        )
        self.assertFalse(any(b.startswith("FUGA_1X2_MERCADO_EFICIENTE_SIN_MARGEN_CONSERVADOR")
                              for b in passing["blocking_reasons"]), passing["blocking_reasons"])

    def test_secondary_family_card_shot_foul_blocks_on_low_effective_n(self) -> None:
        for fam in ("YELLOW_CARDS", "SHOTS", "ON_TARGET", "FOULS"):
            blocked = evaluate_collective_quant_policy(
                market_family=fam, direction="OVER", temporal_scope="FT",
                odd=1.80, p_model=0.65, p_low=0.60, p_high=0.72,
                raw_sample_n=14, effective_sample_n=6.0,
            )
            self.assertTrue(any(b.startswith("MUESTRA_DETALLADA_INSUFICIENTE_FAMILIA_SECUNDARIA(n_gate=6.00<12")
                                 for b in blocked["blocking_reasons"]), (fam, blocked["blocking_reasons"]))
            passing = evaluate_collective_quant_policy(
                market_family=fam, direction="OVER", temporal_scope="FT",
                odd=1.80, p_model=0.65, p_low=0.60, p_high=0.72,
                raw_sample_n=14, effective_sample_n=14.0,
            )
            self.assertFalse(any(b.startswith("MUESTRA_DETALLADA_INSUFICIENTE_FAMILIA_SECUNDARIA")
                                  for b in passing["blocking_reasons"]), (fam, passing["blocking_reasons"]))

    def test_partial_period_blocks_on_low_effective_n(self) -> None:
        blocked = evaluate_collective_quant_policy(
            market_family="GOALS_H1", direction="OVER", temporal_scope="H1",
            odd=1.80, p_model=0.65, p_low=0.60, p_high=0.72,
            raw_sample_n=14, effective_sample_n=7.0,
        )
        self.assertTrue(any(b.startswith("FUGA_PERIODO_PARCIAL_ALTA_VARIANZA(n_gate=7.00")
                             for b in blocked["blocking_reasons"]), blocked["blocking_reasons"])
        passing = evaluate_collective_quant_policy(
            market_family="GOALS_H1", direction="OVER", temporal_scope="H1",
            odd=1.80, p_model=0.65, p_low=0.60, p_high=0.72,
            raw_sample_n=14, effective_sample_n=14.0,
        )
        self.assertFalse(any(b.startswith("FUGA_PERIODO_PARCIAL_ALTA_VARIANZA")
                              for b in passing["blocking_reasons"]), passing["blocking_reasons"])


class TestPrefinalistAnchoringGuard(unittest.TestCase):
    """Hallazgo 9: la evidencia que redacta case_for no debe traer EV/p_model del motor."""

    def _option(self, **overrides):
        opt = {
            "selection_id": "s1", "market_family": "GOALS_FT", "market_header_literal": "Total de goles",
            "selection_literal": "Menos de 2,5", "odd": "1.85", "signals": [], "card_review": None,
            "accredited_p_model": 0.65,
            "model_evidence": {"p_model": 0.65, "ev_model": 0.12, "calibration_status": "CALIBRATED_OUT_OF_SAMPLE"},
            "quant_policy": {"p_model": 0.65, "ev_model": 0.12, "status": "BET_COLECTIVO_AUTORIZADO",
                             "bet_authorized": True},
        }
        opt.update(overrides)
        return opt

    def test_evidence_only_option_strips_quant_fields(self) -> None:
        stripped = hb._evidence_only_option(self._option())
        self.assertNotIn("accredited_p_model", stripped)
        self.assertNotIn("model_evidence", stripped)
        self.assertNotIn("quant_policy", stripped)
        self.assertEqual(stripped["selection_literal"], "Menos de 2,5")

    def test_evidence_only_packet_strips_every_fixture(self) -> None:
        packet = {"fixtures": [{"fixture_id": 1, "status": "REVISABLE",
                                 "priced_and_linked_options": [self._option()]}]}
        evidence = hb._evidence_only_packet(packet)
        dumped = json.dumps(evidence)
        self.assertNotIn("quant_policy", dumped)
        self.assertNotIn("ev_model", dumped)
        self.assertNotIn("0.65", dumped)

    def test_valuable_market_families_splits_by_p_model_presence(self) -> None:
        packet = {"fixtures": [
            {"fixture_id": 1, "status": "REVISABLE", "priced_and_linked_options": [
                self._option(market_family="GOALS_FT"),
                self._option(market_family="PLAYER_SHOTS", quant_policy={"p_model": None}),
            ]},
            {"fixture_id": 2, "status": "COBERTURA_LIMITADA", "priced_and_linked_options": [
                self._option(market_family="CORNERS"),
            ]},
        ]}
        valued, exploratory = hb._valuable_market_families(packet)
        self.assertEqual(valued, ["GOALS_FT"])
        self.assertEqual(exploratory, ["PLAYER_SHOTS"])


def _valid_block(**overrides):
    block = {"decision": "PICK", "selection_id": "s1", "stake_pct": 1.0,
             "veto_reasons": [], "ratifies_quant_decision": True}
    block.update(overrides)
    return block


class TestCierreDecisionSchema(unittest.TestCase):
    """Hallazgo 10: bloque de decisión parseable y validable al final de resultado_cierre_llm.md."""

    def test_extracts_last_json_fence_only(self) -> None:
        text = "```json\n{\"a\": 1}\n```\ntexto\n```json\n" + json.dumps(_valid_block()) + "\n```\n"
        self.assertEqual(cds.extract_decision_block(text), _valid_block())

    def test_no_fence_returns_none(self) -> None:
        self.assertIsNone(cds.extract_decision_block("## DECISIÓN\nNO BET.\n"))

    def test_malformed_json_returns_none(self) -> None:
        self.assertIsNone(cds.extract_decision_block("```json\n{not json\n```\n"))

    def test_valid_block_passes(self) -> None:
        valid, reason, normalized = cds.validate_decision_block(_valid_block(), offered_selection_ids={"s1"})
        self.assertTrue(valid)
        self.assertIsNone(reason)
        self.assertEqual(normalized["decision"], "PICK")

    def test_missing_keys_fail_closed(self) -> None:
        block = _valid_block()
        del block["stake_pct"]
        valid, reason, _ = cds.validate_decision_block(block)
        self.assertFalse(valid)
        self.assertIn("DECISION_BLOCK_MISSING_KEYS", reason)

    def test_invalid_decision_value_fails(self) -> None:
        valid, reason, _ = cds.validate_decision_block(_valid_block(decision="QUIZAS"))
        self.assertFalse(valid)
        self.assertIn("DECISION_BLOCK_INVALID_DECISION", reason)

    def test_fabricated_selection_id_fails_closed(self) -> None:
        valid, reason, _ = cds.validate_decision_block(_valid_block(), offered_selection_ids={"other"})
        self.assertFalse(valid)
        self.assertIn("DECISION_BLOCK_SELECTION_ID_NOT_IN_PACKET", reason)

    def test_global_no_bet_accepts_null_or_empty_selection_id(self) -> None:
        # Corrección de revisión: un NO_BET global (varios candidatos, ninguno elegido) no debe
        # rechazarse por no nombrar un selection_id concreto.
        for raw in (None, "", "   "):
            valid, reason, normalized = cds.validate_decision_block(
                _valid_block(decision="NO_BET", selection_id=raw, stake_pct=0.0)
            )
            self.assertTrue(valid, (raw, reason))
            self.assertIsNone(normalized["selection_id"])
        valid, _, normalized = cds.validate_decision_block(
            _valid_block(decision="SOLO_CANDIDATO_EXPLORATORIO", selection_id=None, stake_pct=0.0)
        )
        self.assertTrue(valid)
        self.assertIsNone(normalized["selection_id"])

    def test_pick_still_requires_a_real_selection_id(self) -> None:
        valid, reason, _ = cds.validate_decision_block(_valid_block(decision="PICK", selection_id=None))
        self.assertFalse(valid)
        self.assertEqual(reason, "DECISION_BLOCK_INVALID_SELECTION_ID")
        valid2, reason2, _ = cds.validate_decision_block(_valid_block(decision="PICK_TACTICO_PROP", selection_id=""))
        self.assertFalse(valid2)
        self.assertEqual(reason2, "DECISION_BLOCK_INVALID_SELECTION_ID")

    def test_nonzero_stake_for_no_bet_fails(self) -> None:
        valid, reason, _ = cds.validate_decision_block(_valid_block(decision="NO_BET", stake_pct=0.5))
        self.assertFalse(valid)
        self.assertIn("DECISION_BLOCK_NONZERO_STAKE_FOR(NO_BET)", reason)

    def test_zero_stake_no_bet_passes(self) -> None:
        valid, reason, _ = cds.validate_decision_block(_valid_block(decision="NO_BET", stake_pct=0.0))
        self.assertTrue(valid, reason)

    def test_stake_above_max_fails(self) -> None:
        valid, reason, _ = cds.validate_decision_block(_valid_block(stake_pct=3.0))
        self.assertFalse(valid)
        self.assertIn("DECISION_BLOCK_INVALID_STAKE_PCT", reason)

    def test_non_bool_ratifies_fails(self) -> None:
        valid, reason, _ = cds.validate_decision_block(_valid_block(ratifies_quant_decision="si"))
        self.assertFalse(valid)
        self.assertIn("DECISION_BLOCK_INVALID_RATIFIES_QUANT_DECISION", reason)

    def test_full_markdown_ok_and_invalid(self) -> None:
        ok_text = f"## DECISIÓN\nPICK.\n\n```json\n{json.dumps(_valid_block())}\n```\n"
        self.assertEqual(cds.validate_cierre_llm_markdown(ok_text)["status"], "OK")
        bad_text = "## DECISIÓN\nPICK sin bloque.\n"
        verdict = cds.validate_cierre_llm_markdown(bad_text)
        self.assertEqual(verdict["status"], "INVALIDO_FORMATO")
        self.assertEqual(verdict["reason"], "DECISION_BLOCK_NOT_FOUND_OR_NOT_JSON")


def _biased_option(market_family, direction, p_model_raw, p_market_fair):
    return {"market_family": market_family, "direction": direction,
            "quant_policy": {"p_model_raw": p_model_raw, "p_market_fair": p_market_fair}}


class TestDirectionalBiasMonitor(unittest.TestCase):
    """Hallazgo 4: chequeo automatizado del sesgo modelo-mercado hacia UNDER por lote,
    sobre TODAS las opciones con p_model (no solo las autorizadas)."""

    def test_pure_under_bias_detected_above_threshold(self) -> None:
        options = [
            _biased_option("GOALS_FT", "UNDER", 0.60, 0.55),
            _biased_option("GOALS_FT", "UNDER", 0.58, 0.50),
            _biased_option("GOALS_FT", "OVER", 0.42, 0.45),
        ]
        report = bm.compute_directional_bias(options)
        stats = report["GOALS_FT"]
        self.assertEqual(stats["n"], 3)
        self.assertGreater(stats["mean_model_minus_market_toward_under"], bm.MAX_ABS_MEAN_DIRECTIONAL_BIAS)
        self.assertTrue(stats["exceeds_threshold"])
        self.assertAlmostEqual(stats["pct_favors_under"], 1.0)

    def test_balanced_options_do_not_trigger(self) -> None:
        options = [
            _biased_option("GOALS_FT", "UNDER", 0.52, 0.50),
            _biased_option("GOALS_FT", "OVER", 0.49, 0.50),
        ]
        stats = bm.compute_directional_bias(options)["GOALS_FT"]
        self.assertFalse(stats["exceeds_threshold"])

    def test_options_without_quant_or_unmonitored_family_are_ignored(self) -> None:
        options = [
            {"market_family": "GOALS_FT", "direction": "UNDER", "quant_policy": {}},
            _biased_option("CORNERS", "UNDER", 0.60, 0.40),
        ]
        self.assertEqual(bm.compute_directional_bias(options), {})

    def test_check_batch_aggregates_across_fixtures_and_warns(self) -> None:
        packet = {"fixtures": [
            {"fixture_id": 1, "priced_and_linked_options": [
                _biased_option("GOALS_FT", "UNDER", 0.60, 0.50),
                _biased_option("GOALS_H1", "UNDER", 0.55, 0.50),
            ]},
            {"fixture_id": 2, "priced_and_linked_options": [
                _biased_option("GOALS_FT", "UNDER", 0.58, 0.50),
            ]},
        ]}
        result = bm.check_batch_for_directional_bias(packet)
        self.assertEqual(result["by_family"]["GOALS_FT"]["n"], 2)
        self.assertEqual(len(result["warnings"]), 2)
        self.assertTrue(any("GOALS_FT" in w for w in result["warnings"]))
        self.assertTrue(any("GOALS_H1" in w for w in result["warnings"]))


class _Steps:
    @staticmethod
    def _sha256_file(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    @staticmethod
    def _read_json(path):
        return json.loads(Path(path).read_text(encoding="utf-8"))


def _packet(tmp, *, catalog_sha=None, tamper=False):
    txt = Path(tmp) / "cuotas.txt"
    txt.write_text("Total de goles\nMenos de 4,5 2.15\n", encoding="utf-8")
    sha = hashlib.sha256(txt.read_bytes()).hexdigest()
    cat = Path(tmp) / "catalogo.json"
    cat.write_text(json.dumps({
        "fixture_id": 1, "event_id": "77", "source_txt_sha256": catalog_sha or sha,
        "total_selections": 2, "counts_by_commercial_coverage": {"OFFERED_AND_MODELED": 2},
        "counts_by_family": {"GOALS_FT": 2}, "entries": [],
    }), encoding="utf-8")
    if tamper:
        txt.write_text("alterado", encoding="utf-8")
    option = {"selection_id": "s1", "market_header_literal": "Total de goles", "selection_literal": "Menos de 4,5",
              "settlement_status": "VERIFIED_STANDARD", "odd": "2.15", "canonical_key": "under_4_5_goals",
              "quant_policy": {"status": "BET_COLECTIVO_AUTORIZADO"}, "accredited_p_model": 0.71,
              "signals": [{"metric": "goals", "side": "home", "relation": "INDIRECT_TEAM_TO_MATCH_TOTAL",
                           "production": {"mean": 1.375, "n": 8}, "concession": {"mean": 1.5, "n": 12}}]}
    fixture = {"fixture_id": 1, "bwin_event_id": "77", "home": "A", "away": "B", "catalog": str(cat),
               "snapshot": {"path": str(txt), "sha256": sha, "manifest_hash_verified": True,
                            "captured_at_utc": "2026-12-01T21:18:02+00:00"},
               "priced_and_linked_options": [option]}
    item = {"fixture_id": 1, "selection_id": "s1", "role": "prefinalist", "case_for": "x",
            "lineup_condition": "y", "requires_confirmed_xi": True}
    return fixture, [(item, fixture, option)]


class TestClosingBriefInitialPacketFallback(unittest.TestCase):
    def _brief(self, fixture, previous, target=None):
        row = {"fixture_id": 1, "bwin_event_id": "77", "home": "A", "away": "B",
               "status": "CIERRE_OPERATIVO", "reason": "MODEL_LEAD_BELOW_30", **hb._target_context(target)}
        return build_closing_brief(fixture_row=row, packet_fixture=fixture, catalog_doc=None, research_audit=None,
                                   **hb._initial_packet_brief_inputs(_Steps, previous))

    def test_early_return_brief_uses_initial_snapshot_catalog_and_ids(self) -> None:
        with TemporaryDirectory() as tmp:
            fixture, previous = _packet(tmp)
            brief = self._brief(fixture, previous, {"home_id": 10, "away_id": 20, "country": "Bolivia",
                                                     "league": "Primera División", "league_id": 344})
        snap = brief["integrity"]["snapshot_verified"]
        self.assertEqual(snap["source"], "INITIAL_PACKET_FALLBACK")
        self.assertEqual(snap["sha256"], fixture["snapshot"]["sha256"])
        self.assertTrue(snap["file_hash_verified_at_refresh"])
        self.assertEqual(brief["catalog_inventory"]["source"], "INITIAL_PACKET_FALLBACK")
        self.assertEqual(brief["catalog_inventory"]["total_selections"], 2)
        self.assertEqual((brief["integrity"]["home_id"], brief["integrity"]["away_id"]), (10, 20))
        self.assertEqual(brief["integrity"]["country"], "Bolivia")
        self.assertEqual(brief["prefinalist_dossier_source"], "INITIAL_PACKET_FALLBACK")
        dossier = json.dumps(brief["prefinalist_independent_dossier"])
        self.assertIn("NOT_REFRESHED_INITIAL_PACKET", dossier)
        self.assertNotIn("BET_COLECTIVO_AUTORIZADO", dossier)
        self.assertNotIn("accredited_p_model", dossier)

    def test_tampered_snapshot_fails_closed_for_catalog(self) -> None:
        with TemporaryDirectory() as tmp:
            fixture, previous = _packet(tmp, tamper=True)
            brief = self._brief(fixture, previous)
        self.assertFalse(brief["integrity"]["snapshot_verified"]["file_hash_verified_at_refresh"])
        self.assertIsNone(brief["catalog_inventory"]["source"])
        self.assertIsNone(brief["catalog_inventory"]["total_selections"])

    def test_catalog_from_other_snapshot_is_rejected(self) -> None:
        with TemporaryDirectory() as tmp:
            fixture, previous = _packet(tmp, catalog_sha="0" * 64)
            brief = self._brief(fixture, previous)
        self.assertIsNone(brief["catalog_inventory"]["source"])

    def test_refresh_snapshot_takes_precedence(self) -> None:
        with TemporaryDirectory() as tmp:
            fixture, previous = _packet(tmp)
            row = {"fixture_id": 1, "snapshot": {"path": "/x/final.txt", "sha256": "f" * 64}}
            brief = build_closing_brief(fixture_row=row, packet_fixture=fixture, catalog_doc={"total_selections": 9},
                                        research_audit=None, **hb._initial_packet_brief_inputs(_Steps, previous))
        self.assertEqual(brief["integrity"]["snapshot_verified"]["source"], "REFRESH")
        self.assertEqual(brief["catalog_inventory"]["total_selections"], 9)

    def test_missing_target_keeps_ids_none(self) -> None:
        self.assertEqual(hb._target_context(None),
                         {"home_id": None, "away_id": None, "country": None, "league": None, "league_id": None})

    def test_team_signals_read_packet_schema_without_placeholders(self) -> None:
        with TemporaryDirectory() as tmp:
            fixture, _ = _packet(tmp)
        fixture["priced_and_linked_options"].append({"signals": [{"metric": "goals"}]})
        signals = _extract_unique_team_signals(fixture)
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0]["team_side"], "home")
        self.assertEqual(signals[0]["own"]["n"], 8)
        self.assertEqual(signals[0]["opponent_conceded"]["mean"], 1.5)


def _artifact(root, *, family="GOALS_FT", ctype="DOMESTIC_LEAGUE", generated="2026-11-30T00:00:00+00:00",
              aggregate=None, by_league=None, name="goals_ft_domestic.json", **overrides):
    code = Path(root) / "code.py"
    code.write_text("x = 1\n", encoding="utf-8")
    corpus = Path(root) / "corpus.csv"
    corpus.write_text("a,b\n", encoding="utf-8")
    metrics = {"oos_n": 600, "ece": 0.06, "brier": 0.20, "baseline_brier": 0.22,
               "log_loss": 0.60, "baseline_log_loss": 0.63, "brier_improvement_ci95_low": 0.004}
    doc = {
        "schema_version": ca.ARTIFACT_SCHEMA_VERSION, "family": family, "competition_type": ctype,
        "model_version": "test", "generated_utc": generated, "generator_command": "test",
        "code_hashes": {"code.py": hashlib.sha256(code.read_bytes()).hexdigest()},
        "corpus_sources": [{"path": "corpus.csv", "sha256": hashlib.sha256(corpus.read_bytes()).hexdigest()}],
        "oos_window": {"start_utc": "2026-01-01T00:00:00+00:00", "end_utc": "2026-11-01T00:00:00+00:00"},
        "leakage_violations": 0,
        "aggregate": aggregate or metrics,
        "by_league": by_league if by_league is not None else {},
    }
    doc.update(overrides)
    art_dir = Path(root) / "calibration"
    art_dir.mkdir(exist_ok=True)
    (art_dir / name).write_text(json.dumps(doc), encoding="utf-8")
    return art_dir


_NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)
_STRONG_LEAGUE = {"oos_n": 250, "ece": 0.03, "brier": 0.19, "baseline_brier": 0.22, "log_loss": 0.58,
                  "baseline_log_loss": 0.63, "brier_improvement_ci95_low": 0.01}

_MARKET_EDGE = {"n_fixtures": 60, "n_pairs": 200, "brier_market": 0.170, "brier_model_raw": 0.165,
                "brier_model_eff": 0.165, "gain_raw": 0.005, "gain_eff": 0.005,
                "gain_raw_ci95": [0.001, 0.009], "gain_eff_ci95": [0.001, 0.009]}


class TestCalibrationAccreditationLevels(unittest.TestCase):
    def _assess(self, root, art_dir, league_id=140, ctype="DOMESTIC_LEAGUE", cross=False):
        return ca.assess_accreditations(league_id=league_id, competition_type=ctype, now_utc=_NOW,
                                        cross_league=cross, artifact_dir=art_dir, repo_root=Path(root))

    def test_no_artifact_is_not_accredited(self) -> None:
        with TemporaryDirectory() as tmp:
            res = self._assess(tmp, Path(tmp) / "missing")
        self.assertEqual(res, {})
        self.assertEqual(ca.lookup(res, "GOALS_FT")["level"], ca.LEVEL_NONE)
        self.assertEqual(ca.accredited_families(res), frozenset())

    def test_league_evidence_gives_accredited(self) -> None:
        # P5 (2026-12-06): ACREDITADA exige además batir al precio de Bwin con IC 95 % > 0.
        with TemporaryDirectory() as tmp:
            art = _artifact(tmp, by_league={"140": _STRONG_LEAGUE}, market_comparison=_MARKET_EDGE)
            res = self._assess(tmp, art)
        self.assertEqual(res["GOALS_FT"]["level"], ca.LEVEL_ACCREDITED)
        self.assertEqual(res["GOALS_FT"]["calibration_status"], "CALIBRATED_OUT_OF_SAMPLE")
        self.assertEqual(len(res["GOALS_FT"]["artifact_sha256"]), 64)
        self.assertEqual(ca.accredited_families(res), frozenset({"GOALS_FT"}))

    def test_league_evidence_without_market_edge_is_limited(self) -> None:
        with TemporaryDirectory() as tmp:
            art = _artifact(tmp, by_league={"140": _STRONG_LEAGUE})
            res = self._assess(tmp, art)
        self.assertEqual(res["GOALS_FT"]["level"], ca.LEVEL_LIMITED)
        self.assertIn("VENTAJA_VS_MERCADO_NO_PROBADA", res["GOALS_FT"]["reason"])

    def test_uncovered_league_is_limited(self) -> None:
        # Caso Bolivia (liga 344): agregado aceptable pero liga sin evidencia propia.
        with TemporaryDirectory() as tmp:
            art = _artifact(tmp, by_league={"140": _STRONG_LEAGUE})
            res = self._assess(tmp, art, league_id=344)
        self.assertEqual(res["GOALS_FT"]["level"], ca.LEVEL_LIMITED)
        self.assertEqual(res["GOALS_FT"]["reason"], "LEAGUE_NOT_COVERED")
        self.assertEqual(res["GOALS_FT"]["calibration_status"],
                         "OUT_OF_SAMPLE_EVALUATED_LIMITED_SAMPLE_NOT_DECLARED_CALIBRATED")

    def test_short_league_sample_is_limited(self) -> None:
        with TemporaryDirectory() as tmp:
            art = _artifact(tmp, by_league={"140": {**_STRONG_LEAGUE, "oos_n": 199}})
            res = self._assess(tmp, art)
        self.assertEqual(res["GOALS_FT"]["level"], ca.LEVEL_LIMITED)
        self.assertEqual(res["GOALS_FT"]["reason"], "LEAGUE_EVIDENCE_INSUFFICIENT")

    def test_weak_aggregate_is_not_accredited(self) -> None:
        with TemporaryDirectory() as tmp:
            art = _artifact(tmp, aggregate={"oos_n": 499, "ece": 0.06, "brier": 0.20, "baseline_brier": 0.22,
                                            "log_loss": 0.6, "baseline_log_loss": 0.63})
            res = self._assess(tmp, art, league_id=344)
        self.assertEqual(res["GOALS_FT"]["level"], ca.LEVEL_NONE)

    def test_integrity_failures_fail_closed(self) -> None:
        cases = {
            "stale": dict(generated="2026-08-01T00:00:00+00:00"),
            "future": dict(generated="2026-12-05T00:00:00+00:00"),
            "leak": dict(leakage_violations=1),
            "code": dict(code_hashes={"code.py": "0" * 64}),
            "corpus": dict(corpus_sources=[{"path": "nope.csv", "sha256": "0" * 64}]),
            "schema": dict(schema_version="0.1"),
        }
        for label, kwargs in cases.items():
            with TemporaryDirectory() as tmp:
                art = _artifact(tmp, by_league={"140": _STRONG_LEAGUE}, **kwargs)
                res = self._assess(tmp, art)
            self.assertEqual(res["GOALS_FT"]["level"], ca.LEVEL_NONE, label)

    def test_cross_league_unknown_type_and_ambiguity_fail_closed(self) -> None:
        with TemporaryDirectory() as tmp:
            art = _artifact(tmp, by_league={"140": _STRONG_LEAGUE})
            self.assertEqual(self._assess(tmp, art, cross=True)["GOALS_FT"]["reason"], "CROSS_LEAGUE_NOT_COVERED")
            _artifact(tmp, by_league={"140": _STRONG_LEAGUE}, name="dup.json")
            self.assertEqual(self._assess(tmp, art)["GOALS_FT"]["reason"], "AMBIGUOUS_ARTIFACTS")
            _artifact(tmp, ctype="UNKNOWN", name="unknown.json")
            self.assertEqual(self._assess(tmp, art, ctype="UNKNOWN")["GOALS_FT"]["reason"], "COMPETITION_TYPE_UNKNOWN")

    def test_catalog_aliases_resolve(self) -> None:
        res = {"MATCH_RESULT_1X2": {"level": ca.LEVEL_LIMITED}}
        self.assertEqual(ca.lookup(res, "1X2")["level"], ca.LEVEL_LIMITED)

    def test_goals_ft_domestic_league_artifact_is_limited_not_accredited(self) -> None:
        # Corrección del hallazgo 4 (ronda de revisión): tools/generate_calibration_artifact.py
        # generó config/calibration/goals_ft_domestic_league.json a partir del backtest ya
        # comprometido (audit/iteracion_2_1a/BASELINE_REPRODUCIBLE.json). Sin columna de liga en
        # el CSV de origen, GOALS_FT queda en LIMITADA (nunca ACREDITADA) para cualquier liga.
        path = ca.ACCREDITATION_DIR / "goals_ft_domestic_league.json"
        self.assertTrue(path.is_file(), "ejecuta tools/generate_calibration_artifact.py")
        res = ca.assess_accreditations(league_id=140, competition_type="DOMESTIC_LEAGUE",
                                       now_utc=datetime.now(timezone.utc))
        # El backtest por sí solo da LIMITADA; desde P5 (2026-12-06) el contraste con el mercado
        # del propio artefacto puede bajarla a NO_ACREDITADA si el modelo no bate a la cuota.
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(ca._level_from_metrics(doc, 140)[:2], (ca.LEVEL_LIMITED, "LEAGUE_NOT_COVERED"))
        from bet_engine.markets.market_benchmark import verdict
        if verdict(doc.get("market_comparison"))[0] == "SIN_VENTAJA":
            self.assertEqual(res["GOALS_FT"]["level"], ca.LEVEL_NONE)
            self.assertTrue(res["GOALS_FT"]["reason"].startswith("SIN_VENTAJA_VS_MERCADO"))
        else:
            self.assertEqual(res["GOALS_FT"]["level"], ca.LEVEL_LIMITED)
            self.assertEqual(res["GOALS_FT"]["reason"], "LEAGUE_NOT_COVERED")
        self.assertEqual(ca.accredited_families(res), frozenset())


class TestCollectivePolicyCalibrationLevels(unittest.TestCase):
    def test_not_accredited_is_exploratory_only(self) -> None:
        res = _goals_ft(calibration=None)
        self.assertFalse(res["bet_authorized"])
        self.assertEqual(res["status"], "SOLO_EXPLORATORIO_CALIBRACION_NO_ACREDITADA")
        self.assertEqual(res["calibration_level"], ca.LEVEL_NONE)
        self.assertEqual(res["raw_kelly_stake_pct"], 0.0)

    def test_limited_shrinks_harder_and_caps_stake(self) -> None:
        kw = dict(odd=2.10, p_model=0.62, p_low=0.55, p_high=0.70, raw_sample_n=20, effective_sample_n=20,
                  devig_info={"p_market_fair": 0.52, "overround": 0.04})
        full = _goals_ft(**kw)
        lim = _goals_ft(calibration=LIMITED, **kw)
        self.assertTrue(full["bet_authorized"])
        self.assertAlmostEqual(lim["p_model"], 0.57, places=4)
        self.assertLess(lim["p_model"], full["p_model"])
        self.assertEqual(lim["calibration_level"], ca.LEVEL_LIMITED)
        self.assertLessEqual(lim["raw_kelly_stake_pct"], ca.LIMITED_MAX_STAKE_PCT)
        self.assertGreater(full["raw_kelly_stake_pct"], ca.LIMITED_MAX_STAKE_PCT)

    def test_limited_blocks_lower_divergence(self) -> None:
        kw = dict(odd=2.10, p_model=0.67, p_low=0.58, p_high=0.75, raw_sample_n=20, effective_sample_n=20,
                  devig_info={"p_market_fair": 0.52, "overround": 0.04})
        self.assertNotEqual(_goals_ft(**kw)["status"], "REVISION_DIVERGENCIA_EXTREMA")
        self.assertEqual(_goals_ft(calibration=LIMITED, **kw)["status"], "REVISION_DIVERGENCIA_EXTREMA")


class _ClockSteps(_Steps):
    @staticmethod
    def _now_utc(value=None):
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else _NOW

    @staticmethod
    def _atomic_json(path, doc):
        Path(path).write_text(json.dumps(doc), encoding="utf-8")


_KO = datetime(2026, 12, 1, 23, 30, tzinfo=timezone.utc)


def _api(fid, date, status="NS"):
    return {"get": "fixtures", "parameters": {"id": str(fid)}, "errors": [],
            "response": [{"fixture": {"id": fid, "date": date, "status": {"short": status}}}]}


class TestFixtureScheduleRefresh(unittest.TestCase):
    def _run(self, payload=None, *, confirm=True, bwin=None, error=None, now=_KO - timedelta(minutes=14.5)):
        with TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            if bwin:
                bdir = run / "prospective_trial/bwin"
                bdir.mkdir(parents=True)
                (bdir / "bwin_discovery.json").write_text(json.dumps({"matches": [{
                    "fixture_id": 1645560, "bwin_event_id": "7920377",
                    "inspection": {"event_start_machine_readable": bwin[0], "observed_at_utc": bwin[1]}}]}))
            target = {"fixture_id": 1645560, "bwin_event_id": "7920377", "kickoff_utc": _KO.isoformat(),
                      "kickoff_madrid": "2026-12-02T00:30:00+01:00", "temporal_eligible": True}
            args = argparse.Namespace(confirm_external=confirm)
            kw = {"side_effect": error} if error else {"return_value": payload}
            with patch.object(hb, "_fetch_fixture", **kw) as fetch:
                check = hb._verify_fixture_schedule(_ClockSteps, args, run, Path(tmp), target, now)
            calls = fetch.call_count
        return check, target, calls

    def test_one_call_and_confirmed_kickoff(self) -> None:
        check, target, calls = self._run(_api(1645560, "2026-12-01T23:30:00+00:00"))
        self.assertEqual(calls, 1)
        self.assertEqual(check["status"], "VERIFIED")
        self.assertNotIn("kickoff_effective_utc", target)
        self.assertEqual(len(check["raw_sha256"]), 64)

    def test_advanced_kickoff_only_shrinks_margin(self) -> None:
        check, target, _ = self._run(_api(1645560, "2026-12-01T23:10:00+00:00"))
        self.assertEqual(check["reason"], "KICKOFF_ADVANCED")
        self.assertEqual(target["kickoff_effective_utc"], "2026-12-01T23:10:00+00:00")
        self.assertLess(hb._lead(_ClockSteps, target, _NOW), (_KO - _NOW).total_seconds() / 60)

    def test_delay_without_bwin_keeps_old_kickoff_and_closes_gate(self) -> None:
        # Caso real 1645560: retraso de 1 h solo afirmado por Gemini.
        check, target, _ = self._run(_api(1645560, "2026-12-02T00:30:00+00:00"))
        self.assertEqual((check["status"], check["reason"]), ("UNVERIFIED", "KICKOFF_DELAY_UNCORROBORATED"))
        self.assertNotIn("kickoff_effective_utc", target)

    def test_delay_corroborated_by_recent_bwin_observation(self) -> None:
        now = _KO - timedelta(minutes=14.5)
        check, target, _ = self._run(_api(1645560, "2026-12-02T00:30:00+00:00"), now=now,
                                     bwin=("2026-12-02T01:30:00+01:00", (now - timedelta(minutes=10)).isoformat()))
        self.assertEqual(check["reason"], "KICKOFF_DELAY_CORROBORATED_BWIN")
        self.assertTrue(check["kickoff_delay_accepted"])
        self.assertEqual(target["kickoff_effective_utc"], "2026-12-02T00:30:00+00:00")

    def test_delay_with_stale_or_disagreeing_bwin_fails_closed(self) -> None:
        now = _KO - timedelta(minutes=14.5)
        stale = (now - timedelta(minutes=hb.BWIN_START_OBSERVATION_MAX_AGE_MINUTES + 1)).isoformat()
        for bwin in (("2026-12-02T01:30:00+01:00", stale), ("2026-12-02T00:30:00+01:00", now.isoformat())):
            check, target, _ = self._run(_api(1645560, "2026-12-02T00:30:00+00:00"), now=now, bwin=bwin)
            self.assertEqual(check["reason"], "KICKOFF_DELAY_UNCORROBORATED", bwin)
            self.assertNotIn("kickoff_effective_utc", target)

    def test_postponed_blocks_temporally(self) -> None:
        check, target, _ = self._run(_api(1645560, "2026-12-08T23:30:00+00:00", status="PST"))
        self.assertEqual(check["status"], "BLOCKED")
        self.assertFalse(target["temporal_eligible"])
        self.assertEqual(target["temporal_reason"], "FIXTURE_STATUS_PST")

    def test_tbd_api_error_invalid_and_offline_fail_closed(self) -> None:
        self.assertEqual(self._run(_api(1645560, "2026-12-01T23:30:00+00:00", status="TBD"))[0]["reason"],
                         "FIXTURE_KICKOFF_TBD")
        self.assertTrue(self._run(error=RuntimeError("timeout"))[0]["reason"].startswith("FIXTURE_STATUS_API_FAILED"))
        self.assertEqual(self._run(_api(999, "2026-12-01T23:30:00+00:00"))[0]["reason"],
                         "FIXTURE_STATUS_API_RESPONSE_INVALID")
        check, _, calls = self._run(confirm=False)
        self.assertEqual((check["status"], check["reason"], calls), ("UNVERIFIED", "FIXTURE_STATUS_NOT_REFRESHED", 0))


class TestFinancialGateRequiresVerifiedSchedule(unittest.TestCase):
    def _boleta(self, schedule):
        import prematch_steps as steps

        evidence = {"player_id": 77, "side": "home", "metric": "total_shots", "threshold_at_least": 3,
                    "n_valid": 8, "valid_minutes": 680, "hits": 7,
                    "sample": [{"minutes": 85, "position": "F", "role": "STARTER", "value": 4} for _ in range(8)]}
        comp = {"selection_id": "p1", "market_header_literal": "Tiros", "selection_literal": "3+",
                "player_evidence": evidence, "player_lineup_context": {"role": "TITULAR"},
                "price": {"status": "COMPARABLE", "odd_after": "1.70", "settlement_after": "VERIFIED_STANDARD"}}
        row = {"fixture_id": 1, "home": "A", "away": "B", "status": "LISTO_REVISION_FINAL",
               "effective_lineup_mode": "xi-confirmado", "price_status": "RECENT_PREMATCH_SNAPSHOT",
               "lineup": {"confirmed_complete_22": True}, "comparisons": [comp]}
        target = {"fixture_id": 1, "kickoff_utc": "2026-12-02T01:00:00+00:00", "league": "Liga", "country": "X"}
        if schedule:
            target["fixture_schedule_check"] = schedule
        by_fixture = {1: [(comp, {}, {"selection_id": "p1", "market_family": "PLAYER_SHOTS"})]}
        with TemporaryDirectory() as tmp, patch.object(steps, "_now_utc", side_effect=_ClockSteps._now_utc):
            _, _, doc = hb._finalize_quant_tickets_and_boleta(
                steps, Path(tmp), _NOW, [row], {1: target}, by_fixture, _NOW, bankroll=1000.0, currency="EUR")
        return doc, comp["quant_decision"]

    @patch.object(_sp, "PROPS_EXPLORATORY_ONLY", False)
    def test_verified_schedule_allows_starter_prop(self) -> None:
        doc, qd = self._boleta({"status": "VERIFIED", "reason": "KICKOFF_CONFIRMED"})
        self.assertTrue(qd["bet_authorized"])
        self.assertEqual(doc["total_authorized_bets"], 1)

    @patch.object(_sp, "PROPS_EXPLORATORY_ONLY", False)
    def test_unverified_or_missing_schedule_closes_gate(self) -> None:
        for schedule in ({"status": "UNVERIFIED", "reason": "KICKOFF_DELAY_UNCORROBORATED"}, None):
            doc, qd = self._boleta(schedule)
            self.assertFalse(qd["bet_authorized"], schedule)
            self.assertIn("BLOQUEO_OPERATIVO_CIERRE(FIXTURE_SCHEDULE:", qd["status"])
            self.assertEqual(doc["total_authorized_bets"], 0)


_REAL_PACKET = Path(
    "outputs/discovery/2026-12-01_1400_0300_fase1_20261130T233042623989Z/hour_batches/2026-12-01_2300/"
    "packets/85bfa45fb2a448968e251564c184192f"
)


@unittest.skipUnless(_REAL_PACKET.is_dir(), "paquete real 1645560 no disponible (outputs/ no versionado)")
class TestRealCase1645560BriefAcceptance(unittest.TestCase):
    def test_regenerated_brief_has_snapshot_inventory_and_ids(self) -> None:
        import prematch_steps as steps

        refresh_dir = _REAL_PACKET / "refresh/2026-12-02_00-15-30_auto/1645560"
        lote = json.loads((_REAL_PACKET / "lote.json").read_text(encoding="utf-8"))
        run = Path(lote["eval_dir"])
        _, major = steps._load_major_doc(run)
        rows = steps._bwin_reconcile_records(
            run, major, datetime(2026, 12, 2, 0, 15, tzinfo=timezone.utc), min_lead_minutes=0)["all"]
        target = next(r for r in rows if r["fixture_id"] == 1645560)
        fixture = next(f for f in lote["fixtures"] if f["fixture_id"] == 1645560)
        options = {o["selection_id"]: o for o in fixture["priced_and_linked_options"]}
        candidates = json.loads((_REAL_PACKET / "prefinalistas.json").read_text(encoding="utf-8"))["candidates"]
        previous = [(c, fixture, options[c["selection_id"]]) for c in candidates if c["fixture_id"] == 1645560]
        record = {**json.loads((refresh_dir / "estado.json").read_text(encoding="utf-8")), **hb._target_context(target)}
        brief = build_closing_brief(fixture_row=record, packet_fixture=fixture, catalog_doc=None, research_audit=None,
                                    **hb._initial_packet_brief_inputs(steps, previous))
        integ = brief["integrity"]
        self.assertEqual(integ["snapshot_verified"]["sha256"],
                         "c741e7cb07dff557dba89a00af2115a716b4fe03f878abea094d4c0585433b97")
        self.assertTrue(integ["snapshot_verified"]["path"].endswith("cuotas_bwin_7920377_20261201T211745076554Z_f1724229.txt"))
        self.assertTrue(integ["snapshot_verified"]["file_hash_verified_at_refresh"])
        self.assertEqual(brief["catalog_inventory"]["total_selections"], 266)
        self.assertEqual(brief["catalog_inventory"]["counts_by_commercial_coverage"],
                         {"OFFERED_AND_MODELED": 110, "OFFERED_NOT_MODELED": 124, "MAPPING_UNRESOLVED": 32})
        self.assertEqual((integ["home_id"], integ["away_id"], integ["country"]), (3708, 17762, "Bolivia"))
        self.assertEqual(len(brief["prefinalist_independent_dossier"]), 1)
        self.assertTrue(all(s["team_side"] in {"home", "away"}
                            for s in brief["tactical_context"]["team_signals_descriptive"]))


if __name__ == "__main__":
    unittest.main()
