"""Capa 2 del ledger SQLite: índice de cachés API-Football y tablas de estadísticas."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import prematch_phase1 as phase1
from bet_engine.acquisition.api_client import UnifiedApiClient
from bet_engine.ledger import cache_sync, store

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)


class LedgerCacheLayer2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.outputs = self.root / "outputs"
        self.cache_dir = self.outputs / ".api_football_history_cache"
        self.db = self.outputs / "ledger" / "ledger.sqlite"

    def test_phase1_client_auto_indexes_and_hits_db_cache(self) -> None:
        calls = 0

        def transport(endpoint, params, headers, timeout):
            nonlocal calls
            calls += 1
            if endpoint == "fixtures/statistics":
                return 200, {}, {
                    "results": 2,
                    "paging": {"current": 1, "total": 1},
                    "response": [
                        {"team": {"id": 529, "name": "Barcelona"}, "statistics": [
                            {"type": "Total Shots", "value": 14},
                            {"type": "Shots on Goal", "value": 6},
                            {"type": "Corner Kicks", "value": 7},
                            {"type": "Ball Possession", "value": "64%"},
                            {"type": "expected_goals", "value": "2.15"},
                        ]},
                        {"team": {"id": 533, "name": "Villarreal"}, "statistics": [
                            {"type": "Total Shots", "value": 8},
                            {"type": "Corner Kicks", "value": 3},
                        ]},
                    ],
                }
            return 200, {}, {
                "results": 2,
                "paging": {"current": 1, "total": 1},
                "response": [
                    {"team": {"id": 529, "name": "Barcelona"}, "players": [{
                        "player": {"id": 1001, "name": "Pedri"},
                        "statistics": [{"games": {"minutes": 85, "number": 8, "position": "M", "substitute": False, "captain": False, "rating": "7.9"},
                                        "shots": {"total": 2, "on": 1}, "goals": {"total": 1, "assists": 1},
                                        "passes": {"total": 72, "key": 3}, "tackles": {"total": 2},
                                        "duels": {"total": 9, "won": 6}, "fouls": {"drawn": 2, "committed": 1},
                                        "cards": {"yellow": 0, "red": 0}}],
                    }]},
                    {"team": {"id": 533, "name": "Villarreal"}, "players": []},
                ],
            }

        client1 = phase1.Phase1ApiClient(
            self.cache_dir, offline=False, max_new_calls=5, key="test",
            transport=transport, clock=lambda: NOW, sleeper=lambda _: None, min_interval_seconds=0.0,
        )
        client1.get("fixtures/statistics", fixture=1570555)
        client1.get("fixtures/players", fixture=1570555)
        self.assertEqual(calls, 2)
        self.assertTrue(self.db.is_file())

        _, fx_stats = store.query_readonly(self.db, "SELECT * FROM api_fixture_stats WHERE fixture_id = 1570555 ORDER BY team_id")
        self.assertEqual(len(fx_stats), 2)
        self.assertEqual((fx_stats[0]["corner_kicks"], fx_stats[0]["ball_possession_pct"], fx_stats[0]["expected_goals"]), (7, 64, 2.15))

        _, pl_stats = store.query_readonly(self.db, "SELECT * FROM api_player_stats WHERE player_id = 1001")
        self.assertEqual(len(pl_stats), 1)
        self.assertEqual((pl_stats[0]["player_name"], pl_stats[0]["minutes"], pl_stats[0]["shots_total"], pl_stats[0]["goals_assists"]),
                         ("Pedri", 85, 2, 1))

        # Second client hits DB index without calling transport
        client2 = UnifiedApiClient(self.root, offline_only=True, cutoff_utc=NOW)
        res = client2.get("fixtures/statistics", fixture=1570555)
        self.assertEqual(res["source"], "cache")
        self.assertEqual(client2._client.db_cache_hits, 1)

    def test_ingest_api_caches_handles_all_formats_and_skips_unchanged(self) -> None:
        # 1) Legacy generate_context cache
        from prematch_cache_record import acquisition_record

        data_cache = self.outputs / "data" / "cache"
        data_cache.mkdir(parents=True)
        params = {"id": "777"}
        ctx_key = hashlib.sha256(json.dumps({"endpoint": "fixtures", "params": params}, sort_keys=True).encode()).hexdigest()
        (data_cache / f"{ctx_key}.json").write_text(
            json.dumps(acquisition_record(
                {"get": "fixtures", "parameters": params, "errors": [], "response": [{"fixture": {"id": 777}}]},
                NOW,
            )),
            encoding="utf-8",
        )

        # 2) Legacy preselection cache
        pre_dir = data_cache / "preselect_api"
        pre_dir.mkdir(parents=True)
        pre_key = hashlib.sha256(b"standings?league=140&season=2026").hexdigest()
        (pre_dir / f"{pre_key}.json").write_text(json.dumps({
            "retrieved_at_utc": NOW.isoformat(),
            "endpoint": "standings",
            "parameters": {"league": "140", "season": "2026"},
            "response": [{"league": {"id": 140}}],
        }), encoding="utf-8")

        first = cache_sync.ingest_api_caches(self.outputs, self.db)
        self.assertEqual(first["scanned"], 2)
        self.assertEqual(first["cache_upserted"], 2)
        self.assertEqual(first["skipped_unchanged"], 0)

        second = cache_sync.ingest_api_caches(self.outputs, self.db)
        self.assertEqual(second["cache_upserted"], 0)
        self.assertEqual(second["skipped_unchanged"], 2)

        # Offline client resolves legacy cache through DB index
        client = phase1.Phase1ApiClient(self.cache_dir, offline=True, clock=lambda: NOW)
        res = client.get("standings", league=140, season=2026)
        self.assertEqual(res.source, "legacy_preselection")
        self.assertEqual(client.db_cache_hits, 1)

        _, summary = store.query_readonly(self.db, "SELECT * FROM v_api_cache_resumen")
        self.assertEqual({r["source_kind"] for r in summary}, {"legacy_generate_context", "legacy_preselection"})


if __name__ == "__main__":
    unittest.main()
