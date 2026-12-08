#!/usr/bin/env python3
"""Plan de descarga para calibrar copas y torneos continentales (2026-12-08, decisión del usuario).

No hace ninguna llamada: lee la caché de API-Football y el ledger y dice qué falta para que los
partidos de copa nacional y continentales de clubes ya conocidos entren en el walk-forward
(`tools/backtest_corners_calibration.py --stratum DOMESTIC_CUP|CONTINENTAL_CLUB`): cada equipo
necesita 10 partidos previos con estadísticas y el propio partido también.

Coste estimado: un listado `fixtures?team=&season=` por equipo corto y un `fixtures?ids=` por cada
20 partidos que falten. La descarga se aprueba aparte (memoria del proyecto: cada descarga de
API-Football se aprueba por separado, aunque haya cuota).

Uso:
  PYTHONPATH=. .venv/bin/python tools/plan_cup_calibration.py
"""

from __future__ import annotations

import bisect
import json
import math
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import backtest_corners_calibration as bc  # noqa: E402
from bet_engine.context.match_dossier import competition_kind  # noqa: E402

OUT = ROOT / "audit/iteracion_2_8_copas/PLAN_DESCARGA.json"
MIN_PRIOR = 10
IDS_PER_CALL = 20
TARGET_N = 500  # mínimo de partidos de la regla LIMITADA


def main() -> int:
    fixtures = bc._cache_fixtures()
    with sqlite3.connect(bc.DEFAULT_DB) as db:
        with_stats = {r[0] for r in db.execute(
            "SELECT fixture_id FROM api_fixture_stats GROUP BY fixture_id HAVING COUNT(*) >= 2")}
    finished = [f for f in fixtures.values()
                if ((f.get("fixture") or {}).get("status") or {}).get("short") in ("FT", "AET", "PEN")]
    dates: dict[int, list[str]] = defaultdict(list)
    for f in finished:
        if f["fixture"]["id"] in with_stats:
            for side in ("home", "away"):
                dates[f["teams"][side]["id"]].append(f["fixture"]["date"])
    for v in dates.values():
        v.sort()
    cups = [f for f in finished if competition_kind(f.get("league")) in ("COPA", "CONTINENTAL")]
    ready, short_teams, no_stats = Counter(), {}, []
    for f in cups:
        kind, ko = competition_kind(f.get("league")), f["fixture"]["date"]
        short = {}
        for side in ("home", "away"):
            tid = f["teams"][side]["id"]
            have = bisect.bisect_left(dates[tid], ko)
            if have < MIN_PRIOR:
                short[tid] = (MIN_PRIOR - have, int((f.get("league") or {}).get("season") or 0),
                              f["teams"][side].get("name"))
        if not short and f["fixture"]["id"] in with_stats:
            ready[kind] += 1
            continue
        if f["fixture"]["id"] not in with_stats:
            no_stats.append(f["fixture"]["id"])
        for tid, (missing, season, name) in short.items():
            prev = short_teams.get(tid)
            if prev is None or missing > prev["faltan"]:
                short_teams[tid] = {"team_id": tid, "nombre": name, "temporada": season, "faltan": missing}
    missing_total = sum(t["faltan"] for t in short_teams.values())
    list_calls = len(short_teams)
    detail_calls = math.ceil((missing_total + len(no_stats)) / IDS_PER_CALL)
    plan = {
        "objetivo": f">= {TARGET_N} partidos por tipo (regla LIMITADA)",
        "partidos_copa_continental_en_cache": len(cups),
        "ya_elegibles": dict(ready),
        "equipos_con_historial_corto": list_calls,
        "partidos_previos_que_faltan": missing_total,
        "partidos_sin_estadisticas": len(no_stats),
        "llamadas_estimadas": {"listados_fixtures_team_season": list_calls,
                               "detalle_fixtures_ids": detail_calls, "total": list_calls + detail_calls},
        "por_tipo_tras_completar": dict(Counter(competition_kind(f.get("league")) for f in cups)),
        "equipos": sorted(short_teams.values(), key=lambda t: -t["faltan"]),
        "partidos_sin_estadisticas_ids": sorted(no_stats),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"copa/continental en caché {len(cups)} · ya elegibles {dict(ready)} · tras completar "
          f"{plan['por_tipo_tras_completar']}")
    print(f"llamadas estimadas: {list_calls} listados + {detail_calls} detalle = {list_calls + detail_calls} "
          f"-> {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
