"""Ranking de picks por partido y entre partidos (decisión del usuario, 2026-12-13).

Problema: la pantalla muestra 3–4 picks por partido (prefinalistas, respaldo, secundario, pivotes) con el mismo
peso visual. Está bien para trazabilidad, pero el usuario quiere ver CUÁL es el mejor: el más probable y el
menos inestable, y que los demás queden aparte como trazabilidad. Después, entre partidos, cuál es el top 1.

Qué mide: una **puntuación de fiabilidad** (0–1) = probabilidad base del pick ajustada por lo que lo hace
más o menos frágil. No es una probabilidad calibrada: es una forma ordenada y explicable de decir «este
acierta más y depende de menos cosas». Cada ajuste queda escrito en `ranking.ajustes` con su código para que
la consola lo pueda enseñar y el ledger lo pueda medir (`tools/ledger_cli.py picks-ranking-report`).

Probabilidad base (la mejor que haya, por este orden):
  1. `p_llm`: ancla del motor + los `context_factors` del cierre (ya incluye el contexto del analista);
  2. `p_ancla`: la del motor (calibrada) o el precio sin margen (+ datos si hay muestra);
  3. el ancla de `numeros_motor.json` del cierre (del disco o, si la corrida se comprimió, del ledger);
  4. el precio sin margen del catálogo del cierre (partición del propio mercado o cuota menos el mayor
     margen de dos vías del partido, como `rare_markets`);
  5. 1/cuota sin un margen típico (`DEFAULT_MARGIN`), solo como último recurso.
  Nunca 1/cuota a secas: lleva el margen de la casa (4–8 pp) y ponía por delante cualquier pivote o
  secundario sin modelo frente al respaldo, que sí parte de un ancla sin margen (Midtjylland–Hajduk,
  2026-12-17: pivote «1er equipo en marcar» 0,669 con base 71 % = 1/1,41 frente al respaldo 0,660).

Ajustes (constantes en `ADJUSTMENTS`; provisionales hasta medirlos en el ledger):
  - qué es: respaldo y PICK_LLM pasaron validaciones propias (+); secundario y pivote son ideas más
    arriesgadas (−); un candidato que el cierre VETÓ cae mucho (−);
  - de qué depende: prop de jugador (XI, rol, minutos), liquidación no verificada en la casa activa;
  - cuánta evidencia tiene: modelo propio calibrado, muestra corta, banda del motor ancha, divergencia
    motor–mercado, familia sin historial o en rojo en el semáforo;
  - quién más lo ve: Pinnacle a favor o en contra.

Además `valor` = EV del pick con su probabilidad base; solo un EV positivo suma un poco (la cuota ya cobra
el margen y un pick muy probable a cuota baja no debe ganar por eso a uno razonable con precio).

Solo lee: no cambia ningún pick, stake ni decisión del cierre.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

# Piso de cuota para ser top (decisión del usuario, 2026-12-18; Istra–Osijek: «más de 0,5 goles» @ 1,17 salió
# mejor del lote). Con 1,17 hay que acertar >= 85,5 % solo para no perder y un fallo borra ~6 victorias. En el
# ledger no hay ningún pick liquidado < 1,20 y entre 1,20 y 1,30 el respaldo acierta 3/5 (exigía 79 %); el
# beneficio está en 1,30–1,50 (49 respaldos, 79,6 % frente a 71,7 %, +5,5 u). Debajo del piso el pick sigue
# puntuado y visible como trazabilidad, pero nunca es top, mejor del lote ni pick jugable.
MIN_TOP_ODD = 1.30
REASON_LOW_ODD = "CUOTA_BAJO_PISO"

# Ajustes sobre la probabilidad base (puntos en tanto por uno). Provisionales.
ADJUSTMENTS: dict[str, float] = {
    "TIPO_RESPALDO": +0.02,            # el respaldo exige ancla >= 50 %, contexto >= 0 y que Pinnacle/motor no lo contradigan
    "TIPO_PICK_LLM": +0.02,            # exige EV >= +3 % y contexto propio fuera de precio
    "TIPO_SECUNDARIO": -0.03,          # idea arriesgada, solo papel
    "TIPO_PIVOTE": -0.02,              # idea alternativa, solo papel
    "VETADO_POR_EL_CIERRE": -0.20,     # candidato que el analista descartó (NO_BET / exploratorio)
    "PROP_JUGADOR": -0.05,             # depende de XI, rol, minutos y de la liquidación Opta/StatsBomb
    "PROP_ROL_ESTABLE_Y_MINUTOS_FIABLES": +0.03,   # compensa parte del anterior
    "PROP_ROL_ADVERSO": -0.12,
    "PROP_ROL_INESTABLE": -0.06,
    "PROP_MINUTOS_NO_FIABLES": -0.08,
    "LIQUIDACION_NO_VERIFICADA": -0.04,
    "SIN_MODELO_DEL_MOTOR": -0.02,     # solo hay precio: sin segunda opinión independiente
    "MOTOR_SIN_CALIBRAR": -0.01,
    "MOTOR_CALIBRADO": +0.02,
    "MUESTRA_CORTA": -0.03,            # n < 10
    "MUESTRA_MUY_CORTA": -0.05,        # n < 5
    "BANDA_ANCHA": -0.03,              # banda del motor > 25 pp
    "DIVERGENCIA_MOTOR_MERCADO": -0.04,  # |motor − ancla| > 15 pp
    "FAMILIA_EN_ROJO": -0.05,
    "FAMILIA_EN_VERDE": +0.02,
    "PINNACLE_A_FAVOR": +0.02,
    "PINNACLE_EN_CONTRA": -0.04,
}
DEFAULT_MARGIN = 0.065                 # margen típico de dos vías (YoSports 6,2–7,8 %, Bwin 8–9,5 %)
VALUE_WEIGHT = 0.5
VALUE_CAP = 0.10
NARROW_GAP = 0.03                      # por debajo de esta ventaja sobre el siguiente: «empate técnico»
# Umbrales medidos con 236 picks liquidados (99 partidos, 2026-12-13): >= 0,58 acertó 76 % (exigía 70 %),
# 0,50–0,58 77 % (exigía 65 %), < 0,50 39 % (exigía 47 %). ROJO = «no es un pick fiable».
LEVELS = ((0.58, "VERDE"), (0.50, "AMARILLO"), (0.0, "ROJO"))
RANKED_TYPES = {"FINALISTA", "PICK_LLM", "RESPALDO", "PREFINALISTA", "RESERVA", "EXTRA", "SECUNDARIO", "PIVOTE",
                "AUTO_MOTOR"}
_TYPE_ADJUSTMENT = {"RESPALDO": "TIPO_RESPALDO", "PICK_LLM": "TIPO_PICK_LLM", "SECUNDARIO": "TIPO_SECUNDARIO",
                    "PIVOTE": "TIPO_PIVOTE"}
# Sin el catálogo del cierre en disco, estas familias se tratan como de liquidación no verificada.
_UNVERIFIED_PREFIXES = ("PLAYER", "CARDS", "SHOTS", "ON_TARGET", "FOULS", "OFFSIDES", "SAVES", "CORNERS_HANDICAP",
                        "CARDS_HANDICAP")
VETOED_DECISIONS = {"NO_BET", "SOLO_CANDIDATO_EXPLORATORIO", "INVALIDO_FORMATO"}


def _num(value: Any) -> float | None:
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def signals_for_folder(folder: Path | str | None, db_path: Path | str | None = None) -> dict[str, dict[str, Any]]:
    """{selection_id: señales} desde `numeros_motor.json` y `catalogo_cierre.json` de la carpeta del cierre
    (la del `response_path`). Sin carpeta o sin archivos devuelve {}. Con `db_path`, si la corrida ya se
    comprimió, los lee del ledger (`artifact_store`, 2026-12-18)."""
    if not folder:
        return {}
    from bet_engine.ledger import artifact_store

    folder = Path(folder)
    numbers = artifact_store.read_json(folder / "numeros_motor.json", db_path) or {}
    catalog = artifact_store.read_json(folder / "catalogo_cierre.json", db_path) or {}
    out: dict[str, dict[str, Any]] = {}
    for row in numbers.get("filas") or []:
        sid = row.get("selection_id")
        if sid:
            out[sid] = {"numeros": row}
    by_header: dict[str, list[dict[str, Any]]] = {}
    for entry in catalog.get("entries") or []:
        sid = entry.get("selection_id")
        if sid:
            out.setdefault(sid, {})["catalogo"] = entry
            if _num(entry.get("odd")) and _num(entry.get("odd")) > 1.0:
                by_header.setdefault(str(entry.get("market_header_literal") or ""), []).append(entry)
    from bet_engine.context.rare_markets import _fair_prices
    margin = _num(numbers.get("margen_max_2vias_partido"))
    for group in by_header.values():
        for sid, fair in _fair_prices(group, margin).items():
            if fair is not None:
                out[sid]["p_sin_margen"] = fair
    return out


def _level(score: float) -> str:
    return next(name for floor, name in LEVELS if score >= floor)


def score_pick(pick: dict[str, Any], signal: dict[str, Any] | None, record: dict[str, Any] | None,
               light_fn=None, *, decision: str | None = None) -> dict[str, Any] | None:
    """Puntuación de un pick con sus ajustes. None si no es rankeable (sin selección o sin cuota)."""
    if pick.get("tipo") not in RANKED_TYPES or not pick.get("selection_id"):
        return None
    odd = _num(pick.get("cuota"))
    if not odd or odd <= 1.0:
        return None
    numbers = (signal or {}).get("numeros") or {}
    catalog = (signal or {}).get("catalogo") or {}
    family = str(pick.get("familia") or numbers.get("familia") or catalog.get("market_family") or "").upper()
    adjustments: list[tuple[str, float]] = []

    # Probabilidad base.
    anchor_numbers = _num((numbers.get("ancla") or {}).get("p"))
    for key, source in (("p_llm", "ANCLA+CONTEXTO_DEL_CIERRE"), ("p_ancla", "ANCLA_DEL_MOTOR")):
        if _num(pick.get(key)) is not None:
            base, base_source = _num(pick[key]), source
            break
    else:
        fair = _num((signal or {}).get("p_sin_margen"))
        if anchor_numbers is not None:
            base, base_source = anchor_numbers, "ANCLA_DEL_PAQUETE"
        elif fair is not None:
            base, base_source = fair, "PRECIO_SIN_MARGEN"
        else:
            base, base_source = (1.0 / odd) / (1.0 + DEFAULT_MARGIN), "PRECIO_SIN_MARGEN_ESTIMADO"

    def add(code: str) -> None:
        adjustments.append((code, ADJUSTMENTS[code]))

    type_code = _TYPE_ADJUSTMENT.get(pick["tipo"])
    if type_code:
        add(type_code)
    # Solo la decisión final del analista veta: la `decision` de un prefinalista es la del motor, no un veto.
    if pick["tipo"] == "FINALISTA" and str(pick.get("decision") or decision or "").upper() in VETOED_DECISIONS:
        add("VETADO_POR_EL_CIERRE")

    # De qué depende.
    is_prop = family.startswith("PLAYER") or bool(numbers.get("requiere_titular"))
    if is_prop:
        add("PROP_JUGADOR")
        minutes = numbers.get("perfil_minutos") or {}
        role = numbers.get("perfil_rol") or {}
        habitual = role.get("habitual") or {}
        if minutes and not minutes.get("fiable"):
            add("PROP_MINUTOS_NO_FIABLES")
        if role.get("efecto") == "ADVERSO":
            add("PROP_ROL_ADVERSO")
        elif habitual.get("nivel") == "INESTABLE":
            add("PROP_ROL_INESTABLE")
        elif minutes.get("fiable") and habitual.get("nivel") == "ESTABLE":
            add("PROP_ROL_ESTABLE_Y_MINUTOS_FIABLES")
    status = str(catalog.get("settlement_status") or "").upper()
    if (status and status != "VERIFIED_STANDARD") or (not status and family.startswith(_UNVERIFIED_PREFIXES)):
        add("LIQUIDACION_NO_VERIFICADA")

    # Cuánta evidencia tiene.
    p_motor = _num(numbers.get("p_motor") if numbers else None)
    if p_motor is None:
        p_motor = _num(pick.get("p_motor"))
    calibration = str(numbers.get("calibracion") or "").upper()
    if p_motor is None:
        add("SIN_MODELO_DEL_MOTOR")
    elif calibration in ("ACREDITADA",):
        add("MOTOR_CALIBRADO")
    elif calibration in ("NO_ACREDITADA", ""):
        add("MOTOR_SIN_CALIBRAR")
    sample = _num(numbers.get("muestra_n"))
    if p_motor is not None and sample is not None:
        add("MUESTRA_MUY_CORTA") if sample < 5 else add("MUESTRA_CORTA") if sample < 10 else None
    band = numbers.get("p_motor_banda") or []
    if len(band) == 2 and None not in band and (float(band[1]) - float(band[0])) > 0.25:
        add("BANDA_ANCHA")
    if p_motor is not None and anchor_numbers is not None and abs(p_motor - anchor_numbers) > 0.15:
        add("DIVERGENCIA_MOTOR_MERCADO")
    if record is not None and light_fn is not None:
        info = light_fn({"market_family": family, "selection_literal": pick.get("seleccion")}, record)
        if info.get("color") == "rojo":
            add("FAMILIA_EN_ROJO")
        elif info.get("color") == "verde":
            add("FAMILIA_EN_VERDE")
    ref = _num((numbers.get("referencia_externa") or {}).get("p_justa"))
    if ref is not None:
        if ref >= base:
            add("PINNACLE_A_FAVOR")
        elif ref < base - 0.03:
            add("PINNACLE_EN_CONTRA")

    ev = round(base * odd - 1.0, 4)
    value_bonus = round(VALUE_WEIGHT * min(max(ev, 0.0), VALUE_CAP), 4)
    total = base + sum(delta for _, delta in adjustments) + value_bonus
    score = round(min(max(total, 0.0), 0.99), 4)
    return {"puntuacion": score, "nivel": _level(score), "p_base": round(base, 4), "p_base_fuente": base_source,
            "ev": ev, "bono_valor": value_bonus,
            "ajustes": [{"codigo": c, "puntos": round(d * 100, 1)} for c, d in adjustments],
            "senales": "PAQUETE" if signal else "LEDGER"}


def _summary(score: dict[str, Any]) -> str:
    parts = [f"{a['codigo']} {a['puntos']:+g} pp" for a in score["ajustes"]]
    return (f"base {score['p_base']:.0%} ({score['p_base_fuente']})"
            + (" · " + " · ".join(parts) if parts else "") + (f" · valor {score['bono_valor'] * 100:+.1f} pp" if score["bono_valor"] else ""))


def below_floor(pick: dict[str, Any]) -> bool:
    """True si la cuota del pick está por debajo de `MIN_TOP_ODD` (no puede ser top ni jugable)."""
    odd = _num(pick.get("cuota"))
    return odd is not None and odd < MIN_TOP_ODD - 1e-9


def rank_match(picks: list[dict[str, Any]], signals: dict[str, dict[str, Any]] | None = None,
               record: dict[str, Any] | None = None, light_fn=None, *, decision: str | None = None) -> dict[str, Any]:
    """Añade `ranking` a cada pick vigente y devuelve `{top_pick, otros_picks, ...}` del partido.
    Los picks no rankeables (ajuste de contexto, decisión global sin selección, histórico) llevan `ranking = None`."""
    scored = []
    for p in picks:
        p["ranking"] = None
        # Retirado por la casa (2026-12-21): ya no se puede jugar, así que no puntúa ni puede ser el top.
        if not p.get("vigente") or p.get("estado") == "RETIRADA":
            continue
        s = score_pick(p, (signals or {}).get(p.get("selection_id")), record, light_fn, decision=decision)
        if s is None:
            continue
        scored.append((p, s))
    if not scored:
        return {"top_pick": None, "otros_picks": [], "empate_tecnico": False, "sin_pick_fiable": True}
    # Una selección puede aparecer en varios tipos (fusionados antes): la puntuación más alta manda.
    # Los picks bajo el piso de cuota se ordenan al final: puntúan y se ven, pero no pueden ser top.
    scored.sort(key=lambda t: (below_floor(t[0]), -t[1]["puntuacion"], -t[1]["p_base"], t[0].get("orden", 99)))
    top_p, top_s = scored[0]
    if below_floor(top_p):
        for i, (p, s) in enumerate(scored, start=1):
            p["ranking"] = {**s, "posicion": i, "de": len(scored), "es_top": False, "seccion": "TRAZABILIDAD",
                            "resumen": _summary(s), "ventaja_sobre_siguiente_pp": None,
                            "bajo_piso_cuota": below_floor(p)}
        return {"top_pick": None, "otros_picks": [p["selection_id"] for p, _ in scored], "empate_tecnico": False,
                "sin_pick_fiable": True, "sin_top_motivo": REASON_LOW_ODD}
    gap = round((top_s["puntuacion"] - scored[1][1]["puntuacion"]), 4) if len(scored) > 1 else None
    for i, (p, s) in enumerate(scored, start=1):
        p["ranking"] = {**s, "posicion": i, "de": len(scored), "es_top": i == 1,
                        "seccion": "TOP" if i == 1 else "TRAZABILIDAD", "resumen": _summary(s),
                        "ventaja_sobre_siguiente_pp": round(gap * 100, 1) if i == 1 and gap is not None else None,
                        "bajo_piso_cuota": below_floor(p)}
    return {"sin_pick_fiable": top_s["nivel"] == "ROJO",
            "top_pick": {"selection_id": top_p["selection_id"], "tipo": top_p["tipo"], "mercado": top_p.get("mercado"),
                         "seleccion": top_p.get("seleccion"), "cuota": top_p.get("cuota"),
                         "puntuacion": top_s["puntuacion"], "nivel": top_s["nivel"],
                         "ventaja_sobre_siguiente_pp": round(gap * 100, 1) if gap is not None else None,
                         "resumen": _summary(top_s), "estado": top_p.get("estado")},
            "otros_picks": [p["selection_id"] for p, _ in scored[1:]],
            "empate_tecnico": gap is not None and gap < NARROW_GAP}


def rank_matches(matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Orden de los partidos por la puntuación de su mejor pick (solo los que siguen pendientes)."""
    rows = []
    for m in matches:
        top = m.get("top_pick")
        if not top or top.get("estado") not in (None, "PENDIENTE", "CANDIDATO", "SIN_APUESTA"):
            continue
        rows.append({"fixture_id": m["fixture_id"], "partido": m.get("match"), "kickoff_madrid": m.get("kickoff_madrid"),
                     "top_pick": top["seleccion"], "mercado": top.get("mercado"), "cuota": top.get("cuota"),
                     "puntuacion": top["puntuacion"], "nivel": top["nivel"]})
    rows.sort(key=lambda r: (-r["puntuacion"], str(r.get("kickoff_madrid") or "")))
    first_reliable = next((r for r in rows if r["nivel"] != "ROJO"), None)
    for i, r in enumerate(rows, start=1):
        r["posicion"] = i
        # Solo es «el mejor del día» si es un pick fiable (VERDE o AMARILLO).
        r["es_mejor_del_dia"] = r is first_reliable
    for m in matches:
        pos = next((r for r in rows if r["fixture_id"] == m["fixture_id"]), None)
        m["ranking_partido"] = {"posicion": pos["posicion"], "de": len(rows), "es_mejor_del_dia": pos["es_mejor_del_dia"]} if pos else None
    return rows


def rank_playable(matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Como `rank_matches`, pero por la puntuación de lo que se juega (`pick_jugable`), no del `top_pick` en papel."""
    rows = []
    for m in matches:
        play = m.get("pick_jugable")
        if not play or play.get("puntuacion") is None or play.get("estado") not in (None, "PENDIENTE", "CANDIDATO", "SIN_APUESTA"):
            continue
        rows.append({"fixture_id": m["fixture_id"], "kickoff_madrid": m.get("kickoff_madrid"),
                     "puntuacion": play["puntuacion"], "nivel": play.get("nivel")})
    rows.sort(key=lambda r: (-r["puntuacion"], str(r.get("kickoff_madrid") or "")))
    return rows


def rank_batches(matches: list[dict[str, Any]], created: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Un lote (packet_id) es lo ejecutable: dentro de cada uno se ordena sus partidos por la puntuación de su
    top y el mejor es el de mayor puntuación entre los que se han analizado hasta ahora (dinámico: si un partido
    nuevo puntúa más, pasa a ser el mejor). Los lotes con algún top pendiente van arriba (el más reciente primero);
    los cerrados (todo liquidado) quedan abajo. Añade `lote` a cada partido y no toca `ranking_partido`."""
    created = created or {}
    groups: dict[str, list[dict[str, Any]]] = {}
    for m in matches:
        groups.setdefault(m.get("packet_id") or "SIN_LOTE", []).append(m)
    batches = []
    for packet, ms in groups.items():
        rows = rank_matches(ms)  # rellena ranking_partido dentro del lote
        best = next((r for r in rows if r["es_mejor_del_dia"]), None)
        for r in rows:
            r["es_mejor_del_lote"] = r is best
        for m in ms:
            rp = m.get("ranking_partido")
            if rp is not None:
                rp["es_mejor_del_lote"] = rp.pop("es_mejor_del_dia")
            m["lote"] = packet
        playable = rank_playable(ms)
        batches.append({"ranking_jugable": playable,
                        # Lo que la consola pinta como «mejor del lote»: el mejor de lo que se juega.
                        "mejor_jugable_del_lote": next((r for r in playable if r["nivel"] != "ROJO"), None),
                        "packet_id": packet, "hour_madrid": next((m.get("hour_madrid") for m in ms if m.get("hour_madrid")), None),
                        "creado_utc": created.get(packet), "partidos": len(ms), "pendientes": len(rows),
                        "estado": "ABIERTO" if rows else "CERRADO", "ranking": rows, "mejor_del_lote": best})
    batches.sort(key=lambda b: (b["estado"] != "ABIERTO", _neg(b.get("creado_utc") or b.get("hour_madrid"))))
    return batches


def _neg(text: Any) -> tuple:
    return tuple(-ord(c) for c in str(text or ""))


def backtest(db_path: Path | str) -> dict[str, Any]:
    """Acierto y ROI plano por nivel de puntuación sobre los picks vigentes ya liquidados, y cuánto acierta el
    mejor pick de cada partido frente al resto. Es una medida en muestra: las constantes de `ADJUSTMENTS` no
    se ajustaron con estos datos, pero el semáforo de familia sí sale de los mismos resultados."""
    from bet_engine.ledger import picks_view

    doc = picks_view.list_picks(Path(db_path))
    rows = []
    for m in doc["matches"]:
        for p in m["picks"]:
            r = p.get("ranking")
            if r and p.get("liquidacion") in ("GANADA", "PERDIDA") and p.get("cuota"):
                rows.append({"fixture_id": m["fixture_id"], "score": r["puntuacion"], "nivel": r["nivel"], "es_top": r["es_top"],
                             "won": p["liquidacion"] == "GANADA", "odd": float(p["cuota"]), "tipo": p["tipo"]})

    def stats(rs: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(rs)
        if not n:
            return {"n": 0}
        wins = sum(x["won"] for x in rs)
        return {"n": n, "aciertos": wins, "acierto": round(wins / n, 4),
                "exige_la_cuota": round(sum(1 / x["odd"] for x in rs) / n, 4),
                "roi_plano": round(sum((x["odd"] - 1) if x["won"] else -1 for x in rs) / n, 4)}

    by_match: dict[int, list[dict[str, Any]]] = {}
    for x in rows:
        by_match.setdefault(x["fixture_id"], []).append(x)
    multi = {k: v for k, v in by_match.items() if len(v) >= 2}
    best = [max(v, key=lambda x: x["score"]) for v in multi.values()]
    rest = [x for v in multi.values() for x in v if x is not max(v, key=lambda y: y["score"])]
    return {"liquidados": len(rows), "partidos": len(by_match),
            "por_nivel": {lvl: stats([x for x in rows if x["nivel"] == lvl]) for _, lvl in LEVELS},
            "partidos_con_2_o_mas": len(multi), "mejor_de_cada_partido": stats(best), "resto": stats(rest),
            "por_tipo": {t: stats([x for x in rows if x["tipo"] == t]) for t in sorted({x["tipo"] for x in rows})}}
