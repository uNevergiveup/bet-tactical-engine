import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from bet_engine.context.closing_brief import (
    audit_prefinalist_player_attributions,
    build_closing_brief,
)
from bet_engine.context.hour_batch_players import link_player_props
from bet_engine.markets.bwin_catalog import extract_bwin_catalog


class ClosingBriefAndEnrichmentTests(unittest.TestCase):
    def test_1_bwin_catalog_documents_props_cards_and_collective_settlement_policies(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            txt = Path(td) / "cuotas.txt"
            txt.write_text(
                "Event ID: 7916725\n"
                "Captura: 2026-12-01T19:32:09Z | Selecciones: 4\n\n"
                "MERCADO: Jugador - Total de faltas (2+)\n"
                "Jack Rudoni : 2.90\n\n"
                "MERCADO: Más tarjetas\n"
                "Ipswich Town : 1.90\n"
                "X : 3.60\n"
                "Coventry City : 2.80\n",
                encoding="utf-8",
            )
            cat = extract_bwin_catalog(
                txt,
                event_id="7916725",
                fixture_id=1557491,
                home_name="Coventry City",
                away_name="Ipswich Town",
            )
            policies = cat["settlement_policies"]
            self.assertIn("bwin-opta-on-target-v1", policies)
            self.assertIn("bwin-opta-player-props-v1", policies)
            self.assertIn("bwin-cards-standard-v1", policies)
            self.assertIn("bwin-opta-collective-counts-v1", policies)

            by_fam = {e["market_family"]: e for e in cat["entries"]}
            fouls_entry = by_fam["PLAYER_FOULS_COMMITTED"]
            self.assertEqual(fouls_entry["settlement_status"], "SETTLEMENT_UNVERIFIED")
            self.assertEqual(fouls_entry["settlement_provider"], "OPTA_STATS_PERFORM")
            self.assertEqual(fouls_entry["settlement_basis"], "BWIN_ES_STANDARD_OPTA_PLAYER_STATS_RULES")

            cards_entry = by_fam["CARDS_MOST"]
            self.assertEqual(cards_entry["settlement_provider"], "OPTA_OR_OFFICIAL_COMPETITION_FEED")
            self.assertEqual(cards_entry["settlement_basis"], "BWIN_ES_STANDARD_DISCIPLINARY_CARDS_RULES")

    def test_2_player_history_enriches_opponent_score_formation_grid_coach_and_micro(self) -> None:
        cutoff = datetime(2026, 12, 1, 19, 30, tzinfo=timezone.utc)
        acquired = datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc)
        obs = []
        history = {}
        for idx in range(4):
            fid = 1500 + idx
            ko = f"2026-11-{10 + idx:02d}T15:00:00+00:00"
            obs.append({
                "fixture_id": fid,
                "kickoff_utc": ko,
                "acquired_at_utc": acquired.isoformat(),
                "status": "FT",
                "team_id": 1346,
                "opponent_id": 63,
                "league_id": 39,
                "season": 2026,
                "venue": "away",
            })
            raw = {
                "fixture": {"id": fid, "date": ko, "status": {"short": "FT"}},
                "league": {"id": 39, "season": 2026},
                "teams": {
                    "home": {"id": 63, "name": "Leeds"},
                    "away": {"id": 1346, "name": "Coventry"},
                },
                "goals": {"home": 3, "away": 0},
                "score": {"halftime": {"home": 2, "away": 0}},
                "lineups": [{
                    "team": {"id": 1346, "name": "Coventry"},
                    "formation": "3-4-2-1",
                    "coach": {"id": 20, "name": "F. Lampard"},
                    "startXI": [{"player": {"id": 20372, "name": "J. Rudoni", "grid": "4:1"}}],
                }],
                "statistics": [{
                    "team": {"id": 1346},
                    "statistics": [
                        {"type": "Ball Possession", "value": "46%"},
                        {"type": "Total Shots", "value": 8},
                        {"type": "Fouls", "value": 11},
                    ],
                }],
                "players": [{
                    "team": {"id": 1346},
                    "players": [{
                        "player": {"id": 20372, "name": "Jack Rudoni"},
                        "statistics": [{
                            "games": {"minutes": 65, "substitute": False, "position": "M"},
                            "fouls": {"committed": 1, "drawn": 2},
                            "tackles": {"total": 0},
                            "duels": {"total": 11},
                            "shots": {"total": 1, "on": 0},
                            "cards": {"yellow": 0},
                        }],
                    }],
                }],
            }
            history[fid] = [(acquired, raw, {"path": "cache.json", "sha256": f"h{idx}", "retrieved_at_utc": acquired.isoformat()})]

        match = {
            "fixture_id": 1557491,
            "home_id": 1346,
            "away_id": 57,
            "league_id": 39,
            "season": 2026,
            "statistical_observations": {"home": obs, "away": []},
        }
        entries = [{
            "selection_id": "sel_rudoni",
            "target_scope": "PLAYER",
            "temporal_scope": "FT",
            "market_family": "PLAYER_FOULS_COMMITTED",
            "line": "2",
            "direction": "2+",
            "target_entity": "Jack Rudoni",
        }]
        linked, _, _ = link_player_props(entries, history, match, cutoff)
        ev = linked["sel_rudoni"]
        self.assertEqual(ev["recent_coach_in_sample"], "F. Lampard")
        g0 = ev["sample"][0]
        self.assertEqual(g0["opponent"], "Leeds")
        self.assertEqual(g0["score_ft"], "0-3")
        self.assertEqual(g0["score_ht"], "0-2")
        self.assertEqual(g0["result"], "L")
        self.assertEqual(g0["team_formation"], "3-4-2-1")
        self.assertEqual(g0["grid"], "4:1")
        self.assertEqual(g0["team_possession_pct"], 46)
        self.assertEqual(g0["micro"]["fouls_drawn"], 2)
        self.assertEqual(g0["micro"]["tackles"], 0)

    def test_3_club_attribution_warning_and_closing_brief_without_anchoring(self) -> None:
        roster = [
            {"role": "TITULAR", "player_id": 20372, "name": "J. Rudoni", "side": "home", "pos": "M", "grid": "4:2"},
            {"role": "SUPLENTE", "player_id": 15799, "name": "F. Onyeka", "side": "home", "pos": "M", "grid": None},
            {"role": "TITULAR", "player_id": 2823, "name": "S. Lukić", "side": "away", "pos": "M", "grid": "3:1"},
            {"role": "SUPLENTE", "player_id": 36927, "name": "Z. Flemming", "side": "away", "pos": "F", "grid": None},
        ]
        linked_opts = [
            {"selection_literal": "Jack Rudoni", "market_family": "PLAYER_FOULS_COMMITTED", "line": "2",
             "player_evidence": {"player_id": 20372, "side": "home", "n_valid": 9, "hits": 5, "valid_minutes": 713,
                                 "threshold_at_least": 2, "sample": [{"minutes": 90, "role": "STARTER", "value": 1}]}},
            {"selection_literal": "Frank Onyeka", "market_family": "PLAYER_FOULS_COMMITTED", "line": "2",
             "player_evidence": {"player_id": 15799, "side": "home"}},
            {"selection_literal": "Sasa Lukic", "market_family": "PLAYER_FOULS_COMMITTED", "line": "2",
             "player_evidence": {"player_id": 2823, "side": "away", "n_valid": 10, "hits": 8, "valid_minutes": 850,
                                 "threshold_at_least": 2, "sample": [{"minutes": 90, "role": "STARTER", "value": 3}]}},
            {"selection_literal": "Zian Flemming", "market_family": "PLAYER_FOULS_COMMITTED", "line": "2",
             "player_evidence": {"player_id": 36927, "side": "away"}},
        ]
        item = {
            "selection_id": "bf661e18b7f502aa",
            "role": "prefinalist",
            "market_header_literal": "Jugador - Total de faltas (2+)",
            "selection_literal": "Jack Rudoni",
            "settlement_status": "SETTLEMENT_UNVERIFIED",
            "price": {"status": "COMPARABLE", "odd_before": "2.95", "odd_after": "2.90"},
            "case_for": (
                "Coventry recibe a Ipswich en duelo directo. "
                "Bwin refuerza esa lectura al cotizar muy corto el eje combativo visitante "
                "(Lukic 1.49, Flemming 1.51, Onyeka 1.90 para 2+ faltas)."
            ),
            "lineup_condition": "Titular como interior.",
            "watch_players": ["Jack Rudoni", "Frank Onyeka", "Zian Flemming"],
            "player_evidence": linked_opts[0]["player_evidence"],
            "player_lineup_context": roster[0],
        }
        audit = audit_prefinalist_player_attributions(
            item=item,
            home_name="Coventry",
            away_name="Ipswich",
            api_roster=roster,
            linked_options=linked_opts,
            target_player_id=20372,
        )
        self.assertEqual(len(audit["club_attribution_warnings"]), 1)
        self.assertIn("Frank Onyeka", audit["club_attribution_warnings"][0])
        self.assertEqual(len(audit["benched_or_absent_support_players"]), 2)

        fixture_row = {
            "fixture_id": 1557491,
            "bwin_event_id": "7916725",
            "home": "Coventry",
            "away": "Ipswich",
            "status": "LIQUIDACION_PENDIENTE",
            "effective_lineup_mode": "xi-confirmado",
            "price_status": "RECENT_PREMATCH_SNAPSHOT",
            "lineup": {
                "lineup_status": "LINEUPS_API_CONFIRMED",
                "confirmed_complete_22": True,
                "formations": {"home": "4-2-3-1", "away": "4-2-3-1"},
                "coaches": {"home": {"id": 20, "name": "F. Lampard"}, "away": {"id": 44, "name": "G. O'Neil"}},
                "api_roster": roster,
            },
            "comparisons": [item],
            "execution_ticket": {"match_decision": "BET"},
        }
        catalog_doc = {
            "total_selections": 2,
            "settlement_policies": {"bwin-opta-player-props-v1": {"settlement_provider": "OPTA_STATS_PERFORM"}},
            "entries": [
                {"selection_id": "s_lukic", "temporal_scope": "FT", "market_family": "PLAYER_FOULS_COMMITTED",
                 "market_header_literal": "Jugador - Total de faltas (2+)", "selection_literal": "Sasa Lukic",
                 "line": "2", "odd": "1.43", "settlement_status": "SETTLEMENT_UNVERIFIED"},
                {"selection_id": "s_g25", "temporal_scope": "FT", "market_family": "GOALS_FT",
                 "market_header_literal": "Total de goles", "selection_literal": "Más de 2,5",
                 "line": "2.5", "odd": "1.68", "settlement_status": "VERIFIED_STANDARD"},
            ],
        }
        brief = build_closing_brief(
            fixture_row=fixture_row,
            packet_fixture={"priced_and_linked_options": linked_opts, "contradictions": ["OPPOSITE_RECENT_TRENDS"]},
            catalog_doc=catalog_doc,
            research_audit={"accepted": [], "rejected": [], "ignored": []},
        )
        raw_json = json.dumps(brief, ensure_ascii=False)
        self.assertNotIn("execution_ticket", raw_json)
        self.assertEqual(brief["integrity"]["lineup_verified"]["coaches"]["home"]["name"], "F. Lampard")
        self.assertEqual(len(brief["post_xi_pivot_board"]["collective_key_lines"]), 1)
        starter_board = brief["post_xi_pivot_board"]["confirmed_starters_prop_board"]
        self.assertEqual(len(starter_board), 1)
        self.assertEqual(starter_board[0]["name"], "S. Lukić")
        self.assertIn("8/10", starter_board[0]["offers"][0]["hist"])


if __name__ == "__main__":
    unittest.main()
