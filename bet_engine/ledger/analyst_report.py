"""¿Qué analista acierta más? (decisión del usuario, 2026-12-14; `bet_engine/analytics/analyst_mark.py`).

Solo lectura del ledger, agrupado por `analyst`:

- **Preselección** (`shortlist_candidates`, origin LLM; el motor sale aparte como referencia): candidatos,
  liquidados con el resultado de `observations`, acierto frente a lo que exige la cuota inicial (1/cuota),
  ROI plano y cuántos pasaron a stake del motor.
- **Cierre** (`llm_decisions`): cierres, reparto por decisión y respuestas con formato inválido.
- **Picks del cierre** (`llm_pivots`) por tipo (RESPALDO, PICK_LLM, PIVOT, PICK_SECUNDARIO): acierto, exigido,
  ROI plano y CLV medio; y para AJUSTE_LLM/PICK_LLM, Brier del ancla frente al ancla ajustada.
- **Lagunas**: filas sin analista (`NULL` o `no_declarado`) por tabla, con sus archivos para cerrarlas con
  `tools/ledger_cli.py set-analyst --file RUTA --analista X`.

Muestras pequeñas: el informe da n y no declara ganador por debajo de `MIN_N` liquidados por analista.
"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any

from bet_engine.analytics import analyst_mark
from bet_engine.ledger import llm_pivots, pick_validity, store

MIN_N = 30
PICK_KINDS = ("RESPALDO", "PICK_LLM", "PIVOT", "PICK_SECUNDARIO")


def _rows(db_path: Path | str, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    with closing(store._connect(db_path)) as conn:
        try:
            return [dict(r) for r in conn.execute(sql, params)]
        except Exception:  # noqa: BLE001 - tabla o columna aún inexistente: informe vacío
            return []


def _key(value: Any) -> str:
    return value or analyst_mark.UNDECLARED


def _bet_summary(rows: list[dict[str, Any]], odd_key: str) -> dict[str, Any]:
    settled = [r for r in rows if r.get("result") in (0, 1) and (r.get(odd_key) or 0) > 1.0]
    n = len(settled)
    wins = sum(int(r["result"]) for r in settled)
    profit = sum((float(r[odd_key]) - 1.0) if r["result"] == 1 else -1.0 for r in settled)
    return {
        "n": len(rows), "liquidados": n,
        "acierto": round(wins / n, 4) if n else None,
        "exigido": round(sum(1.0 / float(r[odd_key]) for r in settled) / n, 4) if n else None,
        "roi_plano": round(profit / n, 4) if n else None,
        "saldo_u": round(profit, 2),
    }


def _shortlist_section(db_path: Path | str) -> dict[str, Any]:
    rows = _rows(db_path, """
        SELECT sc.analyst, sc.origin, sc.packet_id, sc.fixture_id, sc.selection_id, sc.odd_initial,
               sc.stake_pct_bank, o.result
        FROM shortlist_candidates sc
        LEFT JOIN observations o ON o.fixture_id = sc.fixture_id AND o.selection_id = sc.selection_id""")
    out: dict[str, Any] = {}
    for r in rows:
        key = analyst_mark.ENGINE if r.get("origin") == "PYTHON" else _key(r.get("analyst"))
        out.setdefault(key, []).append(r)
    summary = {}
    for key, items in sorted(out.items()):
        s = _bet_summary(items, "odd_initial")
        s["lotes"] = len({r["packet_id"] for r in items})
        s["con_stake_motor"] = sum(1 for r in items if (r.get("stake_pct_bank") or 0) > 0)
        summary[key] = s
    return summary


def _decision_section(db_path: Path | str) -> dict[str, Any]:
    rows = _rows(db_path, "SELECT analyst, decision, validation_status FROM llm_decisions")
    out: dict[str, Any] = {}
    for r in rows:
        s = out.setdefault(_key(r.get("analyst")), {"cierres": 0, "invalidos": 0, "por_decision": {}})
        s["cierres"] += 1
        if r.get("validation_status") != "OK":
            s["invalidos"] += 1
        d = str(r.get("decision") or "?")
        s["por_decision"][d] = s["por_decision"].get(d, 0) + 1
    return dict(sorted(out.items()))


def _brier(sample: list[dict[str, Any]], key: str) -> float | None:
    if not sample:
        return None
    return round(sum((float(r[key]) - int(r["result"])) ** 2 for r in sample) / len(sample), 5)


def _pivot_section(db_path: Path | str, casa: str | None) -> dict[str, Any]:
    rows = llm_pivots._rows_for_house(pick_validity.countable(llm_pivots.pivots(db_path)), casa)
    # Un respaldo por partido (el vigente): sin esto, rehacer un cierre contaba dos veces el mismo partido.
    current = {r["id"] for r in pick_validity.current_backups(rows, llm_pivots.discarded_backups(db_path)).values()}
    rows = [r for r in rows if (r.get("kind") or "PIVOT") != pick_validity.KIND_BACKUP or r["id"] in current]
    by_analyst: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_analyst.setdefault(_key(r.get("analyst")), []).append(r)
    out = {}
    for key, items in sorted(by_analyst.items()):
        section: dict[str, Any] = {}
        for kind in PICK_KINDS:
            subset = [r for r in items if (r.get("kind") or "PIVOT") == kind]
            if not subset:
                continue
            s = _bet_summary([r for r in subset if r.get("settlement_status") not in ("VOID", "WITHDRAWN")], "odd_at_pivot")
            clv = [float(r["clv_pct"]) for r in subset if r.get("clv_pct") is not None]
            s["clv_medio"] = round(sum(clv) / len(clv), 4) if clv else None
            s["muestra_suficiente"] = s["liquidados"] >= MIN_N
            section[kind] = s
        adjusted = [r for r in items if (r.get("kind") or "") in (llm_pivots.KIND_ADJUSTMENT, "PICK_LLM")
                    and r.get("settlement_status") == "SETTLED" and r.get("result") in (0, 1)
                    and r.get("p_anchor") is not None and r.get("p_llm") is not None
                    and abs(float(r.get("context_pp") or 0.0)) > 1e-9]
        section["contexto"] = {"ajustes_liquidados": len(adjusted), "brier_ancla": _brier(adjusted, "p_anchor"),
                               "brier_ajustado": _brier(adjusted, "p_llm")}
        out[key] = section
    return out


def _gaps(db_path: Path | str, limit: int = 20) -> dict[str, Any]:
    undeclared = (analyst_mark.UNDECLARED,)
    specs = (
        ("shortlist_candidates", "source_file", "origin = 'LLM' AND (analyst IS NULL OR analyst = ?)"),
        ("llm_decisions", "response_path", "analyst IS NULL OR analyst = ?"),
        ("llm_pivots", "response_path", "analyst IS NULL OR analyst = ?"),
    )
    out = {}
    for table, path_col, where in specs:
        rows = _rows(db_path, f"SELECT {path_col} AS path FROM {table} WHERE {where}", undeclared)
        files = sorted({r["path"] for r in rows if r.get("path")})
        out[table] = {"filas": len(rows), "archivos": len(files), "ejemplos": files[:limit]}
    return out


def analysts_report(db_path: Path | str, casa: str | None = None) -> dict[str, Any]:
    store.init_db(db_path)
    llm_pivots.ensure_table(db_path)
    pivots = _pivot_section(db_path, casa)
    backup = {k: v.get("RESPALDO") for k, v in pivots.items() if v.get("RESPALDO")}
    leader = None
    eligible = {k: v for k, v in backup.items() if v["liquidados"] >= MIN_N and k in analyst_mark.ANALYSTS}
    if len(eligible) >= 2:
        leader = max(eligible, key=lambda k: (eligible[k]["acierto"] or 0) - (eligible[k]["exigido"] or 0))
    return {
        "casa": casa or "todas",
        "analistas": analyst_mark.ANALYSTS,
        "preseleccion": _shortlist_section(db_path),
        "cierre": _decision_section(db_path),
        "picks": pivots,
        "lagunas": _gaps(db_path),
        "lider_respaldo": leader or f"SIN_VEREDICTO (hace falta >= {MIN_N} respaldos liquidados en dos analistas)",
    }


def set_analyst(db_path: Path | str, path: Path | str, analyst: str) -> dict[str, Any]:
    """Graba la marca en el archivo (origen `selector`) y la copia a las filas del ledger que salen de él."""
    analyst, origin = analyst_mark.stamp_file(path, chosen=analyst, force=True)
    resolved = str(Path(path).expanduser().resolve())
    candidates = {str(path), resolved}
    store.init_db(db_path)
    llm_pivots.ensure_table(db_path)
    counts = {}
    with closing(store._connect(db_path)) as conn:
        for table, col in (("shortlist_candidates", "source_file"), ("llm_decisions", "response_path"),
                           ("llm_pivots", "response_path")):
            marks = ", ".join("?" for _ in candidates)
            cur = conn.execute(f"UPDATE {table} SET analyst = ?, analyst_origin = ? WHERE {col} IN ({marks})",
                               (analyst, origin, *candidates))
            counts[table] = cur.rowcount
        conn.commit()
    return {"archivo": resolved, "analista": analyst, "origen": origin, "filas": counts}


def backfill(db_path: Path | str) -> dict[str, Any]:
    """Relee la marca de los archivos de las filas sin analista (p. ej. filas anteriores al 2026-12-14)."""
    store.init_db(db_path)
    llm_pivots.ensure_table(db_path)
    counts: dict[str, int] = {}
    with closing(store._connect(db_path)) as conn:
        for table, col, extra in (("shortlist_candidates", "source_file", " AND origin = 'LLM'"),
                                  ("llm_decisions", "response_path", ""),
                                  ("llm_pivots", "response_path", "")):
            rows = conn.execute(f"SELECT id, {col} AS path FROM {table} WHERE (analyst IS NULL OR analyst = ?)"
                                f"{extra}", (analyst_mark.UNDECLARED,)).fetchall()
            n = 0
            for row in rows:
                analyst, origin = analyst_mark.file_mark(row["path"])
                if not analyst and row["path"]:
                    analyst, origin = analyst_mark.UNDECLARED, analyst_mark.ORIGIN_UNDECLARED
                if analyst:
                    conn.execute(f"UPDATE {table} SET analyst = ?, analyst_origin = ? WHERE id = ?",
                                 (analyst, origin, row["id"]))
                    n += analyst != analyst_mark.UNDECLARED
            counts[table] = n
        conn.execute("UPDATE shortlist_candidates SET analyst = ?, analyst_origin = ? "
                     "WHERE origin = 'PYTHON' AND analyst IS NULL", (analyst_mark.ENGINE, analyst_mark.ORIGIN_ENGINE))
        conn.commit()
    return {"marcadas": counts}
