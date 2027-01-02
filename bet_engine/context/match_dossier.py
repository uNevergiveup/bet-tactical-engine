"""Ficha profunda del partido (dossier) para los fixtures REVISABLE de un lote horario.

Por qué existe: la preselección solo guarda 20 marcadores por equipo y estadísticas de 8, sin
minutos de goles ni rojas, alineaciones, entrenador por partido ni bajas. Con eso el analista
LLM solo puede repetir promedios. Este módulo cruza, partido a partido del historial:

- rival y su fuerza (puesto ACTUAL en la tabla: no es el del día del partido, se avisa),
- sede, competición (liga/copa), altitud del estadio y entrenador de cada equipo,
- formaciones de ambos, marcador al descanso y al 60', minuto de cada gol y de cada roja,
- xG, tiros, posesión y córners,
- etiquetas de guion ("ventaja temprana y repliegue", "dominio sin gol", "roja temprana"...),

y lo agrega por ventana (5/10/20), sede, etapa del entrenador, fuerza del rival y estado del
marcador (qué hace el equipo tras marcar o encajar primero). Añade descanso, congestión,
bajas del partido cruzadas con los habituales (minutos) y partidos contra rivales de perfil
parecido al de hoy. Termina con un dictamen de suficiencia de datos (SUFICIENTE / LIMITADA /
INSUFICIENTE) para descartar partidos en los que no se puede razonar.

Es evidencia descriptiva: nunca entra en p_model, EV ni stake. Las etiquetas de guion son
reglas simples y transparentes (ver `_script_tags`), no inferencias del modelo.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
from typing import Any, Iterable

SCHEMA = "1.0-match-dossier"
ALTITUDE_THRESHOLD_M = 2000
PERIODS = ((0, 15), (16, 30), (31, 45), (46, 60), (61, 75), (76, 90))
SUFFICIENT_DETAIL_PER_TEAM = 10
SUFFICIENT_STATS_PER_TEAM = 8
LIMITED_DETAIL_PER_TEAM = 6
# P6 (auditoría del lote 2026-12-06 16:00): la ficha de Vojvodina–Novi Pazar mostraba un xG de
# 6,21 en un partido de liga. Un xG por equipo de 4 o más en un partido es rarísimo y suele ser
# un error del proveedor. Se marca XG_ATIPICO en la fila y no entra en las medias de xG.
XG_EXTREME = 4.0
# Puntería (P1.2 de la auditoría externa, 2026-12-31). En 6.318 rachas de 10 partidos de liga, cuando los goles van
# 2,5 o más por debajo del xG el equipo marca después 0,36-0,39 goles más por partido que en su racha; cuando van por
# encima, 0,36-0,58 menos. Con los encajados pasa lo mismo (0,38-0,45 más y 0,31-0,70 menos).
XG_GAP_WINDOW = 10
XG_GAP_MIN_N = 8
XG_GAP_GOALS = 2.5
SHARED_VENUE_MIN_N = 3
# Partidos que empezaron y no acabaron (Petah Tikva, copa del 2026-12-25, abandonado 5-1): no cuentan como resultado,
# pero sí cansan. `AWD` (resultado adjudicado) solo se enseña: puede no haberse jugado.
INTERRUPTED = {"ABD": "abandonado", "SUSP": "suspendido", "INT": "interrumpido", "AWD": "resultado adjudicado"}
INTERRUPTED_MAX_DAYS = 30

_ALTITUDE_CACHE: dict[str, int] | None = None


# --------------------------------------------------------------------------- utilidades


def _norm(text: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return " ".join(raw.lower().replace("'", "").replace(".", " ").split())


def _altitudes() -> dict[str, int]:
    global _ALTITUDE_CACHE
    if _ALTITUDE_CACHE is None:
        path = Path(__file__).resolve().parents[2] / "config" / "venue_altitude.json"
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = {}
        _ALTITUDE_CACHE = {_norm(k): int(v) for k, v in doc.items() if not k.startswith("_")}
    return _ALTITUDE_CACHE


def city_altitude(city: Any) -> int | None:
    """Altitud aproximada de la ciudad si está por encima del umbral; None si no consta."""
    key = _norm(city)
    if not key:
        return None
    table = _altitudes()
    if key in table:
        return table[key]
    first = key.split(",")[0].strip()
    return table.get(first)


def _dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _num(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip().rstrip("%")
        if not value:
            return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _avg(values: Iterable[Any], digits: int = 2) -> float | None:
    clean = [v for v in values if isinstance(v, (int, float))]
    return round(mean(clean), digits) if clean else None


def _xg_extreme(view: dict) -> bool:
    """xG de 4 o más para cualquiera de los dos equipos: dato probablemente erróneo."""
    return any(isinstance(view.get(k), (int, float)) and view[k] >= XG_EXTREME for k in ("xg", "xg_opp"))


def xg_gap(views: list[dict], goals_key: str = "gf", xg_key: str = "xg") -> dict | None:
    """Goles (marcados, o encajados con "ga"/"xg_opp") frente a xG en los últimos partidos oficiales con dato, si la
    distancia es grande."""
    recent = [v for v in views if v.get(xg_key) is not None and not _xg_extreme(v)][:XG_GAP_WINDOW]
    if len(recent) < XG_GAP_MIN_N:
        return None
    goals, xg = sum(v[goals_key] for v in recent), sum(v[xg_key] for v in recent)
    if abs(goals - xg) < XG_GAP_GOALS:
        return None
    return {"n": len(recent), "goals": goals, "xg": round(xg, 1)}


def _home_ground(views: list[dict]) -> Any:
    """Estadio habitual como local (id de API-Football) o None si la muestra no lo deja claro."""
    grounds = Counter(v["venue_id"] for v in views if v["venue"] == "H" and v.get("venue_id"))
    top = grounds.most_common(1)
    return top[0][0] if top and top[0][1] >= SHARED_VENUE_MIN_N and top[0][1] * 2 > sum(grounds.values()) else None


def _main_league(views: list[dict]) -> tuple[Any, str | None] | None:
    """Liga doméstica en la que más ha jugado el equipo en la muestra."""
    leagues = Counter((v.get("league_id"), v.get("competition")) for v in views if v.get("comp_kind") == "LIGA")
    return leagues.most_common(1)[0][0] if leagues else None


def _minute(event: dict) -> float:
    t = event.get("time") or {}
    return float(t.get("elapsed") or 0) + float(t.get("extra") or 0) / 100.0


# --------------------------------------------------------------------------- partido a partido


def _goal_timeline(row: dict, home_id: int, away_id: int, ft_home: int | None, ft_away: int | None):
    """Lista ordenada de goles reglamentarios (minuto, 'home'|'away') coherente con el marcador
    final. Los goles en propia puerta se asignan con la convención que cuadre con el marcador;
    si ninguna cuadra, la línea temporal se marca no fiable."""
    events = [e for e in row.get("events") or [] if isinstance(e, dict)]
    goals = [e for e in events if e.get("type") == "Goal" and e.get("detail") != "Missed Penalty"
             and float(((e.get("time") or {}).get("elapsed") or 0)) <= 90]
    if not events and (ft_home or ft_away):
        return None, "SIN_EVENTOS"

    def build(kept):
        for own_goal_to_opponent in (False, True):
            timeline = []
            for e in kept:
                team = (e.get("team") or {}).get("id")
                side = "home" if team == home_id else "away" if team == away_id else None
                if side is None:
                    continue
                if own_goal_to_opponent and e.get("detail") == "Own Goal":
                    side = "away" if side == "home" else "home"
                timeline.append((_minute(e), side))
            timeline.sort()
            if ft_home is None or ft_away is None or (
                    sum(s == "home" for _, s in timeline) == ft_home and sum(s == "away" for _, s in timeline) == ft_away):
                return timeline
        return None

    timeline = build(goals)
    if timeline is not None:
        return timeline, "OK"
    # Goles fantasma (revisión del lote 2026-12-08 20:00): API-Football deja a veces el "gol" de un
    # penalti o un tanto anulado por el VAR (evento Var "Penalty cancelled"/"Goal cancelled"/"Goal
    # Disallowed…" del mismo equipo, ±3') y casi siempre sin jugador. Barcelona–Celta (4-1) salía 5-1
    # y "3-0 al 60'" cuando iba 2-0. Si sobran goles frente al marcador final, se quitan esos.
    if ft_home is not None and ft_away is not None and len(goals) > ft_home + ft_away:
        cancels = [e for e in events if e.get("type") == "Var" and any(
            tok in str(e.get("detail") or "") for tok in ("Goal cancelled", "Penalty cancelled", "Goal Disallowed"))]

        def phantom(g):
            if not (g.get("player") or {}).get("name"):
                return True
            team = (g.get("team") or {}).get("id")
            return any((c.get("team") or {}).get("id") == team and abs(_minute(c) - _minute(g)) <= 3 for c in cancels)

        suspects = [g for g in goals if phantom(g)]
        surplus = len(goals) - (ft_home + ft_away)
        if 0 < surplus <= len(suspects) <= 4:
            from itertools import combinations
            for drop in combinations(range(len(suspects)), surplus):
                dropped = {id(suspects[i]) for i in drop}
                timeline = build([g for g in goals if id(g) not in dropped])
                if timeline is not None:
                    return timeline, "OK_GOL_ANULADO_DESCARTADO"
    # Sin cuadrar, la línea temporal no se usa: un marcador al minuto inventado es peor que ninguno.
    return None, "NO_CUADRA_CON_MARCADOR"


def _own_red_players(row: dict, team_id: int) -> list[tuple[float, Any, str | None]]:
    """Expulsados del propio equipo en un partido: (minuto, player_id, nombre)."""
    out = []
    for e in row.get("events") or []:
        if not isinstance(e, dict) or e.get("type") != "Card":
            continue
        if e.get("detail") not in ("Red Card", "Second Yellow card", "Second Yellow Card"):
            continue
        if (e.get("team") or {}).get("id") == team_id:
            player = e.get("player") or {}
            out.append((_minute(e), player.get("id"), player.get("name")))
    return sorted(out, key=lambda x: x[0])


def _red_cards(row: dict, home_id: int, away_id: int):
    reds = []
    for e in row.get("events") or []:
        if not isinstance(e, dict) or e.get("type") != "Card":
            continue
        if e.get("detail") not in ("Red Card", "Second Yellow card", "Second Yellow Card"):
            continue
        team = (e.get("team") or {}).get("id")
        side = "home" if team == home_id else "away" if team == away_id else None
        if side:
            reds.append((_minute(e), side))
    return sorted(reds)


_STAT_KEYS = {
    "Shots on Goal": "sot", "Total Shots": "shots", "Ball Possession": "possession",
    "Corner Kicks": "corners", "expected_goals": "xg", "Fouls": "fouls", "Yellow Cards": "yellow",
}


def _team_stats(row: dict) -> dict[int, dict[str, float | None]]:
    out: dict[int, dict[str, float | None]] = {}
    for block in row.get("statistics") or []:
        team = (block.get("team") or {}).get("id")
        if team is None:
            continue
        values = {}
        for item in block.get("statistics") or []:
            key = _STAT_KEYS.get(item.get("type"))
            if key:
                values[key] = _num(item.get("value"))
        out[team] = values
    return out


def _lineup(row: dict, team_id: int) -> dict:
    for block in row.get("lineups") or []:
        if (block.get("team") or {}).get("id") == team_id:
            return {
                "formation": block.get("formation"),
                "coach_id": (block.get("coach") or {}).get("id"),
                "coach": (block.get("coach") or {}).get("name"),
                "starters": [((p.get("player") or {}).get("id"), (p.get("player") or {}).get("name"),
                              (p.get("player") or {}).get("pos")) for p in block.get("startXI") or []],
            }
    return {}


def _minutes(row: dict, team_id: int) -> dict[int, tuple[str, int]]:
    out = {}
    for block in row.get("players") or []:
        if (block.get("team") or {}).get("id") != team_id:
            continue
        for p in block.get("players") or []:
            pid = (p.get("player") or {}).get("id")
            games = ((p.get("statistics") or [{}])[0] or {}).get("games") or {}
            if isinstance(pid, int):
                out[pid] = ((p.get("player") or {}).get("name"), int(games.get("minutes") or 0))
    return out




def _script_tags(v: dict) -> list[str]:
    """Etiquetas de guion con reglas simples (desde la óptica del equipo analizado)."""
    tags = []
    early = {who for minute, who in v.get("reds") or [] if minute <= 60}
    if "own" in early:
        tags.append("ROJA_TEMPRANA_PROPIA")
    if "opp" in early:
        tags.append("ROJA_TEMPRANA_RIVAL")
    timeline = v.get("timeline") or []
    if timeline:
        first_min, first_side = timeline[0]
        if first_side == "own" and first_min <= 30 and (v.get("possession") or 50) < 45:
            tags.append("VENTAJA_TEMPRANA_Y_REPLIEGUE")
        if first_side == "opp" and v["result"] != "L":
            tags.append("REMONTA_O_EMPATA")
        if first_side == "own" and v["result"] != "W":
            tags.append("DEJA_ESCAPAR_VENTAJA")
        if sum(1 for m, _ in timeline if m > 75) >= 2:
            tags.append("GOLES_TARDIOS")
    shots, shots_opp = v.get("shots"), v.get("shots_opp")
    if shots and shots_opp is not None:
        if shots >= 1.8 * max(shots_opp, 1) and v["result"] != "W":
            tags.append("DOMINIO_SIN_PREMIO")
        if shots_opp >= 1.8 * max(shots, 1) and v["result"] != "L":
            tags.append("RESISTE_ASEDIO")
    xg, xg_opp = v.get("xg"), v.get("xg_opp")
    if _xg_extreme(v):
        tags.append("XG_ATIPICO")
    elif xg is not None and xg_opp is not None:
        if v["gf"] - xg >= 1.5:
            tags.append("SOBRERRENDIMIENTO_GOLEADOR")
        if v["ga"] - xg_opp >= 1.5:
            tags.append("ENCAJA_POR_ENCIMA_DE_XG")
    total = v["gf"] + v["ga"]
    sot_total = (v.get("sot") or 0) + (v.get("sot_opp") or 0)
    if total >= 4 or (v.get("sot") is not None and sot_total >= 12):
        tags.append("PARTIDO_ABIERTO")
    if total <= 1 and v.get("sot") is not None and sot_total <= 5:
        tags.append("PARTIDO_CERRADO")
    if v.get("altitude_m"):
        tags.append("ALTITUD")
    return tags


# Tipo de competición de cada partido del historial (decisión del usuario, 2026-12-08): copas y
# torneos continentales cuentan como partidos oficiales; los amistosos no se descartan, pero salen
# aparte (rotaciones, ritmo de pretemporada) y no entran en las medias, el perfil ni los habituales.
# El motor ya los pondera aparte (`comp_weight`: misma competición 1,0, mismo estrato 0,5, resto 0,25).
_CONTINENTAL_HINTS = ("uefa", "caf ", "afc ", "concacaf", "conmebol", "ofc ", "confederation cup",
                      "champions ", "europa league", "conference league", "libertadores", "sudamericana")
COMP_KINDS = {"LIGA": "liga", "COPA": "copa", "CONTINENTAL": "continental", "SELECCION": "selección",
              "AMISTOSO": "amistoso", "OTRA": "otra"}


_CUP_NAME_RE = re.compile(r"\b(beker|ta[cç]a|kupa|kup|cupa|kupas[ıi]|puchar|pohar|pohár|bikar|cupen|taca|knockout)\b")


def competition_kind(league: dict | None) -> str:
    from bet_engine.context.observation_store import _FRIENDLY_NAME_RE, _classify_stratum

    league = league or {}
    name = str(league.get("name") or "").lower()
    if league.get("id") == 667 or _FRIENDLY_NAME_RE.search(name):
        return "AMISTOSO"
    stratum = _classify_stratum(league.get("name"), league.get("type"), league_id=league.get("id"),
                                country=league.get("country"))
    # Las filas de `fixtures` de API-Football traen la liga sin `type`, y el clasificador solo reconoce
    # copas por palabras inglesas/latinas ("cup", "copa"...): KNVB Beker y Taça de Portugal salían LIGA
    # (2026-12-16) y la ficha no aplicaba LIMITADA_SOLO_RESULTADOS. Se añaden aquí, sin tocar
    # observation_store (su clasificación entra en las calibraciones).
    if stratum == "DOMESTIC_LEAGUE" and _CUP_NAME_RE.search(name):
        stratum = "DOMESTIC_CUP"
    if stratum == "CONTINENTAL_CLUB":
        return "CONTINENTAL"
    if stratum == "NATIONAL_TEAM" or re.search(r"\bu-?\d{2}\b|qualification|nations league", name):
        return "SELECCION" if stratum == "NATIONAL_TEAM" or "nations league" in name else "OTRA"
    if any(h in f"{name} " for h in _CONTINENTAL_HINTS):
        return "CONTINENTAL"
    return {"DOMESTIC_LEAGUE": "LIGA", "DOMESTIC_CUP": "COPA", "CONTINENTAL_CLUB": "CONTINENTAL",
            "NATIONAL_TEAM": "SELECCION"}.get(stratum, "OTRA")


def official(views: list[dict]) -> list[dict]:
    return [v for v in views if v.get("comp_kind") != "AMISTOSO"]


def match_view(row: dict, team_id: int, ranks: dict[int, int] | None = None) -> dict | None:
    """Vista de un partido del historial desde el equipo `team_id`."""
    teams = row.get("teams") or {}
    home_id, away_id = (teams.get("home") or {}).get("id"), (teams.get("away") or {}).get("id")
    if team_id not in (home_id, away_id):
        return None
    side = "home" if team_id == home_id else "away"
    opp_side = "away" if side == "home" else "home"
    opp_id = away_id if side == "home" else home_id
    fixture = row.get("fixture") or {}
    status = (fixture.get("status") or {}).get("short")
    if status not in ("FT", "AET", "PEN"):
        return None
    score = row.get("score") or {}
    ft = score.get("fulltime") or {}
    ft_home = ft.get("home") if isinstance(ft.get("home"), int) else (row.get("goals") or {}).get("home")
    ft_away = ft.get("away") if isinstance(ft.get("away"), int) else (row.get("goals") or {}).get("away")
    if not isinstance(ft_home, int) or not isinstance(ft_away, int):
        return None
    ht = score.get("halftime") or {}
    timeline_raw, timeline_status = _goal_timeline(row, home_id, away_id, ft_home, ft_away)
    reds_raw = _red_cards(row, home_id, away_id)
    own = lambda s: "own" if s == side else "opp"  # noqa: E731
    gf = ft_home if side == "home" else ft_away
    ga = ft_away if side == "home" else ft_home
    stats = _team_stats(row)
    mine, theirs = stats.get(team_id, {}), stats.get(opp_id, {})
    lineup, lineup_opp = _lineup(row, team_id), _lineup(row, opp_id)
    venue = fixture.get("venue") or {}
    league = row.get("league") or {}
    view = {
        "fixture_id": fixture.get("id"),
        "date": (fixture.get("date") or "")[:10],
        "kickoff_utc": fixture.get("date"),
        "competition": league.get("name"), "league_id": league.get("id"), "round": league.get("round"),
        "comp_kind": competition_kind(league),
        "venue": "H" if side == "home" else "A",
        "city": venue.get("city"), "altitude_m": city_altitude(venue.get("city")), "venue_id": venue.get("id"),
        "opponent": (teams.get(opp_side) or {}).get("name"), "opponent_id": opp_id,
        "opponent_rank_now": (ranks or {}).get(opp_id),
        "gf": gf, "ga": ga,
        "ht_gf": ht.get(side) if isinstance(ht.get(side), int) else None,
        "ht_ga": ht.get(opp_side) if isinstance(ht.get(opp_side), int) else None,
        "result": "W" if gf > ga else "D" if gf == ga else "L",
        "status": status,
        "timeline_status": timeline_status,
        "timeline": [(round(m, 2), own(s)) for m, s in (timeline_raw or [])] if timeline_raw is not None else None,
        "reds": [(round(m, 2), own(s)) for m, s in reds_raw],
        "own_red_players": [(round(m, 2), pid, name) for m, pid, name in _own_red_players(row, team_id)],
        "has_events": bool(row.get("events")) or (gf + ga == 0 and row.get("events") is not None),
        "has_lineup": bool(lineup.get("formation")),
        "has_stats": bool(mine),
        "formation": lineup.get("formation"), "formation_opp": lineup_opp.get("formation"),
        "coach": lineup.get("coach"), "coach_id": lineup.get("coach_id"),
        "coach_opp": lineup_opp.get("coach"),
        "starters": lineup.get("starters") or [],
        "minutes": _minutes(row, team_id),
        "xg": mine.get("xg"), "xg_opp": theirs.get("xg"),
        "shots": mine.get("shots"), "shots_opp": theirs.get("shots"),
        "sot": mine.get("sot"), "sot_opp": theirs.get("sot"),
        "possession": mine.get("possession"),
        "corners": mine.get("corners"), "corners_opp": theirs.get("corners"),
        "fouls": mine.get("fouls"), "yellow": mine.get("yellow"),
    }
    view["score_60"] = (
        [sum(1 for m, s in view["timeline"] if s == "own" and m <= 60),
         sum(1 for m, s in view["timeline"] if s == "opp" and m <= 60)]
        if view["timeline"] is not None else None)
    view["tags"] = _script_tags(view)
    return view


# --------------------------------------------------------------------------- bajas (2026-12-05)

MIN_ABSENCE_SPLIT_N = 3  # partidos sin el ausente para que su bloque cuente como señal


def absence_certainty(kind: Any, reason: Any) -> str:
    """Qué tan firme es una baja de API-Football: sanción o cesión (no puede jugar) es CASI_SEGURA;
    lesión `Missing Fixture`, PROBABLE; `Questionable`, DUDA. Ninguna es la alineación oficial."""
    k, r = str(kind or "").lower(), str(reason or "").lower()
    if "questionable" in k or "doubt" in k:
        return "DUDA"
    if any(w in r for w in ("red card", "yellow card", "suspen", "loan agreement", "sanci")):
        return "CASI_SEGURA"
    if "missing" in k:
        return "PROBABLE"
    return "NO_VERIFICADA"


def absence_recency(views: list[dict], player_id: Any) -> dict:
    """Desde cuándo no juega (decisión del usuario, 2027-01-01; Burnley–Sheffield Utd: Hatate llevaba 2 partidos fuera y
    el cierre lo contó como novedad). `views` va del partido más reciente al más antiguo; los partidos sin minutos de
    jugadores en la API no se cuentan como ausencia y se informan aparte."""
    missed = bench = unknown = 0
    for v in views:
        minutes = v.get("minutes") or {}
        if not any(m for _, m in minutes.values()):
            unknown += 1
            continue
        name_minutes = minutes.get(player_id)
        if name_minutes and name_minutes[1] > 0:
            status = ("ANTIGUA" if missed >= 2 else "DESDE_EL_PARTIDO_ANTERIOR" if missed else
                      "SIN_CONFIRMAR" if unknown else "NUEVA")
            return {"status": status, "missed": missed, "on_bench": bench, "matches_without_data": unknown,
                    "last_played": v["date"], "last_minutes": name_minutes[1], "last_opponent": v.get("opponent")}
        missed += 1
        bench += player_id in minutes
    return {"status": "NO_HA_JUGADO_EN_LA_MUESTRA" if missed else "SIN_CONFIRMAR", "missed": missed, "on_bench": bench,
            "matches_without_data": unknown, "last_played": None, "last_minutes": None, "last_opponent": None}


def _fmt_recency(rec: dict | None) -> str:
    if not rec:
        return ""
    status, n = rec["status"], rec["missed"]
    gap = f"; faltan datos de jugadores en {rec['matches_without_data']} partido(s) más" if rec["matches_without_data"] else ""
    if status == "NO_HA_JUGADO_EN_LA_MUESTRA":
        return f"no ha jugado en los {n} partidos oficiales con datos: no es novedad{gap}"
    if not rec["last_played"]:
        return "no se sabe desde cuándo: sin datos de jugadores"
    last = f"jugó por última vez el {rec['last_played']} ({rec['last_minutes']}' ante {rec['last_opponent']})"
    if status == "NUEVA":
        return f"NUEVA: {last}, el partido anterior"
    if status == "SIN_CONFIRMAR":
        return f"no se sabe si es nueva: {last}{gap}"
    return f"{'ANTIGUA' if status == 'ANTIGUA' else 'DESDE EL PARTIDO ANTERIOR'}: {n} partido{'s' if n > 1 else ''} sin jugar; {last}{gap}"


def interrupted_matches(rows: Iterable[dict | None], team_id: int, kickoff: datetime | None) -> list[dict]:
    """Partidos recientes del equipo que empezaron y no acabaron, o con resultado adjudicado."""
    out = []
    for row in rows:
        fixture, teams = (row or {}).get("fixture") or {}, (row or {}).get("teams") or {}
        status = (fixture.get("status") or {}).get("short")
        when = _dt(fixture.get("date"))
        ids = {side: (teams.get(side) or {}).get("id") for side in ("home", "away")}
        if status not in INTERRUPTED or team_id not in ids.values() or not when or not kickoff:
            continue
        if not 0 < (kickoff - when).total_seconds() <= INTERRUPTED_MAX_DAYS * 86400:
            continue
        mine, rival = ("home", "away") if ids["home"] == team_id else ("away", "home")
        goals = (row or {}).get("goals") or {}
        known = isinstance(goals.get(mine), int) and isinstance(goals.get(rival), int)
        out.append({"fixture_id": fixture.get("id"), "date": fixture["date"][:10], "kickoff_utc": fixture["date"],
                    "status": status, "competition": (row.get("league") or {}).get("name"),
                    "league_id": (row.get("league") or {}).get("id"), "opponent": (teams.get(rival) or {}).get("name"),
                    "score": [goals[mine], goals[rival]] if known else None,
                    "played": known and status != "AWD"})
    return sorted(out, key=lambda m: m["kickoff_utc"], reverse=True)


def _started(view: dict, player_id: Any) -> bool:
    return any(s and s[0] == player_id for s in view.get("starters") or [])


def _split_summary(views: list[dict]) -> dict:
    n = len(views)
    if not n:
        return {"n": 0}

    def avg(key: str) -> float | None:
        vals = [v[key] for v in views if v.get(key) is not None
                and not (key in ("xg", "xg_opp") and _xg_extreme(v))]
        return round(sum(vals) / len(vals), 2) if vals else None

    record = Counter(v["result"] for v in views)
    return {"n": n, "record": f"{record['W']}V-{record['D']}E-{record['L']}D", "gf": avg("gf"), "ga": avg("ga"),
            "xg": avg("xg"), "xg_opp": avg("xg_opp"), "shots": avg("shots"), "sot": avg("sot"),
            "corners": avg("corners"), "corners_opp": avg("corners_opp"), "possession": avg("possession")}


def absence_team_splits(views: list[dict], absentees: list[dict]) -> list[dict]:
    """Para cada baja habitual: el equipo en los partidos en que el ausente fue titular frente a
    los que no (solo partidos con alineación). Con menos de MIN_ABSENCE_SPLIT_N partidos sin él,
    MUESTRA_INSUFICIENTE: no se saca conclusión."""
    with_lineup = [v for v in views if v.get("starters")]
    out = []
    for a in absentees:
        pid = a.get("player_id")
        if not isinstance(pid, int):
            continue
        started = [v for v in with_lineup if _started(v, pid)]
        missing = [v for v in with_lineup if not _started(v, pid)]
        positions = Counter(s[2] for v in started for s in v["starters"] if s and s[0] == pid and s[2])
        out.append({
            "player": a.get("player"), "player_id": pid, "certainty": a.get("certainty"),
            "usual_position": positions.most_common(1)[0][0] if positions else None,
            "with": _split_summary(started), "without": _split_summary(missing),
            "without_fixture_ids": [v["fixture_id"] for v in missing],
            "recency": a.get("recency"),
            "status": "SUFICIENTE" if len(missing) >= MIN_ABSENCE_SPLIT_N else "MUESTRA_INSUFICIENTE",
        })
    return out


def absence_prop_splits(views: list[dict], absentees: list[dict], prop_options: list[dict], side: str) -> list[dict]:
    """Props de jugadores del mismo equipo con y sin el compañero ausente de titular: media del
    métrico por partido, solo en sus titularidades. Una fila por (jugador, métrico, ausente);
    los umbrales de Bwin se comparan luego contra esa media."""
    starters_by_fixture = {v["fixture_id"]: v for v in views if v.get("starters")}
    rows, seen = [], set()
    for option in prop_options or []:
        ev = option.get("player_evidence") or {}
        if ev.get("side") != side or not ev.get("sample"):
            continue
        for a in absentees:
            pid = a.get("player_id")
            key = (ev.get("player_id"), ev.get("metric"), pid)
            if not isinstance(pid, int) or pid == ev.get("player_id") or key in seen:
                continue
            seen.add(key)
            groups: dict[str, list[float]] = {"with": [], "without": []}
            for item in ev["sample"]:
                view = starters_by_fixture.get(item.get("fixture_id"))
                if view is None or item.get("role") != "STARTER" or item.get("value") is None:
                    continue
                groups["with" if _started(view, pid) else "without"].append(float(item["value"]))

            def summary(vals: list[float]) -> dict:
                return {"n": len(vals), "mean": round(sum(vals) / len(vals), 2)} if vals else {"n": 0}

            rows.append({
                "player": option.get("target_entity"), "player_id": ev.get("player_id"),
                "metric": ev.get("metric"),
                "absent": a.get("player"), "with": summary(groups["with"]), "without": summary(groups["without"]),
                "status": "SUFICIENTE" if len(groups["without"]) >= MIN_ABSENCE_SPLIT_N else "MUESTRA_INSUFICIENTE",
            })
    return rows


# --------------------------------------------------------------------------- agregados


def first_half_profile(views: list[dict]) -> dict:
    """Partidos (no goles) con gol en la 1.ª parte, a partir del marcador al descanso. Los goles por
    tramo cuentan goles: 14 goles en 10 partidos pueden salir de 5 partidos o de 10. Lo que decide
    «Más de 0,5 goles en la 1.ª parte» es en cuántos partidos hubo al menos un gol (2026-12-13)."""
    ht = [v for v in views if v.get("ht_gf") is not None and v.get("ht_ga") is not None]
    if not ht:
        return {"n": 0}
    return {
        "n": len(ht),
        "any_goal": sum(v["ht_gf"] + v["ht_ga"] > 0 for v in ht),
        "scored": sum(v["ht_gf"] > 0 for v in ht),
        "conceded": sum(v["ht_ga"] > 0 for v in ht),
        "goalless": sum(v["ht_gf"] + v["ht_ga"] == 0 for v in ht),
        "goals_for": sum(v["ht_gf"] for v in ht), "goals_against": sum(v["ht_ga"] for v in ht),
    }


def fmt_first_half(fh: dict) -> str:
    if not fh or not fh.get("n"):
        return "n=0"
    n = fh["n"]
    return (f"{fh['any_goal']}/{n} partidos con gol de alguien ({fh['any_goal'] / n:.0%}) · 0-0 al descanso {fh['goalless']}/{n}"
            f" · marca {fh['scored']}/{n} · encaja {fh['conceded']}/{n} · goles {fh['goals_for']}-{fh['goals_against']}")


def aggregate(views: list[dict]) -> dict:
    n = len(views)
    if not n:
        return {"n": 0}
    tot = [v["gf"] + v["ga"] for v in views]
    with_timeline = [v for v in views if v.get("timeline") is not None]
    first_own = [v for v in with_timeline if v["timeline"] and v["timeline"][0][1] == "own"]
    first_opp = [v for v in with_timeline if v["timeline"] and v["timeline"][0][1] == "opp"]
    periods_for = [0] * len(PERIODS)
    periods_against = [0] * len(PERIODS)
    for v in with_timeline:
        for minute, who in v["timeline"]:
            for i, (lo, hi) in enumerate(PERIODS):
                if lo <= int(minute) <= hi or (i == len(PERIODS) - 1 and minute > 90):
                    (periods_for if who == "own" else periods_against)[i] += 1
                    break
    res = lambda group: "".join(  # noqa: E731
        f"{sum(v['result'] == r for v in group)}{r}" for r in "WDL")
    return {
        "n": n,
        "record": res(views),
        "gf": _avg(v["gf"] for v in views), "ga": _avg(v["ga"] for v in views),
        "total": _avg(tot),
        "over_2_5": sum(t > 2 for t in tot), "over_3_5": sum(t > 3 for t in tot),
        "btts": sum(v["gf"] > 0 and v["ga"] > 0 for v in views),
        "clean_sheets": sum(v["ga"] == 0 for v in views),
        "failed_to_score": sum(v["gf"] == 0 for v in views),
        "xg_for": _avg(v.get("xg") for v in views if not _xg_extreme(v)),
        "xg_against": _avg(v.get("xg_opp") for v in views if not _xg_extreme(v)),
        "n_xg": sum(v.get("xg") is not None and not _xg_extreme(v) for v in views),
        "n_xg_atipico": sum(_xg_extreme(v) for v in views),
        "shots_for": _avg((v.get("shots") for v in views), 1), "shots_against": _avg((v.get("shots_opp") for v in views), 1),
        "possession": _avg((v.get("possession") for v in views), 1),
        "corners_for": _avg((v.get("corners") for v in views), 1), "corners_against": _avg((v.get("corners_opp") for v in views), 1),
        "n_timeline": len(with_timeline),
        "scored_first": {"n": len(first_own), "record": res(first_own)},
        "conceded_first": {"n": len(first_opp), "record": res(first_opp)},
        "goalless_matches": sum(t == 0 for t in tot),
        "n_timeline_matches": len(with_timeline),
        "first_half": first_half_profile(views),
        "goals_for_by_period": dict(zip([f"{a}-{b}" for a, b in PERIODS], periods_for)),
        "goals_against_by_period": dict(zip([f"{a}-{b}" for a, b in PERIODS], periods_against)),
        "red_card_matches": sum(bool(v.get("reds")) for v in views),
        "tags": dict(Counter(t for v in views for t in v.get("tags") or []).most_common()),
    }


def coach_key(name: Any) -> tuple[str, str] | None:
    """Identidad del entrenador por nombre: (apellido, inicial). API-Football guarda a veces al
    mismo técnico con dos fichas e IDs distintos ("Fabian Bustos" / "F. Bustos"), así que el
    coach_id no sirve para detectar cambios de entrenador."""
    tokens = [t for t in _norm(name).split() if t]
    if not tokens:
        return None
    return tokens[-1], tokens[0][0] if len(tokens) > 1 else ""


def same_coach(a: Any, b: Any) -> bool:
    ka, kb = coach_key(a), coach_key(b)
    if not ka or not kb:
        return False
    if ka[0] == kb[0]:
        return not ka[1] or not kb[1] or ka[1] == kb[1]
    # Nombre en otro orden ("Luis Filipe" / "Filipe Luís"): mismos nombres completos, al menos dos.
    full_a = {t for t in _norm(a).split() if len(t) > 1}
    full_b = {t for t in _norm(b).split() if len(t) > 1}
    shorter, longer = sorted((full_a, full_b), key=len)
    return len(shorter) >= 2 and shorter <= longer


COACH_ANOMALY_LOOKAHEAD = 2


def _is_isolated_coach_entry(views: list[dict], index: int, current: str) -> bool:
    """Un partido suelto atribuido a otro técnico, con el actual antes y otra vez justo después
    (entre los siguientes partidos con alineación), es un dato anómalo de API-Football, no un
    cambio de entrenador."""
    later = [v for v in views[index + 1:] if v.get("coach")][:COACH_ANOMALY_LOOKAHEAD]
    return any(same_coach(v["coach"], current) for v in later)


def _coach_regime(views: list[dict]) -> dict:
    """Etapa del entrenador actual: partidos consecutivos (más recientes primero) dirigidos por el
    mismo técnico, comparando por nombre (apellido + inicial), no por coach_id. Los partidos sin
    alineación dentro de la etapa cuentan en ella pero se informan aparte."""
    known = [v for v in views if v.get("coach")]
    if not known:
        return {"status": "SIN_ALINEACIONES", "current": None, "matches": 0}
    current = max((v["coach"] for v in known if same_coach(v["coach"], known[0]["coach"])), key=len)
    regime, anomalies = [], []
    for i, v in enumerate(views):
        if v.get("coach") and not same_coach(v["coach"], current):
            if not regime or not _is_isolated_coach_entry(views, i, current):
                break
            anomalies.append({"date": v.get("date"), "coach": v["coach"]})
        regime.append(v)
    previous = next((v for v in views[len(regime):] if v.get("coach") and not same_coach(v["coach"], current)), None)
    whole = previous is None and len(regime) == len(views)
    return {
        "status": "CAMBIO_EN_MUESTRA" if previous else "ESTABLE_EN_MUESTRA",
        "current": current,
        "matches": len(regime),
        "matches_with_lineup": sum(1 for v in regime if v.get("coach")),
        "since": regime[-1]["date"] if regime else None,
        "since_is_sample_start": whole,
        "previous": previous.get("coach") if previous else None,
        "previous_last_match": previous.get("date") if previous else None,
        "anomalous_coach_entries": anomalies,
        "views": regime,
    }


def _domestic_rank_map(domestic: dict | None) -> dict[int, tuple[int, int]]:
    """{equipo: (puesto, equipos de su grupo)} de la tabla de liga de un lado (copa y continental,
    2026-12-15): la competición de hoy no tiene tabla, pero la liga de cada equipo sí dice si sus
    rivales de liga eran de arriba o de abajo."""
    out: dict[int, tuple[int, int]] = {}
    for group in (domestic or {}).get("groups") or []:
        entries = [e for e in (group if isinstance(group, list) else [group]) if isinstance(e, dict)]
        for entry in entries:
            team = (entry.get("team") or {}).get("id")
            if team and entry.get("rank"):
                out[team] = (entry["rank"], len(entries))
    return out


def _strength_bucket(rank: int | None, n_teams: int | None) -> str | None:
    if not rank or not n_teams:
        return None
    third = n_teams / 3.0
    return "TOP" if rank <= third else "MEDIO" if rank <= 2 * third else "BAJO"


def _formation_family(formation: Any) -> str | None:
    if not formation:
        return None
    parts = str(formation).split("-")
    return f"{parts[0]} atrás" if parts and parts[0].isdigit() else None


def _possession_bucket(value: float | None) -> str | None:
    if value is None:
        return None
    return "POSESIÓN_BAJA" if value < 45 else "POSESIÓN_ALTA" if value > 55 else "POSESIÓN_MEDIA"


def team_profile(views: list[dict]) -> dict:
    recent = views[:10]
    formations = Counter(v["formation"] for v in recent if v.get("formation"))
    poss = _avg((v.get("possession") for v in recent), 1)
    return {
        "modal_formation": formations.most_common(1)[0][0] if formations else None,
        "formations_used": dict(formations.most_common()),
        "possession_avg_last10": poss,
        "possession_style": _possession_bucket(poss),
        "shots_avg_last10": _avg((v.get("shots") for v in recent), 1),
    }


def _regulars(views: list[dict], window: int = 10) -> dict[int, dict]:
    sample = [v for v in views[:window] if v.get("minutes")]
    if not sample:
        return {}
    played: dict[int, list] = {}
    for v in sample:
        for pid, (name, minutes) in v["minutes"].items():
            played.setdefault(pid, [name, 0, 0])
            played[pid][1] += minutes
            played[pid][2] += 1 if minutes >= 45 else 0
    cap = 90 * len(sample)
    ranked = sorted(played.items(), key=lambda kv: kv[1][1], reverse=True)
    return {pid: {"name": name, "minutes": mins, "share": round(mins / cap, 2), "matches_45": m45,
                  "sample": len(sample)}
            for pid, (name, mins, m45) in ranked[:14] if mins / cap >= 0.4}


def _squad(views: list[dict]) -> list[dict]:
    """Jugadores vistos en la muestra (titulares o con minutos): para validar un XI transcrito
    de capturas o texto pegado (tools/xi_manual.py). Ordenados por titularidades."""
    seen: dict[Any, dict] = {}
    for v in views:
        for pid, name, pos in v.get("starters") or []:
            if pid is None:
                continue
            row = seen.setdefault(pid, {"id": pid, "name": name, "pos": pos, "starts": 0, "apps": 0})
            row["starts"] += 1
        for pid, (name, minutes) in (v.get("minutes") or {}).items():
            if minutes:
                seen.setdefault(pid, {"id": pid, "name": name, "pos": None, "starts": 0, "apps": 0})["apps"] += 1
    return sorted(seen.values(), key=lambda r: (-r["starts"], -r["apps"]))


def _rest(views: list[dict], kickoff: datetime | None) -> dict:
    if not views or kickoff is None:
        return {}
    last = _dt(views[0].get("kickoff_utc"))
    in_14 = [v for v in views if (_dt(v.get("kickoff_utc")) and 0 < (kickoff - _dt(v["kickoff_utc"])).days <= 14)]
    return {
        "days_since_last": round((kickoff - last).total_seconds() / 86400, 1) if last else None,
        "last_match": f"{views[0]['date']} {views[0]['competition']} vs {views[0]['opponent']}",
        "matches_last_14_days": len(in_14),
        "cup_matches_last_14_days": sum(1 for v in in_14 if v.get("league_id") != views[0].get("league_id_target")),
    }


def _similar_opponent_matches(views: list[dict], rival_profile: dict) -> list[dict]:
    """Partidos del equipo contra rivales con el mismo sistema base (nº de defensas) que el
    rival de hoy y, si se conoce, el mismo estilo de posesión (posesión del rival en ese
    partido = 100 - la propia)."""
    fam = _formation_family(rival_profile.get("modal_formation"))
    style = rival_profile.get("possession_style")
    out = []
    for v in views:
        if fam and _formation_family(v.get("formation_opp")) != fam:
            continue
        if style and v.get("possession") is not None and _possession_bucket(100 - v["possession"]) != style:
            continue
        if fam or style:
            out.append(v)
    return out


# --------------------------------------------------------------------------- suficiencia


def _official_results(views: list[dict]) -> int:
    """Partidos oficiales (sin amistosos) con resultado final y al descanso: base de goles, 1X2,
    hándicap y mitades aunque la liga no tenga alineaciones ni estadísticas en API-Football."""
    return sum(1 for v in views if v.get("comp_kind") != "AMISTOSO"
               and isinstance(v.get("gf"), int) and isinstance(v.get("ht_gf"), int))


def sufficiency(home_views: list[dict], away_views: list[dict], *, cup: bool = False) -> dict:
    """`cup` (copa o torneo continental, 2026-12-15, Zaragoza–Barcelona): un equipo de una liga
    sin cobertura de alineaciones/estadísticas no tumba el partido si el rival tiene la ficha
    completa y él tiene >= LIMITED_DETAIL_PER_TEAM partidos oficiales con resultado y descanso:
    queda LIMITADA_SOLO_RESULTADOS (goles, resultado y mitades de su lado; córners, remates,
    tarjetas y props suyos sin muestra)."""
    reasons = []
    counts = {}
    for side, views in (("home", home_views), ("away", away_views)):
        detail = sum(1 for v in views if v.get("has_events") and v.get("has_lineup"))
        stats = sum(1 for v in views if v.get("has_stats"))
        counts[side] = {"matches": len(views), "with_events_and_lineups": detail, "with_stats": stats,
                        "official_with_results": _official_results(views)}
        if detail < LIMITED_DETAIL_PER_TEAM:
            reasons.append(f"{side.upper()}: solo {detail} partidos con eventos y alineaciones (<{LIMITED_DETAIL_PER_TEAM})")
        elif detail < SUFFICIENT_DETAIL_PER_TEAM:
            reasons.append(f"{side.upper()}: {detail} partidos con eventos y alineaciones (<{SUFFICIENT_DETAIL_PER_TEAM})")
        if stats < SUFFICIENT_STATS_PER_TEAM:
            reasons.append(f"{side.upper()}: {stats} partidos con estadísticas (xG, tiros, córners) (<{SUFFICIENT_STATS_PER_TEAM})")
    worst = min(c["with_events_and_lineups"] for c in counts.values())
    worst_stats = min(c["with_stats"] for c in counts.values())
    results_only: list[str] = []
    if worst >= SUFFICIENT_DETAIL_PER_TEAM and worst_stats >= SUFFICIENT_STATS_PER_TEAM:
        status = "SUFICIENTE"
    elif worst >= LIMITED_DETAIL_PER_TEAM:
        status = "LIMITADA"
    else:
        status = "INSUFICIENTE"
        thin = [side for side, c in counts.items() if c["with_events_and_lineups"] < LIMITED_DETAIL_PER_TEAM]
        if (cup and len(thin) == 1
                and counts[thin[0]]["official_with_results"] >= LIMITED_DETAIL_PER_TEAM):
            status = "LIMITADA_SOLO_RESULTADOS"
            results_only = thin
            reasons.append(
                f"{thin[0].upper()}: copa contra un rival con ficha completa; {counts[thin[0]]['official_with_results']} "
                "partidos oficiales con resultado y descanso (su liga no da alineaciones ni estadísticas en "
                "API-Football): goles, resultado y mitades sí; córners, remates, tarjetas y props de ese equipo "
                "sin muestra propia.")
    return {"status": status, "counts": counts, "reasons": reasons, "results_only_sides": results_only,
            "rule": (f"SUFICIENTE: >= {SUFFICIENT_DETAIL_PER_TEAM} partidos por equipo con eventos y alineaciones y "
                     f">= {SUFFICIENT_STATS_PER_TEAM} con estadísticas; LIMITADA: >= {LIMITED_DETAIL_PER_TEAM}; "
                     f"LIMITADA_SOLO_RESULTADOS (copa): un equipo con ficha completa y el otro con >= "
                     f"{LIMITED_DETAIL_PER_TEAM} partidos oficiales con resultado y descanso; "
                     "INSUFICIENTE: menos (el partido no admite prefinalistas).")}


# --------------------------------------------------------------------------- competición de hoy
# Ronda, global de la ida y tabla con zonas (decisión del usuario, 2026-12-08): en copas y torneos
# continentales el analista debe saber qué necesita cada equipo (ronda, ida, puesto y distancia a
# la zona de arriba/abajo) y cómo va en su liga (prioridad de rotación). Solo descriptivo.

KNOCKOUT_WORDS = ("final", "semi", "quarter", "round of", "play-off", "playoff", "knockout", "8th", "16th",
                  "leg", "vuelta", "ida")
FIRST_LEG_MAX_DAYS = 70


def is_knockout_round(round_name: str | None) -> bool:
    name = str(round_name or "").lower()
    return any(w in name for w in KNOCKOUT_WORDS) and "stage -" not in name and "regular" not in name


LEAGUE_ZONES_PATH = Path(__file__).resolve().parents[2] / "config" / "league_zones.json"


def league_zones(league_id: Any) -> dict | None:
    """Zonas configuradas para una liga sin `description` en API-Football (config/league_zones.json)."""
    if league_id is None or not LEAGUE_ZONES_PATH.is_file():
        return None
    return (json.loads(LEAGUE_ZONES_PATH.read_text(encoding="utf-8")) or {}).get(str(league_id))


def _with_configured_zones(entries: list[dict], config: dict | None) -> tuple[list[dict], bool]:
    """Si ningún equipo trae `description` y la liga tiene zonas configuradas, las pone por puesto."""
    if not config or any(e.get("description") for e in entries):
        return entries, False
    out = []
    for e in entries:
        zone = next((z["nombre"] for z in config.get("zonas") or [] if z["desde"] <= e["rank"] <= z["hasta"]), None)
        out.append({**e, "description": zone})
    return out, True


def _zone_math(entries: list[dict], me: dict, zone: str | None, total_rounds: int | None) -> dict | None:
    """¿Plaza asegurada o aún alcanzable con las jornadas que quedan? Sin desempates: un empate a puntos
    máximos queda como DEPENDE_DEL_DESEMPATE."""
    if not total_rounds:
        return None

    def max_pts(e):
        played = (e.get("all") or {}).get("played")
        return None if played is None else (e.get("points") or 0) + 3 * max(int(total_rounds) - int(played), 0)

    pts = me.get("points") or 0
    out: dict = {"remaining": max(int(total_rounds) - int((me.get("all") or {}).get("played") or 0), 0)}
    if zone:
        ranks = [e["rank"] for e in entries if e.get("description") == zone]
        chasers = [m for m in (max_pts(e) for e in entries if e["rank"] > max(ranks)) if m is not None]
        best = max(chasers) if chasers else None
        out["status"] = ("ASEGURADA" if best is None or pts > best
                         else "DEPENDE_DEL_DESEMPATE" if pts == best else "EN_JUEGO")
    above = [e for e in entries if e["rank"] < me["rank"] and e.get("description") and e.get("description") != zone]
    if above:
        last = max(above, key=lambda e: e["rank"])
        mine = max_pts(me)
        if mine is not None:
            out["above"] = {"zone": last["description"],
                            "status": "INALCANZABLE" if mine < (last.get("points") or 0) else "ALCANZABLE"}
    return out


def table_position(groups: list | None, team_id: int | None, league_id: Any = None) -> dict | None:
    """Puesto, puntos y distancia a las zonas vecinas (según `description` de API-Football:
    "Promotion - Champions League (Round of 16)", "Relegation"...) dentro del grupo del equipo. Si la API
    no trae ninguna zona, usa las de `config/league_zones.json` (2026-12-11, Bolivia) o dice que no hay
    zonas publicadas en vez de «sin premio»."""
    if not team_id:
        return None
    config = league_zones(league_id)
    for group in groups or []:
        entries = [e for e in (group if isinstance(group, list) else [group]) if isinstance(e, dict)]
        entries = sorted((e for e in entries if e.get("rank")), key=lambda e: e["rank"])
        me = next((e for e in entries if (e.get("team") or {}).get("id") == team_id), None)
        if me is None:
            continue
        entries, configured = _with_configured_zones(entries, config)
        me = next(e for e in entries if (e.get("team") or {}).get("id") == team_id)
        pts = me.get("points")
        zone = me.get("description") or None
        up = next((e for e in reversed(entries) if e["rank"] < me["rank"] and (e.get("description") or None) != zone), None)
        down = next((e for e in entries if e["rank"] > me["rank"] and (e.get("description") or None) != zone), None)
        played = ((me.get("all") or {}).get("played"))
        return {
            "rank": me["rank"], "n_teams": len(entries), "points": pts, "played": played,
            "group": me.get("group"), "zone": zone, "form": me.get("form"),
            "zone_above": None if up is None else {"zone": up.get("description") or "sin premio", "rank": up["rank"],
                                                   "points_behind": (up.get("points") or 0) - (pts or 0)},
            "zone_below": None if down is None else {"zone": down.get("description") or "sin premio", "rank": down["rank"],
                                                     "points_ahead": (pts or 0) - (down.get("points") or 0)},
            "leader_gap": (entries[0].get("points") or 0) - (pts or 0) if entries else None,
            "zones_source": ("CONFIG" if configured else "API" if any(e.get("description") for e in entries)
                             else "SIN_ZONAS"),
            "zones_note": (config or {}).get("fuente") if configured else None,
            "tiebreak": (config or {}).get("desempate") if configured else None,
            "zone_math": _zone_math(entries, me, zone, (config or {}).get("jornadas")),
        }
    return None


def first_leg(target: dict, target_row: dict | None, h2h_rows: list[dict] | None,
              rows_by_id: dict[int, dict] | None = None) -> dict | None:
    """Ida de una eliminatoria: cruce previo con la misma liga, temporada y ronda, a menos de
    FIRST_LEG_MAX_DAYS días. Marcador desde el local de hoy."""
    league = (target_row or {}).get("league") or {}
    round_today, kickoff = league.get("round"), _dt(target.get("kickoff_utc"))
    if not round_today or kickoff is None:
        return None
    home_id = int(target["home_id"]) if target.get("home_id") else None
    candidates = list(h2h_rows or [])
    away_id = int(target["away_id"]) if target.get("away_id") else None
    for row in (rows_by_id or {}).values():
        ids = {((row.get("teams") or {}).get(s) or {}).get("id") for s in ("home", "away")}
        if ids == {home_id, away_id}:
            candidates.append(row)
    best = None
    for row in candidates:
        lg, fx = row.get("league") or {}, row.get("fixture") or {}
        when = _dt(fx.get("date"))
        if (lg.get("id") != league.get("id") or lg.get("season") != league.get("season")
                or lg.get("round") != round_today or when is None or not (timedelta(0) < kickoff - when
                                                                          <= timedelta(days=FIRST_LEG_MAX_DAYS))):
            continue
        if (fx.get("status") or {}).get("short") not in ("FT", "AET", "PEN"):
            continue
        goals = row.get("goals") or {}
        if not isinstance(goals.get("home"), int) or not isinstance(goals.get("away"), int):
            continue
        today_home_was_home = ((row.get("teams") or {}).get("home") or {}).get("id") == home_id
        gf, ga = (goals["home"], goals["away"]) if today_home_was_home else (goals["away"], goals["home"])
        if best is None or when > best["_when"]:
            best = {"_when": when, "fixture_id": fx.get("id"), "date": fx.get("date", "")[:10],
                    "venue_for_today_home": "H" if today_home_was_home else "A", "gf": gf, "ga": ga}
    if best is None:
        return None
    best.pop("_when")
    diff = best["gf"] - best["ga"]
    best["needs"] = ("global igualado: quien gane hoy pasa (si empatan, prórroga/penaltis según reglamento)"
                     if diff == 0 else
                     f"{target.get('home') or 'el local'} {'defiende' if diff > 0 else 'necesita remontar'} "
                     f"{abs(diff)} gol{'es' if abs(diff) > 1 else ''} de diferencia")
    return best


def competition_today(target: dict, target_row: dict | None, standings: list | None,
                      h2h_rows: list[dict] | None, rows_by_id: dict[int, dict] | None,
                      domestic_standings: dict | None) -> dict:
    league = dict((target_row or {}).get("league") or {})
    if not league:
        league = {"id": target.get("league_id"), "name": target.get("league"), "season": target.get("season")}
    round_name = league.get("round")
    kind = competition_kind(league)
    out = {"competition": league.get("name"), "kind": kind, "round": round_name,
           "knockout": is_knockout_round(round_name), "first_leg": None, "table": {}, "domestic": {}}
    if out["knockout"]:
        out["first_leg"] = first_leg(target, target_row, h2h_rows, rows_by_id)
    for side in ("home", "away"):
        tid = int(target[f"{side}_id"]) if target.get(f"{side}_id") else None
        out["table"][side] = table_position(standings, tid, target.get("league_id"))
        dom = (domestic_standings or {}).get(side)
        if dom:
            pos = table_position(dom.get("groups"), tid, dom.get("league_id"))
            out["domestic"][side] = {"league": dom.get("league"), "league_id": dom.get("league_id"),
                                     "season": dom.get("season"), **(pos or {"rank": None})}
    return out


def _fmt_position(pos: dict | None) -> str:
    if not pos or pos.get("rank") is None:
        return "sin clasificación"
    pts = lambda n: f"{n} pt" if n == 1 else f"{n} pts"  # noqa: E731
    group = pos.get("group") or ""
    parts = [f"{pos['rank']}.º de {pos['n_teams']}" + (f" ({group})" if "group" in group.lower() else ""),
             f"{pos.get('points')} pts en {pos.get('played')} PJ" if pos.get("played") is not None else f"{pos.get('points')} pts",
             ("zona: sin datos (API-Football no publica las zonas de esta liga)"
              if pos.get("zones_source") == "SIN_ZONAS" else f"zona: {pos.get('zone') or 'sin premio'}")]
    zm = pos.get("zone_math") or {}
    if zm.get("status") and pos.get("zone"):
        parts.append({"ASEGURADA": f"{pos['zone']} ASEGURADA (nadie de abajo la alcanza en {zm['remaining']} jornada(s))",
                      "DEPENDE_DEL_DESEMPATE": f"{pos['zone']} depende del desempate",
                      "EN_JUEGO": f"{pos['zone']} aún en juego"}[zm["status"]])
    if (zm.get("above") or {}).get("status") == "INALCANZABLE":
        parts.append(f"'{zm['above']['zone']}' ya inalcanzable")
    if pos.get("zone_above"):
        z = pos["zone_above"]
        parts.append(f"a {pts(z['points_behind'])} de '{z['zone']}' ({z['rank']}.º)")
    if pos.get("zone_below"):
        z = pos["zone_below"]
        parts.append(f"{pts(z['points_ahead'])} sobre '{z['zone']}' ({z['rank']}.º)")
    if pos.get("leader_gap"):
        parts.append(f"a {pts(pos['leader_gap'])} del líder")
    if pos.get("form"):
        parts.append(f"forma {pos['form']}")
    if pos.get("zones_source") == "CONFIG":
        parts.append(f"zonas de config/league_zones.json ({pos.get('zones_note')}; desempate: {pos.get('tiebreak')})")
    return " · ".join(parts)


def render_competition_today(d: dict) -> list[str]:
    c = d.get("competition_today")
    if not c:
        return []
    lines = ["## Competición de hoy (necesidad de cada equipo)",
             f"- {c.get('competition') or 'N/D'} · tipo {COMP_KINDS.get(c.get('kind'), c.get('kind'))} · ronda: "
             f"{c.get('round') or 'N/D'}" + (" · ELIMINATORIA" if c.get("knockout") else "")]
    if c.get("knockout"):
        fl = c.get("first_leg")
        lines.append(f"- Ida: {fl['date']} · {d['home']} {fl['gf']}-{fl['ga']} {d['away']} "
                     f"({'en casa del local de hoy' if fl['venue_for_today_home'] == 'H' else 'en casa del visitante de hoy'})"
                     f" → {fl['needs']}" if fl else
                     "- Ida: no encontrada (partido único o ida aún sin datos): verifica el formato en el research.")
        lines.append("- Si hay empate a los 90': la API no dice si hay prórroga o penaltis directos. Búscalo en el "
                     "reglamento; cambia cuánto le interesa a cada equipo un 0-0 largo.")
    for side in ("home", "away"):
        name = d["home"] if side == "home" else d["away"]
        lines.append(f"- {name} en esta competición: {_fmt_position((c.get('table') or {}).get(side))}")
        dom = (c.get("domestic") or {}).get(side)
        if dom:
            lines.append(f"  - En su liga ({dom.get('league')}): {_fmt_position(dom)} — prioridad de rotación: "
                         "compara lo que se juega aquí con lo que se juega el fin de semana.")
    lines.append("- La API no dice cuántas jornadas quedan ni el reglamento de desempate: confírmalo en el research.")
    return lines + [""]


# --------------------------------------------------------------------------- dossier


def build_dossier(target: dict, rows_by_id: dict[int, dict], history_ids: dict[str, list[int]], *,
                  standings: list[dict] | None = None, injuries: list[dict] | None = None,
                  h2h_rows: list[dict] | None = None, target_row: dict | None = None,
                  domestic_standings: dict | None = None,
                  history_cap: int = 20, now_utc: str | None = None,
                  prop_options: list[dict] | None = None) -> dict:
    """Construye la ficha. `rows_by_id` son filas completas de `fixtures?ids=` (con events,
    lineups, statistics y players) o, como mínimo, filas básicas de `fixtures?team=`.
    `history_ids[side]` ordena los partidos previos de cada equipo (más reciente primero)."""
    kickoff = _dt(target.get("kickoff_utc"))
    ranks, n_teams = {}, None
    for group in standings or []:
        for entry in group if isinstance(group, list) else [group]:
            team = (entry.get("team") or {}).get("id")
            if team and entry.get("rank"):
                ranks[team] = entry["rank"]
    if ranks:
        n_teams = len(ranks)
    sides = {}
    strength_source: dict[str, str] = {}
    domestic_rank_now: dict[str, int] = {}
    for side in ("home", "away"):
        team_id = int(target[f"{side}_id"])
        # Sin tabla de la competición de hoy (copa): puesto del rival en la liga de este equipo.
        dom = {} if ranks else _domestic_rank_map((domestic_standings or {}).get(side))
        if dom:
            strength_source[side] = f"LIGA_DOMESTICA: {(domestic_standings or {}).get(side, {}).get('league')}"
            if team_id in dom:
                domestic_rank_now[side] = dom[team_id][0]
        views = []
        for fid in history_ids.get(side, []):
            row = rows_by_id.get(fid)
            view = match_view(row, team_id, ranks) if row else None
            if view and (kickoff is None or (_dt(view["kickoff_utc"]) or kickoff) < kickoff):
                view["league_id_target"] = target.get("league_id")
                if dom:
                    rank, size = dom.get(view.get("opponent_id"), (None, None))
                    view["opponent_rank_now"] = rank
                    view["opponent_strength"] = _strength_bucket(rank, size)
                else:
                    view["opponent_strength"] = _strength_bucket(view.get("opponent_rank_now"), n_teams)
                views.append(view)
        views.sort(key=lambda v: v.get("kickoff_utc") or "", reverse=True)
        views = views[:history_cap]
        sides[side] = {"team_id": team_id, "team": target.get(side), "views": views,
                       "interrupted": interrupted_matches((rows_by_id.get(fid) for fid in history_ids.get(side, [])),
                                                          team_id, kickoff)}

    venue_city = (((target_row or {}).get("fixture") or {}).get("venue") or {}).get("city")
    out_sides = {}
    for side, data in sides.items():
        all_views = data["views"]
        # Medias, perfil, habituales y bajas solo con partidos oficiales; los amistosos, aparte.
        views = official(all_views)
        friendlies = [v for v in all_views if v.get("comp_kind") == "AMISTOSO"]
        venue_code = "H" if side == "home" else "A"
        regime = _coach_regime(views)
        league_views = [v for v in views if v.get("league_id") == target.get("league_id")]
        by_strength = {b: aggregate([v for v in views if v.get("opponent_strength") == b])
                       for b in ("TOP", "MEDIO", "BAJO")}
        home_altitudes = [v["altitude_m"] for v in views if v["venue"] == "H" and v.get("altitude_m")]
        out_sides[side] = {
            "team_id": data["team_id"], "team": data["team"],
            "rank_now": ranks.get(data["team_id"]) or domestic_rank_now.get(side),
            "strength_source": ("COMPETICION_DE_HOY" if ranks else strength_source.get(side) or "SIN_TABLA"),
            "profile": team_profile(views),
            "coach_regime": {k: v for k, v in regime.items() if k != "views"},
            "windows": {"last_5": aggregate(views[:5]), "last_10": aggregate(views[:10]),
                        f"last_{history_cap}": aggregate(views)},
            "same_venue_as_today": aggregate([v for v in views if v["venue"] == venue_code]),
            "league_only": aggregate(league_views),
            "domestic_league_only": aggregate([v for v in views if v.get("comp_kind") == "LIGA"]),
            "cups_and_continental": aggregate([v for v in views if v.get("comp_kind") in ("COPA", "CONTINENTAL")]),
            "friendlies": aggregate(friendlies),
            "by_competition_kind": dict(Counter(v.get("comp_kind") or "OTRA" for v in all_views)),
            "current_coach_only": aggregate(regime.get("views") or []),
            "vs_opponent_strength_now": by_strength,
            # El descanso cuenta también los partidos empezados y abandonados; las medias, no.
            "rest": _rest(sorted([{**v, "league_id_target": target.get("league_id")}
                                  for v in [*all_views, *(m for m in data["interrupted"] if m["played"])]],
                                 key=lambda v: v.get("kickoff_utc") or "", reverse=True), kickoff),
            "interrupted_matches": data["interrupted"],
            "plays_home_at_altitude_m": max(home_altitudes) if home_altitudes else None,
            "regulars": _regulars(views),
            "squad": _squad(all_views),
            "matches": [_compact(v) for v in all_views],
        }
    for side, rival in (("home", "away"), ("away", "home")):
        similar = _similar_opponent_matches(official(sides[side]["views"]), out_sides[rival]["profile"])
        out_sides[side]["vs_similar_opponents"] = {
            "criterion": {"rival_formation_family": _formation_family(out_sides[rival]["profile"].get("modal_formation")),
                          "rival_possession_style": out_sides[rival]["profile"].get("possession_style")},
            "aggregate": aggregate(similar),
            "fixture_ids": [v["fixture_id"] for v in similar],
        }

    absences = {"home": [], "away": []}
    for item in injuries or []:
        team = (item.get("team") or {}).get("id")
        side = "home" if team == sides["home"]["team_id"] else "away" if team == sides["away"]["team_id"] else None
        if not side:
            continue
        player = item.get("player") or {}
        regular = out_sides[side]["regulars"].get(player.get("id"))
        absences[side].append({"player": player.get("name"), "player_id": player.get("id"),
                               "type": player.get("type"), "reason": player.get("reason"),
                               "certainty": absence_certainty(player.get("type"), player.get("reason")),
                               "is_regular": bool(regular),
                               "recency": absence_recency(official(sides[side]["views"]), player.get("id")),
                               "minutes_share_last10": regular.get("share") if regular else None})

    absences_status = {side: "NO_CONSULTADAS" if injuries is None else "SIN_DATOS" if not any(absences.values())
                       else "CON_DATOS" if absences[side] else "NINGUNA_INFORMADA" for side in ("home", "away")}
    for side in ("home", "away"):
        # Habituales que ya no jugaron el último partido y que la API no da de baja: nadie lo avisa.
        known_ids = {a["player_id"] for a in absences[side]}
        unseen = [{"player": reg["name"], "player_id": pid, "minutes_share_last10": reg["share"],
                   "recency": absence_recency(official(sides[side]["views"]), pid)}
                  for pid, reg in out_sides[side]["regulars"].items() if pid not in known_ids]
        out_sides[side]["regulars_not_playing"] = [u for u in unseen if u["recency"]["missed"]]

    for side in ("home", "away"):
        regular_out = [a for a in absences[side] if a["is_regular"]]
        out_sides[side]["absence_splits"] = absence_team_splits(official(sides[side]["views"]), regular_out)
        out_sides[side]["absence_prop_splits"] = absence_prop_splits(
            official(sides[side]["views"]), regular_out, prop_options or [], side)

    h2h = []
    for row in h2h_rows or []:
        detailed = rows_by_id.get((row.get("fixture") or {}).get("id"))
        view = match_view(detailed or row, sides["home"]["team_id"], ranks)
        if view and (kickoff is None or (_dt(view["kickoff_utc"]) or kickoff) < kickoff):
            h2h.append(_compact(view))
    h2h.sort(key=lambda v: v["date"], reverse=True)

    altitude_today = city_altitude(venue_city)
    context_flags = []
    # Sede de hoy frente a la habitual del local (Zúrich–Lugano 2026-12-05: API-Football daba
    # Cornaredo, el campo del visitante). Las cuentas casa/fuera van por el lado del fixture, no por
    # la ciudad, así que no se cruzan; pero el analista debe saber que la sede declarada es rara.
    home_cities = Counter(_norm(v.get("city")) for v in sides["home"]["views"] if v["venue"] == "H" and v.get("city"))
    away_cities = Counter(_norm(v.get("city")) for v in sides["away"]["views"] if v["venue"] == "H" and v.get("city"))
    usual_home = home_cities.most_common(1)[0][0] if home_cities else None
    if venue_city and usual_home and _norm(venue_city) != usual_home and home_cities[_norm(venue_city)] == 0:
        rival_home = bool(away_cities) and away_cities.most_common(1)[0][0] == _norm(venue_city)
        context_flags.append(
            f"SEDE_HOY_RARA: API-Football da {venue_city} y el local juega en casa en {usual_home}"
            + (" (es la ciudad del visitante: posible error de datos o partido en campo neutral/rival; verificar)"
               if rival_home else " (verificar: campo alternativo o error de datos)"))
    ground = _home_ground(sides["home"]["views"])
    if ground and ground == _home_ground(sides["away"]["views"]):
        context_flags.append("SEDE_COMPARTIDA_SIN_VENTAJA_DE_CAMPO: los dos equipos juegan de local en el mismo estadio; "
                             "las rachas «en casa» y «fuera» no describen el partido de hoy")
    kind_today = competition_kind((target_row or {}).get("league")
                                  or {"id": target.get("league_id"), "name": target.get("league")})
    if kind_today in ("COPA", "CONTINENTAL"):
        mine, theirs = _main_league(sides["home"]["views"]), _main_league(sides["away"]["views"])
        if mine and theirs and mine[0] != theirs[0]:
            context_flags.append(f"MUESTRAS_DE_LIGAS_DISTINTAS: el local viene de {mine[1]} y el visitante de {theirs[1]}; "
                                 "sus rachas (goles, victorias, porterías a cero) no son comparables entre sí")
    if altitude_today:
        context_flags.append(f"HOY_EN_ALTITUD_{altitude_today}M ({venue_city})")
    for side in ("home", "away"):
        alt = out_sides[side]["plays_home_at_altitude_m"]
        if alt and not altitude_today:
            context_flags.append(
                f"{side.upper()}_JUEGA_EN_CASA_EN_ALTITUD_{alt}M_PERO_HOY_NO: sus datos de local están inflados por la altura")
        regime = out_sides[side]["coach_regime"]
        if regime.get("status") == "CAMBIO_EN_MUESTRA":
            context_flags.append(f"{side.upper()}_CAMBIO_DE_ENTRENADOR: {regime.get('previous')} (último partido "
                                 f"{regime.get('previous_last_match')}) -> {regime.get('current')} (primer partido en la "
                                 f"muestra {regime.get('since')}, {regime.get('matches')} partidos)")
        for m in sides[side]["interrupted"]:
            context_flags.append(
                f"{side.upper()}_PARTIDO_SIN_TERMINAR: {m['date']} ante {m['opponent']} ({m['competition']}), "
                f"{INTERRUPTED[m['status']]}" + (f" con {m['score'][0]}-{m['score'][1]}" if m["score"] else "")
                + ("; cuenta para el cansancio, no en las medias" if m["played"] else "; no entra en las medias"))
        rest = out_sides[side]["rest"]
        if rest.get("days_since_last") is not None and rest["days_since_last"] < 4:
            context_flags.append(f"{side.upper()}_DESCANSO_CORTO_{rest['days_since_last']}_DIAS")
        if rest.get("matches_last_14_days", 0) >= 4:
            context_flags.append(f"{side.upper()}_CONGESTION_{rest['matches_last_14_days']}_PARTIDOS_EN_14_DIAS")
        # Posible sanción (Braga–Arouca 2026-12-05: Travassos, expulsado el 30-11, no salía en la
        # API de bajas). Roja en el último partido del equipo o en el último de la misma competición.
        views_side = official(sides[side]["views"])  # una roja en amistoso no sanciona
        recent = views_side[:1] + [v for v in views_side if v.get("league_id") == target.get("league_id")][:1]
        known_out = {a.get("player_id") for a in absences[side]}
        flagged = set()
        for v in recent:
            for minute, pid, name in v.get("own_red_players") or []:
                if pid in known_out or (pid, name) in flagged:
                    continue
                flagged.add((pid, name))
                regular = out_sides[side]["regulars"].get(pid)
                same = v.get("league_id") == target.get("league_id")
                # Del 8-dic al 1-ene, expulsado en la misma competición: 82 de 86 no jugaron; en otra: jugaron 24 de 38.
                context_flags.append(
                    f"{side.upper()}_{'POSIBLE_SANCION' if same else 'ROJA_EN_OTRA_COMPETICION'}: {name or '?'} expulsado "
                    f"el {v['date']} ante {v.get('opponent')} ({v.get('competition') or '?'}, minuto {int(minute)})"
                    f"{' · HABITUAL' if regular else ''} · "
                    + ("no figura en la API de bajas: verificar" if same else
                       "no lo cuentes como sancionado hoy: la mayoría de estos jugadores sí juega"))
        for verb, keys in (("MARCA", ("gf", "xg")), ("ENCAJA", ("ga", "xg_opp"))):
            gap = xg_gap(views_side, *keys)
            if gap:
                context_flags.append(
                    f"{side.upper()}_{verb}_{'MENOS' if gap['goals'] < gap['xg'] else 'MAS'}_DE_LO_QUE_DICE_EL_XG: "
                    f"{gap['goals']} goles con {gap['xg']} de xG en {gap['n']} partidos. Suele corregirse: no uses esa "
                    "racha de goles como prueba; su ritmo esperable está más cerca del xG")
        kinds = out_sides[side].get("by_competition_kind") or {}
        if kinds.get("AMISTOSO"):
            context_flags.append(f"{side.upper()}_AMISTOSOS_EN_MUESTRA_{kinds['AMISTOSO']}: fuera de las medias, "
                                 "se ven aparte en la tabla y en la línea de amistosos")
        missing = [a for a in absences[side] if a["is_regular"]]
        for label, group in (("BAJAS_DE_HABITUALES", [a for a in missing if a["certainty"] != "DUDA"]),
                             ("HABITUALES_EN_DUDA", [a for a in missing if a["certainty"] == "DUDA"])):
            if group:
                context_flags.append(f"{side.upper()}_{label}: " + "; ".join(
                    f"{a['player'] or '?'} ({a['certainty']}, {_fmt_recency(a['recency'])})" for a in group))
    if "SIN_DATOS" in absences_status.values() or "NO_CONSULTADAS" in absences_status.values():
        context_flags.append(
            "SIN_DATOS_DE_BAJAS: " + ("API-Football no informa de ninguna baja de ninguno de los dos equipos"
                                      if absences_status["home"] == "SIN_DATOS" else "no se pudieron consultar las bajas")
            + "; no significa que no haya: búscalas en el research y no escribas «sin bajas»")
    round_today = ((target_row or {}).get("league") or {}).get("round") or ""
    knockout_words = ("final", "semi", "quarter", "round of", "play", "knockout", "8th", "16th", "leg", "vuelta", "ida")
    if any(w in round_today.lower() for w in knockout_words):
        same_round = [m for m in h2h if (m.get("round") or "") == round_today]
        first_leg = ""
        if same_round:
            m = same_round[0]
            first_leg = (f" · partido previo de la misma ronda: {m['date']} en {m.get('city') or '?'}: "
                         f"{target.get('home') or 'local de hoy'} {m['gf']}-{m['ga']} {target.get('away') or 'visitante de hoy'}")
        context_flags.append(f"FASE_ELIMINATORIA_HOY: {round_today}{first_leg}. Verifica el reglamento "
                             "(global, gol de visitante, prórroga/penaltis): cambia quién necesita atacar.")
    elif len(h2h) >= 2 and h2h[0]["date"][:7] == h2h[1]["date"][:7]:
        context_flags.append("CRUCES_SEGUIDOS_EN_EL_MISMO_MES: posible eliminatoria o fase final; verificar formato y global")

    home_v, away_v = sides["home"]["views"], sides["away"]["views"]
    suff = sufficiency(home_v, away_v, cup=kind_today in ("COPA", "CONTINENTAL"))
    for side in suff.get("results_only_sides") or []:
        context_flags = [*context_flags,
                         f"{side.upper()}_SOLO_RESULTADOS: su liga no tiene alineaciones ni estadísticas en API-Football; "
                         "usa sus goles, descansos y minutos de gol, y para córners, remates, tarjetas y props tira del "
                         "rival y de la diferencia de categoría (no de una media suya que no existe)."]
    return {
        "schema_version": SCHEMA,
        "generated_at_utc": now_utc or datetime.now(timezone.utc).isoformat(),
        "fixture_id": target.get("fixture_id"),
        "home": target.get("home"), "away": target.get("away"),
        "kickoff_utc": target.get("kickoff_utc"),
        "competition": target.get("league"), "league_id": target.get("league_id"),
        "venue_city_today": venue_city, "altitude_today_m": altitude_today,
        "standings_note": ("Puesto del rival = clasificación ACTUAL, no la del día de cada partido." if ranks else
                           "Copa: puesto del rival = clasificación ACTUAL de la liga de cada equipo (TOP/MEDIO/BAJO "
                           "dentro de su liga, no comparable entre categorías; rivales de copa o de otra liga sin "
                           "puesto)." if strength_source else
                           "Sin clasificación: no hay ajuste por fuerza del rival."),
        "sufficiency": suff,
        "context_flags": context_flags,
        "competition_today": competition_today(
            target, target_row, standings, h2h_rows, rows_by_id, domestic_standings),
        "absences": absences,
        "absences_status": absences_status,
        "h2h": h2h[:10],
        "sides": out_sides,
        "commercial_use": False,
        "note": "Evidencia descriptiva: nunca entra en p_model, EV ni stake.",
    }


def _compact(v: dict) -> dict:
    keep = ("fixture_id", "date", "competition", "comp_kind", "round", "venue", "city", "altitude_m", "opponent",
            "opponent_rank_now", "opponent_strength", "gf", "ga", "ht_gf", "ht_ga", "score_60", "result",
            "status", "timeline", "timeline_status", "reds", "formation", "formation_opp", "coach", "coach_opp",
            "xg", "xg_opp", "shots", "shots_opp", "sot", "sot_opp", "possession", "corners", "corners_opp", "tags")
    return {k: v.get(k) for k in keep}


# --------------------------------------------------------------------------- markdown


def _fmt_timeline(m: dict) -> str:
    if m.get("timeline") is None:
        return "sin eventos"
    parts = [f"{int(minute)}'{'+' if who == 'own' else '-'}" for minute, who in m["timeline"]]
    parts += [f"{int(minute)}'R{'propia' if who == 'own' else 'rival'}" for minute, who in m.get("reds") or []]
    return " ".join(parts) or "sin goles"


def _fmt_agg(a: dict) -> str:
    if not a or not a.get("n"):
        return "n=0"
    xg = f" · xG {a['xg_for']}-{a['xg_against']} (n={a['n_xg']})" if a.get("n_xg") else ""
    if a.get("n_xg_atipico"):
        xg += f" · {a['n_xg_atipico']} xG atípico(s) ≥{XG_EXTREME:g} fuera de la media"
    return (f"n={a['n']} {a['record']} · goles {a['gf']}-{a['ga']} (total {a['total']}) · +2,5 {a['over_2_5']}/{a['n']}"
            f" · +3,5 {a['over_3_5']}/{a['n']} · ambos marcan {a['btts']}/{a['n']} · porterías a cero {a['clean_sheets']}"
            f" · sin marcar {a['failed_to_score']}{xg}")


def _fmt_counts(a: dict) -> str:
    """Remates y córners a favor-en contra de un agregado, si hay datos (reparto por rival)."""
    parts = []
    if a.get("shots_for") is not None:
        parts.append(f"remates {a['shots_for']}-{a.get('shots_against')}")
    if a.get("corners_for") is not None:
        parts.append(f"córners {a['corners_for']}-{a.get('corners_against')}")
    return (" · " + " · ".join(parts)) if parts else ""


def _fmt_split(x: dict) -> str:
    if not x or not x.get("n"):
        return "n=0"
    parts = [f"n={x['n']} {x['record']}", f"goles {x['gf']}-{x['ga']}"]
    if x.get("xg") is not None:
        parts.append(f"xG {x['xg']}-{x['xg_opp']}")
    if x.get("shots") is not None:
        parts.append(f"tiros {x['shots']}")
    if x.get("corners") is not None:
        parts.append(f"córners {x['corners']}-{x['corners_opp']}")
    return " · ".join(parts)


def _render_absence_splits(t: dict) -> list[str]:
    lines = []
    for sp in t.get("absence_splits") or []:
        note = "" if sp["status"] == "SUFICIENTE" else " · MUESTRA_INSUFICIENTE: no sacar conclusión"
        lines.append(f"- Sin {sp['player']} ({sp.get('certainty')}, suele jugar {sp.get('usual_position') or '?'}): "
                     f"con él titular {_fmt_split(sp['with'])} | sin él {_fmt_split(sp['without'])}{note}"
                     + (f" · {_fmt_recency(sp['recency'])}" if sp.get("recency") else ""))
    props = [p for p in t.get("absence_prop_splits") or []
             if (p.get("without") or {}).get("n", 0) >= 2 and (p.get("with") or {}).get("n", 0) >= 2]
    # Primero las de muestra suficiente; dentro, los cambios más grandes (relativos a la media con
    # el ausente). Como mucho 12 líneas: la lista completa está en ficha_partido.json.
    props.sort(key=lambda p: (p["status"] == "SUFICIENTE",
                              abs(p["without"]["mean"] - p["with"]["mean"]) / max(p["with"]["mean"], 0.5)), reverse=True)
    if props or t.get("absence_splits"):
        lines.append("  - Ojo: con/sin no aísla al jugador (cambian rivales, sede y momento); úsalo como pista, no como prueba.")
    for p in props[:12]:
        w, wo = p["with"], p["without"]
        note = "" if p["status"] == "SUFICIENTE" else " · muestra corta"
        lines.append(f"  - Prop {p['player']} {p['metric']}: con {p['absent']} {w['mean']}/partido (n={w['n']}) | "
                     f"sin él {wo['mean']}/partido (n={wo['n']}){note}")
    if t.get("absence_prop_splits") and not props:
        lines.append("  - Props del equipo: no hay 2+ partidos con y sin el ausente en sus muestras; no se puede medir el reparto.")
    return lines


def h2h_flags(d: dict, m: dict) -> str:
    """Marcas de un cruce directo: sede neutral y partido anterior al entrenador actual de alguno de los dos."""
    flags = []
    # Solo torneos que se juegan en sede neutra: comparar ciudades daba falsos positivos (Napoli/Naples).
    comp = _norm(m.get("competition"))
    if m.get("venue") == "H" and any(t in comp for t in ("super cup", "supercopa", "supercoppa", "community shield")):
        flags.append("SEDE_NEUTRAL")
    date = str(m.get("date") or "")
    for side in ("home", "away"):
        since = ((d.get("sides") or {}).get(side) or {}).get("coach_regime", {}).get("since")
        if date and since and date < str(since):
            flags.append(f"ANTERIOR_AL_ENTRENADOR_ACTUAL_{'LOCAL' if side == 'home' else 'VISITANTE'}")
    return (" · " + ", ".join(flags)) if flags else ""


def render_markdown(d: dict) -> str:
    s = d["sufficiency"]
    lines = [
        f"# Ficha del partido {d['fixture_id']} · {d['home']} – {d['away']}",
        f"Inicio UTC {d['kickoff_utc']} · {d.get('competition') or ''} · sede hoy: {d.get('venue_city_today') or 'N/D'}"
        + (f" ({d['altitude_today_m']} m)" if d.get("altitude_today_m") else ""),
        "",
        f"**Suficiencia de datos: {s['status']}** — " + ("; ".join(s["reasons"]) or "sin carencias") + f". Regla: {s['rule']}",
        "",
        "## Señales de contexto (verificables)",
        *(f"- {flag}" for flag in d["context_flags"] or ["Ninguna señal automática."]),
        f"- {d['standings_note']}",
        "",
    ]
    lines += render_competition_today(d)
    form = d.get("forma_ajustada_por_rival")
    if form:
        from bet_engine.modeling.opponent_strength import adjusted_form_lines

        lines += ["## Forma ajustada por rival (motor)",
                  "Cada partido se lleva a 'rival medio' con la clasificación actual: unos números altos "
                  "contra rivales flojos no son una mejora. MEJORA/EMPEORA exige ±15 % frente a la temporada "
                  "en remates y tiros a puerta, ±30 % en goles (6 partidos de goles son muy ruidosos).",
                  *adjusted_form_lines(form.get("home") or {}, d["home"]),
                  *adjusted_form_lines(form.get("away") or {}, d["away"]), ""]
    for side in ("home", "away"):
        t = d["sides"][side]
        p, r, rest = t["profile"], t["coach_regime"], t["rest"]
        lines += [
            f"## {t['team']} ({'local' if side == 'home' else 'visitante'}) · puesto actual {t.get('rank_now') or 'N/D'}",
            f"- Perfil (últimos 10): sistema más usado {p.get('modal_formation') or 'N/D'} {p.get('formations_used') or ''}; "
            f"posesión {p.get('possession_avg_last10')} ({p.get('possession_style') or 'N/D'}); tiros {p.get('shots_avg_last10')}.",
            f"- Entrenador: {r.get('current') or 'N/D'} · "
            + (f"dirige toda la muestra ({r.get('matches')} partidos, al menos desde {r.get('since')}; puede llevar más tiempo)"
               if r.get("since_is_sample_start") else
               f"{r.get('matches')} partidos en la muestra desde {r.get('since')}"
               + (f" · antes {r['previous']} (hasta {r.get('previous_last_match')})" if r.get("previous") else ""))
            + ("".join(f" · dato anómalo ignorado: {a['date']} atribuido a {a['coach']}"
                       for a in r.get("anomalous_coach_entries") or [])),
            f"- Descanso: {rest.get('days_since_last')} días · último: {rest.get('last_match')} · {rest.get('matches_last_14_days')} partidos en 14 días.",
            f"- Últimos 5: {_fmt_agg(t['windows']['last_5'])}",
            f"- Últimos 10: {_fmt_agg(t['windows']['last_10'])}",
            f"- Muestra completa: {_fmt_agg(next(iter(v for k, v in t['windows'].items() if k not in ('last_5', 'last_10'))))}",
            f"- Misma sede que hoy ({'casa' if side == 'home' else 'fuera'}): {_fmt_agg(t['same_venue_as_today'])}",
            f"- Solo la competición de hoy ({d.get('competition') or 'N/D'}): {_fmt_agg(t['league_only'])}",
            f"- Solo su liga doméstica: {_fmt_agg(t.get('domestic_league_only') or {})}",
            f"- Copas y continentales (oficiales, otro contexto de rotación e incentivo): {_fmt_agg(t.get('cups_and_continental') or {})}",
            f"- Amistosos (aparte, fuera de las medias: rotaciones y ritmo de pretemporada; útiles para ver sistema y "
            f"jugadores nuevos): {_fmt_agg(t.get('friendlies') or {})}",
            f"- Solo entrenador actual: {_fmt_agg(t['current_coach_only'])}",
            "- Contra rivales por puesto actual"
            + (f" en su liga ({t['strength_source'].split(': ', 1)[-1]})" if str(t.get("strength_source", "")).startswith("LIGA_DOMESTICA") else "")
            + ": " + (" | ".join(
                f"{k}: {_fmt_agg(v)}{_fmt_counts(v)}" for k, v in t["vs_opponent_strength_now"].items() if v.get("n"))
                or "sin clasificación disponible"),
            f"- Contra rivales de perfil parecido al de hoy {t['vs_similar_opponents']['criterion']}: "
            f"{_fmt_agg(t['vs_similar_opponents']['aggregate'])}",
        ]
        vs = t["vs_opponent_strength_now"]
        sv = t["same_venue_as_today"]
        lines.append("- **1.ª parte, en PARTIDOS con gol** (marcador al descanso; un gol de cualquiera de los dos cuenta; "
                     "lo que decide «Más/Menos de 0,5 goles 1.ª parte»): "
                     f"últimos 5: {fmt_first_half(t['windows']['last_5'].get('first_half'))} · "
                     f"últimos 10: {fmt_first_half(t['windows']['last_10'].get('first_half'))} · "
                     f"muestra completa: {fmt_first_half(next(iter(v for k, v in t['windows'].items() if k not in ('last_5', 'last_10'))).get('first_half'))} · "
                     f"misma sede que hoy: {fmt_first_half(sv.get('first_half'))}")
        rival_bits = [f"{k} {fmt_first_half(v.get('first_half'))}" for k, v in vs.items() if v.get("n")]
        if rival_bits:
            lines.append("- **1.ª parte según el rival** (puesto actual: TOP/MEDIO/BAJO; no es lo mismo marcarle al "
                         "colista que a un rival de arriba, y los rivales europeos sin puesto no entran; esta ficha no pondera por rival: léelo tú): "
                         + " | ".join(rival_bits))
        agg = t["windows"]["last_10"]
        if agg.get("n_timeline"):
            lines += [
                f"- Estado del marcador (últimos 10): marca primero {agg['scored_first']['n']} veces → {agg['scored_first']['record']}; "
                f"encaja primero {agg['conceded_first']['n']} → {agg['conceded_first']['record']}.",
                f"- Goles (no partidos) a favor por tramo, últimos 10 partidos de todas las competiciones "
                f"(n={agg['n_timeline_matches']}): {agg['goals_for_by_period']} · en contra: {agg['goals_against_by_period']}. "
                "Son goles sumados: varios goles de un mismo partido (p. ej. tres en los primeros 15') inflan el tramo; "
                "para «hubo gol en la 1.ª parte» usa la línea de partidos con gol.",
                f"- Guiones (últimos 10): {agg['tags'] or 'sin etiquetas'}",
            ]
        regs = t["regulars"]
        if regs:
            lines.append("- Habituales (cuota de minutos, últimos 10): " + ", ".join(
                f"{x['name']} {int(x['share'] * 100)}%" for x in list(regs.values())[:11]))
        abs_side = d["absences"][side]
        out_today = [a for a in abs_side if a.get("certainty") != "DUDA"]
        doubts = [a for a in abs_side if a.get("certainty") == "DUDA"]

        def item(a: dict) -> str:
            return (f"{a['player']} ({a.get('certainty') or '?'} · {a['type']}: {a['reason']}"
                    f"{', HABITUAL' if a['is_regular'] else ''} · {_fmt_recency(a.get('recency'))})")

        status = (d.get("absences_status") or {}).get(side)
        lines.append("- Bajas informadas para hoy: " + ("; ".join(item(a) for a in out_today) or {
            "SIN_DATOS": "SIN DATOS: API-Football no informa de bajas de ninguno de los dos equipos. No significa que no haya",
            "NO_CONSULTADAS": "SIN DATOS: no se pudieron consultar",
        }.get(status, "ninguna en API-Football para este equipo (no implica que no haya)")))
        if doubts:
            lines.append("- En duda (no son bajas: del 8-dic al 1-ene jugó la mitad de los habituales en duda): "
                         + "; ".join(item(a) for a in doubts))
        if t.get("regulars_not_playing"):
            lines.append("- Habituales que no jugaron el último partido oficial y que la API no da de baja (lesión, descanso o "
                         "decisión del entrenador: averígualo): " + "; ".join(
                             f"{u['player']} ({_fmt_recency(u['recency'])}"
                             f"{', en el banquillo en ' + str(u['recency']['on_bench']) if u['recency']['on_bench'] else ''})"
                             for u in t["regulars_not_playing"]))
        if any((a.get("recency") or {}).get("status") in ("ANTIGUA", "NO_HA_JUGADO_EN_LA_MUESTRA") for a in abs_side):
            lines.append("  - Una baja ANTIGUA no es novedad: el equipo ya jugó sin él y la cuota lo recoge.")
        lines += _render_absence_splits(t)
        lines += ["", "| Fecha | Comp. | Sede | Rival (puesto actual) | Res. | Desc. | 60' | Goles/rojas (minuto) | Sistema vs rival | Entrenador | xG | Tiros | Posesión | Córners | Guion |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for m in t["matches"]:
            s60 = f"{m['score_60'][0]}-{m['score_60'][1]}" if m.get("score_60") else "-"
            ht = f"{m['ht_gf']}-{m['ht_ga']}" if m.get("ht_gf") is not None else "-"
            alt = f" {m['altitude_m']}m" if m.get("altitude_m") else ""
            lines.append(
                f"| {m['date']} | {(m.get('competition') or '')[:18]}{' (AMISTOSO)' if m.get('comp_kind') == 'AMISTOSO' else ''} | {m['venue']}{alt} | {m['opponent']} ({m.get('opponent_rank_now') or '-'}) "
                f"| {m['gf']}-{m['ga']} {m['result']} | {ht} | {s60} | {_fmt_timeline(m)} | {m.get('formation') or '-'} vs {m.get('formation_opp') or '-'} "
                f"| {m.get('coach') or '-'} | {m.get('xg') if m.get('xg') is not None else '-'}-{m.get('xg_opp') if m.get('xg_opp') is not None else '-'} "
                f"| {int(m['shots']) if m.get('shots') is not None else '-'}-{int(m['shots_opp']) if m.get('shots_opp') is not None else '-'} "
                f"| {str(int(m['possession'])) + '%' if m.get('possession') is not None else '-'} "
                f"| {int(m['corners']) if m.get('corners') is not None else '-'}-{int(m['corners_opp']) if m.get('corners_opp') is not None else '-'} "
                f"| {', '.join(m.get('tags') or []) or '-'} |")
        lines.append("")
    if d["h2h"]:
        lines += ["## Cruces directos (desde el local)",
                  *(f"- {m['date']} {m.get('competition') or ''} · {m['venue']} {m.get('city') or ''}"
                    f"{' ' + str(m['altitude_m']) + 'm' if m.get('altitude_m') else ''} · {m['gf']}-{m['ga']} · {_fmt_timeline(m)}"
                    f" · {', '.join(m.get('tags') or [])}{h2h_flags(d, m)}" for m in d["h2h"]),
                  "Los cruces anteriores a la fecha en que cada entrenador actual empezó la muestra se jugaron con "
                  "otro banquillo (o con una plantilla distinta): son contexto, no evidencia de lo que hará hoy este "
                  "equipo. `SEDE_NEUTRAL` = Supercopa u otro torneo en sede neutra: la «H» no cuenta como ventaja de casa.", ""]
    lines += ["Leyenda: en goles/rojas, `+` gol propio, `-` gol rival, `R` expulsión. 60' = marcador al minuto 60.",
              "Guiones = reglas simples (ver bet_engine/context/match_dossier.py::_script_tags), no juicios del modelo."]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- recolección


def collect_inputs(client, target: dict, *, history: int = 20, cutoff: datetime | None = None,
                   live: bool = False) -> dict:
    """Recolecta con `prematch_phase1.DeepCollector` (núcleo: historial + `fixtures?ids=` con
    eventos, alineaciones, estadísticas y jugadores embebidos) más clasificación, bajas del
    partido y cruces directos. ~9 llamadas por partido sin caché. Nunca lanza: lo que falte
    queda en `request_statuses`."""
    from prematch_phase1 import DeepCollector, endpoint_key

    cutoff = cutoff or datetime.now(timezone.utc)
    dc = DeepCollector(client, history=history, cutoff=cutoff, core_only=True, live=live)
    identity = {"api_fixture_id": int(target["fixture_id"]), "kickoff_utc": target["kickoff_utc"],
                "home_team_id": int(target["home_id"]), "away_team_id": int(target["away_id"]),
                "league_id": target.get("league_id"), "season": target.get("season"),
                "bwin_event_id": target.get("bwin_event_id"), "bwin_binding_status": "VERIFIED"}
    collected = dc.collect_fixture(identity)
    scope = {"api_fixture_id": identity["api_fixture_id"], "target_kickoff_utc": target["kickoff_utc"]}
    standings = injuries = h2h = None
    if target.get("league_id") and target.get("season"):
        res = dc.request("standings", {"league": target["league_id"], "season": target["season"]},
                         scope={**scope, "role": "competition_context"})
        if res:
            standings = [g for league in res.response for g in ((league.get("league") or {}).get("standings") or [])]
    res = dc.request("injuries", {"fixture": identity["api_fixture_id"]}, scope={**scope, "role": "target_availability"})
    injuries = res.response if res else None
    res = dc.request("fixtures/headtohead", {"h2h": f"{identity['home_team_id']}-{identity['away_team_id']}", "last": 10},
                     scope={**scope, "role": "head_to_head"})
    h2h = res.response if res else None

    rows: dict[int, dict] = {}
    history_ids: dict[str, list[int]] = {"home": [], "away": []}
    target_row = None
    for key, result in dc.results.items():
        if result.endpoint != "fixtures":
            continue
        params = result.params or {}
        for row in result.response or []:
            fid = (row.get("fixture") or {}).get("id")
            if not isinstance(fid, int):
                continue
            if "ids" in params or fid not in rows:
                rows[fid] = row
            if params.get("id") and str(params["id"]) == str(identity["api_fixture_id"]):
                target_row = row
    for side in ("home", "away"):
        key = endpoint_key("fixtures", {"team": identity[f"{side}_team_id"], "last": max(history, 1)})
        res = dc.results.get(key)
        if res:
            history_ids[side] = [(r.get("fixture") or {}).get("id") for r in res.response
                                 if (r.get("fixture") or {}).get("id") != identity["api_fixture_id"]]
    for row in h2h or []:
        fid = (row.get("fixture") or {}).get("id")
        if isinstance(fid, int) and fid not in rows:
            rows[fid] = row
    domestic = _domestic_standings(dc, target, target_row, rows, history_ids, scope)
    return {"rows_by_id": rows, "history_ids": history_ids, "standings": standings, "injuries": injuries,
            "h2h_rows": h2h, "target_row": target_row, "domestic_standings": domestic,
            "collector_status": collected.get("status"),
            "request_statuses": collected.get("request_statuses"),
            "pending_historical_detail": len(collected.get("pending_historical_detail") or [])}


def _domestic_standings(dc, target: dict, target_row: dict | None, rows: dict[int, dict],
                        history_ids: dict[str, list[int]], scope: dict) -> dict:
    """Clasificación de la liga de cada equipo cuando hoy juega copa o torneo continental (prioridad
    de rotación). La liga sale del partido de liga más reciente de su historial; 1 llamada por liga
    y temporada (caché compartida). Nunca lanza."""
    league = (target_row or {}).get("league") or {"id": target.get("league_id"), "name": target.get("league")}
    if competition_kind(league) not in ("COPA", "CONTINENTAL"):
        return {}
    out: dict[str, dict] = {}
    for side in ("home", "away"):
        lg = next((((rows.get(fid) or {}).get("league") or {}) for fid in history_ids.get(side, [])
                   if competition_kind((rows.get(fid) or {}).get("league")) == "LIGA"), None)
        if not lg or not lg.get("id") or not lg.get("season"):
            continue
        try:
            res = dc.request("standings", {"league": lg["id"], "season": lg["season"]},
                             scope={**scope, "role": "domestic_context"})
        except Exception:  # noqa: BLE001 - contexto opcional
            res = None
        if res:
            groups = [g for item in res.response for g in ((item.get("league") or {}).get("standings") or [])]
            out[side] = {"league": lg.get("name"), "league_id": lg["id"], "season": lg["season"], "groups": groups}
    return out
