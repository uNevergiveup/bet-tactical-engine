"""Goles de la 2.ª parte y "1er equipo en marcar" (2026-12-07): contratos, modelo y liquidación.

| Familia | Encabezado Bwin | Clave |
|---|---|---|
| GOALS_H2 | Total de goles \\| 2ª parte | h2_over_1_5_goals, h2_under_0_5_goals… |
| GOALS_TEAM_H2 | <Equipo> - Total de goles \\| 2ª parte | h2_home_over_0_5_goals… |
| 1X2_H2 | Resultado del partido \\| 2ª parte | h2_home_win / h2_draw / h2_away_win |
| DOUBLE_CHANCE_H2 | Doble oportunidad \\| 2ª parte | h2_double_chance_1x / x2 / 12 |
| DNB_H2 | Ganador sin empate \\| 2ª parte | h2_dnb_home / h2_dnb_away (devolución si empatan la 2.ª) |
| BTTS_H2 | Ambos equipos marcan \\| 2ª parte | h2_btts_yes / h2_btts_no |
| FIRST_TO_SCORE(_H1/_H2) | 1er equipo en marcar (\\| 1ª/2ª parte) | fts_{ft,h1,h2}_{home,none,away} |
| LEADS_AT_ANY_TIME | <Equipo> va por delante en el marcador en cualquier momento | lead_any_{home,away}_{yes,no} |

Modelo: λ de la 2.ª parte = λ(90') × fracción por sede (`distributions.h2_goal_lambdas`, ajustada
fuera de muestra con `tools/evaluate_h2_goal_share.py`); goles de cada equipo Poisson
independientes. "1er equipo en marcar" en un periodo con λ local y visitante: el primer gol llega
con probabilidad 1 − e^−(λl+λv) y es del local con probabilidad λl / (λl + λv) (procesos de Poisson
en competencia; supone ritmo constante dentro del periodo). "Va por delante en cualquier momento":
la secuencia de goles de cada mitad (cuántos: Poisson; de quién: local con λl/(λl+λv) de esa mitad)
recorrida con la diferencia de goles y si el equipo ya ha ido por delante.

Liquidación: 2.ª parte con el final menos el descanso (`stats_settlement.HALF_FAMILIES`); "1er
equipo en marcar" con la cronología de goles (`MatchFacts.goals`, minuto 1–45+ = 1.ª parte).
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable

H2_FAMILIES = frozenset({"GOALS_H2", "GOALS_TEAM_H2", "1X2_H2", "DOUBLE_CHANCE_H2", "DNB_H2", "BTTS_H2"})
FIRST_TO_SCORE_FAMILIES = frozenset({"FIRST_TO_SCORE", "FIRST_TO_SCORE_H1", "FIRST_TO_SCORE_H2"})
TIMELINE_FAMILIES = FIRST_TO_SCORE_FAMILIES | {"LEADS_AT_ANY_TIME"}
FAMILIES = H2_FAMILIES | TIMELINE_FAMILIES

_H2_KEY_RE = re.compile(
    r"^h2_(?:(?:(home|away)_)?(over|under)_(\d+)_5_goals|home_win|draw|away_win|double_chance_(?:1x|x2|12)"
    r"|dnb_(?:home|away)|btts_(?:yes|no))$"
)
_FTS_KEY_RE = re.compile(r"^fts_(ft|h1|h2)_(home|none|away)$")
_LEAD_KEY_RE = re.compile(r"^lead_any_(home|away)_(yes|no)$")
_FTS_FAMILY = {"ft": "FIRST_TO_SCORE", "h1": "FIRST_TO_SCORE_H1", "h2": "FIRST_TO_SCORE_H2"}

Pred = Callable[[int, int], bool]
_SIMPLE: dict[str, tuple[str, Pred, str]] = {
    "h2_home_win": ("1X2_H2", lambda i, j: i > j, "THREE_WAY_SECOND_HALF"),
    "h2_draw": ("1X2_H2", lambda i, j: i == j, "THREE_WAY_SECOND_HALF"),
    "h2_away_win": ("1X2_H2", lambda i, j: i < j, "THREE_WAY_SECOND_HALF"),
    "h2_double_chance_1x": ("DOUBLE_CHANCE_H2", lambda i, j: i >= j, "DOUBLE_CHANCE_SECOND_HALF"),
    "h2_double_chance_x2": ("DOUBLE_CHANCE_H2", lambda i, j: i <= j, "DOUBLE_CHANCE_SECOND_HALF"),
    "h2_double_chance_12": ("DOUBLE_CHANCE_H2", lambda i, j: i != j, "DOUBLE_CHANCE_SECOND_HALF"),
    "h2_btts_yes": ("BTTS_H2", lambda i, j: i >= 1 and j >= 1, "BTTS_SECOND_HALF"),
    "h2_btts_no": ("BTTS_H2", lambda i, j: i == 0 or j == 0, "BTTS_SECOND_HALF"),
}


def family_of(key: str | None) -> str | None:
    k = str(key or "")
    spec = h2_market(k)
    if spec is not None:
        return spec[0]
    m = _FTS_KEY_RE.match(k)
    if m:
        return _FTS_FAMILY[m.group(1)]
    return "LEADS_AT_ANY_TIME" if _LEAD_KEY_RE.match(k) else None


def h2_market(key: str) -> tuple[str, Pred, Pred | None, str] | None:
    """(familia, predicado de ganar, predicado de devolución o None, regla) de una clave de goles de
    2.ª parte; i/j = goles local/visitante en la 2.ª parte."""
    m = _H2_KEY_RE.match(key)
    if not m:
        return None
    side, direction, whole = m.groups()
    if direction:
        line = int(whole) + 0.5
        over = direction == "over"
        if side:
            idx = 0 if side == "home" else 1
            return ("GOALS_TEAM_H2", (lambda i, j: ((i, j)[idx] > line) == over), None,
                    "OVER_UNDER_HALF_LINE_SECOND_HALF")
        return "GOALS_H2", (lambda i, j: (i + j > line) == over), None, "OVER_UNDER_HALF_LINE_SECOND_HALF"
    if key in _SIMPLE:
        fam, pred, rule = _SIMPLE[key]
        return fam, pred, None, rule
    win: Pred = (lambda i, j: i > j) if key == "h2_dnb_home" else (lambda i, j: i < j)
    return "DNB_H2", win, (lambda i, j: i == j), "DRAW_NO_BET_SECOND_HALF_PUSH_REFUND_ON_DRAW"


def first_to_score_key(period: str, pick: str) -> str | None:
    """Clave para el catálogo: period FT/H1/H2, pick home/none/away."""
    p = {"FT": "ft", "H1": "h1", "H2": "h2"}.get(period)
    return f"fts_{p}_{pick}" if p and pick in ("home", "none", "away") else None


def first_to_score_period(key: str) -> tuple[str, str] | None:
    m = _FTS_KEY_RE.match(str(key or ""))
    return (m.group(1), m.group(2)) if m else None


def first_to_score_probability(pick: str, lh: float, la: float) -> float:
    total = max(1e-9, lh + la)
    p_goal = 1.0 - math.exp(-total)
    if pick == "none":
        return 1.0 - p_goal
    return p_goal * (lh if pick == "home" else la) / total


def settle_first_to_score(key: str, goals: Any) -> bool | str:
    """True/False con la cronología (lado, minuto, descuento) de los goles a 90'; NOT_SUPPORTED si
    falta o la clave no se reconoce."""
    parsed = first_to_score_period(key)
    if parsed is None or goals is None:
        return "NOT_SUPPORTED"
    period, pick = parsed
    in_period = []
    for side, elapsed, _extra, *_ in goals:
        if elapsed is None:
            return "NOT_SUPPORTED"
        half = 1 if int(elapsed) <= 45 else 2
        if period == "ft" or (period == "h1" and half == 1) or (period == "h2" and half == 2):
            in_period.append((int(elapsed), int(_extra or 0), side))
    if not in_period:
        return pick == "none"
    first = min(in_period)[2]
    return pick == first


def lead_key(side: str, yes: bool) -> str | None:
    return f"lead_any_{side}_{'yes' if yes else 'no'}" if side in ("home", "away") else None


def parse_lead_key(key: str) -> tuple[str, bool] | None:
    m = _LEAD_KEY_RE.match(str(key or ""))
    return (m.group(1), m.group(2) == "yes") if m else None


def lead_probability(side: str, halves: list[tuple[float, float]], max_goals: int = 10) -> float:
    """P(el equipo `side` va por delante en algún momento) con las λ (local, visitante) de cada mitad."""
    state = {(0, False): 1.0}  # (diferencia local − visitante, ya ha ido por delante)
    sign = 1 if side == "home" else -1
    for lh, la in halves:
        total = max(1e-9, lh + la)
        p_home = lh / total
        pois = [math.exp(-total) * total ** k / math.factorial(k) for k in range(max_goals + 1)]
        new: dict[tuple[int, bool], float] = {}
        # Distribución tras k goles de la mitad, acumulando según P(N = k).
        cur = dict(state)
        for k in range(max_goals + 1):
            for st, pr in cur.items():
                new[st] = new.get(st, 0.0) + pr * pois[k]
            nxt: dict[tuple[int, bool], float] = {}
            for (d, led), pr in cur.items():
                for step, q in ((1, p_home), (-1, 1.0 - p_home)):
                    nd = d + step
                    key = (nd, led or sign * nd > 0)
                    nxt[key] = nxt.get(key, 0.0) + pr * q
            cur = nxt
        norm = sum(new.values())
        state = {k: v / norm for k, v in new.items()}
    return sum(v for (_, led), v in state.items() if led)


def settle_lead(key: str, goals: Any) -> bool | str:
    parsed = parse_lead_key(key)
    if parsed is None or goals is None:
        return "NOT_SUPPORTED"
    side, yes = parsed
    diff, led = 0, False
    # Regla 30 de Bwin: los goles en propia meta no cuentan para ir por delante. Una línea antigua sin
    # el 4.º campo se lee como sin propia meta.
    for g_side, elapsed, extra, *rest in sorted(goals, key=lambda g: (int(g[1]), int(g[2] or 0))):
        if elapsed is None:
            return "NOT_SUPPORTED"
        if rest and rest[0]:
            continue
        diff += 1 if g_side == "home" else -1
        led = led or (diff > 0 if side == "home" else diff < 0)
    return led == yes
