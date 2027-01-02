"""Commercial screening and shortlist refresh on an existing PREMATCH run."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from bet_engine.context import lineup_dependency, reason_check
from bet_engine.context.hour_batch_players import link_player_props, load_player_history
from bet_engine.context.tactical_method import KNOCKOUT_GUIDANCE
from bet_engine.markets.bwin_catalog import COLLECTIVE_COUNT_METRICS, extract_bwin_catalog
from bet_engine.markets.tactical_market_comparator import build_comparison_option, evaluate_price_validity

CAPTURE_MIN_LEAD = 45
FINAL_CAPTURE_MIN_LEAD = 5  # 2026-12-20: antes 30 (igual que ANALYSIS_MIN_LEAD_MINUTES)
# Modo prueba (decisión del usuario, 2026-12-11): `--prueba-sin-margen` baja los márgenes a TEST_MIN_LEAD
# para probar el flujo con un partido suelto al vuelo. No escribe en el ledger ni vale para apostar.
TEST_MIN_LEAD = 8
_TEST_MODE = False


def _set_test_mode(args):
    global _TEST_MODE
    _TEST_MODE = bool(getattr(args, "prueba_sin_margen", False))
    if _TEST_MODE:
        if not getattr(args, "fixture_id", None):
            raise ValueError("PRUEBA_SIN_MARGEN_REQUIERE_FIXTURE_ID: usa --fixture-id (un partido suelto)")
        print(f"[hour-batch] MODO PRUEBA SIN MARGEN: mínimos de {TEST_MIN_LEAD} min, sin ledger. "
              "La cuota puede estar caducada: NO apostar con este paquete.")


def _analysis_min(steps):
    return TEST_MIN_LEAD if _TEST_MODE else steps.ANALYSIS_MIN_LEAD_MINUTES


def _capture_min(default):
    return min(default, TEST_MIN_LEAD) if _TEST_MODE else default
CONFIRMED_XI_MIN_LEAD = 5
LINEUP_CHECK_LEAD = 75
DEEP_API_CALLS_PER_FIXTURE = 12  # ficha profunda: ~9 llamadas sin caché + margen
# P8 fase 3 (2026-12-06, presupuesto aprobado por el usuario): estadísticas por mitad del historial
# de los dos equipos (~13–20 llamadas por partido sin caché) y de los partidos ya jugados del ledger.
HALF_STATS_CALLS_PER_FIXTURE = 20
HALF_STATS_SETTLE_CALLS = 10
PLAYER_HISTORY_CALLS = 2  # historial de jugadores con los partidos de liga: 20 partidos por llamada
SCREEN_PRICE_AGE = 180
FINAL_PRICE_AGE = 20
# PROVISIONAL (auditoría 2026-12-02, hallazgo 5): tolerancia para considerar iguales dos kickoffs
# (API-Football vs foto de fixtures_major vs hora de Bwin) y antigüedad máxima de la observación
# de Bwin usada para corroborar un retraso.
KICKOFF_MATCH_TOLERANCE_MINUTES = 5
BWIN_START_OBSERVATION_MAX_AGE_MINUTES = 180
MAX_PREFINALISTS = 4
# Candidatos solo en papel (decisión del usuario, 2026-12-18): hasta dos más, del 5.º al 6.º, sin research,
# refresh ni stake. Se validan, se guardan en el ledger con `role = paper` y se miden como el resto
# (`shortlist_candidates` + `v_resultados_completos`) para saber si el tope de 3 + 1 deja fuera valor.
MAX_PAPER_CANDIDATES = 2
# Lotes grandes (decisión del usuario, 2026-12-23): con más de BIG_BATCH_FIXTURES partidos caben hasta dos
# candidatos más (`role = extra`) si están al nivel del cuarto. Pasan por research, refresh y cierre como los
# demás; su respaldo queda en papel (`llm_pivots.paper_backup_fixtures`) hasta tener muestra.
BIG_BATCH_FIXTURES = 10
MAX_EXTRA_CANDIDATES = 2
# Desde esta jornada: ventana 12:00–04:00, rejilla fija de lotes de 2 h y tope ampliado. Las corridas de
# jornadas anteriores conservan sus lotes por hora y su bloque desde las 23:00.
FIXED_GRID_FROM = date(2026, 12, 24)
BATCH_SPAN = timedelta(hours=2)
# Un único candidato (prefinalista o suplente) por partido: el cupo de investigación se gasta por
# evento, no por mercado, así que dos candidatos del mismo partido serían dos búsquedas o una
# tesis partida. Los mercados alternativos del partido se razonan dentro del encargo.
MAX_CANDIDATES_PER_FIXTURE = 1
# Marca de necesidad de investigación cualitativa por candidato (campo `research_need`). Es solo una
# etiqueta para que el usuario gaste con criterio el límite de Gemini Deep Research: no bloquea encargos.
RESEARCH_NEED_VALUES = ("OBLIGATORIA", "OPCIONAL", "NO_NECESARIA")
RESEARCH_NEED_DEFAULT = "OPCIONAL"
RESEARCH_NEED_PRIORITY = {"OBLIGATORIA": 0, "OPCIONAL": 1, "NO_NECESARIA": 2}
# Regla de herramienta por etiqueta (2026-12-21): qué IA conviene para cada nivel de necesidad. Es una
# recomendación para el usuario; no bloquea nada y el informe se acepta venga de la fuente que venga.
RESEARCH_NEED_RULES = {
    "OBLIGATORIA": "Gemini Deep Research (o, en su defecto, otra IA con búsqueda en la web)",
    "OPCIONAL": "cualquier IA con búsqueda en la web",
    "NO_NECESARIA": "sin búsqueda; se acepta informe si ya lo tienes",
}
RESEARCH_REASON_MAX_CHARS = 400
OUTSIDE_ENGINE_SHORTLIST_REASON = (
    "FUERA_DEL_SHORTLIST_DEL_MOTOR: elegido por el LLM entre las opciones del bloque; "
    "el motor no lo preseleccionó: solo recibe stake si su familia está calibrada y el refresh lo autoriza."
)
# Bloqueos "blandos" (Paso 4, docs/PLAN_CORRECCION_FLUJO.md): calibración todavía no
# acreditada o margen conservador insuficiente. Verificado contra el inventario real de los
# dos lotes del 3-dic-2026 (Paso 0.e) y contra bet_engine/markets/staking_and_policy.py
# líneas 580-642: NUNCA incluye fugas (leak_guard), divergencia (extrema o no verificable),
# muestra insuficiente, cola extrema ni margen de casa excesivo -- esos son bloqueos
# estructurales duros y jamás se tratan como exploratorios.
EXPLORATORY_SOFT_BLOCKS = frozenset({"CALIBRACION_NO_ACREDITADA", "EV_CENTRAL_INSUFICIENTE"})
EXPLORATORY_MAX_ODD = 4.20
EXPLORATORY_MIN_EV = 0.05
EXPLORATORY_MIN_SAMPLE_N = 8
MAX_EXPLORATORY_CANDIDATES = 3


def _window_bounds(run, steps):
    path = steps._require_file(run / "fixtures.json", "discover")
    window = steps._read_json(path).get("window") or {}

    def civil(key):
        stamp = str(window.get(key) or "").split(" ")[0]
        if not stamp:
            raise ValueError(f"HOUR_BATCH_MISSING_ORIGINAL_WINDOW:{path}")
        value = datetime.fromisoformat(stamp)
        return value.astimezone(steps.trial.TZ) if value.tzinfo else value.replace(tzinfo=steps.trial.TZ)

    return civil("start_madrid"), civil("end_madrid")


def batch_grid(begin, end):
    """Inicios de los lotes de 2 h de la ventana; el último (22:00 si empieza a las 12:00) llega hasta el
    cierre. None en jornadas anteriores a FIXED_GRID_FROM (lotes por hora, como siempre)."""
    if begin.date() < FIXED_GRID_FROM:
        return None
    slots = [begin.replace(minute=0, second=0, microsecond=0)]
    while (following := slots[-1] + BATCH_SPAN) < end and following.date() == begin.date():
        slots.append(following)
    return slots


def extra_candidates_allowed(packet):
    """Cuántos `role = extra` admite el lote (0 salvo en lotes grandes desde FIXED_GRID_FROM)."""
    day = datetime.fromisoformat(packet["hour_madrid"]).date()
    big = len(packet.get("fixtures") or []) > BIG_BATCH_FIXTURES
    return MAX_EXTRA_CANDIDATES if big and day >= FIXED_GRID_FROM else 0


def _scope(args, steps, now):
    root, run, _, _ = steps._resolve_eval_dir(args, now)
    begin, end = _window_bounds(run, steps)
    day = begin.date()
    days = []
    while day <= end.date():
        slot = datetime.combine(day, args.hour, tzinfo=steps.trial.TZ)
        if slot < end and slot + timedelta(hours=1) > begin:
            days.append(slot)
        day += timedelta(days=1)
    if args.date:
        days = [slot for slot in days if slot.date() == steps.df.parse_day(args.date)]
    if len(days) != 1:
        raise ValueError("HOUR_OUTSIDE_OR_AMBIGUOUS_IN_RUN: comprueba --hour y, si procede, --date Madrid")
    slot = days[0]
    grid = batch_grid(begin, end)
    if grid is not None and slot not in grid:
        raise ValueError(f"HOUR_NOT_IN_BATCH_GRID: lotes de esta ventana: {', '.join(s.strftime('%H:%M') for s in grid)}")
    return root, run, slot, run / "hour_batches" / slot.strftime("%Y-%m-%d_%H%M")


def _batch_end(run, steps, slot):
    """Return the exclusive end of the lot inside the original civil window."""
    window_begin, window_end = _window_bounds(run, steps)
    grid = batch_grid(window_begin, window_end)
    if grid is not None:
        return window_end if slot >= grid[-1] else slot + BATCH_SPAN
    # Late-night runs intentionally cover the remainder of the original window.
    # In the usual 15:00–03:00 run, 23:00, 00:00, 01:00 and 02:00 all end at 03:00.
    if slot.hour >= 23 or (slot.date() == window_end.date() and slot < window_end):
        return window_end
    return min(slot + timedelta(hours=2), window_end)


def _kickoff(steps, target):
    # kickoff_effective_utc solo lo fija _verify_fixture_schedule: adelanto API o retraso corroborado por Bwin.
    return steps._now_utc(target.get("kickoff_effective_utc") or target.get("kickoff_utc") or target["kickoff_madrid"])


def _lead(steps, target, now):
    return (_kickoff(steps, target) - now).total_seconds() / 60


def _capture(steps, root, run, target, *, min_lead=CAPTURE_MIN_LEAD):
    min_lead = _capture_min(min_lead)
    args = argparse.Namespace(
        command="odds-capture", root=root, eval_dir=run, asof=None,
        fixture_id=[target["fixture_id"]], event_id=target["bwin_event_id"],
        min_lead=min_lead, snapshot_file=None, confirm_external=True,
        headless=True, timeout=25000,
    )
    steps.cmd_odds_capture(args)
    return steps._resolve_odds_snapshot(run, target, steps._now_utc(), required=True)


def _capture_final(steps, root, run, target):
    args = argparse.Namespace(
        command="odds-capture", root=root, eval_dir=run, asof=None,
        fixture_id=[target["fixture_id"]], event_id=target["bwin_event_id"],
        min_lead=_capture_min(FINAL_CAPTURE_MIN_LEAD), snapshot_file=None, confirm_external=True,
        headless=True, timeout=25000,
    )
    steps.cmd_odds_capture(args)
    return steps._resolve_odds_snapshot(run, target, steps._now_utc(), required=True)


def _catalog(target, snapshot):
    return extract_bwin_catalog(
        Path(snapshot["path"]), event_id=str(target["bwin_event_id"]),
        fixture_id=target["fixture_id"], home_name=target["home"], away_name=target["away"],
        captured_at_utc=snapshot["captured_at_utc"],
        diagnostics_path=Path(snapshot["diagnostics_path"]) if snapshot["diagnostics_path"] else None,
    )


def _price(catalog, steps, target, now, max_age):
    return evaluate_price_validity(captured_at_utc=catalog["captured_at_utc"], asof_utc=now,
                                   kickoff_utc=_kickoff(steps, target), max_age_minutes=max_age)


def _usable_offer(entry):
    return entry.get("odd") is not None and entry.get("verdict") not in {
        "INAPPLICABLE_PREMATCH", "CONFLICTING_CAPTURE_PRICES",
    }


def _verified_catalog_prices(entries):
    prices = defaultdict(set)
    for entry in entries:
        key = entry.get("canonical_key")
        if (key and _usable_offer(entry) and entry.get("contract_id")
                and entry["settlement_status"] == "VERIFIED_STANDARD"):
            prices[key].add(Decimal(entry["odd"]))
    conflicts = {key: [str(value) for value in sorted(values)] for key, values in prices.items() if len(values) > 1}
    return {key: float(next(iter(values))) for key, values in prices.items() if len(values) == 1}, conflicts


# Tarjetas (2026-12-06): Bwin las liquida como amarilla 1 + roja 2 (CARDS_COMMERCIAL_SETTLEMENT_POLICY).
# El modelo ya las estima con la métrica "cards" (bet_engine/modeling/distributions.py), así que sus
# líneas over/under de partido y de equipo a 90' entran al modelo aunque la liquidación siga sin
# verificar empíricamente: la política añade LIQUIDACION_COMERCIAL_NO_VERIFICADA y nunca autoriza
# stake del motor, pero dan probabilidad, ancla y PICK_LLM.
# Familias con regla comercial documentada pero sin reconciliar API-Football ↔ Opta/Bwin: el motor
# las valora (números para el analista, PICK_LLM) y la política las deja sin stake del motor.
MODELABLE_UNVERIFIED_FAMILIES = frozenset({"CARDS_TOTAL", "CARDS_FT_HOME", "CARDS_FT_AWAY",
                                           "SHOTS_COLLECTIVE", "FOULS_COLLECTIVE", "SAVES_TEAM",
                                           # Yo Sports (2026-12-09): tarjetas por mitad y hándicap, más a puerta, paradas.
                                           "CARDS_MOST", "CARDS_MOST_H1", "CARDS_MOST_H2", "CARDS_HANDICAP_3W",
                                           "ON_TARGET_MOST", "SAVES_TOTAL", "OFFSIDES_COLLECTIVE"})
# Familias de mitad cuya clave ya lleva el periodo (hs_k_most_h1_…): no exigen ámbito FT.
_HALF_KEYED_UNVERIFIED = frozenset({"CARDS_MOST_H1", "CARDS_MOST_H2"})


def _is_modelable_unverified(entry):
    return (entry.get("market_family") in MODELABLE_UNVERIFIED_FAMILIES and entry.get("canonical_key")
            and (entry.get("temporal_scope") == "FT" or entry.get("market_family") in _HALF_KEYED_UNVERIFIED)
            and entry.get("settlement_status") == "SETTLEMENT_UNVERIFIED")


def _modelable_catalog_prices(entries):
    """Precios que el modelo puede valorar: los de contrato verificado y los de familias con
    regla comercial documentada pero sin reconciliar (tarjetas, remates y faltas de equipo). Un precio en conflicto no entra."""
    prices = defaultdict(set)
    for entry in entries:
        key = entry.get("canonical_key")
        if not key or not _usable_offer(entry):
            continue
        if (entry.get("contract_id") and entry["settlement_status"] == "VERIFIED_STANDARD") or _is_modelable_unverified(entry):
            prices[key].add(Decimal(entry["odd"]))
    conflicts = {key: [str(value) for value in sorted(values)] for key, values in prices.items() if len(values) > 1}
    return {key: float(next(iter(values))) for key, values in prices.items() if len(values) == 1}, conflicts


def _card_review(entry, pre_match):
    """Use paired yellows as context, with the Bwin contract kept separate."""
    family = entry["market_family"]
    if not family.startswith("CARDS_") or entry["settlement_status"] != "SETTLEMENT_UNVERIFIED":
        return None
    if family == "CARDS_BOTH_TEAMS" and (not entry["line"] or entry["direction"] not in {"yes", "no"}):
        return None
    review = {"status": "EXPLORATORY_SETTLEMENT_UNVERIFIED",
              "referee": pre_match.get("referee") or None,
              "evidence": "FULL_TIME_YELLOW_CARDS_PROXY" if entry["temporal_scope"] == "FT" else "NO_PERIOD_SPECIFIC_CARD_EVIDENCE"}
    if entry["temporal_scope"] != "FT":
        return review
    if family == "CARDS_BOTH_TEAMS":
        threshold = int(entry["line"])
        samples = {}
        for side in ("home", "away"):
            pairs = {}
            for row in (pre_match.get("statistical_observations") or {}).get(side) or []:
                if row.get("status") != "FT" or row.get("league_id") != pre_match.get("league_id"):
                    continue
                own = (row.get("own") or {}).get("yellow")
                conceded = (row.get("conceded") or {}).get("yellow")
                if row.get("fixture_id") and all(type(value) in (int, float) and value >= 0 for value in (own, conceded)):
                    pairs[row["fixture_id"]] = own >= threshold and conceded >= threshold
            samples[side] = {"n_valid": len(pairs), "both_reached_threshold": sum(pairs.values())}
        review["both_yellows_proxy_by_team_history"] = samples
    return review


def _market_options(allowed, target, pre_match, tactical, now, price_status, player_options):
    from bet_engine.context.observation_store import ObservationStore
    from bet_engine.markets.bwin_evaluator import BwinMarketEvaluator
    from bet_engine.markets.staking_and_policy import (
        compute_market_devig_map,
        evaluate_collective_quant_policy,
        evaluate_player_prop_quant,
        is_cross_league_club_competition,
    )
    from bet_engine.modeling.distributions import CoherentMatchModeler
    from bet_engine.modeling.tactical_enhancements import enhance_match_model
    from prematch_tactical_signal_engine import classify_market

    bundle = ObservationStore.from_preselection_match(pre_match, cutoff_utc=now)
    model = enhance_match_model(bundle, CoherentMatchModeler.build_model(bundle),
                                opponent_strength=pre_match.get("opponent_strength"))
    cross_league = is_cross_league_club_competition(
        pre_match.get("league") or target.get("league"),
        target.get("country"),
    )
    from bet_engine.markets.calibration_accreditation import lookup as calibration_lookup
    calibration, accredited_fams = _calibration_assessments(target, now, league=pre_match.get("league"))
    # Use the exact catalogued price and rule. Conflicting quotes for the same
    # canonical key stay exploratory rather than selecting the favourable price.
    odds, _ = _modelable_catalog_prices(allowed)
    devig_map = compute_market_devig_map(odds)
    evaluated = {
        opt.selection_key: opt
        for opt in BwinMarketEvaluator.evaluate_standard_markets(
            bundle,
            model,
            odds_map=odds,
            calibration_accredited_families=accredited_fams,
            allow_central_ev_authorization=True,
        )
        if opt.odd is not None and opt.decision_category != "MERCADO_NO_MODELADO"
    }
    non_actionable_families = {"EXACT_SCORE", "EXACT_SCORE_H1", "EXACT_SCORE_H2", "COMBO_OR_HTFT"}
    signals = [s for s in tactical.get("signals") or [] if s.get("status") == "SUPPORTED_DESCRIPTIVE_SIGNAL"]
    options = []
    for entry in allowed:
        if entry["market_family"] in non_actionable_families:
            continue
        if entry["selection_id"] in player_options:
            p_ev = player_options[entry["selection_id"]]
            odd_num = float(entry["odd"]) if entry.get("odd") is not None else None
            options.append({
                **build_comparison_option(entry, price_validity=price_status),
                "signals": [], "direction": entry["direction"], "contract_id": entry.get("contract_id"),
                "model_evidence": None, "player_evidence": p_ev,
                "quant_policy": evaluate_player_prop_quant(
                    p_ev,
                    odd=odd_num,
                    market_family=entry["market_family"],
                    lineup_confirmed=False,
                ),
            })
            continue
        if entry["target_scope"] not in {"MATCH", "HOME", "AWAY"}:
            continue
        match = classify_market(entry["market_header_literal"], target)
        metric = COLLECTIVE_COUNT_METRICS.get(entry["market_family"])
        if metric:
            match = (metric, None if entry["target_scope"] == "MATCH" else entry["target_scope"].lower())
        linked = []
        if match and entry["temporal_scope"] == "FT" and entry["line"] is not None:
            metric, side = match
            linked = [
                {"metric": metric, "side": signal["team_side"], "score": signal["priority_score"],
                 "relation": "DIRECT_TEAM_MARKET" if side else "INDIRECT_TEAM_TO_MATCH_TOTAL",
                 "production": {k: signal["own"].get(k) for k in ("mean", "n")},
                 "concession": {k: signal["opponent_conceded"].get(k) for k in ("mean", "n")}}
                for signal in signals if signal["metric"] == metric and side in (None, signal["team_side"])
            ]
        option = evaluated.get(entry.get("canonical_key"))
        if option and (option.odd != float(entry["odd"]) or not (
                (entry.get("contract_id") and entry["settlement_status"] == "VERIFIED_STANDARD")
                or _is_modelable_unverified(entry))):
            option = None
        card_review = _card_review(entry, pre_match)
        if not (linked or option or card_review):
            continue
        accredited = bool(option and option.calibration_status == "CALIBRATED_OUT_OF_SAMPLE"
                          and option.raw_sample_n is not None and option.raw_sample_n >= 12
                          and option.p_model is not None and option.p_low is not None)
        row = build_comparison_option(entry, price_validity=price_status,
                                      accredited_p_model=option.p_model if accredited else None)
        row["signals"] = linked
        row["direction"] = entry["direction"]
        row["contract_id"] = entry.get("contract_id")
        if entry.get("settlement_provider"):
            row["settlement_provenance"] = {key: entry.get(key) for key in (
                "settlement_provider", "settlement_basis", "historical_evidence_provider",
                "provider_reconciliation_status", "post_event_correction_policy",
            )}
        if card_review:
            row["card_review"] = card_review
        row["model_evidence"] = ({
            "calibration_status": option.calibration_status, "raw_n": option.raw_sample_n,
            "effective_n": option.effective_sample_n,
            "p_model": option.p_model if accredited else None,
            "ev_model": option.ev_model if accredited and price_status["status"] == "VALID_PREMATCH" else None,
            "p_low": option.p_low if accredited else None,
            "p_high": option.p_high if accredited else None,
            "conservative_ev": option.ev_conservative_low if accredited and price_status["status"] == "VALID_PREMATCH" else None,
            "diagnostic_uncalibrated": (
                {"estimate": option.p_model, "low": option.p_low, "high": option.p_high, "ev_central": option.ev_model}
                if not accredited and (option.raw_sample_n or 0) >= 4 and option.p_model is not None else None
            ),
            **(
                {
                    "equivalent_best_selection": option.equivalent_best_selection,
                    "equivalent_best_odd": option.equivalent_best_odd,
                }
                if option.equivalent_best_selection is not None and option.equivalent_best_odd is not None
                else {}
            ),
        } if option else None)
        row["quant_policy"] = evaluate_collective_quant_policy(
            market_family=option.market_family if option else entry["market_family"],
            direction=entry.get("direction"),
            temporal_scope=entry.get("temporal_scope"),
            odd=float(entry["odd"]) if entry.get("odd") is not None else None,
            p_model=option.p_model if option else None,
            p_low=option.p_low if option else None,
            p_high=option.p_high if option else None,
            raw_sample_n=option.raw_sample_n if option else None,
            effective_sample_n=option.effective_sample_n if option else None,
            devig_info=devig_map.get(entry.get("canonical_key") or ""),
            is_cross_league=cross_league,
            tactical_warnings=option.tactical_warnings if option else (),
            settlement_verified=(entry.get("settlement_status") == "VERIFIED_STANDARD"),
            # Familia del catálogo, igual que la boleta del refresh: el modelo etiqueta GOALS_FT también a
            # los totales de equipo, pero el artefacto de calibración solo cubre el total del partido.
            calibration=calibration_lookup(calibration, entry["market_family"]),
        )
        options.append(row)
    return sorted(options, key=_option_order)


def _option_order(row):
    qp = row.get("quant_policy") or {}
    leak_blocked = bool(qp.get("leak_guard_blocked"))
    q_auth = bool(qp.get("bet_authorized") or str(qp.get("status") or "").startswith("CANDIDATO_PROP_PENDIENTE_XI"))
    q_ev = qp.get("ev_model")
    ev = (row.get("model_evidence") or {}).get("conservative_ev")
    direct = any(s["relation"] == "DIRECT_TEAM_MARKET" for s in row["signals"])
    return (
        leak_blocked,
        not q_auth,
        ev is None and (q_ev is None or q_ev <= 0),
        -(ev if ev is not None else (q_ev or -999.0)),
        not direct,
        -max((s["score"] for s in row["signals"]), default=0),
        row["market_header_literal"],
        row["selection_literal"],
    )


def _target_row(target):
    return {key: target[key] for key in ("fixture_id", "bwin_event_id", "home", "away", "kickoff_madrid", "kickoff_utc")}


def _target_context(target):
    # Fuera de _target_row: esa clave se compara con el paquete inicial, que no trae estos campos.
    return {key: (target or {}).get(key) for key in ("home_id", "away_id", "country", "league", "league_id")}


def _shadow_local_bias_prob(report: dict, canonical_key: str | None) -> float | None:
    """Probabilidad en sombra de la selección según lambdas L20 del reporte del modelo."""
    from bet_engine.modeling.local_bias_shadow import shadow_prob_for_key

    try:
        l20 = report["historical_depth_comparison"]["window_comparison_l6_l10_l20"]["L20"]
        return shadow_prob_for_key(l20.get("lambda_home"), l20.get("lambda_away"), canonical_key)
    except (KeyError, TypeError, ValueError):
        return None


def _calibration_assessments(target, now, *, league=None):
    """Acreditación por artefacto (config/calibration/) para el ámbito del partido.
    Sustituye la constante {"GOALS_FT"}: sin artefacto válido la familia es NO_ACREDITADA."""
    from bet_engine.context.observation_store import _classify_stratum
    from bet_engine.markets.calibration_accreditation import accredited_families, assess_accreditations
    from bet_engine.markets.staking_and_policy import is_cross_league_club_competition

    league = league or target.get("league")
    cross_league = is_cross_league_club_competition(league, target.get("country"))
    competition_type = None if not league else _classify_stratum(
        league, target.get("league_type"), league_id=target.get("league_id"), country=target.get("country"))
    assessments = assess_accreditations(league_id=target.get("league_id"), competition_type=competition_type,
                                        now_utc=now, cross_league=cross_league)
    return assessments, accredited_families(assessments)


def _initial_packet_brief_inputs(steps, previous):
    """Respaldo del brief cuando el refresco no llegó a capturar: snapshot y catálogo del paquete
    inicial (marcados como INITIAL_PACKET_FALLBACK) y prefinalistas sin veredictos financieros.
    Falla cerrado: el catálogo solo se usa si el TXT conserva su hash y el catálogo apunta a él."""
    if not previous:
        return {}
    packet_fixture = previous[0][1]
    snapshot = dict(packet_fixture.get("snapshot") or {})
    hash_ok = False
    if snapshot.get("path") and snapshot.get("sha256"):
        try:
            hash_ok = steps._sha256_file(Path(snapshot["path"])) == snapshot["sha256"]
        except OSError:
            hash_ok = False
    snapshot["file_hash_verified_at_refresh"] = hash_ok
    catalog_doc, catalog_path = None, packet_fixture.get("catalog")
    if hash_ok and catalog_path and Path(catalog_path).is_file():
        try:
            doc = steps._read_json(Path(catalog_path))
        except (OSError, ValueError):
            doc = None
        if (doc and doc.get("source_txt_sha256") == snapshot["sha256"]
                and doc.get("fixture_id") == packet_fixture.get("fixture_id")
                and str(doc.get("event_id")) == str(packet_fixture.get("bwin_event_id"))):
            catalog_doc = doc
    candidates = [
        {**item, "market_header_literal": option.get("market_header_literal"),
         "selection_literal": option.get("selection_literal"), "settlement_status": option.get("settlement_status"),
         "canonical_key": option.get("canonical_key"), "player_evidence": option.get("player_evidence"),
         "price": {"status": "NOT_REFRESHED_INITIAL_PACKET", "odd_initial": option.get("odd"),
                   "captured_at_utc": option.get("captured_at_utc")}}
        for item, _, option in previous
    ]
    return {"fallback_snapshot": snapshot if snapshot.get("path") else None,
            "fallback_catalog_doc": catalog_doc,
            "fallback_catalog_path": catalog_path if catalog_doc else None,
            "initial_candidates": candidates}


def _write_markdown(path, lines):
    """Escribe un markdown generado en la casa activa de su corrida: en YoSports, «Bwin» pasa a «YoSports»
    y se añade el aviso de liquidación sin verificar (decisión del usuario, 2026-12-11)."""
    import bookmakers

    lines = bookmakers.localize_markdown([str(line) for line in lines], bookmakers.casa_for_path(path))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _motor_stake_label(match_decision):
    """Texto de la boleta para el partido. El `match_decision` del motor solo dice si la familia
    tiene stake calibrado; NO_BET aquí no es el veredicto del partido (lo da el cierre LLM), y
    escribirlo así anclaba al analista y al usuario (lote 2026-12-10 18:00)."""
    if match_decision == "NO_BET":
        return "Stake del motor: **0** (la decisión del partido es del cierre LLM)"
    return f"Stake del motor: **`{match_decision}`**"


def _write_agent_prompt(prompt, output, lines, *, instruction_name):
    instruction = (f'Lee "{prompt}" y los archivos locales que referencia. '
                   f'Sigue el encargo y guarda el resultado directamente en "{output}".')
    instruction_file = prompt.with_name(instruction_name)
    _write_markdown(instruction_file, [instruction])
    _write_markdown(prompt, [
        lines[0], "", "## Instrucción para enviar al agente local", "",
        "```text", instruction, "```", "", "## Encargo", "", *lines[2:],
    ])
    return instruction_file, instruction


def _todo_view(steps, snapshot):
    path = (snapshot or {}).get("diagnostics_path")
    return (steps._read_json(Path(path)).get("vista_todo") or {}) if path else {}


# Paso 1B (docs/PLAN_FLUJO_ANTICIPADO.md): explorar todos los mercados NO autoriza stake. Las
# ofertas capturadas que el motor no modela (familia sin modelo, periodo no soportado, prop no
# enlazado, mercado sin clasificar) se conservan en `unmodeled_options` con `SIN_MODELO` y
# `bet_authorized=False` para que lleguen al ledger como observación de Nivel C y al inventario,
# en lugar de perderse en silencio. No alimentan el shortlist ni el Nivel B.
UNMODELED_STATUS = "SIN_MODELO"
_UNMODELED_FIELDS = ("selection_id", "market_family", "canonical_key", "market_header_literal",
                     "selection_literal", "direction", "line", "odd", "temporal_scope", "target_scope",
                     "target_entity", "settlement_status", "captured_at_utc")


def _unmodeled_reason(entry):
    family = entry.get("market_family") or ""
    if not family or family == "UNMAPPED_COMMERCIAL_MARKET":
        return "MERCADO_SIN_CLASIFICAR"
    if entry.get("target_scope") == "PLAYER":
        return "PROP_NO_ENLAZADO_A_HISTORIAL"
    if entry.get("temporal_scope") not in (None, "FT"):
        return f"PERIODO_SIN_MODELO({entry.get('temporal_scope')})"
    return f"FAMILIA_SIN_MODELO({family})"


def _unmodeled_options(offers, options):
    """Ofertas con cuota que no llegaron a `priced_and_linked_options`, sin stake (Nivel C)."""
    seen = {opt.get("selection_id") for opt in options}
    rows = []
    for entry in offers:
        if not entry.get("selection_id") or entry["selection_id"] in seen:
            continue
        reason = _unmodeled_reason(entry)
        rows.append({**{key: entry.get(key) for key in _UNMODELED_FIELDS},
                     "quant_policy": {"status": UNMODELED_STATUS, "bet_authorized": False,
                                      "evaluation_lane": UNMODELED_STATUS, "blocking_reasons": [reason]}})
    return rows


def _diagnostics_consistent(snapshot) -> bool:
    if not snapshot or not snapshot.get("diagnostics_path") or not snapshot.get("path"):
        return True
    try:
        doc = json.loads(Path(snapshot["diagnostics_path"]).read_text(encoding="utf-8"))
        header = Path(snapshot["path"]).read_text(encoding="utf-8").split("MERCADO:", 1)[0]
    except (OSError, ValueError):
        return True
    declared = re.search(r"\|\s*Selecciones:\s*(\d+)", header)
    return not declared or doc.get("selecciones") in (None, int(declared[1]))


def _extend_player_history(root, args, pre, history, now):
    """Completa el historial de jugadores con los partidos de liga de las observaciones
    (`player_league_history`): con `--confirm-external` descarga lo que falte (1 llamada por cada 20
    partidos); sin él, solo lo ya guardado. Nunca aborta."""
    from bet_engine.context.player_league_history import extend_history

    calls = int(getattr(args, "player_history_calls", PLAYER_HISTORY_CALLS) or 0)
    if not getattr(args, "confirm_external", False) or calls <= 0:
        return extend_history(root, pre, history, now)
    try:
        from bet_engine.acquisition.deep_api import api_client

        with api_client(root, confirm_external=True, max_calls=calls) as client:
            return extend_history(root, pre, history, now, client=client)
    except Exception as exc:  # noqa: BLE001 - nunca aborta
        merged, report = extend_history(root, pre, history, now)
        report["client_error"] = str(exc)[:200]
        return merged, report


def _prepare_event(steps, args, root, run, output, target, position, player_history):
    now = steps._now_utc()
    if not target["temporal_eligible"] or _lead(steps, target, now) < _analysis_min(steps):
        return {"status": "BLOQUEO_OPERATIVO", "reason": target.get("temporal_reason") or "ANALYSIS_LEAD_BELOW_30"}
    pre_path, pre, tactical_path, tactical = steps._fixture_statistical_inputs(run, target, now)
    if pre is None:
        return {"status": "HISTORICO_PENDIENTE", "reason": "FIXTURE_NOT_IN_PRESELECTION: ejecuta stats-fetch y patterns"}
    snapshot = steps._resolve_odds_snapshot(run, target, now)
    captured = steps._now_utc(snapshot["captured_at_utc"]) if snapshot and snapshot["captured_at_utc"] else None
    expired = captured is None or captured < now - timedelta(minutes=SCREEN_PRICE_AGE)
    # Una captura cuyo diagnóstico no cuadra con su TXT (YoSports antes del 2026-12-09 contaba las
    # selecciones antes de quitar duplicados) haría fallar el catálogo: se recaptura en vez de reutilizarla.
    expired = expired or not _diagnostics_consistent(snapshot)
    todo = _todo_view(steps, snapshot)
    needs_todo = args.refresh_todo and todo.get("status") != "TODO_ACTIVO_EN_DOM"
    can_capture = _lead(steps, target, now) >= _capture_min(CAPTURE_MIN_LEAD)
    if (expired or needs_todo) and args.confirm_external and can_capture:
        snapshot = _capture(steps, root, run, target)
        todo = _todo_view(steps, snapshot)
        needs_todo = args.refresh_todo and todo.get("status") != "TODO_ACTIVO_EN_DOM"
    if not snapshot:
        return {"status": "CAPTURA_PENDIENTE", "reason": "NO_RUN_CAPTURE_OR_CAPTURE_LEAD_BELOW_45"}
    catalog = _catalog(target, snapshot)
    now = steps._now_utc()
    if _lead(steps, target, now) < _analysis_min(steps):
        return {"status": "BLOQUEO_OPERATIVO", "reason": "ANALYSIS_LEAD_BELOW_30", "snapshot": snapshot}
    price_status = _price(catalog, steps, target, now, SCREEN_PRICE_AGE)
    offers = [entry for entry in catalog["entries"] if _usable_offer(entry)]
    player_history, league_history = _extend_player_history(root, args, pre, player_history, now)
    player_options, player_coverage, player_sources = link_player_props(offers, player_history, pre, now)
    player_coverage["league_history"] = league_history
    options = _market_options(offers, target, pre, tactical, now, price_status, player_options)
    try:
        unmodeled = _unmodeled_options(offers, options)
    except Exception as exc:  # regla 9: nunca aborta prepare
        print(f"  [WARN] unmodeled_options no calculado para {target['fixture_id']}: {exc}")
        unmodeled = []
    try:  # Paso 4 (docs/PLAN_FLUJO_ANTICIPADO.md): riesgo de rotación del equipo sin XI; nunca aborta
        from bet_engine.markets.lineup_risk import lineup_risk, team_schedule_context

        lineup_fields = {"lineup_status": "PROBABLE",
                         "lineup_risk": lineup_risk(team_schedule_context(pre, _kickoff(steps, target).isoformat()))}
    except Exception as exc:
        print(f"  [WARN] lineup_risk no calculado para {target['fixture_id']}: {exc}")
        lineup_fields = {"lineup_status": "PROBABLE", "lineup_risk": {"level": "DESCONOCIDO", "reasons": ["ERROR_CALCULO"]}}
    event_dir = output / "events" / str(target["fixture_id"])
    steps._prepare_research_inbox(event_dir / "research" / "responses", str(target["bwin_event_id"]))
    path = event_dir / "catalogo.json"
    steps._atomic_json(path, catalog)
    reason = None
    if needs_todo:
        reason = "TODO_VIEW_NOT_VERIFIED" if can_capture else "TODO_REFRESH_LEAD_BELOW_45"
    elif not offers:
        reason = "NO_USABLE_OFFERS_IN_CAPTURE"
    elif not options:
        reason = "NO_STATISTICAL_LINKS_FOR_CAPTURED_MARKETS"
    elif price_status["status"] != "VALID_PREMATCH":
        reason = price_status["status"]
    status = "REVISABLE" if options and price_status["status"] == "VALID_PREMATCH" and not needs_todo else "COBERTURA_LIMITADA"
    dossier = None
    if status == "REVISABLE":
        dossier = _match_dossier(steps, args, event_dir, target, pre, now, options)
        if dossier.get("sufficiency") == "INSUFICIENTE":
            status = "DATOS_INSUFICIENTES"
            reason = "FICHA_INSUFICIENTE: " + "; ".join(dossier.get("reasons") or [])
    return {
        "status": status,
        "reason": reason,
        "match_dossier": dossier,
        "all_markets_view_status": todo.get("status", "TODO_VIEW_NOT_RECORDED"),
        "statistical_position": position, "snapshot": snapshot, "catalog": str(path),
        "statistical_sources": {
            name: {"path": str(source), "sha256": steps._sha256_file(source)}
            for name, source in (("preselection", pre_path), ("tactical", tactical_path)) if source
        },
        "football_context": {
            "competition": pre.get("league"), "season": pre.get("season"),
            "referee": pre.get("referee") or target.get("referee"),
            "statistics_cutoff_utc": pre.get("analysis_cutoff_utc"),
            "standings": {side: (pre.get(f"{side}_evidence") or {}).get("standings")
                          for side in ("home", "away")},
        },
        "price_status": price_status, "catalog_coverage": catalog["counts_by_commercial_coverage"],
        "catalog_by_family": catalog["coverage_by_family"],
        "capture_coverage": catalog["capture_coverage"],
        "player_prop_coverage": player_coverage, "player_history_sources": player_sources,
        "priced_and_linked_options": options, "contradictions": tactical.get("contradictions") or [],
        "unmodeled_options": unmodeled,
        **lineup_fields,
    }


def _late_dossier(event_dir):
    """Ficha regenerada después del prepare (p. ej. con tools/ficha_partido.py tras agotar el
    presupuesto API): el lote no la cita, pero el cierre debe leerla igual."""
    md_path, json_path = event_dir / "ficha_partido.md", event_dir / "ficha_partido.json"
    if not md_path.is_file() or not json_path.is_file():
        return {}
    try:
        doc = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {"path_md": str(md_path), "sufficiency": (doc.get("sufficiency") or {}).get("status"),
            "context_flags": doc.get("context_flags") or [], "late": True}


def _adjusted_form(pre, domestic=None):
    """Forma reciente vs temporada ajustada por la fuerza de los rivales (para la ficha). En copa
    (sin tabla de la competición de hoy) usa la tabla de liga de cada equipo (`domestic`, de
    `collect_inputs`, 2026-12-15). Solo la ficha: la tabla del motor (`pre["opponent_strength"]`) no cambia."""
    from bet_engine.modeling.opponent_strength import league_strength_table, team_adjusted_form

    table = pre.get("opponent_strength")
    obs = pre.get("statistical_observations") or {}
    out = {}
    for side in ("home", "away"):
        side_table, source = table, None
        dom = (domestic or {}).get(side) or {}
        if not side_table and dom.get("groups"):
            side_table = league_strength_table([{"league": {"standings": dom["groups"]}}],
                                               dom.get("league_id"), dom.get("season"))
            source = f"LIGA_DOMESTICA: {dom.get('league')}" if side_table else None
        form = team_adjusted_form(obs.get(side) or [], side_table)
        if source:
            form["tabla"] = source
        out[side] = form
    return out


def _match_dossier(steps, args, event_dir, target, pre, now, options=None):
    """Ficha profunda del partido (bet_engine/context/match_dossier.py): historial con eventos,
    alineaciones, estadísticas y jugadores, más clasificación, bajas y cruces directos.
    Con --confirm-external usa la API (presupuesto --deep-api-calls compartido por el lote);
    sin él, solo caché. Nunca aborta prepare: si falla, la ficha queda NO_DISPONIBLE y el
    partido sigue REVISABLE con ese aviso (no se descarta por un fallo de recolección)."""
    from bet_engine.context.match_dossier import build_dossier, collect_inputs, render_markdown

    client = getattr(args, "_dossier_client", None)
    if client is None:
        return {"status": "NO_DISPONIBLE", "reason": "SIN_CLIENTE_API"}
    ident = {
        "fixture_id": target["fixture_id"], "kickoff_utc": _kickoff(steps, target).isoformat(),
        "home": target.get("home"), "away": target.get("away"),
        "home_id": pre.get("home_id"), "away_id": pre.get("away_id"),
        "league_id": pre.get("league_id"), "season": pre.get("season"), "league": pre.get("league"),
        "bwin_event_id": target.get("bwin_event_id"),
    }
    if not ident["home_id"] or not ident["away_id"]:
        return {"status": "NO_DISPONIBLE", "reason": "SIN_IDS_DE_EQUIPO_EN_PRESELECCION"}
    try:
        inputs = collect_inputs(client, ident, history=getattr(args, "dossier_history", 20),
                                cutoff=now, live=not client.offline)
        if not inputs["rows_by_id"] or not any(inputs["history_ids"].values()):
            statuses = inputs.get("request_statuses") or {}
            failed = any(statuses.get(k) for k in ("BUDGET_EXHAUSTED", "CACHE_MISS_OFFLINE", "ERROR"))
            return {"status": "RECOLECCION_INCOMPLETA" if failed else "NO_DISPONIBLE",
                    "reason": ("PRESUPUESTO_O_RED: repite la ficha con tools/ficha_partido.py --confirm-external"
                               if failed else "SIN_HISTORIAL_RECUPERADO"),
                    "request_statuses": statuses}
        dossier = build_dossier(ident, inputs["rows_by_id"], inputs["history_ids"],
                                standings=inputs["standings"], injuries=inputs["injuries"],
                                domestic_standings=inputs.get("domestic_standings"),
                                h2h_rows=inputs["h2h_rows"], target_row=inputs["target_row"],
                                history_cap=getattr(args, "dossier_history", 20), now_utc=now.isoformat(),
                                prop_options=options)
        dossier["forma_ajustada_por_rival"] = _adjusted_form(pre, inputs.get("domestic_standings"))
    except Exception as exc:  # noqa: BLE001 - regla 9: nunca aborta prepare
        print(f"  [WARN] ficha del partido {target['fixture_id']} no generada: {exc}")
        return {"status": "NO_DISPONIBLE", "reason": f"ERROR: {type(exc).__name__}: {exc}"}
    json_path = event_dir / "ficha_partido.json"
    md_path = event_dir / "ficha_partido.md"
    event_dir.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(dossier, ensure_ascii=False, indent=1), encoding="utf-8")
    import bookmakers

    md_path.write_text(bookmakers.localize_text(render_markdown(dossier), bookmakers.casa_for_path(md_path)),
                       encoding="utf-8")
    suff = dossier["sufficiency"]
    sufficiency = suff["status"]
    statuses = inputs.get("request_statuses") or {}
    incomplete = any(statuses.get(k) for k in ("CACHE_MISS_OFFLINE", "BUDGET_EXHAUSTED", "ERROR"))
    if sufficiency == "INSUFICIENTE" and incomplete:
        # Datos escasos por culpa de la recolección (sin caché, presupuesto o error), no del partido:
        # no se descarta; se avisa para repetir con --confirm-external o más --deep-api-calls.
        sufficiency = "RECOLECCION_INCOMPLETA"
    return {"status": "GENERADA", "path_md": str(md_path), "path_json": str(json_path),
            "sha256_md": hashlib.sha256(md_path.read_bytes()).hexdigest(),
            "sufficiency": sufficiency, "reasons": suff["reasons"], "counts": suff["counts"],
            "context_flags": dossier["context_flags"],
            "collector_status": inputs.get("collector_status"),
            "pending_historical_detail": inputs.get("pending_historical_detail")}


def _main_goals_overround(row):
    """Margen de la casa en la línea principal de goles FT (2,5): menor margen, precio más afinable."""
    odds = {}
    for opt in row.get("priced_and_linked_options") or []:
        if opt.get("market_family") == "GOALS_FT" and opt.get("canonical_key") in ("over_2_5_goals", "under_2_5_goals"):
            try:
                odds[opt["canonical_key"]] = float(opt["odd"])
            except (TypeError, ValueError, KeyError):
                pass
    if len(odds) == 2:
        return round(sum(1 / o for o in odds.values()) - 1, 4)
    return None


def _analysis_interest(row):
    """Interés analítico del partido (orden del lote y del encargo): NO es predecibilidad. Premia
    poder razonar (suficiencia de la ficha), señales de contexto que el precio puede no recoger
    (altitud, cambio de técnico, bajas de habituales, descanso), margen bajo de la casa y que el
    motor ya vea alguna opción autorizada. Transparente y aditivo; nunca autoriza nada."""
    dossier = row.get("match_dossier") or {}
    suff = {"SUFICIENTE": 3.0, "LIMITADA": 1.5, "LIMITADA_SOLO_RESULTADOS": 1.0}.get(dossier.get("sufficiency"), 0.0)
    flags = dossier.get("context_flags") or []
    # «HABITUALES_EN_DUDA» salió de «BAJAS_DE_HABITUALES» el 2027-01-01: cuentan una sola vez por equipo, como antes.
    flags = [f for f in flags if "_HABITUALES_EN_DUDA" not in f
             or not any(g.startswith(f.split("_")[0] + "_BAJAS_DE_HABITUALES") for g in flags)]
    info = min(3, sum(1 for f in flags if any(k in f.split(":")[0] for k in (
        "HABITUALES_EN_DUDA", "ALTITUD", "CAMBIO_DE_ENTRENADOR", "BAJAS_DE_HABITUALES", "DESCANSO_CORTO", "CONGESTION", "CRUCES_SEGUIDOS"))))
    overround = _main_goals_overround(row)
    margin = 0.0 if overround is None else max(0.0, min(2.0, (0.10 - overround) * 40))
    options = row.get("priced_and_linked_options") or []
    authorized = any((o.get("quant_policy") or {}).get("bet_authorized") for o in options)
    components = {"suficiencia": suff, "senales_contexto": float(info), "margen_casa": round(margin, 2),
                  "opcion_autorizada_motor": 1.0 if authorized else 0.0}
    return {"score": round(sum(components.values()), 2), "components": components,
            "main_goals_overround": overround,
            "note": "Orden de interés para analizar, no probabilidad de acierto ni autorización de stake."}


def _fetch_half_stats(root, args, history_ids, n_members, output) -> None:
    """Estadísticas por mitad (P8 fase 3): primero los partidos jugados del ledger con mercados de
    mitad (para liquidar), después el historial de los equipos del lote (para el reparto por equipo).
    Nunca aborta prepare."""
    if not args.confirm_external:
        return
    requested = getattr(args, "half_stats_calls", None)
    budget = (HALF_STATS_CALLS_PER_FIXTURE * n_members + HALF_STATS_SETTLE_CALLS if requested is None
              else max(0, int(requested)))
    if budget <= 0:
        return
    try:
        from datetime import datetime, timezone

        from bet_engine.acquisition.deep_api import api_client
        from bet_engine.ledger import half_stats, store
        from tools.fetch_half_stats import ledger_targets

        db_path = store.default_db_path(root)
        half_stats.ingest_cache(root / "outputs", db_path)
        have = half_stats.have_fixtures(db_path)
        played, _ = ledger_targets(db_path, datetime.now(timezone.utc))
        queue = played[:HALF_STATS_SETTLE_CALLS] + [f for f in sorted(history_ids) if f not in have and f not in played]
        if not queue:
            return
        with api_client(root, confirm_external=True, max_calls=budget,
                        journal_path=output / "api_estadisticas_mitad.jsonl") as client:
            res = half_stats.fetch_half_stats(client, queue, db_path)
        print(f"  [mitades] {res['llamadas_nuevas']} llamadas · con mitades {len(res['con_mitades'])} · "
              f"sin mitades {len(res['sin_mitades'])} · errores {len(res['errores'])} (presupuesto {budget})")
    except Exception as exc:  # noqa: BLE001 - nunca aborta prepare
        print(f"  [WARN] estadísticas por mitad no descargadas: {exc}")


def _fetch_pending_final_scores(root, client):
    """Marcadores finales de partidos ya jugados con observaciones del ledger sin liquidar
    (lotes de 20 por llamada). Sin esto el ledger nunca mide si el sistema acierta."""
    try:
        from bet_engine.ledger import paper_settlement, store

        db_path = store.default_db_path(root)
        pending = paper_settlement.pending_fixture_ids(db_path, outputs_root=root / "outputs")
        if pending:
            res = paper_settlement.fetch_final_scores(client, pending, outputs_root=root / "outputs")
            settled = paper_settlement.settle_paper_observations(db_path, outputs_root=root / "outputs")
            print(f"  [ledger] marcadores finales: {res.get('written', 0)} nuevos de {len(pending)} pendientes · "
                  f"liquidadas {settled.get('settled', 0)} opciones paper")
    except Exception as exc:  # noqa: BLE001 - nunca aborta prepare
        print(f"  [WARN] liquidación paper no ejecutada: {exc}")


def _market_review_rules(*, value_frozen=False):
    return [
        "Inventaría todas las familias de los catálogos. Usa priced_and_linked_options como cruce estadístico, "
        "y revisa las cuotas del catálogo que quedaron fuera del cruce. Resume por familia con recuentos y exclusiones.",
        "Dentro de tarjetas y córners distingue total, equipo, ambos equipos con umbral individual, quién recibe o consigue más, "
        "primera parte, segunda parte y jugador. Aplica el mismo control de periodo, alcance y liquidación a tiros, faltas y otros mercados.",
        "Indica si cada familia está solo capturada, enlazada con evidencia descriptiva, sin datos del periodo, "
        "pendiente de liquidación o respaldada por un modelo acreditado. Registra qué dato falta en cada caso.",
        "Para cada candidato, empieza por la mejor explicación futbolística a favor y busca evidencia fechada que la refuerce.",
        "Cuando el histórico lo permita, contrasta forma reciente con muestras de 10 y 20 partidos. Separa liga, localía, "
        "periodo y etapa del entrenador. Usa 30 solo si están disponibles y siguen siendo comparables. Indica n válido y datos ausentes. "
        "Usa las agregaciones ya calculadas en `ficha_partido.md` (misma sede, solo liga, solo entrenador actual, por fuerza del "
        "rival, contra rivales de perfil parecido) en lugar de recalcular medias globales.",
        "Indica qué cambio concreto de XI, rol o precio cambiaría el análisis. Un vínculo indirecto equipo→total requiere justificar la contribución del rival.",
        "En cada candidato escribe requires_confirmed_xi como booleano. Usa false si la tesis se sostiene con las "
        "variantes plausibles de XI y true si depende de una titularidad, un rol, minutos o una estructura aún por "
        "confirmar; explica el XI probable y sus variantes en lineup_condition. Desde 2026-12-08 el flag ya no aparta "
        "a un mercado colectivo del cierre sin XI: el cierre decide con el XI probable (picks tempranos, antes de que "
        "la cuota se ajuste) y el refresh de T-75 solo puede vetar si el XI real rompe la tesis. Los props de jugador "
        "tampoco esperan al XI desde 2026-12-13 (si el jugador no es titular la casa anula la apuesta): se deciden con el titular probable. "
        "**Antes de elegir un prop mira su rol: el motor no sabe si hoy juega más atrás o más adelante que su historial (Højbjerg, pivote, con «2+ tiros»); el cierre lo comprobará con el XI y vetará un rol adverso.** "
        "**Antes de elegir un prop mira su `perfil_minutos` (numeros_preseleccion): solo un `TITULAR_SOLIDO` (titular fijo que suele completar el partido) es candidato; "
        "ROTATIVO, SUPLENTE, TITULAR_CON_RELEVOS o MUESTRA_CORTA no, y explica en case_for si es capitán o pieza intocable.**",
        "Compara el precio con una estimación acreditada para el mismo contrato. Usa 1/cuota como umbral bruto en contratos binarios sin devolución.",
        "Revisa `quant_policy` en cada opción: prioriza contratos con `bet_authorized = true` o `CANDIDATO_PROP_PENDIENTE_XI` (`GOALS_FT` con n>=12 y EV>=+5%, "
        "y `PLAYER_PROPS` de tiros/faltas con muestra titular). Descarta opciones con `leak_guard_blocked = true` (Córners UNDER con n<14, 1ª parte con muestra corta), "
        "salvo las familias de resultado (1X2, DNB, DC, hándicap, descanso/final, resultado al minuto, margen...) "
        "frenadas solo por el cruce entre ligas sin Elo: su ancla es el precio sin margen y siguen valiendo para "
        "PICK_LLM, pero la `p_model` del motor y su EV NO son señal (`aviso_motor` en `numeros_preseleccion`; en el "
        "lote 2026-12-08 el motor daba 47 % al Bayern en el 1X2 frente al 79 % del mercado). No elijas un candidato "
        "por su divergencia motor-precio en esas familias. No repitas dos contratos del mismo `correlation_axis` en un mismo partido.",
        "Trata diagnostic_uncalibrated y card_review como exploratorios. Distingue amarillas de API-Football de tarjetas liquidadas en Bwin.",
        "Para props de jugador, revisa player_prop_coverage y player_evidence. Coteja identidad, competición, minutos, "
        "titularidad histórica, posición, muestra válida y ausencias de datos para el umbral exacto. "
        "Un 2+ incluye exactamente 2. Amarillas es una referencia parcial para recibir una tarjeta.",
        "Relaciona el prop con el rival y el papel previsto del jugador. Indica la condición de XI, rol y exposición "
        "que lo mantendría como hipótesis, y qué lo descartaría. Un resultado histórico del tipo 4 de 6 es descriptivo. "
        "Los props enlazados solo se pueden incluir como prefinalistas exploratorios mientras falte acreditar "
        "la liquidación o la estimación probabilística.",
        "Selecciona hasta tres prefinalistas y un suplente del cruce cuando proceda, como máximo UN candidato por partido "
        "(si dos mercados del mismo partido compiten, elige el mejor y explica el otro en `case_for`); en lotes grandes, además, "
        "los `extra` que permita el formato de salida. Cada candidato lleva "
        "`research_need`: OBLIGATORIA si la tesis depende de algo táctico o cualitativo que ni la ficha ni los datos responden "
        "(entrenador, bajas, motivación, rol real); OPCIONAL si está calibrada pero hay una pregunta de contexto concreta; "
        "NO_NECESARIA si la familia está calibrada y la ficha con los datos basta. La etiqueta nace del análisis de este "
        "candidato, no de una plantilla: añade `research_reason` (1–2 frases, máx. 400 caracteres) con la PREGUNTA concreta que "
        "la ficha y los datos no responden y cuánta profundidad pide (p. ej. «¿Quién sustituye al lateral lesionado y cambia "
        "el sistema? Pide scouting profundo de ambos equipos»); en NO_NECESARIA di por qué la ficha basta. Reglas: OBLIGATORIA "
        "= Gemini Deep Research (o en su defecto otra IA), OPCIONAL = cualquier IA con búsqueda, NO_NECESARIA = sin búsqueda "
        "(se acepta informe si existe). Usa solo fixture_id y selection_id de priced_and_linked_options "
        "en fixtures REVISABLE (un fixture DATOS_INSUFICIENTES nunca aporta prefinalistas). Las demás cuotas quedan en el inventario. "
        "Reserva PICK, NO BET y stake para el cierre.",
        "En cada candidato añade `evidence_refs`: lista de textos que identifiquen los partidos o señales de la ficha que "
        "sostienen la tesis (p. ej. \"2026-11-22 vs Sport Huancayo (A, 3259 m) 1-4\" o \"CAMBIO_DE_ENTRENADOR\"). Una "
        "afirmación sin referencia verificable en la ficha, el catálogo o el TXT no cuenta como argumento.",
        "No te limites a `prefinalistas_quant_auto.json`: puedes elegir cualquier opción del cruce (goles, córners, tarjetas, 1ª/2ª parte, "
        "hándicap, resultado, props…). Las que el motor no preseleccionó entran como exploratorias (marca `exploratory: true` y "
        "explica el motivo en `exploratory_reason`): se investigan y refrescan. " + _stake_reach_note(value_frozen=value_frozen),
        "En `revision_mercados.md` incluye una tabla 'Mejor opción por familia' (goles FT, goles 1ª parte/2ª parte, goles de equipo, "
        "resultado/hándicap, córners, tarjetas, props de jugador): para cada familia, la mejor selección del cruce con su tesis en una "
        "línea y por qué gana o pierde frente a tus prefinalistas. Si eliges solo props o solo una familia, justifica por qué ninguna "
        "otra familia ofrecía una tesis mejor.",
    ]


def _attach_preselection_numbers(row):
    """Ancla y pp para PICK_LLM de cada opción, con la regla del cierre (P2, auditoría del lote
    2026-12-06 16:00). Solo va en lote.json (Fase 2): lote_evidencia.json lo omite."""
    from bet_engine.context.engine_numbers import preselection_numbers

    options = row.get("priced_and_linked_options") or []
    try:
        numbers = preselection_numbers(options)
    except Exception as exc:  # noqa: BLE001 - informativo, nunca aborta prepare
        print(f"  [WARN] {row.get('fixture_id')}: números de preselección no calculados: {exc}")
        return
    refs = _preselection_references(row.get("fixture_id"))
    for option in options:
        if option.get("selection_id") in numbers:
            option["numeros_preseleccion"] = numbers[option["selection_id"]]
            ref = refs.get(option.get("canonical_key") or "")
            odd = option.get("odd")
            if ref and odd:
                p = float(ref["p_fair"])
                option["numeros_preseleccion"]["referencia_externa"] = {
                    "casa": ref["bookmaker"], "p_justa": round(p, 4), "cuota_justa": round(1.0 / p, 3),
                    "ev_bwin_vs_ref": round(float(odd) * p - 1.0, 4), "capturada_utc": ref["captured_at_utc"],
                    "metodo": ref.get("method")}


EXTERNAL_VALUE_MIN_EV = 0.02  # Bwin por encima de la justa de Pinnacle: carril de valor (2026-12-10)


def _preselection_references(fixture_id):
    """Pinnacle (The Odds API) ya capturado en el ledger para este fixture, sin red. Lote 2026-12-08
    20:00: la captura llegó después de la preselección y el analista eligió sin esa señal; si se captura
    antes de `hour-batch-prepare`, cada opción 1X2/goles a 90' la trae en `numeros_preseleccion`."""
    if fixture_id is None:
        return {}
    try:
        from bet_engine.acquisition import odds_api
        from bet_engine.ledger import external_odds, store

        return external_odds.latest_reference(store.default_db_path(), odds_api.load_config(), int(fixture_id))
    except Exception:  # noqa: BLE001 - informativo, nunca aborta prepare
        return {}


def _offered_themes_label(row) -> tuple[list[str], bool]:
    """(temas capturados en el catálogo del partido, si incluye mercados laterales como córners/tarjetas/props)."""
    from bet_engine.context.backup_pick import ALL_THEMES, _themes

    present = set()
    for fam, count in (row.get("catalog_by_family") or {}).items():
        if count:
            present |= _themes(fam)
    if not present:
        for opt in row.get("priced_and_linked_options") or []:
            present |= _themes(opt.get("market_family"), opt.get("selection_id"))
    ordered = [t.lower().replace("_", " ") for t in ALL_THEMES if t in present]
    has_lateral = bool(present & {"CÓRNERS", "TARJETAS", "REMATES", "JUGADOR"})
    return ordered, has_lateral


def _main_pick_preselection_lines(results, per_fixture=6):
    """Encargo, Fase 2 cuando el carril de valor está CONGELADO (auditoría 2026-12-30): la preselección
    elige los partidos que darán mejor Pick Principal (`pick_respaldo`, 1,30+ con franja óptima 1,36–1,75 y
    ancla >= 50 %), mostrando qué temas ofrece la casa en cada partido y diversificando córners, tarjetas,
    resultado, goles y jugador en vez de filtrar por `pp_para_pick_llm`."""
    from bet_engine.context import backup_pick

    lines = [
        "### Selección orientada al Pick Principal (`pick_respaldo`, carril de valor congelado)",
        "El carril de valor (`PICK_LLM`) está **congelado**: lo único que se juega en el cierre es **un Pick Principal "
        "por partido** (`pick_respaldo`: cuota >= 1,30 —franja óptima **1,36–1,75**—, ancla >= 50 %, mercado liquidable "
        "que ni Pinnacle ni el motor fiable contradigan). **No descartes un partido porque pida muchos `pp_para_pick_llm` "
        "ni elijas partidos dudosos solo porque una cuota de 1,95–2,40 quede cerca en puntos.**",
        "Elige los **3 prefinalistas y 1 suplente** (más `extra` en lotes grandes) cuyos partidos tengan **el guion "
        "futbolístico más limpio y mejor oferta de mercados en la casa**: a igualdad de claridad táctica, **prioriza los "
        "partidos donde el catálogo ofrece córners, tarjetas y props de jugador** frente a los que solo traen goles y "
        "1X2, para que el cierre pueda elegir el mercado que mejor exprese el partido sin quedar encerrado en goles.",
        "Si alguna opción tiene `ev_bwin_vs_ref` >= "
        f"{EXTERNAL_VALUE_MIN_EV:+.0%} frente a Pinnacle, sigue saliendo marcada como **VALOR EXTERNO** para medirla en "
        "papel en el cierre.",
    ]
    for row in results:
        if row.get("status") != "REVISABLE":
            continue
        themes, has_lateral = _offered_themes_label(row)
        theme_txt = (", ".join(themes) if themes else "sin desglose") + (
            "" if has_lateral else " ⚠ sin córners/tarjetas/props en catálogo")
        candidates = []
        for option in row.get("priced_and_linked_options") or []:
            nums = option.get("numeros_preseleccion") or {}
            anchor = nums.get("ancla")
            try:
                odd = float(option.get("odd"))
            except (TypeError, ValueError):
                continue
            if anchor is None:
                continue
            ext = nums.get("referencia_externa") or {}
            ext_ev = float(ext["ev_bwin_vs_ref"]) if ext.get("ev_bwin_vs_ref") is not None else None
            external_value = ext_ev is not None and ext_ev >= EXTERNAL_VALUE_MIN_EV
            qp = option.get("quant_policy") or {}
            p_raw = qp.get("p_model_raw") if qp.get("p_model_raw") is not None else qp.get("p_model")
            fila = {
                "selection_id": option.get("selection_id"),
                "familia": option.get("market_family"),
                "canonical_key": option.get("canonical_key"),
                "mercado": option.get("market_header_literal"),
                "seleccion": option.get("selection_literal"),
                "cuota": odd,
                "ancla": {"p": anchor, "fuente": nums.get("fuente")},
                "p_mercado_sin_margen": qp.get("p_market_fair"),
                "p_motor": p_raw,
                "aviso_motor": nums.get("aviso_motor"),
                "referencia_externa": ext if ext else None,
                "requiere_titular": option.get("target_scope") == "PLAYER",
                "perfil_minutos": qp.get("minutes_profile"),
                "perfil_rol": qp.get("role_check"),
            }
            valid_main = not backup_pick.rejection_reasons(fila)
            if not valid_main and not external_value:
                continue
            p_sig, warn = backup_pick.motor_signal(fila)
            motor_gap = (float(p_sig) - float(anchor)) * 100.0 if p_sig is not None else (
                0.0 if str(warn or "").startswith("P_MOTOR_NO_FIABLE_") else -50.0)
            in_opt_band = 1.36 <= odd <= 1.75
            p_ref = float(ext["p_justa"]) if ext.get("p_justa") is not None else None
            pin_backed = p_ref is not None and p_ref >= float(anchor)
            candidates.append((
                (not external_value, not pin_backed, not in_opt_band, -round(motor_gap, 1), -float(anchor)),
                option, nums, p_sig, warn, external_value,
            ))
        candidates.sort(key=lambda t: t[0])
        # Diversificación por tema: máximo 2 filas de GOLES en el resumen del partido para dar visibilidad a
        # córners, tarjetas, resultado y jugador desde la preselección.
        shown, goal_n = [], 0
        for item in candidates:
            if len(shown) >= per_fixture:
                break
            opt_themes = backup_pick._themes(item[1].get("market_family"), item[1].get("selection_id"))
            if "GOLES" in opt_themes and not item[5]:
                if goal_n >= 2:
                    continue
                goal_n += 1
            shown.append(item)
        if not shown:
            lines.append(f"- {row['fixture_id']} {row['home']} – {row['away']} (temas: {theme_txt}): "
                         "ninguna opción apta para Pick Principal (cuota >= 1,30 y ancla >= 50 %).")
            continue
        lines.append(f"- {row['fixture_id']} {row['home']} – {row['away']} · **temas en catálogo: {theme_txt}** · "
                     f"{len(candidates)} opciones aptas a Pick Principal. Mejores por tema:")
        for _, option, nums, p_sig, warn, external_value in shown:
            extra = ""
            if p_sig is not None:
                extra += f" · motor {p_sig * 100:.0f} % ({(p_sig - nums['ancla']) * 100:+.1f} pp)"
            elif str(warn or "").startswith("P_MOTOR_NO_FIABLE_SESGO_GOLES_1P"):
                extra += " · motor sin p fiable (sesgo 1ª parte)"
            elif str(warn or "").startswith("P_MOTOR_NO_FIABLE_GOLES_90"):
                extra += " · motor sin p fiable (goles)"
            elif str(warn or "").startswith("P_MOTOR_NO_FIABLE_"):
                extra += " · motor sin p fiable (fuerza relativa)"
            ref = nums.get("referencia_externa")
            if ref:
                extra += (f" · Pinnacle justa {ref['cuota_justa']} ({float(ref['ev_bwin_vs_ref']) * 100:+.1f} %"
                          + (", VALOR EXTERNO)" if external_value else ")"))
            lines.append(f"  - `{option['selection_id']}` [{option.get('market_family')}] "
                         f"{option.get('market_header_literal')} → {option.get('selection_literal')} @ {option.get('odd')}: "
                         f"ancla {nums['ancla'] * 100:.1f} % ({nums['fuente']}){extra}")
    return lines


def _preselection_reach_lines(results, per_fixture=5, *, value_frozen=False):
    """Encargo, Fase 2: qué puede llegar a apuesta en el cierre y las opciones más cercanas a un
    PICK_LLM por partido (o, con el carril de valor congelado, las mejores opciones a Pick Principal)."""
    if value_frozen:
        return _main_pick_preselection_lines(results, per_fixture=max(per_fixture, 6))
    from bet_engine.context.engine_numbers import (ANCHOR_BLEND_SUFFIX, MIN_CONTEXT_PP_FOR_PICK_LLM,
                                                   PREFERRED_ODD_BAND, PRESELECTION_LIST_MIN_ANCHOR,
                                                   PRESELECTION_MAX_PP, PRESELECTION_MAX_PP_CAP,
                                                   PRESELECTION_MAX_PP_REL, price_anchored_despite_leak,
                                                   preselection_reach)

    lo, hi = PREFERRED_ODD_BAND

    lines = [
        "### Alcance en el cierre (`numeros_preseleccion` en cada opción de lote.json)",
        "Cada opción trae la misma **ancla** que verá el cierre y `pp_para_pick_llm`: los puntos de contexto que el "
        "analista de cierre tendría que justificar con hechos que la cuota no recoge para un PICK_LLM (EV >= +3 %). "
        "Que la familia esté calibrada no basta: el motor casi nunca autoriza stake (`stake_motor_autorizado`).",
        "Regla: un prefinalista sin stake autorizado por el motor debe pedir como mucho `pp_max_preseleccion`: el "
        f"{PRESELECTION_MAX_PP_REL:.0%} del ancla, entre {PRESELECTION_MAX_PP:+.1f} y {PRESELECTION_MAX_PP_CAP:+.1f} pp "
        "(una cuota baja pide más pp absolutos por el margen, pero el mismo salto relativo). "
        f"Referencia de cuotas {lo:.2f}–{hi:.2f} (`en_franja_preferida`): es solo informativa, **no hay restricción de "
        "cuota** (decisión del usuario, 2026-12-13): una cuota de 3,00 es válida si los datos y el análisis la "
        "sostienen. "
        "En `exploratory_reason` di cuántos pp pide y qué hecho concreto, todavía no recogido por la cuota (baja "
        "reciente, rol nuevo, incentivo, descanso, clima, árbitro), podría cubrirlos. Si ningún mercado del partido "
        "queda a tiro, no lo elijas: un NO_BET seguro no merece research ni cierre. `hour-batch-research` y "
        "`hour-batch-refresh` avisan de los prefinalistas fuera de alcance.",
        f"La lista solo muestra anclas >= {PRESELECTION_LIST_MIN_ANCHOR:.0%}: con cuotas altas bastan pocos pp en "
        "términos absolutos, pero un hecho de entrenador no mueve una cola con esa precisión. Un PICK_LLM pide siempre "
        f"al menos {MIN_CONTEXT_PP_FOR_PICK_LLM:+.1f} pp de contexto fuera de precio, aunque el ancla ya llegue a EV "
        ">= +3 % (`pp_hasta_ev_minimo` <= 0): con una fuente `+DATOS` esa ventaja sale solo del empuje de datos de "
        "una familia sin calibrar, que en el ledger no mejora al precio sin margen.",
        "Si el partido tiene captura de Pinnacle (The Odds API) anterior a este prepare, las opciones 1X2 y goles a 90' "
        "traen `referencia_externa` en `numeros_preseleccion`: `ev_bwin_vs_ref` es lo que Bwin paga por encima (+) o "
        "por debajo (−) del precio justo de Pinnacle. Con −5 % o peor el mercado afilado no ve ese lado; >= +2 % es "
        "valor externo, independiente del motor, y merece prioridad. Es precio, no contexto. Para que llegue aquí, "
        "captura Pinnacle antes de `hour-batch-prepare`.",
        "**Carril de valor frente a Pinnacle (decisión del usuario, 2026-12-10).** Es la única señal que ha batido "
        "al cierre en todos los casos medidos (CLV positivo 9/9). Las opciones con `ev_bwin_vs_ref` >= "
        f"{EXTERNAL_VALUE_MIN_EV:+.0%} salen **primero** en la lista de cada partido, aunque su cuota sea alta o no "
        "lleguen a PICK_LLM: elige al menos una como prefinalista si existe, salvo motivo futbolístico concreto en "
        "contra (dilo en el 'Por qué no'). El cierre no tiene que encontrarle contexto propio: solo vetarla si el "
        "partido la desmonta. `tools/odds_api_cli.py value-report` mide el carril.",
    ]
    for row in results:
        if row.get("status") != "REVISABLE":
            continue
        ranked = []
        for option in row.get("priced_and_linked_options") or []:
            nums = option.get("numeros_preseleccion") or {}
            if nums.get("pp_para_pick_llm") is None and not nums.get("stake_motor_autorizado"):
                continue
            qp = option.get("quant_policy") or {}
            if qp.get("leak_guard_blocked") and not price_anchored_despite_leak(option.get("market_family"), qp):
                continue
            ext = nums.get("referencia_externa") or {}
            external_value = ext.get("ev_bwin_vs_ref") is not None and float(ext["ev_bwin_vs_ref"]) >= EXTERNAL_VALUE_MIN_EV
            if ((nums.get("ancla") or 0.0) < PRESELECTION_LIST_MIN_ANCHOR and not nums.get("stake_motor_autorizado")
                    and not external_value):
                continue
            gap = nums.get("pp_hasta_ev_minimo")
            pp = gap if gap is not None else (nums.get("pp_para_pick_llm") or 0.0)
            # Orden: stake del motor, a tiro, franja preferida, y dentro de cada grupo el hueco relativo al ancla
            # (en pp absolutos las cuotas bajas siempre salían las últimas).
            rel = pp / max(float(nums.get("ancla") or 0.0), 0.01)
            # Carril de valor frente a Pinnacle (2026-12-10): primero, aunque la cuota sea alta o no llegue a PICK_LLM.
            ranked.append(((not external_value, not nums.get("stake_motor_autorizado"), preselection_reach(nums) is not None,
                            rel),
                           pp, option, nums))
        ranked.sort(key=lambda t: t[0])
        if not ranked:
            lines.append(f"- {row['fixture_id']} {row['home']} – {row['away']}: ninguna opción con PICK_LLM posible "
                         f"y ancla >= {PRESELECTION_LIST_MIN_ANCHOR:.0%}.")
            continue
        within = sum(1 for _, pp, _, nums in ranked if preselection_reach(nums) is None)
        in_band = sum(1 for _, _, _, nums in ranked if preselection_reach(nums) is None and nums.get("en_franja_preferida"))
        lines.append(f"- {row['fixture_id']} {row['home']} – {row['away']}: {within} opciones a tiro con ancla "
                     f">= {PRESELECTION_LIST_MIN_ANCHOR:.0%} (<= `pp_max_preseleccion` o con stake del motor), "
                     f"{in_band} entre {lo:.2f} y {hi:.2f}. Las más cercanas:")
        for _, pp, option, nums in ranked[:per_fixture]:
            stake = " · stake del motor AUTORIZADO" if nums.get("stake_motor_autorizado") else ""
            if nums.get("pp_max_preseleccion") is not None and preselection_reach(nums) is not None:
                stake += f" · pide más de {nums['pp_max_preseleccion']:+.1f} pp"
            if pp <= 0 and str(nums.get("fuente") or "").endswith(ANCHOR_BLEND_SUFFIX):
                stake += " · ventaja solo por datos sin calibrar"
            ref = nums.get("referencia_externa")
            if ref:
                stake += (f" · Pinnacle: Bwin {float(ref['ev_bwin_vs_ref']) * 100:+.1f} % frente a su justa"
                          + (" (VALOR EXTERNO: carril propio)" if float(ref["ev_bwin_vs_ref"]) >= EXTERNAL_VALUE_MIN_EV
                             else ""))
            if nums.get("aviso_motor"):
                stake += " · p del motor NO fiable (entre ligas sin Elo): ancla = precio, el contexto de fuerza lo pones tú"
            lines.append(f"  - `{option['selection_id']}` {option.get('market_header_literal')} → "
                         f"{option.get('selection_literal')} @ {option.get('odd')}: ancla {nums['ancla'] * 100:.1f} % "
                         f"({nums['fuente']}) · faltan {pp:+.1f} pp{stake}")
    return lines


def _competition_of(row):
    return (row.get("football_context") or {}).get("competition") or row.get("league") or row.get("competition")


def _research_scouting_lines(row):
    from bet_engine.context.tactical_method import research_scouting_lines

    return research_scouting_lines(row.get("home") or "local", row.get("away") or "visitante", _competition_of(row))


def _closing_method_lines(row):
    from bet_engine.context.tactical_method import closing_method_lines

    return closing_method_lines(row.get("home") or "local", row.get("away") or "visitante", _competition_of(row))


def _research_contrast_lines(path):
    """Avisos del contraste automático informe–ficha (`research_check`); sin red y sin poder romper el refresh."""
    from bet_engine.context import research_check

    try:
        return research_check.brief_lines(research_check.review(Path(path)))
    except Exception as exc:  # noqa: BLE001
        return [f"  - **Contraste automático:** falló ({type(exc).__name__}). Comprueba tú los datos del informe."]


def _backup_pick_instruction():
    from bet_engine.context.backup_pick import INSTRUCTION

    return INSTRUCTION


def _stake_reach_note(*, value_frozen=False):
    """Qué familias pueden recibir stake del motor hoy (o pauta del Pick Principal si el carril de valor está congelado)."""
    if value_frozen:
        return ("El carril de valor (`PICK_LLM` y stake del motor) está congelado: en el cierre se decide un único "
                "**Pick Principal (`pick_respaldo`, cuota >= 1,30 —franja óptima 1,36–1,75— y ancla >= 50 %)**. "
                "Elige los partidos del lote con guion más sólido y catálogo más completo (córners, tarjetas, "
                "resultado, goles y jugador), usando el candidato como tesis conductora para el research y el cierre.")
    from bet_engine.markets.calibration_accreditation import artifact_scopes

    scopes = artifact_scopes()
    reach = ", ".join(f"{fam} ({ctype})" for fam, ctype in scopes) or "ninguna"
    return (f"Solo pueden recibir stake del motor las familias con calibración: {reach}, y aun así solo si "
            "superan el EV mínimo. Cualquier otro candidato saldrá del refresh con stake 0: el analista de cierre "
            "solo podrá descartarlo, dejarlo en papel o hacer un PICK_LLM a unidad fija si el contexto de "
            "entrenador justifica los puntos que el motor no ve. Elígelo solo si tu tesis aporta ese contexto.")


_QUANT_OPTION_FIELDS = ("accredited_p_model", "model_evidence", "quant_policy", "numeros_preseleccion")


def _evidence_only_option(option):
    """Copia de una opción de mercado sin EV/p_model/quant_policy del motor (hallazgo 9,
    auditoría 2026-12-02): evita que el analista ancle su tesis futbolística a la cifra
    cuantitativa antes de formularla, igual que ya se hace en el brief de cierre
    (anchoring_guard=FREE_OF_SHADOW_AND_EXECUTION_TICKET_VERDICTS)."""
    return {k: v for k, v in option.items() if k not in _QUANT_OPTION_FIELDS}


def _evidence_only_packet(packet):
    rows = []
    for row in packet["fixtures"]:
        row_copy = dict(row)
        options = row.get("priced_and_linked_options")
        if options:
            row_copy["priced_and_linked_options"] = [_evidence_only_option(o) for o in options]
        # Las opciones sin modelo quedan en lote.json y en el catálogo; aquí solo su recuento,
        # para no gastar el contexto del analista en mercados que no pueden recibir stake.
        unmodeled = row_copy.pop("unmodeled_options", None)
        if unmodeled is not None:
            row_copy["unmodeled_options_count"] = len(unmodeled)
        rows.append(row_copy)
    return {**packet, "fixtures": rows}


def _valuable_market_families(packet):
    """Familias con p_model propio del motor en este lote vs. las que solo pueden quedar
    como exploratorias (hallazgo 9): evita que el analista proponga candidatos que nunca
    podrán recibir una estimación cuantitativa."""
    valued, seen = set(), set()
    for row in packet["fixtures"]:
        if row.get("status") != "REVISABLE":
            continue
        for opt in row.get("priced_and_linked_options") or []:
            fam = opt.get("market_family")
            if not fam:
                continue
            seen.add(fam)
            if (opt.get("quant_policy") or {}).get("p_model") is not None:
                valued.add(fam)
    return sorted(valued), sorted(seen - valued)


def _export_gemini(steps, output, packet, response):
    """A portable inventory without workstation paths, with a row for every quote."""
    fields = ("selection_id", "market_header_literal", "selection_literal", "odd", "market_family", "temporal_scope",
              "target_scope", "target_entity", "direction", "line", "settlement_status", "verdict", "contract_id")
    fixtures = []
    for row in packet["fixtures"]:
        exported = {k: row[k] for k in ("fixture_id", "bwin_event_id", "home", "away", "kickoff_madrid", "status",
                    "reason", "catalog_by_family", "football_context", "priced_and_linked_options", "contradictions",
                    "all_markets_view_status", "player_prop_coverage") if k in row}
        if row.get("catalog"):
            catalog = steps._read_json(Path(row["catalog"]))
            exported["captured_at_utc"] = catalog["captured_at_utc"]
            exported["source_sha256"] = catalog["source_txt_sha256"]
            exported["quotes"] = [[entry.get(key) for key in fields] for entry in catalog["entries"]]
        fixtures.append(exported)
    inventory = output / "mercados_gemini.json"
    steps._atomic_json(inventory, {"packet_id": packet["packet_id"], "hour_madrid": packet["hour_madrid"],
                                  "quote_columns": fields, "fixtures": fixtures})
    from bet_engine.ledger import flow_lanes

    frozen = flow_lanes.value_frozen(packet.get("created_at_utc"))
    prompt = output / "encargo_gemini.md"
    _write_markdown(prompt, [
        "# Revisión comercial del lote en Gemini", "",
        "Lee el archivo adjunto mercados_gemini.json. Cada fila de quotes usa el orden de quote_columns.",
        *_market_review_rules(value_frozen=frozen),
        "Devuelve primero un inventario resumido por familia y después un bloque JSON separado con los prefinalistas.",
        "Incluye en cada candidato fixture_id, selection_id, role (prefinalist o reserve), case_for, lineup_condition, requires_confirmed_xi y watch_players (opcional).",
        f'Formato raíz {json.dumps({"packet_id": packet["packet_id"], "candidates": [], "analista": "gemini_carbon"})}',
    ])
    print(f"  inventario_gemini: {inventory}")
    print(f"  prompt_gemini: {prompt}")
    print(f"  guarda el bloque JSON de Gemini en: {response}")


def _additional_candidates_line(packet):
    """Qué puede añadir el analista tras los 3 prefinalistas y la reserva, según el tamaño del lote."""
    extra = extra_candidates_allowed(packet)
    if extra:
        return (
            f"**Lote grande ({len(packet['fixtures'])} partidos): hasta {extra} candidatos más.** Si tras los tres "
            "prefinalistas y el suplente queda un quinto o un sexto partido **al nivel del cuarto** (empate técnico), "
            "añádelo con `role: \"extra\"` (un candidato por partido) y explica en `case_for` por qué no es peor que el "
            "suplente. Pasa por research, refresh y cierre como los demás. Solo se admite con los tres prefinalistas y el "
            "suplente puestos. No es obligatorio: si el siguiente partido es claramente peor, no lo pongas.")
    return (
        "**Candidatos solo en papel (prueba desde 2026-12-18):** si quedan, tras los tres prefinalistas y el "
        f"suplente, hasta {MAX_PAPER_CANDIDATES} partidos más con una tesis que también cumpla la regla de `pp_max_preseleccion`, "
        "añádelos con `role: \"paper\"` (un candidato por partido, igual que el resto). No reciben research, refresh ni stake: "
        "solo se registran en el ledger para medir si el tope de 3 + 1 deja fuera valor. No rellenes por rellenar: sin tesis propia, no los pongas.")


def _build_auto_quant_shortlist(packet):
    """Genera un prefinalistas_quant_auto.json determinista y libre de fugas (<1s)
    para operar cuando no hay margen horario para esperar DeepSearch o pase LLM de Fase 1.
    Desduplica por (fixture_id, correlation_axis) y limita a 2 ejes independientes por partido.
    """
    pool = []
    for fx in packet.get("fixtures") or []:
        if fx.get("status") != "REVISABLE":
            continue
        fid = fx["fixture_id"]
        for opt in fx.get("priced_and_linked_options") or []:
            qp = opt.get("quant_policy") or {}
            if qp.get("leak_guard_blocked"):
                continue
            is_prop_cand = str(qp.get("status") or "").startswith("CANDIDATO_PROP_PENDIENTE_XI")
            if not (qp.get("bet_authorized") or is_prop_cand):
                continue
            ev = float(qp.get("ev_model") or 0.0)
            stake = float(qp.get("raw_kelly_stake_pct") or qp.get("projected_stake_if_starter_pct") or 0.0)
            if ev < 0.05 or stake <= 0.0:
                continue
            pool.append((round(ev * stake, 6), ev, fx, opt, qp, is_prop_cand))

    pool.sort(key=lambda item: (-item[0], -item[1], item[2]["fixture_id"], item[3]["selection_id"]))
    chosen = []
    seen_axis = set()
    per_fixture_count = defaultdict(int)
    for _, ev, fx, opt, qp, is_prop in pool:
        fid = fx["fixture_id"]
        axis = str(qp.get("correlation_axis") or "OTHER")
        if (fid, axis) in seen_axis or per_fixture_count[fid] >= MAX_CANDIDATES_PER_FIXTURE:
            continue
        seen_axis.add((fid, axis))
        per_fixture_count[fid] += 1
        fair = qp.get("fair_odd")
        min_odd = round(max(1.25, float(fair) * 1.04), 2) if fair else None
        role = "prefinalist" if len(chosen) < 3 else "reserve"
        if is_prop:
            pe = opt.get("player_evidence") or {}
            case_txt = (
                f"[AUTO-QUANT] {opt['market_header_literal']} -> {opt['selection_literal']} @ {opt['odd']} | "
                f"p_model={qp.get('p_model')} (tasa/90 ajustada={qp.get('shrunk_rate_per90')}, "
                f"n_titular={qp.get('starter_sample_n')}, min={qp.get('usable_minutes')}) | "
                f"EV={ev:+.1%} | cuota_justa={fair}."
            )
            cond_txt = (
                f"Exige titularidad oficial confirmada de {opt.get('target_entity')} (ID {pe.get('player_id')}) "
                f"y cuota de cierre no inferior a {min_odd:.2f}." if min_odd else
                f"Exige titularidad oficial confirmada de {opt.get('target_entity')} (ID {pe.get('player_id')})."
            )
            req_xi = True
            watch = [f"{opt.get('target_entity')} ({pe.get('player_id')})"] if pe.get("player_id") else []
        else:
            case_txt = (
                f"[AUTO-QUANT] {opt['market_header_literal']} -> {opt['selection_literal']} @ {opt['odd']} | "
                f"p_model={qp.get('p_model')} vs p_mkt_limpia={qp.get('p_market_fair')} "
                f"(overround={qp.get('market_overround')}, n={qp.get('raw_sample_n')}) | "
                f"EV={ev:+.1%} | cuota_justa={fair}."
            )
            cond_txt = (
                f"Mercado colectivo limpio de fugas; invalidar si la cuota cae por debajo de {min_odd:.2f}."
                if min_odd else "Mercado colectivo limpio de fugas."
            )
            req_xi = False
            watch = []
        cand_obj = {
            "fixture_id": fid,
            "selection_id": opt["selection_id"],
            "role": role,
            "case_for": case_txt,
            "lineup_condition": cond_txt,
            "requires_confirmed_xi": req_xi,
        }
        if min_odd is not None:
            cand_obj["min_odd"] = min_odd
        if watch:
            cand_obj["watch_players"] = watch
        chosen.append(cand_obj)
        if len(chosen) >= MAX_PREFINALISTS:
            break
    return {"packet_id": packet["packet_id"], "candidates": chosen}


def _build_exploratory_tier(packet):
    """Nivel B exploratorio (Paso 4, docs/PLAN_CORRECCION_FLUJO.md): opciones NO autorizadas
    cuyo único motivo de bloqueo es "blando" (`EXPLORATORY_SOFT_BLOCKS`) y que además muestran
    señal cuantitativa suficiente (EV central y conservador positivos, cuota accionable,
    muestra mínima). Es solo registro: nunca se envía a research/refresh/cierre, nunca genera
    stake (`stake_pct` siempre 0.0) y nunca sustituye al Nivel A (`bet_authorized`). Resultado
    determinista: mismo lote, mismo orden y mismos elegidos siempre.
    """
    pool = []
    for fx in packet.get("fixtures") or []:
        if fx.get("status") != "REVISABLE":
            continue
        fid = fx["fixture_id"]
        for opt in fx.get("priced_and_linked_options") or []:
            qp = opt.get("quant_policy") or {}
            if qp.get("bet_authorized") or qp.get("leak_guard_blocked"):
                continue
            reasons = qp.get("blocking_reasons") or []
            prefixes = {str(r).split("(", 1)[0] for r in reasons}
            if not prefixes or not prefixes <= EXPLORATORY_SOFT_BLOCKS:
                continue
            ev = qp.get("ev_model")
            ev_lo = qp.get("ev_conservative_low")
            raw_n = qp.get("raw_sample_n")
            eff_n = qp.get("effective_sample_n")
            try:
                odd = float(opt.get("odd"))
            except (TypeError, ValueError):
                continue
            if (not isinstance(ev, (int, float)) or ev < EXPLORATORY_MIN_EV
                    or not isinstance(ev_lo, (int, float)) or ev_lo <= 0.0
                    or odd > EXPLORATORY_MAX_ODD
                    or not isinstance(raw_n, (int, float)) or not isinstance(eff_n, (int, float))
                    or min(raw_n, eff_n) < EXPLORATORY_MIN_SAMPLE_N):
                continue
            axis = str(qp.get("correlation_axis") or "OTHER")
            pool.append((round(ev, 6), fid, str(opt["selection_id"]), axis, opt, qp))

    pool.sort(key=lambda item: (-item[0], item[1], item[2]))
    chosen = []
    seen_axis = set()
    for ev, fid, sid, axis, opt, qp in pool:
        if (fid, axis) in seen_axis:
            continue
        seen_axis.add((fid, axis))
        chosen.append({
            "fixture_id": fid, "selection_id": sid, "market_family": opt.get("market_family"),
            "canonical_key": opt.get("canonical_key"), "odd": opt.get("odd"),
            "ev_model": qp.get("ev_model"), "ev_conservative_low": qp.get("ev_conservative_low"),
            "correlation_axis": axis, "blocking_reasons": qp.get("blocking_reasons"),
        })
        if len(chosen) >= MAX_EXPLORATORY_CANDIDATES:
            break
    return {"packet_id": packet["packet_id"], "tier": "B", "stake_pct": 0.0, "candidates": chosen}


# Paso 4 (docs/PLAN_FLUJO_ANTICIPADO.md): lista provisional SIN XI oficial. Decisión del usuario
# (2026-12-04): no esperar al XI si eso cuesta cuota. El recorte depende de cuánto dependa el pick de
# la alineación: con riesgo BAJO o MEDIO se apuesta ya a stake completo del motor; sin datos de
# descanso (DESCONOCIDO) se apuesta la mitad o se espera; con ALTO se espera al XI. Vive aquí y no
# en staking_and_policy.py a propósito; nunca supera el stake del motor (monotonía).
PROVISIONAL_STAKE_FACTOR_BY_RISK = {"BAJO": 1.0, "MEDIO": 1.0, "DESCONOCIDO": 0.5}
PROVISIONAL_TIMING_BY_RISK = {"BAJO": "APOSTAR_YA", "MEDIO": "APOSTAR_YA", "DESCONOCIDO": "MITAD_O_ESPERAR_XI"}
PROVISIONAL_PHASE = "PROVISIONAL_SIN_XI"
PROVISIONAL_EXCLUDED_RISK = frozenset({"ALTO"})


def _is_player_prop(option):
    qp = option.get("quant_policy") or {}
    return option.get("target_scope") == "PLAYER" or qp.get("evaluation_lane") == "TACTICAL_PROP_LLM_GATED"


def _provisional_props(packet):
    """Paso 4B: props que el motor ya evaluó (`p_model`), clasificados por perfil de rol. Stake 0
    mientras `PROPS_EXPLORATORY_ONLY` siga en True; nunca se multiplica p_model por p_start."""
    from bet_engine.markets.player_role import prop_role_entry

    props, watch = [], []
    for fx in packet.get("fixtures") or []:
        if fx.get("status") != "REVISABLE":
            continue
        for opt in fx.get("priced_and_linked_options") or []:
            if not _is_player_prop(opt) or (opt.get("quant_policy") or {}).get("p_model") is None:
                continue
            row = {**prop_role_entry({**opt, "fixture_id": fx["fixture_id"]}),
                   "match": f"{fx.get('home')} – {fx.get('away')}", "lineup_status": fx.get("lineup_status", "PROBABLE")}
            level = row["role_profile"]["level"]
            if level == "ESTABLE":
                props.append(row)
            elif level == "ROTA":
                props.append({**row, "flags": [*row["flags"], "ROL_VARIABLE"],
                              "aviso": "Reevaluar con el XI oficial (T-75): el rol o la titularidad varían."})
            else:
                watch.append({**row, "motivo": f"PERFIL_{level}", "aviso": "Reevaluar a T-75 con el XI oficial."})
    order = lambda r: (r["fixture_id"], -(r.get("ev_model_cond") or 0.0), r["selection_id"])  # noqa: E731
    return sorted(props, key=order), sorted(watch, key=order)


def _build_provisional_shortlist(packet, auto_shortlist=None):
    """`prefinalistas_provisionales.json`: Nivel A del motor (cualquier familia autorizada) con el
    riesgo de alineación del equipo y un stake provisional informativo. No altera `quant_policy`
    ni alimenta research/refresh: a T-75 `refresh` re-evalúa con el XI real y manda."""
    auto = auto_shortlist if auto_shortlist is not None else _build_auto_quant_shortlist(packet)
    index = {(fx["fixture_id"], opt["selection_id"]): (fx, opt)
             for fx in packet.get("fixtures") or [] for opt in fx.get("priced_and_linked_options") or []}
    candidates, discarded = [], []
    for cand in auto.get("candidates") or []:
        fx, opt = index.get((cand["fixture_id"], cand["selection_id"]), (None, None))
        if opt is None or _is_player_prop(opt):
            continue  # los props van a props_exploratorios (Paso 4B), con stake 0
        qp = opt.get("quant_policy") or {}
        if not qp.get("bet_authorized"):
            continue
        risk = fx.get("lineup_risk") or {"level": "DESCONOCIDO", "reasons": ["SIN_CALCULO"]}
        stake = float(qp.get("raw_kelly_stake_pct") or 0.0)
        row = {"fixture_id": fx["fixture_id"], "selection_id": opt["selection_id"],
               "match": f"{fx.get('home')} – {fx.get('away')}", "market_family": opt.get("market_family"),
               "market_header_literal": opt.get("market_header_literal"),
               "selection_literal": opt.get("selection_literal"), "odd": opt.get("odd"),
               "phase": PROVISIONAL_PHASE, "lineup_status": fx.get("lineup_status", "PROBABLE"),
               "lineup_risk": risk, "stake_pct_engine": stake}
        level = risk.get("level")
        if level in PROVISIONAL_EXCLUDED_RISK:
            discarded.append({**row, "stake_pct_provisional": 0.0, "timing": "ESPERAR_XI",
                              "motivo": f"LINEUP_RISK_{level}"})
        else:
            factor = PROVISIONAL_STAKE_FACTOR_BY_RISK.get(level, PROVISIONAL_STAKE_FACTOR_BY_RISK["DESCONOCIDO"])
            candidates.append({**row, "stake_pct_provisional": round(stake * factor, 4),
                               "timing": PROVISIONAL_TIMING_BY_RISK.get(level, "MITAD_O_ESPERAR_XI")})
    props, watch = _provisional_props(packet)
    return {"packet_id": packet.get("packet_id"), "phase": PROVISIONAL_PHASE,
            "provisional_stake_factor_by_risk": dict(PROVISIONAL_STAKE_FACTOR_BY_RISK),
            "note": ("Lista informativa sin XI oficial: no alimenta research ni refresh. Una apuesta ya colocada "
                     "conserva su cuota: que la cuota baje después no la invalida (CLV a favor); a T-75 solo se "
                     "decide lo no colocado o un veto por el XI real. Explorar no autoriza stake en familias "
                     "sin modelo."),
            "candidatos": candidates, "descartados": discarded, "props_exploratorios": props, "en_vigilancia": watch}


def _batch_coverage(steps, rows, members, slot, batch_end, last_batch) -> dict:
    """Todo partido de la franja está en el lote o fuera con su motivo (auditoría, 2026-12-25)."""
    inside = {r["fixture_id"] for r in members}
    window, outside = 0, []
    for r in rows:
        if not (r.get("kickoff_utc") or r.get("kickoff_madrid")):
            continue
        at = _kickoff(steps, r).astimezone(steps.trial.TZ)
        if not (slot <= at and (at <= batch_end if last_batch else at < batch_end)):
            continue
        window += 1
        if r["fixture_id"] in inside:
            continue
        state = r.get("identity_state")
        reason = ("NO_PEDIDO (--fixture-id)" if state == "VERIFIED"
                  else f"SIN_ENLACE_CON_LA_CASA ({r.get('reason') or r.get('bwin_state') or state})")
        outside.append({"fixture_id": r["fixture_id"], "partido": f"{r.get('home')} – {r.get('away')}",
                        "liga": r.get("league"), "motivo": reason})
    return {"en_franja": window, "en_lote": len(inside), "fuera": outside}


def prepare(args, steps):
    _set_test_mode(args)
    now = steps._now_utc()
    root, run, slot, folder = _scope(args, steps, now)
    batch_end = _batch_end(run, steps, slot)
    # La ventana original incluye su hora final (inclusive_end): un partido a las 03:00 exactas
    # pertenece al último lote (23:00 en adelante), no cae entre lotes.
    last_batch = batch_end == _window_bounds(run, steps)[1]
    _, major = steps._load_major_doc(run)
    rows = steps._bwin_reconcile_records(run, major, now, min_lead_minutes=0)["all"]
    ranked_path = run / "prospective_trial/tactical/tactical_signal_engine.json"
    ranked = steps._read_json(ranked_path) if ranked_path.is_file() else {}
    pre_path = run / "prospective_trial/enriched/preselection.json"
    rank_matches_history = (ranked.get("sources") or {}).get("preselection_sha256") == steps._sha256_file(pre_path)
    positions = {r["fixture_id"]: r.get("position") for r in ranked.get("statistical_ranking", [])} if rank_matches_history else {}
    members = [
        r for r in rows if r["identity_state"] == "VERIFIED" and (r.get("kickoff_utc") or r.get("kickoff_madrid"))
        and (not args.fixture_id or r["fixture_id"] in args.fixture_id)
        and slot <= _kickoff(steps, r).astimezone(steps.trial.TZ)
        and (_kickoff(steps, r).astimezone(steps.trial.TZ) <= batch_end if last_batch
             else _kickoff(steps, r).astimezone(steps.trial.TZ) < batch_end)
    ]
    if not members:
        raise ValueError("NO_VERIFIED_FIXTURES_IN_HOUR")
    from bet_engine.ledger import code_version
    from bet_engine.markets.calibration_accreditation import expiry_notice

    coverage = _batch_coverage(steps, rows, members, slot, batch_end, last_batch)
    print(f"[hour-batch-prepare] Cobertura: {coverage['en_franja']} partido(s) en la franja = {coverage['en_lote']} en el "
          f"lote + {len(coverage['fuera'])} fuera")
    for x in coverage["fuera"]:
        print(f"  - fuera: {x['partido']} ({x['fixture_id']}) · {x['motivo']}")
    if calibration_notice := expiry_notice(now):
        print(f"[hour-batch-prepare] {calibration_notice}")
    notice = lead_time_notice([_kickoff(steps, r) for r in members], now, "prepare")
    if notice:
        print(f"[hour-batch-prepare] {notice}")
    preselection = steps._read_json(pre_path) if pre_path.is_file() else {}
    member_ids = {target["fixture_id"] for target in members}
    historical_ids = {
        row["fixture_id"] for match in preselection.get("matches") or [] if match["fixture_id"] in member_ids
        for side in ("home", "away") for row in (match.get("statistical_observations") or {}).get(side, [])
        if row.get("fixture_id") is not None and row.get("status") == "FT"
    }
    ranked_sources = (ranked.get("sources") or {}) if rank_matches_history else {}
    player_history = load_player_history(preselection, ranked_sources, historical_ids, now) if historical_ids else {}
    into_packet = getattr(args, "into_packet", None)
    kept_fixtures = []
    if into_packet:
        if not args.fixture_id:
            raise ValueError("INTO_PACKET_REQUIRES_FIXTURE_ID: indica --fixture-id del partido a reintentar")
        packet_id = str(into_packet)
        output = folder / "packets" / packet_id
        if not (output / "lote.json").is_file():
            raise ValueError(f"INTO_PACKET_NOT_FOUND:{output / 'lote.json'}")
        previous = steps._read_json(output / "lote.json")
        retried = {int(f) for f in args.fixture_id}
        kept_fixtures = [f for f in previous.get("fixtures") or [] if int(f["fixture_id"]) not in retried]
        print(f"[hour-batch-prepare] Reintento dentro del lote {packet_id}: {sorted(retried)} "
              f"({len(kept_fixtures)} partidos del lote se conservan)")
    else:
        packet_id = uuid4().hex
        output = folder / "packets" / packet_id
    results = []
    from bet_engine.acquisition.deep_api import api_client

    # P8 fase 3: antes de valorar, estadísticas por mitad del historial (córners/tarjetas por mitad).
    _fetch_half_stats(root, args, historical_ids, len(members), output)
    requested_calls = getattr(args, "deep_api_calls", None)
    # Sin valor explícito, el presupuesto escala con el lote (~9 llamadas por ficha sin caché): con
    # un tope fijo de 40, un lote de 13 partidos dejaba sin ficha a los últimos (2026-12-05).
    deep_calls = (DEEP_API_CALLS_PER_FIXTURE * len(members) if requested_calls is None
                  else max(0, int(requested_calls)))
    with api_client(root, confirm_external=bool(args.confirm_external), max_calls=deep_calls,
                    journal_path=output / "api_ficha_partido.jsonl") as dossier_client:
        args._dossier_client = dossier_client
        for target in sorted(members, key=lambda r: _kickoff(steps, r)):
            reason = None
            try:
                result = _prepare_event(steps, args, root, run, output, target, positions.get(target["fixture_id"]), player_history)
            except (steps.StepError, OSError, ValueError, RuntimeError) as exc:
                reason = str(exc)
                # Bwin retiró el evento (aplazado, cancelado o sin oferta): descartado, no reintentable.
                status = "NO_DISPONIBLE_BWIN" if "BWIN_EVENT_UNAVAILABLE" in reason else "ERROR_REINTENTABLE"
                result = {"status": status, "reason": reason}
            record = {**_target_row(target), **result}
            results.append(record)
            steps._atomic_json(output / "events" / str(target["fixture_id"]) / "estado.json", record)
            dossier = record.get("match_dossier") or {}
            suffix = (f" | ficha {dossier.get('sufficiency') or dossier.get('status')}" if dossier else "")
            print(f"[hour-batch-prepare] {target['fixture_id']} {record['status']}" + (f" | {reason}" if reason else "") + suffix)
        api_stats = dossier_client.statistics()
        print(f"  [ficha_partido] API: {api_stats.get('new_http_calls', 0)} llamadas nuevas, "
              f"{api_stats.get('cache_hits', 0)} desde caché (presupuesto {deep_calls}, "
              f"{'en línea' if not dossier_client.offline else 'solo caché'})")
        if args.confirm_external and not getattr(args, "skip_settle_scores", False):
            _fetch_pending_final_scores(root, dossier_client)
        args._dossier_client = None

    for row in results:
        if row.get("status") == "REVISABLE":
            row["analysis_interest"] = _analysis_interest(row)
            _attach_preselection_numbers(row)
    results.extend(kept_fixtures)
    results.sort(key=lambda row: (
        row["status"] != "REVISABLE",
        -((row.get("analysis_interest") or {}).get("score") or 0.0),
        _option_order(row["priced_and_linked_options"][0])[:4] if row.get("priced_and_linked_options") else (True, 0, True, 0),
        row.get("statistical_position") or float("inf"),
    ))
    packet = {"packet_id": packet_id, "eval_dir": str(run), "hour_madrid": slot.isoformat(),
              "batch_end_madrid": batch_end.isoformat(),
              "created_at_utc": steps._now_utc().isoformat(), "code_version": code_version.current(root),
              "cobertura": coverage, "fixtures": results}
    path = output / "lote.json"
    steps._atomic_json(path, packet)
    evidence_path = output / "lote_evidencia.json"
    steps._atomic_json(evidence_path, _evidence_only_packet(packet))
    valued_families, exploratory_only_families = _valuable_market_families(packet)
    from bet_engine.markets.bias_monitor import check_batch_for_directional_bias

    bias_report = check_batch_for_directional_bias(packet)
    bias_path = output / "sesgo_direccional.json"
    steps._atomic_json(bias_path, bias_report)
    for warn_msg in bias_report["warnings"]:
        print(f"  [WARN] {warn_msg}")
    auto_shortlist_path = output / "prefinalistas_quant_auto.json"
    auto_shortlist = _build_auto_quant_shortlist(packet)
    steps._atomic_json(auto_shortlist_path, auto_shortlist)
    provisional_path = output / "prefinalistas_provisionales.json"
    try:  # regla 9: nunca aborta prepare
        steps._atomic_json(provisional_path, _build_provisional_shortlist(packet, auto_shortlist))
    except Exception as exc:
        print(f"  [WARN] prefinalistas_provisionales no generado: {exc}")
    exploratory_path = output / "exploratorios_paper.json"
    exploratory_tier = _build_exploratory_tier(packet)
    steps._atomic_json(exploratory_path, exploratory_tier)
    if not _TEST_MODE:
        _ledger_sync_prepare(
            run,
            packet,
            auto_shortlist.get("candidates") or [],
            auto_shortlist_path,
            root=root,
            now_utc=now.isoformat(),
            exploratory_candidates=exploratory_tier.get("candidates") or [],
        )
    from bet_engine.ledger import flow_lanes

    value_is_frozen = flow_lanes.value_frozen(packet.get("created_at_utc"))
    prompt = output / "encargo_analista_codex_argon.md"
    response = output / "prefinalistas.json"
    lines = [
        f"# Revisión comercial del lote {slot:%Y-%m-%d %H:%M}–{batch_end:%Y-%m-%d %H:%M} Europe/Madrid", "",
        "## Fase 1 · Evidencia descriptiva (sin EV/p_model del motor)",
        f"Abre `{evidence_path}` y revisa `priced_and_linked_options` de cada fixture `REVISABLE`. Este archivo "
        "no incluye quant_policy ni p_model/EV del motor: fórmate una tesis futbolística para cada candidato "
        "ANTES de ver cualquier cifra cuantitativa, igual que el cierre separa evidencia de veredicto financiero "
        "(anchoring_guard).",
        "Lee los catálogos y contrasta los finalistas con los TXT de cuotas y las fuentes estadísticas locales indicadas abajo. "
        "Coteja identidad, corte, línea, selección y precio en los archivos del partido.",
        "Usa el lote y los snapshots guardados en esta corrida como evidencia. Acota las lecturas al lote y a las filas pertinentes de cada archivo compartido.",
        "",
        "### Lectura de entrenador (antes de mirar mercados)",
        "Para cada fixture REVISABLE abre primero su `ficha_partido.md` (ruta abajo). Es el historial partido a partido "
        "ya cruzado: rival y su puesto actual, sede y altitud, entrenador y sistema de ambos, marcador al descanso y al 60', "
        "minuto de cada gol y roja, xG, tiros, posesión, córners y etiquetas de guion. Razona como el analista de esos "
        "dos equipos, no como un lector de promedios:",
        "1. Cómo juega cada uno HOY: sistema y posesión habituales con el entrenador actual (descarta datos de una etapa "
        "anterior si hubo cambio), qué hace cuando marca primero y cuando encaja primero, en qué tramos marca y encaja.",
        "2. Qué explica cada resultado reciente que uses: un 0-0 con rojas o un 1-4 en altitud no se trasladan tal cual a "
        "otro contexto. Separa el guion (`VENTAJA_TEMPRANA_Y_REPLIEGUE`, `DOMINIO_SIN_PREMIO`, `ROJA_TEMPRANA_*`, `ALTITUD`) "
        "del nivel real (xG, tiros).",
        "3. El cruce de hoy: cómo le fue a cada uno contra rivales de perfil parecido al de hoy, sede, descanso, bajas de "
        "habituales y necesidad (tabla, eliminatoria). Di qué equipo propone y cuál espera, y qué guion es el más probable.",
        "3b. " + KNOCKOUT_GUIDANCE + " Escríbelo en `case_for`; si no conoces el formato, ponlo como pregunta en "
        "`research_reason`.",
        "4. Solo entonces, qué mercado expresa mejor ese guion y si el precio ya lo recoge. Una tesis obvia que cualquiera "
        "ve en la tabla no es ventaja: explica qué sabes que la cuota puede no reflejar.",
        "4b. Bajas de habituales: mira su certeza (CASI_SEGURA sanción/cesión, PROBABLE lesión, DUDA) y los bloques "
        "'Sin <jugador>' de la ficha (equipo con y sin él de titular, y props de sus compañeros con y sin él). Con "
        "MUESTRA_INSUFICIENTE no inventes el efecto: dilo. Pregúntate quién hereda su papel (misma posición o banda) y "
        "qué mercados de segundo orden cambian (tiros o goles/asistencias del heredero, córners por esa banda, goles del "
        "equipo); el mercado principal suele descontar ya una baja conocida. Si la tesis depende del heredero, marca "
        "`requires_confirmed_xi: true` y nombra al heredero en `watch_players`: el cierre decide con el XI probable "
        "y el refresh de T-75 comprueba al heredero con el XI (API o XI manual) para vetar si no juega.",
        "5. Descartar es un resultado válido, pero con motivo futbolístico o de precio (\"la cuota es justa porque…\", "
        "\"el guion probable no favorece ningún mercado ofrecido\"), nunca solo \"falta evidencia\". Si de verdad faltan "
        "datos, la ficha lo dirá en `Suficiencia`. Una ficha LIMITADA es un partido revisable: \"la ficha es corta\" "
        "no es un motivo de descarte; di qué concluyes con lo que sí hay.",
        "5b. Cruces entre ligas distintas (copas y competiciones continentales): lee las **dos tablas** de "
        "'Competición de hoy' para cada equipo, la de esta competición y la de su liga, y la fila 'Solo la competición "
        "de hoy' frente a 'Solo su liga doméstica'. Un colista en Europa puede ir 3.º en su liga y un 8.º europeo "
        "ser 12.º en la suya. El motor no compara fuerza entre ligas (sin Elo), así que esa lectura la pones tú. "
        "Después confróntala con el precio: el puesto en la tabla es el dato más público del partido y la cuota "
        "del favorito ya lo recoge. Solo hay ángulo si la tabla y las filas por competición dicen algo que la "
        "cuota no refleja (p. ej. el favorito concede mucho en su liga, el colista europeo es fuerte en casa, o un "
        "mercado de segundo orden como 1.ª parte, goles por equipo o córners que no sigue al 1X2). En el 'Por qué "
        "no' cita las dos tablas y el precio del favorito.",
        "En `revision_mercados.md` escribe, por fixture REVISABLE, un apartado 'Lectura de entrenador' (4-8 líneas con "
        "referencias a la ficha) y, para cada fixture sin prefinalista, 'Por qué no' en 1-3 líneas.",
        "",
        *_market_review_rules(value_frozen=value_is_frozen),
        "",
        "## Fase 2 · Contraste cuantitativo (después de formular la tesis)",
        f"Abre ahora `{path}` (incluye quant_policy/p_model/EV) solo para verificar o descartar los candidatos que "
        "ya redactaste en la Fase 1. `case_for` no debe repetir ni parafrasear EV, p_model ni cuota justa del "
        "motor: es tu argumento futbolístico independiente, verificable sin esas cifras; usa quant_policy solo "
        "para decidir si el candidato sobrevive, nunca como argumento de la tesis.",
        "Familias con p_model propio del motor en este lote (valorables hoy): "
        + (", ".join(valued_families) or "ninguna")
        + ". Sin estimación propia (solo exploratorias; no gastes contexto en candidatos exclusivos de ellas): "
        + (", ".join(exploratory_only_families) or "ninguna") + ".",
        *_preselection_reach_lines(results, value_frozen=value_is_frozen),
        f"Escribe el resumen de cobertura en `{output / 'revision_mercados.md'}`.",
        f"Escribe directamente `{response}` como JSON sin Markdown. Selecciona de cero a tres prefinalistas "
        "y, si aporta valor, un suplente. Usa los fixture_id y selection_id de lote.json.",
        _additional_candidates_line(packet),
        "Incluye en cada objeto fixture_id, selection_id, role (prefinalist, reserve"
        + (", extra" if extra_candidates_allowed(packet) else " o, solo en papel, paper") + "), case_for, lineup_condition, requires_confirmed_xi, "
        "evidence_refs (lista de textos) y watch_players (opcional, lista de nombres o IDs en texto: **nombres propios de "
        "jugadores tal como salen en la ficha o en el catálogo, p. ej. \"Ricardo Horta\", nunca roles genéricos como "
        "\"Portero titular de X\" o \"Centrales de X\"**, que el refresh no puede comprobar contra el XI). Opcionales: min_odd (número), "
        "exploratory (booleano) y exploratory_reason (texto). No añadas ninguna otra clave: el validador rechaza el archivo entero.",
        f'Formato raíz {json.dumps({"packet_id": packet_id, "candidates": [], "analista": "<tu identificador>"})}',
        "**Firma tu análisis** en la raíz con `\"analista\"`: `gemini_carbon`, `deepseek_api` o `claude_code` "
        "(opcional `\"analista_modelo\"` con el modelo exacto). Se mide quién elige mejores prefinalistas; si lo "
        "escribe Claude Code o se importa desde la consola con el selector, la marca se pone sola.",
        "", "Los mercados ampliados y el inventario completo de cada captura quedan en el catálogo por evento.",
    ]
    for row in results:
        interest = row.get("analysis_interest") or {}
        lines.extend(["", f"## {row['fixture_id']} · {row['home']} – {row['away']}",
                      f"Inicio {row['kickoff_madrid']} · estado {row['status']} · puesto estadístico {row.get('statistical_position') or 'N/D'}"
                      + (f" · interés analítico {interest['score']} {interest['components']}" if interest else "")])
        if row.get("reason"):
            lines.append(f"- {row['reason']}")
        dossier = row.get("match_dossier") or {}
        if dossier.get("path_md"):
            lines.append(f"- **Ficha del partido** `{dossier['path_md']}` · suficiencia {dossier.get('sufficiency')} · "
                         f"SHA-256 `{dossier.get('sha256_md')}`.")
            for flag in dossier.get("context_flags") or []:
                lines.append(f"  - Señal: {flag}")
        elif dossier:
            lines.append(f"- Ficha del partido NO DISPONIBLE ({dossier.get('reason')}): razona solo con lote_evidencia y "
                         "decláralo como limitación.")
        if row.get("catalog"):
            lines.append(f"- Catálogo íntegro `{row['catalog']}`.")
        if row.get("snapshot"):
            price = (row.get("price_status") or {}).get("status", "PENDIENTE")
            snapshot = row["snapshot"]
            lines.append(f"- Cuotas `{snapshot['path']}` · SHA-256 `{snapshot['sha256']}` · UTC {snapshot['captured_at_utc']} · {price}.")
            if snapshot["diagnostics_path"]:
                lines.append(f"- Diagnóstico de captura `{snapshot['diagnostics_path']}`.")
        for name, ref in (row.get("statistical_sources") or {}).items():
            lines.append(f"- {name} `{ref['path']}` · SHA-256 `{ref['sha256']}`.")
        if row.get("player_prop_coverage", {}).get("priced_player_options"):
            lines.append("- Cobertura de props y referencias históricas verificadas en `player_prop_coverage` y `player_history_sources` de este fixture.")
    instruction_file, instruction = _write_agent_prompt(
        prompt, response, lines, instruction_name="instruccion_analista_cuotas.txt")
    print(f"  lote_json: {path}")
    print(f"  lote_evidencia_json: {evidence_path}")
    print(f"  sesgo_direccional_json: {bias_path}")
    print(f"  prefinalistas_quant_auto_json: {auto_shortlist_path}")
    print(f"  prefinalistas_provisionales_json: {provisional_path}")
    print(f"  exploratorios_paper_json: {exploratory_path} ({len(exploratory_tier['candidates'])} candidatos Nivel B)")
    print(f"  prompt_analista_cuotas: {prompt}")
    print(f"  prefinalistas_json: {response}")
    print(f"  archivo_instruccion_analista_cuotas: {instruction_file}")
    if args.export_gemini:
        _export_gemini(steps, output, packet, response)
    print(f"  instruccion_analista_cuotas: {instruction}")
    return 0


def _read_shortlist(steps, run, slot, folder, path, paper_out=None):
    """Lee el shortlist de `--shortlist` (Paso 5, docs/PLAN_CORRECCION_FLUJO.md: el motor es el
    selector por defecto; desde 2026-12-04 el LLM de Fase 1 puede elegir cualquier opción del bloque y
    las que el motor no preseleccionó entran como exploratorias, con el stake decidido en el refresh).

    Si `prefinalistas.json` no existe o no tiene candidatos y el paquete tiene un
    `prefinalistas_quant_auto.json` con candidatos, se usa ese (del motor) en su lugar, avisando
    por consola. Si `prefinalistas.json` sí tiene candidatos y también existe el auto-shortlist,
    solo se aceptan los `(fixture_id, selection_id)` que estén en el auto-shortlist del motor
    (el LLM puede quitar o reordenar roles, nunca añadir uno que el motor no ofreció); un
    candidato bien formado fuera de ese conjunto se descarta con advertencia explícita, pero un
    candidato mal formado sigue fallando la validación de siempre (nunca se lo filtra en
    silencio). Sin `prefinalistas_quant_auto.json` en el paquete (p.ej. paquetes sintéticos de
    prueba), el comportamiento es exactamente el de antes de este paso.
    """
    resolved = path.expanduser().resolve()
    auto_path = resolved.parent / "prefinalistas_quant_auto.json"
    auto_keys = None
    if auto_path.is_file():
        try:
            auto_doc = json.loads(auto_path.read_bytes().decode("utf-8-sig"))
        except ValueError:
            auto_doc = None
        if isinstance(auto_doc, dict) and isinstance(auto_doc.get("candidates"), list):
            auto_keys = {
                (c.get("fixture_id"), c.get("selection_id"))
                for c in auto_doc["candidates"] if isinstance(c, dict)
            }

    raw = resolved.read_bytes() if resolved.is_file() else None
    if raw is not None:
        try:
            probe = json.loads(raw.decode("utf-8-sig"))
        except ValueError:
            probe = None
        if isinstance(probe, dict) and not probe.get("candidates") and auto_keys:
            print(f"[hour-batch] {resolved} sin candidatos; se usa el shortlist del motor "
                  f"{auto_path} (Paso 5, selector por defecto).")
            resolved, raw = auto_path, auto_path.read_bytes()
    elif auto_keys:
        print(f"[hour-batch] {resolved} no existe; se usa el shortlist del motor "
              f"{auto_path} (Paso 5, selector por defecto).")
        resolved, raw = auto_path, auto_path.read_bytes()

    if raw is None or not resolved.is_file():
        kind = "DIRECTORY" if resolved.is_dir() else "MISSING"
        raise ValueError(
            f"HOUR_SHORTLIST_FILE_REQUIRED:{kind}:{resolved} "
            "(--shortlist debe apuntar al archivo prefinalistas.json, no al directorio del paquete)"
        )
    response = json.loads(raw.decode("utf-8-sig"))
    # Además de packet_id y candidates, solo la marca de analista (2026-12-14, `analyst_mark`).
    from bet_engine.analytics.analyst_mark import SHORTLIST_KEYS

    if (not isinstance(response, dict) or not {"packet_id", "candidates"} <= set(response)
            or set(response) - {"packet_id", "candidates", *SHORTLIST_KEYS}):
        raise ValueError("INVALID_HOUR_SHORTLIST_SCHEMA")
    packet_id = response["packet_id"]
    if not isinstance(packet_id, str) or len(packet_id) != 32 or any(c not in "0123456789abcdef" for c in packet_id):
        raise ValueError("INVALID_HOUR_PACKET_ID")
    packet = steps._read_json(folder / "packets" / packet_id / "lote.json")
    if packet["eval_dir"] != str(run) or packet["hour_madrid"] != slot.isoformat() or packet["packet_id"] != packet_id:
        raise ValueError("HOUR_PACKET_RUN_OR_WINDOW_MISMATCH")
    candidates = response["candidates"]
    if not isinstance(candidates, list) or len(candidates) > MAX_PREFINALISTS + MAX_PAPER_CANDIDATES:
        raise ValueError("HOUR_SHORTLIST_MAX_3_PLUS_RESERVE")
    if auto_keys and resolved != auto_path:
        # El LLM puede elegir cualquier selección del bloque (priced_and_linked_options de una
        # fixture REVISABLE; se valida más abajo), no solo las del shortlist del motor. Las que el
        # motor no preseleccionó entran marcadas como exploratorias: se investigan, refrescan y
        # registran en el ledger con su justificación, pero el stake lo sigue decidiendo el motor en
        # el refresh (`execution_ticket`), y el cierre solo puede vetar o reducir (monotonía).
        marked = []
        for item in candidates:
            if (isinstance(item, dict) and isinstance(item.get("fixture_id"), int)
                    and isinstance(item.get("selection_id"), str)):
                key = (item["fixture_id"], item["selection_id"])
                if key not in auto_keys:
                    print(f"[hour-batch] candidato LLM fuera del shortlist del motor: {key}; "
                          "entra como exploratorio (solo recibe stake del motor si su familia está calibrada; si no, NO_BET, PICK_LLM o papel).")
                    item = {**item, "exploratory": True}
                    if not (isinstance(item.get("exploratory_reason"), str)
                            and item["exploratory_reason"].strip()):
                        item["exploratory_reason"] = OUTSIDE_ENGINE_SHORTLIST_REASON
            marked.append(item)
        candidates = marked
    offered = {(row["fixture_id"], option["selection_id"]): (row, option)
               for row in packet["fixtures"] if row["status"] == "REVISABLE"
               for option in row["priced_and_linked_options"]}
    selected = {}
    for item in candidates:
        keys = {"fixture_id", "selection_id", "role", "case_for", "lineup_condition"}
        min_odd_val = item.get("min_odd")
        valid_min_odd = (
            min_odd_val is None
            or (isinstance(min_odd_val, (int, float)) and not isinstance(min_odd_val, bool) and float(min_odd_val) > 1.0)
        )
        exploratory_reason_val = item.get("exploratory_reason")
        valid_exploratory_reason = (
            exploratory_reason_val is None
            or (isinstance(exploratory_reason_val, str) and bool(exploratory_reason_val.strip()))
        )
        if (not isinstance(item, dict) or not keys <= item.keys()
                or item.keys() - keys - {"watch_players", "requires_confirmed_xi", "min_odd", "exploratory", "exploratory_reason",
                                         "evidence_refs", "research_need", "research_reason"}
                or item.get("research_need", RESEARCH_NEED_DEFAULT) not in RESEARCH_NEED_VALUES
                or not _valid_research_reason(item.get("research_reason"))
                or not isinstance(item.get("evidence_refs", []), list)
                or any(not isinstance(r, str) or not r.strip() for r in item.get("evidence_refs", []))
                or not valid_min_odd
                or not valid_exploratory_reason
                or type(item.get("requires_confirmed_xi", True)) is not bool
                or type(item.get("exploratory", False)) is not bool
                or type(item["fixture_id"]) is not int
                or any(not isinstance(item[k], str) or not item[k].strip() for k in keys - {"fixture_id"})
                or item["role"] not in {"prefinalist", "reserve", "extra", "paper"}
                or not isinstance(item.get("watch_players", []), list)
                or any(not isinstance(p, str) or not p.strip() for p in item.get("watch_players", []))):
            raise ValueError("INVALID_HOUR_CANDIDATE")
        key = (item["fixture_id"], item["selection_id"])
        if key in selected or key not in offered:
            raise ValueError(f"HOUR_CANDIDATE_OUTSIDE_PACKET_OR_DUPLICATE:{key}")
        selected[key] = (item, *offered[key])
    roles = [item[0]["role"] for item in selected.values()]
    if (roles.count("prefinalist") > 3 or roles.count("reserve") > 1
            or roles.count("paper") + roles.count("extra") > MAX_PAPER_CANDIDATES):
        raise ValueError("HOUR_SHORTLIST_MAX_3_PLUS_RESERVE")
    if roles.count("extra") > extra_candidates_allowed(packet):
        raise ValueError(f"HOUR_SHORTLIST_EXTRA_ONLY_IN_BIG_BATCH: más de {BIG_BATCH_FIXTURES} partidos en el lote")
    if "extra" in roles and (roles.count("prefinalist") < 3 or roles.count("reserve") < 1):
        raise ValueError("HOUR_SHORTLIST_EXTRA_REQUIRES_3_PLUS_RESERVE")
    per_fixture = defaultdict(int)
    for fid, _ in selected:
        per_fixture[fid] += 1
    if any(n > MAX_CANDIDATES_PER_FIXTURE for n in per_fixture.values()):
        raise ValueError("HOUR_SHORTLIST_MAX_1_PER_FIXTURE")
    # Los candidatos `paper` (5.º–6.º) no se investigan, refrescan ni reciben stake: se apartan del
    # resultado y solo se entregan a quien los pida (`paper_out`) para registrarlos en el ledger.
    main = [entry for entry in selected.values() if entry[0]["role"] != "paper"]
    if paper_out is not None:
        paper_out.extend(entry for entry in selected.values() if entry[0]["role"] == "paper")
    from bet_engine.ledger import flow_lanes

    _warn_out_of_reach(main, value_frozen=flow_lanes.value_frozen(packet.get("created_at_utc")))
    return packet_id, main, hashlib.sha256(raw).hexdigest()


def _warn_out_of_reach(selected, *, value_frozen=False):
    """Aviso (no bloquea) de prefinalistas que en la preselección ya no tenían salida en el cierre:
    sin stake autorizado por el motor y pidiendo más pp de los que el contexto suele justificar.
    Con el carril de valor congelado no se avisa por `pp_para_pick_llm`: el cierre busca `pick_respaldo`."""
    if value_frozen:
        return
    from bet_engine.context.engine_numbers import preselection_reach

    for item, row, option in selected:
        if "numeros_preseleccion" not in option:
            continue
        reason = preselection_reach(option.get("numeros_preseleccion"))
        if reason:
            print(f"[hour-batch] AVISO prefinalista fuera de alcance {row['fixture_id']} {option['selection_id']} "
                  f"({option.get('market_header_literal')} → {option.get('selection_literal')}): {reason}. "
                  "Lo más probable es que el cierre acabe en NO_BET.")


def _research_questions(row, candidates, mode="focused"):
    families = sorted({option["market_family"] for _, option in candidates})
    questions = [
        "Prioriza bajas, sanciones y alineaciones (publicadas o probables) que cambien el rol, la exposición o el planteamiento de un candidato."
    ]
    questions.append(
        "Contexto de necesidad: posición en la tabla, qué se juega cada equipo hoy (título, descenso, plaza "
        "internacional, eliminatoria ida/vuelta y resultado global, nada en juego) y si eso empuja a uno a atacar "
        "o a especular. Cita la fuente y la fecha."
    )
    questions.append(
        "Entrenadores: continuidad o cambio reciente, declaraciones de la previa sobre planteamiento o rotaciones, "
        "y si el partido de hoy viene entre compromisos de copa o internacionales que fuercen rotar."
    )
    flags = ((row.get("match_dossier") or {}).get("context_flags")) or []
    if any(str(flag).startswith("FASE_ELIMINATORIA_HOY") for flag in flags):
        questions.append(
            "Formato de la eliminatoria (obligatorio, con enlace al reglamento o a prensa de esta temporada): ¿partido "
            "único o ida y vuelta? Si hay empate a los 90', ¿prórroga o penaltis directos? ¿Vale el gol de visitante? Si "
            "no lo encuentras, escribe NO_VERIFICADO. Añade qué han dicho los entrenadores sobre cómo afrontan la "
            "eliminatoria y cómo jugaron sus últimas eliminatorias (cautos o abiertos, 0-0 al descanso)."
        )
    if flags:
        questions.append(
            "Confirma o desmiente estas señales automáticas de la ficha del partido: " + "; ".join(flags)
            + ". Para cada una, di si sigue vigente hoy y si cambia el planteamiento."
        )
    if row.get("contradictions"):
        questions.append("De las contradicciones del JSON, comprueba solo la que pueda cambiar más una tesis. Distingue evidencia y rumor.")
    if any(family.startswith("CARDS_") for family in families):
        referee = (row.get("football_context") or {}).get("referee")
        questions.append(f"Comprueba el árbitro ({referee or 'sin designación acreditada en los insumos'}) y su relevancia para las tarjetas candidatas.")
    if "ON_TARGET_COLLECTIVE" in families:
        questions.append(
            "Para tiros a portería, usa Opta/Stats Perform como proveedor de liquidación Bwin según la política aportada. "
            "Separa esa liquidación del histórico API-Football y señala cualquier diferencia documentada de definición o corrección."
        )
    for item, option in candidates:
        questions.append(
            f"Audita `{option['market_header_literal']} → {option['selection_literal']}`. Tesis: {item['case_for']} "
            f"Condición declarada: {item['lineup_condition']}"
        )
    return questions


def _research_reports(packet_root, root, row):
    from bet_engine.analytics.early_tactical_scout import RESEARCH_PROVIDERS

    fid = row["fixture_id"]
    eid = str(row["bwin_event_id"])
    event_dir = packet_root / "events" / str(fid)
    requests_dir = event_dir / "research" / "requests"
    responses = event_dir / "research" / "responses"
    reports = []
    for provider in RESEARCH_PROVIDERS:
        name = f"{provider}_{eid}.md"
        paths = (responses / name, *sorted(responses.glob(f"{provider}_{eid}_*.md")),
                 event_dir / name, root / "outputs/matches" / eid / "research" / name)
        for path in paths:
            if path.is_file():
                req_ts = None
                req_json = requests_dir / f"insumos_{path.stem}.json"
                if req_json.is_file():
                    try:
                        req_doc = json.loads(req_json.read_text(encoding="utf-8"))
                        req_fx = req_doc.get("fixture") or {}
                        if str(req_fx.get("fixture_id")) == str(fid) and str(req_fx.get("bwin_event_id")) == eid:
                            req_ts = req_doc.get("generated_at_utc")
                    except (OSError, ValueError, TypeError):
                        req_ts = None
                reports.append({
                    "source": provider,
                    "path": str(path),
                    "discovered": True,
                    "request_generated_at_utc": req_ts,
                })
    return reports


REFRESH_XI_TARGET_LEAD = 45  # objetivo con XI: suele estar en API-Football hacia T-60/T-45
REFRESH_XI_PRACTICAL_LIMIT = 20  # el código admite hasta T-5, pero el cierre y la apuesta necesitan tiempo


# Momento del pick (decisión del usuario, 2026-12-10; ledger de prefinalistas: la cuota solo se movió a favor con
# >= 8 h entre preparar y cerrar, +5,4 % de media). Preparar 12–24 h antes y cerrar en sin-xi en cuanto llegue el
# research; el XI de T-75 solo veta. Avisos, nunca bloquean.
IDEAL_PREPARE_LEAD_HOURS = 12
MIN_VALUE_LEAD_HOURS = 8


def lead_time_notice(kickoffs, now, stage):
    """Texto de aviso si el primer partido queda a menos de MIN_VALUE_LEAD_HOURS (o de IDEAL al preparar)."""
    kickoffs = [k for k in kickoffs if k is not None]
    if not kickoffs:
        return None
    hours = (min(kickoffs) - now).total_seconds() / 3600
    if stage == "prepare" and hours < IDEAL_PREPARE_LEAD_HOURS:
        return (f"AVISO ventana: el primer partido empieza en {hours:.1f} h. Lo ideal es preparar con "
                f"{IDEAL_PREPARE_LEAD_HOURS}–24 h de margen; con menos de {MIN_VALUE_LEAD_HOURS} h la cuota ya no se "
                "mueve a favor (ledger 2026-12-10). Pide el research en cuanto elijas prefinalistas.")
    if stage == "research" and hours < MIN_VALUE_LEAD_HOURS + 2:
        return (f"AVISO ventana: quedan {hours:.1f} h para el primer partido. Lanza el research ya y cierra en "
                "`sin-xi` en cuanto llegue; no esperes al XI (el refresh de T-75 solo puede vetar).")
    return None


def refresh_schedule(kickoff_utc, requires_confirmed_xi):
    """Horario de refresh de un candidato, en Madrid (texto para el usuario).

    `sin-xi` (candidato que no depende del XI): el refresh corta a T-ANALYSIS_MIN_LEAD (30).
    `xi-confirmado`: busca el XI desde T-LINEUP_CHECK_LEAD (75) y el código admite hasta
    T-CONFIRMED_XI_MIN_LEAD (5), pero en la práctica no conviene pasar de T-20.
    """
    from zoneinfo import ZoneInfo

    kickoff = datetime.fromisoformat(str(kickoff_utc).replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/Madrid"))

    def at(minutes):
        return (kickoff - timedelta(minutes=minutes)).strftime("%H:%M")

    if not requires_confirmed_xi:
        # P4 (auditoría del lote 2026-12-06 16:00): el cierre sin XI se hacía a T-20/T-80 y no ganaba
        # nada esperando (3 de 4 partidos seguían sin XI) mientras la cuota se movía en contra (Rio Ave
        # de 1.52 a 1.46). Ahora el cierre anticipado va justo tras el research y el de T-75 solo veta.
        return {"mode": "sin-xi", "kickoff_madrid": kickoff.strftime("%d-%m %H:%M"), "opens": "ya",
                "target": "ya", "hard_limit": at(30),
                "text": f"sin-xi YA, en cuanto pegues el research (decides con la cuota de ahora); límite duro "
                        f"{at(30)} (T-30). Desde las {at(LINEUP_CHECK_LEAD)} (T-75) un refresh auto/xi-confirmado "
                        "solo revisa el XI para vetar lo ya decidido"}
    return {"mode": "xi-confirmado", "kickoff_madrid": kickoff.strftime("%d-%m %H:%M"), "opens": at(LINEUP_CHECK_LEAD),
            "target": at(REFRESH_XI_TARGET_LEAD), "hard_limit": at(REFRESH_XI_PRACTICAL_LIMIT),
            "text": f"xi-confirmado desde las {at(LINEUP_CHECK_LEAD)} (T-75), ideal hacia las "
                    f"{at(REFRESH_XI_TARGET_LEAD)}; si a las {at(REFRESH_XI_PRACTICAL_LIMIT)} (T-20) API-Football "
                    f"aún no tiene el XI, descártalo"}


XI_FOLDER_README = """Carpeta para el XI de este partido (SofaScore, Flashscore, web del club...).

1. Cuando salgan las alineaciones (~T-45), deja aquí una o más capturas (png/jpg) donde se lean
   los 11 titulares de cada equipo. No hace falta escribir nada.
   También vale copiar el texto de la alineación de la web y guardarlo aquí como pegado.txt.
2. Lanza el refresh xi-confirmado de este partido (--fixture-id {fid}). Transcribe solo las
   capturas (OCR local de macOS), las valida contra la plantilla (11 + 11 exactos) y usa ese XI.
   Si no cuadra, deja ../xi_manual_borrador.txt: corrígelo, guárdalo como ../xi_manual.txt y repite.
"""


def ensure_xi_folders(packet_root, fixture_ids) -> dict:
    """Crea `events/<FID>/xi/` (con un LEEME) para cada prefinalista: ahí el usuario suelta las
    capturas de la alineación y el analista las transcribe con tools/xi_manual.py."""
    folders = {}
    for fid in sorted(set(fixture_ids)):
        folder = Path(packet_root) / "events" / str(fid) / "xi"
        folder.mkdir(parents=True, exist_ok=True)
        readme = folder / "LEEME.txt"
        if not readme.exists():
            readme.write_text(XI_FOLDER_README.format(fid=fid), encoding="utf-8")
        folders[fid] = folder
    return folders


GENERIC_WATCH_WORDS = ("titular", "titulares", "portero de", "centrales", "delantero de", "laterales", "extremos",
                       "pivote de", "rotaciones", "once de", "defensa de", "referencia de")


def _watch_player_warnings(selections, packet_root) -> list[str]:
    """watch_players que no son un jugador concreto (Braga–Arouca 2026-12-05: «Portero titular de
    SC Braga» quedó PLAYER_NOT_RESOLVED en el refresh). Comprueba contra ficha y props del lote."""
    import unicodedata

    def norm(text):
        raw = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
        return re.findall(r"[a-z0-9]+", raw)

    out = []
    for item, row, _ in selections:
        names = {o.get("target_entity") for o in row.get("priced_and_linked_options") or [] if o.get("target_entity")}
        ficha = Path(packet_root) / "events" / str(item["fixture_id"]) / "ficha_partido.json"
        if ficha.is_file():
            try:
                doc = json.loads(ficha.read_text(encoding="utf-8"))
                for t in (doc.get("sides") or {}).values():
                    names |= {p.get("name") for p in t.get("squad") or [] if p.get("name")}
                    names |= {r.get("name") for r in (t.get("regulars") or {}).values() if r.get("name")}
            except ValueError:
                pass
        surnames = {norm(n)[-1] for n in names if norm(n)}
        for wp in item.get("watch_players") or []:
            low = wp.lower()
            if wp.strip().isdigit():
                continue
            if any(w in low for w in GENERIC_WATCH_WORDS) or not (set(norm(wp)) & surnames):
                out.append(f"{item['fixture_id']}: «{wp}» no es un jugador reconocible; el refresh no podrá comprobarlo")
    return out


def _waits_for_confirmed_xi(option):
    """Solo los mercados fuera de partido/equipo (props de jugador) esperan al XI confirmado.

    Decisión del usuario (2026-12-08): con picks tempranos (T-48h a T-20h) nunca habrá XI, y apartar
    del cierre a los colectivos con `requires_confirmed_xi = true` dejaba el partido sin números del
    motor y forzaba NO_BET. Ahora ese flag marca un candidato sensible al XI: el cierre decide con el
    XI probable y el refresh de T-75 (modo solo-veto) lo contrasta con el XI real."""
    return (option or {}).get("target_scope") not in {"MATCH", "HOME", "AWAY"}


def _print_refresh_schedule(selections, rows, packet_root=None):
    if packet_root is not None:
        for warning in _watch_player_warnings(selections, packet_root):
            print(f"[hour-batch] AVISO watch_players {warning}. Usa el nombre del jugador.")
        folders = ensure_xi_folders(packet_root, [item["fixture_id"] for item, _, _ in selections])
        print("[hour-batch] Carpetas para capturas del XI (suelta ahí las imágenes cuando salgan):")
        for fid, folder in folders.items():
            print(f"  {fid}: {folder}")
    print("[hour-batch] Horario de refresh por partido (hora de Madrid):")
    seen = {}
    for item, _row, option in selections:
        fid = item["fixture_id"]
        # 2026-12-08: solo los props esperan al XI; los colectivos se deciden sin XI aunque sean sensibles a él.
        # 2026-12-13: tampoco los props esperan al XI (el prop de un no titular se anula).
        seen[fid] = seen.get(fid, False)
    for fid, needs_xi in sorted(seen.items(), key=lambda kv: rows[kv[0]]["kickoff_utc"]):
        row = rows[fid]
        plan = refresh_schedule(row["kickoff_utc"], needs_xi)
        print(f"  {fid} {row.get('home')} – {row.get('away')} · inicio {plan['kickoff_madrid']} · {plan['text']}")


def schedule(args, steps):
    """Imprime cuándo lanzar el refresh de cada partido de la lista de prefinalistas."""
    now = steps._now_utc()
    _root, run, slot, folder = _scope(args, steps, now)
    packet_id, selections, _ = _read_shortlist(steps, run, slot, folder, args.shortlist)
    packet = steps._read_json(folder / "packets" / packet_id / "lote.json")
    _print_refresh_schedule(selections, {row["fixture_id"]: row for row in packet["fixtures"]},
                            packet_root=folder / "packets" / packet_id)
    return 0


def _link_prefinalist_events(packet_root, rows, fixture_ids):
    """Carpeta `prefinalistas/` del paquete con un enlace simbólico por prefinalista hacia su
    `events/<fixture_id>/`, para navegar solo los partidos elegidos sin recorrer todo `events/`.
    Se reconstruye en cada llamada (quita los enlaces de partidos que ya no son prefinalistas).
    Nunca aborta: si el sistema de archivos no admite enlaces, el flujo sigue igual."""
    try:
        base = Path(packet_root) / "prefinalistas"
        base.mkdir(parents=True, exist_ok=True)
        for old in base.iterdir():
            if old.is_symlink():
                old.unlink()
        for fid in sorted(set(fixture_ids)):
            row = rows.get(fid) or {}
            label = f"{row.get('home', '')}-{row.get('away', '')}"
            label = "".join(c if c.isalnum() else "_" for c in label).strip("_")
            target = Path(packet_root) / "events" / str(fid)
            if target.is_dir():
                (base / f"{fid}_{label}" if label else base / str(fid)).symlink_to(target.resolve(), target_is_directory=True)
        return base
    except OSError as exc:
        print(f"  [WARN] no se pudo crear prefinalistas/: {exc}")
        return None


def _valid_research_reason(value):
    """`research_reason` es opcional: ausente/None vale; si viene, texto no vacío y corto."""
    return value is None or (isinstance(value, str) and bool(value.strip()) and len(value.strip()) <= RESEARCH_REASON_MAX_CHARS)


def _research_reason_of(candidates):
    """Motivo del candidato que fija la etiqueta del partido (el más exigente); None si no lo declaró."""
    best = None
    for item, _ in candidates:
        need = item.get("research_need", RESEARCH_NEED_DEFAULT)
        reason = (item.get("research_reason") or "").strip() or None
        if best is None or RESEARCH_NEED_PRIORITY[need] < RESEARCH_NEED_PRIORITY[best[0]] or (
                need == best[0] and best[1] is None and reason):
            best = (need, reason)
    return best[1] if best else None


def _research_need_of(candidates):
    """Marca de necesidad de investigación del partido: la más exigente de sus candidatos."""
    needs = [item.get("research_need", RESEARCH_NEED_DEFAULT) for item, _ in candidates]
    return min(needs, key=RESEARCH_NEED_PRIORITY.__getitem__, default="NO_NECESARIA")


def research(args, steps):
    """Create one portable, fixture-specific manual research handoff per shortlisted event."""
    from bet_engine.analytics.early_tactical_scout import RESEARCH_PLACEHOLDER

    now = steps._now_utc()
    root, run, slot, folder = _scope(args, steps, now)
    paper_entries = []
    packet_id, selections, _ = _read_shortlist(steps, run, slot, folder, args.shortlist, paper_out=paper_entries)
    packet_root = folder / "packets" / packet_id
    packet = steps._read_json(packet_root / "lote.json")
    if paper_entries:
        print(f"[hour-batch-research] {len(paper_entries)} candidato(s) solo en papel (sin research ni stake): "
              + ", ".join(f"{item['fixture_id']}/{item['selection_id']}" for item, _, _ in paper_entries))
    _ledger_sync_shortlist(
        packet,
        [item for item, _, _ in selections + paper_entries],
        args.shortlist,
        root=root,
        now_utc=now.isoformat(),
    )
    rows = {row["fixture_id"]: row for row in packet["fixtures"]}
    try:
        notice = lead_time_notice([_kickoff(steps, rows[item["fixture_id"]]) for item, _, _ in selections
                                   if item.get("fixture_id") in rows], now, "research")
    except (KeyError, TypeError, ValueError):  # aviso informativo: nunca rompe el research
        notice = None
    if notice:
        print(f"[hour-batch-research] {notice}")
    grouped = defaultdict(list)
    for item, row, option in selections:
        if not args.fixture_id or item["fixture_id"] in args.fixture_id:
            grouped[item["fixture_id"]].append((item, option))
    if not grouped:
        raise ValueError("NO_SHORTLIST_FIXTURES_SELECTED_FOR_RESEARCH")

    shortlist_dir = _link_prefinalist_events(
        packet_root, rows, [item["fixture_id"] for item, _, _ in selections])
    if shortlist_dir:
        print(f"[hour-batch-research] prefinalistas: {shortlist_dir}")

    needs_rows = [{
        "fixture_id": fid, "home": rows[fid].get("home"), "away": rows[fid].get("away"),
        "kickoff_madrid": rows[fid].get("kickoff_madrid"),
        "research_need": _research_need_of(cands),
        "research_reason": _research_reason_of(cands),
        "research_rule": RESEARCH_NEED_RULES[_research_need_of(cands)],
        "selection_ids": [item.get("selection_id") for item, _ in cands],
    } for fid, cands in sorted(grouped.items(), key=lambda kv: (RESEARCH_NEED_PRIORITY[_research_need_of(kv[1])], kv[0]))]
    needs_path = packet_root / "research_needs.json"
    steps._atomic_json(needs_path, {"packet_id": packet_id, "generated_at_utc": now.isoformat(), "fixtures": needs_rows})
    print(f"[hour-batch-research] research_needs_json: {needs_path}")
    for r in needs_rows:
        print(f"[hour-batch-research] NECESIDAD_GEMINI {r['research_need']:<13} | {r['fixture_id']} | {r['home']} – {r['away']} | {r['kickoff_madrid']}")
        if r.get("research_reason"):
            print(f"    motivo: {r['research_reason']} | herramienta: {r['research_rule']}")
    generated = 0
    labels = []
    for fid, candidates in sorted(grouped.items(), key=lambda kv: (RESEARCH_NEED_PRIORITY[_research_need_of(kv[1])], kv[0])):
        row = rows[fid]
        need = _research_need_of(candidates)
        if _lead(steps, row, now) <= 0:
            print(f"[hour-batch-research] {fid} CIERRE_OPERATIVO | KICKOFF_REACHED")
            continue
        eid = str(row["bwin_event_id"])
        provider = "gemini"
        research_mode = "focused"
        research_root = packet_root / "events" / str(fid) / "research"
        requests = research_root / "requests"
        responses = research_root / "responses"
        prompt = requests / f"encargo_{provider}_{eid}_{research_mode}.md"
        inventory = requests / f"insumos_{provider}_{eid}_{research_mode}.json"
        response = responses / f"{provider}_{eid}_{research_mode}.md"
        catalog = steps._read_json(Path(row["catalog"]))
        candidate_ids = {option["selection_id"] for _, option in candidates}
        relevant_quotes = [entry for entry in catalog["entries"] if entry["selection_id"] in candidate_ids]
        from bet_engine.context.closing_brief import audit_prefinalist_player_attributions

        audited_candidates = []
        for item, option in candidates:
            target_pid = (option.get("player_evidence") or {}).get("player_id")
            p_audit = audit_prefinalist_player_attributions(
                item=item,
                home_name=str(row.get("home") or ""),
                away_name=str(row.get("away") or ""),
                api_roster=None,
                linked_options=row.get("priced_and_linked_options") or [],
                target_player_id=target_pid,
            )
            for w_msg in p_audit.get("club_attribution_warnings") or []:
                print(f"  [WARN] {fid}: {w_msg}")
            audited_candidates.append({**item, "prefinalist_audit": p_audit, "market": option})

        payload = {
            "packet_id": packet_id,
            "generated_at_utc": now.isoformat(),
            "research_mode": research_mode,
            "provider": provider,
            "fixture": {key: row.get(key) for key in (
                "fixture_id", "bwin_event_id", "home", "away", "kickoff_madrid", "kickoff_utc",
                "football_context", "contradictions", "catalog_by_family", "all_markets_view_status",
            )},
            "candidates": audited_candidates,
            "relevant_quotes": relevant_quotes,
            "settlement_policies": catalog.get("settlement_policies") or {},
        }
        steps._atomic_json(inventory, payload)
        try:
            response.parent.mkdir(parents=True, exist_ok=True)
            with response.open("x", encoding="utf-8") as handle:
                handle.write(
                    f"fixture_id: {fid}\n"
                    f"event_id: {eid}\n"
                    f"analysis_cutoff_utc: {now.isoformat()}\n"
                    f"generated_at_utc: {now.isoformat()}\n"
                    f"provider: {provider}\n"
                    f"research_mode: {research_mode}\n\n"
                    f"{RESEARCH_PLACEHOLDER}\n"
                    "<!-- Pega debajo el texto o exportación de Google Docs / Gemini Deep Research (conserva las cabeceras de arriba) -->\n"
                )
        except FileExistsError:
            pass
        questions = _research_questions(row, candidates, research_mode)
        scope = (
            "Usa Gemini Deep Research en modo acotado (focused): limita la investigación a una pregunta por candidato "
            "y hasta dos comprobaciones compartidas, preferentemente de los últimos 14 días, con hasta 4–6 fuentes "
            "primarias o medios locales. Revisa entrenador, estrategia, tabla, calendario o rumores solo si cambian "
            "una tesis. Evita recapitulaciones amplias de estadísticas ya aportadas; devuelve hasta 6 hallazgos y, "
            "si falta una fuente fiable, registra el faltante y termina."
        )
        lines = [
            f"# Investigación {research_mode} · {row['home']} – {row['away']} · {provider} (Deep Research)", "",
            f"Fixture `{fid}` · Event ID `{eid}` · kickoff `{row['kickoff_madrid']}`.",
            f"**Necesidad de Deep Research: {need}** (etiqueta del analista para gastar con criterio el límite de Gemini).",
            f"Lee el archivo adjunto `{inventory.name}`. Analiza únicamente este evento y sus candidatos.",
            "La investigación externa es opcional y no decide BET/NO BET. Aporta hechos cualitativos, fuentes y contradicciones al cierre.",
            "Usa información disponible antes del kickoff. Cita cada fuente como enlace Markdown con medio y fecha de publicación. "
            "Indica cuándo varias notas repiten la misma fuente.",
            "Clasifica cada hallazgo como CONFIRMADO_OFICIAL, PUBLICADO_PREPARTIDO, PROBABLE, INFERIDO o NO_VERIFICADO.",
            "No inventes probabilidades, cuotas actuales, alineaciones ni reglas ausentes. La cuota adjunta es un snapshot.",
            scope,
            "Si una conclusión depende del XI, indica la condición exacta y el mercado afectado.", "",
            "## Preguntas específicas", "", *[f"- {question}" for question in questions], "",
            *_research_scouting_lines(row),
            "## Entrega", "",
            "Conserva al inicio del informe las líneas de metadatos (`fixture_id`, `event_id`, `analysis_cutoff_utc`, `generated_at_utc`) "
            "tal como están. No escribas otra cabecera de metadatos ni inventes horas: la hora válida del informe es la de su "
            "recepción, y una hora de generación posterior se marca como inventada.",
            "Justo debajo de esas líneas añade una sola línea `fuente: <herramienta que generó el informe>` "
            "(por ejemplo `fuente: Gemini Deep Research`, `fuente: Perplexity` o `fuente: DeepSeek`) para saber de dónde viene.",
            "**Entrega solo texto Markdown: cero imágenes.** No generes ni incluyas imágenes, gráficos, diagramas, capturas, "
            "iconos ni enlaces de imagen (`![...](...)`); si necesitas una tabla, que sea una tabla Markdown de texto.",
            "Empieza el informe con el **scouting táctico** de cada equipo y el cruce (sección de arriba); después, "
            "redacta un informe claro y estructurado con: hechos confirmados/probables, fuentes enlazadas con medio y fecha de publicación, "
            "contradicciones detectadas, impacto concreto en cada candidato evaluado, faltantes críticos y una conclusión cualitativa. "
            "No emitas la decisión financiera final (BET/NO BET/stake).",
            "**Antes de entregar, cruza el XI probable con las bajas y sanciones** que tú mismo citas (también las de tu lista de "
            "fuentes): ningún sancionado ni baja confirmada puede aparecer como titular probable. Si falta un habitual, di quién "
            "ocupa su puesto. No describas el estilo de un equipo a partir de un solo partido: contrástalo con el resto de la ficha.",
            "Termina con una sección `## Fuentes` con todas las páginas usadas, una por línea y con la dirección completa escrita "
            "en el texto: `- [Medio, fecha](https://direccion-completa) — dato que respalda`. No bastan los números de cita del "
            "chat, porque se pierden al copiar. No acortes direcciones con `...` ni las inventes: si no la tienes, escribe `sin URL`.",
        ]
        _write_markdown(prompt, lines)
        print(f"[hour-batch-research] {fid} {provider} {research_mode} | research_need: {need}")
        labels.append((fid, need))
        print(f"  research_prompt: {prompt}")
        print(f"  research_input: {inventory}")
        print(f"  research_response: {response}")
        generated += 1
    if labels:
        print("[hour-batch-research] necesidad de Gemini Deep Research (por orden; ahorra límite en NO_NECESARIA): "
              + ", ".join(f"{fid}={need}" for fid, need in labels))
    _print_refresh_schedule(selections, rows, packet_root=packet_root)
    return 0 if generated else 2


def _fetch_fixture(fixture_id):
    """Una sola llamada a API-Football fixtures?id= (estado y fecha actuales del partido)."""
    from generate_context import API_KEY, APIFootballClient

    client = APIFootballClient(API_KEY)
    try:
        payload = client.get("fixtures", {"id": fixture_id}, use_cache=False)
    finally:
        client.session.close()
    return payload


def _bwin_start_observation(run, target):
    """Última hora de inicio observada en la ficha de Bwin del mismo evento (escaneos locales)."""
    bwin_root = run / "prospective_trial/bwin"
    if not bwin_root.is_dir():
        return None
    best = None
    for path in bwin_root.rglob("bwin_discovery.json"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for row in doc.get("matches") or []:
            if row.get("fixture_id") != target["fixture_id"] or str(row.get("bwin_event_id")) != str(target["bwin_event_id"]):
                continue
            inspection = row.get("inspection") or {}
            start, observed = inspection.get("event_start_machine_readable"), inspection.get("observed_at_utc")
            if not start or not observed:
                continue
            try:
                start_dt = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
                observed_dt = datetime.fromisoformat(str(observed).replace("Z", "+00:00"))
            except ValueError:
                continue
            if start_dt.tzinfo is None or observed_dt.tzinfo is None:
                continue
            if best is None or observed_dt > best["observed_at_utc"]:
                best = {"start_utc": start_dt.astimezone(timezone.utc),
                        "observed_at_utc": observed_dt.astimezone(timezone.utc), "source": str(path)}
    return best


_NON_PREMATCH_API_STATUSES = frozenset({"PST", "CANC", "ABD", "SUSP", "INT", "AWD", "WO"})


def _verify_fixture_schedule(steps, args, run, output, target, now):
    """Refresca estado y kickoff con una llamada a fixtures?id= y lo cruza con la hora de Bwin.

    - Estado no prematch (PST, CANC, ABD, SUSP, en juego o terminado): cierre operativo.
    - TBD, fallo de la API o sin --confirm-external: puerta financiera cerrada (UNVERIFIED).
    - Adelanto: kickoff efectivo = el más temprano (nunca amplía márgenes).
    - Retraso: solo si la hora de Bwin observada recientemente coincide con la API; si no,
      se mantiene el kickoff antiguo y se cierra la puerta financiera.
    Muta `target` (kickoff_effective_utc, fixture_schedule_check y, si procede, temporal_*).
    """
    original = steps._now_utc(target.get("kickoff_utc") or target["kickoff_madrid"])
    check = {"status": "UNVERIFIED", "reason": None, "checked_at_utc": now.isoformat(),
             "kickoff_original_utc": original.isoformat(), "kickoff_effective_utc": original.isoformat(),
             "kickoff_source": "FIXTURES_MAJOR_SNAPSHOT", "api_status": None, "api_kickoff_utc": None,
             "kickoff_delay_accepted": False}

    def finish(**changes):
        check.update(changes)
        target["fixture_schedule_check"] = check
        if check["kickoff_effective_utc"] != check["kickoff_original_utc"]:
            target["kickoff_effective_utc"] = check["kickoff_effective_utc"]
        if check["status"] == "BLOCKED":
            target["temporal_eligible"] = False
            target["temporal_reason"] = check["reason"]
        return check

    if not args.confirm_external:
        return finish(reason="FIXTURE_STATUS_NOT_REFRESHED")
    try:
        raw = _fetch_fixture(target["fixture_id"])
    except Exception as exc:  # red, cuota de API, JSON: todo falla cerrado
        return finish(reason=f"FIXTURE_STATUS_API_FAILED:{type(exc).__name__}")
    raw_path = output / "fixture_api.json"
    steps._atomic_json(raw_path, raw)
    check.update(raw_path=str(raw_path), raw_sha256=steps._sha256_file(raw_path))
    response = raw.get("response") if isinstance(raw, dict) else None
    if (not isinstance(raw, dict) or raw.get("get") != "fixtures" or raw.get("errors")
            or str((raw.get("parameters") or {}).get("id")) != str(target["fixture_id"])
            or not isinstance(response, list) or len(response) != 1):
        return finish(reason="FIXTURE_STATUS_API_RESPONSE_INVALID")
    fixture = response[0].get("fixture") or {}
    api_status = str((fixture.get("status") or {}).get("short") or "").upper()
    check["api_status"] = api_status or None
    if fixture.get("id") != target["fixture_id"] or not api_status:
        return finish(reason="FIXTURE_STATUS_API_RESPONSE_INVALID")
    if api_status == "TBD":
        return finish(reason="FIXTURE_KICKOFF_TBD")
    if api_status != "NS":
        return finish(status="BLOCKED", reason=f"FIXTURE_STATUS_{api_status}")
    try:
        api_kickoff = datetime.fromisoformat(str(fixture.get("date")).replace("Z", "+00:00"))
    except ValueError:
        api_kickoff = None
    if api_kickoff is None or api_kickoff.tzinfo is None:
        return finish(reason="FIXTURE_STATUS_API_DATE_INVALID")
    api_kickoff = api_kickoff.astimezone(timezone.utc)
    check["api_kickoff_utc"] = api_kickoff.isoformat()
    tolerance = timedelta(minutes=KICKOFF_MATCH_TOLERANCE_MINUTES)
    if abs(api_kickoff - original) <= tolerance:
        effective = min(api_kickoff, original)
        return finish(status="VERIFIED", reason="KICKOFF_CONFIRMED", kickoff_effective_utc=effective.isoformat(),
                      kickoff_source="API_FOOTBALL_FIXTURE" if effective < original else check["kickoff_source"])
    if api_kickoff < original:
        return finish(status="VERIFIED", reason="KICKOFF_ADVANCED", kickoff_effective_utc=api_kickoff.isoformat(),
                      kickoff_source="API_FOOTBALL_FIXTURE")
    bwin = _bwin_start_observation(run, target)
    if bwin:
        check["bwin_start_observation"] = {"start_utc": bwin["start_utc"].isoformat(),
                                           "observed_at_utc": bwin["observed_at_utc"].isoformat(), "source": bwin["source"]}
    if (bwin and abs(bwin["start_utc"] - api_kickoff) <= tolerance
            and timedelta(0) <= now - bwin["observed_at_utc"] <= timedelta(minutes=BWIN_START_OBSERVATION_MAX_AGE_MINUTES)):
        return finish(status="VERIFIED", reason="KICKOFF_DELAY_CORROBORATED_BWIN",
                      kickoff_effective_utc=api_kickoff.isoformat(), kickoff_source="API_FOOTBALL+BWIN",
                      kickoff_delay_accepted=True)
    return finish(reason="KICKOFF_DELAY_UNCORROBORATED")


def _fetch_lineups(fixture_id):
    from generate_context import API_KEY, APIFootballClient

    client = APIFootballClient(API_KEY)
    try:
        payload = client.get("fixtures/lineups", {"fixture": fixture_id}, use_cache=False)
    finally:
        client.session.close()
    if (payload.get("get") != "fixtures/lineups" or payload.get("errors")
            or str((payload.get("parameters") or {}).get("fixture")) != str(fixture_id)
            or not isinstance(payload.get("response"), list)):
        raise ValueError("LINEUP_API_RESPONSE_UNBOUND_OR_INVALID")
    return payload


def _refresh_lineup(steps, args, run, output, target, previous, now, lineup_path):
    lineup = steps._load_current_lineup_refresh(lineup_path, run, target, now)
    if args.manual_lineups_json:
        from bet_engine.context.lineup_manager import load_and_validate_manual_lineup_file
        from bet_engine.markets.tactical_market_comparator import refresh_expedient_with_lineups
        source = args.manual_lineups_json.expanduser().resolve()
        manual = load_and_validate_manual_lineup_file(
            source, expected_fixture_id=target["fixture_id"], expected_event_id=str(target["bwin_event_id"]),
            expected_home_id=target["home_id"], expected_away_id=target["away_id"],
            expected_home_name=target["home"], expected_away_name=target["away"],
            kickoff_utc=_kickoff(steps, target), now_utc=now,
        )
        for screenshot in manual["screenshots"]:
            path = Path(screenshot["path"]).expanduser().resolve()
            if not path.is_file() or screenshot.get("sha256") != steps._sha256_file(path):
                raise ValueError(f"MANUAL_LINEUP_SCREENSHOT_HASH_MISMATCH:{path}")
        watch = {p for item, _, _ in previous for p in item.get("watch_players", [])}
        watch.update(str(option["player_evidence"]["player_id"]) for _, _, option in previous if option.get("player_evidence"))
        refreshed = refresh_expedient_with_lineups(
            scout_report={}, fixture_id=target["fixture_id"], event_id=target["bwin_event_id"],
            home_id=target["home_id"], away_id=target["away_id"],
            home_name=target["home"], away_name=target["away"], kickoff_utc=_kickoff(steps, target),
            now_utc=now, target_status=target["fixture_status"], manual_lineup=manual,
            watch_players=sorted(watch),
        )
        destination = steps._preserved_output_dir(lineup_path.parent, lineup_path.name) / lineup_path.name
        refreshed.update(eval_dir=str(run), source_manual={"path": str(source), "sha256": manual["source_file_sha256"],
                                                    "screenshots": manual["screenshots"]})
        steps._atomic_json(destination, refreshed)
        return {**refreshed, "artifact_path": str(destination)}
    uploaded = bool(lineup and lineup["confirmed_complete_22"] and lineup.get("source_manual"))
    if lineup and lineup["confirmed_complete_22"] and not uploaded:
        return lineup
    if not args.confirm_external or _lead(steps, target, now) > LINEUP_CHECK_LEAD:
        return lineup
    if uploaded:
        # Once subido a mano: si la API ya publica los dos onces, manda la API; si no, sigue valiendo el subido.
        try:
            official = _api_lineup(steps, run, output, target, previous, lineup_path, only_complete=True)
        except (steps.StepError, OSError, ValueError, RuntimeError) as exc:
            print(f"  [WARN] {target['fixture_id']}: no se pudo contrastar la alineación subida con la API: {exc}")
            return lineup
        return official or lineup
    return _api_lineup(steps, run, output, target, previous, lineup_path)


def _api_lineup(steps, run, output, target, previous, lineup_path, *, only_complete=False):
    """XI de API-Football. `only_complete`: no guarda uno incompleto, que taparía el once subido a mano."""
    from bet_engine.markets.tactical_market_comparator import refresh_expedient_with_lineups

    raw = _fetch_lineups(target["fixture_id"])
    steps._atomic_json(output / "lineups_api.json", raw)
    now = steps._now_utc()
    if _lead(steps, target, now) < CONFIRMED_XI_MIN_LEAD:
        return None
    steps._validate_snapshot_times((raw.get("_acquired_at_utc"),), target, now, source="LINEUP_API")
    watch = {p for item, _, _ in previous for p in item.get("watch_players", [])}
    watch.update(str(option["player_evidence"]["player_id"]) for _, _, option in previous if option.get("player_evidence"))
    lineup = refresh_expedient_with_lineups(
        scout_report={}, fixture_id=target["fixture_id"], event_id=target["bwin_event_id"],
        home_id=target["home_id"], away_id=target["away_id"], home_name=target["home"], away_name=target["away"],
        kickoff_utc=_kickoff(steps, target), now_utc=now, target_status=target["fixture_status"],
        api_lineups_response=raw["response"], watch_players=sorted(watch),
    )
    if only_complete and not lineup["confirmed_complete_22"]:
        return None
    destination = steps._preserved_output_dir(lineup_path.parent, lineup_path.name) / lineup_path.name
    lineup.update(eval_dir=str(run), source_api={"path": str(output / "lineups_api.json"),
                                                 "sha256": steps._sha256_file(output / "lineups_api.json")})
    steps._atomic_json(destination, lineup)
    return {**lineup, "artifact_path": str(destination)}


def _compare_price(before, catalog):
    matches = [e for e in catalog["entries"] if e["market_header_literal"] == before["market_header_literal"]
               and e["selection_literal"] == before["selection_literal"]]
    scope = ("market_family", "target_scope", "temporal_scope", "target_entity", "direction")
    alternatives = [
        {key: e[key] for key in ("selection_id", "selection_literal", "market_header_literal", "line", "odd", "settlement_status")}
        for e in catalog["entries"] if _usable_offer(e) and e["line"] is not None and e["line"] != before["line"]
        and all(e.get(key) == before.get(key) for key in scope)
    ]
    unavailable = {"odd_before": before["odd"], "line_before": before["line"], "neighboring_lines": alternatives}
    if any(entry["verdict"] == "CONFLICTING_CAPTURE_PRICES" for entry in matches):
        return {**unavailable, "status": "CUOTAS_EN_CONFLICTO",
                "observed_prices": sorted({entry["odd"] for entry in matches if entry["odd"] is not None})}
    if not matches:
        return {**unavailable, "status": "SELECCION_ORIGINAL_NO_LOCALIZADA"}
    after = matches[0]
    if not _usable_offer(after) or after["selection_id"] != before["selection_id"]:
        return {**unavailable, "status": "PRECIO_O_IDENTIDAD_NO_VERIFICADOS"}
    return {"status": "COMPARABLE", "line_before": before["line"], "line_after": after["line"],
            "odd_before": before["odd"], "odd_after": after["odd"],
            "settlement_before": before["settlement_status"], "settlement_after": after["settlement_status"],
            "canonical_key_after": after["canonical_key"], "contract_id_after": after["contract_id"],
            "odd_delta": str(Decimal(after["odd"]) - Decimal(before["odd"])), "neighboring_lines": alternatives}


def _refresh_event(steps, args, root, run, output, target, previous):
    now = steps._now_utc()
    early = args.lineup_mode == "sin-xi"
    minimum = _analysis_min(steps) if early else CONFIRMED_XI_MIN_LEAD
    if not target["temporal_eligible"] or _lead(steps, target, now) < minimum:
        return {"status": "CIERRE_OPERATIVO",
                "reason": target.get("temporal_reason") or f"MODEL_LEAD_BELOW_{minimum}"}
    for _, old, _ in previous:
        if _target_row(target) != {k: old[k] for k in _target_row(target)}:
            raise ValueError("HOUR_SHORTLIST_FIXTURE_IDENTITY_OR_KICKOFF_CHANGED")
        old_capture = old["snapshot"]
        if steps._sha256_file(Path(old_capture["path"])) != old_capture["sha256"]:
            raise ValueError("HOUR_INITIAL_SNAPSHOT_HASH_MISMATCH")
    steps._fixture_statistical_inputs(run, target, now, required=True)
    if not previous:
        return {"status": "XI_PENDIENTE", "reason": "NO_CANDIDATES_EXPLICITLY_INDEPENDENT_OF_CONFIRMED_XI"}
    eid = target["bwin_event_id"]
    lineup_path = root / "outputs/matches" / eid / "market_phase2" / f"lineup_refresh_{eid}.json"
    lineup = (steps._load_current_lineup_refresh(lineup_path, run, target, now) if early
              else _refresh_lineup(steps, args, run, output, target, previous, now, lineup_path))
    now = steps._now_utc()
    if _lead(steps, target, now) < minimum:
        return {"status": "CIERRE_OPERATIVO", "reason": f"MODEL_LEAD_BELOW_{minimum}", "lineup": lineup}
    if not early and (not lineup or not lineup["confirmed_complete_22"]):
        return {"status": "XI_PENDIENTE", "lineup": lineup,
                "reason": "CHECK_WINDOW_T75" if _lead(steps, target, now) > LINEUP_CHECK_LEAD else "BOTH_XI_NOT_ACCREDITED"}

    snapshot = steps._resolve_odds_snapshot(run, target, now)
    initial_times = [steps._now_utc(row["snapshot"]["captured_at_utc"]) for _, row, _ in previous]
    initial_latest = max(initial_times)
    earliest = (steps._now_utc(lineup["refreshed_at_utc"])
                if early and lineup and lineup["confirmed_complete_22"] else initial_latest)
    schedule = target.get("fixture_schedule_check") or {}
    if schedule.get("kickoff_delay_accepted"):
        # Tras un retraso corroborado, solo vale una captura posterior a la comprobación.
        earliest = max(earliest, steps._now_utc(schedule["checked_at_utc"]))

    def valid_second_capture(ref, now):
        if not ref or not ref.get("captured_at_utc"):
            return False
        timestamp = steps._now_utc(ref["captured_at_utc"])
        return timestamp >= earliest and timestamp > initial_latest and now - timestamp <= timedelta(minutes=FINAL_PRICE_AGE)

    capture_minimum = _capture_min(FINAL_CAPTURE_MIN_LEAD) if early else CONFIRMED_XI_MIN_LEAD
    capture_error = None
    if not valid_second_capture(snapshot, now) and args.confirm_external and _lead(steps, target, now) >= capture_minimum:
        try:
            snapshot = (_capture_final(steps, root, run, target) if early
                        else _capture(steps, root, run, target, min_lead=CONFIRMED_XI_MIN_LEAD))
        except (steps.StepError, OSError, ValueError, RuntimeError) as exc:
            capture_error = str(exc)
        now = steps._now_utc()
    pending_price = not valid_second_capture(snapshot, now)
    price_reason = None
    if pending_price:
        price_reason = "FRESH_CAPTURE_AFTER_INITIAL_REQUIRED" if early else "RECENT_CAPTURE_AFTER_INITIAL_REQUIRED"
        if _lead(steps, target, now) < capture_minimum:
            price_reason = f"FINAL_CAPTURE_LEAD_BELOW_{capture_minimum}"
        elif capture_error:
            price_reason = "FINAL_ODDS_CAPTURE_FAILED"
        if not snapshot:
            return {"status": "PRECIO_PENDIENTE", "lineup": lineup, "snapshot": None,
                    "reason": price_reason, "capture_error": capture_error}
    catalog = _catalog(target, snapshot)
    catalog_path = output / "catalogo_cierre.json"
    steps._atomic_json(catalog_path, catalog)
    verified_odds, canonical_conflicts = _verified_catalog_prices(catalog["entries"])
    model_odds, model_conflicts = _modelable_catalog_prices(catalog["entries"])
    comparisons = [
        {**item, "initial_snapshot": row["snapshot"], "market_header_literal": option["market_header_literal"],
         "selection_literal": option["selection_literal"], "settlement_status": option["settlement_status"],
         "canonical_key": option["canonical_key"], "market_family": option["market_family"],
         "odd": option["odd"], "settlement_provenance": option.get("settlement_provenance"),
         "price": _compare_price(option, catalog)}
        for item, row, option in previous
    ]
    for comparison, (_, _, option) in zip(comparisons, previous):
        price = comparison["price"]
        key = price.get("canonical_key_after")
        if price["status"] != "COMPARABLE":
            reason = price["status"]
        elif (option.get("market_family") in MODELABLE_UNVERIFIED_FAMILIES and key in model_odds
              and key not in model_conflicts):
            reason = None  # tarjetas, remates, faltas: se modelan; sin stake por liquidación no verificada
        elif price.get("settlement_after") != "VERIFIED_STANDARD":
            reason = "SETTLEMENT_UNVERIFIED"
        elif key in canonical_conflicts:
            reason = "CANONICAL_PRICE_CONFLICT"
            price["conflicting_canonical_prices"] = canonical_conflicts[key]
        elif not price.get("contract_id_after") or key not in verified_odds:
            reason = "CONTRACT_MAPPING_PENDING"
        else:
            reason = None
        if pending_price and reason is None:
            reason = price_reason
        comparison["shadow_evaluation"] = {"status": "NOT_EVALUATED", "reason": reason}
        if evidence := option.get("player_evidence"):
            matches = [player for player in (lineup or {}).get("api_roster") or []
                       if (player.get("player_id"), player.get("side")) == (evidence["player_id"], evidence["side"])]
            comparison["player_evidence"] = evidence
            comparison["player_lineup_context"] = matches[0] if len(matches) == 1 else {"role": "EXPOSICION_INCIERTA"}
    price_time = steps._now_utc(snapshot["captured_at_utc"])
    xi_time = steps._now_utc(lineup["refreshed_at_utc"]) if lineup and lineup["confirmed_complete_22"] else None
    result = {"status": "CONTRATO_PENDIENTE", "lineup": lineup, "snapshot": snapshot,
              "price_age_minutes_at_review": round((steps._now_utc() - price_time).total_seconds() / 60, 2),
              "price_captured_before_confirmed_xi": bool(xi_time and price_time < xi_time),
              "price_status": "SNAPSHOT_ONLY" if pending_price else "RECENT_PREMATCH_SNAPSHOT",
              "capture_error": capture_error,
              "catalog": str(catalog_path), "capture_coverage": catalog["capture_coverage"],
              "comparisons": comparisons}
    if _lead(steps, target, steps._now_utc()) < minimum:
        return {**result, "status": "CIERRE_OPERATIVO", "reason": f"MODEL_LEAD_BELOW_{minimum}"}
    if pending_price:
        return {**result, "status": "PRECIO_PENDIENTE", "reason": price_reason}
    eligible_keys = frozenset(row["price"]["canonical_key_after"] for row in comparisons
                              if row["shadow_evaluation"]["reason"] is None)
    if not eligible_keys:
        reasons = list(dict.fromkeys(row["shadow_evaluation"]["reason"] for row in comparisons))
        status = "LIQUIDACION_PENDIENTE" if reasons == ["SETTLEMENT_UNVERIFIED"] else "CONTRATO_PENDIENTE"
        return {**result, "status": status, "reason": ",".join(reasons)}
    model_dir = output / "model"
    _, accredited_fams = _calibration_assessments(target, now)
    stages = argparse.Namespace(
        command="model", root=root, eval_dir=run, asof=None, fixture_id=target["fixture_id"],
        event_id=eid, min_lead=minimum, odds_file=Path(snapshot["path"]), output_dir=model_dir,
        lineup_independent_keys=eligible_keys if early else frozenset(), verified_catalog_odds=model_odds,
        calibration_accredited_families=accredited_fams, allow_central_ev_authorization=True,
        kickoff_effective_utc=target.get("kickoff_effective_utc"),
    )
    model_path = model_dir / f"model_report_{eid}.json"
    try:
        steps.cmd_model(stages)
        report = steps._read_json(model_path)
    except (steps.StepError, OSError, ValueError, RuntimeError) as exc:
        for row in comparisons:
            if row["shadow_evaluation"]["reason"] is None:
                row["shadow_evaluation"]["reason"] = "SHADOW_EXECUTION_FAILED"
        return {**result, "status": "ERROR_REINTENTABLE", "reason": f"SHADOW_EXECUTION_FAILED:{exc}"}
    finished = steps._now_utc()
    status, reason = "LISTO_REVISION_FINAL", None
    if _lead(steps, target, finished) < minimum:
        status, reason = "CIERRE_OPERATIVO", f"MODEL_FINISHED_BELOW_T{minimum}"
    elif not valid_second_capture(snapshot, finished):
        status, reason = "PRECIO_PENDIENTE", "PRICE_EXPIRED_DURING_MODEL"
        result["price_status"] = "SNAPSHOT_ONLY"
    options = {row.get("selection_key"): row for row in report.get("market_comparisons") or []}
    for row in comparisons:
        if row["shadow_evaluation"]["reason"] is not None:
            continue
        option = options.get(row["price"].get("canonical_key_after"))
        if not option or option.get("decision_category") == "MERCADO_NO_MODELADO":
            row["shadow_evaluation"]["reason"] = "MARKET_NOT_MODELED"
        elif option.get("odd") is None or Decimal(str(option["odd"])) != Decimal(row["price"]["odd_after"]):
            row["shadow_evaluation"]["reason"] = "SHADOW_PRICE_NOT_MATCHED"
        elif option.get("decision_category") == "BLOQUEO_TECNICO":
            row["shadow_evaluation"]["reason"] = "SHADOW_TECHNICAL_BLOCK"
        else:
            row["shadow_evaluation"] = {"status": "EVALUATED", "reason": None}
            # Corrección de sesgo local en SOMBRA: solo informativa (ledger), nunca entra a p_model
            # ni a la decisión. Falla cerrado a None si no hay lambdas o la clave no está cubierta.
            row["p_shadow_local_bias"] = _shadow_local_bias_prob(report, row.get("canonical_key"))
            row["shadow_option"] = {k: option.get(k) for k in (
                "calibration_status", "decision_category", "raw_sample_n", "effective_sample_n", "pending_conditions",
                "p_model", "p_low", "p_high", "ev_model", "ev_conservative_low", "fair_odd", "tactical_warnings",
            )}
    if status == "LISTO_REVISION_FINAL" and not any(row["shadow_evaluation"]["status"] == "EVALUATED" for row in comparisons):
        status, reason = "COBERTURA_MODELO_PENDIENTE", ",".join(
            dict.fromkeys(row["shadow_evaluation"]["reason"] for row in comparisons))
    return {**result, "status": status, "reason": reason, "model_json": str(model_path), "model_sha256": steps._sha256_file(model_path),
            "model_decision": report.get("decision"), "model_classification": report.get("decision_classification"),
            "model_reasons": report.get("no_bet_reasons"),
            "model_deadline_utc": (_kickoff(steps, target) - timedelta(minutes=minimum)).isoformat(),
            "price_deadline_utc": (steps._now_utc(snapshot["captured_at_utc"]) + timedelta(minutes=FINAL_PRICE_AGE)).isoformat()}


def _previous_close(refresh_root: Path, current_output: Path, fixture_id: int) -> dict | None:
    """Último cierre anterior válido de este partido en el mismo paquete (P4: cierre anticipado).

    Si el analista ya decidió en un refresh sin-xi anterior, el de T-75 no vuelve a decidir desde
    cero: ratifica o veta por el XI o el precio. Devuelve la decisión, su selección, la cuota de
    entonces (catálogo de ese refresh) y la ruta; None si no hubo cierre previo con bloque válido."""
    from bet_engine.context.cierre_decision_schema import validate_cierre_llm_markdown

    candidates = sorted((d for d in refresh_root.iterdir() if d.is_dir() and d.resolve() != current_output.resolve()),
                        key=lambda d: d.name, reverse=True) if refresh_root.is_dir() else []
    for folder in candidates:
        response = folder / str(fixture_id) / "resultado_cierre_llm.md"
        if not response.is_file():
            continue
        verdict = validate_cierre_llm_markdown(response.read_text(encoding="utf-8"))
        block = verdict.get("decision_block")
        if verdict.get("status") != "OK" or not block:
            continue
        odd = None
        catalog = folder / str(fixture_id) / "catalogo_cierre.json"
        if block.get("selection_id") and catalog.is_file():
            try:
                entries = json.loads(catalog.read_text(encoding="utf-8")).get("entries") or []
            except ValueError:
                entries = []
            entry = next((e for e in entries if e.get("selection_id") == block["selection_id"]), None)
            odd = (entry or {}).get("odd")
            label = f"{(entry or {}).get('market_header_literal')} → {(entry or {}).get('selection_literal')}"
        else:
            label = None
        return {"refresh_id": folder.name, "response": str(response), "decision": block["decision"],
                "selection_id": block.get("selection_id"), "selection_label": label, "odd": odd,
                "context_pp_total": block.get("context_pp_total")}
    return None


def _code_version(root: Path) -> dict:
    from bet_engine.ledger import code_version

    return code_version.current(root)


def _incomplete_packet_lines(row: dict) -> list[str]:
    """Aviso en cabeza del encargo si faltan catálogo o números (auditoría, 2026-12-25: seis cierres se hicieron así).
    El encargo se mantiene porque aún sirve para vetar lo decidido en un cierre anterior."""
    missing = [name for name, key in (("catálogo de cierre", "catalog"), ("números del motor", "engine_numbers"))
               if not (row.get(key) and Path(row[key]).is_file())]
    if not missing:
        return []
    return ["## PAQUETE INCOMPLETO: aquí no se eligen picks nuevos", "",
            f"Falta: {' y '.join(missing)}. Motivo: {row.get('reason') or 'sin motivo registrado'}. Si el partido no ha "
            "empezado, lo correcto es repetir el refresh. Con este paquete solo puedes ratificar o vetar un cierre "
            "anterior: responde NO_BET sin pivotes ni pick secundario y **no escribas la clave `pick_respaldo`** (ni "
            "siquiera `null`): el respaldo anterior sigue vigente. Si el XI o una noticia lo desmontan, usa "
            "`\"respaldo_descartado\": \"motivo\"`.", ""]


def _previous_backup(refresh_root: Path, current_output: Path, fixture_id: int) -> dict | None:
    """Último respaldo que eligió un cierre anterior de este partido, con su cuota de entonces y los jugadores en
    disputa si espera el once (2026-12-25). None si no hay o si un cierre posterior lo descartó."""
    from bet_engine.context.cierre_decision_schema import extract_decision_block, validate_cierre_llm_markdown

    def with_lineup(folder: Path) -> bool:
        try:
            state = json.loads((folder / str(fixture_id) / "estado.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return bool((state.get("lineup") or {}).get("confirmed_complete_22"))

    found, resolved = None, False
    folders = sorted((d for d in refresh_root.iterdir() if d.is_dir() and d.resolve() != current_output.resolve()),
                     key=lambda d: d.name, reverse=True) if refresh_root.is_dir() else []
    for folder in folders:
        response = folder / str(fixture_id) / "resultado_cierre_llm.md"
        if not response.is_file():
            continue
        text = response.read_text(encoding="utf-8")
        block = validate_cierre_llm_markdown(text).get("decision_block")
        if not block:
            continue
        catalog = folder / str(fixture_id) / "catalogo_cierre.json"
        raw = extract_decision_block(text) or {}
        if found is None and (block.get("respaldo_descartado")
                              or ("pick_respaldo" in raw and raw["pick_respaldo"] is None and catalog.is_file())):
            return None
        backup = block.get("pick_respaldo")
        if with_lineup(folder) and (backup or block.get("respaldo_ratificado")):
            resolved = True  # ya se revisó con los 22 titulares: lo anterior deja de estar en disputa
        if not backup:
            continue
        disputed = "" if resolved else lineup_dependency.players_label(backup.get("once"))
        if found is not None:
            # Repetir la misma selección sin once no resuelve la contradicción que declaró un cierre anterior.
            if backup["selection_id"] != found["selection_id"]:
                break
            found["disputed"] = found["disputed"] or disputed
            continue
        try:
            entries = json.loads(catalog.read_text(encoding="utf-8")).get("entries") or []
        except (OSError, ValueError):
            entries = []
        entry = next((e for e in entries if e.get("selection_id") == backup["selection_id"]), None) or {}
        found = {"refresh_id": folder.name, "selection_id": backup["selection_id"], "odd": entry.get("odd"),
                 "label": f"{entry.get('market_header_literal')} → {entry.get('selection_literal')}" if entry else "",
                 "disputed": disputed, "reason": backup.get("reason") or "", "once": backup.get("once")}
    return found


def _previous_backup_lines(backup: dict, lineup: dict | None = None) -> list[str]:
    lines = [f"- **Pick principal anterior (es lo que se juega):** `{backup['selection_id']}` {backup['label']} @ {backup['odd']} "
             f"(`{backup['refresh_id']}`). Compruébalo también contra el XI: si aguanta, repite el mismo `pick_respaldo`; si "
             "el XI lo desmonta, elige otro o escribe `\"respaldo_descartado\": \"motivo\"`."]
    if (lineup or {}).get("confirmed_complete_22"):
        missing_kp = lineup_dependency.missing_from_xi(backup.get("reason"), backup.get("once"), lineup.get("api_roster"))
        if missing_kp:
            who = ", ".join(f"{m['jugador']} ({m['estado']})" for m in missing_kp)
            lines.append(
                f"- **⚠ ALERTA VETO XI EN PICK PRINCIPAL:** {who} aparecía como pieza del mecanismo de este pick principal "
                "y **NO es titular en el XI confirmado**. Comprueba quién ocupa su puesto y si el mecanismo cae: si lo "
                "desmonta, escribe `\"respaldo_descartado\": \"motivo\"` o sustitúyelo por otra selección.")
    if backup["disputed"]:
        lines.append(
            f"- **ESPERA EL ONCE:** está en papel porque la prensa se contradecía sobre {backup['disputed']}. Di si cada uno es "
            "titular, suplente o no está, y si el pick se sostiene con eso. Solo pasa a jugable si las dos alineaciones son "
            "oficiales y lo mantienes: con el `pick_respaldo` repetido o, si el paquete está incompleto, con "
            "`\"respaldo_ratificado\": \"motivo\"`. Sin las dos alineaciones no lo ratifiques.")
    return lines


def _previous_close_lines(previous: dict, *, value_frozen: bool = False, lineup: dict | None = None) -> list[str]:
    """Bloque del encargo cuando ya hubo cierre anticipado: modo solo-veto."""
    if value_frozen:
        return [
            "## 0. Cierre anticipado ya hecho: modo solo-veto", "",
            f"Este partido ya tuvo cierre en `{previous['refresh_id']}` (`{previous['response']}`). No vuelvas a decidir "
            "desde cero ni busques un mercado nuevo: comprueba si el XI confirmado o el precio actual **rompen** el pick "
            "principal. Una apuesta ya colocada conserva su cuota: el veto solo afecta a lo no colocado.",
            *(_previous_backup_lines(previous["backup"], lineup=lineup) if previous.get("backup") else
              ["- Aquel cierre no dejó pick principal vigente: sigue sin haberlo salvo que el XI aporte un hecho nuevo, "
               "fuerte y fechado; dilo explícitamente."]),
            "",
        ]
    pick = f"`{previous['selection_id']}` {previous.get('selection_label') or ''} @ {previous.get('odd')}" \
        if previous.get("selection_id") else "veto global"
    return [
        "## 0. Cierre anticipado ya hecho: modo solo-veto", "",
        f"Este partido ya tuvo cierre en `{previous['refresh_id']}` (`{previous['response']}`): decisión "
        f"**{previous['decision']}** sobre {pick}.",
        "No vuelvas a decidir desde cero ni busques un mercado nuevo: tu trabajo aquí es comprobar si el XI "
        "confirmado o el precio actual **rompen** esa decisión.",
        "- Si era PICK_LLM o PICK: ratifícalo repitiendo la misma decisión y `selection_id` con sus mismos "
        "`context_factors`, salvo que el XI desmonte el mecanismo (titular clave fuera, sistema distinto) o la "
        "cuota actual quede por debajo de `min_odd`; en ese caso `NO_BET` con el motivo del veto. Una apuesta "
        "ya colocada (`place-bet`) conserva su cuota: el veto solo afecta a lo no colocado.",
        "- Si era NO_BET: sigue siendo NO_BET salvo que el XI aporte un hecho nuevo, fuerte y fechado que el "
        "precio no recoja (`en_precio: false`); dilo explícitamente.",
        *(_previous_backup_lines(previous["backup"], lineup=lineup) if previous.get("backup") else []),
        "",
    ]


def _refresh_number(refresh_root: Path) -> int:
    """Correlativo del siguiente refresh del lote horario: 1, 2, 3… (2026-12-23, pedido del usuario).

    Se cuenta en todos los paquetes y corridas del mismo lote (`…/hour_batches/<lote>/packets/*/refresh`), no
    solo en este paquete: el ledger identifica el cierre por (fixture_id, refresh_id) y un paquete rehecho no
    puede volver a empezar en 1. Las carpetas antiguas (con la hora en el nombre) cuentan como ya usadas."""
    roots = [refresh_root]
    parents = refresh_root.resolve().parents
    if len(parents) > 5 and parents[1].name == "packets" and parents[3].name == "hour_batches":
        slot, discovery = parents[2].name, parents[5]
        roots = list(discovery.glob(f"*/hour_batches/{slot}/packets/*/refresh"))
    names = [d.name for root in roots if root.is_dir() for d in root.iterdir() if d.is_dir()]
    used = [int(m.group(1)) for m in (re.match(r"\d{4}-\d{2}-\d{2}_r(\d+)_", n) for n in names) if m]
    return max([len(names), *used]) + 1


def _refresh_output_dir(refresh_root: Path, now_utc: datetime, lineup_mode: str, tz) -> Path:
    """Carpeta nueva `AAAA-MM-DD_rNN_<modo>`: fecha de Madrid y correlativo, sin hora. La «r» hace que
    ordene por nombre después de las carpetas antiguas del mismo día."""
    refresh_root.mkdir(parents=True, exist_ok=True)
    local_now = now_utc.astimezone(tz)
    mode_slug = re.sub(r"[^a-z0-9-]+", "-", (lineup_mode or "refresh").lower()).strip("-") or "refresh"
    first = _refresh_number(refresh_root)
    for number in range(first, first + 1000):
        candidate = refresh_root / f"{local_now:%Y-%m-%d}_r{number:02d}_{mode_slug}"
        try:
            candidate.mkdir(parents=False, exist_ok=False)
            return candidate
        except FileExistsError:
            continue
    raise RuntimeError(f"REFRESH_DIR_COLLISION:{refresh_root}")


def _attach_placed_bets(portfolio, fixture_id, *, db_path=None, now_utc=None):
    """Apuestas que el usuario ya colocó (tools/ledger_cli.py place-bet). Se mantienen siempre: el
    cierre no las reevalúa por precio, solo anota movimiento de cuota/CLV y aconseja sobre dinero
    NUEVO. No cambia `stake_pct_bank` ni la decisión del ticket. Nunca aborta el cierre."""
    try:
        from bet_engine.ledger import placed_bets, store

        db = db_path or store.default_db_path()
        if not Path(db).is_file():
            return []
        bets = placed_bets.placed_bets(db, fixture_id=fixture_id, status="ABIERTA")
        if not bets:
            return []
        by_sel = defaultdict(list)
        for bet in bets:
            by_sel[bet["selection_id"]].append(bet)
        allocations = {a["selection_id"]: a for a in portfolio.get("allocations") or []}
        reviews = []
        for sel_id, sel_bets in sorted(by_sel.items()):
            alloc = allocations.get(sel_id) or {}
            review = placed_bets.review_placed(
                sel_bets, odd_now=alloc.get("odd"), engine_authorized=alloc.get("decision") == "BET",
                engine_stake_pct=float(alloc.get("stake_pct_bank") or 0.0))
            review.update(selection_id=sel_id, in_ticket=bool(alloc),
                          market_header_literal=alloc.get("market_header_literal") or sel_bets[0].get("market_header_literal"),
                          selection_literal=alloc.get("selection_literal") or sel_bets[0].get("selection_literal"))
            if alloc:
                alloc["already_placed"] = review
            for bet in sel_bets:
                placed_bets.update_last_seen(db, bet["id"], alloc.get("odd"),
                                             at_utc=now_utc.isoformat() if now_utc else None)
            reviews.append(review)
        return reviews
    except Exception as exc:  # noqa: BLE001 - el registro manual nunca bloquea el cierre
        print(f"[apuestas-colocadas] Aviso: no se pudieron revisar ({exc})")
        return []


def _prop_estimates_from_packet(steps, lote_path):
    """{fixture_id: {selection_id: quant_policy}} de los props del lote inicial: la estimación del
    motor para cada jugador, que `numeros_motor.json` muestra como referencia junto al ancla."""
    try:
        lote = steps._read_json(lote_path)
    except (OSError, ValueError):
        return {}
    out = {}
    for fixture in lote.get("fixtures") or []:
        props = {o["selection_id"]: o.get("quant_policy") or {}
                 for o in fixture.get("priced_and_linked_options") or []
                 if o.get("player_evidence") is not None and o.get("selection_id")}
        if props:
            out[fixture.get("fixture_id")] = props
    return out


def _rare_markets_lines(steps, row, numbers_doc, event_output):
    """Mercados raros y sin número del motor como candidatos rescatables (2026-12-09). Escribe
    `mercados_raros.json` junto al encargo; nunca bloquea el cierre."""
    from bet_engine.context import rare_markets

    catalog = Path(row["catalog"]) if row.get("catalog") else None
    if catalog is None or not catalog.is_file():
        return []
    try:
        doc = rare_markets.board(steps._read_json(catalog).get("entries") or [], numbers_doc)
        steps._atomic_json(Path(event_output) / "mercados_raros.json", doc)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"  [WARN] {row.get('fixture_id')}: tablero de mercados raros no disponible: {exc}")
        return []
    return rare_markets.board_lines(doc)


def _duel_and_referee_lines(row):
    """Duelos de banda y árbitro para el encargo del cierre (2026-12-09, post-mortem Betis–Como)."""
    from bet_engine.context.wing_duels import duel_lines

    out = []
    duels = row.get("wing_duels") or {}
    table = duel_lines(duels, str(row.get("home") or "local"), str(row.get("away") or "visitante"))
    if table:
        out.extend(["", "### Duelos de banda (XI confirmado)", "",
                    "Cada lateral frente al atacante que pisa su carril, con el historial de la temporada (liga incluida). "
                    "«vs media» compara la tasa por 90' encogida con la media de su posición (1,00 = normal). "
                    "`ROL_DUDOSO`: un 9 o mediapunta cuyo carril habitual es esa banda (un extremo puesto de 9 sin 9 "
                    "natural suele caer a banda). `LATERAL_DE_CIRCUNSTANCIAS` / `DEFENSOR_MUESTRA_CORTA` / "
                    "`DEFENSOR_FUERA_DE_SU_CARRIL`: heredero o reconvertido; contra ellos se lista también la punta única "
                    "rival (`PUNTA_CONTRA_LATERAL_DEBIL`). `DUELO_CALIENTE`: el atacante provoca y "
                    "regatea por encima de la media y el defensor comete o es frágil. Úsalo para el plan de partido, "
                    "las faltas y tarjetas de jugador y el pick secundario; el motor solo lo aplica a su número si "
                    "está calibrado (`duel_factor` en `numeros_motor.json`).", "", *table])
    elif duels.get("status"):
        out.append(f"- Duelos de banda: {duels['status']} (sin XI confirmado con `grid`, razónalos con el XI probable).")
    out.extend(_ref_lines(row.get("referee_profile")))
    layer = row.get("player_layer") or {}
    if layer.get("status") == "OK":
        league = layer.get("league_history") or {}
        out.append(f"- Props de jugador recasados en este refresh: {layer.get('relinked_props', 0)} casados, "
                   f"{layer.get('priced_props', 0)} con número del motor "
                   f"(historial de liga: {league.get('from_store', 0)} partidos añadidos, "
                   f"{league.get('still_missing', 0)} sin detalle).")
    return out


def _ref_lines(profile):
    from bet_engine.context.referee_profile import referee_lines

    return referee_lines(profile)


def _merge_prop_estimates(packet, refreshed):
    """Estimaciones de props: las del refresh (código y XI del momento) pisan a las del lote inicial."""
    out = {fid: dict(props) for fid, props in (packet or {}).items()}
    for fid, props in (refreshed or {}).items():
        out.setdefault(fid, {}).update(props)
    return out


# Encargo de cierre con el carril de valor congelado (decisión del usuario, 2026-12-29; `flow_lanes.py`).
_MAIN_PICK_INTRO = [
    "## Qué se decide aquí: un solo pick principal", "",
    "El resultado de este cierre es **el pick principal del partido**: la selección más sólida según tu lectura, la única que se "
    "juega. Va en la clave `pick_respaldo` (nombre interno); donde una instrucción diga «respaldo», se refiere a él. "
    "**No busques cuotas de valor ni propongas `PICK`, `PICK_TACTICO_PROP` o `PICK_LLM`:** ese carril está congelado y "
    "`check-cierre-decision` los rechaza. El prefinalista es solo una idea de partida: puede ser el pick principal si es lo "
    "más sólido, y si no, otra selección del catálogo.", "",
]


def _main_pick_block_lines(summary):
    """Secciones 2 (final) y 3 del encargo con el carril de valor congelado: solo pick principal y papel."""
    return [
        "El stake del motor, la boleta y `match_decision` no deciden nada en este cierre: no los cites como motivo a "
        "favor ni en contra.",
        "", "## 3. Contraste con el motor y cierre", "",
        f"Después de la evaluación independiente, lee `{summary}` solo para este fixture y revisa `comparisons`: es el "
        "contraste cuantitativo de los prefinalistas. `SETTLEMENT_UNVERIFIED` y `MARKET_NOT_MODELED` dicen que el motor no "
        "modela ese mercado, no que tu lectura esté mal.",
        "Si el margen anterior al inicio se agotó o hay bloqueo de identidad, emite únicamente auditoría retrospectiva sin "
        "recomendación ejecutable.",
    ]


_MAIN_PICK_JSON = (
    "Cierra el documento con un bloque ```json``` (el ÚLTIMO del archivo). Las cinco primeras claves son fijas: "
    '`{"decision": "NO_BET", "selection_id": null, "stake_pct": 0.0, "veto_reasons": ["..."], '
    '"ratifies_quant_decision": false, "pick_respaldo": {...}}`. '
    "`NO_BET` es aquí un valor técnico (el carril de valor está congelado): **no significa que no haya pick**. En "
    "`veto_reasons` di en una línea por prefinalista por qué lo descartas o que es tu pick principal. Un formato distinto "
    "se marca INVALIDO_FORMATO. "
    "**`context_factors`** (opcionales, solo dentro de `pick_respaldo`): 1 a 5 hechos de entrenador, "
    '`{"factor": "...", "pp": 2.0, "evidence": "...", "en_precio": false}`, cada uno entre -5 y +5 puntos y con su fuente; '
    "`en_precio: true` si la cuota ya lo recoge (cuenta 0). No calcules tú probabilidades. "
)


def _external_value_lines(numbers_doc, *, value_frozen=False):
    """Cierre: selecciones donde Bwin paga >= +2 % sobre la justa de Pinnacle (carril de valor, 2026-12-10)."""
    rows = [r for r in numbers_doc.get("filas") or []
            if (r.get("referencia_externa") or {}).get("ev_bwin_vs_ref") is not None
            and float(r["referencia_externa"]["ev_bwin_vs_ref"]) >= EXTERNAL_VALUE_MIN_EV]
    if not rows:
        return []
    rows.sort(key=lambda r: -float(r["referencia_externa"]["ev_bwin_vs_ref"]))
    lines = ["", "### Carril de valor frente a Pinnacle (decisión del usuario, 2026-12-10)", "",
             f"Bwin paga >= {EXTERNAL_VALUE_MIN_EV:+.0%} sobre el precio justo de Pinnacle. Es la señal que ha batido "
             "al cierre en todos los casos medidos; no necesita contexto propio. Ponla en `paper_pivots` con "
             "`reason` que empiece por `VALOR_PINNACLE` salvo que tu plan de partido la desmonte (entonces dilo con "
             "el motivo futbolístico). "
             + ("Es solo papel: se apunta para medirla, no se juega ni sustituye al pick principal; "
                if value_frozen else "No es un PICK_LLM ni cambia la monotonía; ")
             + "`tools/odds_api_cli.py value-report` la mide aparte.", ""]
    for r in rows[:5]:
        ref = r["referencia_externa"]
        lines.append(f"- `{r['selection_id']}` {r.get('mercado')} → {r.get('seleccion')} @ {r.get('cuota')} · justa "
                     f"{ref['cuota_justa']} ({ref['casa']}, {ref.get('capturada_utc')}) · Bwin "
                     f"{float(ref['ev_bwin_vs_ref']) * 100:+.1f} %")
    return lines


def _attach_external_reference(numbers, cat_entries, fixture_id, *, db_path=None, cfg=None, now=None):
    """Añade a cada fila 1X2/goles a 90' la probabilidad justa de Pinnacle/Betfair (The Odds API) ya
    capturada en el ledger (`tools/odds_api_cli.py capture`, o la pantalla «Cuotas de referencia» de la
    consola). Sin red: si no hay captura de ese partido, no añade nada. Informativo, nunca bloquea."""
    from bet_engine.acquisition import odds_api
    from bet_engine.ledger import external_odds, store

    try:
        cfg = cfg or odds_api.load_config()
        refs = external_odds.latest_reference(db_path or store.default_db_path(), cfg, int(fixture_id), now=now)
    except Exception as exc:  # noqa: BLE001 - informativo
        print(f"[hour-batch-refresh] {fixture_id} aviso: referencia externa no leída ({exc})")
        return
    if not refs:
        return
    keys = {e.get("selection_id"): e.get("canonical_key") for e in cat_entries or []}
    attached = 0
    for r in numbers.get("filas") or []:
        ref = refs.get(keys.get(r.get("selection_id")) or "")
        if not ref or not r.get("cuota"):
            continue
        p = float(ref["p_fair"])
        r["referencia_externa"] = {
            "casa": ref["bookmaker"], "p_justa": round(p, 4), "cuota_justa": round(1.0 / p, 3),
            "ev_bwin_vs_ref": round(float(r["cuota"]) * p - 1.0, 4), "capturada_utc": ref["captured_at_utc"],
            "etapa": ref.get("stage"), "metodo": ref.get("method"),
        }
        attached += 1
    numbers["referencia_externa_nota"] = (
        "referencia_externa = precio justo (sin margen) de la casa afilada vía The Odds API, capturado antes que "
        "este refresh. Es PRECIO, no contexto: no lo metas en context_factors. Si Bwin paga por encima "
        "(ev_bwin_vs_ref >= +2 %) es una señal de valor independiente del motor; si paga por debajo, el mercado "
        "afilado no ve la ventaja y el ancla merece desconfianza. metodo 'poisson' = derivada de línea asiática.")
    numbers["referencias_externas_adjuntas"] = attached


def _fallback_collective_model_options(steps, eval_dir, target, packet_fixture, v_odds, published):
    """Opciones colectivas del motor cuando el refresh no ejecutó `cmd_model` (p. ej. `1563359` Birmingham–Cardiff
    del 2026-12-29: el único prefinalista era un prop de jugador, el cierre quedó `LIQUIDACION_PENDIENTE` y los 343
    mercados colectivos de goles, córners y tarjetas salieron con `p_motor = None` en `numeros_motor.json`)."""
    if eval_dir is not None and v_odds:
        try:
            import dataclasses
            from bet_engine.context.observation_store import ObservationStore
            from bet_engine.orchestration.shadow_pipeline import ShadowPipelineRunner

            _, pre_match, _, _ = steps._fixture_statistical_inputs(Path(eval_dir), target, published, required=False)
            if pre_match:
                bundle = ObservationStore.from_preselection_match(pre_match, cutoff_utc=published.isoformat())
                eid = str(target.get("bwin_event_id") or "")
                if eid:
                    bundle = dataclasses.replace(bundle, event_id=eid)
                report = ShadowPipelineRunner(min_lead_minutes=0).run_shadow_on_bundle(
                    bundle,
                    target_status=target.get("fixture_status") or "NS",
                    odds_map=v_odds,
                    opponent_strength=pre_match.get("opponent_strength"),
                )
                rep_dict = report.to_dict() if hasattr(report, "to_dict") else {}
                comps = rep_dict.get("market_comparisons") or []
                if comps:
                    return comps
        except Exception:  # noqa: BLE001 - informativo, cae al respaldo del paquete inicial
            pass
    out = []
    for opt in (packet_fixture or {}).get("priced_and_linked_options") or []:
        if opt.get("target_scope") not in {"MATCH", "HOME", "AWAY"} or not opt.get("canonical_key"):
            continue
        qp = opt.get("quant_policy") or {}
        p_raw = qp.get("p_model_raw") if qp.get("p_model_raw") is not None else qp.get("p_model")
        if p_raw is None:
            continue
        out.append({
            "selection_key": opt["canonical_key"],
            "p_model": p_raw,
            "p_low": qp.get("p_low"),
            "p_high": qp.get("p_high"),
            "raw_sample_n": qp.get("raw_sample_n"),
            "effective_sample_n": qp.get("effective_sample_n"),
            "tactical_warnings": qp.get("tactical_warnings") or [],
        })
    return out


def _write_engine_numbers(steps, output, row, cat_entries, v_odds, devig_map, calibration, cross_league,
                          candidate_decisions, prop_estimates=None, *, eval_dir=None, target=None,
                          packet_fixture=None, published=None):
    """`numeros_motor.json` del fixture: probabilidades del motor y del mercado, ancla y estado de
    cada selección con precio verificado (bet_engine/context/engine_numbers.py). Informativo:
    si falla, el cierre sigue sin él y el encargo lo dice."""
    from bet_engine.context.engine_numbers import build_engine_numbers
    from bet_engine.markets.calibration_accreditation import lookup as calibration_lookup
    from bet_engine.markets.staking_and_policy import evaluate_collective_quant_policy

    if not cat_entries:
        return
    model_options = []
    if row.get("model_json") and Path(row["model_json"]).is_file():
        try:
            model_options = steps._read_json(Path(row["model_json"])).get("market_comparisons") or []
        except (OSError, ValueError):
            model_options = []
    if not model_options and published is not None:
        model_options = _fallback_collective_model_options(
            steps, eval_dir, target or row, packet_fixture, v_odds, published)

    def _policy(entry, option, dv):
        if entry.get("target_scope") not in {"MATCH", "HOME", "AWAY"}:
            return None
        fam = entry["market_family"]  # misma familia que la boleta del refresh
        return evaluate_collective_quant_policy(
            market_family=fam, direction=entry.get("direction"), temporal_scope=entry.get("temporal_scope"),
            odd=float(entry["odd"]), p_model=option.get("p_model"), p_low=option.get("p_low"),
            p_high=option.get("p_high"), raw_sample_n=option.get("raw_sample_n"),
            effective_sample_n=option.get("effective_sample_n"), devig_info=dv or None,
            is_cross_league=cross_league, tactical_warnings=option.get("tactical_warnings") or (),
            settlement_verified=entry.get("settlement_status") == "VERIFIED_STANDARD",
            calibration=calibration_lookup(calibration, fam))

    try:
        numbers = build_engine_numbers(
            fixture_id=row["fixture_id"], catalog_entries=cat_entries, verified_odds=v_odds,
            model_options=model_options, devig_map=devig_map,
            calibration_for=lambda fam: calibration_lookup(calibration, fam), quant_policy_for=_policy,
            candidate_ids=candidate_decisions.keys(), candidate_decisions=candidate_decisions,
            prop_estimates=prop_estimates)
    except Exception as exc:  # noqa: BLE001 - informativo, nunca bloquea el cierre
        print(f"[hour-batch-refresh] {row['fixture_id']} aviso: numeros_motor no generado ({exc})")
        return
    _attach_external_reference(numbers, cat_entries, row["fixture_id"])
    path = output / str(row["fixture_id"]) / "numeros_motor.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    steps._atomic_json(path, numbers)
    row["engine_numbers"] = str(path)


def _finalize_quant_tickets_and_boleta(steps, output, slot, results, targets, by_fixture, published, *, bankroll, currency,
                                       placed_db_path=None, prop_estimates=None, eval_dir=None):
    """Evalúa cada candidato refrescado con las reglas anti-fugas, piso de cuota,
    desduplicación por correlación intra-partido y Kelly Fraccional, generando
    `boleta_ejecucion.json` y `boleta_ejecucion.md` al instante (<2s).
    """
    from bet_engine.markets.staking_and_policy import (
        allocate_match_portfolio_stakes,
        compute_market_devig_map,
        evaluate_collective_quant_policy,
        evaluate_player_prop_quant,
        extract_min_acceptable_odd,
        is_cross_league_club_competition,
    )
    from bet_engine.markets.calibration_accreditation import lookup as calibration_lookup

    boleta_fixtures = []
    total_batch_bets = 0
    total_batch_pct = 0.0
    total_batch_amt = 0.0

    for row in results:
        fid = row["fixture_id"]
        target = targets.get(fid) or row
        prev_map = {opt["selection_id"]: (item, opt) for item, _, opt in (by_fixture.get(fid) or [])}
        cross_league = is_cross_league_club_competition(target.get("league"), target.get("country"))
        calibration, _ = _calibration_assessments(target, published)

        devig_map = {}
        cat_entries, v_odds = [], {}
        if row.get("catalog") and Path(row["catalog"]).is_file():
            try:
                cat_doc = steps._read_json(Path(row["catalog"]))
                cat_entries = cat_doc.get("entries") or []
                v_odds, _ = _modelable_catalog_prices(cat_entries)
                devig_map = compute_market_devig_map(v_odds)
            except (OSError, ValueError, KeyError):
                devig_map, cat_entries, v_odds = {}, [], {}

        lineup_ok = bool((row.get("lineup") or {}).get("confirmed_complete_22"))
        lead_ok = _lead(steps, target, published) >= (
            _analysis_min(steps) if row.get("effective_lineup_mode") == "sin-xi" else CONFIRMED_XI_MIN_LEAD
        )
        price_fresh = row.get("price_status") == "RECENT_PREMATCH_SNAPSHOT"
        schedule = target.get("fixture_schedule_check") or {}
        schedule_ok = schedule.get("status") == "VERIFIED"
        gate_label = row.get("status") if schedule_ok else f"FIXTURE_SCHEDULE:{schedule.get('reason') or 'NOT_CHECKED'}"
        collective_gate_open = (row.get("status") == "LISTO_REVISION_FINAL") and lead_ok and price_fresh and schedule_ok
        prop_gate_open = ((row.get("status") in {"LISTO_REVISION_FINAL", "LIQUIDACION_PENDIENTE"})
                          and lineup_ok and lead_ok and price_fresh and schedule_ok)

        cand_inputs = []
        for comp in row.get("comparisons") or []:
            sel_id = comp.get("selection_id")
            orig_item, orig_opt = prev_map.get(sel_id, (comp, {}))
            min_odd = extract_min_acceptable_odd(orig_item)
            price_block = comp.get("price") or {}
            odd_after_str = price_block.get("odd_after")
            odd_after = float(odd_after_str) if (price_block.get("status") == "COMPARABLE" and odd_after_str is not None) else None
            fam = orig_opt.get("market_family") or ""

            if comp.get("player_evidence") is not None:
                p_role = (comp.get("player_lineup_context") or {}).get("role")
                qd = evaluate_player_prop_quant(
                    comp["player_evidence"],
                    odd=odd_after,
                    market_family=fam,
                    lineup_role=p_role,
                    lineup_confirmed=lineup_ok,
                    min_acceptable_odd=min_odd,
                    settlement_verified=(price_block.get("settlement_after") == "VERIFIED_STANDARD"),
                )
                if not prop_gate_open and qd.get("bet_authorized"):
                    qd = {
                        **qd,
                        "bet_authorized": False,
                        "raw_kelly_stake_pct": 0.0,
                        "status": f"BLOQUEO_OPERATIVO_CIERRE({gate_label})",
                    }
            else:
                sh_opt = comp.get("shadow_option") or {}
                qd = evaluate_collective_quant_policy(
                    market_family=fam,
                    direction=orig_opt.get("direction"),
                    temporal_scope=orig_opt.get("temporal_scope"),
                    odd=odd_after,
                    p_model=sh_opt.get("p_model"),
                    p_low=sh_opt.get("p_low"),
                    p_high=sh_opt.get("p_high"),
                    raw_sample_n=sh_opt.get("raw_sample_n"),
                    effective_sample_n=sh_opt.get("effective_sample_n"),
                    devig_info=devig_map.get(price_block.get("canonical_key_after") or ""),
                    is_cross_league=cross_league,
                    tactical_warnings=sh_opt.get("tactical_warnings") or (),
                    min_acceptable_odd=min_odd,
                    settlement_verified=(price_block.get("settlement_after") == "VERIFIED_STANDARD"),
                    calibration=calibration_lookup(calibration, fam),
                )
                if not collective_gate_open and qd.get("bet_authorized"):
                    qd = {
                        **qd,
                        "bet_authorized": False,
                        "raw_kelly_stake_pct": 0.0,
                        "status": f"BLOQUEO_OPERATIVO_CIERRE({gate_label})",
                    }
            comp["min_acceptable_odd"] = min_odd
            comp["quant_decision"] = qd
            cand_inputs.append({
                "selection_id": sel_id,
                "market_header_literal": comp.get("market_header_literal"),
                "selection_literal": comp.get("selection_literal"),
                "odd": odd_after,
                "quant_decision": qd,
            })

        packet_fx = (by_fixture.get(fid) or [(None, None, None)])[0][1]
        _write_engine_numbers(steps, output, row, cat_entries, v_odds, devig_map, calibration, cross_league,
                              {c["selection_id"]: c["quant_decision"] for c in cand_inputs},
                              (prop_estimates or {}).get(fid),
                              eval_dir=eval_dir, target=target, packet_fixture=packet_fx, published=published)

        portfolio = allocate_match_portfolio_stakes(
            cand_inputs,
            bankroll=bankroll,
            currency=currency,
        )
        placed_reviews = _attach_placed_bets(portfolio, fid, db_path=placed_db_path, now_utc=published)
        if placed_reviews:
            portfolio["placed_bets"] = placed_reviews
        row["execution_ticket"] = portfolio
        row["financial_decision"] = portfolio["match_decision"]
        total_batch_bets += portfolio["authorized_picks_count"]
        total_batch_pct = round(total_batch_pct + portfolio["total_match_stake_pct"], 2)
        total_batch_amt = round(total_batch_amt + portfolio["total_match_amount"], 2)
        boleta_fixtures.append({
            "fixture_id": fid,
            "bwin_event_id": row.get("bwin_event_id"),
            "match": f"{row.get('home')} vs {row.get('away')}",
            "kickoff_madrid": row.get("kickoff_madrid"),
            "operational_status": row.get("status"),
            "effective_lineup_mode": row.get("effective_lineup_mode"),
            **portfolio,
        })

    boleta_doc = {
        "evaluated_at_utc": published.isoformat(),
        "hour_madrid": slot.isoformat(),
        "bankroll_reference": bankroll,
        "currency": currency,
        "total_authorized_bets": total_batch_bets,
        "total_batch_stake_pct": total_batch_pct,
        "total_batch_amount": total_batch_amt,
        "fixtures": boleta_fixtures,
    }
    boleta_json = output / "boleta_ejecucion.json"
    boleta_md = output / "boleta_ejecucion.md"
    steps._atomic_json(boleta_json, boleta_doc)

    md = [
        f"# Boleta de Ejecución Cuantitativa · Lote {slot:%Y-%m-%d %H:%M} Madrid",
        "",
        f"- **Bankroll de referencia:** `{bankroll:.2f} {currency}` (`1u = 1% = {bankroll * 0.01:.2f} {currency}`)",
        f"- **Apuestas `BET` autorizadas:** `{total_batch_bets}` | **Exposición total del lote:** `{total_batch_pct:.2f}%` (`{total_batch_amt:.2f} {currency}`)",
        "- **Reglas activas:** Anti-fugas (`Córners UNDER n<14`, `1ª parte`, `1X2 inter-liga sin Elo`), piso automático de cuota, máx. 1 pick por eje de correlación y tope `3.00%` por partido.",
        "",
    ]
    for fx in boleta_fixtures:
        md.append(f"## {fx['match']} (`{fx['fixture_id']}` · Bwin `{fx['bwin_event_id']}`)")
        md.append(f"- Inicio: `{fx['kickoff_madrid']}` | Modo XI: `{fx['effective_lineup_mode']}` | {_motor_stake_label(fx['match_decision'])} (`{fx['total_match_stake_pct']:.2f}%` = `{fx['total_match_amount']:.2f} {currency}`)")
        if not fx["allocations"]:
            md.append("- Sin candidatos elegibles en esta modalidad.")
        for review in fx.get("placed_bets") or []:
            taken = f"{review['odd_taken_avg']:.2f}" if review.get("odd_taken_avg") else "N/D"
            now_txt = f"{review['odd_now']:.2f}" if review.get("odd_now") else "N/D"
            md.append(f"- 📌 **YA COLOCADA** · `{review['market_header_literal']} → {review['selection_literal']}` "
                      f"@ `{taken}` ({review['stake_pct_placed']:.2f}%) · cuota ahora `{now_txt}` → {review['text']}")
        for alloc in fx["allocations"]:
            odd_txt = f"{alloc['odd']:.2f}" if alloc.get("odd") else "N/D"
            ev_txt = f"{alloc['ev_model']:+.1%}" if alloc.get("ev_model") is not None else "N/D"
            p_txt = f"{alloc['p_model']:.1%}" if alloc.get("p_model") is not None else "N/D"
            if alloc["decision"] == "BET":
                lane_tag = (
                    "BET (Carril Táctico/Prop · sujeto a cierre LLM)"
                    if alloc.get("evaluation_lane") == "TACTICAL_PROP_LLM_GATED"
                    else "BET (Carril Cuantitativo)"
                )
                md.append(
                    f"- ✅ **{lane_tag}** · `{alloc['market_header_literal']} → {alloc['selection_literal']}` @ **`{odd_txt}`** "
                    f"| `p_model={p_txt}` · `EV={ev_txt}` · Eje `{alloc['correlation_axis']}` "
                    f"→ **Stake: `{alloc['stake_pct_bank']:.2f}%` (`{alloc['stake_units']:.2f}u` = `{alloc['stake_amount']:.2f} {currency}`)**"
                )
            else:
                md.append(
                    f"- ⚪ **Sin stake del motor** (`0 {currency}`, la decisión es del cierre) · `{alloc['market_header_literal']} → {alloc['selection_literal']}` @ `{odd_txt}` "
                    f"| `p_model={p_txt}` · `EV={ev_txt}` · Motivo: `{alloc['reason']}`"
                )
        md.append("")
    _write_markdown(boleta_md, md)
    return boleta_json, boleta_md, boleta_doc


def _auto_manual_lineup(packet_root, fixture_id):
    """Si el usuario dejó capturas (o pegado.txt) en events/<FID>/xi/, las transcribe con
    tools/xi_manual.py y usa ese XI (LINEUPS_EXTERNAL_CONFIRMED) sin esperar a API-Football.
    Si no hay capturas, devuelve None y el refresh consulta la API como siempre. Si hay capturas
    pero no cuadran 11 + 11, se detiene con el aviso para no lanzar un XI incompleto."""
    from tools import xi_manual

    from bet_engine.context.lineup_upload import confirmed_file

    shots = Path(packet_root) / "events" / str(fixture_id) / "xi"
    confirmed = confirmed_file(shots.parent)
    if confirmed:  # el usuario ya revisó los 11 y 11 en la consola (2027-01-01)
        print(f"[hour-batch-refresh] {fixture_id}: alineación confirmada por el usuario en la consola")
        return confirmed
    has_input = shots.is_dir() and any(
        p.suffix.lower() in xi_manual.IMAGE_SUFFIXES or p.name in xi_manual.PASTE_NAMES for p in shots.iterdir())
    if not has_input:
        return None
    print(f"[hour-batch-refresh] {fixture_id}: hay capturas del XI en {shots}; transcripción automática")
    rc = xi_manual.main(["--packet", str(packet_root), "--fixture-id", str(fixture_id)])
    out = shots.parent / "xi_manual.json"
    if rc != 0 or not out.is_file():
        raise ValueError(f"XI_MANUAL_NO_CUADRA:{fixture_id} (corrige xi_manual_borrador.txt -> xi_manual.txt y repite)")
    return out


def _refresh_player_layer(steps, args, root, run, target, record, event_output, now):
    """Capa de jugadores del refresh (2026-12-09, post-mortem Betis–Como):

    1. Vuelve a casar los props de jugador con el catálogo de cierre y el código actual (antes se
       reutilizaba la estimación del lote inicial: si el lote era anterior a un cambio del motor, o el
       titular era un heredero que no estaba en el XI probable, los props llegaban sin número).
    2. Completa el historial con los partidos de liga (`player_league_history`).
    3. Con el XI confirmado, construye los duelos de banda (`wing_duels`) y aplica su factor a las
       faltas y tarjetas del defensor (solo si `config/player_props.json` → `duel` tiene `beta`).
    4. Perfil del árbitro con la caché local (`referee_profile`).

    Devuelve {selection_id: quant_policy}. Nunca aborta el cierre."""
    out = {}
    try:
        from bet_engine.context.referee_profile import referee_profile
        from bet_engine.context.wing_duels import build_wing_duels, defender_factors
        from bet_engine.markets.staking_and_policy import evaluate_player_prop_quant, player_props_params

        _, pre, _, _ = steps._fixture_statistical_inputs(run, target, now)
        if not pre:
            record["player_layer"] = {"status": "SIN_PRESELECCION"}
            return out
        pre_path = run / "prospective_trial/enriched/preselection.json"
        preselection = steps._read_json(pre_path) if pre_path.is_file() else {}
        ranked_path = run / "prospective_trial/tactical/tactical_signal_engine.json"
        ranked = steps._read_json(ranked_path) if ranked_path.is_file() else {}
        same_pre = (ranked.get("sources") or {}).get("preselection_sha256") == steps._sha256_file(pre_path)
        ranked_sources = (ranked.get("sources") or {}) if same_pre else {}
        historical_ids = {row["fixture_id"] for side in ("home", "away")
                          for row in (pre.get("statistical_observations") or {}).get(side, [])
                          if row.get("fixture_id") is not None and row.get("status") == "FT"}
        history = load_player_history(preselection, ranked_sources, historical_ids, now) if historical_ids else {}
        history, league_report = _extend_player_history(root, args, pre, history, now)

        lineup = record.get("lineup") or {}
        params = player_props_params().get("duel") or {}
        duels = {"status": "SIN_XI_CONFIRMADO", "duels": []}
        if lineup.get("confirmed_complete_22"):
            from bet_engine.context.hour_batch_players import player_profiles

            profiles = player_profiles(history, pre, now, params=params)
            duels = build_wing_duels(lineup.get("api_roster") or [], lineup.get("formations") or {}, profiles,
                                     params=params)
        record["wing_duels"] = duels
        steps._atomic_json(event_output / "duelos_banda.json", duels)

        referee = pre.get("referee") or target.get("referee")
        ref_source = "API_FOOTBALL" if referee else None
        if not referee:
            from bet_engine.context.referee_profile import extract_referee_from_research

            rep_texts = []
            for rep_path in _research_reports(event_output.parent.parent, root, target):
                try:
                    txt = Path(rep_path).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if RESEARCH_PLACEHOLDER not in txt:
                    rep_texts.append(txt)
            referee = extract_referee_from_research(rep_texts)
            if referee:
                ref_source = "RESEARCH"
        prof = referee_profile(root, referee, before_utc=str(target.get("kickoff_utc") or ""))
        if ref_source:
            prof["source"] = ref_source
        record["referee_profile"] = prof

        catalog = steps._read_json(Path(record["catalog"])) if record.get("catalog") else {}
        offers = [entry for entry in catalog.get("entries") or [] if _usable_offer(entry)]
        linked, coverage, _ = link_player_props(offers, history, pre, now, duel_factors=defender_factors(duels))
        roster = {(p.get("side"), p.get("player_id")): p.get("role") for p in lineup.get("api_roster") or []}
        roster_entry = {(p.get("side"), p.get("player_id")): p for p in lineup.get("api_roster") or []}
        formations_today = lineup.get("formations") or {}
        profiles_today = {}
        if lineup.get("confirmed_complete_22"):
            from bet_engine.context.hour_batch_players import player_profiles as _profiles

            profiles_today = _profiles(history, pre, now, params=params)
        by_sid = {entry["selection_id"]: entry for entry in offers}
        for sid, evidence in linked.items():
            entry = by_sid.get(sid) or {}
            odd = float(entry["odd"]) if entry.get("odd") is not None else None
            role = roster.get((evidence.get("side"), evidence.get("player_id")))
            me = roster_entry.get((evidence.get("side"), evidence.get("player_id"))) or {}
            confirmed_xi = bool(lineup.get("confirmed_complete_22")) and role == "TITULAR"
            policy = evaluate_player_prop_quant(
                evidence, odd=odd, market_family=entry.get("market_family"),
                lineup_role=role, lineup_confirmed=bool(lineup.get("confirmed_complete_22")),
                role_today_grid=me.get("grid") if confirmed_xi else None,
                role_today_formation=formations_today.get(evidence.get("side")) if confirmed_xi else None)
            if confirmed_xi:
                from bet_engine.context.player_role_zone import direct_markers

                policy["role_markers"] = direct_markers(
                    me, lineup.get("api_roster") or [], formations_today, profiles_today,
                    family=entry.get("market_family"), opponent_factor=evidence.get("opponent_factor"))
            for key in ("duel_factor", "duel_attacker"):
                if evidence.get(key) is not None:
                    policy[key] = evidence[key]
            out[sid] = policy
        record["player_layer"] = {"status": "OK", "relinked_props": len(out),
                                  "priced_props": sum(1 for q in out.values() if q.get("p_model") is not None),
                                  "coverage": coverage,
                                  "league_history": league_report}
    except Exception as exc:  # noqa: BLE001 - informativo, nunca bloquea el cierre
        record["player_layer"] = {"status": "ERROR", "error": str(exc)[:300]}
        print(f"  [WARN] {target.get('fixture_id')}: capa de jugadores del refresh no calculada: {exc}")
    return out


def refresh(args, steps):
    _set_test_mode(args)
    now = steps._now_utc()
    root, run, slot, folder = _scope(args, steps, now)
    if args.manual_lineups_json and (args.lineup_mode != "xi-confirmado" or len(args.fixture_id) != 1):
        raise ValueError("MANUAL_LINEUPS_REQUIRE_XI_CONFIRMED_AND_ONE_FIXTURE_ID")
    packet_id, selections, shortlist_digest = _read_shortlist(steps, run, slot, folder, args.shortlist)
    if args.fixture_id:
        selections = [item for item in selections if item[0]["fixture_id"] in args.fixture_id]
        if not selections:
            raise ValueError("NO_SHORTLIST_CANDIDATES_FOR_REQUESTED_FIXTURE")
    if (args.lineup_mode == "xi-confirmado" and not args.manual_lineups_json and args.fixture_id
            and len(args.fixture_id) == 1):
        args.manual_lineups_json = _auto_manual_lineup(folder / "packets" / packet_id, args.fixture_id[0])
    output = _refresh_output_dir(folder / "packets" / packet_id / "refresh", now, args.lineup_mode, steps.trial.TZ)
    _, major = steps._load_major_doc(run)
    rows = steps._bwin_reconcile_records(run, major, now, min_lead_minutes=0)["all"]
    targets = {row["fixture_id"]: row for row in rows if row["identity_state"] == "VERIFIED"}
    by_fixture = defaultdict(list)
    for item in selections:
        by_fixture[item[0]["fixture_id"]].append(item)
    results = []
    refresh_props = {}
    for fid, previous in sorted(by_fixture.items(), key=lambda item: item[1][0][1]["kickoff_utc"]):
        target = targets.get(fid)
        event_output = output / str(fid)
        effective_mode = args.lineup_mode
        auto_lineup = None
        auto_lineup_reason = None
        if target is not None:
            event_output.mkdir(parents=True, exist_ok=True)
            _verify_fixture_schedule(steps, args, run, event_output, target, steps._now_utc())
        if args.lineup_mode == "auto" and target is not None:
            lineup_now = steps._now_utc()
            if target["temporal_eligible"] and _lead(steps, target, lineup_now) >= CONFIRMED_XI_MIN_LEAD:
                eid = target["bwin_event_id"]
                lineup_path = root / "outputs/matches" / eid / "market_phase2" / f"lineup_refresh_{eid}.json"
                try:
                    auto_lineup = _refresh_lineup(steps, args, run, event_output, target, previous, lineup_now, lineup_path)
                except (steps.StepError, OSError, ValueError, RuntimeError) as exc:
                    auto_lineup_reason = f"AUTO_LINEUP_CHECK_FAILED:{exc}"
            else:
                auto_lineup_reason = target.get("temporal_reason") or f"LINEUP_LEAD_BELOW_{CONFIRMED_XI_MIN_LEAD}"
            effective_mode = ("xi-confirmado" if auto_lineup and auto_lineup.get("confirmed_complete_22")
                              else "sin-xi")
        event_args = argparse.Namespace(**vars(args))
        event_args.lineup_mode = effective_mode
        eligible, pending, xi_sensitive = [], [], []
        for item, row, option in previous:
            reason = None
            if effective_mode == "sin-xi":
                # 2026-12-08: los colectivos sensibles al XI ya no se apartan. 2026-12-13: tampoco los props
                # de jugador: si el jugador no es titular Bwin/YoSports anula la apuesta (no hay riesgo), así
                # que se decide con el XI probable y el refresh de T-75 (solo-veto) vuelve a comprobar al titular.
                is_prop = _waits_for_confirmed_xi(option)
                if is_prop or item.get("requires_confirmed_xi", True) is not False:
                    xi_sensitive.append({"selection_id": item.get("selection_id"),
                                         "lineup_condition": item.get("lineup_condition"),
                                         "watch_players": item.get("watch_players") or [],
                                         "player_prop": bool(is_prop)})
            if reason:
                pending.append({**item, "reason": reason})
            else:
                eligible.append((item, row, option))
        try:
            if target is None:
                raise ValueError("FIXTURE_OR_BWIN_IDENTITY_NOT_VERIFIED_IN_RUN")
            result = _refresh_event(steps, event_args, root, run, event_output, target, eligible)
        except (steps.StepError, OSError, ValueError, RuntimeError) as exc:
            result = {"status": "ERROR_REINTENTABLE", "reason": str(exc)}
        record = {**_target_row(target or previous[0][1]), **_target_context(target), **result,
                  "financial_decision": None,
                  "requested_lineup_mode": args.lineup_mode, "effective_lineup_mode": effective_mode,
                  "auto_lineup_check_reason": auto_lineup_reason,
                  "fixture_schedule_check": (target or {}).get("fixture_schedule_check"),
                  "pending_lineup_candidates": pending,
                  "xi_sensitive_candidates": xi_sensitive}
        if target is not None and record.get("catalog"):
            refreshed = _refresh_player_layer(steps, event_args, root, run, target, record, event_output,
                                              steps._now_utc())
            if refreshed:
                refresh_props[fid] = refreshed
        from bet_engine.context.closing_brief import (
            audit_prefinalist_player_attributions,
            build_closing_brief,
        )

        packet_fixture = previous[0][1] if previous else None
        api_roster = ((record.get("lineup") or {}).get("api_roster")) or []
        linked_opts = (packet_fixture or {}).get("priced_and_linked_options") or []
        for comp in record.get("comparisons") or []:
            target_pid = (comp.get("player_evidence") or {}).get("player_id")
            comp["prefinalist_audit"] = audit_prefinalist_player_attributions(
                item=comp,
                home_name=str(record.get("home") or ""),
                away_name=str(record.get("away") or ""),
                api_roster=api_roster,
                linked_options=linked_opts,
                target_player_id=target_pid,
            )

        research_audit = steps._evaluate_research_inbox(
            _research_reports(output.parent.parent, root, record), record, steps._now_utc())
        research_path = event_output / "auditoria_informes.json"
        steps._atomic_json(research_path, research_audit)
        record["research"] = {
            "audit_path": str(research_path),
            **{key: len(research_audit[key]) for key in ("accepted", "rejected", "ignored")},
            "accepted_reports": [
                {"source": r.get("source"), "path": r.get("path"), "sha256": r.get("sha256"),
                 "fuentes_enlazadas": r.get("source_domains")}
                for r in research_audit["accepted"]
            ],
        }
        cat_doc = (
            steps._read_json(Path(record["catalog"]))
            if record.get("catalog") and Path(record["catalog"]).is_file()
            else None
        )
        brief_path = event_output / "brief_cierre.json"
        brief_doc = build_closing_brief(
            fixture_row=record,
            packet_fixture=packet_fixture,
            catalog_doc=cat_doc,
            research_audit=research_audit,
            **_initial_packet_brief_inputs(steps, previous),
        )
        steps._atomic_json(brief_path, brief_doc)
        record["brief_cierre"] = str(brief_path)
        results.append(record)
    summary = output / "cierre.json"
    published = steps._now_utc()
    for row in results:
        if row["status"] != "LISTO_REVISION_FINAL":
            continue
        if published > steps._now_utc(row["model_deadline_utc"]):
            minimum = _analysis_min(steps) if row["effective_lineup_mode"] == "sin-xi" else CONFIRMED_XI_MIN_LEAD
            row.update(status="CIERRE_OPERATIVO", reason=f"PUBLISHED_BELOW_T{minimum}")
        elif published > steps._now_utc(row["price_deadline_utc"]):
            row.update(status="PRECIO_PENDIENTE", reason="PRICE_EXPIRED_DURING_BATCH", price_status="SNAPSHOT_ONLY")
    bankroll_ref = float(getattr(args, "bankroll", 1000.0) or 1000.0)
    currency_ref = str(getattr(args, "currency", "EUR") or "EUR")
    boleta_json, boleta_md, boleta_doc = _finalize_quant_tickets_and_boleta(
        steps, output, slot, results, targets, by_fixture, published,
        bankroll=bankroll_ref, currency=currency_ref,
        prop_estimates=_merge_prop_estimates(
            _prop_estimates_from_packet(steps, folder / "packets" / packet_id / "lote.json"), refresh_props),
        eval_dir=run,
    )
    for row in results:
        estado_row = {
            k: v
            for k, v in row.items()
            if k not in {"execution_ticket", "financial_decision"}
        }
        if estado_row.get("comparisons"):
            estado_row["comparisons"] = [
                {ck: cv for ck, cv in comp.items() if ck != "quant_decision"}
                for comp in estado_row["comparisons"]
            ]
        steps._atomic_json(output / str(row["fixture_id"]) / "estado.json", estado_row)
        reason = f" | {row['reason']}" if row.get("reason") else ""
        mode = f" | modo={row.get('effective_lineup_mode')}" if args.lineup_mode == "auto" else ""
        fin = (f" | stake_motor={'0 (decide el cierre LLM)' if row['financial_decision'] == 'NO_BET' else row['financial_decision']}"
               if row.get("financial_decision") else "")
        print(f"[hour-batch-refresh] {row['fixture_id']} {row['status']}{mode}{fin}{reason}")
        if row.get("snapshot"):
            print(f"  snapshot_cierre [{row['fixture_id']}]: {row['snapshot']['path']}")
        if row.get("capture_error"):
            print(f"  error_captura [{row['fixture_id']}]: {row['capture_error']}")
        for comp in row.get("comparisons") or []:
            for w_msg in ((comp.get("prefinalist_audit") or {}).get("club_attribution_warnings")) or []:
                print(f"  [WARN] {row['fixture_id']}: {w_msg}")
        for alloc in (row.get("execution_ticket") or {}).get("allocations") or []:
            if alloc.get("decision") == "BET":
                print(
                    f"  [BET] {row['fixture_id']} · {alloc['market_header_literal']} -> {alloc['selection_literal']} "
                    f"@ {alloc['odd']:.2f} | EV={alloc['ev_model']:+.1%} | "
                    f"Stake={alloc['stake_pct_bank']:.2f}% ({alloc['stake_amount']:.2f} {currency_ref})"
                )
    shortlist_path = args.shortlist.expanduser().resolve()
    cierre_payload = {"packet_id": packet_id, "eval_dir": str(run), "hour_madrid": slot.isoformat(),
                      "shortlist_path": str(shortlist_path), "shortlist_sha256": shortlist_digest,
                      "evaluated_at_utc": published.isoformat(), "lineup_mode": args.lineup_mode,
                      "code_version": _code_version(root),
                      "bankroll_reference": bankroll_ref, "currency": currency_ref,
                      "boleta_json": str(boleta_json), "boleta_md": str(boleta_md),
                      "fixtures": results}
    steps._atomic_json(summary, cierre_payload)
    original = folder / "packets" / packet_id / "lote.json"
    if not _TEST_MODE:
        _ledger_sync_refresh(
            steps._read_json(original),
            [item for item, _, _ in selections],
            shortlist_path,
            cierre_doc=cierre_payload,
            cierre_path=summary,
            root=root,
            now_utc=published.isoformat(),
        )
    from bet_engine.ledger import flow_lanes

    # Misma hora que `check-cierre-decision` leerá en `evaluated_at_utc` de este refresh.
    value_frozen = flow_lanes.value_frozen(cierre_payload.get("evaluated_at_utc"))
    generated_prompts = []
    previous_by_fixture = {f.get("fixture_id"): f for f in (steps._read_json(original).get("fixtures") or [])}
    for row in results:
        event_output = output / str(row["fixture_id"])
        prompt = event_output / "revision_final_codex_argon.md"
        response = event_output / "resultado_cierre_llm.md"
        previous_close = None
        try:
            previous_close = _previous_close(output.parent, output, row["fixture_id"])
            if previous_close:
                previous_close["backup"] = _previous_backup(output.parent, output, row["fixture_id"])
        except OSError as exc:  # informativo: nunca bloquea el cierre
            print(f"  [WARN] {row['fixture_id']}: no se pudo leer el cierre anterior: {exc}")
        if previous_close:
            print(f"  [hour-batch-refresh] {row['fixture_id']}: cierre anticipado previo en "
                  f"{previous_close['refresh_id']} ({previous_close['decision']}): este cierre es solo-veto.")
        lines = [
            f"# Revisión final · {row['fixture_id']} · {row['home']} – {row['away']}", "",
            *_incomplete_packet_lines(row),
            *(_previous_close_lines(previous_close, value_frozen=value_frozen, lineup=row.get("lineup")) if previous_close else []),
            *(_MAIN_PICK_INTRO if value_frozen else []),
            f"Analiza exclusivamente el fixture {row['fixture_id']} y el Event ID {row['bwin_event_id']}. "
            "No incorpores candidatos, datos ni conclusiones de otros partidos del lote.",
            f"Usa el lote inicial `{original}` solo para localizar los datos y candidatos de este evento. "
            "Para la primera lectura consulta las fuentes originales y omite `model_evidence` y los veredictos de modelos.",
            f"Inicio {row['kickoff_madrid']} · estado operativo {row['status']} · {row.get('reason') or 'sin motivo adicional'}.",
            f"Modalidad solicitada {args.lineup_mode}; modalidad efectiva para este evento "
            f"{row.get('effective_lineup_mode', args.lineup_mode)}.",
            "## 1. Evaluación independiente", "",
            "Antes de abrir `cierre.json`, `boleta_ejecucion.json` o Shadow, empieza por el dossier compacto pre-verificado "
            f"`{row.get('brief_cierre') or (event_output / 'brief_cierre.json')}` (libre de veredictos financieros; contiene hashes verificados, "
            "políticas comerciales Bwin/Opta, señales tácticas del encuentro, muestra enriquecida por rival/marcador/formación, "
            "auditoría de club/banquillo del prefinalista y tablero post-XI de líneas colectivas y props de los 22 titulares) "
            "y formula la mejor tesis futbolística y su contraescenario.",
            "**Tu papel es el de analista de entrenador, no el de modelo.** No calcules probabilidades, medias ni EV: "
            "esos números ya los calculó el motor y los tienes en la sección 2. Lo que el motor no ve y tú sí: "
            "quién juega y en qué rol, bajas y herederos, qué necesita cada equipo según el reglamento y la "
            "clasificación, guion probable por marcador (0-0 al 60', gol temprano, prórroga), cansancio y rotaciones, "
            "árbitro y clima. Redacta esa lectura antes de mirar los números.",
            *_closing_method_lines(row),
            "Verifica identidad, corte, periodo, alcance, línea, política de liquidación y precio literal del mismo contrato en el TXT. "
            "Distingue muestra y patrón descriptivo de estimación probabilística y precio. Una línea vecina o pivote post-XI requiere evaluación propia.",
            "En sin-xi (picks tempranos: lo normal es que aún no haya alineaciones y **eso no es motivo de NO_BET ni de "
            "dejar el candidato pendiente**), decide con el **XI probable**: el de las previas y el research, las bajas "
            "confirmadas y el patrón de rotación del entrenador. Escribe qué XI das por hecho y qué variante plausible "
            "rompería la tesis. Si una variante con probabilidad real la rompe, recógelo como `context_factor` negativo "
            "(o veta si es la más probable), no como falta de datos. Los `xi_sensitive_candidates` se deciden igual, con "
            "ese XI probable; el refresh de T-75 (modo solo-veto) los contrastará con el XI real. Los props de jugador "
            "también llegan en `xi_sensitive_candidates` (`player_prop: true`): si el jugador no es titular la casa anula "
            "la apuesta, así que no es riesgo; razona su rol probable y vétalo si el XI probable lo deja fuera. "
            "En xi-confirmado, comprueba las condiciones de la tesis con la alineación registrada: posición real en el dibujo, "
            "emparejamientos frente a titulares reales del rival (descartando argumentos basados en jugadores que quedaron en el banquillo), "
            "riesgo de sustitución temprana y coherencia entre muestra larga y ventana reciente (últimas 3 y 5 titularidades).",
            f"Informes externos aceptados {row['research']['accepted']}. Su ausencia solo reduce la cobertura. "
            f"Consulta `{row['research']['audit_path']}` para fuentes repetidas, contradicciones y motivos de rechazo. "
            "Integra solo informes aceptados cuyo hash coincida. La fecha declarada por el proveedor no acredita por sí sola cuándo se produjo la ejecución.",
        ]
        for acc_rep in (row.get("research") or {}).get("accepted_reports") or []:
            lines.append(f"- Informe cualitativo aceptado ({acc_rep['source']}): `{acc_rep['path']}` · SHA-256 `{acc_rep['sha256']}`.")
            if acc_rep.get("fuentes_enlazadas") == 0:
                lines.append("  - **SIN FUENTES ENLAZADAS:** nadie puede comprobar lo que afirma. Trata sus bajas, alineaciones y "
                             "árbitro como `NO_VERIFICADO` salvo que los confirme la ficha u otro informe, y no los uses "
                             "para sumar puntos en `context_factors`.")
            lines.extend(_research_contrast_lines(acc_rep.get("path")))
        if row.get("brief_cierre"):
            lines.append(f"- Dossier compacto de cierre (inicio rápido sin anclaje) `{row['brief_cierre']}`.")
        initial_dossier = ((previous_by_fixture.get(row["fixture_id"]) or {}).get("match_dossier") or {})
        if not initial_dossier.get("path_md"):
            initial_dossier = _late_dossier(original.parent / "events" / str(row["fixture_id"]))
        if initial_dossier.get("path_md"):
            lines.append(
                f"- Ficha profunda del partido `{initial_dossier['path_md']}` (suficiencia {initial_dossier.get('sufficiency')}): "
                "historial partido a partido con entrenador, sistemas, minutos de goles y rojas, altitud, xG y guiones. "
                "Contrasta el XI confirmado con los habituales y el sistema de la ficha, y razona el guion probable como "
                "analista de estos dos equipos. Señales: " + ("; ".join(initial_dossier.get("context_flags") or []) or "ninguna") + ".")
        if row.get("snapshot"):
            lines.append(f"- Captura usada `{row['snapshot']['path']}` · {row['snapshot']['captured_at_utc']} UTC. "
                         f"Estado del precio: {row.get('price_status', 'PRECIO_PENDIENTE_DE_VERIFICACION')}.")
        if row.get("catalog"):
            lines.append(f"- Catálogo de cierre `{row['catalog']}`.")
        if row.get("lineup"):
            lineup = row["lineup"]
            if lineup.get("artifact_path"):
                lines.append(f"- Registro XI `{lineup['artifact_path']}`.")
            published = {"estado": lineup["lineup_status"], "fuente": lineup["lineup_evaluation"].get("official_source_tier"),
                         "formaciones": lineup.get("formations"), "entrenadores": lineup.get("coaches") or {},
                         "vigilados": lineup.get("player_exposure_roles"),
                         "titulares": [p for p in lineup.get("api_roster", []) if p["role"] == "TITULAR"]}
            lines.append("- XI " + json.dumps(published, ensure_ascii=False))
        lines.extend(_duel_and_referee_lines(row))
        lines.extend(["", "## 2. Números del motor (no los recalcules)", ""])
        numbers_doc = None
        if row.get("engine_numbers") and Path(row["engine_numbers"]).is_file():
            numbers_doc = steps._read_json(Path(row["engine_numbers"]))
        if numbers_doc:
            from bet_engine.context.engine_numbers import candidate_summary_lines

            lines.append(
                f"Tabla completa en `{row['engine_numbers']}`: para cada selección con precio verificado, cuota, "
                "probabilidad de equilibrio, mercado sin margen, motor (con banda y calibración), estado de la "
                "política"
                + (" y **ancla**. " if value_frozen else ", **ancla** y puntos de contexto que harían falta para un PICK_LLM. ")
                + "Es grande: busca las "
                "filas por `selection_id` en vez de leerla entera. "
                + ("El **ancla** es la probabilidad de partida del motor o, sin calibración, la del precio sin margen movida "
                   "por los datos; las columnas `pp_para_pick_llm` y `pp_hasta_ev_minimo` no se usan."
                   if value_frozen else numbers_doc.get("regla_ancla", "")))
            if numbers_doc.get("referencias_externas_adjuntas"):
                lines.append("**Referencia de casa afilada (Pinnacle vía The Odds API).** "
                             + numbers_doc.get("referencia_externa_nota", ""))
                lines.extend(_external_value_lines(numbers_doc, value_frozen=value_frozen))
            lines.extend(candidate_summary_lines(numbers_doc, value_lane=not value_frozen)
                         or ["- Ningún candidato tiene precio verificado con número del motor: consulta la tabla completa."])
            from bet_engine.context import paper_pick_rules
            from bet_engine.ledger import store

            board = [r for r in numbers_doc.get("props_para_pick_secundario") or []
                     if str(r.get("familia") or "PLAYER_SCORER").upper() in paper_pick_rules.SECONDARY_PROP_FAMILIES]
            if board:
                lines.extend(["", "### Props de jugador para el pick secundario (motor vs precio)", "",
                              "Por familia, los props con más diferencia entre la p del motor (tasa por 90' del "
                              "jugador encogida hacia su posición, con lo que concede el rival y calibrada fuera de "
                              "muestra: `config/player_props.json`) y el precio sin margen. Una ventaja grande con "
                              "pocos minutos de muestra es una racha, no un hecho. Léelos como entrenador: rol en "
                              "el XI, rival directo, árbitro, minutos esperados. Las filas **[delantero, sin ventaja del motor]** "
                              "son delanteros que el tablero antes ocultaba por tener poca o negativa ventaja: el motor "
                              "no ve su rol en el XI, el duelo ni el guion, así que solo se eligen con un motivo propio "
                              "(sin él, el motor manda). Van en papel y el ledger mide si ese contexto acierta más que "
                              "el precio.", ""])
                for r in board:
                    lines.append(
                        f"- {'**[delantero, sin ventaja del motor]** ' if r.get('contexto_delantero') else ''}"
                        f"`{r['selection_id']}` · {r['mercado']} → {r['seleccion']} @ {r['cuota']} · motor "
                        f"{r['p_motor']:.0%} vs precio {r['p_precio']:.0%} ({r['ventaja_pp']:+.1f} pp) · tasa/90 "
                        f"{r.get('tasa_90')} ({r.get('minutos_muestra')} min) · rival ×{r.get('factor_rival')} · "
                        f"u5 {r.get('u5_aciertos')}/5 · u3 {r.get('u3_aciertos')}/3 · pos {r.get('posicion')}")
            from bet_engine.context import backup_pick
            rows = numbers_doc.get("filas") or []
            offered = [e.get("market_family") for e in (steps._read_json(Path(row["catalog"])) or {}).get("entries") or []] \
                if row.get("catalog") and Path(row["catalog"]).is_file() else None
            # Sin catálogo no se afirma que falte un tema.
            status = backup_pick.theme_status(rows, offered) if offered else None
            lines.extend(backup_pick.board_lines(backup_pick.board(rows), status))
            lines.extend(paper_pick_rules.instruction_lines(
                paper_pick_rules.family_track_record(store.default_db_path(Path(steps.__file__).resolve().parent))))
            lines.extend(_rare_markets_lines(steps, row, numbers_doc, event_output))
        else:
            lines.append("- `numeros_motor.json` no disponible para este fixture: sin ancla del motor no se puede elegir "
                         "pick principal; responde NO_BET." if value_frozen else
                         "- `numeros_motor.json` no disponible para este fixture: sin ancla del motor no hay PICK_LLM "
                         "posible; decide entre NO_BET y la ratificación de la boleta.")
        lines.extend(_main_pick_block_lines(summary) if value_frozen else [
            "Si un candidato dice **stake del motor posible: NO**, la boleta le dará stake 0 pase lo que pase: no "
            "es un fallo del flujo ni hay que repetir el cálculo. **Ese stake 0 no es un veredicto sobre el partido:** "
            "la boleta y el `match_decision` del motor solo dicen que esa familia no tiene calibración para apostar "
            "con dinero del motor; la decisión del partido es tuya y parte de tu lectura. No cites la boleta, el "
            "`execution_ticket` sin asignaciones ni la clasificación del Shadow como motivo de veto. Tus salidas son "
            "PICK_LLM (si el contexto justifica los puntos que faltan), pivote en papel o NO_BET, este último con "
            "motivo futbolístico o de precio propio.",
            "", "## 3. Contraste con Shadow, pre-boleta cuantitativa y cierre", "",
            f"Después de la evaluación independiente, lee `{summary}` solo para este fixture y revisa `comparisons` y `execution_ticket`. "
            "Ten presente la arquitectura de **dos carriles** del sistema para no confundir coberturas distintas con contradicciones internas:",
            "- **Carril 1 (`QUANT_CALIBRATED` / Shadow `cmd_model`):** evalúa mercados colectivos con contrato estándar `VERIFIED_STANDARD` "
            "(ej. `GOALS_FT`). Aquí `shadow_evaluation` figura como `EVALUATED`. Actúa como auditor contextual: ratifica como `PICK` "
            "si el precio sigue vigente y el XI/contexto no rompe el mecanismo; veta (`NO BET`) o rebaja si bajas, rotaciones o clima invalidan la muestra.",
            "- **Carril 2 (`TACTICAL_PROP_LLM_GATED` / Props y mercados tácticos):** `cmd_model` no modela props de jugador ni tarjetas, "
            "por lo que `shadow_evaluation` marca `NOT_EVALUATED` (`SETTLEMENT_UNVERIFIED` o `MARKET_NOT_MODELED`). "
            "Eso **no** contradice a `quant_decision` ni a `execution_ticket`: en este carril `quant_decision` ofrece una **pre-autorización paramétrica base** "
            "(con stake acotado <=0.75%) sujeta obligatoriamente a tu validación táctica.",
            "- **Regla de decisión en Carril 2:** `SETTLEMENT_UNVERIFIED` indica que falta reconciliación empírica automática API-Football↔Opta, "
            "no veto ciego automático cuando el contrato comercial de Bwin es claro para un titular confirmado. "
            "Puedes aprobar `PICK_TACTICO_PROP` (stake acotado `0.25%–0.75%`, dejando constancia de liquidación Opta) **solo si se cumplen a la vez**: "
            "(1) precio literal vigente sobre `min_acceptable_odd`, (2) ventaja sostenida tanto en la muestra acumulada como en la ventana reciente "
            "(últimas 3–5 titularidades, salvo causa puntual documentada que hoy no aplique), y (3) encaje táctico real en el XI confirmado "
            "(rol efectivo, rivales titulares en su zona, minutaje esperado y árbitro/clima). "
            "Si falla la ventana reciente o el XI desmonta el mecanismo, **veta la pre-boleta** (`NO BET` o `SOLO CANDIDATO EXPLORATORIO`, stake `0`) "
            "con fundamento deportivo/muestral explícito.",
            "Para cada candidato registra la tesis deportiva, la evidencia financiera, el carril (`Shadow` vs `quant_decision`) y el estado operativo. "
            "Aplica el límite de vigencia de la captura y el margen anterior al kickoff; si el margen se agotó o hay bloqueo de identidad, "
            "emite únicamente auditoría retrospectiva sin recomendación ejecutable.",
        ])
        lines.extend([
            f"Escribe exclusivamente en `{response}` y presenta a lo sumo una selección final. Conserva resultados existentes y usa un sufijo si hace falta.",
            (_MAIN_PICK_JSON if value_frozen else
             "Cierra el documento con un bloque ```json``` (el ÚLTIMO del archivo) con exactamente estas claves: "
             '`{"decision": "PICK|PICK_TACTICO_PROP|PICK_LLM|SOLO_CANDIDATO_EXPLORATORIO|NO_BET", "selection_id": "<selection_id de comparisons>", '
             '"stake_pct": 0.0, "veto_reasons": ["..."], "ratifies_quant_decision": true|false}`. '
             "`stake_pct` debe ser 0.0 si decision es NO_BET o SOLO_CANDIDATO_EXPLORATORIO. `selection_id` puede ser "
             "null solo en esos dos casos si el veto es global al partido (varios candidatos, ninguno elegido); "
             "PICK y PICK_TACTICO_PROP siempre lo exigen. "
             "Un formato distinto se marca INVALIDO_FORMATO y no se audita como decisión válida. ")
            + "Opcional: si tu lectura futbolística señala otro mercado del catálogo mejor que el candidato "
            "(cualquier mercado y cualquier cuota que tu lectura sostenga, incluido un «Menos de» o una cuota de 3,00; "
            "uno por guion), añade "
            '`"paper_pivots": [{"selection_id": "<selection_id de catalogo_cierre.json>", "reason": "..."}]` '
            "(máximo 3). Es solo registro en papel: no lleva stake, no cambia la decisión ni la regla de monotonía; "
            "sirve para medir si tus pivotes baten al mercado. Ejecuta `check-cierre-decision` con `--cierre-json` "
            "para registrarlos en el ledger. "
            "Opcional también, **pick secundario** (el pick arriesgado o «rescatable»: goleador "
            "o cualquier otra selección del catálogo, sin tope de cuota; desde el 2026-12-11 ni tarjeta, tiros, faltas, "
            "entradas ni asistencias de jugador, que acertaron 1/19), aparte de la decisión principal y "
            "aunque esta sea NO_BET: "
            '`"pick_secundario": [{"selection_id": "<selection_id de catalogo_cierre.json>", "reason": "..."}]` '
            "(máximo 2). **Solo en papel** (decisión del usuario 2026-12-10: 4/28, −19,5 u): sin stake ni dinero, se mide en el ledger. **No hace "
            "falta que tenga número del motor** (decisión del usuario 2026-12-09): basta con que haya datos y un "
            "razonamiento, p. ej. un lateral de circunstancias contra un regateador de la tabla de duelos aunque el "
            "lateral tenga pocos minutos. Sin número, el ledger lo mide contra el precio. Elígelo por lectura de "
            "entrenador (rol en el XI, rival directo que regatea o recibe faltas, árbitro, penaltis, minutos) y "
            "explica en `reason` los datos que lo sostienen; si ninguno destaca, no lo pongas. Bwin anula el prop "
            "si el jugador no es titular.",
            "- " + _backup_pick_instruction(),
            "- " + lineup_dependency.INSTRUCTION,
            "- " + reason_check.INSTRUCTION,
            "- **Pick principal (`pick_respaldo`) de un cierre anterior:** si ya había uno y ahora no lo sostienes ni eliges otro, escribe "
            "`\"respaldo_descartado\": \"motivo\"`: deja de ser jugable. Si no pudiste revisarlo, no pongas la clave.",
            "- **Informes usados:** añade `\"informes_usados\": [\"<nombre del archivo>\"]` con los informes aceptados en los "
            "que te apoyas (`[]` si ninguno).",
            "- **Firma del analista:** añade al bloque JSON final `\"analista\": \"gemini_carbon\"`, "
            "`\"deepseek_api\"` o `\"claude_code\"` (quién escribe este cierre). Se usa para medir qué analista "
            "acierta más; la consola o el hook de Claude Code la graban también solos.",
            "- **Bajas y herederos:** con el XI confirmado, di quién ocupa el puesto de cada baja habitual de la ficha "
            "(bloques 'Sin <jugador>') y si eso abre o cierra algún prop o mercado de córners/goles; cita la muestra "
            "'sin él' y su tamaño (MUESTRA_INSUFICIENTE no prueba nada).",
        ])
        if not value_frozen:
            lines.extend([
                "- **PICK_LLM (pick propio, sin stake del motor):** que la boleta del motor tenga stake 0 **no decide por ti** "
                "ni es motivo de NO_BET. Tú no escribes una probabilidad: partes del **ancla** de `numeros_motor.json` y la "
                "ajustas con `\"context_factors\": [{\"factor\": \"...\", \"pp\": +2.0, \"evidence\": \"...\", "
                "\"en_precio\": false}]` "
                "(1 a 5 hechos de entrenador que el precio puede no recoger: bajas, rol real, incentivo de clasificación, "
                "descanso, árbitro, clima; cada uno entre -5 y +5 puntos porcentuales, suma entre -10 y +10, con su fuente "
                "en `evidence`). Ajusta en la dirección que diga el contexto, también hacia abajo. Usa "
                "`\"decision\": \"PICK_LLM\"` con el `selection_id` de `catalogo_cierre.json` y `\"stake_pct\": 0.0` "
                "solo si la suma alcanza los puntos que pide `pp_para_pick_llm` (EV >= +3 % y nunca menos de +2 pp fuera de "
                "precio, aunque el ancla ya llegue sola). `check-cierre-decision "
                "--cierre-json` calcula p = ancla + ajustes, rechaza el PICK_LLM sin ancla, sin esa ventaja, sin contexto "
                "propio o de un jugador "
                "no titular, y lo registra en el ledger a unidad fija (el importe lo decide el usuario) para medir acierto, "
                "ROI, CLV y si tus ajustes mejoran al ancla.",
                "- **`context_factors` siempre, también en NO_BET y SOLO_CANDIDATO_EXPLORATORIO** (con el `selection_id` "
                "del candidato): `check-cierre-decision --cierre-json` registra tu ajuste en el ledger (`AJUSTE_LLM`, sin "
                "stake) y `tools/ledger_cli.py pivots-report` mide si el contexto mejora al ancla. Sin factores tu lectura "
                "no se puede medir.",
                "- **`en_precio` en cada factor:** `true` si la cuota ya lo recoge (baja anunciada en rueda de prensa días "
                "antes, cuota que ya se movió tras el XI o la noticia); `false` solo si es un hecho que el precio "
                "plausiblemente no refleja. Un factor `en_precio: true` cuenta 0 pp aunque escribas otro valor: déjalo "
                "solo como constancia. No equilibres por inercia: si los hechos nuevos empujan todos hacia un lado, "
                "el ajuste va hacia ese lado; si no hay hechos nuevos, el ajuste es 0 y eso también es un resultado.",
            ])
        if row.get("model_json"):
            lines.append(f"- Diagnóstico Shadow `{row['model_json']}`.")
            lines.append(f"- Límites UTC · margen de modelo {row['model_deadline_utc']} · vigencia de captura {row['price_deadline_utc']}.")
        instruction_file, instruction = _write_agent_prompt(
            prompt, response, lines, instruction_name=f"instruccion_cierre_llm_{row['fixture_id']}.txt")
        generated_prompts.append((row, prompt, response, instruction_file, instruction))
    print(f"  cierre_json: {summary}")
    print(f"  boleta_ejecucion_md: {boleta_md}")
    print(f"  boleta_ejecucion_json: {boleta_json}")
    if not generated_prompts:
        print("  prompts_finales: ninguno (el shortlist no produjo eventos)")
    for row, prompt, response, instruction_file, instruction in generated_prompts:
        print(f"  prompt_cierre_llm [{row['fixture_id']}]: {prompt}")
        print(f"  resultado_cierre_llm [{row['fixture_id']}]: {response}")
        print(f"  archivo_instruccion_cierre_llm [{row['fixture_id']}]: {instruction_file}")
        print(f"  instruccion_cierre_llm [{row['fixture_id']}]: {instruction}")
    return 0


def settle(args, steps):
    """Liquida contra el marcador final real cada selección evaluada (BET o NO_BET) de un
    fixture del lote (hallazgo 5, auditoría hour_batches 2026-12-02).

    Usa el último `cierre.json` de refresh para ese fixture y una sola llamada a
    `fixtures?id=` (--confirm-external), igual que el refresco de kickoff del hallazgo 7.
    Escribe `liquidacion.json` de forma append-only (falla si ya existe) junto al cierre
    liquidado, con su sha256 para trazabilidad. Solo cubre las familias derivadas de la
    grilla de goles (GOALS_FT/GOALS_TEAM, MATCH_RESULT_1X2, DOUBLE_CHANCE, BTTS, DNB,
    MULTIGOAL_TEAM, RESULT_AND_GOALS); el resto queda NOT_SUPPORTED explícito, nunca
    liquidado a ciegas.
    """
    from bet_engine.context.cierre_decision_schema import validate_cierre_llm_markdown
    from bet_engine.markets.goal_grid_settlement import settle_selection_record

    now = steps._now_utc()
    root, run, slot, folder = _scope(args, steps, now)
    candidates = [
        (path, row)
        for path in sorted(folder.glob("packets/*/refresh/*/cierre.json"))
        for row in steps._read_json(path).get("fixtures") or []
        if row.get("fixture_id") == args.fixture_id
    ]
    if not candidates:
        raise ValueError(f"NO_CIERRE_JSON_FOR_FIXTURE:{args.fixture_id}")
    cierre_path, fixture_row = max(candidates, key=lambda c: c[0].parent.name)
    event_output = cierre_path.parent / str(args.fixture_id)
    settlement_path = event_output / "liquidacion.json"
    if settlement_path.is_file():
        print(f"[hour-batch-settle] {args.fixture_id} ya liquidado: {settlement_path}")
        return 0
    if not args.confirm_external:
        raise ValueError("SETTLE_REQUIRES_CONFIRM_EXTERNAL: usa --confirm-external para consultar fixtures?id=")

    payload = _fetch_fixture(args.fixture_id)
    resp = (payload or {}).get("response") or []
    if not resp:
        raise ValueError(f"FIXTURE_API_EMPTY_RESPONSE:{args.fixture_id}")
    # API-Football puede invertir local/visitante tras el partido (sede neutral): orden prepartido.
    from bet_engine.ledger import match_orientation, store as ledger_store
    reference = match_orientation.reference_ids(ledger_store.default_db_path(root), [args.fixture_id])
    fx = match_orientation.orient_api_fixture(resp[0], reference.get(args.fixture_id))
    if fx is None:
        raise ValueError(f"FIXTURE_TEAMS_MISMATCH:{args.fixture_id}")
    status = ((fx.get("fixture") or {}).get("status") or {}).get("short")
    if status not in ("FT", "AET", "PEN"):
        raise ValueError(f"FIXTURE_NOT_FINISHED:{status}")
    # Los mercados FT de Bwin liquidan a 90' + descuento. En AET/PEN, fx["goals"] de
    # API-Football trae el marcador tras la prórroga (120'), no el reglamentario: hay que
    # usar fx["score"]["fulltime"] siempre, nunca "goals" (corrección de revisión, bug crítico:
    # con escritura append-only, un partido con prórroga quedaba liquidado mal para siempre).
    fulltime = ((fx.get("score") or {}).get("fulltime")) or {}
    hg, ag = fulltime.get("home"), fulltime.get("away")
    if not isinstance(hg, int) or not isinstance(ag, int):
        raise ValueError("FIXTURE_API_MISSING_FULLTIME_SCORE")

    comparisons = fixture_row.get("comparisons") or []
    allocations = (fixture_row.get("execution_ticket") or {}).get("allocations") or []
    alloc_by_id = {a.get("selection_id"): a for a in allocations}
    settled = [
        settle_selection_record(c, hg=hg, ag=ag, allocation=alloc_by_id.get(c.get("selection_id")))
        for c in comparisons
    ]

    # Veredicto del LLM (hallazgo 10), si ya está escrito y es válido: una liquidación sin
    # esto solo dice si la línea salió verde o roja, no si el LLM mejoró o empeoró a Shadow.
    llm_decision = None
    llm_response_path = event_output / "resultado_cierre_llm.md"
    if llm_response_path.is_file():
        offered_ids = {c.get("selection_id") for c in comparisons if c.get("selection_id")}
        llm_decision = validate_cierre_llm_markdown(
            llm_response_path.read_text(encoding="utf-8"), offered_selection_ids=offered_ids,
            allocations=allocations,
        )

    doc = {
        "schema_version": "1.1-hour-batch-settlement",
        "fixture_id": args.fixture_id,
        "cierre_json_path": str(cierre_path),
        "cierre_json_sha256": steps._sha256_file(cierre_path),
        "final_score": {"hg": hg, "ag": ag, "status": status},
        "llm_decision": llm_decision,
        "api_response_sha256": hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(),
        "settled_at_utc": steps._now_utc().isoformat(),
        "selections": settled,
    }
    event_output.mkdir(parents=True, exist_ok=True)
    try:
        with settlement_path.open("xb") as fh:
            fh.write(json.dumps(doc, indent=2, ensure_ascii=False).encode("utf-8"))
    except FileExistsError:
        print(f"[hour-batch-settle] {args.fixture_id} ya liquidado: {settlement_path}")
        return 0

    n_settled = sum(1 for s in settled if s["status"] == "SETTLED")
    n_unsupported = len(settled) - n_settled
    _ledger_sync_settlement(settlement_path, root=root)
    print(f"[hour-batch-settle] {args.fixture_id} marcador={hg}-{ag} liquidadas={n_settled} no_soportadas={n_unsupported}")
    print(f"  liquidacion_json: {settlement_path}")
    return 0


def _ledger_sync_prepare(run_dir, packet, candidates, shortlist_path, *, root=None, now_utc=None,
                          exploratory_candidates=None):
    """Sincroniza corrida, fixtures, capturas/cuotas Bwin y prefinalistas PYTHON (no bloqueante).
    `exploratory_candidates` (Paso 4) marca esas filas con tier='B' en `observations`."""
    try:
        from bet_engine.ledger import store
        from bet_engine.ledger.sync import (
            ingest_lote_doc,
            ingest_lote_observations,
            ingest_run_metadata,
            sync_shortlist_to_db,
        )

        db_path = store.default_db_path(root)
        if run_dir is not None:
            ingest_run_metadata(run_dir, db_path)
        lote_res = ingest_lote_doc(packet, db_path)
        cand_res = sync_shortlist_to_db(
            packet,
            candidates,
            shortlist_path,
            db_path=db_path,
            origin="PYTHON",
            now_utc=now_utc,
        )
        tier_by_key = {
            (c["fixture_id"], c["selection_id"]): "B" for c in (exploratory_candidates or [])
        }
        obs_res = ingest_lote_observations(packet, db_path, tier_by_key=tier_by_key)
        print(
            f"[ledger-db] prepare {db_path} | fixtures={lote_res['fixtures_upserted']} "
            f"| quotes=+{lote_res['quotes_inserted']} "
            f"| PYTHON +{cand_res['inserted']}/~{cand_res['updated']} "
            f"| observations +{obs_res['inserted']}/~{obs_res['updated']}"
        )
    except Exception as exc:  # pragma: no cover - no debe bloquear la preparación horaria
        print(f"[ledger-db] Aviso: no se pudo guardar prepare en SQLite ({exc})")


def _ledger_sync_shortlist(packet, candidates, shortlist_path, *, origin=None, root=None, now_utc=None):
    """Sincroniza candidatos prefinalistas en la base SQLite del proyecto (no bloqueante)."""
    try:
        from bet_engine.ledger.sync import sync_shortlist_to_db

        res = sync_shortlist_to_db(
            packet,
            candidates,
            shortlist_path,
            root=root,
            origin=origin,
            now_utc=now_utc,
        )
        print(
            f"[ledger-db] {res['origin']} {res['db_path']} "
            f"(+{res['inserted']}/~{res['updated']})"
        )
    except Exception as exc:  # pragma: no cover - no debe bloquear el flujo horario
        print(f"[ledger-db] Aviso: no se pudo guardar prefinalistas en SQLite ({exc})")


def _ledger_sync_refresh(packet, candidates, shortlist_path, *, cierre_doc, cierre_path, root=None, now_utc=None):
    """Sincroniza candidatos y observaciones de cierre.json en SQLite (no bloqueante)."""
    try:
        from bet_engine.ledger import store
        from bet_engine.ledger.sync import ingest_cierre_file, sync_shortlist_to_db

        db_path = store.default_db_path(root)
        cand_res = sync_shortlist_to_db(
            packet,
            candidates,
            shortlist_path,
            db_path=db_path,
            cierre_doc=cierre_doc,
            now_utc=now_utc,
        )
        obs_res = ingest_cierre_file(cierre_path, db_path)
        print(
            f"[ledger-db] cierre {db_path} | candidatos +{cand_res['inserted']}/~{cand_res['updated']} "
            f"| observaciones +{obs_res['inserted']}/~{obs_res['updated']}"
        )
    except Exception as exc:  # pragma: no cover - no debe bloquear el cierre horario
        print(f"[ledger-db] Aviso: no se pudo guardar cierre en SQLite ({exc})")


def _ledger_sync_settlement(settlement_path, *, root=None):
    """Sincroniza liquidacion.json en SQLite (no bloqueante)."""
    try:
        from bet_engine.ledger import store
        from bet_engine.ledger.paper_settlement import settle_paper_observations
        from bet_engine.ledger.sync import ingest_settlement_file

        db_path = store.default_db_path(root)
        res = ingest_settlement_file(settlement_path, db_path)
        print(
            f"[ledger-db] liquidacion {db_path} | liquidadas={res['settled']} "
            f"sin_cierre_previo={res['missing_in_ledger']}"
        )
        # El liquidacion.json recién escrito es, además, una fuente local más de marcador final
        # para otras observaciones "paper" pendientes del mismo fixture (Paso 3).
        paper_res = settle_paper_observations(db_path, outputs_root=root / "outputs" if root else None)
        print(
            f"[ledger-db] settle-paper {db_path} | liquidadas={paper_res['settled']} "
            f"void={paper_res['void']} sin_marcador={paper_res['sin_marcador']}"
        )
    except Exception as exc:  # pragma: no cover - no debe bloquear la liquidación
        print(f"[ledger-db] Aviso: no se pudo guardar liquidación en SQLite ({exc})")


# Captura de cierre (decisión del usuario, 2026-12-11): el respaldo y el resto de picks se registran con la
# cuota del último refresh y no había ninguna captura posterior antes del inicio, así que casi ninguno tenía
# CLV (0 de 19 respaldos). Este paso vuelve a capturar la casa activa poco antes del inicio, solo de los
# partidos con picks pendientes en el ledger, y deja el CLV provisional; `settle-paper` lo confirma.
CLOSE_CAPTURE_MAX_LEAD = 30
CLOSE_CAPTURE_MIN_LEAD = 2
# Margen para ofrecer «volver a ejecutar este partido» si la casa retiró un pick (refresh sin-xi + cierre del LLM +
# llm-import): el refresh admite hasta T-5 y el LLM tarda unos minutos, así que por debajo de esto no se ofrece.
REPICK_MIN_LEAD = 15
CLOSE_CAPTURE_STAGE = "CIERRE_MERCADO"


def close_capture(args, steps):
    """Captura de cierre con un único proceso a la vez: el botón de la consola y la tarea automática
    (`tools/close_auto.py`) pueden coincidir y ambos escriben en el ledger; el segundo espera."""
    import fcntl

    from bet_engine.ledger import store

    db = args.db.expanduser().resolve() if getattr(args, "db", None) else store.default_db_path(args.root)
    db.parent.mkdir(parents=True, exist_ok=True)
    with (db.parent / ".close_capture.lock").open("w") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        return _close_capture(args, steps)


def _close_capture(args, steps):
    from bet_engine.ledger import llm_pivots, placed_bets, store, sync

    now = steps._now_utc()
    root, run, slot, folder = _scope(args, steps, now)
    latest = {}
    for path in sorted(folder.glob("packets/*/refresh/*/cierre.json")):
        for row in steps._read_json(path).get("fixtures") or []:
            fid = row.get("fixture_id")
            if fid is not None and row.get("bwin_event_id") and (fid not in latest or path.parent.name >= latest[fid][0]):
                # cierre.json solo trae partidos con vínculo verificado, pero no guarda `identity_state`,
                # que _resolve_odds_snapshot exige: sin esto la captura acababa en KeyError.
                latest[fid] = (path.parent.name, {"identity_state": "VERIFIED", **row})
    db = args.db.expanduser().resolve() if getattr(args, "db", None) else store.default_db_path(root)
    wanted = set(args.fixture_id or [])
    pending = {r["fixture_id"] for r in llm_pivots.pivots(db, "settlement_status IS NULL")} if db.is_file() else set()
    max_lead = args.max_lead if args.max_lead is not None else CLOSE_CAPTURE_MAX_LEAD
    plan, skipped = [], []
    for fid, (_, row) in sorted(latest.items()):
        if wanted and fid not in wanted:
            continue
        lead = _lead(steps, row, now)
        if fid not in pending:
            skipped.append((fid, "SIN_PICKS_PENDIENTES"))
        elif lead < CLOSE_CAPTURE_MIN_LEAD:
            skipped.append((fid, f"EMPEZADO_O_A_MENOS_DE_{CLOSE_CAPTURE_MIN_LEAD}_MIN"))
        elif lead > max_lead and not wanted:
            skipped.append((fid, f"FALTAN_{lead:.0f}_MIN (captura a <= {max_lead} min del inicio)"))
        else:
            plan.append(row)
    print(f"[hour-batch-close-capture] {slot:%Y-%m-%d %H:%M} · {len(plan)} partido(s) a capturar")
    for fid, reason in skipped:
        print(f"  omitido {fid}: {reason}")
    if plan and not args.confirm_external:
        print("  sin --confirm-external no se abre la casa: vuelve a lanzarlo con --confirm-external")
        return 0
    out_dir = folder / "close_capture" / now.strftime("%Y-%m-%d_%H-%M-%S")
    withdrawn: list[dict] = []
    key_player_alerts: list[dict] = []
    for row in plan:
        fid = int(row["fixture_id"])
        try:
            snapshot = _capture(steps, root, run, row, min_lead=0)
            catalog = _catalog(row, snapshot)
        except (steps.StepError, OSError, ValueError, RuntimeError) as exc:
            print(f"  {fid}: captura fallida ({exc})")
            continue
        catalog_path = out_dir / str(fid) / "catalogo_cierre_mercado.json"
        catalog_path.parent.mkdir(parents=True, exist_ok=True)
        steps._atomic_json(catalog_path, catalog)
        sync.ingest_catalog_snapshot(fid, str(row["bwin_event_id"]), snapshot, catalog_path, db,
                                     stage=CLOSE_CAPTURE_STAGE)
        print(f"  {fid} {row.get('home')} – {row.get('away')}: captura {snapshot.get('captured_at_utc')}")
        # Picks que la casa ya no ofrece (Al Riyadh–Al Hilal 2026-12-21: «Hándicap 1X2 (1)» desapareció):
        # se marcan antes del CLV, que de otro modo los dejaba en «sin cuota de cierre» sin explicar por qué.
        recon = llm_pivots.reconcile_close_catalog(db, fid, catalog, snapshot.get("captured_at_utc"))
        if recon["captura_incompleta"]:
            print("    AVISO: la captura trae muy pocas selecciones; no se marca ningún pick como retirado")
        lead_now = _lead(steps, row, steps._now_utc())
        for r in recon["restaurados"]:
            print(f"    {r['kind']:<15} {r.get('selection_literal')} VUELVE a estar ofrecido: se restaura")
        for r in recon["retirados"]:
            print(f"    {r['kind']:<15} {r.get('selection_literal')} @ {r['odd_at_pivot']} → RETIRADO POR LA CASA "
                  f"(ya no figura en la captura de cierre)")
            withdrawn.append({"fixture_id": fid, "home": row.get("home"), "away": row.get("away"),
                              "kind": r["kind"], "selection_id": r.get("selection_id"),
                              "mercado": r.get("market_header_literal"), "seleccion": r.get("selection_literal"),
                              "cuota_al_elegir": r.get("odd_at_pivot"), "captura_cierre_utc": snapshot.get("captured_at_utc"),
                              "minutos_al_inicio": round(lead_now, 1), "rehacer_posible": lead_now >= REPICK_MIN_LEAD})
        if not recon["captura_incompleta"] and db.is_file():
            backups = [r for r in llm_pivots.pivots(db, "fixture_id = ? AND kind = 'RESPALDO' AND settlement_status IS NULL", (fid,))
                       if not r.get("discarded_at_utc")]
            active_backup = max(backups, key=lambda r: (str(r.get("registered_at_utc") or ""), int(r.get("id") or 0))) if backups else None
            for alert in lineup_dependency.withdrawn_key_players(active_backup, recon["retirados"], catalog):
                print(f"    ⚠ ALERTA PICK PRINCIPAL ({active_backup.get('selection_literal')}): {alert['jugador']} "
                      f"→ {alert['motivo']} ({alert['origen']})")
                key_player_alerts.append({
                    "fixture_id": fid, "home": row.get("home"), "away": row.get("away"),
                    "backup_selection_id": active_backup.get("selection_id"),
                    "backup_seleccion": active_backup.get("selection_literal"),
                    "jugador": alert["jugador"], "motivo": alert["motivo"], "origen": alert["origen"],
                    "minutos_al_inicio": round(lead_now, 1), "rehacer_posible": lead_now >= REPICK_MIN_LEAD,
                })
        for r in llm_pivots.apply_close_odds(db, fid):
            clv = f"{r['clv_pct'] * 100:+.1f} %" if r.get("clv_pct") is not None else "sin cuota de cierre"
            print(f"    {r['kind']:<15} {r.get('selection_literal')} @ {r['odd_at_pivot']} → cierre "
                  f"{r.get('odd_close')} · CLV {clv}")
        for b in placed_bets.apply_close_odds(db, fid, kickoff_utc=_kickoff(steps, row).isoformat()):
            print(f"    APUESTA #{b['id']} {b.get('selection_literal')} @ {b['odd_taken']} → cierre "
                  f"{b['odd_last_seen']} · CLV {b['clv_pct'] * 100:+.1f} %")
    if plan:
        from bet_engine.ledger import batch_first

        from bet_engine.ledger import daily_pick

        for note in (batch_first.capture_note(db).strip(), daily_pick.capture_note(db).strip()):
            if note:
                print(f"  {note}")
    _record_close_capture(args, folder, plan, withdrawn, key_player_alerts)
    return 0


def _record_close_capture(args, folder, plan, withdrawn, key_player_alerts=()) -> None:
    """Resultado estructurado para la consola (`--json`): qué picks retiró la casa, si cayó un jugador clave del
    pick principal y si hay margen para rehacer el partido."""
    import prematch_console

    reruns = []
    for item in [*withdrawn, *list(key_player_alerts)]:
        if item["rehacer_posible"] and item["fixture_id"] not in {r["fixture_id"] for r in reruns}:
            reruns.append({"fixture_id": item["fixture_id"],
                           "command": (f"hour-batch-refresh --eval-dir RUN --hour HH:00 --shortlist PREFINALISTAS "
                                       f"--fixture-id {item['fixture_id']} --lineup-mode sin-xi"),
                           "then": [f"llm-export --eval-dir RUN --hour HH:00 --fixture-id {item['fixture_id']} --stage cierre",
                                    f"llm-import --eval-dir RUN --hour HH:00 --fixture-id {item['fixture_id']} --stage cierre --file RESPUESTA"]})
    next_action = None
    if reruns:
        hint = ("Alerta en pick principal (la casa retiró mercados de un jugador clave): revisa el XI o vuelve a lanzar el refresh."
                if key_player_alerts and not any(w.get("kind") == "RESPALDO" for w in withdrawn) else
                "La casa retiró un pick: aún hay margen para volver a lanzar el refresh y el cierre de este partido "
                "(no hace falta repetir preselección ni research).")
        next_action = {"command": reruns[0]["command"], "hint": hint}
    elif withdrawn:
        next_action = {"command": None, "hint": "La casa retiró un pick y ya no hay margen para rehacer el partido: "
                                                "queda marcado como retirado en el histórico."}
    elif key_player_alerts:
        next_action = {"command": None, "hint": "La casa retiró mercados de un jugador clave del pick principal cerca del inicio: "
                                                "comprueba si es titular antes de apostar."}
    reason = ("PICKS_RETIRADOS_POR_LA_CASA" if withdrawn else
              "ALERTA_JUGADOR_CLAVE_PICK_PRINCIPAL" if key_player_alerts else "CLOSE_CAPTURED")
    prematch_console.record(
        "hour-batch-close-capture", "COMPLETED", reason,
        {"capturados": len(plan), "retirados": len(withdrawn), "alertas_jugador_clave": len(key_player_alerts)}, {},
        next_action=next_action,
        data={"retirados": withdrawn, "alertas_jugador_clave": list(key_player_alerts),
              "rehacer": reruns, "margen_minimo_min": REPICK_MIN_LEAD})
