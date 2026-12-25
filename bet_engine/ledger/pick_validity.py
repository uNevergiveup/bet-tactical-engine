"""Qué fila de `llm_pivots` cuenta (auditoría integral, 2026-12-25). Una sola regla para la consola, los
informes, el semáforo, el freno y la web pública; antes cada uno repetía la suya.

1. **Fuera de plazo**: un pick registrado a la hora del inicio o después no cuenta, aunque su archivo diga que
   se escribió antes: la única prueba de que es previo es la hora a la que entró en el ledger. No se borra.
   Casos: Manchester United–Leipzig (26 h después), Getafe–Inter d'Escaldes, Le Havre–Le Mans y Zulte
   Waregem–Standard.
2. **Respaldo descartado**: si un cierre posterior, y previo al inicio, descarta el respaldo sin elegir otro, el
   anterior deja de ser el pick del partido (`backup_discards`). Un cierre con formato inválido no descarta, y
   tampoco uno que no pudo evaluarlo (refresh sin catálogo): Bayern–Werder, 2026-12-18, escribió
   `pick_respaldo: null` porque no había catálogo y ratificó el pick en el texto.
3. **Vigente**: de los respaldos en plazo de un partido no descartado, el último registrado.
4. **Espera el once** (`lineup_wait`): la prensa se contradice sobre un jugador clave. Sigue siendo el vigente, pero
   en papel, hasta que un cierre lo revise con los 22 titulares al menos `LINEUP_UNLOCK_LEAD` minutos antes.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from bet_engine.ledger import epoch

KIND_BACKUP = "RESPALDO"
LINEUP_UNLOCK_LEAD = 5  # minutos: después ya no da tiempo a apostarlo

SCHEMA = """
CREATE TABLE IF NOT EXISTS backup_discards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    refresh_id TEXT NOT NULL,
    reason TEXT,
    registered_at_utc TEXT NOT NULL,
    revoked_at_utc TEXT,
    UNIQUE(fixture_id, refresh_id)
);
"""


def parse_utc(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        out = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return out if out.tzinfo else out.replace(tzinfo=timezone.utc)


def has_started(kickoff_utc: Any, now: Any) -> bool:
    """¿El partido ya había empezado en `now`? Sin hora de inicio conocida no se puede afirmar: False."""
    kickoff, moment = parse_utc(kickoff_utc), parse_utc(now)
    return bool(kickoff and moment and moment >= kickoff)


def is_late(row: dict[str, Any]) -> bool:
    """Registrado a la hora del inicio o después."""
    return has_started(row.get("kickoff_utc"), row.get("registered_at_utc"))


def waits_lineup(row: dict[str, Any]) -> bool:
    """Respaldo en papel porque la prensa se contradice y nadie lo ha revisado con el once oficial."""
    return bool(row.get("lineup_wait")) and not row.get("lineup_confirmed_utc")


def lineup_deadline(kickoff_utc: Any) -> datetime | None:
    kickoff = parse_utc(kickoff_utc)
    return kickoff - timedelta(minutes=LINEUP_UNLOCK_LEAD) if kickoff else None


def lineup_too_late(kickoff_utc: Any, now: Any) -> bool:
    """¿Ya no se puede desbloquear? Sin hora de inicio conocida no se puede afirmar: False."""
    limit, moment = lineup_deadline(kickoff_utc), parse_utc(now)
    return bool(limit and moment and moment > limit)


def countable(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filas de la versión actual del flujo (`epoch`) registradas antes del inicio."""
    return [r for r in epoch.current_rows(rows) if not is_late(r)]


def discards(conn: sqlite3.Connection) -> dict[int, dict[str, Any]]:
    """{fixture_id: descarte vigente}. Solo lectura; {} si la tabla aún no existe."""
    try:
        cur = conn.execute("SELECT * FROM backup_discards WHERE revoked_at_utc IS NULL ORDER BY id")
    except sqlite3.OperationalError:
        return {}
    cols = [c[0] for c in cur.description]
    return {r["fixture_id"]: r for r in (dict(zip(cols, x)) for x in cur.fetchall())}


def current_backups(rows: Iterable[dict[str, Any]],
                    discarded: Iterable[int] = ()) -> dict[int, dict[str, Any]]:
    """{fixture_id: respaldo vigente}, sin los tardíos ni los de partidos con el respaldo descartado."""
    skip = set(discarded)
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        if (r.get("kind") or "PIVOT") != KIND_BACKUP or r["fixture_id"] in skip or is_late(r):
            continue
        prev = out.get(r["fixture_id"])
        if prev is None or _order(r) > _order(prev):
            out[r["fixture_id"]] = r
    return out


def _order(row: dict[str, Any]) -> tuple[str, int]:
    return (row.get("registered_at_utc") or "", row.get("id") or 0)
