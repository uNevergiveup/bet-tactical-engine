"""Liquidación de selecciones derivadas de la grilla de goles contra el marcador final real
(hallazgo 5, auditoría hour_batches 2026-12-02).

Reutiliza la MISMA lógica de predicado que `bwin_evaluator.py` usa para calcular `p_model`
(home_goals=i, away_goals=j), evaluada aquí contra el marcador final verdadero en vez de
sumada sobre la grilla de probabilidad. Alcance deliberadamente acotado a las familias que
de verdad llegan a `boleta_ejecucion.json` según la auditoría (GOALS_FT/GOALS_TEAM,
MATCH_RESULT_1X2, DOUBLE_CHANCE, BTTS, DRAW_NO_BET, MULTIGOAL_TEAM, RESULT_AND_GOALS).

EUROPEAN_HANDICAP_1X2 y HANDICAP_1_2 (semilíneas) se liquidan desde 2026-12-08 con el MISMO
predicado que `bwin_evaluator.py` (`eh_mN` = local -N, `eh_pN` = local +N; local gana si
hg + offset > ag, empate de hándicap si ==, visitante si <), probado en
`test/test_european_handicap.py`. Una clave que no encaja exactamente sigue en NOT_SUPPORTED. Córners y tarjetas FT y los mercados de mitades se
liquidan aparte con estadísticas del partido en `stats_settlement.py` (P7, 2026-12-06);
tiros, faltas y props de jugador siguen sin liquidarse.

Corrección de revisión (ronda posterior): `settle_selection_record` cruza cada selección con
su entrada de `execution_ticket.allocations` (mismo `selection_id`) para usar la cuota de
CIERRE ya refrescada -- nunca la cuota inicial de `comparisons`, que puede llevar horas de
antigüedad -- y para registrar la decisión real (`decision`, `stake_pct_bank`, `p_model`,
`ev_model`, `fair_odd`), no solo si la selección ganó o perdió.
"""

from __future__ import annotations

import re
from typing import Any

from .calibration_accreditation import canonical_family

PUSH = "PUSH"
NOT_SUPPORTED = "NOT_SUPPORTED"

# Nombres canónicos (post canonical_family). bwin_catalog.py emite "1X2"/"DNB" en crudo;
# canonical_family (la MISMA normalización de calibration_accreditation.py, no una propia)
# los traduce a "MATCH_RESULT_1X2"/"DRAW_NO_BET" antes de comparar (corrección de revisión:
# "1X2" real nunca coincidía con "MATCH_RESULT_1X2" y siempre salía NOT_SUPPORTED).
SUPPORTED_FAMILIES = frozenset({
    "GOALS_FT", "GOALS_TEAM", "MATCH_RESULT_1X2", "DOUBLE_CHANCE", "BTTS", "DRAW_NO_BET",
    "MULTIGOAL_TEAM", "RESULT_AND_GOALS", "EUROPEAN_HANDICAP_1X2", "HANDICAP_1_2",
})

_EH_RE = re.compile(r"^eh_([mp])([123])_(home|draw|away)$")
_AH_HALF_RE = re.compile(r"^ah_(home|away)_([mp])(\d)_5$")


def settle_european_handicap(key: str, hg: int, ag: int, *, prefix: str = "") -> bool | str:
    """Hándicap europeo 1X2 (`eh_m1_home`, `h1_eh_p2_draw`…) contra el marcador del periodo."""
    m = _EH_RE.match(key[len(prefix):]) if key.startswith(prefix) else None
    if not m:
        return NOT_SUPPORTED
    sign, n, side = m.groups()
    diff = hg + (int(n) if sign == "p" else -int(n)) - ag
    return diff > 0 if side == "home" else (diff == 0 if side == "draw" else diff < 0)

_GOALS_OU_RE = re.compile(r"^(?:(home|away)_)?(over|under)_(\d+)_(\d+)_goals$")
_MULTIGOAL_RANGE_RE = re.compile(r"^(home|away)_multigoal_(\d+)_(\d+)$")
_MULTIGOAL_OPEN_RE = re.compile(r"^(home|away)_multigoal_(\d+)_plus$")
_RESULT_AND_GOALS_RE = re.compile(
    r"^result_and_goals_(home_win|draw|away_win)_(over|under)_(\d+)_(\d+)$"
)


def _line_from_parts(whole: str, half: str) -> float:
    return int(whole) + (0.5 if half == "5" else 0.0)


def settle_goal_grid_selection(
    market_family: str | None,
    canonical_key: str | None,
    *,
    hg: int,
    ag: int,
) -> bool | str:
    """Liquida una selección contra el marcador final real `(hg, ag)`.

    Devuelve `True` (ganó), `False` (perdió), `PUSH` (devolución, ej. DNB con empate) o
    `NOT_SUPPORTED` (familia o canonical_key no cubiertos todavía: nunca se arriesga un
    veredicto a partir de una clave que no se reconoce exactamente).
    """
    fam = canonical_family(market_family)
    ck = str(canonical_key or "")
    if fam not in SUPPORTED_FAMILIES or not ck:
        return NOT_SUPPORTED

    if fam in ("GOALS_FT", "GOALS_TEAM"):
        m = _GOALS_OU_RE.match(ck)
        if not m:
            return NOT_SUPPORTED
        side, direction, whole, half = m.groups()
        line = _line_from_parts(whole, half)
        total = hg if side == "home" else ag if side == "away" else hg + ag
        return (total > line) if direction == "over" else (total < line)

    if fam == "MATCH_RESULT_1X2":
        if ck == "home_win":
            return hg > ag
        if ck == "draw":
            return hg == ag
        if ck == "away_win":
            return hg < ag
        return NOT_SUPPORTED

    if fam == "DOUBLE_CHANCE":
        if ck == "double_chance_1x":
            return hg >= ag
        if ck == "double_chance_x2":
            return hg <= ag
        if ck == "double_chance_12":
            return hg != ag
        return NOT_SUPPORTED

    if fam == "BTTS":
        both_scored = hg > 0 and ag > 0
        if ck == "btts_yes":
            return both_scored
        if ck == "btts_no":
            return not both_scored
        return NOT_SUPPORTED

    if fam == "DRAW_NO_BET":
        if ck not in ("dnb_home", "dnb_away"):
            return NOT_SUPPORTED
        if hg == ag:
            return PUSH
        return (hg > ag) if ck == "dnb_home" else (hg < ag)

    if fam == "MULTIGOAL_TEAM":
        m_range = _MULTIGOAL_RANGE_RE.match(ck)
        if m_range:
            side, lo, hi = m_range.groups()
            total = hg if side == "home" else ag
            return int(lo) <= total <= int(hi)
        m_open = _MULTIGOAL_OPEN_RE.match(ck)
        if m_open:
            side, lo = m_open.groups()
            total = hg if side == "home" else ag
            return total >= int(lo)
        return NOT_SUPPORTED

    if fam == "EUROPEAN_HANDICAP_1X2":
        return settle_european_handicap(ck, hg, ag)

    if fam == "HANDICAP_1_2":
        m = _AH_HALF_RE.match(ck)
        if not m:
            return NOT_SUPPORTED
        side, sign, whole = m.groups()
        line = (int(whole) + 0.5) * (-1.0 if sign == "m" else 1.0)
        return (hg + line > ag) if side == "home" else (ag + line > hg)

    if fam == "RESULT_AND_GOALS":
        m = _RESULT_AND_GOALS_RE.match(ck)
        if not m:
            return NOT_SUPPORTED
        result, direction, whole, half = m.groups()
        line = _line_from_parts(whole, half)
        result_ok = (hg > ag) if result == "home_win" else (hg == ag) if result == "draw" else (hg < ag)
        if not result_ok:
            return False
        total = hg + ag
        return (total > line) if direction == "over" else (total < line)

    return NOT_SUPPORTED


def settle_selection_record(
    selection: dict[str, Any], *, hg: int, ag: int, allocation: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Liquida una entrada de `comparisons` (debe traer `market_family` y `canonical_key`)
    y devuelve un registro trazable para el ledger.

    `allocation` es la entrada correspondiente de `execution_ticket.allocations` (mismo
    `selection_id`), si se encontró: trae la cuota de CIERRE (`odd`, ya refrescada, nunca la
    cuota inicial de `comparisons`) y la decisión real tomada (`decision`, `stake_pct_bank`,
    `p_model`, `ev_model`, `fair_odd`). Sin `allocation`, se usa la cuota inicial como
    respaldo y `execution` queda en `None` (no se finge una decisión que no se cruzó).
    """
    outcome = settle_goal_grid_selection(
        selection.get("market_family"), selection.get("canonical_key"), hg=hg, ag=ag
    )
    alloc = allocation or {}
    closing_odd = alloc.get("odd") if allocation is not None else selection.get("odd")
    return {
        "selection_id": selection.get("selection_id"),
        "market_family": selection.get("market_family"),
        "canonical_key": selection.get("canonical_key"),
        "market_header_literal": selection.get("market_header_literal"),
        "selection_literal": selection.get("selection_literal"),
        "odd": closing_odd,
        "outcome": outcome,
        "status": "SETTLED" if outcome in (True, False, PUSH) else NOT_SUPPORTED,
        "execution": (
            {
                "decision": alloc.get("decision"),
                "bet_authorized": alloc.get("decision") == "BET",
                "stake_pct_bank": alloc.get("stake_pct_bank"),
                "stake_amount": alloc.get("stake_amount"),
                "p_model": alloc.get("p_model"),
                "ev_model": alloc.get("ev_model"),
                "fair_odd": alloc.get("fair_odd"),
            }
            if allocation is not None
            else None
        ),
    }
