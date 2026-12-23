"""¿El informe de research habla del partido elegido? (decisión del usuario, 2026-12-23)

Olympiakos – AEK recibió por error el informe de PAOK – Larisa: Gemini no devuelve los IDs, la consola antepone
la cabecera del partido elegido y la comprobación de identidad (`fixture_id`/`event_id`) pasaba siempre. Aquí se
cuentan las menciones de cada equipo en el texto y se comparan con las de los demás partidos de la corrida.

Es un aviso, no una certeza: los nombres varían entre fuentes y un informe bueno cita a otros rivales. Quien
importa puede confirmar y guardar igualmente. No sustituye a la validación de IDs.
"""
from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

MIN_WORDS = 150       # un texto más corto no da para comparar
MIN_MENTIONS = 3      # por debajo, el equipo no es protagonista del informe
OTHER_MIN = 5         # menciones del equipo menos citado de otro partido para proponerlo
OTHER_RATIO = 2.0     # y cuántas veces más que el equipo menos citado del partido elegido
TOTAL_RATIO = 2.5     # o cuántas veces más sumando los dos equipos (rivales de la misma liga, muy citados)
FUZZY = 0.84          # Olympiakos/Olympiacos, Larisa/Larissa

# Palabras que comparten muchos clubes: solas no identifican a ninguno.
_GENERIC = frozenset(
    "fc cf sc ac cd sd ud fk sk nk hnk kv bk if afc ofc club clube football futbol futebol sport sporting sports "
    "deportivo deportes atletico athletic real city united utd town county rovers wanderers union racing dynamo "
    "dinamo lokomotiv lokomotiva inter san santa sao saint new al el la los las de del da do dos the of and y "
    "women femenino academico universidad universitatea maccabi hapoel red bull ii u19 u20 u21 u23".split())


def _norm(text: str) -> str:
    text = str(text or "").replace("ı", "i").replace("ø", "o").replace("Ø", "O").replace("ł", "l").replace("ß", "ss")
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def _aliases() -> dict[str, set[str]]:
    from bwin_discovery import _CLUB_CITY_TRANSLATIONS, verified_candidate_aliases

    out: dict[str, set[str]] = {}
    for canonical, variants in verified_candidate_aliases():
        group = {_norm(x) for x in (canonical, *variants)}
        for name in group:
            out.setdefault(name, set()).update(group)
    for a, b in _CLUB_CITY_TRANSLATIONS.items():
        out.setdefault(a, set()).add(b)
    return out


def _team_words(name: str, rival: str, aliases: dict[str, set[str]]) -> tuple[set[str], set[str]]:
    """(palabras propias del equipo, frases completas). Las que comparte con su rival no distinguen."""
    norm = _norm(name)
    names = {norm, *aliases.get(norm, ())}
    rival_words = set(_norm(rival).split())
    words = {w for n in names for w in n.split() if len(w) >= 3 and w not in _GENERIC and not w.isdigit()}
    words |= {t for w in list(words) for t in aliases.get(w, ()) if " " not in t}
    return (words - rival_words), names


def _nicknames(name: str, rival: str) -> set[str]:
    """Nombres cortos que solo valen a favor del partido elegido: «Sporting», «Hapoel», siglas (PSG, IDV)."""
    words = _norm(name).split()
    out = {w for w in words if len(w) >= 4} - set(_norm(rival).split())
    if len(words) >= 3:
        out |= {"".join(w[0] for w in words), "".join(w[0] for w in words if w not in {"de", "of", "the"})}
    return {w for w in out if len(w) >= 3}


def _mentions(words: set[str], names: set[str], vocab: Counter, text: str) -> int:
    best = max((len(re.findall(rf"(?<!\w){re.escape(n)}(?!\w)", text)) for n in names if len(n) >= 3), default=0)
    for w in words:
        total = vocab.get(w, 0)
        if len(w) >= 5:
            total += sum(c for v, c in vocab.items() if v != w and len(v) >= 5 and v[0] == w[0]
                         and abs(len(v) - len(w)) <= 2 and SequenceMatcher(None, w, v).ratio() >= FUZZY)
        best = max(best, total)
    return best


def _body(text: str) -> str:
    text = re.sub(r"https?://[^\s)>\]]+", " ", text)
    text = re.sub(r"^[ \t]*[a-z_]+_(?:id|utc|mode|real)\s*:.*$", " ", text, flags=re.M)
    return _norm(text)


def count_mentions(text: str, rows: Iterable[dict[str, Any]]) -> list[tuple[dict[str, Any], tuple[int, int], tuple[int, int]]]:
    """(partido, menciones estrictas, menciones con apodos), cada una como (local, visitante)."""
    body = _body(text)
    vocab = Counter(body.split())
    aliases = _aliases()
    out = []
    for row in rows:
        home, away = str(row.get("home") or ""), str(row.get("away") or "")
        strict, loose = [], []
        for name, rival in ((home, away), (away, home)):
            words, names = _team_words(name, rival, aliases)
            strict.append(_mentions(words, names, vocab, body))
            loose.append(max(strict[-1], _mentions(_nicknames(name, rival), set(), vocab, body)))
        out.append((row, tuple(strict), tuple(loose)))
    return out


def verdict(expected: dict[str, Any], strict: tuple[int, int], loose: tuple[int, int],
            others: Iterable[tuple[dict[str, Any], tuple[int, int], tuple[int, int]]]) -> dict[str, Any] | None:
    """None si el informe parece del partido `expected`; si no, el aviso con el partido que parece ser."""
    rivals = [(row, c) for row, c, _ in others if row.get("fixture_id") != expected.get("fixture_id")]
    best, best_count = max(rivals, key=lambda rc: (min(rc[1]), sum(rc[1])), default=(None, (0, 0)))
    other_wins = best is not None and min(best_count) >= OTHER_MIN and (
        min(best_count) >= OTHER_RATIO * max(min(loose), 1)
        or (min(best_count) >= min(loose) and sum(best_count) >= TOTAL_RATIO * sum(loose)))
    if min(loose) >= MIN_MENTIONS and not other_wins:
        return None

    def label(row: dict[str, Any]) -> str:
        return f"{row.get('home')} – {row.get('away')}"

    def named(row: dict[str, Any], counts: tuple[int, int]) -> dict[str, int]:
        return {str(row.get("home")): counts[0], str(row.get("away")): counts[1]}

    return {
        "esperado": label(expected),
        "parece": label(best) if other_wins else None,
        "parece_fixture_id": best.get("fixture_id") if other_wins else None,
        "menciones_esperado": named(expected, strict),
        "menciones_parece": named(best, best_count) if other_wins else None,
    }


def check_match(text: str, expected: dict[str, Any], others: Iterable[dict[str, Any]] = ()) -> dict[str, Any] | None:
    """Aviso si el informe no parece del partido `expected`; None si encaja o si el texto es demasiado corto."""
    if len(_body(text).split()) < MIN_WORDS:
        return None
    counted = count_mentions(text, [expected, *others])
    return verdict(expected, *counted[0][1:], counted[1:])


def run_fixtures(eval_dir: Path) -> list[dict[str, Any]]:
    """Partidos de la corrida con los que comparar (`fixtures_major.json`); vacío si no está o no se lee."""
    try:
        doc = json.loads((Path(eval_dir) / "fixtures_major.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = doc.get("fixtures") if isinstance(doc, dict) else None
    return [r for r in rows or [] if isinstance(r, dict) and r.get("home") and r.get("away")]
