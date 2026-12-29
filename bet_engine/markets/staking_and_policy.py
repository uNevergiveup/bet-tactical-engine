"""Política cuantitativa anti-fugas, devigging de mercado, estimador de props por 90',
desduplicación por correlación intra-partido y dimensionamiento de Stake (Kelly Fraccional).

Principios de diseño:
1. Sin llamadas de red ni dependencias externas (Python >= 3.10 stdlib).
2. Elimina las 3 fugas empíricas identificadas (Córners UNDER con muestra corta,
   1ª Parte sin desglose suficiente y 1X2/DNB/DC sin control de salto de liga/Elo).
3. Destraba las 2 familias con ventaja real (GOALS_FT con n>=12 y PLAYER_PROPS
   titulares confirmados con tasa por 90' regularizada).
4. Desduplica contratos correlacionados del mismo partido (ej. Equipo +1.5 goles vs
   Total +3.5 goles) permitiendo hasta 2 selecciones por partido solo en ejes
   independientes y con tope máximo de exposición por encuentro.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

DEFAULT_BANKROLL: float = 1000.0
DEFAULT_CURRENCY: str = "EUR"
DEFAULT_KELLY_FRACTION: float = 0.15
MIN_SINGLE_STAKE_PCT: float = 0.50
MAX_SINGLE_STAKE_PCT: float = 2.00
PROP_MAX_STAKE_PCT: float = 0.75
# Política provisional: sin validación prospectiva, los props de jugador no se autorizan.
PROPS_EXPLORATORY_ONLY: bool = True
MAX_MATCH_EXPOSURE_PCT: float = 3.00
MAX_PICKS_PER_MATCH: int = 2
MAX_ACCEPTABLE_OVERROUND: float = 0.105
# PROVISIONAL (auditoría hour_batches 2026-12-02, no calibrado ni validado OOS):
# divergencia absoluta máxima |p_model_raw - p_market_fair| tolerada antes de exigir
# revisión. 0.20 = 2x la tolerancia ECE (<0.10) que calibration.py exige para declarar
# un modelo de goles "baseline superior", y queda justo por encima del umbral de
# encogimiento hacia el mercado (0.18), que sigue aplicándose en la franja 0.18-0.20.
# Bloqueo duro e independiente de la cuota.
MAX_MODEL_MARKET_DIVERGENCE: float = 0.20

_OU_PAIR_RE = re.compile(
    r"^((?:h1_)?(?:(?:home|away)_)?)(over|under)_(\d+_\d+_(?:goals|corners|cards|shots|on_target|fouls))$"
)
_AH_PAIR_RE = re.compile(r"^ah_(home|away)_(m|p)(\d+_5)$")
_RAG_RE = re.compile(r"^result_and_goals_(home_win|draw|away_win)_(over|under)_(\d+_\d+)$")
_DOUBLE_CHANCE_KEYS: tuple[str, ...] = ("double_chance_1x", "double_chance_12", "double_chance_x2")
_MIN_ODD_TEXT_RE = re.compile(
    r"(?:debajo\s+de|inferior\s+a|menor\s+a|bajo\s+el\s+piso(?:\s+de)?|piso\s+de|ca[ií]da[^.;]{0,35}?(?:a|bajo)\s+)\s*(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)

_CROSS_LEAGUE_KEYWORDS = (
    "champions league",
    "europa league",
    "conference league",
    "libertadores",
    "sudamericana",
    "club world cup",
    "mundial de clubes",
    "concacaf champions",
    "afc champions",
    "caf champions",
    "super cup",
    "recopa",
    # Final a partido único entre campeones continentales (2026-12-16: PSG–Mamelodi no se reconocía como
    # cruce entre ligas y sus familias de resultado quedaban fuera del alcance sin aviso del motor).
    "intercontinental",
)

# Priors Empirical Bayes por 90 minutos según familia de prop y posición API-Football (F/M/D/G)
_PLAYER_PRIOR_PER90: dict[str, dict[str, float]] = {
    "PLAYER_SHOTS": {"F": 2.35, "M": 1.45, "D": 0.65, "G": 0.05, "DEFAULT": 1.55},
    "PLAYER_ON_TARGET": {"F": 0.88, "M": 0.48, "D": 0.20, "G": 0.02, "DEFAULT": 0.55},
    "PLAYER_FOULS_COMMITTED": {"F": 1.25, "M": 1.55, "D": 1.35, "G": 0.10, "DEFAULT": 1.40},
    "PLAYER_GOAL_OR_ASSIST": {"F": 0.46, "M": 0.27, "D": 0.13, "G": 0.01, "DEFAULT": 0.28},
    "PLAYER_ASSISTS": {"F": 0.18, "M": 0.16, "D": 0.08, "G": 0.01, "DEFAULT": 0.14},
    # 2026-12-07: goleador (goles por 90') y tarjeta (amarilla o roja por 90'), referencias de ligas top.
    "PLAYER_SCORER": {"F": 0.36, "M": 0.12, "D": 0.04, "G": 0.0, "DEFAULT": 0.15},
    "PLAYER_CARDS": {"F": 0.13, "M": 0.20, "D": 0.21, "G": 0.04, "DEFAULT": 0.18},
    # 2026-12-08: entradas (tackles) y fuera de juego por 90'; los ajusta tools/evaluate_player_props.py.
    "PLAYER_TACKLES": {"F": 1.13, "M": 2.48, "D": 2.77, "G": 0.04, "DEFAULT": 2.13},  # entradas + intercepciones
    "PLAYER_OFFSIDES": {"F": 0.47, "M": 0.12, "D": 0.06, "G": 0.0, "DEFAULT": 0.14},
}
_PLAYER_SHRINK_MINUTES: float = 180.0  # Equivalente a 2 partidos completos de 90'
_PLAYER_NB_DISPERSION: float = 9.0
# 2026-12-07: priors por posición y encogimiento por familia ajustados fuera de muestra con la caché
# de API-Football (`tools/evaluate_player_props.py` → `config/player_props.json`). Sin el archivo se
# usan los valores de arriba. `PLAYER_PROPS_OVERRIDE` es para tests.
PLAYER_PROPS_CONFIG = Path(__file__).resolve().parents[2] / "config" / "player_props.json"
PLAYER_PROPS_OVERRIDE: dict[str, Any] | None = None
_player_props_cache: dict[str, Any] | None = None


def player_props_params() -> dict[str, Any]:
    global _player_props_cache
    if PLAYER_PROPS_OVERRIDE is not None:
        return PLAYER_PROPS_OVERRIDE
    if _player_props_cache is None:
        try:
            _player_props_cache = json.loads(PLAYER_PROPS_CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _player_props_cache = {}
    return _player_props_cache


def _player_rate_scale(fam: str) -> float:
    params = (player_props_params().get("families") or {}).get(fam) or {}
    return float(params.get("rate_scale", 1.0))


def _model_value(game: dict[str, Any]) -> float:
    """Valor para la tasa: el compensado por remates bloqueados (`value_model`, 2026-12-29) o el de la API."""
    value = game.get("value_model")
    return float((game.get("value") if value is None else value) or 0)


def _player_prior_and_shrink(fam: str, position: str) -> tuple[float, float]:
    params = (player_props_params().get("families") or {}).get(fam) or {}
    priors = params.get("priors") or _PLAYER_PRIOR_PER90.get(fam, _PLAYER_PRIOR_PER90["PLAYER_SHOTS"])
    prior = priors.get(position, priors.get("DEFAULT", 0.0))
    return float(prior), float(params.get("shrink_minutes", _PLAYER_SHRINK_MINUTES))


def is_cross_league_club_competition(league_name: str | None, country: str | None = None) -> bool:
    """Detecta torneos internacionales de clubes donde las tasas domésticas no son comparables sin Elo."""
    txt = f"{league_name or ''} {country or ''}".strip().lower()
    if not txt:
        return False
    return any(kw in txt for kw in _CROSS_LEAGUE_KEYWORDS)


def extract_min_acceptable_odd(candidate_item: dict[str, Any] | None) -> float | None:
    """Obtiene el piso mínimo de cuota explícito (`min_odd`) o declarado en `lineup_condition`."""
    if not isinstance(candidate_item, dict):
        return None
    raw_explicit = candidate_item.get("min_odd")
    if isinstance(raw_explicit, (int, float)) and not isinstance(raw_explicit, bool) and raw_explicit > 1.0:
        return round(float(raw_explicit), 3)
    for field in ("lineup_condition", "case_for"):
        text = str(candidate_item.get(field) or "")
        matches = _MIN_ODD_TEXT_RE.findall(text)
        for m in matches:
            try:
                val = float(m.replace(",", "."))
                if 1.05 <= val <= 10.0:
                    return round(val, 3)
            except ValueError:
                continue
    return None


def _power_devig(inv: list[float]) -> list[float]:
    """Devig potencial: p_i = inv_i ** k con k >= 1 tal que sum(p_i) = 1 (bisección).
    Reparte el margen en proporción a la cuota: la pata larga cede más que la corta."""
    lo, hi = 1.0, 2.0
    while sum(x ** hi for x in inv) > 1.0 and hi < 64.0:
        hi *= 2.0
    for _ in range(80):
        k = (lo + hi) / 2.0
        if sum(x ** k for x in inv) > 1.0:
            lo = k
        else:
            hi = k
    fair = [x ** hi for x in inv]
    total = sum(fair)
    return [x / total for x in fair]


def compute_market_devig_map(odds_map: dict[str, float] | None) -> dict[str, dict[str, Any]]:
    """Calcula margen real (overround) y probabilidad implícita sin margen (devig proporcional)
    para todos los mercados completos de 2 y 3 vías presentes en `odds_map`.
    """
    if not odds_map:
        return {}
    clean: dict[str, float] = {
        k: float(v)
        for k, v in odds_map.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) > 1.0
    }
    out: dict[str, dict[str, Any]] = {}

    def _register_group(keys: tuple[str, ...], probability_mass: float = 1.0, method: str = "proportional") -> None:
        if not all(k in clean for k in keys):
            return
        inv = [1.0 / clean[k] for k in keys]
        total_inv = sum(inv)
        if total_inv <= 0.98 * probability_mass:
            return
        effective_total = total_inv / probability_mass
        overround = round(effective_total - 1.0, 4)
        n_way = len(keys)
        if method == "power" and probability_mass == 1.0 and total_inv > 1.0:
            fair = _power_devig(inv)
        else:
            method = "proportional"
            fair = [p / effective_total for p in inv]
        for idx, k in enumerate(keys):
            opp = clean[keys[1 - idx]] if n_way == 2 else None
            out[k] = {
                "p_market_fair": round(fair[idx], 4),
                "overround": overround,
                "opposite_odd": round(opp, 3) if opp is not None else None,
                "market_way": n_way,
                "devig_method": method,
            }

    # Mercados fijos 3 vías y 2 vías
    _register_group(("home_win", "draw", "away_win"))
    _register_group(("h1_home_win", "h1_draw", "h1_away_win"))
    _register_group(("btts_yes", "btts_no"))
    _register_group(("h1_btts_yes", "h1_btts_no"))
    _register_group(("dnb_home", "dnb_away"))
    _register_group(("h1_dnb_home", "h1_dnb_away"))
    _register_group(("ot_most_h", "ot_most_d", "ot_most_a"))  # "Equipo con más tiros a puerta" (Yo Sports)
    # Hándicap europeo FT y 1.ª parte: partición de 3 vías por línea (2026-12-08, empate incluido).
    # Devig potencial (2026-12-14): YoSports/Bwin cargan un 20–26 % de margen en estas líneas, casi
    # todo en el empate y la pata larga. El reparto proporcional castigaba el lado corto (Lokomotiva +3
    # @ 1,28 salía al 62,7 %; «Dinamo −1» al 47,8 % frente al 51,8 % del mismo suceso en el hándicap
    # 1-2 −1,5). Con p_i = (1/o_i)^k las dos líneas cuadran (52 %).
    for eh_pref in ("", "h1_"):
        for eh_tag in ("m1", "m2", "m3", "p1", "p2", "p3"):
            _register_group(tuple(f"{eh_pref}eh_{eh_tag}_{side}" for side in ("home", "draw", "away")),
                            method="power")
    # P8 fase 1: mercados derivados de goles cuyas selecciones forman una partición exacta
    # (comprobada enumerando marcadores): margen del propio mercado.
    from .goal_derived import partition_groups
    from .half_stats_markets import partition_groups as half_partition_groups
    from .minute_derived import partition_groups as minute_partition_groups

    for group in partition_groups(clean) + minute_partition_groups(clean) + half_partition_groups(clean):
        _register_group(group)
    # Doble oportunidad: las 3 selecciones son una cobertura redundante (suma de
    # probabilidades reales ~= 2, no una partición que sume 1), así que el devig divide
    # por la masa de probabilidad del grupo en lugar de asumir Σ(1/odd) ~= 1.
    _register_group(_DOUBLE_CHANCE_KEYS, probability_mass=2.0)

    # Resultado y goles (RESULT_AND_GOALS): partición de 6 vías (3 resultados x over/under)
    # por cada línea de goles E.D presente. Solo se registra si están las 6 claves completas
    # para esa línea (nunca devig parcial).
    rag_lines: set[str] = set()
    for key in clean:
        m_rag = _RAG_RE.match(key)
        if m_rag:
            rag_lines.add(m_rag.group(3))
    for line in sorted(rag_lines):
        _register_group(tuple(
            f"result_and_goals_{result}_{side}_{line}"
            for result in ("home_win", "draw", "away_win")
            for side in ("over", "under")
        ))

    # Pares dinámicos Over/Under (.5) y Hándicap 1-2 (.5)
    visited: set[str] = set(out.keys())
    for key in sorted(clean.keys()):
        if key in visited:
            continue
        m_ou = _OU_PAIR_RE.match(key)
        if m_ou:
            pref, side_dir, suffix = m_ou.groups()
            opp_dir = "under" if side_dir == "over" else "over"
            opp_key = f"{pref}{opp_dir}_{suffix}"
            if opp_key in clean:
                _register_group((key, opp_key))
                visited.update((key, opp_key))
            continue
        m_ah = _AH_PAIR_RE.match(key)
        if m_ah:
            side, sign, line_slug = m_ah.groups()
            opp_side = "away" if side == "home" else "home"
            opp_sign = "p" if sign == "m" else "m"
            opp_key = f"ah_{opp_side}_{opp_sign}{line_slug}"
            if opp_key in clean:
                _register_group((key, opp_key))
                visited.update((key, opp_key))

    return out


def correlation_axis_for_family(market_family: str | None) -> str:
    """Agrupa familias en ejes de riesgo intra-partido para impedir doble exposición correlacionada."""
    fam = str(market_family or "").upper()
    # "1X2"/"DNB" son los nombres del catálogo Bwin (el refresh evalúa con ellos); "MATCH_RESULT"/
    # "DRAW_NO_BET", los del modelo. Sin ambos, un 1X2 del refresh caía en OTHER_AXIS.
    if any(tok in fam for tok in ("GOALS", "BTTS", "MATCH_RESULT", "1X2", "DOUBLE_CHANCE", "DRAW_NO_BET", "DNB",
                                  "HANDICAP", "GOAL_OR_ASSIST", "ASSISTS")):
        return "GOALS_AXIS"
    if "CORNER" in fam:
        return "CORNERS_AXIS"
    if any(tok in fam for tok in ("SHOT", "ON_TARGET")):
        return "PLAYER_SHOTS_AXIS"
    if "FOUL" in fam:
        return "PLAYER_FOULS_AXIS"
    if "CARD" in fam or "YELLOW" in fam:
        return "CARDS_AXIS"
    return f"OTHER_AXIS:{fam or 'UNKNOWN'}"


def _nb_prob_at_least(rate: float, threshold: int, dispersion: float = _PLAYER_NB_DISPERSION) -> float:
    if threshold <= 0:
        return 1.0
    if rate <= 0.0:
        return 0.0
    p = dispersion / (dispersion + rate)
    cdf = 0.0
    for k in range(threshold):
        log_pmf = (
            math.lgamma(k + dispersion)
            - math.lgamma(dispersion)
            - math.lgamma(k + 1)
            + dispersion * math.log(p)
            + k * math.log1p(-p)
        )
        cdf += math.exp(log_pmf)
    return max(0.001, min(0.995, 1.0 - cdf))


_PLAYER_BASE_FAMILY = {"PLAYER_SCORER_H1": "PLAYER_SCORER"}
_PLAYER_PERIOD_SHARE = {"PLAYER_SCORER_H1": 0.45}
_PAIR_BASE = {"PLAYER_H2H_ON_TARGET": "PLAYER_ON_TARGET", "PLAYER_H2H_GOALS": "PLAYER_SCORER",
              "PLAYER_EITHER_SCORES": "PLAYER_SCORER"}


def _nb_pmf(rate: float, n_max: int = 15, dispersion: float = _PLAYER_NB_DISPERSION) -> list[float]:
    if rate <= 0.0:
        return [1.0] + [0.0] * n_max
    p = dispersion / (dispersion + rate)
    return [math.exp(math.lgamma(k + dispersion) - math.lgamma(dispersion) - math.lgamma(k + 1)
                     + dispersion * math.log(p) + k * math.log1p(-p)) for k in range(n_max + 1)]


def pair_probability(family: str, pick: str, rate_a: float, rate_b: float) -> float:
    """P de un duelo con las tasas esperadas de los dos jugadores (binomial negativa, independientes).

    Más tiros a puerta / más goles: pick a, b o eq. Cualquiera de los dos marca: 1 − P(ninguno)."""
    pa, pb = _nb_pmf(rate_a), _nb_pmf(rate_b)
    if family == "PLAYER_EITHER_SCORES":
        return 1.0 - pa[0] * pb[0]
    win_a = sum(x * y for i, x in enumerate(pa) for j, y in enumerate(pb) if i > j)
    draw = sum(x * pb[i] for i, x in enumerate(pa))
    return {"a": win_a, "eq": draw, "b": max(0.0, 1.0 - win_a - draw)}[pick]


def evaluate_player_pair_quant(pair_evidence: dict[str, Any], *, odd: float | None, market_family: str) -> dict[str, Any]:
    """Duelos de jugadores de Yo Sports (2026-12-09): número del motor sin stake.

    Cada jugador con su tasa por 90' encogida (la de `evaluate_player_prop_quant` de la familia base)
    y la banda con las tasas bajas y altas cruzadas. No ajusta por el duelo directo ni por la correlación
    entre dos compañeros (si uno marca, baja algo la del otro): eso lo pone el analista."""
    fam = str(market_family or "").upper()
    base = _PAIR_BASE.get(fam)
    pick = str(pair_evidence.get("pair_pick") or ("yes" if fam == "PLAYER_EITHER_SCORES" else ""))
    rates = []
    for ev in pair_evidence.get("pair") or []:
        r = evaluate_player_prop_quant({**ev, "pair": None}, odd=2.0, market_family=base or "")
        if r.get("expected_match_rate") is None:
            return {"status": r.get("status") or "SIN_EVIDENCIA_SUFICIENTE_JUGADOR", "bet_authorized": False,
                    "correlation_axis": correlation_axis_for_family(fam), "p_model": None, "ev_model": None}
        rates.append((r["expected_match_rate"], r["expected_rate_low"], r["expected_rate_high"]))
    if base is None or len(rates) != 2 or odd is None or odd <= 1.0 or (fam != "PLAYER_EITHER_SCORES" and pick not in ("a", "b", "eq")):
        return {"status": "SIN_EVIDENCIA_SUFICIENTE_JUGADOR", "bet_authorized": False,
                "correlation_axis": correlation_axis_for_family(fam), "p_model": None, "ev_model": None}
    (ca, la, ha), (cb, lb, hb) = rates
    p_mod = pair_probability(fam, pick, ca, cb)
    band = [pair_probability(fam, pick, x, y) for x in (la, ha) for y in (lb, hb)]
    p_mod = round(max(0.001, min(0.995, p_mod)), 4)
    p_lo = round(max(0.001, min([p_mod] + band)), 4)
    p_hi = round(min(0.995, max([p_mod] + band)), 4)
    return {
        "status": "CANDIDATO_PROP_PENDIENTE_XI",
        "bet_authorized": False,
        "evaluation_lane": "TACTICAL_PROP_LLM_GATED",
        "settlement_verified": False,
        "llm_review_required": True,
        "requires_confirmed_starter": True,
        "correlation_axis": correlation_axis_for_family(fam),
        "pair_expected_rates": [round(ca, 3), round(cb, 3)],
        "pair_names": pair_evidence.get("pair_names"),
        "expected_match_rate": None,
        "p_model": p_mod,
        "p_low": p_lo,
        "p_high": p_hi,
        "break_even_prob": round(1.0 / float(odd), 4),
        "fair_odd": round(1.0 / p_mod, 3),
        "ev_model": round(p_mod * float(odd) - 1.0, 4),
        "ev_conservative_low": round(p_lo * float(odd) - 1.0, 4),
        "recent_windows": {},
        "tactical_warnings": ["DUELO_JUGADORES_SIN_CORRELACION_NI_DUELO_DIRECTO"],
        "projected_stake_if_starter_pct": 0.0,
        "blocking_reasons": ["DUELO_JUGADORES_SOLO_NUMERO_SIN_STAKE"],
    }


def _evaluate_player_prop_quant_core(
    player_evidence: dict[str, Any] | None,
    *,
    odd: float | None,
    market_family: str,
    lineup_role: str | None = None,
    lineup_confirmed: bool = False,
    min_acceptable_odd: float | None = None,
    settlement_verified: bool = True,
    opponent_factor: float | None = None,
) -> dict[str, Any]:
    """Modela tasa por 90' con regularización Empirical Bayes y distribución Binomial Negativa
    para props de jugador (Tiros, SOT, Faltas, G+A), exigiendo titularidad oficial al cierre.
    `opponent_factor` multiplica la tasa esperada por lo que concede el rival frente a la media de
    la liga (`hour_batch_players.opponent_factor`; 1.0 = sin ajuste).
    """
    fam = str(market_family or "").upper()
    if player_evidence and player_evidence.get("pair"):
        return evaluate_player_pair_quant(player_evidence, odd=odd, market_family=fam)
    if not player_evidence or odd is None or odd <= 1.0:
        return {
            "status": "SIN_EVIDENCIA_SUFICIENTE_JUGADOR",
            "bet_authorized": False,
            "correlation_axis": correlation_axis_for_family(fam),
            "p_model": None,
            "ev_model": None,
        }

    sample = list(player_evidence.get("sample") or [])
    threshold = int(player_evidence.get("threshold_at_least") or 1)
    starters = [g for g in sample if g.get("role") == "STARTER" and (g.get("minutes") or 0) >= 45]
    usable = starters if len(starters) >= 4 else [g for g in sample if (g.get("minutes") or 0) >= 25]
    total_mins = float(sum(float(g.get("minutes") or 0) for g in usable))
    total_events = float(sum(_model_value(g) for g in usable))
    starter_n = len(starters)
    n_valid = int(player_evidence.get("n_valid") or len(sample))
    n_missing = int(player_evidence.get("n_missing_metric_in_observed_appearances") or 0)

    if len(usable) < 4 or total_mins < 240.0:
        return {
            "status": "MUESTRA_MINUTOS_INSUFICIENTE_JUGADOR",
            "bet_authorized": False,
            "correlation_axis": correlation_axis_for_family(fam),
            "starter_sample_n": starter_n,
            "usable_minutes": round(total_mins, 1),
            "p_model": None,
            "ev_model": None,
        }

    positions = [str(g.get("position") or "").strip().upper()[:1] for g in usable if g.get("position")]
    dom_pos = max(set(positions), key=positions.count) if positions else "DEFAULT"
    # Goleador en la 1.ª parte (Yo Sports, 2026-12-09): la tasa del goleador × la fracción de goles de
    # la 1.ª parte (0,45, la misma que usa `h2_goal_lambdas` sin dato de liga).
    base_fam = _PLAYER_BASE_FAMILY.get(fam, fam)
    period_share = _PLAYER_PERIOD_SHARE.get(fam, 1.0)
    prior_per90, shrink_minutes = _player_prior_and_shrink(base_fam, dom_pos)
    if opponent_factor is None:
        opponent_factor = player_evidence.get("opponent_factor")
    opp = max(0.5, min(1.6, float(opponent_factor or 1.0))) * _player_rate_scale(base_fam) * period_share

    raw_per90 = (total_events / total_mins) * 90.0
    shrunk_per90 = (
        (total_mins * raw_per90 + shrink_minutes * prior_per90)
        / (total_mins + shrink_minutes)
    )
    avg_starter_mins = (
        sum(float(g["minutes"]) for g in starters) / len(starters)
        if starters
        else (total_mins / len(usable))
    )
    expected_mins = max(65.0, min(90.0, avg_starter_mins))
    expected_rate = shrunk_per90 * (expected_mins / 90.0) * opp

    # Intervalo aproximado Gamma sobre la tasa posterior (penalizando ausencias en el borde inferior)
    conservative_mins = total_mins + (n_missing * 60.0 if n_missing > 0 else 0.0)
    conservative_shrunk_per90 = (
        (total_events * 90.0 + shrink_minutes * prior_per90)
        / (conservative_mins + shrink_minutes)
    )
    conservative_expected_rate = conservative_shrunk_per90 * (expected_mins / 90.0) * opp
    eff_matches_90 = (total_mins + shrink_minutes) / 90.0
    alpha_post = max(1.0, expected_rate * eff_matches_90)
    se_rate = expected_rate / math.sqrt(alpha_post)
    rate_lo = max(0.05, min(expected_rate, conservative_expected_rate) - 1.28 * se_rate)
    rate_hi = expected_rate + 1.28 * se_rate

    p_mod = round(_nb_prob_at_least(expected_rate, threshold), 4)
    p_lo = round(_nb_prob_at_least(rate_lo, threshold), 4)
    p_hi = round(_nb_prob_at_least(rate_hi, threshold), 4)
    fair_odd = round(1.0 / p_mod, 3) if p_mod > 1e-6 else None
    be_prob = round(1.0 / float(odd), 4)
    ev_mod = round(p_mod * float(odd) - 1.0, 4)
    ev_lo = round(p_lo * float(odd) - 1.0, 4)

    # Diagnóstico de estabilidad por ventana reciente (últimas 3 y 5 comparecencias útiles)
    ordered_usable = (
        sorted(usable, key=lambda g: str(g.get("kickoff_utc") or ""), reverse=True)
        if any(g.get("kickoff_utc") for g in usable)
        else list(usable)
    )
    recent_windows: dict[str, dict[str, Any]] = {}
    for w_size in (3, 5):
        if len(ordered_usable) >= w_size:
            w_games = ordered_usable[:w_size]
            w_mins = float(sum(float(g.get("minutes") or 0) for g in w_games))
            w_ev = float(sum(_model_value(g) for g in w_games))
            w_hits = sum(1 for g in w_games if float(g.get("value") or 0) >= threshold)
            w_per90 = (w_ev / w_mins) * 90.0 if w_mins > 0 else 0.0
            w_exp = w_per90 * (expected_mins / 90.0) * period_share
            recent_windows[f"last_{w_size}"] = {
                "n": w_size,
                "hits": w_hits,
                "minutes": round(w_mins, 1),
                "rate_per90": round(w_per90, 3),
                "p_window": round(_nb_prob_at_least(w_exp, threshold), 4),
            }

    # Reglas anti-fuga específicas por subtipo de prop y control de sesgo por datos ausentes
    blocks: list[str] = []
    tactical_warnings: list[str] = []
    estimated = sum(1 for g in usable if g.get("value_model") is not None)
    if estimated:
        tactical_warnings.append(f"REMATES_BLOQUEADOS_ESTIMADOS({estimated}/{len(usable)} partidos)")
    if not settlement_verified:
        tactical_warnings.append("LIQUIDACION_OPTA_PENDIENTE_RECONCILIACION_AUTOMATICA")
    total_appearances = n_valid + max(0, n_missing)
    missing_ratio = (n_missing / total_appearances) if total_appearances > 0 else 0.0
    has_zero_observed = any(float(g.get("value") or 0) == 0.0 for g in usable)
    if n_missing > 0 and (missing_ratio > 0.20 or (n_missing >= 2 and not has_zero_observed)):
        blocks.append(f"SESGO_SELECCION_METRICA_INCOMPLETA(miss={n_missing}/{total_appearances})")
    if min_acceptable_odd is not None and float(odd) < min_acceptable_odd:
        blocks.append(f"CUOTA_BAJO_PISO_DECLARADO({odd:.2f}<{min_acceptable_odd:.2f})")
    if n_valid < 6 or total_mins < 360.0:
        blocks.append(f"MUESTRA_CORTA_PROP(n={n_valid},min={int(total_mins)})")
    if (
        len(ordered_usable) >= 6
        and "last_5" in recent_windows
        and "last_3" in recent_windows
        and recent_windows["last_5"]["p_window"] < be_prob
        and recent_windows["last_3"]["hits"] == 0
    ):
        tactical_warnings.append("VENTANA_RECIENTE_CONTRARIA_BAJO_EQUILIBRIO")
        blocks.append(
            f"VENTANA_RECIENTE_BAJO_EQUILIBRIO(u5_p={recent_windows['last_5']['p_window']:.3f}<{be_prob:.3f},u3_hits=0/3)"
        )
    if fam == "PLAYER_ON_TARGET":
        # En 1+ SOT evitar laterales/defensas de cuota alta y baja frecuencia (ej. Renan Lodi @2.40)
        if dom_pos == "D" and float(odd) > 2.05:
            blocks.append("FUGA_SOT_DEFENSA_CUOTA_ALTA")
        if float(odd) > 2.20:
            blocks.append(f"FUGA_SOT_BAJA_PROBABILIDAD(odd={odd:.2f}>2.20)")
        if ev_mod < 0.08:
            blocks.append(f"EV_PROP_SOT_INSUFICIENTE({ev_mod:+.3f}<+0.080)")
    else:
        if float(odd) > 3.25:
            blocks.append(f"CUOTA_PROP_COLA_ALTA({odd:.2f}>3.25)")
        if ev_mod < 0.06:
            blocks.append(f"EV_PROP_INSUFICIENTE({ev_mod:+.3f}<+0.060)")

    eff_n = round(total_mins / 90.0, 2)
    prop_max_stake = PROP_MAX_STAKE_PCT
    potential_stake = compute_kelly_stake_pct(
        ev_model=ev_mod,
        odd=float(odd),
        effective_n=eff_n,
        p_low=p_lo,
        p_high=p_hi,
        max_single_pct=prop_max_stake,
    )

    if not lineup_confirmed:
        status = "CANDIDATO_PROP_PENDIENTE_XI" if not blocks else f"DESCARTADO_PROP:{blocks[0]}"
        return {
            "status": status,
            "bet_authorized": False,
            "evaluation_lane": "TACTICAL_PROP_LLM_GATED",
            "settlement_verified": bool(settlement_verified),
            "llm_review_required": True,
            "requires_confirmed_starter": True,
            "correlation_axis": correlation_axis_for_family(fam),
            "position": dom_pos,
            "starter_sample_n": starter_n,
            "usable_minutes": round(total_mins, 1),
            "expected_starter_minutes": round(expected_mins, 1),
            "raw_rate_per90": round(raw_per90, 3),
            "shrunk_rate_per90": round(shrunk_per90, 3),
            "expected_match_rate": round(expected_rate, 3),
            "expected_rate_low": round(rate_lo, 4),
            "expected_rate_high": round(rate_hi, 4),
            "opponent_factor": round(opp, 3),
            "p_model": p_mod,
            "p_low": p_lo,
            "p_high": p_hi,
            "break_even_prob": be_prob,
            "fair_odd": fair_odd,
            "ev_model": ev_mod,
            "ev_conservative_low": ev_lo,
            "recent_windows": recent_windows,
            "tactical_warnings": tactical_warnings,
            "projected_stake_if_starter_pct": potential_stake if not blocks else 0.0,
            "blocking_reasons": blocks,
        }

    role_norm = str(lineup_role or "").strip().upper()
    if role_norm != "TITULAR":
        blocks.insert(0, f"VETO_JUGADOR_NO_TITULAR({role_norm or 'NO_CONVOCADO'})")

    if PROPS_EXPLORATORY_ONLY:
        blocks.append("PROPS_SOLO_EXPLORATORIO_SIN_VALIDACION_PROSPECTIVA")

    authorized = len(blocks) == 0 and potential_stake >= MIN_SINGLE_STAKE_PCT
    if not blocks and potential_stake < MIN_SINGLE_STAKE_PCT:
        blocks.append("EV_INSUFICIENTE_PARA_STAKE_MINIMO")

    return {
        "status": "BET_PROP_TITULAR_AUTORIZADO" if authorized else f"NO_BET_PROP:{blocks[0]}",
        "bet_authorized": authorized,
        "evaluation_lane": "TACTICAL_PROP_LLM_GATED",
        "settlement_verified": bool(settlement_verified),
        "llm_review_required": True,
        "lineup_role_verified": role_norm or "DESCONOCIDO",
        "correlation_axis": correlation_axis_for_family(fam),
        "position": dom_pos,
        "starter_sample_n": starter_n,
        "usable_minutes": round(total_mins, 1),
        "expected_starter_minutes": round(expected_mins, 1),
        "raw_rate_per90": round(raw_per90, 3),
        "shrunk_rate_per90": round(shrunk_per90, 3),
        "expected_match_rate": round(expected_rate, 3),
        "opponent_factor": round(opp, 3),
        "p_model": p_mod,
        "p_low": p_lo,
        "p_high": p_hi,
        "break_even_prob": be_prob,
        "fair_odd": fair_odd,
        "ev_model": ev_mod,
        "ev_conservative_low": ev_lo,
        "recent_windows": recent_windows,
        "tactical_warnings": tactical_warnings,
        "raw_kelly_stake_pct": potential_stake if authorized else 0.0,
        "blocking_reasons": blocks,
    }




def evaluate_player_prop_quant(player_evidence: dict[str, Any] | None, **kwargs: Any) -> dict[str, Any]:
    """Política de props de jugador + perfil de minutos (`player_minutes`, 2026-12-13): el resultado
    añade `minutes_profile` para que el motor y el cierre sepan si el jugador completa los partidos."""
    from bet_engine.context.player_minutes import minutes_profile
    from bet_engine.context.player_role_zone import role_check

    # Rol de hoy (XI confirmado): el refresh pasa el `grid` y la formación del jugador (2026-12-13).
    today_grid = kwargs.pop("role_today_grid", None)
    today_formation = kwargs.pop("role_today_formation", None)
    result = _evaluate_player_prop_quant_core(player_evidence, **kwargs)
    if isinstance(player_evidence, dict) and player_evidence.get("sample") is not None:
        result["minutes_profile"] = minutes_profile(player_evidence.get("sample"))
        result["role_check"] = role_check(
            player_evidence.get("sample"), family=kwargs.get("market_family"),
            threshold=player_evidence.get("threshold_at_least"), today_grid=today_grid,
            today_formation=today_formation)
    return result

def evaluate_collective_quant_policy(
    *,
    market_family: str,
    direction: str | None,
    temporal_scope: str | None,
    odd: float | None,
    p_model: float | None,
    p_low: float | None,
    p_high: float | None,
    raw_sample_n: int | None,
    effective_sample_n: float | None = None,
    devig_info: dict[str, Any] | None = None,
    is_cross_league: bool = False,
    tactical_warnings: tuple[str, ...] | list[str] = (),
    min_acceptable_odd: float | None = None,
    settlement_verified: bool = True,
    calibration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Aplica reglas anti-fuga, control de margen (devigging) y autorización cuantitativa
    sobre mercados colectivos de equipo/partido.

    `calibration` es la evaluación de `calibration_accreditation` para la familia. Sin ella
    la familia es NO_ACREDITADA y solo puede quedar como exploratoria (falla cerrado).
    """
    from .calibration_accreditation import (
        LEVEL_ACCREDITED,
        LEVEL_LIMITED,
        LIMITED_MARKET_SHRINK_MODEL_WEIGHT,
        LIMITED_MAX_MODEL_MARKET_DIVERGENCE,
        LIMITED_MAX_STAKE_PCT,
        lookup,
    )

    cal = calibration if calibration is not None else lookup(None, market_family)
    cal_level = cal.get("level")
    cal_limited = cal_level == LEVEL_LIMITED
    fam = str(market_family or "").upper()
    dir_up = str(direction or "").upper()
    scope_t = str(temporal_scope or "FT").upper()
    axis = correlation_axis_for_family(fam)

    if odd is None or odd <= 1.0 or p_model is None:
        return {
            "status": "SIN_MODELO_O_PRECIO",
            "bet_authorized": False,
            "leak_guard_blocked": False,
            "correlation_axis": axis,
            "p_model": p_model,
            "ev_model": None,
            "blocking_reasons": ["SIN_MODELO_PROBABILISTICO_O_CUOTA"],
        }

    odd_f = float(odd)
    be_prob = round(1.0 / odd_f, 4)
    fair_odd = round(1.0 / p_model, 3) if p_model > 1e-6 else None
    ev_mod = round(p_model * odd_f - 1.0, 4)
    ev_lo = round(p_low * odd_f - 1.0, 4) if p_low is not None else None
    n_raw = int(raw_sample_n or 0)
    n_eff = float(effective_sample_n if effective_sample_n is not None else n_raw)
    # Puerta de muestra con el más estricto entre n bruto y n efectivo (hallazgo 3, auditoría
    # hour_batches 2026-12-02): n_raw por sí solo pasaba casos como n_raw=14/n_eff=7.25.
    n_gate = min(float(n_raw), n_eff)

    p_mkt_fair = (devig_info or {}).get("p_market_fair")
    overround = (devig_info or {}).get("overround")
    opp_odd = (devig_info or {}).get("opposite_odd")
    mkt_diff = round(p_model - float(p_mkt_fair), 4) if p_mkt_fair is not None else None

    # Anclaje Bayesiano al mercado (Market-Prior Shrinkage) en cruces inter-liga o divergencias altas
    # para descontar inflación de ligas menores (ej. Georgia vs LaLiga) sin destruir ventajas reales.
    has_comp_mix = any("COMPETITION_MIX" in str(w) for w in tactical_warnings)
    p_eff = float(p_model)
    p_lo_eff = float(p_low) if p_low is not None else None
    if p_mkt_fair is not None:
        if is_cross_league:
            p_eff = round(0.55 * float(p_model) + 0.45 * float(p_mkt_fair), 4)
            if p_lo_eff is not None:
                p_lo_eff = round(0.55 * p_lo_eff + 0.45 * float(p_mkt_fair), 4)
        elif mkt_diff is not None and mkt_diff > 0.18:
            p_eff = round(0.75 * float(p_model) + 0.25 * float(p_mkt_fair), 4)
        if cal_limited:
            # LIMITADA: encogimiento hacia el mercado siempre y más fuerte que los anteriores.
            w = LIMITED_MARKET_SHRINK_MODEL_WEIGHT
            p_eff = round(w * float(p_model) + (1.0 - w) * float(p_mkt_fair), 4)
            if p_low is not None:
                p_lo_eff = round(w * float(p_low) + (1.0 - w) * float(p_mkt_fair), 4)

    fair_odd = round(1.0 / p_eff, 3) if p_eff > 1e-6 else None
    ev_mod = round(p_eff * odd_f - 1.0, 4)
    ev_lo = round(p_lo_eff * odd_f - 1.0, 4) if p_lo_eff is not None else None

    blocks: list[str] = []
    leak_blocked = False

    if not settlement_verified:
        blocks.append("LIQUIDACION_COMERCIAL_NO_VERIFICADA")
    if min_acceptable_odd is not None and odd_f < min_acceptable_odd:
        blocks.append(f"CUOTA_BAJO_PISO_DECLARADO({odd_f:.2f}<{min_acceptable_odd:.2f})")

    # 1. Frenos de las 3 fugas estructurales demostradas en las 60 muestras
    # Todas las puertas de muestra usan n_gate=min(n_raw, n_eff): usar solo n_raw dejaba pasar
    # casos con muestra efectiva muy por debajo de la bruta (hallazgo 3, auditoría 2026-12-02).
    if scope_t != "FT" or "H1" in fam or "H2" in fam:
        if n_gate < 14 or (ev_lo is None or ev_lo < 0.03):
            leak_blocked = True
            blocks.append(f"FUGA_PERIODO_PARCIAL_ALTA_VARIANZA(n_gate={n_gate:.2f};n_raw={n_raw},n_eff={n_eff:.2f})")

    if "CORNER" in fam:
        if dir_up == "UNDER":
            if n_gate < 14 or (ev_lo is None or ev_lo < 0.03):
                leak_blocked = True
                blocks.append(
                    f"FUGA_CORNERS_UNDER_COLA_DERECHA(n_gate={n_gate:.2f}<14;n_raw={n_raw},n_eff={n_eff:.2f})"
                )
        else:
            if n_gate < 10:
                leak_blocked = True
                blocks.append(
                    f"MUESTRA_DETALLADA_CORTA_CORNERS(n_gate={n_gate:.2f}<10;n_raw={n_raw},n_eff={n_eff:.2f})"
                )
            elif ev_mod < 0.06:
                blocks.append(f"EV_CORNERS_INSUFICIENTE({ev_mod:+.3f}<+0.060)")

    # Derivadas que dependen de quién gana (descanso/final, resultado al minuto, margen, gana sin
    # recibir...): el mismo sesgo inter-liga que el 1X2. Lote 2026-12-08 20:00: Bayern–Slavia
    # "Descanso o final → X" salía con motor 49,5 % frente a 31,5 % de precio (el motor daba al Bayern
    # un 47 % en el 1X2 frente al 79 % del mercado) y se eligió prefinalista por esa "divergencia".
    from bet_engine.context.engine_numbers import RESULT_FAMILIES
    if fam in RESULT_FAMILIES or any(tok in fam for tok in ("MATCH_RESULT", "1X2", "DOUBLE_CHANCE", "DRAW_NO_BET", "DNB", "HANDICAP")):
        if is_cross_league:
            leak_blocked = True
            blocks.append("FUGA_1X2_INTERLIGA_SIN_AJUSTE_ELO")
        elif n_gate < 14 or (ev_lo is None or ev_lo < 0.02):
            leak_blocked = True
            blocks.append(
                f"FUGA_1X2_MERCADO_EFICIENTE_SIN_MARGEN_CONSERVADOR(n_gate={n_gate:.2f};n_raw={n_raw},n_eff={n_eff:.2f})"
            )

    if any(tok in fam for tok in ("CARD", "YELLOW", "SHOT", "ON_TARGET", "FOUL")) and n_gate < 12:
        leak_blocked = True
        blocks.append(
            f"MUESTRA_DETALLADA_INSUFICIENTE_FAMILIA_SECUNDARIA(n_gate={n_gate:.2f}<12;n_raw={n_raw},n_eff={n_eff:.2f})"
        )

    # 2. Control de margen de casa (Devigging) y freno anti-cola extrema
    if overround is not None and overround > MAX_ACCEPTABLE_OVERROUND:
        blocks.append(f"MARGEN_CASA_EXCESIVO({overround * 100:.1f}%>{MAX_ACCEPTABLE_OVERROUND * 100:.1f}%)")

    if odd_f > 4.20 or (mkt_diff is not None and mkt_diff > 0.34 and odd_f > 2.80):
        leak_blocked = True
        blocks.append(f"COLA_EXTREMA_NO_ACCIONABLE(odd={odd_f:.2f})")

    # Divergencia extrema modelo-mercado: bloqueo duro independiente de la cuota.
    # Sin precio limpio (p_market_fair) la divergencia no es verificable -> falla cerrado.
    divergence_review = False
    max_divergence = LIMITED_MAX_MODEL_MARKET_DIVERGENCE if cal_limited else MAX_MODEL_MARKET_DIVERGENCE
    if mkt_diff is None:
        blocks.append("DIVERGENCIA_MODELO_MERCADO_NO_VERIFICABLE(sin_p_market_fair)")
    elif abs(mkt_diff) > max_divergence:
        divergence_review = True
        blocks.insert(0, f"DIVERGENCIA_EXTREMA_MODELO_MERCADO(|{mkt_diff:+.3f}|>{max_divergence:.2f})")

    not_accredited = cal_level not in (LEVEL_ACCREDITED, LEVEL_LIMITED)
    if not_accredited:
        blocks.append(f"CALIBRACION_NO_ACREDITADA({cal.get('reason')})")

    # 3. Regla de autorización principal para GOALS_FT (la familia más sólida) y colectivos limpios.
    # MULTIGOAL_TEAM/RESULT_AND_GOALS (hallazgo 8) se derivan de la misma grilla de goles: se les
    # exige como mínimo la misma disciplina que a GOALS_FT, nunca más laxa. En la práctica no hay
    # par devig de 2 vías para estas selecciones (no son complementarias), así que
    # DIVERGENCIA_MODELO_MERCADO_NO_VERIFICABLE las bloquea de todas formas hasta que exista un
    # devig multi-vía o un umbral de margen propio para estas familias (pendiente overround real).
    is_goals_ft = fam in {"GOALS_FT", "GOALS_TOTAL", "GOALS_TEAM", "MULTIGOAL_TEAM", "RESULT_AND_GOALS"} and scope_t == "FT"
    if is_goals_ft:
        min_n_goals = 10 if not is_cross_league else 12
        # La puerta usa la muestra más pequeña entre n bruto y n efectivo; sin n efectivo falla cerrado.
        if effective_sample_n is None:
            blocks.append("MUESTRA_EFECTIVA_NO_DISPONIBLE")
        elif n_gate < min_n_goals:
            blocks.append(
                f"MUESTRA_GOLES_INSUFICIENTE(n_gate={n_gate:.2f}<{min_n_goals};n_raw={n_raw},n_eff={n_eff:.2f})"
            )
        if ev_mod < 0.05:
            blocks.append(f"EV_CENTRAL_INSUFICIENTE({ev_mod:+.3f}<+0.050)")
        if ev_lo is not None and ev_lo < -0.15:
            blocks.append(f"INCERTIDUMBRE_INFERIOR_EXCESIVA(ev_low={ev_lo:+.3f}<-0.150)")
    else:
        if ev_mod < 0.06 and not blocks:
            blocks.append(f"EV_CENTRAL_INSUFICIENTE({ev_mod:+.3f}<+0.060)")

    stake_pct = compute_kelly_stake_pct(
        ev_model=ev_mod,
        odd=odd_f,
        effective_n=n_eff,
        p_low=p_lo_eff,
        p_high=p_high,
        max_single_pct=LIMITED_MAX_STAKE_PCT if cal_limited else MAX_SINGLE_STAKE_PCT,
    )
    if not blocks and stake_pct < MIN_SINGLE_STAKE_PCT:
        blocks.append("EV_INSUFICIENTE_PARA_STAKE_MINIMO")

    authorized = len(blocks) == 0 and stake_pct >= MIN_SINGLE_STAKE_PCT
    if authorized:
        status = "BET_COLECTIVO_AUTORIZADO"
    elif divergence_review:
        status = "REVISION_DIVERGENCIA_EXTREMA"
    elif not_accredited:
        status = "SOLO_EXPLORATORIO_CALIBRACION_NO_ACREDITADA"
    else:
        status = "BLOQUEADO_FUGA_ESTRUCTURAL" if leak_blocked else f"NO_BET:{blocks[0]}"

    return {
        "status": status,
        "bet_authorized": authorized,
        "evaluation_lane": "QUANT_CALIBRATED",
        "settlement_verified": bool(settlement_verified),
        "llm_review_required": False,
        "leak_guard_blocked": leak_blocked,
        "correlation_axis": axis,
        "p_model_raw": round(p_model, 4),
        "p_model": round(p_eff, 4),
        "p_low": round(p_lo_eff, 4) if p_lo_eff is not None else None,
        "p_high": round(p_high, 4) if p_high is not None else None,
        "p_market_fair": p_mkt_fair,
        "market_overround": overround,
        "opposite_odd": opp_odd,
        "model_minus_market_fair": mkt_diff,
        "model_market_divergence_review": divergence_review,
        "calibration_level": cal_level,
        "calibration_status": cal.get("calibration_status"),
        "calibration_reason": cal.get("reason"),
        "calibration_artifact_sha256": cal.get("artifact_sha256"),
        "break_even_prob": be_prob,
        "fair_odd": fair_odd,
        "ev_model": ev_mod,
        "ev_conservative_low": ev_lo,
        "raw_sample_n": n_raw,
        "effective_sample_n": round(n_eff, 2),
        "raw_kelly_stake_pct": stake_pct if authorized else 0.0,
        "blocking_reasons": blocks,
    }


def compute_kelly_stake_pct(
    *,
    ev_model: float | None,
    odd: float | None,
    effective_n: float | None,
    p_low: float | None = None,
    p_high: float | None = None,
    kelly_fraction: float = DEFAULT_KELLY_FRACTION,
    max_single_pct: float = MAX_SINGLE_STAKE_PCT,
) -> float:
    """Calcula el % de bankroll sugerido mediante Kelly Fraccional modulado por tamaño muestral
    y anchura del intervalo de incertidumbre. Devuelve 0.0 si EV <= 0.
    """
    if ev_model is None or odd is None or odd <= 1.02 or ev_model <= 0.0:
        return 0.0
    full_kelly = ev_model / (odd - 1.0)
    n_val = max(1.0, float(effective_n or 6.0))
    conf_n = min(1.0, max(0.45, n_val / 14.0))
    width = (float(p_high) - float(p_low)) if (p_low is not None and p_high is not None and p_high >= p_low) else 0.20
    conf_width = max(0.55, min(1.0, 1.0 - 1.4 * max(0.0, width - 0.16)))
    pct = 100.0 * kelly_fraction * full_kelly * conf_n * conf_width
    if pct < MIN_SINGLE_STAKE_PCT:
        return 0.0
    return round(min(max_single_pct, pct), 2)


def allocate_match_portfolio_stakes(
    candidates: list[dict[str, Any]],
    *,
    bankroll: float = DEFAULT_BANKROLL,
    currency: str = DEFAULT_CURRENCY,
    max_match_exposure_pct: float = MAX_MATCH_EXPOSURE_PCT,
    max_picks_per_match: int = MAX_PICKS_PER_MATCH,
) -> dict[str, Any]:
    """Resuelve múltiples candidatos de un mismo partido sin sesgo subjetivo:
    1. Descarta duplicados en el mismo eje de correlación (ej. Equipo +1.5 goles y Total +3.5 goles),
       conservando únicamente el contrato con mejor score cuantitativo (EV * confianza).
    2. Permite hasta `max_picks_per_match` apuestas del mismo partido SOLO si pertenecen a ejes
       independientes (ej. Goles FT + Faltas de jugador, o Goles FT + Córners OVER).
    3. Aplica recorte por correlación parcial (0.80x) si coinciden Goles y Tiros de jugador,
       y reescala proporcionalmente para no superar nunca `max_match_exposure_pct` (ej. 3.0% del bank).
    """
    authorized_pool: list[tuple[int, dict[str, Any], float]] = []
    allocations: list[dict[str, Any]] = []

    for idx, cand in enumerate(candidates):
        q = cand.get("quant_decision") or {}
        if q.get("bet_authorized") and (q.get("raw_kelly_stake_pct") or 0.0) >= MIN_SINGLE_STAKE_PCT:
            ev = float(q.get("ev_model") or 0.0)
            stake_raw = float(q.get("raw_kelly_stake_pct") or 0.0)
            score = round(ev * stake_raw, 6)
            authorized_pool.append((idx, cand, score))
        allocations.append({
            "selection_id": cand.get("selection_id"),
            "market_header_literal": cand.get("market_header_literal"),
            "selection_literal": cand.get("selection_literal"),
            "odd": cand.get("odd"),
            "correlation_axis": q.get("correlation_axis"),
            "evaluation_lane": q.get("evaluation_lane") or "QUANT_CALIBRATED",
            "llm_review_required": bool(q.get("llm_review_required")),
            "decision": "NO_BET",
            "reason": q.get("status") or "NO_AUTORIZADO",
            "ev_model": q.get("ev_model"),
            "p_model": q.get("p_model"),
            "fair_odd": q.get("fair_odd"),
            "stake_pct_bank": 0.0,
            "stake_units": 0.0,
            "stake_amount": 0.0,
            "currency": currency,
        })

    if not authorized_pool:
        return {
            "match_decision": "NO_BET",
            "authorized_picks_count": 0,
            "total_match_stake_pct": 0.0,
            "total_match_units": 0.0,
            "total_match_amount": 0.0,
            "bankroll_reference": bankroll,
            "currency": currency,
            "allocations": allocations,
        }

    # Ordenar por mejor score cuantitativo y quedarnos con máximo 1 contrato por eje de correlación
    ordered = sorted(authorized_pool, key=lambda item: (-item[2], -(item[1]["quant_decision"].get("ev_model") or 0.0)))
    chosen_by_axis: dict[str, tuple[int, dict[str, Any], float]] = {}
    for idx, cand, score in ordered:
        axis = str((cand.get("quant_decision") or {}).get("correlation_axis") or "OTHER")
        if axis in chosen_by_axis:
            winner = chosen_by_axis[axis][1]
            allocations[idx]["decision"] = "NO_BET_CORRELACIONADO"
            allocations[idx]["reason"] = (
                f"DESCARTADO_POR_CORRELACION_MISMO_EJE({axis}: superado por "
                f"{winner.get('market_header_literal')} -> {winner.get('selection_literal')})"
            )
            continue
        if len(chosen_by_axis) >= max_picks_per_match:
            allocations[idx]["decision"] = "NO_BET_TOPE_PICKS_PARTIDO"
            allocations[idx]["reason"] = f"TOPE_MAXIMO_{max_picks_per_match}_EJES_POR_PARTIDO_ALCANZADO"
            continue
        chosen_by_axis[axis] = (idx, cand, score)

    selected = list(chosen_by_axis.values())
    axes_present = set(chosen_by_axis.keys())

    # Recorte de 0.80x en tiros si también llevamos goles en el mismo encuentro (correlación parcial moderada)
    prelim_stakes: dict[int, float] = {}
    for idx, cand, _ in selected:
        raw_s = float(cand["quant_decision"]["raw_kelly_stake_pct"])
        axis = str(cand["quant_decision"].get("correlation_axis"))
        if axis == "PLAYER_SHOTS_AXIS" and "GOALS_AXIS" in axes_present:
            raw_s = round(raw_s * 0.80, 2)
        prelim_stakes[idx] = raw_s

    total_prelim = sum(prelim_stakes.values())
    scale = (max_match_exposure_pct / total_prelim) if total_prelim > max_match_exposure_pct else 1.0

    total_pct = 0.0
    total_amt = 0.0
    bet_count = 0
    for idx, cand, _ in selected:
        final_pct = round(prelim_stakes[idx] * scale, 2)
        if final_pct < MIN_SINGLE_STAKE_PCT:
            allocations[idx]["decision"] = "NO_BET"
            allocations[idx]["reason"] = "STAKE_POST_ESCALADO_BAJO_MINIMO"
            continue
        amt = round(bankroll * (final_pct / 100.0), 2)
        allocations[idx].update({
            "decision": "BET",
            "reason": cand["quant_decision"]["status"],
            "stake_pct_bank": final_pct,
            "stake_units": final_pct,
            "stake_amount": amt,
            "scaled_by_match_cap": scale < 1.0,
        })
        total_pct = round(total_pct + final_pct, 2)
        total_amt = round(total_amt + amt, 2)
        bet_count += 1

    return {
        "match_decision": "BET" if bet_count > 0 else "NO_BET",
        "authorized_picks_count": bet_count,
        "total_match_stake_pct": total_pct,
        "total_match_units": total_pct,
        "total_match_amount": total_amt,
        "bankroll_reference": bankroll,
        "currency": currency,
        "allocations": allocations,
    }
