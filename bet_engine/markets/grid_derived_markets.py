"""Mercados Bwin derivables de la matriz conjunta Dixon-Coles ya calculada (auditoría
hour_batches 2026-12-02, hallazgo 8), sin estimación nueva: son sumas/particiones puras
de `P(home_goals=i, away_goals=j)` (`dixon_coles_joint_grid` /
`model.joint_grid_with_corners` en `bet_engine/modeling/distributions.py`).

Alcance de este módulo: SOLO las funciones de derivación matemática. No se conectan al
parser (`classify_market`) ni a `evaluate_collective_quant_policy`; eso es el resto del
hallazgo 8 (mapeo + disciplina de acreditación), pendiente de aprobación explícita.

Familias cubiertas aquí (derivables con confianza, sin datos adicionales):
- Multigol (rango N-M de goles, total o por equipo).
- Doble oportunidad + total de goles combinado.
- Resultado (1/X/2) + total de goles combinado.
- Rangos de goles por umbrales (equivalente a multigol con límites abiertos).
- Margen de victoria exacto o abierto (gana por exactamente N goles, o por N o más).
- Goles totales exactos (partido o por equipo).
- Gana y ambos marcan (BTTS) combinado, con resultado 1X2 o con doble oportunidad.
- Par/impar de goles totales.

Explícitamente NO cubiertas aquí (requieren datos o lógica que la matriz de goles no
tiene): Goleador (necesita XI confirmado y tasa de gol por jugador, no solo el marcador
del partido), cualquier mercado de córners/tarjetas/tiros combinado con goles (la matriz
de corners ya existe por separado en `joint_grid_with_corners`, pero combinarla con goles
exige la grilla conjunta de 4 variables, no solo goles x goles).
"""

from __future__ import annotations

Grid = list[list[float]]


def _max_idx(grid: Grid) -> int:
    return len(grid) - 1


def _clamp(i: int, max_i: int) -> int:
    return max(0, min(i, max_i))


def prob_goal_range(grid: Grid, lo: int, hi: int | None, *, scope: str = "total") -> float:
    """P(goles en [lo, hi]) para `scope` total/home/away. `hi=None` significa "o más"
    (multigol abierto, p.ej. "3+"). Suma pura sobre la grilla ya normalizada."""
    mg = _max_idx(grid)
    total = 0.0
    for i in range(mg + 1):
        for j in range(mg + 1):
            value = i + j if scope == "total" else i if scope == "home" else j
            if value < lo:
                continue
            if hi is not None and value > hi:
                continue
            total += grid[i][j]
    return round(max(0.0, min(1.0, total)), 4)


def prob_double_chance_and_goals(grid: Grid, chance: str, lo: int, hi: int | None) -> float:
    """P(doble oportunidad `chance` AND goles totales en [lo, hi]). `chance` en
    {"1X", "X2", "12"}."""
    if chance not in ("1X", "X2", "12"):
        raise ValueError(f"UNKNOWN_DOUBLE_CHANCE:{chance}")
    mg = _max_idx(grid)
    total = 0.0
    for i in range(mg + 1):
        for j in range(mg + 1):
            if chance == "1X" and i < j:
                continue
            if chance == "X2" and i > j:
                continue
            if chance == "12" and i == j:
                continue
            g = i + j
            if g < lo or (hi is not None and g > hi):
                continue
            total += grid[i][j]
    return round(max(0.0, min(1.0, total)), 4)


def prob_result_and_total(grid: Grid, result: str, lo: int, hi: int | None) -> float:
    """P(resultado 1X2 `result` AND goles totales en [lo, hi]). `result` en
    {"home_win", "draw", "away_win"}."""
    if result not in ("home_win", "draw", "away_win"):
        raise ValueError(f"UNKNOWN_RESULT:{result}")
    mg = _max_idx(grid)
    total = 0.0
    for i in range(mg + 1):
        for j in range(mg + 1):
            if result == "home_win" and i <= j:
                continue
            if result == "draw" and i != j:
                continue
            if result == "away_win" and i >= j:
                continue
            g = i + j
            if g < lo or (hi is not None and g > hi):
                continue
            total += grid[i][j]
    return round(max(0.0, min(1.0, total)), 4)


def prob_win_margin_exact(grid: Grid, side: str, margin: int) -> float:
    """P(`side` gana por exactamente `margin` goles). `side` en {"home", "away"},
    `margin` >= 1."""
    if side not in ("home", "away"):
        raise ValueError(f"UNKNOWN_SIDE:{side}")
    if margin < 1:
        raise ValueError("MARGIN_MUST_BE_POSITIVE")
    mg = _max_idx(grid)
    total = 0.0
    for i in range(mg + 1):
        for j in range(mg + 1):
            diff = (i - j) if side == "home" else (j - i)
            if diff == margin:
                total += grid[i][j]
    return round(max(0.0, min(1.0, total)), 4)


def prob_exact_total_goals(grid: Grid, n: int, *, scope: str = "total") -> float:
    """P(goles == n) para `scope` total/home/away. Equivalente a `prob_goal_range(n, n)`,
    expuesto aparte porque "Goles totales exactos" es una cabecera comercial propia en Bwin."""
    return prob_goal_range(grid, n, n, scope=scope)


def prob_win_and_btts(grid: Grid, side: str) -> float:
    """P(`side` gana AND ambos equipos marcan). `side` en {"home", "away"}."""
    if side not in ("home", "away"):
        raise ValueError(f"UNKNOWN_SIDE:{side}")
    mg = _max_idx(grid)
    total = 0.0
    for i in range(mg + 1):
        for j in range(mg + 1):
            if i == 0 or j == 0:
                continue
            if side == "home" and i <= j:
                continue
            if side == "away" and j <= i:
                continue
            total += grid[i][j]
    return round(max(0.0, min(1.0, total)), 4)


def prob_win_margin_at_least(grid: Grid, side: str, margin: int) -> float:
    """P(`side` gana por `margin` goles o más). `side` en {"home", "away"}, `margin` >= 1.
    Complementa `prob_win_margin_exact` para líneas abiertas tipo "gana por 4 o más goles"."""
    if side not in ("home", "away"):
        raise ValueError(f"UNKNOWN_SIDE:{side}")
    if margin < 1:
        raise ValueError("MARGIN_MUST_BE_POSITIVE")
    mg = _max_idx(grid)
    total = 0.0
    for i in range(mg + 1):
        for j in range(mg + 1):
            diff = (i - j) if side == "home" else (j - i)
            if diff >= margin:
                total += grid[i][j]
    return round(max(0.0, min(1.0, total)), 4)


def prob_result_and_btts(grid: Grid, result: str, btts: str) -> float:
    """P(resultado 1X2 `result` AND ambos equipos marcan `btts`). `result` en
    {"home_win", "draw", "away_win"}, `btts` en {"yes", "no"}."""
    if result not in ("home_win", "draw", "away_win"):
        raise ValueError(f"UNKNOWN_RESULT:{result}")
    if btts not in ("yes", "no"):
        raise ValueError(f"UNKNOWN_BTTS:{btts}")
    mg = _max_idx(grid)
    total = 0.0
    for i in range(mg + 1):
        for j in range(mg + 1):
            if result == "home_win" and i <= j:
                continue
            if result == "draw" and i != j:
                continue
            if result == "away_win" and i >= j:
                continue
            both_scored = i > 0 and j > 0
            if (btts == "yes") != both_scored:
                continue
            total += grid[i][j]
    return round(max(0.0, min(1.0, total)), 4)


def prob_double_chance_and_btts(grid: Grid, chance: str, btts: str) -> float:
    """P(doble oportunidad `chance` AND ambos equipos marcan `btts`). `chance` en
    {"1X", "X2", "12"}, `btts` en {"yes", "no"}."""
    if chance not in ("1X", "X2", "12"):
        raise ValueError(f"UNKNOWN_DOUBLE_CHANCE:{chance}")
    if btts not in ("yes", "no"):
        raise ValueError(f"UNKNOWN_BTTS:{btts}")
    mg = _max_idx(grid)
    total = 0.0
    for i in range(mg + 1):
        for j in range(mg + 1):
            if chance == "1X" and i < j:
                continue
            if chance == "X2" and i > j:
                continue
            if chance == "12" and i == j:
                continue
            both_scored = i > 0 and j > 0
            if (btts == "yes") != both_scored:
                continue
            total += grid[i][j]
    return round(max(0.0, min(1.0, total)), 4)


def prob_odd_even_total(grid: Grid, parity: str) -> float:
    """P(goles totales par/impar). `parity` en {"odd", "even"}."""
    if parity not in ("odd", "even"):
        raise ValueError(f"UNKNOWN_PARITY:{parity}")
    mg = _max_idx(grid)
    total = 0.0
    for i in range(mg + 1):
        for j in range(mg + 1):
            is_even = (i + j) % 2 == 0
            if (parity == "even") == is_even:
                total += grid[i][j]
    return round(max(0.0, min(1.0, total)), 4)
