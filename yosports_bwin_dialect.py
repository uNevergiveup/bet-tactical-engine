#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Traduce mercados de YoSports (Kambi) al "dialecto Bwin" que lee el motor.

El motor (``motor_probabilistico.parse_odds``, ``bet_engine.markets.bwin_catalog`` y
los mercados derivados) reconoce los títulos y selecciones literales de Bwin:
``Total de goles | Tiempo reglamentario`` con ``Más de 2,5``, ``Resultado del
partido | 1ª parte`` con ``<local>/X/<visitante>``, etc. Este módulo convierte cada
mercado de Kambi a ese formato usando la etiqueta inglesa del criterio (estable)
y el tipo de selección (``OT_ONE``, ``OT_OVER``...), nunca el texto en español.

Lo que no tiene equivalente seguro en Bwin se conserva con su nombre de
YoSports y el sufijo ``(YoSports)`` para que el motor lo vea como no modelado
en vez de confundirlo con un mercado Bwin. No se traducen los totales de tarjetas
de equipo/partido (Kambi y Bwin no cuentan igual la roja, regla 24e de Bwin) ni las
paradas sin equipo. Los conteos de Opta (tiros, a puerta, faltas, fueras de juego)
se traducen con los dos lados del Más/Menos para que el motor quite el margen.
"""
from __future__ import annotations

import re
from typing import Iterable

NATIVE_SUFFIX = " (YoSports)"
PERIODS = (
    (re.compile(r"\s*-\s*1st Half$", re.I), "1ª parte"),
    (re.compile(r"\s*-\s*2nd Half$", re.I), "2ª parte"),
)
SIDE = {"OT_ONE": "home", "OT_CROSS": "draw", "OT_TWO": "away"}
# Conteos de partido/equipo de Kambi (Opta) -> títulos que `bwin_catalog` ya reconoce, con
# selección "Más de X,5" / "Menos de X,5". El sufijo "(Settled using Opta data)" se ignora.
_OPTA = r"(?: \(.*\))?"
COUNT_MARKETS = (
    (rf"Total Shots on Target by (?P<team>.+?){_OPTA}", "{team}: Tiros a portería"),
    (rf"Total Shots on Target{_OPTA}", "Tiros a portería del partido"),
    (rf"Total Shots by (?P<team>.+?){_OPTA}", "{team}: Tiros"),
    (rf"Total Shots{_OPTA}", "Tiros del partido"),
    (rf"Total Fouls conceded by (?P<team>.+?){_OPTA}", "{team}: Faltas"),
    (rf"Total Fouls conceded{_OPTA}", "Faltas del partido"),
    (rf"Total Offsides by (?P<team>.+?){_OPTA}", "{team}: Fueras de juego"),
    (rf"Total Offsides{_OPTA}", "Fueras de juego del partido"),
)


def num(value: float) -> str:
    """2.5 -> '2,5'; -1.0 -> '-1' (formato Bwin)."""
    return f"{value:g}".replace(".", ",")


def split_period(label: str) -> tuple[str, str]:
    for pattern, period in PERIODS:
        if pattern.search(label):
            return pattern.sub("", label).strip(), period
    return label.strip(), "Tiempo reglamentario"


def _ou(row: dict, threshold_word: str | None = None) -> str | None:
    line = row.get("linea")
    if line is None:
        return None
    kind = row.get("outcome_type")
    if kind == "OT_OVER":
        return f"Más de {num(line)}"
    if kind == "OT_UNDER":
        return f"Menos de {num(line)}"
    return None


def _plus(row: dict) -> int | None:
    """Over 0.5 -> 1 (para mercados Bwin 'N+'). Solo líneas x.5 y lado 'Más de'."""
    line = row.get("linea")
    if row.get("outcome_type") != "OT_OVER" or line is None or abs(line % 1 - 0.5) > 1e-9:
        return None
    return int(line + 0.5)


def _team_of(text: str, home: str, away: str) -> str | None:
    low = text.lower()
    if home and home.lower() in low:
        return home
    if away and away.lower() in low:
        return away
    return None


def _side_name(row: dict, home: str, away: str, draw: str = "X") -> str | None:
    side = SIDE.get(row.get("outcome_type", ""))
    return {"home": home, "away": away, "draw": draw}.get(side or "")


def translate_row(row: dict, home: str, away: str) -> tuple[str, str] | None:
    """(título Bwin, selección Bwin) o None si no hay equivalente seguro."""
    label, period = split_period(str(row.get("mercado_en") or ""))
    kind = row.get("outcome_type", "")
    yes = kind == "OT_YES"
    no = kind == "OT_NO"
    yes_no = "Sí" if yes else ("No" if no else None)

    # Resultado 1X2 por periodo.
    if label in {"Full Time", "Match Odds", "Half Time", "2nd Half"}:
        per = {"Half Time": "1ª parte", "2nd Half": "2ª parte"}.get(label, period)
        sel = _side_name(row, home, away)
        return (f"Resultado del partido | {per}", sel) if sel else None
    if label == "Double Chance":
        sel = {"OT_ONE_OR_CROSS": f"{home} o X", "OT_CROSS_OR_TWO": f"X o {away}",
               "OT_ONE_OR_TWO": f"{home} o {away}"}.get(kind)
        return (f"Doble oportunidad | {period}", sel) if sel else None
    if label == "Draw No Bet":
        sel = _side_name(row, home, away, draw="")
        return (f"Ganador sin empate | {period}", sel) if sel else None
    if label in {"Total Goals", "Total Corners"}:
        what = "goles" if label == "Total Goals" else "córners"
        sel = _ou(row)
        return (f"Total de {what} | {period}", sel) if sel else None
    m = re.fullmatch(r"Total (Goals|Corners) by (.+)", label, re.I)
    if m:
        team = _team_of(m.group(2), home, away)
        what = "goles" if m.group(1).lower() == "goals" else "córners"
        sel = _ou(row)
        return (f"{team} - Total de {what} | {period}", sel) if team and sel else None
    if label == "Both Teams To Score":
        return (f"Ambos equipos marcan | {period}", yes_no) if yes_no else None
    if label == "Correct Score":
        sel = str(row.get("seleccion_en") or "").strip()
        if not re.fullmatch(r"\d+-\d+", sel):
            return None
        return f"Marcador exacto | {period}", sel
    if label == "Half Time/Full Time":
        parts = str(row.get("seleccion_en") or "").split("/")
        names = {"1": home, "X": "Empate", "2": away}
        if len(parts) != 2 or any(p not in names for p in parts):
            return None
        return "Descanso/Final del partido", f"{names[parts[0]]} / {names[parts[1]]}"
    if label == "3-Way Handicap":
        line = row.get("linea")
        if line is None or line % 1:
            return None
        h = int(line)
        per = "Tiempo reglamentario" if period == "Tiempo reglamentario" else period
        title = f"Hándicap 1X2 ({h}) - {per}"
        side = SIDE.get(kind)
        if side == "home":
            return title, f"{home} {h}"
        if side == "away":
            return title, f"{away} {-h}"
        if side == "draw":
            return title, f"Hándicap empate - {home} ({h})"
        return None
    if label == "Handicap" and period == "Tiempo reglamentario":
        line = row.get("linea")
        if line is None or abs(abs(line) % 1 - 0.5) > 1e-9:
            return None  # Bwin solo ofrece semilíneas en el 1-2
        side = SIDE.get(kind)
        home_line = line if side == "home" else -line
        title = f"Hándicap 1-2 ({num(home_line)})"
        if side == "home":
            return title, f"{home} ({num(line)})"
        if side == "away":
            return title, f"{away} ({num(line)})"
        return None
    if label == "Most Corners":
        sel = _side_name(row, home, away)
        return (f"Equipo con más córners | {period}", sel) if sel else None
    if label == "Goal in Both Halves":
        return ("¿Habrá gol en ambas partes?", yes_no) if yes_no and period == "Tiempo reglamentario" else None
    if label in {"First Goal (Draw: No Goals)", "First Team To Score"}:
        sel = _side_name(row, home, away, draw="No hay gol")
        return (f"1er equipo en marcar | {period}", sel) if sel else None
    if label in {"Team to go through", "To Qualify"}:
        sel = _side_name(row, home, away, draw="")
        return ("Se clasifica", sel) if sel else None
    if label in {"Total Goals Odd/Even", "Odd/Even"}:
        sel = {"odd": "Impar", "even": "Par"}.get(str(row.get("seleccion_en") or "").lower())
        return (f"Total de goles Par/Impar | {period}", sel) if sel else None
    if label == "Highest Scoring Half":
        en = str(row.get("seleccion_en") or "").lower()
        sel = "1ª parte" if "1st" in en else "2ª parte" if "2nd" in en else "Mismo número de goles" if en else None
        return ("Parte con más goles", sel) if sel else None
    m = re.fullmatch(r"(.+) to Win to Nil", label, re.I)
    if m and yes_no:
        team = _team_of(m.group(1), home, away)
        return (f"{team} gana sin recibir goles | {period}", yes_no) if team else None
    m = re.fullmatch(r"(.+) to Win and Both Teams To Score", label, re.I)
    if m and yes and period == "Tiempo reglamentario":
        team = _team_of(m.group(1), home, away)
        return ("Gana y ambos equipos marcan", f"{team} gana y ambos equipos marcan") if team else None
    m = re.fullmatch(r"(.+) to Win At Least One Half", label, re.I)
    if m and yes:
        team = _team_of(m.group(1), home, away)
        return ("Gana la 1ª parte o la 2ª parte", team) if team else None
    m = re.fullmatch(r"(.+) to Score in Both Halves", label, re.I)
    if m and yes_no:
        team = _team_of(m.group(1), home, away)
        return (f"{team} marca en ambas partes", yes_no) if team else None

    # Props de jugador (Kambi: "Player Occurrence Line"; participante = jugador).
    player = str(row.get("participante") or "").strip()
    if player and period == "Tiempo reglamentario":
        line = row.get("linea")
        if label == "To Score" and yes:
            return "Goleadores | Un solo gol (Cualquier momento)", player
        m = re.fullmatch(r"To score at least (\d+) goals", label, re.I)
        if m and yes:
            return f"Goleadores | Varios goles ({int(m.group(1))} o más)", player
        if label == "1st Goalscorer" and yes:
            return "Goleadores | Un solo gol (1er)", player
        if label.startswith("To give an assist") and yes and line in (None, 1.0):
            return "Jugador - Total de asistencias (1+)", player
        if label.startswith("To score or give an assist") and yes and line in (None, 1.0):
            return "Jugador marca o asiste", player
        # "Recibe una tarjeta" (amarilla o roja, como Bwin). Antes salía nativo con la selección
        # "<jugador> Sí 1" y el nombre no casaba con el historial de API-Football.
        if label == "To Get a Card" and yes and line in (None, 1.0):
            return "Recibe una tarjeta", player
        n = _plus(row)
        if n and label.lower().startswith("player's shots on target"):
            return f"Jugador - Total de tiros a portería ({n}+)", player
        if n and re.match(r"player's (total )?shots( \(|$)", label, re.I):
            return f"Jugador - Total de tiros ({n}+)", player
        # Faltas cometidas del jugador (Kambi "fouls conceded" = cometidas; Bwin regla 60).
        if n and re.match(r"player's fouls conceded( \(|$)", label, re.I):
            return f"Jugador - Total de faltas ({n}+)", player

    # Conteos del partido/equipo (2026-12-09): los DOS lados del Más/Menos, no solo el "N+".
    # Con la apuesta contraria el motor quita el margen del propio mercado; antes el "Menos de" se
    # perdía y el ancla usaba el mayor margen de dos vías del partido (~12 %, córners por mitad).
    if period == "Tiempo reglamentario":
        sel = _ou(row)
        for pattern, title in COUNT_MARKETS:
            m = re.fullmatch(pattern, label, re.I)
            if not m:
                continue
            if m.groupdict().get("team") is None:
                return (title.format(team=""), sel) if sel else None
            team = _team_of(m.group("team"), home, away)
            return (title.format(team=team), sel) if team and sel else None
        # Paradas del portero de un equipo: Bwin "<Equipo>: Paradas del portero" · "N+ paradas".
        m = re.fullmatch(r"Goalkeeper Saves - (.+?)( \(.*\))?", label, re.I)
        n = _plus(row)
        if m and n:
            team = _team_of(m.group(1), home, away)
            return (f"{team}: Paradas del portero", f"{n}+ paradas") if team else None
    return None


def native_row(row: dict) -> tuple[str, str]:
    """Mercado sin equivalente: nombre de YoSports + sufijo y líneas con coma."""
    sel = str(row.get("seleccion") or "")
    sel = re.sub(r"(?<=\d)\.(?=\d)", ",", sel)
    return f"{row.get('mercado')}{NATIVE_SUFFIX}", sel


def to_bwin_dialect(rows: Iterable[dict], home: str, away: str) -> tuple[list[dict], dict]:
    """Filas ``{mercado, seleccion, cuota, ...}`` en dialecto Bwin + resumen de cobertura."""
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    stats = {"translated": 0, "native": 0, "duplicates": 0}
    for row in rows:
        translated = translate_row(row, home, away)
        title, sel = translated if translated else native_row(row)
        key = (title, sel)
        if key in seen:
            stats["duplicates"] += 1
            continue
        seen.add(key)
        stats["translated" if translated else "native"] += 1
        out.append({**row, "mercado_yosports": row.get("mercado"), "seleccion_yosports": row.get("seleccion"),
                    "mercado": title, "seleccion": sel, "traducido": bool(translated)})
    return out, stats
