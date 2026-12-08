"""Historial de cuotas y ciclo de vida de mercados Bwin a partir del ledger (Paso 2 de
docs/PLAN_FLUJO_ANTICIPADO.md). Sin red y sin escrituras.

`bwin_quotes` no guarda la hora: se obtiene de `bwin_snapshots.captured_at_utc` enlazando
`bwin_quotes.snapshot_sha256 = bwin_snapshots.txt_sha256`; el kickoff sale de `fixtures`.

Funciones puras sobre filas `{fixture_id, selection_id, market_family, odd, captured_at_utc,
kickoff_utc}`:
- primera y última captura de cada `(fixture_id, selection_id)` y movimiento relativo de cuota;
- selecciones que desaparecen antes del kickoff (están en una captura y faltan en la siguiente
  captura del mismo partido);
- informe por familia (todas las que existan) y tramo de horas a kickoff de la primera captura.
"""

from __future__ import annotations

import sqlite3
import statistics
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

# Tramos de horas a kickoff de la primera captura de la selección (límite inferior inclusive).
HOUR_BUCKETS: tuple[tuple[str, float, float], ...] = (
    (">36h", 36.0, float("inf")),
    ("24-36h", 24.0, 36.0),
    ("12-24h", 12.0, 24.0),
    ("6-12h", 6.0, 12.0),
    ("<6h", float("-inf"), 6.0),
)
INSUFFICIENT_MESSAGE = "INSUFICIENTE: se necesitan ≥ 2 capturas"

_QUOTES_SQL = """
SELECT q.fixture_id, q.selection_id, q.market_family, q.odd, s.captured_at_utc, f.kickoff_utc
FROM bwin_quotes q
JOIN bwin_snapshots s ON s.txt_sha256 = q.snapshot_sha256 AND s.fixture_id = q.fixture_id
LEFT JOIN fixtures f ON f.fixture_id = q.fixture_id
WHERE s.captured_at_utc IS NOT NULL {since}
"""


def _ts(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo else None


def hours_to_kickoff(captured_at: Any, kickoff: Any) -> float | None:
    cap, ko = _ts(captured_at), _ts(kickoff)
    return None if cap is None or ko is None else (ko - cap).total_seconds() / 3600.0


def hour_bucket(hours: float | None) -> str:
    if hours is None:
        return "SIN_KICKOFF"
    return next(name for name, low, high in HOUR_BUCKETS if low <= hours < high)


def load_quote_rows(db_path: Path | str, *, since: str | None = None) -> list[dict[str, Any]]:
    """Lee el ledger en modo solo lectura (URI `mode=ro`)."""
    uri = f"file:{Path(db_path).resolve()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        where = "AND s.captured_at_utc >= ?" if since else ""
        rows = conn.execute(_QUOTES_SQL.format(since=where), (since,) if since else ()).fetchall()
    return [dict(row) for row in rows]


def capture_times(rows: Iterable[dict[str, Any]]) -> dict[int, list[str]]:
    """Capturas distintas (ordenadas) por fixture."""
    times: dict[int, set[str]] = defaultdict(set)
    for row in rows:
        times[row["fixture_id"]].add(str(row["captured_at_utc"]))
    return {fid: sorted(values, key=lambda v: _ts(v) or datetime.min) for fid, values in times.items()}


def selection_lifecycles(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Una entrada por `(fixture_id, selection_id)` con primera/última cuota y desaparición."""
    rows = list(rows)
    times = capture_times(rows)
    series: dict[tuple[int, str], dict[str, Any]] = {}
    for row in rows:
        key = (row["fixture_id"], row["selection_id"])
        item = series.setdefault(key, {"fixture_id": key[0], "selection_id": key[1],
                                       "market_family": row.get("market_family") or "SIN_FAMILIA",
                                       "kickoff_utc": row.get("kickoff_utc"), "points": {}})
        if row.get("odd") is not None:
            item["points"][str(row["captured_at_utc"])] = float(row["odd"])
    out = []
    for item in series.values():
        fixture_times = times[item["fixture_id"]]
        seen = [t for t in fixture_times if t in item["points"]]
        if not seen:
            continue
        first, last = seen[0], seen[-1]
        later = fixture_times[fixture_times.index(last) + 1:]
        kickoff = _ts(item["kickoff_utc"])
        missing_after = next((t for t in later if kickoff is None or (_ts(t) and _ts(t) < kickoff)), None)
        odd_first, odd_last = item["points"][first], item["points"][last]
        out.append({
            "fixture_id": item["fixture_id"], "selection_id": item["selection_id"],
            "market_family": item["market_family"], "captures": len(seen),
            "fixture_captures": len(fixture_times),
            "first_utc": first, "last_utc": last, "odd_first": odd_first, "odd_last": odd_last,
            "move_rel": (odd_last - odd_first) / odd_first if len(seen) >= 2 else None,
            "hours_to_kickoff_first": hours_to_kickoff(first, item["kickoff_utc"]),
            "disappeared": missing_after is not None,
            "hours_to_kickoff_disappeared": hours_to_kickoff(missing_after, item["kickoff_utc"]) if missing_after else None,
        })
    return sorted(out, key=lambda r: (r["fixture_id"], r["selection_id"]))


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    low, high = int(pos), min(int(pos) + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def lifecycle_report(lifecycles: list[dict[str, Any]]) -> dict[str, Any]:
    """Agregado por familia × tramo. Solo cuentan selecciones de partidos con ≥ 2 capturas."""
    multi = [lc for lc in lifecycles if lc["fixture_captures"] >= 2]
    if not multi:
        return {"status": INSUFFICIENT_MESSAGE, "groups": []}
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for lc in multi:
        groups[(lc["market_family"], hour_bucket(lc["hours_to_kickoff_first"]))].append(lc)
    order = {name: i for i, (name, _, _) in enumerate(HOUR_BUCKETS)}
    out = []
    for (family, bucket), items in sorted(groups.items(), key=lambda kv: (kv[0][0], order.get(kv[0][1], 99))):
        moves = [lc["move_rel"] for lc in items if lc["move_rel"] is not None]
        gone = [lc for lc in items if lc["disappeared"]]
        gone_hours = [lc["hours_to_kickoff_disappeared"] for lc in gone if lc["hours_to_kickoff_disappeared"] is not None]
        out.append({
            "market_family": family, "bucket": bucket, "selections": len(items),
            "with_2plus_captures": sum(1 for lc in items if lc["captures"] >= 2),
            "disappeared_pct": round(100.0 * len(gone) / len(items), 1),
            "disappeared_median_hours_to_kickoff": round(statistics.median(gone_hours), 2) if gone_hours else None,
            "move_median": round(statistics.median(moves), 4) if moves else None,
            "move_p10": round(_percentile(moves, 0.10), 4) if moves else None,
            "move_p90": round(_percentile(moves, 0.90), 4) if moves else None,
            "down_pct": round(100.0 * sum(1 for m in moves if m < 0) / len(moves), 1) if moves else None,
            "up_pct": round(100.0 * sum(1 for m in moves if m > 0) / len(moves), 1) if moves else None,
        })
    return {"status": "OK", "fixtures_with_2plus_captures": len({lc["fixture_id"] for lc in multi}), "groups": out}
