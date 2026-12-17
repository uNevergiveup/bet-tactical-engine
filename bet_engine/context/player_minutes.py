"""Perfil de minutos de un jugador antes de proponer un prop (decisión del usuario, 2026-12-13).

Un prop de jugador solo vale si el jugador juega los 90' con fiabilidad. Caso Hoffenheim–Bayern:
Prass (titular habitual) fue el primer cambio del partido, en el 50', y la apuesta de faltas 1+ se
perdió sin que él pudiera completarla. El perfil responde a «¿este jugador juega tiempo completo,
es suplente, entra y sale?» con la muestra de apariciones que ya trae `player_evidence["sample"]`
(minutos y rol de cada partido en que jugó; los partidos sin minutos no figuran).

Clases (de más a menos fiable):
- TITULAR_SOLIDO: >= 80 % de titularidades, juega de media >= 80' como titular y sale antes del 75' en <= 20 %.
- TITULAR_CON_RELEVOS: titular casi siempre (>= 70 %) pero con cambios frecuentes (media 68–80' o salidas tempranas).
- ROTATIVO: entra y sale del once (titular entre 40 y 70 %) o lo sustituyen pronto con frecuencia.
- SUPLENTE: titular en menos del 40 % de sus apariciones.
- MUESTRA_CORTA: menos de 5 apariciones; no se puede afirmar nada.

El perfil no predice qué cambio hará el entrenador (una lesión o un 3-0 a los 50' no se ven en
la muestra); solo descarta a quien ya se sabe que no completa los partidos.
"""
from __future__ import annotations

from typing import Any

MIN_APPEARANCES = 5
EARLY_EXIT_MINUTE = 75      # un titular que termina antes de este minuto cuenta como salida temprana
FULL_MINUTES = 85
RELIABLE = frozenset({"TITULAR_SOLIDO"})
NOT_RELIABLE = frozenset({"ROTATIVO", "SUPLENTE"})


def minutes_profile(sample: list[dict[str, Any]] | None) -> dict[str, Any]:
    games = [g for g in (sample or []) if (g.get("minutes") or 0) > 0]
    n = len(games)
    starts = [g for g in games if g.get("role") == "STARTER"]
    start_rate = len(starts) / n if n else 0.0
    mean_start = sum(g["minutes"] for g in starts) / len(starts) if starts else 0.0
    early = sum(1 for g in starts if g["minutes"] < EARLY_EXIT_MINUTE)
    early_rate = early / len(starts) if starts else 0.0
    full = sum(1 for g in starts if g["minutes"] >= FULL_MINUTES)
    full_rate = full / len(starts) if starts else 0.0
    if n < MIN_APPEARANCES:
        clase = "MUESTRA_CORTA"
    elif start_rate < 0.40:
        clase = "SUPLENTE"
    elif start_rate < 0.70 or early_rate > 0.40:
        clase = "ROTATIVO"
    elif start_rate >= 0.80 and mean_start >= 80 and early_rate <= 0.20:
        clase = "TITULAR_SOLIDO"
    else:
        clase = "TITULAR_CON_RELEVOS"
    notes = {
        "TITULAR_SOLIDO": "titular fijo que suele completar el partido",
        "TITULAR_CON_RELEVOS": "titular pero lo sustituyen con frecuencia: el prop puede quedarse sin minutos",
        "ROTATIVO": "entra y sale del once o lo cambian pronto: riesgo alto de no completar el prop",
        "SUPLENTE": "suele empezar en el banquillo: el prop se anula si no es titular",
        "MUESTRA_CORTA": f"menos de {MIN_APPEARANCES} apariciones: no se puede confirmar que juegue tiempo completo",
    }[clase]
    return {"clase": clase, "apariciones": n, "titularidades": len(starts), "tasa_titular": round(start_rate, 2),
            "minutos_medios_titular": round(mean_start, 1), "salidas_antes_75": early,
            "tasa_salida_temprana": round(early_rate, 2), "tasa_90": round(full_rate, 2), "nota": notes,
            "fiable": clase in RELIABLE}
