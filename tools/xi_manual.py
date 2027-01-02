"""XI manual desde SofaScore/Flashscore cuando API-Football aún no publica las alineaciones.

Uso (decisión del usuario, 2026-12-05): los proveedores externos publican el XI hacia T−45 y
API-Football a veces no lo tiene ni a T−20, lo que dejaba sin poder cerrar los props de jugador.
Este ayudante convierte una lista de nombres escrita a mano en el JSON que ya acepta
`hour-batch-refresh --lineup-mode xi-confirmado --manual-lineups-json` (validado por
`bet_engine.context.lineup_manager.load_and_validate_manual_lineup_file`).

Entrada, dentro del paquete del lote (la carpeta `xi/` la crean `hour-batch-research` y
`hour-batch-schedule` para cada prefinalista):

    events/<FIXTURE_ID>/xi/*.png|jpg      # el usuario suelta aquí las capturas del XI
    events/<FIXTURE_ID>/xi_manual.txt     # el analista (LLM) las transcribe: fuente y 11 + 11 nombres

Formato de `xi_manual.txt` (líneas vacías y `#` se ignoran; nombres separados por línea o coma):

    fuente: SofaScore
    url: https://www.sofascore.com/...
    local:
    Matheus
    Víctor Gómez, Niakaté, ...
    visitante:
    ...

Cada nombre se cruza con los jugadores con prop en el lote (`player_evidence.player_id`) para
que el refresh reconozca al titular por su id. Los que no casan quedan solo por nombre y se
listan: si alguno tiene un prop que te interesa, escríbelo igual que en Bwin.

Salida: `events/<FIXTURE_ID>/xi_manual.json` y el comando de refresh listo para copiar.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
_SIDE_HEADERS = {"local": "home", "home": "home", "visitante": "away", "away": "away"}


def _norm(text: str) -> str:
    raw = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", raw.lower()))


def parse_text(text: str) -> dict:
    """Lee `xi_manual.txt`: devuelve {"source", "url", "home": [...], "away": [...]}."""
    out: dict = {"source": None, "url": None, "home": [], "away": [], "formation": {}}
    side = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, rest = line.partition(":")
        k = _norm(key)
        if sep and k in ("formacion local", "formation home", "formacion visitante", "formation away"):
            out["formation"]["home" if k.endswith(("local", "home")) else "away"] = rest.strip() or None
            continue
        if sep and k in ("fuente", "source"):
            out["source"] = rest.strip()
            continue
        if sep and k == "url" and not rest.strip().startswith("//"):
            out["url"] = rest.strip()
            continue
        if line.lower().startswith(("http://", "https://")):
            out["url"] = line
            continue
        if sep and k in _SIDE_HEADERS:
            side = _SIDE_HEADERS[k]
            line = rest
        if side is None:
            raise ValueError(f"XI_MANUAL_NOMBRE_ANTES_DE_LOCAL_O_VISITANTE: {line!r}")
        out[side] += [n.strip() for n in line.split(",") if n.strip()]
    return out


def known_players(lote_row: dict, dossier: dict | None = None) -> dict[str, list[dict]]:
    """Jugadores conocidos por lado: los vistos en la ficha (`squad`, titulares o con minutos en
    los últimos 20 partidos) y los que tienen prop en el lote. [{"id", "name"}] sin repetir id."""
    seen: dict[str, dict[int, str]] = {"home": {}, "away": {}}
    for side in seen:
        t = ((dossier or {}).get("sides") or {}).get(side) or {}
        for p in t.get("squad") or []:
            if isinstance(p.get("id"), int) and p.get("name"):
                seen[side].setdefault(p["id"], p["name"])
        for pid, reg in (t.get("regulars") or {}).items():
            if str(pid).isdigit() and reg.get("name"):
                seen[side].setdefault(int(pid), reg["name"])
    for option in lote_row.get("priced_and_linked_options") or []:
        ev = option.get("player_evidence") or {}
        pid, side, name = ev.get("player_id"), ev.get("side"), option.get("target_entity")
        if isinstance(pid, int) and side in seen and name:
            seen[side].setdefault(pid, name)
    return {side: [{"id": pid, "name": name} for pid, name in players.items()] for side, players in seen.items()}


def match_player(typed: str, candidates: list[dict]) -> dict | None:
    """Casa un nombre escrito con un jugador conocido: nombre completo igual, o mismo apellido
    (última palabra) y, si ambos tienen nombre, misma inicial. Solo si el resultado es único."""
    t = _norm(typed).split()
    if not t:
        return None
    exact = [c for c in candidates if _norm(c["name"]).split() == t]
    if len(exact) == 1:
        return exact[0]
    hits = []
    for c in candidates:
        n = _norm(c["name"]).split()
        if not n:
            continue
        same_last = n[-1] == t[-1] or (len(t) == 1 and t[0] in n) or (len(n) == 1 and n[0] in t)
        initials_ok = len(t) == 1 or len(n) == 1 or n[0][0] == t[0][0]
        if same_last and initials_ok:
            hits.append(c)
    return hits[0] if len(hits) == 1 else None


def build_payload(*, lote_row: dict, parsed: dict, screenshots: list[Path], captured_at_utc: str,
                  dossier: dict | None = None) -> tuple[dict, list[str]]:
    if not parsed.get("source"):
        raise ValueError("XI_MANUAL_FALTA_FUENTE (línea 'fuente: SofaScore')")
    if not screenshots:
        raise ValueError("XI_MANUAL_SIN_CAPTURAS (pon al menos una imagen en events/<FID>/xi/)")
    known = known_players(lote_row, dossier)
    unmatched: list[str] = []
    teams = {}
    for side, team_name in (("home", lote_row["home"]), ("away", lote_row["away"])):
        names = parsed[side]
        if len(names) != 11:
            raise ValueError(f"XI_MANUAL_{side.upper()}_TIENE_{len(names)}_NOMBRES (deben ser 11)")
        starters = []
        for name in names:
            hit = match_player(name, known[side])
            if hit:
                starters.append({"id": hit["id"], "name": hit["name"]})
            else:
                starters.append({"name": name})
                unmatched.append(f"{team_name}: {name}")
        teams[side] = {"team_name": team_name, "starters": starters,
                       "formation": (parsed.get("formation") or {}).get(side)}
    payload = {
        "fixture_id": int(lote_row["fixture_id"]),
        "event_id": str(lote_row["bwin_event_id"]),
        "source": parsed["source"],
        "source_url": parsed.get("url"),
        "source_kind": "EXTERNAL_PROVIDER",
        "captured_at_utc": captured_at_utc,
        "teams": teams,
        "screenshots": [{"path": str(p.resolve()), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                        for p in screenshots],
        "interpretation_mode": "USER_TRANSCRIPTION_FROM_SCREENSHOT",
    }
    return payload, unmatched


# --------------------------------------------------------------------------- transcripción automática
# Decisión del usuario (2026-12-05): soltar capturas (o texto pegado) y que el XI salga solo, sin
# API de pago. OCR local con Vision de macOS (tools/ocr_vision.swift) y validación contra la
# plantilla conocida: solo cuentan nombres que casan con un jugador visto del equipo, así que una
# nota, un dorsal o un suplente no cuelan; si no salen 11 + 11 exactos, avisa y no escribe nada.

BENCH_HEADERS = ("sustituciones", "suplentes", "substitutes", "banquillo", "bench", "reservas",
                 "lesiones", "injuries", "missing", "no disponibles", "entrenador", "manager", "coach")
FORMATION_RE = re.compile(r"^\d(?:-\d){2,4}$")
PASTE_NAMES = ("pegado.txt", "xi_pegado.txt", "alineaciones.txt")


def _ocr_binary() -> Path:
    """Compila tools/ocr_vision.swift una vez (swiftc) y reutiliza el binario."""
    import subprocess

    src = ROOT / "tools" / "ocr_vision.swift"
    binary = ROOT / "outputs" / ".cache" / "ocr_vision"
    if not binary.exists() or binary.stat().st_mtime < src.stat().st_mtime:
        binary.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["swiftc", "-O", str(src), "-o", str(binary)], check=True, capture_output=True)
    return binary


def ocr_items(images: list[Path]) -> list[dict]:
    import subprocess

    out = subprocess.run([str(_ocr_binary()), *map(str, images)], check=True, capture_output=True, text=True)
    return [json.loads(line) for line in out.stdout.splitlines() if line.strip().startswith("{")]


def paste_items(text: str, source: str) -> list[dict]:
    return [{"file": source, "text": line.strip(), "x": None, "y": i / 1000.0}
            for i, line in enumerate(text.splitlines()) if line.strip()]


def _cut_bench(items: list[dict]) -> list[dict]:
    """Quita, por archivo, todo lo que va después de un encabezado de suplentes/bajas."""
    out = []
    for f in dict.fromkeys(i["file"] for i in items):
        rows = sorted((i for i in items if i["file"] == f), key=lambda i: i["y"])
        cut = next((i["y"] for i in rows if any(_norm(i["text"]).startswith(h) for h in BENCH_HEADERS)), None)
        out += [i for i in rows if cut is None or i["y"] < cut]
    return out


def _tokens(text: str) -> list[str]:
    return _norm(text).split()


def _line_above(ordered: list[dict], idx: int) -> dict | None:
    """Texto justo encima en la misma columna (capturas) o línea anterior (texto pegado)."""
    item = ordered[idx]
    if item.get("x") is None:
        return ordered[idx - 1] if idx and ordered[idx - 1]["file"] == item["file"] else None
    centre = item["x"] + item.get("w", 0) / 2
    above = [o for o in ordered[:idx] if o["file"] == item["file"] and o.get("x") is not None
             and abs(o["x"] + o.get("w", 0) / 2 - centre) < 0.06 and 0 < item["y"] - o["y"] < 0.05
             and not re.fullmatch(r"[\d.,]+", o["text"].strip())]
    return max(above, key=lambda o: o["y"]) if above else None


def transcribe(items: list[dict], known: dict[str, list[dict]]) -> dict:
    """Casa el texto reconocido con la plantilla de cada equipo. Devuelve
    {"home": [...], "away": [...], "formation": {...}, "unmatched": [...], "ambiguous": [...]} y, para la
    pantalla de confirmación de la consola, `detail` (ids, posición del texto y opciones de los dudosos)."""
    items = _cut_bench(items)
    detail: dict[str, list[dict]] = {"found": [], "unmatched": [], "ambiguous": []}
    found_f = []
    for i in items:
        m = re.search(r"(?<![\d-])\d(?:-\d){2,4}(?![\d-])", i["text"])
        if m:
            found_f.append({**i, "text": m.group(0)})
    formations = sorted(found_f, key=lambda i: (i["file"], i["x"] if i["x"] is not None else i["y"]))
    found: dict[str, dict[int, str]] = {"home": {}, "away": {}}
    ambiguous, unmatched = [], []
    surname_count: dict[str, int] = {}
    for side in ("home", "away"):
        for p in known[side]:
            last = (_tokens(p["name"]) or [""])[-1]
            surname_count[last] = surname_count.get(last, 0) + 1
    # Cada texto se mira solo y unido al anterior del mismo archivo (nombres partidos: "12 I. de" / "Arruabarrena").
    ordered = sorted(items, key=lambda i: (i["file"], i["y"]))
    for idx, item in enumerate(ordered):
        toks = _tokens(item["text"])
        if not any(len(t) >= 2 and not t.isdigit() for t in toks) or FORMATION_RE.match(item["text"].strip()):
            continue
        prev = _line_above(ordered, idx)
        context = (_tokens(prev["text"]) if prev else []) + toks
        initials = {t for t in context if len(t) == 1}
        hits = []
        for side in ("home", "away"):
            for p in known[side]:
                ptoks = _tokens(p["name"])
                if not ptoks or ptoks[-1] not in toks or (len(ptoks[-1]) < 3 and len(toks) < 2 and not initials):
                    continue
                # La inicial desempata apellidos cortos o repetidos; en uno largo y único no se exige
                # (el OCR confunde I/l/1: "12 l. de" / "Arruabarrena").
                unique_long = len(ptoks[-1]) >= 6 and surname_count.get(ptoks[-1], 0) == 1
                if initials and len(ptoks) > 1 and not unique_long and not any(t[0] in initials for t in ptoks[:-1]):
                    continue
                hits.append((side, p))
        if not hits:
            if any(len(t) >= 4 and t.isalpha() for t in toks):
                unmatched.append(item["text"])
                detail["unmatched"].append({"item": item, "previous": prev["text"] if prev else None})
            continue
        if item.get("x") is not None and len({s for s, _ in hits}) > 1:  # mismo apellido en los dos equipos
            half = "home" if item["x"] < 0.5 else "away"
            hits = [h for h in hits if h[0] == half] or hits
        if len(hits) > 1:
            ambiguous.append(f"{item['text']}: " + " / ".join(p["name"] for _, p in hits))
            detail["ambiguous"].append({"item": item, "options": [{**p, "side": s} for s, p in hits]})
            continue
        side, p = hits[0]
        if p["id"] not in found[side]:
            detail["found"].append({"item": item, "side": side, "id": p["id"], "name": p["name"]})
        found[side].setdefault(p["id"], p["name"])
    return {"home": list(found["home"].values()), "away": list(found["away"].values()),
            "formation": {"home": formations[0]["text"].strip() if formations else None,
                          "away": formations[1]["text"].strip() if len(formations) > 1 else None},
            "unmatched": unmatched, "ambiguous": ambiguous, "detail": detail}


def auto_transcription_text(result: dict, source: str) -> str:
    lines = ["# Generado automáticamente por tools/xi_manual.py (OCR/texto + plantilla). Revísalo si dudas.",
             f"fuente: {source}"]
    for side, label in (("home", "local"), ("away", "visitante")):
        if result["formation"].get(side):
            lines.append(f"formación {label}: {result['formation'][side]}")
    for side, label in (("home", "local"), ("away", "visitante")):
        lines.append(f"{label}:")
        lines += result[side]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XI manual (SofaScore/Flashscore) para el refresh xi-confirmado")
    parser.add_argument("--packet", type=Path, required=True, help="Carpeta del paquete del lote")
    parser.add_argument("--fixture-id", type=int, required=True)
    parser.add_argument("--rehacer", action="store_true",
                        help="Vuelve a transcribir las capturas aunque ya exista xi_manual.txt")
    args = parser.parse_args(argv)

    packet = args.packet.expanduser().resolve()
    event_dir = packet / "events" / str(args.fixture_id)
    txt = event_dir / "xi_manual.txt"
    shots_dir = event_dir / "xi"
    screenshots = sorted(p for p in shots_dir.glob("*") if p.suffix.lower() in IMAGE_SUFFIXES) if shots_dir.is_dir() else []
    pasted = next((shots_dir / n for n in PASTE_NAMES if (shots_dir / n).is_file()), None)
    lote = json.loads((packet / "lote.json").read_text(encoding="utf-8"))
    row = next((r for r in lote.get("fixtures") or [] if r.get("fixture_id") == args.fixture_id), None)
    if row is None:
        print(f"FIXTURE_NO_ESTA_EN_EL_LOTE: {args.fixture_id}")
        return 1
    dossier_path = event_dir / "ficha_partido.json"
    dossier = json.loads(dossier_path.read_text(encoding="utf-8")) if dossier_path.is_file() else None
    known = known_players(row, dossier)
    if args.rehacer or not txt.is_file():
        if not screenshots and not pasted:
            print(f"SIN_CAPTURAS: deja las imágenes del XI (o el texto copiado en xi/pegado.txt) en {shots_dir} "
                  f"y repite el comando.")
            return 1
        if pasted:
            items, source = paste_items(pasted.read_text(encoding="utf-8"), str(pasted)), "Texto pegado (SofaScore/Flashscore)"
        else:
            try:
                items = ocr_items(screenshots)
            except Exception as exc:  # noqa: BLE001
                print(f"OCR_NO_DISPONIBLE: {exc}. Pega el texto en {shots_dir}/pegado.txt o pide la transcripción al analista.")
                return 1
            source = "Capturas del usuario (OCR local)"
        result = transcribe(items, known)
        n_home, n_away = len(result["home"]), len(result["away"])
        print(f"Transcripción automática: local {n_home}/11 · visitante {n_away}/11 · formaciones "
              f"{result['formation'].get('home') or '?'} / {result['formation'].get('away') or '?'}")
        if result["ambiguous"]:
            print("  Ambiguos (resuélvelos a mano): " + "; ".join(result["ambiguous"]))
        if (n_home, n_away) != (11, 11):
            print(f"  Encontrados local: {', '.join(result['home']) or '-'}")
            print(f"  Encontrados visitante: {', '.join(result['away']) or '-'}")
            if result["unmatched"]:
                print("  Texto que parece nombre pero no está en la plantilla conocida (¿debutante?): "
                      + "; ".join(result["unmatched"][:15]))
            draft = event_dir / "xi_manual_borrador.txt"
            draft.write_text(auto_transcription_text(result, source), encoding="utf-8")
            print(f"NO_CUADRA: corrige el borrador {draft}, guárdalo como {txt.name} y repite el comando.")
            return 1
        txt.write_text(auto_transcription_text(result, source), encoding="utf-8")
        print(f"  Escrito {txt}")
        if pasted and not screenshots:
            screenshots = [pasted]  # el texto pegado queda como evidencia con su hash
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    try:
        payload, unmatched = build_payload(lote_row=row, parsed=parse_text(txt.read_text(encoding="utf-8")),
                                           screenshots=screenshots, captured_at_utc=now, dossier=dossier)
        from bet_engine.context.lineup_manager import validate_manual_lineup_payload

        validate_manual_lineup_payload(payload, expected_fixture_id=args.fixture_id,
                                       expected_event_id=str(row["bwin_event_id"]),
                                       expected_home_name=row["home"], expected_away_name=row["away"],
                                       kickoff_utc=row["kickoff_utc"], now_utc=now)
    except ValueError as exc:
        print(f"XI_MANUAL_INVALIDO: {exc}")
        return 1
    out = event_dir / "xi_manual.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    with_id = sum(1 for side in payload["teams"].values() for s in side["starters"] if "id" in s)
    print(f"OK {row['home']} – {row['away']}: 22 titulares, {with_id} enlazados a su id, {len(screenshots)} captura(s).")
    print(f"Escrito: {out}")
    if unmatched:
        print("Sin id (solo por nombre; si alguno tiene prop, escríbelo como en Bwin y repite):")
        print("  " + "; ".join(unmatched))
    print("\nAhora lanza el refresh:")
    hour = str(lote.get("hour_madrid") or "<HH:MM>")
    hour = hour[11:16] if len(hour) >= 16 and hour[10] == "T" else hour
    print(f'"$PY" prematch_steps.py hour-batch-refresh --eval-dir "$RUN" --hour {hour} '
          f'--shortlist "$PREFINALISTAS" --fixture-id {args.fixture_id} --lineup-mode xi-confirmado '
          f'--manual-lineups-json "{out}" --confirm-external')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
