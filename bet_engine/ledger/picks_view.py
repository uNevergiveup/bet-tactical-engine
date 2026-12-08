"""Vista unificada de picks para la consola (`picks-list --json`, 2026-12-08).

Junta en una sola lista, por partido, todo lo que el flujo deja en el ledger:

- `shortlist_candidates`: prefinalistas y reservas del LLM (`origin = LLM`) y propuestas automáticas del
  motor (`origin = PYTHON`);
- `llm_decisions`: la decisión final del cierre (NO_BET, PICK_LLM, PICK...), una por refresh;
- `llm_pivots`: lo que el analista registra aparte, por `kind` (PICK_LLM, RESPALDO, PICK_SECUNDARIO,
  PIVOT, AJUSTE_LLM).

Solo lee. Marca `vigente` en lo que pertenece al último cierre del partido (los refresh anteriores
quedan como histórico) y traduce la liquidación a un estado legible.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")

# Tipo de pick → etiqueta y orden en pantalla.
TYPES: dict[str, tuple[str, int]] = {
    "FINALISTA": ("Decisión final", 0),
    "PICK_LLM": ("Pick LLM", 1),
    "RESPALDO": ("Respaldo", 2),
    "PREFINALISTA": ("Prefinalista", 3),
    "RESERVA": ("Reserva", 4),
    "SECUNDARIO": ("Secundario (prop)", 5),
    "PIVOTE": ("Pivote en papel", 6),
    "AUTO_MOTOR": ("Propuesta del motor", 7),
    "AJUSTE_LLM": ("Ajuste de contexto", 8),
}
NO_STAKE_DECISIONS = {"NO_BET", "SOLO_CANDIDATO_EXPLORATORIO", "INVALIDO_FORMATO"}
_PIVOT_KIND_TO_TYPE = {"PICK_LLM": "PICK_LLM", "RESPALDO": "RESPALDO", "PICK_SECUNDARIO": "SECUNDARIO",
                       "PIVOT": "PIVOTE", "AJUSTE_LLM": "AJUSTE_LLM"}


def _rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    try:
        cur = conn.execute(sql, params)
    except sqlite3.OperationalError:  # tabla ausente en un ledger antiguo
        return []
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _madrid_date(value: Any) -> str | None:
    dt = _parse_dt(value)
    return dt.astimezone(MADRID).date().isoformat() if dt else None


def _num(value: Any) -> float | None:
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def _base_refresh(refresh_id: Any) -> str:
    return str(refresh_id or "").split("#", 1)[0]


def _state(settlement_status: Any, result: Any) -> str:
    status = str(settlement_status or "").upper()
    if status == "SETTLED":
        return "GANADA" if result in (1, "1", 1.0) else "PERDIDA" if result in (0, "0", 0.0) else "LIQUIDADA"
    if status == "VOID":
        return "NULA"
    if status == "NOT_SUPPORTED":
        return "SIN_LIQUIDACION"
    return "PENDIENTE"


def _pick(type_: str, **fields: Any) -> dict[str, Any]:
    label, order = TYPES[type_]
    base = {"tipo": type_, "tipo_label": label, "orden": order, "selection_id": None, "mercado": None,
            "seleccion": None, "cuota": None, "p_motor": None, "p_ancla": None, "p_llm": None,
            "context_pp": None, "stake_pct": None, "decision": None, "motivo": None, "refresh_id": None,
            "vigente": True, "estado": "PENDIENTE", "profit_units": None, "clv_pct": None,
            "registrado_utc": None}
    base.update(fields)
    return base


def list_picks(db_path: Path, *, date_from: date | None = None, date_to: date | None = None,
               packet_id: str | None = None, fixture_id: int | None = None) -> dict[str, Any]:
    """Partidos con sus picks. Fechas en día de Madrid según el inicio del partido (ambas inclusive)."""
    db_path = Path(db_path)
    if not db_path.is_file():
        return {"db": str(db_path), "matches": [], "counts": {}}
    with sqlite3.connect(db_path) as conn:
        shortlist = _rows(conn, "SELECT * FROM shortlist_candidates")
        decisions = _rows(conn, "SELECT * FROM llm_decisions ORDER BY id")
        pivots = _rows(conn, "SELECT * FROM llm_pivots ORDER BY id")
        fixtures = {r["fixture_id"]: r for r in _rows(conn, "SELECT * FROM fixtures")}

    if packet_id:
        shortlist = [r for r in shortlist if r.get("packet_id") == packet_id]
        keep = {r["fixture_id"] for r in shortlist}
        decisions = [r for r in decisions if r["fixture_id"] in keep]
        pivots = [r for r in pivots if r["fixture_id"] in keep]
    if fixture_id is not None:
        shortlist = [r for r in shortlist if r["fixture_id"] == fixture_id]
        decisions = [r for r in decisions if r["fixture_id"] == fixture_id]
        pivots = [r for r in pivots if r["fixture_id"] == fixture_id]

    # Datos del partido: tabla fixtures, si no la shortlist, si no el pivote.
    info: dict[int, dict[str, Any]] = {}

    def _info(fid: int) -> dict[str, Any]:
        if fid not in info:
            fx = fixtures.get(fid) or {}
            info[fid] = {"fixture_id": fid, "home": fx.get("home"), "away": fx.get("away"),
                         "match": f"{fx['home']} – {fx['away']}" if fx.get("home") else None,
                         "competition": fx.get("league"), "kickoff_utc": fx.get("kickoff_utc"),
                         "kickoff_madrid": fx.get("kickoff_madrid"), "packet_id": None, "hour_madrid": None}
        return info[fid]

    for r in shortlist:
        i = _info(r["fixture_id"])
        i["match"] = i["match"] or (r.get("match_name") or "").replace(" vs ", " – ") or None
        i["competition"] = i["competition"] or r.get("competition")
        i["kickoff_madrid"] = i["kickoff_madrid"] or r.get("kickoff_madrid")
        i["packet_id"] = i["packet_id"] or r.get("packet_id")
        i["hour_madrid"] = i["hour_madrid"] or r.get("hour_madrid")
    for r in pivots:
        i = _info(r["fixture_id"])
        i["kickoff_utc"] = i["kickoff_utc"] or r.get("kickoff_utc")
    for r in decisions:
        _info(r["fixture_id"])

    def _in_range(fid: int) -> bool:
        i = info[fid]
        day = _madrid_date(i.get("kickoff_utc") or i.get("kickoff_madrid"))
        if day is None:
            return date_from is None and date_to is None
        return (date_from is None or day >= date_from.isoformat()) and (date_to is None or day <= date_to.isoformat())

    wanted = {fid for fid in info if _in_range(fid)}
    picks: dict[int, list[dict[str, Any]]] = defaultdict(list)
    literal: dict[tuple[int, str], tuple[Any, Any, Any]] = {}

    # Un mismo candidato puede repetirse al rehacer la preselección: queda la fila más reciente.
    latest_rows: dict[tuple, dict[str, Any]] = {}
    for r in shortlist:
        key = (r["fixture_id"], r["selection_id"], r.get("origin"), r.get("role"))
        prev = latest_rows.get(key)
        if prev is None or str(r.get("updated_at_utc") or r.get("created_at_utc") or "") >= str(
                prev.get("updated_at_utc") or prev.get("created_at_utc") or ""):
            latest_rows[key] = r
    for r in latest_rows.values():
        if r["fixture_id"] not in wanted:
            continue
        literal[(r["fixture_id"], r["selection_id"])] = (r.get("market_header_literal"), r.get("selection_literal"),
                                                         r.get("odd_close") or r.get("odd_initial"))
        if r.get("origin") == "PYTHON":
            type_ = "AUTO_MOTOR"
        else:
            type_ = "RESERVA" if r.get("role") == "reserve" else "PREFINALISTA"
        picks[r["fixture_id"]].append(_pick(
            type_, selection_id=r["selection_id"], mercado=r.get("market_header_literal"),
            seleccion=r.get("selection_literal"), cuota=_num(r.get("odd_close") or r.get("odd_initial")),
            p_motor=_num(r.get("p_model")), stake_pct=_num(r.get("stake_pct_bank")),
            decision=r.get("allocation_decision") or r.get("quant_decision"),
            motivo=(r.get("case_for") or "")[:600] or None, registrado_utc=r.get("created_at_utc"),
            estado="CANDIDATO"))
    for r in pivots:
        if r["fixture_id"] in wanted and r.get("selection_id"):
            literal.setdefault((r["fixture_id"], r["selection_id"]),
                               (r.get("market_header_literal"), r.get("selection_literal"), r.get("odd_at_pivot")))

    # Último cierre de cada partido (válido si lo hay) = vigente; el resto, histórico.
    latest_refresh: dict[int, str] = {}
    for r in decisions:
        if r["fixture_id"] not in wanted:
            continue
        fid = r["fixture_id"]
        valid = r.get("validation_status") == "OK"
        if valid or fid not in latest_refresh:
            latest_refresh[fid] = r["refresh_id"]
    for r in pivots:
        if r["fixture_id"] in wanted:
            latest_refresh.setdefault(r["fixture_id"], _base_refresh(r.get("refresh_id")))

    for r in decisions:
        fid = r["fixture_id"]
        if fid not in wanted:
            continue
        mkt, sel, odd = literal.get((fid, r.get("selection_id")), (None, None, None))
        if sel is None:
            sel = (r.get("selection_id") if r.get("validation_status") == "OK"
                   else "La respuesta del LLM no pasó la validación")
        if r.get("validation_status") != "OK":
            estado = "FORMATO_INVALIDO"
        elif str(r.get("decision") or "").upper() in NO_STAKE_DECISIONS:
            estado = "SIN_APUESTA"
        elif r.get("match_status") or r.get("final_hg") is not None:
            estado = "LIQUIDADA"
        else:
            estado = "PENDIENTE"
        picks[fid].append(_pick(
            "FINALISTA", selection_id=r.get("selection_id"), mercado=mkt, seleccion=sel, cuota=_num(odd),
            stake_pct=_num(r.get("stake_pct")), decision=r.get("decision"),
            motivo="; ".join(_json_list(r.get("veto_reasons_json")))[:900] or None,
            refresh_id=r.get("refresh_id"), vigente=r.get("refresh_id") == latest_refresh.get(fid),
            estado=estado))

    # El respaldo vigente es el último registrado del partido (como en pivots-report).
    last_backup: dict[int, int] = {}
    for r in pivots:
        if r.get("kind") == "RESPALDO":
            last_backup[r["fixture_id"]] = r["id"]
    for r in pivots:
        fid = r["fixture_id"]
        type_ = _PIVOT_KIND_TO_TYPE.get(str(r.get("kind") or "PIVOT").upper())
        if fid not in wanted or type_ is None:
            continue
        vigente = (r["id"] == last_backup.get(fid) if type_ == "RESPALDO"
                   else _base_refresh(r.get("refresh_id")) == latest_refresh.get(fid))
        picks[fid].append(_pick(
            type_, selection_id=r.get("selection_id"), mercado=r.get("market_header_literal"),
            seleccion=r.get("selection_literal"), cuota=_num(r.get("odd_at_pivot")), p_motor=_num(r.get("p_model")),
            p_ancla=_num(r.get("p_anchor")), p_llm=_num(r.get("p_llm")), context_pp=_num(r.get("context_pp")),
            stake_pct=0.0, decision=r.get("llm_decision"), motivo=(r.get("reason") or "")[:900] or None,
            refresh_id=_base_refresh(r.get("refresh_id")), vigente=vigente,
            estado=_state(r.get("settlement_status"), r.get("result")), profit_units=_num(r.get("profit_units")),
            clv_pct=_num(r.get("clv_pct")), registrado_utc=r.get("registered_at_utc")))

    matches = []
    counts: dict[str, int] = defaultdict(int)
    for fid in wanted:
        items = sorted(picks.get(fid, []), key=lambda p: (not p["vigente"], p["orden"], p.get("registrado_utc") or ""))
        if not items:
            continue
        for p in items:
            if p["vigente"]:
                counts[p["tipo"]] += 1
        final = next((p for p in items if p["tipo"] == "FINALISTA" and p["vigente"]), None)
        matches.append({**info[fid], "decision_final": final["decision"] if final else None,
                        "refresh_vigente": latest_refresh.get(fid), "picks": items})
    matches.sort(key=lambda m: (m.get("kickoff_utc") or m.get("kickoff_madrid") or "", m["fixture_id"]))
    return {"db": str(db_path), "matches": matches, "counts": dict(counts),
            "types": {k: v[0] for k, v in TYPES.items()}}


def _json_list(value: Any) -> list[str]:
    import json

    try:
        out = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return [str(value)]
    return [str(x) for x in out] if isinstance(out, list) else []


def date_window(day: str | None, days: int, *, today: date | None = None) -> tuple[date, date]:
    """`days` días terminando en `day` (hoy en Madrid por defecto)."""
    end = date.fromisoformat(day) if day else (today or datetime.now(MADRID).date())
    return end - timedelta(days=max(1, days) - 1), end
