"""Liquidación de córners, tarjetas y mercados de 1.ª/2.ª parte (P7, auditoría 2026-12-06).

Hasta P7 el ledger solo liquidaba goles a tiempo completo (`goal_grid_settlement`): córners,
tarjetas y todo lo de 1.ª parte quedaban NOT_SUPPORTED. Sin resultados no hay calibración ni
contraste con el mercado, así que esas familias nunca podían salir de exploratorio, y un
PICK_LLM o un pivote sobre ellas no se podía medir.

Este módulo es puro (sin E/S): recibe los "hechos del partido" (`MatchFacts`, ver
`bet_engine/ledger/match_facts.py`) y devuelve True / False / PUSH / NOT_SUPPORTED con la misma
convención que `settle_goal_grid_selection`. Reglas Bwin/Opta confirmadas por el usuario:

- Córners y tarjetas: solo 90' + descuento. Un partido que no terminó en FT (prórroga) no se
  liquida con estas estadísticas, porque las de API-Football incluyen la prórroga.
- Tarjetas: amarilla = 1, roja = 2 (mismo conteo que `card_model`). API-Football puede contar la
  segunda amarilla de una expulsión como amarilla además de la roja; Bwin no la suma. Por eso con
  rojas se calcula el intervalo [amarillas + 2·rojas − rojas, amarillas + 2·rojas] y solo se
  liquida si ambos extremos dan el mismo resultado. Si no, NOT_SUPPORTED (`ambiguo`).
- 1.ª parte: marcador al descanso. 2.ª parte: marcador final menos el del descanso.

Fuera de alcance (siguen NOT_SUPPORTED): córners y tarjetas por mitades (API-Football no da
estadísticas por mitad en la respuesta que se guarda), CARDS_FT_UNKNOWN, tarjeta roja sí/no,
hándicap 1-2 de línea entera y props sin liquidación propia.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import goal_derived, half_goal_markets, half_stats_markets, minute_derived, player_settlement
from .goal_grid_settlement import NOT_SUPPORTED, PUSH, settle_european_handicap, settle_goal_grid_selection

# Familia de mitad → (familia de tiempo completo equivalente, mitad).
HALF_FAMILIES = {
    "GOALS_H1": ("GOALS_FT", "h1"), "GOALS_H2": ("GOALS_FT", "h2"),
    "GOALS_TEAM_H1": ("GOALS_TEAM", "h1"), "GOALS_TEAM_H2": ("GOALS_TEAM", "h2"),
    "1X2_H1": ("MATCH_RESULT_1X2", "h1"), "1X2_H2": ("MATCH_RESULT_1X2", "h2"),
    "DOUBLE_CHANCE_H1": ("DOUBLE_CHANCE", "h1"), "DOUBLE_CHANCE_H2": ("DOUBLE_CHANCE", "h2"),
    "BTTS_H1": ("BTTS", "h1"), "BTTS_H2": ("BTTS", "h2"),
    "DNB_H1": ("DRAW_NO_BET", "h1"), "DNB_H2": ("DRAW_NO_BET", "h2"),
}
CORNER_FAMILIES = frozenset({"CORNERS_TOTAL", "CORNERS_TEAM", "CORNERS_BOTH_TEAMS", "CORNERS_MOST"})
CARD_FAMILIES = frozenset({"CARDS_TOTAL", "CARDS_FT_HOME", "CARDS_FT_AWAY", "CARDS_BOTH_TEAMS", "CARDS_MOST"})
# Remates, tiros a puerta y faltas de partido o equipo a 90' (2026-12-09, mercados raros rescatables).
_COUNT_FIELDS = {"SHOTS_COLLECTIVE": "shots", "ON_TARGET_COLLECTIVE": "on_target", "FOULS_COLLECTIVE": "fouls"}
# P8 fase 1: mercados derivados de goles (goal_derived), con marcador final y descanso.
SUPPORTED_FAMILIES = (frozenset(HALF_FAMILIES) | CORNER_FAMILIES | CARD_FAMILIES | goal_derived.FAMILIES
                      | minute_derived.FAMILIES | half_stats_markets.FAMILIES
                      | half_goal_markets.TIMELINE_FAMILIES | player_settlement.FAMILIES
                      | {"EUROPEAN_HANDICAP_1X2_H1", "SAVES_TEAM", "SAVES_TOTAL", "ON_TARGET_MOST",
                         "OFFSIDES_COLLECTIVE"} | frozenset(_COUNT_FIELDS))
_TEAM_COUNT_RE = re.compile(r"^(?:(home|away)_)?(over|under)_(\d+)_(\d+)_(shots|on_target|fouls)$")

_COUNT_OU_RE = re.compile(r"^(?:(home|away)_)?(over|under)_(\d+)_(\d+)_(corners|cards)$")
_BOTH_RE = re.compile(r"^\s*(\d+)\s*\+\s*·\s*(s[ií]|no)\s*$", re.I)
_DRAW_LITERALS = frozenset({"x", "empate", "draw"})


@dataclass(frozen=True)
class MatchFacts:
    """Lo que se sabe del partido terminado. `None` en un campo = dato no disponible."""
    hg: int
    ag: int
    status: str | None = None                       # FT / AET / PEN
    ht: tuple[int, int] | None = None               # marcador al descanso
    corners: tuple[int, int] | None = None          # (local, visitante), 90'
    yellows: tuple[int, int] | None = None
    reds: tuple[int, int] | None = None
    team_names: dict[str, str] = field(default_factory=dict)  # literales Bwin {"home": ..., "away": ...}
    goals: tuple[tuple[str, int, int | None], ...] | None = None  # (lado, elapsed, extra), 90' (P8 fase 2)
    half_corners: dict[int, tuple[int, int]] | None = None   # {1: (l, v), 2: (l, v)} (P8 fase 3)
    half_cards: dict[int, tuple[int, int, int, int]] | None = None  # {mitad: (amar. l, roj. l, amar. v, roj. v)}
    players: dict[str, Any] | None = None  # titulares, goleadores y amonestados a 90' (player_settlement)
    saves: tuple[int, int] | None = None   # paradas del portero (local, visitante), 2026-12-08
    on_target: tuple[int, int] | None = None  # tiros a puerta (local, visitante), 2026-12-09
    offsides: tuple[int, int] | None = None   # fueras de juego (local, visitante), 2026-12-09
    shots: tuple[int, int] | None = None      # remates totales (local, visitante), 2026-12-09
    fouls: tuple[int, int] | None = None      # faltas cometidas (local, visitante), 2026-12-09

    def half_facts(self) -> "half_stats_markets.HalfFacts":
        cards = None
        if self.yellows is not None:
            reds = self.reds or (0, 0)
            cards = (half_stats_markets.card_range(self.yellows[0], reds[0]),
                     half_stats_markets.card_range(self.yellows[1], reds[1]))
        half_cards = {n: (half_stats_markets.card_range(yl, rl), half_stats_markets.card_range(ya, ra))
                      for n, (yl, rl, ya, ra) in (self.half_cards or {}).items()}
        return half_stats_markets.HalfFacts(status=self.status, corners=self.corners,
                                            half_corners=dict(self.half_corners or {}), cards=cards,
                                            half_cards=half_cards)


def _line(whole: str, half: str) -> float:
    return int(whole) + (0.5 if half == "5" else 0.0)


def _ou(total: float, direction: str, line: float) -> bool | str:
    if total == line:
        return PUSH
    return (total > line) if direction == "over" else (total < line)


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _side_from_literal(literal: Any, names: dict[str, str]) -> str | None:
    lit = _norm(literal)
    if lit in _DRAW_LITERALS:
        return "draw"
    for side in ("home", "away"):
        if names.get(side) and _norm(names[side]) == lit:
            return side
    return None


def _card_range(f: MatchFacts) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """((local_min, local_max), (visit_min, visit_max)) de tarjetas Bwin (amarilla 1, roja 2)."""
    if f.yellows is None:
        return None
    reds = f.reds or (0, 0)
    out = []
    for y, r in zip(f.yellows, reds):
        high = y + 2 * r
        out.append((high - min(r, y), high))
    return out[0], out[1]


def _decide_on_range(fn, lo_home: int, hi_home: int, lo_away: int, hi_away: int) -> bool | str:
    """Aplica `fn(home, away)` a todos los valores posibles del intervalo (no solo a las esquinas:
    "empate en tarjetas" no es monótono); solo devuelve si todos coinciden."""
    results = {fn(h, a) for h in range(lo_home, hi_home + 1) for a in range(lo_away, hi_away + 1)}
    return results.pop() if len(results) == 1 else NOT_SUPPORTED


def _count_market(family: str, key: str, header: Any, literal: Any, home: tuple[int, int],
                  away: tuple[int, int], names: dict[str, str]) -> bool | str:
    """Córners o tarjetas FT con totales por equipo como intervalos (min, max)."""
    if family in ("CORNERS_TOTAL", "CORNERS_TEAM", "CARDS_TOTAL", "CARDS_FT_HOME", "CARDS_FT_AWAY"):
        m = _COUNT_OU_RE.match(key)
        if not m:
            return NOT_SUPPORTED
        side, direction, whole, half, _ = m.groups()
        if family in ("CARDS_FT_HOME", "CARDS_FT_AWAY"):
            expected = "home" if family == "CARDS_FT_HOME" else "away"
            if side not in (None, expected):
                return NOT_SUPPORTED
            side = expected
        if family in ("CORNERS_TEAM",) and side is None:
            return NOT_SUPPORTED
        if family in ("CORNERS_TOTAL", "CARDS_TOTAL") and side is not None:
            return NOT_SUPPORTED
        line = _line(whole, half)

        def total(h: int, a: int) -> int:
            return h if side == "home" else a if side == "away" else h + a

        return _decide_on_range(lambda h, a: _ou(total(h, a), direction, line), *home, *away)

    if family in ("CORNERS_BOTH_TEAMS", "CARDS_BOTH_TEAMS"):
        m = _BOTH_RE.match(str(literal or ""))
        if not m:
            return NOT_SUPPORTED
        n, answer = int(m.group(1)), m.group(2).lower().startswith("s")
        return _decide_on_range(lambda h, a: (h >= n and a >= n) == answer, *home, *away)

    if family in ("CORNERS_MOST", "CARDS_MOST"):
        side = _side_from_literal(literal, names)
        if side is None:
            return NOT_SUPPORTED

        def most(h: int, a: int) -> bool:
            return h > a if side == "home" else a > h if side == "away" else h == a

        return _decide_on_range(most, *home, *away)
    return NOT_SUPPORTED


def settle_stats_selection(market_family: str | None, canonical_key: str | None, *,
                           facts: MatchFacts, header: Any = None, literal: Any = None) -> bool | str:
    """Liquida córners FT, tarjetas FT y goles por mitades. NOT_SUPPORTED si falta el dato o la
    clave no se reconoce exactamente (nunca se arriesga un veredicto)."""
    fam = str(market_family or "").upper()
    key = str(canonical_key or "")
    if fam not in SUPPORTED_FAMILIES:
        return NOT_SUPPORTED

    if fam in HALF_FAMILIES:
        base_family, half = HALF_FAMILIES[fam]
        if f"{half}_" != key[:3] or facts.ht is None:
            return NOT_SUPPORTED
        hth, hta = facts.ht
        hg, ag = (hth, hta) if half == "h1" else (facts.hg - hth, facts.ag - hta)
        if hg < 0 or ag < 0:
            return NOT_SUPPORTED
        return settle_goal_grid_selection(base_family, key[3:], hg=hg, ag=ag)

    # Córners y tarjetas: solo 90' + descuento.
    if facts.status != "FT":
        return NOT_SUPPORTED
    if fam in CORNER_FAMILIES:
        if facts.corners is None:
            return NOT_SUPPORTED
        h, a = facts.corners
        return _count_market(fam, key, header, literal, (h, h), (a, a), facts.team_names)
    rng = _card_range(facts)
    if rng is None:
        return NOT_SUPPORTED
    return _count_market(fam, key, header, literal, rng[0], rng[1], facts.team_names)


def settle_any(market_family: str | None, canonical_key: str | None, *, hg: int, ag: int,
               facts: MatchFacts | None = None, header: Any = None, literal: Any = None) -> bool | str:
    """Goles FT con la grilla de siempre; derivados de goles (gd_*) con final y descanso; si no,
    córners/tarjetas/mitades con `facts`."""
    if goal_derived.family_of(canonical_key) is not None:
        if goal_derived.family_of(canonical_key) != str(market_family or "").upper():
            return NOT_SUPPORTED
        ht = facts.ht if facts is not None and facts.hg == hg and facts.ag == ag else None
        return goal_derived.outcome(str(canonical_key), hg, ag, *(ht or (None, None)))
    if half_stats_markets.family_of(canonical_key) is not None:
        if (half_stats_markets.family_of(canonical_key) != str(market_family or "").upper() or facts is None
                or (facts.hg, facts.ag) != (hg, ag)):
            return NOT_SUPPORTED
        return half_stats_markets.outcome(str(canonical_key), facts.half_facts())
    if minute_derived.family_of(canonical_key) is not None:
        if (minute_derived.family_of(canonical_key) != str(market_family or "").upper() or facts is None
                or (facts.hg, facts.ag) != (hg, ag)):
            return NOT_SUPPORTED
        return minute_derived.outcome(str(canonical_key), facts.goals, hg, ag, status=facts.status)
    if half_goal_markets.first_to_score_period(canonical_key) is not None:
        if (half_goal_markets.family_of(canonical_key) != str(market_family or "").upper() or facts is None
                or (facts.hg, facts.ag) != (hg, ag) or facts.status != "FT"):
            return NOT_SUPPORTED
        return half_goal_markets.settle_first_to_score(str(canonical_key), facts.goals)
    if half_goal_markets.parse_lead_key(canonical_key) is not None:
        if (str(market_family or "").upper() != "LEADS_AT_ANY_TIME" or facts is None
                or (facts.hg, facts.ag) != (hg, ag) or facts.status != "FT"):
            return NOT_SUPPORTED
        return half_goal_markets.settle_lead(str(canonical_key), facts.goals)
    if str(market_family or "").upper() == "SAVES_TEAM":
        m_sv = re.fullmatch(r"(home|away)_saves_(\d+)_plus", str(canonical_key or ""))
        # Las estadísticas de equipo de API-Football incluyen la prórroga: solo partidos terminados en 90'.
        if not m_sv or facts is None or (facts.hg, facts.ag) != (hg, ag) or facts.saves is None or facts.status != "FT":
            return NOT_SUPPORTED
        return facts.saves[0 if m_sv.group(1) == "home" else 1] >= int(m_sv.group(2))
    # Fueras de juego del partido / equipo (Yo Sports, 2026-12-09): 90' (las estadísticas incluyen la prórroga).
    if str(market_family or "").upper() == "OFFSIDES_COLLECTIVE":
        m_off = re.fullmatch(r"(?:(home|away)_)?(over|under)_(\d+)_5_offsides", str(canonical_key or ""))
        if (not m_off or facts is None or (facts.hg, facts.ag) != (hg, ag) or facts.offsides is None
                or facts.status != "FT"):
            return NOT_SUPPORTED
        side, direction, whole = m_off.groups()
        h, a = facts.offsides
        n = h if side == "home" else a if side == "away" else h + a
        return n > int(whole) if direction == "over" else n <= int(whole)
    # Remates, tiros a puerta y faltas de partido / equipo (2026-12-09): 90' (las estadísticas de
    # API-Football incluyen la prórroga, así que solo partidos terminados en FT).
    if str(market_family or "").upper() in _COUNT_FIELDS:
        m_cnt = _TEAM_COUNT_RE.fullmatch(str(canonical_key or ""))
        values = getattr(facts, _COUNT_FIELDS[str(market_family).upper()], None) if facts is not None else None
        if (not m_cnt or facts is None or (facts.hg, facts.ag) != (hg, ag) or values is None
                or facts.status != "FT" or m_cnt.group(5) != _COUNT_FIELDS[str(market_family).upper()]):
            return NOT_SUPPORTED
        side, direction, whole, half = m_cnt.groups()[:4]
        h, a = values
        n = h if side == "home" else a if side == "away" else h + a
        return _ou(n, direction, _line(whole, half))
    # Yo Sports (2026-12-09): paradas de los dos porteros y "Equipo con más tiros a puerta" (90').
    if str(market_family or "").upper() in ("SAVES_TOTAL", "ON_TARGET_MOST"):
        if facts is None or (facts.hg, facts.ag) != (hg, ag) or facts.status != "FT":
            return NOT_SUPPORTED
        m_tot = re.fullmatch(r"match_saves_(\d+)_plus", str(canonical_key or ""))
        if m_tot:
            return NOT_SUPPORTED if facts.saves is None else sum(facts.saves) >= int(m_tot.group(1))
        m_ot = re.fullmatch(r"ot_most_([hda])", str(canonical_key or ""))
        if m_ot and facts.on_target is not None:
            h, a = facts.on_target
            return ("h" if h > a else "a" if a > h else "d") == m_ot.group(1)
        return NOT_SUPPORTED
    if str(market_family or "").upper() == "EUROPEAN_HANDICAP_1X2_H1":
        if facts is None or (facts.hg, facts.ag) != (hg, ag) or not facts.ht or None in facts.ht:
            return NOT_SUPPORTED
        return settle_european_handicap(str(canonical_key or ""), int(facts.ht[0]), int(facts.ht[1]), prefix="h1_")
    if str(market_family or "").upper() in player_settlement.FAMILIES:
        if facts is None or (facts.hg, facts.ag) != (hg, ag):  # eventos > 90' ya excluidos (prórroga)
            return NOT_SUPPORTED
        return player_settlement.settle(market_family, canonical_key, literal, facts.players, header=header)
    outcome = settle_goal_grid_selection(market_family, canonical_key, hg=hg, ag=ag)
    if outcome != NOT_SUPPORTED or facts is None:
        return outcome
    return settle_stats_selection(market_family, canonical_key, facts=facts, header=header, literal=literal)
