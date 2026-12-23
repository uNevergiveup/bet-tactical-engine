import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bet_engine.analytics.early_tactical_scout import (
    finalize_early_scout,
    prepare_early_scout_package,
)
from bet_engine.context.evidence_aggregator import (
    PLAYER_STATUS_INSUFFICIENT_SAMPLE,
    PLAYER_STATUS_NO_DATA,
    build_player_fouls_duel_context,
    build_player_shots_context,
    build_statistical_evidence_bundle,
)
from bet_engine.markets.bwin_catalog import extract_bwin_catalog
from bet_engine.markets.tactical_market_comparator import (
    MarketComparisonError,
    evaluate_prematch_temporal_policy,
    finalize_market_comparison,
    prepare_market_comparison_package,
    refresh_expedient_with_lineups,
)
from bet_engine.markets.tactical_market_matcher import match_hypotheses_to_catalog


def _make_api_lineup_payload(home_id: int, away_id: int, home_name: str, away_name: str) -> list[dict]:
    def _team_block(tid: int, tname: str, base_pid: int) -> dict:
        return {
            "team": {"id": tid, "name": tname},
            "formation": "4-2-3-1",
            "startXI": [{"player": {"id": base_pid + i, "name": f"{tname} Player {i}", "number": i, "pos": "M", "grid": "2:1"}} for i in range(1, 12)],
            "substitutes": [{"player": {"id": base_pid + 20, "name": f"{tname} Sub 20", "number": 20, "pos": "F"}}],
            "coach": {"id": base_pid + 99, "name": f"Coach {tname}"},
        }
    return [_team_block(home_id, home_name, 1000), _team_block(away_id, away_name, 2000)]


class TestPhase3PilotAndFouls(unittest.TestCase):

    def test_2_fouls_duels_role_changes_and_shots_limited_scope(self):
        with tempfile.TemporaryDirectory() as td:
            cache_file = Path(td) / "multi.json"
            fixtures = []
            for idx, pos in enumerate(["M", "D", "M"], start=1):
                fixtures.append({
                    "fixture": {"id": 900 + idx, "date": f"2026-11-0{idx}T18:00:00Z", "status": {"short": "FT"}},
                    "teams": {"home": {"id": 10, "name": "Home"}, "away": {"id": 20, "name": "Away"}},
                    "goals": {"home": 1, "away": 1},
                    "events": [],
                    "statistics": [],
                    "players": [{
                        "team": {"id": 10},
                        "players": [{
                            "player": {"id": 77, "name": "Mid Hybrid"},
                            "statistics": [{
                                "games": {"minutes": 80, "position": pos, "substitute": False},
                                "fouls": {"committed": 2, "drawn": 5},
                                "shots": {"total": 3, "on": 1},
                                "cards": {"yellow": 0, "red": 0},
                            }],
                        }],
                    }],
                })
            cache_file.write_text(json.dumps({"response": fixtures}), encoding="utf-8")
            bundle = build_statistical_evidence_bundle(home_id=10, away_id=20, kickoff_utc="2026-11-20T20:00:00Z", raw_cache_sources=[{"path": str(cache_file)}])
            duel = build_player_fouls_duel_context(evidence_bundle=bundle, player_name="Mid Hybrid", side="home")
            self.assertTrue(duel["player_defensive"]["role_changes_detected"])
            # Fouls committed (2) must NOT be confused with fouls drawn (5)
            self.assertEqual(duel["player_defensive"]["fouls_committed"]["mean"], 2.0)

            shots_ctx = build_player_shots_context(evidence_bundle=bundle, player_name="Mid Hybrid", side="home")
            self.assertEqual(shots_ctx["future_phase_note"], "PLAYER_SHOT_OPPOSITION_ANALYSIS")
            self.assertEqual(shots_ctx["shots"]["mean"], 3.0)
            self.assertEqual(shots_ctx["on_target"]["mean"], 1.0)

    def test_3_t45_revised_temporal_policy_all_checkpoints(self):
        ko = datetime(2026, 11, 20, 21, 0, tzinfo=timezone.utc)
        scout_t = ko - timedelta(minutes=90)
        eval_t = ko - timedelta(minutes=65)

        for lead_m, exp_exp, exp_formal in [
            (60, True, True),
            (45, True, True),
            (30, True, True),
            (15, True, True),  # T-15 is NOT a betting close when XI & fresh price verified!
            (5, True, True),
            (0, False, False),  # Kickoff blocked
            (-10, False, False),  # Post-kickoff blocked
        ]:
            dec_t = ko - timedelta(minutes=lead_m)
            cap_t = dec_t - timedelta(minutes=5)
            pol = evaluate_prematch_temporal_policy(
                scouting_start_utc=scout_t,
                evaluation_start_utc=eval_t,
                formal_decision_utc=dec_t,
                kickoff_utc=ko,
                bwin_captured_at_utc=cap_t,
                target_status="NS" if lead_m > 0 else "1H",
                lineup_status="LINEUPS_API_CONFIRMED",
                identity_consistent=True,
                predictive_calibration_accredited=True,
                commercial_settlement_verified=True,
            )
            self.assertEqual(pol["exploratory_allowed"], exp_exp, msg=f"lead={lead_m}")
            self.assertEqual(pol["formal_evaluation_eligible"], exp_formal, msg=f"lead={lead_m}")

        # Without official XI or calibration, exploratory is allowed at T-30 but formal BET is blocked
        pol_no_xi = evaluate_prematch_temporal_policy(
            scouting_start_utc=scout_t,
            evaluation_start_utc=eval_t,
            formal_decision_utc=ko - timedelta(minutes=30),
            kickoff_utc=ko,
            bwin_captured_at_utc=ko - timedelta(minutes=35),
            lineup_status="LINEUPS_PROBABLE_ONLY",
            predictive_calibration_accredited=False,
            commercial_settlement_verified=False,
        )
        self.assertTrue(pol_no_xi["exploratory_allowed"])
        self.assertFalse(pol_no_xi["formal_bet_authorized"])
        self.assertIn("OFFICIAL_XI_REQUIRED(LINEUPS_PROBABLE_ONLY)", pol_no_xi["formal_blocks"])
        self.assertIn("PREDICTIVE_CALIBRATION_PENDING", pol_no_xi["formal_blocks"])


if __name__ == "__main__":
    unittest.main()
