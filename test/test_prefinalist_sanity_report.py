"""Informe de sensatez de prefinalistas (Paso 5 de docs/PLAN_FLUJO_ANTICIPADO.md)."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _extra in (_ROOT, _ROOT / "tools"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

import prefinalist_sanity_report as rep  # noqa: E402


def _opt(sid, *, family="GOALS_FT", key="over_2_5_goals", odd="2.00", p_model=0.53, p_fair=0.50, ev=0.06,
         n=30.0, axis=None, scope="MATCH", extra_qp=None):
    qp = {"bet_authorized": True, "p_model_raw": p_model, "p_model": p_model, "p_market_fair": p_fair, "ev_model": ev,
          "ev_conservative_low": 0.01, "raw_sample_n": n, "effective_sample_n": n, "calibration_level": "ACREDITADA",
          "blocking_reasons": [], "correlation_axis": axis or f"AX_{sid}"}
    qp.update(extra_qp or {})
    return {"selection_id": sid, "market_family": family, "canonical_key": key, "market_header_literal": f"M {sid}",
            "selection_literal": f"S {sid}", "odd": odd, "target_scope": scope, "quant_policy": qp}


def _prop(sid):
    return _opt(sid, family="PLAYER_ON_TARGET", key=None, odd="1.80", p_fair=None, ev=0.12, scope="PLAYER",
                extra_qp={"bet_authorized": False, "evaluation_lane": "TACTICAL_PROP_LLM_GATED", "raw_sample_n": None,
                          "effective_sample_n": None, "starter_sample_n": 8, "usable_minutes": 700.0})


def _fixture():
    return {"packet_id": "pk", "fixtures": [{
        "fixture_id": 1, "home": "L", "away": "V", "status": "REVISABLE", "lineup_status": "PROBABLE",
        "lineup_risk": {"level": "BAJO", "reasons": []},
        "priced_and_linked_options": [
            _opt("limpio"),
            _opt("ev_alto", key="over_1_5_goals", ev=0.35, p_model=0.80, p_fair=0.60),
            _opt("sin_devig", family="MULTIGOAL_TEAM", key="home_multigoal_1_3", p_fair=None),
            _opt("corr1", family="CORNERS_TOTAL", key="over_9_5_corners", axis="CORNERS_AXIS"),
            _opt("corr2", family="CORNERS_TOTAL", key="over_8_5_corners", axis="CORNERS_AXIS"),
            _opt("empate", family="1X2", key="draw", odd="3.40", p_model=0.31, p_fair=0.28),
            _prop("estable"), _prop("rota"),
        ]}]}


def _auto():
    return {"candidates": [{"fixture_id": 1, "selection_id": s} for s in
                           ("limpio", "ev_alto", "sin_devig", "corr1", "corr2", "empate")]}


def _provisional():
    base = {"fixture_id": 1, "void_rule": "ANULA_SI_NO_TITULAR", "void_rule_discrepancy": False,
            "void_rule_verified": True, "flags": ["PROP_SIN_AJUSTE_RIVAL"]}
    return {"candidatos": [], "en_vigilancia": [],
            "props_exploratorios": [{**base, "selection_id": "estable", "role_profile": {"level": "ESTABLE"}},
                                    {**base, "selection_id": "rota", "role_profile": {"level": "ROTA"},
                                     "flags": ["PROP_SIN_AJUSTE_RIVAL", "ROL_VARIABLE"]}]}


class SanityReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.report = rep.build_report(_fixture(), _auto(), _provisional())
        self.flags = {r["selection_id"]: r["flags"] for r in self.report["rows"]}

    def test_candidato_limpio_sin_banderas(self) -> None:
        self.assertEqual(self.flags["limpio"], [])

    def test_ev_alto_y_divergencia(self) -> None:
        self.assertIn("EV_SOSPECHOSO", self.flags["ev_alto"])
        self.assertIn("DIVERGENCIA_ALTA", self.flags["ev_alto"])

    def test_sin_devig_correlacion_y_sesgo(self) -> None:
        self.assertIn("SIN_DEVIG", self.flags["sin_devig"])
        self.assertIn("CORRELACION", self.flags["corr1"])
        self.assertIn("CORRELACION", self.flags["corr2"])
        self.assertNotIn("CORRELACION", self.flags["limpio"])
        self.assertIn("SESGO_MODELO_FAVORECE_SELECCION", self.flags["empate"])

    def test_props_estable_sin_ajuste_y_rol_variable(self) -> None:
        self.assertIn("PROP_SIN_AJUSTE_RIVAL", self.flags["estable"])
        self.assertNotIn("PROP_ANULACION_NO_VERIFICADA", self.flags["estable"])
        self.assertNotIn("PROP_ROL_VARIABLE", self.flags["estable"])
        self.assertIn("PROP_ROL_VARIABLE", self.flags["rota"])
        self.assertIn("SIN_DEVIG", self.flags["estable"])
        self.assertIn("MUESTRA_CHICA", self.flags["estable"])  # 700 min / 90 ≈ 7,8 < 10

    def test_cabecera_y_markdown(self) -> None:
        self.assertEqual(self.report["candidates_auto"], 6)
        self.assertEqual(self.report["props_exploratory"], 2)
        markdown = rep.render_markdown(self.report)
        self.assertIn("## Cómo leer esto", markdown)
        self.assertEqual(len(self.report["how_to_read"]), 5)

    def test_no_modifica_artefactos_y_escribe_solo_la_revision(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td)
            (pdir / "lote.json").write_text(json.dumps(_fixture()), encoding="utf-8")
            (pdir / "prefinalistas_quant_auto.json").write_text(json.dumps(_auto()), encoding="utf-8")
            (pdir / "prefinalistas_provisionales.json").write_text(json.dumps(_provisional()), encoding="utf-8")
            before = {p.name: p.read_bytes() for p in pdir.iterdir()}
            with redirect_stdout(io.StringIO()):
                rep.main(["--packet-dir", str(pdir), "--db", str(pdir / "no_existe.sqlite")])
            after = {p.name: p.read_bytes() for p in pdir.iterdir()}
        self.assertEqual({k: after[k] for k in before}, before)
        self.assertEqual(set(after) - set(before), {"revision_prefinalistas.md", "revision_prefinalistas.json"})


if __name__ == "__main__":
    unittest.main()
