#!/usr/bin/env python3
"""Goles de la 2.ª parte: λ(2.ª) = λ(90') × fracción por sede (2026-12-07).

Los mercados de 2.ª parte (total, por equipo, 1X2, doble oportunidad, ganador sin empate y ambos
marcan) no tenían modelo. Se compararon tres formas de obtener λ de la 2.ª parte de cada equipo con
el camino del motor en vivo (`tools/backtest_corners_calibration.py`, ~1.070 partidos de liga):

- resta: λ(90') − λ(1.ª), la que usan los derivados `gd_*`/`md_*`;
- directo: una familia GOALS_H2 estimada como las demás sobre `goals_h2`;
- fracción: λ(90') del motor (ya recalibrada) × fracción de 2.ª parte por sede.

En la mitad de prueba ganó la fracción en todo (Brier O/U 0,1890 vs 0,1924 resta y 0,1983 directo;
1X2 0,6429 vs 0,6520 / 0,6541; ambos marcan 0,1945 vs 0,1966 / 0,2041). La resta sobrestimaba la 2.ª
parte del visitante (0,76 vs 0,66 reales); el directo es ruidoso (la muestra por mitad es pequeña).

Protocolo (sin fuga): walk-forward con la familia GOALS_FT y los goles reales de la 2.ª parte; corte
en la mediana del inicio; fracción local = Σ goles 2.ª local / Σ λ(90') local en entrenamiento (igual
visitante); Brier medio de la mitad de prueba (O/U 0,5/1,5/2,5 del partido, 0,5/1,5 por equipo, 1X2 y
ambos marcan) frente a la resta. Solo se escribe si mejora.

Escribe `metrics.goals_h2` en `config/count_level.json` (lo lee `distributions.h2_goal_lambdas`), las
predicciones de prueba en `audit/iteracion_2_5_h2/PREDICCIONES_OOS_H2.csv` (para el artefacto de
calibración) y la evidencia en `audit/iteracion_2_5_h2/FRACCION_H2.json`.

Uso:
  PYTHONPATH=. .venv/bin/python tools/evaluate_h2_goal_share.py [--dry-run]
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import backtest_corners_calibration as bc  # noqa: E402

OUT_CONFIG = ROOT / "config/count_level.json"
EVIDENCE_DIR = ROOT / "audit/iteracion_2_5_h2"
OUT_CSV = EVIDENCE_DIR / "PREDICCIONES_OOS_H2.csv"
TOTAL_LINES = (0.5, 1.5, 2.5)
TEAM_LINES = (0.5, 1.5)


def _rows(family: str) -> dict[int, dict]:
    bc.METRICS["goals_h2"] = {"family": family, "total": (), "team": (), "csv": None}
    try:
        rows, _ = bc.run(metric="goals_h2")
    finally:
        bc.METRICS.pop("goals_h2", None)
    return {r["fixture_id"]: r for r in rows}


def _pois(lam: float, n: int = 10) -> list[float]:
    return [math.exp(-lam) * lam ** k / math.factorial(k) for k in range(n + 1)]


def probabilities(lh: float, la: float) -> dict[str, float]:
    """Mercados de 2.ª parte con goles independientes Poisson(λ local) × Poisson(λ visitante)."""
    ph, pa = _pois(lh), _pois(la)
    n = len(ph)
    out = {}
    for line in TOTAL_LINES:
        out[f"p_over_{line}"] = sum(ph[i] * pa[j] for i in range(n) for j in range(n) if i + j > line)
    for side, pmf in (("home", ph), ("away", pa)):
        for line in TEAM_LINES:
            out[f"p_{side}_over_{line}"] = sum(p for k, p in enumerate(pmf) if k > line)
    out["p_home_win"] = sum(ph[i] * pa[j] for i in range(n) for j in range(n) if i > j)
    out["p_draw"] = sum(ph[i] * pa[i] for i in range(n))
    out["p_away_win"] = 1.0 - out["p_home_win"] - out["p_draw"]
    out["p_btts"] = (1.0 - ph[0]) * (1.0 - pa[0])
    return {k: round(v, 6) for k, v in out.items()}


def outcomes(h: float, a: float) -> dict[str, int]:
    out = {f"p_over_{line}": int(h + a > line) for line in TOTAL_LINES}
    out.update({f"p_home_over_{line}": int(h > line) for line in TEAM_LINES})
    out.update({f"p_away_over_{line}": int(a > line) for line in TEAM_LINES})
    out.update({"p_home_win": int(h > a), "p_draw": int(h == a), "p_away_win": int(h < a), "p_btts": int(h > 0 and a > 0)})
    return out


def score(rows: list[dict]) -> dict:
    keys = list(outcomes(0, 0))
    br = {k: sum((r[k] - outcomes(r["actual_home"], r["actual_away"])[k]) ** 2 for r in rows) / len(rows) for k in keys}
    ou = [k for k in keys if "_over_" in k]
    return {"n": len(rows), "brier_ou": round(sum(br[k] for k in ou) / len(ou), 6),
            "brier_1x2": round(br["p_home_win"] + br["p_draw"] + br["p_away_win"], 6),
            "brier_btts": round(br["p_btts"], 6),
            "pred_home": round(sum(r["lambda_home"] for r in rows) / len(rows), 3),
            "pred_away": round(sum(r["lambda_away"] for r in rows) / len(rows), 3),
            "real_home": round(sum(r["actual_home"] for r in rows) / len(rows), 3),
            "real_away": round(sum(r["actual_away"] for r in rows) / len(rows), 3)}


def _with(base: dict, lh: float, la: float) -> dict:
    return {"fixture_id": base["fixture_id"], "kickoff_utc": base["kickoff_utc"], "league_id": base["league_id"],
            "lambda_home": round(lh, 6), "lambda_away": round(la, 6),
            "actual_home": base["actual_home"], "actual_away": base["actual_away"], **probabilities(lh, la)}


def evaluate() -> tuple[dict, list[dict]]:
    ft, h1 = _rows("GOALS_FT"), _rows("GOALS_H1")
    ids = sorted(set(ft) & set(h1), key=lambda k: ft[k]["kickoff_utc"])
    cut = ft[ids[len(ids) // 2]]["kickoff_utc"]
    train = [ft[k] for k in ids if ft[k]["kickoff_utc"] < cut]
    test = [k for k in ids if ft[k]["kickoff_utc"] > cut]
    home = round(sum(r["actual_home"] for r in train) / sum(r["lambda_home"] for r in train), 4)
    away = round(sum(r["actual_away"] for r in train) / sum(r["lambda_away"] for r in train), 4)
    share = [_with(ft[k], ft[k]["lambda_home"] * home, ft[k]["lambda_away"] * away) for k in test]
    diff = [_with(ft[k], max(0.05, ft[k]["lambda_home"] - h1[k]["lambda_home"]),
                  max(0.05, ft[k]["lambda_away"] - h1[k]["lambda_away"])) for k in test]
    s_share, s_diff = score(share), score(diff)
    better = all(s_share[k] < s_diff[k] for k in ("brier_ou", "brier_1x2", "brier_btts"))
    return ({"cut_utc": cut, "n_train": len(train), "home": home, "away": away,
             "test_share": s_share, "test_resta": s_diff, "improves_out_of_sample": better}, share)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    ev, rows = evaluate()
    s, d = ev["test_share"], ev["test_resta"]
    print(f"goals_h2: corte {ev['cut_utc'][:10]} · local x{ev['home']} visitante x{ev['away']} de λ(90') · "
          f"prueba {s['n']} partidos · O/U {d['brier_ou']} -> {s['brier_ou']} · 1X2 {d['brier_1x2']} -> "
          f"{s['brier_1x2']} · BTTS {d['brier_btts']} -> {s['brier_btts']} · λ {s['pred_home']}/{s['pred_away']} "
          f"(real {s['real_home']}/{s['real_away']})")
    if args.dry_run:
        return 0
    now = datetime.now(timezone.utc).isoformat()
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / "FRACCION_H2.json").write_text(
        json.dumps({"generated_utc": now, **ev}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    config = json.loads(OUT_CONFIG.read_text(encoding="utf-8")) if OUT_CONFIG.is_file() else {
        "schema_version": "1.0-count-level", "metrics": {}}
    if ev["improves_out_of_sample"]:
        config["metrics"]["goals_h2"] = {
            "home": ev["home"], "away": ev["away"], "leagues": {}, "basis": "GOALS_FT_LAMBDA",
            "n_train": ev["n_train"], "train_until_utc": ev["cut_utc"], "test_from_utc": ev["cut_utc"],
            "generated_utc": now, "generator_command": "PYTHONPATH=. .venv/bin/python tools/evaluate_h2_goal_share.py"}
        print("  -> se escribe")
    else:
        config["metrics"].pop("goals_h2", None)
        print("  -> no mejora a la resta: sin fracción (se usa λ(90') − λ(1.ª))")
    OUT_CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
