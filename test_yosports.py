"""Tests offline de YoSports (Kambi): catálogo, cruce con API-Football y cuotas."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import scraper_yosports as sy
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
         "outcomes": [{"id": 21, "label": "Más de", "line": 3500, "odds": 2350, "status": "OPEN"},
                      {"id": 22, "label": "Menos de", "line": 3500, "odds": 1600, "status": "OPEN"}]},
        {"id": 3, "eventId": 1028943172, "criterion": {"label": "Hándicap", "englishLabel": "Handicap"},
         "betOfferType": {"englishName": "Handicap"},
         "outcomes": [{"id": 31, "label": "Arsenal", "line": -1500, "odds": 3900, "status": "OPEN"},
                      {"id": 32, "label": "Real Madrid", "line": 1500, "odds": 1210, "status": "OPEN"}]},
        {"id": 4, "eventId": 1028943172, "criterion": {"label": "Tiros a puerta del jugador"},
         "betOfferType": {"englishName": "Player Occurrence Line"},
         "outcomes": [{"id": 41, "label": "Más de", "participant": "Bukayo Saka", "line": 1500, "odds": 2100,
                       "status": "OPEN"},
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
            txt, jpath, n = sy.guardar(rows, yk.event_header(BETOFFER, "1028943172"), "1028943172",
                                       yk.event_url(1028943172), SEEN, metrics, inputs, "cuotas_yosports_1028943172")
            text = txt.read_text(encoding="utf-8")
            self.assertIn("YOSPORTS - CUOTAS", text)
            self.assertIn("Partido: Arsenal vs Real Madrid", text)
            self.assertIn("MERCADO: Total de goles\nMás de 3.5 : 2.35", text)
            self.assertEqual(n, 4)
            data = json.loads(jpath.read_text(encoding="utf-8"))
            self.assertEqual(data["start_utc"], "2026-12-09T20:00:00+00:00")
            self.assertEqual(data["competition"], "Champions League")
            self.assertEqual(len(data["rows"]), 8)


if __name__ == "__main__":
    unittest.main()
