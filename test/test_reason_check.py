import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bet_engine.context import reason_check as rc
from bet_engine.ledger import llm_pivots
import test_backup_pick as tb


def match(date, venue, gf, ga, coach="A. Actual", ht=(0, 0), kind="LIGA", corners=(None, None)):
    return {"date": date, "venue": venue, "gf": gf, "ga": ga, "ht_gf": ht[0], "ht_ga": ht[1], "status": "FT",
            "comp_kind": kind, "coach": coach, "corners": corners[0], "corners_opp": corners[1],
            "timeline": None, "timeline_status": "SIN_EVENTOS"}


def side(team, rows, **regime):
    return {"team": team, "matches": rows, "coach_regime": {"status": "ESTABLE_EN_MUESTRA", **regime}}


def dossier(home, away):
    return {"sides": {"home": home, "away": away}}


def days(n):
    return [f"2026-12-{28 - i:02d}" for i in range(n)]


NEUTRAL = side("Visita", [match(d, "A", 1, 1) for d in days(6)])
PLUS_1_5 = {"market_family": "HANDICAP_1_2", "canonical_key": "ah_away_p1_5", "odd_at_pivot": 1.55}
UNDER_3_5 = {"market_family": "GOALS_FT", "canonical_key": "under_3_5_goals", "odd_at_pivot": 1.43}


def codes(result):
    return [a["codigo"] for a in result["avisos"]]


class ReasonCheckTest(unittest.TestCase):
    def test_omitted_home_record_is_flagged_and_citing_it_clears_it(self):
        # Vancouver–St. Louis: el local había ganado por 2+ en 6 de sus 10 partidos en casa y el motivo no lo decía.
        home = side("Local", [match(d, "H", 3, 0) for d in days(6)] + [match(d, "H", 1, 1) for d in days(10)[6:]])
        out = rc.review(PLUS_1_5, {"reason": "el visitante compite"}, dossier(home, NEUTRAL))
        self.assertEqual(codes(out), ["DATO_EN_CONTRA_OMITIDO"])
        self.assertIn("Local: se cumple en 4 de 10", out["avisos"][0]["texto"])
        for where in ({"reason": "ganó por 2+ en 6 de sus 10 en casa"}, {"reason": "x", "en_contra": ["solo 4/10 en casa"]}):
            self.assertEqual(codes(rc.review(PLUS_1_5, {"reason": "x", **where}, dossier(home, NEUTRAL))), [])

    def test_away_team_is_read_from_its_own_side(self):
        # El visitante pierde por 2+ siempre: el «+1,5 visitante» falla aunque gf/ga vengan desde su lado.
        away = side("Visita", [match(d, "A", 0, 2) for d in days(5)])
        out = rc.review(PLUS_1_5, {"reason": "x"}, dossier(side("Local", []), away))
        self.assertIn("Visita: se cumple en 0 de 5", out["avisos"][0]["texto"])

    def test_current_coach_sample_and_new_coach(self):
        # Famalicão–Porto: con el técnico nuevo el «Menos de 3,5» se cumplió en 1 de 4.
        new = [match(d, "H", 3, 2, "R. Nuevo") for d in days(3)] + [match(days(4)[3], "H", 1, 0, "R. Nuevo")]
        old = [match(f"2026-11-{d:02d}", "H", 1, 0, "C. Viejo") for d in range(20, 8, -1)]
        home = side("Local", new + old, status="CAMBIO_EN_MUESTRA", current="R. Nuevo", previous="C. Viejo",
                    since=days(4)[3], matches=4)
        out = rc.review(UNDER_3_5, {"reason": "13 de 16 partidos del local"}, dossier(home, NEUTRAL))
        self.assertEqual(codes(out), ["ENTRENADOR_ACTUAL_EN_CONTRA", "ENTRENADOR_NUEVO_SIN_CITAR"])
        cited = rc.review(UNDER_3_5, {"reason": "con Nuevo solo 1 de 4"}, dossier(home, NEUTRAL))
        self.assertEqual(codes(cited), [])

    def test_same_coach_written_two_ways_is_not_a_change(self):
        home = side("Local", [match(d, "H", 1, 0) for d in days(6)], status="CAMBIO_EN_MUESTRA", matches=1,
                    current="Sebastian Hoeness", previous="S. Hoeneß", since=days(1)[0])
        self.assertEqual(codes(rc.review(UNDER_3_5, {"reason": "x"}, dossier(home, NEUTRAL))), [])

    def test_streak_points(self):
        def flagged(**factor):
            backup = {"reason": "x", "context_factors": [{"evidence": "e", "pp": 2.0, "en_precio": False, **factor}]}
            return codes(rc.review(UNDER_3_5, backup, None))

        self.assertEqual(flagged(factor="Gol en 5/5 partidos"), ["RACHA_SUMA_PUNTOS"])
        self.assertEqual(flagged(factor="H2H: 18-2 en goles"), ["RACHA_SUMA_PUNTOS"])
        self.assertEqual(flagged(factor="Gol en 5/5 partidos", en_precio=True), [])
        self.assertEqual(flagged(factor="Racha mala del rival", pp=-1.0), [])
        self.assertEqual(flagged(factor="Rota al 60' con Copa el 15/12"), [])  # una fecha no es un recuento

    def test_pick_against_its_own_likely_scores(self):
        btts = {"market_family": "BTTS", "canonical_key": "btts_yes", "odd_at_pivot": 1.64}
        out = rc.review(btts, {"reason": "x", "marcadores_probables": ["0-3", "0-2", "1-3"]}, None)
        self.assertEqual(codes(out), ["CONTRADICE_SU_GUION"])
        self.assertIn("0-3, 0-2 (2 de 3", out["avisos"][0]["texto"])
        self.assertEqual(codes(rc.review(btts, {"reason": "x", "marcadores_probables": ["1-3", "1-2", "0-2"]}, None)), [])
        # Un mercado de córners no se puede juzgar con marcadores: no se inventa nada.
        corners = {"market_family": "CORNERS_TOTAL", "canonical_key": "over_9_5_corners", "odd_at_pivot": 1.5}
        out = rc.review(corners, {"reason": "x", "marcadores_probables": ["1-0", "mal"]}, None)
        self.assertEqual((codes(out), out["declarados"], out["marcadores"]), ([], 1, 0))

    def test_friendlies_and_missing_data_do_not_count(self):
        home = side("Local", [match(d, "H", 4, 3, kind="AMISTOSO") for d in days(8)])
        self.assertEqual(rc.groups(UNDER_3_5, dossier(home, side("V", []))), [])
        corners = {"market_family": "CORNERS_TOTAL", "canonical_key": "over_9_5_corners", "odd_at_pivot": 1.5}
        self.assertEqual(rc.groups(corners, dossier(NEUTRAL, NEUTRAL)), [])


class ReasonCheckCommandTest(unittest.TestCase):
    setUp = tb.BackupCheckCommandTest.setUp
    tearDown = tb.BackupCheckCommandTest.tearDown
    _run = tb.BackupCheckCommandTest._run

    def test_warns_without_blocking_and_is_stored(self):
        event = Path(self.tmp.name) / "events" / str(tb.FID)
        event.mkdir(parents=True)
        home = side("Local", [match(d, "H", 4, 2) for d in days(8)])
        (event / "ficha_partido.json").write_text(json.dumps(dossier(home, NEUTRAL)), encoding="utf-8")
        rc_, out = self._run(tb._block({"selection_id": "U45", "reason": "cerrado", "marcadores_probables": ["1-0", "1-1"]}))
        self.assertEqual(rc_, 0, out)
        self.assertIn("AVISO motivo DATO_EN_CONTRA_OMITIDO", out)
        self.assertNotIn("no declara `marcadores_probables`", out)
        row = next(r for r in llm_pivots.pivots(self.db) if r["kind"] == "RESPALDO")
        self.assertEqual([a["codigo"] for a in json.loads(row["reason_flags"])["avisos"]], ["DATO_EN_CONTRA_OMITIDO"])
        # Citar el dato y volver a guardar limpia el aviso de la misma fila.
        _, out = self._run(tb._block({"selection_id": "U45", "reason": "en contra: 0 de 8 en casa"}))
        self.assertNotIn("AVISO motivo", out)
        row = next(r for r in llm_pivots.pivots(self.db) if r["kind"] == "RESPALDO")
        self.assertEqual(json.loads(row["reason_flags"])["avisos"], [])

    def test_missing_dossier_is_said_and_does_not_block(self):
        rc_, out = self._run(tb._block({"selection_id": "U45", "reason": "x"}))
        self.assertEqual(rc_, 0, out)
        self.assertIn("no se encontró la ficha", out)


class ReasonFlagsReportTest(unittest.TestCase):
    def test_groups_with_and_without_flags(self):
        def row(result, flags):
            return {"settlement_status": "SETTLED", "result": result, "odd_at_pivot": 1.5,
                    "profit_units": 0.5 if result else -1.0, "reason_flags": flags}

        flagged = json.dumps({"ficha": True, "avisos": [{"codigo": "RACHA_SUMA_PUNTOS", "texto": "t"}] * 2})
        clean = json.dumps({"ficha": True, "avisos": []})
        unchecked = json.dumps({"ficha": False, "avisos": []})
        out = llm_pivots.reason_flags_report([row(0, flagged), row(1, clean), row(1, None), row(1, unchecked)])
        self.assertEqual({k: (v["settled"], v["hit_rate"]) for k, v in out.items()},
                         {"CON_AVISO": (1, 0.0), "RACHA_SUMA_PUNTOS": (1, 0.0), "SIN_AVISO": (1, 1.0)})


if __name__ == "__main__":
    unittest.main()
