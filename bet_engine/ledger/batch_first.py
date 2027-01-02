"""Primer pick de cada lote, guardado antes de empezar (decisión del usuario, 2026-12-24).

La consola destaca en cada lote el respaldo con mayor puntuación (`pick_ranking`). Ese primero se recalcula en
cada carga y solo entre pendientes, así que no quedaba escrito y no se podía medir sin hacer trampa. Medido a
posteriori (30 lotes con 2+ respaldos, 8–23 dic 2026): acertó 18, un analista a ciegas 20 y el azar daba ~23.

Aquí se guarda, por lote, el primero y todos sus rivales con la cuota y la puntuación del momento. La fila se
actualiza con cada cierre importado y en la captura de cierre, y queda **bloqueada en cuanto empieza el primer
partido** de los que tienen respaldo: después nada la cambia. Un cierre que llega más tarde no entra. No llama a
ningún LLM ni a ninguna API, y no toca picks, stakes ni liquidaciones: el resultado se lee de `llm_pivots`.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from bet_engine.ledger import epoch, store

MIN_LOTES = 30       # lotes con 2+ respaldos liquidados antes de dar un veredicto
MAX_CHANCE_P = 0.10  # probabilidad máxima de igualarlo eligiendo al azar para decir que el orden aporta

# Tres reglas de la auditoría externa del 2026-12-30, en papel (2026-12-31). Sus cortes se eligieron mirando
# resultados ya conocidos, así que aquí quedan fijos y solo cuentan los lotes que empiezan desde RULES_FROM.
RULES_FROM = datetime(2027, 1, 1, tzinfo=timezone.utc)
LOW_ODD = 1.35
MIN_GROUP = 30       # respaldos liquidados por grupo antes de comparar

_SCHEMA = """
CREATE TABLE IF NOT EXISTS batch_first_picks (
    packet_id TEXT PRIMARY KEY,
    hour_madrid TEXT,
    fixture_id INTEGER,
    selection_id TEXT,
    odd REAL,
    score REAL,
    level TEXT,
    lock_utc TEXT NOT NULL,
    saved_at_utc TEXT NOT NULL,
    candidates_json TEXT NOT NULL
);
"""


def _dt(value: Any) -> datetime | None:
    try:
        out = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return out if out.tzinfo else out.replace(tzinfo=timezone.utc)


def capture(db_path: Path | str, now: datetime | None = None) -> dict[str, list[str]]:
    """Guarda o actualiza el primero de los lotes que aún no han empezado. Devuelve los `packet_id` tocados."""
    from bet_engine.ledger import picks_view

    now = now or datetime.now(timezone.utc)
    doc = picks_view.list_picks(Path(db_path), date_from=now.astimezone(epoch.MADRID).date() - timedelta(days=1))
    out: dict[str, list[str]] = {"guardados": [], "bloqueados": []}
    by_packet: dict[str, list[dict[str, Any]]] = {}
    for m in doc["matches"]:
        if m.get("packet_id") and any(p["tipo"] == "RESPALDO" and p["vigente"] for p in m["picks"]):
            by_packet.setdefault(m["packet_id"], []).append(m)
    with closing(store._connect(db_path)) as conn:
        conn.executescript(_SCHEMA)
        saved = {r["packet_id"]: r["lock_utc"] for r in conn.execute("SELECT packet_id, lock_utc FROM batch_first_picks")}
        for packet, matches in by_packet.items():
            kickoffs = [k for m in matches if (k := _dt(m.get("kickoff_utc") or m.get("kickoff_madrid")))]
            lock = min(kickoffs, default=None)
            previous = _dt(saved.get(packet)) if packet in saved else None
            if lock is None or lock <= now or (previous and previous <= now):
                out["bloqueados"].append(packet)
                continue
            rows = []
            for m in matches:
                play = m.get("pick_jugable")
                if not play or play.get("puntuacion") is None or play.get("estado") != "PENDIENTE":
                    continue
                rows.append({"fixture_id": m["fixture_id"], "partido": m.get("match"),
                             "kickoff_madrid": m.get("kickoff_madrid"), "selection_id": play["selection_id"],
                             "mercado": play.get("mercado"), "seleccion": play.get("seleccion"),
                             "cuota": play.get("cuota"), "puntuacion": play["puntuacion"], "nivel": play.get("nivel")})
            # Mismo orden que `pick_ranking.rank_playable`: el primero es el que pinta la consola (nunca ROJO).
            rows.sort(key=lambda r: (-r["puntuacion"], str(r["kickoff_madrid"] or "")))
            if not rows:  # la casa retiró el único respaldo: ya no hay primero que medir
                conn.execute("DELETE FROM batch_first_picks WHERE packet_id = ?", (packet,))
                continue
            first = next((r for r in rows if r["nivel"] != "ROJO"), None) or {}
            conn.execute(
                "INSERT OR REPLACE INTO batch_first_picks (packet_id, hour_madrid, fixture_id, selection_id, odd, score,"
                " level, lock_utc, saved_at_utc, candidates_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (packet, matches[0].get("hour_madrid"), first.get("fixture_id"), first.get("selection_id"),
                 first.get("cuota"), first.get("puntuacion"), first.get("nivel"),
                 lock.astimezone(timezone.utc).isoformat(), now.replace(microsecond=0).isoformat(),
                 json.dumps(rows, ensure_ascii=False)))
            out["guardados"].append(packet)
        # Lote rehecho antes de empezar: sus partidos ya cuentan en el paquete nuevo, no en los dos.
        for packet, lock in saved.items():
            if packet not in by_packet and _dt(lock) > now:
                conn.execute("DELETE FROM batch_first_picks WHERE packet_id = ?", (packet,))
        conn.commit()
    return out


def capture_note(db_path: Path | str) -> str:
    """Para los comandos que registran picks: guardar el primero nunca puede tumbar el cierre."""
    try:
        done = capture(db_path)
    except Exception as exc:  # noqa: BLE001
        return f"\nAVISO no se guardó el primero del lote: {exc}"
    return f"\nPRIMERO_DEL_LOTE guardado en {len(done['guardados'])} lote(s) sin empezar" if done["guardados"] else ""


def _rows(db_path: Path | str) -> list[dict[str, Any]]:
    """Filas guardadas con el resultado de cada candidato. Solo lectura; [] si la tabla aún no existe."""
    with closing(store._connect(db_path)) as conn:
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM batch_first_picks ORDER BY lock_utc, packet_id")]
        except sqlite3.OperationalError:
            return []
        for r in rows:
            r["candidates"] = json.loads(r.pop("candidates_json"))
            for c in r["candidates"]:
                hit = conn.execute(
                    "SELECT settlement_status, result, p_anchor, p_llm, p_price FROM llm_pivots WHERE fixture_id = ? AND selection_id = ? "
                    "AND kind = 'RESPALDO' ORDER BY id DESC LIMIT 1", (c["fixture_id"], c["selection_id"])).fetchone()
                status, result = (hit["settlement_status"], hit["result"]) if hit else (None, None)
                c["p"] = {k: hit[k] for k in ("p_anchor", "p_llm", "p_price")} if hit else {}
                c["resultado"] = ("RETIRADA" if status == "WITHDRAWN" else "NULA" if status == "VOID"
                                  else "GANADA" if result == 1 else "PERDIDA" if result == 0 else None)
    return rows


def _first(row: dict[str, Any]) -> dict[str, Any] | None:
    return next((c for c in row["candidates"] if c["fixture_id"] == row["fixture_id"]), None)


def view(db_path: Path | str, now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """{packet_id: primero guardado} para `picks-list` (`lotes[].primero_guardado`)."""
    now = now or datetime.now(timezone.utc)
    out = {}
    for r in _rows(db_path):
        first = _first(r)
        out[r["packet_id"]] = {**{k: (first or {}).get(k) for k in
                                  ("fixture_id", "partido", "mercado", "seleccion", "cuota", "puntuacion", "nivel",
                                   "resultado")},
                               "candidatos": len(r["candidates"]), "guardado_utc": r["saved_at_utc"],
                               "bloqueo_utc": r["lock_utc"], "bloqueado": _dt(r["lock_utc"]) <= now}
    return out


def _chance_at_least(hits: int, rates: list[float]) -> float:
    """Probabilidad de acertar `hits` o más eligiendo un respaldo al azar en cada lote."""
    dist = [1.0]
    for p in rates:
        dist = [(dist[k] * (1 - p) if k < len(dist) else 0.0) + (dist[k - 1] * p if k else 0.0)
                for k in range(len(dist) + 1)]
    return sum(dist[hits:])


def _prudent_ev(c: dict[str, Any]) -> float | None:
    """EV con la probabilidad más baja entre precio sin margen, ancla y ancla con contexto."""
    known = [float(p) for p in (c.get("p") or {}).values() if p is not None]
    return min(known) * float(c["cuota"]) - 1 if known else None


def _group(items: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(items)
    wins = sum(c["resultado"] == "GANADA" for c in items)
    return {"liquidados": n, "aciertos": wins, "acierto": round(wins / n, 4) if n else None,
            "exige_la_cuota": round(sum(1 / c["cuota"] for c in items) / n, 4) if n else None,
            "unidades": round(sum(c["cuota"] - 1 if c["resultado"] == "GANADA" else -1 for c in items), 2)}


def rules_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Cuota baja, contexto a favor y orden por EV prudente, en papel. No cambia ningún pick ni el orden."""
    rows = [r for r in rows if _dt(r["lock_utc"]) >= RULES_FROM]
    done = [c for r in rows for c in r["candidates"] if c["resultado"] in ("GANADA", "PERDIDA")]
    low = [c for c in done if c["cuota"] <= LOW_ODD]
    high = [c for c in done if c["cuota"] > LOW_ODD]
    known = [c for c in done if c["p"].get("p_anchor") is not None and c["p"].get("p_llm") is not None]
    plus = [c for c in known if c["p"]["p_llm"] - c["p"]["p_anchor"] > 1e-6]
    rest = [c for c in known if c["p"]["p_llm"] - c["p"]["p_anchor"] <= 1e-6]
    current, prudent = [], []
    for r in rows:
        first = _first(r)
        # Mismos lotes para los dos órdenes: todos los respaldos liquidados y con probabilidad guardada.
        if (first is None or len(r["candidates"]) < 2
                or any(c["resultado"] not in ("GANADA", "PERDIDA") or _prudent_ev(c) is None for c in r["candidates"])):
            continue
        current.append(first)
        prudent.append(max(r["candidates"], key=_prudent_ev))

    def ready(*groups: list) -> str:
        return ("LISTO_PARA_REVISAR" if min(len(g) for g in groups) >= MIN_GROUP else "SIN_DATOS_SUFICIENTES")

    return {"desde_utc": RULES_FROM.isoformat(), "minimo_por_grupo": MIN_GROUP,
            "cuota": {f"hasta_{LOW_ODD}": _group(low), f"mas_de_{LOW_ODD}": _group(high), "estado": ready(low, high)},
            "contexto": {"a_favor": _group(plus), "sin_contexto_a_favor": _group(rest), "estado": ready(plus, rest)},
            "orden": {"actual": _group(current), "ev_prudente": _group(prudent), "estado": ready(current)}}


def report(db_path: Path | str, now: datetime | None = None) -> dict[str, Any]:
    """¿El primero del lote acierta más que elegir al azar entre los respaldos de ese mismo lote?"""
    now = now or datetime.now(timezone.utc)
    rows = [r for r in _rows(db_path) if _dt(r["lock_utc"]) <= now]
    settled = [(f, r) for r in rows if (f := _first(r)) and f["resultado"] in ("GANADA", "PERDIDA")]
    wins = sum(f["resultado"] == "GANADA" for f, _ in settled)
    n = len(settled)
    rates, compared = [], 0
    for f, r in settled:
        done = [c for c in r["candidates"] if c["resultado"] in ("GANADA", "PERDIDA")]
        # Un lote con un respaldo por liquidar no se compara: el azar saldría de los que terminaron antes.
        if len(done) < 2 or any(c["resultado"] is None for c in r["candidates"]):
            continue
        rates.append(sum(c["resultado"] == "GANADA" for c in done) / len(done))
        compared += f["resultado"] == "GANADA"
    p = round(_chance_at_least(compared, rates), 4) if rates else None
    verdict = ("SIN_DATOS_SUFICIENTES" if len(rates) < MIN_LOTES else
               "MEJOR_QUE_EL_AZAR" if p <= MAX_CHANCE_P else "NO_MEJOR_QUE_EL_AZAR")
    return {"lotes_bloqueados": len(rows), "liquidados": n, "aciertos": wins,
            "acierto": round(wins / n, 4) if n else None,
            "exige_la_cuota": round(sum(1 / f["cuota"] for f, _ in settled) / n, 4) if n else None,
            "unidades": round(sum(f["cuota"] - 1 if f["resultado"] == "GANADA" else -1 for f, _ in settled), 2),
            "comparables": {"lotes": len(rates), "aciertos_primero": compared,
                            "aciertos_esperados_al_azar": round(sum(rates), 2), "p_azar": p},
            "minimo_lotes": MIN_LOTES, "veredicto": verdict, "reglas_en_papel": rules_report(rows)}
