"""Cuándo se liquida un partido (decisión del usuario, 2026-12-29: «entre 1.50 a 2 horas»).

El reloj solo abre la puerta; quien manda es el estado de API-Football: sin FT/AET/PEN no hay marcador
guardado, así que un descuento largo, una prórroga o un inicio con retraso se quedan pendientes y se
piden otra vez en la siguiente pasada.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

# Inicio + 1 h 50 min: desde aquí se pide el marcador y se liquida.
SETTLE_FROM_MINUTES = 110
MIN_HOURS_AFTER_KICKOFF = SETTLE_FROM_MINUTES / 60
# Inicio + 2 h: hasta aquí, un partido terminado cuya respuesta aún no trae estadísticas, goles o
# jugadores no se guarda (el marcador guardado no se reescribe y dejaría córners, tarjetas y props sin
# liquidar). Después se guarda con lo que haya: muchas ligas nunca publican estadísticas.
WAIT_FOR_STATS_MINUTES = 120


def kickoff_of(fx: dict[str, Any]) -> datetime | None:
    """Hora de inicio (con zona) de una respuesta de `fixtures`, o None."""
    raw = (fx.get("fixture") or {}).get("date")
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def wait_for_stats(fx: dict[str, Any], summary: dict[str, Any] | None, now: datetime) -> bool:
    """True si el partido acaba de terminar y conviene esperar a que la respuesta esté completa."""
    kickoff = kickoff_of(fx)
    if kickoff is None or now >= kickoff + timedelta(minutes=WAIT_FOR_STATS_MINUTES):
        return False
    if summary is None or any(summary.get(k) is None for k in ("team_stats", "goals", "players")):
        return True
    return not summary["players"].get("stats")
