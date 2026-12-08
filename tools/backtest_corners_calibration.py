#!/usr/bin/env python3
"""Walk-forward fuera de muestra de córners totales (2026-12-07, calibración de CORNERS_TOTAL).

Corpus: partidos terminados de la caché de API-Football (`outputs/.api_football_history_cache/fixtures`)
con estadísticas de los dos equipos en `api_fixture_stats` del ledger (córners, tiros, faltas, tarjetas).
Cada partido se convierte en `HistoricalTeamMatch` con los mismos campos que arma `ObservationStore`
(estrato, disponibilidad conservadora tras el final, rojas). Para cada partido de liga reconstruye el historial de cada equipo
disponible **antes** del inicio (`available_at_utc <= kickoff` y `kickoff < kickoff objetivo`) y
llama al mismo `CoherentMatchModeler.build_model(bundle)` que usa el motor en vivo
(`shadow_pipeline`, ventana 20). La probabilidad de cada línea sale de
`families["CORNERS"].prob_over("total", línea)`, la misma función de producción. No se ajusta ningún
parámetro con estos datos, así que todas las filas son fuera de muestra.

Elegibilidad: liga nacional y al menos `MIN_HISTORY` partidos previos del corpus por equipo (el motor
bloquea córners con n < 10). Límite: el historial de cada equipo es solo el que hay en el corpus (la
caché guarda los partidos que el motor ha pedido), así que la muestra cubre sobre todo ligas
analizadas en lotes. Escribe `audit/iteracion_2_3_corners/PREDICCIONES_OOS_CORNERS.csv`,
que `tools/generate_family_calibration.py --family CORNERS_TOTAL` convierte en artefacto.

Uso:
  PYTHONPATH=. .venv/bin/python tools/backtest_corners_calibration.py
"""

from __future__ import annotations

import csv
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bet_engine.context.observation_store import (  # noqa: E402
    CORE_METRICS, HistoricalTeamMatch, MatchObservationBundle, ObservationStore, _analyze_red_card_events, _classify_stratum,
    _estimate_available_at_utc)
from bet_engine.modeling.calibration import parse_utc_timestamp  # noqa: E402
from bet_engine.modeling.card_model import card_count  # noqa: E402
from bet_engine.modeling.distributions import CoherentMatchModeler  # noqa: E402
from bet_engine.modeling.tactical_enhancements import enhance_match_model  # noqa: E402

OUT_CSV = ROOT / "audit/iteracion_2_3_corners/PREDICCIONES_OOS_CORNERS.csv"
COUNTS_DIR = ROOT / "audit/iteracion_2_4_counts"
LINES = (7.5, 8.5, 9.5, 10.5, 11.5, 12.5)
# Líneas habituales de Bwin (catálogos de cierre 2026-12): total del partido y de cada equipo.
METRICS = {
    "corners": {"family": "CORNERS", "total": LINES, "team": (2.5, 3.5, 4.5, 5.5, 6.5), "csv": OUT_CSV},
    "cards": {"family": "CARDS", "total": (2.5, 3.5, 4.5, 5.5, 6.5), "team": (0.5, 1.5, 2.5, 3.5),
              "csv": COUNTS_DIR / "PREDICCIONES_OOS_CARDS.csv"},
    "shots": {"family": "SHOTS", "total": (20.5, 22.5, 24.5, 26.5, 28.5, 30.5), "team": (9.5, 11.5, 13.5, 15.5),
              "csv": COUNTS_DIR / "PREDICCIONES_OOS_SHOTS.csv"},
    "on_target": {"family": "ON_TARGET", "total": (6.5, 7.5, 8.5, 9.5, 10.5, 11.5), "team": (2.5, 3.5, 4.5, 5.5),
                  "csv": COUNTS_DIR / "PREDICCIONES_OOS_ON_TARGET.csv"},
}
MIN_TABLE_TEAMS = 6  # como opponent_strength.MIN_TABLE_TEAMS
MIN_HISTORY = 10
STRATUM = "DOMESTIC_LEAGUE"
DEFAULT_DB = ROOT / "outputs/ledger/ledger.sqlite"
_FINISHED = ("FT", "AET", "PEN")


def _prior(team_matches, t_ko):
    out = [m for m in team_matches
           if parse_utc_timestamp(m.available_at_utc) <= t_ko and parse_utc_timestamp(m.kickoff_utc) < t_ko]
    return tuple(reversed(out))  # más reciente primero, como el backtest de goles


def _cache_fixtures() -> dict[int, dict]:
    """Partidos terminados de la caché de API-Football: {id: respuesta `fixtures`}."""
    out: dict[int, dict] = {}
    for path in (ROOT / "outputs/.api_football_history_cache/fixtures").glob("*.json"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for fx in doc.get("response") or []:
            fid = ((fx or {}).get("fixture") or {}).get("id")
            status = (((fx or {}).get("fixture") or {}).get("status") or {}).get("short")
            if isinstance(fid, int) and status in _FINISHED:
                out[fid] = fx
    return out


def _ledger_stats(db: Path) -> dict[int, dict[int, dict]]:
    """{fixture_id: {team_id: fila de api_fixture_stats}} con córners de los dos equipos."""
    out: dict[int, dict[int, dict]] = {}
    with closing(sqlite3.connect(str(db))) as conn:
        conn.row_factory = sqlite3.Row
        for row in conn.execute("SELECT * FROM api_fixture_stats WHERE corner_kicks IS NOT NULL"):
            out.setdefault(int(row["fixture_id"]), {})[int(row["team_id"])] = dict(row)
    # Partidos descargados con `half=true` (fetch_half_stats): total = 1.ª + 2.ª parte cuando la tabla
    # marca los córners como coherentes con el total del partido (`corners_ok`).
    with closing(sqlite3.connect(str(db))) as conn:
        conn.row_factory = sqlite3.Row
        halves: dict[tuple[int, int], list[dict]] = {}
        for row in conn.execute("SELECT * FROM api_fixture_stats_half WHERE corners_ok = 1"):
            halves.setdefault((int(row["fixture_id"]), int(row["team_id"])), []).append(dict(row))
    keys = {"corner_kicks": "corner_kicks", "yellow_cards": "yellow_cards", "red_cards": "red_cards",
            "fouls": "fouls", "total_shots": "total_shots", "shots_on_goal": "shots_on_goal",
            "expected_goals": "expected_goals"}
    for (fid, tid), parts in halves.items():
        if len(parts) != 2 or tid in out.get(fid, {}):
            continue
        out.setdefault(fid, {})[tid] = {k: (None if any(r[src] is None for r in parts) else sum(r[src] for r in parts))
                                        for k, src in keys.items()}
    return {fid: teams for fid, teams in out.items() if len(teams) == 2}


def _metrics(stats: dict, goals: float | None, goals_h1: float | None) -> dict:
    out = {m: None for m in CORE_METRICS}
    out.update({"goals": goals, "goals_h1": goals_h1,
                "goals_h2": goals - goals_h1 if goals is not None and goals_h1 is not None else None,
                "corners": stats.get("corner_kicks"), "shots": stats.get("total_shots"),
                "on_target": stats.get("shots_on_goal"), "blocked_shots": stats.get("blocked_shots"),
                "fouls": stats.get("fouls"), "yellow": stats.get("yellow_cards"), "red": stats.get("red_cards"),
                "offsides": stats.get("offsides"), "xg": stats.get("expected_goals"),
                "possession": stats.get("ball_possession_pct")})
    return {k: (float(v) if isinstance(v, (int, float)) else v) for k, v in out.items()}


def build_corpus(db: Path) -> dict[int, dict[str, HistoricalTeamMatch]]:
    """{fixture_id: {"home"|"away": HistoricalTeamMatch}} desde la caché + estadísticas del ledger,
    con los mismos campos que arma `ObservationStore` (estrato, disponibilidad, roja)."""
    fixtures, stats = _cache_fixtures(), _ledger_stats(db)
    corpus = {}
    for fid, teams in stats.items():
        fx = fixtures.get(fid)
        if fx is None:
            continue
        league, f, t = fx.get("league") or {}, fx["fixture"], fx.get("teams") or {}
        hid, aid = (t.get("home") or {}).get("id"), (t.get("away") or {}).get("id")
        if hid not in teams or aid not in teams:
            continue
        ft = (fx.get("score") or {}).get("fulltime") or {}
        ht = (fx.get("score") or {}).get("halftime") or {}
        status = f["status"]["short"]
        ko = parse_utc_timestamp(f["date"]).isoformat()
        stratum = _classify_stratum(league.get("name"), None, league_id=league.get("id"), country=league.get("country"))
        sides = {}
        for venue, own_id, opp_id, g, gh, cg, cgh in (("HOME", hid, aid, ft.get("home"), ht.get("home"), ft.get("away"), ht.get("away")),
                                                      ("AWAY", aid, hid, ft.get("away"), ht.get("away"), ft.get("home"), ht.get("home"))):
            own = _metrics(teams[own_id], g, gh)
            conceded = _metrics(teams[opp_id], cg, cgh)
            red = _analyze_red_card_events(None, own_id, own_red_stat=own.get("red"), opp_red_stat=conceded.get("red"))
            sides[venue.lower()] = HistoricalTeamMatch(
                fixture_id=fid, team_id=own_id, opponent_id=opp_id, kickoff_utc=ko,
                available_at_utc=_estimate_available_at_utc(ko, status), league_id=int(league.get("id") or 0),
                league_name=str(league.get("name") or ""), season=int(league.get("season") or 0),
                competition_stratum=stratum, venue=venue, status=status, coach_id=None, coach_name=None,
                red_card_distortion=bool((own.get("red") or 0) > 0 or (conceded.get("red") or 0) > 0),
                own_metrics=own, conceded_metrics=conceded, has_detailed_stats=True,
                source="api_football_cache+ledger_api_fixture_stats", red_card_detail=red)
        corpus[fid] = sides
    return corpus


def merged_series(db: Path) -> dict[int, dict[int, HistoricalTeamMatch]]:
    """{team_id: {fixture_id: partido}} uniendo el corpus del backtest de goles (historiales de los
    `preselection.json` enriquecidos, también los de un solo lado) con caché + ledger."""
    import reproduce_baseline_backtest as rb

    _, series, _, _ = rb._load_corpus(ROOT)
    out = {tid: dict(ms) for tid, ms in series.items()}
    for sides in build_corpus(db).values():
        for hm in sides.values():
            team = out.setdefault(hm.team_id, {})
            old = team.get(hm.fixture_id)
            team[hm.fixture_id] = hm if old is None else ObservationStore.prefer_informative_historical_match(old, hm)
    return out


def _actual(metrics: dict, metric: str) -> float | None:
    if metric == "cards":
        return card_count(metrics)
    value = metrics.get(metric)
    return float(value) if value is not None else None


def _league_index(series: dict[int, dict[int, HistoricalTeamMatch]]) -> dict[tuple[int, int], list[tuple]]:
    """{(liga, temporada): [(inicio, local, visitante, goles local, goles visitante)]} sin duplicados."""
    seen, out = set(), {}
    for ms in series.values():
        for m in ms.values():
            g, ga = m.own_metrics.get("goals"), m.conceded_metrics.get("goals")
            if m.fixture_id in seen or g is None or ga is None or m.venue not in ("HOME", "AWAY"):
                continue
            seen.add(m.fixture_id)
            home, away = (m.team_id, m.opponent_id) if m.venue == "HOME" else (m.opponent_id, m.team_id)
            hg, ag = (g, ga) if m.venue == "HOME" else (ga, g)
            out.setdefault((m.league_id, m.season), []).append((parse_utc_timestamp(m.kickoff_utc), home, away, hg, ag))
    return out


def strength_table_at(index: dict, league_id: int, season: int, t_ko) -> dict | None:
    """Clasificación de la liga con los partidos del corpus anteriores al inicio, en el formato de
    `opponent_strength.league_strength_table` (el motor usa la clasificación del día, aquí sin fuga)."""
    teams: dict[int, dict] = {}
    for ko, home, away, hg, ag in index.get((league_id, season), ()):
        if ko >= t_ko:
            continue
        for tid, gf, ga in ((home, hg, ag), (away, ag, hg)):
            t = teams.setdefault(tid, {"played": 0, "gf": 0, "ga": 0, "points": 0})
            t["played"] += 1
            t["gf"] += int(gf)
            t["ga"] += int(ga)
            t["points"] += 3 if gf > ga else 1 if gf == ga else 0
    if len(teams) < MIN_TABLE_TEAMS:
        return None
    total = sum(t["played"] for t in teams.values())
    return {"source": "BACKTEST_POINT_IN_TIME", "league_id": league_id, "season": season,
            "league_gf_pg": sum(t["gf"] for t in teams.values()) / total,
            "league_ga_pg": sum(t["ga"] for t in teams.values()) / total,
            "league_ppg": sum(t["points"] for t in teams.values()) / total,
            "teams": {str(k): v for k, v in teams.items()}}


def run(db: Path | None = None, metric: str = "corners", opponent_strength: bool = True,
        stratum: str = STRATUM) -> tuple[list[dict], dict]:
    """Walk-forward de una métrica de conteo con el camino del motor en vivo: `build_model` +
    `enhance_match_model` (tarjetas como las liquida Bwin y, si hay clasificación, remates, tiros a
    puerta y córners ajustados por la fuerza del rival)."""
    spec = METRICS[metric]
    series = merged_series(db or DEFAULT_DB)
    index = _league_index(series) if opponent_strength else {}
    ordered = {tid: sorted(ms.values(), key=lambda m: parse_utc_timestamp(m.kickoff_utc)) for tid, ms in series.items()}
    targets: dict[int, HistoricalTeamMatch] = {}
    for ms in series.values():
        for hm in ms.values():
            if _actual(hm.own_metrics, metric) is not None and _actual(hm.conceded_metrics, metric) is not None:
                if hm.fixture_id not in targets or hm.venue == "HOME":
                    targets[hm.fixture_id] = hm
    rows, skipped = [], {"NOT_DOMESTIC": 0, "UNKNOWN_VENUE": 0, "SHORT_HISTORY": 0, "NO_MODEL": 0}
    for fid in sorted(targets):
        hm = targets[fid]
        if hm.competition_stratum != stratum:
            skipped["NOT_DOMESTIC"] += 1
            continue
        if hm.venue not in ("HOME", "AWAY"):
            skipped["UNKNOWN_VENUE"] += 1
            continue
        home_id, away_id = (hm.team_id, hm.opponent_id) if hm.venue == "HOME" else (hm.opponent_id, hm.team_id)
        t_ko = parse_utc_timestamp(hm.kickoff_utc)
        hp, ap = _prior(ordered.get(home_id, ()), t_ko), _prior(ordered.get(away_id, ()), t_ko)
        if min(sum(_actual(m.own_metrics, metric) is not None for m in x) for x in (hp, ap)) < MIN_HISTORY:
            skipped["SHORT_HISTORY"] += 1
            continue
        bundle = MatchObservationBundle(
            event_id=str(fid), fixture_id=fid, league_id=hm.league_id, season=hm.season,
            kickoff_utc=t_ko.isoformat(), cutoff_utc=t_ko.isoformat(), home_id=home_id, away_id=away_id,
            home_name=str(home_id), away_name=str(away_id), home_matches=hp, away_matches=ap,
            facts=(), contextual_evidence=(), rejected_records=(), windows={}, source_sha256="")
        table = strength_table_at(index, hm.league_id, hm.season, t_ko) if opponent_strength else None
        model = enhance_match_model(bundle, CoherentMatchModeler.build_model(bundle), opponent_strength=table)
        fam = model.families.get(spec["family"])
        if fam is None:
            skipped["NO_MODEL"] += 1
            continue
        own, conc = _actual(hm.own_metrics, metric), _actual(hm.conceded_metrics, metric)
        ah, aa = (own, conc) if hm.venue == "HOME" else (conc, own)
        row = {"fixture_id": fid, "kickoff_utc": t_ko.isoformat(), "league_id": hm.league_id,
               "lambda_home": fam.lambda_home, "lambda_away": fam.lambda_away,
               "home_n": fam.home_sample_n, "away_n": fam.away_sample_n,
               "opp_adjusted": any(str(w).startswith("OPPONENT_STRENGTH_ADJUSTED") for w in fam.warnings),
               "actual_home": ah, "actual_away": aa, "actual_total": ah + aa}
        for line in spec["total"]:
            row[f"p_over_{line}"] = round(fam.prob_over("total", line)["p_over"], 6)
        for side in ("home", "away"):
            for line in spec["team"]:
                row[f"p_{side}_over_{line}"] = round(fam.prob_over(side, line)["p_over"], 6)
        rows.append(row)
    return rows, skipped


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--metric", choices=sorted(METRICS), default="corners")
    parser.add_argument("--no-opponent-strength", action="store_true",
                        help="modelo sin ajuste por rival (solo para comparar)")
    parser.add_argument("--stratum", choices=("DOMESTIC_LEAGUE", "DOMESTIC_CUP", "CONTINENTAL_CLUB"),
                        default=STRATUM, help="competición objetivo (copas y continentales: 2026-12-08); el "
                        "historial de cada equipo usa todas sus competiciones, como el motor en vivo")
    args = parser.parse_args(argv)
    rows, skipped = run(metric=args.metric, opponent_strength=not args.no_opponent_strength, stratum=args.stratum)
    if not rows:
        print(f"{args.metric}: 0 partidos elegibles en {args.stratum} · descartados {skipped}")
        return 1
    out = METRICS[args.metric]["csv"]
    if args.stratum != STRATUM:
        out = ROOT / "audit/iteracion_2_8_copas" / out.name.replace(".csv", f"_{args.stratum}.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    adjusted = sum(1 for r in rows if r["opp_adjusted"])
    print(f"{args.metric}: {len(rows)} partidos ({adjusted} con ajuste por rival) -> {out.relative_to(ROOT)} · "
          f"descartados {skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
