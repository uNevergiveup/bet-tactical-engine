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
from collections import Counter
import csv
import json
import sys
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
import re

from bwin_discovery import (STOP_TOKENS, TZ, category_compatibility, competition_similarity, local_kickoff, norm,
                            read_candidates, team_order_status, team_similarity)
import yosports_kambi as yk

SCHEMA = "0.1-yosports-discovery"
FOOTBALL_ROUTE = "#/filter/football"
NAME_THRESHOLD = 0.82
KICKOFF_TOLERANCE_MIN = 15
# Torneo internacional (API-Football "World"): sin país que comparar, la identidad exige
# nombres casi exactos y la misma hora de inicio absoluta.
INTERNATIONAL_KICKOFF_MIN = 5
MIN_COUNTRY_PAGES = 25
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
    # Kambi y API-Football nombran distinto muchas ligas ("Liga Dimayor"/"Primera A", "Liga F"/
    # "Primera División Femenina"): el país del path de Kambi corrobora la competición.
    fixture_country = country_term_key(fixture.get("country") or "")
    path_keys = winner.get("path_term_keys") or []
    same_country = bool(fixture_country) and len(path_keys) > 2 and path_keys[1] == fixture_country
    international = not fixture_country and diff is not None and diff <= INTERNATIONAL_KICKOFF_MIN \
        and winner["name_score"] >= 0.94
    competition_ok = (isinstance(comp, (int, float)) and comp >= NAME_THRESHOLD) or same_country or international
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
         max_country_pages: int = MIN_COUNTRY_PAGES) -> tuple[list[dict], list[dict], list[str], list[dict]]:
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
                # La portada de fútbol solo trae una selección de partidos: un país que ya aparece
                # ahí puede tener más ligas o partidos en su propia página. Se abre la página de cada
                # país con partidos sin encontrar, empezando por el que más tiene.
                catalog = yk.filter_catalog_by_date(yk.catalog_from_payloads(capture.captures), date)
                missing = Counter(country_term_key(f.get("country") or "") for f in fixtures
                                  if not match_catalog(f, catalog))
                keys = [k for k, _ in sorted(missing.items(), key=lambda kv: (-kv[1], kv[0])) if k]
                for key in keys[:max_country_pages]:
                    result = load_route(page, capture, f"{FOOTBALL_ROUTE}/{key}", timeout)
                    if result["status"] == "ERROR":
                        result = load_route(page, capture, f"{FOOTBALL_ROUTE}/{key}", timeout)
                        result["retried"] = True
                    pages.append(result)
    finally:
        context.close()
    catalog = yk.filter_catalog_by_date(yk.catalog_from_payloads(capture.captures), date)
    results = [summarize(f, match_catalog(f, catalog)) for f in fixtures]
    return catalog, pages, capture.errors, results



def fetch_event(browser, event_id: str, timeout: int = 30000) -> dict:
    """Abre la página del evento en YoSports y devuelve su fila de catálogo (nombres, inicio UTC, path)."""
    context = browser.new_context(locale="es-ES", timezone_id="Europe/Madrid",
                                  viewport={"width": 1440, "height": 1600})
    context.route("**/*", lambda route: route.abort()
                  if route.request.resource_type in {"image", "media", "font"} else route.continue_())
    page = context.new_page()
    try:
        open_sportsbook(page, timeout)
        with page.expect_response(lambda r: yk.betoffer_event_id(r.url) == str(event_id), timeout=timeout) as info:
            page.evaluate("h => { window.location.hash = h; }", f"#/event/{event_id}")
        response = info.value
        if response.status >= 400:
            raise RuntimeError(f"HTTP {response.status} al abrir el evento {event_id}")
        header = yk.event_header(response.json(), str(event_id))
        if header is None:
            raise RuntimeError(f"YoSports no devolvió el evento {event_id}")
        entry = yk.catalog_entry(header, datetime.now(timezone.utc).isoformat(), response.url.split("?")[0])
        if entry is None:
            raise RuntimeError(f"El evento {event_id} no es de fútbol")
        return entry
    finally:
        context.close()


# Enlace manual: el usuario ya eligió el partido y la hora se exige igual (±15 min), así
# que los nombres se comparan con tolerancia. Formas de club (FC, FK, NK, SK, VfB, CSD...)
# no identifican al equipo.
MANUAL_NAME_THRESHOLD = 0.78
CLUB_AFFIXES = STOP_TOKENS | {
    "fk", "nk", "sk", "hnk", "gnk", "ks", "mks", "bk", "ik", "if", "ff", "aik", "gif", "sv", "vfb", "vfl",
    "tsv", "fsv", "tsg", "ssc", "ss", "as", "us", "asd", "rc", "rcd", "ud", "cs", "csd", "ca", "cd", "sad",
    "sac", "pfc", "kv", "krc", "kaa", "rsc", "ofk", "fsk", "pae", "mfk", "sfc", "fbc", "bsc", "ec", "cp", "esporte",
    "clube",
    # Turquía: "B.B." / "BB" = Büyükşehir Belediyespor (ayuntamiento), no un equipo B.
    "bb", "belediyespor", "buyuksehir", "belediye",
}
# Filiales, categorías inferiores y femenino: si el sobrante de un nombre es uno de estos, es otro equipo.
RESERVE_TOKENS = {"b", "c", "ii", "iii", "2", "reserves", "reserve", "reservas", "res", "youth", "juvenil",
                  "u17", "u18", "u19", "u20", "u21", "u23", "sub17", "sub19", "sub20", "sub21", "sub23",
                  "w", "f", "women", "femenino", "femenina", "frauen"}


# Letras que NFKD no descompone (norm las convertiría en espacio: "Nordsjælland" -> "nordsj lland").
_TRANSLIT = str.maketrans({"æ": "ae", "Æ": "AE", "ø": "o", "Ø": "O", "å": "a", "Å": "A", "ß": "ss",
                           "đ": "d", "Đ": "D", "ł": "l", "Ł": "L", "þ": "th", "Þ": "Th", "ð": "d", "Ð": "D",
                           "œ": "oe", "Œ": "OE", "ı": "i", "ħ": "h", "Ħ": "H"})


def _club_core(name: str) -> list[str]:
    text = re.sub(r"\b(u|sub)\s+(\d{2})\b", r"\1\2", norm(str(name or "").translate(_TRANSLIT)))
    text = re.sub(r"\bb\s+b\b", "bb", text)  # "B.B." llega como "b b" y se leería como filial
    words = text.split()
    core = [w for w in words if w not in CLUB_AFFIXES or w in RESERVE_TOKENS]
    return core or words


_ACRONYM_SKIP = {"de", "del", "la", "las", "el", "los", "do", "da", "dos", "das", "of", "the", "y", "and", "e", "d"}


def _is_acronym(a: list[str], b: list[str]) -> bool:
    """True si un nombre es la sigla (2–5 letras) de las palabras del otro (ej. ABB / Academia del Balompie Boliviano)."""
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) != 1 or len(long) < 2:
        return False
    code = short[0]
    if not (2 <= len(code) <= 5 and code.isalpha()):
        return False
    initials_all = "".join(w[0] for w in long if w)
    initials_content = "".join(w[0] for w in long if w and w not in _ACRONYM_SKIP)
    return code in {initials_all, initials_content}


def _has_reserve_conflict(api_name: str, yo_name: str) -> bool:
    return bool((set(_club_core(api_name)) ^ set(_club_core(yo_name))) & RESERVE_TOKENS)


def _same_domestic_country(fixture: dict, event: dict) -> bool:
    f_key = country_term_key(str(fixture.get("country") or ""))
    if not f_key:
        return False
    e_keys = {
        country_term_key(str(event.get("country_english") or "")),
        country_term_key(str(event.get("country") or "")),
    } | {str(k).lower() for k in (event.get("path_term_keys") or [])}
    return f_key in e_keys


def _load_alias_groups() -> list[frozenset]:
    """Grupos de nombres del mismo club (config/yosports_team_aliases.json); fallo = sin alias."""
    path = Path(__file__).resolve().parent / "config" / "yosports_team_aliases.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if doc.get("schema_version") != "1.0-yosports-team-alias-registry":
        return []
    return [frozenset(" ".join(_club_core(n)) for n in g["names"])
            for g in doc.get("groups", []) if g.get("evidence") and len(g.get("names") or []) >= 2]


ALIAS_GROUPS = _load_alias_groups()


def _in_alias_group(a: list[str], b: list[str]) -> bool:
    ka, kb = " ".join(a), " ".join(b)
    return any(ka in g and kb in g for g in ALIAS_GROUPS)


def shares_distinctive_token(api_name: str, yo_name: str) -> bool:
    """Comparten una palabra propia (plaza o nombre, >= 5 letras) y ninguno es filial/categoría."""
    a, b = set(_club_core(api_name)), set(_club_core(yo_name))
    if (a ^ b) & RESERVE_TOKENS:
        return False
    return any(len(t) >= 5 and not t.isdigit() and t not in RESERVE_TOKENS for t in a & b)


def manual_team_similarity(api_name: str, yo_name: str) -> float:
    """Parecido simétrico entre el nombre de API-Football y el de Yo Sports para un enlace manual.

    Quita formas de club (FC, FK, CF...) y acentos; un nombre contenido en el otro vale si
    lo que sobra no es una filial o categoría (B, II, U19, Women...). Si no, compara siglas,
    alias verificados del descubrimiento automático (Colonia/Köln, Brujas/Brugge...) y
    palabra a palabra con tolerancia ortográfica.
    """
    a, b = _club_core(api_name), _club_core(yo_name)
    if not a or not b:
        return 0.0
    sa, sb = set(a), set(b)
    if sa == sb:
        return 1.0
    if (sa ^ sb) & RESERVE_TOKENS:
        return 0.0
    if _in_alias_group(a, b):
        return 0.95
    small, large = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    if small <= large and any(len(t) >= 4 and not t.isdigit() for t in small):
        return 0.95
    if _is_acronym(a, b):
        return 0.85
    alias = team_similarity(str(api_name or "").translate(_TRANSLIT), str(yo_name or "").translate(_TRANSLIT))
    if alias >= 0.94:
        return round(alias, 4)
    shorter, pool = (a, sb) if len(a) <= len(b) else (b, sa)
    weights = [len(t) for t in shorter]
    words = sum(max(SequenceMatcher(None, t, o).ratio() for o in pool) * w
                for t, w in zip(shorter, weights)) / sum(weights)
    whole = SequenceMatcher(None, " ".join(a), " ".join(b)).ratio()
    # Una palabra propia sin pareja (United/City, Zagreb/Kiev) basta para que sea otro equipo.
    if any(len(t) >= 3 and max(SequenceMatcher(None, t, o).ratio() for o in pool) < 0.75 for t in shorter):
        return round(min(words, whole, 0.6), 4)
    # Palabra a palabra casi idéntica (erratas, transliteraciones); si no, manda la cadena completa.
    return round(words if words >= 0.9 else min(words, whole), 4)


def _fmt_local(moment) -> str:
    return moment.astimezone(TZ).strftime("%d/%m a las %H:%M") if moment else "sin hora"


def _kickoff_problem(expected, observed, diff) -> str:
    if diff is None:
        return "no se pudo comparar la hora de inicio (falta en Yo Sports o en API-Football)"
    gap = f"{diff / 60:.0f} h" if diff >= 120 else f"{diff:.0f} min"
    text = (f"la hora no coincide: Yo Sports lo tiene el {_fmt_local(observed)} y API-Football el "
            f"{_fmt_local(expected)} ({gap} de diferencia; se admiten {KICKOFF_TOLERANCE_MIN} min)")
    if diff >= 24 * 60:
        text += ". Parece otro partido entre los mismos equipos (otra jornada o la ida/vuelta): busca el del día correcto"
    return text


def verify_manual_link(fixture: dict, event: dict) -> dict:
    """Comprueba un enlace pegado a mano: los dos equipos en su orden y la hora de inicio.

    El usuario ya eligió el partido, así que no se exige la competición. Los nombres se
    comparan con tolerancia (``manual_team_similarity``: sin FC/FK/CF, acentos, ni filiales o
    categorías confundidas) porque el inicio absoluto de Kambi (±15 min) se exige igual.
    Devuelve la fila de discovery.
    """
    row = summarize(fixture, [])
    yo_home, yo_away = event.get("home", ""), event.get("away", "")
    english = event.get("english_name", "")

    def side_score(api_name: str, yo_name: str) -> float:
        # El nombre en inglés de Kambi trae los dos equipos: solo vale el criterio literal de siempre.
        literal = team_similarity(api_name, english) if english else 0.0
        return max(manual_team_similarity(api_name, yo_name), literal if literal >= NAME_THRESHOLD else 0.0)

    home = side_score(fixture["home"], yo_home)
    away = side_score(fixture["away"], yo_away)
    crossed = min(manual_team_similarity(fixture["home"], yo_away), manual_team_similarity(fixture["away"], yo_home))
    expected = local_kickoff(fixture.get("kickoff_madrid"))
    observed = local_kickoff(event.get("start_utc"))
    diff = round(abs((expected - observed).total_seconds()) / 60, 1) if expected and observed else None
    category = category_compatibility(fixture, evidence_text(event))
    problems = []
    order = team_order_status(fixture["home"], fixture["away"], f"{yo_home} {yo_away}")
    one_side_anchored = (
        max(home, away) >= 0.90
        and crossed < MANUAL_NAME_THRESHOLD
        and diff is not None and diff <= KICKOFF_TOLERANCE_MIN
        and category not in {"GENDER_CONFLICT", "NON_ADULT_CONFLICT"}
        and not _has_reserve_conflict(fixture["home"], yo_home)
        and not _has_reserve_conflict(fixture["away"], yo_away)
        and _same_domestic_country(fixture, event)
    )
    if min(home, away) < MANUAL_NAME_THRESHOLD and not one_side_anchored:
        if crossed >= MANUAL_NAME_THRESHOLD:
            problems.append(f"local y visitante invertidos: Yo Sports tiene {yo_home} – {yo_away} y "
                            f"API-Football {fixture['home']} – {fixture['away']}")
        else:
            bad = [f"{api} ≠ {yo} ({score:.0%} de parecido)" for api, yo, score in
                   ((fixture["home"], yo_home, home), (fixture["away"], yo_away, away))
                   if score < MANUAL_NAME_THRESHOLD]
            problems.append(f"los equipos no coinciden: Yo Sports tiene {yo_home} – {yo_away} y "
                            f"API-Football {fixture['home']} – {fixture['away']} ({'; '.join(bad)}; "
                            f"se exige {MANUAL_NAME_THRESHOLD:.0%})")
    elif order in {"AWAY_HOME_CONFLICT", "AWAY_HOME_TOKEN_CONFLICT"}:
        problems.append("local y visitante invertidos")
    if diff is None or diff > KICKOFF_TOLERANCE_MIN:
        problems.append(_kickoff_problem(expected, observed, diff))
    if category in {"GENDER_CONFLICT", "NON_ADULT_CONFLICT"}:
        problems.append(category)
    if event.get("state") and event["state"] not in yk.PREMATCH_STATES:
        problems.append(f"no es prepartido (state={event['state']})")
    row.update({"candidates_found": 1, "name_match_score": round((home + away) / 2, 4),
                "kickoff_difference_minutes": diff, "time_evidence_type": "ABSOLUTE_KAMBI_START" if observed else "NONE",
                "yosports_competition": event.get("competition"), "yosports_country": event.get("country"),
                "yosports_start_madrid": event.get("start_madrid"), "manual_link": True,
                "manual_link_problems": problems})
    if problems:
        row.update(status="MANUAL_LINK_REJECTED", identity_status="MANUAL_LINK_REJECTED")
        return row
    row.update(status="IDENTITY_VERIFIED_AUTOMATICALLY", identity_status="MANUAL_LINK_VERIFIED_ONLINE",
               event_id=event["event_id"], event_url=event["event_url"],
               yosports_event_id=event["event_id"], yosports_url=event["event_url"],
               team_order_status=order, category_compatibility=category)
    return row

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Descubrimiento verificable de partidos PREMATCH en YoSports.es")
    parser.add_argument("--input", type=Path, required=True, help="fixtures.json, preselection.json o CSV (como Bwin)")
    parser.add_argument("--fixture-id", type=int, action="append", default=[])
    parser.add_argument("--top", type=int, default=0, help="Sin fixture-id: top N futuros; 0=todos")
    parser.add_argument("--date", help="Día YYYY-MM-DD (Madrid) para filtrar el catálogo; por defecto todos")
    parser.add_argument("--route", action="append", default=[],
                        help="Ruta Kambi extra, p. ej. '#/filter/football/spain/la_liga' (repetible)")
    parser.add_argument("--no-country-discovery", action="store_true")
    parser.add_argument("--max-country-pages", type=int, default=MIN_COUNTRY_PAGES)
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
