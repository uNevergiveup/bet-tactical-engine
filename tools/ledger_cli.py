"""CLI del ledger SQLite (Capa 1): ingesta automática/masiva de `outputs/`, consultas SQL
de solo lectura e informes estadísticos.

Uso:
  .venv/bin/python tools/ledger_cli.py ingest-all [--db RUTA]
  .venv/bin/python tools/ledger_cli.py ingest-run [--eval-dir RUTA] [--db RUTA]
  .venv/bin/python tools/ledger_cli.py ingest-cierre --cierre-json RUTA/cierre.json [--db RUTA]
  .venv/bin/python tools/ledger_cli.py ingest-settlement --liquidacion-json RUTA/liquidacion.json [--db RUTA]
  .venv/bin/python tools/ledger_cli.py ingest-shortlist --lote-json RUTA/lote.json --shortlist RUTA/prefinalistas.json [--cierre-json RUTA] [--db RUTA]
  .venv/bin/python tools/ledger_cli.py query [--sql "SELECT ..."] [--view v_resultados_completos] [--limit 25] [--format table|json] [--db RUTA]
  .venv/bin/python tools/ledger_cli.py report [--db RUTA] [--min-n 30] [--tier A|B|C] [--since YYYY-MM-DD] [--only-settled]
  .venv/bin/python tools/ledger_cli.py place-bet --fixture-id ID --selection-id SEL --odd 2.10 --stake-pct 1.0 [--amount 10] [--note TEXTO]
  .venv/bin/python tools/ledger_cli.py placed-bets [--fixture-id ID] [--format table|json]
  .venv/bin/python tools/ledger_cli.py lane-status
  .venv/bin/python tools/ledger_cli.py lane-resume --note "qué has revisado" --confirm
  .venv/bin/python tools/ledger_cli.py runs [--limit 20]
  .venv/bin/python tools/ledger_cli.py pivots-report [--format table|json]
  .venv/bin/python tools/ledger_cli.py analysts-report [--casa todas|yosports|bwin] [--format table|json]
  .venv/bin/python tools/ledger_cli.py research-sources-report [--format table|json]
  .venv/bin/python tools/ledger_cli.py set-analyst --file RUTA --analista gemini_carbon|deepseek_api|claude_code
  .venv/bin/python tools/ledger_cli.py analyst-backfill
  .venv/bin/python tools/ledger_cli.py odds-bands [--since YYYY-MM-DD] [--family F] [--min-p-model 0.70] [--split-model] [--odd-field odd_last|odd_open] [--format table|json]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bet_engine.ledger import artifact_store, cache_sync, lifecycle, llm_pivots, metrics, odds_bands, paper_settlement, placed_bets, settlement_timing, store, sync  # noqa: E402
from bet_engine.ledger.match_facts import FactsLookup  # noqa: E402

# Marcadores guardados con huecos: solo se vuelven a pedir los de los últimos días.
RECHECK_WINDOW = timedelta(days=3)

_QUERY_VIEWS = (
    "v_resultados_completos",
    "v_partidos_resumen",
    "v_api_cache_resumen",
    "runs",
    "fixtures",
    "bwin_snapshots",
    "bwin_quotes",
    "lineups",
    "lineup_players",
    "research_reports",
    "llm_decisions",
    "shortlist_candidates",
    "observations",
    "api_cache_index",
    "api_fixture_stats",
    "api_player_stats",
    "placed_bets",
    "llm_pivots",
    "command_runs",
)


def ingest_cierre(cierre_path: Path | str, db_path: Path | str) -> dict[str, int]:
    """Ingiere todas las comparaciones y tablas asociadas de un cierre.json."""
    res = sync.ingest_cierre_file(cierre_path, db_path)
    return {k: res[k] for k in ("inserted", "updated", "skipped_no_selection_id", "skipped_bad_odd")}


def ingest_settlement(liquidacion_path: Path | str, db_path: Path | str) -> dict[str, int]:
    """Ingiere un liquidacion.json (esquema 1.1-hour-batch-settlement) en el ledger."""
    return sync.ingest_settlement_file(liquidacion_path, db_path)


def ingest_lote_observations(lote_path: Path | str, db_path: Path | str) -> dict[str, int]:
    """Registra en `observations` todas las opciones de un `lote.json` (Paso 2,
    docs/PLAN_CORRECCION_FLUJO.md), sin pisar filas ya liquidadas por un cierre."""
    packet = json.loads(Path(lote_path).read_text(encoding="utf-8"))
    return sync.ingest_lote_observations(packet, db_path)


def settle_paper(db_path: Path | str, *, now_utc: str | None = None) -> dict[str, int]:
    """Liquida (solo lectura, sin red) las observaciones pendientes con marcador ya conocido
    localmente (Paso 3, docs/PLAN_CORRECCION_FLUJO.md). Liquida también los pivotes en papel del
    LLM (`llm_pivots`) con el mismo marcador y les añade el CLV."""
    out: dict[str, Any] = dict(paper_settlement.settle_paper_observations(db_path, now_utc=now_utc))
    root = paper_settlement._default_outputs_root()
    piv = llm_pivots.pivots(db_path, "settlement_status IS NULL OR settlement_status = 'NOT_SUPPORTED'")
    fids = {r["fixture_id"] for r in piv}
    observations: dict[int, list[dict]] = {}
    if fids:
        marks = ", ".join("?" for _ in fids)
        for row in store.fetch_rows(db_path, f"fixture_id IN ({marks})", tuple(sorted(fids))):
            observations.setdefault(row["fixture_id"], []).append(row)
    facts = FactsLookup(root, db_path, fids, observations)
    out["pivots"] = llm_pivots.settle_pivots(
        db_path, lambda fid: paper_settlement._find_final_score(root, fid, db_path), now_utc=now_utc, facts_lookup=facts)
    return out


def fetch_scores(db_path: Path | str, *, max_api_calls: int = 10, now_utc: str | None = None) -> dict[str, Any]:
    """Pide a API-Football (con --confirm-external) el marcador final de los fixtures ya jugados
    que tienen observaciones sin liquidar, para que `settle-paper` pueda cerrarlas."""
    from bet_engine.acquisition.deep_api import api_client

    outputs = _ROOT / "outputs"
    now = settlement_timing.parse_utc(now_utc) or datetime.now(timezone.utc)
    pending = set(paper_settlement.pending_fixture_ids(db_path, now_utc=now_utc, outputs_root=outputs))
    recheck: set[int] = set()
    for r in llm_pivots.pivots(db_path, "settlement_status IS NULL OR settlement_status = 'NOT_SUPPORTED'"):
        kickoff = settlement_timing.parse_utc(r.get("kickoff_utc"))
        if kickoff is None or now < kickoff + settlement_timing.FIRST_CHECK:
            continue
        if paper_settlement._find_final_score(outputs, r["fixture_id"], db_path) is None:
            if r.get("settlement_status") is None:
                pending.add(r["fixture_id"])
        elif (now < kickoff + RECHECK_WINDOW and r.get("market_family") in settlement_timing.SUPPORTED_FAMILIES
              and settlement_timing.needs_recheck(paper_settlement._final_score_doc(outputs, r["fixture_id"]), kickoff)):
            recheck.add(r["fixture_id"])
    if not pending and not recheck:
        return {"requested": 0, "written": 0}
    with api_client(_ROOT, confirm_external=True, max_calls=max_api_calls, fresh=True) as client:
        res = paper_settlement.fetch_final_scores(client, sorted(pending), outputs_root=outputs, recheck=recheck)
        return {**res, "llamadas_api": client.new_calls}


def ingest_shortlist(
    lote_path: Path | str,
    shortlist_path: Path | str,
    db_path: Path | str,
    *,
    cierre_path: Path | str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Ingiere `prefinalistas.json` o `prefinalistas_quant_auto.json` en `shortlist_candidates`."""
    packet = json.loads(Path(lote_path).read_text(encoding="utf-8"))
    shortlist_doc = json.loads(Path(shortlist_path).read_text(encoding="utf-8"))
    candidates = shortlist_doc.get("candidates") or []
    cierre_doc = json.loads(Path(cierre_path).read_text(encoding="utf-8")) if cierre_path else None
    sync.ingest_lote_doc(packet, db_path)
    return sync.sync_shortlist_to_db(
        packet,
        candidates,
        shortlist_path,
        db_path=db_path,
        origin=origin,
        cierre_doc=cierre_doc,
    )


def ingest_run(
    scan_root: Path | str,
    db_path: Path | str,
    *,
    matches_root: Path | str | None = None,
) -> dict[str, Any]:
    """Recorre una corrida (`--eval-dir`) o `outputs/discovery` e ingiere todas las tablas de Capa 1."""
    return sync.ingest_all_outputs(scan_root, db_path, matches_root=matches_root)


def build_report(
    db_path: Path | str,
    *,
    min_n: int = 30,
    tier: str | None = None,
    since: str | None = None,
    only_settled: bool = False,
) -> dict[str, Any]:
    """Informe modelo vs mercado, CLV y ROI, por `market_family` y total.

    Filtros opcionales (Paso 7 de docs/PLAN_CORRECCION_FLUJO.md): `tier` (A|B|C), `since`
    (fecha ISO `kickoff_utc >= since`) y `only_settled` (solo filas con `result` 0/1).
    """
    clauses: list[str] = []
    params: list[Any] = []
    if tier:
        clauses.append("tier = ?")
        params.append(tier)
    if since:
        clauses.append("kickoff_utc >= ?")
        params.append(since)
    if only_settled:
        clauses.append("result IS NOT NULL")
    rows = store.fetch_rows(db_path, " AND ".join(clauses), tuple(params))
    by_family: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_family.setdefault(r.get("market_family") or "DESCONOCIDA", []).append(r)
    return {
        "schema_version": store.SCHEMA_VERSION,
        "min_n": min_n,
        "filtros": {"tier": tier, "since": since, "only_settled": only_settled},
        "total": metrics.summarize(rows, min_n=min_n),
        "by_market_family": {fam: metrics.summarize(rs, min_n=min_n) for fam, rs in sorted(by_family.items())},
        "progreso_acreditacion": metrics.accreditation_progress(rows),
        "llm": metrics.llm_value_added(rows, min_n=min_n),
    }


def _format_table(cols: list[str], rows: list[dict[str, Any]]) -> str:
    if not cols:
        return "(sin columnas)"
    if not rows:
        return f"({' | '.join(cols)}) -> 0 filas"
    widths = {c: len(c) for c in cols}
    rendered: list[dict[str, str]] = []
    for row in rows:
        item = {}
        for c in cols:
            val = "" if row.get(c) is None else str(row.get(c))
            if len(val) > 48:
                val = val[:45] + "..."
            item[c] = val
            widths[c] = max(widths[c], len(val))
        rendered.append(item)
    header = " | ".join(c.ljust(widths[c]) for c in cols)
    sep = "-+-".join("-" * widths[c] for c in cols)
    body = [" | ".join(item[c].ljust(widths[c]) for c in cols) for item in rendered]
    return "\n".join([header, sep, *body])


def _pct(value: float | None, *, signed: bool = False) -> str:
    if value is None:
        return "-"
    return f"{100.0 * value:+.1f} %" if signed else f"{100.0 * value:.1f} %"


def _odds_band_rows(report: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    cols = ["tramo", "motor", "n", "partidos", "acierto", "exigido", "ventaja_pp", "roi_plano"]
    labels = {odds_bands.MODEL_VALUE: "con valor", odds_bands.MODEL_NO_VALUE: "sin valor",
              odds_bands.MODEL_MISSING: "sin número"}

    def line(band: str, motor: str, s: dict[str, Any]) -> dict[str, Any]:
        return {"tramo": band, "motor": motor, "n": s["n"], "partidos": s["fixtures"], "acierto": _pct(s["hit_rate"]),
                "exigido": _pct(s["implied"]), "ventaja_pp": f"{s['edge_pp']:+.1f}",
                "roi_plano": _pct(s["roi_flat"], signed=True)}

    rows: list[dict[str, Any]] = []
    for entry in report["bands"]:
        rows.append(line(entry["band"], "todas", entry))
        for verdict, summary in entry.get("by_model", {}).items():
            rows.append(line("", labels[verdict], summary))
    return cols, rows


def _review_checkpoint_lines(db: Path, backup: dict[str, Any]) -> list[str]:
    """Punto de revisión (decisión del usuario, 2026-12-10): con 50 liquidados en el respaldo y en el carril de
    valor frente a Pinnacle se decide si pasan a stake normal o se cortan. Nunca cambia nada solo."""
    lines = ["== Punto de revisión (respaldo y valor frente a Pinnacle) =="]
    try:
        from bet_engine.acquisition import odds_api
        from bet_engine.ledger import external_odds

        value = external_odds.value_report(db, odds_api.load_config())
    except Exception as exc:  # noqa: BLE001 - informativo
        value = None
        lines.append(f"Valor frente a Pinnacle: no leído ({exc})")
    target = llm_pivots.MIN_PIVOTS
    lines.append(f"Respaldo: {backup['settled']}/{target} liquidados · {backup['lane']['status']}")
    if value is not None:
        lines.append(f"Valor frente a Pinnacle: {value['settled']}/{target} liquidados · ROI plano {value['roi_flat']} · "
                     f"CLV medio {value.get('clv_mean')} · {value['gate']}")
    ready = backup["settled"] >= target and (value is None or value["settled"] >= target)
    lines.append("Estado: " + ("REVISAR AHORA (decide si pasan a stake normal o se cortan)" if ready
                               else "ACUMULANDO: no ajustes umbrales hasta llegar a 50 en ambos"))
    return lines + [""]


def _apct(value: Any) -> str:
    return "—" if value is None else f"{100 * value:.0f}%"


def _analysts_lines(report: dict[str, Any]) -> list[str]:
    from bet_engine.analytics import analyst_mark

    lines = [f"Analistas · casa {report['casa']}", "", "Preselección (prefinalistas; motor = referencia)"]
    for key, s in report["preseleccion"].items():
        lines.append(f"  {analyst_mark.label(key):<14} lotes {s['lotes']:>3} · candidatos {s['n']:>4} · liquidados "
                     f"{s['liquidados']:>4} · acierto {_apct(s['acierto'])} (exige {_apct(s['exigido'])}) · "
                     f"ROI {_apct(s['roi_plano'])} · con stake {s['con_stake_motor']}")
    lines += ["", "Cierres"]
    for key, s in report["cierre"].items():
        detail = ", ".join(f"{d} {n}" for d, n in sorted(s["por_decision"].items()))
        lines.append(f"  {analyst_mark.label(key):<14} {s['cierres']:>4} cierres · inválidos {s['invalidos']} · {detail}")
    lines += ["", "Picks del cierre"]
    for key, section in report["picks"].items():
        lines.append(f"  {analyst_mark.label(key)}")
        for kind, s in section.items():
            if kind == "contexto":
                if s["ajustes_liquidados"]:
                    lines.append(f"    contexto       {s['ajustes_liquidados']} ajustes · Brier ancla {s['brier_ancla']} "
                                 f"→ ajustado {s['brier_ajustado']}")
                continue
            lines.append(f"    {kind:<15}{s['liquidados']:>4}/{s['n']:<4} acierto {_apct(s['acierto'])} "
                         f"(exige {_apct(s['exigido'])}) · ROI {_apct(s['roi_plano'])} · {s['saldo_u']:+.2f} u · "
                         f"CLV {_apct(s['clv_medio'])}" + ("" if s["muestra_suficiente"] else " · muestra corta"))
    lines += ["", "Lagunas (sin analista)"]
    for table, g in report["lagunas"].items():
        lines.append(f"  {table:<22} {g['filas']} filas en {g['archivos']} archivos")
        lines += [f"    {path}" for path in g["ejemplos"][:5]]
    lines += ["  Ciérralas con: tools/ledger_cli.py set-analyst --file RUTA --analista gemini_carbon|deepseek_api|claude_code",
              "", f"Líder del respaldo: {report['lider_respaldo']}"]
    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ledger SQLite del proyecto (Capa 1 completa)")
    sub = parser.add_subparsers(dest="command", required=True)

    ia = sub.add_parser("ingest-all", help="Migra todas las corridas de outputs/discovery y lineups de outputs/matches")
    ia.add_argument("--outputs-root", type=Path, default=None, help="Por defecto <raíz>/outputs")
    ia.add_argument("--with-cache", action="store_true", help="Indexar también las cachés API-Football (Capa 2)")
    ia.add_argument("--db", type=Path, default=None)

    ic = sub.add_parser("ingest-cache", help="Indexa cachés API-Football y extrae stats de partidos y jugadores (Capa 2)")
    ic.add_argument("--outputs-root", type=Path, default=None, help="Por defecto <raíz>/outputs")
    ic.add_argument("--db", type=Path, default=None)

    ir = sub.add_parser("ingest-run", help="Importa en bloque una corrida (--eval-dir) o outputs/discovery")
    ir.add_argument("--eval-dir", type=Path, default=None, help="Por defecto recorre outputs/discovery")
    ir.add_argument("--db", type=Path, default=None)

    p = sub.add_parser("ingest-cierre", help="Ingiere un cierre.json y artefactos asociados")
    p.add_argument("--cierre-json", type=Path, required=True)
    p.add_argument("--db", type=Path, default=None)

    q = sub.add_parser("ingest-settlement", help="Ingiere un liquidacion.json")
    q.add_argument("--liquidacion-json", type=Path, required=True)
    q.add_argument("--db", type=Path, default=None)

    lo = sub.add_parser("ingest-lote-observations",
                        help="Registra en observations todas las opciones de un lote.json (Paso 2)")
    lo.add_argument("--lote-json", type=Path, required=True)
    lo.add_argument("--db", type=Path, default=None)

    sp = sub.add_parser("settle-paper",
                        help="Liquida (solo lectura, sin red) observaciones con marcador local ya conocido (Paso 3)")
    sp.add_argument("--now-utc", default=None)
    sp.add_argument("--db", type=Path, default=None)
    sp.add_argument("--fetch-scores", action="store_true",
                    help="Antes de liquidar, pide a API-Football el marcador final de los partidos ya jugados "
                         "sin marcador local (lotes de 20 por llamada; exige --confirm-external)")
    sp.add_argument("--confirm-external", action="store_true", help="Autoriza la consulta a API-Football")
    sp.add_argument("--max-api-calls", type=int, default=10)

    s = sub.add_parser("ingest-shortlist", help="Ingiere prefinalistas*.json en shortlist_candidates")
    s.add_argument("--lote-json", type=Path, required=True)
    s.add_argument("--shortlist", type=Path, required=True)
    s.add_argument("--cierre-json", type=Path, default=None)
    s.add_argument("--origin", choices=("PYTHON", "LLM"), default=None)
    s.add_argument("--db", type=Path, default=None)

    qry = sub.add_parser("query", help="Ejecuta una consulta SQL de solo lectura sobre el ledger SQLite")
    qry.add_argument("--sql", help="Consulta SELECT/WITH/PRAGMA personalizada")
    qry.add_argument("--view", choices=_QUERY_VIEWS, default="v_resultados_completos",
                     help="Vista o tabla a consultar si omites --sql")
    qry.add_argument("--limit", type=int, default=25)
    qry.add_argument("--format", choices=("table", "json"), default="table")
    qry.add_argument("--db", type=Path, default=None)

    lc = sub.add_parser("lifecycle-report",
                        help="Movimiento y desaparición de cuotas por familia y horas a kickoff (solo lectura)")
    lc.add_argument("--db", type=Path, default=None)
    lc.add_argument("--since", default=None, help="Fecha ISO: capturas con captured_at_utc >= este valor")
    lc.add_argument("--format", choices=("table", "json"), default="table")

    pb = sub.add_parser("place-bet", help="Registra una apuesta que ya colocaste en Bwin (el cierre la respeta)")
    pb.add_argument("--fixture-id", type=int, required=True)
    pb.add_argument("--selection-id", required=True, help="Como aparece en prefinalistas*.json o boleta_ejecucion.json")
    pb.add_argument("--odd", type=float, required=True, help="Cuota a la que apostaste")
    pb.add_argument("--stake-pct", type=float, required=True, help="Stake en %% del bank (p. ej. 1.0)")
    pb.add_argument("--amount", type=float, default=None, help="Importe en tu moneda (opcional)")
    pb.add_argument("--placed-at-utc", default=None, help="Por defecto ahora")
    pb.add_argument("--note", default=None)
    pb.add_argument("--db", type=Path, default=None)

    pl = sub.add_parser("placed-bets", help="Lista las apuestas colocadas con su CLV")
    pl.add_argument("--fixture-id", type=int, default=None)
    pl.add_argument("--format", choices=("table", "json"), default="table")
    pl.add_argument("--db", type=Path, default=None)

    ls = sub.add_parser("lane-status", help="Estado del freno del respaldo (JSON): JUGABLE, RETENIDO o PAUSADO")
    ls.add_argument("--db", type=Path, default=None)
    lr = sub.add_parser("lane-resume",
                        help="Reactiva el carril del respaldo tras TU revisión; el freno vuelve a contar desde ahí")
    lr.add_argument("--note", required=True, help="Qué has revisado y por qué lo reactivas (queda guardado)")
    lr.add_argument("--confirm", action="store_true", help="Obligatorio: nada reactiva el carril por sí solo")
    lr.add_argument("--db", type=Path, default=None)

    pv = sub.add_parser("pivots-report",
                        help="Picks propios del LLM (PICK_LLM), pivotes en papel y ajustes de contexto: acierto, ROI, CLV, Brier")
    pv.add_argument("--format", choices=("table", "json"), default="table")
    pv.add_argument("--casa", choices=("todas", "yosports", "bwin"), default="todas",
                    help="Solo los picks de corridas de esa casa (por defecto, todas con desglose por casa)")
    pv.add_argument("--db", type=Path, default=None)

    pp = sub.add_parser("pivots-pending",
                        help="Picks y pivotes ya jugados que settle-paper no liquida (para cerrarlos con settle-pivot)")
    pp.add_argument("--now-utc", default=None)
    pp.add_argument("--format", choices=("table", "json"), default="table")
    pp.add_argument("--db", type=Path, default=None)

    sv = sub.add_parser("settle-pivot",
                        help="Liquida a mano un pick o pivote de un mercado raro (de cabeza, fuera del área, penaltis...)")
    sv.add_argument("--id", type=int, required=True, help="id de la fila (lo da pivots-pending)")
    sv.add_argument("--result", choices=("ganada", "perdida", "nula"), required=True)
    sv.add_argument("--nota", default=None, help="Fuente del resultado (p. ej. acta, Opta, crónica)")
    sv.add_argument("--db", type=Path, default=None)

    bp = sub.add_parser("batch-review-prompt", help="Genera el prompt de revisión del lote (orden de estabilidad por un analista)")
    bp.add_argument("--packet-id", required=True)
    bp.add_argument("--db", type=Path, default=None)
    bp.add_argument("--out", type=Path, default=None, help="Archivo de salida (por defecto, imprime)")
    bi = sub.add_parser("batch-review-import", help="Valida e importa la respuesta del analista (tabla batch_rankings)")
    bi.add_argument("--packet-id", required=True)
    bi.add_argument("--db", type=Path, default=None)
    bi.add_argument("--file", type=Path, required=True)
    bi.add_argument("--analista", default=None, help="claude_code_opus|claude_code_sonnet|claude_code_haiku|gemini_carbon|deepseek_api")
    bi.add_argument("--modelo", default=None)
    bv = sub.add_parser("batch-review-view", help="Orden del motor frente al de cada analista para un lote (JSON)")
    bv.add_argument("--packet-id", required=True)
    bv.add_argument("--db", type=Path, default=None)
    br = sub.add_parser("batch-review-report", help="¿Acierta más el primero del motor o el del LLM? (≥30 lotes liquidados)")
    br.add_argument("--format", choices=["table", "json"], default="json")
    br.add_argument("--db", type=Path, default=None)
    ar = sub.add_parser("analysts-report",
                        help="Quién analiza mejor (Gemini Carbon, DeepSeek API, Claude Code): preselección, cierres, "
                             "picks por tipo y lagunas sin marca")
    ar.add_argument("--casa", choices=("todas", "yosports", "bwin"), default="todas")
    ar.add_argument("--format", choices=("table", "json"), default="table")
    ar.add_argument("--db", type=Path, default=None)

    sa = sub.add_parser("set-analyst",
                        help="Graba el analista en una respuesta (prefinalistas.json o resultado_cierre_llm.md) y en "
                             "sus filas del ledger: cierra una laguna o corrige una marca")
    sa.add_argument("--file", type=Path, required=True)
    sa.add_argument("--analista", required=True, help="gemini_carbon | deepseek_api | claude_code")
    sa.add_argument("--db", type=Path, default=None)

    ab = sub.add_parser("analyst-backfill",
                        help="Copia al ledger la marca de analista que ya llevan los archivos de filas sin analista")
    ab.add_argument("--db", type=Path, default=None)

    rs = sub.add_parser("research-sources-report",
                        help="Research por fuente (Gemini, Perplexity, DeepSeek...): calidad del informe, respaldo "
                             "liquidado de sus partidos y solapes, para la auditoría mensual")
    rs.add_argument("--format", choices=("table", "json"), default="table")
    rs.add_argument("--db", type=Path, default=None)

    at = sub.add_parser("store-artifacts",
                        help="Copia al ledger (comprimido) el texto de research, cierres, numeros_motor/catalogo_cierre "
                             "y marcadores que ya referencia, para poder limpiar outputs/ sin perderlos")
    at.add_argument("--db", type=Path, default=None)
    at.add_argument("--outputs-root", type=Path, default=None)

    ac = sub.add_parser("archive-runs",
                        help="Comprime los archivos pesados de las corridas cerradas de outputs/discovery "
                             "(sin pivotes pendientes y más antiguas que --older-than-days)")
    ac.add_argument("--db", type=Path, default=None)
    ac.add_argument("--outputs-root", type=Path, default=None)
    ac.add_argument("--older-than-days", type=int, default=3)
    ac.add_argument("--min-mb", type=float, default=1.0, help="Tamaño mínimo de archivo a comprimir")
    ac.add_argument("--dry-run", action="store_true", help="Solo dice qué comprimiría")

    pr = sub.add_parser("picks-ranking-report",
                        help="¿El ranking de picks (puntuación de fiabilidad) separa aciertos? Acierto y ROI por nivel y top por partido")
    pr.add_argument("--db", type=Path, default=None)

    bf = sub.add_parser("batch-first-report",
                        help="¿El primero de cada lote, guardado antes de empezar, acierta más que elegir al azar? (JSON)")
    bf.add_argument("--db", type=Path, default=None)
    bc = sub.add_parser("batch-first-capture", help="Guarda ahora el primero de los lotes que aún no han empezado")
    bc.add_argument("--db", type=Path, default=None)

    fr = sub.add_parser("fija-report",
                        help="Fija del día frente a fija del lote y frente a elegir al azar entre los mismos picks (JSON)")
    fr.add_argument("--db", type=Path, default=None)

    ob = sub.add_parser("odds-bands",
                        help="Acierto real vs 1/cuota y ROI plano por tramo de cuota (¿compensa lo muy probable?)")
    ob.add_argument("--since", default=None, help="Fecha ISO: kickoff_utc >= este valor")
    ob.add_argument("--family", default=None, help="Solo esta market_family (p. ej. GOALS_FT)")
    ob.add_argument("--min-p-model", type=float, default=None,
                    help="Solo filas con probabilidad del motor >= este valor (p. ej. 0.70)")
    ob.add_argument("--split-model", action="store_true",
                    help="Parte cada tramo según el motor viera EV >= 3 %% o no")
    ob.add_argument("--odd-field", choices=("odd_last", "odd_open"), default="odd_last")
    ob.add_argument("--format", choices=("table", "json"), default="table")
    ob.add_argument("--db", type=Path, default=None)

    rn = sub.add_parser("runs", help="Últimas ejecuciones de prematch_steps.py con su estado y su log")
    rn.add_argument("--limit", type=int, default=20)
    rn.add_argument("--db", type=Path, default=None)

    r = sub.add_parser("report", help="Informe modelo vs mercado, CLV y ROI")
    r.add_argument("--db", type=Path, default=None)
    r.add_argument("--min-n", type=int, default=30)
    r.add_argument("--tier", choices=("A", "B", "C"), default=None)
    r.add_argument("--since", default=None, help="Fecha ISO: kickoff_utc >= este valor")
    r.add_argument("--only-settled", action="store_true")
    return parser


def _house_line(report: dict[str, Any]) -> str:
    """«Por casa: yosports 12/15 (exige 70 %, +2.07 u) · bwin 3/4 (…)»."""
    houses = report.get("by_house") or {}
    if not houses:
        return "Por casa: sin liquidados"
    parts = [f"{casa} {h['wins']}/{h['n']} (exige {h['implied']:.0%}, {h['profit']:+.2f} u)"
             for casa, h in sorted(houses.items(), key=lambda kv: -kv[1]["n"])]
    return "Por casa: " + " · ".join(parts)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    db = args.db if args.db is not None else store.default_db_path()
    if args.command == "ingest-all":
        out_root = args.outputs_root if args.outputs_root is not None else (_ROOT / "outputs")
        res = ingest_run(out_root / "discovery", db, matches_root=out_root / "matches")
        if getattr(args, "with_cache", False):
            res["api_cache"] = cache_sync.ingest_api_caches(out_root, db)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "store-artifacts":
        out_root = args.outputs_root if args.outputs_root is not None else (_ROOT / "outputs")
        print(json.dumps(artifact_store.backfill(db, out_root), ensure_ascii=False, indent=2))
        return 0
    if args.command == "archive-runs":
        out_root = args.outputs_root if args.outputs_root is not None else (_ROOT / "outputs")
        # Antes de comprimir, el ledger guarda lo que el back sigue leyendo de esas corridas.
        stored = artifact_store.backfill(db, out_root) if not args.dry_run else None
        res = artifact_store.archive_runs(db, out_root / "discovery", older_than_days=args.older_than_days,
                                          min_bytes=int(args.min_mb * 1024 * 1024), dry_run=args.dry_run)
        res["store_artifacts"] = stored
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "ingest-cache":
        out_root = args.outputs_root if args.outputs_root is not None else (_ROOT / "outputs")
        print(json.dumps(cache_sync.ingest_api_caches(out_root, db), ensure_ascii=False, indent=2))
        return 0
    if args.command == "ingest-run":
        target = args.eval_dir if args.eval_dir is not None else (_ROOT / "outputs" / "discovery")
        matches = None if args.eval_dir is not None else (_ROOT / "outputs" / "matches")
        print(json.dumps(ingest_run(target, db, matches_root=matches), ensure_ascii=False, indent=2))
        return 0
    if args.command == "ingest-cierre":
        print(json.dumps(ingest_cierre(args.cierre_json, db), ensure_ascii=False))
        return 0
    if args.command == "ingest-settlement":
        print(json.dumps(ingest_settlement(args.liquidacion_json, db), ensure_ascii=False))
        return 0
    if args.command == "ingest-lote-observations":
        print(json.dumps(ingest_lote_observations(args.lote_json, db), ensure_ascii=False))
        return 0
    if args.command == "lifecycle-report":
        report = lifecycle.lifecycle_report(lifecycle.selection_lifecycles(
            lifecycle.load_quote_rows(db, since=args.since)))
        if args.format == "json":
            print(json.dumps(report, ensure_ascii=False, indent=2))
        elif report["status"] != "OK":
            print(report["status"])
        else:
            print(f"Fixtures con ≥ 2 capturas: {report['fixtures_with_2plus_captures']}")
            cols = ["market_family", "bucket", "selections", "with_2plus_captures", "disappeared_pct",
                    "disappeared_median_hours_to_kickoff", "move_median", "move_p10", "move_p90", "down_pct", "up_pct"]
            print(_format_table(cols, report["groups"]))
        return 0
    if args.command == "settle-paper":
        if args.fetch_scores:
            if not args.confirm_external:
                raise SystemExit("settle-paper --fetch-scores exige --confirm-external")
            print(json.dumps(fetch_scores(db, max_api_calls=args.max_api_calls, now_utc=args.now_utc),
                             ensure_ascii=False))
        print(json.dumps(settle_paper(db, now_utc=args.now_utc), ensure_ascii=False))
        return 0
    if args.command == "pivots-pending":
        rows = llm_pivots.pending_manual(db, now_utc=args.now_utc)
        if args.format == "json":
            print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
        elif not rows:
            print("Sin picks ni pivotes pendientes de liquidación manual.")
        else:
            for r in rows:
                print(f"id={r['id']} · {r['fixture_id']} · {r.get('kind')} · {r.get('market_header_literal')} → "
                      f"{r.get('selection_literal')} @ {r.get('odd_at_pivot')} · {r.get('settlement_status') or 'PENDIENTE'}")
        return 0
    if args.command == "settle-pivot":
        try:
            row = llm_pivots.settle_manual(db, args.id, args.result, note=args.nota)
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 1
        print(f"Liquidado a mano id={row['id']}: {row.get('market_header_literal')} → {row.get('selection_literal')} "
              f"@ {row.get('odd_at_pivot')} = {args.result} ({row['profit_units']:+g} u, CLV {row.get('clv_pct')})")
        return 0
    if args.command in ("batch-review-prompt", "batch-review-import", "batch-review-view", "batch-review-report"):
        from bet_engine.ledger import batch_review

        db_path = args.db or store.default_db_path(_ROOT)
        try:
            if args.command == "batch-review-prompt":
                text = batch_review.build_prompt(db_path, args.packet_id)
                if args.out:
                    args.out.write_text(text, encoding="utf-8")
                    print(f"Prompt escrito en {args.out}")
                else:
                    print(text)
            elif args.command == "batch-review-import":
                print(json.dumps(batch_review.import_response(db_path, args.packet_id, args.file, analyst=args.analista,
                                                              model=args.modelo), ensure_ascii=False, indent=2))
            elif args.command == "batch-review-view":
                print(json.dumps(batch_review.comparison_view(db_path, args.packet_id), ensure_ascii=False, indent=2))
            else:
                print(json.dumps(batch_review.report(db_path), ensure_ascii=False, indent=2))
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 1
        return 0
    if args.command in ("analysts-report", "set-analyst", "analyst-backfill"):
        from bet_engine.ledger import analyst_report

        db_path = args.db or store.default_db_path(_ROOT)
        if args.command == "set-analyst":
            print(json.dumps(analyst_report.set_analyst(db_path, args.file, args.analista), ensure_ascii=False, indent=2))
            return 0
        if args.command == "analyst-backfill":
            print(json.dumps(analyst_report.backfill(db_path), ensure_ascii=False, indent=2))
            return 0
        report = analyst_report.analysts_report(db_path, casa=None if args.casa == "todas" else args.casa)
        if args.format == "json":
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print("\n".join(_analysts_lines(report)))
        return 0
    if args.command == "research-sources-report":
        from bet_engine.ledger import research_source_report

        report = research_source_report.research_sources_report(args.db or store.default_db_path(_ROOT))
        if args.format == "json":
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print("\n".join(research_source_report.lines(report)))
        return 0
    if args.command == "picks-ranking-report":
        from bet_engine.ledger import pick_ranking

        print(json.dumps(pick_ranking.backtest(args.db or store.default_db_path(_ROOT)), ensure_ascii=False, indent=2))
        return 0
    if args.command in ("batch-first-report", "batch-first-capture"):
        from bet_engine.ledger import batch_first

        fn = batch_first.report if args.command == "batch-first-report" else batch_first.capture
        print(json.dumps(fn(args.db or store.default_db_path(_ROOT)), ensure_ascii=False, indent=2))
        return 0
    if args.command == "fija-report":
        from bet_engine.ledger import daily_pick

        print(json.dumps(daily_pick.report(args.db or store.default_db_path(_ROOT)), ensure_ascii=False, indent=2))
        return 0
    if args.command == "pivots-report":
        casa = None if args.casa == "todas" else args.casa
        reports = {kind: llm_pivots.pivots_report(db, kind=kind, casa=casa)
                   for kind in ("PICK_LLM", "PIVOT", "PICK_SECUNDARIO")}
        adjustments = llm_pivots.adjustment_report(db, casa=casa)
        backup = llm_pivots.backup_report(db, casa=casa)
        if args.format == "json":
            print(json.dumps({**reports, llm_pivots.KIND_ADJUSTMENT: adjustments, llm_pivots.KIND_BACKUP: backup},
                             ensure_ascii=False, indent=2))
        else:
            titles = {"PICK_LLM": "Picks propios del LLM (PICK_LLM, unidad fija)", "PIVOT": "Pivotes en papel",
                      "PICK_SECUNDARIO": "Picks secundarios (papel)"}
            print(f"Casa: {args.casa}\n")
            for kind, report in reports.items():
                print(f"== {titles[kind]} ==")
                print(f"Registrados: {report['registered']} · liquidados: {report['settled']} · "
                      f"nulos: {report['void']} · pendientes: {report['pending']}")
                print(f"Acierto: {report['hit_rate']} · cuota media: {report['avg_odd']} · "
                      f"ROI plano: {report['roi_flat']} · CLV medio: {report['clv_mean']} (n={report['clv_n']})")
                for fam, val in sorted(report["by_family"].items()):
                    print(f"  {fam}: n={val['n']} aciertos={val['wins']} beneficio={val['profit']}")
                print(_house_line(report))
                print(f"Estado: {report['gate']}\n")
            adj = adjustments
            print("== Ajustes de contexto del LLM sobre el ancla (AJUSTE_LLM y PICK_LLM, sin stake) ==")
            print(f"Registrados (AJUSTE_LLM): {adj['registered']} · liquidados: {adj['settled']} · "
                  f"con pp distinto de 0: {adj['settled_with_pp']}")
            print(f"Ajuste medio: {adj['mean_pp']} pp · |ajuste| medio: {adj['mean_abs_pp']} pp · "
                  f"acierto de dirección: {adj['direction_hit_rate']}")
            print(f"Brier ancla: {adj['brier_anchor']} · Brier ancla ajustada: {adj['brier_adjusted']}")
            print(f"Estado: {adj['gate']}\n")
            bk = backup
            print("== Picks de respaldo (lo más probable tras el análisis, unidad mínima con freno) ==")
            print(f"Registrados: {bk['registered']} · liquidados: {bk['settled']} · nulos: {bk['void']} · "
                  f"pendientes: {bk['pending']}")
            print(f"Acierto: {bk['hit_rate']} · exige la cuota: {bk['implied_by_odds']} · ancla media: "
                  f"{bk['mean_anchor']} · cuota media: {bk['avg_odd']}")
            print(f"ROI plano: {bk['roi_flat']} · CLV medio: {bk['clv_mean']} (n={bk['clv_n']}) · "
                  f"Brier ancla: {bk['brier_anchor']} · Brier ajustada: {bk['brier_adjusted']}")
            for fam, val in sorted(bk["by_family"].items()):
                print(f"  {fam}: n={val['n']} aciertos={val['wins']} beneficio={val['profit']}")
            print(_house_line(bk))
            lane = bk["lane"]
            print(f"Carril jugable: {lane['status']} · saldo {lane['balance_units']} u · máximo {lane['peak_units']} u · "
                  f"peor caída {lane['max_drawdown_units']} u")
            if bk["lane_v2"]:
                bal = bk["balance"]
                print(f"Balance v1 (hasta {bal['v1']['hasta']}): {bal['v1']['unidades']} u · v2, solo la fija del día "
                      f"(desde {bal['v2']['desde']}): {bal['v2']['unidades']} u · total {bal['total']['unidades']} u")
            print(f"Estado: {bk['gate']}")
            shadow = llm_pivots.price_shadow_report(db, casa=casa)
            print(f"Rachas frente a solo precio (en sombra): {shadow['gate']} · Brier con rachas "
                  f"{shadow['brier_anchor']} · solo precio {shadow['brier_price_only']}")
            print(f"Fuera de la cuenta: {bk['late']} registrado(s) tras el inicio · {bk['discarded']} descartado(s) por "
                  "un cierre posterior")
            ex = bk["extra_big_batches"]
            print(f"Extra de lotes grandes (en papel, aparte): liquidados {ex['settled']} · acierto {ex['hit_rate']} · "
                  f"exige la cuota {ex['implied_by_odds']} · beneficio {ex['profit_units_flat']} · {ex['gate']}")
            wl = bk["waiting_lineup"]
            print(f"En papel por prensa contradictoria sin once: registrados {wl['registered']} · liquidados "
                  f"{wl['settled']} · acierto {wl['hit_rate']} · exige la cuota {wl['implied_by_odds']} · {wl['gate']}")
            for name, val in bk["lineup_signals"].items():
                print(f"  Señal del once {name}: registrados {val['registered']} · liquidados {val['settled']} · acierto "
                      f"{val['hit_rate']} · exige {val['implied_by_odds']}")
            for name, val in bk["veto_relation"].items():
                print(f"  Relación con el veto {name}: registrados {val['registered']} · liquidados {val['settled']} · "
                      f"acierto {val['hit_rate']} · exige {val['implied_by_odds']}")
            for name, val in bk["reason_flags"].items():
                print(f"  Control de motivos {name}: registrados {val['registered']} · liquidados {val['settled']} · "
                      f"acierto {val['hit_rate']} · exige {val['implied_by_odds']} · beneficio {val['profit_units_flat']}")
            for group, title in (("por_estado", "Pinnacle"), ("por_tramo", "Pinnacle, ventaja")):
                for name, val in bk["pinnacle"][group].items():
                    print(f"  {title} {name}: registrados {val['registered']} · liquidados {val['settled']} · acierto "
                          f"{val['hit_rate']} · exige {val['implied_by_odds']} · beneficio {val['profit_units_flat']} · "
                          f"{val['gate']}")
            print()
            for line in _review_checkpoint_lines(db, bk):
                print(line)
        return 0
    if args.command == "odds-bands":
        report = odds_bands.odds_band_report(
            db, since=args.since, family=args.family, min_p_model=args.min_p_model,
            split_model=args.split_model, odd_field=args.odd_field)
        if args.format == "json":
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        if report["status"] != "OK":
            print("No hay observaciones liquidadas con esos filtros.")
            return 0
        print(_format_table(*_odds_band_rows(report)))
        total = report["total"]
        print(f"\nTotal: {total['n']} selecciones de {total['fixtures']} partidos · acierto {_pct(total['hit_rate'])} · "
              f"exigido {_pct(total['implied'])} · ROI plano {_pct(total['roi_flat'], signed=True)}")
        print("Acierto < exigido = el precio ya recoge (y supera) esa probabilidad: apostar ahí pierde a la larga. "
              "Filas correlacionadas (varias por partido): mira 'partidos' antes de sacar conclusiones.")
        return 0
    if args.command == "ingest-shortlist":
        print(json.dumps(
            ingest_shortlist(args.lote_json, args.shortlist, db, cierre_path=args.cierre_json, origin=args.origin),
            ensure_ascii=False,
        ))
        return 0
    if args.command == "query":
        sql = args.sql or f"SELECT * FROM {args.view} LIMIT {int(args.limit)}"
        cols, rows = store.query_readonly(db, sql)
        if args.format == "json":
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            print(_format_table(cols, rows))
        return 0
    if args.command == "place-bet":
        try:
            row = placed_bets.record_placed_bet(
                db, fixture_id=args.fixture_id, selection_id=args.selection_id, odd=args.odd,
                stake_pct=args.stake_pct, stake_amount=args.amount, placed_at_utc=args.placed_at_utc, note=args.note)
        except ValueError as exc:
            print(f"✗ No se registró: {exc}")
            return 1
        market = f"{row['market_header_literal']} → {row['selection_literal']}" if row["market_header_literal"] else "(mercado desconocido)"
        print(f"✓ Apuesta #{row['id']} registrada: fixture {row['fixture_id']} · {market} @ {row['odd_taken']:.2f} · "
              f"{row['stake_pct']:.2f} % del bank")
        for warning in row["warnings"]:
            print(f"  ⚠ {warning}")
        print("  El cierre a T-75 la mantendrá y solo te dirá si conviene añadir más.")
        return 0
    if args.command == "lane-status":
        print(json.dumps(llm_pivots.backup_report(db)["lane"], ensure_ascii=False, indent=2))
        return 0
    if args.command == "lane-resume":
        if not args.confirm:
            print("✗ No se reactivó: falta --confirm")
            return 1
        try:
            lane = llm_pivots.resume_backup_lane(db, args.note)
        except ValueError as exc:
            print(f"✗ No se reactivó: {exc}")
            return 1
        print(f"✓ Carril reactivado: {lane['status']}")
        return 0
    if args.command == "placed-bets":
        rows = placed_bets.with_results(db, placed_bets.placed_bets(db, fixture_id=args.fixture_id))
        saldo = placed_bets.balance(rows)
        if args.format == "json":
            print(json.dumps({"bets": placed_bets.with_close_state(db, rows), "clv": placed_bets.clv_summary(db),
                              "saldo": saldo}, ensure_ascii=False, indent=2))
            return 0
        if not rows:
            print("No hay apuestas colocadas registradas.")
            return 0
        cols = ["id", "fixture_id", "market_header_literal", "selection_literal", "odd_taken", "stake_pct",
                "odd_last_seen", "clv_pct", "resultado", "unidades", "placed_at_utc"]
        print(_format_table(cols, rows))
        print(f"\nTu saldo: {saldo['ganadas']}/{saldo['resueltas']} ganadas · {saldo['unidades']:+.2f} u · "
              f"{saldo['nulas']} nulas · {saldo['pendientes']} pendientes")
        summary = placed_bets.clv_summary(db)
        if summary["bets_with_clv"]:
            print(f"\nCLV: {summary['bets_with_clv']} apuestas · mediana {summary['clv_median']:+.1%} · "
                  f"{summary['positive_pct']:.0f} % entraron a mejor cuota que la posterior")
        return 0
    if args.command == "runs":
        from bet_engine.ops.run_log import recent_runs

        rows = recent_runs(db, limit=args.limit)
        if not rows:
            print("Aún no hay ejecuciones registradas.")
            return 0
        print(_format_table(["id", "started_at_utc", "command", "overall", "exit_code", "seconds",
                             "status_counts", "warnings_count", "log_path"], rows))
        return 0
    if args.command == "report":
        report = build_report(
            db, min_n=args.min_n, tier=args.tier, since=args.since, only_settled=args.only_settled
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
