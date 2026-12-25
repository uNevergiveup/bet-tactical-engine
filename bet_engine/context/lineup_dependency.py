"""Respaldo que depende del once porque la prensa se contradice (decisión del usuario, 2026-12-25).

Keçiörengücü–Kocaelispor: un medio daba por ausentes a cuatro atacantes y otro lo negaba; el cierre contó el rumor
como punto a favor y el pick salió jugable sin alineaciones. Uno de los «ausentes» marcó dos goles.

Prueba sobre 88 respaldos cerrados sin once (8–24 dic 2026, criterios fijados antes de mirar resultados): esperar
siempre que el pick «dependa del once» no separa aciertos (26/36 frente a 37/50 de los firmes). Solo destacó la
prensa contradictoria sobre un jugador clave, 0/3, una muestra mínima. Por eso:

1. **Prensa contradictoria** → el respaldo va en papel hasta que un cierre lo revise con los 22 titulares.
2. **Un rumor** (o un factor que nombra a un jugador en disputa) no suma puntos a favor; sí puede restar.
3. **Las demás señales** se guardan sin frenar nada y `pivots-report` las mide.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

# Señales que solo se miden. Prensa contradictoria no va aquí: es la única que frena.
SIGNALS = {
    "VETO_POR_XI": "el cierre describe un once posible que rompería el pick",
    "COPA_ROTACION": "copa o torneo continental con rotaciones esperadas",
    "AUSENCIA_SUPUESTA": "el motivo se apoya en una baja o suplencia sin confirmar",
    "CAMBIO_DE_DIBUJO": "un cambio de sistema posible rompería el pick",
}
MAX_DISPUTES = 5


def validate(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    """`{"prensa_contradictoria": [{"jugador", "fuentes": [a, b], "efecto"}], "senales": [...]}`. Devuelve
    (normalizado, motivo_error); (None, None) si el cierre no lo declara."""
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        return None, "ONCE_INVALIDO(un objeto)"
    disputes, signals = raw.get("prensa_contradictoria"), raw.get("senales", [])
    if not isinstance(disputes, list) or len(disputes) > MAX_DISPUTES:
        return None, f"ONCE_INVALIDO(prensa_contradictoria: lista de 0 a {MAX_DISPUTES})"
    out = []
    for item in disputes:
        player, effect = (item.get("jugador"), item.get("efecto")) if isinstance(item, dict) else (None, None)
        sources = item.get("fuentes") if isinstance(item, dict) else None
        if not all(isinstance(v, str) and v.strip() for v in (player, effect)):
            return None, "ONCE_INVALIDO(cada contradicción lleva jugador y efecto no vacíos)"
        if not isinstance(sources, list) or len([s for s in sources if isinstance(s, str) and s.strip()]) < 2:
            return None, f"ONCE_INVALIDO(contradicción sobre {player.strip()}: cita las dos fuentes que discrepan)"
        out.append({"jugador": player.strip(), "efecto": effect.strip(),
                    "fuentes": [s.strip() for s in sources if isinstance(s, str) and s.strip()]})
    if not isinstance(signals, list) or any(s not in SIGNALS for s in signals):
        return None, f"ONCE_INVALIDO(senales solo admite {', '.join(SIGNALS)})"
    return {"prensa_contradictoria": out, "senales": list(dict.fromkeys(signals))}, None


def _tokens(text: Any) -> list[str]:
    # La ı turca no tiene descomposición y NFKD la borraría («Altıntaş»).
    raw = unicodedata.normalize("NFKD", str(text or "").replace("ı", "i")).encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+", raw)


def mentions(text: Any, player: str) -> bool:
    """¿El texto nombra al jugador por su apellido (última palabra del nombre)?"""
    name = _tokens(player)
    return bool(name) and name[-1] in _tokens(text)


def neutralize_disputed(factors: Iterable[dict[str, Any]], once: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Deja en 0 pp los factores a favor que nombran a un jugador en disputa, aunque no se marcaran como rumor."""
    players = [d["jugador"] for d in (once or {}).get("prensa_contradictoria") or []]
    out = []
    for f in factors:
        hit = next((p for p in players if mentions(f"{f['factor']} {f['evidence']}", p)), None)
        if hit and f["pp"] > 0:
            f = {**f, "pp": 0.0, "pp_declarado": f["pp"], "rumor": True, "jugador_en_disputa": hit}
        out.append(f)
    return out


def needs_lineup(once: dict[str, Any] | None) -> bool:
    return bool((once or {}).get("prensa_contradictoria"))


def players_label(once: dict[str, Any] | None) -> str:
    return ", ".join(d["jugador"] for d in (once or {}).get("prensa_contradictoria") or [])


INSTRUCTION = (
    "**¿Este respaldo depende del once? (decisión del usuario, 2026-12-25; obligatorio en `pick_respaldo`).** Añade "
    '`"once": {"prensa_contradictoria": [{"jugador": "...", "fuentes": ["medio A: juega", "medio B: baja"], "efecto": '
    '"por qué cambia este pick"}], "senales": []}`. '
    "En `prensa_contradictoria` van solo los jugadores **clave para este pick** sobre los que dos fuentes se "
    "contradicen (juega o no juega, sancionado o no). `[]` si no hay ninguno; una duda médica sin versiones "
    "opuestas no es una contradicción, y con las dos alineaciones oficiales delante ya no hay disputa. Con una sola, el pick queda **en papel hasta que un cierre lo revise con las "
    "dos alineaciones oficiales**: antes de aceptarlo busca otra selección que aguante juegue o no ese jugador. "
    "`senales` no frena nada, solo se mide: " + "; ".join(f"`{k}` ({v})" for k, v in SIGNALS.items()) + ". "
    "**Rumores:** en cualquier `context_factors`, un factor basado en un rumor o en una versión que otra fuente niega "
    "lleva `\"rumor\": true`: nunca suma a favor (cuenta 0), pero sí puede restar. Separa lo confirmado de lo dudoso "
    "en factores distintos: si un factor a favor nombra a un jugador en disputa, cuenta 0 entero."
)
