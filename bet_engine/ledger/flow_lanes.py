"""Carriles del flujo (decisión del usuario, 2026-12-29): un solo «Pick principal» por partido.

El pick principal es el que se juega; su clave interna sigue siendo `RESPALDO` / `pick_respaldo` para no reescribir
el ledger, el freno ni las notas. El carril de **valor** (PICK_LLM y los picks con stake del motor) queda `CONGELADO`
hasta poder comparar cuotas de varias casas: el encargo de cierre ya no lo pide y `check-cierre-decision` lo rechaza
en los cierres preparados desde `desde_utc`. Los anteriores siguen valiendo. `config/flow_lanes.json` con
`"estado": "ACTIVO"` lo devuelve todo a como estaba; sin archivo o ilegible, también está activo.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

CONFIG = Path(__file__).resolve().parents[2] / "config" / "flow_lanes.json"
ACTIVE, FROZEN = "ACTIVO", "CONGELADO"
VALUE_DECISIONS = frozenset({"PICK", "PICK_TACTICO_PROP", "PICK_LLM"})


def _parse(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


@lru_cache(maxsize=None)
def _load(path: str) -> dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8")).get("valor")
    except (OSError, ValueError, AttributeError):
        raw = None
    raw = raw if isinstance(raw, dict) else {}
    frozen = raw.get("estado") == FROZEN and _parse(raw.get("desde_utc")) is not None
    return {"estado": FROZEN if frozen else ACTIVE, "desde_utc": raw.get("desde_utc") if frozen else None,
            "motivo": raw.get("motivo") if frozen else None}


def value_lane() -> dict[str, Any]:
    """`{"estado", "desde_utc", "motivo"}` del carril de valor, tal como lo recibe la consola."""
    return dict(_load(str(CONFIG)))


def value_frozen(at: Any = None) -> bool:
    """¿Estaba congelado el carril de valor en `at` (hora del refresh o del inicio)? Sin hora legible, no: un cierre
    antiguo sin fecha sigue valiendo. `at=None` no significa «ahora»; pásala siempre."""
    lane, moment = value_lane(), _parse(at)
    return lane["estado"] == FROZEN and moment is not None and moment >= _parse(lane["desde_utc"])


def value_verdict(decision: str | None, kickoff_utc: Any) -> str | None:
    """Veredicto de valor que se enseña: el de los partidos anteriores a la congelación y cualquier pick de valor que
    llegara a existir. El «NO_BET» de un partido nuevo es un campo técnico, no una opinión: no se enseña."""
    if decision in VALUE_DECISIONS or not value_frozen(kickoff_utc):
        return decision
    return None
