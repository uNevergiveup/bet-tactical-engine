"""Tests offline de YoSports (Kambi): catálogo, cruce con API-Football y cuotas."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import scraper_yosports as sy
import yosports_bwin_dialect as dialect
import yosports_discovery as yd
import yosports_kambi as yk

SEEN = "2026-12-09T10:00:00+00:00"


def kambi_event(eid=1028943172, home="Arsenal", away="Real Madrid", start="2026-12-09T20:00:00Z",
                path=(("Fútbol", "Football", "football"), ("Champions League", "Champions League", "champions_league")),
                state="NOT_STARTED"):
    return {"id": eid, "name": f"{home} - {away}", "englishName": f"{home} - {away}", "homeName": home,
            "awayName": away, "start": start, "sport": "FOOTBALL", "state": state, "groupId": 1,
            "path": [{"id": i, "name": n, "englishName": e, "termKey": k} for i, (n, e, k) in enumerate(path)]}


LISTVIEW = {"events": [
    {"event": kambi_event(), "betOffers": []},
    {"event": kambi_event(1029668942, "Elche", "Sevilla", "2026-12-11T20:00:00Z",
                          (("Fútbol", "Football", "football"), ("España", "Spain", "spain"),
                           ("La Liga", "La Liga", "la_liga")))},
    {"event": kambi_event(1000000001, "Arsenal", "Real Madrid", "2026-12-09T19:00:00Z", state="STARTED")},
]}

BETOFFER = {
    "events": [kambi_event()],
    "betOffers": [
        {"id": 1, "eventId": 1028943172, "criterion": {"id": 10, "label": "Resultado Final", "englishLabel": "Full Time"},
         "betOfferType": {"englishName": "Match"},
         "outcomes": [{"id": 11, "label": "Arsenal", "odds": 2250, "status": "OPEN", "type": "OT_ONE"},
                      {"id": 12, "label": "Empate", "odds": 3750, "status": "OPEN", "type": "OT_CROSS"},
                      {"id": 13, "label": "Real Madrid", "odds": 2950, "status": "OPEN", "type": "OT_TWO"}]},
        {"id": 2, "eventId": 1028943172, "criterion": {"label": "Total de goles", "englishLabel": "Total Goals"},
         "betOfferType": {"englishName": "Over/Under"},
         "outcomes": [{"id": 21, "label": "Más de", "englishLabel": "Over", "line": 3500, "odds": 2350, "status": "OPEN",
                       "type": "OT_OVER"},
                      {"id": 22, "label": "Menos de", "englishLabel": "Under", "line": 3500, "odds": 1600,
                       "status": "OPEN", "type": "OT_UNDER"}]},
        {"id": 3, "eventId": 1028943172, "criterion": {"label": "Hándicap", "englishLabel": "Handicap"},
         "betOfferType": {"englishName": "Handicap"},
         "outcomes": [{"id": 31, "label": "Arsenal", "line": -1500, "odds": 3900, "status": "OPEN", "type": "OT_ONE"},
                      {"id": 32, "label": "Real Madrid", "line": 1500, "odds": 1210, "status": "OPEN", "type": "OT_TWO"}]},
        {"id": 4, "eventId": 1028943172, "criterion": {"label": "Tiros a puerta del jugador",
                                                        "englishLabel": "Player's shots on target (Settled using Opta data)"},
         "betOfferType": {"englishName": "Player Occurrence Line"},
         "outcomes": [{"id": 41, "label": "Más de", "participant": "Bukayo Saka", "line": 1500, "odds": 2100,
                       "status": "OPEN", "type": "OT_OVER"},
                      {"id": 42, "label": "Menos de", "participant": "Bukayo Saka", "line": 1500, "odds": 1650,
                       "status": "SUSPENDED"}]},
        {"id": 5, "eventId": 1028943172, "suspended": True, "criterion": {"label": "Córners"}, "outcomes": []},
        {"id": 6, "eventId": 999, "criterion": {"label": "Otro partido"}, "outcomes": []},
    ],
}


def fixture(**kw):
    base = {"fixture_id": 1, "home": "Arsenal", "away": "Real Madrid", "league": "UEFA Champions League",
            "country": "World", "gender": "M", "category_status": "ELIGIBLE",
            "kickoff_madrid": "2026-12-09T21:00:00+01:00"}
    return {**base, **kw}


class KambiParsingTests(unittest.TestCase):
    def test_urls(self):
        self.assertEqual(yk.event_id_from_url("https://www.yosports.es/#/event/1028943172"), "1028943172")
        self.assertEqual(yk.event_id_from_url("https://www.yosports.es/#event/1028943188/tab/all/tarjetas"),
                         "1028943188")
        self.assertIsNone(yk.event_id_from_url("https://www.bwin.es/#/event/1028943172"))
        base = "https://eu.offering-api.kambicdn.com/offering/v2018/yosportses/"
        self.assertTrue(yk.is_listview_url(base + "listView/football/all/all/all/matches.json?lang=es_ES"))
        self.assertTrue(yk.is_listview_url(base + "listView/football/spain/la_liga.json"))
        self.assertFalse(yk.is_listview_url("https://www.yosports.es/listView/football.json"))
        self.assertEqual(yk.betoffer_event_id(base + "betoffer/event/42.json?includeParticipants=true"), "42")
        # El mercado principal de la portada (range_size=1) no es una captura completa.
        self.assertIsNone(yk.betoffer_event_id(base + "betoffer/event/42.json?range_size=1"))

    def test_catalog(self):
        catalog = yk.catalog_from_payloads([("u", LISTVIEW, SEEN), ("u2", LISTVIEW, SEEN)])
        self.assertEqual(len(catalog), 3)
        elche = next(r for r in catalog if r["event_id"] == "1029668942")
        self.assertEqual((elche["country"], elche["competition"]), ("España", "La Liga"))
        self.assertEqual(elche["start_madrid"], "2026-12-11T21:00:00+01:00")
        self.assertEqual(elche["yosports_url"], "https://www.yosports.es/#/event/1029668942")
        self.assertEqual(len(yk.filter_catalog_by_date(catalog, "2026-12-09")), 2)
        self.assertEqual(len(yk.filter_catalog_by_date(catalog, "2026-12-11")), 1)

    def test_odds_rows(self):
        rows, metrics = yk.odds_rows(BETOFFER, "1028943172")
        sel = {(r["mercado"], r["seleccion"]): r["cuota"] for r in rows}
        self.assertEqual(sel[("Resultado Final", "Arsenal")], "2.25")
        self.assertEqual(sel[("Total de goles", "Más de 3.5")], "2.35")
        self.assertEqual(sel[("Hándicap", "Arsenal -1.5")], "3.90")
        self.assertEqual(sel[("Hándicap", "Real Madrid +1.5")], "1.21")
        self.assertEqual(sel[("Tiros a puerta del jugador", "Bukayo Saka Más de 1.5")], "2.10")
        self.assertEqual(len(rows), 8)
        self.assertEqual(metrics, {"bet_offers": 5, "bet_offers_other_event": 1, "suspended_offers": 1,
                                   "outcomes_closed_or_without_price": 1})


class DiscoveryTests(unittest.TestCase):
    catalog = yk.catalog_from_payloads([("u", LISTVIEW, SEEN)])

    def test_verified_with_absolute_time(self):
        row = yd.summarize(fixture(), yd.match_catalog(fixture(), self.catalog))
        self.assertEqual(row["status"], "IDENTITY_VERIFIED_AUTOMATICALLY")
        self.assertEqual(row["yosports_event_id"], "1028943172")
        self.assertEqual(row["kickoff_difference_minutes"], 0.0)

    def test_live_event_ignored_and_kickoff_mismatch(self):
        f = fixture(kickoff_madrid="2026-12-09T18:00:00+01:00")
        row = yd.summarize(f, yd.match_catalog(f, self.catalog))
        self.assertEqual(row["yosports_event_id"], "1028943172")  # el STARTED no compite
        self.assertEqual(row["status"], "EVENT_REQUIRES_REVIEW")
        self.assertEqual(row["identity_status"], "KICKOFF_MISMATCH_REVIEW")

    def test_reversed_teams_and_women_not_matched(self):
        self.assertEqual(yd.match_catalog(fixture(home="Real Madrid", away="Arsenal"), self.catalog), [])
        women = fixture(gender="F", home="Arsenal W", away="Real Madrid W")
        row = yd.summarize(women, yd.match_catalog(women, self.catalog))
        self.assertNotEqual(row["status"], "IDENTITY_VERIFIED_AUTOMATICALLY")

    def test_not_found(self):
        row = yd.summarize(fixture(home="Getafe", away="Osasuna"),
                           yd.match_catalog(fixture(home="Getafe", away="Osasuna"), self.catalog))
        self.assertEqual(row["status"], "NOT_FOUND_IN_SCANNED_PAGES")

    @staticmethod
    def _entry(eid, home, away, start_utc, path, competition, country=""):
        return {"event_id": eid, "event_url": yk.event_url(eid), "name": f"{home} - {away}",
                "english_name": f"{home} - {away}", "home": home, "away": away, "start_utc": start_utc,
                "start_madrid": start_utc, "state": "NOT_STARTED", "competition": competition,
                "competition_english": competition, "country": country, "path_term_keys": path,
                "text": f"{home} - {away} | {' / '.join(path)}"}

    def test_country_corroborates_renamed_league(self):
        # Kambi "Liga Dimayor" frente a API-Football "Primera A": el país del path corrobora.
        e = self._entry("1030079412", "Atlético Nacional S.A", "Once Caldas Manizales", "2026-12-10T00:30:00+00:00",
                        ["football", "colombia", "liga_betplay_dimayor"], "Liga Dimayor", "Colombia")
        f = fixture(home="Atletico Nacional", away="Once Caldas", league="Primera A", country="Colombia",
                    kickoff_madrid="2026-12-10T01:30:00+01:00")
        row = yd.summarize(f, yd.match_catalog(f, [e]))
        self.assertEqual(row["status"], "IDENTITY_VERIFIED_AUTOMATICALLY")
        # otro país en el path no corrobora
        e2 = {**e, "path_term_keys": ["football", "peru", "liga_1"]}
        self.assertEqual(yd.summarize(f, yd.match_catalog(f, [e2]))["status"], "EVENT_REQUIRES_REVIEW")

    def test_international_needs_exact_time(self):
        e = self._entry("1030062027", "Perú", "Panamá", "2026-12-09T23:00:00+00:00",
                        ["football", "international_friendly_matches"], "Amistosos Internacionales")
        f = fixture(home="Peru", away="Panama", league="Friendlies", country="World",
                    kickoff_madrid="2026-12-10T00:00:00+01:00")
        self.assertEqual(yd.summarize(f, yd.match_catalog(f, [e]))["status"], "IDENTITY_VERIFIED_AUTOMATICALLY")
        late = fixture(home="Peru", away="Panama", league="Friendlies", country="World",
                       kickoff_madrid="2026-12-10T00:10:00+01:00")
        self.assertEqual(yd.summarize(late, yd.match_catalog(late, [e]))["status"], "EVENT_REQUIRES_REVIEW")

    def test_women_with_country(self):
        e = self._entry("1029560813", "Sevilla (F)", "Granada CF (F)", "2026-12-09T19:00:00+00:00",
                        ["football", "spain", "liga_f"], "Liga F", "España")
        f = fixture(home="Sevilla W", away="Granada", league="Primera División Femenina", country="Spain",
                    gender="F", kickoff_madrid="2026-12-09T20:00:00+01:00")
        self.assertEqual(yd.summarize(f, yd.match_catalog(f, [e]))["status"], "IDENTITY_VERIFIED_AUTOMATICALLY")

    def test_manual_link(self):
        e = self._entry("1030108380", "Azam FC", "Mashujaa FC", "2026-12-09T16:00:00+00:00",
                        ["football", "tanzania", "premier_league"], "Premier League", "Tanzania")
        f = fixture(fixture_id=7, home="Azam", away="Mashujaa", league="Ligi kuu Bara", country="Tanzania",
                    kickoff_madrid="2026-12-09T17:00:00+01:00")
        row = yd.verify_manual_link(f, e)
        self.assertEqual(row["status"], "IDENTITY_VERIFIED_AUTOMATICALLY")
        self.assertEqual(row["identity_status"], "MANUAL_LINK_VERIFIED_ONLINE")
        self.assertEqual(row["yosports_event_id"], "1030108380")
        wrong = yd.verify_manual_link(fixture(fixture_id=7, home="Simba", away="Yanga", country="Tanzania",
                                              kickoff_madrid="2026-12-09T17:00:00+01:00"), e)
        self.assertEqual(wrong["status"], "MANUAL_LINK_REJECTED")
        later = yd.verify_manual_link({**f, "kickoff_madrid": "2026-12-11T17:00:00+01:00"}, e)
        self.assertEqual(later["status"], "MANUAL_LINK_REJECTED")
        self.assertIsNone(later["yosports_event_id"])

    def test_manual_link_similar_names(self):
        # Yo Sports quita las formas de club que API-Football conserva (FC, FK...).
        e = self._entry("1030200001", "Iberia 1999", "Crvena Zvezda", "2026-12-10T15:00:00+00:00",
                        ["football", "champions_league"], "Champions League")
        f = fixture(fixture_id=8, home="FC Iberia 1999", away="FK Crvena Zvezda", league="UEFA Champions League",
                    country="World", kickoff_madrid="2026-12-10T16:00:00+01:00")
        row = yd.verify_manual_link(f, e)
        self.assertEqual(row["status"], "IDENTITY_VERIFIED_AUTOMATICALLY", row["manual_link_problems"])
        self.assertEqual(row["yosports_event_id"], "1030200001")
        # Misma hora pero otros equipos parecidos: sigue rechazando y lo explica.
        other = yd.verify_manual_link({**f, "home": "FC Dinamo Tbilisi"}, e)
        self.assertEqual(other["status"], "MANUAL_LINK_REJECTED")
        self.assertIn("los equipos no coinciden", other["manual_link_problems"][0])
        self.assertIn("Dinamo Tbilisi", other["manual_link_problems"][0])
        swapped = yd.verify_manual_link({**f, "home": "FK Crvena Zvezda", "away": "FC Iberia 1999"}, e)
        self.assertEqual(swapped["status"], "MANUAL_LINK_REJECTED")
        self.assertIn("invertidos", swapped["manual_link_problems"][0])

    def test_manual_link_acronym_and_one_side_anchor(self):
        # Sigla exacta (ABB = Academia del Balompie Boliviano) + mismo inicio.
        e_abb = self._entry("1030090927", "Academia del Balompie Boliviano", "Nacional Potosí",
                            "2026-12-12T19:00:00+00:00", ["football", "bolivia", "liga_profesional_bolivia"],
                            "Liga Profesional Bolivia", "Bolivia")
        f_abb = fixture(fixture_id=1654203, home="ABB", away="Nacional Potosí", league="Primera División",
                        country="Bolivia", kickoff_madrid="2026-12-12T20:00:00+01:00")
        row_abb = yd.verify_manual_link(f_abb, e_abb)
        self.assertEqual(row_abb["status"], "IDENTITY_VERIFIED_AUTOMATICALLY", row_abb["manual_link_problems"])

        # Un equipo idéntico en el mismo lado + misma hora + mismo país doméstico: acepta nombre institucional distinto.
        e_dom = self._entry("1030999001", "Club Ejemplo Local", "Nombre Comercial Visitante",
                            "2026-12-12T16:00:00+00:00", ["football", "morocco", "botola"],
                            "Botola", "Marruecos")
        e_dom["country_english"] = "Morocco"
        f_dom = fixture(fixture_id=9901, home="Club Ejemplo Local", away="Otro Alias Oficial",
                        league="Botola Pro", country="Morocco", kickoff_madrid="2026-12-12T17:00:00+01:00")
        row_dom = yd.verify_manual_link(f_dom, e_dom)
        self.assertEqual(row_dom["status"], "IDENTITY_VERIFIED_AUTOMATICALLY", row_dom["manual_link_problems"])

        # Pero sigue rechazando si hay conflicto de filial/juvenil o país distinto o diferente hora.
        e_u19 = {**e_dom, "away": "Otro Alias U19"}
        self.assertEqual(yd.verify_manual_link(f_dom, e_u19)["status"], "MANUAL_LINK_REJECTED")
        e_other_country = {**e_dom, "country": "Egipto", "country_english": "Egypt",
                           "path_term_keys": ["football", "egypt", "premier_league"]}
        self.assertEqual(yd.verify_manual_link(f_dom, e_other_country)["status"], "MANUAL_LINK_REJECTED")
        f_late = {**f_dom, "kickoff_madrid": "2026-12-12T18:00:00+01:00"}
        self.assertEqual(yd.verify_manual_link(f_late, e_dom)["status"], "MANUAL_LINK_REJECTED")

    def test_manual_team_aliases_registry_and_lookalikes(self):
        sim = yd.manual_team_similarity
        for api, yo in [("Masr", "ZED FC"), ("Hassania Agadir", "HUSA Agadir"),
                        ("CR Khemis Zemamra", "Renaissance Zemamra"), ("Gaziantep FK", "Gaziantep B.B.")]:
            self.assertGreaterEqual(sim(api, yo), yd.MANUAL_NAME_THRESHOLD, (api, yo))
        for api, yo in [("Real Madrid", "Atletico Madrid"), ("Bochum", "Bochum B"), ("Masr", "Zamalek")]:
            self.assertLess(sim(api, yo), yd.MANUAL_NAME_THRESHOLD, (api, yo))

    def test_manual_team_similarity(self):
        sim = yd.manual_team_similarity
        for api, yo in [("FK Crvena Zvezda", "Crvena Zvezda"), ("Atletico Madrid", "Atlético de Madrid"),
                        ("Bayern München", "Bayern Munich"), ("1. FC Köln", "Colonia"),
                        ("Sporting CP", "Sporting Lisboa"), ("Gaziantep FK", "Gaziantep B.B."),
                        ("Ferencvarosi TC", "Ferencváros"),
                        ("Slavia Praha", "Slavia Praga"), ("FK Partizan", "Partizan Belgrado"),
                        ("FC Nordsjaelland", "FC Nordsjælland"), ("HNK Hajduk Split", "Hajduk Split"),
                        ("Bodo/Glimt", "Bodø/Glimt"), ("Aalborg", "AaB Ålborg"), ("Malmo FF", "Malmö FF"),
                        ("Brondby", "Brøndby IF"), ("Lodz", "ŁKS Łódź"),
                        ("ABB", "Academia del Balompie Boliviano"), ("PSV", "Philips Sport Vereniging")]:
            self.assertGreaterEqual(sim(api, yo), yd.MANUAL_NAME_THRESHOLD, (api, yo))
        for api, yo in [("Real Madrid", "Real Betis"), ("Manchester United", "Manchester City"),
                        ("Barcelona", "Barcelona B"), ("Crvena Zvezda", "Crvena Zvezda U19"),
                        ("Dinamo Zagreb", "Dinamo Kiev"), ("Simba", "Azam FC"),
                        ("Borussia Dortmund", "Borussia Mönchengladbach"), ("Sevilla", "Sevilla (F)")]:
            self.assertLess(sim(api, yo), yd.MANUAL_NAME_THRESHOLD, (api, yo))

    def test_country_term_key(self):
        self.assertEqual(yd.country_term_key("England"), "england")
        self.assertEqual(yd.country_term_key("Saudi Arabia"), "saudi_arabia")
        self.assertEqual(yd.country_term_key("USA"), "usa")
        self.assertEqual(yd.country_term_key("World"), "")

    def test_reports(self):
        with tempfile.TemporaryDirectory() as td:
            row = yd.summarize(fixture(), yd.match_catalog(fixture(), self.catalog))
            yd.write_reports(Path(td), {"generated_at_utc": SEEN, "catalog_observed": self.catalog,
                                        "matches": [row], "date_filter": "2026-12-09"})
            data = json.loads((Path(td) / "yosports_discovery.json").read_text())
            self.assertEqual(data["matches"][0]["yosports_event_id"], "1028943172")
            self.assertIn("1028943172", (Path(td) / "yosports_discovery.csv").read_text(encoding="utf-8-sig"))


class ScraperOutputTests(unittest.TestCase):
    def test_txt_and_json(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(sy, "OUTPUT_DIR_SCRAPER", Path(td) / "scrapers"):
                inputs, diag, _ = sy.rutas_salida_evento("1028943172")
            self.assertEqual(inputs, (Path(td) / "yosports/matches/1028943172/inputs").resolve())
            rows, metrics = yk.odds_rows(BETOFFER, "1028943172")
            txt, jpath, n, _ = sy.guardar(rows, yk.event_header(BETOFFER, "1028943172"), "1028943172",
                                       yk.event_url(1028943172), SEEN, metrics, inputs, "cuotas_yosports_1028943172")
            text = txt.read_text(encoding="utf-8")
            self.assertIn("YOSPORTS - CUOTAS", text)
            self.assertIn("Partido: Arsenal vs Real Madrid", text)
            self.assertIn("MERCADO: Total de goles | Tiempo reglamentario\nMás de 3,5 : 2.35", text)
            self.assertIn("MERCADO: Resultado del partido | Tiempo reglamentario\nArsenal : 2.25\nX : 3.75", text)
            self.assertEqual(n, 4)
            data = json.loads(jpath.read_text(encoding="utf-8"))
            self.assertEqual(data["start_utc"], "2026-12-09T20:00:00+00:00")
            self.assertEqual(data["competition"], "Champions League")
            self.assertEqual(len(data["rows"]), 8)
            self.assertEqual(data["metrics"]["dialecto_bwin"]["translated"], 8)


class DialectTests(unittest.TestCase):
    def tr(self, **row):
        base = {"mercado": "M", "seleccion": "S", "linea": None, "participante": "", "seleccion_en": ""}
        return dialect.translate_row({**base, **row}, "Arsenal", "Real Madrid")

    def test_result_and_totals(self):
        self.assertEqual(self.tr(mercado_en="Full Time", outcome_type="OT_CROSS"),
                         ("Resultado del partido | Tiempo reglamentario", "X"))
        self.assertEqual(self.tr(mercado_en="Total Goals - 1st Half", outcome_type="OT_UNDER", linea=1.5),
                         ("Total de goles | 1ª parte", "Menos de 1,5"))
        self.assertEqual(self.tr(mercado_en="Total Corners by Real Madrid", outcome_type="OT_OVER", linea=4.5),
                         ("Real Madrid - Total de córners | Tiempo reglamentario", "Más de 4,5"))
        self.assertEqual(self.tr(mercado_en="Double Chance", outcome_type="OT_CROSS_OR_TWO"),
                         ("Doble oportunidad | Tiempo reglamentario", "X o Real Madrid"))

    def test_handicaps(self):
        self.assertEqual(self.tr(mercado_en="3-Way Handicap", outcome_type="OT_CROSS", linea=-1.0),
                         ("Hándicap 1X2 (-1) - Tiempo reglamentario", "Hándicap empate - Arsenal (-1)"))
        self.assertEqual(self.tr(mercado_en="3-Way Handicap", outcome_type="OT_TWO", linea=-1.0),
                         ("Hándicap 1X2 (-1) - Tiempo reglamentario", "Real Madrid 1"))
        self.assertEqual(self.tr(mercado_en="Handicap", outcome_type="OT_TWO", linea=1.5),
                         ("Hándicap 1-2 (-1,5)", "Real Madrid (1,5)"))
        self.assertIsNone(self.tr(mercado_en="Handicap", outcome_type="OT_ONE", linea=-1.25))

    def test_players_and_counts(self):
        self.assertEqual(self.tr(mercado_en="To Score", outcome_type="OT_YES", participante="Saka", linea=1.0),
                         ("Goleadores | Un solo gol (Cualquier momento)", "Saka"))
        self.assertEqual(self.tr(mercado_en="Player's shots on target (Settled using Opta data)",
                                 outcome_type="OT_OVER", participante="Saka", linea=1.5),
                         ("Jugador - Total de tiros a portería (2+)", "Saka"))
        self.assertIsNone(self.tr(mercado_en="Player's shots on target (Settled using Opta data)",
                                  outcome_type="OT_UNDER", participante="Saka", linea=1.5))
        self.assertEqual(self.tr(mercado_en="Total Shots on Target (Settled using Opta data)",
                                 outcome_type="OT_OVER", linea=8.5),
                         ("Tiros a portería del partido", "Más de 8,5"))

    def test_counts_both_sides_fouls_saves_cards(self):
        # Conteos de Opta: los dos lados del Más/Menos, para quitar el margen del propio mercado.
        self.assertEqual(self.tr(mercado_en="Total Shots by Arsenal (Settled using Opta data)",
                                 outcome_type="OT_UNDER", linea=14.5), ("Arsenal: Tiros", "Menos de 14,5"))
        self.assertEqual(self.tr(mercado_en="Total Shots (Settled using Opta data)", outcome_type="OT_UNDER",
                                 linea=27.5), ("Tiros del partido", "Menos de 27,5"))
        self.assertEqual(self.tr(mercado_en="Total Shots on Target by Real Madrid (Settled using Opta data)",
                                 outcome_type="OT_UNDER", linea=4.5),
                         ("Real Madrid: Tiros a portería", "Menos de 4,5"))
        self.assertEqual(self.tr(mercado_en="Total Fouls conceded by Arsenal (Settled using Opta data)",
                                 outcome_type="OT_OVER", linea=10.5), ("Arsenal: Faltas", "Más de 10,5"))
        self.assertEqual(self.tr(mercado_en="Total Fouls conceded (Settled using Opta data)",
                                 outcome_type="OT_OVER", linea=22.5), ("Faltas del partido", "Más de 22,5"))
        self.assertEqual(self.tr(mercado_en="Total Offsides (Settled using Opta data)", outcome_type="OT_OVER",
                                 linea=3.5), ("Fueras de juego del partido", "Más de 3,5"))
        self.assertEqual(self.tr(mercado_en="Goalkeeper Saves - Arsenal (Settled using Opta data)",
                                 outcome_type="OT_OVER", linea=2.5), ("Arsenal: Paradas del portero", "3+ paradas"))
        self.assertEqual(self.tr(mercado_en="Goalkeeper Saves (Settled using Opta data)",
                                 outcome_type="OT_OVER", linea=5.5), ("Paradas del portero del partido", "6+ paradas"))
        self.assertEqual(self.tr(mercado_en="Player's fouls conceded (Settled using Opta data)",
                                 outcome_type="OT_OVER", participante="Rice", linea=1.5),
                         ("Jugador - Total de faltas (2+)", "Rice"))
        self.assertEqual(self.tr(mercado_en="To Get a Card", outcome_type="OT_YES", participante="Rice", linea=1.0),
                         ("Recibe una tarjeta", "Rice"))
        self.assertIsNone(self.tr(mercado_en="To Get a Red Card", outcome_type="OT_YES", participante="Rice"))

    def test_native_suffix_for_excluded_markets(self):
        rows, stats = dialect.to_bwin_dialect([{"mercado": "Penaltis concedidos", "mercado_en": "Total Penalties Awarded",
                                                "seleccion": "Más de 0.5", "outcome_type": "OT_OVER",
                                                "linea": 0.5, "cuota": "3.10"}], "Arsenal", "Real Madrid")
        self.assertEqual((rows[0]["mercado"], rows[0]["seleccion"]), ("Penaltis concedidos (YoSports)", "Más de 0,5"))
        self.assertEqual(stats, {"translated": 0, "native": 1, "duplicates": 0})

    def test_cards_handicaps_asian_and_team_markets(self):
        # 2026-12-09: tarjetas con el conteo de Bwin (roja = 2), hándicaps 1X2 de córners/tarjetas, total asiático.
        self.assertEqual(self.tr(mercado_en="Total Cards", outcome_type="OT_OVER", linea=4.5),
                         ("Total de tarjetas | Tiempo reglamentario", "Más de 4,5"))
        self.assertEqual(self.tr(mercado_en="Total Cards - Arsenal", outcome_type="OT_UNDER", linea=1.5),
                         ("Arsenal - Total de tarjetas | Tiempo reglamentario", "Menos de 1,5"))
        self.assertEqual(self.tr(mercado_en="Most Cards - 2nd Half", outcome_type="OT_TWO"),
                         ("Más tarjetas | 2ª parte", "Real Madrid"))
        self.assertEqual(self.tr(mercado_en="Corners 3-Way Handicap", outcome_type="OT_TWO", linea=2.0),
                         ("Hándicap de córners 1X2 (2)", "Real Madrid -2"))
        self.assertEqual(self.tr(mercado_en="Cards 3-Way Handicap", outcome_type="OT_CROSS", linea=-1.0),
                         ("Hándicap de tarjetas 1X2 (-1)", "Hándicap empate"))
        self.assertEqual(self.tr(mercado_en="Asian Total - 1st Half", outcome_type="OT_UNDER", linea=1.25),
                         ("Total de goles asiático | 1ª parte", "Menos de 1,25"))
        self.assertEqual(self.tr(mercado_en="Arsenal to Win At Least One Half", outcome_type="OT_NO"),
                         ("Arsenal gana al menos una parte", "No"))
        self.assertEqual(self.tr(mercado_en="Most Shots on Target (Settled using Opta data)", outcome_type="OT_CROSS"),
                         ("Equipo con más tiros a puerta", "X"))
        self.assertEqual(self.tr(mercado_en="Player To Score - 1st Half", outcome_type="OT_YES", participante="Saka",
                                 linea=1.0), ("Goleadores | Marca en la 1ª parte", "Saka"))
        # Excluidos a propósito (frágiles o demasiado específicos).
        for label in ("To Get a Red Card", "To score from a header", "Player To Score 0:00-14:59"):
            self.assertIsNone(self.tr(mercado_en=label, outcome_type="OT_YES", participante="Saka", linea=1.0))

    def test_minute_intervals_do_not_become_full_time_team_totals(self):
        # Antes "Total Goals By Arsenal - 0:00-14:59" salía como total de Arsenal a 90'.
        self.assertEqual(self.tr(mercado_en="Total Goals By Arsenal - 0:00-14:59", outcome_type="OT_OVER", linea=0.5),
                         ("Arsenal - Total de goles entre el 00:00 y el 15:00", "Más de 0,5"))
        self.assertEqual(self.tr(mercado_en="Total Goals - 0:00-4:59", outcome_type="OT_OVER", linea=0.5),
                         ("Total de goles entre el 00:00 y el 05:00", "Más de 0,5"))
        self.assertEqual(self.tr(mercado_en="Interval Winner - 0:00-14:59", outcome_type="OT_CROSS"),
                         ("Equipo que marca más goles entre el min. 00:00 y el 15:00", "X"))
        self.assertIsNone(self.tr(mercado_en="Total Corners Interval - 0:00-4:59", outcome_type="OT_OVER", linea=0.5))

    def test_head_to_head_titles_are_per_pair(self):
        def row(mkt, sel, out="OT_UNTYPED", label="To score most goals"):
            return {"mercado": label, "mercado_en": label, "mkt_id": mkt, "seleccion": sel, "seleccion_en": sel,
                    "outcome_type": out, "participante": sel, "linea": None, "cuota": "2.0"}
        rows = [row("1", "Saka"), row("1", "Same amount of goals"), row("1", "Vinicius"),
                row("2", "Odegaard"), row("2", "Same amount of goals"), row("2", "Bellingham"),
                {"mercado": "x", "mercado_en": "Either Player To Score", "mkt_id": "3", "seleccion_en": "Saka || Rice",
                 "outcome_type": "OT_UNTYPED", "linea": None, "cuota": "1.8"}]
        out, stats = dialect.to_bwin_dialect(rows, "Arsenal", "Real Madrid")
        self.assertEqual(stats["duplicates"], 0)
        got = {(r["mercado"], r["seleccion"]) for r in out}
        self.assertIn(("Duelo de jugadores: Saka vs Vinicius - Más goles", "Mismo número"), got)
        self.assertIn(("Duelo de jugadores: Odegaard vs Bellingham - Más goles", "Mismo número"), got)
        self.assertIn(("Cualquiera de los dos marca: Saka / Rice", "Sí"), got)

    def test_engine_catalog_reads_translated_txt(self):
        from bet_engine.markets.bwin_catalog import extract_bwin_catalog
        with tempfile.TemporaryDirectory() as td:
            rows, metrics = yk.odds_rows(BETOFFER, "1028943172")
            txt, _, _, _ = sy.guardar(rows, yk.event_header(BETOFFER, "1028943172"), "1028943172",
                                   yk.event_url(1028943172), SEEN, metrics, Path(td), "cuotas_yosports_1028943172")
            cat = extract_bwin_catalog(txt, home_name="Arsenal", away_name="Real Madrid")
            fams = cat["counts_by_family"]
            for fam in ("1X2", "GOALS_FT", "HANDICAP_1_2", "PLAYER_ON_TARGET"):
                self.assertIn(fam, fams)

    def test_diagnostics_match_txt_with_duplicates(self):
        # Selecciones que se repiten al traducir (Champions): el diagnóstico declara lo que trae el TXT.
        import hashlib
        from bet_engine.markets.bwin_catalog import extract_bwin_catalog
        with tempfile.TemporaryDirectory() as td:
            rows, metrics = yk.odds_rows(BETOFFER, "1028943172")
            rows = rows + [dict(rows[0])]  # duplicado exacto
            txt, _, _, n = sy.guardar(rows, yk.event_header(BETOFFER, "1028943172"), "1028943172",
                                      yk.event_url(1028943172), SEEN, metrics, Path(td), "cuotas_yosports_1028943172")
            self.assertEqual(n, len(rows) - 1)
            diag = Path(td) / "diag.json"
            diag.write_text(json.dumps({"event_id": "1028943172", "estado": "correcto", "selecciones": n,
                                        "snapshot_sha256": hashlib.sha256(txt.read_bytes()).hexdigest()}))
            cat = extract_bwin_catalog(txt, home_name="Arsenal", away_name="Real Madrid", diagnostics_path=diag)
            self.assertIn("1X2", cat["counts_by_family"])

    def test_prepare_recaptures_inconsistent_diagnostics(self):
        import prematch_hour_batch as hb
        with tempfile.TemporaryDirectory() as td:
            txt, diag = Path(td) / "a.txt", Path(td) / "d.json"
            txt.write_text("Mercados: 1 | Selecciones: 969 | Ofertas suspendidas: 0\nMERCADO: x\n", encoding="utf-8")
            diag.write_text(json.dumps({"selecciones": 977}))
            snap = {"path": str(txt), "diagnostics_path": str(diag)}
            self.assertFalse(hb._diagnostics_consistent(snap))
            diag.write_text(json.dumps({"selecciones": 969}))
            self.assertTrue(hb._diagnostics_consistent(snap))
            self.assertTrue(hb._diagnostics_consistent(None))


if __name__ == "__main__":
    unittest.main()
