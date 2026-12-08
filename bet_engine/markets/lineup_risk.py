"""Riesgo de alineación del EQUIPO antes del XI oficial (Paso 4 de docs/PLAN_FLUJO_ANTICIPADO.md).

Mide el riesgo de rotación masiva con lo que ya trae el paquete: descanso desde el último
partido jugado (cualquier competición de `statistical_observations`) y carga de partidos en los
últimos 14 días. Las bajas y sanciones no están en los datos actuales (Paso 0(b)), así que se
anotan como ausentes y nunca se inventan. El riesgo del JUGADOR está en `player_role.py`.

Todas las reglas y cortes son PROVISIONAL: se recalibran cuando el ledger tenga evidencia.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

# PROVISIONAL: cortes de descanso (días) y congestión (partidos en la ventana).
SHORT_REST_HIGH_DAYS = 3.0
SHORT_REST_MEDIUM_DAYS = 4.0
CONGESTION_WINDOW_DAYS = 14
CONGESTION_MEDIUM_MATCHES = 4
LEVELS = ("BAJO", "MEDIO", "ALTO", "DESCONOCIDO")


def _ts(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo else None


def team_schedule_context(pre_match: dict[str, Any] | None, kickoff_utc: Any) -> dict[str, Any]:
    """Descanso y carga por lado a partir de los partidos FT observados antes del kickoff."""
    kickoff = _ts(kickoff_utc)
    out: dict[str, Any] = {"rest_days": {}, "matches_last_14d": {}}
    if kickoff is None:
        return out
    for side in ("home", "away"):
        played = sorted(
            stamp for row in ((pre_match or {}).get("statistical_observations") or {}).get(side) or []
            if row.get("status") == "FT" and (stamp := _ts(row.get("kickoff_utc"))) and stamp < kickoff
        )
        if not played:
            continue
        out["rest_days"][side] = round((kickoff - played[-1]).total_seconds() / 86400.0, 2)
        window = kickoff - timedelta(days=CONGESTION_WINDOW_DAYS)
        out["matches_last_14d"][side] = sum(1 for stamp in played if stamp >= window)
    return out


def lineup_risk(context: dict[str, Any] | None) -> dict[str, Any]:
    """`{"level": BAJO|MEDIO|ALTO|DESCONOCIDO, "reasons": [...]}`; puro y determinista.

    `context` admite `lineup_confirmed`, `rest_days{home,away}`, `matches_last_14d{home,away}` y,
    si algún día existen, `unavailable_players{home,away}`. Sin descanso de ambos lados →
    DESCONOCIDO.
    """
    ctx = context or {}
    if ctx.get("lineup_confirmed"):
        return {"level": "BAJO", "reasons": ["XI_CONFIRMADO"]}
    rest = ctx.get("rest_days") or {}
    load = ctx.get("matches_last_14d") or {}
    reasons: list[str] = []
    if "unavailable_players" not in ctx:
        reasons.append("SIN_DATOS_DE_BAJAS_NI_SANCIONES")
    if not all(isinstance(rest.get(side), (int, float)) for side in ("home", "away")):
        return {"level": "DESCONOCIDO", "reasons": ["SIN_DATOS_DE_DESCANSO", *reasons]}
    level = "BAJO"
    for side in ("home", "away"):
        days = float(rest[side])
        if days < SHORT_REST_HIGH_DAYS:
            level = "ALTO"
            reasons.append(f"DESCANSO_CORTO({side}={days:g}d<{SHORT_REST_HIGH_DAYS:g})")
        elif days < SHORT_REST_MEDIUM_DAYS:
            level = "MEDIO" if level == "BAJO" else level
            reasons.append(f"DESCANSO_AJUSTADO({side}={days:g}d<{SHORT_REST_MEDIUM_DAYS:g})")
        matches = load.get(side)
        if isinstance(matches, int) and matches >= CONGESTION_MEDIUM_MATCHES:
            level = "MEDIO" if level == "BAJO" else level
            reasons.append(f"CALENDARIO_CARGADO({side}={matches}_en_{CONGESTION_WINDOW_DAYS}d)")
    return {"level": level, "reasons": reasons}
