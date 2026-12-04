"""Auditoría de cobertura del scraper Bwin sobre catálogos ya capturados (Paso 1 de
docs/PLAN_FLUJO_ANTICIPADO.md). Solo lectura: no toca la red ni escribe en la corrida.

Por cada `events/<FIXTURE_ID>/catalogo.json` de los paquetes (`lote.json`) que haya bajo
`--run-dir` cuenta mercados, selecciones y familias, y marca:

- `POCOS_MERCADOS`: menos de la mitad de la mediana de mercados de su misma competición.
- `COINCIDE_CON_TOPE`: un conteo igual a algún tope conocido del scraper (`--caps`).
- `FAMILIA_AUSENTE`: una familia que la mayoría de los otros partidos de la misma competición
  ofrece y este no. Las familias que la competición no ofrece no se marcan.
- `MERCADO_DE_UNA_SELECCION` y `SELECCIONES_SIN_CUOTA`.
- `CAPTURA_CON_HUECOS`: el catálogo registra scroll sin llegar al fondo o errores de extracción, o
  las filas declaradas y parseadas no coinciden. `COMPLETITUD_NO_CERTIFICADA`: el catálogo no pudo
  certificar la captura (sin diagnóstico enlazado).

Si un partido aparece en varios paquetes se audita la captura más reciente.

Uso: .venv/bin/python tools/scrape_coverage_audit.py --run-dir <dir> [--out <dir>] [--caps 25,30]
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

# Paso 0(c): los topes del scraper (900 pasos de scroll, 30 lotes de expansión, 18 rondas de
# "mostrar más", 4 ciclos) abortan la captura en lugar de truncarla, así que ningún conteo de
# mercados coincide con ellos por diseño. Se deja la tupla vacía y configurable por `--caps`.
SCRAPER_COUNT_CAPS: tuple[int, ...] = ()
FEW_MARKETS_MEDIAN_SHARE = 0.5
FAMILY_PRESENCE_MIN_SHARE = 0.5
MIN_FIXTURES_FOR_COMPETITION_REFERENCE = 2
UNKNOWN_COMPETITION = "DESCONOCIDA"
# Huecos de `capture_coverage.gaps` que indican captura incompleta (no solo opciones suspendidas).
TRUNCATION_GAP_KEYS = frozenset({"scroll_bottom_not_reached", "extraction_errors"})


def normalize_header(literal: str | None) -> str:
    """Encabezado de mercado sin la pestaña activa y con números genéricos."""
    head = str(literal or "").split(" | ")[0].strip()
    return re.sub(r"\d+(?:[.,]\d+)?", "N", head)


def _packet_catalog(packet_dir: Path, fixture: dict[str, Any]) -> Path | None:
    local = packet_dir / "events" / str(fixture.get("fixture_id")) / "catalogo.json"
    if local.is_file():
        return local
    declared = fixture.get("catalog")
    if declared and Path(declared).is_file():
        return Path(declared)
    return None


def collect_captures(run_dir: Path) -> list[dict[str, Any]]:
    """Última captura por fixture bajo `run_dir`: competición, catálogo y fecha del paquete."""
    latest: dict[int, dict[str, Any]] = {}
    for lote in sorted(Path(run_dir).rglob("lote.json")):
        try:
            packet = json.loads(lote.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for fixture in packet.get("fixtures") or []:
            catalog_path = _packet_catalog(lote.parent, fixture)
            if catalog_path is None or fixture.get("fixture_id") is None:
                continue
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            stamp = str(catalog.get("captured_at_utc") or packet.get("created_at_utc") or "")
            fid = int(fixture["fixture_id"])
            if fid in latest and latest[fid]["captured_at_utc"] >= stamp:
                continue
            latest[fid] = {
                "fixture_id": fid,
                "match": f"{fixture.get('home')} – {fixture.get('away')}",
                "competition": ((fixture.get("football_context") or {}).get("competition")
                                or fixture.get("league") or UNKNOWN_COMPETITION),
                "captured_at_utc": stamp,
                "catalog_path": str(catalog_path),
                "catalog": catalog,
            }
    return sorted(latest.values(), key=lambda row: (row["competition"], row["fixture_id"]))


def summarize_catalog(catalog: dict[str, Any]) -> dict[str, Any]:
    """Conteos puros de un catálogo: mercados, selecciones, familias, encabezados y huecos."""
    entries = list(catalog.get("entries") or [])
    by_market: Counter[str] = Counter()
    by_family: Counter[str] = Counter()
    by_header: Counter[str] = Counter()
    without_odd = 0
    for entry in entries:
        by_market[str(entry.get("market_header_literal") or "")] += 1
        by_family[str(entry.get("market_family") or "")] += 1
        by_header[normalize_header(entry.get("market_header_literal"))] += 1
        if entry.get("odd") is None:
            without_odd += 1
    coverage = catalog.get("capture_coverage") or {}
    declared = coverage.get("declared_selection_rows")
    parsed = coverage.get("parsed_selection_rows")
    gaps = coverage.get("gaps") or {}
    truncated = bool(
        (declared is not None and parsed is not None and declared != parsed)
        or any(gaps.get(key) for key in TRUNCATION_GAP_KEYS)
    )
    return {
        "markets": len(by_market),
        "selections": len(entries),
        "families": dict(sorted(by_family.items())),
        "headers": dict(by_header.most_common()),
        "single_selection_markets": sorted(m for m, n in by_market.items() if n == 1),
        "selections_without_odd": without_odd,
        "capture_stats": {
            "status": coverage.get("status"),
            "declared_selection_rows": declared,
            "parsed_selection_rows": parsed,
            "market_contexts": coverage.get("market_contexts"),
            "truncated": truncated,
            "certified": coverage.get("status") != "COMPLETENESS_NOT_CERTIFIED",
            "gaps_present": sorted(key for key, value in gaps.items() if value),
            "declared_market_count": None,
        },
    }


def _median_by_competition(rows: Iterable[dict[str, Any]]) -> dict[str, float | None]:
    groups: dict[str, list[int]] = defaultdict(list)
    for row in rows:
        groups[row["competition"]].append(row["summary"]["markets"])
    return {comp: (statistics.median(vals) if len(vals) >= MIN_FIXTURES_FOR_COMPETITION_REFERENCE else None)
            for comp, vals in groups.items()}


def competition_family_matrix(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Competición → familia → nº de partidos que la ofrecen."""
    matrix: dict[str, Counter[str]] = defaultdict(Counter)
    for row in rows:
        for family in row["summary"]["families"]:
            matrix[row["competition"]][family] += 1
    return {comp: dict(sorted(fams.items())) for comp, fams in sorted(matrix.items())}


def flag_rows(rows: list[dict[str, Any]], *, caps: Iterable[int] = SCRAPER_COUNT_CAPS) -> list[dict[str, Any]]:
    """Añade `flags` a cada fila resumida; no modifica los catálogos."""
    caps = set(caps)
    medians = _median_by_competition(rows)
    by_comp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_comp[row["competition"]].append(row)
    out = []
    for row in rows:
        summary = row["summary"]
        flags: list[str] = []
        median = medians.get(row["competition"])
        if median and summary["markets"] < FEW_MARKETS_MEDIAN_SHARE * median:
            flags.append(f"POCOS_MERCADOS({summary['markets']}<{FEW_MARKETS_MEDIAN_SHARE}×{median:g})")
        for name in ("markets", "selections"):
            if summary[name] in caps:
                flags.append(f"COINCIDE_CON_TOPE({name}={summary[name]})")
        others = [o for o in by_comp[row["competition"]] if o["fixture_id"] != row["fixture_id"]]
        if others:
            presence: Counter[str] = Counter(f for o in others for f in o["summary"]["families"])
            for family, count in sorted(presence.items()):
                if family not in summary["families"] and count / len(others) >= FAMILY_PRESENCE_MIN_SHARE:
                    flags.append(f"FAMILIA_AUSENTE({family}:{count}/{len(others)})")
        if summary["single_selection_markets"]:
            flags.append(f"MERCADO_DE_UNA_SELECCION({len(summary['single_selection_markets'])})")
        if summary["selections_without_odd"]:
            flags.append(f"SELECCIONES_SIN_CUOTA({summary['selections_without_odd']})")
        stats = summary["capture_stats"]
        if stats["truncated"]:
            flags.append("CAPTURA_CON_HUECOS(" + ",".join(g for g in stats["gaps_present"] if g in TRUNCATION_GAP_KEYS) + ")")
        if not stats["certified"]:
            flags.append("COMPLETITUD_NO_CERTIFICADA")
        out.append({**row, "flags": flags})
    return out


def audit(run_dir: Path, *, caps: Iterable[int] = SCRAPER_COUNT_CAPS) -> dict[str, Any]:
    rows = []
    for capture in collect_captures(run_dir):
        summary = summarize_catalog(capture.pop("catalog"))
        rows.append({**capture, "summary": summary})
    flagged = flag_rows(rows, caps=caps)
    return {
        "run_dir": str(run_dir),
        "fixtures": len(flagged),
        "fixtures_with_flags": sum(1 for r in flagged if any(not f.startswith("MERCADO_DE_UNA") for f in r["flags"])),
        "rows": flagged,
        "competition_family_matrix": competition_family_matrix(flagged),
        "declared_market_count_note": (
            "El scraper no lee los contadores de las pestañas de Bwin; declared_market_count queda null "
            "(requiere cambio del scraper y prueba en vivo)."),
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [f"# Auditoría de cobertura del scraper · `{report['run_dir']}`", "",
             f"Partidos auditados: **{report['fixtures']}** · con banderas relevantes: "
             f"**{report['fixtures_with_flags']}**", "",
             "| Competición | Partido | Fixture | Mercados | Selecciones | Familias | Huecos | Banderas |",
             "|---|---|---|---|---|---|---|---|"]
    for row in report["rows"]:
        s = row["summary"]
        lines.append(f"| {row['competition']} | {row['match']} | {row['fixture_id']} | {s['markets']} | "
                     f"{s['selections']} | {len(s['families'])} | "
                     f"{'sí' if s['capture_stats']['truncated'] else 'no'} | {'; '.join(row['flags']) or '—'} |")
    families = sorted({f for fams in report["competition_family_matrix"].values() for f in fams})
    lines += ["", "## Matriz competición × familia (nº de partidos que la ofrecen)", "",
              "| Familia | " + " | ".join(report["competition_family_matrix"]) + " |",
              "|---|" + "---|" * len(report["competition_family_matrix"])]
    for family in families:
        cells = [str(report["competition_family_matrix"][c].get(family, "")) for c in report["competition_family_matrix"]]
        lines.append(f"| {family} | " + " | ".join(cells) + " |")
    lines += ["", f"_{report['declared_market_count_note']}_", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--out", type=Path, help="Carpeta donde escribir JSON y Markdown (por defecto, solo consola)")
    parser.add_argument("--caps", default=",".join(map(str, SCRAPER_COUNT_CAPS)),
                        help="Topes conocidos separados por comas")
    args = parser.parse_args(argv)
    caps = [int(c) for c in args.caps.split(",") if c.strip()]
    report = audit(args.run_dir, caps=caps)
    markdown = render_markdown(report)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "auditoria_cobertura.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (args.out / "auditoria_cobertura.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
