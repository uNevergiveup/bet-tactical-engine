#!/usr/bin/env python3
"""Reintento con ventana visible de bwin-verify cuando Bwin sirve la página vacía al navegador oculto.

Caso real (2026-12-17): Atalanta–Mjällby y Twente–Kairat quedaron en PAGE_TITLE_NOT_HYDRATED tres veces
en modo oculto y se verificaron a la primera con ventana visible.
"""
from __future__ import annotations

import copy
import tempfile
import unittest
from datetime import timedelta, datetime, timezone
from unittest.mock import patch

import bwin_manual_links as bml
import test_prematch_window_boundaries as _twb


class _Browser:
    def __init__(self, headless: bool) -> None:
        self.headless = headless

    def close(self) -> None:
        pass


class _Playwright:
    def __init__(self, launches: list[bool], fail_visible: bool = False) -> None:
        self.launches = launches
        self.fail_visible = fail_visible

    def __enter__(self):
        outer = self

        def launch(headless: bool = True, **_kw):
            if not headless and outer.fail_visible:
                raise RuntimeError("no display")
            outer.launches.append(headless)
            return _Browser(headless)

        return type("P", (), {"chromium": type("C", (), {"launch": staticmethod(launch)})()})()

    def __exit__(self, *args) -> None:
        pass


class _VerifyHarness:
    def setUp(self) -> None:
        self.helper = _twb.PrematchWindowBoundaryTests()
        self.ko_utc = datetime(2026, 11, 20, 20, 0, tzinfo=timezone.utc)
        self.now_utc = self.ko_utc - timedelta(hours=2)

    def _summaries(self, env: dict, hydrated_when_headless: bool):
        good = self.helper._mock_summary_for(env, self.now_utc)
        empty = copy.deepcopy(good)
        empty["status"] = "EVENT_REQUIRES_REVIEW"
        empty["identity_status"] = "TITLE_MISMATCH_REVIEW"
        empty["inspection"].update({
            "page_title": "",
            "title_teams_match": False,
            "event_start_machine_readable": None,
            "kickoff_difference_minutes": None,
            "competition_match_score": 0.0,
            "supporting_identity_checks": {"category_compatible": True},
        })

        def summarize(fixture, candidates, browser, timeout, **kw):
            if browser.headless and not hydrated_when_headless:
                return copy.deepcopy(empty)
            return copy.deepcopy(good)

        return summarize

    def _run(self, env: dict, *, hydrated_when_headless: bool, fail_visible: bool = False,
             stored_conflict: list[str] | None = None, **kw):
        launches: list[bool] = []
        bml.register_manual_bwin_urls(env["eval_dir"], [(env["fid"], env["url"])], now_utc=self.now_utc)
        if stored_conflict is not None:
            store = bml.load_manual_links(env["eval_dir"])
            entry = store["links"][str(env["fid"])]
            entry["identity_status"] = "BWIN_IDENTITY_CONFLICT"
            entry["conflict_reasons"] = list(stored_conflict)
            bml._atomic_json(bml.manual_links_path(env["eval_dir"]), store)
        with patch("playwright.sync_api.sync_playwright",
                   side_effect=lambda: _Playwright(launches, fail_visible)), \
             patch("bwin_discovery.summarize", side_effect=self._summaries(env, hydrated_when_headless)):
            result = bml.verify_manual_bwin_links_online(env["eval_dir"], [env["fid"]], now_utc=self.now_utc, **kw)
        stored = bml.load_manual_links(env["eval_dir"])["links"][str(env["fid"])]
        return result, stored, launches

class VisibleRetryTests(_VerifyHarness, unittest.TestCase):
    def test_unhydrated_headless_page_is_retried_visible_and_verified(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self.helper._build_eval_fixture(td, self.ko_utc)
            result, stored, launches = self._run(env, hydrated_when_headless=False)
        self.assertEqual(launches, [True, False])
        self.assertEqual(len(result["verified"]), 1)
        self.assertEqual(result["pending"], [])
        self.assertEqual(stored["identity_status"], "BWIN_MANUAL_LINK_VERIFIED")
        self.assertEqual(stored["verification"]["browser_mode"], "VISIBLE_RETRY_AFTER_UNHYDRATED_HEADLESS")

    def test_no_visible_retry_when_headless_already_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self.helper._build_eval_fixture(td, self.ko_utc)
            result, stored, launches = self._run(env, hydrated_when_headless=True)
        self.assertEqual(launches, [True])
        self.assertEqual(stored["identity_status"], "BWIN_MANUAL_LINK_VERIFIED")
        self.assertNotIn("browser_mode", stored["verification"])

    def test_retry_can_be_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self.helper._build_eval_fixture(td, self.ko_utc)
            result, stored, launches = self._run(env, hydrated_when_headless=False, visible_retry=False)
        self.assertEqual(launches, [True])
        self.assertEqual(len(result["pending"]), 1)
        self.assertIn("PAGE_TITLE_NOT_HYDRATED", stored["pending_reasons"])

    def test_visible_launch_failure_keeps_pending_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self.helper._build_eval_fixture(td, self.ko_utc)
            result, stored, launches = self._run(env, hydrated_when_headless=False, fail_visible=True)
        self.assertEqual(len(result["pending"]), 1)
        self.assertEqual(stored["identity_status"], "BWIN_MANUAL_LINK_PENDING_VALIDATION")
        self.assertIn("VISIBLE_RETRY_FAILED:RuntimeError", stored["warnings"])


class NameOnlyConflictRecheckTests(_VerifyHarness, unittest.TestCase):
    """Un conflicto solo de nombre (alias añadido después) se vuelve a verificar; los demás no."""

    def test_title_mismatch_conflict_is_rechecked_and_verified(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = self.helper._build_eval_fixture(td, self.ko_utc)
            result, stored, launches = self._run(env, hydrated_when_headless=True,
                                                 stored_conflict=["TITLE_TEAMS_MISMATCH"])
        self.assertEqual(launches, [True])
        self.assertEqual(len(result["verified"]), 1)
        self.assertEqual(stored["identity_status"], "BWIN_MANUAL_LINK_VERIFIED")
        self.assertEqual(stored["conflict_reasons"], [])

    def test_other_conflicts_are_not_rechecked(self) -> None:
        for reasons in (["OBSERVED_EVENT_ID_MISMATCH:expected=1,observed=2"],
                        ["TITLE_TEAMS_MISMATCH", "KICKOFF_MISMATCH_MINUTES:60"],
                        ["URL_SLUG_MATCHES_OTHER_FIXTURE:123"], []):
            with self.subTest(reasons=reasons), tempfile.TemporaryDirectory() as td:
                env = self.helper._build_eval_fixture(td, self.ko_utc)
                result, stored, launches = self._run(env, hydrated_when_headless=True, stored_conflict=reasons)
                self.assertEqual(launches, [])
                self.assertEqual(result["verified"], [])
                self.assertEqual(stored["identity_status"], "BWIN_IDENTITY_CONFLICT")
                self.assertEqual(stored["conflict_reasons"], reasons)


if __name__ == "__main__":
    unittest.main()
