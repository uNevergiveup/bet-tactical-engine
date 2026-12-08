"""Cuotas de casas de referencia (The Odds API) en el ledger y su comparación con Bwin.

Idea: Pinnacle (y Betfair Exchange) son los precios más afinados del mercado. Si Bwin paga más
que la probabilidad justa de Pinnacle, eso es valor en Bwin aunque solo tengas cuenta en Bwin.
Además, la cuota de cierre de Pinnacle es la mejor vara para saber si un pick temprano tenía
ventaja (CLV), sin esperar cientos de resultados.

Tablas propias (se crean aquí, no tocan el esquema principal):
- `external_quotes`: una fila por captura × casa × mercado × resultado.
- `odds_api_calls`: cada llamada con su coste y los créditos usados/restantes que dice la API.

Mercados cubiertos: 1X2 (`h2h`) y total de goles a 90' (`totals`). Los nombres de equipo de
The Odds API se casan con `fixtures` por liga, hora (± tolerancia) y nombre normalizado.
"""

from __future__ import annotations

import math
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from bet_engine.ledger import store

_SCHEMA = """
CREATE TABLE IF NOT EXISTS external_quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at_utc TEXT NOT NULL,
    stage TEXT,
    provider TEXT NOT NULL DEFAULT 'the_odds_api',
    sport_key TEXT,
    ext_event_id TEXT NOT NULL,
    fixture_id INTEGER,
    commence_time_utc TEXT,
    home_team TEXT,
    away_team TEXT,
    bookmaker TEXT NOT NULL,
    bookmaker_last_update TEXT,
    market TEXT NOT NULL,
    canonical_key TEXT,
    outcome_name TEXT,
    point REAL,
    price REAL,
    UNIQUE(captured_at_utc, ext_event_id, bookmaker, market, outcome_name, point)
);
CREATE INDEX IF NOT EXISTS idx_external_quotes_fixture ON external_quotes(fixture_id, canonical_key);
CREATE TABLE IF NOT EXISTS odds_api_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    called_at_utc TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    sport_key TEXT,
    stage TEXT,
    estimated_cost INTEGER,
    last_cost INTEGER,
    used INTEGER,
    remaining INTEGER,
    events INTEGER
);
"""


def init(db_path: Path | str) -> None:
    store.init_db(db_path)
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.executescript(_SCHEMA)
        conn.commit()


def _parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- presupuesto

def credits_spent(db_path: Path | str, *, since_utc: str) -> int:
    """Créditos cobrados desde `since_utc` según `x-requests-last` (o la estimación si falta)."""
    init(db_path)
    with closing(sqlite3.connect(str(db_path))) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(COALESCE(last_cost, estimated_cost, 0)), 0) FROM odds_api_calls "
            "WHERE called_at_utc >= ?", (since_utc,)).fetchone()
    return int(row[0] or 0)


def last_known_usage(db_path: Path | str) -> dict[str, Any] | None:
    init(db_path)
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT called_at_utc, used, remaining FROM odds_api_calls "
                           "WHERE remaining IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def budget_status(db_path: Path | str, cfg: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month = credits_spent(db_path, since_utc=_iso(month_start))
    day = credits_spent(db_path, since_utc=_iso(day_start))
    usage = last_known_usage(db_path)
    return {
        "month_spent": month,
        "month_cap": int(cfg["monthly_credit_cap"]),
        "day_spent": day,
        "day_cap": int(cfg["daily_credit_cap"]),
        "api_used": usage["used"] if usage else None,
        "api_remaining": usage["remaining"] if usage else None,
    }


def can_spend(status: dict[str, Any], cost: int) -> tuple[bool, str]:
    if status["month_spent"] + cost > status["month_cap"]:
        return False, f"tope mensual ({status['month_spent']}+{cost} > {status['month_cap']})"
    if status["day_spent"] + cost > status["day_cap"]:
        return False, f"tope diario ({status['day_spent']}+{cost} > {status['day_cap']})"
    remaining = status.get("api_remaining")
    if remaining is not None and cost > remaining:
        return False, f"la API dice que quedan {remaining} créditos"
    return True, "ok"


def record_call(db_path: Path | str, *, endpoint: str, sport_key: str | None, stage: str | None,
                estimated_cost: int, last_cost: int | None, used: int | None, remaining: int | None,
                events: int, now: datetime | None = None) -> None:
    init(db_path)
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            "INSERT INTO odds_api_calls (called_at_utc, endpoint, sport_key, stage, estimated_cost, last_cost, "
            "used, remaining, events) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_iso(now or datetime.now(timezone.utc)), endpoint, sport_key, stage, estimated_cost,
             last_cost, used, remaining, events))
        conn.commit()


# ---------------------------------------------------------------- casar partidos

def _team_keys(name: str) -> set[str]:
    from match_identity import keys, norm

    out = set(keys(name))
    base = norm(name)
    if base:
        out.add(base)
        tokens = [t for t in base.split() if len(t) >= 4 and t not in {"club", "city", "united", "town", "real",
                                                                       "sporting", "athletic", "atletico"}]
        out.update(tokens)
    return out


def _same_team(a: str, b: str) -> bool:
    """Nombre normalizado, token común o prefijo común de ≥ 4 letras ("Wolves" ~ "Wolverhampton").
    Es laxo a propósito: el casado exige además misma liga, hora y los dos equipos."""
    ka, kb = _team_keys(a), _team_keys(b)
    if ka & kb:
        return True
    ta = {t for k in ka for t in k.split() if len(t) >= 4}
    tb = {t for k in kb for t in k.split() if len(t) >= 4}
    return any(x[:4] == y[:4] for x in ta for y in tb)


def match_fixture(event: dict[str, Any], candidates: list[dict[str, Any]], *, tolerance_hours: float) -> int | None:
    """Devuelve el `fixture_id` cuyo kickoff y ambos equipos casan con el evento externo."""
    commence = _parse_utc(event.get("commence_time"))
    hits = []
    for fx in candidates:
        kickoff = _parse_utc(fx.get("kickoff_utc"))
        if commence is None or kickoff is None:
            continue
        if abs((kickoff - commence).total_seconds()) > tolerance_hours * 3600:
            continue
        if _same_team(event.get("home_team", ""), fx.get("home") or "") and \
                _same_team(event.get("away_team", ""), fx.get("away") or ""):
            hits.append(fx["fixture_id"])
    return hits[0] if len(hits) == 1 else None


def fixtures_for_leagues(db_path: Path | str, league_ids: Iterable[int], *, start_utc: str, end_utc: str) -> list[dict[str, Any]]:
    ids = [int(x) for x in league_ids]
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    _, rows = store.query_readonly(
        db_path,
        f"SELECT fixture_id, league_id, league, home, away, kickoff_utc, bwin_event_id FROM fixtures "
        f"WHERE league_id IN ({marks}) AND kickoff_utc >= ? AND kickoff_utc < ? ORDER BY kickoff_utc",
        (*ids, start_utc, end_utc))
    return rows


# ---------------------------------------------------------------- guardar captura

def _canonical_key(market: str, outcome: dict[str, Any], event: dict[str, Any]) -> str | None:
    name = str(outcome.get("name") or "")
    if market == "h2h":
        if name.casefold() == "draw":
            return "draw"
        if name == event.get("home_team"):
            return "home_win"
        if name == event.get("away_team"):
            return "away_win"
        return None
    if market == "totals":
        point = outcome.get("point")
        if point is None:
            return None
        side = "over" if name.casefold().startswith("over") else "under" if name.casefold().startswith("under") else None
        if side is None:
            return None
        return f"{side}_{str(float(point)).replace('.', '_')}_goals"
    return None


def store_events(db_path: Path | str, events: list[dict[str, Any]], *, captured_at_utc: str, stage: str | None,
                 sport_key: str, fixture_lookup: dict[str, int | None]) -> int:
    """Guarda los precios de los eventos; `fixture_lookup` = ext_event_id → fixture_id (o None)."""
    init(db_path)
    rows = []
    for ev in events:
        for bm in ev.get("bookmakers") or []:
            for mk in bm.get("markets") or []:
                for oc in mk.get("outcomes") or []:
                    rows.append((
                        captured_at_utc, stage, sport_key, str(ev.get("id")), fixture_lookup.get(str(ev.get("id"))),
                        ev.get("commence_time"), ev.get("home_team"), ev.get("away_team"), bm.get("key"),
                        mk.get("last_update") or bm.get("last_update"), mk.get("key"),
                        _canonical_key(str(mk.get("key")), oc, ev), oc.get("name"), oc.get("point"), oc.get("price"),
                    ))
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO external_quotes (captured_at_utc, stage, sport_key, ext_event_id, fixture_id, "
            "commence_time_utc, home_team, away_team, bookmaker, bookmaker_last_update, market, canonical_key, "
            "outcome_name, point, price) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
    return len(rows)


# ---------------------------------------------------------------- probabilidad justa

def fair_probabilities(prices: dict[str, float]) -> dict[str, float]:
    """Quita el margen repartiéndolo en proporción (Pinnacle tiene ~2-3 %: el método apenas importa)."""
    inv = {k: 1.0 / v for k, v in prices.items() if v and v > 1.0}
    total = sum(inv.values())
    return {k: x / total for k, x in inv.items()} if total > 0 else {}


def _poisson_cdf_table(lam: float, kmax: int = 30) -> list[float]:
    """pmf de Poisson(λ) para 0..kmax."""
    pmf = [math.exp(-lam)]
    for k in range(1, kmax + 1):
        pmf.append(pmf[-1] * lam / k)
    return pmf


def _components(line: float) -> list[float]:
    """Línea asiática → sublíneas a medio stake (3.75 → 3.5 y 4.0; 3.0 → 3.0)."""
    frac = round(line - math.floor(line), 2)
    if frac in (0.25, 0.75):
        return [line - 0.25, line + 0.25]
    return [line]


def fair_over_odd(lam: float, line: float) -> float:
    """Cuota justa de "Más de `line`" con goles ~ Poisson(λ), liquidando como asiática (push devuelve)."""
    pmf = _poisson_cdf_table(lam)
    win = lose = 0.0
    for sub in _components(line):
        win += sum(pmf[k] for k in range(len(pmf)) if k > sub)
        lose += sum(pmf[k] for k in range(len(pmf)) if k < sub)
    return 1.0 + lose / win if win > 0 else float("inf")


def fit_total_lambda(line: float, over_price: float, under_price: float) -> float | None:
    """λ de goles totales que reproduce la cuota justa (sin margen) de una línea de totales."""
    if not (over_price > 1 and under_price > 1):
        return None
    share = (1 / over_price) / (1 / over_price + 1 / under_price)
    target = 1.0 / share
    lo, hi = 0.05, 10.0
    for _ in range(80):  # la cuota justa del over baja al subir λ
        mid = (lo + hi) / 2
        if fair_over_odd(mid, line) > target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# Distancia máxima (en goles) entre una línea Bwin y la línea más cercana cotizada por la referencia
# para derivarla por Poisson.
MAX_POISSON_DISTANCE = 1.0


def _total_key(side: str, line: float) -> str:
    return f"{side}_{str(float(line)).replace('.', '_')}_goals"


def total_lines_from_prices(lines: dict[float, dict[str, float]], *, max_line: float = 6.5) -> dict[str, tuple[float, str]]:
    """De las líneas de totales de una casa ({punto: {over, under}}) a p justa en las líneas x.5 de Bwin.
    Línea x.5 ofrecida → directa (sin margen). Resto → Poisson con la λ media de las líneas completas
    (Pinnacle suele dar la principal en asiática: 3.0, 2.75…)."""
    out: dict[str, tuple[float, str]] = {}
    lams = []
    for point, sides in lines.items():
        if "over" not in sides or "under" not in sides:
            continue
        lam = fit_total_lambda(point, sides["over"], sides["under"])
        if lam is not None:
            lams.append(lam)
        if round(point % 1, 2) == 0.5:
            fair = fair_probabilities({"over": sides["over"], "under": sides["under"]})
            out[_total_key("over", point)] = (fair["over"], "directo")
            out[_total_key("under", point)] = (fair["under"], "directo")
    if lams:
        pmf = _poisson_cdf_table(sum(lams) / len(lams))
        points = [p for p, sides in lines.items() if "over" in sides and "under" in sides]
        line = 0.5
        while line <= max_line:
            # Solo a ±1 gol de una línea que la casa cotiza (lote 2026-12-08 20:00): más lejos el Poisson
            # simple infravalora el 0-0 y las colas (Menos de 0,5 salía a −43 %/−51 % frente a Bwin).
            near = any(abs(line - p) <= MAX_POISSON_DISTANCE for p in points)
            if near and _total_key("over", line) not in out:
                p_over = sum(pmf[k] for k in range(len(pmf)) if k > line)
                out[_total_key("over", line)] = (p_over, "poisson")
                out[_total_key("under", line)] = (1.0 - p_over, "poisson")
            line += 1.0
    return out


def reference_fair(db_path: Path | str, cfg: dict[str, Any], fixture_ids: Iterable[int] | None = None) -> list[dict[str, Any]]:
    """Probabilidad justa por captura externa: una fila por fixture × captura × canonical_key, con la
    primera casa de `reference_bookmaker_order` que tenga el mercado completo. En totales da las
    líneas x.5 de Bwin (directas si la casa las ofrece; si no, derivadas por Poisson)."""
    init(db_path)
    where, params = "fixture_id IS NOT NULL AND canonical_key IS NOT NULL", []
    ids = list(fixture_ids) if fixture_ids is not None else None
    if ids is not None:
        if not ids:
            return []
        where += f" AND fixture_id IN ({','.join('?' for _ in ids)})"
        params = ids
    _, rows = store.query_readonly(
        db_path, f"SELECT fixture_id, captured_at_utc, stage, bookmaker, market, canonical_key, point, price "
                 f"FROM external_quotes WHERE {where}", tuple(params))
    h2h: dict[tuple, dict[str, dict[str, float]]] = {}
    totals: dict[tuple, dict[str, dict[float, dict[str, float]]]] = {}
    stages: dict[tuple, str | None] = {}
    for r in rows:
        key = (r["fixture_id"], r["captured_at_utc"])
        stages[key] = r["stage"]
        if r["market"] == "h2h":
            h2h.setdefault(key, {}).setdefault(r["bookmaker"], {})[r["canonical_key"]] = float(r["price"])
        elif r["market"] == "totals" and r["point"] is not None:
            side = r["canonical_key"].split("_", 1)[0]
            totals.setdefault(key, {}).setdefault(r["bookmaker"], {}).setdefault(float(r["point"]), {})[side] = float(r["price"])
    order = list(cfg.get("reference_bookmaker_order") or [])

    def ordered(books):
        return order + [b for b in books if b not in order]

    out = []
    for (fid, captured), by_book in h2h.items():
        for book in ordered(by_book):
            prices = by_book.get(book) or {}
            if len(prices) == 3:
                for ck, p in fair_probabilities(prices).items():
                    out.append({"fixture_id": fid, "captured_at_utc": captured, "stage": stages[(fid, captured)],
                                "bookmaker": book, "canonical_key": ck, "p_fair": p, "method": "directo"})
                break
    for (fid, captured), by_book in totals.items():
        for book in ordered(by_book):
            derived = total_lines_from_prices(by_book.get(book) or {})
            if derived:
                for ck, (p, method) in derived.items():
                    out.append({"fixture_id": fid, "captured_at_utc": captured, "stage": stages[(fid, captured)],
                                "bookmaker": book, "canonical_key": ck, "p_fair": p, "method": method})
                break
    return out


# ---------------------------------------------------------------- comparación con Bwin

def bwin_quotes(db_path: Path | str, fixture_ids: Iterable[int]) -> list[dict[str, Any]]:
    ids = list(fixture_ids)
    if not ids:
        return []
    _, rows = store.query_readonly(
        db_path,
        f"SELECT q.fixture_id, q.canonical_key, q.selection_id, q.odd, s.captured_at_utc "
        f"FROM bwin_quotes q JOIN bwin_snapshots s ON s.txt_sha256 = q.snapshot_sha256 AND s.fixture_id = q.fixture_id "
        f"WHERE q.market_family IN ('1X2', 'GOALS_FT') AND q.odd > 1 AND q.fixture_id IN ({','.join('?' for _ in ids)})",
        tuple(ids))
    return rows


def compare(db_path: Path | str, cfg: dict[str, Any], fixture_ids: Iterable[int] | None = None) -> list[dict[str, Any]]:
    """Cada cuota Bwin capturada frente a la probabilidad justa de referencia más cercana en el tiempo
    (dentro de `max_pair_gap_hours`) y frente a la última referencia antes del kickoff (cierre)."""
    refs = reference_fair(db_path, cfg, fixture_ids)
    by_sel: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for r in refs:
        by_sel.setdefault((r["fixture_id"], r["canonical_key"]), []).append(r)
    if not by_sel:
        return []
    fids = sorted({k[0] for k in by_sel})
    _, kick_rows = store.query_readonly(
        db_path, f"SELECT fixture_id, kickoff_utc FROM fixtures WHERE fixture_id IN ({','.join('?' for _ in fids)})",
        tuple(fids))
    kickoff = {r["fixture_id"]: _parse_utc(r["kickoff_utc"]) for r in kick_rows}
    max_gap = float(cfg.get("max_pair_gap_hours", 3.0)) * 3600
    out = []
    for q in bwin_quotes(db_path, fids):
        cands = by_sel.get((q["fixture_id"], q["canonical_key"]))
        bwin_at = _parse_utc(q["captured_at_utc"])
        if not cands or bwin_at is None:
            continue
        nearest = min(cands, key=lambda r: abs((_parse_utc(r["captured_at_utc"]) - bwin_at).total_seconds()))
        gap = abs((_parse_utc(nearest["captured_at_utc"]) - bwin_at).total_seconds())
        if gap > max_gap:
            continue
        ko = kickoff.get(q["fixture_id"])
        before = [r for r in cands if ko is None or _parse_utc(r["captured_at_utc"]) <= ko]
        close = max(before, key=lambda r: r["captured_at_utc"]) if before else None
        odd = float(q["odd"])
        out.append({
            "fixture_id": q["fixture_id"],
            "canonical_key": q["canonical_key"],
            "selection_id": q["selection_id"],
            "bwin_odd": odd,
            "bwin_captured_at_utc": q["captured_at_utc"],
            "hours_to_kickoff": round((ko - bwin_at).total_seconds() / 3600, 1) if ko else None,
            "ref_bookmaker": nearest["bookmaker"],
            "ref_method": nearest["method"],
            "ref_captured_at_utc": nearest["captured_at_utc"],
            "gap_hours": round(gap / 3600, 2),
            "p_fair": round(nearest["p_fair"], 4),
            "fair_odd": round(1.0 / nearest["p_fair"], 3),
            "ev": round(odd * nearest["p_fair"] - 1.0, 4),
            "p_fair_close": round(close["p_fair"], 4) if close else None,
            "ev_vs_close": round(odd * close["p_fair"] - 1.0, 4) if close else None,
        })
    return out


def value_candidates(rows: list[dict[str, Any]], threshold: float) -> list[dict[str, Any]]:
    """Una fila por selección: la captura Bwin con más EV que pase el umbral."""
    best: dict[tuple[int, str], dict[str, Any]] = {}
    for r in rows:
        if r["ev"] < threshold:
            continue
        key = (r["fixture_id"], r["canonical_key"])
        if key not in best or r["ev"] > best[key]["ev"]:
            best[key] = r
    return sorted(best.values(), key=lambda r: -r["ev"])


def value_report(db_path: Path | str, cfg: dict[str, Any], *, threshold: float | None = None) -> dict[str, Any]:
    """¿Gana dinero apostar en Bwin cuando paga más que la referencia? Mide sobre resultados ya
    liquidados en `observations` (mismo fixture y canonical_key) y con el CLV frente al cierre."""
    thr = float(cfg.get("value_ev_threshold", 0.02) if threshold is None else threshold)
    cands = value_candidates(compare(db_path, cfg), thr)
    if cands:
        fids = sorted({c["fixture_id"] for c in cands})
        _, res_rows = store.query_readonly(
            db_path, f"SELECT fixture_id, canonical_key, result FROM observations "
                     f"WHERE result IN (0, 1) AND fixture_id IN ({','.join('?' for _ in fids)})", tuple(fids))
        results = {(r["fixture_id"], r["canonical_key"]): int(r["result"]) for r in res_rows}
    else:
        results = {}
    settled = [(c, results[(c["fixture_id"], c["canonical_key"])]) for c in cands
               if (c["fixture_id"], c["canonical_key"]) in results]
    with_close = [c for c in cands if c["ev_vs_close"] is not None]
    n = len(settled)
    roi = sum((c["bwin_odd"] - 1.0) if r == 1 else -1.0 for c, r in settled) / n if n else None
    clv = sum(c["ev_vs_close"] for c in with_close) / len(with_close) if with_close else None
    if n < 50:
        gate = "SIN_DATOS"
    else:
        gate = "POSITIVO" if roi > 0 and (clv or 0) > 0 else "NEGATIVO"
    return {
        "threshold": thr,
        "candidates": len(cands),
        "fixtures": len({c["fixture_id"] for c in cands}),
        "settled": n,
        "hit_rate": round(sum(r for _, r in settled) / n, 4) if n else None,
        "avg_odd": round(sum(c["bwin_odd"] for c, _ in settled) / n, 3) if n else None,
        "ev_expected": round(sum(c["ev"] for c, _ in settled) / n, 4) if n else None,
        "roi_flat": round(roi, 4) if roi is not None else None,
        "clv_n": len(with_close),
        "clv_mean": round(clv, 4) if clv is not None else None,
        "clv_positive_pct": round(100.0 * sum(1 for c in with_close if c["ev_vs_close"] > 0) / len(with_close), 1)
        if with_close else None,
        "gate": gate,
        "rows": cands,
    }


def latest_reference(db_path: Path | str, cfg: dict[str, Any], fixture_id: int, *,
                     now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """canonical_key -> referencia justa más reciente (anterior a `now`) de un fixture, para el encargo
    del cierre. Vacío si no hay capturas casadas con ese fixture: nunca llama a la red."""
    try:
        refs = reference_fair(db_path, cfg, [int(fixture_id)])
    except (sqlite3.Error, OSError, ValueError):
        return {}
    limit = now or datetime.now(timezone.utc)
    out: dict[str, dict[str, Any]] = {}
    for r in refs:
        at = _parse_utc(r["captured_at_utc"])
        if at is None or at > limit:
            continue
        prev = out.get(r["canonical_key"])
        if prev is None or r["captured_at_utc"] > prev["captured_at_utc"]:
            out[r["canonical_key"]] = r
    return out


def window_for_stage(kickoff_from: datetime, stage: str) -> tuple[datetime, datetime]:
    """Ventana de `commence_time` que conviene pedir en cada etapa, contada desde `kickoff_from` (ahora)."""
    if stage == "early":
        return kickoff_from + timedelta(hours=20), kickoff_from + timedelta(hours=48)
    if stage == "mid":
        return kickoff_from + timedelta(hours=2), kickoff_from + timedelta(hours=20)
    if stage == "close":
        return kickoff_from, kickoff_from + timedelta(hours=2)
    raise ValueError("stage debe ser early, mid o close")


def stage_for_lead(hours_to_kickoff: float) -> str:
    """Etapa que corresponde a una captura hecha `hours_to_kickoff` horas antes del inicio."""
    if hours_to_kickoff >= 20:
        return "early"
    if hours_to_kickoff > 2:
        return "mid"
    return "close"


def fixtures_by_id(db_path: Path | str, fixture_ids: Iterable[int]) -> list[dict[str, Any]]:
    ids = [int(x) for x in fixture_ids]
    if not ids:
        return []
    _, rows = store.query_readonly(
        db_path,
        f"SELECT fixture_id, league_id, league, home, away, kickoff_utc, bwin_event_id FROM fixtures "
        f"WHERE fixture_id IN ({','.join('?' for _ in ids)}) ORDER BY kickoff_utc", tuple(ids))
    return rows


def window_for_fixtures(rows: list[dict[str, Any]], *, margin_hours: float = 1.0) -> tuple[datetime, datetime]:
    """Ventana de `commence_time` que cubre justo esos partidos (los de un lote), con margen."""
    kicks = [k for k in (_parse_utc(r.get("kickoff_utc")) for r in rows) if k is not None]
    if not kicks:
        raise ValueError("Sin kickoff para esos partidos en el ledger")
    margin = timedelta(hours=margin_hours)
    return min(kicks) - margin, max(kicks) + margin
