#!/usr/bin/env python3
"""Servidor MCP de SOLO LECTURA sobre el ledger SQLite (`outputs/ledger/ledger.sqlite`).

Sin dependencias de terceros: habla JSON-RPC 2.0 por stdio (un mensaje JSON por línea),
compatible con Python 3.8+. No escribe nunca en el ledger: abre la base con `mode=ro` y
`PRAGMA query_only`, y `ledger_query` solo admite una sentencia SELECT/WITH.

Herramientas:
  ledger_schema          tablas y columnas (o una tabla concreta)
  ledger_query           SELECT de solo lectura con límite de filas
  pivots_summary         acierto y unidades por tipo de pick (RESPALDO, PICK_LLM, ...) y analista
  calibration_by_family  sesgo del modelo y Brier frente a 1/cuota, por familia de mercado
  fixture_picks          todo lo registrado de un partido (candidatos, pivotes, decisión)

Uso: `python3 tools/ledger_mcp_server.py [--db RUTA]` (lo lanza el cliente MCP, ver `.mcp.json`).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(ROOT, "outputs", "ledger", "ledger.sqlite")
PROTOCOL = "2024-11-05"
MAX_ROWS = 500
FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|pragma|vacuum|reindex)\b", re.I
)


def _db_path():
    argv = sys.argv[1:]
    if "--db" in argv:
        return argv[argv.index("--db") + 1]
    return os.environ.get("LEDGER_DB", DEFAULT_DB)


def _connect():
    path = _db_path()
    if not os.path.exists(path):
        raise FileNotFoundError(f"No existe el ledger: {path}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.execute("PRAGMA query_only = ON")
    con.row_factory = sqlite3.Row
    return con


def _rows(cur, limit):
    out = [dict(r) for r in cur.fetchmany(limit)]
    return out


def _clean_select(sql):
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        raise ValueError("sql vacío")
    if ";" in sql:
        raise ValueError("solo una sentencia")
    if not re.match(r"^(select|with)\b", sql, re.I):
        raise ValueError("solo SELECT / WITH")
    if FORBIDDEN.search(sql):
        raise ValueError("la consulta contiene una palabra de escritura; el ledger es de solo lectura")
    return sql


# ---------------------------------------------------------------- herramientas
def ledger_schema(table=None):
    con = _connect()
    names = [r[0] for r in con.execute("select name from sqlite_master where type in ('table','view') order by name")]
    if table:
        if table not in names:
            raise ValueError(f"tabla desconocida: {table}")
        cols = [dict(cid=r[0], name=r[1], type=r[2]) for r in con.execute(f"pragma table_info('{table}')")]
        n = con.execute(f'select count(*) from "{table}"').fetchone()[0]
        return {"table": table, "rows": n, "columns": cols}
    out = {}
    for n in names:
        try:
            out[n] = con.execute(f'select count(*) from "{n}"').fetchone()[0]
        except sqlite3.Error:
            out[n] = None
    return {"tables_and_row_counts": out}


def ledger_query(sql, limit=100):
    sql = _clean_select(sql)
    limit = max(1, min(int(limit or 100), MAX_ROWS))
    con = _connect()
    cur = con.execute(sql)
    rows = _rows(cur, limit + 1)
    truncated = len(rows) > limit
    return {"rows": rows[:limit], "returned": min(len(rows), limit), "truncated": truncated}


def pivots_summary(kind=None, analyst=None):
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from bet_engine.ledger import pick_validity

    con = _connect()
    rows = [dict(r) for r in con.execute("select * from llm_pivots order by id")]
    # Misma regla que la consola y `pivots-report`: versión actual, antes del inicio y un respaldo por partido.
    rows = pick_validity.countable(rows)
    current = {r["id"] for r in pick_validity.current_backups(rows, pick_validity.discards(con)).values()}
    groups = {}
    for r in rows:
        if r["result"] not in (0, 1) or r["settlement_status"] == "WITHDRAWN":
            continue
        if r["kind"] == pick_validity.KIND_BACKUP and r["id"] not in current:
            continue
        name = r["analyst"] or "no_declarado"
        if (kind and r["kind"] != kind) or (analyst and name != analyst):
            continue
        groups.setdefault((r["kind"], name), []).append(r)

    def mean(values, digits):
        values = [v for v in values if v is not None]
        return round(sum(values) / len(values), digits) if values else None

    out = []
    for (k, name), rs in sorted(groups.items()):
        out.append({
            "kind": k, "analyst": name, "liquidados": len(rs), "ganados": sum(r["result"] for r in rs),
            "acierto": mean([r["result"] for r in rs], 3),
            "acierto_exigido_por_cuota": mean([1.0 / r["odd_at_pivot"] for r in rs], 3),
            "unidades": round(sum(r["profit_units"] if r["profit_units"] is not None
                                  else (r["odd_at_pivot"] - 1 if r["result"] == 1 else -1) for r in rs), 2),
            "clv_medio_pct": mean([r["clv_pct"] for r in rs], 4), "ancla_media": mean([r["p_anchor"] for r in rs], 3)})
    return {"rows": out[:MAX_ROWS],
            "nota": "Versión actual del flujo, registrados antes del inicio y un respaldo por partido. "
                    "Los AJUSTE_LLM no son apuestas. Fuente: tabla llm_pivots."}


def calibration_by_family(family=None, min_n=150, only_calibration_level=None):
    """Sesgo medio (p_modelo − acierto) y Brier del modelo frente a 1/cuota de apertura.

    Las filas de un mismo partido y mercado están correlacionadas: `partidos` indica la
    muestra efectiva real, no `n`. 1/cuota incluye el margen de la casa."""
    where = ["result in (0,1)", "p_model_eff > 0 and p_model_eff < 1", "odd_open > 1.01"]
    args = []
    if family:
        where.append("market_family = ?"); args.append(family)
    if only_calibration_level:
        where.append("calibration_level = ?"); args.append(only_calibration_level)
    sql = (
        "select market_family, count(*) n, count(distinct fixture_id) partidos, "
        "round(avg(p_model_eff),4) p_modelo_medio, round(avg(result),4) acierto, "
        "round(avg(p_model_eff)-avg(result),4) sesgo, "
        "round(avg((p_model_eff-result)*(p_model_eff-result)),4) brier_modelo, "
        "round(avg((1.0/odd_open-result)*(1.0/odd_open-result)),4) brier_1_sobre_cuota "
        f"from observations where {' and '.join(where)} group by market_family having count(*) >= ? "
        "order by abs(avg(p_model_eff)-avg(result)) desc"
    )
    args.append(int(min_n))
    con = _connect()
    return {"rows": _rows(con.execute(sql, args), MAX_ROWS),
            "nota": "sesgo>0 = el modelo sobrestima. Brier menor = mejor. Ver docs sobre 1/cuota con margen."}


def fixture_picks(fixture_id):
    fid = int(fixture_id)
    con = _connect()
    q = lambda sql: _rows(con.execute(sql, (fid,)), MAX_ROWS)
    return {
        "fixture_id": fid,
        "pivotes": q("select kind, refresh_id, selection_id, selection_literal, market_header_literal, odd_at_pivot, "
                     "p_anchor, p_llm, context_pp, result, profit_units, clv_pct, analyst, reason "
                     "from llm_pivots where fixture_id = ? order by id"),
        "decisiones": q("select * from llm_decisions where fixture_id = ? order by rowid"),
        "candidatos": q("select packet_id, origin, role, selection_id, market_header_literal, selection_literal, "
                        "odd_initial, odd_close, ev_model, p_model, cierre_status, analyst "
                        "from shortlist_candidates where fixture_id = ? order by id"),
    }


TOOLS = {
    "ledger_schema": (ledger_schema, "Lista tablas/vistas del ledger con su número de filas, o las columnas de una tabla.",
                      {"table": {"type": "string", "description": "Nombre de tabla o vista (opcional)"}}, []),
    "ledger_query": (ledger_query, "Ejecuta un SELECT/WITH de solo lectura sobre el ledger (máx. 500 filas).",
                     {"sql": {"type": "string"}, "limit": {"type": "integer", "description": "1-500, por defecto 100"}}, ["sql"]),
    "pivots_summary": (pivots_summary, "Acierto, acierto exigido por la cuota, unidades y CLV por tipo de pick y analista.",
                       {"kind": {"type": "string", "description": "RESPALDO, PICK_LLM, PICK_SECUNDARIO, PIVOT, AJUSTE_LLM"},
                        "analyst": {"type": "string"}}, []),
    "calibration_by_family": (calibration_by_family, "Sesgo y Brier del modelo vs 1/cuota por familia de mercado.",
                              {"family": {"type": "string"}, "min_n": {"type": "integer"},
                               "only_calibration_level": {"type": "string", "description": "LIMITADA, NO_ACREDITADA, ..."}}, []),
    "fixture_picks": (fixture_picks, "Candidatos, pivotes y decisión registrados para un fixture_id.",
                      {"fixture_id": {"type": "integer"}}, ["fixture_id"]),
}


def _tool_list():
    return [
        {"name": n, "description": d,
         "inputSchema": {"type": "object", "properties": props, "required": req}}
        for n, (_, d, props, req) in TOOLS.items()
    ]


# ---------------------------------------------------------------- JSON-RPC
def _handle(msg):
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", PROTOCOL),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "bet-ledger", "version": "1.0.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": _tool_list()}
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in TOOLS:
            return {"isError": True, "content": [{"type": "text", "text": f"herramienta desconocida: {name}"}]}
        try:
            data = TOOLS[name][0](**args)
            return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, default=str, indent=1)}]}
        except Exception as exc:  # noqa: BLE001 - el error vuelve al cliente como resultado
            return {"isError": True, "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}]}
    if mid is None:
        return None  # notificación (initialized, cancelled...)
    raise LookupError(method)


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        try:
            result = _handle(msg)
        except LookupError:
            reply = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32601, "message": "método no soportado"}}
        else:
            if msg.get("id") is None or result is None:
                continue
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
