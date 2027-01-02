"""Números del motor para el analista de cierre (decisión del usuario, 2026-12-06).

El analista de cierre no calcula probabilidades: las da el motor. Este módulo reúne, para
cada selección del catálogo de cierre con precio verificado, la probabilidad del modelo
(con su banda), la del mercado sin margen, la cuota de equilibrio, el estado de la política
cuantitativa y si la familia puede recibir stake del motor.

Cada fila lleva un **ancla**: la probabilidad de partida que el analista ajusta con contexto
de entrenador (`context_factors`, en puntos porcentuales). `check-cierre-decision` recalcula la
probabilidad del PICK_LLM como ancla + suma de ajustes: el número final nunca lo escribe el LLM.

Regla del ancla (decisión del usuario, 2026-12-06: que las estadísticas cuenten):
- familia calibrada (ACREDITADA/LIMITADA): la p con la que decide el motor, es decir, ya acercada
  al mercado como hace la política cuantitativa (no la p cruda del modelo);
- familia sin calibrar: el precio sin margen (mercado de dos vías o, si no hay apuesta contraria,
  la cuota menos el mayor margen de dos vías del partido) movido hacia los datos de API-Football
  con un peso que crece con la muestra (0 % con n < 10, hasta 50 % con n >= 20) y un
  desplazamiento máximo de ±6 pp; en `NO_DATA_PUSH_FAMILIES` (resultado, por equipo y goles) no hay empuje. Antes el ancla era el precio puro y las estadísticas no
  contaban: todo salía NO BET por construcción.
"""

from __future__ import annotations

from typing import Any, Iterable

SCHEMA_VERSION = "1.1-engine-numbers"
ANCHOR_MODEL = "MODELO"
ANCHOR_MARKET = "MERCADO_SIN_MARGEN"
# Props de jugador (2026-12-06): no hay apuesta contraria con la que quitar el margen, así que el
# ancla es la cuota menos el MAYOR margen de los mercados de dos vías del mismo partido. Es
# conservador a propósito: toda la ventaja tiene que venir del contexto del analista.
ANCHOR_PROP_PRICE = "PRECIO_PROP_SIN_MARGEN_MAX_2VIAS"
# Mercados sin apuesta contraria que el motor sí modela (multigol, hándicap 3 vías...): mismo precio
# conservador que los props.
ANCHOR_PRICE_MAX_2WAY = "PRECIO_SIN_MARGEN_MAX_2VIAS"
ANCHOR_BLEND_SUFFIX = "+DATOS"
CALIBRATED_LEVELS = frozenset({"ACREDITADA", "LIMITADA"})

# Peso de los datos de API-Football en familias sin calibrar (2026-12-06). Sin calibración no se
# sabe si el modelo acierta mejor que el precio, así que nunca pesa más que el mercado (50 %) y su
# empuje se limita a ±6 pp: el resto de la ventaja tiene que venir del contexto del analista.
DATA_MIN_N = 10
DATA_FULL_WEIGHT_N = 20
DATA_MAX_WEIGHT = 0.5
DATA_MAX_SHIFT = 0.06

# Familias de resultado sin empuje de datos (revisión del lote 2026-12-06 22:00, decisión del
# usuario). La media de API-Football no ajusta por la fuerza del rival ni por la sede, y en el
# resultado eso es casi toda la información: en el ledger (1.701 selecciones liquidadas, 53
# partidos) el Brier empeora de forma monótona con el peso de los datos (precio 0,1443, mitad
# 0,1452, actual 0,1463; en 1X2/DC/DNB 0,2011 frente a 0,2043). Su ancla es el precio sin margen.
# Las derivadas que dependen de quién gana (descanso/final, margen, gana sin recibir...) siguen la
# misma regla por extensión.
RESULT_FAMILIES = frozenset({
    "1X2", "1X2_H1", "1X2_H2", "DNB", "DNB_H1", "DNB_H2", "DOUBLE_CHANCE", "DOUBLE_CHANCE_H1",
    "DOUBLE_CHANCE_H2", "EUROPEAN_HANDICAP_1X2", "EUROPEAN_HANDICAP_1X2_H1", "HANDICAP_1_2", "RESULT_AND_GOALS", "RESULT_AND_BTTS", "WIN_AND_BTTS",
    "RESULT_AND_MULTIGOAL", "H1_RESULT_AND_TOTAL", "DOUBLE_CHANCE_AND_BTTS", "DOUBLE_CHANCE_AND_MULTIGOAL",
    "DOUBLE_CHANCE_AND_TOTAL", "BTTS_AND_ANY_WIN", "HT_FT", "HT_OR_FT", "HT_LEAD_NOT_WIN", "WIN_EITHER_HALF",
    "TEAM_WIN_A_HALF",  # «gana al menos una parte» Sí/No de YoSports: otra familia, faltaba (2026-12-31)
    "WIN_BOTH_HALVES", "WIN_TO_NIL", "WIN_TO_NIL_HALF", "WINNING_MARGIN", "WIN_BY_EXACTLY", "TEAM_EXCLUDED", "COMEBACK_WIN",
    "ANY_COMEBACK", "RESULT_AT_MINUTE", "MATCH_FLOW", "FIRST_TO_SCORE", "FIRST_TO_SCORE_H1", "FIRST_TO_SCORE_H2", "LEADS_AT_ANY_TIME",
})

# Familias por equipo sin empuje de datos (auditoría del 2026-12-14, decisión del usuario): reparten la
# fuerza entre los dos equipos y el motor, sin ajuste por rival, comprime al favorito (+8 a +12 pp al
# débil con favorito < 1,60). En el ledger (8.787 liquidadas) el empuje empeora el Brier (precio 0,1804,
# ancla +DATOS 0,1817); en totales es neutro. Informe: docs/AUDITORIA_MOTOR_FUERZA_RELATIVA_2026-12-14.md.
TEAM_SPLIT_FAMILIES = frozenset({
    "GOALS_TEAM", "GOALS_TEAM_H1", "GOALS_TEAM_H2", "TEAM_TO_SCORE", "CORNERS_TEAM", "CORNERS_TEAM_H1",
    "CORNERS_TEAM_H2", "CORNERS_RANGE_TEAM", "CORNERS_MOST", "CORNERS_MOST_H1", "CORNERS_MOST_H2",
    "CORNERS_HANDICAP_3W",
    # 2026-12-31 (revisión de la auditoría externa): también reparten la fuerza y se habían quedado fuera.
    # CLEAN_SHEET es «el rival no marca» (= TEAM_TO_SCORE) y MULTIGOAL_TEAM son goles de un equipo (= GOALS_TEAM).
    "ON_TARGET_MOST", "CARDS_MOST", "CARDS_MOST_H1", "CARDS_MOST_H2", "CLEAN_SHEET", "MULTIGOAL_TEAM",
})
# Familias que dependen del modelo de goles de 1.ª parte sin recalibración de tasa (auditoría del lote
# 2026-12-29, Hapoel Petah Tikva–Maccabi Haifa y Gil Vicente–Arouca): `GOALS_H1` quedó sin el `level`/`stretch`
# de 90', empuja al Menos en el 87 % del lote 20:00 y en 288 partidos con motor >= mercado + 5 pp en
# `h1_under_1_5_goals` dio 66,6 % frente a 59,7 % real (-7,1 u); en 15.047 observaciones liquidadas el empuje
# +DATOS empeora el Brier frente al precio sin margen en las cuatro familias. Su ancla es el precio sin margen.
H1_GOAL_FAMILIES = frozenset({
    "GOALS_H1", "BTTS_H1", "GOAL_IN_HALF", "GOALS_BOTH_HALVES",
})
# Goles del partido a 90' (decisión del usuario, 2026-12-31): en 8.637 observaciones de 790 partidos el empuje
# +DATOS empeora el Brier frente al precio sin margen (-0,0014, IC 95 % por partido de -0,0025 a -0,0003), antes y
# después del 21-dic. Con el motor >= 5 pp por encima del mercado: motor 65,9 %, mercado 56,5 %, real 54,4 %.
FT_GOAL_FAMILIES = frozenset({"GOALS_FT", "GOALS_TOTAL"})
NO_DATA_PUSH_FAMILIES = RESULT_FAMILIES | TEAM_SPLIT_FAMILIES | H1_GOAL_FAMILIES | FT_GOAL_FAMILIES

# Tiros y tiros a puerta: la misma familia lleva líneas del partido y de un equipo, y la calibración se acreditó sin
# compararlas con el mercado. En las de equipo la p con la que decide el motor empeora el precio en a puerta (91 partidos,
# -0,0142, IC de -0,0246 a -0,0038) y en remates apunta igual (64 partidos, -0,0101, IC hasta +0,0039).
TEAM_LINE_FAMILIES = frozenset({"ON_TARGET_COLLECTIVE", "SHOTS_COLLECTIVE"})


def is_team_count_line(family: Any, canonical_key: Any = None) -> bool:
    """True en los tiros o tiros a puerta de un solo equipo (claves `home_…` / `away_…`)."""
    return (str(family or "").upper() in TEAM_LINE_FAMILIES
            and str(canonical_key or "").startswith(("home_", "away_")))


def is_h1_asian_total(family: Any, canonical_key: Any = None, market_header: Any = None) -> bool:
    if str(family or "").upper() != "ASIAN_TOTAL":
        return False
    if str(canonical_key or "").startswith("gd_asian_total_h1_"):
        return True
    hdr = str(market_header or "").lower()
    return "1ª parte" in hdr or "1.ª parte" in hdr or "1a parte" in hdr

# Límites del ajuste de contexto (CLAUDE.md §2, PICK_LLM). Un factor es un hecho de entrenador
# (baja, sistema, incentivo, descanso, clima, árbitro) que el precio puede no recoger.
MAX_FACTORS = 5
MAX_FACTOR_PP = 5.0
MAX_TOTAL_PP = 10.0
# EV mínimo del PICK_LLM sobre la probabilidad ajustada (antes solo estaba en el encargo).
PICK_LLM_MIN_EV = 0.03
# Suelo del ancla para PICK_LLM (cuota ~5 o menos). Los ajustes son puntos porcentuales sumados:
# en una cuota 91 (ancla ~1 %) bastarían +0,1 pp para "ganar", y eso no es una lectura de
# entrenador sino ruido. Por debajo del suelo la fila sigue visible pero no admite PICK_LLM.
MIN_ANCHOR_FOR_PICK_LLM = 0.20
# Contexto mínimo del PICK_LLM (revisión del lote 2026-12-06 22:00). El empuje de datos de una
# familia sin calibrar puede dejar el ancla ya con EV >= +3 % (Independiente DNB @5.25: mercado
# 17,7 %, ancla 23,7 %) y el PICK_LLM pasaba sin ningún hecho de entrenador. En el ledger, esas
# selecciones con EV >= +3 % solo por el ancla acertaron 16 de 90 (ROI -40 %, 63 partidos) y los
# empujes >= 3 pp empeoran el Brier frente al precio sin margen. El PICK_LLM es la lectura del
# analista: exige al menos este total de pp que no estén en el precio, aunque el ancla ya llegue.
MIN_CONTEXT_PP_FOR_PICK_LLM = 2.0


def data_weight(sample_n: float | None) -> float:
    """Peso de los datos frente al precio en una familia sin calibrar, según la muestra."""
    if sample_n is None or float(sample_n) < DATA_MIN_N:
        return 0.0
    return round(DATA_MAX_WEIGHT * min(1.0, float(sample_n) / DATA_FULL_WEIGHT_N), 3)


def blend_with_data(price_p: float, p_model: float | None, sample_n: float | None) -> tuple[float, float]:
    """(p, peso): el precio sin margen movido hacia el modelo, con el empuje limitado a ±DATA_MAX_SHIFT."""
    weight = data_weight(sample_n) if p_model is not None else 0.0
    if weight <= 0.0:
        return round(float(price_p), 4), 0.0
    shift = max(-DATA_MAX_SHIFT, min(DATA_MAX_SHIFT, weight * (float(p_model) - float(price_p))))
    return round(min(0.99, max(0.01, float(price_p) + shift)), 4), weight


def anchor_for(p_model: float | None, p_market_fair: float | None, calibration_level: str | None, *,
               p_engine: float | None = None, sample_n: float | None = None,
               price_p: float | None = None, price_source: str = ANCHOR_PRICE_MAX_2WAY,
               family: str | None = None, canonical_key: str | None = None,
               market_header: str | None = None,
               ) -> tuple[float | None, str | None]:
    """(probabilidad, fuente) de partida para el ajuste de contexto.

    `p_engine` es la p con la que decide la política (ya acercada al mercado en LIMITADA);
    `sample_n` la muestra que da peso a los datos en familias sin calibrar; `price_p` el precio
    sin margen alternativo cuando no hay par de dos vías para quitar el margen.
    """
    team_line = is_team_count_line(family, canonical_key)
    if str(calibration_level or "") in CALIBRATED_LEVELS and not team_line:
        p = p_engine if p_engine is not None else p_model
        if p is not None:
            return round(float(p), 4), ANCHOR_MODEL
    if p_market_fair is not None:
        base, source = float(p_market_fair), ANCHOR_MARKET
    elif price_p is not None:
        base, source = float(price_p), price_source
    else:
        return None, None
    if team_line or str(family or "").upper() in NO_DATA_PUSH_FAMILIES or is_h1_asian_total(family, canonical_key, market_header):
        sample_n = None  # resultado, por equipo o goles: sin empuje de datos (ver NO_DATA_PUSH_FAMILIES)
    p, weight = blend_with_data(base, p_model, sample_n)
    return p, (source + ANCHOR_BLEND_SUFFIX if weight > 0 else source)


def prop_anchor(odd: float | None, max_two_way_margin: float | None) -> tuple[float | None, str | None]:
    """Ancla de un prop: (1/cuota) / (1 + mayor margen de dos vías del partido)."""
    if odd is None or odd <= 1.0 or max_two_way_margin is None or max_two_way_margin < 0:
        return None, None
    return round((1.0 / float(odd)) / (1.0 + float(max_two_way_margin)), 4), ANCHOR_PROP_PRICE


def price_cost(price_p: float | None, odd: float) -> dict[str, Any]:
    """Solo precio, sin datos ni contexto (auditoría, 2026-12-25). `p_solo_precio` es el ancla que saldría sin el
    empuje de rachas: se guarda en sombra para comparar las dos. `coste_pct` es lo que pagas de más por la cuota
    (1 − p·cuota, en %): negativo sería una cuota mejor que la justa."""
    if price_p is None:
        return {"p_solo_precio": None, "coste_pct": None}
    return {"p_solo_precio": round(float(price_p), 4), "coste_pct": round((1.0 - float(price_p) * float(odd)) * 100, 1)}


def is_player_prop(entry: dict[str, Any]) -> bool:
    return (str(entry.get("target_scope") or "").upper() == "PLAYER"
            or str(entry.get("market_family") or "").upper().startswith("PLAYER"))


def validate_context_factors(raw: Any, *, required: bool) -> tuple[list[dict[str, Any]], str | None]:
    """`[{"factor": "...", "pp": +2.0, "evidence": "...", "en_precio": false}]`: de 1 a MAX_FACTORS si
    `required`, cada |pp| <= MAX_FACTOR_PP y |suma| <= MAX_TOTAL_PP. Devuelve (normalizados, motivo_error).

    `en_precio` (auditoría del lote 2026-12-06 16:00): un hecho que la cuota ya recoge (baja anunciada
    días antes, movimiento de cuota tras el XI) no es ventaja y sumarlo es contarlo dos veces. Un factor
    con `en_precio: true` se conserva como constancia, pero cuenta 0 pp (`pp_declarado` guarda lo que
    escribió el analista). En un PICK_LLM (`required`) la clave es obligatoria; en un NO_BET, si falta, se
    toma como `false` y se marca `en_precio_declarado: false` para avisar.

    `rumor: true` (decisión del usuario, 2026-12-25): una versión sin confirmar o que otra fuente niega no suma
    a favor (0 pp, con `pp_declarado`), pero sí puede restar."""
    if raw is None and not required:
        return [], None
    if not isinstance(raw, list) or len(raw) > MAX_FACTORS or (required and not raw):
        return [], f"CONTEXT_FACTORS_INVALIDOS(lista de {1 if required else 0} a {MAX_FACTORS} factores)"
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            return [], "CONTEXT_FACTORS_INVALIDOS(cada factor es un objeto)"
        factor, pp, evidence = item.get("factor"), item.get("pp"), item.get("evidence")
        if not isinstance(factor, str) or not factor.strip() or not isinstance(evidence, str) or not evidence.strip():
            return [], "CONTEXT_FACTORS_INVALIDOS(factor y evidence no vacíos)"
        if not isinstance(pp, (int, float)) or isinstance(pp, bool) or abs(float(pp)) > MAX_FACTOR_PP:
            return [], f"CONTEXT_FACTORS_INVALIDOS(pp numérico entre -{MAX_FACTOR_PP:g} y +{MAX_FACTOR_PP:g}: {pp!r})"
        priced = item.get("en_precio")
        if priced is not None and not isinstance(priced, bool):
            return [], f"CONTEXT_FACTORS_INVALIDOS(en_precio booleano: {priced!r})"
        if priced is None and required:
            return [], "CONTEXT_FACTORS_INVALIDOS(cada factor de un PICK_LLM declara en_precio true|false)"
        rumor = item.get("rumor")
        if rumor is not None and not isinstance(rumor, bool):
            return [], f"CONTEXT_FACTORS_INVALIDOS(rumor booleano: {rumor!r})"
        declared = round(float(pp), 2)
        ignored = bool(priced) or (bool(rumor) and declared > 0)
        normalized = {"factor": factor.strip(), "pp": 0.0 if ignored else declared, "evidence": evidence.strip(),
                      "en_precio": bool(priced)}
        if rumor:
            normalized["rumor"] = True
        if ignored and declared != 0.0:
            normalized["pp_declarado"] = declared
        if priced is None:
            normalized["en_precio_declarado"] = False
        out.append(normalized)
    total = round(sum(f["pp"] for f in out), 2)
    if abs(total) > MAX_TOTAL_PP:
        return [], f"CONTEXT_FACTORS_INVALIDOS(suma {total:+g} pp fuera de ±{MAX_TOTAL_PP:g})"
    return out, None


def adjusted_probability(anchor: float, factors: Iterable[dict[str, Any]]) -> float:
    total_pp = sum(float(f["pp"]) for f in factors)
    return round(min(0.99, max(0.01, float(anchor) + total_pp / 100.0)), 4)


def _num(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out


def build_engine_numbers(
    *,
    fixture_id: int,
    catalog_entries: list[dict[str, Any]],
    verified_odds: dict[str, float],
    model_options: list[dict[str, Any]],
    devig_map: dict[str, dict[str, Any]],
    calibration_for,
    quant_policy_for,
    candidate_ids: Iterable[str] = (),
    candidate_decisions: dict[str, dict[str, Any]] | None = None,
    prop_estimates: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Tabla compacta de números del motor para el cierre.

    `calibration_for(familia)` devuelve la evaluación de calibración de la familia y
    `quant_policy_for(entry, option, devig)` la política cuantitativa (o None si no aplica).
    `candidate_decisions` (selection_id -> quant_decision ya calculado en el refresh) se usa
    tal cual para los candidatos, para que la tabla y la boleta digan lo mismo.
    `prop_estimates` (selection_id -> quant_policy del prop en la preselección) aporta la
    estimación del motor para los props que no son candidatos; es solo referencia, no ancla.
    """
    by_key = {o.get("selection_key"): o for o in model_options or [] if o.get("selection_key")}
    two_way = [float(v["overround"]) for v in devig_map.values()
               if v.get("market_way") == 2 and _num(v.get("overround")) is not None]
    max_margin = round(max(two_way), 4) if two_way else None
    candidate_ids = set(candidate_ids)
    candidate_decisions = candidate_decisions or {}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in catalog_entries:
        sid, key = entry.get("selection_id"), entry.get("canonical_key")
        if not sid or sid in seen or not key or key not in verified_odds:
            continue
        odd = _num(entry.get("odd"))
        if odd is None or odd <= 1.0 or abs(odd - verified_odds[key]) > 1e-9:
            continue
        option = by_key.get(key) or {}
        dv = devig_map.get(key) or {}
        p_model, p_fair = _num(option.get("p_model")), _num(dv.get("p_market_fair"))
        if p_model is None and p_fair is None:
            continue
        seen.add(sid)
        # Familia del catálogo, igual que la boleta del refresh: el modelo etiqueta GOALS_FT también
        # a los totales de equipo, pero el artefacto de calibración solo cubre el total del partido.
        calibration = calibration_for(entry.get("market_family")) or {}
        level = calibration.get("level")
        qd = candidate_decisions.get(sid)
        if qd is None:
            try:
                qd = quant_policy_for(entry, option, dv)
            except Exception:  # noqa: BLE001 - la tabla es informativa; nunca bloquea el cierre
                qd = None
        anchor, source = anchor_for(
            p_model, p_fair, level,
            p_engine=_num((qd or {}).get("p_model")) if (qd or {}).get("p_model_raw") is not None else None,
            sample_n=_sample_gate(option, qd),
            price_p=prop_anchor(odd, max_margin)[0] if p_fair is None else None,
            family=entry.get("market_family"),
            canonical_key=key,
            market_header=entry.get("market_header_literal"))
        blocking = list((qd or {}).get("blocking_reasons") or [])
        price_only = p_fair if p_fair is not None else prop_anchor(odd, max_margin)[0]
        rows.append({
            "selection_id": sid,
            "candidato": sid in candidate_ids,
            "mercado": entry.get("market_header_literal"),
            "seleccion": entry.get("selection_literal"),
            "familia": entry.get("market_family"),
            "canonical_key": key,
            "cuota": round(odd, 3),
            "p_equilibrio": round(1.0 / odd, 4),
            "p_mercado_sin_margen": p_fair,
            "margen_casa": dv.get("overround"),
            "p_motor": p_model,
            "p_motor_banda": [_num(option.get("p_low")), _num(option.get("p_high"))] if p_model is not None else None,
            "muestra_n": option.get("raw_sample_n"),
            "calibracion": level or "NO_ACREDITADA",
            "estado_motor": (qd or {}).get("status"),
            "motivos_bloqueo": blocking[:3],
            "puede_tener_stake_motor": level in CALIBRATED_LEVELS,
            "ancla": {"p": anchor, "fuente": source},
            **price_cost(price_only, odd),
            "ev_ancla": round(anchor * odd - 1.0, 4) if anchor is not None else None,
            "pp_para_pick_llm": _pp_needed(anchor, odd),
            "pp_hasta_ev_minimo": _pp_gap(anchor, odd),
        })
        warning = motor_warning(blocking)
        if warning:
            rows[-1]["aviso_motor"] = warning
    rows.extend(_prop_rows(catalog_entries, seen, max_margin, candidate_ids, candidate_decisions,
                           prop_estimates or {}))
    secondary = secondary_pick_board(catalog_entries, max_margin, candidate_decisions, prop_estimates or {})
    rows.sort(key=lambda r: (not r["candidato"], str(r["familia"]), str(r["mercado"]), str(r["seleccion"])))
    return {
        "schema_version": SCHEMA_VERSION,
        "fixture_id": fixture_id,
        "margen_max_2vias_partido": max_margin,
        "regla_ancla": (
            f"Familia calibrada ({'/'.join(sorted(CALIBRATED_LEVELS))}): ancla = p con la que decide el motor "
            "(ya acercada al mercado). Sin calibrar: precio sin margen (mercado de dos vías; si no hay apuesta "
            "contraria, la cuota menos el mayor margen de dos vías del partido) movido hacia los datos de "
            "API-Football (salvo familias de resultado —1X2, DNB, doble oportunidad y derivadas—, por equipo —goles, córners, tiros— y goles del partido y de 1.ª parte, donde el ancla "
            f"es el precio sin margen) con peso {DATA_MAX_WEIGHT:.0%} x min(1, n/{DATA_FULL_WEIGHT_N}) (0 si n < {DATA_MIN_N}) "
            f"y empuje máximo ±{DATA_MAX_SHIFT * 100:g} pp; la fuente acaba en '{ANCHOR_BLEND_SUFFIX}' cuando "
            "los datos pesan. Props: PICK_LLM solo con titular confirmado (solo se listan candidatos o "
            f"con ancla >= {MIN_ANCHOR_FOR_PICK_LLM:.0%}). Sin PICK_LLM si el ancla es menor de "
            f"{MIN_ANCHOR_FOR_PICK_LLM:.0%}. El analista no calcula probabilidades: ajusta el ancla con "
            f"context_factors (cada uno ±{MAX_FACTOR_PP:g} pp, total ±{MAX_TOTAL_PP:g} pp). "
            f"PICK_LLM exige ancla + ajustes con EV >= +{PICK_LLM_MIN_EV:.0%} y al menos "
            f"{MIN_CONTEXT_PP_FOR_PICK_LLM:+g} pp de contexto fuera de precio aunque el ancla ya llegue; "
            "`pp_para_pick_llm` dice cuántos puntos de contexto hacen falta y `pp_hasta_ev_minimo` el hueco "
            "del ancla sola (negativo si ya llega)."),
        "filas": rows,
        "props_para_pick_secundario": secondary,
    }


# Lote 2026-12-08 20:00: en cruces entre ligas el motor no ajusta la fuerza relativa (sin Elo) y en
# las familias de resultado su p puede estar a 30 pp del mercado. La fila sigue visible, pero esa p no
# es una señal: el ancla de esas familias ya es el precio sin margen.
MOTOR_WARNING_CROSS_LEAGUE = ("P_MOTOR_NO_FIABLE_INTERLIGA_SIN_ELO: el motor no ajusta la fuerza entre ligas; "
                              "su p no es señal de valor (el ancla es el precio sin margen)")


def motor_warning(blocking_reasons: Iterable[Any]) -> str | None:
    if any(str(b).startswith("FUGA_1X2_INTERLIGA") for b in blocking_reasons or ()):
        return MOTOR_WARNING_CROSS_LEAGUE
    return None


# Frenos de la política que bloquean por estructura (staking_and_policy, sección 1 y cola extrema).
_LEAK_PREFIXES = ("FUGA_", "MUESTRA_DETALLADA_", "COLA_EXTREMA_")


def price_anchored_despite_leak(family: Any, quant_policy: dict[str, Any] | None) -> bool:
    """True si el único freno estructural es el de resultado entre ligas sin Elo en una familia de
    resultado. Su ancla es el precio sin margen (no usa la p del motor), así que la opción sigue siendo
    elegible para PICK_LLM: la fuerza relativa entre ligas es justo el contexto que aporta el analista."""
    qp = quant_policy or {}
    if not qp.get("leak_guard_blocked") or str(family or "").upper() not in RESULT_FAMILIES:
        return False
    leaks = [str(b) for b in qp.get("blocking_reasons") or () if str(b).startswith(_LEAK_PREFIXES)]
    return bool(leaks) and all(b.startswith("FUGA_1X2_INTERLIGA") for b in leaks)


def _sample_gate(option: dict[str, Any], qd: dict[str, Any] | None) -> float | None:
    """La muestra más estricta entre n bruto y n efectivo, como la puerta de la política."""
    values = [_num(src.get(k)) for src in (qd or {}, option) for k in ("raw_sample_n", "effective_sample_n")]
    values = [v for v in values if v is not None]
    return min(values) if values else None


def _pp_gap(anchor: float | None, odd: float) -> float | None:
    """Puntos que separan el ancla de EV >= PICK_LLM_MIN_EV (negativo si el ancla ya llega)."""
    if anchor is None or anchor < MIN_ANCHOR_FOR_PICK_LLM:
        return None
    target = (1.0 + PICK_LLM_MIN_EV) / odd
    if target >= 1.0:
        # Cuota <= 1,03: EV >= +3 % exigiría una probabilidad >= 100 %. Imposible: sin PICK_LLM posible
        # (antes "Menos de 2,5 @ 1,008" salía como la opción más cercana del encargo).
        return None
    return round((target - anchor) * 100.0, 1)


def _pp_needed(anchor: float | None, odd: float) -> float | None:
    """Puntos de contexto que pide un PICK_LLM: el hueco hasta EV >= +3 % y nunca menos de
    MIN_CONTEXT_PP_FOR_PICK_LLM; None si no admite PICK_LLM."""
    gap = _pp_gap(anchor, odd)
    return None if gap is None else max(gap, MIN_CONTEXT_PP_FOR_PICK_LLM)


def _prop_rows(catalog_entries, seen, max_margin, candidate_ids, candidate_decisions, prop_estimates):
    rows = []
    for entry in catalog_entries:
        sid = entry.get("selection_id")
        if not sid or sid in seen or not is_player_prop(entry):
            continue
        odd = _num(entry.get("odd"))
        if odd is None or odd <= 1.0:
            continue
        seen.add(sid)
        qd = candidate_decisions.get(sid) or prop_estimates.get(sid) or {}
        p_model = _num(qd.get("p_model"))
        price, _ = prop_anchor(odd, max_margin)
        anchor, source = anchor_for(p_model, None, None, sample_n=_num(qd.get("starter_sample_n")),
                                    price_p=price, price_source=ANCHOR_PROP_PRICE)
        # Un partido trae cientos de props (goleadores, varios goles...): solo se listan los
        # candidatos y los que podrían ser PICK_LLM, para que la tabla siga siendo consultable.
        if sid not in candidate_ids and (anchor is None or anchor < MIN_ANCHOR_FOR_PICK_LLM):
            continue
        rows.append({
            "selection_id": sid,
            "candidato": sid in candidate_ids,
            "mercado": entry.get("market_header_literal"),
            "seleccion": entry.get("selection_literal"),
            "jugador": entry.get("target_entity") or entry.get("selection_literal"),
            "familia": entry.get("market_family"),
            "cuota": round(odd, 3),
            "p_equilibrio": round(1.0 / odd, 4),
            "p_mercado_sin_margen": None,
            "margen_casa": max_margin,
            "p_motor": p_model,
            "p_motor_banda": [_num(qd.get("p_low")), _num(qd.get("p_high"))] if p_model is not None else None,
            "muestra_n": qd.get("starter_sample_n"),
            "calibracion": "NO_ACREDITADA",
            "estado_motor": qd.get("status"),
            "motivos_bloqueo": list(qd.get("blocking_reasons") or [])[:3],
            "puede_tener_stake_motor": False,
            "requiere_titular": True,
            "perfil_minutos": qd.get("minutes_profile"),
            "perfil_rol": qd.get("role_check"),
            "marca_directa": qd.get("role_markers"),
            "ancla": {"p": anchor, "fuente": source},
            **price_cost(price, odd),
            "ev_ancla": round(anchor * odd - 1.0, 4) if anchor is not None else None,
            "pp_para_pick_llm": _pp_needed(anchor, odd),
            "pp_hasta_ev_minimo": _pp_gap(anchor, odd),
        })
    return rows


SECONDARY_PER_FAMILY = 3
SECONDARY_MAX_ODD = 15.0
# Delanteros titulares con ventaja baja o negativa (decisión del usuario, 2026-12-11): el tablero solo
# enseñaba los props con más ventaja del motor, y el mercado suele cotizar caro al 9 (Cruz Azul–Chivas:
# Fernández marca o asiste @ 2,25, motor 35 % vs precio 44 %) mientras el motor no ve su rol en el XI.
# Por familia se añaden hasta N delanteros (`posicion` F) con p del motor más alta que no estén ya en
# la lista, marcados `contexto_delantero`: solo se eligen con un motivo propio del analista (rol,
# duelo, guion) y el ledger (`kind = PICK_SECUNDARIO`) mide si ese contexto acierta más que el precio.
SECONDARY_FORWARDS_PER_FAMILY = 2


def secondary_pick_board(catalog_entries, max_margin, candidate_decisions, prop_estimates) -> list[dict[str, Any]]:
    """Props de jugador para el pick secundario (2026-12-07, decisión del usuario): por familia, los
    SECONDARY_PER_FAMILY con más diferencia entre la p del motor (tasa por 90' del jugador) y el precio
    sin margen, aunque la p sea baja (goleador, tarjeta). Las muestras cortas ya no suben solas: el
    encogimiento hacia la posición está ajustado fuera de muestra (`config/player_props.json`); antes
    daban ventajas de +15 pp (Sevilla–Málaga, 2026-12-07). Ordenar por el extremo bajo de la banda
    favorecía los props de p muy baja (banda estrecha), así que solo se muestra. Es una lista de lectura: el pick secundario
    no lleva stake, va a unidad fija y se mide en el ledger (kind = PICK_SECUNDARIO)."""
    by_family: dict[str, list[dict[str, Any]]] = {}
    seen: set[str] = set()
    for entry in catalog_entries:
        sid = entry.get("selection_id")
        if not sid or sid in seen or not is_player_prop(entry):
            continue
        odd = _num(entry.get("odd"))
        if odd is None or odd <= 1.0 or odd > SECONDARY_MAX_ODD:
            continue
        qd = candidate_decisions.get(sid) or prop_estimates.get(sid) or {}
        p_model = _num(qd.get("p_model"))
        price, _ = prop_anchor(odd, max_margin)
        if p_model is None or price is None:
            continue
        seen.add(sid)
        windows = qd.get("recent_windows") or {}
        by_family.setdefault(str(entry.get("market_family")), []).append({
            "selection_id": sid,
            "jugador": entry.get("target_entity") or entry.get("selection_literal"),
            "familia": entry.get("market_family"),
            "mercado": entry.get("market_header_literal"),
            "seleccion": entry.get("selection_literal"),
            "cuota": round(odd, 3),
            "p_precio": price,
            "p_motor": p_model,
            "p_motor_banda": [_num(qd.get("p_low")), _num(qd.get("p_high"))],
            "ventaja_pp": round((p_model - price) * 100.0, 1),
            "ventaja_banda_baja_pp": (round((_num(qd.get("p_low")) - price) * 100.0, 1)
                                      if _num(qd.get("p_low")) is not None else None),
            "factor_rival": qd.get("opponent_factor"),
            "bloqueos_motor": list(qd.get("blocking_reasons") or [])[:3],
            "ev_motor": round(p_model * odd - 1.0, 4),
            "tasa_90": qd.get("shrunk_rate_per90"),
            "minutos_muestra": qd.get("usable_minutes"),
            "u5_aciertos": (windows.get("last_5") or {}).get("hits"),
            "u3_aciertos": (windows.get("last_3") or {}).get("hits"),
            "posicion": qd.get("position"),
        })
    out: list[dict[str, Any]] = []
    for fam in sorted(by_family):
        ranked = sorted(by_family[fam], key=lambda r: -r["ventaja_pp"])
        top = ranked[:SECONDARY_PER_FAMILY]
        out.extend(top)
        forwards = [r for r in ranked[SECONDARY_PER_FAMILY:] if str(r.get("posicion") or "").upper() in ("F", "FW", "ATTACKER")]
        for r in sorted(forwards, key=lambda r: -r["p_motor"])[:SECONDARY_FORWARDS_PER_FAMILY]:
            out.append({**r, "contexto_delantero": True})
    return out


def _minutes_line(profile: dict[str, Any] | None) -> str:
    """Perfil de minutos del jugador del prop, para el encargo (regla del 2026-12-13)."""
    if not profile:
        return ""
    mark = "" if profile.get("fiable") else "⚠ "
    return (f"**{mark}minutos: {profile['clase']}** ({profile['titularidades']}/{profile['apariciones']} titular, "
            f"media {profile['minutos_medios_titular']:g}' y {profile['salidas_antes_75']} salida(s) antes del 75') · ")


def _role_line(check: dict[str, Any] | None, markers: dict[str, Any] | None) -> str:
    """Rol del jugador (zona del campo) y su marca directa, para el encargo (regla del 2026-12-13)."""
    from bet_engine.context.player_role_zone import role_line

    return role_line(check, markers)


def candidate_summary_lines(numbers: dict[str, Any], *, value_lane: bool = True) -> list[str]:
    """Líneas Markdown con los números de los candidatos, para incrustar en el encargo. Con el carril de valor
    congelado (`value_lane=False`, 2026-12-29) se omiten el PICK_LLM y el stake del motor."""
    out = []
    for r in numbers.get("filas") or []:
        if not r.get("candidato"):
            continue
        anchor = r["ancla"]
        stake = ("sí (familia calibrada)" if r["puede_tener_stake_motor"]
                 else "NO: familia sin calibración, saldrá con stake 0 del motor")
        if r.get("requiere_titular"):
            stake = "NO (props en modo exploratorio); PICK_LLM solo con el jugador TITULAR confirmado"
        banda = r.get("p_motor_banda") or [None, None]
        out.append(
            f"- `{r['selection_id']}` {r['mercado']} → {r['seleccion']} @ {r['cuota']}: "
            f"equilibrio {_pct(r['p_equilibrio'])} · mercado sin margen {_pct(r['p_mercado_sin_margen'])} · "
            f"motor {_pct(r['p_motor'])} (banda {_pct(banda[0])}–{_pct(banda[1])}, n={r.get('muestra_n')}, "
            f"calibración {r['calibracion']}) · estado {r.get('estado_motor')} · "
            + (f"**⚠ {r['aviso_motor']}** · " if r.get("aviso_motor") else "")
            + (_minutes_line(r.get("perfil_minutos")))
            + _role_line(r.get("perfil_rol"), r.get("marca_directa"))
            + f"**ancla {_pct(anchor['p'])} ({anchor['fuente']})**"
            + ("." if not value_lane else " · "
               + (f"para PICK_LLM hacen falta {_pp(r['pp_para_pick_llm'])} de contexto"
                  if r.get("pp_para_pick_llm") is not None
                  else f"sin PICK_LLM posible (ancla por debajo de {MIN_ANCHOR_FOR_PICK_LLM:.0%} o inexistente)")
               + f" · stake del motor posible: {stake}.")
            + _reference_text(r.get("referencia_externa"))
        )
    return out


def _reference_text(ref: dict[str, Any] | None) -> str:
    if not ref:
        return ""
    method = " (derivada de línea asiática: más cautela)" if ref.get("metodo") == "poisson" else ""
    return (f" · **referencia {ref['casa']}: justa {ref['cuota_justa']} ({_pct(ref['p_justa'])}), Bwin "
            f"{float(ref['ev_bwin_vs_ref']) * 100:+.1f} % frente a ella**, captura {ref['capturada_utc']}"
            f" ({ref.get('etapa') or 'sin etapa'}){method}.")


def _pct(value: Any) -> str:
    return "N/D" if value is None else f"{float(value) * 100:.1f} %"


def _pp(value: Any) -> str:
    return "N/D" if value is None else f"{float(value):+.1f} pp"


# Preselección (auditoría del lote 2026-12-06 16:00): los cuatro prefinalistas del lote eran
# exploratorios, tres no podían recibir stake del motor y pedían 4,7–5,6 pp de contexto para un
# PICK_LLM, cifra que nadie veía hasta el cierre. Ahora `hour-batch-prepare` calcula la misma ancla
# y los mismos pp que verá el cierre y avisa si un prefinalista sin stake posible pide más de este
# tope: con más, en la práctica el cierre solo puede acabar en NO_BET.
PRESELECTION_MAX_PP = 4.0
# La lista del encargo solo enseña anclas desde el 30 % (cuotas de ~3,3 o menos). Con cuotas altas
# hacen falta pocos pp en términos absolutos y el ranking se llenaba de props y colas donde el
# empuje de datos sin calibrar ya "regalaba" la ventaja (comprobado en el lote 2026-12-06 16:00).
PRESELECTION_LIST_MIN_ANCHOR = 0.30
# Tope ajustado a la cuota (decisión del usuario, 2026-12-08). Con un tope fijo de 4 pp solo cabían
# cuotas de 2,5–3,3: los pp que pide un PICK_LLM son ≈ (3 % + margen) / cuota, así que una cuota de
# 1,60 pide 5–6 pp aunque el hueco relativo sea el mismo (de 199 opciones a tiro del lote del
# 2026-12-08, 181 estaban entre 2,5 y 3,3 y solo 9 por debajo de 2,00). El tope pasa a ser relativo al
# ancla —el 10 % de la probabilidad, como mover un 60 % a un 66 %—, nunca menos de 4 pp ni más de
# 6,5 pp. La franja preferida de cuotas va primero en la lista; fuera de ella se puede elegir, pero
# `exploratory_reason` tiene que justificarlo.
PRESELECTION_MAX_PP_REL = 0.10
PRESELECTION_MAX_PP_CAP = 6.5
PREFERRED_ODD_BAND = (1.40, 2.30)


def preselection_max_pp(anchor: float | None) -> float:
    """Tope de pp de contexto para que un prefinalista sin stake del motor quede a tiro."""
    if anchor is None:
        return PRESELECTION_MAX_PP
    return round(min(PRESELECTION_MAX_PP_CAP, max(PRESELECTION_MAX_PP, PRESELECTION_MAX_PP_REL * anchor * 100)), 1)


def in_preferred_band(odd: Any) -> bool:
    val = _num(odd)
    return val is not None and PREFERRED_ODD_BAND[0] <= val <= PREFERRED_ODD_BAND[1]


def _two_way_max_margin(options: Iterable[dict[str, Any]]) -> float | None:
    """Mayor margen de dos vías de un partido, a partir de la política cuantitativa de sus opciones."""
    margins = [_num((o.get("quant_policy") or {}).get("market_overround")) for o in options
               if (o.get("quant_policy") or {}).get("opposite_odd") is not None]
    margins = [m for m in margins if m is not None]
    return round(max(margins), 4) if margins else None


def preselection_numbers(options: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """selection_id -> {ancla, fuente, ev_ancla, pp_para_pick_llm, puede_tener_stake_motor} para las
    opciones de un partido en la preselección, con la misma regla de ancla que `build_engine_numbers`
    usa en el cierre. Es una referencia: el cierre recalcula con la cuota y el modelo del refresh."""
    max_margin = _two_way_max_margin(options)
    out: dict[str, dict[str, Any]] = {}
    for opt in options:
        sid, qp = opt.get("selection_id"), opt.get("quant_policy") or {}
        odd = _num(opt.get("odd"))
        if not sid or odd is None or odd <= 1.0:
            continue
        level = qp.get("calibration_level")
        p_raw = _num(qp.get("p_model_raw")) if qp.get("p_model_raw") is not None else _num(qp.get("p_model"))
        p_fair = _num(qp.get("p_market_fair"))
        if is_player_prop(opt):
            price, _ = prop_anchor(odd, max_margin)
            anchor, source = anchor_for(_num(qp.get("p_model")), None, None,
                                        sample_n=_num(qp.get("starter_sample_n")),
                                        price_p=price, price_source=ANCHOR_PROP_PRICE)
            stake_possible = False
        else:
            anchor, source = anchor_for(
                p_raw, p_fair, level,
                p_engine=_num(qp.get("p_model")) if qp.get("p_model_raw") is not None else None,
                sample_n=_sample_gate({}, qp),
                price_p=prop_anchor(odd, max_margin)[0] if p_fair is None else None,
                family=opt.get("market_family"),
                canonical_key=opt.get("canonical_key"),
                market_header=opt.get("market_header_literal"))
            stake_possible = str(level or "") in CALIBRATED_LEVELS
        if anchor is None:
            continue
        out[sid] = {
            "ancla": anchor, "fuente": source,
            "ev_ancla": round(anchor * odd - 1.0, 4),
            "pp_para_pick_llm": _pp_needed(anchor, odd),
            "pp_hasta_ev_minimo": _pp_gap(anchor, odd),
            "puede_tener_stake_motor": stake_possible,
            "stake_motor_autorizado": bool(qp.get("bet_authorized")),
            "pp_max_preseleccion": preselection_max_pp(anchor),
            "en_franja_preferida": in_preferred_band(odd),
        }
        warning = motor_warning(qp.get("blocking_reasons"))
        if warning:
            out[sid]["aviso_motor"] = warning
    return out


def preselection_reach(numbers: dict[str, Any] | None) -> str | None:
    """None si el candidato tiene salida en el cierre; si no, el motivo para avisar.

    Que la familia esté calibrada no basta: con la mezcla 50/50 hacia el mercado, EV >= +5 % y el
    tope de divergencia de 12 pp, el motor casi nunca autoriza GOALS_FT (2 de 668 en el ledger a
    2026-12-06). Solo cuenta como salida que el motor ya lo autorice o que el PICK_LLM sea alcanzable."""
    if not numbers:
        return "SIN_ANCLA_DEL_MOTOR"
    if numbers.get("stake_motor_autorizado"):
        return None
    pp = numbers.get("pp_para_pick_llm")
    if pp is None:
        return "SIN_PICK_LLM_POSIBLE(ancla < 20 %)"
    cap = numbers.get("pp_max_preseleccion")
    cap = PRESELECTION_MAX_PP if cap is None else float(cap)
    if pp > cap:
        return f"PP_PARA_PICK_LLM_ALTO({pp:+.1f}>{cap:+.1f})"
    return None
