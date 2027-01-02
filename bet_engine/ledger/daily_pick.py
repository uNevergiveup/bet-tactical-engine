"""Fija del día y fija del lote (decisión del usuario, 2027-01-02). Contrato: `docs/CONTRATO_2027-01-02_fija_del_dia.md`.

Desde la jornada `desde` de `config/fija_dia.json` solo un pick principal al día suma o resta 1 unidad: la **fija del
día**. Los demás se siguen midiendo en papel. En cada lote se marca también su fija, siempre en papel, para comparar las
dos formas de elegir. Con `desde: null` nada cambia y aquí no se escribe nada.

- **Jornada**: de 12:00 a 04:00 de Madrid; lo que empieza de madrugada pertenece al día anterior.
- **Compiten** los picks jugables (`pick_jugable` de `picks_view`) registrados antes del cierre.
- **Gana** la mayor probabilidad (`p_llm`: ancla más contexto); si empatan, el partido que empieza antes.
- **Cierra** `margen_minutos` antes del primer partido que tenga un pick guardado a tiempo. Hasta entonces la fila se
  rehace con cada cierre importado; después no cambia nada: ni pick, ni cuota, ni rivales.
- Un análisis posterior que la descarta no la quita (ya se habría apostado). Retirada por la casa o nula = 0 u.
- Sin retroactividad: un día que no se guardó a tiempo se queda sin fija, nunca se reconstruye.

No llama a ningún LLM ni API. El resultado se lee de la fila de `llm_pivots` guardada en `pivot_id`, que
`record_pivots` ya no modifica ni borra una vez cerrada. En el ledger solo escribe su propia tabla, `daily_picks`.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from bet_engine.ledger import epoch, store
from bet_engine.ledger.pick_validity import has_started, parse_utc

CONFIG = Path(__file__).resolve().parents[2] / "config" / "fija_dia.json"
DAY, BATCH = "DIA", "LOTE"
LANE_DAY = "FIJA_DIA"            # clave de sus revisiones en `lane_reviews`
DAY_START_HOUR = 6               # antes de las 06:00 de Madrid todavía es la jornada anterior
DEFAULT_MARGIN = 10
MIN_REVIEW = 30                  # fijas liquidadas por ámbito antes de comparar

PROVISIONAL, CLOSED, NONE, INACTIVE = "PROVISIONAL", "CERRADA", "SIN_FIJA", "INACTIVA"
OUT_OF_PICK, SAVED_LATE = "FUERA_DE_FIJA", "GUARDADO_TARDE"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_picks (
    ambito TEXT NOT NULL,
    clave TEXT NOT NULL,
    fixture_id INTEGER NOT NULL,
    selection_id TEXT NOT NULL,
    cuota REAL NOT NULL,
    probabilidad REAL NOT NULL,
    cierre_utc TEXT NOT NULL,
    guardado_utc TEXT NOT NULL,
    candidatos_json TEXT NOT NULL,
    pivot_id INTEGER NOT NULL,
    PRIMARY KEY (ambito, clave)
);
"""


# ------------------------------------------------------------------------------------- configuración y jornada

@lru_cache(maxsize=None)
def _load(path: str) -> tuple[date | None, int]:
    """Un archivo ilegible es un error: seguir como si no hubiera fecha devolvería 1 unidad a todos los picks."""
    if not Path(path).is_file():
        return None, DEFAULT_MARGIN
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        first = raw.get("desde")
        margin = int(raw.get("margen_minutos", DEFAULT_MARGIN))
        if margin < 0:
            raise ValueError("margen_minutos negativo")
        return (date.fromisoformat(str(first)) if first else None), margin
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"config/fija_dia.json no es válido: {exc}") from exc


def start() -> date | None:
    """Primera jornada con fija del día, o None si aún no se ha activado."""
    return _load(str(CONFIG))[0]


def margin() -> timedelta:
    return timedelta(minutes=_load(str(CONFIG))[1])


def matchday(moment: Any) -> date | None:
    """Jornada de Madrid de una hora (la madrugada cuenta en el día anterior)."""
    dt = moment if isinstance(moment, datetime) else parse_utc(moment)
    if dt is None:
        return None
    local = dt.astimezone(epoch.MADRID)
    return local.date() - timedelta(days=1) if local.hour < DAY_START_HOUR else local.date()


def in_force(kickoff: Any) -> bool:
    """¿Este partido va ya por fija (v2)? Sin hora de inicio conocida, no."""
    first, day = start(), matchday(kickoff)
    return first is not None and day is not None and day >= first


def _now(now: Any = None) -> datetime:
    return (now if isinstance(now, datetime) else parse_utc(now)) or datetime.now(timezone.utc)


# ------------------------------------------------------------------------------------- guardar

def _probability(pick: dict[str, Any]) -> float:
    """Ancla del motor más contexto. Los respaldos siempre la traen; el resto es solo por si faltara."""
    p = pick.get("p_llm")
    if p is None and pick.get("p_ancla") is not None:
        p = float(pick["p_ancla"]) + float(pick.get("context_pp") or 0.0) / 100
    return float(p) if p is not None else 1.0 / float(pick["cuota"])


def choose(rows: list[dict[str, Any]], margin_: timedelta) -> tuple[datetime | None, list[dict[str, Any]]]:
    """(hora de cierre, candidatos ordenados: el primero es la fija). `rows` = {inicio, registrado, probabilidad...}.

    El cierre lo marca el primer partido con pick guardado a tiempo para él; uno guardado más tarde que su propio
    cierre ni compite ni adelanta la hora."""
    rows = [r for r in rows if r["registrado"] <= r["inicio"] - margin_]
    lock = min((r["inicio"] - margin_ for r in rows), default=None)
    if lock is None:
        return None, []
    ready = [r for r in rows if r["registrado"] <= lock]
    return lock, sorted(ready, key=lambda r: (-r["probabilidad"], r["inicio"], r["fixture_id"]))


def _candidates(doc: dict[str, Any], conn: sqlite3.Connection) -> list[dict[str, Any]]:
    out = []
    for m in doc["matches"]:
        play = m.get("pick_jugable")
        kickoff = parse_utc(m.get("kickoff_utc") or m.get("kickoff_madrid"))
        if not play or kickoff is None or not in_force(kickoff):
            continue
        pick = next((p for p in m["picks"] if p["tipo"] == "RESPALDO" and p["vigente"]
                     and p["selection_id"] == play["selection_id"]), None)
        saved = parse_utc(pick.get("registrado_utc")) if pick else None
        if saved is None or not pick.get("cuota"):
            continue
        row = conn.execute("SELECT id FROM llm_pivots WHERE fixture_id = ? AND selection_id = ? AND kind = 'RESPALDO' "
                           "AND registered_at_utc = ? ORDER BY id DESC LIMIT 1",
                           (m["fixture_id"], pick["selection_id"], pick["registrado_utc"])).fetchone()
        if row is None:
            continue
        out.append({"fixture_id": m["fixture_id"], "partido": m.get("match"), "packet_id": m.get("packet_id"),
                    "selection_id": pick["selection_id"], "mercado": pick.get("mercado"),
                    "seleccion": pick.get("seleccion"), "cuota": float(pick["cuota"]),
                    "probabilidad": round(_probability(pick), 4), "inicio": kickoff, "registrado": saved,
                    "pivot_id": row[0]})
    return out


def capture(db_path: Path | str, now: datetime | None = None) -> dict[str, list[str]]:
    """Rehace las fijas que aún no han cerrado. Devuelve las claves guardadas por ámbito."""
    out: dict[str, list[str]] = {DAY: [], BATCH: []}
    if start() is None:
        return out
    from bet_engine.ledger import picks_view

    now = _now(now)
    doc = picks_view.list_picks(Path(db_path), date_from=matchday(now) - timedelta(days=1), now=now)
    with closing(store._connect(db_path)) as conn:
        conn.executescript(_SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for c in _candidates(doc, conn):
            groups.setdefault((DAY, matchday(c["inicio"]).isoformat()), []).append(c)
            if c["packet_id"]:
                groups.setdefault((BATCH, c["packet_id"]), []).append(c)
        saved = {(r["ambito"], r["clave"]): parse_utc(r["cierre_utc"])
                 for r in conn.execute("SELECT ambito, clave, cierre_utc FROM daily_picks")}
        fresh = set()
        for key, rows in groups.items():
            lock, ranked = choose(rows, margin())
            if key in saved and saved[key] <= now:
                continue  # cerrada: no cambia
            if lock is None or lock <= now:
                continue  # la hora ya pasó sin fila guardada: no se reconstruye
            best = ranked[0]
            listed = [{**{k: v for k, v in r.items() if k != "packet_id"}, "inicio": r["inicio"].isoformat(),
                       "registrado": r["registrado"].isoformat()} for r in ranked]
            conn.execute("INSERT OR REPLACE INTO daily_picks (ambito, clave, fixture_id, selection_id, cuota, probabilidad,"
                         " cierre_utc, guardado_utc, candidatos_json, pivot_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (*key, best["fixture_id"], best["selection_id"], best["cuota"], best["probabilidad"],
                          lock.astimezone(timezone.utc).isoformat(), now.replace(microsecond=0).isoformat(),
                          json.dumps(listed, ensure_ascii=False), best["pivot_id"]))
            fresh.add(key)
            out[key[0]].append(key[1])
        # Provisional que se quedó sin picks (retirado, descartado o lote rehecho).
        for key, lock in saved.items():
            if key not in fresh and lock > now:
                conn.execute("DELETE FROM daily_picks WHERE ambito = ? AND clave = ?", key)
        conn.commit()
    return out


def capture_note(db_path: Path | str, now: datetime | None = None) -> str:
    """Para los comandos que registran picks: un fallo aquí nunca tumba el cierre, pero se avisa."""
    try:
        capture(db_path, now)
        days = [d for d in view(db_path, now)["fijas_dia"] if d["resultado"] is None]
    except Exception as exc:  # noqa: BLE001
        return f"\nAVISO no se guardó la fija del día: {exc}"
    return "".join(f"\nFIJA_DEL_DIA {d['jornada']} {d['estado']}: {d['partido']} · {d['seleccion']} @ {d['cuota']:g} "
                   f"(cierra {parse_utc(d['cierre_utc']).astimezone(epoch.MADRID):%H:%M})" for d in days[-2:])


# ------------------------------------------------------------------------------------- leer

def locked_pivots(conn: sqlite3.Connection, now: Any, scope: str | None = None) -> set[int]:
    """Filas de `llm_pivots` que son una fija ya cerrada. Solo lectura; vacío si la tabla aún no existe."""
    try:
        rows = conn.execute("SELECT ambito, pivot_id, cierre_utc FROM daily_picks").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return set()
    return {r[1] for r in rows if (scope is None or r[0] == scope) and has_started(r[2], now)}


def _result(row: dict[str, Any] | None) -> str | None:
    status, result = (row or {}).get("settlement_status"), (row or {}).get("result")
    if status == "WITHDRAWN":
        return "RETIRADA"
    if status == "VOID":
        return "NULA"
    return {1: "GANADA", 0: "PERDIDA"}.get(result) if status == "SETTLED" else None


def _units(result: str | None, odd: float) -> float | None:
    return {"GANADA": round(odd - 1.0, 4), "PERDIDA": -1.0, "NULA": 0.0, "RETIRADA": 0.0}.get(result)


def rows(db_path: Path | str, now: Any = None) -> list[dict[str, Any]]:
    """Fijas guardadas con estado, resultado y el de sus rivales. Solo lectura."""
    if not Path(db_path).is_file():
        return []
    now = _now(now)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        try:
            saved = [dict(r) for r in conn.execute("SELECT * FROM daily_picks ORDER BY cierre_utc, ambito, clave")]
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
            return []
        if not saved:
            return []
        pivots = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM llm_pivots WHERE kind = 'RESPALDO'")}
        from bet_engine.ledger import pick_validity

        discarded = pick_validity.discards(conn)
    current = pick_validity.current_backups(pivots.values(), discarded)
    for r in saved:
        r["candidatos"] = json.loads(r.pop("candidatos_json"))
        for c in r["candidatos"]:
            c["resultado"] = _result(pivots.get(c["pivot_id"]))
        r["pivote"] = pivots.get(r["pivot_id"])
        r["resultado"] = _result(r["pivote"])
        r["unidades"] = _units(r["resultado"], r["cuota"])
        r["estado"] = CLOSED if has_started(r["cierre_utc"], now) else PROVISIONAL
        last = current.get(r["fixture_id"])
        r["descartada_despues"] = r["estado"] == CLOSED and (
            r["fixture_id"] in discarded or bool(last and last["selection_id"] != r["selection_id"]))
    return saved


def _public_fields(r: dict[str, Any]) -> dict[str, Any]:
    first = r["candidatos"][0]
    return {"estado": r["estado"], "cierre_utc": r["cierre_utc"], "fixture_id": r["fixture_id"],
            "selection_id": r["selection_id"], "partido": first.get("partido"), "mercado": first.get("mercado"),
            "seleccion": first.get("seleccion"), "inicio_utc": first.get("inicio"), "cuota": r["cuota"],
            "probabilidad": r["probabilidad"], "candidatos": len(r["candidatos"]), "resultado": r["resultado"],
            "unidades": r["unidades"], "descartada_despues": r["descartada_despues"]}


def view(db_path: Path | str, now: Any = None) -> dict[str, Any]:
    """`fija_dia`, `fijas_dia` y `{packet_id: fija_lote}` para `picks-list`."""
    now, first = _now(now), start()
    saved = rows(db_path, now) if first else []
    days = [{"jornada": r["clave"], **_public_fields(r)} for r in saved
            if r["ambito"] == DAY and r["clave"] >= first.isoformat()]
    days.sort(key=lambda d: d["jornada"])
    today = matchday(now).isoformat()
    base = {"activa_desde": first.isoformat() if first else None, "margen_minutos": int(margin().total_seconds() // 60)}
    mine = next((d for d in days if d["jornada"] == today), None)
    if first is None or today < first.isoformat():
        state = {"jornada": today, "estado": INACTIVE}
    else:
        state = mine or {"jornada": today, "estado": NONE}
    empty = {k: None for k in ("cierre_utc", "fixture_id", "selection_id", "partido", "mercado", "seleccion", "inicio_utc",
                               "cuota", "probabilidad", "resultado", "unidades")}
    return {"fija_dia": {**base, **empty, "candidatos": 0, "descartada_despues": False, **state}, "fijas_dia": days,
            "fijas_lote": {r["clave"]: {**_public_fields(r), "unidades": None, "en_papel": True}
                           for r in saved if r["ambito"] == BATCH}}


def pins(db_path: Path | str, now: Any = None) -> dict[int, dict[str, Any]]:
    """{fixture_id: fija del día ya cerrada}: en pantalla y en la web ese es el pick del partido, pase lo que pase después."""
    if start() is None:
        return {}
    return {r["fixture_id"]: r for r in rows(db_path, now)
            if r["ambito"] == DAY and r["estado"] == CLOSED and r["clave"] >= start().isoformat()}


def paper_reason(saved_utc: Any, kickoff: Any, day_row: dict[str, Any] | None) -> str:
    """Por qué un pick de una jornada con fija va en papel."""
    limit = parse_utc(day_row["cierre_utc"]) if day_row else parse_utc(kickoff) - margin()
    saved = parse_utc(saved_utc)
    return SAVED_LATE if saved and saved > limit else OUT_OF_PICK


# ------------------------------------------------------------------------------------- cuentas

def lane_rows(db_path: Path | str, now: Any = None) -> list[dict[str, Any]]:
    """Las fijas del día cerradas, con la forma que espera `llm_pivots.backup_lane_status`."""
    return [{**(r["pivote"] or {}), "id": r["pivot_id"], "odd_at_pivot": r["cuota"],
             "profit_units": r["unidades"], "kickoff_utc": r["candidatos"][0]["inicio"]}
            for r in pins(db_path, now).values()]


def _sum(items: Iterable[tuple[str | None, float | None]]) -> dict[str, Any]:
    items = list(items)
    return {"liquidados": sum(1 for s, _ in items if s in ("GANADA", "PERDIDA")),
            "aciertos": sum(1 for s, _ in items if s == "GANADA"),
            "unidades": round(sum(u or 0.0 for s, u in items if s != "RETIRADA"), 4)}


def balance(v1_rows: list[dict[str, Any]], lane_v2: dict[str, Any] | None, db_path: Path | str,
            now: Any = None) -> dict[str, Any]:
    """Balance v1 (todos los picks principales hasta la activación), v2 (solo la fija) y total."""
    first = start()
    v1 = _sum((_result(r), r.get("profit_units")) for r in v1_rows)
    fixed = list(pins(db_path, now).values())
    v2 = _sum((r["resultado"], r["unidades"]) for r in fixed)
    return {"v1": {"hasta": (first - timedelta(days=1)).isoformat() if first else None, **v1},
            "v2": {"desde": first.isoformat() if first else None, **v2, "carril": lane_v2},
            "total": {"liquidados": v1["liquidados"] + v2["liquidados"], "aciertos": v1["aciertos"] + v2["aciertos"],
                      "unidades": round(v1["unidades"] + v2["unidades"], 4)}}


def report(db_path: Path | str, now: Any = None) -> dict[str, Any]:
    """Fija del día frente a fija del lote y frente a elegir al azar entre los mismos candidatos. Solo mide."""
    out: dict[str, Any] = {"desde": start().isoformat() if start() else None}
    for scope, name in ((DAY, "fija_dia"), (BATCH, "fija_lote")):
        done = [r for r in rows(db_path, now) if r["ambito"] == scope and r["estado"] == CLOSED
                and r["resultado"] in ("GANADA", "PERDIDA")]
        chance = 0.0
        for r in done:
            known = [c["resultado"] == "GANADA" for c in r["candidatos"] if c["resultado"] in ("GANADA", "PERDIDA")]
            chance += sum(known) / len(known)
        out[name] = {**_sum((r["resultado"], r["unidades"]) for r in done), "aciertos_al_azar": round(chance, 1),
                     "exige_la_cuota": round(sum(1 / r["cuota"] for r in done), 1),
                     "con_un_solo_candidato": sum(1 for r in done if len(r["candidatos"]) == 1)}
    ready = all(out[k]["liquidados"] >= MIN_REVIEW for k in ("fija_dia", "fija_lote"))
    out["estado"] = ("REVISAR (decide el usuario)" if ready else
                     f"ACUMULANDO ({out['fija_dia']['liquidados']}/{MIN_REVIEW} del día, "
                     f"{out['fija_lote']['liquidados']}/{MIN_REVIEW} del lote)")
    return out
