"""Cabecera de Bwin: primero la pinta el servidor en UTC y después el navegador en hora de Madrid
(2026-12-24, Ramat HaSharon; medido el 2026-12-25 con Barry Town – Penybont)."""
import unittest
from datetime import datetime, timedelta
from unittest import mock

import bwin_discovery as bd

SERVER, BROWSER, EMPTY = "server", "browser", None


class FakeHeader:
    """Cabecera cuyo contenido depende del tiempo transcurrido: [(desde_ms, origen, hora), …]."""

    def __init__(self, page, part=None):
        self.page, self.part = page, part

    def count(self):
        return 1 if self.page.now()[0] is not EMPTY else 0

    def locator(self, part):
        return FakeHeader(self.page, part)

    def get_attribute(self, name, **_):
        origin, clock = self.page.now()
        return f"Mañana{clock}" if origin == SERVER else None

    def inner_text(self, **_):
        return "Mañana" if self.part == ".date" else self.page.now()[1]


class FakePage:
    url = "https://www.bwin.es/es/sports/eventos/a-b-2:7939515"

    def __init__(self, *loads):
        self.loads, self.load, self.ms, self.scripts = loads, 0, 0, []

    def now(self):
        return [(o, c) for since, o, c in self.loads[min(self.load, len(self.loads) - 1)] if self.ms >= since][-1]

    def add_init_script(self, script):
        self.scripts.append(script)

    def goto(self, *_, **__):
        return mock.Mock(status=200)

    def reload(self, **_):
        self.load, self.ms = self.load + 1, 0

    def wait_for_timeout(self, ms):
        self.ms += ms

    def title(self):
        return "Hapoel Ramat HaSharon - Hapoel Hadera | bwin"

    def content(self):
        return "<html></html>"

    def evaluate(self, _):
        return "Europe/Madrid"

    def locator(self, selector):
        return mock.Mock(inner_text=lambda **_: "") if selector == "body" else FakeHeader(self)

    def close(self):
        pass


SLOW_HYDRATION = [(0, SERVER, "12:00"), (2000, EMPTY, ""), (6000, BROWSER, ""), (6400, BROWSER, "13:00")]
STUCK = [(0, SERVER, "12:00")]


class UtcRenderTest(unittest.TestCase):
    def inspect(self, *loads, expected="13:00"):
        page = FakePage(*loads)
        hour, minute = map(int, expected.split(":"))
        local = (datetime.now(bd.TZ) + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        fixture = {"home": "Hapoel Ramat HaSharon", "away": "Hapoel Hadera", "kickoff_madrid": local.isoformat()}
        result = {"bwin_url": page.url, "bwin_event_id": bd.extract_event_id(page.url)}
        with mock.patch.object(bd, "browser_collect_anchors", return_value=[]):
            obs = bd.inspect_event(mock.Mock(new_page=lambda **_: page), result, fixture, 1000)
        self.assertEqual(obs["status"], "OPENED", obs.get("error"))
        self.assertEqual(page.scripts, [bd.MARK_SERVER_CLOCK_JS])
        return obs, page

    def test_waits_for_browser_clock(self):
        obs, page = self.inspect(SLOW_HYDRATION)
        self.assertEqual((obs["displayed_time_evidence"]["time_label"], obs["kickoff_difference_minutes"], page.load),
                         ("13:00", 0, 0))

    def test_real_mismatch_stays_a_mismatch(self):
        obs, _ = self.inspect([(0, SERVER, "19:00"), (800, BROWSER, "20:00")], expected="15:00")
        self.assertEqual((obs["kickoff_difference_minutes"], obs["identity_status"]), (300, "KICKOFF_MISMATCH_REVIEW"))

    def test_utc_clock_equal_to_expected_does_not_verify_another_hour(self):
        """La API dice 12:00 y Bwin 13:00: el «12:00» del servidor no puede darlo por bueno."""
        obs, _ = self.inspect(SLOW_HYDRATION, expected="12:00")
        self.assertEqual(obs["kickoff_difference_minutes"], 60)

    def test_page_that_never_hydrates_is_reloaded_once(self):
        obs, page = self.inspect(STUCK, SLOW_HYDRATION)
        self.assertEqual((obs["kickoff_difference_minutes"], page.load), (0, 1))

    def test_only_server_clock_is_unverified_not_a_conflict(self):
        obs, _ = self.inspect(STUCK, STUCK)
        self.assertIsNone(obs["event_start_machine_readable"])
        self.assertEqual(obs["identity_status"], "NAME_MATCH_TIME_NOT_MACHINE_VERIFIED")

    def test_clock_updated_in_place_counts_as_browser(self):
        """Si Bwin reutiliza el mismo nodo, la marca queda pero la hora cambia."""
        page = FakePage([(0, BROWSER, "13:00")])
        with mock.patch.object(FakeHeader, "get_attribute", return_value="Mañana12:00"):
            self.assertFalse(bd.read_prematch_header(page)["server_rendered"])

    def test_slow_header_is_waited_for(self):
        page = FakePage([(0, EMPTY, ""), (8000, BROWSER, "15:00")])
        self.assertEqual(bd.read_prematch_header(page)["time_label"], "15:00")


if __name__ == "__main__":
    unittest.main()
