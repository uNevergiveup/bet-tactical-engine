"""Bloque de decisión estructurado y verificable por máquina al final de
`resultado_cierre_llm.md` (auditoría hour_batches 2026-12-02, hallazgo 10).

De 12 `resultado_cierre_llm.md` reales, solo 2 tenían un patrón de decisión reconocible
por regex simple sobre el encabezado "## DECISIÓN" en Markdown libre; el resto variaba de
formato. Sin un bloque parseable no se puede auditar si los vetos del LLM mejoran o
empeoran los resultados frente a `quant_decision`.

Este módulo valida (no genera) el bloque JSON mínimo que CLAUDE.md §4 exige al final del
documento:

    {"decision": "PICK|PICK_TACTICO_PROP|SOLO_CANDIDATO_EXPLORATORIO|NO_BET",
     "selection_id": "...", "stake_pct": 0.0, "veto_reasons": [...],
     "ratifies_quant_decision": true|false}

`selection_id` puede ser `null` (o "") SOLO en NO_BET/SOLO_CANDIDATO_EXPLORATORIO cuando el
veto es global al partido (varios candidatos, ninguno elegido en particular); PICK y
PICK_TACTICO_PROP siempre actúan sobre una selección concreta y la exigen.
"""

from __future__ import annotations

import json
import re
from typing import Any

DECISION_VALUES = frozenset({"PICK", "PICK_TACTICO_PROP", "SOLO_CANDIDATO_EXPLORATORIO", "NO_BET"})
ZERO_STAKE_DECISIONS = frozenset({"SOLO_CANDIDATO_EXPLORATORIO", "NO_BET"})
# Mismo tope que MAX_SINGLE_STAKE_PCT en bet_engine/markets/staking_and_policy.py.
MAX_STAKE_PCT = 2.00
REQUIRED_KEYS = frozenset({"decision", "selection_id", "stake_pct", "veto_reasons", "ratifies_quant_decision"})

_JSON_FENCE_RE = re.compile(r"```json\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)


def extract_decision_block(markdown_text: str) -> dict[str, Any] | None:
    """Devuelve el último bloque ```json ... ``` del documento como dict, o None si no hay
    ninguno o no es JSON válido. El bloque de decisión va al final por convención."""
    if not markdown_text:
        return None
    matches = _JSON_FENCE_RE.findall(markdown_text)
    if not matches:
        return None
    try:
        doc = json.loads(matches[-1])
    except (ValueError, TypeError):
        return None
    return doc if isinstance(doc, dict) else None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_decision_block(
    block: Any,
    *,
    offered_selection_ids: set[str] | frozenset[str] | None = None,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Valida el bloque de decisión contra el esquema mínimo de CLAUDE.md §4.

    Devuelve (valido, motivo_si_invalido, bloque_normalizado_si_valido).
    `offered_selection_ids`, si se pasa, exige que `selection_id` sea uno de los ofrecidos
    en el paquete de este fixture (falla cerrado ante un ID inventado por el LLM).
    """
    if not isinstance(block, dict):
        return False, "DECISION_BLOCK_NOT_FOUND_OR_NOT_JSON", None
    missing = REQUIRED_KEYS - block.keys()
    if missing:
        return False, f"DECISION_BLOCK_MISSING_KEYS({','.join(sorted(missing))})", None

    decision = block.get("decision")
    if decision not in DECISION_VALUES:
        return False, f"DECISION_BLOCK_INVALID_DECISION({decision!r})", None

    # selection_id puede ser null/"" SOLO en NO_BET/SOLO_CANDIDATO_EXPLORATORIO globales (varios
    # candidatos, ninguno elegido): PICK/PICK_TACTICO_PROP siempre actúan sobre una selección
    # concreta y la exigen (corrección de revisión: antes esto rechazaba como INVALIDO_FORMATO
    # un NO_BET global legítimo con varios candidatos en el partido).
    raw_selection_id = block.get("selection_id")
    no_pick = raw_selection_id is None or (isinstance(raw_selection_id, str) and not raw_selection_id.strip())
    if no_pick:
        if decision not in ZERO_STAKE_DECISIONS:
            return False, "DECISION_BLOCK_INVALID_SELECTION_ID", None
        selection_id = None
    elif isinstance(raw_selection_id, str):
        selection_id = raw_selection_id
        if offered_selection_ids is not None and selection_id not in offered_selection_ids:
            return False, f"DECISION_BLOCK_SELECTION_ID_NOT_IN_PACKET({selection_id})", None
    else:
        return False, "DECISION_BLOCK_INVALID_SELECTION_ID", None

    stake_pct = block.get("stake_pct")
    if not _is_number(stake_pct) or stake_pct < 0.0 or stake_pct > MAX_STAKE_PCT:
        return False, f"DECISION_BLOCK_INVALID_STAKE_PCT({stake_pct!r})", None
    if decision in ZERO_STAKE_DECISIONS and float(stake_pct) != 0.0:
        return False, f"DECISION_BLOCK_NONZERO_STAKE_FOR({decision})", None

    veto_reasons = block.get("veto_reasons")
    if not isinstance(veto_reasons, list) or any(not isinstance(v, str) for v in veto_reasons):
        return False, "DECISION_BLOCK_INVALID_VETO_REASONS", None

    ratifies = block.get("ratifies_quant_decision")
    if not isinstance(ratifies, bool):
        return False, "DECISION_BLOCK_INVALID_RATIFIES_QUANT_DECISION", None

    return True, None, {
        "decision": decision,
        "selection_id": selection_id,
        "stake_pct": float(stake_pct),
        "veto_reasons": list(veto_reasons),
        "ratifies_quant_decision": ratifies,
    }


# Carril de evaluación que exige cada decisión que apuesta (CLAUDE.md §2).
_LANE_BY_DECISION = {"PICK": "QUANT_CALIBRATED", "PICK_TACTICO_PROP": "TACTICAL_PROP_LLM_GATED"}


def check_monotonic_against_quant(block: dict[str, Any], allocations: list[dict[str, Any]]) -> tuple[bool, str | None]:
    """Regla de monotonía: el LLM solo puede vetar o reducir stake, nunca escalar.

    `block` es el bloque ya normalizado (salida de `validate_decision_block`) y `allocations`
    las asignaciones de `execution_ticket`. Devuelve (ok, motivo_si_falla)."""
    alloc_by_id = {a.get("selection_id"): a for a in allocations if a.get("decision") == "BET"}
    decision = block.get("decision")
    if decision in ZERO_STAKE_DECISIONS:
        return True, None  # vetar siempre se permite
    selection_id = block.get("selection_id")
    alloc = alloc_by_id.get(selection_id)
    if alloc is None:
        return False, f"LLM_ESCALA_SELECCION_NO_AUTORIZADA({selection_id})"
    quant_stake = float(alloc.get("stake_pct_bank") or 0.0)
    llm_stake = float(block.get("stake_pct") or 0.0)
    if llm_stake > quant_stake + 1e-9:
        return False, f"LLM_STAKE_SUPERA_CUANTITATIVO(llm={llm_stake},quant={quant_stake})"
    if alloc.get("evaluation_lane") != _LANE_BY_DECISION.get(decision):
        return False, "LLM_DECISION_CARRIL_INCOHERENTE"
    return True, None


def validate_cierre_llm_markdown(
    markdown_text: str,
    *,
    offered_selection_ids: set[str] | frozenset[str] | None = None,
    allocations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Punto de entrada único para el flujo de refresh/cierre: lee el markdown completo y
    devuelve un veredicto de formato, nunca lanza. `status` es `OK` o `INVALIDO_FORMATO`.

    Si `allocations` no es None se aplica además la regla de monotonía frente al cuantitativo."""
    block = extract_decision_block(markdown_text)
    valid, reason, normalized = validate_decision_block(block, offered_selection_ids=offered_selection_ids)
    if not valid:
        return {"status": "INVALIDO_FORMATO", "reason": reason, "decision_block": None}
    if allocations is not None:
        ok, mono_reason = check_monotonic_against_quant(normalized, allocations)
        if not ok:
            return {"status": "INVALIDO_FORMATO", "reason": mono_reason, "decision_block": None}
    return {"status": "OK", "reason": None, "decision_block": normalized}
