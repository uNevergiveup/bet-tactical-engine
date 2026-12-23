"""`prematch_hour_batch._read_shortlist` como selector por defecto del motor (Paso 5 de
docs/PLAN_CORRECCION_FLUJO.md): si `prefinalistas.json` falta o está vacío, se usa
`prefinalistas_quant_auto.json`; si ambos existen con candidatos, el LLM puede elegir
cualquier opción del bloque, y las que el motor no preseleccionó entran como exploratorias. Sin auto-shortlist (paquetes
sintéticos sin él), el comportamiento es idéntico al de antes de este paso.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import prematch_hour_batch as batch
import prematch_steps as steps


def _lote(packet_id, run, slot_iso, fixture_id=1001):
    return {
        "packet_id": packet_id, "eval_dir": str(run), "hour_madrid": slot_iso,
        "fixtures": [{
            "fixture_id": fixture_id, "status": "REVISABLE",
            "priced_and_linked_options": [
                {"selection_id": "A", "market_family": "GOALS_FT",
                 "canonical_key": "over_2_5_goals", "odd": "1.90"},
                {"selection_id": "B", "market_family": "GOALS_FT",
                 "canonical_key": "under_2_5_goals", "odd": "1.90"},
            ],
        }],
    }


def _auto_shortlist(packet_id, *selection_ids, fixture_id=1001):
    return {"packet_id": packet_id, "candidates": [
        {"fixture_id": fixture_id, "selection_id": sid, "role": "prefinalist",
         "case_for": "[AUTO-QUANT] x", "lineup_condition": "Mercado colectivo limpio de fugas."}
        for sid in selection_ids
    ]}


def _llm_shortlist(packet_id, *selection_ids, fixture_id=1001):
    return {"packet_id": packet_id, "candidates": [
        {"fixture_id": fixture_id, "selection_id": sid, "role": "prefinalist",
         "case_for": "Tesis", "lineup_condition": "Condición"}
        for sid in selection_ids
    ]}


class ReadShortlistSelectorTests(TestCase):
    def setUp(self) -> None:
        self.td = TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.run = self.root / "run"
        self.slot_iso = "2026-12-03T19:00:00+01:00"
        self.slot = datetime.fromisoformat(self.slot_iso)
        self.folder = self.run / "hour_batches/2026-12-03_1900"
        self.packet_id = "0123456789abcdef" * 2
        self.packet_dir = self.folder / "packets" / self.packet_id
        self.packet_dir.mkdir(parents=True)
        steps._atomic_json(self.packet_dir / "lote.json", _lote(self.packet_id, self.run, self.slot_iso))
        self.shortlist_path = self.packet_dir / "prefinalistas.json"

    def _read(self):
        return batch._read_shortlist(steps, self.run, self.slot, self.folder, self.shortlist_path)

    def test_usa_auto_shortlist_si_prefinalistas_no_existe(self) -> None:
        steps._atomic_json(self.packet_dir / "prefinalistas_quant_auto.json",
                            _auto_shortlist(self.packet_id, "A"))
        packet_id, selected, _ = self._read()
        self.assertEqual(packet_id, self.packet_id)
        self.assertEqual([item[0]["selection_id"] for item in selected], ["A"])

    def test_usa_auto_shortlist_si_prefinalistas_esta_vacio(self) -> None:
        steps._atomic_json(self.shortlist_path, {"packet_id": self.packet_id, "candidates": []})
        steps._atomic_json(self.packet_dir / "prefinalistas_quant_auto.json",
                            _auto_shortlist(self.packet_id, "A"))
        packet_id, selected, _ = self._read()
        self.assertEqual(packet_id, self.packet_id)
        self.assertEqual({item[0]["selection_id"] for item in selected}, {"A"})

    def test_llm_puede_anadir_del_bloque_como_exploratorio(self) -> None:
        # Un candidato por partido: B va en otro partido del lote (2 partidos REVISABLE).
        lote = _lote(self.packet_id, self.run, self.slot_iso)
        lote["fixtures"].append({"fixture_id": 1002, "status": "REVISABLE", "priced_and_linked_options": [
            {"selection_id": "B", "market_family": "GOALS_FT", "canonical_key": "under_2_5_goals", "odd": "1.90"}]})
        steps._atomic_json(self.packet_dir / "lote.json", lote)
        steps._atomic_json(self.shortlist_path, {"packet_id": self.packet_id, "candidates": [
            {"fixture_id": 1001, "selection_id": "A", "role": "prefinalist", "case_for": "Tesis", "lineup_condition": "Condición"},
            {"fixture_id": 1002, "selection_id": "B", "role": "prefinalist", "case_for": "Tesis", "lineup_condition": "Condición"},
        ]})
        steps._atomic_json(self.packet_dir / "prefinalistas_quant_auto.json",
                            _auto_shortlist(self.packet_id, "A"))
        packet_id, selected, _ = self._read()
        self.assertEqual(packet_id, self.packet_id)
        by_id = {item[0]["selection_id"]: item[0] for item in selected}
        self.assertEqual(set(by_id), {"A", "B"})
        self.assertNotIn("exploratory", by_id["A"])
        self.assertIs(by_id["B"]["exploratory"], True)
        self.assertIn("FUERA_DEL_SHORTLIST_DEL_MOTOR", by_id["B"]["exploratory_reason"])

    def _lote_con_partidos(self, n):
        lote = _lote(self.packet_id, self.run, self.slot_iso)
        for fid in range(1002, 1001 + n):
            lote["fixtures"].append({"fixture_id": fid, "status": "REVISABLE", "priced_and_linked_options": [
                {"selection_id": f"S{fid}", "market_family": "GOALS_FT",
                 "canonical_key": "under_2_5_goals", "odd": "1.90"}]})
        steps._atomic_json(self.packet_dir / "lote.json", lote)

    def _doc(self, roles):
        cands = []
        for i, role in enumerate(roles):
            fid = 1001 + i
            sid = "A" if i == 0 else f"S{fid}"
            cands.append({"fixture_id": fid, "selection_id": sid, "role": role,
                          "case_for": "Tesis", "lineup_condition": "Condición"})
        return {"packet_id": self.packet_id, "candidates": cands}

    def test_paper_se_aparta_de_los_candidatos_y_se_entrega_aparte(self) -> None:
        self._lote_con_partidos(6)
        steps._atomic_json(self.shortlist_path, self._doc(
            ["prefinalist"] * 3 + ["reserve", "paper", "paper"]))
        steps._atomic_json(self.packet_dir / "prefinalistas_quant_auto.json", _auto_shortlist(self.packet_id, "A"))
        paper = []
        _, selected, _ = batch._read_shortlist(steps, self.run, self.slot, self.folder, self.shortlist_path,
                                                paper_out=paper)
        self.assertEqual(len(selected), 4)
        self.assertTrue(all(item[0]["role"] != "paper" for item in selected))
        self.assertEqual([item[0]["role"] for item in paper], ["paper", "paper"])

    def test_rechaza_mas_de_dos_paper(self) -> None:
        self._lote_con_partidos(7)
        steps._atomic_json(self.shortlist_path, self._doc(
            ["prefinalist"] * 3 + ["paper"] * 3))
        steps._atomic_json(self.packet_dir / "prefinalistas_quant_auto.json", _auto_shortlist(self.packet_id, "A"))
        with self.assertRaisesRegex(ValueError, "HOUR_SHORTLIST_MAX_3_PLUS_RESERVE"):
            self._read()

    def test_rechaza_cuarto_prefinalista_aunque_haya_paper(self) -> None:
        self._lote_con_partidos(6)
        steps._atomic_json(self.shortlist_path, self._doc(
            ["prefinalist"] * 4 + ["paper"]))
        steps._atomic_json(self.packet_dir / "prefinalistas_quant_auto.json", _auto_shortlist(self.packet_id, "A"))
        with self.assertRaisesRegex(ValueError, "HOUR_SHORTLIST_MAX_3_PLUS_RESERVE"):
            self._read()

    def test_rechaza_dos_candidatos_del_mismo_partido(self) -> None:
        steps._atomic_json(self.shortlist_path, _llm_shortlist(self.packet_id, "A", "B"))
        with self.assertRaisesRegex(ValueError, "HOUR_SHORTLIST_MAX_1_PER_FIXTURE"):
            self._read()

    def test_research_need_invalida_se_rechaza(self) -> None:
        candidate = {"fixture_id": 1001, "selection_id": "A", "role": "prefinalist",
                     "case_for": "Tesis", "lineup_condition": "Condición", "research_need": "QUIZA"}
        steps._atomic_json(self.shortlist_path, {"packet_id": self.packet_id, "candidates": [candidate]})
        with self.assertRaisesRegex(ValueError, "INVALID_HOUR_CANDIDATE"):
            self._read()

    def test_research_need_valido_se_conserva(self) -> None:
        candidate = {"fixture_id": 1001, "selection_id": "A", "role": "prefinalist",
                     "case_for": "Tesis", "lineup_condition": "Condición", "research_need": "NO_NECESARIA"}
        steps._atomic_json(self.shortlist_path, {"packet_id": self.packet_id, "candidates": [candidate]})
        _, selected, _ = self._read()
        self.assertEqual(selected[0][0]["research_need"], "NO_NECESARIA")

    def test_motivo_exploratorio_del_llm_se_conserva(self) -> None:
        doc = _llm_shortlist(self.packet_id, "B")
        doc["candidates"][0]["exploratory_reason"] = "Tesis propia del LLM"
        steps._atomic_json(self.shortlist_path, doc)
        steps._atomic_json(self.packet_dir / "prefinalistas_quant_auto.json",
                            _auto_shortlist(self.packet_id, "A"))
        _, selected, _ = self._read()
        self.assertEqual(selected[0][0]["exploratory_reason"], "Tesis propia del LLM")
        self.assertIs(selected[0][0]["exploratory"], True)

    def test_llm_no_puede_elegir_fuera_del_bloque(self) -> None:
        steps._atomic_json(self.shortlist_path, _llm_shortlist(self.packet_id, "Z"))
        steps._atomic_json(self.packet_dir / "prefinalistas_quant_auto.json",
                            _auto_shortlist(self.packet_id, "A"))
        with self.assertRaises(ValueError) as ctx:
            self._read()
        self.assertIn("HOUR_CANDIDATE_OUTSIDE_PACKET_OR_DUPLICATE", str(ctx.exception))

    def test_candidato_malformado_sigue_fallando_la_validacion_aunque_haya_auto_shortlist(self) -> None:
        steps._atomic_json(self.shortlist_path, {
            "packet_id": self.packet_id,
            "candidates": [{"fixture_id": "no-es-entero", "selection_id": "A", "role": "prefinalist",
                            "case_for": "x", "lineup_condition": "y"}],
        })
        steps._atomic_json(self.packet_dir / "prefinalistas_quant_auto.json",
                            _auto_shortlist(self.packet_id, "A"))
        with self.assertRaises(ValueError) as ctx:
            self._read()
        self.assertIn("INVALID_HOUR_CANDIDATE", str(ctx.exception))

    def test_sin_auto_shortlist_comportamiento_igual_que_antes(self) -> None:
        steps._atomic_json(self.shortlist_path, _llm_shortlist(self.packet_id, "A"))
        # No se escribe prefinalistas_quant_auto.json: paquete sintético sin motor.
        packet_id, selected, _ = self._read()
        self.assertEqual(packet_id, self.packet_id)
        self.assertEqual([item[0]["selection_id"] for item in selected], ["A"])

    def test_sin_auto_shortlist_y_sin_prefinalistas_sigue_fallando_como_antes(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self._read()
        self.assertIn("HOUR_SHORTLIST_FILE_REQUIRED", str(ctx.exception))


if __name__ == "__main__":
    import unittest
    unittest.main()
