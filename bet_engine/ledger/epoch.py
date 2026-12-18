"""Inicio de la versión actual del flujo (decisión del usuario, 2026-12-18).

Antes del 2026-12-08 el proyecto era otro sistema (lotes sin pick de respaldo ni método táctico, y en
noviembre el flujo de partido único): sus aciertos no dicen nada del motor de hoy. `config/ledger_epoch.json`
fija el primer día (de Madrid, por el inicio del partido) que cuenta en la consola (`picks-list`), el
semáforo de familias, el carril del respaldo y los informes de pivotes. Nada se borra del ledger: con
`"desde_madrid": null` vuelve a contar todo.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
CONFIG = Path(__file__).resolve().parents[2] / "config" / "ledger_epoch.json"


@lru_cache(maxsize=None)
def _load(path: str) -> date | None:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8")).get("desde_madrid")
    except (OSError, ValueError, AttributeError):
        return None
    try:
        return date.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None


def start(config: Path | None = None) -> date | None:
    """Primer día de Madrid que cuenta, o None (sin corte)."""
    return _load(str(config or CONFIG))


def madrid_day(kickoff: Any) -> date | None:
    if not kickoff:
        return None
    try:
        dt = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(MADRID).date()


def is_current(kickoff: Any, config: Path | None = None) -> bool:
    """¿El partido entra en la versión actual? Sin fecha de inicio conocida se queda (no se esconde)."""
    first = start(config)
    if first is None:
        return True
    day = madrid_day(kickoff)
    return day is None or day >= first


def current_rows(rows: Iterable[dict[str, Any]], key: str = "kickoff_utc",
                 config: Path | None = None) -> list[dict[str, Any]]:
    return [r for r in rows if is_current(r.get(key), config)]


def clamp_from(date_from: date | None, config: Path | None = None) -> date | None:
    """`date_from` nunca antes del inicio de la versión actual."""
    first = start(config)
    if first is None:
        return date_from
    return first if date_from is None or date_from < first else date_from
