"""Perfil de rol del jugador para props sin XI oficial (Paso 4B de docs/PLAN_FLUJO_ANTICIPADO.md).

Sobre los últimos `n` partidos de `player_evidence.sample` (sin llamadas nuevas) mide titularidad,
minutos y estabilidad de posición, y clasifica al jugador en ESTABLE / ROTA / INESTABLE /
NO_DISPONIBLE / DESCONOCIDO.

Límite conocido (Paso 0(g)): la muestra solo trae partidos en los que el jugador JUGÓ; no hay
denominador de partidos del equipo, así que `starts_rate` es titularidades / apariciones y
`p_start_est` sobrestima la titularidad de quien a veces no sale del banquillo.

Regla de anulación confirmada por el usuario (2026-12-04) y ya recogida en la política local
(`PLAYER_OPTA_PROPS_SETTLEMENT_POLICY`): `ANULA_SI_NO_TITULAR`. Si no arranca de titular se anula
aunque entre después; si arranca y sale pronto, la apuesta corre. Por eso `p_model_cond` (la
probabilidad del motor condicionada a que juegue) NUNCA se multiplica por `p_start_est`: este solo
informa de `p_void_est = 1 − p_start_est` (probabilidad de anulación y capital inmovilizado).
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

from bet_engine.markets.bwin_catalog import PLAYER_OPTA_PROPS_SETTLEMENT_POLICY

# PROVISIONAL: cortes del perfil de rol.
ROLE_SAMPLE_N = 8
MIN_SAMPLE_N = 5
STABLE_MIN_STARTS_RATE = 0.75
STABLE_MIN_POSITION_CONSISTENCY = 0.80
STABLE_MIN_AVG_MINUTES = 60.0
UNSTABLE_MAX_STARTS_RATE = 0.40
UNSTABLE_MAX_POSITION_CONSISTENCY = 0.50
STARTER_ROLE = "STARTER"

USER_VOID_RULE = "ANULA_SI_NO_TITULAR"
STARTER_VOID_RULE_REPO = "VOID_IF_PLAYER_NOT_IN_STARTING_XI_ACTIVE_IF_STARTER_EVEN_IF_SUBSTITUTED"
REPO_VOID_RULE = PLAYER_OPTA_PROPS_SETTLEMENT_POLICY["participation_void_rule"]
REPO_VOID_RULE_SOURCE = PLAYER_OPTA_PROPS_SETTLEMENT_POLICY.get("participation_void_rule_source")


def player_role_profile(history: Iterable[dict[str, Any]] | None, *, n: int = ROLE_SAMPLE_N,
                        injured: bool = False, suspended: bool = False) -> dict[str, Any]:
    """Perfil puro y determinista sobre los últimos `n` partidos (por `kickoff_utc`)."""
    games = sorted(history or [], key=lambda g: str(g.get("kickoff_utc") or ""), reverse=True)[:n]
    sample_n = len(games)
    starts = sum(1 for g in games if str(g.get("role") or "").upper() == STARTER_ROLE)
    positions = [str(g.get("position") or "").strip().upper()[:1] for g in games if g.get("position")]
    main_position, modal = (Counter(positions).most_common(1)[0] if positions else (None, 0))
    minutes = [float(g.get("minutes") or 0) for g in games]
    profile = {
        "sample_n": sample_n,
        "starts_rate": round(starts / sample_n, 3) if sample_n else None,
        "avg_minutes": round(sum(minutes) / sample_n, 1) if sample_n else None,
        "main_position": main_position,
        "position_consistency": round(modal / len(positions), 3) if positions else None,
    }
    profile["p_start_est"] = profile["starts_rate"]
    profile["level"], profile["reasons"] = _level(profile, injured=injured, suspended=suspended)
    return profile


def _level(p: dict[str, Any], *, injured: bool, suspended: bool) -> tuple[str, list[str]]:
    if injured or suspended:
        return "NO_DISPONIBLE", ["LESIONADO" if injured else "SANCIONADO"]
    if p["sample_n"] < MIN_SAMPLE_N:
        return "DESCONOCIDO", [f"MUESTRA_CORTA({p['sample_n']}<{MIN_SAMPLE_N})"]
    starts, pos, mins = p["starts_rate"], p["position_consistency"] or 0.0, p["avg_minutes"]
    if starts < UNSTABLE_MAX_STARTS_RATE or pos < UNSTABLE_MAX_POSITION_CONSISTENCY:
        return "INESTABLE", [f"TITULARIDAD={starts:.2f}", f"POSICION_MODAL={pos:.2f}"]
    if starts >= STABLE_MIN_STARTS_RATE and pos >= STABLE_MIN_POSITION_CONSISTENCY and mins >= STABLE_MIN_AVG_MINUTES:
        return "ESTABLE", []
    reasons = []
    if starts < STABLE_MIN_STARTS_RATE:
        reasons.append(f"TITULARIDAD_VARIABLE({starts:.2f})")
    if pos < STABLE_MIN_POSITION_CONSISTENCY:
        reasons.append(f"CAMBIA_DE_POSICION({pos:.2f})")
    if mins < STABLE_MIN_AVG_MINUTES:
        reasons.append(f"MINUTOS_BAJOS({mins:g})")
    return "ROTA", reasons


def void_rule_check(market_family: str | None, rule_text: str | None = None) -> dict[str, Any]:
    """Regla del usuario frente a la política local del repo y al texto del mercado, si existe."""
    repo_applies = str(market_family or "").upper() in PLAYER_OPTA_PROPS_SETTLEMENT_POLICY["applies_to_families"]
    discrepancy = repo_applies and REPO_VOID_RULE != STARTER_VOID_RULE_REPO
    return {
        "void_rule": USER_VOID_RULE,
        "void_rule_text": rule_text,
        "void_rule_repo": REPO_VOID_RULE if repo_applies else None,
        "void_rule_source": REPO_VOID_RULE_SOURCE if repo_applies else None,
        "void_rule_discrepancy": discrepancy,
        # Verificada si hay texto del mercado o si la familia está cubierta por la política confirmada.
        "void_rule_verified": bool(rule_text) or (repo_applies and not discrepancy),
    }


def prop_role_entry(option: dict[str, Any], *, injured: bool = False, suspended: bool = False) -> dict[str, Any]:
    """Fila de prop para `prefinalistas_provisionales.json`; stake siempre 0 (exploratorio)."""
    qp = option.get("quant_policy") or {}
    evidence = option.get("player_evidence") or {}
    profile = player_role_profile(evidence.get("sample"), injured=injured, suspended=suspended)
    p_start = profile["p_start_est"]
    return {
        "fixture_id": option.get("fixture_id"),
        "selection_id": option.get("selection_id"),
        "player": option.get("target_entity"),
        "player_id": evidence.get("player_id"),
        "market_family": option.get("market_family"),
        "market_header_literal": option.get("market_header_literal"),
        "selection_literal": option.get("selection_literal"),
        "odd": option.get("odd"),
        "role_profile": profile,
        "p_model_cond": qp.get("p_model"),
        "p_start_est": p_start,
        "p_void_est": round(1.0 - p_start, 3) if p_start is not None else None,
        "ev_model_cond": qp.get("ev_model"),
        "expected_starter_minutes": qp.get("expected_starter_minutes"),
        "engine_status": qp.get("status"),
        "blocking_reasons": list(qp.get("blocking_reasons") or []),
        "rival_adjustment": None,
        "flags": ["PROP_SIN_AJUSTE_RIVAL"],
        "stake_pct": 0.0,
        **void_rule_check(option.get("market_family")),
    }
