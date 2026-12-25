"""Cabecera de Bwin pintada en UTC (2026-12-24, Ramat HaSharon – Hapoel Hadera)."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import bwin_discovery as bd


def evidence(clock: str) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    tomorrow = datetime.now(bd.TZ) + timedelta(days=1)
    return {"prematch_header": True, "browser_timezone": "Europe/Madrid",
            "date_label": tomorrow.strftime("%d/%m/%Y"), "time_label": clock,
            "capture_started_at_utc": now, "captured_at_utc": now}


def kickoff(clock: str) -> datetime:
    return bd.displayed_header_kickoff(evidence(clock))


class UtcRenderTest(unittest.TestCase):
    def recheck(self, first: str, reloads: list[str], expected: str):
        page = mock.Mock()
        with mock.patch.object(bd, "read_prematch_header", side_effect=[evidence(c) for c in reloads]):
            used, discarded = bd.recheck_utc_render(page, evidence(first), kickoff(expected), 1000)
        return used["time_label"], discarded, page.reload.call_count

    def utc_clock(self) -> str:
        local = kickoff("15:00")
        return (local - local.utcoffset()).strftime("%H:%M")

    def test_reload_recovers_utc_render(self):
        used, discarded, _ = self.recheck(self.utc_clock(), ["15:00"], "15:00")
        self.assertEqual(used, "15:00")
        self.assertEqual(discarded["time_label"], self.utc_clock())

    def test_second_reload_can_recover(self):
        used, _, reloads = self.recheck(self.utc_clock(), [self.utc_clock(), "15:00"], "15:00")
        self.assertEqual((used, reloads), ("15:00", 2))

    def test_matching_reading_is_not_reloaded(self):
        self.assertEqual(self.recheck("15:00", [], "15:00"), ("15:00", None, 0))

    def test_stable_mismatch_stays_a_mismatch(self):
        used, discarded, _ = self.recheck("20:00", ["20:00", "20:00"], "15:00")
        self.assertEqual((used, discarded), ("20:00", None))

    def test_later_clock_that_is_not_the_utc_offset_is_ignored(self):
        used, discarded, _ = self.recheck("12:00", ["15:00", "15:00"], "15:00")
        self.assertEqual((used, discarded), ("12:00", None))

    def test_earlier_reload_never_replaces_first_reading(self):
        used, discarded, _ = self.recheck("15:00", [self.utc_clock()] * 2, self.utc_clock())
        self.assertEqual((used, discarded), ("15:00", None))

    def test_inspect_event_reloads_and_verifies(self):
        """Recorrido completo: primera carga en UTC, la recarga trae la hora buena."""
        local = kickoff("15:00")
        page = mock.MagicMock()
        page.title.return_value = "Hapoel Ramat HaSharon - Hapoel Hadera | bwin"
        page.url = "https://www.bwin.es/es/sports/eventos/a-b-2:7939515"
        page.goto.return_value.status = 200
        page.content.return_value = "<html></html>"
        page.locator.return_value.inner_text.return_value = ""
        browser = mock.Mock()
        browser.new_page.return_value = page
        fixture = {"home": "Hapoel Ramat HaSharon", "away": "Hapoel Hadera",
                   "kickoff_madrid": local.isoformat()}
        result = {"bwin_url": page.url, "bwin_event_id": bd.extract_event_id(page.url)}
        with mock.patch.object(bd, "read_prematch_header",
                               side_effect=[evidence(self.utc_clock()), evidence("15:00")]), \
             mock.patch.object(bd, "browser_collect_anchors", return_value=[]):
            obs = bd.inspect_event(browser, result, fixture, 1000)
        self.assertEqual(obs["status"], "OPENED", obs.get("error"))
        self.assertEqual(obs["kickoff_difference_minutes"], 0)
        self.assertEqual(obs["identity_status"], "NAME_AND_ABSOLUTE_TIME_MATCH")
        self.assertEqual(obs["discarded_utc_header_evidence"]["time_label"], self.utc_clock())

    def test_slow_header_is_waited_for(self):
        """Conexión lenta: la cabecera tarda varios segundos en tener hora."""
        waits = []
        page = mock.MagicMock()
        page.content.return_value = "<html></html>"
        page.wait_for_timeout.side_effect = waits.append
        header = page.locator.return_value
        header.count.return_value = 1
        header.locator.return_value.count.return_value = 1
        header.locator.return_value.inner_text.side_effect = lambda: "15:00" if sum(waits) >= 8000 else ""
        self.assertEqual(bd.read_prematch_header(page)["time_label"], "15:00")


if __name__ == "__main__":
    unittest.main()
