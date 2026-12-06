#!/usr/bin/env python3
"""Reporte unico de scraping Bwin para un lote horario.

Lee lo que ya deja `prematch_steps.py hour-batch-prepare` (lote.json, events/<fixture>/estado.json,
scraper/errores/*.json) y escribe UN archivo Markdown con: que partidos se scrapearon bien, cuales
fallaron, por que, y el comando exacto para relanzarlos. No hace ninguna captura externa.

Uso:
  python prematch_scrape_report.py --eval-dir "$RUN" --hour 18:00 [--date 2026-12-04]
Salida: <eval-dir>/hour_batches/<fecha>_<HHMM>/REPORTE_SCRAPING.md   (codigo de salida 2 si hay fallos)
"""
import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime, timezone

TS_RE = re.compile(r"_(\d{8}T\d{12}Z)_")
STAGING_RE = re.compile(r"/staging/([^/]+)/")
DISCARD_PREFIXES = (  # el scraper tenia una cuota con precio y NO la escribio en el TXT
    "Selección sin contexto", "Opciones de tarjeta sin asociación", "Dimensiones de jugadores incoherentes",
    "Fila no rectangular", "Nombre desalineado", "Hito vacío", "Columna de goleador desconocida",
    "Umbral o columna Sí/No sin resolver",
)
KEPT_PREFIX = "Cuota sin nombre conservada"  # se escribio en el TXT con etiqueta de respaldo
PNG_BLANK_BYTES = 30_000  # un PNG de pagina completa por debajo de esto suele ser una pagina vacia


def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def find_hour_dir(eval_dir, hour, date):
    hhmm = hour.replace(":", "")[:4]
    base = os.path.join(eval_dir, "hour_batches")
    cands = sorted(glob.glob(os.path.join(base, "%s_%s" % (date or "*", hhmm))))
    if not cands:
        sys.exit("No hay lote %s en %s" % (hour, base))
    if len(cands) > 1:
        print("AVISO: varios lotes %s (%s); uso el ultimo. Pasa --date para elegir." % (
            hour, ", ".join(os.path.basename(c) for c in cands)), file=sys.stderr)
    return cands[-1]


def collect_fixtures(hour_dir):
    """Une todos los paquetes de la hora; para cada fixture gana el paquete mas reciente."""
    packets = sorted(glob.glob(os.path.join(hour_dir, "packets", "*", "lote.json")), key=os.path.getmtime)
    if not packets:
        sys.exit("No hay lote.json en %s/packets" % hour_dir)
    merged, hour_label, recorded_eval = {}, None, None
    for lote_path in packets:
        pdir = os.path.dirname(lote_path)
        lote = load(lote_path) or {}
        hour_label = hour_label or lote.get("hour_madrid")
        recorded_eval = lote.get("eval_dir") or recorded_eval
        for fx in lote.get("fixtures", []):
            fid = str(fx.get("fixture_id"))
            est = load(os.path.join(pdir, "events", fid, "estado.json")) or {}
            merged[fid] = {"lote": fx, "estado": est, "packet": os.path.basename(pdir)}
    return merged, len(packets), recorded_eval


def staging_scraper_dir(root, bwin_id, estado):
    ts = None
    snap = (estado.get("snapshot") or {}).get("path") or ""
    m = TS_RE.search(os.path.basename(snap))
    if m:
        ts = m.group(1)
    if not ts:
        m = STAGING_RE.search(estado.get("reason") or "")
        if m:
            ts = m.group(1)
    base = os.path.join(root, "outputs", "matches", str(bwin_id), "staging")
    if ts and os.path.isdir(os.path.join(base, ts)):
        return os.path.join(base, ts, str(bwin_id), "scraper")
    cands = sorted(glob.glob(os.path.join(base, "*", str(bwin_id), "scraper")))
    return cands[-1] if cands else None


def read_errors(scraper_dir):
    out = []
    if not scraper_dir:
        return out
    for p in sorted(glob.glob(os.path.join(scraper_dir, "errores", "*_error_*.json"))):
        d = load(p) or {}
        png = p[:-5] + ".png"
        d["_json"] = p
        d["_png"] = png if os.path.exists(png) else None
        d["_png_bytes"] = os.path.getsize(png) if os.path.exists(png) else None
        out.append(d)
    out.sort(key=lambda d: d.get("intento", 0))
    return out


def human_reason(err_text):
    first = (err_text or "").strip().splitlines()[0] if err_text else "sin detalle"
    if "ds-accordion" in (err_text or "") and "Timeout" in (err_text or ""):
        return ("Bwin no mostro ningun mercado en 45 s (nunca aparecio `ms-event-details-main ds-accordion`). "
                "La pagina no termino de cargar.")
    if "Timeout" in (err_text or ""):
        return "Timeout del navegador: %s" % first
    return first


def resolve_capture_json(path, eval_dir, bwin_id):
    """El estado guarda rutas absolutas; si el reporte corre en otra maquina las busca bajo eval_dir."""
    if not path:
        return None
    if os.path.exists(path):
        return path
    alt = os.path.join(eval_dir, "prospective_trial", "captures", str(bwin_id), os.path.basename(path))
    return alt if os.path.exists(alt) else None


def analyse(root, fid, item, eval_dir):
    fx, est = item["lote"], item["estado"]
    status = est.get("status") or fx.get("status") or "SIN_ESTADO"
    bwin_id = est.get("bwin_event_id") or fx.get("bwin_event_id")
    sdir = staging_scraper_dir(root, bwin_id, est) if bwin_id else None
    errs = read_errors(sdir)
    cov = est.get("capture_coverage") or {}
    diag = cov.get("diagnostics") or {}
    gaps = cov.get("gaps") or {}
    amv = diag.get("all_markets_view") or {}
    url = (errs[-1].get("url_solicitada") if errs else None) or amv.get("url")

    ok = status == "REVISABLE"
    warns, infos = [], []
    if ok:
        dec, par = cov.get("declared_selection_rows"), cov.get("parsed_selection_rows")
        if dec != par:
            warns.append("Selecciones declaradas (%s) != parseadas (%s)" % (dec, par))
        ps = est.get("price_status") or {}
        if ps.get("status") != "VALID_PREMATCH":
            warns.append("Precio no valido prematch: %s (%s)" % (ps.get("status"), ps.get("reason")))
        if amv.get("status") and amv.get("status") != "TODO_ACTIVO_EN_DOM":
            warns.append("Vista 'Todo' no verificada en el DOM: %s" % amv.get("status"))
        if gaps.get("empty_scraper_markets"):
            infos.append("Mercados sin selecciones registrados por el scraper (%d): %s"
                         % (len(gaps["empty_scraper_markets"]), "; ".join(gaps["empty_scraper_markets"])))
        bt = (diag.get("both_teams_cards") or {})
        if bt.get("status") and bt.get("selections", 0) == 0:
            infos.append("Pestana 'Tarjetas ambos equipos': %s (0 selecciones)" % bt.get("status"))
        if gaps.get("recommendations_not_expanded"):
            infos.append("%s boton(es) de recomendaciones sin expandir (excluido del criterio de completitud)"
                         % gaps["recommendations_not_expanded"])
        if gaps.get("unavailable_options"):
            infos.append("%s opcion(es) no disponible(s) en Bwin" % gaps["unavailable_options"])
        cap = load(resolve_capture_json(diag.get("path"), eval_dir, bwin_id) or "") or {}
        cap_errors = cap.get("errores") or []
        dropped = [e for e in cap_errors if e.startswith(DISCARD_PREFIXES)]
        kept = [e for e in cap_errors if e.startswith(KEPT_PREFIX)]
        if dropped:
            warns.append("%d cuota(s) con precio descartadas por el scraper (no estan en el TXT): %s" % (
                len(dropped), " | ".join(sorted(set(dropped))[:4])))
        if kept:
            infos.append("%d cuota(s) sin nombre conservadas con etiqueta de respaldo: %s" % (
                len(kept), " | ".join(sorted(set(kept))[:3])))
        if errs:
            infos.append("Necesito %d intento(s): %d fallaron antes de capturar" % (len(errs) + 1, len(errs)))
        verdict = "WARN" if warns else "OK"
    else:
        verdict = "FAIL"

    return {
        "fid": fid, "bwin_id": bwin_id, "status": status, "verdict": verdict,
        "home": est.get("home") or fx.get("home"), "away": est.get("away") or fx.get("away"),
        "comp": (est.get("football_context") or {}).get("competition"),
        "ko": est.get("kickoff_madrid") or fx.get("kickoff_madrid") or "",
        "url": url, "errs": errs, "sdir": sdir, "reason": est.get("reason"),
        "rows": cov.get("parsed_selection_rows"), "ctx": cov.get("market_contexts"),
        "warns": warns, "infos": infos, "packet": item["packet"],
        "attempts": len(errs) + (1 if ok else 0) if errs or ok else None,
    }


def make_display(local_eval, recorded_eval):
    """Si el lote registro otra ruta (p. ej. la de tu Mac) la usa en el reporte en vez de la local."""
    if not recorded_eval:
        return lambda p: p
    up = lambda x: os.path.dirname(os.path.dirname(os.path.dirname(x)))
    local_root, rec_root = up(local_eval), up(recorded_eval)
    return lambda p: (rec_root + p[len(local_root):]) if p and p.startswith(local_root) else p


def ko_hhmm(ko):
    m = re.search(r"T(\d\d:\d\d)", ko or "")
    return m.group(1) if m else "?"


def relaunch_cmd(eval_dir, hour, fids):
    flags = " ".join("--fixture-id %s" % f for f in fids)
    return ('"$PY" prematch_steps.py hour-batch-prepare --eval-dir "%s" --hour %s %s --confirm-external'
            % (eval_dir, hour, flags))


def render(eval_dir, hour, hour_dir, rows, n_packets, disp=lambda p: p):
    now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    fails = [r for r in rows if r["verdict"] == "FAIL"]
    warns = [r for r in rows if r["verdict"] == "WARN"]
    oks = [r for r in rows if r["verdict"] == "OK"]
    L = []
    L.append("# Reporte de scraping Bwin - lote %s (%s)" % (hour, os.path.basename(hour_dir).split("_")[0]))
    L.append("")
    L.append("Generado: %s | Corrida: `%s` | Paquetes unidos: %d" % (now, os.path.basename(eval_dir), n_packets))
    L.append("")
    if fails:
        L.append("## RESULTADO: INCOMPLETO - %d de %d partidos sin cuotas" % (len(fails), len(rows)))
    elif warns:
        L.append("## RESULTADO: COMPLETO CON AVISOS - %d de %d partidos con avisos a revisar" % (len(warns), len(rows)))
    else:
        L.append("## RESULTADO: COMPLETO - %d de %d partidos OK" % (len(oks), len(rows)))
    L.append("")
    L.append("OK: %d | OK con avisos: %d | Fallidos: %d" % (len(oks), len(warns), len(fails)))
    L.append("")

    L.append("## Todos los partidos")
    L.append("")
    L.append("| Hora | Partido | Fixture | Bwin ID | Estado | Intentos | Selecciones | Mercados |")
    L.append("|---|---|---|---|---|---|---|---|")
    icon = {"OK": "OK", "WARN": "AVISO", "FAIL": "FALLO"}
    for r in rows:
        L.append("| %s | %s - %s | %s | %s | **%s** (%s) | %s | %s | %s |" % (
            ko_hhmm(r["ko"]), r["home"], r["away"], r["fid"], r["bwin_id"], icon[r["verdict"]], r["status"],
            r["attempts"] if r["attempts"] is not None else "-",
            r["rows"] if r["rows"] is not None else "-", r["ctx"] if r["ctx"] is not None else "-"))
    L.append("")

    if fails:
        L.append("## FALLIDOS (necesitan accion)")
        L.append("")
        for r in fails:
            L.append("### %s - %s | fixture %s | Bwin %s | %s Madrid" % (
                r["home"], r["away"], r["fid"], r["bwin_id"], ko_hhmm(r["ko"])))
            L.append("")
            L.append("- **Estado:** %s" % r["status"])
            if r["errs"]:
                last = r["errs"][-1]
                L.append("- **Motivo:** %s" % human_reason(last.get("error")))
                L.append("- **Intentos fallidos:** %d (todos con el mismo error)" % len(r["errs"])
                         if len({e.get("error") for e in r["errs"]}) == 1 else
                         "- **Intentos fallidos:** %d (errores distintos, ver abajo)" % len(r["errs"]))
                L.append("- **Error tecnico:** `%s`" % (last.get("error") or "").strip().splitlines()[0])
                small = [e for e in r["errs"] if e["_png_bytes"] and e["_png_bytes"] < PNG_BLANK_BYTES]
                if small:
                    L.append("- **Captura de pantalla del error:** %d byte(s), muy pequena: probable pagina en blanco "
                             "(la web no renderizo)." % small[-1]["_png_bytes"])
                if last.get("_png"):
                    L.append("- **Screenshot:** `%s`" % disp(last["_png"]))
            else:
                L.append("- **Motivo:** sin JSON de error; ver `reason` del estado: `%s`" % r["reason"])
            if r["url"]:
                L.append("- **URL:** %s" % r["url"])
            if r["sdir"]:
                L.append("- **Diagnosticos:** `%s`" % disp(r["sdir"]))
            L.append("")
            L.append("Relanzar solo este partido:")
            L.append("")
            L.append("```bash")
            L.append(relaunch_cmd(disp(eval_dir), hour, [r["fid"]]))
            L.append("```")
            L.append("")
        if len(fails) > 1:
            L.append("Relanzar todos los fallidos de una vez:")
            L.append("")
            L.append("```bash")
            L.append(relaunch_cmd(disp(eval_dir), hour, [r["fid"] for r in fails]))
            L.append("```")
            L.append("")
        L.append("Si vuelve a fallar con la pagina en blanco: abre la URL en tu navegador y comprueba que el evento "
                 "sigue existiendo y tiene mercados abiertos (puede estar retirado, aun sin mercados o con bloqueo "
                 "temporal). Es una hipotesis; el log solo confirma que la pagina no cargo.")
        L.append("")

    if warns or any(r["infos"] for r in rows):
        L.append("## Notas de los partidos capturados")
        L.append("")
        for r in rows:
            if r["verdict"] == "FAIL" or not (r["warns"] or r["infos"]):
                continue
            L.append("### %s - %s (fixture %s) - %s" % (r["home"], r["away"], r["fid"], icon[r["verdict"]]))
            for w in r["warns"]:
                L.append("- ATENCION: %s" % w)
            for i in r["infos"]:
                L.append("- %s" % i)
            L.append("")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--eval-dir", required=True)
    ap.add_argument("--hour", required=True, help="Inicio Madrid del lote, p. ej. 18:00")
    ap.add_argument("--date", help="Fecha Madrid del lote (YYYY-MM-DD) si hay varios")
    ap.add_argument("--root", help="Raiz del proyecto (por defecto, deducida de --eval-dir)")
    ap.add_argument("--out", help="Ruta de salida (por defecto REPORTE_SCRAPING.md en la carpeta del lote)")
    a = ap.parse_args()

    eval_dir = os.path.abspath(a.eval_dir)
    root = a.root or os.path.dirname(os.path.dirname(os.path.dirname(eval_dir)))
    hour_dir = find_hour_dir(eval_dir, a.hour, a.date)
    merged, n_packets, recorded_eval = collect_fixtures(hour_dir)
    disp = make_display(eval_dir, recorded_eval)
    rows = sorted((analyse(root, fid, it, eval_dir) for fid, it in merged.items()), key=lambda r: (r["ko"], r["fid"]))
    text = render(eval_dir, a.hour, hour_dir, rows, n_packets, disp)
    out = a.out or os.path.join(hour_dir, "REPORTE_SCRAPING.md")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)

    fails = [r for r in rows if r["verdict"] == "FAIL"]
    print("Reporte: %s" % disp(out))
    print("OK=%d AVISOS=%d FALLIDOS=%d" % (sum(r["verdict"] == "OK" for r in rows),
                                           sum(r["verdict"] == "WARN" for r in rows), len(fails)))
    for r in fails:
        print("  FALLO fixture %s  %s - %s  (%s)" % (r["fid"], r["home"], r["away"], r["status"]))
    return 2 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
