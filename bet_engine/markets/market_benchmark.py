"""Contraste del modelo contra el precio de Bwin (P5, auditoría del lote 2026-12-06 16:00).

La acreditación de calibración comparaba el modelo con un pronóstico constante (la tasa media
observada). Ganar a esa referencia es fácil y no dice nada de lo que importa para apostar:
si el modelo acierta mejor que la cuota. Con 233 pares liquidados de GOALS_FT el modelo
quedaba ligeramente PEOR que el precio sin margen (Brier 0,1649 frente a 0,1638), y la
consecuencia se escondía en una regla de stake casi imposible de cumplir.

Este módulo mide, sobre observaciones ya liquidadas del ledger, el Brier del modelo y el del
mercado sin margen en el MISMO instante (cuota de apertura de la observación, que es cuando se
calculó la p del modelo: sin fuga). Usa pares de dos vías (más/menos, sí/no) de la misma
línea y partido y cuenta cada par una vez. El IC se calcula con bootstrap por partido, porque
las líneas de un mismo partido no son independientes.

Solo lectura del ledger. El resultado se guarda en el bloque `market_comparison` de los
artefactos de `config/calibration/` con `tools/update_market_benchmark.py`.
"""

from __future__ import annotations

import json
import random
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0-market-benchmark"
# Por debajo de estos partidos el contraste no cambia el nivel: solo se informa.
MIN_FIXTURES_FOR_VERDICT = 30
# Tipos del registro de competiciones que no son liga doméstica. Una liga que no está en el
# registro cuenta como liga (casi toda la oferta de Bwin que se analiza es de liga).
_NON_LEAGUE_TYPES = frozenset({"NATIONAL_CUP", "NATIONAL_OFFICIAL", "NATIONAL_FRIENDLY", "CLUB_FRIENDLY"})
_REPO_ROOT = Path(__file__).resolve().parents[2]
_NOT_TWO_WAY_PREFIXES = ("result_and_goals",)


def _opposite(key: str | None) -> str | None:
    """Clave del lado contrario de un mercado de dos vías. Los combinados (resultado y goles) no
    son de dos vías: "local y más de 2,5" y "local y menos de 2,5" pueden perder los dos."""
    if not key or key.startswith(_NOT_TWO_WAY_PREFIXES):
        return None
    if key.startswith("over_"):
        return "under_" + key[5:]
    if key.startswith("under_"):
        return "over_" + key[6:]
    if "_over_" in key:
        return key.replace("_over_", "_under_")
    if "_under_" in key:
        return key.replace("_under_", "_over_")
    if key.endswith("_yes"):
        return key[:-4] + "_no"
    if key.endswith("_no"):
        return key[:-3] + "_yes"
    return None


def _is_base_side(key: str) -> bool:
    """Lado que representa al par (menos / no), para contar cada par una sola vez."""
    return key.startswith("under_") or "_under_" in key or key.endswith("_no")


def _league_types(registry_path: Path) -> dict[int, str]:
    try:
        doc = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {int(c["league_id"]): str(c.get("type") or "") for c in doc.get("competitions") or []
            if isinstance(c, dict) and isinstance(c.get("league_id"), int)}


def _bootstrap_ci(per_fixture: list[tuple[float, int]], reps: int = 2000, seed: int = 42) -> tuple[float, float]:
    """IC 95 % de la media por par, remuestreando partidos (suma de diferencias, número de pares)."""
    rng = random.Random(seed)
    n = len(per_fixture)
    means = []
    for _ in range(reps):
        total, count = 0.0, 0
        for _ in range(n):
            s, c = per_fixture[rng.randrange(n)]
            total += s
            count += c
        means.append(total / count if count else 0.0)
    means.sort()
    return round(means[int(0.025 * (reps - 1))], 6), round(means[int(0.975 * (reps - 1))], 6)


def market_comparison(db_path: Path | str, family: str, *, competition_type: str = "DOMESTIC_LEAGUE",
                      registry_path: Path | None = None) -> dict[str, Any]:
    """Brier del modelo (crudo y el que usa la política) frente al mercado sin margen, por par.

    `gain` = Brier del mercado − Brier del modelo: positivo significa que el modelo acierta mejor
    que la cuota. Devuelve también el IC 95 % por partido de esa ganancia para cada variante."""
    types = _league_types(registry_path or _REPO_ROOT / "config" / "competition_registry.json")
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT fixture_id, league_id, canonical_key, odd_open, p_model_raw, p_model_eff, result, kickoff_utc "
            "FROM observations WHERE market_family = ? AND result IN (0, 1) AND odd_open > 1.0 "
            "AND p_model_eff IS NOT NULL", (family,)).fetchall()
    by_key = {(r["fixture_id"], r["canonical_key"]): r for r in rows}
    pairs = []
    skipped_not_complementary = 0
    for (fid, key), row in by_key.items():
        if not key or not _is_base_side(key):
            continue
        other = by_key.get((fid, _opposite(key)))
        if other is None:
            continue
        league_type = types.get(row["league_id"]) if row["league_id"] is not None else None
        if competition_type == "DOMESTIC_LEAGUE" and league_type in _NON_LEAGUE_TYPES:
            continue
        if int(row["result"]) + int(other["result"]) != 1:
            # Salvaguarda: en un par de verdad complementario gana exactamente un lado.
            skipped_not_complementary += 1
            continue
        q_base, q_other = 1.0 / float(row["odd_open"]), 1.0 / float(other["odd_open"])
        p_market = q_base / (q_base + q_other)
        y = int(row["result"])
        p_eff = float(row["p_model_eff"])
        p_raw = float(row["p_model_raw"]) if row["p_model_raw"] is not None else p_eff
        pairs.append({"fixture_id": fid, "kickoff_utc": row["kickoff_utc"], "y": y,
                      "market": (p_market - y) ** 2, "raw": (p_raw - y) ** 2, "eff": (p_eff - y) ** 2})
    fixtures = sorted({p["fixture_id"] for p in pairs})
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION, "family": family, "competition_type": competition_type,
        "generated_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "source": "ledger observations liquidadas; mercado = cuota de apertura sin margen (proporcional)",
        "n_pairs": len(pairs), "n_fixtures": len(fixtures),
        "n_pairs_no_complementarios": skipped_not_complementary,
        "min_fixtures_for_verdict": MIN_FIXTURES_FOR_VERDICT,
    }
    if not pairs:
        return out
    kickoffs = sorted(p["kickoff_utc"] for p in pairs if p["kickoff_utc"])
    out["window"] = {"start_utc": kickoffs[0], "end_utc": kickoffs[-1]} if kickoffs else None
    out["brier_market"] = round(sum(p["market"] for p in pairs) / len(pairs), 6)
    for variant in ("raw", "eff"):
        out[f"brier_model_{variant}"] = round(sum(p[variant] for p in pairs) / len(pairs), 6)
        per_fixture = []
        for fid in fixtures:
            diffs = [p["market"] - p[variant] for p in pairs if p["fixture_id"] == fid]
            per_fixture.append((sum(diffs), len(diffs)))
        out[f"gain_{variant}"] = round(out["brier_market"] - out[f"brier_model_{variant}"], 6)
        out[f"gain_{variant}_ci95"] = list(_bootstrap_ci(per_fixture))
    return out


def verdict(block: dict[str, Any] | None) -> tuple[str, str]:
    """(estado, detalle) del contraste con el mercado.

    - SIN_CONTRASTE: no hay bloque o hay menos de MIN_FIXTURES_FOR_VERDICT partidos.
    - SIN_VENTAJA: ni el modelo crudo ni el que usa la política aciertan mejor que la cuota.
    - VENTAJA_NO_SIGNIFICATIVA: mejor en media, pero el IC 95 % incluye el cero.
    - VENTAJA_SIGNIFICATIVA: el extremo bajo del IC 95 % es positivo."""
    if not isinstance(block, dict) or int(block.get("n_fixtures") or 0) < MIN_FIXTURES_FOR_VERDICT:
        n = int((block or {}).get("n_fixtures") or 0) if isinstance(block, dict) else 0
        return "SIN_CONTRASTE", f"n_partidos={n}<{MIN_FIXTURES_FOR_VERDICT}"
    best = max(("raw", "eff"), key=lambda v: float(block.get(f"gain_{v}") or -1.0))
    gain = float(block.get(f"gain_{best}") or 0.0)
    ci = block.get(f"gain_{best}_ci95") or [None, None]
    detail = (f"brier_modelo_{best}={block.get(f'brier_model_{best}')},brier_mercado={block.get('brier_market')},"
              f"n_partidos={block.get('n_fixtures')}")
    if gain <= 0:
        return "SIN_VENTAJA", detail
    if ci[0] is not None and float(ci[0]) > 0:
        return "VENTAJA_SIGNIFICATIVA", detail
    return "VENTAJA_NO_SIGNIFICATIVA", detail


def market_comparison_partition(db_path: Path | str, family: str) -> dict[str, Any]:
    """Contraste multiclase (P8) para mercados derivados de goles cuyas selecciones forman una
    partición (exactamente una gana): Brier sumado sobre las opciones del mismo encabezado, modelo
    frente al precio sin margen del propio mercado (apertura). Solo grupos completos y liquidados."""
    from bet_engine.markets import goal_derived, half_stats_markets, minute_derived

    module = (minute_derived if family in minute_derived.FAMILIES
              else half_stats_markets if family in half_stats_markets.FAMILIES else None)
    group_of = module.group_id if module else goal_derived._group_id
    complete = module.is_complete_group if module else goal_derived._is_partition

    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT fixture_id, market_header_literal, canonical_key, odd_open, p_model_raw, p_model_eff, result, "
            "kickoff_utc FROM observations WHERE market_family = ? AND result IN (0, 1) AND odd_open > 1.0 "
            "AND p_model_eff IS NOT NULL", (family,)).fetchall()
    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault((r["fixture_id"], r["market_header_literal"], group_of(r["canonical_key"] or "")),
                          []).append(r)
    scored = []
    for (fid, _, gid), members in groups.items():
        keys = [m["canonical_key"] for m in members]
        if gid is None or len(keys) < 2 or sum(int(m["result"]) for m in members) != 1 \
                or not complete(keys):
            continue
        inv = [1.0 / float(m["odd_open"]) for m in members]
        tot = sum(inv)
        raw_tot = sum(float(m["p_model_raw"] if m["p_model_raw"] is not None else m["p_model_eff"]) for m in members)
        eff_tot = sum(float(m["p_model_eff"]) for m in members)
        b = {"market": 0.0, "raw": 0.0, "eff": 0.0}
        for m, q in zip(members, inv):
            y = int(m["result"])
            p_raw = float(m["p_model_raw"] if m["p_model_raw"] is not None else m["p_model_eff"])
            b["market"] += (q / tot - y) ** 2
            b["raw"] += (p_raw / raw_tot - y) ** 2 if raw_tot > 0 else 1.0
            b["eff"] += (float(m["p_model_eff"]) / eff_tot - y) ** 2 if eff_tot > 0 else 1.0
        scored.append({"fixture_id": fid, **b})
    fixtures = sorted({s["fixture_id"] for s in scored})
    out: dict[str, Any] = {"schema_version": SCHEMA_VERSION + "+partition", "family": family,
                           "generated_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                           "source": "particiones liquidadas; mercado = apertura sin margen del propio encabezado",
                           "n_pairs": len(scored), "n_fixtures": len(fixtures),
                           "min_fixtures_for_verdict": MIN_FIXTURES_FOR_VERDICT}
    if not scored:
        return out
    out["brier_market"] = round(sum(s["market"] for s in scored) / len(scored), 6)
    for variant in ("raw", "eff"):
        out[f"brier_model_{variant}"] = round(sum(s[variant] for s in scored) / len(scored), 6)
        per_fixture = [(sum(s["market"] - s[variant] for s in scored if s["fixture_id"] == f),
                        sum(1 for s in scored if s["fixture_id"] == f)) for f in fixtures]
        out[f"gain_{variant}"] = round(out["brier_market"] - out[f"brier_model_{variant}"], 6)
        out[f"gain_{variant}_ci95"] = list(_bootstrap_ci(per_fixture))
    return out
