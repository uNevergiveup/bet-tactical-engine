"""Marca «Pinnacle también lo ve con valor» del pick principal (decisión del usuario, 2026-12-29).

Solo informa y mide: no cambia el pick, las unidades, la puntuación, el freno ni la web. Compara la cuota registrada,
en la casa del pick, con el precio justo de Pinnacle (`referencia_externa` de `numeros_motor.json`) para la misma
selección y línea. Se guarda siempre el porcentaje exacto: en 124 picks principales (8-29 dic) había 18 comparables y
ninguno llegaba al umbral, así que «con marca / sin marca» no bastaría para medir nada.
"""

from __future__ import annotations

from typing import Any, Iterable

from bet_engine.ledger.pick_validity import parse_utc

VALUE, NO_VALUE = "CON_VALOR", "SIN_VALOR"
NO_CAPTURE, NOT_COMPARABLE = "SIN_CAPTURA", "MERCADO_NO_COMPARABLE"
MIN_EV = 0.02        # el mismo límite que VALOR_PINNACLE (`prematch_hour_batch.EXTERNAL_VALUE_MIN_EV`)
MAX_GAP_HOURS = 3.0  # entre las dos capturas (`max_pair_gap_hours` de config/odds_api.json)
MIN_SETTLED = 30     # liquidados por grupo antes de leer nada
FAMILIES = frozenset({"1X2", "GOALS_FT"})
BANDS = ("MAS_DE_0", "DE_0_A_MENOS_3", "DE_MENOS_3_A_MENOS_5", "PEOR_QUE_MENOS_5")


def _result(status: str, p: float | None = None, ev: float | None = None, at: Any = None) -> dict[str, Any]:
    return {"pinnacle_status": status, "pinnacle_p_fair": p, "pinnacle_ev": ev, "pinnacle_captured_at_utc": at}


def evaluate(row: dict[str, Any], rows: Iterable[dict[str, Any]], *, odd: Any, captured_at_utc: Any) -> dict[str, Any]:
    """Columnas `pinnacle_*` de un pick. `row` es su fila de `numeros_motor.json`; `rows`, todas las del partido, para
    distinguir «no hay captura» de «Pinnacle no cotiza una línea cercana». Betfair no cuenta como Pinnacle."""
    family = str(row.get("familia") or "").upper()
    if family not in FAMILIES:
        return _result(NOT_COMPARABLE)
    ref = row.get("referencia_externa") or {}
    if not ref:
        captured = any((r.get("referencia_externa") or {}).get("casa") == "pinnacle"
                       and str(r.get("familia") or "").upper() == family for r in rows)
        return _result(NOT_COMPARABLE if captured else NO_CAPTURE)
    ref_at, odd_at = parse_utc(ref.get("capturada_utc")), parse_utc(captured_at_utc)
    try:
        p, price = float(ref["p_justa"]), float(odd)
    except (KeyError, TypeError, ValueError):
        return _result(NO_CAPTURE)
    if (ref.get("casa") != "pinnacle" or ref_at is None or odd_at is None or not 0 < p < 1
            or abs((odd_at - ref_at).total_seconds()) > MAX_GAP_HOURS * 3600):
        return _result(NO_CAPTURE)
    ev = round(price * p - 1.0, 4)
    return _result(VALUE if ev >= MIN_EV else NO_VALUE, p, ev, ref["capturada_utc"])


def view(row: dict[str, Any]) -> dict[str, Any] | None:
    """Bloque `pinnacle` de `picks-list --json`; None en los picks anteriores a la marca."""
    status = row.get("pinnacle_status")
    if not status:
        return None
    p, ev = row.get("pinnacle_p_fair"), row.get("pinnacle_ev")
    return {"estado": status, "marca": status == VALUE,
            "ventaja_pct": round(ev * 100, 2) if ev is not None else None,
            "cuota_justa": round(1.0 / p, 2) if p else None, "p_justa": p,
            "capturada_utc": row.get("pinnacle_captured_at_utc")}


def band(ev: float) -> str:
    return BANDS[0] if ev > 0 else BANDS[1] if ev >= -0.03 else BANDS[2] if ev >= -0.05 else BANDS[3]


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    settled = [r for r in rows if r.get("settlement_status") == "SETTLED" and r.get("result") in (0, 1)]
    n = len(settled)
    return {"registered": len(rows), "settled": n,
            "hit_rate": round(sum(int(r["result"]) for r in settled) / n, 4) if n else None,
            "implied_by_odds": round(sum(1.0 / float(r["odd_at_pivot"]) for r in settled) / n, 4) if n else None,
            "profit_units_flat": round(sum(float(r["profit_units"] or 0.0) for r in settled), 4),
            "gate": f"ACUMULANDO ({n}/{MIN_SETTLED} liquidados)" if n < MIN_SETTLED else "MUESTRA_COMPLETA"}


def report(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Acierto de los picks principales con marca, sin ella y por tramo de ventaja. Solo mide."""
    rows = list(rows)
    marked = [r for r in rows if r.get("pinnacle_status")]
    compared = [r for r in marked if r.get("pinnacle_ev") is not None]
    return {"sin_registrar": len(rows) - len(marked),
            "por_estado": {s: _summary([r for r in marked if r["pinnacle_status"] == s])
                           for s in (VALUE, NO_VALUE, NO_CAPTURE, NOT_COMPARABLE)},
            "por_tramo": {b: _summary([r for r in compared if band(float(r["pinnacle_ev"])) == b]) for b in BANDS}}
