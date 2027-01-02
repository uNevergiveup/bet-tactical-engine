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

    def test_score_belongs_to_the_match_it_names(self):
        # Caso real: Newport–Shrewsbury, 2026-12-29 («el 0-0 con Oldham y 2-0 a cero en Exeter»).
        doc = json.loads(json.dumps(DOSSIER))
        doc["sides"]["home"]["matches"] = [{"opponent": o, "gf": a, "ga": b, "date": d, "comp_kind": "LIGA"} for o, a, b, d in
                                           (("Exeter City", 2, 0, "2026-12-26"), ("Oldham", 0, 0, "2026-12-19"))]

        def run(text):
            result = rc.check_report(report(extra=text), doc)
            return [n["detalle"][:22] for n in result["avisos"]], result["comprobado"]["resultados"]

        text = "Pero el único gol en los dos últimos fue el 0-0 con Oldham y 2-0 a cero en Exeter."
        self.assertEqual(run(text)[0], [])
        self.assertEqual(run("Buena racha: empate con Oldham y 2-0 a cero en Exeter."), ([], 1))
        self.assertEqual(run("Buena racha: empate con Oldham y 3-0 a cero en Exeter.")[0], ["Dice 3-0 ante Exeter C"])
        self.assertEqual(run("Cambió de dibujo ante Oldham y perdió 2-0.")[0], ["Dice 2-0 ante Oldham; "])
        self.assertEqual(run("Derrota ante Oldham 2-0.")[0], ["Dice 2-0 ante Oldham; "])

    def test_probable_xi_that_refers_to_a_lineup_already_described(self):
        home = ["Turner", "Norman", "Jenkins", "Cameron", "Jacob", "Smith", "Brennan", "Adu-Poku", "Crole", "Bamba", "Etete"]
        away = ["Archer", "Hoole", "Boyle", "Stubbs", "Sang", "Berkoe", "Gray", "Turner-Cooke", "McMahon-Brown", "Gbode", "Lloyd"]
        text = ("### Newport\n- **Dibujo:** 4-2-3-1. En la última alineación publicada jugaron Turner; Norman, Jenkins, Cameron y "
                "Jacob; Smith y Brennan; Adu-Poku, Crole y Bamba; y Etete de punta. En Exeter metió a Biggins.\n"
                "- **XI probable (**PROBABLE**):** el de Exeter con pocas variantes. Posible rotación de Smith.\n"
                "### Shrewsbury\n- **Dibujo:** 3-4-1-2. Frente a Swindon jugaron Archer; Hoole, Boyle y Stubbs; Sang (carrilero "
                "derecho) y Berkoe (izquierdo); Gray y Turner-Cooke; McMahon-Brown de mediapunta; y Gbode con Lloyd arriba. [x](https://a.b)\n"
                "- **XI probable (**PROBABLE**):** el de Swindon, con duda en la portería si Archer no está.\n")
        self.assertEqual(rc.probable_xi(text), [[n for n in home if n != "Smith"], away[1:]])
        self.assertTrue(all(isinstance(b, rc.ReferredXI) for b in rc.probable_xi(text)))
        # Sin alineación descrita en su apartado no se inventa ninguna.
        self.assertLess(len(rc.probable_xi("### Newport\n- XI probable: el de Exeter con pocas variantes.\n")[0]), 3)

    def test_absent_banned_and_rival_players_in_the_xi(self):
        self.assertEqual(codes(report(away=AWAY_XI + "; Sikou Niakaté")), [(rc.REVISAR, "BAJA_EN_EL_ONCE")])
        self.assertEqual(codes(report(home=HOME_XI + "; Rodrigo Andrade")), [(rc.REVISAR, "BAJA_EN_EL_ONCE")])
        self.assertEqual(codes(report(away=AWAY_XI + "; Paulo Henrique")), [(rc.GRAVE, "JUGADOR_DEL_RIVAL")])

    def test_absences_listed_under_the_probable_xi_are_not_starters(self):
        # Southampton–Cardiff (2026-12-31): la lista de ausentes bajo el once daba un rojo falso.
        banned = "Detalle oficial de las sanciones: Fran Navarro 3 partidos, 20.000 de multa."
        xi = "**9. XI probable.** Ricardo Horta; João Moutinho; Pau Víctor; Gabri Martínez"
        for absences in ("\n- **Ausentes confirmados:** Fran Navarro (sanción), Sikou Niakaté (lesión)",
                         "\n- Bajas confirmadas, ausentes en ambos XI: Fran Navarro y Sikou Niakaté",
                         ". Ausencias: Fran Navarro (sanción) y Sikou Niakaté (lesión)"):
            with self.subTest(absences):
                self.assertEqual(codes(report(away=xi + absences, extra=banned)), [])
                # Si además lo alinea, sigue avisando.
                self.assertEqual(codes(report(away=xi + "; Fran Navarro" + absences, extra=banned)),
                                 [(rc.GRAVE, "SANCIONADO_EN_EL_ONCE")])
                self.assertEqual(codes(report(away=xi + "; Sikou Niakaté" + absences)), [(rc.REVISAR, "BAJA_EN_EL_ONCE")])

    def test_comments_next_to_the_probable_xi_are_not_starters(self):
        # Al-Qadisiyah–Al Khaleej (2027-01-02): «Kanabah no aparece como titular» contaba a Kanabah como titular.
        banned = "Fran Navarro está suspendido y no juega."
        short = "**XI probable con rol.** Ricardo Horta; João Moutinho; Pau Víctor; Gabri Martínez"
        full = ("**XI probable con rol.** Hornicek; Gómez, Arrey, Lelo; Ricardo Horta, João Moutinho, Gorby, Dorgeles; "
                "Zalazar, Pau Víctor; El Ouazzani")
        notes = (" **Fran Navarro no aparece como titular: está sancionado y cumple suspensión.**",
                 " **Fran Navarro y Sikou Niakaté no aparecen como titulares por sanción y lesión, respectivamente.**",
                 " **No pueden aparecer como titulares Fran Navarro (sancionado) ni Sikou Niakaté.**",
                 " Tampoco está disponible Fran Navarro.", " Baja confirmada de Fran Navarro.",
                 "\n- Fran Navarro: baja por sanción.", "\nNo juegan:\nFran Navarro está suspendido.")
        for xi in (short, full):
            for note in notes:
                with self.subTest(xi=xi[-10:], note=note):
                    self.assertEqual(codes(report(away=f"{xi}.{note}", extra=banned)), [])
                    # El fallo verdadero sigue saliendo: en la lista y dado por sancionado en la misma frase o en otra.
                    wrong = xi.replace("Pau Víctor", "Fran Navarro")
                    self.assertIn((rc.GRAVE, "SANCIONADO_EN_EL_ONCE"), codes(report(away=f"{wrong}.{note}", extra=banned)))
        # Con los once puestos cubiertos da igual cómo se redacte lo que sigue.
        for note in (" Sin sitio hoy para Fran Navarro.", " La grada echará de menos a Fran Navarro."):
            self.assertEqual(codes(report(away=f"{full}.{note}", extra=banned)), [], note)

    def test_one_line_per_player_keeps_every_starter(self):
        # «baja entre centrales», «(duda; no está al 100 %)» o un suplente citado en la descripción no cambian el once.
        text = ("XI probable con rol.\nSegún la previa local, el once es:\n- Hornicek (POR): portero, no es un líbero.\n"
                "- Gómez (LD): Lateral ofensivo. Se incorpora al ataque.\n- Arrey (DFC): titular ante la baja de Sikou Niakaté.\n"
                "- Ricardo Horta (MC): pivote, baja entre centrales.\n- João Moutinho (MC; no está al 100 %): interior.\n"
                "- Fran Navarro / Pau Víctor (DC): referencia.\n")
        self.assertEqual(rc.probable_xi(text)[0][1:],
                         ["Hornicek", "Gómez", "Arrey", "Ricardo Horta", "João Moutinho", "Fran Navarro", "Pau Víctor"])

    def test_report_that_lines_up_a_player_it_calls_banned(self):
        self.assertEqual(codes(report(extra="Detalle oficial de las sanciones: Fran Navarro 3 partidos, 20.000 de multa.")),
                         [(rc.GRAVE, "SANCIONADO_EN_EL_ONCE")])
        self.assertEqual(codes(report(extra="Fran Navarro vuelve tras cumplir sanción.")), [])
        # «Pino está sancionado» no es «no está sancionado».
        doc = json.loads(json.dumps(DOSSIER))
        doc["sides"]["away"]["squad"].append({"name": "Y. Pino"})
        for text, want in (("Pino está sancionado.", 1), ("Pino no está sancionado.", 0)):
            found = rc.check_report(report(away=AWAY_XI + "; Yéremy Pino", extra=text), doc)["avisos"]
            self.assertEqual(sum(n["nivel"] == rc.GRAVE for n in found), want, text)
        self.assertEqual(codes(report(extra="La sanción de Fran Navarro no afecta a este partido.")), [])

    def test_unconfirmed_ban_is_not_a_confirmed_one(self):
        red = [(rc.GRAVE, "SANCIONADO_EN_EL_ONCE")]
        for text in ("## Faltantes críticos\n- **Confirmación oficial de la sanción de Fran Navarro**: No se encontró en las fuentes.",
                     "## Faltantes críticos\n- Confirmación oficial de la sanción de Fran Navarro.",
                     "No se localizó la resolución que zanje la sanción de Fran Navarro.",
                     "Falta confirmar la sanción de Fran Navarro.", "Falta por confirmar si Fran Navarro está sancionado.",
                     "Posible sanción de Fran Navarro.", "Fran Navarro sancionado (NO_VERIFICADO).",
                     "La sanción de Fran Navarro, sin confirmar.", "Sanción de Fran Navarro pendiente de confirmar.",
                     "En octubre jugó sin su ataque titular (Horta y Fran Navarro sancionados tras el derbi)."):
            with self.subTest(text):
                self.assertEqual(codes(report(extra=text)), [])
                # Si en otro sitio la da por segura, el aviso rojo sale.
                self.assertEqual(codes(report(extra=text + "\n\n## Hechos\nFran Navarro está sancionado.")), red)
        for text in ("Fran Navarro está sancionado (CONFIRMADO_OFICIAL).", "Confirmación por el técnico de la sanción de Fran Navarro.",
                     "Fran Navarro está sancionado y no se encontró quién lo sustituye.",
                     "Fran Navarro está sancionado. No se ha confirmado el árbitro.", "Motivo de la sanción de Fran Navarro.",
                     "Con Fran Navarro sancionado, posible debut de Gabri.", "## Faltantes críticos\n- Fran Navarro está sancionado."):
            with self.subTest(text):
                self.assertEqual(codes(report(extra=text)), red)

    def test_banned_namesake_is_only_doubtful(self):
        # Nacional–Once Caldas: el sancionado era Edwin Cardona y el titular, Jorge Cardona, del otro equipo.
        doc = json.loads(json.dumps(DOSSIER))
        doc["sides"]["home"]["squad"].append({"name": "E. Navarro"})

        def run(text):
            return [n["nivel"] for n in rc.check_report(report(extra=text), doc)["avisos"]]

        self.assertEqual(run("Navarro está sancionado."), [rc.DUDOSO])
        self.assertEqual(run("Edu Navarro está sancionado."), [])
        self.assertEqual(run("Fran Navarro está sancionado."), [rc.GRAVE])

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
        # Una negación de otra frase o cláusula no tapa la afirmación.
        self.assertEqual(len(run("El Braga no presiona arriba, cede el balón y sale a la contra.")), 1)
        result = rc.check_report(report(extra="El Braga cede el balón."), doc)
        lines = "\n".join(rc.brief_lines({**result, "semaforo": "AMARILLO"}))
        self.assertIn("Aclaración para el analista final", lines)
        self.assertIn("No des ese guion por hecho", lines)
        for ok in ("El Braga domina la posesión.", "El Braga cede el balón cuando va por delante.",
                   "El Braga sale jugando ante un rival que cederá posesión.",
                   # Caso real: Beitar Jerusalem–Bnei Sakhnin, 2026-12-29.
                   "El Braga avanza configurando una estructura 3+1 más cauta sin ceder la iniciativa.",
                   "El Braga cede la iniciativa.", "El Braga compite sin ceder el balón.",
                   "El Braga no quiere ceder la pelota.", "El Braga nunca cede la posesión.",
                   "El Marítimo cede el balón."):  # del Marítimo no hay datos de posesión
            self.assertEqual(run(ok), [], ok)

    def test_brief_explains_doubts_and_what_was_not_checked(self):
        links = {"total": 5, "abren": 5, "no_existen": [], "sin_comprobar": 0}

        def brief(text, enlaces=links, dossier=DOSSIER):
            result = rc.check_report(text, dossier)
            return "\n".join(rc.brief_lines({**result, "enlaces": enlaces,
                                             "semaforo": rc.level(result["avisos"], result["comprobado"])}))

        self.assertNotIn("Sin comprobar por el revisor", brief(report()))
        doubt = brief(report(extra="Solo el Santa Clara 2-2 (19’ y 21’) no encaja."))
        self.assertIn("SOLO DUDOSOS", doubt)
        self.assertIn("**Qué hacer:** Puede ser una falsa alarma: contrástalo con la ficha", doubt)
        self.assertNotIn("falsa alarma", brief(report(away=AWAY_XI + "; Paulo Henrique")))
        self.assertIn("No se pudo leer el once probable de SC Braga:", brief(report(away="Sin once.")))
        self.assertIn("de Maritimo ni el de SC Braga", brief(report(home="", away="")))
        self.assertIn("No se comprobó si los enlaces", brief(report(), None))
        self.assertIn("no trae enlaces", brief(report(), {**links, "total": 0}))
        self.assertIn("2 de 5 enlaces no se pudieron abrir", brief(report(), {**links, "sin_comprobar": 2}))
        self.assertIn("No se comprobó si los enlaces", brief(report(), None, None))  # tampoco hay ficha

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
