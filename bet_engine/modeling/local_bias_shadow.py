"""Corrección de sesgo local en SOMBRA (no influye en decisiones ni en p_model).

Diagnóstico `audit/diagnostico_sesgo_local/diagnostico.json`: fh=1.0978 (≈3.7 errores estándar)
y fa=0.9853 (≈0.6 e.e., ruido). Se encoge el factor local a mitad de camino hacia 1.0 porque
fue ajustado y evaluado en el mismo corpus y la ventaja de local varía por liga, y el visitante
queda en 1.0. Su uso previsto: calcular probabilidades corregidas, guardarlas junto al modelo
oficial y decidir con datos prospectivos del ledger si se promueve a producción.
"""

from __future__ import annotations

from .distributions import dixon_coles_joint_grid

HOME_FACTOR_SHRUNK: float = 1.049
AWAY_FACTOR: float = 1.0
RHO: float = -0.04
MAX_GOALS: int = 12


def shadow_goal_probs(lambda_home: float, lambda_away: float) -> dict[str, float]:
    """Probabilidades 1X2 y over 2.5 con las lambdas corregidas (solo informativas)."""
    grid = dixon_coles_joint_grid(
        lambda_home * HOME_FACTOR_SHRUNK, lambda_away * AWAY_FACTOR, rho=RHO, max_goals=MAX_GOALS
    )
    home = draw = away = over = 0.0
    for i, row in enumerate(grid):
        for j, p in enumerate(row):
            if i > j:
                home += p
            elif i == j:
                draw += p
            else:
                away += p
            if i + j >= 3:
                over += p
    return {"p_home": home, "p_draw": draw, "p_away": away, "p_over_2_5": over}


def shadow_prob_for_key(lambda_home: float | None, lambda_away: float | None, canonical_key: str | None) -> float | None:
    """Probabilidad en sombra de una selección por su `canonical_key`. Solo cubre las claves
    del diagnóstico (over/under 2.5 y 1X2); cualquier otra devuelve None."""
    if lambda_home is None or lambda_away is None:
        return None
    probs = shadow_goal_probs(float(lambda_home), float(lambda_away))
    return {
        "over_2_5_goals": probs["p_over_2_5"],
        "under_2_5_goals": 1.0 - probs["p_over_2_5"],
        "home_win": probs["p_home"],
        "draw": probs["p_draw"],
        "away_win": probs["p_away"],
    }.get(str(canonical_key or ""))
