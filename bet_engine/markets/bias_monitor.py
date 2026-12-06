"""Chequeo automatizado del sesgo direccional modelo-mercado por lote (auditoría
hour_batches 2026-12-02, hallazgo 4).

Mide, sobre TODAS las opciones con `p_model_raw` del lote (autorizadas o no), la
diferencia media `p_model_raw - p_market_fair` orientada hacia UNDER por familia, y
avisa si supera el umbral dado explícitamente por la auditoría (no es una constante
inventada por este módulo: la fija el propio hallazgo).

No corrige el sesgo del modelo; solo lo detecta para no depender de un escaneo manual. La
corrección vive en `distributions.py` (recalibración de la λ de goles, 2026-12-05, ver
`tools/evaluate_goal_rate_recalibration.py`), que bajó el sesgo de GOALS_FT/GOALS_TEAM por
debajo del umbral en la reproducción del lote de las 20:00 del 5-12.
"""

from __future__ import annotations

from typing import Any

# Umbral dado explícitamente por la auditoría 2026-12-02 (hallazgo 4), no inventado aquí.
MAX_ABS_MEAN_DIRECTIONAL_BIAS: float = 0.02
MONITORED_FAMILIES: frozenset[str] = frozenset({"GOALS_FT", "GOALS_TEAM", "GOALS_H1"})


def _edge_toward_under(direction: str, p_model_raw: float, p_market_fair: float) -> float | None:
    """`p_model_raw - p_market_fair` con el signo orientado a UNDER: positivo significa que
    el modelo ve más ventaja en UNDER que el mercado, sea cual sea el lado cotizado."""
    dir_up = str(direction or "").upper()
    diff = p_model_raw - p_market_fair
    if dir_up == "UNDER":
        return diff
    if dir_up == "OVER":
        return -diff
    return None


def compute_directional_bias(
    options: list[dict[str, Any]],
    *,
    families: frozenset[str] | set[str] = MONITORED_FAMILIES,
) -> dict[str, dict[str, Any]]:
    """Agrega `p_model_raw - p_market_fair` por familia y dirección sobre todas las opciones
    con `p_model` del lote (autorizadas o no). Devuelve, por familia: n, media orientada a
    UNDER, % de opciones con ventaja hacia UNDER y la media bruta por dirección (OVER/UNDER)
    para trazabilidad."""
    by_family: dict[str, list[tuple[str, float]]] = {}
    for opt in options:
        fam = str(opt.get("market_family") or "").upper()
        if fam not in families:
            continue
        qp = opt.get("quant_policy") or {}
        p_raw = qp.get("p_model_raw")
        p_mkt = qp.get("p_market_fair")
        direction = opt.get("direction")
        if p_raw is None or p_mkt is None or direction is None:
            continue
        by_family.setdefault(fam, []).append((str(direction).upper(), float(p_raw) - float(p_mkt)))

    report: dict[str, dict[str, Any]] = {}
    for fam, rows in by_family.items():
        under_edges = [
            (diff if d == "UNDER" else -diff if d == "OVER" else None)
            for d, diff in rows
        ]
        under_edges = [e for e in under_edges if e is not None]
        if not under_edges:
            continue
        mean_under_edge = round(sum(under_edges) / len(under_edges), 4)
        pct_favors_under = round(sum(1 for e in under_edges if e > 0) / len(under_edges), 4)
        by_direction: dict[str, dict[str, Any]] = {}
        for d in ("OVER", "UNDER"):
            diffs = [diff for dd, diff in rows if dd == d]
            if diffs:
                by_direction[d] = {"n": len(diffs), "mean_raw_diff": round(sum(diffs) / len(diffs), 4)}
        report[fam] = {
            "n": len(under_edges),
            "mean_model_minus_market_toward_under": mean_under_edge,
            "pct_favors_under": pct_favors_under,
            "by_direction": by_direction,
            "exceeds_threshold": abs(mean_under_edge) > MAX_ABS_MEAN_DIRECTIONAL_BIAS,
        }
    return report


def check_batch_for_directional_bias(packet: dict[str, Any]) -> dict[str, Any]:
    """Punto de entrada para un `lote.json` de hour_batches: agrega todas las
    `priced_and_linked_options` de todos los fixtures y devuelve el reporte + alertas."""
    options: list[dict[str, Any]] = []
    for row in packet.get("fixtures") or []:
        options.extend(row.get("priced_and_linked_options") or [])
    report = compute_directional_bias(options)
    warnings = [
        f"SESGO_DIRECCIONAL_{fam}(media={stats['mean_model_minus_market_toward_under']:+.4f}"
        f">{MAX_ABS_MEAN_DIRECTIONAL_BIAS:.2f},n={stats['n']},pct_favors_under={stats['pct_favors_under']:.2%})"
        for fam, stats in report.items()
        if stats["exceeds_threshold"]
    ]
    return {"by_family": report, "warnings": warnings, "threshold": MAX_ABS_MEAN_DIRECTIONAL_BIAS}
