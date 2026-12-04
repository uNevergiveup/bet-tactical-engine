"""Inventario de familias de mercado de un paquete de `hour-batch-prepare` (Paso 1B de
docs/PLAN_FLUJO_ANTICIPADO.md). Solo lectura.

Por familia cuenta: selecciones capturadas en el catálogo, con cuota, en `lote.json`
(`priced_and_linked_options` + `unmodeled_options`), con `p_market_fair` (devig), con
probabilidad del motor, liquidables en paper (cuadrícula de goles), autorizadas, bloqueadas, y
**fuera del lote** (capturadas con cuota que no llegaron a ninguna de las dos listas: en paquetes
anteriores al Paso 1B eran el descarte silencioso). La fila `SIN_CLASIFICAR` agrupa lo que no
tiene familia o es `UNMAPPED_COMMERCIAL_MARKET`.

IMPORTANTE: explorar todos los mercados NO autoriza stake en familias sin modelo calibrado.
Esas opciones se registran (Nivel C) para acumular evidencia; el stake sigue las reglas de
`bet_engine/markets/staking_and_policy.py`.

Uso: .venv/bin/python tools/market_family_inventory.py --packet-dir <ruta> [--out <dir>]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
for _extra in (_ROOT, _ROOT / "tools"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from bet_engine.markets.goal_grid_settlement import SUPPORTED_FAMILIES, canonical_family  # noqa: E402
from scrape_coverage_audit import collect_captures, competition_family_matrix, summarize_catalog  # noqa: E402

UNCLASSIFIED = "SIN_CLASIFICAR"
_UNCLASSIFIED_SOURCE = frozenset({"", "UNMAPPED_COMMERCIAL_MARKET"})
EXPLORATION_NOTE = ("Explorar todos los mercados no autoriza stake en familias sin modelo calibrado: "
                    "esas opciones quedan registradas (Nivel C) para acumular evidencia.")
_COUNTERS = ("capturadas", "con_cuota", "en_lote", "con_devig", "con_modelo", "liquidables",
             "autorizadas", "bloqueadas", "sin_modelo", "fuera_de_lote")


def family_key(family: str | None) -> str:
    return UNCLASSIFIED if (family or "") in _UNCLASSIFIED_SOURCE else str(family)


def _has_model(qp: dict[str, Any]) -> bool:
    return any(qp.get(key) is not None for key in ("p_model_raw", "p_model"))


def _settleable(option: dict[str, Any]) -> bool:
    return bool(option.get("canonical_key")) and canonical_family(option.get("market_family")) in SUPPORTED_FAMILIES


def inventory_packet(packet: dict[str, Any], catalogs: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """Inventario puro a partir de `lote.json` y de los catálogos por fixture."""
    rows: dict[str, Counter[str]] = defaultdict(Counter)
    reasons: dict[str, Counter[str]] = defaultdict(Counter)
    for fixture in packet.get("fixtures") or []:
        fid = fixture.get("fixture_id")
        in_lote: set[str] = set()
        for name in ("priced_and_linked_options", "unmodeled_options"):
            for option in fixture.get(name) or []:
                fam = family_key(option.get("market_family"))
                qp = option.get("quant_policy") or {}
                in_lote.add(str(option.get("selection_id")))
                counter = rows[fam]
                counter["en_lote"] += 1
                counter["con_devig"] += qp.get("p_market_fair") is not None
                counter["con_modelo"] += _has_model(qp)
                counter["liquidables"] += _settleable(option)
                if qp.get("bet_authorized"):
                    counter["autorizadas"] += 1
                elif name == "unmodeled_options":
                    counter["sin_modelo"] += 1
                else:
                    counter["bloqueadas"] += 1
                for reason in (qp.get("blocking_reasons") or [])[:1] or ([qp["status"]] if qp.get("status") else []):
                    reasons[fam][str(reason).split("(")[0]] += 1
        for entry in (catalogs.get(fid) or {}).get("entries") or []:
            fam = family_key(entry.get("market_family"))
            rows[fam]["capturadas"] += 1
            if entry.get("odd") is not None:
                rows[fam]["con_cuota"] += 1
                if str(entry.get("selection_id")) not in in_lote:
                    rows[fam]["fuera_de_lote"] += 1
    families = []
    for fam in sorted(rows, key=lambda f: (f == UNCLASSIFIED, -rows[f]["capturadas"], f)):
        families.append({"family": fam, **{key: rows[fam][key] for key in _COUNTERS},
                         "top_blocking_reasons": reasons[fam].most_common(3)})
    totals = {key: sum(row[key] for row in families) for key in _COUNTERS}
    return {"packet_id": packet.get("packet_id"), "families": families, "totals": totals,
            "unclassified": next((row for row in families if row["family"] == UNCLASSIFIED), None),
            "note": EXPLORATION_NOTE}


def load_and_inventory(packet_dir: Path) -> dict[str, Any]:
    packet = json.loads((packet_dir / "lote.json").read_text(encoding="utf-8"))
    catalogs = {}
    for fixture in packet.get("fixtures") or []:
        path = packet_dir / "events" / str(fixture.get("fixture_id")) / "catalogo.json"
        if path.is_file():
            catalogs[fixture["fixture_id"]] = json.loads(path.read_text(encoding="utf-8"))
    report = inventory_packet(packet, catalogs)
    captures = [{**c, "summary": summarize_catalog(c.pop("catalog"))} for c in collect_captures(packet_dir)]
    report["competition_family_matrix"] = competition_family_matrix(captures)
    report["packet_dir"] = str(packet_dir)
    return report


def render_markdown(report: dict[str, Any]) -> str:
    head = ["Familia", *_COUNTERS, "Motivos de bloqueo más comunes"]
    lines = [f"# Inventario de familias · paquete `{report.get('packet_id')}`", "", f"> {report['note']}", "",
             "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for row in report["families"] + [{"family": "**TOTAL**", **report["totals"], "top_blocking_reasons": []}]:
        reasons = "; ".join(f"{r} ({n})" for r, n in row["top_blocking_reasons"]) or "—"
        lines.append("| " + " | ".join([row["family"], *(str(row[k]) for k in _COUNTERS), reasons]) + " |")
    matrix = report.get("competition_family_matrix") or {}
    if matrix:
        comps = list(matrix)
        lines += ["", "## Competición × familia (nº de partidos que la ofrecen)", "",
                  "| Familia | " + " | ".join(comps) + " |", "|---|" + "---|" * len(comps)]
        for fam in sorted({f for fams in matrix.values() for f in fams}):
            lines.append(f"| {fam} | " + " | ".join(str(matrix[c].get(fam, "")) for c in comps) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--packet-dir", required=True, type=Path)
    parser.add_argument("--out", type=Path, help="Carpeta para inventario_familias.json/.md (por defecto, solo consola)")
    args = parser.parse_args(argv)
    report = load_and_inventory(args.packet_dir)
    markdown = render_markdown(report)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "inventario_familias.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (args.out / "inventario_familias.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
