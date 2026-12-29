"""Contraste automático de un informe con la ficha (sin red)."""
import json
import tempfile
import unittest
from pathlib import Path

from bet_engine.context import research_check as rc
from bet_engine.context.cierre_decision_schema import _validate_backup_pick


def side(team, squad, coach, matches):
    return {"team": team, "squad": [{"name": n} for n in squad], "regulars": {}, "coach_regime": {"current": coach},
            "matches": [{"opponent": o, "gf": a, "ga": b, "date": d} for o, a, b, d in matches]}


DOSSIER = {
    "home": "Maritimo", "away": "SC Braga",
    "absences": {"home": [], "away": [{"player": "S. Niakate", "certainty": "PROBABLE", "reason": "Knee Injury"},
                                      {"player": "G. Lagerbielke", "certainty": "DUDA", "reason": "Knock"}]},
    "context_flags": ["HOME_POSIBLE_SANCION: R. Andrade expulsado el 2026-12-20 ante Estrela (Primeira Liga, minuto 80)"],
    "sides": {
        "home": side("Maritimo", ["M. Tejon", "P. Henrique", "R. Correia", "A. Butzke", "R. Andrade"], "Joao Pereira",
                     [("Santa Clara", 0, 2, "2026-11-01"), ("Rio Ave", 1, 2, "2026-12-12")]),
        "away": side("SC Braga", ["R. Horta", "F. Navarro", "J. Moutinho", "Pau Victor", "S. Niakate"], "Franclim Carvalho",
                     [("Santa Clara", 0, 0, "2026-09-20"), ("Academico Viseu", 3, 2, "2026-12-22")]),
    },
}
HOME_XI = "**9. XI probable con rol.** Martín Tejón (enganche); Paulo Henrique (lateral); Romain Correia; Adrián Butzke"
AWAY_XI = "**9. XI probable con rol.** Ricardo Horta (mediapunta); João Moutinho; Fran Navarro; Pau Víctor"
COACHES = "João Pereira y Franclim Carvalho siguen.\n"


def report(home=HOME_XI, away=AWAY_XI, extra=""):
    return f"{COACHES}{home}.\n\n## 2. Braga\n{away}.\n\n## 3. Cruce\n{extra}\n"


def codes(text):
    return [(n["nivel"], n["codigo"]) for n in rc.check_report(text, DOSSIER)["avisos"]]


class CheckReportTests(unittest.TestCase):
    def test_clean_report_has_no_notices(self):
        result = rc.check_report(report(extra="Derrota 1-2 ante Rio Ave el 12 de diciembre."), DOSSIER)
        self.assertEqual(result["avisos"], [])
        self.assertEqual(result["comprobado"], {"resultados": 1, "jugadores": 8, "entrenadores": 2, "estilo": 0})

    def test_wrong_score_is_doubtful_without_date_and_review_with_it(self):
        self.assertEqual(codes(report(extra="Solo el Santa Clara 2-2 (19’ y 21’) no encaja.")),
                         [(rc.DUDOSO, "RESULTADO_NO_COINCIDE")])
        self.assertEqual(codes(report(extra="Derrota 0-3 ante Rio Ave el 12 de diciembre.")),
                         [(rc.REVISAR, "RESULTADO_NO_COINCIDE")])

    def test_goal_moments_formations_and_old_matches_are_ignored(self):
        for text in ("El 1-0 de Rio Ave nació de un córner.", "Ante Rio Ave jugó un 4-2-3-1.",
                     "Perdió 0-4 ante Rio Ave la temporada pasada.", "Al descanso 0-1 ante Rio Ave."):
            self.assertEqual(codes(report(extra=text)), [], text)

    def test_absent_banned_and_rival_players_in_the_xi(self):
        self.assertEqual(codes(report(away=AWAY_XI + "; Sikou Niakaté")), [(rc.REVISAR, "BAJA_EN_EL_ONCE")])
        self.assertEqual(codes(report(home=HOME_XI + "; Rodrigo Andrade")), [(rc.REVISAR, "BAJA_EN_EL_ONCE")])
        self.assertEqual(codes(report(away=AWAY_XI + "; Paulo Henrique")), [(rc.GRAVE, "JUGADOR_DEL_RIVAL")])

    def test_report_that_lines_up_a_player_it_calls_banned(self):
        self.assertEqual(codes(report(extra="Detalle oficial de las sanciones: Fran Navarro 3 partidos, 20.000 de multa.")),
                         [(rc.GRAVE, "SANCIONADO_EN_EL_ONCE")])
        self.assertEqual(codes(report(extra="Fran Navarro vuelve tras cumplir sanción.")), [])
        self.assertEqual(codes(report(extra="La sanción de Fran Navarro no afecta a este partido.")), [])

    def test_current_coach_missing(self):
        self.assertEqual(codes(report().replace("Franclim Carvalho", "Carlos Vicens")), [(rc.REVISAR, "ENTRENADOR_DISTINTO")])

    def test_possession_style_against_the_whole_sample(self):
        doc = json.loads(json.dumps(DOSSIER))
        doc["sides"]["away"]["matches"] = [
            {"opponent": o, "gf": 0, "ga": 0, "date": "2026-12-01", "possession": p, "coach": c, "comp_kind": "LIGA"}
            for o, p, c in (("Benfica", 38.0, "F. Carvalho"), ("Porto", 63.0, "F. Carvalho"), ("Gent", 64.0, "F. Carvalho"),
                            ("Brann", 80.0, "F. Carvalho"), ("Estoril", 30.0, "Carlos Vicens"))]

        def run(extra):
            return [n for n in rc.check_report(report(extra=extra), doc)["avisos"] if n["codigo"] == "ESTILO_NO_COINCIDE"]

        found = run("El Marítimo tendrá la pelota y el Braga esperará para correr.")
        self.assertEqual([n["nivel"] for n in found], [rc.REVISAR])
        self.assertIn("en 3 de 4 partidos", found[0]["detalle"])  # el partido del entrenador anterior no cuenta
        result = rc.check_report(report(extra="El Braga cede el balón."), doc)
        lines = "\n".join(rc.brief_lines({**result, "semaforo": "AMARILLO"}))
        self.assertIn("Aclaración para el analista final", lines)
        self.assertIn("No des ese guion por hecho", lines)
        for ok in ("El Braga domina la posesión.", "El Braga cede el balón cuando va por delante.",
                   "El Braga sale jugando ante un rival que cederá posesión.",
                   "El Marítimo cede el balón."):  # del Marítimo no hay datos de posesión
            self.assertEqual(run(ok), [], ok)

    def test_same_player_uses_initials(self):
        self.assertTrue(rc.same_player("J. Arthur", "Arthur Justice"))
        self.assertFalse(rc.same_player("A. Tarek", "Karim Tarek"))


class ReviewTests(unittest.TestCase):
    def test_links_are_only_opened_on_import_and_reused_for_the_same_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "events/1/research/responses"
            folder.mkdir(parents=True)
            (Path(tmp) / "events/1/ficha_partido.json").write_text(json.dumps(DOSSIER), encoding="utf-8")
            path = folder / "gemini_1_focused.md"
            path.write_text(report(extra="[a](https://a.example/x) [b](https://b.example/y)"), encoding="utf-8")
            first = rc.review(path, with_links=True, fetch=lambda u: "NO_EXISTE" if "b.example" in u else "ABRE")
            self.assertEqual((first["semaforo"], first["enlaces"]["abren"]), ("AMARILLO", 1))
            rc.sidecar(path).write_text(json.dumps(first), encoding="utf-8")

            def no_network(_url):
                raise AssertionError("el cierre no abre enlaces")

            self.assertEqual(rc.review(path, fetch=no_network)["avisos"], first["avisos"])
            path.write_text(report(), encoding="utf-8")
            self.assertIsNone(rc.review(path, fetch=no_network)["enlaces"])

    def test_without_dossier_it_says_so(self):
        result = rc.check_report("texto", None)
        self.assertEqual(rc.level(result["avisos"], result["comprobado"]), "SIN_COMPROBAR")
        self.assertIn("no se pudo hacer", rc.brief_lines({**result, "semaforo": "SIN_COMPROBAR"})[0])

    def test_local_addresses_are_never_opened(self):
        self.assertEqual(rc.fetch_status("http://127.0.0.1:8080/"), "SIN_COMPROBAR")


class BackupAgainstTests(unittest.TestCase):
    def test_en_contra_is_optional_and_validated(self):
        base = {"selection_id": "x", "reason": "r"}
        self.assertNotIn("en_contra", _validate_backup_pick(base)[0])
        self.assertEqual(_validate_backup_pick({**base, "en_contra": [" a "]})[0]["en_contra"], ["a"])
        self.assertIsNone(_validate_backup_pick({**base, "en_contra": "a"})[0])


if __name__ == "__main__":
    unittest.main()
