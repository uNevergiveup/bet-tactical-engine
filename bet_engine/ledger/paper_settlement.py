"""Liquidación "paper" (solo lectura, sin red) de las observaciones del ledger que todavía no
tienen `result` (Paso 3, docs/PLAN_CORRECCION_FLUJO.md).

A diferencia de `prematch_hour_batch.py::settle` (que exige `--confirm-external` y llama a
API-Football en vivo para el marcador final), esta función nunca sale a red: busca
`liquidacion.json` ya escritos en disco por una corrida real de `settle` anterior
(`outputs/**/<fixture_id>/liquidacion.json`, contienen `final_score: {hg, ag, status}`) y, si no
encuentra ninguno para un fixture, deja la fila intacta (`sin_marcador`). Reutiliza
`bet_engine.markets.goal_grid_settlement.settle_goal_grid_selection` (mismo veredicto que usa el
`settle` real) y `bet_engine.ledger.sync._map_outcome` (mismo mapeo True/False/PUSH/NOT_SUPPORTED
que ya usa `ingest_settlement_doc`, sin duplicarlo).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from bet_engine.ledger import artifact_store, match_orientation, store
from bet_engine.ledger.sync import _map_outcome
from bet_engine.ledger.match_facts import FactsLookup, detail_summary
from bet_engine.ledger.settle_timing import MIN_HOURS_AFTER_KICKOFF, wait_for_stats
from bet_engine.markets.goal_grid_settlement import NOT_SUPPORTED, PUSH
from bet_engine.markets.stats_settlement import SUPPORTED_FAMILIES as STATS_FAMILIES, settle_any


def _default_outputs_root() -> Path:
    return Path(__file__).resolve().parents[2] / "outputs"


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


FINAL_SCORES_DIRNAME = "final_scores"


def final_scores_dir(outputs_root: Path) -> Path:
    return Path(outputs_root) / "ledger" / FINAL_SCORES_DIRNAME


def pending_fixture_ids(db_path: Path | str, *, now_utc: str | None = None,
                        min_hours_after_kickoff: float = MIN_HOURS_AFTER_KICKOFF, outputs_root: Path | str | None = None) -> list[int]:
    """Fixtures con observaciones sin liquidar, ya jugados (kickoff + holgura) y sin marcador local."""
    root = Path(outputs_root) if outputs_root is not None else _default_outputs_root()
    now = _parse_iso(now_utc) or datetime.now(timezone.utc)
    rows = store.fetch_rows(db_path, "result IS NULL AND (settlement_status IS NULL OR settlement_status = '')")
    out = []
    for row in rows:
        kickoff = _parse_iso(row.get("kickoff_utc"))
        fid = row.get("fixture_id")
        if (kickoff is None or now < kickoff + timedelta(hours=min_hours_after_kickoff)
                or not isinstance(fid, int) or fid in out):
            continue
        if _find_final_score(root, fid, db_path) is None:
            out.append(fid)
    return sorted(out)


def fetch_final_scores(client, fixture_ids: list[int], outputs_root: Path | str | None = None, *,
                       now_utc: str | None = None) -> dict[str, Any]:
    """Pide el marcador final de `fixture_ids` a API-Football en lotes de 20 (`fixtures?ids=`) con
    el cliente `prematch_phase1.Phase1ApiClient` (presupuesto y confirmación externa propios) y
    escribe `outputs/ledger/final_scores/<fid>/liquidacion.json` solo con `final_score` de los
    partidos terminados (FT/AET/PEN). Usa siempre `score.fulltime` (90'+descuento, como liquida
    Bwin), nunca `goals` (incluye prórroga). Append-only: no reescribe un marcador ya guardado;
    por eso, antes de inicio + 2 h, un partido terminado sin estadísticas completas se deja para la
    siguiente pasada (`waiting_stats`, `settle_timing`)."""
    now = _parse_iso(now_utc) or datetime.now(timezone.utc)
    root = Path(outputs_root) if outputs_root is not None else _default_outputs_root()
    folder = final_scores_dir(root)
    # Un marcador ya guardado no se vuelve a pedir (p. ej. el que se descarta por equipos distintos).
    fixture_ids = [f for f in fixture_ids if not (folder / str(f) / "liquidacion.json").is_file()]
    counters = {"requested": len(fixture_ids), "written": 0, "not_finished": 0, "waiting_stats": 0, "missing": 0,
                "errors": []}
    written: list[tuple[Path, int]] = []
    for start in range(0, len(fixture_ids), 20):
        batch = fixture_ids[start:start + 20]
        try:
            result = client.get("fixtures", ids="-".join(map(str, batch)))
        except Exception as exc:  # noqa: BLE001 - presupuesto agotado, sin red...: se informa y se sigue
            counters["errors"].append(f"{type(exc).__name__}: {exc}")
            break
        seen = set()
        for fx in result.response or []:
            fid = (fx.get("fixture") or {}).get("id")
            if fid not in batch:
                continue
            seen.add(fid)
            status = ((fx.get("fixture") or {}).get("status") or {}).get("short")
            fulltime = (fx.get("score") or {}).get("fulltime") or {}
            hg, ag = fulltime.get("home"), fulltime.get("away")
            if status not in ("FT", "AET", "PEN") or not isinstance(hg, int) or not isinstance(ag, int):
                counters["not_finished"] += 1
                continue
            path = folder / str(fid) / "liquidacion.json"
            if path.is_file():
                continue
            summary = detail_summary(fx)
            if wait_for_stats(fx, summary, now):
                counters["waiting_stats"] += 1
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            # P7: guarda también descanso y córners/tarjetas por equipo (misma respuesta, sin
            # llamadas extra) para liquidar mitades, córners y tarjetas.
            doc = {"schema_version": "1.1-final-score-and-match-summary", "fixture_id": fid,
                   "final_score": {"hg": hg, "ag": ag, "status": status},
                   "match_summary": summary,
                   "source": {"endpoint": "fixtures", "parameters": result.params,
                              "fetched_at_utc": result.fetched_at_utc}}
            with path.open("x", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False, indent=2)
            counters["written"] += 1
            written.append((path, fid))
        counters["missing"] += len(set(batch) - seen)
    # 2026-12-18: copia en el ledger (`artifact_store`), para leerlo aunque se limpie outputs/.
    db = artifact_store.default_db_for_outputs(root)
    if written and db.is_file():
        artifact_store.store_files(db, [(path, "FINAL_SCORE", fid) for path, fid in written])
    return counters


def _final_score_doc(outputs_root: Path, fixture_id: int) -> Any:
    return artifact_store.read_json(final_scores_dir(outputs_root) / str(fixture_id) / "liquidacion.json",
                                    artifact_store.default_db_for_outputs(outputs_root))


def teams_mismatch(outputs_root: Path, fixture_id: int, db_path: Path | str) -> bool:
    """El marcador guardado es de otros equipos que los del partido analizado: no se puede liquidar."""
    ref = match_orientation.reference_ids(db_path, [fixture_id]).get(fixture_id)
    return match_orientation.doc_state(_final_score_doc(outputs_root, fixture_id), ref) == match_orientation.MISMATCH


def _find_final_score(outputs_root: Path, fixture_id: int, db_path: Path | str | None = None) -> dict[str, int] | None:
    """Busca un `liquidacion.json` ya escrito para `fixture_id`. Solo lectura, sin red. El marcador sale en el
    orden local/visitante prepartido (`match_orientation`), aunque API-Football lo haya invertido después."""
    if not outputs_root.is_dir():
        return None
    doc = _final_score_doc(outputs_root, fixture_id)
    if isinstance(doc, dict):
        ref_db = db_path if db_path is not None else artifact_store.default_db_for_outputs(outputs_root)
        doc = match_orientation.orient_final_doc(
            doc, match_orientation.reference_ids(ref_db, [fixture_id]).get(fixture_id))
        if doc is None:  # otros equipos: mejor sin liquidar que un resultado dudoso
            return None
        score = doc.get("final_score") or {}
        if isinstance(score.get("hg"), int) and isinstance(score.get("ag"), int):
            return {"hg": score["hg"], "ag": score["ag"]}
    for path in outputs_root.rglob("liquidacion.json"):
        if path.parent.name != str(fixture_id):
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        score = doc.get("final_score") or {}
        hg, ag = score.get("hg"), score.get("ag")
        if isinstance(hg, int) and isinstance(ag, int) and not isinstance(hg, bool) and not isinstance(ag, bool):
            return {"hg": hg, "ag": ag}
    return None


def _retry_rows(db_path: Path | str) -> list[dict[str, Any]]:
    """Filas ya marcadas NOT_SUPPORTED de familias que P7 sabe liquidar (reliquidación del histórico)."""
    marks = ", ".join("?" for _ in STATS_FAMILIES)
    return store.fetch_rows(db_path, f"result IS NULL AND settlement_status = 'NOT_SUPPORTED' "
                                     f"AND market_family IN ({marks})", tuple(sorted(STATS_FAMILIES)))


def settle_paper_observations(
    db_path: Path | str,
    *,
    now_utc: str | None = None,
    min_hours_after_kickoff: float = MIN_HOURS_AFTER_KICKOFF,
    outputs_root: Path | str | None = None,
) -> dict[str, int]:
    """Liquida contra datos ya conocidos localmente (nunca de red) las observaciones del
    ledger con `result IS NULL` y `settlement_status` no terminal cuyo kickoff + holgura ya
    pasó. Idempotente: una fila ya liquidada (`result` o `settlement_status` no NULL) no vuelve
    a tocarse, salvo las NOT_SUPPORTED de familias que P7 sabe liquidar (córners y tarjetas FT,
    mitades), que se reintentan y solo se reescriben si ahora tienen resultado (`resettled`).
    Devuelve conteos `settled` (1/0), `void` (PUSH/empate en DNB...), `not_supported`
    (familia/clave sin cobertura), `sin_marcador` (no hay `liquidacion.json` local para ese
    fixture), `too_early` (kickoff + holgura aún no pasa) y `resettled`.
    """
    root = Path(outputs_root) if outputs_root is not None else _default_outputs_root()
    now = _parse_iso(now_utc) or datetime.now(timezone.utc)
    counters = {"settled": 0, "void": 0, "not_supported": 0, "sin_marcador": 0, "too_early": 0, "resettled": 0}
    score_cache: dict[int, dict[str, int] | None] = {}

    pending = store.fetch_rows(db_path, "result IS NULL AND (settlement_status IS NULL OR settlement_status = '')")
    retry = _retry_rows(db_path)
    fids = {r["fixture_id"] for r in pending + retry if isinstance(r.get("fixture_id"), int)}
    observations: dict[int, list[dict]] = {}
    if fids:
        marks = ", ".join("?" for _ in fids)
        for row in store.fetch_rows(db_path, f"fixture_id IN ({marks}) AND market_family IN "
                                             f"('1X2', '1X2_H1', 'CARDS_FT_HOME', 'CARDS_FT_AWAY', 'CORNERS_TEAM')",
                                    tuple(sorted(fids))):
            observations.setdefault(row["fixture_id"], []).append(row)
    facts_for = FactsLookup(root, db_path, fids, observations)

    for row, is_retry in [(r, False) for r in pending] + [(r, True) for r in retry]:
        kickoff = _parse_iso(row.get("kickoff_utc"))
        if kickoff is None or now < kickoff + timedelta(hours=min_hours_after_kickoff):
            counters["too_early"] += 1
            continue
        fid = row["fixture_id"]
        if fid not in score_cache:
            score_cache[fid] = _find_final_score(root, fid, db_path)
            if score_cache[fid] is None and teams_mismatch(root, fid, db_path):
                counters.setdefault("equipos_no_coinciden", []).append(fid)
        score = score_cache[fid]
        if score is None:
            counters["sin_marcador"] += 1
            continue

        outcome = settle_any(row.get("market_family"), row.get("canonical_key"), hg=score["hg"], ag=score["ag"],
                             facts=facts_for(fid, score), header=row.get("market_header_literal"),
                             literal=row.get("selection_literal"))
        sel = {"status": "SETTLED" if outcome in (True, False, PUSH) else NOT_SUPPORTED, "outcome": outcome}
        result, status = _map_outcome(sel)
        if is_retry and status == NOT_SUPPORTED:
            counters["not_supported"] += 1
            continue
        store.set_result(db_path, fid, row["selection_id"], result=result,
                          settlement_status=status, settled_utc=now.isoformat())
        if is_retry:
            counters["resettled"] += 1
        if status == "SETTLED":
            counters["settled"] += 1
        elif status == "VOID":
            counters["void"] += 1
        else:
            counters["not_supported"] += 1
    return counters
