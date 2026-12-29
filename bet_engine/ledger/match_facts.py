"""Hechos de partidos terminados para liquidar córners, tarjetas y mitades (P7, 2026-12-06).

Solo lectura y sin red. Fuentes, en orden:
1. `outputs/ledger/final_scores/<fid>/liquidacion.json` si trae `halftime_score`/`team_stats`
   (los escribe `fetch-scores` desde P7).
2. La caché de API-Football (`outputs/.api_football_history_cache/fixtures/*.json`): las
   respuestas de `fixtures?ids=` ya traen marcador al descanso y estadísticas por equipo.
3. La tabla `api_fixture_stats` del ledger para córners/tarjetas si la respuesta en caché no
   trae estadísticas.

Si el marcador final de la caché no coincide con el que se usa para liquidar, no se devuelven
hechos (datos en conflicto: mejor NOT_SUPPORTED que un resultado dudoso). Los nombres Bwin de
local y visitante (para "Equipo con más córners/tarjetas") salen de las propias observaciones
del partido (1X2, o la cabecera "<Equipo> - Total de ..." de los mercados por equipo).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable

from bet_engine.ledger import match_orientation
from bet_engine.ledger.half_stats import has_data
from bet_engine.markets import player_settlement
from bet_engine.markets.stats_settlement import MatchFacts

CACHE_SUBDIR = Path(".api_football_history_cache") / "fixtures"
_FINISHED = ("FT", "AET", "PEN")


def _int_pair(home: Any, away: Any) -> tuple[int, int] | None:
    if isinstance(home, bool) or isinstance(away, bool):
        return None
    return (home, away) if isinstance(home, int) and isinstance(away, int) else None


def _stat_value(stats: list[dict], name: str) -> int | None:
    """Valor entero de una estadística; API-Football pone null para 0 cuando el bloque existe."""
    for item in stats:
        if item.get("type") == name:
            value = item.get("value")
            if value is None:
                return 0
            try:
                return int(str(value).rstrip("%"))
            except ValueError:
                return None
    return None


def team_stats_from_detail(fx: dict) -> dict[str, dict[str, int | None]] | None:
    """{"home": {"corners", "yellow", "red"}, "away": {...}} desde una respuesta de fixtures."""
    teams = fx.get("teams") or {}
    ids = {side: (teams.get(side) or {}).get("id") for side in ("home", "away")}
    out: dict[str, dict[str, int | None]] = {}
    for block in fx.get("statistics") or []:
        tid = (block.get("team") or {}).get("id")
        stats = block.get("statistics") or []
        side = next((s for s, i in ids.items() if i is not None and i == tid), None)
        # Un bloque con todo a null es «sin estadísticas», no cero córners y cero tarjetas (2026-12-23).
        if side is None or not stats or all(st.get("value") is None for st in stats):
            continue
        out[side] = {"corners": _stat_value(stats, "Corner Kicks"),
                     "yellow": _stat_value(stats, "Yellow Cards"), "red": _stat_value(stats, "Red Cards"),
                     "saves": _stat_value(stats, "Goalkeeper Saves"),
                     "on_target": _stat_value(stats, "Shots on Goal"),
                     "offsides": _stat_value(stats, "Offsides"),
                     # 2026-12-09: remates y faltas de equipo, para liquidar SHOTS/FOULS_COLLECTIVE.
                     "shots": _stat_value(stats, "Total Shots"),
                     "fouls": _stat_value(stats, "Fouls")}
    return out if set(out) == {"home", "away"} else None


def goal_timeline(fx: dict) -> list[list[Any]] | None:
    """[[lado, elapsed, extra, propia_meta], ...] de los goles en 90' (P8 fase 2), o None si no hay eventos.

    Sin penaltis fallados ni prórroga. Si el número de goles por equipo no coincide con el marcador
    a 90' (`score.fulltime`), None: la línea no es fiable."""
    events = fx.get("events")
    if not isinstance(events, list):
        return None
    teams = fx.get("teams") or {}
    ids = {(teams.get(s) or {}).get("id"): s for s in ("home", "away")}
    out = []
    for ev in events:
        if ev.get("type") != "Goal" or ev.get("detail") == "Missed Penalty":
            continue
        t = ev.get("time") or {}
        elapsed, extra = t.get("elapsed"), t.get("extra")
        side = ids.get((ev.get("team") or {}).get("id"))
        if not isinstance(elapsed, int) or side is None:
            return None
        if elapsed > 90:
            continue
        # 4.º campo: gol en propia meta (cuenta para el marcador, no para "va por delante", regla 30).
        out.append([side, elapsed, extra if isinstance(extra, int) else None, ev.get("detail") == "Own Goal"])
    ft = (fx.get("score") or {}).get("fulltime") or {}
    counts = [sum(1 for g in out if g[0] == s) for s in ("home", "away")]
    return out if counts == [ft.get("home"), ft.get("away")] else None


def detail_summary(fx: dict) -> dict[str, Any] | None:
    """Resumen liquidable de una respuesta de fixtures (o None si el partido no terminó)."""
    fixture = fx.get("fixture") or {}
    status = (fixture.get("status") or {}).get("short")
    score = fx.get("score") or {}
    ft = _int_pair((score.get("fulltime") or {}).get("home"), (score.get("fulltime") or {}).get("away"))
    if status not in _FINISHED or ft is None:
        return None
    ht = _int_pair((score.get("halftime") or {}).get("home"), (score.get("halftime") or {}).get("away"))
    teams = fx.get("teams") or {}
    return {"fixture_id": fixture.get("id"), "status": status, "fulltime": list(ft),
            "halftime": list(ht) if ht else None,
            "team_ids": {s: (teams.get(s) or {}).get("id") for s in ("home", "away")},
            "team_stats": team_stats_from_detail(fx), "goals": goal_timeline(fx),
            "players": player_settlement.player_summary(fx)}


def scan_cache(outputs_root: Path, fixture_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """Resumen más reciente (por `fetched_at_utc`) de cada fixture pedido en la caché."""
    wanted = {int(f) for f in fixture_ids}
    folder = Path(outputs_root) / CACHE_SUBDIR
    found: dict[int, tuple[str, dict[str, Any]]] = {}
    if not wanted or not folder.is_dir():
        return {}
    for path in folder.glob("*.json"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        fetched = str(doc.get("fetched_at_utc") or "")
        for fx in doc.get("response") or []:
            fid = (fx.get("fixture") or {}).get("id") if isinstance(fx, dict) else None
            if fid not in wanted:
                continue
            summary = detail_summary(fx)
            if summary is None:
                continue
            prev = found.get(fid)
            # Preferir la respuesta con estadísticas y línea de goles; entre iguales, la más reciente.
            rank = (summary["team_stats"] is not None, summary["goals"] is not None, fetched)
            if prev is None or rank > (prev[1]["team_stats"] is not None, prev[1].get("goals") is not None, prev[0]):
                found[fid] = (fetched, summary)
    return {fid: summary for fid, (_, summary) in found.items()}


def _stats_from_ledger(db_path: Path | str | None, fixture_id: int,
                       team_ids: dict[str, Any]) -> dict[str, dict[str, int | None]] | None:
    if db_path is None or not Path(db_path).is_file() or None in team_ids.values():
        return None
    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            rows = conn.execute("SELECT team_id, corner_kicks, yellow_cards, red_cards, goalkeeper_saves, "
                                "total_shots, fouls, ball_possession_pct "
                                "FROM api_fixture_stats WHERE fixture_id = ?", (fixture_id,)).fetchall()
    except sqlite3.Error:
        return None
    by_team = {r[0]: r for r in rows}
    out = {}
    for side, tid in team_ids.items():
        row = by_team.get(tid)
        # Tarjetas a null son 0 solo si la fila trae alguna estadística; con todo a null no hay datos.
        if row is None or all(v is None for v in row[1:]):
            return None
        out[side] = {"corners": row[1], "yellow": row[2] or 0, "red": row[3] or 0, "saves": row[4]}
    return out


def bwin_team_names(observations: Iterable[dict]) -> dict[str, str]:
    """Literales Bwin de local y visitante a partir de las observaciones del partido."""
    names: dict[str, str] = {}
    for row in observations:
        key = str(row.get("canonical_key") or "")
        lit = row.get("selection_literal")
        for prefix in ("", "h1_", "h2_"):
            if key == f"{prefix}home_win" and lit:
                names.setdefault("home", str(lit))
            if key == f"{prefix}away_win" and lit:
                names.setdefault("away", str(lit))
    if len(names) < 2:
        for row in observations:
            key = str(row.get("canonical_key") or "")
            header = str(row.get("market_header_literal") or "")
            if " - Total de " not in header:
                continue
            team = header.split(" - Total de ", 1)[0].strip()
            for side in ("home", "away"):
                if key.startswith(f"{side}_") or key.startswith(f"h1_{side}_"):
                    names.setdefault(side, team)
    return names


def half_from_rows(rows: dict[int, dict[int, dict]] | None, team_ids: dict[str, Any]
                   ) -> tuple[dict[int, tuple[int, int]] | None, dict[int, tuple[int, int, int, int]] | None]:
    """(córners por mitad, tarjetas por mitad) desde `half_stats.half_rows` de un partido."""
    hid, aid = team_ids.get("home"), team_ids.get("away")
    if not rows or hid not in rows or aid not in rows or not has_data(rows):
        return None, None
    h, a = rows[hid], rows[aid]
    corners = cards = None
    if all(h[n]["corners_ok"] and a[n]["corners_ok"] for n in (1, 2)):
        corners = {n: (int(h[n]["corner_kicks"]), int(a[n]["corner_kicks"])) for n in (1, 2)}
    if all(h[n]["cards_ok"] and a[n]["cards_ok"] for n in (1, 2)):
        cards = {n: (int(h[n]["yellow_cards"]), int(h[n]["red_cards"]),
                     int(a[n]["yellow_cards"]), int(a[n]["red_cards"])) for n in (1, 2)}
    return corners, cards


def build_facts(score: dict[str, int], summary: dict[str, Any] | None, *,
                team_names: dict[str, str] | None = None,
                ledger_stats: dict[str, dict[str, int | None]] | None = None,
                half_rows: dict[int, dict[int, dict]] | None = None) -> MatchFacts | None:
    """Junta marcador final y resumen; None si la fuente contradice el marcador usado."""
    if summary is None:
        return None
    if list(summary.get("fulltime") or []) != [score["hg"], score["ag"]]:
        return None
    stats = summary.get("team_stats") or ledger_stats

    def pair(field: str) -> tuple[int, int] | None:
        if not stats:
            return None
        return _int_pair(stats["home"].get(field), stats["away"].get(field))

    ht = summary.get("halftime")
    goals = summary.get("goals")
    half_corners, half_cards = half_from_rows(half_rows, summary.get("team_ids") or {})
    return MatchFacts(hg=score["hg"], ag=score["ag"], status=summary.get("status"),
                      ht=tuple(ht) if ht else None, corners=pair("corners"), yellows=pair("yellow"),
                      reds=pair("red") or ((0, 0) if pair("yellow") else None),
                      team_names=dict(team_names or {}),
                      goals=tuple((g[0], int(g[1]), g[2]) for g in goals) if isinstance(goals, list) else None,
                      half_corners=half_corners, half_cards=half_cards,
                      players=summary.get("players") if isinstance(summary.get("players"), dict) else None,
                      saves=pair("saves"), on_target=pair("on_target"),
                      offsides=pair("offsides"), shots=pair("shots"), fouls=pair("fouls"))


class FactsLookup:
    """Busca hechos por fixture con una sola pasada por la caché para todos los pedidos."""

    def __init__(self, outputs_root: Path | str, db_path: Path | str | None, fixture_ids: Iterable[int],
                 observations_by_fixture: dict[int, list[dict]] | None = None) -> None:
        self.outputs_root = Path(outputs_root)
        self.db_path = db_path
        self.observations = observations_by_fixture or {}
        ids = {int(f) for f in fixture_ids}
        # Todo en el orden local/visitante prepartido, aunque API-Football lo invierta después (2026-12-23).
        self.reference = match_orientation.reference_ids(db_path, ids)
        self.summaries = self._from_final_scores(ids)
        missing = ids - set(self.summaries)
        # Resúmenes de final_scores anteriores a P8 fase 2 no traen la línea de goles: se completa
        # desde la caché si el marcador coincide.
        # Igual con goleadores y tarjetas por jugador (2026-12-07).
        # Y con los remates bloqueados que faltan por jugador (2026-12-29).
        no_goals = {f for f, s in self.summaries.items() if "goals" not in s or "players" not in s
                    or (isinstance(s["players"], dict) and "shots_missing" not in s["players"])}
        cached = {f: oriented for f, s in scan_cache(self.outputs_root, missing | no_goals).items()
                  if (oriented := match_orientation.orient_summary(s, self.reference.get(f))) is not None}
        for fid in no_goals:
            extra = cached.pop(fid, None)
            if extra and extra.get("fulltime") == self.summaries[fid].get("fulltime"):
                self.summaries[fid] = {**self.summaries[fid], "goals": extra.get("goals"),
                                       "players": extra.get("players")}
        self.summaries.update({f: s for f, s in cached.items() if f in missing})

    def _from_final_scores(self, ids: set[int]) -> dict[int, dict[str, Any]]:
        from bet_engine.ledger import artifact_store

        out = {}
        db = artifact_store.default_db_for_outputs(self.outputs_root)
        for fid in ids:
            path = self.outputs_root / "ledger" / "final_scores" / str(fid) / "liquidacion.json"
            doc = artifact_store.read_json(path, db)
            if not isinstance(doc, dict):
                continue
            summary = match_orientation.orient_summary(doc.get("match_summary"), self.reference.get(fid))
            if isinstance(summary, dict) and summary.get("fulltime"):
                out[fid] = summary
        return out

    def __call__(self, fixture_id: int, score: dict[str, int] | None) -> MatchFacts | None:
        if score is None:
            return None
        summary = self.summaries.get(int(fixture_id))
        ledger_stats = None
        if summary is not None and summary.get("team_stats") is None:
            ledger_stats = _stats_from_ledger(self.db_path, int(fixture_id), summary.get("team_ids") or {})
        from bet_engine.ledger.half_stats import half_rows

        rows = half_rows(self.db_path, [int(fixture_id)]).get(int(fixture_id))
        return build_facts(score, summary, team_names=bwin_team_names(self.observations.get(int(fixture_id), [])),
                           ledger_stats=ledger_stats, half_rows=rows)
