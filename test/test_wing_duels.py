"""Duelos de banda, historial de liga y árbitro (2026-12-09, post-mortem Betis–Como)."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from bet_engine.context import wing_duels as wd
from bet_engine.context import player_league_history as plh
from bet_engine.context import referee_profile as rp
from bet_engine.context import hour_batch_players as hbp


def stats(**kw):
    out = {"games": {}, "fouls": {"drawn": kw.get("fd", 0), "committed": kw.get("fc", 0)},
           "dribbles": {"attempts": kw.get("da", 0), "success": kw.get("ds", 0), "past": kw.get("dp", 0)},
           "cards": {"yellow": kw.get("y", 0), "red": 0}}
    return out


def roster():
    # XI real de Betis–Como (lineups_api.json del refresh 18-15-55).
    home = [(46990, "Álvaro Vallés", "G", "1:1"), (47119, "Aitor Ruibal", "D", "2:4"), (47302, "Diego Llorente", "D", "2:3"),
            (195100, "Natan", "D", "2:2"), (736, "Fran García", "D", "2:1"), (316519, "F. Bernal", "M", "3:2"),
            (748, "Dani Ceballos", "M", "3:1"), (9971, "Antony", "M", "4:3"), (745, "Isco", "M", "4:2"),
            (181421, "A. Ezzalzouli", "M", "4:1"), (149551, "T. Parrott", "F", "5:1")]
    away = [(8574, "J. Butez", "G", "1:1"), (197448, "Yan Couto", "D", "2:4"), (386305, "Jacobo Ramón", "D", "2:3"),
            (26301, "M. Kempf", "D", "2:2"), (336560, "Álex Valle", "D", "2:1"), (19720, "T. Chalobah", "M", "3:2"),
            (288699, "M. Perrone", "M", "3:1"), (162266, "L. da Cunha", "M", "4:3"), (350037, "N. Paz", "M", "4:2"),
            (659, "M. Caqueret", "M", "4:1"), (400948, "Assane Diao", "F", "5:1")]
    out = []
    for side, rows in (("home", home), ("away", away)):
        for pid, name, pos, grid in rows:
            out.append({"role": "TITULAR", "player_id": pid, "name": name, "side": side, "pos": pos, "grid": grid})
    return out


FORMATIONS = {"home": "4-2-3-1", "away": "4-2-3-1"}


class LaneTests(unittest.TestCase):
    def test_full_backs_and_wingers(self):
        self.assertEqual(wd.lane_of("2:1", "4-2-3-1")[0], "L")
        self.assertEqual(wd.lane_of("2:4", "4-2-3-1")[0], "R")
        self.assertEqual(wd.lane_of("2:2", "4-2-3-1")[0], "C")
        self.assertEqual(wd.lane_of("3:1", "4-2-3-1")[0], "C")  # doble pivote
        self.assertEqual(wd.lane_of("4:3", "4-2-3-1")[0], "R")
        self.assertEqual(wd.lane_of("5:1", "4-2-3-1")[0], "C")

    def test_back_three_uses_wing_backs(self):
        players = [{"player_id": i, "_lane": wd.lane_of(g, "3-4-2-1")} for i, g in
                   enumerate(["2:1", "2:2", "2:3", "3:1", "3:2", "3:3", "3:4", "4:1", "4:2", "5:1"])]
        self.assertEqual(wd._wide_defender(players, "L")["player_id"], 3)
        self.assertEqual(wd._wide_defender(players, "R")["player_id"], 6)

    def test_bad_grid(self):
        self.assertIsNone(wd.lane_of("9:9", "4-4-2"))
        self.assertIsNone(wd.lane_of("x", "4-4-2"))


class DuelTests(unittest.TestCase):
    def profiles(self):
        diao_games = [{"minutes": 90, "position": "F", "grid": "4:1", "team_formation": "4-2-3-1",
                       "stats": stats(da=8, ds=5, fd=3)} for _ in range(4)]
        ruibal_games = [{"minutes": 43, "position": "M", "grid": "4:3", "team_formation": "4-2-3-1",
                         "stats": stats(fc=1)}]
        caq = [{"minutes": 90, "position": "M", "grid": "3:1", "team_formation": "4-3-3", "stats": stats(fd=1)}]
        return {("away", 400948): wd.player_profile(diao_games), ("home", 47119): wd.player_profile(ruibal_games),
                ("away", 659): wd.player_profile(caq)}

    def test_betis_como_finds_diao_against_ruibal(self):
        doc = wd.build_wing_duels(roster(), FORMATIONS, self.profiles())
        ruibal = [d for d in doc["duels"] if d["defender"]["name"] == "Aitor Ruibal"]
        attackers = {d["attacker"]["name"]: d for d in ruibal}
        self.assertIn("M. Caqueret", attackers)        # carril
        self.assertIn("Assane Diao", attackers)        # 9 con carril habitual izquierdo
        diao = attackers["Assane Diao"]
        self.assertIn("ROL_DUDOSO", diao["flags"])
        self.assertIn("LATERAL_DE_CIRCUNSTANCIAS", diao["flags"])
        self.assertIn("DEFENSOR_MUESTRA_CORTA", diao["flags"])
        self.assertIn("DUELO_CALIENTE", diao["flags"])
        self.assertGreater(diao["attacker_fouls_drawn_vs_mean"], 1.3)
        # Sin beta en la configuración el factor no cambia el número.
        self.assertEqual(diao["duel_factor"]["PLAYER_CARDS"], 1.0)
        factors = wd.defender_factors(doc)
        self.assertEqual(factors[("home", 47119)]["attacker"], "Assane Diao")

    def test_central_striker_listed_against_weak_full_back(self):
        # Caso real: Diao jugó de 9 en sus partidos de la temporada (carril habitual centro).
        profiles = self.profiles()
        profiles[("away", 400948)] = wd.player_profile([{"minutes": 69, "position": "F", "grid": "5:1",
                                                          "team_formation": "4-2-3-1", "stats": stats(fd=2)}])
        doc = wd.build_wing_duels(roster(), FORMATIONS, profiles)
        ruibal = {d["attacker"]["name"]: d for d in doc["duels"] if d["defender"]["name"] == "Aitor Ruibal"}
        self.assertEqual(ruibal["Assane Diao"]["basis"], "PUNTA_CONTRA_LATERAL_DEBIL")

    def test_factor_with_beta(self):
        prof = {"vs_position_mean": {"fouls_drawn": 2.0}}
        params = {"families": {"PLAYER_CARDS": {"beta": 0.5}}}
        self.assertAlmostEqual(wd.duel_factor(prof, "PLAYER_CARDS", params), 2.0 ** 0.5, places=4)
        self.assertEqual(wd.duel_factor(prof, "PLAYER_FOULS_COMMITTED", params), 1.0)
        self.assertEqual(wd.duel_factor({"vs_position_mean": {"fouls_drawn": 9.0}}, "PLAYER_CARDS",
                                        {"families": {"PLAYER_CARDS": {"beta": 1}}}), wd.FACTOR_BOUNDS[1])

    def test_no_lineup(self):
        self.assertEqual(wd.build_wing_duels([], {}, {})["status"], "SIN_XI_CON_GRID")

    def test_lines(self):
        doc = wd.build_wing_duels(roster(), FORMATIONS, self.profiles())
        lines = wd.duel_lines(doc, "Real Betis", "Como")
        self.assertTrue(any("Assane Diao" in line and "Aitor Ruibal" in line for line in lines))

    def test_shrinkage_short_sample(self):
        prof = wd.player_profile([{"minutes": 20, "position": "F", "stats": stats(fd=3)}])
        self.assertLess(prof["shrunk_per90"]["fouls_drawn"], prof["per90"]["fouls_drawn"])


class LeagueHistoryTests(unittest.TestCase):
    def test_missing_ids_and_store(self):
        cutoff = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
        obs = [{"fixture_id": 100 + i, "status": "FT", "season": 2026, "league_id": 140, "league_name": "La Liga",
                "kickoff_utc": f"2026-11-{10 + i:02d}T20:00:00+00:00"} for i in range(5)]
        obs.append({"fixture_id": 99, "status": "FT", "season": 2026, "league_id": 667, "league_name": "Friendlies Clubs",
                    "kickoff_utc": "2026-11-30T20:00:00+00:00"})
        match = {"fixture_id": 1, "season": 2026, "statistical_observations": {"home": obs, "away": []}}
        missing = plh.missing_fixture_ids(match, {104: []}, cutoff, per_side=3)
        self.assertEqual(missing, [103, 102])

        class Client:
            calls = 0

            def get(self, endpoint, **params):
                Client.calls += 1
                ids = [int(x) for x in params["ids"].split("-")]

                class R:
                    fetched_at_utc = "2026-12-09T10:00:00+00:00"
                    response = [{"fixture": {"id": i, "status": {"short": "FT"}, "date": "2026-11-12T20:00:00+00:00",
                                             "timestamp": 0},
                                 "players": [{"team": {"id": 1}, "players": []}]} for i in ids]
                return R()

        with tempfile.TemporaryDirectory() as td:
            report = plh.fetch_and_store(Client(), Path(td), missing)
            self.assertEqual((report["calls"], report["stored"]), (1, 2))
            self.assertTrue((plh.store_dir(Path(td)) / "103.json").is_file())


class RefereeTests(unittest.TestCase):
    def test_key_and_profile(self):
        self.assertEqual(rp.referee_key("François Letexier, France"), "f letexier")
        self.assertEqual(rp.referee_key("F. Letexier"), "f letexier")

        def fx(fid, ref, fouls, yellow):
            return {"fixture": {"id": fid, "referee": ref, "date": f"2026-10-{fid:02d}T20:00:00+00:00",
                                "status": {"short": "FT"}},
                    "league": {"name": "UEFA Champions League", "season": 2026},
                    "teams": {"home": {"name": "A"}, "away": {"name": "B"}},
                    "statistics": [{"statistics": [{"type": "Fouls", "value": fouls}, {"type": "Yellow Cards", "value": yellow},
                                                   {"type": "Red Cards", "value": None}]}] * 2}

        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "outputs" / ".api_football_history_cache" / "fixtures"
            folder.mkdir(parents=True)
            (folder / "a.json").write_text(json.dumps({"response": [fx(1, "F. Letexier", 12, 3), fx(2, "Other Ref", 8, 1)]}))
            prof = rp.referee_profile(Path(td), "François Letexier, France")
            self.assertEqual(prof["status"], "OK")
            self.assertEqual(prof["means"]["fouls"], 24.0)
            self.assertEqual(prof["means"]["yellow"], 6.0)
            self.assertTrue(rp.referee_lines(prof)[0].startswith("- Árbitro"))
            self.assertEqual(rp.referee_profile(Path(td), "Nadie Nunca")["status"], "SIN_PARTIDOS_EN_CACHE")


class DuelFactorInLinkTests(unittest.TestCase):
    def test_duel_factor_multiplies_opponent_factor(self):
        cutoff = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
        team, opp = 543, 895
        obs, records = [], {}
        for i in range(8):
            fid = 500 + i
            kickoff = f"2026-11-{10 + i:02d}T20:00:00+00:00"
            obs.append({"fixture_id": fid, "team_id": team, "opponent_id": 1, "kickoff_utc": kickoff, "league_id": 140,
                        "league_name": "La Liga", "season": 2026, "status": "FT"})
            raw = {"fixture": {"id": fid, "date": kickoff, "status": {"short": "FT"}},
                   "league": {"id": 140, "season": 2026},
                   "teams": {"home": {"id": team}, "away": {"id": 1}},
                   "players": [{"team": {"id": team}, "players": [{"player": {"id": 47119, "name": "Aitor Ruibal"},
                                "statistics": [{"games": {"minutes": 90, "position": "D", "substitute": False},
                                                "fouls": {"committed": 2, "drawn": 0}, "cards": {"yellow": 0, "red": 0}}]}]}]}
            records[fid] = [(cutoff.replace(hour=1), raw, {"sha256": f"s{i}", "path": "x"})]
        match = {"fixture_id": 1, "home_id": team, "away_id": opp, "league_id": 2, "season": 2026,
                 "statistical_observations": {"home": obs, "away": []}}
        entry = {"selection_id": "s1", "target_scope": "PLAYER", "temporal_scope": "FT", "market_family": "PLAYER_CARDS",
                 "target_entity": "Aitor Ruibal", "line": None, "direction": None}
        base, _, _ = hbp.link_player_props([entry], records, match, cutoff)
        boosted, _, _ = hbp.link_player_props([entry], records, match, cutoff,
                                              duel_factors={("home", 47119): {"PLAYER_CARDS": 1.3, "attacker": "Assane Diao"}})
        self.assertAlmostEqual(boosted["s1"]["opponent_factor"], round(base["s1"]["opponent_factor"] * 1.3, 4), places=3)
        self.assertEqual(boosted["s1"]["duel_attacker"], "Assane Diao")


if __name__ == "__main__":
    unittest.main()


class SecondaryPickWithoutEngineNumberTests(unittest.TestCase):
    """Decisión del usuario 2026-12-09: el pick secundario no exige número del motor."""

    def test_prop_without_number_is_registered_against_price(self):
        import argparse
        import sqlite3
        import prematch_steps

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fixture_dir = root / "1635637"
            fixture_dir.mkdir()
            entries = [{"selection_id": "RUIBAL_CARD", "target_scope": "PLAYER", "market_family": "PLAYER_CARDS",
                        "market_header_literal": "Recibe una tarjeta", "selection_literal": "Aitor Ruibal",
                        "odd": 2.95, "target_entity": "Aitor Ruibal"},
                       {"selection_id": "UNDER", "target_scope": "MATCH", "market_family": "GOALS_FT",
                        "market_header_literal": "Total de goles", "selection_literal": "Menos de 3,5", "odd": 1.54}]
            (fixture_dir / "catalogo_cierre.json").write_text(json.dumps({"entries": entries}))
            (fixture_dir / "numeros_motor.json").write_text(json.dumps({
                "margen_max_2vias_partido": 0.1231,
                "filas": [{"selection_id": "UNDER", "p_motor": None, "ancla": {"p": 0.62, "fuente": "MERCADO_SIN_MARGEN"}}]}))
            cierre = root / "cierre.json"
            cierre.write_text("{}")
            args = argparse.Namespace(cierre_json=cierre, fixture_id=1635637, db=root / "ledger.sqlite")
            block = {"decision": "NO_BET", "pick_secundario": [
                {"selection_id": "RUIBAL_CARD", "reason": "lateral de circunstancias contra Diao"},
                {"selection_id": "UNDER", "reason": "guion cerrado"}]}
            code, text = prematch_steps._register_secondary_picks(args, {"kickoff_utc": "2026-12-09T17:45:00+00:00"},
                                                                  block, root / "resultado.md")
            self.assertEqual(code, 0, text)
            self.assertIn("sin número del motor", text)
            with sqlite3.connect(root / "ledger.sqlite") as conn:
                rows = dict(conn.execute("SELECT selection_id, p_anchor FROM llm_pivots WHERE kind = 'PICK_SECUNDARIO'"))
            self.assertAlmostEqual(rows["RUIBAL_CARD"], round(1 / 2.95 / 1.1231, 4), places=4)
            self.assertEqual(rows["UNDER"], 0.62)
