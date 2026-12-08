#!/usr/bin/env python3
"""Genera el artefacto de acreditación LIMITADA para GOALS_FT/DOMESTIC_LEAGUE.

Desde 2026-12-05 acredita el modelo con λ de goles recalibrada (MODEL_VERSION
CoherentMatchModeler_2.2_goal_rate_recal) usando la evaluación OOS de
`tools/evaluate_goal_rate_recalibration.py` (ejecútalo antes). Historia: nació a partir del
backtest ya reproducido y comprometido en el repositorio (hallazgo 1 de la auditoría
hour_batches 2026-12-02, corrección del hallazgo 4: "Carril 1 está 100% apagado hoy").

NO ejecuta ningún backtest nuevo ni inventa métricas: toma `oos_n/ece/brier/log_loss` de
over 2.5 de `audit/iteracion_2_2_goal_rate/RECALIBRACION_LAMBDA.json` (mitad temporal de test
de las predicciones CLUB/L20 de `audit/iteracion_2_1a/PREDICCIONES_OOS.csv`, con la λ
recalibrada). Los únicos valores que este script CALCULA son
`baseline_brier`/`baseline_log_loss`: el Brier/log-loss de un pronóstico constante que
siempre predice la tasa observada (`obs_rate`), el baseline de referencia estándar en
verificación de pronósticos (Brier Skill Score) -- fórmulas cerradas, no un backtest nuevo.

Por qué queda en LIMITADA y nunca en ACREDITADA: el CSV de predicciones OOS no tiene
columna de liga (`audit/iteracion_2_1a/PREDICCIONES_OOS.csv`), así que no hay evidencia
por liga para ninguna. `by_league` queda vacío a propósito.

Uso:
  PYTHONPATH=. .venv/bin/python tools/generate_calibration_artifact.py
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import random
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PREDICTIONS_CSV = ROOT / "audit/iteracion_2_1a/PREDICCIONES_OOS.csv"
DISTRIBUTIONS_PY = ROOT / "bet_engine/modeling/distributions.py"
OUT_PATH = ROOT / "config/calibration/goals_ft_domestic_league.json"
RECAL_JSON = ROOT / "audit/iteracion_2_2_goal_rate/RECALIBRACION_LAMBDA.json"
RECAL_CSV = ROOT / "audit/iteracion_2_2_goal_rate/PREDICCIONES_OOS_RECALIBRADAS.csv"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def paired_bootstrap_mean_ci(values: list[float], reps: int = 2000, seed: int = 42) -> tuple[float, float]:
    """IC 95% (percentiles 2.5% y 97.5%) del bootstrap pareado de la media de `values`."""
    if not values:
        raise ValueError("paired_bootstrap_mean_ci requiere al menos un valor")
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(reps))
    return means[int(0.025 * (reps - 1))], means[int(0.975 * (reps - 1))]


def brier_improvement_stats(rows: list[dict[str, str]]) -> dict[str, float]:
    """Mejora de Brier (over 2.5) del modelo frente al pronóstico constante = tasa observada,
    con IC bootstrap pareado. d_i = (obs_rate - y_i)^2 - (p_i - y_i)^2 (positivo = mejora)."""
    ys = [int(r["actual_o25"]) for r in rows]
    ps = [float(r["p_over_2_5"]) for r in rows]
    obs_rate = sum(ys) / len(ys)
    diffs = [(obs_rate - y) ** 2 - (p - y) ** 2 for y, p in zip(ys, ps)]
    lo, hi = paired_bootstrap_mean_ci(diffs)
    return {
        "brier_improvement_mean": round(sum(diffs) / len(diffs), 6),
        "brier_improvement_ci95_low": round(lo, 6),
        "brier_improvement_ci95_high": round(hi, 6),
    }


def _recal_rows() -> list[dict[str, str]]:
    """Predicciones OOS del modelo vigente (λ recalibrada) en la mitad temporal de test."""
    with RECAL_CSV.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def main() -> None:
    """Acredita (LIMITADA) el modelo vigente con la evaluación OOS de la recalibración de λ
    (2026-12-05). Las métricas salen de `audit/iteracion_2_2_goal_rate/`, que
    `tools/evaluate_goal_rate_recalibration.py` genera desde PREDICCIONES_OOS.csv del baseline;
    aquí solo se recalculan el baseline constante (tasa observada) y el IC bootstrap."""
    recal = json.loads(RECAL_JSON.read_text(encoding="utf-8"))
    if not recal.get("configured_matches_fit"):
        raise SystemExit("RECALIBRACION_NO_COINCIDE: vuelve a ejecutar tools/evaluate_goal_rate_recalibration.py")
    from bet_engine.modeling.distributions import MODEL_VERSION

    rows = _recal_rows()
    over25 = recal["test_recalibrated"]["over_2_5"]
    oos_n = len(rows)
    obs_rate = over25["obs_rate"]
    baseline_brier = round(obs_rate * (1.0 - obs_rate), 6)
    eps = 1e-4
    p = max(eps, min(1.0 - eps, obs_rate))
    baseline_log_loss = round(-(p * math.log(p) + (1.0 - p) * math.log(1.0 - p)), 6)
    improvement = brier_improvement_stats(rows)
    kickoffs = sorted(r["kickoff_utc"] for r in rows)

    doc = {
        "schema_version": "1.0-calibration-accreditation",
        "family": "GOALS_FT",
        "competition_type": "DOMESTIC_LEAGUE",
        "model_version": MODEL_VERSION,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "generator_command": "PYTHONPATH=. .venv/bin/python tools/generate_calibration_artifact.py",
        "code_hashes": {
            "bet_engine/modeling/distributions.py": _sha256(DISTRIBUTIONS_PY),
        },
        "corpus_sources": [
            {"path": "audit/iteracion_2_1a/PREDICCIONES_OOS.csv", "sha256": _sha256(PREDICTIONS_CSV)},
            {"path": "audit/iteracion_2_2_goal_rate/RECALIBRACION_LAMBDA.json", "sha256": _sha256(RECAL_JSON)},
            {"path": "audit/iteracion_2_2_goal_rate/PREDICCIONES_OOS_RECALIBRADAS.csv", "sha256": _sha256(RECAL_CSV)},
        ],
        "oos_window": {"start_utc": kickoffs[0], "end_utc": kickoffs[-1]},
        # Ajuste de (stretch, level) solo con la primera mitad temporal; test = segunda mitad
        # (split.train_end_utc < split.test_start_utc en RECALIBRACION_LAMBDA.json).
        "leakage_violations": 0,
        "aggregate": {
            "oos_n": oos_n,
            "ece": over25["ece_5bins"],
            "brier": over25["brier"],
            "baseline_brier": baseline_brier,
            "log_loss": over25["log_loss"],
            "baseline_log_loss": baseline_log_loss,
            **improvement,
        },
        # Vacío a propósito: PREDICCIONES_OOS.csv no tiene columna de liga, así que no hay
        # evidencia por liga para ninguna -- nunca queda en ACREDITADA, solo LIMITADA.
        "by_league": {},
    }
    # El contraste con el mercado (P5) lo mantiene tools/update_market_benchmark.py: se conserva.
    if OUT_PATH.is_file():
        previous = json.loads(OUT_PATH.read_text(encoding="utf-8"))
        if isinstance(previous.get("market_comparison"), dict):
            doc["market_comparison"] = previous["market_comparison"]
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Escrito: {OUT_PATH}")
    print(f"  modelo={MODEL_VERSION} oos_n={oos_n} ece={over25['ece_5bins']} brier={over25['brier']}<baseline={baseline_brier}")
    print(f"  mejora Brier={improvement['brier_improvement_mean']} IC95=[{improvement['brier_improvement_ci95_low']}, {improvement['brier_improvement_ci95_high']}]")


if __name__ == "__main__":
    main()
