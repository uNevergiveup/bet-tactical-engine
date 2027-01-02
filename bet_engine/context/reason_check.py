"""Control de motivos del pick principal antes de guardarlo (decisión del usuario, 2027-01-02).

Revisión de 69 cierres (41 fallados y 28 acertados): 21 de los fallados y 7 de los acertados tenían un fallo de
razonamiento. Lo repetido: sumar puntos por rachas que la cuota ya conoce (Arsenal–Bournemouth), usar partidos del
entrenador anterior (Angers–Strasbourg) y callar el dato en contra (Vancouver–St. Louis: ganó por 2+ sus 4 últimos
en casa y el motivo no lo decía). Aquí se contrasta el pick con `ficha_partido.json`, sin red y sin LLM:

- `DATO_EN_CONTRA_OMITIDO`: en un tramo de la ficha el pick se cumple mucho menos de lo que exige la cuota y el
  motivo no lo cita.
- `ENTRENADOR_ACTUAL_EN_CONTRA` / `ENTRENADOR_NUEVO_SIN_CITAR`: lo mismo con el técnico de hoy, o técnico nuevo que
  el motivo no menciona.
- `RACHA_SUMA_PUNTOS`: un `context_factor` a favor que es una racha o un historial entre los dos.
- `CONTRADICE_SU_GUION`: el pick falla en los marcadores que el propio cierre da por más probables.

**Solo avisa**: no rechaza, no cambia el pick, los puntos ni las unidades. Los avisos se guardan en
`llm_pivots.reason_flags` y `pivots-report` compara los picks con y sin aviso. Los umbrales se fijaron conociendo esos
resultados: lo que diga sobre picks anteriores no prueba que acierte. Que no haya avisos no significa que el motivo
sea bueno.
"""
from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from bet_engine.markets.stats_settlement import MatchFacts, settle_any

MIN_GROUP = 5        # partidos mínimos de un tramo para avisar
MIN_COACH = 3        # con el entrenador actual basta una muestra menor
MAX_RATE = 0.40      # el tramo solo es «en contra» si el pick falla al menos 6 de cada 10 veces...
MIN_GAP = 0.15       # ...y queda al menos 15 puntos por debajo de lo que exige la cuota
NEW_COACH = 5        # con menos partidos que estos el técnico es «nuevo»

CODES = {
    "DATO_EN_CONTRA_OMITIDO": "la ficha tiene un dato en contra que el motivo no cita",
    "ENTRENADOR_ACTUAL_EN_CONTRA": "con el entrenador de hoy el pick casi no se cumple y el motivo no lo cita",
    "ENTRENADOR_NUEVO_SIN_CITAR": "el equipo cambió de entrenador y el motivo no lo dice",
    "RACHA_SUMA_PUNTOS": "suma puntos por una racha o un historial que la cuota ya conoce",
    "CONTRADICE_SU_GUION": "el pick falla en los marcadores que el propio cierre ve más probables",
}
_STREAK_RE = re.compile(
    r"\b(racha|rachas|invict\w*|h2h|historial|cruces? directos?|enfrentamientos? previos?|pleno|siempre|patron|"
    r"ultim[oa]s \d+)\b")
_COUNT_RE = re.compile(r"(?<![\d.,/])(\d{1,2})\s*(?:/|de)\s*(\d{1,2})(?![\d.,/])")
_SCORE_RE = re.compile(r"\s*(\d{1,2})\s*-\s*(\d{1,2})\s*")

INSTRUCTION = (
    "**Control de motivos (2027-01-02).** Al guardar el cierre se contrasta tu pick con la ficha y se avisa si callas un "
    "dato en contra, si usas partidos del entrenador anterior como si fueran del actual, si sumas puntos por rachas o "
    "si el pick falla en tu propio guion. Adelántate: añade a `pick_respaldo` la clave `\"marcadores_probables\": "
    "[\"1-0\", \"2-1\", \"1-1\"]` con los 3 a 5 marcadores a 90' (local-visitante) que tu plan ve más probables, del más al "
    "menos probable y **escritos antes de elegir el pick**; di en `reason` cuántas veces se cumple el pick con el "
    "entrenador de hoy y en la sede de hoy, y pon en `en_contra` el tramo de la ficha que peor le va."
)


def _norm(text: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(text or "").replace("ı", "i"))
    return "".join(c for c in raw if not unicodedata.combining(c)).lower()


def _is_streak(factor: Any) -> bool:
    """Racha, historial o recuento de partidos («7/9», «4 de 5»); «15/12» es una fecha, no un recuento."""
    text = _norm(factor)
    return bool(_STREAK_RE.search(text)) or any(
        int(m.group(1)) <= int(m.group(2)) and int(m.group(2)) >= 3 for m in _COUNT_RE.finditer(text))


def _hit(pick: dict[str, Any], match: dict[str, Any], side: str) -> bool | None:
    """¿Se habría cumplido el pick en este partido, con el equipo en el lado que ocupa hoy? None si falta el dato."""
    home = side == "home"

    def pair(own: Any, rival: Any) -> tuple[int, int] | None:
        return None if own is None or rival is None else ((int(own), int(rival)) if home else (int(rival), int(own)))

    score = pair(match.get("gf"), match.get("ga"))
    if score is None or match.get("status") not in {"FT", "AET", "PEN"}:
        return None
    goals = None
    if match.get("timeline_status") == "OK" and isinstance(match.get("timeline"), list):
        rival = "away" if home else "home"
        goals = tuple((side if g[1] == "own" else rival, int(g[0]), None) for g in match["timeline"])
    facts = MatchFacts(hg=score[0], ag=score[1], status=match.get("status"),
                       ht=pair(match.get("ht_gf"), match.get("ht_ga")),
                       corners=pair(match.get("corners"), match.get("corners_opp")),
                       shots=pair(match.get("shots"), match.get("shots_opp")),
                       on_target=pair(match.get("sot"), match.get("sot_opp")), goals=goals)
    return _settle(pick, facts)


def _settle(pick: dict[str, Any], facts: MatchFacts) -> bool | None:
    out = settle_any(pick.get("market_family"), pick.get("canonical_key"), hg=facts.hg, ag=facts.ag, facts=facts)
    return out if isinstance(out, bool) else None


def groups(pick: dict[str, Any], dossier: dict[str, Any]) -> list[dict[str, Any]]:
    """Cuántas veces se habría cumplido el pick en cada tramo de la ficha, sin amistosos."""
    out = []
    for side, venue in (("home", "H"), ("away", "A")):
        team = (dossier.get("sides") or {}).get(side) or {}
        matches = [m for m in team.get("matches") or [] if m.get("comp_kind") != "AMISTOSO"]
        regime = team.get("coach_regime") or {}
        cuts = [("sus partidos de la ficha", "TODO", matches), ("sus últimos 10", "ULTIMOS_10", matches[:10]),
                ("sus partidos en casa" if side == "home" else "sus partidos fuera", "SEDE",
                 [m for m in matches if m.get("venue") == venue])]
        if regime.get("status") == "CAMBIO_EN_MUESTRA" and regime.get("since"):
            cuts.append((f"sus partidos con {regime.get('current')}", "ENTRENADOR",
                         [m for m in matches if str(m.get("date")) >= str(regime["since"])]))
        for label, code, rows in cuts:
            hits = [h for m in rows if (h := _hit(pick, m, side)) is not None]
            if hits:
                out.append({"lado": side, "equipo": team.get("team"), "tramo": code, "texto": label,
                            "cumple": sum(hits), "n": len(hits)})
    return out


def _cited(text: str, hits: int, n: int) -> bool:
    """El motivo cita el tramo, por lo que se cumple o por lo que falla («4 de 10», «6/10»)."""
    return any(re.search(rf"(?<!\d){k}\s*(?:/|de(?:\s+(?:sus|los|las))?)\s*(?:ultim[oa]s\s*)?{n}(?!\d)", text)
               for k in (hits, n - hits))


def _scores(raw: Any) -> list[tuple[int, int]]:
    found = [_SCORE_RE.fullmatch(str(s)) for s in raw] if isinstance(raw, list) else []
    return [(int(m.group(1)), int(m.group(2))) for m in found if m][:5]


def review(pick: dict[str, Any], backup: dict[str, Any], dossier: dict[str, Any] | None) -> dict[str, Any]:
    """Avisos del pick principal. `pick` es la fila resuelta contra el catálogo y `backup` el objeto `pick_respaldo`."""
    alerts: list[dict[str, str]] = []

    def add(code: str, text: str) -> None:
        alerts.append({"codigo": code, "texto": text})

    factors = backup.get("context_factors") or []
    text = _norm(" ".join([str(backup.get("reason") or ""), *map(str, backup.get("en_contra") or []),
                           *(f"{f.get('factor')} {f.get('evidence')}" for f in factors)]))
    need = 1.0 / float(pick["odd_at_pivot"])
    rows = groups(pick, dossier) if dossier else []
    worst: dict[str, Any] | None = None
    for g in rows:
        rate = g["cumple"] / g["n"]
        coach = g["tramo"] == "ENTRENADOR"
        if (g["n"] < (MIN_COACH if coach else MIN_GROUP) or rate > MAX_RATE or rate > need - MIN_GAP
                or _cited(text, g["cumple"], g["n"])):
            continue
        if coach:
            add("ENTRENADOR_ACTUAL_EN_CONTRA", f"{g['equipo']}: se cumple en {g['cumple']} de {g['n']} de {g['texto']}; "
                                               f"la cuota exige {need:.0%}")
        elif worst is None or rate < worst["cumple"] / worst["n"]:
            worst = g
    if worst:  # un solo aviso, con el peor tramo de los dos equipos
        g = worst
        add("DATO_EN_CONTRA_OMITIDO", f"{g['equipo']}: se cumple en {g['cumple']} de {g['n']} de {g['texto']}; "
                                      f"la cuota exige {need:.0%}")
    for side in ("home", "away"):
        team = ((dossier or {}).get("sides") or {}).get(side) or {}
        regime = team.get("coach_regime") or {}
        names = [_norm(regime.get(k)).split() or [""] for k in ("current", "previous")]
        surname = names[0][-1]
        if names[0][0][:1] == names[1][0][:1] and SequenceMatcher(None, surname, names[1][-1]).ratio() >= 0.75:
            continue  # el mismo técnico escrito de dos formas («Sebastian Hoeness» / «S. Hoeneß»)
        if (regime.get("status") == "CAMBIO_EN_MUESTRA" and int(regime.get("matches") or 0) < NEW_COACH and surname
                and not re.search(rf"\b{re.escape(surname)}\b", text)):
            add("ENTRENADOR_NUEVO_SIN_CITAR", f"{team.get('team')}: {regime.get('current')} solo lleva "
                                              f"{regime.get('matches')} partido(s); el resto de la ficha es de "
                                              f"{regime.get('previous')}")
    for f in factors:
        if float(f.get("pp") or 0) > 0 and not f.get("en_precio") and _is_streak(f.get("factor")):
            add("RACHA_SUMA_PUNTOS", f"{f['factor']} ({float(f['pp']):+g} pp)")
    scores = _scores(backup.get("marcadores_probables"))
    judged = [(s, hit) for s in scores if (hit := _settle(pick, MatchFacts(hg=s[0], ag=s[1], status="FT"))) is not None]
    failed = [s for s, hit in judged if not hit]
    if judged and (not judged[0][1] or len(failed) * 2 > len(judged)):
        add("CONTRADICE_SU_GUION", "falla con " + ", ".join(f"{h}-{a}" for h, a in failed)
            + f" ({len(failed)} de {len(judged)} marcadores de su plan)")
    return {"avisos": alerts, "ficha": bool(dossier), "tramos": len(rows), "declarados": len(scores),
            "marcadores": len(judged)}


def load_dossier(packet_root: Path | str, fixture_id: int) -> dict[str, Any] | None:
    try:
        return json.loads((Path(packet_root) / "events" / str(fixture_id) / "ficha_partido.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None


def note(result: dict[str, Any], *, declared_scores: bool) -> str:
    """Texto que ve el analista al guardar el cierre."""
    lines = []
    if not result["ficha"]:
        lines.append("AVISO control de motivos incompleto: no se encontró la ficha del partido")
    elif not result["tramos"]:
        lines.append("AVISO control de motivos: la ficha no permite contar cuántas veces se cumple este mercado")
    if not declared_scores:
        lines.append("AVISO el respaldo no declara `marcadores_probables`: no se pudo comparar con su propio guion")
    lines += [f"AVISO motivo {a['codigo']}: {a['texto']}" for a in result["avisos"]]
    if result["avisos"]:
        lines.append("Corrige el motivo, respóndelo en `en_contra` o elige otro pick y vuelve a guardar. No bloquea.")
    return "".join("\n" + line for line in lines)
