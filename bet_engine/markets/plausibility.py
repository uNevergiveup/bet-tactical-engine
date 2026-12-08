"""Chequeo de plausibilidad contra la tabla de clasificación (Paso 6,
docs/PLAN_CORRECCION_FLUJO.md): una anotación de solo lectura, nunca un bloqueo. Si el lado que
`p_model_raw` favorece en un mercado de resultado (1X2, doble oportunidad, hándicap) tiene un
rendimiento por partido claramente peor en la tabla que su rival, se marca `CONTRADICE_TABLA`
para revisión posterior -- no cambia `bet_authorized`, no toca `stake_pct`, no es un
`blocking_reason` más. Sirve para que el análisis futbolístico (CLAUDE.md, sección 3) tenga una
señal objetiva de cuándo el modelo se aparta de lo que dice la clasificación, sin inventar un
veto automático sobre algo tan ruidoso como la tabla.
"""

from __future__ import annotations

from typing import Any

# Umbral y mínimo de partidos jugados: ver docs/PLAN_CORRECCION_FLUJO.md, Paso 6.
MIN_PPG_GAP_FOR_FLAG: float = 0.75
MIN_PLAYED_FOR_FLAG: int = 8


def _implied_side(market_family: str | None, canonical_key: str | None) -> str | None:
    """A qué lado (home/away) favorece esta selección, o None si el mercado no toma partido
    por un lado único (empate, doble oportunidad "12", o una familia no cubierta)."""
    fam = str(market_family or "").upper()
    ck = str(canonical_key or "")
    if fam == "MATCH_RESULT_1X2":
        if ck == "home_win":
            return "home"
        if ck == "away_win":
            return "away"
        return None
    if fam == "DOUBLE_CHANCE":
        if ck == "double_chance_1x":
            return "home"
        if ck == "double_chance_x2":
            return "away"
        return None
    if "HANDICAP" in fam:
        if ck.endswith("_home"):
            return "home"
        if ck.endswith("_away"):
            return "away"
        return None
    return None


def _ppg(standing: dict[str, Any] | None) -> float | None:
    if not isinstance(standing, dict) or standing.get("status") != "AVAILABLE":
        return None
    played = standing.get("played")
    points = standing.get("points")
    if (not isinstance(played, (int, float)) or isinstance(played, bool)
            or not isinstance(points, (int, float)) or isinstance(points, bool)
            or played < MIN_PLAYED_FOR_FLAG):
        return None
    return points / played


def plausibility_flag(option: dict[str, Any], football_context: dict[str, Any] | None) -> str | None:
    """`"CONTRADICE_TABLA"` si el lado que `p_model_raw` favorece (probabilidad > 0.5 en un
    mercado MATCH_RESULT_1X2/DOUBLE_CHANCE/*HANDICAP*) tiene puntos-por-partido peores que su
    rival por al menos `MIN_PPG_GAP_FOR_FLAG`, con ambos lados con `>= MIN_PLAYED_FOR_FLAG`
    partidos jugados en la tabla. `None` en cualquier otro caso (mercado no cubierto, el modelo
    no favorece ese lado, o faltan datos de tabla) -- nunca inventa un dato que no está.
    """
    qp = option.get("quant_policy") or {}
    p_raw = qp.get("p_model_raw")
    if not isinstance(p_raw, (int, float)) or isinstance(p_raw, bool) or p_raw <= 0.5:
        return None
    side = _implied_side(option.get("market_family"), option.get("canonical_key"))
    if side is None:
        return None
    standings = (football_context or {}).get("standings") or {}
    home_ppg = _ppg(standings.get("home"))
    away_ppg = _ppg(standings.get("away"))
    if home_ppg is None or away_ppg is None:
        return None
    favored_ppg = home_ppg if side == "home" else away_ppg
    rival_ppg = away_ppg if side == "home" else home_ppg
    if rival_ppg - favored_ppg >= MIN_PPG_GAP_FOR_FLAG:
        return "CONTRADICE_TABLA"
    return None
