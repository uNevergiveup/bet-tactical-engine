"""Capa 2 del Ledger SQLite: indexación de cachés de API-Football (`api_cache_index`)
y extracción normalizada de estadísticas históricas de equipo (`api_fixture_stats`) y
jugador (`api_player_stats`).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from bet_engine.ledger import store
from prematch_cache_record import unpack_record

_CACHE_NAMESPACE = "prematch-phase1-shared-v1"


def _sha256_bytes(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _int_or_none(val: Any) -> int | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _float_or_none(val: Any) -> float | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _pct_or_none(val: Any) -> int | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(round(val))
    text = str(val).strip().rstrip("%").strip()
    try:
        return int(round(float(text)))
    except ValueError:
        return None


def _norm_params(params: dict[str, Any] | None) -> tuple[dict[str, str], str]:
    cleaned = {
        str(k): str(v).lower() if isinstance(v, bool) else str(v)
        for k, v in (params or {}).items()
        if v is not None
    }
    ordered = dict(sorted(cleaned.items()))
    return ordered, urlencode(list(ordered.items()))


def _cache_token(endpoint: str, params: dict[str, Any] | None) -> tuple[str, str]:
    _, query = _norm_params(params)
    token = hashlib.sha256(f"{_CACHE_NAMESPACE}:{endpoint}?{query}".encode()).hexdigest()[:24]
    return token, query


def _extract_fixture_stats_rows(
    endpoint: str,
    params: dict[str, str],
    response: list[Any],
    *,
    source_sha256: str,
    fetched_at_utc: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if endpoint == "fixtures/statistics":
        fid = _int_or_none(params.get("fixture"))
        if fid is None:
            return rows
        for team_block in response:
            if not isinstance(team_block, dict):
                continue
            team = team_block.get("team") or {}
            tid = _int_or_none(team.get("id"))
            if tid is None:
                continue
            stat_map = {
                str(s.get("type") or "").strip(): s.get("value")
                for s in (team_block.get("statistics") or [])
                if isinstance(s, dict)
            }
            rows.append({
                "fixture_id": fid,
                "team_id": tid,
                "team_name": team.get("name"),
                "shots_on_goal": _int_or_none(stat_map.get("Shots on Goal")),
                "shots_off_goal": _int_or_none(stat_map.get("Shots off Goal")),
                "total_shots": _int_or_none(stat_map.get("Total Shots")),
                "blocked_shots": _int_or_none(stat_map.get("Blocked Shots")),
                "shots_insidebox": _int_or_none(stat_map.get("Shots insidebox")),
                "shots_outsidebox": _int_or_none(stat_map.get("Shots outsidebox")),
                "fouls": _int_or_none(stat_map.get("Fouls")),
                "corner_kicks": _int_or_none(stat_map.get("Corner Kicks")),
                "offsides": _int_or_none(stat_map.get("Offsides")),
                "ball_possession_pct": _pct_or_none(stat_map.get("Ball Possession")),
                "yellow_cards": _int_or_none(stat_map.get("Yellow Cards")),
                "red_cards": _int_or_none(stat_map.get("Red Cards")),
                "goalkeeper_saves": _int_or_none(stat_map.get("Goalkeeper Saves")),
                "total_passes": _int_or_none(stat_map.get("Total passes")),
                "passes_accurate": _int_or_none(stat_map.get("Passes accurate")),
                "passes_pct": _pct_or_none(stat_map.get("Passes %")),
                "expected_goals": _float_or_none(stat_map.get("expected_goals")),
                "source_sha256": source_sha256,
                "fetched_at_utc": fetched_at_utc,
            })
    elif endpoint == "fixtures":
        for fx in response:
            if not isinstance(fx, dict) or not fx.get("statistics"):
                continue
            fid = _int_or_none((fx.get("fixture") or {}).get("id"))
            if fid is None:
                continue
            rows.extend(_extract_fixture_stats_rows(
                "fixtures/statistics",
                {"fixture": str(fid)},
                fx.get("statistics") or [],
                source_sha256=source_sha256,
                fetched_at_utc=fetched_at_utc,
            ))
    return rows


def _extract_player_stats_rows(
    endpoint: str,
    params: dict[str, str],
    response: list[Any],
    *,
    source_sha256: str,
    fetched_at_utc: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if endpoint == "fixtures/players":
        fid = _int_or_none(params.get("fixture"))
        if fid is None:
            return rows
        for team_block in response:
            if not isinstance(team_block, dict):
                continue
            team = team_block.get("team") or {}
            tid = _int_or_none(team.get("id"))
            if tid is None:
                continue
            t_name = team.get("name")
            for p_entry in team_block.get("players") or []:
                if not isinstance(p_entry, dict):
                    continue
                p_info = p_entry.get("player") or {}
                pid = _int_or_none(p_info.get("id"))
                p_name = str(p_info.get("name") or "").strip()
                if pid is None or not p_name:
                    continue
                stats_list = p_entry.get("statistics") or []
                st = stats_list[0] if stats_list and isinstance(stats_list[0], dict) else {}
                games = st.get("games") or {}
                shots = st.get("shots") or {}
                goals = st.get("goals") or {}
                passes = st.get("passes") or {}
                tackles = st.get("tackles") or {}
                duels = st.get("duels") or {}
                fouls = st.get("fouls") or {}
                cards = st.get("cards") or {}
                rows.append({
                    "fixture_id": fid,
                    "team_id": tid,
                    "team_name": t_name,
                    "player_id": pid,
                    "player_name": p_name,
                    "minutes": _int_or_none(games.get("minutes")),
                    "shirt_number": _int_or_none(games.get("number")),
                    "pos": games.get("position"),
                    "substitute": None if games.get("substitute") is None else int(bool(games.get("substitute"))),
                    "captain": None if games.get("captain") is None else int(bool(games.get("captain"))),
                    "rating": _float_or_none(games.get("rating")),
                    "shots_total": _int_or_none(shots.get("total")),
                    "shots_on": _int_or_none(shots.get("on")),
                    "goals_total": _int_or_none(goals.get("total")),
                    "goals_assists": _int_or_none(goals.get("assists")),
                    "passes_total": _int_or_none(passes.get("total")),
                    "passes_key": _int_or_none(passes.get("key")),
                    "tackles_total": _int_or_none(tackles.get("total")),
                    "duels_total": _int_or_none(duels.get("total")),
                    "duels_won": _int_or_none(duels.get("won")),
                    "fouls_drawn": _int_or_none(fouls.get("drawn")),
                    "fouls_committed": _int_or_none(fouls.get("committed")),
                    "yellow_cards": _int_or_none(cards.get("yellow")),
                    "red_cards": _int_or_none(cards.get("red")),
                    "source_sha256": source_sha256,
                    "fetched_at_utc": fetched_at_utc,
                })
    elif endpoint == "fixtures":
        for fx in response:
            if not isinstance(fx, dict) or not fx.get("players"):
                continue
            fid = _int_or_none((fx.get("fixture") or {}).get("id"))
            if fid is None:
                continue
            rows.extend(_extract_player_stats_rows(
                "fixtures/players",
                {"fixture": str(fid)},
                fx.get("players") or [],
                source_sha256=source_sha256,
                fetched_at_utc=fetched_at_utc,
            ))
    return rows


def parse_cache_blob(
    file_path: Path,
    raw_bytes: bytes,
    *,
    source_kind: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]] | None:
    """Parsea un JSON de caché (`phase1`, `legacy_generate_context`, `legacy_preselection`)."""
    try:
        doc = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None

    file_sha = _sha256_bytes(raw_bytes)
    resolved_path = str(file_path.resolve())

    if source_kind == "phase1" or (doc.get("schema") == "phase1-shared-cache-v1") or (
        doc.get("endpoint") and doc.get("fetched_at_utc") and isinstance(doc.get("response"), list)
    ):
        kind = "phase1"
        endpoint = str(doc.get("endpoint") or "")
        params_raw = doc.get("parameters") if isinstance(doc.get("parameters"), dict) else {}
        ordered, query = _norm_params(params_raw)
        if not query and isinstance(doc.get("query"), str):
            query = doc["query"]
        token, _ = _cache_token(endpoint, ordered)
        fetched_iso = str(doc.get("fetched_at_utc") or "")
        response = doc.get("response")
        if not isinstance(response, list):
            raw_p = doc.get("raw_payload")
            response = raw_p.get("response") if isinstance(raw_p, dict) else None
        if not endpoint or not isinstance(response, list) or not fetched_iso:
            return None
        ttl = _int_or_none(doc.get("ttl_seconds"))
        completeness = doc.get("completeness")
        cache_kind = doc.get("cache_kind") or ("positive" if response else "negative")
        payload_sha = doc.get("payload_sha256")
    elif source_kind == "legacy_preselection" or (doc.get("retrieved_at_utc") and doc.get("endpoint")):
        kind = "legacy_preselection"
        endpoint = str(doc.get("endpoint") or "")
        params_raw = doc.get("parameters") if isinstance(doc.get("parameters"), dict) else {}
        ordered, query = _norm_params(params_raw)
        token, _ = _cache_token(endpoint, ordered)
        fetched_iso = str(doc.get("retrieved_at_utc") or "")
        response = doc.get("response")
        if not endpoint or not isinstance(response, list) or not fetched_iso:
            return None
        ttl = None
        completeness = None
        cache_kind = "positive" if response else "negative"
        payload_sha = None
    else:
        try:
            unpacked, dt = unpack_record(doc)
        except (ValueError, KeyError, TypeError):
            return None
        if not isinstance(unpacked, dict) or not isinstance(unpacked.get("response"), list) or dt is None:
            return None
        endpoint = str(unpacked.get("get") or "")
        if not endpoint:
            return None
        kind = "legacy_generate_context"
        params_raw = unpacked.get("parameters") if isinstance(unpacked.get("parameters"), dict) else {}
        ordered, query = _norm_params(params_raw)
        token, _ = _cache_token(endpoint, ordered)
        fetched_iso = dt.astimezone(timezone.utc).isoformat()
        response = unpacked["response"]
        ttl = None
        completeness = None
        cache_kind = "positive" if response else "negative"
        payload_sha = None

    cache_row = {
        "cache_key": token,
        "source_kind": kind,
        "endpoint": endpoint,
        "query": query,
        "params_json": json.dumps(ordered, ensure_ascii=False, sort_keys=True),
        "fixture_id": _int_or_none(ordered.get("fixture") or ordered.get("id")),
        "team_id": _int_or_none(ordered.get("team")),
        "league_id": _int_or_none(ordered.get("league")),
        "season": _int_or_none(ordered.get("season")),
        "fetched_at_utc": fetched_iso,
        "ttl_seconds": ttl,
        "completeness": completeness,
        "cache_kind": cache_kind,
        "results_count": len(response),
        "file_path": resolved_path,
        "file_sha256": file_sha,
        "payload_sha256": payload_sha,
        "bytes": len(raw_bytes),
    }
    fx_stats = _extract_fixture_stats_rows(
        endpoint, ordered, response, source_sha256=file_sha, fetched_at_utc=fetched_iso,
    )
    pl_stats = _extract_player_stats_rows(
        endpoint, ordered, response, source_sha256=file_sha, fetched_at_utc=fetched_iso,
    )
    return cache_row, fx_stats, pl_stats


def record_cache_file(
    db_path: Path | str,
    file_path: Path | str,
    *,
    source_kind: str | None = None,
) -> dict[str, int]:
    """Indexa un único archivo de caché en SQLite."""
    p = Path(file_path)
    if not p.is_file():
        return {"cache_upserted": 0, "fixture_stats_upserted": 0, "player_stats_upserted": 0}
    parsed = parse_cache_blob(p, p.read_bytes(), source_kind=source_kind)
    if parsed is None:
        return {"cache_upserted": 0, "fixture_stats_upserted": 0, "player_stats_upserted": 0}
    c_row, fx_rows, pl_rows = parsed
    return store.upsert_api_cache_batch(db_path, [c_row], fx_rows, pl_rows)


def ingest_api_caches(outputs_root: Path | str, db_path: Path | str) -> dict[str, Any]:
    """Indexa en lote las cachés de API-Football (`outputs/.api_football_history_cache` y `outputs/data/cache`)."""
    out = Path(outputs_root)
    existing = store.fetch_indexed_cache_signatures(db_path)

    sources: list[tuple[Path, str]] = []
    hist_dir = out / ".api_football_history_cache"
    if hist_dir.is_dir():
        for p in sorted(hist_dir.rglob("*.json")):
            if not p.name.startswith("."):
                sources.append((p, "phase1"))
    data_cache = out / "data" / "cache"
    if data_cache.is_dir():
        for p in sorted(data_cache.glob("*.json")):
            if not p.name.startswith("."):
                sources.append((p, "legacy_generate_context"))
        pre_dir = data_cache / "preselect_api"
        if pre_dir.is_dir():
            for p in sorted(pre_dir.glob("*.json")):
                if not p.name.startswith("."):
                    sources.append((p, "legacy_preselection"))

    totals: dict[str, Any] = {
        "db_path": str(db_path),
        "scanned": len(sources),
        "skipped_unchanged": 0,
        "skipped_unreadable": 0,
        "cache_upserted": 0,
        "fixture_stats_upserted": 0,
        "player_stats_upserted": 0,
    }

    batch_c: list[dict[str, Any]] = []
    batch_fx: list[dict[str, Any]] = []
    batch_pl: list[dict[str, Any]] = []

    def _flush() -> None:
        if not batch_c:
            return
        res = store.upsert_api_cache_batch(db_path, batch_c, batch_fx, batch_pl)
        totals["cache_upserted"] += res["cache_upserted"]
        totals["fixture_stats_upserted"] += res["fixture_stats_upserted"]
        totals["player_stats_upserted"] += res["player_stats_upserted"]
        batch_c.clear()
        batch_fx.clear()
        batch_pl.clear()

    for path, kind in sources:
        try:
            blob = path.read_bytes()
        except OSError:
            totals["skipped_unreadable"] += 1
            continue
        resolved = str(path.resolve())
        digest = _sha256_bytes(blob)
        if existing.get(resolved) == digest:
            totals["skipped_unchanged"] += 1
            continue
        parsed = parse_cache_blob(path, blob, source_kind=kind)
        if parsed is None:
            totals["skipped_unreadable"] += 1
            continue
        c_row, fx_rows, pl_rows = parsed
        batch_c.append(c_row)
        batch_fx.extend(fx_rows)
        batch_pl.extend(pl_rows)
        if len(batch_c) >= 400:
            _flush()

    _flush()
    return totals
