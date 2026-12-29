"""`bwin-scan --pending`: repite la búsqueda solo de los partidos sin enlace (2026-12-25)."""
import json
import unittest
from unittest import mock

import bwin_discovery as bd
import bwin_manual_links as bml
import prematch_steps as ps
import test_prematch_steps as base

URL = "https://www.bwin.es/es/sports/eventos/a-b-2:%s"


class PendingScanTest(unittest.TestCase):
    def setUp(self):
        base.TestPrematchSteps.setUp(self)
        self.addCleanup(self.tmp.cleanup)
        self.bwin = self.eval_dir / "prospective_trial/bwin"
        fixtures = [base._make_fixture(i, home=f"Local{i}", away=f"Visita{i}", home_id=i * 10, away_id=i * 10 + 1)
                    for i in (1, 2, 3, 4)]
        (self.eval_dir / "fixtures_major.json").write_text(json.dumps(
            {"schema_version": ps.fml.VERSION, "fixtures": fixtures, "review": []}))
        rows = [self.row(f, "111" if f["fixture_id"] == 1 else None) for f in fixtures]
        bd.write_reports(self.bwin, {"generated_at_utc": self.asof, "matches": rows, "pages": [], "catalog_observed": []})
        # el 4 tiene un enlace pegado a mano: va por bwin-verify, no por la búsqueda
        bml.manual_links_path(self.eval_dir).write_text(json.dumps({"links": {"4": {
            "fixture_id": 4, "extracted_event_id": "444", "bwin_url": URL % "444",
            "identity_status": "BWIN_IDENTITY_CONFLICT", "conflict_reasons": ["KICKOFF_MISMATCH_MINUTES:60.0"]}}}))

    @staticmethod
    def row(fixture, event_id):
        status = "IDENTITY_VERIFIED_AUTOMATICALLY" if event_id else "NOT_FOUND_IN_SCANNED_PAGES"
        return {**fixture, "status": status, "bwin_event_id": event_id, "bwin_url": URL % event_id if event_id else None,
                "candidates_found": 0, "alternatives": [], "identity_status": "NOT_VERIFIED", "markets": None}

    def scan(self, *extra):
        searched = []

        def summarize(fixture, *_, **__):
            searched.append(fixture["fixture_id"])
            return self.row(fixture, "222" if fixture["fixture_id"] == 2 else None)

        with mock.patch("playwright.sync_api.sync_playwright"), \
             mock.patch.object(bd, "fetch_catalog", return_value=([], [])), \
             mock.patch.object(bd, "extend_catalog_for_missing", return_value=([], [], {})), \
             mock.patch.object(bd, "summarize", side_effect=summarize):
            rc = ps.main(["bwin-scan", "--root", str(self.root), "--eval-dir", str(self.eval_dir),
                          "--asof", self.asof, "--pending", *extra])
        return rc, searched

    def test_only_unlinked_are_searched_and_linked_ones_survive(self):
        rc, searched = self.scan("--confirm-external")
        self.assertEqual((rc, searched), (0, [2, 3]))
        recon = json.loads((self.bwin / "bwin_scan_reconciliation.json").read_text())
        self.assertEqual({r["fixture_id"]: r["bwin_event_id"] for r in recon["verified"]}, {1: "111", 2: "222"})
        rescan = json.loads((self.eval_dir / "steps/bwin_scan.json").read_text())["pending_rescan"]
        self.assertEqual((rescan["searched"], [r["fixture_id"] for r in rescan["newly_linked"]],
                          rescan["still_unlinked"]), (2, [2], 1))

    def test_reason_for_each_unlinked(self):
        now = bd.datetime.now(bd.timezone.utc)
        ko = (now.astimezone(bd.TZ) + bd.timedelta(days=1)).replace(hour=15, minute=30, second=0, microsecond=0)
        fixture = {"home": "Holywell", "away": "Flint Town United", "country": "Wales", "league": "Premier League",
                   "kickoff_madrid": ko.isoformat(), "status": "NOT_FOUND_IN_SCANNED_PAGES"}
        event = {"bwin_url": "https://www.bwin.es/es/sports/eventos/holywell-town-flint-town-utd-2:7939960",
                 "text": "Holywell Town Flint Town Utd Mañana / 15:30 CA 1 2.00", "text_observed_at_utc": now.isoformat()}
        menu = {"countries_in_menu": 100, "menu_labels": ["gales"], "country_pages": {"gales": "url"}, "opened_urls": ["url"]}
        found = bd.explain_not_linked(fixture, [event], menu)
        self.assertEqual((found["motivo"], found["parecidos"][0]["bwin_nombre"]),
                         ("NOMBRE_NO_COINCIDE", "Holywell Town Flint Town Utd"))
        late = {**event, "text": event["text"].replace("15:30", "20:30")}
        self.assertEqual(bd.explain_not_linked(fixture, [late], menu)["motivo"], "NO_APARECE")
        self.assertEqual(bd.explain_not_linked({**fixture, "country": "Rwanda"}, [], menu)["motivo"], "PAIS_NO_ESTA_EN_BWIN")
        self.assertEqual(bd.explain_not_linked(fixture, [], {})["motivo"], "BUSQUEDA_INCOMPLETA")
        self.assertEqual(bd.explain_not_linked(fixture, [], {**menu, "opened_urls": []})["motivo"], "BUSQUEDA_INCOMPLETA")
        clash = {**fixture, "identity_status": "KICKOFF_MISMATCH_REVIEW", "inspection": {"status": "OPENED"}}
        self.assertEqual(bd.explain_not_linked(clash, [], menu)["motivo"], "HORA_DISTINTA")

    def test_same_league_name_of_another_country_is_not_used(self):
        nav = {"premier league": "https://www.bwin.es/es/sports/f%C3%BAtbol-4/apuestas/inglaterra-14/premier-league-102841"}
        fixture = {"league": "Premier League", "country": "Wales", "league_id": 110, "season": 2026}
        self.assertIsNone(bd.competition_navigation_url(fixture, nav, bd.BASE)[0])

    def test_reads_links_painted_by_browser_not_the_gap(self):
        page = mock.Mock()
        page.evaluate.side_effect = [0, RuntimeError("recargando"), 4, 50]
        self.assertTrue(bd.wait_for_browser_links(page, "/eventos/", enough=30))
        self.assertEqual(page.wait_for_timeout.call_count, 3)

    def test_needs_network_confirmation(self):
        rc, searched = self.scan()
        self.assertNotEqual(rc, 0)
        self.assertEqual(searched, [])


if __name__ == "__main__":
    unittest.main()
