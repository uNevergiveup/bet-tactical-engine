"""Sincronización automática y migración histórica (Capa 1) entre los artefactos
PREMATCH en disco y las tablas dedicadas de SQLite en `bet_engine.ledger.store`.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bet_engine.analytics import analyst_mark
from bet_engine.context.cierre_decision_schema import validate_cierre_llm_markdown
from bet_engine.ledger import store
from bet_engine.markets.plausibility import plausibility_flag


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_json_safe(path: Path | str | None) -> dict[str, Any] | None:
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def hours_between(start_iso: Any, end_iso: Any) -> float | None:
    """Horas de `start_iso` a `end_iso` (ISO-8601, `Z` admitido); None si falta o no parsea."""
    try:
        start = datetime.fromisoformat(str(start_iso).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(end_iso).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if start.tzinfo is None or end.tzinfo is None:
        return None
    return round((end - start).total_seconds() / 3600.0, 3)


def _float_or_none(val: Any) -> float | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _int_or_none(val: Any) -> int | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _scalar_str(val: Any) -> str | None:
    if val is None or val == "":
        return None
    if isinstance(val, dict):
        for key in ("status", "name", "reason", "label", "value"):
            if val.get(key) is not None:
                return str(val[key])
        return json.dumps(val, ensure_ascii=False, sort_keys=True)
    if isinstance(val, (list, tuple)):
        return json.dumps(val, ensure_ascii=False)
    return str(val)


def infer_shortlist_origin(
    shortlist_path: Path | str | None,
    candidates: list[dict[str, Any]] | None = None,
) -> str:
    """Distingue el origen de los prefinalistas: 'PYTHON' (auto-quant) o 'LLM'."""
    name = Path(shortlist_path).name.lower() if shortlist_path else ""
    if "quant_auto" in name or "auto_quant" in name or "python" in name:
        return "PYTHON"
    if candidates:
        cases = [str(c.get("case_for") or "").strip() for c in candidates]
        if cases and all(txt.startswith("[AUTO-QUANT]") for txt in cases):
            return "PYTHON"
    return "LLM"


def _index_cierre(cierre_doc: dict[str, Any] | None) -> dict[tuple[int, str], dict[str, Any]]:
    indexed: dict[tuple[int, str], dict[str, Any]] = {}
    if not isinstance(cierre_doc, dict):
        return indexed
    for fx in cierre_doc.get("fixtures") or []:
        fid = fx.get("fixture_id")
        if fid is None:
            continue
        allocs = {
            str(a.get("selection_id")): a
            for a in (fx.get("execution_ticket") or {}).get("allocations") or []
            if a.get("selection_id")
        }
        for comp in fx.get("comparisons") or []:
            sid = str(comp.get("selection_id") or "")
            if not sid:
                continue
            indexed[(int(fid), sid)] = {
                "fixture_row": fx,
                "comparison": comp,
                "allocation": allocs.get(sid) or {},
            }
    return indexed


def _fixture_row_from_dict(
    fx: dict[str, Any],
    *,
    run_id: str | None = None,
    updated_at_utc: str | None = None,
) -> dict[str, Any] | None:
    fid = _int_or_none(fx.get("fixture_id"))
    if fid is None:
        return None
    fc = fx.get("football_context") or {}
    return {
        "fixture_id": fid,
        "run_id": run_id,
        "bwin_event_id": str(fx.get("bwin_event_id") or "") or None,
        "bwin_url": _scalar_str(fx.get("bwin_url")),
        "identity_status": _scalar_str(fx.get("identity_status")),
        "home": fx.get("home"),
        "home_id": _int_or_none(fx.get("home_id")),
        "away": fx.get("away"),
        "away_id": _int_or_none(fx.get("away_id")),
        "country": fx.get("country") or fc.get("country"),
        "league": fx.get("league") or fc.get("competition"),
        "league_id": _int_or_none(fx.get("league_id")),
        "season": _int_or_none(fx.get("season")),
        "round": fx.get("round"),
        "kickoff_madrid": _scalar_str(fx.get("kickoff_madrid")),
        "kickoff_utc": _scalar_str(fx.get("kickoff_utc")),
        "status": _scalar_str(fx.get("status")),
        "filter_status": _scalar_str(fx.get("filter_status")),
        "filter_reason": _scalar_str(fx.get("filter_reason")),
        "referee": _scalar_str(fx.get("referee") or fc.get("referee")),
        "venue": _scalar_str(fx.get("venue")),
        "city": _scalar_str(fx.get("city")),
        "gender": _scalar_str(fx.get("gender")),
        "category_level": _scalar_str(fx.get("category_level")),
        "updated_at_utc": updated_at_utc or datetime.now(timezone.utc).isoformat(),
    }


def ingest_run_metadata(run_dir: Path | str, db_path: Path | str) -> dict[str, int]:
    """Ingiere `fixtures_major.json` y `bwin_discovery.json` de una corrida en `runs` y `fixtures`."""
    run_path = Path(run_dir)
    run_id = run_path.name
    now_iso = datetime.now(timezone.utc).isoformat()
    counters = {"runs_upserted": 0, "fixtures_inserted": 0, "fixtures_updated": 0}

    fm_path = run_path / "fixtures_major.json"
    fm = _read_json_safe(fm_path)
    fixture_rows: dict[int, dict[str, Any]] = {}
    if fm:
        win = fm.get("source_window") or {}
        counts = fm.get("counts") or {}
        policy = fm.get("policy") or {}
        store.upsert_run(db_path, {
            "run_id": run_id,
            "eval_dir": str(run_path),
            "window_start_madrid": win.get("start_madrid"),
            "window_end_madrid": win.get("end_madrid"),
            "policy": policy.get("competition_tier") if isinstance(policy, dict) else str(policy),
            "generated_at_utc": fm.get("generated_at_utc"),
            "source_sha256": _sha256_file(fm_path),
            "fixtures_total": _int_or_none(counts.get("input")),
            "eligible_count": _int_or_none(counts.get("eligible")),
            "review_count": _int_or_none(counts.get("review")),
            "excluded_count": _int_or_none(counts.get("excluded")),
            "updated_at_utc": now_iso,
        })
        counters["runs_upserted"] += 1
        for group_key in ("fixtures", "review", "excluded"):
            for item in fm.get(group_key) or []:
                row = _fixture_row_from_dict(item, run_id=run_id, updated_at_utc=now_iso)
                if row:
                    fixture_rows[row["fixture_id"]] = row
    else:
        store.upsert_run(db_path, {
            "run_id": run_id,
            "eval_dir": str(run_path),
            "updated_at_utc": now_iso,
        })
        counters["runs_upserted"] += 1

    bd = _read_json_safe(run_path / "prospective_trial" / "bwin" / "bwin_discovery.json")
    if bd:
        for item in bd.get("matches") or []:
            row = _fixture_row_from_dict(item, run_id=run_id, updated_at_utc=now_iso)
            if not row:
                continue
            prev = fixture_rows.get(row["fixture_id"])
            if prev:
                for k, v in prev.items():
                    if row.get(k) is None and v is not None:
                        row[k] = v
            fixture_rows[row["fixture_id"]] = row

    if fixture_rows:
        res = store.upsert_fixtures_batch(db_path, list(fixture_rows.values()))
        counters["fixtures_inserted"] += res["inserted"]
        counters["fixtures_updated"] += res["updated"]

    return counters


def ingest_catalog_snapshot(
    fixture_id: int,
    bwin_event_id: str | None,
    snapshot: dict[str, Any] | None,
    catalog_path: Path | str | None,
    db_path: Path | str,
    *,
    packet_id: str | None = None,
    stage: str | None = None,
    all_markets_view_status: str | None = None,
    price_status: str | None = None,
) -> dict[str, int]:
    """Registra una captura Bwin y las cuotas de su `catalogo.json` en `bwin_snapshots` y `bwin_quotes`."""
    cat_doc = _read_json_safe(catalog_path)
    snap = snapshot or {}
    txt_sha = snap.get("sha256") or (cat_doc or {}).get("source_txt_sha256")
    if not txt_sha and catalog_path and Path(catalog_path).is_file():
        txt_sha = _sha256_file(Path(catalog_path))
    if not txt_sha:
        return {"snapshot_inserted": 0, "snapshot_updated": 0, "quotes_inserted": 0}

    snap_row = {
        "fixture_id": int(fixture_id),
        "bwin_event_id": str(bwin_event_id or (cat_doc or {}).get("event_id") or "") or None,
        "packet_id": packet_id,
        "stage": stage,
        "captured_at_utc": snap.get("captured_at_utc") or (cat_doc or {}).get("captured_at_utc"),
        "txt_path": snap.get("path") or (cat_doc or {}).get("source_txt_path"),
        "txt_sha256": str(txt_sha),
        "catalog_path": str(catalog_path) if catalog_path else None,
        "total_selections": _int_or_none((cat_doc or {}).get("total_selections")),
        "all_markets_view_status": _scalar_str(all_markets_view_status),
        "price_status": _scalar_str(price_status),
    }
    quotes: list[dict[str, Any]] = []
    if cat_doc:
        for entry in cat_doc.get("entries") or []:
            sid = entry.get("selection_id")
            if not sid:
                continue
            quotes.append({
                "snapshot_sha256": str(txt_sha),
                "fixture_id": int(fixture_id),
                "bwin_event_id": str(entry.get("event_id") or bwin_event_id or "") or None,
                "selection_id": str(sid),
                "market_family": entry.get("market_family"),
                "canonical_key": entry.get("canonical_key"),
                "market_header_literal": entry.get("market_header_literal"),
                "selection_literal": entry.get("selection_literal"),
                "direction": entry.get("direction"),
                "line": None if entry.get("line") is None else str(entry.get("line")),
                "odd": _float_or_none(entry.get("odd")),
                "commercial_coverage": entry.get("commercial_coverage"),
                "settlement_status": entry.get("settlement_status"),
                "settlement_provider": entry.get("settlement_provider"),
            })
    return store.upsert_bwin_snapshot(db_path, snap_row, quotes)


def ingest_lote_doc(packet: dict[str, Any], db_path: Path | str) -> dict[str, int]:
    """Ingiere fixtures y capturas/cuotas Bwin de un `lote.json`."""
    counters = {"fixtures_upserted": 0, "snapshots_upserted": 0, "quotes_inserted": 0}
    eval_dir = packet.get("eval_dir")
    run_id = Path(str(eval_dir)).name if eval_dir else None
    packet_id = str(packet.get("packet_id") or "") or None
    now_iso = datetime.now(timezone.utc).isoformat()
    fx_rows: list[dict[str, Any]] = []

    for fx in packet.get("fixtures") or []:
        row = _fixture_row_from_dict(fx, run_id=run_id, updated_at_utc=now_iso)
        if not row:
            continue
        fx_rows.append(row)
        snap = fx.get("snapshot")
        cat_path = fx.get("catalog")
        if snap or cat_path:
            res = ingest_catalog_snapshot(
                row["fixture_id"],
                row["bwin_event_id"],
                snap,
                cat_path,
                db_path,
                packet_id=packet_id,
                stage="prepare",
                all_markets_view_status=fx.get("all_markets_view_status"),
                price_status=fx.get("price_status"),
            )
            counters["snapshots_upserted"] += res["snapshot_inserted"] + res["snapshot_updated"]
            counters["quotes_inserted"] += res["quotes_inserted"]

    if fx_rows:
        f_res = store.upsert_fixtures_batch(db_path, fx_rows)
        counters["fixtures_upserted"] += f_res["inserted"] + f_res["updated"]
    return counters


def ingest_lote_file(lote_path: Path | str, db_path: Path | str) -> dict[str, int]:
    """Lee un `lote.json` del disco e ingiere sus fixtures y capturas/cuotas Bwin."""
    doc = json.loads(Path(lote_path).read_text(encoding="utf-8"))
    return ingest_lote_doc(doc, db_path)


def ingest_lote_observations(
    packet: dict[str, Any],
    db_path: Path | str,
    *,
    tier_by_key: dict[tuple[int, str], str] | None = None,
) -> dict[str, int]:
    """Registra en `observations` TODAS las opciones priceadas (`priced_and_linked_options`)
    de un `lote.json`, autorizadas o no, como evidencia "paper" del motor para que el ledger
    pueda acumular suficientes observaciones liquidadas y recalibrar con datos (Paso 2,
    docs/PLAN_CORRECCION_FLUJO.md). No reemplaza `ingest_cierre_doc`: si una fila ya quedó
    liquidada por el cierre (`source_stage='cierre'`), `store.upsert_lote_observation` protege
    sus campos y solo completa los que estén NULL. Idempotente (regla 11): reingerir el mismo
    `lote.json` no duplica filas ni cambia el resultado.

    `tier_by_key` (opcional) asigna 'B' a candidatos exploratorios elegidos por
    `_build_exploratory_tier` (Paso 4); sin ella, el tier por defecto es 'A' si
    `bet_authorized` o 'C' en el resto.
    """
    counters = {"inserted": 0, "updated": 0, "skipped_cierre_protected": 0,
                "skipped_no_selection_id": 0, "skipped_bad_odd": 0}
    packet_id = str(packet.get("packet_id") or "") or None
    tier_by_key = tier_by_key or {}
    now_iso = datetime.now(timezone.utc).isoformat()

    for fx in packet.get("fixtures") or []:
        fid = _int_or_none(fx.get("fixture_id"))
        if fid is None:
            continue
        league_id = _int_or_none(fx.get("league_id"))
        if league_id is None:
            league_id = store.get_fixture_league_id(db_path, fid)
        kickoff_utc = _scalar_str(fx.get("kickoff_utc"))
        bwin_event_id = _scalar_str(fx.get("bwin_event_id"))

        # `unmodeled_options` (Paso 1B, docs/PLAN_FLUJO_ANTICIPADO.md): ofertas capturadas sin
        # modelo, siempre `bet_authorized=False` → tier 'C'; solo acumulan evidencia, nunca stake.
        options = list(fx.get("priced_and_linked_options") or []) + list(fx.get("unmodeled_options") or [])
        for opt in options:
            sid = opt.get("selection_id")
            if not sid or not isinstance(sid, str):
                counters["skipped_no_selection_id"] += 1
                continue
            odd = _float_or_none(opt.get("odd"))
            if odd is None or odd <= 1.0:
                counters["skipped_bad_odd"] += 1
                continue
            qp = opt.get("quant_policy") or {}
            authorized = bool(qp.get("bet_authorized"))
            key = (fid, sid)
            tier = tier_by_key.get(key) or ("A" if authorized else "C")
            odd_open_utc = _scalar_str(opt.get("captured_at_utc")) or now_iso
            row = {
                "fixture_id": fid,
                "selection_id": sid,
                "bwin_event_id": bwin_event_id,
                "league_id": league_id,
                "kickoff_utc": kickoff_utc,
                "market_family": opt.get("market_family"),
                "canonical_key": opt.get("canonical_key"),
                "market_header_literal": opt.get("market_header_literal"),
                "selection_literal": opt.get("selection_literal"),
                "odd_open": odd,
                "odd_open_utc": odd_open_utc,
                "odd_last": odd,
                "odd_last_utc": odd_open_utc,
                "p_model_raw": _float_or_none(qp.get("p_model_raw")),
                "p_model_eff": _float_or_none(qp.get("p_model")),
                "p_market_fair_open": _float_or_none(qp.get("p_market_fair")),
                "ev_model": _float_or_none(qp.get("ev_model")),
                "evaluation_lane": _scalar_str(qp.get("evaluation_lane")),
                "bet_authorized": 1 if authorized else 0,
                "stake_pct": _float_or_none(qp.get("raw_kelly_stake_pct") or qp.get("projected_stake_if_starter_pct")),
                "blocking_reasons": json.dumps(qp.get("blocking_reasons") or [], ensure_ascii=False),
                "raw_sample_n": _float_or_none(qp.get("raw_sample_n")),
                "effective_sample_n": _float_or_none(qp.get("effective_sample_n")),
                "calibration_level": _scalar_str(qp.get("calibration_level")),
                "packet_id": packet_id,
                "source_stage": "prepare",
                "tier": tier,
                "plausibility_flag": plausibility_flag(opt, fx.get("football_context")),
                "hours_to_kickoff_open": hours_between(odd_open_utc, kickoff_utc),
            }
            status = store.upsert_lote_observation(db_path, row)
            counters[status] += 1
    return counters


def ingest_lineup_doc(
    doc: dict[str, Any],
    db_path: Path | str,
    *,
    fixture_id: int | None = None,
    bwin_event_id: str | None = None,
    source_path: Path | str | None = None,
    source_sha256: str | None = None,
) -> dict[str, int]:
    """Ingiere un bloque `lineup` (de `lineup_refresh_*.json` o `cierre.json`) en `lineups` y `lineup_players`."""
    fid = _int_or_none(fixture_id if fixture_id is not None else doc.get("fixture_id"))
    if fid is None:
        return {"lineup_upserted": 0, "players_inserted": 0}
    formations = doc.get("formations") or {}
    coaches = doc.get("coaches") or {}

    def _coach_name(val: Any) -> str | None:
        if isinstance(val, dict):
            return val.get("name")
        return str(val) if val else None

    lineup_row = {
        "fixture_id": fid,
        "bwin_event_id": str(bwin_event_id or doc.get("event_id") or "") or None,
        "refreshed_at_utc": _scalar_str(doc.get("refreshed_at_utc")),
        "lineup_status": _scalar_str(doc.get("lineup_status")),
        "confirmed_complete_22": 1 if doc.get("confirmed_complete_22") else 0,
        "home_formation": _scalar_str(formations.get("home")),
        "away_formation": _scalar_str(formations.get("away")),
        "home_coach": _coach_name(coaches.get("home")),
        "away_coach": _coach_name(coaches.get("away")),
        "source_path": str(source_path or doc.get("artifact_path") or "") or None,
        "source_sha256": source_sha256,
    }
    players: list[dict[str, Any]] = []
    for p in doc.get("api_roster") or []:
        name = str(p.get("name") or "").strip()
        if not name:
            continue
        players.append({
            "fixture_id": fid,
            "side": str(p.get("side") or "unknown"),
            "role": str(p.get("role") or "TITULAR"),
            "player_id": _int_or_none(p.get("player_id")),
            "player_name": name,
            "pos": p.get("pos"),
            "grid": p.get("grid"),
            "shirt_number": _int_or_none(p.get("number")),
        })
    return store.upsert_lineup(db_path, lineup_row, players)


def ingest_lineup_file(lineup_path: Path | str, db_path: Path | str) -> dict[str, int]:
    """Lee un `lineup_refresh_*.json` del disco y lo guarda en `lineups` y `lineup_players`."""
    p = Path(lineup_path)
    doc = json.loads(p.read_text(encoding="utf-8"))
    return ingest_lineup_doc(doc, db_path, source_path=p, source_sha256=_sha256_file(p))


def ingest_research_audit_doc(
    audit_doc: dict[str, Any],
    db_path: Path | str,
    *,
    fixture_id: int,
    bwin_event_id: str | None = None,
) -> dict[str, int]:
    """Ingiere las entradas de `auditoria_informes.json` en `research_reports`."""
    counters = {"inserted": 0, "updated": 0}
    for status, key in (("ACCEPTED", "accepted"), ("REJECTED", "rejected"), ("IGNORED", "ignored")):
        for rep in audit_doc.get(key) or []:
            fp = rep.get("path") or ""
            excerpt = None
            if status == "ACCEPTED" and fp and Path(fp).is_file():
                try:
                    excerpt = Path(fp).read_text(encoding="utf-8", errors="replace")[:4000]
                except OSError:
                    excerpt = None
            res = store.upsert_research_report(db_path, {
                "fixture_id": int(fixture_id),
                "bwin_event_id": str(bwin_event_id or "") or None,
                "source": str(rep.get("source_real") or rep.get("source") or "gemini"),
                "audit_status": status,
                "reason": _scalar_str(rep.get("reason")),
                "identity_binding": _scalar_str(rep.get("identity_binding")),
                "cutoff_utc": _scalar_str(rep.get("cutoff_utc")),
                "generated_utc": _scalar_str(rep.get("generated_utc")),
                "timestamp_status": _scalar_str(rep.get("timestamp_status")),
                "citation_count": len(rep.get("citation_urls") or []),
                "has_source_registry": 1 if rep.get("has_source_registry") else 0,
                "file_path": fp,
                "sha256": rep.get("sha256"),
                "excerpt": excerpt,
            })
            counters[res] += 1
    return counters


def ingest_research_audit_file(
    audit_path: Path | str,
    db_path: Path | str,
    *,
    fixture_id: int,
    bwin_event_id: str | None = None,
) -> dict[str, int]:
    """Lee `auditoria_informes.json` del disco y lo guarda en `research_reports`."""
    doc = json.loads(Path(audit_path).read_text(encoding="utf-8"))
    return ingest_research_audit_doc(doc, db_path, fixture_id=fixture_id, bwin_event_id=bwin_event_id)


def ingest_llm_decision_file(
    md_path: Path | str,
    db_path: Path | str,
    *,
    fixture_id: int,
    refresh_id: str,
    offered_selection_ids: set[str] | None = None,
    allocations: list[dict[str, Any]] | None = None,
) -> str:
    """Valida e ingiere un `resultado_cierre_llm.md` en `llm_decisions`."""
    path = Path(md_path)
    text = path.read_text(encoding="utf-8")
    validated = validate_cierre_llm_markdown(
        text,
        offered_selection_ids=offered_selection_ids,
        allocations=allocations,
    )
    block = validated.get("decision_block") or {}
    status = validated.get("status")
    analyst, analyst_origin = analyst_mark.markdown_mark(text)
    return store.upsert_llm_decision(db_path, {
        "fixture_id": int(fixture_id),
        "refresh_id": str(refresh_id),
        "decision": block.get("decision") if status == "OK" else "INVALIDO_FORMATO",
        "selection_id": block.get("selection_id"),
        "stake_pct": _float_or_none(block.get("stake_pct")),
        "ratifies_quant_decision": (
            None if block.get("ratifies_quant_decision") is None
            else int(bool(block.get("ratifies_quant_decision")))
        ),
        "veto_reasons_json": json.dumps(block.get("veto_reasons") or [], ensure_ascii=False),
        "validation_status": status,
        "response_path": str(path),
        "response_sha256": _sha256_file(path),
        # Sin marca queda `no_declarado` (laguna visible en `analysts-report`), nunca NULL.
        "analyst": analyst or analyst_mark.UNDECLARED,
        "analyst_origin": analyst_origin or analyst_mark.ORIGIN_UNDECLARED,
    })


def sync_shortlist_to_db(
    packet: dict[str, Any],
    candidates: list[dict[str, Any]],
    shortlist_path: Path | str | None,
    *,
    db_path: Path | str | None = None,
    root: Path | str | None = None,
    origin: str | None = None,
    cierre_doc: dict[str, Any] | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Inserta o actualiza los candidatos prefinalistas en `shortlist_candidates`."""
    resolved_db = Path(db_path) if db_path is not None else store.default_db_path(root)
    resolved_origin = (origin or infer_shortlist_origin(shortlist_path, candidates)).upper()
    if resolved_origin not in {"PYTHON", "LLM"}:
        resolved_origin = "LLM"

    stamp = now_utc or datetime.now(timezone.utc).isoformat()
    packet_id = str(packet.get("packet_id") or "")
    eval_dir = str(packet.get("eval_dir") or "")
    hour_madrid = str(packet.get("hour_madrid") or "")
    fixtures_by_id = {
        int(fx["fixture_id"]): fx
        for fx in (packet.get("fixtures") or [])
        if fx.get("fixture_id") is not None
    }
    cierre_index = _index_cierre(cierre_doc)
    counters: dict[str, Any] = {"db_path": str(resolved_db), "origin": resolved_origin, "inserted": 0, "updated": 0, "skipped": 0}
    # Quién eligió los prefinalistas (2026-12-14): el motor en el shortlist automático; en el del LLM, la
    # marca grabada en `prefinalistas.json` (`analyst_mark`), o `no_declarado` si falta.
    if resolved_origin == "PYTHON":
        analyst, analyst_origin = analyst_mark.ENGINE, analyst_mark.ORIGIN_ENGINE
    else:
        analyst, analyst_origin = analyst_mark.shortlist_file_mark(shortlist_path)
        analyst = analyst or analyst_mark.UNDECLARED
        analyst_origin = analyst_origin or analyst_mark.ORIGIN_UNDECLARED
    counters["analyst"] = analyst

    for cand in candidates or []:
        fid_raw = cand.get("fixture_id")
        sel_id = str(cand.get("selection_id") or "")
        if fid_raw is None or not sel_id:
            counters["skipped"] += 1
            continue
        fid = int(fid_raw)
        fx = fixtures_by_id.get(fid)
        if not fx:
            counters["skipped"] += 1
            continue
        opt = next(
            (o for o in (fx.get("priced_and_linked_options") or []) if str(o.get("selection_id")) == sel_id),
            None,
        ) or {}

        qd_opt = opt.get("quant_policy") or {}
        me_opt = opt.get("model_evidence") or {}
        odd_initial = _float_or_none(opt.get("odd"))
        min_odd = _float_or_none(cand.get("min_odd"))
        ev_model = _float_or_none(qd_opt.get("ev_model"))
        p_model = _float_or_none(qd_opt.get("p_model") if qd_opt.get("p_model") is not None else me_opt.get("p_model"))

        odd_close = None
        cierre_status = None
        eff_mode = None
        quant_decision = None
        alloc_decision = None
        stake_pct = None

        cierre_entry = cierre_index.get((fid, sel_id))
        if cierre_entry:
            fx_close = cierre_entry["fixture_row"]
            comp_close = cierre_entry["comparison"]
            alloc_close = cierre_entry["allocation"]
            price_block = comp_close.get("price") or {}
            odd_close = _float_or_none(
                price_block.get("odd_after") or alloc_close.get("odd") or comp_close.get("odd_after") or comp_close.get("odd")
            )
            if min_odd is None:
                min_odd = _float_or_none(comp_close.get("min_acceptable_odd"))
            qd_close = comp_close.get("quant_decision") or {}
            if qd_close.get("p_model") is not None:
                p_model = _float_or_none(qd_close.get("p_model"))
            if qd_close.get("ev_model") is not None:
                ev_model = _float_or_none(qd_close.get("ev_model"))
            cierre_status = _scalar_str(fx_close.get("status"))
            eff_mode = _scalar_str(fx_close.get("effective_lineup_mode"))
            quant_decision = _scalar_str(qd_close.get("status") or ("BET_AUTHORIZED" if qd_close.get("bet_authorized") else "NO_BET"))
            alloc_decision = _scalar_str(alloc_close.get("decision"))
            stake_pct = _float_or_none(alloc_close.get("stake_pct_bank"))

        row = {
            "packet_id": packet_id,
            "origin": resolved_origin,
            "fixture_id": fid,
            "selection_id": sel_id,
            "bwin_event_id": str(fx.get("bwin_event_id") or "") or None,
            "eval_dir": eval_dir or None,
            "hour_madrid": hour_madrid or None,
            "kickoff_madrid": fx.get("kickoff_madrid"),
            "competition": (fx.get("football_context") or {}).get("competition"),
            "match_name": f"{fx.get('home', '')} vs {fx.get('away', '')}".strip() or None,
            "role": str(cand.get("role") or "prefinalist").lower(),
            "market_family": opt.get("market_family") or (cierre_entry or {}).get("comparison", {}).get("market_family"),
            "market_header_literal": opt.get("market_header_literal") or (cierre_entry or {}).get("comparison", {}).get("market_header_literal"),
            "selection_literal": opt.get("selection_literal") or (cierre_entry or {}).get("comparison", {}).get("selection_literal"),
            "odd_initial": odd_initial,
            "odd_close": odd_close,
            "min_odd": min_odd,
            "ev_model": ev_model,
            "p_model": p_model,
            "requires_confirmed_xi": 1 if bool(cand.get("requires_confirmed_xi", True)) else 0,
            "case_for": str(cand.get("case_for") or "").strip() or None,
            "lineup_condition": str(cand.get("lineup_condition") or "").strip() or None,
            "cierre_status": cierre_status,
            "effective_lineup_mode": eff_mode,
            "quant_decision": quant_decision,
            "allocation_decision": alloc_decision,
            "stake_pct_bank": stake_pct,
            "source_file": str(shortlist_path) if shortlist_path else None,
            "created_at_utc": stamp,
            "updated_at_utc": stamp,
            "analyst": analyst,
            "analyst_origin": analyst_origin,
            "research_need": _scalar_str(cand.get("research_need")),
            "research_reason": (str(cand.get("research_reason") or "").strip() or None),
        }
        status = store.upsert_shortlist_candidate(resolved_db, row)
        counters[status] += 1

    return counters


def ingest_cierre_doc(
    doc: dict[str, Any],
    db_path: Path | str,
    *,
    source_sha256: str | None = None,
    cierre_dir: Path | None = None,
) -> dict[str, int]:
    """Ingiere todas las comparaciones y artefactos asociados de un `cierre.json`."""
    evaluated = doc.get("evaluated_at_utc")
    counters = {
        "inserted": 0, "updated": 0, "skipped_no_selection_id": 0, "skipped_bad_odd": 0,
        "lineups_upserted": 0, "research_upserted": 0, "llm_decisions_upserted": 0,
    }
    packet_id = str(doc.get("packet_id") or "") or None
    eval_dir = doc.get("eval_dir")
    run_id = Path(str(eval_dir)).name if eval_dir else None
    refresh_id = cierre_dir.name if cierre_dir else str(evaluated or "refresh")
    now_iso = datetime.now(timezone.utc).isoformat()
    fx_rows: list[dict[str, Any]] = []

    for fx in doc.get("fixtures") or []:
        fid_int = _int_or_none(fx.get("fixture_id"))
        if fid_int is not None:
            f_row = _fixture_row_from_dict(fx, run_id=run_id, updated_at_utc=now_iso)
            if f_row:
                fx_rows.append(f_row)
            if fx.get("snapshot") or fx.get("catalog"):
                ingest_catalog_snapshot(
                    fid_int, fx.get("bwin_event_id"), fx.get("snapshot"), fx.get("catalog"),
                    db_path, packet_id=packet_id, stage="refresh", price_status=fx.get("price_status"),
                )
            if isinstance(fx.get("lineup"), dict):
                l_doc = fx["lineup"]
                art = Path(l_doc["artifact_path"]) if l_doc.get("artifact_path") else None
                art_sha = _sha256_file(art) if art and art.is_file() else None
                l_res = ingest_lineup_doc(
                    l_doc, db_path, fixture_id=fid_int, bwin_event_id=fx.get("bwin_event_id"),
                    source_path=art, source_sha256=art_sha,
                )
                counters["lineups_upserted"] += l_res["lineup_upserted"]
            audit_path = ((fx.get("research") or {}).get("audit_path"))
            if audit_path and Path(audit_path).is_file():
                r_res = ingest_research_audit_file(
                    audit_path, db_path, fixture_id=fid_int, bwin_event_id=fx.get("bwin_event_id"),
                )
                counters["research_upserted"] += r_res["inserted"] + r_res["updated"]

        ticket = fx.get("execution_ticket") or {}
        allocs = ticket.get("allocations") or []
        alloc_by_id = {a.get("selection_id"): a for a in allocs if a.get("selection_id")}
        offered_ids = {c.get("selection_id") for c in (fx.get("comparisons") or []) if c.get("selection_id")}
        if cierre_dir and fid_int is not None:
            llm_md = cierre_dir / str(fid_int) / "resultado_cierre_llm.md"
            if llm_md.is_file():
                ingest_llm_decision_file(
                    llm_md, db_path, fixture_id=fid_int, refresh_id=refresh_id,
                    offered_selection_ids=offered_ids, allocations=allocs,
                )
                counters["llm_decisions_upserted"] += 1

        for c in fx.get("comparisons") or []:
            sid = c.get("selection_id")
            if not sid:
                counters["skipped_no_selection_id"] += 1
                continue
            try:
                odd = float(c["odd"])
            except (KeyError, TypeError, ValueError):
                counters["skipped_bad_odd"] += 1
                continue
            qd = c.get("quant_decision") or {}
            p_fair = qd.get("p_market_fair")
            row: dict[str, Any] = {
                "fixture_id": fx.get("fixture_id"),
                "selection_id": sid,
                "bwin_event_id": fx.get("bwin_event_id"),
                "league_id": fx.get("league_id"),
                "kickoff_utc": fx.get("kickoff_utc"),
                "market_family": c.get("market_family"),
                "canonical_key": c.get("canonical_key"),
                "market_header_literal": c.get("market_header_literal"),
                "selection_literal": c.get("selection_literal"),
                "odd_open": odd,
                "odd_open_utc": evaluated,
                "odd_last": odd,
                "odd_last_utc": evaluated,
                "p_model_raw": qd.get("p_model_raw", qd.get("p_model")),
                "p_model_eff": qd.get("p_model"),
                "p_market_fair_open": p_fair,
                "p_market_fair_last": p_fair,
                "p_shadow_local_bias": c.get("p_shadow_local_bias"),
                "ev_model": qd.get("ev_model"),
                "evaluation_lane": qd.get("evaluation_lane"),
                "bet_authorized": 1 if qd.get("bet_authorized") else 0,
                "stake_pct": (alloc_by_id.get(sid) or {}).get("stake_pct_bank", 0.0),
                "source_cierre_sha256": source_sha256,
                "source_stage": "cierre",
            }
            counters[store.upsert_observation(db_path, row)] += 1

    if fx_rows:
        store.upsert_fixtures_batch(db_path, fx_rows)
    return counters


def ingest_cierre_file(cierre_path: Path | str, db_path: Path | str) -> dict[str, int]:
    """Lee un `cierre.json` del disco y lo ingiere en `observations` y tablas asociadas."""
    path = Path(cierre_path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    return ingest_cierre_doc(doc, db_path, source_sha256=_sha256_file(path), cierre_dir=path.parent)


def _map_outcome(sel: dict[str, Any]) -> tuple[int | None, str]:
    if sel.get("status") != "SETTLED":
        return None, "NOT_SUPPORTED"
    outcome = sel.get("outcome")
    if outcome is True:
        return 1, "SETTLED"
    if outcome is False:
        return 0, "SETTLED"
    return None, "VOID"


def ingest_settlement_doc(
    doc: dict[str, Any],
    db_path: Path | str,
    *,
    refresh_id: str | None = None,
) -> dict[str, int]:
    """Ingiere un documento `liquidacion.json` en `observations` y `llm_decisions`."""
    fixture_id = doc.get("fixture_id")
    settled_utc = doc.get("settled_at_utc")
    llm = doc.get("llm_decision") or {}
    block = llm.get("decision_block") if llm.get("status") == "OK" else None
    block = block or {}
    counters = {"settled": 0, "missing_in_ledger": 0, "skipped_no_selection_id": 0}
    for sel in doc.get("selections") or []:
        sid = sel.get("selection_id")
        if not sid:
            counters["skipped_no_selection_id"] += 1
            continue
        result, status = _map_outcome(sel)
        kwargs: dict[str, Any] = {}
        if block and block.get("selection_id") == sid:
            kwargs = {
                "llm_decision": block.get("decision"),
                "llm_stake_pct": block.get("stake_pct"),
                "llm_ratifies": block.get("ratifies_quant_decision"),
            }
        ok = store.set_result(
            db_path, fixture_id, sid,
            result=result, settlement_status=status, settled_utc=settled_utc, **kwargs,
        )
        counters["settled" if ok else "missing_in_ledger"] += 1

    if fixture_id is not None:
        score = doc.get("final_score") or {}
        cierre_p = doc.get("cierre_json_path")
        resolved_refresh = refresh_id or (Path(cierre_p).parent.name if cierre_p else str(settled_utc or "settle"))
        store.upsert_llm_decision(db_path, {
            "fixture_id": int(fixture_id),
            "refresh_id": resolved_refresh,
            "decision": block.get("decision") if block else None,
            "selection_id": block.get("selection_id") if block else None,
            "stake_pct": _float_or_none(block.get("stake_pct")) if block else None,
            "ratifies_quant_decision": (
                None if block.get("ratifies_quant_decision") is None
                else int(bool(block.get("ratifies_quant_decision")))
            ) if block else None,
            "veto_reasons_json": json.dumps(block.get("veto_reasons") or [], ensure_ascii=False) if block else None,
            "validation_status": llm.get("status"),
            "final_hg": _int_or_none(score.get("hg")),
            "final_ag": _int_or_none(score.get("ag")),
            "match_status": score.get("status"),
            "settled_at_utc": settled_utc,
        })
    return counters


def ingest_settlement_file(liquidacion_path: Path | str, db_path: Path | str) -> dict[str, int]:
    """Lee un `liquidacion.json` del disco y lo ingiere en `observations` y `llm_decisions`."""
    p = Path(liquidacion_path)
    doc = json.loads(p.read_text(encoding="utf-8"))
    refresh_id = p.parent.parent.name if p.parent.parent else None
    return ingest_settlement_doc(doc, db_path, refresh_id=refresh_id)


def ingest_all_outputs(scan_root: Path | str, db_path: Path | str, *, matches_root: Path | str | None = None) -> dict[str, Any]:
    """Migra corridas de `outputs/discovery` (o `--eval-dir`) y lineups de `outputs/matches`."""
    root = Path(scan_root)
    totals: dict[str, Any] = {
        "db_path": str(db_path),
        "runs_upserted": 0,
        "fixtures_inserted": 0,
        "fixtures_updated": 0,
        "bwin_snapshots_upserted": 0,
        "bwin_quotes_inserted": 0,
        "lineups_upserted": 0,
        "research_reports_upserted": 0,
        "llm_decisions_upserted": 0,
        "shortlists_files": 0,
        "candidates_inserted": 0,
        "candidates_updated": 0,
        "cierres_files": 0,
        "obs_inserted": 0,
        "obs_updated": 0,
        "lote_obs_inserted": 0,
        "lote_obs_updated": 0,
        "lote_obs_skipped_cierre_protected": 0,
        "settlements_files": 0,
        "settled": 0,
        "missing_in_ledger": 0,
    }
    if root.exists():
        run_dirs = [root] if (root / "fixtures_major.json").is_file() else sorted(
            p.parent for p in root.glob("*/fixtures_major.json")
        )
        for run_dir in run_dirs:
            r_res = ingest_run_metadata(run_dir, db_path)
            totals["runs_upserted"] += r_res["runs_upserted"]
            totals["fixtures_inserted"] += r_res["fixtures_inserted"]
            totals["fixtures_updated"] += r_res["fixtures_updated"]

        for lote_path in sorted(root.rglob("lote.json")):
            packet_dir = lote_path.parent
            packet = _read_json_safe(lote_path)
            if not packet:
                continue
            lote_res = ingest_lote_doc(packet, db_path)
            totals["bwin_snapshots_upserted"] += lote_res["snapshots_upserted"]
            totals["bwin_quotes_inserted"] += lote_res["quotes_inserted"]

            try:
                lote_obs_res = ingest_lote_observations(packet, db_path)
                totals["lote_obs_inserted"] += lote_obs_res["inserted"]
                totals["lote_obs_updated"] += lote_obs_res["updated"]
                totals["lote_obs_skipped_cierre_protected"] += lote_obs_res["skipped_cierre_protected"]
            except Exception as exc:  # pragma: no cover - no debe bloquear la migración
                print(f"[ledger-db] Aviso: no se pudieron registrar observations de {lote_path} ({exc})")

            cierre_paths = sorted(packet_dir.glob("refresh/*/cierre.json"))
            latest_cierre_doc = None
            for cp in cierre_paths:
                c_res = ingest_cierre_file(cp, db_path)
                totals["cierres_files"] += 1
                totals["obs_inserted"] += c_res["inserted"]
                totals["obs_updated"] += c_res["updated"]
                totals["lineups_upserted"] += c_res["lineups_upserted"]
                totals["research_reports_upserted"] += c_res["research_upserted"]
                totals["llm_decisions_upserted"] += c_res["llm_decisions_upserted"]
                latest_cierre_doc = _read_json_safe(cp)

            for sp_name, origin in (("prefinalistas_quant_auto.json", "PYTHON"), ("prefinalistas.json", "LLM")):
                sp = packet_dir / sp_name
                s_doc = _read_json_safe(sp)
                if not s_doc:
                    continue
                res = sync_shortlist_to_db(
                    packet, s_doc.get("candidates") or [], sp,
                    db_path=db_path, origin=origin, cierre_doc=latest_cierre_doc,
                )
                totals["shortlists_files"] += 1
                totals["candidates_inserted"] += res["inserted"]
                totals["candidates_updated"] += res["updated"]

            for liq_path in sorted(packet_dir.glob("refresh/*/*/liquidacion.json")):
                s_res = ingest_settlement_file(liq_path, db_path)
                totals["settlements_files"] += 1
                totals["settled"] += s_res["settled"]
                totals["missing_in_ledger"] += s_res["missing_in_ledger"]

    if matches_root and Path(matches_root).is_dir():
        for lr_path in sorted(Path(matches_root).glob("*/market_phase2/lineup_refresh_*.json")):
            try:
                l_res = ingest_lineup_file(lr_path, db_path)
                totals["lineups_upserted"] += l_res["lineup_upserted"]
            except (OSError, ValueError):
                continue

    return totals
