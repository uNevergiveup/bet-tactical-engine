"""Ledger SQLite: una fila por selección analizada (no solo las apostadas) para medir al
modelo contra el mercado (Brier pareado, CLV, ROI). Solo biblioteca estándar.

Todas las funciones reciben `db_path` explícito; solo `default_db_path()` conoce la ruta
por defecto y nadie la usa sin que el llamador la pida.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.1-ledger"

_COLUMNS = (
    "fixture_id", "selection_id", "bwin_event_id", "league_id", "kickoff_utc", "market_family",
    "canonical_key", "market_header_literal", "selection_literal", "odd_open", "odd_open_utc",
    "odd_last", "odd_last_utc", "p_model_raw", "p_model_eff", "p_market_fair_open",
    "p_market_fair_last", "p_shadow_local_bias", "ev_model", "evaluation_lane", "bet_authorized", "stake_pct",
    "llm_decision", "llm_stake_pct", "llm_ratifies", "source_cierre_sha256", "result",
    "settlement_status", "settled_utc",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    selection_id TEXT NOT NULL,
    bwin_event_id TEXT,
    league_id INTEGER,
    kickoff_utc TEXT,
    market_family TEXT,
    canonical_key TEXT,
    market_header_literal TEXT,
    selection_literal TEXT,
    odd_open REAL,
    odd_open_utc TEXT,
    odd_last REAL,
    odd_last_utc TEXT,
    p_model_raw REAL,
    p_model_eff REAL,
    p_market_fair_open REAL,
    p_market_fair_last REAL,
    p_shadow_local_bias REAL,
    ev_model REAL,
    evaluation_lane TEXT,
    bet_authorized INTEGER,
    stake_pct REAL,
    llm_decision TEXT,
    llm_stake_pct REAL,
    llm_ratifies INTEGER,
    source_cierre_sha256 TEXT,
    result INTEGER,
    settlement_status TEXT,
    settled_utc TEXT,
    UNIQUE(fixture_id, selection_id)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

# Columnas que una actualización sí puede tocar (nunca odd_open*, p_market_fair_open).
_UPDATE_COLUMNS = (
    "odd_last", "odd_last_utc", "p_market_fair_last", "p_shadow_local_bias", "p_model_raw", "p_model_eff", "ev_model",
    "evaluation_lane", "bet_authorized", "stake_pct", "source_cierre_sha256",
)


def default_db_path() -> Path:
    """Ruta por defecto `<raíz del repo>/outputs/ledger/ledger.sqlite` (solo la CLI la usa)."""
    return Path(__file__).resolve().parents[2] / "outputs" / "ledger" / "ledger.sqlite"


def _connect(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path | str) -> None:
    """Crea carpeta padre, tablas y `meta`; idempotente."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(_connect(path)) as conn:
        conn.executescript(_SCHEMA)
        # Migración 1.0 -> 1.1: columna de probabilidad en sombra (corrección de sesgo local).
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(observations)")}
        if "p_shadow_local_bias" not in cols:
            conn.execute("ALTER TABLE observations ADD COLUMN p_shadow_local_bias REAL")
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
        conn.commit()


def upsert_observation(db_path: Path | str, row: dict[str, Any]) -> str:
    """Inserta o actualiza; devuelve "inserted" o "updated". Al actualizar conserva la
    cuota y la probabilidad justa de apertura."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        existing = conn.execute(
            "SELECT id FROM observations WHERE fixture_id = ? AND selection_id = ?",
            (row["fixture_id"], row["selection_id"]),
        ).fetchone()
        if existing is None:
            values = {c: row.get(c) for c in _COLUMNS}
            values["odd_last"] = values["odd_open"]
            values["odd_last_utc"] = values["odd_open_utc"]
            cols = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            conn.execute(f"INSERT INTO observations ({cols}) VALUES ({marks})", tuple(values.values()))
            status = "inserted"
        else:
            sets = ", ".join(f"{c} = ?" for c in _UPDATE_COLUMNS)
            conn.execute(
                f"UPDATE observations SET {sets} WHERE fixture_id = ? AND selection_id = ?",
                tuple(row.get(c) for c in _UPDATE_COLUMNS) + (row["fixture_id"], row["selection_id"]),
            )
            status = "updated"
        conn.commit()
    return status


def set_result(
    db_path: Path | str,
    fixture_id: int,
    selection_id: str,
    *,
    result: int | None,
    settlement_status: str,
    settled_utc: str,
    llm_decision: str | None = None,
    llm_stake_pct: float | None = None,
    llm_ratifies: bool | int | None = None,
) -> bool:
    """Registra el resultado (1 gana, 0 pierde, None void/no soportada). Devuelve False si
    la fila no existe. Los campos `llm_*` solo se escriben si se pasan."""
    init_db(db_path)
    sets = ["result = ?", "settlement_status = ?", "settled_utc = ?"]
    params: list[Any] = [result, settlement_status, settled_utc]
    if llm_decision is not None:
        sets += ["llm_decision = ?", "llm_stake_pct = ?", "llm_ratifies = ?"]
        params += [llm_decision, llm_stake_pct, None if llm_ratifies is None else int(bool(llm_ratifies))]
    params += [fixture_id, selection_id]
    with closing(_connect(db_path)) as conn:
        cur = conn.execute(
            f"UPDATE observations SET {', '.join(sets)} WHERE fixture_id = ? AND selection_id = ?", params
        )
        conn.commit()
        return cur.rowcount > 0


def fetch_rows(db_path: Path | str, where_sql: str = "", params: tuple = ()) -> list[dict[str, Any]]:
    """Lectura. `where_sql` lo construye el código propio (nunca texto externo)."""
    init_db(db_path)
    query = "SELECT * FROM observations" + (f" WHERE {where_sql}" if where_sql else "") + " ORDER BY id"
    with closing(_connect(db_path)) as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]
