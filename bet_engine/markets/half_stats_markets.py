"""Córners y tarjetas por mitad (P8 fase 3, 2026-12-06): clasificar, modelar y liquidar.

Datos: `api_fixture_stats_half` (ver `bet_engine/ledger/half_stats.py`), de
`fixtures/statistics?half=true` de API-Football.

Mercados:

| Familia | Encabezado Bwin | Clave |
|---|---|---|
| CORNERS_HALF_MOST | Parte con más córners / <Equipo> - Parte con más córners | hs_c_half_most_{m,h,a}_{h1,h2,eq} |
| CORNERS_RANGE_HALF | Número de córners - 1ª parte (0-6 o más) | hs_c_range_{h1,h2}_{a}_{b|plus} |
| CORNERS_ODD_EVEN_HALF | Número de córners Par/Impar \\| 1ª parte | hs_c_odd_even_{h1,h2}_{odd,even} |
| CORNERS_RANGE | Número de córners (0-13 o más) (90', 2026-12-07) | hs_c_range_ft_{a}_{b|plus} |
| CORNERS_RANGE_TEAM | <Equipo> - Número de córners (0-7 o más) | hs_c_trange_{h,a}_{a}_{b|plus} |
| CORNERS_ODD_EVEN | Número de córners Par/Impar \\| Tiempo reglamentario | hs_c_odd_even_ft_{odd,even} |
| CORNERS_MOST(_H1/_H2) | Equipo con más córners \\| ... | hs_c_most_{ft,h1,h2}_{h,d,a} |
| CARDS_MOST | Más tarjetas | hs_k_most_ft_{h,d,a} |
| CARDS_MOST_H1/_H2 | Más tarjetas \\| 1ª parte (Yo Sports, 2026-12-09) | hs_k_most_{h1,h2}_{h,d,a} |
| CORNERS_HANDICAP_3W | Hándicap de córners 1X2 (h) (Yo Sports, 2026-12-09) | hs_c_eh_{p|m}{n}_{h,d,a} |
| CARDS_HANDICAP_3W | Hándicap de tarjetas 1X2 (h) (Yo Sports, 2026-12-09) | hs_k_eh_{p|m}{n}_{h,d,a} |
| CORNERS_TOTAL_H1/H2, CORNERS_TEAM_H1/H2, CARDS_H1_MATCH | ya existían | h1_over_5_5_corners, h2_home_under_2_5_corners, h1_over_1_5_cards… |

"Parte con más córners": Bwin pone "Mismo número de goles" en la opción de empate; se lee como
mismo número de córners (es el único sentido posible en ese mercado).

Modelo (supuestos declarados). Se parte de la distribución a 90' de córners (o tarjetas) de cada
equipo que ya da el motor y se reparte cada unidad entre 1.ª y 2.ª parte con probabilidad `s` del
equipo (adelgazamiento binomial: con N córners en el partido, los de la 1.ª parte son
Binomial(N, s)). Así 1.ª y 2.ª parte del mismo equipo quedan correladas como en la realidad.
`s` = media de "qué parte de sus córners saca en la 1.ª" (el equipo) y "qué parte de los que
concede le llegan en la 1.ª" (el rival), cada una con su historial por mitad (hasta 10 partidos) y
encogida hacia la media de todos los partidos con datos (K = 30 córners / 15 tarjetas de peso).
Sin historial, la media general (aviso HALF_SHARE_LEAGUE_ONLY). Banda: λ del motor en sus extremos
y s ± 1 desviación típica.

Liquidación: 90' + descuento (solo partidos en FT); por mitad con las estadísticas por mitad si
son coherentes con el partido; tarjetas con el intervalo de P7 (la 2.ª amarilla de una expulsión
puede estar contada o no) y solo si todas las lecturas coinciden.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence

from .goal_derived import NOT_SUPPORTED, PUSH, _code, _norm

SideOf = Callable[[str], "str | None"]

_FAMILY_BY_PREFIX = (
    ("hs_c_half_most_", "CORNERS_HALF_MOST"),
    ("hs_c_range_ft_", "CORNERS_RANGE"),
    ("hs_c_trange_", "CORNERS_RANGE_TEAM"),
    ("hs_c_odd_even_ft_", "CORNERS_ODD_EVEN"),
    ("hs_c_range_", "CORNERS_RANGE_HALF"),
    ("hs_c_odd_even_", "CORNERS_ODD_EVEN_HALF"),
    ("hs_c_most_ft_", "CORNERS_MOST"),
    ("hs_c_most_h1_", "CORNERS_MOST_H1"),
    ("hs_c_most_h2_", "CORNERS_MOST_H2"),
    ("hs_k_most_ft_", "CARDS_MOST"),
    ("hs_k_most_h1_", "CARDS_MOST_H1"),
    ("hs_k_most_h2_", "CARDS_MOST_H2"),
    ("hs_c_eh_", "CORNERS_HANDICAP_3W"),
    ("hs_k_eh_", "CARDS_HANDICAP_3W"),
)
CARD_KEY_FAMILIES = frozenset({"CARDS_MOST", "CARDS_MOST_H1", "CARDS_MOST_H2", "CARDS_HANDICAP_3W",
                               "CARDS_H1_MATCH", "CARDS_H2_MATCH"})
_HALF_OU_RE = re.compile(r"^(h1|h2)_(?:(home|away)_)?(over|under)_(\d+)_(\d+)_(corners|cards)$")
HALF_OU_FAMILIES = frozenset({"CORNERS_TOTAL_H1", "CORNERS_TOTAL_H2", "CORNERS_TEAM_H1", "CORNERS_TEAM_H2",
                              "CARDS_H1_MATCH", "CARDS_H2_MATCH"})
FAMILIES = frozenset(f for _, f in _FAMILY_BY_PREFIX) | HALF_OU_FAMILIES
SHRINK_K = {"corners": 30.0, "cards": 15.0}
HISTORY = 10
MAX_N = 30


def family_of(key: str | None) -> str | None:
    for prefix, family in _FAMILY_BY_PREFIX:
        if key and key.startswith(prefix):
            return family
    m = _HALF_OU_RE.match(key or "")
    if m:
        if m.group(6) == "cards":
            return None if m.group(2) else f"CARDS_{m.group(1).upper()}_MATCH"
        return f"CORNERS_{'TEAM' if m.group(2) else 'TOTAL'}_{m.group(1).upper()}"
    return None


# --------------------------------------------------------------------------------------------
# Clasificación
# --------------------------------------------------------------------------------------------

def _half_of(text: str) -> str | None:
    return "h1" if re.search(r"\b1a parte\b", text) else "h2" if re.search(r"\b2a parte\b", text) else None


def classify(header: Any, selection: Any, side_of: SideOf) -> tuple[str, str] | None:
    h, s = _norm(header), _norm(selection)
    key = None
    m = re.fullmatch(r"(?:(.+?) - )?parte con mas corners", h)
    if m:
        scope = "m" if m.group(1) is None else {"home": "h", "away": "a"}.get(side_of(m.group(1)) or "")
        pick = {"1a parte": "h1", "2a parte": "h2", "mismo numero de goles": "eq",
                "mismo numero de corners": "eq", "empate": "eq"}.get(s)
        key = f"hs_c_half_most_{scope}_{pick}" if scope and pick else None
    m = re.fullmatch(r"numero de corners - ([12])a parte \(0-\d+ o mas\)", h)
    if m:
        r = re.fullmatch(r"(\d+)\s*-\s*(\d+)|(\d+) o mas", s)
        if r:
            rng = f"{int(r.group(1))}_{int(r.group(2))}" if r.group(1) else f"{int(r.group(3))}_plus"
            key = f"hs_c_range_h{m.group(1)}_{rng}"
    m = re.fullmatch(r"numero de corners par/impar \| ([12])a parte", h)
    if m and s in ("par", "impar"):
        key = f"hs_c_odd_even_h{m.group(1)}_{'even' if s == 'par' else 'odd'}"
    # 90' (2026-12-07): total, por equipo y par/impar del partido.
    m = re.fullmatch(r"(?:(.+?) - )?numero de corners \(0-\d+ o mas\)", h)
    r = re.fullmatch(r"(\d+)\s*-\s*(\d+)|(\d+) o mas", s)
    if m and r:
        rng = f"{int(r.group(1))}_{int(r.group(2))}" if r.group(1) else f"{int(r.group(3))}_plus"
        if m.group(1) is None:
            key = f"hs_c_range_ft_{rng}"
        else:
            side = {"home": "h", "away": "a"}.get(side_of(m.group(1)) or "")
            key = f"hs_c_trange_{side}_{rng}" if side else None
    if re.fullmatch(r"numero de corners par/impar(?: \| tiempo reglamentario)?", h) and s in ("par", "impar"):
        key = f"hs_c_odd_even_ft_{'even' if s == 'par' else 'odd'}"
    # Hándicap 1X2 de córners/tarjetas (Yo Sports, 2026-12-09): la línea del título es la del local.
    m = re.fullmatch(r"handicap de (corners|tarjetas) 1x2 \(([+-]?\d+)\)", h)
    if m:
        line = int(m.group(2))
        metric = "c" if m.group(1) == "corners" else "k"
        tag = f"{'m' if line < 0 else 'p'}{abs(line)}"
        r = re.fullmatch(r"(.+?) ([+-]?\d+)", s)
        pick = None
        if s.startswith("handicap empate"):
            pick = "d"
        elif r:
            side = side_of(r.group(1))
            want = line if side == "home" else -line if side == "away" else None
            pick = {"home": "h", "away": "a"}.get(side or "") if want == int(r.group(2)) else None
        key = f"hs_{metric}_eh_{tag}_{pick}" if pick else None
    fam = family_of(key)
    return (fam, key) if fam else None


def most_key(family: str, selection: Any, side_of: SideOf) -> str | None:
    """Clave de "Equipo con más córners" (FT/1.ª/2.ª) y "Más tarjetas" a partir del literal."""
    scope = {"CORNERS_MOST": "c_most_ft", "CORNERS_MOST_H1": "c_most_h1", "CORNERS_MOST_H2": "c_most_h2",
             "CARDS_MOST": "k_most_ft", "CARDS_MOST_H1": "k_most_h1", "CARDS_MOST_H2": "k_most_h2"}.get(family)
    code = _code(_norm(selection), side_of, draw_words=("x", "empate"))
    return f"hs_{scope}_{code}" if scope and code else None


# --------------------------------------------------------------------------------------------
# Liquidación
# --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class HalfFacts:
    """Conteos del partido (90') y por mitad. Tarjetas como intervalo (mín, máx) por equipo."""
    status: str | None
    corners: tuple[int, int] | None = None                                  # partido
    half_corners: dict[int, tuple[int, int]] = field(default_factory=dict)  # {1: (l, v), 2: (l, v)}
    cards: tuple[tuple[int, int], tuple[int, int]] | None = None            # partido ((l_min, l_max), (v_min, v_max))
    half_cards: dict[int, tuple[tuple[int, int], tuple[int, int]]] = field(default_factory=dict)


def card_range(yellow: int, red: int) -> tuple[int, int]:
    high = yellow + 2 * red
    return high - min(red, yellow), high


def _winner(h: int, a: int) -> str:
    return "h" if h > a else "a" if a > h else "d"


def _over_under(total: int, direction: str, line: float) -> bool | str:
    if total == line:
        return PUSH
    return total > line if direction == "over" else total < line


def _all_same(values: Iterable[Any]) -> Any:
    seen = set(values)
    return seen.pop() if len(seen) == 1 else NOT_SUPPORTED


def outcome(key: str, facts: HalfFacts | None) -> bool | str:  # noqa: C901 - tabla de contratos
    fam = family_of(key)
    if fam is None or facts is None or facts.status != "FT":
        return NOT_SUPPORTED
    hc = facts.half_corners
    m = _HALF_OU_RE.match(key)
    if m:
        half, side, direction, whole, frac, metric = m.groups()
        line = int(whole) + (0.5 if frac == "5" else 0.0)
        n = 1 if half == "h1" else 2
        if metric == "corners":
            if n not in hc:
                return NOT_SUPPORTED
            h, a = hc[n]
            return _over_under(h if side == "home" else a if side == "away" else h + a, direction, line)
        rng = facts.half_cards.get(n)
        if rng is None or side:
            return NOT_SUPPORTED
        (hl, hh), (al, ah) = rng
        return _all_same(_over_under(x + y, direction, line) for x in range(hl, hh + 1) for y in range(al, ah + 1))
    p = key.split("_")
    if fam == "CORNERS_HALF_MOST":
        if 1 not in hc or 2 not in hc:
            return NOT_SUPPORTED
        scope, pick = p[4], p[5]
        first = hc[1][0] if scope == "h" else hc[1][1] if scope == "a" else sum(hc[1])
        second = hc[2][0] if scope == "h" else hc[2][1] if scope == "a" else sum(hc[2])
        got = "h1" if first > second else "h2" if second > first else "eq"
        return got == pick
    if fam in ("CORNERS_RANGE", "CORNERS_RANGE_TEAM", "CORNERS_ODD_EVEN"):
        if facts.corners is None:
            return NOT_SUPPORTED
        h, a = facts.corners
        if fam == "CORNERS_ODD_EVEN":
            return ((h + a) % 2 == 1) == (p[5] == "odd")
        total = h + a if fam == "CORNERS_RANGE" else (h if p[3] == "h" else a)
        lo = int(p[4])
        return total >= lo if p[5] == "plus" else lo <= total <= int(p[5])
    if fam == "CORNERS_RANGE_HALF":
        n = 1 if p[3] == "h1" else 2
        if n not in hc:
            return NOT_SUPPORTED
        total = sum(hc[n])
        lo = int(p[4])
        return total >= lo if p[5] == "plus" else lo <= total <= int(p[5])
    if fam == "CORNERS_ODD_EVEN_HALF":
        n = 1 if p[4] == "h1" else 2
        if n not in hc:
            return NOT_SUPPORTED
        return (sum(hc[n]) % 2 == 1) == (p[5] == "odd")
    if fam in ("CORNERS_MOST", "CORNERS_MOST_H1", "CORNERS_MOST_H2"):
        pair = facts.corners if fam == "CORNERS_MOST" else hc.get(1 if fam.endswith("H1") else 2)
        if pair is None:
            return NOT_SUPPORTED
        return _winner(*pair) == p[-1]
    if fam in ("CARDS_MOST", "CARDS_MOST_H1", "CARDS_MOST_H2"):
        rng = facts.cards if fam == "CARDS_MOST" else facts.half_cards.get(1 if fam.endswith("H1") else 2)
        if rng is None:
            return NOT_SUPPORTED
        (hl, hh), (al, ah) = rng
        return _all_same(_winner(x, y) == p[-1] for x in range(hl, hh + 1) for y in range(al, ah + 1))
    if fam == "CORNERS_HANDICAP_3W":
        if facts.corners is None:
            return NOT_SUPPORTED
        h, a = facts.corners
        return _winner(h + handicap_of(key), a) == p[-1]
    if fam == "CARDS_HANDICAP_3W":
        if facts.cards is None:
            return NOT_SUPPORTED
        (hl, hh), (al, ah) = facts.cards
        off = handicap_of(key)
        return _all_same(_winner(x + off, y) == p[-1] for x in range(hl, hh + 1) for y in range(al, ah + 1))
    return NOT_SUPPORTED


def handicap_of(key: str) -> int:
    """Hándicap del local de una clave hs_{c,k}_eh_{p|m}{n}_{h,d,a}."""
    tag = key.split("_")[3]
    return int(tag[1:]) * (-1 if tag[0] == "m" else 1)


# --------------------------------------------------------------------------------------------
# Modelo
# --------------------------------------------------------------------------------------------

def team_share(own: Sequence[tuple[float, float]], conceded: Sequence[tuple[float, float]], *,
               league_share: float, k: float) -> tuple[float, float, float]:
    """(s, desviación típica, peso en unidades) del reparto 1.ª parte de un equipo.

    `own`: [(1.ª, partido)] de lo que saca el equipo; `conceded`: lo que concede su rival en sus
    partidos. Cada lado se encoge hacia `league_share` con `k` unidades."""
    def shrunk(rows: Sequence[tuple[float, float]]) -> tuple[float, float]:
        h1 = sum(r[0] for r in rows)
        ft = sum(r[1] for r in rows)
        return (h1 + k * league_share) / (ft + k), ft

    s_own, n_own = shrunk(own)
    s_conc, n_conc = shrunk(conceded)
    s = (s_own + s_conc) / 2
    weight = n_own + n_conc + 2 * k
    return s, math.sqrt(max(1e-9, s * (1 - s) / weight)), n_own + n_conc


def _thin(pmf: Sequence[float], s: float) -> list[list[float]]:
    """P[1.ª = i, 2.ª = j] con N ~ pmf y 1.ª | N ~ Binomial(N, s)."""
    n_max = min(MAX_N, len(pmf) - 1)
    joint = [[0.0] * (n_max + 1) for _ in range(n_max + 1)]
    for n in range(n_max + 1):
        pn = pmf[n]
        if pn <= 0:
            continue
        for i in range(n + 1):
            joint[i][n - i] += pn * math.comb(n, i) * s ** i * (1 - s) ** (n - i)
    return joint


def _marginal(joint: list[list[float]], half: int) -> list[float]:
    size = len(joint)
    if half == 1:
        return [sum(joint[i]) for i in range(size)]
    return [sum(joint[i][j] for i in range(size)) for j in range(size)]


def _conv(a: Sequence[float], b: Sequence[float]) -> list[float]:
    out = [0.0] * (len(a) + len(b) - 1)
    for i, x in enumerate(a):
        if x:
            for j, y in enumerate(b):
                out[i + j] += x * y
    return out


def _diff(joint: list[list[float]]) -> dict[int, float]:
    out: dict[int, float] = {}
    for i, row in enumerate(joint):
        for j, v in enumerate(row):
            if v:
                out[i - j] = out.get(i - j, 0.0) + v
    return out


def _conv_diff(a: dict[int, float], b: dict[int, float]) -> dict[int, float]:
    out: dict[int, float] = {}
    for d1, x in a.items():
        for d2, y in b.items():
            out[d1 + d2] = out.get(d1 + d2, 0.0) + x * y
    return out


def _compare(pa: Sequence[float], pb: Sequence[float]) -> dict[str, float]:
    win = sum(x * y for i, x in enumerate(pa) for j, y in enumerate(pb) if i > j)
    draw = sum(x * pb[i] for i, x in enumerate(pa) if i < len(pb))
    return {"h": win, "d": draw, "a": max(0.0, 1.0 - win - draw)}


@dataclass(frozen=True)
class HalfInputs:
    """Distribución a 90' de cada equipo y su reparto a la 1.ª parte, por métrica."""
    pmf_home: tuple[float, ...]
    pmf_away: tuple[float, ...]
    share_home: float
    share_away: float


def probability(key: str, corners: HalfInputs | None, cards: HalfInputs | None) -> tuple[float, float] | None:
    """(P gana, P devolución) de la clave, o None si falta lo necesario."""
    fam = family_of(key)
    m = _HALF_OU_RE.match(key or "")
    metric = "cards" if (m and m.group(6) == "cards") or fam in CARD_KEY_FAMILIES else "corners"
    inp = cards if metric == "cards" else corners
    if fam is None or inp is None:
        return None
    if fam in ("CORNERS_MOST", "CARDS_MOST"):
        r = _compare(inp.pmf_home, inp.pmf_away)
        return r[key.split("_")[-1]], 0.0
    if fam in ("CORNERS_HANDICAP_3W", "CARDS_HANDICAP_3W"):
        off = handicap_of(key)
        d: dict[int, float] = {}
        for i, x in enumerate(inp.pmf_home):
            for j, y in enumerate(inp.pmf_away):
                if x and y:
                    d[i + off - j] = d.get(i + off - j, 0.0) + x * y
        r = {"h": sum(v for k, v in d.items() if k > 0), "d": d.get(0, 0.0)}
        r["a"] = max(0.0, 1.0 - r["h"] - r["d"])
        return r[key.split("_")[-1]], 0.0
    if fam in ("CORNERS_RANGE", "CORNERS_RANGE_TEAM", "CORNERS_ODD_EVEN"):
        p = key.split("_")
        dist = (_conv(inp.pmf_home, inp.pmf_away) if fam != "CORNERS_RANGE_TEAM"
                else list(inp.pmf_home if p[3] == "h" else inp.pmf_away))
        if fam == "CORNERS_ODD_EVEN":
            return sum(v for t, v in enumerate(dist) if (t % 2 == 1) == (p[5] == "odd")), 0.0
        lo = int(p[4])
        return sum(v for t, v in enumerate(dist) if (t >= lo if p[5] == "plus" else lo <= t <= int(p[5]))), 0.0
    jh, ja = _thin(inp.pmf_home, inp.share_home), _thin(inp.pmf_away, inp.share_away)
    if m:
        half, side, direction, whole, frac, _ = m.groups()
        n = 1 if half == "h1" else 2
        line = int(whole) + (0.5 if frac == "5" else 0.0)
        mh, ma = _marginal(jh, n), _marginal(ja, n)
        dist = mh if side == "home" else ma if side == "away" else _conv(mh, ma)
        win = sum(p for k, p in enumerate(dist) if _over_under(k, direction, line) is True)
        push = sum(p for k, p in enumerate(dist) if k == line)
        return win, push
    p = key.split("_")
    if fam == "CORNERS_HALF_MOST":
        scope, pick = p[4], p[5]
        d = _diff(jh) if scope == "h" else _diff(ja) if scope == "a" else _conv_diff(_diff(jh), _diff(ja))
        pos = sum(v for k, v in d.items() if k > 0)
        zero = d.get(0, 0.0)
        return {"h1": pos, "eq": zero, "h2": max(0.0, 1.0 - pos - zero)}[pick], 0.0
    if fam in ("CORNERS_RANGE_HALF", "CORNERS_ODD_EVEN_HALF"):
        n = 1 if key.split("_")[3 if fam == "CORNERS_RANGE_HALF" else 4] == "h1" else 2
        total = _conv(_marginal(jh, n), _marginal(ja, n))
        if fam == "CORNERS_RANGE_HALF":
            lo = int(p[4])
            hit = (lambda t: t >= lo) if p[5] == "plus" else (lambda t: lo <= t <= int(p[5]))
        else:
            hit = (lambda t: t % 2 == 1) if p[5] == "odd" else (lambda t: t % 2 == 0)
        return sum(v for t, v in enumerate(total) if hit(t)), 0.0
    if fam in ("CORNERS_MOST_H1", "CORNERS_MOST_H2", "CARDS_MOST_H1", "CARDS_MOST_H2"):
        n = 1 if fam.endswith("H1") else 2
        r = _compare(_marginal(jh, n), _marginal(ja, n))
        return r[p[-1]], 0.0
    return None


# --------------------------------------------------------------------------------------------
# Grupos completos para quitar el margen con el propio mercado
# --------------------------------------------------------------------------------------------

def group_id(key: str) -> str | None:
    fam = family_of(key)
    if fam is None or _HALF_OU_RE.match(key):
        return None  # las líneas más/menos ya las agrupa el margen de dos vías existente
    p = key.split("_")
    if fam == "CORNERS_HALF_MOST":
        return f"{fam}:{p[4]}"
    if fam in ("CORNERS_RANGE_HALF", "CORNERS_RANGE_TEAM"):
        return f"{fam}:{p[3]}"
    if fam == "CORNERS_ODD_EVEN_HALF":
        return f"{fam}:{p[4]}"
    if fam in ("CORNERS_HANDICAP_3W", "CARDS_HANDICAP_3W"):
        return f"{fam}:{p[3]}"
    return fam


def is_complete_group(keys: Sequence[str]) -> bool:
    gids = {group_id(k) for k in keys}
    if len(gids) != 1 or None in gids or len(set(keys)) != len(keys):
        return False
    fam = family_of(keys[0])
    if fam in ("CORNERS_RANGE_HALF", "CORNERS_RANGE", "CORNERS_RANGE_TEAM"):
        # Tramos contiguos desde 0 hasta "N o más", sin huecos ni solapes.
        spans = sorted((int(k.split("_")[4]), k.split("_")[5]) for k in keys)
        nxt = 0
        for lo, hi in spans:
            if lo != nxt:
                return False
            if hi == "plus":
                return (lo, hi) == spans[-1]
            nxt = int(hi) + 1
        return False
    size = {"CORNERS_HALF_MOST": 3, "CORNERS_ODD_EVEN_HALF": 2, "CORNERS_ODD_EVEN": 2}.get(fam, 3)
    return len(keys) == size


def partition_groups(keys) -> list[tuple[str, ...]]:
    groups: dict[str, list[str]] = {}
    for key in keys:
        gid = group_id(key) if str(key).startswith("hs_") else None
        if gid:
            groups.setdefault(gid, []).append(key)
    return [tuple(sorted(g)) for g in groups.values() if is_complete_group(g)]
