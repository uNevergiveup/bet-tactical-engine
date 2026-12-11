"""Reglas para no llenar el cierre de picks en papel (decisión del usuario, 2026-12-11).

Revisión del ledger del 4 al 11 de diciembre (34 partidos, 154 picks liquidados; cifras con los AJUSTE_LLM):
- solo el pick de respaldo gana (15/19 frente al 70 % que exige su cuota media);
- los «Menos de» de goles fuera del respaldo acertaron 4/23 (exigían ~51 %, −14,6 u);
- fuera del respaldo, las cuotas >= 2,30 acertaron 8/51 (−26 u); por debajo, 40/75;
- props de jugador que no son goleador: 1/19 (−17 u); goleador 5/11 (+1,3 u);
- varios picks del mismo partido solían ser la misma tesis (Austria Lustenau–Hartberg: cuatro picks de
  córners que dependían de que Lustenau dominara), así que no daban cobertura, solo la multiplicaban.

Reglas que valida `check-cierre-decision --cierre-json` (rechazo con INVALIDO_FORMATO):
1. Pivote en papel y pick secundario: nada de «Menos de» en goles (`PAPEL_UNDER_GOLES`).
2. Pivote en papel y pick secundario: cuota <= `MAX_PAPER_ODD` (`PAPEL_CUOTA_ALTA`). Los pivotes del
   carril de valor frente a Pinnacle (`reason` que empieza por `VALOR_PINNACLE`) quedan fuera: miden precio.
3. Pick secundario de jugador: solo goleador (`SECUNDARIO_PROP_NO_GOLEADOR`).
4. Un pick por guion entre respaldo, pivotes y secundario (`PAPEL_MISMO_GUION`): goles, resultado,
   córners, tarjetas... Se queda el respaldo y se quita el resto del mismo guion.
El respaldo sigue con sus reglas (`backup_pick.py`); un «Menos de» de goles ahí solo da aviso.

Semáforo: `family_track_record` lee el ledger y `light` marca cada familia con su historial en
respaldo, pivotes y secundario (el AJUSTE_LLM no es un pick y no cuenta).
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any, Iterable

MAX_PAPER_ODD = 2.30
SECONDARY_PROP_FAMILIES = frozenset({"PLAYER_SCORER", "PLAYER_SCORER_H1", "PLAYER_EITHER_SCORES"})
PINNACLE_REASON_PREFIX = "VALOR_PINNACLE"
# Semáforo: sin esta muestra la familia queda en amarillo.
LIGHT_MIN_N = 5
# Rojo si acierta esta distancia (en tanto por uno) por debajo de lo que exigen sus cuotas.
LIGHT_RED_GAP = 0.05
PICK_KINDS = ("PIVOT", "PICK_SECUNDARIO", "RESPALDO")

_RESULT_PREFIXES = ("1X2", "DNB", "DOUBLE_CHANCE", "EUROPEAN_HANDICAP", "HANDICAP_1_2", "HT_FT", "HT_OR_FT",
                    "HT_LEAD_NOT_WIN", "WIN_", "WINNING_MARGIN", "TEAM_WIN_A_HALF", "COMEBACK_WIN", "ANY_COMEBACK",
                    "LEADS_AT_ANY_TIME", "FIRST_TO_SCORE", "RESULT_", "MATCH_FLOW", "EXACT_SCORE",
                    "MULTI_EXACT_SCORE", "H1_RESULT")
_GOAL_PREFIXES = ("GOALS", "GOAL_IN_HALF", "BTTS", "HALF_MOST_GOALS", "WINDOW_MOST_GOALS", "MULTIGOAL",
                  "EXACT_TOTAL_GOALS", "ASIAN_TOTAL", "TEAM_TO_SCORE", "CLEAN_SHEET")
_STAT_THEMES = (("CORNERS", "CÓRNERS"), ("CARDS", "TARJETAS"), ("RED_CARD", "TARJETAS"), ("SHOTS", "REMATES"),
                ("ON_TARGET", "REMATES"), ("SAVES", "REMATES"), ("FOULS", "FALTAS"), ("OFFSIDES", "FUERAS_DE_JUEGO"))


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def script_themes(entry: dict[str, Any]) -> frozenset[str]:
    """Guion del que depende una selección. Los combinados (resultado y goles) tocan los dos; cada
    prop de jugador es su propio guion."""
    fam = str(entry.get("market_family") or "").upper()
    if fam.startswith("PLAYER"):
        return frozenset({f"JUGADOR:{entry.get('selection_id')}"})
    for prefix, theme in _STAT_THEMES:
        if fam.startswith(prefix):
            return frozenset({theme})
    themes = set()
    if fam.startswith(_RESULT_PREFIXES) or "_AND_ANY_WIN" in fam:
        themes.add("RESULTADO")
    if fam.startswith(_GOAL_PREFIXES) or any(tag in fam for tag in ("_AND_BTTS", "_AND_TOTAL", "_AND_GOALS",
                                                                   "_AND_MULTIGOAL")):
        themes.add("GOLES")
    return frozenset(themes or {fam or "OTRO"})


def is_goals_under(entry: dict[str, Any]) -> bool:
    fam = str(entry.get("market_family") or "").upper()
    if not (fam.startswith("GOALS") or fam == "ASIAN_TOTAL"):
        return False
    return str(entry.get("selection_literal") or "").strip().lower().startswith("menos")


def is_pinnacle_value(pick: dict[str, Any]) -> bool:
    return str(pick.get("reason") or "").strip().upper().startswith(PINNACLE_REASON_PREFIX)


def rejection_reasons(kind: str, pick: dict[str, Any]) -> list[str]:
    """Motivos por los que un pivote o pick secundario ya resuelto contra el catálogo no se acepta."""
    if kind not in ("PIVOT", "PICK_SECUNDARIO") or (kind == "PIVOT" and is_pinnacle_value(pick)):
        return []
    sid = pick.get("selection_id")
    reasons = []
    if is_goals_under(pick):
        reasons.append(f"PAPEL_UNDER_GOLES({sid}: {pick.get('selection_literal')})")
    odd = _num(pick.get("odd_at_pivot"))
    if odd is not None and odd > MAX_PAPER_ODD:
        reasons.append(f"PAPEL_CUOTA_ALTA({sid}: {odd}>{MAX_PAPER_ODD:.2f})")
    fam = str(pick.get("market_family") or "").upper()
    if kind == "PICK_SECUNDARIO" and fam.startswith("PLAYER") and fam not in SECONDARY_PROP_FAMILIES:
        reasons.append(f"SECUNDARIO_PROP_NO_GOLEADOR({sid}: {fam})")
    return reasons


def script_conflicts(picks: Iterable[tuple[str, dict[str, Any]]]) -> list[str]:
    """`picks` = (kind, pick resuelto) en orden de prioridad (respaldo primero). Devuelve un motivo por
    cada pick que repite el guion de otro anterior. Los pivotes VALOR_PINNACLE no cuentan."""
    taken: dict[str, str] = {}
    reasons = []
    for kind, pick in picks:
        if kind == "PIVOT" and is_pinnacle_value(pick):
            continue
        themes = script_themes(pick)
        clash = sorted(t for t in themes if t in taken)
        if clash:
            reasons.append(f"PAPEL_MISMO_GUION({kind} {pick.get('selection_id')} repite {clash[0]} de "
                           f"{taken[clash[0]]}: deja uno por guion)")
            continue
        for t in themes:
            taken[t] = f"{kind} {pick.get('selection_id')}"
    return reasons


def family_track_record(db_path: Path | str) -> dict[str, dict[str, Any]]:
    """Historial liquidado por familia en respaldo, pivotes y secundario (un respaldo por partido, el
    último). Clave extra `GOALS_UNDER` para los «Menos de» de goles."""
    from bet_engine.ledger import store

    path = Path(db_path)
    if not path.is_file():
        return {}
    marks = ", ".join("?" for _ in PICK_KINDS)
    with closing(store._connect(path)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='llm_pivots'").fetchone() is None:
            return {}
        rows = conn.execute(
            f"SELECT market_family, selection_literal, odd_at_pivot, result, profit_units FROM llm_pivots p "
            f"WHERE kind IN ({marks}) AND result IN (0, 1) AND (kind != 'RESPALDO' OR id = (SELECT max(id) "
            f"FROM llm_pivots q WHERE q.kind = 'RESPALDO' AND q.fixture_id = p.fixture_id))", PICK_KINDS).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        entry = {"market_family": r["market_family"], "selection_literal": r["selection_literal"]}
        keys = [str(r["market_family"] or "OTRO")] + (["GOALS_UNDER"] if is_goals_under(entry) else [])
        for key in keys:
            rec = out.setdefault(key, {"n": 0, "won": 0, "required": 0.0, "profit": 0.0})
            rec["n"] += 1
            rec["won"] += int(r["result"])
            rec["required"] += 1.0 / float(r["odd_at_pivot"])
            rec["profit"] += float(r["profit_units"] or 0.0)
    for rec in out.values():
        rec["hit"] = rec["won"] / rec["n"]
        rec["required"] = rec["required"] / rec["n"]
        rec["profit"] = round(rec["profit"], 2)
    return out


def light(rec: dict[str, Any] | None) -> str:
    """🟢 gana dinero con muestra; 🔴 acierta claramente menos de lo que exige la cuota; 🟡 el resto."""
    if not rec or rec["n"] < LIGHT_MIN_N:
        return "🟡"
    if rec["profit"] > 0 and rec["hit"] >= rec["required"]:
        return "🟢"
    if rec["hit"] < rec["required"] - LIGHT_RED_GAP:
        return "🔴"
    return "🟡"


_COLORS = {"🟢": "verde", "🟡": "amarillo", "🔴": "rojo"}


def light_info(entry: dict[str, Any], record: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Semáforo de un pick para la consola: color, familia del historial y sus números."""
    key = "GOALS_UNDER" if is_goals_under(entry) else str(entry.get("market_family") or "OTRO")
    rec = record.get(key)
    out = {"color": _COLORS[light(rec)], "familia_historial": key, "etiqueta": light_label(entry, record)}
    if rec:
        out.update({"n": rec["n"], "aciertos": rec["won"], "acierto": round(rec["hit"], 4),
                    "exige": round(rec["required"], 4), "beneficio_u": rec["profit"]})
    return out


def light_label(entry: dict[str, Any], record: dict[str, dict[str, Any]]) -> str:
    """Etiqueta corta para un pick: «🟢 CORNERS_MOST 8/8, +5.9 u»."""
    key = "GOALS_UNDER" if is_goals_under(entry) else str(entry.get("market_family") or "OTRO")
    rec = record.get(key)
    if not rec:
        return f"🟡 {key} sin historial"
    return f"{light(rec)} {key} {rec['won']}/{rec['n']}, exige {rec['required']:.0%}, {rec['profit']:+.1f} u"


def instruction_lines(record: dict[str, dict[str, Any]]) -> list[str]:
    """Bloque del encargo de cierre: reglas y semáforo por familia."""
    lines = ["", "### Menos picks y semáforo por familia (decisión del usuario, 2026-12-11)", "",
             "El usuario juega **solo el pick de respaldo**; pivotes y secundario son papel. Para que no tenga que "
             "elegir al azar entre muchos picks, `check-cierre-decision` rechaza:",
             "- en `paper_pivots` y `pick_secundario`, cualquier «Menos de» de goles y cuotas "
             f"por encima de {MAX_PAPER_ODD:.2f}; los pivotes `VALOR_PINNACLE` quedan fuera;",
             "- en `pick_secundario`, props de jugador que no sean goleador (faltas, entradas, tarjetas, asistencias);",
             "- **más de un pick por guion** entre respaldo, pivotes y secundario (goles, resultado, córners, "
             "tarjetas...): si tu respaldo es de córners, no pongas otro pivote de córners. Elige el mejor de cada guion.",
             "Pocos picks y de guiones distintos. Si no tienes uno bueno, no lo pongas.", ""]
    shown = sorted(((k, v) for k, v in record.items() if v["n"] >= 3), key=lambda kv: (-kv[1]["n"], kv[0]))
    if not shown:
        lines.append("- Sin historial suficiente por familia todavía.")
        return lines
    lines.append("Historial de respaldo, pivotes y secundario por familia (🟢 gana, 🔴 acierta menos de lo que exige "
                 f"la cuota, 🟡 neutro o menos de {LIGHT_MIN_N} casos):")
    for key, rec in shown[:16]:
        lines.append(f"- {light(rec)} {key}: {rec['won']}/{rec['n']} ({rec['hit']:.0%}, exige {rec['required']:.0%}), "
                     f"{rec['profit']:+.1f} u")
    return lines
