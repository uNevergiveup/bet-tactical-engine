"""Mercados raros y sin número del motor, rescatables por lectura de partido (2026-12-09).

Post-mortem Betis–Como y Man City–Barça (decisión del usuario: «mientras haya data y se pueda razonar
un pick, sea prop o cualquier otro, debe ser rescatable»). Yo Sports ofrece mercados que el motor no
modela o modela sin stake: «Marca desde fuera del área», «Marca de cabeza», penaltis, rojas, córners y
remates por tramos de minutos, duelos de jugadores, remates totales del partido, córners de la 1.ª
parte... Antes solo llegaban al encargo como un recuento y el analista no los veía.

Este módulo arma, sin E/S, dos tableros para el encargo de cierre:

1. **Sin número del motor**: cada mercado del catálogo cuyas selecciones no tienen `p_motor`, con
   sus cuotas, el precio sin margen (del propio mercado si es una partición; si no, la cuota menos el
   mayor margen de dos vías del partido, como en los props), si `settle-paper` lo liquida solo o hay
   que cerrarlo a mano (`tools/ledger_cli.py settle-pivot`) y qué datos sirven para razonarlo.
2. **Raros con número**: familias de nicho (remates, tiros a puerta, faltas, fueras de juego, paradas,
   córners y tarjetas por mitad, tramos de minutos, duelos de jugadores) con la selección en la que
   motor y precio más discrepan.

Son candidatos a `pick_secundario` o `paper_pivots` (sin stake). No cambian ninguna decisión.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from typing import Any

from bet_engine.context.engine_numbers import is_player_prop, prop_anchor

MAX_HEADERS = 60
MAX_SELECTIONS = 12
MAX_MODELED = 20

# Familias con número del motor que casi ninguna casa ofrece o que el analista suele pasar por alto.
NICHE_FAMILIES = frozenset({
    "SHOTS_COLLECTIVE", "ON_TARGET_COLLECTIVE", "ON_TARGET_MOST", "FOULS_COLLECTIVE", "OFFSIDES_COLLECTIVE",
    "SAVES_TEAM", "SAVES_TOTAL", "CORNERS_TOTAL_H1", "CORNERS_TOTAL_H2", "CORNERS_TEAM_H1", "CORNERS_TEAM_H2",
    "CORNERS_MOST", "CORNERS_MOST_H1", "CORNERS_MOST_H2", "CORNERS_HANDICAP_3W", "CARDS_MOST", "CARDS_MOST_H1",
    "CARDS_MOST_H2", "CARDS_HANDICAP_3W", "PLAYER_H2H_ON_TARGET", "PLAYER_H2H_GOALS", "PLAYER_EITHER_SCORES",
    "PLAYER_SCORER_H1", "TEAM_WIN_A_HALF", "WINDOW_MOST_GOALS", "GOALS_WINDOW", "GOALS_WINDOW_TEAM",
})

# (patrón sobre el título en minúsculas, datos con los que se razona). El primero que casa manda.
_HINTS: tuple[tuple[str, str], ...] = (
    (r"fuera del [aá]rea", "remates por 90' del jugador (PLAYER_SHOTS) y su perfil de disparo lejano en el "
                           "research; repliegue del rival (bloque bajo = más remate exterior). API-Football no da la zona."),
    (r"de cabeza", "centros y córners de su equipo, altura frente a los centrales rivales, balón parado del "
                   "scouting; API-Football no da la parte del cuerpo."),
    (r"tarjeta roja|roja recibida", "perfil del árbitro (rojas por partido), duelos calientes de banda, "
                                    "derbi o revancha, tarjetas recientes de los implicados."),
    (r"penal", "árbitro y VAR, regateadores que pisan el área (faltas recibidas), lanzadores habituales."),
    (r"al palo", "remates y tiros a puerta esperados del partido; muy aleatorio."),
    (r"propia meta", "muy aleatorio: centros rasos al área chica y presión sobre la salida."),
    (r"0:00-4:59|00:00 y el 05:00|0:00-14:59|min\. 00:00", "patrón de salida de cada equipo (minutos de gol "
                                                             "de la ficha), presión inicial, córners y remates tempranos."),
    (r"marca primero|anota 0:00", "goleadores probables, penaltis, ritmo de gol esperado."),
    (r"1[ªa] mitad|1[ªa] parte", "tasa del jugador o del equipo a 90' × ~0,45 y guion de la 1.ª parte."),
    (r"pago anticipado", "1X2 más la opción de ir 2 goles arriba en algún momento."),
    (r"duelo de jugadores|cualquiera de los dos", "tasas por 90' de los dos jugadores, rol en el XI y rival directo."),
    (r"fuera(s)? de juego", "fueras de juego por 90', línea defensiva alta del rival y delanteros que atacan "
                            "la espalda frente a un bloque bajo."),
    (r"paradas", "tiros a puerta esperados del rival menos sus goles; portero titular."),
    (r"gana al menos una parte|gana sin|portería a cero", "fuerza relativa y guion por mitades (ficha: goles por mitad)."),
    (r"tiros|remates|disparos", "remates por 90' de equipo o jugador, bloque del rival y guion por marcador."),
    (r"c[oó]rner", "córners por 90' y por mitad, bloque bajo rival y amplitud de los extremos."),
    (r"tarjeta", "perfil del árbitro, duelos de banda, faltas por 90'."),
)

_LINE_RE = re.compile(r"(m[aá]s|menos) de (\d+(?:[.,]\d+)?)", re.I)


def _hint(header: str) -> str:
    low = header.lower()
    for pattern, text in _HINTS:
        if re.search(pattern, low):
            return text
    return "lectura de partido (guion, rol en el XI, árbitro)."


def auto_settleable(entry: dict[str, Any]) -> bool:
    """True si `settle-paper` sabe liquidar la selección con los datos de API-Football."""
    from bet_engine.markets.goal_grid_settlement import SUPPORTED_FAMILIES as GRID, canonical_family
    from bet_engine.markets.stats_settlement import SUPPORTED_FAMILIES as STATS

    family = str(entry.get("market_family") or "").upper()
    if not entry.get("canonical_key") or family == "UNMAPPED_COMMERCIAL_MARKET":
        return False
    return family in STATS or canonical_family(family) in GRID


def _fair_prices(entries: list[dict[str, Any]], margin: float | None) -> dict[str, float | None]:
    """Precio sin margen por selection_id: partición del propio mercado (Sí/No, 1X2, Más/Menos de la
    misma línea) o, si no lo es, la cuota menos el mayor margen de dos vías del partido."""
    out: dict[str, float | None] = {}
    groups: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        m = _LINE_RE.search(str(e.get("selection_literal") or ""))
        groups.setdefault(m.group(2).replace(",", ".") if m else "_", []).append(e)
    for key, group in groups.items():
        odds = [float(e["odd"]) for e in group]
        inv = sum(1.0 / o for o in odds)
        partition = 2 <= len(group) <= 3 and 1.0 <= inv <= 1.35 and (key != "_" or len(entries) <= 3)
        for e, o in zip(group, odds):
            if partition:
                out[e["selection_id"]] = round((1.0 / o) / inv, 4)
            else:
                out[e["selection_id"]] = prop_anchor(o, margin)[0]
    return out


def _valid(entry: dict[str, Any]) -> bool:
    try:
        return bool(entry.get("selection_id")) and float(entry.get("odd")) > 1.0
    except (TypeError, ValueError):
        return False


def board(catalog_entries: list[dict[str, Any]], numbers_doc: dict[str, Any] | None) -> dict[str, Any]:
    """{"sin_numero": [...], "raros_con_numero": [...]} para el encargo y `numeros_motor.json`."""
    numbers_doc = numbers_doc or {}
    rows = {r.get("selection_id"): r for r in numbers_doc.get("filas") or []}
    margin = numbers_doc.get("margen_max_2vias_partido")
    by_header: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for e in catalog_entries or []:
        if not _valid(e):
            continue
        if (rows.get(e["selection_id"]) or {}).get("p_motor") is not None:
            continue
        by_header.setdefault(str(e.get("market_header_literal") or ""), []).append(e)
    unpriced = []
    for header, group in by_header.items():
        fair = _fair_prices(group, margin)
        player = any(is_player_prop(e) for e in group)
        unpriced.append({
            "mercado": header, "familia": group[0].get("market_family"),
            "liquidacion": "AUTO" if all(auto_settleable(e) for e in group) else "MANUAL",
            "prop_jugador": player, "datos_para_razonar": _hint(header),
            "selecciones": [{"selection_id": e["selection_id"], "seleccion": e.get("selection_literal"),
                             "cuota": float(e["odd"]), "p_sin_margen": fair.get(e["selection_id"])}
                            for e in sorted(group, key=lambda x: float(x["odd"]))],
        })
    # Primero lo que no es prop (los props sin número ya salen en el tablero de props y en duelos).
    unpriced.sort(key=lambda r: (r["prop_jugador"], r["mercado"]))
    modeled = []
    best: dict[str, dict[str, Any]] = {}
    for r in numbers_doc.get("filas") or []:
        if r.get("p_motor") is None or str(r.get("familia") or "").upper() not in NICHE_FAMILIES:
            continue
        anchor = r.get("p_mercado_sin_margen")
        if anchor is None:
            anchor = (r.get("ancla") or {}).get("p")
        if anchor is None:
            continue
        gap = float(r["p_motor"]) - float(anchor)
        current = best.get(r.get("mercado"))
        if current is None or gap > current["ventaja_pp"] / 100.0:
            best[r.get("mercado")] = {"mercado": r.get("mercado"), "familia": r.get("familia"),
                                      "selection_id": r["selection_id"], "seleccion": r.get("seleccion"),
                                      "cuota": r.get("cuota"), "p_motor": r["p_motor"], "p_precio": anchor,
                                      "ventaja_pp": round(gap * 100.0, 1),
                                      "stake_motor": bool(r.get("puede_tener_stake_motor"))}
    modeled = sorted(best.values(), key=lambda x: -x["ventaja_pp"])[:MAX_MODELED]
    return {"sin_numero": unpriced, "raros_con_numero": modeled}


def board_lines(doc: dict[str, Any]) -> list[str]:
    """Bloque Markdown del encargo de cierre."""
    unpriced = doc.get("sin_numero") or []
    modeled = doc.get("raros_con_numero") or []
    if not unpriced and not modeled:
        return []
    lines = ["", "### Mercados raros rescatables (pick secundario o pivote en papel)", "",
             "Yo Sports ofrece mercados que casi nadie ofrece o que el motor no precia. **Son tan elegibles como "
             "cualquier otro** para `pick_secundario` o `paper_pivots` si tu lectura de entrenador los sostiene "
             "(bloque bajo rival → córners de 1.ª parte o remates exteriores; partido trabado y sin ritmo → menos "
             "remates; lateral de circunstancias → tarjeta o penalti). Razónalos con los datos indicados y cita la "
             "fuente en `reason`. El ledger los mide contra el precio sin margen. Liquidación `AUTO`: `settle-paper` "
             "la cierra con API-Football; `MANUAL`: se cierra con `tools/ledger_cli.py settle-pivot`."]
    if modeled:
        lines.extend(["", "**Con número del motor (sin stake), donde motor y precio más discrepan:**", ""])
        for r in modeled:
            lines.append(f"- `{r['selection_id']}` · {r['mercado']} → {r['seleccion']} @ {r['cuota']} · motor "
                         f"{r['p_motor']:.0%} vs precio {r['p_precio']:.0%} ({r['ventaja_pp']:+.1f} pp)")
    if unpriced:
        lines.extend(["", "**Sin número del motor** (precio sin margen entre paréntesis):", ""])
        for r in unpriced[:MAX_HEADERS]:
            sels = r["selecciones"]
            shown = "; ".join(
                f"`{s['selection_id']}` {s['seleccion']} @ {s['cuota']}"
                + (f" ({s['p_sin_margen']:.0%})" if s.get("p_sin_margen") is not None else "")
                for s in sels[:MAX_SELECTIONS])
            more = f"; … {len(sels) - MAX_SELECTIONS} más en el catálogo" if len(sels) > MAX_SELECTIONS else ""
            lines.append(f"- **{r['mercado']}** [{r['liquidacion']}] · {shown}{more} · razónalo con: "
                         f"{r['datos_para_razonar']}")
        if len(unpriced) > MAX_HEADERS:
            lines.append(f"- … {len(unpriced) - MAX_HEADERS} mercados más sin número (props de jugador sobre todo) en `mercados_raros.json`, junto a este encargo.")
    return lines
