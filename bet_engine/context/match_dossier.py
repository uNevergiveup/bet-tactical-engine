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
import unicodedata
from collections import Counter
from datetime import datetime, timezone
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
    for own_goal_to_opponent in (False, True):
        timeline = []
        for e in goals:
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
            return timeline, "OK"
    return timeline, "NO_CUADRA_CON_MARCADOR"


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
        "venue": "H" if side == "home" else "A",
        "city": venue.get("city"), "altitude_m": city_altitude(venue.get("city")),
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


def sufficiency(home_views: list[dict], away_views: list[dict]) -> dict:
    reasons = []
    counts = {}
    for side, views in (("home", home_views), ("away", away_views)):
        detail = sum(1 for v in views if v.get("has_events") and v.get("has_lineup"))
        stats = sum(1 for v in views if v.get("has_stats"))
        counts[side] = {"matches": len(views), "with_events_and_lineups": detail, "with_stats": stats}
        if detail < LIMITED_DETAIL_PER_TEAM:
            reasons.append(f"{side.upper()}: solo {detail} partidos con eventos y alineaciones (<{LIMITED_DETAIL_PER_TEAM})")
        elif detail < SUFFICIENT_DETAIL_PER_TEAM:
            reasons.append(f"{side.upper()}: {detail} partidos con eventos y alineaciones (<{SUFFICIENT_DETAIL_PER_TEAM})")
        if stats < SUFFICIENT_STATS_PER_TEAM:
            reasons.append(f"{side.upper()}: {stats} partidos con estadísticas (xG, tiros, córners) (<{SUFFICIENT_STATS_PER_TEAM})")
    worst = min(c["with_events_and_lineups"] for c in counts.values())
    worst_stats = min(c["with_stats"] for c in counts.values())
    if worst >= SUFFICIENT_DETAIL_PER_TEAM and worst_stats >= SUFFICIENT_STATS_PER_TEAM:
        status = "SUFICIENTE"
    elif worst >= LIMITED_DETAIL_PER_TEAM:
        status = "LIMITADA"
    else:
        status = "INSUFICIENTE"
    return {"status": status, "counts": counts, "reasons": reasons,
            "rule": (f"SUFICIENTE: >= {SUFFICIENT_DETAIL_PER_TEAM} partidos por equipo con eventos y alineaciones y "
                     f">= {SUFFICIENT_STATS_PER_TEAM} con estadísticas; LIMITADA: >= {LIMITED_DETAIL_PER_TEAM}; "
                     "INSUFICIENTE: menos (el partido no admite prefinalistas).")}


# --------------------------------------------------------------------------- dossier


def build_dossier(target: dict, rows_by_id: dict[int, dict], history_ids: dict[str, list[int]], *,
                  standings: list[dict] | None = None, injuries: list[dict] | None = None,
                  h2h_rows: list[dict] | None = None, target_row: dict | None = None,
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
    for side in ("home", "away"):
        team_id = int(target[f"{side}_id"])
        views = []
        for fid in history_ids.get(side, []):
            row = rows_by_id.get(fid)
            view = match_view(row, team_id, ranks) if row else None
            if view and (kickoff is None or (_dt(view["kickoff_utc"]) or kickoff) < kickoff):
                view["league_id_target"] = target.get("league_id")
                view["opponent_strength"] = _strength_bucket(view.get("opponent_rank_now"), n_teams)
                views.append(view)
        views.sort(key=lambda v: v.get("kickoff_utc") or "", reverse=True)
        views = views[:history_cap]
        sides[side] = {"team_id": team_id, "team": target.get(side), "views": views}

    venue_city = (((target_row or {}).get("fixture") or {}).get("venue") or {}).get("city")
    out_sides = {}
    for side, data in sides.items():
        views = data["views"]
        venue_code = "H" if side == "home" else "A"
        regime = _coach_regime(views)
        league_views = [v for v in views if v.get("league_id") == target.get("league_id")]
        by_strength = {b: aggregate([v for v in views if v.get("opponent_strength") == b])
                       for b in ("TOP", "MEDIO", "BAJO")}
        home_altitudes = [v["altitude_m"] for v in views if v["venue"] == "H" and v.get("altitude_m")]
        out_sides[side] = {
            "team_id": data["team_id"], "team": data["team"],
            "rank_now": ranks.get(data["team_id"]),
            "profile": team_profile(views),
            "coach_regime": {k: v for k, v in regime.items() if k != "views"},
            "windows": {"last_5": aggregate(views[:5]), "last_10": aggregate(views[:10]),
                        f"last_{history_cap}": aggregate(views)},
            "same_venue_as_today": aggregate([v for v in views if v["venue"] == venue_code]),
            "league_only": aggregate(league_views),
            "current_coach_only": aggregate(regime.get("views") or []),
            "vs_opponent_strength_now": by_strength,
            "rest": _rest([{**v, "league_id_target": target.get("league_id")} for v in views], kickoff),
            "plays_home_at_altitude_m": max(home_altitudes) if home_altitudes else None,
            "regulars": _regulars(views),
            "squad": _squad(views),
            "matches": [_compact(v) for v in views],
        }
    for side, rival in (("home", "away"), ("away", "home")):
        similar = _similar_opponent_matches(sides[side]["views"], out_sides[rival]["profile"])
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
                               "minutes_share_last10": regular.get("share") if regular else None})

    for side in ("home", "away"):
        regular_out = [a for a in absences[side] if a["is_regular"]]
        out_sides[side]["absence_splits"] = absence_team_splits(sides[side]["views"], regular_out)
        out_sides[side]["absence_prop_splits"] = absence_prop_splits(
            sides[side]["views"], regular_out, prop_options or [], side)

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
        rest = out_sides[side]["rest"]
        if rest.get("days_since_last") is not None and rest["days_since_last"] < 4:
            context_flags.append(f"{side.upper()}_DESCANSO_CORTO_{rest['days_since_last']}_DIAS")
        if rest.get("matches_last_14_days", 0) >= 4:
            context_flags.append(f"{side.upper()}_CONGESTION_{rest['matches_last_14_days']}_PARTIDOS_EN_14_DIAS")
        # Posible sanción (Braga–Arouca 2026-12-05: Travassos, expulsado el 30-11, no salía en la
        # API de bajas). Roja en el último partido del equipo o en el último de la misma competición.
        views_side = sides[side]["views"]
        recent = views_side[:1] + [v for v in views_side if v.get("league_id") == target.get("league_id")][:1]
        known_out = {a.get("player_id") for a in absences[side]}
        flagged = set()
        for v in recent:
            for minute, pid, name in v.get("own_red_players") or []:
                if pid in known_out or (pid, name) in flagged:
                    continue
                flagged.add((pid, name))
                regular = out_sides[side]["regulars"].get(pid)
                context_flags.append(
                    f"{side.upper()}_POSIBLE_SANCION: {name or '?'} expulsado el {v['date']} ante {v.get('opponent')} "
                    f"({v.get('competition') or '?'}{'' if v.get('league_id') == target.get('league_id') else ', otra competición: puede no sancionar hoy'}, minuto {int(minute)}){' · HABITUAL' if regular else ''} · no figura en la API de bajas: verificar")
        missing = [a for a in absences[side] if a["is_regular"]]
        if missing:
            context_flags.append(f"{side.upper()}_BAJAS_DE_HABITUALES: " + ", ".join(
                f"{a['player'] or '?'} ({a['certainty']})" for a in missing))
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
    return {
        "schema_version": SCHEMA,
        "generated_at_utc": now_utc or datetime.now(timezone.utc).isoformat(),
        "fixture_id": target.get("fixture_id"),
        "home": target.get("home"), "away": target.get("away"),
        "kickoff_utc": target.get("kickoff_utc"),
        "competition": target.get("league"), "league_id": target.get("league_id"),
        "venue_city_today": venue_city, "altitude_today_m": altitude_today,
        "standings_note": "Puesto del rival = clasificación ACTUAL, no la del día de cada partido." if ranks else
                          "Sin clasificación: no hay ajuste por fuerza del rival.",
        "sufficiency": sufficiency(home_v, away_v),
        "context_flags": context_flags,
        "absences": absences,
        "h2h": h2h[:10],
        "sides": out_sides,
        "commercial_use": False,
        "note": "Evidencia descriptiva: nunca entra en p_model, EV ni stake.",
    }


def _compact(v: dict) -> dict:
    keep = ("fixture_id", "date", "competition", "round", "venue", "city", "altitude_m", "opponent",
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
                     f"con él titular {_fmt_split(sp['with'])} | sin él {_fmt_split(sp['without'])}{note}")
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
            f"- Solo liga: {_fmt_agg(t['league_only'])}",
            f"- Solo entrenador actual: {_fmt_agg(t['current_coach_only'])}",
            "- Contra rivales por puesto actual: " + (" | ".join(
                f"{k}: {_fmt_agg(v)}" for k, v in t["vs_opponent_strength_now"].items() if v.get("n"))
                or "sin clasificación disponible"),
            f"- Contra rivales de perfil parecido al de hoy {t['vs_similar_opponents']['criterion']}: "
            f"{_fmt_agg(t['vs_similar_opponents']['aggregate'])}",
        ]
        agg = t["windows"]["last_10"]
        if agg.get("n_timeline"):
            lines += [
                f"- Estado del marcador (últimos 10): marca primero {agg['scored_first']['n']} veces → {agg['scored_first']['record']}; "
                f"encaja primero {agg['conceded_first']['n']} → {agg['conceded_first']['record']}.",
                f"- Goles a favor por tramo: {agg['goals_for_by_period']} · en contra: {agg['goals_against_by_period']}",
                f"- Guiones (últimos 10): {agg['tags'] or 'sin etiquetas'}",
            ]
        regs = t["regulars"]
        if regs:
            lines.append("- Habituales (cuota de minutos, últimos 10): " + ", ".join(
                f"{x['name']} {int(x['share'] * 100)}%" for x in list(regs.values())[:11]))
        abs_side = d["absences"][side]
        lines.append("- Bajas informadas para hoy: " + (", ".join(
            f"{a['player']} ({a.get('certainty') or '?'} · {a['type']}: {a['reason']}{', HABITUAL' if a['is_regular'] else ''})"
            for a in abs_side)
            or "ninguna en API-Football (no implica que no haya)"))
        lines += _render_absence_splits(t)
        lines += ["", "| Fecha | Comp. | Sede | Rival (puesto actual) | Res. | Desc. | 60' | Goles/rojas (minuto) | Sistema vs rival | Entrenador | xG | Tiros | Posesión | Córners | Guion |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for m in t["matches"]:
            s60 = f"{m['score_60'][0]}-{m['score_60'][1]}" if m.get("score_60") else "-"
            ht = f"{m['ht_gf']}-{m['ht_ga']}" if m.get("ht_gf") is not None else "-"
            alt = f" {m['altitude_m']}m" if m.get("altitude_m") else ""
            lines.append(
                f"| {m['date']} | {(m.get('competition') or '')[:18]} | {m['venue']}{alt} | {m['opponent']} ({m.get('opponent_rank_now') or '-'}) "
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
                    f" · {', '.join(m.get('tags') or [])}" for m in d["h2h"]), ""]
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
    return {"rows_by_id": rows, "history_ids": history_ids, "standings": standings, "injuries": injuries,
            "h2h_rows": h2h, "target_row": target_row, "collector_status": collected.get("status"),
            "request_statuses": collected.get("request_statuses"),
            "pending_historical_detail": len(collected.get("pending_historical_detail") or [])}
