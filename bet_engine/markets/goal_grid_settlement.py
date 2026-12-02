"""Liquidación de selecciones derivadas de la grilla de goles contra el marcador final real
(hallazgo 5, auditoría hour_batches 2026-12-02).

Reutiliza la MISMA lógica de predicado que `bwin_evaluator.py` usa para calcular `p_model`
(home_goals=i, away_goals=j), evaluada aquí contra el marcador final verdadero en vez de
sumada sobre la grilla de probabilidad. Alcance deliberadamente acotado a las familias que
de verdad llegan a `boleta_ejecucion.json` según la auditoría (GOALS_FT/GOALS_TEAM,
MATCH_RESULT_1X2, DOUBLE_CHANCE, BTTS, DRAW_NO_BET, MULTIGOAL_TEAM, RESULT_AND_GOALS).

NO cubre EUROPEAN_HANDICAP_1X2 ni HANDICAP_1_2 todavía: liquidarlos mal por un error de
signo en la línea es peor que no liquidarlos; se devuelve NOT_SUPPORTED explícito en vez
de arriesgar un resultado incorrecto. Tampoco cubre córners/tarjetas/tiros/faltas ni props
de jugador: necesitan estadísticas completas del partido, no solo el marcador (fixtures?id=
de API-Football solo trae el marcador), eso es trabajo aparte.
"""

from __future__ import annotations

import re
from typing import Any

PUSH = "PUSH"
NOT_SUPPORTED = "NOT_SUPPORTED"

SUPPORTED_FAMILIES = frozenset({
    "GOALS_FT", "GOALS_TEAM", "MATCH_RESULT_1X2", "DOUBLE_CHANCE", "BTTS", "DNB",
    "MULTIGOAL_TEAM", "RESULT_AND_GOALS",
})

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
    fam = str(market_family or "").upper()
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

    if fam == "DNB":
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


def settle_selection_record(selection: dict[str, Any], *, hg: int, ag: int) -> dict[str, Any]:
    """Liquida una entrada de `comparisons`/`execution_ticket.allocations` (debe traer
    `market_family` y `canonical_key`) y devuelve un registro trazable para el ledger."""
    outcome = settle_goal_grid_selection(
        selection.get("market_family"), selection.get("canonical_key"), hg=hg, ag=ag
    )
    return {
        "selection_id": selection.get("selection_id"),
        "market_family": selection.get("market_family"),
        "canonical_key": selection.get("canonical_key"),
        "market_header_literal": selection.get("market_header_literal"),
        "selection_literal": selection.get("selection_literal"),
        "odd": selection.get("odd"),
        "outcome": outcome,
        "status": "SETTLED" if outcome in (True, False, PUSH) else NOT_SUPPORTED,
    }
