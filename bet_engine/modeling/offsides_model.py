"""Fueras de juego de equipo y partido (Yo Sports, decisión del usuario, 2026-12-09).

Mismo estimador por equipo que las tarjetas (`card_model.py`): tasa propia y concedida del rival por
sede, encogida hacia un prior, binomial negativa y convolución. Va en un módulo aparte para no tocar
`distributions.py`, cuyo hash fija las calibraciones (añadirle una familia invalidaba GOALS_FT).

Prior provisional (~1,8 por equipo y partido), sin calibración fuera de muestra: el número es
orientativo y la liquidación (Opta) no está reconciliada con API-Football, así que no da stake.
"""

from __future__ import annotations

import math
from bet_engine.context.observation_store import MatchObservationBundle
from bet_engine.modeling.card_model import _target_stratum
from bet_engine.modeling.distributions import (
    FamilyDistributionEstimate,
    _estimate_team_rate_detailed,
    _gamma_rate_bounds,
    build_count_pmf,
    convolve_pmfs,
    count_level_factors,
)

FAMILY = "OFFSIDES"
METRIC = "offsides"
OFFSIDES_PRIORS = (1.80, 1.75)


def build_offsides_family(bundle: MatchObservationBundle, *, history_limit: int = 20) -> FamilyDistributionEstimate | None:
    """Distribución de fueras de juego (local, visitante y total) o None si ningún equipo tiene muestra."""
    home = tuple(bundle.home_matches)
    away = tuple(bundle.away_matches)
    stratum = _target_stratum(bundle)
    h_prior, a_prior = OFFSIDES_PRIORS
    common = dict(metric=METRIC, target_league_id=bundle.league_id, target_season=bundle.season,
                  target_stratum=stratum, history_limit=history_limit)
    est_h = _estimate_team_rate_detailed(home, away, own_venue="HOME", opp_venue="AWAY", prior_mean=h_prior, **common)
    est_a = _estimate_team_rate_detailed(away, home, own_venue="AWAY", opp_venue="HOME", prior_mean=a_prior, **common)
    nh, na = est_h["n_own"], est_a["n_own"]
    if nh == 0 and na == 0:
        return None
    lh, la = est_h["lambda"], est_a["lambda"]
    vh, va = est_h["variance"], est_a["variance"]
    # Nivel por sede y liga (distributions.COUNT_LEVEL_PATH, 2026-12-07); varianza reescalada (φ igual).
    fh, fa = count_level_factors(METRIC, bundle.league_id)
    if (fh, fa) != (1.0, 1.0):
        lh, la = lh * fh, la * fa
        vh = vh * fh if vh is not None else None
        va = va * fa if va is not None else None
    n_eff_h, n_eff_a = est_h["n_eff"], est_a["n_eff"]
    wh, wa = est_h["warnings"], est_a["warnings"]
    eff_n = min(n_eff_h, n_eff_a) if min(nh, na) > 0 else float(min(nh, na))
    n_post_h = max(1.0, (n_eff_h + 8.0) * (0.85 if "COMPETITION_MIX_FALLBACK" in wh else 1.0))
    n_post_a = max(1.0, (n_eff_a + 8.0) * (0.85 if "COMPETITION_MIX_FALLBACK" in wa else 1.0))
    lh_low, lh_high = _gamma_rate_bounds(lh, n_post_h, est_h["phi"])
    la_low, la_high = _gamma_rate_bounds(la, n_post_a, est_a["phi"])
    pmf_h, m_h, disp_h = build_count_pmf(lh, vh, nh, max_k=30)
    pmf_a, m_a, disp_a = build_count_pmf(la, va, na, max_k=30)
    pmf_tot = convolve_pmfs(pmf_h, pmf_a)
    return FamilyDistributionEstimate(
        family=FAMILY,
        model_type="NEGATIVE_BINOMIAL_CONVOLUTION" if "NEGATIVE_BINOMIAL" in (m_h, m_a) else "POISSON_CONVOLUTION",
        lambda_home=round(sum(i * p for i, p in enumerate(pmf_h)), 4),
        lambda_away=round(sum(j * p for j, p in enumerate(pmf_a)), 4),
        lambda_total=round(sum(k * p for k, p in enumerate(pmf_tot)), 4),
        home_sample_n=nh,
        away_sample_n=na,
        dispersion_home=disp_h,
        dispersion_away=disp_a,
        pmf_home=tuple(pmf_h),
        pmf_away=tuple(pmf_a),
        pmf_total=tuple(pmf_tot),
        uncertainty_rel_width=round(1.0 / math.sqrt(max(1.0, eff_n + 2.0)), 4),
        warnings=tuple(dict.fromkeys(wh + wa + ["OFFSIDES_PRIOR_NOT_CALIBRATED"])),
        lambda_home_low=lh_low,
        lambda_home_high=lh_high,
        lambda_away_low=la_low,
        lambda_away_high=la_high,
        dispersion_phi_home=est_h["phi"],
        dispersion_phi_away=est_a["phi"],
        unique_fixture_n=len({m.fixture_id for m in home + away}),
        shared_h2h_n=max(est_h["shared_h2h_n"], est_a["shared_h2h_n"]),
        home_n_eff=n_eff_h,
        away_n_eff=n_eff_a,
    )
