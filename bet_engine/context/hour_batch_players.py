"""Join catalogued player props to timestamped API-Football observations."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from bet_engine.context.evidence_aggregator import (
    MIN_PLAYER_SAMPLE_MATCHES, MIN_PLAYER_SAMPLE_MINUTES, _norm_name,
)
from prematch_cache_record import acquisition_before, historical_available, temporal_stamp


METRICS = {
    "PLAYER_SHOTS": ("total_shots", (("shots", "total"),)),
    "PLAYER_ON_TARGET": ("shots_on_target", (("shots", "on"),)),
    "PLAYER_FOULS_COMMITTED": ("fouls_committed", (("fouls", "committed"),)),
    "PLAYER_ASSISTS": ("assists", (("goals", "assists"),)),
    "PLAYER_CARDS": ("yellow_cards_proxy", (("cards", "yellow"),)),
    "PLAYER_GOAL_OR_ASSIST": ("goals_plus_assists", (("goals", "total"), ("goals", "assists"))),
}


def load_player_history(preselection, ranked_sources, fixture_ids, cutoff):
    """Read only the cache versions cited by this run and index historical fixtures once."""
    refs = list(ranked_sources.get("raw_cache_sources") or [])
    for request in preselection.get("api_request_ledger") or []:
        if request.get("endpoint") == "fixtures":
            refs.extend(request.get("cache_sources") or [])
            refs.append({"path": request.get("cache_path"), "sha256": request.get("cache_sha256")})
    records = defaultdict(list)
    keys = {(ref.get("path"), ref.get("sha256")) for ref in refs if ref.get("path") and ref.get("sha256")}
    for path, digest in sorted(keys):
        original = Path(path)
        for candidate in (original, original.parent / "versions" / f"{digest}.json"):
            try:
                data = candidate.read_bytes()
                if sha256(data).hexdigest() != digest:
                    continue
                payload = json.loads(data)
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict) or payload.get("endpoint") != "fixtures":
                break
            acquired = temporal_stamp(payload.get("retrieved_at_utc"))
            if acquired is None or acquired > cutoff:
                break
            source = {"path": str(candidate), "sha256": digest, "retrieved_at_utc": acquired.isoformat()}
            for raw in payload.get("response") or []:
                if not isinstance(raw, dict) or not raw.get("players"):
                    continue
                fixture = raw.get("fixture") or {}
                if (fixture.get("id") in fixture_ids and (fixture.get("status") or {}).get("short") == "FT"
                        and historical_available(raw, acquired)):
                    records[fixture["id"]].append((acquired, raw, source))
            break
    return {fid: sorted(items, key=lambda record: record[0], reverse=True) for fid, items in records.items()}


def _parse_pct(value):
    if value is None:
        return None
    if isinstance(value, (int, float)) and isfinite(value):
        return int(round(value))
    text = str(value).strip().rstrip("%").strip()
    return int(text) if text.isdigit() else None


def _extract_fixture_team_context(raw, team_id, home):
    teams = raw.get("teams") or {}
    opp_block = (teams.get("away") if home else teams.get("home")) or {}
    ctx = {}
    if opp_block.get("name"):
        ctx["opponent"] = str(opp_block["name"])
    goals = raw.get("goals") or {}
    gf = _count(goals.get("home" if home else "away"))
    ga = _count(goals.get("away" if home else "home"))
    if gf is not None and ga is not None:
        gf_i, ga_i = int(gf), int(ga)
        ctx["score_ft"] = f"{gf_i}-{ga_i}"
        ctx["result"] = "W" if gf_i > ga_i else ("L" if gf_i < ga_i else "D")
    ht = ((raw.get("score") or {}).get("halftime")) or {}
    ht_gf = _count(ht.get("home" if home else "away"))
    ht_ga = _count(ht.get("away" if home else "home"))
    if ht_gf is not None and ht_ga is not None:
        ctx["score_ht"] = f"{int(ht_gf)}-{int(ht_ga)}"

    grid_by_pid = {}
    coach_name = None
    for lu in raw.get("lineups") or []:
        if not isinstance(lu, dict) or (lu.get("team") or {}).get("id") != team_id:
            continue
        if lu.get("formation"):
            ctx["team_formation"] = str(lu["formation"])
        if isinstance(lu.get("coach"), dict) and lu["coach"].get("name"):
            coach_name = str(lu["coach"]["name"])
        for starter in lu.get("startXI") or []:
            p_info = (starter.get("player") if isinstance(starter, dict) else None) or {}
            if isinstance(p_info.get("id"), int) and p_info.get("grid"):
                grid_by_pid[p_info["id"]] = str(p_info["grid"])
        break

    for st_block in raw.get("statistics") or []:
        if not isinstance(st_block, dict) or (st_block.get("team") or {}).get("id") != team_id:
            continue
        stat_map = {
            str(item.get("type")): item.get("value")
            for item in (st_block.get("statistics") or [])
            if isinstance(item, dict) and item.get("type")
        }
        poss = _parse_pct(stat_map.get("Ball Possession"))
        t_shots = _count(stat_map.get("Total Shots"))
        t_fouls = _count(stat_map.get("Fouls"))
        if poss is not None:
            ctx["team_possession_pct"] = poss
        if t_shots is not None:
            ctx["team_shots"] = int(t_shots)
        if t_fouls is not None:
            ctx["team_fouls"] = int(t_fouls)
        break

    return ctx, grid_by_pid, coach_name


def _extract_player_micro(stats_obj, primary_metric):
    micro_candidates = {
        "fouls_drawn": ("fouls", "drawn"),
        "fouls_committed": ("fouls", "committed"),
        "tackles": ("tackles", "total"),
        "duels": ("duels", "total"),
        "total_shots": ("shots", "total"),
        "shots_on_target": ("shots", "on"),
        "yellow_cards": ("cards", "yellow"),
    }
    micro = {}
    for label, (blk, key) in micro_candidates.items():
        if label == primary_metric:
            continue
        val = _count((stats_obj.get(blk) or {}).get(key))
        if val is not None:
            micro[label] = int(val) if float(val).is_integer() else val
    return micro


def _appearances(records, match, cutoff):
    players = defaultdict(dict)
    sources = {}
    coaches = {}
    for side, observations in (match.get("statistical_observations") or {}).items():
        if side not in ("home", "away"):
            continue
        team_id = match[f"{side}_id"]
        for row in sorted(observations, key=lambda item: str(item.get("kickoff_utc") or ""), reverse=True):
            fid = row.get("fixture_id")
            kickoff = temporal_stamp(row.get("kickoff_utc"))
            acquired = row.get("acquired_at_utc")
            if (row.get("status") != "FT" or fid == match["fixture_id"] or kickoff is None or kickoff >= cutoff
                    or (acquired and not acquisition_before(acquired, cutoff))
                    or row.get("team_id") != team_id or not row.get("opponent_id")
                    or (row.get("league_id"), row.get("season")) != (match["league_id"], match["season"])):
                continue
            for stamp, raw, source in records.get(fid, []):
                teams = raw.get("teams") or {}
                league = raw.get("league") or {}
                if (stamp > cutoff or temporal_stamp(raw["fixture"].get("date")) != kickoff
                        or (league.get("id"), league.get("season")) != (row["league_id"], row["season"])
                        or {(teams.get(s) or {}).get("id") for s in ("home", "away")} != {team_id, row["opponent_id"]}):
                    continue
                blocks = [block for block in raw["players"] if (block.get("team") or {}).get("id") == team_id]
                if len(blocks) != 1 or not blocks[0].get("players"):
                    continue
                home = (teams.get("home") or {}).get("id") == team_id
                if row.get("venue") in ("home", "away") and (row["venue"] == "home") != home:
                    continue
                fx_ctx, grid_by_pid, coach_name = _extract_fixture_team_context(raw, team_id, home)
                if coach_name and side not in coaches:
                    coaches[side] = coach_name
                reported = blocks[0]["players"]
                ids = Counter((player.get("player") or {}).get("id") for player in reported)
                for player in reported:
                    info = player.get("player") or {}
                    pid = info.get("id")
                    stats = player.get("statistics") or []
                    if type(pid) is not int or pid <= 0 or ids[pid] != 1 or not info.get("name") or len(stats) != 1:
                        continue
                    games = stats[0].get("games") or {}
                    minutes = _count(games.get("minutes"))
                    if not minutes:
                        continue
                    substitute = games.get("substitute")
                    role = "SUBSTITUTE" if substitute is True else "STARTER" if substitute is False else "UNKNOWN"
                    entry_row = {
                        "name": info["name"], "fixture_id": fid, "kickoff_utc": kickoff.isoformat(),
                        "venue": "home" if home else "away", "minutes": minutes, "position": games.get("position"),
                        "role": role, **fx_ctx, "stats": stats[0],
                    }
                    if pid in grid_by_pid:
                        entry_row["grid"] = grid_by_pid[pid]
                    players[side, pid][fid] = entry_row
                    sources[source["sha256"]] = source
                break
    return players, sources, coaches


def _count(value):
    return value if type(value) in (int, float) and isfinite(value) and value >= 0 else None


def _threshold(entry):
    family = entry["market_family"]
    if family in ("PLAYER_CARDS", "PLAYER_GOAL_OR_ASSIST"):
        return 1
    line = str(entry.get("line") or "")
    return int(line) if line.isdecimal() and int(line) > 0 and entry.get("direction") == f"{line}+" else None


def link_player_props(entries, history, match, cutoff):
    props = [entry for entry in entries if entry["target_scope"] == "PLAYER"]
    if not props:
        return {}, {"priced_player_options": 0, "by_family": {}}, []
    players, sources, coaches = _appearances(history, match, cutoff)
    names = defaultdict(set)
    for key, games in players.items():
        for game in games.values():
            names[_norm_name(game["name"])].add(key)

    linked, coverage = {}, defaultdict(Counter)
    for entry in props:
        family = entry["market_family"]
        status = "DESCRIPTIVE_XI_PENDING"
        threshold = _threshold(entry)
        matches = names[_norm_name(entry.get("target_entity"))]
        if entry["temporal_scope"] != "FT":
            status = "PERIOD_NOT_SUPPORTED"
        elif family not in METRICS or threshold is None:
            status = "STATISTIC_OR_THRESHOLD_NOT_IMPLEMENTED"
        elif not players:
            status = "NO_LINKED_PLAYER_HISTORY"
        elif len(matches) != 1:
            status = "AMBIGUOUS_PLAYER_NAME" if matches else "PLAYER_ID_NOT_RESOLVED_FROM_HISTORY"
        else:
            side, pid = next(iter(matches))
            games = players[side, pid]
            metric, fields = METRICS[family]
            sample = []
            for game in sorted(games.values(), key=lambda item: item["kickoff_utc"], reverse=True):
                values = [_count((game["stats"].get(block) or {}).get(key)) for block, key in fields]
                if all(value is not None for value in values):
                    row_out = {k: v for k, v in game.items() if k not in {"name", "stats"}}
                    micro = _extract_player_micro(game["stats"], metric)
                    if micro:
                        row_out["micro"] = micro
                    row_out["value"] = sum(values)
                    sample.append(row_out)
            minutes = sum(game["minutes"] for game in sample)
            if len(sample) < MIN_PLAYER_SAMPLE_MATCHES or minutes < MIN_PLAYER_SAMPLE_MINUTES:
                status = "INSUFFICIENT_OBSERVED_SAMPLE"
            else:
                ev_doc = {
                    "status": status, "player_id": pid, "side": side,
                    "identity_basis": "UNIQUE_NORMALIZED_NAME_IN_BOTH_CLUBS_HISTORICAL_SAMPLE",
                    "sample_competition_id": match["league_id"], "sample_season": match["season"],
                    "metric": metric, "threshold_at_least": threshold, "n_valid": len(sample),
                    "n_missing_metric_in_observed_appearances": len(games) - len(sample), "valid_minutes": minutes,
                    "hits": sum(game["value"] >= threshold for game in sample), "sample": sample,
                }
                if side in coaches:
                    ev_doc["recent_coach_in_sample"] = coaches[side]
                linked[entry["selection_id"]] = ev_doc
        coverage[family][status] += 1
    return linked, {"priced_player_options": len(props), "by_family": coverage}, list(sources.values())
