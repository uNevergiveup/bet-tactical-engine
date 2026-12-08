#!/usr/bin/env python3
"""Reclasifica en el ledger los mercados derivados de goles que se guardaron sin mapear (P8 fases 1 y 2).

Antes de P8, encabezados como "Parte con más goles", "Margen de victoria" o "Doble oportunidad y
goles totales" se guardaban como UNMAPPED_COMMERCIAL_MARKET o COMBO_OR_HTFT, sin clave. Este
comando les pone la familia y la clave `gd_*` de `bet_engine/markets/goal_derived.py` (o `md_*` de
`minute_derived.py`: minutos y desarrollo, fase 2; o `hs_*` de `half_stats_markets.py`: córners por
mitad y "equipo con más córners/tarjetas", fase 3) a partir del
literal (encabezado + selección) y de los nombres Bwin del partido. Las filas que quedaron
NOT_SUPPORTED vuelven a pendientes para que `tools/ledger_cli.py settle-paper` las liquide.

No toca la cuota, la p del modelo (las filas antiguas no la tienen: solo los lotes nuevos sirven
para medir contra Bwin) ni filas ya liquidadas con resultado. Aplica también a `llm_pivots`.

  PYTHONPATH=. .venv/bin/python tools/reclassify_goal_derived.py [--db ...] [--dry-run]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bet_engine.ledger import store  # noqa: E402
from bet_engine.ledger.match_facts import bwin_team_names  # noqa: E402
from bet_engine.markets import goal_derived, half_stats_markets, minute_derived  # noqa: E402
from bet_engine.orchestration.shadow_pipeline import _match_team_key  # noqa: E402

OLD_FAMILIES = ("UNMAPPED_COMMERCIAL_MARKET", "COMBO_OR_HTFT")


def _side_of_factory(names: dict[str, str]):
    keys = {side: {names[side]} for side in ("home", "away") if names.get(side)}

    def side_of(text: str) -> str | None:
        home = bool(keys.get("home")) and _match_team_key(text, keys["home"])
        away = bool(keys.get("away")) and _match_team_key(text, keys["away"])
        return "home" if home and not away else "away" if away and not home else None

    return side_of


MOST_FAMILIES = ("CORNERS_MOST", "CORNERS_MOST_H1", "CORNERS_MOST_H2", "CARDS_MOST")


def _classify(header, selection, side_of):
    return (goal_derived.classify(header, selection, side_of) or minute_derived.classify(header, selection, side_of)
            or half_stats_markets.classify(header, selection, side_of))


def _classify_row(row, side_of):
    """Familias antiguas sin mapear, o "más córners/tarjetas" con familia pero sin clave (fase 3)."""
    if row["market_family"] in MOST_FAMILIES:
        key = half_stats_markets.most_key(row["market_family"], row["selection_literal"], side_of)
        return (row["market_family"], key) if key else None
    return _classify(row["market_header_literal"], row["selection_literal"], side_of)


def reclassify(db_path: Path | str, *, dry_run: bool = False) -> dict[str, object]:
    marks = ", ".join("?" for _ in OLD_FAMILIES)
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.row_factory = sqlite3.Row
        targets = [dict(r) for r in conn.execute(
            f"SELECT id, fixture_id, market_family, market_header_literal, selection_literal, result, "
            f"settlement_status FROM observations WHERE market_family IN ({marks}) "
            f"OR (market_family IN ({', '.join('?' for _ in MOST_FAMILIES)}) AND canonical_key IS NULL)",
            OLD_FAMILIES + MOST_FAMILIES)]
        fids = sorted({r["fixture_id"] for r in targets})
        names_rows: dict[int, list[dict]] = defaultdict(list)
        if fids:
            fmarks = ", ".join("?" for _ in fids)
            for r in conn.execute(f"SELECT fixture_id, canonical_key, selection_literal, market_header_literal "
                                  f"FROM observations WHERE fixture_id IN ({fmarks}) AND (canonical_key LIKE '%home%' "
                                  f"OR canonical_key LIKE '%away%')", fids):
                names_rows[r["fixture_id"]].append(dict(r))
        sides = {fid: _side_of_factory(bwin_team_names(rows)) for fid, rows in names_rows.items()}
        counters: Counter = Counter()
        updates = []
        for row in targets:
            side_of = sides.get(row["fixture_id"]) or (lambda _t: None)
            hit = _classify_row(row, side_of)
            if not hit:
                counters["sin_clasificar"] += 1
                continue
            family, key = hit
            counters[family] += 1
            reopen = row["result"] is None and row["settlement_status"] == "NOT_SUPPORTED"
            updates.append((family, key, reopen, row["id"]))

        pivots = []
        if conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='llm_pivots'").fetchone():
            for r in conn.execute(f"SELECT id, fixture_id, market_family, market_header_literal, selection_literal, "
                                  f"settlement_status FROM llm_pivots WHERE market_family IN ({marks}) OR "
                                  f"(market_family IN ({', '.join('?' for _ in MOST_FAMILIES)}) AND canonical_key IS NULL)",
                                  OLD_FAMILIES + MOST_FAMILIES):
                hit = _classify_row(r, sides.get(r["fixture_id"]) or (lambda _t: None))
                if hit:
                    pivots.append((hit[0], hit[1], r["settlement_status"] == "NOT_SUPPORTED", r["id"]))
        if not dry_run:
            conn.executemany(
                "UPDATE observations SET market_family = ?, canonical_key = ?, "
                "settlement_status = CASE WHEN ? THEN NULL ELSE settlement_status END, "
                "settled_utc = CASE WHEN ? THEN NULL ELSE settled_utc END WHERE id = ?",
                [(f, k, int(o), int(o), i) for f, k, o, i in updates])
            if pivots:
                conn.executemany(
                    "UPDATE llm_pivots SET market_family = ?, canonical_key = ?, "
                    "settlement_status = CASE WHEN ? THEN NULL ELSE settlement_status END WHERE id = ?",
                    [(f, k, int(o), i) for f, k, o, i in pivots])
            conn.commit()
    return {"reclasificadas": len(updates), "reabiertas": sum(1 for u in updates if u[2]),
            "pivotes": len(pivots), "por_familia": dict(counters.most_common())}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    out = reclassify(args.db or store.default_db_path(ROOT), dry_run=args.dry_run)
    import json
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
