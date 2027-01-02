"""Apuestas que el usuario ya colocó en Bwin (registro manual, sin red).

Por qué existe: el cierre a T-75 reevalúa cada pick con la cuota de ese momento. Si el usuario
apostó días antes a 2,10 y la cuota bajó a 1,80, el cierre diría "NO BET" como si fuera a entrar
ahora. Con este registro el cierre sabe que la apuesta ya está hecha y:

- no la reevalúa por precio: se mantiene (una apuesta colocada no se puede deshacer);
- anota el movimiento de cuota y el CLV (`odd_taken / odd_now − 1`): positivo = entró a mejor
  precio que el mercado posterior, la mejor señal de que el pick tenía valor;
- solo aconseja sobre dinero NUEVO: si a la cuota actual el motor ya no autoriza, "no añadas más";
  si autoriza, cuánto queda hasta el stake del motor (nunca más, regla de monotonía).

Resultado de cada apuesta (auditoría, 2026-12-25: las 28 seguían «ABIERTA»): `with_results` lo lee de la
liquidación del pick, con la cuota a la que tú entraste, y `balance` da tu saldo real, aparte del de los picks.
Se calcula al leer, sin escribir: si una liquidación se corrige, el saldo cambia solo. La columna `status` no se usa
para esto (la captura de cierre la lee).

Tabla aditiva `placed_bets` (CREATE TABLE IF NOT EXISTS); no toca otras tablas.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from bet_engine.ledger import store

MAX_STAKE_PCT = 3.0  # tope por partido del motor; un registro por encima es casi seguro un error
FLAT_MOVE = 0.005  # |movimiento| < 0,5 % se considera sin cambio
# Cuota de cierre = captura a <= 30 min del inicio (misma ventana que `hour-batch-close-capture`, que ya no
# captura a menos de 2 min).
CLOSE_WINDOW_MIN = 30
CLOSE_LAST_CALL_MIN = 2
CLOSE_STAGE = "CIERRE_MERCADO"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS placed_bets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    selection_id TEXT NOT NULL,
    odd_taken REAL NOT NULL,
    stake_pct REAL NOT NULL,
    stake_amount REAL,
    placed_at_utc TEXT NOT NULL,
    market_header_literal TEXT,
    selection_literal TEXT,
    note TEXT,
    odd_last_seen REAL,
    odd_last_seen_at_utc TEXT,
    clv_pct REAL,
    status TEXT NOT NULL DEFAULT 'ABIERTA',
    created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_placed_fixture ON placed_bets(fixture_id, selection_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def ensure_table(db_path: Path | str) -> None:
    store.init_db(db_path)
    with closing(store._connect(db_path)) as conn:
        conn.executescript(_SCHEMA)
        conn.commit()


def _literals(conn, fixture_id: int, selection_id: str) -> tuple[str | None, str | None, float | None]:
    """Mercado, selección y última cuota conocida en `bwin_quotes` (para confirmar qué se registra)."""
    row = conn.execute(
        """SELECT q.market_header_literal, q.selection_literal, q.odd FROM bwin_quotes q
           LEFT JOIN bwin_snapshots s ON s.txt_sha256 = q.snapshot_sha256 AND s.fixture_id = q.fixture_id
           WHERE q.fixture_id = ? AND q.selection_id = ?
           ORDER BY s.captured_at_utc DESC LIMIT 1""",
        (fixture_id, selection_id),
    ).fetchone()
    return (row[0], row[1], row[2]) if row else (None, None, None)


def record_placed_bet(db_path: Path | str, *, fixture_id: int, selection_id: str, odd: float, stake_pct: float,
                      stake_amount: float | None = None, placed_at_utc: str | None = None,
                      note: str | None = None) -> dict[str, Any]:
    """Registra una apuesta colocada. Devuelve la fila con los literales encontrados (o avisos)."""
    if not odd or float(odd) <= 1.0:
        raise ValueError("CUOTA_INVALIDA: la cuota debe ser mayor que 1")
    if not stake_pct or not 0.0 < float(stake_pct) <= MAX_STAKE_PCT:
        raise ValueError(f"STAKE_INVALIDO: el stake debe estar entre 0 y {MAX_STAKE_PCT} % del bank")
    ensure_table(db_path)
    with closing(store._connect(db_path)) as conn:
        header, selection, odd_seen = _literals(conn, int(fixture_id), str(selection_id))
        row = {
            "fixture_id": int(fixture_id), "selection_id": str(selection_id), "odd_taken": float(odd),
            "stake_pct": float(stake_pct), "stake_amount": stake_amount, "placed_at_utc": placed_at_utc or _now(),
            "market_header_literal": header, "selection_literal": selection, "note": note,
            "status": "ABIERTA", "created_at_utc": _now(),
        }
        cur = conn.execute(f"INSERT INTO placed_bets ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                           tuple(row.values()))
        conn.commit()
    warnings = _lane_warnings(db_path, int(fixture_id), str(selection_id))
    if header is None:
        warnings.append("SELECCION_NO_ENCONTRADA_EN_EL_LEDGER: revisa fixture_id y selection_id")
    elif odd_seen and abs(float(odd) / float(odd_seen) - 1.0) > 0.10:
        warnings.append(f"CUOTA_MUY_DISTINTA_A_LA_CAPTURADA({odd_seen})")
    return {**row, "id": cur.lastrowid, "warnings": warnings}


def _lane_warnings(db_path: Path | str, fixture_id: int, selection_id: str) -> list[str]:
    """Avisos del freno al registrar una apuesta. No impiden el registro: la apuesta ya está hecha y no apuntarla
    falsearía tu saldo (auditoría, 2026-12-25: dos apuestas entraron con el freno puesto y sin aviso)."""
    from bet_engine.ledger import daily_pick, llm_pivots, pick_validity

    try:
        report = llm_pivots.backup_report(db_path)
        lane, fixed = report["lane"], []
        mine = llm_pivots.pivots(db_path, "fixture_id = ?", (fixture_id,))
        by_day = bool(mine) and daily_pick.in_force(mine[-1].get("kickoff_utc"))
        if by_day:
            lane = report["lane_v2"]
            fixed = [d for d in daily_pick.view(db_path)["fijas_dia"] if d["fixture_id"] == fixture_id
                     and d["selection_id"] == selection_id]
        dropped = llm_pivots.discarded_backups(db_path).get(fixture_id)
        rows = llm_pivots.pivots(db_path, "fixture_id = ? AND selection_id = ? AND kind = ?",
                                 (fixture_id, selection_id, llm_pivots.KIND_BACKUP))
    except Exception as exc:  # noqa: BLE001 - el aviso nunca impide registrar
        return [f"FRENO_NO_COMPROBADO: {exc}"]
    out = []
    if not lane["playable"]:
        out.append(f"CARRIL_EN_PAUSA: con el freno puesto no toca apostar. {lane['status']}")
    if by_day and not fixed:
        out.append("NO_ES_LA_FIJA_DEL_DIA: este pick va en papel y no suma ni resta en el balance")
    elif by_day and fixed[0]["estado"] == daily_pick.PROVISIONAL:
        out.append("FIJA_PROVISIONAL: la fija del día aún no ha cerrado y puede cambiar con otro análisis")
    if dropped and rows:
        out.append(f"RESPALDO_DESCARTADO: un cierre posterior descartó este pick ({dropped.get('reason') or 'sin motivo'})")
    current = pick_validity.current_backups(rows, [fixture_id] if dropped else []).get(fixture_id)
    if current and pick_validity.waits_lineup(current):
        out.append("RESPALDO_ESPERA_ONCE: la prensa se contradice sobre un jugador clave y nadie lo ha revisado con las "
                   "alineaciones oficiales: va en papel")
    return out


def _table_exists(db_path: Path | str) -> bool:
    if not Path(db_path).is_file():
        return False
    with closing(store._connect(db_path)) as conn:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='placed_bets'").fetchone() is not None


def placed_bets(db_path: Path | str, *, fixture_id: int | None = None, status: str | None = None) -> list[dict[str, Any]]:
    """Solo lectura: si la tabla aún no existe (nadie registró apuestas) devuelve [] sin crear nada."""
    if not _table_exists(db_path):
        return []
    where, params = [], []
    if fixture_id is not None:
        where.append("fixture_id = ?")
        params.append(int(fixture_id))
    if status:
        where.append("status = ?")
        params.append(status)
    sql = "SELECT * FROM placed_bets" + (f" WHERE {' AND '.join(where)}" if where else "") + " ORDER BY placed_at_utc, id"
    with closing(store._connect(db_path)) as conn:
        return [dict(r) for r in conn.execute(sql, tuple(params))]


def update_last_seen(db_path: Path | str, bet_id: int, odd_now: float | None, *, at_utc: str | None = None) -> None:
    """Guarda la última cuota vista (la del cierre más cercano al kickoff ≈ cuota de cierre) y el CLV."""
    if odd_now is None or not _table_exists(db_path):
        return
    with closing(store._connect(db_path)) as conn:
        row = conn.execute("SELECT odd_taken FROM placed_bets WHERE id = ?", (bet_id,)).fetchone()
        if row is None:
            return
        conn.execute("UPDATE placed_bets SET odd_last_seen = ?, odd_last_seen_at_utc = ?, clv_pct = ? WHERE id = ?",
                     (float(odd_now), at_utc or _now(), clv_pct(row[0], odd_now), bet_id))
        conn.commit()


def clv_pct(odd_taken: float | None, odd_now: float | None) -> float | None:
    if not odd_taken or not odd_now:
        return None
    return round(float(odd_taken) / float(odd_now) - 1.0, 4)


def _parse(stamp: Any) -> datetime | None:
    try:
        value = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _has_pivots(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='llm_pivots'").fetchone() is not None


def _kickoff(conn, fixture_id: int) -> datetime | None:
    if not _has_pivots(conn):
        return None
    row = conn.execute("SELECT kickoff_utc FROM llm_pivots WHERE fixture_id = ? AND kickoff_utc IS NOT NULL "
                       "ORDER BY id DESC LIMIT 1", (int(fixture_id),)).fetchone()
    return _parse(row[0]) if row else None


def _is_close(seen: datetime | None, kickoff: datetime | None) -> bool:
    return bool(seen and kickoff and kickoff - timedelta(minutes=CLOSE_WINDOW_MIN) <= seen <= kickoff)


def apply_close_odds(db_path: Path | str, fixture_id: int, *, kickoff_utc: str | None = None) -> list[dict[str, Any]]:
    """CLV de las apuestas registradas de un partido con su última captura de cierre (2026-12-23: la captura solo
    escribía el CLV del pick y ninguna de las 28 apuestas tenía el suyo).

    Vale aunque la apuesta se registrara después de la captura: el CLV compara la cuota tomada con la de cierre,
    no con el orden en que se apuntó. Devuelve solo las filas actualizadas."""
    if not _table_exists(db_path):
        return []
    out = []
    with closing(store._connect(db_path)) as conn:
        kickoff = _parse(kickoff_utc) if kickoff_utc else _kickoff(conn, fixture_id)
        bets = [dict(r) for r in conn.execute("SELECT * FROM placed_bets WHERE fixture_id = ?", (int(fixture_id),))]
        for bet in bets:
            quotes = conn.execute(
                """SELECT q.odd, s.captured_at_utc FROM bwin_quotes q
                   JOIN bwin_snapshots s ON s.txt_sha256 = q.snapshot_sha256 AND s.fixture_id = q.fixture_id
                   WHERE q.fixture_id = ? AND q.selection_id = ? AND s.stage = ? AND q.odd > 1
                   ORDER BY s.captured_at_utc DESC""", (int(fixture_id), bet["selection_id"], CLOSE_STAGE)).fetchall()
            found = next((q for q in quotes if _is_close(_parse(q[1]), kickoff)), None)
            if found is None:
                continue
            row = {"odd_last_seen": float(found[0]), "odd_last_seen_at_utc": found[1],
                   "clv_pct": clv_pct(bet["odd_taken"], found[0])}
            conn.execute("UPDATE placed_bets SET odd_last_seen = ?, odd_last_seen_at_utc = ?, clv_pct = ? WHERE id = ?",
                         (*row.values(), bet["id"]))
            out.append({**bet, **row})
        conn.commit()
    return out


def with_close_state(db_path: Path | str, bets: list[dict[str, Any]], *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Añade `cierre_estado` a cada apuesta (solo lectura, para la consola): `CAPTURADO` (su última cuota es de
    la ventana de cierre), `RETIRADO` (la casa quitó ese pick), `EN_ESPERA` o `NO_CAPTURADO`. None sin hora de inicio."""
    if not bets:
        return []
    now = now or datetime.now(timezone.utc)
    out = []
    with closing(store._connect(db_path)) as conn:
        pivots = _has_pivots(conn)
        for bet in bets:
            kickoff = _kickoff(conn, bet["fixture_id"])
            last = conn.execute(
                "SELECT settlement_status FROM llm_pivots WHERE fixture_id = ? AND selection_id = ? "
                "ORDER BY id DESC LIMIT 1", (bet["fixture_id"], bet["selection_id"])).fetchone() if pivots else None
            if _is_close(_parse(bet.get("odd_last_seen_at_utc")), kickoff):
                state = "CAPTURADO"
            elif last and last[0] == "WITHDRAWN":
                state = "RETIRADO"
            elif kickoff is None:
                state = None
            else:
                state = "EN_ESPERA" if now <= kickoff - timedelta(minutes=CLOSE_LAST_CALL_MIN) else "NO_CAPTURADO"
            out.append({**bet, "cierre_estado": state})
    return out


_RESULTS = {1: "GANADA", 0: "PERDIDA"}


def with_results(db_path: Path | str, bets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Añade a cada apuesta `resultado` (GANADA, PERDIDA, NULA o PENDIENTE), `unidades` (a 1 unidad y a la cuota
    tomada) e `importe_resultado` si apuntaste el importe. Solo lectura.

    El resultado sale del pick con la misma selección (también si la casa la retiró después: tu apuesta siguió viva)
    y, si no lo hay, de `observations`."""
    if not bets:
        return []
    out = []
    with closing(store._connect(db_path)) as conn:
        pivots = _has_pivots(conn)
        for bet in bets:
            key = (bet["fixture_id"], bet["selection_id"])
            rows = conn.execute("SELECT result, settlement_status FROM llm_pivots WHERE fixture_id = ? AND "
                                "selection_id = ? AND settlement_status IS NOT NULL ORDER BY id DESC",
                                key).fetchall() if pivots else []
            rows += conn.execute("SELECT result, settlement_status FROM observations WHERE fixture_id = ? AND "
                                 "selection_id = ?", key).fetchall()
            state = next((_RESULTS[r[0]] if r[0] in _RESULTS else "NULA" for r in rows
                          if r[0] in _RESULTS or r[1] == "VOID"), "PENDIENTE")
            units = {"GANADA": round(float(bet["odd_taken"]) - 1.0, 4), "PERDIDA": -1.0, "NULA": 0.0}.get(state)
            amount = bet.get("stake_amount")
            out.append({**bet, "resultado": state, "unidades": units,
                        "importe_resultado": round(units * float(amount), 2) if units is not None and amount else None})
    return out


def balance(bets: list[dict[str, Any]]) -> dict[str, Any]:
    """Saldo de las apuestas registradas a partir de `with_results`: cada una cuenta 1 unidad."""
    count = {k: sum(1 for b in bets if b["resultado"] == k) for k in ("GANADA", "PERDIDA", "NULA", "PENDIENTE")}
    decided = count["GANADA"] + count["PERDIDA"]
    odds = [float(b["odd_taken"]) for b in bets if b["resultado"] in ("GANADA", "PERDIDA")]
    units = round(sum(b["unidades"] or 0.0 for b in bets), 4)
    return {"registradas": len(bets), "resueltas": decided, "ganadas": count["GANADA"], "perdidas": count["PERDIDA"],
            "nulas": count["NULA"], "pendientes": count["PENDIENTE"], "unidades": units,
            "acierto": round(count["GANADA"] / decided, 4) if decided else None,
            "acierto_exigido": round(sum(1.0 / o for o in odds) / decided, 4) if decided else None,
            "roi": round(units / decided, 4) if decided else None}


def review_placed(bets: list[dict[str, Any]], *, odd_now: float | None, engine_authorized: bool,
                  engine_stake_pct: float) -> dict[str, Any]:
    """Revisión pura de las apuestas ya colocadas de UNA selección frente a la cuota actual.

    La apuesta colocada siempre se mantiene; el consejo es solo sobre dinero nuevo.
    """
    placed_pct = round(sum(float(b["stake_pct"]) for b in bets), 4)
    weighted = sum(float(b["odd_taken"]) * float(b["stake_pct"]) for b in bets)
    odd_taken = round(weighted / placed_pct, 4) if placed_pct else None
    clv = clv_pct(odd_taken, odd_now)
    if clv is None:
        movement = "SIN_CUOTA_ACTUAL"
    elif clv > FLAT_MOVE:
        movement = "CUOTA_BAJO"
    elif clv < -FLAT_MOVE:
        movement = "CUOTA_SUBIO"
    else:
        movement = "SIN_CAMBIO"
    remaining = round(max(0.0, float(engine_stake_pct or 0.0) - placed_pct), 4) if engine_authorized else 0.0
    if not engine_authorized:
        advice = "NO_AÑADIR"
        text = ("Mantén la apuesta colocada. A la cuota actual el motor ya no ve valor: no añadas más dinero. "
                "Eso no invalida tu entrada anterior.")
    elif remaining > 0:
        advice = "PUEDES_COMPLETAR"
        text = f"Mantén la apuesta colocada. Puedes añadir como máximo {remaining:.2f} % del bank a la cuota actual."
    else:
        advice = "YA_COMPLETA"
        text = "Mantén la apuesta colocada. Ya cubre el stake del motor: no añadas más."
    if movement == "CUOTA_BAJO":
        text += f" La cuota bajó desde tu entrada (CLV {clv:+.1%}): entraste a mejor precio que el mercado."
    elif movement == "CUOTA_SUBIO":
        text += f" La cuota subió desde tu entrada (CLV {clv:+.1%}): hoy se paga mejor que cuando entraste."
    return {"placed_count": len(bets), "stake_pct_placed": placed_pct, "odd_taken_avg": odd_taken,
            "odd_now": odd_now, "clv_pct": clv, "movement": movement, "keep": True,
            "advice": advice, "stake_pct_remaining": remaining, "text": text,
            "bet_ids": [b["id"] for b in bets]}


def clv_summary(db_path: Path | str) -> dict[str, Any]:
    """Resumen para decidir con datos si apostar temprano compensa."""
    rows = [r for r in placed_bets(db_path) if r.get("clv_pct") is not None]
    if not rows:
        return {"bets_with_clv": 0}
    values = sorted(float(r["clv_pct"]) for r in rows)
    return {"bets_with_clv": len(values), "clv_median": values[len(values) // 2],
            "clv_mean": round(sum(values) / len(values), 4),
            "positive_pct": round(100.0 * sum(1 for v in values if v > FLAT_MOVE) / len(values), 1)}
