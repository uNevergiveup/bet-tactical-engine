"""Exporta el historial PÚBLICO de picks ya liquidados para la web estática `bet-public` (2026-12-21).

Uso:
    python tools/public_history_export.py --out /Users/antonio/Projects/bet-public/public/data/historial.json

Solo lectura y sin red:
- el ledger SQLite se abre en modo `mode=ro` (cualquier intento de escritura falla);
- reutiliza `picks_view.list_picks` (marcador, liquidación, pick jugable, ranking, corte de versión);
- los hechos del partido salen de `final_scores/<fid>/liquidacion.json` (`match_facts.FactsLookup`),
  de `api_fixture_stats_half` (córners, remates y xG por parte) y de la caché local de API-Football
  ya descargada (eventos: rojas, penaltis fallados, goles anulados, cambios; posesión y xG);
- el «por qué» sale del `reason` del bloque JSON del cierre y de la «lectura futbolística» de
  `resultado_cierre_llm.md` (disco y, si falta, la copia del ledger), limpiados con reglas fijas.

Publica SOLO el pick principal (el de respaldo); nunca ideas en papel. Las unidades son un cálculo a 1 unidad
por pick: el historial no afirma que se apostara cada uno (auditoría, 2026-12-25).
Un pick registrado a la hora del inicio o después no se publica: se cuenta en `excluidos.fuera_de_plazo`. La
comprobación se hace aquí con las horas guardadas, además de la que ya hace `picks_view`.
El historial (`partidos` y sus resúmenes) lleva solo picks liquidados (ganada, perdida, nula) desde el corte de versión
(`config/ledger_epoch.json`). Nunca exporta rutas locales, ids internos (fixture_id, selection_id,
id de fila), marcas de analista ni la casa de apuestas. Un archivo opcional de notas editoriales
(`--notes`, por defecto `<proyecto web>/notas_editoriales.json`) pisa lo automático por clave de pick.

`abiertos` (decisión del usuario, 2026-12-28) es la única excepción a «nunca pendientes»: el pick principal
JUGABLE que aún no tiene resultado, sin tocar el historial ni su balance. No salen los de papel, descartados,
retirados por la casa, fuera de plazo ni bajo la cuota mínima (`picks_view._playable`). Al liquidarse, el pick
sale de `abiertos` y entra en `partidos`: nunca está en los dos. Desde la versión 1.4 (decisión del usuario,
2027-01-02; Torino–Venezia no salía por el freno) el freno y la fija del día ya no esconden ninguno. El estado del freno
es interno, solo de la consola: no sale en ningún campo ni texto. En la serie v2 cada pick lleva `etiqueta` y
`etiqueta_texto` (`OPEN_LABELS`) y, si la fija de su jornada aún puede cambiar, `fija_cierre_utc`; en la v1 van en null.

Lote de cada pick (versión 1.2, 2026-12-30), en `partidos[].picks[]` y `abiertos[].pick`: `lote`, `lote_hora`,
`mayor_puntuacion` y `mayor_puntuacion_fija`. El lote es la hora programada, no el paquete interno: dos paquetes de
la misma hora (lote rehecho o ampliado) son un solo lote. La mayor puntuación se lee de `batch_first_picks`, guardada
antes de empezar; sin fila guardada queda en null y nunca se recalcula.

Fija del día (versión 1.3, 2027-01-02; `bet_engine/ledger/daily_pick.py`): desde la fecha de `config/fija_dia.json`
solo la fija del día suma unidades. Cada pick lleva `serie` (`v1` antes de esa fecha, `v2` después) y `fija_dia`. En la
serie v2, un pick que no es la fija sale con `grupo` «papel» y `unidades` null. `resumen_principal` es el total de lo que
suma (v1 y fijas); `resumen_v1` y `resumen_v2` lo separan y `resumen_papel` cuenta solo aciertos. Sin fecha de inicio todo es v1 y esos resúmenes (y `fija_desde`) no salen.

Clasificación de un fallo (solo perdidas), por orden:
1. IMPREVISTO: roja antes del 70' que rompe el plan (al equipo que el pick necesitaba, o a cualquiera
   si el pick no dependía de un lado), o el jugador del prop sustituido antes del 60'.
2. VARIANZA: sin el gol del 88' en adelante el pick ganaba; o le faltó un gol al equipo que dominó
   claramente ese periodo (remates, a puerta, córners o xG), o ese gol se anuló / fue un penalti fallado;
   en goleador, 2+ tiros a puerta sin marcar.
3. LECTURA_EQUIVOCADA: hay datos y ninguna de las anteriores: el guion previsto no se dio.
4. SIN_DATOS_SUFICIENTES: sin marcador ni estadísticas para juzgarlo. Nunca se culpa a la suerte por defecto.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import unicodedata
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA_VERSION = "1.4"
LATE_MINUTE = 88          # gol «tardío»: minuto 88 o descuento
RED_MINUTE = 70           # roja que rompe el plan: antes del 70'
SUB_MINUTE = 60           # jugador del prop sustituido antes del 60'
SETTLED = {"GANADA", "PERDIDA", "NULA"}
OPEN = {None, "SIN_LIQUIDACION"}  # sin resultado: pendiente, o a la espera de liquidarse a mano
# Qué es cada pick abierto desde la fija del día. El texto sale tal cual en la web. El freno no aparece nunca: es interno.
OPEN_LABELS = {
    "FIJA_DIA": "Fija del día, 1 unidad",
    "FIJA_POR_DECIDIR": "La fija del día aún no está decidida",
    "EN_PAPEL": "En papel, no suma",
}

# Tipo interno → (grupo público, etiqueta llana, subtipo).
PUBLIC_TYPES: dict[str, tuple[str, str, str]] = {
    "RESPALDO": ("principal", "Pick principal, calculado a 1 unidad", "Pick principal"),
}
# Decisión del usuario (2026-12-21): el historial público muestra SOLO el pick principal (RESPALDO).
# Las ideas en papel (pivotes, secundario, PICK_LLM) no se exportan: confunden al lector.
FAILURE_LABELS = {
    "VARIANZA": "Varianza: el guion se cumplió y el resultado no",
    "IMPREVISTO": "Imprevisto: algo rompió el plan",
    "LECTURA_EQUIVOCADA": "Lectura equivocada: el guion no se dio",
    "SIN_DATOS_SUFICIENTES": "Sin datos suficientes para juzgarlo",
}
PLAYER_FAMILIES_PREFIX = "PLAYER_"
# País de la competición (`fixtures.country`, nombre de API-Football) → texto público. Sin entrada sale el original.
INTERNATIONAL = {"world", "europe", "asia", "africa", "south-america", "north-america", "oceania"}
COUNTRIES_ES = {
    "Albania": "Albania", "Algeria": "Argelia", "Andorra": "Andorra", "Angola": "Angola",
    "Antigua-And-Barbuda": "Antigua y Barbuda", "Argentina": "Argentina", "Armenia": "Armenia", "Aruba": "Aruba",
    "Australia": "Australia", "Austria": "Austria", "Azerbaijan": "Azerbaiyán", "Bahrain": "Baréin",
    "Belarus": "Bielorrusia", "Belgium": "Bélgica", "Benin": "Benín", "Bolivia": "Bolivia",
    "Bosnia": "Bosnia y Herzegovina", "Botswana": "Botsuana", "Brazil": "Brasil", "Bulgaria": "Bulgaria",
    "Burkina-Faso": "Burkina Faso", "Burundi": "Burundi", "Cambodia": "Camboya", "Cameroon": "Camerún",
    "Canada": "Canadá", "Chile": "Chile", "China": "China", "Colombia": "Colombia", "Congo": "Congo",
    "Congo-DR": "RD del Congo", "Costa-Rica": "Costa Rica", "Croatia": "Croacia", "Cyprus": "Chipre",
    "Czech-Republic": "República Checa", "Denmark": "Dinamarca", "Dominican-Republic": "República Dominicana",
    "Ecuador": "Ecuador", "Egypt": "Egipto", "El-Salvador": "El Salvador", "England": "Inglaterra",
    "Estonia": "Estonia", "Eswatini": "Esuatini", "Ethiopia": "Etiopía", "Faroe-Islands": "Islas Feroe",
    "Finland": "Finlandia", "France": "Francia", "Gabon": "Gabón", "Gambia": "Gambia", "Georgia": "Georgia",
    "Germany": "Alemania", "Ghana": "Ghana", "Gibraltar": "Gibraltar", "Greece": "Grecia",
    "Guatemala": "Guatemala", "Honduras": "Honduras", "Hong-Kong": "Hong Kong", "Hungary": "Hungría",
    "Iceland": "Islandia", "India": "India", "Indonesia": "Indonesia", "Iran": "Irán", "Iraq": "Irak",
    "Ireland": "Irlanda", "Israel": "Israel", "Italy": "Italia", "Ivory-Coast": "Costa de Marfil",
    "Jamaica": "Jamaica", "Japan": "Japón", "Jordan": "Jordania", "Kazakhstan": "Kazajistán", "Kenya": "Kenia",
    "Kosovo": "Kosovo", "Kuwait": "Kuwait", "Latvia": "Letonia", "Lebanon": "Líbano", "Lesotho": "Lesoto",
    "Liberia": "Liberia", "Libya": "Libia", "Lithuania": "Lituania", "Luxembourg": "Luxemburgo",
    "Macedonia": "Macedonia del Norte", "Malawi": "Malaui", "Malaysia": "Malasia", "Mali": "Malí",
    "Malta": "Malta", "Mauritania": "Mauritania", "Mexico": "México", "Moldova": "Moldavia",
    "Montenegro": "Montenegro", "Morocco": "Marruecos", "Netherlands": "Países Bajos",
    "New-Zealand": "Nueva Zelanda", "Nicaragua": "Nicaragua", "Nigeria": "Nigeria",
    "Northern-Ireland": "Irlanda del Norte", "Norway": "Noruega", "Oman": "Omán", "Panama": "Panamá",
    "Paraguay": "Paraguay", "Peru": "Perú", "Poland": "Polonia", "Portugal": "Portugal", "Qatar": "Catar",
    "Romania": "Rumanía", "Russia": "Rusia", "Rwanda": "Ruanda", "San-Marino": "San Marino",
    "Saudi-Arabia": "Arabia Saudí", "Scotland": "Escocia", "Senegal": "Senegal", "Serbia": "Serbia",
    "Singapore": "Singapur", "Slovakia": "Eslovaquia", "Slovenia": "Eslovenia", "South-Africa": "Sudáfrica",
    "South-Korea": "Corea del Sur", "Spain": "España", "Sudan": "Sudán", "Suriname": "Surinam",
    "Sweden": "Suecia", "Switzerland": "Suiza", "Syria": "Siria", "Tanzania": "Tanzania", "Thailand": "Tailandia",
    "Trinidad-And-Tobago": "Trinidad y Tobago", "Tunisia": "Túnez", "Turkey": "Turquía",
    "Turkmenistan": "Turkmenistán", "USA": "Estados Unidos", "Uganda": "Uganda", "Ukraine": "Ucrania",
    "United-Arab-Emirates": "Emiratos Árabes Unidos", "Uruguay": "Uruguay", "Uzbekistan": "Uzbekistán",
    "Venezuela": "Venezuela", "Vietnam": "Vietnam", "Wales": "Gales", "Zambia": "Zambia", "Zimbabwe": "Zimbabue",
}


# --------------------------------------------------------------------------------------------- lectura

@contextmanager
def read_only_sqlite() -> Iterator[None]:
    """Mientras dura, toda conexión SQLite a un archivo se abre en `mode=ro`."""
    original = sqlite3.connect

    def _ro(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        name = str(database)
        kwargs.pop("uri", None)
        if name == ":memory:" or name.startswith("file:"):
            return original(database, *args, uri=name.startswith("file:"), **kwargs)
        return original(f"file:{Path(name).resolve()}?mode=ro", *args, uri=True, **kwargs)

    sqlite3.connect = _ro  # type: ignore[assignment]
    try:
        yield
    finally:
        sqlite3.connect = original  # type: ignore[assignment]


def _rows(conn: sqlite3.Connection, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
    try:
        cur = conn.execute(sql, tuple(params))
    except sqlite3.OperationalError:
        return []
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _countries(db_path: Path) -> dict[int, str | None]:
    """País de la competición por partido, tal como consta en el ledger."""
    with sqlite3.connect(db_path) as conn:
        return {r["fixture_id"]: r["country"] for r in _rows(conn, "SELECT fixture_id, country FROM fixtures")}


def country_text(value: Any) -> str | None:
    """País en español; None si no consta o el torneo es internacional; el original si no hay traducción."""
    name = str(value or "").strip()
    if not name or name.lower() == "unknown" or name.lower() in INTERNATIONAL:
        return None
    return COUNTRIES_ES.get(name.replace(" ", "-"), name)


def _pivot_rows(db_path: Path) -> dict[tuple[int, str, str], dict[str, Any]]:
    """Última fila de `llm_pivots` por (partido, selección, tipo): clave canónica, motivo completo y cierre."""
    from bet_engine.ledger.picks_view import _PIVOT_KIND_TO_TYPE

    out: dict[tuple[int, str, str], dict[str, Any]] = {}
    with sqlite3.connect(db_path) as conn:
        for r in _rows(conn, "SELECT fixture_id, selection_id, kind, canonical_key, reason, response_path, "
                             "market_family FROM llm_pivots ORDER BY id"):
            type_ = _PIVOT_KIND_TO_TYPE.get(str(r.get("kind") or "PIVOT").upper())
            if type_:
                out[(r["fixture_id"], r["selection_id"], type_)] = r
    return out


def _half_stats(db_path: Path, fixture_ids: Iterable[int]) -> dict[int, dict[int, dict[int, dict]]]:
    ids = sorted(set(fixture_ids))
    if not ids:
        return {}
    out: dict[int, dict[int, dict[int, dict]]] = {}
    with sqlite3.connect(db_path) as conn:
        for chunk in range(0, len(ids), 500):
            part = ids[chunk:chunk + 500]
            for r in _rows(conn, f"SELECT * FROM api_fixture_stats_half WHERE fixture_id IN "
                                 f"({','.join('?' * len(part))})", part):
                out.setdefault(r["fixture_id"], {}).setdefault(r["team_id"], {})[r["half"]] = r
    return out


def _events_from_cache(outputs_root: Path, fixture_ids: Iterable[int], db_path: Path) -> dict[int, dict[str, Any]]:
    """Eventos, posesión y xG de la caché local de API-Football (sin red), vía su índice por partido."""
    from bet_engine.ledger import match_orientation

    index_path = outputs_root / ".api_football_history_cache" / "fixture_players_index.json"
    try:
        index = json.loads(index_path.read_text(encoding="utf-8")).get("fixtures") or {}
    except (OSError, ValueError):
        return {}
    out: dict[int, dict[str, Any]] = {}
    docs: dict[str, Any] = {}
    fixture_ids = list(fixture_ids)
    reference = match_orientation.reference_ids(db_path, fixture_ids)
    for fid in fixture_ids:
        path = index.get(str(fid))
        if not path:
            continue
        if path not in docs:
            try:
                docs[path] = json.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                docs[path] = None
        doc = docs[path]
        fx = next((f for f in (doc or {}).get("response") or []
                   if isinstance(f, dict) and (f.get("fixture") or {}).get("id") == fid), None)
        fx = match_orientation.orient_api_fixture(fx, reference.get(fid)) if fx is not None else None
        if fx is not None:
            out[fid] = parse_fixture_detail(fx)
    return out


def parse_fixture_detail(fx: dict[str, Any]) -> dict[str, Any]:
    """Rojas, penaltis fallados, goles anulados y cambios (90' + descuento), posesión y xG por equipo."""
    teams = fx.get("teams") or {}
    side_of = {(teams.get(s) or {}).get("id"): s for s in ("home", "away")}
    ev_out: dict[str, list[dict[str, Any]]] = {"rojas": [], "penaltis_fallados": [], "goles_anulados": [],
                                               "cambios": []}
    for ev in fx.get("events") or []:
        t = ev.get("time") or {}
        minute, extra = t.get("elapsed"), t.get("extra")
        side = side_of.get((ev.get("team") or {}).get("id"))
        if not isinstance(minute, int) or minute > 90 or side is None:
            continue
        typ, detail = str(ev.get("type") or ""), str(ev.get("detail") or "")
        base = {"equipo": side, "minuto": minute, "extra": extra if isinstance(extra, int) else None}
        if typ == "Card" and ("Red" in detail or "Second Yellow" in detail):
            ev_out["rojas"].append(base)
        elif typ == "Goal" and detail == "Missed Penalty":
            ev_out["penaltis_fallados"].append(base)
        elif typ == "Var" and "Goal" in detail and ("cancel" in detail.lower() or "disallow" in detail.lower()):
            ev_out["goles_anulados"].append(base)
        elif typ.lower() == "subst":
            names = [n for n in ((ev.get("player") or {}).get("name"), (ev.get("assist") or {}).get("name")) if n]
            ev_out["cambios"].append({**base, "jugadores": names})
    possession: dict[str, int] = {}
    xg: dict[str, float] = {}
    for block in fx.get("statistics") or []:
        side = side_of.get((block.get("team") or {}).get("id"))
        for st in block.get("statistics") or []:
            if side is None:
                continue
            if st.get("type") == "Ball Possession" and isinstance(st.get("value"), str):
                m = re.match(r"(\d+)", st["value"])
                if m:
                    possession[side] = int(m.group(1))
            elif st.get("type") == "expected_goals" and st.get("value") not in (None, ""):
                try:
                    xg[side] = float(st["value"])
                except (TypeError, ValueError):
                    pass
    return {**ev_out,
            "posesion": [possession["home"], possession["away"]] if len(possession) == 2 else None,
            "xg": [xg["home"], xg["away"]] if len(xg) == 2 else None}


def _summaries(outputs_root: Path, db_path: Path, fixture_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    from bet_engine.ledger import artifact_store, match_orientation

    out = {}
    fixture_ids = list(fixture_ids)
    reference = match_orientation.reference_ids(db_path, fixture_ids)
    for fid in fixture_ids:
        doc = artifact_store.read_json(outputs_root / "ledger" / "final_scores" / str(fid) / "liquidacion.json",
                                       db_path)
        if isinstance(doc, dict) and isinstance(doc.get("match_summary"), dict):
            summary = match_orientation.orient_summary(doc["match_summary"], reference.get(fid))
            if summary is not None:
                out[fid] = summary
    return out


def _late(match: dict[str, Any], pick: dict[str, Any]) -> bool:
    """Registrado a la hora del inicio o después: no hay prueba de que sea previo al partido."""
    from bet_engine.ledger import pick_validity

    return pick_validity.has_started(match.get("kickoff_utc") or match.get("kickoff_madrid"), pick.get("registrado_utc"))


def load_view(db_path: Path, outputs_root: Path) -> dict[str, Any]:
    """Lectura única de `picks_view`, compartida por el historial y los abiertos (misma foto del ledger)."""
    from bet_engine.ledger import picks_view

    with read_only_sqlite():
        return picks_view.list_picks(db_path, outputs_root=outputs_root)


def saved_firsts(db_path: Path) -> dict[str, dict[str, Any]]:
    """{paquete: primero guardado antes de empezar} de `batch_first_picks`. Vacío si la tabla aún no existe."""
    with read_only_sqlite(), closing(sqlite3.connect(db_path)) as conn:
        try:
            rows = _rows(conn, "SELECT packet_id, fixture_id, selection_id, score, lock_utc FROM batch_first_picks")
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
            return {}
    return {r["packet_id"]: r for r in rows}


def open_label(playable: dict[str, Any], day: dict[str, Any] | None) -> tuple[str | None, str | None]:
    """(etiqueta de `OPEN_LABELS`, hora a la que se decide la fija si aún puede cambiar). `day` = fija de su jornada.
    Sin etiqueta antes de la fija del día: decir «se juega» unas veces y callar otras delataría el freno."""
    from bet_engine.ledger import daily_pick

    if playable.get("serie") != "v2":
        return None, None
    if playable.get("fija") == daily_pick.CLOSED:
        return "FIJA_DIA", None
    undecided = day is not None and day["estado"] == daily_pick.PROVISIONAL
    if undecided and playable.get("papel_motivo") != daily_pick.SAVED_LATE:
        return "FIJA_POR_DECIDIR", day["cierre_utc"]
    return "EN_PAPEL", None


def collect_open(db_path: Path, view: dict[str, Any]) -> list[dict[str, Any]]:
    """Partidos con pick principal vigente y aún sin resultado, con su etiqueta (estructura interna, un pick por partido)."""
    from bet_engine.ledger import artifact_store, daily_pick

    days = {d["jornada"]: d for d in view.get("fijas_dia") or []}
    out = []
    with read_only_sqlite():
        pivots = _pivot_rows(db_path)
        countries = _countries(db_path)
        for m in view.get("matches") or []:
            playable = m.get("pick_jugable")
            if not playable:
                continue
            pick = next((p for p in m.get("picks") or [] if p.get("tipo") in PUBLIC_TYPES and p.get("vigente")
                         and p.get("es_apuesta") and p.get("selection_id") == playable.get("selection_id")), None)
            if pick is None or pick.get("liquidacion") not in OPEN or _late(m, pick):
                continue
            label, decided_at = open_label(playable, days.get(str(daily_pick.matchday(
                m.get("kickoff_utc") or m.get("kickoff_madrid")))))
            row = pivots.get((m["fixture_id"], pick["selection_id"], pick["tipo"])) or {}
            path = row.get("response_path")
            out.append({**m, "country": countries.get(m["fixture_id"]),
                        "picks": [{**pick, "reason_full": row.get("reason") or pick.get("motivo"),
                                   "etiqueta": label, "fija_cierre_utc": decided_at}],
                        "plan": extract_plan(artifact_store.read_text(path, db_path)) if path else None})
    return out


def collect(db_path: Path, outputs_root: Path, view: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Partidos con picks públicos y todo lo que hace falta para explicarlos (estructura interna)."""
    from bet_engine.ledger import artifact_store, daily_pick
    from bet_engine.ledger.match_facts import FactsLookup

    view = view if view is not None else load_view(db_path, outputs_root)
    with read_only_sqlite():
        pivots = _pivot_rows(db_path)
        countries = _countries(db_path)
        matches = []
        late_ids = {m["fixture_id"] for m in view.get("matches") or []
                    if any(p.get("tipo") in PUBLIC_TYPES and p.get("liquidacion") in SETTLED and _late(m, p)
                           for p in m.get("picks") or [])}
        days = {(d["fixture_id"], d["selection_id"]) for d in view.get("fijas_dia") or [] if d["estado"] == daily_pick.CLOSED}
        for m in view.get("matches") or []:
            picks = [p for p in m.get("picks") or [] if p.get("tipo") in PUBLIC_TYPES and p.get("vigente")
                     and p.get("liquidacion") in SETTLED]
            for p in picks:
                p["serie"] = "v2" if daily_pick.in_force(m.get("kickoff_utc") or m.get("kickoff_madrid")) else "v1"
                p["fija_dia"] = p["serie"] == "v2" and (m["fixture_id"], p.get("selection_id")) in days
            if not picks:
                if m["fixture_id"] in late_ids:
                    matches.append({**m, "picks": [], "fuera_de_plazo": True})
                continue
            fid = m["fixture_id"]
            for p in picks:
                row = pivots.get((fid, p.get("selection_id"), p["tipo"])) or {}
                p["canonical_key"] = row.get("canonical_key")
                p["reason_full"] = row.get("reason") or p.get("motivo")
                p["response_path"] = row.get("response_path")
            matches.append({**m, "country": countries.get(fid), "picks": picks})
        ids = [m["fixture_id"] for m in matches]
        observations: dict[int, list[dict]] = {}
        if ids:
            with sqlite3.connect(db_path) as conn:
                for r in _rows(conn, "SELECT fixture_id, canonical_key, market_header_literal, selection_literal "
                                     f"FROM observations WHERE fixture_id IN ({','.join('?' * len(ids))})", ids):
                    observations.setdefault(r["fixture_id"], []).append(r)
        lookup = FactsLookup(outputs_root, db_path, ids, observations_by_fixture=observations)
        halves = _half_stats(db_path, ids)
        summaries = _summaries(outputs_root, db_path, ids)
        events = _events_from_cache(outputs_root, ids, db_path)
        for m in matches:
            if m.get("fuera_de_plazo"):
                continue
            fid = m["fixture_id"]
            ft = (m.get("marcador") or {}).get("ft")
            m["facts"] = lookup(fid, {"hg": ft[0], "ag": ft[1]}) if ft else None
            m["summary"] = summaries.get(fid)
            m["half"] = _half_by_side(halves.get(fid), (m["summary"] or {}).get("team_ids") or {})
            m["events"] = events.get(fid)
            path = next((p["response_path"] for p in m["picks"] if p.get("response_path")), None)
            m["plan"] = extract_plan(artifact_store.read_text(path, db_path)) if path else None
    return matches


def _half_by_side(rows: dict[int, dict[int, dict]] | None, team_ids: dict[str, Any]) -> dict[int, dict] | None:
    from bet_engine.ledger.half_stats import has_data

    if not rows or not has_data(rows):
        return None
    hid, aid = team_ids.get("home"), team_ids.get("away")
    if hid not in rows or aid not in rows or any(len(rows[t]) != 2 for t in (hid, aid)):
        return None

    def one(r: dict) -> dict[str, Any]:
        return {"corners": r.get("corner_kicks") if r.get("corners_ok") else None, "shots": r.get("total_shots"),
                "on_target": r.get("shots_on_goal"), "xg": r.get("expected_goals"),
                "yellow": r.get("yellow_cards") if r.get("cards_ok") else None,
                "red": r.get("red_cards") if r.get("cards_ok") else None}

    out = {n: {"home": one(rows[hid][n]), "away": one(rows[aid][n])} for n in (1, 2)}
    for n in (1, 2):  # xG 0-0 en una parte = dato ausente, no un partido sin ocasiones
        if not out[n]["home"]["xg"] and not out[n]["away"]["xg"]:
            out[n]["home"]["xg"] = out[n]["away"]["xg"] = None
    return out


# -------------------------------------------------------------------------------------- texto llano

_FILE_REF = re.compile(r"\s*(?:\b(?:en|de|según|del|la|el)\s+)?`?[\w./-]+\.(?:md|json|txt)`?", re.I)
_JARGON = re.compile(
    r"(?i)(\bancla\b|\bmotor\b|sem[aá]foro|pinnacle|\bpp\b|\bEV\b|selection|\bstake\b|ledger|calibra|"
    r"\bpapel\b|\bpick\b|\bpicks\b|no[ _]bet|respaldo|pivote|secundario|\bp_\w+|\bn\s*=|\bu\d+\b|"
    r"cuota justa|sin margen|\bmargen\b|cat[aá]logo|\bbrief\b|encargo|refresh|T-75|sin-xi|context|"
    r"LIMITADA|ACREDITADA|veto|vetad|candidato|prefinalista|finalista|shadow|execution|boleta|"
    r"\bunidad|\b1 u\b|jugable|\bpp\b|perfil_minutos|ROTATIVO|TITULAR_SOLIDO|ESTABLE|VARIABLE|"
    r"INFERIDO|PROBABLE|CONFIRMADO|PUBLICADO|liquidaci|yosports|bwin|kambi|research|\bedge\b|piso de cuota|\bficha\b|sustituye a|\bgrid\b|guion resultado|"
    r"\bu\b|unidad|apuesta contraria|\b[A-Z]{2,}_[A-Z_]+\b|_|`|\{|\})")
_RELATIVE = re.compile(r"\s*(?:que|quien|quienes|cuyo|cuya|cuyos|cuyas|(?:el|la|los|las|lo) (?:que|cual|cuales)|sin \w+[aei]r)\b", re.I)
_LEVEL = {"TOP": "de la zona alta", "MEDIO": "de mitad de tabla", "BAJO": "de la zona baja"}
_LEVEL_SHORT = {"TOP": "de arriba", "MEDIO": "de mitad de tabla", "BAJO": "de abajo"}
_ODD = re.compile(r"@\s*(\d+)[.,](\d+)")


def _clean_markdown(text: str) -> str:
    text = re.sub(r"\*\*|__|\*", "", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def _drop_jargon_parentheses(text: str) -> str:
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r"\s*\(([^()]*)\)", lambda m: "" if _JARGON.search(m.group(1)) else m.group(0), text)
    return text


def _top_level_clauses(sentence: str) -> list[str]:
    """Parte una frase por «, » y «; » solo fuera de paréntesis y corchetes."""
    out, depth, cur, i = [], 0, "", 0
    while i < len(sentence):
        ch = sentence[i]
        depth += ch in "([" 
        depth -= ch in ")]" and depth > 0
        if depth == 0 and ch in ",;" and sentence[i + 1:i + 2] == " ":
            out.append(cur)
            cur, i = "", i + 2
            continue
        cur += ch
        i += 1
    return [*out, cur]


def plain_spanish(text: Any, limit: int = 600) -> str | None:
    """Reescritura determinista (solo recorte y limpieza): sin códigos internos ni jerga del motor."""
    if not text:
        return None
    s = _clean_markdown(str(text))
    # Cabecera «Mercado -> Selección @ 1.35 (…)» que repite lo que ya se muestra aparte.
    s = re.sub(r"^[^.]*?->[^.]*?@\s*\d+[.,]\d+\s*(\([^()]*(?:\([^()]*\)[^()]*)*\))?\s*[.:;]?\s*", "", s)
    s = _FILE_REF.sub("", s)
    s = _drop_jargon_parentheses(s)
    s = _ODD.sub(lambda m: f"a cuota {m.group(1)},{m.group(2)}", s)
    s = re.sub(r"\ba (\d)\.(\d{2})\b", r"a cuota \1,\2", s)
    s = re.sub(r"\bTITULAR\b", "titular", s)
    # Niveles de rival de la ficha (TOP/MEDIO/BAJO) en castellano llano.
    s = re.sub(r"\brivales? (TOP|MEDIO|BAJO)\b", lambda m: "rivales " + _LEVEL[m.group(1)], s)
    s = re.sub(r"\b(?:el |los |al )?(TOP|MEDIO|BAJO)\b", lambda m: "los " + _LEVEL_SHORT[m.group(1)], s)
    s = s.replace("->", "→")
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑ¿¡«(0-9])", s)
    kept: list[str] = []
    for sent in sentences:
        clauses = _top_level_clauses(sent)
        good, orphan = [], False
        for c in clauses:
            # Una subordinada («que…») no se sostiene sin la parte que se acaba de quitar: se va con ella.
            orphan = bool(c.strip()) and (bool(_JARGON.search(c)) or (orphan and bool(_RELATIVE.match(c))))
            if c.strip() and not orphan:
                good.append(c)
        if not good:
            continue
        joined = ", ".join(c.strip() for c in good)
        if not re.search(r"[.!?]$", joined):
            joined += "."
        kept.append(joined[0].upper() + joined[1:])
    out = ""
    for sent in kept:
        if len(out) + len(sent) + 1 > limit:
            break
        out = f"{out} {sent}".strip()
    if not out and kept:
        out = kept[0][:limit].rsplit(" ", 1)[0] + "…"
    out = re.sub(r"\s+([,.;])", r"\1", out)
    return out or None


_CONCLUSION_RE = re.compile(r"^#{2,3}[^\n]*conclusi[oó]n[^\n]*\n(.*?)(?=^#{1,3}\s|\Z)", re.I | re.M | re.S)
_READING_RE = re.compile(r"^[ \t]*(?:[-*][ \t]*)?(?:\d\.[ \t]*)?\**[ \t]*(?:\(a\)[ \t]*)?\**[ \t]*(?:\(a\)[ \t]*)?"
                         r"(?:(?:Mejor[ \t]+)?lectura[^\n:.]{0,40}?|futbol[ií]stica[ \t]*)[:.][ \t]*\**[ \t]*:?[ \t]*(.*)$", re.I | re.M)


def extract_plan(markdown: str | None) -> str | None:
    """«Lectura futbolística» de la doble conclusión del cierre (sección 8), en castellano llano."""
    if not markdown:
        return None
    sec = _CONCLUSION_RE.search(markdown)
    if not sec:
        return None
    body = sec.group(1)
    m = _READING_RE.search(body)
    if not m:
        return None
    text = m.group(1).strip()
    if len(text) < 20:  # la etiqueta va sola en su línea: el texto es el párrafo siguiente
        rest = body[m.end():].lstrip("\n").split("\n\n", 1)[0]
        text = " ".join(line.strip() for line in rest.splitlines()
                        if line.strip() and not re.search(r"\(b\)|veredicto", line, re.I))
    return plain_spanish(text, limit=700)


def market_text(header: Any) -> str:
    s = str(header or "").strip()
    s = re.sub(r"\s*\|\s*Tiempo reglamentario", " (90 minutos)", s)
    s = re.sub(r"\s*-\s*Tiempo reglamentario", " (90 minutos)", s)
    s = re.sub(r"\s*\|\s*1ª parte", " (1.ª parte)", s)
    s = re.sub(r"\s*-\s*1ª parte", " (1.ª parte)", s)
    s = re.sub(r"\s*\|\s*2ª parte", " (2.ª parte)", s)
    s = re.sub(r"\s*\|\s*", " · ", s)
    return s


_HANDICAP_LINE = re.compile(r"\(([+-]?\d+(?:[.,]\d+)?)\)")
_SELECTION_LINE = re.compile(r"(?<=[ (])(\d+(?:[.,]\d+)?)(\)?)$")


def selection_text(header: Any, selection: Any) -> str | None:
    """Selección con «+» en la línea positiva de un hándicap: la casa escribe «Marítimo 2» y «Braga -2».

    El signo es el de la propia selección en el ledger (la negativa ya trae «-»), no el del título, que va
    siempre desde el lado local. Solo actúa si el número final es la línea del título, para no tocar un
    nombre que acabe en cifra; los totales no son hándicap y quedan igual."""
    if selection is None:
        return None
    text = str(selection)
    line, own = _HANDICAP_LINE.search(str(header or "")), _SELECTION_LINE.search(text)
    if "hándicap" not in str(header or "").lower() or not line or not own:
        return text
    value = float(own.group(1).replace(",", "."))
    if value == 0 or value != abs(float(line.group(1).replace(",", "."))):
        return text
    return f"{text[:own.start()]}+{text[own.start():]}"


def _slug(text: Any) -> str:
    s = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:30]


def pick_key(match: dict[str, Any], pick: dict[str, Any]) -> str:
    """Clave pública estable: fecha, equipos, grupo y un hash corto (no reversible a los ids internos)."""
    day = _madrid_day(match.get("kickoff_utc") or match.get("kickoff_madrid")) or "sin-fecha"
    digest = hashlib.sha1(f"{match.get('fixture_id')}|{pick.get('selection_id')}|{pick.get('tipo')}".encode()
                          ).hexdigest()[:6]
    group = "principal" if pick.get("tipo") == "RESPALDO" else _slug(pick.get("tipo"))
    return f"{day}-{_slug(match.get('home'))}-{_slug(match.get('away'))}-{group}-{digest}"


def _madrid_day(value: Any) -> str | None:
    from bet_engine.ledger import epoch

    d = epoch.madrid_day(value)
    return d.isoformat() if d else None


def _minute_text(minute: int, extra: int | None) -> str:
    return f"{minute}+{extra}'" if extra else f"{minute}'"


# ------------------------------------------------------------------------------- clasificación de fallos

def _settle(pick: dict[str, Any], facts: Any, **changes: Any) -> Any:
    from bet_engine.markets.stats_settlement import settle_any

    f2 = replace(facts, **changes) if changes else facts
    return settle_any(pick.get("familia"), pick.get("canonical_key"), hg=f2.hg, ag=f2.ag, facts=f2,
                      header=pick.get("mercado"), literal=pick.get("seleccion"))


def _period(pick: dict[str, Any]) -> int:
    """0 = partido, 1 = 1.ª parte, 2 = 2.ª parte."""
    key = str(pick.get("canonical_key") or "")
    fam = str(pick.get("familia") or "")
    if key.startswith("h1_") or fam.endswith("_H1") or "_h1_" in key or "1ª parte" in str(pick.get("mercado")):
        return 1
    if key.startswith("h2_") or fam.endswith("_H2") or "_h2_" in key or "2ª parte" in str(pick.get("mercado")):
        return 2
    return 0


def _with_goal(facts: Any, side: str, period: int) -> dict[str, Any]:
    minute = 30 if period == 1 else 60 if period == 2 else 55
    hg, ag = facts.hg + (side == "home"), facts.ag + (side == "away")
    ht = facts.ht
    if period == 1 and ht is not None:
        ht = (ht[0] + (side == "home"), ht[1] + (side == "away"))
    goals = tuple(sorted((*(facts.goals or ()), (side, minute, None)), key=lambda g: (g[1], g[2] or 0)))
    return {"hg": hg, "ag": ag, "ht": ht, "goals": goals if facts.goals is not None else None}


def _without_goal(facts: Any, goal: tuple) -> dict[str, Any]:
    goals = list(facts.goals or ())
    goals.remove(goal)
    side, minute = goal[0], goal[1]
    ht = facts.ht
    if minute <= 45 and ht is not None:
        ht = (ht[0] - (side == "home"), ht[1] - (side == "away"))
    return {"hg": facts.hg - (side == "home"), "ag": facts.ag - (side == "away"), "ht": ht, "goals": tuple(goals)}


def _period_stats(match: dict[str, Any], period: int) -> dict[str, dict[str, Any]] | None:
    """Remates, a puerta, córners y xG por lado en el periodo (partido = estadística de 90')."""
    half = match.get("half")
    if period in (1, 2):
        return half.get(period) if half else None
    facts = match.get("facts")
    if facts is None:
        return None
    xg = (match.get("events") or {}).get("xg")
    out = {}
    for i, side in enumerate(("home", "away")):
        out[side] = {"shots": facts.shots[i] if facts.shots else None,
                     "on_target": facts.on_target[i] if facts.on_target else None,
                     "corners": facts.corners[i] if facts.corners else None,
                     "xg": xg[i] if xg else None}
    if all(v is None for s in out.values() for v in s.values()):
        return None
    return out


def dominated(stats: dict[str, dict[str, Any]] | None, side: str, period: int) -> bool:
    """¿El lado dominó claramente el periodo? Umbrales fijos, más altos en el partido entero que en una parte."""
    if not stats:
        return False
    own, rival = stats.get(side) or {}, stats.get("away" if side == "home" else "home") or {}

    def ge(a: Any, b: Any, factor: float, floor: float) -> bool:
        return isinstance(a, (int, float)) and isinstance(b, (int, float)) and a >= floor and a >= factor * max(b, 1)

    # Si hay xG y el propio es bajo, los remates no prueban dominio (muchos tiros sin ocasión clara).
    if isinstance(own.get("xg"), (int, float)) and own["xg"] < (1.0 if period == 0 else 0.6):
        return False
    if period == 0:
        xg_ok = (isinstance(own.get("xg"), (int, float)) and isinstance(rival.get("xg"), (int, float))
                 and own["xg"] >= 1.5 and own["xg"] - rival["xg"] >= 1.0)
        return (ge(own.get("shots"), rival.get("shots"), 2.0, 14) or ge(own.get("on_target"), rival.get("on_target"), 2.0, 6)
                or xg_ok)
    xg_ok = (isinstance(own.get("xg"), (int, float)) and isinstance(rival.get("xg"), (int, float))
             and own["xg"] >= 0.8 and own["xg"] >= 2 * max(rival["xg"], 0.1))
    return (ge(own.get("shots"), rival.get("shots"), 3.0, 7)
            or (ge(own.get("corners"), rival.get("corners"), 3.0, 5) and (own.get("shots") or 0) >= 5) or xg_ok)


def _stats_line(stats: dict[str, dict[str, Any]] | None, names: dict[str, str], period: int) -> str | None:
    if not stats:
        return None
    label = {0: "En el partido", 1: "En la 1.ª parte", 2: "En la 2.ª parte"}[period]
    parts = []
    for key, word in (("shots", "remates"), ("on_target", "a puerta"), ("corners", "córners"), ("xg", "xG")):
        h, a = (stats.get("home") or {}).get(key), (stats.get("away") or {}).get(key)
        if h is None or a is None:
            continue
        fmt = (lambda v: f"{v:.2f}".replace(".", ",")) if key == "xg" else str
        parts.append(f"{word} {fmt(h)}-{fmt(a)}")
    if not parts:
        return None
    return f"{label} ({names['home']}-{names['away']}): " + ", ".join(parts) + "."


def _xg(v: float) -> str:
    return f"{v:.2f}".replace(".", ",")


def _goal_minute(goal: tuple) -> int:
    return int(goal[1])


def classify_loss(pick: dict[str, Any], match: dict[str, Any]) -> dict[str, Any]:
    """Etiqueta de un pick perdido con los datos que la sostienen. Ver docstring del módulo."""
    facts = match.get("facts")
    events = match.get("events") or {}
    names = {"home": match.get("home") or "Local", "away": match.get("away") or "Visitante"}
    period = _period(pick)

    def result(tipo: str, explicacion: str, datos: list[str]) -> dict[str, Any]:
        return {"tipo": tipo, "etiqueta": FAILURE_LABELS[tipo], "explicacion": explicacion,
                "datos": [d for d in datos if d]}

    if facts is None:
        return result("SIN_DATOS_SUFICIENTES", "No hay estadísticas fiables del partido para explicar el fallo.", [])
    score_line = f"Final {facts.hg}-{facts.ag}" + (f" ({facts.ht[0]}-{facts.ht[1]} al descanso)." if facts.ht else ".")
    stats = _period_stats(match, period)
    datos = [score_line, _stats_line(stats, names, period)]
    if period != 0:
        datos.append(_stats_line(_period_stats(match, 0), names, 0))

    if str(pick.get("familia") or "").startswith(PLAYER_FAMILIES_PREFIX):
        return _classify_player(pick, match, facts, events, result, datos)

    reds = [r for r in events.get("rojas") or [] if r["minuto"] < RED_MINUTE]
    base = _settle(pick, facts) if pick.get("canonical_key") else None
    needed: list[str] = []
    if base is False:
        for side in ("home", "away"):
            if _settle(pick, facts, **_with_goal(facts, side, period)) is True:
                needed.append(side)
    # Lado que habría necesitado dos goles más (p. ej. ganar tras ir 0-1).
    needed2 = [s for s in ("home", "away") if base is False and s not in needed and _settle(
        pick, facts, **_with_goal(replace(facts, **_with_goal(facts, s, period)), s, period)) is True]

    # 1. Imprevisto: roja temprana al lado que el pick necesitaba (o a cualquiera si no dependía de un lado).
    sides = needed + needed2
    relevant_reds = [r for r in reds if not sides or r["equipo"] in sides]
    if not reds and facts.reds and sum(facts.reds) and match.get("half"):
        # Sin eventos: solo se sabe la parte. Una roja de la 1.ª parte cuenta como temprana.
        first = match["half"][1]
        for side in ("home", "away"):
            if (first[side].get("red") or 0) > 0 and (not sides or side in sides):
                relevant_reds.append({"equipo": side, "minuto": None, "extra": None})
    if relevant_reds:
        r = relevant_reds[0]
        when = f"en el {_minute_text(r['minuto'], r['extra'])}" if r["minuto"] is not None else "en la 1.ª parte"
        return result("IMPREVISTO", f"Expulsión de {names[r['equipo']]} {when}: el partido dejó de ser el que se "
                                    "había analizado.", datos)

    # 2a. Varianza: sin un gol tardío (88' o descuento) el pick ganaba.
    if base is False and facts.goals:
        for goal in facts.goals:
            if _goal_minute(goal) >= LATE_MINUTE and _settle(pick, facts, **_without_goal(facts, goal)) is True:
                minute = _minute_text(goal[1], goal[2])
                return result("VARIANZA", f"El pick iba ganando hasta el gol de {names[goal[0]]} en el {minute}.",
                              [*datos, f"Gol decisivo: {names[goal[0]]}, {minute}."])
    # 2b. Varianza: le faltó un gol al equipo que dominó, o se lo anularon / falló un penalti.
    for side in needed:
        lost_goal = [e for e in (events.get("goles_anulados") or []) + (events.get("penaltis_fallados") or [])
                     if e["equipo"] == side and (period == 0 or (e["minuto"] <= 45) == (period == 1))]
        if lost_goal:
            e = lost_goal[0]
            kind = "penalti fallado" if e in (events.get("penaltis_fallados") or []) else "gol anulado"
            return result("VARIANZA", f"A {names[side]} le faltó un gol y tuvo un {kind} en el "
                                      f"{_minute_text(e['minuto'], e['extra'])}.", datos)
        if dominated(stats, side, period):
            where = {0: "el partido", 1: "la 1.ª parte", 2: "la 2.ª parte"}[period]
            return result("VARIANZA", f"{names[side]} dominó {where} con claridad, pero no llegó el gol que "
                                      "faltaba.", datos)
    full = _period_stats(match, 0)
    # 2c. Varianza: el lado que el pick necesitaba generó mucho más (xG) y el rival marcó muy por encima del suyo.
    if base is False and full and all(isinstance((full.get(s) or {}).get("xg"), (int, float)) for s in ("home", "away")):
        goals_of = {"home": facts.hg, "away": facts.ag}
        for side in needed + needed2:
            rival = "away" if side == "home" else "home"
            own_xg, rival_xg = full[side]["xg"], full[rival]["xg"]
            if own_xg - rival_xg >= 1.0 and goals_of[rival] - rival_xg >= 1.5:
                return result("VARIANZA", f"{names[side]} generó mucho más (xG {_xg(own_xg)} frente a "
                                          f"{_xg(rival_xg)}), pero {names[rival]} marcó {goals_of[rival]} goles con "
                                          f"ese xG.", datos)
        # 2d. Varianza: «Menos de» goles perdido con un xG muy por debajo de la línea.
        m_under = re.fullmatch(r"(?:h([12])_)?(?:(home|away)_)?under_(\d+)_5_goals", str(pick.get("canonical_key") or ""))
        scope = _period_stats(match, int(m_under.group(1))) if m_under and m_under.group(1) else full
        if m_under and scope and all(isinstance((scope.get(s) or {}).get("xg"), (int, float)) for s in ("home", "away")):
            team = m_under.group(2)
            xg_total = scope[team]["xg"] if team else scope["home"]["xg"] + scope["away"]["xg"]
            line = int(m_under.group(3)) + 0.5
            if xg_total <= line - 1.0:
                return result("VARIANZA", f"Las ocasiones fueron las de un partido de pocos goles (xG {_xg(xg_total)} "
                                          f"para una línea de {str(line).replace('.', ',')}), pero entraron casi todas.",
                              datos)
    # 3. Lectura equivocada (hay datos y nada de lo anterior). Sin estadísticas, no se puede separar.
    if full is None and stats is None:
        return result("SIN_DATOS_SUFICIENTES", "Solo consta el marcador; no basta para separar mala suerte de "
                                               "mala lectura.", datos)
    return result("LECTURA_EQUIVOCADA", "El partido no siguió el guion que justificaba el pick.", datos)


def _classify_player(pick: dict[str, Any], match: dict[str, Any], facts: Any, events: dict[str, Any],
                     result: Any, datos: list[str]) -> dict[str, Any]:
    from bet_engine.markets import player_settlement

    name = pick.get("seleccion")
    players = facts.players or {}
    starters = players.get("starters") or []
    pid = next((p[0] for p in starters if player_settlement.same_player(name, p[1])), None)
    if pid is None:
        pid = next((p[0] for p in players.get("played") or [] if player_settlement.same_player(name, p[1])), None)
    stats = (players.get("stats") or {}).get(str(pid)) if pid is not None else None
    if stats is None:
        return result("SIN_DATOS_SUFICIENTES", "No consta la estadística individual del jugador.", datos[:1])
    line = (f"{name}: {stats.get('shots', 0)} remates, {stats.get('on_target', 0)} a puerta, "
            f"{stats.get('fouls_committed', 0)} faltas, {stats.get('tackles', 0)} entradas, "
            f"{stats.get('assists', 0)} asistencias.")
    datos = [datos[0], line]
    is_starter = any(p[0] == pid for p in starters)
    subs = [c for c in events.get("cambios") or []
            if any(player_settlement.same_player(name, n) for n in c.get("jugadores") or [])]
    if is_starter and subs and subs[0]["minuto"] < SUB_MINUTE:
        c = subs[0]
        return result("IMPREVISTO", f"{name} fue sustituido en el {_minute_text(c['minuto'], c['extra'])}: no tuvo "
                                    "los minutos que el pick necesitaba.", datos)
    fam = str(pick.get("familia") or "")
    if fam in ("PLAYER_SCORER", "PLAYER_SCORER_H1") and (stats.get("on_target") or 0) >= 2:
        return result("VARIANZA", f"{name} tuvo {stats['on_target']} tiros a puerta y no marcó.", datos)
    return result("LECTURA_EQUIVOCADA", "El jugador no produjo lo que se esperaba de su papel en el partido.", datos)


# ---------------------------------------------------------------------------------------- salida pública

def match_facts_public(match: dict[str, Any]) -> dict[str, Any] | None:
    facts = match.get("facts")
    score = match.get("marcador") or {}
    if facts is None and not score.get("ft"):
        return None
    summary = match.get("summary") or {}
    names = {"home": match.get("home"), "away": match.get("away")}
    goals = []
    raw_goals = summary.get("goals") if isinstance(summary.get("goals"), list) else None
    if raw_goals is None and facts is not None and facts.goals:
        raw_goals = [[g[0], g[1], g[2], False] for g in facts.goals]
    for g in raw_goals or []:
        goals.append({"minuto": _minute_text(int(g[1]), g[2] if isinstance(g[2], int) else None),
                      "minuto_orden": int(g[1]) + (g[2] or 0) / 100 if isinstance(g[2], int) else int(g[1]),
                      "equipo": "local" if g[0] == "home" else "visitante", "nombre_equipo": names.get(g[0]),
                      "propia_meta": bool(g[3]) if len(g) > 3 else False})
    events = match.get("events") or {}
    half = match.get("half")

    def trio(key: str, total: Any) -> dict[str, Any] | None:
        t = list(total) if total else None
        h1 = [half[1]["home"].get(key), half[1]["away"].get(key)] if half else None
        h2 = [half[2]["home"].get(key), half[2]["away"].get(key)] if half else None
        h1 = h1 if h1 and None not in h1 else None
        h2 = h2 if h2 and None not in h2 else None
        if t is None and h1 is None:
            return None
        return {"total": t, "primera": h1, "segunda": h2}

    xg_total = events.get("xg")
    return {
        "final": score.get("ft"), "descanso": score.get("ht"),
        "goles": goals,
        "corners": trio("corners", facts.corners if facts else score.get("corners")),
        "remates": trio("shots", facts.shots if facts else None),
        "a_puerta": trio("on_target", facts.on_target if facts else None),
        "xg": trio("xg", xg_total),
        "amarillas": list(facts.yellows) if facts and facts.yellows else score.get("amarillas"),
        "rojas": list(facts.reds) if facts and facts.reds else score.get("rojas"),
        "expulsiones": [{"minuto": _minute_text(r["minuto"], r["extra"]),
                         "equipo": "local" if r["equipo"] == "home" else "visitante"} for r in events.get("rojas") or []],
        "penaltis_fallados": [{"minuto": _minute_text(r["minuto"], r["extra"]),
                               "equipo": "local" if r["equipo"] == "home" else "visitante"}
                              for r in events.get("penaltis_fallados") or []],
        "goles_anulados": [{"minuto": _minute_text(r["minuto"], r["extra"]),
                            "equipo": "local" if r["equipo"] == "home" else "visitante"}
                           for r in events.get("goles_anulados") or []],
        "posesion": events.get("posesion"),
    }


def _round(v: Any, n: int = 4) -> Any:
    return round(float(v), n) if isinstance(v, (int, float)) else None


def public_pick(match: dict[str, Any], pick: dict[str, Any], notes: dict[str, Any]) -> dict[str, Any]:
    group, label, subtype = PUBLIC_TYPES[pick["tipo"]]
    key = pick_key(match, pick)
    state = pick["liquidacion"]
    odd = _round(pick.get("cuota"), 3)
    profit = pick.get("profit_units")
    if profit is None:
        profit = (odd - 1.0 if state == "GANADA" else -1.0 if state == "PERDIDA" else 0.0) if odd else None
    out = {
        "clave": key, "grupo": group, "tipo": label, "subtipo": subtype,
        "mercado": market_text(pick.get("mercado")),
        "seleccion": selection_text(pick.get("mercado"), pick.get("seleccion")),
        "cuota": odd, "registrado_utc": _iso_utc(pick.get("registrado_utc")), "resultado": state, "unidades": _round(profit, 3),
        "clv_pct": _round(pick.get("clv_pct")),
        "bajo_cuota_minima": bool(odd is not None and odd < 1.30 and group == "principal"),
        "por_que": plain_spanish(pick.get("reason_full") or pick.get("motivo")),
        "por_que_fuente": "cierre",
        "fallo": classify_loss(pick, match) if state == "PERDIDA" else None,
        "nota_editorial": False,
        "serie": pick.get("serie") or "v1", "fija_dia": bool(pick.get("fija_dia")),
    }
    if out["fija_dia"]:
        out["tipo"], out["subtipo"] = "Fija del día, calculada a 1 unidad", "Fija del día"
    elif out["serie"] == "v2":
        out.update({"grupo": "papel", "tipo": "Pick en papel, no suma unidades", "subtipo": "En papel", "unidades": None,
                    "bajo_cuota_minima": bool(odd is not None and odd < 1.30)})
    note = notes.get(key)
    if isinstance(note, dict):
        if note.get("por_que"):
            out["por_que"], out["por_que_fuente"] = str(note["por_que"]), "editorial"
        if state == "PERDIDA" and (note.get("por_que_fallo") or note.get("tipo_fallo")):
            fallo = dict(out["fallo"] or {})
            tipo = str(note.get("tipo_fallo") or fallo.get("tipo") or "")
            if tipo in FAILURE_LABELS:
                fallo["tipo"], fallo["etiqueta"] = tipo, FAILURE_LABELS[tipo]
            if note.get("por_que_fallo"):
                fallo["explicacion"] = str(note["por_que_fallo"])
            fallo.setdefault("datos", [])
            out["fallo"] = fallo
        out["nota_editorial"] = True
    return out


def _without_private_names(text: str | None) -> str | None:
    """Quita las frases que nombran una casa de apuestas o a un analista (el texto se publica antes del partido)."""
    if not text:
        return None
    kept = [s for s in re.split(r"(?<=[.!?])\s+", text) if not _PRIVATE_NAMES.search(s)]
    return " ".join(kept) or None


def _drop_heading(text: str | None, pick: dict[str, Any]) -> str | None:
    """Quita la frase inicial que solo repite mercado, selección y cuota (ya van en sus campos)."""
    m = re.match(r"([^.]{0,160}?) a cuota \d+,\d+\.\s+", text or "")
    return text[m.end():] if m and m.group(1).endswith(str(pick.get("seleccion"))) else text


def _batch_start(match: dict[str, Any]) -> datetime | None:
    """Hora programada del lote en Madrid."""
    from bet_engine.ledger import epoch

    try:
        dt = datetime.fromisoformat(str(match.get("hour_madrid")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(epoch.MADRID) if dt.tzinfo else dt.replace(tzinfo=epoch.MADRID)


def add_batches(entries: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]],
                firsts: dict[str, dict[str, Any]], now_utc: str) -> None:
    """Añade los campos del lote a cada pick público. `entries` = (partido interno, pick interno, pick público)."""
    from bet_engine.ledger import pick_validity

    starts = sorted({s for m, _, _ in entries if (s := _batch_start(m))})
    names: dict[datetime, str] = {}
    per_day: dict[str, int] = {}
    for s in starts:
        day = s.date().isoformat()
        per_day[day] = per_day.get(day, 0) + 1
        names[s] = f"{day}-{per_day[day]}"
    saved: dict[datetime, dict[str, dict[str, Any]]] = {}
    for m, _, _ in entries:
        s, row = _batch_start(m), firsts.get(m.get("packet_id") or "")
        if s and row:
            saved.setdefault(s, {})[m["packet_id"]] = row
    for m, pick, pub in entries:
        s = _batch_start(m)
        rows = list(saved.get(s, {}).values()) if s else []
        # Dos paquetes de la misma hora: un solo primero, el de más puntuación entre los ya guardados.
        best = max((r for r in rows if r.get("fixture_id") is not None),
                   key=lambda r: (r.get("score") or 0.0, str(r["packet_id"])), default=None)
        pub.update({
            "lote": names.get(s), "lote_hora": s.strftime("%H:%M") if s else None,
            "mayor_puntuacion": bool(best and (best["fixture_id"], best["selection_id"]) == (
                m.get("fixture_id"), pick.get("selection_id"))) if rows else None,
            # Con dos paquetes solo es fija cuando ninguno puede cambiar ya.
            "mayor_puntuacion_fija": all(pick_validity.has_started(r["lock_utc"], now_utc) for r in rows) if rows else None,
        })


def open_matches(matches: list[dict[str, Any]], notes: dict[str, Any], *, epoch_start: date | None = None,
                 published: Iterable[str] = (), entries: list[tuple] | None = None) -> list[dict[str, Any]]:
    """`abiertos`: por hora de inicio. `published` = claves de pick ya liquidadas, que no pueden repetirse aquí.
    `entries` recoge cada pick para ponerle después su lote (`add_batches`)."""
    skip, out = set(published), []
    for m in sorted(matches, key=lambda x: (x.get("kickoff_utc") or x.get("kickoff_madrid") or "")):
        kickoff = m.get("kickoff_utc") or m.get("kickoff_madrid")
        day, pick = _madrid_day(kickoff), m["picks"][0]
        key = pick_key(m, pick)
        if key in skip or (epoch_start is not None and (day is None or day < epoch_start.isoformat())):
            continue
        note = notes.get(key)
        editorial = note.get("por_que") if isinstance(note, dict) else None
        why = str(editorial) if editorial else _drop_heading(
            plain_spanish(pick.get("reason_full") or pick.get("motivo")), pick)
        out.append({
            "clave": f"{day}-{_slug(m.get('home'))}-{_slug(m.get('away'))}",
            "fecha": day, "inicio_utc": _iso_utc(kickoff), "liga": m.get("competition"),
            "pais": country_text(m.get("country")),
            "local": m.get("home"), "visitante": m.get("away"),
            "lectura_partido": _without_private_names(m.get("plan")),
            "pick": {"clave": key, "mercado": market_text(pick.get("mercado")),
        "seleccion": selection_text(pick.get("mercado"), pick.get("seleccion")),
                     "cuota": _round(pick.get("cuota"), 3),
                     # Hora en que el pick entró en el ledger; null si no consta, nunca la de exportación.
                     "registrado_utc": _iso_utc(pick.get("registrado_utc")), "por_que": _without_private_names(why),
                     "etiqueta": pick.get("etiqueta"), "etiqueta_texto": OPEN_LABELS.get(pick.get("etiqueta")),
                     "fija_cierre_utc": _iso_utc(pick.get("fija_cierre_utc"))},
        })
        if entries is not None:
            entries.append((m, pick, out[-1]["pick"]))
    return out


def _roi_margin(units: list[float]) -> float | None:
    """Margen de error del ROI (95 %, ± en tanto por uno): 1,96 errores típicos de la media por pick."""
    n = len(units)
    if n < 2:
        return None
    mean = sum(units) / n
    return round(1.96 * (sum((u - mean) ** 2 for u in units) / (n - 1) / n) ** 0.5, 4)


def summarize(picks: list[dict[str, Any]], day_of: dict[str, str]) -> dict[str, Any]:
    """Liquidados (sin nulas), ganados, acierto frente al que exige la cuota, unidades, ROI y curva por día."""
    decided = [p for p in picks if p["resultado"] in ("GANADA", "PERDIDA")]
    won = [p for p in decided if p["resultado"] == "GANADA"]
    units = sum(p["unidades"] or 0.0 for p in picks)
    implied = [1.0 / p["cuota"] for p in decided if p.get("cuota")]
    clv = [p["clv_pct"] for p in decided if p.get("clv_pct") is not None]
    by_day: dict[str, dict[str, float]] = {}
    for p in picks:
        d = by_day.setdefault(day_of[p["clave"]], {"unidades": 0.0, "n": 0, "ganados": 0})
        d["unidades"] += p["unidades"] or 0.0
        d["n"] += p["resultado"] in ("GANADA", "PERDIDA")
        d["ganados"] += p["resultado"] == "GANADA"
    curve, acc = [], 0.0
    for day in sorted(by_day):
        acc += by_day[day]["unidades"]
        curve.append({"fecha": day, "unidades_dia": round(by_day[day]["unidades"], 3),
                      "acumulado": round(acc, 3), "picks": int(by_day[day]["n"]), "ganados": int(by_day[day]["ganados"])})
    return {"liquidados": len(decided), "ganados": len(won), "perdidos": len(decided) - len(won),
            "nulos": sum(1 for p in picks if p["resultado"] == "NULA"),
            "acierto": round(len(won) / len(decided), 4) if decided else None,
            "acierto_exigido": round(sum(implied) / len(implied), 4) if implied else None,
            "cuota_media": round(sum(p["cuota"] for p in decided if p.get("cuota")) / len(implied), 3) if implied else None,
            "unidades": round(units, 3), "roi": round(units / len(decided), 4) if decided else None,
            "roi_margen": _roi_margin([p["unidades"] or 0.0 for p in decided]),
            "clv_medio": round(sum(clv) / len(clv), 4) if clv else None, "clv_n": len(clv),
            "evolucion": curve}


def _hits_only(picks: list[dict[str, Any]], day_of: dict[str, str]) -> dict[str, Any]:
    """Los picks en papel se cuentan, pero nunca llevan unidades."""
    full = summarize(picks, day_of)
    return {k: full[k] for k in ("liquidados", "ganados", "perdidos", "nulos", "acierto", "acierto_exigido", "cuota_media")}


def build(matches: list[dict[str, Any]], *, open_: list[dict[str, Any]] | None = None, notes: dict[str, Any] | None = None,
          epoch_start: date | None = None, generated_utc: str | None = None,
          firsts: dict[str, dict[str, Any]] | None = None, fija_desde: date | None = None) -> dict[str, Any]:
    """Documento público a partir de la estructura de `collect` (función pura: los tests la usan directamente)."""
    notes = {k: v for k, v in (notes or {}).items() if not str(k).startswith("_")}
    out_matches = []
    day_of: dict[str, str] = {}
    late = 0
    generated_utc = generated_utc or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    entries: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    for m in sorted(matches, key=lambda x: (x.get("kickoff_utc") or x.get("kickoff_madrid") or "")):
        day = _madrid_day(m.get("kickoff_utc") or m.get("kickoff_madrid"))
        if epoch_start is not None and (day is None or day < epoch_start.isoformat()):
            continue
        picks = [p for p in m.get("picks") or [] if p.get("tipo") in PUBLIC_TYPES and p.get("vigente", True)
                 and p.get("liquidacion") in SETTLED]
        on_time = [p for p in picks if not _late(m, p)]
        late += bool(m.get("fuera_de_plazo") or (picks and not on_time))
        picks = on_time
        if not picks:
            continue
        pub = [public_pick(m, p, notes) for p in picks]
        entries.extend((m, p, out) for p, out in zip(picks, pub))
        pub.sort(key=lambda p: (p["grupo"] != "principal", p["subtipo"]))
        for p in pub:
            day_of[p["clave"]] = day or "sin-fecha"
        kickoff = m.get("kickoff_utc") or m.get("kickoff_madrid")
        out_matches.append({
            "clave": f"{day}-{_slug(m.get('home'))}-{_slug(m.get('away'))}",
            "fecha": day, "inicio_utc": _iso_utc(kickoff), "liga": m.get("competition"),
            "pais": country_text(m.get("country")),
            "local": m.get("home"), "visitante": m.get("away"),
            "lectura_partido": m.get("plan"),
            "hechos": match_facts_public(m), "picks": pub,
        })
    principal = [p for m in out_matches for p in m["picks"] if p["grupo"] == "principal"]
    fails: dict[str, int] = {}
    for p in principal:
        if p.get("fallo"):
            fails[p["fallo"]["tipo"]] = fails.get(p["fallo"]["tipo"], 0) + 1
    days = [m["fecha"] for m in out_matches if m["fecha"]]
    abiertos = open_matches(open_ or [], notes, epoch_start=epoch_start, published=day_of, entries=entries)
    add_batches(entries, firsts or {}, generated_utc)
    return {
        "version": SCHEMA_VERSION,
        "generado_utc": generated_utc,
        "desde": epoch_start.isoformat() if epoch_start else (min(days) if days else None),
        "hasta": max(days) if days else None,
        "resumen_principal": summarize(principal, day_of),
        **({"fija_desde": fija_desde.isoformat(),
            "resumen_v1": summarize([p for p in principal if p["serie"] == "v1"], day_of),
            "resumen_v2": summarize([p for p in principal if p["serie"] == "v2"], day_of),
            "resumen_papel": _hits_only([p for m in out_matches for p in m["picks"] if p["grupo"] == "papel"], day_of)}
           if fija_desde else {}),
        "fallos_por_tipo": {"principal": _fail_counts(principal)},
        "etiquetas_fallo": FAILURE_LABELS,
        # Partidos cuyo pick no se publica porque entró en el registro con el partido empezado.
        "excluidos": {"fuera_de_plazo": late},
        "abiertos": abiertos,
        "partidos": out_matches,
    }


def _fail_counts(picks: list[dict[str, Any]]) -> dict[str, int]:
    out = {k: 0 for k in FAILURE_LABELS}
    for p in picks:
        if p.get("fallo"):
            out[p["fallo"]["tipo"]] += 1
    return out


def _iso_utc(value: Any) -> str | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ------------------------------------------------------------------------------------- privacidad

_PRIVATE_PATTERNS = (re.compile(r"/Users/|/home/|[A-Za-z]:\\\\"), re.compile(r"@[\w.-]+\.\w{2,}"),
                     re.compile(r"\.sqlite|\.md\b|resultado_cierre|outputs/"),
                     re.compile(r"\b[0-9a-f]{32}\b"))  # id interno de paquete
_PRIVATE_NAMES = re.compile(r"(?i)\b(?:yo ?sports|bwin|kambi|pinnacle|bet365|betfair|william hill|codere|sportium|"
                            r"winamax|claude[ _]code|deepseek|gemini|perplexity)\b")
_PRIVATE_KEYS = {"fixture_id", "selection_id", "id", "analista", "analista_origen", "analyst", "response_path",
                 "refresh_id", "packet_id", "casa", "canonical_key", "autor", "db"}


def privacy_problems(doc: Any, path: str = "$") -> list[str]:
    """Claves o valores que no deben salir en el JSON público."""
    problems: list[str] = []
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k in _PRIVATE_KEYS:
                problems.append(f"{path}.{k}")
            problems.extend(privacy_problems(v, f"{path}.{k}"))
    elif isinstance(doc, list):
        for i, v in enumerate(doc):
            problems.extend(privacy_problems(v, f"{path}[{i}]"))
    elif isinstance(doc, str):
        for pat in _PRIVATE_PATTERNS:
            if pat.search(doc):
                problems.append(f"{path}: {doc[:60]}")
                break
    return problems


def load_notes(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--out", required=True, type=Path, help="Ruta del historial.json público")
    parser.add_argument("--db", type=Path, default=ROOT / "outputs" / "ledger" / "ledger.sqlite")
    parser.add_argument("--outputs-root", type=Path, default=ROOT / "outputs")
    parser.add_argument("--notes", type=Path, default=None,
                        help="notas_editoriales.json (por defecto, en la raíz del proyecto web)")
    args = parser.parse_args(argv)
    from bet_engine.ledger import daily_pick, epoch

    notes_path = args.notes
    if notes_path is None:
        try:
            notes_path = args.out.resolve().parents[2] / "notas_editoriales.json"
        except IndexError:
            notes_path = None
    view = load_view(args.db, args.outputs_root)
    open_ = collect_open(args.db, view)
    doc = build(collect(args.db, args.outputs_root, view), open_=open_, notes=load_notes(notes_path), epoch_start=epoch.start(),
                firsts=saved_firsts(args.db), fija_desde=daily_pick.start())
    problems = privacy_problems(doc)
    if problems:
        print("ERROR: el historial público contiene datos privados:", *problems[:20], sep="\n  ", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    rp = doc["resumen_principal"]
    print(f"Historial público: {len(doc['partidos'])} partidos ({doc['desde']} → {doc['hasta']}) → {args.out}")
    print(f"  Pick principal: {rp['ganados']}/{rp['liquidados']} (acierto {rp['acierto']}, exige {rp['acierto_exigido']}), "
          f"{rp['unidades']:+.2f} u, ROI {rp['roi']}, nulos {rp['nulos']}")
    print(f"  Abiertos (pick principal sin resultado): {len(doc['abiertos'])}")
    print(f"  Fallos: {doc['fallos_por_tipo']}")
    print(f"  Fuera por registrarse tras el inicio: {doc['excluidos']['fuera_de_plazo']} partido(s)")
    print(f"  Notas editoriales aplicadas: {sum(1 for m in doc['partidos'] for p in m['picks'] if p['nota_editorial'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
