"""Estadísticas por mitad de API-Football en el ledger (P8 fase 3, 2026-12-06).

`fixtures/statistics?fixture=<id>&half=true` devuelve, además de `statistics` (partido), los
bloques `statistics_1h` y `statistics_2h` por equipo (comprobado el 2026-12-06 con el fixture
1557499, Brentford–Manchester City). Una llamada por partido.

Este módulo:
- crea y rellena la tabla `api_fixture_stats_half` (una fila por partido, equipo y mitad);
- marca `corners_ok` / `cards_ok = 0` si 1.ª + 2.ª no cuadran con el partido (entonces esa
  estadística no se usa ni para liquidar ni para modelar). En tarjetas se admite la diferencia de
  la segunda amarilla de una expulsión: en las mitades cuenta como amarilla y en el partido no;
  la liquidación ya trata ese caso como intervalo (P7);
- planifica y hace las descargas con `Phase1ApiClient` (caché compartida, presupuesto duro y
  `--confirm-external`).

Sin red salvo en `fetch_half_stats`.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

TABLE_SQL = """
CREATE TABLE IF NOT EXISTS api_fixture_stats_half (
    fixture_id INTEGER NOT NULL,
    team_id INTEGER NOT NULL,
    half INTEGER NOT NULL,
    corner_kicks INTEGER,
    yellow_cards INTEGER,
    red_cards INTEGER,
    fouls INTEGER,
    total_shots INTEGER,
    shots_on_goal INTEGER,
    expected_goals REAL,
    corners_ok INTEGER NOT NULL,
    cards_ok INTEGER NOT NULL,
    source TEXT,
    fetched_at_utc TEXT,
    PRIMARY KEY (fixture_id, team_id, half)
);
CREATE INDEX IF NOT EXISTS idx_half_stats_team ON api_fixture_stats_half(team_id, fixture_id);
"""
CACHE_DIR = Path(".api_football_history_cache") / "fixtures_statistics"
_FIELDS = {"corner_kicks": "Corner Kicks", "yellow_cards": "Yellow Cards", "red_cards": "Red Cards",
           "fouls": "Fouls", "total_shots": "Total Shots", "shots_on_goal": "Shots on Goal",
           "expected_goals": "expected_goals"}


def ensure_table(db_path: Path | str) -> None:
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.executescript(TABLE_SQL)
        conn.commit()


def _value(stats: list[dict] | None, name: str) -> float | None:
    """Valor de una estadística; con el bloque presente, API-Football pone null por 0."""
    if not stats:
        return None
    for item in stats:
        if item.get("type") == name:
            raw = item.get("value")
            if raw is None:
                return 0
            try:
                return float(str(raw).rstrip("%"))
            except ValueError:
                return None
    return None


def extract_half_rows(fixture_id: int, response: list[Any], *, source: str = "",
                      fetched_at_utc: str = "") -> list[dict[str, Any]]:
    """Filas por equipo y mitad de una respuesta `fixtures/statistics?half=true` ([] si no trae mitades)."""
    rows = []
    for block in response or []:
        if not isinstance(block, dict):
            continue
        tid = (block.get("team") or {}).get("id")
        h1, h2, ft = block.get("statistics_1h"), block.get("statistics_2h"), block.get("statistics")
        if not isinstance(tid, int) or not h1 or not h2:
            continue
        c1, c2, cft = (_value(x, "Corner Kicks") for x in (h1, h2, ft))
        corners_ok = c1 is not None and c2 is not None and (cft is None or c1 + c2 == cft)
        y1, y2, yft = (_value(x, "Yellow Cards") for x in (h1, h2, ft))
        r1, r2, rft = (_value(x, "Red Cards") for x in (h1, h2, ft))
        cards_ok = None not in (y1, y2, r1, r2) and (
            yft is None or rft is None
            or (r1 + r2 == rft and 0 <= (y1 + y2) - yft <= rft))
        for half, stats in ((1, h1), (2, h2)):
            row = {"fixture_id": int(fixture_id), "team_id": tid, "half": half,
                   "corners_ok": int(corners_ok), "cards_ok": int(bool(cards_ok)), "source": source, "fetched_at_utc": fetched_at_utc}
            for field, name in _FIELDS.items():
                v = _value(stats, name)
                row[field] = v if field == "expected_goals" or v is None else int(v)
            rows.append(row)
    return rows if len(rows) == 4 else []


def upsert_rows(db_path: Path | str, rows: Iterable[dict[str, Any]]) -> int:
    rows = list(rows)
    if not rows:
        return 0
    ensure_table(db_path)
    cols = list(rows[0])
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.executemany(
            f"INSERT OR REPLACE INTO api_fixture_stats_half ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
            [tuple(r[c] for c in cols) for r in rows])
        conn.commit()
    return len(rows)


def ingest_cache(outputs_root: Path | str, db_path: Path | str) -> dict[str, int]:
    """Carga en la tabla todas las respuestas `half=true` ya guardadas en la caché (sin red)."""
    folder = Path(outputs_root) / CACHE_DIR
    files = rows = 0
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        params = doc.get("parameters") or {}
        if str(params.get("half")).lower() != "true" or not str(params.get("fixture") or "").isdigit():
            continue
        found = extract_half_rows(int(params["fixture"]), doc.get("response") or [], source=path.name,
                                  fetched_at_utc=str(doc.get("fetched_at_utc") or ""))
        files += 1
        rows += upsert_rows(db_path, found)
    return {"archivos": files, "filas": rows}


def have_fixtures(db_path: Path | str) -> set[int]:
    if not Path(db_path).is_file():
        return set()
    ensure_table(db_path)
    with closing(sqlite3.connect(str(db_path))) as conn:
        return {r[0] for r in conn.execute("SELECT DISTINCT fixture_id FROM api_fixture_stats_half")}


def half_rows(db_path: Path | str | None, fixture_ids: Iterable[int]) -> dict[int, dict[int, dict[int, dict]]]:
    """{fixture_id: {team_id: {1: fila, 2: fila}}}. Quien lo use mira `corners_ok` / `cards_ok`."""
    ids = sorted({int(f) for f in fixture_ids})
    if db_path is None or not ids or not Path(db_path).is_file():
        return {}
    ensure_table(db_path)
    out: dict[int, dict[int, dict[int, dict]]] = {}
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.row_factory = sqlite3.Row
        for chunk in range(0, len(ids), 500):
            part = ids[chunk:chunk + 500]
            for r in conn.execute(f"SELECT * FROM api_fixture_stats_half WHERE fixture_id IN "
                                  f"({', '.join('?' for _ in part)})", part):
                out.setdefault(r["fixture_id"], {}).setdefault(r["team_id"], {})[r["half"]] = dict(r)
    return {f: t for f, t in out.items() if len(t) == 2 and all(len(h) == 2 for h in t.values())}


def has_data(teams: dict[int, dict[int, dict]]) -> bool:
    """False si las cuatro filas del partido son todo ceros: API-Football mandó el bloque vacío (2026-12-23)."""
    return any(r.get(f) for halves in teams.values() for r in halves.values() for f in _FIELDS)


def fetch_half_stats(client: Any, fixture_ids: Iterable[int], db_path: Path | str) -> dict[str, Any]:
    """Pide `fixtures/statistics?half=true` para cada fixture (respeta el presupuesto del cliente)."""
    done, empty, errors = [], [], []
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    for fid in fixture_ids:
        if client.new_calls >= client.max_new_calls:
            break
        try:
            result = client.get("fixtures/statistics", fixture=int(fid), half="true")
        except Exception as exc:  # noqa: BLE001 - se informa y se sigue con el resto
            errors.append({"fixture_id": fid, "error": str(exc)[:200]})
            continue
        rows = extract_half_rows(int(fid), result.response or [], source=str(result.cache_path or ""),
                                 fetched_at_utc=str(result.fetched_at_utc or now))
        (done if rows else empty).append(int(fid))
        upsert_rows(db_path, rows)
    return {"con_mitades": done, "sin_mitades": empty, "errores": errors, "llamadas_nuevas": client.new_calls}
