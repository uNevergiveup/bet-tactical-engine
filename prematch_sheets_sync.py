#!/usr/bin/env python3
"""Sincronización automática de prefinalistas (Python Auto-Quant y LLM) a Google Sheets.

Escribe en dos hojas del mismo libro:
  1. `Picks_y_Candidatos` (estructura A-Z intacta para auditoría y KPIs).
  2. `Vista_Prefinalistas` (vista más legible para el usuario, con columna Origen).

Transportes soportados (automático):
  - Primario: Google Apps Script Web App (`GSHEETS_WEBHOOK_URL` en entorno o `config/.env`).
  - Respaldo: CLI `gsheets` (cuando se ejecuta desde Antigravity).

La sincronización es idempotente (upsert sin duplicados) y no bloqueante: si falta
configuración o falla la red, registra un aviso y nunca interrumpe la corrida.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

DEFAULT_SPREADSHEET_ID = "1vq8pyjDPh0VyYBEWNqnnACFUmKMfBrXEMm-rGaSshXA"
DEFAULT_AUDIT_SHEET = "Picks_y_Candidatos"
DEFAULT_USER_SHEET = "Vista_Prefinalistas"

_ORIGIN_META = {
    "PYTHON": {
        "user_label": "Python (Auto-Quant)",
        "audit_tag": "[Python Auto-Quant]",
        "dedup_tag": "python",
    },
    "LLM": {
        "user_label": "LLM",
        "audit_tag": "[LLM]",
        "dedup_tag": "llm",
    },
}


def _load_dotenv_map(root: Path | None = None) -> dict[str, str]:
    base = Path(root) if root else Path(__file__).resolve().parent
    env_map: dict[str, str] = {}
    for candidate in (base / "config" / ".env", base / ".env"):
        if not candidate.is_file():
            continue
        try:
            for raw_line in candidate.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in env_map:
                    env_map[key] = val
        except OSError:
            continue
    return env_map


def get_sheets_config(root: Path | None = None) -> dict[str, Any]:
    dotenv = _load_dotenv_map(root)

    def _get(name: str, default: str = "") -> str:
        val = os.environ.get(name)
        if val is not None and val.strip():
            return val.strip()
        return dotenv.get(name, default).strip()

    enabled_raw = _get("GSHEETS_SYNC_ENABLED", "1").lower()
    enabled = enabled_raw not in {"0", "false", "no", "off"}
    return {
        "enabled": enabled,
        "spreadsheet_id": _get("GSHEETS_SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID),
        "audit_sheet": _get("GSHEETS_AUDIT_SHEET", DEFAULT_AUDIT_SHEET),
        "user_sheet": _get("GSHEETS_USER_SHEET", DEFAULT_USER_SHEET),
        "webhook_url": _get("GSHEETS_WEBHOOK_URL", ""),
        "webhook_token": _get("GSHEETS_WEBHOOK_TOKEN", ""),
    }


def _running_under_unittest() -> bool:
    if os.environ.get("GSHEETS_SYNC_ALLOW_IN_TESTS") == "1":
        return False
    return "unittest" in sys.modules or "pytest" in sys.modules


def infer_shortlist_origin(
    shortlist_path: Path | str | None,
    candidates: list[dict[str, Any]] | None = None,
) -> str:
    name = Path(shortlist_path).name.lower() if shortlist_path else ""
    if "quant_auto" in name or "auto_quant" in name or "python" in name:
        return "PYTHON"
    if candidates:
        cases = [str(c.get("case_for") or "").strip() for c in candidates]
        if cases and all(txt.startswith("[AUTO-QUANT]") for txt in cases):
            return "PYTHON"
    return "LLM"


def _fmt_kickoff_madrid(iso_str: str | None) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(str(iso_str))
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(iso_str)[:16].replace("T", " ")


def _fmt_lote_horario(hour_madrid: str | None) -> str:
    if not hour_madrid:
        return ""
    try:
        dt = datetime.fromisoformat(str(hour_madrid))
        return dt.strftime("%Y-%m-%d_%H%M")
    except ValueError:
        return str(hour_madrid)[:16]


def _fmt_run_folder(eval_dir: str | None) -> str:
    if not eval_dir:
        return ""
    name = Path(str(eval_dir)).name
    # Normaliza nombres tipo 2026-11-26_1500_0300_fase1_20261126T002559682893Z -> 2026-11-26_1500_0300_fase1
    return re.sub(r"_\d{8}T\d{6}\d*Z$", "", name)


def _rel_outputs_path(path: Path | str | None) -> str:
    if not path:
        return ""
    text = str(path).replace("\\", "/")
    marker = "/outputs/"
    if marker in text:
        return text.split(marker, 1)[1]
    if text.startswith("outputs/"):
        return text[len("outputs/"):]
    return Path(text).name


def _clean_summary(text: str, limit: int = 260) -> str:
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def _num_or_blank(val: Any) -> float | str:
    if val is None or val == "" or isinstance(val, bool):
        return ""
    try:
        return round(float(val), 4)
    except (TypeError, ValueError):
        return ""


def _format_ev_model(opt: dict[str, Any], comp: dict[str, Any] | None = None) -> str:
    qd = (comp or {}).get("quant_decision") or {}
    qp = opt.get("quant_policy") or {}
    src = qd if qd.get("p_model") is not None else qp
    ev = src.get("ev_model")
    p_model = src.get("p_model")
    parts = []
    if ev is not None:
        try:
            parts.append(f"EV {float(ev):+.1%}")
        except (TypeError, ValueError):
            pass
    if p_model is not None:
        try:
            parts.append(f"p={float(p_model):.1%}")
        except (TypeError, ValueError):
            pass
    if parts:
        return " · ".join(parts)
    me = opt.get("model_evidence") or {}
    if me.get("p_model") is not None:
        try:
            return f"diag p={float(me['p_model']):.1%}"
        except (TypeError, ValueError):
            pass
    return ""


def _index_cierre(cierre_doc: dict[str, Any] | None) -> dict[tuple[int, str], dict[str, Any]]:
    """Indexa cierre.json por (fixture_id, selection_id)."""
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
            sel_id = str(comp.get("selection_id") or "")
            if not sel_id:
                continue
            indexed[(int(fid), sel_id)] = {
                "fixture_row": fx,
                "comparison": comp,
                "allocation": allocs.get(sel_id) or {},
            }
    return indexed


def build_sync_payload(
    packet: dict[str, Any],
    candidates: list[dict[str, Any]],
    shortlist_path: Path | str | None,
    *,
    origin: str | None = None,
    cierre_doc: dict[str, Any] | None = None,
    cierre_path: Path | str | None = None,
    audit_sheet: str = DEFAULT_AUDIT_SHEET,
    user_sheet: str = DEFAULT_USER_SHEET,
    token: str = "",
) -> dict[str, Any]:
    """Construye el payload idempotente para `Picks_y_Candidatos` y `Vista_Prefinalistas`."""
    resolved_origin = (origin or infer_shortlist_origin(shortlist_path, candidates)).upper()
    if resolved_origin not in _ORIGIN_META:
        resolved_origin = "LLM"
    meta = _ORIGIN_META[resolved_origin]

    packet_id = str(packet.get("packet_id") or "")
    carpeta = _fmt_run_folder(packet.get("eval_dir"))
    lote = _fmt_lote_horario(packet.get("hour_madrid"))

    fixtures_by_id = {
        int(fx["fixture_id"]): fx
        for fx in (packet.get("fixtures") or [])
        if fx.get("fixture_id") is not None
    }
    cierre_index = _index_cierre(cierre_doc)

    audit_rows: list[dict[str, Any]] = []
    user_rows: list[dict[str, Any]] = []

    for cand in candidates or []:
        fid = int(cand["fixture_id"])
        sel_id = str(cand["selection_id"])
        fx = fixtures_by_id.get(fid)
        if not fx:
            continue
        opt = next(
            (o for o in (fx.get("priced_and_linked_options") or []) if str(o.get("selection_id")) == sel_id),
            None,
        )
        if not opt:
            continue

        kickoff = _fmt_kickoff_madrid(fx.get("kickoff_madrid"))
        eid = str(fx.get("bwin_event_id") or "")
        competicion = str((fx.get("football_context") or {}).get("competition") or "")
        partido = f"{fx.get('home', '')} vs {fx.get('away', '')}".strip()
        role_raw = str(cand.get("role") or "prefinalist").lower()
        rol_label = "Prefinalista" if role_raw == "prefinalist" else "Reserva"
        market = str(opt.get("market_header_literal") or "")
        selection = str(opt.get("selection_literal") or "")
        odd_initial = _num_or_blank(opt.get("odd"))
        min_odd = _num_or_blank(cand.get("min_odd"))
        req_xi = "SÍ" if bool(cand.get("requires_confirmed_xi", True)) else "NO"

        cierre_entry = cierre_index.get((fid, sel_id))
        if cierre_entry:
            fx_close = cierre_entry["fixture_row"]
            comp_close = cierre_entry["comparison"]
            alloc_close = cierre_entry["allocation"]
            price_block = comp_close.get("price") or {}
            odd_close = _num_or_blank(
                price_block.get("odd_after")
                or alloc_close.get("odd")
                or comp_close.get("odd_after")
            )
            if min_odd == "":
                min_odd = _num_or_blank(comp_close.get("min_acceptable_odd"))
            row_status = str(fx_close.get("status") or "")
            eff_mode = str(fx_close.get("effective_lineup_mode") or "")
            alloc_dec = str(alloc_close.get("decision") or "").upper()
            estado_final = "BET" if alloc_dec == "BET" else "NO BET"
            llego_cierre = "SÍ" if row_status == "LISTO_REVISION_FINAL" else "NO"
            qd = comp_close.get("quant_decision") or {}
            sh_opt = comp_close.get("shadow_option") or {}
            estado_shadow = str(
                qd.get("status")
                or sh_opt.get("decision")
                or comp_close.get("shadow_status")
                or row_status
                or "EVALUATED"
            )
            reason_bits = [bit for bit in (eff_mode, row_status, alloc_close.get("reason")) if bit]
            subestado = f"{meta['audit_tag']} Cierre ({' · '.join(reason_bits)})"
            estado_usuario = (
                f"BET ({alloc_close.get('stake_pct_bank', 0):.2f}%)"
                if alloc_dec == "BET"
                else f"NO BET · {row_status or 'CIERRE'}"
            )
            archivo_fuente = _rel_outputs_path(cierre_path or shortlist_path)
            ev_txt = _format_ev_model(opt, comp_close)
        else:
            odd_close = ""
            llego_cierre = "NO"
            estado_final = "NO BET"
            estado_shadow = "SIN_EJECUCION"
            rol_desc = "Prefinalista" if role_raw == "prefinalist" else "Reserva de lote"
            subestado = f"{meta['audit_tag']} SIN CIERRE · {rol_desc}"
            estado_usuario = "PREFINALISTA" if role_raw == "prefinalist" else "RESERVA"
            archivo_fuente = _rel_outputs_path(shortlist_path)
            ev_txt = _format_ev_model(opt)

        case_for = str(cand.get("case_for") or "").strip()
        lineup_cond = str(cand.get("lineup_condition") or "").strip()
        tesis_resumen = _clean_summary(
            f"{case_for} | XI: {lineup_cond}" if lineup_cond else case_for,
            limit=260,
        )

        # 26 columnas exactas (A-Z) de Picks_y_Candidatos
        audit_values = [
            "",  # A: ID (asignado en inserción)
            kickoff,  # B: Fecha Kickoff (Madrid)
            carpeta,  # C: Carpeta / Corrida
            lote,  # D: Lote Horario
            fid,  # E: Fixture ID
            int(eid) if eid.isdigit() else eid,  # F: Event ID Bwin
            competicion,  # G: Competición
            partido,  # H: Partido
            rol_label,  # I: Rol Candidato
            llego_cierre,  # J: Llegó a Cierre
            market,  # K: Mercado Bwin
            selection,  # L: Selección / Línea
            odd_initial,  # M: Cuota Inicial
            odd_close,  # N: Cuota Cierre
            "=IF(ISNUMBER(N{ROW});N{ROW};M{ROW})",  # O: Cuota Ref.
            estado_final,  # P: Estado Final (BET/NO BET)
            subestado,  # Q: Subestado / Motivo Cierre
            estado_shadow,  # R: Estado Motor Shadow
            "NO",  # S: Hipótesis Principal
            "",  # T: Marcador HT
            "",  # U: Marcador FT (90')
            "",  # V: Dato Real del Mercado
            "PENDIENTE",  # W: Resultado Pick
            '=IF(W{ROW}="ACERTADO";O{ROW}-1;IF(W{ROW}="FALLADO";-1;IF(W{ROW}="NULO";0;"")))',  # X: P&L Simulado (1u)
            f"Auto-sync {meta['user_label']}",  # Y: Qué dato falta / Notas
            archivo_fuente,  # Z: Archivo Fuente (outputs/)
        ]

        audit_update: dict[str, Any] = {
            "10": llego_cierre,
            "16": estado_final,
            "17": subestado,
            "18": estado_shadow,
            "26": archivo_fuente,
        }
        if odd_close != "":
            audit_update["14"] = odd_close

        audit_rows.append(
            {
                "match_fields": {
                    "lote": lote,
                    "fixture_id": fid,
                    "market": market,
                    "selection": selection,
                    "origin_tag": meta["dedup_tag"],
                },
                "values": audit_values,
                "update_on_match": audit_update,
            }
        )

        # 17 columnas exactas (A-Q) de Vista_Prefinalistas
        dedup_key = f"{packet_id}|{meta['dedup_tag']}|{fid}|{sel_id}"
        user_values = [
            kickoff,  # A: Fecha / Hora (Madrid)
            meta["user_label"],  # B: Origen
            rol_label,  # C: Rol
            competicion,  # D: Competición
            partido,  # E: Partido
            market,  # F: Mercado
            selection,  # G: Selección
            odd_initial,  # H: Cuota Inicial
            odd_close,  # I: Cuota Cierre
            min_odd,  # J: Cuota Mín.
            ev_txt,  # K: EV / Modelo
            req_xi,  # L: Requiere XI
            estado_usuario,  # M: Estado
            tesis_resumen,  # N: Tesis / Condición (Resumen)
            "PENDIENTE",  # O: Resultado
            '=IF(O{ROW}="ACERTADO";IF(ISNUMBER(I{ROW});I{ROW};H{ROW})-1;IF(O{ROW}="FALLADO";-1;IF(O{ROW}="NULO";0;"")))',  # P: P&L (1u)
            dedup_key,  # Q: Clave Única
        ]
        user_update: dict[str, Any] = {
            "13": estado_usuario,
        }
        if odd_close != "":
            user_update["9"] = odd_close
        if min_odd != "":
            user_update["10"] = min_odd
        if ev_txt:
            user_update["11"] = ev_txt

        user_rows.append(
            {
                "dedup_key": dedup_key,
                "values": user_values,
                "update_on_match": user_update,
            }
        )

    return {
        "token": token,
        "audit_sheet": audit_sheet,
        "user_sheet": user_sheet,
        "audit_rows": audit_rows,
        "user_rows": user_rows,
    }


def _norm(val: Any) -> str:
    return str("" if val is None else val).strip().lower()


def _col_letter(col_idx_1based: int) -> str:
    res = ""
    n = col_idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(65 + rem) + res
    return res


def _resolve_formulas(values: list[Any], row_num: int) -> list[Any]:
    return [
        v.replace("{ROW}", str(row_num)) if isinstance(v, str) and "{ROW}" in v else v
        for v in values
    ]


def _push_via_webhook(url: str, payload: dict[str, Any], timeout: int = 20) -> dict[str, Any]:
    resp = requests.post(url, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"WEBHOOK_ERROR:{data.get('error') or data}")
    return {"ok": True, "transport": "webhook", "audit": data.get("audit"), "user": data.get("user")}


def _gsheets_read_json(spreadsheet_id: str, a1_range: str) -> list[list[Any]]:
    proc = subprocess.run(
        ["gsheets", "readonly", "read", spreadsheet_id, a1_range, "--json"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"GSHEETS_CLI_READ_FAILED:{proc.stderr.strip() or proc.stdout.strip()}")
    out = proc.stdout.strip()
    if not out:
        return []
    parsed = json.loads(out)
    return parsed if isinstance(parsed, list) else []


def _push_via_gsheets_cli(spreadsheet_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    audit_sheet = payload["audit_sheet"]
    user_sheet = payload["user_sheet"]
    ops: list[dict[str, Any]] = []

    # 1. Audit sheet (Picks_y_Candidatos)
    audit_existing = _gsheets_read_json(spreadsheet_id, f"{audit_sheet}!A2:Z5000")
    max_id = 0
    audit_index: dict[str, int] = {}
    for idx, row in enumerate(audit_existing):
        row_num = idx + 2
        if row:
            try:
                max_id = max(max_id, int(float(str(row[0]).replace(",", "."))))
            except (TypeError, ValueError):
                pass
        padded = list(row) + [""] * max(0, 26 - len(row))
        subestado = str(padded[16] or "")
        archivo = str(padded[25] or "")
        origin_tag = "python" if ("[Python" in subestado or "prefinalistas_quant_auto" in archivo) else "llm"
        key = "|".join([_norm(padded[3]), _norm(padded[4]), _norm(padded[10]), _norm(padded[11]), origin_tag])
        audit_index[key] = row_num

    next_audit_row = len(audit_existing) + 2
    audit_inserted = 0
    audit_updated = 0
    for item in payload.get("audit_rows") or []:
        mf = item["match_fields"]
        key = "|".join([_norm(mf["lote"]), _norm(mf["fixture_id"]), _norm(mf["market"]), _norm(mf["selection"]), _norm(mf["origin_tag"])])
        found = audit_index.get(key)
        if found:
            for col_str, val in (item.get("update_on_match") or {}).items():
                if val in ("", None):
                    continue
                col_let = _col_letter(int(col_str))
                ops.append({"op": "write", "range": f"{audit_sheet}!{col_let}{found}", "data": [[val]]})
            audit_updated += 1
        else:
            max_id += 1
            vals = _resolve_formulas(list(item["values"]), next_audit_row)
            vals[0] = max_id
            ops.append({"op": "write", "range": f"{audit_sheet}!A{next_audit_row}:Z{next_audit_row}", "data": [vals]})
            audit_index[key] = next_audit_row
            next_audit_row += 1
            audit_inserted += 1

    # 2. User sheet (Vista_Prefinalistas)
    user_existing = _gsheets_read_json(spreadsheet_id, f"{user_sheet}!A2:Q5000")
    user_index: dict[str, int] = {}
    for idx, row in enumerate(user_existing):
        if len(row) >= 17 and _norm(row[16]):
            user_index[_norm(row[16])] = idx + 2

    next_user_row = len(user_existing) + 2
    user_inserted = 0
    user_updated = 0
    for item in payload.get("user_rows") or []:
        key = _norm(item.get("dedup_key"))
        found = user_index.get(key) if key else None
        if found:
            for col_str, val in (item.get("update_on_match") or {}).items():
                if val in ("", None):
                    continue
                col_let = _col_letter(int(col_str))
                ops.append({"op": "write", "range": f"{user_sheet}!{col_let}{found}", "data": [[val]]})
            user_updated += 1
        else:
            vals = _resolve_formulas(list(item["values"]), next_user_row)
            ops.append({"op": "write", "range": f"{user_sheet}!A{next_user_row}:Q{next_user_row}", "data": [vals]})
            if key:
                user_index[key] = next_user_row
            next_user_row += 1
            user_inserted += 1

    if ops:
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
            json.dump(ops, tf, ensure_ascii=False)
            tmp_path = tf.name
        try:
            proc = subprocess.run(
                ["gsheets", "mutate", "batch", spreadsheet_id, "-f", tmp_path],
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"GSHEETS_CLI_BATCH_FAILED:{proc.stderr.strip() or proc.stdout.strip()}")
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return {
        "ok": True,
        "transport": "gsheets_cli",
        "audit": {"inserted": audit_inserted, "updated": audit_updated},
        "user": {"inserted": user_inserted, "updated": user_updated},
    }


def sync_shortlist_to_sheets(
    packet: dict[str, Any],
    candidates: list[dict[str, Any]],
    shortlist_path: Path | str | None,
    *,
    origin: str | None = None,
    cierre_doc: dict[str, Any] | None = None,
    cierre_path: Path | str | None = None,
    root: Path | None = None,
    disabled: bool = False,
    quiet: bool = False,
) -> dict[str, Any]:
    """Sincroniza una lista de prefinalistas (Python o LLM) a Google Sheets de forma segura."""
    if disabled or _running_under_unittest():
        return {"ok": True, "skipped": "disabled_or_test"}
    if not candidates:
        return {"ok": True, "skipped": "empty_candidates"}

    cfg = get_sheets_config(root)
    if not cfg["enabled"]:
        return {"ok": True, "skipped": "env_disabled"}

    resolved_origin = (origin or infer_shortlist_origin(shortlist_path, candidates)).upper()
    payload = build_sync_payload(
        packet,
        candidates,
        shortlist_path,
        origin=resolved_origin,
        cierre_doc=cierre_doc,
        cierre_path=cierre_path,
        audit_sheet=cfg["audit_sheet"],
        user_sheet=cfg["user_sheet"],
        token=cfg["webhook_token"],
    )
    if not payload["audit_rows"] and not payload["user_rows"]:
        return {"ok": True, "skipped": "no_matching_options"}

    try:
        if cfg["webhook_url"]:
            try:
                res = _push_via_webhook(cfg["webhook_url"], payload)
            except Exception as webhook_exc:
                if shutil.which("gsheets"):
                    if not quiet:
                        print(f"[sheets-sync] Webhook falló ({webhook_exc}); usando respaldo gsheets CLI...")
                    res = _push_via_gsheets_cli(cfg["spreadsheet_id"], payload)
                else:
                    raise
        elif shutil.which("gsheets"):
            res = _push_via_gsheets_cli(cfg["spreadsheet_id"], payload)
        else:
            if not quiet:
                print(
                    f"[sheets-sync] Omitido ({resolved_origin}): falta GSHEETS_WEBHOOK_URL en config/.env "
                    f"(ver docs/google_apps_script_sheets_sync.gs)."
                )
            return {"ok": False, "skipped": "no_transport_configured"}
    except Exception as exc:
        if not quiet:
            print(f"[sheets-sync] Aviso ({resolved_origin}): no se pudo sincronizar Google Sheets ({exc})")
        return {"ok": False, "error": str(exc)}

    if not quiet:
        a = res.get("audit") or {}
        u = res.get("user") or {}
        print(
            f"[sheets-sync] OK ({resolved_origin} via {res['transport']}) · "
            f"{cfg['audit_sheet']}: +{a.get('inserted', 0)}/~{a.get('updated', 0)} · "
            f"{cfg['user_sheet']}: +{u.get('inserted', 0)}/~{u.get('updated', 0)}"
        )
    return res


def sync_packet_dir_to_sheets(
    packet_dir: Path | str,
    *,
    shortlist_path: Path | str | None = None,
    include_auto: bool = True,
    include_llm: bool = True,
    root: Path | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    """Sincroniza los prefinalistas Python y/o LLM existentes dentro de un directorio de paquete."""
    pdir = Path(packet_dir).expanduser().resolve()
    lote_path = pdir / "lote.json"
    if not lote_path.is_file():
        raise FileNotFoundError(f"LOTE_JSON_NOT_FOUND:{lote_path}")
    packet = json.loads(lote_path.read_text(encoding="utf-8-sig"))

    # Si existe un cierre más reciente para este paquete, cargarlo para enriquecer cuotas de cierre
    cierre_doc = None
    cierre_path = None
    refresh_root = pdir / "refresh"
    if refresh_root.is_dir():
        cierres = sorted(refresh_root.glob("*/cierre.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if cierres:
            cierre_path = cierres[0]
            try:
                cierre_doc = json.loads(cierre_path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                cierre_doc = None

    targets: list[tuple[Path, str]] = []
    if shortlist_path:
        sp = Path(shortlist_path).expanduser().resolve()
        if not sp.is_file():
            raise FileNotFoundError(f"SHORTLIST_NOT_FOUND:{sp}")
        doc = json.loads(sp.read_text(encoding="utf-8-sig"))
        targets.append((sp, infer_shortlist_origin(sp, doc.get("candidates"))))
    else:
        if include_auto:
            auto_p = pdir / "prefinalistas_quant_auto.json"
            if auto_p.is_file():
                targets.append((auto_p, "PYTHON"))
        if include_llm:
            llm_p = pdir / "prefinalistas.json"
            if llm_p.is_file():
                targets.append((llm_p, "LLM"))

    results: dict[str, Any] = {}
    for sp, origin in targets:
        doc = json.loads(sp.read_text(encoding="utf-8-sig"))
        cands = doc.get("candidates") or []
        use_cierre = (
            cierre_doc
            if cierre_doc and str(cierre_doc.get("shortlist_path") or "").endswith(sp.name)
            else None
        )
        results[origin] = sync_shortlist_to_sheets(
            packet,
            cands,
            sp,
            origin=origin,
            cierre_doc=use_cierre,
            cierre_path=cierre_path if use_cierre else None,
            root=root,
            quiet=quiet,
        )
    return results
