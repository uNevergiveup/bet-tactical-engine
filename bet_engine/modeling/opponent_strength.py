"""Fuerza del rival (decisión del usuario, 2026-12-06: "la data se trata como debe ser").

Una media cruda mezcla contextos: 20 remates del Barcelona contra el colista no valen lo mismo que
13 contra un equipo con buena defensa. Este módulo mide la fuerza de cada rival con datos de
API-Football y la usa en dos sitios:

1. **Modelo (remates, tiros a puerta y córners).** Cada partido del historial se lleva a "rival
   medio" antes de estimar: lo que el equipo produjo se divide por la permisividad defensiva del
   rival de ese día, y lo que concedió, por su fuerza ofensiva. El cruce de hoy entra después por la
   parte del rival (lo que concede el rival de hoy, también normalizado). Goles no se tocan: su
   modelo está fijado por la calibración (`config/calibration/goals_ft_domestic_league.json`) y
   cambiarlo exige recalibrar. Faltas y tarjetas tampoco: su relación con la fuerza del rival no es
   monótona (depende del estilo y del marcador) y no hay evidencia para un ajuste fijo.
2. **Forma ajustada para el analista.** Compara los últimos partidos con la temporada, ya
   ajustados por rival, y dice si el calendario reciente fue blando o duro: un equipo que "viene
   fuerte" contra los de abajo no viene fuerte.

Fuerza del rival = goles a favor y en contra por partido en la clasificación de API-Football,
contraídos hacia la media de la liga (K partidos ficticios). Es la clasificación ACTUAL, no la del
día de cada partido: vale para el prepartido (fuerza de hoy de los rivales), no para backtests.
Solo se ajustan partidos de la misma temporada de la tabla; contra equipos fuera de la tabla
(copas, otra liga, otra temporada) el partido queda sin ajustar (factor 1).
"""

from __future__ import annotations

import statistics
from dataclasses import replace
from typing import Any, Iterable

ADJUSTED_FAMILIES = {"SHOTS": "shots", "ON_TARGET": "on_target", "CORNERS": "corners"}
ADJUSTED_METRICS = frozenset(ADJUSTED_FAMILIES.values())
# Elasticidad del volumen ofensivo a la calidad del rival. 1.0 sería suponer que un rival que
# concede el doble de goles concede el doble de remates; con 0.5 la mitad del efecto, conservador.
ALPHA = 0.5
SHRINK_GAMES = 6.0
RATIO_BOUNDS = (0.60, 1.70)
MIN_TABLE_TEAMS = 6
WARNING = "OPPONENT_STRENGTH_ADJUSTED"

# Forma ajustada: ventana reciente frente a la temporada.
FORM_WINDOW = 6
FORM_MIN_RECENT = 5
FORM_MIN_SEASON = 8
# Cambio mínimo para hablar de mejora/empeoramiento. Los goles en 6 partidos son muy ruidosos
# (un 3-0 mueve la media medio gol): se les exige el doble que a remates y tiros a puerta.
FORM_THRESHOLDS = {"goals": 0.30, "shots": 0.15, "on_target": 0.15}


def league_strength_table(standings_raw: Any, league_id: int | None, season: int | None) -> dict[str, Any] | None:
    """Tabla compacta de fuerza a partir de la respuesta `/standings` de API-Football."""
    teams: dict[int, dict[str, Any]] = {}
    for obj in standings_raw or []:
        lg = (obj.get("league") or {}) if isinstance(obj, dict) else {}
        for group in lg.get("standings") or []:
            if not isinstance(group, list):
                continue
            for r in group:
                tid = (r.get("team") or {}).get("id")
                allr = r.get("all") or {}
                goals = allr.get("goals") or {}
                played, gf, ga = allr.get("played"), goals.get("for"), goals.get("against")
                if not isinstance(tid, int) or not all(isinstance(x, int) for x in (played, gf, ga)) or played <= 0:
                    continue
                # Ligas con varias fases (Apertura/Clausura, grupos): la fila con más partidos.
                if tid in teams and teams[tid]["played"] >= played:
                    continue
                teams[tid] = {"rank": r.get("rank"), "played": played, "gf": gf, "ga": ga,
                              "points": r.get("points")}
    if len(teams) < MIN_TABLE_TEAMS:
        return None
    total_played = sum(t["played"] for t in teams.values())
    avg_gf = sum(t["gf"] for t in teams.values()) / total_played
    avg_ga = sum(t["ga"] for t in teams.values()) / total_played
    points = [t["points"] / t["played"] for t in teams.values() if isinstance(t.get("points"), int)]
    return {
        "source": "API_FOOTBALL_STANDINGS_CURRENT",
        "league_id": league_id,
        "season": season,
        "league_gf_pg": round(avg_gf, 4),
        "league_ga_pg": round(avg_ga, 4),
        "league_ppg": round(statistics.fmean(points), 4) if points else None,
        "teams": {str(tid): t for tid, t in sorted(teams.items())},
    }


def _ratio(value_pg: float, played: int, league_avg: float) -> float:
    shrunk = (played * value_pg + SHRINK_GAMES * league_avg) / (played + SHRINK_GAMES)
    lo, hi = RATIO_BOUNDS
    return max(lo, min(hi, shrunk / max(1e-6, league_avg)))


def opponent_profile(table: dict[str, Any] | None, opponent_id: Any) -> dict[str, float] | None:
    """{'defense_leniency', 'attack_strength', 'ppg'} del rival (1.0 = equipo medio)."""
    if not table:
        return None
    t = (table.get("teams") or {}).get(str(opponent_id))
    if not t:
        return None
    played = t["played"]
    return {
        "defense_leniency": _ratio(t["ga"] / played, played, table["league_ga_pg"]),
        "attack_strength": _ratio(t["gf"] / played, played, table["league_gf_pg"]),
        "ppg": (t["points"] / played) if isinstance(t.get("points"), int) else None,
    }


def _applies(table: dict[str, Any], season: Any) -> bool:
    return table.get("season") is None or season == table.get("season")


def adjust_metrics(own: dict[str, Any], conceded: dict[str, Any], profile: dict[str, float] | None,
                   metrics: Iterable[str] = ADJUSTED_METRICS) -> tuple[dict[str, Any], dict[str, Any]]:
    """Lleva un partido a 'rival medio': producción / permisividad^α, concesión / ataque^α."""
    if not profile:
        return dict(own), dict(conceded)
    own, conceded = dict(own), dict(conceded)
    for metric in metrics:
        if own.get(metric) is not None:
            own[metric] = round(float(own[metric]) / profile["defense_leniency"] ** ALPHA, 4)
        if conceded.get(metric) is not None:
            conceded[metric] = round(float(conceded[metric]) / profile["attack_strength"] ** ALPHA, 4)
    return own, conceded


def adjust_bundle(bundle, table: dict[str, Any] | None):
    """(bundle ajustado, nº de partidos ajustados). Sin tabla, el bundle tal cual."""
    if not table:
        return bundle, 0
    count = 0

    def one(m):
        nonlocal count
        profile = opponent_profile(table, m.opponent_id) if _applies(table, m.season) else None
        if not profile:
            return m
        own, conceded = adjust_metrics(m.own_metrics, m.conceded_metrics, profile)
        if own != m.own_metrics or conceded != m.conceded_metrics:
            count += 1
        return replace(m, own_metrics=own, conceded_metrics=conceded)

    adjusted = replace(bundle, home_matches=tuple(one(m) for m in bundle.home_matches),
                       away_matches=tuple(one(m) for m in bundle.away_matches))
    return adjusted, count


def adjusted_families(bundle, table: dict[str, Any] | None, *, history_limit: int = 20) -> dict[str, Any]:
    """Familias SHOTS/ON_TARGET/CORNERS reconstruidas con el historial ajustado por rival."""
    from bet_engine.modeling.distributions import CoherentMatchModeler

    adjusted, count = adjust_bundle(bundle, table)
    if not count:
        return {}
    model = CoherentMatchModeler.build_model(adjusted, history_limit=history_limit)
    out = {}
    for fam in ADJUSTED_FAMILIES:
        est = model.families.get(fam)
        if est is not None:
            out[fam] = replace(est, warnings=tuple(dict.fromkeys(tuple(est.warnings) + (f"{WARNING}_{count}",))))
    return out


# --------------------------------------------------------------------------- forma ajustada


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 3) if values else None


def team_adjusted_form(observations: list[dict[str, Any]], table: dict[str, Any] | None) -> dict[str, Any]:
    """Forma reciente frente a la temporada, ajustada por rival, a partir de las observaciones de la
    preselección (`statistical_observations[<lado>]`: own, conceded, opponent_id, season)."""
    if not table:
        return {"status": "SIN_TABLA_DE_FUERZA"}
    rows = sorted((o for o in observations or [] if o.get("season") == table.get("season")
                   and str(o.get("opponent_id")) in (table.get("teams") or {})),
                  key=lambda o: str(o.get("kickoff_utc")), reverse=True)
    if len(rows) < FORM_MIN_SEASON:
        return {"status": "MUESTRA_CORTA", "season_n": len(rows)}
    league_ppg = table.get("league_ppg")
    metrics = {"goals": "goles", "shots": "remates", "on_target": "tiros_a_puerta"}
    out: dict[str, Any] = {"status": "OK", "season_n": len(rows), "window": FORM_WINDOW, "metrics": {}}
    for metric, label in metrics.items():
        for side_key, side_label, better_up in (("own", "a_favor", True), ("conceded", "en_contra", False)):
            pairs = []
            for o in rows:
                value = (o.get(side_key) or {}).get(metric)
                if value is None:
                    continue
                profile = opponent_profile(table, o.get("opponent_id"))
                ratio = profile["defense_leniency"] if side_key == "own" else profile["attack_strength"]
                pairs.append((float(value), float(value) / ratio ** ALPHA))
            recent, season = pairs[:FORM_WINDOW], pairs
            if len(recent) < FORM_MIN_RECENT or len(season) < FORM_MIN_SEASON:
                continue
            s_adj = _mean([a for _, a in season]) or 0.0
            r_adj, r_raw = _mean([a for _, a in recent]), _mean([v for v, _ in recent])
            change = (r_adj - s_adj) / s_adj if s_adj > 0 else 0.0
            if abs(change) < FORM_THRESHOLDS[metric]:
                verdict = "ESTABLE"
            else:
                verdict = "MEJORA" if (change > 0) == better_up else "EMPEORA"
            out["metrics"][f"{label}_{side_label}"] = {
                "temporada_ajustado": s_adj, "recientes_crudo": r_raw, "recientes_ajustado": r_adj,
                "cambio_pct": round(100 * change, 1), "lectura": verdict, "n_recientes": len(recent),
            }
    recent_opp = [p["ppg"] for o in rows[:FORM_WINDOW]
                  if (p := opponent_profile(table, o.get("opponent_id"))) and p.get("ppg") is not None]
    if recent_opp and league_ppg:
        opp_ppg = statistics.fmean(recent_opp)
        rel = opp_ppg / league_ppg
        out["calendario_reciente"] = {
            "puntos_por_partido_rivales": round(opp_ppg, 2), "media_liga": round(league_ppg, 2),
            "lectura": "RIVALES_FLOJOS" if rel < 0.85 else "RIVALES_FUERTES" if rel > 1.15 else "RIVALES_NORMALES",
        }
    return out


def adjusted_form_lines(form: dict[str, Any], team: str) -> list[str]:
    """Líneas Markdown para la ficha del partido."""
    if not form or form.get("status") != "OK":
        status = (form or {}).get("status", "SIN_DATOS")
        return [f"- {team}: forma ajustada no disponible ({status})."]
    cal = form.get("calendario_reciente") or {}
    head = f"- **{team}** (últimos {form['window']} vs temporada, {form['season_n']} partidos de liga/temporada"
    head += (f"; calendario reciente {cal['lectura']}: rivales {cal['puntos_por_partido_rivales']} pts/partido "
             f"vs media {cal['media_liga']})" if cal else ")")
    if form.get("tabla"):
        head += f" · fuerza medida en su liga ({form['tabla'].split(': ', 1)[-1]}), no comparable con la del rival de hoy"
    lines = [head]
    for name, m in form["metrics"].items():
        lines.append(f"  - {name.replace('_', ' ')}: temporada {m['temporada_ajustado']} → recientes "
                     f"{m['recientes_ajustado']} ajustado ({m['recientes_crudo']} crudo), {m['cambio_pct']:+.1f} % · "
                     f"**{m['lectura']}**")
    return lines
