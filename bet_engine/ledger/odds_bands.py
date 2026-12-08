"""Acierto y rendimiento por tramo de cuota sobre `observations` liquidadas (solo lectura).

Responde a "¿y si apuesto solo a lo muy probable (1.20–1.50) aunque el motor no vea valor?":
compara, en cada tramo, el acierto real con la probabilidad que exige la cuota (1/cuota) y el
rendimiento a unidad fija. Las filas son todo el catálogo en papel, no solo picks, y varias
salen del mismo partido: por eso se informa también del número de partidos distintos.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from bet_engine.ledger import store

# (límite superior exclusivo, etiqueta); el último tramo no tiene techo.
BANDS: tuple[tuple[float, str], ...] = (
    (1.20, "1.01-1.19"),
    (1.30, "1.20-1.29"),
    (1.40, "1.30-1.39"),
    (1.50, "1.40-1.49"),
    (1.60, "1.50-1.59"),
    (1.80, "1.60-1.79"),
    (2.20, "1.80-2.19"),
    (3.00, "2.20-2.99"),
    (float("inf"), "3.00+"),
)

EV_THRESHOLD = 0.03  # mismo umbral que PICK_LLM
MODEL_VALUE = "MOTOR_CON_VALOR"
MODEL_NO_VALUE = "MOTOR_SIN_VALOR"
MODEL_MISSING = "SIN_NUMERO_MOTOR"


def band_of(odd: float) -> str:
    for upper, label in BANDS:
        if odd < upper:
            return label
    return BANDS[-1][1]


def model_verdict(p_model: float | None, odd: float) -> str:
    if p_model is None:
        return MODEL_MISSING
    return MODEL_VALUE if p_model * odd - 1.0 >= EV_THRESHOLD else MODEL_NO_VALUE


def _summary(rows: list[tuple[float, int, int]]) -> dict[str, Any]:
    """rows = (cuota, resultado 0/1, fixture_id)."""
    n = len(rows)
    if not n:
        return {"n": 0, "fixtures": 0, "hit_rate": None, "implied": None, "edge_pp": None, "roi_flat": None}
    hits = sum(r for _, r, _ in rows)
    hit_rate = hits / n
    implied = sum(1.0 / o for o, _, _ in rows) / n
    profit = sum((o - 1.0) if r == 1 else -1.0 for o, r, _ in rows)
    return {
        "n": n,
        "fixtures": len({f for _, _, f in rows}),
        "hit_rate": round(hit_rate, 4),
        "implied": round(implied, 4),
        "edge_pp": round(100.0 * (hit_rate - implied), 1),
        "roi_flat": round(profit / n, 4),
    }


def odds_band_report(
    db_path: Path | str,
    *,
    since: str | None = None,
    family: str | None = None,
    min_p_model: float | None = None,
    split_model: bool = False,
    odd_field: str = "odd_last",
) -> dict[str, Any]:
    """Acierto real vs 1/cuota y ROI plano por tramo de cuota.

    `min_p_model` deja solo filas con `p_model_eff >= min_p_model` ("lo que el motor ve muy
    probable"); `split_model` parte cada tramo según el motor viera EV >= 3 % o no.
    """
    if odd_field not in ("odd_last", "odd_open"):
        raise ValueError("odd_field debe ser odd_last u odd_open")
    clauses = ["result IN (0, 1)", f"{odd_field} > 1"]
    params: list[Any] = []
    if since:
        clauses.append("kickoff_utc >= ?")
        params.append(since)
    if family:
        clauses.append("market_family = ?")
        params.append(family)
    if min_p_model is not None:
        clauses.append("p_model_eff >= ?")
        params.append(float(min_p_model))
    rows = store.fetch_rows(db_path, " AND ".join(clauses), tuple(params))

    by_band: dict[str, list[tuple[float, int, int]]] = {}
    by_band_model: dict[tuple[str, str], list[tuple[float, int, int]]] = {}
    every: list[tuple[float, int, int]] = []
    for row in rows:
        odd = float(row[odd_field])
        item = (odd, int(row["result"]), int(row["fixture_id"]))
        label = band_of(odd)
        by_band.setdefault(label, []).append(item)
        every.append(item)
        if split_model:
            verdict = model_verdict(row.get("p_model_eff"), odd)
            by_band_model.setdefault((label, verdict), []).append(item)

    bands = []
    for _, label in BANDS:
        if label not in by_band:
            continue
        entry = {"band": label, **_summary(by_band[label])}
        if split_model:
            entry["by_model"] = {
                verdict: _summary(by_band_model[(label, verdict)])
                for verdict in (MODEL_VALUE, MODEL_NO_VALUE, MODEL_MISSING)
                if (label, verdict) in by_band_model
            }
        bands.append(entry)

    return {
        "status": "OK" if every else "SIN_DATOS",
        "odd_field": odd_field,
        "filters": {"since": since, "family": family, "min_p_model": min_p_model},
        "ev_threshold": EV_THRESHOLD if split_model else None,
        "total": _summary(every),
        "bands": bands,
    }
