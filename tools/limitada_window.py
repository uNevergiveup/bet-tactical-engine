"""Tabula, para cuotas 1.50-4.20, el ancho de la ventana de `p_model_raw` que hoy autoriza una
apuesta colectiva (Paso 8 de docs/PLAN_CORRECCION_FLUJO.md). Solo lee las constantes reales de
`bet_engine.markets.staking_and_policy`/`calibration_accreditation` (nunca las copia ni las
modifica) y reproduce en forma cerrada las dos puertas que determinan la ventana en
`evaluate_collective_quant_policy`: la divergencia modelo-mercado y el EV mínimo sobre la
probabilidad efectiva (ya encogida hacia el mercado si la calibración es LIMITADA).

No modela el piso de stake por Kelly (`compute_kelly_stake_pct` / `MIN_SINGLE_STAKE_PCT`): ese
piso depende también de `effective_sample_n` y de la banda `p_low`/`p_high`, no solo de la cuota
y de `p_model_raw`, así que puede angostar aún más la ventana aquí calculada. Se documenta como
límite conocido en `docs/REVISION_UMBRALES.md`.

Uso: .venv/bin/python tools/limitada_window.py [--step 0.25] [--format table|json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bet_engine.markets.calibration_accreditation import (  # noqa: E402
    LIMITED_MARKET_SHRINK_MODEL_WEIGHT,
    LIMITED_MAX_MODEL_MARKET_DIVERGENCE,
    LIMITED_MAX_STAKE_PCT,
)
from bet_engine.markets.staking_and_policy import (  # noqa: E402
    MAX_MODEL_MARKET_DIVERGENCE,
    MAX_SINGLE_STAKE_PCT,
)

MIN_EV_GOALS_FT = 0.05
MIN_EV_OTRAS = 0.06

CALIBRATION_LEVELS: tuple[str, ...] = ("ACREDITADA", "LIMITADA")
MIN_EV_BY_FAMILIA: dict[str, float] = {"GOALS_FT": MIN_EV_GOALS_FT, "OTRAS": MIN_EV_OTRAS}


def _shrink_weight(calibration_level: str) -> float:
    return LIMITED_MARKET_SHRINK_MODEL_WEIGHT if calibration_level == "LIMITADA" else 1.0


def _max_divergence(calibration_level: str) -> float:
    return LIMITED_MAX_MODEL_MARKET_DIVERGENCE if calibration_level == "LIMITADA" else MAX_MODEL_MARKET_DIVERGENCE


def _max_stake_pct(calibration_level: str) -> float:
    return LIMITED_MAX_STAKE_PCT if calibration_level == "LIMITADA" else MAX_SINGLE_STAKE_PCT


def authorized_window(odd: float, *, calibration_level: str, min_ev: float) -> dict[str, Any]:
    """Ventana de `p_model_raw` que autoriza la apuesta a esta cuota, dadas la calibración y el
    EV mínimo de la familia. `p_market_fair` se aproxima como `1/odd` (mercado ya limpio de
    margen, el caso favorable; en un catálogo real con overround > 0 la ventana real es igual o
    más angosta). Reproduce las puertas de `evaluate_collective_quant_policy`, no las reimplementa
    con lógica propia: divergencia sobre `p_model_raw` crudo, EV mínimo sobre `p_model_eff`
    (encogido hacia el mercado solo si `calibration_level == LIMITADA`).
    """
    if odd <= 1.0:
        raise ValueError("odd debe ser > 1.0")
    p_market_fair = 1.0 / odd
    max_div = _max_divergence(calibration_level)
    w = _shrink_weight(calibration_level)

    div_lo = max(0.0, p_market_fair - max_div)
    div_hi = min(1.0, p_market_fair + max_div)

    # ev_mod = p_eff * odd - 1 >= min_ev  =>  p_eff >= (1 + min_ev) / odd
    # p_eff = w * p_model_raw + (1 - w) * p_market_fair  =>  p_model_raw >= (p_eff_min - (1-w)*p_mkt) / w
    p_eff_min = (1.0 + min_ev) / odd
    ev_lo = (p_eff_min - (1.0 - w) * p_market_fair) / w

    lo = round(max(div_lo, ev_lo), 4)
    hi = round(div_hi, 4)
    width_pp = round((hi - lo) * 100.0, 2) if hi > lo else 0.0
    return {
        "odd": round(odd, 2),
        "calibration_level": calibration_level,
        "min_ev": min_ev,
        "p_market_fair": round(p_market_fair, 4),
        "p_model_raw_min": lo,
        "p_model_raw_max": hi,
        "width_pp": width_pp,
        "max_stake_pct": _max_stake_pct(calibration_level),
    }


def build_table(odds: list[float]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for odd in odds:
        for calibration_level in CALIBRATION_LEVELS:
            for familia, min_ev in MIN_EV_BY_FAMILIA.items():
                row = authorized_window(odd, calibration_level=calibration_level, min_ev=min_ev)
                row["familia"] = familia
                rows.append(row)
    return rows


def _default_odds(step: float) -> list[float]:
    odds = []
    odd = 1.50
    while odd <= 4.20 + 1e-9:
        odds.append(round(odd, 2))
        odd += step
    return odds


def _format_table(rows: list[dict[str, Any]]) -> str:
    cols = ["odd", "calibration_level", "familia", "p_market_fair", "p_model_raw_min", "p_model_raw_max", "width_pp"]
    widths = {c: max(len(c), *(len(str(r[c])) for r in rows)) for c in cols} if rows else {c: len(c) for c in cols}
    lines = [" | ".join(c.ljust(widths[c]) for c in cols)]
    for r in rows:
        lines.append(" | ".join(str(r[c]).ljust(widths[c]) for c in cols))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--step", type=float, default=0.25)
    parser.add_argument("--format", choices=("table", "json"), default="table")
    args = parser.parse_args(argv)

    rows = build_table(_default_odds(args.step))
    if args.format == "json":
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        print(_format_table(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
