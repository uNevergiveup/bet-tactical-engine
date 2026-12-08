#!/usr/bin/env python3
"""Descarga el historial que falta para calibrar copas y torneos continentales (2026-12-08,
aprobado por el usuario: ~954 llamadas).

Parte de `audit/iteracion_2_8_copas/PLAN_DESCARGA.json` (`tools/plan_cup_calibration.py`):

1. Un `fixtures?team=&season=` por equipo con historial corto (o la caché si ya está).
2. Para cada partido de copa/continental del equipo en la caché, los 10 partidos terminados más
   recientes antes de su inicio; los que no tienen estadísticas en el ledger se piden con
   `fixtures?ids=` en lotes de 20 (traen eventos, alineaciones, estadísticas y jugadores).
3. Los partidos de copa sin estadísticas propias van en los mismos lotes.
4. Al final indexa la caché en el ledger (`api_fixture_stats`) para el walk-forward.

Tope duro con `--max-calls`; sin `--confirm-external` no sale nada a la red (`--dry-run` cuenta).

  PYTHONPATH=. .venv/bin/python tools/fetch_cup_calibration.py --dry-run
  PYTHONPATH=. .venv/bin/python tools/fetch_cup_calibration.py --max-calls 1000 --confirm-external
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from fetch_half_stats import _client, _confirm_env  # noqa: E402

import backtest_corners_calibration as bc  # noqa: E402
from bet_engine.context.match_dossier import competition_kind  # noqa: E402

PLAN = ROOT / "audit/iteracion_2_8_copas/PLAN_DESCARGA.json"
REPORT = ROOT / "audit/iteracion_2_8_copas/DESCARGA.json"
FINISHED = ("FT", "AET", "PEN")
HISTORY = 10
BATCH = 20


def _with_stats() -> set[int]:
    with sqlite3.connect(bc.DEFAULT_DB) as db:
        return {r[0] for r in db.execute(
            "SELECT fixture_id FROM api_fixture_stats GROUP BY fixture_id HAVING COUNT(*) >= 2")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--max-calls", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--confirm-external", action="store_true")
    args = ap.parse_args(argv)
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    outputs = ROOT / "outputs"
    online = args.confirm_external and not args.dry_run and args.max_calls > 0
    if online:
        _confirm_env(argv)
    client = _client(outputs, offline=not online, max_calls=max(args.max_calls, 0))

    cache = bc._cache_fixtures()
    cup_dates: dict[int, list[str]] = defaultdict(list)
    for fx in cache.values():
        if competition_kind(fx.get("league")) in ("COPA", "CONTINENTAL"):
            for side in ("home", "away"):
                cup_dates[fx["teams"][side]["id"]].append(fx["fixture"]["date"])

    have = _with_stats()
    wanted: list[int] = list(plan.get("partidos_sin_estadisticas_ids") or [])
    lists_missing, list_calls = [], 0
    for team in plan["equipos"]:
        tid, season = team["team_id"], team["temporada"]
        before = client.new_calls
        try:
            res = client.get("fixtures", team=tid, season=season)
        except Exception as exc:  # noqa: BLE001 - sin caché offline o presupuesto agotado
            lists_missing.append({"team_id": tid, "season": season, "error": str(exc)[:120]})
            continue
        list_calls += client.new_calls - before
        rows = [r for r in res.response or [] if ((r.get("fixture") or {}).get("status") or {}).get("short") in FINISHED]
        rows.sort(key=lambda r: r["fixture"]["date"], reverse=True)
        for ko in cup_dates.get(tid, []):
            prior = [r["fixture"]["id"] for r in rows if r["fixture"]["date"] < ko][:HISTORY]
            wanted.extend(fid for fid in prior if fid not in have)
    queue = [fid for fid in dict.fromkeys(wanted) if fid not in have]
    batches = [queue[i:i + BATCH] for i in range(0, len(queue), BATCH)]
    report = {"equipos": len(plan["equipos"]), "listados_nuevos": list_calls,
              "listados_sin_datos": len(lists_missing), "partidos_a_pedir": len(queue),
              "lotes_detalle": len(batches)}
    if not online:
        report["nota"] = "sin red: listados solo de caché; los que faltan se piden con --confirm-external"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    done, failed = 0, []
    for batch in batches:
        if client.new_calls >= args.max_calls:
            failed.append({"motivo": "PRESUPUESTO_AGOTADO", "pendientes": sum(len(b) for b in batches[done:])})
            break
        try:
            client.get("fixtures", ids="-".join(map(str, batch)))
            done += 1
        except Exception as exc:  # noqa: BLE001
            failed.append({"ids": batch, "error": str(exc)[:160]})
            done += 1
    from bet_engine.ledger.cache_sync import ingest_api_caches

    ingest = ingest_api_caches(outputs, bc.DEFAULT_DB)
    report.update({"lotes_pedidos": done, "llamadas_nuevas_total": client.new_calls, "fallos": failed[:20],
                   "n_fallos": len(failed), "listados_fallidos": lists_missing[:20],
                   "ledger": {k: ingest.get(k) for k in ("fixture_stats_upserted", "player_stats_upserted",
                                                         "cache_upserted")}})
    REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
