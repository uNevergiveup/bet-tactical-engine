"""Mercados derivados de goles de Bwin (P8 fase 1, 2026-12-06).

Antes de P8, unos 400 encabezados de Bwin que solo dependen del marcador final y del descanso
("Parte con más goles", "Margen de victoria", "Gana ambas partes", "Doble oportunidad y goles
totales", "Marcador exacto múltiple"...) se guardaban como UNMAPPED_COMMERCIAL_MARKET o
COMBO_OR_HTFT: sin clave canónica, sin probabilidad y sin liquidación.

Este módulo es la única fuente de verdad de esos mercados:

- `classify(header, selection, side_of)` → `(familia, clave)` o None. `side_of(texto)` devuelve
  "home"/"away"/None (cada llamador usa su propio emparejamiento de nombres de equipo).
- `outcome(clave, fh, fa, hh, ha)` → True / False / PUSH: la regla del contrato sobre el marcador
  final (fh-fa) y el del descanso (hh-ha). La usan la liquidación y el modelo, así que el
  mercado que se predice y el que se liquida son exactamente el mismo.
- `probability(clave, ft_grid, h1_grid, h2_grid)` → (p_gana, p_devolución) sumando la regla sobre
  las grillas de goles. Lo que solo depende del final usa la grilla FT (Dixon-Coles); lo que
  depende de las mitades usa 1.ª × 2.ª parte independientes (supuesto declarado).

Todas las claves empiezan por `gd_` para no chocar con las del motor. Mercados que dependen del
orden de los goles (va por delante, remontada, desarrollo) o de minutos quedan para la fase 2.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable

PUSH = "PUSH"
NOT_SUPPORTED = "NOT_SUPPORTED"
SideOf = Callable[[str], "str | None"]

# Prefijo de clave → familia. El orden importa (prefijos más largos primero).
_FAMILY_BY_PREFIX = (
    ("gd_half_most_goals_", "HALF_MOST_GOALS"),
    ("gd_half_win_to_nil_", "WIN_TO_NIL_HALF"),
    ("gd_clean_sheet_", "CLEAN_SHEET"),
    ("gd_goals_odd_even_", "GOALS_ODD_EVEN"),
    ("gd_exact_total_", "EXACT_TOTAL_GOALS"),
    ("gd_multigoal_", "MULTIGOAL_MATCH"),
    ("gd_margin_", "WINNING_MARGIN"),
    ("gd_win_by_exactly_", "WIN_BY_EXACTLY"),
    ("gd_htft_", "HT_FT"),
    ("gd_ht_or_ft_", "HT_OR_FT"),
    ("gd_win_both_halves_", "WIN_BOTH_HALVES"),
    ("gd_win_either_half_", "WIN_EITHER_HALF"),
    ("gd_ht_lead_not_win_", "HT_LEAD_NOT_WIN"),
    ("gd_both_halves_", "GOALS_BOTH_HALVES"),
    ("gd_goal_in_half_", "GOAL_IN_HALF"),
    ("gd_team_scores_", "TEAM_TO_SCORE"),
    ("gd_win_to_nil_", "WIN_TO_NIL"),
    ("gd_excl_", "TEAM_EXCLUDED"),
    ("gd_res_btts_", "RESULT_AND_BTTS"),
    ("gd_win_btts_", "WIN_AND_BTTS"),
    ("gd_btts_any_win_", "BTTS_AND_ANY_WIN"),
    ("gd_btts_total_", "BTTS_AND_TOTAL"),
    ("gd_dc_total_", "DOUBLE_CHANCE_AND_TOTAL"),
    ("gd_dc_btts_", "DOUBLE_CHANCE_AND_BTTS"),
    ("gd_dc_multigoal_", "DOUBLE_CHANCE_AND_MULTIGOAL"),
    ("gd_res_multigoal_", "RESULT_AND_MULTIGOAL"),
    ("gd_multiscore_", "MULTI_EXACT_SCORE"),
    ("gd_h1_res_total_", "H1_RESULT_AND_TOTAL"),
    # 2026-12-09 (Yo Sports): total asiático (90' y 1.ª parte) y "<Equipo> gana al menos una parte" Sí/No.
    ("gd_asian_total_", "ASIAN_TOTAL"),
    ("gd_team_win_half_", "TEAM_WIN_A_HALF"),
)
FAMILIES = frozenset(f for _, f in _FAMILY_BY_PREFIX)
# Familias cuyas selecciones de un mismo encabezado son excluyentes y cubren todos los casos:
# su precio sin margen se puede sacar del propio encabezado.
PARTITION_FAMILIES = frozenset({
    "HALF_MOST_GOALS", "GOALS_ODD_EVEN", "EXACT_TOTAL_GOALS", "WINNING_MARGIN", "WIN_BY_EXACTLY",
    "HT_FT", "GOALS_BOTH_HALVES", "GOAL_IN_HALF", "TEAM_TO_SCORE", "WIN_TO_NIL", "WIN_TO_NIL_HALF", "CLEAN_SHEET", "RESULT_AND_BTTS",
    "WIN_AND_BTTS", "BTTS_AND_ANY_WIN", "BTTS_AND_TOTAL", "WIN_BOTH_HALVES", "H1_RESULT_AND_TOTAL",
    "TEAM_WIN_A_HALF",
})
MAX_HALF_GOALS = 7  # truncado por equipo y mitad al enumerar 1.ª × 2.ª parte


def family_of(key: str | None) -> str | None:
    for prefix, family in _FAMILY_BY_PREFIX:
        if key and key.startswith(prefix):
            return family
    return None


def _norm(text: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", raw).strip().lower()


def _period(header: str) -> tuple[str, str]:
    """(encabezado sin periodo, ámbito ft/h1/h2/None)."""
    base, sep, period = header.partition("|")
    base, period = base.strip(), period.strip()
    if not sep:
        return base, "ft"
    if period in ("tiempo reglamentario", ""):
        return base, "ft"
    if re.fullmatch(r"1a? ?parte|primera parte|1 parte", period):
        return base, "h1"
    if re.fullmatch(r"2a? ?parte|segunda parte|2 parte", period):
        return base, "h2"
    return base, ""


def _yn(sel: str) -> str | None:
    return {"si": "yes", "no": "no"}.get(sel)


def _line(text: str) -> str | None:
    m = re.fullmatch(r"(\d+)[.,]5", text.strip())
    return f"{m.group(1)}_5" if m else None


def _code(text: str, side_of: SideOf, draw_words=("x", "empate")) -> str | None:
    t = text.strip()
    if t in draw_words:
        return "d"
    side = side_of(t)
    return {"home": "h", "away": "a"}.get(side) if side else None


def _dc(a: str, b: str, side_of: SideOf) -> str | None:
    codes = {_code(a, side_of), _code(b, side_of)}
    return {frozenset({"h", "d"}): "1x", frozenset({"d", "a"}): "x2", frozenset({"h", "a"}): "12"}.get(frozenset(codes))


def _range(text: str) -> str | None:
    m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", text.strip())
    if m and int(m.group(1)) <= int(m.group(2)):
        return f"{int(m.group(1))}_{int(m.group(2))}"
    m = re.fullmatch(r"(\d+)\s*(?:\+|o mas)", text.strip())
    return f"{int(m.group(1))}_plus" if m else None


def classify(header: Any, selection: Any, side_of: SideOf) -> tuple[str, str] | None:
    """(familia, clave) de un mercado derivado de goles, o None si no es uno de ellos."""
    key = _classify_key(_norm(header), _norm(selection), side_of)
    family = family_of(key)
    return (family, key) if family else None


def _classify_key(header: str, sel: str, side_of: SideOf) -> str | None:  # noqa: C901 - tabla de contratos
    if re.search(r"\b(?:entre el|min\.|minuto|corner|tarjeta)", header):
        return None
    base, scope = _period(header)
    if not scope:
        return None

    if base == "parte con mas goles" and scope == "ft":
        return {"1a parte": "gd_half_most_goals_h1", "2a parte": "gd_half_most_goals_h2",
                "mismo numero de goles": "gd_half_most_goals_eq", "empate": "gd_half_most_goals_eq"}.get(sel)
    if base == "total de goles par/impar":
        return {"impar": f"gd_goals_odd_even_{scope}_odd", "par": f"gd_goals_odd_even_{scope}_even"}.get(sel)
    if base in ("goles totales exactos", "numero exacto de goles"):
        if sel == "no hay gol":
            return f"gd_exact_total_{scope}_0"
        m = re.fullmatch(r"(\d+)( o mas)?", sel)
        return f"gd_exact_total_{scope}_{int(m.group(1))}{'_plus' if m.group(2) else ''}" if m else None
    m = re.fullmatch(r"total de goles \(0-\d+\+\)", base)
    if m and scope == "ft":
        rng = _range(sel)
        return f"gd_multigoal_ft_{rng}_yes" if rng else None
    m = re.fullmatch(r"(\d+) o mas goles se marcan en la ([12])a parte", base)
    if m and scope == "ft" and _yn(sel):
        return f"gd_multigoal_h{m.group(2)}_{int(m.group(1))}_plus_{_yn(sel)}"
    if base == "multigol 1a/2a mitad" and scope in ("ft", "h1", "h2"):
        m = re.fullmatch(r"(.+?)\s+(si|no)", sel)
        rng = _range(m.group(1)) if m else None
        return f"gd_multigoal_{scope}_{rng}_{_yn(m.group(2))}" if rng else None
    # 2026-12-07: "gana sin recibir goles" / "gana a cero" por mitad (antes sin mapear).
    m = re.fullmatch(r"(.+?) gana (?:sin recibir goles|a cero)", base)
    if m and scope in ("h1", "h2") and _yn(sel) and _code(m.group(1), side_of) in ("h", "a"):
        return f"gd_half_win_to_nil_{scope}_{_code(m.group(1), side_of)}_{_yn(sel)}"
    # 2026-12-09: total asiático (líneas enteras, de cuarto y de medio); clave con la línea × 100.
    if base == "total de goles asiatico" and scope in ("ft", "h1"):
        s = re.fullmatch(r"(mas|menos) de (\d+)(?:[.,](\d+))?", sel)
        if s:
            q = round(float(f"{s.group(2)}.{s.group(3) or 0}") * 100)
            if q % 25 == 0:
                return f"gd_asian_total_{scope}_{'over' if s.group(1) == 'mas' else 'under'}_{q}"
        return None
    if scope != "ft":
        return None

    if base == "margen de victoria":
        if sel == "empate":
            return "gd_margin_d"
        if sel == "empate con goles":
            return "gd_margin_dg"
        if sel == "no hay gol":
            return "gd_margin_nogoal"
        m = re.fullmatch(r"(.+?) gana (?:exactamente )?por (\d+)( o mas)? gol(?:es)?", sel)
        if m:
            code = _code(m.group(1), side_of)
            if code in ("h", "a"):
                return f"gd_margin_{code}_{int(m.group(2))}{'_plus' if m.group(3) else ''}"
        return None
    m = re.fullmatch(r"gana el partido exactamente por (\d+) gol(?:es)?", base)
    if m and _yn(sel):
        return f"gd_win_by_exactly_{int(m.group(1))}_{_yn(sel)}"
    if base == "descanso/final del partido":
        parts = [p.strip() for p in sel.split("/")]
        if len(parts) == 2:
            a, b = _code(parts[0], side_of), _code(parts[1], side_of)
            if a and b:
                return f"gd_htft_{a}{b}"
        return None
    if base == "descanso o final del partido":
        code = _code(sel, side_of)
        return f"gd_ht_or_ft_{code}" if code else None
    if base == "gana ambas partes":
        if sel.startswith("ningun"):
            return "gd_win_both_halves_none"
        code = _code(sel, side_of)
        return f"gd_win_both_halves_{code}" if code in ("h", "a") else None
    if base == "gana la 1a parte o la 2a parte":
        if sel.startswith("ningun"):
            return "gd_win_either_half_none"
        code = _code(sel, side_of)
        return f"gd_win_either_half_{code}" if code in ("h", "a") else None
    m = re.fullmatch(r"(.+?) gana al menos una parte", base)
    if m and _yn(sel) and _code(m.group(1), side_of) in ("h", "a"):
        return f"gd_team_win_half_{_code(m.group(1), side_of)}_{_yn(sel)}"
    if base == "gana al descanso pero no el partido":
        if sel.startswith("ningun"):
            return "gd_ht_lead_not_win_none"
        code = _code(sel, side_of)
        return f"gd_ht_lead_not_win_{code}" if code in ("h", "a") else None
    yn = _yn(sel)
    both = {"¿habra gol en ambas partes?": "goal", "habra gol en ambas partes?": "goal",
            "2 o mas goles se marcan en ambas partes": "two_plus",
            "ambos equipos marcan en ambas partes": "btts"}
    if base.lstrip("¿") in both and yn:
        return f"gd_both_halves_{both[base.lstrip('¿')]}_{yn}"
    m = re.fullmatch(r"¿?habra gol en la ([12])a parte\?", base)
    if m and yn:
        return f"gd_goal_in_half_h{m.group(1)}_{yn}"
    m = re.fullmatch(r"(.+?) marca en ambas partes", base)
    if m and yn and _code(m.group(1), side_of) in ("h", "a"):
        return f"gd_both_halves_team_{_code(m.group(1), side_of)}_{yn}"
    m = re.fullmatch(r"(.+?) marca", base)
    if m and yn and _code(m.group(1), side_of) in ("h", "a"):
        return f"gd_team_scores_{_code(m.group(1), side_of)}_{yn}"
    m = re.fullmatch(r"(.+?) gana (?:sin recibir goles|a cero)", base)
    if m and yn and _code(m.group(1), side_of) in ("h", "a"):
        return f"gd_win_to_nil_{_code(m.group(1), side_of)}_{yn}"
    m = re.fullmatch(r"(.+?) mantiene la porteria a cero", base)
    if m and yn and _code(m.group(1), side_of) in ("h", "a"):
        return f"gd_clean_sheet_{_code(m.group(1), side_of)}_{yn}"
    m = re.fullmatch(r"(.+?) no cuenta", base)
    if m:
        excluded = _code(m.group(1), side_of)
        pick = _code(sel, side_of)
        if excluded in ("h", "a") and pick in ("d", "h", "a") and pick != excluded:
            return f"gd_excl_{excluded}_{pick}"
        return None
    if base in ("resultado (1x2) y ambos equipos marcan", "gana y ambos equipos marcan"):
        if sel == "ambos equipos marcan y el partido acaba en empate":
            return "gd_res_btts_d_yes"
        if sel == "ningun equipo marca":
            return "gd_res_btts_d_no"
        m = re.fullmatch(r"(.+?) gana y ambos equipos marcan", sel)
        if m and _code(m.group(1), side_of) in ("h", "a"):
            return f"gd_res_btts_{_code(m.group(1), side_of)}_yes"
        m = re.fullmatch(r"(.+?) gana y (.+?) no marca", sel)
        if m:
            w, l = _code(m.group(1), side_of), _code(m.group(2), side_of)
            if {w, l} == {"h", "a"}:
                return f"gd_res_btts_{w}_no"
        return None
    # "<Equipo> gana y ambos equipos marcan | Sí/No" (2026-12-08): binario por equipo; el Sí es el mismo
    # suceso que gd_res_btts_<x>_yes, pero el No es su complemento, así que va en su propia familia.
    m = re.fullmatch(r"(.+?) gana y ambos equipos marcan", base)
    if m and yn and _code(m.group(1), side_of) in ("h", "a"):
        return f"gd_win_btts_{_code(m.group(1), side_of)}_{yn}"
    if base == "ambos equipos marcan y cualquier equipo gana" and yn:
        return f"gd_btts_any_win_{yn}"
    m = re.fullmatch(r"ambos equipos marcan y total de goles (\d+[.,]5)", base)
    if m:
        s = re.fullmatch(r"(si|no) y (mas|menos) de (\d+[.,]5) goles", sel)
        if s and _line(s.group(3)) == _line(m.group(1)):
            return f"gd_btts_total_{_yn(s.group(1))}_{'over' if s.group(2) == 'mas' else 'under'}_{_line(m.group(1))}"
        return None
    m = re.fullmatch(r"doble oportunidad y goles totales (\d+[.,]5)", base)
    if m:
        s = re.fullmatch(r"(.+?) o (.+?) y (mas|menos) de (\d+[.,]5) goles", sel)
        if s and _line(s.group(4)) == _line(m.group(1)):
            dc = _dc(s.group(1), s.group(2), side_of)
            if dc:
                return f"gd_dc_total_{dc}_{'over' if s.group(3) == 'mas' else 'under'}_{_line(m.group(1))}"
        return None
    if base == "doble oportunidad y ambos equipos marcan":
        s = re.fullmatch(r"(.+?) o (.+?) y ambos equipos (no )?marcan", sel)
        if s:
            dc = _dc(s.group(1), s.group(2), side_of)
            if dc:
                return f"gd_dc_btts_{dc}_{'no' if s.group(3) else 'yes'}"
        return None
    if base == "doble oportunidad y multigol":
        s = re.fullmatch(r"(.+?) o (.+?) \+ \((.+?)\) (si|no)", sel)
        if s:
            dc, rng = _dc(s.group(1), s.group(2), side_of), _range(s.group(3))
            if dc and rng:
                return f"gd_dc_multigoal_{dc}_{rng}_{_yn(s.group(4))}"
        return None
    if base == "resultado del partido y multigol":
        s = re.fullmatch(r"(.+?) \+ \((.+?)\) (si|no)", sel)
        if s:
            code, rng = _code(s.group(1), side_of), _range(s.group(2))
            if code and rng:
                return f"gd_res_multigoal_{code}_{rng}_{_yn(s.group(3))}"
        return None
    if base == "marcador exacto multiple":
        if sel == "empate":
            return "gd_multiscore_draw"
        scores = re.split(r",\s*|\s+o\s+", sel)
        parsed = [re.fullmatch(r"(\d+)-(\d+)", s.strip()) for s in scores]
        if scores and all(parsed):
            return "gd_multiscore_" + "_".join(f"{int(p.group(1))}-{int(p.group(2))}" for p in parsed)
        return None
    m = re.fullmatch(r"1a parte - resultado y total de goles (\d+[.,]5)", base)
    if m:
        s = re.fullmatch(r"(.+?) y (mas|menos) de (\d+[.,]5) goles", sel)
        if s and _line(s.group(3)) == _line(m.group(1)):
            code = _code(s.group(1), side_of)
            if code:
                return f"gd_h1_res_total_{code}_{'over' if s.group(2) == 'mas' else 'under'}_{_line(m.group(1))}"
    return None


# --------------------------------------------------------------------------------------------
# Reglas de liquidación (las mismas que usa el modelo)
# --------------------------------------------------------------------------------------------

def _res(h: int, a: int) -> str:
    return "h" if h > a else "a" if a > h else "d"


def _in_range(total: int, rng: str) -> bool:
    lo, hi = rng.split("_")
    return total >= int(lo) if hi == "plus" else int(lo) <= total <= int(hi)


def _ou(total: int, direction: str, line: str) -> bool:
    value = int(line.split("_")[0]) + 0.5
    return total > value if direction == "over" else total < value


def _dc_ok(dc: str, r: str) -> bool:
    return {"1x": r in "hd", "x2": r in "da", "12": r in "ha"}[dc]


def needs_halves(key: str) -> bool:
    """True si la regla necesita el marcador al descanso."""
    fam = family_of(key)
    if fam in ("HALF_MOST_GOALS", "HT_FT", "HT_OR_FT", "WIN_BOTH_HALVES", "WIN_EITHER_HALF",
               "HT_LEAD_NOT_WIN", "GOALS_BOTH_HALVES", "GOAL_IN_HALF", "H1_RESULT_AND_TOTAL", "WIN_TO_NIL_HALF",
               "TEAM_WIN_A_HALF"):
        return True
    if fam == "ASIAN_TOTAL":
        return key.split("_")[3] != "ft"
    scope_index = {"GOALS_ODD_EVEN": 4, "EXACT_TOTAL_GOALS": 3, "MULTIGOAL_MATCH": 2}.get(fam)
    if scope_index is not None:
        return key.split("_")[scope_index] != "ft"
    return False


def _scope_goals(scope: str, fh: int, fa: int, hh: int | None, ha: int | None) -> int:
    if scope == "ft":
        return fh + fa
    if scope == "h1":
        return hh + ha
    return (fh - hh) + (fa - ha)


def outcome(key: str, fh: int, fa: int, hh: int | None = None, ha: int | None = None) -> bool | str:  # noqa: C901
    """True / False / PUSH / NOT_SUPPORTED de la clave con el marcador final y el del descanso."""
    fam = family_of(key)
    if fam is None:
        return NOT_SUPPORTED
    if needs_halves(key) and (hh is None or ha is None or hh > fh or ha > fa):
        return NOT_SUPPORTED
    parts = key.split("_")
    r = _res(fh, fa)
    total = fh + fa
    h2h, h2a = (fh - hh, fa - ha) if hh is not None and ha is not None else (None, None)

    if fam == "HALF_MOST_GOALS":
        g1, g2 = hh + ha, h2h + h2a
        return {"h1": g1 > g2, "h2": g2 > g1, "eq": g1 == g2}[parts[-1]]
    if fam == "GOALS_ODD_EVEN":
        n = _scope_goals(parts[4], fh, fa, hh, ha)
        return (n % 2 == 1) == (parts[5] == "odd")
    if fam == "EXACT_TOTAL_GOALS":
        scope, n = parts[3], int(parts[4])
        g = _scope_goals(scope, fh, fa, hh, ha)
        return g >= n if parts[-1] == "plus" else g == n
    if fam == "MULTIGOAL_MATCH":
        scope, rng, yn = parts[2], f"{parts[3]}_{parts[4]}", parts[5]
        return _in_range(_scope_goals(scope, fh, fa, hh, ha), rng) == (yn == "yes")
    if fam == "WINNING_MARGIN":
        if parts[2] == "d":
            return r == "d"
        if parts[2] == "dg":
            return r == "d" and total > 0
        if parts[2] == "nogoal":
            return total == 0
        side, n = parts[2], int(parts[3])
        margin = (fh - fa) if side == "h" else (fa - fh)
        return margin >= n if parts[-1] == "plus" else margin == n
    if fam == "WIN_BY_EXACTLY":
        return (abs(fh - fa) == int(parts[4])) == (parts[5] == "yes")
    if fam == "HT_FT":
        code = parts[2]
        return _res(hh, ha) == code[0] and r == code[1]
    if fam == "HT_OR_FT":
        return parts[-1] in (_res(hh, ha), r)
    if fam == "WIN_BOTH_HALVES":
        r1, r2 = _res(hh, ha), _res(h2h, h2a)
        winner = r1 if r1 == r2 and r1 != "d" else "none"
        return winner == parts[-1]
    if fam == "WIN_EITHER_HALF":
        r1, r2 = _res(hh, ha), _res(h2h, h2a)
        return ("d" == r1 == r2) if parts[-1] == "none" else parts[-1] in (r1, r2)
    if fam == "HT_LEAD_NOT_WIN":
        r1 = _res(hh, ha)
        happened = {s for s in "ha" if r1 == s and r != s}
        return (not happened) if parts[-1] == "none" else parts[-1] in happened
    if fam == "GOALS_BOTH_HALVES":
        yes = parts[-1] == "yes"
        kind = parts[3]
        if kind == "goal":
            hit = hh + ha > 0 and h2h + h2a > 0
        elif kind == "two":
            hit = hh + ha >= 2 and h2h + h2a >= 2
        elif kind == "btts":
            hit = min(hh, ha) > 0 and min(h2h, h2a) > 0
        else:  # team_<side>
            side = parts[4]
            hit = (hh > 0 and h2h > 0) if side == "h" else (ha > 0 and h2a > 0)
        return hit == yes
    if fam == "GOAL_IN_HALF":
        g = hh + ha if parts[4] == "h1" else h2h + h2a
        return (g > 0) == (parts[5] == "yes")
    if fam == "TEAM_TO_SCORE":
        goals = fh if parts[3] == "h" else fa
        return (goals > 0) == (parts[4] == "yes")
    if fam == "WIN_TO_NIL":
        side = parts[4]
        hit = (fh > 0 and fa == 0) if side == "h" else (fa > 0 and fh == 0)
        return hit == (parts[5] == "yes")
    if fam == "WIN_TO_NIL_HALF":  # gd_half_win_to_nil_{h1|h2}_{h|a}_{yes|no}
        if hh is None or ha is None:
            return NOT_SUPPORTED
        gh, ga = (hh, ha) if parts[5] == "h1" else (fh - hh, fa - ha)
        hit = (gh > 0 and ga == 0) if parts[6] == "h" else (ga > 0 and gh == 0)
        return hit == (parts[7] == "yes")
    if fam == "CLEAN_SHEET":  # gd_clean_sheet_{h|a}_{yes|no}: el rival no marca
        conceded = fa if parts[3] == "h" else fh
        return (conceded == 0) == (parts[4] == "yes")
    if fam == "TEAM_EXCLUDED":
        excluded, pick = parts[2], parts[3]
        if r == excluded:
            return PUSH
        return r == pick
    if fam == "RESULT_AND_BTTS":
        btts = fh > 0 and fa > 0
        res, yn = parts[3], parts[4]
        if res == "d" and yn == "no":
            return fh == 0 and fa == 0
        return r == res and btts == (yn == "yes")
    if fam == "BTTS_AND_ANY_WIN":
        return (fh > 0 and fa > 0 and r != "d") == (parts[-1] == "yes")
    if fam == "WIN_AND_BTTS":  # gd_win_btts_{h|a}_{yes|no}
        return (fh > 0 and fa > 0 and r == parts[3]) == (parts[4] == "yes")
    if fam == "BTTS_AND_TOTAL":
        yn, direction, line = parts[3], parts[4], f"{parts[5]}_{parts[6]}"
        return ((fh > 0 and fa > 0) == (yn == "yes")) and _ou(total, direction, line)
    if fam == "DOUBLE_CHANCE_AND_TOTAL":
        dc, direction, line = parts[3], parts[4], f"{parts[5]}_{parts[6]}"
        return _dc_ok(dc, r) and _ou(total, direction, line)
    if fam == "DOUBLE_CHANCE_AND_BTTS":
        dc, yn = parts[3], parts[4]
        return _dc_ok(dc, r) and ((fh > 0 and fa > 0) == (yn == "yes"))
    if fam == "DOUBLE_CHANCE_AND_MULTIGOAL":
        dc, rng, yn = parts[3], f"{parts[4]}_{parts[5]}", parts[6]
        return (_dc_ok(dc, r) and _in_range(total, rng)) == (yn == "yes")
    if fam == "RESULT_AND_MULTIGOAL":
        code, rng, yn = parts[3], f"{parts[4]}_{parts[5]}", parts[6]
        return (r == code and _in_range(total, rng)) == (yn == "yes")
    if fam == "MULTI_EXACT_SCORE":
        if parts[2] == "draw":
            return r == "d"
        scores = {tuple(int(x) for x in s.split("-")) for s in parts[2:]}
        return (fh, fa) in scores
    if fam == "H1_RESULT_AND_TOTAL":
        code, direction, line = parts[4], parts[5], f"{parts[6]}_{parts[7]}"
        return _res(hh, ha) == code and _ou(hh + ha, direction, line)
    if fam == "TEAM_WIN_A_HALF":  # gd_team_win_half_{h|a}_{yes|no}
        hit = parts[4] in (_res(hh, ha), _res(h2h, h2a))
        return hit == (parts[5] == "yes")
    if fam == "ASIAN_TOTAL":
        win, push = asian_returns(key, total if parts[3] == "ft" else hh + ha)
        if win == 1.0:
            return True
        if push == 1.0:
            return PUSH
        if win == 0.0 and push == 0.0:
            return False
        return NOT_SUPPORTED  # media ganada / media perdida: el ledger es binario
    return NOT_SUPPORTED


def asian_returns(key: str, goals: int) -> tuple[float, float]:
    """(fracción de la apuesta que gana, fracción que se devuelve) de un total asiático.

    Una línea de cuarto (2,25) es media apuesta a 2 y media a 2,5; una entera (3) devuelve el
    empate exacto. `gd_asian_total_{ft|h1}_{over|under}_{línea × 100}`."""
    parts = key.split("_")
    direction, q = parts[4], int(parts[5])
    lines = [q / 100] if q % 50 == 0 else [(q - 25) / 100, (q + 25) / 100]
    win = push = 0.0
    for line in lines:
        if goals == line:
            push += 1 / len(lines)
        elif (goals > line) == (direction == "over"):
            win += 1 / len(lines)
    return win, push


# --------------------------------------------------------------------------------------------
# Probabilidad sobre las grillas del motor
# --------------------------------------------------------------------------------------------

def probability(key: str, ft_grid: list[list[float]], h1_grid: list[list[float]] | None,
                h2_grid: list[list[float]] | None) -> tuple[float, float] | None:
    """(p_gana, p_devolución) de la clave. None si faltan las grillas que necesita."""
    p_win = p_push = 0.0
    if family_of(key) == "ASIAN_TOTAL":
        grid = ft_grid if key.split("_")[3] == "ft" else h1_grid
        if not grid:
            return None
        for i, row in enumerate(grid):
            for j, p in enumerate(row):
                w, pu = asian_returns(key, i + j)
                p_win += p * w
                p_push += p * pu
        return p_win, p_push
    if not needs_halves(key):
        if not ft_grid:
            return None
        n = len(ft_grid)
        for i in range(n):
            for j in range(n):
                o = outcome(key, i, j)
                if o is True:
                    p_win += ft_grid[i][j]
                elif o == PUSH:
                    p_push += ft_grid[i][j]
        return p_win, p_push
    if not h1_grid or not h2_grid:
        return None
    m1 = min(len(h1_grid), MAX_HALF_GOALS + 1)
    m2 = min(len(h2_grid), MAX_HALF_GOALS + 1)
    for i in range(m1):
        for j in range(m1):
            p1 = h1_grid[i][j]
            if p1 < 1e-7:
                continue
            for k in range(m2):
                for l2 in range(m2):
                    p = p1 * h2_grid[k][l2]
                    if p < 1e-9:
                        continue
                    o = outcome(key, i + k, j + l2, i, j)
                    if o is True:
                        p_win += p
                    elif o == PUSH:
                        p_push += p
    return p_win, p_push


# --------------------------------------------------------------------------------------------
# Particiones para quitar el margen con el propio mercado
# --------------------------------------------------------------------------------------------

def _group_id(key: str) -> str | None:
    fam = family_of(key)
    if fam not in PARTITION_FAMILIES:
        return None
    p = key.split("_")
    if fam == "GOALS_ODD_EVEN":
        return f"{fam}:{p[4]}"
    if fam == "EXACT_TOTAL_GOALS":
        return f"{fam}:{p[3]}"
    if fam == "BTTS_AND_TOTAL":
        return f"{fam}:{p[5]}_{p[6]}"
    if fam == "H1_RESULT_AND_TOTAL":
        return f"{fam}:{p[6]}_{p[7]}"
    if fam == "WIN_BY_EXACTLY":
        return f"{fam}:{p[4]}"
    if fam == "GOALS_BOTH_HALVES":
        return f"{fam}:{'_'.join(p[3:-1])}"
    if fam == "GOAL_IN_HALF":
        return f"{fam}:{p[4]}"
    if fam in ("TEAM_TO_SCORE",):
        return f"{fam}:{p[3]}"
    if fam == "WIN_TO_NIL":
        return f"{fam}:{p[4]}"
    if fam == "WIN_TO_NIL_HALF":
        return f"{fam}:{p[5]}:{p[6]}"
    if fam in ("CLEAN_SHEET", "WIN_AND_BTTS"):
        return f"{fam}:{p[3]}"
    if fam == "TEAM_WIN_A_HALF":
        return f"{fam}:{p[4]}"
    return fam


def _is_partition(keys: list[str]) -> bool:
    """Exactamente una clave gana en cada marcador posible (final 0-8 por equipo, cualquier descanso)."""
    for fh in range(9):
        for fa in range(9):
            for hh in range(fh + 1):
                for ha in range(fa + 1):
                    if sum(1 for k in keys if outcome(k, fh, fa, hh, ha) is True) != 1:
                        return False
    return True


def partition_groups(keys) -> list[tuple[str, ...]]:
    """Grupos de claves gd_* presentes que forman una partición completa (para el margen)."""
    groups: dict[str, list[str]] = {}
    for key in keys:
        gid = _group_id(key) if key.startswith("gd_") else None
        if gid:
            groups.setdefault(gid, []).append(key)
    out = [tuple(sorted(g)) for g in groups.values() if len(g) >= 2 and _is_partition(g)]
    # Total asiático: Más/Menos de la misma línea y periodo. No es partición estricta (la línea entera
    # devuelve), pero las dos patas son simétricas y el margen se reparte igual.
    asian: dict[str, list[str]] = {}
    for key in keys:
        if family_of(key) == "ASIAN_TOTAL":
            p = key.split("_")
            asian.setdefault(f"{p[3]}:{p[5]}", []).append(key)
    out += [tuple(sorted(g)) for g in asian.values() if len(g) == 2]
    return out
