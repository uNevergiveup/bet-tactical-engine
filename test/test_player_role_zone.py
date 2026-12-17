"""Rol del jugador en el campo y marca directa (decisión del usuario, 2026-12-13; caso Højbjerg)."""
from unittest import TestCase

from bet_engine.context import player_role_zone as prz


def _games(grid, formation, n=8, value=1.0, role="STARTER"):
    return [{"role": role, "grid": grid, "team_formation": formation, "kickoff_utc": f"2026-11-{i + 1:02d}T20:00:00",
             "value": value} for i in range(n)]


class RoleClassTest(TestCase):
    def test_classes_by_formation(self):
        rc = prz.role_class
        self.assertEqual(rc("1:1", "4-2-3-1")["clase"], "PORTERO")
        self.assertEqual(rc("2:1", "4-2-3-1")["clase"], "DEFENSA")
        self.assertEqual(rc("3:1", "4-2-3-1")["clase"], "MEDIO_DEFENSIVO")   # pivote
        self.assertEqual(rc("4:2", "4-2-3-1")["clase"], "MEDIO_OFENSIVO")    # mediapunta
        self.assertEqual(rc("4:1", "4-2-3-1")["clase"], "BANDA_ALTA")
        self.assertEqual(rc("5:1", "4-2-3-1")["clase"], "ATAQUE")
        self.assertEqual(rc("3:2", "4-3-3")["clase"], "MEDIO")
        self.assertEqual(rc("3:1", "4-4-2")["clase"], "BANDA_MEDIA")
        self.assertEqual(rc("3:1", "3-5-2")["clase"], "BANDA_MEDIA")        # carrilero
        self.assertIsNone(rc("9:9", "4-2-3-1"))
        self.assertIsNone(rc(None, "4-2-3-1"))

    def test_habitual_role_levels(self):
        stable = prz.habitual_role(_games("3:1", "4-2-3-1"))
        self.assertEqual((stable["clase_habitual"], stable["nivel"]), ("MEDIO_DEFENSIVO", "ESTABLE"))
        mixed = prz.habitual_role(_games("3:1", "4-2-3-1", 4) + _games("4:2", "4-2-3-1", 4))
        self.assertEqual(mixed["nivel"], "VARIABLE")
        wild = prz.habitual_role(_games("3:1", "4-2-3-1", 3) + _games("4:2", "4-2-3-1", 3) + _games("5:1", "4-2-3-1", 2))
        self.assertEqual(wild["nivel"], "INESTABLE")
        self.assertEqual(prz.habitual_role(_games("3:1", "4-2-3-1", 3))["estado"], "MUESTRA_CORTA")
        self.assertEqual(prz.habitual_role(_games("3:1", "4-2-3-1", 8, role="SUBSTITUTE"))["estado"], "MUESTRA_CORTA")


class RoleCheckTest(TestCase):
    def test_pivot_asked_to_shoot_is_adverse_when_he_stays_deep_and_favorable_when_pushed_up(self):
        # Habitual: mediapunta (4:2). Hoy de pivote (3:1): más atrasado -> remates ADVERSO.
        sample = _games("4:2", "4-2-3-1", 8, value=2.0)
        back = prz.role_check(sample, family="PLAYER_SHOTS", threshold=2, today_grid="3:1", today_formation="4-2-3-1")
        self.assertEqual((back["direccion"], back["efecto"]), ("MAS_ATRASADO", "ADVERSO"))
        self.assertIn("ROL_ADVERSO", prz.vetoes_pick(back))
        # Habitual: pivote. Hoy de mediapunta: más adelantado -> remates FAVORABLE; faltas ADVERSO.
        sample = _games("3:1", "4-2-3-1", 8, value=0.0)
        up = prz.role_check(sample, family="PLAYER_SHOTS", threshold=2, today_grid="4:2", today_formation="4-2-3-1")
        self.assertEqual((up["direccion"], up["efecto"]), ("MAS_ADELANTADO", "FAVORABLE"))
        self.assertIsNone(prz.vetoes_pick(up))
        fouls = prz.role_check(sample, family="PLAYER_FOULS_COMMITTED", threshold=1, today_grid="4:2", today_formation="4-2-3-1")
        self.assertEqual(fouls["efecto"], "ADVERSO")

    def test_same_role_neutral_with_in_role_sample_and_no_xi(self):
        sample = _games("4:2", "4-2-3-1", 6, value=2.0) + _games("4:2", "4-2-3-1", 2, value=0.0)
        same = prz.role_check(sample, family="PLAYER_SHOTS", threshold=2, today_grid="4:2", today_formation="4-2-3-1")
        self.assertEqual((same["direccion"], same["efecto"]), ("IGUAL", "NEUTRO"))
        self.assertEqual(same["muestra_en_el_rol_de_hoy"], {"partidos": 8, "aciertos": 6})
        no_xi = prz.role_check(sample, family="PLAYER_SHOTS", threshold=2, today_grid=None, today_formation=None)
        self.assertEqual((no_xi["direccion"], no_xi["efecto"]), ("SIN_XI", "SIN_XI"))
        self.assertIn("hoy sin XI", prz.role_line(no_xi))

    def test_unstable_role_vetoes_even_without_xi(self):
        wild = _games("3:1", "4-2-3-1", 3) + _games("4:2", "4-2-3-1", 3) + _games("5:1", "4-2-3-1", 2)
        check = prz.role_check(wild, family="PLAYER_SHOTS", threshold=2, today_grid=None, today_formation=None)
        self.assertIn("ROL_INESTABLE", prz.vetoes_pick(check))


class MarkerTest(TestCase):
    ROSTER = [
        {"side": "home", "player_id": 1, "name": "Extremo", "role": "TITULAR", "grid": "4:3"},
        {"side": "away", "player_id": 10, "name": "Lateral R", "role": "TITULAR", "grid": "2:1"},
        {"side": "away", "player_id": 11, "name": "Central", "role": "TITULAR", "grid": "2:2"},
        {"side": "away", "player_id": 12, "name": "Central 2", "role": "TITULAR", "grid": "2:3"},
        {"side": "away", "player_id": 13, "name": "Lateral L", "role": "TITULAR", "grid": "2:4"},
    ]
    FORM = {"home": "4-2-3-1", "away": "4-2-3-1"}

    def test_wide_attacker_faces_opposite_lane_defender_and_flags_short_sample(self):
        me = self.ROSTER[0]
        profiles = {("away", 10): {"minutes": 90, "per90": {"dribbled_past": 1.4}, "vs_position_mean": {"dribbled_past": 1.5}}}
        out = prz.direct_markers(me, self.ROSTER, self.FORM, profiles, family="PLAYER_SHOTS", opponent_factor=1.1)
        self.assertEqual(out["estado"], "OK")
        # El carril derecho de un equipo (col 3 de 3 = R) se enfrenta a la izquierda rival (col 1 = L).
        self.assertEqual([m["nombre"] for m in out["marcadores"]], ["Lateral R"])
        self.assertEqual(out["lectura"], "MARCA_DEBIL")
        self.assertTrue(any("1.1" in n for n in out["notas"]))

    def test_no_lineup_gives_no_markers(self):
        self.assertEqual(prz.direct_markers({"side": "home", "grid": "4:3"}, [], self.FORM, {}, family="PLAYER_SHOTS")["estado"],
                         "SIN_XI_CON_GRID")
