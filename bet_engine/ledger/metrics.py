"""Métricas puras del ledger: modelo vs mercado, CLV y ROI plano (sin acceso a archivos)."""

from __future__ import annotations

import random
from typing import Any, Iterable


def bootstrap_ci(values: list[float], *, reps: int = 2000, seed: int = 42, alpha: float = 0.05) -> tuple[float, float]:
    """IC por percentiles del bootstrap de la media. Determinista con la misma semilla."""
    if not values:
        raise ValueError("bootstrap_ci requiere al menos un valor")
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(reps))
    lo = means[int((alpha / 2) * (reps - 1))]
    hi = means[int((1 - alpha / 2) * (reps - 1))]
    return lo, hi


def paired_brier_diff(rows: Iterable[dict[str, Any]]) -> list[float]:
    """(p_mercado - y)^2 - (p_modelo - y)^2 por fila; positivo = el modelo supera al mercado."""
    out: list[float] = []
    for r in rows:
        pm, pk, y = r.get("p_model_raw"), r.get("p_market_fair_last"), r.get("result")
        if pm is None or pk is None or y is None:
            continue
        out.append((pk - y) ** 2 - (pm - y) ** 2)
    return out


def paired_brier_diff_shadow(rows: Iterable[dict[str, Any]]) -> list[float]:
    """(p_modelo - y)^2 - (p_sombra - y)^2 por fila; positivo = la corrección de sesgo local
    en sombra supera al modelo oficial."""
    out: list[float] = []
    for r in rows:
        pm, ps, y = r.get("p_model_raw"), r.get("p_shadow_local_bias"), r.get("result")
        if pm is None or ps is None or y is None:
            continue
        out.append((pm - y) ** 2 - (ps - y) ** 2)
    return out


def clv_fair(rows: Iterable[dict[str, Any]]) -> list[float]:
    """p_justa_última / p_justa_apertura - 1; positivo = el mercado se movió a favor."""
    out: list[float] = []
    for r in rows:
        po, pl = r.get("p_market_fair_open"), r.get("p_market_fair_last")
        if po is None or pl is None or po <= 0:
            continue
        out.append(pl / po - 1.0)
    return out


def roi_flat(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """ROI sobre las filas apostadas y liquidadas, ponderado por stake, a cuota de apertura."""
    staked = profit = 0.0
    n = 0
    for r in rows:
        stake, odd, y = r.get("stake_pct"), r.get("odd_open"), r.get("result")
        if r.get("bet_authorized") != 1 or y is None or not stake or stake <= 0 or odd is None:
            continue
        staked += stake
        profit += stake * (odd * y - 1.0)
        n += 1
    return {"n": n, "staked": staked, "profit": profit, "roi": (profit / staked) if staked > 0 else None}


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize(rows: list[dict[str, Any]], *, min_n: int = 30) -> dict[str, Any]:
    """Resumen de un grupo de filas. Sin IC si n < min_n."""
    settled = [r for r in rows if r.get("result") is not None]
    diffs = paired_brier_diff(rows)
    clvs = clv_fair(rows)
    brier_model = [(r["p_model_raw"] - r["result"]) ** 2 for r in settled if r.get("p_model_raw") is not None and r.get("p_market_fair_last") is not None]
    brier_market = [(r["p_market_fair_last"] - r["result"]) ** 2 for r in settled if r.get("p_model_raw") is not None and r.get("p_market_fair_last") is not None]
    out: dict[str, Any] = {
        "n": len(diffs),
        "n_clv": len(clvs),
        "brier_model": _mean(brier_model),
        "brier_market": _mean(brier_market),
        "paired_brier_diff_mean": _mean(diffs),
        "clv_mean": _mean(clvs),
        "roi_flat": roi_flat(rows),
    }
    shadow = paired_brier_diff_shadow(rows)
    out["n_shadow"] = len(shadow)
    out["shadow_vs_model_brier_diff_mean"] = _mean(shadow)
    out["ic_shadow_vs_model"] = list(bootstrap_ci(shadow)) if len(shadow) >= min_n else "n_insuficiente"
    out["ic_paired_brier_diff"] = (
        list(bootstrap_ci(diffs)) if len(diffs) >= min_n else "n_insuficiente"
    )
    out["ic_clv"] = list(bootstrap_ci(clvs)) if len(clvs) >= min_n else "n_insuficiente"
    return out
