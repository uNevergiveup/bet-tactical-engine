"""Historial de jugador con los partidos de liga (2026-12-09, post-mortem Betis–Como).

La preselección de un partido de Champions trae `statistical_observations` de todas las
competiciones (La Liga, Serie A, copa), pero solo descargaba el detalle con jugadores
(`fixtures?ids=`) de los partidos de la misma competición. Ampliar la muestra del prop a la
temporada oficial no tenía con qué ampliar: Assane Diao llegó con 109 minutos y Aitor Ruibal
con 43.

Aquí se completan los partidos terminados de las observaciones que no tienen detalle con
jugadores: los `PER_SIDE` más recientes de cada equipo, en tandas de 20 ids por llamada. Cada
partido se guarda en un almacén propio, inmutable (un partido terminado no cambia), para que el
refresh lo lea sin red aunque la caché de `fixtures` (TTL 1 h) haya caducado.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

from prematch_cache_record import historical_available, temporal_stamp

PER_SIDE = 10
BATCH = 20
STORE_DIR = Path("outputs") / ".api_football_history_cache" / "player_fixtures"


def store_dir(root: Path) -> Path:
    return Path(root) / STORE_DIR


def missing_fixture_ids(match: dict[str, Any], records: dict[int, list], cutoff: datetime,
                        per_side: int = PER_SIDE) -> list[int]:
    """Partidos terminados de las observaciones de cada lado, de la temporada y antes del corte, que
    no tienen detalle con jugadores; los `per_side` más recientes por equipo."""
    from bet_engine.context.hour_batch_players import _is_friendly

    out: list[int] = []
    for side, rows in (match.get("statistical_observations") or {}).items():
        if side not in ("home", "away"):
            continue
        chosen = 0
        for row in sorted(rows or [], key=lambda r: str(r.get("kickoff_utc") or ""), reverse=True):
            fid = row.get("fixture_id")
            kickoff = temporal_stamp(row.get("kickoff_utc"))
            if (not isinstance(fid, int) or fid == match.get("fixture_id") or row.get("status") != "FT"
                    or kickoff is None or kickoff >= cutoff or row.get("season") != match.get("season")
                    or _is_friendly(row)):
                continue
            if chosen >= per_side:
                break
            chosen += 1
            if fid not in records and fid not in out:
                out.append(fid)
    return out


CACHE_INDEX = "fixture_players_index.json"


def _cache_signature(folder: Path) -> list[Any]:
    files = list(folder.glob("*.json")) if folder.is_dir() else []
    return [len(files), max((f.stat().st_mtime for f in files), default=0.0)]


def cache_index(root: Path) -> dict[str, str]:
    """{fixture_id: ruta} de los partidos terminados con jugadores que ya están en la caché compartida de
    `fixtures` (otras ejecuciones, el backtest de props). Se guarda junto a la caché y se rehace cuando
    cambia el número o la fecha de sus ficheros."""
    cache_root = Path(root) / "outputs" / ".api_football_history_cache"
    folder = cache_root / "fixtures"
    path = cache_root / CACHE_INDEX
    signature = _cache_signature(folder)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc.get("signature") == signature:
            return doc.get("fixtures") or {}
    except (OSError, ValueError):
        pass
    index: dict[str, str] = {}
    for file in folder.glob("*.json") if folder.is_dir() else []:
        try:
            payload = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for raw in payload.get("response") or []:
            if not isinstance(raw, dict):
                continue
            fixture = raw.get("fixture") or {}
            if raw.get("players") and (fixture.get("status") or {}).get("short") == "FT" and fixture.get("id"):
                index[str(fixture["id"])] = str(file)
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"signature": signature, "fixtures": index}), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
    return index


def _from_cache(path: str, fid: int) -> tuple[bytes, dict[str, Any]] | None:
    try:
        data = Path(path).read_bytes()
        payload = json.loads(data)
    except (OSError, ValueError):
        return None
    for raw in payload.get("response") or []:
        if isinstance(raw, dict) and ((raw.get("fixture") or {}).get("id")) == fid:
            return data, {"raw": raw, "fetched_at_utc": payload.get("fetched_at_utc") or payload.get("retrieved_at_utc")}
    return None


def load_stored(root: Path, fixture_ids: list[int], cutoff: datetime, *, use_cache: bool = True) -> dict[int, list]:
    """{fixture_id: [(adquirido, raw, fuente)]} del almacén (o, si no está, de la caché compartida de
    `fixtures`), con el mismo formato que `hour_batch_players.load_player_history`."""
    out: dict[int, list] = {}
    folder = store_dir(root)
    index = None
    for fid in fixture_ids:
        path = folder / f"{fid}.json"
        try:
            data = path.read_bytes()
            doc = json.loads(data)
        except (OSError, ValueError):
            if not use_cache:
                continue
            index = cache_index(root) if index is None else index
            hit = _from_cache(index[str(fid)], fid) if str(fid) in index else None
            if hit is None:
                continue
            data, doc = hit
            path = Path(index[str(fid)])
        raw = doc.get("raw") or {}
        acquired = temporal_stamp(doc.get("fetched_at_utc"))
        if (acquired is None or acquired > cutoff or not raw.get("players")
                or ((raw.get("fixture") or {}).get("status") or {}).get("short") != "FT"
                or not historical_available(raw, acquired)):
            continue
        source = {"path": str(path), "sha256": sha256(data).hexdigest(), "retrieved_at_utc": acquired.isoformat(),
                  "kind": "PLAYER_FIXTURE_STORE"}
        out[fid] = [(acquired, raw, source)]
    return out


def fetch_and_store(client: Any, root: Path, fixture_ids: list[int]) -> dict[str, Any]:
    """Descarga `fixtures?ids=` en tandas de 20 y guarda cada partido terminado con jugadores."""
    folder = store_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    report = {"requested": len(fixture_ids), "stored": 0, "calls": 0, "errors": []}
    ids = sorted(set(fixture_ids))
    for start in range(0, len(ids), BATCH):
        batch = ids[start:start + BATCH]
        try:
            result = client.get("fixtures", ids="-".join(str(i) for i in batch))
        except Exception as exc:  # noqa: BLE001 - sin red o sin presupuesto: se sigue con lo que haya
            report["errors"].append(str(exc)[:200])
            break
        report["calls"] += 1
        fetched = getattr(result, "fetched_at_utc", None) or datetime.now(timezone.utc).isoformat()
        for raw in getattr(result, "response", None) or []:
            fixture = (raw or {}).get("fixture") or {}
            if not raw.get("players") or (fixture.get("status") or {}).get("short") != "FT":
                continue
            path = folder / f"{fixture.get('id')}.json"
            if path.exists():
                continue
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"schema": "player-fixture-store-v1", "fixture_id": fixture.get("id"),
                                       "fetched_at_utc": fetched, "source": "API-Football v3 fixtures?ids",
                                       "raw": raw}, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
            report["stored"] += 1
    return report


def extend_history(root: Path, match: dict[str, Any], history: dict[int, list], cutoff: datetime, *,
                   client: Any = None, per_side: int = PER_SIDE) -> tuple[dict[int, list], dict[str, Any]]:
    """Historial ampliado con los partidos de liga del almacén y, con `client`, descarga lo que falte.
    Nunca lanza: si algo falla devuelve el historial de entrada con el motivo en el informe."""
    report: dict[str, Any] = {"missing_before": 0, "from_store": 0, "fetched": None}
    try:
        missing = missing_fixture_ids(match, history, cutoff, per_side)
        report["missing_before"] = len(missing)
        stored = load_stored(root, missing, cutoff)
        still = [fid for fid in missing if fid not in stored]
        if still and client is not None:
            report["fetched"] = fetch_and_store(client, root, still)
            stored.update(load_stored(root, still, cutoff))
        report["from_store"] = len(stored)
        report["still_missing"] = len([fid for fid in missing if fid not in stored])
        merged = dict(history)
        merged.update(stored)
        return merged, report
    except Exception as exc:  # noqa: BLE001 - informativo
        report["error"] = str(exc)[:200]
        return history, report
