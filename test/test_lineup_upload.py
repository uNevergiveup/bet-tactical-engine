import json
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import prematch_hour_batch as hb
from bet_engine.context import lineup_upload as lu
from bet_engine.context.lineup_manager import load_and_validate_manual_lineup_file

NOW = datetime(2026, 12, 5, 19, 30, tzinfo=timezone.utc)
HOME = ["Ana Alba", "Bea Bravo", "Caro Cano", "Dani Duran", "Eva Espino", "Fede Fuentes", "Gael Galan", "Hugo Haro",
        "Ivan Iglesias", "Joel Jurado", "Karl Kilian", "Leo Lozano", "Marc Mendez", "Nico Navas"]
AWAY = ["Otto Ochoa", "Pau Pardo", "Quim Quiroga", "Raul Robles", "Saul Salas", "Toni Tejada", "Unai Urrutia",
        "Victor Vidal", "Walter Weiss", "Xavi Ximenez", "Yago Yague", "Zeus Zapata", "Aitor Arana", "Borja Bueno"]
ROW = {"fixture_id": 77, "bwin_event_id": "e77", "home": "Local FC", "away": "Visita CF",
       "kickoff_utc": "2026-12-05T20:30:00+00:00"}
DOSSIER = {"sides": {"home": {"squad": [{"id": 100 + i, "name": n} for i, n in enumerate(HOME)]},
                     "away": {"squad": [{"id": 200 + i, "name": n} for i, n in enumerate(AWAY)]}}}


def players(base, names):
    return [{"id": base + i, "nombre": n} for i, n in enumerate(names)]


class LineupUploadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.packet = self.dir / "packet"
        (self.packet / "events/77").mkdir(parents=True)

    def read(self, home, away, extra=(), now=NOW, **kw):
        path = self.dir / "pegado.txt"
        path.write_text("\n".join(["Local FC", *home, *extra, "Visita CF", *away]), encoding="utf-8")
        return lu.read_upload(row=ROW, dossier=DOSSIER, images=[], text_file=path, now=now, **kw)

    def confirm(self, now=NOW, **changes):
        path = self.dir / "pegado.txt"
        path.write_text("texto", encoding="utf-8")
        doc = {"oficial": True, "fuente": "SofaScore", "formacion": {"local": "4-3-3", "visitante": None},
               "local": players(100, HOME[:11]), "visitante": players(200, AWAY[:11]), **changes}
        return lu.confirm_upload(packet=self.packet, row=ROW, dossier=DOSSIER, doc=doc, images=[], text_file=path, now=now)

    def codes(self, data):
        return [n["codigo"] for n in data["avisos"]]

    def test_read_complete_writes_nothing(self):
        data = self.read(HOME[:11], AWAY[:11])
        self.assertEqual((data["estado"], data["avisos"], data["no_reconocidos"]), ("LISTO", [], []))
        self.assertEqual(data["local"]["jugadores"], players(100, HOME[:11]))
        self.assertEqual(data["partido"]["minutos_para_inicio"], 60)
        self.assertEqual(list((self.packet / "events/77").iterdir()), [])

    def test_read_suggests_the_unknown_name_for_the_short_team(self):
        data = self.read(HOME[:10], AWAY[:11], extra=["21 M. Flores"])
        self.assertEqual((data["estado"], self.codes(data)), ("REVISAR", ["FALTAN_NOMBRES"]))
        self.assertEqual(data["no_reconocidos"], [{"texto": "21 M. Flores", "nombre": "M. Flores", "lado": "local"}])

    def test_read_probable_other_match_and_late(self):
        probable = self.read(HOME[:11], AWAY[:11], extra=["Alineaciones probables"])
        self.assertEqual((probable["estado"], probable["parece_probable"]), ("REVISAR", True))
        other = self.read(["Uno Perez", "Dos Gomez", "Tres Lopez"], ["Cuatro Ruiz"])
        self.assertEqual((other["estado"], self.codes(other)), ("NO_VALE", ["OTRO_PARTIDO"]))
        late = self.read(HOME[:11], AWAY[:11], now=datetime(2026, 12, 5, 20, 26, tzinfo=timezone.utc))
        self.assertEqual((late["estado"], self.codes(late)), ("NO_VALE", ["SIN_TIEMPO"]))
        begun = self.read(HOME[:11], AWAY[:11], now=datetime(2026, 12, 5, 20, 30, tzinfo=timezone.utc))
        self.assertEqual(self.codes(begun), ["PARTIDO_EMPEZADO"])

    def test_files_are_checked(self):
        fake = self.dir / "captura.png"
        fake.write_bytes(b"no soy una imagen")
        self.assertEqual(lu.check_files([fake], None)["codigo"], "ARCHIVO_NO_VALIDO")
        self.assertEqual(lu.check_files([], None)["codigo"], "ARCHIVO_NO_VALIDO")
        fake.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.assertIsNone(lu.check_files([fake], None))
        self.assertEqual(lu.check_files([fake] * 5, None)["codigo"], "ARCHIVO_NO_VALIDO")
        self.assertEqual(lu.check_files([fake], fake)["codigo"], "ARCHIVO_NO_VALIDO")

    def test_confirm_saves_a_file_the_refresh_accepts(self):
        home = players(100, HOME[:10]) + [{"id": None, "nombre": "M. Flores"}]
        data = self.confirm(local=home)
        self.assertEqual((data["estado"], data["enlazados"], data["sin_enlazar"]),
                         ("GUARDADA", 21, ["Local FC: M. Flores"]))
        loaded = load_and_validate_manual_lineup_file(
            Path(data["archivo"]), expected_fixture_id=77, expected_event_id="e77", expected_home_name="Local FC",
            expected_away_name="Visita CF", kickoff_utc=ROW["kickoff_utc"], now_utc=NOW)
        self.assertTrue(loaded["confirmed_complete_22"])
        self.assertTrue(Path(loaded["screenshots"][0]["path"]).is_file())
        with redirect_stdout(StringIO()):
            self.assertEqual(hb._auto_manual_lineup(self.packet, 77), Path(data["archivo"]))

    def test_typed_name_is_linked_to_the_squad(self):
        home = players(100, HOME[:10]) + [{"id": None, "nombre": "K. Kilian"}]
        self.assertEqual(self.confirm(local=home)["enlazados"], 22)

    def test_confirm_rejects_without_writing(self):
        ten = players(100, HOME[:10])
        for code, changes in (
            ("NO_ES_OFICIAL", {"oficial": False}), ("FALTA_FUENTE", {"fuente": ""}),
            ("FALTAN_NOMBRES", {"local": ten}), ("SOBRAN_NOMBRES", {"local": players(100, HOME[:12])}),
            ("JUGADOR_REPETIDO", {"local": ten + [ten[0]]}),
            ("JUGADOR_DE_OTRO_EQUIPO", {"local": ten + [{"id": 200, "nombre": AWAY[0]}]}),
            ("CONFIRMACION_NO_VALIDA", {"local": ten + [{"id": None, "nombre": " "}]}),
            ("CONFIRMACION_NO_VALIDA", {"local": None}),
        ):
            with self.subTest(code=code, changes=list(changes)):
                data = self.confirm(**changes)
                self.assertEqual((data["estado"], self.codes(data)), ("NO_GUARDADA", [code]))
        self.assertEqual(self.codes(self.confirm(now=datetime(2026, 12, 5, 21, 0, tzinfo=timezone.utc))),
                         ["PARTIDO_EMPEZADO"])
        self.assertEqual(list((self.packet / "events/77").iterdir()), [])


class UploadedVersusApiTest(unittest.TestCase):
    """Con un once subido, la API solo lo sustituye si publica los dos completos."""

    def run_refresh(self, api, lead=40):
        uploaded = {"confirmed_complete_22": True, "source_manual": {"path": "x"}, "who": "usuario"}
        steps = mock.Mock(StepError=RuntimeError)
        steps._load_current_lineup_refresh.return_value = uploaded
        args = Namespace(manual_lineups_json=None, confirm_external=True)
        with mock.patch.object(hb, "_lead", return_value=lead), redirect_stdout(StringIO()), \
                mock.patch.object(hb, "_api_lineup", **api) as call:
            return hb._refresh_lineup(steps, args, Path("."), Path("."), {"fixture_id": 77}, [], NOW, Path("l.json")), call

    def test_api_wins_only_when_complete(self):
        official = {"confirmed_complete_22": True, "who": "api"}
        self.assertEqual(self.run_refresh({"return_value": official})[0]["who"], "api")
        self.assertEqual(self.run_refresh({"return_value": None})[0]["who"], "usuario")
        self.assertEqual(self.run_refresh({"side_effect": ValueError("caída")})[0]["who"], "usuario")
        lineup, call = self.run_refresh({"return_value": official}, lead=120)
        self.assertEqual(lineup["who"], "usuario")
        call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
