"""Alineación subida desde la consola: leer la captura (o el texto), revisarla y guardarla.

Decisión del usuario (2027-01-01): SofaScore y Flashscore publican el once 1 h antes y API-Football casi
nunca antes de los últimos 30 minutos. `read_upload` no escribe nada; `confirm_upload` guarda en el paquete el
once que el usuario ha revisado (`events/<FID>/xi_manual.json`, marcado `confirmed_by_user`) y el refresh
`xi-confirmado` lo usa. Contrato: docs/PROMPT_FRONT_2027-01-01_subir_alineacion.md.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_IMAGES = 4
MAX_IMAGE_BYTES = 10_000_000
MAX_TEXT_BYTES = 200_000
MIN_LEAD_MINUTES = 5  # = CONFIRMED_XI_MIN_LEAD del refresh
MIN_MATCH_NAMES = 6   # con menos nombres reconocidos entre los dos equipos, la captura es de otro partido
MIN_SQUAD = 14        # plantilla conocida por debajo de esto: faltarán nombres aunque la captura sea buena
SIDES = (("home", "local"), ("away", "visitante"))
_SIGNATURES = (b"\x89PNG", b"\xff\xd8\xff", b"RIFF")
_PROBABLE = re.compile(r"\b(probables?|previst[ao]s?|posibles?|estimad[ao]s?|predicted|possible|projected"
                       r"|(?:expected|likely) (?:line ?ups?|xi))\b")
_NOISE = {"alineacion", "alineaciones", "lineup", "lineups", "formacion", "formation", "titulares", "starting",
          "local", "visitante", "home", "away", "resumen", "estadisticas", "cuotas", "sofascore", "flashscore",
          "fuente", "source", "capitan", "portero", "defensas", "centrocampistas", "delanteros"}


def notice(code: str, text: str) -> dict[str, str]:
    return {"codigo": code, "texto": text}


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def check_time(kickoff_utc: str, now: datetime) -> tuple[int, dict[str, str] | None]:
    """(minutos que faltan, aviso si ya no da tiempo)."""
    kickoff = datetime.fromisoformat(str(kickoff_utc).replace("Z", "+00:00"))
    minutes = int((kickoff - now).total_seconds() // 60)
    if kickoff <= now:
        return minutes, notice("PARTIDO_EMPEZADO", "El partido ya ha empezado: no se puede subir la alineación.")
    if (kickoff - now).total_seconds() < MIN_LEAD_MINUTES * 60:
        return minutes, notice("SIN_TIEMPO", f"Faltan menos de {MIN_LEAD_MINUTES} minutos: no da tiempo a "
                                             "actualizar el partido.")
    return minutes, None


def check_files(images: list[Path], text_file: Path | None) -> dict[str, str] | None:
    def bad(text: str) -> dict[str, str]:
        return notice("ARCHIVO_NO_VALIDO", text)

    from tools.xi_manual import IMAGE_SUFFIXES

    if images and text_file:
        return bad("Sube capturas o pega el texto, pero no las dos cosas a la vez.")
    if text_file:
        if not text_file.is_file() or text_file.stat().st_size > MAX_TEXT_BYTES:
            return bad("El texto pegado no se puede leer o es demasiado largo.")
        return None
    if not images:
        return bad("Falta la captura o el texto de la alineación.")
    if len(images) > MAX_IMAGES:
        return bad(f"Como máximo {MAX_IMAGES} capturas.")
    for path in images:
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            return bad("La captura debe ser una imagen PNG, JPG o WEBP.")
        if path.stat().st_size > MAX_IMAGE_BYTES:
            return bad(f"La captura pesa más de {MAX_IMAGE_BYTES // 1_000_000} MB.")
        with path.open("rb") as handle:
            if not handle.read(8).startswith(_SIGNATURES):
                return bad("El archivo no es una imagen PNG, JPG o WEBP.")
    return None


def _upload_items(images: list[Path], text_file: Path | None) -> list[dict]:
    from tools import xi_manual

    if text_file:
        return xi_manual.paste_items(text_file.read_text(encoding="utf-8-sig"), str(text_file))
    return xi_manual.ocr_items(images)


def _centre(item: dict) -> tuple[float, float]:
    return ((item["x"] + item.get("w", 0) / 2) if item.get("x") is not None else 0.0, item["y"])


def _guess_side(item: dict, found: list[dict], short: list[str]) -> str | None:
    """Equipo probable de un nombre sin reconocer: el único que está incompleto o, si no, el más cercano."""
    if len(short) == 1:
        return short[0]
    centres = {}
    for side, _ in SIDES:
        points = [_centre(f["item"]) for f in found if f["side"] == side and f["item"]["file"] == item["file"]]
        if len(points) >= 3:
            centres[side] = (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
    if not centres:
        return None
    x, y = _centre(item)
    return min(centres, key=lambda s: (centres[s][0] - x) ** 2 + (centres[s][1] - y) ** 2)


def _clean_name(text: str, previous: str | None) -> str:
    """«21 M. Flores» → «M. Flores»; «Lebedenko» con «18 O.» encima → «O. Lebedenko»."""
    def strip(value: str) -> str:
        return re.sub(r"\(\w{1,2}\)|^\W*\d{1,2}(?=\D)|\s+\d+(?:[.,]\d+)?$", " ", value).strip(" .,-·|")

    name = strip(text)
    above = strip(previous or "")
    if " " not in name and re.fullmatch(r"[^\W\d_]", above):
        name = f"{above}. {name}"
    return " ".join(name.split())


def _unrecognised(result: dict, row: dict, short: list[str]) -> list[dict[str, Any]]:
    from tools.xi_manual import _tokens

    teams = {t for side, _ in SIDES for t in _tokens(row[side])}
    labels, out, seen = dict(SIDES), [], set()
    for entry in result["detail"]["unmatched"]:
        tokens = [t for t in _tokens(entry["item"]["text"]) if not t.isdigit()]
        name = _clean_name(entry["item"]["text"], entry["previous"])
        if not name or len(tokens) > 5 or set(tokens) <= teams or set(tokens) & _NOISE or name.lower() in seen:
            continue
        seen.add(name.lower())
        side = _guess_side(entry["item"], result["detail"]["found"], short)
        out.append({"texto": entry["item"]["text"], "nombre": name, "lado": labels.get(side)})
    return out[:15]


def read_upload(*, row: dict, dossier: dict | None, images: list[Path], text_file: Path | None,
                now: datetime) -> dict[str, Any]:
    """Lee la captura o el texto y devuelve los 11 y 11 para que el usuario los revise. No escribe nada."""
    from tools import xi_manual

    minutes, late = check_time(row["kickoff_utc"], now)
    data: dict[str, Any] = {
        "estado": "NO_VALE", "fixture_id": int(row["fixture_id"]),
        "partido": {"local": row["home"], "visitante": row["away"], "inicio_utc": row["kickoff_utc"],
                    "minutos_para_inicio": minutes},
        "local": {"equipo": row["home"], "formacion": None, "encontrados": 0, "jugadores": []},
        "visitante": {"equipo": row["away"], "formacion": None, "encontrados": 0, "jugadores": []},
        "no_reconocidos": [], "dudosos": [], "plantilla": {"local": [], "visitante": []},
        "parece_probable": False, "avisos": [],
    }
    problem = late or check_files(images, text_file)
    if problem:
        data["avisos"].append(problem)
        return data
    known = xi_manual.known_players(row, dossier)
    for side, label in SIDES:
        data["plantilla"][label] = sorted(({"id": p["id"], "nombre": p["name"]} for p in known[side]),
                                          key=lambda p: xi_manual._norm(p["nombre"]))
    try:
        items = _upload_items(images, text_file)
    except Exception as exc:  # noqa: BLE001 - sin lector de imágenes queda el texto pegado
        data["avisos"].append(notice("LECTOR_NO_DISPONIBLE",
                                     "No se ha podido leer la imagen. Prueba a pegar el texto de la alineación."))
        data["detalle_tecnico"] = f"{type(exc).__name__}: {exc}"[:300]
        return data
    if not items:
        data["avisos"].append(notice("SIN_TEXTO", "No se ha podido leer ningún nombre. Prueba con otra captura."))
        return data

    data["parece_probable"] = any(_PROBABLE.search(xi_manual._norm(i["text"])) for i in items)
    result = xi_manual.transcribe(items, known)
    found = result["detail"]["found"]
    for side, label in SIDES:
        players = [{"id": f["id"], "nombre": f["name"]} for f in found if f["side"] == side]
        data[label].update(formacion=result["formation"].get(side), encontrados=len(players), jugadores=players)
    short = [side for side, label in SIDES if data[label]["encontrados"] < 11]
    labels = dict(SIDES)
    data["no_reconocidos"] = _unrecognised(result, row, short)
    taken = {f["id"] for f in found}
    for entry in result["detail"]["ambiguous"]:
        options = [{"id": o["id"], "nombre": o["name"], "lado": labels[o["side"]]}
                   for o in entry["options"] if o["id"] not in taken]
        if options:
            data["dudosos"].append({"texto": entry["item"]["text"], "opciones": options})

    counts = {label: data[label]["encontrados"] for _, label in SIDES}
    thin = [side for side, _ in SIDES if len(known[side]) < MIN_SQUAD]
    if sum(counts.values()) < MIN_MATCH_NAMES and not thin:
        data["avisos"].append(notice("OTRO_PARTIDO", f"Casi ningún nombre es de {row['home']} o {row['away']}. "
                                                     "¿Es la captura de este partido?"))
        return data
    for side, label in SIDES:
        n, team = counts[label], row[side]
        if n < 11:
            text = f"{'Falta' if n == 10 else 'Faltan'} {_plural(11 - n, 'titular', 'titulares')} de {team}. "
            text += ("Añádelo" if n == 10 else "Añádelos") + " de la lista o escríbe" + ("lo." if n == 10 else "los.")
            if n < 3 and side not in thin:
                text = f"Casi no se reconoce a nadie de {team}. Comprueba que la captura incluye a ese equipo."
            data["avisos"].append(notice("FALTAN_NOMBRES", text))
        elif n > 11:
            data["avisos"].append(notice("SOBRAN_NOMBRES", f"Se han leído {n} nombres de {team}: quita los que no "
                                                           "sean titulares."))
        if side in thin:
            data["avisos"].append(notice("PLANTILLA_INCOMPLETA", f"El motor conoce a pocos jugadores de {team}: "
                                                                 "puede que tengas que escribir nombres."))
    if data["parece_probable"]:
        data["avisos"].append(notice("PARECE_PROBABLE", "La captura habla de alineación probable. Espera a la "
                                                        "oficial antes de confirmar."))
    complete = all(n == 11 for n in counts.values())
    data["estado"] = "LISTO" if complete and not data["parece_probable"] else "REVISAR"
    return data


def _clean_team(players: Any, known: list[dict], rival_ids: set[int], team: str) -> tuple[list[dict], list[dict]]:
    """Titulares listos para el JSON del refresh y avisos. Un `id` solo vale si es de la plantilla del equipo."""
    from tools.xi_manual import match_player

    by_id = {p["id"]: p for p in known}
    starters: list[dict] = []
    notices: list[dict] = []
    if not isinstance(players, list):
        return [], [notice("CONFIRMACION_NO_VALIDA", f"Falta la lista de titulares de {team}.")]
    for player in players:
        pid = player.get("id") if isinstance(player, dict) else None
        name = str(player.get("nombre") or "").strip() if isinstance(player, dict) else ""
        if pid is None and name:
            hit = match_player(name, known)
            starters.append({"id": hit["id"], "name": hit["name"]} if hit else {"name": name[:80]})
        elif pid is not None and pid in by_id:
            starters.append({"id": by_id[pid]["id"], "name": by_id[pid]["name"]})
        elif pid is not None:
            where = "es del otro equipo" if pid in rival_ids else "no está en la plantilla conocida"
            notices.append(notice("JUGADOR_DE_OTRO_EQUIPO", f"{name or pid} {where}: no es titular de {team}."))
        else:
            notices.append(notice("CONFIRMACION_NO_VALIDA", f"Hay un titular de {team} sin nombre."))
    if not notices and len(starters) != 11:
        code = "FALTAN_NOMBRES" if len(starters) < 11 else "SOBRAN_NOMBRES"
        notices.append(notice(code, f"{team} tiene {_plural(len(starters), 'nombre', 'nombres')}: deben ser 11."))
    return starters, notices


def confirm_upload(*, packet: Path, row: dict, dossier: dict | None, doc: Any, images: list[Path],
                   text_file: Path | None, now: datetime) -> dict[str, Any]:
    """Guarda el once revisado por el usuario. Si algo no cuadra no escribe nada y devuelve los avisos."""
    from bet_engine.context.lineup_manager import validate_manual_lineup_payload
    from tools import xi_manual

    fid = int(row["fixture_id"])
    notices: list[dict] = []

    def rejected() -> dict[str, Any]:
        return {"estado": "NO_GUARDADA", "fixture_id": fid, "avisos": notices}

    for problem in (check_time(row["kickoff_utc"], now)[1], check_files(images, text_file)):
        if problem:
            notices.append(problem)
    if notices:
        return rejected()
    if not isinstance(doc, dict):
        notices.append(notice("CONFIRMACION_NO_VALIDA", "La confirmación no tiene el formato esperado."))
        return rejected()
    if doc.get("oficial") is not True:
        notices.append(notice("NO_ES_OFICIAL", "Marca la casilla: solo se guarda la alineación oficial."))
    source = str(doc.get("fuente") or "").strip()[:80]
    if len(source) < 2:
        notices.append(notice("FALTA_FUENTE", "Indica de dónde sale la alineación (SofaScore, Flashscore…)."))
    known = xi_manual.known_players(row, dossier)
    teams: dict[str, dict] = {}
    formation = doc.get("formacion") if isinstance(doc.get("formacion"), dict) else {}
    for side, label in SIDES:
        rival = {p["id"] for p in known["away" if side == "home" else "home"]}
        starters, problems = _clean_team(doc.get(label), known[side], rival, row[side])
        notices += problems
        shape = str(formation.get(label) or "").strip()
        teams[side] = {"team_name": row[side], "starters": starters,
                       "formation": shape if xi_manual.FORMATION_RE.match(shape) else None}
    keys: set[Any] = set()
    for side, _ in SIDES:
        for starter in teams[side]["starters"]:
            own = {k for k in (starter.get("id"), xi_manual._norm(starter["name"])) if k}
            if own & keys:
                notices.append(notice("JUGADOR_REPETIDO", f"{starter['name']} aparece dos veces."))
            keys |= own
    if notices:
        return rejected()

    event_dir = packet / "events" / str(fid)
    stamp = now.astimezone(timezone.utc).replace(microsecond=0)
    shots = event_dir / "xi" / f"confirmada_{stamp:%Y%m%dT%H%M%SZ}"
    sources = images or [text_file]
    evidence = [(src, shots / f"{i}{src.suffix.lower() if images else '.txt'}") for i, src in enumerate(sources, 1)]
    payload = {
        "fixture_id": fid, "event_id": str(row["bwin_event_id"]), "source": source, "source_url": None,
        "source_kind": "EXTERNAL_PROVIDER", "captured_at_utc": stamp.isoformat(), "teams": teams,
        "screenshots": [{"path": str(dst.resolve()), "sha256": xi_manual.hashlib.sha256(src.read_bytes()).hexdigest()}
                        for src, dst in evidence],
        "interpretation_mode": "USER_CONFIRMED_IN_CONSOLE", "confirmed_by_user": True,
    }
    try:
        validate_manual_lineup_payload(payload, expected_fixture_id=fid, expected_event_id=str(row["bwin_event_id"]),
                                       expected_home_name=row["home"], expected_away_name=row["away"],
                                       kickoff_utc=row["kickoff_utc"], now_utc=now)
    except ValueError as exc:
        notices.append(notice("CONFIRMACION_NO_VALIDA", f"El motor no acepta la alineación: {exc}"))
        return rejected()
    shots.mkdir(parents=True, exist_ok=True)
    for src, dst in evidence:
        shutil.copyfile(src, dst)
    out = event_dir / "xi_manual.json"
    partial = out.with_suffix(".json.tmp")
    partial.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(partial, out)
    loose = [f"{row[side]}: {s['name']}" for side, _ in SIDES for s in teams[side]["starters"] if "id" not in s]
    return {"estado": "GUARDADA", "fixture_id": fid, "enlazados": 22 - len(loose), "sin_enlazar": loose,
            "archivo": str(out), "avisos": []}


def confirmed_file(event_dir: Path) -> Path | None:
    """`xi_manual.json` si lo confirmó el usuario en la consola: manda sobre una nueva lectura de capturas."""
    path = event_dir / "xi_manual.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return path if isinstance(doc, dict) and doc.get("confirmed_by_user") is True else None
