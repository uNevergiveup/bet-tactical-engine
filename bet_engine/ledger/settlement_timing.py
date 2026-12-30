"""Cuándo se pide el marcador de un partido y qué hacer si le faltan datos (decisión del usuario, 2026-12-29).

Antes se esperaba un tiempo fijo desde el inicio (2 h para pedir el marcador y 2 h 15 min para liquidar). El
28-12 Gil Vicente–Arouca terminó, su marcador se guardó a las 2 h 04 min y se quedó sin liquidar hasta que se
volvió a pulsar «Traer resultados» al día siguiente. Ahora:

- Se consulta desde `FIRST_CHECK` (1 h 45 min) y manda el estado de API-Football: solo `FINISHED` (final, final
  tras prórroga o tras penaltis) guarda marcador y liquida. En juego, prórroga, penaltis, aplazado, suspendido,
  abandonado, cancelado o adjudicado en los despachos no se guarda nada y se vuelve a preguntar la próxima vez.
- El marcador puede llegar antes que las estadísticas. Un pick que depende de un dato que aún falta (`gaps`) se
  queda sin liquidar hasta `DATA_WAIT` desde el inicio, y mientras tanto se vuelve a pedir el partido. Lo que se
  decide con el marcador se liquida en el momento.

Las reglas de liquidación (90 minutos, prórroga, props) no cambian: siguen en `bet_engine.markets`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from bet_engine.markets.goal_grid_settlement import NOT_SUPPORTED
from bet_engine.markets.stats_settlement import SUPPORTED_FAMILIES

FIRST_CHECK_HOURS = 1.75
FIRST_CHECK = timedelta(hours=FIRST_CHECK_HOURS)
# En la caché, 3 partidos sin estadísticas a las 4–5 h las tenían en la siguiente consulta: se espera un día.
DATA_WAIT = timedelta(hours=24)
FINISHED = ("FT", "AET", "PEN")
WAITING = "WAITING_DATA"

HALFTIME, GOAL_EVENTS = "descanso", "minutos y autores de los goles"
TEAM_STATS, PLAYERS, CARD_EVENTS = "estadísticas de equipo", "estadísticas de jugadores", "tarjetas por jugador"

_SCORERS = frozenset({"PLAYER_SCORER", "PLAYER_SCORER_H1", "PLAYER_EITHER_SCORES"})

HELP_TEXT = ("Cada partido se liquida en cuanto API-Football lo da por terminado; se le pregunta desde 1 h 45 min "
             "después del inicio. Si aún no ha acabado, se queda para la próxima vez que pulses «Traer resultados».")


def parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def is_final(doc: Any) -> bool:
    """True si un `liquidacion.json` guardado es de un partido terminado. Sin `status` (formato antiguo) vale."""
    score = (doc.get("final_score") or {}) if isinstance(doc, dict) else {}
    return (all(isinstance(score.get(k), int) and not isinstance(score.get(k), bool) for k in ("hg", "ag"))
            and score.get("status") in (None, *FINISHED))


# ─────────────────────────────── datos que faltan ───────────────────────────────

def gaps(summary: Any) -> list[str]:
    """Datos que faltan en el resumen de un partido terminado (`match_facts.detail_summary`)."""
    if not isinstance(summary, dict):
        return [HALFTIME, GOAL_EVENTS, TEAM_STATS, PLAYERS]
    out = []
    if not summary.get("halftime"):
        out.append(HALFTIME)
    if summary.get("goals") is None:  # sin eventos, o sus goles no suman el marcador
        out.append(GOAL_EVENTS)
    players, stats = summary.get("players"), summary.get("team_stats")
    if summary.get("status") != "FT":
        # Con prórroga las estadísticas nunca se usan (incluyen los 120'): no hay nada que esperar de ellas.
        return out if isinstance(players, dict) else [*out, PLAYERS]
    if not stats or any(v is None for side in stats.values() for v in (side or {}).values()):
        out.append(TEAM_STATS)
    if not isinstance(players, dict) or not players.get("stats"):
        out.append(PLAYERS)
    elif stats and len(players.get("cards") or []) < sum((side or {}).get(k) or 0 for side in stats.values()
                                                         for k in ("yellow", "red")):
        out.append(CARD_EVENTS)
    return out


def guard(family: Any, outcome: Any, summary: Any, kickoff: datetime, now: datetime) -> Any:
    """Veredicto de `settle_any` corregido por los datos que faltan: `WAITING` si aún pueden llegar.

    Solo frena lo que depende del dato ausente. Un goleador «perdido» cuando los goles con autor no suman el
    marcador no es una pérdida: espera y, si nunca cuadra, queda para liquidar a mano."""
    fam = str(family or "").upper()
    missing = gaps(summary)
    if not missing:
        return outcome
    waiting = now < kickoff + DATA_WAIT
    if outcome == NOT_SUPPORTED:
        return WAITING if waiting and fam in SUPPORTED_FAMILIES else outcome
    if GOAL_EVENTS in missing and ((fam in _SCORERS and outcome is False)
                                   or (fam == "PLAYER_H2H_GOALS" and isinstance(outcome, bool))):
        return WAITING if waiting else NOT_SUPPORTED
    if CARD_EVENTS in missing and fam == "PLAYER_CARDS" and outcome is False and waiting:
        return WAITING
    return outcome


def needs_recheck(doc: Any, kickoff: datetime | None) -> bool:
    """El marcador guardado tiene huecos y la última consulta fue antes de `DATA_WAIT`."""
    if kickoff is None or not isinstance(doc, dict) or not is_final(doc) or not gaps(doc.get("match_summary")):
        return False
    source = doc.get("source") or {}
    checked = parse_utc(source.get("rechecked_at_utc") or source.get("fetched_at_utc"))
    return checked is not None and checked < kickoff + DATA_WAIT


def fill_gaps(saved: Any, fresh: Any) -> Any:
    """Resumen guardado con sus huecos rellenos por una consulta posterior del mismo partido y marcador.
    Lo que ya había no se cambia: con ello pueden estar liquidados otros picks."""
    if not isinstance(fresh, dict):
        return saved
    if not isinstance(saved, dict):
        return fresh
    out = dict(saved)
    missing, still = gaps(saved), gaps(fresh)
    for gap, key in ((HALFTIME, "halftime"), (GOAL_EVENTS, "goals")):
        if gap in missing and gap not in still:
            out[key] = fresh.get(key)
    if TEAM_STATS in missing and fresh.get("team_stats"):
        old = saved.get("team_stats") or {}
        out["team_stats"] = {side: {**values, **{k: v for k, v in (old.get(side) or {}).items() if v is not None}}
                             for side, values in fresh["team_stats"].items()}
    # Los jugadores van en bloque (alineación, goles, tarjetas y estadística por id de la misma respuesta).
    for gap in (PLAYERS, CARD_EVENTS, GOAL_EVENTS):
        if gap in missing and gap not in still and isinstance(fresh.get("players"), dict):
            out["players"] = fresh["players"]
            break
    return out


# ─────────────────────────────── partidos sin liquidar, para la consola ───────────────────────────────

# estado de API-Football -> (motivo, frase, merece la pena volver a pulsar hoy)
_STATES = {
    **dict.fromkeys(("1H", "HT", "2H", "LIVE"), ("EN_JUEGO", "sigue en juego", True)),
    **dict.fromkeys(("ET", "BT", "P"), ("PRORROGA_O_PENALTIS", "está en la prórroga o en los penaltis", True)),
    **dict.fromkeys(("SUSP", "INT"), ("SUSPENDIDO", "está suspendido o interrumpido", True)),
    **dict.fromkeys(("PST", "TBD"), ("APLAZADO", "está aplazado", False)),
    "NS": ("NO_EMPEZADO", "aún no ha empezado según API-Football", True),
    "ABD": ("ABANDONADO", "se abandonó sin terminar", False),
    "CANC": ("CANCELADO", "está cancelado", False),
    "AWD": ("ADJUDICADO", "se decidió en los despachos, no en el campo", False),
    "WO": ("ADJUDICADO", "se decidió por incomparecencia", False),
}
_MADRID = ZoneInfo("Europe/Madrid")


def _reason(match: dict[str, Any], kickoff: datetime, now: datetime, fetched: dict[str, Any] | None,
            mismatched: Iterable[int]) -> tuple[str, str, bool]:
    fid = match["fixture_id"]
    if fid in mismatched:
        return "EQUIPOS_NO_COINCIDEN", "el marcador guardado es de otros equipos", False
    if now < kickoff + FIRST_CHECK:
        at = (kickoff + FIRST_CHECK).astimezone(_MADRID)
        return "AUN_PRONTO", f"aún es pronto: se podrá consultar desde las {at:%H:%M}", True
    state = ((fetched or {}).get("estados") or {}).get(fid)
    if state:
        code = state.get("estado")
        if code in _STATES:
            reason, text, retry = _STATES[code]
            minute = state.get("minuto")
            return reason, text + (f" (min. {minute})" if reason == "EN_JUEGO" and minute else ""), retry
        return "SIN_MARCADOR_FINAL", f"API-Football aún no da el marcador final (estado {code or 'desconocido'})", True
    if fetched is None:
        return "SIN_CONSULTAR", "no se ha consultado a API-Football", True
    if fetched.get("errors"):
        return "ERROR_API", "API-Football no respondió a la consulta", True
    return "SIN_RESPUESTA", "API-Football no devolvió datos de este partido", True


def unsettled_matches(matches: Iterable[dict[str, Any]], *, now: datetime, fetched: dict[str, Any] | None,
                      summaries: dict[int, Any], mismatched: Iterable[int] = ()) -> list[dict[str, Any]]:
    """Partidos ya empezados con picks vigentes sin liquidar y por qué. `matches` son los de
    `picks_view.list_picks`, leídos después de liquidar; `summaries`, los resúmenes guardados por partido."""
    out = []
    mismatched = set(mismatched)
    for m in matches:
        kickoff = parse_utc(m.get("kickoff_utc") or m.get("kickoff_madrid"))
        if kickoff is None or now < kickoff:
            continue
        open_picks = [p for p in m.get("picks") or [] if p.get("vigente") and p.get("selection_id")
                      and not p.get("retirado_por_la_casa") and p.get("liquidacion") in (None, "SIN_LIQUIDACION")]
        groups: dict[tuple[str, str, bool], list[dict[str, Any]]] = {}
        missing: list[str] = []
        for p in open_picks:
            if m.get("marcador") is None:
                key = _reason(m, kickoff, now, fetched, mismatched)
            else:
                missing = gaps(summaries.get(m["fixture_id"]))
                if p.get("liquidacion") is None and missing and now < kickoff + DATA_WAIT:
                    key = ("ESPERANDO_DATOS", "terminado, pero a API-Football aún le faltan datos: "
                           + ", ".join(missing), True)
                else:
                    key = ("REVISAR_A_MANO", "terminado; el motor no puede decidir este pick, márcalo tú", False)
            groups.setdefault(key, []).append(p)
        for (reason, text, retry), picks in groups.items():
            name = m.get("match") or str(m["fixture_id"])
            out.append({
                "fixture_id": m["fixture_id"], "partido": name, "kickoff_utc": kickoff.isoformat(),
                "motivo": reason, "texto": f"{name}: {text}.", "reintentar": retry,
                "consultar_desde_utc": (kickoff + FIRST_CHECK).isoformat(),
                "estado_api": (((fetched or {}).get("estados") or {}).get(m["fixture_id"]) or {}).get("estado"),
                "faltan": missing if reason == "ESPERANDO_DATOS" else [],
                "incluye_pick_principal": any(p.get("es_apuesta") for p in picks),
                "picks": [{"tipo": p.get("tipo"), "tipo_label": p.get("tipo_label"),
                           "selection_id": p.get("selection_id"), "mercado": p.get("mercado"),
                           "seleccion": p.get("seleccion")} for p in picks]})
    return sorted(out, key=lambda r: (r["kickoff_utc"], r["fixture_id"], r["motivo"]))
