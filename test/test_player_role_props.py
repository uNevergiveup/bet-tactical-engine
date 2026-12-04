"""Props de jugador sin XI confirmado (Paso 4B de docs/PLAN_FLUJO_ANTICIPADO.md): perfil de rol,
regla de anulación y stake 0. `p_model_cond` nunca se multiplica por `p_start_est`."""

from __future__ import annotations

import copy
import unittest

import prematch_hour_batch as batch
from bet_engine.markets import staking_and_policy
from bet_engine.markets.player_role import (
    REPO_VOID_RULE,
    USER_VOID_RULE,
    player_role_profile,
    prop_role_entry,
)


def _games(specs: list[tuple[str, str, int]]) -> list[dict]:
    """specs: (role, position, minutes), del más reciente al más antiguo."""
    return [{"kickoff_utc": f"2026-11-{28 - i:02d}T18:00:00+00:00", "role": role, "position": pos, "minutes": mins}
            for i, (role, pos, mins) in enumerate(specs)]


def _prop(sid, sample, *, p_model=0.62, ev=0.11, family="PLAYER_ON_TARGET"):
    return {"selection_id": sid, "market_family": family, "target_scope": "PLAYER", "target_entity": f"Jugador {sid}",
            "market_header_literal": "Remates a puerta", "selection_literal": "1+", "odd": "1.80",
            "player_evidence": {"player_id": 7, "sample": sample},
            "quant_policy": {"status": "CANDIDATO_PROP_PENDIENTE_XI", "bet_authorized": False,
                             "evaluation_lane": "TACTICAL_PROP_LLM_GATED", "p_model": p_model, "ev_model": ev,
                             "expected_starter_minutes": 84.0, "blocking_reasons": []}}


STABLE = _games([("STARTER", "F", 90)] * 7 + [("SUBSTITUTE", "F", 25)])
MIXED = _games([("STARTER", "D", 90)] * 3 + [("STARTER", "M", 90)] * 3)


class PlayerRoleProfileTests(unittest.TestCase):
    def test_extremo_estable_8_partidos_7_titular(self) -> None:
        profile = player_role_profile(STABLE)
        self.assertEqual(profile["level"], "ESTABLE")
        self.assertEqual((profile["sample_n"], profile["starts_rate"], profile["main_position"]), (8, 0.875, "F"))
        self.assertEqual(profile["position_consistency"], 1.0)

    def test_posiciones_mezcladas_es_rota(self) -> None:
        profile = player_role_profile(MIXED)
        self.assertEqual(profile["level"], "ROTA")
        self.assertTrue(any(r.startswith("CAMBIA_DE_POSICION") for r in profile["reasons"]))

    def test_tres_partidos_es_desconocido_y_lesionado_no_disponible(self) -> None:
        self.assertEqual(player_role_profile(STABLE[:3])["level"], "DESCONOCIDO")
        self.assertEqual(player_role_profile(STABLE, injured=True)["level"], "NO_DISPONIBLE")
        self.assertEqual(player_role_profile(STABLE, suspended=True)["reasons"], ["SANCIONADO"])

    def test_suplente_habitual_es_inestable(self) -> None:
        profile = player_role_profile(_games([("SUBSTITUTE", "M", 20)] * 6 + [("STARTER", "M", 90)] * 2))
        self.assertEqual(profile["level"], "INESTABLE")

    def test_determinista(self) -> None:
        self.assertEqual(player_role_profile(MIXED), player_role_profile(list(reversed(MIXED))))


class PropEntryTests(unittest.TestCase):
    def test_p_model_cond_no_se_multiplica_por_p_start(self) -> None:
        sample = _games([("STARTER", "F", 90)] * 8)
        sample[0]["role"] = sample[1]["role"] = "SUBSTITUTE"  # 6/8 titular → p_start 0.75
        row = prop_role_entry({**_prop("a", sample, p_model=0.62), "fixture_id": 1})
        self.assertEqual(row["p_start_est"], 0.75)
        self.assertEqual(row["p_void_est"], 0.25)
        self.assertEqual(row["p_model_cond"], 0.62)
        self.assertEqual(row["stake_pct"], 0.0)

    def test_regla_de_anulacion_y_discrepancia_con_la_politica_local(self) -> None:
        row = prop_role_entry(_prop("a", STABLE))
        self.assertEqual(row["void_rule"], USER_VOID_RULE)
        self.assertEqual(row["void_rule"], "ANULA_SI_NO_TITULAR")
        self.assertEqual(row["void_rule_repo"], REPO_VOID_RULE)
        # Confirmada por el usuario el 2026-12-04 y recogida en la política local: sin discrepancia.
        self.assertEqual(REPO_VOID_RULE, "VOID_IF_PLAYER_NOT_IN_STARTING_XI_ACTIVE_IF_STARTER_EVEN_IF_SUBSTITUTED")
        self.assertFalse(row["void_rule_discrepancy"])
        self.assertTrue(row["void_rule_verified"])
        self.assertEqual(row["void_rule_source"], "USER_CONFIRMED_2026-12-04")

    def test_familia_sin_politica_local_queda_no_verificada(self) -> None:
        row = prop_role_entry(_prop("a", STABLE, family="PLAYER_SCORER"))
        self.assertIsNone(row["void_rule_repo"])
        self.assertFalse(row["void_rule_verified"])
        self.assertIn("PROP_SIN_AJUSTE_RIVAL", row["flags"])


class ProvisionalPropsTests(unittest.TestCase):
    def _packet(self):
        return {"packet_id": "p", "fixtures": [{
            "fixture_id": 5, "home": "L", "away": "V", "status": "REVISABLE", "lineup_status": "PROBABLE",
            "lineup_risk": {"level": "BAJO", "reasons": []},
            "priced_and_linked_options": [_prop("estable", STABLE), _prop("rota", MIXED),
                                          _prop("corta", STABLE[:3]), _prop("sin_modelo", STABLE, p_model=None)]}]}

    def test_estable_rota_y_vigilancia(self) -> None:
        packet = self._packet()
        before = copy.deepcopy(packet)
        out = batch._build_provisional_shortlist(packet)
        self.assertEqual(packet, before)
        props = {r["selection_id"]: r for r in out["props_exploratorios"]}
        self.assertEqual(set(props), {"estable", "rota"})
        self.assertIn("ROL_VARIABLE", props["rota"]["flags"])
        self.assertNotIn("ROL_VARIABLE", props["estable"]["flags"])
        (watch,) = out["en_vigilancia"]
        self.assertEqual((watch["selection_id"], watch["motivo"]), ("corta", "PERFIL_DESCONOCIDO"))
        self.assertTrue(all(r["stake_pct"] == 0.0 for r in out["props_exploratorios"] + out["en_vigilancia"]))
        self.assertEqual(out["candidatos"], [])

    def test_props_siguen_en_modo_exploratorio(self) -> None:
        self.assertTrue(staking_and_policy.PROPS_EXPLORATORY_ONLY)


if __name__ == "__main__":
    unittest.main()
