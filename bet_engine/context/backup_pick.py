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
- cuota en `ODD_BAND` y ancla del motor >= `MIN_ANCHOR`;
- mercado que `settle-paper` sabe liquidar y que no es prop de jugador (Bwin anula si no es titular);
- el ajuste de contexto del analista no va contra su propio respaldo (suma de `context_factors` >= 0);
- ni Pinnacle ni el motor lo contradicen claramente (`MAX_PINNACLE_GAP`, `MAX_MOTOR_GAP`); la p del
  motor no cuenta si trae `aviso_motor` (cruce entre ligas sin Elo).
"""

from __future__ import annotations

from typing import Any, Iterable

KIND_BACKUP = "RESPALDO"
ODD_BAND = (1.30, 1.80)
MIN_ANCHOR = 0.50
# Pinnacle por debajo del ancla en más de esto: el mercado afilado ve ese lado más débil que Bwin.
MAX_PINNACLE_GAP = 0.03
# Motor por debajo del ancla en más de esto (si su p es fiable): el modelo lo contradice.
MAX_MOTOR_GAP = 0.10
BOARD_SIZE = 10


def _num(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out


def settleable_family(family: Any) -> bool:
    """Familias que `settle-paper` liquida solas, sin props de jugador."""
    from bet_engine.markets import goal_grid_settlement, player_settlement, stats_settlement

    fam = str(family or "").upper()
    if not fam or fam.startswith("PLAYER") or fam in player_settlement.FAMILIES:
        return False
    return fam in goal_grid_settlement.SUPPORTED_FAMILIES or fam in stats_settlement.SUPPORTED_FAMILIES


def rejection_reasons(row: dict[str, Any], *, context_pp: float = 0.0) -> list[str]:
    """Motivos por los que una fila de `numeros_motor.json` no vale como respaldo ([] si vale)."""
    reasons: list[str] = []
    odd = _num(row.get("cuota"))
    anchor = _num((row.get("ancla") or {}).get("p"))
    if row.get("requiere_titular") or str(row.get("familia") or "").upper().startswith("PLAYER"):
        reasons.append("RESPALDO_PROP_DE_JUGADOR")
    elif not settleable_family(row.get("familia")):
        reasons.append(f"RESPALDO_NO_LIQUIDABLE({row.get('familia')})")
    if odd is None or not ODD_BAND[0] <= odd <= ODD_BAND[1]:
        reasons.append(f"RESPALDO_CUOTA_FUERA_DE_FRANJA({odd}∉{ODD_BAND[0]:.2f}–{ODD_BAND[1]:.2f})")
    if anchor is None or anchor < MIN_ANCHOR:
        reasons.append(f"RESPALDO_ANCLA_BAJA({anchor}<{MIN_ANCHOR})")
    if context_pp < 0:
        reasons.append(f"RESPALDO_CONTEXTO_EN_CONTRA({context_pp:+g}pp)")
    ref = row.get("referencia_externa") or {}
    p_ref = _num(ref.get("p_justa"))
    if anchor is not None and p_ref is not None and p_ref < anchor - MAX_PINNACLE_GAP:
        reasons.append(f"RESPALDO_CONTRA_PINNACLE(justa={p_ref:.3f}<ancla={anchor:.3f}-{MAX_PINNACLE_GAP})")
    p_motor = _num(row.get("p_motor"))
    if anchor is not None and p_motor is not None and not row.get("aviso_motor") and p_motor < anchor - MAX_MOTOR_GAP:
        reasons.append(f"RESPALDO_CONTRA_MOTOR(motor={p_motor:.3f}<ancla={anchor:.3f}-{MAX_MOTOR_GAP})")
    return reasons


def board(rows: Iterable[dict[str, Any]], limit: int = BOARD_SIZE) -> list[dict[str, Any]]:
    """Selecciones que cumplen las reglas, para el encargo. Orden: primero las que Pinnacle respalda
    (su justa >= ancla), luego las que el motor fiable ve por encima del ancla, y por ancla."""
    out = []
    for r in rows or []:
        if rejection_reasons(r):
            continue
        anchor = float(r["ancla"]["p"])
        p_ref = _num((r.get("referencia_externa") or {}).get("p_justa"))
        p_motor = None if r.get("aviso_motor") else _num(r.get("p_motor"))
        out.append({
            "selection_id": r["selection_id"], "mercado": r.get("mercado"), "seleccion": r.get("seleccion"),
            "familia": r.get("familia"), "cuota": r.get("cuota"), "ancla": round(anchor, 4),
            "fuente_ancla": (r.get("ancla") or {}).get("fuente"), "p_motor": p_motor,
            "motor_vs_ancla_pp": round((p_motor - anchor) * 100, 1) if p_motor is not None else None,
            "pinnacle_justa": p_ref,
            "pinnacle_vs_ancla_pp": round((p_ref - anchor) * 100, 1) if p_ref is not None else None,
            "muestra_n": r.get("muestra_n"),
        })
    out.sort(key=lambda b: (
        not (b["pinnacle_vs_ancla_pp"] is not None and b["pinnacle_vs_ancla_pp"] >= 0),
        -(b["motor_vs_ancla_pp"] if b["motor_vs_ancla_pp"] is not None else -99.0),
        -b["ancla"]))
    return out[:limit]


def board_lines(items: list[dict[str, Any]]) -> list[str]:
    """Tabla del encargo de cierre."""
    lo, hi = ODD_BAND
    lines = ["", "### Candidatos a pick de respaldo (franja probable, sin stake)", "",
             f"Selecciones liquidables, sin props, con cuota {lo:.2f}–{hi:.2f} y ancla >= {MIN_ANCHOR:.0%} que ni "
             "Pinnacle ni el motor contradicen. Es solo un punto de partida: el respaldo puede ser cualquier "
             "selección del catálogo que cumpla las reglas.", ""]
    if not items:
        lines.append("- Ninguna selección de este partido cumple las reglas: el respaldo puede quedar vacío.")
        return lines
    for b in items:
        motor = (f"motor {b['p_motor']:.0%} ({b['motor_vs_ancla_pp']:+.1f} pp)" if b["p_motor"] is not None
                 else "motor sin p fiable")
        pin = (f"Pinnacle {b['pinnacle_justa']:.0%} ({b['pinnacle_vs_ancla_pp']:+.1f} pp)"
               if b["pinnacle_justa"] is not None else "sin Pinnacle")
        lines.append(f"- `{b['selection_id']}` {b['mercado']} → {b['seleccion']} @ {b['cuota']} · ancla "
                     f"{b['ancla']:.0%} ({b['fuente_ancla']}) · {motor} · {pin} · n={b.get('muestra_n')}")
    return lines


INSTRUCTION = (
    "**Pick de respaldo (obligatorio en cada partido, también con NO_BET; decisión del usuario, 2026-12-08).** "
    "Además de la decisión, señala la selección **más sólida del partido** según todo lo que has leído: la "
    "lectura de entrenador, la ficha, el research, el motor y Pinnacle deben apuntar al mismo lado. No busca "
    "precio sino acierto: cuota entre {lo:.2f} y {hi:.2f}, ancla del motor >= {anchor:.0%}, un mercado que se "
    "liquide solo (goles, resultado, doble oportunidad, córners, tarjetas, mitades; **nunca props**) y que "
    "Pinnacle o el motor no contradigan. Escríbelo en el bloque como "
    '`"pick_respaldo": {{"selection_id": "<de catalogo_cierre.json>", "reason": "...", "context_factors": [...]}}` '
    "(los `context_factors` son opcionales, con el mismo formato que arriba, y su suma no puede ser negativa: "
    "si el contexto va en contra, no es tu respaldo). En `reason` di por qué es lo más probable con hechos "
    "concretos (filas de la ficha, research) y qué lo rompería. Puede ser el mismo candidato. **Es la apuesta "
    "que el usuario juega** (decisión del usuario, 2026-12-10): 1 unidad fija, sin stake del motor y con freno de "
    "pérdidas; elígelo para acertar, no por cubrir el expediente. El ledger mide si acierta más de lo que exige la "
    "cuota. Si de verdad ninguna "
    "selección cumple, pon `\"pick_respaldo\": null` y explica por qué en el documento."
).format(lo=ODD_BAND[0], hi=ODD_BAND[1], anchor=MIN_ANCHOR)
