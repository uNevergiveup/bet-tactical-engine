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

from bet_engine.context import lineup_dependency
from bet_engine.context.backup_pick import VETO_RELATIONS
from bet_engine.context.engine_numbers import validate_context_factors

DECISION_VALUES = frozenset({"PICK", "PICK_TACTICO_PROP", "PICK_LLM", "SOLO_CANDIDATO_EXPLORATORIO", "NO_BET"})
ZERO_STAKE_DECISIONS = frozenset({"SOLO_CANDIDATO_EXPLORATORIO", "NO_BET"})
# PICK_LLM (decisión del usuario, 2026-12-05): pick propio del cierre sobre cualquier selección del
# catálogo, aunque el motor le asigne stake 0 (p. ej. ambos marcan sin calibración). No lleva % de
# banca del motor (`stake_pct` = 0: se mide a unidad fija y el importe real lo decide el usuario)
# y queda fuera de la regla de monotonía. Desde 2026-12-06 el LLM no escribe su probabilidad: exige
# `context_factors` (ajustes de entrenador en puntos porcentuales sobre el ancla del motor, ver
# bet_engine/context/engine_numbers.py) y `check-cierre-decision` calcula p = ancla + ajustes, exige
# EV >= +3 %, que un prop sea de un titular confirmado y lo registra en el ledger (`llm_pivots`,
# kind = PICK_LLM) para medir con CLV si el criterio del LLM gana dinero. `p_llm`, si llega, se ignora.
LLM_PICK_DECISIONS = frozenset({"PICK_LLM"})
# Mismo tope que MAX_SINGLE_STAKE_PCT en bet_engine/markets/staking_and_policy.py.
MAX_STAKE_PCT = 2.00
REQUIRED_KEYS = frozenset({"decision", "selection_id", "stake_pct", "veto_reasons", "ratifies_quant_decision"})
# Clave opcional (2026-12-05): mercados alternativos que el cierre prefiere, solo en papel. Nunca
# llevan stake ni cuentan para la regla de monotonía; se registran en `llm_pivots` para medir si
# los pivotes del LLM ganan dinero y baten a la cuota de cierre (bet_engine/ledger/llm_pivots.py).
OPTIONAL_KEYS = frozenset({"paper_pivots", "p_llm", "context_factors", "pick_secundario", "pick_respaldo",
                           # 2026-12-14: firma de quién escribe el cierre (`bet_engine/analytics/analyst_mark.py`).
                           "analista", "analista_modelo"})
MAX_PAPER_PIVOTS = 3
# Pick secundario (decisión del usuario, 2026-12-07): un prop de jugador "arriesgado" (goleador,
# tarjeta, tiros...) además de la decisión principal. Sin stake, a unidad fija, no cuenta para la
# monotonía ni cambia la decisión; se registra en `llm_pivots` con kind = PICK_SECUNDARIO.
MAX_SECONDARY_PICKS = 2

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
    if decision in ZERO_STAKE_DECISIONS | LLM_PICK_DECISIONS and float(stake_pct) != 0.0:
        return False, f"DECISION_BLOCK_NONZERO_STAKE_FOR({decision})", None
    factors, factors_reason = validate_context_factors(block.get("context_factors"),
                                                       required=decision in LLM_PICK_DECISIONS)
    if factors_reason:
        prefix = "DECISION_BLOCK_PICK_LLM_REQUIRES_" if decision in LLM_PICK_DECISIONS else "DECISION_BLOCK_"
        return False, prefix + factors_reason, None

    veto_reasons = block.get("veto_reasons")
    if not isinstance(veto_reasons, list) or any(not isinstance(v, str) for v in veto_reasons):
        return False, "DECISION_BLOCK_INVALID_VETO_REASONS", None

    ratifies = block.get("ratifies_quant_decision")
    if not isinstance(ratifies, bool):
        return False, "DECISION_BLOCK_INVALID_RATIFIES_QUANT_DECISION", None

    normalized = {
        "decision": decision,
        "selection_id": selection_id,
        "stake_pct": float(stake_pct),
        "veto_reasons": list(veto_reasons),
        "ratifies_quant_decision": ratifies,
    }
    backup, backup_reason = (None, None)
    if block.get("pick_respaldo") is not None:
        backup, backup_reason = _validate_backup_pick(block["pick_respaldo"])
        if backup:  # un rumor tampoco suma en el candidato
            factors = lineup_dependency.neutralize_disputed(factors, backup.get("once"))
    if factors:
        normalized["context_factors"] = factors
        # Solo cuentan los factores que el precio no recoge (`en_precio: false`): los demás valen 0.
        normalized["context_pp_total"] = round(sum(f["pp"] for f in factors), 2)
        ignored = [f["factor"] for f in factors if f.get("pp_declarado") is not None and f["en_precio"]]
        if ignored:
            normalized["context_factors_en_precio_ignorados"] = ignored
        if any(f.get("en_precio_declarado") is False for f in factors):
            normalized["context_factors_sin_en_precio"] = True
    rumors = [f["factor"] for f in [*factors, *((backup or {}).get("context_factors") or [])]
              if f.get("rumor") and f.get("pp_declarado") is not None and not f["en_precio"]]
    if rumors:
        normalized["context_factors_rumor_ignorados"] = list(dict.fromkeys(rumors))
    if "pick_secundario" in block and block["pick_secundario"] not in (None, []):
        raw = block["pick_secundario"]
        raw = [raw] if isinstance(raw, dict) else raw
        picks, reason = _validate_paper_pivots(raw, selection_id, limit=MAX_SECONDARY_PICKS,
                                               label="PICK_SECUNDARIO")
        if reason:
            return False, reason, None
        normalized["pick_secundario"] = picks
    if backup_reason:
        return False, backup_reason, None
    if backup:
        normalized["pick_respaldo"] = backup
    used = block.get("informes_usados")
    if isinstance(used, list):  # opcional (2026-12-25): solo se contrasta y avisa, nunca invalida el cierre
        normalized["informes_usados"] = [str(u).strip() for u in used if str(u).strip()]
    dropped = block.get("respaldo_descartado")
    if dropped is not None:
        # 2026-12-25: descarta el respaldo de un cierre anterior sin elegir otro. Exige el motivo.
        if not isinstance(dropped, str) or not dropped.strip():
            return False, "DECISION_BLOCK_INVALID_RESPALDO_DESCARTADO(motivo no vacío)", None
        if normalized.get("pick_respaldo"):
            return False, "DECISION_BLOCK_INVALID_RESPALDO_DESCARTADO(incompatible con pick_respaldo)", None
        normalized["respaldo_descartado"] = dropped.strip()
    ratified = block.get("respaldo_ratificado")
    if ratified is not None:
        # 2026-12-25: mantiene, visto el once oficial, el respaldo de un cierre anterior que lo esperaba.
        if not isinstance(ratified, str) or not ratified.strip():
            return False, "DECISION_BLOCK_INVALID_RESPALDO_RATIFICADO(motivo no vacío)", None
        if normalized.get("pick_respaldo") or normalized.get("respaldo_descartado"):
            return False, ("DECISION_BLOCK_INVALID_RESPALDO_RATIFICADO(incompatible con pick_respaldo y "
                           "respaldo_descartado)"), None
        normalized["respaldo_ratificado"] = ratified.strip()
    if "paper_pivots" in block:
        pivots, reason = _validate_paper_pivots(block["paper_pivots"], selection_id)
        if reason:
            return False, reason, None
        normalized["paper_pivots"] = pivots
    return True, None, normalized


def _validate_paper_pivots(raw: Any, selection_id: str | None, *, limit: int = MAX_PAPER_PIVOTS,
                           label: str = "PAPER_PIVOTS") -> tuple[list[dict[str, str]], str | None]:
    """`[{"selection_id": "...", "reason": "..."}]`, a lo sumo `limit`, sin repetir ni coincidir con
    la selección decidida (un pivote o un pick secundario es por definición OTRO mercado)."""
    if not isinstance(raw, list) or len(raw) > limit:
        return [], f"DECISION_BLOCK_INVALID_{label}(lista de 0 a {limit})"
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            return [], f"DECISION_BLOCK_INVALID_{label}(cada elemento es un objeto)"
        sid, reason = item.get("selection_id"), item.get("reason")
        if not isinstance(sid, str) or not sid.strip() or not isinstance(reason, str) or not reason.strip():
            return [], f"DECISION_BLOCK_INVALID_{label}(selection_id y reason no vacíos)"
        if sid == selection_id or any(p["selection_id"] == sid for p in out):
            return [], f"DECISION_BLOCK_INVALID_{label}(repetido o igual a la selección decidida: {sid})"
        out.append({"selection_id": sid.strip(), "reason": reason.strip()})
    return out, None


def _validate_backup_pick(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Pick de respaldo (2026-12-08): `{"selection_id", "reason", "context_factors"?}`. Las reglas de
    franja, liquidación, Pinnacle y motor se comprueban en `check-cierre-decision --cierre-json`
    (bet_engine/context/backup_pick.py); aquí solo la forma. Puede coincidir con el candidato."""
    if not isinstance(raw, dict):
        return None, "DECISION_BLOCK_INVALID_PICK_RESPALDO(un objeto o null)"
    sid, reason = raw.get("selection_id"), raw.get("reason")
    if not isinstance(sid, str) or not sid.strip() or not isinstance(reason, str) or not reason.strip():
        return None, "DECISION_BLOCK_INVALID_PICK_RESPALDO(selection_id y reason no vacíos)"
    factors, factors_reason = validate_context_factors(raw.get("context_factors"), required=False)
    if factors_reason:
        return None, "DECISION_BLOCK_PICK_RESPALDO_" + factors_reason
    once, once_reason = lineup_dependency.validate(raw.get("once"))
    if once_reason:
        return None, "DECISION_BLOCK_PICK_RESPALDO_" + once_reason
    factors = lineup_dependency.neutralize_disputed(factors, once)
    out: dict[str, Any] = {"selection_id": sid.strip(), "reason": reason.strip()}
    against = raw.get("en_contra")
    if against is not None:
        if not isinstance(against, list) or not all(isinstance(a, str) and a.strip() for a in against):
            return None, "DECISION_BLOCK_INVALID_PICK_RESPALDO(en_contra: lista de textos, [] si no hay ninguno)"
        out["en_contra"] = [a.strip() for a in against]
    relation = str(raw.get("relacion_con_veto") or "").strip().upper()
    if relation in VETO_RELATIONS:  # solo se mide: un valor desconocido cuenta como no declarado
        out["relacion_con_veto"] = relation
    if isinstance(raw.get("marcadores_probables"), list):  # lo usa `reason_check`; solo avisa, nunca rechaza
        out["marcadores_probables"] = [str(s) for s in raw["marcadores_probables"]][:5]
    if once is not None:
        out["once"] = once
    if factors:
        out["context_factors"] = factors
        out["context_pp_total"] = round(sum(f["pp"] for f in factors), 2)
    return out, None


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
    if decision in LLM_PICK_DECISIONS:
        return True, None  # sin stake del motor: su control es (ancla + ajustes) × cuota y el registro en el ledger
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
