"""Nivel B exploratorio (Paso 4 de docs/PLAN_CORRECCION_FLUJO.md):
`prematch_hour_batch._build_exploratory_tier`. Genera, por regla y de forma determinista,
candidatos de solo registro (`stake_pct` siempre 0.0) a partir de opciones NO autorizadas cuyo
único bloqueo es "blando" y que además muestran señal cuantitativa suficiente.
"""

from __future__ import annotations

import unittest

import prematch_hour_batch as batch


def _option(selection_id, *, authorized=False, blocking=(), ev_model=0.08, ev_conservative_low=0.02,
            raw_n=20, eff_n=12.0, odd="2.00", axis="GOALS_AXIS", leak_guard=False, family="GOALS_FT"):
    return {
        "selection_id": selection_id,
        "market_family": family,
        "canonical_key": "over_2_5_goals",
        "odd": odd,
        "quant_policy": {
            "bet_authorized": authorized,
            "leak_guard_blocked": leak_guard,
            "ev_model": ev_model,
            "ev_conservative_low": ev_conservative_low,
            "raw_sample_n": raw_n,
            "effective_sample_n": eff_n,
            "correlation_axis": axis,
            "blocking_reasons": list(blocking),
        },
    }


def _fixture(fixture_id, options, status="REVISABLE"):
    return {"fixture_id": fixture_id, "status": status, "priced_and_linked_options": options}


def _packet(fixtures, packet_id="p" * 32):
    return {"packet_id": packet_id, "fixtures": fixtures}


class ExploratoryTierTests(unittest.TestCase):
    def test_candidato_blando_elegible_entra(self) -> None:
        packet = _packet([_fixture(1, [
            _option("A", blocking=["CALIBRACION_NO_ACREDITADA(NO_ARTIFACT_FOR_FAMILY)"]),
        ])])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual(out["tier"], "B")
        self.assertEqual(out["stake_pct"], 0.0)
        self.assertEqual([c["selection_id"] for c in out["candidates"]], ["A"])

    def test_bloqueo_duro_excluye_aunque_tambien_haya_uno_blando(self) -> None:
        packet = _packet([_fixture(1, [
            _option("A", blocking=[
                "CALIBRACION_NO_ACREDITADA(x)",
                "DIVERGENCIA_MODELO_MERCADO_NO_VERIFICABLE(sin_p_market_fair)",
            ]),
        ])])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual(out["candidates"], [])

    def test_leak_guard_blocked_excluye(self) -> None:
        packet = _packet([_fixture(1, [
            _option("A", blocking=["CALIBRACION_NO_ACREDITADA(x)"], leak_guard=True),
        ])])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual(out["candidates"], [])

    def test_bet_authorized_excluye(self) -> None:
        packet = _packet([_fixture(1, [
            _option("A", authorized=True, blocking=[]),
        ])])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual(out["candidates"], [])

    def test_ev_insuficiente_excluye(self) -> None:
        packet = _packet([_fixture(1, [
            _option("A", blocking=["EV_CENTRAL_INSUFICIENTE(x)"], ev_model=0.03),
        ])])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual(out["candidates"], [])

    def test_ev_conservador_no_positivo_excluye(self) -> None:
        packet = _packet([_fixture(1, [
            _option("A", blocking=["CALIBRACION_NO_ACREDITADA(x)"], ev_conservative_low=0.0),
        ])])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual(out["candidates"], [])

    def test_muestra_insuficiente_excluye(self) -> None:
        packet = _packet([_fixture(1, [
            _option("A", blocking=["CALIBRACION_NO_ACREDITADA(x)"], raw_n=5, eff_n=4.0),
        ])])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual(out["candidates"], [])

    def test_cuota_por_encima_de_4_20_excluye(self) -> None:
        packet = _packet([_fixture(1, [
            _option("A", blocking=["CALIBRACION_NO_ACREDITADA(x)"], odd="4.50"),
        ])])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual(out["candidates"], [])

    def test_maximo_3_candidatos_y_uno_por_eje_por_partido(self) -> None:
        options = [
            _option(f"S{i}", blocking=["CALIBRACION_NO_ACREDITADA(x)"], ev_model=0.05 + i * 0.01,
                     axis=f"AXIS_{i}")
            for i in range(5)
        ]
        packet = _packet([_fixture(1, options)])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual(len(out["candidates"]), 3)
        # determinista: mayor EV primero
        evs = [c["ev_model"] for c in out["candidates"]]
        self.assertEqual(evs, sorted(evs, reverse=True))

    def test_mismo_eje_mismo_partido_solo_el_mejor(self) -> None:
        packet = _packet([_fixture(1, [
            _option("peor", blocking=["CALIBRACION_NO_ACREDITADA(x)"], ev_model=0.05, axis="GOALS_AXIS"),
            _option("mejor", blocking=["CALIBRACION_NO_ACREDITADA(x)"], ev_model=0.09, axis="GOALS_AXIS"),
        ])])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual([c["selection_id"] for c in out["candidates"]], ["mejor"])

    def test_resultado_determinista_mismo_input_mismo_output(self) -> None:
        packet = _packet([_fixture(1, [
            _option("A", blocking=["CALIBRACION_NO_ACREDITADA(x)"]),
            _option("B", blocking=["EV_CENTRAL_INSUFICIENTE(x)"], ev_model=0.07),
        ])])
        out1 = batch._build_exploratory_tier(packet)
        out2 = batch._build_exploratory_tier(packet)
        self.assertEqual(out1, out2)

    def test_sin_bloqueos_no_entra(self) -> None:
        # bet_authorized=False pero sin ningún blocking_reason: no debería pasar (defensivo,
        # no debería ocurrir en la práctica, pero nunca se trata como candidato blando).
        packet = _packet([_fixture(1, [_option("A", blocking=[])])])
        out = batch._build_exploratory_tier(packet)
        self.assertEqual(out["candidates"], [])


if __name__ == "__main__":
    unittest.main()
