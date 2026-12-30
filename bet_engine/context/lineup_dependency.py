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
MAX_KEY_PLAYERS = 5


def validate(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    """`{"prensa_contradictoria": [{"jugador", "fuentes": [a, b], "efecto"}], "senales": [...], "jugadores_clave"?: [...]}`.
    Devuelve (normalizado, motivo_error); (None, None) si el cierre no lo declara."""
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        return None, "ONCE_INVALIDO(un objeto)"
    disputes, signals = raw.get("prensa_contradictoria"), raw.get("senales", [])
    key_players = raw.get("jugadores_clave", [])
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
    if not isinstance(key_players, list) or len(key_players) > MAX_KEY_PLAYERS or any(
            not isinstance(p, str) or not p.strip() for p in key_players):
        return None, f"ONCE_INVALIDO(jugadores_clave: lista de 0 a {MAX_KEY_PLAYERS} nombres no vacíos)"
    norm_result: dict[str, Any] = {"prensa_contradictoria": out, "senales": list(dict.fromkeys(signals))}
    if "jugadores_clave" in raw:
        norm_result["jugadores_clave"] = list(dict.fromkeys(p.strip() for p in key_players))
    return norm_result, None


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


def missing_from_xi(reason: Any, once: dict[str, Any] | None,
                    api_roster: Iterable[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Jugadores clave del respaldo (`once.jugadores_clave` o citados en `reason`) que NO son TITULAR en el XI
    confirmado (auditoría 2026-12-30; Newport–Shrewsbury: el respaldo dependía del juego directo a Kion Etete y
    Etete no salió en el XI)."""
    roster = list(api_roster or [])
    if not roster:
        return []
    starters = [str(p.get("name") or "") for p in roster if p.get("role") == "TITULAR" and p.get("name")]
    subs = [str(p.get("name") or "") for p in roster if p.get("role") != "TITULAR" and p.get("name")]
    alerts: list[dict[str, str]] = []
    seen: set[str] = set()
    for kp in (once or {}).get("jugadores_clave") or []:
        if any(mentions(st, kp) or mentions(kp, st) for st in starters):
            continue
        is_sub = any(mentions(sb, kp) or mentions(kp, sb) for sb in subs)
        key = (_tokens(kp) or [kp.lower()])[-1]
        if key not in seen:
            seen.add(key)
            alerts.append({"jugador": kp, "estado": "SUPLENTE" if is_sub else "AUSENTE_DEL_XI", "origen": "jugadores_clave"})
    text = str(reason or "")
    for sb in subs:
        toks = _tokens(sb)
        if not toks or len(toks[-1]) < 4 or toks[-1] in seen:
            continue
        if any((_tokens(st) or [""])[-1] == toks[-1] for st in starters):
            continue
        if mentions(text, sb):
            seen.add(toks[-1])
            alerts.append({"jugador": sb, "estado": "SUPLENTE", "origen": "reason"})
    return alerts


def withdrawn_key_players(backup_row: dict[str, Any] | None, withdrawn_rows: Iterable[dict[str, Any]],
                          live_catalog: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """Detecta en `hour-batch-close-capture` si la casa retiró mercados de un jugador clave del Pick Principal
    (`Newport–Shrewsbury` 2026-12-29: la casa retiró a Kion Etete en el secundario mientras el Pick Principal
    «Newport va por delante» dependía de Etete)."""
    if not backup_row:
        return []
    reason = str(backup_row.get("reason") or "")
    try:
        import json
        once = json.loads(backup_row.get("lineup_json") or "{}") if isinstance(backup_row.get("lineup_json"), str) else (backup_row.get("once") or {})
    except ValueError:
        once = {}
    declared = list((once or {}).get("jugadores_clave") or [])
    alerts: list[dict[str, str]] = []
    seen: set[str] = set()
    for w in withdrawn_rows or ():
        fam = str(w.get("market_family") or "").upper()
        cand = str(w.get("selection_literal") or "").strip()
        if not cand or (not fam.startswith("PLAYER") and "goleador" not in str(w.get("market_header_literal") or "").lower()):
            continue
        toks = _tokens(cand)
        if not toks:
            continue
        matched_decl = any(mentions(cand, kp) or mentions(kp, cand) for kp in declared)
        matched_reason = len(toks[-1]) >= 4 and mentions(reason, cand)
        if (matched_decl or matched_reason) and toks[-1] not in seen:
            seen.add(toks[-1])
            alerts.append({"jugador": cand, "motivo": "PROP_RETIRADO_POR_LA_CASA",
                           "origen": "jugadores_clave" if matched_decl else "reason"})
    entries = (live_catalog or {}).get("entries") or []
    live_player_entries = [
        e for e in entries
        if (str(e.get("target_scope") or "").upper() == "PLAYER" or str(e.get("market_family") or "").upper().startswith("PLAYER"))
        and e.get("odd") is not None
    ]
    if live_player_entries and declared:
        live_names = [f"{e.get('target_entity') or ''} {e.get('selection_literal') or ''}" for e in live_player_entries]
        for kp in declared:
            toks = _tokens(kp)
            if not toks or toks[-1] in seen:
                continue
            if not any(mentions(ln, kp) for ln in live_names):
                seen.add(toks[-1])
                alerts.append({"jugador": kp, "motivo": "SIN_MERCADOS_DE_JUGADOR_EN_CIERRE", "origen": "jugadores_clave"})
    return alerts


INSTRUCTION = (
    "**¿Este respaldo depende del once? (decisión del usuario, 2026-12-25; obligatorio en `pick_respaldo`).** Añade "
    '`"once": {"prensa_contradictoria": [{"jugador": "...", "fuentes": ["medio A: juega", "medio B: baja"], "efecto": '
    '"por qué cambia este pick"}], "senales": [], "jugadores_clave": ["Nombre Apellido"]}`. '
    "En `jugadores_clave` (opcional, 0 a 5 nombres propios tal como salen en la ficha/catálogo) anota los futbolistas "
    "cuya titularidad sostiene el mecanismo de este pick principal (p. ej. el 9 referencia en `Newport–Shrewsbury` "
    "2026-12-29: Kion Etete no jugó y la captura de cierre/XI avisa para vetar o rehacer). "
    "En `prensa_contradictoria` van solo los jugadores **clave para este pick** sobre los que dos fuentes se "
    "contradicen (juega o no juega, sancionado o no). `[]` si no hay ninguno; una duda médica sin versiones "
    "opuestas no es una contradicción, y con las dos alineaciones oficiales delante ya no hay disputa. Con una sola, el pick queda **en papel hasta que un cierre lo revise con las "
    "dos alineaciones oficiales**: antes de aceptarlo busca otra selección que aguante juegue o no ese jugador. "
    "`senales` no frena nada, solo se mide: " + "; ".join(f"`{k}` ({v})" for k, v in SIGNALS.items()) + ". "
    "**Rumores:** en cualquier `context_factors`, un factor basado en un rumor o en una versión que otra fuente niega "
    "lleva `\"rumor\": true`: nunca suma a favor (cuenta 0), pero sí puede restar. Separa lo confirmado de lo dudoso "
    "en factores distintos: si un factor a favor nombra a un jugador en disputa, cuenta 0 entero."
)
