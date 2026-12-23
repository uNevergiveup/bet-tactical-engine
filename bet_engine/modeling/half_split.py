"""Reparto 1.ª / 2.ª parte de córners y tarjetas por equipo (P8 fase 3, 2026-12-06).

Lee `api_fixture_stats_half` (ver `bet_engine/ledger/half_stats.py`) para los partidos del
historial del bundle y devuelve, por métrica, la fracción esperada en la 1.ª parte de cada equipo
(`half_stats_markets.team_share`): lo que saca el propio equipo y lo que concede el rival, hasta
10 partidos con datos, encogido hacia la media de todos los partidos de la tabla. Un partido con todas
las estadísticas a 0 es un bloque vacío de API-Football: no cuenta ni ocupa sitio (2026-12-23).

Vive fuera de distributions.py/observation_store.py a propósito (hash de calibración).
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from typing import Any

from bet_engine.ledger.half_stats import _FIELDS, ensure_table, half_rows, has_data
from bet_engine.markets.half_stats_markets import HISTORY, SHRINK_K, team_share

DEFAULT_DB = Path(__file__).resolve().parents[2] / "outputs" / "ledger" / "ledger.sqlite"
FALLBACK_SHARE = {"corners": 0.474, "cards": 0.36}  # medias de 816 partidos (2026-12-06), por si la tabla está vacía
MIN_FIXTURES_FOR_LEAGUE_SHARE = 50


def _value(row: dict, metric: str) -> int:
    if metric == "corners":
        return int(row["corner_kicks"] or 0)
    return int(row["yellow_cards"] or 0) + 2 * int(row["red_cards"] or 0)


def _ok(row: dict, metric: str) -> bool:
    return bool(row["corners_ok"] if metric == "corners" else row["cards_ok"])


@lru_cache(maxsize=8)
def _league_share_cached(db_path: str, mtime: float) -> dict[str, tuple[float, int]]:
    out = {}
    any_stat = " + ".join(f"COALESCE({f}, 0)" for f in _FIELDS)
    with closing(sqlite3.connect(db_path)) as conn:
        for metric, ok, expr in (("corners", "corners_ok", "corner_kicks"),
                                 ("cards", "cards_ok", "yellow_cards + 2 * red_cards")):
            h1, h2, n = conn.execute(
                f"SELECT SUM(CASE WHEN half = 1 THEN {expr} END), SUM(CASE WHEN half = 2 THEN {expr} END), "
                f"COUNT(DISTINCT fixture_id) FROM api_fixture_stats_half WHERE {ok} = 1 AND fixture_id IN "
                f"(SELECT fixture_id FROM api_fixture_stats_half GROUP BY fixture_id HAVING SUM({any_stat}) > 0)"
            ).fetchone()
            if n and n >= MIN_FIXTURES_FOR_LEAGUE_SHARE and (h1 or 0) + (h2 or 0) > 0:
                out[metric] = (h1 / (h1 + h2), int(n))
    return out


def league_share(db_path: Path | str | None, metric: str) -> tuple[float, int]:
    """(fracción en la 1.ª parte, partidos) de todos los partidos con datos; media fija si no hay."""
    if db_path is not None and Path(db_path).is_file():
        ensure_table(db_path)
        found = _league_share_cached(str(db_path), Path(db_path).stat().st_mtime).get(metric)
        if found:
            return found
    return FALLBACK_SHARE[metric], 0


def _team_rows(history: Any, rows: dict, metric: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """([(1.ª, partido)] propios, [(1.ª, partido)] del rival) en los últimos partidos con datos."""
    own, conceded = [], []
    for m in sorted(history, key=lambda x: str(x.kickoff_utc), reverse=True):
        teams = rows.get(m.fixture_id) or {}
        if not has_data(teams):
            continue
        mine, theirs = teams.get(m.team_id), teams.get(m.opponent_id)
        if not mine or not theirs or not all(_ok(mine[n], metric) and _ok(theirs[n], metric) for n in (1, 2)):
            continue
        own.append((_value(mine[1], metric), _value(mine[1], metric) + _value(mine[2], metric)))
        conceded.append((_value(theirs[1], metric), _value(theirs[1], metric) + _value(theirs[2], metric)))
        if len(own) >= HISTORY:
            break
    return own, conceded


def half_profile(bundle: Any, db_path: Path | str | None = DEFAULT_DB) -> dict[str, dict[str, Any]]:
    """{"corners"|"cards": {share_home, sd_home, share_away, sd_away, n_home, n_away, league_share, warnings}}."""
    fids = [m.fixture_id for m in tuple(bundle.home_matches) + tuple(bundle.away_matches)]
    rows = half_rows(db_path, fids) if db_path is not None else {}
    out = {}
    for metric in ("corners", "cards"):
        base, n_league = league_share(db_path, metric)
        k = SHRINK_K[metric]
        own_h, conc_h = _team_rows(bundle.home_matches, rows, metric)
        own_a, conc_a = _team_rows(bundle.away_matches, rows, metric)
        # Local: lo que saca el local y lo que concede el visitante; visitante, al revés.
        s_h, sd_h, n_h = team_share(own_h, conc_a, league_share=base, k=k)
        s_a, sd_a, n_a = team_share(own_a, conc_h, league_share=base, k=k)
        warnings = []
        if not (own_h or conc_a) or not (own_a or conc_h):
            warnings.append("HALF_SHARE_LEAGUE_ONLY")
        if n_league == 0:
            warnings.append("HALF_SHARE_FIXED_FALLBACK")
        out[metric] = {"share_home": s_h, "sd_home": sd_h, "share_away": s_a, "sd_away": sd_a,
                       "n_home": n_h, "n_away": n_a, "matches_home": len(own_h), "matches_away": len(own_a),
                       "league_share": base, "league_fixtures": n_league, "warnings": warnings}
    return out
