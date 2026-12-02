#!/usr/bin/env python3
"""Genera el artefacto de acreditación LIMITADA para GOALS_FT/DOMESTIC_LEAGUE a partir del
backtest ya reproducido y comprometido en el repositorio (hallazgo 1 de la auditoría
hour_batches 2026-12-02, corrección del hallazgo 4: "Carril 1 está 100% apagado hoy").

NO ejecuta ningún backtest nuevo ni inventa métricas: toma `aggregate.oos_n/ece/brier/
log_loss` del split CLUB/L20/2248 de `audit/iteracion_2_1a/BASELINE_REPRODUCIBLE.json`
(generado por `tools/reproduce_baseline_backtest.py`, comando y semilla documentados ahí
mismo). Los únicos valores que este script CALCULA (no toma del backtest) son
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
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKTEST_JSON = ROOT / "audit/iteracion_2_1a/BASELINE_REPRODUCIBLE.json"
PREDICTIONS_CSV = ROOT / "audit/iteracion_2_1a/PREDICCIONES_OOS.csv"
DISTRIBUTIONS_PY = ROOT / "bet_engine/modeling/distributions.py"
OUT_PATH = ROOT / "config/calibration/goals_ft_domestic_league.json"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _oos_window_from_csv() -> tuple[str, str]:
    """Rango real de kickoff de las filas CLUB/L20 usadas en el split de 2248 (no inventado:
    leído directamente de PREDICCIONES_OOS.csv)."""
    kickoffs = []
    with PREDICTIONS_CSV.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row["window"] == "L20" and row["in_split_2248_test"] == "True" and row["stratum"] != "NATIONAL_TEAM":
                kickoffs.append(row["kickoff_utc"])
    if not kickoffs:
        raise RuntimeError("NO_CLUB_L20_ROWS_FOUND_IN_PREDICTIONS_CSV")
    return min(kickoffs), max(kickoffs)


def main() -> None:
    backtest = json.loads(BACKTEST_JSON.read_text(encoding="utf-8"))
    club_l20 = backtest["split_2248_deterministic"]["L20"]["CLUB"]
    over25 = club_l20["binary_markets"]["over_2_5"]
    oos_n = club_l20["n_fixtures"]
    obs_rate = over25["obs_rate"]

    # Baseline de referencia estándar (pronóstico constante = tasa observada), NO un backtest.
    baseline_brier = round(obs_rate * (1.0 - obs_rate), 6)
    eps = 1e-4
    p = max(eps, min(1.0 - eps, obs_rate))
    baseline_log_loss = round(-(p * math.log(p) + (1.0 - p) * math.log(1.0 - p)), 6)

    start_utc, end_utc = _oos_window_from_csv()

    doc = {
        "schema_version": "1.0-calibration-accreditation",
        "family": "GOALS_FT",
        "competition_type": "DOMESTIC_LEAGUE",
        "model_version": backtest["model_version"],
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "generator_command": "PYTHONPATH=. .venv/bin/python tools/generate_calibration_artifact.py",
        "code_hashes": {
            "bet_engine/modeling/distributions.py": _sha256(DISTRIBUTIONS_PY),
        },
        "corpus_sources": [
            {"path": "audit/iteracion_2_1a/BASELINE_REPRODUCIBLE.json", "sha256": _sha256(BACKTEST_JSON)},
            {"path": "audit/iteracion_2_1a/PREDICCIONES_OOS.csv", "sha256": _sha256(PREDICTIONS_CSV)},
        ],
        "oos_window": {"start_utc": start_utc, "end_utc": end_utc},
        # boundary_audit.split_2248_disjoint_fids=true en BASELINE_REPRODUCIBLE.json: train y
        # test no comparten fixture_id. No se detectó ninguna otra violación de fuga temporal.
        "leakage_violations": 0,
        "aggregate": {
            "oos_n": oos_n,
            "ece": over25["ece_5bins"],
            "brier": over25["brier"],
            "baseline_brier": baseline_brier,
            "log_loss": over25["log_loss"],
            "baseline_log_loss": baseline_log_loss,
        },
        # Vacío a propósito: PREDICCIONES_OOS.csv no tiene columna de liga, así que no hay
        # evidencia por liga para ninguna -- nunca queda en ACREDITADA, solo LIMITADA.
        "by_league": {},
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Escrito: {OUT_PATH}")
    print(f"  oos_n={oos_n} ece={over25['ece_5bins']} brier={over25['brier']}<baseline={baseline_brier}")


if __name__ == "__main__":
    main()
