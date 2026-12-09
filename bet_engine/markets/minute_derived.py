"""Mercados de Bwin por minutos y desarrollo del partido (P8 fase 2, 2026-12-06).

Una sola tabla de contratos sirve para clasificar, modelar y liquidar, como en `goal_derived`:

- `classify(header, selection, side_of)` → (familia, clave `md_*`) o None (falla cerrado).
- `outcome(key, goals, hg, ag)` → True / False / NOT_SUPPORTED con la línea de goles con minuto.
- `MinuteModel(...)` → probabilidades con un proceso de Poisson por tramos de 15'.

Familias y literales Bwin (normalizados):

| Familia | Encabezado | Selecciones |
|---|---|---|
| GOALS_WINDOW | Total de goles entre el 00:00 y el 15:00 / 15:01 y 30:00 / 30:01 y el descanso (y 00:00–05:00, Yo Sports) | Más/Menos de N,5 |
| GOALS_WINDOW_TEAM | <Equipo> - Total de goles entre el ... | Más/Menos de N,5 |
| WINDOW_MOST_GOALS | Equipo que marca más goles entre el min. ... / Más goles - Entre el ... | equipo / X / Mismo número de goles |
| RESULT_AT_MINUTE | Resultado al min. 15:00 / 30:00 / 60:00 / 75:00 | equipo / X |
| MATCH_FLOW | Desarrollo del partido | No hay gol / Va ganando y gana, empata o pierde el partido |
| COMEBACK_WIN | Empieza perdiendo y gana | equipo / Ninguno |
| ANY_COMEBACK | Cualquier equipo gana tras haber ido perdiendo | Sí / No |

Reglas de tiempo (reloj de partido, mm:ss). "Entre el 00:00 y el 15:00" incluye el 15:00; el tramo
siguiente empieza en 15:01. "El descanso" incluye el descuento de la 1.ª parte. API-Football da el
minuto mostrado (`elapsed` 16 = reloj 15:00–15:59), no el segundo: un gol en el minuto que contiene
una frontera puede caer a cualquier lado. Se liquida solo si todas las lecturas posibles (cada gol
al principio o al final de su minuto, y por tanto cualquier orden entre goles del mismo minuto)
dan el mismo resultado; si no, NOT_SUPPORTED. Solo partidos en FT (sin prórroga) y con tantos goles
en la línea como en el marcador.

"Empieza perdiendo y gana" admite dos lecturas: recibir el primer gol y ganar, o ir por detrás en
algún momento y ganar. Solo se liquida si las dos coinciden; el modelo usa la primera (la literal).

Modelo (supuestos declarados): λ de cada equipo en 1.ª y 2.ª parte (las del motor; 2.ª = FT − 1.ª),
repartida en tramos de 15' con el reparto medio de 3.459 partidos de la caché de API-Football
(`SHARES_H1`/`SHARES_H2`, descuento incluido en el último tramo de cada parte). Goles de cada equipo
independientes. Lo que depende del orden de los goles se calcula de forma exacta: en cada tramo el número
de goles es Poisson y cada gol es del local con probabilidad λl / (λl + λv). El reparto por equipo (quién aprieta al final)
queda fuera hasta medir si mejora al medio; es ruidoso con 10 partidos por equipo.
"""

from __future__ import annotations

import itertools
import re
from functools import lru_cache
from math import exp, factorial
from typing import Any, Callable, Iterable, Sequence

from .goal_derived import NOT_SUPPORTED, _code, _line, _norm

SideOf = Callable[[str], "str | None"]

# Reparto de goles por tramo dentro de cada parte (caché API-Football, 3.459 partidos FT, 10.151
# goles, calculado el 2026-12-06). Tramos: 0-15, 15-30, 30-descanso | 45-60, 60-75, 75-final.
SHARES_H1 = (0.2866, 0.3193, 0.3941)
SHARES_H2 = (0.2889, 0.2816, 0.4296)
BIN_EDGES = ((0, 15), (15, 30), (30, 45), (45, 60), (60, 75), (75, 90))
MAX_GOALS = 10
MAX_TIMELINE_GOALS = 12

_FAMILY_BY_PREFIX = (
    ("md_win_total_", "GOALS_WINDOW"),
    ("md_win_team_", "GOALS_WINDOW_TEAM"),
    ("md_win_most_", "WINDOW_MOST_GOALS"),
    ("md_res_at_", "RESULT_AT_MINUTE"),
    ("md_flow_", "MATCH_FLOW"),
    ("md_comeback_", "COMEBACK_WIN"),
    ("md_any_comeback_", "ANY_COMEBACK"),
)
FAMILIES = frozenset(f for _, f in _FAMILY_BY_PREFIX)
PARTITION_FAMILIES = FAMILIES  # todas: cada encabezado es excluyente y exhaustivo


def family_of(key: str | None) -> str | None:
    for prefix, family in _FAMILY_BY_PREFIX:
        if key and key.startswith(prefix):
            return family
    return None


# --------------------------------------------------------------------------------------------
# Clasificación
# --------------------------------------------------------------------------------------------

_WINDOW_RE = r"(\d\d):(\d\d) y el (?:(\d\d):00|descanso)"


def _window(m_start: str, s_start: str, m_end: str | None) -> str | None:
    start, sec = int(m_start), int(s_start)
    if not ((start == 0 and sec == 0) or sec == 1):
        return None
    if m_end is None:
        return f"{start}_ht" if start < 45 else None
    end = int(m_end)
    # 2026-12-09: también 00:00–05:00 (Yo Sports); dentro del tramo de 15' el ritmo se reparte uniforme.
    if start == 0 and end == 5:
        return "0_5"
    return f"{start}_{end}" if end > start and end % 15 == 0 and start % 15 == 0 else None


def _ou(sel: str) -> str | None:
    m = re.fullmatch(r"(mas|menos) de (.+)", sel)
    line = _line(m.group(2)) if m else None
    return f"{'over' if m.group(1) == 'mas' else 'under'}_{line}" if line else None


def classify(header: Any, selection: Any, side_of: SideOf) -> tuple[str, str] | None:
    key = _classify_key(_norm(header), _norm(selection), side_of)
    family = family_of(key)
    return (family, key) if family else None


_FLOW = {"no hay gol": "md_flow_none", "va ganando y gana el partido": "md_flow_win",
         "va ganando y empata el partido": "md_flow_draw", "va ganando y pierde el partido": "md_flow_lose"}


def _classify_key(h: str, s: str, side_of: SideOf) -> str | None:  # noqa: C901 - tabla de contratos
    m = re.fullmatch(rf"(?:(.+?) - )?total de goles entre el {_WINDOW_RE}", h)
    if m:
        w, ou = _window(m.group(2), m.group(3), m.group(4)), _ou(s)
        if not (w and ou):
            return None
        if m.group(1) is None:
            return f"md_win_total_{w}_{ou}"
        side = side_of(m.group(1))
        return f"md_win_team_{side[0]}_{w}_{ou}" if side in ("home", "away") else None
    m = re.fullmatch(rf"(?:equipo que marca mas goles entre el min\.|mas goles - entre el) {_WINDOW_RE}", h)
    if m:
        w = _window(m.group(1), m.group(2), m.group(3))
        code = "d" if s == "mismo numero de goles" else _code(s, side_of)
        return f"md_win_most_{w}_{code}" if w and code else None
    m = re.fullmatch(r"resultado al min\. (\d\d):00", h)
    if m:
        t, code = int(m.group(1)), _code(s, side_of)
        return f"md_res_at_{t}_{code}" if 0 < t < 90 and t % 15 == 0 and code else None
    if h == "desarrollo del partido":
        return _FLOW.get(s)
    if h == "empieza perdiendo y gana":
        if s == "ninguno":
            return "md_comeback_none"
        code = _code(s, side_of, draw_words=())
        return f"md_comeback_{code}" if code in ("h", "a") else None
    if h == "cualquier equipo gana tras haber ido perdiendo":
        yn = {"si": "yes", "no": "no"}.get(s)
        return f"md_any_comeback_{yn}" if yn else None
    return None


# --------------------------------------------------------------------------------------------
# Liquidación con la línea de goles
# --------------------------------------------------------------------------------------------

H2_OFFSET = 100_000  # la 2.ª parte va siempre después de todo lo de la 1.ª (descuento incluido)


def _span(elapsed: int, extra: int | None) -> tuple[int, int] | None:
    """(primer, último) segundo posible del gol en una escala ordenada de partido."""
    x = int(extra or 0)
    if elapsed <= 45 and x == 0:
        return (elapsed - 1) * 60, elapsed * 60 - 1
    if elapsed == 45:
        return 45 * 60 + (x - 1) * 60, 45 * 60 + x * 60 - 1
    if 46 <= elapsed <= 90 and x == 0:
        return H2_OFFSET + (elapsed - 1) * 60, H2_OFFSET + elapsed * 60 - 1
    if elapsed == 90:
        return H2_OFFSET + 90 * 60 + (x - 1) * 60, H2_OFFSET + 90 * 60 + x * 60 - 1
    return None  # prórroga o dato raro


def _boundary(t: int | str) -> int:
    """Último segundo incluido en "hasta el t:00" (o hasta el descanso)."""
    if t == "ht":
        return H2_OFFSET - 1
    t = int(t)
    return t * 60 if t < 45 else H2_OFFSET + t * 60


def _in_window(sec: int, w: str) -> bool:
    start, end = w.split("_")
    after_start = int(start) == 0 or sec > _boundary(int(start))
    return after_start and sec <= _boundary(end if end == "ht" else int(end))


def _seq_result(seq: Sequence[str]) -> tuple[int, int]:
    return sum(1 for s in seq if s == "h"), sum(1 for s in seq if s == "a")


def _trailed(seq: Sequence[str]) -> set[str]:
    h = a = 0
    out = set()
    for s in seq:
        h, a = h + (s == "h"), a + (s == "a")
        if h < a:
            out.add("h")
        if a < h:
            out.add("a")
    return out


def _winner(h: int, a: int) -> str:
    return "h" if h > a else "a" if a > h else "d"


def _rule(key: str, timeline: list[tuple[str, int]]) -> bool | str:  # noqa: C901
    """Regla sobre una línea concreta [(lado 'h'/'a', segundo)], ya ordenada."""
    seq = [s for s, _ in timeline]
    fh, fa = _seq_result(seq)
    fam = family_of(key)
    p = key.split("_")
    if fam in ("GOALS_WINDOW", "GOALS_WINDOW_TEAM"):
        if fam == "GOALS_WINDOW":
            w, direction, line = f"{p[3]}_{p[4]}", p[5], int(p[6]) + 0.5
            n = sum(1 for _, t in timeline if _in_window(t, w))
        else:
            side, w, direction, line = p[3], f"{p[4]}_{p[5]}", p[6], int(p[7]) + 0.5
            n = sum(1 for s, t in timeline if s == side and _in_window(t, w))
        return n > line if direction == "over" else n < line
    if fam == "WINDOW_MOST_GOALS":
        w = f"{p[3]}_{p[4]}"
        h = sum(1 for s, t in timeline if s == "h" and _in_window(t, w))
        a = sum(1 for s, t in timeline if s == "a" and _in_window(t, w))
        return _winner(h, a) == p[5]
    if fam == "RESULT_AT_MINUTE":
        cut = _boundary(int(p[3]))
        h = sum(1 for s, t in timeline if s == "h" and t <= cut)
        a = sum(1 for s, t in timeline if s == "a" and t <= cut)
        return _winner(h, a) == p[4]
    if fam == "MATCH_FLOW":
        if not seq:
            return p[2] == "none"
        first, res = seq[0], _winner(fh, fa)
        flow = "draw" if res == "d" else "win" if res == first else "lose"
        return p[2] == flow
    if fam in ("COMEBACK_WIN",):
        res = _winner(fh, fa)
        literal = res in ("h", "a") and bool(seq) and seq[0] != res          # recibió el primero y ganó
        anytime = res in ("h", "a") and res in _trailed(seq)                 # fue por detrás y ganó
        if literal != anytime:
            return NOT_SUPPORTED
        hit_team = res if literal else None
        return (hit_team is None) if p[2] == "none" else (hit_team == p[2])
    if fam == "ANY_COMEBACK":
        res = _winner(fh, fa)
        yes = res in ("h", "a") and res in _trailed(seq)
        return yes == (p[3] == "yes")
    return NOT_SUPPORTED


def outcome(key: str, goals: Iterable[Sequence[Any]] | None, hg: int, ag: int,
            status: str | None = "FT") -> bool | str:
    """Liquida con la línea de goles [(lado 'home'/'away', elapsed, extra)].

    NOT_SUPPORTED si falta la línea, el partido no terminó en FT, los goles no cuadran con el
    marcador o alguna lectura posible del minuto cambia el resultado."""
    if family_of(key) is None or goals is None or status != "FT":
        return NOT_SUPPORTED
    spans = []
    for side, elapsed, extra, *_ in goals:
        sp = _span(int(elapsed), extra)
        code = {"home": "h", "away": "a"}.get(side)
        if sp is None or code is None:
            return NOT_SUPPORTED
        spans.append((code, sp))
    if _seq_result([c for c, _ in spans]) != (hg, ag) or len(spans) > MAX_TIMELINE_GOALS:
        return NOT_SUPPORTED
    results = set()
    for choice in itertools.product((0, 1), repeat=len(spans)):
        timeline = sorted(((c, sp[pick]) for (c, sp), pick in zip(spans, choice)), key=lambda x: x[1])
        results.add(_rule(key, timeline))
        if len(results) > 1:
            return NOT_SUPPORTED
    return results.pop()


# --------------------------------------------------------------------------------------------
# Modelo: Poisson por tramos de 15'
# --------------------------------------------------------------------------------------------

def bin_rates(lh1: float, la1: float, lh2: float, la2: float) -> list[tuple[float, float]]:
    """λ (local, visitante) de cada tramo de 15'."""
    return ([(lh1 * s, la1 * s) for s in SHARES_H1] + [(lh2 * s, la2 * s) for s in SHARES_H2])


def _window_rates(rates: list[tuple[float, float]], start: int, end: int | str) -> tuple[float, float]:
    end_min = 45 if end == "ht" else int(end)
    lh = la = 0.0
    for (lo, hi), (rh, ra) in zip(BIN_EDGES, rates):
        overlap = max(0, min(hi, end_min) - max(lo, start))
        if overlap:
            lh += rh * overlap / 15
            la += ra * overlap / 15
    return lh, la


def _pois(lam: float, n: int = MAX_GOALS) -> list[float]:
    return [exp(-lam) * lam ** k / factorial(k) for k in range(n + 1)]


def _grid_prob(lh: float, la: float, pred) -> float:
    ph, pa = _pois(lh), _pois(la)
    return sum(ph[i] * pa[j] for i in range(MAX_GOALS + 1) for j in range(MAX_GOALS + 1) if pred(i, j))


@lru_cache(maxsize=64)
def _path_distribution(rates: tuple[tuple[float, float], ...]) -> dict[tuple[int, int, int, int, int], float]:
    """{(goles local, goles visitante, primero 0/1/2, local fue por detrás, visitante fue por detrás): p}.

    Exacto para Poisson por tramos: en cada tramo el número de goles es Poisson(λl + λv) y cada gol
    es del local con probabilidad λl / (λl + λv), independiente del resto."""
    dist: dict[tuple[int, int, int, int, int], float] = {(0, 0, 0, 0, 0): 1.0}
    for rh, ra in rates:
        total = rh + ra
        if total <= 0:
            continue
        q = rh / total
        pois = _pois(total)
        cur = dict(dist)
        acc = {k: v * pois[0] for k, v in cur.items()}
        for n in range(1, MAX_GOALS + 1):
            nxt: dict[tuple[int, int, int, int, int], float] = {}
            for (h, a, first, th, ta), v in cur.items():
                for side, w in (("h", q), ("a", 1.0 - q)):
                    nh, na = h + (side == "h"), a + (side == "a")
                    if nh > MAX_GOALS or na > MAX_GOALS or w == 0.0:
                        continue
                    nf = first or (1 if side == "h" else 2)
                    k = (nh, na, nf, th or int(nh < na), ta or int(na < nh))
                    nxt[k] = nxt.get(k, 0.0) + v * w
            cur = nxt
            for k, v in cur.items():
                acc[k] = acc.get(k, 0.0) + v * pois[n]
        dist = acc
    return dist


def probability(key: str, rates: list[tuple[float, float]]) -> float | None:
    """P de que gane la clave con los λ por tramo (`bin_rates`)."""
    fam = family_of(key)
    p = key.split("_")
    if fam == "GOALS_WINDOW":
        lh, la = _window_rates(rates, int(p[3]), p[4])
        line = int(p[6]) + 0.5
        over = _grid_prob(lh, la, lambda i, j: i + j > line)
        return over if p[5] == "over" else 1.0 - over
    if fam == "GOALS_WINDOW_TEAM":
        lh, la = _window_rates(rates, int(p[4]), p[5])
        lam = lh if p[3] == "h" else la
        line = int(p[7]) + 0.5
        over = sum(_pois(lam)[k] for k in range(MAX_GOALS + 1) if k > line)
        return over if p[6] == "over" else 1.0 - over
    if fam == "WINDOW_MOST_GOALS":
        lh, la = _window_rates(rates, int(p[3]), p[4])
        return _grid_prob(lh, la, lambda i, j: _winner(i, j) == p[5])
    if fam == "RESULT_AT_MINUTE":
        lh, la = _window_rates(rates, 0, int(p[3]))
        return _grid_prob(lh, la, lambda i, j: _winner(i, j) == p[4])
    dist = _path_distribution(tuple((round(h, 6), round(a, 6)) for h, a in rates))

    def mass(pred) -> float:
        return sum(v for k, v in dist.items() if pred(*k))

    if fam == "MATCH_FLOW":
        if p[2] == "none":
            return mass(lambda h, a, f, th, ta: f == 0)
        want = p[2]

        def flow(h: int, a: int, f: int) -> str:
            r = _winner(h, a)
            return "draw" if r == "d" else "win" if r == ("h" if f == 1 else "a") else "lose"

        return mass(lambda h, a, f, th, ta: f != 0 and flow(h, a, f) == want)
    if fam == "COMEBACK_WIN":
        home_cb = mass(lambda h, a, f, th, ta: f == 2 and h > a)  # recibe el primero y gana
        away_cb = mass(lambda h, a, f, th, ta: f == 1 and a > h)
        return {"h": home_cb, "a": away_cb, "none": 1.0 - home_cb - away_cb}.get(p[2])
    if fam == "ANY_COMEBACK":
        yes = mass(lambda h, a, f, th, ta: (th and h > a) or (ta and a > h))
        return yes if p[3] == "yes" else 1.0 - yes
    return None


# --------------------------------------------------------------------------------------------
# Grupos completos para quitar el margen con el propio mercado
# --------------------------------------------------------------------------------------------

def group_id(key: str) -> str | None:
    fam = family_of(key)
    if fam is None:
        return None
    p = key.split("_")
    if fam == "GOALS_WINDOW":
        return f"{fam}:{p[3]}_{p[4]}:{p[6]}"
    if fam == "GOALS_WINDOW_TEAM":
        return f"{fam}:{p[3]}:{p[4]}_{p[5]}:{p[7]}"
    if fam == "WINDOW_MOST_GOALS":
        return f"{fam}:{p[3]}_{p[4]}"
    if fam == "RESULT_AT_MINUTE":
        return f"{fam}:{p[3]}"
    return fam


_GROUP_SIZE = {"GOALS_WINDOW": 2, "GOALS_WINDOW_TEAM": 2, "WINDOW_MOST_GOALS": 3, "RESULT_AT_MINUTE": 3,
               "MATCH_FLOW": 4, "COMEBACK_WIN": 3, "ANY_COMEBACK": 2}


def is_complete_group(keys: Sequence[str]) -> bool:
    """Todas las opciones excluyentes de un mismo grupo (una y solo una gana siempre)."""
    gids = {group_id(k) for k in keys}
    if len(gids) != 1 or None in gids or len(set(keys)) != len(keys):
        return False
    return len(keys) == _GROUP_SIZE[family_of(keys[0])]


def partition_groups(keys) -> list[tuple[str, ...]]:
    groups: dict[str, list[str]] = {}
    for key in keys:
        gid = group_id(key) if str(key).startswith("md_") else None
        if gid:
            groups.setdefault(gid, []).append(key)
    return [tuple(sorted(g)) for g in groups.values() if is_complete_group(g)]
