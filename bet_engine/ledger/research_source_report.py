"""¿Qué fuente de research aporta más? (petición del usuario, 2026-12-18; para la auditoría mensual).

El usuario alterna Gemini Deep Research, Perplexity y DeepSeek en la investigación cualitativa de cada
prefinalista. La fuente real queda en `research_reports.source` (cabecera `fuente_real:` del informe, ver
`bet_engine/analytics/research_text.py`; `no_declarada` si el informe no la dice). Este informe solo lee:

- **Calidad del informe** (solo `ACCEPTED`, sin duplicados por partido + hash): informes, partidos, citas medias,
  % con registro de fuentes, % con identidad EXACT_ID y % con hora verificada.
- **Resultado en los partidos que investigó cada fuente**: el pick de respaldo (`llm_pivots.kind = RESPALDO`, el
  último por partido) liquidado, su acierto frente a lo que exige la cuota y su ROI plano; y cuánto contexto
  propio aportó el cierre (`context_pp` medio en valor absoluto de AJUSTE_LLM y PICK_LLM).
- **Solapes**: partidos con informes aceptados de dos o más fuentes (la única comparación directa posible).

Un partido con varias fuentes cuenta para todas y se marca `compartido`. Con menos de `MIN_N` respaldos
liquidados por fuente no se declara ganador: el informe da n, no veredicto. Si dos fuentes no se separan, la
más barata basta.
"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any

from bet_engine.ledger import llm_pivots, pick_validity, store

MIN_N = 30
UNDECLARED = "no_declarada"


def _rows(db_path: Path | str, sql: str) -> list[dict[str, Any]]:
    with closing(store._connect(db_path)) as conn:
        try:
            return [dict(r) for r in conn.execute(sql)]
        except Exception:  # noqa: BLE001 - tabla o columna aún inexistente: informe vacío
            return []


def _pct(part: int, total: int) -> float | None:
    return round(part / total, 4) if total else None


def _current_backups(db_path: Path | str) -> dict[int, dict[str, Any]]:
    """El respaldo vigente de cada partido, sin tardíos, descartados ni retirados por la casa."""
    rows = pick_validity.countable(llm_pivots.pivots(db_path, "kind = 'RESPALDO'"))
    current = pick_validity.current_backups(rows, llm_pivots.discarded_backups(db_path))
    return {fid: r for fid, r in current.items() if r.get("settlement_status") != llm_pivots.STATUS_WITHDRAWN}


def research_sources_report(db_path: Path | str) -> dict[str, Any]:
    store.init_db(db_path)
    llm_pivots.ensure_table(db_path)
    reports = _rows(db_path, """
        SELECT fixture_id, COALESCE(NULLIF(source, ''), 'no_declarada') AS source, sha256, citation_count,
               has_source_registry, identity_binding, timestamp_status
        FROM research_reports WHERE audit_status = 'ACCEPTED'""")
    seen: set[tuple] = set()
    unique = []
    for r in reports:
        key = (r["fixture_id"], r["source"], r["sha256"] or id(r))
        if key not in seen:
            seen.add(key)
            unique.append(r)

    sources_by_fixture: dict[int, set[str]] = {}
    for r in unique:
        sources_by_fixture.setdefault(r["fixture_id"], set()).add(r["source"])

    backup = _current_backups(db_path)
    context: dict[int, list[float]] = {}
    for row in _rows(db_path, "SELECT fixture_id, context_pp FROM llm_pivots "
                              "WHERE kind IN ('AJUSTE_LLM', 'PICK_LLM') AND context_pp IS NOT NULL"):
        context.setdefault(row["fixture_id"], []).append(abs(float(row["context_pp"])))

    out: dict[str, Any] = {}
    for source in sorted({r["source"] for r in unique}):
        mine = [r for r in unique if r["source"] == source]
        fixtures = sorted({r["fixture_id"] for r in mine})
        n = len(mine)
        settled = [backup[f] for f in fixtures
                   if f in backup and backup[f].get("result") in (0, 1) and (backup[f].get("odd_at_pivot") or 0) > 1.0]
        wins = sum(int(b["result"]) for b in settled)
        profit = sum((float(b["odd_at_pivot"]) - 1.0) if b["result"] == 1 else -1.0 for b in settled)
        ctx = [v for f in fixtures for v in context.get(f, [])]
        out[source] = {
            "informes": n,
            "partidos": len(fixtures),
            "partidos_compartidos": sum(1 for f in fixtures if len(sources_by_fixture[f]) > 1),
            "citas_medias": round(sum(r["citation_count"] or 0 for r in mine) / n, 1),
            "con_registro_de_fuentes": _pct(sum(1 for r in mine if r["has_source_registry"]), n),
            "identidad_exacta": _pct(sum(1 for r in mine if r["identity_binding"] == "EXACT_ID"), n),
            "hora_verificada": _pct(sum(1 for r in mine if r["timestamp_status"] == "VERIFIED_PREMATCH"), n),
            "respaldo_liquidados": len(settled),
            "respaldo_acierto": _pct(wins, len(settled)),
            "respaldo_exigido": (round(sum(1.0 / float(b["odd_at_pivot"]) for b in settled) / len(settled), 4)
                                 if settled else None),
            "respaldo_roi_plano": round(profit / len(settled), 4) if settled else None,
            "contexto_pp_medio": round(sum(ctx) / len(ctx), 2) if ctx else None,
            "contexto_n": len(ctx),
        }

    overlaps = [{"fixture_id": f, "fuentes": sorted(s)} for f, s in sorted(sources_by_fixture.items()) if len(s) > 1]
    eligible = {k: v for k, v in out.items() if k != UNDECLARED and v["respaldo_liquidados"] >= MIN_N}
    if len(eligible) >= 2:
        best = max(eligible, key=lambda k: (eligible[k]["respaldo_acierto"] or 0) - (eligible[k]["respaldo_exigido"] or 0))
        verdict = f"MEJOR_RESPALDO: {best} (revisa si la diferencia con las demás supera el ruido antes de pagar más por ella)"
    else:
        verdict = (f"SIN_VEREDICTO (hace falta >= {MIN_N} respaldos liquidados en dos fuentes; "
                   "con menos, una diferencia de aciertos es ruido)")
    return {
        "fuentes": out,
        "solapes": overlaps,
        "sin_declarar": out.get(UNDECLARED, {}).get("informes", 0),
        "veredicto": verdict,
    }


def lines(report: dict[str, Any]) -> list[str]:
    def f(v: Any, pct: bool = False) -> str:
        if v is None:
            return "—"
        return f"{v:.0%}" if pct else str(v)

    out = ["Research por fuente (solo informes aceptados)", ""]
    head = ("fuente", "informes", "partidos", "citas", "registro", "id exacto", "hora ok",
            "respaldo liq.", "acierto", "exigido", "ROI", "ctx pp")
    rows = [head]
    for name, v in report["fuentes"].items():
        rows.append((name, v["informes"], v["partidos"], v["citas_medias"], f(v["con_registro_de_fuentes"], True),
                     f(v["identidad_exacta"], True), f(v["hora_verificada"], True), v["respaldo_liquidados"],
                     f(v["respaldo_acierto"], True), f(v["respaldo_exigido"], True),
                     f(v["respaldo_roi_plano"], True), f(v["contexto_pp_medio"])))
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(head))]
    for r in rows:
        out.append("  ".join(str(c).ljust(w) for c, w in zip(r, widths)))
    out += ["", f"Sin declarar: {report['sin_declarar']} informes (cierra la laguna eligiendo la fuente al pegar).",
            f"Partidos con 2+ fuentes: {len(report['solapes'])}", report["veredicto"]]
    return out


NEED_ORDER = ("OBLIGATORIA", "OPCIONAL", "NO_NECESARIA", "sin_etiqueta")


def research_need_by_source(db_path: Path | str) -> dict[str, Any]:
    """Cruza la etiqueta de necesidad de research (`shortlist_candidates.research_need`, origen LLM) con la
    fuente real del informe aceptado (`research_reports.source`) y con el resultado del pick de respaldo.

    Sirve para medir con el tiempo si OBLIGATORIA rinde más que OPCIONAL y qué fuente aporta más en cada
    etiqueta. Un partido con varios candidatos cuenta con la etiqueta más exigente; uno sin informe aceptado
    cuenta como `sin_informe`. Con menos de `MIN_N` respaldos liquidados por celda no hay veredicto.
    """
    store.init_db(db_path)
    llm_pivots.ensure_table(db_path)
    prio = {n: i for i, n in enumerate(NEED_ORDER)}
    need_by_fixture: dict[int, str] = {}
    reason_by_fixture: dict[int, str | None] = {}
    for r in _rows(db_path, "SELECT fixture_id, research_need, research_reason FROM shortlist_candidates "
                            "WHERE origin = 'LLM' ORDER BY id"):
        need = r["research_need"] or "sin_etiqueta"
        cur = need_by_fixture.get(r["fixture_id"])
        if cur is None or prio.get(need, 9) <= prio.get(cur, 9):
            need_by_fixture[r["fixture_id"]] = need
            reason_by_fixture[r["fixture_id"]] = r["research_reason"]
    sources: dict[int, set[str]] = {}
    for r in _rows(db_path, "SELECT fixture_id, COALESCE(NULLIF(source, ''), 'no_declarada') AS source "
                            "FROM research_reports WHERE audit_status = 'ACCEPTED'"):
        sources.setdefault(r["fixture_id"], set()).add(r["source"])
    backup = _current_backups(db_path)

    cells: dict[tuple[str, str], list[int]] = {}
    for fid, need in need_by_fixture.items():
        for src in sorted(sources.get(fid) or {"sin_informe"}):
            cells.setdefault((need, src), []).append(fid)
    out = []
    for (need, src), fids in sorted(cells.items(), key=lambda kv: (prio.get(kv[0][0], 9), kv[0][1])):
        settled = [backup[f] for f in fids if f in backup and backup[f].get("result") in (0, 1)
                   and (backup[f].get("odd_at_pivot") or 0) > 1.0]
        wins = sum(int(b["result"]) for b in settled)
        out.append({
            "etiqueta": need, "fuente_real": src, "partidos": len(fids),
            "con_motivo": sum(1 for f in fids if reason_by_fixture.get(f)),
            "respaldo_liquidados": len(settled),
            "respaldo_acierto": _pct(wins, len(settled)),
            "respaldo_exigido": (round(sum(1.0 / float(b["odd_at_pivot"]) for b in settled) / len(settled), 4)
                                 if settled else None),
        })
    enough = [c for c in out if c["respaldo_liquidados"] >= MIN_N]
    verdict = ("HAY_DATOS_PARA_COMPARAR" if len({c["etiqueta"] for c in enough}) >= 2
               else f"SIN_VEREDICTO (hace falta >= {MIN_N} respaldos liquidados en dos etiquetas)")
    return {"celdas": out, "sin_etiqueta": sum(1 for n in need_by_fixture.values() if n == "sin_etiqueta"),
            "veredicto": verdict}
