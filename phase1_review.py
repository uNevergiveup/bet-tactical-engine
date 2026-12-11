"""Informes legibles para las pausas de revisión manual de la fase 1.

Funciones puras (sin red ni escritura salvo `append_registry_entry`) que traducen
los estados técnicos del filtro y de Bwin a causas y acciones comprensibles.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

FILTER_REASON_TEXT = {
    "TIER_UNKNOWN": "Competición ausente del registro (nivel desconocido).",
    "SENIOR_NATIONAL_TEAMS_PENDING": "Selecciones nacionales sin evidencia de categoría absoluta.",
}

# Estado técnico -> (causa en lenguaje llano, acción sugerida)
BWIN_STATE_TEXT = {
    "EVENT_FOUND_NEEDS_TIME_CONFIRMATION": (
        "Bwin SÍ tiene el partido y los nombres coinciden; solo falta confirmar la hora por máquina.",
        "bind",
    ),
    "EVENT_REQUIRES_REVIEW": (
        "El scraper halló un candidato pero falló al inspeccionarlo (página no cargó o datos incompletos).",
        "bind",
    ),
    "AMBIGUOUS_MULTIPLE_EVENTS": ("Hay varios eventos Bwin posibles; hay que elegir uno.", "bind"),
    "LOW_CONFIDENCE_REVIEW": ("Candidato con coincidencia de nombres débil.", "bind"),
    "POSSIBLE_EVENT_FOUND": ("Posible evento sin verificación completa.", "bind"),
    "NOT_FOUND_IN_SCANNED_PAGES": (
        "No apareció en lo escaneado (no prueba que Bwin no lo ofrezca).",
        "search",
    ),
    "NOT_SCANNED_IN_THIS_RUN": ("No se escaneó en esta corrida.", "search"),
    "MANUAL_LINK_PENDING_ONLINE_VERIFICATION": ("Enlace manual registrado, falta verificarlo online.", "verify"),
}


def _cell(value: Any) -> str:
    return " ".join(str(value if value is not None else "—").split()).replace("|", "&#124;")


def filter_review_groups(major_doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Agrupa los fixtures en REVIEW por competición, de más a menos partidos."""
    groups: dict[tuple, dict[str, Any]] = {}
    for row in major_doc.get("review") or []:
        key = (row.get("league_id"), row.get("country"), row.get("season"), row.get("league"))
        g = groups.setdefault(key, {
            "league_id": row.get("league_id"), "country": row.get("country"), "season": row.get("season"),
            "league": row.get("league"), "league_type": row.get("league_type"), "gender": row.get("gender"),
            "reason": row.get("filter_reason"), "fixtures": [],
        })
        g["fixtures"].append(row)
    return sorted(groups.values(), key=lambda g: (-len(g["fixtures"]), str(g["country"]), str(g["league"])))


def build_filter_review_md(major_doc: dict[str, Any], eval_dir: Path) -> list[str]:
    groups = filter_review_groups(major_doc)
    n_fx = sum(len(g["fixtures"]) for g in groups)
    lines = [
        "# Revisión 1 · Competiciones sin clasificar (filtro)",
        "",
        f"- Corrida: `{eval_dir}`",
        f"- Elegibles: **{len(major_doc.get('fixtures') or [])}** · excluidos: **{len(major_doc.get('excluded') or [])}** · "
        f"en REVIEW: **{n_fx}** partidos de **{len(groups)}** competiciones.",
        "- Un partido en REVIEW **no entra** a Bwin, histórico ni ranking hasta que su competición se clasifique.",
        "",
        "## Qué hacer",
        "",
        "Para cada competición registra qué es (`1` o `2` = división nacional, `cup` = copa nacional absoluta, "
        "`amistoso` = amistoso de clubes que se admite aparte, `descartar` = no se quiere en ninguna temporada):",
        "",
        "```bash",
        '"$PY" prematch_steps.py registry-add --league-id <ID> --tier 1|2|cup|amistoso|descartar --evidence "motivo"',
        "```",
        "",
        "Luego reanuda: `phase1-run --eval-dir <corrida> --resume --confirm-external` (vuelve a filtrar con tu registro y sigue con Bwin).",
        "",
        "## Competiciones en REVIEW",
        "",
        "| League ID | País | Competición | Temporada | Tipo API | Partidos | Ejemplos | Motivo |",
        "|---:|---|---|---:|---|---:|---|---|",
    ]
    for g in groups:
        examples = "; ".join(f"{f['home']} – {f['away']}" for f in g["fixtures"][:2])
        reason = FILTER_REASON_TEXT.get(str(g["reason"]), str(g["reason"]))
        lines.append("| " + " | ".join(_cell(x) for x in (
            g["league_id"], g["country"], g["league"], g["season"], g["league_type"],
            len(g["fixtures"]), examples, reason)) + " |")
    return lines


def explain_bwin_pending(rec: dict[str, Any]) -> dict[str, Any]:
    """Causa legible, URL candidata y comando sugerido para un pendiente de Bwin."""
    raw = str(rec.get("identity_reason") or rec.get("reason") or "")
    base = raw.split(":", 1)[0]
    cause, action = BWIN_STATE_TEXT.get(base, (f"Estado técnico no clasificado: {raw}", "search"))
    if rec.get("identity_state") == "CONFLICT":
        cause, action = f"Conflicto de identidad: {raw}", "search"
    cand = None
    if rec.get("bwin_url"):
        cand = rec["bwin_url"]
    else:
        alts = rec.get("candidates") or []
        if alts:
            cand = alts[0].get("url")
    fid = rec["fixture_id"]
    if action in ("bind", "verify") and cand:
        cmd = (f'"$PY" prematch_steps.py bwin-bind --eval-dir <corrida> --spec \"{fid}={cand}\" --confirm-external '
               f'&& "$PY" prematch_steps.py bwin-verify --eval-dir <corrida> --fixture-id {fid} --confirm-external')
    else:
        cmd = f'"$PY" prematch_steps.py bwin-bind --eval-dir <corrida> --spec \"{fid}=<URL_O_EVENT_ID_BWIN>\" --confirm-external'
    return {"cause": cause, "technical": raw, "candidate_url": cand, "command": cmd, "action": action}


def build_bwin_review_md(recon: dict[str, Any], eval_dir: Path) -> list[str]:
    pending = recon["pending_manual"] + recon["incomplete_search"] + recon["conflicts"]
    blocked = recon.get("temporal_blocked") or []
    c = recon["counts"]
    lines = [
        "# Revisión 2 · Partidos sin enlace Bwin verificado",
        "",
        f"- Corrida: `{eval_dir}`",
        f"- Verificados: **{c['verified']}** · pendientes: **{len(pending)}** · bloqueados por horario: **{c['temporal_blocked']}**.",
        "- Los pendientes **no reciben histórico ni puntuación** y no aparecen en el ranking hasta enlazarse.",
        "",
        "## Qué hacer",
        "",
        "1. Busca el partido en bwin.es (o usa la URL candidata) y copia la URL o el Event ID.",
        "2. Enlázalo con el comando de la tabla (puedes repetir `--spec` para varios a la vez).",
        "3. Reanuda con `phase1-run --eval-dir <corrida> --resume --confirm-external`.",
        "",
        "## Pendientes (los de URL candidata suelen resolverse con un solo comando)",
        "",
        "| Fixture ID | Hora Madrid | País / Liga | Partido | Por qué falta | Estado técnico | URL candidata |",
        "|---:|---|---|---|---|---|---|",
    ]
    ordered = sorted(pending, key=lambda r: (explain_bwin_pending(r)["action"] == "search", r.get("kickoff_madrid") or ""))
    for r in ordered:
        e = explain_bwin_pending(r)
        lines.append("| " + " | ".join(_cell(x) for x in (
            f"`{r['fixture_id']}`", r.get("kickoff_madrid"), f"{r.get('country')} / {r.get('league')}",
            f"{r['home']} – {r['away']}", e["cause"], e["technical"], e["candidate_url"])) + " |")
    lines += ["", "## Comandos", ""]
    for r in ordered:
        e = explain_bwin_pending(r)
        lines += [f"**{r['home']} – {r['away']}**", "", "```bash", e["command"], "```", ""]
    if blocked:
        lines += ["## Bloqueados por horario (no se pueden enlazar para esta corrida)", "",
                  "| Fixture ID | Partido | Motivo |", "|---:|---|---|"]
        for r in blocked:
            lines.append(f"| `{r['fixture_id']}` | {_cell(r['home'])} – {_cell(r['away'])} | {_cell(r.get('temporal_reason'))} |")
    return lines


TIERS = ("1", "2", "cup", "amistoso", "descartar")


def append_registry_entry(
    registry_path: Path, major_doc: dict[str, Any], league_id: int, tier: str, evidence: str,
) -> dict[str, Any]:
    """Añade al registro una competición vista en REVIEW.

    `tier`: '1' | '2' (liga nacional), 'cup' (copa nacional absoluta), 'amistoso' (amistoso de clubes:
    se admite y se ve aparte) o 'descartar' (no se quiere: se excluye en todas las temporadas, también las
    futuras, para que no vuelva a aparecer en REVIEW).
    """
    tier = str(tier).lower()
    if tier not in TIERS:
        raise ValueError("TIER_MUST_BE_1_2_CUP_AMISTOSO_OR_DESCARTAR")
    if not evidence.strip():
        raise ValueError("EVIDENCE_REQUIRED")
    rows = [r for r in major_doc.get("review") or [] if r.get("league_id") == league_id]
    if not rows:
        raise ValueError(f"LEAGUE_ID_NOT_IN_REVIEW:{league_id}")
    seasons = {(r.get("country"), r.get("season"), r.get("league")) for r in rows}
    if len(seasons) != 1:
        raise ValueError(f"LEAGUE_ID_AMBIGUOUS:{sorted(map(str, seasons))}")
    country, season, league = next(iter(seasons))
    gender = rows[0].get("gender") if rows[0].get("gender") in ("M", "F") else "M"
    text = registry_path.read_text(encoding="utf-8")
    for e in json.loads(text)["competitions"]:
        if e["league_id"] == league_id and e["country"] == country and e["season"] in (season, None):
            raise ValueError(f"ALREADY_IN_REGISTRY:{league_id}")
    if tier == "descartar":
        entry = {
            "provider": "API_FOOTBALL", "league_id": league_id, "country": country, "names": [league],
            "gender": gender, "season": None,  # null = todas las temporadas
            "type": "DISCARDED", "national_tier": None, "level": None,
            "evidence": f"User-discarded in phase1 review (all seasons): {evidence.strip()}",
        }
    else:
        entry = {
            "provider": "API_FOOTBALL", "league_id": league_id, "country": country, "names": [league],
            "gender": gender, "season": season,
            "type": {"cup": "NATIONAL_CUP", "amistoso": "FRIENDLY"}.get(tier, "LEAGUE"),
            "national_tier": int(tier) if tier in ("1", "2") else None,
            "level": "SENIOR", "evidence": f"User-confirmed in phase1 review: {evidence.strip()}",
        }
    # Inserción textual con el estilo del archivo: no reformatea las entradas existentes.
    body = json.dumps(entry, ensure_ascii=False, indent=2)
    body = "\n".join("    " + ln for ln in body.splitlines())
    marker = text.rstrip().rfind("\n  ]")
    if marker < 0:
        raise ValueError("REGISTRY_FORMAT_UNEXPECTED")
    new_text = text[:marker] + ",\n" + body + text[marker:]
    json.loads(new_text)  # valida antes de escribir
    tmp = registry_path.with_suffix(".json.tmp")
    tmp.write_text(new_text, encoding="utf-8")
    tmp.replace(registry_path)
    return entry
