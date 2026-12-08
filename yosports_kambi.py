#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""YoSports (plataforma Kambi): lectura pura de los JSON que carga la web.

YoSports.es no tiene sportsbook propio: su sección de apuestas es el cliente de
Kambi con el operador ``yosportses``. Al abrir yosports.es, la propia página
pide a Kambi dos tipos de JSON que aquí se interpretan sin red ni navegador:

* ``listView/football/...json``: lista de partidos (id, equipos, inicio UTC,
  país/competición) con su mercado principal.
* ``betoffer/event/<id>.json``: todos los mercados de un partido.

Las cuotas de Kambi vienen en milésimas (``2250`` = 2.25) y las líneas también
(``2500`` = 2.5). Este módulo no decide identidades ni apuestas.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Madrid")
BOOKMAKER = "yosports"
OPERATOR = "yosportses"
SITE = "https://www.yosports.es"
KAMBI_HOST_SUFFIX = "kambicdn.com"
LISTVIEW_RE = re.compile(rf"/offering/v2018/{OPERATOR}/listView/football(?:/[^?]*)?\.json", re.I)
BETOFFER_RE = re.compile(rf"/offering/v2018/{OPERATOR}/betoffer/event/(\d+)\.json", re.I)
PREMATCH_STATES = {"NOT_STARTED"}


def event_url(event_id: object) -> str:
    return f"{SITE}/#/event/{int(str(event_id))}"


def event_id_from_url(url: str) -> str | None:
    """Acepta ``https://www.yosports.es/#/event/123`` o ``#event/123/...``."""
    try:
        parts = urlsplit(url.strip())
    except (AttributeError, ValueError):
        return None
    if parts.scheme != "https" or parts.hostname not in {"yosports.es", "www.yosports.es"}:
        return None
    m = re.match(r"^/?event/(\d{5,14})(?:/|$)", parts.fragment or "")
    return m.group(1) if m else None


def is_listview_url(url: str) -> bool:
    parts = urlsplit(url)
    return bool(parts.hostname and parts.hostname.endswith(KAMBI_HOST_SUFFIX) and LISTVIEW_RE.search(parts.path))


def betoffer_event_id(url: str) -> str | None:
    """ID del evento si la URL es la petición *completa* de mercados de un partido.

    La portada pide ``range_size=1`` (solo el mercado principal); esa no sirve
    como captura completa y se descarta.
    """
    parts = urlsplit(url)
    if not (parts.hostname and parts.hostname.endswith(KAMBI_HOST_SUFFIX)):
        return None
    m = BETOFFER_RE.search(parts.path)
    if not m or "range_size=" in (parts.query or ""):
        return None
    return m.group(1)


def kambi_decimal(value: object) -> float | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return round(number / 1000, 3) if number > 0 else None


def fmt_number(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:.2f}" if abs(value - round(value, 2)) < 1e-9 else f"{value:g}"


def parse_start(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else None


def _path(event: dict) -> list[dict]:
    return [p for p in event.get("path") or [] if isinstance(p, dict)]


def catalog_entry(event: dict, observed_at_utc: str, source_url: str = "") -> dict | None:
    """Convierte ``event`` de Kambi en una fila de catálogo comparable a Bwin."""
    if str(event.get("sport") or "FOOTBALL").upper() != "FOOTBALL":
        return None
    try:
        eid = str(int(event["id"]))
    except (KeyError, TypeError, ValueError):
        return None
    start = parse_start(event.get("start"))
    path = _path(event)
    # path: [Fútbol, España, La Liga] o [Fútbol, Champions League]
    names = [str(p.get("name") or "") for p in path]
    english = [str(p.get("englishName") or "") for p in path]
    keys = [str(p.get("termKey") or "") for p in path]
    home, away = str(event.get("homeName") or ""), str(event.get("awayName") or "")
    name = str(event.get("name") or (f"{home} - {away}" if home and away else ""))
    competition = names[-1] if len(names) > 1 else str(event.get("group") or "")
    country = names[1] if len(names) > 2 else ""
    return {
        "bookmaker": BOOKMAKER,
        "event_id": eid,
        "event_url": event_url(eid),
        "yosports_event_id": eid,
        "yosports_url": event_url(eid),
        "name": name,
        "english_name": str(event.get("englishName") or ""),
        "home": home,
        "away": away,
        "start_utc": start.isoformat() if start else None,
        "start_madrid": start.astimezone(TZ).isoformat() if start else None,
        "state": str(event.get("state") or ""),
        "competition": competition,
        "competition_english": english[-1] if len(english) > 1 else "",
        "country": country,
        "country_english": english[1] if len(english) > 2 else "",
        "path_term_keys": keys,
        "group_id": event.get("groupId"),
        "tags": list(event.get("tags") or []),
        # Texto de evidencia equivalente al texto de la tarjeta de Bwin.
        "text": " | ".join(x for x in (name, event.get("englishName"), " / ".join(names),
                                       " / ".join(english)) if x),
        "text_observed_at_utc": observed_at_utc,
        "source_url": source_url,
    }


def events_from_payload(payload: Any) -> Iterable[dict]:
    """Eventos de un listView (``events[].event``) o de un betoffer (``events[]``)."""
    if not isinstance(payload, dict):
        return []
    found = []
    for item in payload.get("events") or []:
        if not isinstance(item, dict):
            continue
        event = item.get("event") if isinstance(item.get("event"), dict) else item
        if isinstance(event, dict) and "id" in event:
            found.append(event)
    return found


def catalog_from_payloads(captures: Iterable[tuple[str, Any, str]]) -> list[dict]:
    """``captures``: (url, json, observed_at_utc). Deduplica por event_id."""
    by_id: dict[str, dict] = {}
    for url, payload, seen in captures:
        for event in events_from_payload(payload):
            row = catalog_entry(event, seen, url)
            if row:
                by_id[row["event_id"]] = {**by_id.get(row["event_id"], {}), **row}
    return sorted(by_id.values(), key=lambda r: (r.get("start_utc") or "9999", r["event_id"]))


def filter_catalog_by_date(catalog: list[dict], day: str | None) -> list[dict]:
    """Partidos cuyo inicio cae en ``day`` (YYYY-MM-DD) en hora de Madrid."""
    if not day:
        return list(catalog)
    return [r for r in catalog if (r.get("start_madrid") or "")[:10] == day]


def _line(outcome: dict) -> float | None:
    try:
        return round(int(outcome["line"]) / 1000, 3)
    except (KeyError, TypeError, ValueError):
        return None


def _selection(outcome: dict, signed_line: bool) -> str:
    """Texto legible: ``[jugador] etiqueta [línea]`` (p. ej. ``Más de 2.5``)."""
    label = str(outcome.get("label") or outcome.get("englishLabel") or "").strip()
    participant = str(outcome.get("participant") or "").strip()
    parts = []
    if participant and participant.lower() not in label.lower():
        parts.append(participant)
    if label:
        parts.append(label)
    line = _line(outcome)
    if line is not None:
        text = f"{line:+g}" if signed_line else f"{line:g}"
        if text not in label:
            parts.append(text)
    return " ".join(parts) or str(outcome.get("id"))


def odds_rows(payload: Any, event_id: str) -> tuple[list[dict], dict]:
    """Filas de cuotas de un ``betoffer/event`` y métricas de cobertura.

    Solo se guardan selecciones abiertas con precio. Las suspendidas/cerradas
    se cuentan aparte para no presentarlas como cuotas disponibles.
    """
    rows: list[dict] = []
    metrics = {"bet_offers": 0, "bet_offers_other_event": 0, "suspended_offers": 0,
               "outcomes_closed_or_without_price": 0}
    if not isinstance(payload, dict):
        return rows, metrics
    for offer in payload.get("betOffers") or []:
        if not isinstance(offer, dict):
            continue
        if str(offer.get("eventId", event_id)) != str(event_id):
            metrics["bet_offers_other_event"] += 1
            continue
        metrics["bet_offers"] += 1
        if offer.get("suspended"):
            metrics["suspended_offers"] += 1
            continue
        criterion = offer.get("criterion") or {}
        market = str(criterion.get("label") or criterion.get("englishLabel") or "").strip()
        offer_type = offer.get("betOfferType") or {}
        type_name = str(offer_type.get("englishName") or offer_type.get("name") or "")
        signed = "handicap" in type_name.lower() or "handicap" in str(criterion.get("englishLabel") or "").lower()
        for outcome in offer.get("outcomes") or []:
            if not isinstance(outcome, dict):
                continue
            price = kambi_decimal(outcome.get("odds"))
            if price is None or str(outcome.get("status") or "OPEN").upper() != "OPEN":
                metrics["outcomes_closed_or_without_price"] += 1
                continue
            rows.append({
                "mercado": market,
                "mercado_en": str(criterion.get("englishLabel") or ""),
                "criterion_id": criterion.get("id"),
                "tipo": type_name,
                "mkt_id": str(offer.get("id") or ""),
                "outcome_id": str(outcome.get("id") or ""),
                "seleccion": _selection(outcome, signed),
                "seleccion_en": str(outcome.get("englishLabel") or ""),
                "participante": str(outcome.get("participant") or ""),
                "linea": _line(outcome),
                "outcome_type": str(outcome.get("type") or ""),
                "cuota": fmt_number(price),
                "cuota_decimal": price,
            })
    return rows, metrics


def event_header(payload: Any, event_id: str) -> dict | None:
    for event in events_from_payload(payload):
        if str(event.get("id")) == str(event_id):
            return event
    return None
