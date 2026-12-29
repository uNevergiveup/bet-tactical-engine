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

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from bet_engine.ledger import epoch, store
from bet_engine.ledger.settle_timing import MIN_HOURS_AFTER_KICKOFF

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
                              ("analyst", "TEXT"), ("analyst_origin", "TEXT")):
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
                  response_path: str | None = None, kind: str = "PIVOT") -> dict[str, int]:
    """Registra pivotes ya resueltos. Idempotente por (fixture, refresh, selección): repetir
    `check-cierre-decision` actualiza motivo, ajustes y, mientras no esté liquidado, la cuota y el modelo
    (la decisión vigente manda). Las filas del mismo refresh y tipo que la nueva respuesta ya no incluye
    se borran si siguen sin liquidar; las liquidadas se conservan."""
    ensure_table(db_path)
    counters = {"inserted": 0, "updated": 0}
    group = _KIND_GROUPS.get(kind, (kind,))
    from bet_engine.analytics import analyst_mark

    analyst, analyst_origin = analyst_mark.markdown_file_mark(response_path)
    analyst = analyst or analyst_mark.UNDECLARED
    analyst_origin = analyst_origin or analyst_mark.ORIGIN_UNDECLARED
    keep_ids = {p["selection_id"] for p in pivots}
    with closing(store._connect(db_path)) as conn:
        for p in pivots:
            existing = conn.execute(
                "SELECT id FROM llm_pivots WHERE fixture_id = ? AND refresh_id = ? AND selection_id = ?",
                (int(fixture_id), str(refresh_id), p["selection_id"])).fetchone()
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
                   "kickoff_utc": kickoff_utc, "registered_at_utc": _now(), "response_path": response_path,
                   "kind": kind, "analyst": analyst, "analyst_origin": analyst_origin,
                   "p_llm": p.get("p_llm"), "p_anchor": p.get("p_anchor"),
                   "anchor_source": p.get("anchor_source"), "context_pp": p.get("context_pp"),
                   **{k: p.get(k) for k in ("selection_id", "reason", "market_family", "canonical_key",
                                             "market_header_literal", "selection_literal",
                                             "settlement_status_contract", "odd_at_pivot", "captured_at_utc",
                                             "p_model", "fair_odd_model")}}
            conn.execute(f"INSERT INTO llm_pivots ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                         tuple(row.values()))
            counters["inserted"] += 1
        if keep_ids:
            marks = ", ".join("?" for _ in group)
            stale = conn.execute(
                f"SELECT id, selection_id FROM llm_pivots WHERE fixture_id = ? AND refresh_id = ? "
                f"AND kind IN ({marks}) AND settlement_status IS NULL", (int(fixture_id), str(refresh_id), *group))
            for row in stale.fetchall():
                if row["selection_id"] not in keep_ids:
                    conn.execute("DELETE FROM llm_pivots WHERE id = ?", (row["id"],))
                    counters["removed"] = counters.get("removed", 0) + 1
        if pivots:
            from bet_engine.ledger import artifact_store

            artifact_store.ensure(conn)
            artifact_store.store_closing(conn, response_path, int(fixture_id))
        conn.commit()
    return counters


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
            if outcome is True or outcome is False:
                conn.execute("UPDATE llm_pivots SET result = ?, final_hg = ?, final_ag = ? WHERE id = ?",
                             (1 if outcome is True else 0, score["hg"], score["ag"], row["id"]))
                counters["withdrawn_scored"] += 1
            elif outcome != PUSH:
                conn.execute("UPDATE llm_pivots SET final_hg = ?, final_ag = ? WHERE id = ?",
                             (score["hg"], score["ag"], row["id"]))
        conn.commit()


def settle_pivots(db_path: Path | str, score_lookup, *, now_utc: str | None = None,
                  min_hours_after_kickoff: float = MIN_HOURS_AFTER_KICKOFF, facts_lookup=None) -> dict[str, int]:
    """Liquida pivotes pendientes con `score_lookup(fixture_id) -> {"hg", "ag"} | None` (marcadores
    locales, sin red) y les añade el CLV. Misma liquidación que `settle-paper`: goles FT y, con
    `facts_lookup(fixture_id, score) -> MatchFacts | None` (P7), córners y tarjetas FT y mitades.
    Los NOT_SUPPORTED de esas familias se reintentan y solo se reescriben si ya tienen resultado."""
    from datetime import timedelta

    from bet_engine.markets.goal_grid_settlement import PUSH
    from bet_engine.markets.stats_settlement import SUPPORTED_FAMILIES, settle_any

    counters = {"settled": 0, "void": 0, "not_supported": 0, "sin_marcador": 0, "too_early": 0, "withdrawn_scored": 0}
    if not _table_exists(db_path):
        return counters
    now = datetime.fromisoformat((now_utc or _now()).replace("Z", "+00:00"))
    _score_withdrawn(db_path, score_lookup, now, min_hours_after_kickoff, facts_lookup, counters)
    pending = pivots(db_path, "settlement_status IS NULL")
    retry = [r for r in pivots(db_path, "settlement_status = 'NOT_SUPPORTED'")
             if str(r.get("market_family") or "").upper() in SUPPORTED_FAMILIES] if facts_lookup else []
    retry_ids = {r["id"] for r in retry}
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


def pending_manual(db_path: Path | str, *, now_utc: str | None = None, min_hours_after_kickoff: float = MIN_HOURS_AFTER_KICKOFF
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
    rows = _rows_for_house([r for r in epoch.current_rows(pivots(db_path))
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
    every = _rows_for_house(epoch.current_rows(pivots(db_path)), casa)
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


KIND_BACKUP = "RESPALDO"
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


def backup_report(db_path: Path | str, casa: str | None = None) -> dict[str, Any]:
    """¿Lo más probable tras el análisis acierta más de lo que exige la cuota? (pick de respaldo,
    decisión del usuario 2026-12-08). Compara el acierto real de los RESPALDO liquidados con:
    - la probabilidad que exige la cuota (1/cuota media): por encima = gana dinero a la larga;
    - el ancla media (precio sin margen o p calibrada): por encima = el análisis elige mejor que el
      precio aunque no llegue a cubrir el margen de Bwin.
    Y el Brier del ancla frente al del ancla ajustada por el analista. Nunca habilita nada solo."""
    # Uno por partido: si el sin-xi y el T-75 registraron respaldo, cuenta el último (el más informado).
    latest: dict[int, dict[str, Any]] = {}
    for r in _rows_for_house(epoch.current_rows(pivots(db_path)), casa):
        if (r.get("kind") or "PIVOT") != KIND_BACKUP:
            continue
        prev = latest.get(r["fixture_id"])
        if prev is None or (r.get("registered_at_utc") or "", r["id"]) > (prev.get("registered_at_utc") or "", prev["id"]):
            latest[r["fixture_id"]] = r
    paper = paper_backup_fixtures(store.fetch_shortlist_candidates(db_path))
    extra_rows = [r for r in latest.values() if r["fixture_id"] in paper]
    rows = [r for r in latest.values() if r["fixture_id"] not in paper]
    # Respaldos que la casa retiró antes del inicio (cualquiera, aunque luego hubiera sustituto): se cuentan
    # aparte y su acierto «de razonamiento» (sin dinero) tampoco entra en el acierto de apuestas.
    withdrawn_all = [r for r in _rows_for_house(epoch.current_rows(pivots(db_path)), casa)
                     if (r.get("kind") or "PIVOT") == KIND_BACKUP and r.get("settlement_status") == STATUS_WITHDRAWN]
    scored_w = [r for r in withdrawn_all if r.get("result") in (0, 1)]
    settled = [r for r in rows if r.get("settlement_status") == "SETTLED" and r.get("result") in (0, 1)]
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
        "hit_rate": hit, "implied_by_odds": implied, "mean_anchor": anchor,
        "avg_odd": mean([float(r["odd_at_pivot"]) for r in settled]),
        "profit_units_flat": profit, "roi_flat": roi, "clv_n": len(with_clv), "clv_mean": clv,
        "brier_anchor": brier("p_anchor"), "brier_adjusted": brier("p_llm"),
        "by_family": by_family, "by_house": by_house(settled), "gate": gate,
        "extra_big_batches": _extra_summary(extra_rows),
        "lane": backup_lane_status(settled),
    }


# Respaldo jugable (decisión del usuario, 2026-12-10): es el único carril en positivo (13/17 a ~1,45), así que se
# juega a la unidad mínima mientras llega a MIN_PIVOTS. Freno: si la caída desde el máximo del saldo acumulado
# llega a BACKUP_STOP_LOSS_UNITS, se pausa (vuelve a papel) hasta la revisión. Nunca sube la unidad solo.
BACKUP_STAKE_UNITS = 1.0
BACKUP_STOP_LOSS_UNITS = 6.0


def backup_lane_status(settled: list[dict[str, Any]]) -> dict[str, Any]:
    """Saldo acumulado del respaldo en orden de partido, máximo, caída actual y si sigue jugable."""
    ordered = sorted(settled, key=lambda r: (str(r.get("kickoff_utc") or ""), r.get("id") or 0))
    balance = peak = 0.0
    worst = 0.0
    for r in ordered:
        balance += float(r.get("profit_units") or 0.0) * BACKUP_STAKE_UNITS
        peak = max(peak, balance)
        worst = max(worst, peak - balance)
    drawdown = round(peak - balance, 4)
    paused = drawdown >= BACKUP_STOP_LOSS_UNITS
    return {
        "stake_units": BACKUP_STAKE_UNITS, "stop_loss_units": BACKUP_STOP_LOSS_UNITS,
        "balance_units": round(balance, 4), "peak_units": round(peak, 4),
        "drawdown_units": drawdown, "max_drawdown_units": round(worst, 4),
        "status": ("PAUSADO (caída de {:.1f} u desde el máximo: vuelve a papel hasta la revisión)".format(drawdown)
                   if paused else
                   "JUGABLE a {:.0f} u (caída actual {:.1f} u de {:.0f} u de freno)".format(
                       BACKUP_STAKE_UNITS, drawdown, BACKUP_STOP_LOSS_UNITS)),
    }
