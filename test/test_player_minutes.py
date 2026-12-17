import unittest

from bet_engine.context.player_minutes import minutes_profile


def g(minutes, role="STARTER"):
    return {"minutes": minutes, "role": role}


class MinutesProfileTest(unittest.TestCase):
    def test_solid_starter(self):
        p = minutes_profile([g(90)] * 6 + [g(80)])
        self.assertEqual(p["clase"], "TITULAR_SOLIDO")
        self.assertTrue(p["fiable"])

    def test_prass_like_profile_is_solid_but_exit_risk_is_not_visible(self):
        # 6 titularidades de 80-90' y una aparición de suplente: el perfil no puede prever un cambio al 50'.
        p = minutes_profile([g(90), g(90), g(80), g(90), g(90), g(90), g(16, "SUBSTITUTE")])
        self.assertEqual(p["clase"], "TITULAR_SOLIDO")

    def test_frequent_early_exits_are_not_reliable(self):
        p = minutes_profile([g(90), g(62), g(70), g(90), g(65), g(90)])
        self.assertIn(p["clase"], {"TITULAR_CON_RELEVOS", "ROTATIVO"})
        self.assertFalse(p["fiable"])

    def test_rotating_player(self):
        p = minutes_profile([g(90), g(20, "SUBSTITUTE"), g(75), g(15, "SUBSTITUTE"), g(88), g(30, "SUBSTITUTE")])
        self.assertEqual(p["clase"], "ROTATIVO")

    def test_bench_player(self):
        p = minutes_profile([g(20, "SUBSTITUTE")] * 5 + [g(90)])
        self.assertEqual(p["clase"], "SUPLENTE")

    def test_short_sample(self):
        self.assertEqual(minutes_profile([g(90)] * 3)["clase"], "MUESTRA_CORTA")
        self.assertEqual(minutes_profile(None)["clase"], "MUESTRA_CORTA")

    def test_policy_attaches_profile(self):
        from bet_engine.markets.staking_and_policy import evaluate_player_prop_quant
        ev = {"sample": [{"minutes": 90, "role": "STARTER", "value": 1, "venue": "home"}] * 6, "threshold_at_least": 1,
              "n_valid": 6, "metric": "fouls_committed", "position": "M"}
        out = evaluate_player_prop_quant(ev, odd=1.8, market_family="PLAYER_FOULS_COMMITTED")
        self.assertEqual(out["minutes_profile"]["clase"], "TITULAR_SOLIDO")


if __name__ == "__main__":
    unittest.main()
