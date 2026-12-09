"""Generador de dossier compacto pre-verificado (`brief_cierre.json`) y auditor
de atribuciones de jugadores para el cierre PREMATCH de lotes horarios.

Objetivo:
1. Auditar `watch_players` y menciones en `case_for` / `lineup_condition` contra
   las plantillas reales (`home` vs `away`, `TITULAR` vs `SUPLENTE`), detectando
   errores de atribución de club (ej. citar a un jugador local como parte del eje
   visitante) y argumentos invalidados por suplencias al publicarse el XI.
2. Entregar al LLM un único `brief_cierre.json` compacto (~10–15 KB), libre de
   fugas de veredictos financieros (`execution_ticket` / `quant_decision`), con
   hashes verificados, políticas de liquidación Bwin/Opta, señales tácticas del
   partido, muestra enriquecida del prefinalista y tablero post-XI de pivotes
   (líneas colectivas principales + cuotas/muestras de los 22 titulares).
"""

from __future__ import annotations

import html
import re
from typing import Any

from bet_engine.context.evidence_aggregator import _norm_name

_STOP_TEAM_TOKENS = frozenset({
    "fc", "cf", "sc", "ac", "cd", "ud", "sd", "rc", "rcd", "ca",
    "club", "city", "town", "united", "athletic", "atletico", "real",
    "sporting", "deportivo", "de", "la", "el", "los", "las", "the",
})

_KEY_COLLECTIVE_FAMILIES = frozenset({
    "1X2",
    "DNB",
    "BTTS",
    "GOALS_FT",
    "CORNERS_TOTAL",
    "CARDS_TOTAL",
    "CARDS_BOTH_TEAMS",
    "CARDS_MOST",
    "ON_TARGET_COLLECTIVE",
})

_KEY_COLLECTIVE_LINES: dict[str, set[str]] = {
    "GOALS_FT": {"1.5", "2.5", "3.5"},
    "CORNERS_TOTAL": {"8.5", "9.5", "10.5"},
    "CARDS_TOTAL": {"3.5", "4.5", "5.5"},
    "ON_TARGET_COLLECTIVE": {"7.5", "8.5", "9.5", "8", "9", "10"},
}

_STARTER_PROP_FAMILIES = frozenset({
    "PLAYER_FOULS_COMMITTED",
    "PLAYER_SHOTS",
    "PLAYER_ON_TARGET",
    "PLAYER_ASSISTS",
    "PLAYER_GOAL_OR_ASSIST",
    "PLAYER_SCORER",
    "PLAYER_CARDS",
})


def _clean_name(value: Any) -> str:
    return html.unescape(str(value or "")).strip()


def _tokens(value: Any) -> list[str]:
    return re.findall(r"[a-z0-9]+", _norm_name(_clean_name(value)))


def _team_markers(team_name: str | None, side: str) -> set[str]:
    base = {"local", "locales", "anfitrion"} if side == "home" else {"visitante", "visitantes"}
    toks = {t for t in _tokens(team_name) if len(t) >= 4 and t not in _STOP_TEAM_TOKENS}
    return base | toks


def _names_match(tokens_a: list[str], tokens_b: list[str]) -> bool:
    if not tokens_a or not tokens_b:
        return False
    if len(tokens_a) >= 2 and tokens_a == tokens_b:
        return True
    if (
        len(tokens_a) == len(tokens_b)
        and len(tokens_a) >= 2
        and tokens_a[1:] == tokens_b[1:]
        and tokens_a[0][0] == tokens_b[0][0]
        and min(len(tokens_a[0]), len(tokens_b[0])) == 1
    ):
        return True
    return False


def build_player_directory(
    *,
    home_name: str,
    away_name: str,
    api_roster: list[dict[str, Any]] | None = None,
    linked_options: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Unifica identidad de jugadores (`home`/`away`, `TITULAR`/`SUPLENTE`) entre XI y lote."""
    by_key: dict[tuple[str, Any], dict[str, Any]] = {}

    for p in api_roster or []:
        side = str(p.get("side") or "")
        if side not in {"home", "away"}:
            continue
        pid = p.get("player_id")
        clean = _clean_name(p.get("name"))
        if not clean:
            continue
        key = (side, pid if isinstance(pid, int) else _norm_name(clean))
        by_key[key] = {
            "player_id": pid if isinstance(pid, int) else None,
            "name": clean,
            "full_name": clean,
            "side": side,
            "club": home_name if side == "home" else away_name,
            "role": p.get("role") or "DESCONOCIDO",
            "pos": p.get("pos"),
            "grid": p.get("grid"),
            "number": p.get("number"),
            "aliases": {clean},
        }

    for opt in linked_options or []:
        pev = opt.get("player_evidence")
        if not isinstance(pev, dict):
            continue
        side = str(pev.get("side") or "")
        pid = pev.get("player_id")
        full = _clean_name(opt.get("selection_literal") or opt.get("target_entity"))
        if side not in {"home", "away"} or not full:
            continue
        key = (side, pid if isinstance(pid, int) else _norm_name(full))
        if key in by_key:
            by_key[key]["full_name"] = full
            by_key[key]["aliases"].add(full)
        else:
            # Intentar reconciliar por inicial + apellido si el XI no trajo ID
            full_toks = _tokens(full)
            matched_existing = None
            for existing in by_key.values():
                if existing["side"] == side and _names_match(full_toks, _tokens(existing["name"])):
                    matched_existing = existing
                    break
            if matched_existing is not None:
                matched_existing["full_name"] = full
                matched_existing["aliases"].add(full)
                if matched_existing["player_id"] is None and isinstance(pid, int):
                    matched_existing["player_id"] = pid
            else:
                by_key[key] = {
                    "player_id": pid if isinstance(pid, int) else None,
                    "name": full,
                    "full_name": full,
                    "side": side,
                    "club": home_name if side == "home" else away_name,
                    "role": "NO_EN_CONVOCATORIA" if api_roster else "XI_PENDIENTE",
                    "pos": None,
                    "grid": None,
                    "number": None,
                    "aliases": {full},
                }

    records = list(by_key.values())
    token_owners: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        seen_toks: set[str] = set()
        for alias in rec["aliases"]:
            toks = _tokens(alias)
            if toks:
                last = toks[-1]
                if len(last) >= 4:
                    seen_toks.add(last)
            for tok in toks:
                if len(tok) >= 5:
                    seen_toks.add(tok)
        for tok in seen_toks:
            token_owners.setdefault(tok, []).append(rec)

    unique_tokens = {
        tok: owners[0]
        for tok, owners in token_owners.items()
        if len(owners) == 1
    }
    return {"records": records, "unique_tokens": unique_tokens}


def _resolve_player_query(query: str, directory: dict[str, Any]) -> dict[str, Any] | None:
    q_clean = _clean_name(query)
    if not q_clean:
        return None
    records = directory["records"]
    if q_clean.isdecimal():
        hits = [r for r in records if str(r.get("player_id")) == q_clean]
        return hits[0] if len(hits) == 1 else None

    q_toks = _tokens(q_clean)
    if not q_toks:
        return None
    hits = []
    for rec in records:
        if any(_names_match(q_toks, _tokens(alias)) for alias in rec["aliases"]):
            hits.append(rec)
    if len(hits) == 1:
        return hits[0]
    if len(q_toks) == 1 and q_toks[0] in directory["unique_tokens"]:
        return directory["unique_tokens"][q_toks[0]]
    return None


def _public_player_ref(rec: dict[str, Any]) -> dict[str, Any]:
    out = {
        "player_id": rec.get("player_id"),
        "name": rec.get("full_name") or rec.get("name"),
        "side": rec.get("side"),
        "club": rec.get("club"),
        "role": rec.get("role"),
    }
    if rec.get("pos"):
        out["pos"] = rec["pos"]
    if rec.get("grid"):
        out["grid"] = rec["grid"]
    return out


def audit_prefinalist_player_attributions(
    *,
    item: dict[str, Any],
    home_name: str,
    away_name: str,
    api_roster: list[dict[str, Any]] | None = None,
    linked_options: list[dict[str, Any]] | None = None,
    target_player_id: int | None = None,
) -> dict[str, Any]:
    """Detecta errores de atribución local/visitante y piezas citadas que quedaron suplentes."""
    directory = build_player_directory(
        home_name=home_name,
        away_name=away_name,
        api_roster=api_roster,
        linked_options=linked_options,
    )
    watch_resolved = []
    for wp in item.get("watch_players") or []:
        rec = _resolve_player_query(wp, directory)
        if rec is not None:
            watch_resolved.append({"query": wp, **_public_player_ref(rec)})
        else:
            watch_resolved.append({"query": wp, "role": "NO_RESUELTO"})

    combined_text = f"{item.get('case_for') or ''}\n{item.get('lineup_condition') or ''}"
    norm_full_text = f" {_norm_name(combined_text)} "

    cited_map: dict[tuple[Any, Any], dict[str, Any]] = {}
    for rec in directory["records"]:
        key = (rec["side"], rec.get("player_id") or rec["name"])
        matched = False
        for alias in rec["aliases"]:
            a_norm = _norm_name(alias)
            if len(a_norm) >= 4 and f" {a_norm} " in norm_full_text:
                matched = True
                break
        if not matched:
            for tok, owner in directory["unique_tokens"].items():
                if owner is rec and f" {tok} " in norm_full_text:
                    matched = True
                    break
        if matched:
            cited_map[key] = rec

    cited_players = [_public_player_ref(r) for r in cited_map.values()]
    benched_support = [
        f"{r['name']} ({r['club']}/{r['side']}: {r['role']})"
        for r in cited_players
        if r.get("role") in {"SUPLENTE", "NO_EN_CONVOCATORIA"}
        and (target_player_id is None or r.get("player_id") != target_player_id)
    ]

    # Detección por frase de atribución errónea de club (ej. jugador local citado dentro del eje visitante)
    home_mk = _team_markers(home_name, "home")
    away_mk = _team_markers(away_name, "away")
    club_warnings: list[str] = []
    sentences = [s.strip() for s in re.split(r"(?<=[.!?;])\s+|\n+", str(item.get("case_for") or "")) if s.strip()]
    for sent in sentences:
        sent_toks = set(_tokens(sent))
        has_home = bool(sent_toks & home_mk)
        has_away = bool(sent_toks & away_mk)
        if has_home == has_away:
            continue
        framed_side = "home" if has_home else "away"
        framed_club = home_name if framed_side == "home" else away_name
        for rec in cited_map.values():
            if rec["side"] == framed_side:
                continue
            # Comprobar si este jugador aparece citado específicamente en esta frase
            in_sent = any(_norm_name(a) in _norm_name(sent) for a in rec["aliases"] if len(_norm_name(a)) >= 4)
            if not in_sent:
                in_sent = any(
                    tok in sent_toks
                    for tok, owner in directory["unique_tokens"].items()
                    if owner is rec
                )
            if in_sent:
                msg = (
                    f"CLUB_ATTRIBUTION_WARNING: '{rec['full_name']}' pertenece a {rec['club']} ({rec['side']}), "
                    f"pero aparece citado en una frase enmarcada exclusivamente en el bando {framed_side} ({framed_club})."
                )
                if msg not in club_warnings:
                    club_warnings.append(msg)

    return {
        "watch_players_resolved": watch_resolved,
        "cited_players_in_thesis": cited_players,
        "benched_or_absent_support_players": benched_support,
        "club_attribution_warnings": club_warnings,
    }


def _descriptive_window_summary(player_evidence: dict[str, Any] | None, odd_after: str | None) -> dict[str, Any] | None:
    if not isinstance(player_evidence, dict):
        return None
    sample = list(player_evidence.get("sample") or [])
    thresh = int(player_evidence.get("threshold_at_least") or 1)
    starters = [g for g in sample if g.get("role") == "STARTER"]
    base = starters if len(starters) >= 3 else sample
    if not base:
        return None

    def _win(rows: list[dict[str, Any]]) -> dict[str, Any]:
        mins = sum(float(g.get("minutes") or 0) for g in rows)
        vals = sum(float(g.get("value") or 0) for g in rows)
        hits = sum(1 for g in rows if float(g.get("value") or 0) >= thresh)
        return {
            "n": len(rows),
            "hits": hits,
            "hit_rate_raw": round(hits / len(rows), 3) if rows else None,
            "minutes": round(mins, 1),
            "rate_per90": round((vals / mins) * 90.0, 3) if mins > 0 else 0.0,
        }

    out: dict[str, Any] = {"full_sample": _win(base)}
    for k in (5, 3):
        if len(base) >= k:
            out[f"last_{k}"] = _win(base[:k])
    home_rows = [g for g in base if g.get("venue") == "home"]
    away_rows = [g for g in base if g.get("venue") == "away"]
    if home_rows:
        out["home_only"] = _win(home_rows)
    if away_rows:
        out["away_only"] = _win(away_rows)
    try:
        odd_f = float(odd_after) if odd_after is not None else None
        if odd_f and odd_f > 1.0:
            out["break_even_1_over_odd"] = round(1.0 / odd_f, 4)
    except ValueError:
        pass
    return out


def _extract_unique_team_signals(packet_fixture: dict[str, Any] | None) -> list[dict[str, Any]]:
    seen: set[tuple[Any, Any]] = set()
    signals: list[dict[str, Any]] = []
    for opt in (packet_fixture or {}).get("priced_and_linked_options") or []:
        for sig in opt.get("signals") or []:
            # El paquete hour_batches enlaza señales con {side, production, concession, relation};
            # el motor táctico usa {team_side, own, opponent_conceded, status}. Se aceptan ambas.
            side = sig.get("team_side") or sig.get("side")
            own = sig.get("own") or sig.get("production") or {}
            con = sig.get("opponent_conceded") or sig.get("concession") or {}
            key = (side, sig.get("metric"))
            if key in seen or not sig.get("metric") or side not in {"home", "away"}:
                continue
            if own.get("n") is None and con.get("n") is None:
                continue
            seen.add(key)
            signals.append({
                "team_side": side,
                "metric": sig.get("metric"),
                "status": sig.get("status"),
                "relation": sig.get("relation"),
                "own": {
                    "n": own.get("n"),
                    "mean": own.get("mean"),
                    "venue": own.get("venue"),
                    "recent_mean": (own.get("recent") or {}).get("mean") if isinstance(own.get("recent"), dict) else None,
                },
                "opponent_conceded": {
                    "n": con.get("n"),
                    "mean": con.get("mean"),
                    "venue": con.get("venue"),
                },
            })
    return signals[:14]


def _build_collective_key_lines(catalog_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for entry in catalog_entries:
        if entry.get("odd") is None or entry.get("temporal_scope") != "FT":
            continue
        fam = str(entry.get("market_family") or "")
        if fam not in _KEY_COLLECTIVE_FAMILIES:
            continue
        allowed_lines = _KEY_COLLECTIVE_LINES.get(fam)
        if allowed_lines is not None and str(entry.get("line") or "") not in allowed_lines:
            continue
        rows.append({
            "selection_id": entry.get("selection_id"),
            "market_family": fam,
            "market_header_literal": entry.get("market_header_literal"),
            "selection_literal": entry.get("selection_literal"),
            "line": entry.get("line"),
            "odd": entry.get("odd"),
            "settlement_status": entry.get("settlement_status"),
            "settlement_provider": entry.get("settlement_provider"),
        })
    return rows[:48]


def _build_confirmed_starters_prop_board(
    *,
    api_roster: list[dict[str, Any]],
    catalog_entries: list[dict[str, Any]],
    linked_options: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    starters = [p for p in api_roster if p.get("role") == "TITULAR" and p.get("pos") != "G"]
    if not starters:
        return []

    # Índice de muestras históricas por (side, player_id, family, line)
    hist_by_player_fam: dict[tuple[Any, str, str], dict[str, Any]] = {}
    for opt in linked_options:
        pev = opt.get("player_evidence")
        if not isinstance(pev, dict):
            continue
        pid = pev.get("player_id")
        fam = str(opt.get("market_family") or "")
        line = str(opt.get("line") or pev.get("threshold_at_least") or "")
        if pid and fam:
            sample = list(pev.get("sample") or [])
            thresh = int(pev.get("threshold_at_least") or 1)
            u5 = sample[:5]
            hist_by_player_fam[(pid, fam, line)] = {
                "n_valid": pev.get("n_valid"),
                "hits": pev.get("hits"),
                "valid_minutes": pev.get("valid_minutes"),
                "last_5_hits": f"{sum(1 for g in u5 if float(g.get('value') or 0) >= thresh)}/{len(u5)}" if u5 else None,
            }

    prop_entries = [
        e for e in catalog_entries
        if e.get("odd") is not None
        and e.get("temporal_scope") == "FT"
        and e.get("market_family") in _STARTER_PROP_FAMILIES
        and 1.40 <= float(e.get("odd") or 99.0) <= 4.25
    ]
    board = []
    for st in starters:
        st_toks = _tokens(st.get("name"))
        pid = st.get("player_id")
        offers = []
        full_literal = None
        for entry in prop_entries:
            if _names_match(st_toks, _tokens(entry.get("selection_literal"))):
                full_literal = full_literal or entry.get("selection_literal")
                fam = str(entry.get("market_family"))
                line = str(entry.get("line") or "1")
                offer_row: dict[str, Any] = {
                    "id": entry.get("selection_id"),
                    "family": fam,
                    "line": f"{line}+",
                    "odd": entry.get("odd"),
                }
                hist = hist_by_player_fam.get((pid, fam, line))
                if hist:
                    offer_row["hist"] = f"{hist['hits']}/{hist['n_valid']} (u5:{hist['last_5_hits']})"
                offers.append(offer_row)
        if offers:
            board.append({
                "player_id": pid,
                "name": _clean_name(st.get("name")),
                "bwin_selection_literal": full_literal,
                "side": st.get("side"),
                "pos": st.get("pos"),
                "grid": st.get("grid"),
                "offers": offers,
            })
    return board


def build_closing_brief(
    *,
    fixture_row: dict[str, Any],
    packet_fixture: dict[str, Any] | None,
    catalog_doc: dict[str, Any] | None,
    research_audit: dict[str, Any] | None,
    fallback_snapshot: dict[str, Any] | None = None,
    fallback_catalog_doc: dict[str, Any] | None = None,
    initial_candidates: list[dict[str, Any]] | None = None,
    fallback_catalog_path: str | None = None,
) -> dict[str, Any]:
    """Construye `brief_cierre.json` compacto y sin sesgo de anclaje financiero.

    Si el refresco terminó antes de capturar precio (p. ej. MODEL_LEAD_BELOW_*), el brief
    se rellena con el snapshot/catálogo del paquete inicial y los prefinalistas de la
    shortlist, siempre marcados como `INITIAL_PACKET_FALLBACK` (no son precio de cierre).
    """
    home_name = str(fixture_row.get("home") or (packet_fixture or {}).get("home") or "Home")
    away_name = str(fixture_row.get("away") or (packet_fixture or {}).get("away") or "Away")
    lineup = fixture_row.get("lineup") or {}
    api_roster = lineup.get("api_roster") or []
    linked_options = (packet_fixture or {}).get("priced_and_linked_options") or []
    cat_entries = (catalog_doc or {}).get("entries") or []

    # Recuperar entrenadores desde el XI API o desde el historial reciente de jugadores
    coaches = dict(lineup.get("coaches") or {})
    for opt in linked_options:
        pev = opt.get("player_evidence") or {}
        side = pev.get("side")
        if side in {"home", "away"} and side not in coaches and pev.get("recent_coach_in_sample"):
            coaches[side] = {"name": pev["recent_coach_in_sample"], "source": "HISTORICAL_SAMPLE"}

    prefinalists = []
    comparisons = fixture_row.get("comparisons") or []
    prefinalist_source = "REFRESH_COMPARISONS" if comparisons else None
    if not comparisons and initial_candidates:
        comparisons = initial_candidates
        prefinalist_source = "INITIAL_PACKET_FALLBACK"
    for comp in comparisons:
        pev = comp.get("player_evidence")
        target_pid = pev.get("player_id") if isinstance(pev, dict) else None
        p_audit = comp.get("prefinalist_audit") or audit_prefinalist_player_attributions(
            item=comp,
            home_name=home_name,
            away_name=away_name,
            api_roster=api_roster,
            linked_options=linked_options,
            target_player_id=target_pid,
        )
        odd_after = (comp.get("price") or {}).get("odd_after")
        prefinalists.append({
            "selection_id": comp.get("selection_id"),
            "role": comp.get("role"),
            "market_header_literal": comp.get("market_header_literal"),
            "selection_literal": comp.get("selection_literal"),
            "settlement_status": comp.get("settlement_status"),
            "min_acceptable_odd": comp.get("min_acceptable_odd"),
            "price": comp.get("price"),
            "case_for": comp.get("case_for"),
            "lineup_condition": comp.get("lineup_condition"),
            "prefinalist_audit": p_audit,
            "player_lineup_context": comp.get("player_lineup_context"),
            "window_summary_descriptive": _descriptive_window_summary(pev, odd_after),
            "player_evidence": pev,
        })

    snap = fixture_row.get("snapshot") or {}
    snapshot_source = "REFRESH" if snap.get("path") else None
    if not snap.get("path") and fallback_snapshot and fallback_snapshot.get("path"):
        snap = fallback_snapshot
        snapshot_source = "INITIAL_PACKET_FALLBACK"
    catalog_source = "REFRESH" if catalog_doc else None
    if not catalog_doc and fallback_catalog_doc:
        catalog_doc = fallback_catalog_doc
        catalog_source = "INITIAL_PACKET_FALLBACK"
        cat_entries = (catalog_doc or {}).get("entries") or []
    res_aud = research_audit or {}
    return {
        "schema_version": "1.0-closing-brief",
        "anchoring_guard": "FREE_OF_SHADOW_AND_EXECUTION_TICKET_VERDICTS",
        "integrity": {
            "fixture_id": fixture_row.get("fixture_id"),
            "bwin_event_id": fixture_row.get("bwin_event_id"),
            "home": home_name,
            "away": away_name,
            "home_id": lineup.get("home_id") or fixture_row.get("home_id"),
            "away_id": lineup.get("away_id") or fixture_row.get("away_id"),
            "league": fixture_row.get("league") or ((packet_fixture or {}).get("football_context") or {}).get("competition"),
            "country": fixture_row.get("country"),
            "kickoff_utc": fixture_row.get("kickoff_utc"),
            "kickoff_madrid": fixture_row.get("kickoff_madrid"),
            "operational_status": fixture_row.get("status"),
            "effective_lineup_mode": fixture_row.get("effective_lineup_mode"),
            "snapshot_verified": {
                "source": snapshot_source,
                "path": snap.get("path"),
                "sha256": snap.get("sha256"),
                "manifest_hash_verified": snap.get("manifest_hash_verified"),
                "file_hash_verified_at_refresh": snap.get("file_hash_verified_at_refresh"),
                "captured_at_utc": snap.get("captured_at_utc"),
                "price_status": fixture_row.get("price_status"),
                "price_age_minutes_at_review": fixture_row.get("price_age_minutes_at_review"),
            },
            "lineup_verified": {
                "status": lineup.get("lineup_status") or "SIN_XI",
                "confirmed_complete_22": bool(lineup.get("confirmed_complete_22")),
                "official_source_tier": (lineup.get("lineup_evaluation") or {}).get("official_source_tier"),
                "source_sha256": (lineup.get("source_api") or {}).get("sha256"),
                "formations": lineup.get("formations") or {},
                "coaches": coaches,
            },
        },
        "settlement_policies": (catalog_doc or {}).get("settlement_policies") or {},
        "catalog_inventory": {
            "source": catalog_source,
            "path": fixture_row.get("catalog") if catalog_source == "REFRESH" else fallback_catalog_path,
            "total_selections": (catalog_doc or {}).get("total_selections"),
            "counts_by_commercial_coverage": (catalog_doc or {}).get("counts_by_commercial_coverage") or {},
            "counts_by_family": (catalog_doc or {}).get("counts_by_family") or {},
            "capture_gaps": ((catalog_doc or {}).get("capture_coverage") or {}).get("gaps") or {},
        },
        "tactical_context": {
            "football_context": (packet_fixture or {}).get("football_context") or {},
            "contradictions": (packet_fixture or {}).get("contradictions") or [],
            "team_signals_descriptive": _extract_unique_team_signals(packet_fixture),
        },
        "external_research": {
            "accepted": len(res_aud.get("accepted") or []),
            "rejected": len(res_aud.get("rejected") or []),
            "ignored": len(res_aud.get("ignored") or []),
            "warnings": res_aud.get("warnings") or [],
            "contradictions": res_aud.get("contradictions") or [],
            "repeated_sources": res_aud.get("repeated_sources") or [],
            "accepted_reports": [
                {
                    "source": r.get("source"),
                    "path": r.get("path"),
                    "sha256": r.get("sha256"),
                    "timestamp_status": r.get("timestamp_status"),
                    "timestamp_provenance": r.get("timestamp_provenance"),
                    "citation_urls_count": len(r.get("citation_urls") or []),
                    "lineups": r.get("lineups") or {},
                }
                for r in (res_aud.get("accepted") or [])
            ],
        },
        # 2026-12-09 (post-mortem Betis–Como): lateral contra extremo con el XI confirmado y perfil
        # del árbitro con la caché local. Muestra descriptiva; el factor del duelo solo entra en el
        # número del motor si `config/player_props.json` → `duel` tiene `beta`.
        "wing_duels": fixture_row.get("wing_duels"),
        "referee_profile": fixture_row.get("referee_profile"),
        "prefinalist_dossier_source": prefinalist_source,
        "prefinalist_independent_dossier": prefinalists,
        "post_xi_pivot_board": {
            "catalog_source": catalog_source,
            "collective_key_lines": _build_collective_key_lines(cat_entries),
            "confirmed_starters_prop_board": _build_confirmed_starters_prop_board(
                api_roster=api_roster,
                catalog_entries=cat_entries,
                linked_options=linked_options,
            ),
        },
    }
