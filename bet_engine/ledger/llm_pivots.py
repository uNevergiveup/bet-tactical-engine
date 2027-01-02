"""Pivotes del LLM en papel: mercados alternativos que el cierre prefiere al candidato del motor.

Por qué existe (decisión del usuario, 2026-12-05): en Universitario–Sport Huancayo el cierre vetó
el `Más de 3,5` del motor y leyó mejor `Menos de 2,5` / `Ambos marcan: No`, pero la regla de
monotonía impide que el LLM elija una selección sin asignación del motor. Esa regla se mantiene:
un pivote NUNCA lleva stake ni cambia la decisión. Solo se registra, con la cuota de ese momento,
para medir con datos si los pivotes del LLM ganan dinero y baten a la cuota de cierre (CLV).

Ciclo:
1. El cierre declara `paper_pivots` en su bloque JSON y `check-cierre-decision` los registra aquí.
2. `settle-paper` los liquida con el marcador final (misma lógica de grilla de goles) y calcula
   el CLV frente a la última cuota capturada después del pivote.
3. `ledger_cli.py pivots-report` resume n, acierto, ROI plano y CLV. Con >= `MIN_PIVOTS` liquidados
   y ROI y CLV medio positivos marca `LISTO_PARA_REVISION`: habilitar un carril con stake es una
   decisión humana posterior, nunca automática.

Tabla aditiva `llm_pivots` (CREATE TABLE IF NOT EXISTS); no toca otras tablas.
"""

from __future__ import annotations

import json
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from bet_engine.ledger import epoch, pick_validity, pinnacle_mark, settlement_timing, store

MIN_PIVOTS = 50  # liquidados antes de plantearse un carril con stake
MIN_CLV_N = 30  # pivotes con cuota posterior conocida para fiar el CLV medio
# Ajuste del LLM sobre el candidato aunque decida NO_BET (auditoría del lote 2026-12-06 16:00): no es
# una apuesta ni lleva stake; sirve para medir si el contexto del analista mejora al ancla del motor.
KIND_ADJUSTMENT = "AJUSTE_LLM"
MIN_ADJUSTMENTS = 50  # ajustes liquidados con pp distinto de 0 antes de sacar conclusiones

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_pivots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    refresh_id TEXT NOT NULL,
    selection_id TEXT NOT NULL,
    vetoed_selection_id TEXT,
    llm_decision TEXT,
    reason TEXT,
    market_family TEXT,
    canonical_key TEXT,
    market_header_literal TEXT,
    selection_literal TEXT,
    settlement_status_contract TEXT,
    odd_at_pivot REAL NOT NULL,
    captured_at_utc TEXT,
    kickoff_utc TEXT,
    p_model REAL,
    fair_odd_model REAL,
    registered_at_utc TEXT NOT NULL,
    odd_close REAL,
    odd_close_utc TEXT,
    clv_pct REAL,
    result INTEGER,
    settlement_status TEXT,
    profit_units REAL,
    final_hg INTEGER,
    final_ag INTEGER,
    settled_utc TEXT,
    response_path TEXT,
    kind TEXT NOT NULL DEFAULT 'PIVOT',
    p_llm REAL,
    p_anchor REAL,
    anchor_source TEXT,
    context_pp REAL,
    UNIQUE(fixture_id, refresh_id, selection_id)
);
CREATE INDEX IF NOT EXISTS idx_llm_pivots_fixture ON llm_pivots(fixture_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def ensure_table(db_path: Path | str) -> None:
    store.init_db(db_path)
    with closing(store._connect(db_path)) as conn:
        conn.executescript(_SCHEMA)
        conn.executescript(pick_validity.SCHEMA)
        conn.executescript(_LANE_SCHEMA)
        # Migración aditiva (2026-12-05): `kind` distingue pivotes en papel (PIVOT) de los picks
        # propios del cierre (PICK_LLM); `p_llm` guarda la probabilidad que declaró el LLM.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(llm_pivots)")}
        if "kind" not in cols:
            conn.execute("ALTER TABLE llm_pivots ADD COLUMN kind TEXT NOT NULL DEFAULT 'PIVOT'")
        if "p_llm" not in cols:
            conn.execute("ALTER TABLE llm_pivots ADD COLUMN p_llm REAL")
        # Migración aditiva (2026-12-06): el PICK_LLM es ancla del motor + ajustes de contexto del
        # LLM; guardar ambos permite medir si los ajustes mejoran o empeoran al ancla.
        # 2026-12-09: `settlement_source` = AUTO (settle-paper) o MANUAL (`ledger_cli.py settle-pivot`),
        # para mercados raros que API-Football no cubre (de cabeza, desde fuera del área, penaltis...).
        for col, sql_type in (("p_anchor", "REAL"), ("anchor_source", "TEXT"), ("context_pp", "REAL"),
                              ("settlement_source", "TEXT"), ("settlement_note", "TEXT"),
                              # 2026-12-14: quién escribió el cierre del que sale el pick (`analyst_mark`).
                              ("analyst", "TEXT"), ("analyst_origin", "TEXT"),
                              # 2026-12-25: precio sin margen al registrar, en sombra frente al ancla con rachas.
                              ("p_price", "REAL"),
                              # 2026-12-25: respaldo que espera el once por prensa contradictoria (1), qué declaró el
                              # cierre (JSON con jugadores y señales) y cuándo se revisó con los 22 titulares.
                              ("lineup_wait", "INTEGER"), ("lineup_json", "TEXT"), ("lineup_confirmed_utc", "TEXT"),
                              # 2026-12-29: cuota frente al precio justo de Pinnacle, solo informativo (`pinnacle_mark`).
                              ("pinnacle_status", "TEXT"), ("pinnacle_p_fair", "REAL"), ("pinnacle_ev", "REAL"),
                              ("pinnacle_captured_at_utc", "TEXT"),
                              # 2026-12-31: relación del respaldo con lo que el cierre veta; solo se mide.
                              ("veto_relation", "TEXT"),
                              # 2027-01-02: avisos del control de motivos (JSON, `reason_check`); solo se miden.
                              ("reason_flags", "TEXT")):
            if col not in cols:
                conn.execute(f"ALTER TABLE llm_pivots ADD COLUMN {col} {sql_type}")
        conn.commit()


def _table_exists(db_path: Path | str) -> bool:
    if not Path(db_path).is_file():
        return False
    with closing(store._connect(db_path)) as conn:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='llm_pivots'").fetchone() is not None


def resolve_pivots(pivots: list[dict[str, Any]], catalog_entries: list[dict[str, Any]],
                   model_options: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Cruza cada pivote con el catálogo de cierre (cuota y literales vigentes). Devuelve
    (resueltos, errores). Un pivote fuera del catálogo o sin cuota válida es un error de formato."""
    by_id = {e.get("selection_id"): e for e in catalog_entries if e.get("selection_id")}
    by_key = {o.get("selection_key"): o for o in model_options or [] if o.get("selection_key")}
    resolved, errors = [], []
    for pivot in pivots:
        entry = by_id.get(pivot["selection_id"])
        if entry is None:
            errors.append(f"PIVOT_NOT_IN_CATALOG({pivot['selection_id']})")
            continue
        try:
            odd = float(entry.get("odd"))
        except (TypeError, ValueError):
            odd = 0.0
        if odd <= 1.0:
            errors.append(f"PIVOT_WITHOUT_VALID_ODD({pivot['selection_id']})")
            continue
        option = by_key.get(entry.get("canonical_key")) or {}
        resolved.append({
            "selection_id": pivot["selection_id"], "reason": pivot["reason"],
            "market_family": entry.get("market_family"), "canonical_key": entry.get("canonical_key"),
            "market_header_literal": entry.get("market_header_literal"),
            "selection_literal": entry.get("selection_literal"),
            "settlement_status_contract": entry.get("settlement_status"),
            "odd_at_pivot": odd, "captured_at_utc": entry.get("captured_at_utc"),
            "p_model": option.get("p_model"), "fair_odd_model": option.get("fair_odd"),
        })
    return resolved, errors


# PICK_LLM y AJUSTE_LLM comparten fila cuando recaen en la misma selección: se reemplazan como grupo.
_KIND_GROUPS = {"PICK_LLM": ("PICK_LLM", "AJUSTE_LLM"), "AJUSTE_LLM": ("PICK_LLM", "AJUSTE_LLM")}


def record_pivots(db_path: Path | str, *, fixture_id: int, refresh_id: str, kickoff_utc: str | None,
                  llm_decision: str | None, vetoed_selection_id: str | None, pivots: list[dict[str, Any]],
                  response_path: str | None = None, kind: str = "PIVOT", now_utc: str | None = None) -> dict[str, int]:
    """Registra pivotes ya resueltos. Idempotente por (fixture, refresh, selección): repetir
    `check-cierre-decision` actualiza motivo, ajustes y, mientras no esté liquidado, la cuota y el modelo
    (la decisión vigente manda). Las filas del mismo refresh y tipo que la nueva respuesta ya no incluye
    se borran si siguen sin liquidar; las liquidadas se conservan.

    Con el partido empezado (auditoría, 2026-12-25) nada de lo ya registrado cambia ni se borra (`frozen`), y
    una fila nueva entra solo como constancia: su `registered_at_utc` la deja fuera de toda cuenta (`late`,
    `pick_validity.is_late`)."""
    ensure_table(db_path)
    counters = {"inserted": 0, "updated": 0}
    stamp = now_utc or _now()
    started = pick_validity.has_started(kickoff_utc, stamp)
    from bet_engine.ledger import daily_pick

    group = _KIND_GROUPS.get(kind, (kind,))
    from bet_engine.analytics import analyst_mark

    analyst, analyst_origin = analyst_mark.markdown_file_mark(response_path)
    analyst = analyst or analyst_mark.UNDECLARED
    analyst_origin = analyst_origin or analyst_mark.ORIGIN_UNDECLARED
    keep_ids = {p["selection_id"] for p in pivots}
    with closing(store._connect(db_path)) as conn:
        # 2027-01-02: la fija del día ya cerrada no cambia; la de cada lote, tampoco se borra (`daily_pick`).
        closed_day = daily_pick.locked_pivots(conn, stamp, daily_pick.DAY)
        closed_any = daily_pick.locked_pivots(conn, stamp)
        for p in pivots:
            existing = conn.execute(
                "SELECT id FROM llm_pivots WHERE fixture_id = ? AND refresh_id = ? AND selection_id = ?",
                (int(fixture_id), str(refresh_id), p["selection_id"])).fetchone()
            if existing and (started or existing["id"] in closed_day):
                counters["frozen"] = counters.get("frozen", 0) + 1
                continue
            if existing:
                conn.execute("UPDATE llm_pivots SET reason = ?, llm_decision = ?, response_path = ?, analyst = ?, "
                             "analyst_origin = ? WHERE id = ?",
                             (p["reason"], llm_decision, response_path, analyst, analyst_origin, existing["id"]))
                # Sin liquidar, la cuota y el modelo son los de la última respuesta (p. ej. tras salir el XI).
                conn.execute(
                    "UPDATE llm_pivots SET odd_at_pivot = ?, captured_at_utc = ?, p_model = ?, fair_odd_model = ?, "
                    "market_header_literal = ?, selection_literal = ? WHERE id = ? AND settlement_status IS NULL",
                    (p.get("odd_at_pivot"), p.get("captured_at_utc"), p.get("p_model"), p.get("fair_odd_model"),
                     p.get("market_header_literal"), p.get("selection_literal"), existing["id"]))
                if p.get("p_price") is not None:
                    conn.execute("UPDATE llm_pivots SET p_price = ? WHERE id = ? AND settlement_status IS NULL",
                                 (p["p_price"], existing["id"]))
                if "lineup_wait" in p:
                    conn.execute("UPDATE llm_pivots SET lineup_wait = ?, lineup_json = ? WHERE id = ? "
                                 "AND settlement_status IS NULL", (p["lineup_wait"], p.get("lineup_json"), existing["id"]))
                if "veto_relation" in p:
                    conn.execute("UPDATE llm_pivots SET veto_relation = ? WHERE id = ? AND settlement_status IS NULL",
                                 (p["veto_relation"], existing["id"]))
                if "reason_flags" in p:
                    conn.execute("UPDATE llm_pivots SET reason_flags = ? WHERE id = ? AND settlement_status IS NULL",
                                 (p["reason_flags"], existing["id"]))
                if "pinnacle_status" in p:
                    conn.execute("UPDATE llm_pivots SET pinnacle_status = ?, pinnacle_p_fair = ?, pinnacle_ev = ?, "
                                 "pinnacle_captured_at_utc = ? WHERE id = ? AND settlement_status IS NULL",
                                 (p["pinnacle_status"], p.get("pinnacle_p_fair"), p.get("pinnacle_ev"),
                                  p.get("pinnacle_captured_at_utc"), existing["id"]))
                # Repetir el check tras corregir los factores actualiza el ajuste; la cuota sigue siendo
                # la del primer registro.
                if p.get("context_pp") is not None:
                    conn.execute("UPDATE llm_pivots SET p_llm = ?, p_anchor = ?, anchor_source = ?, context_pp = ?, "
                                 "kind = ? WHERE id = ?",
                                 (p.get("p_llm"), p.get("p_anchor"), p.get("anchor_source"), p["context_pp"], kind,
                                  existing["id"]))
                elif p.get("p_anchor") is not None:
                    # Pivotes y secundarios: sin ajuste de contexto, pero con ancla del paquete.
                    conn.execute("UPDATE llm_pivots SET p_anchor = ?, anchor_source = ? WHERE id = ? "
                                 "AND settlement_status IS NULL",
                                 (p.get("p_anchor"), p.get("anchor_source"), existing["id"]))
                counters["updated"] += 1
                continue
            row = {"fixture_id": int(fixture_id), "refresh_id": str(refresh_id),
                   "vetoed_selection_id": vetoed_selection_id, "llm_decision": llm_decision,
                   "kickoff_utc": kickoff_utc, "registered_at_utc": stamp, "response_path": response_path,
                   "kind": kind, "analyst": analyst, "analyst_origin": analyst_origin,
                   "p_llm": p.get("p_llm"), "p_anchor": p.get("p_anchor"),
                   "anchor_source": p.get("anchor_source"), "context_pp": p.get("context_pp"),
                   "p_price": p.get("p_price"), "lineup_wait": p.get("lineup_wait"),
                   "lineup_json": p.get("lineup_json"), "veto_relation": p.get("veto_relation"),
                   "reason_flags": p.get("reason_flags"),
                   **{k: p.get(k) for k in ("pinnacle_status", "pinnacle_p_fair", "pinnacle_ev",
                                            "pinnacle_captured_at_utc")},
                   **{k: p.get(k) for k in ("selection_id", "reason", "market_family", "canonical_key",
                                             "market_header_literal", "selection_literal",
                                             "settlement_status_contract", "odd_at_pivot", "captured_at_utc",
                                             "p_model", "fair_odd_model")}}
            conn.execute(f"INSERT INTO llm_pivots ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                         tuple(row.values()))
            counters["inserted"] += 1
            if started:
                counters["late"] = counters.get("late", 0) + 1
        if kind == KIND_BACKUP and pivots and not started:
            # Un respaldo nuevo y en plazo deja sin efecto el descarte anterior del partido.
            conn.execute("UPDATE backup_discards SET revoked_at_utc = ? WHERE fixture_id = ? "
                         "AND revoked_at_utc IS NULL", (stamp, int(fixture_id)))
        if keep_ids and not started:
            marks = ", ".join("?" for _ in group)
            stale = conn.execute(
                f"SELECT id, selection_id FROM llm_pivots WHERE fixture_id = ? AND refresh_id = ? "
                f"AND kind IN ({marks}) AND settlement_status IS NULL", (int(fixture_id), str(refresh_id), *group))
            for row in stale.fetchall():
                if row["selection_id"] not in keep_ids and row["id"] not in closed_any:
                    conn.execute("DELETE FROM llm_pivots WHERE id = ?", (row["id"],))
                    counters["removed"] = counters.get("removed", 0) + 1
        if pivots:
            from bet_engine.ledger import artifact_store

            artifact_store.ensure(conn)
            artifact_store.store_closing(conn, response_path, int(fixture_id))
        conn.commit()
    return counters


def record_backup_discard(db_path: Path | str, *, fixture_id: int, refresh_id: str, kickoff_utc: str | None,
                          reason: str | None = None, now_utc: str | None = None) -> dict[str, Any]:
    """Guarda que un cierre válido descarta el respaldo del partido sin elegir otro (auditoría, 2026-12-25): el
    anterior deja de ser jugable y no cuenta, pero su fila se conserva. Con el partido empezado no hace nada.
    Devuelve `{estado, anterior}`: DESCARTADO, FUERA_DE_PLAZO o SIN_RESPALDO_PREVIO."""
    ensure_table(db_path)
    stamp = now_utc or _now()
    previous = pick_validity.current_backups(pivots(db_path, "fixture_id = ?", (int(fixture_id),))).get(int(fixture_id))
    if pick_validity.has_started(kickoff_utc, stamp):
        return {"estado": "FUERA_DE_PLAZO", "anterior": previous}
    if previous is None:
        return {"estado": "SIN_RESPALDO_PREVIO", "anterior": None}
    with closing(store._connect(db_path)) as conn:
        conn.execute("INSERT INTO backup_discards (fixture_id, refresh_id, reason, registered_at_utc) "
                     "VALUES (?, ?, ?, ?) ON CONFLICT(fixture_id, refresh_id) DO UPDATE SET reason = excluded.reason, "
                     "registered_at_utc = excluded.registered_at_utc, revoked_at_utc = NULL",
                     (int(fixture_id), str(refresh_id), reason, stamp))
        conn.commit()
    return {"estado": "DESCARTADO", "anterior": previous}


def confirm_backup_lineup(db_path: Path | str, *, fixture_id: int, now_utc: str | None = None) -> dict[str, Any]:
    """Un cierre con los 22 titulares mantiene el respaldo que esperaba el once: pasa a jugable. Devuelve
    `{estado, anterior}`: CONFIRMADO, FUERA_DE_PLAZO, NO_ESPERABA o SIN_RESPALDO_PREVIO."""
    ensure_table(db_path)
    stamp = now_utc or _now()
    previous = pick_validity.current_backups(pivots(db_path, "fixture_id = ?", (int(fixture_id),)),
                                             discarded_backups(db_path)).get(int(fixture_id))
    if previous is None:
        return {"estado": "SIN_RESPALDO_PREVIO", "anterior": None}
    if not pick_validity.waits_lineup(previous):
        return {"estado": "NO_ESPERABA", "anterior": previous}
    if pick_validity.lineup_too_late(previous.get("kickoff_utc"), stamp):
        return {"estado": "FUERA_DE_PLAZO", "anterior": previous}
    with closing(store._connect(db_path)) as conn:
        conn.execute("UPDATE llm_pivots SET lineup_confirmed_utc = ? WHERE id = ? AND settlement_status IS NULL",
                     (stamp, previous["id"]))
        conn.commit()
    return {"estado": "CONFIRMADO", "anterior": previous}


def discarded_backups(db_path: Path | str) -> dict[int, dict[str, Any]]:
    """{fixture_id: descarte vigente}. Solo lectura."""
    if not Path(db_path).is_file():
        return {}
    with closing(store._connect(db_path)) as conn:
        return pick_validity.discards(conn)


def pivots(db_path: Path | str, where_sql: str = "", params: tuple = ()) -> list[dict[str, Any]]:
    """Solo lectura: [] si la tabla aún no existe (nadie registró pivotes)."""
    if not _table_exists(db_path):
        return []
    sql = "SELECT * FROM llm_pivots" + (f" WHERE {where_sql}" if where_sql else "") + " ORDER BY kickoff_utc, id"
    with closing(store._connect(db_path)) as conn:
        return [dict(r) for r in conn.execute(sql, params)]


def _close_odd(conn, row: dict[str, Any]) -> tuple[float | None, str | None]:
    """Última cuota de la misma selección capturada DESPUÉS del pivote (≈ cuota de cierre)."""
    if not row.get("captured_at_utc"):
        return None, None
    found = conn.execute(
        """SELECT q.odd, s.captured_at_utc FROM bwin_quotes q
           JOIN bwin_snapshots s ON s.txt_sha256 = q.snapshot_sha256 AND s.fixture_id = q.fixture_id
           WHERE q.fixture_id = ? AND q.selection_id = ? AND s.captured_at_utc > ?
             AND (? IS NULL OR s.captured_at_utc <= ?)
           ORDER BY s.captured_at_utc DESC LIMIT 1""",
        (row["fixture_id"], row["selection_id"], row["captured_at_utc"], row.get("kickoff_utc"),
         row.get("kickoff_utc"))).fetchone()
    return (float(found[0]), found[1]) if found and found[0] else (None, None)


def apply_close_odds(db_path: Path | str, fixture_id: int) -> list[dict[str, Any]]:
    """CLV provisional de los picks sin liquidar de un partido con la última captura posterior a cada pick
    (la captura de cierre, `hour-batch-close-capture`). `settle_pivots` lo recalcula con la misma consulta.
    Devuelve las filas con su cuota de cierre (las que no tienen captura posterior quedan sin CLV)."""
    if not _table_exists(db_path):
        return []
    out = []
    with closing(store._connect(db_path)) as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM llm_pivots WHERE fixture_id = ? AND settlement_status IS NULL", (int(fixture_id),))]
        for row in rows:
            odd_close, odd_close_utc = _close_odd(conn, row)
            clv = round(float(row["odd_at_pivot"]) / odd_close - 1.0, 4) if odd_close else None
            if odd_close:
                conn.execute("UPDATE llm_pivots SET odd_close = ?, odd_close_utc = ?, clv_pct = ? WHERE id = ?",
                             (odd_close, odd_close_utc, clv, row["id"]))
            out.append({**row, "odd_close": odd_close, "odd_close_utc": odd_close_utc, "clv_pct": clv})
        conn.commit()
    return out

STATUS_WITHDRAWN = "WITHDRAWN"
WITHDRAWN_SOURCE = "CLOSE_CAPTURE"
# Una captura con menos de esta fracción de las selecciones de la mejor captura previa del partido se
# considera incompleta (scraper cortado): no se puede decir que la casa retiró nada.
WITHDRAWN_MIN_CATALOG_RATIO = 0.8
WITHDRAWN_MIN_SELECTIONS = 50


def _offered_ids(catalog: dict[str, Any]) -> set[str]:
    """Selecciones con cuota viva en un catálogo de captura."""
    out = set()
    for entry in (catalog or {}).get("entries") or []:
        sid = entry.get("selection_id")
        try:
            live = sid and entry.get("odd") is not None and float(entry["odd"]) > 1.0
        except (TypeError, ValueError):
            live = False
        if live:
            out.add(str(sid))
    return out


def reconcile_close_catalog(db_path: Path | str, fixture_id: int, catalog: dict[str, Any],
                            captured_at_utc: str | None = None) -> dict[str, Any]:
    """Compara los picks sin liquidar de un partido con la captura de cierre (2026-12-21; Al Riyadh–Al Hilal:
    el respaldo «Al Hilal -1 @ 1,36» existía a las 13:31 y a las 14:27 la casa ya había quitado todo el
    mercado «Hándicap 1X2 (1)»).

    Un pick que ya no figura con cuota viva pasa a `WITHDRAWN` («retirado por la casa»): no cuenta como
    ganada, perdida ni nula, no entra en acierto ni ROI y conserva su razonamiento (`settle_pivots` puntúa
    después el resultado sin dinero). Si en otra captura posterior vuelve a estar, se restaura. No actúa sobre
    una captura incompleta (`captura_incompleta`) ni sobre los AJUSTE_LLM (no son apuestas).
    Devuelve `{retirados, restaurados, captura_incompleta}`; cada fila lleva `sustituto_posible` = misma
    fecha, otro refresh posterior (lo resuelve la vista)."""
    out: dict[str, Any] = {"retirados": [], "restaurados": [], "captura_incompleta": False}
    if not _table_exists(db_path):
        return out
    offered = _offered_ids(catalog)
    total = len(offered)
    stamp = captured_at_utc or (catalog or {}).get("captured_at_utc") or _now()
    with closing(store._connect(db_path)) as conn:
        best = conn.execute("SELECT MAX(total_selections) FROM bwin_snapshots WHERE fixture_id = ?",
                            (int(fixture_id),)).fetchone()
        best_n = int(best[0]) if best and best[0] else 0
        if total < WITHDRAWN_MIN_SELECTIONS or (best_n and total < WITHDRAWN_MIN_CATALOG_RATIO * best_n):
            out["captura_incompleta"] = True
            return out
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM llm_pivots WHERE fixture_id = ? AND kind != ? "
            "AND (settlement_status IS NULL OR (settlement_status = ? AND result IS NULL))",
            (int(fixture_id), KIND_ADJUSTMENT, STATUS_WITHDRAWN))]
        for row in rows:
            present = str(row.get("selection_id")) in offered
            if row.get("settlement_status") == STATUS_WITHDRAWN and present:
                conn.execute("UPDATE llm_pivots SET settlement_status = NULL, settlement_source = NULL, "
                             "settlement_note = NULL, settled_utc = NULL WHERE id = ?", (row["id"],))
                out["restaurados"].append(row)
            elif row.get("settlement_status") is None and not present:
                note = (f"RETIRADA_POR_LA_CASA: sin cuota en la captura de cierre de {stamp} "
                        f"(última cuota {row.get('odd_at_pivot')} a las {row.get('captured_at_utc')})")
                conn.execute("UPDATE llm_pivots SET settlement_status = ?, settlement_source = ?, "
                             "settlement_note = ?, settled_utc = ? WHERE id = ?",
                             (STATUS_WITHDRAWN, WITHDRAWN_SOURCE, note, stamp, row["id"]))
                out["retirados"].append({**row, "settlement_status": STATUS_WITHDRAWN, "settlement_note": note})
        conn.commit()
    return out


def _score_withdrawn(db_path, score_lookup, now, min_hours_after_kickoff, facts_lookup, counters) -> None:
    """Puntúa el razonamiento de los picks retirados por la casa (sin dinero): guarda `result` 1/0 y el
    marcador, pero el estado sigue `WITHDRAWN` y `profit_units` queda vacío, así que no entra en ROI ni en
    acierto de apuestas. Sirve para saber si el análisis habría acertado."""
    from datetime import timedelta

    from bet_engine.markets.goal_grid_settlement import PUSH
    from bet_engine.markets.stats_settlement import settle_any

    rows = pivots(db_path, "settlement_status = ? AND result IS NULL AND final_hg IS NULL", (STATUS_WITHDRAWN,))
    if not rows:
        return
    summaries = getattr(facts_lookup, "summaries", None)
    with closing(store._connect(db_path)) as conn:
        for row in rows:
            try:
                kickoff = datetime.fromisoformat(str(row.get("kickoff_utc")).replace("Z", "+00:00"))
            except ValueError:
                continue
            if now < kickoff + timedelta(hours=min_hours_after_kickoff):
                continue
            score = score_lookup(row["fixture_id"])
            if score is None:
                continue
            outcome = settle_any(row.get("market_family"), row.get("canonical_key"), hg=score["hg"], ag=score["ag"],
                                 facts=facts_lookup(row["fixture_id"], score) if facts_lookup else None,
                                 header=row.get("market_header_literal"), literal=row.get("selection_literal"))
            if summaries is not None:
                outcome = settlement_timing.guard(row.get("market_family"), outcome,
                                                  summaries.get(row["fixture_id"]), kickoff, now)
                if outcome == settlement_timing.WAITING:
                    continue
            if outcome is True or outcome is False:
                conn.execute("UPDATE llm_pivots SET result = ?, final_hg = ?, final_ag = ? WHERE id = ?",
                             (1 if outcome is True else 0, score["hg"], score["ag"], row["id"]))
                counters["withdrawn_scored"] += 1
            elif outcome != PUSH:
                conn.execute("UPDATE llm_pivots SET final_hg = ?, final_ag = ? WHERE id = ?",
                             (score["hg"], score["ag"], row["id"]))
        conn.commit()


def settle_pivots(db_path: Path | str, score_lookup, *, now_utc: str | None = None,
                  min_hours_after_kickoff: float = settlement_timing.FIRST_CHECK_HOURS,
                  facts_lookup=None) -> dict[str, int]:
    """Liquida pivotes pendientes con `score_lookup(fixture_id) -> {"hg", "ag"} | None` (marcadores
    locales, sin red) y les añade el CLV. Misma liquidación que `settle-paper`: goles FT y, con
    `facts_lookup(fixture_id, score) -> MatchFacts | None` (P7), córners y tarjetas FT y mitades.
    Los NOT_SUPPORTED de esas familias se reintentan y solo se reescriben si ya tienen resultado."""
    from datetime import timedelta

    from bet_engine.markets.goal_grid_settlement import PUSH
    from bet_engine.markets.stats_settlement import SUPPORTED_FAMILIES, settle_any

    counters = {"settled": 0, "void": 0, "not_supported": 0, "sin_marcador": 0, "too_early": 0, "withdrawn_scored": 0,
                "waiting_data": 0}
    if not _table_exists(db_path):
        return counters
    now = datetime.fromisoformat((now_utc or _now()).replace("Z", "+00:00"))
    _score_withdrawn(db_path, score_lookup, now, min_hours_after_kickoff, facts_lookup, counters)
    pending = pivots(db_path, "settlement_status IS NULL")
    retry = [r for r in pivots(db_path, "settlement_status = 'NOT_SUPPORTED'")
             if str(r.get("market_family") or "").upper() in SUPPORTED_FAMILIES] if facts_lookup else []
    retry_ids = {r["id"] for r in retry}
    summaries = getattr(facts_lookup, "summaries", None)
    with closing(store._connect(db_path)) as conn:
        for row in pending + retry:
            try:
                kickoff = datetime.fromisoformat(str(row.get("kickoff_utc")).replace("Z", "+00:00"))
            except ValueError:
                kickoff = None
            if kickoff is None or now < kickoff + timedelta(hours=min_hours_after_kickoff):
                counters["too_early"] += 1
                continue
            score = score_lookup(row["fixture_id"])
            if score is None:
                counters["sin_marcador"] += 1
                continue
            outcome = settle_any(row.get("market_family"), row.get("canonical_key"), hg=score["hg"], ag=score["ag"],
                                 facts=facts_lookup(row["fixture_id"], score) if facts_lookup else None,
                                 header=row.get("market_header_literal"), literal=row.get("selection_literal"))
            if summaries is not None:
                # Con el marcador recién publicado pueden faltar estadísticas: el pick espera, no se cierra.
                outcome = settlement_timing.guard(row.get("market_family"), outcome,
                                                  summaries.get(row["fixture_id"]), kickoff, now)
                if outcome == settlement_timing.WAITING:
                    counters["waiting_data"] += 1
                    continue
            if outcome is True:
                result, status, profit = 1, "SETTLED", round(float(row["odd_at_pivot"]) - 1.0, 4)
            elif outcome is False:
                result, status, profit = 0, "SETTLED", -1.0
            elif outcome == PUSH:
                result, status, profit = None, "VOID", 0.0
            else:
                result, status, profit = None, "NOT_SUPPORTED", None
                if row["id"] in retry_ids:
                    counters["not_supported"] += 1
                    continue
            odd_close, odd_close_utc = _close_odd(conn, row)
            clv = round(float(row["odd_at_pivot"]) / odd_close - 1.0, 4) if odd_close else None
            conn.execute(
                """UPDATE llm_pivots SET result = ?, settlement_status = ?, profit_units = ?, final_hg = ?,
                   final_ag = ?, settled_utc = ?, odd_close = ?, odd_close_utc = ?, clv_pct = ? WHERE id = ?""",
                (result, status, profit, score["hg"], score["ag"], now.isoformat(), odd_close, odd_close_utc,
                 clv, row["id"]))
            counters[{"SETTLED": "settled", "VOID": "void"}.get(status, "not_supported")] += 1
        conn.commit()
    return counters


MANUAL_RESULTS = {"ganada": (1, "SETTLED"), "perdida": (0, "SETTLED"), "nula": (None, "VOID")}


def pending_manual(db_path: Path | str, *, now_utc: str | None = None, min_hours_after_kickoff: float = 2.25
                   ) -> list[dict[str, Any]]:
    """Picks y pivotes ya jugados que `settle-paper` no sabe liquidar (NOT_SUPPORTED o sin liquidar),
    para cerrarlos a mano con `settle_manual`. Solo lectura."""
    from datetime import timedelta

    now = datetime.fromisoformat((now_utc or _now()).replace("Z", "+00:00"))
    out = []
    for row in pivots(db_path, "(settlement_status IS NULL OR settlement_status = 'NOT_SUPPORTED') "
                               "AND kind != ?", (KIND_ADJUSTMENT,)):
        try:
            kickoff = datetime.fromisoformat(str(row.get("kickoff_utc")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if now >= kickoff + timedelta(hours=min_hours_after_kickoff):
            out.append(row)
    return out


def settle_manual(db_path: Path | str, pivot_id: int, result: str, *, note: str | None = None,
                  now_utc: str | None = None) -> dict[str, Any]:
    """Liquida a mano un pick o pivote (decisión del usuario, 2026-12-09: «mientras haya data y se pueda
    razonar, debe ser rescatable»). `result` = ganada | perdida | nula. No pisa una liquidación automática:
    solo acepta filas sin liquidar o NOT_SUPPORTED. Añade el CLV igual que `settle_pivots`."""
    if result not in MANUAL_RESULTS:
        raise ValueError(f"resultado {result!r}: usa ganada, perdida o nula")
    rows = pivots(db_path, "id = ?", (int(pivot_id),))
    if not rows:
        raise ValueError(f"no hay pick o pivote con id {pivot_id}")
    row = rows[0]
    if row.get("settlement_status") not in (None, "NOT_SUPPORTED", STATUS_WITHDRAWN):
        raise ValueError(f"el id {pivot_id} ya está liquidado ({row['settlement_status']}, "
                         f"{row.get('settlement_source') or 'AUTO'})")
    value, status = MANUAL_RESULTS[result]
    profit = round(float(row["odd_at_pivot"]) - 1.0, 4) if value == 1 else (-1.0 if value == 0 else 0.0)
    ensure_table(db_path)
    if row.get("settlement_status") == STATUS_WITHDRAWN and row.get("settlement_note"):
        # Jugado antes de que la casa lo retirara: se liquida con su resultado y se conserva el aviso.
        note = f"{note or 'liquidado a mano'} | antes: {row['settlement_note']}"
    with closing(store._connect(db_path)) as conn:
        odd_close, odd_close_utc = _close_odd(conn, row)
        clv = round(float(row["odd_at_pivot"]) / odd_close - 1.0, 4) if odd_close else None
        conn.execute(
            """UPDATE llm_pivots SET result = ?, settlement_status = ?, profit_units = ?, settled_utc = ?,
               odd_close = ?, odd_close_utc = ?, clv_pct = ?, settlement_source = 'MANUAL', settlement_note = ?
               WHERE id = ?""",
            (value, status, profit, now_utc or _now(), odd_close, odd_close_utc, clv, note, int(pivot_id)))
        conn.commit()
    return {**row, "result": value, "settlement_status": status, "profit_units": profit, "clv_pct": clv,
            "settlement_source": "MANUAL", "settlement_note": note}


_HOUSE_CACHE: dict[str, str] = {}


def house_of(row: dict[str, Any]) -> str:
    """Casa de la corrida de la que salió el pick (por la ruta de su respuesta de cierre). Sin ruta o fuera
    de una corrida: «desconocida». Decisión del usuario 2026-12-11: los informes se separan por casa."""
    import bookmakers

    path = row.get("response_path")
    if not path:
        return "desconocida"
    key = str(path)
    if key not in _HOUSE_CACHE:
        _HOUSE_CACHE[key] = bookmakers.casa_for_path(key) or "desconocida"
    return _HOUSE_CACHE[key]


def _rows_for_house(rows: list[dict[str, Any]], casa: str | None) -> list[dict[str, Any]]:
    return rows if not casa else [r for r in rows if house_of(r) == casa]


def by_house(settled: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Acierto, lo que exige la cuota y saldo de los picks liquidados, por casa."""
    out: dict[str, dict[str, Any]] = {}
    for r in settled:
        if r.get("result") not in (0, 1):
            continue
        h = out.setdefault(house_of(r), {"n": 0, "wins": 0, "implied": 0.0, "profit": 0.0})
        h["n"] += 1
        h["wins"] += int(r["result"])
        h["implied"] += 1.0 / float(r["odd_at_pivot"])
        h["profit"] += float(r.get("profit_units") or 0.0)
    for h in out.values():
        h["implied"] = round(h["implied"] / h["n"], 4)
        h["profit"] = round(h["profit"], 4)
    return out


def pivots_report(db_path: Path | str, kind: str | None = None, casa: str | None = None) -> dict[str, Any]:
    """Resumen para decidir con datos si un carril de pivote merece stake. `kind` filtra PIVOT o
    PICK_LLM (None: ambos juntos; los AJUSTE_LLM no son apuestas y nunca entran aquí, ver
    `adjustment_report`). Las tablas antiguas sin `kind` cuentan como PIVOT."""
    rows = _rows_for_house([r for r in pick_validity.countable(pivots(db_path))
                            if (r.get("kind") or "PIVOT") != KIND_ADJUSTMENT
                            and (kind is None or (r.get("kind") or "PIVOT") == kind)], casa)
    settled = [r for r in rows if r.get("settlement_status") == "SETTLED"]
    with_clv = [float(r["clv_pct"]) for r in rows if r.get("clv_pct") is not None]
    n = len(settled)
    wins = sum(1 for r in settled if r.get("result") == 1)
    profit = round(sum(float(r["profit_units"] or 0.0) for r in settled), 4)
    roi = round(profit / n, 4) if n else None
    clv_mean = round(sum(with_clv) / len(with_clv), 4) if with_clv else None
    beat_model = [r for r in settled if r.get("p_model") is not None]
    if n < MIN_PIVOTS:
        gate = f"ACUMULANDO ({n}/{MIN_PIVOTS} liquidados)"
    elif len(with_clv) < MIN_CLV_N:
        gate = f"ACUMULANDO_CLV ({len(with_clv)}/{MIN_CLV_N} con cuota de cierre)"
    elif roi is not None and roi > 0 and clv_mean is not None and clv_mean > 0:
        gate = "LISTO_PARA_REVISION (ROI y CLV positivos: decide tú si se habilita un carril con stake)"
    else:
        gate = "NO_HABILITAR (ROI o CLV no positivos)"
    by_family: dict[str, dict[str, Any]] = {}
    for r in settled:
        fam = by_family.setdefault(r.get("market_family") or "DESCONOCIDA", {"n": 0, "wins": 0, "profit": 0.0})
        fam["n"] += 1
        fam["wins"] += 1 if r.get("result") == 1 else 0
        fam["profit"] = round(fam["profit"] + float(r["profit_units"] or 0.0), 4)
    return {
        "registered": len(rows), "settled": n, "void": sum(1 for r in rows if r.get("settlement_status") == "VOID"),
        "withdrawn": sum(1 for r in rows if r.get("settlement_status") == STATUS_WITHDRAWN),
        "pending": sum(1 for r in rows if r.get("settlement_status") is None),
        "hit_rate": round(wins / n, 4) if n else None,
        "avg_odd": round(sum(float(r["odd_at_pivot"]) for r in settled) / n, 3) if n else None,
        "profit_units_flat": profit, "roi_flat": roi,
        "clv_n": len(with_clv), "clv_mean": clv_mean,
        "pivots_with_model_p": len(beat_model),
        "by_family": by_family, "by_house": by_house(settled), "gate": gate,
    }


def adjustment_report(db_path: Path | str, casa: str | None = None) -> dict[str, Any]:
    """¿Mejora el contexto del LLM al ancla del motor? Compara, sobre ajustes y PICK_LLM liquidados,
    el Brier del ancla (`p_anchor`) con el del ancla ajustada (`p_llm`). Solo los ajustes con pp
    distinto de 0 dicen algo: con pp 0 ambos Brier coinciden. Es la evidencia para decidir si el
    umbral del PICK_LLM (`pp_para_pick_llm`) puede bajar o debe subir; nunca cambia nada solo."""
    every = _rows_for_house(pick_validity.countable(pivots(db_path)), casa)
    rows = [r for r in every
            if (r.get("kind") or "PIVOT") in (KIND_ADJUSTMENT, "PICK_LLM")
            and r.get("settlement_status") == "SETTLED" and r.get("result") in (0, 1)
            and r.get("p_anchor") is not None and r.get("p_llm") is not None]
    registered = [r for r in every if (r.get("kind") or "PIVOT") == KIND_ADJUSTMENT]
    moved = [r for r in rows if abs(float(r.get("context_pp") or 0.0)) > 1e-9]

    def brier(key: str, sample: list[dict[str, Any]]) -> float | None:
        if not sample:
            return None
        return round(sum((float(r[key]) - int(r["result"])) ** 2 for r in sample) / len(sample), 5)

    # Acierto de dirección: el ajuste empujó hacia el lado que ocurrió.
    right = sum(1 for r in moved if (float(r["context_pp"]) > 0) == (int(r["result"]) == 1))
    b_anchor, b_llm = brier("p_anchor", moved), brier("p_llm", moved)
    n = len(moved)
    if n < MIN_ADJUSTMENTS:
        gate = f"ACUMULANDO ({n}/{MIN_ADJUSTMENTS} ajustes liquidados con pp distinto de 0)"
    elif b_llm is not None and b_anchor is not None and b_llm < b_anchor:
        gate = "EL_CONTEXTO_MEJORA_AL_ANCLA (decide tú si se baja el umbral del PICK_LLM)"
    else:
        gate = "EL_CONTEXTO_NO_MEJORA_AL_ANCLA (no bajar el umbral del PICK_LLM)"
    return {
        "registered": len(registered),
        "settled": len(rows), "settled_with_pp": n,
        "mean_abs_pp": round(sum(abs(float(r["context_pp"])) for r in moved) / n, 2) if n else None,
        "mean_pp": round(sum(float(r.get("context_pp") or 0.0) for r in rows) / len(rows), 2) if rows else None,
        "direction_hit_rate": round(right / n, 4) if n else None,
        "brier_anchor": b_anchor, "brier_adjusted": b_llm,
        "gate": gate,
    }


MIN_PRICE_SHADOW_FIXTURES = 100


def price_shadow_report(db_path: Path | str, casa: str | None = None) -> dict[str, Any]:
    """En sombra (auditoría, 2026-12-25): ¿acierta más el ancla con el empuje de rachas o solo el precio? Compara el
    Brier de `p_anchor` con el de `p_price` en las selecciones liquidadas donde difieren, una vez por selección y
    partido. No cambia ningún ancla: el empuje se retira o se queda cuando lo decidas con estos datos."""
    seen: dict[tuple, dict[str, Any]] = {}
    for r in _rows_for_house(pick_validity.countable(pivots(db_path)), casa):
        if (r.get("settlement_status") == "SETTLED" and r.get("result") in (0, 1) and r.get("p_price") is not None
                and r.get("p_anchor") is not None and abs(r["p_anchor"] - r["p_price"]) > 1e-6):
            seen[(r["fixture_id"], r["selection_id"])] = r
    rows = list(seen.values())
    fixtures = len({r["fixture_id"] for r in rows})

    def brier(key: str) -> float | None:
        return round(sum((float(r[key]) - int(r["result"])) ** 2 for r in rows) / len(rows), 5) if rows else None

    with_data, price = brier("p_anchor"), brier("p_price")
    if fixtures < MIN_PRICE_SHADOW_FIXTURES:
        gate = f"ACUMULANDO ({fixtures}/{MIN_PRICE_SHADOW_FIXTURES} partidos)"
    else:
        gate = "EL_PRECIO_SOLO_ES_IGUAL_O_MEJOR (candidato a quitar el empuje)" if price <= with_data else "EL_EMPUJE_MEJORA_AL_PRECIO"
    return {"selections": len(rows), "fixtures": fixtures, "brier_anchor": with_data, "brier_price_only": price,
            "gate": gate}


KIND_BACKUP = pick_validity.KIND_BACKUP
# Respaldos de los candidatos `extra` de lotes grandes (decisión del usuario, 2026-12-23): se miden aparte y no
# se juegan hasta tener esta muestra. Al llegar, decide el usuario; nada cambia solo.
MIN_EXTRA_BACKUPS = 30


def paper_backup_fixtures(shortlist_rows: Iterable[dict[str, Any]]) -> set[int]:
    """Partidos cuyo último candidato del LLM es `role = extra`: su respaldo va en papel."""
    latest: dict[int, tuple[tuple[str, int], str]] = {}
    for r in shortlist_rows:
        if r.get("origin") == "PYTHON" or r.get("role") == "paper":
            continue
        stamp = (str(r.get("created_at_utc") or ""), int(r.get("id") or 0))
        if r["fixture_id"] not in latest or stamp >= latest[r["fixture_id"]][0]:
            latest[r["fixture_id"]] = (stamp, str(r.get("role") or ""))
    return {fid for fid, (_, role) in latest.items() if role == "extra"}


def _lineup_doc(row: dict[str, Any]) -> dict[str, Any]:
    try:
        doc = json.loads(row.get("lineup_json") or "{}")
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def lineup_signals_report(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Acierto de los respaldos vigentes según lo que el cierre declaró sobre el once (2026-12-25). Solo mide.
    Un pick puede estar en varias señales. Los anteriores a la regla no declararon nada y no aparecen."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if r.get("lineup_json") is None:
            continue
        doc = _lineup_doc(r)
        keys = list(doc.get("senales") or [])
        if doc.get("prensa_contradictoria"):
            keys.append("PRENSA_CONTRADICTORIA")
        if doc.get("sin_declarar"):
            keys.append("SIN_DECLARAR")
        for key in keys or ["NINGUNA"]:
            groups.setdefault(key, []).append(r)
    return {k: _paper_summary(v) for k, v in sorted(groups.items())}


def veto_relation_report(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Acierto de los respaldos vigentes según su relación declarada con el veto del propio cierre. Solo mide."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if r.get("veto_relation"):
            groups.setdefault(r["veto_relation"], []).append(r)
    return {k: _paper_summary(v) for k, v in sorted(groups.items())}


def reason_flags_report(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Acierto de los respaldos vigentes con y sin avisos del control de motivos (2027-01-02), y por tipo de aviso.
    Un pick puede estar en varios tipos. Los anteriores al control no se revisaron y no aparecen. Solo mide."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        try:
            doc = json.loads(r.get("reason_flags") or "null")
        except ValueError:
            doc = None
        if not isinstance(doc, dict) or not doc.get("ficha"):
            continue
        codes = {a["codigo"] for a in doc.get("avisos") or []}
        for key in ({"CON_AVISO"} | codes) if codes else {"SIN_AVISO"}:
            groups.setdefault(key, []).append(r)
    return {k: _paper_summary(v) for k, v in sorted(groups.items())}


def _paper_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out = _extra_summary(rows)
    if out["settled"] >= MIN_EXTRA_BACKUPS:
        out["gate"] = "MUESTRA_COMPLETA (decide tú si cambia la regla)"
    return out


def _extra_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    settled = [r for r in rows if r.get("settlement_status") == "SETTLED" and r.get("result") in (0, 1)]
    n = len(settled)
    return {
        "registered": len(rows), "settled": n,
        "hit_rate": round(sum(int(r["result"]) for r in settled) / n, 4) if n else None,
        "implied_by_odds": round(sum(1.0 / float(r["odd_at_pivot"]) for r in settled) / n, 4) if n else None,
        "profit_units_flat": round(sum(float(r["profit_units"] or 0.0) for r in settled), 4),
        "gate": (f"ACUMULANDO ({n}/{MIN_EXTRA_BACKUPS} liquidados)" if n < MIN_EXTRA_BACKUPS
                 else "MUESTRA_COMPLETA (decide tú si se juegan)"),
    }


def backup_report(db_path: Path | str, casa: str | None = None, *, now_utc: str | None = None) -> dict[str, Any]:
    """¿Lo más probable tras el análisis acierta más de lo que exige la cuota? (pick de respaldo,
    decisión del usuario 2026-12-08). Compara el acierto real de los RESPALDO liquidados con:
    - la probabilidad que exige la cuota (1/cuota media): por encima = gana dinero a la larga;
    - el ancla media (precio sin margen o p calibrada): por encima = el análisis elige mejor que el
      precio aunque no llegue a cubrir el margen de Bwin.
    Y el Brier del ancla frente al del ancla ajustada por el analista. Nunca habilita nada solo."""
    # Uno por partido: si el sin-xi y el T-75 registraron respaldo, cuenta el último (el más informado). Los
    # registrados tras el inicio y los descartados por un cierre posterior no cuentan (`pick_validity`).
    current_all = [r for r in epoch.current_rows(pivots(db_path)) if (r.get("kind") or "PIVOT") == KIND_BACKUP]
    all_backups = _rows_for_house(current_all, casa)
    in_time = pick_validity.countable(all_backups)
    discarded = discarded_backups(db_path)
    latest = pick_validity.current_backups(in_time, discarded)
    paper = paper_backup_fixtures(store.fetch_shortlist_candidates(db_path))
    extra_rows = [r for r in latest.values() if r["fixture_id"] in paper]
    rows = [r for r in latest.values() if r["fixture_id"] not in paper]
    # 2026-12-25: los que esperan el once por prensa contradictoria tampoco se juegan; se miden aparte.
    waiting = [r for r in rows if pick_validity.waits_lineup(r)]
    rows = [r for r in rows if not pick_validity.waits_lineup(r)]
    # Respaldos que la casa retiró antes del inicio (cualquiera, aunque luego hubiera sustituto): se cuentan
    # aparte y su acierto «de razonamiento» (sin dinero) tampoco entra en el acierto de apuestas.
    withdrawn_all = [r for r in in_time if r.get("settlement_status") == STATUS_WITHDRAWN]
    scored_w = [r for r in withdrawn_all if r.get("result") in (0, 1)]
    settled = [r for r in rows if r.get("settlement_status") == "SETTLED" and r.get("result") in (0, 1)]
    # El freno es uno solo para todo el carril: no se parte por casa.
    # 2027-01-02: desde la fecha de `config/fija_dia.json` solo cuenta la fija del día, con su propio freno desde 0.
    from bet_engine.ledger import daily_pick

    lane_rows = [r for fid, r in pick_validity.current_backups(current_all, discarded).items()
                 if fid not in paper and not pick_validity.waits_lineup(r) and not daily_pick.in_force(r.get("kickoff_utc"))]
    lane_v1 = backup_lane_status(lane_rows, reviews=lane_reviews(db_path), now_utc=now_utc)
    lane_v2 = (backup_lane_status(daily_pick.lane_rows(db_path, now_utc), now_utc=now_utc,
                                  reviews=lane_reviews(db_path, daily_pick.LANE_DAY)) if daily_pick.start() else None)
    n = len(settled)
    wins = sum(int(r["result"]) for r in settled)
    with_clv = [float(r["clv_pct"]) for r in rows if r.get("clv_pct") is not None]

    def mean(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 4) if values else None

    hit = round(wins / n, 4) if n else None
    implied = mean([1.0 / float(r["odd_at_pivot"]) for r in settled])
    anchor = mean([float(r["p_anchor"]) for r in settled if r.get("p_anchor") is not None])
    profit = round(sum(float(r["profit_units"] or 0.0) for r in settled), 4)
    roi = round(profit / n, 4) if n else None
    clv = mean(with_clv)
    with_p = [r for r in settled if r.get("p_anchor") is not None and r.get("p_llm") is not None]

    def brier(key: str) -> float | None:
        return (round(sum((float(r[key]) - int(r["result"])) ** 2 for r in with_p) / len(with_p), 5)
                if with_p else None)

    if n < MIN_PIVOTS:
        gate = f"ACUMULANDO ({n}/{MIN_PIVOTS} liquidados)"
    elif implied is not None and hit > implied and roi is not None and roi > 0 and (clv is None or clv > 0):
        gate = "ACIERTA_MAS_QUE_LA_CUOTA (ROI positivo: decide tú si merece stake)"
    elif anchor is not None and hit > anchor:
        gate = "MEJOR_QUE_EL_PRECIO_SIN_MARGEN (el análisis elige bien, pero no cubre el margen de Bwin)"
    else:
        gate = "NO_SUPERA_AL_PRECIO (acierta lo que ya dice la cuota)"
    by_family: dict[str, dict[str, Any]] = {}
    for r in settled:
        fam = by_family.setdefault(r.get("market_family") or "DESCONOCIDA", {"n": 0, "wins": 0, "profit": 0.0})
        fam["n"] += 1
        fam["wins"] += int(r["result"])
        fam["profit"] = round(fam["profit"] + float(r["profit_units"] or 0.0), 4)
    return {
        "registered": len(rows), "settled": n,
        "void": sum(1 for r in rows if r.get("settlement_status") == "VOID"),
        "withdrawn": len(withdrawn_all), "withdrawn_scored": len(scored_w),
        "withdrawn_hit_rate": (round(sum(int(r["result"]) for r in scored_w) / len(scored_w), 4) if scored_w else None),
        "pending": sum(1 for r in rows if r.get("settlement_status") is None),
        # No cuentan en nada: registrados a la hora del inicio o después, y descartados por un cierre posterior.
        "late": len({r["fixture_id"] for r in all_backups if pick_validity.is_late(r)}),
        "discarded": len({r["fixture_id"] for r in in_time} & set(discarded)),
        "hit_rate": hit, "implied_by_odds": implied, "mean_anchor": anchor,
        "avg_odd": mean([float(r["odd_at_pivot"]) for r in settled]),
        "profit_units_flat": profit, "roi_flat": roi, "clv_n": len(with_clv), "clv_mean": clv,
        "brier_anchor": brier("p_anchor"), "brier_adjusted": brier("p_llm"),
        "by_family": by_family, "by_house": by_house(settled), "gate": gate,
        "extra_big_batches": _extra_summary(extra_rows), "pinnacle": pinnacle_mark.report(rows),
        "waiting_lineup": _paper_summary(waiting), "lineup_signals": lineup_signals_report(list(latest.values())),
        "veto_relation": veto_relation_report(list(latest.values())),
        "reason_flags": reason_flags_report(list(latest.values())),
        # `lane` = el freno que manda hoy; los dos por separado y el balance, para la consola.
        "lane": lane_v2 if daily_pick.in_force(now_utc or _now()) else lane_v1,
        "lane_v1": lane_v1, "lane_v2": lane_v2,
        "balance": daily_pick.balance(lane_rows, lane_v2, db_path, now_utc),
    }


# Respaldo jugable (decisión del usuario, 2026-12-10): es el único carril en positivo (13/17 a ~1,45), así que se
# juega a la unidad mínima mientras llega a MIN_PIVOTS. Freno: si la caída desde el máximo del saldo acumulado
# llega a BACKUP_STOP_LOSS_UNITS, se pausa (vuelve a papel) hasta la revisión. Nunca sube la unidad solo.
BACKUP_STAKE_UNITS = 1.0
BACKUP_STOP_LOSS_UNITS = 6.0
LANE_BACKUP = "RESPALDO"

LANE_PLAYABLE, LANE_HELD, LANE_PAUSED = "JUGABLE", "RETENIDO", "PAUSADO"

_LANE_SCHEMA = """
CREATE TABLE IF NOT EXISTS lane_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lane TEXT NOT NULL,
    reviewed_at_utc TEXT NOT NULL,
    note TEXT NOT NULL,
    balance_units REAL,
    drawdown_units REAL
);
"""


def lane_reviews(db_path: Path | str, lane: str = LANE_BACKUP) -> list[dict[str, Any]]:
    """Revisiones con las que el usuario reactivó el carril. Solo lectura; [] si aún no hay ninguna."""
    if not Path(db_path).is_file():
        return []
    with closing(store._connect(db_path)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lane_reviews'").fetchone() is None:
            return []
        return [dict(r) for r in conn.execute("SELECT * FROM lane_reviews WHERE lane = ? ORDER BY reviewed_at_utc, id",
                                              (lane,))]


def backup_lane_status(rows: list[dict[str, Any]], *, reviews: Iterable[dict[str, Any]] = (),
                       now_utc: str | None = None) -> dict[str, Any]:
    """Saldo acumulado del respaldo en orden de partido, máximo, caída y si sigue jugable.

    Auditoría del 2026-12-25: el freno saltó el 13-12, se siguieron registrando apuestas y se reactivó solo el
    15-12 porque los picks en papel ganaron. Ahora:
    - **PAUSADO** es permanente: basta con que la caída haya llegado al límite una vez. Solo lo levanta una
      revisión del usuario (`ledger_cli.py lane-resume`), y desde ella el máximo y la caída empiezan de cero.
    - **RETENIDO**: contando como perdidos los picks ya empezados y sin liquidar, la caída llegaría al límite. Es
      temporal: se resuelve al liquidarlos. En las dos situaciones no se juega nada nuevo.
    `status` empieza por «PAUSADO» en ambas porque la consola lo lee así; `state` las distingue."""
    settled = sorted((r for r in rows if r.get("profit_units") is not None and r.get("settlement_status") != STATUS_WITHDRAWN),
                     key=lambda r: (str(r.get("kickoff_utc") or ""), r.get("id") or 0))
    now = now_utc or _now()
    in_play = [r for r in rows if r.get("settlement_status") is None and r.get("profit_units") is None
               and pick_validity.has_started(r.get("kickoff_utc"), now)]
    stops = [s for s in (pick_validity.parse_utc(x.get("reviewed_at_utc")) for x in reviews) if s]
    balance = peak = worst = 0.0
    paused_since: str | None = None
    drawdown_at_pause: float | None = None

    def known_at(row: dict[str, Any]) -> datetime | None:
        return pick_validity.parse_utc(row.get("settled_utc")) or pick_validity.parse_utc(row.get("kickoff_utc"))

    pending = list(settled)
    for stop in [*sorted(stops), None]:
        # Lo que ya se conocía al revisar va antes de la revisión, aunque se jugara a la vez que otros.
        batch = [r for r in pending if stop is None or (known_at(r) is not None and known_at(r) <= stop)]
        pending = [r for r in pending if r not in batch]
        for r in batch:
            balance += float(r.get("profit_units") or 0.0) * BACKUP_STAKE_UNITS
            peak = max(peak, balance)
            worst = max(worst, peak - balance)
            if paused_since is None and round(peak - balance, 4) >= BACKUP_STOP_LOSS_UNITS:
                paused_since, drawdown_at_pause = r.get("kickoff_utc"), round(peak - balance, 4)
        if stop is not None:
            peak, paused_since, drawdown_at_pause = balance, None, None
    drawdown = round(peak - balance, 4)
    if_lost = round(drawdown + len(in_play) * BACKUP_STAKE_UNITS, 4)
    if paused_since is not None:
        state = LANE_PAUSED
        day = epoch.madrid_day(paused_since)
        status = (f"PAUSADO (la caída llegó a {drawdown_at_pause:.1f} u" + (f" el {day:%d-%m-%Y}" if day else "")
                  + ": vuelve a papel hasta que lo revises y lo reactives)")
    elif if_lost >= BACKUP_STOP_LOSS_UNITS and in_play:
        state = LANE_HELD
        status = (f"PAUSADO (retenido: {len(in_play)} pick(s) empezados sin liquidar; si se pierden, la caída sería de "
                  f"{if_lost:.1f} u. Liquida los resultados)")
    else:
        state = LANE_PLAYABLE
        status = "JUGABLE a {:.0f} u (caída actual {:.1f} u de {:.0f} u de freno)".format(
            BACKUP_STAKE_UNITS, drawdown, BACKUP_STOP_LOSS_UNITS)
    return {
        "stake_units": BACKUP_STAKE_UNITS, "stop_loss_units": BACKUP_STOP_LOSS_UNITS,
        "balance_units": round(balance, 4), "peak_units": round(peak, 4),
        "drawdown_units": drawdown, "max_drawdown_units": round(worst, 4),
        "state": state, "playable": state == LANE_PLAYABLE, "paused_since_utc": paused_since,
        "drawdown_at_pause_units": drawdown_at_pause,
        "in_play": len(in_play), "drawdown_if_in_play_lost": if_lost,
        "last_review_utc": max(stops).isoformat() if stops else None,
        "status": status,
    }


def resume_backup_lane(db_path: Path | str, note: str, *, now_utc: str | None = None) -> dict[str, Any]:
    """Reactiva el carril pausado tras la revisión del usuario. Exige un motivo escrito y solo actúa si está
    PAUSADO: un RETENIDO se resuelve liquidando los resultados. El freno vuelve a contar desde aquí."""
    if not str(note or "").strip():
        raise ValueError("falta el motivo de la revisión")
    from bet_engine.ledger import daily_pick

    lane = backup_report(db_path, now_utc=now_utc)["lane"]
    if lane["state"] != LANE_PAUSED:
        raise ValueError(f"el carril no está en pausa por el freno ({lane['status']})")
    ensure_table(db_path)
    with closing(store._connect(db_path)) as conn:
        conn.execute("INSERT INTO lane_reviews (lane, reviewed_at_utc, note, balance_units, drawdown_units) "
                     "VALUES (?, ?, ?, ?, ?)",
                     (daily_pick.LANE_DAY if daily_pick.in_force(now_utc or _now()) else LANE_BACKUP,
                      now_utc or _now(), note.strip(), lane["balance_units"], lane["drawdown_units"]))
        conn.commit()
    return backup_report(db_path, now_utc=now_utc)["lane"]
