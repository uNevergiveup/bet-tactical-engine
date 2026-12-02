"""CLI del ledger: ingesta de cierre.json (y, más adelante, liquidaciones e informes).

Uso: .venv/bin/python tools/ledger_cli.py {ingest-cierre|ingest-settlement} ... [--db RUTA]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bet_engine.ledger import metrics, store  # noqa: E402


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ingest_cierre(cierre_path: Path | str, db_path: Path | str) -> dict[str, int]:
    """Ingiere todas las comparaciones de un cierre.json en el ledger. Devuelve contadores."""
    cierre_path = Path(cierre_path)
    doc = json.loads(cierre_path.read_text(encoding="utf-8"))
    sha = _sha256_file(cierre_path)
    evaluated = doc.get("evaluated_at_utc")
    counters = {"inserted": 0, "updated": 0, "skipped_no_selection_id": 0, "skipped_bad_odd": 0}
    for fx in doc.get("fixtures") or []:
        ticket = fx.get("execution_ticket") or {}
        alloc_by_id = {a.get("selection_id"): a for a in ticket.get("allocations") or [] if a.get("selection_id")}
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
                "source_cierre_sha256": sha,
            }
            counters[store.upsert_observation(db_path, row)] += 1
    return counters


def _map_outcome(sel: dict[str, Any]) -> tuple[int | None, str]:
    """Mapea un registro de `settle_selection_record` (claves `status` y `outcome`) a
    (result, settlement_status): ganada=1, perdida=0, PUSH=None/VOID, NOT_SUPPORTED=None."""
    if sel.get("status") != "SETTLED":
        return None, "NOT_SUPPORTED"
    outcome = sel.get("outcome")
    if outcome is True:
        return 1, "SETTLED"
    if outcome is False:
        return 0, "SETTLED"
    return None, "VOID"


def ingest_settlement(liquidacion_path: Path | str, db_path: Path | str) -> dict[str, int]:
    """Ingiere un liquidacion.json (esquema 1.1-hour-batch-settlement) en el ledger."""
    doc = json.loads(Path(liquidacion_path).read_text(encoding="utf-8"))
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
        ok = store.set_result(db_path, fixture_id, sid, result=result, settlement_status=status,
                              settled_utc=settled_utc, **kwargs)
        counters["settled" if ok else "missing_in_ledger"] += 1
    return counters


def build_report(db_path: Path | str, *, min_n: int = 30) -> dict[str, Any]:
    """Informe modelo vs mercado, CLV y ROI, por `market_family` y total."""
    rows = store.fetch_rows(db_path)
    by_family: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_family.setdefault(r.get("market_family") or "DESCONOCIDA", []).append(r)
    return {
        "schema_version": store.SCHEMA_VERSION,
        "min_n": min_n,
        "total": metrics.summarize(rows, min_n=min_n),
        "by_market_family": {fam: metrics.summarize(rs, min_n=min_n) for fam, rs in sorted(by_family.items())},
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ledger de selecciones (modelo vs mercado)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("ingest-cierre", help="Ingiere un cierre.json")
    p.add_argument("--cierre-json", type=Path, required=True)
    p.add_argument("--db", type=Path, default=None)
    q = sub.add_parser("ingest-settlement", help="Ingiere un liquidacion.json")
    q.add_argument("--liquidacion-json", type=Path, required=True)
    q.add_argument("--db", type=Path, default=None)
    r = sub.add_parser("report", help="Informe modelo vs mercado, CLV y ROI")
    r.add_argument("--db", type=Path, default=None)
    r.add_argument("--min-n", type=int, default=30)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    db = args.db if args.db is not None else store.default_db_path()
    if args.command == "ingest-cierre":
        print(json.dumps(ingest_cierre(args.cierre_json, db), ensure_ascii=False))
        return 0
    if args.command == "ingest-settlement":
        print(json.dumps(ingest_settlement(args.liquidacion_json, db), ensure_ascii=False))
        return 0
    if args.command == "report":
        print(json.dumps(build_report(db, min_n=args.min_n), ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
