#!/usr/bin/env python3
"""Iteration 1.2 tests reproducing and verifying P0-C1 through P0-C4."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import prematch_case
import prematch_single
from bet_engine.orchestration.adapters import run_shadow_for_event_dir
import test_p0_temporal_and_shadow_sync as _p0_sync_mod


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _make_confirmed_22_lineup_payload(home_id: int = 26, away_id: int = 29) -> list[dict]:
    def _team_lu(tid: int, name: str, base_pid: int) -> dict:
        return {
            "team": {"id": tid, "name": name},
            "coach": {"id": tid * 10, "name": f"Coach {name}"},
            "formation": "4-3-3",
            "startXI": [
                {"player": {"id": base_pid + i, "name": f"{name} P{i}", "number": i + 1, "pos": "M"}}
                for i in range(11)
            ],
            "substitutes": [],
        }
    return [_team_lu(home_id, "Argentina", 1000), _team_lu(away_id, "Costa Rica", 2000)]


class TestP0C1OddsFreshnessInShadow(unittest.TestCase):


    def test_missing_manifest_odds_sha256_blocks_in_prematch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_dir, _, _ = _p0_sync_mod.TestP0BShadowSyncAndSnapshots()._stage_event(root)
            m_path = ev_dir / "manifest.json"
            m = json.loads(m_path.read_text(encoding="utf-8"))
            m["inputs"]["odds"].pop("sha256", None)
            m_path.write_text(json.dumps(m), encoding="utf-8")

            res = run_shadow_for_event_dir(
                root, "7909713", historical=False,
                now_utc="2026-11-17T21:12:00+00:00", max_odds_age_minutes=30, min_lead_minutes=0,
            )
            self.assertFalse(res["ok"])
            self.assertIn("ODDS_MANIFEST_SHA_MISSING", res["error"])


class TestP0C3AndC4TimestampsAndOperationalRefresh(unittest.TestCase):

    def test_cmd_refresh_and_refresh_context_distinguish_shadow_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_dir, odds_txt, selected_json = _p0_sync_mod.TestP0BShadowSyncAndSnapshots()._stage_event(root)
            new_odds = _p0_sync_mod._make_odds_txt(
                "7909713", "Argentina", "Costa Rica", "2026-11-17T23:48:54+01:00",
                home_odd=1.055, draw_odd=15.5, away_odd=29.0, extra_selections=10,
            )
            ctx = {
                "root": root, "directory": ev_dir, "event_id": "7909713", "fixture_id": 1647372,
                "url": "https://www.bwin.es/es/sports/eventos/argentina-costa-rica-2:7909713",
                "home": "Argentina", "away": "Costa Rica",
                "kickoff": datetime.fromisoformat("2026-11-18T00:00:00+01:00"),
                "selection": json.loads(selected_json.read_text(encoding="utf-8")),
                "selected_path": selected_json, "selected_sha": _sha256(selected_json),
                "decision_path": ev_dir / "selection" / "selection_decision.json",
                "decision_sha": _sha256(ev_dir / "selection" / "selection_decision.json"),
            }
            args = SimpleNamespace(min_refresh_lead_minutes=5, max_odds_age_minutes=30, multi=False)

            def fake_run(cmd, cwd, env=None, log=None):
                odds_txt.write_text(new_odds, encoding="utf-8")
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text(f"TXT: {odds_txt}\n", encoding="utf-8")
                return 0

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), \
                 mock.patch("prematch_single.ensure_prematch"), \
                 mock.patch("prematch_single.ensure_root"), \
                 mock.patch("prematch_single.run", side_effect=fake_run), \
                 mock.patch("prematch_single.local_now", return_value=datetime.fromisoformat("2026-11-17T23:49:00+01:00")), \
                 mock.patch("prematch_single.iso_utc", return_value="2026-11-17T22:49:00+00:00"), \
                 mock.patch("bet_engine.orchestration.run_shadow_for_event_dir", return_value={"ok": False, "error": "SIMULATED_FAIL"}):
                rc = prematch_single.cmd_refresh(ctx, args)

            self.assertEqual(rc, 0)
            out_txt = buf.getvalue()
            self.assertNotIn("Shadow actualizados", out_txt)
            self.assertIn("SHADOW_FAILED", out_txt)
            se = json.loads((ev_dir / "single_execution.json").read_text(encoding="utf-8"))
            self.assertEqual(se["steps"]["refresh-odds"]["result"], "ODDS_UPDATED_SHADOW_FAILED")
            manifest = json.loads((ev_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["shadow_sync_state"], "SHADOW_FAILED")

            # Also test cmd_refresh_context when Shadow returns ok=False
            snap_file = ev_dir / "context_acquisitions" / "snap.json"
            snap_file.parent.mkdir(parents=True, exist_ok=True)
            snap_file.write_text("{}", encoding="utf-8")
            snap_sha = _sha256(snap_file)
            ctx_args = SimpleNamespace(
                min_refresh_lead_minutes=5, snapshot=snap_file, snapshot_sha256=snap_sha, lineup_cutoff_minutes=15,
            )
            fake_out_dir = ev_dir / "context_updates" / "run1"
            fake_out_dir.mkdir(parents=True, exist_ok=True)
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2), \
                 mock.patch("prematch_single.ensure_prematch"), \
                 mock.patch("prematch_single.local_now", return_value=datetime.fromisoformat("2026-11-17T23:49:30+01:00")), \
                 mock.patch("prematch_context_delta.refresh_lineups", return_value=(manifest, fake_out_dir)), \
                 mock.patch("bet_engine.orchestration.run_shadow_for_event_dir", return_value={"ok": False, "error": "SIMULATED_CTX_FAIL"}):
                rc2 = prematch_single.cmd_refresh_context(ctx, ctx_args)

            self.assertEqual(rc2, 0)
            self.assertNotIn("REVALIDATION_AND_SHADOW_UPDATED", buf2.getvalue())
            se2 = json.loads((ev_dir / "single_execution.json").read_text(encoding="utf-8"))
            self.assertEqual(se2["steps"]["refresh-context"]["result"], "CONTEXT_UPDATED_SHADOW_FAILED")


if __name__ == "__main__":
    unittest.main()
