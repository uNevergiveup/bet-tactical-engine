#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""YoSports discovery PREMATCH (V0.1): partidos de YoSports cruzados con API-Football.

Equivalente a ``bwin_discovery.py`` para YoSports.es (cliente Kambi, operador
``yosportses``). Abre la web pública con Playwright, deja que la propia página
cargue sus listados de fútbol y lee esos JSON (``listView``) en lugar de
recorrer el DOM. Cada evento trae ID, local/visitante, inicio absoluto en UTC
y país/competición, así que la hora se verifica sin cuentas atrás.

Reglas iguales a Bwin: nunca inventa IDs, no inicia sesión, no toca el cupón y
no declara una identidad verificada sin nombres + categoría + competición +
hora absoluta (±15 min).

Uso:
  python yosports_discovery.py --input fixtures.json --date 2026-12-09 --top 0 \
      --output-dir outputs/yosports_discovery/2026-12-09 --headless
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from bwin_discovery import (TZ, category_compatibility, competition_similarity, local_kickoff, norm,
                            read_candidates, team_order_status, team_similarity)
import yosports_kambi as yk

SCHEMA = "0.1-yosports-discovery"
FOOTBALL_ROUTE = "#/filter/football"
NAME_THRESHOLD = 0.82
KICKOFF_TOLERANCE_MIN = 15
# API-Football (inglés) -> termKey de país en Kambi cuando no coincide al normalizar.
COUNTRY_TERM_KEYS = {
    "usa": "usa", "united states": "usa", "south korea": "south_korea", "korea republic": "south_korea",
    "czech republic": "czech_republic", "czechia": "czech_republic", "world": "",
}


def country_term_key(country: str) -> str:
    key = norm(country)
    return COUNTRY_TERM_KEYS.get(key, key.replace(" ", "_"))


def evidence_text(event: dict) -> str:
    return f'{event.get("home", "")} - {event.get("away", "")} | {event.get("text", "")}'


def match_catalog(fixture: dict, catalog: list[dict]) -> list[dict]:
    """Candidatos por nombre de equipos; descarta directos, orden invertido y categoría incompatible."""
    candidates = []
    for e in catalog:
        if e.get("state") and e["state"] not in yk.PREMATCH_STATES:
            continue
        evidence = evidence_text(e)
        home = max(team_similarity(fixture["home"], e.get("home", "")),
                   team_similarity(fixture["home"], e.get("english_name", "")))
        away = max(team_similarity(fixture["away"], e.get("away", "")),
                   team_similarity(fixture["away"], e.get("english_name", "")))
        if min(home, away) < NAME_THRESHOLD:
            continue
        order = team_order_status(fixture["home"], fixture["away"],
                                  f'{e.get("home", "")} {e.get("away", "")}')
        if order == "UNKNOWN":
            order = team_order_status(fixture["home"], fixture["away"], e.get("english_name", ""))
        if order in {"AWAY_HOME_CONFLICT", "AWAY_HOME_TOKEN_CONFLICT"}:
            continue
        category = category_compatibility(fixture, evidence)
        if category in {"GENDER_CONFLICT", "NON_ADULT_CONFLICT"}:
            continue
        league = str(fixture.get("league") or "")
        competition = None
        if league:
            competition = max(competition_similarity(league, e.get("competition", "")),
                              competition_similarity(league, e.get("competition_english", "")))
        candidates.append({**e, "name_score": round((home + away) / 2, 4), "home_similarity": home,
                           "away_similarity": away, "team_order_status": order,
                           "category_compatibility": category, "competition_similarity": competition})
    return sorted(candidates, key=lambda i: i["name_score"], reverse=True)


def summarize(fixture: dict, possible: list[dict]) -> dict:
    out = {**fixture, "bookmaker": yk.BOOKMAKER, "status": "NOT_FOUND_IN_SCANNED_PAGES",
           "event_id": None, "event_url": None, "yosports_event_id": None, "yosports_url": None,
           "candidates_found": len(possible), "alternatives": [], "identity_status": "NOT_VERIFIED"}
    out.pop("bwin_event_id", None)
    if not possible:
        return out
    out["alternatives"] = [{"event_id": i["event_id"], "url": i["event_url"], "score": i["name_score"],
                            "start_madrid": i.get("start_madrid"), "text": i["text"][:160]}
                           for i in possible[:5]]
    if len(possible) > 1 and possible[0]["name_score"] - possible[1]["name_score"] < 0.05:
        out["status"] = "AMBIGUOUS_MULTIPLE_EVENTS"
        return out
    winner = possible[0]
    if winner["name_score"] < 0.94:
        out["status"] = "LOW_CONFIDENCE_REVIEW"
        return out
    out.update({"status": "POSSIBLE_EVENT_FOUND", "event_id": winner["event_id"], "event_url": winner["event_url"],
                "yosports_event_id": winner["event_id"], "yosports_url": winner["event_url"],
                "name_match_score": winner["name_score"], "team_order_status": winner["team_order_status"],
                "category_compatibility": winner["category_compatibility"],
                "competition_similarity": winner["competition_similarity"],
                "yosports_competition": winner.get("competition"), "yosports_country": winner.get("country"),
                "yosports_start_madrid": winner.get("start_madrid")})
    expected = local_kickoff(fixture.get("kickoff_madrid"))
    observed = local_kickoff(winner.get("start_utc"))
    diff = round(abs((expected - observed).total_seconds()) / 60, 1) if expected and observed else None
    gender = str(fixture.get("gender") or "UNKNOWN").upper()
    category_ok = ((gender == "M" and winner["category_compatibility"] == "COMPATIBLE_OR_UNKNOWN") or
                   (gender == "F" and winner["category_compatibility"] == "FEMALE_CORROBORATED"))
    comp = winner["competition_similarity"]
    competition_ok = isinstance(comp, (int, float)) and comp >= NAME_THRESHOLD
    out["kickoff_difference_minutes"] = diff
    out["time_evidence_type"] = "ABSOLUTE_KAMBI_START" if observed else "NONE"
    out["supporting_identity_checks"] = {"category_compatible": category_ok, "competition_compatible": competition_ok}
    if diff is None:
        identity = "NAME_MATCH_TIME_NOT_MACHINE_VERIFIED"
        out["status"] = "EVENT_FOUND_NEEDS_TIME_CONFIRMATION"
    elif diff > KICKOFF_TOLERANCE_MIN:
        identity = "KICKOFF_MISMATCH_REVIEW"
        out["status"] = "EVENT_REQUIRES_REVIEW"
    elif not (category_ok and competition_ok):
        identity = "CATEGORY_OR_COMPETITION_UNVERIFIED"
        out["status"] = "EVENT_REQUIRES_REVIEW"
    else:
        identity = "NAME_AND_ABSOLUTE_TIME_MATCH"
        out["status"] = "IDENTITY_VERIFIED_AUTOMATICALLY"
    out["identity_status"] = identity
    return out


def write_reports(folder: Path, payload: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "yosports_discovery.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                                                    encoding="utf-8")
    fields = ["fixture_id", "home", "away", "kickoff_madrid", "league", "status", "identity_status",
              "yosports_event_id", "yosports_url", "yosports_start_madrid", "kickoff_difference_minutes",
              "candidates_found", "name_match_score"]
    with (folder / "yosports_discovery.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in payload["matches"]:
            writer.writerow({k: row.get(k) for k in fields})
    (folder / "catalog_observed.json").write_text(
        json.dumps(payload.get("catalog_observed", []), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# YoSports discovery PREMATCH — resultado", "",
             f"Fecha de ejecución UTC: {payload['generated_at_utc']}",
             f"Día filtrado (Madrid): {payload.get('date_filter') or 'todos'}",
             f"Partidos observados en el catálogo: {len(payload.get('catalog_observed', []))}", "",
             "| Fixture API | Encuentro | Estado | Event ID YoSports | Δ inicio (min) |", "|---|---|---|---|---:|"]
    for row in payload["matches"]:
        lines.append(f"| {row['fixture_id']} | {row['home']} – {row['away']} | {row['status']} | "
                     f"{row.get('yosports_event_id') or '—'} | {row.get('kickoff_difference_minutes', '—')} |")
    lines += ["", "La hora de YoSports es el inicio absoluto (UTC) que publica Kambi para el evento.",
              "Si no aparece el encuentro, significa 'no encontrado en los listados consultados', "
              "NO 'YoSports no lo ofrece'.", ""]
    (folder / "yosports_discovery.md").write_text("\n".join(lines), encoding="utf-8")


class KambiCapture:
    """Guarda los JSON de listView que la página recibe de Kambi."""

    def __init__(self):
        self.captures: list[tuple[str, object, str]] = []
        self.errors: list[str] = []

    def __call__(self, response):
        if not yk.is_listview_url(response.url):
            return
        try:
            self.captures.append((response.url, response.json(), datetime.now(timezone.utc).isoformat()))
        except Exception as exc:  # cuerpo no JSON / cancelado
            self.errors.append(f"{response.url[:160]}: {type(exc).__name__}")


def open_sportsbook(page, timeout: int) -> None:
    """Carga yosports.es y espera al cliente Kambi (#KambiBC).

    Un navegador nuevo ve la portada de bienvenida (sin sportsbook) hasta que
    existe la cookie ``splash_page=1``, la misma que deja la web al pulsar
    "Apuestas". ``cookies_policy=2`` equivale a "RECHAZAR" en el banner.
    """
    page.context.add_cookies([
        {"name": "splash_page", "value": "1", "domain": "www.yosports.es", "path": "/"},
        {"name": "cookies_policy", "value": "2", "domain": "www.yosports.es", "path": "/"},
    ])
    page.goto(yk.SITE + "/", wait_until="domcontentloaded", timeout=timeout)
    try:
        page.locator("#KambiBC").wait_for(timeout=15000)
    except Exception:
        # Si la web cambia la cookie, el enlace visible "Apuestas" abre el sportsbook.
        page.locator("a.quick_menu_apuestas:visible").first.click(timeout=5000)
        page.locator("#KambiBC").wait_for(timeout=timeout)


def load_route(page, capture: KambiCapture, route: str, timeout: int) -> dict:
    before = len(capture.captures)
    diag = {"route": route, "status": "OK", "listviews": 0}
    try:
        with page.expect_response(lambda r: yk.is_listview_url(r.url), timeout=timeout):
            page.evaluate("h => { window.location.hash = h; }", route)
        page.wait_for_timeout(1200)  # respuestas secundarias del mismo listado
    except Exception as exc:
        diag.update(status="ERROR", error=f"{type(exc).__name__}: {exc}"[:300])
    diag["listviews"] = len(capture.captures) - before
    return diag


def with_bwin_aliases(row: dict) -> dict:
    """Campos históricos del pipeline: ``bwin_event_id``/``bwin_url`` = ID/URL de la casa activa."""
    return {**row, "bwin_event_id": row.get("yosports_event_id"), "bwin_url": row.get("yosports_url"),
            "scanned_at_utc": row.get("scanned_at_utc") or datetime.now(timezone.utc).isoformat()}


def scan(browser, fixtures: list[dict], *, timeout: int = 30000, date: str | None = None,
         routes: list[str] | tuple[str, ...] = (), country_discovery: bool = True,
         max_country_pages: int = 8) -> tuple[list[dict], list[dict], list[str], list[dict]]:
    """Carga los listados de YoSports en ``browser`` y empareja ``fixtures``.

    Devuelve (catálogo, páginas, errores de captura, resultados por fixture).
    """
    capture = KambiCapture()
    pages: list[dict] = []
    context = browser.new_context(locale="es-ES", timezone_id="Europe/Madrid",
                                  viewport={"width": 1440, "height": 1600})
    context.route("**/*", lambda route: route.abort()
                  if route.request.resource_type in {"image", "media", "font"} else route.continue_())
    page = context.new_page()
    page.on("response", capture)
    try:
        try:
            open_sportsbook(page, timeout)
            pages.append({"route": "/", "status": "OK"})
        except Exception as exc:
            pages.append({"route": "/", "status": "ERROR", "error": f"{type(exc).__name__}: {exc}"[:300]})
        if pages[-1]["status"] == "OK":
            for route in [FOOTBALL_ROUTE, *routes]:
                pages.append(load_route(page, capture, route, timeout))
            if country_discovery:
                catalog = yk.filter_catalog_by_date(yk.catalog_from_payloads(capture.captures), date)
                missing = {country_term_key(f.get("country") or "") for f in fixtures if not match_catalog(f, catalog)}
                known = {r["path_term_keys"][1] for r in catalog if len(r.get("path_term_keys", [])) > 2}
                for key in sorted(k for k in missing if k and k not in known)[:max_country_pages]:
                    pages.append(load_route(page, capture, f"{FOOTBALL_ROUTE}/{key}", timeout))
    finally:
        context.close()
    catalog = yk.filter_catalog_by_date(yk.catalog_from_payloads(capture.captures), date)
    results = [summarize(f, match_catalog(f, catalog)) for f in fixtures]
    return catalog, pages, capture.errors, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Descubrimiento verificable de partidos PREMATCH en YoSports.es")
    parser.add_argument("--input", type=Path, required=True, help="fixtures.json, preselection.json o CSV (como Bwin)")
    parser.add_argument("--fixture-id", type=int, action="append", default=[])
    parser.add_argument("--top", type=int, default=0, help="Sin fixture-id: top N futuros; 0=todos")
    parser.add_argument("--date", help="Día YYYY-MM-DD (Madrid) para filtrar el catálogo; por defecto todos")
    parser.add_argument("--route", action="append", default=[],
                        help="Ruta Kambi extra, p. ej. '#/filter/football/spain/la_liga' (repetible)")
    parser.add_argument("--no-country-discovery", action="store_true")
    parser.add_argument("--max-country-pages", type=int, default=8)
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/yosports_discovery/test"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--browser-executable")
    parser.add_argument("--timeout", type=int, default=30000)
    parser.add_argument("--include-past-for-debug", action="store_true")
    args = parser.parse_args(argv)
    if args.top < 0:
        parser.error("--top debe ser >=0")
    if args.date:
        try:
            datetime.strptime(args.date, "%Y-%m-%d")
        except ValueError:
            parser.error("--date debe ser YYYY-MM-DD")
    now = datetime.now(timezone.utc).astimezone(TZ)
    try:
        chosen, skipped = read_candidates(args.input, args.fixture_id, args.top, args.include_past_for_debug, now)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    for row in skipped:
        row.pop("bwin_event_id", None)
        row.update(bookmaker=yk.BOOKMAKER, yosports_event_id=None)
    print(f"Selección: {len(chosen)} para buscar · {len(skipped)} omitidos (ya iniciados/sin hora)", file=sys.stderr)
    base_payload = {"schema_version": SCHEMA, "bookmaker": yk.BOOKMAKER, "operator": yk.OPERATOR,
                    "source_input": str(args.input), "date_filter": args.date,
                    "user_time_reference": "Europe/Madrid", "prematch_only": not args.include_past_for_debug}
    if not chosen:
        write_reports(args.output_dir, {**base_payload, "generated_at_utc": datetime.now(timezone.utc).isoformat(),
                                        "catalog_observed": [], "pages": [], "matches": skipped})
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Falta Playwright: pip install playwright && python -m playwright install chromium", file=sys.stderr)
        return 3
    with sync_playwright() as p:
        kwargs = {"headless": args.headless, "args": ["--disable-blink-features=AutomationControlled"]}
        if args.browser_executable:
            kwargs["executable_path"] = args.browser_executable
        browser = p.chromium.launch(**kwargs)
        try:
            catalog, pages, capture_errors, results = scan(
                browser, chosen, timeout=args.timeout, date=args.date, routes=args.route,
                country_discovery=not args.no_country_discovery, max_country_pages=args.max_country_pages)
        finally:
            browser.close()
    for fixture, result in zip(chosen, results):
        print(f"[{fixture['fixture_id']}] {fixture['home']} - {fixture['away']}: {result['status']}" +
              (f" | yosports={result['yosports_event_id']}" if result["yosports_event_id"] else ""), file=sys.stderr)
    payload = {**base_payload, "generated_at_utc": datetime.now(timezone.utc).isoformat(),
               "methodology": "JSON listView de Kambi cargado por la web pública de YoSports; hora absoluta UTC",
               "pages": pages, "capture_errors": capture_errors, "catalog_observed": catalog,
               "matches": results + skipped}
    write_reports(args.output_dir, payload)
    print(f"Archivos: {args.output_dir / 'yosports_discovery.json'} | .csv | .md | catalog_observed.json",
          file=sys.stderr)
    if not catalog:
        print("AVISO: catálogo vacío; revisa pages[].error en el JSON.", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
