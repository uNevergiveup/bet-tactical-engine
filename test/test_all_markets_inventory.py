"""Todos los mercados: sin descarte silencioso e inventario por familia (Paso 1B de
docs/PLAN_FLUJO_ANTICIPADO.md). Explorar no autoriza stake: lo sin modelo queda en
`unmodeled_options` con `SIN_MODELO`, `bet_authorized=False` y tier 'C' en el ledger.
"""

from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _extra in (_ROOT, _ROOT / "tools"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

import prematch_hour_batch as batch  # noqa: E402
from bet_engine.ledger import store  # noqa: E402
from bet_engine.ledger.sync import ingest_lote_observations  # noqa: E402
from market_family_inventory import UNCLASSIFIED, inventory_packet  # noqa: E402


def _entry(sid, family, *, odd="2.10", scope="MATCH", temporal="FT", key=None):
    return {"selection_id": sid, "market_family": family, "canonical_key": key,
            "market_header_literal": f"Mercado {sid}", "selection_literal": f"Sel {sid}",
            "direction": None, "line": None, "odd": odd, "temporal_scope": temporal,
            "target_scope": scope, "target_entity": None, "settlement_status": "SETTLEMENT_UNVERIFIED",
            "captured_at_utc": "2026-12-04T10:00:00+00:00"}


def _priced(sid, family="GOALS_FT", *, authorized=False, key="over_2_5_goals"):
    return {**_entry(sid, family, key=key),
            "quant_policy": {"bet_authorized": authorized, "p_model_raw": 0.55, "p_model": 0.54,
                             "p_market_fair": 0.5, "blocking_reasons": [] if authorized else ["EV_CENTRAL_INSUFICIENTE(x)"],
                             "evaluation_lane": "QUANT_CALIBRATED"}}


class UnmodeledOptionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.offers = [
            _entry("g1", "GOALS_FT", key="over_2_5_goals"),
            _entry("u1", "UNMAPPED_COMMERCIAL_MARKET"),
            _entry("x1", "FAMILIA_NUEVA_DESCONOCIDA"),
            _entry("h2", "GOALS_H2", temporal="H2"),
            _entry("p1", "PLAYER_SCORER", scope="PLAYER"),
        ]
        self.options = [_priced("g1")]

    def test_familia_desconocida_llega_sin_modelo_y_no_se_pierde(self) -> None:
        rows = {r["selection_id"]: r for r in batch._unmodeled_options(self.offers, self.options)}
        self.assertEqual(set(rows), {"u1", "x1", "h2", "p1"})
        for row in rows.values():
            self.assertEqual(row["quant_policy"]["status"], batch.UNMODELED_STATUS)
            self.assertFalse(row["quant_policy"]["bet_authorized"])
        self.assertEqual(rows["u1"]["quant_policy"]["blocking_reasons"], ["MERCADO_SIN_CLASIFICAR"])
        self.assertEqual(rows["x1"]["quant_policy"]["blocking_reasons"], ["FAMILIA_SIN_MODELO(FAMILIA_NUEVA_DESCONOCIDA)"])
        self.assertEqual(rows["h2"]["quant_policy"]["blocking_reasons"], ["PERIODO_SIN_MODELO(H2)"])
        self.assertEqual(rows["p1"]["quant_policy"]["blocking_reasons"], ["PROP_NO_ENLAZADO_A_HISTORIAL"])

    def test_no_toca_las_opciones_priceadas(self) -> None:
        before = copy.deepcopy(self.options)
        batch._unmodeled_options(self.offers, self.options)
        self.assertEqual(self.options, before)

    def test_evidencia_solo_lleva_el_recuento(self) -> None:
        packet = {"fixtures": [{"fixture_id": 1, "priced_and_linked_options": self.options,
                                "unmodeled_options": batch._unmodeled_options(self.offers, self.options)}]}
        evidence = batch._evidence_only_packet(packet)
        row = evidence["fixtures"][0]
        self.assertNotIn("unmodeled_options", row)
        self.assertEqual(row["unmodeled_options_count"], 4)
        self.assertIn("unmodeled_options", packet["fixtures"][0])

    def test_ledger_registra_sin_modelo_como_tier_c_idempotente(self) -> None:
        packet = {"packet_id": "p" * 32, "fixtures": [{
            "fixture_id": 7, "bwin_event_id": "E7", "kickoff_utc": "2026-12-05T19:00:00Z",
            "priced_and_linked_options": self.options,
            "unmodeled_options": batch._unmodeled_options(self.offers, self.options)}]}
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "l.sqlite"
            first = ingest_lote_observations(packet, db)
            second = ingest_lote_observations(packet, db)
            rows = {r["selection_id"]: r for r in store.fetch_rows(db)}
        self.assertEqual(first["inserted"], 5)
        self.assertEqual(second["inserted"], 0)
        self.assertEqual(rows["x1"]["tier"], "C")
        self.assertEqual(rows["x1"]["bet_authorized"], 0)
        self.assertEqual(rows["x1"]["evaluation_lane"], "SIN_MODELO")
        self.assertAlmostEqual(rows["x1"]["odd_open"], 2.10)


class FamilyInventoryTests(unittest.TestCase):
    def test_cuenta_cada_familia_y_lo_fuera_de_lote(self) -> None:
        offers = [_entry("g1", "GOALS_FT", key="over_2_5_goals"), _entry("g2", "GOALS_FT", key="under_2_5_goals"),
                  _entry("u1", "UNMAPPED_COMMERCIAL_MARKET"), _entry("u2", ""),
                  _entry("e1", "EXACT_SCORE"), _entry("n1", "GOALS_FT", odd=None)]
        priced = [_priced("g1", authorized=True), _priced("g2")]
        packet = {"packet_id": "p", "fixtures": [{
            "fixture_id": 1, "priced_and_linked_options": priced,
            "unmodeled_options": batch._unmodeled_options(offers[2:4], priced)}]}
        report = inventory_packet(packet, {1: {"entries": offers}})
        fams = {row["family"]: row for row in report["families"]}
        goals = fams["GOALS_FT"]
        self.assertEqual((goals["capturadas"], goals["con_cuota"], goals["en_lote"]), (3, 2, 2))
        self.assertEqual((goals["autorizadas"], goals["bloqueadas"], goals["con_devig"]), (1, 1, 2))
        self.assertEqual(goals["liquidables"], 2)
        self.assertEqual(goals["top_blocking_reasons"], [("EV_CENTRAL_INSUFICIENTE", 1)])
        self.assertEqual((fams[UNCLASSIFIED]["capturadas"], fams[UNCLASSIFIED]["sin_modelo"]), (2, 2))
        self.assertEqual(fams[UNCLASSIFIED]["fuera_de_lote"], 0)
        self.assertEqual(fams["EXACT_SCORE"]["fuera_de_lote"], 1)
        self.assertEqual(report["families"][-1]["family"], UNCLASSIFIED)
        self.assertEqual(report["totals"]["capturadas"], 6)
        self.assertIn("no autoriza stake", report["note"])


if __name__ == "__main__":
    unittest.main()
