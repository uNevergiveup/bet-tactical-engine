#!/usr/bin/env python3
"""Mantenimiento del registro de competiciones: cobertura medida, descartar/reactivar/conservar (sin red)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bet_engine.context import league_maintenance as lm

REGISTRY = """{
  "schema_version": "x",
  "competitions": [
    {
      "provider": "API_FOOTBALL",
      "league_id": 411,
      "country": "Cameroon",
      "names": ["Elite One"],
      "gender": "M",
      "season": 2026,
      "type": "LEAGUE",
      "national_tier": 1,
      "level": "SENIOR",
      "evidence": "{brace} en texto"
    },
    {
      "provider": "API_FOOTBALL",
      "league_id": 140,
      "country": "Spain",
      "names": [
        "La Liga"
      ],
      "gender": "M",
      "season": 2026,
      "type": "LEAGUE",
      "national_tier": 1,
      "level": "SENIOR",
      "evidence": "ok"
    },
    {
      "provider": "API_FOOTBALL",
      "league_id": 411,
      "country": "Cameroon",
      "names": ["Elite One"],
      "gender": "M",
      "season": 2027,
      "type": "LEAGUE",
      "national_tier": 1,
      "level": "SENIOR",
      "evidence": "otra temporada"
    }
  ]
}
"""


def _recon(root: Path, run: str, rows: list[tuple[int, str]], casa: str = "bwin") -> None:
    d = root / "outputs/discovery" / run
    (d / "prospective_trial/bwin").mkdir(parents=True)
    (d / "casa.json").write_text(json.dumps({"casa": casa}), encoding="utf-8")
    (d / "prospective_trial/bwin/bwin_scan_reconciliation.json").write_text(json.dumps({"all": [
        {"league_id": lid, "bwin_state": st, "kickoff_madrid": "2026-12-10T20:00:00+01:00"} for lid, st in rows
    ]}), encoding="utf-8")


class LeagueMaintenanceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        self.reg = self.root / lm.REGISTRY_RELATIVE
        self.reg.write_text(REGISTRY, encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_overview_suggests_discard_when_never_in_house(self):
        _recon(self.root, "r1", [(411, "PENDING_MANUAL"), (411, "PENDING_MANUAL"), (140, "VERIFIED")])
        _recon(self.root, "r2", [(411, "PENDING_MANUAL"), (140, "VERIFIED")], casa="yosports")
        doc = lm.build_overview(self.root)
        rows = {r["league_id"]: r for r in doc["competiciones"]}
        self.assertEqual(len(rows), 2)  # dos temporadas de 411 = una competición
        self.assertEqual(rows[411]["sugerencia"], "SUGERIR_DESCARTE")
        self.assertEqual(rows[411]["cobertura"]["fixtures_vistos"], 3)
        self.assertEqual(rows[411]["cobertura"]["corridas"], 2)
        self.assertEqual(rows[411]["temporadas"], [2026, 2027])
        self.assertEqual(rows[140]["sugerencia"], "OK")
        self.assertEqual(rows[140]["cobertura"]["por_casa"]["yosports"]["con_evento"], 1)
        self.assertEqual(doc["competiciones"][0]["league_id"], 411)  # sugeridas primero

    def test_no_data_is_not_a_suggestion(self):
        rows = {r["league_id"]: r for r in lm.build_overview(self.root)["competiciones"]}
        self.assertEqual(rows[411]["sugerencia"], "SIN_DATOS")

    def test_discard_then_restore_round_trip_keeps_other_entries_byte_identical(self):
        res = lm.apply_action(self.reg, [411], "descartar", evidence="no está en la casa")
        self.assertEqual(res[0]["entradas_antes"], 2)
        text = self.reg.read_text(encoding="utf-8")
        data = json.loads(text)["competitions"]
        self.assertEqual([e["league_id"] for e in data], [411, 140])
        self.assertEqual(data[0]["type"], "DISCARDED")
        self.assertIsNone(data[0]["season"])
        self.assertEqual(len(data[0]["restore"]), 2)
        self.assertIn('"names": [\n        "La Liga"\n      ]', text)  # La Liga intacta
        rows = {r["league_id"]: r for r in lm.build_overview(self.root)["competiciones"]}
        self.assertEqual(rows[411]["estado"], "DESCARTADA")
        self.assertTrue(rows[411]["restaurable"])
        with self.assertRaises(ValueError):
            lm.apply_action(self.reg, [411], "descartar", evidence="otra vez")
        lm.apply_action(self.reg, [411], "reactivar")
        back = json.loads(self.reg.read_text(encoding="utf-8"))["competitions"]
        self.assertEqual(sorted((e["league_id"], e["season"]) for e in back), [(140, 2026), (411, 2026), (411, 2027)])
        self.assertEqual(back[0]["evidence"], "{brace} en texto")

    def test_discarded_competition_is_excluded_by_registry_lookup(self):
        import competition_registry as reg
        lm.apply_action(self.reg, [411], "descartar", evidence="x")
        entries = json.loads(self.reg.read_text(encoding="utf-8"))["competitions"]
        row = {"league_id": 411, "country": "Cameroon", "league": "Elite One", "season": 2026}
        with mock.patch.object(reg, "entries", return_value=entries):
            self.assertEqual(reg.admission(row), ("EXCLUDED", "USER_DISCARDED"))

    def test_reactivate_without_saved_entries_needs_tier(self):
        lm.apply_action(self.reg, [140], "descartar", evidence="x")
        data = json.loads(self.reg.read_text(encoding="utf-8"))
        for e in data["competitions"]:
            e.pop("restore", None)
        self.reg.write_text(json.dumps(data, indent=2), encoding="utf-8")
        with self.assertRaises(ValueError):
            lm.apply_action(self.reg, [140], "reactivar")
        lm.apply_action(self.reg, [140], "reactivar", tier="2", season=2026, evidence="vuelve")
        entry = next(e for e in json.loads(self.reg.read_text(encoding="utf-8"))["competitions"] if e["league_id"] == 140)
        self.assertEqual((entry["type"], entry["national_tier"], entry["season"]), ("LEAGUE", 2, 2026))

    def test_keep_silences_suggestion_and_batch_is_atomic(self):
        _recon(self.root, "r1", [(411, "PENDING_MANUAL")] * 3)
        _recon(self.root, "r2", [(411, "PENDING_MANUAL")])
        lm.apply_action(self.reg, [411], "conservar", evidence="la quiero")
        rows = {r["league_id"]: r for r in lm.build_overview(self.root)["competiciones"]}
        self.assertEqual(rows[411]["sugerencia"], "CONSERVADA")
        before = self.reg.read_text(encoding="utf-8")
        with self.assertRaises(ValueError):
            lm.apply_action(self.reg, [140, 99999], "descartar", evidence="x")
        self.assertEqual(self.reg.read_text(encoding="utf-8"), before)  # nada a medias
        with self.assertRaises(ValueError):
            lm.apply_action(self.reg, [140], "descartar", evidence="")

    def test_batch_discard_multiple(self):
        res = lm.apply_action(self.reg, [411, 140], "descartar", evidence="lote")
        self.assertEqual(len(res), 2)
        data = json.loads(self.reg.read_text(encoding="utf-8"))["competitions"]
        self.assertEqual([e["type"] for e in data], ["DISCARDED", "DISCARDED"])

    def _recon_named(self, run: str, rows: list[dict]) -> None:
        d = self.root / "outputs/discovery" / run
        (d / "prospective_trial/bwin").mkdir(parents=True)
        (d / "prospective_trial/bwin/bwin_scan_reconciliation.json").write_text(json.dumps({"all": rows}), encoding="utf-8")

    def test_catalog_only_league_is_listed_and_can_be_discarded_and_reactivated(self):
        # Mauritania · Premier League (762) solo la admite el catálogo fijo del filtro, no el registro.
        row = {"league_id": 762, "country": "Mauritania", "league": "Premier League", "gender": "M",
               "bwin_state": "PENDING_MANUAL", "kickoff_madrid": "2026-12-10T20:00:00+01:00"}
        self._recon_named("r1", [row, row])
        self._recon_named("r2", [row])
        rows = {r["league_id"]: r for r in lm.build_overview(self.root)["competiciones"]}
        self.assertEqual(rows[762]["pais"], "Mauritania")
        self.assertEqual(rows[762]["sugerencia"], "SUGERIR_DESCARTE")
        before = self.reg.read_text(encoding="utf-8")
        lm.apply_action(self.reg, [762], "descartar", evidence="sin cuotas")
        entry = json.loads(self.reg.read_text(encoding="utf-8"))["competitions"][-1]
        self.assertEqual((entry["type"], entry["league_id"], entry["names"], entry["season"]),
                         ("DISCARDED", 762, ["Premier League"], None))
        rows = {r["league_id"]: r for r in lm.build_overview(self.root)["competiciones"]}
        self.assertEqual((rows[762]["estado"], rows[762]["restaurable"]), ("DESCARTADA", True))
        lm.apply_action(self.reg, [762], "reactivar")
        self.assertEqual(self.reg.read_text(encoding="utf-8"), before)

    def test_unknown_league_still_rejected(self):
        with self.assertRaises(ValueError):
            lm.apply_action(self.reg, [987654], "descartar", evidence="x")

    def test_catalog_only_league_can_be_kept(self):
        # Hungría · NB I (id 271) la admite el catálogo fijo: «conservar» debe guardarse y dejar de sugerirse.
        row = {"league_id": 271, "country": "Hungary", "league": "NB I", "gender": "M",
               "bwin_state": "PENDING_MANUAL", "kickoff_madrid": "2026-12-10T20:00:00+01:00"}
        self._recon_named("r1", [row, row])
        self._recon_named("r2", [row])
        rows = {r["league_id"]: r for r in lm.build_overview(self.root)["competiciones"]}
        self.assertEqual(rows[271]["sugerencia"], "SUGERIR_DESCARTE")
        lm.apply_action(self.reg, [271], "conservar", evidence="la quiero")
        rows = {r["league_id"]: r for r in lm.build_overview(self.root)["competiciones"]}
        self.assertEqual((rows[271]["estado"], rows[271]["sugerencia"]), ("ACTIVA", "CONSERVADA"))
        # y se puede descartar después, y reactivar devuelve la entrada de primera división
        lm.apply_action(self.reg, [271], "descartar", evidence="ya no")
        lm.apply_action(self.reg, [271], "reactivar")
        rows = {r["league_id"]: r for r in lm.build_overview(self.root)["competiciones"]}
        self.assertEqual(rows[271]["estado"], "ACTIVA")


if __name__ == "__main__":
    unittest.main()
