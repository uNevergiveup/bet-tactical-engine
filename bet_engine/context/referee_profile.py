"""Perfil del árbitro con la caché de API-Football (2026-12-09, post-mortem Betis–Como).

El research dejó a Letexier como [NO_VERIFICADO] y el cierre no tenía ninguna media de faltas ni
tarjetas por árbitro. La caché local de `fixtures` (respuestas de `fixtures?ids=` con estadísticas)
ya trae `fixture.referee` y las faltas y tarjetas de cada equipo: con eso basta, sin red.

El índice se guarda en `outputs/.api_football_history_cache/referee_index.json` y se rehace
cuando cambia el número o la fecha de los ficheros de la caché.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Iterable

INDEX_NAME = "referee_index.json"
SCHEMA = "referee-index-v1"
_SOURCES = ("fixtures", "player_fixtures")


def referee_key(name: Any) -> str | None:
    """"François Letexier, France" / "F. Letexier" → "f letexier" (inicial + apellido)."""
    text = str(name or "").split(",")[0]
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
    tokens = [t.strip(".").lower() for t in text.replace("-", " ").split() if t.strip(".")]
    if not tokens:
        return None
    if len(tokens) == 1:
        return tokens[0]
    return f"{tokens[0][0]} {tokens[-1]}"


def _num(value: Any) -> float | None:
    if value is None:
        return 0.0
    return float(value) if isinstance(value, (int, float)) else None


def _fixture_row(fx: dict[str, Any]) -> dict[str, Any] | None:
    fixture = fx.get("fixture") or {}
    if (fixture.get("status") or {}).get("short") not in ("FT", "AET", "PEN") or not fixture.get("referee"):
        return None
    league = fx.get("league") or {}
    if "friendl" in str(league.get("name") or "").lower():
        return None
    totals = {"fouls": 0.0, "yellow": 0.0, "red": 0.0}
    blocks = fx.get("statistics") or []
    if len(blocks) != 2:
        return None
    for block in blocks:
        stats = {s.get("type"): s.get("value") for s in block.get("statistics") or [] if isinstance(s, dict)}
        if "Fouls" not in stats:
            return None
        for key, label in (("fouls", "Fouls"), ("yellow", "Yellow Cards"), ("red", "Red Cards")):
            value = _num(stats.get(label))
            if value is None:
                return None
            totals[key] += value
    return {"fixture_id": fixture.get("id"), "date": fixture.get("date"), "league": league.get("name"),
            "season": league.get("season"), "referee": fixture.get("referee"),
            "home": ((fx.get("teams") or {}).get("home") or {}).get("name"),
            "away": ((fx.get("teams") or {}).get("away") or {}).get("name"), **totals}


def _signature(cache_root: Path) -> list[Any]:
    sig = []
    for name in _SOURCES:
        folder = cache_root / name
        files = list(folder.glob("*.json")) if folder.is_dir() else []
        sig.append([name, len(files), max((f.stat().st_mtime for f in files), default=0.0)])
    return sig


def build_index(cache_root: Path) -> dict[str, Any]:
    rows: dict[int, dict[str, Any]] = {}
    for name in _SOURCES:
        folder = cache_root / name
        if not folder.is_dir():
            continue
        for path in folder.glob("*.json"):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            fixtures = doc.get("response") if "response" in doc else [doc.get("raw")]
            for fx in fixtures or []:
                if not isinstance(fx, dict):
                    continue
                row = _fixture_row(fx)
                if row and isinstance(row["fixture_id"], int):
                    rows[row["fixture_id"]] = row
    by_ref: dict[str, list[dict[str, Any]]] = {}
    for row in rows.values():
        key = referee_key(row["referee"])
        if key:
            by_ref.setdefault(key, []).append(row)
    return {"schema": SCHEMA, "signature": _signature(cache_root), "referees": by_ref}


def load_index(cache_root: Path) -> dict[str, Any]:
    path = cache_root / INDEX_NAME
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc.get("schema") == SCHEMA and doc.get("signature") == _signature(cache_root):
            return doc
    except (OSError, ValueError):
        pass
    doc = build_index(cache_root)
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
    return doc


def referee_profile(root: Path, referee: Any, *, before_utc: str | None = None, last: int = 30,
                    index: dict[str, Any] | None = None) -> dict[str, Any]:
    """Medias de faltas y tarjetas (amarilla 1, roja 2: como Bwin) por partido del árbitro en sus
    últimos `last` partidos oficiales de la caché, con las de toda la caché como referencia."""
    key = referee_key(referee)
    if not key:
        return {"status": "SIN_ARBITRO", "referee": referee}
    cache_root = Path(root) / "outputs" / ".api_football_history_cache"
    index = index or load_index(cache_root)
    rows = [r for r in (index.get("referees") or {}).get(key, [])
            if not before_utc or str(r.get("date") or "") < before_utc]
    rows.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
    rows = rows[:last]
    everyone = [r for refs in (index.get("referees") or {}).values() for r in refs]

    def means(items: list[dict[str, Any]]) -> dict[str, float] | None:
        if not items:
            return None
        n = len(items)
        return {"fouls": round(sum(r["fouls"] for r in items) / n, 2),
                "yellow": round(sum(r["yellow"] for r in items) / n, 2),
                "red": round(sum(r["red"] for r in items) / n, 3),
                "card_points": round(sum(r["yellow"] + 2 * r["red"] for r in items) / n, 2)}

    mine, base = means(rows), means(everyone)
    if not rows:
        return {"status": "SIN_PARTIDOS_EN_CACHE", "referee": referee, "key": key, "cache_mean": base}
    ratio = ({k: round(mine[k] / base[k], 2) for k in ("fouls", "yellow") if base and base[k]} if mine else {})
    return {"status": "OK", "referee": referee, "key": key, "n": len(rows), "means": mine, "cache_mean": base,
            "vs_cache_mean": ratio,
            "leagues": sorted({str(r.get("league")) for r in rows}),
            "last_matches": [{k: r.get(k) for k in ("date", "league", "home", "away", "fouls", "yellow", "red")}
                             for r in rows[:5]],
            "note": "Medias de la caché local de API-Football (partidos con estadísticas); muestra, no modelo."}


_NAME_TOKEN = r"[A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ'-]+"
_FULL_NAME = rf"{_NAME_TOKEN}(?:\s+{_NAME_TOKEN}){{1,3}}"
_REF_PATTERNS = (
    re.compile(rf"(?i:(?:árbitr[oa]|colegiad[oa])(?:\s+principal)?\s+designad[oa]\s+es(?:\s+el\s+[a-záéíóúüñ]+|\s+la\s+[a-záéíóúüñ]+)?)\s+\*\*({_FULL_NAME})\*\*"),
    re.compile(rf"(?i:señalan\s+a)\s+\*\*({_FULL_NAME})\*\*\s+(?i:como\s+(?:árbitr[oa]|colegiad[oa]))"),
    re.compile(rf"(?i:designación(?:\s+oficial)?\s+de)\s+\*\*({_FULL_NAME})\*\*"),
    re.compile(rf"(?i:\*\*(?:Árbitr[oa]|Colegiad[oa])(?:\s+principal)?\s*:\*\*)\s*\*\*?({_FULL_NAME})\*\*?"),
    re.compile(rf"(?i:(?:árbitr[oa]|colegiad[oa])(?:\s+principal)?\s*:)\s*\*\*({_FULL_NAME})\*\*"),
)
_NO_REF_HINTS = ("no figuraba", "no figura", "sin designar", "no se ha publicado", "no disponible", "pendiente de designación")


def extract_referee_from_research(texts: Iterable[str]) -> str | None:
    """Extrae el árbitro principal nombrado en informes de research cuando API-Football aún trae `referee = null`
    (94 % de los partidos a 24 h en la auditoría del 2026-12-29: Sapir Berman en Beitar–Sakhnin, Tom Reeves en
    Birmingham–Cardiff). Ignora menciones marcadas `NO_VERIFICADO` sin nombre o de VAR."""
    for raw in texts or ():
        if not raw:
            continue
        # Prioriza la sección específica de árbitro si existe.
        sec = re.search(r"(###[^\n]*(?:[Áá]rbitr|colegiad)[^\n]*\n.*?)(?=\n### |\n## |\Z)", raw, re.S)
        scopes = [sec.group(1), raw] if sec else [raw]
        for chunk in scopes:
            first_para = chunk.strip().splitlines()[:6]
            head_low = " ".join(first_para).lower()
            if "**árbitro (no_verificado):**" in head_low and any(h in head_low for h in _NO_REF_HINTS):
                continue
            for pat in _REF_PATTERNS:
                for m in pat.finditer(chunk):
                    cand = m.group(1).strip()
                    before_ctx = chunk[max(0, m.start() - 25):m.start()].lower()
                    after_clause = chunk[m.end():min(len(chunk), m.end() + 25)].split(",")[0].split(";")[0].lower()
                    if "var" in before_ctx or "en el var" in after_clause:
                        continue
                    if len(cand.split()) >= 2 and referee_key(cand):
                        return cand
    return None


def referee_lines(profile: dict[str, Any] | None) -> list[str]:
    if not profile:
        return []
    src_note = " (designación extraída del research; API-Football aún traía referee=null)" if profile.get("source") == "RESEARCH" else ""
    if profile.get("status") != "OK":
        if profile.get("source") == "RESEARCH" and profile.get("referee"):
            return [f"- Árbitro {profile['referee']}{src_note}: sin partidos con estadísticas en la caché local "
                    f"({profile.get('status')}); usa las medias documentadas con fuente fiable en el informe."]
        return [f"- Árbitro {profile.get('referee') or 'sin designar'}: sin partidos con estadísticas en la caché "
                f"({profile.get('status')})."]
    m, r = profile["means"], profile.get("vs_cache_mean") or {}
    lines = [f"- Árbitro {profile['referee']}{src_note}: {profile['n']} partidos en la caché ({', '.join(profile['leagues'][:4])}). "
             f"Por partido: {m['fouls']} faltas (×{r.get('fouls', '—')} la media), {m['yellow']} amarillas "
             f"(×{r.get('yellow', '—')}), {m['red']} rojas. Muestra descriptiva, no modelo."]
    reading = referee_market_reading(profile)
    if reading:
        lines.append(f"  - Lectura para el mercado: {reading}")
    return lines


# Umbrales para traducir el perfil del árbitro a mercados (2026-12-10, Getafe–Escaldes). Son una pauta
# para el analista, no un modelo: ±10 % frente a la media de la caché.
REFEREE_LOW, REFEREE_HIGH = 0.90, 1.10
REFEREE_MIN_MATCHES = 5


def referee_market_reading(profile: dict[str, Any] | None) -> str | None:
    """Traduce faltas y amarillas del árbitro (frente a la media) a qué mercados favorece su perfil."""
    if not profile or profile.get("status") != "OK" or (profile.get("n") or 0) < REFEREE_MIN_MATCHES:
        return None
    r = profile.get("vs_cache_mean") or {}
    fouls, yellow = r.get("fouls"), r.get("yellow")
    if yellow is None:
        return None
    if yellow < REFEREE_LOW and (fouls is None or fouls >= 1.0):
        return ("pita bastante pero amonesta poco: una idea de contacto va mejor a **faltas** (del jugador o del equipo, si "
                "se ofrecen) o a **Menos** en tarjetas que a la tarjeta de un jugador; si eliges tarjeta, explica "
                "por qué el duelo supera al árbitro.")
    if yellow < REFEREE_LOW:
        return ("deja jugar y amonesta poco: desconfía de tarjetas de jugador y de «Más» en tarjetas; el lado "
                "«Menos» en tarjetas encaja con su perfil.")
    if yellow > REFEREE_HIGH:
        return ("amonesta por encima de la media: la tarjeta del jugador en un duelo caliente y «Más» en tarjetas "
                "encajan con su perfil; «Menos» en tarjetas va contra él.")
    return "perfil de tarjetas cercano a la media: el árbitro no inclina por sí solo hacia faltas ni hacia tarjetas."

