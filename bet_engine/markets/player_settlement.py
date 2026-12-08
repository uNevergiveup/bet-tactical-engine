"""Liquidación de props de jugador con la respuesta de API-Football (2026-12-07): goleador y tarjeta
por eventos; remates, a puerta, faltas (cometidas + recibidas) y asistencias por estadística de jugador.

Datos: `events` y `lineups` de `fixtures?id=…` (ya en la caché local; sin llamadas nuevas).

Reglas Bwin (memoria del proyecto): el prop se anula si el jugador no es titular; solo cuenta el
tiempo reglamentario (90' + descuento); los goles en propia puerta no cuentan para el goleador; un
penalti fallado no es gol. "Recibe una tarjeta": amarilla o roja.

El nombre de Bwin ("Raskin, Nicolas" o "Nicolas Raskin") se casa con el de API-Football ("N.
Raskin") por apellido y, si lo hay, inicial del nombre, solo entre los titulares; si no sale un
único titular, NOT_SUPPORTED (nunca se arriesga un veredicto). Solo se anula si casa con un suplente.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

NOT_SUPPORTED = "NOT_SUPPORTED"
PUSH = "PUSH"
FAMILIES = frozenset({"PLAYER_SCORER", "PLAYER_CARDS", "PLAYER_SHOTS", "PLAYER_ON_TARGET",
                      "PLAYER_FOULS_COMMITTED", "PLAYER_ASSISTS", "PLAYER_TACKLES", "PLAYER_OFFSIDES"})
_KEY_RE = re.compile(r"^player_player_(scorer|cards|shots|on_target|fouls_committed|assists|tackles|offsides)_(\d+)_plus_")
# Estadística de jugador de API-Football por clave (null dentro de un bloque presente = 0). Las faltas
# de Bwin sin "a favor" son solo cometidas (regla 60, confirmado por el usuario el 2026-12-08).
# Remates y a puerta siguen la definición de la API,
# que cuenta el bloqueado como remate y el palo como no a puerta, igual que Bwin/Opta.
_STAT_FIELDS = {"shots": (("shots", "total"),), "on_target": (("shots", "on"),),
                "fouls_committed": (("fouls", "committed"),), "assists": (("goals", "assists"),),
                "tackles": (("tackles", "total"),), "offsides": (("offsides", None),)}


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
    played: list[list[Any]] = []  # [id, nombre] de quien jugó minutos (goleador: el suplente que entra cuenta)
    for block in fx.get("players") or []:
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
    status = ((fx.get("fixture") or {}).get("status") or {}).get("short")
    goals, cards = [], []
    for ev in fx.get("events") or []:
        elapsed = (ev.get("time") or {}).get("elapsed")
        pid = (ev.get("player") or {}).get("id")
        if not isinstance(elapsed, int) or elapsed > 90 or pid is None:
            continue
        if ev.get("type") == "Goal" and ev.get("detail") not in ("Own Goal", "Missed Penalty"):
            goals.append(pid)
        elif ev.get("type") == "Card":
            cards.append(pid)
    # Las estadísticas de jugador incluyen la prórroga: solo valen para partidos terminados en 90'.
    return {"starters": starters, "subs": [n for n in subs if n], "goals": goals, "cards": cards,
            "played": played, "stats": stats if status == "FT" else {}}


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


def settle(market_family: str | None, canonical_key: str | None, literal: Any,
           summary: dict[str, Any] | None) -> bool | str:
    m = _KEY_RE.match(str(canonical_key or ""))
    if not m or str(market_family or "").upper() not in FAMILIES or not isinstance(summary, dict):
        return NOT_SUPPORTED
    kind, threshold = m.group(1), int(m.group(2))
    hits = [pid for pid, name in summary.get("starters") or [] if same_player(literal, name)]
    if len(hits) > 1:
        return NOT_SUPPORTED
    if not hits and kind == "scorer" and summary.get("played") is not None:
        # Goleador (reglas 17c y 49 de Bwin): vale si el jugador sale al campo, aunque sea suplente;
        # solo se anula si no llega a jugar.
        sub_hits = [pid for pid, name in summary.get("played") or [] if same_player(literal, name)]
        if len(sub_hits) > 1:
            return NOT_SUPPORTED
        if sub_hits:
            return sum(1 for pid in summary.get("goals") or [] if pid == sub_hits[0]) >= threshold
    if not hits:
        # Suplente sin jugar, o prop que exige titular (tarjeta, estadísticas): Bwin anula. Sin casar con nadie de la convocatoria puede ser un nombre mal
        # escrito: no se arriesga un nulo.
        return PUSH if any(same_player(literal, n) for n in summary.get("subs") or []) else NOT_SUPPORTED
    if kind in ("scorer", "cards"):
        events = summary.get("goals" if kind == "scorer" else "cards") or []
        return sum(1 for pid in events if pid == hits[0]) >= threshold
    value = ((summary.get("stats") or {}).get(str(hits[0])) or {}).get(kind)
    return NOT_SUPPORTED if value is None else value >= threshold
