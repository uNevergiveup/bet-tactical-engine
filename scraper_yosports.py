#!/usr/bin/env python3
"""YoSports: captura de todas las cuotas prepartido de un evento (cliente Kambi).

Abre el evento en la web pública de YoSports con Playwright y lee el JSON
``betoffer/event/<id>.json`` que la propia página recibe de Kambi: trae todos
los mercados del partido de una vez, con su ID, línea y cuota. No hace falta
abrir acordeones ni hacer scroll, y no depende del diseño de la página.

Salida (misma forma que Bwin, carpeta propia para no mezclar Event IDs):
  outputs/yosports/matches/<id>/inputs/cuotas_yosports_<id>.txt   (MERCADO / selección : cuota)
  outputs/yosports/matches/<id>/inputs/cuotas_yosports_<id>.json  (filas estructuradas)
  outputs/yosports/matches/<id>/scraper/cuotas_yosports_<id>.json (diagnóstico)

Ejecutar: .venv/bin/python -u scraper_yosports.py --url "https://www.yosports.es/#/event/1028943172"
          (o --event-id 1028943172). No selecciona cuotas ni toca el cupón.
"""
import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yosports_bwin_dialect as dialect
import yosports_kambi as yk
from config.constants import (HEADLESS, SLOW_MO, MAX_INTENTOS_SCRAPER, ESPERA_ENTRE_INTENTOS_SEGUNDOS,
                              OUTPUT_DIR_SCRAPER)

SCRAPER_VERSION = "0.1-kambi-betoffer"


def rutas_salida_evento(event_id: str, root: Path | None = None):
    base = (root or OUTPUT_DIR_SCRAPER.parent.resolve()) / "yosports" / "matches" / str(event_id)
    configured = os.getenv("PREMATCH_YOSPORTS_EVENT_DATA_DIR", "").strip()
    inputs = Path(configured).expanduser().resolve() if configured else base / "inputs"
    if inputs.name != "inputs" or inputs.parent.name != str(event_id):
        raise ValueError(f"La carpeta de cuotas debe ser .../{event_id}/inputs: {inputs}")
    diagnostics = inputs.parent / "scraper"
    failures = diagnostics / "errores"
    inputs.mkdir(parents=True, exist_ok=True)
    diagnostics.mkdir(parents=True, exist_ok=True)
    return inputs, diagnostics, failures


def guardar(rows, header, event_id, url, captured_at, metrics, inputs: Path, nombre: str):
    home, away = (header or {}).get("homeName", ""), (header or {}).get("awayName", "")
    partido = f"{home} vs {away}" if home and away else (header or {}).get("name", "")
    start = yk.parse_start((header or {}).get("start"))
    # El TXT va en "dialecto Bwin" para que el motor lo lea igual que una captura de Bwin.
    bwin_rows, cobertura = dialect.to_bwin_dialect(rows, home, away)
    metrics = {**metrics, "dialecto_bwin": cobertura}
    grupos: dict[str, list[dict]] = {}
    for r in bwin_rows:
        grupos.setdefault(r["mercado"], []).append(r)
    lineas = [
        "=" * 60,
        "YOSPORTS - CUOTAS",
        "Casa: yosports",
        f"Partido: {partido}",
        f"Event ID: {event_id}",
        f"URL: {url}",
        f"Inicio: {start.astimezone(yk.TZ).isoformat() if start else 'NO_DISPONIBLE'}",
        f"Captura: {captured_at}",
        f"Mercados: {len(grupos)} | Selecciones: {len(bwin_rows)} | Ofertas suspendidas: {metrics['suspended_offers']}",
        (f"Formato: dialecto Bwin ({cobertura['translated']} selecciones traducidas; "
         f"{cobertura['native']} sin equivalente, con sufijo{dialect.NATIVE_SUFFIX})"),
        "",
    ]
    for mercado, items in grupos.items():
        lineas.append(f"MERCADO: {mercado}")
        lineas.extend(f"{x['seleccion']} : {x['cuota']}" for x in items)
        lineas.append("")
    txt = inputs / f"{nombre}.txt"
    tmp = txt.with_suffix(".txt.tmp")
    tmp.write_text("\n".join(lineas), encoding="utf-8")
    tmp.replace(txt)
    estructurado = {"schema_version": "0.1-yosports-odds", "bookmaker": yk.BOOKMAKER, "event_id": str(event_id),
                    "event_url": url, "partido": partido, "home": home, "away": away,
                    "start_utc": start.isoformat() if start else None,
                    "competition": " / ".join(p.get("name", "") for p in (header or {}).get("path", [])[1:]),
                    "captured_at": captured_at, "metrics": metrics, "rows": bwin_rows}
    jpath = inputs / f"{nombre}.json"
    jtmp = jpath.with_suffix(".json.tmp")
    jtmp.write_text(json.dumps(estructurado, ensure_ascii=False, indent=2), encoding="utf-8")
    jtmp.replace(jpath)
    return txt, jpath, len(grupos), len(bwin_rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--url")
    target.add_argument("--event-id")
    parser.add_argument("--intentos", type=int, default=MAX_INTENTOS_SCRAPER)
    parser.add_argument("--timeout", type=int, default=45000)
    args = parser.parse_args(argv)
    if args.intentos < 1:
        parser.error("--intentos debe ser positivo")
    event_id = yk.event_id_from_url(args.url) if args.url else str(args.event_id).strip()
    if not event_id or not event_id.isdigit():
        parser.error("URL/Event ID de YoSports inválido (esperado https://www.yosports.es/#/event/<id>)")
    url = yk.event_url(event_id)
    inputs, diagnostics, failures = rutas_salida_evento(event_id)
    nombre = f"cuotas_yosports_{event_id}"
    print(f"YOSPORTS | Event ID {event_id}\n{url}\nScraper: {SCRAPER_VERSION}\nDestino: {inputs}", flush=True)
    from playwright.sync_api import sync_playwright
    from yosports_discovery import open_sportsbook
    with sync_playwright() as p:
        for intento in range(1, args.intentos + 1):
            browser = None
            diag = {"url_solicitada": url, "event_id": event_id, "intento": intento, "version": SCRAPER_VERSION}
            try:
                print(f"\nINTENTO {intento}/{args.intentos}", flush=True)
                browser = p.chromium.launch(headless=HEADLESS, slow_mo=SLOW_MO)
                context = browser.new_context(locale="es-ES", timezone_id="Europe/Madrid",
                                              viewport={"width": 1440, "height": 1600})
                context.route("**/*", lambda route: route.abort()
                              if route.request.resource_type in {"image", "media", "font"} else route.continue_())
                page = context.new_page()
                open_sportsbook(page, args.timeout)
                with page.expect_response(lambda r: yk.betoffer_event_id(r.url) == event_id,
                                          timeout=args.timeout) as info:
                    page.evaluate("h => { window.location.hash = h; }", f"#/event/{event_id}")
                response = info.value
                if response.status >= 400:
                    raise RuntimeError(f"HTTP {response.status} en betoffer")
                payload = response.json()
                captured_at = datetime.now(timezone.utc).astimezone(yk.TZ).isoformat(timespec="seconds")
                header = yk.event_header(payload, event_id)
                if header is None:
                    raise RuntimeError("El JSON no contiene la cabecera del evento solicitado")
                if header.get("state") and header["state"] not in yk.PREMATCH_STATES:
                    raise RuntimeError(f"Evento no prepartido (state={header['state']}); no se guardan cuotas")
                rows, metrics = yk.odds_rows(payload, event_id)
                if not rows:
                    raise RuntimeError("Extracción fallida (0 cuotas abiertas): " + json.dumps(metrics))
                txt, jpath, n_mercados, n_selecciones = guardar(rows, header, event_id, url, captured_at, metrics,
                                                                inputs, nombre)
                # `selecciones` es lo que declara el TXT (tras quitar duplicados al traducir): el
                # catálogo del motor lo compara con la cabecera. Las de Yo Sports van aparte.
                diag.update(estado="correcto", source=response.url.split("?")[0], metrics=metrics,
                            mercados=n_mercados, selecciones=n_selecciones, selecciones_yosports=len(rows),
                            snapshot_sha256=hashlib.sha256(txt.read_bytes()).hexdigest(), captura=captured_at)
                (diagnostics / f"{nombre}.json").write_text(json.dumps(diag, ensure_ascii=False, indent=2),
                                                            encoding="utf-8")
                print(f"\nCORRECTO: {n_mercados} mercados; {n_selecciones} selecciones.\nTXT: {txt}\nJSON: {jpath}",
                      flush=True)
                return 0
            except Exception as exc:
                diag.update(estado="error", error=f"{type(exc).__name__}: {exc}"[:800])
                failures.mkdir(parents=True, exist_ok=True)
                (failures / f"{nombre}_error_{intento}.json").write_text(
                    json.dumps(diag, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"ERROR: {exc}", flush=True)
                if intento < args.intentos:
                    time.sleep(ESPERA_ENTRE_INTENTOS_SEGUNDOS)
            finally:
                if browser:
                    browser.close()
    print("No se generó un TXT nuevo: revisar los diagnósticos.", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
