#!/usr/bin/env python3
"""Diagnóstico del sesgo local / over 2.5 del modelo (SOLO informe: no modifica el modelo).

Divide el subconjunto OOS (CLUB, L20, split 2248) en dos mitades temporales: en la primera
ajusta factores multiplicativos de lambda (fh = sum(hg)/sum(lambda_home), fa análogo) y en la
segunda compara las probabilidades originales contra las recalculadas con esos factores.

Uso: PYTHONPATH=. .venv/bin/python tools/diagnose_home_bias.py
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bet_engine.modeling.calibration import brier_score, expected_calibration_error, log_loss  # noqa: E402
from bet_engine.modeling.distributions import dixon_coles_joint_grid  # noqa: E402

PREDICTIONS_CSV = ROOT / "audit/iteracion_2_1a/PREDICCIONES_OOS.csv"
OUT_PATH = ROOT / "audit/diagnostico_sesgo_local/diagnostico.json"
RHO = -0.04
MAX_GOALS = 12


def grid_to_probs(grid: list[list[float]]) -> dict[str, float]:
    """Cuadrícula conjunta P(H=i, A=j) -> local (i>j), empate (i==j), visitante (i<j), over 2.5 (i+j>=3)."""
    home = draw = away = over = 0.0
    for i, row in enumerate(grid):
        for j, p in enumerate(row):
            if i > j:
                home += p
            elif i == j:
                draw += p
            else:
                away += p
            if i + j >= 3:
                over += p
    return {"p_home": home, "p_draw": draw, "p_away": away, "p_over_2_5": over}


def load_rows(path: Path = PREDICTIONS_CSV) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        rows = [
            r for r in csv.DictReader(fh)
            if r["window"] == "L20" and r["in_split_2248_test"] == "True" and r["stratum"] != "NATIONAL_TEAM"
        ]
    return sorted(rows, key=lambda r: r["kickoff_utc"])


def _metrics(pairs: list[tuple[float, int]]) -> dict[str, Any]:
    return {
        "pred_mean": sum(p for p, _ in pairs) / len(pairs),
        "observed_rate": sum(y for _, y in pairs) / len(pairs),
        "brier": brier_score(pairs),
        "log_loss": log_loss(pairs),
        "ece": expected_calibration_error(pairs),
    }


def diagnose(rows: list[dict[str, str]]) -> dict[str, Any]:
    half = len(rows) // 2
    fit, ev = rows[:half], rows[half:]
    fh = sum(float(r["hg"]) for r in fit) / sum(float(r["lambda_home"]) for r in fit)
    fa = sum(float(r["ag"]) for r in fit) / sum(float(r["lambda_away"]) for r in fit)

    orig = {"p_home": [], "p_over_2_5": []}
    reca = {"p_home": [], "p_over_2_5": []}
    for r in ev:
        y_home = 1 if r["actual_1x2"] == "HOME" else 0
        y_over = int(r["actual_o25"])
        orig["p_home"].append((float(r["p_home"]), y_home))
        orig["p_over_2_5"].append((float(r["p_over_2_5"]), y_over))
        probs = grid_to_probs(dixon_coles_joint_grid(
            float(r["lambda_home"]) * fh, float(r["lambda_away"]) * fa, rho=RHO, max_goals=MAX_GOALS))
        reca["p_home"].append((probs["p_home"], y_home))
        reca["p_over_2_5"].append((probs["p_over_2_5"], y_over))
    return {
        "fh": fh, "fa": fa, "n_fit": len(fit), "n_eval": len(ev), "rho_recalculado": RHO,
        "tabla": {
            "original": {k: _metrics(v) for k, v in orig.items()},
            "recalculada": {k: _metrics(v) for k, v in reca.items()},
        },
    }


def main() -> int:
    doc = diagnose(load_rows())
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"fh={doc['fh']:.4f} fa={doc['fa']:.4f} n_fit={doc['n_fit']} n_eval={doc['n_eval']}")
    for version in ("original", "recalculada"):
        for market, m in doc["tabla"][version].items():
            print(f"{version:12s} {market:11s} pred={m['pred_mean']:.4f} obs={m['observed_rate']:.4f} "
                  f"brier={m['brier']:.5f} logloss={m['log_loss']:.5f} ece={m['ece']:.5f}")
    print(f"Escrito: {OUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
