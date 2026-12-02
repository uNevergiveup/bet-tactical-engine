"""Regresiones de la auditoría hour_batches 2026-12-02 (hallazgos P0/P1)."""

from __future__ import annotations

import hashlib
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import prematch_hour_batch as hb
from bet_engine.context.closing_brief import _extract_unique_team_signals, build_closing_brief
from bet_engine.markets.staking_and_policy import (
    MAX_MODEL_MARKET_DIVERGENCE,
    evaluate_collective_quant_policy,
)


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
    )
    kwargs.update(overrides)
    return evaluate_collective_quant_policy(**kwargs)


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
