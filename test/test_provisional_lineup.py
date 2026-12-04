"""Modo sin XI confirmado (Paso 4 de docs/PLAN_FLUJO_ANTICIPADO.md): `lineup_risk` del equipo y
`prematch_hour_batch._build_provisional_shortlist`. No altera `quant_policy`."""

from __future__ import annotations

import copy
import unittest

import prematch_hour_batch as batch
from bet_engine.markets.lineup_risk import lineup_risk, team_schedule_context

KICKOFF = "2026-12-06T20:00:00+00:00"


def _pre(home_last: str, away_last: str, *, home_extra: tuple[str, ...] = ()) -> dict:
    def rows(*stamps):
        return [{"status": "FT", "kickoff_utc": s} for s in stamps]
    return {"statistical_observations": {"home": rows(home_last, *home_extra), "away": rows(away_last)}}


def _option(sid, family="GOALS_FT", *, authorized=True, ev=0.10, stake=1.0, axis=None, scope="MATCH"):
    return {"selection_id": sid, "market_family": family, "market_header_literal": f"H {sid}",
            "selection_literal": f"S {sid}", "odd": "2.00", "target_scope": scope,
            "quant_policy": {"bet_authorized": authorized, "ev_model": ev, "raw_kelly_stake_pct": stake,
                             "correlation_axis": axis or f"AX_{sid}", "fair_odd": 1.8, "p_model": 0.55}}


def _packet(risk_level="BAJO", options=None):
    return {"packet_id": "p1", "fixtures": [{
        "fixture_id": 10, "home": "Local", "away": "Visita", "status": "REVISABLE", "lineup_status": "PROBABLE",
        "lineup_risk": {"level": risk_level, "reasons": []},
        "priced_and_linked_options": options if options is not None else [_option("a", "FAMILIA_POCO_HABITUAL")]}]}


class LineupRiskTests(unittest.TestCase):
    def test_descanso_corto_es_alto(self) -> None:
        ctx = team_schedule_context(_pre("2026-12-04T19:00:00+00:00", "2026-11-29T15:00:00+00:00"), KICKOFF)
        self.assertAlmostEqual(ctx["rest_days"]["home"], 2.04)
        out = lineup_risk(ctx)
        self.assertEqual(out["level"], "ALTO")
        self.assertTrue(any(r.startswith("DESCANSO_CORTO(home") for r in out["reasons"]))
        self.assertIn("SIN_DATOS_DE_BAJAS_NI_SANCIONES", out["reasons"])

    def test_sin_datos_es_desconocido(self) -> None:
        self.assertEqual(lineup_risk(team_schedule_context({}, KICKOFF))["level"], "DESCONOCIDO")
        self.assertEqual(lineup_risk(None)["level"], "DESCONOCIDO")
        self.assertEqual(lineup_risk(team_schedule_context(_pre(KICKOFF, KICKOFF), None))["level"], "DESCONOCIDO")

    def test_descanso_normal_bajo_y_calendario_cargado_medio(self) -> None:
        ctx = team_schedule_context(_pre("2026-11-29T15:00:00+00:00", "2026-11-29T15:00:00+00:00"), KICKOFF)
        self.assertEqual(lineup_risk(ctx)["level"], "BAJO")
        loaded = team_schedule_context(_pre("2026-11-29T15:00:00+00:00", "2026-11-29T15:00:00+00:00", home_extra=(
            "2026-11-26T15:00:00+00:00", "2026-11-23T15:00:00+00:00", "2026-11-25T15:00:00+00:00")), KICKOFF)
        self.assertEqual(lineup_risk(loaded)["level"], "MEDIO")
        self.assertEqual(lineup_risk({"lineup_confirmed": True})["level"], "BAJO")

    def test_partidos_posteriores_al_kickoff_no_cuentan(self) -> None:
        ctx = team_schedule_context(_pre("2026-12-07T19:00:00+00:00", "2026-11-29T15:00:00+00:00"), KICKOFF)
        self.assertNotIn("home", ctx["rest_days"])


class ProvisionalShortlistTests(unittest.TestCase):
    def test_familia_poco_habitual_autorizada_entra_sin_lista_cerrada(self) -> None:
        out = batch._build_provisional_shortlist(_packet())
        (cand,) = out["candidatos"]
        self.assertEqual(cand["market_family"], "FAMILIA_POCO_HABITUAL")
        self.assertEqual(cand["phase"], batch.PROVISIONAL_PHASE)
        self.assertEqual(cand["stake_pct_engine"], 1.0)
        self.assertEqual((cand["stake_pct_provisional"], cand["timing"]), (1.0, "APOSTAR_YA"))
        self.assertEqual((out["props_exploratorios"], out["en_vigilancia"]), ([], []))

    def test_stake_segun_riesgo_medio_completo_desconocido_mitad(self) -> None:
        (medio,) = batch._build_provisional_shortlist(_packet("MEDIO"))["candidatos"]
        self.assertEqual((medio["stake_pct_provisional"], medio["timing"]), (1.0, "APOSTAR_YA"))
        (desc,) = batch._build_provisional_shortlist(_packet("DESCONOCIDO"))["candidatos"]
        self.assertEqual((desc["stake_pct_provisional"], desc["timing"]), (0.5, "MITAD_O_ESPERAR_XI"))

    def test_riesgo_alto_va_a_descartados_con_motivo(self) -> None:
        out = batch._build_provisional_shortlist(_packet("ALTO"))
        self.assertEqual(out["candidatos"], [])
        self.assertEqual(out["descartados"][0]["motivo"], "LINEUP_RISK_ALTO")
        self.assertEqual((out["descartados"][0]["stake_pct_provisional"], out["descartados"][0]["timing"]),
                         (0.0, "ESPERAR_XI"))

    def test_no_autorizadas_y_props_no_son_candidatos(self) -> None:
        packet = _packet(options=[_option("n", authorized=False), _option("p", "PLAYER_SHOTS", scope="PLAYER")])
        self.assertEqual(batch._build_provisional_shortlist(packet)["candidatos"], [])

    def test_quant_policy_intacto_y_determinista(self) -> None:
        packet = _packet()
        before = copy.deepcopy(packet)
        first = batch._build_provisional_shortlist(packet)
        self.assertEqual(packet, before)
        self.assertEqual(first, batch._build_provisional_shortlist(packet))


if __name__ == "__main__":
    unittest.main()
