"""Vista unificada de picks para la consola (`picks-list --json`, 2026-12-08).

Junta en una sola lista, por partido, todo lo que el flujo deja en el ledger:

- `shortlist_candidates`: prefinalistas y reservas del LLM (`origin = LLM`) y propuestas automáticas del
  motor (`origin = PYTHON`);
- `llm_decisions`: la decisión final del cierre (NO_BET, PICK_LLM, PICK...), una por refresh;
- `llm_pivots`: lo que el analista registra aparte, por `kind` (PICK_LLM, RESPALDO, PICK_SECUNDARIO,
  PIVOT, AJUSTE_LLM).

Solo lee. Marca `vigente` en lo que pertenece al último cierre del partido (los refresh anteriores
quedan como histórico) y traduce la liquidación a un estado legible.

Resultados (2026-12-08): cada partido lleva `marcador` (final, descanso, córners y tarjetas) si ya hay un
marcador guardado en `outputs/ledger/final_scores/` (lo escribe `results-settle` / `settle-paper
--fetch-scores`), y cada pick lleva `liquidacion` (GANADA, PERDIDA, NULA o SIN_LIQUIDACION) y `familia`: la
de su fila en `observations` (prefinalistas, decisión final, propuestas del motor) o la del propio pivote.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from bet_engine.ledger import flow_lanes, pinnacle_mark

MADRID = ZoneInfo("Europe/Madrid")

# Tipo de pick → etiqueta y orden en pantalla.
TYPES: dict[str, tuple[str, int]] = {
    # 2026-12-20: «Decisión final» sonaba a «lo que se apuesta»; es el veredicto de valor del cierre sobre el
    # candidato de la preselección (casi siempre NO_BET). Lo que se juega es el respaldo. La clave no cambia.
    # 2026-12-29: el respaldo se llama «Pick principal» en pantalla (la clave sigue siendo RESPALDO) y el carril de
    # valor está congelado (`flow_lanes`): sus dos tipos llevan «(histórico)» mientras lo esté.
    "FINALISTA": ("Veredicto de valor", 0),
    "PICK_LLM": ("Pick de valor", 1),
    "RESPALDO": ("Pick principal (1 u)", 2),
    "PREFINALISTA": ("Prefinalista", 3),
    "RESERVA": ("Reserva", 4),
    "SECUNDARIO": ("Secundario (solo papel)", 5),
    "PIVOTE": ("Pivote en papel", 6),
    "AUTO_MOTOR": ("Propuesta del motor", 7),
    "AJUSTE_LLM": ("Ajuste de contexto", 8),
    "PAPEL": ("Prefinalista solo en papel", 9),
    # 2026-12-23: 5.º y 6.º de un lote grande (`role = extra`) y su respaldo, que aún no se juega.
    "EXTRA": ("Prefinalista extra (lote grande)", 10),
    "RESPALDO_PAPEL": ("Pick principal en papel (lote grande)", 11),
}
_VALUE_TYPES = {"FINALISTA", "PICK_LLM"}


def type_label(type_: str) -> str:
    label = TYPES[type_][0]
    frozen = type_ in _VALUE_TYPES and flow_lanes.value_lane()["estado"] == flow_lanes.FROZEN
    return f"{label} (histórico)" if frozen else label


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
    if status == "WITHDRAWN":
        return "RETIRADA"  # la casa la quitó antes del inicio: ni ganada, ni perdida, ni nula
    if status == "NOT_SUPPORTED":
        return "SIN_LIQUIDACION"
    return "PENDIENTE"


def _pick(type_: str, **fields: Any) -> dict[str, Any]:
    label, order = type_label(type_), TYPES[type_][1]
    base = {"tipo": type_, "tipo_label": label, "orden": order, "selection_id": None, "mercado": None,
            "seleccion": None, "cuota": None, "p_motor": None, "p_ancla": None, "p_llm": None,
            "context_pp": None, "stake_pct": None, "decision": None, "motivo": None, "refresh_id": None,
            "vigente": True, "estado": "PENDIENTE", "profit_units": None, "clv_pct": None,
            "registrado_utc": None, "liquidacion": None, "familia": None,
            # 2026-12-11: qué se juega, en qué casa, con qué historial de familia y qué CLV.
            "es_apuesta": type_ == "RESPALDO", "casa": None, "cuota_cierre": None, "semaforo": None,
            # 2026-12-14: quién eligió el prefinalista o escribió el cierre (`analyst_mark`).
            "analista": None, "analista_origen": None,
            # 2026-12-21: la casa retiró la selección antes del inicio (captura de cierre) y su sustituto.
            "retirado_por_la_casa": False, "nota_retirada": None, "razonamiento": None,
            "sustituido_por": None, "sustituye_a": None,
            # 2026-12-25: registrado a la hora del inicio o después (no cuenta) y respaldo que un cierre
            # posterior descartó sin elegir otro (deja de ser jugable). `pick_validity`.
            "coste_pct": None,  # lo que pagas de más por la cuota, en % (solo picks desde el 2026-12-25)
            "fuera_de_plazo": False, "descartado_por_cierre": False, "nota_descarte": None,
            # 2026-12-25: en papel porque la prensa se contradice sobre un jugador clave (`lineup_dependency`).
            "espera_once": False, "once": None, "once_confirmado_utc": None, "once_limite_utc": None,
            # 2026-12-29: cuota frente al precio justo de Pinnacle; solo en el pick principal y solo informativo.
            "pinnacle": None}
    base.update(fields)
    return base


def _settled_state(settlement_status: Any, result: Any) -> str | None:
    """Liquidación ya hecha (o None si aún no se liquidó)."""
    if not settlement_status:
        return None
    state = _state(settlement_status, result)
    return None if state == "PENDIENTE" else state


def _pair(value: Any) -> list[int] | None:
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(
            isinstance(x, int) and not isinstance(x, bool) for x in value):
        return [value[0], value[1]]
    return None


def _team_pair(stats: dict[str, Any], key: str) -> list[int] | None:
    return _pair([(stats.get(side) or {}).get(key) for side in ("home", "away")])


def final_scores(outputs_root: Path, fixture_ids: set[int], db_path: Path | None = None) -> dict[int, dict[str, Any]]:
    """Marcador de cada partido ya guardado en `outputs/ledger/final_scores/<fid>/liquidacion.json`.
    Solo lectura y sin red: final y descanso (90' + descuento, como liquida Bwin) y, si el resumen lo
    trae, córners y tarjetas por equipo."""
    from bet_engine.ledger.paper_settlement import final_scores_dir

    from bet_engine.ledger import artifact_store, match_orientation, settlement_timing

    folder = final_scores_dir(outputs_root)
    db = artifact_store.default_db_for_outputs(outputs_root)
    reference = match_orientation.reference_ids(db_path or db, fixture_ids)
    out: dict[int, dict[str, Any]] = {}
    for fid in fixture_ids:
        # Disco primero; si `outputs/` se limpió, la copia del ledger (2026-12-18).
        doc = match_orientation.orient_final_doc(
            artifact_store.read_json(folder / str(fid) / "liquidacion.json", db), reference.get(fid))
        if not isinstance(doc, dict) or not settlement_timing.is_final(doc):
            continue
        score = doc.get("final_score") or {}
        ft = _pair([score.get("hg"), score.get("ag")])
        if ft is None:
            continue
        summary = doc.get("match_summary") or {}
        stats = summary.get("team_stats") or {}
        out[fid] = {"ft": ft, "ht": _pair(summary.get("halftime")), "status": score.get("status"),
                    "corners": _team_pair(stats, "corners"), "amarillas": _team_pair(stats, "yellow"),
                    "rojas": _team_pair(stats, "red")}
    return out


def _cost(row: dict[str, Any]) -> float | None:
    price, odd = _num(row.get("p_price")), _num(row.get("odd_at_pivot"))
    return round((1.0 - price * odd) * 100, 1) if price is not None and odd else None


def list_picks(db_path: Path, *, date_from: date | None = None, date_to: date | None = None,
               packet_id: str | None = None, fixture_id: int | None = None,
               outputs_root: Path | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Partidos con sus picks. Fechas en día de Madrid según el inicio del partido (ambas inclusive).
    `outputs_root` (por defecto la carpeta `outputs` que contiene el ledger) es donde se buscan los marcadores.
    `now` (por defecto, ahora) decide si la fija del día ya ha cerrado."""
    db_path = Path(db_path)
    outputs_root = Path(outputs_root) if outputs_root is not None else db_path.parent.parent
    if not db_path.is_file():
        return {"db": str(db_path), "matches": [], "counts": {}, "carriles": {"valor": flow_lanes.value_lane()}}
    from bet_engine.context import paper_pick_rules
    from bet_engine.ledger import epoch, llm_pivots, pick_validity

    # 2026-12-18: lo anterior a la versión actual del flujo no se lista ni cuenta (`config/ledger_epoch.json`).
    no_range = date_from is None and date_to is None
    date_from = epoch.clamp_from(date_from)
    if date_to is not None and date_from is not None and date_to < date_from:
        return {"db": str(db_path), "matches": [], "counts": {}, "desde_version_actual": str(date_from),
                "carriles": {"valor": flow_lanes.value_lane()}}
    record = paper_pick_rules.family_track_record(db_path)
    with sqlite3.connect(db_path) as conn:
        shortlist = _rows(conn, "SELECT * FROM shortlist_candidates")
        decisions = _rows(conn, "SELECT * FROM llm_decisions ORDER BY id")
        pivots = _rows(conn, "SELECT * FROM llm_pivots ORDER BY id")
        fixtures = {r["fixture_id"]: r for r in _rows(conn, "SELECT * FROM fixtures")}
        discarded = pick_validity.discards(conn)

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
            return no_range
        return (date_from is None or day >= date_from.isoformat()) and (date_to is None or day <= date_to.isoformat())

    wanted = {fid for fid in info if _in_range(fid)}
    observed: dict[tuple[int, str], dict[str, Any]] = {}
    if wanted:
        marks = ",".join("?" * len(wanted))
        with sqlite3.connect(db_path) as conn:
            for r in _rows(conn, "SELECT fixture_id, selection_id, result, settlement_status, market_family "
                                 f"FROM observations WHERE fixture_id IN ({marks})", tuple(sorted(wanted))):
                observed[(r["fixture_id"], r["selection_id"])] = r

    def _settlement(fid: int, sid: Any) -> dict[str, Any]:
        obs = observed.get((fid, sid)) if sid else None
        if not obs:
            return {}
        return {"liquidacion": _settled_state(obs.get("settlement_status"), obs.get("result")),
                "familia": obs.get("market_family")}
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
            type_ = {"reserve": "RESERVA", "paper": "PAPEL", "extra": "EXTRA"}.get(r.get("role"), "PREFINALISTA")
        picks[r["fixture_id"]].append(_pick(
            type_, selection_id=r["selection_id"], mercado=r.get("market_header_literal"),
            seleccion=r.get("selection_literal"), cuota=_num(r.get("odd_close") or r.get("odd_initial")),
            p_motor=_num(r.get("p_model")), stake_pct=_num(r.get("stake_pct_bank")),
            decision=r.get("allocation_decision") or r.get("quant_decision"),
            motivo=(r.get("case_for") or "")[:600] or None, registrado_utc=r.get("created_at_utc"),
            analista=("motor" if r.get("origin") == "PYTHON" else r.get("analyst") or "no_declarado"),
            analista_origen=r.get("analyst_origin"), estado="CANDIDATO", **_settlement(r["fixture_id"], r["selection_id"])))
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
            analista=r.get("analyst") or "no_declarado", analista_origen=r.get("analyst_origin"), estado=estado, **_settlement(fid, r.get("selection_id"))))

    # El respaldo vigente es el último registrado en plazo de un partido no descartado (como en pivots-report).
    last_backup = {fid: r["id"] for fid, r in pick_validity.current_backups(pivots, discarded).items()}
    # 2027-01-02: la fija del día ya cerrada sigue siendo el pick del partido aunque otro cierre la cambie o descarte.
    from bet_engine.ledger import daily_pick

    pinned = daily_pick.pins(db_path, now)
    last_backup.update({fid: r["pivot_id"] for fid, r in pinned.items()})
    paper_backups = llm_pivots.paper_backup_fixtures(shortlist)
    for r in pivots:
        fid = r["fixture_id"]
        type_ = _PIVOT_KIND_TO_TYPE.get(str(r.get("kind") or "PIVOT").upper())
        if fid not in wanted or type_ is None:
            continue
        late = pick_validity.is_late(r)
        fixed = pinned.get(fid) if fid in pinned and r["id"] == pinned[fid]["pivot_id"] else None
        dropped = type_ == "RESPALDO" and not late and fid in discarded and not fixed
        vigente = (r["id"] == last_backup.get(fid) if type_ == "RESPALDO"
                   else _base_refresh(r.get("refresh_id")) == latest_refresh.get(fid) and not late)
        family = r.get("market_family") or (observed.get((fid, r.get("selection_id"))) or {}).get("market_family")
        if type_ == "RESPALDO" and fid in paper_backups and not fixed:
            type_ = "RESPALDO_PAPEL"  # se mide, no se juega ni se publica
        waits = type_ == "RESPALDO" and pick_validity.waits_lineup(r) and not fixed
        if waits:
            type_ = "RESPALDO_PAPEL"
        limit = pick_validity.lineup_deadline(r.get("kickoff_utc")) if r.get("lineup_wait") else None
        picks[fid].append(_pick(
            type_, casa=llm_pivots.house_of(r), cuota_cierre=_num(r.get("odd_close")),
            analista=r.get("analyst") or "no_declarado", analista_origen=r.get("analyst_origin"),
            semaforo=(None if type_ == "AJUSTE_LLM" else paper_pick_rules.light_info(
                {"market_family": family, "selection_literal": r.get("selection_literal")}, record)),
            selection_id=r.get("selection_id"), mercado=r.get("market_header_literal"),
            seleccion=r.get("selection_literal"), cuota=_num(r.get("odd_at_pivot")), p_motor=_num(r.get("p_model")),
            p_ancla=_num(r.get("p_anchor")), p_llm=_num(r.get("p_llm")), context_pp=_num(r.get("context_pp")),
            coste_pct=_cost(r), stake_pct=0.0, decision=r.get("llm_decision"), motivo=(r.get("reason") or "")[:900] or None,
            refresh_id=_base_refresh(r.get("refresh_id")), vigente=vigente,
            estado=_state(r.get("settlement_status"), r.get("result")), profit_units=_num(r.get("profit_units")),
            clv_pct=_num(r.get("clv_pct")), registrado_utc=r.get("registered_at_utc"),
            liquidacion=_settled_state(r.get("settlement_status"), r.get("result")),
            es_apuesta=type_ == "RESPALDO" and not late and not dropped,
            fuera_de_plazo=late, descartado_por_cierre=dropped,
            nota_descarte=discarded[fid].get("reason") if dropped else None,
            espera_once=waits, once=llm_pivots._lineup_doc(r) or None, once_confirmado_utc=r.get("lineup_confirmed_utc"),
            once_limite_utc=limit.isoformat() if limit else None,
            pinnacle=pinnacle_mark.view(r) if type_ in ("RESPALDO", "RESPALDO_PAPEL") else None,
            **({"tipo_label": "Pick principal en papel (espera el once)"} if waits else {}),
            retirado_por_la_casa=r.get("settlement_status") == "WITHDRAWN",
            nota_retirada=r.get("settlement_note") if r.get("settlement_status") == "WITHDRAWN" else None,
            # Sin dinero: ¿habría acertado el razonamiento? (se puntúa tras el partido, `settle_pivots`).
            razonamiento=(("GANADA" if r.get("result") == 1 else "PERDIDA") if r.get("settlement_status") == "WITHDRAWN"
                          and r.get("result") in (0, 1) else None),
            familia=r.get("market_family") or (observed.get((fid, r.get("selection_id"))) or {}).get("market_family")))
    _link_replacements(picks)

    scores = final_scores(outputs_root, {fid for fid in wanted if picks.get(fid)}, db_path)
    # Sin archivo de marcador, el que quedó en un pivote liquidado (mismo partido) vale igual.
    for r in pivots:
        fid = r["fixture_id"]
        if fid in wanted and fid not in scores and isinstance(r.get("final_hg"), int) and isinstance(r.get("final_ag"), int):
            scores[fid] = {"ft": [r["final_hg"], r["final_ag"]], "ht": None, "status": None, "corners": None,
                           "amarillas": None, "rojas": None}
    from bet_engine.ledger import pick_ranking

    # Carpeta del último cierre de cada partido (donde están numeros_motor.json y catalogo_cierre.json).
    folders: dict[int, Path] = {}
    for r in sorted([*decisions, *pivots], key=lambda x: x["id"]):
        if r.get("response_path") and r["fixture_id"] in wanted:
            folders[r["fixture_id"]] = Path(r["response_path"]).parent
    matches = []
    counts: dict[str, int] = defaultdict(int)
    for fid in wanted:
        items = sorted(picks.get(fid, []), key=lambda p: (not p["vigente"], p["orden"], p.get("registrado_utc") or ""))
        if not items:
            continue
        items = _merge_same_selection(items)
        # 2026-12-14 (Hull–Tottenham, Van Hecke enfermo): lo que el cierre descartó no es un pick y no se pinta.
        final = next((p for p in items if p["tipo"] == "FINALISTA" and p["vigente"]), None)
        items, discarded, veto = _split_discarded(items)
        for p in items:
            if p["vigente"]:
                counts[p["tipo"]] += 1
        casas = {p["casa"] for p in items if p.get("casa") and p["casa"] != "desconocida"}
        ranking = pick_ranking.rank_match(items, pick_ranking.signals_for_folder(folders.get(fid), db_path), record,
                                          paper_pick_rules.light_info, decision=final["decision"] if final else None)
        decision = final["decision"] if final else None
        matches.append({**info[fid], "decision_final": decision,
                        # 2026-12-29: lo que se enseña; vacío en los partidos nuevos con el carril de valor congelado.
                        "veredicto_valor": flow_lanes.value_verdict(decision, info[fid].get("kickoff_utc") or info[fid].get("kickoff_madrid")),
                        "casa": casas.pop() if len(casas) == 1 else None,
                        "refresh_vigente": latest_refresh.get(fid), "marcador": scores.get(fid), "picks": items,
                        # Solo backend/auditoría: candidatos del motor o la preselección que el cierre descartó.
                        "descartados_cierre": discarded, "veto_cierre": veto,
                        "descartados_resumen": veto_summary([{"descartados_cierre": discarded}]),
                        **ranking, **_playable(items, ranking)})
    matches.sort(key=lambda m: (m.get("kickoff_utc") or m.get("kickoff_madrid") or "", m["fixture_id"]))
    # Por lote (lo ejecutable) primero; el del día se calcula aparte para quien quiera la agrupación.
    created: dict[str, str] = {}
    for r in shortlist:
        if r.get("packet_id") and r.get("created_at_utc"):
            created[r["packet_id"]] = max(created.get(r["packet_id"], ""), r["created_at_utc"])
    import copy
    batches = pick_ranking.rank_batches(matches, created)
    ranking_day = pick_ranking.rank_matches(copy.deepcopy(matches))
    from bet_engine.ledger import batch_first

    firsts = batch_first.view(db_path)
    for b in batches:
        b["primero_guardado"] = firsts.get(b["packet_id"])
    lane = llm_pivots.backup_report(db_path, now_utc=now.isoformat() if now else None)
    fixed_view = daily_pick.view(db_path, now)
    for b in batches:
        b["fija_lote"] = fixed_view["fijas_lote"].get(b["packet_id"])
    _apply_daily_pick(matches, lane, fixed_view["fijas_dia"])
    return {"db": str(db_path), "matches": matches, "counts": dict(counts),
            "desde_version_actual": str(epoch.start()) if epoch.start() else None,
            "descartados_resumen": veto_summary(matches),
            "types": {k: type_label(k) for k in TYPES},
            "carriles": {"valor": flow_lanes.value_lane()},
            # 2027-01-02: fija del día (la única con unidades desde su fecha de inicio) y balances v1, v2 y total.
            "fija_dia": fixed_view["fija_dia"], "fijas_dia": fixed_view["fijas_dia"], "balance": lane["balance"],
            # 2026-12-13: top 1 de cada partido (`top_pick`, `otros_picks` = trazabilidad) y orden entre partidos.
            "lotes": batches, "mejor_del_lote_actual": next((b["mejor_del_lote"] for b in batches if b["mejor_del_lote"]), None),
            # 2026-12-24: el primero de cada lote, guardado antes de empezar, y si acierta más que el azar.
            "primeros_de_lote": batch_first.report(db_path),
            "ranking_dia": ranking_day, "mejor_del_dia": next((r for r in ranking_day if r["es_mejor_del_dia"]), None),
            # 2026-12-11: semáforo por familia y estado del carril jugable (respaldo) para la consola.
            "semaforo_familias": [{"familia": k, "color": paper_pick_rules._COLORS[paper_pick_rules.light(v)],
                                   "n": v["n"], "aciertos": v["won"], "acierto": round(v["hit"], 4),
                                   "exige": round(v["required"], 4), "beneficio_u": v["profit"]}
                                  for k, v in sorted(record.items(), key=lambda kv: -kv[1]["n"])],
            "respaldo": {"acierto": lane["hit_rate"], "exige": lane["implied_by_odds"], "liquidados": lane["settled"],
                         "clv_medio": lane["clv_mean"], "clv_n": lane["clv_n"], "por_casa": lane["by_house"],
                         "carril": lane["lane"]}}


def _apply_daily_pick(matches: list[dict[str, Any]], lane: dict[str, Any], days: list[dict[str, Any]]) -> None:
    """Freno y unidades de cada pick jugable. Hasta la fecha de la fija del día, 1 u cada uno; desde ella, 1 u solo la
    fija (provisional o cerrada) y 0 los demás, con `papel_motivo`. Con el freno puesto el pick se sigue midiendo,
    pero no se juega: 0 unidades."""
    from bet_engine.ledger import daily_pick

    by_day = {d["jornada"]: d for d in days}
    for m in matches:
        play = m.get("pick_jugable")
        if not play:
            continue
        kickoff = m.get("kickoff_utc") or m.get("kickoff_madrid")
        v2 = daily_pick.in_force(kickoff)
        own = lane["lane_v2"] if v2 else lane["lane_v1"]
        play.update({"carril": own, "unidades": own["stake_units"] if own["playable"] else 0.0,
                     "serie": "v2" if v2 else "v1", "fija": None, "papel_motivo": None})
        if not v2:
            continue
        day = by_day.get(daily_pick.matchday(kickoff).isoformat())
        pick = next(p for p in m["picks"] if p["vigente"] and p["tipo"] == "RESPALDO"
                    and p["selection_id"] == play["selection_id"])
        if day and (day["fixture_id"], day["selection_id"]) == (m["fixture_id"], play["selection_id"]):
            play["fija"] = day["estado"]
            label = "Fija del día (1 u)" if day["estado"] == daily_pick.CLOSED else "Fija del día, provisional (1 u)"
        else:
            play.update({"unidades": 0.0, "papel_motivo": daily_pick.paper_reason(pick.get("registrado_utc"), kickoff, day)})
            label = "Pick principal (en papel, no suma)"
        play["tipo_label"] = pick["tipo_label"] = label


def _playable(items: list[dict[str, Any]], ranking: dict[str, Any]) -> dict[str, Any]:
    """El pick que se juega en el partido (decisión del usuario, 2026-12-17; Midtjylland–Hajduk: la tarjeta
    grande enseñaba el `top_pick` del ranking, un pivote en papel, y el usuario jugó ese en vez del respaldo).

    `pick_jugable` = el pick vigente con `es_apuesta` (hoy solo el respaldo), con su ranking. Es lo que la
    consola pinta en grande; el `top_pick` del ranking solo se enseña aparte si es otra selección y siempre
    rotulado «en papel, no se juega» (`top_es_jugable = False`)."""
    pick = next((p for p in items if p.get("vigente") and p.get("es_apuesta")), None)
    top = ranking.get("top_pick") or {}
    if pick is not None and pick.get("retirado_por_la_casa"):
        # Sin sustituto: lo que había que jugar ya no está en la casa. Con sustituto este pick no es el vigente.
        return {"pick_jugable": None, "top_es_jugable": False,
                "sin_pick_jugable_motivo": "RESPALDO_RETIRADO_POR_LA_CASA"}
    if pick is None:
        waiting = next((p for p in items if p.get("vigente") and p.get("espera_once")), None)
        if waiting:
            limit = _parse_dt(waiting.get("once_limite_utc"))
            over = limit is not None and datetime.now(timezone.utc) > limit
            return {"pick_jugable": None, "top_es_jugable": False,
                    "sin_pick_jugable_motivo": "RESPALDO_PAPEL_SIN_ONCE" if over else "RESPALDO_ESPERA_ONCE"}
        paper = any(p.get("vigente") and p.get("tipo") == "RESPALDO_PAPEL" for p in items)
        reason = ("RESPALDO_SOLO_EN_PAPEL" if paper
                  else "RESPALDO_DESCARTADO_EN_CIERRE" if any(p.get("descartado_por_cierre") for p in items)
                  else "RESPALDO_FUERA_DE_PLAZO" if any(p.get("fuera_de_plazo") and p.get("tipo") == "RESPALDO"
                                                         for p in items)
                  else "SIN_RESPALDO_VIGENTE")
        return {"pick_jugable": None, "top_es_jugable": False, "sin_pick_jugable_motivo": reason}
    r = pick.get("ranking") or {}
    from bet_engine.ledger import pick_ranking

    if pick_ranking.below_floor(pick):
        return {"pick_jugable": None, "top_es_jugable": False,
                "sin_pick_jugable_motivo": pick_ranking.REASON_LOW_ODD}
    return {"pick_jugable": {"selection_id": pick["selection_id"], "tipo": pick["tipo"],
                             "tipo_label": pick.get("tipo_label"), "mercado": pick.get("mercado"),
                             "seleccion": pick.get("seleccion"), "cuota": pick.get("cuota"),
                             "motivo": pick.get("motivo"), "estado": pick.get("estado"),
                             "puntuacion": r.get("puntuacion"), "nivel": r.get("nivel"),
                             "resumen": r.get("resumen"), "unidades": 1.0, "carril": None,
                             "pinnacle": pick.get("pinnacle")},
            "top_es_jugable": top.get("selection_id") == pick["selection_id"],
            "sin_pick_jugable_motivo": None}


# Tipos que solo proponen (motor, preselección): el cierre válido decide si siguen siendo un pick.
_CANDIDATE_TYPES = {"AUTO_MOTOR", "PREFINALISTA", "RESERVA", "EXTRA"}


def _link_replacements(picks: dict[int, list[dict[str, Any]]]) -> None:
    """Une el respaldo que la casa retiró con el que lo sustituyó tras volver a ejecutar el partido
    (2026-12-21): el viejo queda en el histórico («se hizo, la casa lo quitó») y el nuevo pasa arriba."""
    for items in picks.values():
        backups = sorted((p for p in items if p["tipo"] in {"RESPALDO", "RESPALDO_PAPEL"}), key=lambda p: p.get("registrado_utc") or "")
        for old, new in zip(backups, backups[1:]):
            if old.get("retirado_por_la_casa") and new.get("selection_id") != old.get("selection_id"):
                old["sustituido_por"] = {"selection_id": new.get("selection_id"), "seleccion": new.get("seleccion"),
                                         "mercado": new.get("mercado"), "cuota": new.get("cuota")}
                new["sustituye_a"] = {"selection_id": old.get("selection_id"), "seleccion": old.get("seleccion"),
                                      "mercado": old.get("mercado"), "cuota": old.get("cuota")}


def _split_discarded(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]],
                                                              dict[str, Any] | None]:
    """Saca de la pantalla lo que el cierre vigente y válido descartó (2026-12-14, decisión del usuario):
    el candidato vetado (NO BET / exploratorio sobre su `selection_id`, con el que se fusionó la fila de la
    decisión final), los candidatos no elegidos y, con veto global, todos los candidatos y la fila de la
    decisión. Quedan en `descartados_cierre` para medir el motor y la preselección, nunca como pick.
    Sin cierre válido (pendiente o formato inválido) no se descarta nada."""
    final = next((p for p in items if p["tipo"] == "FINALISTA" and p["vigente"]), None)
    if final is None or final.get("estado") == "FORMATO_INVALIDO":
        return items, [], None
    no_stake = str(final.get("decision") or "").upper() in NO_STAKE_DECISIONS
    chosen = None if no_stake else final.get("selection_id")
    veto = None
    if no_stake:
        veto = {"decision": final.get("decision"), "selection_id": final.get("selection_id"),
                "motivos": final.get("motivo"), "refresh_id": final.get("refresh_id"),
                "analista": final.get("analista")}
    keep, out = [], []
    for p in items:
        types = {p["tipo"], *(p.get("tambien_como_tipos") or [])}
        is_final_row = p is final
        is_candidate = p["vigente"] and bool(types & _CANDIDATE_TYPES)
        if is_final_row and no_stake:
            reason = "VETADO_EN_CIERRE" if p.get("selection_id") else "VETO_GLOBAL_DEL_CIERRE"
        elif is_candidate and not is_final_row and p.get("selection_id") != chosen:
            reason = "VETO_GLOBAL_DEL_CIERRE" if no_stake and not final.get("selection_id") else "NO_ELEGIDO_EN_CIERRE"
        else:
            keep.append(p)
            continue
        out.append({**p, "estado_original": p.get("estado"), "estado": "DESCARTADO_EN_CIERRE",
                    "motivo_descarte": reason, "motivo_cierre": final.get("motivo"),
                    **_veto_outcome(p.get("liquidacion"))})
    return keep, out, veto


def _veto_outcome(liquidacion: Any) -> dict[str, Any]:
    """Resultado de solo lectura de un descartado (2026-12-14): lo que habría pasado con la selección, liquidado
    solo por `settle-paper`. `veto_acierto` = True si habría perdido (el cierre acertó al apartarlo), False si
    habría ganado, None si está pendiente, sin liquidar o nula. Nunca es una apuesta ni entra en el acierto del lote."""
    state = liquidacion if liquidacion in ("GANADA", "PERDIDA", "NULA") else None
    return {"resultado_hipotetico": state or ("SIN_LIQUIDACION" if liquidacion else "PENDIENTE"),
            "veto_acierto": {"PERDIDA": True, "GANADA": False}.get(state)}


def veto_summary(matches: list[dict[str, Any]]) -> dict[str, Any]:
    """Cuántos descartados por el cierre se habrían perdido (veto correcto) o ganado (veto erróneo)."""
    rows = [d for m in matches for d in m.get("descartados_cierre") or []]
    right = sum(1 for d in rows if d.get("veto_acierto") is True)
    wrong = sum(1 for d in rows if d.get("veto_acierto") is False)
    return {"total": len(rows), "vetos_correctos": right, "vetos_erroneos": wrong,
            "sin_resultado": len(rows) - right - wrong,
            "acierto_veto": round(right / (right + wrong), 4) if right + wrong else None}


# Tipos que son la misma selección vista desde distintos pasos del flujo (no apuestas distintas).
_MERGEABLE = {"FINALISTA", "PREFINALISTA", "RESERVA", "EXTRA", "AUTO_MOTOR", "AJUSTE_LLM"}


def _merge_same_selection(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Una sola fila por selección vigente: prefinalista, decisión final (NO BET sobre ese candidato),
    propuesta del motor y ajuste de contexto repiten el mismo `selection_id`. Se conserva la de menor
    orden y las demás pasan a `tambien_como` (2026-12-13)."""
    keep: dict[tuple[str, str], dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    for p in items:
        key = ("", p.get("selection_id") or "")
        if p["tipo"] in _MERGEABLE and p["vigente"] and p.get("selection_id"):
            first = keep.get(key)
            if first is not None:
                first.setdefault("tambien_como", []).append(type_label(p["tipo"]))
                # Códigos de tipo (los de la clave de marca de la consola) para marcar todas las filas fusionadas.
                first.setdefault("tambien_como_tipos", []).append(p["tipo"])
                for k, v in p.items():  # no perder datos (p. ej. familia, p_motor) que solo traía el duplicado
                    if first.get(k) is None and v is not None:
                        first[k] = v
                continue
            keep[key] = p
        out.append(p)
    return out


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
