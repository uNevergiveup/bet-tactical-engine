#!/usr/bin/env python3
"""Actualiza el bloque `market_comparison` de los artefactos de `config/calibration/` (P5).

Mide, con las observaciones ya liquidadas del ledger, si el modelo de cada familia acierta mejor
que el precio sin margen de Bwin (bet_engine/markets/market_benchmark.py). Solo toca ese bloque:
métricas, hashes y ventana OOS del artefacto quedan igual. La acreditación lo lee al evaluar
(`calibration_accreditation._apply_market_comparison`): si el modelo no bate al mercado con al
menos 30 partidos, la familia queda NO_ACREDITADA con motivo SIN_VENTAJA_VS_MERCADO.

Ejecútalo después de `tools/ledger_cli.py settle-paper` para que entren los partidos nuevos:
  PYTHONPATH=. .venv/bin/python tools/update_market_benchmark.py [--db outputs/ledger/ledger.sqlite] [--dry-run]

`--all-families` (P7) muestra además el contraste de todas las familias liquidadas que tengan p
del modelo, tengan artefacto o no (córners, mitades...). No escribe nada para ellas: sirve para
ver cuándo una familia nueva empieza a tener datos para proponer su calibración.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bet_engine.ledger import store  # noqa: E402
from bet_engine.markets.calibration_accreditation import ACCREDITATION_DIR, canonical_family  # noqa: E402
from bet_engine.markets.market_benchmark import market_comparison, verdict  # noqa: E402


def families_with_model(db: Path) -> list[str]:
    """Familias con observaciones liquidadas (0/1) y p del modelo."""
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(str(db))) as conn:
        rows = conn.execute("SELECT DISTINCT market_family FROM observations WHERE result IN (0, 1) "
                            "AND p_model_eff IS NOT NULL AND odd_open > 1.0 ORDER BY 1").fetchall()
    return [r[0] for r in rows if r[0]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--artifact-dir", type=Path, default=ACCREDITATION_DIR)
    parser.add_argument("--dry-run", action="store_true", help="Calcula y muestra sin escribir")
    parser.add_argument("--all-families", action="store_true",
                        help="Muestra también las familias liquidadas sin artefacto (solo lectura)")
    args = parser.parse_args(argv)
    db = args.db or store.default_db_path(ROOT)
    if args.all_families:
        from bet_engine.markets.goal_derived import PARTITION_FAMILIES as GD_PARTITIONS
        from bet_engine.markets.minute_derived import PARTITION_FAMILIES as MD_PARTITIONS
        from bet_engine.markets.half_stats_markets import FAMILIES as HS_FAMILIES, HALF_OU_FAMILIES

        HS_PARTITIONS = HS_FAMILIES - HALF_OU_FAMILIES
        from bet_engine.markets.market_benchmark import market_comparison_partition

        for family in families_with_model(db):
            block = (market_comparison_partition(db, family) if family in GD_PARTITIONS | MD_PARTITIONS | HS_PARTITIONS
                     else market_comparison(db, family))
            state, detail = verdict(block)
            print(f"[familia] {family}: pares={block['n_pairs']} · {state} · {detail}")
    for path in sorted(args.artifact_dir.glob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        family = canonical_family(doc.get("family"))
        block = market_comparison(db, family, competition_type=str(doc.get("competition_type") or "DOMESTIC_LEAGUE"))
        state, detail = verdict(block)
        print(f"{path.name}: {family} · {state} · {detail}")
        if not args.dry_run:
            doc["market_comparison"] = block
            path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
