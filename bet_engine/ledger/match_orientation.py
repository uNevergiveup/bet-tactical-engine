"""Orientación local/visitante del marcador final (2026-12-23, Supercopa saudí, fixture 1660710).

En sede neutral API-Football puede cambiar quién es local entre la captura prepartido y el resultado:
Al-Nassr–Al-Ahli se analizó con Al-Nassr de local y volvió como Al-Ahli 1-3 Al-Nassr, así que
«Al Ahli o X» quedó ganada siendo perdida. Las claves (`home_win`, `double_chance_x2`...) usan el orden
prepartido, el de la tabla `fixtures`: antes de liquidar o mostrar un marcador se compara por id de
equipo y, si está invertido, se gira. Si los equipos no son los mismos no se usa el marcador.

Solo lectura: `liquidacion.json` conserva la respuesta tal como llegó.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable

SAME = "SAME"
SWAPPED = "SWAPPED"
MISMATCH = "MISMATCH"
UNKNOWN = "UNKNOWN"  # falta algún id: se deja como llegó, igual que antes de este control

_FLIP = {"home": "away", "away": "home"}


def reference_ids(db_path: Path | str | None, fixture_ids: Iterable[int]) -> dict[int, tuple[int, int]]:
    """{fixture_id: (id local, id visitante)} del orden prepartido guardado en `fixtures`."""
    ids = sorted({int(f) for f in fixture_ids})
    if db_path is None or not ids or not Path(db_path).is_file():
        return {}
    out: dict[int, tuple[int, int]] = {}
    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                marks = ", ".join("?" for _ in chunk)
                for fid, home, away in conn.execute(
                        f"SELECT fixture_id, home_id, away_id FROM fixtures WHERE fixture_id IN ({marks})", chunk):
                    if home is not None and away is not None:
                        out[fid] = (home, away)
    except sqlite3.Error:
        return {}
    return out


def orientation(home_id: Any, away_id: Any, reference: tuple[int, int] | None) -> str:
    if reference is None or home_id is None or away_id is None:
        return UNKNOWN
    if (home_id, away_id) == tuple(reference):
        return SAME
    return SWAPPED if (away_id, home_id) == tuple(reference) else MISMATCH


def _flip_sides(value: Any) -> Any:
    return {**value, "home": value.get("away"), "away": value.get("home")} if isinstance(value, dict) else value


def _flip_pair(value: Any) -> Any:
    return [value[1], value[0]] if isinstance(value, (list, tuple)) and len(value) == 2 else value


def drop_empty_stats(summary: dict[str, Any]) -> dict[str, Any]:
    """Los resúmenes guardados antes del 2026-12-23 convertían un bloque vacío de API-Football en ceros:
    un partido con todas las estadísticas de ambos equipos a 0 es «sin datos»."""
    stats = summary.get("team_stats")
    if isinstance(stats, dict) and stats and not any(v for side in stats.values() for v in (side or {}).values()):
        return {**summary, "team_stats": None}
    return summary


def orient_summary(summary: Any, reference: tuple[int, int] | None) -> dict[str, Any] | None:
    """`match_summary` (`match_facts.detail_summary`) en el orden prepartido; None si son otros equipos."""
    if not isinstance(summary, dict):
        return None
    summary = drop_empty_stats(summary)
    ids = summary.get("team_ids") or {}
    state = orientation(ids.get("home"), ids.get("away"), reference)
    if state == MISMATCH:
        return None
    if state != SWAPPED:
        return summary
    out = dict(summary)
    for key in ("fulltime", "halftime"):
        if key in out:
            out[key] = _flip_pair(out[key])
    for key in ("team_ids", "team_stats"):
        if key in out:
            out[key] = _flip_sides(out[key])
    if isinstance(out.get("goals"), list):
        out["goals"] = [[_FLIP.get(g[0], g[0]), *g[1:]] for g in out["goals"]]
    return out


def doc_state(doc: Any, reference: tuple[int, int] | None) -> str:
    ids = ((doc.get("match_summary") or {}).get("team_ids") or {}) if isinstance(doc, dict) else {}
    return orientation(ids.get("home"), ids.get("away"), reference)


def orient_final_doc(doc: Any, reference: tuple[int, int] | None) -> dict[str, Any] | None:
    """`liquidacion.json` de `final_scores` en el orden prepartido; None si son otros equipos."""
    if not isinstance(doc, dict):
        return None
    state = doc_state(doc, reference)
    if state == MISMATCH:
        return None
    if state != SWAPPED:
        summary = doc.get("match_summary")
        return {**doc, "match_summary": drop_empty_stats(summary)} if isinstance(summary, dict) else doc
    score = doc.get("final_score") or {}
    return {**doc, "final_score": {**score, "hg": score.get("ag"), "ag": score.get("hg")},
            "match_summary": orient_summary(doc["match_summary"], reference)}


def orient_api_fixture(fx: dict[str, Any], reference: tuple[int, int] | None) -> dict[str, Any] | None:
    """Respuesta cruda de `fixtures` en el orden prepartido (equipos, goles y marcadores por periodo)."""
    teams = fx.get("teams") or {}
    state = orientation((teams.get("home") or {}).get("id"), (teams.get("away") or {}).get("id"), reference)
    if state == MISMATCH:
        return None
    if state != SWAPPED:
        return fx
    out = {**fx, "teams": _flip_sides(teams)}
    if "goals" in fx:
        out["goals"] = _flip_sides(fx["goals"])
    if isinstance(fx.get("score"), dict):
        out["score"] = {period: _flip_sides(value) for period, value in fx["score"].items()}
    return out
