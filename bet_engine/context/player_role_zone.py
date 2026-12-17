"""Rol del jugador dentro del campo antes de un prop (decisión del usuario, 2026-12-13).

Un prop de remates, tiros a puerta, goles, asistencias o faltas no depende solo de que el jugador sea
titular y complete los minutos (`player_minutes`): depende de DÓNDE juega y de quién tiene enfrente.
Caso Lyon–Marsella: Højbjerg, titular fijo de 90', pero pivote que «se incrusta entre centrales» en la
salida; su tasa de remates sale de partidos en que jugó más arriba. La casa anula el prop si no es
titular, no si juega en otro puesto.

Qué hace este módulo (todo con datos que ya están en la muestra y en el XI, sin llamadas nuevas):

1. `habitual_role(sample)`: con el `grid` y la formación de sus últimas titularidades clasifica cada
   partido en una clase de rol (DEFENSA, MEDIO_DEFENSIVO, MEDIO, MEDIO_OFENSIVO, BANDA_MEDIA,
   BANDA_ALTA, ATAQUE) y devuelve la clase habitual, cuánto se repite (`ESTABLE` >= 70 %, `VARIABLE`
   >= 50 %, `INESTABLE`) y qué tasa de acierto tuvo el prop en cada clase.
2. `role_check(...)`: con el `grid` de hoy (XI confirmado) compara el rol de hoy con el habitual:
   `IGUAL`, `MAS_ADELANTADO`, `MAS_ATRASADO` o `DISTINTO` (mismo nivel, otra función), y lo traduce a
   un efecto sobre ESA familia de prop: `FAVORABLE`, `NEUTRO`, `ADVERSO`. Un `ADVERSO` veta el
   `PICK_LLM` (`PICK_LLM_PROP_ROL_ADVERSO`); un `FAVORABLE` o un rol que coincide con muchos aciertos de
   la muestra es el único refuerzo que cuenta como contexto (el LLM lo escribe como `context_factor`).
3. `direct_markers(...)`: quién le marca hoy (lateral del carril contrario, centrales rivales o medios
   rivales según el rol) con sus tasas (regateado/90', faltas/90') y avisos del rival (línea de cinco,
   defensor reconvertido o de muestra corta), más el factor del rival en esa estadística.

Límite: el `grid` es la posición de salida. Un cambio de rol durante el partido (Valverde que se
mueve de banda al centro) no se ve aquí; la estabilidad histórica del rol es la mejor defensa.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from bet_engine.context.wing_duels import OPPOSITE, formation_widths, lane_of, parse_grid

MIN_STARTS_WITH_GRID = 4
ROLE_SAMPLE_STARTS = 10
STABLE_SHARE = 0.70
VARIABLE_SHARE = 0.50
MIN_IN_ROLE_N = 3
HIGH_WIDE_DEPTH = 0.60
# Nivel ofensivo de cada clase (de menos a más adelantado).
ROLE_LEVEL = {"PORTERO": -1, "DEFENSA": 0, "MEDIO_DEFENSIVO": 1, "MEDIO": 2, "BANDA_MEDIA": 2,
              "MEDIO_OFENSIVO": 3, "BANDA_ALTA": 3, "ATAQUE": 4}
ROLE_TEXT = {"PORTERO": "portero", "DEFENSA": "defensa (central o lateral)", "MEDIO_DEFENSIVO": "pivote / medio defensivo",
             "MEDIO": "medio centro", "BANDA_MEDIA": "banda de la línea media (carrilero, ala de 4-4-2)",
             "MEDIO_OFENSIVO": "mediapunta / medio ofensivo", "BANDA_ALTA": "extremo", "ATAQUE": "delantero centro"}

ATTACK_FAMILIES = frozenset({"PLAYER_SHOTS", "PLAYER_ON_TARGET", "PLAYER_SCORER", "PLAYER_SCORER_H1", "PLAYER_ASSISTS",
                             "PLAYER_GOAL_OR_ASSIST", "PLAYER_OFFSIDES", "PLAYER_H2H_ON_TARGET", "PLAYER_H2H_GOALS",
                             "PLAYER_EITHER_SCORES"})
DEFENSE_FAMILIES = frozenset({"PLAYER_FOULS_COMMITTED", "PLAYER_CARDS", "PLAYER_TACKLES"})


def role_class(grid: str | None, formation: str | None) -> dict[str, Any] | None:
    """Clase de rol de un `grid` en una formación; None si no cuadra."""
    pos = parse_grid(grid)
    widths = formation_widths(formation)
    if not pos or not widths:
        return None
    if pos[0] == 1:
        return {"clase": "PORTERO", "carril": "C", "profundidad": 0.0}
    lane = lane_of(grid, formation)
    if not lane:
        return None
    lane_letter, row, _ = lane
    idx = row - 2
    lines = len(widths)
    depth = idx / (lines - 1) if lines > 1 else 0.5
    if idx == 0:
        clase = "DEFENSA"
    elif lane_letter in ("L", "R"):
        clase = "BANDA_ALTA" if depth >= HIGH_WIDE_DEPTH else "BANDA_MEDIA"
    elif depth >= 0.85:
        clase = "ATAQUE"
    elif depth > 0.5:
        clase = "MEDIO_OFENSIVO"
    elif depth == 0.5:
        clase = "MEDIO"
    else:
        clase = "MEDIO_DEFENSIVO"
    return {"clase": clase, "carril": lane_letter, "profundidad": round(depth, 2)}


def _attack_like(family: str | None) -> bool | None:
    fam = str(family or "").upper()
    if fam in ATTACK_FAMILIES:
        return True
    if fam in DEFENSE_FAMILIES:
        return False
    return None


def habitual_role(sample: list[dict[str, Any]] | None, *, threshold: float | None = None) -> dict[str, Any]:
    """Clase habitual del jugador en sus últimas titularidades con `grid` y formación."""
    starts = [g for g in (sample or []) if g.get("role") == "STARTER" and g.get("grid") and g.get("team_formation")]
    starts.sort(key=lambda g: str(g.get("kickoff_utc") or ""), reverse=True)
    starts = starts[:ROLE_SAMPLE_STARTS]
    classes = [(g, role_class(g["grid"], g["team_formation"])) for g in starts]
    classes = [(g, c) for g, c in classes if c]
    n = len(classes)
    if n < MIN_STARTS_WITH_GRID:
        return {"estado": "MUESTRA_CORTA", "titularidades_con_grid": n, "nivel": "DESCONOCIDO",
                "nota": f"menos de {MIN_STARTS_WITH_GRID} titularidades con alineación: no se sabe su rol habitual"}
    counts = Counter(c["clase"] for _, c in classes)
    modal, modal_n = counts.most_common(1)[0]
    share = modal_n / n
    level = "ESTABLE" if share >= STABLE_SHARE else "VARIABLE" if share >= VARIABLE_SHARE else "INESTABLE"
    by_class: dict[str, dict[str, int]] = {}
    for g, c in classes:
        rec = by_class.setdefault(c["clase"], {"n": 0, "hits": 0})
        rec["n"] += 1
        if threshold is not None and g.get("value") is not None:
            rec["hits"] += int(float(g["value"]) >= threshold)
    return {"estado": "OK", "titularidades_con_grid": n, "clase_habitual": modal, "comparte_clase_habitual": round(share, 2),
            "nivel": level, "clases": dict(counts), "aciertos_por_clase": by_class,
            "nota": f"{modal_n} de {n} titularidades como {ROLE_TEXT[modal]}"}


def _effect(attack: bool | None, today: str, habitual: str) -> str:
    """Efecto del rol de hoy sobre la familia de prop."""
    if attack is None or today == habitual:
        return "NEUTRO"
    delta = ROLE_LEVEL[today] - ROLE_LEVEL[habitual]
    if delta == 0:
        return "NEUTRO"
    if attack:
        return "FAVORABLE" if delta > 0 else "ADVERSO"
    # Faltas, tarjetas y entradas: recuperar balón abajo y en el medio; arriba apenas hay duelos defensivos.
    if today in ("MEDIO_DEFENSIVO", "MEDIO", "DEFENSA") and delta < 0 and habitual not in ("DEFENSA",):
        return "FAVORABLE"
    return "ADVERSO" if delta > 0 else "NEUTRO"


def role_check(sample: list[dict[str, Any]] | None, *, family: str | None, threshold: float | None,
               today_grid: str | None, today_formation: str | None) -> dict[str, Any]:
    """Perfil habitual + rol de hoy. Sin `today_grid` (sin XI) solo informa del habitual."""
    habitual = habitual_role(sample, threshold=threshold)
    out = {"habitual": habitual, "hoy": None, "direccion": "SIN_XI", "efecto": "SIN_XI", "familia_tipo":
           {True: "ofensiva", False: "defensiva", None: "otra"}[_attack_like(family)]}
    if habitual.get("estado") != "OK":
        out["efecto"] = "DESCONOCIDO"
        return out
    if not today_grid:
        return out
    today = role_class(today_grid, today_formation)
    if not today:
        out.update({"direccion": "GRID_NO_CUADRA", "efecto": "DESCONOCIDO"})
        return out
    out["hoy"] = {**today, "grid": today_grid, "formacion": today_formation}
    hab = habitual["clase_habitual"]
    delta = ROLE_LEVEL[today["clase"]] - ROLE_LEVEL[hab]
    if today["clase"] == hab:
        direction = "IGUAL"
    elif delta > 0:
        direction = "MAS_ADELANTADO"
    elif delta < 0:
        direction = "MAS_ATRASADO"
    else:
        direction = "DISTINTO"
    effect = _effect(_attack_like(family), today["clase"], hab)
    if direction == "DISTINTO":
        effect = "NEUTRO"
    out.update({"direccion": direction, "efecto": effect})
    rec = (habitual.get("aciertos_por_clase") or {}).get(today["clase"]) or {}
    if threshold is not None and rec.get("n", 0) >= MIN_IN_ROLE_N:
        out["muestra_en_el_rol_de_hoy"] = {"partidos": rec["n"], "aciertos": rec["hits"]}
    elif threshold is not None:
        out["muestra_en_el_rol_de_hoy"] = {"partidos": rec.get("n", 0), "aciertos": rec.get("hits", 0),
                                           "aviso": f"menos de {MIN_IN_ROLE_N} partidos en este rol: sin base propia"}
    return out


def vetoes_pick(check: dict[str, Any] | None) -> str | None:
    """Motivo (para `check-cierre-decision`) si el rol impide un PICK_LLM de prop; None si no."""
    if not check:
        return None
    habitual = check.get("habitual") or {}
    if check.get("efecto") == "ADVERSO":
        hoy = check.get("hoy") or {}
        return (f"ROL_ADVERSO(hoy {hoy.get('clase')} grid {hoy.get('grid')} frente a habitual "
                f"{habitual.get('clase_habitual')}: {check.get('direccion')})")
    if habitual.get("nivel") == "INESTABLE":
        return f"ROL_INESTABLE({habitual.get('nota')})"
    return None


# --------------------------------------------------------------------------- marca directa


def _mirror_players(roster: list[dict[str, Any]], formations: dict[str, str], side: str) -> list[dict[str, Any]]:
    out = []
    for p in roster:
        if p.get("role") != "TITULAR" or p.get("side") != side or not p.get("grid"):
            continue
        rc = role_class(p["grid"], formations.get(side))
        if rc:
            out.append({**p, "_rc": rc})
    return out


def _marker_entry(p: dict[str, Any], profiles: dict[Any, dict[str, Any]], side: str) -> dict[str, Any]:
    prof = profiles.get((side, p.get("player_id"))) or {}
    per90, ratio = prof.get("per90") or {}, prof.get("vs_position_mean") or {}
    flags = []
    if not prof or (prof.get("minutes") or 0) < 270:
        flags.append("MUESTRA_CORTA")
    if prof and prof.get("position") not in (None, "D", "DEFAULT") and p["_rc"]["clase"] in ("DEFENSA",):
        flags.append("DEFENSOR_DE_CIRCUNSTANCIAS")
    return {"nombre": p.get("name"), "grid": p.get("grid"), "clase": p["_rc"]["clase"],
            "minutos_muestra": prof.get("minutes"), "regateado_90": per90.get("dribbled_past"),
            "regateado_vs_media": ratio.get("dribbled_past"), "faltas_90": per90.get("fouls_committed"),
            "faltas_vs_media": ratio.get("fouls_committed"), "avisos": flags}


def direct_markers(player: dict[str, Any], roster: list[dict[str, Any]], formations: dict[str, str],
                   profiles: dict[Any, dict[str, Any]], *, family: str | None,
                   opponent_factor: float | None = None) -> dict[str, Any]:
    """Quién le marca hoy a `player` (entrada del `api_roster` con `side` y `grid`) y qué pinta tiene."""
    side = player.get("side")
    other = "away" if side == "home" else "home"
    mine = role_class(player.get("grid"), formations.get(side))
    rivals = _mirror_players(roster, formations, other)
    if not mine or not rivals:
        return {"estado": "SIN_XI_CON_GRID"}
    clase = mine["clase"]
    attack = _attack_like(family)
    markers: list[dict[str, Any]]
    if mine["carril"] in ("L", "R") and clase in ("BANDA_ALTA", "BANDA_MEDIA"):
        lane = OPPOSITE[mine["carril"]]
        wide = [p for p in rivals if p["_rc"]["carril"] == lane and p["_rc"]["clase"] in ("DEFENSA", "BANDA_MEDIA")]
        markers = [m for m in sorted(wide, key=lambda p: ROLE_LEVEL[p["_rc"]["clase"]])][:1]
        basis = "lateral o carrilero del carril contrario"
    elif clase == "ATAQUE":
        markers = [p for p in rivals if p["_rc"]["clase"] == "DEFENSA" and p["_rc"]["carril"] == "C"]
        basis = "centrales rivales"
    else:
        markers = [p for p in rivals if p["_rc"]["clase"] in ("MEDIO_DEFENSIVO", "MEDIO") and p["_rc"]["carril"] == "C"]
        basis = "medios centrales rivales (quien le sale al paso)"
    entries = [_marker_entry(p, profiles, other) for p in markers]
    back_line = sum(1 for p in rivals if p["_rc"]["clase"] == "DEFENSA")
    notes = []
    if back_line >= 5:
        notes.append(f"el rival defiende con {back_line} en la línea defensiva: menos espacio para remates desde segunda línea")
    verdict = "NEUTRO"
    if attack is True and entries:
        weak = any(("MUESTRA_CORTA" in e["avisos"] or "DEFENSOR_DE_CIRCUNSTANCIAS" in e["avisos"]
                    or (e["regateado_vs_media"] or 0) >= 1.25) for e in entries)
        strong = (all((e["regateado_vs_media"] or 9) <= 0.75 and "MUESTRA_CORTA" not in e["avisos"] for e in entries)
                  and bool(entries))
        verdict = "MARCA_DEBIL" if weak else "MARCA_FUERTE" if strong or back_line >= 5 else "NEUTRO"
    if opponent_factor is not None:
        notes.append(f"el rival concede ×{opponent_factor:g} de la media de la liga en esta estadística")
    return {"estado": "OK", "rol_de_hoy": clase, "base": basis, "marcadores": entries, "linea_defensiva_rival": back_line,
            "lectura": verdict, "notas": notes}


# --------------------------------------------------------------------------- texto del encargo


def role_line(check: dict[str, Any] | None, markers: dict[str, Any] | None = None) -> str:
    """Una línea para `numeros_motor` / encargo."""
    if not check:
        return ""
    hab = check.get("habitual") or {}
    if hab.get("estado") != "OK":
        return f"**rol: sin datos** ({hab.get('nota')}) · "
    hoy = check.get("hoy")
    base = f"rol habitual {ROLE_TEXT[hab['clase_habitual']]} ({hab['nota']}; {hab['nivel']})"
    if not hoy:
        return f"**{'⚠ ' if hab['nivel'] != 'ESTABLE' else ''}{base}; hoy sin XI** · "
    mark = {"ADVERSO": "⛔ ", "FAVORABLE": "✅ "}.get(check["efecto"], "")
    text = (f"**{mark}rol hoy {ROLE_TEXT[hoy['clase']]} (grid {hoy['grid']}): {check['direccion']}, efecto "
            f"{check['efecto']}** ({base})")
    m = check.get("muestra_en_el_rol_de_hoy")
    if m:
        text += f" · en ese rol {m['aciertos']}/{m['partidos']} partidos con el prop cumplido" + (f" ({m['aviso']})" if m.get("aviso") else "")
    if markers and markers.get("estado") == "OK":
        names = ", ".join(f"{e['nombre']} (regateado {e['regateado_90'] if e['regateado_90'] is not None else '—'}/90, faltas "
                          f"{e['faltas_90'] if e['faltas_90'] is not None else '—'}/90{', ' + '/'.join(e['avisos']) if e['avisos'] else ''})"
                          for e in markers["marcadores"]) or "sin marcador claro"
        text += f" · marca: {markers['lectura']} → {names}" + (f" · {'; '.join(markers['notas'])}" if markers["notas"] else "")
    return text + " · "


INSTRUCTION = (
    "**Rol del jugador y su marca antes de cualquier prop (obligatorio, decisión del usuario, 2026-12-13; Lyon–Marsella: "
    "Højbjerg, titular de 90', pero pivote que se incrusta entre centrales).** Titular y minutos no bastan: el prop "
    "depende de dónde juega hoy y de quién le marca. Mira la parte «rol» de cada prop del encargo: "
    "**(1)** rol habitual y cuánto se repite (`ESTABLE`/`VARIABLE`/`INESTABLE`); **(2)** con XI, el rol de hoy frente "
    "al habitual: `IGUAL`, `MAS_ADELANTADO`, `MAS_ATRASADO` o `DISTINTO` y su efecto sobre ESTA familia (más adelantado "
    "favorece remates, tiros a puerta, goles y asistencias; más atrasado los perjudica, y al revés para faltas, entradas "
    "y tarjetas); **(3)** los partidos de la muestra jugados en el rol de hoy (si no llega a 3, no hay base propia); "
    "**(4)** su marca directa y la línea rival. Reglas: un rol `ADVERSO` o `INESTABLE` veta el `PICK_LLM` de prop "
    "(`PICK_LLM_PROP_ROL_ADVERSO`/`_INESTABLE`); un rol `FAVORABLE` (o `IGUAL` con la muestra en ese rol cumpliendo el prop) "
    "más una marca `MARCA_DEBIL` es el único refuerzo que puedes escribir como `context_factor` (`en_precio: false`, "
    "hasta +2 pp, con la evidencia: rol, grid y marca); una `MARCA_FUERTE` o una línea de cinco rival resta. Sin XI, "
    "escribe qué rol das por hecho y deja el prop a la comprobación de T-75 (solo veto). No supongas el rol por la "
    "etiqueta M/F de la API ni por el nombre del puesto."
)
