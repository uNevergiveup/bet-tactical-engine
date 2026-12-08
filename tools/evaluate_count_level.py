#!/usr/bin/env python3
"""Ajusta y comprueba el nivel por sede y liga de las métricas de conteo (2026-12-07).

Problema medido con el camino del motor en vivo (`tools/backtest_corners_calibration.py`, ~1.060
partidos por métrica): el estimador encoge cada equipo hacia un prior común y reparte mal la sede.
Córners: local 5,51 predichos / 5,91 reales, visitante 4,91 / 4,52; remates: local 14,3 / 16,0 y
total 27,2 / 28,5; tiros a puerta: local 4,8 / 5,2. Además en ligas de muchos córners (Brasil A/B,
Noruega) se quedaba corto. Eso infla los "Menos de" y desordena los mercados por equipo. Lo mismo
se comprueba en tarjetas (amarilla 1 + roja 2, como Bwin).

Protocolo por métrica (sin fuga):
1. Backtest sin factores (`COUNT_LEVEL_OVERRIDE` sin la métrica).
2. Corte en la mediana del inicio. Entrenamiento: antes; prueba: estrictamente después.
3. En entrenamiento: factor local = Σ reales local / Σ λ local; visitante igual. Sobre las λ ya
   corregidas, ajuste por liga f = 1 + w·(Σ reales / Σ predichos − 1), w = n / (n + K), K = 50, solo
   ligas con n >= MIN_LEAGUE_N.
4. Backtest con los factores y Brier medio de la mitad de prueba (líneas de total y de equipo). La
   métrica solo se escribe si mejora frente al modelo sin factores; si no, se deja como estaba.

Escribe `config/count_level.json` (lo leen `distributions.count_level_factors` y `card_model`) y la
evidencia en `audit/iteracion_2_4_counts/NIVEL_<METRICA>.json`.

Uso:
  PYTHONPATH=. .venv/bin/python tools/evaluate_count_level.py [--metric corners ...] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import backtest_corners_calibration as bc  # noqa: E402
from bet_engine.modeling import distributions  # noqa: E402

K = 50.0
MIN_LEAGUE_N = 20
OUT_CONFIG = ROOT / "config/count_level.json"
EVIDENCE_DIR = ROOT / "audit/iteracion_2_4_counts"


def _current() -> dict:
    return json.loads(OUT_CONFIG.read_text(encoding="utf-8")) if OUT_CONFIG.is_file() else {
        "schema_version": "1.0-count-level", "metrics": {}}


def run_with(metric: str, block: dict | None) -> list[dict]:
    """Backtest de `metric` con su bloque de factores (None = sin factores); el resto, como en el fichero."""
    table = {m: {"home": b["home"], "away": b["away"],
                 "leagues": {int(k): v["factor"] for k, v in b.get("leagues", {}).items()}}
             for m, b in _current()["metrics"].items() if m != metric}
    if block:
        table[metric] = {"home": block["home"], "away": block["away"],
                         "leagues": {int(k): v["factor"] for k, v in block["leagues"].items()}}
    distributions.COUNT_LEVEL_OVERRIDE = table
    try:
        rows, _ = bc.run(metric=metric)
    finally:
        distributions.COUNT_LEVEL_OVERRIDE = None
    return rows


def split(rows: list[dict]) -> tuple[str, list[dict], list[dict]]:
    kickoffs = sorted(r["kickoff_utc"] for r in rows)
    cut = kickoffs[len(kickoffs) // 2]
    return cut, [r for r in rows if r["kickoff_utc"] < cut], [r for r in rows if r["kickoff_utc"] > cut]


def fit(train: list[dict]) -> dict:
    home = round(sum(r["actual_home"] for r in train) / sum(r["lambda_home"] for r in train), 4)
    away = round(sum(r["actual_away"] for r in train) / sum(r["lambda_away"] for r in train), 4)
    by_league: dict[int, list[dict]] = {}
    for r in train:
        by_league.setdefault(int(r["league_id"]), []).append(r)
    leagues = {}
    for lid, rs in sorted(by_league.items()):
        if len(rs) < MIN_LEAGUE_N:
            continue
        pred = sum(r["lambda_home"] * home + r["lambda_away"] * away for r in rs)
        real = sum(r["actual_total"] for r in rs)
        w = len(rs) / (len(rs) + K)
        leagues[str(lid)] = {"factor": round(1.0 + w * (real / pred - 1.0), 4), "n_train": len(rs)}
    return {"home": home, "away": away, "leagues": leagues, "n_train": len(train)}


def score(rows: list[dict], metric: str) -> dict:
    spec = bc.METRICS[metric]
    cols = ([(f"p_over_{l}", "actual_total", l) for l in spec["total"]]
            + [(f"p_{s}_over_{l}", f"actual_{s}", l) for s in ("home", "away") for l in spec["team"]])
    lines, total = {}, 0.0
    for col, actual, line in cols:
        ps = [r[col] for r in rows]
        ys = [1 if r[actual] > line else 0 for r in rows]
        b = sum((p - y) ** 2 for p, y in zip(ps, ys)) / len(rows)
        lines[col] = {"brier": round(b, 5), "pred": round(sum(ps) / len(ps), 4), "obs": round(sum(ys) / len(ys), 4)}
        total += b
    mean = lambda k: round(sum(r[k] for r in rows) / len(rows), 3)  # noqa: E731
    return {"n": len(rows), "brier_mean": round(total / len(cols), 6), "lines": lines,
            "pred_home": mean("lambda_home"), "real_home": mean("actual_home"),
            "pred_away": mean("lambda_away"), "real_away": mean("actual_away")}


def evaluate(metric: str) -> dict:
    base = run_with(metric, None)
    cut, train, test_base = split(base)
    block = fit(train)
    _, _, test_new = split(run_with(metric, block))
    without, with_ = score(test_base, metric), score(test_new, metric)
    return {"metric": metric, "cut_utc": cut, "k": K, "min_league_n": MIN_LEAGUE_N, "fit": block,
            "test_without": without, "test_with": with_,
            "improves_out_of_sample": with_["brier_mean"] < without["brier_mean"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--metric", action="append", choices=sorted(bc.METRICS))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    config = _current()
    now = datetime.now(timezone.utc).isoformat()
    for metric in args.metric or sorted(bc.METRICS):
        ev = evaluate(metric)
        w, n = ev["test_without"], ev["test_with"]
        print(f"{metric}: corte {ev['cut_utc'][:10]} · local x{ev['fit']['home']} visitante x{ev['fit']['away']} · "
              f"ligas {{{', '.join(f'{k}: {v['factor']}' for k, v in ev['fit']['leagues'].items())}}} · "
              f"Brier prueba {w['brier_mean']} -> {n['brier_mean']} · local {w['pred_home']}/{n['pred_home']} "
              f"(real {n['real_home']}) visitante {w['pred_away']}/{n['pred_away']} (real {n['real_away']})")
        if args.dry_run:
            continue
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        (EVIDENCE_DIR / f"NIVEL_{metric.upper()}.json").write_text(
            json.dumps({"generated_utc": now, **ev}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if ev["improves_out_of_sample"]:
            config["metrics"][metric] = {**ev["fit"], "train_until_utc": ev["cut_utc"], "test_from_utc": ev["cut_utc"],
                                         "k": K, "generated_utc": now}
            print("  -> se escribe")
        else:
            config["metrics"].pop(metric, None)
            print("  -> no mejora fuera de muestra: sin factores")
    if not args.dry_run:
        config["generator_command"] = "PYTHONPATH=. .venv/bin/python tools/evaluate_count_level.py"
        OUT_CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
