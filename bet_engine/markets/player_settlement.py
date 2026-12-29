"""Liquidación de props de jugador con la respuesta de API-Football (2026-12-07): goleador y tarjeta
por eventos; remates, a puerta, faltas (cometidas + recibidas) y asistencias por estadística de jugador.

"Marca o asiste" (2026-12-21): gol por evento y asistencia por el campo `assist` del evento, cruzados con la
estadística del jugador; si discrepan, NOT_SUPPORTED (liquidación manual).

Datos: `events` y `lineups` de `fixtures?id=…` (ya en la caché local; sin llamadas nuevas).

Reglas Bwin (memoria del proyecto): el prop se anula si el jugador no es titular; solo cuenta el
tiempo reglamentario (90' + descuento); los goles en propia puerta no cuentan para el goleador; un
penalti fallado no es gol. "Recibe una tarjeta": amarilla o roja.

Yo Sports (2026-12-09): goleador en la 1.ª parte (goles con `elapsed` <= 45, descuento incluido) y
duelos de dos jugadores (más tiros a puerta, más goles, cualquiera de los dos marca), con los dos
nombres en el título del mercado y nulo si alguno no es titular.

El nombre de Bwin ("Raskin, Nicolas" o "Nicolas Raskin") se casa con el de API-Football ("N.
Raskin") por apellido y, si lo hay, inicial del nombre, solo entre los titulares; si no sale un
único titular, NOT_SUPPORTED (nunca se arriesga un veredicto). Solo se anula si casa con un suplente.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# Goleador suplente (reglamento de YoSports, sección C punto 14, 2026-12-13): "Jugador marca un número
# de goles" exige titular en prepartido y se anula si no lo es. Bwin (reglas 17c y 49) lo daba por
# válido si salía al campo: poner True solo para reproducir esa regla (histórico de Bwin).
SUBSTITUTE_SCORER_COUNTS = False

NOT_SUPPORTED = "NOT_SUPPORTED"
PUSH = "PUSH"
PAIR_FAMILIES = frozenset({"PLAYER_H2H_ON_TARGET", "PLAYER_H2H_GOALS", "PLAYER_EITHER_SCORES"})
FAMILIES = frozenset({"PLAYER_SCORER", "PLAYER_CARDS", "PLAYER_SHOTS", "PLAYER_ON_TARGET",
                      "PLAYER_FOULS_COMMITTED", "PLAYER_ASSISTS", "PLAYER_TACKLES", "PLAYER_OFFSIDES",
                      "PLAYER_SCORER_H1", "PLAYER_GOAL_OR_ASSIST"}) | PAIR_FAMILIES
_KEY_RE = re.compile(r"^player_player_(scorer_h1|scorer|cards|shots|on_target|fouls_committed|assists|tackles|offsides)"
                     r"_(\d+)_plus_")
# Duelos (Yo Sports, 2026-12-09): player_pair_{on_target|goals}_{a|b|eq}_… y player_pair_either_scores_yes_….
_PAIR_KEY_RE = re.compile(r"^player_pair_(on_target|goals|either_scores)_(a|b|eq|yes)_")
_PAIR_HEADER_RES = (re.compile(r"(?i)^duelo de jugadores: (.+?) vs (.+?) - "),
                    re.compile(r"(?i)^cualquiera de los dos marca: (.+?) / (.+?)(?: \|.*)?$"))
# Estadística de jugador de API-Football por clave (null dentro de un bloque presente = 0). Las faltas
# de Bwin sin "a favor" son solo cometidas (regla 60, confirmado por el usuario el 2026-12-08).
# A puerta sigue la definición de la API (el palo no es a puerta), igual que Bwin/Opta. Remates: Bwin cuenta
# a puerta, fuera y bloqueados, pero la API suele dejar los bloqueados fuera del jugador (2026-12-29); los que
# faltan en su equipo van en `shots_missing` y, si con ellos podría llegar a la línea, no se da por perdido.
_STAT_FIELDS = {"shots": (("shots", "total"),), "on_target": (("shots", "on"),),
                "fouls_committed": (("fouls", "committed"),), "assists": (("goals", "assists"),),
                "tackles": (("tackles", "total"),), "offsides": (("offsides", None),),
                # Solo para cruzar con los eventos en "marca o asiste" (goals.total excluye los goles en propia).
                "goals_stat": (("goals", "total"),)}


def _norm(text: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z ]+", " ", raw).strip()


def _parts(name: Any) -> tuple[str, str]:
    """(inicial del nombre o '', apellido) de un nombre de Bwin o de API-Football."""
    raw = str(name or "")
    if "," in raw:
        last, first = raw.split(",", 1)
        last_n, first_n = _norm(last).split(), _norm(first).split()
        return (first_n[0][0] if first_n else ""), (last_n[-1] if last_n else "")
    tokens = _norm(raw).split()
    if not tokens:
        return "", ""
    return (tokens[0][0] if len(tokens) > 1 else ""), tokens[-1]


def same_player(bwin_name: Any, api_name: Any) -> bool:
    bi, bl = _parts(bwin_name)
    ai, al = _parts(api_name)
    return bool(bl) and bl == al and (not bi or not ai or bi == ai)


def player_summary(fx: dict) -> dict[str, Any] | None:
    """{"starters": [[id, nombre]], "goals": [id], "cards": [id]} a 90', o None sin alineaciones.

    Se casa por id de jugador: los eventos y las alineaciones de API-Football escriben el nombre
    distinto ("M'Bala Nzola" frente a "G. Mancini")."""
    from bet_engine.context.hour_batch_players import missing_blocked_shots

    lineups = fx.get("lineups")
    if not isinstance(lineups, list) or len(lineups) != 2:
        return None
    starters = [[(p.get("player") or {}).get("id"), (p.get("player") or {}).get("name")]
                for team in lineups for p in team.get("startXI") or []]
    starters = [s for s in starters if s[0] is not None and s[1]]
    if len(starters) < 20:
        return None
    subs = [(p.get("player") or {}).get("name") for team in lineups for p in team.get("substitutes") or []]
    stats: dict[str, dict[str, int]] = {}
    shots_missing: dict[str, int | None] = {}
    played: list[list[Any]] = []  # [id, nombre] de quien jugó minutos (goleador: el suplente que entra cuenta)
    for block in fx.get("players") or []:
        missing = missing_blocked_shots(fx, (block.get("team") or {}).get("id"))
        for p in block.get("players") or []:
            pid = (p.get("player") or {}).get("id")
            st = (p.get("statistics") or [{}])[0]
            if pid is None or not (st.get("games") or {}).get("minutes"):
                continue
            played.append([pid, (p.get("player") or {}).get("name")])
            row = {}
            for kind, fields in _STAT_FIELDS.items():
                vals = [_stat(st, b, k) for b, k in fields]
                if all(v is not None for v in vals):
                    row[kind] = sum(vals)
            stats[str(pid)] = row
            shots_missing[str(pid)] = missing
    status = ((fx.get("fixture") or {}).get("status") or {}).get("short")
    goals, cards, goals_h1, assists = [], [], [], []
    for ev in fx.get("events") or []:
        elapsed = (ev.get("time") or {}).get("elapsed")
        pid = (ev.get("player") or {}).get("id")
        if not isinstance(elapsed, int) or elapsed > 90 or pid is None:
            continue
        if ev.get("type") == "Goal" and ev.get("detail") not in ("Own Goal", "Missed Penalty"):
            goals.append(pid)
            apid = (ev.get("assist") or {}).get("id")
            if apid is not None:  # el campo `assist` del evento de gol (pasador directo según API-Football)
                assists.append(apid)
            if elapsed <= 45:  # el descuento de la 1.ª parte va como 45 + extra
                goals_h1.append(pid)
        elif ev.get("type") == "Card":
            cards.append(pid)
    # Las estadísticas de jugador incluyen la prórroga: solo valen para partidos terminados en 90'.
    return {"starters": starters, "subs": [n for n in subs if n], "goals": goals, "cards": cards,
            "goals_h1": goals_h1, "assist_events": assists, "played": played, "stats": stats if status == "FT" else {},
            "shots_missing": shots_missing if status == "FT" else {}}


def _stat(stats: dict, block: str, key: str | None) -> int | None:
    if key is None:  # campo suelto (offsides)
        if block not in stats:
            return None
        v = stats.get(block)
        return 0 if v is None else (int(v) if isinstance(v, (int, float)) and v >= 0 else None)
    doc = stats.get(block)
    if not isinstance(doc, dict):
        return None
    v = doc.get(key)
    return 0 if v is None else (int(v) if isinstance(v, (int, float)) and v >= 0 else None)


def _player_count(kind: str, name: Any, summary: dict[str, Any]) -> int | str:
    """Goles (o estadística) de un titular a 90'; PUSH si es suplente; NOT_SUPPORTED si no casa."""
    hits = [pid for pid, n in summary.get("starters") or [] if same_player(name, n)]
    if len(hits) != 1:
        if not hits and any(same_player(name, n) for n in summary.get("subs") or []):
            return PUSH
        return NOT_SUPPORTED
    if kind == "goals":
        return sum(1 for pid in summary.get("goals") or [] if pid == hits[0])
    value = ((summary.get("stats") or {}).get(str(hits[0])) or {}).get(kind)
    return NOT_SUPPORTED if value is None else value


def settle_goal_or_assist(literal: Any, summary: dict[str, Any] | None) -> bool | str:
    """"Jugador marca o asiste" (1+ gol o asistencia en 90'), cruzando eventos y estadística de jugador.

    - No titular = PUSH (la casa anula); nombre que no casa o ambiguo = NOT_SUPPORTED.
    - Sí: un gol (evento, sin propia puerta ni penalti fallado) o una asistencia (campo `assist` del
      evento de gol), confirmado por la estadística del jugador cuando existe (partido a 90').
    - No: eventos y estadística coinciden en 0 goles y 0 asistencias.
    - Eventos y estadística discrepan, o no hay estadística para confirmar un "no" (prórroga): NOT_SUPPORTED,
      para liquidar a mano con `settle-pivot` en vez de arriesgar un veredicto (la asistencia depende del
      proveedor: Bwin usa Opta/StatsBomb y API-Football puede diferir en casos raros)."""
    if not isinstance(summary, dict) or "assist_events" not in summary:
        return NOT_SUPPORTED  # resumen guardado antes del 2026-12-21, sin asistencias por evento
    hits = [pid for pid, name in summary.get("starters") or [] if same_player(literal, name)]
    if len(hits) != 1:
        if not hits and any(same_player(literal, n) for n in summary.get("subs") or []):
            return PUSH
        return NOT_SUPPORTED
    pid = hits[0]
    g_ev = sum(1 for x in summary.get("goals") or [] if x == pid)
    a_ev = sum(1 for x in summary.get("assist_events") or [] if x == pid)
    row = (summary.get("stats") or {}).get(str(pid))
    g_st, a_st = (row or {}).get("goals_stat"), (row or {}).get("assists")
    has_stats = g_st is not None and a_st is not None
    if (g_ev > 0 and (not has_stats or g_st > 0)) or (a_ev > 0 and (not has_stats or a_st > 0)):
        return True
    if has_stats and g_ev == a_ev == g_st == a_st == 0:
        return False
    return NOT_SUPPORTED


def settle_pair(canonical_key: str | None, header: Any, summary: dict[str, Any] | None) -> bool | str:
    """Duelo de dos jugadores (más a puerta / más goles) o "cualquiera de los dos marca". Los dos
    deben ser titulares (si no, nulo, como los props de Kambi/Bwin); los nombres salen del título."""
    m = _PAIR_KEY_RE.match(str(canonical_key or ""))
    names = next((r.match(str(header or "").strip()) for r in _PAIR_HEADER_RES if r.match(str(header or "").strip())), None)
    if not m or not names or not isinstance(summary, dict):
        return NOT_SUPPORTED
    kind = "on_target" if m.group(1) == "on_target" else "goals"
    counts = [_player_count(kind, names.group(i), summary) for i in (1, 2)]
    if NOT_SUPPORTED in counts:
        return NOT_SUPPORTED
    if PUSH in counts:
        return PUSH
    a, b = counts
    if m.group(1) == "either_scores":
        return a > 0 or b > 0
    return {"a": a > b, "b": b > a, "eq": a == b}[m.group(2)]


def settle(market_family: str | None, canonical_key: str | None, literal: Any,
           summary: dict[str, Any] | None, header: Any = None) -> bool | str:
    if str(market_family or "").upper() in PAIR_FAMILIES:
        return settle_pair(canonical_key, header, summary)
    if str(market_family or "").upper() == "PLAYER_GOAL_OR_ASSIST":
        return settle_goal_or_assist(literal, summary)
    m = _KEY_RE.match(str(canonical_key or ""))
    if not m or str(market_family or "").upper() not in FAMILIES or not isinstance(summary, dict):
        return NOT_SUPPORTED
    kind, threshold = m.group(1), int(m.group(2))
    if kind == "scorer_h1" and "goals_h1" not in summary:
        return NOT_SUPPORTED  # resumen guardado antes del 2026-12-09, sin minutos de gol por jugador
    hits = [pid for pid, name in summary.get("starters") or [] if same_player(literal, name)]
    if len(hits) > 1:
        return NOT_SUPPORTED
    if (SUBSTITUTE_SCORER_COUNTS and not hits and kind in ("scorer", "scorer_h1")
            and summary.get("played") is not None):
        # Goleador (reglas 17c y 49 de Bwin): vale si el jugador sale al campo, aunque sea suplente;
        # solo se anula si no llega a jugar. En YoSports (por defecto) el suplente anula como el resto.
        sub_hits = [pid for pid, name in summary.get("played") or [] if same_player(literal, name)]
        if len(sub_hits) > 1:
            return NOT_SUPPORTED
        if sub_hits:
            events = summary.get("goals_h1" if kind == "scorer_h1" else "goals") or []
            return sum(1 for pid in events if pid == sub_hits[0]) >= threshold
    if not hits:
        # Suplente sin jugar, o prop que exige titular (tarjeta, estadísticas): Bwin anula. Sin casar con nadie de la convocatoria puede ser un nombre mal
        # escrito: no se arriesga un nulo.
        return PUSH if any(same_player(literal, n) for n in summary.get("subs") or []) else NOT_SUPPORTED
    if kind in ("scorer", "scorer_h1", "cards"):
        events = summary.get({"scorer": "goals", "scorer_h1": "goals_h1", "cards": "cards"}[kind]) or []
        return sum(1 for pid in events if pid == hits[0]) >= threshold
    value = ((summary.get("stats") or {}).get(str(hits[0])) or {}).get(kind)
    if value is None:
        return NOT_SUPPORTED
    if kind == "shots" and value < threshold:
        # Sin saber cuántos bloqueados faltan, o si con ellos llegaría a la línea: revisión a mano.
        missing = (summary.get("shots_missing") or {}).get(str(hits[0]))
        if missing is None or value + missing >= threshold:
            return NOT_SUPPORTED
    return value >= threshold
