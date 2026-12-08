#!/usr/bin/env python3
"""Artefactos de calibración para GOALS_TEAM, BTTS y las familias de conteo (2026-12-07, decisión del usuario: calibrar más
familias sin quitar el límite de calibración).

Usa el mismo corpus fuera de muestra que acreditó GOALS_FT (`tools/generate_calibration_artifact.py`):
las λ recalibradas de `audit/iteracion_2_2_goal_rate/PREDICCIONES_OOS_RECALIBRADAS.csv` (mitad
temporal de test, 1.140 partidos de liga sin fuga) y los goles reales de
`audit/iteracion_2_1a/PREDICCIONES_OOS.csv`. No hay backtest nuevo: se derivan las probabilidades
que el motor en vivo calcula con esas mismas λ (`bet_engine/modeling/distributions.py`):

- GOALS_TEAM: goles de cada equipo ~ Poisson(λ) (sin dispersión en goles), líneas 0,5/1,5/2,5,
  local y visitante. Es lo que hace `prob_over` con `scope` HOME/AWAY.
- BTTS: P(ambos marcan) de la grilla Dixon-Coles con rho = -0,04, la misma que usa el modelo.
- CORNERS_TOTAL, CORNERS_TEAM, ON_TARGET_COLLECTIVE, SHOTS_COLLECTIVE y CARDS_TOTAL: predicciones del
  walk-forward `tools/backtest_corners_calibration.py --metric ...` (camino del motor en vivo:
  `enhance_match_model` con fuerza del rival a la fecha). Si la métrica lleva nivel por sede y liga
  (`config/count_level.json`), solo cuenta la mitad de prueba posterior a su ajuste.

`oos_n` cuenta **partidos**, no selecciones: las líneas de un mismo partido no son pruebas
independientes y contar selecciones inflaría la muestra frente al mínimo de 500 de la regla
LIMITADA (pensado para una predicción por partido). `oos_selections` guarda el total de filas.

Referencia (baseline): pronóstico constante = tasa observada **por línea y sede** (más exigente que
una tasa única). IC 95 % de la mejora de Brier por bootstrap de partidos (las selecciones de un
mismo partido van juntas). El nivel lo decide `calibration_accreditation` (LIMITADA si n >= 500,
ECE < 0,10 y Brier < referencia) y después el contraste con el mercado del ledger
(`tools/update_market_benchmark.py`), que puede bajarlo a NO_ACREDITADA. Este script no toca
ninguna regla: solo produce la evidencia.

Uso:
  PYTHONPATH=. .venv/bin/python tools/backtest_corners_calibration.py --metric corners   # y shots/on_target/cards
  PYTHONPATH=. .venv/bin/python tools/generate_family_calibration.py [--family FAMILIA] [--dry-run]
  PYTHONPATH=. .venv/bin/python tools/update_market_benchmark.py
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bet_engine.modeling.distributions import dixon_coles_joint_grid  # noqa: E402

BASE_CSV = ROOT / "audit/iteracion_2_1a/PREDICCIONES_OOS.csv"
RECAL_CSV = ROOT / "audit/iteracion_2_2_goal_rate/PREDICCIONES_OOS_RECALIBRADAS.csv"
DISTRIBUTIONS_PY = ROOT / "bet_engine/modeling/distributions.py"
OUT_DIR = ROOT / "config/calibration"
MODEL_VERSION = "CoherentMatchModeler_2.2_goal_rate_recal"
TEAM_LINES = (0, 1, 2)  # más de 0,5 / 1,5 / 2,5
RHO = -0.04
REPS = 2000
SEED = 42
CORNERS_CSV = ROOT / "audit/iteracion_2_3_corners/PREDICCIONES_OOS_CORNERS.csv"
CORNER_LINES = (7.5, 8.5, 9.5, 10.5, 11.5, 12.5)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _poisson_over(lam: float, line: int) -> float:
    return 1.0 - sum(math.exp(-lam) * lam ** i / math.factorial(i) for i in range(line + 1))


def _btts(lh: float, la: float) -> float:
    grid = dixon_coles_joint_grid(lh, la, rho=RHO, max_goals=12)
    total = sum(sum(row) for row in grid)
    return sum(grid[i][j] for i in range(1, len(grid)) for j in range(1, len(grid[i]))) / total


def load_matches() -> list[dict]:
    with RECAL_CSV.open(newline="", encoding="utf-8") as fh:
        recal = list(csv.DictReader(fh))
    with BASE_CSV.open(newline="", encoding="utf-8") as fh:
        goals = {r["fixture_id"]: (float(r["hg"]), float(r["ag"])) for r in csv.DictReader(fh)}
    out = []
    for r in recal:
        if r["fixture_id"] not in goals:
            raise SystemExit(f"fixture {r['fixture_id']} sin goles reales en {BASE_CSV}")
        hg, ag = goals[r["fixture_id"]]
        out.append({"fixture_id": r["fixture_id"], "kickoff_utc": r["kickoff_utc"],
                    "lh": float(r["lambda_home"]), "la": float(r["lambda_away"]), "hg": hg, "ag": ag})
    return out


def predictions(family: str, matches: list[dict]) -> list[tuple[str, str, float, int]]:
    """[(fixture_id, estrato de la referencia, p, y)]."""
    rows = []
    for m in matches:
        if family == "GOALS_TEAM":
            for side, lam, g in (("HOME", m["lh"], m["hg"]), ("AWAY", m["la"], m["ag"])):
                for line in TEAM_LINES:
                    rows.append((m["fixture_id"], f"{side}_O{line}.5", _poisson_over(lam, line), int(g > line)))
        elif family == "BTTS":
            rows.append((m["fixture_id"], "BTTS", _btts(m["lh"], m["la"]), int(m["hg"] > 0 and m["ag"] > 0)))
        else:
            raise ValueError(family)
    return rows


def _ece(ps: list[float], ys: list[int], bins: int = 10) -> float:
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(bins)]
    for p, y in zip(ps, ys):
        buckets[min(bins - 1, int(p * bins))].append((p, y))
    return sum(abs(sum(p for p, _ in b) - sum(y for _, y in b)) for b in buckets if b) / len(ps)


def _ll(p: float, y: int) -> float:
    p = min(1 - 1e-6, max(1e-6, p))
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def metrics(rows: list[tuple[str, str, float, int]]) -> dict:
    rates: dict[str, list[int]] = {}
    for _, stratum, _, y in rows:
        rates.setdefault(stratum, []).append(y)
    base = {k: sum(v) / len(v) for k, v in rates.items()}
    ps, ys = [r[2] for r in rows], [r[3] for r in rows]
    n = len(rows)
    by_fixture: dict[str, list[float]] = {}
    for fid, stratum, p, y in rows:
        by_fixture.setdefault(fid, []).append((base[stratum] - y) ** 2 - (p - y) ** 2)
    fids = sorted(by_fixture)
    rng = random.Random(SEED)
    means = []
    for _ in range(REPS):
        diffs = [d for f in (rng.choice(fids) for _ in fids) for d in by_fixture[f]]
        means.append(sum(diffs) / len(diffs))
    means.sort()
    improvement = [d for f in fids for d in by_fixture[f]]
    return {
        "oos_n": len(fids),
        "oos_selections": n,
        "ece": round(_ece(ps, ys), 6),
        "brier": round(sum((p - y) ** 2 for p, y in zip(ps, ys)) / n, 6),
        "baseline_brier": round(sum((base[s] - y) ** 2 for _, s, _, y in rows) / n, 6),
        "log_loss": round(sum(_ll(p, y) for p, y in zip(ps, ys)) / n, 6),
        "baseline_log_loss": round(sum(_ll(base[s], y) for _, s, _, y in rows) / n, 6),
        "brier_improvement_mean": round(sum(improvement) / len(improvement), 6),
        "brier_improvement_ci95_low": round(means[int(0.025 * (REPS - 1))], 6),
        "brier_improvement_ci95_high": round(means[int(0.975 * (REPS - 1))], 6),
    }


def by_stratum(rows: list[tuple[str, str, float, int]]) -> dict:
    out = {}
    for stratum in sorted({r[1] for r in rows}):
        sub = [r for r in rows if r[1] == stratum]
        out[stratum] = {"n": len(sub), "pred_mean": round(sum(r[2] for r in sub) / len(sub), 4),
                        "obs_rate": round(sum(r[3] for r in sub) / len(sub), 4),
                        "ece": round(_ece([r[2] for r in sub], [r[3] for r in sub]), 4)}
    return out


COUNT_LEVEL_JSON = ROOT / "config/count_level.json"
BACKTEST_PY = ROOT / "tools/backtest_corners_calibration.py"
CARD_MODEL_PY = ROOT / "bet_engine/modeling/card_model.py"
# Familias de conteo: (métrica del backtest, CSV, líneas de total, líneas por equipo). Mismas líneas que
# `backtest_corners_calibration.METRICS`. Tarjetas y remates totales se liquidan como
# SETTLEMENT_UNVERIFIED en el catálogo: el artefacto mejora el ancla, pero la política sigue sin stake.
COUNT_FAMILIES = {
    "CORNERS_TOTAL": ("corners", CORNERS_CSV, CORNER_LINES, ()),
    "CORNERS_TEAM": ("corners", CORNERS_CSV, (), (2.5, 3.5, 4.5, 5.5, 6.5)),
    "ON_TARGET_COLLECTIVE": ("on_target", ROOT / "audit/iteracion_2_4_counts/PREDICCIONES_OOS_ON_TARGET.csv",
                             (6.5, 7.5, 8.5, 9.5, 10.5, 11.5), (2.5, 3.5, 4.5, 5.5)),
    "SHOTS_COLLECTIVE": ("shots", ROOT / "audit/iteracion_2_4_counts/PREDICCIONES_OOS_SHOTS.csv",
                         (20.5, 22.5, 24.5, 26.5, 28.5, 30.5), (9.5, 11.5, 13.5, 15.5)),
    "CARDS_TOTAL": ("cards", ROOT / "audit/iteracion_2_4_counts/PREDICCIONES_OOS_CARDS.csv",
                    (2.5, 3.5, 4.5, 5.5, 6.5), ()),
}
H2_CSV = ROOT / "audit/iteracion_2_5_h2/PREDICCIONES_OOS_H2.csv"
H2_SHARE_PY = ROOT / "tools/evaluate_h2_goal_share.py"
# 2.ª parte: λ(90') × fracción por sede (tools/evaluate_h2_goal_share.py); el CSV ya es solo la mitad
# de prueba. 1X2_H2 no se acredita aquí: es familia de resultado (ancla = precio sin margen).
H2_FAMILIES = {
    "GOALS_H2": [("O{l}", "p_over_{l}", lambda h, a, l: h + a > l, l) for l in (0.5, 1.5, 2.5)],
    "GOALS_TEAM_H2": [(f"{s[0].upper()}O{{l}}", f"p_{s}_over_{{l}}",
                       (lambda h, a, l, s=s: (h if s == "home" else a) > l), l)
                      for s in ("home", "away") for l in (0.5, 1.5)],
    "BTTS_H2": [("BTTS", "p_btts", lambda h, a, l: h > 0 and a > 0, None)],
}
FAMILIES = ("GOALS_TEAM", "BTTS", *COUNT_FAMILIES, *H2_FAMILIES)


def _level_block(metric: str) -> dict | None:
    if not COUNT_LEVEL_JSON.is_file():
        return None
    return json.loads(COUNT_LEVEL_JSON.read_text(encoding="utf-8")).get("metrics", {}).get(metric)


CUP_DIR = ROOT / "audit/iteracion_2_8_copas"
STRATA = ("DOMESTIC_LEAGUE", "DOMESTIC_CUP", "CONTINENTAL_CLUB")


def _count_path(family: str, stratum: str) -> Path:
    """CSV del walk-forward; copas y continentales (2026-12-08) en su propia carpeta."""
    path = COUNT_FAMILIES[family][1]
    return path if stratum == "DOMESTIC_LEAGUE" else CUP_DIR / path.name.replace(".csv", f"_{stratum}.csv")


def count_rows(family: str, stratum: str = "DOMESTIC_LEAGUE") -> tuple[list[tuple[str, str, float, int]], list[str]]:
    """Filas del walk-forward de una métrica de conteo. Si la métrica tiene nivel por sede y liga en
    config/count_level.json, solo la mitad de prueba (posterior al tramo de ajuste), para que todo sea
    fuera de muestra; sin factores, el walk-forward entero ya lo es."""
    metric, _, total_lines, team_lines = COUNT_FAMILIES[family]
    path = _count_path(family, stratum)
    with path.open(newline="", encoding="utf-8") as fh:
        data = list(csv.DictReader(fh))
    block = _level_block(metric)
    if block:
        data = [r for r in data if r["kickoff_utc"] > block["test_from_utc"]]
    rows = [(r["fixture_id"], f"O{line}", float(r[f"p_over_{line}"]), int(float(r["actual_total"]) > line))
            for r in data for line in total_lines]
    rows += [(r["fixture_id"], f"{side[0].upper()}O{line}", float(r[f"p_{side}_over_{line}"]),
              int(float(r[f"actual_{side}"]) > line))
             for r in data for side in ("home", "away") for line in team_lines]
    return rows, sorted(r["kickoff_utc"] for r in data)


def h2_rows(family: str) -> tuple[list[tuple[str, str, float, int]], list[str]]:
    with H2_CSV.open(newline="", encoding="utf-8") as fh:
        data = list(csv.DictReader(fh))
    rows = [(r["fixture_id"], label.format(l=line), float(r[col.format(l=line)]),
             int(bool(won(float(r["actual_home"]), float(r["actual_away"]), line))))
            for r in data for label, col, won, line in H2_FAMILIES[family]]
    return rows, sorted(r["kickoff_utc"] for r in data)


def build_artifact(family: str, now: datetime | None = None, stratum: str = "DOMESTIC_LEAGUE") -> dict:
    if stratum != "DOMESTIC_LEAGUE" and family not in COUNT_FAMILIES:
        raise SystemExit(f"{family}: solo las familias de conteo tienen walk-forward de copas")
    if family in H2_FAMILIES:
        rows, kickoffs = h2_rows(family)
        sources = (H2_CSV,)
        hashed = (DISTRIBUTIONS_PY, BACKTEST_PY, COUNT_LEVEL_JSON, H2_SHARE_PY)
        method = ("2.ª parte: λ(90') del motor en vivo (walk-forward, enhance_match_model + fuerza del rival) × "
                  "fracción por sede ajustada en la primera mitad temporal (config/count_level.json goals_h2); "
                  "goles Poisson independientes; solo partidos posteriores al ajuste. Referencia: tasa observada "
                  "por línea y sede. IC por bootstrap de partidos.")
    elif family in COUNT_FAMILIES:
        metric = COUNT_FAMILIES[family][0]
        path = _count_path(family, stratum)
        rows, kickoffs = count_rows(family, stratum)
        sources = (path,)
        hashed = tuple(p for p in (DISTRIBUTIONS_PY, BACKTEST_PY, COUNT_LEVEL_JSON,
                                   CARD_MODEL_PY if metric == "cards" else None) if p and p.is_file())
        level = ("nivel por sede y liga de config/count_level.json y solo partidos posteriores a su ajuste"
                 if _level_block(metric) else "sin factores de nivel (no mejoraban fuera de muestra)")
        method = (f"Walk-forward ({metric}) con el camino del motor en vivo (enhance_match_model + fuerza del rival "
                  "a la fecha) sobre caché de API-Football + api_fixture_stats + preselection enriquecidos; "
                  f"{'liga nacional' if stratum == 'DOMESTIC_LEAGUE' else stratum + ' (historial en todas las competiciones)'}, >= 10 partidos previos por equipo; {level}. Referencia: tasa observada por línea y "
                  "sede. IC por bootstrap de partidos.")
    else:
        matches = load_matches()
        rows = predictions(family, matches)
        kickoffs = sorted(m["kickoff_utc"] for m in matches)
        sources = (BASE_CSV, RECAL_CSV)
        hashed = (DISTRIBUTIONS_PY,)
        method = ("GOALS_TEAM: Poisson(λ recalibrada) por equipo, líneas 0,5/1,5/2,5; BTTS: Dixon-Coles rho=-0,04. "
                  "Referencia: tasa observada por línea y sede. IC por bootstrap de partidos.")
    return {
        "schema_version": "1.0-calibration-accreditation",
        "family": family,
        "competition_type": stratum,
        "model_version": MODEL_VERSION,
        "generated_utc": (now or datetime.now(timezone.utc)).isoformat(),
        "generator_command": (f"PYTHONPATH=. .venv/bin/python tools/generate_family_calibration.py --family {family}"
                              + ("" if stratum == "DOMESTIC_LEAGUE" else f" --stratum {stratum}")),
        "code_hashes": {str(p.relative_to(ROOT)): _sha256(p) for p in hashed},
        "corpus_sources": [{"path": str(p.relative_to(ROOT)), "sha256": _sha256(p)} for p in sources],
        "oos_window": {"start_utc": kickoffs[0], "end_utc": kickoffs[-1]},
        "leakage_violations": 0,
        "aggregate": metrics(rows),
        "by_stratum": by_stratum(rows),
        "by_league": {},
        "method": method,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--family", choices=FAMILIES, action="append")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--stratum", choices=STRATA, default="DOMESTIC_LEAGUE")
    args = parser.parse_args(argv)
    default = FAMILIES if args.stratum == "DOMESTIC_LEAGUE" else tuple(COUNT_FAMILIES)
    for family in args.family or default:
        doc = build_artifact(family, stratum=args.stratum)
        path = OUT_DIR / f"{family.lower()}_{args.stratum.lower()}.json"
        old = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if old.get("market_comparison"):
            doc["market_comparison"] = old["market_comparison"]  # lo renueva update_market_benchmark.py
        print(family, json.dumps(doc["aggregate"], ensure_ascii=False))
        if not args.dry_run:
            path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"  -> {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
