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


def accreditation_progress(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Progreso hacia acreditación: n liquidadas por `market_family` frente a
    `LIMITED_MIN_AGGREGATE_OOS_N` y por `league_id` frente a `ACCREDITED_MIN_LEAGUE_OOS_N`.
    Los umbrales se leen de `calibration_accreditation`, nunca se copian aquí."""
    from bet_engine.markets.calibration_accreditation import (
        ACCREDITED_MIN_LEAGUE_OOS_N,
        LIMITED_MIN_AGGREGATE_OOS_N,
    )

    settled = [r for r in rows if r.get("result") is not None]
    by_family: dict[str, int] = {}
    by_league: dict[str, int] = {}
    for r in settled:
        fam = r.get("market_family") or "DESCONOCIDA"
        by_family[fam] = by_family.get(fam, 0) + 1
        league = str(r["league_id"]) if r.get("league_id") is not None else "DESCONOCIDA"
        by_league[league] = by_league.get(league, 0) + 1
    return {
        "family_threshold": LIMITED_MIN_AGGREGATE_OOS_N,
        "league_threshold": ACCREDITED_MIN_LEAGUE_OOS_N,
        "by_market_family": {
            fam: {"n": n, "faltan": max(0, LIMITED_MIN_AGGREGATE_OOS_N - n),
                  "acreditable": n >= LIMITED_MIN_AGGREGATE_OOS_N}
            for fam, n in sorted(by_family.items())
        },
        "by_league": {
            league: {"n": n, "faltan": max(0, ACCREDITED_MIN_LEAGUE_OOS_N - n),
                     "acreditable": n >= ACCREDITED_MIN_LEAGUE_OOS_N}
            for league, n in sorted(by_league.items())
        },
    }


def llm_value_added(rows: Iterable[dict[str, Any]], *, min_n: int = 30) -> dict[str, Any]:
    """Compara, para observaciones con `llm_decision`, el resultado cuando el LLM ratifica
    (`llm_ratifies=1`) frente a cuando veta (`0`), y el ROI hipotético de "solo motor" frente
    a "motor + veto LLM". Si un grupo tiene n < `min_n`, reporta "INSUFICIENTE" en vez de cifras."""
    rows = list(rows)
    with_llm = [r for r in rows if r.get("llm_decision") is not None]
    ratified = [r for r in with_llm if r.get("llm_ratifies") == 1]
    vetoed = [r for r in with_llm if r.get("llm_ratifies") == 0]
    engine_only = [r for r in rows if r.get("bet_authorized") == 1 and r.get("result") is not None]
    engine_plus_veto = [
        r for r in engine_only
        if not (r.get("llm_decision") is not None and r.get("llm_ratifies") == 0)
    ]

    def _roi_or_insuficiente(group: list[dict[str, Any]]) -> Any:
        return roi_flat(group) if len(group) >= min_n else "INSUFICIENTE"

    return {
        "n_con_decision_llm": len(with_llm),
        "ratificadas": {"n": len(ratified), "roi": _roi_or_insuficiente(ratified)},
        "vetadas": {"n": len(vetoed), "roi": _roi_or_insuficiente(vetoed)},
        "roi_solo_motor": _roi_or_insuficiente(engine_only),
        "roi_motor_mas_veto_llm": _roi_or_insuficiente(engine_plus_veto),
    }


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
