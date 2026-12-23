"""Revisión del lote por un analista (decisión del usuario, 2026-12-19; aditivo, sin tocar picks ni stakes).

Cuando todos los cierres de un lote (`packet_id`) están hechos, el usuario puede pasar a un analista (Claude Code
con Opus/Sonnet/Haiku, Gemini, DeepSeek...) un único prompt con el top de cada partido. El analista devuelve su
propio orden de estabilidad, con un bloque JSON final. Aquí se genera el prompt, se valida e importa esa respuesta
(tabla `batch_rankings`) y se compara con el ranking de fórmula (`pick_ranking`) cuando el lote se liquida:
¿es más fiable el primero del motor o el del LLM? Nada de esto cambia el ranking, los picks ni los stakes.
"""
from __future__ import annotations

import json
import re
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bet_engine.analytics import analyst_mark
from bet_engine.ledger import epoch, picks_view, store

MIN_LOTES = 30
STABILITY = ("ALTA", "MEDIA", "BAJA")
_JSON_FENCE = re.compile(r"```json\s*(.*?)\s*```", re.I | re.S)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS batch_rankings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    packet_id TEXT NOT NULL,
    analyst TEXT NOT NULL,
    analyst_origin TEXT,
    model TEXT,
    imported_at_utc TEXT NOT NULL,
    source_path TEXT,
    position INTEGER NOT NULL,
    fixture_id INTEGER NOT NULL,
    selection_id TEXT,
    stability TEXT,
    breaks_if TEXT,
    engine_position INTEGER,
    engine_score REAL,
    engine_selection_id TEXT,
    UNIQUE (packet_id, analyst, fixture_id)
);
CREATE INDEX IF NOT EXISTS idx_batch_rankings_packet ON batch_rankings(packet_id);
"""


def ensure_table(db_path: Path | str) -> None:
    with closing(store._connect(db_path)) as conn:
        conn.executescript(_SCHEMA)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def batch_matches(db_path: Path | str, packet_id: str) -> list[dict[str, Any]]:
    """Partidos del lote con su top y el orden del motor (el de `rank_matches`, solo los rankeables)."""
    doc = picks_view.list_picks(Path(db_path), packet_id=packet_id)
    batch = next((b for b in doc["lotes"] if b["packet_id"] == packet_id), None)
    by_fixture = {m["fixture_id"]: m for m in doc["matches"] if m.get("packet_id") == packet_id}
    rows = []
    ranked = {r["fixture_id"]: r for r in (batch or {}).get("ranking", [])}
    for fid, m in sorted(by_fixture.items(), key=lambda kv: (ranked.get(kv[0], {}).get("posicion", 99), kv[0])):
        top = m.get("top_pick")
        if not top:
            continue
        rows.append({"fixture_id": fid, "partido": m.get("match"), "kickoff_madrid": m.get("kickoff_madrid"),
                     "competition": m.get("competition"), "decision_final": m.get("decision_final"),
                     "top": top, "pick_jugable": m.get("pick_jugable"),
                     "posicion_motor": ranked.get(fid, {}).get("posicion")})
    return rows


def build_prompt(db_path: Path | str, packet_id: str, *, model_hint: str | None = None) -> str:
    rows = batch_matches(db_path, packet_id)
    if not rows:
        raise ValueError(f"El lote {packet_id} no tiene partidos con pick rankeable")
    decisions = _decision_paths(db_path, [r["fixture_id"] for r in rows])
    lines = [
        f"# Revisión del lote {packet_id}", "",
        "Eres analista de entrenador. Los cierres de este lote ya están hechos. Tu tarea NO es investigar de nuevo ni "
        "calcular probabilidades: es **ordenar los partidos por estabilidad del pick**, de más a menos fiable, con "
        "criterio futbolístico.", "",
        "Reglas:",
        "- Lee el resumen de cada partido y, si hace falta para dudar, su `resultado_cierre_llm.md` (ruta indicada). "
        "No abras `cierre.json` ni `boleta_ejecucion.json`.",
        "- Pregunta por pick: ¿qué XI y qué guion se dan por hechos, qué rotación o cambio al 60' lo rompe, el rival "
        "obliga a algo raro, el mercado liquida fácil?",
        "- La puntuación del motor es una referencia, no una orden: puedes contradecirla si el contexto lo justifica, "
        "y debes decir por qué. No la copies por inercia.",
        "- `estabilidad`: ALTA (el pick sobrevive a casi cualquier guion plausible), MEDIA, BAJA (depende de un "
        "XI o un guion concreto).",
        "- No inventes datos: si no está en el paquete, no cuenta.", "",
        "## Partidos del lote (orden actual del motor)", "",
        "| Pos. motor | fixture_id | Partido | Pick | Cuota | Puntuación | Nivel | Decisión del cierre |",
        "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        t = r["top"]
        cells = [r["posicion_motor"], r["fixture_id"], r["partido"], f"{t.get('mercado')} → {t.get('seleccion')}",
                 t.get("cuota"), t.get("puntuacion"), t.get("nivel"), r.get("decision_final")]
        lines.append("| " + " | ".join(str(c).replace("|", "/") for c in cells) + " |")
    lines += ["", "## Detalle por partido", ""]
    for r in rows:
        t = r["top"]
        lines += [f"### {r['partido']} (fixture {r['fixture_id']}) · {r.get('competition') or ''}",
                  f"- Pick: **{t.get('seleccion')}** ({t.get('mercado')}) @ {t.get('cuota')} · selection_id `{t.get('selection_id')}`",
                  f"- Cómo lo puntúa el motor: {t.get('resumen')}"]
        pj = r.get("pick_jugable")
        if pj and pj.get("selection_id") != t.get("selection_id"):
            lines.append(f"- Pick jugable distinto del top: {pj.get('seleccion')} @ {pj.get('cuota')} (`{pj.get('selection_id')}`)")
        if decisions.get(r["fixture_id"]):
            lines.append(f"- Cierre completo: `{decisions[r['fixture_id']]}`")
        lines.append("")
    lines += [
        "## Salida", "",
        "Escribe una evaluación breve por partido (qué XI y guion das por hechos, y qué lo rompe) y un orden final. "
        "Cierra con un bloque ```json``` — el ÚLTIMO del archivo — con exactamente estas claves:", "",
        "```json",
        json.dumps({"analista": model_hint or "claude_code_sonnet | claude_code_opus | claude_code_haiku | gemini_carbon | deepseek_api",
                    "packet_id": packet_id,
                    "orden": [{"fixture_id": rows[0]["fixture_id"], "selection_id": rows[0]["top"].get("selection_id"),
                               "estabilidad": "ALTA|MEDIA|BAJA", "rompe_si": "una frase"}]},
                   ensure_ascii=False, indent=2),
        "```", "",
        f"`orden` lista TODOS los partidos de la tabla ({len(rows)}), del más estable al menos, cada uno una vez, "
        "con su `fixture_id` y el `selection_id` de su pick de la tabla. Firma `analista` con tu nombre exacto "
        "(si eres Claude Code, `claude_code_opus`, `claude_code_sonnet` o `claude_code_haiku` según tu modelo)."]
    return "\n".join(lines) + "\n"


def _decision_paths(db_path: Path | str, fixture_ids: list[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    with closing(store._connect(db_path)) as conn:
        try:
            for r in conn.execute("SELECT fixture_id, response_path FROM llm_decisions ORDER BY id"):
                if r["fixture_id"] in fixture_ids and r["response_path"]:
                    out[r["fixture_id"]] = r["response_path"]
        except Exception:  # noqa: BLE001
            pass
    return out


def parse_response(text: str, rows: list[dict[str, Any]], packet_id: str) -> dict[str, Any]:
    """Bloque JSON final validado contra el lote. Lanza ValueError con el motivo."""
    blocks = _JSON_FENCE.findall(text or "")
    if not blocks:
        raise ValueError("SIN_BLOQUE_JSON: falta el bloque ```json``` final")
    try:
        block = json.loads(blocks[-1])
    except ValueError as exc:
        raise ValueError(f"JSON_INVALIDO: {exc}") from exc
    if not isinstance(block, dict) or not isinstance(block.get("orden"), list):
        raise ValueError("FORMATO: el bloque debe ser un objeto con la lista `orden`")
    if block.get("packet_id") not in (None, packet_id):
        raise ValueError(f"LOTE_DISTINTO: el bloque dice {block.get('packet_id')}, el lote es {packet_id}")
    expected = {r["fixture_id"]: r["top"].get("selection_id") for r in rows}
    seen: set[int] = set()
    for i, item in enumerate(block["orden"], start=1):
        try:
            fid = int(item.get("fixture_id"))
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError(f"FIXTURE_INVALIDO en la posición {i}") from exc
        if fid not in expected:
            raise ValueError(f"FIXTURE_AJENO: {fid} no es del lote")
        if fid in seen:
            raise ValueError(f"FIXTURE_REPETIDO: {fid}")
        seen.add(fid)
        if item.get("selection_id") and item["selection_id"] != expected[fid]:
            raise ValueError(f"SELECCION_DISTINTA: fixture {fid} usa {item['selection_id']}, el pick de la tabla es {expected[fid]}")
        if str(item.get("estabilidad") or "").upper() not in STABILITY:
            raise ValueError(f"ESTABILIDAD: fixture {fid} debe ser ALTA, MEDIA o BAJA")
    missing = set(expected) - seen
    if missing:
        raise ValueError(f"FALTAN_PARTIDOS: {sorted(missing)}")
    return block


def import_response(db_path: Path | str, packet_id: str, response_path: Path | str, *, analyst: str | None = None,
                    model: str | None = None) -> dict[str, Any]:
    """Valida y guarda el orden del analista. Reimportar el mismo analista sobre el mismo lote lo sustituye."""
    path = Path(response_path)
    text = path.read_text(encoding="utf-8")
    rows = batch_matches(db_path, packet_id)
    block = parse_response(text, rows, packet_id)
    who, origin = analyst_mark.resolve(analyst, block.get("analista"), use_environment=False)
    if who == analyst_mark.UNDECLARED:
        raise ValueError("SIN_ANALISTA: indica --analista o firma `analista` en el bloque JSON")
    ensure_table(db_path)
    engine = {r["fixture_id"]: r for r in rows}
    now = _now()
    with closing(store._connect(db_path)) as conn:
        conn.execute("DELETE FROM batch_rankings WHERE packet_id = ? AND analyst = ?", (packet_id, who))
        for pos, item in enumerate(block["orden"], start=1):
            fid = int(item["fixture_id"])
            e = engine[fid]
            conn.execute(
                "INSERT INTO batch_rankings (packet_id, analyst, analyst_origin, model, imported_at_utc, source_path, position,"
                " fixture_id, selection_id, stability, breaks_if, engine_position, engine_score, engine_selection_id)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (packet_id, who, origin, model or block.get("modelo"), now, str(path), pos, fid, e["top"].get("selection_id"),
                 str(item["estabilidad"]).upper(), item.get("rompe_si"), e["posicion_motor"], e["top"].get("puntuacion"),
                 e["top"].get("selection_id")))
        conn.commit()
    llm_first = block["orden"][0]["fixture_id"]
    engine_first = next((r["fixture_id"] for r in rows if r["posicion_motor"] == 1), None)
    return {"packet_id": packet_id, "analista": who, "origen": origin, "partidos": len(block["orden"]),
            "primero_llm": llm_first, "primero_motor": engine_first, "coincide_primero": llm_first == engine_first,
            "orden_identico": [int(i["fixture_id"]) for i in block["orden"]] == [r["fixture_id"] for r in rows]}


def comparison_view(db_path: Path | str, packet_id: str) -> dict[str, Any]:
    """Para la consola: orden del motor y de cada analista, con el aviso de coincidencia."""
    ensure_table(db_path)
    rows = batch_matches(db_path, packet_id)
    engine_order = [r["fixture_id"] for r in rows]
    with closing(store._connect(db_path)) as conn:
        recs = [dict(r) for r in conn.execute(
            "SELECT * FROM batch_rankings WHERE packet_id = ? ORDER BY analyst, position", (packet_id,))]
    analysts: dict[str, list[dict[str, Any]]] = {}
    for r in recs:
        analysts.setdefault(r["analyst"], []).append(r)
    out = []
    for who, items in analysts.items():
        order = [i["fixture_id"] for i in items]
        out.append({"analista": who, "etiqueta": analyst_mark.label(who), "orden": [
            {"posicion": i["position"], "fixture_id": i["fixture_id"], "estabilidad": i["stability"], "rompe_si": i["breaks_if"],
             "posicion_motor": i["engine_position"]} for i in items],
            "coincide_con_motor": order == engine_order, "primero_coincide": bool(order and order[0] == engine_order[0])})
    return {"packet_id": packet_id, "motor": [{"posicion": r["posicion_motor"], "fixture_id": r["fixture_id"],
                                                "partido": r["partido"]} for r in rows],
            "analistas": out,
            "aviso": ("Ranking del LLM = ranking del motor" if out and all(a["coincide_con_motor"] for a in out) else None)}


def report(db_path: Path | str) -> dict[str, Any]:
    """¿Quién acierta más con el primero de cada lote? Solo lotes con el primero liquidado."""
    ensure_table(db_path)
    doc = picks_view.list_picks(Path(db_path))
    outcome: dict[tuple[str, int], bool | None] = {}
    for m in doc["matches"]:
        top = m.get("top_pick")
        if not top:
            continue
        pick = next((p for p in m["picks"] if p.get("selection_id") == top["selection_id"] and p.get("vigente")), None)
        res = pick.get("liquidacion") if pick else None
        outcome[(m.get("packet_id"), m["fixture_id"])] = True if res == "GANADA" else False if res == "PERDIDA" else None
    with closing(store._connect(db_path)) as conn:
        recs = [dict(r) for r in conn.execute("SELECT * FROM batch_rankings ORDER BY packet_id, analyst, position")]
    start = epoch.start()
    by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in recs:
        by_key.setdefault((r["packet_id"], r["analyst"]), []).append(r)
    summary: dict[str, Any] = {}
    for (packet, who), items in by_key.items():
        engine_first = next((i for i in items if i["engine_position"] == 1), None)
        llm_first = items[0]
        res_llm = outcome.get((packet, llm_first["fixture_id"]))
        res_engine = outcome.get((packet, engine_first["fixture_id"])) if engine_first else None
        s = summary.setdefault(who, {"lotes": 0, "liquidados": 0, "llm_acierta": 0, "motor_acierta": 0,
                                     "difieren": 0, "difieren_llm_acierta": 0, "difieren_motor_acierta": 0})
        s["lotes"] += 1
        if res_llm is None or res_engine is None:
            continue
        s["liquidados"] += 1
        s["llm_acierta"] += int(res_llm)
        s["motor_acierta"] += int(res_engine)
        if llm_first["fixture_id"] != engine_first["fixture_id"]:
            s["difieren"] += 1
            s["difieren_llm_acierta"] += int(res_llm)
            s["difieren_motor_acierta"] += int(res_engine)
    for who, s in summary.items():
        s["etiqueta"] = analyst_mark.label(who)
        s["veredicto"] = ("SIN_DATOS_SUFICIENTES" if s["liquidados"] < MIN_LOTES else
                          "LLM_MEJOR" if s["llm_acierta"] > s["motor_acierta"] else
                          "MOTOR_MEJOR" if s["motor_acierta"] > s["llm_acierta"] else "EMPATE")
        s["minimo_lotes"] = MIN_LOTES
    return {"desde_version_actual": str(start) if start else None, "analistas": summary}
