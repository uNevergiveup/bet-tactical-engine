import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import prematch_sheets_sync as sync_mod


def _sample_packet():
    return {
        "packet_id": "a" * 32,
        "eval_dir": "/tmp/outputs/discovery/2026-11-30_1500_0300_fase1_20261130T100000Z",
        "hour_madrid": "2026-11-30T18:00:00+01:00",
        "fixtures": [
            {
                "fixture_id": 1636426,
                "bwin_event_id": "7897015",
                "home": "FC Iberia 1999",
                "away": "Getafe",
                "kickoff_madrid": "2026-11-30T18:45:00+01:00",
                "status": "REVISABLE",
                "football_context": {"competition": "UEFA Europa Conference League"},
                "priced_and_linked_options": [
                    {
                        "selection_id": "sel_001",
                        "market_header_literal": "FC Iberia 1999 - Total de goles | Tiempo reglamentario",
                        "selection_literal": "Más de 0,5",
                        "odd": 1.93,
                        "quant_policy": {"ev_model": 0.084, "p_model": 0.562},
                    }
                ],
            }
        ],
    }


def _sample_candidate(origin_python=False):
    prefix = "[AUTO-QUANT] " if origin_python else ""
    return {
        "fixture_id": 1636426,
        "selection_id": "sel_001",
        "role": "prefinalist",
        "case_for": f"{prefix}Iberia anota en casa y Getafe encaja fuera.",
        "lineup_condition": "Mercado colectivo robusto.",
        "requires_confirmed_xi": False,
        "min_odd": 1.72,
    }


class TestPrematchSheetsSync(unittest.TestCase):
    def test_infer_origin_python_vs_llm(self):
        self.assertEqual(
            sync_mod.infer_shortlist_origin(Path("/tmp/prefinalistas_quant_auto.json")),
            "PYTHON",
        )
        self.assertEqual(
            sync_mod.infer_shortlist_origin(Path("/tmp/prefinalistas.json"), [_sample_candidate(False)]),
            "LLM",
        )
        self.assertEqual(
            sync_mod.infer_shortlist_origin(Path("/tmp/custom.json"), [_sample_candidate(True)]),
            "PYTHON",
        )

    def test_build_sync_payload_columns_and_formulas(self):
        pkt = _sample_packet()
        payload = sync_mod.build_sync_payload(
            pkt,
            [_sample_candidate(True)],
            "/tmp/outputs/discovery/run1/hour_batches/2026-11-30_1800/packets/aaa/prefinalistas_quant_auto.json",
            origin="PYTHON",
        )
        self.assertEqual(len(payload["audit_rows"]), 1)
        self.assertEqual(len(payload["user_rows"]), 1)

        audit_vals = payload["audit_rows"][0]["values"]
        self.assertEqual(len(audit_vals), 26)
        self.assertEqual(audit_vals[1], "2026-11-30 18:45")
        self.assertEqual(audit_vals[2], "2026-11-30_1500_0300_fase1")
        self.assertEqual(audit_vals[3], "2026-11-30_1800")
        self.assertEqual(audit_vals[4], 1636426)
        self.assertEqual(audit_vals[5], 7897015)
        self.assertEqual(audit_vals[8], "Prefinalista")
        self.assertEqual(audit_vals[9], "NO")
        self.assertEqual(audit_vals[12], 1.93)
        self.assertEqual(audit_vals[14], "=IF(ISNUMBER(N{ROW});N{ROW};M{ROW})")
        self.assertIn("[Python Auto-Quant]", audit_vals[16])
        self.assertEqual(audit_vals[22], "PENDIENTE")
        self.assertIn("{ROW}", audit_vals[23])
        self.assertTrue(audit_vals[25].startswith("discovery/"))

        user_vals = payload["user_rows"][0]["values"]
        self.assertEqual(len(user_vals), 17)
        self.assertEqual(user_vals[1], "Python (Auto-Quant)")
        self.assertEqual(user_vals[2], "Prefinalista")
        self.assertEqual(user_vals[7], 1.93)
        self.assertEqual(user_vals[9], 1.72)
        self.assertIn("EV +8.4%", user_vals[10])
        self.assertEqual(user_vals[11], "NO")
        self.assertEqual(user_vals[14], "PENDIENTE")
        self.assertIn("{ROW}", user_vals[15])
        self.assertEqual(user_vals[16], f"{'a' * 32}|python|1636426|sel_001")

    def test_build_sync_payload_with_cierre(self):
        pkt = _sample_packet()
        cierre = {
            "fixtures": [
                {
                    "fixture_id": 1636426,
                    "status": "LISTO_REVISION_FINAL",
                    "effective_lineup_mode": "xi-confirmado",
                    "comparisons": [
                        {
                            "selection_id": "sel_001",
                            "price": {"odd_after": 1.95},
                            "quant_decision": {"status": "BET_AUTORIZADO", "ev_model": 0.091, "p_model": 0.56},
                        }
                    ],
                    "execution_ticket": {
                        "allocations": [
                            {
                                "selection_id": "sel_001",
                                "decision": "BET",
                                "odd": 1.95,
                                "stake_pct_bank": 1.25,
                                "reason": "OK",
                            }
                        ]
                    },
                }
            ]
        }
        payload = sync_mod.build_sync_payload(
            pkt,
            [_sample_candidate(False)],
            "/tmp/outputs/discovery/run1/prefinalistas.json",
            origin="LLM",
            cierre_doc=cierre,
            cierre_path="/tmp/outputs/discovery/run1/cierre.json",
        )
        audit_vals = payload["audit_rows"][0]["values"]
        self.assertEqual(audit_vals[9], "SÍ")
        self.assertEqual(audit_vals[13], 1.95)
        self.assertEqual(audit_vals[15], "BET")
        self.assertIn("[LLM]", audit_vals[16])
        self.assertEqual(audit_vals[17], "BET_AUTORIZADO")

        user_vals = payload["user_rows"][0]["values"]
        self.assertEqual(user_vals[1], "LLM")
        self.assertEqual(user_vals[8], 1.95)
        self.assertEqual(user_vals[12], "BET (1.25%)")

    def test_sync_via_webhook_and_non_blocking_error(self):
        pkt = _sample_packet()
        fake_resp = mock.Mock()
        fake_resp.raise_for_status.return_value = None
        fake_resp.json.return_value = {
            "ok": True,
            "audit": {"inserted": 1, "updated": 0},
            "user": {"inserted": 1, "updated": 0},
        }
        env = {
            "GSHEETS_SYNC_ALLOW_IN_TESTS": "1",
            "GSHEETS_WEBHOOK_URL": "https://script.google.com/macros/s/fake/exec",
            "GSHEETS_WEBHOOK_TOKEN": "sec123",
        }
        with mock.patch.dict(os.environ, env, clear=False), mock.patch(
            "prematch_sheets_sync.requests.post", return_value=fake_resp
        ) as m_post:
            res = sync_mod.sync_shortlist_to_sheets(
                pkt, [_sample_candidate(True)], "prefinalistas_quant_auto.json", quiet=True
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["transport"], "webhook")
            self.assertEqual(m_post.call_count, 1)
            sent_payload = m_post.call_args.kwargs["json"]
            self.assertEqual(sent_payload["token"], "sec123")

        # Network error must be non-blocking when no fallback CLI is available
        with mock.patch.dict(os.environ, env, clear=False), mock.patch(
            "prematch_sheets_sync.requests.post", side_effect=RuntimeError("boom")
        ), mock.patch("prematch_sheets_sync.shutil.which", return_value=None):
            res = sync_mod.sync_shortlist_to_sheets(
                pkt, [_sample_candidate(True)], "prefinalistas_quant_auto.json", quiet=True
            )
            self.assertFalse(res["ok"])
            self.assertIn("boom", res["error"])

    def test_sync_packet_dir_reads_both_python_and_llm(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            pkt = _sample_packet()
            (pdir / "lote.json").write_text(json.dumps(pkt), encoding="utf-8")
            (pdir / "prefinalistas_quant_auto.json").write_text(
                json.dumps({"packet_id": pkt["packet_id"], "candidates": [_sample_candidate(True)]}),
                encoding="utf-8",
            )
            (pdir / "prefinalistas.json").write_text(
                json.dumps({"packet_id": pkt["packet_id"], "candidates": [_sample_candidate(False)]}),
                encoding="utf-8",
            )
            calls = []

            def _fake_sync(packet, cands, sp, **kwargs):
                calls.append((kwargs.get("origin"), Path(sp).name, len(cands)))
                return {"ok": True}

            with mock.patch("prematch_sheets_sync.sync_shortlist_to_sheets", side_effect=_fake_sync):
                out = sync_mod.sync_packet_dir_to_sheets(pdir, quiet=True)
            self.assertEqual(set(out.keys()), {"PYTHON", "LLM"})
            self.assertEqual(
                calls,
                [
                    ("PYTHON", "prefinalistas_quant_auto.json", 1),
                    ("LLM", "prefinalistas.json", 1),
                ],
            )


if __name__ == "__main__":
    unittest.main()
