#!/usr/bin/env python3
"""Descarga estadísticas por mitad de API-Football (P8 fase 3) con presupuesto duro.

Una llamada `fixtures/statistics?fixture=<id>&half=true` por partido; se guarda en la caché
compartida y en `api_fixture_stats_half` del ledger. Sin `--confirm-external` no sale nada a la
red; `--dry-run` solo lista lo que pediría.

Modos (se pueden combinar; se piden en este orden hasta agotar `--max-calls`):

- `--ledger`: partidos del ledger con mercados de córners/tarjetas por mitad, ya jugados (≥ 3 h
  tras el inicio) y sin datos por mitad. Sirve para liquidar.
- `--league-season LIGA:TEMPORADA` (repetible, 2026-12-07): temporada completa de una liga, para el
  corpus del backtest de córners (`tools/backtest_corners_calibration.py`). Una llamada `fixtures`
  por liga y temporada (si no está en caché) y luego una por partido terminado sin datos por mitad,
  liga a liga en el orden dado: es mejor completar una temporada que dejar varias a medias.
- `--fixture-id ID` (repetible) o `--pending`: historial de los dos equipos de esos partidos
  (los ≥ pendientes del ledger con `--pending`): sus últimos 10 partidos terminados en la caché de
  API-Football antes del inicio, sin datos por mitad. Sirve para el reparto por equipo del modelo.

  PYTHONPATH=. .venv/bin/python tools/fetch_half_stats.py --ledger --pending --dry-run
  PYTHONPATH=. .venv/bin/python tools/fetch_half_stats.py --ledger --pending --max-calls 60 --confirm-external
  PYTHONPATH=. .venv/bin/python tools/fetch_half_stats.py --league-season 71:2026 --league-season 72:2026 \
      --max-calls 1000 --confirm-external
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bet_engine.ledger import half_stats, store  # noqa: E402
from bet_engine.markets.half_stats_markets import FAMILIES as HALF_FAMILIES  # noqa: E402

HISTORY = 10
_FINISHED = ("FT", "AET", "PEN")


def _parse(ts: str) -> datetime | None:
    try:
        out = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return out if out.tzinfo else out.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def ledger_targets(db: Path, now: datetime) -> tuple[list[int], list[int]]:
    """(jugados sin datos por mitad, pendientes) entre los partidos con mercados de mitad."""
    fams = sorted(HALF_FAMILIES)
    with closing(sqlite3.connect(str(db))) as conn:
        rows = conn.execute(
            f"SELECT fixture_id, MIN(kickoff_utc) FROM observations WHERE market_family IN "
            f"({', '.join('?' for _ in fams)}) OR market_header_literal LIKE '%Parte con más córners%' "
            f"GROUP BY fixture_id", fams).fetchall()
    have = half_stats.have_fixtures(db)
    played, pending = [], []
    for fid, ko in rows:
        start = _parse(ko)
        if start is None:
            continue
        if start + timedelta(hours=3) <= now:
            if fid not in have:
                played.append(int(fid))
        elif start > now:
            pending.append(int(fid))
    return sorted(played), sorted(pending)


def cache_fixtures(outputs: Path) -> dict[int, dict]:
    """{fixture_id: {date, status, home, away}} de las respuestas `fixtures` de la caché."""
    out: dict[int, dict] = {}
    for path in (outputs / ".api_football_history_cache" / "fixtures").glob("*.json"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for fx in doc.get("response") or []:
            if not isinstance(fx, dict):
                continue
            f = fx.get("fixture") or {}
            teams = fx.get("teams") or {}
            if not isinstance(f.get("id"), int):
                continue
            out[f["id"]] = {"date": f.get("date"), "status": (f.get("status") or {}).get("short"),
                            "home": (teams.get("home") or {}).get("id"), "away": (teams.get("away") or {}).get("id")}
    return out


def history_targets(targets: list[int], fixtures: dict[int, dict], have: set[int]) -> dict[int, list[int]]:
    """{fixture objetivo: [partidos del historial de sus dos equipos sin datos por mitad]}."""
    plan = {}
    for fid in targets:
        info = fixtures.get(fid)
        start = _parse(info["date"]) if info else None
        if not info or start is None:
            plan[fid] = []
            continue
        wanted: list[int] = []
        for team in (info["home"], info["away"]):
            past = sorted(((k, _parse(v["date"])) for k, v in fixtures.items()
                           if team in (v["home"], v["away"]) and v["status"] in _FINISHED
                           and _parse(v["date"]) and _parse(v["date"]) < start),
                          key=lambda x: x[1], reverse=True)[:HISTORY]
            wanted.extend(k for k, _ in past if k not in have)
        plan[fid] = list(dict.fromkeys(wanted))
    return plan


def parse_league_season(value: str) -> tuple[int, int]:
    try:
        league, season = (int(x) for x in str(value).split(":"))
    except ValueError as exc:
        raise SystemExit(f"--league-season espera LIGA:TEMPORADA, no {value!r}") from exc
    return league, season


def league_season_targets(client, seasons: list[tuple[int, int]], have: set[int]) -> dict:
    """{"por_liga": {"liga:temporada": [partidos terminados sin datos por mitad, por fecha]}, "sin_lista": [...]}.
    Pide (o lee de la caché) `fixtures?league=&season=`; con un cliente sin red, solo la caché."""
    out, missing = {}, []
    for league, season in seasons:
        key = f"{league}:{season}"
        try:
            result = client.get("fixtures", league=league, season=season)
        except Exception:  # noqa: BLE001 - sin caché en modo offline o presupuesto agotado
            missing.append(key)
            continue
        rows = [fx for fx in result.response or [] if isinstance(fx, dict)
                and ((fx.get("fixture") or {}).get("status") or {}).get("short") in _FINISHED]
        rows.sort(key=lambda fx: str(fx["fixture"].get("date")))
        out[key] = [int(fx["fixture"]["id"]) for fx in rows if int(fx["fixture"]["id"]) not in have]
    return {"por_liga": out, "sin_lista": missing}


def _confirm_env(argv) -> None:
    import hashlib
    import os

    os.environ["PREMATCH_EXTERNAL_CONFIRMATION"] = hashlib.sha256(
        json.dumps({"explicit_cli": sys.argv[1:] if argv is None else argv}).encode()).hexdigest()


def _client(outputs: Path, *, offline: bool, max_calls: int):
    from config.constants import FOOTBALL_BASE_URL, REQUEST_TIMEOUT
    from prematch_phase1 import Phase1ApiClient

    return Phase1ApiClient(outputs / ".api_football_history_cache", offline=offline, max_new_calls=max_calls,
                           base_url=FOOTBALL_BASE_URL, timeout=REQUEST_TIMEOUT)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--ledger", action="store_true", help="partidos jugados del ledger con mercados de mitad")
    parser.add_argument("--pending", action="store_true", help="historial de los partidos pendientes del ledger")
    parser.add_argument("--fixture-id", type=int, action="append", default=[], help="historial de este partido")
    parser.add_argument("--league-season", action="append", default=[], metavar="LIGA:TEMPORADA",
                        help="temporada completa de una liga (corpus de córners)")
    parser.add_argument("--max-calls", type=int, default=0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--confirm-external", action="store_true")
    args = parser.parse_args(argv)
    outputs = ROOT / "outputs"
    db = args.db or store.default_db_path(ROOT)
    half_stats.ensure_table(db)
    ingested = half_stats.ingest_cache(outputs, db)
    now = datetime.now(timezone.utc)
    played, pending = ledger_targets(db, now)
    have = half_stats.have_fixtures(db)
    queue: list[int] = list(played) if args.ledger else []
    targets = list(args.fixture_id) + (pending if args.pending else [])
    plan = history_targets(targets, cache_fixtures(outputs), have) if targets else {}
    for ids in plan.values():
        queue.extend(i for i in ids if i not in queue)
    seasons = [parse_league_season(v) for v in args.league_season]
    if seasons:
        # Sin --confirm-external o en --dry-run solo se mira la caché (las listas no pedidas no cuentan).
        offline = args.dry_run or not args.confirm_external or args.max_calls < 1
        if not offline:
            _confirm_env(argv)
        lister = _client(outputs, offline=offline, max_calls=max(args.max_calls, 0))
        season_plan = league_season_targets(lister, seasons, have)
        for ids in season_plan["por_liga"].values():
            queue.extend(i for i in ids if i not in queue)
        list_calls = lister.new_calls
    else:
        season_plan, list_calls = None, 0
    report = {"cache_cargada": ingested, "jugados_sin_mitades": len(played) if args.ledger else None,
              "historial_por_partido": {str(k): len(v) for k, v in plan.items()},
              "llamadas_previstas": len(queue),
              **({"temporadas": {k: len(v) for k, v in season_plan["por_liga"].items()},
                  "temporadas_sin_lista": season_plan["sin_lista"], "llamadas_listas": list_calls}
                 if season_plan else {})}
    if args.dry_run or not queue:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if not args.confirm_external:
        print(json.dumps({**report, "error": "falta --confirm-external"}, ensure_ascii=False, indent=2))
        return 2
    if args.max_calls < 1:
        print(json.dumps({**report, "error": "falta --max-calls > 0"}, ensure_ascii=False, indent=2))
        return 2
    _confirm_env(argv)
    remaining = args.max_calls - list_calls
    if remaining < 1:
        print(json.dumps({**report, "error": "presupuesto agotado en las listas de temporada"}, ensure_ascii=False, indent=2))
        return 0
    client = _client(outputs, offline=False, max_calls=remaining)
    result = half_stats.fetch_half_stats(client, queue, db)
    result["llamadas_nuevas"] = result.get("llamadas_nuevas", 0) + list_calls
    print(json.dumps({**report, **{k: (len(v) if isinstance(v, list) and k != "errores" else v)
                                   for k, v in result.items()}}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
