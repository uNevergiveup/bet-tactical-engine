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

from bet_engine.ledger import store
from bet_engine.ledger.sync import _map_outcome
from bet_engine.markets.goal_grid_settlement import NOT_SUPPORTED, PUSH, settle_goal_grid_selection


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


def _find_final_score(outputs_root: Path, fixture_id: int) -> dict[str, int] | None:
    """Busca un `liquidacion.json` ya escrito para `fixture_id`. Solo lectura, sin red."""
    if not outputs_root.is_dir():
        return None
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


def settle_paper_observations(
    db_path: Path | str,
    *,
    now_utc: str | None = None,
    min_hours_after_kickoff: int = 3,
    outputs_root: Path | str | None = None,
) -> dict[str, int]:
    """Liquida contra marcadores ya conocidos localmente (nunca de red) las observaciones del
    ledger con `result IS NULL` y `settlement_status` no terminal cuyo kickoff + holgura ya
    pasó. Idempotente: una fila ya liquidada (`result` o `settlement_status` no NULL) no vuelve
    a tocarse. Devuelve conteos `settled` (1/0), `void` (PUSH/empate en DNB...), `not_supported`
    (familia/clave sin cobertura en `settle_goal_grid_selection`), `sin_marcador` (no hay
    `liquidacion.json` local para ese fixture) y `too_early` (kickoff + holgura aún no pasa).
    """
    root = Path(outputs_root) if outputs_root is not None else _default_outputs_root()
    now = _parse_iso(now_utc) or datetime.now(timezone.utc)
    counters = {"settled": 0, "void": 0, "not_supported": 0, "sin_marcador": 0, "too_early": 0}
    score_cache: dict[int, dict[str, int] | None] = {}

    rows = store.fetch_rows(db_path, "result IS NULL AND (settlement_status IS NULL OR settlement_status = '')")
    for row in rows:
        kickoff = _parse_iso(row.get("kickoff_utc"))
        if kickoff is None or now < kickoff + timedelta(hours=min_hours_after_kickoff):
            counters["too_early"] += 1
            continue
        fid = row["fixture_id"]
        if fid not in score_cache:
            score_cache[fid] = _find_final_score(root, fid)
        score = score_cache[fid]
        if score is None:
            counters["sin_marcador"] += 1
            continue

        outcome = settle_goal_grid_selection(
            row.get("market_family"), row.get("canonical_key"), hg=score["hg"], ag=score["ag"]
        )
        sel = {"status": "SETTLED" if outcome in (True, False, PUSH) else NOT_SUPPORTED, "outcome": outcome}
        result, status = _map_outcome(sel)
        store.set_result(db_path, fid, row["selection_id"], result=result,
                          settlement_status=status, settled_utc=now.isoformat())
        if status == "SETTLED":
            counters["settled"] += 1
        elif status == "VOID":
            counters["void"] += 1
        else:
            counters["not_supported"] += 1
    return counters
