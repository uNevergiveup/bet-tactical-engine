"""Duelos de banda: lateral contra extremo con la alineación (2026-12-09, decisión del usuario).

Post-mortem Betis–Como (UCL J6): Assane Diao, puesto de 9 en el `grid` (5:1) pero extremo de oficio,
cayó a la izquierda y forzó la amarilla de Aitor Ruibal (lateral de circunstancias por la baja de
Bellerín) en el 24'. El motor tenía los datos en API-Football (`fixtures/players`: regates, faltas
recibidas y cometidas, veces regateado) pero no los cruzaba con el rival directo.

Este módulo:
  1. Ubica a cada titular en su carril (izquierda/centro/derecha) con el `grid` y la formación de la
     API. En API-Football la columna 1 es la izquierda del propio equipo (Fran García 2:1, Ruibal 2:4).
     La izquierda de un equipo se enfrenta a la derecha del otro.
  2. Calcula un perfil por 90' de cada jugador con su historial (regates intentados y buenos, faltas
     recibidas y cometidas, veces regateado, tarjetas), encogido hacia la media de su posición.
  3. Empareja cada lateral (o carrilero) con el atacante más adelantado del carril rival y, si el 9
     es un extremo de oficio (su carril habitual en el historial es una banda), también con él
     (`ROL_DUDOSO`). Si el lateral es débil (heredero, reconvertido o sin muestra), también con la
     punta única rival (`PUNTA_CONTRA_LATERAL_DEBIL`).
  4. Da un factor de duelo para las faltas y tarjetas del defensor: lo que provoca el atacante frente
     a la media de su posición, elevado a `beta` (`config/player_props.json` → `duel`). Con `beta` 0
     (por defecto, hasta que `tools/evaluate_player_props.py --duel` lo ajuste fuera de muestra) solo
     se muestra y no cambia el número del motor.
"""

from __future__ import annotations

from collections import Counter
from math import isfinite
from typing import Any, Iterable

# Medias por 90' de los titulares por posición (API-Football, temporadas 2025-2026 de la caché).
# Provisionales: `tools/evaluate_player_props.py --duel --write` las sustituye por las de la caché.
DEFAULT_PRIORS: dict[str, dict[str, float]] = {
    "dribbles_attempts": {"D": 0.7, "M": 1.6, "F": 2.4, "DEFAULT": 1.4},
    "dribbles_success": {"D": 0.35, "M": 0.8, "F": 1.1, "DEFAULT": 0.7},
    "fouls_drawn": {"D": 0.9, "M": 1.2, "F": 1.4, "DEFAULT": 1.1},
    "fouls_committed": {"D": 1.1, "M": 1.3, "F": 1.2, "DEFAULT": 1.2},
    "dribbled_past": {"D": 0.9, "M": 0.8, "F": 0.4, "DEFAULT": 0.7},
    "cards": {"D": 0.2, "M": 0.2, "F": 0.15, "DEFAULT": 0.18},
}
SHRINK_MINUTES = 450.0
FACTOR_BOUNDS = (0.75, 1.5)
# Familias del defensor que reciben el factor del atacante directo.
DUEL_FAMILIES = ("PLAYER_FOULS_COMMITTED", "PLAYER_CARDS")

_STAT_FIELDS = {
    "dribbles_attempts": (("dribbles", "attempts"),),
    "dribbles_success": (("dribbles", "success"),),
    "fouls_drawn": (("fouls", "drawn"),),
    "fouls_committed": (("fouls", "committed"),),
    "dribbled_past": (("dribbles", "past"),),
    "cards": (("cards", "yellow"), ("cards", "red")),
}

LANE_NAMES = {"L": "izquierda", "C": "centro", "R": "derecha"}
OPPOSITE = {"L": "R", "R": "L", "C": "C"}


def _count(value: Any) -> float | None:
    return float(value) if type(value) in (int, float) and isfinite(value) and value >= 0 else None


def _stat(stats: dict[str, Any], block: str, key: str) -> float | None:
    """Mismo criterio que `hour_batch_players.stat_value`: null dentro de un bloque presente = 0."""
    doc = stats.get(block)
    if not isinstance(doc, dict):
        return None
    value = doc.get(key)
    return 0.0 if value is None else _count(value)


def formation_widths(formation: str | None) -> list[int]:
    """"4-2-3-1" → [4, 2, 3, 1] (filas 2.. del `grid`; la 1 es el portero)."""
    out = []
    for part in str(formation or "").split("-"):
        part = part.strip()
        if not part.isdigit() or int(part) <= 0:
            return []
        out.append(int(part))
    return out


def parse_grid(grid: str | None) -> tuple[int, int] | None:
    try:
        row, col = (int(x) for x in str(grid or "").split(":"))
    except ValueError:
        return None
    return (row, col) if row >= 1 and col >= 1 else None


def lane_of(grid: str | None, formation: str | None) -> tuple[str, int, int] | None:
    """(carril L/C/R, fila, ancho de la fila) del `grid` en esa formación; None si no cuadra."""
    pos = parse_grid(grid)
    widths = formation_widths(formation)
    if not pos or not widths:
        return None
    row, col = pos
    if row == 1:
        return ("C", 1, 1)
    if row - 2 >= len(widths):
        return None
    width = widths[row - 2]
    if col > width:
        return None
    if width == 1 or (width % 2 == 1 and col == (width + 1) // 2):
        return ("C", row, width)
    if width == 2:  # doble pivote o dos puntas: centro
        return ("C", row, width)
    if col == 1:
        return ("L", row, width)
    if col == width:
        return ("R", row, width)
    return ("C", row, width)


def _pos_key(position: Any) -> str:
    text = str(position or "").strip().upper()[:1]
    return text if text in ("G", "D", "M", "F") else "DEFAULT"


def _priors(params: dict[str, Any] | None) -> dict[str, dict[str, float]]:
    out = {k: dict(v) for k, v in DEFAULT_PRIORS.items()}
    for metric, table in ((params or {}).get("priors") or {}).items():
        if metric in out and isinstance(table, dict):
            out[metric].update({k: float(v) for k, v in table.items() if isinstance(v, (int, float))})
    return out


def player_profile(games: Iterable[dict[str, Any]], *, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Perfil por 90' de un jugador con sus partidos (`stats` = bloque de API-Football, `minutes`,
    `grid`, `team_formation`, `position`). Devuelve tasa cruda, encogida y carril habitual."""
    priors = _priors(params)
    shrink = float((params or {}).get("shrink_minutes", SHRINK_MINUTES))
    totals: Counter = Counter()
    minutes_by_metric: Counter = Counter()
    lanes: Counter = Counter()
    positions: Counter = Counter()
    minutes = 0.0
    n = 0
    for game in games:
        mins = _count(game.get("minutes"))
        stats = game.get("stats") or {}
        if not mins:
            continue
        n += 1
        minutes += mins
        positions[_pos_key(game.get("position"))] += 1
        lane = lane_of(game.get("grid"), game.get("team_formation"))
        if lane:
            lanes[lane[0] if lane[1] > 1 else "G"] += 1
        for metric, fields in _STAT_FIELDS.items():
            values = [_stat(stats, block, key) for block, key in fields]
            if all(v is not None for v in values):
                totals[metric] += sum(values)
                minutes_by_metric[metric] += mins
    pos = positions.most_common(1)[0][0] if positions else "DEFAULT"
    per90, shrunk, ratio = {}, {}, {}
    for metric in _STAT_FIELDS:
        mins = minutes_by_metric[metric]
        prior = priors[metric].get(pos, priors[metric]["DEFAULT"])
        per90[metric] = round(totals[metric] / mins * 90.0, 2) if mins else None
        value = (totals[metric] + prior * shrink / 90.0) / (mins + shrink) * 90.0
        shrunk[metric] = round(value, 3)
        ratio[metric] = round(value / prior, 3) if prior > 0 else None
    habitual = lanes.most_common(1)[0][0] if lanes else None
    return {"n": n, "minutes": round(minutes), "position": pos, "per90": per90, "shrunk_per90": shrunk,
            "vs_position_mean": ratio, "habitual_lane": habitual, "lanes": dict(lanes)}


def duel_factor(attacker_profile: dict[str, Any] | None, family: str, params: dict[str, Any] | None) -> float:
    """Factor del atacante directo sobre las faltas o tarjetas del defensor: (faltas que provoca frente
    a la media de su posición) ** beta, acotado. Sin `beta` en la configuración vale 1.0."""
    spec = ((params or {}).get("families") or {}).get(family) or {}
    beta = float(spec.get("beta") or 0.0)
    ratio = ((attacker_profile or {}).get("vs_position_mean") or {}).get("fouls_drawn")
    if not beta or not ratio:
        return 1.0
    low, high = FACTOR_BOUNDS
    return max(low, min(high, float(ratio) ** beta))


def _wide_defender(players: list[dict[str, Any]], lane: str) -> dict[str, Any] | None:
    """Lateral del carril: fila 2 con 4 o más (línea de 4/5); si no, carrilero de la fila 3 (línea de 3)."""
    by_row: dict[int, list[dict[str, Any]]] = {}
    for p in players:
        if p.get("_lane"):
            by_row.setdefault(p["_lane"][1], []).append(p)
    for row in (2, 3):
        for p in by_row.get(row, []):
            ln, _, width = p["_lane"]
            if ln == lane and width >= 4 and (row == 2 or len(by_row.get(2, [])) <= 3):
                return p
    return None


def _attackers(players: list[dict[str, Any]], lane: str,
               profiles: dict[Any, dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    """Atacantes que pisan el carril `lane` (desde el punto de vista de su equipo): el más adelantado
    del carril y, si el 9 o un mediapunta tiene ese carril como habitual, también él (ROL_DUDOSO)."""
    wide = [p for p in players if p.get("_lane") and p["_lane"][0] == lane and p["_lane"][1] >= 3]
    out: list[tuple[dict[str, Any], str]] = []
    if wide:
        out.append((max(wide, key=lambda p: p["_lane"][1]), "CARRIL"))
    for p in players:
        if not p.get("_lane") or p["_lane"][0] != "C" or p["_lane"][1] < 4:
            continue
        habitual = (profiles.get((p.get("side"), p.get("player_id"))) or {}).get("habitual_lane")
        if habitual == lane:
            out.append((p, "ROL_DUDOSO"))
    return out


def build_wing_duels(api_roster: list[dict[str, Any]], formations: dict[str, str] | None,
                     profiles: dict[Any, dict[str, Any]], *, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Duelos de banda con el XI confirmado. `profiles`: {(lado, player_id): player_profile}."""
    formations = formations or {}
    starters: dict[str, list[dict[str, Any]]] = {"home": [], "away": []}
    for p in api_roster or []:
        if p.get("role") != "TITULAR" or p.get("side") not in starters:
            continue
        starters[p["side"]].append({**p, "_lane": lane_of(p.get("grid"), formations.get(p["side"]))})
    if not all(starters.values()) or not all(formations.get(s) for s in starters):
        return {"status": "SIN_XI_CON_GRID", "duels": []}
    duels = []
    for side, other in (("home", "away"), ("away", "home")):
        for lane in ("L", "R"):
            defender = _wide_defender(starters[side], lane)
            if not defender:
                continue
            d_prof = profiles.get((side, defender.get("player_id"))) or {}
            pairs = _attackers(starters[other], OPPOSITE[lane], profiles)
            weak = (not d_prof or (d_prof.get("minutes") or 0) < 270
                    or d_prof.get("position") not in ("D", "DEFAULT")
                    or d_prof.get("habitual_lane") not in (None, lane))
            if weak:
                # Lateral débil (heredero, reconvertido o sin muestra): el entrenador rival suele cargar
                # ese lado con su punta más rápida aunque el `grid` lo ponga de 9 (Diao contra Ruibal).
                listed = {p.get("player_id") for p, _ in pairs}
                for p in starters[other]:
                    ln = p.get("_lane")
                    if (ln and ln[0] == "C" and ln[1] >= 5 and ln[2] == 1
                            and p.get("player_id") not in listed):
                        pairs.append((p, "PUNTA_CONTRA_LATERAL_DEBIL"))
            for attacker, basis in pairs:
                a_prof = profiles.get((other, attacker.get("player_id"))) or {}
                flags = [basis] if basis != "CARRIL" else []
                if d_prof and d_prof.get("habitual_lane") not in (None, lane):
                    flags.append("DEFENSOR_FUERA_DE_SU_CARRIL")
                if not d_prof or (d_prof.get("minutes") or 0) < 270:
                    flags.append("DEFENSOR_MUESTRA_CORTA")
                if d_prof and d_prof.get("position") not in ("D", "DEFAULT"):
                    flags.append("LATERAL_DE_CIRCUNSTANCIAS")
                a_ratio = (a_prof.get("vs_position_mean") or {})
                d_ratio = (d_prof.get("vs_position_mean") or {})
                pressure = a_ratio.get("fouls_drawn")
                dribble = a_ratio.get("dribbles_attempts")
                tendency = d_ratio.get("fouls_committed")
                beaten = d_ratio.get("dribbled_past")
                heat = round(pressure * tendency, 3) if pressure and tendency else None
                if (heat and heat >= 1.4) or (pressure and pressure >= 1.3 and dribble and dribble >= 1.3
                                              and ("DEFENSOR_MUESTRA_CORTA" in flags
                                                   or "LATERAL_DE_CIRCUNSTANCIAS" in flags
                                                   or "DEFENSOR_FUERA_DE_SU_CARRIL" in flags)):
                    flags.append("DUELO_CALIENTE")
                duels.append({
                    "defender_side": side, "defender_lane": LANE_NAMES[lane],
                    "defender": {"player_id": defender.get("player_id"), "name": defender.get("name"),
                                 "grid": defender.get("grid"), "profile": d_prof or None},
                    "attacker": {"player_id": attacker.get("player_id"), "name": attacker.get("name"),
                                 "grid": attacker.get("grid"), "profile": a_prof or None},
                    "basis": basis,
                    "attacker_fouls_drawn_vs_mean": pressure, "attacker_dribbles_vs_mean": dribble,
                    "defender_fouls_committed_vs_mean": tendency, "defender_dribbled_past_vs_mean": beaten,
                    "heat_index": heat,
                    "duel_factor": {fam: round(duel_factor(a_prof, fam, params), 4) for fam in DUEL_FAMILIES},
                    "flags": flags,
                })
    return {"status": "OK", "formations": formations, "duels": duels,
            "note": ("vs_media = tasa por 90' encogida hacia la media de su posición; 1.0 = normal. "
                     "heat_index = faltas que provoca el atacante × faltas que comete el defensor (ambos vs media).")}


def defender_factors(duels_doc: dict[str, Any] | None) -> dict[tuple[str, int], dict[str, Any]]:
    """{(lado, player_id) del defensor: {familia: factor, 'attacker': nombre}} con el atacante que más
    faltas provoca de los que pisan su carril."""
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for duel in (duels_doc or {}).get("duels") or []:
        key = (duel["defender_side"], duel["defender"]["player_id"])
        current = out.get(key)
        strength = duel.get("attacker_fouls_drawn_vs_mean") or 0.0
        if current is None or strength > current["_strength"]:
            out[key] = {**duel["duel_factor"], "attacker": duel["attacker"]["name"], "_strength": strength}
    return out


def _fmt(value: Any, digits: int = 2) -> str:
    return "—" if value is None else f"{value:.{digits}f}" if isinstance(value, float) else str(value)


def duel_lines(duels_doc: dict[str, Any] | None, home: str, away: str) -> list[str]:
    """Tabla Markdown para el encargo del cierre."""
    duels = (duels_doc or {}).get("duels") or []
    if not duels:
        return []
    team = {"home": home, "away": away}
    lines = [
        "| Lateral (equipo, carril) | Min. muestra | Faltas com./90 (vs media) | Le regatean/90 | Atacante | Min. muestra | "
        "Regates int./90 (vs media) | Faltas recibidas/90 (vs media) | Índice | Avisos |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for d in duels:
        dp = d["defender"].get("profile") or {}
        ap = d["attacker"].get("profile") or {}
        dper, aper = dp.get("per90") or {}, ap.get("per90") or {}
        lines.append(
            f"| {d['defender']['name']} ({team[d['defender_side']]}, {d['defender_lane']}, grid {d['defender']['grid']}) "
            f"| {dp.get('minutes', 0)} | {_fmt(dper.get('fouls_committed'))} ({_fmt(d['defender_fouls_committed_vs_mean'])}) "
            f"| {_fmt(dper.get('dribbled_past'))} | {d['attacker']['name']} (grid {d['attacker']['grid']}) "
            f"| {ap.get('minutes', 0)} | {_fmt(aper.get('dribbles_attempts'))} ({_fmt(d['attacker_dribbles_vs_mean'])}) "
            f"| {_fmt(aper.get('fouls_drawn'))} ({_fmt(d['attacker_fouls_drawn_vs_mean'])}) | {_fmt(d['heat_index'])} "
            f"| {', '.join(d['flags']) or '—'} |")
    return lines
