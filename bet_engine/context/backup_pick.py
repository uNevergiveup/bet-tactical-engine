"""Pick de respaldo (decisión del usuario, 2026-12-08).

Qué es: en cada partido, aunque la decisión sea NO_BET, el analista de cierre señala la selección más
sólida según todo lo recogido (ficha, research, motor, Pinnacle), dentro de una franja de cuota
probable. Sin stake, a unidad fija, fuera de la monotonía. Se registra en `llm_pivots` con
kind = RESPALDO y `settle-paper` lo liquida como cualquier pivote.

Para qué sirve: medir si "lo más probable tras el análisis" acierta más de lo que dice la cuota. Con
el margen de Bwin (~9–10 % en Champions, lote 2026-12-08 20:00), un 1,45 exige un 69 % solo para no
perder: estos picks acertarán mucho y aun así pueden perder dinero. El informe
(`ledger_cli.py pivots-report`) compara el acierto con la probabilidad que exige la cuota y con el
ancla sin margen; habilitar stake es una decisión humana posterior, nunca automática.

Reglas (las valida `check-cierre-decision --cierre-json`):
- ancla >= `MIN_ANCHOR`;
- cuota >= `MIN_ODD` = 1,30 (2026-12-18, Istra–Osijek «más de 0,5 goles» @ 1,17: el 2026-12-13 se quitó el
  techo de 1,80, no el piso). Sin techo. Ledger: < 1,30 el respaldo acierta 3/5 (exigía 79 %); 1,30–1,50
  49 picks, 79,6 % frente a 71,7 %, +5,5 u; 1,50–1,80 10/22, −6 u (el techo cuesta, pero es decisión del usuario);
- mercado que `settle-paper` sabe liquidar. Los props de jugador valen como cualquier otro mercado (decisión
  del usuario, 2026-12-20: «los que se apuestan son los fiables, sin límite, salvo que no sean probables»),
  pero con las condiciones de fiabilidad de `prop_reasons`: titular (o titular probable sin XI; si no sale,
  la casa anula), `TITULAR_SOLIDO` por minutos y rol habitual `ESTABLE` que hoy no sea adverso;
- el ajuste de contexto del analista no va contra su propio respaldo (suma de `context_factors` >= 0);
- ni Pinnacle ni el motor lo contradicen claramente (`MAX_PINNACLE_GAP`, `MAX_MOTOR_GAP`); la p del
  motor no cuenta si trae `aviso_motor` (cruce entre ligas sin Elo) ni, en familias que reparten la
  fuerza entre los dos equipos (`STRENGTH_FAMILIES`), si se aleja del mercado más de
  `STRENGTH_MOTOR_MAX_GAP` (`motor_signal`).

Motor de fuerza relativa (auditoría del lote 2026-12-14, Lokomotiva–Dinamo y Gaziantep–Beşiktaş). El
motor sale de medias de API-Football que no ajustan por el rival, así que comprime al favorito hacia el
50 %: en el ledger (314 partidos 1X2, 303 liquidados) da al favorito 10 pp menos que el precio sin
margen (mediana), 25 pp con favorito < 1,30, 18 pp en 1,30–1,50, 14 pp en 1,50–1,80 y nada por encima
de 2,20; igual de local que de visitante. El favorito ganó el 55 % (precio 54 %, motor 43 %) y el Brier
del motor es peor en todos los tramos (0,253 frente a 0,213). Lo mismo en DNB, doble oportunidad,
hándicaps, goles y córners por equipo y «más córners». En esas familias, cuando el motor ve una
selección por encima del mercado en 5 pp o más, acierta MENOS que el mercado (36–38 % frente a
39–40 % en resultado; 46–53 % frente a 48–55 % por equipo): su `motor − ancla` era una antiseñal que
ordenaba primero hándicaps positivos del débil y «Menos» del favorito, y `RESPALDO_CONTRA_MOTOR`
rechazaba al favorito (1X2 de Dinamo @1,24). Por debajo de 5 pp el motor empata con el precio. Informe:
`docs/AUDITORIA_MOTOR_FUERZA_RELATIVA_2026-12-14.md`.
"""

from __future__ import annotations

from typing import Any, Iterable

KIND_BACKUP = "RESPALDO"
MIN_ANCHOR = 0.50
# Piso de cuota del respaldo (2026-12-18): con 1,17 hay que acertar >= 85,5 % solo para no perder.
MIN_ODD = 1.30
# Pinnacle por debajo del ancla en más de esto: el mercado afilado ve ese lado más débil que Bwin.
MAX_PINNACLE_GAP = 0.03
# Motor por debajo del ancla en más de esto (si su p es fiable): el modelo lo contradice.
MAX_MOTOR_GAP = 0.10
BOARD_SIZE = 10
# Decisión del usuario, 2026-12-23: córners, tarjetas y demás conteos llegan a la comparación final aunque
# el partido ofrezca pocas opciones. En 129 cierres había ~6.500 opciones aptas de goles y resultado frente
# a 360 de tarjetas, que se quedaban fuera de los 10 huecos en 25 de 58 partidos. Tras las 10 primeras se
# añade la mejor apta de cada tema que falte (en goles, córners y tarjetas, la mejor «Más» y la mejor
# «Menos»). No quita hueco a nadie, no cambia las reglas y no obliga a elegirlas.
TWO_SIDED_THEMES = ("GOLES", "CÓRNERS", "TARJETAS")
# Aprobado por el usuario, 2026-12-29: los goles no llenan la tabla (227 filas de goles frente a 19 de córners en
# los cierres desde el 21-dic) y se pide comparar siempre una opción de cuota media (las 131 tablas
# medidas ya la traían). En 118 respaldos liquidados, <= 1,35 dio −4,1 u; 1,36–1,45, +4,9 u; 1,46–1,60, +2,3 u. Es para comparar: no obliga a elegirla ni cambia las reglas.
MAX_GOAL_ROWS = 4
ALL_THEMES = ("GOLES", "RESULTADO", "CÓRNERS", "TARJETAS", "REMATES", "FALTAS", "FUERAS_DE_JUEGO", "JUGADOR")
ONE_SLOT_THEMES = ("REMATES", "FALTAS", "FUERAS_DE_JUEGO", "JUGADOR")

# Más lejos que esto del mercado, la p del motor en esas familias no cuenta: hasta 5 pp empata con el
# precio (Brier +0,0004 en resultado, +0,0010 por equipo); desde 5 pp es peor y antiseñal.
STRENGTH_MOTOR_MAX_GAP = 0.05
MOTOR_WARNING_STRENGTH = ("P_MOTOR_NO_FIABLE_FUERZA_RELATIVA: el motor no ajusta por el rival y comprime al "
                          "favorito; a más de {gap:g} pp del mercado su p no es señal")
MOTOR_WARNING_H1_GOALS = ("P_MOTOR_NO_FIABLE_SESGO_GOLES_1P: el modelo de 1.ª parte no lleva la recalibración de 90' "
                          "e infla el Menos; a más de {gap:g} pp del mercado su p no es señal")
MOTOR_WARNING_FT_GOALS = ("P_MOTOR_NO_FIABLE_GOLES_90: en el ledger el motor no mejora al precio en el total de goles; "
                          "a más de {gap:g} pp del mercado su p no es señal")


# Relación del pick con lo que el propio cierre descarta (P1.1, 2026-12-31). Solo se mide: de 29 picks en el mismo
# sentido que un veto ganaron 20, así que no hay motivo para prohibirlos.
VETO_RELATIONS = ("SIN_RELACION", "SENTIDO_CONTRARIO", "MISMO_SENTIDO", "SIN_VETO")


def _num(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out


def settleable_family(family: Any) -> bool:
    """Familias de partido o equipo que `settle-paper` liquida solas (los props van por `prop_settleable`)."""
    from bet_engine.markets import goal_grid_settlement, player_settlement, stats_settlement

    from bet_engine.markets.calibration_accreditation import canonical_family

    fam = str(family or "").upper()
    if not fam or fam.startswith("PLAYER") or fam in player_settlement.FAMILIES:
        return False
    # El catálogo emite "1X2"/"DNB" en crudo; settle-paper los compara ya canónicos
    # ("MATCH_RESULT_1X2"/"DRAW_NO_BET"). Sin esto un respaldo 1X2 salía NO_LIQUIDABLE (1548579).
    return any(f in goal_grid_settlement.SUPPORTED_FAMILIES or f in stats_settlement.SUPPORTED_FAMILIES
               for f in {fam, canonical_family(fam)})


def prop_row(row: dict[str, Any]) -> bool:
    return bool(row.get("requiere_titular")) or str(row.get("familia") or "").upper().startswith("PLAYER")


def prop_settleable(family: Any) -> bool:
    """Props de un solo jugador que `settle-paper` liquida (los duelos de dos jugadores quedan fuera)."""
    from bet_engine.markets import player_settlement

    fam = str(family or "").upper()
    return fam in player_settlement.FAMILIES and fam not in player_settlement.PAIR_FAMILIES


# Props de jugador solo en papel (decisión del usuario, 2026-12-29): nunca son el respaldo que se juega.
# Con cuota >= 1,30 y >= 50 % estimado, «1+ faltas» se cumplió el 43 % en Bwin (n = 102) y exigía el 72 %;
# entradas 42 % frente a 67 %; remates, hasta medir el conteo corregido con los bloqueados.
PAPER_ONLY_PROPS = frozenset({"PLAYER_SHOTS", "PLAYER_FOULS_COMMITTED", "PLAYER_TACKLES"})


def prop_reasons(row: dict[str, Any]) -> list[str]:
    """Condiciones de fiabilidad de un prop como respaldo (2026-12-20): completa los partidos y mantiene su rol.

    - minutos: `TITULAR_SOLIDO` (titularidades, minutos medios y pocas salidas antes del 75');
    - rol: habitual `ESTABLE` (no lo mueven entre extremo, medio y defensa) y, con XI, que hoy no sea
      adverso para el mecanismo del prop (`player_role_zone.vetoes_pick`).
    Sin perfil no se asume nada: un respaldo busca acierto, no un prop que no se puede comprobar."""
    from bet_engine.context.player_role_zone import vetoes_pick

    reasons: list[str] = []
    minutes = row.get("perfil_minutos") or {}
    if not minutes:
        reasons.append("RESPALDO_PROP_SIN_PERFIL_MINUTOS")
    elif not minutes.get("fiable"):
        reasons.append(f"RESPALDO_PROP_MINUTOS_NO_FIABLES({minutes.get('clase')}: titular "
                       f"{minutes.get('titularidades')}/{minutes.get('apariciones')}, media "
                       f"{minutes.get('minutos_medios_titular')}', {minutes.get('salidas_antes_75')} salida(s) antes del 75')")
    role = row.get("perfil_rol") or {}
    veto = vetoes_pick(role)
    level = (role.get("habitual") or {}).get("nivel")
    if veto:
        reasons.append(f"RESPALDO_PROP_{veto}")
    elif level != "ESTABLE":
        reasons.append(f"RESPALDO_PROP_ROL_NO_ESTABLE({level or 'SIN_PERFIL_DE_ROL'})")
    return reasons


def strength_family(family: Any) -> bool:
    """True si la familia reparte la fuerza entre los dos equipos (resultado, por equipo)."""
    from bet_engine.context.engine_numbers import RESULT_FAMILIES, TEAM_SPLIT_FAMILIES
    from bet_engine.markets.calibration_accreditation import canonical_family

    fam = str(family or "").upper()
    names = {fam, str(canonical_family(fam) or "").upper()}
    return bool(names & (RESULT_FAMILIES | TEAM_SPLIT_FAMILIES | {"MATCH_RESULT_1X2", "DRAW_NO_BET"}))


def ft_goal_row(row: dict[str, Any]) -> bool:
    """True en el total de goles del partido a 90' (2026-12-31): fuera de ±5 pp el motor no aporta al precio."""
    from bet_engine.context.engine_numbers import FT_GOAL_FAMILIES

    return str(row.get("familia") or "").upper() in FT_GOAL_FAMILIES


def h1_goal_bias_row(row: dict[str, Any]) -> bool:
    """True si la fila depende del modelo de goles de 1.ª parte sin recalibración de tasa (2026-12-30)."""
    from bet_engine.context.engine_numbers import H1_GOAL_FAMILIES, is_h1_asian_total
    from bet_engine.markets.calibration_accreditation import canonical_family

    fam = str(row.get("familia") or "").upper()
    names = {fam, str(canonical_family(fam) or "").upper()}
    if names & H1_GOAL_FAMILIES:
        return True
    return is_h1_asian_total(fam, row.get("canonical_key"), row.get("mercado"))


def motor_signal(row: dict[str, Any]) -> tuple[float | None, str | None]:
    """La p del motor que cuenta para el respaldo y, si no cuenta, el aviso.

    No cuenta con `aviso_motor` (cruce entre ligas sin Elo), ni en familias de fuerza relativa, tiros de un equipo o
    goles (partido y 1.ª parte) si se aleja del precio sin margen (o del ancla, si no hay partición) más de
    `STRENGTH_MOTOR_MAX_GAP`."""
    p_motor = _num(row.get("p_motor"))
    if p_motor is None:
        return None, None
    if row.get("aviso_motor"):
        return None, str(row["aviso_motor"])
    from bet_engine.context.engine_numbers import is_team_count_line

    is_strength = strength_family(row.get("familia")) or is_team_count_line(row.get("familia"), row.get("canonical_key"))
    tpl = (MOTOR_WARNING_STRENGTH if is_strength else MOTOR_WARNING_H1_GOALS if h1_goal_bias_row(row)
           else MOTOR_WARNING_FT_GOALS if ft_goal_row(row) else None)
    if tpl:
        ref = _num(row.get("p_mercado_sin_margen"))
        if ref is None:
            ref = _num((row.get("ancla") or {}).get("p"))
        if ref is not None and abs(p_motor - ref) > STRENGTH_MOTOR_MAX_GAP + 1e-9:
            return None, tpl.format(gap=STRENGTH_MOTOR_MAX_GAP * 100)
    return p_motor, None


def rejection_reasons(row: dict[str, Any], *, context_pp: float = 0.0) -> list[str]:
    """Motivos por los que una fila de `numeros_motor.json` no vale como respaldo ([] si vale)."""
    reasons: list[str] = []
    odd = _num(row.get("cuota"))
    anchor = _num((row.get("ancla") or {}).get("p"))
    if prop_row(row):
        if not prop_settleable(row.get("familia")):
            reasons.append(f"RESPALDO_NO_LIQUIDABLE({row.get('familia')})")
        if str(row.get("familia") or "").upper() in PAPER_ONLY_PROPS:
            reasons.append(f"RESPALDO_PROP_SOLO_PAPEL({row.get('familia')})")
        reasons.extend(prop_reasons(row))
    elif not settleable_family(row.get("familia")):
        reasons.append(f"RESPALDO_NO_LIQUIDABLE({row.get('familia')})")
    if odd is None:
        reasons.append("RESPALDO_SIN_CUOTA")
    elif odd < MIN_ODD - 1e-9:
        reasons.append(f"RESPALDO_CUOTA_BAJA({odd:g}<{MIN_ODD:g})")
    if anchor is None or anchor < MIN_ANCHOR:
        reasons.append(f"RESPALDO_ANCLA_BAJA({anchor}<{MIN_ANCHOR})")
    if context_pp < 0:
        reasons.append(f"RESPALDO_CONTEXTO_EN_CONTRA({context_pp:+g}pp)")
    ref = row.get("referencia_externa") or {}
    p_ref = _num(ref.get("p_justa"))
    if anchor is not None and p_ref is not None and p_ref < anchor - MAX_PINNACLE_GAP:
        reasons.append(f"RESPALDO_CONTRA_PINNACLE(justa={p_ref:.3f}<ancla={anchor:.3f}-{MAX_PINNACLE_GAP})")
    p_motor, _ = motor_signal(row)
    if anchor is not None and p_motor is not None and p_motor < anchor - MAX_MOTOR_GAP:
        reasons.append(f"RESPALDO_CONTRA_MOTOR(motor={p_motor:.3f}<ancla={anchor:.3f}-{MAX_MOTOR_GAP})")
    return reasons


def _theme_and_side(item: dict[str, Any]) -> tuple[str | None, str | None]:
    """(tema, «MAS» | «MENOS» | None) de una fila de la tabla. Los combinados no representan a ningún tema."""
    from bet_engine.context.paper_pick_rules import script_themes

    themes = script_themes({"market_family": item.get("familia"), "selection_id": item.get("selection_id")})
    if len(themes) != 1:
        return None, None
    theme = next(iter(themes)).split(":", 1)[0]
    text = str(item.get("seleccion") or "").strip().lower()
    side = "MAS" if text.startswith(("más de", "mas de")) else "MENOS" if text.startswith("menos de") else None
    return theme, side


def _themes(family: Any, selection_id: Any = None) -> set[str]:
    from bet_engine.context.paper_pick_rules import script_themes

    return {t.split(":", 1)[0] for t in script_themes({"market_family": family, "selection_id": selection_id})}


def _first_rows(ranked: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Las `limit` primeras con un máximo de `MAX_GOAL_ROWS` que dependan de los goles (combinados incluidos)."""
    out, goals = [], 0
    for item in ranked:
        if len(out) >= limit:
            break
        if "GOLES" in _themes(item.get("familia")):
            if goals >= MAX_GOAL_ROWS:
                continue
            goals += 1
        out.append(item)
    return out


def theme_status(rows: Iterable[dict[str, Any]], offered_families: Iterable[Any] | None = None) -> dict[str, str]:
    """Por tema: CON_OPCION_APTA, SIN_OPCION_APTA, SIN_NUMERO_DEL_MOTOR o NO_CAPTURADO (no está en el catálogo
    de este cierre: la casa no lo ofrecía a esa hora o la captura no lo trajo)."""
    offered: set[str] = set()
    for fam in offered_families or []:
        offered |= _themes(fam)
    priced: set[str] = set()
    valid: set[str] = set()
    for row in rows or []:
        themes = _themes(row.get("familia"))
        priced |= themes
        if not rejection_reasons(row):
            valid |= themes
    return {t: "CON_OPCION_APTA" if t in valid else "SIN_OPCION_APTA" if t in priced
            else "SIN_NUMERO_DEL_MOTOR" if t in offered else "NO_CAPTURADO" for t in ALL_THEMES}


def theme_status_lines(status: dict[str, str]) -> list[str]:
    texts = (("NO_CAPTURADO", "No están en el catálogo de este cierre (la casa no los ofrecía a esa hora o no se capturaron)"),
             ("SIN_OPCION_APTA", "Ofrecidos, pero ninguna opción cumple las reglas del respaldo"),
             ("SIN_NUMERO_DEL_MOTOR", "Ofrecidos, pero sin número del motor"))
    lines = []
    for code, text in texts:
        names = [t.lower().replace("_", " ") for t, value in status.items() if value == code]
        if names:
            lines.append(f"- {text}: {', '.join(names)}.")
    return lines


def _with_missing_themes(ranked: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Las `limit` primeras (con tope de goles) y, detrás, la mejor apta de cada tema que se haya quedado
    fuera."""
    out = _first_rows(ranked, limit)
    chosen = {id(b) for b in out}
    slots = {_theme_and_side(b) for b in out}
    present = {theme for theme, _ in slots}
    for item in ranked:
        if id(item) in chosen:
            continue
        theme, side = _theme_and_side(item)
        if theme in TWO_SIDED_THEMES and side is not None:
            missing = (theme, side) not in slots
        elif theme in TWO_SIDED_THEMES or theme in ONE_SLOT_THEMES:
            missing = theme not in present
        else:
            missing = False
        if missing:
            out.append({**item, "por_tema": True})
            slots.add((theme, side))
            present.add(theme)
    return out


def board(rows: Iterable[dict[str, Any]], limit: int = BOARD_SIZE) -> list[dict[str, Any]]:
    """Selecciones que cumplen las reglas, para el encargo. Orden: primero las que Pinnacle respalda
    (su justa >= ancla), luego las que el motor fiable ve por encima del ancla, y por ancla. La p del
    motor silenciada por `motor_signal` ordena como neutra (0 pp). Detrás de
    las `limit` primeras (máximo `MAX_GOAL_ROWS` de goles) va la mejor de cada tema que falte (`_with_missing_themes`)."""
    out = []
    for r in rows or []:
        if rejection_reasons(r):
            continue
        anchor = float(r["ancla"]["p"])
        p_ref = _num((r.get("referencia_externa") or {}).get("p_justa"))
        p_motor, warning = motor_signal(r)
        out.append({
            "selection_id": r["selection_id"], "mercado": r.get("mercado"), "seleccion": r.get("seleccion"),
            "familia": r.get("familia"), "cuota": r.get("cuota"), "ancla": round(anchor, 4),
            "fuente_ancla": (r.get("ancla") or {}).get("fuente"), "p_motor": p_motor,
            "motor_vs_ancla_pp": round((p_motor - anchor) * 100, 1) if p_motor is not None else None,
            "aviso_motor": warning,
            "pinnacle_justa": p_ref,
            "pinnacle_vs_ancla_pp": round((p_ref - anchor) * 100, 1) if p_ref is not None else None,
            "muestra_n": r.get("muestra_n"), "coste_pct": r.get("coste_pct"),
        })
    def motor_key(b: dict[str, Any]) -> float:
        if b["motor_vs_ancla_pp"] is not None:
            return b["motor_vs_ancla_pp"]
        # Motor silenciado por fuerza relativa o goles: neutro (0), ni premio ni castigo; sin modelo, al final.
        return 0.0 if str(b.get("aviso_motor") or "").startswith("P_MOTOR_NO_FIABLE_") else -99.0

    out.sort(key=lambda b: (
        not (b["pinnacle_vs_ancla_pp"] is not None and b["pinnacle_vs_ancla_pp"] >= 0),
        -motor_key(b),
        -b["ancla"]))
    return _with_missing_themes(out, limit)


def board_lines(items: list[dict[str, Any]], status: dict[str, str] | None = None) -> list[str]:
    """Tabla del encargo de cierre; con `status` (`theme_status`) dice qué temas faltan y por qué."""
    lines = ["", "### Candidatos a pick principal (`pick_respaldo`)", "",
             f"Selecciones liquidables (props de jugador incluidos si cumplen titular sólido, minutos y rol estable), con ancla >= {MIN_ANCHOR:.0%} y cuota >= {MIN_ODD:g} que ni "
             "Pinnacle ni el motor contradicen. Es solo un punto de partida: el respaldo puede ser cualquier "
             "selección del catálogo que cumpla las reglas.",
             "Compara **con el mismo nivel de análisis** goles, resultado, córners, tarjetas, remates, faltas y jugadores, "
             "en «Más» y en «Menos»: un tema con una o dos opciones vale igual si tu guion lo sostiene. Las filas "
             "**[por tema]** son la mejor opción apta de un tema que no entraba entre las primeras: no son peores ni "
             "mejores por eso. En **tarjetas** cruza el árbitro (el de la ficha/caché o, si API-Football aún traía "
             "`referee=null`, el colegiado documentado con fuente fiable en el research: no descartes tarjetas solo "
             "porque falte en API-Football), cómo llegan los dos equipos y la tensión del partido (un derbi no implica "
             "muchas tarjetas). En **córners** (la familia con mejor acierto histórico del respaldo), ten presente que "
             "el modelo arrastra ~3 pp de sesgo a la baja en líneas cortas: en «Menos de» córners exige colchón real de "
             "ritmo exterior y no desvíes una tesis de falta de gol/bajas de delanteros a córners si «Menos de» goles la "
             "expresa directo. No fuerces ninguno: si ni ficha ni research sostienen el mecanismo, descártalo.",
             f"Hay como mucho {MAX_GOAL_ROWS} filas de goles entre las primeras, para que quepan los demás temas. **Compara siempre al menos una "
             "opción de cuota 1,36–1,60** si la tabla la tiene y di en `reason` "
             "cuál fue y por qué gana tu elección. Una cuota de 1,30–1,35 exige acertar un 74–77 %: elígela solo si la ves "
             "claramente más segura que esa otra.", ""]
    lines.extend(theme_status_lines(status or {}))
    if not items:
        lines.append("- Ninguna selección de este partido cumple las reglas: el respaldo puede quedar vacío.")
        return lines
    for b in items:
        if b["p_motor"] is not None:
            motor = f"motor {b['p_motor']:.0%} ({b['motor_vs_ancla_pp']:+.1f} pp)"
        elif str(b.get("aviso_motor") or "").startswith("P_MOTOR_NO_FIABLE_FUERZA_RELATIVA"):
            motor = "motor sin p fiable (comprime al favorito)"
        elif str(b.get("aviso_motor") or "").startswith("P_MOTOR_NO_FIABLE_SESGO_GOLES_1P"):
            motor = "motor sin p fiable (sesgo al Menos en 1ª parte)"
        elif str(b.get("aviso_motor") or "").startswith("P_MOTOR_NO_FIABLE_GOLES_90"):
            motor = "motor sin p fiable (no mejora al precio en goles)"
        else:
            motor = "motor sin p fiable"
        pin = (f"Pinnacle {b['pinnacle_justa']:.0%} ({b['pinnacle_vs_ancla_pp']:+.1f} pp)"
               if b["pinnacle_justa"] is not None else "sin Pinnacle")
        tag = "**[por tema]** " if b.get("por_tema") else ""
        cost = f" · pagas de más {b['coste_pct']:.1f} %" if b.get("coste_pct") is not None else ""
        lines.append(f"- {tag}`{b['selection_id']}` {b['mercado']} → {b['seleccion']} @ {b['cuota']} · ancla "
                     f"{b['ancla']:.0%} ({b['fuente_ancla']}) · {motor} · {pin}{cost} · n={b.get('muestra_n')}")
    lines.append("- «Pagas de más» es el margen de la casa en esa cuota (probabilidad del precio sin margen × cuota). Solo "
                 "informa: entre dos opciones igual de sólidas, la de menor coste pierde menos a la larga.")
    return lines


INSTRUCTION = (
    "**Pick principal, clave `pick_respaldo` (obligatorio en cada partido, también con NO_BET; decisión del usuario, "
    "2026-12-08).** Señala la selección **más sólida del partido** según todo lo que has leído: la "
    "lectura de entrenador, la ficha, el research, el motor y Pinnacle deben apuntar al mismo lado. No busca "
    "precio sino acierto: ancla del motor >= {anchor:.0%}, **cuota >= {min_odd:g}** (piso desde el 2026-12-18; sin techo), un mercado que se "
    "liquide solo (goles, resultado, doble oportunidad, córners, tarjetas, mitades y **props de jugador**) y que "
    "Pinnacle o el motor no contradigan. **Props de jugador (decisión del usuario, 2026-12-20):** valen como "
    "cualquier otro mercado si son lo más probable, pero el jugador debe ser **titular sólido** (perfil de minutos "
    "`TITULAR_SOLIDO`: completa los partidos, sin salidas tempranas), con **rol habitual estable** (no lo mueven "
    "entre extremo, medio y defensa) que hoy no sea adverso al mecanismo, y sin XI se decide con el titular "
    "probable (si no sale, la casa anula). **Remates, faltas y entradas de jugador no valen como respaldo** "
    "(solo papel, 2026-12-29). Con XI, escribe en `reason` qué rol cumple hoy, quién le marca y por "
    "qué el rival (flojo, deja espacios, defensa caída) favorece el mecanismo. Un prop no puede ir contra tu guion. Escríbelo en el bloque como "
    '`"pick_respaldo": {{"selection_id": "<de catalogo_cierre.json>", "reason": "...", "context_factors": [...]}}` '
    "(los `context_factors` son opcionales, con el mismo formato que arriba, y su suma no puede ser negativa: "
    "si el contexto va en contra, no es tu respaldo). **Rachas, historial entre los dos y puesto en la tabla no son "
    "`context_factors` a favor:** la cuota ya los conoce y, si la fuente del ancla es `MODELO` o acaba en `+DATOS`, el "
    "motor ya los usó; ponlos con `en_precio: true` y cítalos solo en `reason` (2026-12-31). En `reason` di por qué es "
    "lo más probable con hechos "
    "concretos (filas de la ficha, research) y qué lo rompería. **Coherencia con tu propio plan (2026-12-13; "
    "Napoli–Milan: el plan decía «0-0 al descanso frecuente en ambos» y el respaldo fue «Más de 0,5 goles 1.ª parte»):** "
    "el respaldo no puede ir contra el guion que tú mismo marcaste como más probable; si tu plan dice partido "
    "cerrado, el respaldo expresa eso (u otro mercado) o explica por qué el plan se equivoca. **Prueba final contra "
    "tu propio documento (2026-12-29; Marítimo–Braga: el veto decía que la sequía del Braga era de puntería y el "
    "respaldo se apoyó en esa misma sequía):** relee tus motivos de veto, tus hallazgos y los avisos del contraste "
    "automático de los informes, y añade al objeto `\"en_contra\": [\"...\"]` con los que perjudican a este pick y, en "
    "cada uno, por qué aun así se sostiene (`[]` si no hay ninguno). Un hecho no puede restar en el candidato y sumar "
    "en el respaldo; si no puedes responder a uno, elige otro respaldo. Añade también `\"relacion_con_veto\"`: `\"MISMO_SENTIDO\"` si el pick depende de lo mismo que descartaste (vetas «Más de 2,5» por falta de gol y eliges «Más de 1,5»), `\"SENTIDO_CONTRARIO\"`, `\"SIN_RELACION\"` o `\"SIN_VETO\"`; con `MISMO_SENTIDO`, explica en `en_contra` por qué aguanta. **Freno anti-rotura en «Menos de» goles "
    "(2026-12-30; Hapoel Petah Tikva–Maccabi Haifa 1-2 HT, 2-5 FT):** no elijas «Menos de 1,5 goles 1.ª parte» ni un "
    "«Menos de» corto de goles contra un favorito cuando tu propio cierre documente en el débil **portero suplente, "
    "defensa improvisada o goleada reciente encajada**; en ese escenario un error temprano rompe el guion y la lectura "
    "va al mercado del favorito (resultado, goles del favorito o hándicap), no a un Under. En una "
    "**eliminatoria**, di en `reason` qué le pasa a este pick con un 0-0 o 1-0 largo según el formato (prórroga o "
    "penaltis directos); es orientación, no un veto. **Cifras:** cita "
    "PARTIDOS (con gol, ganados, 0-0 al descanso), nunca goles sumados como si fueran partidos (14 goles en 10 "
    "partidos no es «marca casi siempre»), di la ventana y la competición de la que sale y contra qué rivales (el "
    "puesto del rival cuenta: marcarle al colista no es marcarle a un TOP). **No escribas «el motor no lo "
    "contradice» si la fila dice «motor sin p fiable»:** sin modelo el motor no opina; di «sin respaldo del motor». "
    "Puede ser el mismo candidato. **Es la apuesta "
    "que el usuario juega** (decisión del usuario, 2026-12-10): 1 unidad fija, sin stake del motor y con freno de "
    "pérdidas; elígelo para acertar, no por cubrir el expediente. El ledger mide si acierta más de lo que exige la "
    "cuota. Si de verdad ninguna "
    "selección cumple, pon `\"pick_respaldo\": null` y explica por qué en el documento."
).format(anchor=MIN_ANCHOR, min_odd=MIN_ODD)
