"""Mantenimiento del registro de competiciones (decisión del usuario, 2026-12-16).

Ligas y copas de países poco conocidos se aceptaron en su día «por si había cuota» y casi nunca aparecen en
la casa (Bwin/YoSports): el escaneo las deja en `PENDING_MANUAL / NOT_FOUND_IN_SCANNED_PAGES` corrida tras
corrida. Este módulo permite revisarlas y decidir sin editar `config/competition_registry.json` a mano:

* `build_overview`: cada competición del registro con su cobertura medida en las corridas guardadas
  (`outputs/discovery/*/prospective_trial/bwin/bwin_scan_reconciliation.json`): partidos vistos, con evento
  en la casa, sin evento, tasa y última vez que apareció. Solo lectura, sin red.
* `apply_action`: `descartar` (se excluye en todas las temporadas y guarda las entradas originales para poder
  restaurarlas), `reactivar` (restaura lo guardado, o crea una entrada nueva con `tier`) y `conservar`
  (marca «revisada, la quiero» para que deje de sugerirse).

La edición es textual: las entradas que no se tocan conservan byte a byte su formato.
La sugerencia es solo una sugerencia: nada se descarta sin una orden explícita.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REGISTRY_RELATIVE = "config/competition_registry.json"
DISCOVERY_GLOB = "outputs/discovery/*/prospective_trial/bwin/bwin_scan_reconciliation.json"

# Umbrales de la sugerencia (provisionales; se miden con las corridas reales).
SUGGEST_MIN_FIXTURES = 3   # partidos elegibles vistos sin ningún evento en la casa
SUGGEST_MIN_RUNS = 2       # en al menos dos corridas distintas
REVIEW_MIN_FIXTURES = 6    # con pocos aciertos (< REVIEW_MAX_RATE) se marca para revisar
REVIEW_MAX_RATE = 0.25

ACTIONS = ("descartar", "reactivar", "conservar")
TIERS = ("1", "2", "cup", "amistoso")

TYPE_LABELS = {
    "LEAGUE": "Liga", "NATIONAL_CUP": "Copa nacional", "NATIONAL_OFFICIAL": "Selecciones oficial",
    "NATIONAL_FRIENDLY": "Amistoso de selecciones", "FRIENDLY": "Amistoso de clubes",
    "CLUB_FRIENDLY": "Amistoso de clubes (excluido)", "DISCARDED": "Descartada",
}


# ───────────────────────────── lectura del registro (textual) ─────────────────────────────

def _scan_objects(text: str) -> tuple[int, int, list[tuple[int, int]]]:
    """Posiciones de `competitions`: (inicio tras «[», posición de «]», [(ini, fin) de cada objeto])."""
    key = text.index('"competitions"')
    start = text.index("[", key) + 1
    spans: list[tuple[int, int]] = []
    depth, in_str, esc, obj_start = 0, False, False, -1
    i = start
    while i < len(text):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                obj_start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                spans.append((obj_start, i + 1))
        elif ch == "]" and depth == 0:
            return start, i, spans
        i += 1
    raise ValueError("REGISTRY_FORMAT_UNEXPECTED")


def _load(registry_path: Path) -> tuple[str, int, int, list[tuple[int, int]], list[dict[str, Any]]]:
    text = registry_path.read_text(encoding="utf-8")
    start, end, spans = _scan_objects(text)
    entries = [json.loads(text[a:b]) for a, b in spans]
    return text, start, end, spans, entries


def _render(entry: dict[str, Any]) -> str:
    body = json.dumps(entry, ensure_ascii=False, indent=2)
    return "\n".join(("    " + ln) if n else ln for n, ln in enumerate(body.splitlines()))


def _write(registry_path: Path, text: str, start: int, end: int, blocks: list[str]) -> None:
    inner = ",\n".join("    " + b for b in blocks)
    new_text = text[:start] + "\n" + inner + "\n  " + text[end:]
    json.loads(new_text)  # valida antes de escribir
    tmp = registry_path.with_suffix(".json.tmp")
    tmp.write_text(new_text, encoding="utf-8")
    tmp.replace(registry_path)


def _block_texts(text: str, spans: list[tuple[int, int]]) -> list[str]:
    return [text[a:b] for a, b in spans]


# ───────────────────────────── cobertura medida ─────────────────────────────

def coverage_stats(root: Path) -> dict[int, dict[str, Any]]:
    """Por `league_id`: partidos elegibles vistos y cuántos tenían evento en la casa, de todas las corridas."""
    acc: dict[int, dict[str, Any]] = defaultdict(lambda: {
        "fixtures_vistos": 0, "con_evento": 0, "sin_evento": 0, "corridas": set(), "corridas_con_evento": set(),
        "ultima_vista": None, "ultimo_evento": None, "por_casa": defaultdict(lambda: [0, 0]),
    })
    runs_scanned = 0
    for path in sorted(root.glob(DISCOVERY_GLOB)):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        run_dir = path.parents[2]
        run = run_dir.name
        runs_scanned += 1
        casa = "bwin"
        try:
            casa = json.loads((run_dir / "casa.json").read_text(encoding="utf-8")).get("casa") or "bwin"
        except (OSError, ValueError):
            pass
        for row in doc.get("all") or []:
            lid = row.get("league_id")
            if not isinstance(lid, int):
                continue
            s = acc[lid]
            found = row.get("bwin_state") == "VERIFIED"
            kick = str(row.get("kickoff_madrid") or "")[:10] or None
            s["fixtures_vistos"] += 1
            s["con_evento" if found else "sin_evento"] += 1
            s["corridas"].add(run)
            s["por_casa"][casa][0] += 1
            if found:
                s["corridas_con_evento"].add(run)
                s["por_casa"][casa][1] += 1
                s["ultimo_evento"] = max(filter(None, [s["ultimo_evento"], kick]), default=None)
            s["ultima_vista"] = max(filter(None, [s["ultima_vista"], kick]), default=None)
    out: dict[int, dict[str, Any]] = {}
    for lid, s in acc.items():
        seen = s["fixtures_vistos"]
        out[lid] = {
            "fixtures_vistos": seen, "con_evento": s["con_evento"], "sin_evento": s["sin_evento"],
            "tasa_evento": round(s["con_evento"] / seen, 3) if seen else None,
            "corridas": len(s["corridas"]), "corridas_con_evento": len(s["corridas_con_evento"]),
            "ultima_vista": s["ultima_vista"], "ultimo_evento": s["ultimo_evento"],
            "por_casa": {c: {"vistos": v[0], "con_evento": v[1]} for c, v in s["por_casa"].items()},
        }
    out["__meta__"] = {"corridas_analizadas": runs_scanned}  # type: ignore[assignment]
    return out


def _suggestion(estado: str, stats: dict[str, Any] | None, maintenance: dict[str, Any] | None) -> tuple[str, str]:
    """(`SUGERIR_DESCARTE` | `REVISAR` | `OK` | `CONSERVADA` | `SIN_DATOS` | `DESCARTADA`, motivo legible)."""
    if estado == "DESCARTADA":
        return "DESCARTADA", "Ya descartada"
    if maintenance and maintenance.get("decision") == "KEEP":
        return "CONSERVADA", "Marcada como «la quiero»" + (f": {maintenance['note']}" if maintenance.get("note") else "")
    if not stats or not stats.get("fixtures_vistos"):
        return "SIN_DATOS", "Aún no ha salido ningún partido en las corridas guardadas"
    seen, found, runs = stats["fixtures_vistos"], stats["con_evento"], stats["corridas"]
    if found == 0 and seen >= SUGGEST_MIN_FIXTURES and runs >= SUGGEST_MIN_RUNS:
        return "SUGERIR_DESCARTE", f"{seen} partidos en {runs} corridas y ninguno estaba en la casa"
    if seen >= REVIEW_MIN_FIXTURES and (stats["tasa_evento"] or 0) < REVIEW_MAX_RATE:
        return "REVISAR", f"Solo {found} de {seen} partidos estaban en la casa ({round(100 * found / seen)} %)"
    if found == 0:
        return "OK", f"{seen} partido(s) visto(s) sin evento, aún poca muestra"
    return "OK", f"{found} de {seen} partidos estaban en la casa"


def _group(entries: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for e in entries:
        grouped[e["league_id"]].append(e)
    return grouped


def catalog_leagues(root: Path) -> dict[int, dict[str, Any]]:
    """Ligas que el filtro admite por el catálogo fijo de `filter_major_leagues.CATALOG_BY_COUNTRY` (sin entrada
    en el registro). Solo las que ya salieron en alguna corrida, porque el nombre exacto de la competición sale
    de ahí (el registro casa por país + id + nombre). Ejemplo: Mauritania · Premier League (762)."""
    try:
        from filter_major_leagues import CATALOG_BY_COUNTRY
    except Exception:  # noqa: BLE001 - sin el catálogo no hay nada que añadir
        return {}
    wanted = {lid: country for country, ids in CATALOG_BY_COUNTRY.items() for lid in ids}
    found: dict[int, dict[str, Any]] = {}
    for path in sorted(root.glob(DISCOVERY_GLOB)):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for row in doc.get("all") or []:
            lid = row.get("league_id")
            if lid in wanted and row.get("country") == wanted[lid] and row.get("league"):
                found[lid] = {"country": row["country"], "name": row["league"], "gender": row.get("gender") or "M"}
    return found


def build_overview(root: Path) -> dict[str, Any]:
    """Una fila por competición (league_id) con su estado, tipo, cobertura medida y sugerencia."""
    registry_path = root / REGISTRY_RELATIVE
    _, _, _, _, entries = _load(registry_path)
    stats = coverage_stats(root)
    meta = stats.pop("__meta__", {})  # type: ignore[arg-type]
    rows: list[dict[str, Any]] = []
    for lid, group in _group(entries).items():
        discarded = [e for e in group if e["type"] == "DISCARDED"]
        live = [e for e in group if e["type"] != "DISCARDED"]
        main = (live or discarded)[0]
        estado = "DESCARTADA" if discarded and not live else "ACTIVA"
        maintenance = next((e["maintenance"] for e in group if e.get("maintenance")), None)
        st = stats.get(lid)
        sug, motivo = _suggestion(estado, st, maintenance)
        names = sorted({n for e in group for n in e.get("names") or []})
        seasons = sorted({e["season"] for e in live if e.get("season") is not None})
        restore = next((e["restore"] for e in discarded if e.get("restore")), None)
        rows.append({
            "league_id": lid, "pais": main["country"], "nombre": names[0] if names else str(lid), "nombres": names,
            "genero": main.get("gender"), "tipo": main["type"] if live else (restore[0]["type"] if restore else "DISCARDED"),
            "tipo_label": TYPE_LABELS.get(main["type"] if live else "DISCARDED", main["type"]),
            "nivel_nacional": main.get("national_tier"), "temporadas": seasons, "estado": estado,
            "evidencia": main.get("evidence"), "mantenimiento": maintenance,
            "restaurable": bool(restore) or any(e.get("catalog_origin") for e in discarded), "cobertura": st, "sugerencia": sug, "motivo_sugerencia": motivo,
        })
    registered = {r["league_id"] for r in rows}
    for lid, info in catalog_leagues(root).items():
        if lid in registered:
            continue
        st = stats.get(lid)
        sug, motivo = _suggestion("ACTIVA", st, None)
        rows.append({
            "league_id": lid, "pais": info["country"], "nombre": info["name"], "nombres": [info["name"]],
            "genero": info["gender"], "tipo": "LEAGUE", "tipo_label": "Liga (catálogo fijo)",
            "nivel_nacional": 1, "temporadas": [], "estado": "ACTIVA",
            "evidencia": "Admitida por el catálogo fijo de primeras divisiones, sin entrada en el registro",
            "mantenimiento": None, "restaurable": False, "cobertura": st, "sugerencia": sug, "motivo_sugerencia": motivo,
        })
    order = {"SUGERIR_DESCARTE": 0, "REVISAR": 1, "SIN_DATOS": 2, "OK": 3, "CONSERVADA": 4, "DESCARTADA": 5}
    rows.sort(key=lambda r: (order[r["sugerencia"]], -(r["cobertura"] or {}).get("fixtures_vistos", 0), r["pais"], r["nombre"]))
    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        counts[r["sugerencia"]] += 1
    return {
        "schema_version": "1.0-league-maintenance",
        "corridas_analizadas": meta.get("corridas_analizadas", 0),
        "umbrales": {"sugerir_descarte": f">= {SUGGEST_MIN_FIXTURES} partidos en >= {SUGGEST_MIN_RUNS} corridas y 0 en la casa",
                     "revisar": f">= {REVIEW_MIN_FIXTURES} partidos y < {int(REVIEW_MAX_RATE * 100)} % en la casa"},
        "totales": {"competiciones": len(rows), "activas": sum(r["estado"] == "ACTIVA" for r in rows),
                    "descartadas": sum(r["estado"] == "DESCARTADA" for r in rows), **dict(counts)},
        "paises": sorted({r["pais"] for r in rows}),
        "competiciones": rows,
    }


# ───────────────────────────── acciones ─────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _new_entry(template: dict[str, Any], tier: str, season: int, evidence: str) -> dict[str, Any]:
    return {
        "provider": template.get("provider", "API_FOOTBALL"), "league_id": template["league_id"],
        "country": template["country"], "names": template["names"], "gender": template.get("gender") or "M",
        "season": season, "type": {"cup": "NATIONAL_CUP", "amistoso": "FRIENDLY"}.get(tier, "LEAGUE"),
        "national_tier": int(tier) if tier in ("1", "2") else None, "level": "SENIOR",
        "evidence": f"User-confirmed in league maintenance: {evidence}",
    }


def apply_action(registry_path: Path, league_ids: list[int], action: str, *, evidence: str = "",
                 tier: str | None = None, season: int | None = None) -> list[dict[str, Any]]:
    """Aplica `action` a cada `league_id` en una sola escritura. Devuelve un resultado por liga.

    Falla entero (sin escribir) si alguna liga no existe o no admite la acción.
    """
    if action not in ACTIONS:
        raise ValueError("ACTION_MUST_BE_DESCARTAR_REACTIVAR_OR_CONSERVAR")
    if not league_ids:
        raise ValueError("LEAGUE_IDS_REQUIRED")
    evidence = evidence.strip().strip("“”\"'")
    if action == "descartar" and not evidence:
        raise ValueError("EVIDENCE_REQUIRED")
    if tier is not None and tier not in TIERS:
        raise ValueError("TIER_MUST_BE_1_2_CUP_OR_AMISTOSO")
    text, start, end, spans, entries = _load(registry_path)
    blocks = _block_texts(text, spans)
    results: list[dict[str, Any]] = []
    for lid in dict.fromkeys(league_ids):
        idx = [i for i, e in enumerate(entries) if e["league_id"] == lid]
        if not idx:
            info = catalog_leagues(registry_path.parent.parent).get(lid) if action in ("descartar", "conservar") else None
            if not info:
                raise ValueError(f"LEAGUE_ID_NOT_IN_REGISTRY:{lid}")
            if action == "conservar":
                # «La quiero»: entrada explícita de primera división (la misma admisión que daba el catálogo)
                # con la marca KEEP, para que deje de sugerirse.
                mark = {"decision": "KEEP", "at": _now_iso()}
                if evidence:
                    mark["note"] = evidence
                entry = {
                    "provider": "API_FOOTBALL", "league_id": lid, "country": info["country"], "names": [info["name"]],
                    "gender": info["gender"], "season": None, "type": "LEAGUE", "national_tier": 1, "level": "SENIOR",
                    "evidence": "Kept in league maintenance (catalog-admitted first division)",
                    "catalog_origin": True, "maintenance": mark,
                }
                blocks.append(_render(entry))
                entries.append(entry)
                results.append({"league_id": lid, "competicion": f"{info['country']} · {info['name']}", "accion": action,
                                "entradas_antes": 0, "entradas_despues": 1})
                continue
            # Liga admitida solo por el catálogo fijo: se descarta con una entrada DISCARDED (el filtro la
            # mira antes que el catálogo). `catalog_origin` permite «reactivar» quitándola sin más.
            entry = {
                "provider": "API_FOOTBALL", "league_id": lid, "country": info["country"], "names": [info["name"]],
                "gender": info["gender"], "season": None, "type": "DISCARDED", "national_tier": None, "level": None,
                "evidence": f"User-discarded in league maintenance (all seasons): {evidence}",
                "discarded_at": _now_iso(), "catalog_origin": True, "restore": [],
            }
            blocks.append(_render(entry))
            entries.append(entry)
            results.append({"league_id": lid, "competicion": f"{info['country']} · {info['name']}", "accion": action,
                            "entradas_antes": 0, "entradas_despues": 1})
            continue
        group = [entries[i] for i in idx]
        if len({e["country"] for e in group}) != 1:
            raise ValueError(f"LEAGUE_ID_AMBIGUOUS:{lid}")
        discarded = [e for e in group if e["type"] == "DISCARDED"]
        live = [e for e in group if e["type"] != "DISCARDED"]
        names = list(dict.fromkeys(n for e in group for n in e.get("names") or []))
        label = f"{group[0]['country']} · {names[0] if names else lid}"

        if action == "descartar":
            if not live:
                raise ValueError(f"ALREADY_DISCARDED:{lid}")
            entry = {
                "provider": group[0].get("provider", "API_FOOTBALL"), "league_id": lid, "country": group[0]["country"],
                "names": names, "gender": group[0].get("gender") or "M", "season": None, "type": "DISCARDED",
                "national_tier": None, "level": None,
                "evidence": f"User-discarded in league maintenance (all seasons): {evidence}",
                "discarded_at": _now_iso(),
                "restore": [{k: v for k, v in e.items() if k != "maintenance"} for e in live],
            }
            new_entries = [entry]
        elif action == "reactivar":
            if not discarded:
                raise ValueError(f"NOT_DISCARDED:{lid}")
            restore = next((e["restore"] for e in discarded if e.get("restore")), None)
            if not tier and any(e.get("catalog_origin") for e in discarded):
                new_entries = []  # volvía a admitirla el catálogo fijo: basta con quitar la entrada
            elif tier:
                if not (season or restore):
                    season = datetime.now(timezone.utc).year
                seasons = [season] if season else sorted({e["season"] for e in restore or [] if e.get("season")}, reverse=True)[:1]
                new_entries = [_new_entry(discarded[0], tier, seasons[0] if seasons else datetime.now(timezone.utc).year,
                                          evidence or "reactivada")]
            elif restore:
                new_entries = restore
            else:
                raise ValueError(f"TIER_REQUIRED_NO_SAVED_ENTRIES:{lid}")
        else:  # conservar
            if not live:
                raise ValueError(f"DISCARDED_CANNOT_BE_KEPT:{lid}")
            mark = {"decision": "KEEP", "at": _now_iso()}
            if evidence:
                mark["note"] = evidence
            new_entries = [{**e, "maintenance": mark} for e in live]

        new_blocks = [_render(e) for e in new_entries]
        # Sustituye en el sitio de la primera entrada; el resto de la liga se retira.
        blocks[idx[0]:idx[0] + 1] = new_blocks
        shift = len(new_blocks) - 1
        for later in idx[1:]:
            blocks[later + shift] = ""
        entries[idx[0]:idx[0] + 1] = new_entries
        for later in idx[1:]:
            entries[later + shift] = {"league_id": None, "type": "REMOVED"}
        # Compacta tras cada liga para que los índices de la siguiente sigan siendo válidos.
        keep = [i for i, e in enumerate(entries) if e["type"] != "REMOVED"]
        blocks = [blocks[i] for i in keep]
        entries = [entries[i] for i in keep]
        results.append({"league_id": lid, "competicion": label, "accion": action,
                        "entradas_antes": len(group), "entradas_despues": len(new_entries)})
    _write(registry_path, text, start, end, blocks)
    return results
