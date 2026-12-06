#!/usr/bin/env python3
"""Recalibración lineal de la tasa de goles por equipo (λ) del modelo 2.0_2.1A (2026-12-05).

Problema medido: en `audit/iteracion_2_1a/PREDICCIONES_OOS.csv` la pendiente de goles reales
sobre λ es 1.3–1.5 (debería ser ~1). El modelo comprime λ hacia la media: al favorito que marca
mucho le da pocos goles y al débil que marca poco le da demasiados. Causa: contracción k=8 hacia
priors globales + mezcla aditiva 0.55·ataque + 0.45·concesión rival + mezcla de sede 0.75/0.25.

Corrección: λ' = c·prior + s·(λ − prior) (anclada en el prior de sede del estrato). `s` estira
la dispersión entre equipos y `c` corrige el nivel medio (el modelo infra-predice ~5 % de goles).
La forma multiplicativa ataque×defensa/prior se probó y sobre-corrige (pendiente 0.6): descartada.

Protocolo (sin fuga): filas CLUB/L20 sin roja en el objetivo, ordenadas por (kickoff, fixture);
se ajusta (s, c) por máxima verosimilitud Poisson en la primera mitad temporal y se evalúa en la
segunda (corte estricto: ningún kickoff compartido entre train y test). Escribe el JSON de evidencia y el CSV de predicciones OOS del modelo recalibrado,
que `tools/generate_calibration_artifact.py` usa para acreditar GOALS_FT.

Uso:
  PYTHONPATH=. .venv/bin/python tools/evaluate_goal_rate_recalibration.py
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import random
from datetime import datetime, timezone
from pathlib import Path

from bet_engine.modeling.calibration import expected_calibration_error
from bet_engine.modeling.distributions import (
    GOAL_RATE_RECALIBRATION,
    _resolve_prior,
    dixon_coles_joint_grid,
)

ROOT = Path(__file__).resolve().parent.parent
SOURCE_CSV = ROOT / "audit/iteracion_2_1a/PREDICCIONES_OOS.csv"
OUT_DIR = ROOT / "audit/iteracion_2_2_goal_rate"
OUT_JSON = OUT_DIR / "RECALIBRACION_LAMBDA.json"
OUT_CSV = OUT_DIR / "PREDICCIONES_OOS_RECALIBRADAS.csv"
S_GRID = [round(0.80 + 0.05 * i, 2) for i in range(29)]  # 0.80..2.20
C_GRID = [round(0.90 + 0.01 * i, 2) for i in range(21)]  # 0.90..1.10
SEED = 42
REPS = 2000


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _priors(stratum: str) -> tuple[float, float]:
    return _resolve_prior("goals", stratum, "HOME"), _resolve_prior("goals", stratum, "AWAY")


def load_rows() -> list[dict[str, str]]:
    with SOURCE_CSV.open(newline="", encoding="utf-8") as fh:
        rows = [
            r for r in csv.DictReader(fh)
            if r["window"] == "L20" and r["rc_target"] == "False" and r["stratum"] != "NATIONAL_TEAM"
        ]
    rows.sort(key=lambda r: (r["kickoff_utc"], int(r["fixture_id"])))
    return rows


def _team_pairs(rows: list[dict[str, str]]) -> list[tuple[float, float, float]]:
    out = []
    for r in rows:
        ph, pa = _priors(r["stratum"])
        out.append((float(r["lambda_home"]), float(r["hg"]), ph))
        out.append((float(r["lambda_away"]), float(r["ag"]), pa))
    return out


def _stretch(lam: float, prior: float, s: float, c: float) -> float:
    return max(0.05, c * prior + s * (lam - prior))


def _poisson_ll(lam: float, k: float) -> float:
    return k * math.log(lam) - lam - math.lgamma(k + 1)


def fit(rows: list[dict[str, str]]) -> tuple[float, float, float]:
    pairs = _team_pairs(rows)
    best = None
    for s in S_GRID:
        for c in C_GRID:
            ll = sum(_poisson_ll(_stretch(l, p, s, c), g) for l, g, p in pairs) / len(pairs)
            if best is None or ll > best[0]:
                best = (ll, s, c)
    assert best is not None
    return best[1], best[2], best[0]


def _match_probs(lh: float, la: float) -> tuple[float, float, float]:
    g = dixon_coles_joint_grid(lh, la, rho=-0.04, max_goals=12)
    n = len(g)
    p_o25 = sum(g[i][j] for i in range(n) for j in range(n) if i + j >= 3)
    p_h = sum(g[i][j] for i in range(n) for j in range(n) if i > j)
    p_d = sum(g[i][i] for i in range(n))
    return p_o25, p_h, p_d


def _bootstrap_ci(values: list[float]) -> tuple[float, float]:
    rng = random.Random(SEED)
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(REPS))
    return means[int(0.025 * (REPS - 1))], means[int(0.975 * (REPS - 1))]


def _quintiles(pairs: list[tuple[float, float]]) -> list[dict[str, float]]:
    pairs = sorted(pairs)
    n = len(pairs)
    out = []
    for i in range(5):
        seg = pairs[i * n // 5:(i + 1) * n // 5]
        out.append({"lambda_mean": round(sum(a for a, _ in seg) / len(seg), 4),
                    "goals_mean": round(sum(b for _, b in seg) / len(seg), 4), "n": len(seg)})
    return out


def _slope(pairs: list[tuple[float, float]]) -> float:
    mx = sum(a for a, _ in pairs) / len(pairs)
    my = sum(b for _, b in pairs) / len(pairs)
    return sum((a - mx) * (b - my) for a, b in pairs) / sum((a - mx) ** 2 for a, _ in pairs)


def evaluate(rows: list[dict[str, str]], s: float, c: float) -> tuple[dict, list[dict]]:
    team_ll, o25_brier, o25_ll, rps, b05, b15, preds, team_pairs = [], [], [], [], [], [], [], []
    for r in rows:
        ph, pa = _priors(r["stratum"])
        lh = _stretch(float(r["lambda_home"]), ph, s, c)
        la = _stretch(float(r["lambda_away"]), pa, s, c)
        hg, ag = float(r["hg"]), float(r["ag"])
        p_o25, p_h, p_d = _match_probs(lh, la)
        y = 1 if hg + ag >= 3 else 0
        o25_brier.append((p_o25 - y) ** 2)
        pc = min(1 - 1e-4, max(1e-4, p_o25))
        o25_ll.append(-(y * math.log(pc) + (1 - y) * math.log(1 - pc)))
        oh, od = float(hg > ag), float(hg == ag)
        rps.append(((p_h - oh) ** 2 + (p_h + p_d - oh - od) ** 2) / 2)
        team_ll.append(_poisson_ll(lh, hg) + _poisson_ll(la, ag))
        for lam, k in ((lh, hg), (la, ag)):
            b05.append(((1 - math.exp(-lam)) - (k >= 1)) ** 2)
            b15.append(((1 - math.exp(-lam) * (1 + lam)) - (k >= 2)) ** 2)
            team_pairs.append((lam, k))
        preds.append({"fixture_id": r["fixture_id"], "kickoff_utc": r["kickoff_utc"], "stratum": r["stratum"],
                      "lambda_home": round(lh, 6), "lambda_away": round(la, 6), "p_over_2_5": round(p_o25, 6),
                      "actual_o25": y, "team_ll": team_ll[-1], "brier_o25": o25_brier[-1]})
    n = len(rows)
    metrics = {
        "n_fixtures": n,
        "team_goals_poisson_ll_per_team": round(sum(team_ll) / (2 * n), 6),
        "team_over_0_5_brier": round(sum(b05) / len(b05), 6),
        "team_over_1_5_brier": round(sum(b15) / len(b15), 6),
        "over_2_5": {
            "brier": round(sum(o25_brier) / n, 6),
            "log_loss": round(sum(o25_ll) / n, 6),
            "ece_5bins": round(expected_calibration_error([(p["p_over_2_5"], p["actual_o25"]) for p in preds], 5) or 0.0, 6),
            "obs_rate": round(sum(p["actual_o25"] for p in preds) / n, 6),
        },
        "rps_1x2": round(sum(rps) / n, 6),
        "slope_goals_on_lambda": round(_slope(team_pairs), 4),
        "mean_lambda_minus_goals": round(sum(a - b for a, b in team_pairs) / len(team_pairs), 4),
        "quintiles": _quintiles(team_pairs),
    }
    return metrics, preds


def main() -> None:
    rows = load_rows()
    # Corte temporal estricto: todo partido con el kickoff de la frontera va a test, así
    # max(train.kickoff) < min(test.kickoff) aunque haya varios partidos a la misma hora.
    boundary = rows[len(rows) // 2]["kickoff_utc"]
    train = [r for r in rows if r["kickoff_utc"] < boundary]
    test = [r for r in rows if r["kickoff_utc"] >= boundary]
    s, c, train_ll = fit(train)
    base_metrics, base_preds = evaluate(test, 1.0, 1.0)
    new_metrics, new_preds = evaluate(test, s, c)
    ll_gain = [n["team_ll"] - b["team_ll"] for n, b in zip(new_preds, base_preds)]
    brier_gain = [b["brier_o25"] - n["brier_o25"] for n, b in zip(new_preds, base_preds)]
    ll_lo, ll_hi = _bootstrap_ci(ll_gain)
    br_lo, br_hi = _bootstrap_ci(brier_gain)
    configured = (GOAL_RATE_RECALIBRATION["stretch"], GOAL_RATE_RECALIBRATION["level"])
    doc = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "generator_command": "PYTHONPATH=. .venv/bin/python tools/evaluate_goal_rate_recalibration.py",
        "source": {"path": str(SOURCE_CSV.relative_to(ROOT)), "sha256": _sha256(SOURCE_CSV)},
        "filter": "window=L20, rc_target=False, stratum!=NATIONAL_TEAM, orden (kickoff_utc, fixture_id)",
        "split": {"train_n": len(train), "test_n": len(test),
                  "train_end_utc": train[-1]["kickoff_utc"], "test_start_utc": test[0]["kickoff_utc"],
                  "test_end_utc": test[-1]["kickoff_utc"]},
        "formula": "lambda' = level*prior_sede + stretch*(lambda - prior_sede), min 0.05",
        "fit_train": {"stretch": s, "level": c, "poisson_ll_per_team": round(train_ll, 6)},
        "configured_in_distributions": {"stretch": configured[0], "level": configured[1]},
        "configured_matches_fit": configured == (s, c),
        "test_baseline": base_metrics,
        "test_recalibrated": new_metrics,
        "paired_bootstrap_test": {
            "team_ll_gain_per_match_mean": round(sum(ll_gain) / len(ll_gain), 6),
            "team_ll_gain_ci95": [round(ll_lo, 6), round(ll_hi, 6)],
            "over_2_5_brier_gain_mean": round(sum(brier_gain) / len(brier_gain), 6),
            "over_2_5_brier_gain_ci95": [round(br_lo, 6), round(br_hi, 6)],
            "seed": SEED, "replicates": REPS,
        },
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
        cols = ["fixture_id", "kickoff_utc", "stratum", "lambda_home", "lambda_away", "p_over_2_5", "actual_o25"]
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(new_preds)
    print(f"Escrito: {OUT_JSON}\nEscrito: {OUT_CSV}")
    print(f"  ajuste train (n={len(train)}): stretch={s} level={c} · configurado={configured}")
    for name, m in (("baseline", base_metrics), ("recalibrado", new_metrics)):
        print(f"  test {name:11s} ll={m['team_goals_poisson_ll_per_team']} o25 brier={m['over_2_5']['brier']} "
              f"ece={m['over_2_5']['ece_5bins']} rps={m['rps_1x2']} pendiente={m['slope_goals_on_lambda']}")
    pb = doc["paired_bootstrap_test"]
    print(f"  ganancia ll/partido={pb['team_ll_gain_per_match_mean']} IC95={pb['team_ll_gain_ci95']} · "
          f"ganancia Brier o2.5={pb['over_2_5_brier_gain_mean']} IC95={pb['over_2_5_brier_gain_ci95']}")
    if not doc["configured_matches_fit"]:
        raise SystemExit("GOAL_RATE_RECALIBRATION no coincide con el ajuste: actualiza distributions.py")


if __name__ == "__main__":
    main()
